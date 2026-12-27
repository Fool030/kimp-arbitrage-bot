from __future__ import annotations

from bisect import bisect_right
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone
from typing import Sequence

import requests

from kimp_bot.state import TradeLog


@dataclass(frozen=True, order=True)
class BenchmarkClose:
    day: date
    value: float
    at: datetime | None = field(default=None, compare=False)


class YahooSp500Client:
    """Fetch timestamped S&P 500 levels without requiring an API key."""

    DATA_URL = "https://query1.finance.yahoo.com/v8/finance/chart/%5EGSPC"
    SERIES_URL = "https://finance.yahoo.com/quote/%5EGSPC/"
    RANGE = "2y"
    INTERVAL = "1h"

    def __init__(self, session: requests.Session | None = None) -> None:
        self.session = session or requests.Session()

    def fetch_closes(self) -> list[BenchmarkClose]:
        response = self.session.get(
            self.DATA_URL,
            params={
                "range": self.RANGE,
                "interval": self.INTERVAL,
                "includePrePost": "false",
                "events": "history",
            },
            headers={"User-Agent": "Mozilla/5.0 parallax-dashboard/0.2"},
            timeout=10,
        )
        response.raise_for_status()
        chart = response.json()["chart"]
        if chart.get("error"):
            error = chart["error"]
            raise ValueError(error.get("description") or error.get("code") or "Yahoo error")
        result = chart["result"][0]
        if result.get("meta", {}).get("symbol") != "^GSPC":
            raise ValueError("Yahoo S&P 500 response has an unexpected symbol")
        timestamps = result.get("timestamp") or []
        values = result["indicators"]["quote"][0]["close"]
        closes: list[BenchmarkClose] = []
        for raw_timestamp, raw_value in zip(timestamps, values, strict=False):
            if raw_value is None:
                continue
            at = datetime.fromtimestamp(int(raw_timestamp), tz=timezone.utc)
            if at.second == 0 and at.microsecond == 0:
                at += timedelta(hours=1)
            closes.append(BenchmarkClose(day=at.date(), value=float(raw_value), at=at))
        return sorted(closes, key=_close_timestamp)


def has_actual_trades(
    trades: Sequence[TradeLog],
    *,
    test_mode_only: bool = False,
) -> bool:
    return any(
        _is_actual_trade(trade) and (not test_mode_only or trade.roe_mode == "initial_capital_test")
        for trade in trades
    )


