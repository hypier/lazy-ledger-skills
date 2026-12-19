// Packaged V5 and the real HTTP service, no simulated responses.
import { test, before, after } from 'node:test';
import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import path from 'node:path';
import { chromium, expect } from '@playwright/test';
import { startWorkbench } from './workbench-fixture.mjs';

let browser;
before(async () => {
  browser = await chromium.launch({ channel: process.env.OPENUI_TEST_BROWSER || 'chrome', headless: true,
    args: ['--disable-background-networking', '--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1'] });
});
after(async () => browser?.close());

const button = (scope, name) => scope.getByRole('button', { name, exact: true });
const field = (scope, name) => scope.getByLabel(name, { exact: true });
const nav = (page, name) => button(page.getByRole('navigation', { name: '账本导航' }), name);
const table = page => page.getByRole('table', { name: '流水明细' });

async function open(t, width, role) {
  const book = await startWorkbench({ empty: true });
  const page = await browser.newPage({ viewport: { width, height: width === 390 ? 844 : 900 },
    hasTouch: width === 390, serviceWorkers: 'block' });
  page.setDefaultTimeout(5000);
  const errors = [], requests = [];
  page.on('pageerror', e => errors.push(e.message));
  page.on('response', r => { if (r.status() >= 400) errors.push(r.status() + ' ' + r.url()); });
  await page.route('**/*', route => {
    const req = route.request(), url = new URL(req.url());
    if (url.origin !== book.origin) return route.abort();
    if (req.method() !== 'GET') requests.push({ path: url.pathname, body: req.postDataJSON() });
    return route.continue();
  });
  t.after(async () => {
    await page.close();
    await book.close();
    assert.deepEqual(errors, []);
  });
  const api = async (route, body) => {
    const response = await fetch(book.origin + '/api/' + route, { redirect: 'error',
      ...(body && { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) }) });
    const data = await response.json();
    assert.equal(response.status, 200, JSON.stringify(data.error));
    return data;
  };
  const write = async (route, body) => {
    const { revision, write_token } = await api('view');
    return api(route, { ...body, expected_revision: revision, context_token: write_token,
      operation_id: crypto.randomUUID() });
  };
  await write('accounts', { id: 'work', type: 'bank', name: '工行工作卡', opening: 50000, role });
  await write('accounts', { id: 'family', type: 'bank', name: '家庭卡', opening: 0 });
  const capture = async (name, fullPage = false) => {
    assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
    if (process.env.OPENUI_SCREENSHOT_DIR) await page.screenshot({
      path: path.join(process.env.OPENUI_SCREENSHOT_DIR, name + '-' + width + '.png'), fullPage,
    });
  };
  return { book, page, api, write, requests, capture, dialog: page.getByRole('dialog') };
}

