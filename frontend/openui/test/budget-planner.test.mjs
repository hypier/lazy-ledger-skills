import { test } from 'node:test';
import assert from 'node:assert/strict';
import {
  budgetImportSource,
  normalizeCategoryParents,
  rootCategory,
  shiftMonth,
} from '../src/workbench-view.mjs';
import {
  addCustomCategoryRow,
  applyRoundUpDraft,
  applyScaleToDraft,
  buildBudgetBatchPayload,
  buildBudgetDraft,
  expandSliderMax,
  sliderBounds,
  suggestCategoryParents,
  sumCheckedCategoriesCents,
  syncTotalToCategories,
  validateCategoryTree,
} from '../src/v5/accounts/budget-planner-model.mjs';

test('shiftMonth handles regular months and year boundaries', () => {
  assert.equal(shiftMonth('2026-12', -1), '2026-11');
  assert.equal(shiftMonth('2026-01', -1), '2025-12');
  assert.equal(shiftMonth('2025-12', 1), '2026-01');
  assert.equal(shiftMonth('2026-03', -3), '2025-12');
});

test('normalizeCategoryParents and rootCategory handle object values, self-maps, and cycles', () => {
  const parents = normalizeCategoryParents({
    日常购物: '购物',
    日用购物: { parent: '购物' },
    居住生活: '居住生活',
    空值: '  ',
  });
  assert.deepEqual(parents, { 日常购物: '购物', 日用购物: '购物' });
  assert.equal(rootCategory('日常购物', parents), '购物');
  assert.equal(rootCategory('居住生活', parents), '居住生活');
  // Cycle guard never loops infinitely
  assert.equal(rootCategory('A', { A: 'B', B: 'A' }), 'A');
});

test('budgetImportSource returns exact cents, excludes uncategorized, and rolls up group_categories', async t => {
  const seen = [];
  t.mock.method(globalThis, 'fetch', async url => {
    const parsed = new URL(url, 'http://localhost');
    seen.push(Object.fromEntries(parsed.searchParams));
    return Response.json({
      revision: 9,
      data: {
        count: 6,
        totals: { income: 1200000, expense: 350000, refund: 10000, net: 860000 },
        budgets: {
          '2026-11': { '': 350000, 餐饮: 120000, 外卖: 120000, 购物: 160000, 日常购物: 100000, 日用购物: 60000 },
        },
        categories: {
          expense: { 外卖: 120000, 日常购物: 100000, 日用购物: 60000, 未分类: 70000, 堂食: 0 },
          income: { 工资: 1200000 },
        },
        category_counts: {
          expense: { 外卖: 2, 日常购物: 3, 日用购物: 1, 未分类: 1 },
          income: { 工资: 1 },
        },
      },
    });
  });

  const source = await budgetImportSource(
    {
      book_id: 'demo',
      revision: 9,
      settings: { categories: { 外卖: '餐饮', 日常购物: '购物', 日用购物: '购物' } },
      assets: { personal_account_ids: ['a1', 'a2'] },
    },
    '2026-11',
  );
  assert.equal(seen.length, 1);
  assert.equal(seen[0].view, 'summary');
  assert.equal(seen[0].start, '2026-11-01');
  assert.equal(seen[0].end, '2026-12-01');
  assert.equal(seen[0].account_ids, '["a1","a2"]');
  assert.equal(source.total_expense_cents, 350000);
  assert.equal(source.uncategorized_cents, 70000);
  assert.equal(source.has_category_tree, true);
  assert.deepEqual(source.expense_categories, [
    { category: '外卖', cents: 120000, count: 2 },
    { category: '日常购物', cents: 100000, count: 3 },
    { category: '日用购物', cents: 60000, count: 1 },
  ]);
  assert.deepEqual(source.group_categories, [
    {
      category: '购物',
      cents: 160000,
      count: 4,
      children: [
        { category: '日常购物', cents: 100000, count: 3 },
        { category: '日用购物', cents: 60000, count: 1 },
      ],
    },
    {
      category: '餐饮',
      cents: 120000,
      count: 2,
      children: [{ category: '外卖', cents: 120000, count: 2 }],
    },
  ]);
  assert.equal(source.budget_spent_cents['餐饮'], 120000);
  assert.deepEqual(source.income_categories, [{ category: '工资', cents: 1200000, count: 1 }]);
});

