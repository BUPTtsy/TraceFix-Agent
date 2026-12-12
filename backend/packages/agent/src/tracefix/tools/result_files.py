"""超长工具结果落盘：完整结果写成按行组织的文本文件，上下文只保留简短索引。

结果文件写入 Run 数据目录（由调用方注入的存储端口决定），不进入目标仓库工作区，
避免污染补丁 diff；模型通过 context.expand 的 offset/limit 按行分页读取。
"""
from __future__ import annotations

import inspect
import json
import re
from collections.abc import Callable
from dataclasses import dataclass

from tracefix.runtime.contracts import digest
from tracefix.storage.artifacts import redact, sanitize

# 分页读取通道：已有的 context.expand 工具，按 Run 作用域读取 artifact。
RESULT_READER_TOOL = 'context.expand'
# 带版本绑定的结果文件记录：正文放在 text 通道，context.expand 读取时按现有 applicability 规则校验版本。
RESULT_FILE_KIND = 'tool_result_file'
RESULT_TEXT_CHANNEL = 'text'
RESULT_BINDING_FIELDS = ('scope_id', 'source_manifest', 'patch_hash', 'environment_digest', 'test_spec_hash')
# applicability 把空值视为"未绑定"；写入时空版本记为显式基线标记，补丁等从无到有也会判为失效。
UNSET_VERSION = 'unset'
# 每页行数与字符上限：保证一页展开结果不超过 context.expand 自身的结果上限，避免再次落盘。
RESULT_PAGE_LINES = 100
RESULT_PAGE_MAX_CHARS = 4000
# 预览只取有限几行；尾部行数多于头部，命令输出的失败断言通常在末尾。
PREVIEW_HEAD_LINES = 3
PREVIEW_TAIL_LINES = 8
PREVIEW_LINE_CHARS = 160
# 超长单行按固定宽度折行，保证单行 JSON 或压缩源码也能分页。
WRAP_LINE_CHARS = 1000
# 失败结果在索引中保留的断言/异常行数上限。
FAILURE_LINE_LIMIT = 5
# 索引超出结果上限时依次收缩（头部行数, 尾部行数, 失败断言行数）；失败结果至少保留最后一条断言。
PREVIEW_FALLBACKS = ((PREVIEW_HEAD_LINES, PREVIEW_TAIL_LINES, FAILURE_LINE_LIMIT),
                     (0, PREVIEW_TAIL_LINES, FAILURE_LINE_LIMIT), (0, 3, 3), (0, 1, 1), (0, 0, 1))
PAGING_GUIDE = ('按行分页读取：offset 为起始行号（从 1 开始），limit 为本页行数（不超过 {limit}）；'
                '下一页传入返回的 next_offset 与 next_char_offset（作为 char_offset，超长行续读用），'
                'remaining 为 0 表示已读完。')
NO_READER_GUIDE = '当前阶段没有可用的分页读取工具；完整结果已存档，可按 ref 在审计记录中查看。'
# 失败识别规则：文本中的断言/异常行，以及结构化结果中的失败或未决状态。历史压缩共用同一规则。
FAILURE_TEXT = re.compile(r'error|exception|fail|traceback|assert|错误|失败|异常|断言', re.I)
UNRESOLVED_MARKERS = ('unknown', 'waiting', 'pending', 'running', 'failed', 'cancelled', 'canceled')
# 落盘后仍保留在索引中的结构化状态字段，历史压缩据此识别失败而不必回读结果文件。
RESULT_STATUS_FIELDS = ('passed', 'exit_code', 'is_error', 'isError', 'executed', 'status',
                        'operation_status', 'action_status')
STATUS_VALUE_CHARS = 200


def _failed_mapping(value: dict) -> bool:
    """单层字典自身的失败、错误或未决标记，不检查子节点。"""
    if (value.get('error') or value.get('isError') or value.get('is_error') or value.get('failed') is True
            or value.get('passed') is False or value.get('executed') is False):
        return True
    for status_field in ('status', 'operation_status', 'business_outcome'):
        status = value.get(status_field)
        if isinstance(status, str) and any(marker in status.casefold() for marker in UNRESOLVED_MARKERS):
            return True
    exit_code = value.get('exit_code')
    return isinstance(exit_code, int) and not isinstance(exit_code, bool) and exit_code != 0


def failed_result(value) -> bool:
    """失败、错误或未决结果；落盘索引的 failed 标记和历史压缩都按此判定。

    用显式栈遍历嵌套结构，嵌套深度不受解释器递归上限影响。
    """
    pending = [value]
    while pending:
        current = pending.pop()
        if isinstance(current, list):
            pending.extend(current)
        elif isinstance(current, dict):
            if _failed_mapping(current):
                return True
            pending.extend(current.values())
    return False


def result_status(value) -> dict:
    """结果顶层的标量状态字段；超长字符串不算状态。"""
    if not isinstance(value, dict):
        return {}
    return {key: value[key] for key in RESULT_STATUS_FIELDS if key in value and (
        value[key] is None or isinstance(value[key], (bool, int, float))
        or isinstance(value[key], str) and len(value[key]) <= STATUS_VALUE_CHARS)}


async def _resolve(value):
    return await value if inspect.isawaitable(value) else value


def _wrap(line: str) -> list[str]:
    if len(line) <= WRAP_LINE_CHARS:
        return [line]
    return [line[start:start + WRAP_LINE_CHARS] for start in range(0, len(line), WRAP_LINE_CHARS)]


def _section_placeholder(path: str, text: str) -> str:
    return f'<见下方分节 {path}，共 {len(text.splitlines())} 行>'


