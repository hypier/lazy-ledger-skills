import React, { useLayoutEffect, useRef, useState } from 'react';
import { messages, previewRequest, confirmation, decide, parseStatement, write } from '../../workbench-api.mjs';
import { formPayload, decimal, labels, importOptions } from './fields.mjs';
import { Fields } from './forms.jsx';
import { Icon } from './ui.jsx';

const titles = { record: '记一笔', edit: '编辑流水', link: '补充凭证', delete: '删除流水', undo: '撤销操作 / 恢复',
  import: '导入账单', account: '设置账户', settings: '设置成员', budget: '设置预算', reconcile: '确认余额',
  split: '分配原单', settle: '核销原单' };
const stats = { income: '收入', expense: '支出', refund: '退款', net: '结余', custody_open: '代管待核', owned: '家庭自有' };
const controls = ['count', 'income_cents', 'expense_cents', 'refund_cents', 'transfer_cents'];
const disposition = { new: '新增', existing: '已存在', link: '补证', skipped: '确认跳过', cancelled: '源端取消', pending: '待核' };

function Changes({ title, values, names = {} }) {
  return <div><strong>{title}</strong>
    {Object.entries(values || {}).map(([key, n]) => Number.isSafeInteger(n) &&
      <small key={key}>{names[key] || key}　{n > 0 ? '+' : ''}{decimal(n)}</small>)}</div>;
}

function Receipt({ receipt, payload, onDecision, busy }) {
  const { conflicts, rows, dispositions, result_hash, balance_delta, allocation_delta, stats_delta } = receipt;
  return <>
    {payload.action === 'import' && <div className="ve-transfer-summary">
      <strong>源文件 {payload.items.length} 行</strong>
      {controls.some(k => payload.controls?.[k] == null) && <p>仅核行，部分控制数未核</p>}
      {controls.map((key, i) => <small key={key}>{['笔数', '收入', '支出', '退款', '转账'][i]}　
        {payload.controls?.[key] == null ? '未核' : i ? decimal(payload.controls?.[key]) : payload.controls?.[key]}</small>)}
      <small>文件摘要 {payload.file_hash}</small>
      {payload.items.filter(item => item.source_cancelled).map(item =>
        <small key={item.row}>第 {item.row} 行 · {item.source_type} · 源端取消</small>)}
      {dispositions?.map((d, i) => <small key={i}>第 {d.row} 行 · {disposition[d.status] || d.status} {d.id}</small>)}
    </div>}
    {conflicts?.map((conflict, i) => {
      const { code, row, candidates, blocking_op_ids } = conflict;
      const choose = decision => onDecision(conflict, decision);
      return <div role="alert" key={i} className="ve-alert">
        {row != null && '第 ' + row + ' 行 · '}{messages[code] || '请核对本次操作。'} <small>{code}</small>
        <small>{conflict.tx_id} {conflict.part}</small>
        {!!blocking_op_ids?.length && <p>请依次处理 {blocking_op_ids.join(' → ')}</p>}
        {!!candidates?.length && <p>候选流水 {candidates.join('、')}</p>}
        {code === 'likely_duplicate' && !!candidates?.length && <div className="ve-actions">
          {candidates.map(id => <button key={id} type="button" disabled={busy} onClick={() => choose(id)}>关联 {id}</button>)}
          <button type="button" disabled={busy} onClick={() => choose('distinct')}>与所列候选不同，另记</button>
        </div>}
        {payload.action === 'import' && row != null && ['deleted_match','likely_duplicate'].includes(code) &&
          <button type="button" disabled={busy} onClick={() => choose('skip')}>确认跳过此行</button>}
      </div>;
    })}
    <ul className="ve-review">{rows?.map((r, i) => <li key={i}>
      <div><strong>{r.merchant || r.note || r.name || titles[payload.action]}</strong>
        <small>{r.occurred_at || r.day} {r.id} {r.account_id} {r.to_account_id}</small>
        {r.allocations?.map(p => <small key={p.part}>{p.part} · {labels[p.kind]} {decimal(p.cents)} {p.member_id}
          {p.parent_tx && ' ← ' + p.parent_tx + ' / ' + p.parent_part}</small>)}
        {r.refs?.map((ref, i) => <small key={i}>{ref.namespace} · {ref.ref}</small>)}</div>
      <b>{decimal(r.cents)}</b></li>)}</ul>
    <div className="ve-grid">
      <Changes title="账户变动" values={balance_delta} />
      <Changes title="分配变动" values={allocation_delta} names={labels} />
      <Changes title="统计变动" values={stats_delta} names={stats} />
    </div>
    <details><summary>完整回执与逐项决定（金钱单位为分，输入金额为元）</summary>
      <pre style={{ whiteSpace: 'pre-wrap', overflowWrap: 'anywhere' }}>{JSON.stringify({ payload, receipt }, null, 2)}</pre>
    </details>
    {result_hash && <small>预览摘要 {result_hash}</small>}
  </>;
}

