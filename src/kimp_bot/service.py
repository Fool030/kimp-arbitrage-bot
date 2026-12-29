from __future__ import annotations

from collections import deque
from dataclasses import asdict, dataclass, replace
from datetime import date, datetime, timezone
import fcntl
import os
from pathlib import Path
import re
import threading
import time
import warnings
from typing import Any, TextIO

from kimp_bot.config import AppConfig, TradingConfig, _validate
from kimp_bot.core import (
    Action,
    MarketSnapshot,
    Quote,
    StrategyThresholds,
    decide_action,
)
from kimp_bot.execution import ExecutionError, Executor
from kimp_bot.exchanges import (
    BinanceFuturesClient,
    BithumbSpotClient,
    FuturesAccount,
    SpotAccount,
    private_api_keys_configured,
)
from kimp_bot.fx import UsdKrwFxClient
from kimp_bot.liquidation import evaluate_liquidation_risk
from kimp_bot.notifications import NotificationFormatter
from kimp_bot.performance import (
    YahooSp500Client,
    build_performance_report,
    has_actual_trades,
)
from kimp_bot.position_reconciliation import (
    is_usdt_futures_market,
    reconcile_position,
)
from kimp_bot.premium_history import HISTORY_WINDOW, PremiumHistoryStore
from kimp_bot.risk import BinanceLiquidationRisk
from kimp_bot.state import (
    PositionState,
    PositionStore,
    TradeLogStore,
)
from kimp_bot.service_view import ServiceStateSnapshot, calculate_position_pnl
from kimp_bot.settings_update import SettingsUpdater, SettingsUpdateError
from kimp_bot.telegram import NotificationSender, TelegramNotifier
from kimp_bot.trade_workflow import (
    CloseTradeOutcome,
    CloseTradeRequest,
    ManagedTradeWorkflow,
    OpenTradeRequest,
    TradeWorkflowError,
)


TELEGRAM_STATUS_INTERVAL_SECONDS = 60 * 60


class ServiceError(RuntimeError):
    pass


@dataclass(frozen=True)
class _OpenTradeIntent:
    snapshot: MarketSnapshot
    settings: TradingConfig
    capital_cap_krw: float
    maximum_cap_armed: bool
    spot_account: SpotAccount | None
    futures_account: FuturesAccount | None
    min_krw_balance: float
    min_usdt_balance: float
    notifications: tuple[str, ...] = ()


@dataclass(frozen=True)
class _CloseTradeIntent:
    snapshot: MarketSnapshot
    size: float
    position: PositionState
    reason: str
    emergency: bool
    settings: TradingConfig
    roe_initial_capital_krw: float | None
    liquidation_risk: BinanceLiquidationRisk | None
    notifications: tuple[str, ...] = ()


_TradeIntent = _OpenTradeIntent | _CloseTradeIntent


