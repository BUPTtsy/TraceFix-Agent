import json
import threading
from contextlib import contextmanager

import pytest

from types import SimpleNamespace

from tests.test_harness_graph import create_harness_engine
from tests.test_harness_store import coder, initialized, ledger, postgres_harness_pair  # noqa: F401  两种 store 共用夹具
from tracefix import harness_control, repository_registry
from tracefix.agents.claude_sdk_adapter import ExecutionInspection, ExecutionResult
from tracefix.execution.candidate_export import SDKWorkspace
from tracefix.runtime.contracts import PATCH_FILE_LIMIT, digest
from tracefix.runtime.harness import HarnessRuntime
from tracefix.runtime.harness_contracts import (HarnessFeedback, HarnessSession, HarnessWorkItem, TaskPlan,
    VerificationRecord)
from tracefix.runtime.node_executor import harness_failure
from tracefix.storage.harness import HarnessConflict


@pytest.fixture
def tmp_path(tmp_path_factory):
    return tmp_path_factory.mktemp('rp')


SOURCE = 'src/value.ts'
FIX = 'export const persisted = true;\n'
BAD = 'export const persisted = false;\nexport const prepared = 1;\n'
EXTRA = 'src/extra.ts'
OVERFLOW = [f'src/file{index}.ts' for index in range(PATCH_FILE_LIMIT + 1)]
# 两次纯超量（均在 writable_files 内）改动不同的文件集合。
SHIFTED = [OVERFLOW, OVERFLOW[1:] + [f'src/file{PATCH_FILE_LIMIT + 1}.ts']]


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
        if self.mode == 'limit_shift':
            wide = [SOURCE, *sorted(set(SHIFTED[0]) | set(SHIFTED[1]))]
            item.update(allowed_files=wide, writable_files=wide)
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
        elif self.mode == 'limit_shift' and len(self.calls) <= len(SHIFTED):
            assert not list(request.workspace.glob('src/file*.ts'))
            for relative in SHIFTED[len(self.calls) - 1]:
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


async def test_different_overflow_sets_are_not_a_repeated_violation(tmp_path):
    engine, state, harness, scenario = await setup_job(tmp_path, 'limit_shift')
    await engine.run(state)
    assert harness.job(state).status == 'COMPLETED' and len(scenario.plans) == 1 and len(scenario.calls) == 3
    second = scenario.calls[2][1]['feedback']['failure']
    assert second['changed_files'] == sorted(SHIFTED[1]) and second['outside_files'] == []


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


async def test_loop_registered_before_run_update_is_completed_on_reentry(tmp_path, monkeypatch):
    engine, state, harness, scenario = await setup_job(tmp_path, 'equivalent')

    def crash_loop(*_args):
        raise Crash('循环已登记、Run 未更新')

    with monkeypatch.context() as patch:
        patch.setattr(harness, '_end_planning_loop', crash_loop)
        await engine.run(state)
    loop = harness.job(state).planning_loop
    assert loop['cause'] == 'equivalent_plan'
    assert engine.store.load(loop['run_id'], state.scope_id).outcome is None
    await engine.run(engine.store.load(engine.current_run, state.scope_id))
    run = engine.store.load(loop['run_id'], state.scope_id)
    assert (run.outcome.value, run.run_status.value) == ('LOOP_DETECTED', 'ABNORMAL')
    assert sum(event['type'] == 'loop.detected' for event in engine.store.trace(run.run_id, run.scope_id)) == 1
    assert report_for(engine, harness, state)['outcome'] == 'LOOP_DETECTED'


def loop_events(engine, run):
    return [event for event in engine.store.trace(run.run_id, run.scope_id) if event['type'] == 'loop.detected']


