import { test } from 'node:test';
import assert from 'node:assert/strict';
import { workbench } from '../frontend/openui/src/workbench-api.mjs';
import { incomeForMonth, monthlyTrend, repaymentPlan } from '../frontend/openui/src/workbench-view.mjs';

function api(t, accounts = [], reads = [], settings = {}, movements) {
  const requests = [];
  t.mock.method(globalThis, 'fetch', async url => {
    const { pathname, searchParams } = new URL(url, 'http://localhost');
    if (pathname === '/api/session') return Response.json({
      book_id: 'synthetic', revision: 3, tz: 'Asia/Shanghai', settings, default_account_id: 'H',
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
      transactions: movements || { total: 1, rows: [{ id: 'A', kind: 'expense', day: '2032-11-01', cents: 1500,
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

test('separate loans from daily accounts without dropping debt or loan-funded purchases', async t => {
  const reads = [];
  const item = (id, balance, type = 'credit') => ({ id, balance, type, role: 'household', opening_confirmed: 1 });
  const rows = [
    item('bank', 10000, 'bank'), item('instalments', -1600), item('card', -2000),
    item('wallet', 1300, 'wechat'), item('cash', 700, 'alipay'), item('acc_family_baobao', 800, 'other'),
    item('loan', -400), { ...item('payLater', 0), opening_confirmed: 0 },
    { ...item('closed', -300), archived: 1 }, { ...item('business', 500), role: 'work' },
  ];
  const display = { loan_account_ids: ['loan', 'payLater', 'instalments', 'loan', 'closed', 'business', 'missing'] };
  const requests = api(t, rows, reads, { display });
  const view = await workbench(new URLSearchParams({ screen: 'accounts' }));
  assert.deepEqual(view.account_balance_groups.map(g => [g.id, g.account_ids]), [
    ['other', ['bank', 'card', 'wallet', 'cash']], ['family', ['acc_family_baobao']],
    ['loans', ['instalments', 'loan', 'payLater']], ['work', ['business']],
  ]);
  assert.equal(view.account_balance_groups[0].book_total, 100);
  assert.equal(view.account_balance_groups[2].book_total, -20);
  assert.deepEqual(view.assets.personal_totals, { assets: 120, liabilities: 40, net_assets: 80 });
  assert.deepEqual(view.assets.personal_unknown_openings, ['payLater']);
  reads.length = 0;
  const ids = ['bank', 'instalments', 'card', 'wallet', 'cash', 'loan', 'payLater'];
  for (const screen of ['overview', 'stats', 'budget', 'entries']) {
    const page = await workbench(new URLSearchParams({ screen, month: '2032-12' }));
    if (screen === 'entries') assert.deepEqual(page.options.accounts.map(a => a.id), ids);
  }
  for (const [name, scope] of reads) if (name !== 'accounts') assert.deepEqual(JSON.parse(scope), ids, name);
  await workbench(new URLSearchParams({ screen: 'entries', account: 'payLater' }));
  assert.equal(requests.at(-1).account_id, 'payLater');
  assert.equal(requests.at(-1).account_ids, undefined);
});

test('cash excludes credit balances, and only actual cash transfers repay debt in the selected month', async t => {
  const account = (id, type, balance) => ({ id, type, balance, name: id, role: 'household', opening_confirmed: 1 });
  const rows = [account('wallet', 'alipay', 10000), account('card', 'credit', -1900),
    account('loan', 'credit', -3100), account('overpaid', 'credit', 900), account('acc_family_baobao', 'other', 4000)];
  const transfer = (account_id, to_account_id, cents, kind = 'neutral') => ({
    account_id, to_account_id, kind: 'transfer', cents, allocations: [{ kind, cents }],
  });
  const transactions = [
    transfer('wallet', 'card', 550), transfer('wallet', 'loan', 400), transfer('loan', 'wallet', 610),
    transfer('loan', 'card', 900), transfer('wallet', 'loan', 700, 'return'),
    { kind: 'refund', account_id: 'card', cents: 310 }, { kind: 'expense', account_id: 'card', cents: 220 },
    transfer('acc_family_baobao', 'wallet', 1700),
  ];
  const display = { loan_account_ids: ['loan'], card_statements: [
    { account_id: 'card', issued_on: '2020-09-02', due_on: '2020-09-20', amount_cents: 2470 },
    { account_id: 'card', issued_on: '2020-10-02', due_on: '2020-10-20', amount_cents: 1220 },
  ] };
  const requests = api(t, rows, [], { display }, { rows: transactions, total: transactions.length });
  const report = await workbench(new URLSearchParams({ screen: 'stats', month: '2020-10' }));
  assert.equal(report.assets.cash_balance, 100);
  assert.equal(report.assets.personal_totals.liabilities, 50);
  assert.equal(report.assets.personal_totals.net_assets, 59);
  assert.deepEqual(report.assets.position_groups.map(g => g.account_ids), [['wallet'], ['card', 'loan', 'overpaid']]);
  assert.deepEqual(report.repayments.map(r => [r.id, r.paid, r.received, r.balance]),
    [['card', 5.5, 0, -19], ['loan', 4, 6.1, -31], ['overpaid', 0, 0, 9]]);
  assert.deepEqual(report.repayments[0].statement, { issued_on: '2020-10-02', due_on: '2020-10-20', amount: 12.2 });
  assert.equal(report.repayments[1].statement, null);
  assert.deepEqual(requests[0], { start: '2020-10-01', end: '2020-11-01', account_ids: '["card","loan","overpaid"]' });
});

test('repayment plan uses the due month, sums instalments in cents, and keeps unknowns distinct from zero', () => {
  const display = {
    loan_account_ids: ['first', 'second'],
    loan_installments: [
      { account_id: 'first', due_on: '2032-12-18', amount_cents: 101 },
      { account_id: 'first', due_on: '2032-12-28', amount_cents: 102 },
      { account_id: 'second', due_month: '2032-12', amount_cents: 335 },
      { account_id: 'first', due_on: '2033-01-12', amount_cents: 0 },
      { account_id: 'second', due_on: '2033-01-12', amount_cents: 217 },
      { account_id: 'second', due_on: '2033-02-30', amount_cents: 123 },
      { account_id: 'first', due_month: '2033-02', amount_cents: 1.2 },
      { account_id: 'second', due_month: '2033-04', amount_cents: 310 },
      { account_id: 'card', due_on: '2032-12-28', amount_cents: 999 },
    ],
    card_statements: [
      { account_id: 'card', issued_on: '2032-11-29', due_on: '2032-12-20', amount_cents: 319 },
      { account_id: 'card', issued_on: '2032-12-11', due_on: '2033-01-20', amount_cents: 1900 },
      { account_id: 'closed', issued_on: '2032-11-29', due_on: '2032-12-20', amount_cents: 999 },
    ],
  };
  const plan = repaymentPlan(['card', 'first', 'second'], display, '2032-12-10', '2032-12');
  assert.deepEqual(plan.upcoming.map(r => [r.month, r.amounts, r.total, r.complete]), [
    ['2032-12', [3.19, 2.03, 3.35], 8.57, true],
    ['2033-01', [null, 0, 2.17], 2.17, false],
    ['2033-02', [null, null, null], null, false],
    ['2033-03', [null, null, null], null, false],
    ['2033-04', [null, null, 3.1], 3.1, false],
  ]);
  assert.deepEqual(plan.selected[1].items.map(i => i.due_on), ['2032-12-18', '2032-12-28']);
  const january = repaymentPlan(['card', 'first', 'second'], display, '2032-12-11', '2033-01');
  assert.equal(january.selected[0].amount, 19);
  assert.equal(january.upcoming[1].total, 21.17);
  assert.equal(january.upcoming[1].complete, true);
});

test('replacement bills override estimates without changing payments, debt or past periods', async t => {
  const rows = ['card', 'loan'].map(id => ({ id, name: id, type: 'credit', role: 'household', balance: -500 }));
  rows.push({ id: 'bank', name: 'bank', role: 'household', type: 'bank', balance: 2000 });
  const display = {
    loan_account_ids: ['loan'],
    repayment_estimates: { as_of: '2020-11-01', items: [
      { account_id: 'card', due_month: '2020-12', amount_cents: 500 },
      { account_id: 'loan', due_month: '2020-12', amount_cents: 210 },
      { account_id: 'card', due_month: '2021-01', amount_cents: 310 },
      { account_id: 'loan', due_month: '2021-01', amount_cents: 290 },
      { account_id: 'loan', due_month: '2021-02', amount_cents: 0 },
    ] },
    card_statements: [{ account_id: 'card', issued_on: '2020-12-10', due_on: '2020-12-28', amount_cents: 400 }],
    loan_installments: [{ account_id: 'loan', due_on: '2021-01-15', amount_cents: 199 }],
  };
  const plan = repaymentPlan(['card', 'loan'], display, '2020-12-10', '2020-12');
  assert.deepEqual(plan.upcoming.map(r => [r.month, r.amounts, r.estimated, r.total, r.complete]), [
    ['2020-12', [4, 2.1], [false, true], 6.1, true],
    ['2021-01', [3.1, 1.99], [true, false], 5.09, true],
    ['2021-02', [null, 0], [false, true], 0, false],
  ]);
  assert.equal(repaymentPlan(['card'], display, '2020-10-20', '2020-12').selected[0], null);
  api(t, rows, [], { display }, { rows: [{ kind: 'transfer', account_id: 'bank', to_account_id: 'loan',
    cents: 100, allocations: [{ kind: 'neutral' }] }], total: 1 });
  const result = await workbench(new URLSearchParams({ screen: 'stats', month: '2020-12' }));
  assert.equal(result.repayment_plan.upcoming[0].month, result.today.slice(0, 7));
  assert.deepEqual(result.repayments.map(r => [r.statement, r.paid, r.balance]), [
    [{ issued_on: '2020-12-10', due_on: '2020-12-28', amount: 4 }, 0, -5],
    [{ estimated: true, amount: 2.1 }, 1, -5],
  ]);
  assert.equal(result.assets.cash_balance, 20);
  assert.equal(result.assets.personal_totals.liabilities, 10);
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

test('monthly trend requests one personal summary and sums recorded days in cents across years', async t => {
  const data = { month: '2033-02', revision: 3, assets: { personal_account_ids: ['wallet', 'loan'] } };
  const signal = new AbortController().signal;
  const daily = {
    '2033-02-01': { totals: { income: -31, expense: 0, refund: 7, net: -24 } },
    '2032-12-31': { totals: { income: 10, expense: 20, refund: 0, net: -10 } },
    '2032-03-01': { totals: { income: 0, expense: 0, refund: 0, net: 0 } },
    '2032-12-01': { totals: { income: 20, expense: 10, refund: 0, net: 10 } },
    '2033-01-19': { totals: { income: 0, expense: 0, refund: 119, net: 119 } },
  };
  const fetch = t.mock.method(globalThis, 'fetch', async () => Response.json({ revision: 3, data: { daily } }));
  const rows = await monthlyTrend(data, signal);
  assert.equal(fetch.mock.callCount(), 1);
  const [url, options] = fetch.mock.calls[0].arguments;
  const { pathname, searchParams } = new URL(url, 'http://localhost');
  assert.equal(pathname, '/api/query');
  assert.equal(options.signal, signal);
  assert.deepEqual(Object.fromEntries(searchParams), { view: 'summary', start: '2032-03-01', end: '2033-03-01',
    account_ids: '["wallet","loan"]' });
  assert.deepEqual(rows, [
    { month: '2032-03', income: 0, expense: 0, refund: 0, net: 0 },
    ...['04', '05', '06', '07', '08', '09', '10', '11'].map(m =>
      ({ month: '2032-' + m, income: null, expense: null, refund: null, net: null })),
    { month: '2032-12', income: 0.30, expense: 0.30, refund: 0, net: 0 },
    { month: '2033-01', income: 0, expense: 0, refund: 1.19, net: 1.19 },
    { month: '2033-02', income: -0.31, expense: 0, refund: 0.07, net: -0.24 },
  ]);
});

test('monthly trend stops at January 1900, preserves an empty scope and rejects stale data', async t => {
  const data = { month: '1900-01', revision: 3, assets: { personal_account_ids: [] } };
  const fetch = t.mock.method(globalThis, 'fetch', async () => Response.json({ revision: 3, data: { daily: {} } }));
  assert.deepEqual(await monthlyTrend(data), [{ month: '1900-01', income: null, expense: null, refund: null, net: null }]);
  const { searchParams } = new URL(fetch.mock.calls[0].arguments[0], 'http://localhost');
  assert.deepEqual(Object.fromEntries(searchParams), { view: 'summary', start: '1900-01-01', end: '1900-02-01', account_ids: '[]' });
  await assert.rejects(monthlyTrend({ ...data, revision: 2 }), { code: 'stale_revision' });
});

test('selecting a prior month reads its income categories and counts for the same accounts', async t => {
  const data = { month: '2033-02', revision: 3, assets: { personal_account_ids: ['wallet'] } };
  const summary = { totals: { income: 725 }, categories: { income: { salary: 750, other: -25 } },
    category_counts: { income: { salary: 2, other: 1 } } };
  const fetch = t.mock.method(globalThis, 'fetch', async () => Response.json({ revision: 3, data: summary }));
  assert.deepEqual(await incomeForMonth(data, '2032-12'), {
    month: '2032-12', totals: { income: 7.25 }, by_income_category: { salary: 7.5, other: -0.25 },
    by_income_category_counts: { salary: 2, other: 1 },
  });
  const { searchParams } = new URL(fetch.mock.calls[0].arguments[0], 'http://localhost');
  assert.deepEqual(Object.fromEntries(searchParams), { view: 'summary', start: '2032-12-01', end: '2033-01-01',
    account_ids: '["wallet"]' });
  await assert.rejects(incomeForMonth({ ...data, revision: 2 }, '2032-12'), { code: 'stale_revision' });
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
  assert.deepEqual(requests[1], { start: '2032-12-01', end: '2033-01-01', account_ids: '[]', exact_category: 'salary',
    basis: 'income', offset: '0', limit: '50' });
  await entries({ basis: 'net_expense', category: 'food', type: 'expense' });
  assert.equal(requests[2].category, 'food');
  assert.equal(requests[2].basis, 'net_expense');
  await entries({});
  assert.deepEqual(requests[3], { start: '2032-12-01', end: '2033-01-01', account_ids: '[]', offset: '0', limit: '50' });
});
