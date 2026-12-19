// A query never supplies a path. Keep every read and every retry on this origin.
export const messages = {
  invalid_mode: '只允许先预览再确认。', confirmation_required: '请先预览并确认本次操作。',
  result_hash_required: '缺少预览摘要，请重新预览。', result_mismatch: '试算已变化，请重新预览。',
  stale_revision: '账本已更新，请刷新后重新预览。', op_id_conflict: '操作编号已使用，请重新核对原回执。',
  invalid_time: '请核对日期、时刻和时区。', invalid_amount: '金额须精确到分。',
  invalid_allocation: '请核对各份用途、金额与归属。', invalid_reference: '请核对引用的账户、成员、原单和分项。',
  likely_duplicate: '有相似流水，请逐笔确认关联或另记。', source_conflict: '凭证冲突，请核对来源和原单。',
  deleted_match: '命中已删除流水，请跳过该行或先撤销删除。', tx_not_found: '未找到目标流水。',
  settlement_exists: '已有核销，请先撤销后续操作。', refund_exists: '已有退款，请先处理退款。',
  undo_conflict: '原单或凭证已变化，无法直接恢复。', dependency_exists: '存在关联，请按提示逆序撤销。',
  route_mismatch: '请核对原始账户、对方与工作来源。', invalid_order: '请核对实际先后顺序，同日可填写有依据的序号。',
  settlement_exceeded: '超过当时可用的代管款。', pay_not_found: '请指定原代付及分项。',
  refund_exceeded: '超出可退金额。', control_mismatch: '源笔数或金额不一致，整批未写入。',
  invalid_request: '请核对必填项、字段和格式。', forbidden_origin: '请从本机账本页面重新打开。',
  busy: '账本正忙，请稍后用原请求重试。', unsafe_path: '仅允许指定的隔离库。', read_only: '仅允许读取。',
};

function error(code) {
  return Object.assign(new Error(messages[code] || '本机服务未能核实请求。'), { code });
}

async function request(path, { body, signal, file, options } = {}) {
  const upload = file != null;
  const post = upload || body != null;
  let response, result;
  try {
    response = await fetch('/api/' + path, {
      method: post ? 'POST' : 'GET', signal, mode: 'same-origin', referrerPolicy: 'same-origin', redirect: 'error', cache: 'no-store',
      headers: post ? {
        ...(options && { 'X-Ledger-Options': encodeURIComponent(JSON.stringify(options)) }),
        'Content-Type': upload ? 'application/octet-stream' : 'application/json' } : {},
      body: upload ? file : JSON.stringify(body),
    });
    result = await response.json();
  } catch (err) {
    if (signal?.aborted) throw err;
    throw new Error(post ? '未收到有效回执，请用原请求重试。' : '无法读取本地账本。');
  }
  if (result?.conflicts?.length) throw Object.assign(error(result.conflicts[0].code), { receipt: result });
  if (!response.ok || !result || result.error) throw error(result?.error);
  return result;
}

export async function session(signal) {
  const meta = await request('session', { signal });
  if (!meta.book_id || !Number.isSafeInteger(meta.revision)) throw error('invalid_request');
  return { ...meta, settings: typeof meta.settings === 'string' ? JSON.parse(meta.settings) : meta.settings };
}

export async function query(view, filters, meta, signal) {
  const result = await request('query?' + new URLSearchParams({ view, ...filters }), { signal });
  if (result.revision !== meta.revision) throw error('stale_revision');
  return result.data;
}

export function parseStatement(file, provider, options) {
  const format = file.name.split('.').at(-1).toLowerCase();
  return request('parse?' + new URLSearchParams({ provider, format }), { file, options });
}

// The kernel derives candidate IDs from the operation ID and the row position.
// A decision within this batch needs a fresh preview with those same IDs.
export function previewRequest({ book_id, revision }, payload, opId = crypto.randomUUID()) {
  return { ...payload, book_id, expected_revision: revision, op_id: opId, mode: 'preview', dry_run: true };
}

export function confirmation(preview, receipt) {
  if (preview.mode !== 'preview' || preview.dry_run !== true || receipt.saved !== false ||
      receipt.op_id !== preview.op_id || receipt.revision !== preview.expected_revision ||
      !Array.isArray(receipt.conflicts) || receipt.conflicts.length || !receipt.result_hash?.trim()) {
    throw error('result_hash_required');
  }
  return { ...preview, mode: 'confirm', dry_run: false, confirm: true, result_hash: receipt.result_hash };
}

