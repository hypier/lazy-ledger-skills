import React, { useState } from 'react';
import * as api from '../../workbench-api.mjs';
import { ChartTypeToggle, TrendChart } from '../charts.jsx';
import { checked, Icon, metrics, range, Status, useRead, useReport } from './shared.jsx';
import './daily.css';

function daysInMonth(month) {
  const [year, index] = month.split('-').map(Number);
  return new Date(Date.UTC(year, index, 0)).getUTCDate();
}

const dayOf = row => Number(row.date.slice(8));
const dateAt = (month, index) => month + '-' + String(index + 1).padStart(2, '0');

function buildSeries(id, label, month, rows, size, basis) {
  const recorded = new Set();
  const values = Array(size).fill(0);
  let last = 0;
  for (const row of rows) {
    const day = dayOf(row);
    const index = day - 1;
    if (index < 0 || index >= size) continue;
    values[index] = row[basis];
    last = Math.max(last, day);
    recorded.add(index);
  }
  return { id, label, month, values: values.slice(0, last), recorded };
}

function Trend({ current, basis, chartType, hoveredDay, hover, select, comparison, size, selectedDay }) {
  const { report, data, money, showDetail, open, monthly } = useReport();
  const prior = comparison?.previous_period;
  const state = useRead(async signal => {
    if (!prior?.start || !prior.end || comparison.previous_count === 0) return [];
    const month = prior.start.slice(0, 7);
    const result = checked(await api.workbench(new URLSearchParams({ month }), signal), data);
    if (result.monthly_report.month !== month) throw new Error();
    return result.monthly_report.by_day.filter(row => row.date >= prior.start && row.date <= prior.end);
  });
  const previous = (state.result || []).filter(row => row.counts[basis] > 0);
  const plotted = previous.filter(row => dayOf(row) <= size);
  const priorLabel = previous.length > 0 && <><i />上月同期 {money(comparison.previous_totals[basis])}</>;
  const series = [buildSeries('current', '本月' + metrics[basis], report.month, current, size, basis)];
  if (plotted.length > 0) {
    series.push(buildSeries('prior', '上月同期', prior.start.slice(0, 7), plotted, size, basis));
  }
  return <div data-flow={basis} data-chart={chartType} className="ls-trend">
    {(monthly || priorLabel) && <div className="ls-legend">
      <span><i />本月{metrics[basis]} {money(report.totals[basis])}</span>
      {priorLabel && (showDetail ? <button type="button" className="ls-link"
        onClick={() => showDetail({ period: prior, basis })}>{priorLabel}</button> : <span>{priorLabel}</span>)}
    </div>}
    <TrendChart flow={basis} chartType={chartType} series={series} size={size} selectedDay={selectedDay}
      peakMode={monthly ? 'dated' : 'primary'}
      money={money} animationKey={report.month + ':' + basis + ':' + chartType}
      className="ls-plot" chartClassName={series.some(line => line.values.some(v => Math.abs(v) >= 1000))
        ? 'ls-chart ls-wide-axis' : 'ls-chart'}
      ariaLabel={'每日' + metrics[basis] + '，左右键查看日期，回车查看流水，Tab 选择明细'}
      hoveredDay={hoveredDay} onHoverDay={(index, keep) => {
        hover(index);
        if (keep && report.by_day.some(row => dayOf(row) === index + 1)) select(dateAt(report.month, index));
      }}
      onOpen={(line, dayIdx) => {
        const day = dateAt(line.month, dayIdx);
        if (line.month === report.month) select(day);
        open({ day, basis }, line.month);
      }} />
    {state.error && <Status state={state} label="上月趋势" />}
    {(monthly || previous.length > 0 || chartType === 'curve') && <p className="ls-note">{chartType === 'bar'
      ? '柱高表示当日' + metrics[basis] + '，未记录日留空。'
      : '未记录日按零描线。'}
      {previous.length > 0 && '上月对比期为 ' + range(prior) + '。'}
      {plotted.length < previous.length && '本月较短，超出日期仅计入上月合计。'}</p>}
  </div>;
}

