import React, { createContext, useContext, useEffect, useLayoutEffect, useRef, useState } from 'react';
import * as api from './workbench-api.mjs';
import { Icon } from './charts.jsx';
import { CategoryLabel } from './category-icons.jsx';
import { displayMoney } from './money-display.mjs';

export const WorkbenchContext = createContext(null);
const useWorkbench = () => useContext(WorkbenchContext);
export const types = { expense: '支出', income: '收入', refund: '退款', transfer: '转账', balance_adjustment: '余额调整' };
const fallbackMethods = [
  { id: 'wechat', label: '微信' }, { id: 'alipay', label: '支付宝' }, { id: 'card', label: '信用卡' },
  { id: 'bank', label: '银行卡' }, { id: 'cash', label: '现金' }, { id: 'other', label: '其他' },
];
const numberFormat = new Intl.NumberFormat('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
export function money(value, currency) {
  return displayMoney(value == null ? null : numberFormat.format(value), currency);
}
const positiveMoney = value => /^\d+(\.\d{1,2})?$/.test(value) && Number(value) > 0;
const today = () => new Intl.DateTimeFormat('sv-SE', { timeZone: 'Asia/Shanghai' }).format(new Date());

export function Section({ title, children, action, className = '' }) {
  return <section aria-label={title} className={'wb-card ' + className}><div className="wb-section-head"><h2>{title}</h2>{action}</div>{children}</section>;
}

function Empty({ children = '当前范围没有记录。' }) {
  return <p className="wb-empty">{children}</p>;
}

function LinkButton({ children, onClick, label }) {
  return <button type="button" className="wb-link" onClick={onClick} aria-label={label}>{children}</button>;
}

export const metrics = [
  { id: 'income', label: '家庭收入' },
  { id: 'expense', label: '支出' },
  { id: 'refund', label: '退款' },
];

export function Summary({ report }) {
  const { data, drilldown } = useWorkbench();
  const counts = report && Object.fromEntries(report.by_type.map(({ id, count }) => [id, count]));
  return <div className="wb-metrics" aria-label="收支汇总">
    {[...metrics, { id: 'net', label: '结余' }].map(({ id, label }) => <article key={id} className={'wb-metric wb-metric-' + id}>
      <div><span>{label}</span><Icon name={id} /></div>
      <strong>{money((report || data).totals[id], data.currency)}</strong>
      {id === 'net' ? <small>家庭收入 ＋ 退款 − 支出</small>
        : <div className="wb-month-metric-footer">
          {counts && <small className="wb-month-count">{counts[id]} 笔</small>}
          <LinkButton onClick={() => drilldown({ basis: id }, report?.month)}
            label={'查看' + (report ? '本月' : '') + label + '流水'}>查看流水 <span aria-hidden="true">↗</span></LinkButton>
        </div>}
    </article>)}
  </div>;
}

export function RecentRows() {
  const { data, drilldown } = useWorkbench();
  const rows = data.transactions.rows.slice(0, 5);
  return <Section title="最近流水" action={<LinkButton onClick={() => drilldown()}>全部流水 ↗</LinkButton>}>
    {!rows.length ? <Empty>还没有流水。点击「记一笔」添加。</Empty> :
      <ul className="wb-pairs wb-recent">{rows.map(row =>
        <li key={row.id}>
          <LinkButton onClick={() => drilldown({ id: row.id })}>{row.merchant || row.note || row.category || types[row.type]}</LinkButton>
          <span className="wb-subtext">{row.occurred_at.slice(0, 10)} · {types[row.type]}</span>
          <strong>{money(row.amount, data.currency)}</strong>
        </li>)}</ul>}
  </Section>;
}

export function Tasks() {
  const { data, navigate } = useWorkbench();
  return <Section title="待办" action={<LinkButton onClick={() => navigate('reconcile')}>查看体检 ↗</LinkButton>}>
    {data.issues.length ? <>
      <p className="wb-note">所选期间有 {data.issues.length} 项待核对</p>
      <ul className="wb-review">{data.issues.slice(0, 3).map(item =>
        <li key={item.id}><div><strong>{reviewLabels[item.code] || '待核对'}</strong><p>{item.detail}</p></div></li>
      )}</ul>
    </> : <Empty>所选期间没有待核对事项。</Empty>}
  </Section>;
}

export function MemberIncome() {
  const { data, drilldown } = useWorkbench();
  return <Section title="成员收入">
    <ul className="wb-pairs">
      {Object.entries(data.by_income_member).map(([member, value]) => <li key={member}>
        <LinkButton label={'查看' + member + '的收入流水'} onClick={() => drilldown({ basis: 'income', member })}>{member}</LinkButton>
        <strong>{money(value, data.currency)}</strong>
      </li>)}
      {!Object.keys(data.by_income_member).length && <li>该期间没有可列示的成员收入。</li>}
    </ul>
    <p className="wb-note">家庭收入包含工作走账调整。原流水收入 {money(data.raw_income, data.currency)}。</p>
  </Section>;
}

export function TransferSummary() {
  const { data, drilldown } = useWorkbench();
  const t = data.transfers;
  return <Section title="转账概况" action={<LinkButton onClick={() => drilldown({ basis: 'transfer' })}>查看转账流水</LinkButton>}>
    <ul className="wb-pairs">
      <li><span>转账 {t.count} 笔</span><strong>{money(t.total, data.currency)}</strong></li>
      {t.account && <>
        <li><span>转入 {t.account.name}</span><strong>{money(t.inflow, data.currency)}</strong></li>
        <li><span>转出 {t.account.name}</span><strong>{money(t.outflow, data.currency)}</strong></li>
        <li><span>净转入</span><strong>{money(t.net, data.currency)}</strong></li>
      </>}
    </ul>
  </Section>;
}

export function MonthlyReport() {
  const { data, drilldown } = useWorkbench();
  return <Section title="月度收支比较">
    {data.monthly.length ? <div className="wb-table-wrap"><table aria-label="月度收支比较">
      <thead><tr><th>月份</th><th className="wb-number">家庭收入</th><th className="wb-number">支出</th><th className="wb-number">退款</th><th className="wb-number">结余</th><th className="wb-number">笔数</th></tr></thead>
      <tbody>{data.monthly.map(row => <tr key={row.month}>
        <th scope="row"><LinkButton onClick={() => drilldown({}, row.month)} label={'查看' + row.month + '流水'}>{row.month}</LinkButton></th>
        {['income','expense','refund','net'].map(key => <td className="wb-number" key={key}>
          {key === 'net' ? money(row.totals[key], data.currency)
            : <LinkButton onClick={() => drilldown({ basis: key }, row.month)} label={`查看${row.month}${key === 'income' ? '家庭收入' : types[key]}流水`}>{money(row.totals[key], data.currency)}</LinkButton>}
        </td>)}
        <td className="wb-number">{row.count}</td>
      </tr>)}</tbody>
    </table></div> : <Empty />}
  </Section>;
}

export function MonthlyBill() {
  const { data, drilldown } = useWorkbench();
  const [expanded, setExpanded] = useState(false);
  const [bill, setBill] = useState(null);
  const [error, setError] = useState('');
  const { month, by_type: reportTypes } = data.monthly_report;
  const counts = Object.fromEntries(reportTypes.map(({ id, count }) => [id, count]));

  useEffect(() => {
    if (!expanded || !month) return;
    const controller = new AbortController();
    setBill(null);
    setError('');
    api.bill(month, controller.signal)
      .then(result => { if (!controller.signal.aborted) setBill(result); })
      .catch(err => { if (!controller.signal.aborted) setError(err.message); });
    return () => controller.abort();
  }, [expanded, month, data.revision]);

  return <Section title="月度账单">
    <details className="wb-monthly-bill" onToggle={event => setExpanded(event.currentTarget.open)}>
      <summary>展开月度账单</summary>
      {!month && <Empty>暂无可查看的月份。</Empty>}
      {error && <p role="alert" className="wb-status wb-error">{error}</p>}
      {expanded && month && !bill && !error && <p role="status">正在载入月度账单…</p>}
      {bill && bill.month === month && <>
        <ul className="wb-pairs">
          {[['income','家庭收入'],['expense','支出'],['refund','退款'],['net','结余']].map(([key,label]) => <li key={key}>
            <span>{label}</span>
            <span className="wb-number wb-report-value">
              <strong>{money(bill.facts.totals[key], bill.currency)}</strong>
              {key !== 'net' && <small>{counts[key]} 笔</small>}
            </span>
          </li>)}
        </ul>
        <LinkButton onClick={() => drilldown({}, month)}>查看该月流水 ↗</LinkButton>
        {bill.bill?.body ? <article className="wb-saved-bill">
          <h3>{bill.bill.title || '已保存的月报'}</h3>
          <p>{bill.bill.body}</p>
        </article> : <Empty>该月尚无已保存的文字月报。</Empty>}
      </>}
    </details>
  </Section>;
}

function Bars({ rows, onSelect, currency, onColor, showIcon = false }) {
  const max = Math.max(1, ...rows.map(([, value]) => Math.abs(Number(value))));
  if (!rows.length) return <Empty />;
  return <div className="wb-bars">
    {rows.map(([label, value, count]) => {
      const amount = money(value, currency);
      return <button aria-label={'查看' + label + '流水'} aria-description={`${amount} · ${count} 笔`}
        type="button" className="wb-bar-row" key={label} onClick={() => onSelect(label)}>
        <span>{showIcon ? <CategoryLabel category={label} /> : label}</span>
        <span className="wb-track" aria-hidden="true"><span style={{ width: Math.abs(Number(value)) / max * 100 + '%', backgroundColor: onColor || (value < 0 ? 'var(--wb-red)' : undefined) }} /></span>
        <span className="wb-number wb-report-value"><span>{amount}</span><small>{count} 笔</small></span>
      </button>;
    })}
  </div>;
}

export function CategoryReport({ kind }) {
  const { data, drilldown } = useWorkbench();
  const report = data.monthly_report;
  const [view, setView] = useState('category');
  const expense = kind === 'expense';
  const counts = expense ? report.by_category_counts : report.by_income_category_counts;
  const pairs = view === 'date'
    ? report.by_day.map(row => [row.date, row[kind], row.counts[kind]]).filter(([, , count]) => count > 0)
    : Object.entries(expense ? report.by_category : report.by_income_category).map(([label, value]) => [label, value, counts[label]]);
  if (view === 'category') pairs.sort((a,b) => Math.abs(b[1]) - Math.abs(a[1]));
  return <Section title={expense ? '支出明细' : '家庭收入明细'} action={<label>统计方式<select aria-label="统计方式" className="wb-compact" value={view} onChange={e => setView(e.target.value)}>
    <option value="category">按分类</option><option value="date">按日期</option></select></label>}>
    <Bars rows={pairs} currency={data.currency} showIcon={view === 'category'} onColor={expense ? 'var(--wb-orange)' : undefined}
      onSelect={label => {
        const detail = view === 'date' ? { basis: kind, day: label }
          : expense ? { basis: kind, category: label } : { basis: kind, income_group: label };
        drilldown(detail, report.month);
      }} />
  </Section>;
}

export function TransferReport() {
  const { data, drilldown, setTransferAccount } = useWorkbench();
  const report = data.monthly_report;
  const { account: selected, inflow, outflow, net, by_category: categories } = report.transfers;
  return <Section title="转账分类" action={<label>方向参考账户<select aria-label="方向参考账户" className="wb-compact" value={selected?.id || ''} onChange={event => setTransferAccount(event.target.value)}>
    <option value="">默认账户</option>
    {data.options.accounts.map(account => <option key={account.id} value={account.id}>{account.name}</option>)}
  </select></label>}>
    {selected && <p className="wb-note">流入 {money(inflow, data.currency)} · 流出 {money(outflow, data.currency)} · 净流入 {money(net, data.currency)}</p>}
    <Bars rows={categories.map(r => [r.category, r.total, r.count])} currency={data.currency} showIcon
      onSelect={category => drilldown({ basis: 'transfer', category }, report.month)} />
  </Section>;
}

function basisText(filters, accounts) {
  if (filters.income_group) return filters.income_group;
  if (filters.member) return filters.member + '的家庭收入';
  if (filters.day) return filters.day + (types[filters.basis] || '');
  if (filters.account_scope) {
    const name = accounts.find(account => account.id === filters.account_scope)?.name || '未指定账户';
    if (filters.basis === 'net_expense') return name + ' · 净支出（支出减退款）';
    return name + ' · ' + (filters.basis === 'income' ? '家庭收入' : types[filters.basis]);
  }
  if (filters.id) return '指定流水';
  if (filters.basis === 'work') return '工作结算依据';
  if (filters.basis === 'non_budget') {
    if (filters.type === 'balance_adjustment') return '不计收支 · 余额调整';
    return '不计收支汇总';
  }
  if (filters.basis === 'non_budget_transfer') return '不计收支转账';
  if (filters.basis === 'passthrough') {
    if (filters.type === 'income') return '走账与代付 · 流入';
    if (filters.type === 'refund') return '走账与代付 · 退回';
    if (filters.type === 'expense') return '走账与代付 · 流出';
    return '走账与代付（不计收支）';
  }
  return filters.basis === 'income' ? '家庭收入依据' : types[filters.basis];
}

function FilterSelect({ label, name, options }) {
  const { filters, chooseFilter } = useWorkbench();
  return <label>{label}<select aria-label={label} value={filters[name]} onChange={e => chooseFilter(name, e.target.value)}>
    <option value="">全部</option>{options.map(({ id, label: optionLabel }) => <option key={id} value={id}>{optionLabel}</option>)}
  </select></label>;
}
const named = values => values.map(value => ({ id: value, label: value }));

export function TransactionPage() {
  const { data, loading, filters, chooseFilter, resetFilters, setPage, setEditor, currentRows } = useWorkbench();
  const { total, page, pages, rows } = data.transactions;
  const { accounts, categories, sources, methods = fallbackMethods } = data.options;
  const scope = basisText(filters, accounts);
  return <div aria-busy={loading || undefined}>
    <section className="wb-card wb-filter-card" aria-label="流水筛选">
      <div className="wb-filters">
        <FilterSelect label="账户" name="account" options={accounts.map(a => ({ id: a.id, label: a.name }))} />
        <FilterSelect label="分类" name="category" options={named(categories)} />
        <FilterSelect label="性质" name="type" options={Object.entries(types).map(([id, label]) => ({ id, label }))} />
        <FilterSelect label="来源" name="source" options={sources} />
        <FilterSelect label="方式" name="method" options={methods} />
        <label className="wb-search">搜索<input type="search" placeholder="编号、商户、备注、来源" value={filters.query} onChange={e => chooseFilter('query', e.target.value)} /></label>
      </div>
      <div className="wb-toolbar-line">
        <span>{total} 笔 {scope && <span className="wb-chip">{scope}</span>}</span>
        <LinkButton onClick={resetFilters}>清除筛选</LinkButton>
      </div>
    </section>
    <div className="wb-card wb-ledger-table">
      {rows.length ? <div className="wb-table-wrap"><table aria-label="流水明细">
        <thead><tr>
          <th scope="col">日期 / 对方</th>
          <th scope="col" className="wb-nature-col">性质</th>
          <th scope="col" className="wb-category-col">分类</th>
          <th scope="col" className="wb-desktop-only">账户</th>
          <th scope="col" className="wb-number">金额</th>
          <th scope="col" className="wb-desktop-only wb-action-col">操作</th>
        </tr></thead>
        <tbody>{rows.map(row => {
          const kind = row.type === 'balance_adjustment' || row.category === '余额调整' ? 'balance_adjustment' : row.type;
          const account = [row.account || '—', row.to_account].filter(Boolean).join(' → ');
          const edit = <button type="button" className="wb-button" disabled={!currentRows}
            aria-description={row.merchant || row.note || row.id} onClick={() => setEditor({ kind: 'edit', row })}>编辑</button>;
          return <tr key={row.id}>
            <td><strong>{row.merchant || row.note || '—'}</strong><div className="wb-subtext">{dateLabel(row.occurred_at)}</div>
              {row.account && <div className="wb-narrow-only wb-subtext">{account}</div>}
              <details className="wb-source-details"><summary>查看来源</summary>
                {row.note && row.merchant && <p>{row.note}</p>}
                {row.method && <p>方式 {methods.find(item => item.id === row.method)?.label || row.method}</p>}
                {row.member && <p>成员 {row.member}</p>}
                <p>流水编号 {row.id}</p>
                {row.sources?.map((source, i) => <p key={source.id + i}>{source.label}{source.ref && ' · ' + source.ref}</p>)}
              </details>
            </td>
            <td><span className={'wb-chip wb-chip-' + kind}>{types[kind] || kind}</span></td>
            <td className="wb-category-col"><CategoryLabel category={row.category} />
              {['income','work'].includes(filters.basis) && row.income_effect != null && <small className="wb-subtext">{row.income_label} {money(row.income_effect, data.currency)}</small>}
            </td>
            <td className="wb-desktop-only">{account}</td>
            <td className="wb-number">
              <strong>{money(row.amount, data.currency)}</strong>{row.excluded_from_totals && <span className="wb-subtext">排除在收支之外</span>}
              <span className="wb-narrow-only">{edit}</span>
            </td>
            <td className="wb-desktop-only">{edit}</td>
          </tr>;
        })}</tbody>
      </table></div> : <Empty>当前筛选没有流水。</Empty>}
      <div className="wb-pager">
        <button type="button" className="wb-button" disabled={page <= 1 || loading || !currentRows} onClick={() => setPage(page - 1)}>上一页</button>
        <span>第 {page} 页，共 {pages} 页</span>
        <button type="button" className="wb-button" disabled={page >= pages || loading || !currentRows} onClick={() => setPage(page + 1)}>下一页</button>
      </div>
    </div>
  </div>;
}

export function WorkSummary() {
  const { data, drilldown } = useWorkbench();
  if (!data.work) return null;
  const { inflow, outflow, net, count } = data.work;
  return <Section title="工作结算" className="wb-work" action={<LinkButton onClick={() => drilldown({ basis: 'work' })}>查看结算依据</LinkButton>}>
    <ul className="wb-pairs">
      <li><span>工作收款</span><strong>{money(inflow, data.currency)}</strong></li>
      <li><span>净走账扣减</span><strong>{money(outflow, data.currency)}</strong></li>
      <li><span>工作净所得 · {count} 笔依据</span><strong>{money(net, data.currency)}</strong></li>
    </ul>
  </Section>;
}

function BalanceEvidence({ observation, currency }) {
  const evidence = observation.evidence || {};
  const intervals = evidence.bank_coverage_start ? [
    <p key="bank">银行流水 {dateLabel(evidence.bank_coverage_start)} 至 {dateLabel(evidence.bank_coverage_end)} · {evidence.matched_statement_rows} 笔已匹配</p>,
    <p key="balance">银行期初 {money(evidence.bank_opening_balance, currency)} · 期末 {money(evidence.bank_closing_balance, currency)} · 净变动 {money(evidence.statement_net_movement, currency)}</p>,
  ] : [];
  if (evidence.gap_precedes_statement_period) intervals.push(<p key="gap">{evidence.previous_observed_on} 确认余额 {money(evidence.previous_observed_balance, currency)}。差额已在本期银行流水开始前出现。</p>);
  if (evidence.statement_coverage_start) intervals.push(<p key="platform">账单 {dateLabel(evidence.statement_coverage_start)} 至 {dateLabel(evidence.statement_exported_at)} · {evidence.statement_rows} 条 · 合并现金净变动 {money(evidence.statement_combined_cash_net_movement, currency)}</p>);
  if (evidence.yuebao_cash_repayment != null) intervals.push(<p key="repayment">历史账面口径差 {money(evidence.prior_book_minus_cash, currency)}。{evidence.repayment_date} 余额宝还款 {money(evidence.yuebao_cash_repayment, currency)}。</p>);
  return intervals.length ? <details className="wb-source-details"><summary>核对依据</summary>{intervals}</details> : null;
}

export function Balances() {
  const { data, drilldown } = useWorkbench();
  const [showDetails, setShowDetails] = useState(false);
  const accounts = new Map(data.accounts.map(account => [account.id, account]));
  const hasCashBalance = data.accounts.some(account => account.cash_balance != null);
  const columnCount = showDetails ? 4 : 3;
  const confirmedAlignment = showDetails ? undefined : 'wb-number';
  return <Section title="账户余额" action={accounts.size > 0 && <button className="wb-button" type="button"
    aria-expanded={showDetails} aria-controls="wb-account-balances" onClick={() => setShowDetails(!showDetails)}>
    核对详情 <span aria-hidden="true">{showDetails ? '▴' : '▾'}</span>
  </button>}>
    {showDetails && <p className="wb-note">差额为确认当日同口径的余额减去确认值。</p>}
    {accounts.size ? <div id="wb-account-balances" className="wb-table-wrap"><table aria-label="账户余额">
      <thead><tr>
        <th scope="col">账户</th><th scope="col" className="wb-number">{hasCashBalance ? '余额' : '账面余额'}</th>
        <th scope="col" className={confirmedAlignment}>最近确认</th>
        {showDetails && <th scope="col" className="wb-number">差额</th>}
      </tr></thead>
      {data.account_balance_groups.filter(group => group.account_ids.length > 0).map(group =>
        <tbody aria-label={group.label} key={group.id}>
          <tr className="wb-balance-group">
            <th scope="rowgroup" colSpan={group.book_total == null ? columnCount : 1}>{group.label}</th>
            {group.book_total != null && <>
              <td className="wb-number"><span className="wb-balance-total-label">合计</span><strong>{money(group.display_total ?? group.book_total, data.currency)}</strong></td>
              <td colSpan={columnCount - 2} />
            </>}
          </tr>
          {group.account_ids.map(id => {
            const account = accounts.get(id);
            const observed = account.observed;
            const hasCash = account.cash_balance != null;
            const balance = account.cash_balance ?? account.balance;
            const hasDifferentConfirmation = observed != null && observed.amount !== balance;
            const cashDifference = observed?.reported_minus_estimated == null ? null : 0 - observed.reported_minus_estimated;
            return <tr key={id}>
              <th scope="row"><LinkButton onClick={() => drilldown({ account: id }, 'all')} label={'查看' + account.name + '流水'}>{account.name}</LinkButton>
                {account.archived && <span className="wb-subtext">已归档</span>}</th>
              <td className="wb-number">
                <strong>{money(balance, data.currency)}</strong>
                {hasCash && <span className="wb-subtext">{observed.scope || '现金余额'}</span>}
                {showDetails && <>
                  {hasCash && <span className="wb-subtext">合并账面 {money(account.balance, data.currency)}</span>}
                  <span className="wb-subtext">{account.opening_confirmed ? '历史期初已确认' : '历史期初未确认'}</span>
                </>}
              </td>
              <td className={confirmedAlignment}>
                {!observed && '—'}
                {observed && (showDetails || hasDifferentConfirmation) && <>
                  {(!hasCash || hasDifferentConfirmation) && <strong>{money(observed.amount, data.currency)}</strong>}
                  {showDetails && <>
                    <span className="wb-subtext">{observed.date}{!hasCash && ` · ${observed.scope || '账户余额'}`}</span>
                    {!observed.scope_confirmed && <span className="wb-subtext">余额范围待核对</span>}
                    {observed.estimated_cash != null && <span className="wb-subtext">同口径估算 {money(observed.estimated_cash, data.currency)} · 确认值减估算 {money(observed.reported_minus_estimated, data.currency)}</span>}
                    <BalanceEvidence observation={observed} currency={data.currency} />
                  </>}
                </>}
              </td>
              {showDetails && <td className="wb-number">{money(hasCash ? cashDifference : observed?.book_difference, data.currency)}</td>}
            </tr>;
          })}
        </tbody>
      )}
    </table></div> : <Empty>账本没有账户记录。</Empty>}
  </Section>;
}

export function Budgets() {
  const { data, setEditor } = useWorkbench();
  return <Section title="预算" action={<button className="wb-button" type="button" onClick={() => setEditor({ kind: 'budget' })}>设置预算</button>}>
    {data.month === 'all' ? <Empty>请选择月份查看该月预算。</Empty> : !data.budgets.length ? <Empty>该月尚未设置预算。</Empty> : <ul className="wb-budgets">
      {data.budgets.map(row => <li key={row.id}>
        <div><span>{row.category || '总支出'}<small>{row.month || '通用预算'}</small></span><span>{money(row.spent,data.currency)} / {money(row.limit,data.currency)}</span>
          <button type="button" className="wb-button" onClick={() => setEditor({ kind: 'budget', row })} aria-label={'编辑' + (row.category || '总支出') + '预算'}>编辑</button></div>
        {row.pct != null && <progress max="100" value={Math.min(100, Math.max(0, row.pct))} aria-label={(row.category || '总支出') + '预算使用率'} />}
      </li>)}
    </ul>}
  </Section>;
}

function dateLabel(value) {
  return value ? value.slice(0, 10) + (value.slice(11, 19) && value.slice(11, 19) !== '00:00:00' && value.slice(11, 19) !== '23:59:59' ? ' ' + value.slice(11, 19) : '') : '—';
}
const reconciliationLabels = { new: '新增', linked: '关联', existing: '已有', source_only: '仅留凭据', excluded: '排除', group_match: '成组核对', review: '待核对' };

export function ImportCoverage() {
  const { data, drilldown } = useWorkbench();
  const [provider, selectProvider] = useState('');
  const sources = data.coverage.sources;
  const providers = [...new Map(sources.map(row => [row.provider, row.label]))];
  const visible = provider ? sources.filter(row => row.provider === provider) : sources;
  return <Section title="账单覆盖与关联" action={<label>账单来源<select aria-label="账单来源" className="wb-compact" value={provider} onChange={e => selectProvider(e.target.value)}>
    <option value="">全部来源</option>{providers.map(([id,label]) => <option key={id} value={id}>{label}</option>)}
  </select></label>}>
    <p className="wb-note">已记录 {data.coverage.total} 笔流水，日期 {data.coverage.first || '—'} 至 {data.coverage.last || '—'}。</p>
    {visible.length ? <div className="wb-table-wrap"><table aria-label="账单覆盖与关联">
      <thead><tr><th>来源</th><th>覆盖日期</th><th className="wb-number">原件条数</th><th>核对情况</th></tr></thead>
      <tbody>{visible.map(row => <tr key={row.id}>
        <th scope="row"><LinkButton onClick={() => drilldown({ source: row.provider }, 'all')} label={'查看' + row.label + '来源流水'}>{row.label}</LinkButton></th>
        <td>{dateLabel(row.start)} 至 {dateLabel(row.end)}</td><td className="wb-number">{row.count ?? '—'}</td>
        <td>{Object.entries(row.reconciliation || {}).map(([state,count]) => (reconciliationLabels[state] || state) + ' ' + count).join(' · ') || '—'}</td>
      </tr>)}</tbody>
    </table></div> : <Empty>暂无导入账单。</Empty>}
  </Section>;
}

const reviewLabels = {
  low_confidence: '分类待确认', category_type_mismatch: '分类与性质需核对', unmatched_refund: '退款待匹配',
  duplicate: '疑似重复', duplicate_suspected: '疑似重复', source_conflict: '来源单号冲突', own_transfer: '可能是账户调拨',
  credit_repayment: '可能是信用卡还款', stale_advance: '待收回垫付', negative_balance: '账户余额待核对',
  balance_difference: '余额差额待核对', statement_mismatch: '账单与流水不符',
  pending_category: '待分类', outlier: '大额支出', missing_recurring: '定期付款待核对', category_surge: '支出频次变化',
};

export function Checkup() {
  const { data, drilldown, refresh } = useWorkbench();
  const accountName = id => data.options.accounts.find(item => item.id === id)?.name || id || '未指定账户';
  function flowLabel(flow) {
    const route = [accountName(flow.account_id)];
    if (flow.to_account_id) route.push(accountName(flow.to_account_id));
    return [types[flow.type], route.join(' → ')].filter(Boolean).join(' · ');
  }
  const [report, setReport] = useState(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  async function inspect(deep = false) {
    setBusy(true);
    setError('');
    try {
      const result = await api.checkup(data.month, deep);
      if (result.write_token !== data.write_token) { refresh(); return; }
      setReport(result);
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  }
  return <Section title="账目体检" action={<>
    <button type="button" className="wb-button" disabled={busy} onClick={() => inspect(true)}>全账本详查</button>
    <button type="button" className="wb-button" disabled={busy} onClick={() => inspect()}>
    {busy ? '检查中…' : report ? '重新检查' : '检查账目'}
    </button></>}>
    {error && <p role="alert">{error}</p>}
    {report?.integrity && <p className="wb-note">全账本详查包含数据结构和历史趋势。
      {report.analysis_skipped && '数据异常，已暂停金额分析。'}
    </p>}
    {!report ? <p className="wb-note">按所选月份核对账单、余额、重复、还款、退款和分类，不会改动账本。</p> :
      <>
        {report.analysis_skipped ? <ul className="wb-review">{report.integrity.issues.map((issue, i) =>
          <li key={i}>{issue.code} · {issue.message}</li>)}</ul> :
        <p role="status">已检查 {report.coverage.count} 笔流水，{report.issue_count} 项待核实。
          {report.group_count > 0 && '每类列出一项，优先显示前 ' + report.groups.length + ' 类。'}</p>}
        {report.coverage.statements.some(item => !item.line_evidence) &&
          <p className="wb-note">{report.coverage.scope}</p>}
        <ul className="wb-review">{report.groups.map(group => {
          const item = group.items[0];
          const facts = item.facts;
          return <li key={group.code}><div>
            <strong>{reviewLabels[group.code] || '待核对'} · {group.count} 项</strong>
            {item.reopened && <span className="wb-chip">{item.reopened}</span>}
            <p>{item.detail}</p>
            {group.code === 'balance_difference' && facts && <p>确认日账面 {money(facts.book_balance, data.currency)}，确认余额 {money(facts.reported_balance, data.currency)}。</p>}
            {group.code === 'statement_mismatch' && facts && <p>
              {facts.expected_count != null && '原件 ' + facts.expected_count + ' 笔，清单 ' + facts.actual_count + ' 笔。'}
              {facts.expected_flow && facts.actual_flow &&
                <>导入时为{flowLabel(facts.expected_flow)}，当前为{flowLabel(facts.actual_flow)}。</>}
              {facts.expected_amount !== facts.actual_amount && <>
                {facts.expected_amount != null && '原件金额 ' + money(facts.expected_amount, data.currency) + '。'}
                {facts.actual_amount != null && '本地金额 ' + money(facts.actual_amount, data.currency) + '。'}
              </>}
            </p>}
            {item.if_confirmed && <p>若确认为{group.code === 'duplicate_suspected' ? '多记一笔' : '账户间调拨'}，原流水{types[item.if_confirmed.metric]}将减少 {money(-item.if_confirmed.delta, data.currency)}。</p>}
            <p className="wb-note">{item.action}</p>
            {item.ids.map((id, i) => <LinkButton key={id} onClick={() => drilldown({ id }, 'all')}>
              查看流水{item.ids.length > 1 ? ' ' + (i + 1) : ''} ↗
            </LinkButton>)}
          </div></li>;
        })}</ul>
      </>}
  </Section>;
}
export function ReviewQueue() {
  const { data, drilldown } = useWorkbench();
  return <Section title="待核对" action={<span className="wb-chip">{data.issues.length} 项</span>}>
    {data.issues.length ? <ul className="wb-review">
      {data.issues.map((item, i) => <li key={item.id || item.code + ':' + item.transaction_id + ':' + i}>
        <div><strong>{item.merchant || reviewLabels[item.code] || '待核对事项'}</strong>
          <span className="wb-subtext">{[dateLabel(item.occurred_at), item.amount != null ? money(item.amount, data.currency) : '', reviewLabels[item.code]].filter(Boolean).join(' · ')}</span>
          <p>{item.detail}</p>
        </div>
        {item.transaction_id && <LinkButton onClick={() => drilldown({ id: item.transaction_id }, item.occurred_at?.slice(0,7) || 'all')}>查看流水 ↗</LinkButton>}
      </li>)}
    </ul> : <Empty>当前范围没有待核对事项。</Empty>}
  </Section>;
}

function Modal({ title, children, busy = false }) {
  const ref = useRef(null);
  const { setEditor } = useWorkbench();
  useLayoutEffect(() => {
    const dialog = ref.current;
    dialog.showModal();
    dialog.querySelector('.wb-quick input, .wb-pending input, .wb-confirm-cancel')?.focus();
    return () => dialog.close();
  }, []);
  return <dialog aria-label={title} className="wb-dialog" ref={ref} onCancel={event => busy ? event.preventDefault() : setEditor(null)}>
    <div className="wb-section-head"><h2>{title}</h2><button className="wb-button" type="button" disabled={busy} onClick={() => setEditor(null)} aria-label="关闭">×</button></div>
    {children}
  </dialog>;
}

function FormSelect({ label, value, onChange, options, blank = '请选择', required = false }) {
  const entries = value && !options.some(item => item.id === value) ? [...options,{ id: value, label: value }] : options;
  return <label>{label}<select aria-label={label} value={value} onChange={event => onChange(event.target.value)} required={required}>
    <option value="">{blank}</option>
    {entries.map(({ id, label: name }) => <option key={id} value={id}>{name}</option>)}
  </select></label>;
}

export function TransactionEditor() {
  const { data, edit, setEditor, submit, loading, refresh } = useWorkbench();
  const row = edit.row;
  const [initial] = useState(() => ({
    date: row?.occurred_at?.slice(0,10) || today(), type: row?.type || 'expense',
    amount: row?.amount == null ? '' : String(row.amount),
    account: row?.account_id || row?.account || '', to_account: row?.to_account_id || row?.to_account || '',
    method: row?.method || '', category: row?.category || '',
    merchant: row?.merchant || '', note: row?.note || '',
  }));
  const [draft, setDraft] = useState(initial);
  const [revision, setRevision] = useState(data.revision);
  const [token, setToken] = useState(data.write_token);
  const [text, setText] = useState('');
  const [parsed, setParsed] = useState(null);
  const preview = parsed?.rows;
  const [duplicates, setDuplicates] = useState(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const operation = useRef(null);
  function resetCheck() {
    setParsed(null);
    setDuplicates(null);
    setError('');
  }
  const change = key => value => {
    resetCheck();
    setDraft(current => ({
      ...current, [key]: value, ...(key === 'type' && value !== 'transfer' ? { to_account: '' } : {}),
    }));
  };
  const accountOptions = data.options.accounts.filter(a => !a.archived || a.id === initial.account || a.id === initial.to_account).map(a => ({ id: a.id, label: a.name }));
  const additions = Object.fromEntries(Object.entries(draft).filter(([,value]) => value !== ''));
  const differences = Object.fromEntries(Object.entries(draft).filter(([key,value]) => value !== initial[key]));
  const valid = draft.date && positiveMoney(draft.amount) && (draft.type !== 'transfer' || (draft.account && draft.to_account && draft.account !== draft.to_account));
  const quick = !!text.trim();
  const stale = revision !== data.revision || token !== data.write_token;
  const needsAmount = preview?.some(item => !positiveMoney(String(item.amount)));
  const needsAccounts = preview?.some(item => item.needs_account || item.type === 'transfer' &&
    (!item.account || !item.to_account || item.account === item.to_account));
  const ready = !busy && !stale && (quick ? !needsAmount && !needsAccounts : valid && (!row || Object.keys(differences).length > 0));
  const partial = parsed?.can_save_clear && needsAmount && !needsAccounts &&
    preview.every(item => item.amount == null || positiveMoney(String(item.amount)));
  const clearCount = preview?.filter(item => positiveMoney(String(item.amount))).length;
  async function save(event, { distinct = false, saveClear = false } = {}) {
    event.preventDefault();
    if (saveClear ? !partial || stale || busy || duplicates : !ready || (duplicates && !distinct)) return;
    setBusy(true);
    setError('');
    if (quick && !preview) {
      try {
        const result = await api.preview(text);
        setParsed(result);
        setRevision(result.revision);
        setToken(result.write_token);
        if (result.revision !== data.revision || result.write_token !== data.write_token) refresh();
      } catch (err) {
        setError(err.message);
      } finally {
        setBusy(false);
      }
      return;
    }
    const fields = row ? differences : saveClear ? { text, save_clear: true } : quick ? { text } : { items: [additions] };
    const payload = { ...fields, expected_revision: revision };
    if (row && payload.date && row.occurred_at?.length > 10) {
      payload.occurred_at = payload.date + row.occurred_at.slice(10);
      delete payload.date;
    }
    if (token) payload.context_token = token;
    if (distinct) payload.allow_duplicate = true;
    const key = JSON.stringify(payload);
    if (operation.current?.key !== key) operation.current = { key, id: crypto.randomUUID() };
    payload.operation_id = operation.current.id;
    try {
      await submit(payload);
    } catch (err) {
      if (!row && err.code === 'likely_duplicate') setDuplicates(err.candidates);
      if (err.code === 'stale_revision') resetCheck();
      setError(err.message);
    } finally {
      setBusy(false);
    }
  }
  const title = row ? '编辑流水' : '新增流水';
  return <Modal title={title} busy={busy}>
    <form aria-label={title} onSubmit={save}>
      {!row && <div className="wb-quick">
        <label>一句话记账<input placeholder="例如，早餐 12，打车 36" value={text} disabled={busy}
          onChange={event => { resetCheck(); setText(event.target.value); }} /></label>
        {quick ? <button type="button" className="wb-link" disabled={busy} onClick={() => { resetCheck(); setText(''); }}>切换到表单</button>
          : <p className="wb-note">输入后先预览，也可以直接填下方表单。</p>}
      </div>}
      {quick ? preview && <ul className="wb-review" aria-label="入账预览">
        {preview.map((item, i) => <li key={i}><div>
          <strong>{item.advance ? '垫付' : types[item.type]} · {item.merchant || item.note || item.category}</strong>
          <span className="wb-subtext">{[item.occurred_at.slice(0, 10), item.category, item.account || '未指定账户', item.to_account].filter(Boolean).join(' · ')}</span>
          {item.account_reason && <span className="wb-subtext">{item.account_reason}</span>}
        </div><strong className="wb-number">{item.amount == null ? '缺少金额' : money(item.amount, data.currency)}</strong></li>)}
      </ul> : <div className="wb-form-grid">
        <label>日期<input type="date" required value={draft.date} onChange={e => change('date')(e.target.value)} /></label>
        <FormSelect label="性质" value={draft.type} onChange={change('type')} required options={Object.entries(types).filter(([id]) => id !== 'balance_adjustment').map(([id,label]) => ({ id, label }))} />
        <label>金额<input type="number" min="0.01" step="0.01" inputMode="decimal" required value={draft.amount} onChange={e => change('amount')(e.target.value)} /></label>
        <FormSelect label="账户" value={draft.account} onChange={change('account')} options={accountOptions} blank="未指定" required={draft.type === 'transfer'} />
        {draft.type === 'transfer' && <FormSelect label="转入账户" value={draft.to_account} onChange={change('to_account')} required options={accountOptions.filter(a => a.id !== draft.account)} />}
        <FormSelect label="方式" value={draft.method} onChange={change('method')} options={fallbackMethods} blank="未指定" />
        <FormSelect label="分类" value={draft.category} onChange={change('category')} options={named(data.options.entry_categories || data.options.categories)} blank="未指定" />
        <label>对方<input value={draft.merchant} onChange={e => change('merchant')(e.target.value)} /></label>
        <label className="wb-form-wide">备注<textarea rows={3} value={draft.note} onChange={e => change('note')(e.target.value)} /></label>
      </div>}
      {partial ? <p className="wb-note">可以补全金额后一起记，或先记金额明确的 {clearCount} 笔。其余 {preview.length - clearCount} 笔留在待补金额里。</p>
        : (needsAmount || needsAccounts) && <p role="alert" className="wb-status wb-error">
        {needsAmount && '请补充金额。'}{needsAccounts && '请写清付款账户，转账请写清转出和转入账户。'}
      </p>}
      {(error || stale) && <p role="alert" className="wb-status wb-error">
        {row && stale ? '账本已更新，请重新打开这笔流水后再编辑。' : error || '账本已更新，请重新核对。'}
      </p>}
      {duplicates && <div className="wb-status">
        {duplicates.map(item => <p key={item.id}>{dateLabel(item.occurred_at)} · {item.merchant || item.category} · {money(item.amount, data.currency)} {item.account}</p>)}
        {preview?.length > 1 && <p>整批尚未保存。请核对账本和输入中的相似记录，确实不同的请单独录入。</p>}
      </div>}
      <div className="wb-dialog-actions">
        {row && <button type="button" className="wb-button wb-delete" disabled={busy || stale || loading || !token}
          onClick={() => setEditor({ kind: 'delete', row })}>删除流水</button>}
        <button type="button" className="wb-button" disabled={busy} onClick={() => setEditor(null)}>
          {duplicates && !(preview?.length > 1) ? '同一笔，不再记' : '取消'}
        </button>
        {stale && !row ? <button type="button" className="wb-primary" disabled={loading} onClick={event => {
          event.preventDefault();
          resetCheck(); setRevision(data.revision); setToken(data.write_token);
        }}>保留草稿，重新核对</button> : duplicates ? !(preview?.length > 1) &&
          <button type="button" className="wb-primary" disabled={!ready} onClick={event => save(event, { distinct: true })}>确实是另一笔</button> :
          partial ? <button type="button" className="wb-primary" disabled={busy}
            onClick={event => save(event, { saveClear: true })}>先记明确的 {clearCount} 笔</button> :
          <button type="submit" className="wb-primary" disabled={!ready}>{busy ? '处理中…' :
            quick ? preview ? '确认记入 ' + preview.length + ' 笔' : '预览流水' : '保存流水'}</button>}
      </div>
    </form>
  </Modal>;
}

export function Confirmation() {
  const { data, edit, setEditor, submit, loading } = useWorkbench();
  const undo = edit.kind === 'undo';
  const rows = undo ? edit.undo.rows : [edit.row];
  const [request] = useState(() => ({
    expected_revision: data.revision, context_token: data.write_token, operation_id: crypto.randomUUID(),
    ...(undo ? { target_operation_id: edit.undo.operation_id, apply: true } : { confirm: true }),
  }));
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [conflict, setConflict] = useState(false);
  const stale = conflict || data.revision !== request.expected_revision || data.write_token !== request.context_token;
  async function confirm() {
    if (busy || loading || stale) return;
    setBusy(true);
    setError('');
    try {
      await submit(request);
    } catch (err) {
      setConflict(err.code === 'stale_revision');
      setError(err.message);
    } finally {
      setBusy(false);
    }
  }
  return <Modal title={undo ? '撤销本次操作' : '删除流水'} busy={busy}>
    <p>{undo ? edit.undo.message + '将撤销这次操作涉及的全部变更。' : '删除后，相关账户余额和统计会随之更新。'}</p>
    <ul className="wb-review">{rows.map(row => <li key={row.id}>
      <div><strong>{row.merchant || row.note || row.category || row.id}</strong>
        <span className="wb-subtext">{[dateLabel(row.occurred_at), types[row.type], row.account, row.id].filter(Boolean).join(' · ')}</span>
      </div>
      <strong className="wb-number">{money(row.amount, data.currency)}</strong>
    </li>)}</ul>
    {(stale || error) && <p role="alert" className="wb-status wb-error">
      {stale ? '账本已更新，请关闭此窗口并重新核对后再确认。' : error}
    </p>}
    <div className="wb-dialog-actions">
      <button type="button" className="wb-button wb-confirm-cancel" disabled={busy} onClick={() => setEditor(null)}>取消</button>
      <button type="button" className="wb-primary wb-danger" disabled={busy || loading || stale} onClick={confirm}>
        {busy ? '处理中…' : undo ? '确认撤销' : '确认删除'}
      </button>
    </div>
  </Modal>;
}

export function PendingEntries() {
  const { data, setEditor } = useWorkbench();
  if (!data?.pending_entries?.length) return null;
  return <section aria-label="待补金额" className="wb-status">
    {data.pending_entries.map(({ operation_id, pending }) => <div key={operation_id} className="wb-pending-row">
      <div><strong>{pending.length} 笔待补金额</strong>
        <p className="wb-subtext">{pending[0].occurred_at.slice(0, 10)} · {pending[0].note || pending[0].merchant}{pending.length > 1 && ' 等'}</p>
      </div>
      <button type="button" className="wb-button" onClick={() => setEditor({ kind: 'resume', operation_id })}>补填金额</button>
    </div>)}
  </section>;
}

export function PendingEditor() {
  const { data, edit, setEditor, submit } = useWorkbench();
  const items = data.pending_entries.find(item => item.operation_id === edit.operation_id)?.pending || [];
  const [amounts, setAmounts] = useState({});
  const [skips, setSkips] = useState({});
  const [token, setToken] = useState(data.write_token);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const operation = useRef(null);
  const answers = items.filter(({ line }) => skips[line] || amounts[line])
    .map(({ line }) => skips[line] ? { line, skip: true } : { line, amount: amounts[line] });
  const skipped = answers.filter(item => item.skip).length;
  const count = answers.length - skipped;
  const confirm = [count && '补记 ' + count + ' 笔', skipped && '跳过 ' + skipped + ' 笔'].filter(Boolean).join('，');
  const ready = !busy && answers.length > 0 && answers.every(item => item.skip || positiveMoney(item.amount));
  const stale = token !== data.write_token;
  async function save(event) {
    event.preventDefault();
    if (!ready || stale) return;
    const key = JSON.stringify(answers);
    if (operation.current?.key !== key) operation.current = { key, id: crypto.randomUUID() };
    setBusy(true);
    setError('');
    try {
      await submit({
        resume_operation: edit.operation_id, answers, operation_id: operation.current.id,
        context_token: token, expected_revision: data.revision,
      });
    } catch (err) {
      if (err.code === 'likely_duplicate') {
        const match = err.candidates[0];
        setError('本次未保存。发现相似流水 ' + dateLabel(match.occurred_at) + ' ' +
          (match.merchant || match.category) + ' ' + money(match.amount, data.currency) + '。请核对后再决定是否跳过。');
      } else setError(err.message);
    } finally {
      setBusy(false);
    }
  }
  return <Modal title="补填金额" busy={busy}>
    <form className="wb-pending" onSubmit={save}>
      {items.map(item => <div key={item.line} className="wb-pending-item">
        <label>
          <strong>{item.note || item.merchant}</strong>
          <span>{[item.occurred_at.slice(0, 10), types[item.type], item.category, item.account].filter(Boolean).join(' · ')}</span>
          <input type="number" min="0.01" step="0.01" inputMode="decimal" placeholder="填写金额" disabled={busy || !!skips[item.line]}
            aria-label={'第 ' + item.line + ' 笔金额'} value={amounts[item.line] || ''}
            onChange={event => { setError(''); setAmounts({ ...amounts, [item.line]: event.target.value }); }} />
        </label>
        <label className="wb-skip"><input type="checkbox" disabled={busy} checked={!!skips[item.line]}
          onChange={event => { setError(''); setSkips({ ...skips, [item.line]: event.target.checked }); }} />这笔不用记</label>
      </div>)}
      {skipped > 0 && <p className="wb-note">勾选的项目会从待补列表移除，不生成流水。</p>}
      {items.length > 1 && <p className="wb-note">留空且未勾选的项目可以下次再填。</p>}
      {!items.length ? <p role="status">这些项目已处理，请回到流水核对。</p>
        : (error || stale) && <p role="alert" className="wb-status wb-error">{error || '账本已更新，请重新核对剩余项目。'}</p>}
      <div className="wb-dialog-actions">
        <button type="button" className="wb-button" disabled={busy} onClick={() => setEditor(null)}>返回</button>
        {!!items.length && (stale ? <button type="button" className="wb-primary" onClick={event => {
          event.preventDefault(); setError(''); setToken(data.write_token);
        }}>已核对剩余项目</button> : <button type="submit" className="wb-primary" disabled={!ready}>
          {busy ? '处理中…' : confirm ? '确认' + confirm : '确认补记'}
        </button>)}
      </div>
    </form>
  </Modal>;
}

export function BudgetEditor() {
  const { data, edit, submit, setEditor } = useWorkbench();
  const [month, setMonth] = useState(edit.row ? edit.row.month || '' : data.month === 'all' ? data.months[0] || today().slice(0,7) : data.month);
  const [category, setCategory] = useState(edit.row?.category || '');
  const [amount, setAmount] = useState(edit.row ? String(edit.row.limit) : '');
  const [revision] = useState(data.revision);
  const [token] = useState(data.write_token);
  const operation = useRef(null);
  const stale = revision !== data.revision || token !== data.write_token;
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  async function save(event) {
    event.preventDefault();
    if (!positiveMoney(amount) || busy || stale) return;
    setBusy(true);
    setError('');
    try {
      const payload = { amount, ...(month && { month }), ...(category && { category }),
        expected_revision: revision, context_token: token };
      const key = JSON.stringify(payload);
      if (operation.current?.key !== key) operation.current = { key, id: crypto.randomUUID() };
      await submit({ ...payload, operation_id: operation.current.id });
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  }
  return <Modal title="设置预算" busy={busy}>
    <form aria-label="设置预算" onSubmit={save}>
      <div className="wb-form-grid">
        <FormSelect label="预算月份" value={month} onChange={setMonth} options={named([...new Set([today().slice(0,7), ...data.months])])} blank="通用预算" />
        <FormSelect label="预算分类" value={category} onChange={setCategory} options={named(data.options.entry_categories || data.options.categories)} blank="总支出" />
        <label>预算金额<input type="number" min="0.01" step="0.01" inputMode="decimal" required value={amount} onChange={e => setAmount(e.target.value)} /></label>
      </div>
      {(error || stale) && <p role="alert" className="wb-status wb-error">{error || '账本已更新。请重新打开记录后再保存。'}</p>}
      <div className="wb-dialog-actions"><button type="button" className="wb-button" disabled={busy} onClick={() => setEditor(null)}>取消</button>
        <button type="submit" className="wb-primary" disabled={!positiveMoney(amount) || busy || stale}>{busy ? '保存中…' : '保存预算'}</button></div>
    </form>
  </Modal>;
}
