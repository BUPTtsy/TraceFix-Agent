import json
from typing import Literal

import pytest

from test_gateway_streaming import event, final_stream, stream_response
from test_tool_name_compat import Result, completion, responses
from tracefix.model.gateway import Gateway, ModelOutputError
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
