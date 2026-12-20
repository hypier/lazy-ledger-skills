import { test } from 'node:test';
import assert from 'node:assert/strict';
import { allocationLabel, configSummary, editTime, formPayload, importOptions, manualDefault, normalizeShanghaiTime, splitMode, toShanghaiDateTimeLocal } from '../frontend/openui/src/v5/entries/fields.mjs';
import { previewRequest, confirmation, decide, setWorkReceipt, write } from '../frontend/openui/src/workbench-api.mjs';

const form = fields => {
  const data = new FormData();
  for (const [name, value] of Object.entries(fields)) {
    for (const v of [value].flat()) data.append(name, v);
  }
  return data;
};
const payload = { action: 'delete', tx_id: 'T' };
const sample = { revision: 7, book_id: 'demo' };

test('cash entries support reimbursement and optional pass-through without work allocations', () => {
  const entry = fields => formPayload('record', form({ account_id: 'H', amount: '5000', ...fields })).items[0];
  assert.deepEqual(entry({ kind: 'reimbursement' }), {
    kind: 'income', amount: '5000', category: '报销收入', source: 'manual', account_id: 'H', excluded_from_totals: 0,
  });
  for (const kind of ['expense', 'income']) {
    const base = { kind, account_id: 'H', amount: '5000', source: 'manual' };
    assert.deepEqual(entry({ kind, treatment: 'cash' }), { ...base, excluded_from_totals: 0 });
    assert.deepEqual(entry({ kind, treatment: 'whole' }), { ...base, pass_through: '5000' });
    assert.deepEqual(entry({ kind, treatment: 'partial', pass_through: '3000.01' }), { ...base, pass_through: '3000.01' });
    for (const pass_through of ['', '-1', '0', '1.123', '5000', '5000.01']) {
      assert.throws(() => entry({ kind, treatment: 'partial', pass_through }));
    }
    assert.equal(allocationLabel(kind, 'neutral'), '走账');
  }
  assert.equal(allocationLabel('transfer', 'neutral'), '内部划转 / 还款本金');
});

test('simple corrections use the original amount and keep linked or deferred rows in advanced mode', () => {
  const income = { part: '1', kind: 'income', cents: 200000 };
  const neutral = { part: '2', kind: 'neutral', cents: 300000 };
  const row = { id: 'T', kind: 'income', cents: 500000, allocations: [income, neutral] };
  assert.equal(splitMode(row), 'partial');
  assert.equal(splitMode({ ...row, allocations: [income] }), 'cash');
  assert.equal(splitMode({ ...row, allocations: [neutral] }), 'whole');
  for (const change of [{ work_source: 'external' }, { original_id: 'U' }, { kind: 'transfer' },
    { allocations: [income, income] }, { allocations: [{ ...income, member_id: 'M' }] },
    { allocations: [{ ...income, parent_tx: 'P' }] },
    { kind: 'expense', allocations: [{ kind: 'expense', recognized_on: '2032-11-13' }] }]) {
    assert.equal(splitMode({ ...row, ...change }), 'advanced');
  }
  for (const [treatment, expected] of [['cash', '0'], ['whole', '5000.00'], ['partial', '30.50']]) {
    const fields = form({ tx_id: 'T', treatment, pass_through: '30.50' });
    assert.deepEqual(formPayload('split', fields, sample, row).items, [{ tx_id: 'T', pass_through: expected }]);
  }
});

test('preview, confirmation and network retry retain identity and digest', async t => {
  const preview = previewRequest(sample, payload);
  const receipt = { saved: false, conflicts: [], op_id: preview.op_id, revision: 7, result_hash: 'a'.repeat(64) };
  for (const change of [{ saved: true }, { conflicts: [{}] }, { result_hash: '' }, { op_id: 'other' }, { revision: 8 }]) {
    assert.throws(() => confirmation(preview, { ...receipt, ...change }));
  }
  const request = confirmation(preview, receipt);
  const calls = [];
  t.mock.method(globalThis, 'fetch', async (path, opts) => {
    assert.equal(path, '/api/write');
    assert.equal(opts.mode, 'same-origin');
    assert.equal(opts.redirect, 'error');
    calls.push(opts.body);
    if (calls.length === 1) throw new Error('lost');
    return Response.json({ ...receipt, saved: true, revision: 8, replayed: true });
  });
  await assert.rejects(write({ mode: 'direct' }));
  await assert.rejects(write(request));
  assert.equal((await write(request)).replayed, true);
  assert.deepEqual(calls, [JSON.stringify(request), JSON.stringify(request)]);
});

