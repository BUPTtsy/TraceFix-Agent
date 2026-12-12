"""仅通过受控 Docker worker 启动 Claude SDK 执行。"""

from __future__ import annotations

import asyncio
import csv
import inspect
import io
import json
import os
import re
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

from tracefix.execution.candidate_export import SDKWorkspace
from tracefix.execution.ownership import owner_label_args
from tracefix.execution.platforms import container_user, is_link, subprocess_options, terminate_tree
from tracefix.runtime.contracts import digest
from tracefix.agents.claude_sdk_adapter import ExecutionInspection, ExecutionResult, SdkExecutionRequest, StopReceipt


def _mount(path: Path, target: str, *, readonly=False):
    output = io.StringIO()
    options = ['type=bind', 'src=' + path.resolve().as_posix(), 'dst=' + target]
    if readonly:
        options.append('readonly')
    csv.writer(output, lineterminator='').writerow(options)
    return output.getvalue()


def _volume_mount(name: str, target: str, *, readonly=False, label=''):
    output = io.StringIO()
    options = ['type=volume', 'src=' + name, 'dst=' + target]
    if readonly:
        options.append('readonly')
    if label:
        # 仅在 docker 隐式创建该卷时生效：建卷、打标签、预填充在同一次 create 中完成
        options.append('volume-label=' + label)
    csv.writer(output, lineterminator='').writerow(options)
    return output.getvalue()


# 项目工具链最小挂载面：(卷名前缀, 项目镜像内源路径, worker 内挂载点)。
# bin 与 lib/node_modules 保持相对布局，npm/npx 的 ../lib/node_modules 符号链接才能解析；
# 不挂整个 /usr/local，避免暴露 etc/npmrc 等配置。
_TOOLCHAIN_VOLUMES = (('tf-sdk-tcbin-', '/usr/local/bin', '/opt/toolchain/bin'),
                      ('tf-sdk-tclib-', '/usr/local/lib/node_modules', '/opt/toolchain/lib/node_modules'),
                      ('tf-sdk-deps-', '/app/node_modules', '/workspace/node_modules'))
_TOOLCHAIN_MOUNTPOINTS = ('node_modules', 'dist')
_TOOLCHAIN_LABEL = 'tracefix.sdk.toolchain'
# 填充容器不用 tf-sdk- 前缀，避免与 'tf-sdk-' + execution_id 的 worker 容器重名被误删
_TOOLCHAIN_FILLER_PREFIX = 'tf-tcfill-'
_CAPABILITY_LABEL = 'tracefix.sdk.capabilities'
# worker 每行 stdout 是一个 JSON 事件；默认 64KiB readline 上限不足以容纳大事件
_EVENT_LINE_LIMIT = 16 * 1024 * 1024
_DOCKER_ENVIRONMENT = {'PATH', 'SYSTEMROOT', 'WINDIR', 'TEMP', 'TMP', 'DOCKER_HOST',
                       'DOCKER_CONTEXT', 'DOCKER_TLS_VERIFY', 'DOCKER_CERT_PATH', 'DOCKER_CONFIG'}


def _docker_environment():
    """Docker CLI 受限环境：只透传定位 daemon 所需变量，不含任何模型密钥。"""
    return {key: value for key, value in os.environ.items() if key.upper() in _DOCKER_ENVIRONMENT}


async def _run_docker(*arguments, environment=None, timeout=30, check=True):
    """无 shell 调用 docker CLI；超时或取消时终止整个进程树。"""
    process = await asyncio.create_subprocess_exec('docker', *arguments,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        env=environment or _docker_environment(), **subprocess_options())
    try:
        stdout, stderr = await asyncio.wait_for(process.communicate(), timeout)
    except (asyncio.TimeoutError, asyncio.CancelledError):
        await terminate_tree(process)
        raise
    if process.returncode and check:
        raise RuntimeError('Docker worker 控制失败，退出码 ' + str(process.returncode))
    return stdout.decode('utf-8')


