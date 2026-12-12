"""请求内工具历史的选择性摘要压缩与缓存友好的消息排列。"""
import copy
import dataclasses
import json

import httpx
import pytest
from pydantic import BaseModel, ConfigDict

pytest.importorskip('pydantic_ai')

from tracefix.knowledge.assembler import ContextAssembler, TokenCounter
from tracefix.model import protocol
from tracefix.model.compaction import REREAD_REMINDER, CompactionSettings
from tracefix.model.gateway import Gateway, ModelError
from tracefix.model.history import ModelProtocol
from tracefix.model.prompts import serialize_request
from tracefix.runtime.contracts import Phase, digest
from tracefix.runtime.smoke import make_engine
from tracefix.tools.core import ToolRegistry, ToolSpec

PHASES = frozenset({Phase.DIAGNOSE})


class Output(BaseModel):
    model_config = ConfigDict(extra='forbid')
    answer: int


class PathInput(BaseModel):
    model_config = ConfigDict(extra='forbid')
    file_path: str


class PatternInput(BaseModel):
    model_config = ConfigDict(extra='forbid')
    pattern: str


class CommandInput(BaseModel):
    model_config = ConfigDict(extra='forbid')
    command: str


READ = ToolSpec('Read', '读取文件', PathInput, phases=PHASES, side_effect='read', parallel_safe=True,
                rereadable=True)
GREP = ToolSpec('Grep', '搜索源码', PatternInput, phases=PHASES, side_effect='read', parallel_safe=True,
                rereadable=True)
BASH = ToolSpec('Bash', '执行命令', CommandInput, phases=PHASES, side_effect='write',
                idempotency_key=digest)
TOOLS = [READ, GREP, BASH]
FAILED_ASSERTION = 'AssertionError: expected checkbox to be checked'


def call(call_id, name, arguments):
    return {'id': call_id, 'type': 'function',
            'function': {'name': name, 'arguments': json.dumps(arguments)}}


def response(content='{"answer":42}', *, calls=None):
    message = {'role': 'assistant', 'content': content}
    if calls:
        message['tool_calls'] = calls
    return httpx.Response(200, json={'id': 'r', 'object': 'chat.completion', 'created': 0,
        'model': 'revision', 'usage': {'prompt_tokens': 5, 'completion_tokens': 3, 'total_tokens': 8},
        'choices': [{'index': 0, 'finish_reason': 'tool_calls' if calls else 'stop', 'message': message}]})


def transport(monkeypatch, responses):
    monkeypatch.setenv('TRACEFIX_STREAM', 'false')
    requests = []

    async def handle(request):
        requests.append(json.loads(request.content))
        return responses.pop(0)

    def client(boundary):
        return httpx.AsyncClient(transport=protocol.BoundaryTransport(
            httpx.MockTransport(handle), boundary), event_hooks={
                'request': [boundary.before], 'response': [boundary.received]})

    monkeypatch.setattr(protocol, 'create_http_client', client)
    return requests


SCRIPT = [
    ('read-1', 'Read', {'file_path': '/workspace/src/a.ts'}, 'assistant 认为状态在 a.ts 初始化'),
    ('grep-1', 'Grep', {'pattern': 'useTodoStore'}, None),
    ('bash-1', 'Bash', {'command': 'npm test'}, '测试失败，怀疑刷新后未恢复勾选状态'),
    ('read-2', 'Read', {'file_path': '/workspace/src/b.ts'}, None),
    ('read-3', 'Read', {'file_path': '/workspace/src/c.ts'}, None),
    ('read-4', 'Read', {'file_path': '/workspace/src/d.ts'}, None),
]


def tool_result(name, arguments, *, content_size):
    if name == 'Read':
        marker = 'CONTENT-' + arguments['file_path'].rsplit('/', 1)[-1]
        return {'content': (marker + ' ') * content_size, 'start_line': 1, 'end_line': 40}
    if name == 'Grep':
        return {'matches': [{'path': f'/workspace/src/{index}.ts', 'line': index} for index in range(7)]}
    output = '\n'.join(f'test {index} ok' for index in range(30)) + '\n' + FAILED_ASSERTION
    return {'passed': False, 'exit_code': 1, 'output': output}


