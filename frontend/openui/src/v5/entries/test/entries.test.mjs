import assert from 'node:assert/strict';
import { before, after, test } from 'node:test';
import { readFile, realpath } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { build } from 'esbuild';
import { chromium, expect } from '@playwright/test';
import { startWorkbench } from '../../../../test/workbench-fixture.mjs';

let browser, js, css;
before(async () => {
  const bundle = await build({
    entryPoints: [fileURLToPath(new URL('./host.jsx', import.meta.url))],
    outfile: 'host.js', bundle: true, write: false,
    define: { 'process.env.NODE_ENV': '"production"' },
  });
  js = bundle.outputFiles.find(file => file.path.endsWith('.js')).text;
  css = bundle.outputFiles.find(file => file.path.endsWith('.css')).text + `
    body {margin: 0; font: 16px/1.5 system-ui; color: #151b2b}
    main {width: min(92%, 1512px); margin: auto}
    .test-head {display: flex; align-items: center; gap: 8px; flex-wrap: wrap; margin: 20px 0}
    .test-head h1 {margin: 0 auto 0 0; font-size: clamp(19px, 2vw, 30px)}
    .test-head button {border: none; background: #eaf7f2; color: #087759; padding: 8px; border-radius: 8px}
    .test-head button:last-child {background: #087759; color: white}
  `;
  browser = await chromium.launch({ channel: process.env.OPENUI_TEST_BROWSER || 'chrome',
    args: ['--disable-background-networking', '--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1'] });
});
after(async () => browser?.close());

const button = (page, name) => page.getByRole('button', { name, exact: true });
const field = (scope, name) => scope.getByLabel(name, { exact: true });
const table = page => page.getByRole('table', { name: '流水明细' });
const dialog = page => page.getByRole('dialog');
const response = (page, pathname) => page.waitForResponse(res => new URL(res.url()).pathname === '/api/' + pathname);
const drill = (page, month, filters = {}) => page.evaluate(args => window.drill(...args), [month, filters]);

async function capture(page, name) {
  const fits = await page.evaluate(() => {
    const modal = document.querySelector('dialog[open]');
    return document.documentElement.scrollWidth <= innerWidth && (!modal || modal.scrollWidth <= modal.clientWidth);
  });
  assert.ok(fits, name);
  if (process.env.OPENUI_SCREENSHOT_DIR) await page.screenshot({
    path: path.join(process.env.OPENUI_SCREENSHOT_DIR, name + '-' + page.viewportSize().width + '.png'),
  });
}

async function setup(t, width = 1280, empty = false) {
  // startWorkbench also checks the temporary profile, Git-off mode and the server's resolved book.
  const book = await startWorkbench({ empty });
  t.after(book.close);
  assert.equal(path.dirname(book.folder), await realpath(tmpdir()));
  assert.equal(await realpath(book.file), path.join(book.folder, 'fixture.json'));
  const page = await browser.newPage({ viewport: { width, height: width < 600 ? 844 : 940 }, serviceWorkers: 'block' });
  page.setDefaultTimeout(5000);
  const errors = [];
  const writes = [];
  page.on('pageerror', error => errors.push(error.message));
  page.on('request', request => {
    if (request.method() !== 'GET' && !request.url().endsWith('/preview')) writes.push(request.postDataJSON());
  });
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
  t.after(async () => { await page.close(); assert.deepEqual(errors, []); });
  const ledger = async () => JSON.parse(await readFile(book.file, 'utf8'));
  const open = () => page.goto(book.origin + '/app');
  return { page, ledger, open, writes, origin: book.origin };
}

test('filter, page and drill into a different period using the server basis and source', async t => {
  const { page, open, ledger } = await setup(t);
  const original = await ledger();
  await open();
  const rows = table(page).locator('tbody tr');
  await expect(rows).toHaveCount(5);
  await capture(page, 'entries');
  await drill(page, '2026-10');
  await expect(rows).toHaveCount(25);
  const second = response(page, 'view');
  await button(page, '下一页').click();
  const reply = await second;
  assert.ok(reply.request().headers()['x-ledger-version']);
  assert.equal((await reply.json()).rows_only, true);
  await expect(rows.first()).toContainText('午餐商户 35');
  await button(page, '上一页').click();
  await expect(rows.first()).toContainText('午餐商户 60');
  await field(page, '来源').selectOption('alipay');
  await expect(rows).toHaveCount(5);
  await field(page, '方式').selectOption('wechat');
  await expect(page.getByText('当前筛选没有流水。')).toBeVisible();
  await button(page, '清除筛选').click();
  await expect(rows).toHaveCount(25);
  await field(page, '搜索').fill('wechat-fixture-01');
  await expect(rows).toHaveCount(1);
  await rows.first().locator('summary').press('Enter');
  await expect(rows.first()).toContainText('<strong>合成备注</strong>');
  await expect(rows.first()).toContainText('流水编号 tx_fixture_01');
  await drill(page, '2026-11', { q: '十一月收入' });
  await expect(rows.first()).toContainText('十一月收入');
  await expect(rows).toHaveCount(1);
  await drill(page, '2026-11', { basis: 'net_expense', account_scope: 'acc_fixture_cash' });
  await expect(rows).toHaveCount(2);
  await expect(page.getByText(/净支出（支出减退款）/)).toBeVisible();
  await field(page, '账户').selectOption('acc_cash');
  await expect(rows).toHaveCount(1);
  await expect(rows.first()).toContainText('十一月餐饮');
  await drill(page, '2026-11', { day: '2026-11-05', basis: 'non_budget_transfer' });
  await expect(rows.first()).toContainText('十一月调拨');
  await drill(page, '2026-11', { month: 'all', id: 'tx_fixture_01' });
  await expect(rows.first()).toContainText('午餐商户 01');
  await button(page, '清除筛选').click();
  await expect(rows).toHaveCount(5);
  await button(page, '查看全部月份').click();
  await expect(rows).toHaveCount(25);
  await expect(page.getByText('65 笔')).toBeVisible();
  await button(page, '返回单月').click();
  await expect(rows).toHaveCount(5);
  await drill(page, '2026-11', { basis: 'income', member: '未标注', income_group: '工资收入' });
  await expect(rows).toHaveCount(1);
  await expect(rows.first()).toContainText('十一月收入');
  await expect(rows.first()).toContainText('原流水收入 ¥100.00');
  assert.deepEqual(await ledger(), original);
});

