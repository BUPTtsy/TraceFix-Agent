"""超长工具结果落盘为可分页文件、索引内容与读取通道。"""
import json

import pytest
from pydantic import Field

from tracefix.execution.repository import safe_index_files
from tracefix.execution.workspace import Workspace, commit_workspace
from tracefix.knowledge.workset import expand_reference
from tracefix.runtime.contracts import Contract, PatchProposal, Phase, digest
from tracefix.runtime.smoke import make_engine
from tracefix.storage.artifacts import Artifacts
from tracefix.tools.browser import bound_browser_result
from tracefix.tools.core import ToolPipeline, ToolRegistry, ToolSpec
from tracefix.tools.handlers import build_runtime_tools
from tracefix.tools.result_files import RESULT_PAGE_LINES


class Input(Contract):
    value: str = Field(min_length=1)


class ExpandInput(Contract):
    ref: str
    offset: int = 1
    limit: int = 100
    max_chars: int = 4000


def spec(name='code.read', **kwargs):
    return ToolSpec(name, '读取授权资料', Input, phases=frozenset({Phase.DIAGNOSE}), **kwargs)


def file_store():
    files = {}

    def store_text(text):
        ref = f'{len(files) + 1:04d}_工具结果文件.txt'
        files[ref] = text
        return ref
    return files, store_text


def pipeline_for(handler, *, limit=300, with_reader=True):
    specs = [spec(output_limit_tokens=limit)]
    handlers = {'code.read': handler}
    if with_reader:
        specs.append(ToolSpec('context.expand', '展开结果文件', ExpandInput,
                              phases=frozenset({Phase.DIAGNOSE})))
        handlers['context.expand'] = lambda arguments, call_id: {}
    saved, (files, store_text) = [], file_store()
    pipeline = ToolPipeline(ToolRegistry(specs), handlers, Phase.DIAGNOSE,
                            store_artifact=lambda value: saved.append(value) or 'full.json',
                            store_result_file=store_text)
    return pipeline, saved, files


async def test_oversized_json_result_is_written_as_multiline_file_with_index():
    payload = {'items': [{'id': index, 'name': f'组件{index}'} for index in range(200)]}

    async def handler(arguments, call_id):
        return payload

    pipeline, saved, files = pipeline_for(handler)
    result = await pipeline.execute('code.read', {'value': 'x'}, 'large-json')
    index = result.result['result_file']
    text = files[index['ref']]
    assert result.truncated is True and result.artifact_ref == 'full.json'
    assert saved[0]['result'] == payload
    assert len(text.splitlines()) > 200 and '"name": "组件199"' in text
    assert index['tool'] == 'code.read'
    assert index['bytes'] == len(text.encode('utf-8'))
    assert index['lines'] == len(text.splitlines())
    assert index['content_hash'] == digest(text)
    assert index['read_with'] == {'tool': 'ContextExpand', 'arguments': {
        'ref': index['ref'], 'channel': 'text', 'offset': 1, 'limit': RESULT_PAGE_LINES, 'max_chars': index['read_with']['arguments']['max_chars']}}
    assert 'offset' in index['paging'] and 'limit' in index['paging']
    assert pipeline.count_tokens(result.to_content()) <= 300
    assert '"summary"' not in result.to_content()


async def test_command_output_keeps_raw_lines_and_tail_preview_keeps_failed_assertion():
    output = '\n'.join(f'step {index} ok' for index in range(400)) + '\nAssertionError: expected checked'

    async def handler(arguments, call_id):
        return {'passed': False, 'exit_code': 1, 'output': output}

    pipeline, _, files = pipeline_for(handler, limit=400)
    result = await pipeline.execute('code.read', {'value': 'x'}, 'failed-command')
    index = result.result['result_file']
    lines = files[index['ref']].splitlines()
    assert 'step 250 ok' in lines
    assert lines[-1] == 'AssertionError: expected checked'
    assert index['preview']['tail'][-1] == 'AssertionError: expected checked'
    assert len(index['preview']['head']) + len(index['preview']['tail']) < 20
    assert index['preview']['omitted_lines'] > 0


