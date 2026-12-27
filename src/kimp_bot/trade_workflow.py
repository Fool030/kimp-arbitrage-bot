from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime, timezone

from kimp_bot.config import TradingConfig
from kimp_bot.core import MarketSnapshot
from kimp_bot.execution import CloseExecution, Executor, OpenExecution
from kimp_bot.exchanges import (
    BinanceFuturesClient,
    BithumbSpotClient,
    FuturesAccount,
    SpotAccount,
)
from kimp_bot.position_reconciliation import is_usdt_futures_market
from kimp_bot.risk import (
    FUTURES_MARGIN_BUFFER_RATE,
    ROUND_TRIP_FEE_SIDES,
    SPOT_ORDER_BUFFER_RATE,
    OpenOrderPlan,
)
from kimp_bot.state import (
    AccountEquitySnapshot,
    PositionState,
    PositionStore,
    TradeLog,
    TradeLogStore,
)
from kimp_bot.trade_reporting import build_trade_log


class TradeWorkflowError(RuntimeError):
    pass


@dataclass(frozen=True)
class OpenTradeRequest:
    snapshot: MarketSnapshot
    settings: TradingConfig
    capital_cap_krw: float
    maximum_cap_armed: bool
    spot_account: SpotAccount | None
    futures_account: FuturesAccount | None
    min_krw_balance: float
    min_usdt_balance: float


@dataclass(frozen=True)
class OpenTradeOutcome:
    execution: OpenExecution
    position: PositionState
    spot_account: SpotAccount | None
    futures_account: FuturesAccount | None
    adjusted_entry_budget_krw: float | None = None


@dataclass(frozen=True)
class CloseTradeRequest:
    snapshot: MarketSnapshot
    size: float
    position: PositionState
    reason: str
    settings: TradingConfig
    roe_initial_capital_krw: float | None = None


@dataclass(frozen=True)
class CloseTradeOutcome:
    execution: CloseExecution
    position_after: PositionState
    trade_log: TradeLog
    balance_after: AccountEquitySnapshot | None
    spot_account: SpotAccount | None
    futures_account: FuturesAccount | None
    balance_error: Exception | None = None


