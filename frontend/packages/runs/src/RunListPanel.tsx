import {useState} from 'react';
import type {Run} from '@tracefix/api-client';
import {Icon} from '@tracefix/presentation/icons';
import {runStatuses} from './labels';
import {RunList} from './RunList';

interface RunListPanelProps {runs: Run[]; selectedId: string; onSelect: (id: string) => void}

// 关键词同时匹配目标、Run ID 与 Agent Run ID，与旧逻辑一致。
function filterRuns(runs: Run[], query: string, status: string) {
  const keyword = query.toLowerCase();
  return runs.filter(run => (!status || run.status === status) && (run.goal + run.id + (run.agentRunId || '')).toLowerCase().includes(keyword));
}

// 左栏：搜索 + 状态筛选 + 运行列表；宽屏 sticky 并独立滚动。
export function RunListPanel({runs, selectedId, onSelect}: RunListPanelProps) {
  const [query, setQuery] = useState(''), [status, setStatus] = useState('');
  const filtered = filterRuns(runs, query, status);
  return <section className="card flush runs-list-panel" aria-label="运行列表">
    <div className="card-header">
      <div><h2>Agent Runs <span className="count">{runs.length}</span></h2><p className="card-desc">按项目持久化，页面刷新后仍可追溯</p></div>
    </div>
    <div className="toolbar runs-toolbar">
      <label className="search-input"><Icon name="search"/><input aria-label="搜索运行记录" placeholder="搜索目标或 Run ID…" value={query} onChange={event => setQuery(event.target.value)}/></label>
      <select aria-label="运行状态" value={status} onChange={event => setStatus(event.target.value)}>
        <option value="">全部状态</option>
        {Object.entries(runStatuses).map(([key, label]) => <option value={key} key={key}>{label}</option>)}
      </select>
    </div>
    <div className="runs-list-scroll">
      {runs.length > 0 && !filtered.length
        ? <div className="empty-state"><Icon name="search" size={20}/><h3>没有匹配的运行记录</h3><p>调整关键词或状态筛选，再看看其他运行。</p></div>
        : <RunList runs={filtered} onSelect={run => onSelect(run.id)} selectedId={selectedId}/>}
    </div>
  </section>;
}
