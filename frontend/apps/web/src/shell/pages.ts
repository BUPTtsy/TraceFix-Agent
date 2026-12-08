import type {IconName} from '@tracefix/presentation/icons';

// 页面元数据：导航、面包屑、页头标题与说明都从这里读取，避免散落在各组件。
export type Page = 'overview' | 'runs' | 'projects' | 'repository' | 'repository-rules' | 'rules';
export interface Route {page: Page; target: string}
export interface PageMeta {
  id: Page;
  label: string;
  description: string;
  icon: IconName;
  group: string;
  parent?: Page;
  showProjectPicker: boolean;
}

export const APP_VERSION = 'v0.1.1';

export const pages: PageMeta[] = [
  {id: 'overview', label: '总览', icon: 'overview', group: '工作台', showProjectPicker: true,
    description: '按上手流程完成配置，然后在助手面板中启动测试或修复。'},
  {id: 'runs', label: '运行记录', icon: 'runs', group: '工作台', showProjectPicker: true,
    description: '查看每次运行的阶段、结论、日志与候选补丁。'},
  {id: 'projects', label: '项目空间', icon: 'projects', group: '配置', showProjectPicker: true,
    description: '管理已注册的仓库，进入仓库配置、规则配置与运行记录。'},
  {id: 'repository', label: '注册仓库', icon: 'repository', group: '配置', parent: 'projects', showProjectPicker: false,
    description: '配置 GitHub 来源、工作区准备方式、允许范围与验证命令。'},
  {id: 'repository-rules', label: '配置规则', icon: 'rules', group: '配置', parent: 'projects', showProjectPicker: false,
    description: '为单个仓库勾选需要注入新运行的检测规则。'},
  {id: 'rules', label: '统一规则管理', icon: 'rules', group: '配置', showProjectPicker: false,
    description: '集中维护检测规则；在各仓库的规则配置中勾选后生效。'},
];

// 侧栏导航分组：仓库注册不进导航，从项目空间进入。
export const navGroups: {label: string; items: Page[]}[] = [
  {label: '工作台', items: ['overview', 'runs']},
  {label: '配置', items: ['projects', 'rules']},
];

export const findPage = (id: Page) => pages.find(item => item.id === id)!;

// 仓库页带目标 ID 时是编辑，否则是注册。
export function pageTitle(route: Route) {
  if (route.page === 'repository' && route.target) return '编辑仓库';
  return findPage(route.page).label;
}

// 路由形如 #projects、#repository（注册）、#repository/<id>（编辑）、#repository-rules/<id>。
export function currentRoute(): Route {
  const [name, ...rest] = window.location.hash.slice(1).split('/');
  const page = pages.find(item => item.id === name)?.id || 'overview';
  let target = '';
  // 非法百分号编码时按无目标处理，与旧逻辑一致。
  try {target = decodeURIComponent(rest.join('/'));} catch {target = '';}
  return {page, target: page === 'repository' || page === 'repository-rules' ? target : ''};
}
