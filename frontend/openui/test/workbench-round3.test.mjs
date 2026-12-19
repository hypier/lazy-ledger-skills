import { test, before, after } from 'node:test';
import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import path from 'node:path';
import { chromium, expect } from '@playwright/test';
import { startWorkbench } from './workbench-fixture.mjs';

let browser, fixture;
before(async () => {
  fixture = await startWorkbench();
  browser = await chromium.launch({ channel: process.env.OPENUI_TEST_BROWSER || 'chrome', headless: true });
});
after(async () => {
  await browser?.close();
  await fixture?.close();
});
const button = (page, name) => page.getByRole('button', { name, exact: true });
const region = (page, name) => page.getByRole('region', { name, exact: true });
const snapshot = async page => (await page.request.get(fixture.origin + '/api/workbench?month=2026-11')).json();
const ledger = async book => JSON.parse(await readFile(book.file, 'utf8'));
async function newPage(t, width, book = fixture) {
  const page = await browser.newPage({ viewport: { width, height: width < 600 ? 844 : 960 } });
  page.setDefaultTimeout(6000);
  const errors = [];
  page.on('pageerror', error => errors.push(error.message));
  // Never exercise a real AI provider, even on a browser that has one installed.
  await page.addInitScript(() => Object.defineProperty(window, 'LanguageModel', { value: undefined, configurable: true }));
  await page.route('**/*', route => {
    if (new URL(route.request().url()).origin === book.origin) return route.continue();
    errors.push('unexpected external request');
    return route.abort();
  });
  t.after(async () => {
    await page.close();
    assert.deepEqual(errors, []);
  });
  return page;
}

async function capture(page, name) {
  const width = page.viewportSize().width;
  assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true, name);
  if (process.env.OPENUI_SCREENSHOT_DIR) await page.screenshot({
    path: path.join(process.env.OPENUI_SCREENSHOT_DIR, name + '-' + width + '.png'), fullPage: true,
  });
}

for (const width of [1280, 390]) test('five local pages without AI at ' + width + 'px', async t => {
  const page = await newPage(t, width);
  const before = await ledger(fixture);
  await page.goto(fixture.origin + '/app');
  await expect(page.getByRole('navigation').getByRole('button')).toHaveText(['总览', '流水', '账户', '统计', '体检']);
  await expect(region(page, '待办')).toContainText('待核对');
  await expect(region(page, '最近流水').getByRole('listitem')).toHaveCount(5);
  await expect(region(page, '当前资产负债')).not.toContainText('正在读取');
  await capture(page, 'overview');
  await button(page, '十一月交通').click();
  const rows = page.getByRole('table', { name: '流水明细' }).locator('tbody tr');
  await expect(rows).toHaveCount(1);
  await rows.locator('summary').press('Enter');
  await expect(rows.getByText(/流水编号 tx_fixture_november/)).toBeVisible();
  await capture(page, 'transactions');
  await button(page, '总览').click();
  await expect(region(page, '最近流水').getByRole('listitem')).toHaveCount(5);
  await button(page, '账户').click();
  await page.locator('summary').filter({ hasText: '信用卡' }).press('Enter');
  await expect(region(page, '当前资产负债')).toContainText('-¥20.01');
  await button(page, '核对详情').click();
  await expect(page.getByRole('table', { name: '账户余额' })).toContainText('测试银行确认余额');
  await capture(page, 'accounts');
  await button(page, '统计').click();
  await expect(region(page, '收支同环比')).toContainText('¥741.00');
  await expect(region(page, '成员收入')).toContainText('¥100.00');
  await expect(region(page, '预算')).toBeVisible();
  await page.getByRole('tab', { name: '按日期' }).press('ArrowRight');
  await expect(page.getByRole('tab', { name: '按类型' })).toBeFocused();
  await page.getByRole('tab', { name: '按类型' }).press('Home');
  await button(page, '在本机解读').click();
  await expect(region(page, 'AI 分析')).toContainText('没有可用的本机 AI');
  await capture(page, 'statistics');
  await button(page, '体检').click();
  await button(page, '检查账目').click();
  await expect(region(page, '账目体检')).toContainText('已检查 5 笔');
  await button(page, '查看支出变化').click();
  await expect(region(page, '月度支出体检')).toContainText('706.00');
  await button(page, '查看归集建议').click();
  await expect(page.getByLabel('归集内容')).toBeVisible();
  await expect(region(page, '待核对')).toContainText('退款待匹配');
  await capture(page, 'checkup');
  assert.deepEqual(await ledger(fixture), before);
});

