import React, { createContext, useContext, useEffect, useState } from 'react';
import { displayMoney } from '../../money-display.mjs';

export const ReportContext = createContext(null);
export const useReport = () => useContext(ReportContext);
export const metrics = { income: '家庭收入', expense: '支出', refund: '退款' };
export const types = { ...metrics, income: '收入', transfer: '转账', balance_adjustment: '余额调整' };
export const palette = ['#49b398', '#748fff', '#ffb287', '#b79aee', '#77b5fa', '#e79ea1', '#f3cc77', '#90a9c9'];
export const range = period => typeof period === 'string' ? period :
  period?.start && period.end ? period.start + ' 至 ' + period.end : period?.label || period?.month;
export const within = (row, period) => row.occurred_at.slice(0, 10) >= period.start && row.occurred_at.slice(0, 10) <= period.end;

const format = new Intl.NumberFormat('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
export function amount(value, currency, hidden) {
  if (hidden) return '••••';
  return displayMoney(value == null ? null : format.format(value), currency);
}

export function checked(result, data) {
  if ((result.write_token != null && result.write_token !== data.write_token) ||
      (result.revision != null && result.revision !== data.revision) ||
      (result.currency && result.currency !== data.currency)) {
    throw new Error('账本已更新，请刷新后核对。');
  }
  return result;
}

// Each keyed reader belongs to one month and revision. Hide stale results on retry.
export function useRead(read) {
  const [attempt, setAttempt] = useState(0);
  const [state, setState] = useState({});
  useEffect(() => {
    const controller = new AbortController();
    const { signal } = controller;
    read(signal).then(result => {
      if (!signal.aborted) setState({ result });
    }).catch(error => {
      if (!signal.aborted) setState({ error });
    });
    return () => controller.abort();
  }, [attempt]);
  return { ...state, retry() { setState({}); setAttempt(n => n + 1); } };
}

export function Status({ state, label }) {
  const context = useReport();
  if (!state.error) return <p className="ls-note" role="status">正在读取{label}…</p>;
  const stale = state.error.message?.includes('账本已更新');
  return <p role="alert" className="ls-error">
    {stale ? '账本已更新，请刷新后核对。' : state.error.code === 'Cannot analyze a future month'
      ? '请选择本月或已结束的月份。' : label + '读取失败，请检查本机服务。'}
    <button type="button" className="ls-link" onClick={stale && context ? context.refresh : state.retry}>{stale ? '刷新报表' : '重试'}</button>
  </p>;
}

const icons = {
  income: 'M5 19 19 5M6 5h13v13',
  expense: 'M5 5l14 14M6 19h13V6',
  refund: 'M8 4 3 9l5 5M3 9h12a5 5 0 0 1 0 10H9',
  next: 'm9 5 7 7-7 7',
  close: 'M5 5l14 14M19 5 5 19',
  report: 'M5 3h14v18H5zM9 8h6M9 12h6M9 16h3',
  chart: 'M3 3v17h18M6 14l5-6 4 4 6-7',
  ai: 'M10 5c1 6 3 8 8 9-5 1-7 3-8 8-1-5-3-7-8-8 5-1 7-3 8-9ZM18 2v6M15 5h6',
};
export function Icon({ name }) {
  return <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor"
    strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><path d={icons[name]} /></svg>;
}

export function Section({ title, action, children }) {
  return <section aria-label={title} className="ls-section">
    <div className="ls-head"><h2>{title}</h2>{action}</div>{children}
  </section>;
}

export function Track({ value, max, color }) {
  const { hidden } = useReport();
  return <span className="ls-track" aria-hidden="true">{!hidden && max > 0 &&
    <span className={value < 0 ? 'ls-negative' : ''} style={{ backgroundColor: color, width: Math.abs(value) / max * 100 + '%' }} />}
  </span>;
}

export function Bars({ rows, empty = '该月暂无记录。', onHighlight }) {
  const { money, hidden, open } = useReport();
  const max = Math.max(0, ...rows.map(r => Math.abs(r.value)));
  if (!rows.length) return <p className="ls-note">{empty}</p>;
  return <div className="ls-bars">{rows.map(({ label, count, value, color, filters, onClick, share, name }, i) =>
    <button type="button" key={name || label} className="ls-bar" aria-label={name || '查看' + label + '流水'}
      aria-description={[money(value), count != null && count + ' 笔', !hidden && share].filter(Boolean).join(' · ')}
      disabled={count === 0} onClick={onClick || (() => open(filters))}
      onPointerEnter={() => onHighlight?.(label)} onPointerLeave={() => onHighlight?.('')}
      onFocus={() => onHighlight?.(label)} onBlur={() => onHighlight?.('')}>
      <span>{label}{count != null && <small>{count} 笔</small>}</span>
      <Track value={value} max={max} color={color || palette[i % palette.length]} />
      <span className="ls-value">{money(value)}{!hidden && share && <small>{share}</small>}</span>
    </button>)}</div>;
}
