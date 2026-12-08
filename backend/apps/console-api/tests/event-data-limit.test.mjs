import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import {createHash} from 'node:crypto';
import {DatabaseSync} from 'node:sqlite';
import {fileURLToPath} from 'node:url';
import {build} from 'esbuild';

// 对外证据上限为 16 MiB；构造略超过它的内部事件数据，复现历史 Run 内联巨大错误详情的情形。
const PUBLIC_EVIDENCE_LIMIT_BYTES = 16 * 1024 * 1024;
const OVERSIZED_PADDING_CHARS = PUBLIC_EVIDENCE_LIMIT_BYTES + 1024;

async function createFixture(context) {
  const repo = fileURLToPath(new URL('../../../../', import.meta.url));
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'tracefix-event-limit-'));
  const profiles = path.join(root, 'projects.yaml'), databasePath = path.join(root, 'console.sqlite3');
  fs.writeFileSync(profiles, JSON.stringify({projects: []}));
  const bundle = await build({entryPoints: [path.join(repo, 'backend/packages/console-service/src/dispatch.ts')], bundle: true, platform: 'node', format: 'esm', write: false});
  const {createConsoleService} = await import('data:text/javascript;base64,' + Buffer.from(bundle.outputFiles[0].text).toString('base64'));
  const service = createConsoleService({projectsPath: profiles, dataRoot: root, databasePath});
  context.after(() => {service.close(); fs.rmSync(root, {recursive: true, force: true});});
  const directory = path.join(root, 'artifacts', 'alpha', 'run_big'), index = {};
  fs.mkdirSync(directory, {recursive: true});
  const writeArtifact = (ref, value, label) => {
    const raw = Buffer.from(typeof value === 'string' ? value : JSON.stringify(value));
    fs.writeFileSync(path.join(directory, ref), raw);
    index[ref] = {'用途': label, SHA256: createHash('sha256').update(raw).digest('hex'), '字节数': raw.length};
    fs.writeFileSync(path.join(directory, '文件索引.json'), JSON.stringify(index));
  };
  const database = new DatabaseSync(databasePath);
  database.prepare('INSERT INTO console_runs VALUES (?,?)').run('big', JSON.stringify({id: 'big', projectId: 'alpha', agentRunId: 'run_big',
    reportRef: '0001_report.json', status: 'failed', startedAt: new Date().toISOString(), logs: []}));
  database.close();
  return {service, writeArtifact};
}

test('oversized internal event data still yields run detail and trace', async context => {
  const {service, writeArtifact} = await createFixture(context);
  writeArtifact('0001_report.json', {run_id: 'run_big', scope_id: 'alpha', evidence_refs: []}, '收尾_修复报告数据');
  writeArtifact('0002_report.html', '<p>report</p>', '收尾_修复报告');
  const finished = {type: 'run.finished', seq: 1, run_id: 'run_big', scope_id: 'alpha', phase: 'FINALIZE', at: 1,
    payload: {report_ref: '0001_report.json', html_ref: '0002_report.html', error_details: {exception_traceback: 'x'.repeat(OVERSIZED_PADDING_CHARS)}}};
  writeArtifact('0003_events.json', [finished], '收尾_完整事件数据');
  const detail = service('run', {id: 'big'});
  assert.ok(detail.artifacts.some(item => item.ref === '0002_report.html'));
  const events = service('run.trace', {id: 'big'});
  assert.equal(events.length, 1);
  assert.equal(events[0].type, 'run.finished');
});

test('oversized public evidence is still rejected', async context => {
  const {service, writeArtifact} = await createFixture(context);
  writeArtifact('0001_report.json', {run_id: 'run_big', scope_id: 'alpha', evidence_refs: ['0002_large.json']}, '收尾_修复报告数据');
  writeArtifact('0002_large.json', {padding: 'x'.repeat(OVERSIZED_PADDING_CHARS)}, '验证_公开证据');
  assert.throws(() => service('run', {id: 'big'}), /证据文件超出边界/);
});