async def run_script(monkeypatch, *, window, content_size=60, script=SCRIPT, provider=None, executed=None):
    responses = [response(note, calls=[call(call_id, name, arguments)])
                 for call_id, name, arguments, note in script] + [response()]
    requests = transport(monkeypatch, responses)
    manifests, compactions = [], []
    assembler = ContextAssembler(context_window=window, output_tokens=1, overhead_tokens=0,
                                 counter=TokenCounter(lambda text: len(text)))

    def execute(name, arguments, call_id):
        if executed is not None:
            executed.append(call_id)
        return tool_result(name, arguments, content_size=content_size)

    def on_compaction(record):
        compactions.append(copy.deepcopy(record))
        return {'history_ref': f'history-{len(compactions)}.json',
                'summary_ref': f'summary-{len(compactions)}.txt'}

    options = {'context_provider': provider} if provider else {}
    result = await Gateway(key='ci').generate(Output, {'phase': 'DIAGNOSE', 'goal': '刷新后勾选状态丢失'},
        tools=TOOLS, tool_executor=execute, context_assembler=assembler,
        on_context=lambda manifest, compacted: manifests.append(manifest),
        on_compaction=on_compaction, **options)
    return result, requests, manifests, compactions


def tool_call_ids(messages):
    return [item['id'] for message in messages for item in message.get('tool_calls') or ()]


async def calibrated_window(monkeypatch):
    _, _, manifests, compactions = await run_script(monkeypatch, window=10 ** 7)
    assert compactions == []
    return manifests


@pytest.fixture
def keep_two_rounds(monkeypatch):
    monkeypatch.setenv('TRACEFIX_COMPACTION_KEEP_ROUNDS', '2')
    monkeypatch.setenv('TRACEFIX_COMPACTION_THRESHOLD', '0.75')


async def test_threshold_triggers_selective_compaction_instead_of_context_window_error(
        monkeypatch, keep_two_rounds):
    manifests = await calibrated_window(monkeypatch)
    window = manifests[-1]['request_tokens']
    result, requests, sent, compactions = await run_script(monkeypatch, window=window)
    assert result.value.answer == 42
    assert compactions, '达到阈值时必须在发送前压缩'
    assert all(manifest['request_tokens'] <= window - 1 for manifest in sent)
    record = compactions[-1]
    assert record['tokens_after'] < record['tokens_before']
    compacted_index = next(index for index, manifest in enumerate(sent) if 'history_compaction' in manifest)
    audit = sent[compacted_index]['history_compaction']
    assert audit['summary_ref'].startswith('summary-') and audit['history_ref'].startswith('history-')
    assert audit['removed_tool_call_ids'] == compactions[0]['removed_tool_call_ids']
    assert audit['tokens_before'] == compactions[0]['tokens_before']


async def test_read_results_are_dropped_with_reread_hint_and_failures_lead_summary(
        monkeypatch, keep_two_rounds):
    manifests = await calibrated_window(monkeypatch)
    _, requests, _, compactions = await run_script(monkeypatch, window=manifests[-1]['request_tokens'])
    final = requests[-1]['messages']
    summary = final[2]
    assert summary['role'] == 'user' and '<history_compaction>' in summary['content']
    text = summary['content']
    assert REREAD_REMINDER in text
    assert '/workspace/src/a.ts' in text and 'useTodoStore' in text and '7' in text
    assert FAILED_ASSERTION in text
    assert text.index(FAILED_ASSERTION) < text.index('/workspace/src/a.ts')
    assert text.index('## 失败') < text.index('## 模型此前') < text.index('## 已读取')
    assert 'npm test' in text
    assert '怀疑刷新后未恢复勾选状态' in text
    rendered = json.dumps(final, ensure_ascii=False)
    assert 'CONTENT-a.ts' not in rendered and 'CONTENT-b.ts' not in rendered
    assert record_removed(compactions[-1]) == ['read-1', 'grep-1', 'bash-1', 'read-2']


