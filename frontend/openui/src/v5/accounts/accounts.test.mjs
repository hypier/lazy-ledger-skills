import { after, before, test } from 'node:test';
import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import { fileURLToPath } from 'node:url';
import path from 'node:path';
import { build } from 'esbuild';
import { chromium, expect } from '@playwright/test';
import { startWorkbench } from '../../../test/workbench-fixture.mjs';

// Replace only the two browser resources in memory. Use the original /app CSP,
// isolated fixture server, guard validation, persistence and projections.
let browser, js, css;
before(async () => {
  const result = await build({
    stdin: {
      loader: 'jsx', resolveDir: fileURLToPath(new URL('.', import.meta.url)),
      contents: `
        import React, {useState} from 'react';
        import {createRoot} from 'react-dom/client';
        import {Accounts, Budget} from './index.jsx';
        function App() {
          const [month, setMonth] = useState(window.initialMonth || '2026-11');
          const [hidden, hide] = useState(false);
          const [version, refresh] = useState(0);
          const [filters, setFilters] = useState(window.initialFilters);
          window.changeMonth = setMonth;
          window.changeFilters = setFilters;
          window.refreshPage = () => refresh(v => v + 1);
          const Page = location.hash === '#accounts' ? Accounts : Budget;
          return <main className="ll-v5">
            {window.shellPrivacy && <button onClick={() => hide(!hidden)}>{hidden ? '显示金额' : '隐藏金额'}</button>}
            <Page month={month} privateMode={hidden} refreshKey={version} onMonthChange={setMonth}
              filters={filters} hidePrivacyToggle={window.shellPrivacy}
              onPrivacyChange={hide} navigate={(page, options) => window.destination = {page, ...options}}
              onChanged={receipt => { window.receipts.push(receipt); refresh(v => v + 1); }} />
          </main>;
        }
        window.receipts = [];
        createRoot(document.getElementById('ledger-workbench')).render(<App />);
      `,
    },
    bundle: true, write: false, outfile: 'app.js', target: 'es2020', preserveSymlinks: true,
    define: { 'process.env.NODE_ENV': '"production"' },
  });
  js = result.outputFiles.find(file => file.path.endsWith('.js')).text;
  css = 'body{margin:24px max(16px,3.8%);font-family:system-ui,sans-serif}' +
    result.outputFiles.find(file => file.path.endsWith('.css')).text;
  browser = await chromium.launch({ channel: process.env.OPENUI_TEST_BROWSER || 'chrome', headless: true,
    args: ['--disable-background-networking', '--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1'] });
});
after(() => browser?.close());

const button = (page, name) => page.getByRole('button', { name, exact: true });
const dialog = page => page.getByRole('dialog');
const changeMonth = (page, month) => page.evaluate(value => window.changeMonth(value), month);
const budgets = async book => JSON.parse(await readFile(book.file, 'utf8')).budgets;
const capture = async (page, name, viewportOnly = false) => {
  if (!process.env.V5_ACCOUNTS_SHOTS) return;
  const size = page.viewportSize();
  if (!viewportOnly && !await dialog(page).isVisible()) {
    const height = await page.evaluate(() => document.documentElement.scrollHeight);
    await page.setViewportSize({ ...size, height });
  }
  await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
  await page.screenshot({ path: path.join(process.env.V5_ACCOUNTS_SHOTS, name + '.png') });
  await page.setViewportSize(size);
};
async function narrow(page, width = 390) {
  await page.setViewportSize({ width, height: 844 });
  assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true);
}

async function setup(t, options) {
  const book = await startWorkbench(options);
  const page = await browser.newPage({ viewport: { width: 1280, height: 900 }, timezoneId: 'Asia/Shanghai' });
  const errors = [];
  t.after(async () => {
    await page.close();
    await book.close();
    assert.deepEqual(errors, []);
  });
  page.on('pageerror', e => errors.push(e.message));
  page.setDefaultTimeout(5000);
  await page.clock.setFixedTime(new Date('2026-11-18T01:00:00Z'));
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
  return { page, book, open: name => page.goto(book.origin + '/app#' + name) };
}

