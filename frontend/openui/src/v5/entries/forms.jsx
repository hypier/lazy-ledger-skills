import React, { useEffect, useState } from 'react';
import { query } from '../../workbench-api.mjs';
import { currencySymbol } from '../../money-display.mjs';
import { allocationLabel, cents, decimal, labels, manualDefault, shanghaiNowLocal, splitMode, toShanghaiDateTimeLocal } from './fields.mjs';
import { ComboField } from './ui.jsx';

const accountTypeSuggestions = [
  { value: 'bank', label: 'bank · 银行储蓄卡' },
  { value: 'credit', label: 'credit · 信用卡 / 借款' },
  { value: 'alipay', label: 'alipay · 支付宝' },
  { value: 'wechat', label: 'wechat · 微信支付' },
  { value: 'cash', label: 'cash · 现金' },
];

function rankValues(counts, seed = []) {
  const ordered = [...counts.entries()].sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0], 'zh-CN')).map(([k]) => k);
  const seen = new Set(ordered);
  for (const raw of seed) {
    const value = String(raw || '').trim();
    if (value && !seen.has(value)) {
      seen.add(value);
      ordered.push(value);
    }
  }
  return ordered;
}

function collectSuggestions(data, extraRows = []) {
  const merchants = new Map();
  const categories = new Map();
  const channels = new Map();
  const workSources = new Map();
  const namespaces = new Map();
  const bump = (map, value) => {
    const key = String(value || '').trim();
    if (key) map.set(key, (map.get(key) || 0) + 1);
  };
  const allRows = [...(data.transactions?.rows || []), ...extraRows];
  const seenIds = new Set();
  for (const row of allRows) {
    if (row.id) {
      if (seenIds.has(row.id)) continue;
      seenIds.add(row.id);
    }
    bump(merchants, row.merchant);
    bump(categories, row.category);
    bump(channels, row.channel || row.method);
    bump(workSources, row.work_source);
    for (const ref of row.refs || []) bump(namespaces, ref.namespace);
    for (const src of row.sources || []) bump(namespaces, src.label);
  }
  const seedCategories = [
    ...(data.options?.categories || []),
    ...Object.keys(data.monthly_report?.by_category || {}),
    ...Object.keys(data.monthly_report?.by_income_category || {}),
    ...Object.keys(data.by_category || {}),
  ];
  const seedChannels = [
    ...(data.options?.methods || []),
    '微信支付', '支付宝', '银行卡', '信用卡', '现金',
  ];
  const seedWork = (data.work_funds?.by_source || []).map(item => item.work_source);
  const members = Object.entries(data.settings?.members || {}).map(([id, name]) => {
    const text = typeof name === 'string' ? name : name?.name;
    return { value: id, label: text && text !== id ? `${text} · ${id}` : id };
  });
  return {
    categories: rankValues(categories, seedCategories),
    merchants: rankValues(merchants),
    channels: rankValues(channels, seedChannels),
    workSources: rankValues(workSources, seedWork),
    namespaces: rankValues(namespaces, data.options?.sources || []),
    members,
  };
}

export function useEntrySuggestions(data, privateMode) {
  const [extraRows, setExtraRows] = useState([]);
  useEffect(() => {
    if (privateMode || !data?.book_id || !Number.isSafeInteger(data.revision)) return;
    const controller = new AbortController();
    query('transactions', { limit: 300 }, data, controller.signal)
      .then(result => {
        if (!controller.signal.aborted && Array.isArray(result?.rows)) setExtraRows(result.rows);
      })
      .catch(() => {});
    return () => controller.abort();
  }, [data?.book_id, data?.revision, privateMode]);
  return collectSuggestions(data, extraRows);
}

