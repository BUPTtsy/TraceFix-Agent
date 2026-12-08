import {Icon} from '@tracefix/presentation/icons';
import {categoryLabels, labelOf, ruleStatusTone, severityLabels, severityTone, statusLabels} from '@tracefix/rules-ui/ruleLabels';
import {RuleOption} from './useRepositoryRules';

// 每条规则的可勾选说明：只有已发布的规则可以新勾选；已勾选的非发布规则允许取消。
function optionReason(rule: RuleOption, checked: boolean) {
  if (rule.status === 'enabled') return checked ? '已勾选，保存后对新运行生效' : '已发布，可勾选';
  if (rule.status === 'archived') return checked ? '已归档，不再生效；取消勾选后不能再次勾选' : '已归档，不再生效，不可勾选';
  return checked ? '未发布，不会生效；取消勾选后需先发布才能再勾选' : '未发布，需先在统一规则管理中发布后才能勾选';
}

interface OptionProps {rule: RuleOption; checked: boolean; busy: boolean; onToggle: (id: string, checked: boolean) => void}

function RuleOptionRow({rule, checked, busy, onToggle}: OptionProps) {
  const locked = rule.status !== 'enabled' && !checked;
  const reasonId = 'rule-option-' + rule.id + '-reason';
  return <li><label className={'rule-option' + (checked ? ' checked' : '') + (locked ? ' locked' : '')}>
    <input type="checkbox" checked={checked} disabled={busy || locked} aria-describedby={reasonId} onChange={event => onToggle(rule.id, event.target.checked)}/>
    <span className="rule-option-main">
      <strong>{rule.name}</strong>
      <small className="mono">{rule.id}</small>
    </span>
    <span className="rule-option-meta">
      <span className="badge neutral">{labelOf(categoryLabels, rule.category)}</span>
      <span className={'badge dot ' + severityTone(rule.severity)}>{labelOf(severityLabels, rule.severity)}</span>
      <span className={'badge ' + ruleStatusTone(rule.status)}>{labelOf(statusLabels, rule.status)}</span>
    </span>
    <small className={'rule-option-reason' + (checked && rule.status !== 'enabled' ? ' warn' : '')} id={reasonId}>{optionReason(rule, checked)}</small>
  </label></li>;
}

interface ListProps {rules: RuleOption[]; selected: string[]; busy: boolean; onToggle: (id: string, checked: boolean) => void}

export function RuleOptionList({rules, selected, busy, onToggle}: ListProps) {
  if (!rules.length) return <p className="muted rule-option-empty">没有匹配的规则。</p>;
  return <ul className="rule-option-list">
    {rules.map(rule => <RuleOptionRow key={rule.id} rule={rule} checked={selected.includes(rule.id)} busy={busy} onToggle={onToggle}/>)}
  </ul>;
}

interface MetricsProps {selected: number; effective: number; published: number; total: number}

// 顶部指标：已勾选 / 其中生效 / 目录中已发布。
export function RuleMetrics({selected, effective, published, total}: MetricsProps) {
  return <div className="stat-grid rule-stats">
    <div className="stat"><span className="stat-label"><Icon name="check-circle" size={14}/>已勾选</span><span className="stat-value">{selected}</span><span className="stat-note">本仓库当前勾选的规则数</span></div>
    <div className="stat success"><span className="stat-label"><Icon name="activity" size={14}/>其中生效</span><span className="stat-value">{effective}</span><span className="stat-note">已勾选且已发布，会注入新运行</span></div>
    <div className="stat info"><span className="stat-label"><Icon name="rules" size={14}/>目录中已发布</span><span className="stat-value">{published}<small> / {total}</small></span><span className="stat-note">统一规则目录中可勾选的规则</span></div>
  </div>;
}

export function EmptyCatalog() {
  return <div className="empty-state">
    <Icon name="rules" size={20}/>
    <h3>统一规则目录为空</h3>
    <p>先在“统一规则管理”中创建并发布规则，再回到这里勾选。</p>
  </div>;
}
