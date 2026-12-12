"""G3/G4：验证失败证据结构化回传、增量交接注入、重复候选回放与纠偏开启新调用。"""
import json

import pytest

from tracefix.agents.claude_sdk_adapter import ExecutionResult
from tracefix.agents.claude_sdk_config import ClaudeSdkConfig
from tracefix.runtime.contracts import RunState, digest
from tracefix.runtime.harness import HarnessRuntime
from tracefix.runtime.harness_feedback import FEEDBACK_TOTAL, failure_digest
from tracefix.runtime.smoke import FakeBrowser, FakeRunner, make_engine
from tracefix.storage.harness import MemoryHarnessStore

CREDENTIAL_ENV = 'TEST_ANTHROPIC_KEY'
CREDENTIAL_VALUE = 'cred-SENTINEL-987654'
CONSOLE_SECRET = 'SECRETVALUE1234567890'
NETWORK_SECRET = 'abcdef123456'
NOT_FIXED = 'export const persisted = false;\nexport const prepared = 1;\n'
OTHER_NOT_FIXED = 'export const persisted = false;\nexport const prepared = 2;\n'
FIXED = 'export const persisted = true;\n'
GUARDED = 'export const persisted = true;\nexport const guarded = true;\n'


@pytest.fixture
def tmp_path(tmp_path_factory):
    return tmp_path_factory.mktemp('fb')


class SecretConsoleBrowser(FakeBrowser):
    """页面控制台与网络日志里混入凭据，验证反馈注入前统一清洗。"""

    async def action(self, action):
        observation = await super().action(action)
        observation['console'] = (f'TypeError: 保存失败 Authorization: Bearer {CONSOLE_SECRET}\n'
                                  f'credential={CREDENTIAL_VALUE}')
        observation['network'] = f'PATCH http://app:3000/api/tasks/1?access_token={NETWORK_SECRET} => [500]'
        return observation


class ScriptedExecutor:
    """按工作项依次写入预设内容；coder 的 prompt 全部留存供断言。"""

    def __init__(self, contents, *, unresolved=None):
        self.contents, self.unresolved = contents, unresolved or {}
        self.requests, self.calls = [], {}

    async def start(self, request, emit):
        self.requests.append(request)
        payload = json.loads(request.prompt)
        if request.role == 'initializer':
            items = [{'id': task, 'title': '增量 ' + task, 'depends_on': list(self.contents)[:index],
                      'acceptance_refs': payload['acceptance_refs'], 'allowed_files': ['src/value.ts'],
                      'writable_files': ['src/value.ts']} for index, task in enumerate(self.contents)]
            output = {'commands': [payload['approved_commands']['unit']], 'work_items': items}
        else:
            task = payload['task']['harness_task_id']
            attempt = self.calls.get(task, 0)
            self.calls[task] = attempt + 1
            scripted = self.contents[task]
            (request.workspace / 'src/value.ts').write_text(scripted[min(attempt, len(scripted) - 1)],
                                                            encoding='utf-8')
            output = {'summary': 'SDK 候选', 'unresolved': self.unresolved.get(task, [])}
        return ExecutionResult(execution_id=request.execution_id, status='SUCCEEDED',
            sdk_session_id='sdk-' + request.session_id, summary='SDK 候选', structured_output=output,
            unresolved=output.get('unresolved', []))

    def coder_payloads(self):
        return [json.loads(request.prompt) for request in self.requests if request.role == 'coder']


async def create_engine(tmp_path, executor, *, browser=FakeBrowser):
    engine, state = make_engine(tmp_path / 'engine')
    store = MemoryHarnessStore(engine.artifacts)
    bound = {'identity': None}

    async def rebind(current, workspace, source):
        if bound['identity'] != digest(source):
            current.model.decision_calls = 0
            bound['identity'] = digest(source)
        current.workspace, current.source = workspace, source
        current.runner = FakeRunner(digest(source))
        current.browser = browser(workspace)
        current.model.workspace = workspace

    config = ClaudeSdkConfig(backend='claude_sdk', model_id='claude-sonnet-4-6',
        credential_ref='env:' + CREDENTIAL_ENV, worker_image='sha256:' + 'a' * 64,
        egress_allowlist=['https://api.anthropic.com'])
    harness = HarnessRuntime(store, executor, config, tmp_path / 'h', rebind=rebind)
    engine.store.save(state)
    state = harness.attach(engine, state, console_task_id='console-task', local_commit_authorized=True)
    return engine, state, harness


