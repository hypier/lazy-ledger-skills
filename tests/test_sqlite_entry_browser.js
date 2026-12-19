// Executed in the actual /app page by WebKit. Real server and synthetic SQLite book.
// A hidden view throttles timers. Yield a task using an in-page channel.
const tick = () => new Promise(resolve => {
  const channel = new MessageChannel();
  channel.port1.onmessage = () => { channel.port1.close(); channel.port2.close(); resolve(); };
  channel.port2.postMessage(null);
});
const find = selector => document.querySelector(selector);
const dialog = () => find('dialog[open]');
const button = name => [...(dialog() || document).querySelectorAll('button')].find(
  b => !b.disabled && b.getClientRects().length && (b.textContent.trim() === name || b.getAttribute('aria-label') === name));
async function wait(check, name) {
  for (let deadline = performance.now() + 3500; performance.now() < deadline;) {
    const node = check();
    if (node) return node;
    await tick();
  }
  throw Error('Missing ' + name + ' / ' + document.body.innerText.slice(-480));
}
async function click(name) {
  const b = await wait(() => button(name), name);
  b.click();
  await tick();
}
function fill(name, value) {
  const field = find('dialog [name="' + name + '"]');
  if (!field) throw Error('Missing field ' + name);
  Object.getOwnPropertyDescriptor(Object.getPrototypeOf(field), 'value').set.call(field, value);
  field.dispatchEvent(new Event(field.tagName === 'SELECT' ? 'change' : 'input', { bubbles: true }));
}
function layout(section) {
  const d = dialog();
  if (document.documentElement.scrollWidth > innerWidth || (d && d.scrollWidth > d.clientWidth)) {
    throw Error('Overflow ' + section + ' ' + [innerWidth, document.documentElement.scrollWidth, d?.scrollWidth, d?.clientWidth]);
  }
}
async function save(preview = true, action = '确认保存') {
  if (preview) await click('预览');
  await wait(() => button(action), action);
  if (!dialog().innerText.includes('预览摘要')) throw Error('Missing hash');
  layout(action);
  await click(action);
  await click('完成');
  await wait(() => !dialog(), 'close');
}
await wait(() => find('.v5-summary'), 'overview');
if (find('nav').innerText.replace(/\s/g, '') !== '总览流水账户预算统计更多') throw Error('Navigation changed');
layout('overview');
const initial = (await (await fetch('/api/query?view=transactions')).json()).data.rows;
const target = initial.find(t => t.merchant === 'target');
const paid = initial.find(t => t.allocations[0].part === 'pay1');
const refund = initial.find(t => t.allocations[0].part === 'refund1');
await click('记一笔');
fill('amount', '3.17');
fill('account_id', 'H');
await click('预览');
await click('返回修改');
if (button('确认保存')) throw Error('stale confirmation');
fill('amount', '3.19');
await save();
await wait(() => find('.v5-summary')?.innerText.includes('6.36'), 'refresh after record');

await click('记一笔');
fill('amount', '3.17');
fill('account_id', 'H');
fill('note', 'same');
await click('预览');
await wait(() => button('与所列候选不同，另记'), 'duplicate');
if (button('确认保存')) throw Error('unresolved duplicate');
await click('与所列候选不同，另记');
await save(false);