async def test_index_without_registered_reader_does_not_offer_unavailable_tool():
    async def handler(arguments, call_id):
        return {'body': 'x' * 5000}

    pipeline, _, _ = pipeline_for(handler, with_reader=False)
    result = await pipeline.execute('code.read', {'value': 'x'}, 'no-reader')
    assert result.result['result_file']['read_with'] is None


async def test_oversized_result_requires_result_file_store():
    async def handler(arguments, call_id):
        return {'body': 'x' * 5000}

    pipeline = ToolPipeline(ToolRegistry([spec(output_limit_tokens=200)]), {'code.read': handler},
                            Phase.DIAGNOSE, store_artifact=lambda value: 'full.json')
    with pytest.raises(RuntimeError, match='结果文件'):
        await pipeline.execute('code.read', {'value': 'x'}, 'missing-store')


def test_paged_reading_reports_offset_limit_and_last_page(tmp_path):
    artifacts = Artifacts(tmp_path / 'artifacts')
    text = '\n'.join(f'line {index}' for index in range(1, 251))
    ref = artifacts.put('scope', 'run', text, 'txt', label='工具结果文件')
    first = expand_reference(artifacts, 'scope', 'run', ref, start=1, max_lines=100)
    assert first['span'] == {'start': 1, 'end': 100}
    assert first['next_offset'] == 101 and first['remaining'] == 150
    assert first['text'].splitlines()[-1] == 'line 100'
    last = expand_reference(artifacts, 'scope', 'run', ref, start=201, max_lines=100)
    assert last['span'] == {'start': 201, 'end': 250}
    assert last['remaining'] == 0 and last['next_offset'] is None
    assert last['text'].splitlines()[-1] == 'line 250'


def test_char_bounded_page_ends_on_whole_line_and_continues(tmp_path):
    artifacts = Artifacts(tmp_path / 'artifacts')
    text = '\n'.join(f'{index:03d} ' + 'x' * 95 for index in range(1, 51))
    ref = artifacts.put('scope', 'run', text, 'txt', label='工具结果文件')
    page = expand_reference(artifacts, 'scope', 'run', ref, start=1, max_lines=50, max_chars=1000)
    assert page['coverage'] == 'range_truncated'
    assert page['text'].splitlines()[-1] == text.splitlines()[page['span']['end'] - 1]
    assert page['next_offset'] == page['span']['end'] + 1
    following = expand_reference(artifacts, 'scope', 'run', ref, start=page['next_offset'],
                                 max_lines=50, max_chars=1000)
    assert following['text'].startswith(f"{page['next_offset']:03d} ")


def test_single_line_json_artifact_is_paged_as_pretty_lines(tmp_path):
    artifacts = Artifacts(tmp_path / 'artifacts')
    ref = artifacts.put('scope', 'run', [{'id': index} for index in range(100)])
    page = expand_reference(artifacts, 'scope', 'run', ref, start=1, max_lines=20)
    assert page['span'] == {'start': 1, 'end': 20} and page['remaining'] > 0
    assert len(page['text'].splitlines()) == 20


def test_bounded_browser_result_moves_observation_into_file_and_keeps_status():
    files, store_text = file_store()
    stored = []
    snapshot = '\n'.join(f'- button "Action {index}"' for index in range(2000))
    result = {'isError': True, 'executed': True, 'observation_ref': 'obs-2',
              'error': {'type': 'ActionBusinessFailure', 'category': 'business_assertion',
                        'executed': True, 'check': 'postconditions', 'message': 'checkbox unchecked'},
              'business_outcome': {'status': 'failed', 'passed': False, 'check': 'postconditions'},
              'observation': {'snapshot': snapshot, 'url': 'http://app'}}

    async def run():
        return await bound_browser_result(result, tool_name='browser.click', call_id='click-1',
            store_artifact=lambda value: stored.append(value) or 'full.json',
            store_result_file=store_text, reader_wire_name='ContextExpand')

    import asyncio
    bounded = asyncio.run(run())
    assert {key: bounded[key] for key in ('isError', 'executed', 'observation_ref',
                                          'error', 'business_outcome')} == {
        key: result[key] for key in ('isError', 'executed', 'observation_ref', 'error', 'business_outcome')}
    assert 'observation' not in bounded and bounded['artifact_ref'] == 'full.json'
    index = bounded['result_file']
    assert '- button "Action 1999"' in files[index['ref']].splitlines()
    assert index['read_with']['tool'] == 'ContextExpand'
    assert stored[0]['observation']['snapshot'] == snapshot


