import html
import json
import re

from tracefix.messages import error_message
from tracefix.runtime.contracts import Outcome, Phase, RunStatus, digest
from tracefix.storage.artifacts import sanitize
from tracefix.storage.presentation import label, readable, report_page
from tracefix.storage.reporting import collect_issues, collect_report_images, with_check_report


REPLAN_OUTCOMES = {Outcome.LOOP_DETECTED, Outcome.INCONCLUSIVE, Outcome.REPAIR_EXHAUSTED}


def unverified_after_correction(state):
    """Harness 增量经 correct_strategy 纠偏后仍未验证通过（非用户取消、非被接替），交回只读重规划。"""
    corrected = any(entry.get('action') == 'correct_strategy' for entry in state.recovery_episodes)
    return (bool(state.harness_task_id) and state.outcome in REPLAN_OUTCOMES and corrected
            and state.error != '用户已取消' and not state.superseded_by_run_id)


async def finalize_run(engine, state, *, accept_increment=False):
    if state.harness_job_id:
        engine.harness._check(engine, state)
    state = ensure_outcome(engine, state)
    if unverified_after_correction(state):
        return engine.harness.replan_unverified(engine, state)
    candidate = export_diff(engine, state)
    state, verified = await validate_candidate(engine, state, candidate)
    state, verified, repair_commit = await commit_candidate(
        engine, state, verified, accept_increment=accept_increment)
    state, verified = await validate_committed_candidate(engine, state, verified)
    state, verified, findings = finish_findings(engine, state, verified)
    report = build_report(engine, state, candidate, verified, repair_commit, findings)
    report['cleanup_errors'] = await cleanup_resources(engine)
    enrich_report(engine, state, report, verified)
    state = persist_report(engine, state, report, candidate)
    block_unverified_increment(engine, state)
    target = 'end'
    if accept_increment and state.harness_job_id:
        target = 'harness_accept' if state.outcome == Outcome.FIX_VERIFIED else 'harness_finalize'
    return engine.output(state, target)


def ensure_outcome(engine, state):
    if state.outcome == Outcome.NO_BUG_FOUND and not engine.rules_fully_checked(state, Phase.EXPLORE):
        state = engine.changed(state, outcome=Outcome.INCONCLUSIVE,
                               error='必检规则覆盖不足，不能输出 NO_BUG_FOUND')
    if state.outcome is None:
        state = engine.changed(state, outcome=Outcome.INCONCLUSIVE,
                               error=state.error or '未形成确定性验收结论')
    return state


def export_diff(engine, state):
    error = None
    try:
        text = engine.workspace.diff(state.patch_base_commit or 'HEAD')
    except Exception as failure:
        text, error = '', sanitize(error_message(failure))[:300]
    reference = engine.put(state, text, 'diff', name='最终候选补丁差异')
    return {'text': text, 'ref': reference, 'available': bool(text.strip()), 'error': error}


async def validate_candidate(engine, state, candidate):
    verified = False
    if state.outcome != Outcome.FIX_VERIFIED:
        return state, verified
    try:
        engine.require_repair_rule_coverage(state)
        verified = (candidate['available'] and digest(candidate['text'].encode()) == state.patch_hash
                    and engine.rules_fully_checked(state, Phase.VERIFY)
                    and (not state.repair_source or state.reproduced)
                    and engine.source_acceptance_ready(state)
                    and engine.source_rule_trials_passed(state)
                    and state.error != '用户已取消'
                    and await engine.runtime_verification_passed(state))
    except (OSError, ValueError, KeyError):
        verified = False
    if state.harness_job_id:
        engine.harness._check(engine, state)
    if not verified:
        state = engine.changed(state, outcome=Outcome.INFRA_FAILURE,
            error='最终运行环境、补丁或验证证据已失效，无法输出已验证修复',
            error_details={'terminal_reason': 'final_verification_invalid',
                           'patch_export_error': candidate['error']})
    return state, verified


