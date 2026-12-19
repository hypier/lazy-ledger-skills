import { test, before, after } from 'node:test';
import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import path from 'node:path';
import { chromium, expect } from '@playwright/test';
import { startWorkbench } from './workbench-fixture.mjs';

let browser, fixture;
before(async () => {
  fixture = await startWorkbench();
  browser = await chromium.launch({ channel: process.env.OPENUI_TEST_BROWSER || 'chrome', headless: true,
    args: ['--disable-background-networking', '--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1'] });
});
after(async () => {
  await browser?.close();
  await fixture?.close();
});
const button = (page, name) => page.getByRole('button', { name, exact: true });
const region = (page, name) => page.getByRole('region', { name, exact: true });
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

const month = page => page.getByLabel('月份', { exact: true });
const rows = page => page.getByRole('table', { name: '流水明细', exact: true }).locator('tbody tr');
const nav = (page, name) => button(page.getByRole('navigation', { name: '账本导航' }), name);
const total = page => region(page, '全账本汇总');

for (const width of [1280, 390, 320]) test('packaged daily pages, privacy and navigation at ' + width + 'px', async t => {
  const page = await newPage(t, width);
  const before = await ledger(fixture);
  await page.goto(fixture.origin + '/app');
  await expect(page.getByRole('navigation').getByRole('button')).toHaveText(['总览', '流水', '账户', '预算', '统计', '更多']);
  await expect(month(page)).toHaveValue('2026-11');
  await expect(page.locator('.v5-net')).toContainText('¥70.00');
  await expect(page.locator('.v5-legend')).toContainText('¥741.00');
  await capture(page, 'overview');
  await button(page, '本月结余').click();
  await page.getByRole('button', { name: /十一月交通/ }).press('Enter');
  await expect(rows(page)).toHaveCount(1);
  await rows(page).locator('summary').press('Enter');
  await expect(rows(page)).toContainText('流水编号 tx_fixture_november');
  await capture(page, 'entries');
  await nav(page, '账户').click();
  await expect(button(page, '隐藏金额')).toHaveCount(1);
  await expect(region(page, '当前资产负债')).toContainText('¥2,708.99');
  await button(page, '核对详情').click();
  await expect(page.getByRole('table')).toContainText('测试银行确认余额');
  await capture(page, 'accounts');
  await button(page, '查看预算').click();
  await expect(button(page, '隐藏金额')).toHaveCount(1);
  await expect(region(page, '预算执行')).toContainText('¥35.00');
  await capture(page, 'budget');
  await nav(page, '统计').click();
  await expect(region(page, '本月收支摘要')).toContainText('¥35.00');
  await page.getByRole('tab', { name: '按日期' }).press('ArrowRight');
  await expect(page.getByRole('tab', { name: '按类型' })).toBeFocused();
  await page.getByRole('tab', { name: '按类型' }).press('Home');
  await capture(page, 'statistics');
  await button(page, '查看月报').click();
  await page.getByText('展开月度账单').click();
  await expect(region(page, '月度账单')).toContainText('¥70.00');
  await capture(page, 'monthly');
  await nav(page, '更多').click();
  await expect(button(page, '账目体检')).toBeVisible();
  await capture(page, 'more');
  await button(page, '账目体检').click();
  await button(page, '检查账目').click();
  await expect(region(page, '账目体检')).toContainText('5 笔');
  await capture(page, 'checkup');
  await button(page, '待核对').click();
  await expect(region(page, '待核对')).toContainText('退款待匹配');
  await capture(page, 'review');
  await button(page, '隐藏金额').click();
  for (const [label, selector] of [['总览', '.v5-summary'], ['流水', '.ve-table'], ['账户', '.fa-totals'],
    ['预算', '.fa-budget'], ['统计', '.ls-tabs'], ['更多', '.mt-feature']]) {
    await nav(page, label).click();
    await expect(page.locator(selector)).toBeVisible();
    await expect(button(page, '显示金额')).toHaveCount(1);
    assert.doesNotMatch(await page.locator('main').ariaSnapshot(), /¥|776\.00|741\.00|35\.00|1,248\.90|22\.45/);
  }
  await button(page, '旧版报告').click();
  await expect(page.getByRole('dialog')).toContainText('隐私模式');
  await expect(page.getByRole('dialog').getByRole('link')).toHaveCount(0);
  assert.deepEqual(await ledger(fixture), before);
});