test('empty local ledger recovers after load failure, saves once, and never falls back to unguarded deletion', async t => {
  const empty = await startWorkbench({ empty: true });
  t.after(empty.close);
  const page = await newPage(t, 390, empty);
  const deletes = [], writes = [];
  page.on('request', request => {
    if (request.method() === 'DELETE') deletes.push(new URL(request.url()).pathname);
    if (request.method() === 'POST' && request.url().endsWith('/transactions')) writes.push(request.postDataJSON());
  });
  await page.route('**/api/workbench?**', route => route.fulfill({ status: 503, body: 'offline' }), { times: 1 });
  await page.goto(empty.origin + '/app');
  await expect(page.getByRole('alert')).toContainText('无法读取本地账本');
  await button(page, '重新载入').click();
  await expect(region(page, '最近流水')).toContainText('还没有流水');
  await expect(region(page, '待办')).toContainText('没有待核对');
  await capture(page, 'empty');
  await button(page, '统计').click();
  await expect(button(page, '在本机解读')).toBeDisabled();
  await button(page, '记一笔').press('Enter');
  await expect(page.getByLabel('一句话记账')).toBeFocused();
  await page.keyboard.press('Escape');
  await expect(button(page, '记一笔')).toBeFocused();
  await button(page, '记一笔').click();
  await page.getByLabel('一句话记账').fill('午餐 23');
  await button(page, '预览流水').click();
  await button(page, '确认记入 1 笔').evaluate(node => { node.click(); node.click(); });
  await expect(button(page, '撤销本次操作')).toBeEnabled();
  const afterSave = await ledger(empty);
  assert.equal(afterSave.transactions.length, 1);
  assert.equal(writes.length, 1);
  assert.ok(writes[0].context_token && writes[0].operation_id);
  await button(page, '编辑').click();
  await button(page, '删除流水').click();
  const dialog = page.getByRole('dialog', { name: '删除流水' });
  await expect(dialog).toContainText('¥23.00');
  await expect(button(dialog, '取消')).toBeFocused();
  await capture(page, 'delete-confirmation');
  await button(dialog, '取消').click();
  assert.deepEqual(deletes, []);
  await button(page, '编辑').click();
  await button(page, '删除流水').click();
  const pending = page.waitForResponse(response => response.request().method() === 'DELETE');
  await button(dialog, '确认删除').click();
  const response = await pending;
  assert.deepEqual(deletes, ['/api/workbench/transactions/' + afterSave.transactions[0].id]);
  assert.ok(response.ok());
  await expect(button(page, '撤销本次操作')).toBeEnabled();
  assert.equal((await ledger(empty)).transactions.length, 0);
  await button(page, '撤销本次操作').click();
  await button(page, '确认撤销').click();
  await expect(page.getByText('本次操作已撤销。')).toBeVisible();
  assert.deepEqual((await ledger(empty)).transactions, afterSave.transactions);
});