def test_small_browser_result_is_unchanged():
    result = {'executed': True, 'observation_ref': 'obs', 'observation': {'snapshot': '- heading "ok"'}}

    async def run():
        return await bound_browser_result(result, tool_name='browser.snapshot', call_id='s',
            store_artifact=lambda value: pytest.fail('小结果不落盘'),
            store_result_file=lambda text: pytest.fail('小结果不落盘'), reader_wire_name=None)

    import asyncio
    assert asyncio.run(run()) == result


@pytest.fixture
def engine_with_large_file(tmp_path):
    engine, state = make_engine(tmp_path / 'run')
    project = engine.scopes.projects[state.scope_id]
    project.allowed_files = ['src/**']
    content = '\n'.join(f'export const value{index} = {index};' for index in range(1500)) + '\n'
    (project.root / 'src' / 'big.ts').write_text(content, encoding='utf-8', newline='')
    safe_index_files(project.root, ['src/big.ts'])
    commit_workspace(project.root, 'result file fixture')
    context = engine.scopes.context(state.scope_id)
    workspace, source = Workspace.export(engine.scopes, context, 'HEAD', tmp_path / 'ws')
    engine.workspace, engine.source, engine.context = workspace, source, context
    engine.browser.workspace = engine.model.workspace = workspace
    state.source_manifest = digest(source)
    state.repo_snapshot_ref = engine.artifacts.put(state.scope_id, state.run_id, source)
    state.mode, state.phase = 'repair', Phase.DIAGNOSE
    engine.store.save(state)
    return engine, state


async def test_runtime_read_result_file_is_readable_with_context_expand(engine_with_large_file):
    engine, state = engine_with_large_file
    runtime = build_runtime_tools(engine, state, PatchProposal)
    pipeline = runtime.pipeline(**engine.tool_result_stores(state))
    path = str(engine.workspace.root / 'src' / 'big.ts')
    result = await pipeline.execute('Read', {'file_path': path}, 'big-read')
    index = result.result['result_file']
    assert result.truncated and index['read_with']['tool'] == 'ContextExpand'
    stored_path = engine.artifacts.root / state.scope_id / state.run_id / index['ref']
    assert stored_path.is_file()
    assert not stored_path.resolve().is_relative_to(engine.workspace.root.resolve())
    first = await pipeline.execute('context.expand', index['read_with']['arguments'], 'page-1')
    assert first.is_error is False and first.truncated is False
    assert 'export const value0 = 0;' in first.result['text']
    second_arguments = {**index['read_with']['arguments'], 'offset': first.result['next_offset']}
    second = await pipeline.execute('context.expand', second_arguments, 'page-2')
    assert second.result['span']['start'] == first.result['next_offset']


SECRET_VALUE = 'hunter2-secret-value'


async def test_result_file_and_preview_redact_secrets_like_audit_archive():
    output = '\n'.join(f'step {index} ok' for index in range(300)) + f'\npassword={SECRET_VALUE}'

    async def handler(arguments, call_id):
        return {'config': {'password': SECRET_VALUE}, 'output': output}

    pipeline, _, files = pipeline_for(handler)
    result = await pipeline.execute('code.read', {'value': 'x'}, 'secret-result')
    text = files[result.result['result_file']['ref']]
    assert SECRET_VALUE not in text and SECRET_VALUE not in result.to_content()
    assert text.count('[REDACTED]') == 2
    assert result.result['result_file']['content_hash'] == digest(text)


TOKEN_STYLE_KEYS = ('token', 'Token', 'id_token', 'auth_token', 'session_token', 'bearer', 'private_key',
                    'client_secret', 'api_token', 'x-auth-token', 'X_API_KEY', 'secret_key', 'credentials')


