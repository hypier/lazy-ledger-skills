import React, { useLayoutEffect, useRef, useState } from 'react';
import { Icon } from '../icons.jsx';
import { workAccountIds } from './funds.jsx';

function dateLabel(value) {
  const time = value?.slice(11, 19);
  return value ? value.slice(0, 10) + (time && !['00:00:00', '23:59:59'].includes(time) ? ' ' + time : '') : '—';
}

function balanceGroups(data, workIds) {
  // Older balance groups can mix separately configured accounts and work
  // accounts. Never reuse a mixed subtotal or calculate a replacement here.
  const groups = data.account_balance_groups;
  if (groups.some(group => group.id === 'work')) return groups;
  const active = new Set(data.accounts.filter(a => !a.archived).map(a => a.id));
  const household = groups.map(group => {
    const ids = group.account_ids.filter(id => active.has(id) && !workIds.has(id));
    return ids.length === group.account_ids.length ? group : { id: group.id, label: group.label, account_ids: ids };
  });
  return [...household, { id: 'work', label: '工作账户', account_ids: [...workIds].filter(id => active.has(id)) }];
}

function Evidence({ evidence: e, amount, targeted }) {
  if (!e || !Object.keys(e).length) return null;
  return <details className="fa-evidence" open={targeted}>
    <summary>核对依据</summary>
    {(e.bank_coverage_start || e.bank_coverage_end) &&
      <p>银行流水 {dateLabel(e.bank_coverage_start)} 至 {dateLabel(e.bank_coverage_end)}</p>}
    {e.matched_statement_rows != null && <p>已匹配 {e.matched_statement_rows} 笔银行流水</p>}
    {e.bank_opening_balance != null && <p>银行期初 {amount(e.bank_opening_balance)}</p>}
    {e.bank_closing_balance != null && <p>银行期末 {amount(e.bank_closing_balance)}</p>}
    {e.statement_net_movement != null && <p>银行净变动 {amount(e.statement_net_movement)}</p>}
    {(e.previous_observed_on || e.previous_observed_balance != null) &&
      <p>{e.previous_observed_on} 确认余额 {amount(e.previous_observed_balance)}</p>}
    {e.gap_precedes_statement_period && <p>差额已在本期银行流水开始前出现。</p>}
    {(e.statement_coverage_start || e.statement_exported_at) &&
      <p>账单 {dateLabel(e.statement_coverage_start)} 至 {dateLabel(e.statement_exported_at)}</p>}
    {e.statement_rows != null && <p>账单共 {e.statement_rows} 条</p>}
    {e.statement_combined_cash_net_movement != null && <p>合并现金净变动 {amount(e.statement_combined_cash_net_movement)}</p>}
    {e.book_same_period_combined_net_movement != null && <p>同期合并账面净变动 {amount(e.book_same_period_combined_net_movement)}</p>}
    {e.prior_book_minus_cash != null && <p>历史账面口径差 {amount(e.prior_book_minus_cash)}</p>}
    {(e.yuebao_cash_repayment != null || e.repayment_date || e.repayment_statement_row != null) &&
      <p>{e.repayment_date} 余额宝还款 {amount(e.yuebao_cash_repayment)}
      {e.repayment_statement_row != null && ' · 账单第 ' + e.repayment_statement_row + ' 行'}</p>}
  </details>;
}

