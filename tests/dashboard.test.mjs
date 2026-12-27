import assert from 'node:assert/strict';
import test from 'node:test';

import {createDashboard} from '../src/kimp_bot/static/dashboard.mjs';

test('dashboard controller keeps API reads separate from rendering', async () => {
  const calls = [];
  const rendered = [];
  const api = {
    async getState() {
      calls.push('state');
      return {status: {last_action: 'hold'}};
    },
    async getTradeLogs(limit) {
      calls.push(`trades:${limit}`);
      return {trades: [{symbol: 'XRP'}]};
    },
    async getPerformance(limit) {
      calls.push(`performance:${limit}`);
      return {summary: {total_profit_krw: 0}, series: []};
    },
  };
  const renderer = {
    renderSnapshot(value) {
      rendered.push(['state', value]);
    },
    renderTradeLogs(value) {
      rendered.push(['trades', value]);
    },
    renderPerformance(value) {
      rendered.push(['performance', value]);
    },
    toast(message) {
      assert.fail(message);
    },
  };
  const dashboard = createDashboard({
    api,
    renderer,
    documentRef: {},
    windowRef: {},
  });

  await dashboard.refresh();
  await dashboard.loadTradeLogs();
  await dashboard.loadTradeLogs();
  await dashboard.loadPerformance();
  await dashboard.loadPerformance();

  assert.deepEqual(calls, ['state', 'trades:100', 'performance:500']);
  assert.deepEqual(rendered, [
    ['state', {status: {last_action: 'hold'}}],
    ['trades', [{symbol: 'XRP'}]],
    [
      'performance',
      {summary: {total_profit_krw: 0}, series: []},
    ],
  ]);
});
