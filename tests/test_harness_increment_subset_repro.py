"""复现测试：repair 模式下“中间增量必须通过全量 TestSpec”导致 Job 卡住。

背景（读代码得到的假设）：initializer 把任务拆成多个工作项，每个增量 Run 的 VERIFY 都跑全量 TestSpec
（engine.verify 的 kinds，含 original 原问题断言），工作项的 acceptance_refs 只写进验收记录、不参与筛选。
于是“增量一只做前置改动、本身无法让原问题断言通过；增量二才真正修复”的计划，会让增量一反复 VERIFY 失败、
反复回灌反馈重进编码，增量二永远不会被领取。

本文件只描述当前代码上的实际行为（不是期望行为）：测试在当前代码上应当通过；
一旦业务代码修复了该问题（例如按工作项筛选验收、或中间增量只要求不回归），这些断言会失败，届时应改写本文件。

G3/G4 之后：同一 patch_hash 只完整验证一次，此后重复候选直接回放缓存失败结果；correct_strategy 纠偏后
开启新的 SDK invocation；纠偏失败后只读重规划返回等价计划，以 LOOP_DETECTED 收尾。
重新规划（G5）之前，增量二仍不会被领取。
"""
import asyncio
import json
import time

import pytest

from tracefix.agents.claude_sdk_adapter import ExecutionResult
from tracefix.agents.claude_sdk_config import ClaudeSdkConfig
from tracefix.runtime.contracts import digest
from tracefix.runtime.harness import HarnessRuntime
from tracefix.runtime.smoke import FakeBrowser, FakeRunner, make_engine
from tracefix.storage.harness import MemoryHarnessStore

# 兜底：防止真的无限循环把测试挂住。本机 Windows 上该场景实测约 80 秒自然结束，所以不能设得太紧。
RUN_TIMEOUT_SECONDS = 600

# FakeBrowser 用 'true' in src/value.ts 判断 bug 是否已修：增量一的前置改动内容里不能出现子串 true。
PREPARED_ONLY = 'export const persisted = false;\nexport const prepared = 1;\n'
REAL_FIX = 'export const persisted = true;\n'


@pytest.fixture
def tmp_path(tmp_path_factory):
    # 与 test_harness_graph 一致：使用短目录，避免 Windows MAX_PATH。
    return tmp_path_factory.mktemp('hs')


class PrerequisiteOnlyExecutor:
    """假 SDK：计划 = 增量一(只做前置改动，改不好原问题) -> 增量二(真正修复)，并记录每个工作项的调用次数。"""

    def __init__(self):
        self.requests = []
        self.calls = {}
        self.feedback_seen = []

    async def start(self, request, emit):
        self.requests.append(request)
        payload = json.loads(request.prompt)
        if request.role == 'initializer':
            output = {'commands': [payload['approved_commands']['unit']], 'work_items': [
                {'id': 'increment-one', 'title': '前置改动（本身无法修复原问题）', 'depends_on': [],
                 'acceptance_refs': payload['acceptance_refs'], 'allowed_files': ['src/value.ts'],
                 'writable_files': ['src/value.ts']},
                {'id': 'increment-two', 'title': '真正修复', 'depends_on': ['increment-one'],
                 'acceptance_refs': payload['acceptance_refs'], 'allowed_files': ['src/value.ts'],
                 'writable_files': ['src/value.ts']}]}
        else:
            task = payload['task']['harness_task_id']
            self.calls[task] = self.calls.get(task, 0) + 1
            self.feedback_seen.append((task, bool(payload.get('feedback'))))
            source = request.workspace / 'src/value.ts'
            # 模拟“coder 遵守当前增量范围”：增量一每次（含带 feedback 的重试）都只做同样的前置改动。
            source.write_text(PREPARED_ONLY if task == 'increment-one' else REAL_FIX, encoding='utf-8')
            output = {'summary': 'SDK 候选', 'unresolved': []}
        return ExecutionResult(execution_id=request.execution_id, status='SUCCEEDED',
            sdk_session_id='sdk-' + request.session_id, summary='SDK 候选', structured_output=output)