test('direct links, aliases and hash history preserve old URLs', async t => {
  const page = await newPage(t, 1280);
  for (const [names, title] of [
    [['transactions', 'ledger'], '流水明细'], [['accounts', 'book'], '资金账户'],
    [['reports', 'statistics', 'charts', 'bill'], '统计分析'], [['reconcile', 'checkup'], '账目体检与核对'],
    [['monthly'], '月度报表'], [['review'], '待核对'], [['budget'], '家庭预算'], [['more'], '更多'],
    [['overview', 'unknown'], '家庭财务总览'],
  ]) {
    for (const name of names) {
      await page.goto(fixture.origin + '/app#' + name);
      await expect(page.getByRole('heading', { level: 1 })).toHaveText(title);
      assert.equal(new URL(page.url()).hash, '#' + name);
    }
  }
});

test('real all-period totals and five latest rows ignore filters and pagination, restore the source month', async t => {
  const page = await newPage(t, 390);
  await page.goto(fixture.origin + '/app');
  await month(page).selectOption('2026-10');
  await month(page).selectOption('all');
  await expect(page).toHaveURL(fixture.origin + '/app#transactions');
  const summary = total(page);
  await expect(summary).toContainText('65 笔');
  await summary.locator('summary').click();
  for (const value of ['¥100.00', '¥776.00', '¥5.00', '-¥671.00', '¥2,708.99', '¥20.01', '¥2,729.00',
    '未标注', '转账 · 1 笔', '净转入 -¥40.00', '工作净所得', '全期待核对 · 3 项']) {
    await expect(summary).toContainText(value);
  }
  const recent = summary.getByRole('button', { name: /2026-11-/ });
  await expect(recent).toHaveCount(5);
  const labels = await recent.allTextContents();
  await capture(page, 'all');
  await button(page, '下一页').click();
  await expect(rows(page).first()).toContainText('午餐商户 40');
  await expect(recent).toHaveCount(5);
  assert.deepEqual(await recent.allTextContents(), labels);
  const search = page.getByRole('searchbox', { name: '搜索', exact: true });
  await search.fill('十一月交通');
  await expect(rows(page)).toHaveCount(1);
  await expect(summary).toContainText('¥776.00');
  await expect(recent).toHaveCount(5);
  assert.deepEqual(await recent.allTextContents(), labels);
  await summary.getByRole('button', { name: /^支出/ }).click();
  await expect(region(page, '流水筛选')).toContainText('62 笔');
  await summary.getByRole('button', { name: /^转账/ }).click();
  await expect(rows(page)).toHaveCount(1);
  await expect(rows(page)).toContainText('十一月调拨');
  await summary.getByRole('button', { name: /未标注/ }).click();
  await expect(rows(page)).toContainText('十一月收入');
  await summary.getByRole('button', { name: /十一月退款/ }).click();
  await expect(rows(page)).toContainText('十一月退款');
  await button(page, '隐藏金额').click();
  assert.doesNotMatch(await summary.ariaSnapshot(), /¥|776\.00|671\.00|十一月退款/);
  await capture(page, 'all-private');
  await button(page, '显示金额').click();
  await summary.getByRole('button', { name: /全期待核对/ }).click();
  await expect(region(page, '待核对')).toContainText('3 项');
  await expect(month(page)).toHaveValue('all');
  await button(page, '核对详情').click();
  await button(page.getByRole('dialog'), '查看流水').click();
  await expect(month(page)).toHaveValue('2026-11');
  await expect(rows(page)).toContainText('十一月退款');
  await page.goBack();
  await expect(month(page)).toHaveValue('all');
  await page.goBack();
  await button(page, '全期体检').click();
  await expect(month(page)).toHaveValue('all');
  const checked = page.waitForResponse(r => r.url().includes('/api/checkup?month=all'));
  await button(page, '检查账目').click();
  assert.equal((await checked).status(), 200);
  await expect(region(page, '账目体检')).toContainText('65 笔');
  const deep = page.waitForResponse(r => r.url().endsWith('checkup?deep=1&limit=100'));
  await button(page, '全账本详查').click();
  assert.equal((await deep).status(), 200);
  await expect(page.getByText('全账本详查结果')).toBeVisible();
  await button(page, '临时归集').click();
  const group = page.waitForRequest(r => r.url().endsWith('/api/group'));
  await button(page, '查看归集建议').click();
  assert.equal((await group).postDataJSON().month, 'all');
  await page.keyboard.press('Escape');
  await button(page, '月度支出体检').click();
  await expect(page.getByRole('dialog')).toContainText('2026-11');
  const check = page.waitForRequest(r => r.url().endsWith('month-check?details=1&month=2026-11'));
  await button(page, '查看支出变化').click();
  await check;
  await expect(page.getByRole('dialog')).toContainText('706.00');
  await page.keyboard.press('Escape');
  await page.goBack();
  await button(page, '返回单月').click();
  await expect(month(page)).toHaveValue('2026-10');
});

