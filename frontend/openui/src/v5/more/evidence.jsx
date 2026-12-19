import React, { useRef, useState } from 'react';
import * as api from '../../workbench-api.mjs';
import { types } from '../../workbench-panels.jsx';
import { Action, Dialog, Feedback, QueryInput, useTools, useView } from './shared.jsx';

const states = { new: '新增', linked: '关联', existing: '已有', source_only: '仅留凭据', excluded: '排除',
  group_match: '成组核对', review: '待核对' };

function dateLabel(value) {
  const time = value?.slice(11, 19);
  return value ? value.slice(0, 10) + (time && !['00:00:00', '23:59:59'].includes(time) ? ' ' + time : '') : '—';
}

export function Coverage() {
  const { data: { coverage }, text } = useTools();
  const [provider, select] = useState('');
  const providers = new Map(coverage.sources.map(row => [row.provider, row.label]));
  const rows = coverage.sources.filter(row => !provider || row.provider === provider);
  return <>
    <p>全账本已记录 {coverage.total} 笔流水{coverage.first && '，' + coverage.first + ' 至 ' + coverage.last}。流水日期不代表账单完整。</p>
    <label className="mt-inline">账单来源
      <select value={provider} onChange={event => select(event.target.value)}>
        <option value="">全部来源</option>
        {[...providers].map(([id, label]) => <option key={id} value={id}>{text(label)}</option>)}
      </select>
    </label>
    {rows.length ? <ul className="mt-list" aria-label="账单覆盖与关联">{rows.map(row =>
      <li key={row.id}>
        <div className="mt-between"><strong>{text(row.label)}</strong><span>原件 {row.count ?? '—'} 条</span></div>
        <p>{dateLabel(row.start)} 至 {dateLabel(row.end)}</p>
        <p>{Object.entries(row.reconciliation || {}).map(([state, count]) =>
          (states[state] || text(state)) + ' ' + count).join(' · ') || '暂无逐行核对记录'}</p>
        <Evidence source={row.provider}>查看{text(row.label)}来源流水</Evidence>
      </li>)}</ul> : <p className="mt-empty">暂无导入账单。</p>}
  </>;
}

export function Sources({ row }) {
  const { text } = useTools();
  return row.sources?.map((source, i) => <small key={i}>
    {text(source.label)}{source.ref && ' · ' + text(source.ref)}
  </small>);
}

function CategoryConfirmation({ row, issue, busy, setBusy }) {
  const { data, changed, refresh, privateMode } = useTools();
  const [category, setCategory] = useState('');
  const [confirming, setConfirming] = useState(false);
  const [error, setError] = useState('');
  const operation = useRef(null);
  const saving = useRef(false);
  const choices = (data.options.entry_categories || data.options.categories)
    .filter(name => !name.endsWith('（待分类）'));
  async function save() {
    if (!confirming || saving.current || !category || error) return;
    saving.current = true;
    setBusy(true);
    const payload = { category, expected_revision: data.revision, context_token: data.write_token,
      operation_id: operation.current };
    let receipt;
    try {
      receipt = await api.write({ kind: 'edit', row }, payload);
      if (!Number.isInteger(receipt.revision) || receipt.revision <= data.revision ||
          receipt.updated.category !== category) throw new Error();
    } catch (err) {
      setError(err.code === 'stale_revision' ? '账本已更新，请重新载入并核对这笔流水。' :
        '未能核实分类变更，请先重新载入核对，再决定是否重试。');
      setBusy(false);
      return;
    }
    changed(receipt);
  }
  if (privateMode) return <p>请先显示金额，再核对并确认分类。</p>;
  return <div className="mt-confirm">
    <strong>{issue.code === 'low_confidence' ? '确认分类' : '补充分类'}</strong>
    {!confirming ? <div className="mt-inline">
      <select aria-label="流水分类" value={category} onChange={event => setCategory(event.target.value)}>
        <option value="">选择分类</option>
        {choices.map(name => <option key={name} value={name}>{name}</option>)}
      </select>
      <Action disabled={!category} onClick={() => { operation.current = crypto.randomUUID(); setConfirming(true); }}>
        核对变更
      </Action>
    </div> : <>
      <p>将这笔流水的分类{row.category === category ? '确认为' : '从「' + (row.category || '未分类') + '」改为'}「{category}」。保存后会更新账本。</p>
      {error ? <Feedback error={error} retry={refresh} /> : <div className="mt-inline">
        <Action disabled={busy} onClick={() => setConfirming(false)}>取消</Action>
        <Action primary disabled={busy} onClick={save}>{busy ? '正在保存…' : '确认保存分类'}</Action>
      </div>}
    </>}
  </div>;
}

