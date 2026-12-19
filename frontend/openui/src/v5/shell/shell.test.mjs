import assert from 'node:assert/strict';
import { after, before, test } from 'node:test';
import { readFile } from 'node:fs/promises';
import { fileURLToPath } from 'node:url';
import path from 'node:path';
import { build } from 'esbuild';
import { chromium, expect } from '@playwright/test';
import { startWorkbench } from '../../../test/workbench-fixture.mjs';

// Substitute only the entry bundle in the isolated /app. No generated assets on disk.
const entry = `
  import React, { useState } from 'react';
  import { createRoot } from 'react-dom/client';
  import { Shell, Overview, normalizeRoute, routeUrl, useShellRoute } from './index.jsx';
  function App() {
    const route = useShellRoute('2026-11');
    const [privateMode, onPrivacyChange] = useState(false);
    const [refreshKey, change] = useState(0);
    const props = { ...route, privateMode, onPrivacyChange, refreshKey,
      onRecord: () => window.recorded = true, onChanged: () => change(k => k + 1) };
    Object.assign(window, { route, normalizeRoute, routeUrl, changed: props.onChanged, onPrivacyChange });
    return <Shell {...props} data={window.testSnapshot} onRefresh={window.testSnapshot && props.onChanged}>
      {props.page === 'overview' ? <Overview {...props} /> : <p id="destination">{props.page}</p>}
    </Shell>;
  }
  createRoot(document.getElementById('ledger-workbench')).render(<App />);
`;
let browser, book, script, css, source;

before(async () => {
  const result = await build({
    stdin: { contents: entry, loader: 'jsx', resolveDir: fileURLToPath(new URL('.', import.meta.url)) },
    write: false, bundle: true, outfile: 'workbench.js', define: { 'process.env.NODE_ENV': '"production"' },
  });
  script = result.outputFiles.find(file => file.path.endsWith('.js')).text;
  css = result.outputFiles.find(file => file.path.endsWith('.css')).text;
  book = await startWorkbench();
  source = await readFile(book.file);
  browser = await chromium.launch({ channel: process.env.OPENUI_TEST_BROWSER || 'chrome', headless: true,
    args: ['--disable-background-networking', '--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1'] });
});
after(async () => {
  try {
    if (book && source) assert.deepEqual(await readFile(book.file), source);
  } finally {
    await browser?.close();
    await book?.close();
  }
});

async function makePage(t, width = 1536) {
  const page = await browser.newPage({ viewport: { width, height: width === 1536 ? 1024 : 844 },
    hasTouch: width <= 390, serviceWorkers: 'block' });
  const errors = [];
  page.setDefaultTimeout(5000);
  page.on('pageerror', err => errors.push(err.message));
  page.on('console', msg => { if (msg.type() === 'error' && msg.text().includes('Content Security Policy')) errors.push(msg.text()); });
  await page.route('**/*', route => {
    const url = new URL(route.request().url());
    if (url.origin !== book.origin || route.request().method() !== 'GET') {
      errors.push('Unexpected request ' + url.pathname);
      return route.abort();
    }
    if (url.pathname === '/app/workbench.js') return route.fulfill({ contentType: 'application/javascript', body: script });
    if (url.pathname === '/app/workbench.css') return route.fulfill({ contentType: 'text/css', body: css });
    return route.continue();
  });
  t.after(async () => {
    await page.close();
    assert.deepEqual(errors, []);
  });
  return page;
}

const button = (page, name) => page.getByRole('button', { name, exact: true });
const ready = page => expect(page.getByRole('slider')).toBeVisible();
const state = page => page.evaluate(() => {
  const { page, month, filters } = window.route;
  return { page, month, filters };
});
async function capture(page, name) {
  assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
  if (process.env.OPENUI_SCREENSHOT_DIR) await page.screenshot({
    path: path.join(process.env.OPENUI_SCREENSHOT_DIR, name + '-' + page.viewportSize().width + '.png'), fullPage: true,
  });
}