def record_removed(record):
    return record['removed_tool_call_ids']


async def test_recent_rounds_are_kept_verbatim_and_protocol_replays(monkeypatch, keep_two_rounds):
    manifests = await calibrated_window(monkeypatch)
    _, requests, _, compactions = await run_script(monkeypatch, window=manifests[-1]['request_tokens'])
    final = requests[-1]['messages']
    full_history = compactions[-1]['messages']
    assert final[3:] == full_history[-4:]
    assert tool_call_ids(final) == ['read-3', 'read-4']
    tool_ids = [message['tool_call_id'] for message in final if message['role'] == 'tool']
    assert tool_ids == ['read-3', 'read-4']
    ModelProtocol._completed_history(final, ToolRegistry(TOOLS), 'DIAGNOSE')


async def test_context_window_error_only_when_still_over_window_after_compaction(
        monkeypatch, keep_two_rounds):
    manifests = await calibrated_window(monkeypatch)
    window = manifests[0]['request_tokens'] + 200
    with pytest.raises(ModelError) as raised:
        await run_script(monkeypatch, window=window, content_size=400)
    assert raised.value.category == 'context_window'


async def test_successive_requests_share_byte_identical_prefix_and_append_updates(monkeypatch):
    executed = []

    def provider():
        if not executed:
            return {'phase': 'DIAGNOSE', 'goal': 'g', 'observation': {'id': 'first'},
                    'working_memory': {'progress': [{'id': 'a', 'text': 'a'}]}}
        return {'phase': 'DIAGNOSE', 'goal': 'g', 'observation': {'id': 'second'},
                'working_memory': {'progress': [{'id': 'a', 'text': 'a'}, {'id': 'b', 'text': 'b'}]}}

    script = SCRIPT[:3]
    _, requests, manifests, compactions = await run_script(
        monkeypatch, window=10 ** 7, script=script, provider=provider, executed=executed)
    assert compactions == []
    encoded = [[json.dumps(message, ensure_ascii=False, sort_keys=True) for message in request['messages']]
               for request in requests]
    for previous, following in zip(encoded, encoded[1:]):
        assert following[:len(previous)] == previous
    updates = [message for message in requests[-1]['messages'][2:] if message['role'] == 'user']
    assert len(updates) == 1
    update = json.loads(updates[0]['content'])['context_update']
    assert update['changed']['observation'] == {'id': 'second'}
    assert {item['id'] for item in update['changed']['working_memory']['progress']} == {'a', 'b'}
    assert 'goal' not in update['changed']
    first_context = json.loads(requests[0]['messages'][1]['content'])['context']
    assert first_context['observation'] == {'id': 'first'}


async def test_compaction_rebuilds_prefix_with_latest_context(monkeypatch, keep_two_rounds):
    manifests = await calibrated_window(monkeypatch)
    executed = []

    def provider():
        return {'phase': 'DIAGNOSE', 'goal': '刷新后勾选状态丢失', 'observation': {'id': len(executed)}}

    _, requests, _, compactions = await run_script(
        monkeypatch, window=manifests[-1]['request_tokens'] + 2000, provider=provider, executed=executed)
    assert compactions
    first_compacted = next(index for index, request in enumerate(requests)
                           if '<history_compaction>' in json.dumps(request['messages'], ensure_ascii=False))
    compacted = requests[first_compacted]['messages']
    assert json.loads(compacted[1]['content'])['context']['observation']['id'] == first_compacted
    assert not any('context_update' in str(message.get('content')) for message in compacted[2:])
    assert compacted[0] == requests[0]['messages'][0]
    previous = requests[first_compacted - 1]['messages']
    assert any('context_update' in str(message.get('content')) for message in previous[2:])


