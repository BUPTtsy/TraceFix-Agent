"""Harness 反馈闭环：失败证据摘要、失败候选签名、增量交接与纠偏上下文。

注入编码 agent 的文本一律先经 sanitize/scrub 与 SDK 凭据原值清洗，再按预算裁剪；
各段预算是硬上限，按最终 JSON 序列化长度（ensure_ascii=False，含键名、引号与转义）计。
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
FEEDBACK_NAME_LIMIT = 200
FEEDBACK_REFS_LIMIT = 6
PASSED_SUMMARY_LIMIT = 800
# 列表追加一项时的分隔符（", "）长度。
LIST_SEPARATOR = 2
# 单项失败检查内各字段占 FEEDBACK_CHECK_LIMIT 的份额；失败断言/错误消息最重要。
FEEDBACK_FIELD_SHARES = {'message': 0.4, 'expected': 0.15, 'actual': 0.15, 'console': 0.15, 'network': 0.15}
HANDOFF_TOTAL = 4000
HANDOFF_ITEM_LIMIT = 300
HANDOFF_PENDING_LIMIT = 5
FAILED_CANDIDATES_LIMIT = 8
FAILED_CANDIDATES_TOTAL = 2400
LOOP_WARNING_TOTAL = 1200
LOOP_TEXT_LIMIT = 300
LOOP_SIGNALS_LIMIT = 5
SIGNAL_TEXT_LIMIT = 60
SIGNAL_KEYS = ('kind', 'steps', 'count', 'period')
SIGNATURE_CHECKS_LIMIT = 5
SIGNATURE_LINE_LIMIT = 200
REDACTED = '[REDACTED]'
TRUNCATION_MARK = '…[截断]…'
# 失败候选裁决：只有宿主完整验证失败的候选参与重复回放；纠偏中止的候选未经验证，只记为放弃。
VERDICT_VERIFIED_FAILED, VERDICT_ABANDONED = 'verified_failed', 'abandoned'
VERDICT_SCOPE_VIOLATION = 'scope_violation'
# 重规划失败签名集合只登记确实失败的裁决（完整验证失败、越界/超量）；abandoned 未经验证，不是失败证据。
REPLAN_FAILURE_VERDICTS = frozenset({VERDICT_VERIFIED_FAILED, VERDICT_SCOPE_VIOLATION})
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


def serialized_length(value):
    return len(json.dumps(value, ensure_ascii=False))


def fit_text(text, limit):
    """裁剪 text，使其 JSON 序列化长度（含引号与转义）不超过 limit；保留头尾，失败断言常在输出末尾。"""
    if serialized_length(text) <= limit:
        return text, False
    keep = limit - serialized_length(TRUNCATION_MARK)
    while keep > 0:
        head = keep * 2 // 3
        candidate = text[:head] + TRUNCATION_MARK + text[len(text) - (keep - head):]
        overshoot = serialized_length(candidate) - limit
        if overshoot <= 0:
            return candidate, True
        keep -= overshoot
    return '', True


def fit_clean(value, limit, secrets=()):
    return fit_text(clean_text(value if value is not None else '', secrets), limit)[0]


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


def has_verified_failure(engine, state):
    for ref in state.validation_refs:
        wrapper = engine.get(state, ref)
        if wrapper.get('patch_hash') != state.patch_hash or wrapper.get('passed') is not False:
            continue
        if wrapper.get('kind') not in CHECK_LABELS or wrapper['kind'] == 'health':
            continue
        result = engine.get(state, wrapper['artifact_ref'])
        if result.get('failure_kind') not in {'infrastructure', 'environment'} and result.get('passed') is False:
            return True
    return state.check_suite_stage == 'verify' and any(
        engine.get(state, ref).get('status') == 'fail' for ref in state.check_result_refs)


def collect_checks(engine, state):
    """当前候选的全部验证与逐项检查结果；失败项保留原文，由调用方清洗与裁剪。"""
    return _validation_entries(engine, state) + _check_suite_entries(engine, state)


def _clip_entry(entry, secrets, limit):
    """单项失败检查裁剪到序列化长度不超过 limit；固定开销（名称、引用、键名）先扣除，余量按字段份额分配。"""
    refs = list(dict.fromkeys(entry.get('evidence_refs') or []))[:FEEDBACK_REFS_LIMIT]
    item = {'kind': entry['kind'], 'name': fit_clean(entry['name'], FEEDBACK_NAME_LIMIT, secrets),
            **{field: '' for field in FEEDBACK_FIELD_SHARES}, 'evidence_refs': refs, 'truncated': True}
    text_budget = limit - serialized_length(item)
    if text_budget < 0:
        return None
    truncated = False
    for field, share in FEEDBACK_FIELD_SHARES.items():
        # 空串本身序列化为两个引号，已计入固定开销。
        value, cut = fit_text(clean_text(entry.get(field) or '', secrets), 2 + int(text_budget * share))
        item[field], truncated = value, truncated or cut
    if not truncated:
        item.pop('truncated')
    return item


def _entry_key(entry):
    return digest([entry['kind'], entry['name'], entry.get('message'), entry.get('expected'), entry.get('actual')])


def _partition_checks(entries, secrets):
    failed, passed, seen = [], [], set()
    for entry in entries:
        if entry['passed']:
            passed.append(f'{entry["kind"]}:{clean_text(entry["name"] or "", secrets)}')
        elif _entry_key(entry) not in seen:
            seen.add(_entry_key(entry))
            failed.append(entry)
    return failed, list(dict.fromkeys(passed))


def _fit_feedback(result, total):
    if serialized_length(result) <= total:
        return result
    result['truncated'] = True
    for field in ('passed_summary', 'candidate_diff'):
        if field in result:
            result[field] = '' if field == 'passed_summary' else {'content': '', 'truncated': True}
        if serialized_length(result) <= total:
            return result
    while result['failed_checks'] and serialized_length(result) > total:
        result['failed_checks'].pop()
        result['omitted_checks'] += 1
    if serialized_length(result) > total:
        result.pop('patch_hash', None)
    if serialized_length(result) > total:
        return {'truncated': True}
    return result


def budget_checks(entries, secrets=(), total=FEEDBACK_TOTAL):
    """失败项优先、按检查去重；结果整体的序列化长度不超过 total，通过项只汇成一行。"""
    failed, passed = _partition_checks(entries, secrets)
    summary = fit_text('通过：' + '、'.join(passed) if passed else '无通过项', PASSED_SUMMARY_LIMIT)[0]
    # omitted_checks 从全部失败项开始递减：位数只减不增，已度量的长度不会被事后撑大。
    result = {'failed_checks': [], 'omitted_checks': len(failed), 'passed_summary': summary, 'truncated': True}
    for entry in failed:
        remaining = total - serialized_length(result) - LIST_SEPARATOR
        item = _clip_entry(entry, secrets, min(FEEDBACK_CHECK_LIMIT, remaining)) \
            if remaining >= FEEDBACK_MIN_ENTRY else None
        if item is not None:
            result['failed_checks'].append(item)
            result['omitted_checks'] -= 1
    if not result['omitted_checks'] and TRUNCATION_MARK not in summary:
        result.pop('truncated')
    return _fit_feedback(result, total)


def failure_digest(engine, state, *, secrets=()):
    """验证失败时交给编码 agent 的结构化证据：失败检查、通过汇总与候选 diff 摘要，整体不超过 FEEDBACK_TOTAL。"""
    diff = engine.workspace.diff(state.patch_base_commit or 'HEAD')
    content, truncated = fit_text(clean_text(diff, secrets), FEEDBACK_DIFF_LIMIT)
    shell = {'candidate_diff': {'content': content, **({'truncated': True} if truncated else {})},
             'patch_hash': state.patch_hash}
    # 两个对象合并后的序列化长度恰为二者之和（去掉一对花括号、补一个分隔符）。
    available = FEEDBACK_TOTAL - serialized_length(shell)
    checks = budget_checks(collect_checks(engine, state), secrets,
                           available if available >= FEEDBACK_MIN_ENTRY + PASSED_SUMMARY_LIMIT else FEEDBACK_TOTAL)
    return _fit_feedback({**checks, **shell}, FEEDBACK_TOTAL)


def failed_check_lines(failure, limit=SIGNATURE_CHECKS_LIMIT):
    lines = [f'{check["kind"]}/{check["name"]}: {check.get("message") or check.get("actual") or ""}'
             for check in (failure or {}).get('failed_checks', [])[:limit]]
    return [fit_text(line, SIGNATURE_LINE_LIMIT)[0] for line in lines]


def candidate_identity(state, *, harness_task_id, input_commit, acceptance_refs):
    """失败缓存的匹配身份：同一补丁只有在同一输入提交、运行环境与验收集合下才复用已验证失败的裁决。"""
    return {'patch_hash': state.patch_hash, 'harness_task_id': harness_task_id, 'input_commit': input_commit,
            'environment_digest': state.environment_digest, 'test_spec_hash': state.test_spec_hash,
            'acceptance_digest': digest(sorted(acceptance_refs))}


def candidate_signature(identity, *, session_id, execution_id, verification_ref, failure_ref, failure,
                        reason, verdict):
    return {**identity, 'match_key': digest(identity), 'verdict': verdict, 'session_id': session_id,
            'execution_id': execution_id, 'verification_ref': verification_ref, 'failure_ref': failure_ref,
            'reason': reason, 'failed_checks': failed_check_lines(failure),
            'recorded_at': datetime.now(timezone.utc).isoformat()}


def find_signature(state, identity, verdict=VERDICT_VERIFIED_FAILED):
    """按完整匹配身份与裁决查找；默认只找宿主完整验证失败的候选（参与重复回放）。"""
    if any(not entry.get('match_key') or not entry.get('verdict') for entry in state.failed_candidate_signatures):
        raise ValueError(f'Job {state.harness_job_id} 的旧版候选签名无法判定，请重新发起')
    match_key = digest(identity)
    return next((entry for entry in state.failed_candidate_signatures
                 if entry.get('match_key') == match_key and entry.get('verdict') == verdict), None)


def failed_candidates_context(state, secrets=(), limit=FAILED_CANDIDATES_LIMIT, total=FAILED_CANDIDATES_TOTAL):
    """prompt 中的已失败/已放弃方案：签名、裁决加一句原因；新近的优先保留，整体不超过 total。"""
    kept = []
    for entry in reversed(state.failed_candidate_signatures[-limit:]):
        checks = entry.get('failed_checks') or []
        reason = REASON_LABELS.get(entry.get('reason'), entry.get('reason') or '')
        candidate = {'patch_hash': entry['patch_hash'], 'verdict': entry.get('verdict'),
                     'harness_task_id': fit_clean(entry.get('harness_task_id'), HANDOFF_ITEM_LIMIT, secrets),
                     'reason': fit_clean(reason + ('：' + checks[0] if checks else ''), SIGNATURE_LINE_LIMIT, secrets)}
        if serialized_length(kept + [candidate]) > total:
            break
        kept.append(candidate)
    return list(reversed(kept))


def active_correction(state):
    """最近一次尚未取得进展的 correct_strategy 恢复；key 在同一 episode 的同一次恢复内稳定。"""
    for index in range(len(state.recovery_episodes) - 1, -1, -1):
        entry = state.recovery_episodes[index]
        if (entry.get('action') == 'correct_strategy' and entry.get('status') == 'continued'
                and not entry.get('progress')):
            return {'index': index, 'entry': entry,
                    'key': digest([entry.get('episode_id'), entry.get('attempt'), entry.get('started_at')])}
    return None


def _signal_view(signal, secrets):
    return {key: fit_clean(signal[key], SIGNAL_TEXT_LIMIT, secrets) if isinstance(signal[key], str) else signal[key]
            for key in SIGNAL_KEYS if key in signal}


def correction_context(state, secrets=(), total=LOOP_WARNING_TOTAL):
    """纠偏上下文：只保留恢复动作、原因与信号的计数字段，清洗后整体不超过 total。"""
    correction = active_correction(state)
    if correction is None:
        return None
    entry = correction['entry']
    signals = ((entry.get('evidence') or {}).get('signals') or [])[:LOOP_SIGNALS_LIMIT]
    warning = state.loop_warnings[-1] if state.loop_warnings else None
    context = {'recovery': entry.get('action'), 'cause': fit_clean(entry.get('cause'), LOOP_TEXT_LIMIT, secrets),
               'reason': fit_clean(entry.get('reason'), LOOP_TEXT_LIMIT, secrets),
               'signals': [_signal_view(signal, secrets) for signal in signals],
               'warning': _signal_view(warning, secrets) if isinstance(warning, dict) else None}
    while context['signals'] and serialized_length(context) > total:
        context['truncated'] = True
        context['signals'].pop()
    for field in ('warning', 'reason', 'cause'):
        if serialized_length(context) <= total:
            break
        context['truncated'] = True
        context.pop(field)
    return context if serialized_length(context) <= total else {'truncated': True}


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


def handoff_details(engine, state, *, coder_follow_ups, pending_titles, secrets=()):
    """交接两类遗留：unresolved 是宿主验证仍失败的阻塞项（非空时拒绝接纳）；
    follow_ups 是宿主验证通过时编码 agent 自报的遗留事项（建议性，不阻断，注入下一增量并写入报告）。"""
    failing = [entry for entry in collect_checks(engine, state) if not entry['passed']]
    verification_lines = [f'{entry["kind"]}/{entry["name"]}: {entry.get("message") or entry.get("actual")}'
                          for entry in failing]
    follow_ups = clean_values(coder_follow_ups, secrets)
    next_steps = ['下一增量先核对 follow_ups 中的遗留事项，再推进自身目标'] if follow_ups else []
    next_steps += [f'待领取增量：{title}' for title in clean_values(pending_titles, secrets)[:HANDOFF_PENDING_LIMIT]]
    if not next_steps:
        next_steps = ['全部增量已完成，进入最终累计验收']
    return {'unresolved': clean_values(verification_lines, secrets), 'follow_ups': follow_ups,
            'next_steps': next_steps,
            'failed_attempt_refs': [entry['verification_ref'] for entry in state.failed_candidate_signatures]}


def handoff_context(session, handoff, secrets=(), total=HANDOFF_TOTAL):
    """上一增量交接注入下一增量 prompt：全部字段清洗，整体序列化长度不超过 total。"""
    context = {'harness_task_id': fit_clean(session.harness_task_id, HANDOFF_ITEM_LIMIT, secrets),
               'candidate_commit': handoff.get('candidate_commit'),
               'completed': clean_values((handoff.get('completed') or [])[:HANDOFF_PENDING_LIMIT], secrets),
               'follow_ups': [], 'next_steps': [],
               'failed_attempts': len(handoff.get('failed_attempt_refs') or []), 'truncated': False}
    for field in ('follow_ups', 'next_steps'):
        for value in clean_values(handoff.get(field) or [], secrets):
            # 先度量再追加；truncated 由 false 改为 true 只会缩短序列化结果。
            if serialized_length(context) + serialized_length(value) + LIST_SEPARATOR > total:
                context['truncated'] = True
                break
            context[field].append(value)
    while context['completed'] and serialized_length(context) > total:
        context['completed'].pop()
        context['truncated'] = True
    if serialized_length(context) > total:
        context['candidate_commit'] = None
        context['truncated'] = True
    return context if serialized_length(context) <= total else {'truncated': True}
