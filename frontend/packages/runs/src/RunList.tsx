import type {Run} from '@tracefix/api-client';
import {outcomeLabel, phaseLabel, serviceLabel, statusTone} from '@tracefix/presentation';
import {Icon} from '@tracefix/presentation/icons';
import {modeIcon, statusLabel, timeLabel} from './labels';

function RunRow({run, selected, onSelect}: {run: Run; selected: boolean; onSelect: (run: Run) => void}) {
  return <button type="button" className={'run-row' + (selected ? ' selected' : '')} onClick={() => onSelect(run)} aria-current={selected ? 'true' : undefined}>
    <span className={'run-symbol ' + run.mode} aria-hidden="true"><Icon name={modeIcon(run.mode)} size={16}/></span>
    <span className="run-copy">
      <strong className="run-goal">{run.goal}</strong>
      <small className="run-meta-line">{run.projectId} · {serviceLabel(run.mode)} · <span className="run-time">{run.timeSource ? '报告时间 ' : ''}{timeLabel(run.startedAt)}</span></small>
      {run.abnormalTermination && <small className="run-continued">曾非成功结束 · 已继续 {run.continuationCount || 0} 次</small>}
    </span>
    <span className="run-state">
      <span className={'badge dot ' + statusTone(run.status)}>{statusLabel(run.status)}</span>
      <small>{run.outcome ? outcomeLabel(run.outcome) : phaseLabel(run.phase)}</small>
    </span>
  </button>;
}

// 运行列表：运行记录页左栏与总览“最近运行”共用。
export function RunList({runs, onSelect, selectedId}: {runs: Run[]; onSelect: (run: Run) => void; selectedId?: string}) {
  if (!runs.length) return <div className="empty-state">
    <Icon name="runs" size={20}/><h3>还没有运行记录</h3>
    <p>在助手面板选择“测试”或“修复”模式，写下目标并启动，运行记录会出现在这里。</p>
  </div>;
  return <div className="run-list">
    {runs.map(run => <RunRow key={run.id} run={run} selected={selectedId === run.id} onSelect={onSelect}/>)}
  </div>;
}
