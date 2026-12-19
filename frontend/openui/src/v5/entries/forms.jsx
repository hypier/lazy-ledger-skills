import React from 'react';
import { Select, Review, money, named, types, typeOptions } from './ui.jsx';

// The view's methods are filters for recorded transactions only. A new book has none.
const methods = [
  { id: 'wechat', label: '微信' }, { id: 'alipay', label: '支付宝' }, { id: 'card', label: '信用卡' },
  { id: 'bank', label: '银行卡' }, { id: 'cash', label: '现金' }, { id: 'other', label: '其他' },
];
const labels = {
  date: '日期', type: '性质', amount: '金额', account: '账户', to_account: '转入账户',
  method: '方式', category: '分类', merchant: '对方', note: '备注',
};
const positive = value => /^\d+(\.\d{1,2})?$/.test(value) && Number(value) > 0;

export function initialFields(row) {
  return {
    date: row?.occurred_at.slice(0, 10) || new Intl.DateTimeFormat('sv-SE', { timeZone: 'Asia/Shanghai' }).format(new Date()),
    type: row?.type || 'expense', amount: row?.amount == null ? '' : String(row.amount),
    account: row?.account_id || row?.account || '', to_account: row?.to_account_id || row?.to_account || '',
    method: row?.method || '', category: row?.category || '', merchant: row?.merchant || '', note: row?.note || '',
  };
}

export function formSubmission(row, initial, draft, splits) {
  const changes = Object.fromEntries(Object.entries(draft).filter(([key, value]) =>
    row ? value !== initial[key] : value !== ''));
  const ready = !!draft.date && positive(draft.amount) && (!!splits || Object.keys(changes).length > 0) &&
    (draft.type !== 'transfer' || draft.account && draft.to_account && draft.account !== draft.to_account);
  const item = splits ? { ...changes, splits } : changes;
  const fields = row ? { ...item } : { items: [item] };
  if (row && fields.date && row.occurred_at.length > 10) {
    fields.occurred_at = fields.date + row.occurred_at.slice(10);
    delete fields.date;
  }
  return { fields, ready, changed: Object.keys(changes) };
}

function Amount({ value, change, ...props }) {
  return <input type="number" min="0.01" step="0.01" inputMode="decimal" placeholder="填写金额"
    {...props} value={value || ''} onChange={event => change(event.target.value)} />;
}

export function Fields({ view, initial, draft, change, changed, editing, splitting }) {
  const { options } = view;
  const accounts = options.accounts.filter(a => !a.archived || a.id === initial.account || a.id === initial.to_account)
    .map(a => ({ id: a.id, label: a.name }));
  const transfer = draft.type === 'transfer';
  const select = (key, choices, required = false) => <Select value={draft[key]} label={labels[key]} options={choices}
    disabled={editing && splitting && ['type', 'account', 'to_account'].includes(key)}
    required={required} blank={required ? '请选择' : '未指定'} change={value => change(key, value)} />;

  function display(key, value) {
    if (!value) return key === 'category' && editing ? '其他' : '未指定';
    if (key === 'amount') return money(value, view.currency);
    if (key === 'type') return types[value];
    if (key === 'account' || key === 'to_account') return accounts.find(a => a.id === value)?.label || value;
    if (key === 'method') return methods.find(m => m.id === value)?.label || value;
    return value;
  }
  const fields = <>
    <div className="ve-grid">
      <label>日期<input type="date" required disabled={editing && splitting} value={draft.date} onChange={e => change('date', e.target.value)} /></label>
      {select('type', typeOptions.filter(item => item.id !== 'balance_adjustment'), true)}
      <label>金额<Amount value={draft.amount} required disabled={editing && splitting} change={value => change('amount', value)} /></label>
      {select('account', accounts, transfer)}
      {transfer && select('to_account', accounts.filter(a => a.id !== draft.account), true)}
      {select('method', methods)}
      {select('category', named(options.entry_categories || options.categories))}
      <label className={transfer ? undefined : 've-wide'}>对方<input value={draft.merchant} onChange={e => change('merchant', e.target.value)} /></label>
      <label className="ve-wide">备注<textarea rows={2} value={draft.note} onChange={e => change('note', e.target.value)} /></label>
    </div>
    {transfer && <small>{editing && splitting ? '拆分沿用原日期、金额和转账账户。' : '请选择不同的转出和转入账户。'}</small>}
    {editing && !!changed.length && <table className="ve-diff" aria-label="修改前后">
      <thead><tr><th>字段</th><th>修改前</th><th>修改后</th></tr></thead>
      <tbody>{changed.map(key => <tr key={key}>
        <th scope="row">{labels[key]}</th><td>{display(key, initial[key])}</td><td>{display(key, draft[key])}</td>
      </tr>)}</tbody>
    </table>}
  </>;
  return splitting ? <details className="ve-original">
    <summary>{editing ? '核对原单与修改备注' : '修改转账信息'}</summary>
    {fields}
  </details> : fields;
}

