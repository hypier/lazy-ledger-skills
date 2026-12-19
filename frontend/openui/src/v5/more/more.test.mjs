import { test, before, after } from 'node:test';
import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { chromium, expect } from '@playwright/test';
import { build } from 'esbuild';
import { startWorkbench } from '../../../test/workbench-fixture.mjs';

let browser, book, script, style;
const button = (scope, name) => scope.getByRole('button', { name, exact: typeof name === 'string' });
const dialog = (page, name) => page.getByRole('dialog', { name, exact: true });
const change = (page, props) => page.evaluate(props => window.change(props), props);
const destination = page => page.evaluate(() => window.destination);
const snapshot = fixture => readFile(fixture.file, 'utf8');

before(async () => {
  // No generated workbench assets are changed by this test entry.
  const { outputFiles } = await build({
    nodePaths: process.env.NODE_PATH?.split(path.delimiter),
    stdin: { resolveDir: fileURLToPath(new URL('.', import.meta.url)), loader: 'jsx', contents: `
      import React, { useState } from 'react';
      import { createRoot } from 'react-dom/client';
      import { More, Checkup, Review } from './index.jsx';
      window.receipts = [];
      function App() {
        const [props, setProps] = useState({ month: '2026-11', page: 'more', refreshKey: 0 });
        window.change = next => setProps(old => ({ ...old, ...next }));
        const navigate = (page, options) => {
          window.destination = { page, ...options };
          if (['more', 'review', 'checkup'].includes(page)) window.change({ filters: {}, page, ...options });
        };
        const Component = { more: More, checkup: Checkup, review: Review }[props.page];
        return <div className="ll-v5"><Component {...props} navigate={navigate} onChanged={receipt => {
          window.receipts.push(receipt);
          window.change({ refreshKey: props.refreshKey + 1 });
        }} /></div>;
      }
      createRoot(document.getElementById('ledger-workbench')).render(<App />);
    ` },
    write: false, bundle: true, outfile: 'more.js', define: { 'process.env.NODE_ENV': '"production"' },
  });
  script = outputFiles.find(file => file.path.endsWith('.js')).text;
  style = 'body{margin:4%;font:16px/1.6 "PingFang SC",system-ui,sans-serif}' +
    outputFiles.find(file => file.path.endsWith('.css')).text;
  book = await startWorkbench();
  browser = await chromium.launch({ channel: process.env.OPENUI_TEST_BROWSER || 'chrome',
    args: ['--disable-background-networking', '--disable-sync', '--disable-component-update',
      '--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1'] });
});
after(async () => { await browser?.close(); await book?.close(); });

async function open(t, width = 390, fixture = book) {
  const page = await browser.newPage({ viewport: { width, height: 880 } });
  page.setDefaultTimeout(4500);
  const errors = [];
  page.on('pageerror', err => errors.push(err.message));
  await page.addInitScript(() => Object.defineProperty(window, 'LanguageModel', { value: undefined }));
  await page.context().route('**/*', route => {
    const url = new URL(route.request().url());
    if (url.origin !== fixture.origin) { errors.push('external call'); return route.abort(); }
    if (url.pathname === '/app/workbench.js') return route.fulfill({ contentType: 'text/javascript', body: script });
    if (url.pathname === '/app/workbench.css') return route.fulfill({ contentType: 'text/css', body: style });
    return route.continue();
  });
  t.after(async () => { await page.close(); assert.deepEqual(errors, []); });
  await page.goto(fixture.origin + '/app');
  await expect(button(page, /待核对/).first()).toBeVisible();
  return page;
}

async function capture(page, name) {
  assert.equal(await page.evaluate(() => [document.documentElement, ...document.querySelectorAll('dialog[open]')]
    .every(element => element.scrollWidth <= element.clientWidth + 1)), true, name);
  if (process.env.OPENUI_SCREENSHOT_DIR) await page.screenshot({ fullPage: await page.locator('dialog[open]').count() === 0, path:
    path.join(process.env.OPENUI_SCREENSHOT_DIR, name + '-' + page.viewportSize().width + '.png') });
}

