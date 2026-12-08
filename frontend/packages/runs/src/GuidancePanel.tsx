import {FormEvent, useState} from 'react';
import {confirmGuidance, Guidance, loadGuidance, Run, submitGuidance} from '@tracefix/api-client';
import {errorText} from '@tracefix/presentation';
import {Callout, EmptyHint, SectionCard} from './common';
import {awaitingRetargetConfirm, guidanceLevels, guidanceStatusLabel, guidanceStatusTone} from './labels';
import type {Reporter} from './useRunDetail';

const GUIDANCE_MAX_LENGTH = 2000;
const guidableStatuses = ['running', 'paused', 'waiting_input'];
interface GuidancePanelProps {run: Run; guidance: Guidance[]; onGuidance: (items: Guidance[]) => void; report: Reporter}

// 只有关联了 Agent Run、非 SDK 且仍在进行的运行才能接收引导。
const canGuide = (run: Run) => Boolean(run.agentRunId) && run.coding_backend !== 'claude_sdk' && guidableStatuses.includes(run.status);

function unavailableHint(run: Run) {
  if (run.coding_backend === 'claude_sdk') return 'SDK 任务不支持运行中引导；需要新目标时请创建新任务。';
  if (!run.agentRunId) return '该运行尚未关联 Agent 执行，暂不能发送引导。';
  return '运行已结束，不能再发送引导；如需调整方向，可在下方“本次规则快照”中创建派生 Run。';
}

function GuidanceEntry({run, entry, busy, onConfirm}: {run: Run; entry: Guidance; busy: boolean; onConfirm: (entry: Guidance) => void}) {
  return <li className="guidance-entry">
    <div className="row"><span className={'badge ' + guidanceStatusTone(entry)}>{guidanceStatusLabel(entry)}</span><span className="muted">{guidanceLevels[entry.level]}</span></div>
    <p className="guidance-text">{entry.text}</p>
    {entry.how_applied && <p className="muted">{entry.how_applied}</p>}
    {entry.rejection_reason && <Callout tone="danger">{errorText(entry.rejection_reason)}</Callout>}
    {run.coding_backend !== 'claude_sdk' && awaitingRetargetConfirm(entry) && <button type="button" className="secondary sm" disabled={busy} onClick={() => onConfirm(entry)}>确认结束当前目标并派生新任务</button>}
    {entry.child_run_id && <p className="muted">子 Run：<span className="mono">{entry.child_run_id}</span></p>}
  </li>;
}

function GuidanceForm({busy, onSubmit}: {busy: boolean; onSubmit: (text: string, level: Guidance['level']) => Promise<boolean>}) {
  const [text, setText] = useState(''), [level, setLevel] = useState<Guidance['level']>('hint');
  async function submit(event: FormEvent) {
    event.preventDefault();
    if (await onSubmit(text, level)) setText('');
  }
  return <form className="guidance-form" onSubmit={submit}>
    <div className="field guidance-level"><label htmlFor="guidance-level">引导类型</label>
      <select id="guidance-level" value={level} onChange={event => setLevel(event.target.value as Guidance['level'])}>
        {Object.entries(guidanceLevels).map(([key, label]) => <option key={key} value={key}>{label}</option>)}
      </select></div>
    <div className="field"><label htmlFor="guidance-text">补充引导</label>
      <textarea id="guidance-text" value={text} onChange={event => setText(event.target.value)} maxLength={GUIDANCE_MAX_LENGTH} required aria-describedby="guidance-hint"
        placeholder={level === 'constraint' ? '不要改 src/legacy；补丁不超过 50 行，或输入约束 JSON' : '描述需要调整的行为…'}/>
      <span className="field-hint" id="guidance-hint">提示只补充信息；约束限制修改范围；改目标需二次确认后才会结束当前目标并派生新任务。</span></div>
    <div className="button-row"><button className="primary" disabled={busy || !text.trim()}>{busy ? '发送中…' : '发送引导'}</button></div>
  </form>;
}

// 对话与干预：引导账本 + 引导表单；提交与确认后都重新拉取完整账本。
export function GuidancePanel({run, guidance, onGuidance, report}: GuidancePanelProps) {
  const [busy, setBusy] = useState(false);
  async function withLedgerRefresh(action: () => Promise<unknown>) {
    setBusy(true);
    try {await action(); onGuidance(await loadGuidance(run.id)); return true;}
    catch (error) {report(error); return false;}
    finally {setBusy(false);}
  }
  const guidable = canGuide(run);
  return <SectionCard id="run-guidance" icon="chat" title="对话与干预" description="运行进行中可补充提示、约束或改目标，Agent 会在后续步骤读取。">
    {guidance.length > 0 && <ul className="guidance-list">{guidance.map(entry => <GuidanceEntry key={entry.id} run={run} entry={entry} busy={busy} onConfirm={item => withLedgerRefresh(() => confirmGuidance(run.id, item.id))}/>)}</ul>}
    {guidable && <GuidanceForm busy={busy} onSubmit={(text, level) => withLedgerRefresh(() => submitGuidance(run.id, text, level))}/>}
    {!guidable && !guidance.length && <EmptyHint icon="chat" title="暂无引导记录。" hint={unavailableHint(run)}/>}
  </SectionCard>;
}