async def test_loop_event_lost_after_terminal_state_is_emitted_on_reentry(tmp_path, monkeypatch):
    """Run 终态已保存而 loop.detected 未写入时崩溃：重入按事件本身去重补发，且只发一次。"""
    engine, state, harness, scenario = await setup_job(tmp_path, 'equivalent')
    emit = engine.event

    def lose_loop_event(current, kind, payload=None):
        if kind == 'loop.detected':
            raise Crash('终态已保存、循环事件未写入')
        return emit(current, kind, payload)

    with monkeypatch.context() as patch:
        patch.setattr(engine, 'event', lose_loop_event)
        await engine.run(state)
    loop = harness.job(state).planning_loop
    run = engine.store.load(loop['run_id'], state.scope_id)
    assert run.outcome.value == 'LOOP_DETECTED' and not loop_events(engine, run)
    await engine.run(engine.store.load(engine.current_run, state.scope_id))
    await engine.run(engine.store.load(engine.current_run, state.scope_id))
    event, = loop_events(engine, run)
    assert (event['payload']['cause'], event['payload']['evidence_ref']) == (loop['cause'], loop['evidence_ref'])


def crash_points(harness, state, boundary):
    """按 boundary 在申请登记后、planner 已登记未启动、执行目录已建而宿主记录未写、封存后写计划前、
    安装前、安装后或等待领取时注入一次中断。"""
    install, initialize, request_replan = harness.store.install_plan, harness.initialize, harness.store.request_replan
    execution_request, proposed_plan = harness._execution_request, harness._proposed_plan
    clean_execution = SDKWorkspace.clean_execution

    def crash_created(workspace, execution_id):
        created = clean_execution(workspace, execution_id)
        if boundary == 'workspace_created' and harness.job(state).pending_replan:
            raise Crash('planner 执行目录已创建、宿主记录尚未写入')
        return created

    def crash_prepared(engine, current, session, execution, *args):
        if boundary == 'planner_prepared' and execution.node_kind == 'initializer' and harness.job(current).pending_replan:
            raise Crash('planner 执行已登记、宿主尚未写入执行目录')
        return execution_request(engine, current, session, execution, *args)

    def crash_proposed(engine, current, job, proposal):
        if boundary == 'before_plan_ref' and job.pending_replan:
            raise Crash('planner 已封存、计划引用尚未写入')
        return proposed_plan(engine, current, job, proposal)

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
            (harness, 'initialize', crash_waiting), (harness, '_execution_request', crash_prepared),
            (harness, '_proposed_plan', crash_proposed), (SDKWorkspace, 'clean_execution', crash_created)]


async def control_inspection(engine, state, harness, patch):
    """经真实控制面 stop → resume.check → inspect 取得恢复凭据。"""
    restore = harness_control.restore_harness_runtime

    async def stopped_inspection(execution_id):
        return ExecutionInspection(execution_id=execution_id, status='STOPPED', active=False)

    def restore_local(engine_view, current, *, store):
        # 真实恢复路径只把运行器与宿主根目录替换为测试执行器与本测试的 harness 根目录。
        runtime = restore(engine_view, current, store=store)
        runtime.runner, runtime.root = (lambda _workspace: harness.runner), harness.root
        return runtime

    harness.runner.inspect = stopped_inspection
    patch.setattr(harness_control, 'restore_harness_runtime', restore_local)
    control = harness_control.HarnessControl(engine.store, engine.artifacts, harness.root.parent,
                                             authority=harness.store)
    identity = harness_control.ControlIdentity(task_id='console-task', scope_id=state.scope_id)
    view = await control.dispatch(harness_control.ControlRequest(operation='stop', fields=identity))
    assert (view['control_status'], view['can_resume'], view['resume_blockers']) == ('STOPPED', True, [])
    await control.dispatch(harness_control.ControlRequest(operation='resume.check', fields=identity))
    job = harness.job(state)
    return await control.inspect(job, control.state(job))


async def control_resume(engine, state, harness, patch):
    """经真实控制面取得恢复凭据后，以新 owner 恢复同一逻辑调用。"""
    inspection_ref = await control_inspection(engine, state, harness, patch)
    current = engine.store.load(engine.current_run, state.scope_id)
    return harness.resume(engine, current, inspection_ref, owner='new-owner')