for (const width of [1280, 390]) test('more, review filters, evidence, keyboard and navigation at ' + width, async t => {
  const original = await snapshot(book);
  const page = await open(t, width);
  await capture(page, 'more');
  await button(page, /月度报表/).click();
  assert.deepEqual(await destination(page), { page: 'monthly', month: '2026-11' });
  await button(page, /账户核对/).click();
  assert.equal((await destination(page)).page, 'accounts');
  await button(page, '收支统计').click();
  assert.equal((await destination(page)).page, 'stats');
  await button(page, '工作结算').click();
  assert.deepEqual(await destination(page), { page: 'entries', month: '2026-11', filters: { basis: 'work' } });
  await button(page, /旧版报告/).click();
  await expect(page.getByRole('link', { name: '打开全账本报告' })).toHaveAttribute('href', '/');
  await expect(page.getByText(/生成并打开/)).toHaveAttribute('href', '/bill/2026-11');
  await page.keyboard.press('Escape');
  await button(page, /本机 AI 分析/).click();
  await button(page, '在本机解读').click();
  await expect(page.getByRole('status')).toContainText('没有可用的本机 AI');
  await page.keyboard.press('Escape');
  await button(page, /待核对/).click();
  await expect(page.getByRole('listitem')).toHaveCount(3);
  await capture(page, 'review');
  await change(page, { privateMode: true });
  await expect(page.locator('body')).not.toContainText(/1,248|2\.00|5\.00|¥/);
  await button(page, '核对账户').first().click();
  assert.equal((await destination(page)).page, 'accounts');
  await page.getByLabel('核对类型').selectOption('unmatched_refund');
  await expect(page.getByRole('listitem')).toHaveCount(1);
  const details = button(page, '核对详情');
  await details.press('Enter');
  const evidence = dialog(page, '证据追溯');
  await expect(evidence).toContainText('十一月退款');
  await expect(evidence).not.toContainText('5.00');
  await page.keyboard.press('Escape');
  await expect(details).toBeFocused();
  await change(page, { privateMode: false });
  await details.click();
  await button(evidence, '查看流水').click();
  assert.deepEqual(await destination(page), { page: 'entries', month: '2026-11', filters: { id: 'tx_fixture_report_refund' } });
  await page.keyboard.press('Escape');
  await button(page, '清除筛选').click();
  await expect(page.getByRole('listitem')).toHaveCount(3);
  await change(page, { filters: { code: 'pending_category' } });
  await expect(page.getByText('没有符合筛选条件的事项。')).toBeVisible();
  await button(page, '返回更多').click();
  await expect(button(page, /导入覆盖/)).toBeVisible();
  assert.equal(await snapshot(book), original);
});

test('balance links use explicit account IDs only, never a similar description or ambiguous facts', async t => {
  const page = await open(t);
  await page.route('**/api/view?month=all', async route => {
    const data = await (await route.fetch()).json();
    const [first, second] = data.issues.filter(item => item.code === 'balance_difference');
    first.account_id = 'acc_fixture_cash';
    delete second.account_id;
    second.detail = first.detail;
    second.amount = first.amount;
    await route.fulfill({ json: data });
  });
  await change(page, { page: 'review', month: '2026-10', filters: { scope: 'all' } });
  const links = button(page, '核对账户');
  await expect(links).toHaveCount(2);
  const account = { page: 'accounts', month: '2026-10', filters: { account: 'acc_fixture_cash' } };
  await links.first().click();
  assert.deepEqual(await destination(page), account);
  await links.last().click();
  assert.deepEqual(await destination(page), { ...account, filters: {} });
  await change(page, { page: 'checkup' });
  await button(page, '检查账目').click();
  await links.click();
  assert.deepEqual(await destination(page), account);
  await page.route('**/api/checkup?month=all', async route => {
    const data = await (await route.fetch()).json();
    const item = data.groups.find(group => group.code === 'balance_difference').items[0];
    item.facts.account_ids = ['acc_fixture_credit', 'acc_fixture_cash'];
    item.detail = '多账户差额';
    await route.fulfill({ json: data });
  });
  await button(page, '重新检查').click();
  await expect(page.getByText('多账户差额')).toBeVisible();
  await expect(page.getByText(/确认日账面/)).not.toContainText('测试信用卡');
  await links.click();
  assert.deepEqual(await destination(page), { ...account, filters: {} });
});