test('legacy hash routes, keyboard navigation, global search and browser history keep filters off disk', async t => {
  const page = await makePage(t);
  await page.goto(book.origin + '/app#book');
  await expect(page.locator('#destination')).toHaveText('accounts');
  const aliases = {
    overview: 'overview', transactions: 'entries', ledger: 'entries', accounts: 'accounts', book: 'accounts',
    reports: 'stats', bill: 'stats', charts: 'stats', statistics: 'stats', reconcile: 'checkup', checkup: 'checkup',
    review: 'review', monthly: 'monthly', more: 'more', budget: 'budget', constructor: 'overview', unknown: 'overview',
  };
  assert.deepEqual(await page.evaluate(keys => Object.fromEntries(keys.map(key => [key, window.normalizeRoute('/app#' + key)])),
    Object.keys(aliases)), aliases);
  assert.deepEqual(await page.evaluate(() => ['entries', 'stats', 'checkup', 'merchant'].map(window.routeUrl)),
    ['#transactions', '#reports', '#reconcile', '#overview']);
  await button(page, '账户').focus();
  await page.keyboard.press('ArrowRight');
  await expect(button(page, '预算')).toBeFocused();
  await page.keyboard.press('Enter');
  await expect(page.locator('main')).toBeFocused();
  await button(page, '记一笔').click();
  assert.equal(await page.evaluate(() => window.recorded), true);
  await button(page, '搜索流水').click();
  await expect(page.getByRole('searchbox')).toBeFocused();
  await page.keyboard.press('Escape');
  await expect(button(page, '搜索流水')).toBeFocused();
  await page.keyboard.press('Control+k');
  await page.getByRole('searchbox').fill('  商户 123.45  ');
  await page.keyboard.press('Enter');
  await expect(page.locator('#destination')).toHaveText('entries');
  assert.deepEqual(await state(page), { page: 'entries', month: '2026-11', filters: { q: '商户 123.45' } });
  assert.equal(page.url(), book.origin + '/app#transactions');
  assert.doesNotMatch(await page.evaluate(() => JSON.stringify(history.state)), /商户|123\.45/);
  await button(page, '上个月').click();
  await expect(page.getByLabel('月份', { exact: true })).toHaveValue('2026-10');
  await page.goBack();
  await expect(page.getByLabel('月份', { exact: true })).toHaveValue('2026-11');
  await page.goBack();
  await expect(page.locator('#destination')).toHaveText('budget');
  await page.goForward();
  await expect(page.locator('#destination')).toHaveText('entries');
  assert.deepEqual((await state(page)).filters, { q: '商户 123.45' });
  await page.evaluate(() => { location.hash = '#charts'; });
  await expect(page.locator('#destination')).toHaveText('stats');
  await button(page, '流水').click();
  assert.deepEqual((await state(page)).filters, { q: '商户 123.45' });
  await page.getByLabel('月份', { exact: true }).selectOption('all');
  assert.equal((await state(page)).month, 'all');
  await button(page, '统计').click();
  assert.equal((await state(page)).month, '2026-11');
  await button(page, '隐藏金额').click();
  await expect(button(page, '显示金额')).toBeVisible();
});

const monthPicker = page => page.getByRole('combobox', { name: '月份' });
const singleMonth = page => page.evaluate(() => window.route.singleMonth);

test('singleMonth follows account drills, all-month searches and back/forward visits', async t => {
  const page = await makePage(t);
  await page.goto(book.origin + '/app#book');
  await expect(monthPicker(page)).toHaveValue('2026-11');
  const initial = await singleMonth(page);
  await button(page, '上个月').click();
  await page.evaluate(() => window.route.navigate('entries', { month: 'all', filters: { account: 'acc_fixture_cash' } }));
  await expect(monthPicker(page)).toHaveValue('all');
  assert.deepEqual([initial, await singleMonth(page)], ['2026-11', '2026-10']);
  await page.keyboard.press('/');
  await page.getByRole('searchbox').fill('午餐');
  await page.keyboard.press('Enter');
  assert.deepEqual(await state(page), { page: 'entries', month: 'all', filters: { q: '午餐' } });
  assert.equal(await singleMonth(page), '2026-10');
  await monthPicker(page).selectOption('2026-11');
  assert.equal(await singleMonth(page), '2026-11');
  await monthPicker(page).selectOption('all');
  assert.equal(await singleMonth(page), '2026-11');
  for (const [month, single] of [['2026-11', '2026-11'], ['all', '2026-10'], ['all', '2026-10'], ['2026-10', '2026-10']]) {
    await page.goBack();
    await expect(monthPicker(page)).toHaveValue(month);
    assert.equal(await singleMonth(page), single);
  }
  await expect(page.locator('#destination')).toHaveText('accounts');
  await page.goForward();
  await expect(monthPicker(page)).toHaveValue('all');
  assert.deepEqual((await state(page)).filters, { account: 'acc_fixture_cash' });
  await page.goForward();
  await expect.poll(async () => (await state(page)).filters).toEqual({ q: '午餐' });
  assert.equal(await singleMonth(page), '2026-10');
  await button(page, '账户').click();
  await expect(monthPicker(page)).toHaveValue('2026-10');
  await page.evaluate(() => window.route.onMonthChange('2022-03'));
  await page.evaluate(() => window.route.navigate('entries', { month: 'all' }));
  await expect(monthPicker(page)).toHaveValue('all');
  assert.equal(await singleMonth(page), '2022-03');
  assert.equal(await monthPicker(page).locator('option[value="2022-03"]').count(), 1);
});

test('overview opens an unfiltered all-month summary in entries and keeps charts monthly', async t => {
  const page = await makePage(t, 390);
  const months = [];
  page.on('request', request => {
    const url = new URL(request.url());
    if (url.pathname === '/api/view' || url.pathname === '/api/summary') months.push(url.searchParams.get('month'));
  });
  await page.goto(book.origin + '/app#ledger');
  await page.evaluate(() => window.route.navigate('entries', { month: '2026-10', filters: { q: '午餐' } }));
  await button(page, '总览').tap();
  await ready(page);
  const picker = monthPicker(page);
  await expect(picker).toHaveValue('2026-10');
  assert.match(await picker.innerText(), /全部月份汇总.*流水/);
  await picker.selectOption('all');
  await expect(page.locator('#destination')).toHaveText('entries');
  assert.deepEqual(await state(page), { page: 'entries', month: 'all', filters: {} });
  assert.equal(await singleMonth(page), '2026-10');
  await page.goBack();
  await ready(page);
  await expect(picker).toHaveValue('2026-10');
  await page.goForward();
  await expect(picker).toHaveValue('all');
  assert.ok(months.length && !months.includes('all'));
});

