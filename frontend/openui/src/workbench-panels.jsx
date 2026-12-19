import React, { createContext, useEffect, useState } from 'react';
import { displayMoney } from './money-display.mjs';
import { projection } from './workbench-api.mjs';

export const WorkbenchContext = createContext(null);
export const types = { expense: '支出', income: '收入', refund: '退款', transfer: '转账', balance_adjustment: '余额调整' };
const numberFormat = new Intl.NumberFormat('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
export function money(value, currency) {
  return displayMoney(value == null ? null : numberFormat.format(value), currency);
}

export function Section({ title, children, action, className = '' }) {
  return <section aria-label={title} className={'wb-card ' + className}><div className="wb-section-head"><h2>{title}</h2>{action}</div>{children}</section>;
}

function CurrentBalances({ view, amount, open, refresh }) {
  const { revision, currency, write_token } = view;
  const [assets, setAssets] = useState(null);
  useEffect(() => {
    const controller = new AbortController();
    projection('accounts', { revision, currency, write_token }, controller.signal)
      .then(data => { if (!controller.signal.aborted) setAssets(data); })
      .catch(() => { if (!controller.signal.aborted) setAssets({ error: true }); });
    return () => controller.abort();
  }, [revision, currency, write_token]);
  if (!assets) return <p role="status">正在读取当前资产…</p>;
  if (assets.error) return <p role="alert">当前资产读取失败。<button type="button" onClick={refresh}>重新载入</button></p>;
  return <div>
    <button type="button" onClick={open}>当前账面净资产 <b>{amount(assets.totals.net_assets)}</b></button>
    <small>{amount(assets.totals.assets, '资产')} · {amount(assets.totals.liabilities, '负债')}
      {!!assets.unknown_openings?.length && ' · ' + assets.unknown_openings.length + ' 户期初未确认'}</small>
  </div>;
}

// Entries retains the full snapshot while replacing only its version-checked rows.
export function AllMonths({ view, loading, singleMonth, navigate, privateMode, onRefresh }) {
  const [expanded, setExpanded] = useState(false);
  if (loading) return <p className="wb-all-loading" role="status">正在读取全账本汇总…</p>;
  if (view?.month !== 'all') return null;
  const { by_income_member: members, totals, transfers, work, recent } = view;
  const amount = (value, label) => <span className="wb-amount">
    {label && label + ' '}{privateMode ? '••••' : money(value, view.currency)}
  </span>;
  const drill = filters => navigate('entries', { month: 'all', filters });
  const inspect = page => navigate(page, { month: singleMonth, filters: { scope: 'all' } });
  return <section className="wb-all" aria-label="全账本汇总">
    <div className="wb-scope">
      <div><h2>全账本汇总 · {view.coverage.total} 笔</h2><small>汇总涵盖全部月份，筛选只影响下方流水。</small></div>
      <div>
        <button type="button" onClick={() => inspect('review')}>全期待核对 · {view.issues.length} 项</button>
        <button type="button" onClick={() => inspect('checkup')}>全期体检</button>
      </div>
    </div>
    <div className="wb-totals">
      {['income', 'expense', 'refund'].map(basis => <button type="button" key={basis}
        onClick={() => drill({ basis })}>{basis === 'income' ? '家庭收入' : types[basis]}<b>{amount(totals[basis])}</b></button>)}
      <div>结余<b>{amount(totals.net)}</b></div>
    </div>
    <details open={expanded} onToggle={event => setExpanded(event.currentTarget.open)}>
      <summary>账户、成员收入、转账与最近流水</summary>
      <div className="wb-breakdown">
        <div>
          {expanded && <CurrentBalances key={view.write_token} {...{ view, amount }} refresh={onRefresh}
            open={() => navigate('accounts', { month: singleMonth })} />}
          <h3>成员收入</h3>
          {Object.entries(members).map(([member, value]) => <button type="button" key={member}
            onClick={() => drill({ basis: 'income', member })}>{privateMode ? '成员' : member}<b>{amount(value)}</b></button>)}
          <small>{amount(view.raw_income, '原流水收入')}，家庭收入按账本规则调整。</small>
        </div>
        <div>
          <button type="button" onClick={() => drill({ basis: 'transfer' })}>转账 · {transfers.count} 笔<b>{amount(transfers.total)}</b></button>
          {transfers.account && <small>{privateMode ? '参考账户' : transfers.account.name} · {amount(transfers.inflow, '转入')}
            {' · '}{amount(transfers.outflow, '转出')} · {amount(transfers.net, '净转入')}</small>}
          {work && <>
            <button type="button" onClick={() => drill({ basis: 'work' })}>工作净所得 · {work.count} 笔<b>{amount(work.net)}</b></button>
            <small>{amount(work.inflow, '工作收款')} · {amount(work.outflow, '净走账扣减')}</small>
          </>}
        </div>
        <div>
          <h3>最近流水</h3>
          {recent?.map(row => <button type="button" key={row.id} onClick={() => drill({ id: row.id })}>
            <span>{row.occurred_at.slice(0, 10)} · {privateMode ? types[row.type] : row.label || types[row.type]}</span>
            <b>{amount(row.amount)}</b>
          </button>)}
          {!recent?.length && <small>{recent ? '暂无流水' : '当前服务未提供最近流水。'}</small>}
          <button type="button" onClick={() => drill({})}>查看全部流水</button>
        </div>
      </div>
    </details>
  </section>;
}
