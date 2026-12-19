import React, { useEffect, useLayoutEffect, useRef, useState } from 'react';
import * as api from '../../workbench-api.mjs';
import { Icon, Review, money } from './ui.jsx';
import { Fields, PendingFields, QuickPreview, formSubmission, initialFields, pendingSubmission, quickSubmission } from './forms.jsx';
import { SplitDetails, SplitEditor, TransferSummary, checkSplits, matchesSplits, splitFields, workTransfer } from './splits.jsx';

const titles = { new: '记一笔', edit: '编辑流水', delete: '删除流水', undo: '撤销本次操作', resume: '补填金额' };
const messages = {
  account_confirmation_required: '请核对付款账户。',
  transfer_confirmation_required: '请核对转账性质、分类和账户。',
  transfer_accounts_required: '请指定转出和转入账户。',
  repayment_confirmation_required: '请确认还款的转出和转入账户。',
  category_type_mismatch: '分类与流水性质不一致，请重新选择。',
  linked_transaction: '这笔流水有关联记录，请先核对关联流水。',
  operation_id_conflict: '操作编号已使用，请重新核对账本。',
  split_total_mismatch: '分项合计与转账金额不一致，请重新核对。',
  invalid_splits: '请核对各项用途、金额和收入成员。',
};

function Receipt({ result, currency }) {
  const { kind, receipt } = result;
  const message = {
    delete: '流水已删除。', undo: '本次操作已撤销。', edit: '流水已更新。',
    new: '已保存 ' + receipt.count + ' 笔流水。',
    resume: receipt.count ? '已补记 ' + receipt.count + ' 笔流水。' : '',
  }[kind];
  const totals = [['expense', '支出'], ['income', '收入']].filter(([key]) => receipt.batch_totals?.[key] > 0)
    .map(([key, label]) => label + ' ' + money(receipt.batch_totals[key], currency));
  return <div className="ve-success" role="status">
    <strong><Icon name="check" />{message}
      {!!receipt.skipped_lines?.length && '已跳过 ' + receipt.skipped_lines.length + ' 笔待补项目。'}
    </strong>
    {!!totals.length && !receiptRows(result).some(row => row.splits?.length) && <p>本批累计{totals.join('，')}。</p>}
    {!!receipt.pending?.length && <p>还有 {receipt.pending.length} 笔待补金额，可在流水页继续填写。</p>}
    {receipt.replayed && <p>已核实原记录，没有重复保存。</p>}
    {receipt.history?.state === 'pending' && <p>本地快照待重试，无需再次记账。</p>}
    {receipt.history?.state === 'queued' && <p>本地快照已排队。</p>}
    <small>账本版本 {receipt.revision} · 回执 {receipt.operation_id}</small>
  </div>;
}

function receiptRows({ receipt }) {
  return receipt.added || [receipt.updated || receipt.deleted].filter(Boolean);
}

function EntryReview({ rows, view, label, source }) {
  const { currency } = view;
  const single = rows.length === 1 && rows[0].splits?.length;
  return <>
    {single ? <TransferSummary row={{ ...source, ...rows[0] }} view={view} label={label} /> :
      <Review {...{ rows, currency, label }} />}
    {rows.map((row, i) => <SplitDetails key={row.id || i} row={row} currency={currency} />)}
  </>;
}

function hasVersion(data) {
  return Number.isInteger(data?.revision) && !!data.write_token;
}

