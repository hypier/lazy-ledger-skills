// Only mounted by the entries tests, to exercise the public shell contract in isolation.
import React, { useState } from 'react';
import { createRoot } from 'react-dom/client';
import { Entries, RecordDialog } from '../index.jsx';

function Host() {
  const [route, setRoute] = useState(window.initialRoute || { page: 'entries', month: '2026-11', filters: {} });
  const [privateMode, onPrivacyChange] = useState(false);
  const [open, setOpen] = useState(false);
  const [refreshKey, setRefresh] = useState(0);
  function navigate(page, { month = route.month, filters = {} } = {}) {
    const singleMonth = month === 'all' || route.singleMonth === undefined ? route.singleMonth : month;
    setRoute({ page, month, filters, singleMonth });
  }
  const props = {
    ...route, privateMode, navigate, refreshKey, onPrivacyChange, previewSplits: window.previewSplits,
    onRecord: () => setOpen(true),
    onChanged: receipt => { window.receipts.push(receipt); setRefresh(value => value + 1); },
  };
  const renderSummary = window.inspectSummary ? (view, loading) =>
    <output aria-label="汇总" aria-busy={loading}>
      {view && [view.month, view.revision, view.coverage?.total, view.transactions.total, view.transactions.page].join('/')}
    </output> : undefined;
  window.drill = (month, filters) => navigate('entries', { month, filters });
  return <main className="ll-v5">
    <div className="test-head">
      <h1>{{ entries: '流水明细', accounts: '账户', overview: '总览' }[route.page]}</h1>
      <button onClick={() => navigate('overview')}>总览</button>
      <button onClick={() => onPrivacyChange(!privateMode)}>隐私</button>
      <span>{route.month}</span>
      <button onClick={props.onRecord}>记一笔</button>
    </div>
    {route.page === 'accounts' && <button onClick={() => navigate('entries', { month: 'all', filters: route.filters })}>账户流水</button>}
    {route.page === 'entries' && <Entries {...props} renderSummary={renderSummary} />}
    <RecordDialog {...props} open={open} onClose={() => setOpen(false)} />
  </main>;
}

window.receipts = [];
createRoot(document.getElementById('ledger-workbench')).render(<Host />);
