import React, { useState } from 'react';
import { CategoryIcon } from '../../category-icons.jsx';
import { shiftMonth } from '../../workbench-view.mjs';
import { HorizontalBar } from '../charts.jsx';
import { Icon } from '../icons.jsx';
import { BudgetPlanner } from './budget-planner.jsx';

const today = () => new Intl.DateTimeFormat('sv-SE', { timeZone: 'Asia/Shanghai' }).format(new Date());
const isTotal = row => !row.category || row.category === '本月总额';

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

function Meter({ label, pct, tone, category, index = 0 }) {
  const width = pct == null ? null : Math.min(100, Math.max(0, pct));
  return <div className="fa-meter" role={pct == null ? undefined : 'progressbar'}
    aria-label={category ? category + '预算使用率' : label}
    aria-valuenow={width} aria-valuetext={pct == null ? undefined : pct + '%'}>
    <span>{label}</span>
    <HorizontalBar value={width} max={100} tone={tone} hidden={pct == null} index={index} className="fa-track" />
    <strong>{pct == null ? '—' : pct + '%'}</strong>
  </div>;
}

function Remaining({ row, amount, privateMode }) {
  const over = !privateMode && row.over;
  return <span className={over ? 'fa-over' : 'fa-remaining'}>
    {over ? '超支' : '剩余'} <strong>{amount(over ? -row.remaining : row.remaining)}</strong>
  </span>;
}

export function BudgetProgress({ data, amount, amountText, privateMode, privacy, editor, edit, navigate,
  savedNotice, setSavedNotice, plannerSource: controlledSource, setPlannerSource: setControlledSource, onChanged }) {
  const { month, budgets } = data;
  const [localSource, setLocalSource] = useState(null);
  const plannerSource = setControlledSource ? controlledSource : localSource;
  const setPlannerSource = setControlledSource || setLocalSource;
  if (month === 'all') return <section aria-label="预算">
    <div className="fa-line"><h2>预算 {privacy}</h2>{editor}</div>
    <p className="fa-empty">请选择月份查看该月预算。</p>
  </section>;
  const canImportPrev = shiftMonth(month, -1) >= '1900-01';
  const total = budgets.find(isTotal);
  const categories = budgets.filter(row => !isTotal(row));
  const spent = (total ? '已用 ' : '当月支出 ') + amountText(total?.spent ?? data.totals.expense);
  const time = monthProgress(month);
  const over = !privateMode && total?.over;
  const openPlanner = source => {
    setSavedNotice?.(null);
    setPlannerSource(prev => prev === source ? null : source);
  };
  // /view with basis=expense only matches parents. Restrict net_expense to
  // expenses to retain both exact and parent matches without counting refunds.
  const entries = category => navigate('entries', { month, filters: category
    ? { basis: 'net_expense', type: 'expense', category } : { basis: 'expense' } });
  return <>
    {savedNotice && !privateMode && <div className="fa-saved-banner" role="status">
      <span>已保存 {savedNotice.count} 项预算（{savedNotice.scopeLabel}） · 操作编号 {savedNotice.opId}</span>
      <button type="button" className="fa-ghost" aria-label="关闭提示" onClick={() => setSavedNotice?.(null)}>
        <Icon name="close" />
      </button>
    </div>}
    <section aria-label="预算执行" className="fa-hero fa-budget">
      <div>
        <h2>{over ? '本月超支' : '本月可用预算'} {privacy}</h2>
        <strong className={'fa-available' + (!total ? ' fa-unset' : over ? ' fa-over' : '')}>
          {total ? amount(over ? -total.remaining : total.remaining) : '未设置总预算'}
        </strong>
        <div className="fa-inline">
          {total && <span>总预算 {amount(total.limit)}</span>}
          {total && !privateMode && <button type="button" aria-label="编辑总支出预算" onClick={() => edit(total)}>
            <Icon name="edit" />编辑
          </button>}
          <button type="button" onClick={() => entries()} aria-label="查看预算支出流水" aria-description={spent}>
            {spent}<Icon name="arrow" />
          </button>
        </div>
      </div>
      <div className="fa-meters">
        {!privateMode && total && <>
          <Meter label="预算已用" category="总支出" pct={total.pct} tone={over ? 'exceeded' : 'used'} index={0} />
          <Meter label="额度剩余" pct={total.pct == null ? null : Math.max(0, Math.round((100 - total.pct) * 10) / 10)} tone="left" index={1} />
        </>}
        {!privateMode && <Meter label="时间进度" pct={time.pct} tone="elapsed" index={2} />}
        <span>{month.slice(0, 4)} 年 {Number(month.slice(-2))} 月 · {time.text}</span>
        {privateMode && <span>显示金额后可查看进度和设置预算。</span>}
      </div>
    </section>
    <section aria-label="预算">
      <div className="fa-line">
        <h2>分类预算</h2>
        <div className="fa-budget-actions">
          {!privateMode && <>
            <button type="button" className="fa-ghost" aria-pressed={plannerSource === 'current'}
              onClick={() => openPlanner('current')}>导入当月收支</button>
            <button type="button" className="fa-ghost" aria-pressed={plannerSource === 'previous'}
              disabled={!canImportPrev} onClick={() => openPlanner('previous')}>导入上月收支</button>
          </>}
          {editor}
        </div>
      </div>
      <p className="fa-note">只统计本人账户的预算支出，退款不抵扣已用金额。分类预算与总预算分别设置。</p>
      {plannerSource && <BudgetPlanner data={data} month={month} initialSource={plannerSource}
        privateMode={privateMode} onClose={() => setPlannerSource(null)}
        onSettingsChanged={onChanged}
        onSaved={info => {
          setPlannerSource(null);
          setSavedNotice?.(info);
          onChanged?.();
        }} />}
      {!categories.length ? (!plannerSource && <div className="fa-empty fa-empty-budget">
        <p>{total ? '该月尚未设置分类预算。' : '该月尚未设置预算。'}</p>
        {!privateMode && <div className="fa-empty-actions">
          <button type="button" className="fa-action" onClick={() => openPlanner('current')}>导入当月收支</button>
          <button type="button" className="fa-action" disabled={!canImportPrev} onClick={() => openPlanner('previous')}>导入上月收支</button>
        </div>}
      </div>) :
        <ul className="fa-list">
          {categories.map((row, idx) => <li key={row.id}>
            <button type="button" className="fa-category" aria-label={'查看' + row.category + '预算流水'}
              onClick={() => entries(row.category)}>
              <span className="fa-symbol"><CategoryIcon category={row.category} /></span>
              {row.category}<Icon name="arrow" />
            </button>
            <div className="fa-spent">
              <span>已用 <strong>{amount(row.spent)}</strong> / {amount(row.limit)}</span>
              {!privateMode && <Meter label="使用率" category={row.category} pct={row.pct} tone={row.over ? 'exceeded' : 'used'} index={idx} />}
            </div>
            <Remaining row={row} amount={amount} privateMode={privateMode} />
            {!privateMode && <button type="button" className="fa-edit" aria-label={'编辑' + row.category + '预算'}
              onClick={() => edit(row)}><Icon name="edit" />编辑</button>}
          </li>)}
        </ul>}
    </section>
  </>;
}
