import { cents, decimal } from '../entries/fields.mjs';
import { normalizeCategoryParents } from '../../workbench-view.mjs';

export const INCOME_CATEGORY_SET = new Set([
  '收入', '其他收入', '工资', '工资收入', '工资/公司汇款', '工作收入', '奖金', '利息',
  '报销', '报销收入', '红包收入', '理财收益', '保险理赔', '税务', '税务/政府退费',
  '跨境收款', '转账', '退款',
]);

export const DEFAULT_GROUP_SUGGESTIONS = {
  外食: '餐饮', 咖啡茶饮: '餐饮', 买菜: '餐饮', 零食: '餐饮', 餐饮美食: '餐饮',
  服饰: '购物', 超市: '购物', 日用百货: '购物', 其他购物: '购物', 日常购物: '购物', 日用购物: '购物',
  物业: '居住生活', 生活服务: '居住生活', 通讯缴费: '居住生活',
  交通: '出行', 交通出行: '出行', 加油: '出行', 停车通行: '出行', 车辆养护: '出行', 旅游: '出行', 旅游出行: '出行',
  娱乐: '休闲订阅', 文化休闲: '休闲订阅', 软件服务: '休闲订阅', 数码订阅: '休闲订阅', 数字服务: '休闲订阅', 运动: '休闲订阅',
  医疗: '医疗宠物', 医疗保险: '医疗宠物', 宠物: '医疗宠物', 宠物医疗: '医疗宠物',
  红包: '人情往来', 人情: '人情往来', 人情支出: '人情往来',
  房贷还款: '金融借贷', 借贷还款: '金融借贷', 金融手续费: '金融借贷', 保险: '金融借贷', 理财: '金融借贷',
};

export const STANDARD_GROUP_NAMES = [
  '餐饮', '购物', '居住生活', '出行', '休闲订阅', '医疗宠物', '人情往来', '金融借贷', '教育', '其他',
];

export function isTotalBudgetRow(row) {
  return !row.category || row.category === '本月总额';
}

export function parsePositiveCents(text) {
  const trimmed = String(text ?? '').trim();
  if (!trimmed) throw new Error('请填写大于 0 的金额');
  const parsed = cents(trimmed);
  if (parsed <= 0) throw new Error('金额须大于 0');
  return parsed;
}

export function suggestCategoryParents(knownCategories = [], existingParents = {}) {
  const result = { ...normalizeCategoryParents(existingParents) };
  for (const raw of knownCategories) {
    const category = String(raw ?? '').trim();
    if (!category || category === '本月总额' || category === '未分类' || INCOME_CATEGORY_SET.has(category)) continue;
    if (Object.hasOwn(result, category)) continue;
    const suggested = DEFAULT_GROUP_SUGGESTIONS[category];
    if (suggested && suggested !== category) result[category] = suggested;
  }
  return result;
}

export function validateCategoryTree(parents) {
  const cleaned = {};
  for (const [rawKey, rawVal] of Object.entries(parents || {})) {
    const key = String(rawKey ?? '').trim();
    const val = String(rawVal ?? '').trim();
    if (!key || !val || key === val) continue;
    cleaned[key] = val;
  }
  for (const key of Object.keys(cleaned)) {
    const seen = new Set();
    let current = key;
    while (current && Object.hasOwn(cleaned, current)) {
      if (seen.has(current)) {
        return { valid: false, cleaned: {}, error: '分类归属存在循环引用，请调整。' };
      }
      seen.add(current);
      current = cleaned[current];
    }
  }
  return { valid: true, cleaned, error: '' };
}

export function sliderBounds({ actualCents = 0, existingCents = 0, currentCents = 0 } = {}) {
  const safeActual = Math.max(0, actualCents || 0);
  const safeExisting = Math.max(0, existingCents || 0);
  const safeCurrent = Math.max(0, currentCents || 0);
  const anchor = Math.max(safeActual, safeExisting, safeCurrent);
  const rawMax = anchor === 0
    ? 200000
    : Math.max(safeActual * 2, safeExisting * 1.5, safeCurrent * 1.5, 50000);
  const stepCents = rawMax <= 20000 ? 1000
    : rawMax <= 100000 ? 5000
      : rawMax <= 500000 ? 10000
        : rawMax <= 2000000 ? 50000
          : 100000;
  const maxCents = Math.max(stepCents, Math.ceil(rawMax / stepCents) * stepCents);
  // Start at 0 so every step stop is an exact multiple of stepCents (¥100, ¥200, ...).
  return { minCents: 0, maxCents, stepCents };
}