def coder_sessions(harness, state):
    job = harness.job(state)
    return [session for session in harness.store.list_sessions(job.job_id, scope_id=state.scope_id)
            if session.kind == 'coder']


def events_of(engine, run, kind):
    return [event.get('payload', {}) for event in engine.store.trace(run.run_id, run.scope_id)
            if event['type'] == kind]


def increment_events(engine, run, kind):
    """增量接纳前的事件；最终累计验收会在同一 Run 内重跑全部验证，单独统计。"""
    result = []
    for event in engine.store.trace(run.run_id, run.scope_id):
        if event['type'] == 'harness.increment.accepted':
            break
        if event['type'] == kind:
            result.append(event.get('payload', {}))
    return result


async def test_gui_failure_without_exit_code_reaches_coder_as_structured_scrubbed_feedback(tmp_path, monkeypatch):
    monkeypatch.setenv(CREDENTIAL_ENV, CREDENTIAL_VALUE)
    executor = ScriptedExecutor({'only': [NOT_FIXED, FIXED]})
    engine, state, harness = await create_engine(tmp_path, executor, browser=SecretConsoleBrowser)
    output = await engine.run(state)
    assert harness.job(state).status == 'COMPLETED', output['data'].get('error')
    first, second = executor.coder_payloads()
    assert first['feedback'] is None
    feedback = second['feedback']
    assert feedback['reason'] == 'verification_failed' and 'observations' not in feedback
    failure = feedback['failure']
    original = next(check for check in failure['failed_checks'] if check['kind'] == 'original')
    assert 'checked' in original['expected'] and original['actual']
    assert 'Complete task' in original['message']
    assert 'TypeError' in original['console'] and '[500]' in original['network']
    assert any('页面观察' in ref for ref in original['evidence_refs'])
    assert any(ref.endswith('.png') for ref in original['evidence_refs'])
    assert 'static' in failure['passed_summary'] and 'unit' in failure['passed_summary']
    assert not any(check['kind'] == 'static' for check in failure['failed_checks'])
    assert 'prepared' in failure['candidate_diff']['content']
    coder_prompt = [request for request in executor.requests if request.role == 'coder'][1].prompt
    for secret in (CONSOLE_SECRET, NETWORK_SECRET, CREDENTIAL_VALUE):
        assert secret not in coder_prompt
    # G3-3：增量 VERIFY 阶段的断言检查结果进入 evidence_refs，可被引用与回传
    # （最终累计验收结束后会恢复 Run 原状态，其证据由最终验收记录承载，不在此统计）。
    run = engine.store.load(coder_sessions(harness, state)[0].run_id, state.scope_id)
    check_refs = [event['evidence_ref'] for event in increment_events(engine, run, 'gate.decided')
                  if 'evidence_ref' in event]
    assert any('验证' in ref for ref in check_refs) and set(check_refs) <= set(run.evidence_refs)


def put_validation(engine, state, kind, result, *, scenario_id=None):
    artifact_ref = engine.put(state, {**result, 'kind': kind})
    return engine.put(state, {'kind': kind, 'passed': result['passed'], 'artifact_ref': artifact_ref,
                              'patch_hash': state.patch_hash, 'scenario_id': scenario_id})


