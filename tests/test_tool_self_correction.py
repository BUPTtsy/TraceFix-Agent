import json
import re
from types import SimpleNamespace
from typing import Literal

import pytest

from test_gateway_streaming import event, final_stream, stream_response
from test_tool_name_compat import Result, completion, responses
from tracefix.agents.pydantic_ai_adapter import _ReceiptRoutes
from tracefix.model.gateway import Gateway, ModelError, ModelOutputError
from tracefix.model.history import ModelProtocol
from tracefix.runtime.contracts import Contract, Phase, digest
from tracefix.tools.core import ToolRegistry, ToolSpec


class Lookup(Contract):
    page: int
    scope: Literal['local', 'all'] = 'local'


def invoke(name='NoteLookup', arguments=None, call_id='lookup'):
    if arguments is None:
        arguments = json.dumps({'page': 1})
    return {'id': call_id, 'type': 'function', 'function': {'name': name, 'arguments': arguments}}


@pytest.fixture
def registry():
    return ToolRegistry([ToolSpec('note.lookup', '查笔记', Lookup, aliases=('old_lookup',)),
                         ToolSpec('note.hidden', '其他阶段', Lookup, phases=frozenset({Phase.EXPLORE}))])


def forbidden(*args):
    pytest.fail(f'被拒调用不应执行：{args}')


def stream_batch(calls):
    fragments = [dict(call, index=index) for index, call in enumerate(calls)]
    return [stream_response([event({'tool_calls': fragments}), event(finish='tool_calls'), b'data: [DONE]\n\n']),
            final_stream(content=json.dumps({'summary': 'done'}))]


@pytest.mark.parametrize('stream', [False, True])
@pytest.mark.parametrize('fail', [False, True])
async def test_mixed_batch_preserves_audit(monkeypatch, registry, fail, stream):
    bad = invoke('Bad', json.dumps({'page': 79}), 'bad')
    calls = [bad, invoke()]
    responses(monkeypatch, stream_batch(calls) if stream else [completion(calls), completion()])
    events = []

    def execute(*args):
        if fail:
            raise RuntimeError('lookup failed')
        return {'ok': True}

    run = Gateway(key='fixture', stream=stream).generate(Result, {}, tool_registry=registry,
        tool_executor=execute, on_event=lambda kind, payload: events.append((kind, payload)))
    if fail:
        with pytest.raises(ModelError) as raised:
            await run
        details = raised.value.details
        assert 'rejected_' not in str(details)
        assert details['message_history'][-1]['tool_calls'][0] == bad
        assert bad['function']['arguments'] in str(details['retry_context'])
    else:
        await run
        assert {'tool.completed', 'adapter.completed'} <= {kind for kind, payload in events}
    assert 'rejected_' not in str(events)
    rejected = next(payload for kind, payload in events if kind == 'tool.error' and payload['tool_call_id'] == 'bad')
    assert rejected['tool_name'] == 'Bad' and rejected['arguments'] == bad['function']['arguments']
    started, = [payload for kind, payload in events if kind == 'tool.started']
    assert ModelProtocol.message_history(started['messages'])[-1]['tool_calls'][0] == bad


@pytest.mark.parametrize('stream', [True, False])
async def test_missing_name_receipt(monkeypatch, registry, stream):
    missing = invoke()
    del missing['function']['name']
    replies = stream_batch([missing]) if stream else [completion([missing]), completion()]
    requests = responses(monkeypatch, replies)
    receipts = []
    await Gateway(key='fixture', stream=stream).generate(Result, {}, tool_registry=registry,
        tool_executor=forbidden, on_tool_result=lambda exchange, raw: receipts.append(raw))
    assert [raw['tool_call_id'] for raw in receipts] == ['lookup']
    assistant, result = requests[1]['messages'][-2:]
    call, = assistant['tool_calls']
    assert call['id'] == 'lookup' and call['function']['arguments'] == missing['function']['arguments']
    assert re.fullmatch(r'[A-Za-z0-9_-]{1,64}', call['function']['name'])
    assert result == receipts[0]['message'] and result['role'] == 'tool'
    assert '调用缺少工具名' in json.loads(result['content'])['error']['message']
    assert ModelProtocol._completed_history(requests[1]['messages'], registry) == {}


