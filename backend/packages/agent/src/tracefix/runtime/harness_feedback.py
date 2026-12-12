"""Harness 反馈闭环：失败证据摘要、失败候选签名、增量交接与纠偏上下文。

注入编码 agent 的文本一律先经 sanitize/scrub 与 SDK 凭据原值清洗，再按字符预算裁剪；
预算口径与 coder_evidence 的 EVIDENCE_* 一致（按字符计）。
"""
from __future__ import annotations

import json
from datetime import datetime, timezone

from tracefix.runtime.contracts import digest
from tracefix.runtime.harness import clip, scrub
from tracefix.storage.artifacts import sanitize

FEEDBACK_TOTAL = 12000
FEEDBACK_CHECK_LIMIT = 2400
FEEDBACK_MIN_ENTRY = 300
FEEDBACK_DIFF_LIMIT = 3000
# 单项失败检查内各字段占 FEEDBACK_CHECK_LIMIT 的份额；失败断言/错误消息最重要。
FEEDBACK_FIELD_SHARES = {'message': 0.4, 'expected': 0.15, 'actual': 0.15, 'console': 0.15, 'network': 0.15}
HANDOFF_TOTAL = 4000
HANDOFF_ITEM_LIMIT = 300
HANDOFF_PENDING_LIMIT = 5
FAILED_CANDIDATES_LIMIT = 8
SIGNATURE_CHECKS_LIMIT = 5
SIGNATURE_LINE_LIMIT = 200
REDACTED = '[REDACTED]'
CORRECTION_AWAITING, CORRECTION_SETTLED = 'awaiting_verdict', 'settled'
CHECK_LABELS = {'static': '静态检查', 'unit': '单元测试', 'build': '构建', 'health': '健康检查',
                'original': '原问题重测', 'regression': '回归测试', 'behavior': '业务行为场景'}
REASON_LABELS = {'verification_failed': '宿主验证失败', 'duplicate_candidate': '重复提交已失败方案',
                 'strategy_correction': '无进展纠偏中止'}


def redact_secrets(text, secrets=()):
    for secret in secrets:
        if secret:
            text = text.replace(secret, REDACTED)
    return text


def clean_text(value, secrets=()):
    """统一凭据清洗：通用脱敏 + SDK prompt 补充脱敏 + 凭据原值替换。"""
    text = scrub(sanitize(value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)))
    return redact_secrets(text, secrets)


def clean_values(values, secrets=(), limit=HANDOFF_ITEM_LIMIT):
    return list(dict.fromkeys(clip(clean_text(value, secrets), limit)['content'] for value in values if value))


def _check_name(kind, scenario_id=None):
    label = CHECK_LABELS.get(kind, kind or '检查')
    return f'{label}（{scenario_id}）' if scenario_id else label


def _command_entry(kind, name, result, evidence_ref):
    exit_code = result.get('exit_code')
    output = result.get('error') or result.get('output') or result.get('stderr') or ''
    if not output:
        output = json.dumps({key: value for key, value in result.items() if key not in {'passed', 'kind'}},
                            ensure_ascii=False)
    argv = result.get('executed_argv')
    return {'kind': kind, 'name': name + (' ' + ' '.join(argv) if isinstance(argv, list) else ''),
            'passed': False, 'message': output, 'expected': '退出码 0',
            'actual': f'退出码 {exit_code}' if exit_code is not None else '未获得退出码',
            'console': '', 'network': '', 'evidence_refs': [evidence_ref] if evidence_ref else []}


def _assertion_text(item):
    assertion = item.get('assertion') if isinstance(item, dict) else None
    if not isinstance(assertion, dict):
        return str(item)
    locator = assertion.get('locator') or {}
    return f'{locator.get("role")} "{locator.get("name")}" {assertion.get("condition") or "visible"}'


def _assertion_entry(engine, state, kind, name, result, evidence_ref):
    failing = [item for item in result.get('assertions') or [] if not (isinstance(item, dict) and item.get('passed'))]
    expected = '; '.join(_assertion_text(item) for item in failing)
    actual = '; '.join(f'匹配 {item.get("matches")} 个元素' if isinstance(item, dict) else str(item)
                       for item in failing)
    business = result.get('business_check') or result.get('error_code')
    message = ('断言未通过：' + expected if expected else '验证未通过') + (f'（{business}）' if business else '')
    observation_ref = result.get('observation_ref')
    observation = engine.get(state, observation_ref) if observation_ref else {}
    refs = [evidence_ref, observation_ref, observation.get('screenshot_ref')]
    return {'kind': kind, 'name': name, 'passed': False, 'message': message, 'expected': expected,
            'actual': actual or result.get('error') or '', 'console': observation.get('console') or '',
            'network': observation.get('network') or '', 'evidence_refs': [ref for ref in refs if ref]}


