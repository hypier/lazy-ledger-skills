import React, { useContext, useEffect, useMemo, useRef, useState } from 'react';
import { createRoot } from 'react-dom/client';
import { createLibrary, defineComponent, Renderer } from '@openuidev/react-lang';
import { z } from 'zod/v4';
import layout from './workbench.openui';
import { MonthlyDashboard } from './workbench-monthly.jsx';
import { MonthCheck, TemporaryGroup } from './workbench-insights.jsx';
import {
  WorkbenchContext, AccountPage, Balances, Budgets, CategoryReport, ImportCoverage,
  MemberIncome, MonthlyReport, MonthlyBill, Overview, ReconcilePage, Reports, ReviewQueue, Summary,
  TransactionPage, TransferReport, TransferSummary, TransactionEditor, BudgetEditor, WorkSummary,
  money, PendingEditor, PendingEntries,
} from './workbench-panels.jsx';

const tabs = [
  ['overview', '总览', '总览'],
  ['transactions', '流水', '流水明细'],
  ['reports', '月度报表', '月度报表'],
  ['accounts', '账户', '资金账户'],
  ['reconcile', '对账', '账单与核对'],
];
const legacyTabs = { ledger: 'transactions', charts: 'reports', bill: 'reports', book: 'accounts' };
const listFilters = { id: '', account: '', account_scope: '', category: '', type: '', source: '', method: '', query: '', basis: '', income_group: '', member: '', day: '' };

function currentTab() {
  const hash = window.location.hash.slice(1);
  return legacyTabs[hash] || tabs.find(([key]) => key === hash)?.[0] || 'overview';
}

function Workbench({ pages, renderNode }) {
  const { data, loading, error, month, chooseMonth, tab, navigate, edit, setEditor, refresh, status } = useContext(WorkbenchContext);
  const active = tabs.findIndex(([key]) => key === tab);
  const reportPage = tab === 'reports';
  const currentMonth = month || data?.month || 'all';
  const selectedMonth = reportPage && currentMonth === 'all' ? data?.monthly_report?.month || 'all' : currentMonth;
  const reportMatches = !reportPage || data?.monthly_report?.month === selectedMonth;
  const monthOptions = [...new Set([...(data?.months || []), selectedMonth])].filter(value => value !== 'all');
  return <div className="wb-shell">
    <header className="wb-header">
      <div className="wb-toolbar">
        <a className="wb-brand" href="#overview" onClick={event => { event.preventDefault(); navigate('overview'); }}>
          <span className="wb-brand-mark" aria-hidden="true">¥</span><span>懒人记账</span>
        </a>
        <label className="wb-month">月份<select aria-label="月份" value={selectedMonth} onChange={e => chooseMonth(e.target.value)} disabled={!data}>
          {(!reportPage || !data) && <option value="all">全部月份</option>}
          {monthOptions.map(value => <option key={value} value={value}>{value}</option>)}
        </select></label>
        <button className="wb-primary" type="button" onClick={() => setEditor({ kind: 'new' })} disabled={!data}><span aria-hidden="true">＋ </span><span>记一笔</span></button>
      </div>
      <nav className="wb-nav" aria-label="账本导航">
        {tabs.map(([key, label]) => <button key={key} type="button" aria-current={tab === key ? 'page' : undefined} onClick={() => navigate(key)}>{label}</button>)}
      </nav>
    </header>
    <main className="wb-main">
      <div className="wb-page-title"><h1>{tabs[active][2]}</h1>{data?.coverage.last && <span>流水截至 {data.coverage.last} <button type="button" aria-label="刷新账本" className="wb-refresh" onClick={refresh} disabled={loading}>↻</button></span>}</div>
      {loading && <p className="wb-status" role="status">正在载入账本…</p>}
      {status && <p className="wb-status wb-success" role="status">{status}</p>}
      {error && <p className="wb-status wb-error" role="alert">{error} <button type="button" className="wb-link" onClick={refresh}>重新载入</button></p>}
      <PendingEntries />
      {data && reportMatches && renderNode(pages[active])}
    </main>
    {edit?.kind === 'budget' ? <BudgetEditor key={edit.row?.id || 'budget'} />
      : edit?.kind === 'resume' ? <PendingEditor key={edit.operation_id} />
      : edit && <TransactionEditor key={edit.row?.id || 'new'} />}
  </div>;
}

