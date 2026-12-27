import {
  buildPerformanceChartSeries,
  chartExtent,
  localDateKey,
} from './performance-model.mjs?v=trade-log-v3';

export function createDashboardRenderer(
  documentRef = globalThis.document,
  windowRef = globalThis.window,
) {
  let formInitialized = false;
  let performanceReport = null;
  let pnlView = 'drivers';
  let selectedPnlKey = null;
  const $ = id => documentRef.getElementById(id);
  const fmt = (value, digits = 2) => value == null || Number.isNaN(Number(value)) ? '—' : Number(value).toLocaleString('en-US', {minimumFractionDigits: digits, maximumFractionDigits: digits});
  const compact = (value, digits = 6) => value == null || Number.isNaN(Number(value)) ? '—' : Number(value).toLocaleString('en-US', {minimumFractionDigits: 0, maximumFractionDigits: digits});
  const krw = value => value == null ? '—' : `${Number(value) < 0 ? '−' : ''}₩${Math.abs(Number(value)).toLocaleString('en-US', {maximumFractionDigits: 0})}`;
  const usdt = value => value == null ? '—' : `${fmt(value, 3)} USDT`;
  const pct = value => value == null ? '—' : `${Number(value) >= 0 ? '+' : ''}${fmt(value, 3)}%`;
  const pctPoint = value => value == null || Number.isNaN(Number(value)) ? '—' : `${Number(value) >= 0 ? '+' : ''}${fmt(value, 3)}%p`;
  const clamp = (value, min, max) => Math.min(Math.max(value, min), max);
  const set = (id, value) => { $(id).textContent = value; };
  const tone = (id, value) => {
    const el = $(id); el.classList.remove('positive', 'negative');
    if (Number(value) > 0) el.classList.add('positive');
    if (Number(value) < 0) el.classList.add('negative');
  };

  const viewTabs = Array.from(documentRef.querySelectorAll('[data-view]'));
  const viewPanels = Array.from(documentRef.querySelectorAll('[data-view-panel]'));

  function activateView(name, moveFocus = false) {
    viewTabs.forEach(tab => {
      const active = tab.dataset.view === name;
      tab.classList.toggle('active', active);
      tab.setAttribute('aria-selected', String(active));
      tab.tabIndex = active ? 0 : -1;
      if (active && moveFocus) tab.focus();
    });
    viewPanels.forEach(panel => {
      panel.hidden = panel.dataset.viewPanel !== name;
    });
  }

  function toast(message) {
    const el = $('toast'); el.textContent = message; el.classList.add('show');
    windowRef.setTimeout(() => el.classList.remove('show'), 2600);
  }

  function renderPnlChart(next) {
    const pnl = next.pnl;
    documentRef.querySelectorAll('[data-pnl-view]').forEach(button => button.setAttribute('aria-pressed', String(button.dataset.pnlView === pnlView)));
    const definitions = pnlView === 'drivers' ? [
      {key: 'premium_pnl_krw', label: 'KIMP movement', detail: 'Change in the KRW basis between the entry hedge and the current executable prices.'},
      {key: 'fx_pnl_krw', label: 'FX movement', detail: 'Effect of USD/KRW movement on the value of the offshore short leg.'},
      {key: 'estimated_fees_krw', label: 'Est. fees', negative: true, detail: 'Estimated round-trip fees across both venues at the configured fee rate.'}
    ] : [
      {key: 'spot_pnl_krw', label: 'Bithumb spot', detail: 'Marked profit or loss on the domestic spot position.'},
      {key: 'futures_pnl_krw', label: 'Binance short', detail: 'Marked profit or loss on the offshore futures short, converted to KRW.'},
      {key: 'estimated_fees_krw', label: 'Est. fees', negative: true, detail: 'Estimated round-trip fees across both venues at the configured fee rate.'}
    ];
    const rows = definitions.map(item => ({...item, value: pnl ? Number(pnl[item.key]) * (item.negative ? -1 : 1) : 0}));
    const maximum = Math.max(...rows.map(item => Math.abs(item.value)), 1);
    const availableKeys = rows.map(item => item.key);
    if (!selectedPnlKey || !availableKeys.includes(selectedPnlKey)) selectedPnlKey = rows[0].key;
    const root = $('pnlChart'); root.replaceChildren();
    rows.forEach(item => {
      const button = documentRef.createElement('button'); button.type = 'button'; button.className = 'pnl-bar-row';
      button.setAttribute('aria-label', `${item.label}: ${krw(item.value)}. ${item.detail}`);
      const label = documentRef.createElement('span'); label.className = 'pnl-bar-label'; label.textContent = item.label;
      const track = documentRef.createElement('span'); track.className = 'pnl-track';
      const direction = item.value > 0 ? 'gain' : item.value < 0 ? 'loss' : 'flat';
      const fill = documentRef.createElement('span'); fill.className = `pnl-fill ${direction}`; fill.style.width = `${Math.abs(item.value) / maximum * 48}%`; track.append(fill);
      const value = documentRef.createElement('span'); value.className = `pnl-bar-value ${item.value > 0 ? 'positive' : item.value < 0 ? 'negative' : ''}`; value.textContent = krw(item.value);
      button.append(label, track, value);
      button.addEventListener('click', () => { selectedPnlKey = item.key; set('pnlDetail', item.detail); });
      root.append(button);
    });
    const selected = rows.find(item => item.key === selectedPnlKey) || rows[0];
    set('pnlDetail', pnl ? selected.detail : 'No verified hedge is available for attribution.');
    const net = pnl ? pnl.net_pnl_krw : 0;
    set('marketNetPnl', krw(net)); tone('marketNetPnl', net);
  }

  function setMeter(id, progress) {
    const value = clamp(progress, 0, 100); const meter = $(id);
    meter.style.setProperty('--progress', value); meter.setAttribute('aria-valuenow', value.toFixed(1));
  }

  function renderPositionVisual(next) {
    const position = next.position; const futures = next.balances.binance; const market = next.market;
    const spotSize = Number(position.spot_size || 0); const shortSize = Number(position.short_size || 0);
    const ratio = spotSize > 0 ? shortSize / spotSize * 100 : 0;
    const largestLeg = Math.max(spotSize, shortSize); const aligned = position.is_open && position.hedge_verified && largestLeg > 0 && Math.abs(spotSize - shortSize) / largestLeg <= .005;
    set('spotLaneValue', `${fmt(spotSize, 4)} ${next.settings.symbol}`); set('shortLaneValue', `${fmt(shortSize, 4)} ${next.settings.symbol}`);
    $('hedgePair').dataset.state = !position.is_open ? 'flat' : aligned ? 'verified' : 'mismatch';
    $('hedgePair').setAttribute('aria-label', position.is_open ? `Bithumb spot ${fmt(spotSize, 4)} ${next.settings.symbol}; Binance short ${fmt(shortSize, 4)} ${next.settings.symbol}; short to spot ratio ${spotSize > 0 ? `${fmt(ratio, 1)} percent` : 'unavailable'}` : 'No active hedge');
    if (!position.is_open) {
      set('positionRiskStatus', 'Flat'); set('hedgeStateBadge', 'Ready'); $('hedgeStateBadge').className = 'position-badge';
      set('hedgeVerdict', 'No position');
    } else {
      const external = position.source === 'external';
      set('positionRiskStatus', external ? 'Observe only' : 'Managed');
      set('hedgeStateBadge', aligned ? 'Verified' : position.hedge_verified ? 'Imbalanced' : 'Mismatch');
      $('hedgeStateBadge').className = `position-badge ${aligned ? '' : 'external'}`;
      set('hedgeVerdict', aligned ? `${fmt(ratio, 1)}% hedged` : 'Exposure mismatch');
    }
    const liquidation = futures && futures.position ? Number(futures.position.liquidation_price_usdt || 0) : 0;
    const current = market ? Number(market.binance.last || 0) : 0;
    const headroom = liquidation > 0 && current > 0 ? Math.max((liquidation / current - 1) * 100, 0) : 0;
    if (liquidation > 0) set('liquidationPrice', `${fmt(liquidation, 4)} USDT · ${fmt(headroom, 1)}% away`);
    else set('liquidationPrice', 'Not available');
    $('liquidationBuffer').style.width = `${clamp(headroom / 50 * 100, 0, 100)}%`;
    const buffer = $('liquidationBuffer').parentElement; buffer.setAttribute('aria-valuenow', clamp(headroom, 0, 50).toFixed(1));
  }

  function renderRiskMeters(next) {
    const capitalLimit = Number(next.risk.max_experiment_krw);
    const capitalProgress = Number(next.settings.order_amount_krw) / capitalLimit * 100;
    const maximumNotional = next.status.maximum_cap_armed ? Number(next.risk.maximum_hedge_notional_krw) : null;
    const entryProgress = next.risk.max_daily_entries ? Number(next.risk.daily_entries) / Number(next.risk.max_daily_entries) * 100 : 0;
    const leverageProgress = Number(next.settings.leverage) / 2 * 100;
    set('configuredAmount', krw(maximumNotional == null ? next.settings.order_amount_krw : maximumNotional)); set('dailyEntries', `${next.risk.daily_entries} / ${next.risk.max_daily_entries}`); set('riskLeverage', `${fmt(next.settings.leverage, 0)}×`);
    set('capitalCapLabel', maximumNotional == null ? `Capital cap · ${krw(capitalLimit)}` : `Hedge max · ${krw(maximumNotional)}`);
    setMeter('capitalMeter', capitalProgress); setMeter('entryMeter', entryProgress); setMeter('leverageMeter', leverageProgress);
  }

  function renderLiquidity(next) {
    const bithumb = next.balances.bithumb; const binance = next.balances.binance; const symbol = next.settings.symbol;
    function update(prefix, available, free, total, formatter) {
      const ring = $(`${prefix}Ring`);
      ring.classList.toggle('is-unavailable', !available);
      if (!available) {
        ring.classList.remove('is-empty');
        set(`${prefix}Share`, '—'); set(`${prefix}Available`, '—'); set(`${prefix}Locked`, '—');
        ring.setAttribute('aria-label', 'Balance unavailable');
        return;
      }
      const freeValue = Number(free || 0); const totalValue = Number(total || 0); const lockedValue = Math.max(totalValue - freeValue, 0);
      const freeShare = totalValue > 0 ? clamp(freeValue / totalValue * 100, 0, 100) : 0;
      ring.classList.toggle('is-empty', totalValue <= 0);
      set(`${prefix}Share`, totalValue > 0 ? `${fmt(freeShare, 0)}% free` : 'Empty');
      set(`${prefix}Available`, formatter(freeValue)); set(`${prefix}Locked`, formatter(lockedValue));
      ring.setAttribute('aria-label', totalValue > 0 ? `${fmt(freeShare, 0)} percent available, ${fmt(100 - freeShare, 0)} percent locked` : 'Empty balance');
    }
    set('accountStatus', bithumb && binance ? 'Live account balances' : 'Balances unavailable');
    set('bithumbAssetLabel', `${symbol} asset`);
    update('bithumbKrw', Boolean(bithumb), bithumb && bithumb.krw_free, bithumb && bithumb.krw_total, value => krw(value));
    update('bithumbAsset', Boolean(bithumb), bithumb && bithumb.asset_free, bithumb && bithumb.asset_total, value => `${fmt(value, 4)} ${symbol}`);
    const collateral = binance ? binance.collateral_currency : 'USDT';
    set('binanceBalanceLabel', `${collateral} collateral`);
    update('binanceUsdt', Boolean(binance), binance && binance.usdt_free, binance && binance.usdt_total, value => `${fmt(value, 3)} ${collateral}`);
    set('binancePosition', binance ? `${fmt(binance.position.unrealized_pnl_usdt, 3)} ${binance.position.quote_currency}` : '—');
  }

  function render(next) {
    const status = next.status;
    const market = next.market;
    const settings = next.settings;
    const position = next.position;
    const pnl = next.pnl;
    $('connectionDot').className = `dot ${status.connected ? 'good' : 'bad'}`;
    set('connectionText', status.connected ? (status.accounts_connected ? 'Markets & accounts' : (status.private_api_enabled ? 'Markets · partial account' : 'Public markets only')) : 'Disconnected');
    set('heroSymbol', settings.symbol);
    set('entryTarget', pct(settings.entry_kimp_below_pct));
    set('exitTarget', pct(settings.exit_kimp_above_pct));
    set('signalName', status.last_action.replace('_', ' ').replace(/\b\w/g, c => c.toUpperCase()));
    set('modeTag', status.live_mode ? (status.session_armed ? (status.maximum_cap_armed ? 'Live · Max armed' : 'Live · Armed') : 'Live · Disarmed') : 'Dry run');
    set('controlMode', status.live_mode ? 'Live capital' : 'Simulation');

    if (market) {
      set('premiumValue', `${fmt(market.kimp_pct, 3)}%`);
      set('entryPremium', pct(market.entry_kimp_pct));
      set('exitPremium', pct(market.exit_kimp_pct));
      set('updatedAt', new Date(market.timestamp).toLocaleTimeString());
    } else {
      set('premiumValue', '—%'); set('entryPremium', '—'); set('exitPremium', '—'); set('updatedAt', '—');
    }

    set('hedgeRatio', position.is_open ? `${fmt(position.hedge_ratio * 100, 1)}%` : '—');
    set('hedgeCaption', position.is_open ? `${fmt(position.spot_size, 4)} spot / ${fmt(position.short_size, 4)} short` : 'Spot vs futures short');
    if (position.is_open) {
      const external = position.source === 'external';
      set('positionMode', external ? (position.hedge_verified ? 'Observe only' : 'Partial account sync') : position.source);
      set('positionName', `${settings.symbol} Hedge`);
      set('positionBadge', external ? (position.hedge_verified ? 'External' : 'Unverified') : 'Managed');
      $('positionBadge').className = `position-badge ${external ? 'external' : ''}`;
      set('positionEntry', `${pct(position.entry_kimp_pct)}${position.entry_estimated ? ' · estimated' : ''}`);
    } else {
      set('positionMode', 'No position'); set('positionName', 'Flat'); set('positionBadge', 'Ready');
      $('positionBadge').className = 'position-badge';
      set('positionEntry', '—');
    }

    const net = pnl ? pnl.net_pnl_krw : 0; set('netPnl', krw(net)); tone('netPnl', net);
    renderPnlChart(next);
    renderPositionVisual(next); renderRiskMeters(next); renderLiquidity(next);

    $('openBtn').disabled = status.trade_in_progress || position.is_open || (status.live_mode && !status.session_armed);
    $('closeBtn').disabled = status.trade_in_progress || !position.is_open || !position.managed || (status.live_mode && !status.session_armed);
    $('automationBtn').disabled = status.trade_in_progress || (status.live_mode && !status.session_armed);
    set('automationBtn', status.automation_enabled ? 'Pause auto' : 'Start auto');
    set('armBtn', status.live_mode ? (status.session_armed ? 'Disarm session' : 'Arm session') : 'Live disabled');
    $('armBtn').disabled = !status.live_mode;
    set('maxArmBtn', status.maximum_cap_armed ? 'Maximum armed' : (status.session_armed ? 'Disarm for max' : 'Arm maximum'));
    $('maxArmBtn').disabled = !status.live_mode || status.session_armed || status.trade_in_progress || position.is_open || !status.accounts_connected || !market;
    set('controlCopy', position.source === 'external' ? 'An existing account hedge was detected. It is intentionally observe-only and cannot be closed or increased by this app.' : 'Arm maximum matches the hedge notional to the smaller of Bithumb cash and FX-converted, leveraged Binance capacity.');

    const errors = Object.values(status.errors || {});
    set('errorBox', errors.join(' · ')); $('errorBox').classList.toggle('show', errors.length > 0);
    renderActivity(next.activity || []);
    if (!formInitialized) { populateForm(settings, next.risk); formInitialized = true; }
  }

  function populateForm(s, risk) {
    $('symbol').value = s.symbol; $('entry').value = s.entry_kimp_below_pct; $('exit').value = s.exit_kimp_above_pct;
    $('capitalCap').value = risk.max_experiment_krw;
    $('amount').max = String(risk.max_experiment_krw);
    $('amount').value = s.order_amount_krw; $('leverage').value = s.leverage; $('slippage').value = s.max_slippage_bps;
    $('interval').value = s.poll_interval_seconds; $('stopEnabled').checked = s.stop_loss_enabled; $('stopLoss').value = s.stop_loss_kimp_below_pct;
  }

  function renderActivity(items) {
    const root = $('activity'); root.replaceChildren();
    items.slice(0, 10).forEach(item => {
      const event = documentRef.createElement('div'); event.className = 'event';
      const dot = documentRef.createElement('span'); dot.className = 'event-dot';
      const copy = documentRef.createElement('div'); const title = documentRef.createElement('strong'); const text = documentRef.createElement('p');
      title.textContent = item.label; text.textContent = `${item.message} · ${new Date(item.time).toLocaleTimeString()}`;
      copy.append(title, text); event.append(dot, copy); root.append(event);
    });
  }

  function renderTradeLogs(items) {
    const actualItems = items.filter(item => item.pnl_source === 'constant_fx_balance' && item.actual_pnl_krw != null && item.roe_pct != null);
    const totalNet = actualItems.reduce((sum, item) => sum + Number(item.actual_pnl_krw), 0);
    const wins = actualItems.filter(item => Number(item.actual_pnl_krw) > 0).length;
    const winRate = actualItems.length ? wins / actualItems.length * 100 : null;
    const testRoeMode = actualItems.length > 0 && actualItems.every(item => item.roe_mode === 'initial_capital_test');
    const testInitialCapital = testRoeMode ? Number(actualItems[0].roe_capital_krw) : null;
    const totalReturn = actualItems.length ? (
      testRoeMode
        ? totalNet / testInitialCapital * 100
        : (actualItems.reduce((factor, item) => factor * (1 + Number(item.roe_pct) / 100), 1) - 1) * 100
    ) : null;
    set('logTradeCount', String(items.length));
    set('logTradeCountCaption', items.length ? `${items.filter(item => item.residual_size > 0).length} partial · ${items.length - items.filter(item => item.residual_size > 0).length} fully closed` : 'No completed trades');
    set('logNetPnl', krw(totalNet)); tone('logNetPnl', totalNet);
    set('logNetCaption', actualItems.length ? `${actualItems.length} constant-FX · ${items.length - actualItems.length} excluded` : 'No constant-FX trades yet');
    set('logWinRate', winRate == null ? '—' : `${fmt(winRate, 1)}%`);
    set('logWinRateCaption', actualItems.length ? `${wins} winning · ${actualItems.length - wins} non-winning` : 'No realized outcomes');
    set('logReturn', totalReturn == null ? '—' : pct(totalReturn)); tone('logReturn', totalReturn);
    set('logCapitalCaption', actualItems.length ? (
      testRoeMode
        ? `Test mode · ${krw(testInitialCapital)} initial capital`
        : 'Compounded from deployed capital per trade'
    ) : 'Time-weighted from deployed capital');

    const root = $('tradeLogRows'); root.replaceChildren();
    if (!items.length) {
      const empty = documentRef.createElement('div'); empty.className = 'empty-log';
      empty.textContent = 'Open and close a managed hedge to create the first trading log.';
      root.append(empty); return;
    }
    const reasonLabels = {manual: 'Manual close', close: 'Target reached', stop_loss: 'Stop loss', liquidation_risk: 'Binance liquidation risk'};
    const toneElement = (element, value) => {
      if (Number(value) > 0) element.classList.add('positive');
      if (Number(value) < 0) element.classList.add('negative');
    };
    const makeSummaryCell = (className, label) => {
      const cell = documentRef.createElement('div'); cell.className = `trade-summary-cell ${className}`;
      const mobileLabel = documentRef.createElement('span'); mobileLabel.className = 'trade-cell-label'; mobileLabel.textContent = label;
      cell.append(mobileLabel);
      return cell;
    };
    const addBadge = (container, textValue, className = '') => {
      const badge = documentRef.createElement('span'); badge.className = `trade-badge ${className}`.trim(); badge.textContent = textValue;
      container.append(badge);
    };
    const makeDetailSection = (titleText, rows, noteText = null) => {
      const section = documentRef.createElement('section'); section.className = 'trade-detail-section';
      const title = documentRef.createElement('h3'); title.textContent = titleText; section.append(title);
      rows.forEach(item => {
        const line = documentRef.createElement('div'); line.className = 'trade-detail-line';
        const label = documentRef.createElement('span'); label.textContent = item.label;
        const value = documentRef.createElement('strong'); value.textContent = item.value;
        if (item.tone != null) toneElement(value, item.tone);
        line.append(label, value); section.append(line);
      });
      if (noteText) {
        const note = documentRef.createElement('p'); note.className = 'trade-detail-note'; note.textContent = noteText; section.append(note);
      }
      return section;
    };
    items.forEach((item, index) => {
      const hasActual = item.pnl_source === 'constant_fx_balance' && item.actual_pnl_krw != null && item.roe_pct != null;
      const hasLegacyActual = item.pnl_source === 'account_balance' && item.actual_pnl_krw != null && item.roe_pct != null;
      const isTestRoe = hasActual && item.roe_mode === 'initial_capital_test';
      const resultPnl = hasActual || hasLegacyActual ? item.actual_pnl_krw : item.net_pnl_krw;
      const resultRoe = hasActual || hasLegacyActual ? item.roe_pct : item.return_pct;
      const kimpDelta = Number(item.exit_kimp_pct) - Number(item.entry_kimp_pct);
      const closed = new Date(item.closed_at);

      const entry = documentRef.createElement('details'); entry.className = 'trade-log-entry';
      entry.id = `trade-log-${index}`;
      const summary = documentRef.createElement('summary'); summary.className = 'trade-log-row';

      const tradeCell = makeSummaryCell('trade-summary-trade', 'Trade');
      const identity = documentRef.createElement('div'); identity.className = 'trade-identity';
      const symbol = documentRef.createElement('strong'); symbol.textContent = item.symbol;
      const reason = documentRef.createElement('span'); reason.textContent = reasonLabels[item.close_reason] || item.close_reason;
      identity.append(symbol, reason); tradeCell.append(identity);
      const badges = documentRef.createElement('div'); badges.className = 'trade-badges';
      addBadge(badges, String(item.mode).toUpperCase(), `trade-mode ${item.mode}`);
      addBadge(badges, item.residual_size > 0 ? 'PARTIAL' : 'FULL CLOSE', 'trade-state');
      addBadge(badges, hasActual ? 'FIXED FX' : hasLegacyActual ? 'LEGACY · FX INCLUDED' : 'MODEL', hasActual ? 'fixed-fx' : hasLegacyActual ? 'legacy' : 'model');
      if (isTestRoe) addBadge(badges, 'TEST ROE', 'trade-state');
      tradeCell.append(badges);
      const timestamp = documentRef.createElement('time'); timestamp.className = 'trade-time'; timestamp.dateTime = item.closed_at;
      timestamp.textContent = `${closed.toLocaleDateString(undefined, {month: 'short', day: 'numeric', year: 'numeric'})} · ${closed.toLocaleTimeString(undefined, {hour: 'numeric', minute: '2-digit'})}`;
      tradeCell.append(timestamp);

      const resultCell = makeSummaryCell('trade-summary-result', 'Strategy result');
      const resultValue = documentRef.createElement('strong'); resultValue.className = 'trade-result-value'; resultValue.textContent = krw(resultPnl); toneElement(resultValue, resultPnl);
      const roe = documentRef.createElement('span'); roe.className = 'trade-result-roe'; roe.textContent = `ROE ${pct(resultRoe)}`; toneElement(roe, resultRoe);
      resultCell.append(resultValue, roe);

      const kimpCell = makeSummaryCell('trade-summary-kimp', 'KIMP move');
      const kimpPath = documentRef.createElement('div'); kimpPath.className = 'trade-kimp-path';
      const kimpEntry = documentRef.createElement('span'); kimpEntry.textContent = pct(item.entry_kimp_pct);
      const kimpArrow = documentRef.createElement('i'); kimpArrow.className = 'trade-kimp-arrow';
      const kimpExit = documentRef.createElement('span'); kimpExit.textContent = pct(item.exit_kimp_pct);
      kimpPath.append(kimpEntry, kimpArrow, kimpExit);
      const kimpChange = documentRef.createElement('span'); kimpChange.className = 'trade-kimp-change'; kimpChange.textContent = pctPoint(kimpDelta); toneElement(kimpChange, kimpDelta);
      kimpCell.append(kimpPath, kimpChange);

      const sizeCell = makeSummaryCell('trade-summary-size', 'Size');
      const size = documentRef.createElement('strong'); size.className = 'trade-size-value'; size.textContent = compact(item.size);
      const sizeMeta = documentRef.createElement('span'); sizeMeta.className = 'trade-size-meta'; sizeMeta.textContent = `${item.symbol} · ${item.leverage}×`;
      sizeCell.append(size, sizeMeta);

      const toggleCell = makeSummaryCell('trade-summary-toggle', 'Details');
      const toggle = documentRef.createElement('span'); toggle.className = 'trade-detail-toggle';
      const viewText = documentRef.createElement('span'); viewText.className = 'trade-detail-view'; viewText.textContent = 'View';
      const hideText = documentRef.createElement('span'); hideText.className = 'trade-detail-hide'; hideText.textContent = 'Hide';
      const toggleIcon = documentRef.createElement('i'); toggle.append(viewText, hideText, toggleIcon); toggleCell.append(toggle);
      summary.append(tradeCell, resultCell, kimpCell, sizeCell, toggleCell);

      const detailGrid = documentRef.createElement('div'); detailGrid.className = 'trade-detail-grid';
      detailGrid.append(makeDetailSection('Execution', [
        {label: 'Bithumb', value: `${compact(item.entry_bithumb_krw, 2)} → ${compact(item.exit_bithumb_krw, 2)} KRW`},
        {label: 'Binance', value: `${compact(item.entry_binance_usdt)} → ${compact(item.exit_binance_usdt)} USDT`},
        {label: 'USD/KRW', value: `${compact(item.entry_usd_krw, 2)} → ${compact(item.exit_usd_krw, 2)}`},
        {label: 'KIMP', value: `${pct(item.entry_kimp_pct)} → ${pct(item.exit_kimp_pct)}`},
      ], item.entry_estimated ? 'Entry price uses the market snapshot because an exchange fill price was unavailable.' : 'Prices are taken from exchange fills.'));

      const actualRows = hasActual ? [
        {label: 'Strategy', value: krw(item.actual_pnl_krw), tone: item.actual_pnl_krw},
        {label: 'FX revaluation', value: krw(item.actual_fx_pnl_krw), tone: item.actual_fx_pnl_krw},
        {label: 'Account change', value: krw(item.account_pnl_krw), tone: item.account_pnl_krw},
        {label: 'Deployed capital', value: krw(item.deployed_capital_krw)},
        ...(isTestRoe ? [{label: 'Test ROE basis', value: krw(item.roe_capital_krw)}] : []),
      ] : hasLegacyActual ? [
        {label: 'Account change', value: krw(item.actual_pnl_krw), tone: item.actual_pnl_krw},
        {label: 'Starting equity', value: krw(item.balance_before_total_krw)},
        {label: 'Ending equity', value: krw(item.balance_after_total_krw)},
        {label: 'Legacy ROE', value: pct(item.roe_pct), tone: item.roe_pct},
      ] : [
        {label: 'Estimated net', value: krw(item.net_pnl_krw), tone: item.net_pnl_krw},
        {label: 'Estimated fees', value: krw(item.estimated_fees_krw)},
        {label: 'Trade capital', value: krw(item.capital_krw)},
        {label: 'Estimated return', value: pct(item.return_pct), tone: item.return_pct},
      ];
      detailGrid.append(makeDetailSection(
        hasActual ? 'Actual attribution' : hasLegacyActual ? 'Legacy outcome' : 'Estimated outcome',
        actualRows,
        hasActual ? (
          isTestRoe
            ? 'Strategy profit fixes USD/KRW at entry; ROE uses the configured test initial capital.'
            : 'Strategy profit fixes USD/KRW at entry; FX revaluation remains separate.'
        ) : hasLegacyActual ? 'Closing-FX account result retained for history and excluded from constant-FX performance.' : 'Actual account snapshots were unavailable for this trade.',
      ));
      detailGrid.append(makeDetailSection('Model attribution', [
        {label: 'Spot', value: krw(item.spot_pnl_krw), tone: item.spot_pnl_krw},
        {label: 'Short', value: krw(item.futures_pnl_krw), tone: item.futures_pnl_krw},
        {label: 'Gross', value: krw(item.gross_pnl_krw), tone: item.gross_pnl_krw},
        {label: 'Fees', value: krw(item.estimated_fees_krw)},
        {label: 'Net', value: krw(item.net_pnl_krw), tone: item.net_pnl_krw},
      ], 'Model values explain the trading legs and remain secondary to balance-backed strategy profit.'));

      entry.append(summary, detailGrid); root.append(entry);
    });
  }

  const SVG_NS = 'http://www.w3.org/2000/svg';
  function svgNode(name, attributes = {}, textContent = null) {
    const node = documentRef.createElementNS(SVG_NS, name);
    Object.entries(attributes).forEach(([key, value]) => node.setAttribute(key, String(value)));
    if (textContent != null) node.textContent = textContent;
    return node;
  }

  function configurePerformanceControls(points) {
    const start = $('performanceStart'); const end = $('performanceEnd'); const granularity = $('performanceGranularity');
    const dates = points.slice(1).map(point => localDateKey(point.timestamp)).filter(Boolean);
    const hasData = dates.length > 0;
    [start, end, granularity].forEach(control => { control.disabled = !hasData; });
    if (!hasData) { start.value = ''; end.value = ''; set('performanceRangeCaption', 'No balance-backed trades are available for charting.'); return; }
    const earliest = dates[0]; const latest = dates[dates.length - 1];
    start.min = earliest; start.max = latest; end.min = earliest; end.max = latest;
    if (!start.value || start.value < earliest || start.value > latest) start.value = earliest;
    if (!end.value || end.value < earliest || end.value > latest) end.value = latest;
  }

  function inputDateLabel(value) {
    if (!value) return '—';
    const [year, month, day] = value.split('-').map(Number);
    return new Date(year, month - 1, day).toLocaleDateString(undefined, {year: 'numeric', month: 'short', day: 'numeric'});
  }

  function renderPerformanceCharts() {
    if (!performanceReport) return;
    const granularity = $('performanceGranularity').value; const start = $('performanceStart').value; const end = $('performanceEnd').value;
    const invalidRange = Boolean(start && end && start > end);
    const result = invalidRange ? {series: [], tradeCount: 0, periodCount: 0} : buildPerformanceChartSeries(performanceReport.series || [], granularity, start, end, performanceReport.roe?.mode);
    const intervalLabels = {day: 'day', week: 'week (Monday start)', month: 'month'};
    const testRoeMode = performanceReport.roe?.mode === 'initial_capital_test';
    set('performanceRoeChartSubtitle', `${testRoeMode ? 'Initial-capital' : 'Time-weighted'} return by ${intervalLabels[granularity]}; selected range rebased to zero`);
    set('performanceProfitChartSubtitle', `Actual KRW profit by ${intervalLabels[granularity]}; selected range rebased to zero`);
    const emptyMessage = invalidRange ? 'The start date must not be after the end date.' : 'No balance-backed trades in the selected range.';
    renderLineChart('performanceRoeChart', result.series, 'cumulative_roe_pct', 'benchmark_cumulative_roe_pct', value => pct(value), (value, step) => {
      const digits = Math.abs(step) >= 1 ? 1 : Math.min(Math.max(Math.ceil(-Math.log10(Math.abs(step))), 1), 6);
      return `${fmt(value, digits)}%`;
    }, 'Cumulative ROE', emptyMessage);
    renderLineChart('performanceProfitChart', result.series, 'cumulative_profit_krw', 'benchmark_cumulative_profit_krw', value => krw(value), value => {
      const absolute = Math.abs(Number(value));
      if (absolute >= 1_000_000) return `${Number(value) < 0 ? '−' : ''}₩${fmt(absolute / 1_000_000, 1)}M`;
      if (absolute >= 1_000) return `${Number(value) < 0 ? '−' : ''}₩${fmt(absolute / 1_000, 0)}K`;
      return krw(value);
    }, 'Cumulative profit', emptyMessage);
    if (invalidRange) { set('performanceRangeCaption', emptyMessage); return; }
    if (!result.periodCount) { set('performanceRangeCaption', emptyMessage); return; }
    const periodNames = {day: 'day', week: 'week', month: 'month'}; const periodName = periodNames[granularity];
    const rangeLabel = start === end ? inputDateLabel(start) : `${inputDateLabel(start)} – ${inputDateLabel(end)}`;
    set('performanceRangeCaption', `${result.tradeCount} trade${result.tradeCount === 1 ? '' : 's'} · ${result.periodCount} ${periodName}${result.periodCount === 1 ? '' : 's'} · ${rangeLabel} · rebased to zero`);
  }

  function renderLineChart(id, points, primaryKey, benchmarkKey, valueFormatter, axisFormatter, label, emptyMessage = 'No balance-backed trades in the selected range.') {
    const root = $(id); root.replaceChildren();
    if (points.length < 2) {
      root.append(svgNode('text', {x: 320, y: 142, 'text-anchor': 'middle', fill: '#6f7771', 'font-size': 12}, emptyMessage));
      root.setAttribute('aria-label', `No ${label} data yet`);
      return;
    }
    const width = Math.max(Math.round(root.getBoundingClientRect().width), 360); const height = 285;
    root.setAttribute('viewBox', `0 0 ${width} ${height}`);
    const margin = {top: 12, right: 18, bottom: 48, left: 68};
    const plotWidth = width - margin.left - margin.right; const plotHeight = height - margin.top - margin.bottom;
    const x = index => margin.left + index / Math.max(points.length - 1, 1) * plotWidth;
    const values = [0];
    points.forEach(point => {
      [point[primaryKey], point[benchmarkKey]].forEach(value => { if (value != null && Number.isFinite(Number(value))) values.push(Number(value)); });
    });
    const {minimum, maximum, step, ticks} = chartExtent(values);
    const y = value => margin.top + (maximum - value) / (maximum - minimum) * plotHeight;

    ticks.forEach(value => {
      const position = y(value); const isZero = value === 0;
      root.append(svgNode('line', {x1: margin.left, x2: width - margin.right, y1: position, y2: position, stroke: isZero ? '#6f7771' : 'rgba(23,32,29,.13)', 'stroke-width': isZero ? 1.2 : 1}));
      root.append(svgNode('text', {x: margin.left - 9, y: position + 4, 'text-anchor': 'end', fill: '#6f7771', 'font-size': 10}, axisFormatter(value, step)));
    });
    const maxTickCount = width >= 620 ? 5 : 3;
    const tickIndexes = points.length <= maxTickCount ? points.map((_, index) => index) : Array.from(new Set(Array.from({length: maxTickCount}, (_, index) => Math.round(index * (points.length - 1) / (maxTickCount - 1)))));
    tickIndexes.forEach(index => {
      const position = x(index); const point = points[index]; const date = new Date(point.timestamp);
      root.append(svgNode('line', {x1: position, x2: position, y1: height - margin.bottom, y2: height - margin.bottom + 5, stroke: '#6f7771', 'stroke-width': 1}));
      const text = svgNode('text', {x: position, y: height - 22, 'text-anchor': index === 0 ? 'start' : index === points.length - 1 ? 'end' : 'middle', fill: '#6f7771', 'font-size': 10});
      text.append(svgNode('tspan', {x: position}, index === 0 ? 'Start' : point.axis_label || date.toLocaleDateString(undefined, {month: 'short', day: 'numeric'})));
      if (index > 0 && point.axis_sublabel) text.append(svgNode('tspan', {x: position, dy: 12}, point.axis_sublabel));
      root.append(text);
    });

    function drawSeries(key, name, color, dashed, openPoints) {
      const chartPoints = points.map((point, index) => ({point, index, value: point[key]})).filter(item => item.value != null && Number.isFinite(Number(item.value)));
      if (chartPoints.length < 2) return;
      const path = chartPoints.map((item, pathIndex) => `${pathIndex ? 'L' : 'M'} ${x(item.index).toFixed(2)} ${y(Number(item.value)).toFixed(2)}`).join(' ');
      const attributes = {d: path, fill: 'none', stroke: color, 'stroke-width': 2.2, 'stroke-linejoin': 'round', 'stroke-linecap': 'round'};
      if (dashed) attributes['stroke-dasharray'] = '6 5';
      root.append(svgNode('path', attributes));
      chartPoints.forEach(item => {
        const circle = svgNode('circle', {cx: x(item.index), cy: y(Number(item.value)), r: 3.2, fill: openPoints ? '#f2f0e9' : color, stroke: color, 'stroke-width': 1.5});
        circle.append(svgNode('title', {}, `${name} · ${item.point.period_label || new Date(item.point.timestamp).toLocaleString()} · ${valueFormatter(item.value)}`));
        root.append(circle);
      });
    }
    drawSeries(primaryKey, 'Strategy', '#c55b37', false, false);
    drawSeries(benchmarkKey, 'S&P 500', '#17201d', true, true);
    const latest = points[points.length - 1];
    root.setAttribute('aria-label', `${label}: strategy ${valueFormatter(latest[primaryKey])}${latest[benchmarkKey] == null ? '; S&P 500 unavailable' : `; S&P 500 ${valueFormatter(latest[benchmarkKey])}`}`);
  }

  function renderPerformance(report) {
    const summary = report.summary; const points = report.series || []; const benchmark = report.benchmark || {}; const roe = report.roe || {};
    const testRoeMode = roe.mode === 'initial_capital_test';
    const initialCapital = Number(roe.initial_capital_krw);
    set('performanceProfit', krw(summary.total_profit_krw)); tone('performanceProfit', summary.total_profit_krw);
    set('performanceProfitCaption', summary.actual_trade_count ? `${summary.actual_trade_count} constant-FX interval${summary.actual_trade_count === 1 ? '' : 's'} · ${summary.excluded_trade_count} excluded` : 'No constant-FX trades yet');
    set('performanceRoe', summary.overall_roe_pct == null ? '—' : pct(summary.overall_roe_pct)); tone('performanceRoe', summary.overall_roe_pct);
    set('performanceRoeCaption', testRoeMode ? `Test mode · ${krw(initialCapital)} initial capital` : 'Time-weighted across deployed trade capital');
    set('benchmarkProfit', summary.benchmark_profit_krw == null ? '—' : krw(summary.benchmark_profit_krw)); tone('benchmarkProfit', summary.benchmark_profit_krw);
    set('benchmarkReturnCaption', summary.benchmark_roe_pct == null ? 'Daily benchmark unavailable for the full period' : `${pct(summary.benchmark_roe_pct)} · same ${testRoeMode ? 'initial capital' : 'balance'} and intervals`);
    set('outperformance', summary.outperformance_pct == null ? '—' : pct(summary.outperformance_pct)); tone('outperformance', summary.outperformance_pct);
    set('outperformanceCaption', testRoeMode ? 'Initial-capital ROE minus S&P 500' : 'Strategy ROE minus S&P 500');
    set('performanceDescription', testRoeMode ? `Test-mode ROE uses a fixed ${krw(initialCapital)} initial capital while strategy profit remains balance-backed.` : 'Track constant-FX balance profit and deployed-capital ROE without mixing exchange-rate revaluation into strategy results.');
    set('performanceCapitalHeader', testRoeMode ? 'Test ROE basis' : 'Deployed capital');
    set('performanceCoverage', summary.actual_trade_count ? `${summary.actual_trade_count} included · ${summary.excluded_trade_count} excluded` : 'No data');
    performanceReport = report; configurePerformanceControls(points); renderPerformanceCharts();

    const method = $('performanceMethod'); method.replaceChildren();
    method.append(documentRef.createTextNode(testRoeMode
      ? `Profit converts the Binance balance change at the entry USD/KRW rate, while cumulative ROE divides total strategy profit by the fixed ${krw(initialCapital)} test initial capital. FX revaluation is reported separately. `
      : 'Profit converts the Binance balance change at the entry USD/KRW rate, while ROE uses deployed trade capital. FX revaluation is reported separately. '));
    if (benchmark.source_url) {
      const link = documentRef.createElement('a'); link.href = benchmark.source_url; link.target = '_blank'; link.rel = 'noreferrer'; link.textContent = `${benchmark.source} ${String(benchmark.frequency || 'index close').toLowerCase()}`;
      method.append(link, documentRef.createTextNode(` uses the same ${testRoeMode ? 'initial capital' : 'deployed capital'} and holding interval without currency conversion; dividends and trading costs are excluded.`));
    }
    if (benchmark.error) method.append(documentRef.createTextNode(` Benchmark unavailable: ${benchmark.error}`));

    const rows = $('performanceRows'); rows.replaceChildren();
    const intervals = points.slice(1).reverse();
    if (!intervals.length) {
      const row = documentRef.createElement('tr'); const cell = documentRef.createElement('td'); cell.className = 'empty-log'; cell.colSpan = 6; cell.textContent = 'Complete a live trade with both account snapshots to begin performance tracking.'; row.append(cell); rows.append(row); return;
    }
    intervals.forEach(item => {
      const row = documentRef.createElement('tr');
      const values = [
        new Date(item.timestamp).toLocaleString(),
        item.symbol,
        krw(item.starting_capital_krw),
        krw(item.trade_profit_krw),
        pct(item.trade_roe_pct),
        item.benchmark_period_roe_pct == null ? 'Unavailable' : pct(item.benchmark_period_roe_pct)
      ];
      values.forEach((value, index) => { const cell = documentRef.createElement('td'); cell.textContent = value; if ((index === 3 || index === 4) && Number(index === 3 ? item.trade_profit_krw : item.trade_roe_pct) > 0) cell.classList.add('positive'); if ((index === 3 || index === 4) && Number(index === 3 ? item.trade_profit_krw : item.trade_roe_pct) < 0) cell.classList.add('negative'); row.append(cell); });
      rows.append(row);
    });
  }

  function setPnlView(nextView, snapshot) {
    pnlView = nextView;
    selectedPnlKey = null;
    if (snapshot) renderPnlChart(snapshot);
  }

  return {
    activateView,
    formatKrw: krw,
    populateForm,
    renderPerformance,
    renderPerformanceCharts,
    renderSnapshot: render,
    renderTradeLogs,
    setPnlView,
    toast,
  };
}
