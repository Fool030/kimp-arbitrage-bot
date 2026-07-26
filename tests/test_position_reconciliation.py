from __future__ import annotations

from datetime import datetime, timezone

from kimp_bot.core import MarketSnapshot, Quote
from kimp_bot.exchanges import (
    FuturesAccount,
    FuturesPosition,
    SpotAccount,
)
from kimp_bot.position_reconciliation import reconcile_position
from kimp_bot.state import PositionState


def snapshot() -> MarketSnapshot:
    return MarketSnapshot(
        symbol="XRP",
        binance=Quote(bid=0.5, ask=0.501, last=0.5005),
        bithumb=Quote(bid=704, ask=705, last=704.5),
        usd_krw=Quote(bid=1_400, ask=1_400, last=1_400),
        usdt_krw=None,
        fx_source="test",
        fx_as_of=datetime.now(timezone.utc),
        fx_is_fallback=False,
        timestamp=datetime.now(timezone.utc),
    )


def futures_account(size: float) -> FuturesAccount:
    return FuturesAccount(
        position=FuturesPosition(
            market="XRP/USDT:USDT",
            quote_currency="USDT",
            side="short",
            base_size=size,
            entry_price_usdt=0.49,
        )
    )


def test_external_balances_become_an_observe_only_position() -> None:
    decision = reconcile_position(
        current=PositionState(symbol="XRP"),
        spot_account=SpotAccount(
            asset_total=15,
            average_buy_price_krw=690,
        ),
        futures_account=futures_account(15),
        snapshot=snapshot(),
    )

    assert decision.position.source == "external"
    assert not decision.position.managed
    assert decision.position.hedge_verified
    assert decision.position.spot_size == 15
    assert decision.position.short_size == 15
    assert decision.external_notice is not None


def test_managed_leg_mismatch_pauses_automation_without_mutating_input() -> None:
    current = PositionState(symbol="XRP")
    current.open(
        size=20,
        bithumb_price=690,
        binance_price=0.49,
        usd_krw=1_400,
        source="managed",
        managed=True,
    )
    decision = reconcile_position(
        current=current,
        spot_account=SpotAccount(asset_total=20),
        futures_account=futures_account(10),
        snapshot=snapshot(),
    )

    assert current.hedge_verified
    assert not decision.position.hedge_verified
    assert decision.automation_pause_reason is not None
    assert "differs" in decision.position_sync_error
