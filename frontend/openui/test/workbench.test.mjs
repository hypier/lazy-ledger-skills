import { test, before, after } from 'node:test';
import assert from 'node:assert/strict';
import { readFile, writeFile } from 'node:fs/promises';
import path from 'node:path';
import { pathToFileURL } from 'node:url';
import { chromium, expect } from '@playwright/test';
import { startWorkbench } from './workbench-fixture.mjs';

let folder, browser, close, origin;

before(async () => {
  ({ folder, origin, close } = await startWorkbench());
  browser = await chromium.launch({ channel: process.env.OPENUI_TEST_BROWSER || 'chrome', headless: true,
    args: ['--disable-background-networking', '--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1'] });
});

after(async () => {
  await browser?.close();
  await close?.();
});

const button = (page, name) => page.getByRole('button', { name, exact: true });
const dimension = (page, name) => page.getByRole('tablist', { name: '统计维度' })
  .getByRole('tab', { name, exact: true });
const field = (page, name) => page.getByRole('combobox', { name, exact: true })
  .or(page.getByRole('textbox', { name, exact: true })).or(page.getByLabel(name, { exact: true }));
const ledger = async () => JSON.parse(await readFile(path.join(folder, 'fixture.json'), 'utf8'));
const nav = (page, name) => button(page.getByRole('navigation', { name: '账本导航' }), name);
const flow = page => page.getByRole('table', { name: '流水明细', exact: true });
const responseFor = (page, method, route) => page.waitForResponse(response => {
  const url = new URL(response.url());
  return url.origin === origin && url.pathname === '/api/' + route &&
    response.request().method() === method;
});

async function openMonth(page, month) {
  await page.goto(origin + '/app');
  await field(page, '月份').selectOption(month);
}

test('monthly neutral flows drill down to the same transfers, passthroughs and adjustments', async t => {
  const book = await startWorkbench({ empty: true });
  t.after(book.close);
  const page = await browser.newPage({ viewport: { width: 390, height: 850 } });
  t.after(() => page.close());
  async function post(route, operation_id, params) {
    const { revision, write_token } = await (await page.request.get(book.origin + '/api/view')).json();
    const response = await page.request.post(book.origin + '/api/' + route, { data: {
      expected_revision: revision, context_token: write_token, operation_id, ...params,
    } });
    assert.equal(response.status(), 200, await response.text());
  }
  await post('categories', 'held', { name: '代管' });
  await post('categories', 'adjustment', { name: '余额调整' });
  const excluded = { date: '2026-11-03', account: 'acc_bank', excluded_from_totals: true, category: '代管' };
  await post('record', 'monthly-neutral', { items: [
    { ...excluded, type: 'transfer', amount: 42, to_account: 'acc_cash' },
    { ...excluded, type: 'income', amount: 29 },
    { ...excluded, type: 'expense', amount: 18 },
    { ...excluded, type: 'refund', amount: 2 },
    { ...excluded, type: 'expense', amount: 5, category: '余额调整' },
    { date: '2026-11-04', account: 'acc_bank', type: 'income', amount: 80 },
  ] });
  await page.goto(book.origin + '/app');
  await field(page, '月份').selectOption('2026-11');
  await button(page, '统计').click();
  const summary = page.getByRole('region', { name: '不计收支汇总', exact: true });
  for (const text of ['全部流水 · 5 笔', '¥42.00', '¥13.00', '-¥5.00']) await expect(summary).toContainText(text);
  await button(summary, '查看明细').click();
  const tab = dimension(page, '走账与转账');
  await expect(tab).toHaveAttribute('aria-selected', 'true');
  const panel = page.getByRole('tabpanel', { name: '走账与转账', exact: true });
  await expect(panel).toContainText('流入 ¥31.00（2 笔）');
  await expect(panel).toContainText('流出 ¥18.00（1 笔）');
  assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true);
  for (const [label, amount] of [
    ['查看不计收支代管转账流水', '¥42.00'],
    ['查看走账流入代管流水', '¥29.00'],
    ['查看走账流出代管流水', '¥18.00'],
    ['查看走账退回代管流水', '¥2.00'],
    ['查看余额调整明细流水', '¥5.00'],
  ]) {
    await button(panel, label).click();
    await expect(flow(page).locator('tbody tr')).toHaveCount(1);
    await expect(flow(page)).toContainText(amount);
    await button(page, '统计').click();
    await tab.click();
  }
  await button(summary, '查看本月不计收支全部流水').click();
  await expect(flow(page).locator('tbody tr')).toHaveCount(5);
  await expect(flow(page)).not.toContainText('¥80.00');
});

