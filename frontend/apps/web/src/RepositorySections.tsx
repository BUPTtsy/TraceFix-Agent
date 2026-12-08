import {ReactNode} from 'react';
import {Project} from '@tracefix/api-client';
import {CheckboxRow, fieldControl, FormField, InlineAlert} from './FormField';
import {Draft} from './repositoryDraft';

interface SectionProps {draft: Draft; update: (fields: Partial<Draft>) => void}
interface SourceProps extends SectionProps {editId: string; duplicate?: Project; onNavigate: (hash: string) => void}

// 分组外壳：编号标题 + 一句说明，帮助用户按顺序填写。
function FormSection({index, title, description, children}: {index: number; title: string; description: string; children: ReactNode}) {
  return <section className="form-section">
    <h3><span className="form-step" aria-hidden="true">{index}</span>{title}</h3>
    <p>{description}</p>
    {children}
  </section>;
}

function DuplicateNotice({duplicate, onNavigate}: {duplicate: Project; onNavigate: (hash: string) => void}) {
  return <div className="notice warning" role="status">项目 ID {duplicate.id} 已注册。<button type="button" className="text-button" onClick={() => onNavigate('repository/' + encodeURIComponent(duplicate.id))}>编辑已注册仓库</button></div>;
}

// ① 代码来源。DOM 顺序固定为 项目 ID → 默认分支或 ref → GitHub 仓库地址（键盘 Tab 顺序被验收）。
export function SourceSection({draft, update, editId, duplicate, onNavigate}: SourceProps) {
  const idHint = editId ? '已注册仓库的 ID 不可修改。' : '1–64 位英文字母、数字、下划线或连字符，例如 test-bug-repo；保存后不可修改。';
  return <FormSection index={1} title="代码来源" description="Agent 从哪个 GitHub 仓库、哪个分支获取代码，以及放在哪个目录。">
    <div className="field-grid">
      <FormField id="repo-id" label="项目 ID" hint={idHint} after={duplicate && <DuplicateNotice duplicate={duplicate} onNavigate={onNavigate}/>}>
        <input {...fieldControl('repo-id')} required pattern="[A-Za-z0-9_\x2D]{1,64}" disabled={Boolean(editId)} value={draft.id} onChange={event => update({id: event.target.value})}/>
      </FormField>
      <FormField id="repo-ref" label="默认分支或 ref" hint="Agent 检出的分支、tag 或 commit，例如 main。">
        <input {...fieldControl('repo-ref')} required value={draft.ref} onChange={event => update({ref: event.target.value})}/>
      </FormField>
    </div>
    <FormField id="repo-url" label="GitHub 仓库地址" hint={<>仅支持 <code>https://github.com/owner/repo</code> 格式，可带 .git 后缀。</>}>
      <input {...fieldControl('repo-url')} type="url" required value={draft.url} onChange={event => update({url: event.target.value})}/>
    </FormField>
    <div className="field-grid">
      <FormField id="repo-mode" label="代码获取方式" hint="自动拉取：Agent 克隆到托管目录；已有 checkout：直接使用服务器上的目录。">
        <select {...fieldControl('repo-mode')} value={draft.mode} onChange={event => update({mode: event.target.value === 'managed' ? 'managed' : 'existing'})}><option value="managed">Agent 自动拉取</option><option value="existing">已有本地 checkout</option></select>
      </FormField>
      <FormField id="repo-root" label="目标目录" hint={draft.mode === 'managed' ? '可留空，使用托管目录。' : '必填：服务器上已有 checkout 的目录路径。'}>
        <input {...fieldControl('repo-root')} className="mono-input" required={draft.mode === 'existing'} value={draft.root} onChange={event => update({root: event.target.value})}/>
      </FormField>
    </div>
  </FormSection>;
}

// ② 测试与访问范围：测试入口、可访问来源、可修改文件共同约束 Agent 的活动边界。
export function ScopeSection({draft, update}: SectionProps) {
  return <FormSection index={2} title="测试与访问范围" description="限定 Agent 能打开的地址和能修改的文件，超出范围的操作会被拒绝。">
    <FormField id="repo-app-url" label="测试地址" hint={<>Agent 打开并测试的应用入口，必须属于下方允许访问的来源，例如 <code>http://app:3000</code>。</>}>
      <input {...fieldControl('repo-app-url')} type="url" required value={draft.appUrl} onChange={event => update({appUrl: event.target.value})}/>
    </FormField>
    <div className="field-grid">
      <FormField id="repo-origins" label="允许访问的来源" hint="每行一个完整 origin（协议 + 主机 + 端口），不含路径、参数或凭据。">
        <textarea {...fieldControl('repo-origins')} className="mono-input" rows={4} required value={draft.allowedUrls} onChange={event => update({allowedUrls: event.target.value})}/>
      </FormField>
      <FormField id="repo-files" label="允许修改的文件" hint={<>每行一个 glob，例如 <code>src/**</code>；修复时只能改动匹配的文件。</>}>
        <textarea {...fieldControl('repo-files')} className="mono-input" rows={4} required value={draft.allowedFiles} onChange={event => update({allowedFiles: event.target.value})}/>
      </FormField>
    </div>
  </FormSection>;
}

const commandGuide: [string, string][] = [
  ['prepare', '可选 · 工作区准备，例如 ["node", "--version"]'], ['start', '必填 · 启动被测应用'], ['reset', '必填 · 重置测试数据'],
  ['static', '必填 · 静态检查，例如 tsc --noEmit'], ['unit', '必填 · 单元测试'], ['build', '必填 · 构建'],
];

// ③ 准备与验证命令：JSON 对象，键为命令名，值为 argv 数组。
export function CommandsSection({draft, update}: SectionProps) {
  const hint = <>
    <span>JSON 对象，键为命令名，值为非空字符串 argv 数组；不经过 shell，依赖需预装在镜像中。</span>
    <span className="command-guide">{commandGuide.map(([name, text]) => <span key={name}><code>{name}</code>{text}</span>)}</span>
  </>;
  return <FormSection index={3} title="准备与验证命令" description="Agent 用这些命令准备工作区、启动应用，并以检查结果判定修复是否成立。">
    <FormField id="repo-commands" label="命令（JSON argv）" hint={hint}>
      <textarea {...fieldControl('repo-commands')} className="repository-commands" required spellCheck={false} value={draft.commands} onChange={event => update({commands: event.target.value})}/>
    </FormField>
  </FormSection>;
}

// ④ 交付与安全：凭据引用与三个开关，开关说明写清开启后的影响。
export function DeliverySection({draft, update}: SectionProps) {
  return <FormSection index={4} title="交付与安全" description="决定修复结果如何交付，以及是否需要人工把关。">
    <FormField id="repo-credential" label="凭据引用" hint="可选。填写服务端部署的凭据引用名，不要直接填写 token。">
      <input {...fieldControl('repo-credential')} value={draft.credential} onChange={event => update({credential: event.target.value})} placeholder="部署凭据引用，不填写 token" autoComplete="off"/>
    </FormField>
    <div className="checkbox-stack">
      <CheckboxRow id="repo-enabled" title="启用仓库" description="关闭后不再用于新的运行，历史记录保留；有关联记录的仓库请用停用代替移除。" checked={draft.enabled} onChange={enabled => update({enabled})}/>
      <CheckboxRow id="repo-publish" title="验证通过后发布修复分支到目标仓库" description="默认关闭；开启后需要服务端部署的 GitHub 写入凭据。" checked={draft.publish} onChange={publish => update({publish})}/>
      <CheckboxRow id="repo-approval" title="修复交付前需人工审批" description="默认关闭；开启后修复通过最终验收会停在“等待审批”，需在运行详情或 CLI 中批准后才交付（推送分支或保留本地提交）。" checked={draft.approval} onChange={approval => update({approval})}/>
    </div>
  </FormSection>;
}