function BalanceRow({ account, open, amount, privateMode, entries, targetRef, editArchived }) {
  const { observed, cash_balance: cash, balance, name, type } = account;
  const shown = cash ?? balance;
  const different = observed?.amount != null && observed.amount !== shown;
  // Only the confirmation-date estimate is comparable to a cash-only observation.
  const difference = cash == null ? observed?.book_difference :
    observed?.reported_minus_estimated == null ? null : 0 - observed.reported_minus_estimated;
  return <tr className="fa-account" aria-current={targetRef ? 'true' : undefined}>
    <th scope="row">
      <button ref={targetRef} type="button" onClick={() => entries(account)} aria-label={'查看' + name + '流水'}
        aria-describedby={targetRef ? 'fa-target' : undefined}>
        <span className={'fa-symbol fa-symbol-' + type}>
          <Icon name={type === 'credit' ? 'card' : type === 'bank' ? 'bank' : 'wallet'} />
        </span>
        {name}<Icon name="arrow" />
      </button>
      {targetRef && <small id="fa-target" className="fa-target">当前核对账户</small>}
      {account.archived && <small className="fa-archived-meta">
        {account.role === 'work' ? '工作账户' : '家庭账户'}
        {!privateMode && editArchived && <button type="button" onClick={() => editArchived(account)}>编辑账户</button>}
      </small>}
    </th>
    <td data-label={cash != null ? '现金余额' : '账面余额'}>
      <strong>{amount(shown)}</strong>
      {cash != null && <small>{!privateMode && observed?.scope || '现金余额'}</small>}
      {open && <>
        {cash != null && <small>合并账面 {amount(balance)}</small>}
        <small>{account.opening_confirmed ? '历史期初已确认' : '历史期初未确认'}</small>
      </>}
    </td>
    <td data-label="最近确认">
      {!observed ? '—' : (open || (different && !privateMode)) && <>
        <strong>{amount(observed.amount)}</strong>
        {open && <>
          <small>{observed.date}{cash == null && !privateMode && ' · ' + (observed.scope || '账户余额')}</small>
          {!observed.scope_confirmed && <small>余额范围待核对</small>}
          {observed.status === 'unresolved' && <small>尚未核对完成</small>}
          {observed.book_balance_at_observation != null && <small>确认日账面 {amount(observed.book_balance_at_observation)}</small>}
          {observed.estimated_cash != null && <small>同口径估算 {amount(observed.estimated_cash)}</small>}
          {observed.reported_minus_estimated != null && <small>确认值减估算 {amount(observed.reported_minus_estimated)}</small>}
          {!privateMode && <Evidence evidence={observed.evidence} amount={amount} targeted={!!targetRef} />}
        </>}
      </>}
    </td>
    {open && <td data-label="差额">{amount(difference)}</td>}
  </tr>;
}

