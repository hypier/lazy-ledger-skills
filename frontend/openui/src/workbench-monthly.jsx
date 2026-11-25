import React, { useContext, useState } from 'react';
import { CategoryLabel } from './category-icons.jsx';
import { Icon } from './charts.jsx';
import { displayMoney } from './money-display.mjs';
import { WorkbenchContext } from './workbench-panels.jsx';

const metrics = [
  { id: 'income', label: '家庭收入' },
  { id: 'expense', label: '支出' },
  { id: 'refund', label: '退款' },
];
const palette = ['#35745d', '#ab593c', '#51738e', '#896d32', '#765581', '#48786c', '#a06c86', '#8c694d', '#5b7950', '#758394', '#8f785a', '#516c66'];
const numberFormat = new Intl.NumberFormat('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
const percentFormat = new Intl.NumberFormat('zh-CN', { style: 'percent', maximumFractionDigits: 1 });
const money = (value, currency) => displayMoney(numberFormat.format(value), currency);

function ReportSection({ title, action, children, className = '' }) {
  return <section className={'wb-card wb-month-panel ' + className} aria-label={title}>
    <div className="wb-section-head"><h2>{title}</h2>{action}</div>
    {children}
  </section>;
}

function MonthlyTotals({ report, currency, openRows }) {
  const counts = Object.fromEntries(report.by_type.map(({ id, count }) => [id, count]));
  return <section className="wb-month-summary" aria-label="本月收支摘要">
    <p className="wb-month-period">
      <strong>{report.month.slice(0, 4)} 年 {Number(report.month.slice(5))} 月</strong>
      <span>已记录 {report.count} 笔</span>
      {report.last_recorded && <span>当月记录至 {Number(report.last_recorded.slice(5, 7))} 月 {Number(report.last_recorded.slice(8))} 日</span>}
    </p>
    <div className="wb-metrics">
      {[...metrics, { id: 'net', label: '结余' }].map(({ id, label }) => <article key={id} className={'wb-metric wb-metric-' + id}>
        <div><span>{label}</span><Icon name={id} /></div>
        <strong>{money(report.totals[id], currency)}</strong>
        {id === 'net' ? <small>家庭收入 ＋ 退款 − 支出</small>
          : <div className="wb-month-metric-footer">
            <small className="wb-month-count">{counts[id]} 笔</small>
            <button className="wb-link" type="button" onClick={() => openRows({ basis: id })} aria-label={'查看本月' + label + '流水'}>查看流水 <span aria-hidden="true">↗</span></button>
          </div>}
      </article>)}
    </div>
  </section>;
}

function calendarDays(month, rows) {
  const [year, monthNumber] = month.split('-').map(Number);
  const count = new Date(Date.UTC(year, monthNumber, 0)).getUTCDate();
  const dates = new Map(rows.map(row => [row.date, row]));
  return Array.from({ length: count }, (_, index) => {
    const day = index + 1;
    const date = month + '-' + String(day).padStart(2, '0');
    return { day, date, row: dates.get(date) };
  });
}

const axisNumberFormat = new Intl.NumberFormat('zh-CN', { maximumFractionDigits: 2 });
const axisMoney = (value, currency) => displayMoney(axisNumberFormat.format(value), currency);

function dailyScale(values) {
  const high = Math.max(0, ...values);
  const low = Math.min(0, ...values);
  if (high === low) return { ticks: [{ value: 0, position: 100 }], y: () => 100, zero: 100 };
  const roughStep = Math.max(0.01, (high - low) / 4);
  const magnitude = 10 ** Math.floor(Math.log10(roughStep));
  const multiple = [1, 2, 2.5, 5, 10].find(value => value * magnitude >= roughStep);
  const step = multiple * magnitude;
  const top = Math.ceil(high / step);
  const bottom = Math.floor(low / step);
  const y = value => (top - value / step) / (top - bottom) * 100;
  const ticks = Array.from({ length: top - bottom + 1 }, (_, index) => {
    const value = (top - index) * step;
    return { value, position: index / (top - bottom) * 100 };
  });
  return { ticks, y, zero: y(0) };
}

function DailyChart({ report, currency, openRows }) {
  const [selectedDate, selectDate] = useState('');
  const [hoverDate, setHoverDate] = useState('');
  const dates = calendarDays(report.month, report.by_day);
  const recordedDays = dates.filter(day => day.row);
  const selected = recordedDays.find(day => day.date === selectedDate) || recordedDays.at(-1);
  const active = recordedDays.find(day => day.date === hoverDate) || selected;
  const series = metrics.map(metric => ({ ...metric, ...dailyScale(recordedDays.map(({ row }) => row[metric.id])) }));

  return <ReportSection title="每日收支" className="wb-month-trend" action={selected && <label>查看日期
    <select className="wb-compact" aria-label="查看日期" value={active.date} onChange={event => { selectDate(event.target.value); setHoverDate(''); }}>
      {recordedDays.map(day => <option key={day.date}>{day.date}</option>)}
    </select>
  </label>}>
    {active ? <>
      <div className="wb-month-day-details">
        <div className="wb-month-day-total">
          <button type="button" className="wb-link" onClick={() => openRows({ day: active.date })}>{active.date} 流水 ↗</button>
          <small className="wb-month-count">共 {active.row.count} 笔</small>
        </div>
        <div className="wb-month-legend">
          {metrics.map(({ id, label }) => <button type="button" className="wb-month-series" key={id} onClick={() => openRows({ day: active.date, basis: id })} aria-label={'查看' + active.date + label + '流水'}
            aria-description={`${money(active.row[id], currency)} · ${active.row.counts[id]} 笔`}>
            <span className={'wb-month-dot wb-month-' + id} aria-hidden="true"></span><span>{label}</span><strong>{money(active.row[id], currency)}</strong>
            <small className="wb-month-count">{active.row.counts[id]} 笔</small>
          </button>)}
        </div>
      </div>
      <div className="wb-month-axes" style={{ '--wb-month-days': dates.length }}>
        <div className="wb-month-scales" aria-hidden="true">
          {series.map(({ id, label, ticks }) => <div className="wb-month-axis" data-series={id} key={id}>
            <strong className="wb-month-axis-name"><span className={'wb-month-dot wb-month-' + id} />{label}</strong>
            <div className="wb-month-axis-ticks">
              {ticks.map(({ value, position }) => <span key={value} className="wb-month-axis-tick" style={{ top: position + '%' }}>{axisMoney(value, currency)}</span>)}
            </div>
          </div>)}
        </div>
        <div className="wb-month-days">
          <div className="wb-month-guides" aria-hidden="true">
            {series.map(({ id, ticks }) => <div className="wb-month-grid" key={id}>
              {ticks.map(({ value, position }) => <span key={value} className={value === 0 ? 'wb-month-grid-zero' : ''} style={{ top: position + '%' }} />)}
            </div>)}
          </div>
          {dates.map(({ date, row }) => <div key={date} className="wb-month-day-column">
            {row ? <button type="button" className={'wb-month-day-button' + (active.date === date ? ' wb-month-day-active' : '')}
                aria-label={'查看' + date + '流水'}
                title={[`共 ${row.count} 笔`, ...metrics.map(({ id, label }) => `${label} ${money(row[id], currency)}（${row.counts[id]} 笔）`)].join(' · ')}
                onPointerEnter={() => setHoverDate(date)} onPointerLeave={() => setHoverDate('')}
                onFocus={() => setHoverDate(date)} onBlur={() => setHoverDate('')}
                onClick={() => openRows({ day: date })}>
                {series.map(({ id, y, zero }) => {
                  const amount = row[id];
                  return <span className="wb-month-day-band" key={id} aria-hidden="true">
                    {amount !== 0 && <span className={'wb-month-column wb-month-' + id + (amount < 0 ? ' is-negative' : '')}
                      style={{ top: amount < 0 ? zero + '%' : undefined, bottom: amount > 0 ? (100 - zero) + '%' : undefined,
                        height: Math.abs(y(amount) - zero) + '%' }} />}
                  </span>;
                })}
            </button> : null}
          </div>)}
        </div>
        <div className="wb-month-day-calendar" aria-hidden="true">
          {dates.filter(({ day }) => day === 1 || [5, 10, 15, 20, 25, dates.length].includes(day))
            .map(({ date, day }) => <span className={'wb-month-tick' + (active.date === date ? ' is-active' : '')}
              key={date} style={{ gridColumn: day }}>{day}日</span>)}
        </div>
      </div>
      <p className="wb-note">三组柱图各用独立金额刻度，共用日期轴。无流水的日期留空。家庭收入包含工作走账调整。</p>
    </> : <p className="wb-empty">这个月暂无收支流水。</p>}
  </ReportSection>;
}

function ExpensePie({ categories, counts, currency, openRows }) {
  const [hoverCategory, setHoverCategory] = useState('');
  const entries = Object.entries(categories)
    .filter(([, value]) => value > 0)
    .sort((a,b) => b[1] - a[1]);
  const total = entries.reduce((sum, [, value]) => sum + value, 0);
  let cursor = 0;
  const slices = entries.map(([label, value], index) => {
    const start = cursor;
    cursor += value / total * 100;
    return { label, value, color: palette[index % palette.length], start, end: index === entries.length - 1 ? 100 : cursor };
  });
  const active = slices.find(slice => slice.label === hoverCategory);
  const stops = slices.map(({ color, start, end }) => color + ' ' + start + '% ' + end + '%').join(',');
  return <ReportSection title="支出占比">
    {slices.length ? <div className="wb-month-pie-layout">
      <div className="wb-month-pie" role="img" aria-label="本月支出分类环形图" style={{ background: 'conic-gradient(' + stops + ')' }}>
        <div className="wb-month-pie-center" aria-hidden="true"><span>{active?.label || '本月支出'}</span><strong>{money(active?.value ?? total, currency)}</strong></div>
      </div>
      <ul className="wb-month-pie-legend">
        {slices.map(({ label, color, value }) => <li key={label}>
          <button type="button" aria-label={'查看' + label + '支出构成流水'} className="wb-month-pie-item"
            aria-description={`${money(value, currency)} · ${counts[label]} 笔 · ${percentFormat.format(value / total)}`}
            onPointerEnter={() => setHoverCategory(label)} onPointerLeave={() => setHoverCategory('')}
            onFocus={() => setHoverCategory(label)} onBlur={() => setHoverCategory('')}
            onClick={() => openRows({ basis: 'expense', category: label })}>
            <span className="wb-month-dot" style={{ backgroundColor: color }} aria-hidden="true" /><CategoryLabel category={label} />
            <span className="wb-month-pie-value"><strong>{money(value, currency)}</strong><small className="wb-month-count">{counts[label]} 笔</small></span>
            <small>{percentFormat.format(value / total)}</small>
          </button>
        </li>)}
      </ul>
    </div> : <p className="wb-empty">这个月暂无计入统计的支出。</p>}
  </ReportSection>;
}

function TypeBreakdown({ rows, currency, openRows }) {
  const max = Math.max(0, ...rows.map(({ amount }) => Math.abs(amount)));
  const hasNegative = rows.some(({ amount }) => amount < 0);
  return <ReportSection title="收支类型">
    <ul className="wb-month-types">
      {rows.map(({ id, label, count, amount }) => <li key={id}>
        <button type="button" aria-label={'查看' + label + '流水'} aria-description={`${count} 笔 · ${money(amount, currency)}`}
          className="wb-month-type-row" disabled={!count}
          onClick={() => openRows(id === 'balance_adjustment' ? { type: id } : { basis: id })}>
          <span className={'wb-month-dot wb-month-' + id} aria-hidden="true" /><span>{label}</span>
          <span className="wb-month-type-track" aria-hidden="true">
            {amount !== 0 && <span className={'wb-month-type-bar wb-month-' + id + (amount < 0 ? ' is-negative' : '')}
              style={{ width: Math.abs(amount) / max * 100 + '%' }} />}
          </span>
          <small>{count} 笔</small><strong>{money(amount, currency)}</strong>
        </button>
      </li>)}
    </ul>
    <p className="wb-note">{max > 0 && <>满条代表 {money(max, currency)}。{hasNegative && '负值用斜纹显示，条长按绝对值。'}</>}转账和余额调整单独列示。</p>
  </ReportSection>;
}

const accountMetrics = [
  { id: 'income', label: '家庭收入', tone: 'income' },
  { id: 'net_expense', label: '净支出', tone: 'expense' },
];

function AccountBreakdown({ rows, currency, openRows }) {
  const values = rows.flatMap(row => accountMetrics.map(({ id }) => row[id]));
  const max = Math.max(0.01, ...values.map(Math.abs));
  const step = 10 ** Math.floor(Math.log10(max));
  const limit = Math.ceil(max / step) * step;
  const scaleStart = axisMoney(0, currency);
  const scaleEnd = axisMoney(limit, currency);
  const hasNegative = values.some(value => value < 0);
  return <ReportSection title="账户收支">
    {rows.length ? <>
      <p className="wb-note wb-month-account-guide">家庭收入与净支出共用金额刻度。{hasNegative && '负值用斜纹显示，条长按绝对值。'}</p>
      <table className="wb-month-account-table" aria-label="账户收支对比" aria-description={`统一刻度从 ${scaleStart} 到 ${scaleEnd}`}>
        <thead><tr>
          <th scope="col">账户</th>
          {accountMetrics.map(({ id, label, tone }) => <th scope="col" key={id}>
            <span className={'wb-month-dot wb-month-' + tone} aria-hidden="true" /> {label}
            <span className="wb-month-account-scale" aria-hidden="true"><span>{scaleStart}</span><span>{scaleEnd}</span></span>
          </th>)}
        </tr></thead>
        <tbody>{rows.map(row => <tr key={row.id} className="wb-month-account-row">
          <th scope="row">{row.name}</th>
          {accountMetrics.map(({ id, label, tone }) => {
            const value = row[id];
            return <td key={id}>
              <button type="button" className="wb-month-account-value" aria-label={'查看' + row.name + label + '流水'}
                aria-description={`${money(value, currency)} · ${row.counts[id]} 笔`} onClick={() => openRows({ basis: id, account_scope: row.id })}>
                <span className="wb-month-account-amount"><strong>{money(value, currency)}</strong><small className="wb-month-count">{row.counts[id]} 笔</small></span>
                <span className="wb-month-account-track" aria-hidden="true">
                  {value !== 0 && <span className={`wb-month-account-bar wb-month-${tone}${value < 0 ? ' is-negative' : ''}`}
                    style={{ width: Math.abs(value) / limit * 100 + '%' }} />}
                </span>
              </button>
              {id === 'net_expense' && row.counts.refund > 0 && <small className="wb-month-account-refund">含退款 {money(row.refund, currency)}（{row.counts.refund} 笔）</small>}
            </td>;
          })}
        </tr>)}</tbody>
      </table>
    </> : <p className="wb-empty">这个月暂无按账户列示的收支。</p>}
    <p className="wb-note">净支出金额 = 支出 − 退款，笔数包含支出和退款。计入家庭收入的工作调拨归到收款账户。</p>
  </ReportSection>;
}

const dimensions = [
  ['date', '按日期'],
  ['type', '按类型'],
  ['category', '按分类'],
  ['account', '按账户'],
  ['period', '账单与对比'],
];

export function MonthlyDashboard({ categoryDetails, typeDetails, periodDetails }) {
  const { data, drilldown, reportDimension, setReportDimension } = useContext(WorkbenchContext);
  const report = data.monthly_report;
  if (!report) return <ReportSection title="本月收支"><p className="wb-empty">账本暂无可汇总的月份。</p></ReportSection>;
  const props = { currency: data.currency, openRows: filters => drilldown(filters, report.month) };
  const panels = {
    date: <DailyChart key={report.month} report={report} {...props} />,
    type: <><TypeBreakdown rows={report.by_type} {...props} />{typeDetails}</>,
    category: <><ExpensePie categories={report.by_category} counts={report.by_category_counts} {...props} />{categoryDetails}</>,
    account: <AccountBreakdown rows={report.by_account} {...props} />,
    period: periodDetails,
  };

  function navigateTabs(event) {
    const active = dimensions.findIndex(([id]) => id === reportDimension);
    const next = {
      ArrowLeft: (active + dimensions.length - 1) % dimensions.length,
      ArrowRight: (active + 1) % dimensions.length,
      Home: 0,
      End: dimensions.length - 1,
    }[event.key];
    if (next === undefined) return;
    event.preventDefault();
    setReportDimension(dimensions[next][0]);
    event.currentTarget.querySelectorAll('[role="tab"]')[next].focus();
  }

  return <div className="wb-month-board">
    <MonthlyTotals report={report} {...props} />
    <div className="wb-month-tabs" role="tablist" aria-label="统计维度" onKeyDown={navigateTabs}>
      {dimensions.map(([id, label]) => <button key={id} id={'wb-month-tab-' + id} type="button"
        role="tab" aria-controls={'wb-month-panel-' + id} aria-selected={reportDimension === id}
        tabIndex={reportDimension === id ? 0 : -1} onClick={() => setReportDimension(id)}>{label}</button>)}
    </div>
    {dimensions.map(([id]) => <div key={id} id={'wb-month-panel-' + id} className="wb-month-tab-panel"
      role="tabpanel" aria-labelledby={'wb-month-tab-' + id} hidden={reportDimension !== id}>
      {reportDimension === id && panels[id]}
    </div>)}
  </div>;
}
