import {ReactNode} from 'react';
import {Icon} from '@tracefix/presentation/icons';

interface PageHeaderProps {title: string; description: string; actions?: ReactNode}

// 页头：一个 h1 + 一句说明，操作按钮放右侧。
export function PageHeader({title, description, actions}: PageHeaderProps) {
  return <div className="page-header">
    <div><h1>{title}</h1><p>{description}</p></div>
    {actions && <div className="page-actions">{actions}</div>}
  </div>;
}

interface GlobalAlertsProps {error: string; flash: string; onCloseError: () => void; onCloseFlash: () => void}

// 全局提示区：接口错误（danger）与页面间传递的结果提示（info）。
export function GlobalAlerts({error, flash, onCloseError, onCloseFlash}: GlobalAlertsProps) {
  return <div className="global-alerts">
    {error && <div className="alert danger" role="alert">
      <Icon name="alert"/><span className="alert-text">{error}</span>
      <button type="button" className="icon-button" aria-label="关闭错误提示" onClick={onCloseError}><Icon name="x"/></button>
    </div>}
    {flash && <div className="alert info" role="status">
      <Icon name="info"/><span className="alert-text">{flash}</span>
      <button type="button" className="icon-button" aria-label="关闭提示" onClick={onCloseFlash}><Icon name="x"/></button>
    </div>}
  </div>;
}

// 断连时的一行紧凑提示，紧贴顶栏下方。
export function OfflineBar() {
  return <div className="offline-bar" role="status">
    <Icon name="alert"/><span>连接中断，正在重试；当前数据可能已过期，恢复后会自动刷新。</span>
  </div>;
}