def _failed_result_entries(engine, state, kind, name, result, artifact_ref):
    commands = result.get('command_results')
    if isinstance(commands, list) and commands:
        failing = [item for item in commands if isinstance(item, dict) and item.get('passed') is not True]
        return [_command_entry(kind, name, item, artifact_ref) for item in failing or [result]]
    checkpoints = result.get('checkpoint_refs')
    if isinstance(checkpoints, list) and checkpoints:
        values = [(ref, engine.get(state, ref)) for ref in checkpoints]
        failing = [(ref, value) for ref, value in values if value.get('passed') is not True]
        return [_assertion_entry(engine, state, kind, name, value, ref) for ref, value in failing] or [
            _assertion_entry(engine, state, kind, name, result, artifact_ref)]
    if 'assertions' in result or result.get('observation_ref'):
        return [_assertion_entry(engine, state, kind, name, result, artifact_ref)]
    return [_command_entry(kind, name, result, artifact_ref)]


def _validation_entries(engine, state):
    entries = []
    for ref in state.validation_refs:
        wrapper = engine.get(state, ref)
        if wrapper.get('patch_hash', state.patch_hash) != state.patch_hash:
            continue
        kind = wrapper.get('kind')
        name = _check_name(kind, wrapper.get('scenario_id'))
        if wrapper.get('passed') is True:
            entries.append({'kind': kind, 'name': name, 'passed': True})
            continue
        result = engine.get(state, wrapper['artifact_ref'])
        entries.extend(_failed_result_entries(engine, state, kind, name, result, wrapper['artifact_ref']))
    return entries


def _check_suite_entries(engine, state):
    entries = []
    for ref in state.check_result_refs:
        result = engine.get(state, ref)
        if result.get('status') == 'pass':
            entries.append({'kind': 'check', 'name': result.get('name'), 'passed': True})
            continue
        entries.append({'kind': 'check', 'name': f'{result.get("name")}（{result.get("status")}）',
            'passed': False, 'message': result.get('error') or result.get('actual') or '',
            'expected': result.get('criteria') or '', 'actual': result.get('actual') or '',
            'console': '', 'network': '', 'evidence_refs': list(result.get('evidence_refs') or []) + [ref]})
    return entries


def collect_checks(engine, state):
    """当前候选的全部验证与逐项检查结果；失败项保留原文，由调用方清洗与裁剪。"""
    return _validation_entries(engine, state) + _check_suite_entries(engine, state)


def _clip_entry(entry, secrets, limit):
    item = {'kind': entry['kind'], 'name': clean_text(entry['name'] or '', secrets)}
    truncated = False
    for field, share in FEEDBACK_FIELD_SHARES.items():
        clipped = clip(clean_text(entry.get(field) or '', secrets), int(limit * share))
        item[field] = clipped['content']
        truncated = truncated or bool(clipped.get('truncated'))
    item['evidence_refs'] = list(dict.fromkeys(entry.get('evidence_refs') or []))
    if truncated:
        item['truncated'] = True
    return item


def _entry_key(entry):
    return digest([entry['kind'], entry['name'], entry.get('message'), entry.get('expected'), entry.get('actual')])


def budget_checks(entries, secrets=(), total=FEEDBACK_TOTAL):
    """失败项优先、按检查去重、按字符预算裁剪；通过项只汇成一行。"""
    failed, passed, seen, omitted, remaining = [], [], set(), 0, total
    for entry in entries:
        if entry['passed']:
            passed.append(f'{entry["kind"]}:{clean_text(entry["name"] or "", secrets)}')
            continue
        key = _entry_key(entry)
        if key in seen:
            continue
        seen.add(key)
        if remaining < FEEDBACK_MIN_ENTRY:
            omitted += 1
            continue
        item = _clip_entry(entry, secrets, min(FEEDBACK_CHECK_LIMIT, remaining))
        remaining -= len(json.dumps(item, ensure_ascii=False))
        failed.append(item)
    names = list(dict.fromkeys(passed))
    return {'failed_checks': failed, 'omitted_checks': omitted,
            'passed_summary': '通过：' + '、'.join(names) if names else '无通过项'}


def failure_digest(engine, state, *, secrets=()):
    """验证失败时交给编码 agent 的结构化证据：失败检查、通过汇总与候选 diff 摘要。"""
    # diff 摘要与检查共享总预算：整体不超过 FEEDBACK_TOTAL。
    result = budget_checks(collect_checks(engine, state), secrets, FEEDBACK_TOTAL - FEEDBACK_DIFF_LIMIT)
    diff = engine.workspace.diff(state.patch_base_commit or 'HEAD')
    result['candidate_diff'] = clip(clean_text(diff, secrets), FEEDBACK_DIFF_LIMIT)
    result['patch_hash'] = state.patch_hash
    return result


