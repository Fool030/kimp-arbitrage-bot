from __future__ import annotations

from collections import deque
from dataclasses import asdict, replace
from datetime import date, datetime, timezone
import fcntl
from html import escape
import os
from pathlib import Path
import re
import threading
import time
import warnings
from typing import Any, TextIO
from uuid import uuid4
from zoneinfo import ZoneInfo

from kimp_bot.config import AppConfig, TradingConfig, _validate, save_config_changes
from kimp_bot.core import (
    Action,
    MarketSnapshot,
    PnlBreakdown,
    Quote,
    StrategyThresholds,
    calculate_kimp_pct,
    calculate_pnl,
    decide_action,
)
from kimp_bot.execution import CloseExecution, ExecutionError, Executor, OpenExecution
from kimp_bot.exchanges import (
    BinanceFuturesClient,
    BithumbSpotClient,
    FuturesAccount,
    SpotAccount,
    private_api_keys_configured,
)
from kimp_bot.fx import UsdKrwFxClient
from kimp_bot.performance import (
    YahooSp500Client,
    build_performance_report,
    has_actual_trades,
)
from kimp_bot.risk import (
    FUTURES_MARGIN_BUFFER_RATE,
    ROUND_TRIP_FEE_SIDES,
    SPOT_ORDER_BUFFER_RATE,
    BinanceLiquidationRisk,
    OpenOrderPlan,
    assess_binance_liquidation_risk,
)
from kimp_bot.state import (
    AccountEquitySnapshot,
    PositionState,
    PositionStore,
    TradeLog,
    TradeLogStore,
)
from kimp_bot.telegram import NotificationSender, TelegramNotifier


TELEGRAM_STATUS_INTERVAL_SECONDS = 60 * 60
SEOUL_TIMEZONE = ZoneInfo("Asia/Seoul")