test('checking the ledger is read only and filtering one page never blocks opening a draft', async t => {
  const page = await browser.newPage();
  t.after(() => page.close());
  const before = await ledger();
  await openMonth(page, '2026-11');
  await nav(page, '更多').click();
  await button(page, '账目体检').click();
  const checkup = page.waitForResponse('**/api/checkup?**');
  await button(page, '检查账目').click();
  const basic = await (await checkup).json();
  assert.equal(basic.read_only, true);
  assert.equal(basic.current_accounts, undefined);
  assert.equal(basic.integrity, undefined);
  const deep = page.waitForResponse('**/api/checkup?deep=1**');
  await button(page, '全账本详查').click();
  const diagnostics = await (await deep).json();
  assert.equal(diagnostics.read_only, true);
  assert.ok(Array.isArray(diagnostics.integrity.issues));
  await expect(page.getByText(/全账本详查包含/)).toBeVisible();
  await expect(page.getByText(/已检查 .* 笔流水/)).toBeVisible();
  await nav(page, '流水').click();
  await expect(flow(page)).toBeVisible();
  let release;
  const gate = new Promise(resolve => { release = resolve; });
  t.after(() => release());
  await page.route('**/api/view?**', async route => {
    await gate;
    await route.continue();
  });
  const filtering = page.waitForRequest(url => url.url().includes('query='));
  const filtered = page.waitForResponse(response => response.url().includes('query='));
  await field(page, '搜索').fill('tx_fixture_november');
  const request = await filtering;
  assert.ok(request.headers()['x-ledger-version']);
  await button(page, '记一笔').click();
  await field(page, '一句话记账').fill('茶 9');
  release();
  const result = await (await filtered).json();
  assert.equal(result.rows_only, true);
  assert.equal(result.monthly_report, undefined);
  assert.equal(result.transactions.total, 1);
  await expect(field(page, '一句话记账')).toHaveValue('茶 9');
  await button(page, '取消').click();
  assert.deepEqual(await ledger(), before);
});

test('partial reads require a matching book, profile and month, and duplicate overrides cannot cover batches', async t => {
  const page = await browser.newPage();
  t.after(() => page.close());
  const request = page.request;
  const base = origin + '/api/workbench';
  const before = await ledger();
  const snapshot = await (await request.get(base + '?month=2026-10')).json();
  const headers = { 'X-Ledger-Version': snapshot.write_token };
  const filtered = await (await request.get(base + '?month=2026-10&rows_month=2026-10', { headers })).json();
  assert.equal(filtered.rows_only, true);
  assert.deepEqual(filtered.transactions, snapshot.transactions);
  for (const [month, token] of [['2026-11', snapshot.write_token], ['2026-10', 'unknown']]) {
    const full = await (await request.get(base + '?month=' + month + '&rows_month=2026-10', {
      headers: { 'X-Ledger-Version': token },
    })).json();
    assert.equal(full.monthly_report.month, month);
  }
  const batch = { text: '早餐 13，打车 29', allow_duplicate: true, expected_revision: before.revision,
    operation_id: 'never-accept-entire-batch', context_token: snapshot.write_token };
  assert.equal((await request.post(base + '/transactions', { data: batch })).status(), 400);
  assert.equal((await request.post(base + '/transactions', { data: { ...batch, allow_duplicate: 'false' } })).status(), 400);
  assert.equal((await request.post(base + '/preview', { data: { text: '；' } })).status(), 400);
  const profile = path.join(folder, 'fixture-runtime', 'user-profile.md');
  const original = await readFile(profile, 'utf8');
  t.after(() => writeFile(profile, original));
  await writeFile(profile, original + '\n测试补充\n');
  const reloaded = await (await request.get(base + '?month=2026-10&rows_month=2026-10', { headers })).json();
  assert.equal(reloaded.monthly_report.month, '2026-10');
  assert.notEqual(reloaded.write_token, snapshot.write_token);
  assert.equal(reloaded.revision, before.revision);
  const stale = await request.post(base + '/transactions', { data: { ...batch, text: '早餐 13', allow_duplicate: false } });
  assert.equal((await stale.json()).error, 'stale_revision');
  assert.deepEqual(await ledger(), before);
});

