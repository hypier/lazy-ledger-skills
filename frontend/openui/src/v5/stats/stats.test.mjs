import { after, before, test } from 'node:test';
import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { build } from 'esbuild';
import { chromium, expect } from '@playwright/test';
import { startWorkbench } from '../../../test/workbench-fixture.mjs';

const dir = path.dirname(fileURLToPath(import.meta.url));
const region = (page, name) => page.getByRole('region', { name, exact: true });
const button = (page, name) => page.getByRole('button', { name, exact: true });
const tab = (page, name) => page.getByRole('tab', { name, exact: true });
const view = async params => (await fetch(fixture.origin + '/api/view?' + new URLSearchParams(params))).json();
let fixture, browser, bundle, original;

before(async () => {
  // The existing fixture checks the temporary book, temporary profile, Git off and loopback origin.
  fixture = await startWorkbench({ empty: true });
  async function post(route, id, data) {
    const { revision, write_token } = await view({ month: '2024-03' });
    const response = await fetch(fixture.origin + '/api/' + route, { method: 'POST', redirect: 'error',
      headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({
        expected_revision: revision, context_token: write_token, operation_id: id, ...data,
      }) });
    assert.equal(response.status, 200, await response.text());
  }
  await post('categories', 'held', { name: '代管' });
  await post('categories', 'adjustment', { name: '余额调整' });
  await post('categories', 'repay', { name: '信用卡还款' });
  await post('categories', 'work', { name: '工作收入' });
  await post('budgets', 'budget', { month: '2024-03', amount: 1500 });
  await post('bills', 'bill', { month: '2024-03', title: '合成月报', body: '<b>文字月报 4321.23</b>' });
  const row = (date, amount, type = 'expense', extra = {}) => ({ date, amount, type, account: 'acc_bank',
    ...(type === 'expense' && { category: '餐饮' }), ...extra });
  const excluded = { excluded_from_totals: true, category: '代管' };
  await post('record', 'stats', { items: [
    ...[987654.32, 1234567.89, 12345678.98].flatMap((expense, i) => {
      const month = '2021-' + String(9 + i).padStart(2, '0');
      return [
        row(month + '-11', 142560.92, 'income'), row(month + '-12', expense, 'expense', { merchant: '长商户名称购物中心' }),
        row(month + '-13', 1234.56, 'refund'), row(month + '-14', 35000.12, 'transfer', { to_account: 'acc_cash' }),
      ];
    }),
    row('2023-02-28', 50), row('2023-03-29', 65), row('2024-01-31', 15), row('2024-02-29', 100),
    row('2024-03-01', 1988.65, 'income', { category: '工作收入' }), row('2024-03-29', 130, 'expense', { merchant: '三月午餐' }),
    row('2024-03-30', 600, 'expense', { category: '交通', merchant: '三月出行' }),
    row('2024-03-31', 30, 'refund', { category: '交通', account: 'acc_cash' }),
    row('2024-03-01', 42, 'transfer', { ...excluded, to_account: 'acc_cash' }),
    row('2024-03-01', 29, 'income', excluded), row('2024-03-01', 18, 'expense', excluded),
    row('2024-03-01', 2, 'refund', excluded), row('2024-03-01', 5, 'expense', { ...excluded, category: '余额调整' }),
    row('2024-03-12', 20, 'transfer', { category: '信用卡还款', note: '信用卡还款', to_account: 'acc_credit' }),
    row('2024-04-15', 25, 'income'), row('2024-05-02', 45),
    ...Array.from({ length: 20 }, (_, i) => row('2024-06-' + String(i + 1).padStart(2, '0'),
      [52, 3, 143, 22, 82, 49, 160, 299, 92, 37, 63, 140, 75, 95, 21, 203, 64, 85, 24, 70][i],
      'expense', { category: ['餐饮', '交通', '购物', '娱乐', '医疗'][i % 5] })),
    row('2024-06-08', 8900, 'income'), row('2024-06-12', 119, 'refund'),
    row('2023-10-02', 300),
    row('2024-09-02', 12600, 'income'), row('2024-10-02', 12500, 'income'),
    ...[['09-19', 266.25], ['09-03', 72.25], ['09-11', 64.25], ['10-11', 549.25], ['10-03', 392.25], ['10-19', 305.25]]
      .map(([day, value]) => row('2024-' + day, value, 'expense', { category: '购物', merchant: '换季衣物' })),
    row('2024-09-05', 3337), row('2024-10-05', 3542.4),
    row('2024-10-13', 12500, 'expense', { ...excluded, category: '余额调整' }),
  ] });
  original = await readFile(fixture.file, 'utf8');
  bundle = await build({
    stdin: { loader: 'jsx', resolveDir: dir, contents: `
      import React from 'react';
      import {createRoot} from 'react-dom/client';
      import {Stats, Monthly} from './index.jsx';
      const root = createRoot(document.getElementById('ledger-workbench'));
      const navigate = (page, options) => window.destination = {page, ...options};
      let props = {month: '2024-03', page: 'stats', navigate, refreshKey: 0};
      window.render = updates => {
        props = {...props, ...updates};
        const Page = props.page === 'stats' ? Stats : Monthly;
        root.render(<React.StrictMode><div className="ll-v5"><Page {...props}/></div></React.StrictMode>);
      };
      window.render({});
    ` },
    nodePaths: [path.resolve(path.dirname(fileURLToPath(import.meta.resolve('react'))), '..')],
    bundle: true, write: false, target: 'es2020', outfile: 'workbench.js',
  });
  browser = await chromium.launch({ channel: process.env.OPENUI_TEST_BROWSER || 'chrome',
    args: ['--disable-background-networking', '--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1'] });
});