function accountOptions(data, value, showIds) {
  const accounts = data.accounts.filter(a => !a.archived || a.id === value);
  const groups = data.account_balance_groups;
  const grouped = groups?.some(g => g.id === 'loans' && g.account_ids.length);
  const option = a => <option key={a.id} value={a.id}>{a.name}
    {(!grouped || showIds || accounts.some(b => b.id !== a.id && b.name === a.name)) && ' · ' + a.id}</option>;
  if (!grouped) return accounts.map(option);

  const remaining = new Map(accounts.map(a => [a.id, a]));
  const sections = new Map();
  for (const group of groups) {
    const label = ['other', 'family'].includes(group.id) ? '日常账户' : group.label;
    const rows = sections.get(label) || [];
    for (const id of group.account_ids) {
      if (remaining.has(id)) rows.push(remaining.get(id));
      remaining.delete(id);
    }
    if (rows.length) sections.set(label, rows);
  }
  // A previously selected archived account is outside the active balance groups.
  return <>
    {Array.from(sections, ([label, rows]) => <optgroup key={label} label={label}>{rows.map(option)}</optgroup>)}
    {Array.from(remaining.values(), option)}
  </>;
}

function Account({ data, name, label, badge, value, required, onChange, showIds, className = '' }) {
  const selection = onChange ? { value, onChange } : { defaultValue: value || '' };
  return <label className={'ve-account-select' + (className ? ' ' + className : '')}>
    <span className="ve-label-row">
      <span>{label}</span>
      {badge && <em className="ve-meta-badge">{badge}</em>}
    </span>
    <select name={name} {...selection} required={required}>
      <option value="">未指定</option>
      {accountOptions(data, value, showIds)}
    </select>
  </label>;
}

export function WorkReceiptForm({ item, accounts, members, apply, cancel, busy }) {
  const work = item.work_receipt;
  const fixed = item.account_id || item.to_account_id;
  const [amount, setAmount] = useState(work?.earned ?? item.amount);
  const [track, setTrack] = useState(!!work && work.remainder !== 'neutral');
  const [member, setMember] = useState(item.member_id || work?.member_id || '');
  let earned, remainder, warning;
  if (amount.trim()) {
    try {
      earned = cents(amount.trim());
      remainder = cents(item.amount) - earned;
      if (earned < 0 || remainder < 0) warning = '实得金额须在 0 元与本次入账金额之间。';
    } catch (err) { warning = err.message; }
  }
  function submit(event) {
    event.preventDefault();
    if (warning || earned == null || !accounts.length) return;
    const form = new FormData(event.currentTarget);
    apply({ source: form.get('work_source').trim(), earned: decimal(earned), remainder: track ? 'custody' : 'neutral',
      account_id: fixed || form.get('work_account'), ...(earned && member && { member_id: member }) });
  }
  return <form onSubmit={submit} autoComplete="off">
    <small>第 {item.row} 行 · {item.occurred_at} · {item.merchant || item.note} · 入账 {item.amount} 元</small>
    {accounts.length ? <fieldset className="ve-grid" disabled={busy}>
      <label className="ve-wide">收款家庭户
        <select name="work_account" defaultValue={fixed || work?.account_id || ''} disabled={!!fixed} required>
          {!fixed && <option value="">请选择收款家庭户</option>}
          {accounts.map(a => <option key={a.id} value={a.id}>{a.name} · {a.id}</option>)}
        </select>
      </label>
      <label className="ve-wide">工作来源
        <input name="work_source" defaultValue={work?.source ?? '工行工作款'} required pattern=".*\S.*" />
      </label>
      <label>实得金额（元）
        <input name="earned" inputMode="decimal" value={amount} onChange={e => setAmount(e.target.value)} required />
      </label>
      <label>所得成员（可选）
        <select name="work_member" value={earned ? member : ''} onChange={e => setMember(e.target.value)}
          disabled={!!item.member_id || !earned || !!warning}>
          <option value="">未分配</option>
          {item.member_id && !members?.[item.member_id] && <option value={item.member_id}>{item.member_id}</option>}
          {Object.entries(members || {}).map(([id, name]) =>
            <option key={id} value={id}>{typeof name === 'string' ? name : name.name}</option>)}
        </select>
      </label>
      {remainder > 0 && !warning && <label className="ve-wide">余款处理
        <select name="remainder" value={track ? 'custody' : 'neutral'} onChange={e => setTrack(e.target.value === 'custody')}>
          <option value="neutral">走账，不计收支</option>
          <option value="custody">代管，跟踪后续核销</option>
        </select>
      </label>}
      <small className="ve-wide" aria-live="polite">{warning || (remainder == null
        ? '填写计入收入的金额，整笔走账请填 0。'
        : '计入收入 ' + decimal(earned) + ' 元' + (remainder
          ? (track ? ' · 代管 ' : ' · 走账 ') + decimal(remainder) + ' 元' : ''))}</small>
    </fieldset> : <small>关联已有流水会保留原分配。可撤销本行工作款后重新核对。</small>}
    <div className="ve-actions">
      {work && <button type="button" className="ve-remove" disabled={busy}
        onClick={() => apply(null)}>撤销工作款并重新预览</button>}
      <button type="button" disabled={busy} onClick={cancel}>取消编辑</button>
      {!!accounts.length && <button type="submit" disabled={busy || !!warning || earned == null}
        className="ve-primary">应用并重新预览</button>}
    </div>
  </form>;
}

