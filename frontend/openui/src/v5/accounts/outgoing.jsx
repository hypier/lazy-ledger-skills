import React, { useEffect, useState } from 'react';
import { workbench } from '../../workbench-api.mjs';
import { money } from '../../workbench-panels.jsx';

async function rows(data, params, signal) {
  const query = new URLSearchParams({ month: 'all', rows_month: 'all', ...params });
  const view = await workbench(query, signal, data.write_token);
  if (view.month !== 'all' || view.revision !== data.revision || view.write_token !== data.write_token) {
    throw new Error('账本已更新，请重新载入。');
  }
  return view.transactions;
}

export function useIncoming(data, split) {
  const [state, setState] = useState({});
  useEffect(() => {
    if (!split) return;
    const controller = new AbortController();
    const { signal } = controller;
    rows(data, { id: split.incoming_id }, signal).then(result => {
      const incoming = result.rows.find(item => item.id === split.incoming_id);
      if (incoming?.type !== 'transfer' || !incoming.to_account_id || !Number.isFinite(Date.parse(incoming.occurred_at))) {
        throw new Error('无法核实入账账户和时间。');
      }
      if (!signal.aborted) setState({ incoming });
    }).catch(error => { if (!signal.aborted) setState({ error }); });
    return () => controller.abort();
  }, [data, split]);
  return state;
}

const decimal = value => /^\d+(\.\d{1,2})?$/.test(value);
export const positive = value => decimal(value) && /[1-9]/.test(value);

// Eligibility and both amounts come from the all-period projection. Never
// reconstruct the append-only link list from the current month's split rows.
function projectionComplete(row) {
  const links = row.custody_settlements;
  return row.id && positive(row.amount) && decimal(row.custody_remaining) && decimal(row.custody_settled)
    && Array.isArray(links) && (links.length > 0) === positive(row.custody_settled)
    && links.every(link => link?.incoming_id && link.split_id && positive(link.amount));
}

export function Allocation({ row, currency }) {
  return <small className="wf-allocation">
    <span>已关联 <b className="fa-money">{money(row.custody_settled, currency)}</b></span>
    <span>剩余可核销 <b className="fa-money">{money(row.custody_remaining, currency)}</b></span>
  </small>;
}

// Use the same version and search semantics as the entry list. A historical
// incoming split can be settled by a later outgoing row from another month.
export function OutgoingPicker({ data, incoming, split, type, workIds, selected, choose, refresh }) {
  const [query, setQuery] = useState('');
  const [page, setPage] = useState(1);
  const [result, setResult] = useState({});
  const { currency } = data;

  useEffect(() => {
    if (selected) return;
    const controller = new AbortController();
    const { signal } = controller;
    setResult({});
    const timer = setTimeout(async () => {
      try {
        const list = await rows(data, { type, account: incoming.to_account_id, query: query.trim(), page }, signal);
        if (!signal.aborted) setResult(list);
      } catch (error) {
        if (!signal.aborted) setResult({ error });
      }
    }, query ? 250 : 0);
    return () => { controller.abort(); clearTimeout(timer); };
  }, [data, incoming, type, query, page, selected]);

  const summary = row => <>
    <span>{row.occurred_at.slice(0, 10)} · {row.account || row.account_id}
      {type === 'transfer' && ' → ' + (row.to_account || row.to_account_id)}
      <small>{row.merchant || row.note || row.category} · {row.id}</small>
    </span>
    <b className="fa-money">{money(row.amount, currency)}</b>
    <Allocation row={row} currency={currency} />
  </>;
  if (selected) return <div className="wf-selected">
    <div className="fa-line">{summary(selected)}</div>
    <button type="button" onClick={() => choose(null)}>重新选择出账</button>
  </div>;
  const matching = result.rows?.filter(item => item.type === type && item.account_id === incoming.to_account_id &&
    (type === 'expense' ? !item.to_account_id : workIds.has(item.to_account_id)) &&
    Date.parse(item.occurred_at) >= Date.parse(incoming.occurred_at) &&
    ['custody_settlements', 'custody_settled', 'custody_remaining'].some(field => field in item)) || [];
  const complete = matching.filter(projectionComplete);
  const incomplete = complete.length !== matching.length;
  return <div>
    <label>搜索已有出账
      <input type="search" value={query} autoComplete="off" placeholder="全部月份 · 编号、商户、备注或来源"
        onChange={event => { setQuery(event.target.value); setPage(1); setResult({}); }} />
    </label>
    {(result.error || incomplete) && <p role="alert" className="fa-error">
      {result.error?.message || '部分出账的核销信息不完整，已禁用。'}
      <button type="button" onClick={refresh}>重新载入</button>
    </p>}
    {!result.rows && !result.error && <p role="status">正在查找出账…</p>}
    {result.rows && <>
        {!matching.length && <p role="status">本页没有匹配的出账。</p>}
        <div className="wf-options">
          {complete.map(row => {
            const linked = row.custody_settlements.some(link =>
              link.incoming_id === split.incoming_id && link.split_id === split.split_id);
            const reason = linked ? '已关联此分项' : !positive(row.custody_remaining) ? '已全部核销' : '';
            return <button className="wf-row" type="button" key={row.id}
              disabled={!!reason} onClick={() => choose(row)}>{summary(row)}{reason}</button>;
          })}
        </div>
        {result.pages > 1 && <div className="fa-line">
          <button type="button" disabled={result.page <= 1} onClick={() => setPage(result.page - 1)}>上一页</button>
          {result.page} / {result.pages}
          <button type="button" disabled={result.page >= result.pages} onClick={() => setPage(result.page + 1)}>下一页</button>
        </div>}
      </>}
  </div>;
}
