from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from kimp_bot.core import Action, StrategyThresholds, calculate_kimp_pct, decide_action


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
        self.assertEqual(decide_action(0.9, False, thresholds), Action.OPEN)

    def test_decide_close_when_kimp_reaches_target(self) -> None:
        thresholds = StrategyThresholds(
            entry_kimp_below_pct=1.0,
            exit_kimp_above_pct=2.0,
            stop_loss_kimp_below_pct=0.2,
        )
        self.assertEqual(decide_action(2.1, True, thresholds), Action.CLOSE)

    def test_decide_stop_loss_when_kimp_falls_after_entry(self) -> None:
        thresholds = StrategyThresholds(
            entry_kimp_below_pct=1.0,
            exit_kimp_above_pct=2.0,
            stop_loss_kimp_below_pct=0.2,
        )
        self.assertEqual(decide_action(0.1, True, thresholds), Action.STOP_LOSS)


if __name__ == "__main__":
    unittest.main()
