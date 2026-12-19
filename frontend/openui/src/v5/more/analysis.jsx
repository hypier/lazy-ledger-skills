import React, { useState } from 'react';
import * as api from '../../workbench-api.mjs';
import { types } from '../../workbench-panels.jsx';
import { Action, Feedback, useInspection, useTools } from './shared.jsx';
import { Evidence, Sources } from './evidence.jsx';

const dimensions = { query: '关键词', tag: '标签或项目', merchant: '商户', member: '成员' };

function Records({ rows, title, candidates, excluded, adjust, busy, included, open = false }) {
  const { text, amount, account } = useTools();
  const [limit, setLimit] = useState(12);
  if (!rows.length) return null;
  return <details open={open}>
    <summary>{title}</summary>
    <ul className="mt-list">{rows.slice(0, limit).map(row => <li key={row.id}>
      <div className="mt-between">
        <strong>{text(row.merchant || row.category || types[row.type])}</strong>
        <strong>{amount(row.amount)}</strong>
      </div>
      <p>{[row.occurred_at.slice(0, 10), row.advance ? '垫付' : types[row.type],
        row.merchant && text(row.category), text(row.account || account(row.account_id)),
        row.outside_period && '跨期关联'].filter(Boolean).join(' · ')}</p>
      {row.reason && !excluded && <p>{text(row.reason)}</p>}
      <Sources row={row} />
      <div className="mt-inline">
        <Evidence id={row.id} />
        {candidates && !included.includes(row.id) && <Action disabled={busy} onClick={() => adjust(row, 'include')}>加入</Action>}
        <Action disabled={busy} onClick={() => adjust(row, excluded ? 'restore' : 'exclude')}>{excluded ? '恢复' : '排除'}</Action>
      </div>
    </li>)}</ul>
    {rows.length > limit && <Action link onClick={() => setLimit(limit + 12)}>查看更多流水</Action>}
  </details>;
}

function Group({ result, run, controls }) {
  const { text, amount, privateMode } = useTools();
  const [by, setBy] = useState('query');
  const [keyword, setKeyword] = useState('');
  const [all, setAll] = useState(false);
  const { busy } = controls;
  const { suggestions, filter } = result || {};
  function choose(item) {
    setBy(item.by);
    setKeyword(text(item.value) === item.value ? item.value : '');
    run({ [item.by]: item.value, ...(item.start ? { start: item.start, end: item.end } : {}) });
  }
  return <>
    <p>仅已归入的流水计入合计。加入和排除只影响本次查看。</p>
    <form className="mt-inline" onSubmit={event => {
      event.preventDefault();
      if (keyword.trim()) run({ [by]: keyword.trim() });
    }}>
      <select aria-label="归集方式" value={by} onChange={event => setBy(event.target.value)} disabled={busy}>
        {Object.entries(dimensions).map(([key, label]) => <option key={key} value={key}>{label}</option>)}
      </select>
      <input aria-label="归集内容" placeholder="例如，出差" value={keyword} disabled={busy}
        onChange={event => setKeyword(event.target.value)} />
      <Action primary type="submit" disabled={busy || !keyword.trim()}>归集</Action>
    </form>
    {(!result || !suggestions) && <Action link disabled={busy} onClick={() => { setKeyword(''); run(); }}>
      {result ? '返回归集建议' : '查看归集建议'}
    </Action>}
    {suggestions && (suggestions.length ? <div className="mt-picks">
      {suggestions.slice(0, all ? undefined : 8).map((item, i) =>
        <Action key={i} disabled={busy} onClick={() => choose(item)}>
          {text(item.value)} · {item.count} 笔
          <small>{item.start ? item.start + ' 至 ' + item.end + ' · ' + text(item.reason) : dimensions[item.by]}</small>
        </Action>)}
      {!all && suggestions.length > 8 && <Action link onClick={() => setAll(true)}>更多建议</Action>}
    </div> : <p className="mt-empty">暂时没有归集建议，可以输入关键词查找。</p>)}
    {result && !suggestions && <>
      <h3>{text(filter[Object.keys(dimensions).find(key => filter[key])])}
        {filter.start && ' · ' + filter.start + ' 至 ' + filter.end}</h3>
      <p role="status">已归入 {result.confirmed.length} 笔，待确认 {result.candidates.length} 笔。</p>
      <div className="mt-totals">
        {[['个人消费', 'personal_spending'], ['净流出', 'net_outflow'], ['待收回', 'outstanding']].map(([label, key]) =>
          <div key={key}>{label} <strong>{amount(result[key])}</strong></div>)}
      </div>
      <p>付款 {amount(result.cash_paid)}，收款 {amount(result.cash_received)}。
        {(privateMode || result.advanced > 0 || result.reimbursed > 0) &&
          <>垫付 {amount(result.advanced)}，已收回 {amount(result.reimbursed)}。</>}</p>
      <Records {...controls} rows={result.candidates} title={'待确认 ' + result.candidates.length + ' 笔'} candidates open />
      <Records {...controls} rows={result.confirmed} title={'已归入 ' + result.confirmed.length + ' 笔'} open />
    </>}
  </>;
}

