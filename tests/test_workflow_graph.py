from unittest.mock import AsyncMock, Mock

from langgraph.graph import END, START

import pytest

from tracefix.runtime.contracts import Outcome, RunState, RunStatus
from tracefix.runtime.smoke import make_engine

from tests.test_harness_graph import create_harness_engine


STAGES = (
    'prepare', 'plan', 'investigate', 'implement',
    'verify', 'accept', 'final_acceptance', 'finalize',
)


@pytest.fixture
def tmp_path(tmp_path_factory):
    return tmp_path_factory.mktemp('wg')


def record_parent_stages(monkeypatch, engine):
    stages = []

    async def invoke(invocation, config):
        result = None
        async for mode, payload in engine.graph.astream(
                invocation, config, stream_mode=['updates', 'values']):
            if mode == 'updates':
                stages.extend(name for name in payload if name != '__interrupt__')
            elif mode == 'values':
                result = payload
        return result

    monkeypatch.setattr(engine.graph, 'ainvoke', invoke)
    return stages


def assert_subsequence(stages, expected):
    assert any(stages[index:index + len(expected)] == expected
               for index in range(len(stages) - len(expected) + 1)), stages


def test_root_graph_contains_eight_compiled_stage_subgraphs(tmp_path):
    engine, state = make_engine(tmp_path / 'engine')
    root = engine.graph.get_graph()
    assert set(root.nodes) == {START, END, *STAGES}
    subgraphs = dict(engine.graph.get_subgraphs())
    assert set(subgraphs) == set(STAGES)
    investigate = subgraphs['investigate'].get_graph()
    assert {'decide', 'execute', 'reproduce', 'check_suite', 'paused'} <= set(investigate.nodes)
    implement = subgraphs['implement'].get_graph()
    assert {'harness_code', 'patch'} <= set(implement.nodes)
    accept = subgraphs['accept'].get_graph()
    assert {'close_increment', 'harness_accept'} <= set(accept.nodes)


async def test_two_increments_cross_the_eight_business_stages(tmp_path, monkeypatch):
    engine, state, runtime, executor = await create_harness_engine(tmp_path)
    stages = record_parent_stages(monkeypatch, engine)
    result = await engine.run(state)
    assert stages == [
        'prepare', 'plan', 'investigate', 'implement', 'verify', 'accept',
        'investigate', 'implement', 'verify', 'accept',
        'investigate', 'final_acceptance', 'finalize',
    ]
    job = runtime.job(state)
    assert job.status == 'COMPLETED', result['data'].get('error')
    assert [request.role for request in executor.requests] == ['initializer', 'coder', 'coder']
    assert len(runtime._read(state)['lineage']) == 2
    assert engine.runner.closed and engine.browser.closed


async def test_candidate_validation_failure_returns_to_implementation(tmp_path, monkeypatch):
    engine, state, runtime, executor = await create_harness_engine(
        tmp_path, fail_validation_once=True)
    stages = record_parent_stages(monkeypatch, engine)
    result = await engine.run(state)
    assert runtime.job(state).status == 'COMPLETED', result['data'].get('error')
    assert_subsequence(stages, ['implement', 'verify', 'implement', 'verify', 'accept'])
    assert stages.count('accept') == 2
    coders = [request for request in executor.requests if request.role == 'coder']
    assert len(coders) == 3
    assert coders[0].session_id == coders[1].session_id
    assert coders[0].execution_id != coders[1].execution_id