// A detached sign fits the viewport. Measure each amount's text fragments and both endpoints.
async function checkAmountLines(region, expected) {
  const { amounts, overflow } = await region.evaluate(root => {
    const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
    const results = [];
    for (let node; (node = walker.nextNode());) {
      for (const match of node.data.matchAll(/[+−-]?¥[\d,]+\.\d{2}/g)) {
        const range = document.createRange();
        const end = match.index + match[0].length;
        range.setStart(node, match.index);
        range.setEnd(node, end);
        const rects = [...range.getClientRects()];
        range.setEnd(node, match.index + 1);
        const first = range.getBoundingClientRect().top;
        range.setEnd(node, end);
        range.setStart(node, end - 1);
        const last = range.getBoundingClientRect().top;
        const card = node.parentElement.closest('small, button, .wb-totals > div, p, td, .ls-net, .ls-value, .v5-limit');
        const bounds = card.getBoundingClientRect();
        const group = card.closest('.ls-bar, .ls-metrics, .ls-hero, .v5-budget, tr');
        const peers = group ? [...group.children].filter(el => !el.contains(node)).map(el => el.getBoundingClientRect()) : [];
        results.push({
          text: match[0], first, last, width: innerWidth, lines: new Set(rects.map(rect => Math.round(rect.top))).size,
          fits: bounds.left >= 0 && bounds.right <= innerWidth && card.scrollWidth <= card.clientWidth + 1 &&
            rects.every(r => r.width > 0 && r.left >= bounds.left - 1 && r.right <= bounds.right + 1 &&
              !peers.some(p => r.left < p.right && r.right > p.left && r.top < p.bottom && r.bottom > p.top)),
        });
      }
    }
    return { amounts: results, overflow: root.scrollWidth > root.clientWidth + 1 || document.documentElement.scrollWidth > innerWidth };
  });
  assert.equal(overflow, false, 'horizontal overflow at ' + amounts[0]?.width);
  for (const text of expected) assert.ok(amounts.some(row => row.text === text), text);
  assert.deepEqual(amounts.filter(row => row.lines !== 1 || row.first !== row.last || !row.fits), []);
}

async function checkEntryLayout(table, signed) {
  await checkAmountLines(table, signed);
  const collisions = await table.locator('tbody tr').evaluateAll(rows => rows.filter(row => {
    const headings = row.closest('table').tHead.rows[0].cells;
    if (innerWidth > 760 && [...row.cells].some((cell, i) => {
      const column = cell.getBoundingClientRect();
      const header = headings[i].getBoundingClientRect();
      return Math.abs(column.left - header.left) > 1 || Math.abs(column.right - header.right) > 1;
    })) return true;
    const amount = row.querySelector('.ve-number strong').getBoundingClientRect();
    const edit = row.querySelector('button').getBoundingClientRect();
    const overlap = (a, b) => a.left < b.right && a.right > b.left && a.top < b.bottom && a.bottom > b.top;
    const labels = row.querySelectorAll('td:first-child strong, summary, details[open] small');
    return edit.left < 0 || edit.right > innerWidth || !edit.width || !edit.height || overlap(amount, edit) ||
      [...labels].some(label => [...label.getClientRects()].some(box => overlap(amount, box) || overlap(edit, box)));
  }).map(row => row.querySelector('.ve-number').innerText));
  assert.deepEqual(collisions, []);
}

