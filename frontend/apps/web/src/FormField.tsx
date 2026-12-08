import {ReactNode} from 'react';
import {Icon, IconName} from '@tracefix/presentation/icons';
import type {Tone} from '@tracefix/presentation';

// 字段说明的 id：控件通过 aria-describedby 关联，读屏会在字段名之后朗读填写说明。
export const hintId = (fieldId: string) => fieldId + '-hint';
// 控件公共属性：id 供 label 关联，aria-describedby 指向说明。
export const fieldControl = (fieldId: string) => ({id: fieldId, 'aria-describedby': hintId(fieldId)});

interface FormFieldProps {id: string; label: string; hint: ReactNode; children: ReactNode; after?: ReactNode}

// 表单字段：<label> 只放字段名，保证可访问名称稳定（验收脚本按名称定位）；说明与示例放 .field-hint。
export function FormField({id, label, hint, children, after}: FormFieldProps) {
  return <div className="field">
    <label htmlFor={id}>{label}</label>
    {children}
    <div className="field-hint" id={hintId(id)}>{hint}</div>
    {after}
  </div>;
}

interface CheckboxRowProps {id: string; title: string; description: ReactNode; checked: boolean; onChange: (checked: boolean) => void}

// 带说明的复选框：标题说明做什么，描述说明开启后的影响。
export function CheckboxRow({id, title, description, checked, onChange}: CheckboxRowProps) {
  return <label className="checkbox-row" htmlFor={id}>
    <input type="checkbox" {...fieldControl(id)} checked={checked} onChange={event => onChange(event.target.checked)}/>
    <span><strong>{title}</strong><small id={hintId(id)}>{description}</small></span>
  </label>;
}

const alertIcons: Record<Tone, IconName> = {info: 'info', success: 'check-circle', warning: 'alert', danger: 'x-circle', neutral: 'info'};

interface InlineAlertProps {tone: Tone; role?: 'alert' | 'status'; children: ReactNode}

// 页内提示：图标 + 文本，语气决定颜色；role 由调用方按“错误 / 结果”区分。
export function InlineAlert({tone, role, children}: InlineAlertProps) {
  return <div className={'alert ' + tone} role={role}>
    <Icon name={alertIcons[tone]}/><div className="alert-text">{children}</div>
  </div>;
}
