import React, { useLayoutEffect, useRef, useState } from 'react';
import { money } from '../../workbench-panels.jsx';
import { Icon } from './icons.jsx';
import { workAccountIds } from './funds.jsx';
import { Allocation, OutgoingPicker, positive, useIncoming } from './outgoing.jsx';

const roles = { household: '家庭账户', work: '工作账户' };

// Compare exact cents against service-provided limits, without deriving balances.
function cents(value) {
  const [whole, fraction = ''] = String(value).split('.');
  return BigInt(whole + fraction.padEnd(2, '0'));
}

function Amount({ label, value, change }) {
  return <label>{label}
    <input required autoComplete="off" inputMode="decimal" value={value} onChange={event => change(event.target.value)} />
    {value && !positive(value) && <small role="alert">请输入大于零且最多两位小数的金额。</small>}
  </label>;
}

// The shell supplies both operations. Hold the exact validated request and its
// operation ID until the user edits again, including after a lost receipt.
export function FundsEditor({ initial, data, row, privateMode, preview, commit, saved, cancel, refresh }) {
  const dialog = useRef(null);
  const lock = useRef(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);
  const [review, setReview] = useState(null);
  const [mode, setMode] = useState('existing');
  const [type, setType] = useState('expense');
  const [toId, setToId] = useState('');
  const [selected, choose] = useState(null);
  const [accountId, setAccountId] = useState('');
  const [role, setRole] = useState('');
  const [date, setDate] = useState('');
  const [time, setTime] = useState('');
  const [total, setTotal] = useState('');
  const [note, setNote] = useState('');
  const [amount, setAmount] = useState('');
  const { incoming, error: sourceError } = useIncoming(initial, row);
  const existing = mode === 'existing';
  const transfer = type === 'transfer';
  const account = initial.accounts.find(item => item.id === accountId);
  const workIds = workAccountIds(initial);
  const currentRole = workIds.has(accountId) ? 'work' : 'household';
  const active = initial.accounts.filter(item => !item.archived);
  const destination = active.find(item => item.id === toId);
  const received = incoming?.occurred_at.slice(0, 10);
  const sameDay = date && date === received;
  const before = date && incoming && Date.parse(date + 'T' + (time || '12:00')) < Date.parse(incoming.occurred_at);
  const title = row ? '核销代管款' : '设置账户用途';
  const limitError = row && positive(amount) && (
    cents(amount) > cents(row.pending) ? '核销金额超过待转金额。' :
      existing && selected && cents(amount) > cents(selected.custody_remaining) ? '核销金额超过该笔出账的剩余可核销额。' :
      !existing && positive(total) && cents(amount) > cents(total) ? '核销金额超过实际出账金额。' : '');
  const newReady = account && account.id === incoming?.to_account_id && (!transfer || destination) &&
    date && !before && positive(total);
  const ready = row ? incoming && positive(amount) && !limitError && (existing ? selected : newReady)
    : account && role && role !== currentRole;
  const stale = !initial.write_token || !Number.isInteger(initial.revision) || initial.revision !== data?.revision ||
    initial.write_token !== data?.write_token || error?.code === 'stale_revision';
  const format = value => <b className="fa-money">{money(value, initial.currency)}</b>;
  const when = existing ? selected?.occurred_at.slice(0, 10) : date;

  useLayoutEffect(() => {
    const element = dialog.current;
    element.showModal();
    return () => element.close();
  }, []);
  useLayoutEffect(() => {
    dialog.current.scrollTop = 0;
    dialog.current.querySelector('select, [data-review]')?.focus();
  }, [review, incoming]);

  function request() {
    const guards = { expected_revision: initial.revision, context_token: initial.write_token,
      operation_id: crypto.randomUUID() };
    if (!row) return { ...guards, action: 'update_account', id: accountId, role };
    const link = { incoming_id: row.incoming_id, split_id: row.split_id, amount };
    // update_transaction appends this delta. Re-sending prior links is invalid.
    if (existing) return { ...guards, action: 'update', id: selected.id, custody_settlements: [link] };
    return { ...guards, action: 'record', items: [{
      type, account: accountId, amount: total, custody_settlements: [link], ...(transfer && { to_account: toId }),
      ...(time ? { occurred_at: date + 'T' + time } : { date }), ...(note.trim() && { note: note.trim() }),
    }] };
  }

  async function submit(event) {
    event.preventDefault();
    if (privateMode || lock.current || stale || !ready) return;
    lock.current = true;
    setBusy(true);
    setError(null);
    try {
      if (!review) {
        const body = request();
        const result = await preview(body);
        if (result?.saved !== false) {
          throw new Error('无法核实预览，请重新载入账本。');
        }
        if (result.revision !== initial.revision || (result.write_token != null && result.write_token !== initial.write_token)) {
          setError({ code: 'stale_revision' });
          return;
        }
        setReview({ body, result });
      } else {
        const receipt = await commit(review.body, review.result);
        const actual = existing ? receipt?.updated : receipt?.added?.[0];
        const valid = !row ? receipt?.saved && receipt.account?.id === accountId && receipt.account.role === role
          : existing ? receipt?.saved && actual?.id === selected.id : receipt?.added?.length === 1 && actual?.id;
        if (!valid || receipt.saved === false || receipt.operation_id !== review.body.operation_id ||
            !Number.isInteger(receipt.revision) || receipt.revision <= initial.revision ||
            (row && actual.occurred_at?.slice(0, 10) !== when)) {
          throw new Error('未能核实回执，请先核对账本或按原请求重试。');
        }
        saved(receipt, row && when);
      }
    } catch (err) {
      setError(err);
    } finally {
      lock.current = false;
      setBusy(false);
    }
  }

  const accountSelect = <label>{row ? '出账账户' : '选择账户'}
    <select required value={accountId} onChange={event => { setAccountId(event.target.value); setRole(''); }}>
      <option value="">请选择</option>
      {active.filter(item => !row || item.id === incoming?.to_account_id).map(item =>
        <option value={item.id} key={item.id}>{item.name}</option>)}
    </select>
  </label>;
  return <dialog ref={dialog} className="wf-editor" aria-label={title}
    onCancel={event => busy ? event.preventDefault() : cancel()}>
    <div className="fa-line">
      <h2>{title}</h2>
      <button type="button" aria-label="关闭" disabled={busy} onClick={cancel}><Icon name="close" /></button>
    </div>
    {privateMode ? <p>金额已隐藏，请关闭后重新打开。</p> : sourceError ? <p role="alert" className="fa-error">
      {sourceError.message}<button type="button" onClick={refresh}>重新载入</button>
    </p> : row && !incoming ? <p role="status">正在核对入账原单…</p> :
      <form onSubmit={submit}>
        {row && <div className="wf-original">
          <small>{incoming.occurred_at.slice(0, 19).replace('T', ' ')} 转入 {incoming.to_account || incoming.to_account_id}</small>
          <small>入账 {row.incoming_id} · 分项 {row.split_id}</small>
          {initial.work_funds.as_of} 待转 {format(row.pending)}
        </div>}
        {review ? <div className="wf-review" data-review="" tabIndex={-1}>
          <h3>确认预览</h3>
          {row ? <>
            <p>{existing ? '关联已有出账 · ' + selected.id : '新增一笔实际出账'}</p>
            <p>{when}{!existing && time && ' ' + time} · {existing ? selected.account || selected.account_id : account.name}
              {transfer && ' → ' + (existing ? selected.to_account || selected.to_account_id : destination.name)}</p>
            <p>实际出账 {format(existing ? selected.amount : total)}</p>
            {existing && <Allocation row={selected} currency={initial.currency} />}
            {!existing && note.trim() && <p>{note.trim()}</p>}
            <p>本次核销 {format(amount)}</p>
            {when > initial.work_funds.as_of && <small>出账晚于所选截至日，本期待转余额不会变化。</small>}
            <small>{existing ? '仅关联所选流水，不重复出账。' : '出账与核销一并保存。'}
              {transfer ? '转账不计入家庭支出。' : '仅核销部分不计入家庭支出。'}</small>
          </> : <p>{account.name} · {roles[currentRole]} → {roles[role]}</p>}
        </div> : <fieldset disabled={busy || stale} onChange={() => setError(null)}>
          {!row ? <>
            {accountSelect}
            <label>账户用途<select required value={role} onChange={event => setRole(event.target.value)} disabled={!account}>
              <option value="">{account ? '当前为' + roles[currentRole] : '请先选择账户'}</option>
              {Object.entries(roles).map(([key, name]) =>
                <option key={key} value={key} disabled={key === currentRole}>{name}</option>)}
            </select></label>
            <p className="fa-note">工作账户保留实账和核对记录，余额不计入家庭资产、负债和净资产。</p>
          </> : <>
            <div className="wf-method">
              <label>出账方式<select value={mode} onChange={event => { setMode(event.target.value); choose(null); }}>
                <option value="existing">选择已有出账</option>
                <option value="new">新增实际出账</option>
              </select></label>
              <label>出账类型<select value={type} onChange={event => {
                setType(event.target.value); choose(null); setToId('');
              }}>
                <option value="expense">支出</option>
                <option value="transfer">转回工作账户</option>
              </select></label>
            </div>
            {existing ? <OutgoingPicker key={type} data={initial} incoming={incoming} split={row}
              {...{ workIds, type, selected, choose, refresh }} /> : <>
              {accountSelect}
              {transfer && <label>转入工作账户<select required value={toId} onChange={event => setToId(event.target.value)}>
                <option value="">请选择</option>
                {active.filter(item => workIds.has(item.id)).map(item =>
                  <option value={item.id} key={item.id}>{item.name}</option>)}
              </select></label>}
              <label>实际出账日期<input required type="date" min={received} value={date} onChange={event => {
                setDate(event.target.value); setTime('');
              }} /></label>
              {sameDay && <label>实际出账时间（不填按中午 12 点）<input type="time" step="1" value={time}
                onChange={event => setTime(event.target.value)} /></label>}
              {before && <p role="alert" className="fa-error">出账不能早于入账，请核对实际时间。</p>}
              <Amount label="实际出账金额" value={total} change={setTotal} />
              <label>出账备注（选填）<input value={note} onChange={event => setNote(event.target.value)} /></label>
            </>}
            <Amount label="本次核销金额" value={amount} change={setAmount} />
            {limitError && <p role="alert" className="fa-error">{limitError}</p>}
            <p className="fa-note">可分次核销。请填写本笔出账中用于转交代管款的金额。</p>
          </>}
        </fieldset>}
        {(stale || error) && <p className="fa-error" role="alert">
          {stale ? '账本版本已变化，请重新载入后核对。' : error.message}
          <button type="button" disabled={busy} onClick={refresh}>重新载入</button>
        </p>}
        <div className="fa-actions">
          <button type="button" disabled={busy} onClick={cancel}>取消</button>
          {review && !stale && <button type="button" disabled={busy}
            onClick={() => { setReview(null); setError(null); }}>返回修改</button>}
          {!stale && <button type="submit" className="fa-primary" disabled={busy || !ready}>
            {busy ? '处理中…' : !review ? '预览' : row ? '确认核销' : '确认更改'}
          </button>}
        </div>
      </form>}
  </dialog>;
}
