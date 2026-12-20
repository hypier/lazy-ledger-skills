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
  income: '普通收入', expense: '个人支出', refund: '个人退款', neutral: '不计收支',
  custody: '代管', earned: '工作所得', deduct: '所得扣减', pay: '代付', return: '退回公司或工作户',
  pay_refund: '代付退款',
};

export function allocationLabel(kind, purpose) {
  if (purpose !== 'neutral') return labels[purpose];
  return kind === 'transfer' ? '内部划转 / 还款本金' : '走账';
}

export function splitMode(row) {
  const parts = row.allocations || [];
  if (!['income', 'expense'].includes(row.kind) || row.original_id || row.work_source ||
      !parts.length || new Set(parts.map(p => p.kind)).size !== parts.length ||
      parts.some(p => (p.kind !== row.kind && p.kind !== 'neutral') || p.member_id || p.parent_tx || p.recognized_on)) {
    return 'advanced';
  }
  return parts.length > 1 ? 'partial' : parts[0].kind === 'neutral' ? 'whole' : 'cash';
}

export function manualDefault(data, kind, workSource) {
  if (data.screen === 'work_funds' || workSource || !['expense', 'income'].includes(kind)) return '';
  return data.accounts.find(a => a.id === data.default_account_id && a.role === 'household' && !a.archived)?.id || '';
}

export function shanghaiNowLocal(fallbackDate) {
  const parts = new Intl.DateTimeFormat('en-GB', {
    timeZone: 'Asia/Shanghai', hourCycle: 'h23',
    year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit',
  }).formatToParts(new Date());
  const { year, month, day, hour, minute } = Object.fromEntries(parts.map(p => [p.type, p.value]));
  const date = fallbackDate && /^\d{4}-\d{2}-\d{2}$/.test(fallbackDate) ? fallbackDate : `${year}-${month}-${day}`;
  return `${date}T${hour}:${minute}`;
}

export function toShanghaiDateTimeLocal(row) {
  if (!row) return shanghaiNowLocal();
  if (row.at_us != null && Number.isSafeInteger(row.at_us)) {
    const parts = new Intl.DateTimeFormat('en-GB', {
      timeZone: 'Asia/Shanghai', hourCycle: 'h23',
      year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', second: '2-digit',
    }).formatToParts(Math.floor(row.at_us / 1000));
    const { year, month, day, hour, minute, second } = Object.fromEntries(parts.map(p => [p.type, p.value]));
    const includeSeconds = row.precision >= 0 && second !== '00';
    return `${year.padStart(4, '0')}-${month}-${day}T${hour}:${minute}` + (includeSeconds ? `:${second}` : '');
  }
  const day = row.day || row.occurred_at?.slice(0, 10) || '';
  if (!/^\d{4}-\d{2}-\d{2}$/.test(day)) return shanghaiNowLocal();
  const time = row.occurred_at?.slice(11, 16);
  return `${day}T${/^\d{2}:\d{2}$/.test(time || '') ? time : '00:00'}`;
}

export function normalizeShanghaiTime(value) {
  if (!value) return value;
  const match = /^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2})(?::(\d{2}))?$/.exec(value);
  if (!match) return value;
  return `${match[1]}:${match[2] || '00'}+08:00`;
}

export function editTime(row, timeZone) {
  if (row.at_us == null) return row.day || row.occurred_at;
  // The JS Date stores milliseconds. Keep the exact fractional digits separately
  // and include the offset so a repeated hour at the end of DST is unambiguous.
  if (!Number.isSafeInteger(row.at_us)) return '';
  const parts = new Intl.DateTimeFormat('en-GB', {
    timeZone, hourCycle: 'h23', timeZoneName: 'longOffset',
    year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', second: '2-digit',
  }).formatToParts(Math.floor(row.at_us / 1000));
  const { year, month, day, hour, minute, second, timeZoneName } = Object.fromEntries(parts.map(p => [p.type, p.value]));
  const fraction = String((row.at_us % 1e6 + 1e6) % 1e6).padStart(6, '0');
  return year.padStart(4, '0') + '-' + month + '-' + day + 'T' + hour + ':' + minute +
    (row.precision >= 0 ? ':' + second : '') + (row.precision > 0 ? '.' + fraction.slice(0, row.precision) : '') +
    (timeZoneName.slice(3) || '+00:00');
}