test('all months review reads the whole book, follows actual evidence dates and returns to the source month', async t => {
  const page = await open(t, 320);
  const original = await snapshot(book);
  const month = '2026-10';
  const filters = { scope: 'all' };
  await change(page, { page: 'checkup', month });
  await button(page, '查看全期核对').click();
  assert.deepEqual(await destination(page), { page: 'review', month, filters });
  await expect(page.getByRole('region', { name: '待核对' })).toContainText('全部月份');
  await expect(page.getByRole('listitem')).toHaveCount(3);
  await capture(page, 'review-all');
  await page.getByLabel('核对类型').selectOption('unmatched_refund');
  await expect(page.getByRole('listitem')).toHaveCount(1);
  await button(page, '核对详情').click();
  await button(dialog(page, '证据追溯'), '查看流水').click();
  assert.deepEqual(await destination(page), {
    page: 'entries', month: '2026-11', filters: { id: 'tx_fixture_report_refund' },
  });
  await page.keyboard.press('Escape');
  await expect(page.getByLabel('核对类型')).toHaveValue('unmatched_refund');
  await button(page, /返回单月/).click();
  assert.deepEqual(await destination(page), { page: 'review', month, filters: {} });
  await expect(page.getByText('当前范围没有待核对事项。')).toBeVisible();
  await button(page, '全部月份').click();
  await expect(page.getByRole('listitem')).toHaveCount(3);
  await button(page, '查看体检').click();
  assert.deepEqual(await destination(page), { page: 'checkup', month, filters });
  await button(page, '待核对').click();
  assert.deepEqual(await destination(page), { page: 'review', month, filters });
  await button(page, '返回更多').click();
  assert.equal((await destination(page)).month, month);
  assert.equal(await snapshot(book), original);
});

test('an all-months review rejects a single-month response and retries without losing its scope', async t => {
  const page = await open(t);
  await page.route('**/api/view?month=all', async route => {
    const data = await (await route.fetch({ url: book.origin + '/api/view?month=2026-10' })).json();
    await route.fulfill({ json: data });
  }, { times: 1 });
  await change(page, { page: 'review', month: '2026-10', filters: { scope: 'all', id: 'tx_fixture_report_refund' } });
  await expect(page.getByRole('alert')).toContainText('无法读取账本');
  await expect(page.getByRole('region', { name: '待核对' })).toHaveCount(0);
  await button(page, '重试').click();
  await expect(page.getByRole('listitem')).toHaveCount(1);
  await expect(page.getByRole('listitem')).toContainText('十一月退款');
  await button(page, '清除筛选').click();
  await expect(page.getByRole('listitem')).toHaveCount(3);
  await button(page, '刷新队列').click();
  await expect(page.getByRole('listitem')).toHaveCount(3);
  await page.getByLabel('核对类型').selectOption('balance_difference');
  await button(page, '刷新队列').click();
  await expect(page.getByRole('listitem')).toHaveCount(2);
  await expect(page.getByLabel('核对类型')).toHaveValue('balance_difference');
  await expect(button(page, /返回单月/)).toContainText('2026-10');
});