let components;
const child = z.lazy(() => z.union(components.slice(1).map(component => component.ref)));

function page(name, Component) {
  return defineComponent({
    name, description: name, props: z.object({ children: z.array(child) }),
    component: ({ props, renderNode }) => <Component>{renderNode(props.children)}</Component>,
  });
}

function section(name, Component) {
  return defineComponent({ name, description: name, props: z.object({}), component: Component });
}

components = [
    defineComponent({ name: 'Workbench', description: 'Fixed ledger navigation', props: z.object({ pages: z.array(child).length(5) }), component: ({ props, renderNode }) => <Workbench pages={props.pages} renderNode={renderNode} /> }),
    page('Overview', Overview), section('TransactionPage', TransactionPage), page('Reports', Reports),
    page('AccountPage', AccountPage), page('ReconcilePage', ReconcilePage),
    section('Summary', Summary), section('MemberIncome', MemberIncome), section('TransferSummary', TransferSummary),
    defineComponent({
      name: 'MonthlyDashboard', description: 'Monthly report dimensions',
      props: z.object({ categoryDetails: z.array(child), typeDetails: z.array(child), periodDetails: z.array(child) }),
      component: ({ props, renderNode }) => <MonthlyDashboard categoryDetails={renderNode(props.categoryDetails)}
        typeDetails={renderNode(props.typeDetails)} periodDetails={renderNode(props.periodDetails)} />,
    }),
    section('MonthlyReport', MonthlyReport), section('MonthlyBill', MonthlyBill), defineComponent({ name: 'CategoryReport', description: 'Income or expense categories', props: z.object({ kind: z.enum(['income', 'expense']) }), component: ({ props }) => <CategoryReport kind={props.kind} /> }),
    section('TransferReport', TransferReport), section('Balances', Balances), section('Budgets', Budgets),
    section('ImportCoverage', ImportCoverage), section('ReviewQueue', ReviewQueue), section('WorkSummary', WorkSummary),
    section('MonthCheck', MonthCheck), section('TemporaryGroup', TemporaryGroup),
];
const library = createLibrary({ root: 'Workbench', components });

async function api(path, options) {
  const response = await fetch(path, options);
  const payload = await response.json();
  if (response.ok) return payload;
  let message = payload.error || '操作失败，请重试。';
  if (payload.error === 'stale_revision') message = '账本已更新，请重新核对后保存。';
  if (payload.error === 'likely_duplicate') message = '发现相似流水，本次尚未保存。';
  if (payload.error === 'Cannot analyze a future month') message = '请选择本月或已结束的月份。';
  if (message.startsWith('Multiple amounts found')) message = '有多个金额，请用逗号分开每笔交易。';
  throw Object.assign(new Error(message), { code: payload.error, candidates: payload.candidates });
}

function receiptMessage(receipt, kind, currency) {
  if (kind === 'budget') return '预算已保存。';
  if (kind === 'edit') return '流水已更新。';
  if (receipt.replayed) return '已核实原记录，没有重复保存。';
  let message = receipt.count ? (kind === 'resume' ? '已补记 ' : '已保存 ') + receipt.count + ' 笔流水。' : '';
  if (receipt.skipped_lines?.length) message += '已跳过 ' + receipt.skipped_lines.length + ' 笔待补项目。';
  if (receipt.count && receipt.batch_totals) {
    const parts = [['expense', '支出'], ['income', '收入']].filter(([key]) => receipt.batch_totals[key] > 0)
      .map(([key, label]) => label + ' ' + money(receipt.batch_totals[key], currency));
    if (parts.length) message += '本批累计' + parts.join('，') + '。';
  }
  return message;
}

