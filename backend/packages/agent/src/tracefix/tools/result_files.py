"""超长工具结果落盘：完整结果写成按行组织的文本文件，上下文只保留简短索引。

结果文件写入 Run 数据目录（由调用方注入的存储端口决定），不进入目标仓库工作区，
避免污染补丁 diff；模型通过 context.expand 的 offset/limit 按行分页读取。
"""
from __future__ import annotations

import inspect
import json
from collections.abc import Callable

from tracefix.runtime.contracts import digest

# 分页读取通道：已有的 context.expand 工具，按 Run 作用域读取 artifact。
RESULT_READER_TOOL = 'context.expand'
# 每页行数与字符上限：保证一页展开结果不超过 context.expand 自身的结果上限，避免再次落盘。
RESULT_PAGE_LINES = 100
RESULT_PAGE_MAX_CHARS = 4000
# 预览只取有限几行；尾部行数多于头部，命令输出的失败断言通常在末尾。
PREVIEW_HEAD_LINES = 3
PREVIEW_TAIL_LINES = 8
PREVIEW_LINE_CHARS = 160
# 超长单行按固定宽度折行，保证单行 JSON 或压缩源码也能分页。
WRAP_LINE_CHARS = 1000
# 索引超出结果上限时依次收缩预览，优先保留尾部。
PREVIEW_FALLBACKS = ((PREVIEW_HEAD_LINES, PREVIEW_TAIL_LINES), (0, PREVIEW_TAIL_LINES), (0, 3), (0, 1), (0, 0))
PAGING_GUIDE = ('按行分页读取：offset 为起始行号（从 1 开始），limit 为本页行数（不超过 {limit}）；'
                '返回的 next_offset 是下一页起点，remaining 为 0 表示已读完。')
NO_READER_GUIDE = '当前阶段没有可用的分页读取工具；完整结果已存档，可按 ref 在审计记录中查看。'


async def _resolve(value):
    return await value if inspect.isawaitable(value) else value


def _wrap(line: str) -> list[str]:
    if len(line) <= WRAP_LINE_CHARS:
        return [line]
    return [line[start:start + WRAP_LINE_CHARS] for start in range(0, len(line), WRAP_LINE_CHARS)]


def _extract_sections(value, path: str, sections: list):
    """把多行字符串字段替换为占位并单独成节，命令输出和源码保留原始行。"""
    if isinstance(value, str) and '\n' in value:
        sections.append((path, value))
        return f'<见下方分节 {path}，共 {len(value.splitlines())} 行>'
    if isinstance(value, dict):
        return {key: _extract_sections(item, f'{path}.{key}', sections) for key, item in value.items()}
    if isinstance(value, list):
        return [_extract_sections(item, f'{path}[{position}]', sections)
                for position, item in enumerate(value)]
    return value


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


def result_file_index(*, ref: str, tool_name: str, text: str, reader_wire_name: str | None,
                      head_lines=PREVIEW_HEAD_LINES, tail_lines=PREVIEW_TAIL_LINES) -> dict:
    lines = text.splitlines()
    read_with = None
    if reader_wire_name:
        read_with = {'tool': reader_wire_name, 'arguments': {
            'ref': ref, 'offset': 1, 'limit': RESULT_PAGE_LINES, 'max_chars': RESULT_PAGE_MAX_CHARS}}
    return {'ref': ref, 'tool': tool_name, 'bytes': len(text.encode('utf-8')), 'lines': len(lines),
            'content_hash': digest(text), 'preview': _preview(lines, head_lines, tail_lines),
            'read_with': read_with,
            'paging': PAGING_GUIDE.format(limit=RESULT_PAGE_LINES) if read_with else NO_READER_GUIDE}


async def externalize_result(value, *, tool_name: str, call_id: str, store_result_file: Callable,
                             reader_wire_name: str | None, fits: Callable[[dict], bool]) -> dict:
    """写入结果文件并返回能放进结果上限的索引；预览按 PREVIEW_FALLBACKS 逐级收缩。"""
    text = render_result_file(value)
    ref = await _resolve(store_result_file(text))
    if not isinstance(ref, str) or not ref.strip():
        raise RuntimeError(f'工具结果文件存储未返回有效引用：{tool_name}（tool_call_id={call_id}）')
    index = None
    for head_lines, tail_lines in PREVIEW_FALLBACKS:
        index = result_file_index(ref=ref, tool_name=tool_name, text=text,
                                  reader_wire_name=reader_wire_name,
                                  head_lines=head_lines, tail_lines=tail_lines)
        if fits(index):
            break
    return index