test('stale previews preserve input and require fresh confirmation, including duplicate retries', async t => {
  const page = await browser.newPage();
  t.after(() => page.close());
  await openMonth(page, '2026-10');
  await button(page, '记一笔').click();
  const dialog = page.getByRole('dialog');
  const text = field(dialog, '一句话记账');
  const phrase = '2026-10-28 测试咖啡店 16.25';
  await text.fill(phrase);
  await button(dialog, '预览流水').click();
  await expect(button(dialog, '确认记入 1 笔')).toBeEnabled();
  const before = await ledger();
  const post = data => page.request.post(origin + '/api/record', { data });
  const other = await post({ expected_revision: before.revision, operation_id: 'other-client',
    context_token: (await (await page.request.get(origin + '/api/view')).json()).write_token,
    items: [{ date: '2026-10-30', amount: 989, type: 'expense', merchant: '另一窗口' }] });
  assert.ok(other.ok());
  const stale = responseFor(page, 'POST', 'record');
  await button(dialog, '确认记入 1 笔').click();
  assert.equal((await (await stale).json()).error, 'stale_revision');
  await expect(text).toHaveValue(phrase);
  await button(dialog, '保留草稿，重新核对').click();
  await button(dialog, '预览流水').click();
  await button(dialog, '确认记入 1 笔').click();
  await button(dialog, '查看流水').click();
  await expect(dialog).toBeHidden();
  await button(page, '记一笔').click();
  await text.fill(phrase);
  await button(dialog, '预览流水').click();
  await button(dialog, '确认记入 1 笔').click();
  await expect(dialog.getByRole('alert')).toContainText('发现相似流水');
  const confirm = responseFor(page, 'POST', 'record');
  await button(dialog, '确实是另一笔').click();
  const confirmed = await confirm;
  assert.ok(confirmed.ok());
  const retry = await post(confirmed.request().postDataJSON());
  assert.ok((await retry.json()).replayed);
  assert.equal((await ledger()).transactions.length, before.transactions.length + 3);
});

test('budget receipts update the overview, stats, parent and child drilldowns without changing the frozen report', async t => {
  const book = await startWorkbench();
  t.after(book.close);
  const page = await browser.newPage();
  t.after(() => page.close());
  const base = { account: 'acc_bank', category: '外食', date: '2026-11-15' };
  const initial = await (await page.request.get(book.origin + '/api/view')).json();
  const seeded = await page.request.post(book.origin + '/api/record', { data: {
    expected_revision: initial.revision, context_token: initial.write_token, operation_id: 'budget-input',
    items: [{ ...base, amount: 23.25 }, { ...base, type: 'refund', amount: 10 }, { ...base, amount: 80, excluded_from_totals: true }],
  } });
  assert.ok(seeded.ok(), await seeded.text());
  await page.goto(book.origin + '/app#accounts');
  for (const [category, amount] of [['', '100'], ['餐饮', '50'], ['外食', '25']]) {
    await button(page, '设置预算').click();
    const editor = page.getByRole('dialog');
    await editor.getByLabel('预算分类').selectOption(category);
    await editor.getByLabel('预算金额').fill(amount);
    const saved = page.waitForResponse('**/api/budgets');
    await button(editor, '保存预算').click();
    const reply = await saved;
    assert.ok(reply.ok());
    const data = reply.request().postDataJSON();
    assert.ok(data.context_token && data.operation_id && Number.isInteger(data.expected_revision));
    assert.equal((await reply.json()).operation_id, data.operation_id);
    assert.equal((await (await page.request.post(reply.url(), { data })).json()).replayed, true);
    if (!category) await button(page, '查看预算').click();
    await expect(page.locator('.fa-available')).toHaveText('¥41.75');
  }
  for (const [category, count] of [['外食', 1], ['餐饮', 2]]) {
    const request = page.waitForRequest(r => r.url().includes('basis=net_expense'));
    await button(page, '查看' + category + '预算流水').click();
    const query = new URL((await request).url()).searchParams;
    assert.equal(query.get('category'), category);
    assert.equal(query.get('type'), 'expense');
    await expect(flow(page).locator('tbody tr')).toHaveCount(count);
    await expect(flow(page)).toContainText('¥23.25');
    await page.goBack();
  }
  await button(page, '编辑总支出预算').click();
  await page.getByLabel('预算金额').fill('200');
  await button(page, '保存预算').click();
  await expect(page.locator('.fa-available')).toHaveText('¥141.75');
  await nav(page, '总览').click();
  await expect(page.locator('.v5-limit')).toContainText('¥141.75');
  await nav(page, '统计').click();
  await expect(page.getByRole('region', { name: '预算' })).toContainText('¥200.00');
  await button(page, '设置预算').click();
  await expect(page.locator('.fa-available')).toHaveText('¥141.75');
  await page.goto(pathToFileURL(path.join(book.folder, 'frozen.html')).href);
  await expect(page.locator('[data-metric="expense"] .amount')).toContainText('741.00');
  await expect(page.getByRole('button', { name: /记一笔/ })).toHaveCount(0);
});

