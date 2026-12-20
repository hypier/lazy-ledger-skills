import { test, before, after } from 'node:test';
import assert from 'node:assert/strict';
import { mkdtemp, rm, readFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { createRequire } from 'node:module';
import { build } from 'esbuild';
import { ringSegments, dayColumns } from '../src/chart-geometry.mjs';
import { displayMoney, currencyName } from '../src/money-display.mjs';

test('ring geometry preserves source values and closes exactly one circle', () => {
  const rows = [{ label: '餐饮', amount: '12.35' }, { label: '交通', amount: '7.65' }];
  const rings = ringSegments(rows);
  assert.equal(rings[0].amount, '12.35');
  assert.equal(rings[0].length + rings[1].length, 100);
  assert.equal(rings[1].offset, rings[0].length);
  assert.deepEqual(rows.map(r => r.amount), ['12.35', '7.65']);
});

test('empty, zero and single-category rings avoid invalid SVG geometry', () => {
  assert.deepEqual(ringSegments([]), []);
  assert.equal(ringSegments([{ amount: '0.00' }])[0].length, 0);
  assert.equal(ringSegments([{ amount: '0.01' }])[0].length, 100);
  assert.throws(() => ringSegments([{ amount: 'invalid' }]));
  assert.throws(() => ringSegments([{ amount: '-1.00' }]));
});

test('daily columns retain calendar gaps and exact displayed amounts', () => {
  const rows = [{ label: '2026-10-01', amount: '10.00' }, { label: '2026-10-04', amount: '20.00' }];
  const columns = dayColumns(rows, '2026-10-01', '2026-10-05');
  assert.equal(columns.length, 2); // missing days are never synthesized as zeros
  assert.equal(columns[1].x - columns[0].x, 210);
  assert.equal(columns[1].height / columns[0].height, 2);
  assert.equal(columns[0].amount, '10.00');
  assert.throws(() => dayColumns(rows, '2026-10-02', '2026-10-05'));
  assert.throws(() => dayColumns(rows, '2026-10-05', '2026-10-01'));
});

let scratch, render, categoryIconName, categoryArtwork;
before(async () => {
  scratch = await mkdtemp(path.join(tmpdir(), 'ledger-chart-ssr-'));
  const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
  const outfile = path.join(scratch, 'render.cjs');
  await build({ stdin: { contents: `
    import React from 'react';
    import { renderToStaticMarkup } from 'react-dom/server';
    import { RingChart, DayChart, Icon } from './src/charts.jsx';
    import { CategoryLabel, categoryIconName, categoryArtwork } from './src/category-icons.jsx';
    import { AccountBalances } from './src/v5/accounts/balances.jsx';
    import { ChartTypeToggle, TrendChart, DonutChart, MonthlyBarChart, HorizontalBar } from './src/v5/charts.jsx';
    export { categoryIconName, categoryArtwork };
    export const render = (name, props) => renderToStaticMarkup(React.createElement({
      RingChart, DayChart, Icon, CategoryLabel, AccountBalances,
      ChartTypeToggle, TrendChart, DonutChart, MonthlyBarChart, HorizontalBar,
    }[name], props));
  `, resolveDir: root, loader: 'jsx' }, bundle: true, platform: 'node', format: 'cjs', outfile,
    loader: { '.css': 'empty' },
    define: { 'process.env.NODE_ENV': '"production"' } });
  ({ render, categoryIconName, categoryArtwork } = createRequire(import.meta.url)(outfile));
});
after(async () => { if (scratch) await rm(scratch, { recursive: true, force: true }); });

test('balance panel can render before totals arrive and retry a failed read', () => {
  const props = { data: { accounts: [], account_balance_groups: [] }, amount: value => value ?? '—' };
  const loading = render('AccountBalances', props);
  assert.match(loading, /正在读取资产负债/);
  assert.match(loading, /当前现金\s*<\/dt><dd>—<\/dd>/);
  assert.doesNotMatch(loading, /家庭净资产/);
  const failed = render('AccountBalances', { ...props, assetError: new Error('读取失败') });
  assert.match(failed, /读取失败/);
  assert.match(failed, /重试/);
});

test('personal and family cards pair each net balance with its own figures', () => {
  const html = render('AccountBalances', {
    data: {
      accounts: [{ id: 'acc_family_baobao', name: '家庭', archived: false, role: 'household' }],
      account_balance_groups: [{ id: 'family', label: '家庭成员账户', account_ids: ['acc_family_baobao'] }],
    },
    assets: {
      cash_balance: 8, personal_totals: { net_assets: 5, liabilities: 3 },
      totals: { assets: 12, liabilities: 4, net_assets: 8 },
    },
    amount: value => value ?? '—',
  });
  assert.match(html, /fa-with-family/);
  const cards = html.match(/<dl>.*?<\/dl>/g);
  assert.equal(cards.length, 2);
  assert.match(cards[0], /fa-worth"><dt>当前现金\s*<\/dt><dd>8<\/dd>/);
  assert.match(cards[0], /本人净资产<\/dt><dd>5<\/dd>/);
  assert.match(cards[0], /fa-debt"><dt>当前欠款<\/dt><dd>3<\/dd>/);
  assert.match(cards[1], /家庭净资产<\/dt><dd>8<\/dd>/);
  assert.match(cards[1], /总资产<\/dt><dd>12<\/dd>/);
  assert.match(cards[1], /fa-debt"><dt>总负债<\/dt><dd>4<\/dd>/);
  assert.doesNotMatch(html, /<details class="fa-household"/);
});

test('ring rendering provides labeled keyboard buttons and escapes source text', () => {
  const html = render('RingChart', { rows: [{ label: '<script>bad()</script>', amount: '12.35' }], currency: 'CNY' });
  assert.match(html, /<svg/);
  assert.match(html, /<button[^>]*aria-pressed="false"/);
  assert.match(html, /12\.35/);
  assert.match(html, /&lt;script&gt;/);
  assert.doesNotMatch(html, /<script>/);
});

test('daily chart exposes date selection and missing-data explanation', () => {
  const html = render('DayChart', { rows: [{ label: '2026-10-01', amount: '9.99' }], currency: 'CNY', period: { start: '2026-10-01', end: '2026-10-31' } });
  assert.match(html, /<select/);
  assert.match(html, /9\.99/);
  assert.match(html, /空白日期表示没有记录/);
  assert.match(html, /role="img"/);
});


// Read the domain defaults so a newly added built-in category cannot silently
// regress to the generic icon. No dependency on ledger data or personal habits.
test('every built-in category and parent has explicit artwork', async () => {
  const vocabulary = await readFile(new URL('../../../scripts/ledger_core/domain/vocabulary.py', import.meta.url), 'utf8');
  const metrics = await readFile(new URL('../../../scripts/ledger_core/domain/metrics.py', import.meta.url), 'utf8');
  const keywords = vocabulary.split('CATEGORY_KEYWORDS = {')[1].split('\n}')[0];
  const parents = metrics.split('DEFAULT_CATEGORY_PARENTS = {')[1].split('\n}')[0];
  const names = new Set([...keywords.matchAll(/^    "([^"]+)":/gm)].map(match => match[1]));
  for (const match of parents.matchAll(/"([^"]+)"/g)) names.add(match[1]);
  names.add('红包收入');
  for (const name of names) {
    const icon = categoryIconName(name);
    assert.notEqual(icon, 'tag', name);
    assert.ok(categoryArtwork[icon], name);
  }
});

test('ledger category names used in the workbench keep distinct artwork', () => {
  const names = ['餐饮美食', '交通出行', '人情支出', '借贷还款', '医疗保险', '宠物医疗', '居住生活',
    '房贷还款', '数码订阅', '文化休闲', '旅游出行', '日常购物', '日用购物', '生活服务', '红包',
    '通讯缴费', '金融手续费', '工资/公司汇款', '其他收入', '理财收益', '工作收入', '保险理赔',
    '税务/政府退费', '跨境收款', '信用还款', '家庭资金', '账户转账'];
  const icons = names.map(name => categoryIconName(name));
  assert.equal(new Set(icons).size, icons.length);
  for (const [name, icon] of names.map((name, i) => [name, icons[i]])) {
    assert.notEqual(icon, 'tag', name);
    assert.ok(categoryArtwork[icon], name);
  }
  assert.equal(categoryIconName('其他'), 'tag');
});

test('category labels escape custom names and use an accessible local fallback', () => {
  for (const name of ['自定义项目', '__proto__', 'constructor', '<script>bad()</script>', null]) {
    assert.equal(categoryIconName(name), 'tag');
    const html = render('CategoryLabel', { category: name });
    assert.match(html, /aria-hidden="true"/);
    assert.match(html, /data-category-icon="tag"/);
    assert.doesNotMatch(html, /<script>|<img|https?:|tabindex/);
  }
  const html = render('CategoryLabel', { category: '咖啡茶饮' });
  assert.match(html, /咖啡茶饮/);
  assert.match(html, /data-category-icon="coffee"/);
});

test('category colors follow the icon across aliases, with a defined palette for every label', async () => {
  const css = await readFile(new URL('../src/v5/shell/shell.css', import.meta.url), 'utf8');
  const color = category => render('CategoryLabel', { category }).match(/color="var\((--category-\w+)\)"/)?.[1];
  const labels = ['餐饮美食', '居住生活', '日常购物', '交通出行', '数码订阅', '人情支出', '医疗保险', '房贷还款'];
  const colors = labels.map(color);
  assert.equal(new Set(colors).size, labels.length);
  for (const token of [...colors, color('自定义项目')]) assert.ok(token && css.includes(token + ':'), token);
  assert.equal(color('餐饮'), color('餐饮美食'));
  assert.equal(color('居住'), color('居住生活'));
});

test('category chart icons do not mislabel merchant breakdowns as categories', () => {
  const props = { rows: [{ label: '餐饮', amount: '12.35' }], currency: 'CNY' };
  assert.match(render('RingChart', { ...props, categories: true }), /data-category-icon="meal"/);
  assert.doesNotMatch(render('RingChart', props), /data-category-icon/);
});

test('currency symbols preserve exact decimals and signed values', () => {
  assert.equal(displayMoney('8000.00', 'CNY'), '¥8000.00');
  assert.equal(displayMoney('-12.30', 'CNY'), '-¥12.30');
  assert.equal(displayMoney('9007199254740993.01', 'USD'), '$9007199254740993.01');
  assert.equal(displayMoney('0.00', 'EUR'), '€0.00');
  assert.equal(displayMoney('12.000', 'JPY'), '¥12.000');
  assert.equal(displayMoney('2.50', 'INVALID'), '¤2.50');
  assert.equal(displayMoney(null, 'CNY'), '—');
  assert.equal(currencyName('CNY'), '人民币');
});

test('chart monetary labels and date options use symbols without currency codes', () => {
  const rows = [{ label: '2026-10-01', amount: '12.35' }];
  for (const component of ['RingChart', 'DayChart']) {
    const html = render(component, { rows, currency: 'CNY', period: { start: '2026-10-01', end: '2026-10-31' } });
    assert.match(html, /¥12\.35/);
    assert.doesNotMatch(html, /CNY/);
  }
});

test('ChartTypeToggle exposes only curve and bar icon buttons', () => {
  const html = render('ChartTypeToggle', { value: 'curve', onChange: () => {} });
  assert.match(html, /aria-label="曲线图"[^>]*aria-pressed="true"/);
  assert.match(html, /aria-label="柱状图"[^>]*aria-pressed="false"/);
  assert.equal((html.match(/<button/g) || []).length, 2);
  assert.equal((html.match(/<svg/g) || []).length, 2);
  assert.doesNotMatch(html, /折线图/);
});

test('TrendChart curve mode keeps exact stroke-width path counts and slider ARIA', () => {
  const single = render('TrendChart', {
    chartType: 'curve', size: 3, money: v => '¥' + v,
    ariaLabel: '每日支出', series: [{ id: 'current', label: '支出', values: [0, 10, 5] }],
  });
  assert.match(single, /class="vc-curve-svg"/);
  assert.equal((single.match(/stroke-width=/g) || []).length, 1);
  assert.match(single, /role="slider"/);
  assert.match(single, /aria-valuetext=/);
  assert.doesNotMatch(single, /vc-point|vc-current/);
  const compared = render('TrendChart', {
    chartType: 'curve', size: 3, money: v => '¥' + v,
    ariaLabel: '每日支出', series: [
      { id: 'current', label: '支出', values: [0, 10, 5] },
      { id: 'prior', label: '上月', values: [2, 4, 6] },
    ],
  });
  assert.equal((compared.match(/stroke-width=/g) || []).length, 2);
});

test('TrendChart bar mode omits SVG curves and flags negative bars', () => {
  const html = render('TrendChart', {
    chartType: 'bar', size: 3, money: v => '¥' + v,
    ariaLabel: '每日支出', series: [
      { id: 'current', label: '支出', values: [-5, 10, 0] },
      { id: 'prior', label: '上月', values: [2, 0, 6] },
    ],
  });
  assert.doesNotMatch(html, /vc-curve-svg/);
  assert.match(html, /class="vc-bar" data-negative="true"/);
  assert.match(html, /class="vc-bar vc-bar-prior"/);
});

test('DonutChart renders SVG mask sweep, segment circles and center label', () => {
  const html = render('DonutChart', {
    rows: [{ label: '餐饮', value: 60, color: '#f00' }, { label: '交通', value: 40, color: '#00f' }],
    total: 100, centerLabel: '本月支出', money: v => '¥' + v, ariaLabel: '分类环形图', animationKey: 'expense',
  });
  assert.match(html, /<mask id=/);
  assert.match(html, /class="vc-donut-mask"/);
  assert.equal((html.match(/<circle /g) || []).length, 3);
  assert.match(html, /vc-donut-center/);
  assert.match(html, /本月支出/);
  assert.match(html, /¥100/);
});

test('MonthlyBarChart renders exact month button children and negative flag', () => {
  const rows = [
    { month: '2026-10', income: 100, expense: 40, net: 60 },
    { month: '2026-11', income: 50, expense: 80, net: -30 },
  ];
  const html = render('MonthlyBarChart', {
    rows, series: ['net'], labels: { net: '结余' }, activeMonth: '2026-11',
    onSelect: () => {}, money: v => '¥' + v, animationKey: 'net',
  });
  assert.match(html, /class="vc-month-plot mt-plot"/);
  assert.match(html, /vc-guide/);
  const plotHtml = html.split('class="vc-month-plot mt-plot"')[1].split('</div>')[0];
  assert.equal((plotHtml.match(/<button/g) || []).length, 2);
  assert.match(html, /data-negative="true"/);
  assert.match(html, /--vc-i:1/);
});

test('MonthlyBarChart curve mode splits null gaps and dots isolated points', () => {
  const rows = [
    { month: '2026-08', income: 100, expense: 40, refund: 0, net: 60 },
    { month: '2026-09', income: 120, expense: 50, refund: 0, net: 70 },
    { month: '2026-10', income: null, expense: null, refund: null, net: null },
    { month: '2026-11', income: 80, expense: 20, refund: 0, net: 60 },
  ];
  const html = render('MonthlyBarChart', {
    rows, series: ['expense'], labels: { income: '收入', expense: '支出', refund: '退款', net: '结余' },
    activeMonth: '2026-08', chartType: 'curve', onSelect: () => {}, money: v => '¥' + v, animationKey: 'expense:curve',
  });
  assert.match(html, /class="vc-curve-svg"/);
  assert.equal((html.match(/stroke-width="2.5"/g) || []).length, 1);
  const plotHtml = html.split('data-chart="curve"')[1].split('</div>')[0];
  assert.equal((plotHtml.match(/<button/g) || []).length, 4);
  assert.match(html, /vc-month-dot mt-expense/);
});

test('HorizontalBar staggers fill when visible and omits inline style when hidden', () => {
  const visible = render('HorizontalBar', { value: 45, max: 100, tone: 'used', index: 3 });
  assert.match(visible, /vc-tone-used/);
  assert.match(visible, /class="vc-fill"/);
  assert.match(visible, /--vc-i:3/);
  const hidden = render('HorizontalBar', { value: 45, max: 100, tone: 'used', hidden: true });
  assert.doesNotMatch(hidden, /vc-fill/);
  assert.doesNotMatch(hidden, /style=/);
});
