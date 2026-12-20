import React, { useEffect, useId, useRef, useState } from 'react';
import { CategoryIcon } from '../../category-icons.jsx';
import { currencySymbol } from '../../money-display.mjs';
import { confirmation, previewRequest, write } from '../../workbench-api.mjs';
import { money } from '../../workbench-panels.jsx';
import { budgetImportSource, shiftMonth } from '../../workbench-view.mjs';
import { decimal } from '../entries/fields.mjs';
import { Loading } from '../loading.jsx';
import { Icon } from '../icons.jsx';
import { CategoryGroupEditor } from './category-groups.jsx';
import {
  addCustomCategoryRow,
  applyRoundUpDraft,
  applyScaleToDraft,
  buildBudgetBatchPayload,
  buildBudgetDraft,
  expandSliderMax,
  parsePositiveCents,
  sumCheckedCategoriesCents,
  syncTotalToCategories,
} from './budget-planner-model.mjs';

const monthLabel = value => value.slice(0, 4) + ' 年 ' + Number(value.slice(-2)) + ' 月';

function safePositiveCents(text) {
  try {
    return parsePositiveCents(text);
  } catch {
    return null;
  }
}

function DeltaBadge({ amountText, actualCents, currency, origin, existingCents }) {
  const nextCents = safePositiveCents(amountText);
  if (nextCents == null) return null;
  if (!actualCents) {
    return <span className="fa-planner-delta">{origin === 'existing' || existingCents != null ? '保留/调整原预算' : '新增预算'}</span>;
  }
  const diff = nextCents - actualCents;
  if (diff === 0) return <span className="fa-planner-delta">与实际一致</span>;
  const sign = diff > 0 ? '+' : '−';
  const cls = diff > 0 ? 'fa-planner-delta fa-delta-up' : 'fa-planner-delta fa-delta-down';
  return <span className={cls}>较实际 {sign}{money(Math.abs(diff) / 100, currency)}</span>;
}

function meterOffset(ratio) {
  const clamped = Math.min(1, Math.max(0, ratio || 0));
  return 'calc(' + clamped + ' * (100% - var(--fa-meter-thumb)) + var(--fa-meter-thumb) / 2)';
}

function BudgetBarAndSlider({
  label,
  amountText,
  actualCents,
  basisCents,
  basisLabel,
  sliderMin,
  sliderMax,
  sliderStep,
  currency,
  onSlide,
}) {
  const currentCents = safePositiveCents(amountText) ?? 0;
  const safeBasis = Math.max(basisCents || 0, 1);
  const sharePct = basisCents > 0 ? Math.min(100, Math.round(currentCents / safeBasis * 1000) / 10) : 0;
  const toneClass = actualCents > 0 && currentCents > 0
    ? (currentCents < actualCents ? 'fa-bar-tight' : currentCents > actualCents ? 'fa-bar-loose' : 'fa-bar-match')
    : 'fa-bar-match';
  const safeMin = 0;
  const safeStep = Math.max(1, sliderStep || 1000);
  const safeMax = Math.max(safeStep, sliderMax || 50000);
  const sliderVal = Math.min(safeMax, Math.max(safeMin, currentCents));
  const rangeStep = currentCents > 0 && currentCents % 100 !== 0 ? 1 : 100;
  const span = Math.max(1, safeMax - safeMin);
  const fillRatio = currentCents <= 0 ? 0 : Math.min(1, currentCents / span);
  const actualRatio = actualCents > 0 ? Math.min(1, Math.max(0, actualCents / span)) : null;
  const fillWidth = fillRatio <= 0 ? '0px' : meterOffset(fillRatio);
  const actualOffset = actualRatio == null ? null : meterOffset(actualRatio);

  return <div className="fa-planner-visual">
    <div className="fa-planner-meter">
      <div className="fa-planner-meter-track">
        <div className="fa-planner-bar" role="presentation">
          {actualOffset != null && <>
            <span className="fa-planner-bar-ghost" style={{ width: actualOffset }} />
            <span className="fa-planner-bar-tick" style={{ left: actualOffset }}
              title={'参考实际：' + money(actualCents / 100, currency)} />
          </>}
          <span className={'fa-planner-bar-fill ' + toneClass} style={{ width: fillWidth }} />
        </div>
        <input type="range" className="fa-planner-slider" aria-label={label + '滑块'}
          min={safeMin} max={safeMax} step={rangeStep} value={sliderVal}
          onChange={e => {
            const raw = Number(e.target.value);
            onSlide(raw > 0 ? raw : 100);
          }} />
      </div>
      <span className="fa-planner-bar-pct">{basisLabel} {sharePct}%</span>
    </div>
    <div className="fa-planner-slider-bounds" aria-hidden="true">
      <span>{money(safeMin / 100, currency)}</span>
      <span>{actualOffset != null ? '竖线为参考实际' : '拖动进度条微调'}</span>
      <span>{money(safeMax / 100, currency)}</span>
    </div>
  </div>;
}

