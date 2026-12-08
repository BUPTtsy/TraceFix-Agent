import type {Run, TraceEvent} from '@tracefix/api-client';
import {outcomeLabel, outcomeTone, phaseLabel, serviceLabel, statusTone} from '@tracefix/presentation';
import {Icon} from '@tracefix/presentation/icons';
import {Callout, ErrorAlert} from './common';
import {modeIcon, statusLabel, timeLabel} from './labels';

const RETRIEVAL_FALLBACK = '修复记忆的读写未启用：当前运行未连接 PostgreSQL。配置 PostgreSQL 后重新运行以恢复该能力。';

export function RetrievalWarning({events}: {events: TraceEvent[]}) {
  const degradation = events.find(event => event.type === 'retrieval.degraded');
  if (!degradation) return null;
  const message = degradation.payload?.message;
  return <Callout tone="warning" role="status">{typeof message === 'string' && message.trim() ? message : RETRIEVAL_FALLBACK}</Callout>;
}

// 历史导入记录只有报告文件时间，不推断启动时间与退出码。
function RunMeta({run}: {run: Run}) {
  const imported = Boolean(run.timeSource);
  const items: [string, string][] = [
    ['执行阶段', phaseLabel(run.phase)],
    ...(imported ? [['报告文件时间', timeLabel(run.finishedAt)] as [string, string]]
      : [['开始时间', timeLabel(run.startedAt)], ['结束时间', timeLabel(run.finishedAt)]] as [string, string][]),
    ['退出码', run.exitCode !== undefined && run.exitCode !== null ? String(run.exitCode) : imported ? '历史未记录' : '进程尚未退出'],
    ['工作分支', run.branch || '尚未生成候选分支'],
  ];
  return <dl className="run-meta">
    {items.map(([label, value]) => <div key={label} className={label === '工作分支' ? 'run-meta-wide' : undefined}><dt>{label}</dt><dd className={label === '工作分支' && run.branch ? 'mono' : undefined}>{value}</dd></div>)}
  </dl>;
}

// 详情头部：目标、ID、状态/结论/模式徽章、时间与分支，以及运行级的错误与说明。
export function RunHeader({run, trace}: {run: Run; trace: TraceEvent[]}) {
  return <section className="card run-header" id="run-overview" aria-label="运行概要">
    <div className="run-header-badges">
      <span className={'badge dot ' + statusTone(run.status)}>{statusLabel(run.status)}</span>
      <span className={'badge ' + (run.outcome ? outcomeTone(run.outcome) : 'neutral')}>{run.outcome ? outcomeLabel(run.outcome) : '尚未生成验证结论'}</span>
      <span className="badge neutral"><Icon name={modeIcon(run.mode)} size={12}/>{serviceLabel(run.mode)}</span>
    </div>
    <h2 className="run-goal-title">{run.goal}</h2>
    <p className="run-id"><Icon name="git-commit" size={14}/><span className="mono">{run.agentRunId || run.id}</span></p>
    <RunMeta run={run}/>
    <div className="run-header-alerts">
      <ErrorAlert error={run.error} title="运行错误"/>
      {run.timeSource && <Callout tone="info">此记录导入自历史报告，未记录的服务模式与启动时间不作推断。</Callout>}
      {run.abnormalTermination && <Callout tone="warning">此任务曾非成功结束，已继续执行 {run.continuationCount || 0} 次。此前的轨迹与报告持续保留。</Callout>}
      <RetrievalWarning events={trace}/>
    </div>
  </section>;
}
