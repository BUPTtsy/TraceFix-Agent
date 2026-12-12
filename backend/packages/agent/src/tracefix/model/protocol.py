"""Request auditing and strict wire validation around the framework provider."""
import asyncio
import copy
import inspect
import json
import os
from uuid import uuid4

import httpx
from httpx._decoders import SUPPORTED_DECODERS

from tracefix.model.contracts import ModelError, ModelOutputError
from tracefix.model.history import ModelProtocol
from tracefix.model.prompts import serialize_request, system_instructions
from tracefix.model.streaming import CompletionStream
from tracefix.model.tool_correction import (EMPTY_ARGUMENTS, MISSING_TOOL_NAME, check_call,
                                            classify_calls, correction_limit, missing_name)


async def resolve(value):
    return await value if inspect.isawaitable(value) else value


def causes(error):
    pending, seen = [error], set()
    while pending:
        current = pending.pop()
        if id(current) in seen:
            continue
        seen.add(id(current))
        yield current
        pending.extend(getattr(current, 'exceptions', ()))
        linked = current.__cause__ or current.__context__
        if linked is not None:
            pending.append(linked)


def merge_usage(target, source):
    for key, value in source.items():
        if type(value) is int:
            target[key] = target.get(key, 0) + value
        elif isinstance(value, dict):
            merge_usage(target.setdefault(key, {}), value)
        else:
            target[key] = copy.deepcopy(value)