test('accounts preserve book totals, all-period rows and same-day reconciliation on demand', async t => {
  const { page, book, open } = await setup(t);
  await open('accounts');
  const assets = await (await page.request.get(book.origin + '/api/accounts')).json();
  const format = value => '¥' + value.toLocaleString('zh-CN', { minimumFractionDigits: 2 });
  await expect(page.locator('dd')).toHaveText(['assets', 'liabilities', 'net_assets'].map(k => format(assets.totals[k])));
  const main = page.getByRole('rowgroup', { name: '主账户' });
  const bank = main.getByRole('row').filter({ hasText: '测试储蓄卡' });
  const credit = main.getByRole('row').filter({ hasText: '测试信用卡' });
  await expect(main).toContainText('¥1,308.99');
  await expect(page.getByRole('rowgroup', { name: '单列账户' })).toContainText('测试工作账户');
  await expect(bank.getByRole('cell')).toHaveText(['¥1,301.55', '¥87.65']);
  await expect(credit.getByRole('cell')).toHaveText(['-¥20.01', '']);
  await page.locator('.fa-credit summary').click();
  await expect(page.locator('details.fa-credit')).toContainText('-¥20.01');
  await page.locator('.fa-credit summary').click();
  await capture(page, 'accounts');
  await button(page, '查看测试储蓄卡流水').click();
  assert.deepEqual(await page.evaluate(() => window.destination),
    { page: 'entries', month: 'all', filters: { account: 'acc_fixture_cash' } });
  await narrow(page);
  await capture(page, 'accounts-mobile');
  await button(page, '核对详情').press('Enter');
  await expect(bank).toContainText('2026-11-04 · 测试银行确认余额');
  await expect(bank).toContainText('¥1,248.90');
  await expect(credit.getByRole('cell').nth(1)).toContainText('-¥20.01');
  await expect(credit.getByRole('cell').last()).toHaveText('¥2.00');
  await narrow(page, 320);
  await capture(page, 'accounts-detail');
  await button(page, '核对详情').click();
  await expect(credit.getByRole('cell').nth(1)).toBeEmpty();
  await button(page, '查看预算').click();
  assert.deepEqual(await page.evaluate(() => window.destination), { page: 'budget', month: '2026-11' });
  await button(page, '设置预算').click();
  await expect(dialog(page)).toBeVisible();
  await page.keyboard.press('Escape');
  await expect(button(page, '设置预算')).toBeFocused();
});

test('cash-only confirmation uses display total and estimate, privacy removes evidence and money', async t => {
  const { page, open } = await setup(t);
  await page.route('**/api/view?*', async route => {
    const data = await (await route.fetch()).json();
    const wallet = data.accounts.find(a => a.type === 'alipay');
    Object.assign(wallet, { balance: 170, cash_balance: 50, observed: {
      amount: 50, date: '2026-11-15', scope: '现金与理财', scope_confirmed: true,
      book_difference: 120, estimated_cash: 48, reported_minus_estimated: 2,
      evidence: { bank_coverage_start: '2026-11-01', bank_coverage_end: '2026-11-13',
        matched_statement_rows: 7, bank_closing_balance: 321.61, prior_book_minus_cash: 165,
        yuebao_cash_repayment: 17.12, statement_rows: 45, statement_combined_cash_net_movement: 123.27 },
    } });
    Object.assign(data.account_balance_groups[0], { display_total: 1358.99, book_total: 1478.99 });
    return route.fulfill({ json: data });
  });
  await open('accounts');
  const row = page.getByRole('row').filter({ hasText: '支付宝' });
  await expect(page.getByRole('table')).toContainText('¥1,358.99');
  await expect(row.getByRole('cell').nth(1)).toBeEmpty();
  await button(page, '核对详情').click();
  await expect(row).toContainText('合并账面 ¥170.00');
  await expect(row.getByRole('cell').last()).toHaveText('-¥2.00');
  await row.locator('summary').click();
  await expect(row).toContainText('银行期末 ¥321.61');
  await expect(row).toContainText('余额宝还款 ¥17.12');
  await capture(page, 'cash-evidence');
  await button(page, '隐藏金额').click();
  await expect(page.locator('main')).not.toContainText(/¥|321\.61|17\.12|现金与理财/);
  assert.doesNotMatch(await page.locator('main').ariaSnapshot(), /¥|321\.61|17\.12/);
  await button(page, '显示金额').click();
  await expect(row).toContainText('¥50.00');
});

