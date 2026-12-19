import React, { useState } from 'react';
import * as api from '../../workbench-api.mjs';
import { Bars, checked, metrics, palette, range, Section, Status, Track, useRead, useReport } from './shared.jsx';
import { DailyTrend } from './daily.jsx';

const percent = new Intl.NumberFormat('zh-CN', { style: 'percent', maximumFractionDigits: 1 });
const descending = (a, b) => Math.abs(b.value) - Math.abs(a.value);

function categoryRows(report, basis) {
  const expense = basis === 'expense';
  const totals = expense ? report.by_category : report.by_income_category;
  const counts = expense ? report.by_category_counts : report.by_income_category_counts;
  return Object.entries(totals).map(([label, value]) => ({
    label, value, count: counts[label], filters: expense ? { basis, category: label } : { basis, income_group: label },
  })).sort(descending);
}

function ExpenseShare({ donut = false }) {
  const { report, hidden, money } = useReport();
  const [hover, highlight] = useState('');
  const total = report.totals.expense;
  const rows = categoryRows(report, 'expense').map(row => ({ ...row,
    share: total > 0 && percent.format(row.value / total), name: '查看' + row.label + '支出构成流水',
  }));
  const active = rows.find(row => row.label === hover);
  let end = 0;
  const stops = !hidden && donut && total > 0 && rows.map(({ value }, i) => {
    const start = end;
    end += value / total * 100;
    return palette[i % palette.length] + ' ' + start + '% ' + end + '%';
  });
  return <Section title={donut ? '支出占比' : '支出分类'} action={<small>共 {rows.length} 类</small>}>
    <div className={stops ? 'ls-composition' : undefined}>
      {stops && <div className="ls-donut" role="img" aria-label="本月支出分类环形图"
        style={{ backgroundImage: 'conic-gradient(' + stops.join(',') + ')' }}>
        <span>{active?.label || '本月支出'}<strong>{money(active?.value ?? total)}</strong></span>
      </div>}
      <Bars rows={rows} onHighlight={highlight} empty="该月暂无计入统计的支出。" />
    </div>
  </Section>;
}

export function Daily() {
  return <div className="ls-columns ls-trends"><DailyTrend /><ExpenseShare /></div>;
}

function Breakdown({ basis }) {
  const { report } = useReport();
  const [view, setView] = useState('category');
  const rows = view === 'category' ? categoryRows(report, basis) : report.by_day
    .filter(row => row.counts[basis] > 0)
    .map(row => ({ label: row.date, value: row[basis], count: row.counts[basis], filters: { basis, day: row.date } }));
  return <Section title={metrics[basis] + '明细'} action={<select aria-label="统计方式" value={view} onChange={e => setView(e.target.value)}>
    <option value="category">按分类</option><option value="date">按日期</option>
  </select>}><Bars rows={rows} /></Section>;
}

export function Categories() {
  return <><ExpenseShare donut /><div className="ls-columns"><Breakdown basis="expense" /><Breakdown basis="income" /></div></>;
}

function TransferRows({ account }) {
  const { data, report, money, open } = useReport();
  const state = useRead(async signal => {
    if (!account) return report.transfers;
    const params = new URLSearchParams({ month: report.month, transfer_account: account });
    const result = checked(await api.workbench(params, signal), data);
    if (result.month !== report.month || result.transfers?.account?.id !== account) throw new Error();
    return result.transfers;
  });
  if (!state.result) return <Status state={state} label="转账分类" />;
  const t = state.result;
  return <>
    {t.account && <p className="ls-note"><button type="button" className="ls-link"
      onClick={() => open({ basis: 'transfer', account: t.account.id })}>{t.account.name} 涉及的转账</button>
      {' '}流入 <span className="ls-money">{money(t.inflow)}</span> · 流出 <span className="ls-money">{money(t.outflow)}</span>
      {' '}· 净流入 <span className="ls-money">{money(t.net)}</span></p>}
    <Bars rows={t.by_category.map(row => ({ label: row.category, value: row.total, count: row.count,
      filters: { basis: 'transfer', category: row.category } }))} empty="该月暂无账户转账。" />
    <p className="ls-note">参考账户只区分转入与转出。排除的转账可在「走账与转账」核对。</p>
  </>;
}

