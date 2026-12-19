import { test } from 'node:test';
import assert from 'node:assert/strict';
import { workbench } from '../frontend/openui/src/workbench-api.mjs';

function api(t) {
  const requests = [];
  t.mock.method(globalThis, 'fetch', async url => {
    const { pathname, searchParams } = new URL(url, 'http://localhost');
    if (pathname === '/api/session') return Response.json({
      book_id: 'synthetic', revision: 3, tz: 'Asia/Shanghai', settings: {}, default_account_id: 'H',
    });
    const { view, ...params } = Object.fromEntries(searchParams);
    if (view === 'transactions') requests.push(params);
    const period = params.start === '2032-12-01' && params.end === '2033-01-01';
    const data = ({
      accounts: { rows: [], totals: {}, unknown_count: 2 },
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
      budget: { rows: [] }, members: { rows: [] },
    })[view];
    return Response.json({ revision: 3, data });
  });
  return requests;
}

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
  assert.deepEqual(requests[0], { start: '2032-12-02', end: '2032-12-03', exact_category: 'meal',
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
  assert.deepEqual(requests[3], { start: '2032-12-01', end: '2033-01-01', offset: '0', limit: '50' });
});
