import assert from 'node:assert/strict';
import { execFileSync, spawn } from 'node:child_process';
import { once } from 'node:events';
import { mkdtemp, readFile, realpath, rm } from 'node:fs/promises';
import os from 'node:os';
import path from 'node:path';
import { createInterface } from 'node:readline';
import { fileURLToPath } from 'node:url';

const root = fileURLToPath(new URL('../../../', import.meta.url));

export async function startWorkbench({ empty = false } = {}) {
  const folder = await realpath(await mkdtemp(path.join(os.tmpdir(), 'ledger-workbench-')));
  const file = path.join(folder, 'fixture.json');
  const env = {
    PATH: process.env.PATH, HOME: folder, LANG: 'en_US.UTF-8', TZ: 'Asia/Shanghai',
    LAZY_LEDGER_HOME: folder, LAZY_LEDGER_FILE: file, PYTHONDONTWRITEBYTECODE: '1',
    GIT_CONFIG_GLOBAL: os.devNull, GIT_CONFIG_NOSYSTEM: '1', GIT_TERMINAL_PROMPT: '0', GIT_ALLOW_PROTOCOL: 'file',
  };
  const cli = path.join(root, 'scripts/ledger_tool.py');
  let server;
  async function close() {
    if (server && server.exitCode === null && server.signalCode === null) {
      const exited = once(server, 'exit');
      server.kill();
      await exited;
    }
    await rm(folder, { recursive: true, force: true });
  }
  try {
    const seed = empty ? [cli, 'init', '--ledger', file, '--git-mode', 'off'] :
      [path.join(root, 'tests/workbench_fixture.py'), folder];
    execFileSync('python3', seed, { env });
    const context = JSON.parse(execFileSync('python3', [cli, 'context', '--task', 'record', '--ledger', file], { env }));
    assert.equal(context.git.mode, 'off');
    assert.equal(context.profile_path, path.join(folder, 'fixture-runtime', 'user-profile.md'));
    assert.match(await readFile(context.profile_path, 'utf8'), /lazy-ledger-profile:start/);
    server = spawn('python3', [cli, 'serve', '--ledger', file, '--host', '127.0.0.1', '--port', '0'],
      { env, stdio: ['ignore', 'pipe', 'inherit'] });
    const stdout = createInterface({ input: server.stdout });
    const line = await Promise.race([
      once(stdout, 'line', { signal: AbortSignal.timeout(10000) }).then(([value]) => value),
      once(server, 'exit').then(([code]) => { throw Error('Workbench server exited: ' + code); }),
    ]);
    stdout.close();
    const { url, ledger } = JSON.parse(line);
    assert.equal(ledger, file);
    assert.equal(new URL(url).hostname, '127.0.0.1');
    return { folder, file, origin: new URL(url).origin, close };
  } catch (error) {
    await close();
    throw error;
  }
}