def failed_check_lines(failure, limit=SIGNATURE_CHECKS_LIMIT):
    lines = [f'{check["kind"]}/{check["name"]}: {check.get("message") or check.get("actual") or ""}'
             for check in (failure or {}).get('failed_checks', [])[:limit]]
    return [clip(line, SIGNATURE_LINE_LIMIT)['content'] for line in lines]


def candidate_signature(state, *, harness_task_id, session_id, execution_id, verification_ref,
                        failure_ref, failure, reason):
    return {'patch_hash': state.patch_hash, 'harness_task_id': harness_task_id, 'session_id': session_id,
            'execution_id': execution_id, 'verification_ref': verification_ref, 'failure_ref': failure_ref,
            'reason': reason, 'failed_checks': failed_check_lines(failure),
            'recorded_at': datetime.now(timezone.utc).isoformat()}


def find_signature(state, patch_hash, session_id):
    return next((entry for entry in state.failed_candidate_signatures
                 if entry.get('patch_hash') == patch_hash and entry.get('session_id') == session_id), None)


def failed_candidates_context(state, limit=FAILED_CANDIDATES_LIMIT):
    """prompt 中的已失败方案：签名加一句失败原因。"""
    result = []
    for entry in state.failed_candidate_signatures[-limit:]:
        checks = entry.get('failed_checks') or []
        reason = REASON_LABELS.get(entry.get('reason'), entry.get('reason') or '')
        result.append({'patch_hash': entry['patch_hash'], 'harness_task_id': entry.get('harness_task_id'),
                       'reason': reason + ('：' + checks[0] if checks else '')})
    return result


def active_correction(state):
    """最近一次尚未取得进展的 correct_strategy 恢复；key 在同一 episode 的同一次恢复内稳定。"""
    for index in range(len(state.recovery_episodes) - 1, -1, -1):
        entry = state.recovery_episodes[index]
        if (entry.get('action') == 'correct_strategy' and entry.get('status') == 'continued'
                and not entry.get('progress')):
            return {'index': index, 'entry': entry,
                    'key': digest([entry.get('episode_id'), entry.get('attempt'), entry.get('started_at')])}
    return None


def correction_context(state):
    correction = active_correction(state)
    if correction is None:
        return None
    entry = correction['entry']
    signals = (entry.get('evidence') or {}).get('signals') or []
    return {'recovery': entry.get('action'), 'cause': entry.get('cause'), 'reason': entry.get('reason'),
            'signals': [{key: signal.get(key) for key in ('kind', 'steps', 'count')} for signal in signals],
            'warning': state.loop_warnings[-1] if state.loop_warnings else None}


def mark_correction(state, index, status):
    episodes = [dict(entry) for entry in state.recovery_episodes]
    episodes[index]['harness_correction'] = status
    return episodes


def settle_correction(engine, state):
    """候选取得裁决（验证失败/重复回放）后结束纠偏宽限，恢复步数口径的无进展判定。"""
    correction = active_correction(state)
    if correction is None or correction['entry'].get('harness_correction') != CORRECTION_AWAITING:
        return state
    return engine.changed(state, recovery_episodes=mark_correction(state, correction['index'], CORRECTION_SETTLED))


def handoff_details(engine, state, *, coder_unresolved, pending_titles, secrets=()):
    """交接：最后一次验证仍失败的项 + 编码 agent 自报未决项；下一步与已失败尝试。"""
    failing = [entry for entry in collect_checks(engine, state) if not entry['passed']]
    verification_lines = [f'{entry["kind"]}/{entry["name"]}: {entry.get("message") or entry.get("actual")}'
                          for entry in failing]
    unresolved = clean_values(verification_lines + list(coder_unresolved), secrets)
    next_steps = ['下一增量先核对 unresolved 中的遗留项，再推进自身目标'] if unresolved else []
    next_steps += [f'待领取增量：{title}' for title in clean_values(pending_titles, secrets)[:HANDOFF_PENDING_LIMIT]]
    if not next_steps:
        next_steps = ['全部增量已完成，进入最终累计验收']
    return {'unresolved': unresolved, 'next_steps': next_steps,
            'failed_attempt_refs': [entry['verification_ref'] for entry in state.failed_candidate_signatures]}


def handoff_context(session, handoff, secrets=(), total=HANDOFF_TOTAL):
    """上一增量交接注入下一增量 prompt；整体按字符预算裁剪。"""
    context = {'harness_task_id': session.harness_task_id, 'candidate_commit': handoff.get('candidate_commit'),
               'completed': handoff.get('completed') or [], 'unresolved': [], 'next_steps': [],
               'failed_attempts': len(handoff.get('failed_attempt_refs') or [])}
    remaining = total
    for field in ('unresolved', 'next_steps'):
        for value in clean_values(handoff.get(field) or [], secrets):
            if remaining < len(value):
                context['truncated'] = True
                break
            context[field].append(value)
            remaining -= len(value)
    return context