for (const width of [1280, 390]) test('packaged split, attribution, drills and settlement at ' + width, async t => {
  const { book, page, api, requests, capture, dialog } = await open(t, width);
  await page.goto(book.origin + '/app#accounts');
  await button(page, '设置账户用途').click();
  await dialog.getByRole('combobox', { name: '选择账户', exact: true }).selectOption('work');
  await dialog.getByLabel('账户用途').selectOption('work');
  await button(dialog, '预览').click();
  await button(dialog, '确认更改').click();
  await expect(page.getByText('账户用途已更新。')).toBeVisible();
  await expect(page.getByRole('rowgroup', { name: '工作账户' })).toContainText('工行工作卡');
  await expect(page.getByRole('rowgroup', { name: '主账户' })).not.toContainText('工行工作卡');
  assert.equal(requests.at(-1).path, '/api/accounts/work');
  assert.equal(requests.at(-1).body.id, undefined);
  await button(page, '记一笔').click();
  const phrase = '5 万里面 3 万是收入，2 万是走账';
  await field(dialog, '一句话记账').fill(phrase);
  await button(dialog, '切换到表单').click();
  await field(dialog, '日期').fill('2026-11-28');
  await field(dialog, '性质').selectOption('transfer');
  await field(dialog, '账户').selectOption('work');
  await field(dialog, '转入账户').selectOption('family');
  await field(dialog, '金额').fill('50000');
  await button(dialog, '添加所得').click();
  await field(dialog, '第 1 项金额').fill('30000');
  await button(dialog, '添加代管').click();
  await field(dialog, '第 2 项金额').fill('20000');
  await capture('editor');
  const before = await readFile(book.file);
  await button(dialog, '预览拆分').click();
  await expect(dialog).toContainText('工作所得 · 未分配');
  assert.deepEqual(await readFile(book.file), before);
  assert.equal(requests.at(-1).body.original, phrase);
  await capture('preview');
  await button(dialog, '确认拆分').click();
  await expect(dialog).toContainText('已保存 1 笔流水');
  await button(dialog, '关闭').click();
  await nav(page, '总览').click();
  await field(page, '月份').selectOption('2026-11');
  await expect(page.locator('.wf-overview')).toContainText('¥30,000.00');
  await button(page, '工作资金').click();
  await expect(page.locator('.wf-hero dd')).toHaveText(['¥20,000.00', '¥50,000.00', '¥30,000.00']);
  await page.getByText('未分配', { exact: true }).click();
  await expect(table(page).locator('tbody tr')).toHaveCount(1);
  await button(table(page), '编辑').click();
  await field(dialog, '第 1 项金额').fill('20000');
  await field(dialog, '第 1 项成员').fill('本人');
  await button(dialog, '添加所得').click();
  await field(dialog, '第 3 项金额').fill('10000');
  await field(dialog, '第 3 项成员').fill('宝宝');
  await button(dialog, '预览拆分').click();
  await expect(dialog).toContainText('工作所得 · 宝宝');
  await button(dialog, '确认拆分').click();
  await expect(dialog).toContainText('流水已更新');
  assert.deepEqual(Object.keys(requests.at(-1).body).sort(), ['context_token', 'expected_revision', 'operation_id', 'splits']);
  await button(dialog, '完成').click();
  await page.goBack();
  await expect(page.locator('.wf-row').getByText('宝宝')).toBeVisible();
  await button(page, '隐藏金额').click();
  await expect(page.locator('main')).not.toContainText(/¥|本人|宝宝|工行工作卡|tx_/);
  await capture('privacy', true);
  await button(page, '显示金额').click();
  await button(page, '刷新账本').click();
  await expect(page.locator('.wf-row').getByText('宝宝')).toBeVisible();
  await capture('funds', true);
  await nav(page, '统计').click();
  await page.getByRole('tab', { name: '按成员' }).click();
  await expect(button(page, '查看宝宝的收入流水')).toContainText('10,000');
  await capture('stats', true);
  await button(page, '查看宝宝的收入流水').click();
  await table(page).locator('summary').click();
  await expect(table(page)).toContainText('计入收入 ¥10,000.00');
  await nav(page, '账户').click();
  await button(page, '工作资金').click();
  await button(page, '核销').click();
  await dialog.getByLabel('出账方式').selectOption('new');
  await dialog.getByLabel('出账账户').selectOption('family');
  await dialog.getByLabel('实际出账日期').fill('2026-12-01');
  await dialog.getByLabel('实际出账金额').fill('8000');
  await dialog.getByLabel('本次核销金额').fill('8000');
  await button(dialog, '预览').click();
  await capture('settlement');
  await button(dialog, '确认核销').click();
  await button(page, '查看 2026-12 的核销记录').click();
  await expect(page.locator('.wf-hero dd')).toHaveText(['¥12,000.00', '¥42,000.00', '¥30,000.00']);
  await page.getByText(/入账原单 tx_/).click();
  await table(page).locator('summary').click();
  await expect(table(page)).toContainText('12,000.00');
  await expect(page.locator('.v5-header')).toHaveCount(1);
  await expect(page.locator('.ve-pager')).toHaveCount(1);
  await capture('original', true);
  await page.goBack();
  await page.getByText(/实际出账 tx_/).click();
  await table(page).locator('summary').click();
  await expect(table(page)).toContainText('关联分项');
  assert.equal((await api('view?month=all')).transactions.total, 2);
});