export function quickSubmission(text, preview) {
  // A list parser may interpret the total and its parts as separate transactions.
  if (/拆分|分项|待转款|走账|代管(?!费)|工作所得.*(?:其中|待转|分给)|转入.*其中/.test(text) || preview?.needs_confirmation ||
      preview?.rows.some(row => row.needs_confirmation || row.splits?.length)) {
    return { ready: false, confirmSplit: true };
  }
  if (!preview) return { label: '预览流水', ready: true };
  const { rows } = preview;
  const missing = rows.filter(row => !positive(row.amount)).length;
  const accounts = rows.some(row => row.needs_account || row.type === 'transfer' &&
    (!row.account || !row.to_account || row.account === row.to_account));
  const partial = preview.can_save_clear && missing > 0 && missing < rows.length && !accounts &&
    rows.every(row => row.amount == null || positive(row.amount));
  const count = rows.length - missing;
  return {
    label: partial ? '先记明确的 ' + count + ' 笔' : '确认记入 ' + rows.length + ' 笔',
    fields: partial ? { text, save_clear: true } : { text }, ready: partial || !missing && !accounts,
    hint: partial ? '其余 ' + missing + ' 笔将留在待补金额里，也可以修改上方文字后重新预览。' : '',
    issue: partial ? '' : (missing ? '请补充金额。' : '') + (accounts ? '请写清付款账户，转账请写清转出和转入账户。' : ''),
  };
}

export function QuickPreview({ preview, submission, currency }) {
  return <>
    <Review label="入账预览" rows={preview.rows} currency={currency} />
    {submission.hint && <small>{submission.hint}</small>}
    {submission.issue && <p role="alert" className="ve-alert">{submission.issue}</p>}
  </>;
}

export function pendingSubmission(operation, items, drafts) {
  const answers = items.filter(({ line }) => drafts[line]?.skip || drafts[line]?.amount)
    .map(({ line }) => drafts[line].skip ? { line, skip: true } : { line, amount: drafts[line].amount });
  const skipped = answers.filter(item => item.skip).length;
  const count = answers.length - skipped;
  const summary = [count && '补记 ' + count + ' 笔', skipped && '跳过 ' + skipped + ' 笔'].filter(Boolean).join('，');
  return {
    fields: { resume_operation: operation, answers },
    ready: answers.length > 0 && answers.every(item => item.skip || positive(item.amount)),
    label: summary ? '确认' + summary : '确认补记',
  };
}

export function PendingFields({ items, drafts, change }) {
  return <>
    {items.map(item => {
      const line = item.line;
      const answer = drafts[line] || {};
      return <div key={line} className="ve-answer">
        <label>
          <strong>{item.note || item.merchant || item.category}</strong>
          <small>{[item.occurred_at.slice(0, 10), types[item.type], item.category, item.account].filter(Boolean).join(' · ')}</small>
          <Amount aria-label={'第 ' + line + ' 笔金额'} value={answer.amount} disabled={!!answer.skip}
            change={amount => change(line, { ...answer, amount })} />
        </label>
        <label><input type="checkbox" checked={!!answer.skip}
          onChange={e => change(line, { ...answer, skip: e.target.checked })} />这笔不用记</label>
      </div>;
    })}
    {items.length > 1 && <small>留空的项目可以下次再填。</small>}
    {items.some(item => drafts[item.line]?.skip) && <small>勾选的项目将从待补列表移除，不生成流水。</small>}
  </>;
}
