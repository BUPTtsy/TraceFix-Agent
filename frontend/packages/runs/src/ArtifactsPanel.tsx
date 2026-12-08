import {FormEvent, useState} from 'react';
import {artifactUrl, deriveRun, Run} from '@tracefix/api-client';
import {Icon} from '@tracefix/presentation/icons';
import {EmptyHint, SectionCard} from './common';
import {isFinishedRun, kibLabel} from './labels';
import type {Reporter} from './useRunDetail';

const DERIVE_GOAL_MAX_LENGTH = 4000;

export function ArtifactsPanel({run}: {run: Run}) {
  const artifacts = run.artifacts || [];
  return <SectionCard id="run-artifacts" icon="download" title="报告与补丁" description="运行产生的报告、补丁与证据文件；HTML 报告直接打开，其余文件下载保存。">
    <div className="artifact-links">
      {artifacts.map(artifact => <a href={artifactUrl(run.id, artifact.ref)} key={artifact.ref} download={!artifact.ref.endsWith('.html')}>
        <Icon name={artifact.ref.endsWith('.html') ? 'file' : 'download'} size={16}/>
        <span className="artifact-name">{artifact.label}</span>
        <small>{kibLabel(artifact.bytes)}</small>
      </a>)}
    </div>
    {!artifacts.length && <EmptyHint icon="file" title="此 Run 尚未产生可下载的报告或补丁。" hint={isFinishedRun(run) ? '运行已结束且未登记产物，可查看进程日志确认原因。' : '运行收尾时会生成报告与补丁，完成后可在这里下载。'}/>}
  </SectionCard>;
}

interface DeriveRunFormProps {run: Run; onSelect: (id: string) => void; report: Reporter}

// 派生 Run 继承父 Run 的规则快照；目标为空时沿用父目标（由 deriveRun 处理）。
function DeriveRunForm({run, onSelect, report}: DeriveRunFormProps) {
  const [goal, setGoal] = useState(''), [deriving, setDeriving] = useState(false);
  async function submit(event: FormEvent) {
    event.preventDefault(); if (deriving) return; setDeriving(true);
    try {const created = await deriveRun(run, goal); if (created.id) onSelect(created.id); setGoal('');}
    catch (error) {report(error);}
    finally {setDeriving(false);}
  }
  return <form className="derive-run-form" onSubmit={submit}>
    <div className="field"><label htmlFor="derive-goal">派生 Run 目标</label>
      <textarea id="derive-goal" value={goal} onChange={event => setGoal(event.target.value)} maxLength={DERIVE_GOAL_MAX_LENGTH} aria-describedby="derive-goal-hint" placeholder="默认沿用父 Run 目标；可填写本次派生 Run 的补充目标"/>
      <span className="field-hint" id="derive-goal-hint">派生 Run 自动继承父 Run 的规则快照；规则选择请在项目空间的“配置规则”中维护。</span></div>
    <div className="button-row"><button className="primary" disabled={deriving}><Icon name="git-branch"/>{deriving ? '启动中…' : '创建派生 Run'}</button></div>
  </form>;
}

export function RuleSnapshotPanel({run, onSelect, report}: DeriveRunFormProps) {
  const snapshot = run.ruleSnapshot;
  const derivable = Boolean(snapshot) && run.status !== 'running' && run.status !== 'stopping';
  return <SectionCard id="run-rules" icon="settings" title="本次规则快照" description={snapshot ? `${snapshot.refs.length} 条规则 · 派生 Run 保留以下版本` : undefined}>
    {snapshot ? <>
      {snapshot.refs.length > 0 && <ul className="rule-snapshot">{snapshot.refs.map(ref => <li key={ref.id}><span className="mono">{ref.id}</span><span className="badge neutral">v{ref.version}</span></li>)}</ul>}
      {run.parentRunId && <p className="muted">父 Run：<span className="mono">{run.parentRunId}</span></p>}
    </> : <EmptyHint icon="info" title="尚未生成规则快照，暂时不能派生 Run。" hint="运行启动并冻结规则后会生成快照。"/>}
    {derivable && <DeriveRunForm run={run} onSelect={onSelect} report={report}/>}
    {snapshot && !derivable && <p className="muted">运行结束后可基于此快照创建派生 Run。</p>}
  </SectionCard>;
}