after(async () => {
  try {
    await browser?.close();
    if (original) assert.equal(await readFile(fixture.file, 'utf8'), original);
  } finally {
    await fixture?.close();
  }
});

async function makePage(t, width = 1280) {
  const page = await browser.newPage({ viewport: { width, height: 900 } });
  const errors = [];
  page.setDefaultTimeout(4000);
  page.on('pageerror', error => errors.push(error.message));
  await page.addInitScript(() => Object.defineProperty(window, 'LanguageModel', { value: undefined, configurable: true }));
  await page.route('**/*', route => {
    const url = new URL(route.request().url());
    if (url.origin !== fixture.origin || route.request().method() !== 'GET') {
      errors.push('Unexpected outbound request or mutation');
      return route.abort();
    }
    const file = bundle.outputFiles.find(f => '/app/' + path.basename(f.path) === url.pathname);
    if (!file) return route.continue();
    if (file.path.endsWith('.js')) return route.fulfill({ contentType: 'text/javascript', body: file.text });
    return route.fulfill({ contentType: 'text/css', body:
      'body{font:16px -apple-system,sans-serif;margin:0;padding:16px max(16px,3.6vw)}' + file.text });
  });
  t.after(async () => {
    await page.close();
    assert.deepEqual(errors, []);
  });
  return page;
}

async function visit(page) {
  await page.goto(fixture.origin + '/app');
  await expect(region(page, '本月收支摘要')).toContainText('1,988.65');
  await expect(region(page, '收支同环比')).toContainText('同比');
}
async function fits(page) {
  assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
}
async function capture(page, name) {
  if (!process.env.OPENUI_TEST_SCREENSHOTS) return;
  await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(() => resolve()))));
  await page.screenshot({ path: path.join(process.env.OPENUI_TEST_SCREENSHOTS, name + '.png'),
    fullPage: !await page.getByRole('dialog').count(), animations: 'disabled' });
}
async function drill(page, target, filters, total, month = '2024-03') {
  await target.click();
  const actual = await page.evaluate(() => window.destination);
  assert.deepEqual(actual, { page: 'entries', month, filters });
  assert.equal((await view({ month, ...filters })).transactions.total, total);
}