export function AccountBalances({ data, accountId, assets, assetError, retry, amount, privateMode, privacy, editor, navigate, editRole, editArchived, reconcile }) {
  const accounts = new Map(data.accounts.map(account => [account.id, account]));
  const target = accountId && accounts.get(accountId);
  const targetRef = useRef(null);
  const [open, setOpen] = useState(!!target);
  const [showArchived, setShowArchived] = useState(!!target?.archived);
  // Remount on a new target or fresh snapshot. Later totals and privacy
  // changes must not steal focus or undo a manual collapse.
  useLayoutEffect(() => {
    const button = targetRef.current;
    if (!button) return;
    button.focus({ preventScroll: true });
    button.scrollIntoView({ block: 'center', inline: 'nearest' });
  }, []);
  const workIds = workAccountIds(data);
  const paymentGroups = balanceGroups(data, workIds);
  const groups = assets?.position_groups
    ? [...assets.position_groups, ...paymentGroups.filter(g => g.id === 'family' || g.id === 'work')]
    : paymentGroups;
  const archived = data.accounts.filter(a => a.archived);
  const unknown = new Set(assets?.unknown_openings ?? data.accounts.filter(a => !a.archived && !a.opening_confirmed).map(a => a.id));
  const hasCash = data.accounts.some(account => account.cash_balance != null);
  const entries = account => navigate('entries', { month: 'all', filters: { account: account.id } });
  const accountRow = account => <BalanceRow key={account.id} {...{ account, open, amount, privateMode, entries, editArchived }}
    targetRef={target?.id === account.id ? targetRef : undefined} />;
  const totals = assets?.personal_totals;
  const main = paymentGroups.find(group => group.id === 'other');
  const family = groups.find(group => group.id === 'family');
  const credit = data.accounts.filter(a => ['credit', 'credit_card'].includes(a.type) && main?.account_ids.includes(a.id));
  const archivedHousehold = archived.some(a => a.role === 'household');
  const showFamily = !!(assets?.totals && (family?.account_ids.length || archivedHousehold));
  return <>
    <section aria-label="当前资产负债">
      <div className="fa-hero">
        <dl className={'fa-totals' + (showFamily ? ' fa-with-family' : '')}>
          <div className="fa-net"><dt>本人净资产 {privacy}</dt><dd>{amount(totals?.net_assets)}</dd></div>
          {showFamily && <div className="fa-family">
            <dt>家庭净资产</dt>
            <dd>{amount(assets.totals.net_assets)}</dd>
            <small>总资产 {amount(assets.totals.assets)}</small>
            <small>总负债 {amount(assets.totals.liabilities)}</small>
          </div>}
          <div><dt>当前现金</dt><dd>{amount(assets?.cash_balance)}</dd></div>
          <div><dt>当前欠款</dt><dd>{amount(totals?.liabilities)}</dd></div>
        </dl>
        <p className="fa-note">当前现金只计本人现金、银行卡和支付账户。本人净资产已扣除信用卡和借款欠款。
          {showFamily && '家庭净资产含本人和家庭成员账户' + (archivedHousehold ? '，包括已归档的家庭账户' : '') +
            '。家庭成员支出可能未记全，仅供参考。'}
          {unknown.size > 0 && '有 ' + unknown.size + ' 个在用账户期初未确认，账面值可能不完整。'}</p>
      </div>
      {!assets && (assetError ? <p className="fa-error" role="alert">
        {privateMode ? '暂时无法读取资产负债。' : assetError.message}
        <button type="button" onClick={retry}>重试</button>
      </p> : <p role="status">正在读取资产负债…</p>)}
      {assets?.unknown_count > 0 && <p className="fa-note" role="status">
        有 {assets.unknown_count} 笔流水未指定账户，尚未计入账户余额。</p>}
      {credit.length > 0 && <details className="fa-credit" open={target?.type === 'credit'}>
        <summary>信用卡 · {credit.length} 个账户</summary>
        {credit.map(item => <div className="fa-line" key={item.id}>
          <button type="button" onClick={() => entries(item)}>{item.name}<Icon name="arrow" /></button>
          <span>{unknown.has(item.id) ? '期初未确认' : '期初已确认'}</span>
          <strong>{amount(item.balance)}</strong>
        </div>)}
        <p className="fa-note">负数表示账面欠款。还款时从实际付款账户转入对应信用卡或借款项目。</p>
      </details>}
    </section>
    <section aria-label="账户余额">
      <div className="fa-line">
        <h2>账户余额</h2>
        <div className="fa-inline">
          {!!accounts.size && editRole && <button type="button" onClick={() => editRole()}><Icon name="edit" />设置账户用途</button>}
          {!!accounts.size && <button type="button" aria-controls="fa-balances"
            aria-expanded={open} onClick={() => setOpen(!open)}>核对详情<Icon name="arrow" /></button>}
          {!privateMode && reconcile && <button type="button" className="fa-action" onClick={reconcile}>
            <Icon name="check" />确认余额
          </button>}
        </div>
      </div>
      {accountId && !target && <p role="status" className="fa-note">未找到对应账户，已显示全部账户。</p>}
      {open && <p className="fa-note">差额为确认值减去确认当日同口径的账面余额。没有同口径数据时显示「—」。</p>}
      {accounts.size ? <table id="fa-balances" aria-label="账户余额" className={open ? 'fa-open' : ''}>
        <thead><tr>
          <th scope="col">账户</th><th scope="col">{hasCash ? '余额' : '账面余额'}</th>
          <th scope="col">最近确认</th>{open && <th scope="col">差额</th>}
        </tr></thead>
        {groups.filter(group => group.account_ids.length).map(group =>
          <tbody key={group.id} aria-label={group.label}>
            <tr className="fa-group">
              <th scope="rowgroup" colSpan={group.book_total == null ? (open ? 4 : 3) : 1}>
                {group.label}
                {group.id === 'family' && data.family_income != null &&
                  <small>{data.month === 'all' ? '全期' : data.month} 已记收入 {amount(data.family_income)}</small>}
              </th>
              {group.book_total != null && <>
                <td>小计 <strong>{amount(group.display_total ?? group.book_total)}</strong></td>
                <td colSpan={open ? 2 : 1} />
              </>}
            </tr>
            {group.account_ids.map(id => accountRow(accounts.get(id)))}
          </tbody>)}
        {archived.length > 0 && <tbody aria-label="归档账户">
          <tr className="fa-archive"><th scope="rowgroup" colSpan={open ? 4 : 3}>
            <button type="button" aria-expanded={showArchived} onClick={() => setShowArchived(!showArchived)}>
              <Icon name="arrow" />归档账户 <span>{archived.length}</span>
            </button>
          </th></tr>
          {showArchived && archived.map(accountRow)}
        </tbody>}
      </table> : <p className="fa-empty">账本没有账户记录。{!privateMode && '可在下方选择「新增账户」设置期初余额。'}</p>}
      <div className="fa-line fa-foot">
        <button type="button" onClick={() => navigate('budget', { month: data.month })}>查看预算<Icon name="arrow" /></button>
        {editor}
      </div>
    </section>
  </>;
}
