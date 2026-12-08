import {useState} from 'react';
import {decideApproval, DeliveryApproval, Publication, Run} from '@tracefix/api-client';
import {errorText, publicationLabel} from '@tracefix/presentation';
import {Callout, DiffView, SectionCard} from './common';
import {timeLabel} from './labels';

type Decision = 'approve' | 'reject';
const approvalDecisions: Record<string, string> = {approve: '已批准交付', reject: '已拒绝交付'};
const approvalActors: Record<string, string> = {web: 'Web 控制台', cli: 'CLI'};
const PATCH_HASH_PREVIEW = 12;

// 已提交决定但执行器尚未回写终态时 status 仍为 pending，此时只展示已提交的决定。
const decisionOf = (approval: DeliveryApproval) => approval.decision || (approval.status === 'approved' ? 'approve' : approval.status === 'rejected' ? 'reject' : '');

// 交付审批：SDK Job 最终累计验收后停在 waiting_approval，人工批准后才推送远端分支或保留本地提交；未要求审批的自动交付不展示。
export function approvalPanelKind(run: Run): 'pending' | 'decided' | null {
  const approval = run.approval;
  if (!approval || approval.decided_by === 'auto') return null;
  if (run.status === 'waiting_approval' && (run.can_approve === true || approval.status === 'pending')) return 'pending';
  return decisionOf(approval) ? 'decided' : null;
}

function PendingFacts({run, approval}: {run: Run; approval: DeliveryApproval}) {
  return <dl className="kv">
    <dt>审批 ID</dt><dd><code>{approval.id}</code></dd>
    <dt>已验收提交</dt><dd><code>{approval.accepted_commit || run.accepted_commit || '未记录'}</code></dd>
    <dt>补丁哈希</dt><dd><code title={approval.patch_hash || undefined}>{approval.patch_hash ? approval.patch_hash.slice(0, PATCH_HASH_PREVIEW) : '未记录'}</code></dd>
    <dt>推送远端分支</dt><dd>{approval.publish_branch ? '是，批准后推送修复分支（不创建 PR）' : '否，批准后仅保留本地提交'}</dd>
    <dt>请求时间</dt><dd>{timeLabel(approval.requested_at ?? undefined)}</dd>
  </dl>;
}

function PendingApproval({run, approval, onDecided}: {run: Run; approval: DeliveryApproval; onDecided: () => Promise<void>}) {
  const [busy, setBusy] = useState<'' | Decision>(''), [failure, setFailure] = useState('');
  const taskId = run.taskId;
  async function decide(decision: Decision) {
    if (busy || !taskId) return;
    setBusy(decision); setFailure('');
    try {await decideApproval(taskId, approval.id, decision);}
    catch (error) {setFailure(error instanceof Error ? error.message : errorText(error));}
    finally {await onDecided(); setBusy('');}
  }
  return <SectionCard id="run-approval" icon="alert" title="交付审批" className="approval-pending" description="修复已通过最终累计验收，请核对累计 diff 后决定是否交付。">
    <PendingFacts run={run} approval={approval}/>
    {run.delivery_diff
      ? <details open className="patch-details"><summary>累计 diff</summary><DiffView diff={run.delivery_diff}/></details>
      : <p className="muted">累计 diff 暂不可用{approval.diff_ref ? `（证据 ${approval.diff_ref}）` : ''}。</p>}
    {failure && <Callout tone="danger" role="alert">{failure}</Callout>}
    <div className="button-row approval-actions">
      <button className="primary" type="button" disabled={Boolean(busy) || !taskId} onClick={() => decide('approve')}>{busy === 'approve' ? '提交中…' : '批准交付'}</button>
      <button className="secondary" type="button" disabled={Boolean(busy) || !taskId} onClick={() => decide('reject')}>{busy === 'reject' ? '提交中…' : '拒绝'}</button>
      {!taskId && <span className="muted">缺少任务 ID，暂不能提交审批。</span>}
    </div>
  </SectionCard>;
}

function DecidedApproval({approval, publication}: {approval: DeliveryApproval; publication: Publication | null}) {
  const decision = decisionOf(approval), settled = approval.status !== 'pending';
  return <SectionCard id="run-approval" icon="check-circle" title="交付审批">
    <dl className="kv">
      <dt>审批 ID</dt><dd><code>{approval.id}</code></dd>
      <dt>审批决定</dt><dd>{settled ? approvalDecisions[decision] : `已提交${decision === 'approve' ? '批准' : '拒绝'}，等待交付完成`}</dd>
      <dt>决定方 / 时间</dt><dd>{approval.decided_by ? approvalActors[approval.decided_by] || approval.decided_by : '未记录'} · {timeLabel(approval.decided_at)}</dd>
      <dt>交付结果</dt><dd>{publication ? publicationLabel(publication.status) : '等待交付结果'}</dd>
    </dl>
  </SectionCard>;
}

export function DeliveryApprovalPanel({run, publication, onDecided}: {run: Run; publication: Publication | null; onDecided: () => Promise<void>}) {
  const kind = approvalPanelKind(run);
  if (!kind || !run.approval) return null;
  if (kind === 'pending') return <PendingApproval run={run} approval={run.approval} onDecided={onDecided}/>;
  return <DecidedApproval approval={run.approval} publication={publication}/>;
}
