import assert from 'node:assert/strict';
import test from 'node:test';

import {capitalInUse, createOverviewRenderer} from '../src/kimp_bot/static/overview.mjs';

const NOW = Date.parse('2026-12-27T05:32:00Z');

class FakeElement {
  constructor() {
    this.children = [];
    this.attributes = {};
    this.className = '';
    this.hidden = false;
    this.textContent = '';
    this.style = {setProperty(name, value) { this[name] = value; }};
  }

  append(...children) { this.children.push(...children); }
  replaceChildren(...children) { this.children = children; }
  setAttribute(name, value) { this.attributes[name] = value; }
}

function setup() {
  const elements = new Map();
  const $ = id => {
    if (!elements.has(id)) elements.set(id, new FakeElement());
    return elements.get(id);
  };
  const overview = createOverviewRenderer({
    createElement: () => new FakeElement(),
    createElementNS: () => new FakeElement(),
    getElementById: $,
  }, () => NOW);
  return {$, overview, text: id => $(id).textContent};
}

const textOf = node => [node.textContent, ...node.children.map(textOf)].filter(Boolean).join(' ');

function state(changes = {}) {
  const base = {
    status: {
      live_mode: true, session_armed: true, maximum_cap_armed: false, automation_enabled: false,
      trade_in_progress: false, accounts_connected: true, last_action: 'hold',
    },
    market: {
      timestamp: '2026-12-27T05:32:00Z', kimp_pct: 0.599, entry_kimp_pct: 0.604, exit_kimp_pct: 0.561,
      bithumb: {bid: 3041}, binance: {ask: 2.1842},
    },
    balances: {
      bithumb: {krw_free: 412880}, binance: {usdt_free: 214.36, collateral_currency: 'USDT'},
    },
    position: {
      is_open: true, managed: true, source: 'managed', symbol: 'XRP', size: 120,
      entry_bithumb_krw: 2951, entry_binance_usdt: 2.1395, entry_usd_krw: 1385, entry_leverage: 2,
      entry_kimp_pct: -0.412, opened_at: '2026-12-26T12:14:00Z',
    },
    pnl: {spot_pnl_krw: 10800, futures_pnl_krw: -7426, estimated_fees_krw: 575, net_pnl_krw: 2799},
    settings: {
      symbol: 'XRP', entry_kimp_below_pct: 0, exit_kimp_above_pct: 1.3, stop_loss_enabled: true,
      stop_loss_kimp_below_pct: -1.5, leverage: 2,
    },
    risk: {
      max_experiment_krw: 600000, daily_entries: 0, max_daily_entries: 3,
      liquidation_warning_distance_pct: 20, liquidation_force_close_distance_pct: 5,
      binance_liquidation: {liquidation_distance_pct: 45.6},
    },
  };
  return Object.fromEntries(Object.entries(base).map(([key, value]) => [
    key, changes[key] === null ? null : {...value, ...changes[key]},
  ]));
}

const flat = {is_open: false, managed: false, source: 'none', size: 0};

test('open hedge shows net profit, its return, both legs and the close button', () => {
  const {$, overview, text} = setup();
  overview.renderSnapshot(state());

  assert.equal(text('netPnl'), '+₩2,799');
  assert.equal(text('tradeCaption'), '+0.53% after ₩575 in fees');
  assert.equal(text('capitalUsed'), '₩531,912');
  assert.equal(text('capitalCaption'), '89% of the ₩600,000 cap');
  assert.equal(text('liquidationCaption'), 'Warns at 20%, closes at 5%');
  assert.equal(text('freeKrw'), '₩412,880');
  assert.equal(text('freeUsdt'), '214.36 USDT');
  assert.equal(text('freeUsdtCaption'), 'Futures wallet only');
  assert.equal(text('hedgeMeta'), '120 XRP, 17h 18m');
  assert.match(textOf($('hedgeRows')), /Bithumb spot ₩2,951 ₩3,041 \+₩10,800/);
  assert.match(textOf($('hedgeRows')), /Fees, estimated −₩575 Net \+₩2,799/);
  assert.equal($('closeBtn').hidden, false);
  assert.equal($('closeBtn').disabled, false);
  assert.equal($('openBtn').hidden, true);
});

