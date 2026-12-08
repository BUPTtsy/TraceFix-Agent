import {useState} from 'react';
import {loadRun, resumeAgent, Run} from '@tracefix/api-client';
import {errorText, statusTone} from '@tracefix/presentation';
import {Callout, SectionCard} from './common';
import {statusLabel, timeLabel} from './labels';
import type {Reporter} from './useRunDetail';

interface ExecutionControlProps {run: Run; onDetail: (run: Run) => void; report: Reporter}

export const hasExecutionControl = (run: Run) => run.coding_backend === 'claude_sdk' || Boolean(run.can_resume) || Boolean(run.continuationMarkers?.length);

function SdkFacts({run}: {run: Run}) {
  return <>
    <dl className="kv">
      <dt>当前增量</dt><dd><code>{run.current_run_id || run.agentRunId || '尚未分配'}</code></dd>
      <dt>已验收提交</dt><dd><code>{run.accepted_commit || '尚未接纳增量'}</code></dd>
      <dt>验收状态</dt><dd>{run.quality || '等待验收'}</dd>
    </dl>
    {!!run.resume_blockers?.length && <Callout tone="warning" role="status">恢复受阻：{run.resume_blockers.join('；')}</Callout>}
    <p className="muted">继续执行原始目标；新目标请创建新任务。</p>
  </>;
}

function ContinuationMarkers({run}: {run: Run}) {
  if (!run.continuationMarkers?.length) return null;
  return <details className="run-disclosure">
    <summary>非成功结束与继续执行标记 <span className="count">{run.continuationMarkers.length}</span></summary>
    <ol className="marker-list">{run.continuationMarkers.map((marker, index) => <li key={index}>
      <strong>第 {index + 1} 次继续 · {timeLabel(marker.at)}</strong>
      <p>此前状态：{statusLabel(marker.previous_status.toLowerCase())} · {errorText(marker.previous_error) || '未记录错误'}</p>
      <p className="muted">{marker.instruction}</p>
    </li>)}</ol>
  </details>;
}

// SDK 任务状态、恢复按钮与继续执行标记；恢复请求与刷新方式与旧页面一致。
export function ExecutionControl({run, onDetail, report}: ExecutionControlProps) {
  const [resuming, setResuming] = useState(false);
  const sdk = run.coding_backend === 'claude_sdk';
  async function resume() {
    setResuming(true);
    try {await resumeAgent(run.taskId || run.id); onDetail(await loadRun(run.id));}
    catch (error) {report(error);}
    finally {setResuming(false);}
  }
  const status = run.control_status || run.status;
  return <SectionCard id="run-control" icon="activity" title={sdk ? 'SDK 任务' : '继续执行'}
    actions={sdk ? <span className={'badge dot ' + statusTone(status)}>{statusLabel(status)}</span> : undefined}
    description={sdk ? '多增量 SDK Job 的当前进度与恢复入口。' : '此运行曾非成功结束，可在这里查看继续执行记录。'}>
    {sdk && <SdkFacts run={run}/>}
    {run.can_resume && <div className="button-row"><button className="primary" type="button" disabled={resuming} onClick={resume}>{resuming ? '恢复中…' : '继续 SDK Job'}</button></div>}
    <ContinuationMarkers run={run}/>
  </SectionCard>;
}