@pytest.mark.parametrize('boundary', ['after_request', 'planner_prepared', 'workspace_created', 'before_plan_ref',
                                      'before_install', 'after_install', 'waiting'])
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
    with monkeypatch.context() as patch:
        resumed = await control_resume(engine, current, harness, patch)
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


def replan_evidence(ledger, session, failure_key, failure_keys=()):
    failure_ref = ledger.artifacts.put(SCOPE, session.run_id, {'failed_checks': [], 'outside_files': ['x.ts']})
    return {'reason': 'scope_violation', 'failure_key': failure_key, 'evidence_ref': failure_ref,
            'failure_refs': [failure_ref], 'failure_keys': sorted({failure_key, *failure_keys})}


def request(ledger, session, evidence, *, epoch_offset=0):
    job = ledger.get_job('job', scope_id=SCOPE)
    return ledger.request_replan(session.session_id, evidence, scope_id=SCOPE, expected_revision=job.revision,
        owner='owner', owner_epoch=job.owner_epoch + epoch_offset)


def planner_items(title, task_id='merged'):
    return [{'id': task_id, 'title': title, 'acceptance_refs': ['original'], 'depends_on': [],
             'allowed_files': ['src/**'], 'writable_files': ['src/**']}]


FILE_ENTRY = {'kind': 'file', 'mode': 0o644, 'nlink': 1, 'size': 1, 'digest': 'input'}


def sealed_checkpoint(ledger, session, execution, changed):
    """宿主封存执行时写入的 checkpoint：冻结输入快照与执行结束快照，changed 为两者间实际变化的文件。"""
    before = {'src': {**FILE_ENTRY, 'kind': 'directory', 'size': 0, 'digest': ''}, 'src/value.ts': FILE_ENTRY}
    after = {**before, **{path: {**FILE_ENTRY, 'digest': 'changed'} for path in changed}}
    refs = [ledger.artifacts.put(SCOPE, session.run_id, {'entries': entries, 'content_hash': digest(entries)})
            for entries in (before, after)]
    checkpoint = {'scope_id': SCOPE, 'job_id': 'job', 'session_id': session.session_id, 'run_id': session.run_id,
                  'execution_id': execution.execution_id, 'owner_epoch': execution.owner_epoch,
                  'status': 'SUCCEEDED', 'input_snapshot_ref': refs[0], 'workspace_snapshot_ref': refs[1],
                  'writers_alive': False, 'artifacts_consistent': True}
    return ledger.artifacts.put(SCOPE, session.run_id, checkpoint)


def seal_execution(ledger, session, node_kind, output, changed=None):
    """按真实状态迁移封存一次执行，结果工件与 SDK ExecutionResult 同形；changed 给出时同时封存快照 checkpoint。"""
    job = ledger.get_job('job', scope_id=SCOPE)
    execution = ledger.prepare_execution(session.session_id, node_kind, f'{node_kind}:{session.invocation_no}',
        node_kind + '-input', scope_id=SCOPE, owner='owner')
    result = ExecutionResult(execution_id=execution.execution_id, status='SUCCEEDED', structured_output=output)
    sealed = {'result_ref': ledger.artifacts.put(SCOPE, session.run_id, result.model_dump(mode='json'))}
    if changed is not None:
        sealed['checkpoint_ref'] = sealed_checkpoint(ledger, session, execution, changed)
    for status, fields in (('STARTING', {}), ('RUNNING', {}), ('SUCCEEDED', sealed)):
        execution = ledger.update_execution(execution.execution_id, scope_id=SCOPE,
            expected_revision=execution.revision, owner='owner', owner_epoch=job.owner_epoch, status=status, **fields)
    return execution


def seal_planner(ledger, session, items):
    return seal_execution(ledger, session, 'initializer', {'commands': [], 'work_items': items})


def revised_plan(ledger, session, items):
    job = ledger.get_job('job', scope_id=SCOPE)
    work_items = [HarnessWorkItem(harness_task_id=item['id'], job_id='job', scope_id=SCOPE,
        **{key: value for key, value in item.items() if key != 'id'}) for item in items]
    plan = TaskPlan(scope_id=SCOPE, job_id='job', session_id=session.session_id, run_id=session.run_id,
        plan_version=job.plan_version + 1, acceptance_refs=['original'], work_items=work_items)
    return ledger.artifacts.put(SCOPE, session.run_id, plan.model_dump())