test('keyboard preview, explicit partial save, resume, skip, receipt and undo on a phone', async t => {
  const { page, open, ledger, writes } = await setup(t, 390);
  await open();
  const original = await ledger();
  await expect(table(page)).toBeVisible();
  await capture(page, 'entries');
  await button(page, '筛选').press('Enter');
  await field(page, '性质').selectOption('income');
  await expect(table(page).locator('tbody tr')).toHaveCount(1);
  await button(page, '总览').click();
  await button(page, '记一笔').press('Enter');
  const panel = dialog(page);
  const input = field(panel, '一句话记账');
  await expect(input).toBeFocused();
  for (const [phrase, hint] of [['还信用卡 500', '转出和转入账户'], ['午饭忘了多少钱', '请补充金额']]) {
    await input.fill(phrase);
    await button(panel, '预览流水').click();
    await expect(panel.getByRole('alert')).toContainText(hint);
    await expect(button(panel, '确认记入 1 笔')).toBeDisabled();
  }
  await input.fill('2026-09-08 早餐12，打车36，咖啡忘了多少钱，晚饭忘了多少钱');
  await input.press('Enter');
  await expect(panel.getByRole('listitem')).toHaveCount(4);
  await input.press('Enter');
  await capture(page, 'partial');
  assert.deepEqual(await ledger(), original);
  await button(panel, '先记明确的 2 笔').click();
  await expect(panel).toContainText('本批累计支出 ¥48.00');
  assert.equal(writes[0].save_clear, true);
  await capture(page, 'receipt');
  await button(panel, '查看流水').click();
  await expect(page.getByText('2026-09', { exact: true })).toBeVisible();
  const pending = page.getByRole('region', { name: '待补金额' });
  await expect(pending).toContainText('2 笔待补金额');
  await page.reload();
  await button(pending, '补填金额').click();
  await field(panel, '第 3 笔金额').fill('18');
  await capture(page, 'resume');
  await button(panel, '确认补记 1 笔').click();
  await expect(panel).toContainText('本批累计支出 ¥66.00');
  assert.equal(writes[1].resume_operation, writes[0].operation_id);
  await button(panel, '查看流水').click();
  await expect(pending).toContainText('1 笔待补金额');
  await button(pending, '补填金额').click();
  await field(panel, '这笔不用记').check();
  await expect(field(panel, '第 4 笔金额')).toBeDisabled();
  await button(panel, '确认跳过 1 笔').click();
  await expect(panel).toContainText('已跳过 1 笔待补项目');
  await expect(pending).toHaveCount(0);
  await button(panel, '撤销本次操作').click();
  await expect(button(panel, '取消')).toBeFocused();
  await button(panel, '确认撤销').click();
  await expect(panel).toContainText('本次操作已撤销');
  await button(panel, '完成').click();
  await expect(pending).toContainText('晚饭');
  assert.equal((await ledger()).transactions.length, original.transactions.length + 3);
  assert.equal((await ledger()).revision, original.revision + 4);
  assert.equal(await page.evaluate(() => window.receipts.length), 3);
});

