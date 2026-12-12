"""History validation, canonical tool names and request context budgeting."""
import copy
import json
from pydantic_core import to_json
from tracefix.model.prompts import canonical_context, serialize_request
from tracefix.model.tool_correction import is_rejection
from tracefix.runtime.contracts import digest
from tracefix.tools.core import ToolRegistry, ToolSpec
from tracefix.tools.browser import browser_action, native_browser_tools


def _history_batch(calls, results, registry, phase, restored):
    if not isinstance(calls, list) or not calls:
        raise ValueError('tool_calls 必须为非空数组')
    rejected = set()
    for result in results:
        if not isinstance(result, dict) or result.get('role') != 'tool':
            break
        if is_rejection(result.get('content')):
            call_id = result.get('tool_call_id')
            if not isinstance(call_id, str):
                raise ValueError('拒绝回执缺少工具调用 ID')
            rejected.add(call_id)
    pending, accepted = {}, []
    for call in calls:
        call_id = call.get('id') if isinstance(call, dict) else None
        if not isinstance(call_id, str) or not call_id.strip() or call_id in pending:
            raise ValueError('历史工具调用 ID 缺失或重复')
        function = call.get('function')
        if (call.get('type') != 'function' or not isinstance(function, dict)
                or not isinstance(function.get('name'), str) or not isinstance(function.get('arguments'), str)):
            raise ValueError('历史工具格式无效：' + call_id)
        pending[call_id] = (function['name'], None)
        if call_id not in rejected:
            accepted.append(call)
    if accepted:
        for call in registry.validate_batch(accepted, phase, restored, wire_names=True):
            pending[call.call_id] = (call.spec.wire_name, call.identity[1])
    return pending


