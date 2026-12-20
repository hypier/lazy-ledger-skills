import React, { useId, useMemo, useState } from 'react';
import { CategoryIcon } from '../../category-icons.jsx';
import { confirmation, previewRequest, write } from '../../workbench-api.mjs';
import { normalizeCategoryParents, rootCategory } from '../../workbench-view.mjs';
import { Icon } from '../icons.jsx';
import {
  INCOME_CATEGORY_SET,
  STANDARD_GROUP_NAMES,
  suggestCategoryParents,
  validateCategoryTree,
} from './budget-planner-model.mjs';

export function CategoryGroupEditor({ data, source, onCancel, onSaved }) {
  const listId = useId();
  const existingParents = useMemo(
    () => normalizeCategoryParents(data.settings?.categories),
    [data.settings?.categories],
  );
  const hadExisting = Object.keys(existingParents).length > 0;

  const expenseCategories = useMemo(() => {
    const names = new Set();
    for (const raw of [
      ...(data.options?.categories || []),
      ...(source?.expense_categories || []).map(item => item.category),
      ...Object.keys(existingParents),
    ]) {
      const name = String(raw ?? '').trim();
      if (!name || name === '本月总额' || name === '未分类' || INCOME_CATEGORY_SET.has(name)) continue;
      names.add(name);
    }
    return [...names].sort((a, b) => a.localeCompare(b, 'zh-CN'));
  }, [data.options?.categories, source?.expense_categories, existingParents]);

  const [mapping, setMapping] = useState(() => (
    hadExisting ? { ...existingParents } : suggestCategoryParents(expenseCategories, {})
  ));
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [trial, setTrial] = useState(null);

  const previewGroups = useMemo(() => {
    const { valid, cleaned } = validateCategoryTree(mapping);
    const activeMap = valid ? cleaned : {};
    const grouped = new Map();
    for (const cat of expenseCategories) {
      const root = rootCategory(cat, activeMap);
      const list = grouped.get(root) || [];
      if (cat !== root || !list.includes(cat)) list.push(cat);
      grouped.set(root, list);
    }
    return [...grouped.entries()]
      .sort(([a, ac], [b, bc]) => bc.length - ac.length || a.localeCompare(b, 'zh-CN'));
  }, [expenseCategories, mapping]);

  const datalistChoices = useMemo(() => {
    const values = new Set(STANDARD_GROUP_NAMES);
    for (const parent of Object.values(mapping)) {
      const trimmed = String(parent ?? '').trim();
      if (trimmed) values.add(trimmed);
    }
    return [...values];
  }, [mapping]);

  function setParent(category, value) {
    setMapping(prev => {
      const next = { ...prev };
      if (!value) delete next[category];
      else next[category] = value;
      return next;
    });
    setError('');
  }

  function applySuggested() {
    setMapping(suggestCategoryParents(expenseCategories, {}));
    setError('');
  }

  function clearAll() {
    const next = { ...mapping };
    for (const cat of expenseCategories) delete next[cat];
    setMapping(next);
    setError('');
  }

  async function handlePreview() {
    if (busy) return;
    setError('');
    const merged = { ...existingParents };
    for (const cat of expenseCategories) {
      const val = String(mapping[cat] ?? '').trim();
      if (!val || val === cat) delete merged[cat];
      else merged[cat] = val;
    }
    const { valid, cleaned, error: treeError } = validateCategoryTree(merged);
    if (!valid) {
      setError(treeError);
      return;
    }
    setBusy(true);
    try {
      const payload = { action: 'settings', items: [{ categories: cleaned }] };
      const request = previewRequest(data, payload);
      const receipt = await write(request);
      setTrial({
        cleaned,
        request,
        receipt,
        commit: confirmation(request, receipt),
      });
    } catch (err) {
      setError(err.message || '大类设置预览失败，请稍后重试。');
    } finally {
      setBusy(false);
    }
  }

  async function handleConfirm() {
    if (!trial?.commit || busy) return;
    setError('');
    setBusy(true);
    try {
      await write(trial.commit);
      onSaved?.();
    } catch (err) {
      setError(err.message || '保存大类设置失败，可用原请求重试。');
    } finally {
      setBusy(false);
    }
  }

  return <div className="fa-group-editor" role="region" aria-label="配置支出大类">
    <div className="fa-planner-head">
      <div>
        <h4>配置支出大类</h4>
        <p className="fa-planner-sub">
          {hadExisting
            ? '修改后将同步更新大类预算的已用汇总与流水下钻范围。'
            : '已生成推荐大类分组，可按需微调后保存；保存后按大类导入会自动汇总下属细分类。'}
        </p>
      </div>
      <div className="fa-planner-head-controls">
        {!trial && <>
          <button type="button" className="fa-ghost" disabled={busy} onClick={applySuggested}>套用推荐分组</button>
          <button type="button" className="fa-ghost" disabled={busy} onClick={clearAll}>全部设为独立分类</button>
        </>}
        <button type="button" className="fa-ghost fa-planner-close" aria-label="关闭大类配置"
          disabled={busy} onClick={onCancel}><Icon name="close" /></button>
      </div>
    </div>

    <datalist id={listId}>
      {datalistChoices.map(name => <option key={name} value={name} />)}
    </datalist>

    <div className="fa-group-preview" aria-label="大类分组预览">
      {previewGroups.map(([group, members]) => (
        <div key={group} className="fa-group-preview-card">
          <strong>{group} <span className="fa-count-pill">{members.length}</span></strong>
          <small>{members.join('、')}</small>
        </div>
      ))}
    </div>

    {!trial ? <>
      <ul className="fa-group-list">
        {expenseCategories.map(cat => (
          <li key={cat} className="fa-group-item">
            <span className="fa-group-cat">
              <span className="fa-planner-cat-icon"><CategoryIcon category={cat} /></span>
              <strong>{cat}</strong>
            </span>
            <input type="text" list={listId} aria-label={cat + '所属大类'}
              value={mapping[cat] || ''} placeholder="留空则独立成类"
              onChange={e => setParent(cat, e.target.value)} />
          </li>
        ))}
      </ul>
      {error && <p className="fa-error" role="alert">{error}</p>}
      <div className="fa-planner-foot">
        <small className="fa-planner-summary-text">
          共 {expenseCategories.length} 个支出分类 → 归为 {previewGroups.length} 个大类
        </small>
        <div className="fa-planner-foot-actions">
          <button type="button" className="fa-ghost" disabled={busy} onClick={onCancel}>取消</button>
          <button type="button" className="fa-primary-btn" disabled={busy} onClick={handlePreview}>
            {busy ? '正在试算…' : '预览大类设置'}
          </button>
        </div>
      </div>
    </> : <>
      <div className="fa-planner-preview-banner" role="status">
        <strong>尚未保存 · 将写入 {Object.keys(trial.cleaned).length} 条分类归属映射</strong>
        <small>操作编号 {trial.request.op_id} · 预览摘要 {trial.receipt.result_hash}</small>
      </div>
      {error && <p className="fa-error" role="alert">{error}</p>}
      <div className="fa-planner-foot">
        <small className="fa-planner-summary-text">确认后写入账本设置，可在「撤销操作」中整体撤销。</small>
        <div className="fa-planner-foot-actions">
          <button type="button" className="fa-ghost" disabled={busy}
            onClick={() => { setTrial(null); setError(''); }}>返回修改</button>
          <button type="button" className="fa-primary-btn" disabled={busy} onClick={handleConfirm}>
            {busy ? '正在保存…' : error ? '用原请求重试' : '确认保存大类'}
          </button>
        </div>
      </div>
    </>}
  </div>;
}
