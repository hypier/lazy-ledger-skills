import { test } from 'node:test';
import assert from 'node:assert/strict';
import { transferFlow, transferPath, transferViewpoint } from '../src/v5/entries/transfer-flow.mjs';

const incoming = { kind: 'transfer', account_id: 'alipay', to_account_id: 'baobao',
  account: '支付宝', to_account: '宝宝' };
const outgoing = { kind: 'transfer', account_id: 'baobao', to_account_id: 'cmb',
  account: '宝宝', to_account: '招商银行' };
const internal = { kind: 'transfer', account_id: 'cmb', to_account_id: 'wechat',
  account: '招商银行', to_account: '微信' };

test('a filtered account marks transfers in or out of that account', () => {
  const view = transferViewpoint({ account: 'baobao' }, ['cmb', 'alipay']);
  assert.deepEqual(view, ['baobao']);
  assert.deepEqual(transferFlow(incoming, view), { side: 'in', sign: '+', label: '转入' });
  assert.deepEqual(transferFlow(outgoing, view), { side: 'out', sign: '−', label: '转出' });
});

test('personal accounts treat family transfers as in or out and same-side moves as internal', () => {
  const view = transferViewpoint({}, ['cmb', 'alipay', 'wechat']);
  assert.deepEqual(transferFlow(incoming, view), { side: 'out', sign: '−', label: '转出' });
  assert.deepEqual(transferFlow(outgoing, view), { side: 'in', sign: '+', label: '转入' });
  assert.deepEqual(transferFlow(internal, view), { side: 'internal', sign: '', label: '内部划转' });
});

test('all-accounts view keeps the path labels and leaves the amount unsigned', () => {
  const view = transferViewpoint({ all_accounts: '1' }, ['cmb']);
  assert.deepEqual(view, []);
  assert.deepEqual(transferFlow(incoming, view), { side: null, sign: '', label: '' });
  assert.deepEqual(transferPath(incoming), { from: '支付宝', to: '宝宝' });
  assert.equal(transferPath({ kind: 'expense', account: '支付宝' }), null);
});