test('live account balances, repayment drilldown and comparable periods use one book', async t => {
  const book = await startWorkbench({ empty: true });
  t.after(book.close);
  const page = await newPage(t, 390, book);
  const api = book.origin + '/api/';
  async function write(method, route, operation_id, params) {
    const { revision, write_token } = await (await page.request.get(api + 'workbench')).json();
    const response = await page.request.fetch(api + route, { method, data: {
      expected_revision: revision, context_token: write_token, operation_id, ...params,
    } });
    assert.equal(response.status(), 200, await response.text());
    return response.json();
  }
  await write('PATCH', 'accounts/acc_bank', 'opening', { opening: 670 });
  const receipt = await write('POST', 'record', 'sample', { items: [
    { date: '2024-11-15', type: 'income', amount: 300, account: 'acc_bank' },
    { date: '2024-11-16', type: 'expense', amount: 100, account: 'acc_bank' },
    { date: '2025-10-15', type: 'income', amount: 330, account: 'acc_bank' },
    { date: '2025-11-15', type: 'income', amount: 330, account: 'acc_bank' },
    { date: '2025-11-16', type: 'expense', amount: 120, account: 'acc_credit' },
    { date: '2025-11-18', type: 'transfer', note: '信用卡还款', amount: 20, account: 'acc_bank', to_account: 'acc_credit' },
  ] });
  assert.equal(receipt.count, 6);
  const before = await ledger(book);
  const queries = [];
  page.on('request', request => {
    const url = new URL(request.url());
    if (url.pathname.startsWith('/api/')) queries.push(url.pathname + url.search);
  });
  await page.goto(book.origin + '/app#book');
  const assets = region(page, '当前资产负债');
  await expect(assets.locator('dd')).toHaveText(['¥1,510.00', '¥100.00', '¥1,410.00']);
  await assets.locator('summary').click();
  await expect(assets).toContainText('-¥100.00');
  await capture(page, 'live-accounts');
  await button(page, '统计').click();
  const compare = region(page, '收支同环比');
  await expect(compare.getByRole('row').nth(1).getByRole('cell')).toHaveText(['¥330.00', '0%¥330.00', '10%¥300.00']);
  await expect(compare.getByRole('row').nth(2).getByRole('cell')).toHaveText(['¥120.00', '不可比¥0.00', '20%¥100.00']);
  await expect(compare).toContainText('2025-11-01 至 2025-11-30 对比 2024-11-01 至 2024-11-30');
  await page.getByRole('tab', { name: '按类型' }).click();
  const transfers = button(page, '查看账户转账流水');
  await expect(transfers).toContainText('¥20.00');
  await capture(page, 'live-statistics');
  await transfers.click();
  const rows = page.getByRole('table', { name: '流水明细' }).locator('tbody tr');
  await expect(rows).toHaveCount(1);
  await expect(rows).toContainText('信用卡还款');
  assert.equal(queries.filter(q => q === '/api/accounts').length, 1);
  assert.equal(queries.filter(q => q === '/api/summary?month=2025-11&compare=1&yoy=1').length, 1);
  assert.deepEqual(await ledger(book), before);
  t.diagnostic(JSON.stringify(queries));
});

test('contract: account and summary projections show credit, transfers, partial periods, zero and missing rates', async t => {
  const page = await newPage(t, 390);
  const book = await snapshot(page);
  const { revision, write_token, currency } = book;
  const version = { revision, write_token, currency };
  const totals = { income: 330, expense: 120, transfer: 20, refund: 0, net: 210 };
  const accounts = [
    { id: 'bank', name: '银行卡', type: 'bank', balance: 1510, opening_confirmed: true },
    { id: 'credit', name: '信用卡', type: 'credit', balance: -100, opening_confirmed: false },
  ];
  const report = {
    ...book.monthly_report, month: '2025-11', totals, count: 3, by_day: [], last_recorded: null,
    by_type: book.monthly_report.by_type.map(row => ({ ...row, amount: totals[row.id] || 0, count: totals[row.id] ? 1 : 0 })),
    transfers: { account: null, by_category: [{ category: '信用卡还款', total: 20, count: 1 }] },
  };
  await page.route('**/api/workbench?**', route => route.fulfill({ json: {
    ...book, month: '2025-11', months: ['2025-11'], totals, accounts, monthly_report: report,
    coverage: { ...book.coverage, last: '2025-11-15' }, raw_income: 330, by_income_member: { 成员甲: 330 },
    options: { ...book.options, accounts }, account_balance_groups: [{ id: 'other', label: '主账户', account_ids: ['bank', 'credit'], book_total: 1410 }],
  } }));
  await page.route('**/api/accounts', route => route.fulfill({ json: {
    ...version, accounts, unknown_openings: ['credit'], totals: { assets: 1510, liabilities: 100, net_assets: 1410 },
  } }));
  const period = month => ({ month, start: month + '-01', end: month + '-15' });
  const summary = {
    ...version, totals,
    comparison: { period: period('2025-11'), previous_period: period('2025-10'), previous_totals: { income: 330, expense: 0 },
      income_change_pct: 0, expense_change_pct: null },
    yoy: { current_period: period('2025-11'), period: period('2024-11'), income: 300, expense: 100, income_change_pct: 10, expense_change_pct: 20 },
  };
  const queries = [];
  await page.route('**/api/summary?**', route => {
    queries.push(Object.fromEntries(new URL(route.request().url()).searchParams));
    return route.fulfill({ json: summary });
  });
  await page.goto(fixture.origin + '/app#book');
  const assets = region(page, '当前资产负债');
  await expect(assets.locator('dd')).toHaveText(['¥1,510.00', '¥100.00', '¥1,410.00']);
  await assets.locator('summary').click();
  await expect(assets).toContainText('期初未确认');
  await expect(assets).toContainText('-¥100.00');
  await capture(page, 'contract-accounts');
  await button(page, '统计').click();
  await page.getByRole('tab', { name: '按类型' }).click();
  await expect(button(page, '查看账户转账流水')).toContainText('¥20.00');
  await expect(button(page, '查看信用卡还款流水')).toContainText('¥20.00');
  const compare = region(page, '收支同环比');
  await expect(compare.getByRole('row').nth(1).getByRole('cell')).toHaveText(['¥330.00', '0%¥330.00', '10%¥300.00']);
  await expect(compare.getByRole('row').nth(2).getByRole('cell')).toHaveText(['¥120.00', '不可比¥0.00', '20%¥100.00']);
  await expect(compare).toContainText('2025-11-01 至 2025-11-15 对比 2025-10-01 至 2025-10-15');
  await expect(compare).toContainText('2025-11-01 至 2025-11-15 对比 2024-11-01 至 2024-11-15');
  assert.deepEqual(queries, [{ month: '2025-11', compare: '1', yoy: '1' }]);
  await capture(page, 'contract-statistics');
  summary.yoy.income_change_pct = null;
  summary.yoy.expense_change_pct = 0;
  await button(page, '账户').click();
  await button(page, '统计').click();
  await expect(compare.getByRole('row').nth(1).getByRole('cell').last()).toHaveText('不可比¥300.00');
  await expect(compare.getByRole('row').nth(2).getByRole('cell').last()).toHaveText('0%¥100.00');
  summary.write_token = 'changed';
  await button(page, '账户').click();
  await button(page, '统计').click();
  await expect(compare.getByRole('alert')).toContainText('账本已更新');
  await expect(compare.getByRole('table')).toHaveCount(0);
});

