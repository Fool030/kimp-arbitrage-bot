import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

const dashboardSource = readFileSync(
  new URL('../src/kimp_bot/static/index.html', import.meta.url),
  'utf8',
);
const helperStart = dashboardSource.indexOf('    function localDateKey');
const helperEnd = dashboardSource.indexOf('    function configurePerformanceControls');
assert.notEqual(helperStart, -1);
assert.notEqual(helperEnd, -1);

const context = {};
vm.createContext(context);
vm.runInContext(
  `${dashboardSource.slice(helperStart, helperEnd)}
   this.performanceChart = {buildPerformanceChartSeries, localDateKey};`,
  context,
);
const {buildPerformanceChartSeries, localDateKey} = context.performanceChart;

function point(timestamp, profit, roe) {
  return {
    timestamp,
    trade_profit_krw: profit,
    trade_roe_pct: roe,
    benchmark_period_profit_krw: profit * 2,
    benchmark_period_roe_pct: roe * 2,
  };
}

const baseline = point('2026-07-21T09:00:00+09:00', 0, 0);

test('daily series includes a zero-trade calendar day', () => {
  const result = buildPerformanceChartSeries(
    [
      baseline,
      point('2026-07-21T12:00:00+09:00', 100, 1),
      point('2026-07-23T12:00:00+09:00', -25, -0.5),
    ],
    'day',
    '2026-07-21',
    '2026-07-23',
  );

  assert.equal(result.tradeCount, 2);
  assert.equal(result.periodCount, 3);
  assert.deepEqual(
    Array.from(result.series, item => item.cumulative_profit_krw),
    [0, 100, 100, 75],
  );
  assert.equal(localDateKey(result.series[2].timestamp), '2026-07-22');
  assert.match(result.series[2].period_label, /0 trades$/);
});

test('an entirely empty selected day is rendered at zero', () => {
  const result = buildPerformanceChartSeries(
    [
      baseline,
      point('2026-07-21T12:00:00+09:00', 100, 1),
      point('2026-07-23T12:00:00+09:00', -25, -0.5),
    ],
    'day',
    '2026-07-22',
    '2026-07-22',
  );

  assert.equal(result.tradeCount, 0);
  assert.equal(result.periodCount, 1);
  assert.deepEqual(
    Array.from(result.series, item => item.cumulative_profit_krw),
    [0, 0],
  );
});

test('weekly series includes a zero-trade week', () => {
  const result = buildPerformanceChartSeries(
    [
      baseline,
      point('2026-07-21T12:00:00+09:00', 100, 1),
      point('2026-08-04T12:00:00+09:00', 50, 0.5),
    ],
    'week',
    '2026-07-20',
    '2026-08-09',
  );

  assert.equal(result.periodCount, 3);
  assert.deepEqual(
    Array.from(result.series, item => item.cumulative_profit_krw),
    [0, 100, 100, 150],
  );
  assert.match(result.series[2].period_label, /0 trades$/);
});

test('monthly series includes a zero-trade month', () => {
  const result = buildPerformanceChartSeries(
    [
      baseline,
      point('2026-07-21T12:00:00+09:00', 100, 1),
      point('2026-09-05T12:00:00+09:00', 50, 0.5),
    ],
    'month',
    '2026-07-01',
    '2026-09-30',
  );

  assert.equal(result.periodCount, 3);
  assert.deepEqual(
    Array.from(result.series, item => item.cumulative_profit_krw),
    [0, 100, 100, 150],
  );
  assert.match(result.series[2].period_label, /0 trades$/);
});
