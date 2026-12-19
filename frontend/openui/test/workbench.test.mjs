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
  browser = await chromium.launch({ channel: process.env.OPENUI_TEST_BROWSER || 'chrome', headless: true });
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

test('live workbench links charts to filtered transactions and keeps balance reconciliation on demand', async t => {
  const page = await browser.newPage();
  t.after(() => page.close());
  const errors = [];
  page.on('pageerror', error => errors.push(error.message));
  await openMonth(page, '2026-11');
  await button(page, '总览').click();
  await expect(page.getByText('¥35.00', { exact: true }).first()).toBeVisible();
  await field(page, '月份').selectOption('2026-10');
  await button(page, '流水').click();
  await expect(flow(page).getByText('午餐商户 60')).toBeVisible();
  await field(page, '来源').selectOption('wechat');
  await field(page, '搜索').fill('午餐商户');
  await expect(flow(page).getByText('午餐商户 55')).toBeVisible();
  await expect(flow(page).getByText('午餐商户 60')).toHaveCount(0);
  await button(page, '下一页').click();
  await expect(flow(page).getByText('午餐商户 55')).toHaveCount(0);
  await expect(button(page, '上一页')).toBeEnabled();
  await field(page, '搜索').fill('wechat-fixture-01');
  const row = flow(page).getByRole('row').filter({ hasText: '午餐商户 01' });
  await expect(row).toBeVisible();
  await expect(flow(page).locator('tbody tr')).toHaveCount(1);
  await row.getByText('查看来源', { exact: true }).click();
  await expect(row.getByText('微信 · wechat-fixture-01', { exact: true })).toBeVisible();
  await button(page, '统计').click();
  await dimension(page, '按分类').click();
  await button(page, '查看餐饮流水').click();
  await expect(flow(page)).toBeVisible();
  await expect(flow(page).getByText('午餐商户 60')).toBeVisible();
  await button(page, '账户').click();
  const balances = page.getByRole('table', { name: '账户余额', exact: true });
  const primaryAccounts = balances.getByRole('rowgroup', { name: '主账户', exact: true });
  const separateAccounts = balances.getByRole('rowgroup', { name: '单列账户', exact: true });
  const account = primaryAccounts.getByRole('row').filter({ hasText: '测试储蓄卡' });
  const matchedAccount = primaryAccounts.getByRole('row').filter({ hasText: '测试信用卡' });
  const reconciliation = button(page, '核对详情');
  const balanceColumns = ['账户', '账面余额', '最近确认'];
  const confirmationScope = account.getByText('2026-11-04 · 测试银行确认余额', { exact: true });
  const confirmedBalance = account.getByText('¥87.65', { exact: true });
  const matchedConfirmation = matchedAccount.getByRole('cell').nth(1);
  await expect(reconciliation).toHaveAttribute('aria-expanded', 'false');
  await expect(balances.getByRole('columnheader')).toHaveText(balanceColumns);
  await expect(account.getByRole('cell')).toHaveText(['¥1,301.55', '¥87.65']);
  await expect(matchedAccount.getByRole('cell')).toHaveText(['-¥20.01', '']);
  await expect(confirmationScope).toBeHidden();
  await expect(account.getByText('¥1,248.90', { exact: true })).toBeHidden();
  await expect(balances.getByText('历史期初未确认')).toBeHidden();
  await expect(primaryAccounts.getByText('¥1,308.99', { exact: true })).toBeVisible();
  await expect(primaryAccounts.getByRole('button', { name: '查看测试信用卡流水' })).toBeVisible();
  await expect(primaryAccounts).not.toContainText(/测试工作账户|测试家庭账户/);
  await expect(separateAccounts.getByRole('button')).toHaveCount(2);
  await expect(separateAccounts.getByRole('button', { name: '查看测试工作账户流水' })).toBeVisible();
  await expect(separateAccounts.getByRole('button', { name: '查看测试家庭账户流水' })).toBeVisible();
  await expect(separateAccounts.getByRole('cell', { name: '—', exact: true })).toHaveCount(2);
  await reconciliation.click();
  await expect(reconciliation).toHaveAttribute('aria-expanded', 'true');
  await expect(balances.getByRole('columnheader')).toHaveText([...balanceColumns, '差额']);
  await expect(confirmedBalance).toBeVisible();
  await expect(confirmationScope).toBeVisible();
  await expect(account).toContainText('¥1,248.90');
  await expect(matchedConfirmation.getByText('-¥20.01', { exact: true })).toBeVisible();
  await expect(matchedConfirmation).toContainText('测试信用卡确认余额');
  await expect(matchedAccount.getByRole('cell', { name: '¥2.00', exact: true })).toBeVisible();
  await reconciliation.click();
  await expect(reconciliation).toHaveAttribute('aria-expanded', 'false');
  await expect(balances.getByRole('columnheader')).toHaveText(balanceColumns);
  await expect(confirmedBalance).toBeVisible();
  await expect(matchedConfirmation).toBeEmpty();
  await expect(confirmationScope).toBeHidden();
  await expect(account.getByText('¥1,248.90', { exact: true })).toBeHidden();

  await page.setViewportSize({ width: 390, height: 850 });
  await expect(primaryAccounts.getByText('¥1,308.99', { exact: true })).toBeInViewport({ ratio: 1 });
  await expect(confirmedBalance).toBeInViewport({ ratio: 1 });
  assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true);
  await button(page, '体检').click();
  await expect(page.getByText(/2026-10-28/).first()).toBeVisible();
  assert.deepEqual(errors, []);
});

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
  for (const text of ['共 5 笔', '¥42.00', '¥13.00', '-¥5.00']) await expect(summary).toContainText(text);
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

