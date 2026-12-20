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
  const initial = check();
  if (initial) return initial;
  // Wait for React to update the page without starving WebKit's network tasks.
  return new Promise((resolve, reject) => {
    const observer = new MutationObserver(() => {
      const node = check();
      if (!node) return;
      observer.disconnect();
      clearTimeout(timer);
      resolve(node);
    });
    const timer = setTimeout(() => {
      observer.disconnect();
      reject(Error('Missing ' + name + ' / ' + document.body.innerText.slice(-480)));
    }, 3500);
    observer.observe(document.body, { subtree: true, childList: true, attributes: true, characterData: true });
  });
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
async function checkPreview(...expected) {
  await click('预览');
  await wait(() => button('确认保存'), 'cash preview');
  const text = dialog().innerText;
  if (!expected.every(item => text.includes(item)) || text.includes('代管待核')) throw Error(text);
  layout('cash preview');
  await click('关闭');
}
await wait(() => find('.v5-summary'), 'overview');
const nav = find('nav');
if (nav.innerText.replace(/\s/g, '') !== '总览流水账户预算统计更多') throw Error('Navigation changed');
nav.firstElementChild.focus();
nav.firstElementChild.dispatchEvent(new KeyboardEvent('keydown', { key: 'End', bubbles: true }));
if (document.activeElement !== nav.lastElementChild) throw Error('Keyboard navigation failed');
nav.firstElementChild.focus();
layout('overview');
const flowColors = [...document.querySelectorAll('.v5-flows .v5-coin')].map(el => getComputedStyle(el).color);
if (new Set(flowColors).size !== 3) throw Error('Income, expense and refund need distinct colors');
const summaryTint = [...document.querySelectorAll('.v5-summary .v5-panel')].map(el => getComputedStyle(el).backgroundColor);
if (new Set(summaryTint).size !== 2) throw Error('Cash and monthly balance need distinct surfaces');
const plot = await wait(() => find('.v5-plot'), 'daily expenses');
if (plot.querySelectorAll('svg path[stroke-width]').length !== 1 ||
    !plot.getAttribute('aria-valuetext').includes('支出 ¥3.17') ||
    plot.getAttribute('aria-valuetext').includes('收入') || find('.v5-analysis [aria-label="每日支出趋势"]').innerText.includes('收入')) {
  throw Error('Daily chart should only show expenses ' + plot.getAttribute('aria-valuetext'));
}
await wait(() => find('.mt-plot'), 'monthly overview');
const monthlyColors = [...document.querySelectorAll('.mt-values i')].map(el => getComputedStyle(el).backgroundColor);
if (new Set(monthlyColors).size !== 2) throw Error('Monthly income and expense need distinct colors');
if (!find('.mt-values').innerText.includes('-¥0.69') ||
    !find('.mt-values').innerText.includes('¥3.17')) throw Error('Monthly totals');
if (!find('.v5-overview section[aria-label="支出分类"]')?.innerText.includes('¥3.17')) {
  throw Error('Expected default expense breakdown on overview');
}
await click('收入分类');
await wait(() => button('查看Salary收入构成流水'), 'income breakdown');
if (document.querySelectorAll('.v5-overview section[aria-label="收入分类"]').length !== 1 ||
    !button('查看Salary收入构成流水')?.innerText.includes('¥0.01') ||
    !button('查看未分类收入构成流水')?.innerText.includes('-¥0.70')) throw Error('Expected one signed income breakdown');
await click('隐藏金额');
if (find('.mt-plot') || find('.v5-plot') || find('.ls-bar [style]') ||
    find('.v5-overview').outerHTML.includes('0.69')) throw Error('Visible chart in privacy mode');
await click('显示金额');
const initial = (await (await fetch('/api/query?view=transactions')).json()).data.rows;
const target = initial.find(t => t.merchant === 'target');
const paid = initial.find(t => t.allocations[0].part === 'pay1');
const refund = initial.find(t => t.allocations[0].part === 'refund1');
await click('记一笔');
if (find('dialog [name="account_id"]').value !== 'H') throw Error('Default account missing');
layout('grouped accounts');
const choices = find('dialog [name="account_id"]');
if (choices.querySelector('optgroup[label="日常账户"]')?.children.length !== 2 ||
    choices.querySelector('optgroup[label="借贷项目"] option')?.value !== 'sample_installment_loan' ||
    choices.querySelector('optgroup[label="工作账户"] option')?.value !== 'W') throw Error('Account grouping');
