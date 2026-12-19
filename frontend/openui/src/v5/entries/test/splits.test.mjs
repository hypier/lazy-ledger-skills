import assert from 'node:assert/strict';
import { test } from 'node:test';
import { expect } from '@playwright/test';
import { button, capture, dialog, field, setup, table } from './fixture.mjs';

const incoming = {
  id: 'tx-in', occurred_at: '2026-11-13T10:15:27+08:00', type: 'transfer', category: '转账',
  amount: 50000, account_id: 'work', account: '工行工作卡', to_account_id: 'home', to_account: '家庭卡',
  sources: [{ label: '银行单据', ref: 'ICBC-50000-A' }],
};
const parts = [
  { id: 'earn', kind: 'income', amount: 30000 },
  { id: 'hold', kind: 'custody', amount: 20000 },
];
const guards = revision => ({ revision, write_token: 'v' + revision });

// Synthetic service contract. The frozen server supplies only the isolated test host.
async function fixture(t, width = 1280, row = incoming) {
  const { page, ledger, origin, open, writes } = await setup(t, width, true);
  const untouched = await ledger();
  const previews = [];
  const state = {
    ...guards(7), rows: [structuredClone(row)], currency: 'CNY',
    options: { accounts: [
      { id: 'work', name: '工行工作卡', role: 'work' }, { id: 'home', name: '家庭卡' },
      { id: 'other', name: '另一工作卡' },
    ], categories: ['转账'] },
    work_funds: { as_of: '2026-11-30', by_income_member: [{ member_id: null, amount: 30000 }], custody: [] },
  };
  await page.route(origin + '/api/view?**', route => {
    const query = new URL(route.request().url()).searchParams;
    const rows = state.rows.filter(item => !query.has('id') || item.id === query.get('id'));
    return route.fulfill({ json: { ...state, month: query.get('month'), transactions: {
      rows, total: rows.length, page: 1, pages: 1,
    } } });
  });
  await page.exposeFunction('previewSplits', (edit, body) => {
    previews.push({ edit, body });
    const item = edit.kind === 'edit' ? body : body.items[0];
    const result = edit.kind === 'edit' ? { ...edit.row, splits: item.splits } :
      { ...item, account_id: item.account, to_account_id: item.to_account, occurred_at: item.date };
    return { ...guards(state.revision), rows: [result], ...state.preview };
  });
  await open();
  await expect(table(page).locator('tbody tr')).toHaveCount(1);
  assert.deepEqual(await ledger(), untouched);
  return { page, panel: dialog(page), previews, state, writes, origin };
}

async function transfer(panel, account = 'work') {
  await field(panel, '日期').fill('2026-11-13');
  await field(panel, '性质').selectOption('transfer');
  await field(panel, '账户').selectOption(account);
  await field(panel, '转入账户').selectOption('home');
  await field(panel, '金额').fill('50000');
}

async function addSplits(panel) {
  await button(panel, '添加所得').click();
  await field(panel, '第 1 项金额').fill('30000');
  await button(panel, '添加代管').click();
  await field(panel, '第 2 项金额').fill('20000');
}

const clickTwice = target => target.evaluate(node => { node.click(); node.click(); });

test('an existing transfer can gain splits without changing its source, timestamp or account IDs', async t => {
  const { page, panel, writes, previews, origin } = await fixture(t);
  await button(table(page), '编辑').click();
  await addSplits(panel);
  await field(panel, '第 1 项成员').fill('宝宝');
  await field(panel, '第 1 项成员').fill('   ');
  await button(panel, '预览拆分').click();
  await expect(panel).toContainText('工作所得 · 未分配');
  await expect(panel).toContainText('ICBC-50000-A');
  assert.deepEqual(previews[0].edit, { kind: 'edit', row: incoming });
  const { splits } = previews[0].body;
  assert.deepEqual(splits, parts.map((part, index) => ({ ...part, amount: String(part.amount), id: splits[index].id })));
  await page.route(origin + '/api/transactions/tx-in', route => {
    assert.equal(route.request().method(), 'PATCH');
    return route.fulfill({ json: { saved: true, revision: 8, operation_id: route.request().postDataJSON().operation_id,
      updated: { ...incoming, splits } } });
  });
  await button(panel, '确认拆分').click();
  await expect(panel).toContainText('流水已更新');
  await expect(panel).toContainText('ICBC-50000-A');
  assert.deepEqual(writes, [{ expected_revision: 7, context_token: 'v7', operation_id: writes[0].operation_id, splits }]);
});

