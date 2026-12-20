import React, { createContext, useContext, useEffect, useId, useLayoutEffect, useRef, useState } from 'react';
import { workbench, projection } from '../../workbench-api.mjs';
import { displayMoney, currencySymbol } from '../../money-display.mjs';
import { FundsOverview } from '../accounts/index.jsx';
import { Icon } from '../icons.jsx';
import { ChartTypeToggle, HorizontalBar, TrendChart } from '../charts.jsx';
import { MonthTrendSection } from '../stats/months.jsx';
import { Loading } from '../loading.jsx';
import { categoryColor, CategoryIcon } from '../../category-icons.jsx';
import mark from './ledger.svg';
import './shell.css';

const pages = {
  overview: ['总览', '个人财务总览', 'overview'],
  entries: ['流水', '流水明细', 'transactions'],
  accounts: ['账户', '资金账户', 'accounts'],
  work_funds: ['工作资金', '工作资金', 'work_funds'],
  budget: ['预算', '个人预算', 'budget'],
  stats: ['统计', '个人统计', 'reports'],
  more: ['更多', '更多', 'more'],
  monthly: ['月报', '个人月报', 'monthly'],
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
          <img src={mark} width="32" height="32" alt="" />懒人记账<span>本地</span>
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
          <button type="button" className="v5-square v5-refresh" aria-label="刷新账本"
            title={data?.coverage?.last ? '流水截至 ' + data.coverage.last : '刷新账本'} onClick={refresh}><Icon name="refresh" /></button>
          <button type="button" className="v5-primary" onClick={onRecord}><Icon name="plus" />记一笔</button>
        </div>
      </div>
    </header>
    <main className="v5-wrap" ref={main} tabIndex={-1}>
      <div className="v5-title v5-line">
        <div><h1>{title || pages[normalizeRoute(page)][1]}</h1>
          {page !== 'overview' && <Privacy privateMode={privateMode} onPrivacyChange={onPrivacyChange} />}</div>
        {page !== 'accounts' && <MonthPicker page={page} all={all} month={month === 'all' ? singleMonth : month}
          onMonthChange={chooseMonth} months={months ?? knownMonths} />}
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
      compare(view, signal).then(update)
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
  return <Dialog title="本月个人结余明细" close={close}>
    <p>本人账户收入 ＋ 退款 − 支出</p>
    <h3>本人账户收入按成员分配</h3>
    {Object.entries(members).map(([member, amount]) =>
      <button type="button" className="v5-detail" key={member} onClick={() => drill({ basis: 'income', member })}>
        {privateMode ? '成员' : { unassigned: '未分配', untagged: '未标注' }[member] || member}<b>{money(amount)}</b>
      </button>)}
    {!Object.keys(members).length && <p>暂无可列示的成员收入。</p>}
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
    {!!transactions?.rows?.length && <h3>最近流水</h3>}
    {transactions?.rows?.slice(0, 5).map(row =>
      <button type="button" className="v5-detail" key={row.id} onClick={() => drill({ id: row.id })}>
        <span>{row.occurred_at.slice(5, 10)} · {privateMode ? '流水' : row.merchant || row.note || row.category || '未分类'}</span>
        <b>{money(row.amount)}</b>
      </button>)}
    <button type="button" className="v5-detail" onClick={() => drill({})}>查看本人账户流水<Icon name="next" /></button>
  </Dialog>;
}

function Summary({ view, accounts, accountError, comparison, open, drill, money, privateMode, onPrivacyChange }) {
  const [details, setDetails] = useState(false);
  const assets = accounts?.personal_totals;
  const unknown = accounts?.personal_unknown_openings?.length;
  const netChange = comparison?.net_change_pct;
  const samePeriod = comparison?.totals?.net == null || comparison.totals.net === view.totals.net;
  const assetNote = [
    view.month !== today().slice(0, 7) && '当前账面',
    unknown > 0 && unknown + ' 户期初未确认',
    accounts?.unknown_count > 0 && accounts.unknown_count + ' 笔未指定账户，未计入',
  ].filter(Boolean).join(' · ');
  return <section className="v5-summary" aria-label="本人账户资产与本月收支">
    <div className="v5-panel">
      <div className="v5-caption">
        <h2><button type="button" onClick={() => open('accounts')}>当前可用现金</button></h2>
        <Privacy {...{ privateMode, onPrivacyChange }} />
        {assetNote && <small>{assetNote}</small>}
      </div>
      <button type="button" className="v5-hero" aria-label={'查看账户，本人当前可用现金 ' + money(accounts?.cash_balance)} onClick={() => open('accounts')}>
        {!accounts && !accountError ? <small role="status">读取资产中…</small> :
          <HeroAmount value={accounts?.cash_balance} currency={view.currency} privateMode={privateMode} />}
      </button>
      <div className="v5-assets">
        {['liabilities', 'net_assets'].map((key, index) =>
          <button key={key} type="button" onClick={() => open('accounts')}>
            <span>{index ? '本人净资产' : '当前欠款'}</span><b>{money(assets?.[key])}</b>
          </button>)}
      </div>
    </div>
    <div className="v5-panel v5-cash">
      <h2><button type="button" aria-haspopup="dialog" onClick={() => setDetails(true)}>本月个人结余<span>查看明细<Icon name="next" /></span></button></h2>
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
          <button type="button" key={basis} data-flow={basis} onClick={() => drill({ basis })}>
            <span><i className={'v5-coin v5-' + basis}><Icon name={basis} /></i>{label}</span><b>{money(view.totals[basis])}</b>
          </button>)}
      </div>
    </div>
    {details && <FlowDetails {...{ view, money, privateMode, drill }} close={() => setDetails(false)} />}
  </section>;
}

