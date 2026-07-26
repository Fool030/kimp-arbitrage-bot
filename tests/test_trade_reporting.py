from __future__ import annotations

from datetime import datetime, timezone
from math import isclose

from kimp_bot.core import MarketSnapshot, Quote
from kimp_bot.execution import CloseExecution
from kimp_bot.state import AccountEquitySnapshot, PositionState
from kimp_bot.trade_reporting import build_trade_log


def test_trade_log_uses_captured_settings_and_balance_delta() -> None:
    market = MarketSnapshot(
        symbol="XRP",
        binance=Quote(bid=0.5, ask=0.51, last=0.505),
        bithumb=Quote(bid=720, ask=721, last=720.5),
        usd_krw=Quote(bid=1_400, ask=1_400, last=1_400),
        usdt_krw=None,
        fx_source="test",
        fx_as_of=datetime.now(timezone.utc),
        fx_is_fallback=False,
        timestamp=datetime.now(timezone.utc),
    )
    position = PositionState(symbol="XRP")
    position.open(
        size=10,
        bithumb_price=700,
        binance_price=0.5,
        usd_krw=1_400,
        leverage=2,
        source="managed",
        managed=True,
    )
    position.balance_baseline_total_krw = 200_000
    result = CloseExecution(
        live=True,
        closed_size=10,
        spot_closed_size=10,
        short_closed_size=10,
        spot_residual_size=0,
        short_residual_size=0,
        bithumb_fill_price=720,
        binance_fill_price=0.51,
        message="closed",
    )
    balance_after = AccountEquitySnapshot(
        timestamp="2026-07-26T00:00:01+00:00",
        bithumb_equity_krw=101_000,
        binance_equity_usdt=72,
        usd_krw=1_400,
        total_equity_krw=201_800,
    )

    trade = build_trade_log(
        snapshot=market,
        result=result,
        position=position,
        reason="close",
        estimated_fee_bps_per_leg=4,
        default_leverage=1,
        balance_after=balance_after,
        closed_at="2026-07-26T00:00:02+00:00",
        trade_id="trade-1",
    )

    assert trade.id == "trade-1"
    assert trade.leverage == 2
    assert trade.actual_pnl_krw == 1_800
    assert trade.roe_pct is not None
    assert isclose(trade.roe_pct, 0.9)
    assert trade.pnl_source == "account_balance"
    assert trade.close_reason == "close"