test('flat account offers opening, and keeps it locked until a live session is armed', () => {
  const {$, overview, text} = setup();
  overview.renderSnapshot(state({position: flat, pnl: null, status: {session_armed: false}}));

  assert.equal($('openBtn').hidden, false);
  assert.equal($('openBtn').disabled, true);
  assert.equal($('automationBtn').disabled, true);
  assert.equal(text('controlCopy'), 'Arm the live session to trade.');
  assert.equal($('maxArmBtn').hidden, false);
  assert.equal(text('capitalUsed'), '₩0');
  assert.equal($('hedgeEmpty').hidden, false);

  overview.renderSnapshot(state({position: flat, pnl: null}));
  assert.equal($('openBtn').disabled, false);
  assert.equal(text('armBtn'), 'Disarm');
});

test('simulation hides arming and says no real orders are sent', () => {
  const {$, overview, text} = setup();
  overview.renderSnapshot(state({position: flat, pnl: null, status: {live_mode: false, session_armed: false}}));

  assert.equal($('armBtn').hidden, true);
  assert.equal($('maxArmBtn').hidden, true);
  assert.equal(text('sessionState'), 'No real orders are sent');
  assert.equal($('openBtn').disabled, false);
});

test('a hedge opened outside the app cannot be closed from here', () => {
  const {$, overview, text} = setup();
  overview.renderSnapshot(state({position: {managed: false, source: 'external', hedge_verified: true, entry_leverage: null}, pnl: null}));

  assert.equal($('closeBtn').disabled, true);
  assert.match(text('controlCopy'), /only watch it/);
  assert.equal(text('netPnl'), '—');
  assert.equal(text('capitalUsed'), '—');
});

test('XRP on one exchange only is not shown as a hedge', () => {
  const {$, overview, text} = setup();
  const unpaired = {managed: false, source: 'external', hedge_verified: false, entry_leverage: null, entry_kimp_pct: 0.5, spot_size: 120, short_size: 0};
  const hasMarker = () => /Opened at/.test(textOf($('premiumChart')));
  const points = [24 * 60 - 1, 1].map(minutes => ({time: new Date(NOW - minutes * 60_000).toISOString(), kimp_pct: 0.4}));
  overview.renderPremiumHistory({symbol: 'XRP', window_hours: 24, points});
  overview.renderSnapshot(state({position: {entry_kimp_pct: 0.5}}));
  assert.equal(hasMarker(), true);

  overview.renderSnapshot(state({position: unpaired, pnl: null}));
  assert.equal(hasMarker(), false);
  assert.equal(text('tradeTitle'), 'Open hedge');
  assert.equal(text('netPnl'), 'None');
  assert.equal(text('tradeCaption'), 'XRP on Bithumb, no Binance short');
  assert.equal(text('controlCopy'), 'The bot will not open a hedge while this is in your account.');
  assert.equal($('closeBtn').hidden, true);
  assert.equal($('openBtn').hidden, false);
  assert.equal($('openBtn').disabled, true);
  assert.equal(text('capitalUsed'), '—');
  assert.equal(text('capitalCaption'), 'No hedge is open');
  assert.equal(text('hedgeMeta'), '');
  assert.equal($('hedgeTable').hidden, true);
  assert.equal($('hedgeEmpty').hidden, false);

  overview.renderSnapshot(state({position: {...unpaired, spot_size: 0, short_size: 120, entry_leverage: 2}, pnl: null}));
  assert.equal(text('tradeCaption'), 'XRP short on Binance, no Bithumb spot');
  assert.equal(text('capitalUsed'), '—');
});

test('page still renders before prices and accounts arrive', () => {
  const {$, overview, text} = setup();
  const waiting = state({market: null, pnl: null, position: flat, risk: {binance_liquidation: null}});
  overview.renderSnapshot({...waiting, balances: {bithumb: null, binance: null}});

  assert.equal(text('premiumValue'), '—');
  assert.equal(text('freeKrw'), '—');
  assert.equal(text('freeUsdt'), '—');
  assert.equal(text('freeUsdtCaption'), 'Balance is not available');
  assert.equal(text('liquidationCaption'), 'No Binance short is open');
  assert.match(textOf($('premiumChart')), /Waiting for the first price/);
});

