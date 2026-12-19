// Translate C's integer-cent projections to the existing v5 display props.
// No derived account balances, matching, allocation effects or settlement checks here.
import { session, query } from './workbench-api.mjs';

const major = n => n == null ? null : n / 100;
const mapAmounts = data => Object.fromEntries(Object.entries(data || {}).map(([k, v]) => [k, major(v)]));
const kinds = { income: '收入', expense: '支出', refund: '退款', transfer: '转账' };
const metric = (data, name) => major(data?.[name] ?? data?.[name + '_cents']);
const period = month => {
  if (month === 'all') return {};
  const [year, index] = month.split('-').map(Number);
  return { start: month + '-01', end: new Date(Date.UTC(year, index, 1)).toISOString().slice(0, 10) };
};

function accountView(data) {
  const accounts = data.rows.map(row => {
    const obs = row.confirmed;
    return { ...row, balance: metric(row, 'balance'), observed: obs && {
      date: obs.observed_on, amount: major(obs.cents), scope_confirmed: true,
      book_balance_at_observation: major(obs.balance), book_difference: metric(obs, 'difference'),
    } };
  });
  const totals = data.totals;
  return {
    accounts, account_balance_groups: ['household', 'work'].map(role => ({
      id: role === 'work' ? 'work' : 'other', label: role === 'work' ? '工作账户' : '主账户',
      account_ids: accounts.filter(a => a.role === role).map(a => a.id),
    })),
    totals: { assets: metric(totals, 'assets'), liabilities: metric(totals, 'liabilities'),
      net_assets: major(totals.net_assets) },
    unknown_openings: accounts.filter(a => !a.opening_confirmed).map(a => a.id),
  };
}

function fundsView(data, accounts, end) {
  const members = data.by_income_member || {};
  return {
    as_of: end ? new Date(Date.parse(end) - 86400000).toISOString().slice(0, 10) : '全期',
    pending: major(data.totals.custody_open),
    available: major(data.owned), household_balance: metric(data, 'household_balance'),
    income: metric(data, 'income'), work_accounts: accounts.filter(a => a.role === 'work'),
    by_income_member: Object.entries(members).map(([member_id, n]) => ({ member_id, amount: major(n) })),
    custody: data.rows.map(item => ({
      ...item, incoming_id: item.tx_id, split_id: item.part, amount: major(item.cents),
      settled: major(item.settled), pending: major(item.custody_open),
      settlements: item.links.map(s => ({ ...s, outgoing_id: s.tx_id,
        occurred_at: s.day, amount: major(s.cents) })),
    })),
  };
}

function budgetView(data) {
  return data.rows.map(b => {
    const spent = major(b.spent);
    const limit = major(b.limit);
    const remaining = metric(b, 'remaining');
    return { ...b, limit_cents: b.limit, id: JSON.stringify([b.month, b.category]), spent, limit, remaining,
      pct: limit && spent != null ? Math.round(spent / limit * 1000) / 10 : null, over: remaining < 0 };
  });
}

function transaction(row, accounts) {
  const name = id => accounts.find(a => a.id === id)?.name || id;
  return { ...row, type: row.kind, amount: major(row.cents), occurred_at: row.occurred_at || row.day,
    account: name(row.account_id), to_account: name(row.to_account_id), method: row.channel,
    sources: row.refs?.map(r => ({ label: r.namespace, ref: r.ref })) };
}

async function entries(params, read, filters, accounts) {
  const page = Number(params.get('page') || 1);
  const size = 50;
  const keys = { account: 'account_id', account_scope: 'account_id', member: 'member_id', category: 'category' };
  const where = { ...filters };
  for (const [name, key] of Object.entries(keys)) if (params.get(name)) where[key] = params.get(name);
  const search = (params.get('query') || '').toLowerCase();
  const basis = params.get('basis');
  const local = search || basis || ['day', 'id', 'method', 'type', 'source', 'income_group'].some(k => params.has(k));
  const offset = (page - 1) * size;
  const data = await read('transactions', local ? where : { ...where, offset, limit: size });
  const filtered = data.rows.filter(row => {
    if (search && ![row.id, row.merchant, row.category, row.note, row.source, ...((row.refs || []).map(r => r.ref))]
      .some(v => v?.toLowerCase().includes(search))) return false;
    for (const [key, field] of [['day','day'], ['id','id'], ['method','channel'], ['type','kind'],
      ['source','source'], ['income_group','category']]) {
      if (params.has(key) && row[field] !== params.get(key)) return false;
    }
    if (!basis) return true;
    if (basis === 'work') return !!row.work_source;
    if (basis === 'transfer') return row.kind === basis;
    const kinds = { income: ['income', 'earned', 'deduct'], expense: ['expense'], refund: ['refund'],
      net_expense: ['expense', 'refund'] }[basis];
    return kinds ? row.allocations?.some(a => kinds.includes(a.kind)) : !!row.excluded_from_totals;
  });
  const total = local ? filtered.length : data.total;
  return { page, total, pages: Math.max(1, Math.ceil(total / size)),
    rows: (local ? filtered.slice(offset, offset + size) : filtered).map(t => transaction(t, accounts)) };
}

