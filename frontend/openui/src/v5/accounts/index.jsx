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

function FinancePage({ accounts, funds, month, filters, navigate, privateMode, hidePrivacyToggle = false,
  onPrivacyChange, refreshKey, open }) {
  const [reload, setReload] = useState(0);
  const [view, setView] = useState({});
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
    amount: value => <span className="fa-money">{amountText(value)}</span>,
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
          editArchived={row => open('account', row, data)}
          reconcile={() => open('reconcile', null, data)}
          assets={view.assets} assetError={view.assetError} retry={retry} />
        {!privateMode && <section aria-label="账户管理">
          <div className="fa-line">
            <h2>账户管理</h2>
            <div className="fa-inline">
              <button type="button" onClick={() => navigate('work_funds')}>工作资金</button>
              <button type="button" onClick={() => open('settings', null, data)}>设置成员</button>
              <button type="button" className="fa-action" onClick={() => open('account', undefined, data)}>
                <Icon name="plus" />新增账户
              </button>
            </div>
          </div>
          {data.account_balance_groups.filter(g => g.accounts.length).map(group =>
            <div className="fa-management" key={group.id} role="group" aria-label={group.label}>
              <h3 className="fa-management-group">{group.label}</h3>
              {group.accounts.map(a => <div key={a.id} className="fa-line fa-managed-account">
                <span>{a.name}<small>{a.id} · {a.owner_id || '持有人未确认'}</small></span>
                <button type="button" onClick={() => open('account', a, data)}><Icon name="edit" />编辑账户</button>
              </div>)}
            </div>)}
          <details><summary>核对记录与合核范围</summary>
            {data.observations.map((o, i) => <p key={i}>{o.observed_on} · {o.scope_key} · 确认 {amountText(o.cents / 100)} · 当日账面 {amountText(o.balance / 100)} · 差额 {amountText(o.difference / 100)}</p>)}
          </details>
        </section>}
      </> : <BudgetProgress {...controls} amountText={amountText} edit={openEditor} />}
  </div>;
}