export function expandSliderMax(currentMax, nextCents, stepCents) {
  const safeStep = Math.max(1, stepCents || 1000);
  if (!Number.isSafeInteger(nextCents) || nextCents <= currentMax) return currentMax;
  return Math.ceil(nextCents / safeStep) * safeStep;
}

export function buildBudgetDraft({ source, existingBudgets = [], granularity = 'auto', defaultSelectedLimit = 5 }) {
  const effectiveGranularity = granularity === 'auto'
    ? (source?.has_category_tree ? 'group' : 'detail')
    : granularity;
  const entries = effectiveGranularity === 'group'
    ? (source?.group_categories || source?.expense_categories || [])
    : (source?.expense_categories || []);

  const existingTotal = existingBudgets.find(isTotalBudgetRow) || null;
  const existingCategories = existingBudgets.filter(row => !isTotalBudgetRow(row));
  const existingMap = new Map(existingCategories.map(row => [row.category, row]));
  const totalActual = source?.total_expense_cents || 0;
  const totalExisting = existingTotal?.limit_cents ?? null;
  const totalInitial = totalActual > 0 ? totalActual : (totalExisting ?? 0);
  const totalBounds = sliderBounds({
    actualCents: totalActual,
    existingCents: totalExisting ?? 0,
    currentCents: totalInitial,
  });

  const childNamesInGroups = new Set();
  const actualRows = entries.map((item, index) => {
    const children = item.children || [];
    if (effectiveGranularity === 'group') {
      for (const child of children) {
        if (child.category !== item.category) childNamesInGroups.add(child.category);
      }
    }
    const existing = existingMap.get(item.category);
    const bounds = sliderBounds({
      actualCents: item.cents,
      existingCents: existing?.limit_cents ?? 0,
      currentCents: item.cents,
    });
    return {
      category: item.category,
      included: existing != null || index < defaultSelectedLimit,
      amount: decimal(item.cents),
      actualCents: item.cents,
      count: item.count || 0,
      existingCents: existing?.limit_cents ?? null,
      origin: 'actual',
      children,
      sliderMinCents: bounds.minCents,
      sliderMaxCents: bounds.maxCents,
      sliderStepCents: bounds.stepCents,
    };
  });

  const seen = new Set(actualRows.map(row => row.category));
  const extraExisting = existingCategories
    .filter(row => !seen.has(row.category) && !(effectiveGranularity === 'group' && childNamesInGroups.has(row.category)))
    .map(row => {
      const actualCents = source?.budget_spent_cents?.[row.category] ?? 0;
      const bounds = sliderBounds({
        actualCents,
        existingCents: row.limit_cents,
        currentCents: row.limit_cents,
      });
      return {
        category: row.category,
        included: false,
        amount: decimal(row.limit_cents),
        actualCents,
        count: 0,
        existingCents: row.limit_cents,
        origin: 'existing',
        children: [],
        sliderMinCents: bounds.minCents,
        sliderMaxCents: bounds.maxCents,
        sliderStepCents: bounds.stepCents,
      };
    });

  return {
    granularity: effectiveGranularity,
    total: {
      included: totalActual > 0 || totalExisting != null,
      amount: decimal(totalInitial),
      actualCents: totalActual,
      existingCents: totalExisting,
      sliderMinCents: totalBounds.minCents,
      sliderMaxCents: totalBounds.maxCents,
      sliderStepCents: totalBounds.stepCents,
    },
    rows: [...actualRows, ...extraExisting],
  };
}

export function sumCheckedCategoriesCents(rows) {
  let sumCents = 0;
  let checkedCount = 0;
  let invalidCount = 0;
  for (const row of rows) {
    if (!row.included) continue;
    checkedCount += 1;
    try {
      sumCents += parsePositiveCents(row.amount);
    } catch {
      invalidCount += 1;
    }
  }
  return { sumCents, checkedCount, invalidCount };
}

function scaleItem(item, numerator, denominator) {
  if (!item.included) return item;
  try {
    const current = parsePositiveCents(item.amount);
    const next = Math.max(1, Math.round(current * numerator / denominator));
    const maxCents = expandSliderMax(item.sliderMaxCents || next, next, item.sliderStepCents);
    return { ...item, amount: decimal(next), sliderMaxCents: maxCents };
  } catch {
    return item;
  }
}