test('daily, type, transfer account, category, account and member filters reconcile against the local book', async t => {
  const page = await makePage(t);
  await visit(page);
  await expect(button(page, '查看本月退款流水')).toContainText('¥30.00');
  await drill(page, button(page, '查看本月退款流水'), { basis: 'refund' }, 1);
  await page.getByLabel('查看日期').selectOption('2024-03-29');
  await drill(page, button(page, '查看2024-03-29支出流水'), { basis: 'expense', day: '2024-03-29' }, 1);
  await drill(page, button(page, '查看2024-03-01流水'), { day: '2024-03-01' }, 6);
  await page.getByLabel('趋势指标').selectOption('refund');
  await tab(page, '按日期').press('ArrowRight');
  await expect(tab(page, '按类型')).toBeFocused();
  await drill(page, button(page, '查看账户转账流水'), { basis: 'transfer' }, 1);
  await page.getByLabel('方向参考账户').selectOption('acc_credit');
  await expect(region(page, '转账分类')).toContainText('流入 ¥20.00');
  await drill(page, button(page, '查看信用卡还款流水'), { basis: 'transfer', category: '信用卡还款' }, 1);
  await tab(page, '按分类').click();
  await expect(page.getByRole('img', { name: '本月支出分类环形图' })).toBeVisible();
  await drill(page, button(page, '查看餐饮支出构成流水'), { basis: 'expense', category: '餐饮' }, 1);
  const income = region(page, '家庭收入明细');
  const group = Object.keys((await view({ month: '2024-03' })).monthly_report.by_income_category)[0];
  await drill(page, button(income, '查看' + group + '流水'), { basis: 'income', income_group: group }, 1);
  await income.getByLabel('统计方式').selectOption('date');
  await drill(page, button(income, '查看2024-03-01流水'), { basis: 'income', day: '2024-03-01' }, 1);
  await tab(page, '按账户').click();
  await expect(button(page, '查看现金净支出流水')).toContainText('-¥30.00');
  await drill(page, button(page, '查看现金净支出流水'), { basis: 'net_expense', account_scope: 'acc_cash' }, 1);
  await drill(page, button(page, '查看银行卡家庭收入流水'), { basis: 'income', account_scope: 'acc_bank' }, 1);
  await tab(page, '按成员').click();
  await drill(page, button(page, '查看工作结算依据 · 1 笔'), { basis: 'work' }, 1);
  await drill(page, button(page, '查看未标注的收入流水'), { basis: 'income', member: '未标注' }, 1);
  await button(page, '查看未标注的支出流水').click();
  const dialog = page.getByRole('dialog');
  await expect(dialog).toContainText('共 2 笔');
  await dialog.getByText('三月午餐').click();
  const link = await page.evaluate(() => window.destination);
  assert.equal((await view({ month: link.month, ...link.filters })).transactions.rows[0].merchant, '三月午餐');
  await page.keyboard.press('Escape');
  await expect(button(page, '查看未标注的支出流水')).toBeFocused();
});

test('excluded refunds, payments, transfers and signed balance corrections stay separate', async t => {
  const page = await makePage(t, 390);
  await visit(page);
  const neutral = region(page, '不计收支汇总');
  for (const amount of ['¥62.00', '¥13.00', '-¥5.00']) await expect(neutral).toContainText(amount);
  await drill(page, button(neutral, '查看本月不计收支全部流水'), { basis: 'non_budget' }, 6);
  await button(neutral, '查看明细').click();
  await expect(tab(page, '走账与转账')).toBeFocused();
  const pass = region(page, '走账与代付');
  await expect(pass).toContainText('流入 ¥31.00（2 笔）');
  await expect(pass).toContainText('流出 ¥18.00（1 笔）');
  for (const [title, type] of [['流入', 'income'], ['流出', 'expense'], ['退回', 'refund']]) {
    await drill(page, button(pass, '查看走账' + title + '代管流水'), { basis: 'passthrough', type, category: '代管' }, 1);
  }
  await drill(page, button(page, '查看不计收支代管转账流水'), { basis: 'non_budget_transfer', category: '代管' }, 1);
  await drill(page, button(page, '查看余额调整明细流水'), { basis: 'non_budget', type: 'balance_adjustment' }, 1);
  await fits(page);
  await capture(page, 'neutral-mobile');
});