test('monthly total is editable without creating a category and supports overspend, months and privacy', async t => {
  const { page, book, open } = await setup(t);
  await open('budget');
  await expect(page.getByText('该月尚未设置预算。')).toBeVisible();
  await expect(page.locator('.fa-meters')).toContainText('本月还剩 12 天');
  await expect(page.locator('.fa-meter strong')).toHaveText('60%');
  await button(page, '设置预算').click();
  const input = dialog(page).getByLabel('预算金额');
  await expect(input).toBeFocused();
  await input.fill('0');
  await expect(button(page, '保存预算')).toBeDisabled();
  await input.fill('30.055');
  await expect(button(page, '保存预算')).toBeDisabled();
  await input.fill('20');
  await button(page, '保存预算').click();
  await expect(page.locator('.fa-budget')).toContainText('本月超支');
  await expect(page.locator('.fa-available')).toHaveText('¥15.00');
  await expect(page.locator('.fa-meter strong')).toHaveText(['175%', '0%', '60%']);
  const progress = page.getByRole('progressbar', { name: '总支出预算使用率' });
  await expect(progress).toHaveAttribute('aria-valuetext', '175%');
  await expect(progress).toHaveAttribute('aria-valuenow', '100');
  await capture(page, 'budget-over');
  await button(page, '查看预算支出流水').click();
  assert.deepEqual(await page.evaluate(() => window.destination),
    { page: 'entries', month: '2026-11', filters: { basis: 'expense' } });
  await button(page, '编辑总支出预算').click();
  await expect(dialog(page).getByLabel('预算分类')).toHaveValue('');
  await input.fill('100.00');
  await button(page, '保存预算').click();
  await expect(page.locator('.fa-available')).toHaveText('¥65.00');
  await expect(page.locator('.fa-meter strong')).toHaveText(['35%', '65%', '60%']);
  const saved = (await budgets(book)).filter(b => b.month === '2026-11');
  assert.deepEqual(saved.map(b => [b.category, b.amount]), [[null, 100]]);
  assert.equal(await page.evaluate(() => window.receipts.length), 2);
  await button(page, '设置预算').click();
  await dialog(page).getByLabel('预算月份').selectOption('2026-10');
  await dialog(page).getByLabel('预算分类').selectOption('餐饮');
  await input.fill('500');
  await capture(page, 'budget-dialog');
  await button(page, '保存预算').click();
  await expect(page.locator('.fa-meters')).toContainText('2026-10 · 该月已结束');
  await expect(page.locator('.fa-available')).toHaveText('未设置总预算');
  await expect(page.locator('.fa-list')).toContainText('超支 ¥241.00');
  await button(page, '隐藏金额').click();
  await expect(page.locator('.fa-meter, .fa-track, input')).toHaveCount(0);
  assert.doesNotMatch(await page.locator('main').ariaSnapshot(), /¥|741|500|241|%|超支/);
  assert.doesNotMatch(await page.locator('main').innerHTML(), /¥|741|500|241|%|超支/);
  await capture(page, 'budget-private');
  await button(page, '显示金额').click();
  await changeMonth(page, '2026-12');
  await expect(page.locator('.fa-meters')).toContainText('尚未开始');
  await expect(page.locator('.fa-meter strong')).toHaveText('0%');
  await changeMonth(page, '2026-11');
  await expect(page.locator('.fa-available')).toHaveText('¥65.00');
});

async function seed(page, book, resource, body) {
  const view = await (await page.request.get(book.origin + '/api/view?month=2026-11')).json();
  const reply = await page.request.post(book.origin + '/api/' + resource, { data: {
    ...body, operation_id: crypto.randomUUID(), expected_revision: view.revision, context_token: view.write_token,
  } });
  assert.equal(reply.status(), 200);
}

