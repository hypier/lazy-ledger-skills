import React, { useEffect, useState } from 'react';
import * as api from '../../workbench-api.mjs';
import { money } from '../../workbench-panels.jsx';
import { AccountBalances } from './balances.jsx';
import { BudgetEditor, BudgetProgress } from './budget.jsx';
import { Icon } from './icons.jsx';
import { FundsPanel } from './funds.jsx';
import { FundsEditor } from './funds-editor.jsx';
import './accounts.css';

export { FundsOverview } from './funds.jsx';

export function Accounts(props) {
  return <FinancePage key={props.month} {...props} accounts />;
}

export function Budget(props) {
  return <FinancePage key={props.month} {...props} />;
}

export function WorkFunds(props) {
  return <FinancePage key={props.month} {...props} funds />;
}

function FinancePage({ accounts, funds, month, filters, navigate, privateMode, hidePrivacyToggle = false,
  onPrivacyChange, refreshKey, onChanged, onMonthChange, onFundsPreview, onFundsCommit }) {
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
      const incomplete = accounts || funds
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
  }, [accounts, funds, month, refreshKey, reload]);

  function saved(receipt, outgoingDate) {
    setEdit(null);
    const history = receipt.history?.state;
    const message = edit.funds ? (accounts ? '账户用途已更新。' : '核销已保存。') : '预算已保存。';
    const replay = edit.funds ? '已核实原操作，没有重复保存。' : '已核实原操作，预算没有重复保存。';
    const period = outgoingDate?.slice(0, 7);
    setStatus(<>{receipt.replayed ? replay : message}
      {history === 'pending' ? '本地快照待重试，无需再次保存。' : history === 'queued' ? '本地快照已排队。' : ''}
      {period && period !== month && <button type="button" onClick={() => navigate('work_funds', { month: period })}>
        查看 {period} 的核销记录<Icon name="arrow" />
      </button>}
    </>);
    if (receipt.budget?.month && receipt.budget.month !== month) onMonthChange(receipt.budget.month);
    if (onChanged) onChanged(receipt);
    else retry();
  }

  function openEditor(row) {
    setStatus('');
    setEdit({ row });
  }

  const editFunds = !privateMode && data?.work_funds && onFundsPreview && onFundsCommit && (row => {
    setStatus('');
    setEdit({ funds: true, row, data });
  });
  const amountText = value => privateMode ? '••••••' : money(value, data.currency);
  const dialog = {
    data, row: edit?.row, privateMode, saved,
    cancel: () => setEdit(null), refresh: () => { setEdit(null); retry(); },
  };
  const controls = {
    data, privateMode, navigate,
    amount: value => {
      const text = amountText(value);
      return <span className="fa-money" style={funds ? { '--wf-chars': text.length } : undefined}>{text}</span>;
    },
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
    </p> : !data ? <p role="status">正在读取{accounts ? '账户' : funds ? '工作资金' : '预算'}…</p>
      : funds ? <FundsPanel {...controls} settle={editFunds} />
      : accounts ? <AccountBalances key={accountId} accountId={accountId} {...controls}
          assets={view.assets} assetError={view.assetError} retry={retry} editRole={editFunds} />
      : <BudgetProgress {...controls} amountText={amountText} edit={openEditor} />}
    {edit?.funds ? <FundsEditor {...dialog} initial={edit.data} preview={onFundsPreview} commit={onFundsCommit} />
      : edit && <BudgetEditor {...dialog} />}
  </div>;
}