export function EntryDialog({ edit, month, onClose, onChanged, privateMode, loadedRevision }) {
  const { data, row } = edit;
  const [action, setAction] = useState(edit.action);
  const [trial, setTrial] = useState(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const dialog = useRef(null);
  const title = titles[action];
  const saved = trial?.receipt.saved === true;
  const pending = trial?.commit && !saved;
  useLayoutEffect(() => {
    const el = dialog.current;
    el.showModal();
    return () => el.close();
  }, []);
  async function submit(build, confirm = false) {
    if (busy) return;
    setError('');
    setBusy(true);
    let payload;
    try {
      payload = await build();
      const request = confirm ? trial.commit : previewRequest(data, payload);
      const receipt = await write(request);
      setTrial({ payload, receipt, commit: confirm ? null : confirmation(request, receipt) });
      if (confirm) onChanged({ ...receipt, action });
    } catch (err) {
      if (payload && err.receipt) setTrial({ payload, receipt: err.receipt });
      else if (!payload && action === 'import' && err.receipt) {
        const row = err.receipt.conflicts[0]?.row;
        const hint = err.code === 'invalid_reference' ? '银行或卡流水号须明确发卡方标识。' : '';
        setError((row != null ? '第 ' + row + ' 行 · ' : '') + hint + err.message + ' ' + err.code);
      } else setError(err.message);
    } finally {
      setBusy(false);
      dialog.current?.scrollTo(0, 0);
    }
  }
  function preview(e) {
    e.preventDefault();
    if (trial) return;
    const form = new FormData(e.currentTarget);
    submit(async () => action === 'import'
      ? { action, ...await parseStatement(form.get('file'), form.get('provider').trim(), importOptions(form)) }
      : formPayload(action, form, data, row));
  }
  function choose(next) {
    setAction(next);
    setTrial(null);
    setError('');
  }
  return <dialog className="ve-dialog" aria-label={title} ref={dialog}
    onCancel={e => busy ? e.preventDefault() : onClose()}>
    <header><h2>{title}</h2>
      <button type="button" disabled={busy} aria-label="关闭" className="ve-link" onClick={onClose}><Icon name="close" /></button>
    </header>
    {privateMode ? <p>请先显示金额再核对操作。</p> : <>
      {error && <p className="ve-alert" role="alert">{error}</p>}
      {!trial && edit.action === 'edit' && <label>操作<select value={action} disabled={busy} onChange={e => choose(e.target.value)}>
        {['edit', 'link', 'split', 'settle', 'delete'].map(k => <option key={k} value={k}>{titles[k]}</option>)}
      </select></label>}
      <form onSubmit={preview} autoComplete="off" hidden={!!trial}>
        <fieldset disabled={busy || !!trial} className="ve-grid">
          <datalist id="members">{Object.entries(data.settings?.members || {}).map(([id, name]) =>
            <option key={id} value={id}>{typeof name === 'string' ? name : name.name}</option>)}</datalist>
          <Fields key={action} {...{ action, data, row, month, target: edit.target }} />
        </fieldset>
        <div className="ve-actions"><button type="submit" disabled={busy} className="ve-primary">
          {busy ? '正在试算…' : '预览'}</button></div>
      </form>
      {trial && <>
        <div className="ve-success" role="status">
          <strong>{saved ? trial.receipt.replayed ? '已重放原回执，请核对后续状态' : '已保存' : '尚未保存'}</strong>
          <small>操作编号 {trial.receipt.op_id || trial.commit?.op_id} · 版本 {trial.receipt.revision ?? data.revision}</small>
        </div>
        <Receipt {...trial} busy={busy} onDecision={(conflict, decision) =>
          submit(() => decide(trial.payload, conflict, decision))} />
        <div className="ve-actions">
          {!saved && <button type="button" disabled={busy} onClick={() => choose(action)}>返回修改</button>}
          {pending && <button type="button" disabled={busy} className={action === 'delete' ? 've-danger' : 've-primary'}
            onClick={() => submit(() => trial.payload, true)}>
            {error ? '用原请求重试' : action === 'delete' ? '确认删除' : '确认保存'}</button>}
          {saved && <button type="button" className="ve-primary" onClick={onClose}
            disabled={loadedRevision != null && loadedRevision < trial.receipt.revision}>完成</button>}
        </div>
      </>}
    </>}
  </dialog>;
}