const amountCases = [
  {
    name: 'long label', empty: false, transfer: '-¥240.00', recent: '¥12,345,678.98',
    items: [
      { date: '2026-11-10', account: 'acc_fixture_cash', type: 'transfer', to_account: 'acc_cash', amount: 200 },
      { date: '2026-11-11', account: 'acc_cash', type: 'expense', category: '外食', amount: 12345678.98,
        merchant: '较长的合成商户名称用于核对最近流水' },
    ],
  },
  ...[
    [183567.46, '¥183,567.46'],
    [987654.32, '¥987,654.32', '-¥965,153.40', '-¥843,858.84', '-¥878,858.96'],
    [1234567.89, '¥1,234,567.89', '-¥1,212,066.97', '-¥1,090,772.41', '-¥1,125,772.53'],
    [12345678.98, '¥12,345,678.98', '-¥12,323,178.06', '-¥12,201,883.50', '-¥12,236,883.62'],
  ].map(([expense, recent, budget, net, bank]) => ({
    name: budget ? 'long merchant ' + expense : 'large transfer',
    empty: true, transfer: '-¥35,000.12', recent, expense, budget, net, bank,
    signed: ['+¥142,560.92', '−' + recent, '+¥1,234.56', '¥35,000.12'],
    items: [
      { date: '2026-12-11', type: 'income', amount: 142560.92, merchant: '奖金', category: '收入' },
      { date: '2026-12-12', type: 'expense', amount: expense, category: '其他',
        merchant: budget ? '较长的合成商户名称用于核对家具购置及送装费用' : '家具' },
      { date: '2026-12-13', type: 'refund', amount: 1234.56, merchant: '退款', category: '其他' },
      { date: '2026-12-14', type: 'transfer', amount: 35000.12, merchant: '调拨', to_account: 'acc_cash' },
    ].map(item => ({ ...item, account: 'acc_bank' })),
  })),
];

async function checkPrivateAmounts(page) {
  await button(page, '隐藏金额').click();
  const main = page.locator('main');
  await expect(main).toContainText('••••');
  for (const value of [await main.innerText(), await main.ariaSnapshot()]) {
    assert.doesNotMatch(value.replaceAll(',', ''), /¥|\d{5,}\.\d{2}/);
  }
  await button(page, '显示金额').click();
}

async function checkLargeBalances(page, sample) {
  const budget = page.locator('.v5-budget');
  await expect(budget).toContainText(sample.budget);
  const largeScreens = [320, 1040, 1041, 1080, 1148, 1149, 1536].map(width => [width, 1024]);
  for (const [width, height] of [[1041, 864], [1041, 865], ...largeScreens]) {
    await page.setViewportSize({ width, height });
    await checkAmountLines(budget, [sample.budget, '¥22,500.92']);
    assert.ok(await budget.evaluate(el => el.querySelector('.v5-meters i').clientWidth > 0));
  }
  await checkPrivateAmounts(page);
  await nav(page, '账户').click();
  const balances = page.getByRole('table', { name: '账户余额' });
  await expect(balances).toContainText(sample.bank);
  for (const expanded of [false, true]) {
    if (expanded) await button(page, '核对详情').click();
    await expect(button(page, '核对详情')).toHaveAttribute('aria-expanded', String(expanded));
    for (const width of [320, 360, 375, 390, 600, 601, 602, 820, 821, 840, 867, 868, 1536]) {
      await page.setViewportSize({ width, height: 1024 });
      await checkAmountLines(balances, [sample.net, sample.bank]);
    }
  }
  await checkPrivateAmounts(page);
  await nav(page, '统计').click();
  for (const label of ['支出分类', '成员支出']) {
    const monthly = label === '成员支出';
    if (monthly) await button(page, '查看月报').click();
    const summary = region(page, '本月收支摘要');
    const bars = region(page, label);
    await expect(bars).toContainText(sample.recent);
    for (const width of [320, 360, 375, 380, 381, 390, 412, 720, 721, 768, 912, 960, 961, 980, 981, 1024, 1040, 1041, 1536]) {
      await page.setViewportSize({ width, height: 1024 });
      await checkAmountLines(summary, [sample.net, sample.recent, '¥142,560.92', '¥1,234.56']);
      await checkAmountLines(bars, [sample.recent]);
      if (monthly) await checkAmountLines(region(page, '各月记录'), [sample.net, sample.recent]);
    }
    await checkPrivateAmounts(page);
  }
  await nav(page, '总览').click();
}

