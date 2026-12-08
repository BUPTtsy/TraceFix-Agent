import {DetectionRule} from '@tracefix/api-client';
import {fieldControl, hintId, RuleField, RuleFormSection} from './RuleField';
import {categoryLabels, detectionTypeLabels, severityLabels} from './ruleLabels';
import {changeConfigText, changeDetectionType, RuleEditorState} from './useRuleEditor';

type DetectionType = 'oracle' | 'static' | 'guided';
interface SectionProps {editor: RuleEditorState; draft: Partial<DetectionRule>}

function Options({labels}: {labels: Record<string, string>}) {
  return <>{Object.entries(labels).map(([key, label]) => <option key={key} value={key}>{label}</option>)}</>;
}

function PinnedToggle({editor, draft}: SectionProps) {
  return <label className="checkbox-row" htmlFor="rule-pinned">
    <input type="checkbox" {...fieldControl('rule-pinned')} checked={Boolean(draft.pinned)} onChange={event => editor.updateDraft({pinned: event.target.checked})}/>
    <span><strong>置顶注入摘要</strong><small id={hintId('rule-pinned')}>注入顺序：置顶规则最先，其次按严重级别、优先级从高到低。</small></span>
  </label>;
}

// 基本信息：标识、名称与排序相关字段。
export function BasicSection({editor, draft}: SectionProps) {
  const update = editor.updateDraft;
  return <RuleFormSection title="基本信息" description="规则叫什么、属于哪一类、有多严重。">
    <div className="field-grid">
      <RuleField id="rule-id" label="规则 ID" hint={<>可选，留空自动生成；以字母或数字开头，可含 <code>_</code> <code>.</code> <code>:</code> <code>-</code>，保存后不可修改。</>}>
        <input {...fieldControl('rule-id')} className="mono-input" pattern="[A-Za-z0-9][A-Za-z0-9_.:\x2D]{0,119}" disabled={editor.busy || Boolean(draft.version)} value={draft.id || ''} onChange={event => update({id: event.target.value})} placeholder="rule_checkout_feedback"/>
      </RuleField>
      <RuleField id="rule-name" label="规则名称" hint="用一句话描述期望行为，最多 160 字。">
        <input {...fieldControl('rule-name')} required maxLength={160} value={draft.name || ''} onChange={event => update({name: event.target.value})} placeholder="提交后必须有反馈"/>
      </RuleField>
      <RuleField id="rule-category" label="类别" hint="用于筛选与统计。">
        <select {...fieldControl('rule-category')} value={draft.category || 'functional'} onChange={event => update({category: event.target.value})}><Options labels={categoryLabels}/></select>
      </RuleField>
      <RuleField id="rule-severity" label="严重级别" hint="命中时问题的严重程度，也影响注入顺序。">
        <select {...fieldControl('rule-severity')} value={draft.severity || 'major'} onChange={event => update({severity: event.target.value})}><Options labels={severityLabels}/></select>
      </RuleField>
      <RuleField id="rule-priority" label="优先级" hint="1–100，同级别内数值越大越靠前。">
        <input {...fieldControl('rule-priority')} type="number" min="1" max="100" value={draft.priority || 50} onChange={event => update({priority: Number(event.target.value)})}/>
      </RuleField>
    </div>
    <PinnedToggle editor={editor} draft={draft}/>
  </RuleFormSection>;
}

const typeHint = 'Oracle：运行时自动断言（如控制台无报错）；Static：按正则扫描代码；Guided：给 Agent 的检查提示。切换类型会用示例覆盖下方 JSON。';

// 检测配置：类型决定 JSON 结构，type 字段必须与所选类型一致。
export function DetectionSection({editor, draft}: SectionProps) {
  return <RuleFormSection title="检测配置" description="Agent 如何判断页面或代码是否违反这条规则。">
    <RuleField id="rule-detection-type" label="检测类型" hint={typeHint}>
      <select {...fieldControl('rule-detection-type')} value={draft.detection?.type || 'oracle'} onChange={event => changeDetectionType(editor, event.target.value as DetectionType)}><Options labels={detectionTypeLabels}/></select>
    </RuleField>
    <RuleField id="rule-detection-json" label="检测配置（JSON）" hint={<>JSON 对象，<code>type</code> 必须与所选检测类型一致，例如 <code>{'{"type": "guided", "guided": {"prompt": "…"}}'}</code>。</>}>
      <textarea {...fieldControl('rule-detection-json')} className="rule-json" required spellCheck={false} value={editor.configText} onChange={event => changeConfigText(editor, event.target.value)}/>
    </RuleField>
  </RuleFormSection>;
}

// 修复指引与归属：指引会随规则注入给修复阶段；标签与负责人用于检索和追责。
export function GuidanceSection({editor, draft}: SectionProps) {
  const update = editor.updateDraft;
  return <RuleFormSection title="修复指引与归属" description="告诉 Agent 违反规则时应如何修复，并记录归属。">
    <RuleField id="rule-guidance" label="修复指引" hint="可选，最多 4096 字。">
      <textarea {...fieldControl('rule-guidance')} maxLength={4096} value={draft.fix_guidance || ''} onChange={event => update({fix_guidance: event.target.value})} placeholder="说明如何修复违反规则的问题"/>
    </RuleField>
    <div className="field-grid">
      <RuleField id="rule-tags" label="标签" hint="可选，多个标签用英文逗号分隔，例如 form,a11y。">
        <input {...fieldControl('rule-tags')} value={(draft.tags || []).join(',')} onChange={event => update({tags: event.target.value.split(',').map(tag => tag.trim()).filter(Boolean)})}/>
      </RuleField>
      <RuleField id="rule-owner" label="负责人" hint="可选，规则维护人。">
        <input {...fieldControl('rule-owner')} value={draft.owner || ''} onChange={event => update({owner: event.target.value})}/>
      </RuleField>
    </div>
  </RuleFormSection>;
}
