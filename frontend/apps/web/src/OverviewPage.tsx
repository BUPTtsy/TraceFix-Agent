import {useState} from 'react';
import {Project, Run} from '@tracefix/api-client';
import {isActiveRunStatus} from '@tracefix/presentation';
import {Icon, IconName} from '@tracefix/presentation/icons';
import {RunList} from '@tracefix/runs-ui';

interface OverviewProps {
  projects: Project[];
  project?: Project;
  runs: Run[];
  onNavigate: (hash: string) => void;
  onOpenRun: (run: Run) => void;
  onNewRun: () => void;
}
type StepState = 'done' | 'todo' | 'optional';
interface OnboardingStep {key: string; title: string; description: string; state: StepState; issue?: string; actionLabel: string; onAction?: () => void}

const RECENT_RUN_LIMIT = 5;
const terminalStatuses = ['completed', 'failed', 'abnormal', 'cancelled', 'stopped', 'blocked', 'superseded'];
const repositoryHash = (page: string, id: string) => page + '/' + encodeURIComponent(id);

// 上手流程由真实数据计算完成状态；依赖当前项目的步骤在未选项目时不可操作。
function buildSteps({projects, project, runs, onNavigate, onNewRun}: OverviewProps): OnboardingStep[] {
  const projectAction = (page: string) => project ? () => onNavigate(repositoryHash(page, project.id)) : undefined;
  return [
    {key: 'register', title: '注册仓库', description: '填写 GitHub 地址、准备与验证命令，Agent 会自行拉取代码。',
      state: projects.length > 0 ? 'done' : 'todo', actionLabel: '注册仓库', onAction: () => onNavigate('repository')},
    {key: 'configure', title: '完成项目配置', description: '确认测试地址、允许修改的文件与验证命令均已就绪。',
      state: project?.ready ? 'done' : 'todo', issue: project && !project.ready ? project.issue || '项目配置尚未就绪' : undefined,
      actionLabel: '编辑配置', onAction: projectAction('repository')},
    {key: 'rules', title: '勾选检测规则', description: '为当前仓库选择要注入运行的检测规则，未勾选也可以运行。',
      state: 'optional', actionLabel: '配置规则', onAction: projectAction('repository-rules')},
    {key: 'start', title: '启动测试或修复', description: '在助手面板中选择模式、写下目标并启动。',
      state: runs.length > 0 ? 'done' : 'todo', actionLabel: '新建运行', onAction: onNewRun},
    {key: 'review', title: '查看结果与审批', description: '在运行记录中查看结论、日志与补丁，需要时完成交付审批。',
      state: runs.some(run => terminalStatuses.includes(run.status.toLowerCase())) ? 'done' : 'todo',
      actionLabel: '运行记录', onAction: () => onNavigate('runs')},
  ];
}

function StepItem({step, index, current}: {step: OnboardingStep; index: number; current: boolean}) {
  const classes = ['step', step.state === 'done' ? 'done' : '', current ? 'current' : ''].filter(Boolean).join(' ');
  return <li className={classes} aria-current={current ? 'step' : undefined}>
    <span className="step-marker" aria-hidden="true">{step.state === 'done' ? <Icon name="check" size={14}/> : index + 1}</span>
    <div className="step-body">
      <p className="step-title">{step.title}
        {step.state === 'done' && <span className="badge success">已完成</span>}
        {step.state === 'optional' && <span className="badge neutral">可选</span>}
      </p>
      <p className="step-desc">{step.description}</p>
      {step.issue && <p className="step-issue">{step.issue}</p>}
    </div>
    <div className="step-action">
      <button type="button" className={current ? 'primary sm' : 'secondary sm'} disabled={!step.onAction} onClick={step.onAction}>{step.actionLabel}</button>
    </div>
  </li>;
}

function OnboardingCard(props: OverviewProps) {
  const steps = buildSteps(props);
  const pending = steps.filter(step => step.state === 'todo');
  const [expanded, setExpanded] = useState(false);
  const completed = pending.length === 0;
  const currentKey = pending[0]?.key;
  if (completed && !expanded) return <section className="card onboarding-done">
    <Icon name="check-circle" size={18}/><span>上手流程已完成</span>
    <button type="button" className="text-button" aria-expanded="false" onClick={() => setExpanded(true)}>展开<Icon name="chevron-down" size={14}/></button>
  </section>;
  return <section className="card onboarding">
    <div className="card-header">
      <div><h2>上手流程</h2><p className="card-desc">按顺序完成以下步骤；已完成 {steps.length - pending.length - 1} / {steps.length - 1} 项必需步骤。</p></div>
      {completed && <button type="button" className="text-button" aria-expanded="true" onClick={() => setExpanded(false)}>收起<Icon name="chevron-up" size={14}/></button>}
    </div>
    <ol className="stepper">{steps.map((step, index) => <StepItem key={step.key} step={step} index={index} current={step.key === currentKey}/>)}</ol>
  </section>;
}

