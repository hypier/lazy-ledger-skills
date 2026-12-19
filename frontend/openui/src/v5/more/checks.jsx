import React from 'react';
import * as api from '../../workbench-api.mjs';
import { types } from '../../workbench-panels.jsx';
import { Action, Feedback, Icon, issueName, useInspection, useTools } from './shared.jsx';
import { Evidence } from './evidence.jsx';

function AccountLink({ id }) {
  const { navigate, month } = useTools();
  return <Action link onClick={() => navigate('accounts', {
    month, filters: id ? { account: id } : {},
  })}>核对账户</Action>;
}

function Finding({ code, item }) {
  const { text, amount, account, data } = useTools();
  const { facts, if_confirmed: impact, ids = [] } = item;
  const accounts = facts?.account_ids;
  const accountId = Array.isArray(accounts) && accounts.length === 1 &&
    data.options.accounts.some(row => row.id === accounts[0]) ? accounts[0] : undefined;
  function flowLabel(flow) {
    const route = [account(flow.account_id)];
    if (flow.to_account_id) route.push(account(flow.to_account_id));
    return [types[flow.type], text(route.join(' → '))].filter(Boolean).join(' · ');
  }
  return <div className="mt-finding">
    {item.reopened && <span className="mt-tag">{text(item.reopened)}</span>}
    <p>{text(item.detail)}</p>
    {code === 'balance_difference' && facts && <p>
      {accountId && text(account(accountId)) + ' · '}{facts.day} 确认日账面 {amount(facts.book_balance)}，确认余额 {amount(facts.reported_balance)}。
    </p>}
    {code === 'statement_mismatch' && facts && <p>
      {facts.expected_count != null && '原件 ' + facts.expected_count + ' 笔，清单 ' + facts.actual_count + ' 笔。'}
      {facts.expected_flow && facts.actual_flow &&
        <>导入时为{flowLabel(facts.expected_flow)}，当前为{flowLabel(facts.actual_flow)}。</>}
      {facts.expected_amount !== facts.actual_amount && <>
        {facts.expected_amount != null && '原件金额 ' + amount(facts.expected_amount) + '。'}
        {facts.actual_amount != null && '本地金额 ' + amount(facts.actual_amount) + '。'}
      </>}
    </p>}
    {impact && <p>若确认为{code === 'duplicate_suspected' ? '多记一笔' : '账户间调拨'}，原流水{types[impact.metric]}将减少 {amount(-impact.delta)}。</p>}
    {item.action && <p>{text(item.action)}</p>}
    <div className="mt-inline">
      {ids.map((id, i) => <Evidence key={id} id={id}>查看流水{ids.length > 1 ? ' ' + (i + 1) : ''}</Evidence>)}
      {facts?.provider && <Evidence source={facts.provider}>查看来源流水</Evidence>}
      {['balance_difference', 'negative_balance'].includes(code) && <AccountLink id={accountId} />}
    </div>
  </div>;
}

