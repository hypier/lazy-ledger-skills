import { test } from 'node:test';
import assert from 'node:assert/strict';
import { formPayload, importOptions } from '../frontend/openui/src/v5/entries/fields.mjs';
import { previewRequest, confirmation, decide, write } from '../frontend/openui/src/workbench-api.mjs';

const form = fields => {
  const data = new FormData();
  for (const [name, value] of Object.entries(fields)) {
    for (const v of [value].flat()) data.append(name, v);
  }
  return data;
};
const payload = { action: 'delete', tx_id: 'T' };
const sample = { revision: 7, book_id: 'demo' };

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