class ModelProtocol:
    @staticmethod
    def audit_value(value):
        return json.loads(to_json(value, bytes_mode='base64', fallback=lambda item:
            vars(item) if hasattr(item, '__dict__') else str(item)))

    @staticmethod
    def message_history(messages):
        result = []
        for message in messages:
            if isinstance(message, dict) or not hasattr(message, 'parts'):
                result.append(copy.deepcopy(message))
                continue
            if getattr(message, 'kind', 'request') == 'response':
                item = {'role': 'assistant', 'content': None}
                for part in message.parts:
                    if part.part_kind == 'text':
                        item['content'] = (item['content'] or '') + part.content
                    elif part.part_kind == 'thinking':
                        item['reasoning_content'] = item.get('reasoning_content', '') + part.content
                    elif part.part_kind == 'tool-call':
                        arguments = part.args if isinstance(part.args, str) else json.dumps(part.args, ensure_ascii=False)
                        item.setdefault('tool_calls', []).append({'id': part.tool_call_id,
                            'type': 'function', 'function': {'name': part.tool_name, 'arguments': arguments}})
                result.append(item)
            else:
                for part in message.parts:
                    if part.part_kind in {'system-prompt', 'user-prompt'}:
                        content = part.content
                        if not isinstance(content, str):
                            import base64
                            content = [{'type': 'text', 'text': item} if isinstance(item, str)
                                else {'type': 'image_url', 'image_url': {'url': item.url
                                    if hasattr(item, 'url') else 'data:' + item.media_type
                                    + ';base64,' + base64.b64encode(item.data).decode()}}
                                for item in content]
                        result.append({'role': 'system' if part.part_kind == 'system-prompt' else 'user',
                                       'content': content})
                    elif part.part_kind in {'tool-return', 'retry-prompt'}:
                        raw_content = getattr(part, 'content', '')
                        content = raw_content if isinstance(raw_content, str) else json.dumps(
                            raw_content, ensure_ascii=False, default=str)
                        if getattr(part, 'tool_name', None):
                            result.append({'role': 'tool', 'tool_call_id': getattr(part, 'tool_call_id', ''),
                                           'name': part.tool_name, 'content': content})
                        else:
                            result.append({'role': 'user', 'content': content})
        return result

    @staticmethod
    def _native_tools(schema):
        return native_browser_tools(schema)

    @classmethod
    def browser_action(cls, name, arguments):
        return browser_action(name, arguments)

    @classmethod
    def _completed_history(cls, messages, native_tools, phase='DIAGNOSE'):
        if not isinstance(messages, list) or not messages:
            raise ValueError('messages 必须为非空数组')
        registry = native_tools if isinstance(native_tools, ToolRegistry) else ToolRegistry([
            ToolSpec(tool['function']['name'], tool['function'].get('description') or '历史工具',
                     tool['function']['parameters']) for tool in native_tools])
        completed = {}
        pending = {}
        for index, message in enumerate(messages):
            if not isinstance(message, dict):
                raise ValueError('历史消息必须为对象')
            role = message.get('role')
            if role == 'tool':
                call_id = message.get('tool_call_id')
                if not isinstance(call_id, str) or call_id not in pending:
                    raise ValueError('tool 消息缺少配对的 assistant tool_call')
                identity = pending.pop(call_id)
                if (not isinstance(message.get('content'), str)
                        or message.get('name', identity[0]) != identity[0]):
                    raise ValueError('tool 消息的 content/name 无效')
                if identity[1] is not None:
                    completed[call_id] = (identity, message['content'])
            else:
                if pending:
                    raise ValueError('assistant tool_calls 尚未收到完整工具结果')
                if role not in {'system', 'user', 'assistant'}:
                    raise ValueError('历史消息 role 无效')
                if message.get('tool_calls') is not None:
                    if role != 'assistant':
                        raise ValueError('只有 assistant 消息可以包含 tool_calls')
                    restored = {call_id: ((registry.get_wire(identity[0], phase).name, identity[1]), content)
                                for call_id, (identity, content) in completed.items()}
                    calls = message['tool_calls']
                    results = messages[index + 1:index + 1 + len(calls)] if isinstance(calls, list) else []
                    pending = _history_batch(calls, results, registry, phase, restored)
        if pending:
            raise ValueError('assistant tool_calls 缺少工具结果，不能自动重放')
        return completed

    @staticmethod
    def _wire_history(messages, registry, phase):
        history = copy.deepcopy(messages)
        if not isinstance(history, list):
            return history
        for message in history:
            if not isinstance(message, dict):
                continue
            functions = [call.get('function') for call in message.get('tool_calls', [])
                         if isinstance(call, dict)]
            if message.get('role') == 'tool' and 'name' in message:
                functions.append(message)
            for function in functions:
                if not isinstance(function, dict) or not isinstance(function.get('name'), str):
                    continue
                name = function['name']
                if registry.contains(name, phase):
                    function['name'] = registry.get(name, phase).wire_name
        return history

    @staticmethod
    def _payload_tokens(counter, payload):
        bounded = copy.deepcopy(payload)
        image_count = 0
        for message in bounded.get('messages', []):
            content = message.get('content') if isinstance(message, dict) else None
            if not isinstance(content, list):
                continue
            for part in content:
                if not isinstance(part, dict) or part.get('type') != 'image_url':
                    continue
                image_count += 1
                part['image_url'] = {'url': '[IMAGE]'}
        return counter.count(bounded) + image_count * 4096

    @staticmethod
    def _replace_context(messages, text):
        for message in messages:
            if message.get('role') != 'user':
                continue
            content = message.get('content')
            if isinstance(content, list):
                for part in content:
                    if isinstance(part, dict) and part.get('type') == 'text':
                        part['text'] = text
                        return
            else:
                message['content'] = text
                return

    @classmethod
    def _protocol_tokens(cls, payload, schema, counter):
        overhead = copy.deepcopy(payload)
        cls._replace_context(overhead['messages'], '')
        if schema is not str:
            overhead['response_json_schema'] = schema.model_json_schema()
        return cls._payload_tokens(counter, overhead)

    @classmethod
    def _fit_context(cls, payload, schema, context, assembler, *, assemble):
        """把上下文写入首条 user 消息；需要时按剩余预算组装。返回（组装结果, 模型可见上下文）。"""
        if not assemble:
            cls._replace_context(payload['messages'], serialize_request(schema, context))
            return None, canonical_context(context)
        extra_tokens = cls._protocol_tokens(payload, schema, assembler.counter)
        assembly = assembler.assemble(context, extra_tokens=extra_tokens)
        cls._replace_context(payload['messages'], serialize_request(schema, assembly.context))
        assembly = cls._correct_fit(payload, schema, context, assembler, assembly, extra_tokens)
        return assembly, canonical_context(assembly.context)

    @classmethod
    def _correct_fit(cls, payload, schema, context, assembler, assembly, extra_tokens):
        """计数器与序列化存在偏差时最多校正三次，只接受确实减少 token 的组装。"""
        from tracefix.knowledge.assembler import ContextWindowError

        counter = assembler.counter
        for _ in range(3):
            required = cls._payload_tokens(counter, payload)
            if required <= assembler.available:
                break
            adjusted_extra = extra_tokens + required - assembler.available
            try:
                adjusted = assembler.assemble(context, extra_tokens=adjusted_extra)
            except ContextWindowError:
                # 校正失败保留上一次组装结果，最终由请求总量检查决定是否暂停。
                break
            proposal = copy.deepcopy(payload)
            cls._replace_context(proposal['messages'], serialize_request(schema, adjusted.context))
            if cls._payload_tokens(counter, proposal) >= required:
                break
            payload['messages'] = proposal['messages']
            assembly, extra_tokens = adjusted, adjusted_extra
        return assembly

    @classmethod
    def _request_manifest(cls, payload, schema, context, assembler, assembly, tokens_before):
        counter = assembler.counter
        required = cls._payload_tokens(counter, payload)
        if assembly is not None:
            manifest = copy.deepcopy(assembly.manifest)
        else:
            manifest = {'version': 'tracefix/context/1', 'counter': counter.name,
                        'exact_tokenizer': counter.exact, 'context_window': assembler.context_window,
                        'input_limit': assembler.available, 'tokens_before': tokens_before,
                        'tokens_after': required, 'context_hash': digest(context),
                        'blocks': [], 'workset': {}}
        manifest.update(request_tokens=required,
                        protocol_tokens=cls._protocol_tokens(payload, schema, counter),
                        image_tokens_reserved=sum(4096 for message in payload['messages']
                            if isinstance(message.get('content'), list) for part in message['content']
                            if isinstance(part, dict) and part.get('type') == 'image_url'))
        return manifest