@pytest.mark.parametrize('key', TOKEN_STYLE_KEYS)
def test_shared_redact_masks_token_style_keys(key):
    from tracefix.storage.artifacts import redact
    assert redact({key: SECRET_VALUE, 'nested': [{key: {'value': SECRET_VALUE}}]}) == {
        key: '[REDACTED]', 'nested': [{key: '[REDACTED]'}]}


def test_shared_redact_keeps_token_counts_and_operation_owner_readable():
    from tracefix.storage.artifacts import redact
    value = {'tokens': 5, 'total_tokens': 8, 'max_tokens': 3, 'tokens_before': 9,
             'owner_token': 'operation-owner-1', 'output_limit_tokens': 4000}
    assert redact(value) == value


async def test_token_field_never_reaches_result_file_or_audit_archive(tmp_path):
    artifacts = Artifacts(tmp_path / 'artifacts')
    output = '\n'.join(f'step {index} ok' for index in range(300))

    async def handler(arguments, call_id):
        return {'auth': {'token': SECRET_VALUE, 'id_token': SECRET_VALUE}, 'output': output}

    specs = [spec(output_limit_tokens=300)]
    pipeline = ToolPipeline(ToolRegistry(specs), {'code.read': handler}, Phase.DIAGNOSE,
        store_artifact=lambda value: artifacts.put('scope', 'run', value, label='工具完整结果'),
        store_result_file=lambda text: artifacts.put('scope', 'run', text, 'txt', label='工具结果文件'))
    result = await pipeline.execute('code.read', {'value': 'x'}, 'token-result')
    for ref in (result.artifact_ref, result.result['result_file']['ref']):
        assert SECRET_VALUE not in artifacts.read('scope', 'run', ref).decode('utf-8')
    assert SECRET_VALUE not in result.to_content()


async def test_browser_result_file_redacts_secrets():
    files, store_text = file_store()
    snapshot = '\n'.join(f'- textbox "field {index}"' for index in range(2000)) + f'\ntoken: {SECRET_VALUE}'
    result = {'executed': True, 'observation_ref': 'obs', 'observation': {
        'snapshot': snapshot, 'headers': {'authorization': 'Bearer ' + SECRET_VALUE}}}
    bounded = await bound_browser_result(result, tool_name='browser.snapshot', call_id='secret',
        store_artifact=lambda value: 'full.json', store_result_file=store_text, reader_wire_name=None)
    text = files[bounded['result_file']['ref']]
    assert SECRET_VALUE not in text and SECRET_VALUE not in json.dumps(bounded, ensure_ascii=False)


FAILED_LINE = 'AssertionError: expected checkbox to be checked'


async def test_oversized_failure_keeps_status_and_failure_lines_in_index():
    output = '\n'.join([*(f'step {index} ok' for index in range(400)), FAILED_LINE,
                        *(f'cleanup {index} done' for index in range(40))])

    async def handler(arguments, call_id):
        return {'passed': False, 'exit_code': 1, 'output': output, 'cwd': '/workspace'}

    pipeline, _, _ = pipeline_for(handler, limit=400)
    result = await pipeline.execute('code.read', {'value': 'x'}, 'failed-command')
    index = result.result['result_file']
    assert index['status'] == {'passed': False, 'exit_code': 1}
    assert index['failed'] is True
    assert FAILED_LINE in index['failure_lines']
    assert pipeline.count_tokens(result.to_content()) <= 400


async def test_successful_oversized_result_has_no_failure_marker():
    async def handler(arguments, call_id):
        return {'passed': True, 'exit_code': 0, 'output': '\n'.join(f'ok {index}' for index in range(400))}

    pipeline, _, _ = pipeline_for(handler)
    index = (await pipeline.execute('code.read', {'value': 'x'}, 'ok-command')).result['result_file']
    assert index['status'] == {'passed': True, 'exit_code': 0}
    assert 'failed' not in index and 'failure_lines' not in index