test('transfers and exact amounts, scoped observations and targeted corrections', () => {
  const tx = form({ kind: 'transfer', account_id: 'H', to_account_id: 'K', amount: '1.01', occurred_at: '2032-11-01' });
  const item = formPayload('record', tx).items[0];
  assert.deepEqual(item.allocations, [{ kind: 'neutral', cents: 101, part: '1' }]);
  assert.equal(item.date_only, true);
  tx.set('amount', '1.001');
  assert.throws(() => formPayload('record', tx));
  const scope = form({ accounts: ['K','H'], amount: '-1.09', observed_on: '2032-11-01' });
  assert.deepEqual(formPayload('reconcile', scope).items, [
    { scope_key: '["group",["H","K"]]', observed_on: '2032-11-01', cents: -109 },
  ]);
  const row = { allocations: [{ tx_id: 'T', part: '1', kind: 'pay', cents: 317, parent_tx: 'L', parent_part: '1' }] };
  const correction = form({ tx_id: 'T', part: '1', purpose: 'pay', share: '3.17', parent_tx: 'L',
    parent_part: '2', evidence: 'synthetic', excluded_from_totals: '1' });
  const change = formPayload('settle', correction, sample, row).items[0];
  assert.equal(change.tx_id, 'T');
  assert.equal(change.evidence, 'synthetic');
  assert.equal(change.previous_allocations[0].parent_part, '1');
  assert.equal(change.allocations[0].parent_part, '2');
  assert.ok(!('tx_id' in change.allocations[0]) && !('tx_id' in change.previous_allocations[0]));
});

test('only the selected import row changes and issuer is explicitly supplied', () => {
  const source = { action: 'import', file_hash: 'b'.repeat(64), controls: {}, items: [
    { row: 8, source_type: 'bank', source_cancelled: true }, { row: 9, source_type: 'bank' },
  ] };
  const conflict = { row: 9, candidates: ['A', 'B'] };
  for (const decision of ['A', 'distinct', 'skip']) {
    const next = decide(source, conflict, decision);
    assert.deepEqual(next.items[0], source.items[0]);
    assert.deepEqual(next.controls, {});
    assert.equal(next.file_hash, source.file_hash);
    assert.equal(next.items[1].source_type, 'bank');
    assert.notDeepEqual(next.items[1], source.items[1]);
  }
  assert.throws(() => decide(source, { candidates: ['A'] }, 'A'));
  assert.deepEqual(importOptions(form({ accounts: '' })), {});
  assert.deepEqual(importOptions(form({ issuer: 'demo', accounts: 'card=H' })), { issuer: 'demo', accounts: { card: 'H' } });
});

test('decisions use the original unsaved batch id while a new preview gets a fresh one', () => {
  const batch = { action: 'import', items: [{ row: 2 }, { row: 3 }, { row: 4 }] };
  const first = previewRequest(sample, batch);
  const id = 'tx_' + first.op_id;
  const distinct = decide(batch, { code: 'likely_duplicate', row: 3, candidates: [id] }, 'distinct');
  const next = previewRequest(sample, distinct, first.op_id);
  assert.equal(next.op_id, first.op_id);
  const linked = decide(distinct, { code: 'likely_duplicate', row: 4, candidates: [id] }, id);
  const ready = previewRequest(sample, linked, next.op_id);
  assert.equal(ready.op_id, first.op_id);
  assert.deepEqual(ready.items, [{ row: 2 }, { row: 3, distinct_from: [id] }, { row: 4, link_to: id }]);
  assert.ok(ready.dry_run && !('result_hash' in ready) && !('confirm' in ready));
  assert.notEqual(previewRequest(sample, batch).op_id, first.op_id);
});