test('full months include the last day, leap year, zero bases, empty months and detail pagination', async t => {
  const page = await makePage(t, 390);
  await visit(page);
  const compare = region(page, '收支同环比');
  await expect(compare).toContainText('2024-03-01 至 2024-03-31 对比 2024-02-01 至 2024-02-29');
  await expect(compare).toContainText('+630%');
  await button(compare, '查看同比对比期支出明细').click();
  const dialog = page.getByRole('dialog');
  await expect(dialog).toContainText('¥65.00');
  await button(dialog, '关闭明细').click();
  await page.evaluate(() => window.render({ month: '2024-02' }));
  await expect(compare).toContainText('2024-02-01 至 2024-02-29 对比 2024-01-01 至 2024-01-31');
  await expect(page.locator('.ls-legend')).toContainText('上月同期');
  await expect(page.locator('.ls-day').last()).toHaveText('29日');
  await expect(compare).toContainText('2023-02-01 至 2023-02-28');
  await expect(compare).toContainText('+100%');
  await button(compare, '查看环比对比期支出明细').click();
  await expect(dialog).toContainText('2024-01-31');
  await expect(dialog).toContainText('¥15.00');
  await page.keyboard.press('Escape');
  await page.evaluate(() => window.render({ month: '2024-05' }));
  await expect(compare.getByRole('table', { name: '环比收支' }).getByRole('row').last()).toContainText('不可比');
  await expect(compare.getByRole('table', { name: '同比收支' })).toContainText('无记录');
  await page.evaluate(() => window.render({ month: '2024-07' }));
  await expect(region(page, '本月收支摘要')).toContainText('空白月份不能视为零消费');
  await expect(button(page, '在本机解读')).toBeDisabled();
  await expect(compare).toContainText('不可比');
  await expect(page.locator('.ls-plot')).toHaveCount(0);
  await expect(page.locator('body')).not.toContainText(/NaN|Infinity/);
  await button(compare, '查看环比对比期支出明细').click();
  await expect(dialog).toContainText('共 20 笔');
  await button(dialog, '下一页').click();
  await expect(dialog.getByRole('listitem')).toHaveCount(8);
  await fits(page);
});

test('a clipped comparison keeps the monthly total intact and opens the exact service interval', async t => {
  const page = await makePage(t, 390);
  // Contract for a 30 March read. The backend tests freeze the service clock for this case.
  await page.route('**/api/summary?**', async route => {
    const response = await route.fetch();
    const data = await response.json();
    data.period.end = data.yoy.current_period.end = '2024-03-30';
    data.comparison.period.end = '2024-03-29';
    data.comparison.totals.expense = 130;
    data.comparison.expense_change_pct = 30;
    await route.fulfill({ json: data });
  });
  await visit(page);
  await expect(button(page, '查看本月支出流水')).toContainText('¥730.00');
  await expect(button(page, '查看环比本期支出明细')).toHaveText('¥130.00');
  await expect(button(page, '查看同比本期支出明细')).toHaveText('¥730.00');
  await button(page, '查看环比本期支出明细').click();
  const dialog = page.getByRole('dialog');
  await expect(dialog).toContainText('2024-03-01 至 2024-03-29');
  await expect(dialog).toContainText('三月午餐');
  await expect(dialog).not.toContainText('三月出行');
  await capture(page, 'comparison-mobile');
});

test('monthly bill is on demand, month check can temporarily exclude and restore, history keeps its own months', async t => {
  const page = await makePage(t, 390);
  const requests = [];
  page.on('request', request => requests.push(new URL(request.url()).pathname));
  await visit(page);
  await button(page, '查看月报').click();
  assert.deepEqual(await page.evaluate(() => window.destination), { page: 'monthly', month: '2024-03' });
  await page.evaluate(() => window.render({ page: 'monthly' }));
  await expect(region(page, '月度账单')).toBeVisible();
  assert.ok(!requests.includes('/api/bill') && !requests.includes('/api/month-check'));
  await page.getByText('展开月度账单').click();
  await expect(region(page, '月度账单')).toContainText('<b>文字月报 4321.23</b>');
  await expect(region(page, '月度账单').locator('b')).toHaveCount(0);
  await drill(page, button(page, '查看2024-02支出流水'), { basis: 'expense' }, 1, '2024-02');
  await button(page, '查看支出变化').click();
  const check = region(page, '月度支出体检');
  await expect(check).toContainText('630.00');
  await check.locator('summary').filter({ hasText: '本期全部流水' }).click();
  const row = check.getByRole('listitem').filter({ hasText: '三月出行' }).filter({ visible: true });
  await button(row, '排除').click();
  await expect(check).toContainText('已临时排除 1 笔');
  await expect(check.getByRole('status')).toContainText('30.00');
  await button(row, '恢复').click();
  await expect(check.getByRole('status')).toContainText('630.00');
  await expect(check).not.toContainText('已临时排除');
  await button(page, '设置预算').click();
  assert.deepEqual(await page.evaluate(() => window.destination), { page: 'budget', month: '2024-03' });
  await fits(page);
  await button(page, '收起').click();
  await page.setViewportSize({ width: 1280, height: 960 });
  await capture(page, 'monthly-desktop');
  await button(page, '查看统计').click();
  assert.deepEqual(await page.evaluate(() => window.destination), { page: 'stats', month: '2024-03' });
});

