import {useCallback, useEffect, useRef, useState} from 'react';
import {AgentStatus, loadAgentStatus, loadProjects, loadRuns, Project, Run} from '@tracefix/api-client';
import {currentRoute, Route} from './pages';

const PROJECTS_REFRESH_MS = 15000;
const RUNS_POLL_MS = 2500;
const ASSISTANT_COLLAPSED_KEY = 'tracefix.assistantCollapsed';

// 项目列表：首屏读取并每 15 秒刷新；当前项目被删除时回落到第一个。
export function useProjects(report: (error: unknown) => void) {
  const [projects, setProjects] = useState<Project[]>([]), [projectsLoaded, setProjectsLoaded] = useState(false);
  const [projectId, setProjectId] = useState('');
  const refreshProjects = useCallback(async () => {
    const records = await loadProjects(); setProjects(records); setProjectsLoaded(true);
    setProjectId(previous => records.some(project => project.id === previous) ? previous : records[0]?.id || '');
  }, []);
  useEffect(() => {
    refreshProjects().catch(report);
    const timer = window.setInterval(() => refreshProjects().catch(report), PROJECTS_REFRESH_MS);
    return () => window.clearInterval(timer);
  }, [refreshProjects, report]);
  return {projects, projectsLoaded, projectId, setProjectId, refreshProjects};
}

// 运行与 Agent 状态轮询：上一轮结束后再排下一轮，失败时标记断连并上报错误。
export function useRunPolling(report: (error: unknown) => void) {
  const [runs, setRuns] = useState<Run[]>([]), [agent, setAgent] = useState<AgentStatus>({running: false});
  const [connected, setConnected] = useState(false), [syncedAt, setSyncedAt] = useState('');
  // offline 只在轮询真正失败后为 true，避免首屏尚未同步时误报断连。
  const [offline, setOffline] = useState(false);
  useEffect(() => {
    let active = true, timer: number;
    async function poll() {
      try {
        const [records, status] = await Promise.all([loadRuns(), loadAgentStatus()]);
        if (active) {setRuns(records); setAgent(status); setConnected(true); setOffline(false); setSyncedAt(new Date().toLocaleTimeString('zh-CN'));}
      } catch (error) {if (active) {setConnected(false); setOffline(true); report(error);}}
      finally {if (active) timer = window.setTimeout(poll, RUNS_POLL_MS);}
    }
    poll(); return () => {active = false; window.clearTimeout(timer);};
  }, [report]);
  return {runs, agent, setAgent, connected, offline, syncedAt};
}

// hash 路由与离开确认：脏状态用 ref 保存，保存后立即跳转时 hashchange 能读到最新值。
export function useHashRoute() {
  const [route, setRoute] = useState<Route>(currentRoute);
  const dirtyRef = useRef(false), routeHash = useRef(window.location.hash);
  const markDirty = useCallback((value: boolean) => {dirtyRef.current = value;}, []);
  useEffect(() => {
    const change = () => {
      if (dirtyRef.current && !window.confirm('更改尚未保存，确认离开并放弃更改？')) {window.history.replaceState(null, '', routeHash.current || '#overview'); return;}
      routeHash.current = window.location.hash; markDirty(false); setRoute(currentRoute());
    };
    window.addEventListener('hashchange', change); return () => window.removeEventListener('hashchange', change);
  }, [markDirty]);
  return {route, dirtyRef, markDirty};
}

function readCollapsed() {
  // 存储不可用（隐私模式、禁用站点数据）时按展开处理，不影响使用。
  try {return window.localStorage.getItem(ASSISTANT_COLLAPSED_KEY) === '1';} catch {return false;}
}

// 桌面端助手折叠状态：只是界面偏好，写入失败时仅本次会话生效。
export function useAssistantCollapsed() {
  const [collapsed, setCollapsed] = useState(readCollapsed);
  const update = useCallback((value: boolean) => {
    setCollapsed(value);
    // 写入失败（配额或禁用存储）不影响当前会话的折叠状态，无需提示。
    try {window.localStorage.setItem(ASSISTANT_COLLAPSED_KEY, value ? '1' : '0');} catch {return;}
  }, []);
  return [collapsed, update] as const;
}

// “新建运行”：展开助手后在下一帧聚焦目标输入框（输入框在折叠时不可聚焦）。
export function focusRunGoal() {
  window.requestAnimationFrame(() => {
    const input = document.getElementById('run-goal');
    input?.scrollIntoView({block: 'center'});
    input?.focus({preventScroll: true});
  });
}