interface StatSpec {label: string; value: number; note: string; icon: IconName; tone: string}

function StatGrid({runs}: {runs: Run[]}) {
  const stats: StatSpec[] = [
    {label: '运行总数', value: runs.length, note: '当前项目的全部运行', icon: 'runs', tone: 'neutral'},
    {label: '运行中', value: runs.filter(run => isActiveRunStatus(run.status)).length, note: '含暂停、等待输入或审批', icon: 'activity', tone: 'info'},
    {label: '已验证修复', value: runs.filter(run => run.outcome === 'FIX_VERIFIED').length, note: '结论为 FIX_VERIFIED', icon: 'check-circle', tone: 'success'},
    {label: '失败 / 异常', value: runs.filter(run => ['failed', 'abnormal'].includes(run.status.toLowerCase())).length, note: '需要查看日志排查', icon: 'alert', tone: 'danger'},
  ];
  return <section className="stat-grid" aria-label="运行指标">
    {stats.map(stat => <div className={'stat ' + stat.tone} key={stat.label}>
      <span className="stat-label"><Icon name={stat.icon} size={14}/>{stat.label}</span>
      <strong className="stat-value">{stat.value}</strong>
      <span className="stat-note">{stat.note}</span>
    </div>)}
  </section>;
}

function ProjectCard({project, onNavigate}: {project?: Project; onNavigate: (hash: string) => void}) {
  if (!project) return <section className="card">
    <div className="empty-state"><Icon name="projects" size={20}/><h3>还没有目标项目</h3><p>注册一个 GitHub 仓库后，就可以在这里看到它的配置状态。</p>
      <button type="button" className="primary sm" onClick={() => onNavigate('repository')}><Icon name="plus"/>注册仓库</button></div>
  </section>;
  return <section className="card project-summary">
    <div className="card-header">
      <div><h2>当前项目</h2><p className="card-desc">运行启动时会冻结这份配置。</p></div>
      <span className={'badge dot ' + (project.ready ? 'success' : 'warning')}>{project.ready ? '配置就绪' : '待配置'}</span>
    </div>
    <dl className="kv">
      <dt>项目 ID</dt><dd className="mono">{project.id}</dd>
      <dt>GitHub 仓库</dt><dd>{project.repoId}</dd>
      <dt>目录</dt><dd className="mono">{project.root}</dd>
      <dt>测试地址</dt><dd>{project.url || '未配置'}</dd>
      <dt>运行次数</dt><dd>{project.runCount}</dd>
    </dl>
    {!project.ready && project.issue && <div className="alert warning project-issue"><Icon name="alert"/><span className="alert-text">{project.issue}</span></div>}
    <div className="button-row project-summary-actions">
      <button type="button" className="secondary sm" onClick={() => onNavigate('projects')}>项目详情</button>
      <button type="button" className="ghost sm" onClick={() => onNavigate('runs')}>运行记录<Icon name="arrow-right" size={14}/></button>
    </div>
  </section>;
}

function RecentRuns({runs, onNavigate, onOpenRun}: Pick<OverviewProps, 'runs' | 'onNavigate' | 'onOpenRun'>) {
  return <section className="card flush recent-runs">
    <div className="card-header">
      <div><h2>最近运行</h2><p className="card-desc">执行状态与修复结论分别记录，点击查看详情。</p></div>
      <button type="button" className="text-button" onClick={() => onNavigate('runs')}>全部记录<Icon name="arrow-right" size={14}/></button>
    </div>
    <RunList runs={runs.slice(0, RECENT_RUN_LIMIT)} onSelect={onOpenRun}/>
  </section>;
}

// 总览：上手流程 → 指标 → 当前项目 + 最近运行。
export function OverviewPage(props: OverviewProps) {
  return <>
    <OnboardingCard {...props}/>
    <StatGrid runs={props.runs}/>
    <div className="overview-split">
      <ProjectCard project={props.project} onNavigate={props.onNavigate}/>
      <RecentRuns runs={props.runs} onNavigate={props.onNavigate} onOpenRun={props.onOpenRun}/>
    </div>
  </>;
}