test('undo cannot resolve a duplicate and edit only supports marking the candidates distinct', () => {
  const conflict = { row: 1, code: 'likely_duplicate', candidates: ['A'] };
  const edit = { action: 'edit', items: [{ tx_id: 'T', amount: '10.00' }] };
  assert.throws(() => decide({ action: 'undo', target_op_id: 'U' }, conflict, 'distinct'));
  assert.throws(() => decide(edit, conflict, 'A'));
  assert.deepEqual(decide(edit, conflict, 'distinct').items[0].distinct_from, ['A']);
});

test('repayment account is a per-row explicit decision and cannot overwrite either side', () => {
  const accounts = [{ id: 'H' }, { id: 'K' }, { id: 'old', archived: 1 }];
  const payment = { row: 9, kind: 'transfer', to_account_id: 'K', amount: '500.00', source_type: 'income' };
  const other = { row: 8, kind: 'transfer', account_id: 'H', amount: '35.00', source_type: 'expense' };
  const batch = { action: 'import', controls: { count: 2 }, file_hash: 'a'.repeat(64), items: [other, payment] };
  const conflict = { code: 'route_mismatch', row: 9 };
  const resolve = (source, id) => decide(source, conflict, { accountId: id }, accounts);
  const next = resolve(batch, 'H');
  assert.deepEqual(next, { ...batch, items: [other, { ...payment, account_id: 'H' }] });
  assert.ok(!('account_id' in payment));
  const ready = decide(next, { ...conflict, row: 8 }, { accountId: 'K' }, accounts);
  assert.deepEqual(ready.items, [{ ...other, to_account_id: 'K' }, { ...payment, account_id: 'H' }]);
  for (const id of ['old', 'K', 'unknown', '']) assert.throws(() => resolve(batch, id));
  assert.throws(() => resolve(next, 'H'));
  assert.throws(() => resolve({ ...batch, action: 'record' }, 'H'));
  assert.throws(() => resolve({ ...batch, items: [{ row: 9, kind: 'transfer' }] }, 'H'));
  assert.throws(() => resolve({ ...batch, items: [{ ...payment, kind: 'income' }] }, 'H'));
});

test('work receipts keep the original rows, locked household route and other decisions through a re-preview', () => {
  const accounts = ['H', 'B'].map(id => ({ id, role: 'household' }));
  const incoming = { row: 4, source_type: 'income', kind: 'income', amount: '9.23', work_receipt_eligible: true };
  const transfer = { ...incoming, row: 7, kind: 'transfer', to_account_id: 'H' };
  const batch = { action: 'import', items: [incoming, transfer], controls: { count: 2 } };
  const work = { source: '工行工作款', earned: '6.00', account_id: 'B', member_id: 'M' };
  const first = setWorkReceipt(batch, 4, work, accounts);
  const held = { source: work.source, earned: '0.00', account_id: 'H' };
  const both = setWorkReceipt(first, 7, held, accounts);
  assert.deepEqual(both.items, [{ ...incoming, work_receipt: work }, { ...transfer, work_receipt: held }]);
  const conflict = { code: 'likely_duplicate', row: 7, candidates: ['T'] };
  for (const choice of ['distinct', 'T']) {
    const marked = decide(both, conflict, choice);
    assert.deepEqual(marked.items[1].work_receipt, held);
    assert.deepEqual(setWorkReceipt(marked, 7, null, accounts), first);
  }
  assert.deepEqual(decide(both, conflict, 'skip').items[1], { ...transfer, skip: true });
  assert.throws(() => setWorkReceipt(batch, 7, work, accounts));
  assert.throws(() => decide(both, { code: 'route_mismatch', row: 7 }, { accountId: 'B' }, accounts));
  for (const change of [{ skip: true }, { work_receipt_eligible: false }, { account_id: 'B' }])
    assert.throws(() => setWorkReceipt({ ...batch, items: [{ ...transfer, ...change }] }, 7, held, accounts));
});

