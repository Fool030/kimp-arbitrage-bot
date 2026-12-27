from __future__ import annotations

from datetime import datetime, timezone
from uuid import uuid4

from kimp_bot.core import MarketSnapshot, calculate_kimp_pct, calculate_pnl
from kimp_bot.execution import CloseExecution
from kimp_bot.state import AccountEquitySnapshot, PositionState, TradeLog


def build_trade_log(
    *,
    snapshot: MarketSnapshot,
    result: CloseExecution,
    position: PositionState,
    reason: str,
    estimated_fee_bps_per_leg: float,
    default_leverage: int,
    balance_after: AccountEquitySnapshot | None = None,
    roe_initial_capital_krw: float | None = None,
    closed_at: str | None = None,
    trade_id: str | None = None,
) -> TradeLog:
    """Build an immutable close record without reading service state or doing I/O."""

    closed_at = closed_at or datetime.now(timezone.utc).isoformat()
    bithumb_price = result.bithumb_fill_price or snapshot.bithumb.bid
    binance_price = result.binance_fill_price or snapshot.binance.ask
    entry_bithumb = position.entry_bithumb_krw or snapshot.bithumb.bid
    entry_binance = position.entry_binance_usdt or snapshot.binance.ask
    entry_fx = position.entry_usd_krw or snapshot.usd_krw.last
    leverage = position.entry_leverage or default_leverage
    fee_rate = estimated_fee_bps_per_leg / 10_000
    turnover = result.closed_size * (
        entry_bithumb
        + bithumb_price
        + (entry_binance * entry_fx)
        + (binance_price * snapshot.usd_krw.last)
    )
    pnl = calculate_pnl(
        size=result.closed_size,
        entry_bithumb_krw=entry_bithumb,
        entry_binance_usdt=entry_binance,
        entry_usd_krw=entry_fx,
        current_bithumb_krw=bithumb_price,
        current_binance_usdt=binance_price,
        current_usd_krw=snapshot.usd_krw.last,
        estimated_fees_krw=turnover * fee_rate,
    )
    capital_krw = result.closed_size * (entry_bithumb + (entry_binance * entry_fx / leverage))
    deployed_capital_krw = position.size * (entry_bithumb + (entry_binance * entry_fx / leverage))
    entry_kimp = position.entry_kimp_pct
    if entry_kimp is None:
        entry_kimp = calculate_kimp_pct(entry_bithumb, entry_binance, entry_fx)
    actual_pnl = None
    actual_fx_pnl = None
    account_pnl = None
    roe_pct = None
    roe_capital_krw = (
        roe_initial_capital_krw if roe_initial_capital_krw is not None else deployed_capital_krw
    )
    balance_before_values = (
        position.balance_baseline_bithumb_krw,
        position.balance_baseline_binance_usdt,
        position.balance_baseline_usd_krw,
        position.balance_baseline_total_krw,
    )
    if balance_after is not None and all(value is not None for value in balance_before_values):
        fixed_fx = position.balance_baseline_usd_krw
        actual_pnl = (balance_after.bithumb_equity_krw - position.balance_baseline_bithumb_krw) + (
            balance_after.binance_equity_usdt - position.balance_baseline_binance_usdt
        ) * fixed_fx
        actual_fx_pnl = balance_after.binance_equity_usdt * (balance_after.usd_krw - fixed_fx)
        account_pnl = balance_after.total_equity_krw - position.balance_baseline_total_krw
        if roe_capital_krw > 0:
            roe_pct = actual_pnl / roe_capital_krw * 100
    return TradeLog(
        id=trade_id or uuid4().hex,
        symbol=snapshot.symbol,
        mode="live" if result.live else "simulation",
        opened_at=position.opened_at or closed_at,
        closed_at=closed_at,
        close_reason=reason,
        size=result.closed_size,
        residual_size=result.residual_size,
        leverage=leverage,
        entry_bithumb_krw=entry_bithumb,
        exit_bithumb_krw=bithumb_price,
        entry_binance_usdt=entry_binance,
        exit_binance_usdt=binance_price,
        entry_kimp_pct=entry_kimp,
        exit_kimp_pct=calculate_kimp_pct(
            bithumb_price,
            binance_price,
            snapshot.usd_krw.last,
        ),
        entry_usd_krw=entry_fx,
        exit_usd_krw=snapshot.usd_krw.last,
        capital_krw=capital_krw,
        spot_pnl_krw=pnl.spot_pnl_krw,
        futures_pnl_usdt=pnl.futures_pnl_usdt,
        futures_pnl_krw=pnl.futures_pnl_krw,
        gross_pnl_krw=pnl.gross_pnl_krw,
        estimated_fees_krw=pnl.estimated_fees_krw,
        net_pnl_krw=pnl.net_pnl_krw,
        return_pct=(pnl.net_pnl_krw / capital_krw * 100 if capital_krw else 0.0),
        entry_estimated=position.entry_estimated,
        balance_before_at=position.balance_baseline_at,
        balance_after_at=balance_after.timestamp if balance_after else None,
        balance_before_bithumb_krw=position.balance_baseline_bithumb_krw,
        balance_after_bithumb_krw=(balance_after.bithumb_equity_krw if balance_after else None),
        balance_before_binance_usdt=position.balance_baseline_binance_usdt,
        balance_after_binance_usdt=(balance_after.binance_equity_usdt if balance_after else None),
        balance_before_usd_krw=position.balance_baseline_usd_krw,
        balance_after_usd_krw=balance_after.usd_krw if balance_after else None,
        balance_before_total_krw=position.balance_baseline_total_krw,
        balance_after_total_krw=(balance_after.total_equity_krw if balance_after else None),
        actual_pnl_krw=actual_pnl,
        roe_pct=roe_pct,
        pnl_source="constant_fx_balance" if actual_pnl is not None else "model_estimate",
        actual_fx_pnl_krw=actual_fx_pnl,
        account_pnl_krw=account_pnl,
        deployed_capital_krw=deployed_capital_krw,
        roe_capital_krw=roe_capital_krw,
        roe_mode=(
            "initial_capital_test" if roe_initial_capital_krw is not None else "deployed_capital"
        ),
    )