async def commit_candidate(engine, state, verified, *, accept_increment):
    if not verified:
        return state, False, None
    if state.local_branch:
        return state, True, engine.workspace.head()
    if not state.harness_job_id:
        return state, True, None
    if not accept_increment:
        state = engine.changed(state, outcome=Outcome.INFRA_FAILURE,
            error='候选尚未经过增量接纳，收尾阶段不能创建提交',
            error_details={'terminal_reason': 'increment_not_accepted'})
        return state, False, None
    action = {'action': 'local_commit', 'branch': 'tracefix/' + state.run_id}

    async def commit():
        engine.harness._check(engine, state)
        branch = engine.workspace.branch(action['branch'])
        if digest(engine.workspace.diff(state.patch_base_commit).encode()) != state.patch_hash:
            raise PermissionError('提交后的候选补丁与验证证据不一致')
        return {'branch': branch, 'commit': engine.workspace.head()}

    try:
        receipt = await engine.operation(state, 'local.commit', action, commit)
        state = engine.changed(state, local_branch=receipt['branch'])
        return state, True, receipt['commit']
    except Exception as failure:
        engine.harness._check(engine, state)
        state = engine.changed(state, outcome=Outcome.INFRA_FAILURE,
            error='已验证候选无法创建本地提交',
            error_details={'terminal_reason': 'local_commit_failed',
                           'reason': sanitize(error_message(failure))[:300]})
        return state, False, None


async def validate_committed_candidate(engine, state, verified):
    if verified:
        verified = await engine.runtime_verification_passed(state)
        if state.harness_job_id:
            engine.harness._check(engine, state)
        if not verified:
            state = engine.changed(state, outcome=Outcome.INFRA_FAILURE,
                error='本地提交后的运行环境、补丁或验证证据已失效，拒绝输出已验证修复',
                error_details={'terminal_reason': 'final_verification_invalid'})
    return state, verified


def finish_findings(engine, state, verified):
    try:
        findings = engine.finish_source_findings(state, verified=verified)
    except (OSError, ValueError, KeyError) as failure:
        findings = []
        if verified:
            verified = False
            state = engine.changed(state, outcome=Outcome.INFRA_FAILURE,
                error='来源 Finding 或证据已变化，拒绝回写已验证修复',
                error_details={'integration_blocker': 'finding_source_invalid', 'reason': str(failure)})
    return state, verified, findings


def result_summary(state, candidate, verified):
    summaries = {
        Outcome.FIX_VERIFIED: '修复补丁通过全部确定性验证，可供后续流程消费。',
        Outcome.NO_BUG_FOUND: '本次测试规范未发现缺陷，未生成修复补丁。',
        Outcome.BUG_CONFIRMED: '缺陷已稳定复现；仅测试模式未执行修复。',
        Outcome.REPAIR_EXHAUSTED: '补充上下文并多次追问后仍未形成有效修复，已输出最终结果。',
        Outcome.LOOP_DETECTED: '检测到重复状态或操作循环，已终止并输出最终结果。',
        Outcome.INFRA_FAILURE: '模型调用、浏览器或运行环境发生重大异常，已输出失败结果。',
        Outcome.POLICY_BLOCKED: '运行被执行策略阻止，已输出最终结果。',
        Outcome.INCONCLUSIVE: '现有证据不足以得出确定性验收结论，已输出最终结果。',
    }
    summary = summaries.get(state.outcome, str(state.outcome))
    if state.mode == 'test' and state.check_plan_ref:
        summary = '检查套件已完成，逐项检测结果为 ' + str(state.overall_status or 'INCONCLUSIVE') + '；检测问题直接报告。'
    if candidate['available'] and not verified:
        summary += ' 已导出候选补丁，但该补丁尚未通过全部验证。'
    if state.error:
        summary += ' 原因：' + state.error
    return summary


async def cleanup_resources(engine):
    errors = []
    for name, close in [('browser', engine.browser.close), ('sandbox', engine.runner.close)]:
        try:
            await close()
        except Exception as failure:
            errors.append(label(name) + '：' + sanitize(error_message(failure))[:300])
    for item in getattr(engine.runner, 'cleanup_errors', None) or []:
        errors.append(label('sandbox') + '：' + sanitize(
            f"Docker {item.get('resource')} {item.get('name')} "
            f"清理失败（退出码 {item.get('exit_code')}）：{item.get('message')}")[:300])
    return errors


def final_status(state):
    if state.superseded_by_run_id:
        return RunStatus.SUPERSEDED
    if state.error == '用户已取消':
        return RunStatus.CANCELLED
    if state.outcome == Outcome.LOOP_DETECTED:
        return RunStatus.ABNORMAL
    if (state.overall_status == 'FAILED'
            or state.outcome in {Outcome.INFRA_FAILURE, Outcome.POLICY_BLOCKED, Outcome.REPAIR_EXHAUSTED}
            or isinstance(state.error, str) and state.error.startswith('ModelOutputError:')):
        return RunStatus.FAILED
    return RunStatus.COMPLETED


