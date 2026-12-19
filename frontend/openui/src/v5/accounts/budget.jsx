import React, { useLayoutEffect, useRef, useState } from 'react';
import { CategoryIcon } from '../../category-icons.jsx';
import { write } from '../../workbench-api.mjs';
import { Icon } from './icons.jsx';

const today = () => new Intl.DateTimeFormat('sv-SE', { timeZone: 'Asia/Shanghai' }).format(new Date());
const isTotal = row => !row.category || row.category === '本月总额';
const positiveMoney = value => /^\d+(\.\d{1,2})?$/.test(value) && Number(value) > 0 && Number.isFinite(Number(value));

function monthProgress(month) {
  const date = today();
  const current = date.slice(0, 7);
  const days = new Date(Number(month.slice(0, 4)), Number(month.slice(5)), 0).getDate();
  const elapsed = month < current ? days : month > current ? 0 : Number(date.slice(-2));
  return {
    pct: Math.round(1000 * elapsed / days) / 10,
    text: month < current ? '该月已结束' : month > current ? '该月尚未开始' : '本月还剩 ' + (days - elapsed) + ' 天',
  };
}

function Meter({ label, pct, tone, category }) {
  const width = pct == null ? null : Math.min(100, Math.max(0, pct));
  return <div className="fa-meter" role={pct == null ? undefined : 'progressbar'}
    aria-label={category ? category + '预算使用率' : label}
    aria-valuenow={width} aria-valuetext={pct == null ? undefined : pct + '%'}>
    <span>{label}</span>
    <span className={'fa-track fa-' + tone} aria-hidden="true">
      {pct != null && <span style={{ width: width + '%' }} />}
    </span>
    <strong>{pct == null ? '—' : pct + '%'}</strong>
  </div>;
}

function Remaining({ row, amount, privateMode }) {
  const over = !privateMode && row.over;
  return <span className={over ? 'fa-over' : 'fa-remaining'}>
    {over ? '超支' : '剩余'} <strong>{amount(over ? -row.remaining : row.remaining)}</strong>
  </span>;
}

export function BudgetProgress({ data, amount, amountText, privateMode, privacy, editor, edit, navigate }) {
  const { month, budgets } = data;
  if (month === 'all') return <section aria-label="预算">
    <div className="fa-line"><h2>预算 {privacy}</h2>{editor}</div>
    <p className="fa-empty">请选择月份查看该月预算。</p>
  </section>;
  const total = budgets.find(isTotal);
  const categories = budgets.filter(row => !isTotal(row));
  const spent = (total ? '已用 ' : '当月支出 ') + amountText(total?.spent ?? data.totals.expense);
  const time = monthProgress(month);
  const over = !privateMode && total?.over;
  // /view with basis=expense only matches parents. Restrict net_expense to
  // expenses to retain both exact and parent matches without counting refunds.
  const entries = category => navigate('entries', { month, filters: category
    ? { basis: 'net_expense', type: 'expense', category } : { basis: 'expense' } });
  return <>
    <section aria-label="预算执行" className="fa-hero fa-budget">
      <div>
        <h2>{over ? '本月超支' : '本月可用预算'} {privacy}</h2>
        <strong className={'fa-available' + (!total ? ' fa-unset' : over ? ' fa-over' : '')}>
          {total ? amount(over ? -total.remaining : total.remaining) : '未设置总预算'}
        </strong>
        <div className="fa-inline">
          {total && <><span>总预算 {amount(total.limit)}</span>
            {!privateMode && <button type="button" aria-label="编辑总支出预算" onClick={() => edit(total)}>
              <Icon name="edit" />编辑
            </button>}</>}
        </div>
        <button type="button" className="fa-money" onClick={() => entries()} aria-label="查看预算支出流水" aria-description={spent}>
          {spent}<Icon name="arrow" />
        </button>
      </div>
      <div className="fa-meters">
        {!privateMode && total && <>
          <Meter label="预算已用" category="总支出" pct={total.pct} tone={over ? 'orange' : 'blue'} />
          <Meter label="额度剩余" pct={total.pct == null ? null : Math.max(0, Math.round((100 - total.pct) * 10) / 10)} tone="green" />
        </>}
        {!privateMode && <Meter label="时间进度" pct={time.pct} tone="slate" />}
        <span>{month} · {time.text}</span>
        {privateMode && <span>显示金额后可查看进度和设置预算。</span>}
      </div>
    </section>
    <section aria-label="预算">
      <div className="fa-line"><h2>分类预算</h2>{editor}</div>
      <p className="fa-note">按计入预算的支出统计，退款不抵扣已用金额。分类预算与总预算分别设置。</p>
      {!categories.length ? <p className="fa-empty">{total ? '该月尚未设置分类预算。' : '该月尚未设置预算。'}</p> :
        <ul className="fa-list">
          {categories.map(row => <li key={row.id}>
            <button type="button" className="fa-category" aria-label={'查看' + row.category + '预算流水'}
              onClick={() => entries(row.category)}>
              <span className="fa-symbol"><CategoryIcon category={row.category} /></span>
              {row.category}<Icon name="arrow" />
            </button>
            <div className="fa-spent">
              <span>已用 <strong>{amount(row.spent)}</strong> / {amount(row.limit)}</span>
              {!privateMode && <Meter label="使用率" category={row.category} pct={row.pct} tone={row.over ? 'orange' : 'blue'} />}
            </div>
            <Remaining row={row} amount={amount} privateMode={privateMode} />
            {!privateMode && <button type="button" className="fa-edit" aria-label={'编辑' + row.category + '预算'}
              onClick={() => edit(row)}><Icon name="edit" />编辑</button>}
          </li>)}
        </ul>}
    </section>
  </>;
}

