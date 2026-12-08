import type {Run} from '@tracefix/api-client';
import {Icon} from '@tracefix/presentation/icons';
import {ArtifactsPanel, RuleSnapshotPanel} from './ArtifactsPanel';
import {CheckReportPanel, hasCheckReport} from './CheckReport';
import {approvalPanelKind, DeliveryApprovalPanel} from './DeliveryApproval';
import {ExecutionControl, hasExecutionControl} from './ExecutionControl';
import {GuidancePanel} from './GuidancePanel';
import {IssueList} from './IssueList';
import {RepairResult} from './RepairResult';
import {RunHeader} from './RunHeader';
import {SectionLink, SectionNav} from './SectionNav';
import {LogPanel, TracePanel} from './TracePanel';
import type {Reporter, useRunDetail} from './useRunDetail';
import {WorkerPanel} from './WorkerPanel';

export type RunDetailState = ReturnType<typeof useRunDetail>;
interface RunDetailProps {state: RunDetailState; onSelect: (id: string) => void; report: Reporter}

// 锚点只列出实际渲染的区块。
function buildSectionLinks(run: Run): SectionLink[] {
  return [
    {id: 'run-result', label: '结果'},
    ...(approvalPanelKind(run) ? [{id: 'run-approval', label: '审批'}] : []),
    ...(hasCheckReport(run) ? [{id: 'run-checks', label: '检查'}] : []),
    {id: 'run-issues', label: '问题'},
    {id: 'run-trace', label: '执行过程'},
    {id: 'run-logs', label: '日志'},
    {id: 'run-artifacts', label: '产物'},
  ];
}

// 详情顺序：结论在前（结果、审批、控制、干预），证据在后（检查、问题、Worker、轨迹、日志、产物）。
function RunDetail({run, state, onSelect, report}: RunDetailProps & {run: Run}) {
  const {result, trace, guidance, setGuidance, setDetail, refreshDetail} = state;
  const publication = result?.publication ?? run.publication ?? null;
  return <>
    <RunHeader run={run} trace={trace}/>
    <SectionNav links={buildSectionLinks(run)}/>
    <RepairResult run={run} result={result} publication={publication}/>
    <DeliveryApprovalPanel run={run} publication={publication} onDecided={() => refreshDetail(run.id)}/>
    {hasExecutionControl(run) && <ExecutionControl run={run} onDetail={setDetail} report={report}/>}
    <GuidancePanel run={run} guidance={guidance} onGuidance={setGuidance} report={report}/>
    <CheckReportPanel run={run}/>
    <IssueList run={run}/>
    <WorkerPanel events={trace}/>
    <TracePanel trace={trace}/>
    <LogPanel run={run}/>
    <ArtifactsPanel run={run}/>
    <RuleSnapshotPanel run={run} onSelect={onSelect} report={report}/>
  </>;
}

function DetailPlaceholder({hasRuns}: {hasRuns: boolean}) {
  return <section className="card run-detail-empty">
    <div className="empty-state"><Icon name="runs" size={20}/>
      <h3>{hasRuns ? '从列表中选择一次运行查看详情' : '还没有可查看的运行'}</h3>
      <p>{hasRuns ? '点击任意一行，这里会依次显示结论与修复结果、交付审批、检查项、问题清单、执行轨迹、日志与产物。' : '在助手面板中启动一次测试或修复，运行开始后即可在这里跟踪进度与结果。'}</p>
    </div>
  </section>;
}

// 右栏：未选中 → 引导；加载中 → 状态提示；加载失败 → 说明；否则渲染详情（按 Run ID 重新挂载以清空表单状态）。
export function RunDetailColumn({selectedId, hasRuns, state, onSelect, report}: RunDetailProps & {selectedId: string; hasRuns: boolean}) {
  if (!selectedId) return <DetailPlaceholder hasRuns={hasRuns}/>;
  if (state.detail) return <RunDetail key={state.detail.id} run={state.detail} state={state} onSelect={onSelect} report={report}/>;
  if (state.loading) return <section className="card run-detail-empty"><div className="notice" role="status">正在加载运行详情…</div></section>;
  return <section className="card run-detail-empty">
    <div className="empty-state"><Icon name="alert" size={20}/><h3>暂时无法加载这次运行的详情</h3>
      <p>错误原因见页面顶部提示；页面会自动重试，也可以先选择其他运行。</p></div>
  </section>;
}