function dailyExpenses(view, length, label) {
  const amounts = Array(length).fill(0);
  for (const row of view.monthly_report.by_day) {
    const index = Number(row.date.slice(-2)) - 1;
    if (index < length) amounts[index] = row.expense;
  }
  return { amounts, month: view.month, label };
}

function Trend({ view, comparison, earlier, privateMode, money, drill }) {
  const [chartType, setChartType] = useState('curve');
  const { elapsed, days } = period(view.month);
  const rows = view.monthly_report.by_day;
  const cutoff = Math.max(elapsed, ...rows.map(row => +row.date.slice(-2)));
  const empty = !rows.some(row => row.counts.expense > 0);
  const priorLabel = elapsed === days ? '上月' : '上月同期';
  const previous = comparison?.previous_totals.expense;
  const comparable = earlier && previous != null && !empty &&
    (comparison.totals?.expense ?? view.totals.expense) === view.totals.expense;
  const series = [dailyExpenses(view, cutoff, '支出')];
  if (comparable) {
    const priorEnd = comparison.previous_period?.end;
    series.push(dailyExpenses(earlier, Number(priorEnd?.slice(-2)) || cutoff, priorLabel));
  }
  const chartSeries = series.map((line, index) => ({
    id: index ? 'prior' : 'current',
    label: line.label,
    month: line.month,
    values: line.amounts,
  }));
  const size = Math.max(...chartSeries.map(line => line.values.length));
  return <section aria-label="每日支出趋势">
    <div className="v5-line">
      <h2>每日支出趋势</h2>
      <div className="v5-trend-actions">
        <ChartTypeToggle value={chartType} onChange={setChartType} />
        <button type="button" className="v5-trend-link" onClick={() => drill({ basis: 'expense' })}>支出流水<Icon name="next" /></button>
      </div>
    </div>
    <div className="v5-legend" data-chart={chartType}>
      <span><i className="v5-solid" />本月支出<b>{money(view.totals.expense)}</b></span>
      {!privateMode && comparable && <span><i />{priorLabel}<b>{money(previous)}</b></span>}
    </div>
    {privateMode || empty ? <p className="v5-empty">
      <Icon name={privateMode ? 'hidden' : 'chart'} />
      {privateMode ? '金额已隐藏' : '本月暂无支出记录'}
    </p> : <TrendChart flow="expense" chartType={chartType} series={chartSeries}
      size={size} money={money} peakMode="all" animationKey={view.month + ':' + chartType}
      className="v5-plot" chartClassName="v5-chart"
      ariaLabel="每日支出，左右键查看日期，回车查看支出流水，Tab 选择明细"
      onOpen={(line, dayIdx) => drill({ basis: 'expense', day: line.month + '-' + pad(dayIdx + 1) }, line.month)} />}
  </section>;
}

