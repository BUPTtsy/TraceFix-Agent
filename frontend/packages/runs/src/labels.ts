import type {Guidance} from '@tracefix/api-client';
import type {Tone} from '@tracefix/presentation';
import type {IconName} from '@tracefix/presentation/icons';

// 运行页专用的文案与语气映射；通用映射（阶段、结论、Worker 等）在 @tracefix/presentation。
export const runStatuses: Record<string, string> = {idle: '空闲', running: '运行中', completed: '已结束', abnormal: '异常结束', failed: '失败', cancelled: '已停止', stopped: '已停止', blocked: '已阻塞', superseded: '目标已替换', paused: '已暂停', waiting_input: '等待输入', waiting_approval: '等待审批', stopping: '停止中'};
export const statusLabel = (status: string) => runStatuses[status.toLowerCase()] || status;
// 已到终态的运行：不会再产生新的日志或轨迹。
const terminalStatuses = ['completed', 'failed', 'abnormal', 'cancelled', 'stopped', 'blocked', 'superseded'];
export const isFinishedRun = (run: {status: string; finishedAt?: string}) => Boolean(run.finishedAt) || terminalStatuses.includes(run.status.toLowerCase());
export const timeLabel = (value?: string) => value ? new Date(value).toLocaleString('zh-CN', {hour12: false}) : '—';

const issueStatuses: Record<string, string> = {suspected: '待确认', confirmed: '已确认', reproduced: '已确认', fixed: '已验证修复', not_reproducible: '未稳定复现', wont_fix: '暂不修复', false_positive: '已判定误报'};
const issueTones: Record<string, Tone> = {suspected: 'info', confirmed: 'warning', reproduced: 'warning', fixed: 'success'};
export const issueStatusLabel = (status: string) => issueStatuses[status] || status;
export const issueStatusTone = (status: string): Tone => issueTones[status] || 'neutral';

export const checkStatuses: Record<string, string> = {pass: '通过', fail: '失败', error: '执行错误', inconclusive: '无法判断'};
export const overallStatuses: Record<string, string> = {PASSED: '全部通过', PASSED_WITH_FINDINGS: '通过但有非阻断问题', FAILED: '阻断检查失败', INCONCLUSIVE: '尚无法确定'};
const overallTones: Record<string, Tone> = {PASSED: 'success', PASSED_WITH_FINDINGS: 'warning', FAILED: 'danger', INCONCLUSIVE: 'neutral'};
export const overallTone = (status: string): Tone => overallTones[status] || 'neutral';
export const checkSeverities: Record<string, string> = {blocker: '阻断', critical: '严重', major: '主要', minor: '次要'};

// 改目标（L3）排队后仍需人工确认，确认前单独显示“等待确认”。
const guidanceStatuses: Record<Guidance['status'], string> = {queued: '排队中', applied: '已注入', acknowledged: '已采纳', rejected: '被拒绝', superseded: '已改目标'};
const guidanceTones: Record<Guidance['status'], Tone> = {queued: 'info', applied: 'success', acknowledged: 'success', rejected: 'danger', superseded: 'neutral'};
export const awaitingRetargetConfirm = (entry: Guidance) => entry.level === 'retarget' && entry.status === 'queued' && !entry.confirmed_at;
export const guidanceStatusLabel = (entry: Guidance) => awaitingRetargetConfirm(entry) ? '等待确认' : guidanceStatuses[entry.status];
export const guidanceStatusTone = (entry: Guidance): Tone => awaitingRetargetConfirm(entry) ? 'warning' : guidanceTones[entry.status] || 'neutral';
export const guidanceLevels: Record<Guidance['level'], string> = {hint: '提示 L1', constraint: '约束 L2', retarget: '改目标 L3'};

// 字节数按 KiB 向上取整展示，与旧页面一致。
const BYTES_PER_KIB = 1024;
export const kibLabel = (bytes: number) => `${Math.ceil(bytes / BYTES_PER_KIB)} KiB`;

// 模式图标：修复用扳手、测试用烧瓶，未记录模式用空心圆。
const modeIcons: Record<string, IconName> = {repair: 'wrench', test: 'flask'};
export const modeIcon = (mode: string): IconName => modeIcons[mode] || 'circle';