class TradingService:
    def __init__(
        self,
        config: AppConfig,
        *,
        bithumb: BithumbSpotClient | None = None,
        binance: BinanceFuturesClient | None = None,
        fx: UsdKrwFxClient | None = None,
        store: PositionStore | None = None,
        trade_log_store: TradeLogStore | None = None,
        config_path: str | Path | None = None,
        private_api_enabled: bool | None = None,
        notifier: NotificationSender | None = None,
        benchmark: YahooSp500Client | None = None,
    ) -> None:
        self.config = _validate(config)
        self.settings = self.config.trading
        self.bithumb = bithumb or BithumbSpotClient()
        self.binance = binance or BinanceFuturesClient()
        self.fx = fx or UsdKrwFxClient()
        self.store = store or PositionStore()
        self.trade_log_store = trade_log_store or TradeLogStore(
            self.store.path.with_name("trading_logs.json")
        )
        self.premium_history = PremiumHistoryStore(
            self.store.path.with_name("premium_history.jsonl")
        )
        self.trade_workflow = ManagedTradeWorkflow(
            bithumb=self.bithumb,
            binance=self.binance,
            position_store=self.store,
            trade_log_store=self.trade_log_store,
        )
        self.settings_updater = SettingsUpdater(config_path)
        self.executor = Executor(self.bithumb, self.binance, config.trading.live_trading)
        self.notifier = notifier or TelegramNotifier(
            self.config.telegram.bot_token,
            self.config.telegram.chat_id,
        )
        self.notifications = NotificationFormatter()
        self.benchmark = benchmark or YahooSp500Client()
        keys = private_api_keys_configured()
        self.private_api_enabled = (
            all(keys.values()) if private_api_enabled is None else private_api_enabled
        )
        self.keys_configured = keys

        self._lock = threading.RLock()
        self._poll_lock = threading.RLock()
        self._settings_lock = threading.RLock()
        self._lifecycle_lock = threading.Lock()
        self._instance_lock_guard = threading.RLock()
        self._notification_lock = threading.Lock()
        self._instance_lock_file: TextIO | None = None
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._market: MarketSnapshot | None = None
        self._spot_account: SpotAccount | None = None
        self._futures_account: FuturesAccount | None = None
        self._position = self.store.load() or PositionState(symbol=self.settings.symbol)
        if self._position.symbol != self.settings.symbol:
            self._position = PositionState(symbol=self.settings.symbol)
        self._automation_enabled = self.settings.auto_trade
        self._last_hourly_notification_at = time.monotonic() if self._automation_enabled else None
        self._session_armed = False
        self._maximum_cap_armed = False
        self._maximum_hedge_notional_krw: float | None = None
        self._maximum_cap_limiting_venue: str | None = None
        self._trade_in_progress = False
        self._settings_update_in_progress = False
        self._last_update: str | None = None
        self._last_action = Action.HOLD
        self._errors: dict[str, str] = {}
        self._liquidation_risk: BinanceLiquidationRisk | None = None
        self._liquidation_risk_level = "safe"
        self._activity: deque[dict[str, str]] = deque(maxlen=40)
        self._daily_entry_date = date.today()
        self._daily_entries = 0
        self._add_activity(
            "System",
            f"Safety envelope loaded — configured cap "
            f"{self.config.risk.max_experiment_krw:,.0f} KRW",
        )

    def start(self) -> None:
        with self._lifecycle_lock:
            with self._lock:
                if self._thread and self._thread.is_alive():
                    return
            acquired_here = self._acquire_instance_lock()
            try:
                notifications: list[str] = []
                with self._lock:
                    self._stop_event.clear()
                    self._thread = threading.Thread(
                        target=self._run,
                        name="kimp-market-poller",
                        daemon=True,
                    )
                    self._thread.start()
                    notifications.append(
                        self.notifications.service_event(
                            event="시작",
                            live_trading=self.config.trading.live_trading,
                            automation_enabled=self._automation_enabled,
                            symbol=self.settings.symbol,
                            max_experiment_krw=(self.config.risk.max_experiment_krw),
                        )
                    )
                    if self._automation_enabled:
                        self._last_hourly_notification_at = time.monotonic()
                        notifications.append(
                            self.notifications.automation(
                                enabled=True,
                                reason=("설정에 따라 서비스 시작 시 활성화"),
                                live_trading=(self.config.trading.live_trading),
                                settings=self.settings,
                                market=self._market,
                            )
                        )
            except Exception:
                if acquired_here:
                    self._release_instance_lock()
                raise
        self._send_notifications(notifications)

    def stop(self) -> None:
        with self._lifecycle_lock:
            with self._lock:
                thread = self._thread
                was_running = bool(thread and thread.is_alive())
                self._stop_event.set()
            if thread and thread.is_alive():
                thread.join(timeout=5)
            if was_running:
                with self._lock:
                    notification = self.notifications.service_event(
                        event="종료",
                        live_trading=self.config.trading.live_trading,
                        automation_enabled=self._automation_enabled,
                        symbol=self.settings.symbol,
                        max_experiment_krw=(self.config.risk.max_experiment_krw),
                    )
                self._notify(notification)
            if not thread or not thread.is_alive():
                self._release_instance_lock()

    def _run(self) -> None:
        while not self._stop_event.is_set():
            started = time.monotonic()
            try:
                self.run_cycle()
            except Exception as exc:
                with self._lock:
                    already_reported = self._safe_error(exc) in self._errors.values()
                if not already_reported:
                    self._record_error("system", exc)
            elapsed = time.monotonic() - started
            delay = max(self.settings.poll_interval_seconds - elapsed, 0.2)
            self._stop_event.wait(delay)

    def run_cycle(self) -> MarketSnapshot:
        """Refresh state, evaluate the strategy, and allow configured order execution."""

        return self._poll_once_with_lock(allow_orders=True)

    def refresh_once(self) -> MarketSnapshot:
        """Refresh state and strategy signals without placing orders."""

        return self._poll_once_with_lock(allow_orders=False)

    def poll_once(self, *, evaluate: bool = True) -> MarketSnapshot:
        """Deprecated compatibility wrapper; use run_cycle or refresh_once."""

        warnings.warn(
            "poll_once() is deprecated; use run_cycle() or refresh_once()",
            DeprecationWarning,
            stacklevel=2,
        )
        return self.run_cycle() if evaluate else self.refresh_once()

    def _poll_once_with_lock(self, *, allow_orders: bool) -> MarketSnapshot:
        with self._poll_lock:
            temporary_instance_lock = self._acquire_instance_lock()
            try:
                return self._poll_once(allow_orders=allow_orders)
            finally:
                if temporary_instance_lock:
                    self._release_instance_lock()

    def _poll_once(self, *, allow_orders: bool) -> MarketSnapshot:
        symbol = self.settings.symbol
        try:
            binance_quote = self.binance.fetch_quote(symbol)
            self._clear_error("binance_market")
        except Exception as exc:
            self._record_error("binance_market", exc)
            raise
        try:
            bithumb_quote = self.bithumb.fetch_quote(symbol)
            self._clear_error("bithumb_market")
        except Exception as exc:
            self._record_error("bithumb_market", exc)
            raise

        try:
            fx_rate = self.fx.fetch_usd_krw()
            usd_krw_quote = Quote(bid=fx_rate.rate, ask=fx_rate.rate, last=fx_rate.rate)
            self._clear_error("fx")
        except Exception as exc:
            self._record_error("fx", exc)
            raise

        usdt_krw_quote = None
        try:
            usdt_krw_quote = self.bithumb.fetch_usdt_krw_quote()
            self._clear_error("stablecoin_market")
        except Exception as exc:
            self._record_error("stablecoin_market", exc)

        snapshot = MarketSnapshot.now(
            symbol,
            binance_quote,
            bithumb_quote,
            usd_krw_quote,
            usdt_krw=usdt_krw_quote,
            fx_source=fx_rate.source,
            fx_as_of=fx_rate.as_of,
            fx_is_fallback=fx_rate.is_fallback,
        )
        with self._lock:
            self._market = snapshot
            self._last_update = snapshot.timestamp.isoformat()
        try:
            self.premium_history.record(snapshot)
            self._clear_error("premium_history")
        except Exception as exc:
            self._record_error("premium_history", exc)

        accounts_refreshed = True
        pending_notifications: list[str] = []
        if self.private_api_enabled:
            self._clear_error("accounts")
            accounts_refreshed, account_notifications = self._refresh_accounts(symbol)
            pending_notifications.extend(account_notifications)
        else:
            self._record_error("accounts", "Private API keys are not configured")

        trade_intent: _TradeIntent | None = None
        risk_notifications: list[str] = []
        with self._lock:
            if self._trade_in_progress:
                self._last_action = Action.HOLD
            else:
                if accounts_refreshed:
                    pending_notifications.extend(self._reconcile_external_position(snapshot))
                risk_blocks_strategy, risk_intent, risk_notifications = (
                    self._apply_liquidation_policy_locked(
                        snapshot,
                        allow_orders=allow_orders,
                    )
                )
                trade_intent = risk_intent
                if accounts_refreshed and not risk_blocks_strategy and trade_intent is None:
                    strategy_outcome = self._evaluate_strategy(
                        snapshot,
                        allow_orders=allow_orders,
                    )
                    if isinstance(strategy_outcome, tuple):
                        trade_intent, strategy_notifications = strategy_outcome
                        pending_notifications.extend(strategy_notifications)
                else:
                    self._last_action = Action.HOLD

        emergency_trade = isinstance(trade_intent, _CloseTradeIntent) and trade_intent.emergency
        if trade_intent is not None and not emergency_trade:
            self._send_notifications(risk_notifications)
            self._send_notifications(trade_intent.notifications)
        else:
            pending_notifications.extend(risk_notifications)
            if trade_intent is not None:
                pending_notifications.extend(trade_intent.notifications)
        try:
            if trade_intent is not None:
                self._execute_trade(trade_intent)
        except Exception:
            if not emergency_trade:
                raise
        finally:
            self._send_notifications(pending_notifications)

        with self._lock:
            self._clear_error("system")
            hourly_notification = self._take_hourly_notification_locked(snapshot)
        if hourly_notification is not None:
            self._notify(hourly_notification)
        return snapshot

    def _refresh_accounts(self, symbol: str) -> tuple[bool, list[str]]:
        spot = None
        spot_error: Exception | None = None
        try:
            spot = self.bithumb.fetch_account(symbol)
        except Exception as exc:
            spot_error = exc

        futures = None
        futures_error: Exception | None = None
        try:
            futures = self.binance.fetch_account(symbol)
        except Exception as exc:
            futures_error = exc

        notifications: list[str] = []
        with self._lock:
            self._spot_account = spot
            self._futures_account = futures
            if spot_error is None:
                self._clear_error("bithumb_account")
            else:
                notification = self._record_error_locked("bithumb_account", spot_error)
                if notification is not None:
                    notifications.append(notification)
            if futures_error is None:
                self._clear_error("binance_account")
            else:
                notification = self._record_error_locked("binance_account", futures_error)
                if notification is not None:
                    notifications.append(notification)
        return spot is not None and futures is not None, notifications

    def _acquire_instance_lock(self) -> bool:
        with self._instance_lock_guard:
            if self._instance_lock_file is not None:
                return False
            lock_path = self.store.path.with_suffix(f"{self.store.path.suffix}.lock")
            lock_path.parent.mkdir(parents=True, exist_ok=True)
            lock_file = lock_path.open("a+", encoding="utf-8")
            try:
                fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                lock_file.close()
                raise ServiceError(
                    "Another KIMP bot instance is already using this position store"
                ) from exc
            lock_file.seek(0)
            lock_file.truncate()
            lock_file.write(str(os.getpid()))
            lock_file.flush()
            self._instance_lock_file = lock_file
            return True

    def _release_instance_lock(self) -> None:
        with self._instance_lock_guard:
            lock_file = self._instance_lock_file
            if lock_file is None:
                return
            self._instance_lock_file = None
            try:
                fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)
            finally:
                lock_file.close()

    def _reconcile_external_position(self, snapshot: MarketSnapshot) -> list[str]:
        decision = reconcile_position(
            current=self._position,
            spot_account=self._spot_account,
            futures_account=self._futures_account,
            snapshot=snapshot,
        )
        self._position = decision.position
        notifications: list[str] = []
        if decision.activity is not None:
            self._add_activity(*decision.activity)
        if decision.external_notice is not None:
            notice = decision.external_notice
            notifications.append(
                self.notifications.external_position(
                    symbol=snapshot.symbol,
                    detail=notice.detail,
                    spot_size=notice.spot_size,
                    short_size=notice.short_size,
                )
            )
        if decision.automation_pause_reason is not None:
            automation_notification = self._set_automation_state_locked(
                False,
                decision.automation_pause_reason,
            )
            if automation_notification is not None:
                notifications.append(automation_notification)
        if decision.position_sync_error is not None:
            error_notification = self._record_error_locked(
                "position_sync",
                decision.position_sync_error,
            )
            if error_notification is not None:
                notifications.append(error_notification)
        elif decision.clear_position_sync_error:
            self._clear_error("position_sync")
        return notifications

    def _apply_liquidation_policy_locked(
        self,
        snapshot: MarketSnapshot,
        *,
        allow_orders: bool,
    ) -> tuple[bool, _CloseTradeIntent | None, list[str]]:
        decision = evaluate_liquidation_risk(
            account=self._futures_account,
            managed_position=self._position,
            snapshot=snapshot,
            limits=self.config.risk,
            previous_level=self._liquidation_risk_level,
            expected_usdt_market=is_usdt_futures_market(
                self._futures_account,
                snapshot.symbol,
            ),
            live_trading=self.config.trading.live_trading,
            allow_orders=allow_orders,
        )
        self._liquidation_risk = decision.risk
        self._liquidation_risk_level = decision.level
        notifications: list[str] = []
        if decision.level == "safe":
            self._clear_error("liquidation_risk")
        if decision.activity is not None:
            self._add_activity(*decision.activity)
        if decision.notification_action is not None and decision.risk is not None:
            notifications.append(
                self.notifications.liquidation_risk(
                    symbol=self.settings.symbol,
                    risk=decision.risk,
                    action=decision.notification_action,
                )
            )
        if not decision.force_close:
            return decision.blocks_strategy, None, notifications

        if decision.pause_automation and self._automation_enabled:
            self._automation_enabled = False
            self._last_hourly_notification_at = None
            self._add_activity("Automation", "Paused by Binance liquidation risk")
        self._session_armed = False
        self._maximum_cap_armed = False
        self._maximum_hedge_notional_krw = None
        self._maximum_cap_limiting_venue = None
        try:
            intent = self._prepare_close_locked(
                reason="liquidation_risk",
                emergency=True,
            )
        except Exception as exc:
            error_notification = self._record_error_locked("liquidation_risk", exc)
            if error_notification is not None:
                notifications.append(error_notification)
            intent = None
        return True, intent, notifications

    def _thresholds(self) -> StrategyThresholds:
        return StrategyThresholds(
            entry_kimp_below_pct=self.settings.entry_kimp_below_pct,
            exit_kimp_above_pct=self.settings.exit_kimp_above_pct,
            stop_loss_kimp_below_pct=self.settings.stop_loss_kimp_below_pct,
            stop_loss_enabled=self.settings.stop_loss_enabled,
        )

    def _evaluate_strategy(
        self,
        snapshot: MarketSnapshot,
        *,
        allow_orders: bool,
    ) -> tuple[_TradeIntent | None, list[str]]:
        notifications: list[str] = []
        has_position = self._position.is_open
        self._last_action = decide_action(
            entry_kimp_pct=snapshot.entry_kimp_pct,
            exit_kimp_pct=snapshot.exit_kimp_pct,
            has_open_position=has_position,
            thresholds=self._thresholds(),
        )
        fx_block_reason = snapshot.fx_block_reason
        if fx_block_reason is None or not self._automation_enabled:
            self._clear_error("fx_guard")
        if not allow_orders:
            return None, notifications
        if (
            not self._automation_enabled
            or self._trade_in_progress
            or self._settings_update_in_progress
        ):
            return None, notifications
        if self.config.trading.live_trading and not self._session_armed:
            return None, notifications
        if self._position.source == "external":
            return None, notifications
        if fx_block_reason is not None:
            notification = self._record_error_locked(
                "fx_guard", f"Automatic trades paused: {fx_block_reason}"
            )
            if notification is not None:
                notifications.append(notification)
            return None, notifications
        if self._last_action is Action.OPEN:
            if self._roll_daily_counter() >= self.config.risk.max_daily_entries:
                notification = self._record_error_locked("risk", "Daily entry limit reached")
                if notification is not None:
                    notifications.append(notification)
                return None, notifications
            return self._prepare_open_locked(), notifications
        elif self._last_action in {Action.CLOSE, Action.STOP_LOSS} and self._position.managed:
            return (
                self._prepare_close_locked(reason=self._last_action.value),
                notifications,
            )
        return None, notifications

    def arm_session(self, phrase: str) -> None:
        with self._settings_lock:
            with self._lock:
                if not self.config.trading.live_trading:
                    raise ServiceError(
                        "Live mode is disabled. Enable it in both settings.yaml and .env, "
                        "then restart."
                    )
                if self._trade_in_progress:
                    raise ServiceError("Another trade is already in progress")
                arm_phrase = self._arm_phrase()
                if phrase != arm_phrase:
                    raise ServiceError(f'Type exactly "{arm_phrase}" to arm this session')
                self._session_armed = True
                self._maximum_cap_armed = False
                self._maximum_hedge_notional_krw = None
                self._maximum_cap_limiting_venue = None
                self._add_activity(
                    "Live session",
                    "Order placement armed for this process only",
                )
                notification = self.notifications.session_armed(self.config.risk.max_experiment_krw)
        self._notify(notification)

    def arm_max_session(self, phrase: str) -> None:
        with self._settings_lock, self._poll_lock:
            with self._lock:
                if not self.config.trading.live_trading:
                    raise ServiceError(
                        "Live mode is disabled. Enable it in both settings.yaml and .env, "
                        "then restart."
                    )
                if phrase != "ARM MAX":
                    raise ServiceError('Type exactly "ARM MAX" to arm the maximum capital')
                if self._session_armed:
                    raise ServiceError("Disarm the live session before arming maximum capital")
                if self._trade_in_progress:
                    raise ServiceError("Another trade is already in progress")
                if self._position.is_open:
                    raise ServiceError(
                        "Maximum capital can only be armed while the account is flat"
                    )
                if not self._market or not self._spot_account or not self._futures_account:
                    raise ServiceError("Current market data and both account balances are required")
                if self._spot_account.krw_free < self.config.risk.min_krw_balance:
                    raise ServiceError(
                        f"Bithumb free balance is below the required "
                        f"{self.config.risk.min_krw_balance:,.0f} KRW"
                    )
                if self._futures_account.usdt_free < self.config.risk.min_usdt_balance:
                    raise ServiceError(
                        f"Binance free balance is below the required "
                        f"{self.config.risk.min_usdt_balance:,.2f} USDT"
                    )
                snapshot = self._market
                settings = self.settings
                spot_account = self._spot_account
                futures_account = self._futures_account
                min_krw_balance = self.config.risk.min_krw_balance
                min_usdt_balance = self.config.risk.min_usdt_balance

            plan = self.executor.plan_max_open(
                snapshot,
                settings,
                spot_account,
                futures_account,
            )
            try:
                self.trade_workflow.validate_open_balances(
                    plan,
                    snapshot,
                    settings=settings,
                    spot_account=spot_account,
                    futures_account=futures_account,
                    min_krw_balance=min_krw_balance,
                    min_usdt_balance=min_usdt_balance,
                )
            except TradeWorkflowError as exc:
                raise ServiceError(str(exc)) from exc
            maximum_cap = plan.requested_krw
            self.update_settings(
                {
                    "max_experiment_krw": maximum_cap,
                    "order_amount_krw": maximum_cap,
                }
            )
            with self._lock:
                self._session_armed = True
                self._maximum_cap_armed = True
                self._maximum_hedge_notional_krw = (
                    plan.maximum_hedge_notional_krw or plan.maximum_spot_spend_krw
                )
                self._maximum_cap_limiting_venue = plan.limiting_venue
                limiting_venue_label = {
                    "bithumb": "Bithumb KRW",
                    "binance": "Binance 레버리지 반영 담보",
                }.get(plan.limiting_venue, "unknown")
                self._add_activity(
                    "Live session",
                    f"Maximum hedge armed at "
                    f"{self._maximum_hedge_notional_krw:,.0f} KRW "
                    f"({limiting_venue_label} limited)",
                )
                notification = self.notifications.maximum_session_armed(
                    maximum_hedge_notional_krw=self._maximum_hedge_notional_krw,
                    limiting_venue_label=limiting_venue_label,
                    maximum_spot_spend_krw=plan.maximum_spot_spend_krw,
                    maximum_futures_margin_krw=plan.maximum_futures_margin_krw,
                    maximum_cap=maximum_cap,
                )
        self._notify(notification)

    def disarm_session(self) -> None:
        notifications: list[str] = []
        with self._settings_lock:
            with self._lock:
                self._session_armed = False
                self._maximum_cap_armed = False
                self._maximum_hedge_notional_krw = None
                self._maximum_cap_limiting_venue = None
                notification = self._set_automation_state_locked(
                    False,
                    "라이브 세션 무장 해제",
                )
                if notification is not None:
                    notifications.append(notification)
                self._add_activity("Live session", "Disarmed; automation stopped")
                notifications.append(self.notifications.session_disarmed())
        self._send_notifications(notifications)

    def set_automation(self, enabled: bool) -> None:
        with self._settings_lock:
            with self._lock:
                if enabled and self._trade_in_progress:
                    raise ServiceError("Another trade is already in progress")
                if enabled and self.config.trading.live_trading and not self._session_armed:
                    raise ServiceError("Arm the live session before enabling automation")
                notification = self._set_automation_state_locked(
                    bool(enabled),
                    "사용자 설정 변경",
                )
        if notification is not None:
            self._notify(notification)

    def update_settings(self, changes: dict[str, Any]) -> None:
        try:
            self.settings_updater.check_supported(changes)
        except SettingsUpdateError as exc:
            raise ServiceError(str(exc)) from exc
        notification = None
        with self._lock:
            if self._trade_in_progress:
                raise ServiceError("Settings cannot be changed while a trade is in progress")
        with self._settings_lock, self._poll_lock:
            with self._lock:
                if self._trade_in_progress:
                    raise ServiceError("Settings cannot be changed while a trade is in progress")
                if (
                    "symbol" in changes
                    and str(changes["symbol"]).upper() != self.settings.symbol
                    and self._position.is_open
                ):
                    raise ServiceError("Cannot change asset while a position is detected")
                try:
                    validated = self.settings_updater.prepare(self.config, changes)
                except SettingsUpdateError as exc:
                    raise ServiceError(str(exc)) from exc
                self._settings_update_in_progress = True
            try:
                self.settings_updater.persist(validated, set(changes))
            except SettingsUpdateError as exc:
                with self._lock:
                    self._settings_update_in_progress = False
                raise ServiceError(str(exc)) from exc
            except Exception:
                with self._lock:
                    self._settings_update_in_progress = False
                raise
            with self._lock:
                capital_cap_changed = (
                    validated.risk.max_experiment_krw != self.config.risk.max_experiment_krw
                )
                self.config = validated
                self.settings = validated.trading
                self.executor.live_trading = validated.trading.live_trading
                if capital_cap_changed:
                    self._session_armed = False
                    self._maximum_cap_armed = False
                    self._maximum_hedge_notional_krw = None
                    self._maximum_cap_limiting_venue = None
                    notification = self._set_automation_state_locked(
                        False,
                        "최대 자본 한도 변경",
                    )
                if self._market and self._market.symbol != self.settings.symbol:
                    self._market = None
                    self._spot_account = None
                    self._futures_account = None
                    self._position = PositionState(symbol=self.settings.symbol)
                self._add_activity("Settings", "Strategy parameters updated")
                self._settings_update_in_progress = False
        if notification is not None:
            self._notify(notification)

    def open_managed_position(self) -> None:
        with self._lock:
            if self._trade_in_progress:
                raise ServiceError("Another trade is already in progress")
        with self._poll_lock:
            with self._lock:
                intent = self._prepare_open_locked()
            self._execute_open(intent)

    def _prepare_open_locked(self) -> _OpenTradeIntent:
        if self._trade_in_progress:
            raise ServiceError("Another trade is already in progress")
        if self._settings_update_in_progress:
            raise ServiceError("Settings are currently being updated")
        if not self._market:
            raise ServiceError("Market data is not ready")
        if self._position.is_open:
            raise ServiceError("A managed or external hedge is already present")
        if self.config.trading.live_trading and not self._session_armed:
            raise ServiceError("Live session is not armed")
        if self._roll_daily_counter() >= self.config.risk.max_daily_entries:
            raise ServiceError("Daily entry limit reached")
        intent = _OpenTradeIntent(
            snapshot=self._market,
            settings=self.settings,
            capital_cap_krw=self.config.risk.max_experiment_krw,
            maximum_cap_armed=self._maximum_cap_armed,
            spot_account=self._spot_account,
            futures_account=self._futures_account,
            min_krw_balance=self.config.risk.min_krw_balance,
            min_usdt_balance=self.config.risk.min_usdt_balance,
        )
        self._trade_in_progress = True
        return intent

    def _execute_trade(self, intent: _TradeIntent) -> None:
        if isinstance(intent, _OpenTradeIntent):
            self._execute_open(intent)
        else:
            self._execute_close(intent)

    def _execute_open(self, intent: _OpenTradeIntent) -> None:
        snapshot = intent.snapshot
        try:
            pending_notifications: list[str] = []
            outcome = self.trade_workflow.perform_open(
                OpenTradeRequest(
                    snapshot=intent.snapshot,
                    settings=intent.settings,
                    capital_cap_krw=intent.capital_cap_krw,
                    maximum_cap_armed=intent.maximum_cap_armed,
                    spot_account=intent.spot_account,
                    futures_account=intent.futures_account,
                    min_krw_balance=intent.min_krw_balance,
                    min_usdt_balance=intent.min_usdt_balance,
                ),
                self.executor,
            )
            with self._lock:
                if outcome.spot_account is not None:
                    self._spot_account = outcome.spot_account
                if outcome.futures_account is not None:
                    self._futures_account = outcome.futures_account
                self._position = outcome.position
                if outcome.adjusted_entry_budget_krw is not None:
                    self._add_activity(
                        "Maximum cap",
                        "Entry budget adjusted to current balances: "
                        f"{outcome.adjusted_entry_budget_krw:,.0f} KRW",
                    )
            try:
                self.trade_workflow.persist_open(outcome)
                self._clear_error("position_store")
            except Exception as exc:
                with self._lock:
                    notification = self._record_error_locked("position_store", exc)
                    automation_notification = self._enter_persistence_failure_safe_state_locked()
                    self._add_activity(
                        "Position store",
                        f"Save failed after open: {self._safe_error(exc)}",
                    )
                if notification is not None:
                    pending_notifications.append(notification)
                if automation_notification is not None:
                    pending_notifications.append(automation_notification)
            with self._lock:
                self._daily_entries += 1
                self._last_action = Action.OPEN
                self._clear_error("execution")
                self._add_activity("Trade", outcome.execution.message)
                self._trade_in_progress = False
        except Exception as exc:
            with self._lock:
                error_notification = self._record_error_locked("execution", exc)
                self._add_activity("Trade blocked", self._safe_error(exc))
                self._trade_in_progress = False
            if error_notification is not None:
                self._notify(error_notification)
            if isinstance(exc, (ExecutionError, ServiceError)):
                raise
            raise ExecutionError(self._safe_error(exc)) from exc
        notification = self.notifications.open_position(
            snapshot=snapshot,
            result=outcome.execution,
            position=outcome.position,
        )
        self._send_notifications(pending_notifications)
        self._notify(notification)

    def close_managed_position(
        self,
        *,
        reason: str = "manual",
        emergency: bool = False,
    ) -> None:
        with self._lock:
            if self._trade_in_progress:
                raise ServiceError("Another trade is already in progress")
        with self._poll_lock:
            with self._lock:
                intent = self._prepare_close_locked(reason=reason, emergency=emergency)
            self._send_notifications(intent.notifications)
            self._execute_close(intent)

    def _prepare_close_locked(
        self,
        *,
        reason: str,
        emergency: bool = False,
    ) -> _CloseTradeIntent:
        if self._trade_in_progress:
            raise ServiceError("Another trade is already in progress")
        if self._settings_update_in_progress:
            raise ServiceError("Settings are currently being updated")
        if not self._market:
            raise ServiceError("Market data is not ready")
        if not self._position.is_open or not self._position.managed:
            raise ServiceError("Only a position created by this app can be closed")
        if self.config.trading.live_trading and not self._session_armed and not emergency:
            raise ServiceError("Live session is not armed")
        if self.config.trading.live_trading and not self._position.hedge_verified and not emergency:
            raise ServiceError("Managed hedge is not verified on both exchanges")
        if self.config.trading.live_trading and not is_usdt_futures_market(
            self._futures_account,
            self._position.symbol,
        ):
            raise ServiceError("Managed Binance hedge is not on the expected USDT market")
        size = self._position.size
        if (
            emergency
            and self._futures_account
            and is_usdt_futures_market(
                self._futures_account,
                self._position.symbol,
            )
        ):
            actual_short = self._futures_account.position
            if actual_short.side == "short" and actual_short.base_size > 0:
                size = min(size, actual_short.base_size)
        notifications: list[str] = []
        if reason == "manual":
            notification = self._set_automation_state_locked(False, "수동 청산 요청")
            if notification is not None:
                notifications.append(notification)
        intent = _CloseTradeIntent(
            snapshot=self._market,
            size=size,
            position=replace(self._position),
            reason=reason,
            emergency=emergency,
            settings=self.settings,
            roe_initial_capital_krw=(
                self.config.performance.initial_capital_krw
                if self.config.performance.test_mode
                else None
            ),
            liquidation_risk=self._liquidation_risk,
            notifications=tuple(notifications),
        )
        self._trade_in_progress = True
        return intent

    def _execute_close(self, intent: _CloseTradeIntent) -> None:
        snapshot = intent.snapshot
        position_before = intent.position
        reason = intent.reason
        try:
            pending_notifications: list[str] = []
            outcome = self.trade_workflow.perform_close(
                CloseTradeRequest(
                    snapshot=snapshot,
                    size=intent.size,
                    position=position_before,
                    reason=reason,
                    settings=intent.settings,
                    roe_initial_capital_krw=intent.roe_initial_capital_krw,
                ),
                self.executor,
            )
            with self._lock:
                self._apply_close_outcome_locked(outcome, pending_notifications)
            self._persist_close_outcome(outcome, pending_notifications)
            with self._lock:
                self._finish_close_locked(intent, outcome)
        except Exception as exc:
            with self._lock:
                error_source = "liquidation_risk" if intent.emergency else "execution"
                error_notification = self._record_error_locked(error_source, exc)
                self._add_activity("Manual attention", self._safe_error(exc))
                self._trade_in_progress = False
            if error_notification is not None:
                self._notify(error_notification)
            if isinstance(exc, (ExecutionError, ServiceError)):
                raise
            raise ExecutionError(self._safe_error(exc)) from exc
        close_notification = self.notifications.close_position(
            snapshot=snapshot,
            result=outcome.execution,
            position=position_before,
            reason=reason,
            trade_log=outcome.trade_log,
            liquidation_risk=intent.liquidation_risk,
        )
        self._send_notifications(pending_notifications)
        self._notify(close_notification)

    def _apply_close_outcome_locked(
        self,
        outcome: CloseTradeOutcome,
        notifications: list[str],
    ) -> None:
        if outcome.balance_error is None:
            if outcome.execution.live:
                self._clear_error("balance_snapshot")
        else:
            notification = self._record_error_locked(
                "balance_snapshot",
                outcome.balance_error,
            )
            self._add_activity(
                "Balance snapshot",
                f"Post-trade capture failed: {self._safe_error(outcome.balance_error)}",
            )
            if notification is not None:
                notifications.append(notification)

        if outcome.spot_account is not None:
            self._spot_account = outcome.spot_account
        if outcome.futures_account is not None:
            self._futures_account = outcome.futures_account
        self._position = outcome.position_after
        if outcome.execution.residual_size <= 0:
            self._clear_error("position_sync")
            return
        if outcome.position_after.hedge_verified:
            self._clear_error("position_sync")
            return

        notification = self._set_automation_state_locked(
            False,
            "부분 청산 후 양 거래소 잔여 수량 불일치",
        )
        if notification is not None:
            notifications.append(notification)
        notification = self._record_error_locked(
            "position_sync",
            "Close fills left unequal spot and short residuals; automation was stopped",
        )
        if notification is not None:
            notifications.append(notification)

    def _persist_close_outcome(
        self,
        outcome: CloseTradeOutcome,
        notifications: list[str],
    ) -> None:
        try:
            self.trade_workflow.persist_close_position(outcome)
            self._clear_error("position_store")
        except Exception as exc:
            with self._lock:
                notification = self._record_error_locked("position_store", exc)
                automation_notification = self._enter_persistence_failure_safe_state_locked()
                self._add_activity(
                    "Position store",
                    f"Save failed after close: {self._safe_error(exc)}",
                )
            if notification is not None:
                notifications.append(notification)
            if automation_notification is not None:
                notifications.append(automation_notification)

        try:
            self.trade_workflow.append_trade_log(outcome)
            self._clear_error("trade_log")
        except Exception as exc:
            with self._lock:
                notification = self._record_error_locked("trade_log", exc)
                self._add_activity(
                    "Trade log",
                    f"Save failed: {self._safe_error(exc)}",
                )
            if notification is not None:
                notifications.append(notification)

    def _finish_close_locked(
        self,
        intent: _CloseTradeIntent,
        outcome: CloseTradeOutcome,
    ) -> None:
        self._last_action = (
            Action.STOP_LOSS if intent.reason == Action.STOP_LOSS.value else Action.CLOSE
        )
        self._clear_error("execution")
        if intent.emergency:
            self._clear_error("liquidation_risk")
        self._add_activity(
            "Trade",
            f"{outcome.execution.message} · {intent.reason}",
        )
        self._trade_in_progress = False

    def _roll_daily_counter(self) -> int:
        today = date.today()
        if today != self._daily_entry_date:
            self._daily_entry_date = today
            self._daily_entries = 0
        return self._daily_entries

    def get_state(self) -> dict[str, Any]:
        with self._lock:
            snapshot = ServiceStateSnapshot(
                config=self.config,
                settings=self.settings,
                market=self._market,
                spot_account=self._spot_account,
                futures_account=self._futures_account,
                position=replace(self._position),
                last_update=self._last_update,
                session_armed=self._session_armed,
                maximum_cap_armed=self._maximum_cap_armed,
                automation_enabled=self._automation_enabled,
                trade_in_progress=self._trade_in_progress,
                private_api_enabled=self.private_api_enabled,
                last_action=self._last_action.value,
                errors=dict(self._errors),
                maximum_hedge_notional_krw=self._maximum_hedge_notional_krw,
                maximum_cap_limiting_venue=self._maximum_cap_limiting_venue,
                daily_entries=self._roll_daily_counter(),
                arm_phrase=self._arm_phrase(),
                liquidation_risk=self._liquidation_risk,
                activity=tuple(dict(item) for item in self._activity),
            )
        return snapshot.to_dict()

    def get_premium_history(self) -> dict[str, Any]:
        symbol = self.settings.symbol
        points = self.premium_history.load(symbol, datetime.now(timezone.utc))
        return {
            "symbol": symbol,
            "window_hours": HISTORY_WINDOW.total_seconds() / 3600,
            "points": [{"time": point.time, "kimp_pct": point.kimp_pct} for point in points],
        }

    def get_trade_logs(self, limit: int = 100) -> list[dict[str, Any]]:
        initial_capital = (
            self.config.performance.initial_capital_krw
            if self.config.performance.test_mode
            else None
        )
        records = []
        for item in self.trade_log_store.load(limit=limit):
            record = asdict(item)
            if item.pnl_source == "constant_fx_balance" and item.actual_pnl_krw is not None:
                use_test_roe = (
                    initial_capital is not None and item.roe_mode == "initial_capital_test"
                )
                roe_capital = initial_capital if use_test_roe else item.deployed_capital_krw
                if roe_capital is not None and roe_capital > 0:
                    record["roe_pct"] = item.actual_pnl_krw / roe_capital * 100
                    record["roe_capital_krw"] = roe_capital
                    record["roe_mode"] = (
                        "initial_capital_test" if use_test_roe else "deployed_capital"
                    )
            records.append(record)
        return records

    def get_performance(self, limit: int = 500) -> dict[str, Any]:
        trades = self.trade_log_store.load(limit=limit)
        closes = None
        benchmark_error = None
        if has_actual_trades(
            trades,
            test_mode_only=self.config.performance.test_mode,
        ):
            try:
                closes = self.benchmark.fetch_closes()
            except Exception as exc:
                benchmark_error = self._safe_error(exc)
        return build_performance_report(
            trades,
            benchmark_closes=closes,
            benchmark_error=benchmark_error,
            initial_capital_krw=(
                self.config.performance.initial_capital_krw
                if self.config.performance.test_mode
                else None
            ),
        )

    def _set_automation_state_locked(
        self,
        enabled: bool,
        reason: str,
    ) -> str | None:
        if self._automation_enabled == enabled:
            return None
        self._automation_enabled = enabled
        self._last_hourly_notification_at = time.monotonic() if enabled else None
        self._add_activity(
            "Automation", "Strategy evaluation enabled" if enabled else "Strategy paused"
        )
        return self.notifications.automation(
            enabled=enabled,
            reason=reason,
            live_trading=self.config.trading.live_trading,
            settings=self.settings,
            market=self._market,
        )

    def _enter_persistence_failure_safe_state_locked(self) -> str | None:
        self._session_armed = False
        self._maximum_cap_armed = False
        self._maximum_hedge_notional_krw = None
        self._maximum_cap_limiting_venue = None
        return self._set_automation_state_locked(
            False,
            "포지션 상태 저장 실패",
        )

    def _take_hourly_notification_locked(
        self,
        snapshot: MarketSnapshot,
    ) -> str | None:
        if not self._automation_enabled:
            return None
        now = time.monotonic()
        last_sent = self._last_hourly_notification_at
        if last_sent is not None and now - last_sent < TELEGRAM_STATUS_INTERVAL_SECONDS:
            return None
        self._last_hourly_notification_at = now
        return self.notifications.hourly_status(
            snapshot=snapshot,
            position=replace(self._position),
            pnl=calculate_position_pnl(
                position=self._position,
                market=snapshot,
                estimated_fee_bps_per_leg=self.settings.estimated_fee_bps_per_leg,
            ),
            spot_account=self._spot_account,
            futures_account=self._futures_account,
            daily_entries=self._roll_daily_counter(),
            max_daily_entries=self.config.risk.max_daily_entries,
        )

    def _record_error(self, source: str, error: Exception | str) -> None:
        with self._lock:
            notification = self._record_error_locked(source, error)
        if notification is not None:
            self._notify(notification)

    def _record_error_locked(
        self,
        source: str,
        error: Exception | str,
    ) -> str | None:
        message = self._safe_error(error)
        error_type = error.__class__.__name__ if isinstance(error, Exception) else "ServiceError"
        previous = self._errors.get(source)
        self._errors[source] = message
        if previous == message:
            return None
        return self.notifications.error(
            automation_enabled=self._automation_enabled,
            source=source,
            error_type=error_type,
            message=message,
            market=self._market,
        )

    def _clear_error(self, source: str) -> None:
        with self._lock:
            self._errors.pop(source, None)

    def _send_notifications(self, notifications: list[str] | tuple[str, ...]) -> None:
        for message in notifications:
            self._notify(message)

    def _notify(self, message: str) -> None:
        try:
            with self._notification_lock:
                self.notifier.send(message)
        except Exception as exc:
            detail = self._safe_error(exc)
            with self._lock:
                previous = self._errors.get("telegram")
                self._errors["telegram"] = detail
                if previous != detail:
                    self._add_activity("Telegram", f"Notification failed: {detail}")
        else:
            self._clear_error("telegram")

    def _add_activity(self, label: str, message: str) -> None:
        self._activity.appendleft(
            {
                "time": datetime.now(timezone.utc).isoformat(),
                "label": label,
                "message": message,
            }
        )

    def _arm_phrase(self) -> str:
        amount = f"{self.config.risk.max_experiment_krw:.10f}".rstrip("0").rstrip(".")
        return f"ARM {amount} KRW"

    @staticmethod
    def _safe_error(exc: Exception | str) -> str:
        message = str(exc).replace("\n", " ")[:320]
        message = re.sub(r"(signature=)[^&\s]+", r"\1<redacted>", message)
        for variable in (
            "BITHUMB_API_KEY",
            "BITHUMB_API_SECRET",
            "BINANCE_API_KEY",
            "BINANCE_API_SECRET",
            "TELEGRAM_BOT_TOKEN",
            "TELEGRAM_CHAT_ID",
            "TWELVE_DATA_API_KEY",
        ):
            secret = os.getenv(variable)
            if secret:
                message = message.replace(secret, "<redacted>")
        return message or (
            exc.__class__.__name__ if isinstance(exc, Exception) else "Unknown error"
        )