test('startup can retry, an empty month accepts a guarded write and its receipt survives refresh and undo', async t => {
  const book = await startWorkbench({ empty: true });
  t.after(book.close);
  const page = await browser.newPage({ viewport: { width: 390, height: 844 } });
  t.after(() => page.close());
  await page.route('**/api/view**', route => route.abort(), { times: 1 });
  await page.goto(book.origin + '/app');
  await expect(page.getByRole('alert')).toContainText('无法读取本地账本');
  await button(page, '重新载入').click();
  await expect(page.getByText('本月暂无支出')).toBeVisible();
  await field(page, '月份').selectOption('2026-11');
  await button(page, '记一笔').click();
  const dialog = page.getByRole('dialog');
  await dialog.getByLabel('日期').fill('2026-11-03');
  await dialog.getByLabel('金额', { exact: true }).fill('32.01');
  await dialog.getByLabel('对方').fill('临时储物');
  await button(dialog, '保存流水').click();
  await expect(dialog).toContainText('已保存 1 笔流水');
  await expect(page.locator('.v5-net')).toContainText('−¥32.01');
  await button(dialog, '撤销本次操作').click();
  await button(dialog, '确认撤销').click();
  await expect(dialog).toContainText('本次操作已撤销');
  await button(dialog, '完成').click();
  await expect(page.getByText('本月暂无支出')).toBeVisible();
  assert.deepEqual(JSON.parse(await readFile(book.file, 'utf8')).transactions, []);
});

test('all-period data disappear during a slow filter and refresh atomically after another writer, delete and undo', async t => {
  const book = await startWorkbench();
  t.after(book.close);
  const page = await browser.newPage();
  t.after(() => page.close());
  await page.goto(book.origin + '/app#transactions');
  await button(page, '查看全部月份').click();
  const all = page.getByRole('region', { name: '全账本汇总' });
  await expect(all).toContainText('¥776.00');
  const view = await (await page.request.get(book.origin + '/api/view')).json();
  const saved = await page.request.post(book.origin + '/api/record', { data: {
    expected_revision: view.revision, context_token: view.write_token, operation_id: 'external',
    items: [{ date: '2026-11-30', merchant: '期末交通', amount: 7.11, category: '交通' }],
  } });
  assert.equal(saved.status(), 200);
  let release;
  const gate = new Promise(resolve => { release = resolve; });
  t.after(release);
  await page.route('**/api/view?**', async route => {
    await gate;
    await route.continue();
  }, { times: 1 });
  const pending = page.waitForRequest(r => r.url().includes('query='));
  await field(page, '搜索').fill('期末交通');
  await pending;
  await expect(all).toHaveCount(0);
  release();
  await expect(all).toContainText('¥783.11');
  await expect(all).toContainText('期末交通');
  await expect(flow(page).locator('tbody tr')).toHaveCount(1);
  await button(flow(page), '编辑').click();
  const dialog = page.getByRole('dialog');
  await button(dialog, '删除流水').click();
  await button(dialog, '确认删除').click();
  await expect(all).toContainText('¥776.00');
  await expect(all).not.toContainText('期末交通');
  await button(dialog, '撤销本次操作').click();
  await button(dialog, '确认撤销').click();
  await expect(all).toContainText('¥783.11');
  await button(dialog, '完成').click();
  await expect(flow(page)).toContainText('期末交通');
});

test('pending entries are discoverable across pages after a partial batch and reload', async t => {
  const book = await startWorkbench();
  t.after(book.close);
  const page = await browser.newPage();
  t.after(() => page.close());
  await page.goto(book.origin + '/app#monthly');
  await button(page, '记一笔').click();
  const dialog = page.getByRole('dialog');
  await field(dialog, '一句话记账').fill('2026-09-08 早餐12，咖啡忘了多少钱');
  await button(dialog, '预览流水').click();
  await button(dialog, '先记明确的 1 笔').click();
  await button(dialog, '查看流水').click();
  await expect(field(page, '月份')).toHaveValue('2026-09');
  await nav(page, '总览').click();
  await page.reload();
  await button(page, '有流水待补金额，前往补填').click();
  await button(page, '补填金额').click();
  await dialog.getByLabel('第 2 笔金额').fill('18');
  await button(dialog, '确认补记 1 笔').click();
  await button(dialog, '查看流水').click();
  await expect(flow(page)).toContainText('¥18.00');
  await expect(button(page, '补填金额')).toHaveCount(0);
});

