import React, { useLayoutEffect, useRef, useState } from 'react';
import { messages, previewRequest, confirmation, decide, duplicateOptions, missingTransfer, parseStatement,
  setWorkReceipt, workReceiptAccounts, write } from '../../workbench-api.mjs';
import { allocationLabel, configSummary, formPayload, decimal, labels, importOptions } from './fields.mjs';
import { Fields, WorkReceiptForm, useEntrySuggestions } from './forms.jsx';
import { Icon } from './ui.jsx';

const titles = { record: '记一笔', edit: '编辑流水', link: '补充凭证', delete: '删除流水', undo: '撤销操作 / 恢复',
  import: '导入账单', account: '设置账户', settings: '设置成员', budget: '设置预算', reconcile: '确认余额',
  split: '走账与分项', settle: '核销原单' };
const stats = { income: '收入', expense: '支出', refund: '退款', net: '结余', custody_open: '代管待核', owned: '家庭自有' };
const controls = ['count', 'income_cents', 'expense_cents', 'refund_cents', 'transfer_cents'];
const disposition = { new: '新增', existing: '已存在', link: '补证', skipped: '确认跳过', cancelled: '源端取消', pending: '待核' };

function Changes({ title, values, names = {} }) {
  return <div><strong>{title}</strong>
    {Object.entries(values || {}).map(([key, n]) => Number.isSafeInteger(n) && (key !== 'custody_open' || n !== 0) &&
      <small key={key}>{Object.hasOwn(names, key) ? names[key] : key}　{n > 0 ? '+' : ''}{decimal(n)}</small>)}</div>;
}

function ConfigChanges({ changes }) {
  if (!changes?.length) return null;
  return <table className="ve-diff" aria-label="配置变动">
    <thead><tr><th scope="col">配置</th><th scope="col">修改前</th><th scope="col">修改后</th></tr></thead>
    <tbody>{changes.map(configSummary).map(({ title, before, after }, i) => <tr key={i}>
      <th scope="row">{title}</th><td>{before}</td><td>{after}</td>
    </tr>)}</tbody>
  </table>;
}

function TransferAccount({ transfer, choose, busy }) {
  const { item, known, field, choices } = transfer;
  const incoming = field === 'to_account_id';
  const label = incoming ? '转入账户' : '转出账户';
  return <form onSubmit={event => {
    event.preventDefault();
    choose({ accountId: new FormData(event.currentTarget).get(field) });
  }}>
    <p>第 {item.row} 行 · {item.occurred_at} · {item.merchant || item.note} · {item.amount} 元</p>
    <p>已知{incoming ? '转出' : '转入'}账户为 {known.name} · {known.id}。</p>
    {choices.length ? <>
      <label>请依据凭证选择{label}
        <select name={field} required disabled={busy} defaultValue="">
          <option value="">请选择{label}</option>
          {choices.map(a => <option key={a.id} value={a.id}>{a.name} · {a.id}</option>)}
        </select>
      </label>
      <div className="ve-actions"><button type="submit" disabled={busy}>补全此行并重新预览</button></div>
    </> : <p>没有可选的{label}，请先核对账户设置。</p>}
  </form>;
}

function WorkReceipts({ payload, receipt, data, row, select, apply, busy }) {
  const linked = new Set(receipt.dispositions?.filter(d => ['link', 'existing'].includes(d.status)).map(d => d.row));
  const items = payload.items.filter(item => item.work_receipt ||
    (!linked.has(item.row) && workReceiptAccounts(item, data.accounts).length));
  if (!items.length) return null;
  const selected = items.find(item => item.row === row);
  return <section className="ve-split ve-work">
    <label>按工作款拆分（可选）
      <select name="work_row" value={row ?? ''} disabled={busy || !!selected}
        onChange={e => select(Number(e.target.value) || null)}>
        <option value="">选择一笔入账</option>
        {items.map(item => <option key={item.row} value={item.row}>
          第 {item.row} 行 · {item.amount} 元 · {item.merchant || item.note || item.occurred_at}
          {item.work_receipt && ' · 已选工作款'}
        </option>)}
      </select>
    </label>
    {items.filter(item => item.work_receipt).map(({ row, amount, work_receipt: work }) =>
      <small key={row}>第 {row} 行 · {work.source} · 实得 {work.earned} 元
        {Number(work.earned) < Number(amount) &&
          (work.remainder === 'neutral' ? ' · 余款走账' : ' · 余款代管')}</small>)}
    {selected && <WorkReceiptForm item={selected} accounts={workReceiptAccounts(selected, data.accounts)}
      members={data.settings?.members} busy={busy} apply={apply} cancel={() => select(null)} />}
  </section>;
}

