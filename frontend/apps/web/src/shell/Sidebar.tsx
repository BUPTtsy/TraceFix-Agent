import {AgentStatus} from '@tracefix/api-client';
import {Icon} from '@tracefix/presentation/icons';
import {statusLabel} from '@tracefix/runs-ui';
import {APP_VERSION, findPage, navGroups, Page} from './pages';

interface SidebarProps {page: Page; connected: boolean; offline: boolean; syncedAt: string; agent: AgentStatus}

// 子页面（仓库注册 / 仓库规则）高亮其父级“项目空间”。
function isNavActive(item: Page, page: Page) {
  return item === page || findPage(page).parent === item;
}

function SidebarNav({page}: {page: Page}) {
  return <nav className="sidebar-nav" aria-label="工作台导航">
    {navGroups.map(group => <div className="nav-group" key={group.label}>
      <p className="nav-group-label">{group.label}</p>
      {group.items.map(id => {
        const meta = findPage(id), active = isNavActive(id, page);
        return <a key={id} href={'#' + id} className={active ? 'nav-link active' : 'nav-link'} aria-current={page === id ? 'page' : undefined}>
          <Icon name={meta.icon} size={18}/><span>{meta.label}</span>
        </a>;
      })}
    </div>)}
  </nav>;
}

// 连接状态集中在侧栏底部，内容区只在断连时显示一行提示。
function SidebarStatus({connected, offline, syncedAt, agent}: Omit<SidebarProps, 'page'>) {
  const connectionText = connected ? 'API 已连接' : offline ? '连接中断，正在重试' : '正在连接 API…';
  return <div className="sidebar-status">
    <p className="connection" aria-live="polite"><span className={'status-dot ' + (connected ? 'success' : 'warning')} aria-hidden="true"/>{connectionText}</p>
    <p>{syncedAt ? `上次同步 ${syncedAt}` : '等待首次同步'}</p>
    {agent.running && <p className="sidebar-run"><Icon name="activity" size={14}/>运行中 · {statusLabel(agent.status || 'running')}</p>}
    <p>TraceFix {APP_VERSION}</p>
  </div>;
}

export function Sidebar({page, connected, offline, syncedAt, agent}: SidebarProps) {
  return <div className="sidebar">
    <a href="#overview" className="brand" aria-label="TraceFix 首页">
      <span className="brand-logo" aria-hidden="true"><Icon name="spark" size={18}/></span>
      <span className="brand-name">TraceFix<small>Agent 控制台</small></span>
    </a>
    <SidebarNav page={page}/>
    <SidebarStatus connected={connected} offline={offline} syncedAt={syncedAt} agent={agent}/>
  </div>;
}
