from datetime import date
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from kimp_bot.performance import BenchmarkClose, FredSp500Client, build_performance_report
from kimp_bot.state import TradeLog


def actual_trade(
    identifier: str,
    *,
    before_at: str,
    after_at: str,
    before_total_krw: float,
    actual_pnl_krw: float,
) -> TradeLog:
    return TradeLog(
        id=identifier,
        symbol="XRP",
        mode="live",
        opened_at=before_at,
        closed_at=after_at,
        close_reason="close",
        size=4.9,
        residual_size=0.0,
        leverage=2,
        entry_bithumb_krw=705.0,
        exit_bithumb_krw=720.0,
        entry_binance_usdt=0.501,
        exit_binance_usdt=0.5,
        entry_kimp_pct=0.5,
        exit_kimp_pct=2.0,
        entry_usd_krw=1400.0,
        exit_usd_krw=1410.0,
        capital_krw=5_184.0,
        spot_pnl_krw=73.5,
        futures_pnl_usdt=0.0049,
        futures_pnl_krw=6.909,
        gross_pnl_krw=80.409,
        estimated_fees_krw=13.0,
        net_pnl_krw=67.409,
        return_pct=1.3003,
        entry_estimated=False,
        balance_before_at=before_at,
        balance_after_at=after_at,
        balance_before_total_krw=before_total_krw,
        balance_after_total_krw=before_total_krw + actual_pnl_krw,
        actual_pnl_krw=actual_pnl_krw,
        roe_pct=actual_pnl_krw / before_total_krw * 100,
        pnl_source="account_balance",
    )


class PerformanceReportTests(unittest.TestCase):
    def test_compounds_trade_roe_without_rebasing_history_after_a_deposit(self) -> None:
        trades = [
            actual_trade(
                "first",
                before_at="2026-07-01T00:00:00+00:00",
                after_at="2026-07-02T00:00:00+00:00",
                before_total_krw=100_000_000,
                actual_pnl_krw=1_000_000,
            ),
            actual_trade(
                "after-deposit",
                before_at="2026-07-03T00:00:00+00:00",
                after_at="2026-07-04T00:00:00+00:00",
                before_total_krw=200_000_000,
                actual_pnl_krw=2_000_000,
            ),
        ]

        report = build_performance_report(trades)

        self.assertEqual(report["summary"]["total_profit_krw"], 3_000_000)
        self.assertAlmostEqual(report["summary"]["overall_roe_pct"], 2.01)
        self.assertEqual(report["summary"]["actual_trade_count"], 2)
        self.assertEqual(report["summary"]["excluded_trade_count"], 0)
        self.assertAlmostEqual(report["series"][-1]["cumulative_roe_pct"], 2.01)

    def test_compares_each_trade_with_same_starting_balance_in_sp500(self) -> None:
        trades = [
            actual_trade(
                "first",
                before_at="2026-07-01T00:00:00+00:00",
                after_at="2026-07-02T00:00:00+00:00",
                before_total_krw=100_000_000,
                actual_pnl_krw=1_000_000,
            ),
            actual_trade(
                "second",
                before_at="2026-07-03T00:00:00+00:00",
                after_at="2026-07-04T00:00:00+00:00",
                before_total_krw=200_000_000,
                actual_pnl_krw=2_000_000,
            ),
        ]
        closes = [
            BenchmarkClose(date(2026, 7, 1), 100.0),
            BenchmarkClose(date(2026, 7, 2), 102.0),
            BenchmarkClose(date(2026, 7, 3), 102.0),
            BenchmarkClose(date(2026, 7, 4), 103.02),
        ]

        report = build_performance_report(trades, benchmark_closes=closes)

        self.assertAlmostEqual(report["summary"]["benchmark_profit_krw"], 4_000_000)
        self.assertAlmostEqual(report["summary"]["benchmark_roe_pct"], 3.02)
        self.assertTrue(report["benchmark"]["available"])
        self.assertAlmostEqual(report["series"][-1]["benchmark_cumulative_roe_pct"], 3.02)

    def test_excludes_legacy_estimates_without_actual_balance_snapshots(self) -> None:
        legacy = actual_trade(
            "legacy",
            before_at="2026-07-01T00:00:00+00:00",
            after_at="2026-07-02T00:00:00+00:00",
            before_total_krw=100_000_000,
            actual_pnl_krw=1_000_000,
        )
        legacy = TradeLog(
            **{
                **legacy.__dict__,
                "balance_before_total_krw": None,
                "balance_after_total_krw": None,
                "actual_pnl_krw": None,
                "roe_pct": None,
                "pnl_source": "model_estimate",
            }
        )

        report = build_performance_report([legacy])

        self.assertEqual(report["summary"]["actual_trade_count"], 0)
        self.assertEqual(report["summary"]["excluded_trade_count"], 1)
        self.assertEqual(report["series"], [])

    def test_fred_client_parses_daily_closes_and_skips_missing_observations(self) -> None:
        class Response:
            text = "observation_date,SP500\n2026-07-01,100.5\n2026-07-02,.\n"

            def raise_for_status(self) -> None:
                pass

        class Session:
            def get(self, url, *, params, timeout):
                self.request = (url, params, timeout)
                return Response()

        session = Session()
        client = FredSp500Client(session=session)

        closes = client.fetch_closes(date(2026, 7, 1), date(2026, 7, 2))

        self.assertEqual(closes, [BenchmarkClose(date(2026, 7, 1), 100.5)])
        self.assertEqual(session.request[1]["id"], "SP500")
        self.assertEqual(session.request[1]["cosd"], "2026-07-01")
        self.assertEqual(session.request[1]["coed"], "2026-07-02")


if __name__ == "__main__":
    unittest.main()