def _parse_capabilities(labels):
    raw = (labels or {}).get(_CAPABILITY_LABEL, '')
    if not isinstance(raw, str):
        return frozenset()
    return frozenset(item.strip() for item in raw.split(',') if item.strip())


async def worker_capabilities(worker_image: str) -> frozenset[str]:
    """读取 worker 镜像声明的能力；身份不匹配或任何错误都视为无能力。"""
    try:
        records = json.loads(await _run_docker('image', 'inspect', worker_image))
        if not isinstance(records, list) or len(records) != 1 or records[0].get('Id') != worker_image:
            return frozenset()
        return _parse_capabilities((records[0].get('Config') or {}).get('Labels'))
    except Exception:
        return frozenset()


# 容器退役回执：worker 容器删除后，宿主 control 目录里的这份回执是"写入者已停止"的唯一证明。
# 所有恢复状态都在宿主 bind mount，容器本身不承载数据；control 对容器只读挂载。
RETIREMENT_RECEIPT = 'container_retired.json'
_EXECUTION_LABEL = 'tracefix.execution'
_EPOCH_LABEL = 'tracefix.owner_epoch'


def read_retirement_receipt(execution_dir: Path, execution_id: str) -> dict | None:
    """读取退役回执；非普通文件（含链接）、非法 JSON 或 execution_id 不匹配一律视为无回执。"""
    path = Path(execution_dir) / 'control' / RETIREMENT_RECEIPT
    try:
        if is_link(path) or not path.is_file():
            return None
        data = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or data.get('execution_id') != execution_id:
        return None
    return data


def _write_retirement_receipt(execution_dir: Path, receipt: dict):
    """临时文件 + os.replace 原子落盘，并在替换前 fsync，避免删除容器后回执丢失。"""
    control = Path(execution_dir) / 'control'
    handle, name = tempfile.mkstemp(dir=control, prefix=RETIREMENT_RECEIPT + '.', suffix='.tmp')
    try:
        with os.fdopen(handle, 'w', encoding='utf-8') as output:
            json.dump(receipt, output, ensure_ascii=False)
            output.flush()
            os.fsync(output.fileno())
        os.replace(name, control / RETIREMENT_RECEIPT)
    except BaseException:
        Path(name).unlink(missing_ok=True)
        raise


async def retire_worker_container(execution_dir: Path, record: dict, *, docker=_run_docker) -> bool:
    """退役已停止的 worker 容器：先落回执，再按容器 Id 删除，确认不存在后返回 True。

    record 为一条 `docker container inspect` 结果；仍在运行或缺少 execution 标签时不动作。
    必须先落回执再删除：回执写入失败则保留容器；删除失败则回执与容器并存，
    无害，因为 inspect 优先采信真实容器。按 Id 而非名字删除，避免误删同名的新容器。
    """
    state = record.get('State') or {}
    labels = (record.get('Config') or {}).get('Labels') or {}
    execution_id, container_id = labels.get(_EXECUTION_LABEL), record.get('Id')
    if state.get('Running') is not False or not execution_id or not container_id:
        return False
    epoch = labels.get(_EPOCH_LABEL)
    receipt = {'execution_id': execution_id, 'container_id': container_id,
        'container_name': (record.get('Name') or '').lstrip('/') or None,
        'owner_epoch': int(epoch) if isinstance(epoch, str) and epoch.isdecimal() else epoch,
        'exit_code': state.get('ExitCode'), 'finished_at': state.get('FinishedAt'),
        'retired_at': datetime.now(timezone.utc).isoformat()}
    try:
        _write_retirement_receipt(execution_dir, receipt)
        await docker('rm', container_id, check=False)
        # 真实 docker 对不存在的对象输出 []（stderr 报错且非零退出）；空输出不足以证明已删除
        remaining = await docker('container', 'inspect', container_id, check=False)
        return json.loads(remaining) == []
    except (OSError, RuntimeError, ValueError, asyncio.TimeoutError):
        return False