export function BudgetEditor({ data, row, cancel, saved, refresh, privateMode }) {
  // /view projects a template onto the selected month. Only an explicit
  // choice of 通用预算 may update the recurring template.
  const [initial] = useState(data);
  const [month, setMonth] = useState(initial.month === 'all' ? initial.months[0] || today().slice(0, 7) : initial.month);
  const [category, setCategory] = useState(row && !isTotal(row) ? row.category : '');
  const [amount, setAmount] = useState(row ? String(row.limit) : '');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);
  const operation = useRef(null);
  const dialog = useRef(null);
  const missingVersion = !initial.write_token || !Number.isInteger(initial.revision);
  const stale = missingVersion || error?.code === 'stale_revision' || data?.revision !== initial.revision ||
    data?.write_token !== initial.write_token;
  const months = [...new Set([initial.month, today().slice(0, 7), ...initial.months])].filter(m => m !== 'all');
  const categories = new Set(initial.options.entry_categories || initial.options.categories);
  if (category) categories.add(category);

  useLayoutEffect(() => {
    const element = dialog.current;
    element.showModal();
    element.querySelector('input')?.focus();
    return () => element.close();
  }, []);

  async function submit(event) {
    event.preventDefault();
    if (operation.current?.pending || privateMode || stale || !positiveMoney(amount)) return;
    setBusy(true);
    setError(null);
    let receipt;
    try {
      const payload = { amount, ...(month && { month }), ...(category && { category }),
        expected_revision: initial.revision, context_token: initial.write_token };
      const key = JSON.stringify(payload);
      if (operation.current?.key !== key) operation.current = { key, id: crypto.randomUUID() };
      operation.current.pending = true;
      receipt = await write({ kind: 'budget' }, { ...payload, operation_id: operation.current.id });
    } catch (err) {
      if (operation.current) operation.current.pending = false;
      setError(err);
      setBusy(false);
      return;
    }
    saved(receipt);
  }

  return <dialog ref={dialog} aria-label="设置预算" onCancel={event => busy ? event.preventDefault() : cancel()}>
    <div className="fa-line">
      <h2>{row ? '编辑预算' : '设置预算'}</h2>
      <button type="button" aria-label="关闭" disabled={busy} onClick={cancel}><Icon name="close" /></button>
    </div>
    {privateMode ? <p>金额已隐藏，请关闭后重新打开。</p> :
      <form aria-label="设置预算" onSubmit={submit}>
        <label>预算月份<select disabled={busy} value={month} onChange={event => setMonth(event.target.value)}>
          {months.map(value => <option key={value}>{value}</option>)}
          <option value="">通用预算</option>
        </select></label>
        <label>预算分类<select disabled={busy} value={category} onChange={event => setCategory(event.target.value)}>
          <option value="">总支出</option>
          {[...categories].map(value => <option key={value}>{value}</option>)}
        </select></label>
        <label>预算金额<input type="number" inputMode="decimal" autoComplete="off" min="0.01" step="0.01"
          required disabled={busy} value={amount} onChange={event => setAmount(event.target.value)} /></label>
        <p className="fa-note">{month ? '只设置 ' + month + ' 的预算。' : '通用预算适用于没有单独设置该项的月份。'}
          相同月份和分类的预算会被更新。</p>
        {amount && !positiveMoney(amount) && <p className="fa-error" role="alert">请输入大于零且最多两位小数的金额。</p>}
        {(error || stale) && <p className="fa-error" role="alert">
          {missingVersion ? '缺少版本信息，请重新载入。' : stale ? '账本已更新，请重新载入后核对。' : error.message}
        </p>}
        <div className="fa-actions">
          <button type="button" onClick={cancel} disabled={busy}>取消</button>
          {(error || stale) && <button type="button" className={stale ? 'fa-primary' : undefined}
            onClick={refresh} disabled={busy}>重新载入</button>}
          {!stale && <button type="submit" className="fa-primary" disabled={busy || !positiveMoney(amount)}>
            {busy ? '保存中…' : '保存预算'}
          </button>}
        </div>
      </form>}
  </dialog>;
}
