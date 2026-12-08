import {FormEvent, MutableRefObject, useEffect, useRef, useState} from 'react';
import {changeRuleStatus, deleteRule, DetectionRule, saveRule} from '@tracefix/api-client';
import {statusLabels} from './ruleLabels';

type DetectionType = 'oracle' | 'static' | 'guided';
export type StatusAction = 'publish' | 'disable' | 'archive';

export interface RuleEditorState {
  draft: Partial<DetectionRule> | null; setDraft: (draft: Partial<DetectionRule> | null) => void; updateDraft: (fields: Partial<DetectionRule>) => void;
  dirty: boolean; setDirty: (dirty: boolean) => void; busy: boolean; setBusy: (busy: boolean) => void;
  notice: string; setNotice: (notice: string) => void; failure: string; setFailure: (failure: string) => void;
  configText: string; setConfigText: (text: string) => void;
  pending: MutableRefObject<boolean>; dirtyRef: MutableRefObject<boolean>;
  refresh: () => Promise<void>; report: (error: unknown) => void;
}

const asJson = (value: unknown) => JSON.stringify(value || {}, null, 2);
const errorText = (error: unknown) => error instanceof Error ? error.message : String(error);
const statusActionText: Record<StatusAction, string> = {publish: '发布', disable: '停用', archive: '归档'};

export function blankRule(): Partial<DetectionRule> {return {id: '', name: '', version: 0, status: 'draft', category: 'functional', severity: 'major', priority: 50, pinned: false, scope: {level: 'org', project_ids: [], url_patterns: [], path_globs: [], frameworks: []}, phases: ['EXPLORE', 'DIAGNOSE', 'VERIFY'], detection: {type: 'oracle', oracle: {kind: 'console_no_error'}}, fix_guidance: '', examples: {}, tags: [], owner: ''};}

// 编辑器状态：脏状态同步给外壳（切页确认），并在刷新 / 关闭标签前提示。
export function useRuleEditorState(refresh: () => Promise<void>, report: (error: unknown) => void, onDirty: (dirty: boolean) => void): RuleEditorState {
  const [draft, setDraft] = useState<Partial<DetectionRule> | null>(null), [busy, setBusy] = useState(false), [notice, setNotice] = useState('');
  const [dirty, setDirty] = useState(false), [failure, setFailure] = useState(''), [configText, setConfigText] = useState('');
  const pending = useRef(false), dirtyRef = useRef(false);
  dirtyRef.current = dirty || busy;
  useEffect(() => {onDirty(dirty || busy);}, [dirty, busy, onDirty]);
  useEffect(() => {
    const warn = (event: BeforeUnloadEvent) => {if (dirtyRef.current) {event.preventDefault(); event.returnValue = '';}};
    window.addEventListener('beforeunload', warn);
    return () => window.removeEventListener('beforeunload', warn);
  }, []);
  const updateDraft = (fields: Partial<DetectionRule>) => {setDraft(previous => previous ? {...previous, ...fields} : previous); setDirty(true); setNotice(''); setFailure('');};
  return {draft, setDraft, updateDraft, dirty, setDirty, busy, setBusy, notice, setNotice, failure, setFailure, configText, setConfigText, pending, dirtyRef, refresh, report};
}

function canReplace(editor: RuleEditorState) {return !editor.dirtyRef.current || window.confirm('规则尚未保存，确认放弃当前更改？');}

export function openRule(editor: RuleEditorState, rule: DetectionRule) {
  if (editor.pending.current || !canReplace(editor)) return;
  editor.setDraft(rule); editor.setDirty(false); editor.setConfigText(asJson(rule.detection)); editor.setNotice(''); editor.setFailure('');
}

export function newRule(editor: RuleEditorState) {
  if (editor.pending.current || !canReplace(editor)) return;
  const value = blankRule();
  editor.setDraft(value); editor.setDirty(true); editor.setConfigText(asJson(value.detection)); editor.setNotice(''); editor.setFailure('');
}

export function closeEditor(editor: RuleEditorState) {
  if (canReplace(editor)) {editor.setDraft(null); editor.setDirty(false); editor.setFailure('');}
}

export function changeConfigText(editor: RuleEditorState, text: string) {
  editor.setConfigText(text); editor.setDirty(true); editor.setFailure(''); editor.setNotice('');
}

// 切换检测类型时用该类型的示例配置覆盖 JSON，避免 type 与内容不一致。
export function changeDetectionType(editor: RuleEditorState, type: DetectionType) {
  const detection = {type, [type]: type === 'oracle' ? {kind: 'console_no_error'} : type === 'static' ? {regex: 'TODO', path_globs: ['**']} : {prompt: '检查页面是否符合预期，并引用命中规则。'}};
  editor.updateDraft({detection}); editor.setConfigText(asJson(detection));
}

// 串行执行写操作：pending 防重入，失败时在编辑器内显示并上报。
async function runExclusive(editor: RuleEditorState, task: () => Promise<void>) {
  editor.pending.current = true; editor.setBusy(true); editor.setFailure('');
  try {await task();}
  catch (error) {editor.setFailure(errorText(error)); editor.report(error);}
  finally {editor.pending.current = false; editor.setBusy(false);}
}

// 解析并校验检测配置 JSON：type 必须与所选检测类型一致。
function detectionFrom(configText: string, draft: Partial<DetectionRule>) {
  let detection: unknown;
  try {detection = JSON.parse(configText);} catch {throw new Error('检测配置必须是有效 JSON');}
  if (!detection || typeof detection !== 'object' || Array.isArray(detection) || !('type' in detection) || detection.type !== draft.detection?.type) throw new Error('检测配置的 type 必须与所选检测类型一致');
  const selectedType = draft.detection?.type;
  if (selectedType !== 'oracle' && selectedType !== 'static' && selectedType !== 'guided') throw new Error('检测类型无效');
  return {...draft.detection, ...detection, type: selectedType};
}

export async function saveDraft(editor: RuleEditorState, event: FormEvent) {
  event.preventDefault();
  const {draft} = editor;
  if (!draft || editor.pending.current) return;
  await runExclusive(editor, async () => {
    const detection = detectionFrom(editor.configText, draft);
    const saved = await saveRule({...draft, detection, id: draft.id?.trim() || undefined, name: draft.name?.trim(), expectedVersion: draft.version || undefined});
    editor.setDraft(saved); editor.setDirty(false); editor.setConfigText(asJson(saved.detection)); editor.setNotice(`已保存 v${saved.version}，当前状态：${statusLabels[saved.status]}`);
    await editor.refresh();
  });
}

export async function changeStatus(editor: RuleEditorState, action: StatusAction) {
  const {draft} = editor;
  if (!draft?.id || !draft.version || editor.pending.current) return;
  if (editor.dirty) {editor.setFailure('请先保存规则内容，再变更状态。'); return;}
  const ruleId = draft.id, ruleVersion = draft.version;
  await runExclusive(editor, async () => {
    const saved = await changeRuleStatus(ruleId, action, ruleVersion);
    editor.setDraft(saved); editor.setNotice(`规则已${statusActionText[action]}`);
    await editor.refresh();
  });
}

export async function removeDraft(editor: RuleEditorState) {
  const {draft} = editor;
  if (!draft?.id || !draft.version || editor.pending.current || !window.confirm('确认删除这条规则？已被 Run 引用的规则只能归档。')) return;
  const ruleId = draft.id;
  await runExclusive(editor, async () => {
    await deleteRule(ruleId);
    editor.setDraft(null); editor.setDirty(false); editor.setNotice('规则已删除。');
    await editor.refresh();
  });
}
