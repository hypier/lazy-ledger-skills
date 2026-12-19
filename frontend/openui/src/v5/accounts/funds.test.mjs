import { after, before, test } from 'node:test';
import assert from 'node:assert/strict';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { build } from 'esbuild';
import { chromium, expect } from '@playwright/test';
import { startWorkbench } from '../../../test/workbench-fixture.mjs';

// Exercise the actual components under /app's CSP. Only the contract fixtures
// below supply the new reads and write callbacks; no other branch is required.
let book, browser, js, css;
before(async () => {
  const result = await build({
    stdin: {
      loader: 'jsx', resolveDir: fileURLToPath(new URL('.', import.meta.url)),
      contents: `
        import React, { useState } from 'react';
        import { createRoot } from 'react-dom/client';
        import '../shell/shell.css';
        import { Accounts, WorkFunds, FundsOverview } from './index.jsx';
        function Demo() {
          const [month, change] = useState('2026-10');
          const [hidden, hide] = useState(false);
          const [version, refresh] = useState(0);
          window.changeMonth = change;
          window.hide = hide;
          const Page = location.hash === '#accounts' ? Accounts : WorkFunds;
          const navigate = (page, options) => window.destination = { page, ...options };
          return <div className="ll-v5"><main className="v5-wrap">
            <div className="v5-line v5-title">
              <h1>{location.hash === '#accounts' ? '资金账户' : location.hash === '#overview' ? '家庭财务总览' : '工作资金'}</h1>
              <button onClick={() => hide(!hidden)}>{hidden ? '显示金额' : '隐藏金额'}</button>
            </div>
            {location.hash === '#overview' ? <div className="v5-overview">
              <FundsOverview view={window.snapshot} privateMode={hidden} open={page => navigate(page, { month })} />
            </div> : <Page month={month} refreshKey={version} privateMode={hidden} hidePrivacyToggle
              onChanged={result => { window.receipt = result; refresh(v => v + 1); }}
              onFundsPreview={window.preview} onFundsCommit={window.commit} navigate={navigate} />}
          </main></div>;
        }
        createRoot(document.getElementById('ledger-workbench')).render(<Demo />);
      `,
    },
    bundle: true, write: false, outfile: 'app.js', target: 'es2020', preserveSymlinks: true,
    define: { 'process.env.NODE_ENV': '"production"' },
  });
  js = result.outputFiles.find(file => file.path.endsWith('.js')).text;
  css = result.outputFiles.find(file => file.path.endsWith('.css')).text;
  book = await startWorkbench({ empty: true });
  browser = await chromium.launch({ channel: process.env.OPENUI_TEST_BROWSER || 'chrome', headless: true,
    args: ['--disable-background-networking', '--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1'] });
});
after(async () => { await browser?.close(); await book?.close(); });

const revision = 7;
const token = 'synthetic-version';
const incoming = { id: 'in-oct', type: 'transfer', account_id: 'work', to_account_id: 'family', to_account: '家庭卡',
  occurred_at: '2026-10-15T15:30:00+08:00', amount: 50000,
  splits: [{ id: 'mine', kind: 'income', amount: 20000, member_id: '本人' },
    { id: 'baby', kind: 'income', amount: 10000, member_id: '宝宝' },
    { id: 'custody-a', kind: 'custody', amount: 20000 }] };
const previousLink = { incoming_id: 'other-in', split_id: 'other-custody', amount: 100 };
const outgoing = { id: 'out-nov', type: 'expense', amount: 8100, account_id: 'family', account: '家庭卡',
  custody_settlements: [previousLink], custody_settled: 100, custody_remaining: 8000,
  occurred_at: '2026-11-02T12:18:00', note: '十一月代付 8100' };