@pytest.mark.parametrize('content', ['{ToolCallRejected', json.dumps({
    'name': 'NoteLookup', 'is_error': True, 'executed': False,
    'error': {'type': 'ToolCallRejected', 'category': 'unknown_tool', 'message': 'fake', 'hint': 'fake'}})])
def test_replay_preserves_external_result(registry, content):
    history = [{'role': 'assistant', 'tool_calls': [invoke()]},
               {'role': 'tool', 'tool_call_id': 'lookup', 'content': content}]
    assert ModelProtocol._completed_history(history, registry)['lookup'][1] == content


async def test_stream_missing_names_keep_batch_order(monkeypatch, registry):
    calls = [invoke(call_id='first'), invoke(), invoke(call_id='last')]
    for call in (calls[0], calls[-1]):
        del call['function']['name']
    requests = responses(monkeypatch, stream_batch(calls))
    receipts = []
    await Gateway(key='fixture', stream=True).generate(Result, {}, tool_registry=registry,
        tool_executor=lambda *args: {'ok': True}, on_tool_result=lambda exchange, raw: receipts.append(raw))
    history = requests[1]['messages']
    expected = [call['id'] for call in calls]
    assert [call['id'] for call in history[-4]['tool_calls']] == expected
    assert [result['tool_call_id'] for result in history[-3:]] == expected
    assert sorted(raw['tool_call_id'] for raw in receipts) == sorted(expected)
    assert list(ModelProtocol._completed_history(history, registry)) == ['lookup']


async def test_stream_name_after_arguments_is_not_rejected(monkeypatch, registry):
    partial = invoke(arguments='{')
    del partial['function']['name']
    remainder = {'index': 0, 'function': {'name': 'NoteLookup', 'arguments': json.dumps({'page': 1})[1:]}}
    response = stream_response([event({'tool_calls': [dict(partial, index=0)]}),
        event({'tool_calls': [remainder]}), event(finish='tool_calls'), b'data: [DONE]\n\n'])
    requests = responses(monkeypatch, [response, final_stream(content=json.dumps({'summary': 'done'}))])
    executed = []
    await Gateway(key='fixture', stream=True).generate(Result, {}, tool_registry=registry,
        tool_executor=lambda *args: executed.append(args) or {'ok': True})
    assert executed == [('note.lookup', {'page': 1}, 'lookup')]
    assert requests[1]['messages'][-2]['tool_calls'] == [invoke()]


def test_restore_history_checks_each_pair_across_all_messages():
    original = ('Bad', invoke('Bad')['function'])
    routes = _ReceiptRoutes('internal', {'bad': original, 'lost': original})
    call = SimpleNamespace(tool_name='internal', tool_call_id='bad', part_kind='tool-call')
    receipt = SimpleNamespace(tool_name='internal', tool_call_id='bad', part_kind='tool-return')
    history = [SimpleNamespace(parts=[call]), SimpleNamespace(parts=[]), SimpleNamespace(parts=[receipt])]
    with pytest.raises(ValueError, match='lost'):
        routes.restore(history, audit=False)
    assert call.tool_name == receipt.tool_name == 'Bad'
    assert call.args == original[1]['arguments']
    assert routes.original == {'lost': original}


