import React, { useContext, useEffect, useRef, useState } from 'react';
import { WorkbenchContext, Section } from './workbench-panels.jsx';

// Only a browser's already installed on-device model may be used. No network fallback or model download.
export function LocalAnalysis() {
  const { data } = useContext(WorkbenchContext);
  const [message, setMessage] = useState('');
  const [busy, setBusy] = useState(false);
  const current = useRef(null);
  useEffect(() => () => current.current?.abort(), []);
  async function run() {
    if (current.current) return;
    const controller = new AbortController();
    current.current = controller;
    const { signal } = controller;
    setBusy(true);
    setMessage('');
    let session, timer;
    function release() {
      clearTimeout(timer);
      session?.destroy?.();
      session = null;
    }
    signal.addEventListener('abort', release, { once: true });
    try {
      const model = window.LanguageModel;
      // Offline browsers can expose the API but never settle the availability check.
      const state = await Promise.race([
        model?.availability(),
        new Promise((_, reject) => { timer = setTimeout(() => reject(new Error('timeout')), 3000); }),
      ]);
      if (signal.aborted) return;
      if (state !== 'available') {
        setMessage('此浏览器没有可用的本机 AI。仍可查看收支、预算和体检结果。');
        return;
      }
      const { income, expense, refund, net } = data.totals;
      const summary = { month: data.month, currency: data.currency, income, expense, refund, net };
      session = await model.create();
      if (signal.aborted) return;
      const text = await session.prompt('用简短中文解释已记录的月度收支，不推断原因或账单完整性。仅依据以下汇总。' + JSON.stringify(summary));
      if (!signal.aborted) setMessage(text || '本机 AI 未返回解读。');
    } catch {
      if (!signal.aborted) setMessage('本机 AI 暂时不可用，账本功能仍可使用。');
    } finally {
      signal.removeEventListener('abort', release);
      current.current = null;
      release();
      if (!signal.aborted) setBusy(false);
    }
  }
  return <Section title="AI 分析" action={<button className="wb-button" type="button" onClick={run}
    disabled={busy || !data.monthly_report.count}>{busy ? '解读中…' : '在本机解读'}</button>}>
    <p className="wb-note">仅在点击后使用浏览器内置 AI，读取月份、币种和四项收支合计。解读仅供参考。</p>
    {message && <p role="status" className="wb-analysis-text">{message}</p>}
  </Section>;
}
