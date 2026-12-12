"""受限 Docker 应用容器的生命周期和命令执行适配器。"""

import asyncio
import json
import logging
import os
import re

from tracefix.runtime.contracts import digest
from tracefix.execution.ownership import owner_label_args
from tracefix.execution.platforms import subprocess_options, terminate_tree, container_user, bind_mount

logger = logging.getLogger(__name__)
# 资源已不存在或 --rm 自动删除已在进行，均视为清理完成。
_GONE = re.compile(r'no such (?:container|volume|network|object)|not found|removal of container .* already in progress',
                   re.IGNORECASE)
_CONTAINER_ID = re.compile(r'[0-9a-f]{12,64}')


async def process(argv, timeout=120, *, output_limit=100_000):
    """No shell. Arguments originate exclusively from audited host configuration."""
    p = await asyncio.create_subprocess_exec(*argv, stdout=asyncio.subprocess.PIPE,
                                             stderr=asyncio.subprocess.STDOUT, **subprocess_options())
    try:
        output, _ = await asyncio.wait_for(p.communicate(), timeout)
    except (asyncio.TimeoutError, asyncio.CancelledError):
        await terminate_tree(p)
        raise
    text = output.decode(errors='replace')
    return {'passed': p.returncode == 0, 'exit_code': p.returncode,
            'output': text if output_limit is None else text[-output_limit:]}


# 清理重试退避（秒）；--rm 容器可能仍在异步删除或挂在网络上。
RETRY_DELAYS = (0.5, 1.0)
# close() 内重试的总时间额度（秒），须远小于 RunServices 对单个资源的 10 秒关闭上限。
CLOSE_RETRY_BUDGET = 5.0


async def _cleanup_call(docker, args):
    """执行一条清理命令；超时、CLI 缺失等异常折算为 exit_code=None 的失败结果，取消照常传播。"""
    try:
        result = await docker(*args, check=False)
        return {'passed': result.get('passed') is True, 'exit_code': result.get('exit_code'),
                'output': str(result.get('output') or '')}
    except Exception as error:
        return {'passed': False, 'exit_code': None, 'output': f'{type(error).__name__}: {error}'}


def _removed(result):
    """成功或 daemon 报告资源已不存在都视为清理完成；本地异常文本不参与匹配。"""
    return result['passed'] or result['exit_code'] is not None and _GONE.search(result['output']) is not None


def _failure(resource, name, result):
    """生成 cleanup_errors 条目并记录告警。"""
    message = result['output'].strip()[-300:]
    logger.warning('Docker 清理失败：%s %s（退出码 %s）：%s', resource, name, result['exit_code'], message)
    return {'code': 'docker_cleanup_failed', 'resource': resource, 'name': name,
            'exit_code': result['exit_code'], 'message': message}


async def _retry_remove(docker, resource, name, args, attempts, delays, deadline, before=None):
    """首次必执行；deadline（事件循环时间）之后不再发起重试。"""
    delays = RETRY_DELAYS if delays is None else delays
    loop = asyncio.get_running_loop()
    for attempt in range(max(1, attempts)):
        if attempt:
            delay = delays[min(attempt - 1, len(delays) - 1)] if delays else 0
            if deadline is not None and loop.time() + delay > deadline:
                break
            if delay:
                await asyncio.sleep(delay)
        if before is not None and await before():
            return None
        result = await _cleanup_call(docker, args)
        if _removed(result):
            return None
    return _failure(resource, name, result)


async def remove_containers(docker, names):
    """逐个 rm -f -v；单个失败不影响其余，返回失败条目列表。"""
    errors = []
    for name in dict.fromkeys(names):
        result = await _cleanup_call(docker, ('rm', '-f', '-v', name))
        if not _removed(result):
            errors.append(_failure('container', name, result))
    return errors


async def remove_volume(docker, name, *, attempts=3, delays=None, deadline=None):
    """带短重试删除卷，应对 --rm 容器尚未释放挂载；返回失败条目或 None。"""
    return await _retry_remove(docker, 'volume', name, ('volume', 'rm', name), attempts, delays, deadline)