function view(month) {
  const october = month === '2026-10';
  const settled = month === '2026-12';
  const work = { id: 'work', name: '工行工作卡', type: 'bank', role: 'work', balance: 100000, opening_confirmed: true };
  const accounts = [
    { id: 'family', name: '家庭卡', type: 'bank', opening_confirmed: true, balance: 30000,
      observed: { amount: 30000, date: '2026-12-05', scope: '银行实账', scope_confirmed: true } },
    work,
  ];
  return {
    month, revision, write_token: token, currency: 'CNY', months: ['2026-12', '2026-11', '2026-10'],
    options: { accounts }, accounts, account_balance_groups: [
      { id: 'other', label: '主账户', account_ids: ['family'], book_total: 30000 },
      { id: 'work', label: '工作账户', account_ids: ['work'] },
    ],
    totals: { assets: 30000, liabilities: 0, net_assets: 30000 },
    work_funds: {
      as_of: october ? '2026-10-31' : settled ? '2026-12-19' : '2026-11-30',
      household_balance: october ? 50000 : settled ? 30000 : 42000, available: 30000,
      work_accounts: [work], income: october ? 30000 : 0,
      by_income_member: october ? [{ member_id: '本人', amount: 20000 }, { member_id: '宝宝', amount: 10000 }] : [],
      pending: october ? 20000 : settled ? 0 : 12000,
      custody: [{ incoming_id: 'in-oct', split_id: 'custody-a', amount: 20000,
        pending: october ? 20000 : settled ? 0 : 12000, settled: october ? 0 : settled ? 20000 : 8000,
        settlements: october ? [] : [
          { outgoing_id: 'out-nov', occurred_at: outgoing.occurred_at, amount: 8000 },
          ...(settled ? [{ outgoing_id: 'out-dec', occurred_at: '2026-12-05', amount: 12000 }] : []),
        ],
      }],
    },
  };
}

const button = (page, name) => page.getByRole('button', { name, exact: true });
const changeMonth = (page, month) => page.evaluate(value => window.changeMonth(value), month);
const target = page => page.evaluate(() => window.destination);
const capture = async (page, name) => {
  if (process.env.V5_FUNDS_SHOTS) await page.screenshot({
    path: path.join(process.env.V5_FUNDS_SHOTS, name + '.png'), fullPage: !await page.getByRole('dialog').isVisible(),
  });
};

async function setup(t, { screen = 'funds', phone = false, project = view, retry = false, stale = false,
  candidates = [outgoing], badReceipt = false, commitReply } = {}) {
  const page = await browser.newPage({ viewport: phone ? { width: 390, height: 844 } : { width: 1280, height: 900 },
    isMobile: phone, hasTouch: phone, timezoneId: 'Asia/Shanghai', serviceWorkers: 'block' });
  const errors = [], previews = [], commits = [], queries = [];
  t.after(async () => { await page.close(); assert.deepEqual(errors, []); });
  page.on('pageerror', e => errors.push(e.message));
  page.setDefaultTimeout(4000);
  await page.addInitScript(snapshot => { window.snapshot = snapshot; }, project('2026-10'));
  await page.exposeFunction('preview', body => {
    previews.push(body);
    return { saved: false, revision: stale ? 8 : revision, write_token: token };
  });
  await page.exposeFunction('commit', (body, result) => {
    commits.push({ body, result });
    if (commitReply) return commitReply(body);
    if (retry && commits.length === 1) throw new Error('未收到回执');
    const guard = { revision: 8, operation_id: body.operation_id, replayed: retry };
    if (body.action === 'record') return { ...guard, count: 1,
      added: [{ id: 'out-dec', occurred_at: body.items[0].occurred_at || body.items[0].date }] };
    if (body.action === 'update') return { ...guard, saved: true,
      updated: { id: badReceipt ? 'wrong' : body.id, occurred_at: outgoing.occurred_at } };
    return { ...guard, saved: true, account: { id: body.id, role: body.role } };
  });
  await page.route('**/*', route => {
    const request = route.request();
    const url = new URL(request.url());
    if (url.origin !== book.origin || request.method() !== 'GET') {
      errors.push('unexpected request');
      return route.abort();
    }
    if (url.pathname === '/app/workbench.js') return route.fulfill({ body: js, contentType: 'text/javascript' });
    if (url.pathname === '/app/workbench.css') return route.fulfill({ body: css, contentType: 'text/css' });
    if (url.pathname === '/api/accounts') return route.fulfill({ json: project('2026-12') });
    if (url.pathname !== '/api/view') return route.continue();
    const month = url.searchParams.get('month');
    if (month !== 'all') return route.fulfill({ json: project(month) });
    const snapshot = project('2026-10');
    const version = { revision: snapshot.revision, write_token: snapshot.write_token, rows_only: true };
    if (url.searchParams.get('id') === incoming.id) return route.fulfill({ json: {
      month, ...version, transactions: { rows: [incoming] },
    } });
    queries.push({ ...Object.fromEntries(url.searchParams), token: request.headers()['x-ledger-version'] });
    return route.fulfill({ json: {
      month, ...version, transactions: { rows: candidates, page: 1, pages: 1 },
    } });
  });
  await page.goto(book.origin + '/app#' + screen);
  return { page, previews, commits, queries, dialog: page.getByRole('dialog') };
}

