from __future__ import annotations

from tracefix.runtime.contracts import Outcome, digest
from tracefix.storage.artifacts import sanitize


async def close_resources(engine):
    errors = []
    for resource, close in (('browser', engine.browser.close), ('sandbox', engine.runner.close)):
        try:
            await close()
        except Exception as error:
            errors.append(resource + '：' + sanitize(str(error))[:300])
    for error in getattr(engine.runner, 'cleanup_errors', None) or []:
        errors.append('sandbox：' + sanitize(
            f"Docker {error.get('resource')} {error.get('name')} 清理失败"
            f"（退出码 {error.get('exit_code')}）：{error.get('message')}")[:300])
    return errors


def final_report(job, host, cleanup):
    acceptance = host.get('final_acceptance', {})
    verified = job.status == 'COMPLETED' and job.quality == 'MERGE_READY'
    return {'schema_version': job.schema_version, 'job_id': job.job_id,
        'status': job.status, 'quality': job.quality, 'verified': verified,
        'outcome': Outcome.LOOP_DETECTED if job.planning_loop else (
            Outcome.FIX_VERIFIED if verified else Outcome.INCONCLUSIVE),
        'plan_history': job.plan_history, 'planning_loop': job.planning_loop,
        'result_summary': '完整目标通过最终累计验收。' if verified else
            '完整目标未通过最终累计验收：' + (job.blocker or job.status),
        'origin_base_commit': job.origin_base_commit, 'accepted_commit': job.accepted_commit,
        'target_commit': job.final_target_commit,
        'required_target_commit': job.required_target_commit,
        'cumulative_diff_ref': acceptance.get('cumulative_diff_ref'),
        'cumulative_diff_run_id': acceptance.get('run_id'),
        'patch_hash': acceptance.get('patch_hash') or job.final_patch_hash,
        'verification_ref': job.final_verification_ref,
        'increments': host['lineage'], 'blocker': job.blocker,
        'error': acceptance.get('error'), 'error_type': acceptance.get('error_type'),
        'cleanup_errors': cleanup, 'merged': False}


def _plan_details(engine, job, entry):
    details = dict(entry)
    if entry.get('plan_ref'):
        plan = engine.artifacts.json(job.scope_id, entry['run_id'], entry['plan_ref'])
        details['work_items'] = plan['work_items']
    if entry.get('evidence_ref'):
        evidence = engine.artifacts.json(job.scope_id, entry['run_id'], entry['evidence_ref'])
        details['failure_digest'] = evidence['failure_digest']
        details['failed_candidate_signatures'] = evidence['failed_candidate_signatures']
    return details

async def finalize_report(harness, engine, state):
    cleanup = await close_resources(engine)
    job, host = harness.job(state), harness._read(state)
    cleanup = list(dict.fromkeys(host.get('final_cleanup_errors', []) + cleanup))
    report = final_report(job, host, cleanup)
    report['plan_history'] = [_plan_details(engine, job, entry) for entry in job.plan_history]
    if job.planning_loop:
        report['planning_loop'] = _plan_details(engine, job, job.planning_loop)
    report_hash = digest(report)
    cached = host.get('final_report_ref')
    if cached and host.get('final_report_hash') == report_hash:
        cached_run = host.get('final_report_run_id', state.run_id)
        if engine.artifacts.exists(state.scope_id, cached_run, cached):
            return cached
    reference = engine.put(state, report, name='长期任务最终报告')
    host.update(final_report_ref=reference, final_report_run_id=state.run_id,
        final_report_hash=report_hash, final_report_revision=job.revision,
        final_cleanup_errors=cleanup)
    harness._write(state, host)
    engine.event(state, 'harness.finalized', {'report_ref': reference,
        'job_status': job.status, 'quality': job.quality, 'verified': report['verified']})
    return reference
