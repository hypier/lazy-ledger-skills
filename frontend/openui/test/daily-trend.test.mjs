import { test, before, after } from 'node:test';
import assert from 'node:assert/strict';
import { mkdtemp, rm } from 'node:fs/promises';
import { createRequire } from 'node:module';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { build } from 'esbuild';

let scratch, render;
before(async () => {
  scratch = await mkdtemp(join(tmpdir(), 'ledger-daily-'));
  const outfile = join(scratch, 'render.cjs');
  await build({
    stdin: { resolveDir: fileURLToPath(new URL('..', import.meta.url)), loader: 'jsx', contents: `
      import React from 'react';
      import { renderToStaticMarkup } from 'react-dom/server';
      import { Daily } from './src/v5/stats/dimensions.jsx';
      import { ReportContext, amount } from './src/v5/stats/shared.jsx';
      export function render({ report, hidden = false, monthly = false, data = { today: '2026-12-20' } }) {
        const value = { report: { month: '2026-12', by_day: [], by_category: {}, by_category_counts: {},
          by_income_category: {}, by_income_category_counts: {}, ...report },
          hidden, monthly, data, summary: {}, money: n => amount(n, 'CNY', hidden) };
        return renderToStaticMarkup(<ReportContext.Provider value={value}><Daily /></ReportContext.Provider>);
      }
    ` },
    outfile, bundle: true, platform: 'node', format: 'cjs', loader: { '.css': 'empty' },
    define: { 'process.env.NODE_ENV': '"production"' },
  });
  ({ render } = createRequire(import.meta.url)(outfile));
});
after(async () => { if (scratch) await rm(scratch, { recursive: true, force: true }); });

const day = (date, expense) => ({ date, count: 1, income: 0, expense, refund: 0,
  counts: { expense: 1, income: 0, refund: 0 } });
const sample = { totals: { expense: 86.7 }, by_day: [day('2026-12-02', 86.7), day('2026-12-18', 0)] };

test('daily statistics use bars through today and select the peak on both the chart and drilldown', () => {
  const html = render({ report: sample });
  assert.match(html, /data-flow="expense" data-chart="bar"/);
  assert.match(html, /aria-valuemax="20" aria-valuenow="2"/);
  assert.match(html, /aria-label="查看2026-12-02支出流水" aria-description="¥86.70 · 1 笔"/);
  assert.equal((html.match(/class="vc-bar"/g) || []).length, 2);
  assert.match(html, /class="vc-bar" data-zero="true"/);
  assert.doesNotMatch(html, /vc-curve-svg|ls-legend/);
});

test('closed months, unrecorded months and private mode stay distinct', () => {
  assert.match(render({ report: sample, data: { today: '2027-01-01' } }), /aria-valuemax="31"/);
  const empty = render({ report: { count: 0, totals: { expense: 0 } } });
  assert.match(empty, /该月暂无收支流水/);
  assert.doesNotMatch(empty, /ls-dayline|ls-plot|ls-ranking/);
  const hidden = render({ report: sample, hidden: true });
  assert.doesNotMatch(hidden, /86\.70|ls-plot|vc-peak/);
  assert.match(hidden, /aria-label="查看2026-12-18支出流水"/);
});

test('the chart includes later recognition dates already counted in this month', () => {
  const report = { totals: { expense: 286.7 }, by_day: [...sample.by_day, day('2026-12-23', 200)] };
  const html = render({ report });
  assert.match(html, /aria-valuemax="23" aria-valuenow="23"/);
  assert.match(html, /aria-label="查看2026-12-23支出流水" aria-description="¥200.00 · 1 笔"/);
});

test('monthly reports retain the full curve, legend and daily breakdown', () => {
  const html = render({ report: sample, monthly: true });
  assert.match(html, /data-chart="curve"/);
  assert.match(html, /class="ls-legend"/);
  assert.match(html, /aria-valuemax="31" aria-valuenow="18"/);
  assert.match(html, /2日 ¥86\.70/);
  for (const name of ['收入', '支出', '退款']) assert.ok(html.includes('查看2026-12-18' + name + '流水'));
});

const categories = {
  totals: { expense: 0.36, income: 0 },
  by_category: { A: 0.01, B: 0.02, C: 0.03, D: 0.04, E: 0.05, F: 0.06, G: 0.07, H: 0.08 },
  by_category_counts: { A: 1, B: 2, C: 3, D: 1, E: 1, F: 1, G: 1, H: 1 },
};

test('the composition strip and rows account for every cent, including the collapsed categories', () => {
  const html = render({ report: categories });
  assert.match(html, /全部 8 类/);
  assert.match(html, /查看H支出构成流水" aria-description="¥0.08 · 1 笔 · 22.2%"/);
  assert.match(html, /其他 3 类"[^>]*aria-description="¥0.06 · 6 笔 · 16.7%"/);
  assert.deepEqual(Array.from(html.matchAll(/flex-grow:(\d+)/g), ([, n]) => Number(n)), [8, 7, 6, 5, 4, 6]);
  assert.doesNotMatch(html, /查看[ABC]支出构成流水/);
  assert.match(render({ report: categories, monthly: true }), /查看A支出构成流水/);
});

test('monthly report pairs the daily chart with every category, including in private mode', () => {
  const report = { ...categories, by_day: [day('2026-12-09', 0.36)] };
  const html = render({ report, monthly: true });
  assert.match(html, /ls-analysis.*ls-day-trend.*ls-ranking/s);
  assert.equal((html.match(/class="ls-rank-row"/g) || []).length, 8);
  assert.doesNotMatch(html, /其他 \d+ 类|全部 8 类/);
  const hidden = render({ report, monthly: true, hidden: true });
  assert.equal((hidden.match(/class="ls-rank-row"/g) || []).length, 8);
  assert.doesNotMatch(hidden, /ls-ribbon|ls-plot|¥|%/);
  const empty = render({ report: { count: 0 }, monthly: true });
  assert.match(empty, /空白月份不能视为零消费/);
  assert.doesNotMatch(empty, /ls-dayline|ls-plot|ls-ranking/);
});

test('a negative category suppresses shares even if the overall total is positive', () => {
  const html = render({ report: { ...categories, totals: { expense: 0.34 },
    by_category: { ...categories.by_category, A: -0.01 } } });
  assert.match(html, /分类含负数，不显示占比/);
  assert.doesNotMatch(html, /ls-ribbon|%/);
});

test('hidden category ordering and markup are independent of amounts', () => {
  const hides = report => render({ report, hidden: true });
  const html = hides(categories);
  assert.doesNotMatch(html, /ls-ribbon|¥|%/);
  assert.equal(html, hides({ ...categories, by_category: { ...categories.by_category, A: 0.08, H: 0.01 } }));
});