export function Types({ account, setAccount }) {
  const { data, report } = useReport();
  return <div className="ls-columns">
    <Section title="收支类型">
      <Bars rows={report.by_type.map(({ label, amount, count, id }) => ({ label, count, value: amount,
        filters: id === 'balance_adjustment' ? { type: id } : { basis: id } }))} />
      <p className="ls-note">转账和余额调整单独列示。斜纹表示负值。</p>
    </Section>
    <Section title="转账分类" action={<label>方向参考账户 <select aria-label="方向参考账户" value={account}
      onChange={e => setAccount(e.target.value)}>
      <option value="">默认账户</option>
      {data.options.accounts.map(item => <option key={item.id} value={item.id}>{item.name}</option>)}
    </select></label>}>
      <TransferRows key={account} account={account} />
    </Section>
  </div>;
}

export function Accounts() {
  const { report, money, open } = useReport();
  const rows = report.by_account;
  const fields = { income: '家庭收入', net_expense: '净支出' };
  const max = Math.max(0, ...rows.flatMap(row => [Math.abs(row.income), Math.abs(row.net_expense)]));
  return <Section title="账户收支">
    <p className="ls-note">净支出为支出减退款，笔数包含两者。计入收入的工作调拨归到收款账户。两列刻度相同，斜纹表示负值。</p>
    {rows.length ? <div role="table" aria-label="账户收支对比" className="ls-accounts">
      <div role="row"><span role="columnheader">账户</span><span role="columnheader">家庭收入</span><span role="columnheader">净支出</span></div>
      {rows.map(row => <div role="row" key={row.id}>
        <strong role="rowheader">{row.name}</strong>
        {Object.entries(fields).map(([basis, label], i) => <div role="cell" key={basis}>
          <button type="button" aria-label={'查看' + row.name + label + '流水'} disabled={!row.counts[basis]}
            aria-description={money(row[basis]) + ' · ' + row.counts[basis] + ' 笔'}
            onClick={() => open({ basis, account_scope: row.id })}>
            {money(row[basis])}<small>{row.counts[basis]} 笔</small>
            <Track value={row[basis]} max={max} color={palette[i ? 2 : 1]} />
          </button>
          {i === 1 && ['expense', 'refund'].map(key => row.counts[key] > 0 &&
            <button type="button" className="ls-link" key={key} onClick={() => open({ basis: key, account_scope: row.id })}>
              {metrics[key]} <span className="ls-money">{money(row[key])}</span>（{row.counts[key]} 笔）
            </button>)}
        </div>)}
      </div>)}
    </div> : <p className="ls-note">该月暂无按账户列示的收支。</p>}
  </Section>;
}

export function Members() {
  const { data, report, open, summary, money, showDetail } = useReport();
  const work = report.work;
  const { by_member: spending, period } = summary.result || {};
  return <div className="ls-columns">
    <Section title="成员收入">
      <Bars rows={Object.entries(data.by_income_member).map(([member, value]) => ({ label: member, value,
        name: '查看' + member + '的收入流水', filters: { basis: 'income', member } })).sort(descending)} />
      <p className="ls-note">拆分流水只计工作所得，缺少归属的所得列为未分配。原流水收入 {money(data.raw_income)}。</p>
      {work?.count > 0 && <>
        <button type="button" className="ls-link" onClick={() => open({ basis: 'work' })}>
          查看工作结算依据 · {work.count} 笔
        </button>
        <p className="ls-note">计入工作收入 {money(work.inflow)} · 净走账扣减 {money(work.outflow)} · 工作净所得 {money(work.net)}</p>
      </>}
    </Section>
    <Section title="成员支出">
      {!summary.result ? <Status state={summary} label="成员支出" /> : spending && period?.start ?
        <><Bars rows={Object.entries(spending).map(([member, value]) => ({ label: member, value,
          name: '查看' + member + '的支出流水', onClick: () => showDetail({ period, basis: 'expense', member }) })).sort(descending)} />
          <p className="ls-note">{range(period)} · 按记录成员列示，退款单列。</p></> :
        <p className="ls-note">本机服务未提供按成员列示的支出。</p>}
    </Section>
  </div>;
}

