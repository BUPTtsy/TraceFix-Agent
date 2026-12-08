import {useMemo, useState} from 'react';
import {Project} from '@tracefix/api-client';
import {Icon} from '@tracefix/presentation/icons';
import {InlineAlert} from './FormField';
import {EmptyCatalog, RuleMetrics, RuleOptionList} from './RepositoryRuleParts';
import {RepositoryRulesState, RuleOption, useRepositoryRules} from './useRepositoryRules';

interface Props {projectId: string; project?: Project; projectsLoaded: boolean; onDirty: (dirty: boolean) => void; onNavigate: (hash: string) => void; report: (error: unknown) => void}

// 路由里的仓库不存在（或列表尚未读取）时的占位。
function MissingProject({projectId, projectsLoaded, onNavigate}: Pick<Props, 'projectId' | 'projectsLoaded' | 'onNavigate'>) {
  return <section className="card"><div className="empty-state">
    <Icon name="repository" size={20}/>
    <h3>{projectsLoaded ? `未找到仓库 ${projectId || ''}` : '正在读取仓库列表…'}</h3>
    <p>{projectsLoaded ? '仓库可能尚未注册或已被移除，请回到项目空间选择仓库。' : '读取完成后会自动显示规则配置。'}</p>
    {projectsLoaded && <button className="secondary" onClick={() => onNavigate('projects')}>返回项目空间</button>}
  </div></section>;
}

function filterRules(options: RuleOption[], query: string) {
  const text = query.trim().toLowerCase();
  return text ? options.filter(rule => rule.name.toLowerCase().includes(text) || rule.id.toLowerCase().includes(text)) : options;
}

// 规则区：读取中 / 读取失败 / 目录为空 / 筛选 + 列表。
function RulePicker({state}: {state: RepositoryRulesState}) {
  const [query, setQuery] = useState('');
  const visible = useMemo(() => filterRules(state.options, query), [state.options, query]);
  if (state.version === null) return <InlineAlert tone={state.failure ? 'danger' : 'info'} role={state.failure ? 'alert' : 'status'}>{state.failure ? '规则配置读取失败，请重新读取。' : '正在读取规则配置…'}</InlineAlert>;
  if (!state.options.length) return <EmptyCatalog/>;
  return <>
    <div className="toolbar">
      <div className="search-input"><Icon name="search"/><input aria-label="筛选规则" value={query} onChange={event => setQuery(event.target.value)} placeholder="按名称或规则 ID 筛选…"/></div>
      <span className="muted">显示 {visible.length} / {state.options.length} 条 · 只有“已发布”的规则可以勾选</span>
    </div>
    <RuleOptionList rules={visible} selected={state.selected} busy={state.busy} onToggle={state.toggle}/>
  </>;
}

// 底部 sticky 保存条：提示是否有未保存的更改。
function SaveBar({state, onNavigate}: {state: RepositoryRulesState; onNavigate: (hash: string) => void}) {
  return <div className="form-footer">
    <span className={'rules-save-state' + (state.dirty ? ' dirty' : '')}>{state.dirty ? <><span className="status-dot warning"/>有未保存的更改</> : state.version === null ? '' : '勾选已保存，与服务端一致'}</span>
    <div className="button-row">
      <button className="secondary" onClick={() => onNavigate('projects')}>返回项目空间</button>
      <button className="primary" disabled={state.busy || state.version === null || !state.dirty} onClick={state.save}>{state.busy ? '保存中…' : '保存规则配置'}</button>
    </div>
  </div>;
}

// 单个仓库的规则配置页：从统一规则目录中勾选本仓库新运行要注入的规则。
export function RepositoryRulesPage({projectId, project, projectsLoaded, onDirty, onNavigate, report}: Props) {
  const state = useRepositoryRules(project, onDirty, report);
  const published = state.options.filter(rule => rule.status === 'enabled').length;
  const effective = state.selected.filter(id => state.options.some(rule => rule.id === id && rule.status === 'enabled')).length;
  if (!project) return <MissingProject projectId={projectId} projectsLoaded={projectsLoaded} onNavigate={onNavigate}/>;
  return <>
    {state.notice && <InlineAlert tone="success" role="status">{state.notice}</InlineAlert>}
    <RuleMetrics selected={state.selected.length} effective={effective} published={published} total={state.options.length}/>
    <section className="card repository-rules">
      <div className="card-header">
        <div><h2>为 {project.id} 勾选检测规则 <span className="count">{state.selected.length}</span></h2><p className="card-desc">勾选并保存后，仅已发布的规则参与本仓库的新运行；历史运行保留原有规则版本。</p></div>
        <div className="card-actions">
          <button className="secondary sm" disabled={state.busy} onClick={state.reload}><Icon name="refresh" size={14}/>重新读取规则</button>
          <button className="ghost sm" onClick={() => onNavigate('rules')}>统一规则管理</button>
        </div>
      </div>
      <RulePicker state={state}/>
      {/* 读取失败时 RulePicker 已显示同一条错误，这里只显示保存类错误 */}
      {state.failure && state.version !== null && <InlineAlert tone="danger" role="alert">{state.failure}</InlineAlert>}
      <SaveBar state={state} onNavigate={onNavigate}/>
    </section>
  </>;
}