def test_summary_keeps_effects_and_counts_superseded_observations():
    from tracefix.model.compaction import summarize_history
    click = ToolSpec('browser.click', '点击', CommandInput, phases=PHASES, side_effect='external',
                     idempotency_key=digest)
    registry = ToolRegistry(TOOLS + [click])
    messages = [
        {'role': 'assistant', 'content': None, 'tool_calls': [call('bash-ok', 'Bash', {'command': 'git apply'})]},
        {'role': 'tool', 'tool_call_id': 'bash-ok', 'name': 'Bash',
         'content': json.dumps({'passed': True, 'exit_code': 0, 'output': 'applied', 'files_changed': ['a.ts']})},
        {'role': 'assistant', 'content': None, 'tool_calls': [call('click-1', 'BrowserClick', {'command': 'x'})]},
        {'role': 'tool', 'tool_call_id': 'click-1', 'name': 'BrowserClick',
         'content': json.dumps({'executed': True, 'observation_ref': 'obs-1', 'observation': {'snapshot': 'old'}})},
    ]
    summary = summarize_history(messages, registry, 'DIAGNOSE', {})
    text, removed = summary.text, summary.removed_call_ids
    assert removed == ['bash-ok', 'click-1']
    assert '## 已执行的副作用' in text and 'git apply' in text and 'a.ts' in text
    assert 'obs-1' in text and 'old' not in text
    assert '已被后续结果覆盖的页面观测 1 条' in text
    assert REREAD_REMINDER not in text


def test_serialize_request_places_volatile_fields_last():
    text = serialize_request(Output, {'working_memory': {'a': 1}, 'job_memory': {'b': 2},
                                      'observation': {'id': 1}, 'goal': 'g', 'zeta': 'z'})
    keys = list(json.loads(text)['context'])
    assert keys[0] == 'goal'
    assert keys.index('zeta') < keys.index('observation')
    assert set(keys[-3:]) == {'observation', 'working_memory', 'job_memory'}


def test_compaction_settings_validate_configuration(monkeypatch):
    monkeypatch.delenv('TRACEFIX_COMPACTION_THRESHOLD', raising=False)
    monkeypatch.delenv('TRACEFIX_COMPACTION_KEEP_ROUNDS', raising=False)
    assert CompactionSettings.from_env() == CompactionSettings(threshold=0.75, keep_rounds=4)
    monkeypatch.setenv('TRACEFIX_COMPACTION_THRESHOLD', '1.5')
    with pytest.raises(ValueError, match='TRACEFIX_COMPACTION_THRESHOLD'):
        CompactionSettings.from_env()


def test_engine_records_compaction_artifacts_and_event(tmp_path):
    engine, state = make_engine(tmp_path / 'run')
    history = [{'role': 'system', 'content': 's'}, {'role': 'user', 'content': 'c'}]
    refs = engine.record_history_compaction(state, {
        'messages': history, 'summary': '<history_compaction>摘要</history_compaction>',
        'tokens_before': 900, 'tokens_after': 300, 'removed_tool_call_ids': ['read-1'],
        'kept_rounds': 2, 'logical_exchange_id': 'exchange'})
    assert engine.get(state, refs['history_ref']) == history
    summary = engine.artifacts.read(state.scope_id, state.run_id, refs['summary_ref']).decode('utf-8')
    assert '摘要' in summary
    assert refs['summary_ref'] in state.compaction_refs
    event = [item for item in engine.store.trace(state.run_id, state.scope_id)
             if item['type'] == 'context.compacted'][-1]
    payload = event['payload']
    assert payload['reason'] == 'tool_history'
    assert payload['tokens_before'] == 900 and payload['tokens_after'] == 300
    assert payload['removed_tool_call_ids'] == ['read-1']
    assert payload['summary_ref'] == refs['summary_ref'] and payload['history_ref'] == refs['history_ref']


def bash_receipt(call_id, result):
    return json.dumps({'call_id': call_id, 'name': 'Bash', 'result': result, 'isError': False,
                       'executed': True}, ensure_ascii=False)