export function NeutralSummary({ onDetail }) {
  const { report, money, open } = useReport();
  const neutral = report.non_budget;
  if (!neutral) return <p className="ls-note">本机服务未提供不计收支明细。</p>;
  const { transfer, passthrough: pass, balance_adjustment: adjustment } = neutral;
  return <Section title="不计收支汇总" action={<div className="ls-actions">
    {onDetail && <button type="button" className="ls-link" onClick={onDetail}>查看明细</button>}
    <button type="button" className="ls-link" disabled={!neutral.count} aria-label="查看本月不计收支全部流水"
      onClick={() => open({ basis: 'non_budget' })}>全部流水 · {neutral.count} 笔</button></div>}>
    <div className="ls-neutral">
      {[
        ['账户转账', transfer.total, transfer.count, { basis: 'non_budget_transfer' }, '不计收支转账'],
        ['走账与代付净额', pass.net, pass.count, { basis: 'passthrough' }, '走账与代付'],
        ['余额调整', adjustment.amount, adjustment.count, { basis: 'non_budget', type: 'balance_adjustment' }, '余额调整'],
      ].map(([title, value, count, filters, label]) => <button type="button" key={title}
        disabled={!count} onClick={() => open(filters)} aria-label={'查看本月' + label + '流水'}
        aria-description={money(value) + ' · ' + count + ' 笔'}>
        <small>{title}</small><strong>{money(value)}</strong><small>{count} 笔</small>
      </button>)}
    </div>
    <p className="ls-note">以上金额不计入家庭收支与结余。拆分流水仅列代管部分。
      {transfer.income_adjusted_count > 0 && <button type="button" className="ls-link"
        onClick={() => open({ basis: 'income', type: 'transfer' })}>
        {transfer.income_adjusted_count} 笔转账中有 {money(transfer.income_adjusted_total)} 计入家庭收入
      </button>}</p>
  </Section>;
}

export function Neutral() {
  const { report, money, open } = useReport();
  const neutral = report.non_budget;
  if (!neutral) return <NeutralSummary />;
  const { transfer, passthrough: pass, balance_adjustment: adjustment } = neutral;
  return <>
    <NeutralSummary />
    <div className="ls-columns">
      <Section title="走账与代付">
        <p className="ls-note">流入 {money(pass.inflow)}（{pass.inflow_count} 笔）· 流出 {money(pass.outflow)}（{pass.outflow_count} 笔）</p>
        <Bars rows={pass.by_group.map(g => ({ label: g.direction_label + ' · ' + g.category,
          name: '查看走账' + g.direction_label + g.category + '流水', count: g.count, value: g.amount,
          color: g.type === 'refund' ? palette[3] : g.direction === 'outflow' ? palette[2] : palette[1],
          filters: { basis: 'passthrough', type: g.type, category: g.category } }))}
          empty="该月暂无走账、代付或其他排除收支的流水。" />
      </Section>
      <Section title="不计收支转账">
        <Bars rows={transfer.by_category.map(row => ({ label: row.category, value: row.total, count: row.count,
          name: '查看不计收支' + row.category + '转账流水',
          filters: { basis: 'non_budget_transfer', category: row.category } }))} />
      </Section>
    </div>
    <Section title="余额调整">
      <button type="button" className="ls-pair" disabled={!adjustment.count} aria-label="查看余额调整明细流水"
        onClick={() => open({ basis: 'non_budget', type: 'balance_adjustment' })}>
        <span>账面核对调整 · {adjustment.count} 笔</span><strong>{money(adjustment.amount)}</strong>
      </button>
    </Section>
  </>;
}
