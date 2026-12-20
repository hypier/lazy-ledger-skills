import React, { useId, useState } from 'react';
import { Icon } from './icons.jsx';
import './charts.css';

const chartTypes = [
  ['curve', '曲线图'],
  ['bar', '柱状图'],
];

const monthSeriesColors = {
  income: 'var(--v5-blue-bar)',
  expense: 'var(--v5-spent)',
  refund: 'var(--v5-refund)',
  net: 'var(--v5-green)',
};

function formatTick(value, span) {
  return Number(value.toFixed(2)).toLocaleString('zh-CN', { notation: span >= 100000 ? 'compact' : 'standard' });
}

function niceScale(values, target = 4) {
  const high = Math.max(0, ...values);
  const low = Math.min(0, ...values);
  const rough = Math.max(.01, (high - low) / target);
  const base = 10 ** Math.floor(Math.log10(rough));
  const step = [1, 2, 2.5, 5, 10].find(n => n * base >= rough) * base;
  const top = high === low ? 1 : Math.ceil(high / step);
  const count = Math.max(1, top - Math.floor(low / step));
  const grid = Array.from({ length: count + 1 }, (_, i) => (top - i) * step);
  const y = value => (top - value / step) / count * 100;
  return { step, top, count, grid, y, zero: y(0) };
}

// Monotone cubic tangents keep the curve between successive recorded values.
function monotoneCurve(values, x, y) {
  if (!values.length) return '';
  if (values.length === 1) return 'M' + x(0) + ' ' + y(values[0]);
  const heights = values.map(y);
  const slopes = heights.slice(1).map((value, i) => value - heights[i]);
  const tangent = heights.map((_, i) => {
    if (!i) return slopes[0];
    if (i === slopes.length) return slopes[i - 1];
    const a = slopes[i - 1], b = slopes[i];
    return a * b <= 0 ? 0 : 2 * a * b / (a + b);
  });
  return heights.map((value, i) => {
    if (!i) return 'M' + x(0) + ' ' + value;
    const delta = (x(i) - x(i - 1)) / 3;
    return 'C' + [x(i - 1) + delta, heights[i - 1] + tangent[i - 1] / 3, x(i) - delta,
      value - tangent[i] / 3, x(i), value].join(' ');
  }).join(' ');
}

function tickIndices(size) {
  const steps = Math.min(6, Math.max(1, size - 1));
  return Array.from({ length: Math.min(size, 7) }, (_, i) => Math.round(i * (size - 1) / steps));
}

export function ChartTypeToggle({ value, onChange }) {
  return <div className="v5-chart-toggle" role="group" aria-label="图表类型">
    {chartTypes.map(([key, label]) => <button type="button" key={key} aria-label={label} title={label}
      aria-pressed={value === key} onClick={() => onChange(key)}>
      <Icon name={key} />
    </button>)}
  </div>;
}

