from __future__ import annotations

from dataclasses import dataclass

from kimp_bot.config import TradingConfig
from kimp_bot.core import MarketSnapshot
from kimp_bot.exchanges import (
    BinanceFuturesClient,
    BithumbSpotClient,
    FuturesAccount,
    OrderFill,
    SpotAccount,
)
from kimp_bot.risk import (
    OpenOrderPlan,
    assert_live_order_cap,
    build_maximum_open_order_plan,
    build_open_order_plan,
)


class ExecutionError(RuntimeError):
    pass


@dataclass(frozen=True)
class OpenExecution:
    live: bool
    plan: OpenOrderPlan
    matched_size: float
    bithumb_fill_price: float
    binance_fill_price: float
    spot_order_id: str
    futures_order_id: str
    message: str
    entry_estimated: bool = False


@dataclass(frozen=True)
class CloseExecution:
    live: bool
    closed_size: float
    spot_closed_size: float
    short_closed_size: float
    spot_residual_size: float
    short_residual_size: float
    bithumb_fill_price: float
    binance_fill_price: float
    message: str

    @property
    def residual_size(self) -> float:
        return max(self.spot_residual_size, self.short_residual_size)


class Executor:
    def __init__(
        self,
        bithumb: BithumbSpotClient,
        binance: BinanceFuturesClient,
        live_trading: bool,
    ) -> None:
        self.bithumb = bithumb
        self.binance = binance
        self.live_trading = live_trading

    def plan_open(
        self,
        snapshot: MarketSnapshot,
        settings: TradingConfig,
        capital_cap_krw: float,
    ) -> OpenOrderPlan:
        amount_step, price_step = self._market_steps(snapshot.symbol)
        return build_open_order_plan(
            requested_krw=settings.order_amount_krw,
            spot_ask_krw=snapshot.bithumb.ask,
            futures_price_usdt=snapshot.binance.ask,
            usd_krw=snapshot.usd_krw.ask,
            slippage_bps=settings.max_slippage_bps,
            leverage=settings.leverage,
            capital_cap_krw=capital_cap_krw,
            amount_step=amount_step,
            price_step=price_step,
        )

    def plan_max_open(
        self,
        snapshot: MarketSnapshot,
        settings: TradingConfig,
        spot_account: SpotAccount,
        futures_account: FuturesAccount,
    ) -> OpenOrderPlan:
        amount_step, price_step = self._market_steps(snapshot.symbol)
        return build_maximum_open_order_plan(
            spot_free_krw=spot_account.krw_free,
            futures_free_usdt=futures_account.usdt_free,
            spot_ask_krw=snapshot.bithumb.ask,
            futures_price_usdt=snapshot.binance.ask,
            usd_krw=snapshot.usd_krw.ask,
            slippage_bps=settings.max_slippage_bps,
            leverage=settings.leverage,
            estimated_fee_bps_per_leg=settings.estimated_fee_bps_per_leg,
            amount_step=amount_step,
            price_step=price_step,
        )

    def _market_steps(self, symbol: str) -> tuple[float, float]:
        try:
            spot_amount_step, price_step = self.bithumb.market_steps(symbol)
        except Exception:
            spot_amount_step, price_step = 0.000001, 0.0001
        futures_amount_step = self.binance.base_amount_step(symbol)
        return max(spot_amount_step, futures_amount_step), price_step

    def open_hedged_position(
        self,
        snapshot: MarketSnapshot,
        settings: TradingConfig,
        capital_cap_krw: float,
    ) -> OpenExecution:
        plan = self.plan_open(snapshot, settings, capital_cap_krw)
        assert_live_order_cap(plan.maximum_committed_capital_krw, capital_cap_krw)
        if not self.live_trading:
            return OpenExecution(
                live=False,
                plan=plan,
                matched_size=plan.base_size,
                bithumb_fill_price=snapshot.bithumb.ask,
                binance_fill_price=snapshot.binance.bid,
                spot_order_id="dry-run-spot",
                futures_order_id="dry-run-futures",
                message=(
                    f"Simulated hedge opened with {plan.maximum_committed_capital_krw:,.0f} KRW "
                    f"at {settings.leverage}x"
                ),
            )

        self.binance.set_leverage(snapshot.symbol, plan.leverage)
        spot_fill = self.bithumb.place_limit_buy(
            snapshot.symbol,
            plan.base_size,
            plan.max_limit_price_krw,
            settings.order_fill_timeout_seconds,
            capital_cap_krw,
        )
        if spot_fill.filled_base <= 0:
            raise ExecutionError("Bithumb limit order did not fill; no futures order was sent")
        if spot_fill.cost > capital_cap_krw:
            self._compensate_spot(snapshot.symbol, spot_fill)
            raise ExecutionError("Safety invariant tripped after the spot fill; spot was unwound")

        try:
            futures_fill = self.binance.place_short(snapshot.symbol, spot_fill.filled_base)
        except Exception as exc:
            self._compensate_spot(snapshot.symbol, spot_fill)
            raise ExecutionError(
                "Binance hedge failed after the spot fill; acquired spot was sold back. "
                f"Binance error: {exc.__class__.__name__}: {exc}"
            ) from exc

        bithumb_fill_price = spot_fill.average_price or snapshot.bithumb.ask
        binance_fill_price = futures_fill.average_price or snapshot.binance.ask
        entry_estimated = spot_fill.average_price <= 0 or futures_fill.average_price <= 0
        actual_futures_notional = futures_fill.cost or (
            futures_fill.filled_base * binance_fill_price
        )
        actual_committed_capital = spot_fill.cost + (
            actual_futures_notional * snapshot.usd_krw.ask / plan.leverage
        )
        if actual_committed_capital > capital_cap_krw:
            if futures_fill.filled_base > 0:
                self.binance.close_short(snapshot.symbol, futures_fill.filled_base)
            self._compensate_spot(snapshot.symbol, spot_fill)
            raise ExecutionError(
                "Combined capital invariant tripped after execution; both legs were unwound"
            )

        matched_size = min(spot_fill.filled_base, futures_fill.filled_base)
        unhedged_spot = max(spot_fill.filled_base - matched_size, 0.0)
        excess_short = max(futures_fill.filled_base - matched_size, 0.0)
        if unhedged_spot > 0:
            self.bithumb.place_market_sell(snapshot.symbol, unhedged_spot)
        if excess_short > 0:
            self.binance.close_short(snapshot.symbol, excess_short)
        if matched_size <= 0:
            raise ExecutionError("No matched hedge remained after execution compensation")
        return OpenExecution(
            live=True,
            plan=plan,
            matched_size=matched_size,
            bithumb_fill_price=bithumb_fill_price,
            binance_fill_price=binance_fill_price,
            spot_order_id=spot_fill.order_id,
            futures_order_id=futures_fill.order_id,
            message=f"Live hedge opened: {matched_size:g} {snapshot.symbol}",
            entry_estimated=entry_estimated,
        )

    def close_hedged_position(
        self,
        snapshot: MarketSnapshot,
        size: float,
    ) -> CloseExecution:
        if size <= 0:
            raise ExecutionError("There is no managed position to close")
        if not self.live_trading:
            return CloseExecution(
                live=False,
                closed_size=size,
                spot_closed_size=size,
                short_closed_size=size,
                spot_residual_size=0.0,
                short_residual_size=0.0,
                bithumb_fill_price=snapshot.bithumb.bid,
                binance_fill_price=snapshot.binance.ask,
                message=f"Simulated hedge closed: {size:g} {snapshot.symbol}",
            )

        futures_fill = self.binance.close_short(snapshot.symbol, size)
        short_closed_size = min(max(futures_fill.filled_base, 0.0), size)
        if short_closed_size <= 0:
            raise ExecutionError("Binance reduce-only order did not close any contracts")
        try:
            spot_fill = self.bithumb.place_market_sell(snapshot.symbol, short_closed_size)
        except Exception as exc:
            raise ExecutionError(
                "Binance short was reduced, but the matching Bithumb spot sale failed; "
                "manual attention is required"
            ) from exc
        spot_closed_size = min(max(spot_fill.filled_base, 0.0), short_closed_size)
        actually_closed = min(short_closed_size, spot_closed_size)
        return CloseExecution(
            live=True,
            closed_size=actually_closed,
            spot_closed_size=spot_closed_size,
            short_closed_size=short_closed_size,
            spot_residual_size=max(size - spot_closed_size, 0.0),
            short_residual_size=max(size - short_closed_size, 0.0),
            bithumb_fill_price=spot_fill.average_price,
            binance_fill_price=futures_fill.average_price,
            message=f"Live hedge closed: {actually_closed:g} {snapshot.symbol}",
        )

    def _compensate_spot(self, symbol: str, fill: OrderFill) -> None:
        if fill.filled_base > 0:
            self.bithumb.place_market_sell(symbol, fill.filled_base)