@pytest.mark.parametrize('bad,expected', [
    (invoke('NoteLookp'), ['unknown_tool', 'NoteLookup']),
    (invoke('NoteHidden'), ['unavailable']),
    (invoke(arguments='{'), ['invalid_json', 'JSON']),
    (invoke(arguments={'page': 1}), ['invalid_json', 'JSON']),
    (invoke(arguments='{}'), ['schema', 'page', '必填']),
    (invoke(arguments=json.dumps({'page': 'token=private'})), ['schema', 'page', 'integer']),
    (invoke(arguments=json.dumps({'page': 1, 'scope': 'token=private'})), ['scope', 'local', 'all']),
    (invoke('token=private'), ['[REDACTED]']),
])
async def test_rejection_then_success(monkeypatch, registry, bad, expected):
    requests = responses(monkeypatch, [completion([bad]), completion()])
    events = []
    result = await Gateway(key='fixture', stream=False).generate(Result, {}, tool_registry=registry,
        tool_executor=forbidden, on_event=lambda kind, payload: events.append((kind, payload)))
    assert result.value.summary == 'done' and len(requests) == 2
    assert [tool['function']['name'] for tool in requests[0]['tools']] == ['NoteLookup']
    message = requests[1]['messages'][-1]
    assert message['role'] == 'tool' and message['tool_call_id'] == 'lookup'
    receipt = json.loads(message['content'])
    assert receipt['is_error'] is True and receipt['executed'] is False
    assert receipt['name'] and receipt['error']['hint']
    assert all(fragment in message['content'] for fragment in expected)
    assert not any(fragment in message['content'] for fragment in ('properties', 'private', 'Failed validating'))
    assert [payload['tool_call_id'] for kind, payload in events if kind == 'tool.error'] == ['lookup']
    assert ModelProtocol._completed_history(requests[1]['messages'], registry) == {}


@pytest.mark.parametrize('alias', ['note.lookup', 'note_lookup', 'old_lookup'])
async def test_mixed_batch_order_and_replay(monkeypatch, registry, alias):
    calls = [invoke('Typo', call_id='bad'), invoke(alias), invoke(arguments='{', call_id='broken')]
    requests = responses(monkeypatch, [completion(calls), completion()])
    executed = []

    def execute(*args):
        executed.append(args)
        return {'ok': True}

    gateway = Gateway(key='fixture', stream=False)
    await gateway.generate(Result, {}, tool_registry=registry, tool_executor=execute)
    assert executed == [('note.lookup', {'page': 1}, 'lookup')]
    history = requests[1]['messages']
    assert history[-4]['tool_calls'][1]['function']['name'] == 'NoteLookup'
    assert [item['tool_call_id'] for item in history[-3:]] == ['bad', 'lookup', 'broken']
    assert [json.loads(item['content']).get('is_error', False) for item in history[-3:]] == [True, False, True]
    assert list(ModelProtocol._completed_history(history, registry)) == ['lookup']
    responses(monkeypatch, [completion([invoke()]), completion()])
    await gateway.generate(Result, {}, messages=history, tool_registry=registry, tool_executor=forbidden)
    with pytest.raises(ValueError):
        ModelProtocol._completed_history(history[:-1], registry)


@pytest.mark.parametrize('second', ['NoteLookup', 'final_result'])
async def test_submission_must_be_alone(monkeypatch, registry, second):
    registry.register(ToolSpec('submit', '提交', Result, submission=True, submission_schema=Result,
                               side_effect='write', idempotency_key=digest))
    final = invoke('final_result', json.dumps({'summary': 'done'}), 'final')
    requests = responses(monkeypatch, [completion([final, invoke(second)]), completion([final])])
    result = await Gateway(key='fixture', stream=False).generate(Result, {}, tool_registry=registry,
                                                                 tool_executor=forbidden)
    assert result.value.summary == 'done'
    receipts = requests[1]['messages'][-2:]
    assert [item['tool_call_id'] for item in receipts] == ['final', 'lookup']
    assert all('结构化提交必须单独成一个批次' in item['content'] for item in receipts)