for (const sample of amountCases) test('packaged all-month amounts stay on one line with a ' + sample.name, async t => {
  const book = await startWorkbench({ empty: sample.empty });
  t.after(book.close);
  const page = await newPage(t, 390, book);
  async function seed(endpoint, data) {
    const view = await (await page.request.get(book.origin + '/api/view')).json();
    const saved = await page.request.post(book.origin + '/api/' + endpoint, { data: {
      expected_revision: view.revision, context_token: view.write_token, operation_id: 'amounts-' + endpoint, ...data,
    } });
    assert.equal(saved.status(), 200, await saved.text());
  }
  await seed('record', { items: sample.items });
  if (sample.budget) await seed('budgets', { month: '2026-12', amount: 22500.92 });
  const before = await readFile(book.file, 'utf8');
  await page.goto(book.origin + '/app');
  if (sample.budget) await checkLargeBalances(page, sample);
  const widths = [320, 390, 760, 761, 768, 800, 810, 819, 820, 850, 900, 960, 966, 967, 980, 981, 1024, 1536];
  const entries = page.getByRole('table', { name: '流水明细' });
  async function checkEntries() {
    const expense = entries.locator('tbody tr').filter({ hasText: '家具' });
    const source = expense.locator('summary');
    for (const expanded of [false, true]) {
      if (expanded) {
        await source.click();
        await expect(entries.locator('details[open]').getByText(/流水编号/)).toBeVisible();
      }
      for (const width of widths) {
        await page.setViewportSize({ width, height: 844 });
        await checkEntryLayout(entries, sample.signed);
        if (!sample.budget || [760, 761, 966, 967, 980, 981].includes(width)) {
          await button(expense, '编辑').click({ trial: true });
        }
      }
    }
    await page.setViewportSize({ width: 761, height: 1024 });
    await button(expense, '编辑').click();
    await expect(page.getByRole('dialog').getByLabel('金额', { exact: true })).toHaveValue(String(sample.expense));
    await page.keyboard.press('Escape');
    await source.click();
    await checkPrivateAmounts(page);
  }
  if (sample.signed) {
    await button(page, '本月结余').click();
    const dialog = page.getByRole('dialog', { name: '本月结余明细' });
    await expect(dialog).toContainText('净转入 ' + sample.transfer);
    for (const width of widths) {
      await page.setViewportSize({ width, height: 844 });
      await checkAmountLines(dialog, [sample.transfer, sample.recent]);
    }
    await page.keyboard.press('Escape');
    await nav(page, '流水').click();
    await expect(rows(page)).toHaveCount(4);
    await checkEntries();
  }
  await month(page).selectOption('all');
  const summary = total(page);
  await summary.locator('summary').click();
  await expect(summary).toContainText('当前账面净资产');
  await expect(summary).toContainText('净转入 ' + sample.transfer);
  for (const width of widths) {
    await page.setViewportSize({ width, height: width < 600 ? 844 : 1024 });
    await checkAmountLines(summary, [sample.transfer, sample.recent]);
    assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
    if (process.env.OPENUI_SCREENSHOT_DIR && [320, 390, 768, 1536].includes(width)) await summary.screenshot({
      path: path.join(process.env.OPENUI_SCREENSHOT_DIR, 'all-' + sample.name.replace(' ', '-') + '-' + width + '.png'),
    });
  }
  if (sample.signed) await checkEntries();
  assert.equal(await readFile(book.file, 'utf8'), before);
});

