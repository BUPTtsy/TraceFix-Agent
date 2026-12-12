"""请求消息排列：冻结前缀、追加上下文更新、达到阈值时选择性压缩工具历史。

由 RequestBoundary 继承；依赖其 gateway、schema、context、registry、phase、options、
assembler、compaction、timeline、result_refs、logical_id 与 callback。
"""
from __future__ import annotations

import copy

from tracefix.model.compaction import (compaction_cut, summarize_history, user_message_text,
                                       user_messages_to_archive)
from tracefix.model.prompts import (canonical_context, serialize_context_update, serialize_request,
                                    system_instructions)
from tracefix.model.timeline import RequestTimeline
from tracefix.runtime.contracts import digest

USER_ARCHIVE_CALLBACK = 'on_user_message_archive'
USER_WINDOW_REASON = 'user_messages_fill_window'
USER_WINDOW_BLOCK = 'user_messages'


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

    def _real_user(self, message):
        return message.get('role') == 'user' and not self.timeline.is_runtime_message(message)

    async def _archive_user_messages(self, removed, newer_user_follows):
        """被截断的更早用户消息原文先写入 artifact，摘要中引用其 ref；未配置存档端口时引用完整历史存档。"""
        if not self.options.get(USER_ARCHIVE_CALLBACK):
            return {}
        refs = {}
        for text in user_messages_to_archive(removed, runtime_digests=frozenset(self.timeline.runtime_digests),
                                             newer_user_follows=newer_user_follows):
            ref = await self.callback(USER_ARCHIVE_CALLBACK, text)
            if not isinstance(ref, str) or not ref.strip():
                raise RuntimeError(f'用户消息原文存档未返回有效引用（logical_exchange_id={self.logical_id}）')
            refs[digest(text)] = ref
        return refs

    async def _compacted_candidate(self, payload, head, tail, cut):
        newer_user_follows = any(self._real_user(message) for message in tail[cut:])
        refs = await self._archive_user_messages(tail[:cut], newer_user_follows)
        history = summarize_history(tail[:cut], self.registry, self.phase, self.result_refs,
                                    runtime_digests=frozenset(self.timeline.runtime_digests),
                                    user_message_refs=refs, newer_user_follows=newer_user_follows)
        summary, removed = {'role': 'user', 'content': history.text}, history.removed_call_ids
        fresh_head = copy.deepcopy(head) if self.schema is str else self._fresh_head(head)
        candidate = {**payload, 'messages': fresh_head + [summary] + copy.deepcopy(tail[cut:])}
        assembly, view = None, None
        if self.schema is not str and any(message.get('role') == 'user' for message in fresh_head):
            assembly, view = self._fit_prefix(candidate)
        return {'head': candidate['messages'][:len(fresh_head)], 'summary': summary, 'cut': cut,
                'removed': removed, 'assembly': assembly, 'view': view, 'tokens': self._tokens(candidate),
                'user_section': history.user_section}

    async def _compaction_plan(self, payload, head, tail):
        """从保留 K 轮开始逐步减少保留轮数，返回第一个放得下的方案；都放不下时返回最激进的方案。"""
        from tracefix.knowledge.assembler import ContextWindowError

        plan, last_error = None, None
        for keep in range(self.compaction.keep_rounds, 0, -1):
            cut = compaction_cut(tail, keep)
            if cut is None or cut <= self.timeline.cut:
                continue
            try:
                plan = {**await self._compacted_candidate(payload, head, tail, cut), 'keep': keep}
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
        plan = await self._compaction_plan(payload, head, tail)
        if plan is None:
            return None
        self.timeline.establish(plan['head'], plan['view'], summary=plan['summary'], cut=plan['cut'])
        self.summary_user_section = plan['user_section']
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

    def _user_message_tokens(self, payload):
        """请求中真实用户消息的 token：保留区内的用户消息加摘要中的用户消息区块；返回（合计, 最近一条）。"""
        counter = self.assembler.counter
        head_size = len(RequestTimeline.split(payload['messages'])[0])
        summary = self.timeline.summary
        total = latest = 0
        for message in payload['messages'][head_size:]:
            if summary is not None and message == summary:
                total += counter.count(self.summary_user_section) if self.summary_user_section else 0
            elif self._real_user(message):
                latest = counter.count(user_message_text(message.get('content')))
                total += latest
        return total, latest

    def explain_window_error(self, error, payload):
        """超窗错误补充用户消息占用；去掉用户消息后其余内容放得下时，标明是用户消息占满窗口。"""
        user_tokens, latest_tokens = self._user_message_tokens(payload)
        request_tokens = self._tokens(payload)
        available = self.assembler.available
        error.details.update(user_message_tokens=user_tokens, latest_user_message_tokens=latest_tokens,
                             request_tokens=request_tokens)
        if user_tokens and request_tokens - user_tokens <= available:
            error.details['reason'] = USER_WINDOW_REASON
            error.details['protected_blocks'] = [*error.details.get('protected_blocks', ()), USER_WINDOW_BLOCK]
            error.details['message'] = (f'用户消息占满上下文窗口：用户消息共 {user_tokens} token（最近一条 '
                                        f'{latest_tokens} token），可用 {available} token；请精简用户消息后恢复。')
        return error