test('monthly report compares the selected month and drills down by date, category, type and account', async t => {
  const page = await browser.newPage({ viewport: { width: 811, height: 1017 } });
  t.after(() => page.close());
  await openMonth(page, '2026-11');
  const report = async name => {
    await button(page, '统计').click();
    if (name) await dimension(page, name).click();
  };
  const rows = flow(page).locator('tbody tr');
  await report();
  await expect(page.getByRole('heading', { name: '月度报表', exact: true })).toBeVisible();
  for (const amount of ['¥100.00', '¥35.00', '¥5.00', '¥70.00']) {
    await expect(page.getByText(amount, { exact: true }).first()).toBeVisible();
  }
  const summary = page.getByRole('region', { name: '本月收支摘要', exact: true });
  await expect(summary).toContainText('已记录 5 笔');
  for (const [label, count] of [['家庭收入', 1], ['支出', 2], ['退款', 1]]) {
    const card = summary.getByRole('article').filter({ has: button(page, `查看本月${label}流水`) });
    await expect(card).toContainText(`${count} 笔`);
  }
  const neutralSummary = page.getByRole('region', { name: '不计收支汇总', exact: true });
  await expect(neutralSummary).toContainText('共 1 笔');
  await expect(neutralSummary).toContainText('¥40.00');
  const neutralTransferCard = neutralSummary.getByRole('article').filter({ has: button(page, '查看本月不计收支转账流水') });
  await expect(neutralTransferCard).toContainText('1 笔');
  await expect(dimension(page, '按日期')).toHaveAttribute('aria-selected', 'true');
  await expect(page.getByRole('heading', { name: '每日收支', exact: true })).toBeVisible();
  for (const heading of ['支出占比', '收支类型', '账户收支', '月度账单']) {
    await expect(page.getByRole('heading', { name: heading, exact: true })).toBeHidden();
  }

  const daily = page.getByRole('region', { name: '每日收支', exact: true });
  const dailyAxes = daily.locator('.wb-month-axis');
  await expect(dailyAxes).toHaveCount(3);
  const upperTicks = [];
  for (const [id, label] of [['income', '家庭收入'], ['expense', '支出'], ['refund', '退款']]) {
    const axis = dailyAxes.and(page.locator(`[data-series="${id}"]`));
    const ticks = axis.locator('.wb-month-axis-tick');
    await expect(axis.getByText(label, { exact: true })).toBeVisible();
    await expect(ticks.filter({ hasText: /^¥0(?:\.00)?$/ })).toBeVisible();
    upperTicks.push(await ticks.first().innerText());
  }
  assert.equal(new Set(upperTicks).size, 3);
  const dateSelect = field(daily, '查看日期');
  await dateSelect.selectOption('2026-11-04');
  await expect(button(daily, '查看2026-11-04支出流水')).toContainText('¥22.45');
  await expect(daily.locator('.wb-month-day-details')).toContainText('2 笔');
  for (const [label, count] of [['家庭收入', 1], ['支出', 1], ['退款', 0]]) {
    await expect(button(daily, `查看2026-11-04${label}流水`)).toContainText(`${count} 笔`);
  }
  await button(daily, '查看2026-11-05流水').hover();
  await expect(dateSelect).toHaveValue('2026-11-05');
  await expect(daily.locator('.wb-month-day-details')).toContainText('3 笔');
  const novemberFourth = button(page, '查看2026-11-04流水');
  await expect(novemberFourth.locator('.wb-month-income')).toBeVisible();
  await expect(novemberFourth.locator('.wb-month-expense')).toBeVisible();
  await novemberFourth.click();
  await expect(rows).toHaveCount(2);
  await expect(flow(page)).toContainText('十一月收入');
  await expect(flow(page)).toContainText('十一月交通');
  await expect(flow(page)).not.toContainText('十一月餐饮');

  await report('按分类');
  await expect(page.getByRole('heading', { name: '每日收支', exact: true })).toBeHidden();
  await expect(page.getByRole('heading', { name: '支出占比', exact: true })).toBeVisible();
  await expect(page.getByRole('img', { name: '本月支出分类环形图' })).toHaveCSS('background-image', /conic-gradient\(/);
  const foodSlice = button(page, '查看餐饮支出构成流水');
  await expect(foodSlice).toContainText('1 笔');
  for (const [title, category, date] of [
    ['家庭收入明细', '工资收入', '2026-11-04'],
    ['支出明细', '餐饮', '2026-11-05'],
  ]) {
    const section = page.locator('section').filter({ has: page.getByRole('heading', { name: title, exact: true }) });
    await expect(button(section, `查看${category}流水`)).toContainText('1 笔');
    await field(section, '统计方式').selectOption('date');
    await expect(button(section, `查看${date}流水`)).toContainText('1 笔');
  }
  await foodSlice.click();
  await expect(rows).toHaveCount(1);
  await expect(flow(page)).toContainText('十一月餐饮');

  await report('按类型');
  const types = page.getByRole('region', { name: '收支类型', exact: true });
  await expect(types.locator('.wb-month-type-track')).toHaveCount(5);
  await expect(types.getByText(/满条代表 ¥100\.00/)).toBeVisible();
  for (const [label, width, count] of [['家庭收入', 100, 1], ['支出', 35, 2], ['退款', 5, 1], ['账户转账', 40, 1]]) {
    const row = button(types, `查看${label}流水`);
    await expect(row).toContainText(`${count} 笔`);
    const bar = row.locator('.wb-month-type-bar');
    assert.equal(await bar.evaluate(element => parseFloat(element.style.width)), width);
  }
  await expect(button(types, '查看余额调整流水')).toContainText('0 笔');
  await expect(button(types, '查看余额调整流水').locator('.wb-month-type-bar')).toHaveCount(0);
  await expect(button(page, '查看账户调拨流水')).toContainText('1 笔');
  await button(types, '查看账户转账流水').click();
  await expect(rows).toHaveCount(1);
  await expect(flow(page)).toContainText('十一月调拨');

  await report('走账与转账');
  await expect(page.getByText('这个月暂无走账、代付或其他排除收支的流水。')).toBeVisible();
  const neutralTransferBtn = button(page, '查看不计收支账户调拨转账流水');
  await expect(neutralTransferBtn).toContainText('1 笔');
  await expect(neutralTransferBtn).toContainText('¥40.00');
  await neutralTransferBtn.click();
  await expect(rows).toHaveCount(1);
  await expect(flow(page)).toContainText('十一月调拨');
  await expect(page.getByRole('region', { name: '流水筛选' })).toContainText('不计收支转账');

  await report();
  await button(neutralSummary, '查看本月不计收支全部流水').click();
  await expect(rows).toHaveCount(1);
  await expect(flow(page)).toContainText('十一月调拨');
  await expect(page.getByRole('region', { name: '流水筛选' })).toContainText('不计收支汇总');

  await report('按账户');
  const accounts = page.getByRole('region', { name: '账户收支', exact: true });
  const bank = accounts.locator('.wb-month-account-row').filter({ hasText: '测试储蓄卡' });
  const bankIncome = button(bank, '查看测试储蓄卡家庭收入流水');
  const bankNetExpense = button(bank, '查看测试储蓄卡净支出流水');
  await expect(bankIncome).toContainText('¥100.00');
  await expect(bankIncome).toContainText('1 笔');
  await expect(bankNetExpense).toContainText('¥17.45');
  await expect(bankNetExpense).toContainText('2 笔');
  await expect(bank).toContainText('含退款 ¥5.00');
  await expect(field(accounts, '账户统计指标')).toHaveCount(0);
  const accountScales = accounts.locator('.wb-month-account-scale');
  await expect(accountScales).toHaveCount(2);
  await expect(accountScales.first()).toContainText('¥0');
  assert.equal(await accountScales.first().innerText(), await accountScales.last().innerText());
  const incomeBar = await bankIncome.locator('.wb-month-account-bar').boundingBox();
  const expenseBar = await bankNetExpense.locator('.wb-month-account-bar').boundingBox();
  assert.ok(Math.abs(expenseBar.width - incomeBar.width * .1745) < 1);

  await bankIncome.click();
  await expect(rows).toHaveCount(1);
  await expect(flow(page)).toContainText('十一月收入');

  await report();
  await expect(dimension(page, '按账户')).toHaveAttribute('aria-selected', 'true');
  await bankNetExpense.click();
  await expect(rows).toHaveCount(2);
  await expect(flow(page)).toContainText('十一月交通');
  await expect(flow(page)).toContainText('十一月退款');
  await expect(flow(page)).not.toContainText('十一月餐饮');
  await expect(flow(page)).not.toContainText('十一月调拨');

  await report();
  await page.setViewportSize({ width: 390, height: 850 });
  await expect(bankIncome).toBeVisible();
  await expect(bankNetExpense).toBeVisible();
  for (const name of ['按账户', '按日期', '按类型', '按分类', '走账与转账']) {
    await dimension(page, name).click();
    const panel = page.getByRole('tabpanel', { name, exact: true });
    await expect(panel).toBeVisible();
    assert.equal(await panel.evaluate(element =>
      element.scrollWidth <= element.clientWidth && document.documentElement.scrollWidth <= innerWidth), true, name);
  }

  await dimension(page, '账单与对比').click();
  await expect(page.getByRole('heading', { name: '月度账单', exact: true })).toBeVisible();
  await expect(page.getByRole('heading', { name: '月度收支比较', exact: true })).toBeVisible();
  await expect(accounts).toBeHidden();

  await button(page, '总览').click();
  await field(page, '月份').selectOption('all');
  await report();
  await expect(field(page, '月份')).toHaveValue('2026-11');
  await expect(page.getByText('¥70.00', { exact: true }).first()).toBeVisible();
  await field(page, '月份').selectOption('2026-10');
  await expect(page.getByText('¥741.00', { exact: true }).first()).toBeVisible();
  await dimension(page, '按分类').click();
  await expect(page.getByRole('heading', { name: '支出占比', exact: true })).toBeVisible();
  assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true);
  await expect(foodSlice).toContainText('60 笔');
  await foodSlice.click();
  await expect(page.getByRole('region', { name: '流水筛选' })).toContainText('60 笔');
  await expect(rows).toHaveCount(25);
});

