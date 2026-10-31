import {execFile} from 'node:child_process';
import {existsSync} from 'node:fs';
import path from 'node:path';

const runtimeChecks = ['python_runtime', 'model_config', 'postgres', 'docker', 'acceptance_runner', 'sdk_config', 'sdk_worker'];
const codes = new Set(['OK', 'CHECK_TIMEOUT', 'PYTHON_RUNTIME_UNAVAILABLE', 'MODEL_CONFIG_INVALID',
  'POSTGRES_UNAVAILABLE', 'DOCKER_UNAVAILABLE', 'ACCEPTANCE_RUNNER_UNAVAILABLE', 'SDK_CONFIG_INVALID', 'SDK_WORKER_UNAVAILABLE']);

export function createReadiness({bridge, projectRoot, environment = process.env, execute = execFile, timeoutMs = 12000}) {
  let pending;
  const python = environment.TRACEFIX_PYTHON || (existsSync(path.join(projectRoot, '.venv',
    process.platform === 'win32' ? 'Scripts/python.exe' : 'bin/python')) ?
    path.join(projectRoot, '.venv', process.platform === 'win32' ? 'Scripts/python.exe' : 'bin/python') :
    process.platform === 'win32' ? 'py' : 'python3');

  async function inspect() {
    const checks = {};
    await Promise.all([
      Promise.resolve().then(() => bridge('readiness')).then(result => {
        checks.console_database = {ready: result?.ready === true,
          code: result?.ready === true ? 'OK' : 'CONSOLE_DATABASE_UNAVAILABLE'};
      }, () => {checks.console_database = {ready: false, code: 'CONSOLE_DATABASE_UNAVAILABLE'};}),
      new Promise(resolve => {
        const unavailable = code => Object.fromEntries(runtimeChecks.map(name => [name, {ready: false, code}]));
        const finish = (error, stdout) => {
          if (error) Object.assign(checks, unavailable(error.killed ? 'CHECK_TIMEOUT' : 'PYTHON_RUNTIME_UNAVAILABLE'));
          else {
            try {
              const result = JSON.parse(stdout);
              // 仅允许固定字段/原因码离开子进程；不转发 stderr 或异常正文。
              for (const name of runtimeChecks) {
                const item = result?.[name];
                const valid = typeof item?.ready === 'boolean' && codes.has(item.code) &&
                  (item.ready ? item.code === 'OK' : item.code !== 'OK');
                checks[name] = valid ? {ready: item.ready, code: item.code} :
                  {ready: false, code: 'PYTHON_RUNTIME_UNAVAILABLE'};
              }
            } catch {Object.assign(checks, unavailable('PYTHON_RUNTIME_UNAVAILABLE'));}
          }
          resolve();
        };
        try {
          execute(python, [...(python === 'py' ? ['-3.12'] : []), '-m', 'tracefix.service.readiness'], {
            cwd: projectRoot, windowsHide: true, timeout: timeoutMs, killSignal: 'SIGKILL', maxBuffer: 65536,
            env: {...environment, PYTHONIOENCODING: 'utf-8',
              PYTHONPATH: [path.join(projectRoot, 'backend/packages/agent/src'), environment.PYTHONPATH].filter(Boolean).join(path.delimiter)},
          }, finish);
        } catch (error) {finish(error);}
      }),
    ]);
    const ready = Object.values(checks).every(item => item.ready);
    return {ready, status: ready ? 'ready' : 'not_ready', scope: 'service_prerequisites', checks};
  }

  return () => {
    // 并发探针共享本次采样，完成后立即失效，不缓存已经恢复/失效的状态。
    if (!pending) pending = inspect().finally(() => {pending = undefined;});
    return pending;
  };
}
