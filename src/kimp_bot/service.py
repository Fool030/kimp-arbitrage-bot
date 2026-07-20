from __future__ import annotations

from collections import deque
from dataclasses import asdict, replace
from datetime import date, datetime, timezone
import os
import re
import threading
import time
from typing import Any

from kimp_bot.config import AppConfig, _validate
from kimp_bot.core import (
    Action,
    MarketSnapshot,
    PnlBreakdown,
    Quote,
    StrategyThresholds,
    calculate_pnl,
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
from kimp_bot.state import PositionState, PositionStore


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
        private_api_enabled: bool | None = None,
    ) -> None:
        self.config = _validate(config)
        self.settings = self.config.trading
        self.bithumb = bithumb or BithumbSpotClient()
        self.binance = binance or BinanceFuturesClient()
        self.fx = fx or UsdKrwFxClient()
        self.store = store or PositionStore()
        self.executor = Executor(self.bithumb, self.binance, config.trading.live_trading)
        keys = private_api_keys_configured()
        self.private_api_enabled = (
            all(keys.values()) if private_api_enabled is None else private_api_enabled
        )
        self.keys_configured = keys

        self._lock = threading.RLock()
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._market: MarketSnapshot | None = None
        self._spot_account: SpotAccount | None = None
        self._futures_account: FuturesAccount | None = None
        self._position = self.store.load() or PositionState(symbol=self.settings.symbol)
        if self._position.symbol != self.settings.symbol:
            self._position = PositionState(symbol=self.settings.symbol)
        self._automation_enabled = self.settings.auto_trade
        self._session_armed = False
        self._trade_in_progress = False
        self._last_update: str | None = None
        self._last_action = Action.HOLD
        self._errors: dict[str, str] = {}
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
            self._stop_event.clear()
            self._thread = threading.Thread(
                target=self._run, name="kimp-market-poller", daemon=True
            )
            self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        thread = self._thread
        if thread and thread.is_alive():
            thread.join(timeout=5)

    def _run(self) -> None:
        while not self._stop_event.is_set():
            started = time.monotonic()
            try:
                self.poll_once()
            except Exception as exc:
                with self._lock:
                    self._errors["system"] = self._safe_error(exc)
            elapsed = time.monotonic() - started
            delay = max(self.settings.poll_interval_seconds - elapsed, 0.2)
            self._stop_event.wait(delay)

    def poll_once(self, *, evaluate: bool = True) -> MarketSnapshot:
        symbol = self.settings.symbol
        try:
            binance_quote = self.binance.fetch_quote(symbol)
            with self._lock:
                self._errors.pop("binance_market", None)
        except Exception as exc:
            with self._lock:
                self._errors["binance_market"] = self._safe_error(exc)
            raise
        try:
            bithumb_quote = self.bithumb.fetch_quote(symbol)
            with self._lock:
                self._errors.pop("bithumb_market", None)
        except Exception as exc:
            with self._lock:
                self._errors["bithumb_market"] = self._safe_error(exc)
            raise

        try:
            fx_rate = self.fx.fetch_usd_krw()
            usd_krw_quote = Quote(bid=fx_rate.rate, ask=fx_rate.rate, last=fx_rate.rate)
            with self._lock:
                self._errors.pop("fx", None)
        except Exception as exc:
            with self._lock:
                self._errors["fx"] = self._safe_error(exc)
            raise

        usdt_krw_quote = None
        try:
            usdt_krw_quote = self.bithumb.fetch_usdt_krw_quote()
            with self._lock:
                self._errors.pop("stablecoin_market", None)
        except Exception as exc:
            with self._lock:
                self._errors["stablecoin_market"] = self._safe_error(exc)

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

        if self.private_api_enabled:
            self._refresh_accounts(symbol)
        else:
            with self._lock:
                self._errors["accounts"] = "Private API keys are not configured"

        with self._lock:
            self._reconcile_external_position(snapshot)
            if evaluate:
                self._evaluate_strategy(snapshot)
        return snapshot

    def _refresh_accounts(self, symbol: str) -> None:
        try:
            spot = self.bithumb.fetch_account(symbol)
            with self._lock:
                self._spot_account = spot
                self._errors.pop("bithumb_account", None)
        except Exception as exc:
            with self._lock:
                self._spot_account = None
                self._errors["bithumb_account"] = self._safe_error(exc)
        try:
            futures = self.binance.fetch_account(symbol)
            with self._lock:
                self._futures_account = futures
                self._errors.pop("binance_account", None)
        except Exception as exc:
            with self._lock:
                self._futures_account = None
                self._errors["binance_account"] = self._safe_error(exc)

    def _reconcile_external_position(self, snapshot: MarketSnapshot) -> None:
        if self._position.managed:
            self._reconcile_managed_position()
            return
        spot_size = self._spot_account.asset_total if self._spot_account else 0.0
        short_position = self._futures_account.position if self._futures_account else None
        short_size = (
            short_position.base_size
            if short_position is not None and short_position.side == "short"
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
            if short_position:
                self._position.foreign_quote_currency = short_position.quote_currency
            return

        average_buy = self._spot_account.average_buy_price_krw if self._spot_account else None
        short_entry = short_position.entry_price_usdt if short_position else None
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
            foreign_quote_currency=(short_position.quote_currency if short_position else "USDT"),
        )
        external.spot_size = spot_size
        external.short_size = short_size
        if self._position.source != "external":
            self._add_activity(
                "Position detected",
                (
                    f"Observe-only hedge: {matched_size:g} {snapshot.symbol}"
                    if matched_size > 0
                    else f"Unpaired account exposure: {detected_size:g} {snapshot.symbol}"
                ),
            )
        self._position = external

    def _reconcile_managed_position(self) -> None:
        if self._position.source == "simulation":
            return
        if not self._spot_account or not self._futures_account:
            self._position.hedge_verified = False
            self._automation_enabled = False
            self._errors["position_sync"] = "Managed hedge could not be verified on both exchanges"
            return
        short_position = self._futures_account.position
        actual_short = short_position.base_size if short_position.side == "short" else 0.0
        actual_spot = self._spot_account.asset_total
        tolerance = max(self._position.size * 0.005, 0.000001)
        verified = (
            actual_spot + tolerance >= self._position.size
            and actual_short + tolerance >= self._position.size
        )
        self._position.spot_size = actual_spot
        self._position.short_size = actual_short
        self._position.hedge_verified = verified
        self._position.foreign_quote_currency = short_position.quote_currency
        if verified:
            self._errors.pop("position_sync", None)
        else:
            self._automation_enabled = False
            self._errors["position_sync"] = (
                "Managed hedge differs from exchange balances; automation was stopped"
            )

    def _thresholds(self) -> StrategyThresholds:
        return StrategyThresholds(
            entry_kimp_below_pct=self.settings.entry_kimp_below_pct,
            exit_kimp_above_pct=self.settings.exit_kimp_above_pct,
            stop_loss_kimp_below_pct=self.settings.stop_loss_kimp_below_pct,
            stop_loss_enabled=self.settings.stop_loss_enabled,
        )

    def _evaluate_strategy(self, snapshot: MarketSnapshot) -> None:
        has_position = self._position.is_open
        self._last_action = decide_action(
            snapshot.entry_kimp_pct,
            snapshot.exit_kimp_pct,
            has_position,
            self._thresholds(),
        )
        if not self._automation_enabled or self._trade_in_progress:
            return
        if self.config.trading.live_trading and not self._session_armed:
            return
        if self._position.source == "external":
            return
        if self._last_action is Action.OPEN:
            if self._roll_daily_counter() >= self.config.risk.max_daily_entries:
                self._errors["risk"] = "Daily entry limit reached"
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
            self._add_activity("Live session", "Order placement armed for this process only")

    def disarm_session(self) -> None:
        with self._lock:
            self._session_armed = False
            self._automation_enabled = False
            self._add_activity("Live session", "Disarmed; automation stopped")

    def set_automation(self, enabled: bool) -> None:
        with self._lock:
            if enabled and self.config.trading.live_trading and not self._session_armed:
                raise ServiceError("Arm the live session before enabling automation")
            self._automation_enabled = bool(enabled)
            self._add_activity(
                "Automation", "Strategy evaluation enabled" if enabled else "Strategy paused"
            )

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
            capital_cap_changed = (
                validated.risk.max_experiment_krw != self.config.risk.max_experiment_krw
            )
            self.config = validated
            self.settings = validated.trading
            self.executor.live_trading = validated.trading.live_trading
            if capital_cap_changed:
                self._session_armed = False
                self._automation_enabled = False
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
            plan = self.executor.plan_open(snapshot, settings, capital_cap_krw)
            if self.config.trading.live_trading:
                self._assert_balances(
                    plan.base_size,
                    plan.maximum_spot_spend_krw,
                    snapshot,
                )
            self._trade_in_progress = True
        try:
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
                source="managed" if result.live else "simulation",
                managed=True,
                entry_estimated=result.entry_estimated,
                hedge_verified=True,
            )
            with self._lock:
                self._position = position
                self.store.save(position)
                self._daily_entries += 1
                self._last_action = Action.OPEN
                self._errors.pop("execution", None)
                self._add_activity("Trade", result.message)
        except Exception as exc:
            with self._lock:
                self._errors["execution"] = self._safe_error(exc)
                self._add_activity("Trade blocked", self._safe_error(exc))
            if isinstance(exc, (ExecutionError, ServiceError)):
                raise
            raise ExecutionError(self._safe_error(exc)) from exc
        finally:
            with self._lock:
                self._trade_in_progress = False

    def close_managed_position(self, *, reason: str = "manual") -> None:
        with self._lock:
            if self._trade_in_progress:
                raise ServiceError("Another trade is already in progress")
            if not self._market:
                raise ServiceError("Market data is not ready")
            if not self._position.is_open or not self._position.managed:
                raise ServiceError("Only a position created by this app can be closed")
            if self.config.trading.live_trading and not self._session_armed:
                raise ServiceError("Live session is not armed")
            if self.config.trading.live_trading and not self._position.hedge_verified:
                raise ServiceError("Managed hedge is not verified on both exchanges")
            snapshot = self._market
            size = self._position.size
            if reason == "manual":
                self._automation_enabled = False
            self._trade_in_progress = True
        try:
            result = self.executor.close_hedged_position(snapshot, size)
            with self._lock:
                if result.residual_size > 0:
                    self._position.size = result.residual_size
                    self._position.spot_size = result.residual_size
                    self._position.short_size = result.residual_size
                    self.store.save(self._position)
                else:
                    self._position.close()
                    self.store.clear()
                self._last_action = Action.CLOSE
                self._errors.pop("execution", None)
                self._add_activity("Trade", f"{result.message} · {reason}")
        except Exception as exc:
            with self._lock:
                self._errors["execution"] = self._safe_error(exc)
                self._add_activity("Manual attention", self._safe_error(exc))
            if isinstance(exc, (ExecutionError, ServiceError)):
                raise
            raise ExecutionError(self._safe_error(exc)) from exc
        finally:
            with self._lock:
                self._trade_in_progress = False

    def _assert_balances(
        self,
        base_size: float,
        spot_spend_krw: float,
        snapshot: MarketSnapshot,
    ) -> None:
        if not self._spot_account or not self._futures_account:
            raise ServiceError("Both authenticated account snapshots are required")
        required_krw = max(spot_spend_krw, self.config.risk.min_krw_balance)
        if self._spot_account.krw_free < required_krw:
            raise ServiceError(
                f"Bithumb free balance is below the required {required_krw:,.0f} KRW"
            )
        margin_usdt = (base_size * snapshot.binance.ask / self.settings.leverage) * 1.05
        required_usdt = max(margin_usdt, self.config.risk.min_usdt_balance)
        if self._futures_account.usdt_free < required_usdt:
            raise ServiceError(
                f"Binance free balance is below the required {required_usdt:,.2f} USDT"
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
                    "daily_entries": self._roll_daily_counter(),
                    "max_daily_entries": self.config.risk.max_daily_entries,
                    "arm_phrase": self._arm_phrase(),
                    "external_positions_observe_only": True,
                },
                "activity": list(self._activity),
            }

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

    def _add_activity(self, label: str, message: str) -> None:
        self._activity.appendleft(
            {
                "time": datetime.now(timezone.utc).isoformat(),
                "label": label,
                "message": message,
            }
        )

    def _arm_phrase(self) -> str:
        return f"ARM {self.config.risk.max_experiment_krw:g} KRW"

    @staticmethod
    def _safe_error(exc: Exception) -> str:
        message = str(exc).replace("\n", " ")[:320]
        message = re.sub(r"(signature=)[^&\s]+", r"\1<redacted>", message)
        for variable in (
            "BITHUMB_API_KEY",
            "BITHUMB_API_SECRET",
            "BINANCE_API_KEY",
            "BINANCE_API_SECRET",
        ):
            secret = os.getenv(variable)
            if secret:
                message = message.replace(secret, "<redacted>")
        return message or exc.__class__.__name__