test('transaction nature and category have separate columns at desktop and narrow widths', async t => {
  const page = await browser.newPage({ viewport: { width: 964, height: 1098 } });
  t.after(() => page.close());
  await openMonth(page, '2026-10');
  await button(page, '流水').click();
  const table = flow(page);
  const row = table.locator('tbody tr').first();
  const amount = row.getByText('¥12.35', { exact: true });
  const nature = row.getByRole('cell', { name: '支出', exact: true });
  const category = row.getByRole('cell', { name: '餐饮', exact: true });
  const natureHeader = table.getByRole('columnheader', { name: '性质', exact: true });
  const categoryHeader = table.getByRole('columnheader', { name: '分类', exact: true });
  await expect(table.getByRole('columnheader', { name: '性质 / 分类' })).toHaveCount(0);
  assert.ok((await row.boundingBox()).height < 115);

  for (const viewport of [{ width: 964, height: 1098 }, { width: 390, height: 850 }]) {
    await page.setViewportSize(viewport);
    for (const cell of [natureHeader, categoryHeader, nature, category]) await expect(cell).toBeInViewport({ ratio: 1 });
    await expect(category.locator('.category-icon')).toHaveCSS('width', '16px');
    await expect(amount).toBeInViewport({ ratio: 1 });
    await expect(button(row, '编辑')).toBeInViewport({ ratio: 1 });
    assert.equal(await table.evaluate(element => {
      const wrapper = element.parentElement;
      return wrapper.scrollWidth <= wrapper.clientWidth && document.documentElement.scrollWidth <= innerWidth;
    }), true, `${viewport.width}px`);
  }
  await expect(row.getByText('测试储蓄卡', { exact: true }).filter({ visible: true })).toBeVisible();
});