test('empty all-month views remain usable and never start a comparison', async t => {
  const book = await startWorkbench({ empty: true });
  t.after(book.close);
  const page = await browser.newPage({ viewport: { width: 320, height: 720 } });
  t.after(() => page.close());
  const comparisons = [];
  page.on('request', req => { if (req.url().includes('/api/month-check')) comparisons.push(req.url()); });
  await page.goto(book.origin + '/app#transactions');
  await button(page, '查看全部月份').click();
  await expect(page.getByRole('region', { name: '全账本汇总' })).toContainText('0 笔');
  await button(page, '全期体检').click();
  await button(page, '月度支出体检').click();
  await expect(page.getByRole('dialog')).toContainText('暂无流水');
  assert.deepEqual(comparisons, []);
});

test('an obsolete rows-only response cannot replace or expose all-month totals', async t => {
  const page = await browser.newPage();
  t.after(() => page.close());
  await page.goto(origin + '/app#ledger');
  await button(page, '查看全部月份').click();
  const all = page.getByRole('region', { name: '全账本汇总' });
  await expect(all).toBeVisible();
  await page.route('**/api/view?**', async route => {
    const result = await (await route.fetch()).json();
    assert.equal(result.rows_only, true);
    await route.fulfill({ json: { ...result, revision: result.revision - 1 } });
  }, { times: 1 });
  await field(page, '搜索').fill('十一月交通');
  await expect(page.getByRole('alert')).toContainText('账本已更新');
  await expect(all).toHaveCount(0);
  await button(page, '重新载入').click();
  await expect(all).toBeVisible();
  await expect(flow(page).locator('tbody tr')).toHaveCount(1);
});

test('legacy static reports open locally from the packaged app without editing the ledger', async t => {
  const page = await browser.newPage();
  t.after(() => page.close());
  const before = await ledger();
  await page.goto(origin + '/app#more');
  await button(page, '旧版报告').click();
  for (const [name, suffix] of [['打开全账本报告', '/'], ['生成并打开 2026-11 月报', '/bill/2026-11']]) {
    const opened = page.waitForEvent('popup');
    await page.getByRole('link', { name }).click();
    const popup = await opened;
    await popup.waitForLoadState();
    assert.equal(popup.url(), origin + suffix);
    await expect(popup.locator('body')).toContainText('2026-11');
    await popup.close();
  }
  const settings = await page.request.get(origin + '/settings');
  assert.equal(settings.status(), 200);
  assert.match(await settings.text(), /2026-11/);
  assert.deepEqual(await ledger(), before);
});

test('review reclassification refreshes the queue, overview and entry, then a guarded edit can be undone', async t => {
  const book = await startWorkbench({ empty: true });
  t.after(book.close);
  const page = await browser.newPage({ viewport: { width: 390, height: 850 } });
  t.after(() => page.close());
  const initial = await (await page.request.get(book.origin + '/api/view')).json();
  const response = await page.request.post(book.origin + '/api/record', { data: {
    expected_revision: initial.revision, context_token: initial.write_token,
    operation_id: 'classify-me', text: '2026-11-15 购买未分类物件 13.50',
  } });
  assert.equal(response.status(), 200);
  const { id } = (await response.json()).added[0];
  await page.goto(book.origin + '/app#review');
  await button(page, '核对详情').click();
  const dialog = page.getByRole('dialog');
  await dialog.getByLabel('流水分类').selectOption('交通');
  await button(dialog, '核对变更').click();
  const updated = page.waitForResponse('**/api/transactions/' + id);
  await button(dialog, '确认保存分类').click();
  assert.equal((await updated).status(), 200);
  await expect(page.getByText('当前范围没有待核对事项。')).toBeVisible();
  await nav(page, '总览').click();
  await page.getByRole('region', { name: '支出分类' }).getByRole('button', { name: /交通/ }).click();
  await expect(flow(page)).toContainText('¥13.50');
  await button(flow(page), '编辑').click();
  await dialog.getByLabel('金额', { exact: true }).fill('21.55');
  await button(dialog, '确认修改').click();
  await expect(dialog).toContainText('流水已更新');
  await button(dialog, '撤销本次操作').click();
  await button(dialog, '确认撤销').click();
  await button(dialog, '完成').click();
  await expect(flow(page)).toContainText('¥13.50');
  await expect(flow(page)).toContainText('交通');
});