export function applyScaleToDraft(draft, numerator, denominator) {
  return {
    ...draft,
    total: scaleItem(draft.total, numerator, denominator),
    rows: draft.rows.map(row => scaleItem(row, numerator, denominator)),
  };
}

function roundUpItem(item, stepCents) {
  if (!item.included) return item;
  try {
    const current = parsePositiveCents(item.amount);
    const next = Math.ceil(current / stepCents) * stepCents;
    const maxCents = expandSliderMax(item.sliderMaxCents || next, next, item.sliderStepCents);
    return { ...item, amount: decimal(next), sliderMaxCents: maxCents };
  } catch {
    return item;
  }
}

export function applyRoundUpDraft(draft, stepCents = 10000) {
  return {
    ...draft,
    total: roundUpItem(draft.total, stepCents),
    rows: draft.rows.map(row => roundUpItem(row, stepCents)),
  };
}

export function syncTotalToCategories(draft) {
  const { sumCents } = sumCheckedCategoriesCents(draft.rows);
  if (sumCents <= 0) return draft;
  const maxCents = expandSliderMax(draft.total.sliderMaxCents || sumCents, sumCents, draft.total.sliderStepCents);
  return {
    ...draft,
    total: { ...draft.total, included: true, amount: decimal(sumCents), sliderMaxCents: maxCents },
  };
}

export function addCustomCategoryRow(draft, { category, amount, source, existingBudgets = [] }) {
  const trimmed = String(category ?? '').trim();
  if (!trimmed) return { draft, error: '请输入分类名称' };
  if (draft.rows.some(row => row.category === trimmed)) return { draft, error: '该分类已在列表中' };
  let parsedCents;
  try {
    parsedCents = parsePositiveCents(amount);
  } catch (err) {
    return { draft, error: err.message };
  }
  const existingMap = new Map(
    existingBudgets.filter(row => !isTotalBudgetRow(row)).map(row => [row.category, row])
  );
  const actualCents = source?.budget_spent_cents?.[trimmed] ?? 0;
  const existingCents = existingMap.get(trimmed)?.limit_cents ?? null;
  const bounds = sliderBounds({
    actualCents,
    existingCents: existingCents ?? 0,
    currentCents: parsedCents,
  });
  const nextRow = {
    category: trimmed,
    included: true,
    amount: decimal(parsedCents),
    actualCents,
    count: 0,
    existingCents,
    origin: 'custom',
    children: [],
    sliderMinCents: bounds.minCents,
    sliderMaxCents: bounds.maxCents,
    sliderStepCents: bounds.stepCents,
  };
  return { draft: { ...draft, rows: [...draft.rows, nextRow] }, error: '' };
}

export function buildBudgetBatchPayload({ targetMonth, targetScope = 'month', draft }) {
  const scopeMonth = targetScope === 'template' ? '' : targetMonth;
  const errors = { rows: {} };
  const items = [];
  const previewRows = [];

  if (draft.total.included) {
    try {
      const value = parsePositiveCents(draft.total.amount);
      items.push({ month: scopeMonth, category: '', cents: value });
      previewRows.push({
        key: '__total__',
        label: '总支出预算',
        category: '',
        existingCents: draft.total.existingCents,
        actualCents: draft.total.actualCents,
        nextCents: value,
      });
    } catch (err) {
      errors.total = err.message;
    }
  }

  const seen = new Set();
  for (const row of draft.rows) {
    if (!row.included) continue;
    if (seen.has(row.category)) {
      errors.rows[row.category] = '分类重复';
      continue;
    }
    seen.add(row.category);
    try {
      const value = parsePositiveCents(row.amount);
      items.push({ month: scopeMonth, category: row.category, cents: value });
      previewRows.push({
        key: row.category,
        label: row.category,
        category: row.category,
        existingCents: row.existingCents,
        actualCents: row.actualCents,
        nextCents: value,
      });
    } catch (err) {
      errors.rows[row.category] = err.message;
    }
  }

  if (!items.length && !errors.total && !Object.keys(errors.rows).length) {
    errors.form = '请至少勾选一项要保存的预算。';
  }
  const hasErrors = !!(errors.total || errors.form || Object.keys(errors.rows).length);
  return {
    payload: hasErrors ? null : { action: 'budget', items },
    previewRows,
    errors,
  };
}
