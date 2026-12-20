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

function accountView(data, display) {
  const accounts = data.rows.filter(row => !mergedPlaceholder(row)).map(row => {
    const obs = row.confirmed;
    return { ...row, archived: !!row.archived, balance_cents: row.balance ?? row.balance_cents,
      balance: metric(row, 'balance'), observed: obs && {
      date: obs.observed_on, amount: major(obs.cents), scope_confirmed: true,
      book_balance_at_observation: major(obs.balance), book_difference: metric(obs, 'difference'),
    } };
  });
  const active = accounts.filter(a => !a.archived);
  // Display grouping must not remove loans from personal totals or report queries.
  const household = active.filter(a => a.role === 'household');
  const memberAccountId = 'acc_family_baobao';
  const group = (id, label, rows) => ({ id, label, accounts: rows, account_ids: rows.map(a => a.id) });
  const personal = household.filter(a => a.id !== memberAccountId);
  const loanIds = new Set(Array.isArray(display?.loan_account_ids) ? display.loan_account_ids : []);
  const loans = personal.filter(a => loanIds.has(a.id));
  const daily = group('other', loans.length ? '本人日常账户' : '本人账户', personal.filter(a => !loanIds.has(a.id)));
  const family = group('family', '家庭成员账户', household.filter(a => a.id === memberAccountId));
  const groups = [daily, family];
  daily.book_total = balanceTotals(daily.accounts)?.net_assets;
  if (loans.length) groups.push({ ...group('loans', '借贷项目', loans), book_total: balanceTotals(loans)?.net_assets });
  groups.push(group('work', '工作账户', active.filter(a => a.role === 'work')));
  // A credit card is a daily payment option, but its credit is never cash.
  const credit = a => loanIds.has(a.id) || ['credit', 'credit_card'].includes(a.type);
  const liquid = a => !credit(a) && ['bank', 'alipay', 'wechat', 'cash'].includes(a.type);
  const cash = group('cash', '现金账户', personal.filter(liquid));
  const debts = group('debt', '信用卡及借款', personal.filter(credit));
  cash.book_total = balanceTotals(cash.accounts)?.net_assets;
  debts.book_total = balanceTotals(debts.accounts)?.net_assets;
  const positions = [cash, debts];
  const rest = personal.filter(a => !credit(a) && !liquid(a));
  if (rest.length) positions.push(group('other', '其他本人账户', rest));
  const totals = data.totals;
  return {
    accounts, personal_totals: balanceTotals(personal), personal_account_ids: personal.map(a => a.id),
    personal_unknown_openings: personal.filter(a => !a.opening_confirmed).map(a => a.id),
    account_balance_groups: groups, position_groups: positions, cash_balance: cash.book_total,
    totals: { assets: metric(totals, 'assets'), liabilities: metric(totals, 'liabilities'),
      net_assets: major(totals.net_assets) },
    unknown_openings: active.filter(a => !a.opening_confirmed).map(a => a.id),
    unknown_count: data.unknown_count,
  };
}

const validDay = day => typeof day === 'string' && /^\d{4}-\d{2}-\d{2}$/.test(day) &&
  Number.isFinite(Date.parse(day)) && new Date(day).toISOString().slice(0, 10) === day;

// Use the same category projection for selected and earlier months.
function incomeBreakdown(summary) {
  return {
    by_income_category: mapAmounts(summary.categories.income),
    by_income_category_counts: summary.category_counts.income,
  };
}

export async function incomeForMonth(data, month, signal) {
  const summary = await query('summary', {
    ...period(month), account_ids: JSON.stringify(data.assets.personal_account_ids),
  }, data, signal);
  return { month, totals: mapAmounts(summary.totals), ...incomeBreakdown(summary) };
}

