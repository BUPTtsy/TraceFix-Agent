import type {CheckItem, CheckResult, CheckSummary, Run} from '@tracefix/api-client';
import {artifactUrl} from '@tracefix/api-client';
import {checkTone, Tone} from '@tracefix/presentation';
import {Callout, EvidenceLinks, ErrorAlert, SectionCard} from './common';
import {checkSeverities, checkStatuses, overallStatuses, overallTone} from './labels';

interface CheckListProps {plan: CheckItem[]; results: CheckResult[]; summary?: CheckSummary; runId: string; allowed: Set<string>}
interface CheckEntry {item: CheckItem; result?: CheckResult}

// 报告可能挂在 Run 顶层，也可能在 issueReport 内（旧记录）。
const checkReportOf = (run: Run) => run.check_plan || run.check_results ? run : run.issueReport;
export const hasCheckReport = (run: Run) => {
  const report = checkReportOf(run);
  return Boolean(report && (report.check_plan || report.check_results));
};

function SummaryChips({summary, executed, missing}: {summary: CheckSummary; executed: number; missing: number}) {
  const chips: [string, number, Tone][] = [
    ['通过', summary.passed, 'success'], ['失败', summary.failed, 'danger'], ['执行错误', summary.error, 'danger'],
    ['无法判断', summary.inconclusive, 'warning'], ['阻断未通过', summary.blocker_failed, 'danger'],
  ];
  if (missing > 0) chips.push(['未执行', missing, 'warning']);
  return <div className="check-summary">
    <span className="check-summary-total"><strong>{`已执行 ${executed} / ${summary.total}`}</strong> 项</span>
    <span className="row">{chips.map(([label, count, tone]) => <span key={label} className={'badge ' + (count > 0 ? tone : 'neutral')}>{label} {count}</span>)}</span>
  </div>;
}

function CheckRow({entry, index, runId, allowed}: {entry: CheckEntry; index: number; runId: string; allowed: Set<string>}) {
  const {item, result} = entry;
  const failing = result?.status === 'fail' || result?.status === 'error';
  return <details className="check-item" open={failing}>
    <summary><span className="check-index">{index + 1}</span><span className="check-name">{item.name}</span>
      <span className={'badge ' + (result ? checkTone(result.status) : 'neutral')}>{result ? checkStatuses[result.status] || result.status : '未执行'}</span></summary>
    <div className="check-body">
      <dl className="kv">
        <dt>检查 ID</dt><dd className="mono">{item.id}</dd>
        <dt>来源 / 级别</dt><dd>{item.source === 'user_goal' ? '用户目标' : '配置规则'} · {checkSeverities[item.severity] || item.severity}</dd>
        <dt>检测方式</dt><dd>{item.detector}</dd>
        <dt>检测内容 / 指标</dt><dd>{item.criteria}</dd>
        <dt>实际检测结果</dt><dd>{result?.actual || '尚未记录执行结果'}</dd>
      </dl>
      {result?.error && <ErrorAlert error={result.error}/>}
      {result?.fallback && <Callout tone="warning">已回退模型多模态判断：{result.fallback.reason || '辅助分析器不可用'}{result.fallback.status && ` · ${checkStatuses[result.fallback.status] || result.fallback.status}`}</Callout>}
      <EvidenceLinks runId={runId} refs={result?.evidence_refs || []} allowed={allowed}/>
    </div>
  </details>;
}

// 计划内的检查按计划顺序列出，计划外的结果追加在后。
function CheckResults({plan, results, summary, runId, allowed}: CheckListProps) {
  const plannedIds = new Set(plan.map(item => item.id));
  const entries: CheckEntry[] = [...plan.map(item => ({item, result: results.find(result => result.id === item.id)})),
    ...results.filter(result => !plannedIds.has(result.id)).map(result => ({item: result, result}))];
  const missing = summary?.missing ?? summary?.missing_ids?.length ?? plan.filter(item => !results.some(result => result.id === item.id)).length;
  return <>
    {summary && <SummaryChips summary={summary} executed={summary.executed ?? results.length} missing={missing}/>}
    <div className="check-list">{entries.map((entry, index) => <CheckRow key={entry.item.id} entry={entry} index={index} runId={runId} allowed={allowed}/>)}</div>
  </>;
}

function EvidenceImages({run, images, allowed}: {run: Run; images: NonNullable<Run['images']>; allowed: Set<string>}) {
  const visible = images.filter(image => allowed.has(image.ref) && image.mime === 'image/png');
  if (!visible.length) return null;
  return <div className="evidence-images"><h4>图片证据</h4><div className="evidence-grid">
    {visible.map(image => <figure key={image.ref}>
      <a href={artifactUrl(run.id, image.ref)}><img src={artifactUrl(run.id, image.ref)} alt={image.alt || '页面证据截图'} loading="lazy"/></a>
      <figcaption>{image.alt || '页面证据截图'} · <span className="mono">{image.ref}</span></figcaption>
    </figure>)}
  </div></div>;
}

export function CheckReportPanel({run}: {run: Run}) {
  const report = checkReportOf(run);
  if (!report || (!report.check_plan && !report.check_results)) return null;
  const plan = report.check_plan || [], results = report.check_results || [], initialResults = report.initial_check_results || [];
  const verified = initialResults.length > 0 && results.some(result => result.stage === 'verify');
  const allowed = new Set(run.artifacts?.map(artifact => artifact.ref) || []);
  const overall = report.overall_status;
  return <SectionCard id="run-checks" icon="check" title="逐项检查" description="按检查计划逐项执行的结果；失败项默认展开。"
    actions={overall && <span className={'badge dot ' + overallTone(overall)}>{overallStatuses[overall] || overall}</span>}>
    {verified && <details className="run-disclosure"><summary>修复前检查结果</summary><CheckResults plan={plan} results={initialResults} summary={report.initial_check_summary} runId={run.id} allowed={allowed}/></details>}
    {verified && <h4 className="check-stage-title">修复后检查结果</h4>}
    <CheckResults plan={plan} results={results} summary={report.check_summary} runId={run.id} allowed={allowed}/>
    {!!report.images?.length && <EvidenceImages run={run} images={report.images} allowed={allowed}/>}
  </SectionCard>;
}
