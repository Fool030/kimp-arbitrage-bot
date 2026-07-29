from datetime import date, datetime, timezone
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from kimp_bot.performance import (
    BenchmarkClose,
    YahooSp500Client,
    build_performance_report,
    has_actual_trades,
)
from kimp_bot.state import TradeLog


def actual_trade(
    identifier: str,
    *,
    before_at: str,
    after_at: str,
    before_total_krw: float,
    actual_pnl_krw: float,
    capital_krw: float | None = None,
    before_usd_krw: float = 1400.0,
    after_usd_krw: float = 1400.0,
    roe_mode: str = "deployed_capital",
) -> TradeLog:
    deployed_capital_krw = capital_krw or before_total_krw
    roe_capital_krw = 20_000 if roe_mode == "initial_capital_test" else deployed_capital_krw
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
        entry_usd_krw=before_usd_krw,
        exit_usd_krw=after_usd_krw,
        capital_krw=deployed_capital_krw,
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
        balance_before_usd_krw=before_usd_krw,
        balance_after_usd_krw=after_usd_krw,
        actual_pnl_krw=actual_pnl_krw,
        roe_pct=actual_pnl_krw / roe_capital_krw * 100,
        pnl_source="constant_fx_balance",
        deployed_capital_krw=deployed_capital_krw,
        roe_capital_krw=roe_capital_krw,
        roe_mode=roe_mode,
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

    def test_uses_deployed_capital_instead_of_total_account_equity(self) -> None:
        trade = actual_trade(
            "capital",
            before_at="2026-07-01T00:00:00+00:00",
            after_at="2026-07-02T00:00:00+00:00",
            before_total_krw=100_000_000,
            capital_krw=10_000_000,
            actual_pnl_krw=1_000_000,
        )

        report = build_performance_report([trade])

        self.assertAlmostEqual(report["summary"]["overall_roe_pct"], 10.0)
        self.assertEqual(report["series"][-1]["starting_capital_krw"], 10_000_000)

    def test_test_mode_uses_cumulative_profit_over_fixed_initial_capital(self) -> None:
        trades = [
            actual_trade(
                "historical-live-trade",
                before_at="2026-06-29T00:00:00+00:00",
                after_at="2026-06-30T00:00:00+00:00",
                before_total_krw=100_000_000,
                actual_pnl_krw=50_000,
            ),
            actual_trade(
                "first",
                before_at="2026-07-01T00:00:00+00:00",
                after_at="2026-07-02T00:00:00+00:00",
                before_total_krw=100_000_000,
                capital_krw=10_000_000,
                actual_pnl_krw=1_000,
                roe_mode="initial_capital_test",
            ),
            actual_trade(
                "second",
                before_at="2026-07-03T00:00:00+00:00",
                after_at="2026-07-04T00:00:00+00:00",
                before_total_krw=100_001_000,
                capital_krw=12_000_000,
                actual_pnl_krw=1_000,
                roe_mode="initial_capital_test",
            ),
        ]

        report = build_performance_report(trades, initial_capital_krw=20_000)

        self.assertTrue(has_actual_trades(trades, test_mode_only=True))
        self.assertEqual(report["roe"]["mode"], "initial_capital_test")
        self.assertEqual(report["summary"]["actual_trade_count"], 2)
        self.assertEqual(report["summary"]["excluded_trade_count"], 1)
        self.assertEqual(report["summary"]["starting_capital_krw"], 20_000)
        self.assertAlmostEqual(report["summary"]["overall_roe_pct"], 10.0)
        self.assertAlmostEqual(report["series"][1]["cumulative_roe_pct"], 5.0)
        self.assertAlmostEqual(report["series"][2]["cumulative_roe_pct"], 10.0)
        self.assertEqual(report["series"][2]["starting_capital_krw"], 20_000)

    def test_test_mode_excludes_historical_balance_backed_trades(self) -> None:
        historical = actual_trade(
            "historical-live-trade",
            before_at="2026-07-26T00:00:00+00:00",
            after_at="2026-07-27T00:00:00+00:00",
            before_total_krw=4_900_000,
            actual_pnl_krw=-15_752,
        )

        report = build_performance_report(
            [historical],
            initial_capital_krw=20_000,
        )

        self.assertFalse(has_actual_trades([historical], test_mode_only=True))
        self.assertEqual(report["summary"]["actual_trade_count"], 0)
        self.assertEqual(report["summary"]["excluded_trade_count"], 1)
        self.assertEqual(report["series"], [])

    def test_rejects_non_positive_test_initial_capital(self) -> None:
        with self.assertRaisesRegex(ValueError, "must be positive"):
            build_performance_report([], initial_capital_krw=0)

    def test_uses_intraday_sp500_levels_for_a_trade_within_one_calendar_day(self) -> None:
        trade = actual_trade(
            "intraday",
            before_at="2026-07-21T13:35:00+00:00",
            after_at="2026-07-21T14:05:00+00:00",
            before_total_krw=100_000_000,
            actual_pnl_krw=1_000_000,
        )
        closes = [
            BenchmarkClose(
                date(2026, 7, 21),
                100.0,
                at=datetime(2026, 7, 21, 13, 30, tzinfo=timezone.utc),
            ),
            BenchmarkClose(
                date(2026, 7, 21),
                101.0,
                at=datetime(2026, 7, 21, 14, 0, tzinfo=timezone.utc),
            ),
        ]

        report = build_performance_report([trade], benchmark_closes=closes)

        self.assertAlmostEqual(report["summary"]["benchmark_roe_pct"], 1.0)
        self.assertAlmostEqual(report["summary"]["benchmark_profit_krw"], 1_000_000)

    def test_excludes_usd_krw_change_from_constant_currency_sp500_return(self) -> None:
        trade = actual_trade(
            "fx",
            before_at="2026-07-01T00:00:00+00:00",
            after_at="2026-07-02T00:00:00+00:00",
            before_total_krw=100_000_000,
            actual_pnl_krw=1_000_000,
            before_usd_krw=1300.0,
            after_usd_krw=1430.0,
        )
        closes = [
            BenchmarkClose(date(2026, 7, 1), 100.0),
            BenchmarkClose(date(2026, 7, 2), 110.0),
        ]

        report = build_performance_report([trade], benchmark_closes=closes)

        self.assertAlmostEqual(report["summary"]["benchmark_roe_pct"], 10.0)
        self.assertAlmostEqual(report["summary"]["benchmark_profit_krw"], 10_000_000)
        self.assertFalse(report["benchmark"]["includes_currency_conversion"])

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

    def test_excludes_legacy_current_fx_balance_profit(self) -> None:
        legacy = actual_trade(
            "legacy-current-fx",
            before_at="2026-07-01T00:00:00+00:00",
            after_at="2026-07-02T00:00:00+00:00",
            before_total_krw=100_000_000,
            actual_pnl_krw=1_000_000,
        )
        legacy = TradeLog(**{**legacy.__dict__, "pnl_source": "account_balance"})

        report = build_performance_report([legacy])

        self.assertEqual(report["summary"]["actual_trade_count"], 0)
        self.assertEqual(report["summary"]["excluded_trade_count"], 1)

    def test_yahoo_client_parses_timestamped_closes_and_skips_missing_values(self) -> None:
        first_at = datetime(2026, 7, 21, 13, 30, tzinfo=timezone.utc)
        second_at = datetime(2026, 7, 21, 13, 35, tzinfo=timezone.utc)
        live_at = datetime(2026, 7, 21, 15, 37, 12, tzinfo=timezone.utc)

        class Response:
            def raise_for_status(self) -> None:
                pass

            def json(self) -> dict:
                return {
                    "chart": {
                        "error": None,
                        "result": [
                            {
                                "meta": {"symbol": "^GSPC"},
                                "timestamp": [
                                    int(first_at.timestamp()),
                                    int(second_at.timestamp()),
                                    int(live_at.timestamp()),
                                ],
                                "indicators": {"quote": [{"close": [6300.5, None, 6301.0]}]},
                            }
                        ],
                    }
                }

        class Session:
            def get(self, url, **kwargs):
                self.request = (url, kwargs)
                return Response()

        session = Session()
        client = YahooSp500Client(session=session)

        closes = client.fetch_closes()

        close_at = first_at.replace(hour=14)
        self.assertEqual(
            closes,
            [
                BenchmarkClose(date(2026, 7, 21), 6300.5, at=close_at),
                BenchmarkClose(date(2026, 7, 21), 6301.0, at=live_at),
            ],
        )
        self.assertEqual(closes[0].at, close_at)
        self.assertEqual(closes[1].at, live_at)
        self.assertEqual(session.request[1]["params"]["range"], "2y")
        self.assertEqual(session.request[1]["params"]["interval"], "1h")
        self.assertNotIn("period1", session.request[1]["params"])
        self.assertNotIn("period2", session.request[1]["params"])


if __name__ == "__main__":
    unittest.main()
