import {useCallback, useEffect, useRef, useState} from 'react';
import {loadRepositoryRules, loadRules, Project, RuleStatus, saveRepositoryRules} from '@tracefix/api-client';
import {useLeaveWarning} from './useLeaveWarning';

export interface RuleOption {id: string; name: string; category: string; severity: string; status: RuleStatus}

// 仓库规则勾选的状态：读取（丢弃过期响应）、勾选、保存与脏状态。
export function useRepositoryRules(project: Project | undefined, onDirty: (dirty: boolean) => void, report: (error: unknown) => void) {
  const [options, setOptions] = useState<RuleOption[]>([]), [selected, setSelected] = useState<string[]>([]), [version, setVersion] = useState<number | null>(null);
  const [busy, setBusy] = useState(false), [dirty, setDirty] = useState(false), [notice, setNotice] = useState(''), [failure, setFailure] = useState('');
  const requestVersion = useRef(0), pending = useRef(false), dirtyRef = useRef(false);
  dirtyRef.current = dirty || busy;
  useEffect(() => {onDirty(dirty || busy);}, [dirty, busy, onDirty]);
  useLeaveWarning(() => dirtyRef.current);
  const refresh = useCallback(async () => {
    if (!project) return;
    const current = ++requestVersion.current;
    try {
      const [rules, settings] = await Promise.all([loadRules('', {includeArchived: true}), loadRepositoryRules(project.id)]);
      if (current !== requestVersion.current) return;
      setOptions(rules.map(rule => ({id: rule.id, name: rule.name, category: rule.category, severity: rule.severity, status: rule.status})));
      setSelected(settings.ruleIds); setVersion(settings.version); setDirty(false); setFailure('');
    } catch (error) {if (current === requestVersion.current) {setFailure('规则配置读取失败，请重新读取。'); report(error);}}
  }, [project?.id, report]);
  useEffect(() => {refresh(); return () => {requestVersion.current += 1;};}, [refresh]);
  async function save() {
    if (!project || version === null || pending.current || !dirty) return;
    const current = ++requestVersion.current;
    pending.current = true; setBusy(true); setFailure(''); setNotice('');
    try {
      const saved = await saveRepositoryRules(project.id, selected, version);
      if (current !== requestVersion.current) return;
      setSelected(saved.ruleIds); setVersion(saved.version); setDirty(false); setNotice('仓库规则配置已保存，新运行将按勾选结果注入规则。');
    } catch (error) {if (current === requestVersion.current) {setFailure(error instanceof Error ? error.message : String(error)); report(error);}}
    finally {pending.current = false; setBusy(false);}
  }
  function toggle(id: string, checked: boolean) {setSelected(previous => checked ? [...previous, id] : previous.filter(item => item !== id)); setDirty(true); setNotice('');}
  function reload() {if (!dirty || window.confirm('重新读取会放弃尚未保存的规则勾选，确认继续？')) refresh();}
  return {options, selected, version, busy, dirty, notice, failure, save, toggle, reload};
}

export type RepositoryRulesState = ReturnType<typeof useRepositoryRules>;
