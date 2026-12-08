import {DetectionRule} from '@tracefix/api-client';
import {Icon} from '@tracefix/presentation/icons';
import {BasicSection, DetectionSection, GuidanceSection} from './RuleEditorSections';
import {RuleFormSection} from './RuleField';
import {ruleStatusTone, statusLabels} from './ruleLabels';
import {changeStatus, closeEditor, removeDraft, RuleEditorState, saveDraft} from './useRuleEditor';

interface EditorProps {editor: RuleEditorState; draft: Partial<DetectionRule>}

const statusFlow: [string, string][] = [
  ['草稿', '保存后的初始状态，不参与任何运行。'],
  ['发布', '可在各仓库“配置规则”页勾选，对之后的新运行生效。'],
  ['停用', '暂停生效，仓库的勾选保留，可再次发布。'],
  ['归档', '默认不在目录显示（状态筛选“已归档”可找回），仍可重新发布。'],
  ['删除', '仅未被 Run 引用的规则可删除，否则请归档。'],
];

// 状态操作：按钮旁说明每个状态的含义；未保存的新规则不能变更状态。
function StatusSection({editor, draft}: EditorProps) {
  const saved = Boolean(draft.version), busy = editor.busy;
  return <RuleFormSection title="状态操作">
    <p className="rule-status-line">当前状态 <span className={'badge dot ' + ruleStatusTone(draft.status || 'draft')}>{statusLabels[draft.status || 'draft']}</span>{!saved && <span className="muted">保存后才能发布、停用或归档。</span>}</p>
    <dl className="rule-status-flow">{statusFlow.map(([name, text]) => <div key={name}><dt>{name}</dt><dd>{text}</dd></div>)}</dl>
    <div className="rule-status-actions">
      <div className="button-row">
        <button type="button" className="secondary" disabled={busy || !saved || draft.status === 'enabled'} onClick={() => changeStatus(editor, 'publish')}>发布规则</button>
        <button type="button" className="secondary" disabled={busy || !saved || draft.status !== 'enabled'} onClick={() => changeStatus(editor, 'disable')}>停用</button>
        <button type="button" className="secondary" disabled={busy || !saved || draft.status === 'archived'} onClick={() => changeStatus(editor, 'archive')}>归档</button>
      </div>
      <button type="button" className="text-button danger" disabled={busy || !saved} onClick={() => removeDraft(editor)}><Icon name="trash" size={14}/>删除</button>
    </div>
  </RuleFormSection>;
}

function EditorHeader({editor, draft}: EditorProps) {
  return <div className="card-header">
    <div>
      <h2>{draft.version ? '编辑检测规则' : '新建检测规则'} {!!draft.version && <span className="badge neutral mono">v{draft.version}</span>}</h2>
      <p className="card-desc">{draft.version ? '修改后保存会生成新版本；历史版本不可变。' : '填写后保存为草稿，再发布即可在仓库中勾选。'}</p>
    </div>
    <button type="button" className="icon-button" aria-label="关闭" title="关闭编辑器" disabled={editor.busy} onClick={() => closeEditor(editor)}><Icon name="x"/></button>
  </div>;
}

// 规则编辑器：分组表单 + 状态操作 + sticky 保存条。
export function RuleEditor({editor, draft}: EditorProps) {
  return <section className="card rule-editor" aria-label="规则编辑器"><form onSubmit={event => saveDraft(editor, event)}>
    <EditorHeader editor={editor} draft={draft}/>
    {editor.notice && <div className="alert success" role="status"><Icon name="check-circle"/><span className="alert-text">{editor.notice}</span></div>}
    <fieldset disabled={editor.busy} className="rule-fields">
      <BasicSection editor={editor} draft={draft}/>
      <DetectionSection editor={editor} draft={draft}/>
      <GuidanceSection editor={editor} draft={draft}/>
      <StatusSection editor={editor} draft={draft}/>
      {editor.failure && <div className="alert danger" role="alert"><Icon name="x-circle"/><span className="alert-text">{editor.failure}</span></div>}
      <div className="form-footer">
        <span className="muted">{editor.dirty ? '有未保存的更改。' : ''}保存会生成新版本；启用前会检查敏感信息和 4 KiB 限制。</span>
        <button className="primary" disabled={editor.busy || !draft.name?.trim()}>{editor.busy ? '保存中…' : '保存规则'}</button>
      </div>
    </fieldset>
  </form></section>;
}
