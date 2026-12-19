// The live UI uses local JSON projections only. Never follow a redirect with ledger data.
const messages = {
  stale_revision: '账本已更新，请重新核对后保存。',
  likely_duplicate: '发现相似流水，本次尚未保存。',
  forbidden_origin: '请从本机账本页面重新打开。',
  confirmation_required: '本次操作未获确认，请重新核对。',
  'Cannot analyze a future month': '请选择本月或已结束的月份。',
};

async function request(path, { method = 'GET', body, signal, token } = {}) {
  const headers = {};
  if (token) headers['X-Ledger-Version'] = token;
  if (body) headers['Content-Type'] = 'application/json';
  let response;
  let result;
  try {
    response = await fetch('/api/' + path, {
      method, headers, body: JSON.stringify(body), signal, mode: 'same-origin', redirect: 'error',
    });
    result = await response.json();
  } catch (err) {
    if (signal?.aborted) throw err;
    throw new Error(body ? '未收到有效回执，请先核对账本再重试。' : '无法读取本地账本，请检查服务后重试。');
  }
  if (response.ok && result && !result.error) return result;
  const code = result?.error;
  let message = messages[code] || code || '操作失败，请重试。';
  if (response.status === 404 || response.status === 405) message = '当前本地服务不支持此操作，请更新服务。';
  if (String(code).startsWith('Multiple amounts found')) message = '有多个金额，请用逗号分开每笔交易。';
  throw Object.assign(new Error(message), { code, candidates: result?.candidates, status: response.status });
}

export const workbench = (params, signal, token) => request('view?' + params, { signal, token });
export const checkup = (month, deep) => request('checkup?' + new URLSearchParams(
  deep ? { deep: '1', limit: '100' } : { month },
));
export function analysis(name, params) {
  if (name === 'group') {
    const body = { ...Object.fromEntries(params), details: true };
    for (const key of ['include', 'exclude']) body[key] = params.getAll(key);
    return request('group', { method: 'POST', body });
  }
  return request('month-check?details=1&' + params);
}
export const bill = (month, signal) => request('bill?' + new URLSearchParams({ month }), { signal });
export const preview = text => request('record/preview', { method: 'POST', body: { text } });

export function previewSplits({ kind, row }, body) {
  return request('record/preview', { method: 'POST', body: kind === 'edit'
    ? { ...body, target: 'update', id: row.id } : { ...body, target: 'record' } });
}

export function onFundsPreview({ action, operation_id, ...fields }) {
  return request('record/preview', { method: 'POST', body: { ...fields, target: action } });
}

export async function onFundsCommit({ action, id, ...body }, previewResult) {
  if (previewResult?.saved !== false || previewResult.revision !== body.expected_revision ||
      previewResult.write_token !== body.context_token) {
    throw Object.assign(new Error(messages.stale_revision), { code: 'stale_revision' });
  }
  if (action === 'update_account' && id && previewResult.account?.id === id &&
      previewResult.account.role === body.role) {
    return request('accounts/' + encodeURIComponent(id), { method: 'PATCH', body });
  }
  if (action === 'record' || (action === 'update' && id)) {
    const receipt = await write(action === 'record' ? { kind: 'new' } : { kind: 'edit', row: { id } }, body);
    const actual = action === 'record' ? receipt.added[0] : receipt.updated;
    const expected = previewResult.rows?.[0];
    const links = expected?.custody_settlements;
    if (links?.length && actual?.occurred_at === expected.occurred_at &&
        actual.custody_settlements?.length === links.length &&
        links.every(({ incoming_id, split_id, amount }, index) => {
          const link = actual.custody_settlements[index];
          return link?.incoming_id === incoming_id && link.split_id === split_id && link.amount === amount;
        })) return receipt;
  }
  throw new Error('未能核实操作回执，请刷新账本后核对。');
}

export async function projection(name, data, signal) {
  const path = name === 'accounts' ? 'accounts' :
    'summary?' + new URLSearchParams({ month: data.month, compare: '1', yoy: '1' });
  const result = await request(path, { signal });
  if (!result.totals || (result.currency && result.currency !== data.currency)) {
    throw new Error('汇总数据与当前账本不匹配，请刷新后核对。');
  }
  // Legacy /summary has no version fields. New projections must match the displayed book.
  if ((result.revision != null && result.revision !== data.revision) ||
      (result.write_token != null && result.write_token !== data.write_token)) {
    throw new Error('账本已更新，请刷新后核对。');
  }
  return result;
}

export async function write(edit, body) {
  const transactions = 'transactions';
  if (!body.context_token || !body.operation_id || !Number.isInteger(body.expected_revision)) {
    throw new Error('缺少版本信息，请刷新账本后重试。');
  }
  if (['budget', 'new', 'resume'].includes(edit.kind)) {
    const path = { budget: 'budgets', new: 'record', resume: 'record/resume' }[edit.kind];
    const result = await request(path, { method: 'POST', body });
    const valid = edit.kind === 'budget' ? result.saved && result.budget?.id :
      Array.isArray(result.added) && result.count === result.added.length &&
      (edit.kind === 'new' ? result.count > 0 : result.continued_from === body.resume_operation);
    if (!valid || result.operation_id !== body.operation_id || !Number.isInteger(result.revision)) {
      throw new Error('未能核实操作回执，请刷新账本后核对。');
    }
    return result;
  }
  if (edit.kind === 'edit') {
    const result = await request(transactions + '/' + encodeURIComponent(edit.row.id), { method: 'PATCH', body });
    if (!result.saved || result.operation_id !== body.operation_id || result.updated?.id !== edit.row.id) {
      throw new Error('未能核实操作回执，请刷新账本后核对。');
    }
    return result;
  }
  const undo = edit.kind === 'undo';
  if (!(undo ? body.apply === true && body.target_operation_id : edit.kind === 'delete' && body.confirm === true && edit.row.id)) {
    throw new Error('缺少确认信息，请刷新账本后重试。');
  }
  const result = undo ? await request('undo', { method: 'POST', body }) :
    await request(transactions + '/' + encodeURIComponent(edit.row.id), { method: 'DELETE', body });
  if (result.operation_id !== body.operation_id || !Number.isInteger(result.revision) ||
      (undo ? !result.saved || result.target_operation_id !== body.target_operation_id : result.deleted?.id !== edit.row.id)) {
    throw new Error('未能核实操作回执，请刷新账本后核对。');
  }
  return result;
}