test('all months basic checks, deep checks, temporary groups and latest monthly comparison use the original scopes', async t => {
  const page = await open(t);
  const original = await snapshot(book);
  const requests = [];
  page.on('request', request => {
    const url = new URL(request.url());
    if (url.pathname.startsWith('/api/')) requests.push(request.method() === 'POST' ? request.postDataJSON() : url.pathname + url.search);
  });
  await change(page, { page: 'checkup', month: '2026-10' });
  await expect(page.getByRole('region', { name: '账目体检' })).toContainText('2026-10');
  await button(page, '全部月份').click();
  const full = { page: 'checkup', month: '2026-10', filters: { scope: 'all' } };
  assert.deepEqual(await destination(page), full);
  await expect(page.getByRole('region', { name: '账目体检' })).toContainText('全部月份');
  assert.deepEqual(requests, ['/api/view?month=2026-10', '/api/view?month=all']);
  await button(page, '检查账目').click();
  await expect(page.getByRole('status')).toContainText('已检查 65 笔流水');
  assert.equal(requests.at(-1), '/api/checkup?month=all');
  await capture(page, 'checkup-all');
  await button(page, '全账本详查').click();
  await expect(page.getByText('全账本详查结果')).toBeVisible();
  await expect(page.getByRole('status')).toContainText('已检查 65 笔流水');
  assert.equal(requests.at(-1), '/api/checkup?deep=1&limit=100');
  await button(page, '临时归集').click();
  const group = dialog(page, '临时归集');
  await expect(group).toContainText('全部月份');
  await group.getByLabel('归集方式').selectOption('merchant');
  await group.getByLabel('归集内容').fill('十一月交通');
  await button(group, '归集').click();
  await expect(group).toContainText('个人消费 ¥22.45');
  assert.deepEqual(requests.at(-1), { month: 'all', merchant: '十一月交通', include: [], exclude: [], details: true });
  await page.keyboard.press('Escape');
  await button(page, '月度支出体检').click();
  const comparison = dialog(page, '月度支出体检');
  await expect(comparison).toContainText('2026-11');
  await button(comparison, '查看支出变化').click();
  await expect(comparison).toContainText('706.00');
  await capture(page, 'latest-comparison');
  assert.equal(requests.at(-1), '/api/month-check?details=1&month=2026-11');
  await page.keyboard.press('Escape');
  await button(page, '查看核对队列').click();
  assert.deepEqual(await destination(page), { ...full, page: 'review' });
  await button(page, '查看体检').click();
  await button(page, /返回单月/).click();
  assert.deepEqual(await destination(page), { ...full, filters: {} });
  await button(page, '检查账目').click();
  await expect(page.getByRole('status')).toContainText('已检查 60 笔流水');
  assert.equal(requests.at(-1), '/api/checkup?month=2026-10');
  assert.equal(await snapshot(book), original);
});

test('legacy HTML reports open locally and are unavailable while amounts are hidden', async t => {
  const page = await open(t, 1280);
  const original = await snapshot(book);
  await button(page, '旧版报告').click();
  await change(page, { privateMode: true });
  await expect(dialog(page, '旧版报告').getByRole('link')).toHaveCount(0);
  await change(page, { privateMode: false });
  for (const [name, suffix] of [['打开全账本报告', '/'], ['生成并打开 2026-11 月报', '/bill/2026-11']]) {
    const popup = page.waitForEvent('popup');
    await page.getByRole('link', { name }).click();
    const report = await popup;
    await report.waitForLoadState();
    assert.equal(report.url(), book.origin + suffix);
    await expect(report.locator('body')).toContainText('2026-11');
    await report.close();
  }
  assert.equal(await snapshot(book), original);
});