test('checkup explains equal-amount account conflicts and incomplete statement coverage', async t => {
  const page = await browser.newPage({ viewport: { width: 390, height: 850 } });
  t.after(() => page.close());
  const before = await ledger();
  await openMonth(page, '2026-10');
  await button(page, '体检').click();
  await page.route('**/api/checkup?**', async route => {
    const response = await route.fetch();
    const report = await response.json();
    report.groups = [{ code: 'statement_mismatch', count: 1, items: [{
      detail: '账单第 1 行与流水资金账户不符', action: '请核对扣款账户', ids: ['tx_fixture_01'],
      facts: { reason: 'account', expected_amount: 12.35, actual_amount: 12.35,
        expected_flow: { type: 'expense', account_id: 'acc_fixture_credit' },
        actual_flow: { type: 'expense', account_id: 'acc_fixture_cash' } },
    }] }];
    await route.fulfill({ response, json: { ...report, group_count: 1, issue_count: 1 } });
  });
  await button(page, '检查账目').click();
  await expect(page.getByText(/导入时.*支出.*测试信用卡.*当前.*支出.*测试储蓄卡/)).toBeVisible();
  await expect(page.getByText(/部分账单缺少逐行核对依据/)).toBeVisible();
  assert.deepEqual(await ledger(), before);
});

