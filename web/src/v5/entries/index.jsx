import React, { useEffect, useRef, useState } from 'react';
import { workbench } from '../../workbench-api.mjs';
import { CategoryLabel } from '../../category-icons.jsx';
import { Loading } from '../loading.jsx';
import { Icon, Select, dateLabel, money, named, types, typeOptions } from './ui.jsx';
import { allocationLabel, decimal } from './fields.mjs';
import { transferFlow, transferPath, transferViewpoint } from './transfer-flow.mjs';
import './entries.css';

const fields = ['id', 'account', 'account_scope', 'all_accounts', 'category', 'type', 'source', 'method', 'basis', 'income_group', 'member', 'day'];
const basisNames = {
  ...types, work: '工作结算依据', net: '结余', net_expense: '净支出（支出减退款）',
  non_budget: '不计收支', non_budget_transfer: '不计收支转账', passthrough: '走账与代付（不计收支）',
};

function useView(params, refreshKey) {
  const [state, setState] = useState({});
  const [retry, setRetry] = useState(0);
  const query = params.toString();
  const key = JSON.stringify([query, refreshKey, retry]);
  useEffect(() => {
    const controller = new AbortController();
    const request = new URLSearchParams(query);
    workbench(request, controller.signal).then(view => {
      if (controller.signal.aborted) return;
      setState({ key, view });
    }).catch(error => {
      if (!controller.signal.aborted) setState({ key, error });
    });
    return () => controller.abort();
  }, [key, query, refreshKey, retry]);
  return {
    view: state.view, loading: key !== state.key, error: key === state.key && state.error,
    refresh: () => setRetry(value => value + 1),
  };
}

// Recorded text can include the date alongside amounts, including full-width digits and spoken Chinese.
const dateOrAmount = /(\d{4}[-/]\d{1,2}[-/]\d{1,2}|(?:\d{4}年)?\d{1,2}月\d{1,2}日)|[\p{Sc}\p{N}]+(?:[,.，．]\p{N}+)*|[零〇一二两三四五六七八九十百千万亿壹贰叁肆伍陆柒捌玖拾佰仟]+(?=\s*[元圆块角毛分])/gu;

function privateText(value, hidden, editing = false) {
  if (!hidden || !value) return value;
  return String(value).replace(dateOrAmount, (part, date) => date || (editing ? '•'.repeat(part.length) : '•••'));
}

function Filters({ filters, update, options, privateMode, reset, loading, period, total, refresh, text, setText, children }) {
  const query = filters.q ?? filters.query ?? '';
  const [expanded, setExpanded] = useState(false);
  const controls = [
    ['account', '账户', options?.accounts.map(a => ({ id: a.id, label: a.archived ? a.name + '（已归档）' : a.name })) || []],
    ['category', '分类', named(options?.categories || [])],
    ['type', '性质', typeOptions], ['source', '来源', options?.sources || []], ['method', '方式', options?.methods || []],
  ];
  const active = controls.filter(([key]) => filters[key]).length;
  const scope = [
    filters.id && '指定流水', filters.day, filters.all_accounts && '全部账户',
    (filters.account_scope || filters.account) &&
      (options?.accounts.find(a => a.id === (filters.account_scope || filters.account))?.name || '未指定账户'),
    filters.basis === 'net_expense' && filters.type === 'expense' ? '支出' : basisNames[filters.basis],
    filters.income_group, privateMode && filters.member ? '成员' : filters.member,
  ].filter(Boolean).join(' · ');
  const personal = !filters.account && !filters.account_scope && !filters.id && !filters.all_accounts;
  const visibleScope = [period === 'all' && '全部月份', personal && '本人账户', scope].filter(Boolean).join(' · ');

  function search(input) {
    if (!privateMode) return setText(input.value);
    // Mask one character per digit. Preserve the untouched prefix and suffix across an edit.
    const shift = text.length - input.value.length;
    setText(input.value.replace(/•/g, (_, i) => text[i < input.selectionStart ? i : i + shift] ?? '•'));
  }

  useEffect(() => {
    if (query === text) return;
    const timer = setTimeout(() => update({ q: text }), 275);
    return () => clearTimeout(timer);
  }, [text, query, update]);

  return <section className="ve-filters" aria-label="流水筛选">
    <div className="ve-search">
      <label><span>关键词</span><Icon name="search" />
        <input type="search" aria-label="搜索" placeholder="搜索编号、商户、备注或来源"
          value={privateText(text, privateMode, true)} onChange={e => search(e.target)}
          onKeyDown={e => { if (e.key === 'Enter' && !e.nativeEvent.isComposing) update({ q: text }); }} />
      </label>
      <button type="button" className="ve-expand" aria-expanded={expanded} aria-controls="ve-selects" onClick={() => setExpanded(!expanded)}>
        <Icon name="filter" />筛选{active > 0 && ' ' + active}
      </button>
    </div>
    <div id="ve-selects" className={'ve-selects' + (expanded ? ' ve-expanded' : '')}>
      {controls.map(([key, label, items]) => <Select key={key} label={label} value={filters[key]} options={items}
        blank={key === 'account' && !filters.all_accounts ? '本人账户' : '全部'}
        change={value => update({ [key]: value, q: text, ...(key === 'account' ? { account_scope: '', all_accounts: '' } : {}) })} />)}
    </div>
    <div className="ve-tools">
      <div className="ve-count">
        <strong aria-live="polite">{loading ? '正在载入…' : total != null ? total + ' 笔' : '流水'}</strong>
        {visibleScope && <span className="ve-scope">{visibleScope}</span>}
      </div>
      {!filters.basis && (personal || filters.all_accounts) && <button type="button" className="ve-link"
        onClick={() => update({ all_accounts: personal ? '1' : '' })}>{personal ? '查看全部账户' : '只看本人账户'}</button>}
      <button className="ve-link" type="button" onClick={() => update({ month: period === 'all' ? '' : 'all', day: '', q: text })}>
        {period === 'all' ? '返回单月' : '查看全部月份'}
      </button>
      {(scope || active > 0 || text || query) && <button type="button" className="ve-link"
        onClick={() => { setText(''); reset(); }}>清除筛选</button>}
      <div className="ve-commands">
        {children}
        <button className="ve-link ve-refresh" type="button" disabled={loading} onClick={refresh}><Icon name="refresh" />刷新</button>
      </div>
    </div>
  </section>;
}