def read_all_pages(artifacts, ref, *, max_chars):
    pages, cursor = [], {'start': 1, 'char_offset': 0}
    while cursor is not None:
        page = expand_reference(artifacts, 'scope', 'run', ref, max_lines=100, max_chars=max_chars, **cursor)
        pages.append(page)
        cursor = None if page['next_offset'] is None else {
            'start': page['next_offset'], 'char_offset': page['next_char_offset']}
        assert len(pages) < 100, '分页必须前进'
    return pages


def test_long_line_is_continued_by_char_cursor_until_the_end(tmp_path):
    artifacts = Artifacts(tmp_path / 'artifacts')
    long_line = ''.join(f'{index:04d}' for index in range(250))
    text = '\n'.join(['head', long_line, 'tail'])
    ref = artifacts.put('scope', 'run', text, 'txt', label='工具结果文件')
    pages = read_all_pages(artifacts, ref, max_chars=100)
    assert all(len(page['text']) <= 100 for page in pages)
    assert all(page['remaining'] > 0 for page in pages[:-1]) and pages[-1]['remaining'] == 0
    second = pages[1]
    assert second['span'] == {'start': 2, 'end': 2} and second['next_offset'] == 2
    assert second['next_char_offset'] == 100 and second['text'] == long_line[:100]
    rebuilt = pages[0]['text'] + '\n' + ''.join(page['text'] for page in pages[1:-1]) + '\n' + pages[-1]['text']
    assert rebuilt == text


@pytest.mark.parametrize('kind', ['txt', 'json'])
def test_returned_hash_is_accepted_when_passed_back(tmp_path, kind):
    artifacts = Artifacts(tmp_path / 'artifacts')
    value = '\n'.join(f'line {index}' for index in range(10)) if kind == 'txt' else {'snapshot': 'a\nb\nc\nd'}
    ref = artifacts.put('scope', 'run', value, kind, label='工具结果文件')
    first = expand_reference(artifacts, 'scope', 'run', ref, max_lines=2)
    again = expand_reference(artifacts, 'scope', 'run', ref, start=first['next_offset'],
                             max_lines=2, expected_hash=first['content_hash'])
    assert again['content_hash'] == first['content_hash']


@pytest.mark.parametrize('start', [0, -1])
def test_non_positive_offset_is_rejected(tmp_path, start):
    artifacts = Artifacts(tmp_path / 'artifacts')
    ref = artifacts.put('scope', 'run', 'a\nb', 'txt', label='工具结果文件')
    with pytest.raises(ValueError, match='展开行范围无效'):
        expand_reference(artifacts, 'scope', 'run', ref, start=start)


def test_offset_past_end_reports_total_lines(tmp_path):
    artifacts = Artifacts(tmp_path / 'artifacts')
    ref = artifacts.put('scope', 'run', 'a\nb\nc', 'txt', label='工具结果文件')
    with pytest.raises(ValueError, match='共 3 行'):
        expand_reference(artifacts, 'scope', 'run', ref, start=4)
    with pytest.raises(ValueError, match='字符游标'):
        expand_reference(artifacts, 'scope', 'run', ref, start=3, char_offset=5)


def test_last_page_ends_exactly_at_final_line(tmp_path):
    artifacts = Artifacts(tmp_path / 'artifacts')
    ref = artifacts.put('scope', 'run', 'a\nb\nc', 'txt', label='工具结果文件')
    last = expand_reference(artifacts, 'scope', 'run', ref, start=3, max_lines=100)
    assert last['text'] == 'c' and last['span'] == {'start': 3, 'end': 3}
    assert last['remaining'] == 0 and last['next_offset'] is None and last['next_char_offset'] is None


async def test_result_file_index_hash_is_accepted_by_runtime_reader(engine_with_large_file):
    engine, state = engine_with_large_file
    pipeline = build_runtime_tools(engine, state, PatchProposal).pipeline(**engine.tool_result_stores(state))
    path = str(engine.workspace.root / 'src' / 'big.ts')
    index = (await pipeline.execute('Read', {'file_path': path}, 'big-read')).result['result_file']
    page = await pipeline.execute('context.expand', {**index['read_with']['arguments'],
                                                     'expected_hash': index['content_hash']}, 'hashed-page')
    assert page.is_error is False and page.result['content_hash'] == index['content_hash']


