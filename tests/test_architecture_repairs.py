from functools import partial

import pytest

from tracefix.knowledge.assembler import ContextAssembler, ContextWindowError, TokenCounter
from tracefix.knowledge.context import build_context
from tracefix.knowledge.memory import MemoryLibrary
from tracefix.runtime.continuation import continuation_state, derive_run
from tracefix.runtime.contracts import Contract, Phase, RunStatus, digest
from tracefix.runtime.smoke import make_engine
from tracefix.storage.artifacts import Artifacts, redact, sanitize
from tracefix.tools.core import ToolPipeline, ToolRegistry, ToolSpec


@pytest.mark.parametrize('derived', [False, True])
def test_execution_epoch_resets_loop_and_context_state(tmp_path, derived):
    engine, previous = make_engine(tmp_path)
    previous.run_status = RunStatus.ABNORMAL
    previous.loop_state_fingerprints = ['old']
    previous.loop_error_signatures = ['error']
    previous.loop_no_progress_steps = 30
    previous.loop_warnings = [{'reason': 'old'}]
    previous.loop_evidence = {'error': 'old'}
    previous.last_error_signature = 'old'
    previous.working_memory_ref = 'old-memory'
    previous.context_phase = 'diagnose'
    previous.context_compaction_cursor = 40
    previous.context_manifest_refs = ['old-manifest']
    previous.compaction_refs = ['old-compaction']
    previous.model_exchange_refs = ['old-exchange']
    previous.reasoning_refs = ['old-reasoning']
    previous.patch_base_commit = 'a' * 40
    current = derive_run(previous) if derived else continuation_state(previous, 'retry', [])
    assert not current.loop_state_fingerprints and not current.loop_error_signatures
    assert current.loop_no_progress_steps == 0 and not current.loop_warnings
    assert current.loop_evidence is None and current.last_error_signature is None
    assert current.working_memory_ref is None and current.context_phase is None
    assert current.context_compaction_cursor == 0
    assert current.patch_base_commit == (None if derived else previous.patch_base_commit)
    for field in ('context_manifest_refs', 'compaction_refs', 'model_exchange_refs', 'reasoning_refs'):
        assert getattr(current, field) == ([] if derived else getattr(previous, field))
    assert previous.loop_no_progress_steps == 30


@pytest.mark.parametrize('structured', [False, True])
def test_index_redacts_content_before_storage_hash_and_search(tmp_path, structured):
    library = MemoryLibrary(tmp_path / 'memory.sqlite3')
    secret = 'sensitive-value'
    content = {'password': secret} if structured else 'password=' + secret
    library.upsert({'id': 'secret', 'scope_id': 'project', 'layer': 'M3', 'kind': 'failure_recipe',
                    'revision': 1, 'source_revision': 'source', 'content': content})
    with library.connect() as connection:
        row = connection.execute('SELECT content,content_hash,search_text FROM local_memory_items').fetchone()
    assert secret not in row['content'] and secret not in row['search_text']
    assert '[REDACTED]' in row['content']
    assert row['content_hash'] == digest(row['content'])


@pytest.mark.parametrize('source, expected', [
    (r'out: {"token": "a, b\"c} d", "api_key":"k","ok":1}',
     'out: {"token": "[REDACTED]", "api_key":"[REDACTED]","ok":1}'),
    (r"{'password': 'a\'b, c', 'note': 'ok'}", "{'password': '[REDACTED]', 'note': 'ok'}"),
    ('password="a b,c" token=xyz "secret":abc', 'password="[REDACTED]" token=[REDACTED] "secret":[REDACTED]'),
    ('Authorization: Bearer abc', 'Authorization: Bearer [REDACTED]'),
    ('{"Authorization":"Bearer abc xyz"}', '{"Authorization":"[REDACTED]"}'),
])
def test_redact_text(tmp_path, source, expected):
    assert sanitize(source) == expected
    artifacts = Artifacts(tmp_path)
    reference = artifacts.put('scope', 'run', source, 'txt')
    assert artifacts.read('scope', 'run', reference).decode() == expected


@pytest.mark.parametrize('key', [
    'githubToken', 'accessToken', 'clientSecret', 'GITHUB_TOKEN', 'x_api_token', 'npm_auth_token',
    'X-Auth-Token', 'X-Api-Key', 'db.password', 'DB_PASSWD', 'privateKey', 'secret_key', 'bearer',
    'credential', 'userCredentials', 'Proxy-Authorization', 'set-cookie',
])
def test_redact_keys(key):
    assert redact({key: {'nested': 'sensitive'}}) == {key: '[REDACTED]'}
    assert sanitize(f'"{key}": "a b"') == f'"{key}": "[REDACTED]"'


def test_redact_keep():
    keys = ('owner_token', 'tokens', 'total_tokens', 'input_tokens', 'output_tokens', 'prompt_tokens',
            'completion_tokens', 'max_tokens', 'max_output_tokens', 'tokens_before', 'tokens_after',
            'request_tokens', 'latest_user_message_tokens', 'user_message_tokens')
    values = dict.fromkeys(keys, 123)
    values['owner_token'] = 'lease-id'
    assert redact(values) == values
    text = ' '.join(f'{key}={value}' for key, value in values.items())
    assert sanitize(text) == text


def test_redact_headers():
    headers = [['Authorization', 'Bearer x'], ('X-Api-Key', 'k'), {'name': 'Cookie', 'value': 'a=b'},
               {'key': 'githubToken', 'value': ['x'], 'id': 1}, ['Accept', 'text/plain'],
               {'name': 'other', 'value': {'password': 'x'}}]
    assert redact({'headers': headers}) == {'headers': [
        ['Authorization', '[REDACTED]'], ['X-Api-Key', '[REDACTED]'], {'name': 'Cookie', 'value': '[REDACTED]'},
        {'key': 'githubToken', 'value': '[REDACTED]', 'id': 1}, ['Accept', 'text/plain'],
        {'name': 'other', 'value': {'password': '[REDACTED]'}}]}
    assert headers[0][1] == 'Bearer x'