def one_round(call_id, name, arguments, content):
    return [{'role': 'assistant', 'content': None, 'tool_calls': [call(call_id, name, arguments)]},
            {'role': 'tool', 'tool_call_id': call_id, 'name': name, 'content': content}]


def failure_section(text):
    start = text.index('## 失败')
    following = [text.index(marker, start + 1) for marker in ('\n## ', f'</{"history_compaction"}>')
                 if marker in text[start + 1:]]
    return text[start:min(following)]


def test_short_single_line_failure_assertion_is_kept_in_failure_section():
    from tracefix.model.compaction import summarize_history
    messages = one_round('bash-short', 'Bash', {'command': 'npm test'},
                         bash_receipt('bash-short', {'passed': False, 'exit_code': 1, 'output': FAILED_ASSERTION}))
    text = summarize_history(messages, ToolRegistry(TOOLS), 'DIAGNOSE', {}).text
    assert FAILED_ASSERTION in failure_section(text)


async def test_externalized_bash_failure_stays_in_failure_section_with_assertion_and_tail():
    from tracefix.model.compaction import summarize_history
    from tracefix.tools.core import ToolPipeline
    output = '\n'.join([*(f'test {index} ok' for index in range(400)), FAILED_ASSERTION,
                        *(f'teardown {index}' for index in range(40))])

    async def operation(name, intent, perform, *, idempotency_key):
        return await perform()

    files = {}
    bounded_bash = dataclasses.replace(BASH, output_limit_tokens=300)
    pipeline = ToolPipeline(ToolRegistry([READ, GREP, bounded_bash]), {'Bash': lambda arguments, call_id: {
        'passed': False, 'exit_code': 1, 'output': output}}, Phase.DIAGNOSE, operation=operation,
        store_artifact=lambda value: 'full.json',
        store_result_file=lambda text: files.setdefault('result.txt', text) and 'result.txt')
    result = await pipeline.execute('Bash', {'command': 'npm test'}, 'bash-long')
    assert result.truncated and 'result_file' in result.result
    messages = one_round('bash-long', 'Bash', {'command': 'npm test'}, result.to_content())
    text = summarize_history(messages, ToolRegistry(TOOLS), 'DIAGNOSE', {}).text
    failures = failure_section(text)
    assert FAILED_ASSERTION in failures and 'teardown 39' in failures
    assert '"exit_code":1' in failures and 'result.txt' in failures
    assert '## 已执行的副作用' not in text


def test_real_user_messages_are_kept_verbatim_and_context_updates_are_folded():
    from tracefix.model.compaction import summarize_history
    from tracefix.model.prompts import serialize_context_update
    from tracefix.model.timeline import runtime_message_digest
    constraint = '约束：不要修改 package.json，只改 src 目录'
    update = {'role': 'user', 'content': serialize_context_update({'observation': {'id': 'second-observation'}}, [])}
    messages = [*one_round('read-1', 'Read', {'file_path': '/workspace/a.ts'}, json.dumps({'content': 'a'})),
                {'role': 'user', 'content': constraint}, update,
                *one_round('read-2', 'Read', {'file_path': '/workspace/b.ts'}, json.dumps({'content': 'b'}))]
    text = summarize_history(messages, ToolRegistry(TOOLS), 'DIAGNOSE', {},
                             runtime_digests=frozenset({runtime_message_digest(update)})).text
    assert constraint in text
    assert 'second-observation' not in text
    assert '早期上下文更新与运行时提示 1 条' in text


def interrupted_history(context):
    history = [{'role': 'system', 'content': 'ORIGINAL-SYSTEM-OF-INTERRUPTED-REQUEST'},
               {'role': 'user', 'content': serialize_request(Output, context)}]
    for call_id, name, arguments, _ in SCRIPT:
        history.extend(one_round(call_id, name, arguments,
                                 json.dumps(tool_result(name, arguments, content_size=60), ensure_ascii=False)))
    return history