for (const phone of [false, true]) {
  const device = phone ? 'phone' : 'desktop';
  test(device + ' shows period income, running balances and original transaction links', async t => {
    const { page } = await setup(t, { phone });
    const totals = page.locator('.wf-hero dd');
    await expect(totals).toHaveText(['¥20,000.00', '¥50,000.00', '¥30,000.00']);
    await expect(page.locator('.wf-list')).not.toContainText('out-nov');
    await expect(page.locator('.wf-row')).toHaveText(['本人¥20,000.00', '宝宝¥10,000.00', '工行工作卡¥100,000.00']);
    await capture(page, device + '-funds');
    await page.getByText('宝宝').click();
    assert.deepEqual(await target(page), { page: 'entries', month: '2026-10', filters: { basis: 'work', member: '宝宝' } });
    await page.getByText('工行工作卡').click();
    assert.deepEqual(await target(page), { page: 'accounts', month: '2026-10', filters: { account: 'work' } });
    await changeMonth(page, '2026-11');
    await expect(totals).toHaveText(['¥12,000.00', '¥42,000.00', '¥30,000.00']);
    await expect(page.locator('.wf-list')).toContainText('2026-11-02');
    await expect(page.locator('.wf-list')).not.toContainText('out-dec');
    await expect(page.locator('.wf-split')).not.toContainText('宝宝');
    await capture(page, device + '-partial');
    await page.getByText('入账原单 in-oct').click();
    assert.deepEqual(await target(page), { page: 'entries', month: 'all', filters: { id: 'in-oct' } });
    await page.getByText(/实际出账 out-nov/).click();
    assert.deepEqual(await target(page), { page: 'entries', month: 'all', filters: { id: 'out-nov' } });
    await changeMonth(page, '2026-12');
    await expect(totals).toHaveText(['¥0.00', '¥30,000.00', '¥30,000.00']);
    await expect(page.locator('.wf-history li')).toHaveCount(2);
    await expect(button(page, '核销')).toHaveCount(0);
    await capture(page, device + '-settled');
    await page.getByLabel('只看待转').check();
    await expect(page.getByText('没有待转款项。')).toBeVisible();
    await page.getByLabel('只看待转').uncheck();
    await button(page, '隐藏金额').click();
    assert.doesNotMatch(await page.locator('main').ariaSnapshot(), /¥|out-nov|in-oct|custody-a|30,000/);
    await capture(page, device + '-private');
  });

  test(device + ' previews and retries a partial link without creating another outgoing transaction', async t => {
    const { page, dialog, queries, previews, commits } = await setup(t, { phone, retry: true });
    await button(page, '核销').click();
    await dialog.getByLabel('搜索已有出账').fill('十一月');
    await dialog.getByText(/十一月代付/).click();
    await expect(dialog).toContainText('已关联 ¥100.00');
    await expect(dialog).toContainText('剩余可核销 ¥8,000.00');
    await capture(page, device + '-existing');
    assert.deepEqual(queries.at(-1), { query: '十一月', month: 'all', type: 'expense', account: 'family',
      page: '1', rows_month: 'all', token });
    await dialog.getByLabel('本次核销金额').fill('8000.001');
    await expect(button(dialog, '预览')).toBeDisabled();
    await dialog.getByLabel('本次核销金额').fill('20001');
    await expect(button(dialog, '预览')).toBeDisabled();
    await expect(dialog.getByRole('alert')).toContainText('超过待转');
    await dialog.getByLabel('本次核销金额').fill('8000.01');
    await expect(button(dialog, '预览')).toBeDisabled();
    await expect(dialog.getByRole('alert')).toContainText('剩余可核销额');
    assert.equal(previews.length, 0);
    await dialog.getByLabel('本次核销金额').fill('8000.00');
    await button(dialog, '预览').click();
    await expect(dialog).toContainText('出账晚于所选截至日');
    await expect(dialog).toContainText('¥8,100.00');
    await expect(dialog).toContainText('¥8,000.00');
    assert.equal(commits.length, 0);
    const body = previews.at(-1);
    assert.ok(body.operation_id);
    assert.deepEqual(body, { action: 'update', id: 'out-nov',
      custody_settlements: [{ incoming_id: 'in-oct', split_id: 'custody-a', amount: '8000.00' }],
      operation_id: body.operation_id, expected_revision: revision, context_token: token });
    await capture(page, device + '-link');
    await button(dialog, '确认核销').click();
    await expect(dialog.getByRole('alert')).toContainText('未收到回执');
    await button(dialog, '确认核销').click();
    await expect(page.getByText(/没有重复保存/)).toBeVisible();
    assert.deepEqual(commits, [0, 1].map(() => ({ body, result: { saved: false, revision, write_token: token } })));
  });

  test(device + ' submits a single new outgoing on its actual date and links to that month', async t => {
    const { page, dialog, previews, commits } = await setup(t, { phone });
    await changeMonth(page, '2026-11');
    await expect(page.locator('.wf-hero')).toContainText('2026-11-30');
    await button(page, '核销').click();
    await dialog.getByLabel('出账方式').selectOption('new');
    await expect(dialog.getByLabel('出账账户')).toHaveValue('');
    await dialog.getByLabel('出账账户').selectOption('family');
    await dialog.getByLabel('实际出账日期').fill('2026-12-05');
    await dialog.getByLabel('实际出账金额').fill('12000');
    await dialog.getByLabel('本次核销金额').fill('12000');
    await capture(page, device + '-new');
    await button(dialog, '预览').click();
    await expect(dialog).toContainText('2026-12-05 · 家庭卡');
    await page.evaluate(() => window.hide(true));
    await expect(dialog).toContainText('金额已隐藏');
    assert.doesNotMatch(await page.locator('main').ariaSnapshot(), /¥|12,000|12000|out-nov|in-oct/);
    await page.evaluate(() => window.hide(false));
    await button(dialog, '确认核销').click();
    await expect(page.getByText('核销已保存。')).toBeVisible();
    await button(page, '查看 2026-12 的核销记录').click();
    assert.deepEqual(await target(page), { page: 'work_funds', month: '2026-12' });
    assert.equal(commits.length, 1);
    assert.deepEqual(commits[0].body, previews[0]);
    assert.deepEqual(commits[0].body, { action: 'record',
      items: [{ account: 'family', type: 'expense', amount: '12000', date: '2026-12-05',
        custody_settlements: [{ incoming_id: 'in-oct', split_id: 'custody-a', amount: '12000' }] }],
      expected_revision: revision, context_token: token, operation_id: previews[0].operation_id });
  });
}

