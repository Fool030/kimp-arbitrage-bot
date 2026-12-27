from __future__ import annotations

from dataclasses import dataclass

from kimp_bot.config import RiskConfig
from kimp_bot.core import MarketSnapshot
from kimp_bot.exchanges import FuturesAccount
from kimp_bot.risk import BinanceLiquidationRisk, assess_binance_liquidation_risk
from kimp_bot.state import PositionState


@dataclass(frozen=True)
class LiquidationDecision:
    risk: BinanceLiquidationRisk | None
    level: str
    blocks_strategy: bool
    force_close: bool = False
    pause_automation: bool = False
    activity: tuple[str, str] | None = None
    notification_action: str | None = None


def evaluate_liquidation_risk(
    *,
    account: FuturesAccount | None,
    managed_position: PositionState,
    snapshot: MarketSnapshot,
    limits: RiskConfig,
    previous_level: str,
    expected_usdt_market: bool,
    live_trading: bool,
    allow_orders: bool,
) -> LiquidationDecision:
    """Evaluate liquidation policy without mutating service state or doing I/O."""

    position = account.position if account else None
    if (
        position is None
        or not expected_usdt_market
        or position.side != "short"
        or position.base_size <= 0
    ):
        return LiquidationDecision(risk=None, level="safe", blocks_strategy=False)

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
        force_close_liquidation_distance_pct=limits.liquidation_force_close_distance_pct,
        warning_margin_ratio_pct=limits.margin_ratio_warning_pct,
        force_close_margin_ratio_pct=limits.margin_ratio_force_close_pct,
        warning_short_roe_pct=limits.short_roe_warning_pct,
        force_close_short_roe_pct=limits.short_roe_force_close_pct,
    )
    if risk.level == "safe":
        return LiquidationDecision(risk=risk, level="safe", blocks_strategy=False)
    if risk.level == "warning":
        changed = previous_level != "warning"
        return LiquidationDecision(
            risk=risk,
            level="warning",
            blocks_strategy=False,
            activity=(
                "Binance risk",
                f"Liquidation warning: {', '.join(risk.triggers)}",
            )
            if changed
            else None,
            notification_action="경고 구간 진입 · 포지션을 계속 감시합니다." if changed else None,
        )

    changed = previous_level != "critical"
    if not managed_position.managed or managed_position.source != "managed":
        return LiquidationDecision(
            risk=risk,
            level="critical",
            blocks_strategy=True,
            activity=(
                "Binance risk",
                "Critical external position detected; observe only",
            )
            if changed
            else None,
            notification_action=(
                "강제청산 구간이지만 외부 포지션이므로 주문하지 않습니다." if changed else None
            ),
        )
    if not live_trading:
        return LiquidationDecision(
            risk=risk,
            level="critical",
            blocks_strategy=True,
            activity=(
                "Binance risk",
                "Critical managed position detected while live orders are disabled",
            )
            if changed
            else None,
            notification_action=(
                "라이브 주문이 비활성화되어 자동 청산할 수 없습니다." if changed else None
            ),
        )
    if not allow_orders:
        return LiquidationDecision(
            risk=risk,
            level="critical",
            blocks_strategy=True,
            activity=(
                "Binance risk",
                "Critical managed position detected during an observation-only refresh",
            )
            if changed
            else None,
            notification_action="관찰 전용 갱신에서는 주문하지 않습니다." if changed else None,
        )
    return LiquidationDecision(
        risk=risk,
        level="critical",
        blocks_strategy=True,
        force_close=True,
        pause_automation=True,
    )