test('manual row decisions and plain edits keep allocation and evidence actions separate', () => {
  const original = { action: 'record', items: [{ amount: '1.00' }, { amount: '2.00' }] };
  const updated = decide(original, { row: 2, candidates: ['payment'] }, 'distinct');
  assert.deepEqual(updated.items, [original.items[0], { amount: '2.00', distinct_from: ['payment'] }]);
  const fields = form({ tx_id: 'T', amount: '3.17', kind: 'expense', account_id: 'H',
    note: 'corrected', ref: '0001', namespace: 'credit/test', part: 'main', purpose: 'expense', share: '3.17' });
  const row = { id: 'T', cents: 317, kind: 'expense', account_id: 'H', note: 'old' };
  assert.deepEqual(formPayload('edit', fields, sample, row).items, [{ tx_id: 'T', note: 'corrected' }]);
  assert.deepEqual(formPayload('link', form({ tx_id: 'T', ref: '0001', namespace: 'credit/test' })).items,
    [{ tx_id: 'T', refs: [{ ref: '0001', namespace: 'credit/test' }] }]);
});

test('a member correction preserves deferred recognition by part, including reordered shares', () => {
  const row = { allocations: [
    { part: 'A', kind: 'expense', cents: 799, recognized_on: '2033-01-02' },
    { part: 'B', kind: 'expense', cents: 125, recognized_on: null },
  ] };
  const split = form({ tx_id: 'T', part: ['B', 'A'], purpose: ['expense', 'expense'],
    share: ['1.25','7.99'], member_id: ['', 'M'], excluded_from_totals: '0' });
  const parts = () => formPayload('split', split, sample, row).items[0].allocations;
  assert.deepEqual(parts(), [
    { part: 'B', kind: 'expense', cents: 125 },
    { part: 'A', kind: 'expense', cents: 799, member_id: 'M', recognized_on: '2033-01-02' },
  ]);
  split.append('recognized_on', '2033-02-01');
  split.append('recognized_on', '');
  assert.equal(parts()[0].recognized_on, '2033-02-01');
  assert.equal(parts()[1].recognized_on, null);
});

test('edits clear only explicitly emptied fields and distinguish missing fields', () => {
  const row = { id: 'T', account_id: 'H', merchant: 'Shop', note: 'old', day_order: 3, channel: 'card' };
  const edit = form({ tx_id: 'T', account_id: '', note: '', day_order: '', channel: 'cash', category: '' });
  assert.deepEqual(formPayload('edit', edit, sample, row).items, [
    { tx_id: 'T', account_id: null, note: null, day_order: null, channel: 'cash' },
  ]);
});

test('showing the exact book time does not rewrite it, including DST folds and microseconds', () => {
  const data = { tz: 'America/New_York' };
  const row = { id: 'T', occurred_at: '2024-11-03', precision: 6, at_us: Date.parse('2024-11-03T06:30:41Z') * 1000 + 123 };
  const text = '2024-11-03T01:30:41.000123-05:00';
  assert.equal(editTime(row, data.tz), text);
  const edit = form({ tx_id: 'T', occurred_at: text, note: 'changed' });
  assert.deepEqual(formPayload('edit', edit, data, row).items, [{ tx_id: 'T', note: 'changed' }]);
  edit.set('occurred_at', '2024-11-03');
  assert.deepEqual(formPayload('edit', edit, data, row).items, [
    { tx_id: 'T', note: 'changed', occurred_at: '2024-11-03', date_only: true },
  ]);
  assert.equal(editTime({ at_us: -1, precision: 6 }, 'Asia/Shanghai'), '1970-01-01T07:59:59.999999+08:00');
  assert.equal(editTime({ at_us: 0, precision: -1 }, 'Asia/Kathmandu'), '1970-01-01T05:30+05:30');
  assert.equal(editTime({ at_us: 0, precision: 0 }, 'UTC'), '1970-01-01T00:00:00+00:00');
  assert.equal(editTime({ at_us: null, precision: -2, day: '2032-11-03' }, 'UTC'), '2032-11-03');
});