test('edit only the differences, preserve source, cancel deletion, delete and undo with a fresh token', async t => {
  const { page, open, ledger, writes } = await setup(t);
  await open();
  await drill(page, '2026-10', { id: 'tx_fixture_01' });
  const panel = dialog(page);
  await button(table(page), '编辑').click();
  const note = panel.getByRole('textbox', { name: '备注' });
  await expect(note).toHaveValue('<strong>合成备注</strong>');
  await note.fill('已核对');
  await field(panel, '日期').fill('2026-10-06');
  await expect(panel.getByRole('table')).toContainText('修改前修改后');
  await expect(panel.getByRole('table')).toContainText('合成备注');
  await capture(page, 'edit');
  assert.equal(writes.length, 0);
  await button(panel, '确认修改').click();
  await button(panel, '完成').click();
  assert.deepEqual(Object.keys(writes[0]).sort(), ['context_token', 'expected_revision', 'note', 'occurred_at', 'operation_id']);
  assert.equal(writes[0].occurred_at, '2026-10-06T12:34:56+08:00');
  const item = (await ledger()).transactions.find(tx => tx.id === 'tx_fixture_01');
  assert.equal(item.note, '已核对');
  assert.equal(item.sources[0].transaction_id, 'wechat-fixture-01');
  await expect(table(page)).toContainText('2026-10-06');
  await button(table(page), '编辑').click();
  await button(panel, '删除流水').click();
  await expect(button(panel, '取消')).toBeFocused();
  await page.keyboard.press('Escape');
  await expect(panel).toBeHidden();
  assert.equal(writes.length, 1);
  await button(table(page), '编辑').click();
  await button(panel, '删除流水').click();
  await expect(panel).toContainText(item.id);
  await button(panel, '确认删除').click();
  await expect(panel).toContainText('流水已删除');
  assert.equal(writes[1].confirm, true);
  assert.equal((await ledger()).transactions.some(tx => tx.id === item.id), false);
  await button(panel, '撤销本次操作').click();
  await button(panel, '取消').click();
  assert.equal(writes.length, 2);
  await button(panel, '撤销本次操作').click();
  await capture(page, 'undo');
  await button(panel, '确认撤销').click();
  await button(panel, '完成').click();
  await expect(table(page)).toContainText('午餐商户 01');
  assert.equal(writes[2].apply, true);
  assert.equal(writes[2].target_operation_id, writes[1].operation_id);
  assert.notEqual(writes[2].context_token, writes[1].context_token);
  assert.equal(writes[2].expected_revision, writes[1].expected_revision + 1);
  assert.equal((await ledger()).transactions.find(tx => tx.id === item.id).note, item.note);
});

test('stale preview requires a fresh preview and isolated single duplicates require explicit override', async t => {
  const { page, open, origin, ledger, writes } = await setup(t);
  await open();
  const before = await ledger();
  const panel = dialog(page);
  const input = field(panel, '一句话记账');
  const phrase = '2026-10-28 测试咖啡店 16.25';
  await button(page, '记一笔').click();
  await input.fill(phrase);
  await button(panel, '预览流水').click();
  await expect(button(panel, '确认记入 1 笔')).toBeEnabled();
  const view = await (await page.request.get(origin + '/api/view')).json();
  const other = await page.request.post(origin + '/api/record', { data: {
    expected_revision: before.revision, context_token: view.write_token, operation_id: 'parallel-write',
    items: [{ date: '2026-10-30', amount: 989, type: 'expense', merchant: '另一窗口' }],
  } });
  assert.ok(other.ok());
  await button(panel, '确认记入 1 笔').click();
  await expect(button(panel, '保留草稿，重新核对')).toBeVisible();
  await expect(input).toHaveValue(phrase);
  await capture(page, 'conflict');
  await button(panel, '保留草稿，重新核对').click();
  await expect(button(panel, '确认记入 1 笔')).toHaveCount(0);
  await button(panel, '预览流水').click();
  await button(panel, '确认记入 1 笔').click();
  await button(panel, '查看流水').click();
  assert.notEqual(writes[1].context_token, writes[0].context_token);
  assert.equal(writes[1].expected_revision, before.revision + 1);
  await button(page, '记一笔').click();
  await input.fill(phrase);
  await button(panel, '预览流水').click();
  await button(panel, '确认记入 1 笔').click();
  await expect(panel.getByRole('alert')).toContainText('发现相似流水');
  await expect(input).toHaveValue(phrase);
  await capture(page, 'duplicate');
  await button(panel, '确实是另一笔').click();
  await button(panel, '查看流水').click();
  assert.equal(writes[3].allow_duplicate, true);
  assert.notEqual(writes[3].operation_id, writes[2].operation_id);
  await button(page, '记一笔').click();
  await input.fill('2026-08-08 早餐12，早餐12，咖啡忘了多少钱');
  await button(panel, '预览流水').click();
  await button(panel, '先记明确的 2 笔').click();
  await expect(panel).toContainText('整批尚未保存');
  await expect(button(panel, '确实是另一笔')).toHaveCount(0);
  await button(panel, '取消').click();
  assert.equal((await ledger()).transactions.length, before.transactions.length + 3);
});

test('concurrent editor preserves draft while comparing against the latest row', async t => {
  const { page, open, origin, ledger, writes } = await setup(t);
  await open();
  await drill(page, '2026-11', { id: 'tx_fixture_november' });
  const panel = dialog(page);
  await button(table(page), '编辑').click();
  await field(panel, '金额').fill('49.51');
  const view = await (await page.request.get(origin + '/api/view')).json();
  const other = await page.request.patch(origin + '/api/transactions/tx_fixture_november', { data: {
    expected_revision: view.revision, context_token: view.write_token, operation_id: 'other-edit',
    amount: '29.53', note: '另一窗口的备注',
  } });
  assert.ok(other.ok());
  await button(panel, '确认修改').click();
  await button(panel, '保留草稿，重新核对').click();
  await expect(panel.getByRole('table')).toContainText('¥29.53');
  await expect(panel.getByRole('table')).toContainText('¥49.51');
  await expect(panel.getByRole('textbox', { name: '备注' })).toHaveValue('另一窗口的备注');
  await button(panel, '确认修改').click();
  await button(panel, '完成').click();
  assert.equal(writes[1].note, undefined);
  assert.notEqual(writes[1].operation_id, writes[0].operation_id);
  const row = (await ledger()).transactions.find(item => item.id === 'tx_fixture_november');
  assert.equal(row.note, '另一窗口的备注');
  assert.equal(row.amount, 49.51);
});

