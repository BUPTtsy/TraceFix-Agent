from __future__ import annotations

from fnmatch import fnmatchcase
from pathlib import PurePosixPath
from typing import Literal

from pydantic import Field, StrictBool, StrictInt, model_validator

from tracefix.runtime.contracts import PATCH_FILE_LIMIT, Contract, digest, new_id


Lifecycle = Literal['CREATED', 'RUNNING', 'STOPPING', 'STOPPED', 'COMPLETED', 'BLOCKED', 'FAILED']
ExecutionStatus = Literal['PREPARED', 'STARTING', 'RUNNING', 'SUCCEEDED', 'INTERRUPTING', 'STOPPED', 'FAILED', 'UNKNOWN']
# 停止时仍为 PREPARED 的执行：宿主先落盘 STARTING 才启动 worker，因此可证明从未有写入者。
UNSTARTED_RECOVERY = 'unstarted_execution'
PLAN_ITEM_FIELDS = ('title', 'acceptance_refs', 'depends_on', 'allowed_files', 'writable_files')
# 冻结配置中的写入范围（本地提交授权、可写与受保护路径）。键名不得落入工件凭据脱敏词表，否则落盘即被整体替换。
FROZEN_WRITE_SCOPE = 'write_scope'


class HarnessJob(Contract):
    schema_version: Literal['harness/1'] = 'harness/1'
    job_id: str = Field(default_factory=lambda: new_id('hjob'))
    scope_id: str
    repo_id: str
    console_task_id: str
    goal_hash: str
    origin_base_commit: str
    accepted_commit: str = ''
    acceptance_refs: list[str]
    backend: Literal['claude_sdk'] = 'claude_sdk'
    local_commit_authorized: bool = False
    plan_version: int = 0
    revision: int = 0
    status: Lifecycle = 'CREATED'
    owner: str | None = None
    owner_epoch: int = 0
    stop_request_id: str | None = None
    blocker: str | None = None
    initialization_ref: str | None = None
    plan_ref: str | None = None
    plan_history: list[dict] = Field(default_factory=list)
    pending_replan: dict | None = None
    planning_loop: dict | None = None
    quality: Literal['RECOVERABLE', 'INCREMENT_VERIFIED', 'MERGE_READY'] = 'RECOVERABLE'
    final_verification_ref: str | None = None
    final_source_manifest: str | None = None
    final_patch_hash: str | None = None
    final_target_commit: str | None = None
    required_target_commit: str | None = None
    config_ref: str | None = None
    config_digest: str = ''

    @model_validator(mode='after')
    def initial_commit(self):
        if not self.accepted_commit:
            self.accepted_commit = self.origin_base_commit
        if not self.acceptance_refs or len(self.acceptance_refs) != len(set(self.acceptance_refs)):
            raise ValueError('目标必须包含不重复的冻结验收项')
        return self


class HarnessWorkItem(Contract):
    schema_version: Literal['harness/1'] = 'harness/1'
    harness_task_id: str = Field(default_factory=lambda: new_id('hwork'))
    job_id: str
    scope_id: str
    title: str
    acceptance_refs: list[str]
    depends_on: list[str] = Field(default_factory=list)
    allowed_files: list[str] = Field(default_factory=list)
    writable_files: list[str] = Field(default_factory=list)
    status: Literal['PENDING', 'READY', 'LEASED', 'CANDIDATE', 'VERIFIED', 'BLOCKED'] = 'PENDING'
    revision: int = 0
    lease_owner: str | None = None
    lease_epoch: int = 0
    lease_expires_at: float | None = None
    verification_ref: str | None = None
    # 安装计划时由 store 分配的全局顺序；领取与列举按它排序，Memory/Postgres 一致。
    plan_order: int = 0

    @model_validator(mode='after')
    def validate_scope(self):
        if not self.acceptance_refs:
            raise ValueError('工作项缺少可执行验收引用')
        if not set(self.writable_files) <= set(self.allowed_files):
            raise ValueError('可写范围必须属于授权范围')
        for path in self.allowed_files:
            if not path or '\\' in path or ':' in path or PurePosixPath(path).is_absolute() or '..' in PurePosixPath(path).parts:
                raise ValueError('文件范围必须是安全的相对路径')
        return self


class HarnessSession(Contract):
    schema_version: Literal['harness/1'] = 'harness/1'
    session_id: str = Field(default_factory=lambda: new_id('hsession'))
    job_id: str
    scope_id: str
    kind: Literal['initializer', 'coder']
    harness_task_id: str | None = None
    run_id: str
    input_commit: str
    status: Lifecycle = 'CREATED'
    revision: int = 0
    owner: str | None = None
    owner_epoch: int = 0
    invocation_no: int = 0
    feedback_ref: str | None = None
    handoff_ref: str | None = None
    verification_ref: str | None = None
    candidate_commit: str | None = None
    source_manifest: str = ''
    patch_hash: str = ''
    environment_digest: str = ''
    test_spec_hash: str = ''
    check_plan_hash: str = ''

    @model_validator(mode='after')
    def kind_identity(self):
        if (self.kind == 'initializer') != (self.harness_task_id is None):
            raise ValueError('initializer 不关联工作项，coder 必须关联工作项')
        return self