def build_performance_report(
    trades: Sequence[TradeLog],
    *,
    benchmark_closes: Sequence[BenchmarkClose] | None = None,
    benchmark_error: str | None = None,
    initial_capital_krw: float | None = None,
) -> dict:
    if initial_capital_krw is not None and initial_capital_krw <= 0:
        raise ValueError("initial_capital_krw must be positive")
    roe_metadata = {
        "mode": ("initial_capital_test" if initial_capital_krw is not None else "deployed_capital"),
        "initial_capital_krw": initial_capital_krw,
    }
    ordered = sorted(
        (
            trade
            for trade in trades
            if _is_actual_trade(trade)
            and (initial_capital_krw is None or trade.roe_mode == "initial_capital_test")
        ),
        key=lambda trade: _timestamp(trade.balance_after_at or trade.closed_at),
    )
    excluded_count = len(trades) - len(ordered)
    if not ordered:
        return {
            "summary": {
                "actual_trade_count": 0,
                "excluded_trade_count": excluded_count,
                "total_profit_krw": 0.0,
                "overall_roe_pct": None,
                "benchmark_profit_krw": None,
                "benchmark_roe_pct": None,
                "outperformance_pct": None,
                "starting_equity_krw": None,
                "ending_equity_krw": None,
                "starting_capital_krw": None,
            },
            "series": [],
            "benchmark": _benchmark_metadata(False, False, 0, benchmark_error),
            "roe": roe_metadata,
        }

    closes = sorted(benchmark_closes or [], key=_close_timestamp)
    close_times = [_close_timestamp(item) for item in closes]
    actual_factor = 1.0
    actual_profit = 0.0
    benchmark_factor = 1.0
    benchmark_profit = 0.0
    benchmark_complete = bool(closes)
    benchmark_matched = 0
    first = ordered[0]
    first_capital = (
        initial_capital_krw if initial_capital_krw is not None else first.deployed_capital_krw
    )
    series = [
        {
            "timestamp": first.balance_before_at or first.opened_at,
            "trade_id": None,
            "symbol": first.symbol,
            "trade_profit_krw": 0.0,
            "trade_roe_pct": 0.0,
            "starting_equity_krw": first.balance_before_total_krw,
            "starting_capital_krw": first_capital,
            "cumulative_profit_krw": 0.0,
            "cumulative_roe_pct": 0.0,
            "benchmark_period_profit_krw": 0.0 if closes else None,
            "benchmark_period_roe_pct": 0.0 if closes else None,
            "benchmark_cumulative_profit_krw": 0.0 if closes else None,
            "benchmark_cumulative_roe_pct": 0.0 if closes else None,
        }
    ]

    for trade in ordered:
        deployed_capital = float(trade.deployed_capital_krw or 0.0)
        trade_profit = float(trade.actual_pnl_krw or 0.0)
        roe_capital = initial_capital_krw if initial_capital_krw is not None else deployed_capital
        trade_roe = trade_profit / roe_capital * 100
        actual_profit += trade_profit
        if initial_capital_krw is None:
            actual_factor *= 1 + trade_roe / 100

        start_at = _timestamp(trade.balance_before_at or trade.opened_at)
        end_at = _timestamp(trade.balance_after_at or trade.closed_at)
        start_close = _latest_close(closes, close_times, start_at)
        end_close = _latest_close(closes, close_times, end_at)
        if start_close is not None and end_close is not None and start_close.value > 0:
            benchmark_period_roe = (end_close.value / start_close.value - 1) * 100
            benchmark_capital = (
                initial_capital_krw + benchmark_profit
                if initial_capital_krw is not None
                else deployed_capital
            )
            benchmark_period_profit = benchmark_capital * benchmark_period_roe / 100
            benchmark_factor *= 1 + benchmark_period_roe / 100
            benchmark_profit += benchmark_period_profit
            benchmark_matched += 1
        else:
            benchmark_period_roe = None
            benchmark_period_profit = None
            benchmark_complete = False

        series.append(
            {
                "timestamp": trade.balance_after_at or trade.closed_at,
                "trade_id": trade.id,
                "symbol": trade.symbol,
                "trade_profit_krw": trade_profit,
                "trade_roe_pct": trade_roe,
                "starting_equity_krw": trade.balance_before_total_krw,
                "starting_capital_krw": roe_capital,
                "cumulative_profit_krw": actual_profit,
                "cumulative_roe_pct": (
                    actual_profit / initial_capital_krw * 100
                    if initial_capital_krw is not None
                    else (actual_factor - 1) * 100
                ),
                "benchmark_period_profit_krw": benchmark_period_profit,
                "benchmark_period_roe_pct": benchmark_period_roe,
                "benchmark_cumulative_profit_krw": (
                    benchmark_profit if benchmark_complete else None
                ),
                "benchmark_cumulative_roe_pct": (
                    (benchmark_factor - 1) * 100 if benchmark_complete else None
                ),
            }
        )

    overall_roe = (
        actual_profit / initial_capital_krw * 100
        if initial_capital_krw is not None
        else (actual_factor - 1) * 100
    )
    benchmark_roe = (benchmark_factor - 1) * 100 if benchmark_complete else None
    return {
        "summary": {
            "actual_trade_count": len(ordered),
            "excluded_trade_count": excluded_count,
            "total_profit_krw": actual_profit,
            "overall_roe_pct": overall_roe,
            "benchmark_profit_krw": benchmark_profit if benchmark_complete else None,
            "benchmark_roe_pct": benchmark_roe,
            "outperformance_pct": (
                overall_roe - benchmark_roe if benchmark_roe is not None else None
            ),
            "starting_equity_krw": ordered[0].balance_before_total_krw,
            "ending_equity_krw": ordered[-1].balance_after_total_krw,
            "starting_capital_krw": first_capital,
        },
        "series": series,
        "benchmark": _benchmark_metadata(
            bool(closes), benchmark_complete, benchmark_matched, benchmark_error
        ),
        "roe": roe_metadata,
    }


def _is_actual_trade(trade: TradeLog) -> bool:
    return (
        trade.pnl_source == "constant_fx_balance"
        and trade.actual_pnl_krw is not None
        and trade.roe_pct is not None
        and trade.deployed_capital_krw is not None
        and trade.deployed_capital_krw > 0
        and trade.balance_before_total_krw is not None
        and trade.balance_after_total_krw is not None
    )


def _timestamp(value: str) -> datetime:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=timezone.utc)


def _close_timestamp(close: BenchmarkClose) -> datetime:
    if close.at is not None:
        return close.at if close.at.tzinfo is not None else close.at.replace(tzinfo=timezone.utc)
    return datetime.combine(close.day, time.min, tzinfo=timezone.utc)


def _latest_close(
    closes: Sequence[BenchmarkClose], close_times: Sequence[datetime], wanted: datetime
) -> BenchmarkClose | None:
    index = bisect_right(close_times, wanted) - 1
    return closes[index] if index >= 0 else None


def _benchmark_metadata(
    available: bool, complete: bool, matched_trades: int, error: str | None
) -> dict:
    return {
        "symbol": "S&P 500",
        "series": "^GSPC",
        "source": "Yahoo Finance",
        "source_url": YahooSp500Client.SERIES_URL,
        "frequency": "Hourly close",
        "includes_dividends": False,
        "includes_currency_conversion": False,
        "available": available,
        "complete": complete,
        "matched_trade_count": matched_trades,
        "error": error,
    }