function Parts({ row, required, kind, suggestions }) {
  const [parts, set] = useState(() => row.allocations?.map((a, key) => ({ ...a, key })) || []);
  return <section className="ve-wide ve-split" aria-label="分配">
    <div className="ve-line"><strong>成员与工作款分配</strong>
      <button type="button" onClick={() => set([...parts, { key: crypto.randomUUID() }])}>添加分项</button></div>
    {!parts.length && <small>{required ? '请添加完整的分项。' : '普通收支可留空。未拆分转账仅用于内部划转或还款本金。'}</small>}
    {!!parts.length && <>
      <label>原单口径<select name="excluded_from_totals" required defaultValue={row.excluded_from_totals ?? ''}>
        <option value="">按实际用途选择</option><option value="0">包含家庭收支或个人退款</option>
        <option value="1">排除普通收支，所得与扣减按分项</option>
      </select></label>
      <small>代付、退公司指向原代管份。代付退款指向原代付份，另填原出款编号。金额填正数。</small>
    </>}
    {parts.map((a, i) => <div key={a.key} className="ve-grid">
      <label>分项编号<input name="part" required defaultValue={a.part ?? String(i + 1)} /></label>
      <label>用途<select name="purpose" required value={a.kind || ''}
        onChange={e => set(parts.map(p => p === a ? { ...p, kind: e.target.value } : p))}>
        <option value="">请选择</option>
        {Object.keys(labels).map(k => <option value={k} key={k}>{allocationLabel(kind, k)}</option>)}
      </select></label>
      <label>分项金额<input name="share" inputMode="decimal" required defaultValue={decimal(a.cents)} /></label>
      <ComboField name="member_id" label="成员编号" defaultValue={a.member_id || ''}
        options={suggestions.members} placeholder="选择或输入成员" />
      {a.kind === 'expense' ? <label className="ve-wide">支出确认日（留空按付款日）
        <input name="recognized_on" type="date" min={row.day} defaultValue={a.recognized_on || ''} />
      </label> : <input type="hidden" name="recognized_on" value="" />}
      <label>父单编号<input name="parent_tx" defaultValue={a.parent_tx} /></label>
      <label>父份编号<input name="parent_part" defaultValue={a.parent_part} /></label>
      <button type="button" className="ve-link" onClick={() => set(parts.filter(p => p !== a))}>移除此分项</button>
    </div>)}
  </section>;
}

const treatmentNames = { cash: '按实际收付', whole: '整笔走账', partial: '部分走账', advanced: '高级分配' };

