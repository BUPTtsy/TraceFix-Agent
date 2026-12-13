from __future__ import annotations

from langgraph.errors import GraphInterrupt

from tracefix.execution.browser import MCPActionUnknown, MCPConnectionError
from tracefix.knowledge.assembler import ContextWindowError
from tracefix.messages import error_message
from tracefix.model.gateway import ModelError, ModelOutputError
from tracefix.runtime.contracts import BudgetExceeded, Outcome, Phase, ReplayUnbound, RunState, RunStatus
from tracefix.runtime.guidance import GuidanceRejected
from tracefix.runtime.harness_contracts import ExecutionLockBusy, owner_fence_lost
from tracefix.storage.artifacts import redact, sanitize
from tracefix.storage.harness import HarnessConflict
from tracefix.storage.presentation import label
from tracefix.storage.store import UnknownOperation


TERMINAL_STATUSES = {'COMPLETED', 'FAILED', 'CANCELLED', 'ABNORMAL', 'SUPERSEDED'}
USAGE_METRICS = ('model_calls', 'browser_actions', 'patches', 'subtasks', 'tokens', 'cost_usd')


def restore_node_state(engine, payload):
    state = RunState(**payload['data'])
    saved = engine.store.load(state.run_id, state.scope_id)
    state.guidance = saved.guidance
    state.guidance_constraints = saved.guidance_constraints
    for metric in USAGE_METRICS:
        setattr(state.budget, metric, max(getattr(state.budget, metric), getattr(saved.budget, metric)))
    return state


def node_callable(engine, node):
    async def execute(payload):
        state = restore_node_state(engine, payload)
        try:
            return await getattr(engine, node)(state, payload.get('next_node', 'prepare'))
        except UnknownOperation as error:
            return unknown_operation(engine, state, error)
        except GraphInterrupt:
            raise
        except Exception as error:
            return await handle_failure(engine, state, node, error)

    return execute


def emit_error(engine, state, **details):
    engine.event(state, 'run.error', {'error': state.error,
        'error_details': state.error_details, **details})


def finalize_failure(engine, state, error, details=None):
    state = engine.finish_error(state, error, details=details)
    engine.event(state, 'run.error', {'error': state.error,
        'error_details': state.error_details, 'status': state.run_status})
    return engine.output(state, 'finalize')


def unknown_operation(engine, state, error):
    if state.harness_job_id:
        job = engine.harness.job(state)
        engine.harness.store.block_job(job.job_id, 'EXTERNAL_OPERATION_UNKNOWN',
            scope_id=state.scope_id, expected_revision=job.revision)
        state = engine.changed(engine.store.load(state.run_id, state.scope_id),
            run_status=RunStatus.PAUSED, error=str(error),
            error_details={'status': 'UNKNOWN_OPERATION', 'requires_manual_review': True})
        engine.harness.project(state)
        return engine.output(state, 'end')
    details = {'status': 'UNKNOWN_OPERATION', 'category': 'missing_receipt',
               'requires_manual_review': True}
    if state.execution_mode == 'batch':
        return finalize_failure(engine, engine.store.load(state.run_id, state.scope_id), error, details)
    state = engine.changed(engine.store.load(state.run_id, state.scope_id),
        run_status=RunStatus.PAUSED, error='UNKNOWN_OPERATION（未知操作）：' + str(error),
        error_details=details)
    return engine.output(state, 'paused')


def replan_interrupted(job, state, node, error):
    """重规划进行中（已登记意图待安装，或已安装待领取）的进程/基础设施中断：保持 RUNNING 并暂停，
    以便 confirm_stopped / claim_resume 恢复；权限越界与状态冲突（ValueError）仍按节点失败阻断。"""
    if job.status != 'RUNNING':
        return False
    if not isinstance(error, (OSError, RuntimeError)) or isinstance(error, PermissionError):
        return False
    latest = job.plan_history[-1] if job.plan_history else {}
    installed_for_session = (node == 'harness_initialize' and bool(latest.get('parent_version'))
                             and latest.get('session_id') == state.harness_session_id)
    return bool(job.pending_replan) or installed_for_session


