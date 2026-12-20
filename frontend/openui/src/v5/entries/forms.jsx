import React, { useState } from 'react';
import { allocationLabel, cents, decimal, editTime, labels, manualDefault, splitMode } from './fields.mjs';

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

function Account({ data, name, label, value, required, onChange, showIds }) {
  const selection = onChange ? { value, onChange } : { defaultValue: value || '' };
  return <label className="ve-account-select">{label}<select name={name} {...selection} required={required}>
    <option value="">未指定</option>
    {accountOptions(data, value, showIds)}
  </select></label>;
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

function Parts({ row, required, kind }) {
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
      <label>成员编号<input name="member_id" list="members" defaultValue={a.member_id} /></label>
      {a.kind === 'expense' ? <label className="ve-wide">支出确认日（留空按付款日）
        <input name="recognized_on" type="date" min={row.day} defaultValue={a.recognized_on || ''} />
      </label> : <input type="hidden" name="recognized_on" value="" />}
      <label>父单编号<input name="parent_tx" defaultValue={a.parent_tx} /></label>
      <label>父份编号<input name="parent_part" defaultValue={a.parent_part} /></label>
      <button type="button" className="ve-link" onClick={() => set(parts.filter(p => p !== a))}>移除此分项</button>
    </div>)}
  </section>;
}

function Transaction({ action, data, row }) {
  const [kind, change] = useState(row.kind || 'expense');
  const [category, setCategory] = useState(row.category || '');
  const reimbursement = kind === 'reimbursement';
  const recording = action === 'record';
  const partsOnly = ['settle', 'split'].includes(action);
  const simpleSplit = action === 'split' && splitMode(row) !== 'advanced';
  const [mode, setMode] = useState(() => recording && data.screen !== 'work_funds' ? 'cash' : splitMode(row));
  const advanced = action === 'settle' || (mode === 'advanced' && !reimbursement);
  const [retime, setRetime] = useState(!row.id);
  const [work, setWork] = useState(row.work_source || '');
  const [chosen, setChosen] = useState(recording ? undefined : row.account_id || '');
  const account = chosen ?? manualDefault(data, reimbursement ? 'income' : kind, advanced && work.trim());
  const source = <label>工作来源<input name="work_source" value={work} onChange={e => setWork(e.target.value)} /></label>;
  return <>
    {row.id && <label className="ve-wide">流水编号<input name="tx_id" readOnly value={row.id} /></label>}
    {!partsOnly && <>
      <label>性质<select name="kind" value={kind} onChange={e => {
        change(e.target.value);
        if (mode !== 'advanced') setMode('cash');
      }}>
        <option value="expense">支出</option><option value="income">收入</option>
        {recording && <option value="reimbursement">报销到账</option>}
        <option value="refund">退款</option><option value="transfer">转账</option>
      </select></label>
      <label>金额<input name="amount" inputMode="decimal" required defaultValue={decimal(row.cents)} /></label>
      {retime ? <label className="ve-wide">日期或完整时刻<input name="occurred_at" required
        placeholder="YYYY-MM-DD 或带时区的时刻" defaultValue={row.id ? editTime(row, data.tz) : data.today} /></label>
        : <button className="ve-wide" type="button" onClick={() => setRetime(true)}>保留原时刻 · 点此修改</button>}
      <Account data={data} name="account_id" label={kind === 'transfer' ? '转出账户' : chosen == null && account ? '账户（默认户）' : '账户'}
        value={account} onChange={e => setChosen(e.target.value)} required={kind === 'transfer'} />
      {kind === 'transfer' && <Account {...{ data }} label="转入账户" name="to_account_id" value={row.to_account_id} required />}
      {!account && kind !== 'transfer' && <p className="ve-wide ve-alert" role="status">未指定账户。这笔流水不会计入任何账户的账面余额。</p>}
      <label>分类<input name="category" readOnly={reimbursement} value={reimbursement ? '报销收入' : category}
        onChange={e => setCategory(e.target.value)} /></label>
      <label>商户<input name="merchant" defaultValue={row.merchant} /></label>
      <label className="ve-wide">备注<input name="note" defaultValue={row.note} /></label>
      {kind === 'refund' && recording && <label>原出款编号<input name="original_id" defaultValue={row.original_id} /></label>}
    </>}
    {reimbursement && <small className="ve-wide">按到账日计入报销收入，无需关联原支出。</small>}
    {(simpleSplit || (recording && !reimbursement)) && <>
      <label className={mode === 'partial' ? '' : 've-wide'}>记账方式{simpleSplit && ' · 原单 ' + decimal(row.cents) + ' 元'}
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
      {['partial', 'whole'].includes(mode) && <small className="ve-wide">走账金额只影响账户余额，不计入收支，无需核销。</small>}
    </>}
    {!partsOnly && <details className="ve-wide ve-original" open={advanced}>
      <summary>{recording ? '渠道、同日顺序与凭证' : '渠道、同日顺序与工作来源'}</summary>
      <div className="ve-grid">
        <label>渠道<input name="channel" defaultValue={row.channel} /></label>
        <label>同日顺序<input name="day_order" type="number" min="1" defaultValue={row.day_order} /></label>
        {recording ? <>
          <label>凭证域<input name="namespace" /></label><label>凭证号<input name="ref" /></label>
        </> : source}
      </div>
    </details>}
    {advanced && action !== 'edit' && source}
    {action === 'settle' && <label className="ve-wide">更正旧链接的依据（新增核销留空）
      <input name="evidence" placeholder="保留实际现金，只更正有证据的关联" />
    </label>}
    {advanced && action !== 'edit' && <Parts row={row} required={partsOnly} kind={kind} />}
  </>;
}