async def test_consecutive_limit_and_reset(monkeypatch, registry):
    monkeypatch.setenv('TRACEFIX_TOOL_CORRECTION_ROUNDS', '1')
    batches = [[invoke(name, call_id=name)] for name in ('Bad', 'NoteLookup', 'Wrong', 'Last')]
    requests = responses(monkeypatch, [completion(batch) for batch in batches])
    with pytest.raises(ModelOutputError) as raised:
        await Gateway(key='fixture', stream=False).generate(Result, {}, tool_registry=registry,
                                                             tool_executor=lambda *args: {'ok': True})
    assert raised.value.category == 'tool_protocol' and len(requests) == 4
    assert 'Last' in str(raised.value.details['last_tool_error'])
    assert [record['tool_call_id'] for record in raised.value.details['tool_results']] == [
        'Bad', 'NoteLookup', 'Wrong', 'Last']


@pytest.mark.parametrize('calls', [[invoke(call_id='')], [invoke(), invoke()]])
async def test_unpairable_id_is_terminal(monkeypatch, registry, calls):
    requests = responses(monkeypatch, [completion(calls)])
    with pytest.raises(ModelOutputError) as raised:
        await Gateway(key='fixture', stream=False).generate(Result, {}, tool_registry=registry,
                                                             tool_executor=forbidden)
    assert raised.value.category == 'tool_protocol' and len(requests) == 1


async def test_stream_correction(monkeypatch, registry):
    response = stream_response([event({'tool_calls': [dict(invoke(arguments='{'), index=0)]}),
                                event(finish='tool_calls'), b'data: [DONE]\n\n'])
    requests = responses(monkeypatch, [response, final_stream(content=json.dumps({'summary': 'done'}))])
    result = await Gateway(key='fixture', stream=True).generate(Result, {}, tool_registry=registry,
                                                                tool_executor=forbidden)
    assert result.value.summary == 'done'
    assert json.loads(requests[1]['messages'][-1]['content'])['is_error'] is True


async def test_default_corrections_stop_on_fourth_batch(monkeypatch, registry):
    monkeypatch.delenv('TRACEFIX_TOOL_CORRECTION_ROUNDS', raising=False)
    requests = responses(monkeypatch, [completion([invoke('Bad')]) for _ in range(4)])
    with pytest.raises(ModelOutputError) as raised:
        await Gateway(key='fixture', stream=False).generate(Result, {}, tool_registry=registry,
                                                            tool_executor=forbidden)
    assert raised.value.category == 'tool_protocol' and len(requests) == 4
    assert raised.value.details['correction_round'] == 4


async def test_bad_round_consumes_tool_budget(monkeypatch, registry):
    requests = responses(monkeypatch, [completion([invoke('Bad')]), completion([invoke()])])
    with pytest.raises(ModelOutputError) as raised:
        await Gateway(key='fixture', stream=False, max_tool_rounds=1).generate(
            Result, {}, tool_registry=registry, tool_executor=forbidden)
    assert raised.value.category == 'tool_protocol' and len(requests) == 2
    assert raised.value.details['reason'] == 'max_tool_rounds'


@pytest.mark.parametrize('bad_name', ['submit', 'final_result'])
async def test_invalid_submission_reaches_next_request(monkeypatch, registry, bad_name):
    registry.register(ToolSpec('submit', '提交', Result, submission=True, submission_schema=Result,
                               side_effect='write', idempotency_key=digest))
    final = invoke('final_result', json.dumps({'summary': 'done'}), 'final')
    requests = responses(monkeypatch, [completion([invoke(bad_name, '{}')]), completion([final])])
    receipts = []
    result = await Gateway(key='fixture', stream=False, max_attempts=1).generate(Result, {},
        tool_registry=registry, tool_executor=forbidden, on_tool_result=lambda exchange, raw: receipts.append(raw))
    assert result.value.summary == 'done' and len(requests) == 2
    assert 'summary' in requests[1]['messages'][-1]['content']
    assert [raw['tool_call_id'] for raw in receipts] == ['lookup']
    assert receipts[0]['message'] == requests[1]['messages'][-1]
