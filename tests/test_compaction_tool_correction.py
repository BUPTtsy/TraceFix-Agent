"""G1 工具纠错回执与 G2 工具历史压缩在同一请求循环内联动。"""
import copy
import json

import pytest

pytest.importorskip('pydantic_ai')

from test_history_compaction import (FAILED_ASSERTION, TOOLS, ContextAssembler, Gateway, Output,
                                     TokenCounter, call, failure_section, response,
                                     tool_result, transport)
from tracefix.model.history import ModelProtocol, _history_batch
from tracefix.model.tool_correction import REJECTION_PREFIX, is_rejection
from tracefix.tools.core import ToolRegistry

REJECTED_ID = 'typo-1'
REJECTED_CALL = (REJECTED_ID, 'Raed', {'file_path': '/workspace/src/b.ts'})
SCRIPT = [
    ('read-1', 'Read', {'file_path': '/workspace/src/a.ts'}),
    ('bash-1', 'Bash', {'command': 'npm test'}),
    ('read-2', 'Read', {'file_path': '/workspace/src/b.ts'}),
    ('read-3', 'Read', {'file_path': '/workspace/src/c.ts'}),
    ('read-4', 'Read', {'file_path': '/workspace/src/d.ts'}),
    ('read-5', 'Read', {'file_path': '/workspace/src/e.ts'}),
]
REGISTRY = ToolRegistry(TOOLS)


async def run(monkeypatch, window, script):
    requests = transport(monkeypatch, [response(calls=[call(call_id, name, arguments)])
                                       for call_id, name, arguments in script] + [response()])
    audit = {'manifests': [], 'compactions': [], 'events': [], 'results': []}
    assembler = ContextAssembler(context_window=window, output_tokens=1, overhead_tokens=0,
                                 counter=TokenCounter(lambda text: len(text)))

    def on_compaction(record):
        audit['compactions'].append(copy.deepcopy(record))
        return {'history_ref': 'history.json', 'summary_ref': 'summary.txt'}

    result = await Gateway(key='ci').generate(Output, {'phase': 'DIAGNOSE', 'goal': '刷新后勾选状态丢失'},
        tools=TOOLS, tool_executor=lambda name, arguments, call_id: tool_result(name, arguments, content_size=60),
        context_assembler=assembler, on_compaction=on_compaction,
        on_context=lambda manifest, compacted: audit['manifests'].append(manifest),
        on_event=lambda kind, payload: audit['events'].append((kind, payload)),
        on_tool_result=lambda exchange, raw: audit['results'].append(raw))
    return result, requests, audit


def rejection_batch(messages):
    """返回包含被拒调用的 assistant 批次及其后续结果消息；已并入摘要时返回 None。"""
    for index, message in enumerate(messages):
        calls = message.get('tool_calls') or []
        if any(item['id'] == REJECTED_ID for item in calls):
            return calls, messages[index + 1:index + 1 + len(calls)]
    return None


def compaction_summary(messages):
    return next((message['content'] for message in messages if message['role'] == 'user'
                 and str(message['content']).startswith('<history_compaction>')), None)


@pytest.fixture
def keep_two_rounds(monkeypatch):
    monkeypatch.setenv('TRACEFIX_COMPACTION_KEEP_ROUNDS', '2')
    monkeypatch.setenv('TRACEFIX_COMPACTION_THRESHOLD', '0.75')


async def compacted_run(monkeypatch, position):
    script = [*SCRIPT[:position], REJECTED_CALL, *SCRIPT[position:]]
    _, _, calibration = await run(monkeypatch, 10 ** 7, script)
    assert calibration['compactions'] == []
    result, requests, audit = await run(monkeypatch, calibration['manifests'][-1]['request_tokens'], script)
    # 运行成功说明每次请求前 _ReceiptRoutes.restore 都还原了全部内部回执，未报“未还原”。
    assert result.value.answer == 42
    assert audit['compactions'], '达到阈值必须压缩'
    for request in requests:
        ModelProtocol._completed_history(request['messages'], REGISTRY, 'DIAGNOSE')
    audited = json.dumps([requests, audit['compactions'], audit['manifests'], audit['results']],
                         ensure_ascii=False, default=str) + str(audit['events'])
    assert REJECTION_PREFIX not in audited
    return requests


@pytest.mark.parametrize('position', [4, 5])
async def test_rejected_call_kept_after_compaction_passes_history_batch_replay(
        monkeypatch, keep_two_rounds, position):
    requests = await compacted_run(monkeypatch, position)
    kept = [rejection_batch(request['messages']) for request in requests
            if compaction_summary(request['messages']) is not None]
    kept = [batch for batch in kept if batch is not None]
    assert kept, '压缩后保留的近期轮次中应包含被拒调用'
    for calls, results in kept:
        assert is_rejection(results[0]['content'])
        assert _history_batch(calls, results, REGISTRY, 'DIAGNOSE', {}) == {REJECTED_ID: ('Raed', None)}


async def test_rejected_call_folded_into_summary_failure_section(monkeypatch, keep_two_rounds):
    requests = await compacted_run(monkeypatch, 1)
    final = requests[-1]['messages']
    assert rejection_batch(final) is None
    failures = failure_section(compaction_summary(final))
    assert REJECTED_ID in failures and 'Raed' in failures and 'ToolCallRejected' in failures
    assert FAILED_ASSERTION in failures