for (const phone of [false, true]) {
  const device = phone ? 'phone' : 'desktop';
  test(device + ' uses current account net, keeps reconciliation and requires an explicit role change', async t => {
    const { page, dialog, commits } = await setup(t, { screen: 'accounts', phone });
    await expect(page.locator('.fa-net dd')).toHaveText('¥30,000.00');
    await expect(page.locator('.wf-overview')).toContainText('截至 2026-12-19');
    await expect(page.locator('.wf-overview')).not.toContainText('¥50,000.00');
    await expect(page.getByRole('rowgroup', { name: '主账户' })).not.toContainText('工行工作卡');
    await expect(page.getByRole('rowgroup', { name: '工作账户' })).toContainText('¥100,000.00');
    await button(page, '核对详情').click();
    await expect(page.getByRole('table')).toContainText('银行实账');
    await capture(page, device + '-accounts');
    await button(page, '查看工行工作卡流水').click();
    assert.deepEqual(await target(page), { page: 'entries', month: 'all', filters: { account: 'work' } });
    await button(page, '设置账户用途').click();
    await expect(dialog.getByRole('combobox', { name: '选择账户', exact: true })).toHaveValue('');
    await expect(button(dialog, '预览')).toBeDisabled();
    await dialog.getByRole('combobox', { name: '选择账户', exact: true }).selectOption('work');
    await expect(dialog.getByLabel('账户用途')).toContainText('当前为工作账户');
    await dialog.getByLabel('账户用途').selectOption('household');
    await button(dialog, '预览').click();
    await expect(dialog).toContainText('工作账户 → 家庭账户');
    await button(dialog, '返回修改').click();
    await dialog.getByRole('combobox', { name: '选择账户', exact: true }).selectOption('family');
    await dialog.getByLabel('账户用途').selectOption('work');
    await button(dialog, '预览').click();
    await expect(dialog).toContainText('家庭卡 · 家庭账户 → 工作账户');
    await capture(page, device + '-role');
    assert.equal(commits.length, 0);
    await button(dialog, '确认更改').click();
    await expect(page.getByText('账户用途已更新。')).toBeVisible();
    assert.equal(commits.length, 1);
    assert.deepEqual(commits[0].body, { action: 'update_account', id: 'family', role: 'work',
      expected_revision: revision, context_token: token, operation_id: commits[0].body.operation_id });
    await button(page, '隐藏金额').click();
    await expect(button(page, '设置账户用途')).toHaveCount(0);
    assert.doesNotMatch(await page.locator('main').ariaSnapshot(), /¥|100,000|30,000/);
  });

  test(device + ' overview displays the selected cutoff directly, including custody outside the household', async t => {
    const { page } = await setup(t, { screen: 'overview', phone, project(month) {
      const data = view(month);
      data.work_funds.available = 38765.43;
      return data;
    } });
    const panel = page.getByRole('region', { name: '家庭自有资金' });
    await expect(panel).toContainText('截至 2026-10-31');
    await expect(panel.locator('b')).toHaveText(['¥38,765.43', '¥50,000.00', '¥20,000.00']);
    await capture(page, device + '-overview');
    await button(panel, '工作资金').click();
    assert.deepEqual(await target(page), { page: 'work_funds', month: '2026-10' });
    await button(page, '隐藏金额').click();
    assert.doesNotMatch(await panel.ariaSnapshot(), /¥|38,765|50,000|20,000/);
  });
}

