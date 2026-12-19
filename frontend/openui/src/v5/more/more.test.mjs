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

const searches = [
  { title: '证据追溯', label: '查找证据', submit: '查找', endpoint: '/api/view' },
  { title: '临时归集', label: '归集内容', submit: '归集', endpoint: '/api/group' },
];

async function searchRequest(page, tool, action, query, key = 'query') {
  const [request] = await Promise.all([
    page.waitForRequest(req => new URL(req.url()).pathname === tool.endpoint),
    action.click(),
  ]);
  if (tool.endpoint === '/api/view') {
    assert.equal(request.method(), 'GET');
    assert.equal(new URL(request.url()).searchParams.get('query'), query);
  } else {
    assert.equal(request.method(), 'POST');
    assert.equal(request.postDataJSON()[key], query);
  }
}

for (const width of [390, 1536]) for (const entry of ['more', 'checkup']) for (const tool of searches) {
  test('private query before and after ' + entry + ' ' + tool.title + ' at ' + width, async t => {
    const original = await snapshot(book);
    const page = await open(t, width);
    await change(page, { page: entry, privateMode: true });
    await button(page, tool.title).click();
    const panel = dialog(page, tool.title);
    const input = panel.getByLabel(tool.label);
    if (tool.endpoint === '/api/view') await expect(panel).toContainText('全部月份');
    const raw = '1210.25';
    await input.pressSequentially(raw);
    const observations = [];
    for (const stage of ['before', 'after']) {
      if (stage === 'after') {
        await searchRequest(page, tool, button(panel, tool.submit), raw);
        await expect(panel).toContainText(/没有符合条件的流水|已归入 0 笔/);
      }
      await capture(page, entry + '-' + tool.title + '-' + stage);
      observations.push({ stage, field: await input.inputValue(), spoken: (await panel.ariaSnapshot()).includes(raw),
        markup: (await panel.innerHTML()).includes(raw) });
    }
    assert.deepEqual(observations, ['before', 'after'].map(stage =>
      ({ stage, field: '•'.repeat(raw.length), spoken: false, markup: false })));
    assert.equal(await snapshot(book), original);
  });
}

// Exercise paste and selection replacement without reading or writing the system clipboard.
async function paste(input, text) {
  await input.evaluate((field, data) => {
    const clipboardData = new DataTransfer();
    clipboardData.setData('text/plain', data);
    if (field.dispatchEvent(new ClipboardEvent('paste', { clipboardData, bubbles: true, cancelable: true }))) {
      field.setRangeText(data, field.selectionStart, field.selectionEnd, 'end');
      field.dispatchEvent(new InputEvent('input', { data, inputType: 'insertFromPaste', bubbles: true }));
    }
  }, text);
}