test('contract: guarded delete rejects unconfirmed and stale requests, retries with one ID and undoes against fresh context', async t => {
  const page = await newPage(t, 1280);
  const initial = await snapshot(page);
  let book = initial;
  const row = initial.transactions.rows[0];
  const deletes = [], undos = [];
  let release;
  const gate = new Promise(resolve => { release = resolve; });
  t.after(release);
  await page.route('**/api/workbench?**', async route => {
    if (book.revision === initial.revision + 2) await gate;
    await route.fulfill({ json: book });
  });
  await page.route('**/api/workbench/transactions/*', route => {
    const request = route.request();
    const body = request.postDataJSON();
    deletes.push({ body, method: request.method(), path: new URL(request.url()).pathname });
    if (deletes.length === 1) return route.fulfill({ status: 400, json: { error: 'confirmation_required' } });
    if (deletes.length === 2) {
      book = { ...initial, revision: initial.revision + 1, write_token: 'changed' };
      return route.fulfill({ status: 409, json: { error: 'stale_revision' } });
    }
    if (deletes.length === 3) return route.abort('failed');
    book = { ...initial, revision: initial.revision + 2, write_token: 'deleted',
      transactions: { ...initial.transactions, rows: initial.transactions.rows.slice(1), total: 4 } };
    return route.fulfill({ json: { operation_id: body.operation_id, revision: book.revision,
      deleted: { id: row.id }, history: { state: 'queued' } } });
  });
  await page.route('**/api/undo', route => {
    const body = route.request().postDataJSON();
    undos.push({ method: route.request().method(), body });
    book = { ...initial, revision: initial.revision + 3, write_token: 'restored' };
    return route.fulfill({ json: { operation_id: body.operation_id, revision: book.revision,
      target_operation_id: body.target_operation_id, saved: true, changed: 1 } });
  });
  await page.goto(fixture.origin + '/app#ledger');
  const dialog = page.getByRole('dialog');
  async function remove() {
    await button(page, '编辑').first().click();
    await button(page, '删除流水').click();
    await expect(dialog).toContainText(row.id);
    await button(dialog, '确认删除').click();
  }
  await remove();
  await expect(dialog.getByRole('alert')).toContainText('未获确认');
  await button(dialog, '确认删除').click();
  await expect(dialog.getByRole('alert')).toContainText('账本已更新');
  await expect(button(dialog, '确认删除')).toBeDisabled();
  await expect(page.locator('.wb-success')).toHaveCount(0);
  assert.equal(deletes.length, 2);
  assert.deepEqual(deletes[0], deletes[1]);
  await button(dialog, '取消').click();
  await remove();
  await expect(dialog.getByRole('alert')).toContainText('未收到有效回执');
  await button(dialog, '确认删除').click();
  await expect(page.getByText(/本地快照已排队/)).toBeVisible();
  await expect(button(page, '撤销本次操作')).toBeDisabled();
  release();
  await expect(button(page, '撤销本次操作')).toBeEnabled();
  const operation = deletes[3].body.operation_id;
  assert.ok(operation && operation !== deletes[0].body.operation_id);
  assert.deepEqual(deletes[2], deletes[3]);
  assert.deepEqual(deletes[3], { method: 'DELETE', path: '/api/workbench/transactions/' + row.id,
    body: { expected_revision: initial.revision + 1, context_token: 'changed', operation_id: operation, confirm: true } });
  await expect(page.getByText(row.merchant)).toHaveCount(0);
  await button(page, '撤销本次操作').click();
  await expect(dialog).toContainText(row.merchant);
  await page.keyboard.press('Escape');
  assert.deepEqual(undos, []);
  await button(page, '撤销本次操作').click();
  await button(dialog, '确认撤销').click();
  await expect(page.getByText('本次操作已撤销。')).toBeVisible();
  await expect(page.getByText(row.merchant)).toBeVisible();
  assert.ok(undos[0].body.operation_id && undos[0].body.operation_id !== operation);
  assert.deepEqual(undos, [{ method: 'POST', body: { expected_revision: initial.revision + 2,
    context_token: 'deleted', operation_id: undos[0].body.operation_id, target_operation_id: operation, apply: true } }]);
  await capture(page, 'contract-undo');
});