test('linked expense and household-to-work transfer retain their allocations during a note edit', async t => {
  const custody_settlements = [{ incoming_id: 'tx-in', split_id: 'hold', amount: 8000 }];
  for (const type of ['expense', 'transfer']) {
    const row = { id: 'tx-out', type, custody_settlements, account: '家庭卡', account_id: 'home', amount: 8000,
      occurred_at: '2026-11-22T13:00:00+08:00', ...(type === 'transfer' ? { to_account: '工行工作卡', to_account_id: 'work' } : {}) };
    const { page, panel, origin, writes } = await fixture(t, 390, row);
    await button(table(page), '编辑').click();
    await expect(button(panel, '添加所得')).toHaveCount(0);
    await expect(panel).toContainText('关联分项 hold');
    await field(panel, '备注').fill('第一笔转出');
    await page.route(origin + '/api/transactions/tx-out', route => {
      const { operation_id, note } = route.request().postDataJSON();
      return route.fulfill({ json: { operation_id, saved: true, revision: 8, updated: { ...row, note } } });
    });
    await button(panel, '确认修改').click();
    await expect(panel).toContainText('流水已更新');
    await expect(panel).toContainText('关联分项 hold');
    assert.deepEqual(writes, [{ note: '第一笔转出', expected_revision: 7, context_token: 'v7', operation_id: writes[0].operation_id }]);
  }
});

test('private mode removes the long transfer, member and draft from the editor and preview', async t => {
  const { page, panel, writes } = await fixture(t, 320);
  const toggle = () => button(page, '隐私').evaluate(node => node.click());
  const hidden = async () => {
    await toggle();
    await expect(panel).toContainText('金额已隐藏');
    const sensitive = /¥|123456789|123,456,789|宝宝|20,000|20000/;
    assert.doesNotMatch(await panel.innerHTML(), sensitive);
    assert.doesNotMatch(await panel.ariaSnapshot(), sensitive);
    await toggle();
  };
  await button(page, '记一笔').click();
  await transfer(panel);
  await field(panel, '金额').fill('123456789.99');
  await addSplits(panel);
  await field(panel, '第 1 项金额').fill('123436789.99');
  await field(panel, '第 1 项成员').fill('宝宝');
  await hidden();
  await expect(field(panel, '第 1 项成员')).toHaveValue('宝宝');
  await button(panel, '预览拆分').click();
  await expect(panel).toContainText('¥123,456,789.99');
  await expect(panel).toContainText('¥123,436,789.99');
  await capture(page, 'split-long-preview');
  assert.ok(await panel.locator('.ve-value').evaluateAll(nodes => nodes.every(node =>
    getComputedStyle(node).whiteSpace === 'nowrap' && node.scrollWidth <= node.clientWidth + 1)));
  await hidden();
  await button(panel, '返回修改').click();
  await button(panel, '取消拆分').click();
  await expect(field(panel, '金额')).toHaveValue('123456789.99');
  await expect(field(panel, '第 1 项金额')).toHaveCount(0);
  assert.equal(writes.length, 0);
});

test('split guard keeps an ambiguous total and parts out of text batches, preserves evidence and role boundaries', async t => {
  const { page, panel, writes, previews } = await fixture(t);
  await button(page, '记一笔').click();
  const phrase = '工作卡转入家庭卡 50000，工作所得 30000，走账代管 20000';
  await field(panel, '一句话记账').fill(phrase);
  await expect(panel.getByRole('alert')).toContainText('待确认');
  await expect(button(panel, '预览流水')).toHaveCount(0);
  await button(panel, '切换到表单').click();
  await expect(panel).toContainText(phrase);
  await transfer(panel, 'other');
  await expect(button(panel, '添加所得')).toHaveCount(0);
  await field(panel, '账户').selectOption('work');
  await addSplits(panel);
  await button(panel, '预览拆分').click();
  await expect(panel).toHaveAccessibleName('拆分预览');
  assert.equal(previews[0].body.original, phrase);
  await button(panel, '取消').click();
  assert.equal(writes.length, 0);

  await button(page, '记一笔').click();
  await transfer(panel, 'other');
  await expect(button(panel, '保存流水')).toBeEnabled();
  await expect(button(panel, '添加所得')).toHaveCount(0);
  await button(panel, '取消').click();
  await button(table(page), '编辑').click();
  await expect(field(panel, '第 1 项金额')).toHaveCount(0);
  await expect(button(panel, '确认修改')).toBeDisabled();
});

