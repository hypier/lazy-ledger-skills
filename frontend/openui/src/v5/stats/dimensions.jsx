import React, { useState } from 'react';
import { ListBullets } from '@phosphor-icons/react';
import { categoryColor, CategoryIcon } from '../../category-icons.jsx';
import { DonutChart } from '../charts.jsx';
import { Bars, Icon, metrics, Section, useReport } from './shared.jsx';
import { DailyTrend } from './daily.jsx';
import './composition.css';

const percent = new Intl.NumberFormat('zh-CN', { style: 'percent', maximumFractionDigits: 1 });
function shareLabel(value, total) {
  const ratio = value / total;
  return ratio > 0 && ratio < .001 ? '<0.1%' : percent.format(ratio);
}
const descending = (a, b) => Math.abs(b.value) - Math.abs(a.value);

function categoryRows(report, basis, hidden) {
  const key = basis === 'expense' ? 'by_category' : 'by_' + basis + '_category';
  return Object.entries(report[key]).map(([label, value]) => ({
    label, value, count: report[key + '_counts'][label], color: categoryColor(label),
    filters: basis === 'income' ? { basis, income_group: label } : { basis, category: label },
  })).sort(hidden ? (a, b) => a.label.localeCompare(b.label, 'zh-CN') : descending);
}

function composition(report, basis, hidden) {
  const label = metrics[basis];
  const total = report.totals[basis];
  const categories = categoryRows(report, basis, hidden);
  const hasNegative = categories.some(row => row.value < 0);
  const showShares = !hidden && total > 0 && !hasNegative;
  const rows = categories.map(row => ({ ...row,
    share: showShares && shareLabel(row.value, total), name: '查看' + row.label + label + '构成流水',
  }));
  const note = !hidden && rows.length > 0 && !showShares &&
    label + (hasNegative ? '分类含负数' : '合计不大于零') + '，不显示占比。';
  return { label, total, rows, showShares, note };
}

export function CategoryShare({ basis, change, title }) {
  const { report, hidden, money } = useReport();
  const [hover, highlight] = useState('');
  const { label, total, rows, showShares, note } = composition(report, basis, hidden);
  const showRing = showShares && !!change;
  const active = rows.find(row => row.label === hover);
  return <Section title={title || label + (change ? '占比' : '分类')} action={<div className="ls-actions">
    <small>共 {rows.length} 类</small>
    {change && <div className="ls-tabs" role="group" aria-label="收支占比">
      {['expense', 'income'].map(key => <button type="button" key={key} aria-label={metrics[key] + '占比'}
        aria-pressed={basis === key} onClick={() => change(key)}>{metrics[key]}</button>)}
    </div>}
  </div>}>
    {note && <p className="ls-note">{note}</p>}
    <div className={showRing ? 'ls-composition' : undefined}>
      {showRing && <DonutChart rows={rows} total={total} active={active} centerLabel={'本月' + label}
        money={money} ariaLabel={'本月' + label + '分类环形图'} animationKey={basis} />}
      <Bars rows={rows} onHighlight={showRing ? highlight : undefined}
        animationKey={basis} empty={'该月暂无计入统计的' + label + '。'} />
    </div>
  </Section>;
}

const visibleCategories = 5;

export function CategoryRanking({ basis, title, compact = false }) {
  const { report, money, hidden, open } = useReport();
  const [expanded, setExpanded] = useState(false);
  const { label, total, rows, showShares, note } = composition(report, basis, hidden);
  const rest = compact ? rows.slice(visibleCategories) : [];
  let visible = rows;
  if (rest.length && !expanded) {
    // Aggregate in cents before formatting the amount and its share.
    const value = rest.reduce((sum, row) => sum + Math.round(row.value * 100), 0) / 100;
    visible = [...rows.slice(0, visibleCategories), {
      other: true, label: '其他 ' + rest.length + ' 类', color: 'var(--category-slate)',
      count: rest.reduce((sum, row) => sum + row.count, 0), value,
      share: showShares && shareLabel(value, total),
    }];
  }
  const heading = title || label + '构成';
  return <section className="ls-ranking" aria-label={heading}>
    <div className="ls-head">
      <h2>{heading}</h2>
      {rest.length ? <button type="button" className="ls-link" aria-expanded={expanded}
        onClick={() => setExpanded(!expanded)}>
        {expanded ? '收起' : '全部 ' + rows.length + ' 类'}<Icon name={expanded ? 'down' : 'next'} />
      </button> : !!rows.length && <small>共 {rows.length} 类</small>}
    </div>
    {!rows.length && <p className="ls-note">该月暂无计入统计的{label}。</p>}
    {note && <p className="ls-note">{note}</p>}
    {showShares && !!rows.length && <div className="ls-ribbon" aria-hidden="true">
      {visible.filter(row => row.value > 0).map(row =>
        <span key={row.name || 'other'} style={{ flexGrow: Math.round(row.value * 100), backgroundColor: row.color }} />)}
    </div>}
    <div className="ls-rank-list">
      {visible.map(row => <button type="button" className="ls-rank-row" key={row.name || 'other'}
        aria-label={row.name || row.label} aria-expanded={row.other ? false : undefined}
        aria-description={[money(row.value), row.count + ' 笔', row.share].filter(Boolean).join(' · ')}
        onClick={() => row.other ? setExpanded(true) : open(row.filters)}>
        <span className="ls-rank-icon" style={{ '--tone': row.color }}>
          {row.other ? <ListBullets size={20} aria-hidden="true" /> : <CategoryIcon category={row.label} />}
        </span>
        <span className="ls-rank-label">{row.label}<small>{row.count} 笔</small></span>
        <small>{row.share}</small>
        <strong>{money(row.value)}</strong><Icon name="next" />
      </button>)}
    </div>
  </section>;
}

export function Daily() {
  const [basis, setBasis] = useState('expense');
  return <DailyAnalysis basis={basis} setBasis={setBasis} />;
}

export function DailyAnalysis({ basis, setBasis }) {
  const { monthly, report } = useReport();
  if (report.count === 0) return <p className="ls-empty">
    <Icon name="calendar" />该月暂无收支流水，{monthly ? '空白月份不能视为零消费。' : '可切换月份查看。'}
  </p>;
  return <div className="ls-analysis">
    <DailyTrend basis={basis} setBasis={setBasis} />
    <CategoryRanking key={basis} basis={basis} compact={!monthly} />
  </div>;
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
