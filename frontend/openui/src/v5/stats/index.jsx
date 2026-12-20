import React, { useId, useState } from 'react';
import * as api from '../../workbench-api.mjs';
import { CategoryIcon } from '../../category-icons.jsx';
import { HorizontalBar } from '../charts.jsx';
import { ReportContext, useReport, useRead, amount, metrics, Icon, Status, Section } from './shared.jsx';
import { Daily, Categories } from './dimensions.jsx';
import './stats.css';
import { MonthInsights } from './months.jsx';

function Members() {
  const { data, money, open, hidden } = useReport();
  return <>
    <p className="ls-note">仅统计本人账户的流水，按每笔收支的成员分摊展示。</p>
    <div className="ls-columns">
      {Object.entries({ ...metrics, net: '结余' }).map(([basis, title]) =>
        <Section key={basis} title={'成员' + title}>
          {Object.entries(data.members).map(([id, member]) => <button key={id} type="button" data-flow={basis} className="ls-pair"
            onClick={() => open({ member: id, basis })}>
            <span>{hidden ? '成员' : ({ untagged: '未标注', unassigned: '未分配' })[id] || id}</span>
            <strong>{money(member[basis] == null ? null : member[basis] / 100)}</strong>
          </button>)}
          {!Object.keys(data.members).length && <p className="ls-note">本期暂无成员数据。</p>}
        </Section>)}
    </div>
  </>;
}

function Months() {
  const { data, money, hidden, open, refresh } = useReport();
  return <MonthInsights {...{ data, money, hidden, refresh }} drill={open} />;
}

const dimensions = [
  ['date', '按日期', Daily], ['month', '按月份', Months], ['category', '按分类', Categories], ['member', '按成员', Members],
];

function ReportLink({ monthly = false }) {
  const { report, navigate } = useReport();
  return <button type="button" className="ls-link" onClick={() => navigate(monthly ? 'stats' : 'monthly', { month: report.month })}>
    <Icon name={monthly ? 'chart' : 'report'} />{monthly ? '查看统计' : '查看月报'}<Icon name="next" />
  </button>;
}

function Board({ active, setActive }) {
  const id = useId();
  function keyboard(event) {
    const count = dimensions.length;
    const index = dimensions.findIndex(([key]) => key === active);
    const next = { ArrowLeft: (index + count - 1) % count, ArrowRight: (index + 1) % count,
      Home: 0, End: count - 1 }[event.key];
    if (next == null) return;
    event.preventDefault();
    setActive(dimensions[next][0]);
    event.currentTarget.children[next].focus();
  }
  return <>
    <div className="ls-head ls-switch">
      <div role="tablist" aria-label="统计维度" className="ls-tabs" onKeyDown={keyboard}>
        {dimensions.map(([key, title]) => <button type="button" role="tab" id={id + key} key={key}
          aria-controls={id + '-panel-' + key} aria-selected={key === active}
          tabIndex={key === active ? 0 : -1} onClick={() => setActive(key)}>{title}</button>)}
      </div>
      <ReportLink />
    </div>
    {dimensions.map(([key, , Panel]) => <div key={key} role="tabpanel" id={id + '-panel-' + key}
      aria-labelledby={id + key} hidden={key !== active}>
      {key === active && <Panel />}
    </div>)}
  </>;
}