test('all dimensions fit a narrow viewport and redact amounts, visual encodings, captions and open details', async t => {
  const page = await makePage(t);
  await visit(page);
  await page.evaluate(() => window.render({ month: '2024-06' }));
  await expect(page.locator('.ls-legend')).toContainText('上月同期');
  await capture(page, 'daily-desktop');
  await page.setViewportSize({ width: 390, height: 844 });
  await capture(page, 'daily-mobile');
  await tab(page, '按分类').click();
  await capture(page, 'category-mobile');
  await page.setViewportSize({ width: 320, height: 750 });
  for (const name of ['按日期', '按类型', '按分类', '按账户', '按成员', '走账与转账', '账单与对比']) {
    await tab(page, name).click();
    await fits(page);
  }
  await page.evaluate(() => window.render({ month: '2024-03' }));
  await tab(page, '账单与对比').click();
  await page.getByText('展开月度账单').click();
  await expect(region(page, '月度账单')).toContainText('文字月报 4321.23');
  await button(page, '查看支出变化').click();
  await expect(region(page, '月度支出体检')).toContainText('630.00');
  await button(page, '查看环比本期支出明细').click();
  await expect(page.getByRole('dialog')).toContainText('¥600.00');
  await page.evaluate(() => window.render({ privateMode: true }));
  async function redacted() {
    const html = await page.locator('.ls-stats').innerHTML();
    assert.doesNotMatch(html, /¥|\d\.\d\d%|1,988\.65|630\.00|600\.00|4321\.23|730\.00|三月出行|<progress|conic-gradient|<title>/);
    await expect(page.locator('.ls-plot,.ls-track > span,.ls-donut')).toHaveCount(0);
    await expect(button(page, '在本机解读')).toHaveCount(0);
  }
  await expect(page.getByRole('dialog')).toContainText('••••');
  await redacted();
  await page.keyboard.press('Escape');
  for (const name of ['按日期', '按类型', '按分类', '按账户', '按成员', '走账与转账']) {
    await tab(page, name).click();
    await redacted();
  }
  await capture(page, 'private-mobile');
});

// Check the rendered currency token itself, even when the surrounding text wraps.
async function measureAmounts(scope) {
  return scope.evaluate(root => {
    const results = [];
    const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
    for (let node = walker.nextNode(); node; node = walker.nextNode()) {
      for (const match of node.data.matchAll(/[+−-]?¥[\d,]+\.\d{2}/g)) {
        const range = document.createRange();
        range.setStart(node, match.index);
        const end = match.index + match[0].length;
        range.setEnd(node, end);
        const rects = [...range.getClientRects()].filter(r => r.width);
        if (!rects.length) continue;
        range.setEnd(node, match.index + 1);
        const first = range.getBoundingClientRect();
        range.setEnd(node, end);
        range.setStart(node, end - 1);
        const last = range.getBoundingClientRect();
        const parent = node.parentElement;
        const boxes = [parent, parent.closest('button, td, summary'), root].filter(Boolean).map(e => e.getBoundingClientRect());
        const fits = Math.abs(last.top - first.top) < 1 && boxes.every(box =>
          rects.every(r => r.left >= box.left - 1 && r.right <= box.right + 1));
        results.push({ text: match[0], lines: new Set(rects.map(r => r.top)).size, fits });
      }
    }
    return results;
  });
}

