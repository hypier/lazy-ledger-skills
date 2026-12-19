import React, { useEffect, useRef, useState } from 'react';
import { Icon, Section, useReport } from './shared.jsx';

function OnDevice() {
  const { data, report } = useReport();
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState('');
  const current = useRef(null);
  useEffect(() => () => current.current?.abort(), []);

  async function run() {
    if (busy) return;
    setBusy(true);
    setMessage('');
    const controller = new AbortController();
    current.current = controller;
    const { signal } = controller;
    let session;
    let timer;
    const stop = () => {
      clearTimeout(timer);
      session?.destroy?.();
      session = null;
    };
    signal.addEventListener('abort', stop, { once: true });
    function timed(response, ms) {
      clearTimeout(timer);
      return Promise.race([response, new Promise((_, reject) => {
        timer = setTimeout(() => reject(new Error('timeout')), ms);
      })]);
    }
    let ended = false;
    try {
      const model = window.LanguageModel;
      const state = await timed(model?.availability(), 3000);
      if (signal.aborted) return;
      if (state !== 'available') {
        setMessage('此浏览器没有可用的本机 AI。仍可查看报表和支出体检。');
        return;
      }
      const pending = Promise.resolve(model.create()).then(value => {
        if (ended || signal.aborted) value?.destroy?.();
        else session = value;
      });
      await timed(pending, 15000);
      if (signal.aborted) return;
      const { income, expense, refund, net } = report.totals;
      const input = { month: report.month, currency: data.currency, income, expense, refund, net };
      const text = await timed(session.prompt('用简短中文解释已记录的月度收支，不推断原因或账单完整性。仅依据以下汇总。' +
        JSON.stringify(input)), 30000);
      if (!signal.aborted) setMessage(text?.trim() || '本机 AI 未返回解读。');
    } catch {
      if (!signal.aborted) setMessage('本机 AI 暂时不可用，仍可查看报表和支出体检。');
    } finally {
      ended = true;
      signal.removeEventListener('abort', stop);
      if (!signal.aborted) setBusy(false);
      stop();
    }
  }

  return <>
    <button type="button" className="ls-action" onClick={run} disabled={busy || !report.count}>
      <Icon name="ai" />{busy ? '解读中…' : '在本机解读'}
    </button>
    {message && <p className="ls-text" role="status">{message}</p>}
  </>;
}

export function LocalAnalysis() {
  const { hidden } = useReport();
  return <Section title="AI 分析">
    <p className="ls-note">仅在点击后使用浏览器中已安装的本机模型。仅读取月份、币种和四项收支合计。解读仅供参考。</p>
    {hidden ? <p className="ls-note">金额隐藏时暂停解读。</p> : <OnDevice />}
  </Section>;
}
