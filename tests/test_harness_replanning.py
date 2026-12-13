import json

import pytest

from tests.test_harness_graph import create_harness_engine
from tests.test_harness_store import coder, ledger, postgres_harness_pair  # noqa: F401  两种 store 共用夹具
from tracefix.agents.claude_sdk_adapter import ExecutionResult
from tracefix.runtime.contracts import PATCH_FILE_LIMIT
from tracefix.runtime.harness_contracts import HarnessSession, HarnessWorkItem, TaskPlan
from tracefix.storage.harness import HarnessConflict


@pytest.fixture
def tmp_path(tmp_path_factory):
    return tmp_path_factory.mktemp('rp')


SOURCE = 'src/value.ts'
FIX = 'export const persisted = true;\n'
BAD = 'export const persisted = false;\nexport const prepared = 1;\n'
EXTRA = 'src/extra.ts'
OVERFLOW = [f'src/file{index}.ts' for index in range(PATCH_FILE_LIMIT + 1)]


class PlannerScenario:
    def __init__(self, mode, *, accepted=False):
        self.mode = mode
        self.accepted = accepted
        self.plans = []
        self.calls = []

    def plan(self, payload):
        self.plans.append(payload)
        revised = len(self.plans) > 1
        item = {'id': 'fix', 'title': '修复', 'depends_on': [], 'acceptance_refs': payload['acceptance_refs'],
                'allowed_files': [SOURCE], 'writable_files': [SOURCE]}
        items = [item]
        if self.mode == 'limit':
            item.update(allowed_files=[SOURCE, *OVERFLOW], writable_files=[SOURCE, *OVERFLOW])
        if self.accepted and not revised:
            items.insert(0, {**item, 'id': 'first', 'title': '前置'})
            item['depends_on'] = ['first']
        if revised and self.mode == 'equivalent':
            item['id'] = 'alias'
        elif revised:
            item.update(title='合并修复', allowed_files=[SOURCE, EXTRA], writable_files=[SOURCE, EXTRA])
        return {'commands': [], 'work_items': items}

    async def start(self, request, emit):
        payload = json.loads(request.prompt)
        source = request.workspace / SOURCE
        if request.role == 'initializer':
            assert 'Write' not in request.tools and 'Bash' not in request.tools
            assert 'prepared' not in source.read_text(encoding='utf-8')
            result = self.plan(payload)
        else:
            self.calls.append((request, payload))
            result = self.code(request, payload, source)
        return ExecutionResult(execution_id=request.execution_id, status='SUCCEEDED', summary=result.get('summary', ''),
            sdk_session_id='sdk-' + request.session_id, structured_output=result, unresolved=result.get('unresolved', []))

    def code(self, request, payload, source):
        if payload['task']['harness_task_id'] == 'first':
            source.write_text(FIX, encoding='utf-8')
            return {'summary': '前置完成', 'unresolved': ['注意边界']}
        revised = len(self.plans) > 1
        if not revised and self.mode == 'blocked':
            return {'summary': 'blocker: 需要扩大授权', 'unresolved': ['blocker: 需要扩大授权']}
        if self.mode == 'adjacent_unverified' or (not revised and self.mode == 'unverified'):
            source.write_text(BAD, encoding='utf-8')
        elif self.mode == 'adjacent' or (not revised and self.mode in {'scope', 'equivalent'}):
            (request.workspace / 'src/outside.ts').write_text(FIX, encoding='utf-8')
        elif self.mode in {'overflow', 'limit'} and not payload.get('feedback'):
            for relative in OVERFLOW:
                (request.workspace / relative).write_text(FIX, encoding='utf-8')
        else:
            assert not list(request.workspace.glob('src/file*.ts'))
            source.write_text(FIX + ('export const guarded = true;\n' if self.accepted else ''), encoding='utf-8')
        return {'summary': '候选', 'unresolved': []}

    async def interrupt(self, execution_id, stop_request_id, grace):
        return {'execution_id': execution_id, 'stop_request_id': stop_request_id, 'writers_stopped': True}


async def setup_job(tmp_path, mode, **kwargs):
    engine, state, harness, executor = await create_harness_engine(tmp_path)
    scenario = PlannerScenario(mode, **kwargs)
    executor.start = scenario.start
    executor.interrupt = scenario.interrupt
    return engine, state, harness, scenario


def report_for(engine, harness, state):
    host = harness._read(state)
    return engine.artifacts.json(state.scope_id, host['final_report_run_id'], host['final_report_ref'])