function Totals() {
  const { report, open, money } = useReport();
  const { last_recorded: last, totals, count } = report;
  const net = money(totals.net);
  const counts = Object.fromEntries(report.by_type.map(row => [row.id, row.count]));
  return <section aria-label="本人账户本月收支摘要">
    <div className="ls-hero">
      <div className="ls-net">
        <div>本月个人结余{count != null && <small>已记录 {count} 笔{last && ' · 至 ' + Number(last.slice(8)) + ' 日'}</small>}</div>
        <strong className={net.length > 14 ? 'ls-long' : undefined}>{net}</strong>
        <small>本人账户收入 ＋ 退款 − 支出</small></div>
      <div className="ls-metrics">{Object.entries(metrics).map(([basis, label]) =>
        <button type="button" key={basis} data-flow={basis} onClick={() => open({ basis })} aria-label={'查看本月' + label + '流水'}
          aria-description={money(totals[basis]) + ' · ' + (counts[basis] ?? '—') + ' 笔'}>
          <span><i className={'ls-coin ls-' + basis}><Icon name={basis} /></i>{label}</span>
          <strong>{money(totals[basis])}</strong><small>{counts[basis] ?? '—'} 笔</small>
        </button>)}</div>
    </div>
    {count === 0 && <p className="ls-note">该月本人账户没有已记录的收支。空白月份不能视为零消费。</p>}
  </section>;
}

function MonthlyDues() {
  const { data, money, hidden } = useReport();
  const { repayments, repayment_plan: plan } = data;
  if (!plan) return null;
  const names = repayments.map((row, i) => hidden ? '账户 ' + (i + 1) : row.name);
  const hasEstimates = plan.upcoming.some(row => row.estimated.some(Boolean));
  return <section className="ls-dues" aria-label="每月应还">
    <div className="ls-head">
      <h3>每月应还</h3>
      <small>从本月起按到期月列示，含当月已还部分</small>
    </div>
    <table aria-label="每月应还明细">
      <thead><tr><th scope="col">月份</th>
        {names.map((name, i) => <th key={repayments[i].id} scope="col">{name}</th>)}
        <th scope="col">合计</th>
      </tr></thead>
      <tbody>{plan.upcoming.map(({ month, amounts, estimated, total, complete }) =>
        <tr key={month}>
          <th scope="row">{month}</th>
          {amounts.map((value, i) => <td key={repayments[i].id} data-label={names[i]}>
            {!hidden && estimated[i] && <small>估 </small>}
            {!hidden && value == null ? <small>待确认</small> : money(value)}
          </td>)}
          <td>
            {!hidden && total != null && (!complete || estimated.some(Boolean)) &&
              <small>{complete ? '预计合计' : '已知小计'} </small>}
            {!hidden && total == null ? <small>待确认</small> : <strong>{money(total)}</strong>}
          </td>
        </tr>)}</tbody>
    </table>
    {!hidden && hasEstimates && <p className="ls-note">标“估”的金额按 {plan.asOf} 的欠款试算，不含后续新增消费。录入正式账单后以账单为准。</p>}
    {!hidden && plan.upcoming.some(row => !row.complete) && <small>待确认项未计入小计，不能视为零元。</small>}
  </section>;
}

function DueAmount({ statement }) {
  const { money, hidden } = useReport();
  if (hidden) return money(null);
  if (!statement) return <small>待确认</small>;
  const { issued_on, due_on, estimated, amount, items } = statement;
  return <>
    <span>应还 </span>{estimated && <small>预计 </small>}{money(amount)}
    {due_on && <small>{issued_on && issued_on + ' 出账 · '}{due_on} 到期</small>}
    {items?.map((item, i) => <small key={i}>{item.due_on || '当月'} · {money(item.amount)}</small>)}
  </>;
}