test('checkup and review use scope for all months and restore the source month per visit', async t => {
  const page = await makePage(t);
  await page.goto(book.origin + '/app#book');
  await button(page, '上个月').click();
  await page.evaluate(() => window.route.navigate('entries', { month: 'all', filters: {} }));
  await page.evaluate(() => window.route.navigate('review', { filters: { scope: 'all', code: 'duplicate' } }));
  await expect(page.locator('#destination')).toHaveText('review');
  const picker = monthPicker(page);
  assert.equal(await picker.inputValue(), 'all');
  await expect(page.locator('.v5-picker [aria-live]')).toHaveText('全部月份');
  await expect(page.locator('.v5-asof')).toHaveCount(0);
  await expect(button(page, '上个月')).toBeDisabled();
  await expect(button(page, '下个月')).toBeDisabled();
  assert.equal(await singleMonth(page), '2026-10');
  assert.equal((await state(page)).month, '2026-10');
  await page.evaluate(() => Promise.all(document.getAnimations().map(animation => animation.finished)));
  await capture(page, 'review-all');
  await button(page, '搜索流水').click();
  await page.getByRole('searchbox').fill('晚餐');
  await page.keyboard.press('Enter');
  assert.deepEqual(await state(page), { page: 'entries', month: 'all', filters: { q: '晚餐' } });
  assert.equal(await singleMonth(page), '2026-10');
  await page.goBack();
  await expect(page.locator('#destination')).toHaveText('review');
  await expect(picker).toHaveValue('all');
  await picker.selectOption('2026-10');
  assert.deepEqual(await state(page), { page: 'review', month: '2026-10', filters: { code: 'duplicate' } });
  await picker.selectOption('all');
  assert.deepEqual((await state(page)).filters, { code: 'duplicate', scope: 'all' });
  await page.evaluate(() => window.route.navigate('checkup', { filters: { scope: 'all' } }));
  await expect(picker).toHaveValue('all');
  await picker.selectOption('2026-11');
  assert.deepEqual(await state(page), { page: 'checkup', month: '2026-11', filters: {} });
  assert.equal(await singleMonth(page), '2026-11');
  await page.goBack();
  await expect(picker).toHaveValue('all');
  assert.deepEqual(await state(page), { page: 'checkup', month: '2026-10', filters: { scope: 'all' } });
  await page.goBack();
  await expect(page.locator('#destination')).toHaveText('review');
  assert.deepEqual((await state(page)).filters, { scope: 'all', code: 'duplicate' });
  await page.goForward();
  await expect(page.locator('#destination')).toHaveText('checkup');
  await page.goForward();
  await expect(picker).toHaveValue('2026-11');
  await picker.selectOption('all');
  await page.setViewportSize({ width: 390, height: 844 });
  await capture(page, 'checkup-all');
  await page.evaluate(() => window.route.navigate('review'));
  await expect(page.locator('#destination')).toHaveText('review');
  await expect(picker).toHaveValue('all');
  await page.evaluate(() => window.route.onMonthChange('2026-11'));
  await expect(picker).toHaveValue('2026-11');
  assert.deepEqual((await state(page)).filters, {});
  await page.evaluate(() => window.route.onMonthChange('all'));
  assert.deepEqual(await state(page), { page: 'review', month: '2026-11', filters: { scope: 'all' } });
  await button(page, '账户').click();
  await expect(picker).toHaveValue('2026-11');
  assert.deepEqual((await state(page)).filters, {});
});

// Exercise paste without reading or modifying the owner's system clipboard.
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

for (const width of [1280, 390]) test('private search masks keyboard and pasted text at ' + width + 'px', async t => {
  const page = await makePage(t, width);
  const mobile = width === 390;
  const input = page.getByLabel('关键词', { exact: true });
  const dialog = page.getByRole('dialog');
  const raw = '午餐 7814.52';
  await page.goto(book.origin + '/app#book');
  await button(page, '隐藏金额').click();
  if (mobile) await button(page, '搜索流水').tap();
  else await page.keyboard.press('Control+k');
  await expect(input).toBeFocused();
  if (mobile) await paste(input, raw);
  else {
    await page.keyboard.insertText('午餐 ');
    await page.keyboard.type('7814.52');
  }
  await capture(page, 'search-masked');
  await expect(input).toHaveValue('•'.repeat(raw.length));
  assert.doesNotMatch(await dialog.ariaSnapshot(), /7814|午餐/);
  assert.doesNotMatch(await dialog.innerHTML(), /7814|午餐/);
  await expect(input).toHaveAccessibleDescription(/隐藏/);
  if (mobile) await button(page, '搜索').tap();
  else await page.keyboard.press('Enter');
  await expect(dialog).toHaveCount(0);
  assert.deepEqual(await state(page), { page: 'entries', month: '2026-11', filters: { q: raw } });
  assert.equal(page.url(), book.origin + '/app#transactions');
  assert.deepEqual(await page.evaluate(() => Object.keys(history.state)), ['llVisit']);
  assert.doesNotMatch(await page.evaluate(() => JSON.stringify(history.state)), /7814|午餐/);
  await button(page, '搜索流水').click();
  await expect(input).toHaveValue('');
  await paste(input, '999.99');
  if (mobile) await button(page, '关闭').tap();
  else await page.keyboard.press('Escape');
  await expect(dialog).toHaveCount(0);
  await expect(button(page, '搜索流水')).toBeFocused();
  await button(page, '搜索流水').click();
  await expect(input).toHaveValue('');
  await button(page, '关闭').click();
  await button(page, '显示金额').click();
  await button(page, '搜索流水').click();
  await expect(page.getByRole('searchbox')).toHaveValue(raw);
  await page.getByRole('searchbox').fill('私密 999.99');
  await page.evaluate(() => window.onPrivacyChange(true));
  await expect(input).toHaveAccessibleDescription(/隐藏/);
  assert.doesNotMatch(await dialog.ariaSnapshot(), /私密|999|7814|午餐/);
  assert.doesNotMatch(await dialog.innerHTML(), /私密|999|7814|午餐/);
  await page.keyboard.press('Enter');
  await expect(dialog).toHaveCount(0);
  assert.deepEqual((await state(page)).filters, { q: '私密 999.99' });
  await page.goBack();
  await expect.poll(async () => (await state(page)).filters).toEqual({ q: raw });
  await page.goForward();
  await expect.poll(async () => (await state(page)).filters).toEqual({ q: '私密 999.99' });
});

