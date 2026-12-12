import json
import os
from difflib import get_close_matches

from pydantic import ValidationError

from tracefix.model.contracts import ModelError
from tracefix.storage.artifacts import sanitize
from tracefix.tools.core import ToolProtocolError, input_error_summary

CORRECTION_SETTING = 'TRACEFIX_TOOL_CORRECTION_ROUNDS'
DEFAULT_CORRECTIONS = 3
SUGGESTION_LIMIT = 3
NAME_LIMIT = 128


def correction_limit():
    configured = os.getenv(CORRECTION_SETTING, str(DEFAULT_CORRECTIONS))
    try:
        limit = int(configured)
        if limit < 0:
            raise ValueError('纠错次数不能为负数')
        return limit
    except ValueError as error:
        raise ModelError(f'{CORRECTION_SETTING} 必须为非负整数', category='configuration',
                         details={'setting': CORRECTION_SETTING, 'value': sanitize(configured)}) from error


def rejection(name, category, message, hint):
    return {'name': sanitize(name)[:NAME_LIMIT], 'is_error': True, 'executed': False,
            'error': {'type': 'ToolCallRejected', 'category': category,
                      'message': sanitize(message), 'hint': hint}}


def check_call(boundary, call, output_names):
    function = call['function']
    name, arguments = function['name'], function.get('arguments')
    registry, phase = boundary.registry, boundary.phase
    if name not in output_names and not registry.contains_wire(name, phase):
        candidates = sorted({spec.wire_name for spec in registry.visible(phase)} | output_names)
        closest = get_close_matches(name[:NAME_LIMIT], candidates, n=SUGGESTION_LIMIT, cutoff=0)
        known = boundary.options.get('source_registry') or registry
        category = 'tool_unavailable' if known.contains(name) or registry.contains(name) else 'unknown_tool'
        available = '可选：' + '、'.join(closest) if closest else '本轮没有可用工具'
        return rejection(name, category, '当前阶段不可用。' + available, '请使用本轮提供的工具名或直接回答。')
    if not isinstance(arguments, str):
        return rejection(name, 'invalid_json', '$: arguments 必须是 JSON 字符串', '请序列化为 JSON 对象。')
    try:
        if name == 'final_result' and name in output_names:
            boundary.schema.model_validate(json.loads(arguments))
        else:
            validated, = registry.validate_batch([call], phase, wire_names=True)
            if call['id'] in boundary.completed and boundary.completed[call['id']][0] != validated.identity:
                raise ValueError('tool_call_id 不可复用于不同参数：' + call['id'])
    except (ToolProtocolError, ValidationError, json.JSONDecodeError) as error:
        if isinstance(error, json.JSONDecodeError) or isinstance(error.__cause__, json.JSONDecodeError):
            return rejection(name, 'invalid_json', '$: arguments 不是有效 JSON', '请修正 JSON 对象语法。')
        summary = str(error) if isinstance(error, ToolProtocolError) else input_error_summary(error)
        return rejection(name, 'invalid_schema', summary, '请按字段要求修正参数后重试。')


def classify_calls(boundary, calls):
    outputs = set(boundary.options.get('framework_output_tool_names') or ())
    submissions = outputs | {spec.wire_name for spec in boundary.registry.visible(boundary.phase)
                             if spec.submission}
    names = {}
    for call in calls:
        function = call.get('function') if isinstance(call, dict) else None
        call_id = call.get('id') if isinstance(call, dict) else None
        if (not isinstance(call_id, str) or not call_id.strip() or call_id in names
                or call.get('type') != 'function' or not isinstance(function, dict)):
            raise ToolProtocolError('工具调用 ID 或格式无效')
        name = function.get('name')
        if not isinstance(name, str) or not name.strip():
            name = '<missing>'
        elif boundary.registry.contains(name, boundary.phase):
            name = boundary.registry.get(name, boundary.phase).wire_name
        names[call_id] = function['name'] = name
    return names, outputs, len(calls) > 1 and not submissions.isdisjoint(names.values())