export function TrendChart({
  series, size, flow = 'expense', chartType = 'curve', money,
  selectedDay, hoveredDay, onHoverDay, onOpen, animationKey, className = '', chartClassName = '',
  ariaLabel = '每日趋势，左右键查看日期，回车查看流水，Tab 选择明细', peakMode = 'primary',
}) {
  const [localPoint, setPoint] = useState(null);
  const point = hoveredDay === undefined ? localPoint : hoveredDay;
  const isBar = chartType === 'bar';
  const hasPrior = series.length > 1;
  const primary = series[0];
  const allValues = series.flatMap(line => line.values);
  const { step, count, grid, y, zero } = niceScale(allValues, selectedDay == null ? 5 : 4);
  const x = i => isBar ? (i + .5) * 100 / Math.max(size, 1) : (size <= 1 ? 0 : i * 100 / (size - 1));
  const slotWidth = 100 / Math.max(size, 1);
  const ticks = tickIndices(size);

  let peakLine = primary;
  let peakDay = 0;
  let peakValue = 0;
  const peakPool = peakMode === 'all' ? series : [primary];
  for (const line of peakPool) {
    for (let i = 0; i < line.values.length; i++) {
      if (Math.abs(line.values[i]) > Math.abs(peakValue)) {
        peakValue = line.values[i];
        peakLine = line;
        peakDay = i;
      }
    }
  }

  const barBox = value => {
    const vy = y(value);
    return { top: Math.min(vy, zero) + '%', height: Math.abs(vy - zero) + '%' };
  };

  const selected = point ?? selectedDay ?? peakDay;
  const visibleAtSelected = series.filter(line => line.values[selected] != null &&
    (!line.recorded || line.recorded.has(selected)));
  const strongest = visibleAtSelected.length
    ? visibleAtSelected.reduce((a, b) => Math.abs(b.values[selected]) > Math.abs(a.values[selected]) ? b : a)
    : null;
  const caption = visibleAtSelected.length
    ? (selected + 1) + '日 ' + visibleAtSelected.map(line => line.label + ' ' + money(line.values[selected])).join('，')
    : (selected + 1) + '日 暂无记录';

  function updatePoint(next, keep = false) {
    if (hoveredDay === undefined) setPoint(next);
    onHoverDay?.(next, keep);
  }
  function show(i, keep) {
    updatePoint(Math.min(size - 1, Math.max(0, i)), keep);
  }
  function move(event) {
    const box = event.currentTarget.getBoundingClientRect();
    const ratio = (event.clientX - box.left) / box.width;
    show(isBar ? Math.floor(ratio * size) : Math.round(ratio * (size - 1)), event.pointerType === 'touch');
  }
  function scrubClick(event) {
    if (event.nativeEvent.pointerType === 'touch' || !visibleAtSelected.length) return;
    const box = event.currentTarget.getBoundingClientRect();
    const cursor = (event.clientY - box.top) / box.height * 100;
    const distance = line => Math.abs(y(line.values[selected]) - cursor);
    onOpen?.(visibleAtSelected.reduce((a, b) => distance(b) < distance(a) ? b : a, strongest), selected);
  }
  function keyDown(event) {
    const next = {
      ArrowLeft: selected - 1, ArrowDown: selected - 1,
      ArrowRight: selected + 1, ArrowUp: selected + 1,
      Home: 0, End: size - 1,
    }[event.key];
    if (next != null) {
      event.preventDefault();
      show(next, true);
    } else if (event.key === 'Escape') {
      updatePoint(null);
    } else if (event.key === 'Enter' || event.key === ' ') {
      event.preventDefault();
      if (strongest) onOpen?.(strongest, selected);
    }
  }

  const plotClasses = ['vc-plot', 'vc-plot-scrub', isBar && 'vc-plot-bar', hasPrior && 'vc-has-prior', className]
    .filter(Boolean).join(' ');
  const peakLeft = 'clamp(80px,' + x(peakDay) + '%,100% - 80px)';
  // A report can keep a dated peak annotation while another day is selected.
  const datedPeak = peakMode === 'dated';
  const peakText = peakMode === 'all'
    ? (peakDay + 1) + '日 ' + peakLine.label + ' ' + money(peakValue)
    : !datedPeak && selectedDay != null && peakValue > 0 ? '最高 ' + money(peakValue)
    : (peakDay + 1) + '日 ' + money(peakValue);

  return <div className={'vc-chart ' + chartClassName} onBlur={event => {
    if (!event.currentTarget.contains(event.relatedTarget)) updatePoint(null);
  }} onPointerLeave={event => { if (event.pointerType === 'mouse') updatePoint(null); }}>
    <div className={plotClasses} data-flow={flow} role="slider" tabIndex={0}
      aria-label={ariaLabel} aria-valuemin={1} aria-valuemax={size} aria-valuenow={selected + 1}
      aria-valuetext={caption} onPointerMove={move} onPointerDown={move} onClick={scrubClick}
      onFocus={() => updatePoint(selected)} onKeyDown={keyDown}>
      {grid.map(value => <span key={value} className={value === 0 ? 'vc-guide vc-zero' : 'vc-guide'} aria-hidden="true"
        style={{ top: y(value) + '%' }}>
        <span>{formatTick(value, count * step)}</span>
      </span>)}
      {!isBar && <svg key={'svg-' + animationKey} className="vc-curve-svg" viewBox="0 0 100 100" preserveAspectRatio="none" aria-hidden="true">
        {[...series].reverse().map((line) => {
          const index = line === primary ? 0 : 1;
          if (!line.values.length) return null;
          const path = monotoneCurve(line.values, x, y);
          return <g key={line.id}>
            {index === 0 && <path d={path + ' L' + x(line.values.length - 1) + ' ' + zero + ' H' + x(0) + ' Z'}
              fill="var(--vc-series)" opacity=".09" />}
            <path d={path} fill="none" stroke={index ? 'var(--vc-compare)' : 'var(--vc-series)'}
              strokeWidth={index ? 2 : 3} strokeDasharray={index ? '5 4' : undefined} />
          </g>;
        })}
      </svg>}
      {isBar ? <React.Fragment key={'bars-' + animationKey}>
        {series.map((line, index) => line.values.map((amount, i) => {
          if (!amount && !line.recorded?.has(i)) return null;
          return <i key={line.id + '-' + i}
            className={index ? 'vc-bar vc-bar-prior' : 'vc-bar'}
            data-negative={amount < 0 || undefined}
            data-zero={amount === 0 || undefined}
            data-active={(point != null || selectedDay != null) && selected === i || undefined}
            style={{
              '--vc-i': Math.min(i, 31),
              left: index ? `calc(${x(i)}% - 1px)` : hasPrior ? `calc(${x(i)}% + 1px)` : x(i) + '%',
              width: (slotWidth * (index ? .36 : hasPrior ? .42 : .62)) + '%',
              ...barBox(amount),
            }} />;
        }))}
      </React.Fragment> : series.map((line, i) => {
        const day = point ?? selectedDay ?? line.values.length - 1;
        return line.values[day] != null && (!line.recorded || line.recorded.has(day)) && <i key={line.id + '-' + animationKey}
          className={i ? 'vc-dot vc-prior' : 'vc-dot'}
          style={{ left: x(day) + '%', top: y(line.values[day]) + '%' }} />;
      })}
      {point == null && (datedPeak || selected === peakDay) && peakValue !== 0 ? <span key={'peak-' + animationKey}
        className={peakLine === primary ? 'vc-peak' : 'vc-peak vc-prior'}
        aria-hidden="true" data-negative={selectedDay == null && isBar && peakValue < 0 || undefined}
        style={{ left: peakLeft, top: selectedDay != null && peakValue < 0 ? 0 : y(peakValue) + '%' }}>{peakText}</span> :
        point != null && <span className="vc-cursor" style={{ left: x(selected) + '%' }} />}
      {ticks.map(i => <span key={i} className="vc-day" data-active={selectedDay != null && selected === i || undefined}
        style={{ left: x(i) + '%' }} aria-hidden="true">{i + 1}日</span>)}
    </div>
    {point != null && <div className="vc-tip" style={x(selected) > 50 ? { left: 0 } : { right: 0 }}>
      <strong>{selected + 1}日</strong>
      {visibleAtSelected.length ? visibleAtSelected.map(line => <button key={line.id} type="button" onClick={() => onOpen?.(line, selected)}>
        <span>{line.label} <span className="vc-amount">{money(line.values[selected])}</span></span><Icon name="next" />
      </button>) : <small>暂无记录</small>}
    </div>}
  </div>;
}

