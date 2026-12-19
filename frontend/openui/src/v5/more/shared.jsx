import React, { createContext, useContext, useEffect, useLayoutEffect, useRef, useState } from 'react';
import * as api from '../../workbench-api.mjs';
import { money } from '../../workbench-panels.jsx';

export const Tools = createContext(null);
export const useTools = () => useContext(Tools);

const labels = {
  low_confidence: '分类待确认', category_type_mismatch: '分类与性质需核对', unmatched_refund: '退款待匹配',
  duplicate: '疑似重复', duplicate_suspected: '疑似重复', source_conflict: '来源单号冲突', own_transfer: '可能是账户调拨',
  credit_repayment: '可能是信用卡还款', stale_advance: '待收回垫付', negative_balance: '账户余额待核对',
  balance_difference: '余额差额待核对', statement_mismatch: '账单与流水不符', pending_category: '待分类',
  outlier: '大额支出', missing_recurring: '定期付款待核对', category_surge: '支出频次变化',
};
export const issueName = code => labels[code] || '待核对事项';

const paths = {
  bell: 'M4 17h16l-1.5-3.5L18 9a6 6 0 0 0-12 0l-.5 4.5L4 17ZM9.5 20a3 3 0 0 0 5 0',
  pulse: 'M2 12h5l3-8 4 16 3-8h5',
  month: 'M5 5h14q2 0 2 2v12q0 2-2 2H5q-2 0-2-2V7q0-2 2-2ZM3 10h18M8 3v4m8-4v4M7 16l3 2 6-5',
  files: 'M6 2h9l5 5v13a1 1 0 0 1-1 1H6a1 1 0 0 1-1-1V3a1 1 0 0 1 1-1Zm8 0v6h6M9 12h7m-7 4h5',
  search: 'M17 17l4 4M3 10.5a7.5 7.5 0 1 1 15 0 7.5 7.5 0 1 1-15 0Z',
  group: 'M2 6q0-2 2-2h5l3 3h8q2 0 2 2v9q0 2-2 2H4q-2 0-2-2ZM2 10h20M9 15h6m-3-3v6',
  book: 'M4 4h16v16H4ZM8 4v16m3-11h6m-6 4h4',
  account: 'M21 7H5a2 2 0 0 1 0-4h12v4M3 5v13a2 2 0 0 0 2 2h16V7m0 5h-6v4h6',
  arrow: 'm9 5 7 7-7 7', back: 'm15 5-7 7 7 7', close: 'M5 5l14 14M5 19 19 5',
  chart: 'M4 3v17h17M8 15l4-5 4 2 5-7',
};
export function Icon({ name }) {
  return <svg aria-hidden="true" width="22" height="22" fill="none" stroke="currentColor" strokeWidth="1.65"
    strokeLinecap="round" strokeLinejoin="round" viewBox="0 0 24 24"><path d={paths[name]} /></svg>;
}

export function Action({ children, primary, link, ...props }) {
  return <button type="button" className={primary ? 'mt-primary' : link ? 'mt-link' : 'mt-button'} {...props}>{children}</button>;
}

// Keep the real query in the calling form. As in the shell search, a password field
// protects the IME preedit, and committed edits leave only bullets in the DOM.
export function QueryInput({ value, onChange, type = 'text', ...props }) {
  const { privateMode } = useTools();
  const input = useRef(null);
  useLayoutEffect(() => {
    const display = privateMode ? '•'.repeat(value.length) : value;
    if (input.current.value !== display) input.current.value = display;
  }, [privateMode, value]);

  function edit(event) {
    if (event.nativeEvent.isComposing) return;
    const field = event.currentTarget;
    if (!privateMode) return onChange(field.value);
    // Preserve both unchanged ends when replacing a selection or inserting mid-query.
    const caret = field.selectionStart;
    const prefix = field.value.slice(0, caret);
    const { data } = event.nativeEvent;
    const added = data && prefix.endsWith(data) ? data : prefix.replace(/^•+/, '');
    const suffixLength = field.value.length - caret;
    const next = value.slice(0, caret - added.length) + added + value.slice(value.length - suffixLength);
    field.value = '•'.repeat(next.length);
    field.setSelectionRange(caret, caret);
    onChange(next);
  }
  return <input {...props} ref={input} type={privateMode ? 'password' : type} autoComplete="off"
    aria-description={privateMode ? '已隐藏输入内容，提交时使用原词。' : undefined}
    spellCheck={false} autoCorrect="off" autoCapitalize="none" enterKeyHint="search"
    onInput={edit} onCompositionEnd={edit} />;
}

