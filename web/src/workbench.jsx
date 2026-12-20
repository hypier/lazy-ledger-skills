import React, { useEffect, useState } from 'react';
import { createRoot } from 'react-dom/client';
import { workbench } from './workbench-api.mjs';
import { Shell, Overview, useShellRoute } from './v5/shell/index.jsx';
import { Entries } from './v5/entries/index.jsx';
import { EntryDialog } from './v5/entries/editor.jsx';
import { Accounts, Budget, WorkFunds } from './v5/accounts/index.jsx';
import { Stats, Monthly } from './v5/stats/index.jsx';
import { More, Checkup, Review } from './v5/more/index.jsx';
import { AllMonths } from './workbench-panels.jsx';
import { Loading } from './v5/loading.jsx';
import mark from './v5/shell/ledger.svg';
import './workbench.css';

const screens = {
  overview: Overview, entries: Entries, accounts: Accounts, budget: Budget, work_funds: WorkFunds,
  stats: Stats, monthly: Monthly, more: More, checkup: Checkup, review: Review,
};

function Workbench({ book, error, refresh, refreshKey }) {
  // Changing the service's default month after a write must not reset browser history.
  const [initialMonth] = useState(book.month);
  const route = useShellRoute(initialMonth);
  const { page, month, navigate } = route;
  const [privateMode, onPrivacyChange] = useState(false);
  const [edit, setEdit] = useState(null);
  const [lastDelete, rememberDelete] = useState('');
  function open(action, row, data = book, target) {
    setEdit({ action, row, data, target });
  }
  function saved(receipt) {
    if (edit.action === 'edit' && receipt.action === 'delete') rememberDelete(receipt.op_id);
    refresh();
  }
  // Only the initial, unfiltered overview may reuse the startup response.
  const [firstVisit, setFirstVisit] = useState(true);
  useEffect(() => {
    if (page !== 'overview' || month !== initialMonth) setFirstVisit(false);
  }, [page, month, initialMonth]);

  const Page = screens[page];
  const common = {
    ...route, privateMode, onPrivacyChange, refreshKey, onChanged: refresh,
    onRecord: () => open('record'), open, lastDelete,
  };
  return <Shell {...common} months={book.months} onRefresh={refresh}
    data={firstVisit && !refreshKey ? book : undefined}>
    {error && <p className="v5-status" role="alert">账本数据未更新。
      <button type="button" onClick={refresh}>重新载入</button></p>}
    <Page {...common} hidePrivacyToggle latestMonth={book.months[0]}
      renderSummary={month === 'all' ? (view, loading) =>
        <AllMonths {...common} view={view} loading={loading} onRefresh={refresh} /> : undefined} />
    {edit && <EntryDialog {...{ edit, month, privateMode }} loadedRevision={error ? null : book.revision} onChanged={saved} onClose={() => setEdit(null)} />}
  </Shell>;
}

function App() {
  const [view, setView] = useState(null);
  const [error, setError] = useState(false);
  const [refreshKey, setRefreshKey] = useState(0);
  const refresh = () => setRefreshKey(value => value + 1);
  // Re-read the month list and pending items without remounting the route or dialogs.
  useEffect(() => {
    const controller = new AbortController();
    setError(false);
    workbench(new URLSearchParams(refreshKey ? { screen: 'refresh' } : {}), controller.signal).then(result => {
      if (!result.month || !Array.isArray(result.months) || !result.totals || result.rows_only) throw new Error();
      if (!controller.signal.aborted) setView(result);
    }).catch(() => { if (!controller.signal.aborted) setError(true); });
    return () => controller.abort();
  }, [refreshKey]);
  if (view) return <Workbench book={view} {...{ error, refresh, refreshKey }} />;
  return <div className="ll-v5"><main className="v5-wrap">
    {error ? <p className="v5-status" role="alert">无法读取本地账本。
      <button type="button" onClick={refresh}>重新载入</button></p>
      : <Loading>正在载入账本…</Loading>}
  </main></div>;
}

const root = document.getElementById('ledger-workbench');
if (root) {
  const icon = document.createElement('link');
  icon.rel = 'icon';
  icon.href = mark;
  document.head.append(icon);
  createRoot(root).render(<App />);
}