export function DonutChart({ rows, total, active, centerLabel, money, ariaLabel, animationKey }) {
  const maskId = useId();
  let end = 0;
  return <div className="vc-donut ls-donut" role="img" aria-label={ariaLabel}>
    <svg key={animationKey} viewBox="0 0 100 100" fill="none" aria-hidden="true">
      <defs>
        <mask id={maskId}>
          <circle className="vc-donut-mask" cx="50" cy="50" r="44" stroke="white" strokeWidth="14"
            pathLength="100" strokeDasharray="100 100" />
        </mask>
      </defs>
      <g mask={'url(#' + maskId + ')'}>
        {rows.map(row => {
          const start = end;
          const share = row.value / total * 100;
          end += share;
          return <React.Fragment key={row.label}>
            <circle cx="50" cy="50" r="44" strokeWidth="12" pathLength="100"
              stroke={row.color} opacity={active && active !== row ? .3 : 1}
              strokeDasharray={share + ' 100'} strokeDashoffset={-start} />
            {/* Mark the boundary when adjacent categories share a color. */}
            {share > 0 && share < 100 && <path d="M88 50H100" transform={'rotate(' + start * 3.6 + ' 50 50)'}
              stroke="white" vectorEffect="non-scaling-stroke" />}
          </React.Fragment>;
        })}
      </g>
    </svg>
    <span className="vc-donut-center" key={'c-' + animationKey}>
      <span className="ls-highlight">{active?.label || centerLabel}</span>
      <strong>{money(active?.value ?? total)}</strong>
    </span>
  </div>;
}