function BalancesAndRepayments({ monthly }) {
  const { data, report, money, hidden, open } = useReport();
  const { assets, repayments = [] } = data;
  if (!assets) return monthly ? <ReportLink monthly /> : null;
  const totals = assets.personal_totals;
  return <section className="ls-balances" aria-label="当前余额与还款">
    <div className="ls-head"><h2>{repayments.length ? '当前余额与还款' : '当前余额'}</h2>{monthly && <ReportLink monthly />}</div>
    <dl className="ls-snapshot">
      <div><dt>当前现金</dt><dd>{money(assets.cash_balance)}</dd></div>
      <div><dt>当前欠款</dt><dd>{money(totals?.liabilities)}</dd></div>
      <div><dt>本人净资产</dt><dd>{money(totals?.net_assets)}</dd></div>
    </dl>
    {!!repayments.length && <div>
      <table className="ls-repayments" aria-label={report.month + ' 还款明细'}>
        <thead><tr>
          <th scope="col">{report.month} 还款</th><th scope="col">当前欠款</th>
          <th scope="col">当月已还</th><th scope="col">当月应还 · 到期日</th>
        </tr></thead>
        <tbody>{repayments.map(({ id, name, balance, paid, received, statement }, i) => {
          const label = hidden ? '账户 ' + (i + 1) : name;
          return <tr key={id}>
            <th scope="row"><button type="button" className="ls-link" onClick={() => open({ account: id })}
              aria-label={'查看' + label + '当月流水'}>{label}<Icon name="next" /></button></th>
            <td data-label="当前欠款">{money(balance == null ? null : Math.max(0, -balance))}
              {!hidden && balance > 0 && <small>溢缴 {money(balance)}</small>}</td>
            <td data-label="当月已还">{money(paid)}
              {!hidden && received > 0 && <small>转回现金 {money(received)}</small>}</td>
            <td className="ls-statement"><DueAmount statement={statement} /></td>
          </tr>;
        })}</tbody>
      </table>
      <small>已还按当月实际转入统计，还款本金不计入支出。</small>
    </div>}
    <MonthlyDues />
  </section>;
}

function Budget() {
  const { data, navigate, money, hidden } = useReport();
  const go = () => navigate('budget', { month: data.month });
  return <Section title="预算" action={<button type="button" className="ls-link" onClick={go}>设置预算<Icon name="next" /></button>}>
    {!data.budgets.length && <p className="ls-note">该月尚未设置预算。</p>}
    <div className="ls-budgets">
      {data.budgets.map((row, idx) => <button type="button" className="ls-pair" key={row.id} onClick={go}>
        <span>{row.category && <CategoryIcon category={row.category} />}{row.category || '总支出'}<small>{row.month || '通用预算'}</small></span>
        <span>{!hidden && row.pct != null && <HorizontalBar value={row.pct} max={100}
          tone={row.over ? 'exceeded' : 'used'} hidden={hidden} index={idx} role="progressbar"
          ariaLabel={(row.category || '总支出') + '预算使用率'} valueText={row.pct + '%'} />}</span>
        <span className="ls-value">{money(row.spent)} / {money(row.limit)}</span>
        <span className="ls-link">编辑<Icon name="next" /></span>
      </button>)}
    </div>
  </Section>;
}

function Report({ data, monthly, navigate, privateMode: hidden, refresh, active, setActive }) {
  const summary = useRead(signal => api.projection('summary', data, signal));
  const report = data.monthly_report;
  const value = { data, report, summary, navigate, hidden, refresh,
    open: (filters = {}, month = report.month) => navigate('entries', { month, filters }),
    money: value => amount(value, data.currency, hidden) };

  return <ReportContext.Provider value={value}>
    <Totals />
    {!monthly && <Board {...{ active, setActive }} />}
    <BalancesAndRepayments monthly={monthly} />
    {monthly && <><Daily /><Months /><Members /></>}
    <Budget />
  </ReportContext.Provider>;
}

function Page(props) {
  const { month } = props;
  const state = useRead(async signal => {
    const data = await api.workbench(new URLSearchParams({ month, screen: 'stats' }), signal);
    if (data.month !== month || data.monthly_report?.month !== month) throw new Error();
    return data;
  });
  return <div className={'ls-stats' + (props.privateMode ? ' ls-private' : '')}>
    {state.result ? <Report {...props} data={state.result} refresh={state.retry} /> :
      <Status state={state} label="月度报表" />}
  </div>;
}

export function Stats(props) {
  const [active, setActive] = useState('date');
  return <Page key={props.month + ':' + props.refreshKey} {...props} {...{ active, setActive }} />;
}

export function Monthly(props) {
  return <Page key={props.month + ':' + props.refreshKey} {...props} monthly />;
}