def build_report(engine, state, candidate, verified, repair_commit, findings):
    fields = (
        'schema_version', 'run_id', 'scope_id', 'mode', 'execution_mode', 'goal', 'parent_run_id',
        'continuation_instruction', 'continuation_count', 'abnormal_termination', 'continuation_markers',
        'superseded_by_run_id', 'inherited_evidence_refs', 'remote_config', 'outcome', 'reproduced',
        'patch_hash', 'patch_base_commit', 'source_manifest', 'environment_digest',
        'baseline_validation_refs', 'validation_refs', 'error', 'error_details', 'model_exchange_refs',
        'reasoning_refs', 'context_manifest_refs', 'compaction_refs', 'rule_ids', 'additional_rule_ids',
        'rule_snapshot_ref', 'rule_snapshot_hash', 'rule_refs', 'rule_coverage',
        'agent_instructions_ref', 'agent_instructions_hash', 'agent_instructions_path',
    )
    report = {field: getattr(state, field) for field in fields}
    report.update(
        run_status=final_status(state), branch=state.local_branch, merged=False,
        repair_commit=repair_commit, patch_diff_ref=candidate['ref'], patch_available=candidate['available'],
        patch_verification='verified' if verified else 'unverified' if candidate['available'] else 'none',
        patch_export_error=candidate['error'], result_summary=result_summary(state, candidate, verified),
        budget=state.budget.model_dump(), evidence_refs=[reference for reference in state.evidence_refs
            if not re.search(r'模型|推理|上下文|指令|记忆|源码|状态|事件', reference)],
        execution_backend=type(engine.runner).__name__, project_id=state.project_id or state.scope_id,
        repo_id=engine.rule_scope(state)['repo_id'],
        guidance=[entry.model_dump(mode='json') for entry in state.guidance],
        guidance_constraints=[entry.model_dump(mode='json') for entry in state.guidance_constraints],
        repair_source=state.repair_source.model_dump(mode='json') if state.repair_source else None,
        source_findings=[finding.model_dump(mode='json') for finding in findings],
        finding_acceptance=finding_acceptance_report(engine, state),
        limits='未发现问题仅适用于本次测试规范覆盖的范围。修复通过仅代表本地验证通过，不代表已合并或发布。')
    return report


def finding_acceptance_report(engine, state):
    return {
        'acceptance_hash': state.finding_acceptance_hash,
        'configuration_ref': state.finding_acceptance_ref,
        'baseline_confirmed': engine.source_acceptance_ready(state) if state.finding_acceptance_ref else None,
        'verification_passed': engine.finding_acceptance_verified(state) if state.finding_acceptance_ref else None,
        'evidence_refs': list(state.finding_acceptance_evidence_refs),
    }


def enrich_report(engine, state, report, verified):
    add_check_report(engine, state, report)
    add_rule_report(engine, state, report)
    report['provenance'] = {
        'scope_id': state.scope_id, 'project_id': state.project_id or state.scope_id,
        'repo_id': engine.rule_scope(state)['repo_id'], 'run_id': state.run_id,
        'repo_snapshot_ref': state.repo_snapshot_ref, 'source_manifest': state.source_manifest,
        'base_commit': engine.source.get('commit'), 'patch_base_commit': state.patch_base_commit,
        'rule_snapshot_hash': state.rule_snapshot_hash, 'rule_snapshot_ref': state.rule_snapshot_ref,
        'finding_ids': [item['id'] for item in report.get('findings', [])],
        'repair_source': report['repair_source'], 'patch_hash': state.patch_hash,
        'finding_acceptance': report['finding_acceptance'], 'verification_refs': list(state.validation_refs),
        'check_result_refs': list(state.check_result_refs), 'evidence_refs': list(state.evidence_refs),
        'verified': verified,
    }
    add_behavior_report(engine, state, report)
    add_issue_report(engine, state, report)
    images, errors = collect_report_images(report, engine.artifacts, state.scope_id, state.run_id)
    report.update(images=images, image_errors=errors)


def add_check_report(engine, state, report):
    if not state.check_plan_ref:
        return
    try:
        report.update(with_check_report(report,
            check_plan=[item.model_dump(mode='json') for item in engine.check_plan(state).items],
            check_results=[engine.get(state, reference) for reference in state.check_result_refs]))
        report.update(check_plan_ref=state.check_plan_ref, check_plan_hash=state.check_plan_hash,
            check_result_refs=state.check_result_refs, initial_check_result_refs=state.initial_check_result_refs,
            check_suite_stage=state.check_suite_stage)
        initial = with_check_report({}, check_plan=report['check_plan'],
            check_results=[engine.get(state, reference) for reference in state.initial_check_result_refs])
        report.update(initial_check_results=initial['check_results'], initial_check_summary=initial['check_summary'])
    except (OSError, ValueError, KeyError, TypeError) as failure:
        report.update(overall_status='FAILED', check_results_error=sanitize(str(failure))[:1500])


