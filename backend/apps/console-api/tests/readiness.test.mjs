import test from 'node:test';
import assert from 'node:assert/strict';
import {createApi} from '../server/api.mjs';
import {createReadiness} from '../server/readiness.mjs';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import {build} from 'esbuild';
import {fileURLToPath} from 'node:url';

const names = ['python_runtime', 'model_config', 'postgres', 'docker', 'acceptance_runner', 'sdk_config', 'sdk_worker'];
const available = () => Object.fromEntries(names.map(name => [name, {ready: true, code: 'OK'}]));
const noBridge = () => {throw new Error('unexpected control-plane operation');};

test('readiness is public, documented and returns 200 only when dependencies are ready', async t => {
  const readiness = createReadiness({bridge: async op => {assert.equal(op, 'readiness'); return {ready: true};},
    projectRoot: process.cwd(), execute: (_command, args, options, callback) => {
      assert.ok(args.includes('tracefix.service.readiness'));
      assert.equal(options.timeout, 12000);
      callback(null, JSON.stringify(available()));
    }});
  const app = await createApi({bridge: noBridge, controller: {}, token: 'secret', readiness});
  t.after(() => app.close());
  const response = await app.inject({url: '/ready'});
  assert.equal(response.statusCode, 200);
  assert.equal(response.headers['cache-control'], 'no-store');
  assert.equal(response.json().ready, true);
  assert.equal(Object.keys(response.json().checks).length, 8);
  assert.deepEqual(app.swagger().paths['/ready'].get.security, []);
  assert.ok(app.swagger().paths['/ready'].get.responses['503']);
  assert.equal((await app.inject({url: '/api/v1/tasks'})).statusCode, 401);
});

test('dependency failure gives 503, safe reason codes and recovers on the next request', async t => {
  let failing = true;
  const readiness = createReadiness({bridge: async () => ({ready: true}), projectRoot: process.cwd(),
    execute: (_command, _args, _options, callback) => {
      const checks = available();
      if (failing) checks.postgres = {ready: false, code: 'POSTGRES_UNAVAILABLE', message: 'private-password'};
      callback(null, JSON.stringify(checks));
    }});
  const app = await createApi({bridge: noBridge, controller: {}, readiness});
  t.after(() => app.close());
  const response = await app.inject({url: '/ready'});
  assert.equal(response.statusCode, 503);
  assert.equal(response.headers['retry-after'], '5');
  assert.deepEqual(response.json().checks.postgres, {ready: false, code: 'POSTGRES_UNAVAILABLE'});
  assert.ok(!response.body.includes('private-password'));
  failing = false;
  assert.equal((await app.inject({url: '/ready'})).statusCode, 200);
});

test('database failure and Python timeout fail closed without error details', async t => {
  const readiness = createReadiness({bridge: async () => {throw new Error('private-database-path');},
    projectRoot: process.cwd(), execute: (_command, _args, _options, callback) => {
      callback(Object.assign(new Error('private-secret'), {killed: true}));
    }});
  const app = await createApi({bridge: noBridge, controller: {}, readiness});
  t.after(() => app.close());
  const response = await app.inject({url: '/ready'});
  assert.equal(response.statusCode, 503);
  assert.equal(response.json().checks.console_database.code, 'CONSOLE_DATABASE_UNAVAILABLE');
  assert.equal(response.json().checks.python_runtime.code, 'CHECK_TIMEOUT');
  assert.ok(!response.body.includes('private-'));
});

test('concurrent requests share one probe and malformed or incomplete output fails closed', async () => {
  let calls = 0, finish;
  const readiness = createReadiness({bridge: async () => ({ready: true}), projectRoot: process.cwd(),
    execute: (_command, _args, _options, callback) => {calls++; finish = callback;}});
  const first = readiness(), second = readiness();
  assert.equal(first, second);
  assert.equal(calls, 1);
  finish(null, '{"python_runtime":{"ready":true,"code":"OK"}}');
  const result = await first;
  assert.equal(result.ready, false);
  assert.equal(result.checks.postgres.ready, false);
  const third = readiness();
  finish(null, 'not JSON');
  assert.equal((await third).ready, false);
});

test('an absent or failed probe cannot make readiness succeed', async t => {
  for (const readiness of [undefined, async () => {throw new Error('private-key');}]) {
    const app = await createApi({bridge: noBridge, controller: {}, readiness});
    t.after(() => app.close());
    const response = await app.inject({url: '/ready'});
    assert.equal(response.statusCode, 503);
    assert.equal(response.json().checks.probe.code, 'READINESS_UNAVAILABLE');
    assert.ok(!response.body.includes('private-key'));
  }
});

test('readiness checks the live console database and preserves the health endpoint', async t => {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'tracefix-ready-'));
  const projectsPath = path.join(root, 'projects.yaml');
  fs.writeFileSync(projectsPath, '{"projects":[]}');
  const projectRoot = fileURLToPath(new URL('../../../../', import.meta.url));
  const bundle = await build({entryPoints: [path.join(projectRoot, 'backend/packages/console-service/src/dispatch.ts')],
    bundle: true, platform: 'node', format: 'esm', write: false});
  const {createConsoleService} = await import('data:text/javascript;base64,' +
    Buffer.from(bundle.outputFiles[0].text).toString('base64'));
  const service = createConsoleService({projectsPath, dataRoot: root});
  let closed = false;
  t.after(() => {if (!closed) service.close(); fs.rmSync(root, {recursive: true, force: true});});
  const readiness = createReadiness({bridge: async op => service(op), projectRoot: process.cwd(),
    execute: (_command, _args, _options, callback) => callback(null, JSON.stringify(available()))});
  const app = await createApi({bridge: noBridge, controller: {}, readiness, legacyHandler: async (_req, res) => {
    res.writeHead(200, {'content-type': 'application/json'}); res.end('{"ok":true}');
  }});
  t.after(() => app.close());
  assert.equal((await app.inject({url: '/ready'})).statusCode, 200);
  service.close(); closed = true;
  assert.equal((await app.inject({url: '/ready'})).statusCode, 503);
  assert.deepEqual((await app.inject({url: '/health'})).json(), {ok: true});
});