class ServiceError(RuntimeError):
    pass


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
        self.config_path = Path(config_path) if config_path is not None else None
        self.executor = Executor(self.bithumb, self.binance, config.trading.live_trading)
        self.notifier = notifier or TelegramNotifier(
            self.config.telegram.bot_token,
            self.config.telegram.chat_id,
        )
        self.benchmark = benchmark or YahooSp500Client()
        keys = private_api_keys_configured()
        self.private_api_enabled = (
            all(keys.values()) if private_api_enabled is None else private_api_enabled
        )
        self.keys_configured = keys

        self._lock = threading.RLock()
        self._poll_lock = threading.Lock()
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
        with self._lock:
            if self._thread and self._thread.is_alive():
                return
            self._acquire_instance_lock()
            try:
                self._stop_event.clear()
                self._thread = threading.Thread(
                    target=self._run, name="kimp-market-poller", daemon=True
                )
                self._thread.start()
            except Exception:
                self._release_instance_lock()
                raise
            self._notify(self._format_service_event("시작"))
            if self._automation_enabled:
                self._last_hourly_notification_at = time.monotonic()
                self._notify(
                    self._format_automation_notification(True, "설정에 따라 서비스 시작 시 활성화")
                )

    def stop(self) -> None:
        was_running = bool(self._thread and self._thread.is_alive())
        self._stop_event.set()
        thread = self._thread
        if thread and thread.is_alive():
            thread.join(timeout=5)
        if was_running:
            self._notify(self._format_service_event("종료"))
        if not thread or not thread.is_alive():
            with self._lock:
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
            temporary_instance_lock = False
            with self._lock:
                if self._instance_lock_file is None:
                    self._acquire_instance_lock()
                    temporary_instance_lock = True
            try:
                return self._poll_once(allow_orders=allow_orders)
            finally:
                if temporary_instance_lock:
                    with self._lock:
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

        accounts_refreshed = True
        if self.private_api_enabled:
            self._clear_error("accounts")
            accounts_refreshed = self._refresh_accounts(symbol)
        else:
            self._record_error("accounts", "Private API keys are not configured")

        with self._lock:
            if self._trade_in_progress:
                self._last_action = Action.HOLD
            else:
                if accounts_refreshed:
                    self._reconcile_external_position(snapshot)
                risk_blocks_strategy = self._monitor_liquidation_risk(
                    snapshot,
                    allow_orders=allow_orders,
                )
                if accounts_refreshed and not risk_blocks_strategy:
                    self._evaluate_strategy(
                        snapshot,
                        allow_orders=allow_orders,
                    )
                else:
                    self._last_action = Action.HOLD
            self._clear_error("system")
            self._maybe_send_hourly_status(snapshot)
        return snapshot

    def _acquire_instance_lock(self) -> None:
        if self._instance_lock_file is not None:
            return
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

    def _release_instance_lock(self) -> None:
        lock_file = self._instance_lock_file
        if lock_file is None:
            return
        self._instance_lock_file = None
        try:
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)
        finally:
            lock_file.close()

    def _refresh_accounts(self, symbol: str) -> bool:
        spot_refreshed = False
        try:
            spot = self.bithumb.fetch_account(symbol)
            with self._lock:
                self._spot_account = spot
                spot_refreshed = True
                self._clear_error("bithumb_account")
        except Exception as exc:
            with self._lock:
                self._spot_account = None
                self._record_error("bithumb_account", exc)
        futures_refreshed = False
        try:
            futures = self.binance.fetch_account(symbol)
            with self._lock:
                self._futures_account = futures
                futures_refreshed = True
                self._clear_error("binance_account")
        except Exception as exc:
            with self._lock:
                self._futures_account = None
                self._record_error("binance_account", exc)
        return spot_refreshed and futures_refreshed

    def _reconcile_external_position(self, snapshot: MarketSnapshot) -> None:
        if self._position.managed:
            self._reconcile_managed_position()
            return
        spot_size = self._spot_account.asset_total if self._spot_account else 0.0
        short_position = self._futures_account.position if self._futures_account else None
        valid_short_market = self._is_usdt_futures_market(
            self._futures_account,
            snapshot.symbol,
        )
        short_size = (
            short_position.base_size
            if valid_short_market and short_position is not None and short_position.side == "short"
            else 0.0
        )
        matched_size = min(spot_size, short_size)
        detected_size = matched_size or max(spot_size, short_size)
        if detected_size <= 0:
            if self._position.source == "external":
                self._position = PositionState(symbol=snapshot.symbol)
            return

        if self._position.source == "external" and self._position.symbol == snapshot.symbol:
            self._position.size = detected_size
            self._position.spot_size = spot_size
            self._position.short_size = short_size
            self._position.hedge_verified = matched_size > 0
            self._position.foreign_quote_currency = "USDT"
            return

        average_buy = self._spot_account.average_buy_price_krw if self._spot_account else None
        short_entry = (
            short_position.entry_price_usdt
            if valid_short_market and short_position is not None
            else None
        )
        # Exchange balances do not include the FX rate at the original entry time.
        entry_estimated = True
        external = PositionState(symbol=snapshot.symbol)
        external.open(
            size=detected_size,
            bithumb_price=average_buy or snapshot.bithumb.last,
            binance_price=short_entry or snapshot.binance.last,
            usd_krw=snapshot.usd_krw.last,
            source="external",
            managed=False,
            entry_estimated=entry_estimated,
            hedge_verified=matched_size > 0,
            foreign_quote_currency="USDT",
            leverage=(
                short_position.leverage
                if valid_short_market and short_position is not None
                else None
            ),
        )
        external.spot_size = spot_size
        external.short_size = short_size
        if self._position.source != "external":
            detail = (
                f"관찰 전용 헤지 {matched_size:g} {snapshot.symbol}"
                if matched_size > 0
                else f"짝이 맞지 않는 노출 {detected_size:g} {snapshot.symbol}"
            )
            self._add_activity(
                "Position detected",
                (
                    f"Observe-only hedge: {matched_size:g} {snapshot.symbol}"
                    if matched_size > 0
                    else f"Unpaired account exposure: {detected_size:g} {snapshot.symbol}"
                ),
            )
            self._notify(
                "⚠️ <b>외부 포지션 감지</b>\n"
                "<code>OBSERVE ONLY</code>\n\n"
                f"{self._html_line('상태', detail)}\n"
                f"{self._html_line('Bithumb 현물', f'{spot_size:g} {snapshot.symbol}')}\n"
                f"{self._html_line('Binance 숏', f'{short_size:g} {snapshot.symbol}')}\n\n"
                "앱이 생성한 포지션이 아니므로 자동 청산하지 않습니다."
            )
        self._position = external

    @staticmethod
    def _is_usdt_futures_market(
        account: FuturesAccount | None,
        symbol: str,
    ) -> bool:
        if account is None:
            return False
        position = account.position
        return (
            account.collateral_currency.upper() == "USDT"
            and position.quote_currency.upper() == "USDT"
            and position.market is not None
            and position.market.upper() == BinanceFuturesClient.market_symbol(symbol)
        )

    def _reconcile_managed_position(self) -> None:
        if self._position.source == "simulation":
            return
        if not self._spot_account or not self._futures_account:
            self._position.hedge_verified = False
            self._set_automation_state(False, "양 거래소의 managed hedge 검증 실패")
            self._record_error(
                "position_sync", "Managed hedge could not be verified on both exchanges"
            )
            return
        short_position = self._futures_account.position
        valid_short_market = self._is_usdt_futures_market(
            self._futures_account,
            self._position.symbol,
        )
        actual_short = (
            short_position.base_size
            if valid_short_market and short_position.side == "short"
            else 0.0
        )
        actual_spot = self._spot_account.asset_total
        tolerance = max(self._position.size * 0.005, 0.000001)
        verified = (
            actual_spot + tolerance >= self._position.size
            and actual_short + tolerance >= self._position.size
        )
        self._position.spot_size = actual_spot
        self._position.short_size = actual_short
        self._position.hedge_verified = verified
        self._position.foreign_quote_currency = "USDT"
        if verified:
            self._clear_error("position_sync")
        else:
            self._set_automation_state(False, "실제 잔고와 managed hedge 불일치")
            self._record_error(
                "position_sync",
                "Managed hedge differs from exchange balances; automation was stopped",
            )

    def _monitor_liquidation_risk(
        self,
        snapshot: MarketSnapshot,
        *,
        allow_orders: bool,
    ) -> bool:
        """Update liquidation risk and report whether strategy handling must stop."""

        account = self._futures_account
        position = account.position if account else None
        if (
            position is None
            or not self._is_usdt_futures_market(account, snapshot.symbol)
            or position.side != "short"
            or position.base_size <= 0
        ):
            self._liquidation_risk = None
            self._liquidation_risk_level = "safe"
            self._clear_error("liquidation_risk")
            return False

        limits = self.config.risk
        risk = assess_binance_liquidation_risk(
            mark_price_usdt=position.mark_price_usdt or snapshot.binance.last,
            liquidation_price_usdt=position.liquidation_price_usdt,
            margin_ratio_pct=(
                account.margin_ratio_pct
                if account.margin_ratio_pct is not None
                else position.margin_ratio_pct
            ),
            maintenance_margin_usdt=(
                account.maintenance_margin_usdt
                if account.maintenance_margin_usdt is not None
                else position.maintenance_margin_usdt
            ),
            short_roe_pct=position.short_roe_pct,
            warning_liquidation_distance_pct=limits.liquidation_warning_distance_pct,
            force_close_liquidation_distance_pct=(limits.liquidation_force_close_distance_pct),
            warning_margin_ratio_pct=limits.margin_ratio_warning_pct,
            force_close_margin_ratio_pct=limits.margin_ratio_force_close_pct,
            warning_short_roe_pct=limits.short_roe_warning_pct,
            force_close_short_roe_pct=limits.short_roe_force_close_pct,
        )
        previous_level = self._liquidation_risk_level
        self._liquidation_risk = risk
        self._liquidation_risk_level = risk.level
        if risk.level == "safe":
            self._clear_error("liquidation_risk")
            return False
        if risk.level == "warning":
            if previous_level != "warning":
                self._add_activity(
                    "Binance risk",
                    f"Liquidation warning: {', '.join(risk.triggers)}",
                )
                self._notify(
                    self._format_liquidation_risk_notification(
                        risk,
                        "경고 구간 진입 · 포지션을 계속 감시합니다.",
                    )
                )
            return False

        if not self._position.managed or self._position.source != "managed":
            if previous_level != "critical":
                self._add_activity(
                    "Binance risk",
                    "Critical external position detected; observe only",
                )
                self._notify(
                    self._format_liquidation_risk_notification(
                        risk,
                        "강제청산 구간이지만 외부 포지션이므로 주문하지 않습니다.",
                    )
                )
            return True

        if not self.config.trading.live_trading:
            if previous_level != "critical":
                self._add_activity(
                    "Binance risk",
                    "Critical managed position detected while live orders are disabled",
                )
                self._notify(
                    self._format_liquidation_risk_notification(
                        risk,
                        "라이브 주문이 비활성화되어 자동 청산할 수 없습니다.",
                    )
                )
            return True

        if not allow_orders:
            if previous_level != "critical":
                self._add_activity(
                    "Binance risk",
                    "Critical managed position detected during an observation-only refresh",
                )
                self._notify(
                    self._format_liquidation_risk_notification(
                        risk,
                        "관찰 전용 갱신에서는 주문하지 않습니다.",
                    )
                )
            return True

        if self._automation_enabled:
            self._automation_enabled = False
            self._last_hourly_notification_at = None
            self._add_activity("Automation", "Paused by Binance liquidation risk")
        self._session_armed = False
        self._maximum_cap_armed = False
        self._maximum_hedge_notional_krw = None
        self._maximum_cap_limiting_venue = None
        try:
            self.close_managed_position(
                reason="liquidation_risk",
                emergency=True,
            )
            self._clear_error("liquidation_risk")
        except Exception:
            # close_managed_position records and de-duplicates the execution error.
            pass
        return True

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
    ) -> None:
        has_position = self._position.is_open
        self._last_action = decide_action(
            entry_kimp_pct=snapshot.entry_kimp_pct,
            exit_kimp_pct=snapshot.exit_kimp_pct,
            has_open_position=has_position,
            thresholds=self._thresholds(),
        )
        if not allow_orders:
            return
        if not self._automation_enabled or self._trade_in_progress:
            return
        if self.config.trading.live_trading and not self._session_armed:
            return
        if self._position.source == "external":
            return
        if self._last_action is Action.OPEN:
            if self._roll_daily_counter() >= self.config.risk.max_daily_entries:
                self._record_error("risk", "Daily entry limit reached")
                return
            self.open_managed_position()
        elif self._last_action in {Action.CLOSE, Action.STOP_LOSS} and self._position.managed:
            self.close_managed_position(reason=self._last_action.value)

    def arm_session(self, phrase: str) -> None:
        with self._lock:
            if not self.config.trading.live_trading:
                raise ServiceError(
                    "Live mode is disabled. Enable it in both settings.yaml and .env, then restart."
                )
            arm_phrase = self._arm_phrase()
            if phrase != arm_phrase:
                raise ServiceError(f'Type exactly "{arm_phrase}" to arm this session')
            self._session_armed = True
            self._maximum_cap_armed = False
            self._maximum_hedge_notional_krw = None
            self._maximum_cap_limiting_venue = None
            self._add_activity("Live session", "Order placement armed for this process only")
            self._notify(
                "🔐 <b>라이브 세션 무장</b>\n"
                "<code>LIVE ORDERS ENABLED</code>\n\n"
                f"{self._html_line('자본 한도', f'{self.config.risk.max_experiment_krw:,.0f} KRW')}\n\n"
                "이 프로세스에서 실제 주문이 허용되었습니다."
            )

    def arm_max_session(self, phrase: str) -> None:
        with self._lock:
            if not self.config.trading.live_trading:
                raise ServiceError(
                    "Live mode is disabled. Enable it in both settings.yaml and .env, then restart."
                )
            if phrase != "ARM MAX":
                raise ServiceError('Type exactly "ARM MAX" to arm the maximum capital')
            if self._session_armed:
                raise ServiceError("Disarm the live session before arming maximum capital")
            if self._trade_in_progress:
                raise ServiceError("Another trade is already in progress")
            if self._position.is_open:
                raise ServiceError("Maximum capital can only be armed while the account is flat")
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
            plan = self.executor.plan_max_open(
                snapshot,
                self.settings,
                self._spot_account,
                self._futures_account,
            )
            self._assert_balances(plan, snapshot)
            maximum_cap = plan.requested_krw
            self.update_settings(
                {
                    "max_experiment_krw": maximum_cap,
                    "order_amount_krw": maximum_cap,
                }
            )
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
                f"Maximum hedge armed at {self._maximum_hedge_notional_krw:,.0f} KRW "
                f"({limiting_venue_label} limited)",
            )
            self._notify(
                "🔐 <b>최대 자본으로 라이브 세션 무장</b>\n"
                "<code>LIVE ORDERS ENABLED · MAX</code>\n\n"
                f"{self._html_line('최대 헤지 명목가치', f'{self._maximum_hedge_notional_krw:,.0f} KRW')}\n"
                f"{self._html_line('제한 거래소', limiting_venue_label)}\n"
                f"{self._html_line('예상 현물 매수', f'{plan.maximum_spot_spend_krw:,.0f} KRW')}\n"
                f"{self._html_line('예상 선물 증거금', f'{plan.maximum_futures_margin_krw:,.0f} KRW')}\n"
                f"{self._html_line('내부 자본 한도', f'{maximum_cap:,.0f} KRW')}\n\n"
                "왕복 예상 수수료와 선물 증거금 버퍼를 제외한 현재 최대치입니다."
            )

    def disarm_session(self) -> None:
        with self._lock:
            self._session_armed = False
            self._maximum_cap_armed = False
            self._maximum_hedge_notional_krw = None
            self._maximum_cap_limiting_venue = None
            self._set_automation_state(False, "라이브 세션 무장 해제")
            self._add_activity("Live session", "Disarmed; automation stopped")
            self._notify(
                "🔓 <b>라이브 세션 무장 해제</b>\n"
                "<code>LIVE ORDERS DISABLED</code>\n\n"
                "실제 주문과 자동매매가 중지되었습니다."
            )

    def set_automation(self, enabled: bool) -> None:
        with self._lock:
            if enabled and self.config.trading.live_trading and not self._session_armed:
                raise ServiceError("Arm the live session before enabling automation")
            self._set_automation_state(bool(enabled), "사용자 설정 변경")

    def update_settings(self, changes: dict[str, Any]) -> None:
        allowed = {
            "symbol",
            "order_amount_krw",
            "poll_interval_seconds",
            "entry_kimp_below_pct",
            "exit_kimp_above_pct",
            "stop_loss_enabled",
            "stop_loss_kimp_below_pct",
            "leverage",
            "max_slippage_bps",
            "order_fill_timeout_seconds",
            "estimated_fee_bps_per_leg",
            "max_experiment_krw",
        }
        unknown = set(changes) - allowed
        if unknown:
            raise ServiceError(f"Unsupported settings: {', '.join(sorted(unknown))}")
        with self._lock:
            if "symbol" in changes and str(changes["symbol"]).upper() != self.settings.symbol:
                if self._position.is_open:
                    raise ServiceError("Cannot change asset while a position is detected")
            try:
                trading_changes = {
                    key: value for key, value in changes.items() if key != "max_experiment_krw"
                }
                candidate_trading = replace(self.settings, **trading_changes)
                candidate_risk = self.config.risk
                if "max_experiment_krw" in changes:
                    candidate_risk = replace(
                        candidate_risk,
                        max_experiment_krw=changes["max_experiment_krw"],
                    )
                validated = _validate(
                    replace(self.config, trading=candidate_trading, risk=candidate_risk)
                )
            except (TypeError, ValueError) as exc:
                raise ServiceError(str(exc)) from exc
            if self.config_path is not None:
                try:
                    save_config_changes(self.config_path, validated, set(changes))
                except (OSError, ValueError) as exc:
                    raise ServiceError(f"Failed to save settings: {exc}") from exc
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
                self._set_automation_state(False, "최대 자본 한도 변경")
            if self._market and self._market.symbol != self.settings.symbol:
                self._market = None
                self._spot_account = None
                self._futures_account = None
                self._position = PositionState(symbol=self.settings.symbol)
            self._add_activity("Settings", "Strategy parameters updated")

    def open_managed_position(self) -> None:
        with self._lock:
            if self._trade_in_progress:
                raise ServiceError("Another trade is already in progress")
            if not self._market:
                raise ServiceError("Market data is not ready")
            if self._position.is_open:
                raise ServiceError("A managed or external hedge is already present")
            if self.config.trading.live_trading and not self._session_armed:
                raise ServiceError("Live session is not armed")
            if self._roll_daily_counter() >= self.config.risk.max_daily_entries:
                raise ServiceError("Daily entry limit reached")
            snapshot = self._market
            settings = self.settings
            capital_cap_krw = self.config.risk.max_experiment_krw
            maximum_cap_armed = self._maximum_cap_armed
            self._trade_in_progress = True
        try:
            balance_before = (
                self._capture_account_equity(snapshot) if self.config.trading.live_trading else None
            )
            if balance_before is not None and balance_before.total_equity_krw <= 0:
                raise ServiceError("Total account equity must be positive before a live trade")
            if maximum_cap_armed:
                settings = self._balance_capped_settings(
                    snapshot,
                    settings,
                    capital_cap_krw,
                )
            plan = self.executor.plan_open(snapshot, settings, capital_cap_krw)
            if self.config.trading.live_trading:
                self._assert_balances(plan, snapshot)
            result = self.executor.open_hedged_position(
                snapshot,
                settings,
                capital_cap_krw,
            )
            position = PositionState(symbol=snapshot.symbol)
            position.open(
                size=result.matched_size,
                bithumb_price=result.bithumb_fill_price,
                binance_price=result.binance_fill_price,
                usd_krw=snapshot.usd_krw.last,
                leverage=result.plan.leverage,
                source="managed" if result.live else "simulation",
                managed=True,
                entry_estimated=result.entry_estimated,
                hedge_verified=True,
            )
            if balance_before is not None:
                position.set_balance_baseline(balance_before)
            with self._lock:
                self._position = position
                self.store.save(position)
                self._daily_entries += 1
                self._last_action = Action.OPEN
                self._clear_error("execution")
                self._add_activity("Trade", result.message)
                self._notify(self._format_open_notification(snapshot, result, position))
        except Exception as exc:
            with self._lock:
                self._record_error("execution", exc)
                self._add_activity("Trade blocked", self._safe_error(exc))
            if isinstance(exc, (ExecutionError, ServiceError)):
                raise
            raise ExecutionError(self._safe_error(exc)) from exc
        finally:
            with self._lock:
                self._trade_in_progress = False

    def close_managed_position(
        self,
        *,
        reason: str = "manual",
        emergency: bool = False,
    ) -> None:
        with self._lock:
            if self._trade_in_progress:
                raise ServiceError("Another trade is already in progress")
            if not self._market:
                raise ServiceError("Market data is not ready")
            if not self._position.is_open or not self._position.managed:
                raise ServiceError("Only a position created by this app can be closed")
            if self.config.trading.live_trading and not self._session_armed and not emergency:
                raise ServiceError("Live session is not armed")
            if (
                self.config.trading.live_trading
                and not self._position.hedge_verified
                and not emergency
            ):
                raise ServiceError("Managed hedge is not verified on both exchanges")
            if self.config.trading.live_trading and not self._is_usdt_futures_market(
                self._futures_account,
                self._position.symbol,
            ):
                raise ServiceError("Managed Binance hedge is not on the expected USDT market")
            snapshot = self._market
            size = self._position.size
            if (
                emergency
                and self._futures_account
                and self._is_usdt_futures_market(
                    self._futures_account,
                    self._position.symbol,
                )
            ):
                actual_short = self._futures_account.position
                if actual_short.side == "short" and actual_short.base_size > 0:
                    size = min(size, actual_short.base_size)
            position_before = replace(self._position)
            if reason == "manual":
                self._set_automation_state(False, "수동 청산 요청")
            self._trade_in_progress = True
        try:
            result = self.executor.close_hedged_position(snapshot, size)
            balance_after = None
            if result.live:
                try:
                    balance_after = self._capture_account_equity(snapshot)
                    self._clear_error("balance_snapshot")
                except Exception as exc:
                    self._record_error("balance_snapshot", exc)
                    self._add_activity(
                        "Balance snapshot",
                        f"Post-trade capture failed: {self._safe_error(exc)}",
                    )
            with self._lock:
                trade_log = self._build_trade_log(
                    snapshot,
                    result,
                    position_before,
                    reason,
                    balance_after=balance_after,
                )
                if result.residual_size > 0:
                    self._position.size = result.residual_size
                    self._position.spot_size = result.spot_residual_size
                    self._position.short_size = result.short_residual_size
                    tolerance = max(result.residual_size * 0.005, 0.000001)
                    self._position.hedge_verified = (
                        result.spot_residual_size + tolerance >= result.residual_size
                        and result.short_residual_size + tolerance >= result.residual_size
                    )
                    if self._position.hedge_verified:
                        self._clear_error("position_sync")
                    else:
                        self._set_automation_state(
                            False,
                            "부분 청산 후 양 거래소 잔여 수량 불일치",
                        )
                        self._record_error(
                            "position_sync",
                            "Close fills left unequal spot and short residuals; "
                            "automation was stopped",
                        )
                    if balance_after is not None:
                        self._position.set_balance_baseline(balance_after)
                    self.store.save(self._position)
                else:
                    self._position.close()
                    self._clear_error("position_sync")
                    self.store.clear()
                try:
                    self.trade_log_store.append(trade_log)
                    self._clear_error("trade_log")
                except Exception as exc:
                    self._record_error("trade_log", exc)
                    self._add_activity("Trade log", f"Save failed: {self._safe_error(exc)}")
                self._last_action = (
                    Action.STOP_LOSS if reason == Action.STOP_LOSS.value else Action.CLOSE
                )
                self._clear_error("execution")
                self._add_activity("Trade", f"{result.message} · {reason}")
                self._notify(
                    self._format_close_notification(
                        snapshot,
                        result,
                        position_before,
                        reason,
                        trade_log,
                    )
                )
        except Exception as exc:
            with self._lock:
                error_source = "liquidation_risk" if emergency else "execution"
                self._record_error(error_source, exc)
                self._add_activity("Manual attention", self._safe_error(exc))
            if isinstance(exc, (ExecutionError, ServiceError)):
                raise
            raise ExecutionError(self._safe_error(exc)) from exc
        finally:
            with self._lock:
                self._trade_in_progress = False

    def _assert_balances(
        self,
        plan: OpenOrderPlan,
        snapshot: MarketSnapshot,
    ) -> None:
        if not self._spot_account or not self._futures_account:
            raise ServiceError("Both authenticated account snapshots are required")
        fee_rate = self.settings.estimated_fee_bps_per_leg / 10_000
        round_trip_fee_sides = float(ROUND_TRIP_FEE_SIDES)
        required_krw = max(
            plan.maximum_spot_spend_krw
            * (1 + round_trip_fee_sides * fee_rate + float(SPOT_ORDER_BUFFER_RATE)),
            self.config.risk.min_krw_balance,
        )
        if self._spot_account.krw_free < required_krw:
            raise ServiceError(
                f"Bithumb free balance is below the required {required_krw:,.0f} KRW "
                "including estimated fees and order buffer"
            )
        price_multiplier = 1 + self.settings.max_slippage_bps / 10_000
        futures_notional_usdt = plan.base_size * snapshot.binance.ask * price_multiplier
        margin_usdt = (futures_notional_usdt / self.settings.leverage) * (
            1 + float(FUTURES_MARGIN_BUFFER_RATE)
        )
        fee_reserve_usdt = futures_notional_usdt * round_trip_fee_sides * fee_rate
        required_usdt = max(
            margin_usdt + fee_reserve_usdt,
            self.config.risk.min_usdt_balance,
        )
        if self._futures_account.usdt_free < required_usdt:
            raise ServiceError(
                f"Binance free balance is below the required {required_usdt:,.2f} USDT "
                "including margin buffer and estimated fees"
            )

    def _roll_daily_counter(self) -> int:
        today = date.today()
        if today != self._daily_entry_date:
            self._daily_entry_date = today
            self._daily_entries = 0
        return self._daily_entries

    def get_state(self) -> dict[str, Any]:
        with self._lock:
            market = self._market
            position = self._position.to_dict()
            pnl = self._pnl(market)
            return {
                "status": {
                    "connected": market is not None,
                    "accounts_connected": (
                        self._spot_account is not None and self._futures_account is not None
                    ),
                    "last_update": self._last_update,
                    "live_mode": self.config.trading.live_trading,
                    "session_armed": self._session_armed,
                    "maximum_cap_armed": self._maximum_cap_armed,
                    "automation_enabled": self._automation_enabled,
                    "trade_in_progress": self._trade_in_progress,
                    "private_api_enabled": self.private_api_enabled,
                    "last_action": self._last_action.value,
                    "errors": dict(self._errors),
                },
                "market": self._market_dict(market),
                "balances": {
                    "bithumb": asdict(self._spot_account) if self._spot_account else None,
                    "binance": asdict(self._futures_account) if self._futures_account else None,
                },
                "position": position,
                "pnl": asdict(pnl) if pnl else None,
                "settings": asdict(self.settings),
                "risk": {
                    "max_experiment_krw": self.config.risk.max_experiment_krw,
                    "maximum_hedge_notional_krw": self._maximum_hedge_notional_krw,
                    "maximum_cap_limiting_venue": self._maximum_cap_limiting_venue,
                    "daily_entries": self._roll_daily_counter(),
                    "max_daily_entries": self.config.risk.max_daily_entries,
                    "arm_phrase": self._arm_phrase(),
                    "external_positions_observe_only": True,
                    "binance_liquidation": (
                        asdict(self._liquidation_risk)
                        if self._liquidation_risk is not None
                        else None
                    ),
                },
                "activity": list(self._activity),
            }

    def _balance_capped_settings(
        self,
        snapshot: MarketSnapshot,
        settings: TradingConfig,
        capital_cap_krw: float,
    ) -> TradingConfig:
        with self._lock:
            if not self._spot_account or not self._futures_account:
                raise ServiceError("Both authenticated account snapshots are required")
            balance_plan = self.executor.plan_max_open(
                snapshot,
                settings,
                self._spot_account,
                self._futures_account,
            )
        effective_amount = min(
            settings.order_amount_krw,
            capital_cap_krw,
            balance_plan.requested_krw,
        )
        if effective_amount < settings.order_amount_krw:
            self._add_activity(
                "Maximum cap",
                f"Entry budget adjusted to current balances: {effective_amount:,.0f} KRW",
            )
            return replace(settings, order_amount_krw=effective_amount)
        return settings

    def get_trade_logs(self, limit: int = 100) -> list[dict[str, Any]]:
        with self._lock:
            return [asdict(item) for item in self.trade_log_store.load(limit=limit)]

    def get_performance(self, limit: int = 500) -> dict[str, Any]:
        with self._lock:
            trades = self.trade_log_store.load(limit=limit)
        closes = None
        benchmark_error = None
        if has_actual_trades(trades):
            try:
                closes = self.benchmark.fetch_closes()
            except Exception as exc:
                benchmark_error = self._safe_error(exc)
        return build_performance_report(
            trades,
            benchmark_closes=closes,
            benchmark_error=benchmark_error,
        )

    def _capture_account_equity(self, snapshot: MarketSnapshot) -> AccountEquitySnapshot:
        spot = self.bithumb.fetch_account(snapshot.symbol)
        futures = self.binance.fetch_account(snapshot.symbol)
        with self._lock:
            self._spot_account = spot
            self._futures_account = futures
        bithumb_equity_krw = spot.krw_total + spot.asset_total * snapshot.bithumb.bid
        total_equity_krw = bithumb_equity_krw + futures.usdt_total * snapshot.usd_krw.last
        return AccountEquitySnapshot(
            timestamp=datetime.now(timezone.utc).isoformat(),
            bithumb_equity_krw=bithumb_equity_krw,
            binance_equity_usdt=futures.usdt_total,
            usd_krw=snapshot.usd_krw.last,
            total_equity_krw=total_equity_krw,
        )

    def _market_dict(self, market: MarketSnapshot | None) -> dict[str, Any] | None:
        if not market:
            return None
        return {
            "symbol": market.symbol,
            "timestamp": market.timestamp.isoformat(),
            "binance": asdict(market.binance),
            "bithumb": asdict(market.bithumb),
            "usd_krw": asdict(market.usd_krw),
            "usdt_krw": asdict(market.usdt_krw) if market.usdt_krw else None,
            "fx_source": market.fx_source,
            "fx_as_of": market.fx_as_of.isoformat(),
            "fx_is_fallback": market.fx_is_fallback,
            "usdt_fx_gap_pct": market.usdt_fx_gap_pct,
            "kimp_pct": market.kimp_pct,
            "entry_kimp_pct": market.entry_kimp_pct,
            "exit_kimp_pct": market.exit_kimp_pct,
        }

    def _pnl(self, market: MarketSnapshot | None) -> PnlBreakdown | None:
        position = self._position
        if not market or not position.is_open or not position.hedge_verified:
            return None
        if not all(
            (
                position.entry_bithumb_krw,
                position.entry_binance_usdt,
                position.entry_usd_krw,
            )
        ):
            return None
        fee_rate = self.settings.estimated_fee_bps_per_leg / 10_000
        turnover = position.size * (
            position.entry_bithumb_krw
            + market.bithumb.bid
            + (position.entry_binance_usdt * position.entry_usd_krw)
            + (market.binance.ask * market.usd_krw.last)
        )
        return calculate_pnl(
            size=position.size,
            entry_bithumb_krw=position.entry_bithumb_krw,
            entry_binance_usdt=position.entry_binance_usdt,
            entry_usd_krw=position.entry_usd_krw,
            current_bithumb_krw=market.bithumb.bid,
            current_binance_usdt=market.binance.ask,
            current_usd_krw=market.usd_krw.last,
            estimated_fees_krw=turnover * fee_rate,
        )

    def _build_trade_log(
        self,
        snapshot: MarketSnapshot,
        result: CloseExecution,
        position: PositionState,
        reason: str,
        *,
        balance_after: AccountEquitySnapshot | None = None,
    ) -> TradeLog:
        closed_at = datetime.now(timezone.utc).isoformat()
        bithumb_price = result.bithumb_fill_price or snapshot.bithumb.bid
        binance_price = result.binance_fill_price or snapshot.binance.ask
        entry_bithumb = position.entry_bithumb_krw or snapshot.bithumb.bid
        entry_binance = position.entry_binance_usdt or snapshot.binance.ask
        entry_fx = position.entry_usd_krw or snapshot.usd_krw.last
        leverage = position.entry_leverage or self.settings.leverage
        fee_rate = self.settings.estimated_fee_bps_per_leg / 10_000
        turnover = result.closed_size * (
            entry_bithumb
            + bithumb_price
            + (entry_binance * entry_fx)
            + (binance_price * snapshot.usd_krw.last)
        )
        pnl = calculate_pnl(
            size=result.closed_size,
            entry_bithumb_krw=entry_bithumb,
            entry_binance_usdt=entry_binance,
            entry_usd_krw=entry_fx,
            current_bithumb_krw=bithumb_price,
            current_binance_usdt=binance_price,
            current_usd_krw=snapshot.usd_krw.last,
            estimated_fees_krw=turnover * fee_rate,
        )
        capital_krw = result.closed_size * (entry_bithumb + (entry_binance * entry_fx / leverage))
        entry_kimp = position.entry_kimp_pct
        if entry_kimp is None:
            entry_kimp = calculate_kimp_pct(entry_bithumb, entry_binance, entry_fx)
        actual_pnl = None
        roe_pct = None
        if position.balance_baseline_total_krw is not None and balance_after is not None:
            actual_pnl = balance_after.total_equity_krw - position.balance_baseline_total_krw
            if position.balance_baseline_total_krw > 0:
                roe_pct = actual_pnl / position.balance_baseline_total_krw * 100
        return TradeLog(
            id=uuid4().hex,
            symbol=snapshot.symbol,
            mode="live" if result.live else "simulation",
            opened_at=position.opened_at or closed_at,
            closed_at=closed_at,
            close_reason=reason,
            size=result.closed_size,
            residual_size=result.residual_size,
            leverage=leverage,
            entry_bithumb_krw=entry_bithumb,
            exit_bithumb_krw=bithumb_price,
            entry_binance_usdt=entry_binance,
            exit_binance_usdt=binance_price,
            entry_kimp_pct=entry_kimp,
            exit_kimp_pct=calculate_kimp_pct(
                bithumb_price,
                binance_price,
                snapshot.usd_krw.last,
            ),
            entry_usd_krw=entry_fx,
            exit_usd_krw=snapshot.usd_krw.last,
            capital_krw=capital_krw,
            spot_pnl_krw=pnl.spot_pnl_krw,
            futures_pnl_usdt=pnl.futures_pnl_usdt,
            futures_pnl_krw=pnl.futures_pnl_krw,
            gross_pnl_krw=pnl.gross_pnl_krw,
            estimated_fees_krw=pnl.estimated_fees_krw,
            net_pnl_krw=pnl.net_pnl_krw,
            return_pct=(pnl.net_pnl_krw / capital_krw * 100 if capital_krw else 0.0),
            entry_estimated=position.entry_estimated,
            balance_before_at=position.balance_baseline_at,
            balance_after_at=balance_after.timestamp if balance_after else None,
            balance_before_bithumb_krw=position.balance_baseline_bithumb_krw,
            balance_after_bithumb_krw=(balance_after.bithumb_equity_krw if balance_after else None),
            balance_before_binance_usdt=position.balance_baseline_binance_usdt,
            balance_after_binance_usdt=(
                balance_after.binance_equity_usdt if balance_after else None
            ),
            balance_before_usd_krw=position.balance_baseline_usd_krw,
            balance_after_usd_krw=balance_after.usd_krw if balance_after else None,
            balance_before_total_krw=position.balance_baseline_total_krw,
            balance_after_total_krw=(balance_after.total_equity_krw if balance_after else None),
            actual_pnl_krw=actual_pnl,
            roe_pct=roe_pct,
            pnl_source=("account_balance" if actual_pnl is not None else "model_estimate"),
        )

    def _set_automation_state(self, enabled: bool, reason: str) -> None:
        if self._automation_enabled == enabled:
            return
        self._automation_enabled = enabled
        self._last_hourly_notification_at = time.monotonic() if enabled else None
        self._add_activity(
            "Automation", "Strategy evaluation enabled" if enabled else "Strategy paused"
        )
        self._notify(self._format_automation_notification(enabled, reason))

    def _maybe_send_hourly_status(self, snapshot: MarketSnapshot) -> None:
        if not self._automation_enabled:
            return
        now = time.monotonic()
        last_sent = self._last_hourly_notification_at
        if last_sent is not None and now - last_sent < TELEGRAM_STATUS_INTERVAL_SECONDS:
            return
        self._last_hourly_notification_at = now
        self._notify(self._format_hourly_status(snapshot))

    @staticmethod
    def _html(value: object) -> str:
        return escape(str(value), quote=False)

    @classmethod
    def _html_line(cls, label: str, value: object) -> str:
        return f"• <b>{cls._html(label)}</b>  <code>{cls._html(value)}</code>"

    @classmethod
    def _html_pre(cls, *lines: str) -> str:
        return f"<pre>{cls._html(chr(10).join(lines))}</pre>"

    def _format_service_event(self, event: str) -> str:
        mode = "LIVE" if self.config.trading.live_trading else "SIMULATION"
        automation = "ON" if self._automation_enabled else "OFF"
        return (
            f"🤖 <b>KIMP BOT · {self._html(event)}</b>\n"
            f"<code>{mode} · {self._html(self.settings.symbol)} · AUTO {automation}</code>\n\n"
            "💰 <b>운영 한도</b>\n"
            f"{self._html_line('최대 자본', f'{self.config.risk.max_experiment_krw:,.0f} KRW')}\n\n"
            f"🕒 <code>{self._now_text()}</code>"
        )

    def _format_automation_notification(self, enabled: bool, reason: str) -> str:
        title = "🟢 <b>자동매매 · ON</b>" if enabled else "⚪️ <b>자동매매 · OFF</b>"
        mode = "LIVE" if self.config.trading.live_trading else "SIMULATION"
        lines = [
            title,
            f"<code>{mode} · {self._html(self.settings.symbol)}</code>",
            "",
            "🎯 <b>전략 설정</b>",
            self._html_line("변경 사유", reason),
            self._html_pre(
                f"진입  ≤ {self.settings.entry_kimp_below_pct:.3f}%",
                f"청산  ≥ {self.settings.exit_kimp_above_pct:.3f}%",
            ),
        ]
        if self._market:
            lines.extend(
                [
                    "",
                    "📊 <b>현재 김프</b>",
                    self._html_pre(
                        f"현재  {self._market.kimp_pct:+.3f}%",
                        f"진입  {self._market.entry_kimp_pct:+.3f}%",
                        f"청산  {self._market.exit_kimp_pct:+.3f}%",
                    ),
                ]
            )
        lines.extend(["", f"🕒 <code>{self._now_text()}</code>"])
        return "\n".join(lines)

    def _format_hourly_status(self, snapshot: MarketSnapshot) -> str:
        lines = [
            "⏱ <b>AUTO TRADING · 1시간 리포트</b>",
            f"<code>{self._html(snapshot.symbol)} · AUTO ON</code>",
            "",
            "📊 <b>김치 프리미엄</b>",
            self._html_pre(
                f"현재 김프  {snapshot.kimp_pct:+.3f}%  (last)",
                f"진입 김프  {snapshot.entry_kimp_pct:+.3f}%  (ask / bid)",
                f"청산 김프  {snapshot.exit_kimp_pct:+.3f}%  (bid / ask)",
            ),
            "",
            "💹 <b>시장 가격</b>",
            self._html_pre(
                f"Bithumb   {snapshot.bithumb.last:,.4f} KRW",
                f"Binance   {snapshot.binance.last:,.6f} USDT",
                f"USD/KRW   {snapshot.usd_krw.last:,.2f}",
            ),
            self._html_line("환율 소스", snapshot.fx_source),
        ]
        if snapshot.usdt_krw:
            lines.append(
                self._html_line(
                    "USDT/KRW",
                    f"{snapshot.usdt_krw.last:,.2f} · FX 괴리 {snapshot.usdt_fx_gap_pct:+.3f}%",
                )
            )
        lines.extend(["", "📦 <b>포지션</b>"])
        if self._position.is_open:
            entry_kimp = self._position.entry_kimp_pct
            entry_kimp_text = f"{entry_kimp:.3f}%" if entry_kimp is not None else "N/A"
            lines.extend(
                [
                    self._html_line(
                        "보유",
                        f"{self._position.size:g} {snapshot.symbol} · 진입 {entry_kimp_text}",
                    )
                ]
            )
            pnl = self._pnl(snapshot)
            if pnl:
                lines.append(
                    self._html_pre(
                        f"총손익    {pnl.gross_pnl_krw:+,.0f} KRW",
                        f"수수료    {pnl.estimated_fees_krw:,.0f} KRW",
                        f"순손익    {pnl.net_pnl_krw:+,.0f} KRW",
                    )
                )
        else:
            lines.append("<code>포지션 없음</code>")
        balance_lines = []
        if self._spot_account:
            balance_lines.append(f"Bithumb   {self._spot_account.krw_free:,.0f} KRW")
        if self._futures_account:
            balance_lines.append(f"Binance   {self._futures_account.usdt_free:,.2f} USDT")
        if balance_lines:
            lines.extend(["", "💰 <b>가용 잔고</b>", self._html_pre(*balance_lines)])
        lines.extend(
            [
                "",
                self._html_line(
                    "오늘 진입",
                    f"{self._roll_daily_counter()} / {self.config.risk.max_daily_entries}",
                ),
                f"🕒 <code>{self._timestamp_text(snapshot.timestamp)}</code>",
            ]
        )
        return "\n".join(lines)

    def _format_open_notification(
        self,
        snapshot: MarketSnapshot,
        result: OpenExecution,
        position: PositionState,
    ) -> str:
        mode = "LIVE" if result.live else "SIMULATION"
        price_note = "시세 기반 추정" if result.entry_estimated else "거래소 체결가"
        spot_notional = result.matched_size * result.bithumb_fill_price
        futures_notional = result.matched_size * result.binance_fill_price
        entry_kimp = position.entry_kimp_pct
        entry_kimp_text = f"{entry_kimp:+.3f}%" if entry_kimp is not None else "N/A"
        return (
            "✅ <b>KIMP hedge 체결</b>\n"
            f"<code>{mode} · {self._html(snapshot.symbol)} · {result.matched_size:g}</code>\n\n"
            "📌 <b>체결 요약</b>\n"
            f"{self._html_line('진입 김프', entry_kimp_text)}\n"
            f"{self._html_line('가격 기준', price_note)}\n\n"
            "🏦 <b>Bithumb · Spot BUY</b>\n"
            f"{self._html_line('체결가', f'{result.bithumb_fill_price:,.4f} KRW')}\n"
            f"{self._html_line('체결금액', f'{spot_notional:,.0f} KRW')}\n\n"
            "🌐 <b>Binance · Futures SHORT</b>\n"
            f"{self._html_line('체결가', f'{result.binance_fill_price:,.6f} USDT')}\n"
            f"{self._html_line('명목금액', f'{futures_notional:,.4f} USDT')}\n"
            f"{self._html_line('레버리지', f'{result.plan.leverage}x')}\n\n"
            "💰 <b>자본</b>\n"
            f"{self._html_line('USD/KRW', f'{snapshot.usd_krw.last:,.2f}')}\n"
            f"{self._html_line('예상 투입자본', f'{result.plan.maximum_committed_capital_krw:,.0f} KRW')}\n\n"
            "🧾 <b>주문 ID</b>\n"
            f"{self._html_line('Spot', result.spot_order_id)}\n"
            f"{self._html_line('Futures', result.futures_order_id)}\n\n"
            f"🕒 <code>{self._now_text()}</code>"
        )

    def _format_liquidation_risk_notification(
        self,
        risk: BinanceLiquidationRisk,
        action: str,
    ) -> str:
        title = (
            "🚨 <b>Binance 청산 위험 · 강제청산 기준</b>"
            if risk.level == "critical"
            else "⚠️ <b>Binance 청산 위험 경고</b>"
        )
        liquidation_distance = (
            f"{risk.liquidation_distance_pct:.2f}%"
            if risk.liquidation_distance_pct is not None
            else "N/A"
        )
        margin_ratio = (
            f"{risk.margin_ratio_pct:.2f}%" if risk.margin_ratio_pct is not None else "N/A"
        )
        maintenance_margin = (
            f"{risk.maintenance_margin_usdt:.4f} USDT"
            if risk.maintenance_margin_usdt is not None
            else "N/A"
        )
        short_roe = f"{risk.short_roe_pct:+.2f}%" if risk.short_roe_pct is not None else "N/A"
        trigger_labels = {
            "liquidation_distance": "청산가 거리",
            "margin_ratio": "증거금률",
            "short_roe": "숏 ROE",
        }
        triggers = ", ".join(trigger_labels.get(item, item) for item in risk.triggers)
        return (
            f"{title}\n"
            f"<code>{self._html(self.settings.symbol)} · {risk.level.upper()}</code>\n\n"
            "📉 <b>Binance 포지션 위험 지표</b>\n"
            f"{self._html_line('청산가 거리', liquidation_distance)}\n"
            f"{self._html_line('증거금률', margin_ratio)}\n"
            f"{self._html_line('유지증거금', maintenance_margin)}\n"
            f"{self._html_line('숏 ROE', short_roe)}\n"
            f"{self._html_line('발동 기준', triggers)}\n\n"
            f"{self._html_line('조치', action)}\n\n"
            f"🕒 <code>{self._now_text()}</code>"
        )

    def _format_close_notification(
        self,
        snapshot: MarketSnapshot,
        result: CloseExecution,
        position: PositionState,
        reason: str,
        trade_log: TradeLog,
    ) -> str:
        bithumb_price = result.bithumb_fill_price or snapshot.bithumb.bid
        binance_price = result.binance_fill_price or snapshot.binance.ask
        entry_bithumb = position.entry_bithumb_krw or snapshot.bithumb.bid
        entry_binance = position.entry_binance_usdt or snapshot.binance.ask
        entry_fx = position.entry_usd_krw or snapshot.usd_krw.last
        fee_rate = self.settings.estimated_fee_bps_per_leg / 10_000
        turnover = result.closed_size * (
            entry_bithumb
            + bithumb_price
            + (entry_binance * entry_fx)
            + (binance_price * snapshot.usd_krw.last)
        )
        pnl = calculate_pnl(
            size=result.closed_size,
            entry_bithumb_krw=entry_bithumb,
            entry_binance_usdt=entry_binance,
            entry_usd_krw=entry_fx,
            current_bithumb_krw=bithumb_price,
            current_binance_usdt=binance_price,
            current_usd_krw=snapshot.usd_krw.last,
            estimated_fees_krw=turnover * fee_rate,
        )
        close_kimp = calculate_kimp_pct(
            bithumb_price,
            binance_price,
            snapshot.usd_krw.last,
        )
        entry_kimp = position.entry_kimp_pct
        if entry_kimp is None:
            entry_kimp = calculate_kimp_pct(entry_bithumb, entry_binance, entry_fx)
        reason_label = {
            "manual": "수동 청산",
            "close": "목표 김프 도달",
            "stop_loss": "손절 기준 도달",
            "liquidation_risk": "Binance 청산 위험 강제청산",
        }.get(reason, reason)
        residual = "부분 청산" if result.residual_size > 0 else "전량 청산"
        residual_block = ""
        if result.residual_size > 0:
            residual_block = (
                f"{self._html_line('Bithumb 현물 잔여', f'{result.spot_residual_size:g} {snapshot.symbol}')}\n"
                f"{self._html_line('Binance 숏 잔여', f'{result.short_residual_size:g} {snapshot.symbol}')}\n"
            )
        pnl_block = self._html_pre(
            f"현물         {pnl.spot_pnl_krw:+,.0f} KRW",
            (f"선물         {pnl.futures_pnl_krw:+,.0f} KRW  ({pnl.futures_pnl_usdt:+,.4f} USDT)"),
            f"총손익       {pnl.gross_pnl_krw:+,.0f} KRW",
            f"예상 수수료  {pnl.estimated_fees_krw:,.0f} KRW",
            f"예상 순손익  {pnl.net_pnl_krw:+,.0f} KRW",
        )
        actual_block = ""
        if trade_log.actual_pnl_krw is not None and trade_log.roe_pct is not None:
            actual_block = (
                "💳 <b>실제 계좌 잔고 기준</b>\n"
                f"{self._html_line('거래 전 총 평가잔고', f'{trade_log.balance_before_total_krw:,.0f} KRW')}\n"
                f"{self._html_line('거래 후 총 평가잔고', f'{trade_log.balance_after_total_krw:,.0f} KRW')}\n"
                f"{self._html_line('실제 수익', f'{trade_log.actual_pnl_krw:+,.0f} KRW')}\n"
                f"{self._html_line('ROE', f'{trade_log.roe_pct:+.4f}%')}\n\n"
            )
        risk_block = ""
        if reason == "liquidation_risk" and self._liquidation_risk is not None:
            risk = self._liquidation_risk
            risk_block = (
                "🚨 <b>강제청산 발동 지표</b>\n"
                f"{self._html_line('청산가 거리', self._risk_pct(risk.liquidation_distance_pct))}\n"
                f"{self._html_line('증거금률', self._risk_pct(risk.margin_ratio_pct))}\n"
                f"{self._html_line('유지증거금', self._risk_usdt(risk.maintenance_margin_usdt))}\n"
                f"{self._html_line('숏 ROE', self._risk_pct(risk.short_roe_pct, signed=True))}\n\n"
            )
        return (
            "🏁 <b>KIMP hedge 청산</b>\n"
            f"<code>{'LIVE' if result.live else 'SIMULATION'} · "
            f"{self._html(snapshot.symbol)} · {result.closed_size:g}</code>\n\n"
            "🎯 <b>청산 결과</b>\n"
            f"{self._html_line('사유', reason_label)}\n"
            f"{self._html_line('상태', residual)}\n"
            f"{self._html_line('청산 수량', f'{result.closed_size:g} {snapshot.symbol}')}\n"
            f"{residual_block}\n"
            f"{risk_block}"
            "📊 <b>김치 프리미엄</b>\n"
            f"{self._html_line('진입 → 청산 김프', f'{entry_kimp:+.3f}% → {close_kimp:+.3f}%')}\n\n"
            "💱 <b>청산 체결가</b>\n"
            f"{self._html_line('Bithumb 매도 체결가', f'{bithumb_price:,.4f} KRW')}\n"
            f"{self._html_line('Binance 숏 청산가', f'{binance_price:,.6f} USDT')}\n\n"
            f"{actual_block}"
            "💰 <b>예상 손익</b>\n"
            f"{pnl_block}\n\n"
            f"🕒 <code>{self._now_text()}</code>"
        )

    @staticmethod
    def _risk_pct(value: float | None, *, signed: bool = False) -> str:
        if value is None:
            return "N/A"
        return f"{value:+.2f}%" if signed else f"{value:.2f}%"

    @staticmethod
    def _risk_usdt(value: float | None) -> str:
        return "N/A" if value is None else f"{value:.4f} USDT"

    def _record_error(self, source: str, error: Exception | str) -> None:
        message = self._safe_error(error)
        error_type = error.__class__.__name__ if isinstance(error, Exception) else "ServiceError"
        with self._lock:
            previous = self._errors.get(source)
            self._errors[source] = message
        if previous == message:
            return
        lines = [
            "🚨 <b>KIMP bot 오류</b>",
            f"<code>AUTO {'ON' if self._automation_enabled else 'OFF'}</code>",
            "",
            "🔎 <b>오류 정보</b>",
            self._html_line("영역", source),
            self._html_line("유형", error_type),
            f"<blockquote>{self._html(message)}</blockquote>",
        ]
        if self._market:
            lines.extend(
                [
                    "📊 <b>발생 시점 시장</b>",
                    self._html_line(
                        "김프 / 심볼",
                        f"{self._market.kimp_pct:+.3f}% · {self._market.symbol}",
                    ),
                ]
            )
        else:
            lines.extend(["📊 <b>발생 시점 시장</b>", "<code>데이터 준비 전</code>"])
        lines.extend(["", f"🕒 <code>{self._now_text()}</code>"])
        self._notify("\n".join(lines))

    def _clear_error(self, source: str) -> None:
        with self._lock:
            self._errors.pop(source, None)

    def _notify(self, message: str) -> None:
        try:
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

    @staticmethod
    def _timestamp_text(value: datetime) -> str:
        return value.astimezone(SEOUL_TIMEZONE).strftime("%Y-%m-%d %H:%M:%S KST")

    @classmethod
    def _now_text(cls) -> str:
        return cls._timestamp_text(datetime.now(timezone.utc))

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
        ):
            secret = os.getenv(variable)
            if secret:
                message = message.replace(secret, "<redacted>")
        return message or (
            exc.__class__.__name__ if isinstance(exc, Exception) else "Unknown error"
        )