def test_failure_digest_dedupes_checks_clips_to_budget_and_scrubs_credentials(tmp_path, monkeypatch):
    engine, state = make_engine(tmp_path / 'engine')
    state.patch_hash = 'patch-under-test'
    secret_text = (f'Authorization: Bearer {CONSOLE_SECRET} ghp_{"A" * 30} '
                   f'https://user:pw@host/x?token={NETWORK_SECRET} {CREDENTIAL_VALUE}')
    observation_ref = engine.put(state, {'snapshot': '- checkbox "Complete task"',
        'console': '错误日志 ' * 2000 + secret_text, 'network': 'GET /api => [500] ' * 500,
        'screenshot_ref': '0001_页面截图.png'}, name='页面观察')
    failing_assertion = {'passed': False, 'observation_ref': observation_ref, 'assertions': [
        {'assertion': {'locator': {'role': 'checkbox', 'name': 'Complete task'}, 'condition': 'checked'},
         'passed': False, 'matches': 1}]}
    long_output = '单测失败行\n' * 5000 + 'AssertionError: expected true ' + secret_text
    failing_unit = {'passed': False, 'exit_code': 1, 'output': long_output}
    refs = [put_validation(engine, state, 'static', {'passed': True, 'exit_code': 0, 'output': 'ok'}),
            put_validation(engine, state, 'unit', failing_unit),
            put_validation(engine, state, 'unit', failing_unit),
            put_validation(engine, state, 'original', failing_assertion),
            put_validation(engine, state, 'original', failing_assertion)]
    for index in range(30):
        refs.append(put_validation(engine, state, 'behavior', {**failing_assertion,
            'assertions': [{**failing_assertion['assertions'][0], 'matches': index}]},
            scenario_id=f'scenario-{index}'))
    state.validation_refs = refs
    (engine.workspace.root / 'src/value.ts').write_text('export const token = "' + CREDENTIAL_VALUE + '";\n',
                                                        encoding='utf-8')
    result = failure_digest(engine, state, secrets=[CREDENTIAL_VALUE])
    text = json.dumps(result, ensure_ascii=False)
    assert len(text) <= FEEDBACK_TOTAL * 1.2
    for secret in (CONSOLE_SECRET, NETWORK_SECRET, CREDENTIAL_VALUE, 'A' * 30, 'user:pw'):
        assert secret not in text
    kinds = [check['kind'] for check in result['failed_checks']]
    assert kinds.count('unit') == 1 and kinds.count('original') == 1
    assert kinds[:2] == ['unit', 'original']
    assert result['omitted_checks'] > 0
    unit = result['failed_checks'][0]
    assert 'AssertionError' in unit['message'] and unit.get('truncated') is True
    assert result['passed_summary'].count('static') == 1
    assert 'token' in result['candidate_diff']['content']


async def test_handoff_carries_unresolved_and_next_steps_into_next_increment(tmp_path):
    executor = ScriptedExecutor({'increment-one': [FIXED], 'increment-two': [GUARDED]},
                                unresolved={'increment-one': ['补充持久化边界单测']})
    engine, state, harness = await create_engine(tmp_path, executor)
    output = await engine.run(state)
    assert harness.job(state).status == 'COMPLETED', output['data'].get('error')
    first, _ = coder_sessions(harness, state)
    handoff = engine.artifacts.json(state.scope_id, first.run_id, first.handoff_ref)
    assert '补充持久化边界单测' in ' '.join(handoff['unresolved'])
    assert handoff['next_steps']
    first_run = engine.store.load(first.run_id, state.scope_id)
    reported = events_of(engine, first_run, 'harness.coder.unresolved')
    assert reported and reported[0]['unresolved'] == ['补充持久化边界单测']
    _, second_payload = executor.coder_payloads()
    previous = second_payload['previous_handoff']
    assert previous['harness_task_id'] == 'increment-one'
    assert '补充持久化边界单测' in ' '.join(previous['unresolved'])
    assert previous['next_steps'] == handoff['next_steps']


async def test_duplicate_patch_hash_replays_cached_failure_without_full_reverification(tmp_path):
    executor = ScriptedExecutor({'only': [NOT_FIXED, NOT_FIXED, FIXED]})
    engine, state, harness = await create_engine(tmp_path, executor)
    output = await engine.run(state)
    assert harness.job(state).status == 'COMPLETED', output['data'].get('error')
    run = engine.store.load(coder_sessions(harness, state)[0].run_id, state.scope_id)
    patches = [event['patch_hash'] for event in events_of(engine, run, 'patch.applied')]
    assert len(patches) == 3 and patches[0] == patches[1] != patches[2]
    duplicates = events_of(engine, run, 'harness.candidate.duplicate')
    assert len(duplicates) == 1 and duplicates[0]['patch_hash'] == patches[0]
    failed_gates = [event for event in events_of(engine, run, 'gate.decided')
                    if event.get('validation') == 'original' and event['passed'] is False]
    assert len(failed_gates) == 1
    static_runs = [event for event in increment_events(engine, run, 'tool.started')
                   if ':verify.static:' in event['operation_id']]
    assert len(static_runs) == 2
    signature = run.failed_candidate_signatures[0]
    assert signature['patch_hash'] == patches[0] and signature['harness_task_id'] == 'only'
    assert signature['failed_checks'] and signature['recorded_at']
    assert len(run.failed_candidate_signatures) == 1
    third = executor.coder_payloads()[2]
    assert third['feedback']['reason'] == 'duplicate_candidate'
    assert third['feedback']['failure']['failed_checks']
    assert [entry['patch_hash'] for entry in third['failed_candidates']] == [patches[0]]


