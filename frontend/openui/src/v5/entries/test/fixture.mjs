import assert from 'node:assert/strict';
import { before, after } from 'node:test';
import { readFile, realpath } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { build } from 'esbuild';
import { chromium } from '@playwright/test';
import { startWorkbench } from '../../../../test/workbench-fixture.mjs';

let browser, js, css;
before(async () => {
  const bundle = await build({
    entryPoints: [fileURLToPath(new URL('./host.jsx', import.meta.url))],
    outfile: 'host.js', bundle: true, write: false,
    define: { 'process.env.NODE_ENV': '"production"' },
  });
  js = bundle.outputFiles.find(file => file.path.endsWith('.js')).text;
  css = bundle.outputFiles.find(file => file.path.endsWith('.css')).text + `
    body {margin: 0; font: 16px/1.5 system-ui; color: #151b2b}
    main {width: min(92%, 1512px); margin: auto}
    .test-head {display: flex; align-items: center; gap: 8px; flex-wrap: wrap; margin: 20px 0}
    .test-head h1 {margin: 0 auto 0 0; font-size: clamp(19px, 2vw, 30px)}
    .test-head button {border: none; background: #eaf7f2; color: #087759; padding: 8px; border-radius: 8px}
    .test-head button:last-child {background: #087759; color: white}
  `;
  browser = await chromium.launch({ channel: process.env.OPENUI_TEST_BROWSER || 'chrome',
    args: ['--disable-background-networking', '--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1'] });
});
after(async () => browser?.close());

export const button = (page, name) => page.getByRole('button', { name, exact: true });
export const field = (scope, name) => scope.getByLabel(name, { exact: true });
export const table = page => page.getByRole('table', { name: '流水明细' });
export const dialog = page => page.getByRole('dialog');
export const response = (page, pathname) => page.waitForResponse(res => new URL(res.url()).pathname === '/api/' + pathname);
export const drill = (page, month, filters = {}) => page.evaluate(args => window.drill(...args), [month, filters]);

export async function capture(page, name) {
  const fits = await page.evaluate(() => {
    const modal = document.querySelector('dialog[open]');
    return document.documentElement.scrollWidth <= innerWidth && (!modal || modal.scrollWidth <= modal.clientWidth);
  });
  assert.ok(fits, name);
  if (process.env.OPENUI_SCREENSHOT_DIR) await page.screenshot({
    path: path.join(process.env.OPENUI_SCREENSHOT_DIR, name + '-' + page.viewportSize().width + '.png'),
  });
}

export async function setup(t, width = 1280, empty = false) {
  // startWorkbench also checks the temporary profile, Git-off mode and the server's resolved book.
  const book = await startWorkbench({ empty });
  t.after(book.close);
  assert.equal(path.dirname(book.folder), await realpath(tmpdir()));
  assert.equal(await realpath(book.file), path.join(book.folder, 'fixture.json'));
  const page = await browser.newPage({ viewport: { width, height: width < 600 ? 844 : 940 }, serviceWorkers: 'block' });
  page.setDefaultTimeout(5000);
  const errors = [];
  const writes = [];
  page.on('pageerror', error => errors.push(error.message));
  page.on('request', request => {
    if (request.method() !== 'GET' && !request.url().endsWith('/preview')) writes.push(request.postDataJSON());
  });
  await page.route('**/*', route => {
    const url = new URL(route.request().url());
    if (url.origin !== book.origin) {
      errors.push('unexpected external request');
      return route.abort();
    }
    if (url.pathname === '/app/workbench.js') return route.fulfill({ body: js, contentType: 'text/javascript' });
    if (url.pathname === '/app/workbench.css') return route.fulfill({ body: css, contentType: 'text/css' });
    return route.continue();
  });
  t.after(async () => { await page.close(); assert.deepEqual(errors, []); });
  const ledger = async () => JSON.parse(await readFile(book.file, 'utf8'));
  const open = () => page.goto(book.origin + '/app');
  return { page, ledger, open, writes, origin: book.origin };
}