export async function monthlyTrend(data, signal) {
  if (!validDay(data.month + '-01') || data.month < '1900-01') throw new Error('请选择有效月份。');
  const [year, index] = data.month.split('-').map(Number);
  const months = new Map();
  for (let i = 0; i < 12; i++) {
    const month = new Date(Date.UTC(year, index - 12 + i, 1)).toISOString().slice(0, 7);
    if (month >= '1900-01') months.set(month, { income: null, expense: null, refund: null, net: null });
  }
  const { daily } = await query('summary', {
    start: months.keys().next().value + '-01', end: period(data.month).end,
    account_ids: JSON.stringify(data.assets.personal_account_ids),
  }, data, signal);
  // Only contributing days appear in daily. A recorded month may still sum to zero.
  for (const [day, { totals }] of Object.entries(daily)) {
    const row = months.get(day.slice(0, 7));
    if (!row) continue;
    for (const key of Object.keys(row)) {
      const cents = totals[key];
      if (!Number.isSafeInteger(cents)) throw new Error('每日汇总数据不完整。');
      row[key] = (row[key] ?? 0) + cents;
      if (!Number.isSafeInteger(row[key])) throw new Error('月度合计超出范围。');
    }
  }
  return Array.from(months, ([month, totals]) => ({ month, ...mapAmounts(totals) }));
}

// Plan amounts are original amounts due. A transfer in the same month does not
// identify which statement was settled. Keep actual transfers independent.
export function repaymentPlan(ids, display, today, selectedMonth) {
  const list = value => Array.isArray(value) ? value : [];
  const loans = new Set(list(display?.loan_account_ids));
  const estimates = display?.repayment_estimates;
  const asOf = validDay(estimates?.as_of) && estimates.as_of <= today ? estimates.as_of : null;
  const byMonth = new Map();
  function add(item, source) {
    if (!ids.includes(item?.account_id) || !Number.isSafeInteger(item.amount_cents) || item.amount_cents < 0) return;
    const { account_id: id, issued_on, due_on, due_month } = item;
    const estimated = source === 'estimate';
    if (source === 'card' && (loans.has(id) || !validDay(issued_on) || issued_on > today ||
        !validDay(due_on) || issued_on > due_on)) return;
    if (source === 'loan' && !loans.has(id)) return;
    if (due_on != null && !validDay(due_on)) return;
    const month = due_on?.slice(0, 7) ?? due_month;
    if (typeof month !== 'string' || !validDay(month + '-01') || (due_month != null && due_month !== month)) return;
    if (!byMonth.has(month)) byMonth.set(month, new Map());
    const entries = byMonth.get(month);
    // Confirmed bills and instalments are added first and replace the entire
    // estimate for that account and month, even for a zero balance statement.
    if (estimated && entries.has(id)) return;
    const group = entries.get(id) || { cents: 0, items: [], estimated };
    group.cents += item.amount_cents;
    if (!Number.isSafeInteger(group.cents)) throw new Error('应还合计超出范围。');
    group.items.push({ ...(source === 'card' && { issued_on }), ...(due_on && { due_on }),
      amount: major(item.amount_cents), ...(estimated && { estimated: true }) });
    entries.set(id, group);
  }
  for (const item of list(display?.card_statements)) add(item, 'card');
  for (const item of list(display?.loan_installments)) add(item, 'loan');
  if (asOf) for (const item of list(estimates.items)) add(item, 'estimate');

  const selected = ids.map(id => {
    const group = byMonth.get(selectedMonth)?.get(id);
    if (!group) return null;
    return group.items.length === 1 ? group.items[0] : { amount: major(group.cents), items: group.items };
  });
  const first = today.slice(0, 7);
  const months = new Set([...byMonth.keys()].filter(m => m >= first));
  // Include the next three calendar months even without any recorded activity.
  const last = [...months].sort().at(-1);
  let month = first;
  for (let i = 0; i < 3 || (i < 12 && month <= last); i++) {
    months.add(month);
    month = period(month).end.slice(0, 7);
  }
  const upcoming = [...months].sort().map(month => {
    const groups = ids.map(id => byMonth.get(month)?.get(id));
    const known = groups.filter(Boolean);
    const cents = known.reduce((sum, g) => sum + g.cents, 0);
    if (!Number.isSafeInteger(cents)) throw new Error('应还合计超出范围。');
    return { month, amounts: groups.map(g => major(g?.cents)), estimated: groups.map(g => !!g?.estimated),
      total: known.length ? major(cents) : null, complete: known.length === ids.length };
  });
  return { selected, upcoming, asOf };
}