function Receipt({ receipt, payload, accounts, onDecision, busy }) {
  const { conflicts, rows, dispositions, result_hash, balance_delta, allocation_delta, stats_delta } = receipt;
  const historical = receipt.historical_deletions_unverified;
  const months = Object.entries(stats_delta?.budgets || {}).sort(([a], [b]) => a.localeCompare(b));
  const { link, distinct } = duplicateOptions(payload.action);
  return <>
    {Number.isSafeInteger(historical) && historical > 0 && <p className="ve-alert" role="alert">
      迁移前有 {historical} 条删除记录缺少明细或发卡方，保存前请核对原账及凭证。
      {!!receipt.historical_deletion_rows?.length && <>本次需复核第 {receipt.historical_deletion_rows.join('、')} 行。</>}
    </p>}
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
      const migrated = code === 'deleted_match' && blocking_op_ids?.includes('init');
      const choose = decision => onDecision(conflict, decision);
      const transfer = missingTransfer(payload, conflict, accounts);
      let message = messages[code] || '请核对本次操作。';
      if (migrated) message = payload.action === 'import' ? '迁移前已删除，请核对并跳过此行。'
        : '凭证命中迁移前已删除的记录，请核对原账。';
      if (code === 'likely_duplicate' && !link) message = distinct
        ? '修改后与已有流水相似，请核对是否为不同交易。'
        : '本次操作可能产生重复流水，请先核对候选流水。';
      return <div role="alert" key={row ?? i} className="ve-alert">
        {row != null && '第 ' + row + ' 行 · '}{message} <small>{code}</small>
        <small>{conflict.tx_id} {conflict.part}</small>
        {transfer && <TransferAccount {...{ transfer, choose, busy }} />}
        {!migrated && !!blocking_op_ids?.length && <p>请依次处理 {blocking_op_ids.join(' → ')}</p>}
        {!!candidates?.length && <p>候选流水 {candidates.join('、')}</p>}
        {code === 'likely_duplicate' && distinct && !!candidates?.length && <div className="ve-actions">
          {link && candidates.map(id => <button key={id} type="button" disabled={busy} onClick={() => choose(id)}>关联 {id}</button>)}
          <button type="button" disabled={busy} onClick={() => choose('distinct')}>
            {link ? '与所列候选不同，另记' : '与所列候选不同，继续修改'}</button>
        </div>}
        {payload.action === 'import' && row != null && ['deleted_match','likely_duplicate'].includes(code) &&
          <button type="button" disabled={busy} onClick={() => choose('skip')}>确认跳过此行</button>}
      </div>;
    })}
    <ConfigChanges changes={receipt.config_changes} />
    <ul className="ve-review">{rows?.map((r, i) => <li key={i}>
      <div><strong>{payload.action === 'budget' ? (r.category || '总支出预算') : (r.merchant || r.note || r.name || r.category || titles[payload.action])}</strong>
        {r.category && (r.merchant || r.note) && <small>分类 · {r.category}</small>}
        <small>{payload.action === 'budget' ? (r.month || '每月模板') : <>{r.occurred_at || r.day} {r.id} {r.account_id} {r.to_account_id}</>}</small>
        {r.work_source && <small>工作来源 · {r.work_source}</small>}
        {r.day && r.kind !== 'transfer' && !r.account_id && ['record', 'edit', 'import'].includes(payload.action) &&
          <small className="ve-alert">未指定账户，这笔流水不计入账户余额。</small>}
        {r.allocations?.map(p => <small key={p.part}>{p.part} · {allocationLabel(r.kind, p.kind)} {decimal(p.cents)} {p.member_id}
          {p.recognized_on && ' · 支出确认日 ' + p.recognized_on}
          {p.parent_tx && ' ← ' + p.parent_tx + ' / ' + p.parent_part}</small>)}
        {r.refs?.map((ref, i) => <small key={i}>{ref.namespace} · {ref.ref}</small>)}</div>
      <b>{decimal(r.cents)}</b></li>)}</ul>
    <div className="ve-grid">
      <Changes title="账户变动" values={balance_delta} />
      <Changes title="分配变动" values={allocation_delta} names={labels} />
      <Changes title="统计变动" values={stats_delta} names={stats} />
      {months.map(([month, values]) => Object.values(values).some(Boolean) &&
        <Changes key={month} title={month + ' 支出变动'} values={values} names={{ '': '总支出' }} />)}
    </div>
    <details><summary>完整回执与逐项决定（金钱单位为分，输入金额为元）</summary>
      <pre>{JSON.stringify({ payload, receipt }, null, 2)}</pre>
    </details>
    {result_hash && <small>预览摘要 {result_hash}</small>}
  </>;
}

