export function cents(value) {
  const parts = /^(-?)(\d+)(?:\.(\d{1,2}))?$/.exec(value);
  if (!parts) throw new Error('请填写十进制金额，最多两位小数。');
  const n = Number(parts[1] + parts[2] + (parts[3] || '').padEnd(2, '0'));
  if (!Number.isSafeInteger(n)) throw new Error('金额过大，请核对。');
  return n;
}

export const decimal = n => n == null ? '' :
  (n < 0 ? '-' : '') + Math.floor(Math.abs(n) / 100) + '.' + String(Math.abs(n) % 100).padStart(2, '0');

export const labels = {
  income: '普通收入', expense: '个人支出', refund: '个人退款', neutral: '内部划转 / 还款本金',
  custody: '代管', earned: '工作所得', deduct: '所得扣减', pay: '代付', return: '退回公司或工作户',
  pay_refund: '代付退款',
};

export function formPayload(action, form, data, row) {
  const field = key => String(form.get(key) ?? '').trim();
  const optional = (...keys) => Object.fromEntries(keys.filter(field).map(k => [k, field(k)]));
  const one = item => ({ action, items: [item] });
  if (action === 'delete') return { action, tx_id: field('id') };
  if (action === 'undo') return { action, target_op_id: field('target_op_id') };
  if (action === 'budget') return one({ month: field('month'), category: field('category'), cents: cents(field('amount')) });
  if (action === 'settings') {
    const members = { ...data.settings?.members, [field('member_id')]: field('name') };
    return one({ members });
  }
  if (action === 'account') return one({
    ...optional('id', 'name', 'type', 'role', 'owner_id', 'recon_group'),
    opening_cents: cents(field('opening')), opening_confirmed: Number(field('opening_confirmed')),
    ...(field('default') && { default: true }),
  });
  if (action === 'reconcile') {
    const ids = [...new Set(form.getAll('accounts'))].sort();
    if (!ids.length) throw new Error('请明确核对范围。');
    return one({ scope_key: JSON.stringify([ids.length === 1 ? 'account' : 'group', ids]),
      observed_on: field('observed_on'), cents: cents(field('amount')) });
  }
  const item = optional('tx_id', 'amount', 'kind', 'account_id', 'to_account_id', 'occurred_at',
    'merchant', 'channel', 'category', 'note', 'original_id', 'work_source');
  if (field('day_order')) item.day_order = Number(field('day_order'));
  if (item.occurred_at) item.date_only = /^\d{4}-\d\d-\d\d$/.test(item.occurred_at);
  if (action === 'record') item.source = 'manual';
  if (action !== 'edit' && (field('ref') || field('namespace'))) item.refs = [optional('namespace', 'ref')];
  if (action === 'edit') {
    // Send only edited cash fields. Allocation and evidence changes have
    // their own actions and must not rewrite a linked payment implicitly.
    for (const key of Object.keys(item)) {
      if (key === 'amount' ? cents(item[key]) === row.cents :
        !['tx_id', 'occurred_at', 'date_only'].includes(key) && item[key] === row[key]) delete item[key];
    }
    return one(item);
  }
  const parts = form.getAll('part').map((part, i) => {
    const entry = { part: part.trim(), kind: form.getAll('purpose')[i], cents: cents(form.getAll('share')[i]) };
    for (const key of ['member_id', 'parent_tx', 'parent_part']) {
      const value = form.getAll(key)[i]?.trim();
      if (value) entry[key] = value;
    }
    return entry;
  });
  if (action === 'settle' && field('evidence')) {
    item.previous_allocations = row.allocations.map(({ tx_id, ...part }) => part);
    item.evidence = field('evidence');
  }
  if (parts.length) {
    item.allocations = parts;
    item.excluded_from_totals = Number(field('excluded_from_totals'));
  } else if (item.kind === 'transfer') {
    item.excluded_from_totals = 1;
    item.allocations = [{ part: '1', kind: 'neutral', cents: cents(item.amount) }];
  } else if (action === 'record') {
    item.excluded_from_totals = 0;
  }
  return one(item);
}

export function importOptions(form) {
  const result = {};
  for (const name of ['issuer', 'account_id', 'source_tz']) {
    const value = form.get(name)?.trim();
    if (value) result[name] = value;
  }
  const mapping = new Map();
  for (const line of form.get('accounts').split('\n')) {
    if (!line.trim()) continue;
    const [name, id, ...extra] = line.split('=').map(v => v.trim());
    if (!name || !id || extra.length || mapping.has(name)) throw new Error('请核对账单名称和账户编号，避免重复。');
    mapping.set(name, id);
  }
  if (mapping.size) result.accounts = Object.fromEntries(mapping);
  return result;
}
