import React from 'react';
import { money, dateLabel } from './ui.jsx';

// Only check the form's arithmetic here. Income, settled and pending funds come from the service.
function cents(value) {
  const match = /^(\d+)(?:\.(\d{1,2}))?$/.exec(value);
  return match ? BigInt(match[1] + (match[2] || '').padEnd(2, '0')) : null;
}

function decimal(value) {
  return String(value / 100n) + '.' + String(value % 100n).padStart(2, '0');
}

export function splitFields(items) {
  return (items || []).map(({ id, kind, amount, member_id }) => {
    const member = member_id?.trim();
    return { id, kind, amount: String(amount ?? ''),
      ...(kind === 'income' && member && member !== '未分配' ? { member_id: member } : {}) };
  });
}

export function checkSplits(items, amount) {
  const total = cents(amount);
  let sum = 0n;
  for (const item of items) {
    const value = cents(item.amount);
    if (!value || !['income', 'custody'].includes(item.kind)) return { ready: false };
    sum += value;
  }
  if (!total) return { ready: false };
  const difference = total - sum;
  return { ready: difference === 0n, sum: decimal(sum), over: difference < 0n,
    difference: decimal(difference < 0n ? -difference : difference) };
}

export function matchesSplits(row, draft, splits, view) {
  function matchesAccount(key) {
    const id = draft[key];
    if (row[key + '_id']) return row[key + '_id'] === id;
    return !!row[key] && (row[key] === id || row[key] === view.options.accounts.find(item => item.id === id)?.name);
  }
  if (row?.type !== draft.type || cents(row.amount) !== cents(draft.amount) || row.occurred_at?.slice(0, 10) !== draft.date ||
      !matchesAccount('account') || !matchesAccount('to_account') ||
      !Array.isArray(row.splits) || row.splits.length !== splits.length) return false;
  return splits.every(item => row.splits.some(part => item.id === part?.id && item.kind === part.kind &&
    cents(item.amount) === cents(part.amount) && (item.member_id || '') === (part.member_id || '')));
}

export function workTransfer(view, draft) {
  const work = id => view?.options.accounts.some(a => a.id === id && a.role === 'work') ||
    view?.work_funds?.work_accounts?.some(a => a.id === id);
  return draft.type === 'transfer' && draft.account && draft.to_account &&
    work(draft.account) && !work(draft.to_account);
}

function Value({ amount, currency }) {
  return <b className="ve-value">{money(amount, currency)}</b>;
}

export function TransferSummary({ row, view, label }) {
  const account = key => view.options.accounts.find(item => item.id === (row[key + '_id'] || row[key]))?.name || row[key];
  return <section className="ve-transfer-summary" aria-label={label}>
    <div className="ve-line"><span>转账总额</span><Value amount={row.amount} currency={view.currency} /></div>
    <strong>{account('account')} → {account('to_account')}</strong>
    <small>{[dateLabel(row.occurred_at || row.date), row.merchant, row.note].filter(Boolean).join(' · ')}</small>
    {row.id && <small>流水编号 {row.id}</small>}
    {row.sources?.map((source, i) => <small key={i}>{source.label}{source.ref && ' · ' + source.ref}</small>)}
  </section>;
}

function custodyFor(view, row, split) {
  return row && view?.work_funds?.custody?.find(item => item.incoming_id === row.id && item.split_id === split.id);
}

function LinkedEntry({ id, children, inspect }) {
  return inspect ? <button type="button" className="ve-link" onClick={() => inspect(id)}>
    {children} · {id}
  </button> : <span>{children} · {id}</span>;
}