@pytest.mark.parametrize('patch_at_write', [None, 'patch-at-write'])
async def test_result_file_is_bound_to_run_version(engine_with_large_file, patch_at_write):
    engine, state = engine_with_large_file
    state.patch_hash = patch_at_write
    pipeline = build_runtime_tools(engine, state, PatchProposal).pipeline(**engine.tool_result_stores(state))
    path = str(engine.workspace.root / 'src' / 'big.ts')
    index = (await pipeline.execute('Read', {'file_path': path}, 'big-read')).result['result_file']
    state.patch_hash = 'patch-after-result-was-written'
    stale = await build_runtime_tools(engine, state, PatchProposal).pipeline(
        **engine.tool_result_stores(state)).execute('context.expand', index['read_with']['arguments'], 'stale')
    assert stale.is_error is True
    assert 'patch_hash' in stale.error['message'] and '重新执行' in stale.error['message']


@pytest.mark.parametrize(('written', 'current'), [
    ('patch-a', None), ('patch-a', 'patch-b'), (None, 'patch-b')])
async def test_result_file_binding_is_compared_in_both_directions(engine_with_large_file, written, current):
    engine, state = engine_with_large_file
    state.patch_hash = written
    pipeline = build_runtime_tools(engine, state, PatchProposal).pipeline(**engine.tool_result_stores(state))
    path = str(engine.workspace.root / 'src' / 'big.ts')
    index = (await pipeline.execute('Read', {'file_path': path}, 'big-read')).result['result_file']
    state.patch_hash = current
    stale = await build_runtime_tools(engine, state, PatchProposal).pipeline(
        **engine.tool_result_stores(state)).execute('context.expand', index['read_with']['arguments'], 'stale')
    assert stale.is_error is True and 'patch_hash' in stale.error['message']


@pytest.mark.parametrize('field', ['scope_id', 'source_manifest', 'patch_hash', 'environment_digest',
                                   'test_spec_hash'])
@pytest.mark.parametrize('direction', ['set_to_unset', 'unset_to_set', 'changed'])
def test_every_binding_field_is_strictly_checked(tmp_path, field, direction):
    from tracefix.tools.result_files import RESULT_BINDING_FIELDS, versioned_result_file
    from types import SimpleNamespace
    artifacts = Artifacts(tmp_path / 'artifacts')
    written = {name: f'{name}-v1' for name in RESULT_BINDING_FIELDS}
    current = dict(written)
    if direction == 'set_to_unset':
        current[field] = None
    elif direction == 'unset_to_set':
        written[field] = None
    else:
        current[field] = f'{field}-v2'
    ref = artifacts.put('scope', 'run', versioned_result_file('line 1\nline 2', SimpleNamespace(**written)))
    with pytest.raises(ValueError, match=field):
        expand_reference(artifacts, 'scope', 'run', ref, channel='text', binding=current)
    assert expand_reference(artifacts, 'scope', 'run', ref, channel='text',
                            binding={**written})['text'] == 'line 1\nline 2'


def test_failure_detection_is_iterative_for_deeply_nested_results():
    from tracefix.tools.result_files import failed_result
    nested = {'exit_code': 2}
    for depth in range(3000):
        nested = {'level': depth, 'children': [nested]}
    assert failed_result(nested) is True
    assert failed_result({'children': [{'ok': True}], 'items': [[{'passed': True}]]}) is False


def test_multiline_sections_keep_document_order():
    from tracefix.tools.result_files import render_result_file
    text = render_result_file({'b': 'b1\nb2', 'a': [{'x': 'x1\nx2'}, 'plain'], 'c': {'d': 'd1\nd2'}})
    headers = [line for line in text.splitlines() if line.startswith('## ')]
    assert headers == ['## result', '## result.b', '## result.a[0].x', '## result.c.d']
    assert '<见下方分节 result.a[0].x，共 2 行>' in text and '"plain"' in text
