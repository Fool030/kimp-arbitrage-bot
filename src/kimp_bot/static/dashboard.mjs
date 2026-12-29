import {createDashboardApi} from './api.mjs?v=console-v3';
import {createDashboardRenderer} from './render.mjs?v=console-v3';

export function createDashboard({
  api = null,
  documentRef = globalThis.document,
  renderer = null,
  windowRef = globalThis.window,
} = {}) {
  const dashboardApi = api ?? createDashboardApi(windowRef.fetch.bind(windowRef));
  const view = renderer ?? createDashboardRenderer(documentRef, windowRef);
  const $ = id => documentRef.getElementById(id);

  let historyIntervalId = null;
  let intervalId = null;
  let listenersBound = false;
  let performanceInFlight = false;
  let performanceLoaded = false;
  let requestInFlight = false;
  let state = null;
  let reportsStale = false;
  let tradeLogsInFlight = false;
  let tradeLogsLoaded = false;

  function renderSnapshot(next) {
    state = next;
    view.renderSnapshot(next);
    if (next.position?.is_open) reportsStale = true;
    else if (reportsStale && !next.status.trade_in_progress) {
      reportsStale = false;
      loadTradeLogs(true);
      loadPerformance(true);
    }
  }

  async function loadPremiumHistory() {
    try {
      view.renderPremiumHistory(await dashboardApi.getPremiumHistory());
    } catch (error) {
      view.renderPremiumHistory(null, error.message);
    }
    if (state) view.renderSnapshot(state);
  }

  async function loadPerformance(force = false) {
    if (performanceInFlight || (performanceLoaded && !force)) return;
    performanceInFlight = true;
    try {
      view.renderPerformance(await dashboardApi.getPerformance(500));
      performanceLoaded = true;
    } catch (error) {
      view.toast(error.message);
    } finally {
      performanceInFlight = false;
    }
  }

  async function loadTradeLogs(force = false) {
    if (tradeLogsInFlight || (tradeLogsLoaded && !force)) return;
    tradeLogsInFlight = true;
    try {
      const result = await dashboardApi.getTradeLogs(100);
      view.renderTradeLogs(result.trades || []);
      tradeLogsLoaded = true;
    } catch (error) {
      view.toast(error.message);
    } finally {
      tradeLogsInFlight = false;
    }
  }

  async function refresh() {
    if (requestInFlight) return;
    requestInFlight = true;
    try {
      renderSnapshot(await dashboardApi.getState());
    } catch (error) {
      view.toast(error.message);
    } finally {
      requestInFlight = false;
    }
  }

  function showView(name, moveFocus = false) {
    view.activateView(name, moveFocus);
    if (name === 'trades') loadTradeLogs();
    if (name === 'performance') {
      view.renderPerformanceCharts();
      loadPerformance();
    }
  }

  function settingsChanges() {
    return {
      symbol: $('symbol').value.trim().toUpperCase(),
      entry_kimp_below_pct: Number($('entry').value),
      exit_kimp_above_pct: Number($('exit').value),
      max_experiment_krw: Number($('capitalCap').value),
      order_amount_krw: Number($('amount').value),
      leverage: Number($('leverage').value),
      max_slippage_bps: Number($('slippage').value),
      poll_interval_seconds: Number($('interval').value),
      stop_loss_enabled: $('stopEnabled').checked,
      stop_loss_kimp_below_pct: Number($('stopLoss').value),
    };
  }

  function bindListeners() {
    if (listenersBound) return;
    listenersBound = true;

    const viewTabs = Array.from(documentRef.querySelectorAll('[data-view]'));
    viewTabs.forEach((tab, index) => {
      tab.addEventListener('click', () => showView(tab.dataset.view));
      tab.addEventListener('keydown', event => {
        if (!['ArrowLeft', 'ArrowRight', 'ArrowUp', 'ArrowDown', 'Home', 'End'].includes(event.key)) return;
        event.preventDefault();
        let nextIndex = event.key === 'Home'
          ? 0
          : event.key === 'End'
            ? viewTabs.length - 1
            : index + (['ArrowRight', 'ArrowDown'].includes(event.key) ? 1 : -1);
        nextIndex = (nextIndex + viewTabs.length) % viewTabs.length;
        showView(viewTabs[nextIndex].dataset.view, true);
      });
    });

    const root = documentRef.documentElement;
    const labelThemeButton = () => {
      $('themeBtn').textContent = root.dataset.theme === 'light' ? 'Dark mode' : 'Light mode';
    };
    labelThemeButton();
    $('themeBtn').addEventListener('click', () => {
      root.dataset.theme = root.dataset.theme === 'light' ? 'dark' : 'light';
      labelThemeButton();
      try {
        windowRef.localStorage.setItem('theme', root.dataset.theme);
      } catch {
        // Storage can be blocked; the theme still applies until the page is reloaded.
      }
    });

    $('allTradesBtn').addEventListener('click', () => showView('trades', true));
    documentRef.querySelectorAll('[data-pnl-view]').forEach(button => {
      button.addEventListener('click', () => view.setPnlView(button.dataset.pnlView, state));
    });
    ['performanceGranularity', 'performanceStart', 'performanceEnd'].forEach(id => {
      $(id).addEventListener('change', view.renderPerformanceCharts);
    });
    $('capitalCap').addEventListener('input', () => {
      $('amount').max = $('capitalCap').value;
    });

    $('settingsForm').addEventListener('submit', async event => {
      event.preventDefault();
      try {
        renderSnapshot(await dashboardApi.updateSettings(settingsChanges()));
        view.toast('Settings applied');
        await loadPremiumHistory();
      } catch (error) {
        view.toast(error.message);
      }
    });

    $('refreshBtn').addEventListener('click', async () => {
      try {
        renderSnapshot(await dashboardApi.refresh());
        view.toast('Market snapshot refreshed');
      } catch (error) {
        view.toast(error.message);
      }
    });

    $('automationBtn').addEventListener('click', async () => {
      try {
        renderSnapshot(
          await dashboardApi.setAutomation(!state.status.automation_enabled),
        );
      } catch (error) {
        view.toast(error.message);
      }
    });

    $('armBtn').addEventListener('click', async () => {
      try {
        if (state.status.session_armed) {
          renderSnapshot(await dashboardApi.disarmSession());
        } else {
          const phrase = windowRef.prompt(`Type exactly: ${state.risk.arm_phrase}`);
          if (phrase != null) {
            renderSnapshot(await dashboardApi.armSession(phrase));
          }
        }
      } catch (error) {
        view.toast(error.message);
      }
    });

    $('maxArmBtn').addEventListener('click', async () => {
      const phrase = windowRef.prompt(
        'This replaces the capital cap and budget with the current balance-backed maximum. Type exactly: ARM MAX',
      );
      if (phrase == null) return;
      try {
        const next = await dashboardApi.armMaximum(phrase);
        renderSnapshot(next);
        view.populateForm(next.settings, next.risk);
        view.toast(
          `Maximum hedge armed at ${view.formatKrw(next.risk.maximum_hedge_notional_krw)}`,
        );
      } catch (error) {
        view.toast(error.message);
      }
    });

    $('openBtn').addEventListener('click', async () => {
      if (!windowRef.confirm(
        `Open a ${state.status.live_mode ? 'LIVE' : 'SIMULATED'} hedge? Spot cash plus futures margin is capped at ${view.formatKrw(state.risk.max_experiment_krw)}.`,
      )) {
        return;
      }
      try {
        renderSnapshot(await dashboardApi.openTrade());
        view.toast('Hedge opened');
      } catch (error) {
        view.toast(error.message);
      }
    });

    $('closeBtn').addEventListener('click', async () => {
      if (!windowRef.confirm('Close the app-managed hedge on both exchanges?')) return;
      try {
        renderSnapshot(await dashboardApi.closeTrade());
        await Promise.all([loadTradeLogs(true), loadPerformance(true)]);
        view.toast('Hedge closed');
      } catch (error) {
        view.toast(error.message);
      }
    });
  }

  function start() {
    bindListeners();
    refresh();
    loadPremiumHistory();
    loadTradeLogs();
    loadPerformance();
    if (intervalId == null) {
      intervalId = windowRef.setInterval(refresh, 2500);
      historyIntervalId = windowRef.setInterval(loadPremiumHistory, 60_000);
    }
  }

  function stop() {
    if (intervalId == null) return;
    windowRef.clearInterval(intervalId);
    windowRef.clearInterval(historyIntervalId);
    intervalId = null;
  }

  return {
    loadPerformance,
    loadPremiumHistory,
    loadTradeLogs,
    refresh,
    showView,
    start,
    stop,
  };
}

if (typeof document !== 'undefined' && typeof window !== 'undefined') {
  createDashboard().start();
}
