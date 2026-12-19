import React, { createContext, useContext, useEffect, useId, useLayoutEffect, useRef, useState } from 'react';
import { workbench, projection } from '../../workbench-api.mjs';
import { displayMoney, currencySymbol } from '../../money-display.mjs';
import { FundsOverview } from '../accounts/index.jsx';
import './shell.css';

const pages = {
  overview: ['总览', '家庭财务总览', 'overview'],
  entries: ['流水', '流水明细', 'transactions'],
  accounts: ['账户', '资金账户', 'accounts'],
  work_funds: ['工作资金', '工作资金', 'work_funds'],
  budget: ['预算', '家庭预算', 'budget'],
  stats: ['统计', '统计分析', 'reports'],
  more: ['更多', '更多', 'more'],
  monthly: ['月报', '月度报表', 'monthly'],
  checkup: ['体检', '账目体检与核对', 'reconcile'],
  review: ['待核对', '待核对', 'review'],
};
const navigation = ['overview', 'entries', 'accounts', 'budget', 'stats', 'more'];
const usesScope = page => page === 'review' || page === 'checkup';
function scopedFilters(filters, all) {
  const next = { ...filters };
  if (all) next.scope = 'all';
  else delete next.scope;
  return next;
}
const aliases = {
  transactions: 'entries', ledger: 'entries', book: 'accounts', reports: 'stats',
  charts: 'stats', bill: 'stats', statistics: 'stats', reconcile: 'checkup',
};