test('a confirmed household default is offered only for ordinary manual income and spending', () => {
  const data = { default_account_id: 'H', accounts: [
    { id: 'H', role: 'household', archived: 0 }, { id: 'K', role: 'household', archived: 1 }, { id: 'W', role: 'work' },
  ] };
  for (const kind of ['income', 'expense']) assert.equal(manualDefault(data, kind), 'H');
  for (const kind of ['transfer', 'refund']) assert.equal(manualDefault(data, kind), '');
  for (const id of ['K', 'W', 'absent', null]) assert.equal(manualDefault({ ...data, default_account_id: id }, 'income'), '');
  assert.equal(manualDefault({ ...data, screen: 'work_funds' }, 'income'), '');
  assert.equal(manualDefault(data, 'expense', 'work-order'), '');
  const blank = form({ kind: 'expense', amount: '1', account_id: '' });
  assert.equal(formPayload('record', blank, data).items[0].account_id, null);
});

test('configuration changes show both sides of a budget undo in currency units', () => {
  const template = { month: '', category: '', cents: 20000 };
  assert.deepEqual(configSummary({ table: 'budgets', key: ['', ''], before: template, after: null }),
    { title: '预算 · 每月模板 · 总支出', before: '200.00 元', after: '未设置' });
  const month = { month: '2032-11', category: '餐饮', cents: 530 };
  assert.deepEqual(configSummary({ table: 'budgets', key: ['2032-11', '餐饮'], before: month, after: { ...month, cents: 0 } }),
    { title: '预算 · 2032-11 · 餐饮', before: '5.30 元', after: '0.00 元' });
});

test('datetime-local fields convert cleanly using Asia/Shanghai (+08:00) and preserve untouched rows', () => {
  assert.equal(normalizeShanghaiTime('2026-12-20T15:30'), '2026-12-20T15:30:00+08:00');
  assert.equal(normalizeShanghaiTime('2026-12-20T15:30:45'), '2026-12-20T15:30:45+08:00');
  assert.equal(normalizeShanghaiTime('2026-12-20T15:30:00+09:00'), '2026-12-20T15:30:00+09:00');
  assert.equal(toShanghaiDateTimeLocal({ at_us: 0, precision: 0 }), '1970-01-01T08:00');
  assert.equal(toShanghaiDateTimeLocal({ at_us: 45_000_000, precision: 0 }), '1970-01-01T08:00:45');
  assert.equal(toShanghaiDateTimeLocal({ at_us: null, day: '2032-11-03' }), '2032-11-03T00:00');

  const recorded = formPayload('record', form({
    kind: 'expense', amount: '12.50', account_id: 'H', occurred_at: '2026-12-20T15:30',
  })).items[0];
  assert.equal(recorded.occurred_at, '2026-12-20T15:30:00+08:00');
  assert.equal(recorded.date_only, false);

  const existing = { id: 'T', cents: 1250, kind: 'expense', account_id: 'H', at_us: null, day: '2026-12-20' };
  const untouched = formPayload('edit', form({
    tx_id: 'T', amount: '12.50', kind: 'expense', account_id: 'H',
    occurred_at: '2026-12-20T00:00', occurred_at_original: '2026-12-20T00:00', note: 'hi',
  }), sample, existing).items[0];
  assert.deepEqual(untouched, { tx_id: 'T', note: 'hi' });

  const retimed = formPayload('edit', form({
    tx_id: 'T', amount: '12.50', kind: 'expense', account_id: 'H',
    occurred_at: '2026-12-20T18:15', occurred_at_original: '2026-12-20T00:00',
  }), sample, existing).items[0];
  assert.equal(retimed.occurred_at, '2026-12-20T18:15:00+08:00');
  assert.equal(retimed.date_only, false);
});