class AgentExecutionRunner:
    def __init__(self, workspace: SDKWorkspace, *, network: str = '', egress_proxy: str = '',
                 credentials=None, stream_messages=False):
        self.workspace = workspace
        self.network = network
        self.egress_proxy = egress_proxy
        self.credentials = credentials
        # 默认不逐条转发 SDK 消息（完整内容在 /state transcript）；能力探针需实时观察时显式开启。
        self.stream_messages = stream_messages
        self.container_name = ''
        # 最近一次容器退役失败原因；退役是 best-effort，成功或未尝试时为 None
        self.retirement_error = None

    def _environment(self, request=None):
        environment = _docker_environment()
        if request is not None:
            reference = request.config.credential_ref
            if not reference.startswith('env:') or not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*', reference[4:]):
                raise PermissionError('SDK 凭据必须来自受控环境引用')
            secret = (self.credentials or os.environ).get(reference[4:], '')
            if not secret:
                raise PermissionError('SDK 模型凭据不可用')
            environment['ANTHROPIC_API_KEY'] = secret
        return environment

    async def _docker(self, *arguments, environment=None, timeout=30, check=True):
        return await _run_docker(*arguments, environment=environment or self._environment(),
                                 timeout=timeout, check=check)

    def _check_owner_epoch(self, actual_epoch, subject):
        """标签或回执携带的 epoch 晚于当前控制者（或非法）时拒绝，容器与回执路径共用。"""
        expected_epoch = getattr(self, 'owner_epoch', None)
        if (expected_epoch is not None and actual_epoch is not None
                and (not str(actual_epoch).isdecimal() or int(actual_epoch) > expected_epoch)):
            raise PermissionError('SDK worker ' + subject + ' owner epoch 晚于当前控制者')

    async def _inspect_container(self, execution_id):
        name = 'tf-sdk-' + execution_id.lower()
        output = await self._docker('container', 'inspect', name, check=False)
        if not output.strip():
            return None
        try:
            records = json.loads(output)
        except (TypeError, json.JSONDecodeError) as error:
            raise RuntimeError('SDK worker 容器检查回执无效') from error
        if records == []:
            # 真实 docker 对不存在的容器输出 []（stderr 报错），与空输出同为"容器不存在"
            return None
        if len(records) != 1:
            raise RuntimeError('SDK worker 容器身份不唯一')
        labels = (records[0].get('Config') or {}).get('Labels') or {}
        if labels.get(_EXECUTION_LABEL) != execution_id:
            raise PermissionError('SDK worker 容器 execution 标签不匹配')
        self._check_owner_epoch(labels.get(_EPOCH_LABEL), '容器')
        return records[0]

    async def _labelled_absent(self, execution_id):
        """确认不存在任何带该 execution 标签的容器（含异名）；docker 不可用时视为无法确认。

        container inspect 对"不存在"与 daemon 故障都输出 []，只能靠 check=True 的 ps 区分。
        """
        try:
            labelled = await self._docker('ps', '-aq', '--filter',
                                          'label=' + _EXECUTION_LABEL + '=' + execution_id)
        except RuntimeError:
            return False
        return not labelled.strip()

    async def _retired_receipt(self, execution_id):
        """容器不存在时的回退证明：有效退役回执，且没有任何同 execution 标签的容器（含异名）。"""
        receipt = read_retirement_receipt(self.workspace.execution_dir, execution_id)
        if receipt is None:
            return None
        self._check_owner_epoch(receipt.get('owner_epoch'), '退役回执')
        return receipt if await self._labelled_absent(execution_id) else None

    async def _retire_container(self, record):
        """best-effort 退役已确认停止的容器；失败只记录原因，绝不影响执行结果或原异常。"""
        self.retirement_error = None
        try:
            if not await retire_worker_container(self.workspace.execution_dir, record, docker=self._docker):
                self.retirement_error = '容器退役未完成'
        except Exception as error:
            self.retirement_error = type(error).__name__ + ': ' + str(error)

    async def _wait_stopped(self, execution_id, timeout):
        deadline = asyncio.get_running_loop().time() + max(0, timeout)
        while True:
            record = await self._inspect_container(execution_id)
            if record is None or (record.get('State') or {}).get('Running') is False:
                return record
            if asyncio.get_running_loop().time() >= deadline:
                return record
            await asyncio.sleep(0.1)

    def _stored_session_id(self):
        result_path = self.workspace.execution_dir / 'state' / 'result.json'
        if result_path.is_file() and not is_link(result_path):
            try:
                return ExecutionResult.model_validate_json(
                    result_path.read_text(encoding='utf-8')).sdk_session_id
            except (OSError, ValueError):
                pass
        return None

    async def inspect(self, execution_id):
        record = await self._inspect_container(execution_id)
        if record is None:
            # 容器已退役（删除）：有效回执即写入者已停止的证明，否则无法确认
            if await self._retired_receipt(execution_id) is None:
                return ExecutionInspection(execution_id=execution_id, status='UNKNOWN', active=False)
            return ExecutionInspection(execution_id=execution_id, status='STOPPED',
                sdk_session_id=self._stored_session_id(), active=False)
        active = (record.get('State') or {}).get('Running') is True
        return ExecutionInspection(execution_id=execution_id,
            status='RUNNING' if active else 'STOPPED', sdk_session_id=self._stored_session_id(),
            active=active)

    async def interrupt(self, execution_id, stop_request_id, grace_seconds=15):
        record = await self._inspect_container(execution_id)
        if record is None:
            # 已退役容器与"已停止"分支一致：不再写 stop_receipt.json
            retired = await self._retired_receipt(execution_id) is not None
            return StopReceipt(execution_id=execution_id, stop_request_id=stop_request_id,
                interrupt_sent=False, writers_stopped=retired, status='STOPPED' if retired else 'UNKNOWN')
        state = record.get('State') or {}
        if state.get('Running') is not True:
            return StopReceipt(execution_id=execution_id, stop_request_id=stop_request_id,
                interrupt_sent=False, writers_stopped=True, status='STOPPED')
        name = 'tf-sdk-' + execution_id.lower()
        try:
            await self._docker('kill', '--signal', 'SIGUSR1', name)
            sent = True
        except RuntimeError:
            sent = False
        record = await self._wait_stopped(execution_id, grace_seconds)
        if record is not None and (record.get('State') or {}).get('Running') is True:
            await self._docker('stop', '--time', str(max(1, int(grace_seconds))), name, check=False)
            record = await self._wait_stopped(execution_id, grace_seconds)
        if record is not None and (record.get('State') or {}).get('Running') is True:
            await self._docker('kill', name, check=False)
            record = await self._wait_stopped(execution_id, 5)
        if record is None:
            # 容器中途消失（如被并发退役）须确认无同标签容器，避免把 daemon 故障误判为已停止
            stopped = await self._labelled_absent(execution_id)
        else:
            stopped = (record.get('State') or {}).get('Running') is False
        receipt = StopReceipt(execution_id=execution_id, stop_request_id=stop_request_id,
            interrupt_sent=sent, writers_stopped=stopped,
            status='STOPPED' if stopped else 'INTERRUPTING' if sent else 'UNKNOWN')
        if stopped:
            path = self.workspace.execution_dir / 'control' / 'stop_receipt.json'
            if path.parent.is_dir():
                with path.open('x', encoding='utf-8') as output:
                    output.write(receipt.model_dump_json())
        return receipt

    async def _archive_resume_outputs(self):
        """Preserve prior attempt artifacts before a resumed SDK execution."""
        execution_dir = self.workspace.execution_dir
        for name in ('state/result.json', 'linux_output_manifest.json', 'output_manifest.json',
                     'control/stop_receipt.json', 'control/' + RETIREMENT_RECEIPT):
            path = execution_dir / name
            if not path.exists() or is_link(path):
                continue
            suffix = 1
            while True:
                target = path.with_name(path.name + f'.attempt-{suffix}')
                if not target.exists():
                    path.replace(target)
                    break
                suffix += 1

    async def _remove_stopped_container(self, execution_id):
        record = await self._inspect_container(execution_id)
        if record is None:
            return
        if (record.get('State') or {}).get('Running') is True:
            raise RuntimeError('SDK worker 仍有活动写入者，禁止恢复')
        await self._docker('rm', 'tf-sdk-' + execution_id.lower())

    def _toolchain_mountpoints(self, request, workspace=None):
        """返回需要遮盖的 /workspace 子路径；输入快照已有的路径不遮盖。"""
        if not getattr(request, 'toolchain_image', ''):
            return []
        entries = (workspace or self.workspace).input_snapshot.entries
        return [name for name in _TOOLCHAIN_MOUNTPOINTS if name not in entries]

    async def _ensure_toolchain_volumes(self, image):
        """按镜像 ID 缓存工具链卷；卷标签不匹配时拒绝复用。"""
        if not re.fullmatch(r'sha256:[0-9a-f]{64}', image):
            raise PermissionError('项目工具链镜像必须冻结为完整 image ID')
        label = _TOOLCHAIN_LABEL + '=' + image
        for prefix, source, _ in _TOOLCHAIN_VOLUMES:
            name = prefix + image[7:19]
            # 卷不存在时 docker 输出 [] 并以非零退出
            records = json.loads(await self._docker('volume', 'inspect', name, check=False) or '[]')
            if records:
                if len(records) != 1 or (records[0].get('Labels') or {}).get(_TOOLCHAIN_LABEL) != image:
                    raise PermissionError('SDK 工具链卷标签与冻结镜像不匹配')
                continue
            filler = _TOOLCHAIN_FILLER_PREFIX + name[len('tf-sdk-'):]
            # 清理宿主被强杀后遗留的同名填充容器
            await self._docker('rm', '--force', filler, check=False)
            try:
                # 单次 create：docker 隐式建卷、打标签并用镜像内容预填充，无需启动容器；
                # 不再先 volume create，避免中途中断留下"标签正确的空卷"被永久复用
                await self._docker('create', '--network', 'none', '--name', filler,
                    '--mount', _volume_mount(name, source, label=label), image)
            except BaseException:
                await self._docker('rm', '--force', filler, check=False)
                await self._docker('volume', 'rm', name, check=False)
                raise
            await self._docker('rm', filler)

    def cleanup_mountpoints(self):
        """删除 docker 在宿主副本中自动创建的空挂载点；幂等，非空或链接一律保留交由导出拒绝。"""
        entries = self.workspace.input_snapshot.entries
        for name in _TOOLCHAIN_MOUNTPOINTS:
            if name in entries:
                continue
            path = self.workspace.source / name
            try:
                if is_link(path) or not path.is_dir():
                    continue
                with os.scandir(path) as children:
                    empty = next(children, None) is None
                if empty:
                    path.rmdir()
            except FileNotFoundError:
                continue

    async def _preflight(self, request):
        if not self.network or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,127}', self.network):
            raise PermissionError('SDK worker 缺少受控出口网络')
        proxy = urlsplit(self.egress_proxy)
        if proxy.scheme not in {'http', 'https'} or not proxy.hostname or proxy.username or proxy.password:
            raise PermissionError('SDK worker 必须配置无内嵌凭据的受控出口代理')
        if not request.config.egress_allowlist:
            raise PermissionError('SDK worker 缺少冻结出口白名单')
        image = request.config.worker_image
        if not re.fullmatch(r'sha256:[0-9a-f]{64}', image):
            raise PermissionError('SDK worker 镜像必须冻结为完整 image ID')
        networks = json.loads(await self._docker('network', 'inspect', self.network))
        if len(networks) != 1:
            raise PermissionError('SDK 出口网络身份不唯一')
        network = networks[0]
        labels = network.get('Labels') or {}
        expected = digest(json.dumps(sorted(request.config.egress_allowlist)).encode())
        if (network.get('Internal') is not True or labels.get('tracefix.egress.enforced') != 'true'
                or labels.get('tracefix.egress.policy') != expected):
            raise PermissionError('SDK 出口网络未绑定冻结策略或允许直接联网')
        images = json.loads(await self._docker('image', 'inspect', image))
        if len(images) != 1 or images[0].get('Id') != image:
            raise PermissionError('SDK worker 镜像身份不匹配')
        versions = (images[0].get('Config') or {}).get('Labels') or {}
        if (versions.get('tracefix.sdk.version') != request.config.sdk_version
                or versions.get('tracefix.cli.version') != request.config.cli_version):
            raise PermissionError('SDK worker 版本标签与冻结配置不匹配')
        toolchain = getattr(request, 'toolchain_image', '')
        if toolchain:
            # 旧 worker 镜像的 SdkExecutionRequest 为 extra=forbid，不认识 toolchain_image
            if 'toolchain' not in _parse_capabilities(versions):
                raise PermissionError('SDK worker 镜像不支持项目工具链挂载')
            paths = [item[5:] for item in (images[0].get('Config') or {}).get('Env') or []
                     if item.startswith('PATH=')]
            if len(paths) != 1 or not paths[0]:
                raise PermissionError('SDK worker 镜像缺少 PATH')
            self._worker_path = paths[0]
            projects = json.loads(await self._docker('image', 'inspect', toolchain))
            if len(projects) != 1 or projects[0].get('Id') != toolchain:
                raise PermissionError('项目工具链镜像身份不匹配')

    def build_command(self, request, workspace=None):
        workspace = workspace or self.workspace
        if not re.fullmatch(r'[A-Za-z0-9_-]{1,128}', request.execution_id):
            raise PermissionError('execution_id 不能用于容器身份')
        self.container_name = 'tf-sdk-' + request.execution_id.lower()
        command = ['docker', 'run', '--name', self.container_name, '--network', self.network,
            '--label', 'tracefix.execution=' + request.execution_id,
            '--label', 'tracefix.workspace=' + digest(str(workspace.source.resolve()))]
        # 创建进程归属标签：供孤儿回收器判断创建者是否已死亡
        command.extend(owner_label_args())
        owner_epoch = getattr(self, 'owner_epoch', None)
        if owner_epoch is not None:
            command.extend(['--label', 'tracefix.owner_epoch=' + str(owner_epoch)])
        command.extend([
            '--read-only', '--cap-drop=ALL', '--security-opt=no-new-privileges',
            '--user', container_user(), '--pids-limit', '256', '--workdir', '/workspace',
            '--tmpfs', '/tmp:rw,nosuid,nodev,size=256m,mode=1777',
            '--mount', _mount(workspace.source, '/workspace'),
            '--mount', _mount(workspace.execution_dir / 'control', '/control', readonly=True),
            '--mount', _mount(workspace.execution_dir / 'state', '/state'),
            '--mount', _mount(workspace.config_dir or workspace.execution_dir / 'sdk-config', '/sdk-config'),
            '--env', 'ANTHROPIC_API_KEY',
            '--env', 'TRACEFIX_SDK_WORKER=1', '--env', 'HOME=/sdk-config',
            '--env', 'CLAUDE_CONFIG_DIR=/sdk-config', '--env', 'PYTHONUNBUFFERED=1',
            '--env', 'HTTP_PROXY=' + self.egress_proxy, '--env', 'HTTPS_PROXY=' + self.egress_proxy])
        toolchain = getattr(request, 'toolchain_image', '')
        if toolchain:
            worker_path = getattr(self, '_worker_path', '')
            if not worker_path:
                raise PermissionError('SDK 工具链缺少已校验的 worker PATH')
            shadowed = self._toolchain_mountpoints(request, workspace)
            for prefix, _, target in _TOOLCHAIN_VOLUMES:
                if target.startswith('/workspace/') and target[len('/workspace/'):] not in shadowed:
                    continue
                command.extend(['--mount', _volume_mount(prefix + toolchain[7:19], target, readonly=True)])
            if 'dist' in shadowed:
                command.extend(['--tmpfs', '/workspace/dist:rw,nosuid,nodev,size=256m,mode=1777'])
            # 追加在末尾：项目镜像同名命令不得遮盖 worker 自带的 python/git
            command.extend(['--env', 'PATH=' + worker_path + ':/opt/toolchain/bin'])
        command.extend([
            '--entrypoint', '/usr/local/bin/python', request.config.worker_image,
            '-m', 'tracefix.agents.claude_sdk_worker', '--request',
            '/control/' + getattr(self, '_request_name', 'request.json'),
            '--result', '/state/result.json'])
        if getattr(self, 'stream_messages', False):
            command.append('--stream-messages')
        return command

    async def _capture_linux_manifest(self, request, stage):
        program = ('import json; from pathlib import Path; '
                   'from tracefix.execution.candidate_export import _snapshot; '
                   'print(json.dumps(_snapshot(Path("/workspace")).model_dump()))')
        output = await self._docker('run', '--rm', '--network', 'none', '--read-only',
            '--cap-drop=ALL', '--security-opt=no-new-privileges', '--user', container_user(),
            '--mount', _mount(self.workspace.source, '/workspace', readonly=True),
            '--entrypoint', '/usr/local/bin/python', request.config.worker_image, '-c', program)
        manifest = json.loads(output)
        target = self.workspace.execution_dir / ('linux_' + stage + '_manifest.json')
        if target.exists():
            raise PermissionError('Linux 执行边界清单不允许覆盖')
        target.write_text(json.dumps(manifest), encoding='utf-8')
        return manifest

    async def start(self, request, emit, *, _resume=False):
        self.retirement_error = None
        if not _resume and request.execution_id != self.workspace.execution_dir.name:
            self.workspace = self.workspace.fork_execution(request.execution_id)
        await self._preflight(request)
        self.workspace.check_input()
        if getattr(request, 'toolchain_image', ''):
            await self._ensure_toolchain_volumes(request.toolchain_image)
        writers = await self._docker('ps', '--filter',
            'label=tracefix.workspace=' + digest(str(self.workspace.source.resolve())),
            '--format', '{{.Names}}')
        if writers.strip():
            raise RuntimeError('SDK 工作区已有活动容器写入者')
        request_path = self.workspace.execution_dir / 'control' / 'request.json'
        if request_path.exists() and not _resume:
            raise PermissionError('此 execution 已有请求，必须使用恢复流程而不能重复启动')
        if not _resume:
            await self._capture_linux_manifest(request, 'input')
            payload = request.model_dump(mode='json')
            payload.update(workspace='/workspace', transcript_path='/state/transcript.jsonl')
            request_path.write_text(json.dumps(payload, ensure_ascii=False), encoding='utf-8')
        else:
            attempt = 1
            while request_path.with_name(f'request-resume-{attempt}.json').exists():
                attempt += 1
            resume_path = request_path.with_name(f'request-resume-{attempt}.json')
            payload = request.model_dump(mode='json')
            payload.update(workspace='/workspace', transcript_path='/state/transcript.jsonl')
            with resume_path.open('x', encoding='utf-8') as output:
                json.dump(payload, output, ensure_ascii=False)
            self._request_name = resume_path.name
            await self._archive_resume_outputs()
            await self._remove_stopped_container(request.execution_id)
        argv = self.build_command(request)
        process = await asyncio.create_subprocess_exec(*argv, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE, env=self._environment(request), limit=_EVENT_LINE_LIMIT,
            **subprocess_options())
        log_path = self.workspace.execution_dir / 'transcript' / 'worker.jsonl'

        async def events():
            with log_path.open('ab') as transcript:
                while line := await process.stdout.readline():
                    transcript.write(line)
                    transcript.flush()
                    try:
                        event = json.loads(line)
                    except (UnicodeDecodeError, json.JSONDecodeError):
                        continue
                    if emit is not None:
                        response = emit(event.get('type', 'sdk.message'), event.get('data', event))
                        if inspect.isawaitable(response):
                            await response

        async def errors():
            with (self.workspace.execution_dir / 'transcript' / 'worker.stderr').open('ab') as output:
                while chunk := await process.stderr.read(65536):
                    output.write(chunk)

        readers = [asyncio.create_task(events()), asyncio.create_task(errors())]
        try:
            await asyncio.gather(process.wait(), *readers)
        except BaseException:
            await self._docker('stop', '--time', str(request.config.stop_grace_seconds), self.container_name)
            await terminate_tree(process)
            await asyncio.gather(*readers, return_exceptions=True)
            raise
        finally:
            inspection = json.loads(await self._docker('container', 'inspect', self.container_name))
            if len(inspection) != 1 or inspection[0].get('State', {}).get('Running') is not False:
                raise RuntimeError('SDK worker 写入者尚未确认停止')
            self.cleanup_mountpoints()
            await self._capture_linux_manifest(request, 'output')
            self.workspace.freeze()
            # 冻结完成后才退役：写入者已确认停止，容器不再承载任何恢复数据
            await self._retire_container(inspection[0])
        result_path = self.workspace.execution_dir / 'state' / 'result.json'
        if is_link(result_path) or not result_path.is_file() or result_path.stat().st_nlink != 1:
            stop_path = self.workspace.execution_dir / 'control' / 'stop_receipt.json'
            if stop_path.is_file() and not is_link(stop_path):
                receipt = StopReceipt.model_validate_json(stop_path.read_text(encoding='utf-8'))
                if receipt.execution_id == request.execution_id and receipt.writers_stopped:
                    transcript = self.workspace.execution_dir / 'state' / 'transcript.jsonl'
                    return ExecutionResult(execution_id=request.execution_id, status='STOPPED',
                        sdk_session_id=request.sdk_session_id, error_code='SDK_CONTAINER_STOPPED',
                        transcript_ref=str(transcript if transcript.is_file() else log_path))
            raise RuntimeError('SDK worker 未产生结果；源码与 transcript 已保留')
        result = ExecutionResult.model_validate_json(result_path.read_text(encoding='utf-8'))
        if result.execution_id != request.execution_id:
            raise PermissionError('SDK worker 结果 execution 身份不匹配')
        return result

    async def resume(self, execution_id, emit=None, *, sdk_session_id=None, rebuild=False):
        request_path = self.workspace.execution_dir / 'control' / 'request.json'
        if is_link(request_path) or not request_path.is_file():
            raise PermissionError('SDK 恢复缺少冻结 request.json')
        request = SdkExecutionRequest.model_validate_json(request_path.read_text(encoding='utf-8'))
        if request.execution_id != execution_id:
            raise PermissionError('SDK 恢复 execution 身份不匹配')
        inspection = await self.inspect(execution_id)
        if inspection.active:
            raise RuntimeError('SDK 恢复前检测到原 execution 仍在运行')
        if inspection.status == 'UNKNOWN':
            raise RuntimeError('SDK 恢复前无法确认原 execution 已停止')
        result_path = self.workspace.execution_dir / 'state' / 'result.json'
        if result_path.is_file() and not is_link(result_path) and not rebuild:
            prior = ExecutionResult.model_validate_json(result_path.read_text(encoding='utf-8'))
            if prior.sdk_session_id:
                request = request.model_copy(update={'sdk_session_id': prior.sdk_session_id})
        if sdk_session_id is not None:
            request = request.model_copy(update={'sdk_session_id': sdk_session_id})
        if rebuild:
            request = request.model_copy(update={'sdk_session_id': None})
        prompt = ('此前 session 已失效。保留的工作区是同一冻结任务的中断状态。'
            '先核对实际文件与已完成修改，仅继续未完成工作，不要重放初始操作。冻结目标：'
            + request.prompt if rebuild else '继续当前已冻结任务，从会话中断位置推进；不得重复已完成的操作。')
        request = request.model_copy(update={'workspace': self.workspace.source,
            'transcript_path': self.workspace.execution_dir / 'state' / 'transcript.jsonl',
            'prompt': prompt})
        return await self.start(request, emit, _resume=True)