test('invalid receipt after successful write, repeated click, retry and replay keep one operation', async t => {
  const { page, open, ledger, writes } = await setup(t, 390, true);
  await page.route('**/api/view?**', route => route.abort(), { times: 1 });
  await open();
  await button(page, '重新载入').click();
  await expect(page.getByText('当前筛选没有流水。')).toBeVisible();
  const panel = dialog(page);
  await button(page, '记一笔').last().click();
  await field(panel, '日期').fill('2026-11-03');
  await field(panel, '金额').fill('87.31');
  await field(panel, '对方').fill('临时商户');
  await capture(page, 'record');
  await page.route('**/api/record', async route => {
    const real = await route.fetch();
    assert.ok(real.ok());
    await route.fulfill({ json: { ...await real.json(), operation_id: 'wrong-receipt' } });
  }, { times: 1 });
  await button(panel, '保存流水').evaluate(element => { element.click(); element.click(); });
  await expect(panel.getByRole('alert')).toContainText('未能核实操作回执');
  assert.equal(writes.length, 1);
  assert.equal(await page.evaluate(() => window.receipts.length), 0);
  await expect(field(panel, '金额')).toHaveValue('87.31');
  await button(panel, '保存流水').click();
  await expect(panel).toContainText('没有重复保存');
  assert.deepEqual(writes[0], writes[1]);
  await button(panel, '查看流水').click();
  await expect(table(page)).toContainText('临时商户');
  assert.equal((await ledger()).transactions.length, 1);
  assert.equal(await page.evaluate(() => window.receipts.length), 1);
});

test('form supports income, refund, transfer and real account totals after refresh', async t => {
  const { page, open, origin, ledger } = await setup(t, 390);
  await open();
  const panel = dialog(page);
  const before = await ledger();
  const balances = async () => (await (await page.request.get(origin + '/api/accounts')).json());
  const originalAccounts = await balances();
  for (const [type, amount, name] of [['income', '438.55', '测试收入'], ['refund', '7.89', '合成退款'], ['transfer', '91.25', '测试调拨']]) {
    await button(page, '记一笔').click();
    await field(panel, '日期').fill('2026-11-29');
    await field(panel, '性质').selectOption(type);
    await field(panel, '金额').fill(amount);
    await field(panel, '账户').selectOption('acc_fixture_cash');
    await field(panel, '对方').fill(name);
    if (type === 'transfer') {
      await expect(button(panel, '保存流水')).toBeDisabled();
      await expect(field(panel, '转入账户').locator('option[value="acc_fixture_cash"]')).toHaveCount(0);
      await field(panel, '转入账户').selectOption('acc_fixture_credit');
      await capture(page, 'transfer');
    }
    await button(panel, '保存流水').click();
    await expect(panel).toContainText('已保存 1 笔流水');
    await button(panel, '查看流水').click();
    await expect(table(page)).toContainText(name);
    const row = (await ledger()).transactions.find(tx => tx.merchant === name);
    assert.equal(row.type, type);
    assert.equal(row.account_id, 'acc_fixture_cash');
    if (type === 'transfer') assert.equal(row.to_account_id, 'acc_fixture_credit');
  }
  assert.equal((await ledger()).revision, before.revision + 3);
  assert.notDeepEqual((await balances()).totals, originalAccounts.totals);
  assert.equal(await page.evaluate(() => window.receipts.length), 3);
});

function amountLayout(nodes) {
  return nodes.map(node => {
    const row = node.closest('tr');
    const table = row.closest('table');
    const grid = getComputedStyle(row).display === 'grid';
    const cell = node.parentElement.getBoundingClientRect();
    const action = row.cells[5].getBoundingClientRect();
    const edit = row.querySelector('button').getBoundingClientRect();
    const aligned = grid || [...row.cells].every((td, i) => {
      const heading = table.tHead.rows[0].cells[i].getBoundingClientRect();
      const body = td.getBoundingClientRect();
      return heading.left === body.left && heading.right === body.right;
    });
    const range = document.createRange();
    const chars = Array.from(node.textContent, (_, i) => {
      range.setStart(node.firstChild, i);
      range.setEnd(node.firstChild, i + 1);
      return range.getBoundingClientRect();
    });
    return {
      value: node.textContent, first: chars[0].top, last: chars.at(-1).top, aligned,
      font: getComputedStyle(node).fontSize, column: [cell.left, cell.right], actionWidth: action.width,
      oneLine: chars.every(char => char.top === chars[0].top),
      fits: chars.every(char => char.width > 0 && char.left >= cell.left - 1 && char.right <= cell.right + 1)
        && cell.left >= row.cells[0].getBoundingClientRect().right
        && (grid ? cell.bottom <= edit.top : cell.right <= edit.left && action.width >= 102)
        && edit.right <= action.right + 1 && edit.width >= 60 && edit.height >= 38
        && table.scrollWidth <= table.clientWidth + 1
        && [...row.cells].every(td => td.scrollWidth <= td.clientWidth + 1),
    };
  });
}