test('real existing payment appends only 0.23, desktop and phone paging stay accessible', async t => {
  const { book, page, api, write, requests, capture, dialog } = await open(t, 390, 'work');
  const parts = [12000, 0.1, 0.25].map((amount, i) => ({ id: 's' + i, amount, kind: 'custody' }));
  const incoming = await write('record', { items: [{ amount: '12000.35', type: 'transfer', account: 'work',
    to_account: 'family', date: '2026-11-28', splits: parts }] });
  const links = parts.map(({ id, amount }) => ({ split_id: id, incoming_id: incoming.added[0].id, amount }));
  const paid = await write('record', { items: [{ type: 'expense', account: 'family', date: '2026-12-04',
    note: '合成代付', amount: '12000.33', custody_settlements: links.slice(0, 2) }] });
  await page.goto(book.origin + '/app#work_funds');
  await button(page, '核销').click();
  await dialog.getByText(/合成代付/).click();
  await expect(dialog).toContainText('剩余可核销 ¥0.23');
  await dialog.getByLabel('本次核销金额').fill('0.24');
  await expect(button(dialog, '预览')).toBeDisabled();
  await dialog.getByLabel('本次核销金额').fill('0.23');
  await button(dialog, '预览').click();
  await expect(dialog).toContainText('本次核销 ¥0.23');
  await capture('cents');
  await button(dialog, '确认核销').click();
  await expect(page.getByText('核销已保存。')).toBeVisible();
  assert.deepEqual(requests.map(r => r.path), ['/api/record/preview', '/api/transactions/' + paid.added[0].id]);
  for (const { body } of requests) assert.deepEqual(body.custody_settlements, [{ ...links[2], amount: '0.23' }]);
  const view = await api('view?month=all');
  assert.equal(view.transactions.rows[0].custody_settlements.length, 3);
  assert.equal(view.transactions.rows[0].custody_remaining, 0);
  assert.equal(view.work_funds.household_balance, 0.02);
  await write('record', { items: Array.from({ length: 26 }, (_, i) => ({
    type: 'expense', amount: i + 1, date: '2026-12-05', account: 'acc_cash', note: '合成分页' + i,
  })) });
  await nav(page, '流水').click();
  for (const width of [390, 1280]) {
    await page.setViewportSize({ width, height: 844 });
    await button(page, '下一页').click();
    await expect(page.locator('.ve-pager')).toContainText('第 2 页');
    await button(page, '上一页').click();
    await expect(page.locator('.ve-pager')).toContainText('第 1 页');
  }
});

async function importTransfer(write, api) {
  const statement = { provider: 'bank', expected_count: 1, expected_total: 50000,
    content: 'occurred_at,type,amount,account,to_account,source_transaction_id\n' +
      '2026-11-01T09:30:15,transfer,50000,work,family,DEMO-ICBC-1101\n' };
  const plan = await write('import', statement);
  assert.ok(plan.ready);
  await write('import', { ...statement, preview_token: plan.preview_token, apply: true });
  const [original] = (await api('view')).transactions.rows;
  return original;
}

