import type {ReportIssue, Run} from '@tracefix/api-client';
import {isActiveRunStatus} from '@tracefix/presentation';
import {EmptyHint, ErrorAlert, EvidenceLinks, SectionCard} from './common';
import {issueStatusLabel, issueStatusTone} from './labels';

// 问题条目用 <article>：验收脚本以 `.continuation-detail article` 的第一个元素定位首个问题。
function IssueItem({issue, index, runId}: {issue: ReportIssue; index: number; runId: string}) {
  return <article className="issue-item">
    <h4 className="issue-title"><span className="check-index">{index + 1}</span><span>{issue.title}</span>
      <span className={'badge ' + issueStatusTone(issue.status)}>{issueStatusLabel(issue.status)}</span></h4>
    <dl className="kv">
      <dt>位置</dt><dd>{issue.location}</dd>
      <dt>预期表现</dt><dd>{issue.expected}</dd>
      <dt>实际表现</dt><dd>{issue.actual}</dd>
      <dt>验证结果</dt><dd>{issue.verification}</dd>
    </dl>
    <p className="issue-steps-title">复现步骤</p>
    <ol className="issue-steps">{issue.steps.map((step, stepIndex) => <li key={stepIndex}>{step}</li>)}</ol>
    <EvidenceLinks runId={runId} refs={issue.evidence_refs}/>
  </article>;
}

function missingReportHint(run: Run) {
  return isActiveRunStatus(run.status) ? '问题报告将在本次执行收尾后生成；检测过程可查看进程日志。' : '此历史运行未记录结构化问题描述，可查看原报告及进程日志。';
}

export function IssueList({run}: {run: Run}) {
  const report = run.issueReport;
  const count = report?.issues.length;
  return <SectionCard id="run-issues" icon="alert" title={<>问题清单{count !== undefined && <span className="count">{count}</span>}</>} description={report?.summary}>
    {run.reportError && <ErrorAlert error={run.reportError} title="问题报告读取失败"/>}
    {report && <>
      {report.issues.length > 0
        ? <div className="issue-list">{report.issues.map((issue, index) => <IssueItem key={issue.id} issue={issue} index={index} runId={run.id}/>)}</div>
        : <EmptyHint icon="check-circle" title="本次运行没有记录问题。" hint="如仍怀疑存在缺陷，可补充更具体的目标后再次运行。"/>}
      {(report.coverage || report.limits) && <div className="issue-scope">
        {report.coverage && <p><strong>覆盖范围</strong>{report.coverage}</p>}
        {report.limits && <p><strong>局限</strong>{report.limits}</p>}
      </div>}
    </>}
    {!report && !run.reportError && <EmptyHint icon="info" title="暂无结构化问题报告。" hint={missingReportHint(run)}/>}
  </SectionCard>;
}
