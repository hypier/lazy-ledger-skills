import React, { createContext } from 'react';
import { displayMoney } from './money-display.mjs';

export const WorkbenchContext = createContext(null);
export const types = { expense: '支出', income: '收入', refund: '退款', transfer: '转账', balance_adjustment: '余额调整' };
const numberFormat = new Intl.NumberFormat('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
export function money(value, currency) {
  return displayMoney(value == null ? null : numberFormat.format(value), currency);
}

export function Section({ title, children, action, className = '' }) {
  return <section aria-label={title} className={'wb-card ' + className}><div className="wb-section-head"><h2>{title}</h2>{action}</div>{children}</section>;
}

function CurrentBalances({ view, amount, open }) {
  const { personal_totals: totals, personal_unknown_openings: unknown } = view.assets;
  return <div>
    <button type="button" onClick={open}>当前可用现金 <b>{amount(view.assets.cash_balance)}</b></button>
    <small>{amount(totals?.liabilities, '当前欠款')} · {amount(totals?.net_assets, '本人净资产')}
      {!!unknown.length && ' · ' + unknown.length + ' 户期初未确认'}</small>
  </div>;
}

// Entries retains the full snapshot while replacing only its version-checked rows.
export function AllMonths({ view, loading, singleMonth, navigate, privateMode }) {
  if (loading) return <p className="wb-all-loading" role="status">正在读取本人账户汇总…</p>;
  if (view?.month !== 'all') return null;
  const { by_income_member: members, totals, transfers, work, recent } = view;
  const amount = (value, label) => <span className="wb-amount">
    {label && label + ' '}{privateMode ? '••••' : money(value, view.currency)}
  </span>;
  const drill = filters => navigate('entries', { month: 'all', filters });
  const inspect = page => navigate(page, { month: singleMonth });
  return <section className="wb-all" aria-label="本人账户汇总">
    <div className="wb-scope">
      <div><h2>本人账户汇总 · 计入收支 {view.coverage.total} 笔</h2><small>汇总涵盖全部月份，筛选只影响下方流水。</small></div>
      <div>
        <button type="button" onClick={() => inspect('accounts')}>账户核对</button>
        <button type="button" onClick={() => inspect('work_funds')}>工作资金</button>
      </div>
    </div>
    <div className="wb-totals">
      {['income', 'expense', 'refund'].map(basis => <button type="button" key={basis} data-flow={basis}
        onClick={() => drill({ basis })}>{types[basis]}<b>{amount(totals[basis])}</b></button>)}
      <div>结余<b>{amount(totals.net)}</b></div>
    </div>
    <details>
      <summary>账户、成员收入、转账与最近流水</summary>
      <div className="wb-breakdown">
        <div>
          <CurrentBalances {...{ view, amount }} open={() => navigate('accounts', { month: singleMonth })} />
          <h3>成员收入</h3>
          {Object.entries(members).map(([member, value]) => <button type="button" key={member}
            onClick={() => drill({ basis: 'income', member })}>{privateMode ? '成员' : ({ unassigned: '未分配', untagged: '未标注' })[member] || member}<b>{amount(value)}</b></button>)}
          <small>按本人账户收入的成员分摊统计。</small>
        </div>
        <div>
          {transfers && <button type="button" onClick={() => drill({ basis: 'transfer' })}>转账 · {transfers.count} 笔<b>{amount(transfers.total)}</b></button>}
          {transfers?.account && <small>{privateMode ? '参考账户' : transfers.account.name} · {amount(transfers.inflow, '转入')}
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