def resumable_interruption(job, state, node, error):
    """不阻断 Job、只暂停 Run 的可恢复中断：重规划中的进程/基础设施中断，或执行锁等待超时（可重试的锁忙）。"""
    return (replan_interrupted(job, state, node, error)
            or job.status == 'RUNNING' and isinstance(error, ExecutionLockBusy))


def harness_failure(engine, state, node, error):
    job = engine.harness.job(state)
    if owner_fence_lost(job, engine.harness.owner, engine.harness.owner_epoch):
        # 执行权已转移：旧进程既不阻断 Job，也不改写 Run（Run 已由新 owner 推进），带冲突结束。
        raise HarnessConflict(f'节点失败时 owner/epoch 已失效：job={job.job_id} node={node} '
            f'owner={engine.harness.owner} owner_epoch={engine.harness.owner_epoch} '
            f'current_epoch={job.owner_epoch}') from error
    interrupted_plan = resumable_interruption(job, state, node, error)
    if job.status == 'RUNNING' and not interrupted_plan:
        # 以本运行时取得的 owner/epoch 原子阻断：检查与阻断之间执行权被取得时 store 仍会拒绝。
        engine.harness.store.block_job(job.job_id, 'HARNESS_NODE_FAILED',
            scope_id=state.scope_id, expected_revision=job.revision,
            owner=engine.harness.owner, owner_epoch=engine.harness.owner_epoch)
    current = engine.store.load(state.run_id, state.scope_id)
    if str(current.run_status) in TERMINAL_STATUSES:
        return engine.output(current, 'end')
    status = (RunStatus.PAUSED if interrupted_plan or engine.harness.job(state).status in
              {'STOPPING', 'STOPPED', 'BLOCKED'} else RunStatus.FAILED)
    current = engine.changed(current, run_status=status,
        error=sanitize(error_message(error))[:1500],
        error_details={'source': 'harness', 'node': node,
            'type': type(error).__name__, 'requires_manual_review': True})
    emit_error(engine, current)
    engine.harness.project(current)
    return engine.output(current, 'end')


def uncertain_failure(engine, state, error):
    details = {**getattr(error, 'details', {}), 'status': getattr(error, 'status', 'PAUSED'),
               'category': getattr(error, 'category', 'runtime')}
    if state.execution_mode == 'batch':
        return finalize_failure(engine, state, error, details)
    if isinstance(error, (MCPConnectionError, MCPActionUnknown)):
        details.setdefault('source', 'browser')
    elif isinstance(error, ModelError):
        details.setdefault('source', 'model')
    state = engine.changed(engine.store.load(state.run_id, state.scope_id),
        run_status=RunStatus.PAUSED, error=sanitize(error_message(error)),
        error_details={**details, 'requires_manual_review': True})
    emit_error(engine, state)
    return engine.output(state, 'paused')


def model_failure(engine, state, error, details):
    if error.status in {'UNKNOWN_OPERATION', 'WAITING_NETWORK'}:
        if state.execution_mode == 'batch':
            return finalize_failure(engine, engine.store.load(state.run_id, state.scope_id), error, details)
        safe_retry = (isinstance(error, ModelError) and error.status == 'WAITING_NETWORK'
            and error.details.get('request_status') == 'not_sent'
            and not error.details.get('requires_manual_review', False)
            and not error.details.get('requires_new_run', False))
        details['requires_manual_review'] = not safe_retry
        state = engine.changed(engine.store.load(state.run_id, state.scope_id),
            run_status=RunStatus.PAUSED,
            error=sanitize(f'{label(error.status)}（{type(error).__name__}）：{error_message(error)}')[:1500],
            error_details=details)
        emit_error(engine, state, status=state.run_status)
        return engine.output(state, 'paused')
    if state.execution_mode == 'batch' and not isinstance(error, ModelOutputError):
        return finalize_failure(engine, engine.store.load(state.run_id, state.scope_id), error, details)
    return None