for (const tool of searches) test('private edits, IME, retries and toggling for ' + tool.title, async t => {
  const original = await snapshot(book);
  const page = await open(t);
  await button(page, tool.title).click();
  const group = tool.endpoint === '/api/group';
  const panel = dialog(page, tool.title);
  const input = panel.getByLabel(tool.label);
  if (group) await panel.getByLabel('归集方式').selectOption('merchant');
  else await expect(panel).toContainText('全部月份');
  await input.fill('1200.25');
  await change(page, { privateMode: true });
  await expect(input).toHaveValue('•••••••');
  await expect(input).toHaveAccessibleDescription(/隐藏/);
  await input.evaluate(field => field.setSelectionRange(2, 4));
  await paste(input, '19');
  await input.press('Backspace');
  await input.press('0');
  await input.evaluate(field => field.setSelectionRange(0, 0));
  const ime = await page.context().newCDPSession(page);
  // During composition Chrome owns the preedit string. Inspect its native
  // accessibility tree here, then also check the DOM snapshot after commit.
  for (const text of ['dian', 'dianxin', '点心']) {
    await ime.send('Input.imeSetComposition', { text, selectionStart: text.length, selectionEnd: text.length });
    const { nodes } = await ime.send('Accessibility.getFullAXTree');
    const field = nodes.find(node => node.name?.value === tool.label && node.role.value === 'textbox');
    assert.equal(field.value.value, '•'.repeat(text.length + 7));
    if (text === '点心') await capture(page, 'composing-' + tool.title);
  }
  await ime.send('Input.insertText', { text: '点心' });
  await ime.detach();
  assert.doesNotMatch(await panel.ariaSnapshot(), /dian|点心|1210/);
  const raw = '点心1210.25';
  async function masked() {
    await expect(input).toHaveValue('•'.repeat(raw.length));
    assert.doesNotMatch(await panel.ariaSnapshot(), /点心|1210|1200/);
    assert.doesNotMatch(await panel.innerHTML(), /点心|1210|1200/);
  }
  await masked();
  await page.route('**' + tool.endpoint + '**', route => route.abort(), { times: 1 });
  for (const name of [tool.submit, '重试']) {
    await searchRequest(page, tool, button(panel, name), raw, group ? 'merchant' : 'query');
    if (name === '重试') await expect(panel).toContainText(/没有符合条件的流水|已归入 0 笔/);
    else await expect(panel.getByRole('alert')).toBeVisible();
    await masked();
  }
  await change(page, { privateMode: false });
  await expect(input).toHaveValue(raw);
  await change(page, { privateMode: true });
  await masked();
  await page.keyboard.press('Escape');
  await button(page, tool.title).click();
  await expect(input).toHaveValue('');
  if (!group) await expect(panel).toContainText('全部月份');
  await change(page, { privateMode: false });
  await input.fill('十一月交通');
  await searchRequest(page, tool, button(panel, tool.submit), '十一月交通');
  await expect(panel.getByRole('listitem')).toHaveCount(1);
  await expect(input).toHaveValue('十一月交通');
  assert.equal(await snapshot(book), original);
});

test('private amounts in evidence, group results, review and details are hidden without changing records', async t => {
  const fixture = await startWorkbench({ empty: true });
  t.after(fixture.close);
  const page = await open(t, 390, fixture);
  const view = await (await page.request.get(fixture.origin + '/api/view')).json();
  const items = [
    ['点心三十六元', '１２３．４５元', 36.56],
    ['早餐２８．４５元', '二十八元', 28.45],
    ['咖啡 87.52 元', '支付87.52', 87.52],
    ['退货十八元', '十八元退还', 18.99],
    ['零食壹拾贰元叁角肆分', '找零三角', 12.34],
    ['晚餐￥３５元六角8分', '现金', 35.68],
  ].map(([merchant, note, amount], i) => ({ merchant, note, amount, type: i === 3 ? 'refund' : 'expense',
    date: '2026-11-' + (19 - i), category: '外食', account: 'acc_cash' }));
  const result = await page.request.post(fixture.origin + '/api/record', { data: { items,
    operation_id: 'privacy-samples', expected_revision: view.revision, context_token: view.write_token } });
  assert.equal(result.status(), 200);
  const original = await snapshot(fixture);
  const leaks = [];
  const sensitive = /三十六|１２３|４５|２８|二十八|87\.52|十八|36\.56|28\.45|18\.99|壹拾贰|叁角|肆分|３５|六角|8分|[¥￥]/g;
  async function inspect(name, scope) {
    await capture(page, 'privacy-' + name);
    for (const content of [await scope.innerText(), await scope.ariaSnapshot()]) {
      if (content.match(sensitive)) leaks.push([name, ...content.match(sensitive)]);
    }
  }
  await change(page, { refreshKey: 1, privateMode: true });
  await button(page, '证据追溯').click();
  const evidence = dialog(page, '证据追溯');
  await expect(evidence).toContainText('全部月份 · 6 笔');
  await expect(evidence).toContainText('2026-11-19');
  await expect(evidence).toContainText('外食');
  await inspect('evidence', evidence);
  await expect(evidence).toContainText('流水编号 ••••');
  await change(page, { privateMode: false });
  for (const item of items) await expect(evidence).toContainText(item.merchant);
  await page.keyboard.press('Escape');
  await change(page, { privateMode: true });
  await button(page, '临时归集').click();
  const group = dialog(page, '临时归集');
  await group.getByLabel('归集内容').fill('点心');
  await button(group, '归集').click();
  await expect(group.getByRole('listitem')).toHaveCount(1);
  await inspect('group', group);
  await page.keyboard.press('Escape');
  await button(page, '待核对').click();
  await page.getByLabel('核对类型').selectOption('unmatched_refund');
  await expect(button(page, '核对详情')).toBeVisible();
  await inspect('review', page.locator('body'));
  await button(page, '核对详情').click();
  await expect(evidence).toContainText('2026-11-16');
  await inspect('detail', evidence);
  await change(page, { privateMode: false });
  await expect(evidence).toContainText('退货十八元');
  await expect(evidence).toContainText('十八元退还');
  assert.equal(await snapshot(fixture), original);
  assert.deepEqual(leaks, []);
});

