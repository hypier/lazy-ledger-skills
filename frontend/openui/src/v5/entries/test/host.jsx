// Only mounted by entries.test.mjs, to exercise the public shell contract in isolation.
import React, { useState } from 'react';
import { createRoot } from 'react-dom/client';
import { Entries, RecordDialog } from '../index.jsx';

function Host() {
  const [route, setRoute] = useState({ page: 'entries', month: '2026-11', filters: {} });
  const [privateMode, onPrivacyChange] = useState(false);
  const [open, setOpen] = useState(false);
  const [refreshKey, setRefresh] = useState(0);
  function navigate(page, { month = route.month, filters = {} } = {}) {
    setRoute({ page, month, filters });
  }
  const props = {
    ...route, privateMode, navigate, refreshKey, onPrivacyChange,
    onRecord: () => setOpen(true),
    onChanged: receipt => { window.receipts.push(receipt); setRefresh(value => value + 1); },
  };
  window.drill = (month, filters) => navigate('entries', { month, filters });
  return <main className="ll-v5">
    <div className="test-head">
      <h1>{route.page === 'entries' ? '流水明细' : '总览'}</h1>
      <button onClick={() => navigate('overview')}>总览</button>
      <button onClick={() => onPrivacyChange(!privateMode)}>隐私</button>
      <span>{route.month}</span>
      <button onClick={props.onRecord}>记一笔</button>
    </div>
    {route.page === 'entries' && <Entries {...props} />}
    <RecordDialog {...props} open={open} onClose={() => setOpen(false)} />
  </main>;
}

window.receipts = [];
createRoot(document.getElementById('ledger-workbench')).render(<Host />);
