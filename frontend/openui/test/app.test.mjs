import { test, before, after } from 'node:test';
import assert from 'node:assert/strict';
import { mkdtemp, rm, readFile } from 'node:fs/promises';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { execFileSync, spawn } from 'node:child_process';
import { once } from 'node:events';
import { chromium, expect } from '@playwright/test';

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../../..');
const python = process.env.LAZY_PYTHON || 'python3';
let folder, ledger, server, browser, url;
before(async () => {
  folder = await mkdtemp(path.join(os.tmpdir(), 'ledger-app-test-'));
  ledger = execFileSync(python, [path.join(root, 'tests/app_fixture.py'), folder], {encoding:'utf8'}).trim();
  server = spawn(python, [path.join(root, 'scripts/ledger_tool.py'), 'app', '--ledger', ledger]);
  url = await new Promise((resolve, reject) => {
    let output = '', errors = '';
    const timer = setTimeout(() => reject(new Error('App startup timed out: ' + errors)), 10000);
    server.stderr.on('data', data => {errors += data;});
    server.on('error', error => {clearTimeout(timer); reject(error);});
    server.on('exit', () => {if (!url) {clearTimeout(timer); reject(new Error(errors));}});
    server.stdout.on('data', data => {
      output += data;
      if (output.includes('\n')) {clearTimeout(timer); resolve(JSON.parse(output.split('\n')[0]).url);}
    });
  });
  browser = await chromium.launch({channel:process.env.OPENUI_TEST_BROWSER || 'chrome', headless:true});
});
after(async () => {
  await browser?.close();
  if (server?.exitCode === null) {server.kill('SIGINT'); await once(server, 'exit');}
  if (folder) await rm(folder, {recursive:true, force:true});
});
async function openPage(options) {
  const page = await browser.newPage(options);
  await page.goto(url);
  await expect(page.locator('#save')).toBeEnabled();
  return page;
}
async function save(page, amount, merchant) {
  await page.locator('#amount').fill(amount);
  await page.locator('#merchant').fill(merchant);
  await page.locator('#save').click();
  await expect(page.locator('#notice')).toContainText('已保存到账本');
  await expect(page.locator('#save')).toBeEnabled();
}
const book = async () => JSON.parse(await readFile(ledger, 'utf8'));

test('record, search, edit, delete and undo through the visible application', async () => {
  const page = await openPage();
  const errors = []; page.on('pageerror', error => errors.push(error.message));
  await save(page, '12.50', '浏览器测试餐厅');
  assert.equal((await book()).transactions.filter(r => r.merchant === '浏览器测试餐厅').length, 1);
  await page.locator('#search').fill('浏览器测试餐厅');
  await page.locator('#filters button[type=submit]').click();
  await expect(page.locator('#rows .row')).toHaveCount(1);
  await page.locator('#rows .row').click();
  await page.locator('#edit-row').click();
  await expect(page.locator('#amount')).toHaveValue('12.50');
  await save(page, '16.80', '浏览器测试餐厅');
  assert.equal((await book()).transactions.find(r => r.merchant === '浏览器测试餐厅').amount, 16.8);
  await page.locator('#rows .row').click();
  page.once('dialog', dialog => dialog.accept());
  await page.locator('#delete-row').click();
  await expect(page.locator('#notice')).toContainText('记录已删除');
  await expect(page.locator('#rows .row')).toHaveCount(0);
  page.once('dialog', dialog => dialog.accept());
  await page.locator('#undo').click();
  await expect(page.locator('#notice')).toContainText('已撤销');
  await expect(page.locator('#rows .row')).toHaveCount(1);
  assert.deepEqual(errors, []);
  await page.close();
});

test('old page keeps draft and cannot overwrite newer ledger state', async () => {
  const first = await openPage(), other = await openPage();
  await first.locator('#amount').fill('21.10');
  await first.locator('#merchant').fill('保留的输入');
  await save(other, '7.20', '另一个窗口');
  await first.locator('#save').click();
  await expect(first.locator('#notice')).toContainText('账本或记账规则已更新');
  await expect(first.locator('#amount')).toHaveValue('21.10');
  assert.equal((await book()).transactions.filter(r => r.merchant === '保留的输入').length, 0);
  await first.locator('#refresh').click();
  await expect(first.locator('#rows')).toContainText('另一个窗口');
  await first.locator('#save').click();
  await expect(first.locator('#notice')).toContainText('已保存到账本');
  await first.close(); await other.close();
});

test('lost response is retried with the same operation and never duplicates', async () => {
  const page = await openPage();
  await page.route('**/api/mutate', async route => {
    await route.fetch(); // Server committed; simulate losing the response.
    await route.abort();
  }, {times:1});
  await page.locator('#amount').fill('31.60');
  await page.locator('#merchant').fill('网络重试测试');
  await page.locator('#save').click();
  await expect(page.locator('#retry')).toBeVisible();
  await expect(page.locator('#retry')).toBeEnabled();
  page.once('dialog', dialog => dialog.accept());
  await page.reload();
  await expect(page.locator('#merchant')).toHaveValue('网络重试测试');
  await page.locator('#retry').click();
  await expect(page.locator('#notice')).toContainText('已保存到账本');
  assert.equal((await book()).transactions.filter(r => r.merchant === '网络重试测试').length, 1);
  await page.close();
});

test('editing preserves explicit categories and refresh never silently rebases a stale edit', async () => {
  const first = await openPage();
  await first.locator('input[value=income]').check();
  await first.locator('#category').selectOption('理财');
  await save(first, '45.10', '编辑冲突测试');
  const other = await openPage();
  for (const page of [first, other]) {
    await page.locator('#search').fill('编辑冲突测试');
    await page.locator('#filters button[type=submit]').click();
    await expect(page.locator('#rows .row')).toHaveCount(1);
    await page.locator('#rows .row').click();
    await page.locator('#edit-row').click();
    await expect(page.locator('#category')).toHaveValue('理财');
  }
  await save(other, '48.20', '编辑冲突测试');
  await first.locator('#amount').fill('49.30');
  await first.locator('#refresh').click();
  await expect(first.locator('#rows')).toContainText('48.20');
  await first.locator('#save').click();
  await expect(first.locator('#notice')).toContainText('取消后重新打开');
  await expect(first.locator('#amount')).toHaveValue('49.30');
  assert.equal((await book()).transactions.find(r => r.merchant === '编辑冲突测试').amount, 48.2);
  first.once('dialog', dialog => dialog.accept());
  await first.locator('#cancel-edit').click();
  await first.close(); await other.close();
});

test('transfer does not count as spending and source text stays inert on narrow screens', async () => {
  const page = await openPage({viewport:{width:390,height:844}});
  const expense = await page.locator('#expense').innerText();
  await page.locator('input[value=transfer]').check();
  await page.locator('#account').selectOption('cash');
  await page.locator('#to-account').selectOption('bank');
  await save(page, '20', '<img src=x onerror=window.injected=true>');
  assert.equal(await page.locator('#expense').innerText(), expense);
  assert.equal(await page.evaluate(() => window.injected), undefined);
  assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true);
  await expect(page.locator('#rows')).toContainText('<img src=x onerror=window.injected=true>');
  if (process.env.APP_SCREENSHOT) await page.screenshot({path:process.env.APP_SCREENSHOT, fullPage:true});
  await page.close();
});
