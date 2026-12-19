import React, { useLayoutEffect, useRef, useState } from 'react';
import * as api from '../../workbench-api.mjs';
import { checked, Icon, metrics, range, Section, Status, types, useRead, useReport, within } from './shared.jsx';

function Comparison({ title, current, previous, now, prior, changes, absent }) {
  const { money, hidden, showDetail } = useReport();
  if (!changes) return <p className="ls-note">本机服务未提供{title}数据。</p>;
  function cell(period, basis, label, value, empty) {
    if (empty || value == null) return '无记录';
    if (!period?.start || !period.end) return money(value);
    return <button type="button" className="ls-link" onClick={() => showDetail({ period, basis })}
      aria-label={'查看' + title + label + metrics[basis] + '明细'}
      aria-description={range(period) + ' · ' + money(value)}>{money(value)}</button>;
  }
  return <div>
    <h3>{title}</h3>
    <p className="ls-note ls-range"><span>{range(current)}</span> 对比 <span>{range(previous)}</span></p>
    <table aria-label={title + '收支'}>
      <thead><tr><th>指标</th><th>本期</th><th>对比期</th><th>变化</th></tr></thead>
      <tbody>{['income', 'expense'].map(key => {
        const pct = changes[key + '_change_pct'];
        return <tr key={key}><th scope="row">{metrics[key]}</th>
          <td>{cell(current, key, '本期', now?.[key])}</td>
          <td>{cell(previous, key, '对比期', prior?.[key], absent)}</td>
          <td>{hidden ? '••••' : !Number.isFinite(pct) || !Number(prior?.[key]) || absent ? '不可比' : (pct > 0 ? '+' : '') + pct + '%'}</td>
        </tr>;
      })}</tbody>
    </table>
  </div>;
}

export function Comparisons() {
  const { data, summary } = useReport();
  const { comparison: change, yoy, totals, period } = summary.result || {};
  return <Section title="收支同环比">
    {!summary.result ? <Status state={summary} label="收支同环比" /> : <>
      <div className="ls-columns">
        <Comparison title="环比" current={change?.period || period || data.month}
          previous={change?.previous_period || change?.previous_label} now={change?.totals || totals}
          prior={change?.previous_totals} changes={change} absent={change?.previous_count === 0} />
        <Comparison title="同比" current={yoy?.current_period || period || data.month}
          previous={yoy?.period} now={totals} prior={yoy} changes={yoy} />
      </div>
      <p className="ls-note">未结束的月份按相同进度比较，月末按完整自然月比较。基数为零或缺少记录时不可比，缺少账单可能影响结果。</p>
    </>}
  </Section>;
}

function Records({ rows, adjust, busy, excluded, basis }) {
  const { data, money, open, hidden } = useReport();
  const [limit, setLimit] = useState(12);
  return <>
    <ul className="ls-records">{rows.slice(0, limit).map(row => {
      const date = row.occurred_at.slice(0, 10);
      const account = row.account || data.options.accounts.find(a => a.id === row.account_id)?.name;
      return <li key={row.id}>
        <button type="button" onClick={() => open({ id: row.id }, date.slice(0, 7))}>
          <span>{(!hidden && row.merchant) || row.category || types[row.type]}
            <small>{[date, row.advance ? '垫付' : types[row.type], !hidden && row.merchant && row.category,
              account, row.excluded_from_totals && '原流水排除'].filter(Boolean).join(' · ')}</small>
            {!hidden && row.sources?.filter(s => s.ref).map(s => <small key={s.id + s.ref}>{s.label} · {s.ref}</small>)}
          </span>
          <span className="ls-record-amount"><span>{money(row.amount)}</span>
            {basis === 'income' && row.income_effect != null &&
              <small>{row.income_label || '计入收入'} <span>{money(row.income_effect)}</span></small>}
            {row.expense_effect != null &&
              <small>计入支出 <span>{money(row.expense_effect)}</span></small>}
          </span>
        </button>
        {adjust && <button type="button" className="ls-link" disabled={busy}
          onClick={() => adjust(row)}>{excluded ? '恢复' : '排除'}</button>}
      </li>;
    })}</ul>
    {rows.length > limit && <button type="button" className="ls-link" onClick={() => setLimit(limit + 12)}>查看更多流水</button>}
  </>;
}

