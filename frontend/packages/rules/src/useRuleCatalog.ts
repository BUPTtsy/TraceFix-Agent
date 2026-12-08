import {useCallback, useEffect, useMemo, useRef, useState} from 'react';
import {DetectionRule, loadRuleFindings, loadRuleInsights, loadRulePreview, loadRules, loadRuleVersions, RuleInsight, RuleVersion} from '@tracefix/api-client';

// 规则目录：按搜索词与状态读取规则和命中指标；refreshVersion 丢弃过期响应，卸载后不再写状态。
export function useRuleCatalog(report: (error: unknown) => void) {
  const [rules, setRules] = useState<DetectionRule[]>([]), [query, setQuery] = useState(''), [status, setStatus] = useState('');
  const [insights, setInsights] = useState<RuleInsight[]>([]);
  const refreshVersion = useRef(0);
  useEffect(() => () => {refreshVersion.current += 1;}, []);
  const refresh = useCallback(async () => {
    const version = ++refreshVersion.current;
    const [items, metrics] = await Promise.all([loadRules('', {status, q: query, includeArchived: status === 'archived'}), loadRuleInsights()]);
    if (version === refreshVersion.current) {setRules(items); setInsights(metrics);}
  }, [query, status]);
  useEffect(() => {refresh().catch(report);}, [refresh, report]);
  const insightMap = useMemo(() => new Map(insights.map(item => [item.rule_id || '', item])), [insights]);
  return {rules, query, setQuery, status, setStatus, insightMap, refresh};
}

export type RuleCatalog = ReturnType<typeof useRuleCatalog>;

// 已保存规则的版本历史、最近命中与注入预览；规则或版本切换时先清空再读取。
export function useRuleDetails(ruleId: string | undefined, ruleVersion: number | undefined, report: (error: unknown) => void) {
  const [versions, setVersions] = useState<RuleVersion[]>([]), [findings, setFindings] = useState<Array<Record<string, unknown>>>([]);
  const [prompt, setPrompt] = useState(''), [previewItems, setPreviewItems] = useState<Array<Record<string, unknown>>>([]);
  useEffect(() => {
    let active = true;
    setVersions([]); setFindings([]); setPrompt(''); setPreviewItems([]);
    if (ruleId && ruleVersion) {
      Promise.all([loadRuleVersions(ruleId), loadRuleFindings(ruleId), loadRulePreview(ruleId)])
        .then(([history, records, preview]) => {
          if (active) {setVersions(history); setFindings(records); setPrompt(preview.prompt); setPreviewItems(preview.items);}
        }).catch(error => {if (active) report(error);});
    }
    return () => {active = false;};
  }, [ruleId, ruleVersion, report]);
  return {versions, findings, prompt, previewItems};
}

export type RuleDetails = ReturnType<typeof useRuleDetails>;
