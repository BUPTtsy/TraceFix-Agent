import type {Publication, Run, RunResult} from '@tracefix/api-client';
import {isActiveRunStatus, outcomeTone, publicationLabel, publicationTone} from '@tracefix/presentation';
import {DiffView, EmptyHint, ErrorAlert, SectionCard} from './common';

interface RepairResultProps {run: Run; result: RunResult | null; publication: Publication | null}

// 发布状态必须作为独立文本节点渲染（验收脚本按精确文本定位，如“已生成本地提交”）。
function PublicationStatus({run, publication}: {run: Run; publication: Publication | null}) {
  if (publication) return <span className={'badge ' + publicationTone(publication.status)}>{publicationLabel(publication.status)}</span>;
  return <span className="muted">{run.status === 'waiting_approval' ? '等待交付审批' : '暂无发布记录'}</span>;
}

// 没有摘要时按运行所处状态给出下一步建议。
function missingSummaryHint(run: Run) {
  if (isActiveRunStatus(run.status)) return '运行仍在进行，修复通过验证后会在这里显示摘要、分支与补丁。';
  if (run.mode === 'test') return '测试模式只报告问题、不修改代码；发现的问题见下方“问题清单”。';
  return '本次运行没有生成修复摘要；可查看下方问题清单、执行过程与进程日志了解原因。';
}

export function RepairResult({run, result, publication}: RepairResultProps) {
  const patch = result?.patch;
  const outcome = result?.outcome || run.outcome;
  const summaryTone = outcome ? outcomeTone(outcome) : 'neutral';
  const verification = patch?.verification === 'verified' ? '已验证' : patch?.verification;
  return <SectionCard id="run-result" icon="check-circle" title={run.mode === 'test' ? '运行结果' : '修复结果'} description="修复摘要、候选分支与提交，以及交付发布状态。">
    {result?.summary ? <p className={'repair-summary ' + summaryTone}>{result.summary}</p> : <EmptyHint icon="info" title="尚未生成修复摘要。" hint={missingSummaryHint(run)}/>}
    <dl className="kv result-kv">
      <dt>修复分支</dt><dd><code>{result?.branch || patch?.branch || run.branch || '尚未生成'}</code></dd>
      <dt>修复 commit</dt><dd><code>{result?.commit || patch?.commit || '尚未生成'}</code></dd>
      <dt>发布状态</dt><dd><PublicationStatus run={run} publication={publication}/></dd>
    </dl>
    {publication?.error && <ErrorAlert error={publication.error} title="发布失败"/>}
    {patch?.diff && <details className="patch-details">
      <summary>查看补丁 diff · {verification}</summary>
      <DiffView diff={patch.diff}/>
    </details>}
  </SectionCard>;
}