test('temporary grouping distinguishes candidates from spending and reverses changes without saving', async t => {
  const page = await browser.newPage({ viewport: { width: 390, height: 850 } });
  t.after(() => page.close());
  const before = await ledger();
  await openMonth(page, '2026-11');
  await button(page, '体检').click();
  const group = page.getByRole('region', { name: '临时归集' });
  await button(group, '查看归集建议').click();
  await field(group, '归集内容').fill('十一月交通');
  await button(group, '归集').click();
  await expect(group.getByRole('status')).toContainText('已归入 0 笔');
  await expect(group).toContainText('个人消费 ¥0.00');
  const item = group.getByRole('listitem').filter({ hasText: '十一月交通' });
  await button(item, '排除').click();
  await button(item, '恢复').click();
  await expect(group.getByRole('status')).toContainText('待确认 1 笔');
  await expect(group).toContainText('个人消费 ¥0.00');
  await button(item, '加入').click();
  await expect(group).toContainText('个人消费 ¥22.45');
  await button(item, '排除').click();
  await expect(group).toContainText('个人消费 ¥0.00');
  await button(item, '恢复').click();
  await expect(group).toContainText('个人消费 ¥22.45');
  assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true);
  await button(item, '十一月交通 ↗').click();
  await expect(flow(page).locator('tbody tr')).toHaveCount(1);
  await expect(flow(page)).toContainText('十一月交通');
  assert.deepEqual(await ledger(), before);
});

test('monthly check explains the recorded change, recalculates exclusions, and respects the selected month', async t => {
  const page = await browser.newPage({ viewport: { width: 390, height: 850 } });
  t.after(() => page.close());
  const before = await ledger();
  await openMonth(page, '2026-11');
  await button(page, '统计').click();
  const report = page.getByRole('region', { name: '月度支出体检' });
  await button(report, '查看支出变化').click();
  const summary = report.getByRole('status');
  await expect(summary).toContainText('已记录支出');
  await expect(summary).toContainText('706.00');
  await expect(report).toContainText('均价');
  await expect(report).toContainText('覆盖');
  await report.locator('summary').filter({ hasText: '本期全部流水' }).click();
  const row = report.getByRole('listitem').filter({ hasText: '十一月交通' });
  await button(row, '排除').click();
  await expect(summary).toContainText('728.45');
  await expect(report).toContainText('已临时排除 1 笔');
  assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true);
  await button(row, '恢复').click();
  await expect(summary).toContainText('706.00');
  await field(page, '月份').selectOption('2026-10');
  await button(report, '查看支出变化').click();
  await expect(summary).toContainText('缺少可比流水');
  await expect(report).not.toContainText('706.00');
  assert.deepEqual(await ledger(), before);
});