def test_redact_sessions(tmp_path):
    identifiers = {'session_id': 'init', 'sdk_session_id': 'sdk', 'harness_session_id': 'job', 'sessionId': 'run'}
    payload = {**identifiers, 'nested': [identifiers.copy()]}
    assert redact(payload) == payload
    assert sanitize(str(payload)) == str(payload)
    artifacts = Artifacts(tmp_path)
    reference = artifacts.put('scope', 'run', payload)
    assert artifacts.json('scope', 'run', reference) == payload


@pytest.mark.parametrize('key, value, expected', [
    ('public_demo_no_credentials', True, True), ('token', 123, 123), ('password', 0.25, 0.25),
    ('secret', None, None), ('credentials', {'github': 'env:X'}, '[REDACTED]'),
    ('token', '123', '[REDACTED]'), ('token', b'abc', '[REDACTED]'), ('cookie', ['abc'], '[REDACTED]'),
])
def test_redact_values(key, value, expected):
    result = redact({key: value})
    assert result == {key: expected}
    assert type(result[key]) is type(expected)
    assert redact([key, value]) == [key, expected]
    assert redact((key, value)) == [key, expected]
    for field in ('name', 'key'):
        assert redact({field: key, 'value': value}) == {field: key, 'value': expected}


def test_redact_depth():
    nested = {'token': 'x'}
    for _ in range(2000):
        nested = {'items': [nested]}
    result = redact(nested)
    for _ in range(2000):
        result = result['items'][0]
    assert result == {'token': '[REDACTED]'}


def test_pruning_keeps_failure_facts_and_diagnostic_channels(tmp_path):
    from tracefix.knowledge.workset import expand_reference
    engine, state = make_engine(tmp_path / 'engine')
    failure = {'result': {'isError': True, 'error': 'critical failure'}, 'evidence_refs': ['ev']}
    history = [failure] + [{'step': index, 'result': 'ok ' * 60} for index in range(8)]
    assert failure in build_context(state, {}, pairs=history)['recent_action_results']
    assembler = ContextAssembler(context_window=850, output_tokens=100, overhead_tokens=50,
                                 counter=TokenCounter(lambda value: len(value)))
    memory = {'finding': [{'text': 'refresh refutes stored state', 'evidence_refs': ['ev']}],
              'excluded': [{'text': 'not network', 'metadata': {'patch_hash': 'old'}}],
              'progress': [{'text': 'old ' * 80}]}
    observation = {'snapshot': '- alert "refresh fails"',
                   'console': 'error: stale ' * 100, 'network': 'GET /api 500 ' * 100}
    ref = engine.artifacts.put(state.scope_id, state.run_id, observation)
    observation['artifact_ref'] = ref
    result = assembler.assemble({'goal': 'refresh fails', 'patch_hash': 'new',
        'test_spec': {'regression_assertions': [{'condition': 'unchecked'}]},
        'invariants': [{'ref': 'spec', 'text': 'cancel completion persists'}],
        'recent_action_results': history, 'working_memory': memory, 'observation': observation})
    facts = result.context['pruning_facts']
    assert facts['invariants'] == [{'ref': 'spec', 'text': 'cancel completion persists'}]
    assert 'observation' not in facts and 'recent_action_results' not in facts
    assert result.context['test_spec'] == {'regression_assertions': [{'condition': 'unchecked'}]}
    expanded = expand_reference(engine.artifacts, state.scope_id, state.run_id, ref,
                                channel='console')
    assert expanded['text'] == observation['console']
    workset = result.manifest['workset']
    assert any(item['reason'] == 'version_mismatch:patch_hash' for item in workset['dropped'])
    assert workset['recent_action_results']['failures'][0]['fact']['error'] == 'critical failure'
    assert result.manifest['tokens_after'] <= result.manifest['input_limit']
    assert next(block for block in result.manifest['blocks'] if block['name'] == 'pruning_facts')['protected']
    bounded = assembler.assemble({'recent_steps': [
        {'error': 'too large ' * 200, 'artifact_ref': 'original-failure'}]})
    assert bounded.manifest['tokens_after'] <= bounded.manifest['input_limit']
    with pytest.raises(ContextWindowError):
        assembler.assemble({'test_spec': {'frozen': 'too large ' * 200}})


async def test_stable_operation_identity_uses_real_store_and_current_call_id(tmp_path):
    engine, state = make_engine(tmp_path)
    engine.store.save(state)
    executed = []

    class WriteInput(Contract):
        value: str
        label: str = 'default'

    async def write(arguments, call_id):
        executed.append(arguments.value)
        return {'saved': arguments.value}

    registry = ToolRegistry([ToolSpec('memory.note', 'Save note', WriteInput,
        side_effect='write', idempotency_key=digest)])
    for call_id in ('first', 'regenerated'):
        pipeline = ToolPipeline(registry, {'memory.note': write}, Phase.DIAGNOSE,
                                operation=partial(engine.operation, state))
        arguments = {'value': 'same'}
        if call_id == 'regenerated':
            arguments['label'] = 'default'
        result = await pipeline.execute('memory.note', arguments, call_id)
        assert result.call_id == call_id and not result.is_error
    assert executed == ['same'] and len(engine.store.operations) == 1
    await pipeline.execute('memory.note', {'value': 'changed'}, 'different')
    assert executed == ['same', 'changed'] and len(engine.store.operations) == 2