test('search, private input, back, forward and account-wide drilldown restore the right filters', async t => {
  const page = await newPage(t, 320);
  await page.goto(fixture.origin + '/app#accounts');
  await month(page).selectOption('2026-10');
  await button(page, '查看测试储蓄卡流水').click();
  await expect(month(page)).toHaveValue('all');
  await expect(page.getByLabel('账户', { exact: true })).toHaveValue('acc_fixture_cash');
  const search = page.getByRole('searchbox', { name: '搜索', exact: true });
  await search.fill('午餐');
  await expect(region(page, '流水筛选')).toContainText('60 笔');
  await button(page, '下一页').click();
  await expect(rows(page).first()).toContainText('午餐商户 35');
  await button(page, '返回单月').click();
  await expect(search).toHaveValue('午餐');
  await expect(month(page)).toHaveValue('2026-10');
  await button(page, '隐藏金额').click();
  await page.keyboard.press('/');
  const keyword = page.getByRole('dialog').getByLabel('关键词');
  await keyword.pressSequentially('12.35');
  assert.equal(await keyword.inputValue(), '•••••');
  const queried = page.waitForRequest(r => new URL(r.url()).searchParams.get('query') === '12.35');
  assert.doesNotMatch(await page.getByRole('dialog').ariaSnapshot(), /12\.35/);
  await keyword.press('Enter');
  const params = new URL((await queried).url()).searchParams;
  assert.equal(params.get('month'), '2026-10');
  assert.equal(params.has('account'), false);
  await expect(region(page, '流水筛选')).toContainText('60 笔');
  await expect(page.getByLabel('账户', { exact: true })).toHaveValue('');
  assert.doesNotMatch(await page.locator('body').ariaSnapshot(), /12\.35/);
  assert.doesNotMatch(await page.evaluate(() => location.href + JSON.stringify(history.state)), /12\.35|acc_fixture_cash/);
  await button(page, '显示金额').click();
  await expect(search).toHaveValue('12.35');
  await page.goBack();
  await expect(search).toHaveValue('午餐');
  await expect(page.getByLabel('账户', { exact: true })).toHaveValue('acc_fixture_cash');
  await page.goForward();
  await expect(search).toHaveValue('12.35');
  await nav(page, '预算').click();
  await nav(page, '流水').click();
  await expect(search).toHaveValue('12.35');
});