async def resume(monkeypatch, context, history, window, **options):
    requests = transport(monkeypatch, [response(calls=[call('read-9', 'Read', {'file_path': '/workspace/z.ts'})]),
                                       response()])
    manifests = []
    assembler = ContextAssembler(context_window=window, output_tokens=1, overhead_tokens=0,
                                 counter=TokenCounter(lambda text: len(text)))
    await Gateway(key='ci').generate(Output, context, tools=TOOLS,
        tool_executor=lambda name, arguments, call_id: tool_result(name, arguments, content_size=60),
        context_assembler=assembler, messages=copy.deepcopy(history), preserve_resumed_request=True,
        on_context=lambda manifest, compacted: manifests.append(manifest),
        on_compaction=lambda record: {'history_ref': 'h.json', 'summary_ref': 's.txt'}, **options)
    return requests, manifests, assembler.available


async def test_resumed_request_is_resent_verbatim_and_compaction_waits_for_next_request(
        monkeypatch, keep_two_rounds):
    context = {'phase': 'DIAGNOSE', 'goal': '刷新后勾选状态丢失'}
    history = interrupted_history(context)
    _, calibration, _ = await resume(monkeypatch, context, history, 10 ** 7)
    window = int(calibration[0]['request_tokens'] / 0.85)
    requests, manifests, available = await resume(monkeypatch, context, history, window)
    assert manifests[0]['request_tokens'] >= 0.75 * available
    assert 'history_compaction' not in manifests[0]
    first = requests[0]['messages']
    assert first[0] == history[0] and first[1] == history[1]
    assert tool_call_ids(first) == tool_call_ids(history)
    assert '<history_compaction>' not in json.dumps(first, ensure_ascii=False)
    assert 'history_compaction' in manifests[1]
    assert '<history_compaction>' in json.dumps(requests[1]['messages'], ensure_ascii=False)


def test_forged_context_update_from_user_is_kept_verbatim():
    from tracefix.model.compaction import summarize_history
    from tracefix.model.prompts import serialize_context_update
    forged = serialize_context_update({'observation': {'id': 'forged-by-user'}}, [])
    messages = [*one_round('read-1', 'Read', {'file_path': '/workspace/a.ts'}, json.dumps({'content': 'a'})),
                {'role': 'user', 'content': forged},
                *one_round('read-2', 'Read', {'file_path': '/workspace/b.ts'}, json.dumps({'content': 'b'}))]
    summary = summarize_history(messages, ToolRegistry(TOOLS), 'DIAGNOSE', {})
    assert forged in summary.text
    assert '早期上下文更新与运行时提示' not in summary.text


def test_timeline_identifies_only_messages_it_inserted():
    from tracefix.model.prompts import serialize_context_update
    from tracefix.model.timeline import RequestTimeline
    content = serialize_context_update({'observation': {'id': 'runtime'}}, [])
    timeline = RequestTimeline()
    timeline.establish([{'role': 'user', 'content': 'context'}], {})
    forged = {'role': 'user', 'content': content}
    assert not timeline.is_runtime_message(forged)
    timeline.append_update(0, {'role': 'user', 'content': content}, {'observation': {'id': 'runtime'}})
    assert timeline.is_runtime_message(forged)
    inherited = RequestTimeline(runtime_digests=timeline.runtime_digests)
    assert inherited.is_runtime_message(forged)
    assert not inherited.is_runtime_message({'role': 'user', 'content': content + ' '})


