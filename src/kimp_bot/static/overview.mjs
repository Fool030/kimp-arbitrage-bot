import {
  compact, duration, fmt, krw, premium, signedKrw, signedPct,
} from './format.mjs?v=console-v3';
import {buildPremiumChart, spreadLabels} from './premium-model.mjs?v=console-v3';

const SVG_NS = 'http://www.w3.org/2000/svg';
const SIGNALS = {hold: 'Hold', open: 'Open', close: 'Close', stop_loss: 'Stop loss'};
const RECENT_TRADES = 5;

export function capitalInUse(position) {
  if (!position.is_open) return 0;
  const {size, entry_bithumb_krw: spot, entry_binance_usdt: futures, entry_usd_krw: fx} = position;
  if (!spot || !futures || !fx || !position.entry_leverage) return null;
  return size * (spot + futures * fx / position.entry_leverage);
}

// The bot also reports a coin held on one exchange only as an external position, but that is not a hedge.
export function unpairedText(position) {
  if (!position.is_open || position.source !== 'external' || position.hedge_verified) return null;
  return position.spot_size > 0 ? `${position.symbol} on Bithumb, no Binance short` : `${position.symbol} short on Binance, no Bithumb spot`;
}

export function createOverviewRenderer(documentRef, now = () => Date.now()) {
  const $ = id => documentRef.getElementById(id);
  const set = (id, value) => { $(id).textContent = value; };
  let history = null;
  let historyError = null;

  function element(tag, className = '', text = null) {
    const node = documentRef.createElement(tag);
    if (className) node.className = className;
    if (text != null) node.textContent = text;
    return node;
  }

  function svg(name, attributes) {
    const node = documentRef.createElementNS(SVG_NS, name);
    Object.entries(attributes).forEach(([key, value]) => node.setAttribute(key, String(value)));
    return node;
  }

  function placed(className, position, text = null) {
    const node = element('div', className, text);
    Object.entries(position).forEach(([key, value]) => { node.style[key] = `${value.toFixed(2)}%`; });
    return node;
  }

  function linePath(points) {
    return points.map(([x, y], index) => `${index ? 'L' : 'M'}${x.toFixed(2)} ${y.toFixed(2)}`).join('');
  }

  function renderPremiumChart(next) {
    const {market, settings, position} = next; const at = now();
    const points = history && history.symbol === settings.symbol ? history.points : [];
    const chart = buildPremiumChart({
      points, now: at, windowHours: history?.window_hours || 24,
      latest: market ? {time: market.timestamp, kimp_pct: market.kimp_pct} : null,
      entry: settings.entry_kimp_below_pct,
      exit: settings.exit_kimp_above_pct,
      stop: settings.stop_loss_enabled ? settings.stop_loss_kimp_below_pct : null,
      opened: position.is_open && !unpairedText(position) ? {time: position.opened_at, kimp_pct: position.entry_kimp_pct} : null,
    });
    const root = $('premiumChart'); root.replaceChildren();
    set('premiumNote', historyError ? `Saved history is unavailable: ${historyError}`
      : points.length < 2 ? 'The line fills in while the bot runs, and is kept when you restart it.'
        : [
          chart?.periodMinutes > 1 ? `The line is the middle value of every ${chart.periodMinutes} minutes, and the shading its high and low.` : '',
          chart?.gaps.length ? 'Dashed parts have no readings because the bot was off, offline or asleep.' : '',
        ].filter(Boolean).join(' '));
    const clock = time => new Date(time).toLocaleTimeString([], {hour: '2-digit', minute: '2-digit', hour12: false});
    $('premiumAxis').replaceChildren(...(chart ? [4, 3, 2, 1, 0] : []).map(step => element('span', '',
      step ? clock(at - (at - chart.start) * step / 4) : 'Now')));
    if (!chart) {
      root.setAttribute('aria-label', 'No premium readings yet');
      root.append(element('p', 'chart-empty', 'Waiting for the first price from both exchanges.'));
      return;
    }

    root.setAttribute('aria-label', `Premium since ${clock(chart.start)}: low ${premium(chart.low)}, high ${premium(chart.high)}, now ${premium(chart.last.value)}`);
    root.append(
      placed('zone exit', {top: 0, height: chart.exitY}),
      placed('zone enter', {top: chart.entryY, height: 100 - chart.entryY}),
    );
    if (chart.stopY != null) root.append(placed('stop-line', {top: chart.stopY}));
    const canvas = svg('svg', {viewBox: '0 0 100 100', preserveAspectRatio: 'none', 'aria-hidden': 'true'});
    chart.ranges.forEach(range => canvas.append(svg('path', {class: 'band', d: `${linePath(range)}Z`})));
    chart.gaps.forEach(gap => canvas.append(svg('path', {class: 'gap', d: linePath(gap), 'vector-effect': 'non-scaling-stroke'})));
    // Repeating a lone reading draws it as a dot instead of nothing.
    chart.segments.forEach(segment => canvas.append(svg('path', {d: linePath(segment.length > 1 ? segment : [...segment, ...segment]), 'vector-effect': 'non-scaling-stroke'})));
    root.append(canvas);
    if (chart.opened) {
      const side = chart.opened.x > 70 ? 'before' : 'after'; const edge = chart.opened.y > 85 ? 'above' : 'below';
      root.append(
        placed('marker opened', {left: chart.opened.x, top: chart.opened.y}),
        placed(`opened-label ${side} ${edge}`, {left: chart.opened.x, top: chart.opened.y}, `Opened at ${premium(position.entry_kimp_pct)}`),
      );
    }
    root.append(placed('marker', {left: chart.last.x, top: chart.last.y}));
    const labels = [
      {className: 'now', text: premium(chart.last.value), y: chart.last.y},
      {className: 'exit', text: `Exit ${fmt(settings.exit_kimp_above_pct)}`, y: chart.exitY},
      {className: 'enter', text: `Enter ${fmt(settings.entry_kimp_below_pct)}`, y: chart.entryY},
    ];
    if (chart.stopY != null) labels.push({className: 'stop', text: `Stop ${fmt(settings.stop_loss_kimp_below_pct)}`, y: chart.stopY});
    spreadLabels(labels, 7).forEach(label => root.append(placed(`edge-label ${label.className}`, {top: label.y}, label.text)));
  }

  function renderPanel(next) {
    const {position, pnl, risk, settings, status} = next;
    const armedOut = status.live_mode && !status.session_armed;
    const external = position.source === 'external';
    const unpaired = unpairedText(position); const hedged = position.is_open && !unpaired;
    const capital = capitalInUse(position);
    set('tradeTitle', hedged ? 'Net profit if closed now' : 'Open hedge');
    set('netPnl', pnl ? signedKrw(pnl.net_pnl_krw) : hedged ? '—' : 'None');
    $('netPnl').className = `panel-value ${pnl && pnl.net_pnl_krw > 0 ? 'positive' : pnl && pnl.net_pnl_krw < 0 ? 'negative' : ''}`;
    set('tradeCaption', pnl
      ? `${capital ? `${signedPct(pnl.net_pnl_krw / capital * 100)} after` : 'After'} ${krw(pnl.estimated_fees_krw)} in fees`
      : unpaired ? unpaired
        : position.is_open ? 'Entry prices are not verified yet'
          : status.automation_enabled ? 'Auto trading opens one when the premium is low enough' : 'Nothing is held right now');
    set('ruleOpen', `${premium(settings.entry_kimp_below_pct)} or lower`);
    set('ruleClose', `${premium(settings.exit_kimp_above_pct)} or higher`);
    set('ruleStop', settings.stop_loss_enabled ? `${premium(settings.stop_loss_kimp_below_pct)} or lower` : 'Off');
    set('ruleLeverage', `${settings.leverage}×`);
    set('ruleEntries', `${risk.daily_entries} of ${risk.max_daily_entries}`);

    $('openBtn').hidden = hedged; $('closeBtn').hidden = !hedged;
    $('openBtn').disabled = status.trade_in_progress || position.is_open || armedOut;
    $('closeBtn').disabled = status.trade_in_progress || !position.is_open || !position.managed || armedOut;
    const copy = status.trade_in_progress ? 'An order is in progress.'
      : unpaired ? 'The bot will not open a hedge while this is in your account.'
        : external ? 'This hedge was opened outside the app, so you can only watch it here.'
          : armedOut ? `Arm the live session to ${position.is_open ? 'close this hedge' : 'trade'}.` : '';
    set('controlCopy', copy); $('controlCopy').hidden = !copy;

    set('sessionTitle', status.live_mode ? 'Live session' : 'Simulation');
    set('sessionState', !status.live_mode ? 'No real orders are sent'
      : status.maximum_cap_armed ? `Armed to the maximum, ${krw(risk.maximum_hedge_notional_krw)}`
        : status.session_armed ? `Armed up to ${krw(risk.max_experiment_krw)}` : 'Not armed');
    $('armBtn').hidden = !status.live_mode; $('armBtn').disabled = !status.live_mode;
    set('armBtn', status.session_armed ? 'Disarm' : 'Arm');
    $('maxArmBtn').hidden = !status.live_mode || status.session_armed;
    $('maxArmBtn').disabled = !status.live_mode || status.session_armed || status.trade_in_progress || position.is_open || !status.accounts_connected || !next.market;
    set('automationState', status.automation_enabled ? 'On' : 'Off');
    set('automationBtn', status.automation_enabled ? 'Pause' : 'Start');
    $('automationBtn').disabled = status.trade_in_progress || armedOut;
  }

  function renderAccount(next) {
    const {balances, position, risk} = next;
    const distance = risk.binance_liquidation?.liquidation_distance_pct;
    const warning = risk.liquidation_warning_distance_pct; const forced = risk.liquidation_force_close_distance_pct;
    set('liquidationDistance', distance == null ? '—' : `${fmt(distance, 1)}%`);
    set('liquidationCaption', distance == null ? 'No Binance short is open' : `Warns at ${compact(warning)}%, closes at ${compact(forced)}%`);

    const unpaired = unpairedText(position);
    const capital = unpaired ? null : capitalInUse(position); const used = capital == null ? null : capital / risk.max_experiment_krw * 100;
    set('capitalUsed', krw(capital));
    set('capitalCaption', unpaired ? 'No hedge is open' : used == null ? 'Entry prices are not known' : `${fmt(used, 0)}% of the ${krw(risk.max_experiment_krw)} cap`);

    const {bithumb, binance} = balances;
    set('freeKrw', bithumb ? krw(bithumb.krw_free) : '—');
    set('freeKrwCaption', bithumb ? 'KRW cash' : 'Balance is not available');
    set('freeUsdt', binance ? `${fmt(binance.usdt_free)} ${binance.collateral_currency}` : '—');
    set('freeUsdtCaption', binance ? 'Futures wallet only' : 'Balance is not available');
  }

  function row(cells) {
    const line = element('tr');
    cells.forEach(([text, className = ''], index) => {
      const cell = element(index ? 'td' : 'th', className, text);
      if (!index) cell.setAttribute('scope', 'row');
      line.append(cell);
    });
    return line;
  }

  function renderHedge(next) {
    const {market, pnl, position} = next; const hedged = position.is_open && !unpairedText(position);
    set('hedgeMeta', hedged ? `${compact(position.size, 4)} ${position.symbol}${position.opened_at ? `, ${duration(position.opened_at, now())}` : ''}` : '');
    $('hedgeTable').hidden = !hedged; $('hedgeEmpty').hidden = hedged;
    if (!hedged) return;
    $('hedgeRows').replaceChildren(
      row([['Bithumb spot', 'strong'], [position.entry_bithumb_krw ? `₩${compact(position.entry_bithumb_krw, 2)}` : '—'], [market ? `₩${compact(market.bithumb.bid, 2)}` : '—'], [pnl ? signedKrw(pnl.spot_pnl_krw) : '—', 'number strong']]),
      row([['Binance short', 'strong'], [position.entry_binance_usdt ? `$${compact(position.entry_binance_usdt, 4)}` : '—'], [market ? `$${compact(market.binance.ask, 4)}` : '—'], [pnl ? signedKrw(pnl.futures_pnl_krw) : '—', 'number strong']]),
      row([['Fees, estimated'], [''], [''], [pnl ? krw(-pnl.estimated_fees_krw) : '—', 'number strong']]),
      row([['Net', 'strong'], [''], [''], [pnl ? signedKrw(pnl.net_pnl_krw) : '—', `number strong ${pnl && pnl.net_pnl_krw > 0 ? 'positive' : pnl && pnl.net_pnl_krw < 0 ? 'negative' : ''}`]]),
    );
  }

  function renderSnapshot(next) {
    const {market, settings, status} = next;
    set('heroSymbol', settings.symbol);
    set('premiumValue', market ? premium(market.kimp_pct) : '—');
    set('entryPremium', market ? premium(market.entry_kimp_pct) : '—');
    set('exitPremium', market ? premium(market.exit_kimp_pct) : '—');
    set('signalName', SIGNALS[status.last_action] || status.last_action);
    renderPremiumChart(next); renderPanel(next); renderAccount(next); renderHedge(next);
  }

  function renderPremiumHistory(nextHistory, error = null) {
    if (nextHistory) history = nextHistory;
    historyError = error;
  }

  function renderPerformance(report) {
    const {summary, series = []} = report;
    const started = series.length ? new Date(series[0].timestamp).toLocaleDateString('en-US', {month: 'short', day: 'numeric'}) : null;
    set('overviewRoeLabel', report.roe?.mode === 'initial_capital_test' ? 'Strategy ROE, test mode' : started ? `Strategy ROE since ${started}` : 'Strategy ROE');
    set('overviewRoe', signedPct(summary.overall_roe_pct));
    const excluded = summary.excluded_trade_count;
    set('overviewRoeCaption', !summary.actual_trade_count
      ? excluded ? `${excluded} past trade${excluded === 1 ? ' is' : 's are'} not counted` : 'No completed live trades yet'
      : summary.benchmark_roe_pct == null ? 'S&P 500 comparison is not available' : `S&P 500 over the same trades ${signedPct(summary.benchmark_roe_pct)}`);
  }

  function renderRecentTrades(items) {
    const trades = items.slice(0, RECENT_TRADES); const root = $('recentTrades'); root.replaceChildren();
    $('recentTable').hidden = !trades.length; $('recentEmpty').hidden = trades.length > 0;
    if (!trades.length) return;
    const premiums = trades.flatMap(item => [item.entry_kimp_pct, item.exit_kimp_pct]);
    const high = Math.max(...premiums); const low = Math.min(...premiums); const pad = (high - low) * .08 || .1;
    const at = value => (value - low + pad) / (high - low + pad * 2) * 100;
    trades.forEach(item => {
      const settled = item.actual_pnl_krw != null && item.roe_pct != null;
      const profit = settled ? item.actual_pnl_krw : item.net_pnl_krw; const roe = settled ? item.roe_pct : item.return_pct;
      const tone = profit < 0 ? 'negative' : '';
      const line = row([[new Date(item.closed_at).toLocaleDateString('en-US', {month: 'short', day: 'numeric'})], [''], [signedKrw(profit), `number strong ${tone}`], [signedPct(roe), `number ${tone}`]]);
      if (item.mode === 'simulation') line.children[0].append(element('span', 'cell-note', 'Simulated'));
      const from = at(item.entry_kimp_pct); const to = at(item.exit_kimp_pct);
      const range = element('div', `range ${tone}`); const track = element('div', 'range-track');
      track.append(placed('range-bar', {left: Math.min(from, to), width: Math.abs(to - from)}), placed('range-end', {left: to}));
      range.append(element('span', 'range-from', premium(item.entry_kimp_pct)), track, element('span', '', premium(item.exit_kimp_pct)));
      line.children[1].append(range); root.append(line);
    });
  }

  return {renderPerformance, renderPremiumHistory, renderRecentTrades, renderSnapshot};
}