// A currency string can span three lines even when the page has no overflow.
function measureMoney() {
  const root = document.querySelector('.v5-finance');
  const nodes = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
  const errors = [];
  const range = document.createRange();
  let count = 0;
  for (let node = nodes.nextNode(); node; node = nodes.nextNode()) {
    for (const match of node.data.matchAll(/[-−+]?¥[\d,]+\.\d{2}/g)) {
      const element = node.parentElement;
      if (element.closest('details:not([open])')) continue;
      const cell = element.closest('td, dd, strong.fa-available, button, .fa-inline, .fa-spent, li, .fa-line, .fa-hero');
      const bounds = cell.getBoundingClientRect();
      const start = match.index, end = start + match[0].length;
      range.setStart(node, start);
      range.setEnd(node, end);
      const box = range.getBoundingClientRect();
      range.setEnd(node, start + 1);
      const first = range.getBoundingClientRect();
      range.setEnd(node, end);
      range.setStart(node, end - 1);
      const dy = Math.abs(range.getBoundingClientRect().top - first.top);
      const style = getComputedStyle(cell);
      const spill = Math.max(0, bounds.left + parseFloat(style.paddingLeft) - box.left,
        box.right + parseFloat(style.paddingRight) - bounds.right, -box.left, box.right - innerWidth);
      const size = parseFloat(getComputedStyle(element).fontSize);
      if (dy > 0.5 || spill > 1 || !box.width || size < 14) errors.push({ value: match[0], dy, spill, size });
      count++;
    }
  }
  if (document.documentElement.scrollWidth > innerWidth) errors.push('page overflow');
  return { count, errors };
}

for (const [sample, expense, total, bank, over] of [
  ['six', 987654.32, '-¥843,858.84', '-¥878,858.96', '¥965,153.40'],
  ['million', 1234567.89, '-¥1,090,772.41', '-¥1,125,772.53', '¥1,212,066.97'],
  ['extended', 12345678.98, '-¥12,201,883.50', '-¥12,236,883.62', '¥12,323,178.06'],
]) {
  test(`money stays intact across account and budget breakpoints (${sample})`, async t => {
    const { page, book, open } = await setup(t, { empty: true });
    await page.clock.setFixedTime(new Date('2026-12-19T01:00:00Z'));
    await page.addInitScript(() => { window.initialMonth = '2026-12'; });
    const account = 'acc_bank';
    await seed(page, book, 'record', { items: [
      { account, date: '2026-12-11', type: 'income', category: '收入', amount: 142560.92 },
      { account, date: '2026-12-12', type: 'expense', merchant: '很长的合成商户名称'.repeat(8), category: '外食', amount: expense },
      { account, date: '2026-12-13', type: 'refund', category: '外食', amount: 1234.56 },
      { account, date: '2026-12-14', type: 'transfer', to_account: 'acc_cash', amount: 35000.12 },
    ] });
    await seed(page, book, 'budgets', { month: '2026-12', amount: 22500.92 });
    const failures = [];
    async function check(state, expectedCount) {
      if (!expectedCount) assert.doesNotMatch(await page.locator('main').ariaSnapshot(), /¥|%/);
      const widths = [320, 360, 375, 390, 414, 599, 600, 601, 602, 684, 768, 819, 820, 821, 840, 867, 868, 931, 932, 1024, 1536];
      for (const width of widths) {
        await page.setViewportSize({ width, height: 900 });
        const { count, errors } = await page.evaluate(measureMoney);
        if (errors.length || count !== expectedCount) failures.push({ state, width, count, errors });
        if ([320, 360, 375, 600, 601, 820, 821, 840, 867, 868].includes(width)) {
          await capture(page, `${sample}-${state}-${width}`);
        }
      }
    }
    await open('accounts');
    await expect(page.locator('.fa-net dd')).toHaveText(total);
    await expect(page.locator('.fa-group strong')).toHaveText(total);
    await expect(page.locator('.fa-account').filter({ hasText: '银行卡' })).toContainText(bank);
    await check('accounts', 9);
    await button(page, '核对详情').click();
    await expect(page.locator('table')).toHaveClass('fa-open');
    await expect(page.locator('.fa-group strong')).toHaveText(total);
    await check('detail', 9);
    await button(page, '隐藏金额').click();
    await expect(page.locator('.fa-net dd')).toHaveText('••••••');
    await check('detail-private', 0);
    await page.goto(book.origin + '/app?test=budget#budget');
    await expect(page.locator('.fa-available')).toHaveText(over);
    await check('budget', 3);
    await button(page, '隐藏金额').click();
    await expect(page.locator('.fa-available')).toHaveText('••••••');
    await check('budget-private', 0);
    assert.deepEqual(failures, []);
  });
}