def replay_failure(engine, state, error, details):
    message = sanitize(f'{type(error).__name__}: {error_message(error)}')[:1500]
    if state.patch_hash:
        state = engine.changed(state, phase=Phase.FINALIZE, outcome=Outcome.INCONCLUSIVE,
            replay_index=0, pending_action=None, error=message,
            error_details={'terminal_reason': 'frozen_replay_unbound'})
        emit_error(engine, state)
        return engine.output(state, 'finalize')
    target = Phase.EXPLORE if state.phase == Phase.REPRODUCE else Phase.DIAGNOSE
    state = engine.changed(state, phase=target, replay_plan_ref=None,
        exploration_plan_ref=None, reproduction_plan_frozen=False,
        replay_index=0, pending_action=None, error=message)
    emit_error(engine, state, error_details=details, action='重新录制重放计划')
    return engine.output(state, 'prelude')


def feedback_failure(engine, state, error, *, permission=False):
    state = engine.store.load(state.run_id, state.scope_id)
    details = ({'feedback': '该动作被策略拒绝，请根据原因重新决策',
                **(error.details if isinstance(error, GuidanceRejected) else {})} if permission else
               {'feedback': '输出未通过校验，请依据错误重新输出'})
    state = engine.changed(state, error=sanitize(f'{type(error).__name__}: {error_message(error)}')[:1500],
        error_details=details, pending_action=None)
    emit_error(engine, state, action='反馈给模型' if permission else '反馈给模型并重试')
    return engine.output(state, 'prelude')


async def handle_failure(engine, state, node, error):
    if node == 'harness_finalize':
        raise error
    if state.harness_job_id:
        return harness_failure(engine, state, node, error)
    if node in {'finalize', 'harness_finalize'}:
        raise error
    if isinstance(error, ContextWindowError) or getattr(error, 'status', None) == 'UNKNOWN_OPERATION':
        return uncertain_failure(engine, state, error)
    if state.execution_mode == 'batch' and getattr(error, 'tracefix_operation_id', None):
        return finalize_failure(engine, state, error, {'status': 'UNKNOWN_OPERATION',
            'category': 'missing_receipt', 'operation_id': error.tracefix_operation_id,
            'requires_manual_review': True})
    current = engine.store.load(state.run_id, state.scope_id)
    signature = engine._error_signature(error)
    state = engine.changed(current, last_error_signature=signature,
        loop_error_signatures=current.loop_error_signatures + [signature])
    _, _, loop_signals = engine._loop_assessment(state)
    model_error = isinstance(error, (ModelError, MCPConnectionError, MCPActionUnknown))
    if loop_signals and not (model_error and error.status in {'UNKNOWN_OPERATION', 'WAITING_NETWORK'}):
        state = await engine._mark_loop(state, engine._loop_state_fingerprint(state), [], loop_signals)
        return engine.output(state, 'finalize' if state.outcome == Outcome.LOOP_DETECTED else 'prelude')
    details = None
    if model_error:
        details = redact({**error.details, 'status': error.status,
            'category': error.category, 'type': type(error).__name__,
            'source': 'model' if isinstance(error, ModelError) else 'browser'})
        result = model_failure(engine, state, error, details)
        if result is not None:
            return result
    if isinstance(error, ReplayUnbound):
        return replay_failure(engine, state, error, details)
    if (isinstance(error, (ModelOutputError, BudgetExceeded))
            or state.execution_mode == 'batch' and isinstance(error, ValueError)):
        return feedback_failure(engine, state, error)
    if isinstance(error, PermissionError):
        return feedback_failure(engine, state, error, permission=True)
    if state.execution_mode == 'batch':
        return finalize_failure(engine, state, error)
    state = engine.changed(engine.store.load(state.run_id, state.scope_id), run_status=RunStatus.PAUSED,
        error=sanitize(f'{type(error).__name__}: {error_message(error)}')[:1500],
        error_details=details or {'requires_manual_review': True}, pending_action=None)
    emit_error(engine, state)
    return engine.output(state, 'paused')