const amountWidths = [
  320, 390, 760, 761, 768, 802, 803, 819, 820, 850, 851, 906, 907, 960, 961, 966, 967, 980, 981, 1024, 1536,
];
for (const [amount, formatted, merchant] of [
  [183567.46, '−¥183,567.46', '家具'],
  [1234567.89, '−¥1,234,567.89', '家具配送LongMerchantNameWithoutSpaces家具配送服务中心'],
  [12345678.98, '−¥12,345,678.98', '较长的合成商户名称用于核对最近流水'],
]) {
  test(`signed amounts stay on one line beside merchant, source and edit for ${formatted}`, async t => {
    const { page, open, origin, ledger } = await setup(t, 768, true);
    async function seed(endpoint, data) {
      const version = await (await page.request.get(origin + '/api/view')).json();
      const saved = await page.request.post(origin + '/api/' + endpoint, { data: {
        expected_revision: version.revision, context_token: version.write_token, operation_id: 'large-' + endpoint,
        ...data,
      } });
      assert.ok(saved.ok(), await saved.text());
    }
    await seed('record', { items: [
      { date: '2026-12-11', type: 'income', amount: 142560.92, merchant: '奖金' },
      { date: '2026-12-12', type: 'expense', amount, merchant, note: '送货安装' },
      { date: '2026-12-13', type: 'refund', amount: 1234.56, merchant: '退款' },
      { date: '2026-12-14', type: 'transfer', amount: 35000.12, merchant: '调拨', to_account: 'acc_cash' },
    ].map(item => ({ account: 'acc_bank', ...item })) });
    await seed('budgets', { month: '2026-12', amount: 22500.92 });
    const before = await ledger();
    await page.addInitScript(() => { window.initialRoute = { page: 'entries', month: '2026-12', filters: {} }; });
    await open();
    const amounts = table(page).locator('td.ve-number strong');
    const values = ['¥35,000.12', '+¥1,234.56', formatted, '+¥142,560.92'];
    const resize = width => page.setViewportSize({ width, height: 940 });
    async function measure(name, expected = values) {
      await expect(amounts).toHaveText(expected);
      const label = name + '-' + amount;
      for (const width of amountWidths) {
        await resize(width);
        if (process.env.OPENUI_SCREENSHOT_DIR) {
          await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
        }
        await capture(page, label);
        const metrics = await amounts.evaluateAll(amountLayout);
        if (process.env.OPENUI_SCREENSHOT_DIR) t.diagnostic(label + '-' + width + ': ' + JSON.stringify(metrics));
        for (const item of metrics) {
          assert.ok(item.oneLine && item.fits && item.aligned && item.font === '17px',
            `${name} at ${width}px: ${JSON.stringify(item)}`);
        }
      }
    }
    await measure('amount-month');
    await button(page, '查看全部月份').click();
    await expect(page.getByText('4 笔')).toBeVisible();
    await expect(page.locator('.ve-scope')).toHaveText('全部月份');
    await measure('amount-all');
    const sources = table(page).locator('summary');
    for (const source of await sources.all()) await source.click();
    await expect(table(page).locator('details[open]')).toHaveCount(4);
    await measure('amount-expanded');
    await button(page, '返回单月').click();
    await expect(page.getByText('4 笔')).toBeVisible();
    await expect(table(page).locator('details[open]')).toHaveCount(4);
    await measure('amount-month-expanded');

    await drill(page, '2026-12', { account: 'acc_bank', basis: 'expense' });
    await measure('amount-source', [formatted]);
    await expect(table(page)).toContainText(merchant);
    await expect(table(page).getByText('送货安装')).toBeVisible();
    for (const width of [320, 390, 768, 1536]) {
      await resize(width);
      await button(table(page), '编辑').click();
      await expect(field(dialog(page), '金额')).toHaveValue(String(amount));
      await page.keyboard.press('Escape');
      await button(page, '隐私').click();
      await expect(amounts).toHaveText(['••••']);
      const accessible = await table(page).ariaSnapshot();
      assert.ok(!accessible.includes('¥') && !accessible.replaceAll(',', '').includes(String(amount)));
      await button(page, '隐私').click();
      await expect(amounts).toHaveText([formatted]);
    }
    assert.deepEqual(await ledger(), before);
  });
}

test('privacy covers text, accessibility, search amounts and dialogs at 320px; Escape returns focus', async t => {
  const { page, open, ledger } = await setup(t, 320);
  const before = await ledger();
  await open();
  await expect(table(page)).toContainText('22.45');
  await button(page, '隐私').click();
  const search = field(page, '搜索');
  await search.pressSequentially('22.45');
  await expect(table(page).locator('tbody tr')).toHaveCount(1);
  await table(page).locator('summary').press('Enter');
  await capture(page, 'privacy');
  assert.doesNotMatch(await page.locator('main').ariaSnapshot(), /22\.45|¥/);
  assert.doesNotMatch(await page.locator('main').innerHTML(), /22\.45|¥/);
  const edit = button(table(page), '编辑');
  await edit.press('Enter');
  await expect(dialog(page)).toContainText('金额已隐藏');
  assert.doesNotMatch(await dialog(page).ariaSnapshot(), /22\.45|¥/);
  await page.keyboard.press('Escape');
  await expect(edit).toBeFocused();
  await edit.press('Enter');
  await button(dialog(page), '显示金额并继续').click();
  await expect(field(dialog(page), '金额')).toHaveValue('22.45');
  await capture(page, 'edit');
  await page.keyboard.press('Escape');
  await button(page, '记一笔').press('Enter');
  await expect(field(dialog(page), '一句话记账')).toBeFocused();
  await page.keyboard.press('Escape');
  await expect(button(page, '记一笔')).toBeFocused();
  assert.deepEqual(await ledger(), before);
});