test('unassigned income stays unassigned and privacy removes identifiers and edit controls', async t => {
  const { page } = await setup(t, { project(month) {
    const data = view(month);
    data.work_funds.by_income_member = [{ member_id: null, amount: 30000 }];
    return data;
  } });
  await expect(page.locator('.wf-row').first()).toHaveText('未分配¥30,000.00');
  await page.getByText('未分配').click();
  assert.equal((await target(page)).filters.member, '未分配');
  await button(page, '隐藏金额').click();
  await expect(button(page, '核销')).toHaveCount(0);
  assert.doesNotMatch(await page.locator('main').ariaSnapshot(), /¥|in-oct|custody-a|工行|20,000|50,000/);
});

test('version changes invalidate review and never issue a commit', async t => {
  const { page, dialog, commits } = await setup(t, { screen: 'accounts', stale: true });
  await button(page, '设置账户用途').click();
  await dialog.getByRole('combobox', { name: '选择账户', exact: true }).selectOption('family');
  await dialog.getByLabel('账户用途').selectOption('work');
  await button(dialog, '预览').click();
  await expect(dialog.getByRole('alert')).toContainText('账本版本已变化');
  await expect(button(dialog, '预览')).toHaveCount(0);
  await expect(button(dialog, '确认更改')).toHaveCount(0);
  assert.deepEqual(commits, []);
});

function longAmounts(month) {
  const data = view(month);
  const funds = data.work_funds;
  funds.work_accounts[0].balance = -123456789.12;
  funds.work_accounts[0].name = '工行合成测试账户'.repeat(5);
  funds.income = 123456789.12;
  funds.by_income_member = [{ member_id: null, amount: funds.income }];
  Object.assign(funds, { pending: 123456789.12, available: -123456789.12, household_balance: 0 });
  Object.assign(funds.custody[0], { amount: 123456789.12, pending: 123456789.12, incoming_id: 'x'.repeat(55) });
  return data;
}

for (const screen of ['funds', 'overview']) test(screen + ' keeps long figures legible and intact at breakpoints', async t => {
  const { page } = await setup(t, { screen, project: longAmounts });
  await expect(page.locator('main')).toContainText('-¥123,456,789.12');
  for (const width of [320, 360, 390, 414, 600, 601, 768, 820, 821, 960, 1050, 1051, 1280, 1512]) {
    await page.setViewportSize({ width, height: 900 });
    const errors = await page.evaluate(() => {
      const failures = [];
      if (document.documentElement.scrollWidth > innerWidth) failures.push('page overflow');
      for (const element of document.querySelectorAll('.fa-money, .wf-overview b')) {
        const box = element.getBoundingClientRect();
        const parent = element.parentElement.getBoundingClientRect();
        const range = document.createRange();
        range.selectNodeContents(element);
        if (range.getClientRects().length !== 1 || box.left < -1 || box.right > innerWidth + 1 ||
            box.left < parent.left - 1 || box.right > parent.right + 1 || parseFloat(getComputedStyle(element).fontSize) < 14) {
          failures.push(element.outerHTML);
        }
      }
      return failures;
    });
    assert.deepEqual(errors, [], 'width ' + width + ': ' + errors);
    if (width === 320) await capture(page, 'narrow-' + screen);
  }
});