await click('流水');
await wait(() => find('.ve-table'), 'rows');
layout('entries');
async function editUnique(mode) {
  const rowButton = await wait(() => [...document.querySelectorAll('.ve-table tr')].find(
    row => row.querySelector('.ve-number')?.innerText.includes('3.19'))?.querySelector('td:last-child button:not(:disabled)'), '3.19');
  rowButton.click();
  const action = await wait(() => find('dialog select'), 'action');
  action.value = mode;
  action.dispatchEvent(new Event('change', { bubbles: true }));
  await tick();
}
await editUnique('edit');
fill('note', 'changed');
await save();
await editUnique('link');
fill('namespace', 'bank/test');
fill('ref', '0002');
await save();
await editUnique('delete');
await save(true, '确认删除');
await click('撤销操作 / 恢复');
await save();
await click('更多');
layout('more');
await click('导入账单');
fill('provider', 'credit');
const transfer = new DataTransfer();
transfer.items.add(new File([`消费日期,交易说明,入账金额,交易性质,交易号,当前状态
${target.day},店铺,3.17,消费,0001,成功
${target.day},店铺,8.22,消费,0002,交易关闭
`], 'input.csv', { type: 'text/csv' }));
find('dialog input[type="file"]').files = transfer.files;
await click('预览');
await wait(() => find('dialog [role="alert"]'), 'missing issuer');
if (button('确认保存') || !dialog().innerText.includes('invalid_reference')) throw Error('Missing issuer accepted');
fill('issuer', 'issuer1');
await click('预览');
await click('关联 ' + target.id);
await wait(() => button('确认保存'), 'matched');
if (!dialog().innerText.includes('源端取消') || !dialog().innerText.includes('仅核行')) throw Error('Missing statement status');
await save(false);

await click('账户');
await wait(() => find('#fa-balances'), 'accounts');
layout('accounts');
await click('核对详情');
if (!find('#fa-balances').innerText.includes('0.00') || !find('#fa-balances').innerText.includes('6.22') ||
    !find('#fa-balances').innerText.includes('确认日账面')) throw Error(find('#fa-balances').innerText);
await click('确认余额');
find('input[name="accounts"]').click();
fill('amount', '-1.30');
await save();
await click('设置成员');
fill('member_id', 'M2');
fill('name', '乙');
await save();

await click('预算');
await wait(() => find('.fa-budget'), 'budget');
layout('budget');
if (!find('.fa-budget').innerText.includes('本月超支') || !find('.fa-budget').innerText.includes('0.17')) throw Error('Budget limit');
await click('设置预算');
fill('amount', '8.00');
await save();
await click('统计');
await wait(() => find('.ls-hero'), 'stats');
layout('stats');
await click('按成员');
await wait(() => find('[role="tabpanel"]:not([hidden]) .ls-pair'), 'members');
const memberText = find('[role="tabpanel"]:not([hidden])').innerText;
if (!['未分配', '未标注', '-¥0.70', '¥0.00'].every(t => memberText.includes(t))) throw Error(memberText);
await click('更多');
await click('工作资金');
await wait(() => find('.wf-hero'), 'work funds');
layout('work funds');
const work = find('.wf-list').innerText;
if (!['代付退款', paid.id + ' / pay1', refund.id + ' / refund1', '¥4.00', '¥1.00'].every(t => work.includes(t))) throw Error(work);
await click('工作款 / 代付 / 退款');
fill('kind', 'refund');
fill('amount', '1.00');
fill('work_source', 'external');
fill('account_id', 'H');
await click('添加分项');
fill('day_order', '5');
fill('original_id', paid.id);
fill('purpose', 'pay_refund');
fill('share', '1.00');
fill('parent_tx', paid.id);
fill('parent_part', 'pay1');
fill('excluded_from_totals', '1');
layout('allocation');
await click('预览');
await click('与所列候选不同，另记');
await save(false);

await click('记一笔');
fill('amount', '6.18');
fill('note', 'stale');
await click('预览');
await wait(() => button('确认保存'), 'stale trial');
const session = await (await fetch('/api/session')).json();
const request = { book_id: session.book_id, expected_revision: session.revision, op_id: 'concurrent',
  action: 'budget', items: [{ category: 'sample', cents: 1 }], mode: 'preview', dry_run: true };
const post = async body => (await fetch('/api/write', { method: 'POST',
  headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) })).json();
const trial = await post(request);
const saved = await post({ ...request, confirm: true, result_hash: trial.result_hash, mode: 'confirm', dry_run: false });
if (!saved.saved) throw Error('Concurrent save failed');
await click('确认保存');
await wait(() => find('dialog [role="alert"]'), 'stale');
if (button('确认保存') || !dialog().innerText.includes('账本已更新') || !dialog().innerText.includes('stale_revision')) {
  throw Error('Stale action not blocked');
}
return 'WebKit ' + innerWidth + 'px, 11 confirmations and stale conflict';