// normalizeRoute(hashOrPage: string) -> logical page. Never read filters from a link.
export function normalizeRoute(hashOrPage) {
  const key = String(hashOrPage || '').split('#').pop().replace(/^\//, '').split('?')[0];
  if (Object.hasOwn(aliases, key)) return aliases[key];
  return Object.hasOwn(pages, key) ? key : 'overview';
}

// routeUrl(page: string) -> legacy hash for /app. Only allow listed destinations.
export function routeUrl(page) {
  return '#' + pages[normalizeRoute(page)][2];
}

const pad = value => String(value).padStart(2, '0');
const today = () => new Intl.DateTimeFormat('sv-SE', { timeZone: 'Asia/Shanghai' }).format(new Date());
const validMonth = month => /^(19\d\d|[2-9]\d{3})-(0[1-9]|1[0-2])$/.test(month);
function shift(month, step) {
  const [year, number] = month.split('-').map(Number);
  const date = new Date(year, number - 1 + step, 1);
  return date.getFullYear() + '-' + pad(date.getMonth() + 1);
}
function period(month) {
  const date = today();
  const days = new Date(+month.slice(0, 4), +month.slice(-2), 0).getDate();
  const current = date.slice(0, 7);
  return { days, elapsed: month === current ? +date.slice(-2) : month < current ? days : 0 };
}

// Optional integration hook. Filters live only in memory, even across browser back/forward.
// Pass the service's default month when known, and keep this hook mounted above Shell.
export function useShellRoute(initialMonth = today().slice(0, 7)) {
  const [route, setRoute] = useState(() => ({
    page: normalizeRoute(window.location.hash), month: initialMonth, filters: {},
  }));
  const current = useRef(route);
  const visits = useRef(new Map());
  function remember(next, push) {
    const key = crypto.randomUUID();
    const state = { llVisit: key };
    if (push) window.history.pushState(state, '', routeUrl(next.page));
    else window.history.replaceState({ ...window.history.state, ...state }, '');
    visits.current.set(key, next);
    current.current = next;
    setRoute(next);
  }
  function destination(page, { month, filters } = {}) {
    const last = current.current;
    page = normalizeRoute(page);
    const selected = month || last.month;
    const active = selected === 'all' && page !== 'entries' ? last.singleMonth || initialMonth : selected;
    // The legacy transactions tab kept its filters while visiting other tabs.
    // Include that memory in each visit so back never restores a later search.
    const entryFilters = { ...(last.page === 'entries' ? last.filters : last.entryFilters) };
    if (last.month !== active) delete entryFilters.day;
    const previous = page === 'entries' ? entryFilters : last.page === page ? last.filters : {};
    // Checkup and review retain the source month even when their scope spans all months.
    const inheritScope = !month && usesScope(last.page) && last.filters.scope === 'all';
    const next = usesScope(page) && !filters
      ? scopedFilters(previous, month === 'all' || inheritScope)
      : { ...(filters ?? previous) };
    return { page, month: active, filters: next, entryFilters,
      singleMonth: active === 'all' ? last.singleMonth || last.month : active };
  }
  useEffect(() => {
    remember(current.current, false);
    function restore() {
      const saved = visits.current.get(window.history.state?.llVisit);
      const page = normalizeRoute(window.location.hash);
      if (saved?.page === page) {
        current.current = saved;
        setRoute(saved);
      } else remember(destination(page), false);
    }
    window.addEventListener('popstate', restore);
    window.addEventListener('hashchange', restore);
    return () => {
      window.removeEventListener('popstate', restore);
      window.removeEventListener('hashchange', restore);
    };
  }, [initialMonth]);
  function navigate(page, options) {
    if (current.current.page === normalizeRoute(page) && !options) {
      window.scrollTo(0, 0);
      return;
    }
    remember(destination(page, options), true);
  }
  return {
    page: route.page, month: route.month, singleMonth: route.singleMonth || initialMonth,
    filters: route.filters, navigate,
    onMonthChange: month => navigate(current.current.page, { month }),
  };
}

const paths = {
  overview: 'M4 4h6v6H4z M14 4h6v6h-6z M4 14h6v6H4z M14 14h6v6h-6z',
  entries: 'M3 4h18v16l-3-2-3 2-3-2-3 2-3-2-3 2z M7 9h10 M7 13h10',
  accounts: 'M20 7H5a2 2 0 0 1 0-4h13 M3 5v12a2 2 0 0 0 2 2h16V7 M16 13h1',
  budget: 'M10 3a9 9 0 1 0 11 11H10z M14 3v7h7a9 9 0 0 0-7-7 M5 19l5-5',
  stats: 'M3 4v16h18 M6 14l4-4 4 3 6-6 M16 7h4v4',
  more: 'M5 12h.7 M12 12h.7 M19 12h.7',
  search: 'M18 10a8 8 0 1 1-16 0 8 8 0 0 1 16 0 M16 16l6 6',
  plus: 'M3 12h18 M12 3v18', close: 'M5 5l14 14 M5 19 19 5',
  prev: 'M15 5l-7 7 7 7', next: 'M9 5l7 7-7 7',
  calendar: 'M4 4h16v16H4z M4 9h16 M8 2v4 M16 2v4',
  eye: 'M1 12Q5 5 12 5t11 7q-4 7-11 7T1 12 M16 12a4 4 0 1 1-8 0 4 4 0 0 1 8 0',
  hidden: 'M3 3l18 18 M6 7l-5 5q6 9 15 6 M10 5q8-1 13 7l-3 4 M8 9a4 4 0 0 0 6 6',
  income: 'M6 18 18 6 M6 6h12v12', expense: 'M6 6l12 12 M6 18h12V6',
  refund: 'M9 3 3 9l6 6 M3 9h12a6 6 0 0 1 0 12h-3',
  bell: 'M4 18c-3 0 1-2 1-8a7 7 0 0 1 14 0c0 6 4 8 1 8Z M9 18a3 3 0 0 0 6 0',
  refresh: 'M20 5v6h-6 M20 10a8.5 8.5 0 1 0-1 7',
};
function Icon({ name }) {
  return <svg aria-hidden="true" width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="currentColor"
    strokeLinecap="round" strokeLinejoin="round" strokeWidth={name === 'more' ? 2.2 : 1.45}><path d={paths[name]} /></svg>;
}
function Privacy({ privateMode, onPrivacyChange }) {
  return <button type="button" className="v5-square v5-eye" aria-label={privateMode ? '显示金额' : '隐藏金额'}
    aria-pressed={privateMode} onClick={() => onPrivacyChange(!privateMode)}>
    <Icon name={privateMode ? 'hidden' : 'eye'} />
  </button>;
}

function MonthPicker({ page, month, months = [], all, onMonthChange }) {
  const current = today().slice(0, 7);
  const selected = validMonth(month) ? month : current;
  const latest = [current, selected, ...months.filter(validMonth)].sort().at(-1);
  const options = [...new Set([selected, ...months, ...Array.from({ length: 12 }, (_, i) => shift(current, -i))])]
    .filter(validMonth).sort().reverse();
  const label = value => value.slice(0, 4) + ' 年 ' + Number(value.slice(-2)) + ' 月';
  const { elapsed } = period(selected);
  return <div className="v5-dates">
    {!all && elapsed > 0 && <span className="v5-asof">截至 {Number(selected.slice(-2))} 月 {elapsed} 日</span>}
    <div className="v5-picker">
      <button type="button" aria-label="上个月" disabled={all || selected === '1900-01'}
        onClick={() => onMonthChange(shift(selected, -1))}><Icon name="prev" /></button>
      <label><Icon name="calendar" /><span aria-live="polite">{all ? '全部月份' : label(selected)}</span>
        <select aria-label="月份" value={all ? 'all' : selected} onChange={event => onMonthChange(event.target.value)}>
          {page === 'overview' && <option value="all">全部月份汇总（前往流水）</option>}
          {(page === 'entries' || usesScope(page)) && <option value="all">全部月份</option>}
          {options.map(value => <option value={value} key={value}>{label(value)}</option>)}
        </select>
      </label>
      <button type="button" aria-label="下个月" disabled={all || selected >= latest}
        onClick={() => onMonthChange(shift(selected, 1))}><Icon name="next" /></button>
    </div>
  </div>;
}

function Dialog({ title, close, children }) {
  const ref = useRef(null);
  const id = useId();
  useLayoutEffect(() => {
    const dialog = ref.current;
    dialog.showModal();
    dialog.querySelector('input')?.focus();
    return () => dialog.close();
  }, []);
  return <dialog className="v5-dialog" ref={ref} aria-labelledby={id} onCancel={close}>
    <div className="v5-line"><h2 id={id}>{title}</h2>
      <button type="button" className="v5-square" aria-label="关闭" onClick={close}><Icon name="close" /></button>
    </div>
    {children}
  </dialog>;
}

// Keep the private draft in this dialog. Mask the committed input value too,
// since visually masking it alone leaves the query in accessibility snapshots.
function SearchForm({ privateMode, initialQuery = '', onSearch }) {
  const hint = useId();
  const input = useRef(null);
  const draft = useRef(privateMode ? '' : initialQuery);
  useLayoutEffect(() => {
    input.current.value = privateMode ? '•'.repeat(draft.current.length) : draft.current;
  }, [privateMode]);

  function edit(event) {
    const field = event.currentTarget;
    // Rewriting an active IME composition cancels it. The native password field
    // protects preedit text until compositionend commits it as a single edit.
    if (event.nativeEvent.isComposing) return;
    if (!privateMode) {
      draft.current = field.value;
      return;
    }
    // After a native edit the unchanged prefix and suffix are bullets. Mirror
    // their UTF-16 offsets so insertion, selection replacement and deletion work.
    const { value, selectionStart: caret } = field;
    const prefix = value.slice(0, caret);
    const data = event.nativeEvent.data;
    const added = data && prefix.endsWith(data) ? data : prefix.replace(/^•+/, '');
    const old = draft.current;
    const suffixLength = value.length - caret;
    draft.current = old.slice(0, caret - added.length) + added + old.slice(old.length - suffixLength);
    field.value = '•'.repeat(draft.current.length);
    field.setSelectionRange(caret, caret);
  }
  function submit(event) {
    event.preventDefault();
    event.currentTarget.closest('dialog').close();
    onSearch(draft.current.trim());
  }
  return <form role="search" method="dialog" autoComplete="off" onSubmit={submit}>
    <label>关键词<input ref={input} type={privateMode ? 'password' : 'search'} name="keyword" autoComplete="off"
      onInput={edit} onCompositionEnd={edit}
      spellCheck={false} autoCorrect="off" autoCapitalize="none" enterKeyHint="search"
      placeholder="搜索商户、分类或备注" aria-describedby={privateMode ? hint : undefined} /></label>
    {privateMode && <p id={hint}>已隐藏输入内容，按回车或点搜索查询。</p>}
    <button type="submit" className="v5-primary">搜索</button>
  </form>;
}

const ShellContext = createContext({});
export function Shell({ page, title, month, singleMonth, filters, navigate, onMonthChange, onRecord, privateMode,
  onPrivacyChange, children, data, months = data?.months, onRefresh }) {
  const [search, setSearch] = useState(false);
  const [reload, setReload] = useState(0);
  const [knownMonths, setKnownMonths] = useState([]);
  const main = useRef(null);
  const previous = useRef(page);
  const active = page === 'work_funds' ? 'accounts' : page === 'monthly' ? 'stats' : usesScope(page) ? 'more' : page;
  const all = month === 'all' || (usesScope(page) && filters?.scope === 'all');
  function chooseMonth(value) {
    if (page === 'overview' && value === 'all') {
      navigate('entries', { month: 'all', filters: {} });
    } else if (usesScope(page) && (all || value === 'all')) {
      navigate(page, { month: value === 'all' ? month : value, filters: scopedFilters(filters, value === 'all') });
    } else onMonthChange(value);
  }
  function refresh() {
    if (onRefresh) onRefresh();
    else setReload(value => value + 1);
  }
  useEffect(() => {
    if (previous.current !== page) {
      previous.current = page;
      setSearch(false);
      main.current.focus({ preventScroll: true });
      window.scrollTo(0, 0);
    }
  }, [page]);
  useEffect(() => {
    function shortcut(event) {
      if (event.defaultPrevented || event.isComposing || document.querySelector('dialog[open], [aria-modal="true"]')) return;
      const command = event.ctrlKey || event.metaKey;
      const typing = event.target.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(event.target.tagName);
      if (!event.altKey && ((command && event.key.toLowerCase() === 'k') || (!command && !typing && event.key === '/'))) {
        event.preventDefault();
        setSearch(true);
      }
    }
    document.addEventListener('keydown', shortcut);
    return () => document.removeEventListener('keydown', shortcut);
  }, []);
  function submitSearch(q) {
    setSearch(false);
    navigate('entries', { month: all ? 'all' : month, filters: q ? { q } : {} });
    main.current.focus();
  }
  return <div className="ll-v5">
    <button type="button" className="v5-skip" onClick={() => main.current.focus()}>跳至主要内容</button>
    <header className="v5-header">
      <div className="v5-wrap v5-top">
        <button type="button" className="v5-brand" onClick={() => navigate('overview')}>
          <svg viewBox="0 0 36 40" width="34" height="38" aria-hidden="true">
            <path d="M2 9Q2 5 6 4L25 0Q29 0 29 4V29L2 36Z" fill="#0e8868" />
            <rect x="1" y="7" width="33" height="31" rx="4" fill="#52bc9e" />
            <path d="M1 10Q1 7 5 7H13V24L28 30L33 36Q32 38 29 38H5Q1 38 1 34Z" fill="#00805e" />
            <path d="M9 7H17V22H24V7H27V30H9Z" fill="white" />
          </svg>懒人记账<span>本地</span>
        </button>
        <nav aria-label="账本导航" onKeyDown={event => {
          const items = [...event.currentTarget.children];
          const index = items.indexOf(event.target);
          const key = { ArrowLeft: index - 1, ArrowRight: index + 1, Home: 0, End: items.length - 1 }[event.key];
          if (key != null) {
            event.preventDefault();
            items[(key + items.length) % items.length].focus();
          }
        }}>
          {navigation.map(key => <button type="button" key={key} aria-current={key === active ? 'page' : undefined}
            onClick={() => navigate(key)}><Icon name={key} />{pages[key][0]}</button>)}
        </nav>
        <div className="v5-actions">
          <button type="button" className="v5-square" aria-label="搜索流水" aria-haspopup="dialog"
            aria-keyshortcuts="Control+k Meta+k /" onClick={() => setSearch(true)}><Icon name="search" /></button>
          <button type="button" className="v5-primary" onClick={onRecord}><Icon name="plus" />记一笔</button>
          <button type="button" className="v5-square v5-refresh" aria-label="刷新账本"
            title={data?.coverage?.last ? '流水截至 ' + data.coverage.last : '刷新账本'} onClick={refresh}><Icon name="refresh" /></button>
        </div>
      </div>
    </header>
    <main className="v5-wrap" ref={main} tabIndex={-1}>
      <div className="v5-title v5-line">
        <div><h1>{title || pages[normalizeRoute(page)][1]}</h1>
          {page !== 'overview' && <Privacy privateMode={privateMode} onPrivacyChange={onPrivacyChange} />}</div>
        <MonthPicker page={page} all={all} month={month === 'all' ? singleMonth : month}
          onMonthChange={chooseMonth} months={months ?? knownMonths} />
      </div>
      <ShellContext.Provider key={reload} value={{ data, reload, onRefresh, setKnownMonths }}>{children}</ShellContext.Provider>
    </main>
    {search && <Dialog title="搜索流水" close={() => setSearch(false)}>
      <SearchForm privateMode={privateMode} initialQuery={page === 'entries' ? filters?.q : ''} onSearch={submitSearch} />
    </Dialog>}
  </div>;
}

const decimal = new Intl.NumberFormat('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
function formatAmount(value, currency) {
  return displayMoney(value == null ? null : decimal.format(value), currency);
}

async function readView(month, signal) {
  const params = new URLSearchParams(month ? { month } : {});
  const view = await workbench(params, signal);
  if (!view.totals || !view.currency || !validMonth(view.month) || (month && view.month !== month)) {
    throw new Error('月份或汇总无效');
  }
  return view;
}

// The comparison service owns the cutoff, especially around short months.
// Fetch daily points only for that prior month, never from paginated transactions.
async function compare(view, signal) {
  const { comparison } = await projection('summary', view, signal);
  if (!comparison?.previous_totals || comparison.previous_count === 0) return {};
  const priorMonth = comparison.previous_period?.month || comparison.previous_period?.start?.slice(0, 7);
  if (priorMonth !== shift(view.month, -1) || !validMonth(priorMonth)) return {};
  const earlier = await readView(priorMonth, signal);
  if (['currency', 'revision', 'write_token'].some(key => earlier[key] !== view[key])) {
    throw new Error('对比期间账本已更新');
  }
  return { comparison, earlier };
}

function useOverview(month, supplied, refreshKey, reload) {
  const [state, setState] = useState({});
  const [retry, setRetry] = useState(0);
  useEffect(() => {
    const controller = new AbortController();
    const { signal } = controller;
    function update(change) {
      if (!signal.aborted) setState(previous => ({ ...previous, ...change }));
    }
    setState({ month, supplied, refreshKey, reload, retry });
    async function load() {
      const view = (supplied && !retry && !reload) ? supplied : await readView(month, signal);
      if (signal.aborted) return;
      update({ view });
      projection('accounts', view, signal).then(accounts => update({ accounts }))
        .catch(() => update({ accountError: true }));
      compare(view, signal).then(comparison => update({ ...comparison, compared: true }))
        .catch(() => update({ compareError: true }));
    }
    load().catch(() => update({ error: true }));
    return () => controller.abort();
  }, [month, supplied, refreshKey, reload, retry]);
  const matches = state.month === month && state.supplied === supplied && state.refreshKey === refreshKey &&
    state.reload === reload && state.retry === retry;
  return { ...(matches ? state : {}), retryLoad: () => setRetry(value => value + 1) };
}

function HeroAmount({ value, currency, privateMode }) {
  if (privateMode) return '••••••';
  if (value == null) return '—';
  const prefix = (value < 0 ? '−' : '') + currencySymbol(currency);
  const digits = decimal.format(Math.abs(value));
  return <span className="v5-figure" style={{ '--v5-chars': prefix.length + digits.length }}>
    <span>{prefix}</span>{digits}
  </span>;
}

function FlowDetails({ view, money, privateMode, drill, close }) {
  const { work, transfers, transactions, by_income_member: members = {} } = view;
  const figure = (label, value) => <span className="v5-detail-value">{label} {money(value)}</span>;
  return <Dialog title="本月结余明细" close={close}>
    <p>家庭收入 ＋ 退款 − 支出</p>
    <h3>成员收入</h3>
    {Object.entries(members).map(([member, amount]) =>
      <button type="button" className="v5-detail" key={member} onClick={() => drill({ basis: 'income', member })}>
        {member}<b>{money(amount)}</b>
      </button>)}
    {!Object.keys(members).length && <p>暂无可列示的成员收入。</p>}
    <p>{figure('原流水收入', view.raw_income)}。家庭收入按账本规则调整。</p>
    {transfers && <>
      <button type="button" className="v5-detail" onClick={() => drill({ basis: 'transfer' })}>
        转账 {transfers.count} 笔<b>{money(transfers.total)}</b>
      </button>
      {transfers.account && <p>{transfers.account.name} · {figure('转入', transfers.inflow)} · {figure('转出', transfers.outflow)} · {figure('净转入', transfers.net)}</p>}
    </>}
    {work && <>
      <button type="button" className="v5-detail" onClick={() => drill({ basis: 'work' })}>
        工作结算 · {work.count} 笔依据<b>{money(work.net)}</b>
      </button>
      <p>{figure('工作收款', work.inflow)} · {figure('净走账扣减', work.outflow)}</p>
    </>}
    <h3>最近流水</h3>
    {transactions?.rows?.slice(0, 5).map(row =>
      <button type="button" className="v5-detail" key={row.id} onClick={() => drill({ id: row.id })}>
        <span>{row.occurred_at.slice(5, 10)} · {privateMode ? '流水' : row.merchant || row.note || row.category || '未分类'}</span>
        <b>{money(row.amount)}</b>
      </button>)}
    <button type="button" className="v5-detail" onClick={() => drill({})}>全部流水<Icon name="next" /></button>
  </Dialog>;
}

function Summary({ view, accounts, accountError, comparison, open, drill, money, privateMode, onPrivacyChange }) {
  const [details, setDetails] = useState(false);
  const assets = accounts?.totals;
  const unknown = accounts?.unknown_openings?.length;
  const netChange = comparison?.net_change_pct;
  const samePeriod = comparison?.totals?.net == null || comparison.totals.net === view.totals.net;
  const assetNote = view.month !== today().slice(0, 7) || unknown ? '当前账面' : '';
  return <section className="v5-summary" aria-label="家庭资产与本月收支">
    <div className="v5-panel">
      <div className="v5-caption">
        <h2><button type="button" onClick={() => open('accounts')}>家庭净资产</button></h2>
        <Privacy {...{ privateMode, onPrivacyChange }} />
        <small>{assetNote}{unknown > 0 && ' · ' + unknown + ' 户期初未确认'}</small>
      </div>
      <button type="button" className="v5-hero" aria-label={'查看账户，当前账面净资产 ' + money(assets?.net_assets)} onClick={() => open('accounts')}>
        {!assets && !accountError ? <small role="status">读取资产中…</small> :
          <HeroAmount value={assets?.net_assets} currency={view.currency} privateMode={privateMode} />}
      </button>
      <div className="v5-assets">
        {['assets', 'liabilities'].map((key, index) =>
          <button key={key} type="button" onClick={() => open('accounts')}>
            <span>{index ? '总负债' : '总资产'}</span><b>{money(assets?.[key])}</b>
          </button>)}
      </div>
    </div>
    <div className="v5-panel v5-cash">
      <h2><button type="button" aria-haspopup="dialog" onClick={() => setDetails(true)}>本月结余<Icon name="next" /></button></h2>
      <div className="v5-net">
        <button type="button" className="v5-hero" aria-haspopup="dialog" onClick={() => setDetails(true)}>
          <HeroAmount value={view.totals.net} currency={view.currency} privateMode={privateMode} />
        </button>
        {!privateMode && comparison?.previous_totals.net <= 0 && samePeriod && <span className="v5-change">
          上月同期 {money(comparison.previous_totals.net)}
        </span>}
        {!privateMode && netChange != null && comparison.previous_totals.net > 0 && samePeriod && <span className="v5-change">
          较上月同期 <b className={netChange < 0 ? 'v5-down' : ''}>
            {netChange !== 0 && <Icon name={netChange > 0 ? 'income' : 'expense'} />}
            <span className="v5-sr">{netChange > 0 ? '增加' : netChange < 0 ? '减少' : '持平'}</span>{Math.abs(netChange)}%
          </b>
        </span>}
      </div>
      <div className="v5-flows">
        {Object.entries({ income: '收入', expense: '支出', refund: '退款' }).map(([basis, label]) =>
          <button type="button" key={basis} onClick={() => drill({ basis })}>
            <span><i className={'v5-coin v5-' + basis}><Icon name={basis} /></i>{label}</span><b>{money(view.totals[basis])}</b>
          </button>)}
      </div>
    </div>
    {details && <FlowDetails {...{ view, money, privateMode, drill }} close={() => setDetails(false)} />}
  </section>;
}

function dailyExpenses(view, length) {
  return Array.from({ length }, (_, i) => Number(view.by_day?.[view.month + '-' + pad(i + 1)] ?? 0));
}

// Monotone cubic tangents keep the curve between successive recorded values.
function curve(values, x, y) {
  const heights = values.map(y);
  const slopes = heights.slice(1).map((value, i) => value - heights[i]);
  const tangent = heights.map((_, i) => {
    if (!i) return slopes[0];
    if (i === slopes.length) return slopes[i - 1];
    const a = slopes[i - 1], b = slopes[i];
    return a * b <= 0 ? 0 : 2 * a * b / (a + b);
  });
  return heights.map((value, i) => {
    if (!i) return 'M0 ' + value;
    const delta = (x(i) - x(i - 1)) / 3;
    return 'C' + [x(i - 1) + delta, heights[i - 1] + tangent[i - 1] / 3, x(i) - delta,
      value - tangent[i] / 3, x(i), value].join(' ');
  }).join(' ');
}

function TrendPlot({ now, prior, money, select, priorLabel }) {
  const id = useId();
  const peak = now.indexOf(Math.max(...now));
  const [point, setPoint] = useState(null);
  const selected = point ?? peak;
  const length = Math.max(now.length, prior.length);
  const interval = Math.max(now[peak] * 1.14, ...prior) / 5;
  const unit = 10 ** Math.floor(Math.log10(Math.max(.01, interval)));
  const step = Math.max(unit, Math.ceil(interval / unit) * unit);
  const x = i => i * 100 / Math.max(length - 1, 1);
  const y = value => 100 - value / (step * 5) * 100;
  const line = curve(now, x, y);
  const ticks = Array.from({ length: Math.min(length, 7) }, (_, i) => Math.round(i * (length - 1) / Math.min(6, Math.max(1, length - 1))));
  function show(i) {
    setPoint(Math.min(length - 1, Math.max(0, i)));
  }
  function move(event) {
    const box = event.currentTarget.getBoundingClientRect();
    show(Math.round((event.clientX - box.left) / box.width * (length - 1)));
  }
  function keyDown(event) {
    const next = { ArrowLeft: selected - 1, ArrowDown: selected - 1, ArrowRight: selected + 1,
      ArrowUp: selected + 1, Home: 0, End: length - 1 }[event.key];
    if (next != null) {
      event.preventDefault();
      show(next);
    } else if (event.key === 'Escape') setPoint(null);
    else if (event.key === 'Enter' || event.key === ' ') {
      event.preventDefault();
      select(selected + 1);
    }
  }
  const caption = (selected + 1) + '日' + (now[selected] == null ? '' : ' 本月 ' + money(now[selected])) +
    (prior[selected] == null ? '' : ' ' + priorLabel + ' ' + money(prior[selected]));
  const grid = [0, 1, 2, 3, 4, 5];
  return <div className="v5-chart" onBlur={event => {
    if (!event.currentTarget.contains(event.relatedTarget)) setPoint(null);
  }} onPointerLeave={event => { if (event.pointerType === 'mouse') setPoint(null); }}>
    <div className="v5-plot" role="slider" tabIndex={0} aria-label="每日支出，左右键查看日期，回车查看流水"
      aria-valuemin={1} aria-valuemax={length} aria-valuenow={selected + 1} aria-valuetext={caption}
      onPointerMove={move} onPointerDown={move}
      onClick={event => { if (event.nativeEvent.pointerType !== 'touch') select(selected + 1); }}
      onFocus={() => setPoint(current => current ?? peak)} onKeyDown={keyDown}>
      <svg aria-hidden="true" viewBox="0 0 100 100" preserveAspectRatio="none">
        <defs><linearGradient id={id} x2="0" y2="1">
          <stop stopColor="#ade6d4" stopOpacity=".33" /><stop offset="100%" stopColor="#eaf8f3" stopOpacity=".8" />
        </linearGradient></defs>
        {grid.map(i => <path key={i} d={'M0 ' + (100 - i * 20) + 'H100'} stroke={i ? '#dfe6ec' : '#bcd6ca'}
          strokeDasharray={i ? '4 5' : undefined} />)}
        <path d={line + 'L' + x(now.length - 1) + ' 100H0Z'} fill={'url(#' + id + ')'} />
        {prior.length > 0 && <path d={curve(prior, x, y)} stroke="#7396ff" strokeWidth="2" strokeDasharray="5 6" />}
        <path d={line} stroke="#00805e" strokeWidth="3.5" />
      </svg>
      {grid.map(i => <span key={i} className="v5-tick v5-y" style={{ top: 100 - i * 20 + '%' }}>
        {(step * i).toLocaleString('zh-CN', { notation: step * 5 >= 100000 ? 'compact' : 'standard' })}
      </span>)}
      {ticks.map(i => <span key={i} className="v5-tick v5-x" style={{ left: x(i) + '%' }}>{i + 1}日</span>)}
      {[...new Set([peak, now.length - 1])].map(i =>
        <i key={i} className="v5-dot" style={{ left: x(i) + '%', top: y(now[i]) + '%' }} />)}
      {point == null ? <span className="v5-peak" style={{ left: 'clamp(68px,' + x(peak) + '%,100% - 68px)', top: y(now[peak]) + '%' }}>
        {peak + 1}日 {money(now[peak])}
      </span> :
        <span className="v5-cursor" style={{ left: x(selected) + '%' }}>
          {now[selected] != null && <i className="v5-dot" style={{ top: y(now[selected]) + '%' }} />}
          {prior[selected] != null && <i className="v5-dot v5-prior" style={{ top: y(prior[selected]) + '%' }} />}
        </span>}
    </div>
    {point != null && <button type="button" className="v5-tip" style={x(selected) > 50 ? { left: 0 } : { right: 0 }}
      onClick={() => select(selected + 1)}>{caption}<Icon name="next" /></button>}
  </div>;
}

function Trend({ view, comparison, earlier, compared, compareError, privateMode, money, drill }) {
  const { elapsed, days } = period(view.month);
  const cutoff = Math.max(elapsed, ...Object.keys(view.by_day || {}).map(day => +day.slice(-2) || 0));
  const priorEnd = comparison?.previous_period?.end;
  const priorLabel = elapsed === days ? '上月' : '上月同期';
  const previous = comparison?.previous_totals.expense;
  const current = comparison?.totals?.expense ?? view.totals.expense;
  const comparable = current === view.totals.expense && previous != null && view.monthly_report?.count !== 0;
  const difference = current - previous;
  const empty = !Object.keys(view.by_day || {}).length;
  return <section aria-label="每日支出趋势">
    <div className="v5-line">
      <h2>每日支出趋势</h2>
      {!privateMode && comparable && <span className="v5-difference">较{priorLabel}{difference > 0 ? '多支出' : difference < 0 ? '少支出' : '支出持平'}
        {difference !== 0 && <b className={difference > 0 ? 'v5-down' : ''}>{money(Math.abs(difference))}</b>}
      </span>}
    </div>
    <div className="v5-legend">
      <span><i />本月<b>{money(view.totals.expense)}</b></span>
      {!privateMode && previous != null && <span><i />{priorLabel}<b>{money(previous)}</b></span>}
      {!privateMode && !compared && !compareError && <small role="status">读取同期数据中…</small>}
    </div>
    {privateMode || empty ? <p className="v5-empty">{privateMode ? '金额已隐藏' : '本月暂无支出'}</p> :
      <TrendPlot now={dailyExpenses(view, cutoff)} prior={earlier ? dailyExpenses(earlier, Number(priorEnd?.slice(-2)) || cutoff) : []}
        money={money} priorLabel={priorLabel} select={day => {
          const month = day > cutoff ? earlier.month : view.month;
          drill({ basis: 'expense', day: month + '-' + pad(day) }, month);
        }} />}
  </section>;
}

const colors = ['#48b69a', '#7894ff', '#ffb58d', '#c5a6ff', '#7ab9ff', '#e8a7ab', '#f3ce77', '#90aacc'];
function Categories({ view, money, privateMode, drill }) {
  const [expanded, setExpanded] = useState(false);
  const rows = Object.entries(view.by_category || {}).sort(([a, first], [b, second]) =>
    privateMode ? a.localeCompare(b, 'zh-CN') : second - first);
  const count = '共 ' + rows.length + ' 类';
  return <section aria-label="支出分类">
    <div className="v5-line"><h2>支出分类</h2>
      {rows.length > 8 ? <button type="button" aria-expanded={expanded} onClick={() => setExpanded(!expanded)}>
        {expanded ? '收起' : '展开'} · {count}
      </button> : <span>{count}</span>}
    </div>
    {!rows.length ? <p className="v5-empty">本月暂无分类支出</p> :
      <ul className="v5-bars">{rows.slice(0, expanded ? rows.length : 8).map(([category, amount], index) =>
        <li key={category}>
          <button type="button" onClick={() => drill({ category, basis: 'expense' })}>
            <span>{category}</span>
            <i style={{ backgroundColor: colors[index % colors.length], width: privateMode ? '40%' : amount / (rows[0][1] || 1) * 100 + '%' }} />
            <b>{money(amount)}</b>
          </button>
        </li>)}</ul>}
  </section>;
}

function Budget({ view, money, privateMode, open }) {
  const total = view.budgets?.find(row => !row.category || row.category === '本月总额');
  const { days, elapsed } = period(view.month);
  const time = (elapsed / days * 100).toFixed(1);
  const used = privateMode ? null : total?.pct;
  return <button type="button" className="v5-budget" onClick={() => open('budget')}>
    <span className="v5-limit">
      <strong>本月可用预算</strong>
      <b>{total ? money(total.remaining) : '—'}</b>
      <span>{total ? '总预算 ' + money(total.limit) : '设置总预算'}</span>
    </span>
    <span className="v5-meters">
      <span>预算已用<i><i style={{ width: Math.max(0, Math.min(100, used || 0)) + '%' }} /></i>
        <b>{privateMode ? '•••' : used == null ? '—' : used + '%'}</b></span>
      <span>时间进度<i><i style={{ width: time + '%' }} /></i><b>{time}%</b></span>
      <small>{!elapsed ? '本月尚未开始' : days === elapsed ? '本月已结束' : '本月还剩 ' + (days - elapsed) + ' 天'}</small>
    </span>
  </button>;
}

const issueLabels = {
  low_confidence: '分类待确认', category_type_mismatch: '分类与性质需核对', unmatched_refund: '退款待匹配',
  duplicate: '疑似重复', duplicate_suspected: '疑似重复', source_conflict: '来源单号冲突', own_transfer: '可能是账户调拨',
  credit_repayment: '信用卡还款待核对', stale_advance: '待收回垫付', negative_balance: '账户余额待核对',
  balance_difference: '账户余额有差异', statement_mismatch: '账单与流水不符', pending_category: '待分类',
};
function Pending({ view, open }) {
  const issues = view.issues || [];
  const counts = new Map();
  for (const issue of issues) {
    const label = issueLabels[issue.code] || '其他待核对';
    counts.set(label, (counts.get(label) || 0) + 1);
  }
  return <button type="button" className="v5-pending" onClick={() => open('review')}>
    <strong><Icon name="bell" />待核对<b>{issues.length}</b><Icon name="next" /></strong>
    <span>{issues.length ? [...counts].map(([label, count]) => count + ' 项' + label).join('  ·  ') : '暂无需要核对的项目'}</span>
  </button>;
}

// data is optional. When supplied it must be the complete, unfiltered /view for this month.
// Pass onRefresh with data so a failed version check refreshes the parent snapshot too.
export function Overview({ data, month, refreshKey, navigate, privateMode, onPrivacyChange, onRefresh }) {
  const shell = useContext(ShellContext);
  const snapshot = data ?? shell.data;
  const supplied = snapshot?.month === month && snapshot?.totals && !snapshot.rows_only ? snapshot : undefined;
  const state = useOverview(month, supplied, refreshKey, shell.reload);
  const { view, error, accountError, compareError, retryLoad } = state;
  useEffect(() => {
    if (view?.months) shell.setKnownMonths?.(view.months);
  }, [view, shell.setKnownMonths]);
  function retry() {
    const refresh = onRefresh || shell.onRefresh;
    if (supplied && refresh) refresh();
    else retryLoad();
  }
  if (error) return <p className="v5-status" role="alert">无法读取本月账本。<button type="button" onClick={retry}>重新载入</button></p>;
  if (!view) return <p className="v5-status" role="status">正在载入账本…</p>;
  const props = {
    ...state, privateMode, onPrivacyChange,
    open: page => navigate(page, { month: view.month }),
    drill: (filters, month = view.month) => navigate('entries', { month, filters }),
    money: value => privateMode ? '••••' : formatAmount(value, view.currency),
  };
  return <div className="v5-overview" key={view.month}>
    {(accountError || compareError) && <p className="v5-status" role="alert">
      {accountError && '当前资产负债读取失败。'}{compareError && '同期对比不可用。'}
      <button type="button" onClick={retry}>重新载入</button>
    </p>}
    <Summary {...props} />
    <FundsOverview {...props} />
    <div className="v5-split v5-analysis"><Trend {...props} /><Categories {...props} /></div>
    <div className="v5-split v5-bottom"><Budget {...props} /><Pending {...props} /></div>
  </div>;
}