function Transaction({ action, data, row, suggestions }) {
  const [kind, change] = useState(row.kind || 'expense');
  const [category, setCategory] = useState(row.category || '');
  const reimbursement = kind === 'reimbursement';
  const recording = action === 'record';
  const partsOnly = ['settle', 'split'].includes(action);
  const simpleSplit = action === 'split' && splitMode(row) !== 'advanced';
  const [mode, setMode] = useState(() => recording && data.screen !== 'work_funds' ? 'cash' : splitMode(row));
  const advanced = action === 'settle' || (mode === 'advanced' && !reimbursement);
  const [work, setWork] = useState(row.work_source || '');
  const [chosen, setChosen] = useState(recording ? undefined : row.account_id || '');
  const account = chosen ?? manualDefault(data, reimbursement ? 'income' : kind, advanced && work.trim());
  const [initialLocal] = useState(() => row.id ? toShanghaiDateTimeLocal(row) : shanghaiNowLocal(data.today));
  const showSeconds = initialLocal.length > 16;
  const dateOnlyOrigin = !!(row.id && row.at_us == null);
  const secondaryHint = [
    mode !== 'cash' && recording && treatmentNames[mode],
    row.channel,
    row.day_order != null && '序 ' + row.day_order,
    row.work_source,
  ].filter(Boolean).join(' · ');
  const moreOpenDefault = advanced || (recording && (data.screen === 'work_funds' || mode !== 'cash'));
  const source = <ComboField name="work_source" label="工作来源" value={work} onChange={setWork}
    options={suggestions.workSources} placeholder="选择或输入工作来源" />;
  const symbol = currencySymbol(data.currency);
  const flowAttr = kind === 'reimbursement' ? 'income' : kind;

  const treatmentControl = (simpleSplit || (recording && !reimbursement)) && <div className={mode === 'partial' ? 've-wide ve-row ve-row-sec-split' : 've-wide ve-treatment-block'}>
    <label>记账方式{simpleSplit && ' · 原单 ' + decimal(row.cents) + ' 元'}
      <select name="treatment" value={mode} onChange={e => setMode(e.target.value)}>
        <option value="cash">按实际收付</option>
        {['income', 'expense'].includes(kind) && <>
          <option value="whole">整笔走账</option>
          <option value="partial">部分走账</option>
        </>}
        <option value="advanced">高级分配</option>
      </select>
    </label>
    {mode === 'partial' && <label>走账金额（元）<input name="pass_through" inputMode="decimal" required
      defaultValue={decimal(row.allocations?.find(a => a.kind === 'neutral')?.cents)} /></label>}
    {['partial', 'whole'].includes(mode) && <small className="ve-wide ve-field-hint">走账金额只影响账户余额，不计入收支，无需核销。</small>}
  </div>;

  const dateTimeField = <label className="ve-datetime-field">
    <span className="ve-label-row">
      <span>日期与时间</span>
      <em className="ve-tz-badge" title="东八区 Asia/Shanghai (UTC+8)">东八区</em>
    </span>
    <input name="occurred_at" type="datetime-local" step={showSeconds ? 1 : undefined}
      required defaultValue={initialLocal} />
    {row.id && <input type="hidden" name="occurred_at_original" value={initialLocal} />}
    {dateOnlyOrigin && <small className="ve-field-hint">原记录仅含日期，未改时间将保留原口径</small>}
  </label>;

  return <>
    {row.id && <input type="hidden" name="tx_id" value={row.id} />}
    {!partsOnly && <>
      <div className="ve-wide ve-hero-fields" data-flow={flowAttr}>
        <label className="ve-amount-field">金额
          <span className="ve-amount-wrap">
            <span className="ve-currency" aria-hidden="true">{symbol}</span>
            <input name="amount" inputMode="decimal" required placeholder="0.00"
              defaultValue={decimal(row.cents)} autoFocus={!row.id} />
          </span>
        </label>
        <label className="ve-kind-field">性质
          <select name="kind" value={kind} onChange={e => {
            change(e.target.value);
            if (mode !== 'advanced') setMode('cash');
          }}>
            <option value="expense">支出</option>
            <option value="income">收入</option>
            {recording && <option value="reimbursement">报销到账</option>}
            <option value="refund">退款</option>
            <option value="transfer">转账</option>
          </select>
        </label>
      </div>

      <div className="ve-wide ve-row ve-row-content">
        <ComboField name="category" label="分类" readOnly={reimbursement} categoryIcons
          value={reimbursement ? '报销收入' : category} onChange={setCategory}
          options={suggestions.categories} placeholder="搜索或输入分类" />
        <ComboField name="merchant" label="商户" defaultValue={row.merchant || ''}
          options={suggestions.merchants} placeholder="搜索或输入商户 / 对方" />
      </div>

      {kind === 'transfer' ? <>
        <div className="ve-wide ve-row ve-row-transfer">
          <Account data={data} name="account_id" label="转出账户"
            value={account} onChange={e => setChosen(e.target.value)} required />
          <Account {...{ data }} label="转入账户" name="to_account_id" value={row.to_account_id} required />
        </div>
        <div className="ve-wide ve-row ve-row-transfer-meta">
          {dateTimeField}
          <label className="ve-note-field">备注
            <input name="note" defaultValue={row.note} placeholder="补充说明（可选）" />
          </label>
        </div>
      </> : <>
        <div className="ve-wide ve-row ve-row-meta">
          <Account data={data} name="account_id" label="账户"
            badge={chosen == null && account ? '默认户' : ''}
            value={account} onChange={e => setChosen(e.target.value)} />
          {dateTimeField}
        </div>
        {!account && <p className="ve-wide ve-alert" role="status">未指定账户。这笔流水不会计入任何账户的账面余额。</p>}
        {reimbursement && <small className="ve-wide ve-field-hint">按到账日计入报销收入，无需关联原支出。</small>}
        {kind === 'refund' && recording ? <div className="ve-wide ve-row ve-row-note-pair">
          <label className="ve-note-field">备注
            <input name="note" defaultValue={row.note} placeholder="补充说明（可选）" />
          </label>
          <label className="ve-minor-field">原出款编号（可选）
            <input name="original_id" defaultValue={row.original_id} placeholder="如关联原支出可填写" />
          </label>
        </div> : <label className="ve-wide ve-note-field">备注
          <input name="note" defaultValue={row.note} placeholder="补充说明（可选）" />
        </label>}
      </>}
    </>}
    {partsOnly && simpleSplit && treatmentControl}
    {!partsOnly && <details className="ve-wide ve-original ve-more-options" open={moreOpenDefault || undefined}>
      <summary>
        <span>{recording ? '更多选项（记账方式 / 渠道 / 凭证）' : '更多选项（渠道 / 同日顺序 / 工作来源）'}</span>
        {secondaryHint && <em className="ve-summary-tag">{secondaryHint}</em>}
      </summary>
      <div className="ve-secondary-grid">
        {recording ? <>
          {!reimbursement && treatmentControl}
          <div className="ve-row ve-row-sec-channel">
            <ComboField name="channel" label="渠道" defaultValue={row.channel || ''}
              options={suggestions.channels} placeholder="选择或输入渠道" />
            <label>同日顺序<input name="day_order" type="number" min="1" defaultValue={row.day_order} placeholder="可选" /></label>
          </div>
          <div className="ve-row ve-row-sec-ref">
            <ComboField name="namespace" label="凭证域" options={suggestions.namespaces} placeholder="如 wechat / bank" />
            <label>凭证号<input name="ref" placeholder="可选" /></label>
          </div>
        </> : <div className="ve-row ve-row-sec-edit">
          <ComboField name="channel" label="渠道" defaultValue={row.channel || ''}
            options={suggestions.channels} placeholder="选择或输入渠道" />
          <label>同日顺序<input name="day_order" type="number" min="1" defaultValue={row.day_order} placeholder="可选" /></label>
          {source}
        </div>}
      </div>
    </details>}
    {advanced && action !== 'edit' && source}
    {action === 'settle' && <label className="ve-wide">更正旧链接的依据（新增核销留空）
      <input name="evidence" placeholder="保留实际现金，只更正有证据的关联" />
    </label>}
    {advanced && action !== 'edit' && <Parts row={row} required={partsOnly} kind={kind} suggestions={suggestions} />}
  </>;
}

