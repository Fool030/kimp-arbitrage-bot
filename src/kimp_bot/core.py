from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum


class Action(str, Enum):
    HOLD = "hold"
    OPEN = "open"
    CLOSE = "close"
    STOP_LOSS = "stop_loss"


@dataclass(frozen=True)
class Quote:
    bid: float
    ask: float
    last: float

    def __post_init__(self) -> None:
        if self.bid <= 0 or self.ask <= 0 or self.last <= 0:
            raise ValueError("quote prices must be positive")


@dataclass(frozen=True)
class MarketSnapshot:
    symbol: str
    binance: Quote
    bithumb: Quote
    usd_krw: Quote
    usdt_krw: Quote | None
    fx_source: str
    fx_as_of: datetime
    fx_is_fallback: bool
    timestamp: datetime

    @classmethod
    def now(
        cls,
        symbol: str,
        binance: Quote,
        bithumb: Quote,
        usd_krw: Quote,
        *,
        usdt_krw: Quote | None = None,
        fx_source: str = "USD/KRW",
        fx_as_of: datetime | None = None,
        fx_is_fallback: bool = False,
    ):
        return cls(
            symbol=symbol,
            binance=binance,
            bithumb=bithumb,
            usd_krw=usd_krw,
            usdt_krw=usdt_krw,
            fx_source=fx_source,
            fx_as_of=fx_as_of or datetime.now(timezone.utc),
            fx_is_fallback=fx_is_fallback,
            timestamp=datetime.now(timezone.utc),
        )

    @property
    def kimp_pct(self) -> float:
        return calculate_kimp_pct(self.bithumb.last, self.binance.last, self.usd_krw.last)

    @property
    def entry_kimp_pct(self) -> float:
        return calculate_kimp_pct(self.bithumb.ask, self.binance.bid, self.usd_krw.last)

    @property
    def exit_kimp_pct(self) -> float:
        return calculate_kimp_pct(self.bithumb.bid, self.binance.ask, self.usd_krw.last)

    @property
    def usdt_fx_gap_pct(self) -> float | None:
        if self.usdt_krw is None:
            return None
        return ((self.usdt_krw.last / self.usd_krw.last) - 1) * 100


@dataclass(frozen=True)
class StrategyThresholds:
    entry_kimp_below_pct: float
    exit_kimp_above_pct: float
    stop_loss_kimp_below_pct: float
    stop_loss_enabled: bool = True


@dataclass(frozen=True)
class PnlBreakdown:
    spot_pnl_krw: float
    futures_pnl_usdt: float
    futures_pnl_krw: float
    premium_pnl_krw: float
    fx_pnl_krw: float
    gross_pnl_krw: float
    estimated_fees_krw: float
    net_pnl_krw: float


def calculate_kimp_pct(
    korean_price_krw: float,
    overseas_price_usd: float,
    usd_krw_rate: float,
) -> float:
    if korean_price_krw <= 0 or overseas_price_usd <= 0 or usd_krw_rate <= 0:
        raise ValueError("prices and FX rate must be positive")
    fair_krw_price = overseas_price_usd * usd_krw_rate
    return ((korean_price_krw / fair_krw_price) - 1) * 100


def decide_action(
    entry_kimp_pct: float,
    exit_kimp_pct: float | bool,
    has_open_position: bool | StrategyThresholds,
    thresholds: StrategyThresholds | None = None,
) -> Action:
    """Choose an action using executable entry/exit sides of the spread.

    The compatibility branch accepts the original three-argument call:
    ``decide_action(kimp, has_position, thresholds)``.
    """

    if thresholds is None:
        thresholds = has_open_position  # type: ignore[assignment]
        has_open_position = bool(exit_kimp_pct)
        exit_kimp_pct = entry_kimp_pct
    assert isinstance(thresholds, StrategyThresholds)
    assert isinstance(has_open_position, bool)

    if not has_open_position:
        return Action.OPEN if entry_kimp_pct <= thresholds.entry_kimp_below_pct else Action.HOLD
    if thresholds.stop_loss_enabled and exit_kimp_pct <= thresholds.stop_loss_kimp_below_pct:
        return Action.STOP_LOSS
    if exit_kimp_pct >= thresholds.exit_kimp_above_pct:
        return Action.CLOSE
    return Action.HOLD


def calculate_pnl(
    *,
    size: float,
    entry_bithumb_krw: float,
    entry_binance_usdt: float,
    entry_usd_krw: float,
    current_bithumb_krw: float,
    current_binance_usdt: float,
    current_usd_krw: float,
    estimated_fees_krw: float = 0.0,
) -> PnlBreakdown:
    values = (
        size,
        entry_bithumb_krw,
        entry_binance_usdt,
        entry_usd_krw,
        current_bithumb_krw,
        current_binance_usdt,
        current_usd_krw,
    )
    if size < 0 or any(value <= 0 for value in values[1:]):
        raise ValueError("size must be non-negative and prices must be positive")

    spot_pnl = size * (current_bithumb_krw - entry_bithumb_krw)
    futures_pnl_usdt = size * (entry_binance_usdt - current_binance_usdt)
    futures_pnl_krw = futures_pnl_usdt * current_usd_krw
    entry_basis = entry_bithumb_krw - (entry_binance_usdt * entry_usd_krw)
    current_basis = current_bithumb_krw - (current_binance_usdt * current_usd_krw)
    premium_pnl = size * (current_basis - entry_basis)
    fx_pnl = size * entry_binance_usdt * (current_usd_krw - entry_usd_krw)
    gross_pnl = spot_pnl + futures_pnl_krw
    return PnlBreakdown(
        spot_pnl_krw=spot_pnl,
        futures_pnl_usdt=futures_pnl_usdt,
        futures_pnl_krw=futures_pnl_krw,
        premium_pnl_krw=premium_pnl,
        fx_pnl_krw=fx_pnl,
        gross_pnl_krw=gross_pnl,
        estimated_fees_krw=estimated_fees_krw,
        net_pnl_krw=gross_pnl - estimated_fees_krw,
    )