test('a long confirmation and its evidence fit beside a usable account link on phones', async t => {
  const { page, open } = await setup(t);
  await page.route('**/api/view?*', async route => {
    const data = await (await route.fetch()).json();
    const bank = data.accounts.find(a => a.id === 'acc_fixture_cash');
    bank.balance = -12236883.62;
    Object.assign(bank.observed, {
      amount: -24567891.22, book_balance_at_observation: bank.balance, book_difference: 12331007.60,
      evidence: { previous_observed_on: '2026-10-18', previous_observed_balance: -11888777.22 },
    });
    return route.fulfill({ json: data });
  });
  await open('accounts');
  const row = page.getByRole('row').filter({ hasText: '测试储蓄卡' });
  await expect(row.getByRole('cell')).toHaveText(['-¥12,236,883.62', '-¥24,567,891.22']);
  for (const width of [401, 400, 399, 375, 320]) {
    await narrow(page, width);
    assert.deepEqual((await page.evaluate(measureMoney)).errors, [], String(width));
  }
  await button(page, '查看测试储蓄卡流水').press('Enter');
  assert.equal(await page.evaluate(() => window.destination.filters.account), 'acc_fixture_cash');
  await button(page, '核对详情').press('Enter');
  await row.locator('summary').press('Enter');
  await expect(row).toContainText('确认余额 -¥11,888,777.22');
  assert.deepEqual((await page.evaluate(measureMoney)).errors, []);
});

test('parent and leaf budget entries match counted expenses, explicit template edits respect monthly overrides', async t => {
  const { page, book, open } = await setup(t);
  const base = { account: 'acc_bank', category: '外食', date: '2026-11-15' };
  await seed(page, book, 'record', { items: [
    { ...base, amount: 23.25 }, { ...base, amount: 10, type: 'refund' },
    { ...base, amount: 80, excluded_from_totals: true },
  ] });
  for (const [category, amount] of [[null, 90], ['餐饮', 38], ['外食', 10], ['交通', 60], ['购物', 50]]) {
    await seed(page, book, 'budgets', { month: '2026-11', amount, ...(category && { category }) });
  }
  await open('budget');
  await expect(page.locator('.fa-available')).toHaveText('¥31.75');
  await expect(page.locator('.fa-list')).toContainText('超支 ¥13.25');
  await capture(page, 'budget');
  await narrow(page);
  await capture(page, 'budget-mobile');
  await narrow(page, 320);
  for (const [name, count] of [['餐饮', 2], ['外食', 1]]) {
    await button(page, '查看' + name + '预算流水').click();
    const { month, filters } = await page.evaluate(() => window.destination);
    const query = new URLSearchParams({ month, ...filters });
    const rows = await (await page.request.get(book.origin + '/api/view?' + query)).json();
    assert.equal(rows.transactions.total, count);
    assert.equal(filters.category, name);
    assert.equal(month, '2026-11');
  }
  await button(page, '编辑餐饮预算').click();
  await expect(dialog(page).getByLabel('预算金额')).toHaveValue('38');
  await dialog(page).getByLabel('预算月份').selectOption('');
  await dialog(page).getByLabel('预算金额').fill('99');
  await capture(page, 'budget-dialog-mobile');
  await button(page, '保存预算').click();
  await expect(page.locator('.fa-list')).toContainText('¥38.00');
  await changeMonth(page, '2026-12');
  await expect(page.locator('.fa-list')).toContainText('¥99.00');
  await button(page, '编辑餐饮预算').click();
  await expect(dialog(page).getByLabel('预算月份')).toHaveValue('2026-12');
  await dialog(page).getByLabel('预算金额').fill('105');
  await button(page, '保存预算').click();
  await expect(page.locator('.fa-list')).toContainText('¥105.00');
  const food = (await budgets(book)).filter(b => b.category === '餐饮');
  assert.deepEqual(Object.fromEntries(food.map(b => [b.month, b.amount])),
    { '2026-10': 1000, '2026-11': 38, '2026-12': 105, null: 99 });
});