// IDs and source references can cross month boundaries. Resolve their actual dates before navigating.
export function EvidencePanel({ id, source, issue, busy, setBusy }) {
  const { data, navigate, amount, text, privateMode, refresh } = useTools();
  const [page, setPage] = useState(1);
  const [draft, setDraft] = useState('');
  const [query, setQuery] = useState('');
  const view = useView('all', data.revision, { page, ...(id ? { id } : {}), ...(source ? { source } : {}), query }, data.write_token);
  const rows = view.data?.transactions;
  if (view.data && view.data.write_token !== data.write_token) {
    return <Feedback error="账本已更新，请重新载入后核对。" retry={refresh} />;
  }
  return <>
    {!id && <form className="mt-inline" onSubmit={event => {
      event.preventDefault();
      setPage(1);
      setQuery(draft.trim());
    }}>
      <QueryInput name="query" type="search" aria-label="查找证据" placeholder="来源单号、流水编号或商户"
        value={draft} onChange={setDraft} />
      <Action type="submit" primary>查找</Action>
    </form>}
    <Feedback {...view} />
    {rows && <>
      {!id && <p role="status">全部月份{source && ' · ' + text(data.options.sources.find(item => item.id === source)?.label || '所选来源')} · {rows.total} 笔</p>}
      {!rows.total && <p className="mt-empty">{id ? '未找到关联流水，请重新核对来源。' : '没有符合条件的流水。'}</p>}
      <ul className="mt-list">{rows.rows.map(row => <li key={row.id}>
        <div className="mt-between">
          <strong>{text(row.merchant || row.category || '未分类')}</strong>
          <strong>{amount(row.amount)}</strong>
        </div>
        <p>{[dateLabel(row.occurred_at), types[row.type], text(row.category),
          text(row.account), row.to_account && '→ ' + text(row.to_account)].filter(Boolean).join(' · ')}</p>
        {row.note && !privateMode && <p>{row.note}</p>}
        <small>流水编号 {text(row.id) === row.id ? row.id : '••••'}</small>
        <Sources row={row} />
        {row.excluded_from_totals && <small>排除在收支之外</small>}
        <Action link disabled={busy} onClick={() => navigate('entries', {
          month: row.occurred_at.slice(0, 7), filters: { id: row.id },
        })}>查看流水</Action>
        {row.id === issue?.transaction_id && ['pending_category', 'low_confidence'].includes(issue.code) &&
          <CategoryConfirmation {...{ row, issue, busy, setBusy }} />}
      </li>)}</ul>
      {rows.pages > 1 && <div className="mt-between">
        <Action disabled={page <= 1} onClick={() => setPage(page - 1)}>上一页</Action>
        <span>第 {rows.page} / {rows.pages} 页</span>
        <Action disabled={page >= rows.pages} onClick={() => setPage(page + 1)}>下一页</Action>
      </div>}
    </>}
  </>;
}

export function Evidence({ children = '查看证据', ...props }) {
  const [open, setOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  return <>
    <Action link onClick={() => setOpen(true)}>{children}</Action>
    {open && <Dialog title="证据追溯" close={() => setOpen(false)} busy={busy}>
      <EvidencePanel {...props} busy={busy} setBusy={setBusy} />
    </Dialog>}
  </>;
}