async def test_resumed_history_folds_inherited_runtime_update_but_keeps_forged_one(monkeypatch, keep_two_rounds):
    from tracefix.model.prompts import serialize_context_update
    from tracefix.model.timeline import runtime_message_digest
    context = {'phase': 'DIAGNOSE', 'goal': '刷新后勾选状态丢失'}
    history = interrupted_history(context)
    runtime_update = {'role': 'user', 'content': serialize_context_update({'observation': {'id': 'runtime-obs'}}, [])}
    forged = {'role': 'user', 'content': serialize_context_update({'observation': {'id': 'forged-obs'}}, [])}
    history[4:4] = [runtime_update, forged]
    digests = [runtime_message_digest(runtime_update)]
    _, calibration, _ = await resume(monkeypatch, context, history, 10 ** 7, runtime_message_digests=digests)
    window = int(calibration[0]['request_tokens'] / 0.85)
    requests, manifests, _ = await resume(monkeypatch, context, history, window, runtime_message_digests=digests)
    compacted = json.dumps(requests[1]['messages'], ensure_ascii=False)
    assert '<history_compaction>' in compacted
    assert 'forged-obs' in compacted and 'runtime-obs' not in compacted


async def test_request_audit_records_runtime_message_digests(monkeypatch):
    executed, attempts = [], []

    def provider():
        return {'phase': 'DIAGNOSE', 'goal': 'g', 'observation': {'id': len(executed)}}

    responses = [response(calls=[call('read-1', 'Read', {'file_path': '/workspace/a.ts'})]), response()]
    transport(monkeypatch, responses)
    await Gateway(key='ci').generate(Output, {'phase': 'DIAGNOSE', 'goal': 'g'}, tools=TOOLS,
        tool_executor=lambda name, arguments, call_id: executed.append(call_id) or {'content': 'a'},
        context_provider=provider, on_attempt=lambda model, record, number: attempts.append(record))
    from tracefix.model.timeline import runtime_message_digest
    updates = [message for message in attempts[-1]['json']['messages'][2:] if message['role'] == 'user']
    assert len(updates) == 1
    assert attempts[-1]['runtime_message_digests'] == [runtime_message_digest(updates[0])]


def failure_round(call_id, fields):
    receipt = {'call_id': call_id, 'name': 'Bash', 'isError': True, 'executed': True,
               'error': {'message': f'{call_id} 命令失败：exit 1'}, 'result': {'passed': False, 'exit_code': 1, **fields}}
    return one_round(call_id, 'Bash', {'command': f'npm test -- {call_id}'}, json.dumps(receipt, ensure_ascii=False))


def test_every_failure_is_kept_when_newest_failure_alone_exceeds_budget():
    from tracefix.model.compaction import FAILURE_BUDGET_CHARS, summarize_history
    huge_fields = {f'log{index}': '\n'.join(f'log{index} line {line} ' + 'x' * 60 for line in range(400))
                   + f'\nlog{index} END'
                   for index in range(12)}
    messages = [*failure_round('bash-old-1', {'output': 'old-1 tail ' + FAILED_ASSERTION}),
                *failure_round('bash-old-2', {'output': 'old-2 tail AssertionError: second'}),
                *failure_round('bash-huge', huge_fields)]
    summary = summarize_history(messages, ToolRegistry(TOOLS), 'DIAGNOSE', {})
    failures = failure_section(summary.text)
    for call_id in ('bash-old-1', 'bash-old-2', 'bash-huge'):
        assert f'[Bash call_id={call_id}]' in failures
        assert f'{call_id} 命令失败' in failures
    assert FAILED_ASSERTION in failures and 'AssertionError: second' in failures
    assert 'log11 END' in failures
    assert '因摘要预算未展开' not in failures
    assert len(failures) <= FAILURE_BUDGET_CHARS + 1000


LONG_A = 'A-START ' + 'a' * 9000 + ' A-END'
LONG_B = 'B-START ' + 'b' * 9000 + ' B-END'
LATEST = 'L-START ' + 'l' * 9000 + ' L-END'


def user_history():
    reads = [one_round(f'read-{index}', 'Read', {'file_path': f'/workspace/{index}.ts'},
                       json.dumps({'content': str(index)})) for index in range(3)]
    return [*reads[0], {'role': 'user', 'content': LONG_A}, *reads[1],
            {'role': 'user', 'content': LONG_B}, *reads[2], {'role': 'user', 'content': LATEST}]


