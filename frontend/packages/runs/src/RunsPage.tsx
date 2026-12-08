import {useEffect, useRef} from 'react';
import type {Run} from '@tracefix/api-client';
import {RunDetailColumn} from './RunDetail';
import {RunListPanel} from './RunListPanel';
import {scrollToSection} from './SectionNav';
import {Reporter, useRunDetail} from './useRunDetail';

// 包入口：以下导出名与 props 签名被总览页、侧栏与助手面板依赖，保持不变。
export {RunList} from './RunList';
export {CheckReportPanel} from './CheckReport';
export {RetrievalWarning} from './RunHeader';
export {statusLabel, timeLabel} from './labels';

interface Props {runs: Run[]; selectedId: string; onSelect: (id: string) => void; report: Reporter}

const DETAIL_ANCHOR_ID = 'run-detail';

// 堆叠布局：详情在列表下方。
function isStackedBelowList(detail: HTMLElement | null) {
  const list = detail?.previousElementSibling;
  return Boolean(detail && list && detail.getBoundingClientRect().top >= list.getBoundingClientRect().bottom);
}

// 堆叠布局下从列表选中后滚动到详情，避免“点了没反应”的错觉；须等详情渲染撑开页面后再滚动，否则滚动距离受页面高度限制。
function useRevealDetail(loadedId: string | undefined) {
  const detailRef = useRef<HTMLDivElement>(null), pendingRef = useRef(false);
  useEffect(() => {
    if (!loadedId || !pendingRef.current) return;
    pendingRef.current = false;
    scrollToSection(DETAIL_ANCHOR_ID);
  }, [loadedId]);
  const requestReveal = () => {pendingRef.current = isStackedBelowList(detailRef.current);};
  return {detailRef, requestReveal};
}

// 运行记录页：左列表（宽屏 sticky、独立滚动）+ 右详情；页面容器变窄时上下堆叠。
export function RunsPage({runs, selectedId, onSelect, report}: Props) {
  const detailState = useRunDetail(selectedId, report);
  const {detailRef, requestReveal} = useRevealDetail(detailState.detail?.id);
  function selectFromList(id: string) {
    requestReveal();
    onSelect(id);
  }
  return <div className="runs-layout">
    <RunListPanel runs={runs} selectedId={selectedId} onSelect={selectFromList}/>
    <div className="runs-detail continuation-detail" id={DETAIL_ANCHOR_ID} ref={detailRef}>
      <RunDetailColumn selectedId={selectedId} hasRuns={runs.length > 0} state={detailState} onSelect={onSelect} report={report}/>
    </div>
  </div>;
}
