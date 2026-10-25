'use strict';
const $ = id => document.getElementById(id);
const labels = {expense: '支出', income: '收入', transfer: '转账', refund: '退款'};
const signs = {expense: '−', income: '+', refund: '+', transfer: '↔ '};
const storage = {get(key) {try {return sessionStorage.getItem(key);} catch {return null;}}, set(key, value) {try {sessionStorage.setItem(key, value);} catch {}}, remove(key) {try {sessionStorage.removeItem(key);} catch {}}};
const hash = new URLSearchParams(location.hash.slice(1));
if (hash.get('token') && hash.get('token') !== storage.get('ledger-token')) storage.remove('ledger-pending');
let token = hash.get('token') || storage.get('ledger-token') || '';
if (token) storage.set('ledger-token', token);
if (hash.has('token')) history.replaceState(null, '', location.pathname);
let state, formContext, editing = null, selected = null, dirty = false, busy = false, pageNumber = 1, lastOperation = null;
let pending = null, loadSequence = 0;
try {pending = JSON.parse(storage.get('ledger-pending') || 'null');} catch {storage.remove('ledger-pending');}

function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}
function money(value) {
  const symbol = {CNY: '¥', USD: '$', EUR: '€', GBP: '£', JPY: '¥'}[state?.currency] || `${state?.currency || ''} `;
  return symbol + String(value);
}
function notice(message, error = false) {
  $('notice').textContent = message;
  $('notice').className = 'notice' + (error ? ' error' : '');
  $('notice').hidden = !message;
}
async function api(route, body) {
  const controller = new AbortController();
  const timeout = setTimeout(() => controller.abort(), 15000);
  try {
    const response = await fetch('/api/' + route, {method: body ? 'POST' : 'GET',
      headers: {'X-Ledger-Token': token, ...(body ? {'Content-Type': 'application/json'} : {})},
      body: body ? JSON.stringify(body) : undefined, signal: controller.signal, cache: 'no-store'});
    const result = await response.json();
    if (!response.ok) {const error = new Error(result.message); error.code = result.error; throw error;}
    return result;
  } catch (error) {
    if (!error.code) {error.code = 'connection'; error.message = '暂时无法连接网站服务。请检查服务是否仍在运行，再重试。';}
    throw error;
  } finally {clearTimeout(timeout);}
}
function day(date = new Date()) {
  return `${date.getFullYear()}-${String(date.getMonth() + 1).padStart(2, '0')}-${String(date.getDate()).padStart(2, '0')}`;
}
function month() {
  const now = new Date();
  $('start').value = day(new Date(now.getFullYear(), now.getMonth(), 1));
  $('end').value = day(new Date(now.getFullYear(), now.getMonth() + 1, 0));
}
function options(id, values, first) {
  const select = $(id), previous = select.value, label = select.selectedOptions[0]?.textContent;
  select.replaceChildren();
  if (first) select.add(new Option(first, ''));
  for (const item of values) select.add(new Option(item.name || item, item.id || item));
  if (previous && ![...select.options].some(o => o.value === previous)) select.add(new Option(label || previous, previous));
  select.value = previous || select.options[0]?.value || '';
}
function lockForm() {
  $('entry-fields').disabled = !state || busy || !!pending;
  $('pending-banner').hidden = !pending;
  $('retry').disabled = busy;
  $('cancel-edit').disabled = busy || !!pending;
  $('undo').disabled = busy || !!pending;
}
function setType(preserveCategory = false) {
  const type = $('entry-form').querySelector('input[name="type"]:checked').value;
  $('destination-label').hidden = type !== 'transfer';
  $('to-account').required = type === 'transfer';
  $('account').required = type === 'transfer';
  $('account-label').textContent = type === 'income' ? '收款账户' : type === 'transfer' ? '转出账户' : '付款账户';
  if (preserveCategory === true) return;
  if (type === 'transfer') $('category').value = '转账';
  else if ($('category').value === '转账' || (type === 'expense' && $('category').value === '收入')) $('category').value = '其他';
  else if (type === 'income') $('category').value = '收入';
}
function resetEntry() {
  $('entry-form').reset(); $('date').value = day(); $('category').value = '其他';
  editing = null; dirty = false; formContext = state?.context;
  $('entry-title').textContent = '记一笔'; $('cancel-edit').hidden = true;
  $('save').textContent = '保存，继续记账 ↗'; setType(); lockForm();
}
function renderRows() {
  const container = $('rows'); container.replaceChildren();
  if (!state.transactions.length) {
    const empty = el('div', 'empty'); empty.append(el('strong', '', '这里还没有记录'), el('span', '', '记下第一笔，或调整日期与筛选条件。'));
    container.append(empty);
  }
  for (const row of state.transactions) {
    const button = el('button', 'row'); button.type = 'button';
    const icon = el('span', 'row-icon ' + row.type, {expense:'支',income:'收',transfer:'转',refund:'退'}[row.type] || '账'); icon.setAttribute('aria-hidden', 'true');
    const description = el('span');
    description.append(el('span', 'row-title', row.merchant || row.note || row.category),
      el('span', 'row-meta', `${row.occurred_at.slice(0, 10)} · ${row.category} · ${row.account || '未指定账户'}${row.to_account ? ' → ' + row.to_account : ''}`));
    const amount = el('span', 'row-amount', (signs[row.type] || '') + money(row.amount));
    amount.append(el('small', '', row.excluded ? '不计入收支' : !row.editable ? '关联记录' : labels[row.type]));
    button.append(icon, description, amount); button.addEventListener('click', () => openDetail(row)); container.append(button);
  }
  $('row-count').textContent = state.pagination.count + ' 笔';
  $('page-label').textContent = `第 ${state.pagination.page} / ${state.pagination.pages} 页`;
  $('previous').disabled = state.pagination.page <= 1; $('next').disabled = state.pagination.page >= state.pagination.pages;
}
function renderOverview() {
  $('book-name').textContent = state.ledger_name + ' / 日常收支';
  $('currency').textContent = '账本币种 · ' + state.currency;
  $('amount-currency').textContent = state.currency;
  for (const key of ['expense', 'income', 'refund', 'net']) $(key).textContent = money(state.totals[key]);
  const c = state.coverage;
  $('coverage').textContent = `覆盖 ${c.recorded_rows} 条流水，${c.unassigned_rows} 条未指定账户。以上为已记录数据，不代表全部实际收支。`;
  $('income-basis').hidden = !state.income_basis;
  $('income-basis').textContent = state.income_basis ? '收入口径：' + state.income_basis.label : '';
  $('connection').textContent = '已更新 ' + new Date(state.generated_at).toLocaleTimeString([], {hour:'2-digit', minute:'2-digit'});
  $('breakdown').replaceChildren();
  const categories = Object.entries(state.by_category).slice(0, 6), max = Math.max(1, ...categories.map(([,amount]) => Number(amount)));
  for (const [category, amount] of categories) {
    const row = el('div', 'breakdown-row'), label = el('span', '', category), progress = el('progress');
    progress.max = max; progress.value = Number(amount); progress.setAttribute('aria-label', category);
    label.append(progress); row.append(label, el('span', '', money(amount))); $('breakdown').append(row);
  }
  if (!categories.length) $('breakdown').append(el('p', 'coverage', '这段时间还没有计入支出的记录。'));
  $('accounts').replaceChildren();
  for (const account of state.accounts) {
    const row = el('div', 'account-row'), label = el('span', '', account.name);
    label.append(el('small', '', account.opening_confirmed ? '已确认期初余额' : '期初未确认，仅作流水核对'));
    row.append(label, el('strong', '', money(account.balance))); $('accounts').append(row);
  }
  if (!state.accounts.length) $('accounts').append(el('p', 'coverage', '尚未设置账户，可在聊天中添加。普通收支可以先记为未指定账户。'));
}
async function load({rebase = false} = {}) {
  const sequence = ++loadSequence;
  const query = new URLSearchParams({start:$('start').value, end:$('end').value, page:String(pageNumber),
    type:$('filter-type').value, category:$('filter-category').value, account:$('filter-account').value, query:$('search').value});
  try {
    const result = await api('state?' + query);
    if (sequence !== loadSequence) return;
    const first = !state; state = result; pageNumber = state.pagination.page;
    for (const id of ['category', 'filter-category']) options(id, state.categories, id === 'filter-category' ? '全部分类' : null);
    for (const [id, label] of [['account','暂未指定'],['to-account','请选择'],['filter-account','全部账户']]) options(id, state.accounts, label);
    if (first) {
      resetEntry();
      if (pending?.fields) {
        const f = pending.fields;
        fillEntry({...f, occurred_at:f.date, account_id:f.account, to_account_id:f.to_account, id:pending.id}, pending.context);
        if (pending.action === 'add') {editing = null; $('entry-title').textContent = '待确认的记账'; $('cancel-edit').hidden = true;}
      }
    }
    if (!editing && (!dirty || rebase)) formContext = state.context;
    renderOverview(); renderRows(); lockForm();
  } catch (error) {notice(error.message, true); $('connection').textContent = '连接未完成';}
}
function openDetail(row) {
  selected = {row, context:state.context};
  const data = {'类型':labels[row.type], '金额':money(row.amount), '日期':row.occurred_at.slice(0,10), '分类':row.category,
    '账户':row.account || '未指定', '转入账户':row.to_account, '商户 / 对方':row.merchant, '备注':row.note, '记录编号':row.id};
  $('detail-fields').replaceChildren();
  for (const [key,value] of Object.entries(data)) if (value) $('detail-fields').append(el('dt','',key),el('dd','',value));
  $('detail-help').textContent = !row.editable ? '这笔记录涉及退款或往来结算，请在聊天中协调修改。' : row.type === 'refund' ? '退款修改请在聊天中处理。删除前请核对记录。' : row.excluded ? '这条记录不计入收支总额，编辑会保留这一设置。' : '';
  $('edit-row').disabled = !row.editable || row.type === 'refund' || busy || !!pending;
  $('delete-row').disabled = !row.editable || busy || !!pending;
  $('detail').showModal();
}
function fillEntry(row, context) {
  $('entry-form').reset();
  $('entry-form').querySelector(`input[name="type"][value="${row.type}"]`).checked = true;
  for (const [id, value, label] of [['category',row.category,row.category],['account',row.account_id,row.account],['to-account',row.to_account_id,row.to_account]]) {
    if (value && ![...$(id).options].some(option => option.value === value)) $(id).add(new Option(label || value, value));
  }
  for (const key of ['amount', 'category', 'merchant', 'note']) $(key).value = row[key] || '';
  $('date').value = row.occurred_at.slice(0,10); $('account').value = row.account_id || ''; $('to-account').value = row.to_account_id || '';
  editing = row.id; formContext = context; dirty = true; setType(true);
  $('entry-title').textContent = '编辑记录'; $('save').textContent = '保存修改'; $('cancel-edit').hidden = false;
  $('entry').scrollIntoView({block:'start'}); $('amount').focus();
}
function newRequest(action, fields, id, context = state.context) {
  return {operation_id:'web_' + crypto.randomUUID(), context, action, ...(fields ? {fields} : {}), ...(id ? {id} : {})};
}
async function submit(request) {
  if (busy) return;
  busy = true; pending = request; storage.set('ledger-pending', JSON.stringify(request)); lockForm();
  try {
    const result = await api('mutate', request);
    pending = null; storage.remove('ledger-pending'); lastOperation = request.action === 'undo' ? null : result.operation_id;
    $('undo-area').hidden = !lastOperation; busy = false;
    if (['add','update'].includes(request.action)) resetEntry();
    await load({rebase:true});
    notice(request.action === 'undo' ? '已撤销上次操作。' : request.action === 'delete' ? '记录已删除，可撤销。' : '已保存到账本。可以继续记下一笔。');
    if (request.action === 'add') $('amount').focus();
  } catch (error) {
    if (error.code !== 'connection') {pending = null; storage.remove('ledger-pending');}
    notice(error.message + (error.code === 'stale_context' && editing ? ' 编辑中的记录请取消后重新打开，核对最新内容。' : ''), true);
    if (error.code === 'likely_duplicate' && confirm('已有相似记录。确定这是另一笔真实交易，要继续记账吗？')) {
      busy = false; return submit({...request, operation_id:'web_' + crypto.randomUUID(), allow_duplicate:true});
    }
  } finally {busy = false; lockForm();}
}
$('entry-form').addEventListener('input', () => {dirty = true;});
for (const radio of document.querySelectorAll('input[name="type"]')) radio.addEventListener('change', setType);
$('entry-form').addEventListener('submit', event => {
  event.preventDefault(); if (!state || busy || pending) return;
  const fields = Object.fromEntries(new FormData($('entry-form')));
  submit(newRequest(editing ? 'update' : 'add', fields, editing, formContext));
});
$('cancel-edit').addEventListener('click', () => {if (confirm('放弃当前修改，重新记一笔？')) {resetEntry(); notice('');}});
$('retry').addEventListener('click', () => {if (pending) submit(pending);});
$('refresh').addEventListener('click', () => load({rebase:true}));
$('period-form').addEventListener('submit', event => {event.preventDefault(); pageNumber = 1; load();});
$('this-month').addEventListener('click', () => {month(); pageNumber = 1; load();});
$('filters').addEventListener('submit', event => {event.preventDefault(); pageNumber = 1; load();});
$('clear-filters').addEventListener('click', () => {$('filters').reset(); pageNumber = 1; load();});
$('previous').addEventListener('click', () => {pageNumber--; load();});
$('next').addEventListener('click', () => {pageNumber++; load();});
$('close-detail').addEventListener('click', () => $('detail').close());
$('edit-row').addEventListener('click', () => {
  if (dirty && !confirm('替换当前尚未保存的输入？')) return;
  $('detail').close(); fillEntry(selected.row, selected.context);
});
$('delete-row').addEventListener('click', () => {
  if (confirm(`删除「${selected.row.merchant || selected.row.category}」${money(selected.row.amount)} 这条记录？`)) {
    $('detail').close(); submit(newRequest('delete', null, selected.row.id, selected.context));
  }
});
$('undo').addEventListener('click', () => {if (lastOperation && confirm('撤销上次操作？之后新增的其他记录会保留。')) submit(newRequest('undo', null, lastOperation));});
$('stop').addEventListener('click', async () => {
  if (busy || pending) {notice('请先确认上次提交的结果，再关闭服务。', true); return;}
  if (!confirm('关闭本机网站服务？账本会保留，之后可以重新打开。')) return;
  try {await api('stop', {}); clearInterval(poll); state = null; lockForm(); $('connection').textContent = '服务已关闭'; notice('网站服务已关闭。可以回到聊天继续记账。');} catch (error) {notice(error.message, true);}
});
async function checkUpdates() {
  if (!state || document.hidden || busy || pending) return;
  try {
    const health = await api('health');
    if (JSON.stringify(health.context) !== JSON.stringify(state.context)) {
      if (!dirty && !$('detail').open) await load();
      else {$('connection').textContent = '账本有新变化'; notice('账本已在其他入口更新。当前输入已保留，请刷新并核对后提交。');}
    }
  } catch { $('connection').textContent = '连接中断 · 可稍后刷新'; }
}
const poll = setInterval(checkUpdates, 12000);
document.addEventListener('visibilitychange', checkUpdates);
window.addEventListener('beforeunload', event => {if (dirty || pending || busy) {event.preventDefault(); event.returnValue = '';}});
month(); $('date').value = day();
if (!token) {notice('请从记账管家提供的网站入口打开；也可以回到聊天继续记账。', true); $('connection').textContent = '等待连接';}
else load();
lockForm();
