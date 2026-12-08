import type {RuleStatus} from '@tracefix/api-client';

// 规则字段的中文名与语气：统一规则页与仓库规则配置页共用（@tracefix/rules-ui/ruleLabels）。
export type RuleTone = 'success' | 'warning' | 'danger' | 'info' | 'neutral';

export const statusLabels: Record<string, string> = {draft: '草稿', enabled: '已发布', disabled: '已停用', archived: '已归档'};
export const severityLabels: Record<string, string> = {blocker: '阻断', critical: '严重', major: '主要', minor: '一般'};
export const categoryLabels: Record<string, string> = {functional: '功能', a11y: '无障碍', console: 'Console', network: '网络', visual: '视觉', performance: '性能', security: '安全', i18n: '国际化', 'code-pattern': '代码模式'};
export const detectionTypeLabels: Record<string, string> = {oracle: 'Oracle · 运行时', static: 'Static · 代码', guided: 'Guided · 引导'};

const statusTones: Record<string, RuleTone> = {draft: 'warning', enabled: 'success', disabled: 'neutral', archived: 'neutral'};
const severityTones: Record<string, RuleTone> = {blocker: 'danger', critical: 'warning', major: 'info', minor: 'neutral'};

export const ruleStatusTone = (status: RuleStatus | string): RuleTone => statusTones[status] || 'neutral';
export const severityTone = (severity: string): RuleTone => severityTones[severity] || 'neutral';
export const labelOf = (labels: Record<string, string>, key: string) => labels[key] || key;