@pytest.mark.parametrize('mode', ['overflow', 'limit'])
async def test_scope_feedback_uses_clean_new_invocation(tmp_path, mode):
    engine, state, harness, scenario = await setup_job(tmp_path, mode)
    await engine.run(state)
    assert harness.job(state).status == 'COMPLETED'
    first, second = scenario.calls
    assert first[0].session_id == second[0].session_id and first[0].execution_id != second[0].execution_id
    feedback = second[1]['feedback']
    assert feedback['reason'] == 'scope_violation'
    assert feedback['failure']['writable_files'] == ([SOURCE] if mode == 'overflow' else [SOURCE, *OVERFLOW])
    assert feedback['failure']['outside_files'] == (sorted(OVERFLOW) if mode == 'overflow' else [])
    assert feedback['failure']['changed_files'] == sorted(OVERFLOW)
    assert feedback['failure']['excess_count'] == 1
    assert len(scenario.plans) == 1


@pytest.mark.parametrize('mode', ['scope', 'unverified', 'blocked'])
async def test_revise_remaining_work_and_report(tmp_path, mode):
    engine, state, harness, scenario = await setup_job(tmp_path, mode, accepted=mode == 'blocked')
    await engine.run(state)
    job = harness.job(state)
    assert (job.status, job.plan_version) == ('COMPLETED', 2), engine.store.load(engine.current_run, state.scope_id).error
    context = scenario.plans[1]['replanning']
    assert context['failed_increment_id'] == 'fix' and context['plan_version'] == 1
    assert context['failure_digest'] and context['failed_candidate_signatures']
    report = report_for(engine, harness, state)
    original, revised = report['plan_history']
    assert original['work_items'][-1]['title'] == '修复'
    assert revised['work_items'][0]['title'] == '合并修复'
    assert revised['failure_digest'] == context['failure_digest']
    assert original['version'] == revised['parent_version'] == 1
    assert revised['version'] == 2 and revised['created_at'] and revised['failure_refs']
    assert revised['plan_ref'] == job.plan_ref and revised['plan_ref'] != original['plan_ref']
    if mode == 'scope':
        assert len(scenario.calls) == 3 and revised['reason'] == 'scope_violation'
        assert context['failure_digest']['outside_files'] == ['src/outside.ts']
    elif mode == 'unverified':
        assert context['failure_digest']['failed_checks'] and revised['reason'] == 'increment_not_verified'
        assert scenario.calls[-1][1]['task']['title'] == '合并修复'
    else:
        first, last = report['increments']
        assert context['lineage'] == [first] and first['follow_ups'] == ['注意边界']
        assert scenario.plans[1]['input_commit'] == first['commit'] != job.origin_base_commit
        assert last['commit'] == job.accepted_commit
        assert context['failure_digest']['unresolved'] == ['blocker: 需要扩大授权']
        handoff = engine.artifacts.json(job.scope_id, revised['run_id'], context['failure_digest']['handoff_ref'])
        assert handoff['unresolved'] == context['failure_digest']['unresolved'] and not handoff['completed']


@pytest.mark.parametrize('mode,version', [('equivalent', 1), ('adjacent', 2), ('adjacent_unverified', 2)])
async def test_planning_loop_includes_evidence(tmp_path, mode, version):
    engine, state, harness, scenario = await setup_job(tmp_path, mode)
    output = await engine.run(state)
    job = harness.job(state)
    assert job.blocker == output['data']['outcome'] == 'LOOP_DETECTED'
    assert job.plan_version == version and len(scenario.plans) == 2
    if mode == 'adjacent':
        assert len(scenario.calls) == 3 and job.planning_loop['cause'] == 'adjacent_failure'
    if mode == 'adjacent_unverified':
        # 新版本首次重现同一已验证失败签名即退出，不再在新版本内重试或纠偏。
        revised_calls = [payload for _request, payload in scenario.calls if payload['task']['title'] == '合并修复']
        assert len(revised_calls) == 1 and job.planning_loop['cause'] == 'adjacent_failure'
        assert job.planning_loop['reason'] == 'increment_not_verified'
    report = report_for(engine, harness, state)
    assert len(report['plan_history']) == version
    assert report['planning_loop']['failure_refs'] and report['planning_loop']['failure_digest']


class Crash(RuntimeError):
    pass


