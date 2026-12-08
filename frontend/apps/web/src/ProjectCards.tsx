import {Project} from '@tracefix/api-client';
import {Icon} from '@tracefix/presentation/icons';

interface HeaderProps {count: number; busy: boolean; onRegister: () => void}

// 列表标题行：数量 + 唯一的“＋ 注册仓库”入口（验收脚本按此名称定位，页面内只能出现一次）。
export function ProjectsHeader({count, busy, onRegister}: HeaderProps) {
  return <div className="projects-header">
    <div>
      <h2>已注册仓库 <span className="count">{count}</span></h2>
      <p className="card-desc">点击卡片切换当前项目；下方显示其运行配置与后续操作。</p>
    </div>
    <button className="primary" disabled={busy} onClick={onRegister}>＋ 注册仓库</button>
  </div>;
}

interface CardProps {project: Project; selected: boolean; busy: boolean; onSelect: (id: string) => boolean}

// 项目卡片：选中态用 accent 边框；就绪状态、运行次数、仓库与目录一眼可见。
function ProjectCard({project, selected, busy, onSelect}: CardProps) {
  return <button type="button" className={'project-card' + (selected ? ' selected' : '')} disabled={busy} onClick={() => onSelect(project.id)} aria-pressed={selected}>
    <span className="project-card-top">
      <span className="project-avatar" aria-hidden="true">{project.id.slice(0, 1).toUpperCase()}</span>
      <span className="project-card-title">
        <strong className="truncate">{project.id}</strong>
        <span className="project-card-repo truncate"><Icon name="repository" size={14}/>{project.repoId}</span>
      </span>
      <span className={'badge dot ' + (project.ready ? 'success' : 'warning')}>{project.ready ? '配置就绪' : '待配置'}</span>
    </span>
    <code className="project-card-root" title={project.root}>{project.root}</code>
    <span className="project-card-foot">
      <span><Icon name="activity" size={14}/>{project.runCount} 次运行</span>
      {project.defaultRef && <span className="mono truncate"><Icon name="git-branch" size={14}/>{project.defaultRef}</span>}
      {selected && <span className="project-card-current">当前项目</span>}
    </span>
  </button>;
}

// 无项目时的引导：说明注册后能做什么，并给出注册入口（名称与页头按钮区分，避免重名）。
function NoProjects({onRegister}: {onRegister: () => void}) {
  return <section className="card">
    <div className="empty-state">
      <Icon name="repository" size={20}/>
      <h3>还没有注册仓库</h3>
      <p>注册 GitHub 仓库并填写准备与验证命令后，即可为它勾选检测规则，并在助手面板中启动测试或修复。</p>
      <button className="secondary" onClick={onRegister}>开始注册第一个仓库</button>
    </div>
  </section>;
}

interface GridProps {projects: Project[]; projectId: string; busy: boolean; onSelect: (id: string) => boolean; onRegister: () => void}

export function ProjectGrid({projects, projectId, busy, onSelect, onRegister}: GridProps) {
  if (!projects.length) return <NoProjects onRegister={onRegister}/>;
  return <div className="project-grid">
    {projects.map(item => <ProjectCard key={item.id} project={item} selected={projectId === item.id} busy={busy} onSelect={onSelect}/>)}
  </div>;
}