function TransferPath({ row }) {
  const path = transferPath(row);
  if (!path) return [row.account || '—', row.to_account].filter(Boolean).join(' → ');
  return <span className="ve-transfer-path">
    <span><em>转出</em>{path.from}</span>
    <span aria-hidden="true"> → </span>
    <span><em>转入</em>{path.to}</span>
  </span>;
}

function Rows({ view, disabled, privateMode, basis, open, inspect, viewpoint }) {
  const { transactions, currency, options } = view;
  const display = value => privateText(value, privateMode);
  return <table className="ve-table" aria-label="流水明细">
    <thead><tr>{['日期 / 对方', '性质', '分类', '账户', '金额', '操作'].map(label => <th scope="col" key={label}>{label}</th>)}</tr></thead>
    <tbody>{transactions.rows.map(row => {
      const kind = row.category === '余额调整' ? 'balance_adjustment' : row.type;
      const flow = transferFlow(row, viewpoint);
      const split = row.allocations?.length > 1;
      const passThrough = row.kind !== 'transfer' && row.allocations?.some(a => a.kind === 'neutral');
      const linked = row.allocations?.some(a => a.parent_tx);
      const reporting = row.report_cents != null;
      const name = display(row.merchant || row.note) || row.category || types[kind];
      const sign = kind === 'expense' ? '−' : ['income', 'refund'].includes(kind) ? '+' : flow?.sign || '';
      const amountClass = flow?.side === 'in' ? 've-dir-in' : flow?.side === 'out' ? 've-dir-out' : undefined;
      return <tr key={row.id} data-flow={kind} className={split || linked ? 've-detailed' : undefined}>
        <td>
          <div className="ve-name">
            <strong>{name}</strong>
            {reporting && <small>统计日 {row.report_days.join('、')}</small>}
          </div>
          <details>
            <summary><span>{reporting && '收付日 '}<time dateTime={row.occurred_at}>{row.occurred_at.slice(0, 10)}</time> ·
              {split ? ' 来源与 ' + row.allocations.length + ' 项用途' : linked ? ' 来源与关联原单' : ' 查看来源'}</span>
              <Icon name="right" /></summary>
            <div className="ve-evidence">
              <div>
                <small>{dateLabel(row.occurred_at)}</small>
                {row.note && row.merchant && <small>{display(row.note)}</small>}
                {row.method && <small>方式 {options.methods?.find(item => item.id === row.method)?.label || row.method}</small>}
                {!split && row.member && <small>成员 {display(row.member)}</small>}
                <small>流水编号 {display(row.id)}</small>
                {row.sources?.map((source, i) => <small key={i}>{display(source.label)}{source.ref && ' · ' + display(source.ref)}</small>)}
                {split && row.income_effect != null && <small>计入收入 <span className="ve-value">
                  {privateMode ? '••••' : money(row.income_effect, currency)}
                </span></small>}
              </div>
              {!privateMode && row.allocations?.map(a => <div key={a.part}>
                <small>分项 {a.part} · {allocationLabel(row.kind, a.kind)} {decimal(a.cents)} {a.member_id}</small>
                {a.recognized_on && <small>支出确认日 {a.recognized_on}</small>}
                {a.parent_tx && <button type="button" className="ve-link" onClick={() => inspect(a.parent_tx)}>
                  原单 {a.parent_tx} · {a.parent_part}</button>}
              </div>)}
            </div>
          </details>
        </td>
        <td><span className={'ve-type ve-' + kind}><Icon name={kind} />{types[kind] || kind}</span>
          {flow?.label && <small className={amountClass}>{flow.label}</small>}
          {passThrough && <small>{split ? '含走账' : '整笔走账'}</small>}
        </td>
        <td><CategoryLabel category={row.category} />
          {!split && ['income', 'work'].includes(basis) && row.income_effect != null &&
            <small>{row.income_label} {privateMode ? '••••' : money(row.income_effect, currency)}</small>}
        </td>
        <td><TransferPath row={row} /></td>
        <td className="ve-number">{reporting ? <>
          <strong>{privateMode ? '••••' : money(row.report_cents / 100, currency)}</strong>
          <small>原单 {privateMode ? '••••' : sign + money(row.amount, currency)}</small>
        </> : <><strong className={amountClass}>{privateMode ? '••••' : sign + money(row.amount, currency)}</strong>
          {split ? <small>原单总额</small> : linked ? <small>已关联原单</small> :
            !!row.excluded_from_totals && <small>排除在收支之外</small>}
        </>}
        </td>
        <td><button type="button" className="ve-link" aria-description={name} disabled={disabled}
          onClick={() => open({ kind: 'edit', row })}><Icon name="edit" />编辑</button></td>
      </tr>;
    })}</tbody>
  </table>;
}