test('one transfer, exact cents and unassigned income, stable replay and targeted undo', async t => {
  const { page, panel, writes, previews, state, origin } = await fixture(t, 390);
  await button(page, '记一笔').click();
  await transfer(panel);
  await addSplits(panel);
  const preview = button(panel, '预览拆分');
  await expect(field(panel, '第 1 项成员')).toHaveValue('');
  await expect(field(panel, '第 2 项成员')).toHaveCount(0);
  const amount = field(panel, '第 2 项金额');
  for (const value of ['', '0', '-1', '2e4', '19999.999']) {
    await amount.fill(value);
    await expect(preview).toBeDisabled();
  }
  await amount.fill('19999.99');
  await expect(panel).toContainText('还差 ¥0.01');
  await expect(preview).toBeDisabled();
  await amount.fill('20000.01');
  await expect(panel).toContainText('超出 ¥0.01');
  await expect(preview).toBeDisabled();
  await field(panel, '第 1 项金额').fill('29999.99');
  await expect(preview).toBeEnabled();
  await field(panel, '第 1 项金额').fill('30000');
  await amount.fill('20000');
  await capture(page, 'split-form');
  await clickTwice(preview);
  await expect(panel).toContainText('工作所得 · 未分配');
  await expect(panel).toContainText('¥50,000.00');
  await capture(page, 'split-preview');
  assert.equal(previews.length, 1);
  assert.equal(writes.length, 0);
  const { body, edit } = previews[0];
  assert.equal(edit.kind, 'new');
  const splits = body.items[0].splits;
  assert.ok(splits.every(part => part.id) && splits[0].id !== splits[1].id);
  assert.deepEqual(body, { items: [{
    type: 'transfer', account: 'work', to_account: 'home', amount: '50000', date: '2026-11-13',
    splits: [{ kind: 'income', amount: '30000', id: splits[0].id }, { kind: 'custody', amount: '20000', id: splits[1].id }],
  }], expected_revision: 7, context_token: 'v7' });
  await page.route(origin + '/api/record', route => {
    const { operation_id } = route.request().postDataJSON();
    Object.assign(state, guards(8));
    return route.fulfill({ json: { operation_id, revision: 8, count: 1, replayed: writes.length > 1,
      added: [{ ...incoming, splits: writes.length === 1 ? [] : splits }] } });
  });
  await clickTwice(button(panel, '确认拆分'));
  await expect(panel.getByRole('alert')).toContainText('未能核实操作回执');
  assert.equal(writes.length, 1);
  await button(panel, '确认拆分').click();
  await expect(panel).toContainText('没有重复保存');
  assert.ok(writes[0].operation_id);
  assert.deepEqual(writes[0], { ...body, operation_id: writes[0].operation_id });
  assert.deepEqual(writes[1], writes[0]);
  assert.equal(await page.evaluate(() => window.receipts.length), 1);
  await button(panel, '撤销本次操作').click();
  await expect(panel).toContainText('走账代管');
  await button(panel, '取消').click();
  assert.equal(writes.length, 2);
  await button(panel, '撤销本次操作').click();
  await page.route(origin + '/api/undo', route => {
    const { operation_id, target_operation_id } = route.request().postDataJSON();
    return route.fulfill({ json: { operation_id, target_operation_id, revision: 9, saved: true } });
  });
  await clickTwice(button(panel, '确认撤销'));
  await expect(panel).toContainText('本次操作已撤销');
  assert.equal(writes.length, 3);
  assert.deepEqual(writes[2], { apply: true, operation_id: writes[2].operation_id,
    target_operation_id: writes[0].operation_id, expected_revision: 8, context_token: 'v8' });
  assert.notEqual(writes[2].operation_id, writes[0].operation_id);
});

