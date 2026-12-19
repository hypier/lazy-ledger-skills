import React, { useContext, useEffect, useMemo, useRef, useState } from 'react';
import { createRoot } from 'react-dom/client';
import * as api from './workbench-api.mjs';
import { MonthlyDashboard } from './workbench-monthly.jsx';
import { MonthCheck, TemporaryGroup, AssetSummary, Comparisons, LocalAnalysis } from './workbench-insights.jsx';
import {
  WorkbenchContext, Balances, Budgets, ImportCoverage, MemberIncome, ReviewQueue, Summary,
  TransactionPage, TransferSummary, TransactionEditor, BudgetEditor, WorkSummary, Checkup,
  money, PendingEditor, PendingEntries, RecentRows, Tasks, Confirmation,
} from './workbench-panels.jsx';

const tabs = [
  ['overview', '总览', '总览'],
  ['transactions', '流水', '流水明细'],
  ['accounts', '账户', '资金账户'],
  ['reports', '统计', '月度报表'],
  ['reconcile', '体检', '账目体检与核对'],
];
const legacyTabs = { ledger: 'transactions', charts: 'reports', bill: 'reports', book: 'accounts', statistics: 'reports', checkup: 'reconcile' };
const listFilters = { id: '', account: '', account_scope: '', category: '', type: '', source: '', method: '', query: '', basis: '', income_group: '', member: '', day: '' };

function currentTab() {
  const hash = window.location.hash.slice(1);
  return tabs.find(([key]) => key === (legacyTabs[hash] || hash))?.[0] || 'overview';
}

function Page({ tab, data }) {
  const snapshot = data.month + ':' + data.write_token;
  switch (tab) {
    case 'overview':
      return <div className="wb-overview">
        <Summary /><AssetSummary compact /><RecentRows /><Tasks />
        <MemberIncome /><TransferSummary /><WorkSummary />
      </div>;
    case 'transactions':
      return <TransactionPage />;
    case 'accounts':
      return <div className="wb-stack"><AssetSummary /><Balances /><Budgets /></div>;
    case 'reports':
      return <div className="wb-stack">
        <MonthlyDashboard />
        <Comparisons /><MonthCheck />
        <div className="wb-overview"><MemberIncome /><Budgets /></div>
        <LocalAnalysis key={snapshot} />
      </div>;
    case 'reconcile':
      return <div className="wb-stack">
        <Checkup key={snapshot} /><TemporaryGroup /><MonthCheck /><ReviewQueue /><ImportCoverage />
      </div>;
  }
}

function Workbench() {
  const { data, loading, error, month, chooseMonth, tab, navigate, edit, setEditor, refresh, status, undo, currentRows } = useContext(WorkbenchContext);
  const active = tabs.findIndex(([key]) => key === tab);
  const reportPage = tab === 'reports';
  const selectedMonth = month || data?.month || 'all';
  const matches = data?.month === selectedMonth && (tab !== 'overview' || currentRows);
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
      <div className="wb-page-title"><h1>{tabs[active][2]}</h1>{data && <span>{data.coverage.last ? '流水截至 ' + data.coverage.last : '暂无流水'} <button type="button" aria-label="刷新账本" className="wb-refresh" onClick={refresh} disabled={loading}>↻</button></span>}</div>
      {loading && <p className="wb-status" role="status">正在载入账本…</p>}
      {status && <p className="wb-status wb-success" role="status">{status}
        {undo && <button type="button" className="wb-link" disabled={loading || !!error || !data.write_token || data.revision < undo.revision}
          onClick={() => setEditor({ kind: 'undo', undo })}>撤销本次操作</button>}
      </p>}
      {error && <p className="wb-status wb-error" role="alert">{error} <button type="button" className="wb-link" onClick={refresh}>重新载入</button></p>}
      <PendingEntries />
      {data && matches && <Page tab={tab} data={data} />}
    </main>
    {edit?.kind === 'budget' ? <BudgetEditor key={edit.row?.id || 'budget'} />
      : edit?.kind === 'resume' ? <PendingEditor key={edit.operation_id} />
      : edit?.kind === 'delete' || edit?.kind === 'undo' ? <Confirmation />
      : edit && <TransactionEditor key={edit.row?.id || 'new'} />}
  </div>;
}

function receiptMessage(receipt, kind, currency) {
  if (kind === 'delete') return '流水已删除。';
  if (kind === 'undo') return '本次操作已撤销。';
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
  const [undo, setUndo] = useState(null);
  const loaded = useRef(null);
  const submitting = useRef(false);
  const showFilters = tab === 'transactions';
  // A monthly report must use the same month for charts, members, budgets and comparisons.
  const period = tab === 'reports' && month === 'all' ? data?.monthly_report.month || '' : month;

  const search = useMemo(() => {
    const params = new URLSearchParams({ page: String(showFilters ? pageNumber : 1) });
    if (period) params.set('month', period);
    if (transferAccount) params.set('transfer_account', transferAccount);
    if (showFilters) {
      for (const [key, value] of Object.entries(filters)) if (value) params.set(key, value);
    }
    return params.toString();
  }, [filters, period, pageNumber, transferAccount, showFilters]);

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
    let token;
    if (previous?.token && previous.period === period && previous.version === version && previous.transferAccount === transferAccount) {
      token = previous.token;
      params.set('rows_month', previous.resolvedMonth);
    }
    api.workbench(params, controller.signal, token)
      .then(result => {
        if (!controller.signal.aborted) {
          loaded.current = { token: result.write_token, resolvedMonth: result.month, period, version, transferAccount, search };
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
  }, [search, version, period, transferAccount]);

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

  async function submit(payload) {
    if (submitting.current) return;
    submitting.current = true;
    try {
      const receipt = await api.write(edit, payload);
      setEditor(null);
      const message = receiptMessage(receipt, edit.kind, data.currency);
      const history = receipt.history?.state;
      setUndo(receipt.operation_id && Number.isInteger(receipt.revision) && !['undo', 'budget'].includes(edit.kind)
        ? { operation_id: receipt.operation_id, revision: receipt.revision, message,
            rows: receipt.added || (edit.row ? [edit.row] : []) }
        : null);
      setStatus(message + (history === 'pending' ? ' 本地快照待重试，无需再次记账。' : history === 'queued' ? ' 本地快照已排队。' : ''));
      if (edit.kind === 'new' || (edit.kind === 'resume' && receipt.count)) {
        resetFilters();
        const months = [...new Set(receipt.added.map(row => row.occurred_at.slice(0, 7)))];
        chooseMonth(months.length > 1 ? 'all' : months[0]);
        navigate('transactions');
      }
      refresh();
    } catch (err) {
      if (err.code === 'stale_revision') refresh();
      throw err;
    } finally {
      submitting.current = false;
    }
  }

  const context = { data, loading, error, tab, month: period, navigate, chooseMonth, filters: { ...filters, query: keywordDraft }, chooseFilter, drilldown, resetFilters, setPage, setTransferAccount, reportDimension, setReportDimension,
    edit, setEditor, status, refresh, submit, undo, currentRows: loaded.current?.search === search && keywordDraft === filters.query };
  return <WorkbenchContext.Provider value={context}>
    <Workbench />
  </WorkbenchContext.Provider>;
}

const root = document.getElementById('ledger-workbench');
if (root) createRoot(root).render(<App />);