function DayLine({ rows, date, basis, change }) {
  const { money, open, monthly } = useReport();
  const row = rows.find(item => item.date === date);
  const count = row?.counts[basis];
  const label = metrics[basis];
  return <div className="ls-dayline">
    <label>
      <Icon name="calendar" />{Number(date.slice(5, 7))} 月 {Number(date.slice(8))} 日<Icon name="down" />
      <select aria-label="查看日期" value={date} onChange={event => change(event.target.value)}>
        {!row && <option disabled value={date}>{date}</option>}
        {rows.map(item => <option key={item.date}>{item.date}</option>)}
      </select>
    </label>
    {monthly ? <small>{row ? row.count + ' 笔' : '暂无收支'}</small> :
      count ? <button type="button" data-flow={basis} aria-label={'查看' + date + label + '流水'}
      aria-description={money(row[basis]) + ' · ' + count + ' 笔'} onClick={() => open({ day: date, basis })}>
      <span>{label} {count} 笔</span><strong>{money(row[basis])}</strong>
    </button> : <small>暂无{label}</small>}
    <button type="button" className="ls-link" aria-label="当日流水" disabled={!row}
      onClick={() => open({ day: date })}><span>当日</span>流水<Icon name="next" /></button>
    {monthly && <div className="ls-daily">{Object.entries(metrics).map(([key, name]) =>
      <button key={key} type="button" data-flow={key} aria-label={'查看' + date + name + '流水'}
        aria-description={money(row?.[key]) + ' · ' + (row?.counts[key] ?? 0) + ' 笔'} disabled={!row?.counts[key]}
        onClick={() => open({ day: date, basis: key })}>
        <small>{name} · {row?.counts[key] ?? 0} 笔</small><strong>{money(row?.[key])}</strong>
      </button>)}</div>}
  </div>;
}

export function DailyTrend({ basis, setBasis }) {
  const { report, data, summary, hidden, monthly } = useReport();
  const [chartType, setChartType] = useState(monthly ? 'curve' : 'bar');
  const [selected, select] = useState('');
  const [hoveredDay, hover] = useState(null);
  const hovered = !hidden && hoveredDay != null ? dateAt(report.month, hoveredDay) : '';
  const rows = report.by_day;
  // Include any later recognition dates already counted in this month's totals.
  const size = !monthly && data.today.slice(0, 7) === report.month
    ? Math.max(Number(data.today.slice(8)), ...rows.map(dayOf)) : daysInMonth(report.month);
  const current = rows.filter(row => row.counts[basis] > 0);
  const peak = !monthly && !hidden && current.length
    ? current.reduce((a, b) => Math.abs(b[basis]) > Math.abs(a[basis]) ? b : a) : current.at(-1);
  const active = rows.find(row => row.date === selected) || peak || rows.at(-1);
  const comparison = summary.result?.comparison;
  const plot = !rows.length ? <p className="ls-note">该月暂无收支流水。</p> :
    hidden ? <p className="ls-note">金额和趋势图已隐藏。可按日期查看流水。</p> :
    current.length ? <Trend key={comparison?.previous_period?.start || 'current'}
      {...{ current, basis, chartType, hoveredDay, hover, select, comparison, size }}
      selectedDay={dayOf(active) - 1} /> :
    <p className="ls-note">该月暂无{metrics[basis]}记录。</p>;
  return <section className="ls-day-trend" aria-label="每日趋势">
    <div className="ls-head">
      <h2>每日趋势</h2>
      <div className="ls-actions">
        <div role="group" aria-label="趋势指标" className="ls-flow-toggle">
          {['expense', 'income', 'refund'].map(key => <button type="button" key={key} aria-pressed={basis === key}
            onClick={() => { setBasis(key); select(''); hover(null); }}>{metrics[key]}</button>)}
        </div>
        <ChartTypeToggle value={chartType} onChange={setChartType} />
      </div>
    </div>
    {plot}
    {active && <DayLine rows={rows} date={hovered || active.date} basis={basis}
      change={date => { select(date); hover(null); }} />}
  </section>;
}
