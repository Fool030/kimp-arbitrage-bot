from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any

from kimp_bot.config import AppConfig, TradingConfig
from kimp_bot.core import MarketSnapshot, PnlBreakdown, calculate_pnl
from kimp_bot.exchanges import FuturesAccount, SpotAccount
from kimp_bot.risk import BinanceLiquidationRisk
from kimp_bot.state import PositionState


@dataclass(frozen=True)
class ServiceStateSnapshot:
    config: AppConfig
    settings: TradingConfig
    market: MarketSnapshot | None
    spot_account: SpotAccount | None
    futures_account: FuturesAccount | None
    position: PositionState
    last_update: str | None
    session_armed: bool
    maximum_cap_armed: bool
    automation_enabled: bool
    trade_in_progress: bool
    private_api_enabled: bool
    last_action: str
    errors: dict[str, str]
    maximum_hedge_notional_krw: float | None
    maximum_cap_limiting_venue: str | None
    daily_entries: int
    arm_phrase: str
    liquidation_risk: BinanceLiquidationRisk | None
    activity: tuple[dict[str, str], ...]

    def to_dict(self) -> dict[str, Any]:
        pnl = calculate_position_pnl(
            position=self.position,
            market=self.market,
            estimated_fee_bps_per_leg=self.settings.estimated_fee_bps_per_leg,
        )
        return {
            "status": {
                "connected": self.market is not None,
                "accounts_connected": (
                    self.spot_account is not None and self.futures_account is not None
                ),
                "last_update": self.last_update,
                "live_mode": self.config.trading.live_trading,
                "session_armed": self.session_armed,
                "maximum_cap_armed": self.maximum_cap_armed,
                "automation_enabled": self.automation_enabled,
                "trade_in_progress": self.trade_in_progress,
                "private_api_enabled": self.private_api_enabled,
                "last_action": self.last_action,
                "errors": self.errors,
            },
            "market": market_to_dict(self.market),
            "balances": {
                "bithumb": asdict(self.spot_account) if self.spot_account else None,
                "binance": (asdict(self.futures_account) if self.futures_account else None),
            },
            "position": self.position.to_dict(),
            "pnl": asdict(pnl) if pnl else None,
            "settings": asdict(self.settings),
            "risk": {
                "max_experiment_krw": self.config.risk.max_experiment_krw,
                "maximum_hedge_notional_krw": (self.maximum_hedge_notional_krw),
                "maximum_cap_limiting_venue": self.maximum_cap_limiting_venue,
                "daily_entries": self.daily_entries,
                "max_daily_entries": self.config.risk.max_daily_entries,
                "arm_phrase": self.arm_phrase,
                "external_positions_observe_only": True,
                "liquidation_warning_distance_pct": (
                    self.config.risk.liquidation_warning_distance_pct
                ),
                "liquidation_force_close_distance_pct": (
                    self.config.risk.liquidation_force_close_distance_pct
                ),
                "binance_liquidation": (
                    asdict(self.liquidation_risk) if self.liquidation_risk is not None else None
                ),
            },
            "activity": [dict(item) for item in self.activity],
        }


def market_to_dict(market: MarketSnapshot | None) -> dict[str, Any] | None:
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


def calculate_position_pnl(
    *,
    position: PositionState,
    market: MarketSnapshot | None,
    estimated_fee_bps_per_leg: float,
) -> PnlBreakdown | None:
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
    fee_rate = estimated_fee_bps_per_leg / 10_000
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
