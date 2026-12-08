import {useEffect, useRef} from 'react';
import {RuleEditor} from './RuleEditor';
import {RuleHistory} from './RuleHistory';
import {RuleLibrary} from './RuleLibrary';
import {useRuleCatalog, useRuleDetails} from './useRuleCatalog';
import {newRule, openRule, useRuleEditorState} from './useRuleEditor';

interface Props {onDirty: (dirty: boolean) => void; report: (error: unknown) => void}

// 堆叠布局下编辑器位于目录下方：打开另一条规则或新建时，若编辑器不在视口内就滚动过去；并排布局下已可见则不动。
function useRevealEditor(editorKey: string) {
  const columnRef = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const column = columnRef.current;
    if (!editorKey || !column) return;
    const rect = column.getBoundingClientRect();
    if (rect.top > window.innerHeight || rect.bottom < 0) column.scrollIntoView({block: 'start'});
  }, [editorKey]);
  return columnRef;
}

// 统一规则管理：左侧规则目录，右侧编辑器与版本质量卡；页面容器够宽时并排，否则上下堆叠（见 rules.css）。
export function RulesPage({onDirty, report}: Props) {
  const catalog = useRuleCatalog(report);
  const editor = useRuleEditorState(catalog.refresh, report, onDirty);
  const {draft} = editor;
  const details = useRuleDetails(draft?.id, draft?.version, report);
  const insight = draft?.id ? catalog.insightMap.get(draft.id) : undefined;
  const editorColumnRef = useRevealEditor(draft ? draft.id || 'new-rule' : '');
  return <div className={'rules-workspace' + (draft ? ' has-editor' : '')}>
    <RuleLibrary catalog={catalog} selectedId={draft?.id} busy={editor.busy} notice={draft ? '' : editor.notice}
      onOpen={rule => openRule(editor, rule)} onNew={() => newRule(editor)} report={report}/>
    {draft && <div className="rules-editor-column" ref={editorColumnRef}>
      <RuleEditor editor={editor} draft={draft}/>
      {draft.id && !!draft.version && <RuleHistory details={details} insight={insight}/>}
    </div>}
  </div>;
}
