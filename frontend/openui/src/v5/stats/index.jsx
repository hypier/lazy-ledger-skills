import React, { useId, useState } from 'react';
import * as api from '../../workbench-api.mjs';
import { ReportContext, useReport, useRead, amount, metrics, Icon, Status, Section } from './shared.jsx';
import { Daily, Categories, Accounts, Members, Types, Neutral, NeutralSummary } from './dimensions.jsx';
import { Comparisons, History, Bill, Evidence, MonthCheck } from './monthly.jsx';
import { LocalAnalysis } from './analysis.jsx';
import './stats.css';

const dimensions = [
  ['date', '按日期', Daily], ['type', '按类型', Types], ['category', '按分类', Categories],
  ['account', '按账户', Accounts], ['member', '按成员', Members], ['neutral', '走账与转账', Neutral],
  ['period', '账单与对比', Period],
];

function Period() {
  return <><Bill /><History /></>;
}

function Board({ transferAccount }) {
  const id = useId();
  const [active, setActive] = useState('date');
  const [account, setAccount] = useState(transferAccount || '');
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
    <div role="tablist" aria-label="统计维度" className="ls-tabs" onKeyDown={keyboard}>
      {dimensions.map(([key, title]) => <button type="button" role="tab" id={id + key} key={key}
        aria-controls={id + '-panel-' + key} aria-selected={key === active}
        tabIndex={key === active ? 0 : -1} onClick={() => setActive(key)}>{title}</button>)}
    </div>
    {dimensions.map(([key, , Panel]) => <div key={key} role="tabpanel" id={id + '-panel-' + key}
      aria-labelledby={id + key} hidden={key !== active}>
      {key === active && <Panel account={account} setAccount={setAccount} />}
    </div>)}
    {active !== 'neutral' && <NeutralSummary onDetail={() => {
      setActive('neutral');
      document.getElementById(id + 'neutral').focus();
    }} />}
  </>;
}

function Totals({ monthly }) {
  const { report, open, money, navigate } = useReport();
  const { month, last_recorded: last, totals, count } = report;
  const counts = Object.fromEntries(report.by_type.map(row => [row.id, row.count]));
  const target = monthly ? 'stats' : 'monthly';
  return <section aria-label="本月收支摘要">
    <div className="ls-head ls-period">
      <span>{month.slice(0, 4)} 年 {Number(month.slice(5))} 月　{count ? '已记录 ' + count + ' 笔' : '暂无流水'}
        {last && <span>记录至 {Number(last.slice(8))} 日</span>}</span>
      <button type="button" className="ls-link" onClick={() => navigate(target, { month })}>
        <Icon name={monthly ? 'chart' : 'report'} />{monthly ? '查看统计' : '查看月报'}<Icon name="next" />
      </button>
    </div>
    <div className="ls-hero">
      <div className="ls-net">本月结余<strong>{money(totals.net)}</strong>
        <small>家庭收入 ＋ 退款 − 支出</small></div>
      <div className="ls-metrics">{Object.entries(metrics).map(([basis, label]) =>
        <button type="button" key={basis} onClick={() => open({ basis })} aria-label={'查看本月' + label + '流水'}
          aria-description={money(totals[basis]) + ' · ' + counts[basis] + ' 笔'}>
          <span><i className={'ls-coin ls-' + basis}><Icon name={basis} /></i>{label}</span>
          <strong>{money(totals[basis])}</strong><small>{counts[basis]} 笔</small>
        </button>)}</div>
    </div>
    {!count && <p className="ls-note">该月没有已记录的流水。空白月份不能视为零消费。</p>}
  </section>;
}

function Budget() {
  const { data, navigate, money, hidden } = useReport();
  const go = () => navigate('budget', { month: data.month });
  return <Section title="预算" action={<button type="button" className="ls-link" onClick={go}>设置预算<Icon name="next" /></button>}>
    {!data.budgets.length && <p className="ls-note">该月尚未设置预算。</p>}
    {data.budgets.map(row => <button type="button" className="ls-pair" key={row.id} onClick={go}>
      <span>{row.category || '总支出'}<small>{row.month || '通用预算'}</small></span>
      <span>{money(row.spent)} / {money(row.limit)}
        {!hidden && row.pct != null && <progress aria-label={(row.category || '总支出') + '预算使用率'}
          value={Math.max(0, Math.min(100, row.pct))} max="100" />}</span>
      <span className="ls-link">编辑<Icon name="next" /></span>
    </button>)}
  </Section>;
}

function Report({ data, monthly, filters, navigate, privateMode: hidden, refresh }) {
  const summary = useRead(signal => api.projection('summary', data, signal));
  const [detail, setDetail] = useState(null);
  const report = data.monthly_report;
  const value = { data, report, summary, navigate, hidden, refresh, showDetail: setDetail,
    open: (filters = {}, month = report.month) => navigate('entries', { month, filters }),
    money: value => amount(value, data.currency, hidden) };

  return <ReportContext.Provider value={value}>
    <Totals monthly={monthly} />
    {!monthly && <Board transferAccount={filters?.transfer_account} />}
    <Comparisons />
    <MonthCheck />
    {monthly && <><Bill /><History /><Members /><Neutral /></>}
    <div className="ls-columns">
      <Budget />
      <LocalAnalysis />
    </div>
    {detail && <Evidence detail={detail} close={() => setDetail(null)} />}
  </ReportContext.Provider>;
}

function Page(props) {
  const { month } = props;
  const state = useRead(async signal => {
    const data = await api.workbench(new URLSearchParams({ month }), signal);
    if (data.month !== month || data.monthly_report?.month !== month) throw new Error();
    return data;
  });
  return <div className={'ls-stats' + (props.privateMode ? ' ls-private' : '')}>
    {state.result ? <Report {...props} data={state.result} refresh={state.retry} /> :
      <Status state={state} label="月度报表" />}
  </div>;
}

export function Stats(props) {
  return <Page key={props.month + ':' + props.refreshKey} {...props} />;
}

export function Monthly(props) {
  return <Page key={props.month + ':' + props.refreshKey} {...props} monthly />;
}
