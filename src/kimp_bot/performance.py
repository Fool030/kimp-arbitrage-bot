from __future__ import annotations

from bisect import bisect_right
import csv
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from io import StringIO
from typing import Sequence

import requests

from kimp_bot.state import TradeLog


@dataclass(frozen=True, order=True)
class BenchmarkClose:
    day: date
    value: float


class FredSp500Client:
    """Fetch daily S&P 500 closing levels without requiring an API key."""

    DATA_URL = "https://fred.stlouisfed.org/graph/fredgraph.csv"
    SERIES_URL = "https://fred.stlouisfed.org/series/SP500"

    def __init__(self, session: requests.Session | None = None) -> None:
        self.session = session or requests.Session()

    def fetch_closes(self, start: date, end: date) -> list[BenchmarkClose]:
        response = self.session.get(
            self.DATA_URL,
            params={"id": "SP500", "cosd": start.isoformat(), "coed": end.isoformat()},
            timeout=10,
        )
        response.raise_for_status()
        reader = csv.DictReader(StringIO(response.text))
        if not reader.fieldnames or "SP500" not in reader.fieldnames:
            raise ValueError("FRED S&P 500 response is missing the expected columns")
        date_column = reader.fieldnames[0]
        closes: list[BenchmarkClose] = []
        for row in reader:
            raw_value = row.get("SP500")
            if not raw_value or raw_value == ".":
                continue
            closes.append(
                BenchmarkClose(
                    day=date.fromisoformat(str(row[date_column])),
                    value=float(raw_value),
                )
            )
        return sorted(closes)


def benchmark_date_range(trades: Sequence[TradeLog]) -> tuple[date, date] | None:
    eligible = [trade for trade in trades if _is_actual_trade(trade)]
    if not eligible:
        return None
    starts = [_timestamp(trade.balance_before_at or trade.opened_at).date() for trade in eligible]
    ends = [_timestamp(trade.balance_after_at or trade.closed_at).date() for trade in eligible]
    return min(starts) - timedelta(days=7), max(ends)


def build_performance_report(
    trades: Sequence[TradeLog],
    *,
    benchmark_closes: Sequence[BenchmarkClose] | None = None,
    benchmark_error: str | None = None,
) -> dict:
    ordered = sorted(
        (trade for trade in trades if _is_actual_trade(trade)),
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
            },
            "series": [],
            "benchmark": _benchmark_metadata(False, False, 0, benchmark_error),
        }

    closes = sorted(benchmark_closes or [])
    close_days = [item.day for item in closes]
    actual_factor = 1.0
    actual_profit = 0.0
    benchmark_factor = 1.0
    benchmark_profit = 0.0
    benchmark_complete = bool(closes)
    benchmark_matched = 0
    first = ordered[0]
    series = [
        {
            "timestamp": first.balance_before_at or first.opened_at,
            "trade_id": None,
            "symbol": first.symbol,
            "trade_profit_krw": 0.0,
            "trade_roe_pct": 0.0,
            "starting_equity_krw": first.balance_before_total_krw,
            "cumulative_profit_krw": 0.0,
            "cumulative_roe_pct": 0.0,
            "benchmark_period_profit_krw": 0.0 if closes else None,
            "benchmark_period_roe_pct": 0.0 if closes else None,
            "benchmark_cumulative_profit_krw": 0.0 if closes else None,
            "benchmark_cumulative_roe_pct": 0.0 if closes else None,
        }
    ]

    for trade in ordered:
        before_total = float(trade.balance_before_total_krw or 0.0)
        trade_profit = float(trade.actual_pnl_krw or 0.0)
        trade_roe = float(trade.roe_pct or 0.0)
        actual_profit += trade_profit
        actual_factor *= 1 + trade_roe / 100

        start_day = _timestamp(trade.balance_before_at or trade.opened_at).date()
        end_day = _timestamp(trade.balance_after_at or trade.closed_at).date()
        start_close = _latest_close(closes, close_days, start_day)
        end_close = _latest_close(closes, close_days, end_day)
        if start_close is not None and end_close is not None and start_close.value > 0:
            benchmark_period_roe = (end_close.value / start_close.value - 1) * 100
            benchmark_period_profit = before_total * benchmark_period_roe / 100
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
                "starting_equity_krw": before_total,
                "cumulative_profit_krw": actual_profit,
                "cumulative_roe_pct": (actual_factor - 1) * 100,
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

    overall_roe = (actual_factor - 1) * 100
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
        },
        "series": series,
        "benchmark": _benchmark_metadata(
            bool(closes), benchmark_complete, benchmark_matched, benchmark_error
        ),
    }


def _is_actual_trade(trade: TradeLog) -> bool:
    return (
        trade.pnl_source == "account_balance"
        and trade.actual_pnl_krw is not None
        and trade.roe_pct is not None
        and trade.balance_before_total_krw is not None
        and trade.balance_before_total_krw > 0
        and trade.balance_after_total_krw is not None
    )


def _timestamp(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def _latest_close(
    closes: Sequence[BenchmarkClose], close_days: Sequence[date], wanted: date
) -> BenchmarkClose | None:
    index = bisect_right(close_days, wanted) - 1
    return closes[index] if index >= 0 else None


def _benchmark_metadata(
    available: bool, complete: bool, matched_trades: int, error: str | None
) -> dict:
    return {
        "symbol": "S&P 500",
        "series": "SP500",
        "source": "Federal Reserve Bank of St. Louis (FRED)",
        "source_url": FredSp500Client.SERIES_URL,
        "frequency": "Daily close",
        "includes_dividends": False,
        "available": available,
        "complete": complete,
        "matched_trade_count": matched_trades,
        "error": error,
    }