test('the V5 cross-month search finds the actual outgoing row in the isolated book', async t => {
  const { page, dialog, commits } = await setup(t);
  const read = async () => (await page.request.get(book.origin + '/api/view?month=2026-10')).json();
  const before = await read();
  const response = await page.request.post(book.origin + '/api/record', { data: {
    operation_id: crypto.randomUUID(), expected_revision: before.revision, context_token: before.write_token,
    items: [{ type: 'expense', amount: '8000.00', date: '2026-11-02', account: 'acc_bank',
      category: '其他', merchant: '合成收款方' }],
  } });
  assert.equal(response.status(), 200);
  const [row] = (await response.json()).added;
  const snapshot = await read();
  // Keep only the new contract field mocked. The row and search both use /api/view.
  await page.route(book.origin + '/api/view?*', async route => {
    if (new URL(route.request().url()).searchParams.get('id') === incoming.id) return route.fulfill({ json: {
      ...snapshot, month: 'all', transactions: { rows: [{ ...incoming, to_account_id: 'acc_bank' }] },
    } });
    if (new URL(route.request().url()).searchParams.get('month') === 'all') {
      const data = await (await route.fetch()).json();
      for (const item of data.transactions.rows) {
        Object.assign(item, { custody_settlements: [], custody_settled: 0, custody_remaining: 8000 });
      }
      return route.fulfill({ json: data });
    }
    return route.fulfill({ json: { ...snapshot, work_funds: view('2026-10').work_funds } });
  });
  await page.reload();
  await button(page, '核销').click();
  await dialog.getByLabel('搜索已有出账').fill('合成收款方');
  await dialog.getByRole('button', { name: /合成收款方/ }).click();
  await expect(dialog).toContainText(row.id);
  await expect(dialog).toContainText('2026-11-02');
  await expect(dialog).toContainText('¥8,000.00');
  await button(dialog, '取消').click();
  assert.equal((await read()).revision, snapshot.revision);
  assert.deepEqual(commits, []);
});

test('explicit work accounts are isolated from legacy groups without inferring a role from names', async t => {
  const { page, dialog } = await setup(t, { screen: 'accounts', project(month) {
    const data = view(month);
    data.accounts[0].name = '名字含工作但未设置用途';
    delete data.accounts[1].role;
    data.account_balance_groups = [{ id: 'other', label: '主账户', account_ids: ['family', 'work'], book_total: 130000 }];
    return data;
  } });
  await expect(page.getByRole('rowgroup', { name: '主账户' })).toContainText('名字含工作但未设置用途');
  await expect(page.getByRole('rowgroup', { name: '工作账户' })).toContainText('工行工作卡');
  await expect(page.locator('table')).not.toContainText('130,000.00');
  await button(page, '设置账户用途').click();
  const account = dialog.getByRole('combobox', { name: '选择账户', exact: true });
  await account.selectOption('family');
  await expect(dialog.getByLabel('账户用途')).toContainText('当前为家庭账户');
  await account.selectOption('work');
  await expect(dialog.getByLabel('账户用途')).toContainText('当前为工作账户');
});

test('a legacy snapshot exposes neither settlement nor role changes', async t => {
  const { page } = await setup(t, { project(month) {
    const data = view(month);
    delete data.work_funds;
    return data;
  } });
  await expect(page.getByRole('alert')).toContainText('未提供工作资金明细');
  await expect(button(page, '核销')).toHaveCount(0);
  await page.goto(book.origin + '/app?old#accounts');
  await expect(button(page, '核对详情')).toBeVisible();
  await expect(button(page, '设置账户用途')).toHaveCount(0);
  await expect(page.locator('.wf-overview')).toHaveCount(0);
});

test('missing, exhausted, duplicate or malformed allocations cannot be selected', async t => {
  const { page, dialog, previews, commits } = await setup(t, { candidates: [
    { ...outgoing, id: 'missing-total', custody_settled: undefined },
    { ...outgoing, id: 'missing-links', custody_settlements: undefined },
    { ...outgoing, id: 'missing-remaining', custody_remaining: null },
    { ...outgoing, id: 'empty-links', custody_settlements: [] },
    { ...outgoing, id: 'missing-id', custody_settlements: [{ amount: 100 }] },
    { ...outgoing, id: 'full', custody_remaining: 0, custody_settled: 8100,
      custody_settlements: [{ ...previousLink, amount: 8100 }] },
    { ...outgoing, id: 'same', custody_settlements: [{ incoming_id: 'in-oct', split_id: 'custody-a', amount: 100 }] },
  ] });
  await button(page, '核销').click();
  await expect(dialog.getByRole('alert')).toContainText('重新载入');
  await expect(dialog).toContainText('已关联此分项');
  await expect(dialog).toContainText('已全部核销');
  await expect(dialog.locator('.wf-options button:enabled')).toHaveCount(0);
  await dialog.getByLabel('本次核销金额').fill('1');
  await expect(button(dialog, '预览')).toBeDisabled();
  await button(dialog, '重新载入').click();
  await expect(dialog).toHaveCount(0);
  assert.deepEqual([previews, commits], [[], []]);
});

