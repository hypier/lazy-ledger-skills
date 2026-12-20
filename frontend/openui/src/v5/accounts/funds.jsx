import React, { useState } from 'react';
import { money } from '../../workbench-panels.jsx';
import { Icon } from '../icons.jsx';
import './funds.css';

export function workAccountIds(data) {
  const projected = new Set(data.work_funds?.work_accounts.map(item => item.id));
  return new Set(data.accounts.filter(item => item.role === 'work' || projected.has(item.id)).map(item => item.id));
}

// Keep this snapshot together. The account projection is current, while /view
// can refer to a historical month. Neither net figure is a cash balance.
export function FundsOverview({ view, privateMode, open }) {
  const funds = view.work_funds;
  if (!funds || !(funds.pending || funds.income || funds.work_accounts.some(a => !a.archived))) return null;
  const format = value => privateMode ? '••••••' : money(value, view.currency);
  return <section className="wf-overview" aria-label="本人自有资金">
    <div className="wf-line">
      <strong>本人自有净额 <b>{format(funds.available)}</b></strong>
      <span>代管待转 <b>{format(funds.pending)}</b></span>
    </div>
    <small>截至 {funds.as_of}，自有净额已扣除待转代管款。</small>
    <button type="button" onClick={() => open('work_funds')}>工作资金<Icon name="arrow" /></button>
  </section>;
}

function Custody({ funds, amount, privateMode, navigate }) {
  const [pendingOnly, setPendingOnly] = useState(false);
  const rows = funds.custody.filter(row => !pendingOnly || row.pending > 0);
  function original(id) {
    navigate('entries', { month: 'all', filters: { id } });
  }
  return <section aria-label="代管明细">
    <div className="fa-line">
      <h2>代管明细</h2>
      {!!funds.custody.length && <label className="wf-filter"><input type="checkbox" checked={pendingOnly}
        onChange={event => setPendingOnly(event.target.checked)} />只看待转</label>}
    </div>
    <p className="fa-note">截至 {funds.as_of}，含以前月份的入账。核销按实际出账日期记录。</p>
    {!rows.length && <p className="fa-empty">{pendingOnly ? '没有待转款项。' : '暂无代管记录。'}</p>}
    <ul className="wf-list">
      {rows.map(row => <li key={JSON.stringify([row.incoming_id, row.split_id])}>
        <div className="wf-custody">
          <div className="wf-source">
            <button type="button" onClick={() => original(row.incoming_id)}>
              入账原单{!privateMode && ' ' + row.incoming_id}<Icon name="arrow" />
            </button>
            {!privateMode && <small>分项 {row.split_id} · {row.work_source} · {row.account_id}</small>}
          </div>
          <span>代管金额 <b>{amount(row.amount)}</b></span>
          <span>已核销 <b>{amount(row.settled)}</b></span>
          <span>待转 <b>{amount(row.pending)}</b></span>
          {row.pending == null ? '待核金额缺失' : row.pending > 0 ? !privateMode &&
            <button type="button" className="fa-action" onClick={() => original(row.incoming_id)}>查看原单</button>
            : <strong className="wf-done">已结清</strong>}
        </div>
        {!!row.settlements.length && <ul className="wf-history" aria-label="核销记录">
          {row.settlements.map(item => <li className="fa-line" key={JSON.stringify([item.outgoing_id, item.part])}>
            <button type="button" onClick={() => original(item.outgoing_id)}>
              {item.occurred_at.slice(0, 10)} · {{ pay: '代付', return: '原路退回', pay_refund: '代付退款' }[item.kind]}
              {!privateMode && ' ' + item.outgoing_id + ' / ' + item.part}
              {!privateMode && item.kind === 'pay_refund' && ' ← ' + item.parent_tx + ' / ' + item.parent_part}<Icon name="arrow" />
            </button>
            <span>{item.kind === 'pay_refund' ? '退款' : '核销'} {amount(item.amount)}</span>
          </li>)}
        </ul>}
      </li>)}
    </ul>
  </section>;
}

export function FundsPanel({ data, navigate, amount, privacy, privateMode }) {
  const funds = data.work_funds;
  if (!funds) return <p role="alert" className="fa-error">当前账本服务未提供工作资金明细。</p>;
  const { month } = data;
  const entries = filters => navigate('entries', { month, filters: { basis: 'work', ...filters } });
  const active = funds.work_accounts.filter(a => !a.archived);
  const archived = funds.work_accounts.filter(a => a.archived);
  const accountRow = account => <button type="button" key={account.id} className="wf-row"
    onClick={() => navigate('accounts', { month, filters: { account: account.id } })}>
    <span>{privateMode ? '工作账户' : account.name}</span>
    <span>{amount(account.balance)}<Icon name="arrow" /></span>
  </button>;
  return <>
    <section className="fa-hero wf-hero" aria-label="工作资金余额">
      <dl className="fa-totals">
        <div className="fa-net"><dt>代管待转 {privacy}</dt><dd>{amount(funds.pending)}</dd></div>
        <div><dt>本人账面净资产</dt><dd>{amount(funds.household_balance)}</dd></div>
        <div><dt>本人自有净额</dt><dd>{amount(funds.available)}</dd></div>
      </dl>
      <p className="fa-note">截至 {funds.as_of}，本人自有净额为本人账面净资产减去待转代管款。工作账户单列。</p>
    </section>
    <div className="wf-split">
      <section aria-label="工作所得">
        <div className="fa-line">
          <h2>{month === 'all' ? '全部月份' : month.slice(0, 4) + ' 年 ' + Number(month.slice(-2)) + ' 月'} 工作所得</h2>
          <button type="button" onClick={() => entries({})}>{amount(funds.income)}<Icon name="arrow" /></button>
        </div>
        {!funds.by_income_member.length && <p className="fa-empty">本期没有工作所得。</p>}
        {funds.by_income_member.map(({ member_id: id, amount: value }) =>
          <button type="button" className="wf-row" key={JSON.stringify(id)}
            onClick={() => entries({ member: id ?? 'unassigned' })}>
            <span>{id == null || id === 'unassigned' ? '未分配' : privateMode ? '成员' : id}</span>
            <span>{amount(value)}<Icon name="arrow" /></span>
          </button>)}
      </section>
      <section aria-label="工作账户">
        <div className="fa-line">
          <h2>工作账户</h2>
          <button type="button" onClick={() => navigate('accounts', { month })}>管理账户<Icon name="arrow" /></button>
        </div>
        {!active.length && <p className="fa-empty">暂无在用的工作账户。</p>}
        {active.map(accountRow)}
        {archived.length > 0 && <details>
          <summary>归档账户 · {archived.length} 个</summary>
          {archived.map(accountRow)}
        </details>}
        {!!funds.work_accounts.length && <p className="fa-note">工作账户列当前账面余额。选择账户可核对当前实账。</p>}
      </section>
    </div>
    <Custody {...{ funds, amount, privateMode, navigate }} />
  </>;
}
