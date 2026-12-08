import {ReactNode, useMemo} from 'react';
import {artifactUrl} from '@tracefix/api-client';
import {errorText, Tone} from '@tracefix/presentation';
import {Icon, IconName} from '@tracefix/presentation/icons';

// 运行详情的通用小部件：区块卡片、提示条、错误条、证据链接。

interface SectionCardProps {id: string; title: ReactNode; icon: IconName; description?: ReactNode; actions?: ReactNode; className?: string; children?: ReactNode}

// 详情区块：id 供锚点条滚动定位，标题用 h3（h2 留给运行目标）。
export function SectionCard({id, title, icon, description, actions, className, children}: SectionCardProps) {
  return <section className={'card run-section' + (className ? ' ' + className : '')} id={id} aria-labelledby={id + '-title'}>
    <div className="card-header">
      <div className="run-section-title">
        <span className="run-section-icon" aria-hidden="true"><Icon name={icon} size={16}/></span>
        <div><h3 id={id + '-title'}>{title}</h3>{description && <p className="card-desc">{description}</p>}</div>
      </div>
      {actions && <div className="card-actions">{actions}</div>}
    </div>
    {children}
  </section>;
}

const toneIcons: Record<Tone, IconName> = {success: 'check-circle', warning: 'alert', danger: 'x-circle', info: 'info', neutral: 'info'};

interface CalloutProps {tone: Tone; children: ReactNode; role?: 'status' | 'alert'}

// 提示条：保留 .notice 类，旧验收脚本按 `.continuation-detail .notice` 定位。
export function Callout({tone, children, role}: CalloutProps) {
  return <div className={'alert notice ' + tone} role={role}>
    <Icon name={toneIcons[tone]}/><div className="alert-text">{children}</div>
  </div>;
}

// 多行错误（如 Python Traceback）首屏只显示最后一行异常信息，完整内容折叠。
export function ErrorAlert({error, title}: {error: unknown; title?: string}) {
  const text = errorText(error);
  if (!text) return null;
  const lines = text.split('\n').map(line => line.trim()).filter(Boolean);
  const headline = lines.length > 1 ? lines[lines.length - 1] : text;
  return <Callout tone="danger" role="alert">
    {title && <strong className="callout-title">{title}</strong>}
    <span className="callout-body">{headline}</span>
    {lines.length > 1 && <details className="error-details"><summary>查看完整错误信息</summary><pre className="log-view">{text}</pre></details>}
  </Callout>;
}

// 证据引用：仅允许已登记的产物生成下载链接，其余只显示引用名。
export function EvidenceLinks({runId, refs, allowed}: {runId: string; refs: string[]; allowed?: Set<string>}) {
  if (!refs.length) return null;
  return <div className="source-links">
    {refs.map(ref => !allowed || allowed.has(ref)
      ? <a href={artifactUrl(runId, ref)} key={ref} download={!ref.endsWith('.html')}><Icon name="file" size={13}/>{ref}</a>
      : <span key={ref}><Icon name="file" size={13}/>{ref}</span>)}
  </div>;
}

function diffLineKind(line: string) {
  if (/^(\+\+\+|---|diff |index )/.test(line)) return 'meta';
  if (line.startsWith('@@')) return 'hunk';
  if (line.startsWith('+')) return 'add';
  if (line.startsWith('-')) return 'del';
  return 'context';
}

// 补丁按行着色；详情每次轮询都会重渲染，缓存行元素避免大 diff 反复协调。
export function DiffView({diff}: {diff: string}) {
  const lines = useMemo(() => diff.split('\n').map((line, index) => <span key={index} className={'diff-line ' + diffLineKind(line)}>{line || ' '}</span>), [diff]);
  return <pre className="log-view patch-diff">{lines}</pre>;
}

// 区块内的空态：一句现状 + 一句下一步建议。
export function EmptyHint({icon, title, hint}: {icon: IconName; title: string; hint?: string}) {
  return <div className="run-empty-hint">
    <Icon name={icon} size={16}/>
    <div><p className="run-empty-title">{title}</p>{hint && <p className="run-empty-text">{hint}</p>}</div>
  </div>;
}