async def test_investigation_checkpoint_resumes_without_repeating_completed_action(tmp_path, monkeypatch):
    engine, state = make_engine(tmp_path / 'engine', bugfree=True)
    state.mode = 'test'
    original_execute = engine.execute
    paused = []

    async def execute(current, node):
        result = await original_execute(current, node)
        if not paused and current.pending_action['kind'] == 'observe':
            paused.append(current.run_id)
            engine.control = 'pause'
        return result

    monkeypatch.setattr(engine, 'execute', execute)
    await engine.run(state)
    checkpoint_config = {'configurable': {'thread_id': state.run_id}}
    snapshot = await engine.graph.aget_state(checkpoint_config, subgraphs=True)
    assert snapshot.next == ('investigate',)
    assert snapshot.tasks and snapshot.tasks[0].state.next == ('paused',)
    assert engine.store.load(state.run_id, state.scope_id).run_status == RunStatus.PAUSED
    completed = sum(action['kind'] == 'observe' for action in engine.browser.calls)
    assert completed == 1
    engine.graph = engine._graph(engine.graph.checkpointer)
    await engine.run(resume='resume')
    finished = engine.store.load(state.run_id, state.scope_id)
    assert finished.run_status == RunStatus.COMPLETED
    assert finished.outcome == Outcome.NO_BUG_FOUND
    assert sum(action['kind'] == 'observe' for action in engine.browser.calls) == completed


async def test_final_acceptance_failure_still_finalizes_and_preserves_increments(tmp_path, monkeypatch):
    async def fail_final(engine, state, job, diff_ref, patch_hash):
        raise RuntimeError('整体验收故障')

    engine, state, runtime, executor = await create_harness_engine(
        tmp_path, final_verifier=fail_final)
    stages = record_parent_stages(monkeypatch, engine)
    result = await engine.run(state)
    job = runtime.job(state)
    assert stages[-2:] == ['final_acceptance', 'finalize']
    assert job.status == 'BLOCKED' and job.blocker == 'FINAL_ACCEPTANCE_FAILED'
    assert job.accepted_commit != job.origin_base_commit
    items = runtime.store.list_work_items(job.job_id, scope_id=state.scope_id)
    assert len(items) == 2 and all(item.status == 'VERIFIED' for item in items)
    host = runtime._read(state)
    final_state = RunState.model_validate(result['data'])
    report = engine.get(final_state, host['final_report_ref'])
    assert report['status'] == 'BLOCKED'
    assert report['blocker'] == 'FINAL_ACCEPTANCE_FAILED'
    assert report['verified'] is False
    assert report['accepted_commit'] == job.accepted_commit
    assert len(report['increments']) == 2
    assert engine.runner.closed and engine.browser.closed


async def test_repeated_finalization_reuses_the_sealed_job_report(tmp_path, monkeypatch):
    engine, state, runtime, executor = await create_harness_engine(tmp_path)
    result = await engine.run(state)
    final_state = RunState.model_validate(result['data'])
    report_ref = runtime._read(state)['final_report_ref']
    original_put = engine.put
    emitted_reports = []

    def put(current, value, *arguments, **options):
        if options.get('name') == '长期任务最终报告':
            emitted_reports.append(value)
        return original_put(current, value, *arguments, **options)

    monkeypatch.setattr(engine, 'put', put)
    await runtime.finalize(engine, final_state)
    assert runtime._read(state)['final_report_ref'] == report_ref
    assert emitted_reports == []
    assert runtime.job(state).status == 'COMPLETED'
    assert len(executor.requests) == 3


async def test_detection_run_skips_planning_and_coding_stages(tmp_path, monkeypatch):
    engine, state = make_engine(tmp_path / 'engine', bugfree=True)
    state.mode = 'test'
    stages = record_parent_stages(monkeypatch, engine)
    result = await engine.run(state)
    final_state = RunState.model_validate(result['data'])
    assert stages == ['prepare', 'investigate', 'finalize']
    assert final_state.run_status == RunStatus.COMPLETED
    assert final_state.outcome == Outcome.NO_BUG_FOUND
    assert not final_state.harness_job_id
    assert engine.runner.closed and engine.browser.closed