test('large signed balances and drillable amounts fit their columns across layout changes', async t => {
  const page = await makePage(t, 320);
  await visit(page);
  const bad = [];
  async function inspect(name, widths, expected) {
    const scope = region(page, name);
    await expect(scope).toContainText(expected);
    for (const width of widths) {
      await page.setViewportSize({ width, height: 900 });
      const amounts = await measureAmounts(scope);
      assert.ok(amounts.some(item => item.text === expected), name);
      bad.push(...amounts.filter(item => item.lines !== 1 || !item.fits).map(item => ({ name, width, ...item })));
      await fits(page);
    }
  }
  // Account for the test shell's gutters on both sides of the 540px and 850px container queries.
  const widths = [320, 360, 390, 412, 581, 582, 583, 768, 912, 915, 916, 917, 960, 961, 980, 981, 1024, 1040, 1041, 1536];
  for (const [month, amount] of [['2021-09', '¥987,654.32'], ['2021-10', '¥1,234,567.89'], ['2021-11', '¥12,345,678.98']]) {
    await page.evaluate(month => window.render({ month }), month);
    await inspect('本月收支摘要', [320, 390], amount);
    await inspect('支出分类', widths, amount);
    await page.getByLabel('查看日期').selectOption(month + '-12');
    await inspect('每日收支', [320], amount);
  }
  await tab(page, '按分类').click();
  await inspect('支出占比', [320, 583], '¥12,345,678.98');
  await tab(page, '按账户').click();
  await inspect('账户收支', [320, 390], '¥12,344,444.42');
  await tab(page, '按类型').click();
  await page.getByLabel('方向参考账户').selectOption('acc_bank');
  await inspect('转账分类', [320, 412, 980], '-¥35,000.12');
  await page.evaluate(() => window.render({ page: 'monthly' }));
  await inspect('成员支出', widths, '¥12,345,678.98');
  await inspect('收支同环比', [320, 390], '¥1,234,567.89');
  await inspect('月度收支比较', [320, 390, 743, 744, 768], '-¥12,201,883.50');
  await button(page, '查看支出变化').click();
  await region(page, '月度支出体检').locator('summary').filter({ hasText: '本期全部流水' }).click();
  await inspect('月度支出体检', [320, 390], '¥12,345,678.98');
  assert.deepEqual(bad, []);
});

for (const width of [320, 390, 1280]) test('intact amounts in stats and monthly at ' + width, async t => {
  const page = await makePage(t, width);
  await visit(page);
  const bad = [];
  for (const screen of ['stats', 'monthly']) {
    await page.evaluate(page => window.render({ page, month: '2024-10' }), screen);
    await expect(button(page, screen === 'stats' ? '查看月报' : '查看统计')).toBeVisible();
    const compare = region(page, '收支同环比');
    const check = region(page, '月度支出体检');
    async function inspect(scope, name, expected) {
      await expect(scope).toContainText(expected);
      const amounts = await measureAmounts(scope);
      assert.ok(amounts.some(item => item.text === expected), name);
      bad.push(...amounts.filter(item => item.lines !== 1 || !item.fits).map(item => ({ screen, name, ...item })));
      assert.ok(await scope.evaluate(el => el.scrollWidth <= el.clientWidth));
      await fits(page);
      if (process.env.OPENUI_TEST_SCREENSHOTS && screen === 'monthly') {
        await scope.screenshot({ path: path.join(process.env.OPENUI_TEST_SCREENSHOTS, name + '-' + width + '.png') });
      }
    }
    await expect(button(compare, '查看环比对比期家庭收入明细')).toHaveText('¥12,600.00');
    await inspect(compare, 'comparison', '¥12,500.00');
    await inspect(region(page, '本月收支摘要'), 'summary', '¥12,500.00');
    await button(compare, '查看环比本期家庭收入明细').click();
    const dialog = page.getByRole('dialog');
    await inspect(dialog, 'dialog-income', '¥12,500.00');
    await button(dialog, '关闭明细').click();
    await button(compare, '查看环比对比期支出明细').click();
    await expect(dialog).toContainText('2024-09-01 至 2024-09-30');
    await inspect(dialog, 'dialog-interval', '¥266.25');
    await button(dialog, '关闭明细').click();
    await button(check, '查看支出变化').click();
    await check.locator('summary').filter({ hasText: '购物' }).click();
    await inspect(check, 'comparison-rows', '¥549.25');
    await button(check, '排除').first().click();
    await expect(check).toContainText('已临时排除 1 笔');
    await button(check, '恢复').click();
    await expect(check).not.toContainText('已临时排除');
    await inspect(region(page, '不计收支汇总'), 'neutral', '-¥12,500.00');
    if (screen === 'stats') {
      await page.getByLabel('查看日期').selectOption('2024-10-02');
      await inspect(region(page, '每日收支'), 'daily', '¥12,500.00');
      await tab(page, '按账户').click();
      await inspect(region(page, '账户收支'), 'accounts', '¥12,500.00');
      await tab(page, '按类型').click();
      await inspect(region(page, '收支类型'), 'types', '-¥12,500.00');
    }
  }
  assert.deepEqual(bad, []);
});

