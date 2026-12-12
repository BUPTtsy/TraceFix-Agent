"""请求消息排列：冻结前缀、追加上下文更新、达到阈值时选择性压缩工具历史。

由 RequestBoundary 继承；依赖其 gateway、schema、context、registry、phase、options、
assembler、compaction、timeline、result_refs、logical_id 与 callback。
"""
from __future__ import annotations

import copy

from tracefix.model.compaction import compaction_cut, summarize_history
from tracefix.model.prompts import (canonical_context, serialize_context_update, serialize_request,
                                    system_instructions)
from tracefix.model.timeline import RequestTimeline


class RequestArrangement:
    def _system_text(self):
        system = system_instructions(self.schema, self.context,
            agent_instructions=self.options.get('agent_instructions'))
        if any(spec.name.startswith('agent.') for spec in self.registry.specs):
            from tracefix.workers.prompt_policy import SUPERVISOR_DELEGATION_POLICY
            policy = SUPERVISOR_DELEGATION_POLICY
            for spec in self.registry.specs:
                policy = policy.replace(spec.name, spec.wire_name)
            system += '\n<supervisor_tool_protocol>\n' + policy + '\n</supervisor_tool_protocol>'
        return system

    def _restore_assistant_fields(self, messages):
        """恢复供应商返回的 reasoning 字段，并为 tool 消息补齐工具名。"""
        assistants = [message for message in self.options.get('initial_history', ())
                      if isinstance(message, dict) and message.get('role') == 'assistant']
        for raw in self.responses:
            assistants.extend(choice.get('message', {}) for choice in raw.get('choices', ())
                              if isinstance(choice, dict))
        for message in messages:
            if message.get('role') != 'assistant':
                continue
            ids = {call['id'] for call in message.get('tool_calls', [])}
            for assistant in reversed(assistants):
                raw_ids = {call['id'] for call in assistant.get('tool_calls', [])}
                if (ids and ids == raw_ids) or (not ids and message.get('content')
                        and message.get('content') == assistant.get('content')):
                    for field in ('reasoning', 'reasoning_content'):
                        if field in assistant:
                            message[field] = copy.deepcopy(assistant[field])
                    if ids:
                        message['content'] = copy.deepcopy(assistant.get('content'))
                    break
        tool_names = {}
        for message in messages:
            for call in message.get('tool_calls', ()):
                tool_names[call['id']] = call['function']['name']
            if message.get('role') == 'tool' and message.get('tool_call_id') in tool_names:
                message.setdefault('name', tool_names[message['tool_call_id']])

    def _tokens(self, payload):
        return self.gateway._payload_tokens(self.assembler.counter, payload)

    def _fresh_head(self, head):
        """按最新上下文重建 system 与首条上下文消息；只在建立前缀或压缩时调用。"""
        head = copy.deepcopy(head)
        system = self._system_text()
        systems = [message for message in head if message['role'] == 'system']
        if systems:
            systems[0]['content'] = system
        else:
            head.insert(0, {'role': 'system', 'content': system})
        return head

    def _fit_prefix(self, payload):
        """写入最新上下文；未显式配置组装器且整体不超窗时保留原始上下文。"""
        self.gateway._replace_context(payload['messages'], serialize_request(self.schema, self.context))
        assemble = (self.options.get('context_assembler') is not None
                    or self._tokens(payload) > self.assembler.available)
        return self.gateway._fit_context(payload, self.schema, self.context, self.assembler,
                                         assemble=assemble)

    def _establish_prefix(self, payload, head, tail, preserve):
        if self.schema is str or preserve:
            view = None if self.schema is str else canonical_context(self.context)
            self.timeline.establish(head, view)
            return None
        head = self._fresh_head(head)
        payload['messages'] = head + copy.deepcopy(tail)
        assembly, view = self._fit_prefix(payload)
        self.timeline.establish(payload['messages'][:len(head)], view)
        return assembly

    def _append_context_update(self, payload, tail):
        """前缀不变；上下文变化作为一条“上下文更新”消息追加到末尾。"""
        if self.schema is str:
            return None, None
        probe = {**payload, 'messages': self.timeline.render(tail)}
        assembly, view = self._fit_prefix(probe)
        previous = self.timeline.view or {}
        changed = {key: value for key, value in view.items()
                   if key not in previous or previous[key] != value}
        removed = sorted(key for key in previous if key not in view)
        if not changed and not removed:
            return assembly, None
        message = {'role': 'user', 'content': serialize_context_update(changed, removed)}
        self.timeline.append_update(len(tail), message, view)
        return assembly, {'changed': sorted(changed), 'removed': removed}

    async def _arrange_messages(self, payload, preserve):
        """按缓存友好的顺序排列消息；达到压缩阈值或上下文放不下时先压缩，仍超窗才暂停。"""
        from tracefix.knowledge.assembler import ContextWindowError

        tokens_before = self._tokens(payload)
        head, tail = RequestTimeline.split(payload['messages'])
        update, pending_error = None, None
        try:
            if self.timeline.established:
                assembly, update = self._append_context_update(payload, tail)
            else:
                assembly = self._establish_prefix(payload, head, tail, preserve)
        except ContextWindowError as error:
            assembly, pending_error = None, error
        if self.timeline.established:
            payload['messages'] = self.timeline.render(tail)
        compaction = None
        # 恢复中断请求的首次发送必须与审计记录一致：不压缩、不重建前缀；之后的请求按常规规则压缩。
        if not preserve and (pending_error or
                             self._tokens(payload) >= self.compaction.threshold * self.assembler.available):
            compaction = await self._compact(payload, head, tail)
        if pending_error and compaction is None:
            raise pending_error
        if compaction is not None:
            assembly = compaction.pop('assembly')
        self.last_history = self.timeline.render(tail, summarized=False)
        manifest = self.gateway._request_manifest(payload, self.schema, self.context, self.assembler,
                                                  assembly, tokens_before)
        if update:
            manifest['context_update'] = update
        if compaction is not None:
            manifest['history_compaction'] = compaction
        return manifest, bool(assembly and assembly.compacted)

    def _compacted_candidate(self, payload, head, tail, cut):
        summary_text, removed = summarize_history(tail[:cut], self.registry, self.phase, self.result_refs)
        summary = {'role': 'user', 'content': summary_text}
        fresh_head = copy.deepcopy(head) if self.schema is str else self._fresh_head(head)
        candidate = {**payload, 'messages': fresh_head + [summary] + copy.deepcopy(tail[cut:])}
        assembly, view = None, None
        if self.schema is not str and any(message.get('role') == 'user' for message in fresh_head):
            assembly, view = self._fit_prefix(candidate)
        return {'head': candidate['messages'][:len(fresh_head)], 'summary': summary, 'cut': cut,
                'removed': removed, 'assembly': assembly, 'view': view, 'tokens': self._tokens(candidate)}

    def _compaction_plan(self, payload, head, tail):
        """从保留 K 轮开始逐步减少保留轮数，返回第一个放得下的方案；都放不下时返回最激进的方案。"""
        from tracefix.knowledge.assembler import ContextWindowError

        plan, last_error = None, None
        for keep in range(self.compaction.keep_rounds, 0, -1):
            cut = compaction_cut(tail, keep)
            if cut is None or cut <= self.timeline.cut:
                continue
            try:
                plan = {**self._compacted_candidate(payload, head, tail, cut), 'keep': keep}
            except ContextWindowError as error:
                last_error = error
                continue
            if plan['tokens'] <= self.assembler.available:
                return plan
        if plan is None and last_error is not None:
            raise last_error
        return plan

    async def _compact(self, payload, head, tail):
        history_before = (self.timeline.render(tail, summarized=False) if self.timeline.established
                          else copy.deepcopy(payload['messages']))
        tokens_before = self._tokens(payload)
        plan = self._compaction_plan(payload, head, tail)
        if plan is None:
            return None
        self.timeline.establish(plan['head'], plan['view'], summary=plan['summary'], cut=plan['cut'])
        payload['messages'] = self.timeline.render(tail)
        tokens_after = self._tokens(payload)
        record = {'messages': history_before, 'summary': plan['summary']['content'],
                  'tokens_before': tokens_before, 'tokens_after': tokens_after,
                  'removed_tool_call_ids': plan['removed'], 'kept_rounds': plan['keep'],
                  'logical_exchange_id': self.logical_id}
        refs = await self.callback('on_compaction', record) or {}
        return {'assembly': plan['assembly'], 'tokens_before': tokens_before, 'tokens_after': tokens_after,
                'removed_tool_call_ids': plan['removed'], 'kept_rounds': plan['keep'],
                'summary_ref': refs.get('summary_ref'), 'history_ref': refs.get('history_ref')}
