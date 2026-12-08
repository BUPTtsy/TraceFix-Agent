import {Project} from '@tracefix/api-client';
import {Icon} from '@tracefix/presentation/icons';
import {InlineAlert} from './FormField';

interface DetailProps {project: Project; busy: boolean; onNavigate: (hash: string) => void; onRemove: () => void}

const checkoutModeLabels: Record<string, string> = {managed: 'Agent 自动拉取', existing: '已有本地 checkout'};
const repositoryHash = (page: string, id: string) => page + '/' + encodeURIComponent(id);

// 交付策略：两个开关合成一句话，未返回字段时不显示。
function deliveryText(project: Project) {
  if (project.publishBranch === undefined && project.requireApproval === undefined) return '';
  const publish = project.publishBranch ? '验证通过后发布修复分支' : '仅生成本地提交';
  return publish + (project.requireApproval ? ' · 交付前需人工审批' : ' · 无需人工审批');
}

function ProjectFacts({project}: {project: Project}) {
  const delivery = deliveryText(project);
  return <dl className="kv">
    <dt>GitHub 仓库</dt><dd>{project.repoId}</dd>
    {project.checkoutMode && <><dt>代码获取</dt><dd>{checkoutModeLabels[project.checkoutMode] || project.checkoutMode}</dd></>}
    {project.defaultRef && <><dt>默认分支</dt><dd><code>{project.defaultRef}</code></dd></>}
    <dt>目标目录</dt><dd><code>{project.root}</code></dd>
    <dt>测试地址</dt><dd>{project.url || <span className="muted">未配置</span>}</dd>
    <dt>允许修改</dt><dd className="project-globs">{project.allowedFiles.length ? project.allowedFiles.map(glob => <code key={glob}>{glob}</code>) : <span className="muted">未配置</span>}</dd>
    {delivery && <><dt>交付方式</dt><dd>{delivery}</dd></>}
  </dl>;
}

// 命令表：名称 + argv（等宽），对应仓库配置中的准备与验证命令。
function CommandTable({commands}: {commands: Record<string, string[]>}) {
  const entries = Object.entries(commands);
  return <div className="project-commands">
    <h3>准备与验证命令</h3>
    {entries.length ? <table className="command-table">
      <thead><tr><th scope="col">名称</th><th scope="col">argv</th></tr></thead>
      <tbody>{entries.map(([name, argv]) => <tr key={name}><th scope="row" className="mono">{name}</th><td><code>{JSON.stringify(argv)}</code></td></tr>)}</tbody>
    </table> : <p className="muted">尚未配置命令。</p>}
  </div>;
}

// 操作行：主操作随就绪状态切换（未就绪先去补配置），危险操作单独放最右。
function ProjectActions({project, busy, onNavigate, onRemove}: DetailProps) {
  const editClass = project.ready ? 'secondary' : 'primary';
  return <div className="project-actions">
    <div className="button-row">
      {project.ready && <button className="primary" onClick={() => onNavigate('runs')}>查看运行与补丁</button>}
      <button className={editClass} disabled={busy} onClick={() => onNavigate(repositoryHash('repository', project.id))}><Icon name="edit" size={14}/>编辑仓库配置</button>
      <button className="secondary" disabled={busy} onClick={() => onNavigate(repositoryHash('repository-rules', project.id))}><Icon name="rules" size={14}/>配置规则</button>
      <button className="ghost" onClick={() => onNavigate('rules')}>统一规则管理</button>
      {!project.ready && <button className="secondary" onClick={() => onNavigate('runs')}>查看运行与补丁</button>}
    </div>
    {Boolean(project.repositoryConfigVersion) && <button className="text-button danger" disabled={busy} onClick={onRemove}><Icon name="trash" size={14}/>移除仓库注册</button>}
  </div>;
}

// 选中项目的运行配置详情：未就绪时先提示原因并引导编辑。
export function ProjectDetail(props: DetailProps) {
  const {project} = props;
  return <section className="card project-detail" aria-labelledby="project-detail-title">
    <div className="card-header">
      <div><h2 id="project-detail-title">{project.id} 的运行配置</h2><p className="card-desc">仓库与 Profile 持久化保存，运行启动时冻结配置；修改只影响之后的新运行。</p></div>
      <span className={'badge dot ' + (project.ready ? 'success' : 'warning')}>{project.ready ? '配置就绪' : '待配置'}</span>
    </div>
    {!project.ready && <InlineAlert tone="warning">
      <strong>{project.issue || '项目配置尚未就绪'}</strong>
      <span className="alert-hint">点击下方“编辑仓库配置”补齐后，才能在助手面板中启动测试或修复。</span>
    </InlineAlert>}
    {project.ready && project.issue && <InlineAlert tone="info">{project.issue}</InlineAlert>}
    <div className="project-detail-body"><ProjectFacts project={project}/><CommandTable commands={project.commands}/></div>
    <ProjectActions {...props}/>
  </section>;
}
