import {useCallback, useEffect, useState} from 'react';
import {Project, Run} from '@tracefix/api-client';
import {AgentDock} from '@tracefix/agent-ui';
import {RulesPage} from '@tracefix/rules-ui';
import {RunsPage} from '@tracefix/runs-ui';
import {OverviewPage} from './OverviewPage';
import {ProjectsPage} from './ProjectsPage';
import {RepositoryPage} from './RepositoryPage';
import {RepositoryRulesPage} from './RepositoryRulesPage';
import {GlobalAlerts, OfflineBar, PageHeader} from './shell/PageHeader';
import {Sidebar} from './shell/Sidebar';
import {Topbar} from './shell/Topbar';
import {findPage, pageTitle, Route} from './shell/pages';
import {focusRunGoal, useAssistantCollapsed, useHashRoute, useProjects, useRunPolling} from './shell/useWorkspace';
import './style.css';

interface PageViewProps {
  route: Route;
  projects: Project[];
  projectsLoaded: boolean;
  projectId: string;
  runs: Run[];
  selectedRun: string;
  setSelectedRun: (id: string) => void;
  setProjectId: (id: string) => void;
  setFlash: (message: string) => void;
  refreshProjects: () => Promise<void>;
  selectProject: (id: string) => boolean;
  openRun: (run: Run) => void;
  navigate: (hash: string, message?: string) => void;
  markDirty: (dirty: boolean) => void;
  report: (error: unknown) => void;
  onNewRun: () => void;
}

// 页面分发：各页面 props 与旧版保持一致，只负责按路由挑选。
function PageView(props: PageViewProps) {
  const {route, projects, projectId, runs, navigate, markDirty, report, refreshProjects, setSelectedRun} = props;
  const project = projects.find(item => item.id === projectId);
  switch (route.page) {
    case 'overview':
      return <OverviewPage projects={projects} project={project} runs={runs} onNavigate={navigate} onOpenRun={props.openRun} onNewRun={props.onNewRun}/>;
    case 'runs':
      return <RunsPage runs={runs} selectedId={props.selectedRun} onSelect={setSelectedRun} report={report}/>;
    case 'projects':
      return <ProjectsPage projects={projects} projectId={projectId} onSelect={props.selectProject} onRemoved={async () => {props.setFlash(''); await refreshProjects(); setSelectedRun('');}} onNavigate={navigate} report={report}/>;
    case 'repository':
      return <RepositoryPage key={route.target || 'new'} projects={projects} editId={route.target} onSaved={async id => {await refreshProjects(); props.setProjectId(id); setSelectedRun('');}} onDirty={markDirty} onNavigate={navigate} report={report}/>;
    case 'repository-rules':
      return <RepositoryRulesPage key={route.target} projectId={route.target} project={projects.find(item => item.id === route.target)} projectsLoaded={props.projectsLoaded} onDirty={markDirty} onNavigate={navigate} report={report}/>;
    case 'rules':
      return <RulesPage onDirty={markDirty} report={report}/>;
  }
}

export default function App() {
  const [error, setError] = useState(''), [flash, setFlash] = useState(''), [selectedRun, setSelectedRun] = useState('');
  const report = useCallback((error: unknown) => setError(error instanceof Error ? error.message : String(error)), []);
  const {route, dirtyRef, markDirty} = useHashRoute();
  const {projects, projectsLoaded, projectId, setProjectId, refreshProjects} = useProjects(report);
  const {runs, agent, setAgent, connected, offline, syncedAt} = useRunPolling(report);
  const [assistantCollapsed, setAssistantCollapsed] = useAssistantCollapsed();
  // 规则配置页以路由中的仓库为准，同步当前项目。
  useEffect(() => {if (route.page === 'repository-rules' && route.target && projects.some(item => item.id === route.target)) setProjectId(route.target);}, [route, projects, setProjectId]);
  function navigate(next: string, message = '') {setFlash(message); window.location.hash = next;}
  function selectProject(id: string) {
    if (id === projectId) return true;
    if (dirtyRef.current && !window.confirm('切换项目会放弃未保存的更改，确认继续？')) return false;
    markDirty(false); setProjectId(id); setSelectedRun('');
    return true;
  }
  function openRun(run: Run) {if (selectProject(run.projectId)) {setSelectedRun(run.id); navigate('runs');}}
  function startNewRun() {setAssistantCollapsed(false); focusRunGoal();}
  const project = projects.find(item => item.id === projectId), scopedRuns = runs.filter(run => run.projectId === projectId);
  const pageProps = {route, projects, projectsLoaded, projectId, runs: scopedRuns, selectedRun, setSelectedRun, setProjectId, setFlash, refreshProjects, selectProject, openRun, navigate, markDirty, report, onNewRun: startNewRun};
  return <div className={'app-shell' + (assistantCollapsed ? ' assistant-collapsed' : '')}>
    <Sidebar page={route.page} connected={connected} offline={offline} syncedAt={syncedAt} agent={agent}/>
    <div className="main-column">
      <Topbar route={route} projects={projects} projectId={projectId} onSelect={selectProject} assistantCollapsed={assistantCollapsed} onToggleAssistant={() => setAssistantCollapsed(!assistantCollapsed)} onNewRun={startNewRun}/>
      {offline && <OfflineBar/>}
      <main className={'page page-' + route.page}>
        <PageHeader title={pageTitle(route)} description={findPage(route.page).description}/>
        <GlobalAlerts error={error} flash={flash} onCloseError={() => setError('')} onCloseFlash={() => setFlash('')}/>
        <PageView {...pageProps}/>
      </main>
    </div>
    <AgentDock project={project} agent={agent} onStarted={status => {setAgent(status); if (status.id) setSelectedRun(status.id);}} onRun={() => {if (agent.projectId && !selectProject(agent.projectId)) return; if (agent.id) setSelectedRun(agent.id); navigate('runs');}} report={report}/>
  </div>;
}