export function Fields({ action, data, row = {}, month, target, suggestions = { categories: [], merchants: [], channels: [], workSources: [], namespaces: [], members: [] } }) {
  switch (action) {
    case 'link': return <>
      <label className="ve-wide">流水编号<input name="tx_id" readOnly value={row.id} /></label>
      <ComboField name="namespace" label="凭证域" required options={suggestions.namespaces} placeholder="如 wechat / bank" />
      <label>凭证号<input name="ref" required /></label>
    </>;
    case 'delete': return <label className="ve-wide">仅删除这笔流水<input readOnly name="id" value={row.id} /></label>;
    case 'undo': return <label className="ve-wide">待撤销的操作编号（恢复请填删除回执编号）
      <input name="target_op_id" required defaultValue={target} /></label>;
    case 'import': return <>
      <ComboField name="provider" label="来源标识" required className="ve-wide" options={suggestions.namespaces} placeholder="如 wechat / alipay / bank" />
      <label>发卡方标识<input name="issuer" placeholder="银行或卡流水号必填" /></label>
      <Account data={data} name="account_id" label="来源账户" showIds />
      <label className="ve-wide">来源时区<input name="source_tz" defaultValue="Asia/Shanghai" placeholder="如 Asia/Shanghai" /></label>
      <label className="ve-wide">账户映射（每行填账单名称=账户编号）<textarea name="accounts" /></label>
      <label className="ve-wide">本机账单<input type="file" name="file" required accept=".tsv,.csv" /></label>
    </>;
    case 'settings': return <>
      <ComboField name="member_id" label="成员编号" required options={suggestions.members} placeholder="选择或输入编号" />
      <label>成员名称<input name="name" required /></label>
    </>;
    case 'account': return <>
      <label>账户编号<input name="id" required defaultValue={row.id} readOnly={!!row.id} /></label>
      <label>账户名称<input name="name" required defaultValue={row.name} /></label>
      <ComboField name="type" label="类型" required defaultValue={row.type || ''} options={accountTypeSuggestions} placeholder="bank / credit / cash" />
      <label>用途<select name="role" defaultValue={row.role || 'household'}>
        <option value="household">家庭账户</option><option value="work">工作账户</option>
      </select></label>
      <ComboField name="owner_id" label="持有人编号" defaultValue={row.owner_id || ''} options={suggestions.members} placeholder="可选" />
      <label>核对组<input name="recon_group" defaultValue={row.recon_group} /></label>
      <label>默认账户设置<select name="default"><option value="">保留现有默认户</option>
        <option value="yes">设为默认户</option></select></label>
      <label>期初余额<input name="opening" required defaultValue={decimal(row.opening_cents ?? 0)} /></label>
      <label>期初状态<select name="opening_confirmed" defaultValue={row.opening_confirmed ?? 0}>
        <option value="0">未确认</option><option value="1">已确认</option>
      </select></label>
    </>;
    case 'budget': return <>
      <label className="ve-wide">预算月份（留空为每月模板）<input type="month" name="month" defaultValue={month} /></label>
      <ComboField name="category" label="分类（留空为总额）" categoryIcons defaultValue={row.category || ''}
        options={suggestions.categories} placeholder="搜索或选择分类" />
      <label>额度<input name="amount" inputMode="decimal" required defaultValue={decimal(row.cents ?? row.limit_cents)} /></label>
    </>;
    case 'reconcile': {
      const archived = data.accounts.filter(a => a.archived);
      const choice = a => <div className="ve-answer" key={a.id}>
        <label><input name="accounts" value={a.id} type="checkbox" />{a.name}
          {data.accounts.some(other => other.id !== a.id && other.name === a.name) && ' · ' + a.id}
        </label>
      </div>;
      return <>
        <p className="ve-wide">仅记录确认事实。合核请勾选所有相关账户，账面金额保持不变。</p>
        {data.account_balance_groups.filter(g => g.accounts.length).map(group =>
          <fieldset key={group.id} className="ve-wide ve-account-group">
            <legend>{group.label}</legend>
            <div className="ve-grid">{group.accounts.map(choice)}</div>
          </fieldset>)}
        {archived.length > 0 && <details className="ve-wide ve-original">
          <summary>归档账户 · {archived.length} 个</summary>
          {archived.map(choice)}
        </details>}
        <label>核对日期<input name="observed_on" type="date" required defaultValue={data.today} /></label>
        <label>确认余额<input name="amount" required /></label>
      </>;
    }
    default: return <Transaction {...{ action, data, row, suggestions }} />;
  }
}