function MonthComparison({ result, controls }) {
  const { amount, privateMode, text } = useTools();
  const { comparison, rows, previous_rows: previous } = result;
  const { period, previous_period: prior, explanation } = comparison;
  const index = new Map([...rows, ...previous].map(row => [row.id, row]));
  const records = ids => ids.map(id => index.get(id)).filter(Boolean);
  return <>
    <p role="status"><strong>{explanation ?
      (privateMode ? '已隐藏金额和变化说明。' : explanation.summary) :
      period.start + ' 至 ' + period.end + ' 与 ' + prior.start + ' 至 ' + prior.end + ' 缺少可比流水。'}</strong></p>
    {comparison.limitations.length > 0 && <p>{comparison.limitations.map(text).join('。')}。</p>}
    <p>展开查看明细，排除流水仅影响本次体检。</p>
    {explanation?.flagged_ids.length > 0 && <Records {...controls} rows={records(explanation.flagged_ids)}
      title={'比较期间有 ' + explanation.flagged_ids.length + ' 笔待核实'} />}
    {explanation?.drivers.map(driver => <Records {...controls} key={driver.label}
      title={privateMode ? text(driver.label) : driver.reason} rows={records([...driver.current.ids, ...driver.previous.ids])} />)}
    {[[rows, '本期', result.totals], [previous, '上期', comparison.previous_totals]].map(([items, label, totals]) =>
      <Records {...controls} key={label} rows={items}
        title={label + '全部流水 ' + items.length + ' 笔 · 支出 ' + amount(totals.expense)} />)}
  </>;
}

export function Analysis({ group = false }) {
  const { data, privateMode } = useTools();
  const month = group ? data.month : data.monthly_report.month;
  const task = useInspection();
  const { result } = task;
  const busy = !!task.busy;
  function run(filter = {}, excluded = [], included = []) {
    const params = new URLSearchParams(filter);
    if (!filter.start && !filter.end) params.set('month', month);
    for (const row of excluded) params.append('exclude', row.id);
    for (const id of included) params.append('include', id);
    task.run('正在分析流水…', async () => ({
      ...await api.analysis(group ? 'group' : 'month-check', params), filter, excluded, included,
    }));
  }
  function adjust(row, action) {
    const excluded = result.excluded.filter(item => item.id !== row.id);
    const included = result.included.filter(id => id !== row.id);
    if (action === 'exclude') excluded.push({ ...row, wasIncluded: result.included.includes(row.id) });
    if (action === 'include' || (action === 'restore' && row.wasIncluded)) included.push(row.id);
    run(result.filter, excluded, included);
  }
  const controls = { adjust, busy, included: result?.included };
  return <section aria-busy={busy} aria-label={group ? '临时归集' : '月度支出体检'}>
    <p>{month === 'all' ? '全部月份' : month} · 只读分析</p>
    <Feedback {...task} />
    {group ? <Group key={String(privateMode)} {...{ result, controls, run }} /> : result ? <MonthComparison {...{ result, controls }} /> :
      <Action primary disabled={busy} onClick={() => run()}>查看支出变化</Action>}
    {result?.excluded.length > 0 && <Records {...controls} rows={result.excluded}
      title={'已临时排除 ' + result.excluded.length + ' 笔'} excluded open />}
  </section>;
}