test('opening a draft during a failed read retains a working retry while typing', async t => {
  const { page, open, writes } = await setup(t);
  await open();
  await expect(table(page)).toBeVisible();
  await page.route('**/api/view?**', route => route.abort(), { times: 1 });
  await button(page, '记一笔').click();
  const panel = dialog(page);
  await expect(button(panel, '重新载入')).toBeVisible();
  const input = field(panel, '一句话记账');
  await input.fill('早餐 13');
  await button(panel, '重新载入').click();
  await expect(input).toHaveValue('早餐 13');
  await button(panel, '预览流水').click();
  await expect(button(panel, '确认记入 1 笔')).toBeEnabled();
  await page.keyboard.press('Escape');
  assert.equal(writes.length, 0);
});

test('failed delete confirmation retries with one ID, stale deletion requires reviewing the row again', async t => {
  const { page, open, origin, ledger, writes } = await setup(t);
  await open();
  await drill(page, '2026-11', { id: 'tx_fixture_november' });
  await button(table(page), '编辑').click();
  const panel = dialog(page);
  await button(panel, '删除流水').click();
  await page.route('**/api/transactions/tx_fixture_november', route => route.abort(), { times: 1 });
  await button(panel, '确认删除').click();
  await expect(panel.getByRole('alert')).toContainText('未收到有效回执');
  const other = await page.request.patch(origin + '/api/transactions/tx_fixture_november', { data: {
    expected_revision: writes[0].expected_revision, context_token: writes[0].context_token,
    operation_id: 'other-change-before-delete', amount: '308.65',
  } });
  assert.ok(other.ok());
  await button(panel, '确认删除').click();
  await expect(button(panel, '重新核对')).toBeVisible();
  assert.deepEqual(writes[1], writes[0]);
  await expect(button(panel, '确认删除')).toBeDisabled();
  await button(panel, '重新核对').click();
  await expect(field(panel, '金额')).toHaveValue('308.65');
  await button(panel, '取消').click();
  await expect(table(page)).toContainText('308.65');
  assert.equal((await ledger()).transactions.find(row => row.id === 'tx_fixture_november').amount, 308.65);
});

test('account and credit drilldowns include both directions across months; budget scope includes eligible parent and child expenses only', async t => {
  const { page, origin, open } = await setup(t);
  const version = await (await page.request.get(origin + '/api/view')).json();
  const bank = 'acc_fixture_cash', credit = 'acc_fixture_credit';
  const seed = await page.request.post(origin + '/api/record', { data: {
    expected_revision: version.revision, context_token: version.write_token, operation_id: 'budget-fixture',
    items: [
      { date: '2026-09-01', type: 'transfer', amount: 71, account: bank, to_account: credit, merchant: '双向甲' },
      { date: '2026-11-01', type: 'transfer', amount: 72, account: credit, to_account: bank, merchant: '双向乙' },
      { date: '2026-11-11', type: 'expense', amount: 73, category: '外食', merchant: '子类消费' },
      { date: '2026-11-12', type: 'expense', amount: 74, category: '外食', merchant: '排除消费', excluded_from_totals: true },
      { date: '2026-11-13', type: 'refund', amount: 75, category: '餐饮', merchant: '预算退款' },
    ],
  } });
  assert.ok(seed.ok(), await seed.text());
  await open();
  const rows = table(page).locator('tbody tr');
  for (const account of [credit, bank]) {
    await drill(page, 'all', { account });
    await expect(field(page, '账户')).toHaveValue(account);
    const filtered = page.waitForResponse(res => new URL(res.url()).searchParams.get('query') === '双向');
    await field(page, '搜索').fill('双向');
    const search = new URL((await filtered).url()).searchParams;
    assert.equal(search.get('month'), 'all');
    assert.equal(search.get('account'), account);
    await expect(rows).toHaveCount(2);
    await expect(table(page)).toContainText('双向甲');
    await expect(table(page)).toContainText('双向乙');
  }
  await drill(page, '2026-11', { basis: 'expense' });
  await expect(rows).toHaveCount(3);
  await expect(table(page)).toContainText('十一月交通');
  await expect(table(page)).not.toContainText('排除消费');
  await expect(table(page)).not.toContainText('预算退款');
  const filters = { basis: 'net_expense', type: 'expense', category: '餐饮' };
  const result = response(page, 'view');
  await drill(page, '2026-11', filters);
  const params = new URL((await result).url()).searchParams;
  for (const [key, value] of Object.entries({ month: '2026-11', ...filters })) assert.equal(params.get(key), value);
  await expect(rows).toHaveCount(2);
  await expect(table(page)).toContainText('十一月餐饮');
  await expect(table(page)).toContainText('子类消费');
  await expect(page.getByText('净支出（支出减退款）')).toHaveCount(0);
  await capture(page, 'budget');
  await field(page, '分类').selectOption('外食');
  await expect(rows).toHaveCount(1);
  await expect(rows.first()).toContainText('子类消费');
});

