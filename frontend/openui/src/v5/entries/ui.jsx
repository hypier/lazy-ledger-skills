import React from 'react';
import { money, types } from '../../workbench-panels.jsx';

export { money, types };
export const named = values => values.map(value => ({ id: value, label: value }));
export const typeOptions = Object.entries(types).map(([id, label]) => ({ id, label }));

export { Icon } from '../icons.jsx';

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