if (button('添加分项') || find('dialog [name="work_source"]')) throw Error('Advanced fields shown by default');
fill('kind', 'reimbursement');
await tick();
fill('amount', '52.21');
await checkPreview('报销收入', '普通收入 52.21');
await click('记一笔');
fill('amount', '30.00');
fill('treatment', 'whole');
await checkPreview('走账 30.00');
await click('记一笔');
fill('kind', 'income');
await tick();
fill('amount', '50.00');
fill('treatment', 'partial');
await tick();
fill('pass_through', '30.00');
await checkPreview('走账 30.00', '普通收入 20.00');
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
fill('occurred_at', target.day + 'T12:00');
await click('预览');
await wait(() => button('与所列候选不同，另记'), 'duplicate');
if (button('确认保存')) throw Error('unresolved duplicate');
await click('与所列候选不同，另记');
await save(false);

await click('流水');
await wait(() => find('.ve-table'), 'rows');
layout('entries');
await click('隐藏金额');
const masked = find('.ve-table').innerText;
if (!masked.includes('••••') || masked.includes('3.19') || masked.includes('3.17')) throw Error('Unmasked amount');
await click('显示金额');
async function editUnique(mode, amount = '3.19') {
  const rowButton = await wait(() => [...document.querySelectorAll('.ve-table tr')].find(
    row => row.querySelector('.ve-number')?.innerText.includes(amount))?.querySelector('td:last-child button:not(:disabled)'), amount);
  rowButton.click();
  const action = await wait(() => find('dialog select'), 'action');
  action.value = mode;
  action.dispatchEvent(new Event('change', { bubbles: true }));
  await tick();
}
await editUnique('split');
fill('treatment', 'whole');
await checkPreview('走账 3.19');
await editUnique('settle');
for (const field of ['work_source', 'purpose', 'parent_tx', 'parent_part']) {
  if (!find('dialog [name="' + field + '"]')) throw Error('Missing settlement field ' + field);
}
await click('关闭');
await editUnique('link');
fill('namespace', 'bank/test');
fill('ref', '0002');
await save();
await editUnique('edit');
fill('note', 'changed');
await save();
await editUnique('delete');
await save(true, '确认删除');
await click('撤销操作 / 恢复');
await save();
await click('更多');
layout('more');
await click('导入账单');
fill('provider', 'bank');
fill('issuer', 'sample');
fill('account_id', 'H');
const bankFile = new DataTransfer();
bankFile.items.add(new File([`交易日期,摘要,支出金额,收入金额,流水号
${target.day},同名转入,,80.00,0004
`], 'bank.csv', { type: 'text/csv' }));
find('dialog input[type="file"]').files = bankFile.files;
await click('预览');
const workRows = await wait(() => find('dialog [name="work_row"]'), 'optional receipt');
fill('work_row', workRows.options[1].value);
await tick();
if (find('dialog [name="earned"]').value !== '80.00') throw Error('Cash default missing');
fill('earned', '50');
await tick();
if (find('dialog [name="remainder"]').value !== 'neutral') throw Error('Unexpected custody default');
await click('应用并重新预览');
await wait(() => button('确认保存'), 'updated receipt');
const splitText = dialog().innerText;
if (!splitText.includes('走账 30.00') || !splitText.includes('工作所得 50.00') ||
    splitText.includes('代管待核')) throw Error(splitText);
layout('statement pass-through');
await click('关闭');
await click('导入账单');
layout('long import account names');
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
await wait(() => find('.ls-plot'), 'daily chart');
if (find('.ls-plot').querySelectorAll('svg path[stroke-width]').length !== 1 ||
    find('select[aria-label="趋势指标"]').value !== 'expense' || !find('select[aria-label="趋势指标"] option[value="income"]') ||
    !find('.ls-legend').innerText.includes('本月支出') ||
    !button('查看Salary收入构成流水') || !button('查看Lunch支出构成流水')) throw Error('Expected income and expense on the date tab');
