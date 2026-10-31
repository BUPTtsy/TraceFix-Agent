"""只读服务前置检查；不启动 Run、容器或模型请求。"""
from __future__ import annotations

import asyncio
import importlib
import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlsplit


async def probe():
    checks = {}

    async def check(name, code, operation):
        try:
            await asyncio.wait_for(operation(), timeout=3)
            checks[name] = {'ready': True, 'code': 'OK'}
        except TimeoutError:
            checks[name] = {'ready': False, 'code': 'CHECK_TIMEOUT'}
        except Exception:
            # 部署异常可能含 DSN、密钥、代理地址或本地路径，公开探针只返回固定原因码。
            checks[name] = {'ready': False, 'code': code}

    async def runtime():
        if sys.version_info[:2] != (3, 12):
            raise RuntimeError('unsupported Python')
        for name in ('tracefix.service.run', 'claude_agent_sdk', 'mcp', 'psycopg'):
            importlib.import_module(name)

    await check('python_runtime', 'PYTHON_RUNTIME_UNAVAILABLE', runtime)
    if not checks['python_runtime']['ready']:
        return checks

    from tracefix.agents.claude_sdk_config import load_claude_sdk_config
    from tracefix.execution.agent_runner import AgentExecutionRunner, _run_docker

    async def model():
        from tracefix.model.gateway import Gateway
        gateway = Gateway()
        parsed = urlsplit(gateway.base_url)
        if (not gateway.key.strip() or not gateway.text_model.strip()
                or parsed.scheme not in {'http', 'https'} or not parsed.hostname
                or parsed.username or parsed.password):
            raise ValueError('invalid model configuration')

    async def postgres():
        import psycopg
        dsn = os.getenv('TRACEFIX_SERVICE_DATABASE_URL') or os.getenv('TRACEFIX_DATABASE_URL')
        if not dsn:
            raise ValueError('database configuration missing')
        def select():
            # Windows 的 MCP 使用 Proactor，psycopg 同步连接在线程中工作。
            with psycopg.connect(dsn, connect_timeout=2, autocommit=True,
                    options='-c statement_timeout=1500 -c default_transaction_read_only=on') as connection:
                with connection.cursor() as cursor:
                    cursor.execute('SELECT 1')
                    if cursor.fetchone() != (1,):
                        raise RuntimeError('database probe failed')
        await asyncio.to_thread(select)

    async def docker():
        if (await _run_docker('info', '--format', '{{.OSType}}', timeout=2)).strip() != 'linux':
            raise ValueError('Linux Docker engine required')
        await _run_docker('compose', 'version', '--short', timeout=2)

    async def acceptance():
        root = Path(__file__).resolve().parents[6]
        from tracefix.execution.platforms import subprocess_options, terminate_tree
        # require.resolve 只读取已安装依赖，不下载包或启动浏览器。
        process = await asyncio.create_subprocess_exec('node', '-e',
            "require.resolve('@playwright/test', {paths: [process.argv[1]]})",
            str(root / 'backend/packages/acceptance-runner'),
            stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
            **subprocess_options())
        try:
            if await process.wait() != 0:
                raise RuntimeError('acceptance runner dependencies unavailable')
        finally:
            if process.returncode is None:
                await terminate_tree(process)

    config = None

    async def sdk_config():
        nonlocal config
        candidate = load_claude_sdk_config()
        candidate.resolve_credential()
        config = candidate

    await asyncio.gather(
        check('model_config', 'MODEL_CONFIG_INVALID', model),
        check('postgres', 'POSTGRES_UNAVAILABLE', postgres),
        check('docker', 'DOCKER_UNAVAILABLE', docker),
        check('acceptance_runner', 'ACCEPTANCE_RUNNER_UNAVAILABLE', acceptance),
        check('sdk_config', 'SDK_CONFIG_INVALID', sdk_config),
    )

    async def worker():
        if config is None or not checks['docker']['ready']:
            raise ValueError('SDK prerequisites unavailable')
        runner = AgentExecutionRunner(None, network=os.getenv('TRACEFIX_SDK_NETWORK', ''),
            egress_proxy=os.getenv('TRACEFIX_SDK_EGRESS_PROXY', ''))
        # 复用实际启动路径的只读检查：镜像完整 ID、版本标签、internal 网络与策略摘要。
        await runner._preflight(SimpleNamespace(config=config))

    await check('sdk_worker', 'SDK_WORKER_UNAVAILABLE', worker)
    return checks


def main():
    print(json.dumps(asyncio.run(probe()), ensure_ascii=True))


if __name__ == '__main__':
    main()
