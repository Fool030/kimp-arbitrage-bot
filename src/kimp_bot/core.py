from __future__ import annotations

from dataclasses import dataclass
from enum import Enum


class Action(str, Enum):
    HOLD = "hold"
    OPEN = "open"
    CLOSE = "close"
    STOP_LOSS = "stop_loss"


@dataclass(frozen=True)
class MarketSnapshot:
    symbol: str
    binance_usdt_price: float
    bithumb_krw_price: float
    usd_krw_rate: float

    @property
    def kimp_pct(self) -> float:
        return calculate_kimp_pct(
            korean_price_krw=self.bithumb_krw_price,
            overseas_price_usd=self.binance_usdt_price,
            usd_krw_rate=self.usd_krw_rate,
        )


@dataclass(frozen=True)
class StrategyThresholds:
    entry_kimp_below_pct: float
    exit_kimp_above_pct: float
    stop_loss_kimp_below_pct: float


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
    kimp_pct: float,
    has_open_position: bool,
    thresholds: StrategyThresholds,
) -> Action:
    if not has_open_position:
        if kimp_pct <= thresholds.entry_kimp_below_pct:
            return Action.OPEN
        return Action.HOLD

    if kimp_pct <= thresholds.stop_loss_kimp_below_pct:
        return Action.STOP_LOSS
    if kimp_pct >= thresholds.exit_kimp_above_pct:
        return Action.CLOSE
    return Action.HOLD