test('a lost receipt reuses the same guarded operation and a concurrent change blocks stale edits', async t => {
  const { page, book, open } = await setup(t);
  await open('budget');
  const requests = [];
  await page.route('**/api/budgets', async route => {
    requests.push(route.request().postDataJSON());
    if (requests.length !== 1) return route.continue();
    const receipt = await (await route.fetch()).json();
    return route.fulfill({ json: { ...receipt, operation_id: 'wrong' } });
  });
  await button(page, '设置预算').click();
  await dialog(page).getByLabel('预算金额').fill('110');
  await dialog(page).locator('form').evaluate(form => {
    form.requestSubmit();
    form.requestSubmit();
  });
  await expect(dialog(page).getByRole('alert')).toContainText('未能核实操作回执');
  assert.equal(requests.length, 1);
  assert.equal(await page.evaluate(() => window.receipts.length), 0);
  await button(page, '保存预算').click();
  await expect(page.getByRole('status')).toContainText('没有重复保存');
  await expect(page.locator('.fa-available')).toHaveText('¥75.00');
  assert.equal(requests.length, 2);
  assert.ok(requests[0].context_token && requests[0].operation_id && Number.isInteger(requests[0].expected_revision));
  assert.deepEqual(requests[0], requests[1]);
  assert.equal(await page.evaluate(() => window.receipts[0].replayed), true);

  await button(page, '编辑总支出预算').click();
  await expect(page.getByRole('status')).toHaveCount(0);
  await seed(page, book, 'budgets', { month: '2026-11', amount: 65 });
  await dialog(page).getByLabel('预算金额').fill('999');
  await button(page, '保存预算').click();
  await expect(dialog(page).getByRole('alert')).toContainText('账本已更新');
  await expect(button(page, '保存预算')).toHaveCount(0);
  await capture(page, 'budget-stale');
  await button(page, '重新载入').click();
  await expect(page.locator('.fa-available')).toHaveText('¥30.00');
  assert.deepEqual((await budgets(book)).filter(b => b.month === '2026-11').map(b => b.amount), [65]);
  assert.equal(await page.evaluate(() => window.receipts.length), 1);
});

test('failed views and mismatched projections can be retried without mixing balances', async t => {
  const { page, open } = await setup(t);
  await page.route('**/api/view?*', route => route.abort(), { times: 1 });
  await page.route('**/api/accounts', route => route.fulfill({ json: {
    revision: -1, totals: { assets: 999, liabilities: 0, net_assets: 999 },
  } }), { times: 1 });
  await open('accounts');
  await expect(page.getByRole('alert')).toContainText('无法读取本地账本');
  await button(page, '重新载入').click();
  await expect(page.getByRole('alert')).toContainText('账本已更新');
  await expect(page.locator('dd')).toHaveText(['—', '—', '—']);
  await expect(page.getByRole('table')).toContainText('测试储蓄卡');
  await button(page, '重试').click();
  await expect(page.locator('.fa-net dd')).toHaveText('¥2,708.99');
});

test('an empty account list has no inactive details control', async t => {
  const { page, open } = await setup(t);
  await page.route('**/api/view?*', async route => route.fulfill({ json: {
    ...await (await route.fetch()).json(), accounts: [], account_balance_groups: [],
  } }));
  await page.route('**/api/accounts', route => route.fulfill({ json: {
    totals: { assets: 0, liabilities: 0, net_assets: 0 }, unknown_openings: [],
  } }));
  await open('accounts');
  await expect(page.locator('.fa-net dd')).toHaveText('¥0.00');
  await expect(page.locator('.fa-empty')).toContainText('账本没有账户记录。');
  await expect(button(page, '核对详情')).toHaveCount(0);
});