test('monthly and evidence links select the transaction month, review links open the exact account', async t => {
  const page = await newPage(t, 1280);
  await page.goto(fixture.origin + '/app#reports');
  await button(page, '查看月报').click();
  await button(page, '查看2026-10支出流水').click();
  await expect(month(page)).toHaveValue('2026-10');
  await expect(region(page, '流水筛选')).toContainText('60 笔');
  await page.goBack();
  await expect(month(page)).toHaveValue('2026-11');
  await nav(page, '更多').click();
  await button(page, '导入覆盖').click();
  await page.getByRole('button', { name: /查看微信来源流水/ }).click();
  const evidence = page.getByRole('dialog', { name: '证据追溯' });
  await evidence.getByLabel('查找证据').fill('wechat-fixture-01');
  await button(evidence, '查找').click();
  await button(evidence, '查看流水').click();
  await expect(month(page)).toHaveValue('2026-10');
  await expect(rows(page)).toHaveCount(1);
  await expect(rows(page)).toContainText('午餐商户 01');
  await page.goBack();
  await button(page, '待核对').click();
  const credit = page.getByRole('listitem').filter({ hasText: '测试信用卡' });
  await button(credit, '核对账户').click();
  await expect(month(page)).toHaveValue('2026-11');
  await expect(button(page, '核对详情')).toHaveAttribute('aria-expanded', 'true');
  await expect(page.getByRole('row').filter({ hasText: '测试信用卡' })).toContainText('¥2.00');
  await expect(button(page, '查看测试信用卡流水')).toBeFocused();
  await nav(page, '总览').click();
  await nav(page, '账户').click();
  await expect(button(page, '核对详情')).toHaveAttribute('aria-expanded', 'false');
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

test('closing More analysis cancels a pending local capability check before summary disclosure', async t => {
  const page = await newPage(t, 390);
  await page.addInitScript(() => {
    window.created = 0;
    Object.defineProperty(window, 'LanguageModel', { value: {
      availability() { return new Promise(resolve => { window.finish = resolve; }); },
      create() { window.created++; },
    } });
  });
  await page.goto(fixture.origin + '/app#more');
  await button(page, '本机 AI 分析').click();
  const dialog = page.getByRole('dialog');
  await button(dialog, '在本机解读').click();
  await expect(button(dialog, '解读中…')).toBeDisabled();
  await page.keyboard.press('Escape');
  await expect(dialog).toHaveCount(0);
  await button(page, '隐藏金额').click();
  await page.evaluate(() => window.finish('available'));
  assert.equal(await page.evaluate(() => window.created), 0);
});

test('a private paste from an all-scope review filters all months, normal Chinese search still works', async t => {
  const page = await newPage(t, 390);
  await page.goto(fixture.origin + '/app#review');
  await month(page).selectOption('2026-10');
  await expect(region(page, '待核对')).toContainText('0 项');
  await month(page).selectOption('all');
  await expect(region(page, '待核对')).toContainText('3 项');
  await button(page, '隐藏金额').click();
  await button(page, '搜索流水').click();
  const input = page.getByRole('dialog').getByLabel('关键词');
  // Simulate a paste in the isolated document without touching the OS clipboard.
  await input.evaluate(field => {
    const data = '22.45';
    const clipboardData = new DataTransfer();
    clipboardData.setData('text/plain', data);
    if (field.dispatchEvent(new ClipboardEvent('paste', { clipboardData, bubbles: true, cancelable: true }))) {
      field.setRangeText(data, field.selectionStart, field.selectionEnd, 'end');
      field.dispatchEvent(new InputEvent('input', { data, inputType: 'insertFromPaste', bubbles: true }));
    }
  });
  await expect(input).toHaveValue('•••••');
  await capture(page, 'private-paste');
  await input.press('Enter');
  await expect(month(page)).toHaveValue('all');
  await expect(rows(page)).toHaveCount(1);
  await expect(rows(page)).toContainText('十一月交通');
  assert.doesNotMatch(await page.locator('body').ariaSnapshot(), /22\.45|¥/);
  await button(page, '显示金额').click();
  await button(page, '搜索流水').click();
  await input.fill('午餐商户');
  await input.press('Enter');
  await expect(region(page, '流水筛选')).toContainText('60 笔');
  await expect(rows(page)).toHaveCount(25);
  await button(page, '返回单月').click();
  await expect(month(page)).toHaveValue('2026-10');
  await expect(page.getByRole('searchbox', { name: '搜索', exact: true })).toHaveValue('午餐商户');
});

for (const width of [390, 1536]) for (const hidden of [false, true]) {
  const mode = hidden ? 'private' : 'normal';
  test('packaged evidence, grouping and review in ' + mode + ' mode at ' + width + 'px', async t => {
    const book = await startWorkbench({ empty: true });
    t.after(book.close);
    const page = await newPage(t, width, book);
    const view = await (await page.request.get(book.origin + '/api/view')).json();
    // Grouping searches text, while evidence also matches the numeric amount.
    const items = [
      { date: '2026-11-20', merchant: '合成采购', amount: 1210.25, category: '外食', note: '含税 1210.25' },
      { date: '2026-11-11', merchant: '点心三十六元', amount: 36, category: '外食', note: '同行测试' },
      { date: '2026-11-12', merchant: '早餐２８．４５元', amount: 28.45, category: '外食', note: '同行测试' },
      { date: '2026-11-13', merchant: '退货十八元', amount: 18, category: '服饰', type: 'refund', note: '同行测试' },
    ];
    const seed = await page.request.post(book.origin + '/api/record', { data: {
      expected_revision: view.revision, context_token: view.write_token, operation_id: 'more-private', items,
    } });
    assert.equal(seed.status(), 200);
    const before = await readFile(book.file, 'utf8');
    const leaks = [];
    async function check(element, name, visible) {
      const text = await element.innerText();
      const snapshot = await element.ariaSnapshot();
      if (hidden) {
        const sensitive = /1,?210\.25|三十六|２８．４５|十八|36\.00|28\.45|18\.00/;
        if (sensitive.test(text)) leaks.push(name + ' screen');
        if (sensitive.test(snapshot)) leaks.push(name + ' accessibility');
        await capture(page, name);
      } else {
        for (const merchant of visible) {
          assert.ok(text.includes(merchant), name + ' screen');
          assert.ok(snapshot.includes(merchant), name + ' accessibility');
        }
      }
    }

    async function search(route, tool, query, expected) {
      const evidence = tool === '证据追溯';
      const name = route + (evidence ? '-evidence' : '-group');
      await button(page, tool).click();
      const dialog = page.getByRole('dialog', { name: tool });
      const input = dialog.getByLabel(evidence ? '查找证据' : '归集内容');
      async function checkInput(stage) {
        const value = await input.inputValue();
        if (hidden && /\d/.test(value)) leaks.push(name + stage + ' input');
        if (!hidden) {
          assert.equal(value, query);
          assert.ok((await input.ariaSnapshot()).includes(query));
        }
        await check(dialog, name + stage, stage === '-before' ? [] : expected);
      }
      if (query === '1210.25') {
        await input.pressSequentially(query);
        await checkInput('-before');
      } else await input.fill(query);
      const pending = page.waitForResponse(r => evidence
        ? r.url().startsWith(book.origin + '/api/view?') && !!new URL(r.url()).searchParams.get('query')
        : r.url() === book.origin + '/api/group');
      await button(dialog, evidence ? '查找' : '归集').click();
      const result = await pending;
      assert.equal(result.status(), 200);
      const params = evidence ? Object.fromEntries(new URL(result.url()).searchParams) : result.request().postDataJSON();
      assert.equal(params.query, query);
      assert.equal(params.month, evidence ? 'all' : '2026-11');
      const body = await result.json();
      const matches = evidence ? body.transactions.rows : body.candidates;
      assert.deepEqual(matches.map(row => row.merchant).sort(), [...expected].sort());
      await expect(dialog).toContainText((evidence ? '全部月份 · ' : '待确认 ') + expected.length + ' 笔');
      await expect(dialog.getByRole('listitem')).toHaveCount(expected.length);
      await checkInput('-after');
      await page.keyboard.press('Escape');
      await expect(dialog).toHaveCount(0);
    }

    await page.goto(book.origin + '/app#more');
    if (hidden) await button(page, '隐藏金额').click();
    for (const route of ['more', 'reconcile']) {
      if (route === 'reconcile') await button(page, '账目体检').click();
      await expect(page).toHaveURL(book.origin + '/app#' + route);
      await expect(button(page, hidden ? '显示金额' : '隐藏金额')).toBeVisible();
      for (const tool of ['证据追溯', '临时归集']) {
        await search(route, tool, '1210.25', ['合成采购']);
        if (route === 'more') await search('merchant', tool, '同行测试', items.slice(1).map(row => row.merchant));
      }
    }
    await button(page, '待核对').click();
    const review = region(page, '待核对');
    const refund = review.getByRole('listitem').filter({ hasText: '退款待匹配' });
    await expect(refund).toBeVisible();
    await check(review, 'refund-queue', ['退货十八元']);
    await button(refund, '核对详情').click();
    const details = page.getByRole('dialog', { name: '证据追溯' });
    await expect(details).toContainText('2026-11-13');
    await check(details, 'refund-details', ['退货十八元']);
    assert.equal(await readFile(book.file, 'utf8'), before);
    assert.deepEqual(leaks, []);
  });
}