function EvidencePage({ detail, page, setPage }) {
  const { data } = useReport();
  const { period, basis, member } = detail;
  const state = useRead(async signal => {
    // /view supports single days and income members only. Keep range and expense membership on the service.
    const params = new URLSearchParams({ start: period.start, end: period.end, basis, page, page_size: 12 });
    if (member) params.set('member', member);
    const response = await fetch('/api/transactions?' + params, { signal, mode: 'same-origin', redirect: 'error' });
    if (!response.ok) throw new Error();
    const result = checked(await response.json(), data);
    if (result.period?.start !== period.start || result.period.end !== period.end ||
        !result.rows?.every(row => within(row, period))) throw new Error();
    return result;
  });
  if (!state.result) return <Status state={state} label="区间明细" />;
  const { rows, total, pages } = state.result;
  return <>
    {total ? <Records rows={rows} basis={basis} /> : <p className="ls-note">此范围暂无匹配流水。</p>}
    <div className="ls-head"><small>共 {total} 笔</small>
      {pages > 1 && <div className="ls-actions">
        <button type="button" className="ls-link" disabled={page === 1} onClick={() => setPage(page - 1)}>上一页</button>
        {page} / {pages}
        <button type="button" className="ls-link" disabled={page === pages} onClick={() => setPage(page + 1)}>下一页</button>
      </div>}
    </div>
  </>;
}

export function Evidence({ detail, close }) {
  const ref = useRef(null);
  const [page, setPage] = useState(1);
  useLayoutEffect(() => {
    const dialog = ref.current;
    dialog.showModal();
    return () => dialog.close();
  }, []);
  return <dialog ref={ref} onCancel={close} aria-label="区间明细" onClick={e => {
    if (e.target === ref.current) close();
  }}>
    <div className="ls-dialog">
      <div className="ls-head"><h2>{detail.member}{metrics[detail.basis]}明细</h2>
        <button type="button" aria-label="关闭明细" onClick={close}><Icon name="close" /></button>
      </div>
      <p className="ls-note">{range(detail.period)}</p>
      <EvidencePage key={page} {...{ detail, page, setPage }} />
    </div>
  </dialog>;
}

function CheckDetails({ result, busy, run, excluded }) {
  const { hidden, money } = useReport();
  const { period, previous_period: prior, explanation, limitations, totals, previous_totals: before } = result.comparison;
  const all = [...result.rows, ...result.previous_rows];
  const index = new Map(all.map(row => [row.id, row]));
  const records = ids => ids.map(id => index.get(id)).filter(Boolean);
  const adjust = row => run([...excluded, row]);
  const after = result.rows.filter(row => !within(row, period));
  return <>
    <p role="status">{!hidden && explanation ? explanation.summary :
      range(period) + ' 对比 ' + range(prior) + (explanation ? ' · 金额已隐藏' : ' · 缺少可比流水')}</p>
    <p className="ls-note">{limitations.join('。')}　排除流水只影响本次体检。</p>
    {explanation?.flagged_ids.length > 0 && <details>
      <summary>比较期间有 {explanation.flagged_ids.length} 笔待核实</summary>
      <Records rows={records(explanation.flagged_ids)} {...{ busy, adjust }} />
    </details>}
    {explanation?.drivers.map(driver => <details key={driver.label}>
      <summary>{hidden ? driver.label : driver.reason}</summary>
      <Records rows={records([...driver.current.ids, ...driver.previous.ids])} {...{ busy, adjust }} />
    </details>)}
    {[[result.rows.filter(row => within(row, period)), '本期', totals],
      [result.previous_rows, '上期', before], [after, '本月比较区间外']].map(([rows, title, values]) =>
      rows.length > 0 && <details key={title}>
        <summary>{title}全部流水 {rows.length} 笔{values && <> · 支出 <span className="ls-money">{money(values.expense)}</span></>}</summary>
        <Records rows={rows} {...{ busy, adjust }} />
      </details>)}
    {excluded.length > 0 && <details open>
      <summary>已临时排除 {excluded.length} 笔</summary>
      <Records rows={excluded} busy={busy} excluded adjust={row => run(excluded.filter(r => r.id !== row.id))} />
    </details>}
  </>;
}