test('buildBudgetDraft respects group/detail granularity, top-5 default, and skips duplicate child budgets in group mode', () => {
  const source = {
    total_expense_cents: 600000,
    has_category_tree: true,
    budget_spent_cents: { '': 600000, 餐饮: 120000, 购物: 100000 },
    expense_categories: [
      { category: '外卖', cents: 120000, count: 3 },
      { category: '日常购物', cents: 100000, count: 2 },
      { category: '交通', cents: 90000, count: 2 },
      { category: '居住', cents: 80000, count: 1 },
      { category: '娱乐', cents: 70000, count: 1 },
      { category: '医疗', cents: 60000, count: 1 },
    ],
    group_categories: [
      { category: '餐饮', cents: 120000, count: 3, children: [{ category: '外卖', cents: 120000, count: 3 }] },
      { category: '购物', cents: 100000, count: 2, children: [{ category: '日常购物', cents: 100000, count: 2 }] },
    ],
  };
  const existingBudgets = [
    { category: '', limit_cents: 500000 },
    { category: '外卖', limit_cents: 150000 },
    { category: '医疗', limit_cents: 80000 },
    { category: '宠物', limit_cents: 30000 },
  ];

  // Detail mode: top 5 + existing budgeted ('医疗') start checked; '宠物' unchecked
  const detailDraft = buildBudgetDraft({ source, existingBudgets, granularity: 'detail', defaultSelectedLimit: 5 });
  assert.equal(detailDraft.granularity, 'detail');
  assert.deepEqual(
    detailDraft.rows.map(r => [r.category, r.included, r.origin]),
    [
      ['外卖', true, 'actual'],
      ['日常购物', true, 'actual'],
      ['交通', true, 'actual'],
      ['居住', true, 'actual'],
      ['娱乐', true, 'actual'],
      ['医疗', true, 'actual'],
      ['宠物', false, 'existing'],
    ],
  );

  // Group mode: skips '外卖' because it is already a child of '餐饮'
  const groupDraft = buildBudgetDraft({ source, existingBudgets, granularity: 'group', defaultSelectedLimit: 5 });
  assert.equal(groupDraft.granularity, 'group');
  assert.deepEqual(
    groupDraft.rows.map(r => [r.category, r.included, r.origin]),
    [
      ['餐饮', true, 'actual'],
      ['购物', true, 'actual'],
      ['医疗', false, 'existing'],
      ['宠物', false, 'existing'],
    ],
  );
  assert.ok(groupDraft.total.sliderMaxCents >= groupDraft.total.actualCents);
  assert.ok(groupDraft.rows[0].sliderStepCents > 0);
});

test('sliderBounds and expandSliderMax scale cleanly across small, medium, and large amounts', () => {
  const zero = sliderBounds({ actualCents: 0, existingCents: 0, currentCents: 0 });
  assert.equal(zero.maxCents, 200000);
  assert.equal(zero.minCents, 0);
  assert.equal(zero.maxCents % zero.stepCents, 0);

  const small = sliderBounds({ actualCents: 5000, currentCents: 5000 });
  assert.ok(small.maxCents >= 50000);
  assert.equal(small.stepCents, 5000);

  const med = sliderBounds({ actualCents: 180000, currentCents: 180000 });
  assert.equal(med.stepCents, 10000);
  assert.equal(med.maxCents, 360000);

  const large = sliderBounds({ actualCents: 1500000, currentCents: 1500000 });
  assert.equal(large.stepCents, 100000);
  assert.equal(large.maxCents, 3000000);

  assert.equal(expandSliderMax(360000, 300000, 10000), 360000);
  assert.equal(expandSliderMax(360000, 415000, 10000), 420000);
});

test('suggestCategoryParents and validateCategoryTree exclude income categories, omit self-maps, and reject cycles', () => {
  const suggested = suggestCategoryParents(['餐饮美食', '日常购物', '日用购物', '居住生活', '工资收入', '自定义分类'], {});
  assert.deepEqual(suggested, {
    餐饮美食: '餐饮',
    日常购物: '购物',
    日用购物: '购物',
  });
  assert.equal('居住生活' in suggested, false);
  assert.equal('工资收入' in suggested, false);

  const valid = validateCategoryTree({ 日常购物: '购物', 居住生活: '居住生活', 空: '' });
  assert.equal(valid.valid, true);
  assert.deepEqual(valid.cleaned, { 日常购物: '购物' });

  const cycle = validateCategoryTree({ A: 'B', B: 'A' });
  assert.equal(cycle.valid, false);
  assert.ok(cycle.error.includes('循环'));
});

