import React, { useState } from 'react';
import { Bars, metrics, palette, Section, useReport } from './shared.jsx';
import { DailyTrend } from './daily.jsx';

const percent = new Intl.NumberFormat('zh-CN', { style: 'percent', maximumFractionDigits: 1 });
const descending = (a, b) => Math.abs(b.value) - Math.abs(a.value);

function categoryRows(report, basis) {
  const expense = basis === 'expense';
  const totals = expense ? report.by_category : report.by_income_category;
  const counts = expense ? report.by_category_counts : report.by_income_category_counts;
  return Object.entries(totals).map(([label, value]) => ({
    label, value, count: counts[label], filters: expense ? { basis, category: label } : { basis, income_group: label },
  })).sort(descending);
}

function ExpenseShare({ donut = false }) {
  const { report, hidden, money } = useReport();
  const [hover, highlight] = useState('');
  const total = report.totals.expense;
  const rows = categoryRows(report, 'expense').map(row => ({ ...row,
    share: total > 0 && percent.format(row.value / total), name: '查看' + row.label + '支出构成流水',
  }));
  const active = rows.find(row => row.label === hover);
  let end = 0;
  const stops = !hidden && donut && total > 0 && rows.map(({ value }, i) => {
    const start = end;
    end += value / total * 100;
    return palette[i % palette.length] + ' ' + start + '% ' + end + '%';
  });
  return <Section title={donut ? '支出占比' : '支出分类'} action={<small>共 {rows.length} 类</small>}>
    <div className={stops ? 'ls-composition' : undefined}>
      {stops && <div className="ls-donut" role="img" aria-label="本月支出分类环形图"
        style={{ backgroundImage: 'conic-gradient(' + stops.join(',') + ')' }}>
        <span>{active?.label || '本月支出'}<strong>{money(active?.value ?? total)}</strong></span>
      </div>}
      <Bars rows={rows} onHighlight={highlight} empty="该月暂无计入统计的支出。" />
    </div>
  </Section>;
}

export function Daily() {
  return <div className="ls-columns ls-trends"><DailyTrend /><ExpenseShare /></div>;
}

function Breakdown({ basis }) {
  const { report } = useReport();
  const [view, setView] = useState('category');
  const rows = view === 'category' ? categoryRows(report, basis) : report.by_day
    .filter(row => row.counts[basis] > 0)
    .map(row => ({ label: row.date, value: row[basis], count: row.counts[basis], filters: { basis, day: row.date } }));
  return <Section title={metrics[basis] + '明细'} action={<select aria-label="统计方式" value={view} onChange={e => setView(e.target.value)}>
    <option value="category">按分类</option><option value="date">按日期</option>
  </select>}><Bars rows={rows} /></Section>;
}

export function Categories() {
  return <><ExpenseShare donut /><div className="ls-columns"><Breakdown basis="expense" /><Breakdown basis="income" /></div></>;
}