class RequestBoundary:
    def __init__(self, gateway, schema, context, registry, phase, options):
        self.gateway, self.schema, self.context = gateway, schema, context
        self.registry, self.phase, self.options = registry, phase, options
        self.logical_id = uuid4().hex
        self.request_count = 0
        self.tool_round = sum(1 for message in options.get('initial_history', ())
            if isinstance(message, dict) and message.get('role') == 'assistant' and message.get('tool_calls'))
        self.exchange = None
        self.requests, self.responses, self.tool_records = [], [], []
        self.completed = {}
        self.correction_limit = correction_limit()
        self.correction_round = 0
        self.call_names, self.rejections = {}, {}
        self.result_refs = copy.deepcopy(options.get('tool_result_refs') or {})
        self.usage = {}
        self.raw_usage = []
        self.active_stream = None
        self.last_body = {}
        self.last_history = []
        self.reported_errors = set()
        self.assembler = options.get('context_assembler')
        if self.assembler is None:
            from tracefix.knowledge.assembler import ContextAssembler, TokenCounter
            counter = TokenCounter(encoder=lambda text: len(text.encode('utf-8')),
                                   name='utf8_upper_bound')
            counter.exact = False
            try:
                self.assembler = ContextAssembler(
                    context_window=int(os.getenv('TRACEFIX_CONTEXT_WINDOW', '131072')),
                    output_tokens=gateway.max_output_tokens, counter=counter)
            except (TypeError, ValueError) as error:
                raise ModelError('模型上下文预算配置无效', category='configuration',
                                 details={'error': str(error)}) from error

    async def callback(self, name, *arguments):
        function = self.options.get(name)
        return await resolve(function(*arguments)) if function else None

    async def before(self, request):
        payload = json.loads(request.content)
        payload['stream'] = self.gateway.stream
        preserve = self.options.get('preserve_resumed_request') and self.request_count == 0
        provider = self.options.get('context_provider')
        if provider and not preserve:
            self.context = await resolve(provider())
        if self.schema is not str and not preserve:
            system = system_instructions(self.schema, self.context,
                agent_instructions=self.options.get('agent_instructions'))
            if any(spec.name.startswith('agent.') for spec in self.registry.specs):
                from tracefix.workers.prompt_policy import SUPERVISOR_DELEGATION_POLICY
                policy = SUPERVISOR_DELEGATION_POLICY
                for spec in self.registry.specs:
                    policy = policy.replace(spec.name, spec.wire_name)
                system += '\n<supervisor_tool_protocol>\n' + policy + '\n</supervisor_tool_protocol>'
            systems = [message for message in payload['messages'] if message['role'] == 'system']
            if systems:
                systems[0]['content'] = system
            else:
                payload['messages'].insert(0, {'role': 'system', 'content': system})
            self.gateway._replace_context(payload['messages'], serialize_request(self.schema, self.context))
        if self.gateway.vision_model and any(isinstance(message.get('content'), list)
                and any(part.get('type') == 'image_url' for part in message['content'])
                for message in payload['messages']):
            payload['model'] = self.gateway.vision_model
        assistants = [message for message in self.options.get('initial_history', ())
                      if isinstance(message, dict) and message.get('role') == 'assistant']
        for raw in self.responses:
            assistants.extend(choice.get('message', {}) for choice in raw.get('choices', ())
                              if isinstance(choice, dict))
        for message in payload['messages']:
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
        for message in payload['messages']:
            for call in message.get('tool_calls', ()):
                tool_names[call['id']] = call['function']['name']
            if message.get('role') == 'tool' and message.get('tool_call_id') in tool_names:
                message.setdefault('name', tool_names[message['tool_call_id']])
        self.last_history = copy.deepcopy(payload['messages'])
        preserve_context = preserve or (self.options.get('context_assembler') is None
            and self.gateway._payload_tokens(self.assembler.counter, payload) <= self.assembler.available)
        manifest, compacted = self.gateway._budget_payload(payload, self.schema,
            self.context, self.assembler, self.result_refs,
            self.registry.contains('context.expand', self.phase), preserve=preserve_context)
        await self.callback('on_context', manifest, compacted)
        if manifest['request_tokens'] > self.assembler.available:
            from tracefix.knowledge.assembler import ContextWindowError
            raise ContextWindowError(manifest['request_tokens'], self.assembler.available,
                                     ['system', 'schema', 'tools', 'tool_history'])
        self.request_count += 1
        record = {'url': str(request.url), 'headers': {'Authorization': '[REDACTED]'},
                  'json': copy.deepcopy(payload), 'logical_exchange_id': self.logical_id,
                  'attempt': self.request_count, 'tool_round': self.tool_round,
                  'context_manifest': copy.deepcopy(manifest),
                  'unprojected_messages': self.last_history,
                  'tool_result_refs': copy.deepcopy(self.result_refs)}
        self.requests.append(record)
        self.exchange = await self.callback('on_attempt', payload['model'], record, self.request_count)
        content = json.dumps(payload, ensure_ascii=False).encode()
        request._content = content
        request.stream = httpx.ByteStream(content)
        request.headers['content-length'] = str(len(content))

    async def received(self, response):
        if response.is_success and json.loads(response.request.content).get('stream'):
            if 'text/event-stream' not in response.headers.get('content-type', '').lower():
                raise await self.fail('stream_incomplete', '模型流 Content-Type 无效',
                                     status='UNKNOWN_OPERATION')
            stream = AuditedStream(response.stream, copy.copy(response), self, provider_frames=True)
            response.headers = copy.deepcopy(response.headers)
            response.headers.pop('content-encoding', None)
            response.headers.pop('content-length', None)
            response.stream = stream
            self.active_stream = stream
        else:
            await response.aread()
            try:
                body = response.json()
            except ValueError:
                body = {'raw_text': response.text}
            await self.finish_response(response, body, validate=response.is_success)
            if response.is_success and self.rejections:
                self.normalize_response(response, body)
            if not response.is_success:
                category = ('authentication' if response.status_code in {401, 403}
                            else 'rate_limit' if response.status_code == 429
                            else 'service_unavailable' if response.status_code >= 500
                            else 'http_error')
                raise await self.fail(category, f'模型请求失败：HTTP {response.status_code}',
                                     http_status=response.status_code)

    @staticmethod
    def normalize_response(response, body):
        normalized = copy.deepcopy(body)
        for call in normalized['choices'][0]['message']['tool_calls']:
            function = call['function']
            if missing_name(function):
                function['name'] = MISSING_TOOL_NAME
            if not isinstance(function.get('arguments'), str):
                function['arguments'] = EMPTY_ARGUMENTS
        if normalized != body:
            response._content = json.dumps(normalized).encode()

    async def finish_response(self, response, body, *, complete=True, validate=True):
        self.last_body = body
        self.responses.append(copy.deepcopy(body))
        usage = body.get('usage') if isinstance(body, dict) else None
        if isinstance(usage, dict):
            usage = copy.deepcopy(usage)
            if 'total_tokens' not in usage and all(type(usage.get(key)) is int
                                                   for key in ('prompt_tokens', 'completion_tokens')):
                usage['total_tokens'] = usage['prompt_tokens'] + usage['completion_tokens']
            if type(usage.get('total_tokens')) is int and usage['total_tokens'] >= 0:
                self.raw_usage.append(usage)
                merge_usage(self.usage, usage)
                await self.callback('on_usage', usage)
        await self.callback('on_response', self.exchange, {
            'http_status': response.status_code, 'headers': dict(response.headers),
            'body': copy.deepcopy(body), 'stream_incomplete': not complete,
            'billing_status': 'known' if isinstance(usage, dict) and usage in self.raw_usage else 'unknown',
            'logical_exchange_id': self.logical_id, 'attempt': self.request_count,
            'tool_round': self.tool_round, 'messages': copy.deepcopy(self.last_history)})
        if not complete or not validate:
            return
        calls = await self.validate_response(body)
        if not calls:
            return
        outputs, mixed, runtime = await self.prepare_calls(calls)
        for call in calls:
            try:
                receipt = check_call(self, call, outputs, mixed)
            except ValueError as error:
                raise await self.fail('tool_protocol', str(error), error) from error
            if receipt:
                await self.record_rejection(call, receipt)
        await self.finish_calls(runtime)

    async def validate_response(self, body):
        self.call_names, self.rejections = {}, {}
        if not isinstance(body, dict):
            raise await self.fail('malformed_response', '模型响应必须为对象')
        choices = body.get('choices')
        if not isinstance(choices, list) or len(choices) != 1:
            raise await self.fail('malformed_response', '模型响应必须包含一个完整 choice')
        choice = choices[0]
        if not isinstance(choice, dict):
            raise await self.fail('malformed_response', '模型 choice 必须为对象')
        message = choice.get('message')
        if not isinstance(message, dict):
            raise await self.fail('malformed_response', '模型响应缺少完整消息')
        if message.get('content') is not None and not isinstance(message['content'], str):
            raise await self.fail('malformed_response', '模型消息正文必须为字符串')
        calls = message.get('tool_calls')
        if calls:
            if choice.get('finish_reason') != 'tool_calls' or not isinstance(calls, list):
                raise await self.fail('tool_protocol', '工具响应缺少成功终止原因或调用数组')
            return calls
        elif choice.get('finish_reason') != 'stop' or message.get('refusal'):
            raise await self.fail('incomplete_output', '模型响应未正常结束',
                                  finish_reason=choice.get('finish_reason'))
        elif self.schema is str and not (message.get('content') or '').strip():
            raise await self.fail('output_validation', '对话模型未返回正文')

    async def prepare_calls(self, calls):
        try:
            self.call_names, outputs, mixed = classify_calls(self, calls)
        except ValueError as error:
            raise await self.fail('tool_protocol', str(error), error)
        runtime = any(name not in outputs for name in self.call_names.values())
        if runtime and self.tool_round >= self.gateway.max_tool_rounds:
            raise await self.fail('tool_protocol', '模型工具轮次已达到上限',
                                  reason='max_tool_rounds', max_tool_rounds=self.gateway.max_tool_rounds)
        return outputs, mixed, runtime

    async def record_rejection(self, call, receipt):
        call_id = call['id']
        self.rejections[call_id] = receipt
        record = {'tool_call_id': call_id, 'tool_name': receipt['name'],
                  'arguments': copy.deepcopy(call['function'].get('arguments')),
                  'reused': False, 'error': receipt['error'], 'result': receipt}
        self.tool_records.append(record)
        await self.callback('emit', 'tool.error', record)

    async def finish_calls(self, runtime):
        self.correction_round = self.correction_round + 1 if self.rejections else 0
        if self.correction_round > self.correction_limit:
            raise await self.fail('tool_protocol', '连续工具纠错次数已超过上限',
                                  last_tool_error=next(reversed(self.rejections.values())),
                                  correction_round=self.correction_round)
        if runtime or self.rejections:
            self.tool_round += 1

    async def rejection_content(self, call_id):
        receipt = self.rejections[call_id]
        content = json.dumps(receipt, ensure_ascii=False)
        message = {'role': 'tool', 'tool_call_id': call_id, 'name': self.call_names[call_id], 'content': content}
        try:
            metadata = await self.callback('on_tool_result', self.exchange, {
                'message': message, 'tool_call_id': call_id, 'receipt': copy.deepcopy(receipt),
                'reused': False, 'logical_exchange_id': self.logical_id, 'tool_round': self.tool_round})
        except Exception as error:
            raise await self.fail('event_callback', '工具拒绝回执持久化失败：' + call_id, error,
                                  tool_call_id=call_id) from error
        if isinstance(metadata, dict):
            self.result_refs[call_id] = metadata
        return content

    async def fail(self, category, message, cause=None, *, status='FAILED', **details):
        selected = next((error for error in causes(cause)
                         if getattr(error, 'status', None) == 'UNKNOWN_OPERATION'), cause) if cause else None
        inherited = dict(getattr(selected, 'details', {}) or {})
        status = getattr(selected, 'status', status)
        raw = {**inherited, **details, 'category': category, 'status': status,
               'operation_status': status, 'message': message, 'retryable': False, 'will_retry': False,
               'requires_manual_review': status == 'UNKNOWN_OPERATION',
               'logical_exchange_id': self.logical_id, 'attempt': self.request_count,
               'tool_round': self.tool_round, 'message_history': copy.deepcopy(self.last_history),
               'tool_results': copy.deepcopy(self.tool_records),
               'usage': copy.deepcopy(self.usage), 'raw_usage': copy.deepcopy(self.raw_usage)}
        if cause is not None:
            raw['cause_type'] = type(cause).__name__
            raw['cause_message'] = str(cause)
        if 'request_status' not in raw:
            raw['request_status'] = 'response_received' if self.responses else 'unknown'
        raw['billing_status'] = 'known' if self.raw_usage else 'unknown'
        error_type = ModelOutputError if category in {'output_validation', 'tool_protocol'} else ModelError
        error = error_type(message, category=category, status=status, details=raw)
        await self.report(error)
        return error

    async def report(self, error):
        if id(error) not in self.reported_errors:
            self.reported_errors.add(id(error))
            try:
                await self.callback('on_error', self.exchange, ModelProtocol.audit_value({
                    **error.details, 'message_history': self.last_history,
                    'tool_results': self.tool_records}))
            except Exception as callback_error:
                error.details['audit_callback_error'] = str(callback_error)