test('unavailable, failing and timed-out local AI never block the report', async t => {
  const page = await makePage(t, 390);
  await visit(page);
  const run = button(page, '在本机解读');
  const analysis = region(page, 'AI 分析');
  await run.click();
  await expect(analysis).toContainText('没有可用的本机 AI');
  await page.evaluate(() => {
    window.created = 0;
    Object.defineProperty(window, 'LanguageModel', { value: {
      availability: () => 'downloadable', create() { window.created++; },
    }, configurable: true });
  });
  await run.click();
  await expect(analysis).toContainText('没有可用的本机 AI');
  await page.evaluate(() => { window.LanguageModel.availability = () => { throw Error('本机失败'); }; });
  await run.click();
  await expect(analysis).toContainText('本机 AI 暂时不可用');
  await page.evaluate(() => {
    window.LanguageModel.availability = () => new Promise(resolve => { window.finish = resolve; });
  });
  await run.click();
  await expect(analysis).toContainText('解读中');
  await expect(analysis).toContainText('本机 AI 暂时不可用');
  await page.evaluate(() => window.finish('available'));
  assert.equal(await page.evaluate(() => window.created), 0);
  await drill(page, button(page, '查看本月支出流水'), { basis: 'expense' }, 2);
});

test('on-demand local model sees only six fields, outputs plain text and is destroyed on privacy changes', async t => {
  const page = await makePage(t);
  await visit(page);
  await page.evaluate(() => {
    window.calls = [];
    Object.defineProperty(window, 'LanguageModel', { value: {
      availability() { window.calls.push('check'); return 'available'; },
      create() {
        return {
          prompt(input) {
            window.calls.push(input);
            if (window.block) return new Promise(resolve => { window.finish = resolve; });
            return '<b>测试解读 4321.23</b>';
          },
          destroy() { window.calls.push('destroy'); },
        };
      },
    } });
    window.render({ refreshKey: 1 });
  });
  const run = button(page, '在本机解读');
  const analysis = region(page, 'AI 分析');
  await expect(run).toBeEnabled();
  assert.deepEqual(await page.evaluate(() => window.calls), []);
  await run.click();
  await expect(analysis).toContainText('<b>测试解读 4321.23</b>');
  await expect(analysis.locator('b')).toHaveCount(0);
  const [check, prompt, destroyed] = await page.evaluate(() => window.calls);
  assert.equal(check, 'check');
  assert.equal(destroyed, 'destroy');
  assert.deepEqual(JSON.parse(prompt.slice(prompt.indexOf('{'))), {
    month: '2024-03', currency: 'CNY', income: 1988.65, expense: 730, refund: 30, net: 1288.65,
  });
  await page.evaluate(() => { window.block = true; });
  await run.click();
  await page.waitForFunction(() => !!window.finish);
  await page.evaluate(() => window.render({ privateMode: true }));
  await expect(analysis).toContainText('暂停解读');
  await page.evaluate(() => window.finish('旧解读 4321.23'));
  assert.equal(await page.evaluate(() => window.calls.at(-1)), 'destroy');
  await page.evaluate(() => window.render({ privateMode: false }));
  await expect(run).toBeEnabled();
  await expect(analysis).not.toContainText('4321.23');
});

test('loading, retry and revision changes cannot mix book snapshots', async t => {
  const page = await makePage(t);
  let offline = true, stale = false;
  await page.route('**/api/view?**', route => offline ? route.abort() : route.continue());
  await page.route('**/api/summary?**', async route => {
    if (!stale) return route.continue();
    const json = await (await route.fetch()).json();
    await route.fulfill({ json: { ...json, write_token: 'other' } });
  });
  await page.goto(fixture.origin + '/app');
  await expect(page.getByRole('alert')).toContainText('读取失败');
  offline = false;
  stale = true;
  await button(page, '重试').click();
  const comparison = region(page, '收支同环比');
  await expect(comparison).toContainText('账本已更新');
  await expect(comparison.getByRole('table')).toHaveCount(0);
  stale = false;
  await button(page, '刷新报表').click();
  await expect(comparison).toContainText('+630%');
  await page.evaluate(() => window.render({ month: '2024-01' }));
  await expect(region(page, '本月收支摘要')).toContainText('¥15.00');
  await expect(comparison).not.toContainText('630%');
});