async def test_sealed_increment_reentry_resumes_acceptance_without_repeating_side_effects(tmp_path, monkeypatch):
    engine, state, runtime, executor = await create_harness_engine(tmp_path)
    close_increment = engine.close_increment

    async def stop_before_accept(current, node):
        result = await close_increment(current, node)
        assert result['next_node'] == 'harness_accept'
        return {**result, 'next_node': 'end'}

    monkeypatch.setattr(engine, 'close_increment', stop_before_accept)
    result = await engine.run(state)
    sealed = RunState.model_validate(result['data'])
    assert sealed.run_status == RunStatus.COMPLETED
    assert sealed.outcome == Outcome.FIX_VERIFIED
    assert sealed.local_branch and sealed.report_ref
    commit = engine.workspace.head()
    assert runtime.job(state).accepted_commit != commit
    assert runtime._read(state)['lineage'] == []
    guards = {
        'runtime_verification_passed': AsyncMock(side_effect=AssertionError('不得重新验证')),
        'put': Mock(side_effect=AssertionError('不得重复保存报告')),
        'operation': AsyncMock(side_effect=AssertionError('不得重复执行宿主操作')),
    }
    with monkeypatch.context() as patched:
        for name, guard in guards.items():
            patched.setattr(engine, name, guard)
        patched.setattr(engine.workspace, 'branch', Mock(side_effect=AssertionError('不得重复提交')))
        patched.setattr(engine.runner, 'close', AsyncMock(side_effect=AssertionError('不得重复清理')))
        patched.setattr(engine.browser, 'close', AsyncMock(side_effect=AssertionError('不得重复清理')))
        replay = await close_increment(sealed, None)
    assert replay['next_node'] == 'harness_accept'
    restored = RunState.model_validate(replay['data'])
    assert restored.report_ref == sealed.report_ref
    assert restored.local_branch == sealed.local_branch
    assert engine.workspace.head() == commit
    accepted = await runtime.accept(engine, restored)
    assert accepted['next_node'] == 'harness_claim'
    assert runtime.job(state).accepted_commit == commit
    assert len(runtime._read(state)['lineage']) == 1
    assert [request.role for request in executor.requests] == ['initializer', 'coder']


@pytest.mark.parametrize('final_failure', [False, True])
async def test_terminal_job_reconstructs_missing_report_without_reexecuting_work(tmp_path, monkeypatch, final_failure):
    async def fail_final(engine, state, job, diff_ref, patch_hash):
        raise RuntimeError('整体验收失败')

    engine, state, runtime, executor = await create_harness_engine(
        tmp_path, final_verifier=fail_final if final_failure else None)
    finalize = runtime.finalize
    stages = record_parent_stages(monkeypatch, engine)

    async def interrupted_finalize(current_engine, current):
        raise RuntimeError('最终报告保存前中断')

    monkeypatch.setattr(runtime, 'finalize', interrupted_finalize)
    with pytest.raises(RuntimeError, match='最终报告保存前中断'):
        await engine.run(state)
    expected_status = 'BLOCKED' if final_failure else 'COMPLETED'
    job = runtime.job(state)
    assert job.status == expected_status
    assert not runtime._read(state).get('final_report_ref')
    accepted_commit = job.accepted_commit
    lineage = runtime._read(state)['lineage']
    assert len(lineage) == 2
    requests = list(executor.requests)
    latest = engine.store.load(engine.current_run, state.scope_id)
    monkeypatch.setattr(runtime, 'finalize', finalize)
    stages.clear()
    result = await engine.run(latest)
    assert stages == ['finalize']
    recovered = RunState.model_validate(result['data'])
    report = engine.get(recovered, runtime._read(state)['final_report_ref'])
    assert report['status'] == expected_status
    assert report['verified'] is not final_failure
    assert report['accepted_commit'] == accepted_commit
    assert runtime.job(state).accepted_commit == accepted_commit
    assert runtime._read(state)['lineage'] == lineage
    assert engine.workspace.head() == accepted_commit
    assert executor.requests == requests
