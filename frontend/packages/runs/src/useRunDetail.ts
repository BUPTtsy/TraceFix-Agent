import {useEffect, useRef, useState} from 'react';
import {Guidance, loadGuidance, loadRun, loadRunResult, loadRunTrace, Run, RunResult, TraceEvent} from '@tracefix/api-client';

export type Reporter = (error: unknown) => void;
// 详情轮询间隔：与旧页面保持一致。
const DETAIL_POLL_INTERVAL_MS = 2500;

// 选中运行的详情、轨迹、结果与引导账本轮询；请求顺序与参数与旧页面完全一致。
export function useRunDetail(selectedId: string, report: Reporter) {
  const [detail, setDetail] = useState<Run | null>(null), [loading, setLoading] = useState(false);
  const [result, setResult] = useState<RunResult | null>(null), [trace, setTrace] = useState<TraceEvent[]>([]);
  const [guidance, setGuidance] = useState<Guidance[]>([]);
  const selectedRef = useRef(selectedId);
  selectedRef.current = selectedId;
  useEffect(() => {
    if (!selectedId) {setDetail(null); setTrace([]); setResult(null); return;}
    let active = true, timer: number, lastSequence = 0;
    setDetail(null); setResult(null); setLoading(true); setTrace([]); setGuidance([]);
    async function poll() {
      // 轨迹按 seq 增量追加，Worker/工具生命周期由同一事件流驱动；引导账本则刷新完整状态。
      try {
        const [record, events] = await Promise.all([loadRun(selectedId), loadRunTrace(selectedId, lastSequence)]);
        if (!active) return;
        setDetail(record); setTrace(previous => [...previous, ...events]);
        loadRunResult(record.id).then(value => {if (active) setResult(value);}).catch(error => {if (active) report(error);});
        // 引导通过实际 Agent Run 关联查询；只有收到新账本状态才显示“已注入/已采纳”等执行结果。
        if (record.agentRunId) loadGuidance(record.id).then(items => {if (active) setGuidance(items);}).catch(error => {if (active) report(error);});
        if (events.length) lastSequence = events[events.length - 1].seq;
      }
      catch (error) {if (active) report(error);}
      finally {if (active) {setLoading(false); timer = window.setTimeout(poll, DETAIL_POLL_INTERVAL_MS);}}
    }
    poll(); return () => {active = false; window.clearTimeout(timer);};
  }, [selectedId, report]);
  // 审批决定后立即刷新详情与结果，不必等待下一次轮询；期间切换了 Run 则丢弃旧结果。
  async function refreshDetail(id: string) {
    try {
      const record = await loadRun(id);
      if (selectedRef.current !== id) return;
      setDetail(record);
      const value = await loadRunResult(record.id);
      if (selectedRef.current === id) setResult(value);
    } catch (error) {report(error);}
  }
  return {detail, setDetail, loading, result, trace, guidance, setGuidance, refreshDetail};
}