test('loading an older period cannot replace a new one, and all-month entry never submits all as a budget month', async t => {
  const { page, open } = await setup(t);
  let release;
  const held = new Promise(resolve => { release = resolve; });
  await page.route('**/api/view?month=2026-11', async route => {
    await held;
    await route.abort();
  });
  await open('budget');
  await expect(page.getByRole('status')).toContainText('正在读取预算');
  await changeMonth(page, '2026-10');
  await expect(page.locator('.fa-list')).toContainText('¥741.00');
  release();
  await changeMonth(page, 'all');
  await expect(page.locator('.fa-empty')).toContainText('请选择月份');
  await button(page, '设置预算').click();
  await expect(dialog(page).getByLabel('预算月份')).toHaveValue('2026-11');
  await button(page, '取消').click();
  await expect(dialog(page)).toHaveCount(0);
});

test('account target opens reconciliation after loading, switches by exact ID and survives refresh', async t => {
  const { page, open } = await setup(t);
  await page.addInitScript(() => { window.initialFilters = { account: 'acc_fixture_cash' }; });
  await narrow(page, 320);
  let release;
  const held = new Promise(resolve => { release = resolve; });
  await page.route('**/api/view?*', async route => {
    await held;
    await route.continue();
  }, { times: 1 });
  await open('accounts');
  await expect(page.getByRole('status')).toContainText('正在读取账户');
  release();
  const toggle = button(page, '核对详情');
  const table = page.getByRole('table', { name: '账户余额' });
  const selected = table.locator('tr[aria-current="true"]');
  const bank = button(table, '查看测试储蓄卡流水');
  await expect(table).toBeVisible();
  assert.equal(await toggle.getAttribute('aria-expanded'), 'true');
  await expect(selected).toContainText('测试银行确认余额');
  await expect(bank).toBeFocused();
  await expect(bank).toBeInViewport({ ratio: 1 });
  await expect(table).toContainText('测试工作账户');
  await expect(page.locator('.fa-credit summary')).toBeVisible();
  await toggle.press('Enter');
  await expect(toggle).toHaveAttribute('aria-expanded', 'false');

  await page.evaluate(() => window.changeFilters({ account: 'acc_fixture_credit' }));
  const credit = button(table, '查看测试信用卡流水');
  await expect(selected).toHaveCount(1);
  await expect(selected).toContainText('测试信用卡确认余额');
  await expect(page.locator('details.fa-credit')).toHaveJSProperty('open', true);
  await expect(credit).toBeFocused();
  await expect(credit).toHaveAccessibleDescription('当前核对账户');
  await expect(credit).toBeInViewport({ ratio: 1 });
  assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true);
  await capture(page, 'credit-focus-320', true);
  await page.keyboard.press('Enter');
  assert.deepEqual(await page.evaluate(() => window.destination),
    { page: 'entries', month: 'all', filters: { account: 'acc_fixture_credit' } });
  await page.keyboard.press('Tab');
  await expect(button(table, '查看测试工作账户流水')).toBeFocused();

  await page.evaluate(() => window.changeFilters({ account: 'acc_icbc_work' }));
  await expect(selected).toContainText('测试工作账户');
  await expect(selected).toContainText('历史期初已确认');
  await toggle.press('Enter');
  await page.evaluate(() => window.refreshPage());
  await expect(toggle).toHaveAttribute('aria-expanded', 'true');
  await expect(button(table, '查看测试工作账户流水')).toBeFocused();
  await expect(selected).toBeInViewport();
  await page.route('**/api/view?*', async route => {
    const data = await (await route.fetch()).json();
    data.accounts = data.accounts.filter(a => a.id !== 'acc_icbc_work');
    for (const group of data.account_balance_groups) {
      group.account_ids = group.account_ids.filter(id => id !== 'acc_icbc_work');
    }
    await route.fulfill({ json: data });
  }, { times: 1 });
  await page.evaluate(() => window.refreshPage());
  await expect(page.getByText('未找到对应账户，已显示全部账户。')).toBeVisible();
  await expect(toggle).toHaveAttribute('aria-expanded', 'false');
  await expect(selected).toHaveCount(0);
  await expect(credit).toBeVisible();
  await expect(credit).not.toBeFocused();
  await capture(page, 'missing-target');
});