def crash_points(harness, state, boundary):
    """按 boundary 在申请登记后、安装前、安装后或等待领取时注入一次进程中断。"""
    install, initialize, request_replan = harness.store.install_plan, harness.initialize, harness.store.request_replan

    def crash_request(*args, **kwargs):
        # 意图已在 store 提交、Run 尚未切到 initialize 时中断。
        job = request_replan(*args, **kwargs)
        if boundary == 'after_request':
            raise Crash('申请后中断')
        return job

    def crash_install(*args, **kwargs):
        if harness.job(state).plan_version and boundary in {'before_install', 'after_install'}:
            with pytest.raises(HarnessConflict, match='owner/epoch'):
                install(*args, **{**kwargs, 'owner_epoch': kwargs['owner_epoch'] - 1})
            if boundary == 'after_install':
                installed = install(*args, **kwargs)
                assert install(*args, **kwargs) == installed
            raise Crash('安装中断')
        return install(*args, **kwargs)

    async def crash_waiting(current, active):
        if boundary == 'waiting' and harness.job(active).plan_version:
            raise Crash('等待中断')
        return await initialize(current, active)

    return [(harness.store, 'install_plan', crash_install), (harness.store, 'request_replan', crash_request),
            (harness, 'initialize', crash_waiting)]


@pytest.mark.parametrize('boundary', ['after_request', 'before_install', 'after_install', 'waiting'])
async def test_restart_reuses_revision_and_allows_stop(tmp_path, monkeypatch, boundary):
    engine, state, harness, scenario = await setup_job(tmp_path, 'scope')
    with monkeypatch.context() as patch:
        for target, name, replacement in crash_points(harness, state, boundary):
            patch.setattr(target, name, replacement)
        interrupted = await engine.run(state)
        assert interrupted['data']['run_status'] == 'PAUSED'
        assert interrupted['data']['error_details']['type'] == 'Crash'
        assert harness.job(state).status == 'RUNNING' and not harness.job(state).blocker
    current = engine.store.load(engine.current_run, state.scope_id)
    assert bool(harness.job(current).pending_replan) == (boundary != 'after_install')
    assert (await harness.stop(engine, current)).status == 'STOPPED'
    stopped, = [execution for execution in harness.store.list_executions(state.harness_job_id,
                scope_id=state.scope_id) if execution.status == 'STOPPED']
    resumed = harness.resume(engine, current, stopped.checkpoint_ref, owner='new-owner')
    await engine.run(resumed)
    job = harness.job(resumed)
    assert job.status == 'COMPLETED' and job.plan_version == 2 and len(scenario.plans) == 2
    revised, = [event for event in harness.store.outbox_events(job.job_id, scope_id=state.scope_id)
                if event.type == 'harness.plan.revised']
    assert revised.payload['version'] == 2 and revised.payload['parent_version'] == 1
    assert revised.payload['reason'] == 'scope_violation' and revised.payload['failure_refs']
    events = engine.store.trace(current.run_id, job.scope_id)
    assert sum(event['type'] == 'harness.plan.revised' for event in events) == 1


SCOPE = 'scope'


def replan_evidence(ledger, session, failure_key):
    failure_ref = ledger.artifacts.put(SCOPE, session.run_id, {'failed_checks': [], 'outside_files': ['x.ts']})
    return {'reason': 'scope_violation', 'failure_key': failure_key, 'evidence_ref': failure_ref,
            'failure_refs': [failure_ref]}


def request(ledger, session, evidence, *, epoch_offset=0):
    job = ledger.get_job('job', scope_id=SCOPE)
    return ledger.request_replan(session.session_id, evidence, scope_id=SCOPE, expected_revision=job.revision,
        owner='owner', owner_epoch=job.owner_epoch + epoch_offset)


def seal_planner(ledger, session):
    job = ledger.get_job('job', scope_id=SCOPE)
    execution = ledger.prepare_execution(session.session_id, 'initializer', 'replan:' + session.session_id,
        'replan-input', scope_id=SCOPE, owner='owner')
    result_ref = ledger.artifacts.put(SCOPE, session.run_id, {'status': 'SUCCEEDED'})
    for status, fields in (('STARTING', {}), ('RUNNING', {}), ('SUCCEEDED', {'result_ref': result_ref})):
        execution = ledger.update_execution(execution.execution_id, scope_id=SCOPE,
            expected_revision=execution.revision, owner='owner', owner_epoch=job.owner_epoch, status=status, **fields)
    return execution


def revised_plan(ledger, session, *, title, task_id='merged'):
    job = ledger.get_job('job', scope_id=SCOPE)
    item = HarnessWorkItem(harness_task_id=task_id, job_id='job', scope_id=SCOPE, title=title,
        acceptance_refs=['original'], allowed_files=['src/**'], writable_files=['src/**'])
    plan = TaskPlan(scope_id=SCOPE, job_id='job', session_id=session.session_id, run_id=session.run_id,
        plan_version=job.plan_version + 1, acceptance_refs=['original'], work_items=[item])
    return ledger.artifacts.put(SCOPE, session.run_id, plan.model_dump())


def install(ledger, plan_ref, *, epoch_offset=0, revision=None):
    job = ledger.get_job('job', scope_id=SCOPE)
    return ledger.install_plan('job', plan_ref, scope_id=SCOPE,
        expected_revision=job.revision if revision is None else revision,
        owner='owner', owner_epoch=job.owner_epoch + epoch_offset)


