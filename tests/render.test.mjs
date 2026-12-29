import assert from 'node:assert/strict';
import test from 'node:test';

import {createDashboardRenderer} from '../src/kimp_bot/static/render.mjs';

class FakeClassList {
  constructor() {
    this.values = new Set();
  }

  add(...values) {
    values.forEach(value => this.values.add(value));
  }

  remove(...values) {
    values.forEach(value => this.values.delete(value));
  }

  contains(value) {
    return this.values.has(value);
  }
}

class FakeElement {
  constructor(tagName = 'div') {
    this.tagName = tagName.toUpperCase();
    this.children = [];
    this.classList = new FakeClassList();
    this.attributes = {};
    this.style = {};
    this.textContent = '';
  }

  set className(value) {
    this._className = value;
    this.classList = new FakeClassList();
    String(value).split(/\s+/).filter(Boolean).forEach(item => this.classList.add(item));
  }

  get className() {
    return this._className || '';
  }

  append(...children) {
    this.children.push(...children);
  }

  replaceChildren(...children) {
    this.children = [...children];
  }

  setAttribute(name, value) {
    this.attributes[name] = String(value);
  }
}

function fakeDocument() {
  const elements = new Map();
  return {
    createElement: tagName => new FakeElement(tagName),
    getElementById(id) {
      if (!elements.has(id)) elements.set(id, new FakeElement());
      return elements.get(id);
    },
    querySelectorAll: () => [],
  };
}

function textOf(element) {
  return [element.textContent, ...element.children.map(textOf)].join(' ');
}

function fixedFxTrade() {
  return {
    id: 'trade-1',
    closed_at: '2026-07-26T04:42:00+00:00',
    symbol: 'XRP',
    close_reason: 'close',
    residual_size: 0,
    leverage: 2,
    mode: 'live',
    size: 1736.1,
    entry_estimated: false,
    entry_bithumb_krw: 1597.6,
    exit_bithumb_krw: 1591,
    entry_binance_usdt: 1.0914,
    exit_binance_usdt: 1.0871,
    entry_kimp_pct: -0.726,
    exit_kimp_pct: 0.098,
    entry_usd_krw: 1474.52,
    exit_usd_krw: 1462.1,
    spot_pnl_krw: -11467,
    futures_pnl_krw: 10915,
    gross_pnl_krw: -552,
    estimated_fees_krw: 1200,
    net_pnl_krw: -1752,
    return_pct: -0.04,
    actual_pnl_krw: -23730,
    actual_fx_pnl_krw: -18101,
    account_pnl_krw: -41831,
    roe_pct: -0.48,
    deployed_capital_krw: 4943168,
    pnl_source: 'constant_fx_balance',
  };
}

test('every active error gets its own labelled row', () => {
  const documentRef = fakeDocument();
  const renderer = createDashboardRenderer(documentRef, {});
  const box = documentRef.getElementById('errorBox');

  renderer.renderErrors({
    bithumb_account: 'not allowed client IP',
    binance_account: 'Invalid API-key',
    fx_guard: 'Automatic trades paused',
  });
  assert.equal(box.hidden, false);
  assert.deepEqual(box.children.map(row => row.children.map(part => part.textContent).join('')), [
    'Bithumb account: not allowed client IP',
    'Binance account: Invalid API-key',
    'FX guard: Automatic trades paused',
  ]);

  renderer.renderErrors({binance_account: 'Invalid API-key'});
  assert.equal(box.children.length, 1);

  renderer.renderErrors({});
  assert.equal(box.hidden, true);
  assert.equal(box.children.length, 0);
});

test('trade log renders compact summaries with expandable execution and model details', () => {
  const documentRef = fakeDocument();
  const renderer = createDashboardRenderer(documentRef, {});

  renderer.renderTradeLogs([fixedFxTrade()]);

  const root = documentRef.getElementById('tradeLogRows');
  assert.equal(root.children.length, 1);
  const entry = root.children[0];
  assert.equal(entry.tagName, 'DETAILS');
  assert.ok(entry.classList.contains('trade-log-entry'));

  const summary = entry.children[0];
  assert.equal(summary.tagName, 'SUMMARY');
  assert.equal(summary.children.length, 5);
  assert.match(textOf(summary), /1,736\.1/);
  assert.match(textOf(summary), /FIXED FX/);
  assert.match(textOf(summary), /\+0\.824%p/);
  assert.doesNotMatch(textOf(summary), /Model gross/);

  const details = entry.children[1];
  assert.ok(details.classList.contains('trade-detail-grid'));
  assert.match(textOf(details), /Execution/);
  assert.match(textOf(details), /Actual attribution/);
  assert.match(textOf(details), /Model attribution/);
  assert.match(textOf(details), /Gross/);
  assert.match(textOf(details), /−₩552/);
});

test('trade log labels fixed-initial-capital test ROE', () => {
  const documentRef = fakeDocument();
  const renderer = createDashboardRenderer(documentRef, {});
  const trade = {
    ...fixedFxTrade(),
    roe_pct: -118.65,
    roe_capital_krw: 20000,
    roe_mode: 'initial_capital_test',
  };

  renderer.renderTradeLogs([trade]);

  const entry = documentRef.getElementById('tradeLogRows').children[0];
  assert.match(textOf(entry.children[0]), /TEST ROE/);
  assert.match(textOf(entry.children[1]), /Test ROE basis/);
  assert.match(documentRef.getElementById('logCapitalCaption').textContent, /20,000/);
});

test('trade log labels prior account-balance records as legacy FX-included results', () => {
  const documentRef = fakeDocument();
  const renderer = createDashboardRenderer(documentRef, {});
  const legacy = {
    ...fixedFxTrade(),
    id: 'legacy-trade',
    pnl_source: 'account_balance',
    actual_fx_pnl_krw: null,
    account_pnl_krw: null,
  };

  renderer.renderTradeLogs([legacy]);

  const entry = documentRef.getElementById('tradeLogRows').children[0];
  assert.match(textOf(entry.children[0]), /LEGACY · FX INCLUDED/);
  assert.match(textOf(entry.children[1]), /Legacy outcome/);
  assert.match(textOf(entry.children[1]), /excluded from constant-FX performance/);
});
