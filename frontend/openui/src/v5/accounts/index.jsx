import React, { useEffect, useState } from 'react';
import * as api from '../../workbench-api.mjs';
import { money } from '../../workbench-panels.jsx';
import { AccountBalances } from './balances.jsx';
import { BudgetEditor, BudgetProgress } from './budget.jsx';
import { Icon } from './icons.jsx';
import './accounts.css';

export function Accounts(props) {
  return <FinancePage key={props.month} {...props} accounts />;
}

export function Budget(props) {
  return <FinancePage key={props.month} {...props} />;
}

function FinancePage({ accounts, month, filters, navigate, privateMode, hidePrivacyToggle = false,
  onPrivacyChange, refreshKey, onChanged, onMonthChange }) {
  const [reload, setReload] = useState(0);
  const [view, setView] = useState({});
  const [edit, setEdit] = useState(null);
  const [status, setStatus] = useState('');
  const retry = () => setReload(value => value + 1);
  const current = view.reload === reload && view.refreshKey === refreshKey;
  const data = current && view.data;
  // An incoming account ID locates a row in the full book, never filters the snapshot.
  const accountId = typeof filters?.account === 'string' ? filters.account : '';

  useEffect(() => {
    const controller = new AbortController();
    const { signal } = controller;
    const update = result => {
      if (!signal.aborted) setView({ ...result, reload, refreshKey });
    };
    async function load() {
      const data = await api.workbench(new URLSearchParams({ month }), signal);
      const incomplete = accounts
        ? !Array.isArray(data.accounts) || !Array.isArray(data.account_balance_groups)
        : !Array.isArray(data.budgets) || data.totals?.expense == null;
      if (data.month !== month || incomplete || !Array.isArray(data.months) || !data.options) {
        throw new Error('账本数据不完整，请重新载入。');
      }
      update({ data });
      if (!accounts || signal.aborted) return;
      // The version-checked projection may be unavailable on an older service.
      try {
        const assets = await api.projection('accounts', data, signal);
        update({ data, assets });
      } catch (assetError) {
        update({ data, assetError });
      }
    }
    load().catch(error => update({ error }));
    return () => controller.abort();
  }, [accounts, month, refreshKey, reload]);

  function saved(receipt) {
    setEdit(null);
    const history = receipt.history?.state;
    setStatus((receipt.replayed ? '已核实原操作，预算没有重复保存。' : '预算已保存。') +
      (history === 'pending' ? '本地快照待重试，无需再次保存。' : history === 'queued' ? '本地快照已排队。' : ''));
    if (receipt.budget.month && receipt.budget.month !== month) onMonthChange(receipt.budget.month);
    if (onChanged) onChanged(receipt);
    else retry();
  }

  function openEditor(row) {
    setStatus('');
    setEdit({ row });
  }

  const amountText = value => privateMode ? '••••••' : money(value, data.currency);
  const controls = {
    data, privateMode, navigate,
    amount: value => <span className="fa-money">{amountText(value)}</span>,
    privacy: !hidePrivacyToggle && <button className="fa-eye" type="button" aria-label={privateMode ? '显示金额' : '隐藏金额'}
      onClick={() => onPrivacyChange(!privateMode)}><Icon name={privateMode ? 'hidden' : 'eye'} /></button>,
    editor: !privateMode && <button className="fa-action" type="button" onClick={() => openEditor()}>
      <Icon name="plus" />设置预算
    </button>,
  };

  return <div className="v5-finance">
    {status && <p role="status" className="fa-status">{status}</p>}
    {current && view.error ? <p className="fa-error" role="alert">
      {privateMode ? '无法读取本地账本。' : view.error.message}
      <button type="button" onClick={retry}>重新载入</button>
    </p> : !data ? <p role="status">正在读取{accounts ? '账户' : '预算'}…</p>
      : accounts ? <AccountBalances key={accountId} accountId={accountId} {...controls}
          assets={view.assets} assetError={view.assetError} retry={retry} />
      : <BudgetProgress {...controls} amountText={amountText} edit={openEditor} />}
    {edit && <BudgetEditor data={data} row={edit.row} privateMode={privateMode}
      cancel={() => setEdit(null)} saved={saved} refresh={() => { setEdit(null); retry(); }} />}
  </div>;
}
