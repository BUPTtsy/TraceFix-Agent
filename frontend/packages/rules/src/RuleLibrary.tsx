import {DetectionRule, RuleInsight} from '@tracefix/api-client';
import {Icon} from '@tracefix/presentation/icons';
import {categoryLabels, labelOf, ruleStatusTone, severityLabels, severityTone, statusLabels} from './ruleLabels';
import {RuleCatalog} from './useRuleCatalog';

interface RowProps {rule: DetectionRule; metric?: RuleInsight; selected: boolean; busy: boolean; onOpen: (rule: DetectionRule) => void}

const percent = (rate: number) => `${Math.round(rate * 100)}%`;

// 规则行：整行可点击打开编辑器；窄容器下自动折成两行（见 rules.css 的容器查询）。
function RuleRow({rule, metric, selected, busy, onOpen}: RowProps) {
  return <button type="button" className={'rule-row' + (selected ? ' selected' : '')} disabled={busy} onClick={() => onOpen(rule)} aria-pressed={selected}>
    <span className="rule-cell-main">
      <strong>{rule.name}{rule.pinned && <span className="badge info rule-pin">置顶</span>}</strong>
      <small className="mono">{rule.id}</small>
    </span>
    <span className="rule-cell-type"><b className="mono">{rule.detection.type}</b><small>{labelOf(categoryLabels, rule.category)}</small></span>
    <span className="rule-cell-severity"><span className={'badge dot ' + severityTone(rule.severity)}>{labelOf(severityLabels, rule.severity)}</span><small>优先级 {rule.priority}</small></span>
    <span className="rule-cell-version"><b>v{rule.version}</b><small>{metric?.total || 0} 次命中 · 误报 {metric ? percent(metric.false_positive_rate) : '—'}</small></span>
    <span className="rule-cell-status"><span className={'badge ' + ruleStatusTone(rule.status)}>{statusLabels[rule.status]}</span></span>
  </button>;
}

function RuleFilters({catalog}: {catalog: RuleCatalog}) {
  return <div className="toolbar">
    <div className="search-input"><Icon name="search"/><input aria-label="搜索检测规则" value={catalog.query} onChange={event => catalog.setQuery(event.target.value)} placeholder="搜索名称、标签或规则 ID…"/></div>
    <select aria-label="规则状态" value={catalog.status} onChange={event => catalog.setStatus(event.target.value)}><option value="">全部状态</option>{Object.entries(statusLabels).map(([key, label]) => <option key={key} value={key}>{label}</option>)}</select>
  </div>;
}

function EmptyRules() {
  return <div className="empty-state">
    <Icon name="rules" size={20}/>
    <h3>还没有匹配的检测规则</h3>
    <p>调整搜索或状态筛选；也可以新建规则并发布，再到项目空间为相应仓库勾选，保存后对新运行生效。</p>
  </div>;
}

interface LibraryProps {catalog: RuleCatalog; selectedId?: string; busy: boolean; notice: string; onOpen: (rule: DetectionRule) => void; onNew: () => void; report: (error: unknown) => void}

// 规则目录卡：标题操作 + 筛选 + 规则表。
export function RuleLibrary({catalog, selectedId, busy, notice, onOpen, onNew, report}: LibraryProps) {
  const {rules, insightMap} = catalog;
  return <section className="card flush rules-library">
    <div className="card-header">
      <div><h2>规则目录 <span className="count">{rules.length}</span></h2><p className="card-desc">点击一行查看或编辑；发布后可在各仓库的“配置规则”页勾选生效。</p></div>
      <div className="card-actions">
        <button className="secondary sm" disabled={busy} onClick={() => catalog.refresh().catch(report)}><Icon name="refresh" size={14}/>刷新</button>
        <button className="primary sm" disabled={busy} onClick={onNew}>＋ 新建规则</button>
      </div>
    </div>
    <div className="card-body">
      {notice && <div className="alert success" role="status"><Icon name="check-circle"/><span className="alert-text">{notice}</span></div>}
      <RuleFilters catalog={catalog}/>
      {rules.length ? <div className="rule-table" role="list" aria-label="检测规则">
        <div className="rule-head" aria-hidden="true"><span>规则</span><span>类型 / 类别</span><span>严重级别</span><span>版本与命中</span><span>状态</span></div>
        {rules.map(rule => <div role="listitem" key={rule.id}><RuleRow rule={rule} metric={insightMap.get(rule.id)} selected={selectedId === rule.id} busy={busy} onOpen={onOpen}/></div>)}
      </div> : <EmptyRules/>}
    </div>
  </section>;
}