class ExecutionAttempt(Contract):
    attempt_no: int
    owner_epoch: int
    reason: str
    sdk_session_id: str | None = None
    checkpoint_ref: str | None = None


class SdkExecution(Contract):
    schema_version: Literal['harness/1'] = 'harness/1'
    execution_id: str = Field(default_factory=lambda: new_id('sdkexec'))
    job_id: str
    scope_id: str
    session_id: str
    node_kind: str
    logical_invocation_id: str
    invocation_no: int
    input_hash: str
    status: ExecutionStatus = 'PREPARED'
    revision: int = 0
    owner: str | None = None
    owner_epoch: int = 0
    attempt_no: int = 1
    attempt_history: list[ExecutionAttempt] = Field(default_factory=list)
    sdk_session_id: str | None = None
    sdk_version: str = ''
    cli_version: str = ''
    model_id: str = ''
    workspace_ref: str | None = None
    result_ref: str | None = None
    checkpoint_ref: str | None = None
    transcript_ref: str | None = None
    observed_usage: dict = Field(default_factory=dict)
    stop_request_id: str | None = None
    event_cursor: int = 0
    pending_operations: list[str] = Field(default_factory=list)


class ArtifactIdentity(Contract):
    schema_version: Literal['harness/1'] = 'harness/1'
    scope_id: str
    job_id: str
    session_id: str
    run_id: str


class InitializationManifest(ArtifactIdentity):
    kind: Literal['initialization_manifest'] = 'initialization_manifest'
    goal_hash: str
    policy_version: str
    input_commit: str
    environment_digest: str
    commands: list[dict]
    healthy: bool
    known_failures: list[str] = Field(default_factory=list)
    versions: dict = Field(default_factory=dict)


class TaskPlan(ArtifactIdentity):
    kind: Literal['task_plan'] = 'task_plan'
    plan_version: int = Field(ge=1)
    acceptance_refs: list[str]
    work_items: list[HarnessWorkItem]

    @model_validator(mode='after')
    def validate_dependencies(self):
        items = {item.harness_task_id: item for item in self.work_items}
        if len(items) != len(self.work_items) or not items:
            raise ValueError('计划必须包含 ID 唯一的工作项')
        visited, active = set(), set()

        def visit(task_id):
            if task_id not in items or task_id in active:
                raise ValueError('工作项依赖缺失或成环')
            if task_id in visited:
                return
            active.add(task_id)
            for dependency in items[task_id].depends_on:
                visit(dependency)
            active.remove(task_id)
            visited.add(task_id)

        for item in items.values():
            if item.job_id != self.job_id or item.scope_id != self.scope_id:
                raise ValueError('工作项不属于计划的 Job/scope')
            visit(item.harness_task_id)
        if set(self.acceptance_refs) != {ref for item in items.values() for ref in item.acceptance_refs}:
            raise ValueError('计划必须完整覆盖冻结目标验收项')
        return self


def plan_fingerprint(plan):
    pending = {item.harness_task_id: item for item in plan.work_items}
    hashes = {}
    while pending:
        ready = [item for item in pending.values() if set(item.depends_on) <= hashes.keys()]
        if not ready:
            raise ValueError('计算计划指纹时发现无法满足的依赖')
        for item in ready:
            hashes[item.harness_task_id] = digest({
                'title': ' '.join(item.title.split()),
                'acceptance_refs': sorted(set(item.acceptance_refs)),
                'allowed_files': sorted(set(item.allowed_files)),
                'writable_files': sorted(set(item.writable_files)),
                'depends_on': sorted(hashes[key] for key in set(item.depends_on))})
            pending.pop(item.harness_task_id)
    return digest(sorted(hashes.values()))


def planned_items_digest(items):
    """planner 结构化输出与安装计划的工作项规范化摘要：只比较计划字段（不含状态与租约），
    保留计划内顺序——领取按安装顺序进行，换序即是另一份计划。"""
    entries = []
    for item in items:
        identity = item.get('id', item.get('harness_task_id'))
        entries.append({'id': identity, **{field: item.get(field, '' if field == 'title' else [])
                                           for field in PLAN_ITEM_FIELDS}})
    return digest(entries)


class ExecutionLockBusy(RuntimeError):
    """执行级目录锁在等待上限内未取得：另一执行者仍在目录临界区内，属可重试的暂时忙碌，不是围栏冲突。"""


def owner_fence_lost(job, owner, owner_epoch):
    """执行权围栏是否已失效：Job 已归属其他 owner，或调用方持有的 epoch 已不是当前 epoch（None 表示不核对该项）。"""
    return (owner is not None and job.owner not in {None, owner}
            or owner_epoch is not None and job.owner_epoch != owner_epoch)


def unstarted_snapshot(execution):
    """未启动执行的停止快照：没有工作区可冻结，改以该执行不可变的调用身份作为可核对内容。"""
    return {'kind': UNSTARTED_RECOVERY, 'execution_id': execution.execution_id,
            'session_id': execution.session_id, 'logical_invocation_id': execution.logical_invocation_id,
            'invocation_no': execution.invocation_no, 'input_hash': execution.input_hash}