export function Dialog({ title, close, busy = false, children }) {
  const ref = useRef(null);
  useLayoutEffect(() => {
    const node = ref.current;
    node.showModal();
    return () => node.close();
  }, []);
  return <dialog className="mt-dialog" aria-label={title} ref={ref}
    onCancel={event => {
      event.preventDefault();
      event.stopPropagation();
      if (!busy) close();
    }}>
    <div className="mt-dialog-head"><h2>{title}</h2>
      <Action link aria-label="关闭" disabled={busy} onClick={close}><Icon name="close" /></Action>
    </div>
    <div className="mt-content">{children}</div>
  </dialog>;
}

export function Feedback({ busy, error, retry }) {
  if (busy) return <p className="mt-wait" role="status">{busy}</p>;
  if (!error) return null;
  return <div role="alert" className="mt-error">{error} {retry && <Action link onClick={retry}>重试</Action>}</div>;
}

// Never show the previous month's records while the next request is outstanding.
export function useView(month, version, filters = {}, token) {
  const [state, setState] = useState({});
  const [attempt, setAttempt] = useState(0);
  const query = new URLSearchParams({ month: month || '', ...filters });
  if (token) query.set('rows_month', month);
  const search = query.toString();
  const key = JSON.stringify([search, version, token, attempt]);
  useEffect(() => {
    const controller = new AbortController();
    const { signal } = controller;
    api.workbench(search, signal, token).then(data => {
      if ((month && data.month !== month) || !data.write_token || !Array.isArray(data.transactions?.rows) ||
          (!token && (!Array.isArray(data.issues) || !Array.isArray(data.coverage?.sources)))) {
        throw new Error('Incomplete workbench projection');
      }
      if (!signal.aborted) setState({ key, data });
    }).catch(() => {
      if (!signal.aborted) setState({ key, error: '无法读取账本，请检查本地服务。' });
    });
    return () => controller.abort();
  }, [key, month, search, token]);
  const retry = () => setAttempt(n => n + 1);
  if (key !== state.key) return { busy: '正在读取账本…', retry };
  return { ...state, retry };
}

// A retry replays only the failed read, including its temporary inclusions and exclusions.
export function useInspection() {
  const { data, refresh } = useTools();
  const [state, setState] = useState({});
  async function run(message, request) {
    if (state.busy) return;
    setState(previous => ({ result: previous.result, busy: message }));
    try {
      const result = await request();
      if (result.write_token !== data.write_token || result.revision !== data.revision) {
        setState({ error: '账本已更新，请重新载入后再检查。', retry: refresh });
      } else {
        setState({ result });
      }
    } catch (error) {
      setState(previous => ({ result: previous.result, retry: () => run(message, request),
        error: error.code === 'Cannot analyze a future month' ? '请选择本月或已结束的月份。' : '检查未完成，请检查本地服务。' }));
    }
  }
  return { ...state, run };
}

// Match amounts inside recorded text, keeping dates and surrounding context as in entries.
// Chinese numerals need a currency marker so labels like 十一月交通 stay readable.
const dateOrTime = /\d{4}[-/](?:0?[1-9]|1[0-2])(?:[-/]\d{1,2})?(?![\d.．元])|(?:\d{4}年)?\d{1,2}月(?:\d{1,2}日)?|\d{1,2}:\d{2}(?::\d{2})?/;
const numeral = /[\p{N}零〇一二两兩三四五六七八九十百千万萬亿億壹贰貳叁參肆伍陆陸柒捌玖拾佰仟]/u.source;
const number = numeral + '+(?:[点點,.，．]' + numeral + '+)*';
const currency = /(?:\p{Sc}|人民币|人民幣|CNY|RMB)\s*/u;
const unit = /(?=\s*(?:[元圆圓块塊角毛]|分(?!钟|鐘|之|店|类|類)))/;
const digits = /[\p{Sc}\p{N}]+(?:[,.，．]\p{N}+)*/u;
const dateOrAmount = new RegExp('(' + dateOrTime.source + ')|' + currency.source + number + '|' +
  number + unit.source + '|' + digits.source, 'gu');

export function formatters(data, privateMode) {
  return {
    amount: value => privateMode ? '••••' : money(value, data.currency),
    text: value => privateMode && value != null
      ? String(value).replace(dateOrAmount, (_, date) => date || '••••') : value,
    account: id => data.options.accounts.find(item => item.id === id)?.name || id || '未指定账户',
  };
}