class AuditedStream(httpx.AsyncByteStream):
    def __init__(self, source, response, boundary, *, provider_frames=False):
        self.source, self.response, self.boundary = source, response, boundary
        self.iterator = source.__aiter__()
        self.deltas = []
        self.frames = [] if provider_frames else None
        self.deferred = set()
        self.completion = CompletionStream(on_delta=self.deltas.append,
                                           on_frame=self.provider_frame if provider_frames else None)
        self.content_decoder = None
        self.finished = False
        self.closed = False
        self.failure = None

    def provider_frame(self, chunk):
        for choice in chunk['choices']:
            delta = choice['delta']
            fragments = delta.get('tool_calls') or []
            for fragment in fragments:
                index = fragment['index']
                if missing_name(self.completion.tool_calls[index]['function']):
                    self.deferred.add(index)
            if self.deferred and fragments:
                delta['tool_calls'] = [part for part in fragments if part['index'] not in self.deferred]
            if self.deferred and choice.get('finish_reason'):
                delta['tool_calls'] = (delta.get('tool_calls') or []) + list(self.deferred_calls())
        self.frames.append(b'data: ' + json.dumps(chunk).encode() + b'\n\n')

    def deferred_calls(self):
        for index in sorted(self.deferred):
            call = copy.deepcopy(self.completion.tool_calls[index])
            if missing_name(call['function']):
                call['function']['name'] = MISSING_TOOL_NAME
            yield dict(call, index=index)
        self.deferred.clear()

    async def __aiter__(self):
        try:
            async for chunk in self.iterator:
                await self.feed(self.decoder().decode(chunk))
                if self.frames is None:
                    yield chunk
                elif self.frames:
                    yield b''.join(self.frames)
                    self.frames.clear()
            await self.finalize()
            if self.frames is not None:
                yield b''.join(self.frames) + b'data: [DONE]\n\n'
        except asyncio.CancelledError as error:
            self.failure = error
            await self.boundary.finish_response(self.response, self.completion.result(),
                                                complete=False, validate=False)
            raise
        except Exception as error:
            self.failure = error
            if isinstance(error, ModelError):
                raise
            await self.boundary.finish_response(self.response, self.completion.result(),
                                                complete=False, validate=False)
            raise await self.boundary.fail('stream_incomplete', '模型流未完整结束，响应未完成',
                                          error, status='UNKNOWN_OPERATION') from error

    def decoder(self):
        if self.content_decoder is None:
            encodings = self.response.headers.get_list('content-encoding', split_commas=True)
            if any(encoding.strip().lower() not in SUPPORTED_DECODERS for encoding in encodings):
                raise httpx.DecodingError('模型响应使用不支持的 Content-Encoding')
            decoding_response = httpx.Response(200, headers=self.response.headers, stream=httpx.ByteStream(b''))
            self.content_decoder = decoding_response._get_content_decoder()
        return self.content_decoder

    async def feed(self, chunk):
        self.completion.feed(chunk)
        for delta in self.deltas:
            await self.boundary.callback('on_delta', self.boundary.exchange, delta)
        self.deltas.clear()

    async def finalize(self):
        if not self.finished:
            await self.feed(self.decoder().flush())
            self.finished = True
            body = self.completion.finish()
            await self.boundary.finish_response(self.response, body)

    async def aclose(self):
        if not self.closed:
            self.closed = True
            try:
                if not self.finished and self.failure is None:
                    async for chunk in self.iterator:
                        await self.feed(self.decoder().decode(chunk))
                    await self.finalize()
            except asyncio.CancelledError as error:
                self.failure = error
                await self.boundary.finish_response(self.response, self.completion.result(),
                                                    complete=False, validate=False)
                raise
            except ModelError:
                raise
            except Exception as error:
                self.failure = error
                await self.boundary.finish_response(self.response, self.completion.result(),
                                                    complete=False, validate=False)
                raise await self.boundary.fail('stream_incomplete', '模型流未完整结束，响应未完成',
                    error, status='UNKNOWN_OPERATION') from error
            finally:
                await self.source.aclose()


def create_http_client(boundary):
    return httpx.AsyncClient(timeout=boundary.gateway.timeout, follow_redirects=False,
        transport=BoundaryTransport(httpx.AsyncHTTPTransport(retries=0), boundary),
        event_hooks={'request': [boundary.before], 'response': [boundary.received]})


class BoundaryTransport(httpx.AsyncBaseTransport):
    def __init__(self, transport, boundary):
        self.transport, self.boundary = transport, boundary

    async def handle_async_request(self, request):
        try:
            return await self.transport.handle_async_request(request)
        except asyncio.CancelledError:
            raise
        except httpx.HTTPError as error:
            safe = isinstance(error, (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout))
            raise await self.boundary.fail('network' if safe else 'stream_interrupted',
                '模型网络请求失败：' + type(error).__name__, error,
                status='WAITING_NETWORK' if safe else 'UNKNOWN_OPERATION',
                request_status='not_sent' if safe else 'unknown') from error

    async def aclose(self):
        await self.transport.aclose()
