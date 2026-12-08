import {RuleInsight} from '@tracefix/api-client';
import {RuleDetails} from './useRuleCatalog';

const percent = (rate: number) => `${Math.round(rate * 100)}%`;

function QualityStats({insight}: {insight: RuleInsight}) {
  const stats: [string, number, string][] = [
    ['复现率', insight.reproduction_rate, '命中后被成功复现的比例'],
    ['误报率', insight.false_positive_rate, '命中后被判定为误报的比例'],
    ['修复率', insight.fix_rate, '命中后最终被修复的比例'],
  ];
  return <div className="rule-quality">{stats.map(([label, rate, note]) => <div key={label} className="stat">
    <span className="stat-label">{label}</span><span className="stat-value">{percent(rate)}</span><span className="stat-note">{note}</span>
  </div>)}</div>;
}

// 注入预览：.rule-prompt 与其中的 code 被验收脚本按“可见”定位，不能折叠进 <details>。
function PromptPreview({details}: {details: RuleDetails}) {
  const structured = JSON.stringify(details.previewItems.map(({scope, phases, ...content}) => content), null, 2);
  return <div className="rule-prompt">
    <h3>注入提示词预览</h3>
    <p className="muted">运行时注入给 Agent 的规则文本。</p>
    <pre>{details.prompt || '正在读取已保存规则的注入预览…'}</pre>
    <h4>结构化内容（JSON）</h4>
    <code>{structured}</code>
  </div>;
}

function VersionList({details}: {details: RuleDetails}) {
  if (!details.versions.length) return null;
  return <div className="rule-history-block">
    <h3>历史版本</h3>
    <ol className="version-list">{details.versions.map(version => <li key={version.version}>
      <span className="badge neutral mono">v{version.version}</span>
      <span className="version-note">{version.change_note || '无变更说明'}</span>
      <small>{version.author} · {new Date(version.created_at).toLocaleString('zh-CN')}</small>
    </li>)}</ol>
  </div>;
}

function FindingList({details}: {details: RuleDetails}) {
  if (!details.findings.length) return null;
  return <div className="rule-history-block">
    <h3>最近命中</h3>
    <ul className="finding-list">{details.findings.slice(0, 5).map(item => <li key={String(item.id)}>
      <span>{String(item.title || '规则命中')}</span>
      <small className="mono">{String(item.status || 'suspected')} · {String(item.run_id || '')}</small>
    </li>)}</ul>
  </div>;
}

// 版本与质量卡：命中质量、注入预览、版本历史与最近命中。
export function RuleHistory({details, insight}: {details: RuleDetails; insight?: RuleInsight}) {
  return <section className="card rule-history">
    <div className="card-header">
      <div><h2>版本与质量</h2><p className="card-desc">历史版本不可变；回滚会创建新版本。</p></div>
      <span className={'badge ' + (insight ? 'info' : 'neutral')}>{insight ? `${insight.total} 次命中` : '暂无命中'}</span>
    </div>
    {insight && <QualityStats insight={insight}/>}
    <PromptPreview details={details}/>
    <VersionList details={details}/>
    <FindingList details={details}/>
  </section>;
}