async def create_engine(tmp_path):
    """与 test_harness_graph.create_harness_engine 同构（去掉注入失败/终验器等无关选项）。"""
    engine, state = make_engine(tmp_path / 'engine')
    store = MemoryHarnessStore(engine.artifacts)
    executor = PrerequisiteOnlyExecutor()
    bound_commit = None

    async def rebind(current, workspace, source):
        nonlocal bound_commit
        source_identity = digest(source)
        if bound_commit != source_identity:
            current.model.decision_calls = 0
            bound_commit = source_identity
        current.workspace, current.source = workspace, source
        current.runner = FakeRunner(digest(source))
        current.browser = FakeBrowser(workspace)
        current.model.workspace = workspace

    config = ClaudeSdkConfig(backend='claude_sdk', model_id='claude-sonnet-4-6',
        credential_ref='env:TEST_ANTHROPIC_KEY', worker_image='sha256:' + 'a' * 64,
        egress_allowlist=['https://api.anthropic.com'])
    harness = HarnessRuntime(store, executor, config, tmp_path / 'h', rebind=rebind)
    engine.store.save(state)
    state = harness.attach(engine, state, console_task_id='console-task', local_commit_authorized=True)
    return engine, state, harness, executor


def events_of(engine, run, kind):
    return [event.get('payload', {}) for event in engine.store.trace(run.run_id, run.scope_id)
            if event['type'] == kind]


async def test_复现_中间增量因全量TestSpec原问题断言失败而卡住_增量二从未被领取(tmp_path):
    """复现“中间增量必须通过全量 TestSpec”，并固定 G3/G4 后的重复候选与纠偏行为：

    1. 增量一首个候选完整 VERIFY，在 original（原问题断言）上失败，登记失败候选签名并回灌结构化反馈；
    2. coder 之后每次都提交同一补丁：patch 节点识别 patch_hash 命中已失败签名，回放缓存失败结果，
       不再跑 static/unit/build/health/original；
    3. 重复回放使状态指纹重复，触发唯一一次 correct_strategy；纠偏后发起新的 SDK invocation（不复用冻结调用），
       prompt 带 failed_candidates 与 loop_warning；
    4. 再次回放后交回只读规划，等价计划触发 LOOP_DETECTED，增量二仍为 PENDING。
    """
    engine, state, harness, executor = await create_engine(tmp_path)
    started = time.monotonic()
    timed_out = False
    try:
        await asyncio.wait_for(engine.run(state), RUN_TIMEOUT_SECONDS)
    except asyncio.TimeoutError:
        timed_out = True
    elapsed = time.monotonic() - started

    # 0. 图自然结束，而不是靠超时兜底。
    assert not timed_out, f'{RUN_TIMEOUT_SECONDS}s 内未结束；增量一已调用 {executor.calls}'
    assert elapsed < RUN_TIMEOUT_SECONDS
    job = harness.store.get_job(state.harness_job_id, scope_id=state.scope_id)
    run = assert_increment_two_never_claimed(engine, state, harness, executor, job)
    patches = assert_single_full_verification(engine, run, executor, job, harness)
    assert_correction_opens_new_invocation(engine, run, executor, patches)