function App() {
  const [tab, setTab] = useState(currentTab);
  const [month, setMonth] = useState('');
  const [reportDimension, setReportDimension] = useState('date');
  const [filters, setFilters] = useState(listFilters);
  const [keywordDraft, setKeywordDraft] = useState('');
  const [transferAccount, setTransferAccount] = useState('');
  const [pageNumber, setPage] = useState(1);
  const [version, setVersion] = useState(0);
  const [data, setData] = useState(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [edit, setEditor] = useState(null);
  const [status, setStatus] = useState('');
  const loaded = useRef(null);

  const search = useMemo(() => {
    const params = new URLSearchParams({ page: String(pageNumber) });
    if (month) params.set('month', month);
    if (transferAccount) params.set('transfer_account', transferAccount);
    for (const [key, value] of Object.entries(filters)) if (value) params.set(key, value);
    return params.toString();
  }, [filters, month, pageNumber, transferAccount]);

  useEffect(() => {
    const listener = () => setTab(currentTab());
    window.addEventListener('hashchange', listener);
    return () => window.removeEventListener('hashchange', listener);
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    setLoading(true);
    setError('');
    const previous = loaded.current;
    const params = new URLSearchParams(search);
    const headers = {};
    if (previous?.token && previous.month === month && previous.version === version && previous.transferAccount === transferAccount) {
      headers['X-Ledger-Version'] = previous.token;
      params.set('rows_month', previous.resolvedMonth);
    }
    api('/api/workbench?' + params, { signal: controller.signal, headers })
      .then(result => {
        if (!controller.signal.aborted) {
          loaded.current = { token: result.write_token, resolvedMonth: result.month, month, version, transferAccount };
          setData(current => result.rows_only ? { ...current, transactions: result.transactions } : result);
          setLoading(false);
        }
      })
      .catch(err => {
        if (!controller.signal.aborted) {
          setError(err.message);
          setLoading(false);
        }
      });
    return () => controller.abort();
  }, [search, version, month, transferAccount]);

  useEffect(() => {
    if (keywordDraft === filters.query) return;
    const delay = setTimeout(() => {
      setFilters(previous => ({ ...previous, query: keywordDraft }));
      setPage(1);
    }, 275);
    return () => clearTimeout(delay);
  }, [keywordDraft, filters.query]);

  function refresh() {
    setVersion(v => v + 1);
  }

  function navigate(destination) {
    setTab(destination);
    if (window.location.hash !== '#' + destination) window.location.hash = destination;
    window.scrollTo(0, 0);
  }

  function chooseMonth(value) {
    setMonth(value);
    setPage(1);
    setFilters(previous => ({ ...previous, day: '' }));
  }

  function chooseFilter(key, value) {
    if (key === 'query') { setKeywordDraft(value); return; }
    setFilters(previous => ({ ...previous, ...(key === 'account' ? { account_scope: '' } : {}), [key]: value }));
    setPage(1);
  }

  function drilldown(detail = {}, nextMonth = '') {
    if (nextMonth) setMonth(nextMonth);
    setFilters({ ...listFilters, ...detail });
    setKeywordDraft(detail.query || '');
    setPage(1);
    navigate('transactions');
  }

  function resetFilters() {
    setFilters(listFilters);
    setKeywordDraft('');
    setPage(1);
  }

  async function submit(path, method, payload) {
    try {
      const receipt = await api(path, { method, headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload) });
      setEditor(null);
      const message = receiptMessage(receipt, edit.kind, data.currency);
      const history = receipt.history?.state;
      setStatus(message + (history === 'pending' ? ' 本地快照待重试，无需再次记账。' : history === 'queued' ? ' 本地快照已排队。' : ''));
      if (edit.kind === 'new' || (edit.kind === 'resume' && receipt.count)) {
        resetFilters();
        chooseMonth(receipt.months?.length > 1 ? 'all' : receipt.month?.key || payload.date?.slice(0, 7) || '');
        navigate('transactions');
      }
      refresh();
    } catch (err) {
      if (err.code === 'stale_revision') refresh();
      throw err;
    }
  }

  const context = { data, loading, error, tab, month, navigate, chooseMonth, filters: { ...filters, query: keywordDraft }, chooseFilter, drilldown, resetFilters, setPage, setTransferAccount, reportDimension, setReportDimension,
    edit, setEditor, status, refresh, submit, api };
  return <WorkbenchContext.Provider value={context}>
    <Renderer library={library} response={layout} isStreaming={false} publishObservability={false}
      onError={errors => { if (errors.length) setError('界面载入失败，请重新打开账本。'); }} />
  </WorkbenchContext.Provider>;
}

const root = document.getElementById('ledger-workbench');
if (root) createRoot(root).render(<App />);