test('editing a source row sends only splits, verifies service preview and renews guards after concurrent changes', async t => {
  const { page, panel, writes, previews, state, origin } = await fixture(t, 1280, { ...incoming, splits: parts, member: '旧归属' });
  await button(table(page), '编辑').click();
  for (const label of ['日期', '金额', '性质', '账户', '转入账户']) await expect(field(panel, label)).toBeDisabled();
  await expect(field(panel, '第 1 项成员')).toHaveValue('');
  await field(panel, '第 1 项成员').fill('本人');
  await field(panel, '第 1 项金额').fill('20000');
  await button(panel, '添加所得').click();
  await field(panel, '第 3 项金额').fill('10000');
  await field(panel, '第 3 项成员').fill('宝宝');
  await capture(page, 'split-form');
  const preview = button(panel, '预览拆分');
  for (const response of [
    { rows: [incoming, incoming] }, { rows: [{ ...incoming, splits: parts }] }, { needs_confirmation: true }, { ready: false },
  ]) {
    state.preview = response;
    await preview.click();
    await expect(panel.getByRole('alert')).toContainText('待确认');
    await expect(button(panel, '确认拆分')).toHaveCount(0);
  }
  state.preview = null;
  await preview.click();
  await expect(panel).toContainText('工作所得 · 宝宝');
  await capture(page, 'split-preview');
  await button(panel, '返回修改').click();
  await preview.click();
  await expect(button(panel, '确认拆分')).toBeEnabled();
  assert.deepEqual(previews.at(-1), previews.at(-2));
  assert.equal(writes.length, 0);
  const splits = previews.at(-1).body.splits;
  assert.deepEqual(splits, [
    { id: 'earn', kind: 'income', amount: '20000', member_id: '本人' },
    { id: 'hold', kind: 'custody', amount: '20000' },
    { id: splits[2].id, kind: 'income', amount: '10000', member_id: '宝宝' },
  ]);
  await page.route(origin + '/api/transactions/tx-in', route => {
    if (writes.length === 1) {
      Object.assign(state, guards(9));
      state.rows[0].splits[0].member_id = '其他成员';
      return route.fulfill({ status: 409, json: { error: 'stale_revision' } });
    }
    const { operation_id } = route.request().postDataJSON();
    return route.fulfill({ json: { operation_id, saved: true, revision: 10, updated: { ...incoming, splits } } });
  });
  await button(panel, '确认拆分').click();
  await button(panel, '保留草稿，重新核对').click();
  await expect(panel).toContainText('工作所得 · 其他成员');
  await expect(preview).toBeDisabled();
  await button(panel, '保留我的拆分').click();
  await expect(field(panel, '第 3 项成员')).toHaveValue('宝宝');
  await preview.click();
  await button(panel, '确认拆分').click();
  await expect(panel).toContainText('流水已更新');
  assert.equal(writes.length, 2);
  assert.deepEqual(writes[0], { splits, expected_revision: 7, context_token: 'v7', operation_id: writes[0].operation_id });
  assert.deepEqual(writes[1], { splits, expected_revision: 9, context_token: 'v9', operation_id: writes[1].operation_id });
  assert.notEqual(writes[0].operation_id, writes[1].operation_id);
});

test('split duplicate override is explicit, stale previews are discarded and invalid links do not imply success', async t => {
  const { page, panel, writes, state, origin } = await fixture(t);
  await button(page, '记一笔').click();
  await transfer(panel);
  await addSplits(panel);
  state.preview = { write_token: 'stale' };
  await button(panel, '预览拆分').click();
  await expect(button(panel, '确认拆分')).toHaveCount(0);
  state.preview = null;
  await button(panel, '保留草稿，重新核对').click();
  await button(panel, '预览拆分').click();
  await page.route(origin + '/api/record', route => route.fulfill({ status: 409, json: writes.length === 1 ?
    { error: 'likely_duplicate', candidates: [incoming] } : { error: 'linked_transaction' } }));
  await button(panel, '确认拆分').click();
  await expect(panel).toContainText('发现相似流水');
  await button(panel, '确实是另一笔').click();
  await expect(panel).toContainText('请先核对关联流水');
  assert.equal(writes.length, 2);
  assert.equal(writes[0].allow_duplicate, undefined);
  assert.deepEqual(writes[1], { ...writes[0], operation_id: writes[1].operation_id, allow_duplicate: true });
  assert.notEqual(writes[0].operation_id, writes[1].operation_id);
  assert.deepEqual(await page.evaluate(() => window.receipts), []);
});