def _extract_sections(value, path: str, sections: list):
    """把多行字符串字段替换为占位并单独成节，命令输出和源码保留原始行。

    用显式栈按文档顺序遍历并浅复制容器，不修改原值，嵌套深度不受递归上限影响。
    """
    root = [value]
    pending = [(root, 0, path)]
    while pending:
        container, key, item_path = pending.pop()
        item = container[key]
        if isinstance(item, str) and '\n' in item:
            sections.append((item_path, item))
            container[key] = _section_placeholder(item_path, item)
        elif isinstance(item, dict):
            container[key] = copied = dict(item)
            pending.extend((copied, child, f'{item_path}.{child}') for child in reversed(list(copied)))
        elif isinstance(item, list):
            container[key] = copied = list(item)
            pending.extend((copied, position, f'{item_path}[{position}]')
                           for position in reversed(range(len(copied))))
    return root[0]


def render_result_file(value) -> str:
    """JSON 美化成多行；多行字符串字段（命令输出、源码）按原始行附在末尾分节。"""
    sections = []
    skeleton = _extract_sections(value, 'result', sections)
    body = skeleton if isinstance(skeleton, str) else json.dumps(
        skeleton, ensure_ascii=False, indent=2, default=str)
    lines = ['## result']
    for line in body.splitlines():
        lines.extend(_wrap(line))
    for path, text in sections:
        lines.append(f'## {path}')
        for line in text.splitlines():
            lines.extend(_wrap(line))
    return '\n'.join(lines)


def _clip(line: str) -> str:
    return line if len(line) <= PREVIEW_LINE_CHARS else line[:PREVIEW_LINE_CHARS] + '…'


def _preview(lines: list[str], head_lines: int, tail_lines: int) -> dict:
    head_count = min(head_lines, len(lines))
    tail_count = min(tail_lines, len(lines) - head_count)
    tail = lines[len(lines) - tail_count:] if tail_count else []
    return {'head': [_clip(line) for line in lines[:head_count]],
            'tail': [_clip(line) for line in tail],
            'omitted_lines': len(lines) - head_count - tail_count}


def _binding_value(value) -> str:
    return value or UNSET_VERSION


def versioned_result_file(text: str, state) -> dict:
    """结果文件连同写入时的 Run 版本一起存档；补丁、源码或环境变化后读取会被拒绝。"""
    binding = {field: _binding_value(getattr(state, field, None)) for field in RESULT_BINDING_FIELDS}
    return {'kind': RESULT_FILE_KIND, 'binding': binding, RESULT_TEXT_CHANNEL: text}


def result_file_mismatch(record: dict, current: dict) -> str | None:
    """结果文件的版本绑定双向严格比对：任一字段不同（含有值↔unset）即不适用，返回失配原因。"""
    if not isinstance(record, dict) or record.get('kind') != RESULT_FILE_KIND:
        return None
    written = record.get('binding') if isinstance(record.get('binding'), dict) else {}
    for field in RESULT_BINDING_FIELDS:
        if _binding_value(written.get(field)) != _binding_value(current.get(field)):
            return 'version_mismatch:' + field
    return None


@dataclass(frozen=True)
class ResultFile:
    """已写入的结果文件；按不同预览规模生成索引。"""
    ref: str
    tool_name: str
    text: str
    reader_wire_name: str | None
    status: dict
    failed: bool

    def index(self, head_lines=PREVIEW_HEAD_LINES, tail_lines=PREVIEW_TAIL_LINES,
              failure_lines=FAILURE_LINE_LIMIT) -> dict:
        lines = self.text.splitlines()
        read_with = None
        if self.reader_wire_name:
            read_with = {'tool': self.reader_wire_name, 'arguments': {
                'ref': self.ref, 'channel': RESULT_TEXT_CHANNEL, 'offset': 1, 'limit': RESULT_PAGE_LINES, 'max_chars': RESULT_PAGE_MAX_CHARS}}
        index = {'ref': self.ref, 'tool': self.tool_name, 'bytes': len(self.text.encode('utf-8')),
                 'lines': len(lines), 'content_hash': digest(self.text), 'status': dict(self.status)}
        if self.failed:
            matched = [line for line in lines if FAILURE_TEXT.search(line)]
            index['failed'] = True
            index['failure_lines'] = [_clip(line) for line in matched[-failure_lines:]] if failure_lines else []
        index.update(preview=_preview(lines, head_lines, tail_lines), read_with=read_with,
                     paging=PAGING_GUIDE.format(limit=RESULT_PAGE_LINES) if read_with else NO_READER_GUIDE)
        return index


async def externalize_result(value, *, tool_name: str, call_id: str, store_result_file: Callable,
                             reader_wire_name: str | None, fits: Callable[[dict], bool],
                             failed: bool | None = None) -> dict:
    """脱敏后写入结果文件并返回能放进结果上限的索引；预览按 PREVIEW_FALLBACKS 逐级收缩。

    脱敏复用完整回执存档（Artifacts.put）的 redact/sanitize，文件正文、预览和 hash 一致。
    failed 为空时按结果本身判定失败；调用方另行保留状态字段时可显式传入。
    """
    value = redact(value)
    text = sanitize(render_result_file(value))
    ref = await _resolve(store_result_file(text))
    if not isinstance(ref, str) or not ref.strip():
        raise RuntimeError(f'工具结果文件存储未返回有效引用：{tool_name}（tool_call_id={call_id}）')
    result_file = ResultFile(ref, tool_name, text, reader_wire_name, result_status(value),
                             failed_result(value) if failed is None else failed)
    index = None
    for head_lines, tail_lines, failure_lines in PREVIEW_FALLBACKS:
        index = result_file.index(head_lines, tail_lines, failure_lines)
        if fits(index):
            break
    return index