def test_latest_user_message_stays_verbatim_and_earlier_ones_are_truncated_with_refs():
    from tracefix.model.compaction import summarize_history, user_messages_to_archive
    messages = user_history()
    assert user_messages_to_archive(messages, newer_user_follows=False) == [LONG_A, LONG_B]
    refs = {digest(LONG_A): '0007_用户消息原文.txt', digest(LONG_B): '0008_用户消息原文.txt'}
    summary = summarize_history(messages, ToolRegistry(TOOLS), 'DIAGNOSE', {}, user_message_refs=refs)
    assert LATEST in summary.text
    assert LONG_A not in summary.text and LONG_B not in summary.text
    for marker in ('A-START', 'A-END', 'B-START', 'B-END', '0007_用户消息原文.txt', '0008_用户消息原文.txt'):
        assert marker in summary.text
    assert summary.text.count('已截断') == 2
    assert LATEST in summary.user_section and 'A-START' in summary.user_section


def test_user_messages_within_budget_are_not_truncated():
    from tracefix.model.compaction import summarize_history, user_messages_to_archive
    messages = [*one_round('read-1', 'Read', {'file_path': '/workspace/a.ts'}, json.dumps({'content': 'a'})),
                {'role': 'user', 'content': '只改 src'}, {'role': 'user', 'content': '不要动 package.json'}]
    assert user_messages_to_archive(messages, newer_user_follows=True) == []
    text = summarize_history(messages, ToolRegistry(TOOLS), 'DIAGNOSE', {}).text
    assert '只改 src' in text and '不要动 package.json' in text and '已截断' not in text


async def run_user_history(monkeypatch, window, *, latest=LATEST):
    history = [{'role': 'system', 'content': 's'},
               {'role': 'user', 'content': serialize_request(Output, {'phase': 'DIAGNOSE', 'goal': 'g'})},
               *user_history()[:-1], {'role': 'user', 'content': latest}]
    requests = transport(monkeypatch, [response()])
    archived, manifests = [], []
    assembler = ContextAssembler(context_window=window, output_tokens=1, overhead_tokens=0,
                                 counter=TokenCounter(lambda text: len(text)))

    def archive(text):
        archived.append(text)
        return f'{len(archived):04d}_用户消息原文.txt'

    await Gateway(key='ci').generate(Output, {'phase': 'DIAGNOSE', 'goal': 'g'}, tools=TOOLS,
        tool_executor=lambda *args: pytest.fail('不应执行工具'), context_assembler=assembler,
        messages=history, on_user_message_archive=archive,
        on_context=lambda manifest, compacted: manifests.append(manifest),
        on_compaction=lambda record: {'history_ref': 'h.json', 'summary_ref': 's.txt'})
    return requests, archived, manifests


async def test_long_earlier_user_messages_are_archived_and_request_fits(monkeypatch, keep_two_rounds):
    monkeypatch.setenv('TRACEFIX_COMPACTION_KEEP_ROUNDS', '1')
    _, _, calibration = await run_user_history(monkeypatch, 10 ** 7)
    window = calibration[0]['request_tokens'] - 6000
    requests, archived, manifests = await run_user_history(monkeypatch, window)
    sent = json.dumps(requests[0]['messages'], ensure_ascii=False)
    assert manifests[0]['request_tokens'] <= window
    assert archived == [LONG_A, LONG_B]
    assert LATEST in sent and LONG_A not in sent and '0001_用户消息原文.txt' in sent


async def test_window_error_reports_user_messages_when_they_fill_the_window(monkeypatch, keep_two_rounds):
    huge = 'U' * 60000
    with pytest.raises(ModelError) as raised:
        await run_user_history(monkeypatch, 30000, latest=huge)
    details = raised.value.details
    assert raised.value.category == 'context_window'
    assert details['reason'] == 'user_messages_fill_window'
    assert details['user_message_tokens'] >= len(huge)
    assert 'user_messages' in details['protected_blocks']