test('single row retains source, as-of custody, dated outgoing links, privacy and unbroken amounts', async t => {
  const { page, panel, writes, state } = await fixture(t, 1280, { ...incoming, splits: parts, member: '旧归属', income_effect: 30000 });
  const settlements = [
    { outgoing_id: 'tx-out-a', occurred_at: '2026-11-22', amount: 8000 },
    { outgoing_id: 'tx-out-b', occurred_at: '2026-12-03', amount: 12000 },
  ];
  const hold = { incoming_id: 'tx-in', split_id: 'hold', amount: 20000, settled: 8000, pending: 12000, settlements: settlements.slice(0, 1) };
  state.work_funds.custody.push(hold);
  const refresh = async () => {
    const response = page.waitForResponse(res => res.url().includes('/api/view?'));
    await button(page, '刷新').click();
    await response;
    await expect(button(page, '刷新')).toBeEnabled();
  };
  await refresh();
  const rows = table(page).locator('tbody tr');
  await table(page).locator('summary').click();
  await expect(rows).toHaveCount(1);
  await expect(rows).toContainText('银行单据 · ICBC-50000-A');
  await expect(rows).toContainText('工作所得 · 未分配');
  await expect(rows).toContainText('计入收入 ¥30,000.00');
  await expect(rows).not.toContainText('旧归属');
  await expect(rows).toContainText('待转¥12,000.00');
  await expect(rows).not.toContainText('2026-12-03');
  await button(table(page), '编辑').click();
  await expect(button(panel, '移除第 2 项')).toBeDisabled();
  await button(panel, '取消').click();
  state.work_funds.as_of = '2026-12-31';
  Object.assign(hold, { settled: 20000, pending: 0, settlements });
  state.rows[0].splits = [
    { ...parts[0], amount: 20000, member_id: '本人' },
    { ...parts[0], id: 'earn-2', amount: 10000, member_id: '宝宝' },
    parts[1],
  ];
  await refresh();
  await expect(rows).toContainText('待转¥0.00');
  await expect(rows).toContainText('转出 2026-12-03');
  for (const width of [1280, 390, 320]) {
    await page.setViewportSize({ width, height: width < 600 ? 844 : 940 });
    await capture(page, 'split-links');
  }
  await button(page, '隐私').click();
  const leak = /宝宝|¥|50000|20,000|30,000|12,000|8,000|tx-out/;
  assert.doesNotMatch(await table(page).innerHTML(), leak);
  assert.doesNotMatch(await table(page).ariaSnapshot(), leak);
  await capture(page, 'split-hidden');
  await button(page, '隐私').click();
  Object.assign(state.rows[0], { amount: 123456789.99, income_effect: 123436789.99,
    splits: [{ ...parts[0], amount: 123436789.99 }, parts[1]] });
  await refresh();
  await expect(rows).toContainText('¥123,436,789.99');
  for (const width of [320, 390, 760, 761, 820, 980, 1024, 1280]) {
    await page.setViewportSize({ width, height: width < 600 ? 844 : 940 });
    await capture(page, 'split-long');
    assert.ok(await rows.locator('.ve-number strong, .ve-value').evaluateAll(nodes => nodes.every(node => {
      const range = document.createRange();
      range.selectNodeContents(node);
      const rect = range.getBoundingClientRect();
      const cell = node.closest('tr').getBoundingClientRect();
      return range.getClientRects().length === 1 && rect.left >= cell.left && rect.right <= cell.right;
    })));
  }
  state.rows.push({ id: 'tx-out-b', type: 'expense', category: '其他', account: '家庭卡', amount: 12000, occurred_at: '2026-12-03',
    custody_settlements: [{ incoming_id: 'tx-in', split_id: 'hold', amount: 12000 }] });
  await button(rows, '转出 2026-12-03 · tx-out-b').click();
  await expect(rows).toContainText('含代管转出');
  await rows.locator('summary').click();
  await button(rows, '代管转出 · 查看原单 · tx-in').click();
  await expect(rows).toContainText('2 项用途');
  assert.deepEqual(writes, []);
});