def test_store_replan_is_fenced_and_installs_once(ledger):
    session = coder(ledger)
    evidence = replan_evidence(ledger, session, 'key-1')
    with pytest.raises(HarnessConflict, match='owner/epoch'):
        request(ledger, session, evidence, epoch_offset=-1)
    job = request(ledger, session, evidence)
    assert job.pending_replan['parent_version'] == 1 and job.plan_history[0]['reason'] == 'initial'
    with pytest.raises(HarnessConflict):
        request(ledger, session, evidence)
    with pytest.raises(HarnessConflict):
        ledger.claim_work_item('job', job.revision, 'owner', scope_id=SCOPE)
    with pytest.raises(HarnessConflict, match='只读调用'):
        ledger.prepare_execution(session.session_id, 'coder', 'coder:2', 'x', scope_id=SCOPE, owner='owner')
    plan_ref = revised_plan(ledger, session, title='合并修复')
    with pytest.raises(HarnessConflict, match='尚未成功封存'):
        install(ledger, plan_ref)
    seal_planner(ledger, session)
    with pytest.raises(HarnessConflict, match='owner/epoch'):
        install(ledger, plan_ref, epoch_offset=-1)
    stale_revision = ledger.get_job('job', scope_id=SCOPE).revision
    installed = install(ledger, plan_ref)
    assert install(ledger, plan_ref, revision=stale_revision) == installed
    assert installed.plan_version == 2 and installed.pending_replan is None and installed.plan_ref == plan_ref
    original, revised = installed.plan_history
    assert (original['version'], revised['version'], revised['parent_version']) == (1, 2, 1)
    assert revised['reason'] == 'scope_violation' and revised['failure_refs'] == evidence['failure_refs']
    assert revised['created_at'] and (revised['run_id'], revised['plan_ref']) != (original['run_id'], original['plan_ref'])
    assert [item.harness_task_id for item in ledger.list_work_items('job', scope_id=SCOPE)] == ['merged']
    assert ledger.get_work_item('one', scope_id=SCOPE).status == 'BLOCKED'
    assert ledger.get_session(session.session_id, scope_id=SCOPE).status == 'FAILED'
    events = [event for event in ledger.outbox_events('job', scope_id=SCOPE) if event.type == 'harness.plan.revised']
    assert len(events) == 1 and events[0].payload['version'] == 2 and events[0].payload['parent_version'] == 1
    assert ledger.claim_work_item('job', installed.revision, 'owner', scope_id=SCOPE).harness_task_id == 'merged'


def test_store_equivalent_plan_is_loop_and_keeps_version(ledger):
    session = coder(ledger)
    request(ledger, session, replan_evidence(ledger, session, 'key-1'))
    seal_planner(ledger, session)
    job = install(ledger, revised_plan(ledger, session, title='修复', task_id='alias'))
    assert (job.status, job.blocker, job.plan_version) == ('BLOCKED', 'LOOP_DETECTED', 1)
    assert job.planning_loop['cause'] == 'equivalent_plan' and job.planning_loop['failure_refs']
    assert job.pending_replan is None and len(job.plan_history) == 1
    assert [item.harness_task_id for item in ledger.list_work_items('job', scope_id=SCOPE)] == ['one']


def test_store_adjacent_versions_with_same_failure_are_loop(ledger):
    session = coder(ledger)
    request(ledger, session, replan_evidence(ledger, session, 'key-1'))
    seal_planner(ledger, session)
    job = install(ledger, revised_plan(ledger, session, title='合并修复'))
    item = ledger.claim_work_item('job', job.revision, 'owner', scope_id=SCOPE)
    job = ledger.get_job('job', scope_id=SCOPE)
    second = ledger.create_session(HarnessSession(session_id='coder-2', job_id='job', scope_id=SCOPE, kind='coder',
        harness_task_id=item.harness_task_id, run_id='run-coder-2', input_commit=job.accepted_commit),
        scope_id=SCOPE, expected_revision=job.revision)
    second = ledger.allocate_invocation(second.session_id, scope_id=SCOPE, expected_revision=second.revision)
    with pytest.raises(HarnessConflict):
        request(ledger, second, replan_evidence(ledger, second, 'key-1'), epoch_offset=-1)
    job = request(ledger, second, replan_evidence(ledger, second, 'key-1'))
    assert (job.status, job.blocker, job.plan_version) == ('BLOCKED', 'LOOP_DETECTED', 2)
    assert job.planning_loop['cause'] == 'adjacent_failure' and job.planning_loop['parent_version'] == 2
    assert job.pending_replan is None