export function EntryDialog({ edit, month, onClose, onChanged, privateMode, loadedRevision }) {
  const { data, row } = edit;
  const suggestions = useEntrySuggestions(data, privateMode);
  const [action, setAction] = useState(edit.action);
  const [trial, setTrial] = useState(null);
  const [workRow, setWorkRow] = useState(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const dialog = useRef(null);
  const title = titles[action];
  const saved = trial?.receipt.saved === true;
  const pending = trial?.commit && !saved;
  const locked = busy || workRow != null;
  useLayoutEffect(() => {
    const el = dialog.current;
    el.showModal();
    return () => el.close();
  }, []);
  async function submit(build, confirm = false) {
    if (busy) return;
    setError('');
    setBusy(true);
    let payload, request;
    try {
      payload = await build();
      request = confirm ? trial.commit : previewRequest(data, payload, trial?.opId);
      const receipt = await write(request);
      setTrial({ payload, receipt, opId: request.op_id, commit: confirm ? null : confirmation(request, receipt) });
      setWorkRow(null);
      if (confirm) onChanged({ ...receipt, action });
    } catch (err) {
      if (payload && err.receipt) {
        setTrial({ payload, receipt: err.receipt, opId: request.op_id });
        setWorkRow(null);
      } else if (!payload && action === 'import' && err.receipt) {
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
    <header className="ve-dialog-head">
      <div className="ve-dialog-title">
        <h2>{title}</h2>
        {row?.id && <span className="ve-tx-chip" title={row.id}>{row.id}</span>}
      </div>
      {!trial && edit.action === 'edit' && (
        <label className="ve-mode-select">
          <span>操作</span>
          <select value={action} disabled={busy} onChange={e => choose(e.target.value)}>
            {['edit', 'split', 'link', 'delete'].map(k => <option key={k} value={k}>{titles[k]}</option>)}
            <optgroup label="高级"><option value="settle">{titles.settle}</option></optgroup>
          </select>
        </label>
      )}
      <button type="button" disabled={busy} aria-label="关闭" className="ve-link ve-dialog-close" onClick={onClose}>
        <Icon name="close" />
      </button>
    </header>
    {privateMode ? <p>请先显示金额再核对操作。</p> : <>
      {error && <p className="ve-alert" role="alert">{error}</p>}
      <form onSubmit={preview} autoComplete="off" hidden={!!trial}>
        <fieldset disabled={busy || !!trial} className="ve-grid">
          <Fields key={action} {...{ action, data, row, month, target: edit.target, suggestions }} />
        </fieldset>
        <div className="ve-actions">
          <button type="button" disabled={busy} onClick={onClose}>取消</button>
          <button type="submit" disabled={busy} className="ve-primary">
            {busy ? '正在试算…' : '预览'}
          </button>
        </div>
      </form>
      {trial && <>
        <div className={saved ? 've-success' : 've-preview'} role="status">
          <strong>{saved ? trial.receipt.replayed ? '已重放原回执，请核对后续状态' : '已保存' : '尚未保存'}</strong>
          <small>操作编号 {trial.receipt.op_id || trial.commit?.op_id} · 版本 {trial.receipt.revision ?? data.revision}</small>
        </div>
        {action === 'import' && !saved && <WorkReceipts {...trial} data={data} busy={busy} row={workRow}
          select={row => { setWorkRow(row); setError(''); }}
          apply={work => submit(() => setWorkReceipt(trial.payload, workRow, work, data.accounts))} />}
        <Receipt {...trial} accounts={data.accounts} busy={locked} onDecision={(conflict, decision) =>
          submit(() => decide(trial.payload, conflict, decision, data.accounts))} />
        <div className="ve-actions">
          {!saved && <button type="button" disabled={locked} onClick={() => choose(action)}>返回修改</button>}
          {pending && <button type="button" disabled={locked} className={action === 'delete' ? 've-danger' : 've-primary'}
            onClick={() => submit(() => trial.payload, true)}>
            {error ? '用原请求重试' : action === 'delete' ? '确认删除' : '确认保存'}</button>}
          {saved && <button type="button" className="ve-primary" onClick={onClose}
            disabled={loadedRevision != null && loadedRevision < trial.receipt.revision}>完成</button>}
        </div>
      </>}
    </>}
  </dialog>;
}
