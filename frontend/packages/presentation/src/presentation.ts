const phases: Record<string, string> = {
  STARTING: '启动', PREPARE: '准备', EXPLORE: '探索', REPRODUCE: '复现', DIAGNOSE: '诊断',
  PATCH: '修补', VERIFY: '验证', REVIEW: '审批', FINALIZE: '收尾',
};
const outcomes: Record<string, string> = {
  FIX_VERIFIED: '修复已通过本地验证', NO_BUG_FOUND: '当前测试范围内未发现问题',
  BUG_CONFIRMED: '已确认存在缺陷', LOOP_DETECTED: '检测到死循环',
  INCONCLUSIVE: '证据不足，无法确定', REPAIR_EXHAUSTED: '修复次数已用尽',
  POLICY_BLOCKED: '被策略阻止', INFRA_FAILURE: '运行环境故障',
};
const events: Record<string, string> = {
  'run.started': '运行开始', 'run.finished': '运行结束', 'run.error': '运行错误',
  'run.continued': '非成功结束后继续执行', 'run.continuation_requested': '用户请求继续原任务',
  'model.started': '模型开始', 'model.called': '模型调用完成', 'model.usage': '模型用量',
  'model.decision': '模型决策摘要', 'model.request.persisted': '模型输入已保存',
  'model.response.persisted': '模型输出已保存', 'model.error.persisted': '模型错误已保存',
  'state.changed': '状态切换', 'tool.started': '工具开始', 'tool.completed': '工具完成',
  'tool.error': '工具执行失败', 'evidence.damaged': '证据损坏',
  'retrieval.degraded': '修复记忆未启用',
  'gate.decided': '验证门禁结论', 'patch.applied': '补丁已应用', 'validation.failed': '验证失败',
  'loop.suspected': '疑似死循环', 'loop.detected': '检测到死循环',
  'input.applied': '补充输入已记录', 'subtask.completed': '子任务已完成',
  'worker.created': 'Worker 已创建', 'worker.queued': 'Worker 排队中',
  'worker.started': 'Worker 开始执行', 'worker.progress': 'Worker 执行进展',
  'worker.retrying': 'Worker 正在重试', 'worker.completed': 'Worker 已完成',
  'worker.partial': 'Worker 部分成功', 'worker.failed': 'Worker 执行失败',
  'worker.cancelled': 'Worker 已取消', 'worker.canceled': 'Worker 已取消',
  'worker.expired': 'Worker 已过期', 'worker.joined': 'Worker 结果已汇总',
  'worker.result.persisted': 'Worker 结果已保存',
  'workers.joined': 'Worker 结果已汇总', 'subtasks.joined': '子任务结果已汇总',
};
const services: Record<string, string> = {test: '测试', repair: '修复', chat: '对话', unknown: '模式未记录'};
const workerStatuses: Record<string, string> = {
  CREATED: '已创建', QUEUED: '排队中', RUNNING: '执行中', RETRYING: '重试中',
  SUCCEEDED: '已完成', PARTIAL: '部分成功', FAILED: '失败', CANCELLED: '已取消', EXPIRED: '已过期',
};
const workerRoles: Record<string, string> = {
  browser_operator: '浏览器操作者', browser: '浏览器操作者',
  code_explorer: '代码探索者', code_investigator: '代码探索者',
  evidence_reviewer: '证据审查员', test_planner: '测试规划者', verifier: '验证者',
};

export const phaseLabel = (phase: string) => phases[phase.toUpperCase()] || phase;
export const outcomeLabel = (outcome: string) => outcomes[outcome] || outcome;
export const eventLabel = (event: string) => events[event] || event;
export const serviceLabel = (service: string) => services[service] || service;
export const workerStatusLabel = (status: string) => workerStatuses[status.toUpperCase()] || status;
export const workerRoleLabel = (role: string) => workerRoles[role] || role;
// 交付发布状态：published 为已推送远端修复分支（不建 PR），rejected 为人工审批拒绝交付。
const publications: Record<string, string> = {
  published: '已发布', local: '已生成本地提交', succeeded: '已发布', failed: '发布失败', rejected: '已拒绝交付',
  disabled: '未启用发布', skipped: '已跳过', pending: '等待发布',
};
export const publicationLabel = (status: string) => publications[status] || status;

// ---------- 语气映射：各页统一按语义着色（badge / alert / status-dot 的修饰类） ----------
export type Tone = 'success' | 'warning' | 'danger' | 'info' | 'neutral';
// 仍在进行中的运行状态：总览“运行中”指标与助手就绪检查共用。
export const activeRunStatuses = ['running', 'paused', 'waiting_input', 'waiting_approval', 'stopping'];
export const isActiveRunStatus = (status: string) => activeRunStatuses.includes(status.toLowerCase());
const statusTones: Record<string, Tone> = {
  running: 'info', paused: 'warning', waiting_input: 'warning', waiting_approval: 'warning', stopping: 'warning',
  completed: 'success', failed: 'danger', abnormal: 'danger', blocked: 'danger',
  cancelled: 'neutral', stopped: 'neutral', superseded: 'neutral', idle: 'neutral',
};
const outcomeTones: Record<string, Tone> = {
  FIX_VERIFIED: 'success', NO_BUG_FOUND: 'success', BUG_CONFIRMED: 'warning', INCONCLUSIVE: 'neutral',
  LOOP_DETECTED: 'danger', REPAIR_EXHAUSTED: 'danger', POLICY_BLOCKED: 'danger', INFRA_FAILURE: 'danger',
};
const workerTones: Record<string, Tone> = {
  CREATED: 'neutral', QUEUED: 'warning', RUNNING: 'info', RETRYING: 'warning', SUCCEEDED: 'success',
  PARTIAL: 'warning', FAILED: 'danger', CANCELLED: 'danger', EXPIRED: 'danger',
};
const checkTones: Record<string, Tone> = {pass: 'success', fail: 'danger', error: 'danger', inconclusive: 'warning'};
const publicationTones: Record<string, Tone> = {
  published: 'success', succeeded: 'success', local: 'info', pending: 'warning',
  failed: 'danger', rejected: 'danger', disabled: 'neutral', skipped: 'neutral',
};
export const statusTone = (status: string): Tone => statusTones[status.toLowerCase()] || 'neutral';
export const outcomeTone = (outcome: string): Tone => outcomeTones[outcome.toUpperCase()] || 'neutral';
export const workerTone = (status: string): Tone => workerTones[status.toUpperCase()] || 'neutral';
export const checkTone = (status: string): Tone => checkTones[status.toLowerCase()] || 'neutral';
export const publicationTone = (status: string): Tone => publicationTones[status.toLowerCase()] || 'neutral';

// 错误字段转文本：后端部分记录的 error 是 {code, message, retryable} 对象（类型声明为 string），
// React 直接渲染对象会整页崩溃，所有展示错误的位置统一经过这里。
export function errorText(value: unknown): string {
  if (value === null || value === undefined) return '';
  if (typeof value === 'string') return value;
  if (typeof value !== 'object') return String(value);
  const record = value as {message?: unknown; code?: unknown};
  if (typeof record.message === 'string' && record.message.trim()) return record.message;
  if (typeof record.code === 'string' && record.code.trim()) return record.code;
  return JSON.stringify(value);
}