export function SplitDetails({ row, currency, view, inspect, privateMode }) {
  if (!row.splits?.length && !row.custody_settlements?.length) return null;
  if (privateMode) return <small>金额和用途明细已隐藏</small>;
  return <div className="ve-parts">
    {row.splits?.map(item => {
      const custody = item.kind === 'custody' && custodyFor(view, row, item);
      return <div key={item.id}>
        <div className="ve-line">
          <span>{item.kind === 'income' ? '工作所得 · ' + (item.member_id || '未分配') : '走账代管'}</span>
          <Value amount={item.amount} currency={currency} />
        </div>
        {custody && <>
          <small>截至 {view.work_funds.as_of}</small>
          <div className="ve-line"><span>已转出</span><Value amount={custody.settled} currency={currency} /></div>
          <div className="ve-line"><span>待转</span><Value amount={custody.pending} currency={currency} /></div>
          {custody.settlements.map(link => <div className="ve-line" key={link.outgoing_id}>
            <LinkedEntry id={link.outgoing_id} inspect={inspect}>转出 {dateLabel(link.occurred_at)}</LinkedEntry>
            <Value amount={link.amount} currency={currency} />
          </div>)}
        </>}
      </div>;
    })}
    {row.custody_settlements?.map(link => <div key={JSON.stringify([link.incoming_id, link.split_id])}>
      <div className="ve-line">
        <LinkedEntry id={link.incoming_id} inspect={inspect}>代管转出 · 查看原单</LinkedEntry>
        <Value amount={link.amount} currency={currency} />
      </div>
      <small>关联分项 {link.split_id}</small>
    </div>)}
  </div>;
}

export function SplitEditor({ row, items, change, check, view, available, eligible, hasTotal }) {
  const existing = !!row?.splits?.length;
  const suggestions = view.work_funds?.by_income_member?.filter(item => item.member_id) || [];
  function add(kind) {
    change([...items, { id: crypto.randomUUID(), kind, amount: '' }]);
  }
  function update(id, fields) {
    change(items.map(item => item.id === id ? { ...item, ...fields } : item));
  }
  return <section className="ve-split" aria-label="拆分用途">
    <div className="ve-line">
      <strong>拆分用途</strong>
      {!!items.length && <button type="button" className="ve-link" onClick={() => change(null)}>
        {existing ? '还原拆分' : '取消拆分'}
      </button>}
    </div>
    <small>只记一笔转账。所得可分给多位成员，留空为未分配。代管款不计家庭收支和预算。</small>
    {!eligible ? <p role="alert">待确认，请核对工作账户和家庭账户。</p> :
      !available ? <p role="alert">待确认，当前服务无法预览拆分。</p> :
      !hasTotal ? <small>请先填写转账日期和总额。</small> : <>
        {!!suggestions.length && <datalist id="ve-members">
          {suggestions.map(item => <option key={item.member_id} value={item.member_id} />)}
        </datalist>}
        {items.map((item, index) => {
          const custody = item.kind === 'custody' ? custodyFor(view, row, item) : null;
          const prefix = '第 ' + (index + 1) + ' 项';
          const income = item.kind === 'income';
          return <div className="ve-part-edit" key={item.id}>
            <label>{income ? '工作所得' : '走账代管'}
              <input aria-label={prefix + '金额'} type="text" inputMode="decimal" autoComplete="off"
                required placeholder="填写金额" value={item.amount} onChange={e => update(item.id, { amount: e.target.value })} />
            </label>
            {income ? <label>收入成员
              <input aria-label={prefix + '成员'} list="ve-members" autoComplete="off" placeholder="未分配"
                value={item.member_id || ''} onChange={e => update(item.id, { member_id: e.target.value })} />
            </label> : <small>{custody?.settlements.length ? '已关联转出，请核对原单' : '不分配给成员'}</small>}
            <button type="button" className="ve-link" aria-label={'移除' + prefix}
              disabled={!!custody?.settlements.length || existing && items.length === 1}
              onClick={() => change(items.filter(part => part.id !== item.id))}>移除</button>
          </div>;
        })}
        <div className="ve-add">
          <button type="button" onClick={() => add('income')}>添加所得</button>
          <button type="button" onClick={() => add('custody')}>添加代管</button>
        </div>
        {!!items.length && <div className="ve-line ve-sum" role="status">
          {check.sum ? <>
            <span>合计 <Value amount={check.sum} currency={view.currency} /></span>
            {check.ready ? <strong>与转账金额一致</strong> :
              <span>{check.over ? '超出' : '还差'} <Value amount={check.difference} currency={view.currency} /></span>}
          </> : '待确认，请填写大于零的金额，最多两位小数。'}
        </div>}
      </>}
  </section>;
}
