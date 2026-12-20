import React, { useEffect, useState } from 'react';
import * as api from '../../workbench-api.mjs';
import { money } from '../../workbench-panels.jsx';
import { Loading } from '../loading.jsx';
import { AccountBalances } from './balances.jsx';
import { BudgetProgress } from './budget.jsx';
import { Icon } from '../icons.jsx';
import { FundsPanel } from './funds.jsx';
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

function formatScopeKey(raw, accountMap) {
  try {
    const parsed = typeof raw === 'string' ? JSON.parse(raw) : raw;
    if (Array.isArray(parsed) && Array.isArray(parsed[1])) {
      const names = parsed[1].map(id => accountMap.get(id)?.name || id);
      return names.length > 1 ? names.join('、') + '（合核）' : names[0] || String(raw);
    }
  } catch {}
  return String(raw ?? '—');
}

function ObservationHistory({ data, amountText }) {
  const rows = data.observations || [];
  if (!rows.length) return null;
  const accountMap = new Map(data.accounts.map(a => [a.id, a]));
  return <details className="fa-history-panel">
    <summary>
      <span>核对记录与合核范围</span>
      <span className="fa-count-pill">{rows.length} 条</span>
    </summary>
    <div className="fa-history-scroll">
      <table className="fa-history-table" aria-label="核对记录">
        <thead><tr>
          <th scope="col">核对日期</th>
          <th scope="col">核对范围</th>
          <th scope="col">确认余额</th>
          <th scope="col">当日账面</th>
          <th scope="col">差额</th>
        </tr></thead>
        <tbody>
          {rows.map((o, i) => <tr key={i}>
            <td>{o.observed_on}</td>
            <td>{formatScopeKey(o.scope_key, accountMap)}</td>
            <td>{amountText(o.cents / 100)}</td>
            <td>{amountText(o.balance / 100)}</td>
            <td className={o.difference ? 'fa-diff-nonzero' : 'fa-diff-zero'}>{amountText(o.difference / 100)}</td>
          </tr>)}
        </tbody>
      </table>
    </div>
  </details>;
}

function FinancePage({ accounts, funds, month, filters, navigate, privateMode, hidePrivacyToggle = false,
  onPrivacyChange, refreshKey, open, onChanged }) {
  const [reload, setReload] = useState(0);
  const [view, setView] = useState({});
  const [savedNotice, setSavedNotice] = useState(null);
  const [plannerSource, setPlannerSource] = useState(null);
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
      const data = await api.workbench(new URLSearchParams({ month, screen: accounts ? 'accounts' : funds ? 'work_funds' : 'budget' }), signal);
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

  const openEditor = row => open('budget', row, data);
  const amountText = value => privateMode ? '••••••' : money(value, data.currency);
  const controls = {
    data, privateMode, navigate,
    amount: value => {
      const text = amountText(value);
      return <span className={text.length > 15 ? 'fa-money fa-long' : 'fa-money'}>{text}</span>;
    },
    privacy: !hidePrivacyToggle && <button className="fa-eye" type="button" aria-label={privateMode ? '显示金额' : '隐藏金额'}
      onClick={() => onPrivacyChange(!privateMode)}><Icon name={privateMode ? 'hidden' : 'eye'} /></button>,
    editor: !privateMode && <button className="fa-action" type="button" onClick={() => openEditor()}>
      <Icon name="plus" />设置预算
    </button>,
  };

  return <div className="v5-finance">

    {current && view.error ? <p className="fa-error" role="alert">
      {privateMode ? '无法读取本地账本。' : view.error.message}
      <button type="button" onClick={retry}>重新载入</button>
    </p> : !data ? <Loading>正在读取{accounts ? '账户' : funds ? '工作资金' : '预算'}…</Loading>
      : funds ? <>
        <FundsPanel {...controls} />
        {!privateMode && <div className="fa-line">
          <button className="fa-action" type="button" onClick={() => open('record', undefined, data)}>工作款 / 代付 / 退款</button>
          <button type="button" onClick={() => navigate('entries', { month: 'all', filters: {} })}>选择原单拆分或核销</button>
        </div>}
      </> : accounts ? <>
        <AccountBalances key={accountId} accountId={accountId} {...controls}
          editAccount={row => open('account', row, data)}
          editArchived={row => open('account', row, data)}
          addAccount={() => open('account', undefined, data)}
          addMember={() => open('settings', null, data)}
          reconcile={() => open('reconcile', null, data)}
          assets={view.assets} assetError={view.assetError} retry={retry} />
        {!privateMode && <ObservationHistory data={data} amountText={amountText} />}
      </> : <BudgetProgress {...controls} amountText={amountText} edit={openEditor}
        savedNotice={savedNotice} setSavedNotice={setSavedNotice}
        plannerSource={plannerSource} setPlannerSource={setPlannerSource} onChanged={onChanged} />}
  </div>;
}
