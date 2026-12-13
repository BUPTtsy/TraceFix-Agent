from contextlib import ExitStack

from langgraph.errors import GraphInterrupt, GraphRecursionError
from langgraph.types import Command

from tracefix.runtime.contracts import Outcome, Phase, RunStatus
from tracefix.runtime.workflow_checkpoint import WORKFLOW_VERSION, require_compatible_checkpoint


async def run_workflow(engine, state=None, resume=None):
    run_id = state.run_id if state else engine.current_run
    engine.current_run = run_id
    initial = state or engine.store.load(run_id, engine.context.active_scope)
    if initial.harness_job_id and state is None:
        raise RuntimeError('SDK Job 必须通过权威停止回执 claim 后再恢复')
    config = {'configurable': {'thread_id': initial.harness_job_id or run_id}, 'recursion_limit': 1500}
    await require_compatible_checkpoint(engine.graph, config)
    with ExitStack() as writers:
        claim_writers(engine, initial, writers)
        try:
            invocation = workflow_input(engine, state, resume)
            return await engine.graph.ainvoke(invocation, config)
        except GraphInterrupt:
            raise
        except Exception as failure:
            return await finish_graph_failure(engine, failure)
        finally:
            engine._harness_writer_stack = None


def claim_writers(engine, state, writers):
    writers.enter_context(engine.store.writer(state.run_id))
    if state.harness_job_id:
        writers.enter_context(engine.store.writer('harness:' + state.harness_job_id))
        engine._harness_writer_stack = writers
        engine._harness_writer_ids = {state.run_id}


def workflow_input(engine, state, resume):
    if state is None:
        return Command(resume=resume)
    if state.harness_job_id:
        job = engine.harness.job(state)
        if job.status == 'RUNNING' and job.pending_replan:
            current = engine.store.load(job.pending_replan['run_id'], state.scope_id)
            if current.harness_stage != 'initialize':
                current = engine.changed(current, phase=Phase.FINALIZE, harness_stage='initialize', pending_action=None)
            return {**engine.output(current, 'harness_initialize'), 'workflow_version': WORKFLOW_VERSION}
        if job.planning_loop:
            return {**engine.harness.resume_planning_loop(engine, state, job), 'workflow_version': WORKFLOW_VERSION}
        if job.status == 'COMPLETED' or (job.status == 'BLOCKED' and
                job.blocker in {'FINAL_ACCEPTANCE_FAILED', 'TARGET_BASE_CHANGED'}):
            current = engine.store.load(state.run_id, state.scope_id)
            return {**engine.output(current, 'harness_finalize'), 'workflow_version': WORKFLOW_VERSION}
    engine.store.save(state)
    if state.continuation_count:
        engine.event(state, 'run.continued', {
            'continuation_count': state.continuation_count,
            'marker': state.continuation_markers[-1] if state.continuation_markers else None,
            'abnormal_termination': state.abnormal_termination,
        })
    else:
        engine.event(state, 'run.started', {'manifest_ref': state.repo_snapshot_ref})
    return {**engine.output(state, 'prelude'), 'workflow_version': WORKFLOW_VERSION}


async def finish_graph_failure(engine, failure):
    current = engine.store.load(engine.current_run, engine.context.active_scope)
    terminal = {RunStatus.COMPLETED, RunStatus.CANCELLED, RunStatus.ABNORMAL,
                RunStatus.FAILED, RunStatus.SUPERSEDED}
    if (current.harness_job_id or current.run_status in terminal
            or current.execution_mode != 'batch' and not isinstance(failure, GraphRecursionError)):
        raise failure
    if isinstance(failure, GraphRecursionError):
        current = engine.changed(current, phase=Phase.FINALIZE,
            outcome=Outcome.LOOP_DETECTED, run_status=RunStatus.RUNNING,
            abnormal_termination=True, pending_action=None,
            error='图执行次数达到上限，检测到流程未能收敛',
            error_details={'terminal_reason': 'graph_recursion_limit'})
    else:
        current = engine.finish_error(current, failure)
    engine.event(current, 'run.error', {'error': current.error, 'error_details': current.error_details})
    return await engine.finalize(current, 'finalize')
