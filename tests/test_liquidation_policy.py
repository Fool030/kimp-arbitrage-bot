from __future__ import annotations

from datetime import datetime, timezone

from kimp_bot.config import default_config
from kimp_bot.core import MarketSnapshot, Quote
from kimp_bot.exchanges import FuturesAccount, FuturesPosition
from kimp_bot.liquidation import evaluate_liquidation_risk
from kimp_bot.state import PositionState


def snapshot() -> MarketSnapshot:
    return MarketSnapshot(
        symbol="XRP",
        binance=Quote(bid=0.99, ask=1.01, last=1),
        bithumb=Quote(bid=1_399, ask=1_401, last=1_400),
        usd_krw=Quote(bid=1_400, ask=1_400, last=1_400),
        usdt_krw=None,
        fx_source="test",
        fx_as_of=datetime.now(timezone.utc),
        fx_is_fallback=False,
        timestamp=datetime.now(timezone.utc),
    )


def account(*, liquidation_price: float) -> FuturesAccount:
    return FuturesAccount(
        position=FuturesPosition(
            market="XRP/USDT:USDT",
            quote_currency="USDT",
            side="short",
            base_size=10,
            mark_price_usdt=1,
            liquidation_price_usdt=liquidation_price,
        )
    )


def managed_position(*, source: str = "managed") -> PositionState:
    position = PositionState(symbol="XRP")
    position.open(
        size=10,
        bithumb_price=1_400,
        binance_price=1,
        usd_krw=1_400,
        source=source,
        managed=source == "managed",
    )
    return position


def test_warning_transition_notifies_once_without_blocking_strategy() -> None:
    first = evaluate_liquidation_risk(
        account=account(liquidation_price=1.15),
        managed_position=managed_position(),
        snapshot=snapshot(),
        limits=default_config().risk,
        previous_level="safe",
        expected_usdt_market=True,
        live_trading=True,
        allow_orders=True,
    )
    repeated = evaluate_liquidation_risk(
        account=account(liquidation_price=1.15),
        managed_position=managed_position(),
        snapshot=snapshot(),
        limits=default_config().risk,
        previous_level="warning",
        expected_usdt_market=True,
        live_trading=True,
        allow_orders=True,
    )

    assert first.level == "warning"
    assert not first.blocks_strategy
    assert first.notification_action is not None
    assert repeated.notification_action is None
    assert repeated.activity is None


def test_critical_managed_position_requests_atomic_emergency_close() -> None:
    decision = evaluate_liquidation_risk(
        account=account(liquidation_price=1.04),
        managed_position=managed_position(),
        snapshot=snapshot(),
        limits=default_config().risk,
        previous_level="warning",
        expected_usdt_market=True,
        live_trading=True,
        allow_orders=True,
    )

    assert decision.level == "critical"
    assert decision.blocks_strategy
    assert decision.pause_automation
    assert decision.force_close
    assert decision.notification_action is None


def test_critical_external_position_is_observe_only() -> None:
    decision = evaluate_liquidation_risk(
        account=account(liquidation_price=1.04),
        managed_position=managed_position(source="external"),
        snapshot=snapshot(),
        limits=default_config().risk,
        previous_level="safe",
        expected_usdt_market=True,
        live_trading=True,
        allow_orders=True,
    )

    assert decision.blocks_strategy
    assert not decision.force_close
    assert decision.notification_action is not None
    assert decision.activity == (
        "Binance risk",
        "Critical external position detected; observe only",
    )