test('private source filters, references, suggestions and checkup advice keep dates and context', async t => {
  const page = await open(t);
  const original = await snapshot(book);
  const sensitive = /三点五|３７|８５|叁拾|肆角|五分|３角|21\.09|二十八|￥/;
  async function masked(scope, context) {
    await expect(scope).toContainText(context);
    assert.doesNotMatch(await scope.innerText(), sensitive);
    assert.doesNotMatch(await scope.ariaSnapshot(), sensitive);
  }
  await page.route('**/api/view?**', async route => {
    const data = await (await route.fetch()).json();
    if (data.coverage) data.coverage.sources[0].label = '微信三点五元';
    const [row] = data.transactions.rows;
    if (row) row.sources = [{ label: '账单叁拾元肆角五分', ref: '小票３角' }];
    await route.fulfill({ json: data });
  });
  await change(page, { refreshKey: 1, privateMode: true });
  await button(page, '导入覆盖').click();
  await masked(dialog(page, '导入覆盖'), '微信');
  await button(page, /查看微信.*来源流水/).click();
  const panel = dialog(page, '证据追溯');
  await masked(panel, '小票');
  await paste(panel.getByLabel('查找证据'), '￥３７．８５');
  await searchRequest(page, searches[0], button(panel, '查找'), '￥３７．８５');
  await masked(panel, '没有符合条件的流水');
  await page.keyboard.press('Escape');
  await page.keyboard.press('Escape');
  await page.route('**/api/group', async route => {
    const data = await (await route.fetch()).json();
    data.suggestions = [{ by: 'tag', value: '出行二十八块', count: 2 }];
    await route.fulfill({ json: data });
  }, { times: 1 });
  await button(page, '临时归集').click();
  await button(page, '查看归集建议').click();
  const group = dialog(page, '临时归集');
  await masked(group, '出行');
  await searchRequest(page, searches[1], button(group, /出行/), '出行二十八块', 'tag');
  await masked(group, '已归入');
  await group.getByLabel('归集方式').selectOption('member');
  await group.getByLabel('归集内容').fill('合成成员');
  await searchRequest(page, searches[1], button(group, '归集'), '合成成员', 'member');
  await expect(group.getByRole('heading', { name: '归集结果' })).toBeVisible();
  assert.doesNotMatch(await group.ariaSnapshot(), /合成成员/);
  await page.keyboard.press('Escape');
  await page.route('**/api/checkup?**', async route => {
    const data = await (await route.fetch()).json();
    data.groups[0].items[0].detail = '2026-11-06 12:45:00 十一月交通 ￥３７．８５，耗时三分钟';
    data.groups[0].items[0].action = '2026-11 对账，11月6日 核实退款 21.09 或人民币叁拾';
    await route.fulfill({ json: data });
  });
  await button(page, '账目体检').click();
  await button(page, '检查账目').click();
  await masked(page.locator('body'), '2026-11-06 12:45:00 十一月交通');
  await expect(page.locator('body')).toContainText('耗时三分钟');
  await expect(page.locator('body')).toContainText('2026-11 对账，11月6日 核实退款');
  await change(page, { privateMode: false });
  await expect(page.locator('body')).toContainText('￥３７．８５');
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