function monthsInBook(meta, month) {
  const months = new Set([month]);
  const first = meta.first_day?.slice(0, 7);
  let current = meta.last_day?.slice(0, 7);
  while (current && current >= first) {
    months.add(current);
    const previous = new Date(Date.parse(current + '-01') - 86400000);
    current = previous.toISOString().slice(0, 7);
  }
  return [...months].sort().reverse();
}

// The summary is by interval. Ask C for each displayed day so dated losses,
// splits and refunds keep the same recognition rules as the monthly totals.
async function daily(read, filters) {
  const days = [];
  for (let start = filters.start; start < filters.end;) {
    const end = new Date(Date.parse(start) + 86400000).toISOString().slice(0, 10);
    days.push({ start, end });
    start = end;
  }
  const results = [];
  async function next() {
    while (days.length) {
      const range = days.shift();
      const row = await read('summary', range);
      if (row.count) results.push({ date: range.start, count: row.count, counts: row.counts, ...mapAmounts(row.totals) });
    }
  }
  await Promise.all([next(), next(), next()]);
  return results.sort((a, b) => a.date.localeCompare(b.date));
}

export async function workbench(params, signal) {
  const meta = await session(signal);
  const read = (name, filters) => query(name, filters, meta, signal);
  const today = new Intl.DateTimeFormat('sv-SE', { timeZone: meta.tz }).format(new Date());
  const month = params.get('month') || today.slice(0, 7);
  const filters = period(month);
  const page = params.get('screen') || (params.has('page') ? 'entries' : 'overview');
  const chart = month !== 'all' && ['overview', 'stats'].includes(page);
  const [summary, accountData, funds, budget, members, reconcile] = await Promise.all([
    read('summary', filters), read('accounts', {}),
    ['overview', 'accounts', 'work_funds'].includes(page) ? read('work_funds', filters) : null,
    month !== 'all' && (chart || page === 'budget') ? read('budget', filters) : null,
    page === 'stats' ? read('members', filters) : null,
    page === 'accounts' ? read('reconcile', {}) : null,
  ]);
  const totals = mapAmounts(summary.totals);
  if (!['income','expense','refund','net'].every(k => Number.isFinite(totals[k]))) throw new Error('汇总数据不完整。');
  const observations = (reconcile?.rows || []).flatMap(scope =>
    scope.history.map(obs => ({ ...obs, scope_key: scope.scope_key ?? obs.scope_key })));
  const assets = accountView(accountData);
  const { accounts, account_balance_groups } = assets;
  const membership = summary.members || Object.fromEntries((members?.rows || []).map(
    m => [m.member_id, m.totals || m]));
  const by_income_member = Object.fromEntries(Object.entries(membership).map(([id, m]) => [id, major(m.income)]));
  const transactions = page === 'entries' ? await entries(params, read, filters, accounts) : undefined;
  const categories = [...new Set([...Object.keys(meta.settings?.categories || {}),
    ...Object.values(summary.budgets || {}).flatMap(month => Object.keys(month).filter(Boolean))])];
  const options = { accounts, categories, sources: summary.sources || [], methods: summary.channels || [] };
  const by_day = chart && summary.count > 0 ? await daily(read, filters) : [];
  const by_category = mapAmounts(summary.budgets?.[month]);
  delete by_category[''];
  const monthly_report = { month, totals, count: summary.count, by_day, by_category,
    by_income_category: {}, by_category_counts: {}, by_income_category_counts: {},
    by_type: Object.keys(kinds).map(id => ({ id, label: kinds[id], count: summary.counts[id], amount: totals[id] })),
  };
  return { ...meta, today, month, months: monthsInBook(meta, month), assets, accounts, account_balance_groups,
    observations, members: membership, by_income_member, options, totals, transactions, monthly_report,
    by_day: Object.fromEntries(by_day.map(row => [row.date, row.expense])), by_category,
    work_funds: funds && fundsView(funds, accounts, filters.end), budgets: budget ? budgetView(budget) : [],
    coverage: { total: summary.count } };
}

export async function projection(name, data, signal) {
  if (name === 'accounts') return data.assets || accountView(await query('accounts', {}, data, signal));
  return { totals: data.totals };
}
