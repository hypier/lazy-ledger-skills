import React, { useState } from 'react';
import * as api from '../../workbench-api.mjs';
import { checked, metrics, range, Section, Status, useRead, useReport } from './shared.jsx';

function daysInMonth(month) {
  const [year, index] = month.split('-').map(Number);
  return new Date(Date.UTC(year, index, 0)).getUTCDate();
}

const dayOf = row => Number(row.date.slice(8));

function Plot({ current, previous, size, basis, active, hover, select }) {
  const { money, open } = useReport();
  const days = Array.from({ length: size }, (_, i) => i + 1);
  const values = [...current, ...previous].map(row => row[basis]);
  const high = Math.max(0, ...values);
  const low = Math.min(0, ...values);
  const rough = Math.max(.01, (high - low) / 4);
  const base = 10 ** Math.floor(Math.log10(rough));
  const step = [1, 2, 2.5, 5, 10].find(n => n * base >= rough) * base;
  const top = Math.ceil(high / step);
  const count = Math.max(1, top - Math.floor(low / step));
  const x = day => (day - 1) / (size - 1) * 100;
  const y = value => (top - value / step) / count * 100;
  const rows = new Map(current.map(row => [dayOf(row), row]));
  const peak = current.reduce((a, b) => Math.abs(a[basis]) >= Math.abs(b[basis]) ? a : b);
  function line(series, fill) {
    const entries = new Map(series.map(row => [dayOf(row), row[basis]]));
    const last = dayOf(series.at(-1));
    const points = days.slice(0, last).map(day => [x(day), y(entries.get(day) || 0)]);
    // Keep interpolation between samples monotone, including days with no entries.
    const path = points.map(([px, py], i) => {
      if (!i) return 'M' + px + ',' + py;
      const [prev, from] = points[i - 1];
      const mid = (prev + px) / 2;
      return 'C' + mid + ',' + from + ' ' + mid + ',' + py + ' ' + px + ',' + py;
    }).join(' ');
    return <>
      {fill && <path d={path + ' V' + y(0) + ' H0 Z'} fill="var(--ls-green)" opacity=".09" />}
      <path d={path} fill="none" stroke={fill ? 'var(--ls-green)' : '#748fff'}
        strokeWidth={fill ? 2.8 : 2} strokeDasharray={fill ? undefined : '5 4'} vectorEffect="non-scaling-stroke" />
    </>;
  }
  return <div className="ls-plot">
    {Array.from({ length: count + 1 }, (_, i) => <span key={i} className="ls-guide" aria-hidden="true"
      style={{ top: i / count * 100 + '%' }}><span>{Number(((top - i) * step).toFixed(2)).toLocaleString('zh-CN')}</span></span>)}
    <svg viewBox="0 0 100 100" preserveAspectRatio="none" aria-hidden="true">
      {previous.length > 0 && line(previous, false)}{line(current, true)}
    </svg>
    {previous.map(row => <span className="ls-prior" key={row.date} aria-hidden="true"
      style={{ left: x(dayOf(row)) + '%', top: y(row[basis]) + '%' }} />)}
    {peak[basis] !== 0 && <span className="ls-peak" aria-hidden="true"
      style={{ left: Math.max(17, Math.min(83, x(dayOf(peak)))) + '%', top: y(peak[basis]) + '%' }}>
      {dayOf(peak)}日 {money(peak[basis])}
    </span>}
    {days.map(day => {
      const row = rows.get(day);
      const selected = row && row.date === active.date;
      return <React.Fragment key={day}>
        {(day === 1 || day === size || (day % 5 === 0 && day < size - 2)) &&
          <span className="ls-day" style={{ left: x(day) + '%' }} aria-hidden="true">{day}日</span>}
        {row && <button className="ls-point" type="button" aria-label={'查看' + row.date + '流水'}
          style={{ left: x(day) + '%', width: 100 / (size - 1) + '%' }}
          title={row.date + ' · ' + metrics[basis] + ' ' + money(row[basis]) + ' · ' + row.counts[basis] + ' 笔'}
          onPointerEnter={() => hover(row.date)} onPointerLeave={() => hover('')}
          onFocus={() => hover(row.date)} onBlur={() => hover('')}
          onClick={() => { select(row.date); open({ day: row.date }); }}>
          <span className={selected ? 'ls-current' : ''} style={{ top: y(row[basis]) + '%' }} />
        </button>}
      </React.Fragment>;
    })}
  </div>;
}

function Trend({ basis, active, hover, select, comparison }) {
  const { report, data, money, showDetail } = useReport();
  const prior = comparison?.previous_period;
  const state = useRead(async signal => {
    if (!prior?.start || !prior.end || comparison.previous_count === 0) return [];
    const month = prior.start.slice(0, 7);
    const result = checked(await api.workbench(new URLSearchParams({ month }), signal), data);
    if (result.monthly_report.month !== month) throw new Error();
    return result.monthly_report.by_day.filter(row => row.date >= prior.start && row.date <= prior.end);
  });
  const previous = state.result || [];
  const size = daysInMonth(report.month);
  const plotted = previous.filter(row => dayOf(row) <= size);
  return <>
    <div className="ls-legend">
      <span><i />本月 {money(report.totals[basis])}</span>
      {previous.length > 0 && <button type="button" className="ls-link"
        onClick={() => showDetail({ period: prior, basis })}><i />上月同期 {money(comparison.previous_totals[basis])}</button>}
    </div>
    <Plot current={report.by_day} previous={plotted} size={size}
      basis={basis} active={active} hover={hover} select={select} />
    {state.error && <Status state={state} label="上月趋势" />}
    <p className="ls-note">圆点表示有流水的日期，未记录日按零描线。
      {previous.length > 0 && '上月对比期为 ' + range(prior) + '。'}
      {plotted.length < previous.length && '本月较短，超出日期仅计入上月合计。'}</p>
  </>;
}

export function DailyTrend() {
  const { report, summary, money, hidden, open } = useReport();
  const [selected, select] = useState('');
  const [hovered, hover] = useState('');
  const [basis, setBasis] = useState('expense');
  const rows = report.by_day;
  const active = rows.find(row => row.date === (hovered || selected)) || rows.at(-1);
  const comparison = summary.result?.comparison;
  return <Section title="每日收支" action={<select aria-label="趋势指标" value={basis} onChange={e => setBasis(e.target.value)}>
    {Object.entries(metrics).map(([key, label]) => <option key={key} value={key}>{label}趋势</option>)}
  </select>}>
    {active ? <>
      {hidden ? <p className="ls-note">金额和趋势图已隐藏。可按日期查看流水。</p> :
        <Trend key={comparison?.previous_period?.start || 'current'} {...{ basis, active, hover, select, comparison }} />}
      <div className="ls-head ls-select-day">
        <select aria-label="查看日期" value={active.date} onChange={e => { select(e.target.value); hover(''); }}>
          {rows.map(row => <option key={row.date}>{row.date}</option>)}
        </select>
        <button type="button" className="ls-link" onClick={() => open({ day: active.date })}>当日流水 · {active.count} 笔</button>
      </div>
      <div className="ls-daily">{Object.entries(metrics).map(([key, label]) =>
        <button key={key} type="button" aria-label={'查看' + active.date + label + '流水'}
          aria-description={money(active[key]) + ' · ' + active.counts[key] + ' 笔'} disabled={!active.counts[key]}
          onClick={() => open({ day: active.date, basis: key })}>
          <small>{label} · {active.counts[key]} 笔</small><strong>{money(active[key])}</strong>
        </button>)}</div>
    </> : <p className="ls-note">该月暂无收支流水。</p>}
  </Section>;
}
