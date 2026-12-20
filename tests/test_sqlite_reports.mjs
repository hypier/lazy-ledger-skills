import { test } from 'node:test';
import assert from 'node:assert/strict';
import { workbench } from '../frontend/openui/src/workbench-api.mjs';

function api(t, accounts = [], reads = []) {
  const requests = [];
  t.mock.method(globalThis, 'fetch', async url => {
    const { pathname, searchParams } = new URL(url, 'http://localhost');
    if (pathname === '/api/session') return Response.json({
      book_id: 'synthetic', revision: 3, tz: 'Asia/Shanghai', settings: {}, default_account_id: 'H',
    });
    const { view, ...params } = Object.fromEntries(searchParams);
    reads.push([view, params.account_ids]);
    if (view === 'transactions') requests.push(params);
    const period = params.start === '2032-12-01' && params.end === '2033-01-01';
    const data = ({
      accounts: { rows: accounts, totals: { net_assets: 1250 }, unknown_count: 2 },
      summary: {
        daily: { '2032-12-02': { counts: { expense: 1, income: 1, refund: 0 },
          totals: { expense: 1000, income: 2500, refund: 0, net: 1500 } } },
        count: period ? 2 : 0, counts: {}, totals: { expense: 1000, income: 2500, refund: 0, net: 1500 },
        budgets: { '2032-12': { '': 1000, meal: 1000, food: 1000 } },
        categories: { expense: { meal: 1000 }, income: { salary: 2500 } },
        category_counts: { expense: { meal: 1 }, income: { salary: 1 } },
      },
      transactions: { total: 1, rows: [{ id: 'A', kind: 'expense', day: '2032-11-01', cents: 1500,
        report_days: ['2032-12-02'], report_cents: 1000, allocations: [{ kind: 'expense' }] }] },
      budget: { rows: [] }, work_funds: { rows: [], totals: {} },
    })[view];
    return Response.json({ revision: 3, data });
  });
  return requests;
}

test('personal and family accounts stay separate from work, archives and the empty merged account', async t => {
  const merged = { id: 'acc_cmb_zhaozhaobao', role: 'household', archived: 1, balance: 0, inflow: 0, outflow: 0 };
  const member = { id: 'acc_family_baobao', role: 'household', archived: 0, balance: 800 };
  const card = { id: 'card', role: 'household', type: 'credit', archived: 0, balance: -20 };
  const reads = [];
  const requests = api(t, [merged, { ...merged, id: 'retired', balance: 440 }, { ...merged, id: 'work', role: 'work' },
    member, { id: 'wallet', role: 'household', archived: 0, balance: 30 }, card,
    { id: 'business', role: 'work', archived: 0, balance: 200 }], reads);
  const view = await workbench(new URLSearchParams({ screen: 'accounts' }));
  assert.deepEqual(view.account_balance_groups.map(g => [g.label, g.account_ids]), [
    ['本人账户', ['wallet', 'card']], ['家庭成员账户', [member.id]], ['工作账户', ['business']],
  ]);
  assert.deepEqual(view.accounts.filter(a => a.archived).map(a => a.id), ['retired', 'work']);
  assert.deepEqual(view.assets.unknown_openings, [member.id, 'wallet', 'card', 'business']);
  assert.equal(view.account_balance_groups[0].book_total, 0.10);
  assert.deepEqual(view.assets.personal_totals, { assets: 0.30, liabilities: 0.20, net_assets: 0.10 });
  assert.deepEqual(view.assets.personal_unknown_openings, ['wallet', 'card']);
  assert.equal(view.assets.totals.net_assets, 12.5);
  assert.equal(view.family_income, 25);
  assert.ok(reads.some(([name, ids]) => name === 'summary' && ids === JSON.stringify([member.id])));
  reads.length = 0;
  for (const screen of ['overview', 'stats', 'budget', 'entries']) {
    await workbench(new URLSearchParams({ screen, month: '2032-12' }));
  }
  for (const [name, ids] of reads) {
    if (name !== 'accounts') assert.equal(ids, '["wallet","card"]', name);
  }
  await workbench(new URLSearchParams({ page: 1, account: member.id }));
  assert.equal(requests.at(-1).account_id, member.id);
  assert.equal(requests.at(-1).account_ids, undefined);
  assert.ok(!view.options.accounts.some(a => a.id === merged.id));
  merged.inflow = merged.outflow = 100;
  member.archived = 1;
  card.balance = -30;
  const history = await workbench(new URLSearchParams({ screen: 'accounts' }));
  assert.equal(history.account_balance_groups[0].book_total, 0);
  assert.ok(history.accounts.some(a => a.id === merged.id));
  assert.ok(!history.account_balance_groups.some(g => g.account_ids.includes(member.id)));
});

test('reports use direct categories and preserve missing-account coverage', async t => {
  api(t);
  const result = await workbench(new URLSearchParams({ screen: 'stats', month: '2032-12' }));
  assert.deepEqual(result.by_category, { meal: 10 });
  assert.deepEqual(result.monthly_report.by_income_category, { salary: 25 });
  assert.deepEqual(result.monthly_report.by_category_counts, { meal: 1 });
  assert.deepEqual(result.monthly_report.by_income_category_counts, { salary: 1 });
  assert.equal(result.assets.unknown_count, 2);
  assert.deepEqual(result.monthly_report.by_day, [{ date: '2032-12-02', count: 2,
    counts: { expense: 1, income: 1, refund: 0 }, expense: 10, income: 25, refund: 0, net: 15 }]);
});

test('day and category drilldowns use the report date while edits still see the original cash row', async t => {
  const requests = api(t);
  const entries = filters => workbench(new URLSearchParams({ month: '2032-12', page: 1, ...filters }));
  const { transactions } = await entries({ basis: 'expense', day: '2032-12-02', category: 'meal' });
  assert.deepEqual(requests[0], { start: '2032-12-02', end: '2032-12-03', account_ids: '[]', exact_category: 'meal',
    basis: 'expense', offset: '0', limit: '50' });
  assert.equal(transactions.total, 1);
  assert.equal(transactions.rows[0].report_cents, 1000);
  assert.equal(transactions.rows[0].amount, 15);
  assert.equal(transactions.rows[0].day, '2032-11-01');
  await entries({ basis: 'income', income_group: 'salary' });
  assert.equal(requests[1].exact_category, 'salary');
  await entries({ basis: 'net_expense', category: 'food', type: 'expense' });
  assert.equal(requests[2].category, 'food');
  assert.equal(requests[2].basis, 'net_expense');
  await entries({});
  assert.deepEqual(requests[3], { start: '2032-12-01', end: '2033-01-01', account_ids: '[]', offset: '0', limit: '50' });
});