test('live workbench records a row, preserves edit fields, rejects stale edits and updates a budget', async t => {
  const page = await browser.newPage();
  const stale = await browser.newPage();
  const frozen = await browser.newPage();
  t.after(() => Promise.all([page.close(), stale.close(), frozen.close()]));
  await openMonth(page, '2026-10');
  await page.getByRole('button', { name: /记一笔/ }).click();
  const add = page.getByRole('form', { name: '新增流水' });
  await field(add, '性质').selectOption('expense');
  await field(add, '金额').fill('19.50');
  await field(add, '账户').selectOption('acc_fixture_cash');
  await field(add, '分类').selectOption('餐饮');
  await field(add, '对方').fill('测试新流水');
  await field(add, '日期').fill('2026-10-25');
  const added = responseFor(page, 'POST', 'record');
  await button(add, '保存流水').click();
  assert.ok((await added).ok());
  assert.equal((await ledger()).transactions.find(row => row.merchant === '测试新流水')?.amount, 19.5);

  await openMonth(stale, '2026-10');
  async function editNote(tab, note) {
    await button(tab, '流水').click();
    await field(tab, '搜索').fill('午餐商户 01');
    await button(flow(tab).getByRole('row', { name: /午餐商户 01/ }), '编辑').click();
    const edit = tab.getByRole('form', { name: '编辑流水' });
    await expect(field(edit, '备注')).toHaveValue('<strong>合成备注</strong>');
    await field(edit, '备注').fill(note);
    return button(edit, '保存流水');
  }
  const saveStale = await editNote(stale, '过期修改');
  const save = await editNote(page, '<strong>已补备注</strong>');
  const edited = responseFor(page, 'PATCH', 'transactions/tx_fixture_01');
  await save.click();
  const reply = await edited;
  assert.ok(reply.ok());
  const editRequest = reply.request().postDataJSON();
  assert.deepEqual(Object.keys(editRequest).sort(), ['context_token', 'expected_revision', 'note', 'operation_id']);
  assert.equal((await reply.json()).operation_id, editRequest.operation_id);
  const retry = await page.request.patch(reply.url(), { data: editRequest });
  assert.equal((await retry.json()).replayed, true);
  const row = (await ledger()).transactions.find(item => item.id === 'tx_fixture_01');
  assert.equal(row.note, '<strong>已补备注</strong>');
  assert.equal(row.occurred_at, '2026-10-01T12:34:56+08:00');
  assert.equal(row.amount, 12.35);
  assert.equal(row.account_id, 'acc_fixture_cash');
  assert.equal(row.sources[0].transaction_id, 'wechat-fixture-01');
  const editedRow = flow(page).getByRole('row').filter({ hasText: '午餐商户 01' });
  await editedRow.getByText('查看来源', { exact: true }).click();
  await expect(editedRow.getByText('<strong>已补备注</strong>', { exact: true })).toBeVisible();
  await expect(editedRow.locator('strong', { hasText: '已补备注' })).toHaveCount(0);
  const conflict = responseFor(stale, 'PATCH', 'transactions/tx_fixture_01');
  await saveStale.click();
  assert.equal((await conflict).status(), 409);
  await expect(stale.getByRole('alert')).toContainText('账本已更新');
  assert.equal((await ledger()).transactions.find(item => item.id === row.id).note, row.note);

  await button(page, '账户').click();
  await button(page, '设置预算').click();
  const budget = page.getByRole('form', { name: '设置预算' });
  await field(budget, '预算月份').selectOption('2026-10');
  await field(budget, '预算分类').selectOption('餐饮');
  await field(budget, '预算金额').fill('1200');
  const saved = responseFor(page, 'POST', 'budgets');
  await button(budget, '保存预算').click();
  const budgetReply = await saved;
  assert.ok(budgetReply.ok());
  const data = budgetReply.request().postDataJSON();
  assert.ok(data.context_token && data.operation_id && Number.isInteger(data.expected_revision));
  assert.equal((await budgetReply.json()).operation_id, data.operation_id);
  assert.equal((await (await page.request.post(budgetReply.url(), { data })).json()).replayed, true);
  const updated = (await ledger()).budgets.filter(item => item.month === '2026-10' && item.category === '餐饮');
  assert.deepEqual(updated.map(item => item.amount), [1200]);

  await frozen.goto(pathToFileURL(path.join(folder, 'frozen.html')).href);
  await expect(frozen.locator('[data-metric="expense"] .amount')).toContainText('741.00');
  await expect(frozen.getByRole('button', { name: /记一笔/ })).toHaveCount(0);
});

