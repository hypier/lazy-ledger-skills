import React, { useId, useRef, useState } from 'react';
import { CategoryIcon } from '../../category-icons.jsx';
import { money, types } from '../../workbench-panels.jsx';
import { Icon } from '../icons.jsx';

export { money, types, Icon };
export const named = values => values.map(value => ({ id: value, label: value }));
export const typeOptions = Object.entries(types).map(([id, label]) => ({ id, label }));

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

function normalizeOptions(options) {
  const seen = new Set();
  const result = [];
  for (const item of options || []) {
    const obj = typeof item === 'string' ? { value: item, label: item } : { value: String(item.value ?? item.id ?? ''), label: String(item.label ?? item.value ?? item.id ?? '') };
    if (!obj.value || seen.has(obj.value)) continue;
    seen.add(obj.value);
    result.push(obj);
  }
  return result;
}

export function ComboField({
  name, label, value, defaultValue, onChange, options = [], placeholder,
  required, readOnly, disabled, categoryIcons = false, className = '',
  allowCustom = true, emptyText = '暂无匹配，直接输入即可使用',
}) {
  const controlled = value !== undefined;
  const [inner, setInner] = useState(defaultValue ?? '');
  const current = controlled ? (value ?? '') : inner;
  const [open, setOpen] = useState(false);
  const [queryMode, setQueryMode] = useState(false);
  const [active, setActive] = useState(-1);
  const listId = useId();
  const wrapRef = useRef(null);
  const inputRef = useRef(null);
  const list = normalizeOptions(options);
  const q = queryMode ? current.trim().toLowerCase() : '';
  const filtered = q
    ? list.filter(item => item.label.toLowerCase().includes(q) || item.value.toLowerCase().includes(q))
    : list;
  const trimmed = current.trim();
  const exact = !!trimmed && list.some(item => item.value === trimmed || item.label === trimmed);
  const interactive = !readOnly && !disabled;

  function emit(next) {
    if (!controlled) setInner(next);
    onChange?.(next);
  }
  function pick(next) {
    emit(next);
    setOpen(false);
    setQueryMode(false);
    setActive(-1);
    inputRef.current?.focus();
  }
  function toggleList() {
    if (!interactive) return;
    setOpen(prev => {
      if (!prev) {
        setQueryMode(false);
        setActive(-1);
        inputRef.current?.focus();
      }
      return !prev;
    });
  }
  function handleKeyDown(event) {
    if (!interactive) return;
    if (event.key === 'ArrowDown') {
      event.preventDefault();
      if (!open) { setOpen(true); setQueryMode(false); setActive(0); }
      else setActive(i => filtered.length ? (i + 1) % filtered.length : -1);
    } else if (event.key === 'ArrowUp') {
      event.preventDefault();
      if (!open) { setOpen(true); setQueryMode(false); setActive(Math.max(0, filtered.length - 1)); }
      else setActive(i => filtered.length ? (i - 1 + filtered.length) % filtered.length : -1);
    } else if (event.key === 'Enter' && open && active >= 0 && filtered[active]) {
      event.preventDefault();
      pick(filtered[active].value);
    } else if (event.key === 'Escape' && open) {
      event.preventDefault();
      event.stopPropagation();
      setOpen(false);
      setActive(-1);
    }
  }

  return <label className={'ve-combo-label' + (className ? ' ' + className : '')}>
    <span>{label}</span>
    <span className="ve-combo" ref={wrapRef} onBlur={event => {
      if (!wrapRef.current?.contains(event.relatedTarget)) {
        setOpen(false);
        setQueryMode(false);
        setActive(-1);
      }
    }}>
      {categoryIcons && current && <span className="ve-combo-prefix" aria-hidden="true"><CategoryIcon category={current} /></span>}
      <input ref={inputRef} type="text" name={name} role="combobox" aria-autocomplete="list"
        aria-expanded={open && interactive} aria-controls={listId}
        className={[categoryIcons && current && 've-has-prefix', interactive && current && 've-has-value'].filter(Boolean).join(' ') || undefined}
        value={current} placeholder={placeholder} required={required} readOnly={readOnly} disabled={disabled}
        onFocus={() => { if (interactive && list.length) { setOpen(true); setQueryMode(false); } }}
        onChange={event => {
          emit(event.target.value);
          if (interactive) { setOpen(true); setQueryMode(true); setActive(-1); }
        }}
        onKeyDown={handleKeyDown} />
      {interactive && current && <button type="button" className="ve-combo-clear" aria-label={'清除' + label}
        tabIndex={-1} onMouseDown={e => { e.preventDefault(); emit(''); setQueryMode(true); inputRef.current?.focus(); }}>
        <Icon name="close" />
      </button>}
      {interactive && <button type="button" className="ve-combo-toggle" aria-label={'选择' + label}
        tabIndex={-1} aria-expanded={open} onMouseDown={e => { e.preventDefault(); toggleList(); }}>
        <Icon name="down" />
      </button>}
      {open && interactive && <div className="ve-combo-menu" id={listId} role="listbox" aria-label={label + '选项'}>
        {filtered.length > 0 ? filtered.slice(0, 60).map((item, i) => (
          <button type="button" key={item.value} role="option"
            aria-selected={current === item.value}
            className={i === active ? 've-combo-active' : undefined}
            onMouseDown={e => { e.preventDefault(); pick(item.value); }}>
            {categoryIcons && <CategoryIcon category={item.value} />}
            <span className="ve-combo-text">{item.label}</span>
          </button>
        )) : <div className="ve-combo-empty">{emptyText}</div>}
        {allowCustom && queryMode && trimmed && !exact && (
          <button type="button" className="ve-combo-custom" onMouseDown={e => { e.preventDefault(); pick(trimmed); }}>
            使用「{trimmed}」
          </button>
        )}
      </div>}
    </span>
  </label>;
}

export function Review({ rows, currency, label }) {
  return <ul className="ve-review" aria-label={label}>
    {rows.map((row, i) => <li key={row.id || i}>
      <div>
        <strong>{[row.advance ? '垫付' : types[row.type], row.merchant || row.note || row.category].filter(Boolean).join(' · ')}</strong>
        <small>{[dateLabel(row.occurred_at), row.category,
          row.to_account ? '转出 ' + (row.account || '未指定账户') + ' → 转入 ' + row.to_account
            : (row.account || '未指定账户')].filter(Boolean).join(' · ')}</small>
        {row.account_reason && <small>{row.account_reason}</small>}
        {row.id && <small>{row.id}</small>}
      </div>
      <strong className="ve-number">{row.amount == null ? '缺少金额' : money(row.amount, currency)}</strong>
    </li>)}
  </ul>;
}