test('checkup is on demand, read-only, retries the same depth and rejects stale results', async t => {
  const page = await open(t);
  const original = await snapshot(book);
  const requests = [];
  let release;
  const gate = new Promise(resolve => { release = resolve; });
  t.after(() => release());
  await page.route('**/api/checkup?**', async route => {
    requests.push(new URL(route.request().url()).search);
    if (requests.length === 2) return route.abort();
    if (requests.length === 3) await gate;
    if (requests.length === 4) return route.fulfill({ json: { write_token: 'older' } });
    return route.continue();
  });
  await button(page, /账目体检/).click();
  await expect(button(page, '检查账目')).toBeVisible();
  assert.deepEqual(requests, []);
  await button(page, '检查账目').click();
  await expect(page.getByRole('status')).toContainText('已检查 5 笔流水');
  await expect(page.getByText(/确认日账面/).first()).toBeVisible();
  await capture(page, 'checkup');
  await change(page, { privateMode: true });
  await expect(page.locator('body')).not.toContainText(/1,248|87\.65|¥/);
  assert.doesNotMatch(await page.locator('body').ariaSnapshot(), /1,248|87\.65|¥/);
  await button(page, '全账本详查').click();
  await expect(page.getByRole('alert')).toBeVisible();
  await button(page, '重试').click();
  await expect(page.getByRole('status')).toContainText('正在详查全账本');
  await expect(button(page, '全账本详查')).toBeDisabled();
  release();
  await expect(page.getByRole('status')).toContainText('已检查 65 笔');
  assert.deepEqual(requests, ['?month=2026-11', '?deep=1&limit=100', '?deep=1&limit=100']);
  await button(page, '重新检查').click();
  await expect(page.getByRole('alert')).toContainText('账本已更新');
  await button(page, '重试').click();
  await expect(button(page, '检查账目')).toBeVisible();
  assert.equal(requests.length, 4);
  assert.equal(await snapshot(book), original);
});

test('equal-value statement conflict shows both accounts, structural errors stop analysis', async t => {
  const page = await open(t, 1280);
  await change(page, { month: '2026-10', page: 'checkup' });
  await page.route('**/api/checkup?**', async route => {
    const response = await route.fetch();
    const data = await response.json();
    if (data.integrity) return route.fulfill({ json: { ...data, analysis_skipped: true, groups: [],
      integrity: { ok: false, issues: [{ code: 'invalid_amount', message: '金额异常 342.99' }] } } });
    data.groups = [{ code: 'statement_mismatch', count: 1, items: [{ detail: '账单第 1 行资金账户不符',
      action: '核对扣款账户', ids: ['tx_fixture_01'], facts: { expected_amount: 12.35, actual_amount: 12.35,
        expected_flow: { type: 'expense', account_id: 'acc_fixture_credit' },
        actual_flow: { type: 'expense', account_id: 'acc_fixture_cash' } } }] }];
    await route.fulfill({ json: { ...data, issue_count: 1, group_count: 1 } });
  });
  await button(page, '检查账目').click();
  await expect(page.getByText(/导入时.*测试信用卡.*当前.*测试储蓄卡/)).toBeVisible();
  await expect(page.getByText(/部分账单缺少逐行核对依据/)).toBeVisible();
  await capture(page, 'conflict');
  await button(page, '查看流水').click();
  await expect(dialog(page, '证据追溯')).toContainText('wechat-fixture-01');
  await page.keyboard.press('Escape');
  await change(page, { privateMode: true });
  await button(page, '全账本详查').click();
  await expect(page.getByText(/已暂停金额分析/)).toBeVisible();
  await expect(page.locator('body')).not.toContainText('342.99');
});