function isSingleMonth(value) {
  return typeof value === 'string' && /^\d{4}-(0[1-9]|1[0-2])$/.test(value) && value >= '1900-01';
}

export function Entries(props) {
  const { filters = {}, month, singleMonth, navigate, privateMode, onRecord, refreshKey } = props;
  const [pager, setPager] = useState({});
  const start = useRef(null);
  const period = filters.month || month;
  const lastMonth = useRef();
  useEffect(() => { if (isSingleMonth(month)) lastMonth.current = month; }, [month]);
  const params = new URLSearchParams({ month: period });
  for (const field of fields) if (filters[field]) params.set(field, filters[field]);
  const query = filters.q ?? filters.query ?? '';
  const [text, setText] = useState(query);
  useEffect(() => setText(query), [query]);
  if (query) params.set('query', query);
  const scope = params.toString();
  useEffect(() => { setPager({}); }, [scope]);
  params.set('page', pager.scope === scope ? pager.page : 1);
  const { view, loading: fetching, error, refresh } = useView(params, refreshKey);
  const loading = fetching || text !== query;
  const transactions = view?.transactions;
  const go = next => {
    const nextFilters = Object.fromEntries(Object.entries(next)
      .filter(([key, value]) => key !== 'query' && key !== 'month' && value));
    // An account drilldown can mount directly in "all", before Entries has seen a single month.
    const returnMonth = isSingleMonth(singleMonth) ? singleMonth : lastMonth.current || view?.monthly_report?.month;
    const nextMonth = next.month === '' ? returnMonth : next.month || month;
    navigate('entries', { month: nextMonth, filters: nextFilters });
  };
  function pageTo(page) {
    setPager({ scope, page });
    start.current.focus();
    start.current.scrollIntoView({ block: 'start' });
  }
  return <section className="ve-entries" aria-label="流水" ref={start} tabIndex={-1}>
    {!filters.account && !filters.account_scope && !filters.id && !filters.all_accounts &&
      props.renderSummary?.(loading || error ? undefined : view, loading)}
    <Filters filters={filters} text={text} setText={setText} options={view?.options} period={period} privateMode={privateMode}
      loading={loading} total={transactions?.total} refresh={refresh} reset={() => go({})}
      update={patch => go({ ...filters, q: query, ...patch })}>
      {!privateMode && <>
        <button type="button" className="ve-link" onClick={() => props.open('import')}><Icon name="files" />导入账单</button>
        <button type="button" className="ve-link" onClick={() => props.open('undo', null, undefined, props.lastDelete)}>
          <Icon name="undo" />撤销操作 / 恢复</button>
      </>}
    </Filters>
    {error && <div role="alert" className="ve-alert">{privateMode ? '读取流水失败。' : error.message}
      <button className="ve-link" type="button" onClick={refresh}>重新载入</button>
    </div>}
    {!transactions && fetching && <Loading>正在读取流水…</Loading>}
    {transactions && <div aria-busy={loading}>
      {transactions.rows.length > 0 ? <>
        <Rows view={view} open={({ row }) => props.open('edit', row, view)} disabled={loading} privateMode={privateMode} basis={filters.basis}
          viewpoint={transferViewpoint(filters, view.assets?.personal_account_ids)}
          inspect={id => navigate('entries', { month: 'all', filters: { id } })} />
        <nav className="ve-pager" aria-label="流水翻页">
          <button type="button" disabled={loading || transactions.page <= 1} onClick={() => pageTo(transactions.page - 1)}><Icon name="left" />上一页</button>
          <span>第 {transactions.page} 页，共 {transactions.pages} 页</span>
          <button type="button" disabled={loading || transactions.page >= transactions.pages} onClick={() => pageTo(transactions.page + 1)}>下一页<Icon name="right" /></button>
        </nav>
      </> : !loading && <div className="ve-empty">
        <Icon name="search" />
        <p role="status">当前筛选没有流水。</p>
        <small>试试其他月份，或调整账户和分类。</small>
        <button type="button" className="ve-link" onClick={onRecord}>记一笔</button>
      </div>}
    </div>}
  </section>;
}