export function MonthCheck() {
  const { data } = useReport();
  const [state, setState] = useState({});
  const { busy, result, excluded, error } = state;
  async function run(next = []) {
    if (busy) return;
    setState({ result, excluded, busy: true });
    const params = new URLSearchParams({ month: data.month });
    for (const row of next) params.append('exclude', row.id);
    try {
      const response = checked(await api.analysis('month-check', params), data);
      if (response.period?.month !== data.month || !response.comparison) throw new Error();
      setState({ result: response, excluded: next });
    } catch (error) {
      setState({ result, excluded, error, retry: () => run(next) });
    }
  }
  return <Section title="月度支出体检" action={<button type="button" className="ls-link"
    disabled={busy} aria-expanded={!!result} onClick={() => result ? setState({}) : run()}>
    {busy ? '正在分析…' : result ? '收起' : '查看支出变化'}</button>}>
    {error && <Status state={state} label="月度支出体检" />}
    {result ? <CheckDetails {...{ result, busy, run, excluded }} /> :
      <p className="ls-note">查看影响支出变化的分类、笔数和均价，可临时排除流水后重新比较。</p>}
  </Section>;
}

export function History() {
  const { data, open, money } = useReport();
  return <Section title="月度收支比较">
    {!data.monthly.length ? <p className="ls-note">还没有已记录的月份。</p> :
      <div className="ls-history" role="region" aria-label="各月记录">
        <table aria-label="月度收支比较">
          <thead><tr>{['月份', ...Object.values(metrics), '结余', '笔数'].map(label => <th key={label}>{label}</th>)}</tr></thead>
          <tbody>{data.monthly.map(({ month, totals, count }) => <tr key={month}>
            <th scope="row"><button type="button" className="ls-link" aria-label={'查看' + month + '流水'}
              onClick={() => open({}, month)}>{month}</button></th>
            {Object.entries(metrics).map(([basis, label]) => <td key={basis} data-label={label}>
              <button type="button" className="ls-link" aria-label={'查看' + month + label + '流水'}
                aria-description={money(totals[basis])} onClick={() => open({ basis }, month)}>{money(totals[basis])}</button>
            </td>)}
            <td data-label="结余">{money(totals.net)}</td><td data-label="笔数">{count}</td>
          </tr>)}</tbody>
        </table>
      </div>}
    <p className="ls-note">按各月全部已记录流水列示，未按进度截取。</p>
  </Section>;
}

function SavedBill() {
  const { data, report, money, open } = useReport();
  const state = useRead(async signal => {
    const item = checked(await api.bill(data.month, signal), data);
    if (item.month !== data.month || !item.facts?.totals) throw new Error();
    return item;
  });
  if (!state.result) return <Status state={state} label="月度账单" />;
  const { facts, bill } = state.result;
  return <>
    {Object.entries({ ...metrics, net: '结余' }).map(([key, label]) => <div key={key} className="ls-pair">
      <span>{label}</span><strong>{money(facts.totals[key])}</strong>
      {key !== 'net' && <small>{report.by_type.find(row => row.id === key).count} 笔</small>}
    </div>)}
    <button type="button" className="ls-link" onClick={() => open()}>查看该月流水</button>
    {bill?.body ? <article><h3>{bill.title || '已保存的月报'}</h3><p className="ls-text">{bill.body}</p></article> :
      <p className="ls-note">该月尚无已保存的文字月报。</p>}
  </>;
}

export function Bill() {
  const { hidden } = useReport();
  const [expanded, setExpanded] = useState(false);
  return <Section title="月度账单">
    {hidden ? <p className="ls-note">金额和文字月报已隐藏。</p> :
      <details open={expanded} onToggle={event => setExpanded(event.currentTarget.open)}>
        <summary>{expanded ? '收起月度账单' : '展开月度账单'}</summary>
        {expanded && <SavedBill />}
      </details>}
  </Section>;
}
