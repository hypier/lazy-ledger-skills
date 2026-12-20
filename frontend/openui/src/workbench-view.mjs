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

// The legacy merge left an empty, archived account without a merge flag.
// Keep other zero-balance accounts and show this one again if it has activity.
function mergedPlaceholder(row) {
  return row.id === 'acc_cmb_zhaozhaobao' && row.archived && row.role === 'household' &&
    row.balance === 0 && row.inflow === 0 && row.outflow === 0 && !row.confirmed && !row.opening_confirmed;
}

function balanceTotals(accounts) {
  let assets = 0, liabilities = 0;
  for (const { balance_cents: cents } of accounts) {
    if (!Number.isSafeInteger(cents)) return null;
    if (cents > 0) assets += cents;
    else liabilities -= cents;
  }
  if (!Number.isSafeInteger(assets) || !Number.isSafeInteger(liabilities)) return null;
  return { assets: major(assets), liabilities: major(liabilities), net_assets: major(assets - liabilities) };
}

function accountView(data) {
  const accounts = data.rows.filter(row => !mergedPlaceholder(row)).map(row => {
    const obs = row.confirmed;
    return { ...row, archived: !!row.archived, balance_cents: row.balance ?? row.balance_cents,
      balance: metric(row, 'balance'), observed: obs && {
      date: obs.observed_on, amount: major(obs.cents), scope_confirmed: true,
      book_balance_at_observation: major(obs.balance), book_difference: metric(obs, 'difference'),
    } };
  });
  const active = accounts.filter(a => !a.archived);
  // One account list drives both the displayed subtotal and the report queries.
  // Allocation members are independent of the account that received or paid the money.
  const household = active.filter(a => a.role === 'household');
  const memberAccountId = 'acc_family_baobao';
  const group = (id, label, rows) => ({ id, label, accounts: rows, account_ids: rows.map(a => a.id) });
  const personal = group('other', '本人账户', household.filter(a => a.id !== memberAccountId));
  const family = group('family', '家庭成员账户', household.filter(a => a.id === memberAccountId));
  const personalTotals = balanceTotals(personal.accounts);
  personal.book_total = personalTotals?.net_assets;
  const totals = data.totals;
  return {
    accounts, personal_totals: personalTotals,
    personal_unknown_openings: personal.accounts.filter(a => !a.opening_confirmed).map(a => a.id),
    account_balance_groups: [personal, family, group('work', '工作账户', active.filter(a => a.role === 'work'))],
    totals: { assets: metric(totals, 'assets'), liabilities: metric(totals, 'liabilities'),
      net_assets: major(totals.net_assets) },
    unknown_openings: active.filter(a => !a.opening_confirmed).map(a => a.id),
    unknown_count: data.unknown_count,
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
  // Explicit account history and linked originals can be outside the default scope.
  if (where.account_id || params.has('id') || params.get('all_accounts') === '1') delete where.account_ids;
  const search = (params.get('query') || '').toLowerCase();
  const basis = params.get('basis');
  const report = ['income', 'expense', 'refund', 'net', 'net_expense'].includes(basis);
  if (report) {
    where.basis = basis;
    // Budget categories include descendants. A chart slice is an exact category.
    if (basis !== 'net_expense' && (where.category || params.get('income_group'))) {
      where.exact_category = where.category || params.get('income_group');
      delete where.category;
    }
  }
  const day = params.get('day');
  if (day) {
    where.start = day;
    where.end = new Date(Date.parse(day) + 86400000).toISOString().slice(0, 10);
  }
  const local = search || (basis && !report) || ['id', 'method', 'type', 'source'].some(k => params.has(k));
  const offset = (page - 1) * size;
  const data = await read('transactions', local ? where : { ...where, offset, limit: size });
  const filtered = data.rows.filter(row => {
    if (search && ![row.id, row.merchant, row.category, row.note, row.source, ...((row.refs || []).map(r => r.ref))]
      .some(v => v?.toLowerCase().includes(search))) return false;
    for (const [key, field] of [['id','id'], ['method','channel'], ['type','kind'], ['source','source']]) {
      if (params.has(key) && row[field] !== params.get(key)) return false;
    }
    if (!basis || report) return true;
    if (basis === 'work') return !!row.work_source;
    if (basis === 'transfer') return row.kind === basis;
    return !!row.excluded_from_totals;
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

export async function workbench(params, signal) {
  const meta = await session(signal);
  const read = (name, filters) => query(name, filters, meta, signal);
  const today = new Intl.DateTimeFormat('sv-SE', { timeZone: meta.tz }).format(new Date());
  const month = params.get('month') || today.slice(0, 7);
  const dates = period(month);
  const page = params.get('screen') || (params.has('page') ? 'entries' : 'overview');
  const chart = month !== 'all' && ['overview', 'stats'].includes(page);
  const accountData = await read('accounts', {});
  const assets = accountView(accountData);
  const { accounts, account_balance_groups } = assets;
  const [personal, family] = account_balance_groups;
  const filters = { ...dates, account_ids: JSON.stringify(personal.account_ids) };
  const [summary, funds, budget, familySummary, reconcile] = await Promise.all([
    read('summary', filters),
    ['overview', 'work_funds'].includes(page) ? read('work_funds', filters) : null,
    month !== 'all' && (chart || page === 'budget') ? read('budget', filters) : null,
    page === 'accounts' && family.accounts.length
      ? read('summary', { ...dates, account_ids: JSON.stringify(family.account_ids) }) : null,
    page === 'accounts' ? read('reconcile', {}) : null,
  ]);
  const totals = mapAmounts(summary.totals);
  if (!['income','expense','refund','net'].every(k => Number.isFinite(totals[k]))) throw new Error('汇总数据不完整。');
  const observations = (reconcile?.rows || []).flatMap(scope =>
    scope.history.map(obs => ({ ...obs, scope_key: scope.scope_key ?? obs.scope_key })));
  const membership = summary.members || {};
  const by_income_member = Object.fromEntries(Object.entries(membership).map(([id, m]) => [id, major(m.income)]));
  const transactions = page === 'entries' ? await entries(params, read, filters, accountData.rows) : undefined;
  const categories = [...new Set([...Object.keys(meta.settings?.categories || {}),
    ...Object.values(summary.budgets || {}).flatMap(month => Object.keys(month).filter(Boolean))])];
  const selected = params.get('account') || params.get('account_scope');
  // A saved history link must keep its original account filter visible.
  const choices = page === 'entries' && params.get('all_accounts') !== '1'
    ? accounts.filter(a => personal.account_ids.includes(a.id) || a.id === selected) : [...accounts];
  const options = { accounts: choices, categories, sources: summary.sources || [], methods: summary.channels || [] };
  const merged = selected && accountData.rows.find(a => a.id === selected && mergedPlaceholder(a));
  if (merged) options.accounts.push({ id: merged.id, name: merged.name + '（已合并）' });
  const by_day = chart ? Object.entries(summary.daily).map(([date, { counts, totals }]) => ({
    date, counts, count: counts.income + counts.expense + counts.refund, ...mapAmounts(totals),
  })).sort((a, b) => a.date.localeCompare(b.date)) : [];
  const by_category = mapAmounts(summary.categories.expense);
  const monthly_report = { month, totals, count: summary.count, by_day, by_category,
    by_income_category: mapAmounts(summary.categories.income),
    by_category_counts: summary.category_counts.expense, by_income_category_counts: summary.category_counts.income,
    by_type: Object.keys(kinds).map(id => ({ id, label: kinds[id], count: summary.counts[id], amount: totals[id] })),
  };
  return { ...meta, screen: page, today, month, months: monthsInBook(meta, month), assets, accounts, account_balance_groups,
    family_income: metric(familySummary?.totals, 'income'),
    observations, members: membership, by_income_member, options, totals, transactions, monthly_report,
    by_day: Object.fromEntries(by_day.map(row => [row.date, row.expense])), by_category,
    work_funds: funds && fundsView(funds, accounts, filters.end), budgets: budget ? budgetView(budget) : [],
    coverage: { total: summary.count } };
}

export async function projection(name, data, signal) {
  if (name === 'accounts') return data.assets || accountView(await query('accounts', {}, data, signal));
  return { totals: data.totals };
}