export function Fields({ action, data, row = {}, month, target }) {
  switch (action) {
    case 'link': return <>
      <label>流水编号<input name="tx_id" readOnly value={row.id} /></label>
      <label>凭证域<input name="namespace" required /></label><label>凭证号<input name="ref" required /></label>
    </>;
    case 'delete': return <label className="ve-wide">仅删除这笔流水<input readOnly name="id" value={row.id} /></label>;
    case 'undo': return <label className="ve-wide">待撤销的操作编号（恢复请填删除回执编号）
      <input name="target_op_id" required defaultValue={target} /></label>;
    case 'import': return <>
      <label className="ve-wide">来源标识<input name="provider" required placeholder="如 wechat" /></label>
      <label>发卡方标识<input name="issuer" placeholder="银行或卡流水号必填" /></label>
      <Account data={data} name="account_id" label="来源账户" showIds />
      <label className="ve-wide">来源时区<input name="source_tz" placeholder="如 Asia/Shanghai" /></label>
      <label className="ve-wide">账户映射（每行填账单名称=账户编号）<textarea name="accounts" /></label>
      <label className="ve-wide">本机账单<input type="file" name="file" required accept=".tsv,.csv" /></label>
    </>;
    case 'settings': return <>
      <label>成员编号<input name="member_id" required list="members" /></label>
      <label>成员名称<input name="name" required /></label>
    </>;
    case 'account': return <>
      <label>账户编号<input name="id" required defaultValue={row.id} readOnly={!!row.id} /></label>
      <label>账户名称<input name="name" required defaultValue={row.name} /></label>
      <label>类型<input name="type" required placeholder="bank / credit / cash" defaultValue={row.type} /></label>
      <label>用途<select name="role" defaultValue={row.role || 'household'}>
        <option value="household">家庭账户</option><option value="work">工作账户</option>
      </select></label>
      <label>持有人编号<input name="owner_id" list="members" defaultValue={row.owner_id} /></label>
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
      <label>分类（留空为总额）<input name="category" defaultValue={row.category} /></label>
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
    default: return <Transaction {...{ action, data, row }} />;
  }
}