test('quick entry previews on device, blocks missing details and saves both rows once', async t => {
  const page = await browser.newPage({ viewport: {width: 390, height: 850} });
  t.after(() => page.close());
  const before = await ledger();
  await openMonth(page, '2026-11');
  await button(page, '记一笔').click();
  const dialog = page.getByRole('dialog');
  const text = field(dialog, '一句话记账');
  await expect(text).toBeFocused();
  for (const [phrase, hint] of [['还信用卡 500', '转出和转入账户'], ['午饭忘了多少钱', '请补充金额']]) {
    await text.fill(phrase);
    await button(dialog, '预览流水').click();
    await expect(dialog.getByRole('alert')).toContainText(hint);
    await expect(button(dialog, '确认记入 1 笔')).toBeDisabled();
  }
  await text.fill('刷尾号5678的信用卡加油300');
  await button(dialog, '预览流水').click();
  await expect(dialog.getByRole('listitem')).toContainText('卡号尾数无法唯一确定付款账户');
  await text.fill('早餐 12，打车 36');
  await button(dialog, '预览流水').click();
  await expect(dialog.getByRole('listitem')).toHaveCount(2);
  await expect(dialog.getByRole('listitem').first()).toContainText('¥12.00');
  await expect(dialog.getByRole('listitem').last()).toContainText('¥36.00');
  assert.equal(await dialog.evaluate(node => node.scrollWidth <= node.clientWidth), true);
  assert.deepEqual(await ledger(), before);
  const posting = responseFor(page, 'POST', 'record');
  await button(dialog, '确认记入 2 笔').click();
  const response = await posting;
  assert.ok(response.ok());
  const receipt = await response.json();
  assert.deepEqual(receipt.added.map(x => x.amount), [12, 36]);
  const after = await ledger();
  assert.equal(after.revision, before.revision + 1);
  assert.equal(after.transactions.length, before.transactions.length + 2);
  await expect(page.getByText('已保存 2 笔流水。')).toBeVisible();
  await expect(field(page, '月份')).toHaveValue(receipt.added[0].occurred_at.slice(0, 7));
});

test('a possible duplicate keeps its draft and needs an explicit choice for one transaction', async t => {
  const page = await browser.newPage();
  t.after(() => page.close());
  const before = await ledger();
  await openMonth(page, '2026-11');
  for (const action of ['同一笔，不再记', '确实是另一笔']) {
    await button(page, '记一笔').click();
    const dialog = page.getByRole('dialog');
    await field(dialog, '日期').fill('2026-11-04');
    await field(dialog, '金额').fill('22.45');
    await field(dialog, '对方').fill('十一月交通');
    const conflict = responseFor(page, 'POST', 'record');
    await button(dialog, '保存流水').click();
    const payload = await (await conflict).json();
    assert.equal(payload.error, 'likely_duplicate');
    assert.equal(payload.candidates[0].id, 'tx_fixture_november');
    await expect(dialog.getByRole('alert')).toContainText('发现相似流水');
    await expect(field(dialog, '金额')).toHaveValue('22.45');
    await expect(dialog).toContainText('¥22.45');
    assert.deepEqual(await ledger(), before);
    await button(dialog, action).click();
    await expect(dialog).toBeHidden();
  }
  const after = await ledger();
  assert.equal(after.transactions.length, before.transactions.length + 1);
  assert.equal(after.transactions.filter(row => row.merchant === '十一月交通').length, 2);
});

