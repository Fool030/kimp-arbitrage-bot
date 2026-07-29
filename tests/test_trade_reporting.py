from __future__ import annotations

from datetime import datetime, timezone
from math import isclose

from kimp_bot.core import MarketSnapshot, Quote
from kimp_bot.execution import CloseExecution
from kimp_bot.state import AccountEquitySnapshot, PositionState
from kimp_bot.trade_reporting import build_trade_log


def test_trade_log_separates_constant_fx_profit_from_account_fx_movement() -> None:
    market = MarketSnapshot(
        symbol="XRP",
        binance=Quote(bid=0.5, ask=0.51, last=0.505),
        bithumb=Quote(bid=720, ask=721, last=720.5),
        usd_krw=Quote(bid=1_300, ask=1_300, last=1_300),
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
    position.set_balance_baseline(
        AccountEquitySnapshot(
            timestamp="2026-07-26T00:00:00+00:00",
            bithumb_equity_krw=100_000,
            binance_equity_usdt=100,
            usd_krw=1_400,
            total_equity_krw=240_000,
        )
    )
    result = CloseExecution(
        live=True,
        closed_size=5,
        spot_closed_size=5,
        short_closed_size=5,
        spot_residual_size=5,
        short_residual_size=5,
        bithumb_fill_price=720,
        binance_fill_price=0.51,
        message="closed",
    )
    balance_after = AccountEquitySnapshot(
        timestamp="2026-07-26T00:00:01+00:00",
        bithumb_equity_krw=100_500,
        binance_equity_usdt=101,
        usd_krw=1_300,
        total_equity_krw=231_800,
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
    assert trade.actual_pnl_krw == 1_900
    assert trade.actual_fx_pnl_krw == -10_100
    assert trade.account_pnl_krw == -8_200
    assert trade.actual_pnl_krw + trade.actual_fx_pnl_krw == trade.account_pnl_krw
    assert trade.roe_pct is not None
    assert trade.deployed_capital_krw == 2 * trade.capital_krw
    assert isclose(trade.roe_pct, 1_900 / trade.deployed_capital_krw * 100)
    assert trade.roe_capital_krw == trade.deployed_capital_krw
    assert trade.roe_mode == "deployed_capital"
    assert trade.pnl_source == "constant_fx_balance"
    assert trade.close_reason == "close"

    test_mode_trade = build_trade_log(
        snapshot=market,
        result=result,
        position=position,
        reason="close",
        estimated_fee_bps_per_leg=4,
        default_leverage=1,
        balance_after=balance_after,
        roe_initial_capital_krw=20_000,
        closed_at="2026-07-26T00:00:02+00:00",
        trade_id="trade-test-mode",
    )

    assert test_mode_trade.deployed_capital_krw == trade.deployed_capital_krw
    assert test_mode_trade.roe_capital_krw == 20_000
    assert test_mode_trade.roe_mode == "initial_capital_test"
    assert isclose(test_mode_trade.roe_pct, 1_900 / 20_000 * 100)
