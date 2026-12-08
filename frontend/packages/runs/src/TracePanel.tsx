import type {Run, TraceEvent} from '@tracefix/api-client';
import {eventLabel, phaseLabel} from '@tracefix/presentation';
import {EmptyHint, SectionCard} from './common';
import {isFinishedRun} from './labels';

// 事件语气只用于左侧色条：错误/失败类标红，继续执行类标黄，其余中性。
function eventTone(type: string) {
  if (/error|failed|damaged|loop\.detected/.test(type)) return 'danger';
  if (type.startsWith('run.continu') || /retrying|suspected|degraded/.test(type)) return 'warning';
  if (/finished|completed|applied|decided/.test(type)) return 'success';
  return 'neutral';
}

// 继续执行相关事件默认展开，便于确认用户请求已被记录。
function TraceEventItem({event}: {event: TraceEvent}) {
  return <details className={'trace-event ' + eventTone(event.type)} open={event.type.startsWith('run.continu')}>
    <summary><span className="trace-seq mono">#{event.seq}</span> · {phaseLabel(event.phase)} · {eventLabel(event.type)}</summary>
    <pre className="log-view">{JSON.stringify(event.payload, null, 2)}</pre>
  </details>;
}

export function TracePanel({trace}: {trace: TraceEvent[]}) {
  return <SectionCard id="run-trace" icon="activity" title={<>任务轨迹{trace.length > 0 && <span className="count">{trace.length}</span>}</>} description="按顺序记录的阶段切换、模型与工具调用；点击事件查看原始数据。">
    <div className="task-trace">{trace.map(event => <TraceEventItem key={event.seq} event={event}/>)}</div>
    {!trace.length && <EmptyHint icon="clock" title="尚无已记录的轨迹事件" hint="运行开始后事件会按顺序追加到这里，页面会自动刷新。"/>}
  </SectionCard>;
}

export function LogPanel({run}: {run: Run}) {
  const output = run.logs?.join('');
  const placeholder = isFinishedRun(run) ? '此运行没有记录进程输出。' : '等待 Agent 输出…';
  return <SectionCard id="run-logs" icon="terminal" title="进程日志" description="最近 120 个输出片段">
    <pre className={'log-view process-log' + (output ? '' : ' empty')}>{output || placeholder}</pre>
  </SectionCard>;
}
