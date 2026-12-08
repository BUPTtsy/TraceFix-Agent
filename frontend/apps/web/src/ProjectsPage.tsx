import {useState} from 'react';
import {deleteRepository, Project} from '@tracefix/api-client';
import {InlineAlert} from './FormField';
import {ProjectGrid, ProjectsHeader} from './ProjectCards';
import {ProjectDetail} from './ProjectDetail';

interface Props {projects: Project[]; projectId: string; onSelect: (id: string) => boolean; onRemoved: () => Promise<void>; onNavigate: (hash: string) => void; report: (error: unknown) => void}

const removeConfirmText = (id: string) => `确认移除仓库 ${id} 的注册配置？本地代码目录会保留；有关联记录的仓库请改为停用。`;

// 移除仓库注册：确认、请求与结果提示；返回值供页面更新提示状态。
function useRepositoryRemoval(project: Project | undefined, onRemoved: () => Promise<void>, report: (error: unknown) => void) {
  const [busy, setBusy] = useState(false), [notice, setNotice] = useState(''), [failure, setFailure] = useState('');
  async function remove() {
    if (!project || busy || !window.confirm(removeConfirmText(project.id))) return;
    setBusy(true); setFailure(''); setNotice('');
    try {
      await deleteRepository(project.id);
      setNotice('仓库注册已移除，本地代码目录已保留。');
      try {await onRemoved();} catch (error) {setNotice('仓库注册已移除，但列表刷新失败，请刷新页面。'); report(error);}
    } catch (error) {setFailure(error instanceof Error ? error.message : String(error)); report(error);}
    finally {setBusy(false);}
  }
  return {busy, notice, failure, remove};
}

// 项目空间：列出已注册仓库，并作为仓库注册、规则配置、运行记录等页面的入口。
export function ProjectsPage({projects, projectId, onSelect, onRemoved, onNavigate, report}: Props) {
  const project = projects.find(item => item.id === projectId);
  const removal = useRepositoryRemoval(project, onRemoved, report);
  return <>
    <ProjectsHeader count={projects.length} busy={removal.busy} onRegister={() => onNavigate('repository')}/>
    {removal.notice && <InlineAlert tone="success" role="status">{removal.notice}</InlineAlert>}
    {removal.failure && <InlineAlert tone="danger" role="alert">{removal.failure}</InlineAlert>}
    <ProjectGrid projects={projects} projectId={projectId} busy={removal.busy} onSelect={onSelect} onRegister={() => onNavigate('repository')}/>
    {project && <ProjectDetail project={project} busy={removal.busy} onNavigate={onNavigate} onRemove={removal.remove}/>}
  </>;
}
