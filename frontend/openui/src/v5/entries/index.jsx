import React, { useEffect, useRef, useState } from 'react';
import { workbench } from '../../workbench-api.mjs';
import { CategoryLabel } from '../../category-icons.jsx';
import { Icon, Select, dateLabel, money, named, types, typeOptions } from './ui.jsx';
import { EntryDialog } from './editor.jsx';
import { SplitDetails } from './splits.jsx';
import './entries.css';

const fields = ['id', 'account', 'account_scope', 'category', 'type', 'source', 'method', 'basis', 'income_group', 'member', 'day'];
const basisNames = {
  ...types, income: '家庭收入', work: '工作结算依据', net_expense: '净支出（支出减退款）',
  non_budget: '不计收支', non_budget_transfer: '不计收支转账', passthrough: '走账与代付（不计收支）',
};

function useView(params, refreshKey) {
  const [state, setState] = useState({});
  const [retry, setRetry] = useState(0);
  const previous = useRef();
  const query = params.toString();
  const key = JSON.stringify([query, refreshKey, retry]);
  useEffect(() => {
    const controller = new AbortController();
    const request = new URLSearchParams(query);
    const old = previous.current;
    const token = old?.refreshKey === refreshKey && old?.retry === retry &&
      old?.view.month === request.get('month') ? old.view.write_token : undefined;
    if (token) request.set('rows_month', old.view.month);
    workbench(request, controller.signal, token).then(result => {
      if (controller.signal.aborted) return;
      if (result.month !== request.get('month') || result.rows_only &&
          (!token || token !== result.write_token || old.view.revision !== result.revision)) {
        throw new Error('账本已更新，请刷新后核对。');
      }
      const view = result.rows_only ? { ...old.view, transactions: result.transactions } : result;
      previous.current = { view, refreshKey, retry };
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

function Filters({ filters, update, options, privateMode, reset, loading, period, total, refresh, text, setText }) {
  const query = filters.q ?? filters.query ?? '';
  const [expanded, setExpanded] = useState(false);
  const controls = [
    ['account', '账户', options?.accounts.map(a => ({ id: a.id, label: a.name })) || []],
    ['category', '分类', named(options?.categories || [])],
    ['type', '性质', typeOptions], ['source', '来源', options?.sources || []], ['method', '方式', options?.methods || []],
  ];
  const active = controls.filter(([key]) => filters[key]).length;
  const scope = [
    filters.id && '指定流水', filters.day, filters.account_scope &&
      (options?.accounts.find(a => a.id === filters.account_scope)?.name || '未指定账户'),
    filters.basis === 'net_expense' && filters.type === 'expense' ? '支出' : basisNames[filters.basis],
    filters.income_group, privateMode && filters.member ? '成员' : filters.member,
  ].filter(Boolean).join(' · ');
  const visibleScope = [period === 'all' && '全部月份', scope].filter(Boolean).join(' · ');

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
      <label><Icon name="search" />
        <input type="search" aria-label="搜索" placeholder="搜索编号、商户、备注或来源"
          value={privateText(text, privateMode, true)} onChange={e => search(e.target)}
          onKeyDown={e => { if (e.key === 'Enter' && !e.nativeEvent.isComposing) update({ q: text }); }} />
      </label>
      <button type="button" className="ve-expand" aria-expanded={expanded} onClick={() => setExpanded(!expanded)}>
        <Icon name="filter" />筛选{active > 0 && ' ' + active}
      </button>
    </div>
    <div className={'ve-selects' + (expanded ? ' ve-expanded' : '')}>
      {controls.map(([key, label, items]) => <Select key={key} label={label} value={filters[key]} options={items}
        change={value => update({ [key]: value, q: text, ...(key === 'account' ? { account_scope: '' } : {}) })} />)}
    </div>
    <div className="ve-tools">
      <strong aria-live="polite">{loading ? '正在载入…' : total != null ? total + ' 笔' : '流水'}</strong>
      {visibleScope && <span className="ve-scope">{visibleScope}</span>}
      <button className="ve-link" type="button" onClick={() => update({ month: period === 'all' ? '' : 'all', day: '', q: text })}>
        {period === 'all' ? '返回单月' : '查看全部月份'}
      </button>
      {(scope || active > 0 || text || query) && <button type="button" className="ve-link"
        onClick={() => { setText(''); reset(); }}>清除筛选</button>}
      <button className="ve-link ve-refresh" type="button" disabled={loading} onClick={refresh}><Icon name="refresh" />刷新</button>
    </div>
  </section>;
}

function Rows({ view, disabled, privateMode, basis, open, inspect }) {
  const { transactions, currency, options } = view;
  const display = value => privateText(value, privateMode);
  return <table className="ve-table" aria-label="流水明细">
    <thead><tr>{['日期 / 对方', '性质', '分类', '账户', '金额', '操作'].map(label => <th scope="col" key={label}>{label}</th>)}</tr></thead>
    <tbody>{transactions.rows.map(row => {
      const kind = row.category === '余额调整' ? 'balance_adjustment' : row.type;
      const account = [row.account || '—', row.to_account].filter(Boolean).join(' → ');
      const split = !!row.splits?.length;
      const linked = !!row.custody_settlements?.length;
      const name = display(row.merchant || row.note) || (split ? '工作款转入' : row.category || types[kind]);
      const sign = kind === 'expense' ? '−' : ['income', 'refund'].includes(kind) ? '+' : '';
      return <tr key={row.id} className={split || linked ? 've-detailed' : undefined}>
        <td>
          <strong>{name}</strong>
          <details>
            <summary><time dateTime={row.occurred_at}>{row.occurred_at.slice(0, 10)}</time> ·
              {split ? ' 来源与 ' + row.splits.length + ' 项用途' : linked ? ' 来源与关联原单' : ' 查看来源'}</summary>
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
              <SplitDetails {...{ row, currency, view, privateMode, inspect }} />
            </div>
          </details>
        </td>
        <td><span className={'ve-type ve-' + kind}><Icon name={kind} />{types[kind] || kind}</span></td>
        <td><CategoryLabel category={row.category} />
          {!split && ['income', 'work'].includes(basis) && row.income_effect != null &&
            <small>{row.income_label} {privateMode ? '••••' : money(row.income_effect, currency)}</small>}
        </td>
        <td>{account}</td>
        <td className="ve-number"><strong>{privateMode ? '••••' : sign + money(row.amount, currency)}</strong>
          {split ? <small>转账总额</small> : linked ? <small>含代管转出</small> :
            row.excluded_from_totals && <small>排除在收支之外</small>}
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
  const [edit, setEdit] = useState(null);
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
    {props.renderSummary?.(loading || error ? undefined : view, loading)}
    <Filters filters={filters} text={text} setText={setText} options={view?.options} period={period} privateMode={privateMode}
      loading={loading} total={transactions?.total} refresh={refresh} reset={() => go({})}
      update={patch => go({ ...filters, q: query, ...patch })} />
    {error && <div role="alert" className="ve-alert">{privateMode ? '读取流水失败。' : error.message}
      <button className="ve-link" type="button" onClick={refresh}>重新载入</button>
    </div>}
    {!!view?.pending_entries?.length && <section aria-label="待补金额" className="ve-pending">
      {view.pending_entries.map(({ operation_id, pending }) => <div key={operation_id}>
        <div><strong>{pending.length} 笔待补金额</strong>
          <small>{pending[0].occurred_at.slice(0, 10)} · {privateText(pending[0].note || pending[0].merchant, privateMode)}{pending.length > 1 && ' 等'}</small>
        </div>
        <button type="button" disabled={loading} onClick={() => setEdit({ kind: 'resume', operation_id })}>补填金额</button>
      </div>)}
    </section>}
    {transactions && <div aria-busy={loading}>
      {transactions.rows.length > 0 ? <>
        <Rows view={view} open={setEdit} disabled={loading} privateMode={privateMode} basis={filters.basis}
          inspect={id => navigate('entries', { month: 'all', filters: { id } })} />
        <nav className="ve-pager" aria-label="流水翻页">
          <button type="button" disabled={loading || transactions.page <= 1} onClick={() => pageTo(transactions.page - 1)}><Icon name="left" />上一页</button>
          <span>第 {transactions.page} 页，共 {transactions.pages} 页</span>
          <button type="button" disabled={loading || transactions.page >= transactions.pages} onClick={() => pageTo(transactions.page + 1)}>下一页<Icon name="right" /></button>
        </nav>
      </> : !loading && <div className="ve-empty">
        <p>当前筛选没有流水。</p><button type="button" className="ve-primary" onClick={onRecord}>记一笔</button>
      </div>}
    </div>}
    {edit && <EntryDialog {...props} initialView={view} edit={edit} onStale={refresh} onClose={() => setEdit(null)} />}
  </section>;
}

export function RecordDialog({ open, ...props }) {
  return open ? <EntryDialog {...props} edit={{ kind: 'new' }} /> : null;
}
