from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from kimp_bot.config import HARD_MAX_EXPERIMENT_KRW
from kimp_bot.risk import RiskViolation, assert_live_order_cap, build_open_order_plan


class RiskTests(unittest.TestCase):
    def test_plan_never_exceeds_hard_cap_at_worst_limit_price(self) -> None:
        plan = build_open_order_plan(
            requested_krw=10_000,
            spot_ask_krw=712.34,
            futures_price_usdt=0.5,
            usd_krw=1400,
            slippage_bps=40,
            leverage=2,
            amount_step=0.0001,
            price_step=0.01,
        )
        self.assertLessEqual(plan.maximum_committed_capital_krw, HARD_MAX_EXPERIMENT_KRW)
        self.assertAlmostEqual(
            plan.maximum_committed_capital_krw,
            plan.maximum_spot_spend_krw + plan.maximum_futures_margin_krw,
        )
        self.assertLessEqual(
            plan.base_size * plan.max_limit_price_krw,
            HARD_MAX_EXPERIMENT_KRW,
        )

    def test_amount_above_cap_is_rejected(self) -> None:
        with self.assertRaises(RiskViolation):
            build_open_order_plan(
                requested_krw=10_000.01,
                spot_ask_krw=700,
                futures_price_usdt=0.5,
                usd_krw=1400,
                slippage_bps=0,
                leverage=2,
            )
        with self.assertRaises(RiskViolation):
            assert_live_order_cap(10_000.01)

    def test_leverage_above_two_is_rejected(self) -> None:
        with self.assertRaises(RiskViolation):
            build_open_order_plan(
                requested_krw=9_000,
                spot_ask_krw=700,
                futures_price_usdt=0.5,
                usd_krw=1400,
                slippage_bps=0,
                leverage=3,
            )
