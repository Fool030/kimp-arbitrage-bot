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

function fakeDashboard(states, history) {
  const calls = [];
  const rendered = [];
  const dashboard = createDashboard({
    api: {
      getState: async () => states.shift(),
      getPremiumHistory: history,
      getTradeLogs: async () => { calls.push('trades'); return {trades: []}; },
      getPerformance: async () => { calls.push('performance'); return {}; },
    },
    renderer: {
      renderSnapshot: () => rendered.push('snapshot'),
      renderPremiumHistory: (value, error) => rendered.push([value, error]),
      renderTradeLogs() {},
      renderPerformance() {},
      toast(message) { assert.fail(message); },
    },
    documentRef: {},
    windowRef: {},
  });
  return {calls, dashboard, rendered};
}

const snapshot = (isOpen, inProgress = false) => ({
  status: {trade_in_progress: inProgress}, position: {is_open: isOpen},
});

test('reports reload once after an automatic close has fully finished', async () => {
  const {calls, dashboard} = fakeDashboard([
    snapshot(false), snapshot(true), snapshot(false, true), snapshot(false), snapshot(false),
  ]);

  await dashboard.refresh();
  await dashboard.refresh();
  await dashboard.refresh();
  assert.deepEqual(calls, []);
  await dashboard.refresh();
  await dashboard.refresh();
  assert.deepEqual(calls, ['trades', 'performance']);
});

test('premium history redraws the chart and reports a failure inline', async () => {
  const history = {symbol: 'XRP', points: []};
  const replies = [async () => history, async () => { throw new Error('Not Found'); }];
  const {dashboard, rendered} = fakeDashboard([snapshot(false)], () => replies.shift()());

  await dashboard.refresh();
  await dashboard.loadPremiumHistory();
  await dashboard.loadPremiumHistory();

  assert.deepEqual(rendered, [
    'snapshot', [history, undefined], 'snapshot', [null, 'Not Found'], 'snapshot',
  ]);
});

function themeHarness(theme, localStorage) {
  const elements = new Map();
  const element = id => {
    if (!elements.has(id)) {
      elements.set(id, {
        listeners: {}, textContent: '',
        addEventListener(type, listener) { this.listeners[type] = listener; },
      });
    }
    return elements.get(id);
  };
  const root = {dataset: {theme}};
  const pending = () => new Promise(() => {});
  const dashboard = createDashboard({
    api: {getState: pending, getPremiumHistory: pending, getTradeLogs: pending, getPerformance: pending},
    renderer: {},
    documentRef: {documentElement: root, getElementById: element, querySelectorAll: () => []},
    windowRef: {localStorage, setInterval: () => 1},
  });
  dashboard.start();
  return {button: element('themeBtn'), root};
}

test('theme button switches between dark and light and remembers the choice', () => {
  const saved = {};
  const {button, root} = themeHarness('dark', {setItem: (key, value) => { saved[key] = value; }});

  assert.equal(button.textContent, 'Light mode');
  button.listeners.click();
  assert.deepEqual([root.dataset.theme, button.textContent, saved.theme], ['light', 'Dark mode', 'light']);
  button.listeners.click();
  assert.deepEqual([root.dataset.theme, button.textContent, saved.theme], ['dark', 'Light mode', 'dark']);
});

test('theme button starts from a saved light theme and works without storage', () => {
  const {button, root} = themeHarness('light', {setItem() { throw new Error('blocked'); }});

  assert.equal(button.textContent, 'Dark mode');
  button.listeners.click();
  assert.equal(root.dataset.theme, 'dark');
});