test('coverage filters providers and paginates all months, evidence opens the exact entry', async t => {
  const page = await open(t, 320);
  await page.route('**/api/view?**', async route => {
    const data = await (await route.fetch()).json();
    data.coverage.sources.push({ provider: 'alipay', id: 'test-alipay', label: '支付宝', count: 5,
      start: '2026-10-28', end: '2026-10-30', reconciliation: { new: 4, linked: 1 } });
    await route.fulfill({ json: data });
  }, { times: 1 });
  await change(page, { refreshKey: 1 });
  await expect(button(page, '导入覆盖')).toContainText('2 份账单');
  await button(page, /导入覆盖/).click();
  await expect(dialog(page, '导入覆盖')).toContainText('新增 4 · 关联 1');
  await page.getByLabel('账单来源').selectOption('wechat');
  await expect(dialog(page, '导入覆盖').getByRole('listitem')).toHaveCount(1);
  await expect(page.getByText(/2026-10-28/)).toBeVisible();
  await capture(page, 'coverage');
  await button(page, /查看微信来源流水/).click();
  const evidence = dialog(page, '证据追溯');
  await expect(evidence.getByRole('status')).toContainText('55 笔');
  await button(evidence, '下一页').click();
  await expect(evidence.getByText(/第 2 \/ 3 页/)).toBeVisible();
  await evidence.getByLabel('查找证据').fill('wechat-fixture-01');
  await button(evidence, '查找').click();
  await expect(evidence.getByText(/合成备注/)).toBeVisible();
  await capture(page, 'evidence');
  await button(evidence, '查看流水').click();
  assert.deepEqual(await destination(page), { page: 'entries', month: '2026-10', filters: { id: 'tx_fixture_01' } });
  await page.keyboard.press('Escape');
  await expect(dialog(page, '导入覆盖')).toBeVisible();
  await page.keyboard.press('Escape');
  await button(page, /证据追溯/).click();
  await page.getByLabel('查找证据').fill('不匹配的合成单号');
  await button(page, '查找').click();
  await expect(page.getByText('没有符合条件的流水。')).toBeVisible();
});

test('temporary grouping and month comparisons recalculate, restore and protect free text', async t => {
  const page = await open(t);
  const original = await snapshot(book);
  await button(page, /临时归集/).click();
  const group = dialog(page, '临时归集');
  await button(group, '查看归集建议').click();
  await expect(group.getByText(/暂时没有归集建议/)).toBeVisible();
  await group.getByLabel('归集内容').fill('十一月交通');
  await button(group, '归集').click();
  await expect(group).toContainText('已归入 0 笔，待确认 1 笔');
  await button(group, '排除').click();
  await button(group, '恢复').click();
  await expect(group).toContainText('个人消费 ¥0.00');
  await page.route('**/api/group', route => route.abort(), { times: 1 });
  await button(group, '加入').click();
  await expect(group.getByRole('alert')).toBeVisible();
  await expect(group).toContainText('个人消费 ¥0.00');
  await button(group, '重试').click();
  await expect(group).toContainText('个人消费 ¥22.45');
  await button(group, '排除').click();
  await expect(group).toContainText('个人消费 ¥0.00');
  await button(group, '恢复').click();
  await expect(group).toContainText('个人消费 ¥22.45');
  await capture(page, 'group');
  await change(page, { privateMode: true });
  await expect(group).not.toContainText('22.45');
  await page.keyboard.press('Escape');
  await change(page, { privateMode: false });
  await button(page, /月度支出体检/).click();
  const monthly = dialog(page, '月度支出体检');
  await button(monthly, '查看支出变化').click();
  await expect(monthly).toContainText('706.00');
  await monthly.locator('summary').filter({ hasText: '本期全部流水' }).click();
  await button(monthly.getByRole('listitem').filter({ hasText: '十一月交通' }), '排除').click();
  await expect(monthly).toContainText('728.45');
  await button(monthly, '恢复').click();
  await expect(monthly).toContainText('706.00');
  await change(page, { privateMode: true });
  await expect(monthly).not.toContainText(/706\.00|22\.45|¥/);
  assert.equal(await snapshot(book), original);
});