test('an unresponsive local model check times out without creating a session', async t => {
  const page = await newPage(t, 390);
  await page.addInitScript(() => {
    window.created = 0;
    Object.defineProperty(window, 'LanguageModel', { value: {
      availability() { return new Promise(resolve => { window.finish = resolve; }); },
      create() { window.created++; },
    } });
  });
  await page.goto(fixture.origin + '/app#reports');
  await button(page, '在本机解读').click();
  await expect(region(page, 'AI 分析')).toContainText('本机 AI 暂时不可用');
  await expect(button(page, '在本机解读')).toBeEnabled();
  await page.evaluate(() => window.finish('available'));
  assert.equal(await page.evaluate(() => window.created), 0);
  await button(page, '账户').click();
  await expect(region(page, '当前资产负债').locator('dd')).toHaveCount(3);
});

test('contract: opt-in local analysis uses only six summary fields and renders plain text', async t => {
  const page = await newPage(t, 1280);
  await page.addInitScript(() => {
    window.calls = [];
    Object.defineProperty(window, 'LanguageModel', { value: {
      availability() { window.calls.push('check'); return 'available'; },
      create() {
        return {
          prompt(input) { window.calls.push(input); return '<b>测试解读</b>'; },
          destroy() { window.calls.push('destroy'); },
        };
      },
    } });
  });
  await page.goto(fixture.origin + '/app#charts');
  const analysis = region(page, 'AI 分析');
  await expect(analysis).toBeVisible();
  assert.deepEqual(await page.evaluate(() => window.calls), []);
  await button(page, '在本机解读').click();
  await expect(analysis).toContainText('<b>测试解读</b>');
  await expect(analysis.locator('b')).toHaveCount(0);
  const [check, prompt, destroyed] = await page.evaluate(() => window.calls);
  assert.equal(check, 'check');
  assert.equal(destroyed, 'destroy');
  assert.deepEqual(JSON.parse(prompt.slice(prompt.indexOf('{'))), {
    month: '2026-11', currency: 'CNY', income: 100, expense: 35, refund: 5, net: 70,
  });
  await page.getByLabel('月份', { exact: true }).selectOption('2026-10');
  await expect(region(page, '本月收支摘要')).toContainText('¥741.00');
  await expect(analysis).not.toContainText('测试解读');
});