test('first all-month account visit restores the source month after search and paging', async t => {
  const { page, open, ledger } = await setup(t);
  const original = await ledger();
  const account = 'acc_fixture_cash';
  await page.addInitScript(route => { window.initialRoute = route; }, {
    page: 'accounts', month: '2026-10', singleMonth: '2026-10', filters: { account },
  });
  await open();
  await expect(table(page)).toHaveCount(0);
  async function checkRequest(action, month, query = '', number = 1) {
    const [result] = await Promise.all([response(page, 'view'), action()]);
    const params = new URL(result.url()).searchParams;
    assert.equal(params.get('month'), month);
    assert.equal(params.get('account'), account);
    assert.equal(params.get('query') || '', query);
    assert.equal(params.get('page'), String(number));
    const view = await result.json();
    assert.equal(view.month, month);
    assert.equal(view.transactions.page, number);
    return view;
  }
  const all = await checkRequest(() => button(page, '账户流水').click(), 'all');
  assert.equal(all.monthly_report.month, '2026-11');
  await checkRequest(() => field(page, '搜索').fill('午餐'), 'all', '午餐');
  await checkRequest(() => button(page, '下一页').click(), 'all', '午餐', 2);
  const first = table(page).locator('tbody tr').first();
  await expect(first).toContainText('午餐商户 35');
  await capture(page, 'account-all-page2');
  await checkRequest(() => button(page, '返回单月').click(), '2026-10', '午餐');
  await expect(first).toContainText('午餐商户 60');
  await expect(field(page, '搜索')).toHaveValue('午餐');
  await expect(field(page, '账户')).toHaveValue(account);
  await capture(page, 'account-return');
  await checkRequest(() => drill(page, '2026-11', { account, q: '十一月' }), '2026-11', '十一月');
  await checkRequest(() => button(page, '查看全部月份').click(), 'all', '十一月');
  await checkRequest(() => button(page, '返回单月').click(), '2026-11', '十一月');
  await expect(table(page)).toContainText('十一月交通');
  await capture(page, 'account-changed');
  assert.deepEqual(await ledger(), original);
});

for (const singleMonth of [undefined, '2026-13']) {
  test(`all-month fallback uses the latest then the last visited month for singleMonth=${singleMonth}`, async t => {
    const { page, open } = await setup(t);
    await page.addInitScript(route => { window.initialRoute = route; }, {
      page: 'entries', month: 'all', singleMonth, filters: { account: 'acc_fixture_cash' },
    });
    await open();
    await expect(table(page)).toBeVisible();
    await button(page, '返回单月').click();
    await expect(table(page).locator('tbody tr')).toHaveCount(4);
    await expect(page.locator('.test-head span')).toHaveText('2026-11');
    await drill(page, '2026-10', { account: 'acc_fixture_cash' });
    await expect(page.getByText('60 笔')).toBeVisible();
    await button(page, '查看全部月份').click();
    await expect(page.getByText('64 笔')).toBeVisible();
    await button(page, '返回单月').click();
    await expect(page.getByText('60 笔')).toBeVisible();
    await expect(page.locator('.test-head span')).toHaveText('2026-10');
  });
}

test('summary gets only the current validated view across searches, pages, writes and retries', async t => {
  const { page, open, origin } = await setup(t);
  await page.addInitScript(() => { window.inspectSummary = true; });
  const summary = field(page, '汇总');
  const initial = response(page, 'view');
  await open();
  const { revision, write_token } = await (await initial).json();
  await expect(summary).toHaveText(`2026-11/${revision}/65/5/1`);
  await expect(page.locator('output + .ve-filters')).toHaveCount(1);

  async function duringLoad(action) {
    let release;
    const held = new Promise(resolve => { release = resolve; });
    await page.route('**/api/view?**', async route => { await held; await route.continue(); }, { times: 1 });
    try {
      await action();
      await expect(summary).toHaveAttribute('aria-busy', 'true');
      await expect(summary).toBeEmpty();
    } finally {
      release();
    }
  }
  await duringLoad(() => button(page, '查看全部月份').click());
  await expect(summary).toHaveText(`all/${revision}/65/65/1`);
  const search = response(page, 'view');
  await field(page, '搜索').fill('午餐');
  assert.equal((await (await search).json()).rows_only, true);
  await expect(summary).toHaveText(`all/${revision}/65/60/1`);
  const next = response(page, 'view');
  await button(page, '下一页').click();
  assert.equal((await (await next).json()).rows_only, true);
  await expect(summary).toHaveText(`all/${revision}/65/60/2`);

  const saved = await page.request.post(origin + '/api/record', { data: {
    expected_revision: revision, context_token: write_token, operation_id: 'another-tab',
    items: [{ date: '2026-10-30', amount: 19, type: 'expense', merchant: '午餐新增' }],
  } });
  assert.ok(saved.ok(), await saved.text());
  const replaced = response(page, 'view');
  await duringLoad(() => button(page, '上一页').click());
  assert.ok(!(await (await replaced).json()).rows_only);
  await expect(summary).toHaveText(`all/${revision + 1}/66/61/1`);
  await expect(summary).toHaveAttribute('aria-busy', 'false');

  // Simulate a stale partial reply. Neither old coverage nor mismatched rows may reach the slot.
  await page.route('**/api/view?**', async route => {
    const result = await route.fetch();
    const json = await result.json();
    await route.fulfill({ response: result, json: { ...json, revision } });
  }, { times: 1 });
  await button(page, '下一页').click();
  await expect(page.getByRole('alert')).toContainText('账本已更新');
  await expect(summary).toBeEmpty();
  await expect(summary).toHaveAttribute('aria-busy', 'false');
  await button(page, '重新载入').click();
  await expect(summary).toHaveText(`all/${revision + 1}/66/61/2`);
});