test('private search supports composition and editing inside masked text', async t => {
  const page = await makePage(t);
  await page.goto(book.origin + '/app#book');
  await button(page, '隐藏金额').click();
  await page.keyboard.press('/');
  const input = page.getByLabel('关键词', { exact: true });
  await expect(input).toBeFocused();
  const ime = await page.context().newCDPSession(page);
  for (const text of ['wu', 'wucan']) {
    await ime.send('Input.imeSetComposition', { text, selectionStart: text.length, selectionEnd: text.length });
    const { nodes } = await ime.send('Accessibility.getFullAXTree');
    const field = nodes.find(node => node.name?.value === '关键词' && node.role.value === 'textbox');
    assert.equal(field.value.value, '•'.repeat(text.length));
  }
  await ime.send('Input.insertText', { text: '午餐' });
  await ime.detach();
  await expect(input).toHaveValue('••');
  await page.keyboard.type(' 129.03');
  await input.evaluate(field => field.setSelectionRange(4, 6));
  await paste(input, '45');
  await page.keyboard.press('Backspace');
  await page.keyboard.type('8');
  assert.match(await input.inputValue(), /^•+$/);
  await page.keyboard.press('Enter');
  assert.deepEqual((await state(page)).filters, { q: '午餐 148.03' });
});