const configTables = { accounts: '账户', meta: '账本设置', merchant_rules: '商户规则', balance_observations: '余额核对' };
const configFields = { name: '名称', type: '类型', role: '用途', owner_id: '持有人', recon_group: '核对组',
  default_account_id: '默认户', settings: '设置', opening_cents: '期初余额', opening_confirmed: '期初已确认',
  archived: '已归档', cents: '确认余额', fixed_cents: '固定金额', account_id: '账户', category: '分类',
  enabled: '已启用', merchant: '商户', aliases: '别名', method: '渠道', kind: '性质', expires_on: '到期日' };

export function configSummary({ table, key, before, after }) {
  if (table === 'budgets') {
    const limit = row => row ? decimal(row.cents) + ' 元' : '未设置';
    const title = ['预算', key[0] || '每月模板', key[1] || '总支出'].join(' · ');
    return { title, before: limit(before), after: limit(after) };
  }
  const title = [configTables[table] || table, ...(table === 'meta' ? [] : key)].join(' · ');
  const changed = Object.keys({ ...before, ...after }).filter(k => JSON.stringify(before?.[k]) !== JSON.stringify(after?.[k]));
  const describe = row => !row ? '未设置' : changed.map(k => {
    const value = row[k];
    const text = value == null ? '未设置' : /(^|_)cents$/.test(k) ? decimal(value) + ' 元' :
      typeof value === 'object' ? JSON.stringify(value) : value;
    return (configFields[k] || k) + ' ' + text;
  }).join('，');
  return { title, before: describe(before), after: describe(after) };
}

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
  const localOriginal = field('occurred_at_original');
  if (item.occurred_at) {
    if (action === 'edit' && localOriginal && item.occurred_at === localOriginal) {
      delete item.occurred_at;
    } else if (/^\d{4}-\d{2}-\d{2}$/.test(item.occurred_at)) {
      item.date_only = true;
    } else {
      item.occurred_at = normalizeShanghaiTime(item.occurred_at);
      item.date_only = false;
    }
  }
  if (action === 'record') {
    item.source = 'manual';
    if (item.kind === 'reimbursement') {
      item.kind = 'income';
      item.category = '报销收入';
    }
    if (form.has('account_id') && !item.account_id) item.account_id = null;
  }
  if (action !== 'edit' && (field('ref') || field('namespace'))) item.refs = [optional('namespace', 'ref')];
  if (action === 'edit') {
    // Send only edited cash fields. Allocation and evidence changes have
    // their own actions and must not rewrite a linked payment implicitly.
    for (const key of ['account_id', 'to_account_id', 'merchant', 'channel', 'category', 'note', 'work_source', 'day_order']) {
      if (form.get(key) === row[key]) delete item[key];
      else if (form.has(key) && !field(key) && row[key] != null) item[key] = null;
    }
    if (item.occurred_at && item.occurred_at === editTime(row, data.tz)) {
      delete item.occurred_at;
      delete item.date_only;
    }
    for (const key of Object.keys(item)) {
      if (key === 'amount' ? cents(item[key]) === row.cents :
        !['tx_id', 'occurred_at', 'date_only'].includes(key) && item[key] === row[key]) delete item[key];
    }
    return one(item);
  }
  const treatment = field('treatment');
  if (treatment === 'whole' || treatment === 'partial' || (action === 'split' && treatment === 'cash')) {
    const total = action === 'split' ? decimal(row.cents) : item.amount;
    const amount = treatment === 'whole' ? total : treatment === 'cash' ? '0' : field('pass_through');
    if (treatment === 'partial' && (cents(amount) <= 0 || cents(amount) >= cents(total))) {
      throw new Error('部分走账金额须大于零且小于原单金额。');
    }
    return one({ ...item, pass_through: amount });
  }
  const dates = form.getAll('recognized_on');
  const parts = form.getAll('part').map((part, i) => {
    const entry = { part: part.trim(), kind: form.getAll('purpose')[i], cents: cents(form.getAll('share')[i]) };
    if (entry.kind === 'expense') {
      const previous = row?.allocations?.find(a => a.part === entry.part)?.recognized_on;
      // Omission preserves an existing date. Only an explicit blank resets it to the cash day.
      if (dates[i] || previous) entry.recognized_on = (dates[i] ?? previous) || null;
    }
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
