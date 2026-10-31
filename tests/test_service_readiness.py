import json
from contextlib import contextmanager

import pytest

from tracefix.runtime.contracts import digest
from tracefix.service.readiness import probe


@pytest.fixture
def deployment(monkeypatch):
    import psycopg
    from tracefix.execution import agent_runner
    from tracefix.agents.claude_sdk_config import SDK_VERSION, CLI_VERSION

    for name in list(__import__('os').environ):
        if name.startswith('TRACEFIX_'):
            monkeypatch.delenv(name)
    settings = {'TRACEFIX_API_KEY': 'private-model-key', 'TRACEFIX_BASE_URL': 'https://model.invalid',
        'TRACEFIX_TEXT_MODEL': 'model-1', 'TRACEFIX_DATABASE_URL': 'postgresql://private-user:private-password@db/test',
        'TRACEFIX_CLAUDE_BASE_URL': 'https://model.invalid', 'TRACEFIX_CLAUDE_MODEL': 'coder-1',
        'TRACEFIX_SDK_WORKER_IMAGE': 'sha256:' + 'a' * 64,
        'TRACEFIX_SDK_NETWORK': 'sdk-egress', 'TRACEFIX_SDK_EGRESS_PROXY': 'http://proxy:3128',
        'TRACEFIX_CONTEXT7_ENABLED': 'false'}
    for name, value in settings.items():
        monkeypatch.setenv(name, value)
    from tracefix.agents.claude_sdk_config import load_claude_sdk_config
    config = load_claude_sdk_config()
    calls = []

    class Cursor:
        def execute(self, sql):
            calls.append(('sql', sql))
        def fetchone(self):
            return (1,)

    class Connection:
        @contextmanager
        def cursor(self):
            yield Cursor()

    @contextmanager
    def connect(dsn, **options):
        calls.append(('postgres', dsn, options))
        yield Connection()

    async def docker(*args, **kwargs):
        calls.append(('docker', args))
        if args[0] == 'info':
            return 'linux\n'
        if args[0] == 'compose':
            return '2.0.0'
        if args[:2] == ('network', 'inspect'):
            return json.dumps([{'Internal': True, 'Labels': {'tracefix.egress.enforced': 'true',
                'tracefix.egress.policy': digest(json.dumps(sorted(config.egress_allowlist)).encode())}}])
        if args[:2] == ('image', 'inspect'):
            return json.dumps([{'Id': config.worker_image, 'Config': {'Labels': {
                'tracefix.sdk.version': SDK_VERSION, 'tracefix.cli.version': CLI_VERSION}}}])
        raise AssertionError('readiness must not mutate Docker')

    class Process:
        returncode = 0
        async def wait(self):
            return 0

    async def spawn(*args, **kwargs):
        calls.append(('spawn', args))
        assert args[0] == 'node' and 'require.resolve' in args[2]
        return Process()

    monkeypatch.setattr(psycopg, 'connect', connect)
    monkeypatch.setattr(agent_runner, '_run_docker', docker)
    monkeypatch.setattr('asyncio.create_subprocess_exec', spawn)
    return calls


async def test_readiness_checks_read_only_dependencies_without_starting_a_run(deployment):
    checks = await probe()
    assert len(checks) == 7 and all(item == {'ready': True, 'code': 'OK'} for item in checks.values())
    assert ('sql', 'SELECT 1') in deployment
    connection = next(call for call in deployment if call[0] == 'postgres')
    assert connection[2]['connect_timeout'] == 2
    assert 'default_transaction_read_only=on' in connection[2]['options']
    assert {call[1][0] for call in deployment if call[0] == 'docker'} == {'info', 'compose', 'network', 'image'}
    assert 'private-' not in json.dumps(checks)


async def test_unavailable_database_is_independent_and_does_not_leak_credentials(deployment, monkeypatch):
    def fail(*args, **kwargs):
        raise RuntimeError('postgresql://private-user:private-password@db/test')
    monkeypatch.setattr('psycopg.connect', fail)
    checks = await probe()
    assert checks['postgres'] == {'ready': False, 'code': 'POSTGRES_UNAVAILABLE'}
    assert checks['sdk_worker']['ready'] is True
    assert 'private-' not in json.dumps(checks)


@pytest.mark.parametrize('setting', ['TRACEFIX_API_KEY', 'TRACEFIX_SDK_WORKER_IMAGE'])
async def test_missing_configuration_cannot_report_ready(deployment, monkeypatch, setting):
    monkeypatch.delenv(setting)
    checks = await probe()
    assert not checks['model_config' if setting == 'TRACEFIX_API_KEY' else 'sdk_config']['ready']
    assert not checks['sdk_worker']['ready']


async def test_worker_network_policy_is_checked_by_actual_preflight(deployment, monkeypatch):
    from tracefix.execution import agent_runner
    original = agent_runner._run_docker

    async def docker(*args, **kwargs):
        if args[:2] == ('network', 'inspect'):
            return json.dumps([{'Internal': False, 'Labels': {}}])
        return await original(*args, **kwargs)

    monkeypatch.setattr(agent_runner, '_run_docker', docker)
    checks = await probe()
    assert checks['docker']['ready'] is True
    assert checks['sdk_worker'] == {'ready': False, 'code': 'SDK_WORKER_UNAVAILABLE'}


async def test_docker_timeout_is_bounded(deployment, monkeypatch):
    from tracefix.execution import agent_runner

    async def docker(*args, **kwargs):
        raise TimeoutError()

    monkeypatch.setattr(agent_runner, '_run_docker', docker)
    checks = await probe()
    assert checks['docker'] == {'ready': False, 'code': 'CHECK_TIMEOUT'}
    assert checks['sdk_worker']['ready'] is False