def replan_to(ledger, session, items, failure_key='key-1', failure_keys=()):
    request(ledger, session, replan_evidence(ledger, session, failure_key, failure_keys))
    seal_planner(ledger, session, items)
    return install(ledger, revised_plan(ledger, session, items))


def next_coder(ledger, job):
    item = ledger.claim_work_item('job', job.revision, 'owner', scope_id=SCOPE)
    job = ledger.get_job('job', scope_id=SCOPE)
    session = ledger.create_session(HarnessSession(session_id='coder-2', job_id='job', scope_id=SCOPE, kind='coder',
        harness_task_id=item.harness_task_id, run_id='run-coder-2', input_commit=job.accepted_commit),
        scope_id=SCOPE, expected_revision=job.revision)
    return ledger.allocate_invocation(session.session_id, scope_id=SCOPE, expected_revision=session.revision)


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
    plan_ref = revised_plan(ledger, session, planner_items('合并修复'))
    with pytest.raises(HarnessConflict, match='尚未成功封存'):
        install(ledger, plan_ref)
    seal_planner(ledger, session, planner_items('合并修复'))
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
    job = replan_to(ledger, session, planner_items('修复', 'alias'))
    assert (job.status, job.blocker, job.plan_version) == ('BLOCKED', 'LOOP_DETECTED', 1)
    assert job.planning_loop['cause'] == 'equivalent_plan' and job.planning_loop['failure_refs']
    assert job.pending_replan is None and len(job.plan_history) == 1
    assert [item.harness_task_id for item in ledger.list_work_items('job', scope_id=SCOPE)] == ['one']


def test_store_adjacent_versions_with_same_failure_are_loop(ledger):
    session = coder(ledger)
    second = next_coder(ledger, replan_to(ledger, session, planner_items('合并修复')))
    with pytest.raises(HarnessConflict):
        request(ledger, second, replan_evidence(ledger, second, 'key-1'), epoch_offset=-1)
    job = request(ledger, second, replan_evidence(ledger, second, 'key-1'))
    assert (job.status, job.blocker, job.plan_version) == ('BLOCKED', 'LOOP_DETECTED', 2)
    assert job.planning_loop['cause'] == 'adjacent_failure' and job.planning_loop['parent_version'] == 2
    assert job.pending_replan is None


def test_store_adjacent_loop_compares_failure_signature_sets(ledger):
    """V1 先后出现失败 A、B，由 B 触发重规划；V2 再遇 A 也属相邻版本重现同一失败签名。"""
    session = coder(ledger)
    job = replan_to(ledger, session, planner_items('合并修复'), failure_key='key-b', failure_keys=['key-a'])
    second = next_coder(ledger, job)
    job = request(ledger, second, replan_evidence(ledger, second, 'key-a'))
    assert (job.blocker, job.planning_loop['cause']) == ('LOOP_DETECTED', 'adjacent_failure')


def test_store_install_requires_plan_matching_sealed_planner_output(ledger):
    session = coder(ledger)
    request(ledger, session, replan_evidence(ledger, session, 'key-1'))
    seal_planner(ledger, session, planner_items('合并修复'))
    with pytest.raises(HarnessConflict, match='封存输出'):
        install(ledger, revised_plan(ledger, session, planner_items('另一份计划')))
    assert install(ledger, revised_plan(ledger, session, planner_items('合并修复'))).plan_version == 2


def test_store_claim_follows_installed_plan_order(ledger):
    """新计划复用被替换增量的 ID 时，领取与列举仍按新计划内的顺序，两种 store 一致。"""
    session = coder(ledger)
    items = planner_items('合并修复', 'merged') + planner_items('复用旧编号', 'one')
    job = replan_to(ledger, session, items)
    assert [item.harness_task_id for item in ledger.list_work_items('job', scope_id=SCOPE)] == ['merged', 'one']
    assert ledger.claim_work_item('job', job.revision, 'owner', scope_id=SCOPE).harness_task_id == 'merged'