export function Inspection() {
  const { data, text, openScope } = useTools();
  const task = useInspection();
  const { result: report, busy } = task;
  const period = data.month === 'all' ? '全部月份' : data.month;
  function inspect(deep) {
    task.run(deep ? '正在详查全账本，核对数据结构和历史趋势…' : '正在检查' + period + '…',
      () => api.checkup(data.month, deep));
  }
  return <section aria-label="账目体检">
    <div className="mt-banner">
      <div><h2><Icon name="pulse" />账目体检</h2>
        <p>{period} · 核对账单、余额、重复、还款、退款和分类。检查不会改动账本。</p>
      </div>
      <div className="mt-inline">
        <Action primary disabled={!!busy} onClick={() => inspect(false)}>{report ? '重新检查' : '检查账目'}</Action>
        <Action disabled={!!busy} onClick={() => inspect(true)}>全账本详查</Action>
      </div>
    </div>
    <Feedback {...task} />
    {!busy && !task.error && report && <div className="mt-results">
      <div className="mt-between">
        <h3>{report.integrity ? '全账本详查结果' : '基础体检结果'}</h3>
        <Action link onClick={() => openScope('review', !!report.integrity || data.month === 'all')}>查看核对队列<Icon name="arrow" /></Action>
      </div>
      {report.integrity && <>
        <p>全账本详查包含数据结构和历史趋势。{report.analysis_skipped ? '数据异常，已暂停金额分析。' :
          report.integrity.ok ? '未发现结构异常。' : ''}</p>
        {report.integrity.issues.length > 0 && <details open={!!report.analysis_skipped}>
          <summary>完整性检查 · {report.integrity.issues.length} 项</summary>
          <ul className="mt-list">{report.integrity.issues.map((issue, i) =>
            <li key={i}>{text(issue.code)} · {text(issue.message)}</li>)}</ul>
        </details>}
      </>}
      {!report.analysis_skipped && <p role="status">已检查 {report.coverage.count} 笔流水，{report.issue_count} 项待核实。
        {report.groups.length > 0 && '优先展示 ' + report.groups.length + ' 类，各列一项。'}</p>}
      <p>{text(report.coverage.scope)}</p>
      {report.groups.length > 0 && <ul className="mt-list">{report.groups.map(group =>
        <li key={group.code}><strong>{issueName(group.code)}</strong> <span className="mt-tag">{group.count} 项</span>
          {group.items.map((item, i) => <Finding key={item.key || i} item={item} code={group.code} />)}
        </li>)}</ul>}
    </div>}
  </section>;
}

export function Queue({ selection, setSelection }) {
  const { data, text, amount, openScope, refresh, privateMode } = useTools();
  const { code = '', id } = selection;
  const codes = new Set(data.issues.map(item => item.code));
  if (code) codes.add(code);
  const rows = data.issues.filter(item => (!code || item.code === code) &&
    (!id || id === item.transaction_id || id === item.id));
  return <section aria-label="待核对">
    <div className="mt-between">
      <h2><Icon name="bell" />待核对 <span className="mt-tag">{rows.length} 项</span></h2>
      <div className="mt-inline">
        <select aria-label="核对类型" value={code} onChange={event => setSelection({ id, code: event.target.value })}>
          <option value="">全部类型</option>
          {[...codes].map(value => <option key={value} value={value}>{issueName(value)}</option>)}
        </select>
        {(code || id) && <Action link onClick={() => setSelection({})}>清除筛选</Action>}
        <Action onClick={refresh}>刷新队列</Action>
      </div>
    </div>
    <div className="mt-between">
      <p>{data.month === 'all' ? '全部月份' : data.month} · 打开证据不会变更核对状态。</p>
      <Action link onClick={() => openScope('checkup')}>查看体检</Action>
    </div>
    {rows.length ? <ul className="mt-list">{rows.map((item, index) => <li className="mt-between" key={item.id || index}>
      <div>
        <strong>{issueName(item.code)}</strong>{item.merchant && ' · ' + text(item.merchant)}
        {item.code === 'balance_difference' && item.detail && !privateMode
          ? <p>{item.detail}</p>
          : <>
            <small>{[item.occurred_at?.slice(0, 10), item.amount != null && amount(item.amount)].filter(Boolean).join(' · ')}</small>
            {item.detail && text(item.detail) !== '••••' && <p>{text(item.detail)}</p>}
          </>}
        {item.action && <p>{text(item.action)}</p>}
      </div>
      <div className="mt-inline">
        {item.transaction_id && <Evidence id={item.transaction_id} issue={item}>核对详情</Evidence>}
        {['balance_difference', 'negative_balance'].includes(item.code) && <AccountLink id={item.account_id} />}
        {!item.transaction_id && !['balance_difference', 'negative_balance'].includes(item.code) &&
          <Action link onClick={() => openScope('checkup')}>查看体检</Action>}
      </div>
    </li>)}</ul> : <p className="mt-empty">{code || id ? '没有符合筛选条件的事项。' : '当前范围没有待核对事项。'}</p>}
  </section>;
}
