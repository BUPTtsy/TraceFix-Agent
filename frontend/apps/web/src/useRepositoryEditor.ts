import {FormEvent, useCallback, useEffect, useRef, useState} from 'react';
import {ApiError, loadRepository, Project, saveRepository} from '@tracefix/api-client';
import {blankDraft, Draft, draftFromRecord, toRepositoryDraft} from './repositoryDraft';
import {useLeaveWarning} from './useLeaveWarning';

export interface RepositoryEditorOptions {projects: Project[]; editId: string; onSaved: (id: string) => Promise<void>; onDirty: (dirty: boolean) => void; onNavigate: (hash: string, message?: string) => void; report: (error: unknown) => void}

const errorText = (error: unknown) => error instanceof Error ? error.message : String(error);
const saveErrorText = (error: unknown) => error instanceof ApiError && error.code === 'REPO_ID_CONFLICT' ? '项目 ID 已被注册，请读取已有配置后编辑。' : errorText(error);

// 保存成功后刷新项目列表；刷新失败不影响“已保存”，只换一条提示。
async function refreshAfterSave(repoId: string, onSaved: (id: string) => Promise<void>, report: (error: unknown) => void) {
  try {await onSaved(repoId); return '仓库配置已保存。启动任务时，Agent 将准备工作区并运行命令。';}
  catch (error) {report(error); return '仓库配置已保存，但列表刷新失败，请刷新页面读取最新配置。';}
}

// 仓库注册 / 编辑的状态机：读取（丢弃过期响应）、脏状态、离开确认、保存与跳转。
export function useRepositoryEditor({projects, editId, onSaved, onDirty, onNavigate, report}: RepositoryEditorOptions) {
  const [draft, setDraft] = useState<Draft | null>(() => editId ? null : blankDraft(projects));
  const [loading, setLoading] = useState(Boolean(editId)), [busy, setBusy] = useState(false), [failure, setFailure] = useState('');
  const requestVersion = useRef(0), changed = useRef(false), saving = useRef(false);
  useEffect(() => {onDirty(changed.current || busy);}, [draft, busy, onDirty]);
  useLeaveWarning(() => changed.current || saving.current);
  // 新注册时，项目列表刷新后重新生成不冲突的默认 ID（用户尚未修改时）。
  useEffect(() => {if (!editId && !changed.current) setDraft(blankDraft(projects));}, [editId, projects]);
  const load = useCallback(async () => {
    if (!editId) return;
    const version = ++requestVersion.current;
    setLoading(true); setFailure('');
    try {
      const record = await loadRepository(editId);
      if (version !== requestVersion.current) return;
      setDraft(draftFromRecord(record)); changed.current = false; onDirty(false);
    } catch (error) {if (version === requestVersion.current) {setFailure(errorText(error)); report(error);}}
    finally {if (version === requestVersion.current) setLoading(false);}
  }, [editId, onDirty, report]);
  useEffect(() => {load(); return () => {requestVersion.current += 1;};}, [load]);
  const duplicate = !editId && draft ? projects.find(item => item.id.toLowerCase() === draft.id.trim().toLowerCase()) : undefined;
  function update(fields: Partial<Draft>) {setDraft(previous => previous ? {...previous, ...fields} : previous); changed.current = true; onDirty(true); setFailure('');}
  function reload() {if (!changed.current || window.confirm('仓库配置尚未保存，确认重新读取？')) load();}
  async function save(event: FormEvent) {
    event.preventDefault(); if (!draft || saving.current) return;
    saving.current = true; setBusy(true); setFailure('');
    try {
      if (duplicate) throw new Error(`项目 ID ${duplicate.id} 已注册，请编辑已有仓库或使用其他 ID`);
      const saved = await saveRepository(toRepositoryDraft(draft), editId || undefined);
      changed.current = false; saving.current = false; onDirty(false);
      onNavigate('projects', await refreshAfterSave(saved.repo_id, onSaved, report));
    } catch (error) {setFailure(saveErrorText(error)); report(error);}
    finally {saving.current = false; setBusy(false);}
  }
  return {draft, loading, busy, failure, duplicate, update, reload, save};
}

export type RepositoryEditor = ReturnType<typeof useRepositoryEditor>;
