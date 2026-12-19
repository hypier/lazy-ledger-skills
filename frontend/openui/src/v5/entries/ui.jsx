import React from 'react';
import { money, types } from '../../workbench-panels.jsx';

export { money, types };
export const named = values => values.map(value => ({ id: value, label: value }));
export const typeOptions = Object.entries(types).map(([id, label]) => ({ id, label }));

const icons = {
  expense: 'M5 5l14 14M7 19h12V7',
  income: 'M5 19 19 5M7 5h12v12',
  transfer: 'M3 7h18l-4-4M21 17H3l4 4',
  refund: 'M8 3 3 8l5 5M3 8h12a6 6 0 0 1 0 12H6',
  balance_adjustment: 'M4 7h5m5 0h6M4 17h9m5 0h2M9 4v6m8 4v6',
  search: 'M18 10a8 8 0 1 1-16 0 8 8 0 0 1 16 0Zm-2 6 6 6',
  close: 'M5 5l14 14M5 19 19 5',
  refresh: 'M4 10a8 8 0 1 1 1 7M4 4v6h6',
  edit: 'M4 16 16 4l4 4L8 20H4zM13 7l4 4',
  filter: 'M3 6h18M6 12h12M9 18h6',
  check: 'M4 12l5 5L20 6',
  left: 'M15 5l-7 7 7 7',
  right: 'M9 5l7 7-7 7',
};
export function Icon({ name }) {
  return <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7"
    strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><path d={icons[name]} /></svg>;
}

export function dateLabel(value) {
  const time = value?.slice(11, 19);
  return value ? value.slice(0, 10) + (time && !['00:00:00', '23:59:59'].includes(time) ? ' ' + time : '') : '—';
}

export function Select({ label, value, options, change, blank = '全部', required, disabled }) {
  return <label>{label}
    <select aria-label={label} value={value || ''} onChange={event => change(event.target.value)} required={required} disabled={disabled}>
      <option value="">{blank}</option>
      {value && !options.some(item => item.id === value) && <option value={value}>{value}</option>}
      {options.map(item => <option key={item.id} value={item.id}>{item.label}</option>)}
    </select>
  </label>;
}

export function Review({ rows, currency, label }) {
  return <ul className="ve-review" aria-label={label}>
    {rows.map((row, i) => <li key={row.id || i}>
      <div>
        <strong>{[row.advance ? '垫付' : types[row.type], row.merchant || row.note || row.category].filter(Boolean).join(' · ')}</strong>
        <small>{[dateLabel(row.occurred_at), row.category, row.account || '未指定账户', row.to_account].filter(Boolean).join(' · ')}</small>
        {row.account_reason && <small>{row.account_reason}</small>}
        {row.id && <small>{row.id}</small>}
      </div>
      <strong className="ve-number">{row.amount == null ? '缺少金额' : money(row.amount, currency)}</strong>
    </li>)}
  </ul>;
}