test('checking the ledger is read only and filtering one page never blocks opening a draft', async t => {
  const page = await browser.newPage();
  t.after(() => page.close());
  const before = await ledger();
  await openMonth(page, '2026-11');
  await button(page, '体检').click();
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
  await button(page, '流水').click();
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

test('missing amounts require a separate choice, persist after reload and can be resumed or explicitly skipped', async t => {
  const page = await browser.newPage({ viewport: { width: 390, height: 850 } });
  t.after(() => page.close());
  const before = await ledger();
  await openMonth(page, '2026-11');
  await button(page, '记一笔').click();
  const dialog = page.getByRole('dialog');
  const input = field(dialog, '一句话记账');
  for (const phrase of ['分摊早餐12，咖啡忘了多少钱', '早餐12，信用卡还款忘了多少钱', '垫付12，咖啡忘了多少钱']) {
    await input.fill(phrase);
    await button(dialog, '预览流水').click();
    await expect(button(dialog, '确认记入 2 笔')).toBeDisabled();
    await expect(dialog.getByText(/先记明确/)).toHaveCount(0);
  }
  await input.fill('2026-09-08 早餐12，打车36，咖啡忘了多少钱，晚饭忘了多少钱');
  await button(dialog, '预览流水').click();
  const first = button(dialog, '先记明确的 2 笔');
  await expect(first).toBeEnabled();
  await input.press('Enter');
  await expect(first).toBeVisible();
  assert.deepEqual(await ledger(), before);
  const save = responseFor(page, 'POST', 'record');
  await first.click();
  const receipt = await (await save).json();
  assert.deepEqual(receipt.saved_lines, [1, 2]);
  assert.deepEqual(receipt.pending.map(item => item.line), [3, 4]);
  assert.equal(receipt.batch_totals.expense, 48);
  const banner = page.getByRole('region', { name: '待补金额' });
  await expect(banner).toContainText('2 笔待补金额');
  await expect(page.getByText(/本批累计支出 ¥48.00/)).toBeVisible();
  await page.reload();
  await button(banner, '补填金额').click();
  const skip = dialog.getByRole('checkbox', { name: '这笔不用记' });
  await expect(skip).toHaveCount(2);
  await expect(button(dialog, '确认补记')).toBeDisabled();
  await skip.last().check();
  await button(dialog, '返回').click();
  await expect(banner).toContainText('2 笔待补金额');
  await button(banner, '补填金额').click();
  await expect(skip.last()).not.toBeChecked();
  await field(dialog, '第 3 笔金额').fill('18');
  const resumed = responseFor(page, 'POST', 'record/resume');
  await button(dialog, '确认补记 1 笔').click();
  const second = await (await resumed).json();
  assert.equal(second.continued_from, receipt.operation_id);
  assert.equal(second.added[0].source, 'text');
  assert.equal(second.added[0].occurred_at, receipt.pending[0].occurred_at);
  assert.equal(second.batch_totals.expense, 66);
  await expect(banner).toContainText('1 笔待补金额');
  await expect(page.getByText(/本批累计支出 ¥66.00/)).toBeVisible();
  await expect(banner).toContainText('晚饭');
  await button(banner, '补填金额').click();
  await skip.check();
  await expect(field(dialog, '第 4 笔金额')).toBeDisabled();
  const skipped = responseFor(page, 'POST', 'record/resume');
  await button(dialog, '确认跳过 1 笔').click();
  const third = await (await skipped).json();
  assert.deepEqual(third.skipped_lines, [4]);
  assert.equal(third.count, 0);
  await expect(banner).toHaveCount(0);
  await expect(page.getByText('已跳过 1 笔待补项目。')).toBeVisible();
  const after = await ledger();
  assert.equal(after.transactions.length, before.transactions.length + 3);
  assert.equal(after.revision, before.revision + 3);
});

test('similar rows prevent saving any part of a batch that also has missing amounts', async t => {
  const page = await browser.newPage();
  t.after(() => page.close());
  const before = await ledger();
  await openMonth(page, '2026-10');
  await button(page, '记一笔').click();
  const dialog = page.getByRole('dialog');
  await field(dialog, '一句话记账').fill('2026-08-08 早餐12，早餐12，咖啡忘了多少钱');
  await button(dialog, '预览流水').click();
  await button(dialog, '先记明确的 2 笔').click();
  await expect(dialog.getByRole('alert')).toContainText('发现相似流水');
  await expect(dialog).toContainText('整批尚未保存');
  await expect(button(dialog, '确实是另一笔')).toHaveCount(0);
  await button(dialog, '取消').click();
  await expect(page.getByRole('region', { name: '待补金额' })).toHaveCount(0);
  assert.deepEqual(await ledger(), before);
});
