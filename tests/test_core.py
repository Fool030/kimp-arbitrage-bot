from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from kimp_bot.core import (
    Action,
    MarketSnapshot,
    Quote,
    StrategyThresholds,
    calculate_kimp_pct,
    calculate_pnl,
    decide_action,
)


class CoreTests(unittest.TestCase):
    def test_calculate_kimp_pct(self) -> None:
        self.assertAlmostEqual(
            calculate_kimp_pct(
                korean_price_krw=140_000_000,
                overseas_price_usd=100_000,
                usd_krw_rate=1350,
            ),
            3.7037037,
        )

    def test_calculate_kimp_rejects_invalid_inputs(self) -> None:
        with self.assertRaises(ValueError):
            calculate_kimp_pct(0, 100_000, 1350)

    def test_decide_open_when_kimp_is_low_and_no_position(self) -> None:
        thresholds = StrategyThresholds(
            entry_kimp_below_pct=1.0,
            exit_kimp_above_pct=2.0,
            stop_loss_kimp_below_pct=0.2,
        )
        self.assertEqual(
            decide_action(
                entry_kimp_pct=0.9,
                exit_kimp_pct=4.0,
                has_open_position=False,
                thresholds=thresholds,
            ),
            Action.OPEN,
        )

    def test_decide_close_when_kimp_reaches_target(self) -> None:
        thresholds = StrategyThresholds(
            entry_kimp_below_pct=1.0,
            exit_kimp_above_pct=2.0,
            stop_loss_kimp_below_pct=0.2,
        )
        self.assertEqual(
            decide_action(
                entry_kimp_pct=-3.0,
                exit_kimp_pct=2.1,
                has_open_position=True,
                thresholds=thresholds,
            ),
            Action.CLOSE,
        )

    def test_decide_stop_loss_when_kimp_falls_after_entry(self) -> None:
        thresholds = StrategyThresholds(
            entry_kimp_below_pct=1.0,
            exit_kimp_above_pct=2.0,
            stop_loss_kimp_below_pct=0.2,
        )
        self.assertEqual(
            decide_action(
                entry_kimp_pct=4.0,
                exit_kimp_pct=0.1,
                has_open_position=True,
                thresholds=thresholds,
            ),
            Action.STOP_LOSS,
        )

    def test_pnl_attribution_reconciles_to_gross_pnl(self) -> None:
        pnl = calculate_pnl(
            size=10,
            entry_bithumb_krw=700,
            entry_binance_usdt=0.5,
            entry_usd_krw=1400,
            current_bithumb_krw=735,
            current_binance_usdt=0.51,
            current_usd_krw=1420,
            estimated_fees_krw=12,
        )
        self.assertAlmostEqual(pnl.gross_pnl_krw, pnl.premium_pnl_krw + pnl.fx_pnl_krw)
        self.assertAlmostEqual(pnl.gross_pnl_krw, pnl.spot_pnl_krw + pnl.futures_pnl_krw)
        self.assertAlmostEqual(pnl.net_pnl_krw, pnl.gross_pnl_krw - 12)

    def test_strategy_uses_executable_entry_and_exit_spreads(self) -> None:
        thresholds = StrategyThresholds(
            entry_kimp_below_pct=0.0,
            exit_kimp_above_pct=1.5,
            stop_loss_kimp_below_pct=-1.5,
        )
        self.assertEqual(
            decide_action(-0.1, 0.2, False, thresholds),
            Action.OPEN,
        )
        self.assertEqual(
            decide_action(
                entry_kimp_pct=0.4,
                exit_kimp_pct=1.6,
                has_open_position=True,
                thresholds=thresholds,
            ),
            Action.CLOSE,
        )

    def test_strategy_can_hold_or_ignore_a_disabled_stop_loss(self) -> None:
        thresholds = StrategyThresholds(
            entry_kimp_below_pct=0.0,
            exit_kimp_above_pct=1.5,
            stop_loss_kimp_below_pct=-1.5,
            stop_loss_enabled=False,
        )
        self.assertEqual(
            decide_action(
                entry_kimp_pct=0.1,
                exit_kimp_pct=-2.0,
                has_open_position=False,
                thresholds=thresholds,
            ),
            Action.HOLD,
        )
        self.assertEqual(
            decide_action(
                entry_kimp_pct=-2.0,
                exit_kimp_pct=-2.0,
                has_open_position=True,
                thresholds=thresholds,
            ),
            Action.HOLD,
        )

    def test_strategy_threshold_boundaries_are_inclusive(self) -> None:
        thresholds = StrategyThresholds(
            entry_kimp_below_pct=1.0,
            exit_kimp_above_pct=2.0,
            stop_loss_kimp_below_pct=0.2,
        )
        self.assertEqual(decide_action(1.0, 3.0, False, thresholds), Action.OPEN)
        self.assertEqual(decide_action(3.0, 0.2, True, thresholds), Action.STOP_LOSS)
        self.assertEqual(decide_action(0.0, 2.0, True, thresholds), Action.CLOSE)

    def test_kimp_uses_usd_fx_not_bithumb_usdt_price(self) -> None:
        snapshot = MarketSnapshot.now(
            "XRP",
            Quote(bid=1.0, ask=1.0, last=1.0),
            Quote(bid=1_420, ask=1_420, last=1_420),
            Quote(bid=1_400, ask=1_400, last=1_400),
            usdt_krw=Quote(bid=1_500, ask=1_500, last=1_500),
        )
        self.assertAlmostEqual(snapshot.kimp_pct, (1_420 / 1_400 - 1) * 100)
        self.assertAlmostEqual(snapshot.usdt_fx_gap_pct, (1_500 / 1_400 - 1) * 100)


if __name__ == "__main__":
    unittest.main()
