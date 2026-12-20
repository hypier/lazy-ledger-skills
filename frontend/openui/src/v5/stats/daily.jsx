import React, { useState } from 'react';
import * as api from '../../workbench-api.mjs';
import { ChartTypeToggle, TrendChart } from '../charts.jsx';
import { checked, metrics, range, Section, Status, useRead, useReport } from './shared.jsx';

function daysInMonth(month) {
  const [year, index] = month.split('-').map(Number);
  return new Date(Date.UTC(year, index, 0)).getUTCDate();
}

const dayOf = row => Number(row.date.slice(8));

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

function Trend({ current, basis, chartType, hover, select, comparison }) {
  const { report, data, money, showDetail, open } = useReport();
  const prior = comparison?.previous_period;
  const state = useRead(async signal => {
    if (!prior?.start || !prior.end || comparison.previous_count === 0) return [];
    const month = prior.start.slice(0, 7);
    const result = checked(await api.workbench(new URLSearchParams({ month }), signal), data);
    if (result.monthly_report.month !== month) throw new Error();
    return result.monthly_report.by_day.filter(row => row.date >= prior.start && row.date <= prior.end);
  });
  const previous = (state.result || []).filter(row => row.counts[basis] > 0);
  const size = daysInMonth(report.month);
  const plotted = previous.filter(row => dayOf(row) <= size);
  const priorLabel = previous.length > 0 && <><i />上月同期 {money(comparison.previous_totals[basis])}</>;
  const series = [buildSeries('current', '本月' + metrics[basis], report.month, current, size, basis)];
  if (plotted.length > 0) {
    series.push(buildSeries('prior', '上月同期', prior.start.slice(0, 7), plotted, size, basis));
  }
  return <div data-flow={basis} data-chart={chartType} className="ls-trend">
    <div className="ls-legend">
      <span><i />本月{metrics[basis]} {money(report.totals[basis])}</span>
      {priorLabel && (showDetail ? <button type="button" className="ls-link"
        onClick={() => showDetail({ period: prior, basis })}>{priorLabel}</button> : <span>{priorLabel}</span>)}
    </div>
    <TrendChart flow={basis} chartType={chartType} series={series} size={size}
      money={money} animationKey={report.month + ':' + basis + ':' + chartType}
      className="ls-plot" chartClassName="ls-chart"
      ariaLabel={'每日' + metrics[basis] + '，左右键查看日期，回车查看流水，Tab 选择明细'}
      onHoverDay={dayIdx => hover(dayIdx == null ? '' : report.month + '-' + String(dayIdx + 1).padStart(2, '0'))}
      onOpen={(line, dayIdx) => {
        const day = line.month + '-' + String(dayIdx + 1).padStart(2, '0');
        if (line.month === report.month) select(day);
        open({ day, basis }, line.month);
      }} />
    {state.error && <Status state={state} label="上月趋势" />}
    <p className="ls-note">{chartType === 'bar'
      ? '柱高表示当日' + metrics[basis] + '，未记录日留空。'
      : '未记录日按零描线，移动查看每日' + metrics[basis] + '，点击查看当日流水。'}
      {previous.length > 0 && '上月对比期为 ' + range(prior) + '。'}
      {plotted.length < previous.length && '本月较短，超出日期仅计入上月合计。'}</p>
  </div>;
}

export function DailyTrend({ basis, setBasis }) {
  const { report, summary, money, hidden, open } = useReport();
  const [chartType, setChartType] = useState('curve');
  const [selected, select] = useState('');
  const [hovered, hover] = useState('');
  const rows = report.by_day;
  const current = rows.filter(row => row.counts[basis] > 0);
  const active = rows.find(row => row.date === (hovered || selected)) || current.at(-1) || rows.at(-1);
  const comparison = summary.result?.comparison;
  return <Section title={'每日' + metrics[basis]} action={<div className="ls-actions">
    <ChartTypeToggle value={chartType} onChange={setChartType} />
    <select aria-label="趋势指标" value={basis}
      onChange={e => { setBasis(e.target.value); select(''); hover(''); }}>
      <option value="income">收入趋势</option>
      <option value="expense">支出趋势</option>
      <option value="refund">退款趋势</option>
    </select>
  </div>}>
    {active ? <>
      {hidden ? <p className="ls-note">金额和趋势图已隐藏。可按日期查看流水。</p> :
        current.length ? <Trend key={comparison?.previous_period?.start || 'current'}
          {...{ current, basis, chartType, active, hover, select, comparison }} /> :
        <p className="ls-note">该月暂无{metrics[basis]}记录。</p>}
      <div className="ls-head ls-select-day">
        <select aria-label="查看日期" value={active.date} onChange={e => { select(e.target.value); hover(''); }}>
          {rows.map(row => <option key={row.date}>{row.date}</option>)}
        </select>
        <button type="button" className="ls-link" onClick={() => open({ day: active.date })}>当日流水 · {active.count} 笔</button>
      </div>
      <div className="ls-daily">{Object.entries(metrics).map(([key, label]) =>
        <button key={key} type="button" data-flow={key} aria-label={'查看' + active.date + label + '流水'}
          aria-description={money(active[key]) + ' · ' + active.counts[key] + ' 笔'} disabled={!active.counts[key]}
          onClick={() => open({ day: active.date, basis: key })}>
          <small>{label} · {active.counts[key]} 笔</small><strong>{money(active[key])}</strong>
        </button>)}</div>
    </> : <p className="ls-note">该月暂无收支流水。</p>}
  </Section>;
}