CHANGED = ['docs/outside.md']


def scope_failure(execution_id):
    return {'execution_id': execution_id, 'outside_files': CHANGED, 'writable_files': ['src/**'],
            'changed_files': CHANGED, 'excess_count': 0, 'file_limit': PATCH_FILE_LIMIT, 'failed_checks': []}


def scope_feedback(ledger, session, execution, failure):
    identity = dict(scope_id=SCOPE, job_id='job', session_id=session.session_id, run_id=session.run_id)
    record = VerificationRecord(**identity, input_commit=session.input_commit, candidate_commit=session.input_commit,
        source_manifest='', patch_hash=digest(CHANGED), environment_digest='env', test_spec_hash='spec',
        check_plan_hash='plan', acceptance_refs=['original'], commands=[], passed=False)
    verification_ref = ledger.artifacts.put(SCOPE, session.run_id, record.model_dump())
    feedback = HarnessFeedback(**identity, execution_id=execution.execution_id, source_manifest='',
        verification_ref=verification_ref, summary='越界', reason='scope_violation',
        failure_ref=ledger.artifacts.put(SCOPE, session.run_id, failure))
    return ledger.artifacts.put(SCOPE, session.run_id, feedback.model_dump())


def allocate(ledger, session, feedback_ref):
    current = ledger.get_session(session.session_id, scope_id=SCOPE)
    return ledger.allocate_invocation(session.session_id, scope_id=SCOPE, expected_revision=current.revision,
                                      feedback_ref=feedback_ref)


@pytest.mark.parametrize('forged', ['arbitrary', 'wrong_outside', 'other_execution', 'no_real_diff'])
def test_store_scope_feedback_requires_bound_violation_evidence(ledger, forged):
    """越界证据须与该执行封存的输入/结束快照之间的实际差异一致；自报的改动集合本身不可信。"""
    session = coder(ledger)
    if forged == 'no_real_diff':
        unchanged = seal_execution(ledger, session, 'coder', {'summary': '候选'}, changed=[])
        with pytest.raises(HarnessConflict, match='越界证据'):
            allocate(ledger, session, scope_feedback(ledger, session, unchanged, scope_failure(unchanged.execution_id)))
        return
    execution = seal_execution(ledger, session, 'coder', {'summary': '候选'}, changed=CHANGED)
    valid = scope_failure(execution.execution_id)
    failures = {'arbitrary': {'note': '任意可读工件'}, 'wrong_outside': {**valid, 'outside_files': []},
                'other_execution': {**valid, 'execution_id': 'sdkexec_other'}}
    with pytest.raises(HarnessConflict, match='越界证据'):
        allocate(ledger, session, scope_feedback(ledger, session, execution, failures[forged]))
    assert allocate(ledger, session, scope_feedback(ledger, session, execution, valid)).invocation_no == 2


def test_store_install_requires_planner_item_order(ledger):
    """计划顺序是计划内容的一部分：同一组工作项换序安装也与封存输出不一致。"""
    session = coder(ledger)
    request(ledger, session, replan_evidence(ledger, session, 'key-1'))
    items = planner_items('合并修复', 'merged') + planner_items('后续', 'later')
    seal_planner(ledger, session, items)
    with pytest.raises(HarnessConflict, match='封存输出'):
        install(ledger, revised_plan(ledger, session, items[::-1]))
    assert install(ledger, revised_plan(ledger, session, items)).plan_version == 2


def test_store_legacy_items_without_plan_order_use_task_id_tiebreak(ledger):
    """升级前写入的工作项 plan_order 均为 0：列举与领取按 (plan_order, harness_task_id) 定序，与写入顺序无关。"""
    job = initialized(ledger)
    with ledger._atomic('job', SCOPE):
        legacy = ledger.items.pop('one').model_copy(update={'plan_order': 0})
        for task_id in ('zz-legacy', 'one', 'aa-legacy'):
            ledger.items[task_id] = legacy.model_copy(update={'harness_task_id': task_id})
    assert [item.harness_task_id for item in ledger.list_work_items('job', scope_id=SCOPE)] == [
        'aa-legacy', 'one', 'zz-legacy']
    assert ledger.claim_work_item('job', job.revision, 'owner', scope_id=SCOPE).harness_task_id == 'aa-legacy'