function splitSegments(rows, key) {
  const segments = [];
  let start = -1;
  let values = [];
  for (let i = 0; i < rows.length; i++) {
    const val = rows[i][key];
    if (val != null) {
      if (start < 0) start = i;
      values.push(val);
    } else if (start >= 0) {
      segments.push({ start, values });
      start = -1;
      values = [];
    }
  }
  if (start >= 0) segments.push({ start, values });
  return segments;
}

export function MonthlyBarChart({
  rows, series, labels, activeMonth, chartType = 'bar', onSelect, onDrill, money, animationKey,
}) {
  const [hovered, setHovered] = useState(null);
  const isCurve = chartType === 'curve';
  const monthName = month => month.slice(0, 4) + ' 年 ' + Number(month.slice(-2)) + ' 月';
  const allValues = rows.flatMap(row => series.map(key => row[key]).filter(v => v != null));
  const { step, count, grid, y, zero } = niceScale(allValues, 4);
  const base = 100 - zero;
  const x = i => (i + .5) * 100 / Math.max(rows.length, 1);
  const hasPair = series.length > 1;
  const segmentsByKey = {};
  const isolatedByKey = {};
  if (isCurve) {
    for (const key of series) {
      const segs = splitSegments(rows, key);
      segmentsByKey[key] = segs;
      isolatedByKey[key] = new Set(segs.filter(s => s.values.length === 1).map(s => s.start));
    }
  }
  const tipRow = hovered != null ? rows[hovered] : null;
  const tipKeys = ['income', 'expense', 'refund', 'net'].filter(key => labels[key]);
  return <div className="vc-month-chart" onBlur={event => {
    if (!event.currentTarget.contains(event.relatedTarget)) setHovered(null);
  }} onPointerLeave={event => { if (event.pointerType === 'mouse') setHovered(null); }}>
    <div className="vc-month-stage">
      {grid.map(value => <span key={value} className={value === 0 ? 'vc-guide vc-zero' : 'vc-guide'} aria-hidden="true"
        style={{ top: y(value) + '%' }}>
        <span>{formatTick(value, count * step)}</span>
      </span>)}
      {isCurve && <svg key={'msvg-' + animationKey} className="vc-curve-svg" viewBox="0 0 100 100"
        preserveAspectRatio="none" aria-hidden="true">
        {[...series].reverse().map(key => segmentsByKey[key].map(seg => {
          if (seg.values.length < 2) return null;
          const path = monotoneCurve(seg.values, i => x(seg.start + i), y);
          return <g key={key + '-' + seg.start}>
            {!hasPair && <path d={path + ' L' + x(seg.start + seg.values.length - 1) + ' ' + zero + ' H' + x(seg.start) + ' Z'}
              fill={monthSeriesColors[key] || 'var(--v5-green)'} opacity=".09" />}
            <path d={path} fill="none" stroke={monthSeriesColors[key] || 'var(--v5-green)'} strokeWidth="2.5" />
          </g>;
        }))}
      </svg>}
      <div className={'vc-month-plot mt-plot' + (hasPair ? ' vc-month-pair' : '')} key={animationKey}
        data-chart={chartType} role="group" aria-label="按月查看金额" style={{ '--baseline': base + '%' }}>
        {rows.map((row, idx) => <button key={row.month} type="button" aria-pressed={activeMonth === row.month}
          aria-label={monthName(row.month) + (row.net == null ? ' 暂无记录' :
            series.map(key => ' ' + labels[key] + ' ' + money(row[key])).join(''))}
          onPointerEnter={event => { if (event.pointerType === 'mouse') setHovered(idx); }}
          onFocus={() => setHovered(idx)}
          onClick={() => onSelect(row.month)}>
          {row.net == null ? <span className="vc-month-empty" aria-hidden="true">—</span> : isCurve ? (
            series.map(key => {
              const val = row[key];
              if (val == null) return null;
              const showDot = isolatedByKey[key].has(idx) || hovered === idx || activeMonth === row.month;
              if (!showDot) return null;
              return <span key={key}
                className={'vc-month-dot mt-' + key + (hovered === idx ? ' vc-dot-active' : '')}
                style={{ top: y(val) + '%' }} aria-hidden="true" />;
            })
          ) : series.map((key, sIdx) => {
            const val = row[key];
            if (val == null) return null;
            const vy = y(val);
            return <i key={key} className={'mt-' + key + (hasPair ? (sIdx ? ' vc-pair-right' : ' vc-pair-left') : '')}
              data-negative={val < 0 || undefined} data-zero={val === 0 || undefined}
              style={{
                '--vc-i': idx,
                height: Math.abs(vy - zero) + '%',
                top: Math.min(vy, zero) + '%',
              }} />;
          })}
          <small>{Number(row.month.slice(-2))}<span>月</span></small>
        </button>)}
      </div>
      {tipRow && <div className="vc-tip vc-month-tip" style={x(hovered) > 50 ? { left: 0 } : { right: 0 }}>
        <strong>{monthName(tipRow.month)}</strong>
        {tipRow.net == null ? <small>暂无收支记录</small> : tipKeys.map(key => (
          onDrill
            ? <button key={key} type="button" onClick={() => onDrill({ basis: key }, tipRow.month)}>
                <span className="vc-tip-label"><i className={'mt-' + key} />{labels[key]}</span>
                <b>{money(tipRow[key])}</b>
              </button>
            : <div key={key} className="vc-tip-row">
                <span className="vc-tip-label"><i className={'mt-' + key} />{labels[key]}</span>
                <b>{money(tipRow[key])}</b>
              </div>
        ))}
      </div>}
    </div>
  </div>;
}

export function HorizontalBar({
  value, max = 100, color, tone, hidden = false, index = 0,
  className = '', ariaLabel, valueText, role,
}) {
  const showFill = !hidden && value != null && max > 0;
  const trackClasses = ['vc-track', tone && 'vc-tone-' + tone, className].filter(Boolean).join(' ');
  return <span className={trackClasses} role={role} aria-hidden={role ? undefined : 'true'}
    aria-label={role ? ariaLabel : undefined}
    aria-valuenow={role && showFill ? Math.min(max, Math.max(0, value)) : undefined}
    aria-valuetext={role && showFill ? valueText : undefined}>
    {showFill && <span className="vc-fill" data-negative={value < 0 || undefined}
      style={{
        '--vc-i': Math.min(index, 14),
        ...(color ? { backgroundColor: color } : {}),
        width: Math.min(100, Math.abs(value) / max * 100) + '%',
      }} />}
  </span>;
}
