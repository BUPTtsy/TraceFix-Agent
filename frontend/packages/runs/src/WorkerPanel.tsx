import {useMemo} from 'react';
import {aggregateWorkers, TraceEvent, WorkerSnapshot} from '@tracefix/api-client';
import {errorText, phaseLabel, workerRoleLabel, workerStatusLabel, workerTone} from '@tracefix/presentation';
import {SectionCard} from './common';

const MS_PER_SECOND = 1000;
const activeStatuses = ['RUNNING', 'RETRYING'], queuedStatuses = ['CREATED', 'QUEUED'];

function WorkerCard({worker}: {worker: WorkerSnapshot}) {
  const tone = workerTone(worker.status);
  const failureText = errorText(worker.error);
  const summary = worker.summary || failureText;
  return <article className={'worker-card ' + (worker.active ? 'active' : 'history')}>
    <div className="worker-card-heading">
      <div className="worker-role"><span className={'status-dot ' + tone} aria-hidden="true"/><strong>{workerRoleLabel(worker.roleLabel || worker.role) || 'Worker'}</strong><small className="mono">{worker.workerId}</small></div>
      <span className={'badge ' + tone}>{workerStatusLabel(worker.status)}</span>
    </div>
    <p className="worker-goal">{worker.goal || '未提供任务描述'}</p>
    <div className="worker-card-meta">
      <span>{phaseLabel(worker.phase)}</span><span>任务 <span className="mono">{worker.taskId}</span></span>
      {worker.threadId && <span>线程 {worker.threadId}</span>}
      <span>尝试 {worker.attempt}/{worker.maxAttempts}</span>
      {worker.durationMs !== undefined && <span>{Math.max(0, Math.round(worker.durationMs / MS_PER_SECOND))} 秒</span>}
      {worker.resultRef && <span>结果 <span className="mono">{worker.resultRef}</span></span>}
    </div>
    {summary && <p className={'worker-summary' + (failureText && !worker.summary ? ' failure-text' : '')}>{summary}</p>}
  </article>;
}

function WorkerGroup({title, workers}: {title: string; workers: WorkerSnapshot[]}) {
  if (!workers.length) return null;
  return <div className="worker-group"><h4>{title} <span className="count">{workers.length}</span></h4>
    <div className="worker-list">{workers.map(worker => <WorkerCard key={worker.workerId} worker={worker}/>)}</div></div>;
}

// 子 Agent 面板以审计事件聚合状态；运行、排队与历史结果分别展示，便于观察并发占用和失败隔离。
export function WorkerPanel({events}: {events: TraceEvent[]}) {
  const aggregate = useMemo(() => aggregateWorkers(events), [events]);
  if (!aggregate.workers.length) return null;
  const activeWorkers = aggregate.workers.filter(worker => activeStatuses.includes(worker.status.toUpperCase()));
  const queuedWorkers = aggregate.workers.filter(worker => queuedStatuses.includes(worker.status.toUpperCase()));
  const historyWorkers = aggregate.workers.filter(worker => !activeWorkers.includes(worker) && !queuedWorkers.includes(worker));
  return <SectionCard id="run-workers" icon="spark" className="worker-panel"
    title={<>并发 Workers <span className="count">{aggregate.workers.length}</span></>}
    description="动态角色由 Supervisor 派发；读取可并行，写入由运行时互斥。"
    actions={<span className="worker-capacity"><strong>{aggregate.active}</strong> / {aggregate.maxConcurrency} 活动</span>}>
    <WorkerGroup title="活动 Worker" workers={activeWorkers}/>
    <WorkerGroup title="排队中" workers={queuedWorkers}/>
    <WorkerGroup title="历史结果" workers={historyWorkers}/>
  </SectionCard>;
}