def test_store_block_job_fenced_by_owner_epoch(ledger):
    """带 owner/epoch 的阻断在 store 内原子核对围栏；旧 owner 或旧 epoch 不得阻断当前执行者的 Job。"""
    coder(ledger)
    job = ledger.get_job('job', scope_id=SCOPE)
    for owner, epoch in (('stale-owner', job.owner_epoch), ('owner', job.owner_epoch - 1)):
        with pytest.raises(HarnessConflict, match='owner/epoch'):
            ledger.block_job('job', 'HARNESS_NODE_FAILED', scope_id=SCOPE, expected_revision=job.revision,
                             owner=owner, owner_epoch=epoch)
    assert ledger.get_job('job', scope_id=SCOPE).status == 'RUNNING'
    blocked = ledger.block_job('job', 'HARNESS_NODE_FAILED', scope_id=SCOPE, expected_revision=job.revision,
                               owner='owner', owner_epoch=job.owner_epoch)
    assert (blocked.status, blocked.blocker) == ('BLOCKED', 'HARNESS_NODE_FAILED')


async def test_stale_owner_node_failure_does_not_block_new_owner(tmp_path):
    """旧执行者迟到的节点失败：围栏已被新 owner 取得时不得把新 owner 的 Job 改为 BLOCKED。"""
    engine, state, harness, scenario = await setup_job(tmp_path, 'scope')
    job = harness.job(state)
    harness.owner = 'stale-owner'
    with harness.store._atomic(job.job_id, state.scope_id):
        current = harness.store.jobs[job.job_id]
        current.status, current.owner, current.owner_epoch = 'RUNNING', 'new-owner', job.owner_epoch + 1
    with pytest.raises(HarnessConflict, match='owner/epoch'):
        harness_failure(engine, state, 'harness_code', HarnessConflict('SDK 旧执行者结果已失效'))
    job = harness.job(state)
    assert (job.status, job.blocker, job.owner) == ('RUNNING', None, 'new-owner')


def test_replan_failure_keys_exclude_abandoned_candidates():
    """重规划登记的失败签名集合只含已验证失败与越界；纠偏放弃（abandoned）的候选不是失败证据。"""
    captured = {}
    runtime = object.__new__(HarnessRuntime)
    runtime.owner = 'owner'
    job = SimpleNamespace(job_id='job', revision=3, owner_epoch=2, plan_version=1, pending_replan=None)
    runtime._check = lambda _engine, _state: job
    runtime._read = lambda _state: {'lineage': []}

    def request_replan(session_id, evidence, **_fence):
        captured.update(evidence)
        return SimpleNamespace(planning_loop=None)

    runtime.store = SimpleNamespace(list_work_items=lambda *_args, **_options: [], request_replan=request_replan)
    engine = SimpleNamespace(put=lambda *_args, **_options: 'context-ref', changed=lambda current, **_fields: current,
                             output=lambda _current, node: node)
    signatures = [{'harness_task_id': 'task', 'match_key': key, 'verdict': verdict, 'failure_ref': key + '-ref'}
                  for key, verdict in (('A', 'verified_failed'), ('K', 'abandoned'), ('S', 'scope_violation'))]
    state = SimpleNamespace(harness_task_id='task', harness_session_id='session', scope_id=SCOPE,
                            failed_candidate_signatures=signatures)
    assert runtime._request_replan(engine, state, 'increment_not_verified', {}, 'F') == 'harness_initialize'
    assert captured['failure_keys'] == ['A', 'F', 'S']


class Killed(BaseException):
    """模拟进程被杀：不经节点失败处理，Job 保持 RUNNING，只能经控制面停止后恢复。"""