class ManagedTradeWorkflow:
    """Perform exchange and persistence work without touching service runtime state."""

    def __init__(
        self,
        *,
        bithumb: BithumbSpotClient,
        binance: BinanceFuturesClient,
        position_store: PositionStore,
        trade_log_store: TradeLogStore,
    ) -> None:
        self.bithumb = bithumb
        self.binance = binance
        self.position_store = position_store
        self.trade_log_store = trade_log_store

    def perform_open(
        self,
        request: OpenTradeRequest,
        executor: Executor,
    ) -> OpenTradeOutcome:
        settings = request.settings
        spot_account = request.spot_account
        futures_account = request.futures_account
        balance_before = None
        if settings.live_trading:
            balance_before, spot_account, futures_account = self._capture_account_equity(
                request.snapshot
            )
            if balance_before.total_equity_krw <= 0:
                raise TradeWorkflowError(
                    "Total account equity must be positive before a live trade"
                )

        adjusted_entry_budget = None
        if request.maximum_cap_armed:
            if spot_account is None or futures_account is None:
                raise TradeWorkflowError("Both authenticated account snapshots are required")
            balance_plan = executor.plan_max_open(
                request.snapshot,
                settings,
                spot_account,
                futures_account,
            )
            effective_amount = min(
                settings.order_amount_krw,
                request.capital_cap_krw,
                balance_plan.requested_krw,
            )
            if effective_amount < settings.order_amount_krw:
                settings = replace(settings, order_amount_krw=effective_amount)
                adjusted_entry_budget = effective_amount

        plan = executor.plan_open(
            request.snapshot,
            settings,
            request.capital_cap_krw,
        )
        if settings.live_trading:
            self.validate_open_balances(
                plan,
                request.snapshot,
                settings=settings,
                spot_account=spot_account,
                futures_account=futures_account,
                min_krw_balance=request.min_krw_balance,
                min_usdt_balance=request.min_usdt_balance,
            )
        execution = executor.open_hedged_position(
            request.snapshot,
            settings,
            request.capital_cap_krw,
        )
        position = PositionState(symbol=request.snapshot.symbol)
        position.open(
            size=execution.matched_size,
            bithumb_price=execution.bithumb_fill_price,
            binance_price=execution.binance_fill_price,
            usd_krw=request.snapshot.usd_krw.last,
            leverage=execution.plan.leverage,
            source="managed" if execution.live else "simulation",
            managed=True,
            entry_estimated=execution.entry_estimated,
            hedge_verified=True,
        )
        if balance_before is not None:
            position.set_balance_baseline(balance_before)
        return OpenTradeOutcome(
            execution=execution,
            position=position,
            spot_account=spot_account,
            futures_account=futures_account,
            adjusted_entry_budget_krw=adjusted_entry_budget,
        )

    def perform_close(
        self,
        request: CloseTradeRequest,
        executor: Executor,
    ) -> CloseTradeOutcome:
        execution = executor.close_hedged_position(request.snapshot, request.size)
        tracked_spot_size = min(
            max(request.position.spot_size, 0.0),
            request.position.size,
        )
        tracked_short_size = min(
            max(request.position.short_size, 0.0),
            request.position.size,
        )
        spot_residual_size = _managed_residual(
            tracked_size=tracked_spot_size,
            requested_size=request.size,
            reported_residual=execution.spot_residual_size,
        )
        short_residual_size = _managed_residual(
            tracked_size=tracked_short_size,
            requested_size=request.size,
            reported_residual=execution.short_residual_size,
        )
        balance_after = None
        spot_account = None
        futures_account = None
        balance_error = None
        if execution.live:
            try:
                balance_after, spot_account, futures_account = self._capture_account_equity(
                    request.snapshot
                )
            except Exception as exc:
                balance_error = exc

        if spot_account is not None:
            spot_residual_size = min(
                spot_residual_size,
                max(spot_account.asset_total, 0.0),
            )
        if futures_account is not None:
            position = futures_account.position
            actual_short_size = (
                position.base_size
                if (
                    is_usdt_futures_market(futures_account, request.snapshot.symbol)
                    and position.side == "short"
                )
                else 0.0
            )
            short_residual_size = min(
                short_residual_size,
                max(actual_short_size, 0.0),
            )
        execution = replace(
            execution,
            spot_residual_size=spot_residual_size,
            short_residual_size=short_residual_size,
        )
        trade_log = build_trade_log(
            snapshot=request.snapshot,
            result=execution,
            position=request.position,
            reason=request.reason,
            estimated_fee_bps_per_leg=request.settings.estimated_fee_bps_per_leg,
            default_leverage=request.settings.leverage,
            balance_after=balance_after,
            roe_initial_capital_krw=request.roe_initial_capital_krw,
        )
        position_after = replace(request.position)
        if execution.residual_size > 0:
            position_after.size = execution.residual_size
            position_after.spot_size = execution.spot_residual_size
            position_after.short_size = execution.short_residual_size
            tolerance = max(execution.residual_size * 0.005, 0.000001)
            position_after.hedge_verified = (
                execution.spot_residual_size + tolerance >= execution.residual_size
                and execution.short_residual_size + tolerance >= execution.residual_size
            )
            if balance_after is not None:
                position_after.set_balance_baseline(balance_after)
        else:
            position_after.close()
        return CloseTradeOutcome(
            execution=execution,
            position_after=position_after,
            trade_log=trade_log,
            balance_after=balance_after,
            spot_account=spot_account,
            futures_account=futures_account,
            balance_error=balance_error,
        )

    def persist_open(self, outcome: OpenTradeOutcome) -> None:
        self.position_store.save(outcome.position)

    def persist_close_position(self, outcome: CloseTradeOutcome) -> None:
        if outcome.execution.residual_size > 0:
            self.position_store.save(outcome.position_after)
        else:
            self.position_store.clear()

    def append_trade_log(self, outcome: CloseTradeOutcome) -> None:
        self.trade_log_store.append(outcome.trade_log)

    def _capture_account_equity(
        self,
        snapshot: MarketSnapshot,
    ) -> tuple[AccountEquitySnapshot, SpotAccount, FuturesAccount]:
        spot = self.bithumb.fetch_account(snapshot.symbol)
        futures = self.binance.fetch_account(snapshot.symbol)
        bithumb_equity_krw = spot.krw_total + spot.asset_total * snapshot.bithumb.bid
        total_equity_krw = bithumb_equity_krw + futures.usdt_total * snapshot.usd_krw.last
        equity = AccountEquitySnapshot(
            timestamp=datetime.now(timezone.utc).isoformat(),
            bithumb_equity_krw=bithumb_equity_krw,
            binance_equity_usdt=futures.usdt_total,
            usd_krw=snapshot.usd_krw.last,
            total_equity_krw=total_equity_krw,
        )
        return equity, spot, futures

    @staticmethod
    def validate_open_balances(
        plan: OpenOrderPlan,
        snapshot: MarketSnapshot,
        *,
        settings: TradingConfig,
        spot_account: SpotAccount | None,
        futures_account: FuturesAccount | None,
        min_krw_balance: float,
        min_usdt_balance: float,
    ) -> None:
        if not spot_account or not futures_account:
            raise TradeWorkflowError("Both authenticated account snapshots are required")
        fee_rate = settings.estimated_fee_bps_per_leg / 10_000
        round_trip_fee_sides = float(ROUND_TRIP_FEE_SIDES)
        required_krw = max(
            plan.maximum_spot_spend_krw
            * (1 + round_trip_fee_sides * fee_rate + float(SPOT_ORDER_BUFFER_RATE)),
            min_krw_balance,
        )
        if spot_account.krw_free < required_krw:
            raise TradeWorkflowError(
                f"Bithumb free balance is below the required {required_krw:,.0f} KRW "
                "including estimated fees and order buffer"
            )
        price_multiplier = 1 + settings.max_slippage_bps / 10_000
        futures_notional_usdt = plan.base_size * snapshot.binance.ask * price_multiplier
        margin_usdt = (futures_notional_usdt / settings.leverage) * (
            1 + float(FUTURES_MARGIN_BUFFER_RATE)
        )
        fee_reserve_usdt = futures_notional_usdt * round_trip_fee_sides * fee_rate
        required_usdt = max(
            margin_usdt + fee_reserve_usdt,
            min_usdt_balance,
        )
        if futures_account.usdt_free < required_usdt:
            raise TradeWorkflowError(
                f"Binance free balance is below the required {required_usdt:,.2f} USDT "
                "including margin buffer and estimated fees"
            )


def _managed_residual(
    *,
    tracked_size: float,
    requested_size: float,
    reported_residual: float,
) -> float:
    if tracked_size == requested_size:
        return reported_residual
    return max(reported_residual + tracked_size - requested_size, 0.0)
