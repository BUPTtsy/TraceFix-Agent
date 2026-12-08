import {Project, Repository, RepositoryDraft, RepositoryProfile} from '@tracefix/api-client';

// 仓库表单的草稿模型与校验：纯函数，不依赖 React，便于页面与 hook 复用。
export interface Draft {id: string; url: string; ref: string; root: string; mode: RepositoryDraft['checkout_mode']; commands: string; allowedFiles: string; allowedUrls: string; appUrl: string; credential: string; enabled: boolean; publish: boolean; approval: boolean; profile: RepositoryProfile | null}

const defaultCommands = {prepare: ['node', '--version'], start: ['node', 'scripts/serve.mjs'], reset: ['node', 'scripts/reset.mjs'], static: ['node', 'node_modules/typescript/bin/tsc', '--noEmit'], unit: ['node', '--test', 'tests/tasks.test.mjs'], build: ['node', 'scripts/build.mjs']};
export const requiredCommandNames = ['start', 'reset', 'static', 'unit', 'build'];

export function blankDraft(projects: Project[]): Draft {
  let id = 'test-bug-repo', suffix = 2;
  while (projects.some(project => project.id.toLowerCase() === id)) id = 'test-bug-repo-' + suffix++;
  return {id, url: 'https://github.com/BUPTtsy/Test-Bug-repo', ref: 'main', root: '', mode: 'managed', commands: JSON.stringify(defaultCommands, null, 2), allowedFiles: 'src/**\nserver/**', allowedUrls: 'http://app:3000', appUrl: 'http://app:3000', credential: '', enabled: true, publish: false, approval: false, profile: null};
}

export function draftFromRecord(record: Repository): Draft {
  return {id: record.repo_id, url: `https://github.com/${record.owner}/${record.repo}`, ref: record.default_ref, root: record.root || '', mode: record.checkout_mode || 'existing', commands: JSON.stringify(record.profile.commands, null, 2), allowedFiles: record.allowed_files.join('\n'), allowedUrls: record.allowed_urls.join('\n'), appUrl: record.profile.url, credential: record.credential_ref || '', enabled: record.enabled, publish: record.publish_branch === true, approval: record.require_approval === true, profile: record.profile};
}

function lines(text: string): string[] {return [...new Set(text.split(/\r?\n/).map(value => value.trim()).filter(Boolean))];}

function commandsFrom(text: string): Record<string, string[]> {
  const value: unknown = JSON.parse(text);
  if (!value || typeof value !== 'object' || Array.isArray(value)) throw new Error('命令必须是 JSON 对象');
  const commands: Record<string, string[]> = {};
  for (const [name, argv] of Object.entries(value)) {
    if (!Array.isArray(argv) || !argv.length || !argv.every(argument => typeof argument === 'string' && argument.length > 0)) throw new Error(`${name} 必须是非空字符串 argv 数组`);
    commands[name] = argv;
  }
  if (requiredCommandNames.some(name => !commands[name])) throw new Error('必须配置 start、reset、static、unit、build 命令');
  return commands;
}

// 解析 https://github.com/owner/repo，返回 [owner, repo]。
function githubOwnerRepo(address: string): [string, string] {
  const url = new URL(address);
  const match = url.pathname.match(/^\/([A-Za-z0-9_.-]+)\/([A-Za-z0-9_.-]+?)(?:\.git)?\/?$/);
  if (url.protocol !== 'https:' || url.hostname !== 'github.com' || url.port || url.username || url.password || url.search || url.hash || !match) throw new Error('仓库地址必须是 https://github.com/owner/repo');
  return [match[1], match[2]];
}

function allowedOrigins(text: string): string[] {
  const origins = lines(text);
  if (!origins.length) throw new Error('请至少填写一个允许访问的来源');
  for (const origin of origins) {
    const parsed = new URL(origin);
    if (!['http:', 'https:'].includes(parsed.protocol) || parsed.username || parsed.password || parsed.search || parsed.hash || !['', '/'].includes(parsed.pathname)) throw new Error('允许访问的来源必须是完整的 http(s) origin，不含路径、参数或凭据');
  }
  return origins;
}

// 草稿 → 提交载荷；校验顺序与报错文案保持与原页面一致。
export function toRepositoryDraft(draft: Draft): RepositoryDraft {
  if (!/^[A-Za-z0-9_-]{1,64}$/.test(draft.id.trim())) throw new Error('项目 ID 只能包含 1-64 个英文字母、数字、下划线或连字符');
  const [owner, repo] = githubOwnerRepo(draft.url);
  const allowedUrls = allowedOrigins(draft.allowedUrls);
  const appUrl = new URL(draft.appUrl);
  if (!allowedUrls.some(origin => new URL(origin).origin === appUrl.origin)) throw new Error('测试地址必须属于允许访问的来源');
  const repository: RepositoryDraft = {repo_id: draft.id.trim(), owner, repo, default_ref: draft.ref.trim(), checkout_mode: draft.mode, publish_branch: draft.publish, require_approval: draft.approval, allowed_files: lines(draft.allowedFiles), allowed_urls: allowedUrls, credential_ref: draft.credential.trim() || null, enabled: draft.enabled, profile: {...draft.profile, project: draft.id.trim(), url: draft.appUrl.trim(), allowed_origins: allowedUrls, commands: commandsFrom(draft.commands)}};
  if (draft.root.trim()) repository.root = draft.root.trim();
  if (draft.mode === 'existing' && !repository.root) throw new Error('使用已有 checkout 时必须填写目标目录');
  return repository;
}