async function repaymentView(read, assets, dates, tomorrow, selected) {
  const [cash, debts] = assets.position_groups;
  if (!debts.accounts.length) return [];
  const flows = new Map(debts.account_ids.map(id => [id, { paid: 0, received: 0 }]));
  if (dates.start < tomorrow) {
    const movements = await read('transactions', { start: dates.start, end: dates.end < tomorrow ? dates.end : tomorrow,
      account_ids: JSON.stringify(debts.account_ids) });
    if (movements.rows.length !== movements.total) throw new Error('还款流水不完整。');
    for (const tx of movements.rows) {
      if (tx.kind !== 'transfer' || tx.allocations.length !== 1 || tx.allocations[0].kind !== 'neutral') continue;
      const from = flows.get(tx.account_id);
      const to = flows.get(tx.to_account_id);
      if (to && cash.account_ids.includes(tx.account_id)) to.paid += tx.cents;
      if (from && cash.account_ids.includes(tx.to_account_id)) from.received += tx.cents;
    }
  }
  return debts.accounts.map(({ id, name, balance }, index) => {
    const { paid, received } = flows.get(id);
    if (!Number.isSafeInteger(paid) || !Number.isSafeInteger(received)) throw new Error('还款合计超出范围。');
    return { id, name, balance, paid: major(paid), received: major(received), statement: selected[index] };
  });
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
  const tomorrow = new Date(Date.parse(today) + 86400000).toISOString().slice(0, 10);
  const accountData = await read('accounts', { end: tomorrow });
  const assets = accountView(accountData, meta.settings?.display);
  const { accounts, account_balance_groups, personal_account_ids } = assets;
  const family = account_balance_groups.find(group => group.id === 'family');
  const filters = { ...dates, account_ids: JSON.stringify(personal_account_ids) };
  const debts = assets.position_groups[1].account_ids;
  const plan = page === 'stats' && chart && debts.length
    ? repaymentPlan(debts, meta.settings?.display, today, month) : null;
  const [summary, funds, budget, familySummary, reconcile, repayments] = await Promise.all([
    read('summary', filters),
    ['overview', 'work_funds'].includes(page) ? read('work_funds', filters) : null,
    month !== 'all' && (chart || page === 'budget') ? read('budget', filters) : null,
    page === 'accounts' && family.accounts.length
      ? read('summary', { ...dates, account_ids: JSON.stringify(family.account_ids) }) : null,
    page === 'accounts' ? read('reconcile', {}) : null,
    plan ? repaymentView(read, assets, dates, tomorrow, plan.selected) : [],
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
    ? accounts.filter(a => personal_account_ids.includes(a.id) || a.id === selected) : [...accounts];
  const options = { accounts: choices, categories, sources: summary.sources || [], methods: summary.channels || [] };
  const merged = selected && accountData.rows.find(a => a.id === selected && mergedPlaceholder(a));
  if (merged) options.accounts.push({ id: merged.id, name: merged.name + '（已合并）' });
  const by_day = chart ? Object.entries(summary.daily).map(([date, { counts, totals }]) => ({
    date, counts, count: counts.income + counts.expense + counts.refund, ...mapAmounts(totals),
  })).sort((a, b) => a.date.localeCompare(b.date)) : [];
  const by_category = mapAmounts(summary.categories.expense);
  const monthly_report = { month, totals, count: summary.count, by_day, by_category,
    ...incomeBreakdown(summary), by_category_counts: summary.category_counts.expense,
    by_refund_category: mapAmounts(summary.categories.refund),
    by_refund_category_counts: summary.category_counts.refund ?? {},
    by_type: Object.keys(kinds).map(id => ({ id, label: kinds[id], count: summary.counts[id], amount: totals[id] })),
  };
  return { ...meta, screen: page, today, month, months: monthsInBook(meta, month), assets, accounts, account_balance_groups,
    family_income: metric(familySummary?.totals, 'income'),
    observations, members: membership, by_income_member, options, totals, transactions, monthly_report, repayments,
    repayment_plan: plan && { upcoming: plan.upcoming, asOf: plan.asOf },
    by_day: Object.fromEntries(by_day.map(row => [row.date, row.expense])), by_category,
    work_funds: funds && fundsView(funds, accounts, filters.end), budgets: budget ? budgetView(budget) : [],
    coverage: { total: summary.count } };
}

export function shiftMonth(month, delta) {
  const [year, index] = month.split('-').map(Number);
  return new Date(Date.UTC(year, index - 1 + delta, 1)).toISOString().slice(0, 7);
}

export function normalizeCategoryParents(raw) {
  const source = typeof raw === 'string' ? JSON.parse(raw) : raw;
  const parents = {};
  if (!source || typeof source !== 'object') return parents;
  const entries = Array.isArray(source)
    ? source.filter(c => c && typeof c === 'object').map(c => [c.name, c.parent])
    : Object.entries(source).map(([child, val]) => [child, val && typeof val === 'object' ? val.parent : val]);
  for (const [rawChild, rawParent] of entries) {
    const child = String(rawChild ?? '').trim();
    const parent = String(rawParent ?? '').trim();
    if (child && parent && child !== parent) parents[child] = parent;
  }
  return parents;
}

export function rootCategory(category, parents = {}) {
  let current = String(category ?? '').trim();
  const seen = new Set();
  while (current && Object.hasOwn(parents, current)) {
    if (seen.has(current)) return current;
    seen.add(current);
    const next = parents[current];
    if (!next || next === current) return current;
    current = next;
  }
  return current;
}

export async function budgetImportSource(data, sourceMonth, signal) {
  if (!validDay(sourceMonth + '-01') || sourceMonth < '1900-01') throw new Error('请选择有效月份。');
  const summary = await query('summary', {
    ...period(sourceMonth), account_ids: JSON.stringify(data.assets.personal_account_ids),
  }, data, signal);
  const budgetMap = summary.budgets?.[sourceMonth] || {};
  const sortCategories = (entries, counts) => entries
    .filter(([, value]) => Number.isSafeInteger(value) && value > 0)
    .sort(([a, av], [b, bv]) => bv - av || a.localeCompare(b, 'zh-CN'))
    .map(([category, cents]) => ({ category, cents, count: counts?.[category] || 0 }));
  const expenseEntries = Object.entries(summary.categories?.expense || {})
    .filter(([category]) => Object.hasOwn(budgetMap, category));
  const incomeEntries = Object.entries(summary.categories?.income || {});
  const expenseCategories = sortCategories(expenseEntries, summary.category_counts?.expense);
  const uncategorized = !Object.hasOwn(budgetMap, '未分类')
    ? (summary.categories?.expense?.['未分类'] || 0) : 0;
  const categoryParents = normalizeCategoryParents(data.settings?.categories);
  const grouped = new Map();
  for (const item of expenseCategories) {
    const root = rootCategory(item.category, categoryParents);
    const entry = grouped.get(root) || { category: root, cents: 0, count: 0, children: [] };
    entry.cents += item.cents;
    entry.count += item.count;
    entry.children.push(item);
    grouped.set(root, entry);
  }
  const groupCategories = [...grouped.values()]
    .map(entry => ({
      ...entry,
      children: [...entry.children].sort((a, b) => b.cents - a.cents || a.category.localeCompare(b.category, 'zh-CN')),
    }))
    .sort((a, b) => b.cents - a.cents || a.category.localeCompare(b.category, 'zh-CN'));
  return {
    month: sourceMonth,
    count: summary.count || 0,
    totals: {
      income_cents: summary.totals?.income || 0,
      expense_cents: summary.totals?.expense || 0,
      refund_cents: summary.totals?.refund || 0,
      net_cents: summary.totals?.net || 0,
    },
    total_expense_cents: budgetMap[''] ?? summary.totals?.expense ?? 0,
    budget_spent_cents: budgetMap,
    expense_categories: expenseCategories,
    group_categories: groupCategories,
    category_parents: categoryParents,
    has_category_tree: Object.keys(categoryParents).length > 0,
    uncategorized_cents: uncategorized,
    income_categories: sortCategories(incomeEntries, summary.category_counts?.income),
  };
}

export async function projection(name, data, signal) {
  if (name === 'accounts') return data.assets || accountView(await query('accounts', {}, data, signal), data.settings?.display);
  return { totals: data.totals };
}