test('batch adjustment helpers operate only on checked valid rows using exact integer cents', () => {
  const draft = {
    total: { included: true, amount: '2250.00', actualCents: 225000, existingCents: null, sliderMaxCents: 450000, sliderStepCents: 10000 },
    rows: [
      { category: '餐饮', included: true, amount: '1250.00', actualCents: 125000, existingCents: null, origin: 'actual', sliderMaxCents: 250000, sliderStepCents: 10000 },
      { category: '交通', included: false, amount: '1000.00', actualCents: 100000, existingCents: null, origin: 'actual', sliderMaxCents: 200000, sliderStepCents: 10000 },
      { category: '日用', included: true, amount: 'invalid', actualCents: 0, existingCents: null, origin: 'custom', sliderMaxCents: 200000, sliderStepCents: 10000 },
    ],
  };
  const scaled = applyScaleToDraft(draft, 9, 10);
  assert.equal(scaled.total.amount, '2025.00');
  assert.equal(scaled.rows[0].amount, '1125.00');
  assert.equal(scaled.rows[1].amount, '1000.00');
  assert.equal(scaled.rows[2].amount, 'invalid');

  const rounded = applyRoundUpDraft(scaled, 10000);
  assert.equal(rounded.total.amount, '2100.00');
  assert.equal(rounded.rows[0].amount, '1200.00');
  assert.equal(rounded.rows[1].amount, '1000.00');

  assert.deepEqual(sumCheckedCategoriesCents(rounded.rows), {
    sumCents: 120000,
    checkedCount: 2,
    invalidCount: 1,
  });
  const synced = syncTotalToCategories(rounded);
  assert.equal(synced.total.amount, '1200.00');
});

test('addCustomCategoryRow validates name, duplicates, positive amount, and initializes slider bounds', () => {
  const source = { budget_spent_cents: { 医疗: 5000 } };
  const base = buildBudgetDraft({ source: { total_expense_cents: 0, expense_categories: [], budget_spent_cents: {} } });
  assert.equal(addCustomCategoryRow(base, { category: '  ', amount: '100', source }).error, '请输入分类名称');
  assert.equal(addCustomCategoryRow(base, { category: '医疗', amount: '0', source }).error, '金额须大于 0');

  const added = addCustomCategoryRow(base, { category: '医疗', amount: '200.50', source });
  assert.equal(added.error, '');
  assert.equal(added.draft.rows.length, 1);
  assert.equal(added.draft.rows[0].actualCents, 5000);
  assert.equal(added.draft.rows[0].amount, '200.50');
  assert.ok(added.draft.rows[0].sliderMaxCents >= 20050);
  assert.equal(addCustomCategoryRow(added.draft, { category: '医疗', amount: '100', source }).error, '该分类已在列表中');
});

test('buildBudgetBatchPayload builds month/template payloads, validates errors, and never emits delete', () => {
  const draft = {
    total: { included: true, amount: '3000.00', actualCents: 250000, existingCents: 280000 },
    rows: [
      { category: '餐饮', included: true, amount: '1500.50', actualCents: 120000, existingCents: null },
      { category: '购物', included: false, amount: '800.00', actualCents: 0, existingCents: 80000 },
    ],
  };

  const monthly = buildBudgetBatchPayload({ targetMonth: '2026-12', targetScope: 'month', draft });
  assert.deepEqual(monthly.payload, {
    action: 'budget',
    items: [
      { month: '2026-12', category: '', cents: 300000 },
      { month: '2026-12', category: '餐饮', cents: 150050 },
    ],
  });
  for (const item of monthly.payload.items) assert.equal('delete' in item, false);

  const templated = buildBudgetBatchPayload({ targetMonth: '2026-12', targetScope: 'template', draft });
  assert.deepEqual(templated.payload, {
    action: 'budget',
    items: [
      { month: '', category: '', cents: 300000 },
      { month: '', category: '餐饮', cents: 150050 },
    ],
  });

  const empty = buildBudgetBatchPayload({
    targetMonth: '2026-12',
    draft: { total: { ...draft.total, included: false }, rows: [{ ...draft.rows[0], included: false }] },
  });
  assert.equal(empty.payload, null);
  assert.ok(empty.errors.form);

  const invalid = buildBudgetBatchPayload({
    targetMonth: '2026-12',
    draft: {
      total: { ...draft.total, amount: '0' },
      rows: [{ ...draft.rows[0], amount: '-12.3' }],
    },
  });
  assert.equal(invalid.payload, null);
  assert.ok(invalid.errors.total);
  assert.ok(invalid.errors.rows['餐饮']);
});