function Categories({ view, money, privateMode, drill }) {
  const [basis, setBasis] = useState('expense');
  const [expanded, setExpanded] = useState(false);
  const expense = basis === 'expense';
  const source = expense ? (view.monthly_report?.by_category || view.by_category) : view.monthly_report?.by_income_category;
  const rows = Object.entries(source || {}).sort(([a, first], [b, second]) =>
    privateMode ? a.localeCompare(b, 'zh-CN') : Math.abs(second) - Math.abs(first));
  const max = Math.max(0, ...rows.map(([, value]) => Math.abs(value))) || 1;
  const hasNegative = rows.some(([, value]) => value < 0);
  const count = '共 ' + rows.length + ' 类';
  return <section aria-label={expense ? '支出分类' : '收入分类'}>
    <div className="v5-line">
      <h2>本月分类</h2>
      <div className="v5-cat-actions">
        <div className="v5-cat-tabs" role="group" aria-label="分类收支切换">
          {[['expense', '支出'], ['income', '收入']].map(([key, label]) => (
            <button type="button" key={key} aria-label={label + '分类'}
              aria-pressed={basis === key}
              onClick={() => { setBasis(key); setExpanded(false); }}>
              {label}
            </button>
          ))}
        </div>
        {rows.length > 8 ? <button type="button" className="v5-trend-link" aria-expanded={expanded} onClick={() => setExpanded(!expanded)}>
          {expanded ? '收起' : '展开'} · {count}
        </button> : <span>{count}</span>}
      </div>
    </div>
    {!privateMode && hasNegative && <p className="v5-cat-note">含负数项，条形按绝对值比例展示。</p>}
    {!rows.length ? <p className="v5-empty"><Icon name="budget" />本月暂无{expense ? '支出' : '收入'}分类</p> :
      <ul className="v5-bars" key={basis}>{rows.slice(0, expanded ? rows.length : 8).map(([category, amount], idx) =>
        <li key={category}>
          <button type="button"
            aria-label={expense ? undefined : '查看' + category + '收入构成流水'}
            onClick={() => drill(expense ? { category, basis: 'expense' } : { income_group: category, basis: 'income' })}>
            <span><CategoryIcon category={category} />{category}</span>
            <HorizontalBar value={amount} max={max} color={categoryColor(category)}
              hidden={privateMode} index={idx} />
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
      <strong>本月可用预算<Icon name="next" /></strong>
      <b>{total ? money(total.remaining) : '—'}</b>
      <span>{total ? '总预算 ' + money(total.limit) : '设置总预算'}</span>
    </span>
    <span className="v5-meters">
      <span>预算已用<HorizontalBar value={used} max={100} tone="used" hidden={privateMode} index={0} />
        <b>{privateMode ? '•••' : used == null ? '—' : used + '%'}</b></span>
      <span>时间进度<HorizontalBar value={Number(time)} max={100} tone="elapsed" index={1} /><b>{time}%</b></span>
      <small>{!elapsed ? '本月尚未开始' : days === elapsed ? '本月已结束' : '本月还剩 ' + (days - elapsed) + ' 天'}</small>
    </span>
  </button>;
}

function Pending({ view, open }) {
  const unknown = view.assets?.personal_unknown_openings?.length;
  return <button type="button" className="v5-pending" onClick={() => open('accounts')}>
    <strong><Icon name="reconcile" />余额核对<Icon name="next" /></strong>
    <span>{unknown ? unknown + ' 户期初未确认' : '查看账面、确认余额及同日差额'}</span>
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
  const overview = useRef(null);
  useEffect(() => {
    if (!overview.current || !window.IntersectionObserver) return;
    const observer = new IntersectionObserver(entries => {
      for (const { isIntersecting, target } of entries) {
        if (!isIntersecting) continue;
        target.classList.add('v5-enter');
        observer.unobserve(target);
      }
    });
    for (const section of overview.current.querySelectorAll('.v5-analysis > section, .v5-months')) {
      if (section.getBoundingClientRect().top >= window.innerHeight) observer.observe(section);
    }
    return () => observer.disconnect();
  }, [view]);
  useEffect(() => {
    if (view?.months) shell.setKnownMonths?.(view.months);
  }, [view, shell.setKnownMonths]);
  function retry() {
    const refresh = onRefresh || shell.onRefresh;
    if (supplied && refresh) refresh();
    else retryLoad();
  }
  if (error) return <p className="v5-status" role="alert">无法读取本月账本。<button type="button" onClick={retry}>重新载入</button></p>;
  if (!view) return <Loading>正在载入账本…</Loading>;
  const props = {
    ...state, privateMode, onPrivacyChange,
    open: page => navigate(page, { month: view.month }),
    drill: (filters, month = view.month) => navigate('entries', { month, filters }),
    money: value => privateMode ? '••••' : formatAmount(value, view.currency),
  };
  return <div className="v5-overview" ref={overview} key={view.month}>
    {(accountError || compareError) && <p className="v5-status" role="alert">
      {accountError && '当前资产负债读取失败。'}{compareError && '同期对比不可用。'}
      <button type="button" onClick={retry}>重新载入</button>
    </p>}
    <Summary {...props} />
    <FundsOverview {...props} />
    <div className="v5-tools"><Budget {...props} /><Pending {...props} /></div>
    <section className="v5-month-analysis" aria-label="本月分析">
      <div className="v5-section-head">
        <h2>本月分析</h2>
        <small>{view.month.slice(0, 4)} 年 {Number(view.month.slice(-2))} 月</small>
      </div>
      <div className="v5-analysis"><Trend {...props} /><Categories {...props} /></div>
    </section>
    <div className={privateMode ? 'ls-stats ls-private' : 'ls-stats'}>
      <MonthTrendSection data={view} money={props.money} hidden={privateMode} drill={props.drill} refresh={retry}
        onSelectMonth={target => { if (target !== view.month) navigate('overview', { month: target }); }} />
    </div>
  </div>;
}