test('month actions and real cross-month searches at 320px', async t => {
  const { page, open, ledger } = await setup(t, 320);
  const original = await ledger();
  async function checkRequest(action, month, query = '') {
    const [result] = await Promise.all([response(page, 'view'), action()]);
    const params = new URL(result.url()).searchParams;
    assert.equal(params.get('month'), month);
    assert.equal(params.get('query') || '', query);
    assert.equal((await result.json()).month, month);
  }
  await checkRequest(open, '2026-11');
  await expect(page.getByText('5 笔')).toBeVisible();
  await capture(page, 'month');
  await checkRequest(() => button(page, '查看全部月份').click(), 'all');
  await expect(page.locator('.ve-scope')).toHaveText('全部月份');
  await expect(button(page, '清除筛选')).toHaveCount(0);
  await checkRequest(() => field(page, '搜索').fill('餐'), 'all', '餐');
  await expect(page.getByText('61 笔')).toBeVisible();
  await expect(table(page)).toContainText('2026-11-05');
  await expect(table(page)).toContainText('2026-10-30');
  await capture(page, 'all-search');
  await checkRequest(() => button(page, '返回单月').click(), '2026-11', '餐');
  await expect(table(page).locator('tbody tr')).toHaveCount(1);
  await expect(field(page, '搜索')).toHaveValue('餐');
  await expect(button(page, '查看全部月份')).toBeVisible();
  await capture(page, 'single-search');
  assert.deepEqual(await ledger(), original);
});

test('free text amounts stay out of titles, notes, source details and accessible descriptions without masking dates', async t => {
  const { page, open, origin, ledger } = await setup(t, 390);
  const version = await (await page.request.get(origin + '/api/view')).json();
  const seed = await page.request.post(origin + '/api/record', { data: {
    expected_revision: version.revision, context_token: version.write_token, operation_id: 'privacy-fixture',
    items: [{ date: '2026-09-08', type: 'expense', amount: 37.85, category: '餐饮',
      merchant: '午餐 ￥３７．８５', note: '2026-09-08 实付37.85元，三十七元八角五分' }],
  } });
  assert.ok(seed.ok(), await seed.text());
  // A manual record cannot attach a bank reference. Add one only to this browser projection.
  await page.route('**/api/view?**', async route => {
    const result = await route.fetch();
    const json = await result.json();
    const lunch = json.transactions.rows.find(row => row.amount === 37.85);
    if (lunch) lunch.sources.push({ label: '银行流水', ref: '原文午餐37.85，实收３７．８５元' });
    await route.fulfill({ response: result, json });
  });
  await open();
  await button(page, '记一笔').first().click();
  const panel = dialog(page);
  await field(panel, '一句话记账').fill('2026-09-08 早餐12，打车36');
  await button(panel, '预览流水').click();
  await button(panel, '确认记入 2 笔').click();
  await expect(panel).toHaveAccessibleName('操作回执');
  await expect(panel).toContainText('早餐12');
  const original = await ledger();
  // Simulate the shell changing privacy while the receipt is mounted.
  const toggle = () => page.locator('.test-head button').filter({ hasText: '隐私' }).evaluate(node => node.click());
  await toggle();
  await expect(panel).toContainText('金额已隐藏');
  assert.doesNotMatch(await panel.innerHTML(), /早餐12|打车36|¥|48\.00/);
  assert.doesNotMatch(await panel.ariaSnapshot(), /早餐12|打车36|¥|48\.00/);
  await capture(page, 'hidden-receipt');
  await toggle();
  await button(panel, '查看流水').click();
  await drill(page, '2026-09', { day: '2026-09-08' });
  await expect(table(page).locator('tbody tr')).toHaveCount(3);
  const lunch = table(page).getByRole('row').filter({ hasText: '午餐' });
  await lunch.locator('summary').press('Enter');
  await expect(lunch).toContainText('原文午餐37.85');
  await capture(page, 'before-privacy');
  await button(page, '隐私').click();
  await capture(page, 'private-text');
  const leaked = /早餐12|打车36|37\.85|３７|８５|三十七|八角五分|[¥￥]/;
  assert.doesNotMatch(await table(page).innerHTML(), leaked);
  assert.doesNotMatch(await table(page).ariaSnapshot(), leaked);
  await expect(page.locator('.ve-scope')).toContainText('2026-09-08');
  await expect(lunch).toContainText('2026-09-08 实付');
  await expect(button(lunch, '编辑')).toHaveAccessibleDescription('午餐 •••');
  await expect(lunch).toContainText('餐饮');
  await expect(table(page)).toContainText('外食');
  await expect(table(page)).toContainText('早餐');
  await button(page, '隐私').click();
  await expect(lunch).toContainText('三十七元八角五分');
  await expect(table(page)).toContainText('早餐12');
  assert.deepEqual(await ledger(), original);
});