test('chart uses saved history only for the asset on screen', () => {
  const {$, overview, text} = setup();
  const points = [2, 1].map(minutes => ({
    time: new Date(NOW - minutes * 60_000).toISOString(), kimp_pct: -0.4,
  }));
  overview.renderPremiumHistory({symbol: 'BTC', window_hours: 24, points});
  overview.renderSnapshot(state());
  assert.match($('premiumChart').attributes['aria-label'], /low 0\.60%/);
  assert.match(text('premiumNote'), /fills in while the bot runs/);

  overview.renderPremiumHistory({symbol: 'XRP', window_hours: 24, points});
  overview.renderSnapshot(state());
  assert.match($('premiumChart').attributes['aria-label'], /low −0\.40%, high 0\.60%/);
  assert.equal(text('premiumNote'), '');
});

test('recent trades list five at most and mark simulated ones', () => {
  const {$, overview} = setup();
  const trade = {
    closed_at: '2026-12-24T03:00:00Z', mode: 'live', entry_kimp_pct: -0.58, exit_kimp_pct: 1.38,
    actual_pnl_krw: 6321, roe_pct: 1.21, net_pnl_krw: 1, return_pct: 1,
  };
  const simulated = {...trade, mode: 'simulation', actual_pnl_krw: null, roe_pct: null, net_pnl_krw: -900, return_pct: -0.2};
  overview.renderRecentTrades([simulated, ...Array(6).fill(trade)]);

  const rows = $('recentTrades').children;
  assert.equal(rows.length, 5);
  assert.match(textOf(rows[0]), /Simulated .* −₩900 −0\.20%/);
  assert.match(textOf(rows[1]), /−0\.58% 1\.38% \+₩6,321 \+1\.21%/);

  overview.renderRecentTrades([]);
  assert.equal($('recentEmpty').hidden, false);
});

test('capital in use is spot cost plus futures margin', () => {
  assert.equal(capitalInUse(state().position), 120 * (2951 + 2.1395 * 1385 / 2));
  assert.equal(capitalInUse({is_open: false}), 0);
});

test('gaps are dashed, lone readings stay visible and the axis fits the data', () => {
  const {$, overview, text} = setup();
  const at = minutes => ({time: new Date(NOW - minutes * 60_000).toISOString(), kimp_pct: 0.4});
  overview.renderPremiumHistory({symbol: 'XRP', window_hours: 24, points: [at(120), at(60), at(59)]});
  overview.renderSnapshot(state());

  const paths = $('premiumChart').children.flatMap(child => child.children).map(path => path.attributes);
  assert.equal(paths.filter(path => path.class === 'gap').length, 2);
  assert.equal(paths.filter(path => path.class === 'band').length, 3);
  assert.ok(paths.filter(path => path.class !== 'gap').every(path => path.d.includes('L')));
  assert.match(text('premiumNote'), /middle value of every 2 minutes, and the shading its high and low\. Dashed parts have no readings/);
  const clock = minutes => new Date(NOW - minutes * 60_000)
    .toLocaleTimeString([], {hour: '2-digit', minute: '2-digit', hour12: false});
  assert.deepEqual($('premiumAxis').children.map(tick => tick.textContent),
    [clock(120), clock(90), clock(60), clock(30), 'Now']);
});

test('ROE caption separates uncounted trades from having none', () => {
  const {overview, text} = setup();
  const report = excluded => ({
    summary: {actual_trade_count: 0, excluded_trade_count: excluded, overall_roe_pct: null},
    roe: {mode: 'initial_capital_test'}, series: [],
  });
  overview.renderPerformance(report(11));
  assert.equal(text('overviewRoeCaption'), '11 past trades are not counted');
  overview.renderPerformance(report(1));
  assert.equal(text('overviewRoeCaption'), '1 past trade is not counted');
  overview.renderPerformance(report(0));
  assert.equal(text('overviewRoeCaption'), 'No completed live trades yet');
});
