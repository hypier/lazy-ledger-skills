import React, { useState } from 'react';
import { monthlyTrend, incomeForMonth } from '../../workbench-view.mjs';
import { Icon } from '../icons.jsx';
import { ChartTypeToggle, MonthlyBarChart } from '../charts.jsx';
import { Loading } from '../loading.jsx';
import { CategoryRanking, CategoryShare } from './dimensions.jsx';
import { ReportContext, metrics, useRead } from './shared.jsx';
import './months.css';

const labels = { ...metrics, net: '结余' };
const monthName = month => month.slice(0, 4) + ' 年 ' + Number(month.slice(-2)) + ' 月';

function MonthBars({ rows, money, drill, selection, select, hint }) {
  const [mode, setMode] = useState('flows');
  const [chartType, setChartType] = useState('bar');
  const active = rows.find(row => row.month === selection) ?? rows.at(-1);
  const series = mode === 'flows' ? ['income', 'expense'] : [mode];
  return <>
    <div className="mt-trend-head">
      <span>{monthName(rows[0].month)} 至 {monthName(rows.at(-1).month)}</span>
      <div className="mt-controls">
        <ChartTypeToggle value={chartType} onChange={setChartType} />
        <select aria-label="月度趋势指标" value={mode} onChange={event => setMode(event.target.value)}>
          <option value="flows">收入与支出</option>
          {Object.entries(labels).map(([key, label]) => <option key={key} value={key}>{label}</option>)}
        </select>
      </div>
    </div>
    <MonthlyBarChart rows={rows} series={series} labels={labels} activeMonth={active.month}
      chartType={chartType} onSelect={select} onDrill={drill} money={money}
      animationKey={mode + ':' + chartType} />
    <div className="mt-values" aria-live="polite">
      <strong>{monthName(active.month)}</strong>
      {active.net == null ? <span>暂无收支记录</span> : series.map(key =>
        <button type="button" key={key} aria-label={'查看' + active.month + labels[key] + '流水'}
          onClick={() => drill({ basis: key }, active.month)}>
          <i className={'mt-' + key} />{labels[key]} <b>{money(active[key])}</b><Icon name="next" />
        </button>)}
    </div>
    <p>{hint || <><span>点选月份查看收入分类。</span>{mode === 'net' ? '结余为收入加退款再减支出。' : '退款单列，不冲减支出。'}</>}</p>
  </>;
}

function ReadMonths({ data, refresh, ...props }) {
  const state = useRead(signal => monthlyTrend(data, signal));
  if (state.error) {
    const stale = state.error.code === 'stale_revision';
    return <div className="v5-status" role="alert">{stale ? '账本已更新，请刷新后查看趋势。' : '月度趋势读取失败。'}
      <button type="button" onClick={stale ? refresh : state.retry}>{stale ? '刷新账本' : '重试'}</button>
    </div>;
  }
  if (!state.result) return <Loading>正在读取月度趋势…</Loading>;
  if (!state.result.some(row => row.net != null)) return <p className="mt-no-data">这段时间还没有收支记录。</p>;
  return <MonthBars rows={state.result} {...props} />;
}

function IncomeCategories({ data, month, refresh, ...props }) {
  const state = useRead(signal => incomeForMonth(data, month, signal));
  if (state.error) return <p className="v5-status" role="alert">收入分类未能更新。
    <button type="button" onClick={state.error.code === 'stale_revision' ? refresh : state.retry}>重新载入</button>
  </p>;
  if (!state.result) return <Loading>正在读取收入分类…</Loading>;
  return <MonthCategories report={state.result} {...props} />;
}

function MonthCategories({ report, money, hidden, drill, monthly, basis = 'income' }) {
  const open = filters => drill(filters, report.month);
  const List = monthly ? CategoryRanking : CategoryShare;
  return <ReportContext.Provider value={{ report, money, hidden, open }}>
    <List basis={basis} title={monthName(report.month) + metrics[basis] + '分类'} />
  </ReportContext.Provider>;
}

export function MonthTrendSection({ data, money, hidden, drill, refresh, onSelectMonth }) {
  return <section className="v5-months v5-months-full" aria-label="近 12 个月趋势">
    <div className="mt-section-head">
      <h2>近 12 个月趋势</h2>
      <small>点击月份可切换整页</small>
    </div>
    {hidden ? <p className="mt-no-data"><Icon name="hidden" />金额和趋势图已隐藏</p> :
      <ReadMonths {...{ data, money, drill, refresh, selection: data.month,
        select: month => onSelectMonth?.(month),
        hint: '悬停查看各月收入、支出、退款与结余，点击月份切换整页。结余为收入加退款再减支出。' }} />}
  </section>;
}

export function MonthInsights({ data, money, hidden, drill, refresh, monthly, dailyBasis }) {
  const [selection, select] = useState(data.month);
  const month = hidden ? data.month : selection;
  const heading = monthly ? '近 12 个月趋势' : '每月趋势';
  const list = { money, hidden, drill, monthly };
  // When income is already in the daily view, use this month's second list for expenses.
  const basis = dailyBasis === 'income' ? 'expense' : 'income';
  return <div className={monthly ? 'ls-analysis ls-month-comparison' : 'ls-columns ls-trends'}>
    <section className="v5-months" aria-label={heading}>
      <h2>{heading}</h2>
      {hidden ? <p className="mt-no-data"><Icon name="hidden" />金额和趋势图已隐藏</p> :
        <ReadMonths {...{ data, money, drill, refresh, selection, select }} />}
    </section>
    {month === data.month ? <MonthCategories report={data.monthly_report} basis={basis} {...list} /> :
      <IncomeCategories key={month} {...{ data, month, refresh }} {...list} />}
  </div>;
}