export function BudgetPlanner({
  data,
  month,
  initialSource = 'current',
  privateMode,
  onClose,
  onSaved,
  onSettingsChanged,
}) {
  const datalistId = useId();
  const amountInputRef = useRef(null);
  const [sourceMode, setSourceMode] = useState(initialSource);
  const [granularity, setGranularity] = useState('auto');
  const [showGroupEditor, setShowGroupEditor] = useState(false);
  const [targetScope, setTargetScope] = useState('month');
  const [retryCount, setRetryCount] = useState(0);
  const [sourceState, setSourceState] = useState({ loading: false, source: null, error: null });
  const [draft, setDraft] = useState(null);
  const [newCategory, setNewCategory] = useState('');
  const [newAmount, setNewAmount] = useState('');
  const [addError, setAddError] = useState('');
  const [errors, setErrors] = useState({ rows: {} });
  const [submitError, setSubmitError] = useState('');
  const [busy, setBusy] = useState(false);
  const [trial, setTrial] = useState(null);

  useEffect(() => {
    setSourceMode(initialSource);
  }, [initialSource]);

  const prevMonth = shiftMonth(month, -1);
  const canImportPrev = prevMonth >= '1900-01';
  const effectiveMode = sourceMode === 'previous' && canImportPrev ? 'previous' : 'current';
  const sourceMonth = effectiveMode === 'previous' ? prevMonth : month;
  const currency = data.currency;
  const symbol = currencySymbol(currency);
  const scopeLabel = targetScope === 'template' ? '每月通用模板' : monthLabel(month);
  const categoryTreeKey = JSON.stringify(data.settings?.categories || {});

  useEffect(() => {
    if (privateMode) return;
    const controller = new AbortController();
    setSourceState({ loading: true, source: null, error: null });
    setDraft(null);
    setTrial(null);
    setErrors({ rows: {} });
    setSubmitError('');
    setAddError('');
    budgetImportSource(data, sourceMonth, controller.signal).then(source => {
      if (controller.signal.aborted) return;
      setSourceState({ loading: false, source, error: null });
      const resolved = granularity === 'auto'
        ? (source.has_category_tree ? 'group' : 'detail')
        : (granularity === 'group' && !source.has_category_tree ? 'detail' : granularity);
      setDraft(buildBudgetDraft({ source, existingBudgets: data.budgets, granularity: resolved }));
    }).catch(error => {
      if (controller.signal.aborted) return;
      setSourceState({ loading: false, source: null, error });
    });
    return () => controller.abort();
  }, [data.book_id, data.revision, categoryTreeKey, sourceMonth, privateMode, retryCount]);

  if (privateMode) {
    return <section className="fa-planner" aria-label="导入收支设置预算">
      <div className="fa-planner-head">
        <h3>导入收支并调整 {monthLabel(month)} 预算</h3>
        <button type="button" className="fa-ghost" aria-label="关闭预算导入" onClick={onClose}>
          <Icon name="close" />
        </button>
      </div>
      <p className="fa-empty">请先显示金额再导入和调整预算。</p>
    </section>;
  }

  const source = sourceState.source;
  const effectiveGranularity = draft?.granularity || (source?.has_category_tree ? 'group' : 'detail');
  const unitLabel = effectiveGranularity === 'group' ? '大类' : '分类';
  const formatCents = value => money(value / 100, currency);
  const { sumCents: categorySumCents, checkedCount } = draft
    ? sumCheckedCategoriesCents(draft.rows)
    : { sumCents: 0, checkedCount: 0 };

  const currentTotalCents = draft?.total.included ? (safePositiveCents(draft.total.amount) ?? 0) : 0;
  let projectedSurplusCents = null;
  if (source && draft?.total.included && currentTotalCents > 0) {
    projectedSurplusCents = source.totals.income_cents + source.totals.refund_cents - currentTotalCents;
  }

  const totalBasisCents = source
    ? (source.totals.income_cents > 0
      ? Math.max(source.totals.income_cents, source.total_expense_cents, currentTotalCents)
      : Math.max(source.total_expense_cents, currentTotalCents, 1))
    : 1;
  const totalBasisLabel = source?.totals.income_cents > 0 ? '占参考收入' : '相对参考支出';

  const catBasisCents = draft?.total.included && currentTotalCents > 0
    ? currentTotalCents
    : Math.max(categorySumCents, source?.total_expense_cents || 0, 1);
  const catBasisLabel = draft?.total.included && currentTotalCents > 0 ? '占总预算' : '占已选合计';

  const activeRows = draft ? draft.rows.filter(row => row.included) : [];
  const optionalRows = draft ? draft.rows.filter(row => !row.included) : [];
  const usedCategories = new Set((draft?.rows || []).map(row => row.category));
  const candidatePool = effectiveGranularity === 'group' && source?.has_category_tree
    ? [...new Set([
      ...source.group_categories.map(g => g.category),
      ...(data.options?.categories || []).filter(name => !Object.hasOwn(source.category_parents, name)),
    ])]
    : (data.options?.categories || []);
  const availableCategories = [...new Set(candidatePool)]
    .filter(name => name && name !== '本月总额' && name !== '未分类' && !usedCategories.has(name));
  const allChecked = !!draft?.rows.length && draft.rows.every(row => row.included);
  const totalSelectedCount = (draft?.total.included ? 1 : 0) + checkedCount;

  function switchSource(nextMode) {
    if (nextMode === sourceMode || busy) return;
    setSourceMode(nextMode);
  }

  function switchGranularity(nextMode) {
    if (!source || busy) return;
    if (nextMode === 'group' && !source.has_category_tree) {
      setShowGroupEditor(true);
      return;
    }
    setGranularity(nextMode);
    setDraft(buildBudgetDraft({ source, existingBudgets: data.budgets, granularity: nextMode }));
    setErrors({ rows: {} });
    setTrial(null);
    setSubmitError('');
  }

  function updateTotal(patch) {
    setDraft(prev => prev && { ...prev, total: { ...prev.total, ...patch } });
    setErrors(prev => ({ ...prev, total: undefined, form: undefined }));
    setSubmitError('');
  }

  function handleTotalAmountInput(value) {
    const parsed = safePositiveCents(value);
    setDraft(prev => {
      if (!prev) return prev;
      const sliderMaxCents = parsed != null
        ? expandSliderMax(prev.total.sliderMaxCents, parsed, prev.total.sliderStepCents)
        : prev.total.sliderMaxCents;
      return { ...prev, total: { ...prev.total, amount: value, included: true, sliderMaxCents } };
    });
    setErrors(prev => ({ ...prev, total: undefined, form: undefined }));
    setSubmitError('');
  }

  function updateRow(category, patch) {
    setDraft(prev => prev && {
      ...prev,
      rows: prev.rows.map(row => row.category === category ? { ...row, ...patch } : row),
    });
    setErrors(prev => {
      if (!prev.rows?.[category] && !prev.form) return prev;
      const nextRows = { ...prev.rows };
      delete nextRows[category];
      return { ...prev, rows: nextRows, form: undefined };
    });
    setSubmitError('');
  }

  function handleRowAmountInput(category, value) {
    const parsed = safePositiveCents(value);
    setDraft(prev => prev && {
      ...prev,
      rows: prev.rows.map(row => {
        if (row.category !== category) return row;
        const sliderMaxCents = parsed != null
          ? expandSliderMax(row.sliderMaxCents, parsed, row.sliderStepCents)
          : row.sliderMaxCents;
        return { ...row, amount: value, included: true, sliderMaxCents };
      }),
    });
    setErrors(prev => {
      if (!prev.rows?.[category] && !prev.form) return prev;
      const nextRows = { ...prev.rows };
      delete nextRows[category];
      return { ...prev, rows: nextRows, form: undefined };
    });
    setSubmitError('');
  }

  function removeOrUncheckRow(row) {
    if (row.origin === 'custom') {
      setDraft(prev => prev && { ...prev, rows: prev.rows.filter(item => item.category !== row.category) });
      setErrors(prev => {
        const nextRows = { ...prev.rows };
        delete nextRows[row.category];
        return { ...prev, rows: nextRows };
      });
    } else {
      updateRow(row.category, { included: false });
    }
  }

  function toggleAllOrTop() {
    if (!draft) return;
    if (allChecked) {
      setDraft(prev => prev && {
        ...prev,
        rows: prev.rows.map((row, idx) => ({
          ...row,
          included: row.existingCents != null || idx < 5,
        })),
      });
    } else {
      setDraft(prev => prev && { ...prev, rows: prev.rows.map(row => ({ ...row, included: true })) });
    }
    setErrors({ rows: {} });
  }

  function handleAddCategory() {
    if (!draft) return;
    const result = addCustomCategoryRow(draft, {
      category: newCategory,
      amount: newAmount,
      source,
      existingBudgets: data.budgets,
    });
    if (result.error) {
      setAddError(result.error);
      return;
    }
    setDraft(result.draft);
    setNewCategory('');
    setNewAmount('');
    setAddError('');
    setErrors(prev => ({ ...prev, form: undefined }));
  }

  function restoreImported() {
    if (!source) return;
    setDraft(buildBudgetDraft({ source, existingBudgets: data.budgets, granularity: effectiveGranularity }));
    setErrors({ rows: {} });
    setSubmitError('');
    setAddError('');
  }

  async function handlePreview() {
    if (!draft || busy) return;
    setSubmitError('');
    const result = buildBudgetBatchPayload({ targetMonth: month, targetScope, draft });
    setErrors(result.errors);
    if (!result.payload) return;
    setBusy(true);
    try {
      const request = previewRequest(data, result.payload);
      const receipt = await write(request);
      setTrial({
        payload: result.payload,
        previewRows: result.previewRows,
        receipt,
        opId: request.op_id,
        commit: confirmation(request, receipt),
      });
    } catch (err) {
      setSubmitError(err.message || '预览失败，请稍后重试。');
    } finally {
      setBusy(false);
    }
  }

  async function handleConfirm() {
    if (!trial?.commit || busy) return;
    setSubmitError('');
    setBusy(true);
    try {
      const receipt = await write(trial.commit);
      onSaved?.({ count: trial.previewRows.length, opId: receipt.op_id, scopeLabel });
    } catch (err) {
      setSubmitError(err.message || '保存失败，可用原请求重试。');
    } finally {
      setBusy(false);
    }
  }

  return <section className="fa-planner" aria-label="导入收支设置预算">
    <div className="fa-planner-head">
      <div>
        <h3>导入收支并调整 {monthLabel(month)} 预算</h3>
        <p className="fa-planner-sub">按参考月份实际收支预填，拖动进度条或输入金额微调；确认前不会写入账本。</p>
      </div>
      <div className="fa-planner-head-controls">
        <div className="fa-planner-sources" role="group" aria-label="导入参考月份">
          <button type="button" aria-pressed={effectiveMode === 'current'} disabled={busy}
            onClick={() => switchSource('current')}>当月收支（{Number(month.slice(-2))} 月）</button>
          <button type="button" aria-pressed={effectiveMode === 'previous'} disabled={busy || !canImportPrev}
            onClick={() => switchSource('previous')}>上月收支（{Number(prevMonth.slice(-2))} 月）</button>
        </div>
        <button type="button" className="fa-ghost fa-planner-close" aria-label="关闭预算导入"
          disabled={busy} onClick={onClose}><Icon name="close" /></button>
      </div>
    </div>

    {sourceState.loading && <Loading>正在读取 {monthLabel(sourceMonth)} 实际收支…</Loading>}
    {!sourceState.loading && sourceState.error && <p className="fa-error" role="alert">
      {sourceState.error.message || '无法读取参考月份收支。'}
      <button type="button" onClick={() => setRetryCount(c => c + 1)}>重试</button>
    </p>}

    {!sourceState.loading && source && draft && <>
      <div className="fa-planner-summary" aria-label="参考月份实际收支">
        <div>
          <span>参考实际收入</span>
          <strong>{formatCents(source.totals.income_cents)}</strong>
        </div>
        <div>
          <span>参考实际支出</span>
          <strong className="fa-planner-expense">{formatCents(source.totals.expense_cents)}</strong>
        </div>
        {source.totals.refund_cents > 0 && <div>
          <span>参考退款</span>
          <strong className="fa-planner-refund">{formatCents(source.totals.refund_cents)}</strong>
        </div>}
        <div>
          <span>参考实际结余</span>
          <strong>{formatCents(source.totals.net_cents)}</strong>
        </div>
        <div className="fa-planner-surplus">
          <span>预计预算结余</span>
          <strong className={projectedSurplusCents == null ? '' : projectedSurplusCents >= 0 ? 'fa-delta-down' : 'fa-delta-up'}>
            {projectedSurplusCents == null ? '—' : formatCents(projectedSurplusCents)}
          </strong>
        </div>
      </div>

      {source.total_expense_cents === 0 && <p className="fa-note fa-planner-hint">
        {monthLabel(sourceMonth)}暂无个人支出记录，可切换参考月份或直接填写目标预算。
      </p>}
      {source.uncategorized_cents > 0 && <p className="fa-note fa-planner-hint">
        含未分类支出 {formatCents(source.uncategorized_cents)}，已计入总预算（未分类项不单独设分类预算）。
      </p>}

      {!trial && <>
        <div className="fa-planner-modebar">
          <div className="fa-planner-scope" role="group" aria-label="汇总粒度">
            <span className="fa-planner-scope-label">导入维度</span>
            <button type="button" aria-pressed={effectiveGranularity === 'group'} disabled={busy}
              onClick={() => switchGranularity('group')}>按大类</button>
            <button type="button" aria-pressed={effectiveGranularity === 'detail'} disabled={busy}
              onClick={() => switchGranularity('detail')}>按细分类</button>
          </div>
          <button type="button" className="fa-ghost" aria-pressed={showGroupEditor} disabled={busy}
            onClick={() => setShowGroupEditor(v => !v)}>配置大类</button>
          <div className="fa-planner-scope" role="group" aria-label="应用范围">
            <span className="fa-planner-scope-label">应用到</span>
            <button type="button" aria-pressed={targetScope === 'month'}
              onClick={() => setTargetScope('month')}>仅作用于 {monthLabel(month)}</button>
            <button type="button" aria-pressed={targetScope === 'template'}
              onClick={() => setTargetScope('template')}>设为每月通用模板</button>
          </div>
        </div>

        {!source.has_category_tree && !showGroupEditor && (
          <div className="fa-planner-group-banner" role="note">
            <span>
              当前账本的 {source.expense_categories.length} 个支出分类尚未归入大类。配置大类后可按大类汇总导入，不再把零碎细项全塞进预算。
            </span>
            <button type="button" className="fa-action" onClick={() => setShowGroupEditor(true)}>
              配置大类分组
            </button>
          </div>
        )}

        {showGroupEditor && (
          <CategoryGroupEditor
            data={data}
            source={source}
            onCancel={() => setShowGroupEditor(false)}
            onSaved={() => {
              setShowGroupEditor(false);
              setGranularity('group');
              onSettingsChanged?.();
            }}
          />
        )}
      </>}

      {!trial ? <>
        <div className={'fa-planner-total fa-planner-row-card' + (!draft.total.included ? ' fa-is-unchecked' : '')}>
          <div className="fa-planner-row-top">
            <div className="fa-planner-check">
              <input type="checkbox" aria-label="纳入总支出预算" checked={draft.total.included}
                onChange={e => updateTotal({ included: e.target.checked })} />
              <div>
                <strong>总支出预算</strong>
                <small>
                  参考实际 {formatCents(draft.total.actualCents)}
                  {draft.total.existingCents != null && ' · 原预算 ' + formatCents(draft.total.existingCents)}
                </small>
              </div>
            </div>
            <div className="fa-planner-row-right">
              <DeltaBadge amountText={draft.total.amount} actualCents={draft.total.actualCents}
                currency={currency} existingCents={draft.total.existingCents} />
              <div className="fa-planner-input-cell">
                <label className="fa-planner-input">
                  <span aria-hidden="true">{symbol}</span>
                  <input type="text" inputMode="decimal" aria-label="总支出预算额度"
                    value={draft.total.amount}
                    onChange={e => handleTotalAmountInput(e.target.value)} />
                </label>
                {errors.total && <small className="fa-planner-err" role="alert">{errors.total}</small>}
              </div>
            </div>
          </div>
          <BudgetBarAndSlider
            label="总支出预算"
            amountText={draft.total.amount}
            actualCents={draft.total.actualCents}
            basisCents={totalBasisCents}
            basisLabel={totalBasisLabel}
            sliderMin={draft.total.sliderMinCents}
            sliderMax={draft.total.sliderMaxCents}
            sliderStep={draft.total.sliderStepCents}
            currency={currency}
            onSlide={val => updateTotal({ amount: decimal(val), included: true })}
          />
        </div>

        <div className="fa-planner-tools" role="group" aria-label="批量微调">
          <button type="button" className="fa-ghost" disabled={categorySumCents <= 0}
            onClick={() => { setDraft(syncTotalToCategories(draft)); setErrors(prev => ({ ...prev, total: undefined })); }}>
            按已选{unitLabel}合计{categorySumCents > 0 ? '（' + formatCents(categorySumCents) + '）' : ''}
          </button>
          <button type="button" className="fa-ghost" onClick={() => {
            setDraft(applyScaleToDraft(draft, 9, 10));
            setErrors({ rows: {} });
          }}>整体 -10%</button>
          <button type="button" className="fa-ghost" onClick={() => {
            setDraft(applyRoundUpDraft(draft, 10000));
            setErrors({ rows: {} });
          }}>取整到百元</button>
          <button type="button" className="fa-ghost" onClick={restoreImported}>恢复导入值</button>
        </div>

        <div className="fa-planner-rows-head">
          <h4>
            已纳入{unitLabel}
            <span className="fa-count-pill">已选 {checkedCount} / {draft.rows.length} 项</span>
          </h4>
          {draft.rows.length > 0 && <button type="button" className="fa-ghost" onClick={toggleAllOrTop}>
            {allChecked ? '仅选前 5 项' : '全选'}
          </button>}
        </div>

        {activeRows.length === 0 ? <p className="fa-empty">尚未纳入任何{unitLabel}，可在下方展开按需加入。</p> :
          <ul className="fa-planner-rows">
            {activeRows.map(row => {
              const showChildren = row.children?.length > 1
                || (row.children?.length === 1 && row.children[0].category !== row.category);
              return <li key={row.category} className="fa-planner-row-card">
                <div className="fa-planner-row-top">
                  <div className="fa-planner-check">
                    <span className="fa-planner-cat-icon"><CategoryIcon category={row.category} /></span>
                    <div className="fa-planner-cat-info">
                      <div className="fa-planner-cat-title">
                        <strong>{row.category}</strong>
                        {row.actualCents > 0 && <span className="fa-planner-actual-inline">
                          实际 {formatCents(row.actualCents)}
                          {row.count > 0 ? ' · ' + row.count + ' 笔' : ''}
                        </span>}
                      </div>
                      <small>
                        {showChildren && <span className="fa-planner-children">
                          含：{row.children.map(c => c.category).join('、')}
                        </span>}
                        {showChildren && row.existingCents != null && ' · '}
                        {row.existingCents != null && '原预算 ' + formatCents(row.existingCents)}
                        {!showChildren && row.actualCents === 0 && row.existingCents == null && '该月无支出'}
                      </small>
                    </div>
                  </div>
                  <div className="fa-planner-row-right">
                    <DeltaBadge amountText={row.amount} actualCents={row.actualCents} currency={currency}
                      origin={row.origin} existingCents={row.existingCents} />
                    <div className="fa-planner-input-cell">
                      <label className="fa-planner-input">
                        <span aria-hidden="true">{symbol}</span>
                        <input type="text" inputMode="decimal" aria-label={row.category + '预算额度'}
                          value={row.amount}
                          onChange={e => handleRowAmountInput(row.category, e.target.value)} />
                      </label>
                      {errors.rows?.[row.category] &&
                        <small className="fa-planner-err" role="alert">{errors.rows[row.category]}</small>}
                    </div>
                    <button type="button" className="fa-ghost fa-planner-remove"
                      aria-label={row.origin === 'custom' ? '移除' + row.category : '移出' + row.category}
                      onClick={() => removeOrUncheckRow(row)}>
                      {row.origin === 'custom' ? '移除' : '移出'}
                    </button>
                  </div>
                </div>
                <BudgetBarAndSlider
                  label={row.category + '预算'}
                  amountText={row.amount}
                  actualCents={row.actualCents}
                  basisCents={catBasisCents}
                  basisLabel={catBasisLabel}
                  sliderMin={row.sliderMinCents}
                  sliderMax={row.sliderMaxCents}
                  sliderStep={row.sliderStepCents}
                  currency={currency}
                  onSlide={val => updateRow(row.category, { amount: decimal(val), included: true })}
                />
              </li>;
            })}
          </ul>}

        {optionalRows.length > 0 && (
          <details className="fa-planner-optional">
            <summary>其他未纳入{unitLabel}（{optionalRows.length} 项）· 点击展开按需加入</summary>
            <ul className="fa-planner-optional-list">
              {optionalRows.map(row => {
                const showChildren = row.children?.length > 1
                  || (row.children?.length === 1 && row.children[0].category !== row.category);
                return <li key={row.category} className="fa-planner-optional-row">
                  <span className="fa-planner-cat-icon"><CategoryIcon category={row.category} /></span>
                  <div className="fa-planner-cat-info">
                    <strong>{row.category}</strong>
                    <small>
                      {row.actualCents > 0 ? '实际 ' + formatCents(row.actualCents) : '该月无支出'}
                      {row.existingCents != null && ' · 保留原预算 ' + formatCents(row.existingCents)}
                      {showChildren && ' · 含：' + row.children.map(c => c.category).join('、')}
                    </small>
                  </div>
                  <button type="button" className="fa-action fa-planner-include-btn"
                    aria-label={'纳入' + row.category + '预算'}
                    onClick={() => updateRow(row.category, { included: true })}>+ 纳入</button>
                </li>;
              })}
            </ul>
          </details>
        )}

        <div className="fa-planner-add">
          <div className="fa-planner-add-controls">
            <input type="text" list={datalistId} aria-label="新增预算分类"
              placeholder={'输入或选择其他' + unitLabel} value={newCategory}
              onChange={e => { setNewCategory(e.target.value); setAddError(''); }} />
            <datalist id={datalistId}>
              {availableCategories.map(name => <option key={name} value={name} />)}
            </datalist>
            <label className="fa-planner-input">
              <span aria-hidden="true">{symbol}</span>
              <input ref={amountInputRef} type="text" inputMode="decimal" aria-label="新增分类预算额度"
                placeholder="额度（元）" value={newAmount}
                onChange={e => { setNewAmount(e.target.value); setAddError(''); }}
                onKeyDown={e => { if (e.key === 'Enter') { e.preventDefault(); handleAddCategory(); } }} />
            </label>
            <button type="button" className="fa-action" onClick={handleAddCategory}>
              <Icon name="plus" />添加{unitLabel}
            </button>
          </div>
          {addError && <small className="fa-planner-err" role="alert">{addError}</small>}
          {availableCategories.length > 0 && <div className="fa-planner-chips" aria-label="快速添加分类">
            {availableCategories.slice(0, 8).map(name =>
              <button key={name} type="button" className="fa-planner-chip" onClick={() => {
                setNewCategory(name);
                setAddError('');
                amountInputRef.current?.focus();
              }}>+ {name}</button>)}
          </div>}
        </div>

        {(errors.form || submitError) && <p className="fa-error" role="alert">{errors.form || submitError}</p>}

        <div className="fa-planner-foot">
          <small className="fa-planner-summary-text">
            已选 {totalSelectedCount} 项{draft.total.included ? '（含总预算）' : ''}
            {categorySumCents > 0 ? ' · 已选' + unitLabel + '合计 ' + formatCents(categorySumCents) : ''}
          </small>
          <div className="fa-planner-foot-actions">
            <button type="button" className="fa-ghost" disabled={busy} onClick={onClose}>取消</button>
            <button type="button" className="fa-primary-btn" disabled={busy} onClick={handlePreview}>
              {busy ? '正在试算…' : '预览变动'}
            </button>
          </div>
        </div>
      </> : <>
        <div className="fa-planner-preview-banner" role="status">
          <strong>尚未保存 · 将写入 {trial.previewRows.length} 项预算（{scopeLabel}）</strong>
          <small>操作编号 {trial.opId} · 预览摘要 {trial.receipt.result_hash}</small>
        </div>
        <div className="fa-planner-preview-scroll">
          <table className="fa-planner-preview" aria-label="预算变动预览">
            <thead><tr>
              <th scope="col">项目</th>
              <th scope="col">当前有效预算</th>
              <th scope="col">新预算</th>
              <th scope="col">较参考实际</th>
            </tr></thead>
            <tbody>{trial.previewRows.map(row => {
              const diff = row.actualCents > 0 ? row.nextCents - row.actualCents : null;
              return <tr key={row.key}>
                <th scope="row">{row.label}</th>
                <td>{row.existingCents != null ? formatCents(row.existingCents) : '未设置'}</td>
                <td><strong>{formatCents(row.nextCents)}</strong></td>
                <td className={diff == null ? '' : diff > 0 ? 'fa-delta-up' : diff < 0 ? 'fa-delta-down' : ''}>
                  {diff == null ? '—' : diff === 0 ? '持平' : (diff > 0 ? '+' : '−') + formatCents(Math.abs(diff))}
                </td>
              </tr>;
            })}</tbody>
          </table>
        </div>
        {submitError && <p className="fa-error" role="alert">{submitError}</p>}
        <div className="fa-planner-foot">
          <small className="fa-planner-summary-text">确认后一次性写入，可在「撤销操作」中整体撤销。</small>
          <div className="fa-planner-foot-actions">
            <button type="button" className="fa-ghost" disabled={busy}
              onClick={() => { setTrial(null); setSubmitError(''); }}>返回修改</button>
            <button type="button" className="fa-primary-btn" disabled={busy} onClick={handleConfirm}>
              {busy ? '正在保存…' : submitError ? '用原请求重试' : '确认保存'}
            </button>
          </div>
        </div>
      </>}
    </>}
  </section>;
}