async def remove_network(docker, name, *, attempts=3, delays=None, deadline=None):
    """每轮先强制断开残留 endpoint 再 network rm；返回失败条目或 None。"""
    async def disconnect():
        inspected = await _cleanup_call(docker, ('network', 'inspect', name))
        if not inspected['passed']:
            # 已不存在则无需 rm；其他 inspect 失败仍尝试 rm，由 rm 结果决定。
            return _removed(inspected)
        try:
            records = json.loads(inspected['output'])
            endpoints = [(key, info) for record in records if isinstance(record, dict)
                         for key, info in ((record.get('Containers') or {}).items())]
        except (ValueError, TypeError, AttributeError):
            endpoints = []
        for key, info in endpoints:
            # 已删除容器的陈旧 endpoint 只能按名称强制断开。
            target = (info.get('Name') if isinstance(info, dict) else None) or key
            if isinstance(target, str) and re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]*', target):
                await _cleanup_call(docker, ('network', 'disconnect', '-f', name, target))
        return False
    return await _retry_remove(docker, 'network', name, ('network', 'rm', name), attempts, delays,
                               deadline, before=disconnect)


class DockerRunner:
    """为单次运行创建隔离网络、应用容器和浏览器容器命令。"""

    def __init__(self, profile, workspace, run_id):
        """保存运行配置并派生稳定的容器和网络名称。"""
        self.profile, self.workspace, self.run_id = profile, workspace, run_id
        resource_prefix = os.getenv('TRACEFIX_DOCKER_RESOURCE_PREFIX')
        if resource_prefix is not None and re.fullmatch(r'tf-[A-Za-z0-9_-]{3,100}', resource_prefix) is None:
            raise ValueError('Docker 资源前缀必须符合 tf-[A-Za-z0-9_-]{3,100}')
        self.name = resource_prefix if resource_prefix is not None else 'tf-' + run_id
        self.network = self.name + '-net'
        self.dependency_volume = self.name + '-node-modules'
        self.resolved_image_ids = None
        self._browser_command = None
        self._browser_image_index = None
        self._started = False
        self.command_only = False
        self.actual_digest = ''
        # close() 未能删除的 Docker 资源；只作报告披露，不改变调用方成功/失败语义。
        self.cleanup_errors = []
        self._close_errors = []
        self.cleanup_retry_delays = None

    async def docker(self, *args, check=True, output_limit=100_000):
        """通过无 shell 的 Docker CLI 调用执行一条受控命令。"""
        result = await process(['docker', *args], self.profile.timeout_seconds, output_limit=output_limit)
        if check and not result['passed']:
            raise RuntimeError(f'Docker 命令执行失败（退出码 {result["exit_code"]}）：' + result['output'][-1500:])
        return result

    def _environment_digest(self, image_ids):
        if self.command_only:
            return digest({'profile': self.profile.model_dump(), 'image_ids': image_ids, 'mode': 'command'})
        return digest({'profile': self.profile.model_dump(), 'image_ids': image_ids})

    def _bind_image_ids(self, image_ids):
        self.resolved_image_ids = {'app': image_ids[0]}
        if not self.command_only:
            self.resolved_image_ids['browser'] = image_ids[1]
        if not self.command_only and self._browser_command is not None:
            # CLI 在异步准备前已持有此列表；原位更新使首次启动及后续重启都使用同一 ID。
            self._browser_command[self._browser_image_index] = image_ids[1]

    @staticmethod
    def _valid_image_id(image_id):
        return type(image_id) is str and re.fullmatch(r'sha256:[0-9a-f]{64}', image_id) is not None

    async def _resolve_image_ids(self):
        """启动前只解析一次 tag，后续启动参数使用不可变镜像 ID。"""
        snapshot = self.workspace.require_repository_snapshot()
        self.workspace.check_frozen(snapshot)
        tags = [self.profile.image] if self.command_only else [self.profile.image, self.profile.browser_image]
        info = await self.docker('image', 'inspect', *tags)
        images = json.loads(info['output'])
        if type(images) is not list or len(images) != len(tags) or any(type(image) is not dict for image in images):
            raise RuntimeError('镜像 inspect 返回结构无效')
        image_ids = [image.get('Id') for image in images]
        if any(not self._valid_image_id(image_id) for image_id in image_ids):
            raise RuntimeError('镜像 inspect 未返回完整的 app/browser 镜像 ID')
        self._bind_image_ids(image_ids)
        return self._environment_digest(image_ids)

    async def inspect_images(self, *, runtime=False):
        """启动前解析 tag，运行期核对实际容器，返回本次采样摘要。"""
        if not runtime and not self._started:
            if self.resolved_image_ids is None:
                self.actual_digest = await self._resolve_image_ids()
            else:
                self.actual_digest = self._environment_digest([self.resolved_image_ids['app']] if self.command_only
                    else [self.resolved_image_ids['app'], self.resolved_image_ids['browser']])
            return self.actual_digest
        # 即使 runner 刚在审批恢复时重建，最终门禁也不得回退到 tag 或旧缓存。
        self.actual_digest = ''
        names = (self.name,) if self.command_only else (self.name, self.name+'-browser')
        info = await self.docker('container', 'inspect', *names)
        records = json.loads(info['output'])
        if type(records) is not list or len(records) != len(names) or any(type(record) is not dict for record in records):
            raise RuntimeError('运行期 app/browser 容器 inspect 返回结构无效')
        image_ids = []
        for name, record in zip(names, records):
            labels = (record.get('Config') or {}).get('Labels') or {}
            running = (record.get('State') or {}).get('Running') is True
            networks = (record.get('NetworkSettings') or {}).get('Networks') or {}
            if (not self._valid_image_id(record.get('Image')) or not running
                    or record.get('Name') != '/'+name
                    or type(record.get('Id')) is not str or not record['Id']
                    or labels.get('tracefix.run') != self.run_id
                    or self.network not in networks
                    or (record.get('HostConfig') or {}).get('NetworkMode') != self.network):
                raise RuntimeError(f'运行期 {name} 容器身份或状态不匹配')
            image_ids.append(record['Image'])
        if self.resolved_image_ids is None:
            self._bind_image_ids(image_ids)
        self._started = True
        self.actual_digest = self._environment_digest(image_ids)
        return self.actual_digest

    def prepare_mountpoints(self):
        """只核对 export 已冻结的空挂载目录，不在启动时补建。"""
        self.workspace.prepare_mountpoints()

    async def start(self, source_manifest):
        """创建内部网络和只读应用容器，然后执行健康检查。"""
        snapshot = self.workspace.require_repository_snapshot()
        if digest(snapshot) != source_manifest:
            raise PermissionError('沙箱请求与绑定仓库快照摘要不一致')
        self.prepare_mountpoints()
        self.workspace.check_frozen(snapshot)
        if self.resolved_image_ids is None:
            await self._resolve_image_ids()
        self._started = True
        await self.docker('network', 'create', '--internal', '--label', 'tracefix.run='+self.run_id,
                          *owner_label_args(), self.network)
        await self.docker('volume', 'create', '--label', 'tracefix.run='+self.run_id,
                          *owner_label_args(), self.dependency_volume)
        if self.profile.commands.get('prepare'):
            try:
                await self.docker('run', '--rm', '--name', self.name+'-prepare',
                    '--network', self.network, '--label', 'tracefix.run='+self.run_id, *owner_label_args(),
                    '--user', container_user(), '--cap-drop=ALL', '--security-opt=no-new-privileges',
                    '--pids-limit=128', '--memory=1g', '--cpus=2', '--read-only',
                    '--tmpfs', '/tmp:rw,nosuid,size=128m,mode=1777',
                    '--mount', bind_mount(self.workspace.root),
                    '--mount', 'type=volume,src='+self.dependency_volume+',dst=/app/node_modules',
                    '-e', 'HOME=/tmp', '-e', 'npm_config_cache=/tmp/npm-cache',
                    '-e', 'TRACEFIX_SOURCE='+source_manifest,
                    self.resolved_image_ids['app'], *self.profile.commands['prepare'])
                self.workspace.check_frozen(snapshot)
            except BaseException:
                await self.close()
                raise
        entrypoint = ['--entrypoint', 'node'] if self.command_only else []
        command = ['--input-type=module', '-e', 'setInterval(()=>{}, 1000)'] if self.command_only else self.profile.commands['start']
        await self.docker('run', '-d', '--name', self.name, '--network', self.network, '--network-alias', 'app',
            '--label', 'tracefix.run='+self.run_id, *owner_label_args(), '--user', container_user(),
            '--cap-drop=ALL', '--security-opt=no-new-privileges', '--pids-limit=128', '--memory=1g', '--cpus=2',
            '--read-only', '--tmpfs', '/tmp:rw,nosuid,size=128m,mode=1777',
            '--tmpfs', '/app/dist:rw,nosuid,size=128m,mode=1777',
            '--mount', bind_mount(self.workspace.root),
            '--mount', 'type=volume,src='+self.dependency_volume+',dst=/app/node_modules,readonly',
            '-e', 'NODE_PATH=/deps/node_modules', '-e', 'TRACEFIX_SOURCE='+source_manifest,
            *entrypoint, self.resolved_image_ids['app'], *command)
        if self.command_only:
            await self.inspect_images(runtime=True)
            return {'passed': True}
        return await self.health()

    async def start_commands(self, source_manifest):
        """准备命令沙箱；构建失败的源码不需要先启动应用或浏览器。"""
        self.command_only = True
        return await self.start(source_manifest)

    async def command(self, name):
        """在应用容器内执行配置中的非启动命令。"""
        if name not in self.profile.commands or name == 'start':
            raise PermissionError("未知的命令模板")
        options = {'output_limit': None} if self.command_only else {}
        result = await self.docker('exec', self.name, *self.profile.commands[name], check=False, **options)
        return result

    async def health(self):
        """从容器内部轮询健康端点，验证应用可达性。"""
        url = f'http://127.0.0.1:{self.profile.port}{self.profile.health_path}'
        # Static host-owned program; the URL is passed as an argv value.
        code = "let ok=false;for(let i=0;i<30;i++){try{const r=await fetch(process.argv[1]);if(r.ok){ok=true;break}}catch{}await new Promise(r=>setTimeout(r,500))}if(!ok)process.exit(1);console.log('健康检查通过')"
        return await self.docker('exec', self.name, 'node', '--input-type=module', '-e', code, url, check=False)

    async def version(self):
        """读取应用报告的源清单，用于确认挂载源码版本。"""
        url = f'http://127.0.0.1:{self.profile.port}{self.profile.version_path}'
        r = await self.docker('exec', self.name, 'node', '--input-type=module', '-e',
            "console.log(await (await fetch(process.argv[1])).text())", url)
        return json.loads(r['output'])['source_manifest']

    async def rebuild(self):
        """执行构建并重启服务，使补丁后的进程重新加载。"""
        result = await self.command('build')
        if self.command_only:
            return result
        if result['passed']:
            # A new server process is required after a server-side patch.
            await self.docker('restart', self.name)
            result['health'] = await self.health()
            result['passed'] = result['passed'] and result['health']['passed']
        return result

    async def close(self):
        """幂等地清理本 Run 的容器、依赖卷和专用网络；docker 清理失败记入 cleanup_errors，不抛出。"""
        try:
            # 重试共享时间额度：持续失败时不拖过 RunServices 的 10 秒关闭上限。
            deadline = asyncio.get_running_loop().time() + CLOSE_RETRY_BUDGET
            names = (self.name, self.name+'-browser', self.name+'-prepare')
            errors = await remove_containers(self.docker, names)
            # 按 Run 标签兜底：Playwright 验收等 --rm 容器可能仍未退出。
            listed = await _cleanup_call(self.docker, ('ps', '-aq', '--filter', 'label=tracefix.run='+self.run_id))
            if listed['passed']:
                errors += await remove_containers(self.docker,
                    [item for item in listed['output'].split() if _CONTAINER_ID.fullmatch(item)])
            else:
                # 无法重新列举时，上次按 id 记录的残留无法确认已消失，继续保留。
                errors += [error for error in self._close_errors
                           if error['resource'] == 'container' and error['name'] not in names]
            for remove, name in ((remove_volume, self.dependency_volume), (remove_network, self.network)):
                error = await remove(self.docker, name, delays=self.cleanup_retry_delays, deadline=deadline)
                errors += [] if error is None else [error]
            # 本次结果取代上次 close 的条目；_rebind 继承来的其他 runner 条目原样保留。
            self.cleanup_errors = [error for error in self.cleanup_errors if error not in self._close_errors] + errors
            self._close_errors = errors
        finally:
            # continuation 可复用固定镜像 ID 重新启动；最终 runtime=True 仍须读取真实容器。
            self._started = False
            self.actual_digest = ''

    def browser_command(self):
        """组装使用同一内部网络的无特权浏览器容器命令。"""
        if self._browser_command is not None:
            return self._browser_command
        command = ['docker', 'run', '--rm', '-i', '--init', '--network', self.network,
                '--name', self.name+'-browser', '--label', 'tracefix.run='+self.run_id, *owner_label_args(),
                '--user', 'pwuser', '--cap-drop=ALL',
                '--security-opt=no-new-privileges', '--pids-limit=256', '--memory=1g', '--cpus=2',
                '--read-only', '--tmpfs', '/tmp:rw,nosuid,size=512m,mode=1777']
        self._browser_image_index = len(command)
        # 未解析时保留空参数而非 tag，禁止绕过准备流程提前启动浏览器。
        image_id = self.resolved_image_ids['browser'] if self.resolved_image_ids else ''
        command += [image_id, '--headless', '--isolated', '--no-sandbox',
                '--browser', 'chromium', '--viewport-size', '1280x800', '--image-responses', 'allow',
                '--snapshot-mode', 'full', '--block-service-workers',
                '--allowed-origins', ';'.join(self.profile.allowed_origins)]
        self._browser_command = command
        return command