for (const width of [390, 1366]) test('unassigned split placeholder and blank share one drill at ' + width, async t => {
  const { page, book, write, api, capture, dialog, requests } = await open(t, width, 'work');
  const original = await importTransfer(write, api);
  await page.goto(book.origin + '/app#transactions');
  await button(table(page), '编辑').click();
  await button(dialog, '添加所得').click();
  await field(dialog, '第 1 项金额').fill('10000');
  await field(dialog, '第 1 项成员').fill(width === 390 ? '未分配' : ' 未分配　');
  await button(dialog, '添加所得').click();
  await field(dialog, '第 2 项金额').fill('20000');
  await button(dialog, '添加代管').click();
  await field(dialog, '第 3 项金额').fill('20000');
  await button(dialog, '预览拆分').click();
  await expect(dialog.getByText('工作所得 · 未分配', { exact: true })).toHaveCount(2);
  await button(dialog, '确认拆分').click();
  await expect(dialog).toContainText('流水已更新');
  await button(dialog, '完成').click();
  await page.goto(book.origin + '/app#work_funds');
  const group = page.getByRole('region', { name: '工作所得' }).locator('.wf-row');
  await expect(group).toHaveText(['未分配¥30,000.00']);
  await capture('unassigned', true);
  const [preview, edit] = requests;
  assert.deepEqual(requests.map(r => r.path), ['/api/record/preview', '/api/transactions/' + original.id]);
  assert.deepEqual(preview.body.splits, edit.body.splits);
  assert.ok(edit.body.splits.every(part => !('member_id' in part)));
  const view = await api('view?month=2026-11');
  assert.equal(view.transactions.total, 1);
  const [row] = view.transactions.rows;
  assert.deepEqual(row.splits.map(s => s.id), edit.body.splits.map(s => s.id));
  assert.deepEqual(row.sources, original.sources);
  assert.equal(row.id, original.id);
  await button(page, '隐藏金额').click();
  await expect(page.locator('main')).not.toContainText(/¥|30,000/);
  await button(page, '显示金额').click();
  await group.click();
  await table(page).locator('summary').click();
  await expect(table(page)).toContainText('计入收入 ¥30,000.00');
  await expect(table(page)).toContainText('DEMO-ICBC-1101');
  await capture('unassigned-drill', true);
  await nav(page, '统计').click();
  await page.getByRole('tab', { name: '按成员' }).click();
  const member = button(page, '查看未分配的收入流水');
  await expect(member).toContainText('30,000');
  await capture('unassigned-member', true);
  await member.click();
  await table(page).locator('summary').click();
  await expect(table(page)).toContainText('计入收入 ¥30,000.00');
});

for (const width of [1280, 390]) test('bank source survives a long split and targeted undo at ' + width, async t => {
  const { page, book, write, api, capture, dialog } = await open(t, width, 'work');
  const original = await importTransfer(write, api);
  await page.goto(book.origin + '/app#transactions');
  await button(table(page), '编辑').click();
  for (let i = 1; i <= 10; i++) {
    await button(dialog, '添加所得').click();
    await field(dialog, '第 ' + i + ' 项金额').fill('3000');
    await field(dialog, '第 ' + i + ' 项成员').fill('合成成员' + i);
  }
  await button(dialog, '添加代管').click();
  await field(dialog, '第 11 项金额').fill('20000');
  await button(dialog, '预览拆分').scrollIntoViewIfNeeded();
  await expect(button(dialog, '预览拆分')).toBeInViewport();
  await capture('long-edit');
  await button(dialog, '预览拆分').click();
  await expect(dialog).toContainText('DEMO-ICBC-1101');
  await button(dialog, '确认拆分').scrollIntoViewIfNeeded();
  await expect(button(dialog, '确认拆分')).toBeInViewport();
  await button(dialog, '确认拆分').click();
  await expect(dialog).toContainText('流水已更新');
  await expect(dialog).toContainText('DEMO-ICBC-1101');
  const updated = await api('view');
  assert.equal(updated.transactions.total, 1);
  const [row] = updated.transactions.rows;
  for (const key of ['id', 'occurred_at', 'account_id', 'to_account_id', 'sources', 'amount']) {
    assert.deepEqual(row[key], original[key]);
  }
  assert.equal(row.splits.length, 11);
  await button(dialog, '撤销本次操作').click();
  await button(dialog, '确认撤销').click();
  await expect(dialog).toContainText('本次操作已撤销');
  assert.deepEqual((await api('view')).transactions.rows, [original]);
});
