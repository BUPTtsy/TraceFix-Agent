import {ReactNode} from 'react';

// 规则编辑器字段：<label> 只放字段名（验收按名称精确定位），说明放 .field-hint 并经 aria-describedby 关联。
export const hintId = (fieldId: string) => fieldId + '-hint';
export const fieldControl = (fieldId: string) => ({id: fieldId, 'aria-describedby': hintId(fieldId)});

interface RuleFieldProps {id: string; label: string; hint: ReactNode; children: ReactNode}

export function RuleField({id, label, hint, children}: RuleFieldProps) {
  return <div className="field">
    <label htmlFor={id}>{label}</label>
    {children}
    <div className="field-hint" id={hintId(id)}>{hint}</div>
  </div>;
}

interface SectionProps {title: string; description?: string; children: ReactNode}

// 编辑器分组：标题 + 一句说明。
export function RuleFormSection({title, description, children}: SectionProps) {
  return <section className="form-section">
    <h3>{title}</h3>
    {description && <p>{description}</p>}
    {children}
  </section>;
}