def add_rule_report(engine, state, report):
    try:
        snapshot = engine._rule_snapshot(state)
        report['rule_snapshot'] = snapshot.model_dump(mode='json') if snapshot else None
        report['findings'] = ([finding.model_dump(mode='json') for finding in
            engine.rule_library.findings(run_id=state.run_id, scope_id=state.scope_id)] if engine.rule_library else [
            event['payload']['finding'] for event in engine.store.trace(state.run_id, state.scope_id)
            if event['type'] == 'finding.created' and event['payload'].get('finding')])
    except (OSError, ValueError, KeyError) as failure:
        report['rules_error'] = sanitize(str(failure))[:1500]


def add_behavior_report(engine, state, report):
    report['behavior_scenarios_error'] = None
    if not state.test_spec_ref:
        return
    try:
        report['behavior_scenarios'] = [scenario.id for scenario in engine.spec(state).behavior_scenarios]
    except (OSError, ValueError, KeyError, TypeError) as failure:
        report['behavior_scenarios'] = None
        report['behavior_scenarios_error'] = sanitize(f'{type(failure).__name__}: {error_message(failure)}')[:1500]
        engine.event(state, 'run.warning', {'source': 'report_behavior_scenarios',
            'test_spec_ref': state.test_spec_ref, 'error': report['behavior_scenarios_error']})


def add_issue_report(engine, state, report):
    try:
        report.update(collect_issues(state, engine.store.trace(state.run_id, state.scope_id),
                                   lambda reference: engine.get(state, reference)))
    except (OSError, ValueError, KeyError, TypeError) as failure:
        report.update(issues=[], issues_error=sanitize(error_message(failure))[:300], tested_urls=[],
            summary='问题明细不可用：关联证据损坏或无法读取，不能确认问题数量。',
            coverage='问题明细覆盖不可用；请核对损坏证据和运行警告。')
        engine.event(state, 'run.warning', {'source': 'report_issues', 'error': report['issues_error']})


def persist_report(engine, state, report, candidate):
    reference = engine.put(state, report, name='修复报告数据')
    page = report_page(report, artifacts=engine.artifacts, scope_id=state.scope_id, run_id=state.run_id)
    if report.get('issues_error'):
        page = page.replace('<p>未形成有证据的问题记录。</p>',
            '<p>问题明细不可用：' + html.escape(report['issues_error']) + '</p>')
    if report['behavior_scenarios_error']:
        page += '<h2>业务场景覆盖不可用</h2><p>' + html.escape(report['behavior_scenarios_error']) + '</p>'
    if candidate['available']:
        page += '<h2>候选补丁差异</h2><pre>' + html.escape(candidate['text']) + '</pre>'
    html_reference = engine.put(state, page + '</html>', 'html', name='修复报告')
    record_report_memory(engine, state, report)
    state = engine.changed(state, report_ref=reference, run_status=report['run_status'], pending_action=None)
    engine.event(state, 'run.finished', {
        'report_ref': reference, 'html_ref': html_reference, 'outcome': state.outcome,
        'status': state.run_status, 'error': state.error, 'error_details': state.error_details,
        'cancelled': state.run_status == RunStatus.CANCELLED,
    })
    events = engine.store.trace(state.run_id, state.scope_id)
    engine.put(state, events, name='完整事件数据')
    engine.put(state, '\n\n'.join(json.dumps(readable(event), ensure_ascii=False, indent=2) for event in events),
               'txt', name='中文事件日志')
    return state


def record_report_memory(engine, state, report):
    if not (state.reproduced or state.initial_check_result_refs):
        return
    try:
        engine.warn_retrieval_degraded(state)
        engine.retriever.candidate(state, json.dumps(report, ensure_ascii=False),
            'success_recipe' if state.outcome == Outcome.FIX_VERIFIED else 'failure_recipe')
    except Exception as failure:
        engine.event(state, 'run.warning', {'source': 'report_memory',
                                           'error': sanitize(error_message(failure))[:300]})


def block_unverified_increment(engine, state):
    if not state.harness_job_id or state.outcome == Outcome.FIX_VERIFIED:
        return
    job = engine.harness.job(state)
    if job.status == 'RUNNING':
        engine.harness.store.block_job(job.job_id, 'INCREMENT_NOT_VERIFIED',
                                      scope_id=state.scope_id, expected_revision=job.revision)
        engine.harness.project(state)