def assert_increment_two_never_claimed(engine, state, harness, executor, job):
    """1–2. 增量一多次调用后交回只读规划，等价计划以 LOOP_DETECTED 收尾，增量二从未被领取。"""
    items = {item.harness_task_id: item for item in harness.store.list_work_items(job.job_id, scope_id=state.scope_id)}
    sessions = harness.store.list_sessions(job.job_id, scope_id=state.scope_id)
    coder_sessions = [session for session in sessions if session.kind == 'coder']
    calls = executor.calls['increment-one']
    assert calls >= 3 and executor.calls.get('increment-two', 0) == 0
    assert executor.feedback_seen == [('increment-one', False)] + [('increment-one', True)] * (calls - 1)
    assert items['increment-one'].status == 'CANDIDATE'
    assert items['increment-two'].status == 'PENDING'
    assert len(coder_sessions) == 1 and coder_sessions[0].harness_task_id == 'increment-one'
    assert not any(session.harness_task_id == 'increment-two' for session in sessions)
    assert job.status == 'BLOCKED' and job.blocker == 'LOOP_DETECTED'
    assert job.planning_loop['cause'] == 'equivalent_plan' and job.plan_version == 1
    assert len([request for request in executor.requests if request.role == 'initializer']) == 2
    assert job.accepted_commit == job.origin_base_commit and job.final_verification_ref is None
    run = engine.store.load(coder_sessions[0].run_id, state.scope_id)
    assert run.outcome.value == 'LOOP_DETECTED'
    assert '基准哈希不匹配' not in (run.error or '')
    assert events_of(engine, run, 'loop.detected')
    return run


def assert_single_full_verification(engine, run, executor, job, harness):
    """3. 同一 patch_hash 只完整验证一次：其余候选全部回放缓存失败结果。"""
    calls = executor.calls['increment-one']
    items = {item.harness_task_id: item for item in harness.store.list_work_items(job.job_id, scope_id=job.scope_id)}
    patches = [patch['patch_hash'] for patch in events_of(engine, run, 'patch.applied')]
    assert len(patches) == calls and len(set(patches)) == 1
    gates = [payload for payload in events_of(engine, run, 'gate.decided') if 'validation' in payload]
    assert gates == [{'validation': 'original', 'passed': False}]
    assert len([event for event in events_of(engine, run, 'tool.started')
                if ':verify.static:' in event['operation_id']]) == 1
    duplicates = events_of(engine, run, 'harness.candidate.duplicate')
    assert len(duplicates) == calls - 1 and all(event['patch_hash'] == patches[0] for event in duplicates)
    assert [entry['patch_hash'] for entry in run.failed_candidate_signatures] == [patches[0]]
    feedback_events = events_of(engine, run, 'harness.gate.decided')
    assert len(feedback_events) == 1
    record = engine.get(run, engine.get(run, feedback_events[0]['feedback_ref'])['verification_ref'])
    validations = [engine.get(run, ref) for ref in record['regression_refs']]
    assert [(item['kind'], item['passed']) for item in validations] == [
        ('static', True), ('unit', True), ('build', True), ('health', True), ('original', False)]
    assert record['acceptance_refs'] == items['increment-one'].acceptance_refs == job.acceptance_refs
    return patches


def assert_correction_opens_new_invocation(engine, run, executor, patches):
    """4. 纠偏后发起新的 invocation，prompt 带已失败方案与 loop_warning。"""
    recoveries = events_of(engine, run, 'recovery.started')
    assert len(recoveries) == 1 and recoveries[0]['recovery']['action'] == 'correct_strategy'
    trace = engine.store.trace(run.run_id, run.scope_id)
    recovery_index = next(index for index, event in enumerate(trace) if event['type'] == 'recovery.started')
    before = {event['payload']['logical_invocation_id'] for event in trace[:recovery_index]
              if event['type'] == 'sdk.execution.started'}
    after = [event['payload']['logical_invocation_id'] for event in trace[recovery_index:]
             if event['type'] == 'sdk.execution.started']
    assert after and after[0] not in before
    assert len(events_of(engine, run, 'harness.strategy.corrected')) == 1
    corrected = json.loads(next(request.prompt for request in executor.requests
        if request.role == 'coder' and request.execution_id == next(
            event['payload']['execution_id'] for event in trace[recovery_index:]
            if event['type'] == 'sdk.execution.started')))
    assert corrected['loop_warning']['recovery'] == 'correct_strategy'
    assert [entry['patch_hash'] for entry in corrected['failed_candidates']] == [patches[0]]