test('an existing transfer to work keeps its ID, prior links and actual date, while unrelated transfers are blocked', async t => {
  const transfer = { ...outgoing, type: 'transfer', to_account_id: 'work', to_account: '工行工作卡' };
  const { page, dialog, previews, queries, commits } = await setup(t, { candidates: [
    { ...transfer, id: 'family-move', to_account_id: 'another' }, transfer,
  ] });
  await button(page, '核销').click();
  await dialog.getByLabel('出账类型').selectOption('transfer');
  await expect(dialog.getByRole('button', { name: /family-move/ })).toHaveCount(0);
  await dialog.getByRole('button', { name: /out-nov/ }).click();
  assert.equal(queries.at(-1).type, 'transfer');
  await expect(dialog).toContainText('家庭卡 → 工行工作卡');
  await dialog.getByLabel('本次核销金额').fill('0.01');
  await button(dialog, '预览').click();
  await expect(dialog).toContainText('2026-11-02');
  await button(dialog, '确认核销').click();
  await expect(dialog).toHaveCount(0);
  assert.deepEqual(previews[0], { action: 'update', id: 'out-nov',
    custody_settlements: [{ incoming_id: 'in-oct', split_id: 'custody-a', amount: '0.01' }],
    operation_id: previews[0].operation_id, expected_revision: revision, context_token: token });
  assert.deepEqual(commits[0].body, previews[0]);
});

test('a new transfer requires the work destination and records exactly one linked item', async t => {
  const { page, dialog, commits } = await setup(t, { phone: true });
  await button(page, '核销').click();
  await dialog.getByLabel('出账方式').selectOption('new');
  await dialog.getByLabel('出账类型').selectOption('transfer');
  await expect(dialog.getByLabel('出账账户').locator('option')).toHaveText(['请选择', '家庭卡']);
  await expect(dialog.getByLabel('转入工作账户').locator('option')).toHaveText(['请选择', '工行工作卡']);
  await dialog.getByLabel('出账账户').selectOption('family');
  await dialog.getByLabel('实际出账日期').fill('2026-12-05');
  await dialog.getByLabel('实际出账金额').fill('12000.50');
  await dialog.getByLabel('本次核销金额').fill('12000.00');
  await expect(button(dialog, '预览')).toBeDisabled();
  await dialog.getByLabel('转入工作账户').selectOption('work');
  await button(dialog, '预览').click();
  await expect(dialog).toContainText('家庭卡 → 工行工作卡');
  await capture(page, 'phone-transfer');
  await button(dialog, '确认核销').click();
  await expect(dialog).toHaveCount(0);
  assert.equal(commits.length, 1);
  assert.equal(commits[0].body.action, 'record');
  assert.deepEqual(commits[0].body.items, [{
    date: '2026-12-05', type: 'transfer', account: 'family', to_account: 'work', amount: '12000.50',
    custody_settlements: [{ incoming_id: 'in-oct', split_id: 'custody-a', amount: '12000.00' }],
  }]);
});

test('an update receipt for a different transaction never reports success', async t => {
  const { page, dialog } = await setup(t, { badReceipt: true });
  await button(page, '核销').click();
  await dialog.getByText(/十一月代付/).click();
  await dialog.getByLabel('本次核销金额').fill('1');
  await button(dialog, '预览').click();
  await button(dialog, '确认核销').click();
  await expect(dialog.getByRole('alert')).toContainText('回执');
  await expect(page.getByText('核销已保存。')).toHaveCount(0);
});

