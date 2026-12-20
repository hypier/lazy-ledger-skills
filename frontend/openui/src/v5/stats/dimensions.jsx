import React, { useState } from 'react';
import { categoryColor } from '../../category-icons.jsx';
import { DonutChart } from '../charts.jsx';
import { Bars, metrics, Section, useReport } from './shared.jsx';
import { DailyTrend } from './daily.jsx';

const percent = new Intl.NumberFormat('zh-CN', { style: 'percent', maximumFractionDigits: 1 });
function shareLabel(value, total) {
  const ratio = value / total;
  return ratio > 0 && ratio < .001 ? '<0.1%' : percent.format(ratio);
}
const descending = (a, b) => Math.abs(b.value) - Math.abs(a.value);

function categoryRows(report, basis, hidden) {
  const expense = basis === 'expense';
  const totals = expense ? report.by_category : report.by_income_category;
  const counts = expense ? report.by_category_counts : report.by_income_category_counts;
  return Object.entries(totals).map(([label, value]) => ({
    label, value, count: counts[label], color: categoryColor(label),
    filters: expense ? { basis, category: label } : { basis, income_group: label },
  })).sort(hidden ? (a, b) => a.label.localeCompare(b.label, 'zh-CN') : descending);
}

export function CategoryShare({ basis, change, title }) {
  const { report, hidden, money } = useReport();
  const [hover, highlight] = useState('');
  const label = metrics[basis];
  const total = report.totals[basis];
  const categories = categoryRows(report, basis, hidden);
  const hasNegative = categories.some(row => row.value < 0);
  const showShares = !hidden && total > 0 && !hasNegative;
  const showRing = showShares && !!change;
  const rows = categories.map(row => ({ ...row,
    share: showShares && shareLabel(row.value, total), name: '查看' + row.label + label + '构成流水',
  }));
  const active = rows.find(row => row.label === hover);
  return <Section title={title || label + (change ? '占比' : '分类')} action={<div className="ls-actions">
    <small>共 {rows.length} 类</small>
    {change && <div className="ls-tabs" role="group" aria-label="收支占比">
      {['expense', 'income'].map(key => <button type="button" key={key} aria-label={metrics[key] + '占比'}
        aria-pressed={basis === key} onClick={() => change(key)}>{metrics[key]}</button>)}
    </div>}
  </div>}>
    {!hidden && !!rows.length && !showShares && <p className="ls-note">
      {label}{hasNegative ? '分类含负数' : '合计不大于零'}，不显示占比。
    </p>}
    <div className={showRing ? 'ls-composition' : undefined}>
      {showRing && <DonutChart rows={rows} total={total} active={active} centerLabel={'本月' + label}
        money={money} ariaLabel={'本月' + label + '分类环形图'} animationKey={basis} />}
      <Bars rows={rows} onHighlight={showRing ? highlight : undefined}
        animationKey={basis} empty={'该月暂无计入统计的' + label + '。'} />
    </div>
  </Section>;
}

export function Daily() {
  const [basis, setBasis] = useState('expense');
  return <>
    <DailyTrend basis={basis} setBasis={setBasis} />
    <div className="ls-columns">
      <CategoryShare basis="income" />
      <CategoryShare basis="expense" />
    </div>
  </>;
}

function Breakdown({ basis }) {
  const { report, hidden } = useReport();
  const [view, setView] = useState('category');
  const rows = view === 'category' ? categoryRows(report, basis, hidden) : report.by_day
    .filter(row => row.counts[basis] > 0)
    .map(row => ({ label: row.date, value: row[basis], count: row.counts[basis],
      color: basis === 'expense' ? 'var(--v5-spent)' : 'var(--v5-blue-bar)', filters: { basis, day: row.date } }));
  return <Section title={metrics[basis] + '明细'} action={<select aria-label="统计方式" value={view} onChange={e => setView(e.target.value)}>
    <option value="category">按分类</option><option value="date">按日期</option>
  </select>}><Bars rows={rows} animationKey={basis + ':' + view} /></Section>;
}

export function Categories() {
  const [basis, setBasis] = useState('expense');
  return <>
    <CategoryShare basis={basis} change={setBasis} />
    <div className="ls-columns"><Breakdown basis="expense" /><Breakdown basis="income" /></div>
  </>;
}