export function EntryDialog({ edit, month, initialView, onStale, onChanged, onClose, navigate, privateMode, onPrivacyChange, refreshKey, previewSplits }) {
  const dialog = useRef(null);
  const lock = useRef(false);
  const operation = useRef(null);
  const [kind, setKind] = useState(edit.kind);
  const [view, setView] = useState(initialView);
  const [openingMonth] = useState(month);
  const [row, setRow] = useState(edit.row);
  const [initial, setInitial] = useState(() => initialFields(edit.row));
  // Keep user changes separate so a conflict can reload untouched fields from the new row.
  const [changes, setChanges] = useState({});
  const [answers, setAnswers] = useState({});
  const [text, setText] = useState('');
  const [original, setOriginal] = useState('');
  const [parts, setParts] = useState(null);
  const [splitConflict, setSplitConflict] = useState(false);
  const [preview, setPreview] = useState(null);
  const [duplicates, setDuplicates] = useState(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);
  const [checked, setChecked] = useState(refreshKey);
  const [conflict, setConflict] = useState(false);
  const [result, setResult] = useState(null);
  const stale = conflict || checked !== refreshKey;
  const quick = kind === 'new' && !!text.trim();
  const pending = view?.pending_entries?.find(item => item.operation_id === edit.operation_id)?.pending || [];
  const draft = { ...initial, ...changes };
  const previous = splitFields(row?.splits);
  const items = parts ?? previous;
  const splitting = !quick && ['new', 'edit'].includes(kind) && !!items.length;
  const splits = splitFields(items);
  const changedSplits = splitting && JSON.stringify(previous) !== JSON.stringify(splits);
  const eligible = workTransfer(view, draft) && (!row ||
    ['date', 'amount', 'type', 'account', 'to_account'].every(key => initial[key] === draft[key]));
  const check = splitting && checkSplits(items, draft.amount);
  const submission = quick ? quickSubmission(text, preview) : kind === 'resume' ?
    pendingSubmission(edit.operation_id, pending, answers) : formSubmission(row, initial, draft, changedSplits ? splits : null);
  if (original && !quick && kind === 'new') submission.fields.original = original;
  const reviewing = changedSplits && !!preview;
  const confirmed = kind === 'delete' || kind === 'undo';
  const saved = !!result && kind !== 'undo';
  const title = saved ? '操作回执' : reviewing ? '拆分预览' : titles[kind];
  const canOverride = duplicates && kind === 'new' && ((!quick && !changedSplits) || preview?.rows.length === 1);
  const ready = hasVersion(view) && !stale && !busy && (confirmed || submission.ready && !splitConflict &&
    (!original || changedSplits) && (!changedSplits || eligible && check.ready && !!previewSplits));

  useLayoutEffect(() => {
    const element = dialog.current;
    element.showModal();
    return () => element.close();
  }, []);
  useLayoutEffect(() => {
    const element = dialog.current;
    element.scrollTop = 0;
    element.querySelector('[data-focus], input:not(:disabled), select:not(:disabled)')?.focus();
  }, [kind, saved, privateMode, reviewing]);

  useEffect(() => {
    if (edit.kind !== 'new') return;
    const controller = new AbortController();
    api.workbench(new URLSearchParams({ month: openingMonth }), controller.signal).then(data => {
      if (!controller.signal.aborted) setView(data);
    }).catch(err => { if (!controller.signal.aborted) setError(err); });
    return () => controller.abort();
  }, [edit.kind, openingMonth]);

  function reset() {
    if (view) setError(null);
    setDuplicates(null);
    setPreview(null);
  }
  function change(key, value) {
    reset();
    const next = { ...changes, [key]: value };
    if ((key === 'type' && value !== 'transfer') || (key === 'account' && value === draft.to_account)) {
      next.to_account = '';
    }
    setChanges(Object.fromEntries(Object.entries(next).filter(([field, entry]) => entry !== initial[field])));
  }
  function changeParts(next) {
    reset();
    setParts(next);
    if (!next) setSplitConflict(false);
  }

  async function run(action) {
    if (lock.current) return;
    lock.current = true;
    setBusy(true);
    setError(null);
    try {
      await action();
    } catch (err) {
      if (err.code === 'stale_revision') {
        reset();
        setConflict(true);
        onStale?.();
        return;
      }
      if (err.code === 'likely_duplicate') setDuplicates(err.candidates || []);
      setError(err);
    } finally {
      setBusy(false);
      lock.current = false;
    }
  }

  function reload(nextKind) {
    run(async () => {
      const editing = nextKind === 'edit';
      const data = await api.workbench(new URLSearchParams(editing ? { month: 'all', id: row.id } : { month }));
      if (!hasVersion(data) || (nextKind === 'undo' && data.revision < result.receipt.revision))
        throw new Error('暂时无法核实账本版本，请重新载入。');
      if (editing) {
        const latest = data.transactions.rows.find(item => item.id === row.id);
        if (!latest) throw new Error('原流水已移除，请关闭窗口并核对账本。');
        if (!changedSplits) setParts(null);
        else setSplitConflict(JSON.stringify(previous) !== JSON.stringify(splitFields(latest.splits)));
        setInitial(initialFields(latest));
        setRow(latest);
      }
      reset();
      setView(data);
      setChecked(refreshKey);
      setConflict(false);
      setKind(nextKind);
    });
  }

  function parse() {
    if (!ready || (!quick && !changedSplits) || preview) return;
    run(async () => {
      const parsed = quick ? await api.preview(text) : await previewSplits({ kind, row }, {
        ...submission.fields, expected_revision: view.revision, context_token: view.write_token,
      });
      if (parsed?.needs_confirmation || parsed?.ready === false) throw new Error('待确认，请核对用途与金额后重新预览。');
      if (!hasVersion(parsed) || !Array.isArray(parsed.rows) || !parsed.rows.length) throw new Error('无法核实预览，请重新预览。');
      if (parsed.revision !== view.revision || parsed.write_token !== view.write_token) {
        setConflict(true);
        return;
      }
      if (changedSplits && (parsed.rows.length !== 1 || parsed.rows[0]?.needs_account || parsed.rows[0]?.needs_confirmation ||
          (row && parsed.rows[0]?.id !== row.id) || !matchesSplits(parsed.rows[0], draft, splits, view))) {
        throw new Error('待确认，预览与原单或拆分不一致，请重新核对。');
      }
      setPreview(parsed);
    });
  }

  function write(distinct = false) {
    if (!ready || ((quick || changedSplits) && !preview) || (duplicates && !(distinct && canOverride))) return;
    const fields = kind === 'delete' ? { confirm: true } :
      kind === 'undo' ? { apply: true, target_operation_id: result.receipt.operation_id } : submission.fields;
    const body = { ...fields, expected_revision: view.revision, context_token: view.write_token };
    if (distinct) body.allow_duplicate = true;
    const key = JSON.stringify([kind, body]);
    if (operation.current?.key !== key) operation.current = { key, id: crypto.randomUUID() };
    body.operation_id = operation.current.id;
    run(async () => {
      const receipt = await api.write({ kind, row }, body);
      const invalidSplit = changedSplits && ((kind === 'new' && receipt.count !== 1) ||
        !matchesSplits(kind === 'new' ? receipt.added[0] : receipt.updated, draft, splits, view));
      if (receipt.saved === false || !Number.isInteger(receipt.revision) || receipt.revision <= body.expected_revision || invalidSplit ||
          receipt.added?.some(item => !item.id || !item.occurred_at)) {
        throw new Error('未能核实操作回执，请刷新账本后核对。');
      }
      setResult({ kind, receipt });
      setKind('done');
      reset();
      onChanged(receipt);
    });
  }

  function close() {
    if (lock.current) return;
    onClose();
    if (saved && result.receipt.added?.length) {
      const months = new Set(result.receipt.added.map(item => item.occurred_at.slice(0, 7)));
      navigate('entries', { month: months.size === 1 ? [...months][0] : 'all', filters: {} });
    }
  }

  const status = <>
    {error && <p className="ve-alert" role="alert">{messages[error.code] || error.message}</p>}
    {stale && !saved && <div className="ve-alert" role="alert">
      账本已更新，请核对最新内容后再确认。
      <button type="button" className="ve-link" disabled={busy} onClick={() => reload(kind === 'delete' ? 'edit' : kind)}>
        {confirmed ? '重新核对' : '保留草稿，重新核对'}
      </button>
    </div>}
    {duplicates && <>
      <Review label="相似流水" rows={duplicates} currency={view.currency} />
      {preview?.rows.length > 1 && <small>整批尚未保存。请核对相似记录，确实不同的请单独录入。</small>}
      {kind === 'resume' && <small>本次未保存。请核对后再决定是否跳过。</small>}
    </>}
  </>;

  return <dialog className="ve-dialog" aria-label={title} ref={dialog}
    onCancel={event => { event.preventDefault(); close(); }}>
    <header><h2>{title}</h2><button type="button" className="ve-link" disabled={busy}
      aria-label="关闭" onClick={close}><Icon name="close" /></button></header>
    {privateMode ? <>
      <p>金额已隐藏。请先显示金额，再核对这笔操作。</p>
      <div className="ve-actions">
        <button type="button" data-focus="" onClick={close}>返回</button>
        <button type="button" className="ve-primary" onClick={() => onPrivacyChange(false)}>显示金额并继续</button>
      </div>
    </> : saved ? <>
      <Receipt result={result} currency={view.currency} />
      <EntryReview label="操作明细" rows={receiptRows(result)} view={view} source={row} />
      {status}
      <div className="ve-actions">
        {result.kind !== 'undo' && <button type="button" disabled={busy} onClick={() => reload('undo')}>撤销本次操作</button>}
        <button type="button" data-focus="" className="ve-primary" disabled={busy} onClick={close}>
          {result.receipt.added?.length ? '查看流水' : '完成'}
        </button>
      </div>
    </> : confirmed ? <>
      {kind === 'undo' ? <>
        <Receipt result={result} currency={view.currency} />
        <p>将撤销这次操作涉及的全部变更。</p>
      </> : <p>删除后，相关账户余额和统计会随之更新。</p>}
      <EntryReview label={title} rows={kind === 'undo' ? receiptRows(result) : [row]} view={view} source={row} />
      {status}
      <div className="ve-actions">
        <button type="button" data-focus="" disabled={busy} onClick={() => { reset(); setKind(kind === 'undo' ? 'done' : 'edit'); }}>取消</button>
        <button type="button" className="ve-danger" disabled={!ready} onClick={() => write()}>
          {kind === 'undo' ? '确认撤销' : '确认删除'}
        </button>
      </div>
    </> : <form aria-label={kind === 'new' ? '新增流水' : title} onSubmit={event => { event.preventDefault(); parse(); }}>
      {kind === 'new' && !splitting && !original && <label className="ve-quick">一句话记账
        <input placeholder="例如，早餐 12，打车 36" value={text} disabled={busy}
          onChange={e => { reset(); setText(e.target.value); }} />
      </label>}
      {!hasVersion(view) ? <>
        {error || view ? <button type="button" disabled={busy} onClick={() => reload(kind)}>重新载入</button> :
          <p role="status">正在载入账本…</p>}
        {view && <p role="alert">缺少版本信息，请重新载入。</p>}
      </> : <fieldset disabled={busy}>
        {kind === 'resume' ? pending.length ?
          <PendingFields items={pending} drafts={answers} change={(line, value) => { reset(); setAnswers({ ...answers, [line]: value }); }} />
          : <p role="status">这些项目已处理，请回到流水核对。</p>
          : quick ? <>
            {submission.confirmSplit && <p className="ve-alert" role="alert">待确认。请在表单中填写一笔转账并逐项拆分，避免重复记入总额和分项。</p>}
            <button type="button" className="ve-link" onClick={() => {
              if (submission.confirmSplit) setOriginal(text);
              reset();
              setText('');
            }}>切换到表单</button>
            {preview && !submission.confirmSplit && <QuickPreview preview={preview} submission={submission} currency={view.currency} />}
          </> : reviewing ? <>
            <EntryReview label="拆分预览" rows={preview.rows} view={view} source={row} />
            <small>仅转账变动余额。代管款不计家庭收支、预算或可用资金。</small>
            <button type="button" className="ve-link" onClick={reset}>返回修改</button>
          </> : <>
            {original && <small>原文 · {original}</small>}
            {original && !splitting && <small>请选择工作账户转入家庭账户，再添加用途。
              <button type="button" className="ve-link" onClick={() => { reset(); setText(original); setOriginal(''); }}>修改原文</button>
            </small>}
            {!row && !splitting && !original && <small>输入后先预览，也可以直接填下方表单。</small>}
            {!row && !!view.pending_entries?.length && !Object.keys(changes).length &&
              <button className="ve-link" type="button" onClick={() => {
                onClose();
                navigate('entries', { month, filters: {} });
              }}>去流水页补填金额</button>}
            {splitting && <TransferSummary label="原始转账" view={view} row={{ ...row, ...draft }} />}
            <Fields view={view} initial={initial} draft={draft} change={change} editing={!!row} changed={submission.changed} splitting={splitting} />
            {row?.splits?.length ? <details className="ve-original" open={splitConflict}>
              <summary>原单用途与关联转出</summary>
              <SplitDetails row={row} currency={view.currency} view={view} />
            </details> : row && <SplitDetails row={row} currency={view.currency} view={view} />}
            {splitConflict && <div role="alert" className="ve-alert">原单拆分已变化，请核对上方最新内容和下方草稿。
              <button type="button" onClick={() => changeParts(null)}>采用最新拆分</button>
              <button type="button" onClick={() => setSplitConflict(false)}>保留我的拆分</button>
            </div>}
            {(eligible || splitting) && <SplitEditor row={row} items={items} change={changeParts} check={check} view={view}
              hasTotal={!!draft.date && !!draft.amount}
              available={!!previewSplits} eligible={eligible} />}
          </>}
      </fieldset>}
      {status}
      <div className="ve-actions">
        {row && !reviewing && <button type="button" className="ve-remove" disabled={busy || stale || !hasVersion(view)}
          onClick={() => { reset(); setKind('delete'); }}>删除流水</button>}
        <button type="button" disabled={busy} onClick={close}>
          {canOverride ? '同一笔，不再记' : kind === 'resume' ? '返回' : '取消'}
        </button>
        {canOverride ? <button type="button" className="ve-primary" disabled={!ready} onClick={() => write(true)}>确实是另一笔</button>
          : submission.confirmSplit ? null
          : (quick || changedSplits) && !preview ? <button type="submit" className="ve-primary" disabled={!ready}>{quick ? '预览流水' : '预览拆分'}</button>
          : <button type="button" className="ve-primary" disabled={!ready || !!duplicates} onClick={() => write()}>
            {busy ? '处理中…' : reviewing ? '确认拆分' : submission.label || (row ? '确认修改' : '保存流水')}
          </button>}
      </div>
    </form>}
  </dialog>;
}