test('dated suggestions use the exact range and an interrupted analysis cannot cross months', async t => {
  const page = await open(t, 1280);
  const requests = [];
  let release;
  const gate = new Promise(resolve => { release = resolve; });
  t.after(() => release());
  await page.route('**/api/group', async route => {
    requests.push(route.request().postDataJSON());
    if (requests.length === 1) {
      const data = await (await route.fetch()).json();
      return route.fulfill({ json: { ...data, suggestions: [{ by: 'query', value: '十一月交通',
        start: '2026-11-03', end: '2026-11-04', count: 1, reason: '行程样本' }] } });
    }
    await gate;
    return route.continue();
  });
  await button(page, '临时归集').click();
  await button(page, '查看归集建议').click();
  await button(page, /行程样本/).click();
  await expect.poll(() => requests.length).toBe(2);
  await expect(page.getByRole('status')).toContainText('正在分析');
  await change(page, { month: '2026-10' });
  await expect(dialog(page, '临时归集')).toHaveCount(0);
  release();
  assert.deepEqual(requests[1], { details: true, query: '十一月交通', start: '2026-11-03',
    end: '2026-11-04', include: [], exclude: [] });
  await button(page, '临时归集').click();
  await expect(dialog(page, '临时归集')).toContainText('2026-10');
  await expect(dialog(page, '临时归集')).not.toContainText('十一月交通');
});

test('empty views, local service failure and retry', async t => {
  const empty = await startWorkbench({ empty: true });
  t.after(empty.close);
  const page = await open(t, 390, empty);
  await button(page, /导入覆盖/).click();
  await expect(page.getByText(/暂无导入账单/)).toBeVisible();
  await page.keyboard.press('Escape');
  await page.route('**/api/view?**', route => route.abort(), { times: 1 });
  await button(page, /待核对/).click();
  await expect(page.getByRole('alert')).toContainText('无法读取账本');
  await button(page, '重试').click();
  await expect(page.getByText('当前范围没有待核对事项。')).toBeVisible();
  await change(page, { page: 'checkup', filters: { scope: 'all' } });
  await button(page, '月度支出体检').click();
  await expect(dialog(page, '月度支出体检')).toContainText('暂无流水');
  await expect(button(page, '查看支出变化')).toHaveCount(0);
});

test('category change needs confirmation, rejects stale context and reports one verified receipt', async t => {
  const fixture = await startWorkbench({ empty: true });
  t.after(fixture.close);
  const page = await open(t, 390, fixture);
  async function add(operation_id, text) {
    const data = await (await page.request.get(fixture.origin + '/api/view')).json();
    const response = await page.request.post(fixture.origin + '/api/record', { data: { operation_id,
      context_token: data.write_token, expected_revision: data.revision, text } });
    assert.equal(response.status(), 200);
    return (await response.json()).added[0];
  }
  const row = await add('seed-one', '2026-11-15 购买未分类物件 13.50');
  await button(page, /待核对/).click();
  const evidence = dialog(page, '证据追溯');
  async function prepare() {
    await button(page, '核对详情').click();
    await evidence.getByLabel('流水分类').selectOption('交通');
    await button(evidence, '核对变更').click();
  }
  const original = await snapshot(fixture);
  await prepare();
  await button(evidence, '取消').click();
  assert.equal(await snapshot(fixture), original);
  await button(evidence, '核对变更').click();
  await add('advance-revision', '2026-10-12 午餐 12.00');
  await button(evidence, '确认保存分类').click();
  await expect(evidence.getByRole('alert')).toContainText('账本已更新');
  assert.deepEqual(await page.evaluate(() => window.receipts), []);
  await button(evidence, '重试').click();
  await prepare();
  await capture(page, 'confirm');
  let writes = 0;
  page.on('request', request => { if (request.method() === 'PATCH') writes++; });
  await button(evidence, '确认保存分类').evaluate(node => { node.click(); node.click(); });
  await expect(page.getByText(/已保存流水分类/)).toBeVisible();
  await expect(page.getByText('当前范围没有待核对事项。')).toBeVisible();
  const receipts = await page.evaluate(() => window.receipts);
  assert.equal(writes, 1);
  assert.equal(receipts.length, 1);
  assert.equal(receipts[0].updated.id, row.id);
  assert.equal(receipts[0].updated.category, '交通');
});