async def test_node_boundary_stop_keeps_sealed_input_for_scope_feedback(tmp_path, monkeypatch):
    """coder 执行已封存、越界反馈未登记时进程被杀：节点边界停止须保留封存的冻结输入快照，恢复后越界反馈仍可登记。"""
    engine, state, harness, scenario = await setup_job(tmp_path, 'scope')

    def killed(*_args):
        raise Killed('coder 执行已封存、越界反馈尚未登记')

    with monkeypatch.context() as patch:
        patch.setattr(harness, '_scope_feedback', killed)
        with pytest.raises(Killed):
            await engine.run(state)
    assert harness.job(state).status == 'RUNNING'
    current = engine.store.load(engine.current_run, state.scope_id)
    with monkeypatch.context() as patch:
        resumed = await control_resume(engine, current, harness, patch)
    first = next(execution for execution in harness.store.list_executions(state.harness_job_id,
                 scope_id=state.scope_id) if execution.node_kind == 'coder')
    session = harness.store.get_session(first.session_id, scope_id=state.scope_id)
    checkpoint = engine.artifacts.json(state.scope_id, session.run_id, first.checkpoint_ref)
    assert checkpoint['recovery_reason'].startswith('node_boundary') and checkpoint['input_snapshot_ref']
    await engine.run(resumed)
    job = harness.job(resumed)
    assert (job.status, job.plan_version) == ('COMPLETED', 2)


async def suspend_planner(engine, state, harness, monkeypatch):
    """重规划 planner 执行已登记、尚未建目录时中断；返回被挂起的调用参数与该执行的目录。"""
    execution_request, captured = harness._execution_request, {}

    def suspend(engine_view, current, session, execution, *args):
        if execution.node_kind == 'initializer' and harness.job(current).pending_replan:
            captured['call'] = (engine_view, current, session, execution, *args)
            raise Crash('旧 owner 读到 PREPARED 后挂起')
        return execution_request(engine_view, current, session, execution, *args)

    with monkeypatch.context() as patch:
        patch.setattr(harness, '_execution_request', suspend)
        await engine.run(state)
    _engine, stale_state, session, stale, *_rest = captured['call']
    target = (harness._directory(stale_state.harness_job_id) / 'sessions' / session.session_id / 'executions'
              / stale.execution_id)
    return captured['call'], target


@contextmanager
def held_execution_lock(target, patch):
    """另一线程（等价于迟到的旧 owner）持有该执行的目录锁；锁等待上限缩短以免测试久等。"""
    acquire, held, release = repository_registry.registry_lock, threading.Event(), threading.Event()

    def hold():
        with acquire(target):
            held.set()
            release.wait(30)

    holder = threading.Thread(target=hold, daemon=True)
    holder.start()
    assert held.wait(5)
    patch.setattr(repository_registry, 'registry_lock', lambda path, timeout=0.2: acquire(path, timeout))
    try:
        yield
    finally:
        release.set()
        holder.join(5)


async def test_stale_owner_cannot_quarantine_new_owner_workspace(tmp_path, monkeypatch):
    """旧 owner 读到 PREPARED 后挂起，新 owner 恢复并正在建执行目录：旧 owner 迟到时须在执行锁内复核围栏而拒绝改名。"""
    engine, state, harness, scenario = await setup_job(tmp_path, 'scope')
    call, target = await suspend_planner(engine, state, harness, monkeypatch)
    current = engine.store.load(engine.current_run, state.scope_id)
    with monkeypatch.context() as patch:
        await control_resume(engine, current, harness, patch)
    target.mkdir(parents=True)
    (target / 'new-owner.txt').write_text('新 owner 正在创建', encoding='utf-8')
    with pytest.raises(HarnessConflict, match='owner/epoch'):
        harness._execution_request(*call)
    assert (target / 'new-owner.txt').is_file() and not list(target.parent.glob('*.orphan-*'))


