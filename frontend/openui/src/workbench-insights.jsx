import React, { useContext, useState } from 'react';
import { WorkbenchContext, money, types } from './workbench-panels.jsx';

const dimensions = { query: '关键词', tag: '标签或项目', merchant: '商户', member: '成员' };

export function TemporaryGroup() {
  const { data } = useContext(WorkbenchContext);
  return <Analysis key={data.month + data.write_token} month={data.month} group />;
}

export function MonthCheck() {
  const { data } = useContext(WorkbenchContext);
  const month = data.monthly_report.month;
  return <Analysis key={month + data.write_token} month={month} />;
}

// Filters and overrides live only in this panel. A new book, revision or month starts a fresh view.
function Analysis({ month, group = false }) {
  const { data, api, refresh } = useContext(WorkbenchContext);
  const [view, setView] = useState(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const title = group ? '临时归集' : '月度支出体检';
  async function run(filter = {}, excluded = [], included = []) {
    if (busy) return;
    setBusy(true);
    setError('');
    const params = new URLSearchParams(filter);
    if (!filter.start && !filter.end) params.set('month', month);
    for (const row of excluded) params.append('exclude', row.id);
    for (const id of included) params.append('include', id);
    try {
      const result = await api('/api/workbench/' + (group ? 'group' : 'month-check') + '?' + params);
      if (result.write_token !== data.write_token) { refresh(); return; }
      setView({ result, filter, excluded, included });
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  }
  function adjust(row, action) {
    const excluded = view.excluded.filter(item => item.id !== row.id);
    const included = view.included.filter(id => id !== row.id);
    if (action === 'exclude') excluded.push({ ...row, wasIncluded: view.included.includes(row.id) });
    if (action === 'include' || (action === 'restore' && row.wasIncluded)) included.push(row.id);
    run(view.filter, excluded, included);
  }
  const controls = { adjust, busy, included: view?.included };
  return <section aria-label={title} className="wb-card wb-analysis" aria-busy={busy}>
    <div className="wb-section-head">
      <h2>{title}</h2>
      <button type="button" className="wb-button" disabled={busy} aria-expanded={!!view}
        onClick={() => { if (view) { setView(null); setError(''); } else run(); }}>
        {busy ? '正在分析…' : view ? '收起' : group ? '查看归集建议' : '查看支出变化'}
      </button>
    </div>
    {error && <p role="alert" className="wb-status wb-error">{error}</p>}
    {view && <>
      {group ? <GroupView {...view} controls={controls} run={run} /> : <MonthView result={view.result} controls={controls} />}
      {view.excluded.length > 0 && <details open>
        <summary>已临时排除 {view.excluded.length} 笔</summary>
        <Records rows={view.excluded} controls={controls} excluded />
      </details>}
    </>}
  </section>;
}

function Records({ rows, controls, candidates = false, excluded = false }) {
  const { data, drilldown } = useContext(WorkbenchContext);
  const [limit, setLimit] = useState(12);
  return <>
    <ul className="wb-review">{rows.slice(0, limit).map(row => {
      const name = row.merchant || row.category || types[row.type];
      const account = row.account || data.options.accounts.find(item => item.id === row.account_id)?.name;
      return <li key={row.id}>
        <div>
          <button type="button" className="wb-link" onClick={() => drilldown({ id: row.id }, 'all')}>{name} ↗</button>
          <span className="wb-subtext">{[row.occurred_at.slice(0, 10), row.advance ? '垫付' : types[row.type],
            row.merchant && row.category, account, row.outside_period && '跨期关联'].filter(Boolean).join(' · ')}</span>
          {row.reason && !excluded && <p>{row.reason}</p>}
          {row.sources.filter(source => source.ref).map(source =>
            <span className="wb-subtext" key={source.id + source.ref}>{source.label} · {source.ref}</span>)}
        </div>
        <strong className="wb-number">{money(row.amount, data.currency)}</strong>
        <div className="wb-analysis-actions">
          {candidates && !controls.included.includes(row.id) && <button type="button" className="wb-button"
            disabled={controls.busy} onClick={() => controls.adjust(row, 'include')}>加入</button>}
          <button type="button" className="wb-button" disabled={controls.busy}
            onClick={() => controls.adjust(row, excluded ? 'restore' : 'exclude')}>{excluded ? '恢复' : '排除'}</button>
        </div>
      </li>;
    })}</ul>
    {rows.length > limit && <button type="button" className="wb-link" onClick={() => setLimit(limit + 12)}>查看更多流水</button>}
  </>;
}

function GroupView({ result, filter, run, controls }) {
  const { data } = useContext(WorkbenchContext);
  const [dimension, setDimension] = useState('query');
  const [keyword, setKeyword] = useState('');
  const [more, setMore] = useState(false);
  const selected = Object.keys(dimensions).find(key => filter[key]);
  const period = filter.start ? filter.start + ' 至 ' + filter.end : '';
  const suggestions = result.suggestions;
  function choose(item) {
    setDimension(item.by);
    setKeyword(item.value);
    run({ [item.by]: item.value, ...(item.start ? { start: item.start, end: item.end } : {}) });
  }
  return <>
    <form className="wb-group-search" onSubmit={event => {
      event.preventDefault();
      if (keyword.trim()) run({ [dimension]: keyword.trim() });
    }}>
      <select aria-label="归集方式" value={dimension} onChange={event => setDimension(event.target.value)}>
        {Object.entries(dimensions).map(([key, label]) => <option key={key} value={key}>{label}</option>)}
      </select>
      <input aria-label="归集内容" placeholder="例如，出差" value={keyword} onChange={event => setKeyword(event.target.value)} />
      <button className="wb-button" disabled={controls.busy || !keyword.trim()}>归集</button>
    </form>
    <p className="wb-note">仅已归入的流水计入合计。加入和排除只影响本次查看，不改动账本。</p>
    {suggestions ? <>
      {!suggestions.length && <p className="wb-note">暂时没有归集建议，可以输入关键词查找。</p>}
      <div className="wb-group-picks">
        {suggestions.slice(0, more ? undefined : 8).map(item =>
          <button type="button" key={JSON.stringify(item)} className="wb-button" disabled={controls.busy} onClick={() => choose(item)}>
            {item.value} · {item.count} 笔
            <span className="wb-subtext">{item.start ? item.start + ' 至 ' + item.end + ' · ' + item.reason : dimensions[item.by]}</span>
          </button>)}
        {!more && suggestions.length > 8 && <button type="button" className="wb-link" onClick={() => setMore(true)}>更多建议</button>}
      </div>
    </> : <>
      <div className="wb-section-head">
        <strong>{filter[selected]} {period}</strong>
        <button type="button" className="wb-link" disabled={controls.busy} onClick={() => { setKeyword(''); run(); }}>返回归集建议</button>
      </div>
      <p role="status">已归入 {result.confirmed.length} 笔，待确认 {result.candidates.length} 笔。</p>
      <div className="wb-group-totals">
        {[['个人消费', 'personal_spending'], ['净流出', 'net_outflow'], ['待收回', 'outstanding']].map(([label, key]) =>
          <span key={key}>{label} <strong>{money(result[key], data.currency)}</strong></span>)}
      </div>
      <p className="wb-note">付款 {money(result.cash_paid, data.currency)}，收款 {money(result.cash_received, data.currency)}。
        {(result.advanced > 0 || result.reimbursed > 0) &&
          <>垫付 {money(result.advanced, data.currency)}，已收回 {money(result.reimbursed, data.currency)}。</>}</p>
      {result.candidates.length > 0 && <details open>
        <summary>待确认 {result.candidates.length} 笔</summary>
        <Records rows={result.candidates} controls={controls} candidates />
      </details>}
      {result.confirmed.length > 0 && <details open>
        <summary>已归入 {result.confirmed.length} 笔</summary>
        <Records rows={result.confirmed} controls={controls} />
      </details>}
    </>}
  </>;
}

function MonthView({ result, controls }) {
  const { data } = useContext(WorkbenchContext);
  const { comparison, rows, previous_rows: previous } = result;
  const { period, previous_period: prior, explanation } = comparison;
  const index = new Map([...rows, ...previous].map(row => [row.id, row]));
  const records = ids => ids.map(id => index.get(id)).filter(Boolean);
  return <>
    <p role="status"><strong>{explanation?.summary ||
      period.start + ' 至 ' + period.end + ' 与 ' + prior.start + ' 至 ' + prior.end + ' 缺少可比流水。'}</strong></p>
    {comparison.limitations.length > 0 && <p className="wb-note">{comparison.limitations.join('。')}。</p>}
    <p className="wb-note">展开查看明细。排除流水仅影响本次体检。</p>
    {explanation?.flagged_ids.length > 0 && <details>
      <summary>比较期间有 {explanation.flagged_ids.length} 笔待核实</summary>
      <Records rows={records(explanation.flagged_ids)} controls={controls} />
    </details>}
    {explanation?.drivers.map(driver => <details key={driver.label}>
      <summary>{driver.reason}</summary>
      <Records rows={records([...driver.current.ids, ...driver.previous.ids])} controls={controls} />
    </details>)}
    {[[rows, '本期', result.totals], [previous, '上期', comparison.previous_totals]].map(([items, label, totals]) =>
      items.length > 0 && <details key={label}>
        <summary>{label}全部流水 {items.length} 笔 · 支出 {money(totals.expense, data.currency)}</summary>
        <Records rows={items} controls={controls} />
      </details>)}
  </>;
}
