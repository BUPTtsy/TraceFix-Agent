import {Project} from '@tracefix/api-client';
import {Icon} from '@tracefix/presentation/icons';
import {findPage, pageTitle, Route} from './pages';

interface ProjectPickerProps {projects: Project[]; projectId: string; onSelect: (id: string) => boolean}
interface TopbarProps extends ProjectPickerProps {
  route: Route;
  assistantCollapsed: boolean;
  onToggleAssistant: () => void;
  onNewRun: () => void;
}

// 面包屑：分组 / 父页面 / 当前页（带目标仓库 ID）。不用 <nav>，避免与侧栏导航冲突。
function Breadcrumb({route}: {route: Route}) {
  const meta = findPage(route.page), parent = meta.parent ? findPage(meta.parent) : undefined;
  const current = pageTitle(route) + (route.target ? ' · ' + route.target : '');
  return <ol className="breadcrumb" aria-label="当前位置">
    <li>{meta.group}</li>
    {parent && <li><a href={'#' + parent.id}>{parent.label}</a></li>}
    <li><span aria-current="page">{current}</span></li>
  </ol>;
}

// 当前项目只在这里选择；状态点提示配置是否就绪。
function ProjectPicker({projects, projectId, onSelect}: ProjectPickerProps) {
  const project = projects.find(item => item.id === projectId);
  const readyText = !project ? '未选择项目' : project.ready ? '项目配置就绪' : '项目待配置';
  return <div className="project-picker">
    <span className={'status-dot ' + (project?.ready ? 'success' : 'warning')} role="img" aria-label={readyText} title={readyText}/>
    <select aria-label="当前项目" value={projectId} onChange={event => onSelect(event.target.value)}>
      <option value="" disabled>选择项目</option>
      {projects.map(item => <option key={item.id} value={item.id}>{item.id}</option>)}
    </select>
  </div>;
}

export function Topbar({route, projects, projectId, onSelect, assistantCollapsed, onToggleAssistant, onNewRun}: TopbarProps) {
  const toggleText = assistantCollapsed ? '展开助手面板' : '收起助手面板';
  return <header className="topbar">
    <Breadcrumb route={route}/>
    <div className="topbar-actions">
      {findPage(route.page).showProjectPicker && <ProjectPicker projects={projects} projectId={projectId} onSelect={onSelect}/>}
      <button type="button" className="primary sm" onClick={onNewRun}><Icon name="plus"/>新建运行</button>
      <button type="button" className="icon-button assistant-toggle" aria-label="助手面板" aria-expanded={!assistantCollapsed}
        aria-controls="assistant-panel" title={toggleText} onClick={onToggleAssistant}>
        <Icon name={assistantCollapsed ? 'panel-open' : 'panel-close'} size={18}/>
      </button>
    </div>
  </header>;
}