export async function write(body) {
  if (!['preview', 'confirm'].includes(body.mode)) throw error('invalid_mode');
  const receipt = await request('write', { body });
  if (body.mode === 'preview') confirmation(body, receipt);
  else if (receipt.saved !== true || receipt.op_id !== body.op_id || !Number.isSafeInteger(receipt.revision) ||
           !Array.isArray(receipt.conflicts) || receipt.conflicts.length || receipt.result_hash !== body.result_hash) {
    throw new Error('提交回执不完整，请核对操作编号并用原请求重试。');
  }
  return receipt;
}

export function duplicateOptions(action) {
  const link = action === 'record' || action === 'import';
  return { link, distinct: link || action === 'edit' };
}

// Parsing checks the source text. Recheck the route because an earlier decision
// in this same preview may already have supplied the other transfer account.
export function workReceiptAccounts(item, accounts) {
  if (item?.work_receipt_eligible !== true || item.skip || item.source_cancelled || item.link_to ||
      item.source_type !== 'income' || item.allocations || item.work_source ||
      !(item.kind === 'income' && !item.to_account_id || item.kind === 'transfer' && !item.account_id)) return [];
  const fixed = item.account_id || item.to_account_id;
  return accounts.filter(a => a.role === 'household' && !a.archived && !['credit', 'credit_card'].includes(a.type)
    && (!fixed || fixed === a.id));
}

export function setWorkReceipt(payload, row, value, accounts) {
  const copy = structuredClone(payload);
  const item = copy.action === 'import' && copy.items.find(i => i.row === row);
  if (!item) throw error('invalid_request');
  if (value == null) {
    if (!item.work_receipt) throw error('invalid_request');
    // A candidate for a work receipt may not match the original transfer.
    delete item.work_receipt;
    delete item.link_to;
    delete item.distinct_from;
  } else {
    if (!workReceiptAccounts(item, accounts).some(a => a.id === value.account_id)) throw error('invalid_reference');
    item.work_receipt = value;
  }
  return copy;
}

export function missingTransfer(payload, conflict, accounts = []) {
  if (payload.action !== 'import' || conflict.code !== 'route_mismatch' || !Number.isInteger(conflict.row)) return null;
  const item = payload.items.find(i => i.row === conflict.row);
  if (item?.kind !== 'transfer' || item.skip || item.source_cancelled || item.work_receipt ||
      !!item.account_id === !!item.to_account_id) return null;
  const active = accounts.filter(a => !a.archived);
  const known = active.find(a => a.id === (item.account_id || item.to_account_id));
  if (!known) return null;
  const field = item.account_id ? 'to_account_id' : 'account_id';
  return { item, field, known, choices: active.filter(a => a.id !== known.id) };
}

// Bind each decision to exactly one source row. No blanket duplicate override.
export function decide(payload, conflict, decision, accounts) {
  const copy = structuredClone(payload);
  if (conflict.code === 'route_mismatch') {
    const transfer = missingTransfer(copy, conflict, accounts);
    if (!transfer?.choices.some(a => a.id === decision?.accountId)) throw error('invalid_reference');
    transfer.item[transfer.field] = decision.accountId;
    return copy;
  }
  const item = conflict.row == null
    ? copy.items?.length === 1 && copy.items[0]
    : copy.action === 'import' ? copy.items?.find(i => i.row === conflict.row)
      : copy.items?.[conflict.row - 1];
  if (!item) throw error('invalid_request');
  const { link, distinct } = duplicateOptions(copy.action);
  const previous = item.distinct_from || [];
  delete item.link_to;
  delete item.distinct_from;
  delete item.skip;
  if (decision === 'skip' && copy.action === 'import') {
    delete item.work_receipt;
    item.skip = true;
  } else if (distinct && decision === 'distinct' && conflict.candidates?.length) {
    item.distinct_from = [...new Set([...previous, ...conflict.candidates])];
  } else if (link && conflict.candidates?.includes(decision)) item.link_to = decision;
  else throw error('invalid_reference');
  return copy;
}

export { workbench, projection } from './workbench-view.mjs';