def snapshot_changes(before_entries, after_entries, exclusions=()):
    """两份完整快照之间内容或元数据变化的普通文件，与候选导出的改动判定一致（目录不计、排除规则命中不计）。"""
    return sorted(relative for relative, entry in after_entries.items()
                  if entry.get('kind') == 'file' and before_entries.get(relative) != entry
                  and not any(fnmatchcase(relative, pattern) for pattern in exclusions))


def revision_failure_keys(entry):
    """计划版本记录的失败签名集合：触发重规划的签名加该版本内登记的全部失败签名。"""
    keys = set(entry.get('failure_keys') or [])
    if entry.get('failure_key'):
        keys.add(entry['failure_key'])
    return keys


def scope_violation_failure(execution_id, changed_files, writable_files):
    """越界/超量失败证据：宿主生成与 store 复核共用同一构造，绑定执行、实际改动与工作项授权。"""
    changed = sorted(set(changed_files))
    return {'execution_id': execution_id, 'outside_files': sorted(set(changed) - set(writable_files)),
            'writable_files': list(writable_files), 'changed_files': changed,
            'excess_count': max(0, len(changed) - PATCH_FILE_LIMIT), 'file_limit': PATCH_FILE_LIMIT,
            'failed_checks': []}


def scope_violation_identity(harness_task_id, failure):
    """越界签名：增量 + 越界文件集合；纯超量时越界集合为空，改以超量的实际改动集合区分。"""
    overflow = failure['changed_files'] if failure['excess_count'] else []
    return {'harness_task_id': harness_task_id, 'outside_files': failure['outside_files'], 'overflow_files': overflow}


class SessionHandoff(ArtifactIdentity):
    kind: Literal['session_handoff'] = 'session_handoff'
    input_commit: str
    candidate_commit: str
    source_manifest: str
    patch_hash: str
    verification_ref: str
    completed: list[str] = Field(default_factory=list)
    # 阻塞项：宿主验证仍失败的项；非空时 accept_increment 拒绝接纳。
    unresolved: list[str] = Field(default_factory=list)
    # 建议项：宿主验证通过时编码 agent 自报的遗留事项；不阻断接纳，注入下一增量上下文并写入报告。
    follow_ups: list[str] = Field(default_factory=list)
    failed_attempt_refs: list[str] = Field(default_factory=list)
    next_steps: list[str] = Field(default_factory=list)
    environment_digest: str
    pending_operations: list[str] = Field(default_factory=list)


class ExecutionCheckpoint(ArtifactIdentity):
    kind: Literal['execution_checkpoint'] = 'execution_checkpoint'
    execution_id: str
    owner_epoch: int
    status: ExecutionStatus
    workspace_snapshot_ref: str
    # 封存时的冻结输入快照；store 据此与结束快照重算实际改动，复核越界证据。旧 checkpoint 无此字段。
    input_snapshot_ref: str | None = None
    transcript_ref: str | None = None
    sdk_session_id: str | None = None
    event_cursor: int = 0
    recovery_reason: str | None = None
    pending_operations: list[str] = Field(default_factory=list)
    writers_alive: bool
    artifacts_consistent: bool
    stop_request_id: str | None = None
    stop_receipt_ref: str | None = None


class VerificationCommand(Contract):
    command: list[str]
    exit_code: StrictInt
    evidence_ref: str


class VerificationEvidence(ArtifactIdentity):
    kind: Literal['verification_evidence'] = 'verification_evidence'
    candidate_commit: str
    source_manifest: str
    patch_hash: str
    environment_digest: str
    test_spec_hash: str
    check_plan_hash: str
    command: list[str]
    exit_code: StrictInt
    receipt_refs: list[str] = Field(default_factory=list)


class VerificationRecord(ArtifactIdentity):
    kind: Literal['verification_record'] = 'verification_record'
    candidate_commit: str
    input_commit: str
    source_manifest: str
    patch_hash: str
    environment_digest: str
    test_spec_hash: str
    check_plan_hash: str
    acceptance_refs: list[str]
    commands: list[VerificationCommand]
    passed: StrictBool
    reproduction_refs: list[str] = Field(default_factory=list)
    regression_refs: list[str] = Field(default_factory=list)
    target_commit: str | None = None


class HarnessFeedback(ArtifactIdentity):
    kind: Literal['harness_feedback'] = 'harness_feedback'
    execution_id: str
    candidate_commit: str | None = None
    source_manifest: str
    verification_ref: str
    summary: str
    # 反馈来源：验证失败、重复提交已失败候选、无进展纠偏；failure_ref 指向已清洗、已裁剪的结构化失败摘要。
    reason: Literal['verification_failed', 'duplicate_candidate', 'strategy_correction',
                    'scope_violation'] = 'verification_failed'
    failure_ref: str | None = None


class HarnessEvent(Contract):
    event_id: str = Field(default_factory=lambda: new_id('hevent'))
    job_id: str
    scope_id: str
    seq: int
    owner_epoch: int
    type: str
    revision: int
    payload: dict