find('select[aria-label="趋势指标"]').value = 'income';
find('select[aria-label="趋势指标"]').dispatchEvent(new Event('change', { bubbles: true }));
await wait(() => find('.ls-legend')?.innerText.includes('本月收入'), 'income trend');
if (!find('.ls-trend[data-flow="income"]') || !find('.ls-plot')) throw Error('Income trend missing');
find('select[aria-label="趋势指标"]').value = 'expense';
find('select[aria-label="趋势指标"]').dispatchEvent(new Event('change', { bubbles: true }));
await wait(() => find('.ls-legend')?.innerText.includes('本月支出'), 'expense trend');
await click('按月份');
const months = await wait(() => find('.mt-plot'), 'month selector');
if (months.children.length !== 12 || !find('.mt-values').innerText.includes('-¥0.69')) throw Error('Monthly chart');
months.firstElementChild.click();
await wait(() => find('.mt-values')?.innerText.includes('暂无收支记录') && find('.ls-section .ls-note'), 'empty month');
months.lastElementChild.click();
await wait(() => button('查看Salary收入构成流水'), 'income category');
layout('monthly trend');
await click('按分类');
await wait(() => find('.ls-composition'), 'expense categories');
if (!button('查看Lunch支出构成流水') || button('查看Food支出构成流水') || !button('查看Salary流水')) {
  throw Error('Wrong category breakdown ' + find('.ls-stats').innerText);
}
await click('收入占比');
if (find('.ls-donut') || !find('.ls-section').innerText.includes('不显示占比') ||
    !button('查看Salary收入构成流水')) throw Error('Misleading ratio for negative income');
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
if (find('dialog [name="account_id"]').value) throw Error('Work payment inherited a household account');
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

await click('总览');
await wait(() => find('.v5-summary'), 'overview after work');
const cashDay = new Date(Date.parse(target.day.slice(0, 7) + '-01') - 86400000).toISOString().slice(0, 10);
await click('记一笔');
fill('amount', '7.99');
fill('category', 'Deferred');
const instant = cashDay + 'T18:23';
fill('occurred_at', instant);
fill('note', 'before');
fill('treatment', 'advanced');
await click('添加分项');
fill('purpose', 'expense');
await tick();
fill('share', '7.99');
fill('recognized_on', target.day);
fill('excluded_from_totals', '0');
await save();
await click('统计');
const plan = await wait(() => find('.ls-dues'), 'repayment plan');
if (!plan.innerText.includes('43.21') || !plan.innerText.includes('预计合计') ||
    !plan.innerText.includes('待确认') || plan.querySelectorAll('tbody tr').length < 3) throw Error(plan.innerText);
layout('future payments');
await click('隐藏金额');
await wait(() => find('.ls-private .ls-dues'), 'hide plan');
if (/43\.21|示例银行|预计合计/.test(plan.outerHTML)) throw Error('Unmasked plan');
await click('显示金额');
await click('查看Deferred支出构成流水');
const detail = await wait(() => find('.ve-table'), 'deferred expense');
if (location.href.includes('Deferred') || JSON.stringify(history.state).includes('Deferred')) {
  throw Error('Category leaked into browser history');
}
if (detail.querySelectorAll('tbody tr').length !== 1 || !detail.innerText.includes('统计日 ' + target.day) ||
    !detail.innerText.includes('收付日 ' + cashDay)) throw Error(detail.innerText);
layout('recognition drilldown');
await editUnique('split', '7.99');
if (find('dialog [name="recognized_on"]').value !== target.day) throw Error('Recognition date lost');
fill('member_id', 'M1');
await save();
await editUnique('edit', '7.99');
if (find('dialog [name="occurred_at"]').value !== instant) throw Error('Shanghai datetime lost: ' + find('dialog [name="occurred_at"]').value);
fill('note', '');
fill('account_id', '');
fill('channel', 'offline');
await save();
await click('账户');
await wait(() => find('.fa-note[role="status"]')?.innerText.includes('1 笔流水未指定账户'), 'unknown account warning');

await click('更多');
await click('撤销操作 / 恢复');
fill('target_op_id', 'limit');
await click('预览');
const change = await wait(() => find('table[aria-label="配置变动"]'), 'configuration before and after');
if (!['每月模板', '总支出', '9.36 元', '未设置'].every(label => change.innerText.includes(label))) throw Error(change.innerText);
layout('undo budget');
await click('关闭');

await click('导入账单');
fill('provider', 'credit');
fill('issuer', 'issuer2');
fill('account_id', 'K');
const card = new DataTransfer();
card.items.add(new File([`交易日期,摘要,支出金额,收入金额,流水号,交易性质
${target.day},自动还款,,500,004,还款
${target.day},消费退款,,45,005,退款
`], 'card.csv', { type: 'text/csv' }));
find('dialog input[type="file"]').files = card.files;
await click('预览');
const missing = await wait(() => find('dialog [role="alert"] select[name="account_id"]'), 'repayment source');
if (missing.value || button('确认保存')) throw Error('Guessed transfer account');
missing.value = 'H';
missing.dispatchEvent(new Event('change', { bubbles: true }));
await click('补全此行并重新预览');
await save(false);

return 'WebKit ' + innerWidth + 'px, 15 confirmations';
