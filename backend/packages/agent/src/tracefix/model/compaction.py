"""请求内工具历史的选择性摘要压缩：先裁剪，再把有用部分确定性地写成摘要，不额外调用模型。

与 runtime/engine.py 的 compact_context（跨调用的工作记忆压缩）不同，这里只处理单次
模型请求循环内累积的 assistant tool_calls 与 tool 结果。
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass, field

from tracefix.model.prompts import is_context_update
from tracefix.tools.result_files import FAILURE_TEXT, failed_result

COMPACTION_THRESHOLD_ENV = 'TRACEFIX_COMPACTION_THRESHOLD'
COMPACTION_KEEP_ROUNDS_ENV = 'TRACEFIX_COMPACTION_KEEP_ROUNDS'
DEFAULT_COMPACTION_THRESHOLD = 0.75
# 最近 4 轮保持原样：与工作集 cluster_steps 的 keep_recent 一致，覆盖“观测→检索→读源码→验证”的闭环。
DEFAULT_KEEP_ROUNDS = 4
SUMMARY_TAG = 'history_compaction'
REREAD_REMINDER = '后续用户的问题可能与这些内容有关，必要时重新读取。'
# 失败信息单独分配预算并排在最前面，其余部分共享另一份预算，互不挤占。
FAILURE_BUDGET_CHARS = 6000
FAILURE_ENTRY_CHARS = 1500
FAILURE_ERROR_CHARS = 600
FAILURE_TAIL_LINES = 20
OTHER_BUDGET_CHARS = 6000
ARGUMENT_CHARS = 300
NOTE_CHARS = 600
NOTE_LIMIT = 6
# 动态查询（检索、任务、记忆等）结果重读可能不同，摘要中保留有限摘录。
SNAPSHOT_CHARS = 600
IMAGE_PLACEHOLDER = '[图片]'
STATUS_FIELDS = ('executed', 'passed', 'exit_code', 'status', 'action_status', 'files_changed',
                 'observation_ref', 'artifact_ref')
SUMMARY_PREAMBLE = ('早期工具调用历史已按确定性规则压缩：原始消息已移出上下文，压缩前完整历史已存档。'
                    '已执行的副作用不得重放。')


@dataclass(frozen=True)
class CompactionSettings:
    threshold: float = DEFAULT_COMPACTION_THRESHOLD
    keep_rounds: int = DEFAULT_KEEP_ROUNDS

    @classmethod
    def from_env(cls) -> 'CompactionSettings':
        raw_threshold = os.getenv(COMPACTION_THRESHOLD_ENV, str(DEFAULT_COMPACTION_THRESHOLD))
        raw_keep = os.getenv(COMPACTION_KEEP_ROUNDS_ENV, str(DEFAULT_KEEP_ROUNDS))
        try:
            threshold, keep_rounds = float(raw_threshold), int(raw_keep)
        except ValueError as error:
            raise ValueError(f'历史压缩配置无效：{COMPACTION_THRESHOLD_ENV}={raw_threshold!r}，'
                             f'{COMPACTION_KEEP_ROUNDS_ENV}={raw_keep!r}') from error
        if not 0 < threshold <= 1:
            raise ValueError(f'{COMPACTION_THRESHOLD_ENV} 必须在 (0, 1] 内：{raw_threshold!r}')
        if keep_rounds < 1:
            raise ValueError(f'{COMPACTION_KEEP_ROUNDS_ENV} 必须为正整数：{raw_keep!r}')
        return cls(threshold, keep_rounds)


def round_starts(messages) -> list[int]:
    """每个工具轮次（assistant tool_calls 及其结果）的起始下标。"""
    return [index for index, message in enumerate(messages)
            if message.get('role') == 'assistant' and message.get('tool_calls')]


def compaction_cut(messages, keep_rounds: int) -> int | None:
    """保留最近 keep_rounds 轮时的切分点；更早的消息整体替换为摘要。轮次不足时返回 None。"""
    starts = round_starts(messages)
    if len(starts) <= keep_rounds:
        return None
    return starts[len(starts) - keep_rounds]


def _compact(value, limit) -> str:
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, sort_keys=True,
                                                            separators=(',', ':'), default=str)
    return text if len(text) <= limit else text[:limit] + '…'


def _tail(text: str, limit: int) -> str:
    lines = text.splitlines()[-FAILURE_TAIL_LINES:]
    joined = '\n'.join(lines)
    return joined if len(joined) <= limit else '…' + joined[-limit:]


def _receipt(content):
    if not isinstance(content, str):
        return content
    try:
        return json.loads(content)
    except ValueError:
        # 工具可返回纯文本结果，按原文参与摘要。
        return content


@dataclass
class ToolCallRecord:
    call_id: str
    name: str
    arguments: str
    spec: object
    receipt: object
    result_ref: str | None

    @property
    def payload(self):
        if isinstance(self.receipt, dict) and isinstance(self.receipt.get('result'), (dict, list)):
            return self.receipt['result']
        return self.receipt

    @property
    def failed(self) -> bool:
        if isinstance(self.receipt, str):
            return bool(FAILURE_TEXT.search(self.receipt))
        return failed_result(self.receipt)

    @property
    def result_file(self) -> dict:
        payload = self.payload
        index = payload.get('result_file') if isinstance(payload, dict) else None
        return index if isinstance(index, dict) else {}

    @property
    def status(self) -> dict:
        """回执与结果中的状态字段；结果已落盘时合并索引保留的结构化状态。"""
        payload = self.payload if isinstance(self.payload, dict) else {}
        receipt = self.receipt if isinstance(self.receipt, dict) else {}
        status = {key: payload.get(key, receipt.get(key)) for key in STATUS_FIELDS
                  if key in payload or key in receipt}
        indexed = self.result_file.get('status')
        if isinstance(indexed, dict):
            status.update(indexed)
        return status

    def reference(self):
        if self.result_file.get('ref'):
            return self.result_file['ref']
        if isinstance(self.receipt, dict) and self.receipt.get('artifact_ref'):
            return self.receipt['artifact_ref']
        return self.result_ref


@dataclass
class HistoryDigest:
    failures: list = field(default_factory=list)
    effects: list = field(default_factory=list)
    snapshots: list = field(default_factory=list)
    reads: list = field(default_factory=list)
    user_messages: list = field(default_factory=list)
    notes: list = field(default_factory=list)
    superseded_observations: int = 0
    dropped_calls: int = 0
    dropped_messages: int = 0
    removed_call_ids: list = field(default_factory=list)


def _failure_entry(record: ToolCallRecord) -> str:
    header = f'- [{record.name} call_id={record.call_id}] 参数 {_compact(record.arguments, ARGUMENT_CHARS)}'
    if isinstance(record.receipt, str):
        return header + '\n' + _tail(record.receipt, FAILURE_ENTRY_CHARS)
    parts = [header]
    receipt = record.receipt if isinstance(record.receipt, dict) else {'result': record.receipt}
    for key in ('error', 'business_outcome'):
        if receipt.get(key):
            parts.append(f'  {key}: ' + _compact(receipt[key], FAILURE_ERROR_CHARS))
    status = record.status
    if status:
        parts.append('  状态: ' + _compact(status, ARGUMENT_CHARS))
    payload = record.payload if isinstance(record.payload, dict) else {}
    parts.extend(_failure_outputs(payload, record.result_file))
    reference = record.reference()
    if reference:
        parts.append(f'  完整结果: {reference}')
    return '\n'.join(parts)


def _failure_outputs(payload: dict, index: dict) -> list[str]:
    """失败结果的文本字段：短文本（如单行断言）原样保留，长文本只保留尾部原文；
    已落盘结果使用索引中的失败断言行与尾部预览。"""
    outputs = []
    for key, value in payload.items():
        if not isinstance(value, str) or key in STATUS_FIELDS:
            continue
        if '\n' in value or len(value) > ARGUMENT_CHARS:
            outputs.append(f'  {key} 尾部原文:\n' + _tail(value, FAILURE_ENTRY_CHARS // 2))
        else:
            outputs.append(f'  {key}: {value}')
    if index.get('failure_lines'):
        outputs.append('  失败断言:\n' + _tail('\n'.join(index['failure_lines']), FAILURE_ENTRY_CHARS // 2))
    tail = index.get('preview', {}).get('tail')
    if tail:
        outputs.append('  结果文件尾部预览:\n' + _tail('\n'.join(tail), FAILURE_ENTRY_CHARS // 2))
    return outputs


def _hit_count(payload):
    if isinstance(payload, list):
        return len(payload)
    if not isinstance(payload, dict):
        return None
    lengths = [len(value) for value in payload.values() if isinstance(value, list)]
    return max(lengths) if lengths else None


def _read_entry(record: ToolCallRecord) -> str:
    entry = f'- {record.name} {_compact(record.arguments, ARGUMENT_CHARS)}'
    payload = record.payload if isinstance(record.payload, dict) else {}
    if 'start_line' in payload and 'end_line' in payload:
        entry += f' 行 {payload["start_line"]}-{payload["end_line"]}'
    hits = _hit_count(record.payload)
    if hits is not None:
        entry += f' 命中 {hits} 项'
    reference = record.reference()
    return entry + (f' ref={reference}' if reference else '')


def _effect_entry(record: ToolCallRecord) -> str:
    status = record.status
    return (f'- {record.name} call_id={record.call_id} 参数 {_compact(record.arguments, ARGUMENT_CHARS)}'
            f' → {_compact(status or "已完成", ARGUMENT_CHARS)}')


def _snapshot_entry(record: ToolCallRecord) -> str:
    reference = record.reference()
    return (f'- {record.name} {_compact(record.arguments, ARGUMENT_CHARS)} → '
            f'{_compact(record.payload, SNAPSHOT_CHARS)}' + (f' ref={reference}' if reference else ''))


def _user_text(content) -> str:
    """用户消息原文；多模态内容保留全部文本片段，图片以占位符标出。"""
    if not isinstance(content, list):
        return content if isinstance(content, str) else json.dumps(content, ensure_ascii=False, default=str)
    return '\n'.join(part.get('text', '') if part.get('type') == 'text' else IMAGE_PLACEHOLDER
                     for part in content if isinstance(part, dict))


def _classify(digest: HistoryDigest, record: ToolCallRecord):
    digest.removed_call_ids.append(record.call_id)
    if record.failed:
        digest.failures.append(_failure_entry(record))
    elif record.spec is None:
        digest.dropped_calls += 1
    elif record.spec.rereadable:
        digest.reads.append(_read_entry(record))
    elif record.spec.side_effect in {'none', 'read'}:
        digest.snapshots.append(_snapshot_entry(record))
    else:
        digest.effects.append(_effect_entry(record))
        payload = record.payload if isinstance(record.payload, dict) else {}
        receipt = record.receipt if isinstance(record.receipt, dict) else {}
        if 'observation' in receipt or 'observation' in payload or 'result_file' in receipt:
            digest.superseded_observations += 1


def _collect(messages, registry, phase, result_refs) -> HistoryDigest:
    digest, pending = HistoryDigest(), {}
    for message in messages:
        role = message.get('role')
        if role == 'assistant':
            if isinstance(message.get('content'), str) and message['content'].strip():
                digest.notes.append('- ' + _compact(message['content'].strip(), NOTE_CHARS))
            pending.update({item['id']: item.get('function', {}) for item in message.get('tool_calls') or ()})
        elif role == 'tool':
            call_id = message.get('tool_call_id')
            function = pending.pop(call_id, {})
            name = function.get('name') or message.get('name', '')
            spec = registry.get_wire(name, phase) if registry.contains_wire(name, phase) else None
            reference = (result_refs.get(call_id) or {}).get('result_ref')
            _classify(digest, ToolCallRecord(call_id, name, function.get('arguments', ''), spec,
                                             _receipt(message.get('content')), reference))
        elif role == 'user' and not is_context_update(message.get('content')):
            digest.user_messages.append('- ' + _user_text(message.get('content')))
        else:
            digest.dropped_messages += 1
    return digest


def _fit(entries: list[str], budget: int, *, newest_first: bool) -> tuple[list[str], int]:
    """在预算内保留条目；newest_first 时优先保留最近的条目，输出仍按时间顺序。"""
    ordered = list(reversed(entries)) if newest_first else list(entries)
    kept, used = [], 0
    for entry in ordered:
        if used + len(entry) + 1 > budget:
            break
        kept.append(entry)
        used += len(entry) + 1
    omitted = len(entries) - len(kept)
    return (list(reversed(kept)) if newest_first else kept), omitted


def _section(title: str, entries: list[str], budget: int, *, newest_first=False) -> tuple[list[str], int]:
    if not entries:
        return [], 0
    kept, omitted = _fit(entries, budget, newest_first=newest_first)
    lines = [f'## {title}', *kept]
    if omitted:
        lines.append(f'- 另有 {omitted} 条因摘要预算未展开，可按完整历史存档查看。')
    return lines, sum(len(entry) + 1 for entry in kept)


def render_summary(digest: HistoryDigest) -> str:
    lines = [f'<{SUMMARY_TAG}>', SUMMARY_PREAMBLE]
    failure_lines, _ = _section('失败与未决结果（优先保留原文）', digest.failures,
                                FAILURE_BUDGET_CHARS, newest_first=True)
    lines.extend(failure_lines)
    if digest.user_messages:
        # 用户在工具轮次之间给出的指令仍然有效，原文保留且不受摘要预算裁剪。
        lines.extend(['## 用户消息（原文保留，仍然有效）', *digest.user_messages])
    remaining = OTHER_BUDGET_CHARS
    notes = digest.notes[-NOTE_LIMIT:]
    for title, entries in (('已执行的副作用及结果', digest.effects),
                           ('动态查询结果摘录（重新查询结果可能不同）', digest.snapshots),
                           ('模型此前的结论与假设', notes),
                           ('已读取的内容（结果已从历史删除）', digest.reads)):
        section_lines, used = _section(title, entries, remaining)
        lines.extend(section_lines)
        remaining = max(0, remaining - used)
    if digest.reads:
        lines.append(REREAD_REMINDER)
    lines.extend(_omitted_lines(digest))
    lines.append(f'</{SUMMARY_TAG}>')
    return '\n'.join(lines)


def _omitted_lines(digest: HistoryDigest) -> list[str]:
    omitted = []
    if digest.superseded_observations:
        omitted.append(f'- 已被后续结果覆盖的页面观测 {digest.superseded_observations} 条（以最新上下文为准）')
    if digest.dropped_calls:
        omitted.append(f'- 成功且无新增信息的调用 {digest.dropped_calls} 个')
    if digest.dropped_messages:
        omitted.append(f'- 早期上下文更新与运行时提示 {digest.dropped_messages} 条（已并入最新上下文）')
    return ['## 已裁剪', *omitted] if omitted else []


def summarize_history(messages, registry, phase, result_refs) -> tuple[str, list[str]]:
    """把被移出的早期消息写成一条摘要，返回（摘要正文, 被移除的 tool_call_id）。"""
    digest = _collect(messages, registry, phase, result_refs or {})
    return render_summary(digest), digest.removed_call_ids