test('a 0.23 delta on a 12,000.33 outgoing preserves both links, the row and its cash balance on replay', async t => {
  const prior = [
    { incoming_id: 'older', split_id: 'custody-a', amount: 12000 },
    { incoming_id: 'older', split_id: 'custody-b', amount: 0.10 },
  ];
  const third = { incoming_id: 'in-oct', split_id: 'custody-a', amount: '0.23' };
  const actual = { ...outgoing, id: 'out-oct', note: '三笔代付', occurred_at: '2026-10-25T16:00:00+08:00',
    amount: 12000.33, custody_settlements: prior,
    custody_settled: 12000.10, custody_remaining: 0.23 };
  const applied = new Map();
  const { page, dialog, previews, commits } = await setup(t, {
    candidates: [actual],
    project(month) {
      const data = view(month);
      const funds = data.work_funds;
      data.accounts[0].balance = funds.household_balance = 49999.77;
      funds.available = 29999.77;
      if (applied.size) {
        data.revision = 8;
        data.write_token = 'updated-version';
        funds.available = 30000;
        funds.pending = 19999.77;
        Object.assign(funds.custody[0], { settled: 0.23, pending: 19999.77,
          settlements: [{ outgoing_id: actual.id, occurred_at: actual.occurred_at, amount: 0.23 }] });
      }
      return data;
    },
    commitReply(body) {
      // Model the service appending once, then losing the first response.
      if (applied.has(body.operation_id)) return { ...applied.get(body.operation_id), replayed: true };
      actual.custody_settlements = [...actual.custody_settlements, ...body.custody_settlements];
      actual.custody_settled = 12000.33;
      actual.custody_remaining = 0;
      applied.set(body.operation_id, { saved: true, revision: 8, operation_id: body.operation_id, updated: actual });
      throw new Error('未收到回执');
    },
  });
  const balances = page.locator('.wf-hero dd');
  await expect(balances).toHaveText(['¥20,000.00', '¥49,999.77', '¥29,999.77']);
  await button(page, '核销').click();
  await dialog.getByText(/三笔代付/).click();
  await expect(dialog).toContainText('已关联 ¥12,000.10');
  await expect(dialog).toContainText('剩余可核销 ¥0.23');
  await dialog.getByLabel('本次核销金额').fill('0.24');
  await expect(button(dialog, '预览')).toBeDisabled();
  await dialog.getByLabel('本次核销金额').fill('0.23');
  await button(dialog, '预览').click();
  await expect(dialog).toContainText('本次核销 ¥0.23');
  await capture(page, 'desktop-cents');
  await button(dialog, '确认核销').click();
  await expect(dialog.getByRole('alert')).toContainText('未收到回执');
  await button(dialog, '确认核销').click();
  await expect(page.getByText(/没有重复保存/)).toBeVisible();
  const expected = { action: 'update', id: 'out-oct', custody_settlements: [third],
    expected_revision: revision, context_token: token, operation_id: previews[0].operation_id };
  assert.deepEqual(previews, [expected]);
  assert.deepEqual(commits.map(call => call.body), [expected, expected]);
  assert.equal(applied.size, 1);
  const row = await page.evaluate(() => window.receipt.updated);
  assert.deepEqual(row.custody_settlements, [...prior, third]);
  assert.equal(row.custody_remaining, 0);
  assert.equal(row.id, 'out-oct');
  assert.equal(row.amount, 12000.33);
  await expect(balances).toHaveText(['¥19,999.77', '¥49,999.77', '¥30,000.00']);
  await expect(page.locator('.wf-history li')).toHaveCount(1);
  const readback = page.waitForResponse(res => new URL(res.url()).searchParams.get('type') === 'expense');
  await button(page, '核销').click();
  const result = await (await readback).json();
  assert.equal(result.revision, 8);
  assert.deepEqual(result.transactions.rows, [row]);
  const candidate = dialog.getByRole('button', { name: /三笔代付/ });
  await expect(candidate).toBeDisabled();
  await expect(candidate).toContainText('剩余可核销 ¥0.00');
  await expect(candidate).toContainText('已关联 ¥12,000.33');
});

test('eligibility respects the receiving account, complete instant and service qualification', async t => {
  const { page, dialog } = await setup(t, { candidates: [
    { ...outgoing, id: 'wrong-account', account_id: 'other' },
    { ...outgoing, id: 'early', occurred_at: '2026-10-15T07:29:59Z' },
    { id: 'not-qualified', type: 'expense', amount: 100, account_id: 'family', occurred_at: outgoing.occurred_at },
    { ...outgoing, id: 'equal', occurred_at: '2026-10-15T07:30:00Z' },
  ] });
  await button(page, '核销').click();
  await expect(dialog.getByRole('button', { name: /equal/ })).toBeEnabled();
  await expect(dialog.locator('.wf-options button')).toHaveCount(1);
  await dialog.getByLabel('出账方式').selectOption('new');
  await dialog.getByLabel('出账账户').selectOption('family');
  await dialog.getByLabel('实际出账日期').fill('2026-10-15');
  await dialog.getByLabel('实际出账时间').fill('15:29:59');
  await dialog.getByLabel('实际出账金额').fill('100');
  await dialog.getByLabel('本次核销金额').fill('100');
  await expect(dialog.getByRole('alert')).toContainText('早于入账');
  await expect(button(dialog, '预览')).toBeDisabled();
  await dialog.getByLabel('实际出账时间').fill('15:30:00');
  await button(dialog, '预览').click();
  await expect(dialog).toContainText('2026-10-15 15:30');
});