def take_over(harness, state):
    """新 owner 已取得执行权：原子改写 Job 的 owner/epoch（等价于新进程完成 claim）。"""
    job = harness.job(state)
    with harness.store._atomic(job.job_id, state.scope_id):
        current = harness.store.jobs[job.job_id]
        current.status, current.owner, current.owner_epoch = 'RUNNING', 'new-owner', job.owner_epoch + 1
    return job


async def test_stale_owner_replan_interruption_does_not_pause_new_owner_run(tmp_path):
    """重规划中旧 owner 迟到的 OSError：执行权已转移时不得把新 owner 的 Run 写成 PAUSED。"""
    engine, state, harness, scenario = await setup_job(tmp_path, 'scope')
    harness.owner = 'stale-owner'
    job = take_over(harness, state)
    with harness.store._atomic(job.job_id, state.scope_id):
        harness.store.jobs[job.job_id].pending_replan = {'session_id': state.harness_session_id,
                                                         'run_id': state.run_id}
    before = engine.store.load(state.run_id, state.scope_id)
    with pytest.raises(HarnessConflict, match='owner/epoch'):
        harness_failure(engine, state, 'harness_initialize', OSError('旧 owner 迟到的中断'))
    after = engine.store.load(state.run_id, state.scope_id)
    assert (after.run_status, after.error) == (before.run_status, before.error)


async def test_stale_seal_failure_does_not_block_new_owner(tmp_path, monkeypatch):
    """封存刷盘时执行权已转移：异常分支须以原执行的 owner/epoch 阻断，不得用最新 revision 阻断新 owner 的 Job。"""
    engine, state, harness, scenario = await setup_job(tmp_path, 'scope')
    put = engine.put

    def flush_after_takeover(current, value, *args, **options):
        if options.get('name') == 'SDK执行结果':
            take_over(harness, state)
            raise OSError('结果刷盘失败')
        return put(current, value, *args, **options)

    with monkeypatch.context() as patch:
        patch.setattr(engine, 'put', flush_after_takeover)
        with pytest.raises(HarnessConflict):
            await engine.run(state)
    job = harness.job(state)
    assert (job.status, job.blocker, job.owner) == ('RUNNING', None, 'new-owner')


async def test_execution_lock_busy_pauses_without_blocking_job(tmp_path, monkeypatch):
    """新 owner 等执行锁超时属于可重试的锁忙：不阻断 Job，Run 暂停；锁释放后同一 owner 重入即可完成。"""
    engine, state, harness, scenario = await setup_job(tmp_path, 'scope')
    _call, target = await suspend_planner(engine, state, harness, monkeypatch)
    current = engine.store.load(engine.current_run, state.scope_id)
    with monkeypatch.context() as patch:
        resumed = await control_resume(engine, current, harness, patch)
    with monkeypatch.context() as patch, held_execution_lock(target, patch):
        paused = await engine.run(resumed)
    job = harness.job(state)
    assert (job.status, job.blocker) == ('RUNNING', None)
    assert paused['data']['run_status'] == 'PAUSED' and paused['data']['error_details']['type'] == 'ExecutionLockBusy'
    await engine.run(engine.store.load(engine.current_run, state.scope_id))
    assert harness.job(state).status == 'COMPLETED'


async def test_resume_takeover_waits_for_execution_lock(tmp_path, monkeypatch):
    """换主（claim_resume）与执行目录操作共用执行级锁：旧 owner 仍在目录临界区内时恢复按锁忙失败，Job 保持 STOPPED。"""
    engine, state, harness, scenario = await setup_job(tmp_path, 'scope')
    _call, target = await suspend_planner(engine, state, harness, monkeypatch)
    current = engine.store.load(engine.current_run, state.scope_id)
    with monkeypatch.context() as patch:
        inspection_ref = await control_inspection(engine, current, harness, patch)
    with monkeypatch.context() as patch, held_execution_lock(target, patch):
        with pytest.raises(RuntimeError, match='执行锁'):
            harness.resume(engine, current, inspection_ref, owner='new-owner')
    assert harness.job(state).status == 'STOPPED'
    await engine.run(harness.resume(engine, current, inspection_ref, owner='new-owner'))
    assert harness.job(state).status == 'COMPLETED'