test('the latest target wins during loading and late totals leave manual focus and folds alone', async t => {
  const { page, open } = await setup(t);
  let releaseRows, releaseTotals;
  const rows = new Promise(resolve => { releaseRows = resolve; });
  const totals = new Promise(resolve => { releaseTotals = resolve; });
  const requests = [];
  await page.route('**/api/view?*', async route => {
    requests.push(new URL(route.request().url()).search);
    await rows;
    const data = await (await route.fetch()).json();
    data.accounts.find(a => a.id === 'acc_fixture_cash').observed.evidence = { matched_statement_rows: 7 };
    await route.fulfill({ json: data });
  });
  await page.route('**/api/accounts', async route => {
    await totals;
    await route.continue();
  });
  await open('accounts');
  await expect(page.getByRole('status')).toContainText('正在读取账户');
  await page.evaluate(() => window.changeFilters({ account: 'acc_fixture_credit' }));
  await page.evaluate(() => window.changeFilters({ account: 'acc_fixture_cash' }));
  releaseRows();
  const selected = page.locator('tr[aria-current="true"]');
  await expect(button(selected, '查看测试储蓄卡流水')).toBeFocused();
  await expect(page.locator('details.fa-credit')).toHaveJSProperty('open', false);
  await expect(selected.getByText('已匹配 7 笔银行流水')).toBeVisible();
  await capture(page, 'bank-focus', true);
  await page.keyboard.press('Tab');
  const summary = selected.locator('summary');
  await expect(summary).toBeFocused();
  await page.keyboard.press('Enter');
  await expect(selected.locator('details')).toHaveJSProperty('open', false);
  releaseTotals();
  await expect(page.locator('.fa-net dd')).toHaveText('¥2,708.99');
  await page.evaluate(() => window.changeFilters({ account: 'acc_fixture_cash', q: 'ignored' }));
  await expect(summary).toBeFocused();
  await expect(selected.locator('details')).toHaveJSProperty('open', false);
  assert.deepEqual(requests, ['?month=2026-11']);
});

test('missing or unknown account target never chooses an account by name or position', async t => {
  const { page, open } = await setup(t);
  await open('accounts');
  const table = page.getByRole('table');
  const toggle = button(page, '核对详情');
  await expect(toggle).toHaveAttribute('aria-expanded', 'false');
  await page.evaluate(() => window.changeFilters({ account: 'acc_fixture_cash' }));
  await expect(table).toContainText('测试银行确认余额');
  for (const filters of [{ account: '测试储蓄卡' }, { account: 'acc_fixture' }, { account: ['acc_fixture_cash'] }, { account: '' }, {}, null]) {
    await page.evaluate(value => window.changeFilters(value), filters);
    await expect(toggle).toHaveAttribute('aria-expanded', 'false');
    await expect(table.locator('[aria-current="true"], :focus')).toHaveCount(0);
    await expect(table).not.toContainText('测试银行确认余额');
    await expect(table).toContainText('测试储蓄卡');
    await expect(table).toContainText('测试工作账户');
  }
  await toggle.press('Space');
  await expect(table).toContainText('测试信用卡确认余额');
});

for (const name of ['accounts', 'budget']) test(name + ' page delegates privacy to the shell without duplicate controls', async t => {
  const { page, open } = await setup(t);
  await page.addInitScript(() => {
    window.shellPrivacy = true;
    window.initialFilters = { account: 'acc_fixture_cash' };
  });
  await open(name);
  const panel = page.locator('.v5-finance');
  await expect(panel).toContainText('¥');
  assert.equal(await button(page, '隐藏金额').count(), 1);
  await button(page, '隐藏金额').click();
  await expect(panel.locator('button.fa-eye, [role="progressbar"]')).toHaveCount(0);
  await expect(panel).not.toContainText('¥');
  assert.doesNotMatch(await panel.ariaSnapshot(), /¥|1,301\.55|87\.65|35\.00|%/);
  await expect(button(page, '显示金额')).toBeFocused();
  await capture(page, name + '-shell-private');
  await button(page, '显示金额').click();
  await expect(panel).toContainText('¥');
  await expect(button(page, '隐藏金额')).toBeFocused();
});
