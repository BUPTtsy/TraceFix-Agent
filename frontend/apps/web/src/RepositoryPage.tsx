import {ReactNode} from 'react';
import {Project} from '@tracefix/api-client';
import {Icon} from '@tracefix/presentation/icons';
import {InlineAlert} from './FormField';
import {CommandsSection, DeliverySection, ScopeSection, SourceSection} from './RepositorySections';
import {RepositoryEditor, useRepositoryEditor} from './useRepositoryEditor';

interface Props {projects: Project[]; editId: string; onSaved: (id: string) => Promise<void>; onDirty: (dirty: boolean) => void; onNavigate: (hash: string, message?: string) => void; report: (error: unknown) => void}

function EditorHeader({title, description, actions}: {title: string; description: string; actions: ReactNode}) {
  return <div className="card-header">
    <div><h2>{title}</h2><p className="card-desc">{description}</p></div>
    <div className="card-actions">{actions}</div>
  </div>;
}

// 编辑已有仓库时的读取中 / 读取失败视图。
function LoadingView({editId, editor, back}: {editId: string; editor: RepositoryEditor; back: ReactNode}) {
  return <section className="card repository-editor">
    <EditorHeader title={`编辑仓库 ${editId}`} description={editor.loading ? '正在读取仓库配置…' : '仓库配置读取失败。'} actions={back}/>
    {editor.failure && <InlineAlert tone="danger" role="alert">{editor.failure}</InlineAlert>}
    {!editor.loading && <div className="button-row repository-retry"><button className="secondary" onClick={editor.reload}><Icon name="refresh" size={14}/>重新读取</button></div>}
  </section>;
}

// 底部 sticky 操作条：左侧说明保存后的下一步，右侧主按钮。
function EditorFooter({editor}: {editor: RepositoryEditor}) {
  return <div className="form-footer">
    <span className="muted">保存后可在项目空间进入“配置规则”勾选检测规则，再启动测试或修复。</span>
    <button className="primary" disabled={Boolean(editor.duplicate)}>{editor.busy ? '保存中…' : '保存仓库配置'}</button>
  </div>;
}

// 仓库注册 / 编辑页：editId 为空时注册新仓库，否则读取并编辑已有仓库。
export function RepositoryPage(props: Props) {
  const {editId, onNavigate} = props;
  const editor = useRepositoryEditor(props);
  const back = <button type="button" className="text-button" disabled={editor.busy} onClick={() => onNavigate('projects')}>返回项目空间</button>;
  if (!editor.draft) return <LoadingView editId={editId} editor={editor} back={back}/>;
  const reload = Boolean(editId) && <button type="button" className="secondary sm" disabled={editor.busy || editor.loading} onClick={editor.reload}><Icon name="refresh" size={14}/>{editor.loading ? '读取中…' : '重新读取'}</button>;
  return <section className="card repository-editor"><form onSubmit={editor.save}>
    <EditorHeader title={editId ? `编辑仓库 ${editId}` : '注册远程仓库'} description="按 ① → ④ 填写；除标注“可选”的项外均为必填。命令以 argv 数组运行，保存后由 Agent 执行。" actions={<>{reload}{back}</>}/>
    <fieldset disabled={editor.busy || editor.loading} className="repository-fields">
      <SourceSection draft={editor.draft} update={editor.update} editId={editId} duplicate={editor.duplicate} onNavigate={onNavigate}/>
      <ScopeSection draft={editor.draft} update={editor.update}/>
      <CommandsSection draft={editor.draft} update={editor.update}/>
      <DeliverySection draft={editor.draft} update={editor.update}/>
      {editor.failure && <InlineAlert tone="danger" role="alert">{editor.failure}</InlineAlert>}
      <EditorFooter editor={editor}/>
    </fieldset>
  </form></section>;
}