test('real synthetic /view + /accounts + /summary, disclosure, drills, privacy, dates and refresh', async t => {
  const page = await makePage(t);
  const calls = [];
  page.on('request', request => calls.push(new URL(request.url()).pathname));
  await page.goto(book.origin + '/app');
  await ready(page);
  await expect(page.locator('.v5-legend')).toContainText('¥741.00');
  await expect(page.locator('.v5-net')).toContainText('¥70.00');
  await expect(page.locator('.v5-net')).toContainText('-¥741.00');
  await expect(page.locator('.v5-net')).not.toContainText('109.4%');
  await expect(page.locator('.v5-flows')).toContainText('¥35.00');
  await expect(page.locator('.v5-flows')).toContainText('¥5.00');
  const { totals } = await (await page.request.get(book.origin + '/api/accounts')).json();
  const net = Math.abs(totals.net_assets).toLocaleString('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  await expect(page.locator('.v5-hero').first()).toContainText(net);
  await capture(page, 'live');
  await button(page, '本月结余').click();
  await expect(page.getByRole('dialog')).toContainText('最近流水');
  await page.getByRole('button', { name: /转账 .* 笔/ }).click();
  await expect(page.locator('#destination')).toHaveText('entries');
  assert.deepEqual((await state(page)).filters, { basis: 'transfer' });
  await page.goBack();
  await ready(page);
  await page.getByRole('slider').focus();
  await page.keyboard.press('Home');
  await page.keyboard.press('ArrowRight');
  await expect(page.getByRole('slider')).toHaveAttribute('aria-valuenow', '2');
  await page.keyboard.press('End');
  await expect(page.getByRole('slider')).toHaveAttribute('aria-valuetext', '31日 上月 ¥0.00');
  await page.keyboard.press('Enter');
  await expect(page.locator('#destination')).toHaveText('entries');
  assert.deepEqual(await state(page), { page: 'entries', month: '2026-10', filters: { basis: 'expense', day: '2026-10-31' } });
  await page.goBack();
  await ready(page);
  await page.getByRole('slider').focus();
  await page.keyboard.press('Home');
  await page.keyboard.press('ArrowRight');
  await page.keyboard.press('Enter');
  await expect(page.locator('#destination')).toHaveText('entries');
  assert.deepEqual((await state(page)).filters, { basis: 'expense', day: '2026-11-02' });
  await button(page, '上个月').click();
  assert.deepEqual(await state(page), { page: 'entries', month: '2026-10', filters: { basis: 'expense' } });
  await button(page, '总览').click();
  await ready(page);
  await expect(page.locator('.v5-limit')).toContainText('设置总预算');
  await page.locator('.v5-bars button').first().click();
  assert.deepEqual(await state(page), { page: 'entries', month: '2026-10', filters: { category: '餐饮', basis: 'expense' } });
  await page.goBack();
  await ready(page);
  await page.getByLabel('月份', { exact: true }).selectOption('2026-11');
  await expect(page.locator('.v5-legend')).toContainText('¥741.00');
  const before = calls.filter(url => url === '/api/accounts').length;
  await page.evaluate(() => window.changed());
  await expect.poll(() => calls.filter(url => url === '/api/accounts').length).toBeGreaterThan(before);
  await expect(page.locator('.v5-legend')).toContainText('¥741.00');
  await page.getByRole('slider').focus();
  await expect(page.locator('.v5-tip')).toBeVisible();
  await button(page, '隐藏金额').click();
  await expect(page.getByRole('slider')).toHaveCount(0);
  await expect(page.locator('.v5-tip')).toHaveCount(0);
  await button(page, '本月结余').click();
  assert.doesNotMatch(await page.locator('.ll-v5').innerHTML(), /¥|35\.00|741\.00|70\.00/);
  assert.doesNotMatch(await page.locator('body').ariaSnapshot(), /¥|35\.00|741\.00|70\.00/);
  await page.keyboard.press('Escape');
  await button(page, '显示金额').click();
  await ready(page);
  await page.setViewportSize({ width: 390, height: 844 });
  await expect(page.locator('.v5-legend')).toContainText('¥741.00');
  await capture(page, 'live');
  for (const [selector, target, filters] of [
    ['.v5-income', 'entries', { basis: 'income' }], ['.v5-expense', 'entries', { basis: 'expense' }],
    ['.v5-refund', 'entries', { basis: 'refund' }], ['.v5-hero', 'accounts', {}],
    ['.v5-budget', 'budget', {}], ['.v5-pending', 'review', {}],
  ]) {
    await page.locator(selector).first().click();
    await expect(page.locator('#destination')).toHaveText(target);
    assert.deepEqual(await state(page), { page: target, month: '2026-11', filters });
    await page.goBack();
    await ready(page);
  }
  const example = await (await page.request.get(book.origin + '/api/view?month=2026-11')).json();
  for (const [name, filters] of [
    [/工作结算/, { basis: 'work' }],
    [new RegExp(Object.keys(example.by_income_member)[0]), { basis: 'income', member: Object.keys(example.by_income_member)[0] }],
    [new RegExp(example.transactions.rows[0].merchant), { id: example.transactions.rows[0].id }],
    [/全部流水/, {}],
  ]) {
    await button(page, '本月结余').click();
    await page.getByRole('dialog').getByRole('button', { name }).first().click();
    await expect(page.locator('#destination')).toHaveText('entries');
    assert.deepEqual((await state(page)).filters, filters);
    await page.goBack();
    await ready(page);
  }
});

test('empty month, read retry and version mismatch never expose stale values or raw service errors', async t => {
  const page = await makePage(t);
  await page.route('**/api/view?**', route => route.fulfill({ status: 500, json: { error: 'sensitive error' } }), { times: 1 });
  await page.route('**/api/accounts', route => route.fulfill({ json: { revision: -1, totals: { net_assets: 123456789 } } }), { times: 1 });
  await page.goto(book.origin + '/app');
  await expect(page.getByRole('alert')).toContainText('无法读取');
  await button(page, '重新载入').click();
  await expect(page.getByRole('alert')).toContainText('资产负债读取失败');
  assert.doesNotMatch(await page.locator('body').innerText(), /123,456,789|sensitive/);
  await button(page, '重新载入').click();
  await ready(page);
  await expect(page.getByRole('alert')).toHaveCount(0);
  await button(page, '上个月').click();
  await button(page, '上个月').click();
  await expect(page.locator('.v5-analysis')).toContainText('本月暂无支出');
  await expect(page.getByRole('slider')).toHaveCount(0);
});

test('partial period, hidden amounts and responsive layout with eight categories', async t => {
  const page = await makePage(t);
  await page.clock.setFixedTime(new Date('2026-11-19T04:00:00Z'));
  const version = { currency: 'CNY', revision: 12, write_token: 'test-only' };
  const daily = [285, 95, 735, 220, 397, 90, 540, 1245, 330, 125, 550, 200, 350, 90, 830, 340, 500, 110, 235];
  const prior = [150, 410, 320, 75, 585, 160, 395, 819, 615, 280, 295, 590, 330, 120, 478, 740, 218, 506, 138];
  const byDay = (values, month) => Object.fromEntries(values.map((amount, i) => [month + '-' + String(i + 1).padStart(2, '0'), amount]));
  const total = values => values.reduce((a, b) => a + b, 0);
  const totals = { income: 22136, expense: total(daily), net: 22136 + 138 - total(daily), refund: 138 };
  const previous = { expense: total(prior), net: 14185 };
  const view = {
    ...version, totals, month: '2026-11', by_day: byDay(daily, '2026-11'),
    by_category: { 居家: 1652, 购物: 1423, 餐饮: 1217, 旅行: 1097, 日用: 559, 交通: 525, 娱乐: 467, 医疗: totals.expense - 6940 },
    budgets: [{ category: '本月总额', limit: 10800, remaining: 10800 - totals.expense, pct: +(totals.expense / 108).toFixed(1) }],
    issues: [{ code: 'duplicate_suspected' }, { code: 'balance_difference' }],
  };
  const comparison = {
    period: { month: view.month, end: '2026-11-19' }, previous_period: { month: '2026-10', end: '2026-10-19' },
    previous_count: prior.length, totals, previous_totals: previous, net_change_pct: +((totals.net / previous.net - 1) * 100).toFixed(1),
  };
  await page.route('**/api/view?**', route => route.fulfill({ json: route.request().url().includes('2026-10') ?
    { ...version, month: '2026-10', totals: previous, by_day: { ...byDay(prior, '2026-10'), '2026-10-20': 555555 } } : view }));
  await page.route('**/api/accounts', route => route.fulfill({ json: { ...version,
    totals: { assets: 150385.12, liabilities: 7280.46, net_assets: 143104.66 } } }));
  await page.route('**/api/summary?**', route => route.fulfill({ json: { ...version, totals, comparison } }));
  await page.goto(book.origin + '/app');
  await expect(page.locator('.v5-change')).toContainText(comparison.net_change_pct + '%');
  await expect(page.locator('.v5-net')).toContainText('¥');
  await expect(page.locator('.v5-limit')).toContainText('¥10,800.00');
  await expect(page.locator('.v5-meters')).toContainText(view.budgets[0].pct + '%');
  await expect(page.locator('.v5-pending')).toContainText('疑似重复');
  await expect(page.getByRole('slider')).toHaveAttribute('aria-valuemax', '19');
  await expect(page.locator('.v5-legend')).toContainText('上月同期');
  await expect(page.locator('.v5-legend b').last()).toHaveText('¥' + previous.expense.toLocaleString('zh-CN') + '.00');
  for (const width of [1536, 1280, 1024, 768, 390, 320]) {
    await page.setViewportSize({ width, height: width === 1536 ? 1024 : 844 });
    const [assets, cash, trend, categories, budget, review] = await Promise.all(
      ['.v5-panel', '.v5-cash', '.v5-analysis section', '.v5-analysis section + section', '.v5-budget', '.v5-pending']
        .map(selector => page.locator(selector).first().boundingBox()));
    if (width >= 1024) {
      assert.equal(assets.y, cash.y);
      assert.equal(trend.y, categories.y);
      assert.equal(budget.y, review.y);
    } else if (width <= 390) {
      assert.ok(cash.y > assets.y && trend.y > cash.y && categories.y > trend.y && budget.y > categories.y && review.y > budget.y);
    }
    await capture(page, 'overview');
  }
  await page.setViewportSize({ width: 390, height: 844 });
  await button(page, '隐藏金额').click();
  await capture(page, 'private');
  const content = await page.locator('body').ariaSnapshot();
  assert.doesNotMatch(content, /¥|143,104|555555|10,800/);
  assert.equal(await page.locator('.v5-meters i i').first().evaluate(el => el.style.width), '0%');
  assert.deepEqual(await page.locator('.v5-bars i').evaluateAll(rows => rows.map(row => row.style.width)), Array(8).fill('40%'));
});

// Measure painted characters, including amounts split across text nodes or font sizes.
async function checkLines(region, expected) {
  const rows = await region.evaluate(root => {
    const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
    const range = document.createRange();
    const chars = [];
    while (walker.nextNode()) {
      const node = walker.currentNode;
      for (let i = 0; i < node.length; i++) {
        range.setStart(node, i);
        range.setEnd(node, i + 1);
        const { left, right, top, height } = range.getBoundingClientRect();
        chars.push({ left, right, y: top + height / 2 });
      }
    }
    const box = root.getBoundingClientRect();
    return Array.from(root.textContent.matchAll(/家庭净资产|当前账面(?: · \d+ 户期初未确认)?|[+−-]?¥[\d,]+\.\d{2}/g), match => {
      const run = chars.slice(match.index, match.index + match[0].length);
      const y = run.map(c => c.y);
      return { text: match[0], spread: Math.max(...y) - Math.min(...y),
        inside: run.every(c => c.left >= box.left - 1 && c.right <= box.right + 1 && c.right > c.left) };
    });
  });
  for (const text of expected) assert.ok(rows.some(row => row.text === text), text);
  for (const row of rows) {
    assert.ok(row.spread <= 2, row.text + ' spans different lines (' + row.spread + 'px)');
    assert.ok(row.inside, row.text + ' is outside the card');
  }
  assert.ok(await region.evaluate(el => el.scrollWidth <= el.clientWidth));
}

for (const [expense, remaining, pct, amount] of [
  [987654.32, -965153.40, 4389.4, '-¥965,153.40'],
  [1234567.89, -1212066.97, 5486.7, '-¥1,212,066.97'],
  [12345678.98, -12323178.06, 54867.4, '-¥12,323,178.06'],
]) test('budget balance ' + amount + ' fits beside progress meters', async t => {
  const page = await makePage(t);
  await page.clock.setFixedTime(new Date('2026-12-19T04:00:00Z'));
  const totals = { income: 142560.92, expense, refund: 1234.56, net: 143795.48 - expense };
  await page.route('**/api/view?month=2026-12', route => route.fulfill({ json: {
    month: '2026-12', currency: 'CNY', totals, budgets: [{ category: '本月总额', limit: 22500.92, remaining, pct }],
  } }));
  await page.route('**/api/summary?month=2026-12&**', route => route.fulfill({ json: { totals } }));
  await page.goto(book.origin + '/app');
  await monthPicker(page).selectOption('2026-12');
  const budget = page.locator('.v5-budget');
  await expect(budget.locator('.v5-limit b')).toHaveText(amount);
  // Width 1041 restores the desktop font only above the compact height breakpoint.
  const widths = [320, 390, 720, 721, 768, 840, 841, 960, 961, 1024, 1039, 1040, 1041, 1042,
    1056, 1057, 1080, 1120, 1148, 1149, 1199, 1200, 1201, 1280, 1400, 1401, 1536];
  for (const [width, height] of [...widths.map(w => [w, 1024]), [1041, 760], [1041, 864], [1041, 865]]) {
    await page.setViewportSize({ width, height });
    await checkLines(budget.locator('.v5-limit'), [amount, '¥22,500.92']);
    const layout = await budget.evaluate(el => {
      const balance = el.querySelector('.v5-limit b');
      const text = document.createRange();
      text.selectNodeContents(balance);
      const limit = el.querySelector('.v5-limit').getBoundingClientRect();
      const meters = el.querySelector('.v5-meters').getBoundingClientRect();
      const track = el.querySelector('.v5-meters i').getBoundingClientRect();
      return {
        font: parseFloat(getComputedStyle(balance).fontSize), track: track.width,
        gap: innerWidth <= 720 ? meters.top - limit.bottom : meters.left - text.getBoundingClientRect().right,
        overflow: el.scrollWidth > el.clientWidth || document.documentElement.scrollWidth > innerWidth,
      };
    });
    assert.ok(layout.gap >= 8 && layout.track > 0 && layout.font >= 24 && !layout.overflow,
      width + '×' + height + ' ' + JSON.stringify(layout));
  }
  await button(page, '隐藏金额').click();
  await expect(budget.locator('.v5-limit b')).toHaveText('••••');
  assert.doesNotMatch(await budget.ariaSnapshot(), /¥|22,500/);
  await budget.press('Enter');
  await expect(page.locator('#destination')).toHaveText('budget');
  assert.equal((await state(page)).month, '2026-12');
});

for (const width of [320, 390]) test('asset caption, privacy target and signed balance at ' + width + 'px', async t => {
  const page = await makePage(t, width);
  await page.clock.setFixedTime(new Date('2026-11-19T04:00:00Z'));
  const accounts = await (await page.request.get(book.origin + '/api/accounts')).json();
  accounts.unknown_openings = Array(5).fill('fixture');
  accounts.totals = { assets: 19017.50, liabilities: 20.01, net_assets: 18997.49 };
  await page.route('**/api/accounts', route => route.fulfill({ json: accounts }));
  await page.goto(book.origin + '/app');
  await ready(page);
  const card = page.locator('.v5-summary');
  const caption = card.locator('.v5-caption');
  const note = '当前账面 · 5 户期初未确认';
  await expect(caption.locator('small')).toHaveText(note);
  for (const hidden of [false, true]) {
    await capture(page, hidden ? 'assets-private' : 'assets');
    await checkLines(card, ['家庭净资产', note, ...(hidden ? [] : ['¥18,997.49'])]);
    const [title, eye, hint] = await Promise.all(['h2', '.v5-eye', 'small'].map(s => caption.locator(s).boundingBox()));
    assert.ok(eye.width >= 36 && eye.height >= 36 && eye.x >= title.x + title.width);
    assert.equal(eye.y + eye.height / 2, title.y + title.height / 2);
    assert.ok(width === 320 ? hint.y >= eye.y + eye.height : hint.x >= eye.x + eye.width);
    await button(page, hidden ? '显示金额' : '隐藏金额').tap();
    await expect(card).toContainText(hidden ? '18,997.49' : '••••••');
  }
  accounts.unknown_openings = [];
  accounts.totals = { assets: 123456789.01, liabilities: 246913578.02, net_assets: -123456789.01 };
  const prior = await (await page.request.get(book.origin + '/api/view?month=2026-10')).json();
  prior.totals = { income: 1234567.89, expense: 1500000, refund: 123456.78, net: -141975.33 };
  prior.by_day = { '2026-10-12': prior.totals.expense };
  prior.by_category = { 其他: prior.totals.expense };
  await page.route('**/api/view?month=2026-10', route => route.fulfill({ json: prior }));
  await button(page, '上个月').tap();
  await expect(caption.locator('small')).toHaveText('当前账面');
  await expect(card).toContainText('−¥123,456,789.01');
  await capture(page, 'assets-history');
  await checkLines(card, ['家庭净资产', '当前账面', '−¥123,456,789.01', '¥246,913,578.02', '¥123,456.78']);
  assert.ok(await card.locator('.v5-figure').first().evaluate(el => parseFloat(getComputedStyle(el).fontSize) >= 24));
  await button(page, '隐藏金额').press('Enter');
  await expect(card.locator('.v5-figure')).toHaveCount(0);
  assert.doesNotMatch(await card.ariaSnapshot(), /¥|123,456|246,913/);
  await button(page, '家庭净资产').tap();
  await expect(page.locator('#destination')).toHaveText('accounts');
  assert.equal((await state(page)).month, '2026-10');
});

for (const width of [320, 390]) test('net details keep signed amounts intact at ' + width + 'px', async t => {
  const page = await makePage(t, width);
  await page.clock.setFixedTime(new Date('2026-12-19T04:00:00Z'));
  const totals = { income: 142560.92, expense: 183567.46, refund: 1234.56, net: -39771.98 };
  const rows = [['调拨', 35000.12], ['退款', totals.refund], ['家具', totals.expense], ['奖金', totals.income]]
    .map(([merchant, amount], i) => ({ id: String(i), occurred_at: '2026-12-' + (14 - i), merchant, amount }));
  await page.route('**/api/view?month=2026-12', route => route.fulfill({ json: {
    month: '2026-12', currency: 'CNY', totals, raw_income: totals.income, by_income_member: { 未标注: totals.income },
    transactions: { rows }, by_day: { '2026-12-12': totals.expense }, by_category: { 其他: totals.expense },
    transfers: { count: 1, total: 35000.12, account: { name: '银行卡' }, inflow: 0, outflow: 35000.12, net: -35000.12 },
    work: { count: 0, net: 0, inflow: 0, outflow: 0 },
  } }));
  await page.route('**/api/summary?month=2026-12&**', route => route.fulfill({ json: { totals } }));
  await page.route('**/api/accounts', route => route.fulfill({ json: {
    totals: { assets: 35000.12, liabilities: 74772.10, net_assets: totals.net }, unknown_openings: Array(5).fill('fixture'),
  } }));
  await page.goto(book.origin + '/app');
  await monthPicker(page).selectOption('2026-12');
  const cash = page.locator('.v5-cash');
  await expect(cash).toContainText('−¥39,771.98');
  await capture(page, 'expense');
  await checkLines(cash, ['−¥39,771.98', '¥142,560.92', '¥183,567.46', '¥1,234.56']);
  const details = button(page, '本月结余');
  const dialog = page.getByRole('dialog');
  await details.press('Enter');
  await expect(button(page, '关闭')).toBeFocused();
  await capture(page, 'expense-net');
  await checkLines(dialog, ['-¥35,000.12', '¥0.00', '¥142,560.92', '¥183,567.46', '¥1,234.56']);
  await page.keyboard.press('Escape');
  await expect(details).toBeFocused();
  await button(page, '隐藏金额').tap();
  await details.tap();
  await expect(dialog).toContainText('净转入 ••••');
  await capture(page, 'expense-net-private');
  assert.doesNotMatch(await dialog.innerHTML(), /¥|35,000|142,560|183,567|1,234/);
  assert.doesNotMatch(await dialog.ariaSnapshot(), /¥|35,000|142,560|183,567|1,234/);
  await button(page, '关闭').tap();
  await expect(dialog).toHaveCount(0);
});

test('mobile tap inspection, long labels, expanded categories and header refresh', async t => {
  const page = await makePage(t, 390);
  const view = await (await page.request.get(book.origin + '/api/view?month=2026-11')).json();
  const labels = ['类别名称较长的日常服务支出', '书籍', '日用', '通勤', '家居用品', '服饰', '商场', '生活服务', '快递'];
  await page.route('**/api/view?month=2026-11', route => route.fulfill({ json: { ...view,
    months: ['2022-03', ...view.months], by_category: Object.fromEntries(labels.map((label, i) => [label, 9 - i])),
  } }));
  await page.goto(book.origin + '/app');
  await expect(page.locator('.v5-legend')).toContainText('¥741.00');
  await expect(page.locator('option[value="2022-03"]')).toHaveCount(1);
  await page.getByRole('button', { name: /展开/ }).tap();
  await expect(page.locator('.v5-bars li')).toHaveCount(9);
  const bars = await page.locator('.v5-bars i').evaluateAll(rows => rows.map(row => {
    const { x, width } = row.getBoundingClientRect();
    return { x, width };
  }));
  assert.equal(bars[0].x, bars[1].x);
  assert.ok(bars[0].width > bars[1].width && bars.at(-1).width > 0);
  await capture(page, 'categories');
  await page.getByRole('slider').tap({ position: { x: 0, y: 50 } });
  await expect(page.locator('.v5-tip')).toContainText('1日 本月');
  await page.locator('.v5-tip').tap();
  await expect(page.locator('#destination')).toHaveText('entries');
  assert.equal((await state(page)).filters.day, '2026-11-01');
  await page.goBack();
  await ready(page);
  await button(page, '隐藏金额').tap();
  const request = page.waitForRequest(req => req.url().includes('/api/view?month=2026-11'));
  await button(page, '刷新账本').tap();
  await request;
  await expect(button(page, '显示金额')).toBeVisible();
  await expect(page.getByRole('slider')).toHaveCount(0);
});

test('a supplied view is reused and an earlier month from a different revision is rejected', async t => {
  const page = await makePage(t);
  const snapshot = await (await page.request.get(book.origin + '/api/view?month=2026-11')).json();
  const prior = await (await page.request.get(book.origin + '/api/view?month=2026-10')).json();
  await page.addInitScript(value => { window.testSnapshot = value; }, snapshot);
  let currentReads = 0;
  page.on('request', req => { if (req.url().includes('/api/view?month=2026-11')) currentReads++; });
  await page.route('**/api/view?month=2026-10', route => route.fulfill({
    json: { ...prior, write_token: 'stale' },
  }), { times: 1 });
  await page.goto(book.origin + '/app');
  await expect(page.getByRole('alert')).toContainText('同期对比不可用');
  await expect(page.locator('.v5-legend')).not.toContainText('741.00');
  await button(page, '重新载入').click();
  await expect(page.locator('.v5-legend')).toContainText('¥741.00');
  assert.equal(currentReads, 0);
});