async def test_strategy_correction_opens_new_invocation_listing_failed_plans(tmp_path):
    executor = ScriptedExecutor({'only': [NOT_FIXED, OTHER_NOT_FIXED, FIXED]})
    engine, state, harness = await create_engine(tmp_path, executor)
    verify, seen = engine.verify, []

    async def verify_with_injected_correction(current, node):
        if current.patch_hash not in seen:
            seen.append(current.patch_hash)
            if len(seen) == 2:
                # 走真实恢复路径：无进展信号 -> correct_strategy，阶段由 VERIFY 退回 DIAGNOSE。
                current = await engine._mark_loop(current, engine._loop_state_fingerprint(current), [],
                    [{'kind': 'no_progress', 'steps': engine.LOOP_NO_PROGRESS_LIMIT}])
                return engine.output(current, 'prelude')
        return await verify(current, node)

    engine.verify = verify_with_injected_correction
    output = await engine.run(state)
    assert harness.job(state).status == 'COMPLETED', output['data'].get('error')
    session = coder_sessions(harness, state)[0]
    run = engine.store.load(session.run_id, state.scope_id)
    assert len(events_of(engine, run, 'recovery.started')) == 1
    started = [event['logical_invocation_id'] for event in events_of(engine, run, 'sdk.execution.started')]
    assert [identity.rsplit(':', 1)[1] for identity in started] == ['1', '2', '3']
    corrected = events_of(engine, run, 'harness.strategy.corrected')
    assert len(corrected) == 1 and corrected[0]['feedback_ref']
    third = executor.coder_payloads()[2]
    assert third['feedback']['reason'] == 'strategy_correction'
    failed = {entry['patch_hash']: entry for entry in third['failed_candidates']}
    assert set(failed) == set(seen[:2]) and all(entry['reason'] for entry in failed.values())
    assert third['loop_warning']['recovery'] == 'correct_strategy'
    assert '换' in third['instruction']


class InjectedCrash(Exception):
    """模拟进程在两个持久化步骤之间崩溃。"""


def started_invocations(engine, run):
    return [event['logical_invocation_id'].rsplit(':', 1)[1]
            for event in events_of(engine, run, 'sdk.execution.started')]


@pytest.mark.parametrize('crash_point', ['after_allocate', 'before_allocate'])
async def test_duplicate_replay_registration_survives_crash_and_allocates_one_invocation(tmp_path, crash_point):
    """重复候选回放登记新调用：在"分配后、落盘前"与"落盘后、分配前"崩溃，重入后都能恢复，且只多一个 invocation。"""
    executor = ScriptedExecutor({'only': [NOT_FIXED, NOT_FIXED, FIXED]})
    engine, state, harness = await create_engine(tmp_path, executor)
    original_patch, patch_calls, crashes = engine.patch, [], []
    real_allocate = harness.store.allocate_invocation

    def allocate_with_crash(*args, **kwargs):
        if crash_point == 'before_allocate':
            raise InjectedCrash('落盘后、分配前崩溃')
        real_allocate(*args, **kwargs)
        raise InjectedCrash('分配后、落盘前崩溃')

    async def patch_with_crash(current, node):
        patch_calls.append(current.run_id)
        if len(patch_calls) != 2:
            return await original_patch(current, node)
        harness.store.allocate_invocation = allocate_with_crash
        try:
            with pytest.raises(InjectedCrash):
                await original_patch(current, node)
        finally:
            harness.store.allocate_invocation = real_allocate
        crashes.append(crash_point)
        # 进程重启后 Harness 从 store 中已持久化的 Run 状态经 prelude 恢复（此时 PATCH 已落盘，路由到 VERIFY）。
        return engine.output(engine.store.load(current.run_id, current.scope_id), 'prelude')

    engine.patch = patch_with_crash
    output = await engine.run(state)
    assert crashes == [crash_point]
    assert harness.job(state).status == 'COMPLETED', output['data'].get('error')
    session = coder_sessions(harness, state)[0]
    run = engine.store.load(session.run_id, state.scope_id)
    assert session.invocation_no == 3
    assert started_invocations(engine, run) == ['1', '2', '3']
    assert len(events_of(engine, run, 'harness.candidate.duplicate')) == 1
    third = executor.coder_payloads()[2]
    assert third['feedback']['reason'] == 'duplicate_candidate'
