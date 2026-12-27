from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from kimp_bot.risk import (
    RiskViolation,
    assess_binance_liquidation_risk,
    assert_live_order_cap,
    build_maximum_open_order_plan,
    build_open_order_plan,
)


class RiskTests(unittest.TestCase):
    def test_binance_liquidation_risk_uses_the_most_severe_trigger(self) -> None:
        warning = assess_binance_liquidation_risk(
            mark_price_usdt=1.0,
            liquidation_price_usdt=1.15,
            margin_ratio_pct=65,
            maintenance_margin_usdt=6.5,
            short_roe_pct=-75,
            warning_liquidation_distance_pct=20,
            force_close_liquidation_distance_pct=5,
            warning_margin_ratio_pct=60,
            force_close_margin_ratio_pct=85,
            warning_short_roe_pct=-70,
            force_close_short_roe_pct=-85,
        )
        critical = assess_binance_liquidation_risk(
            mark_price_usdt=1.0,
            liquidation_price_usdt=1.04,
            margin_ratio_pct=65,
            maintenance_margin_usdt=6.5,
            short_roe_pct=-75,
            warning_liquidation_distance_pct=20,
            force_close_liquidation_distance_pct=5,
            warning_margin_ratio_pct=60,
            force_close_margin_ratio_pct=85,
            warning_short_roe_pct=-70,
            force_close_short_roe_pct=-85,
        )

        self.assertEqual(warning.level, "warning")
        self.assertEqual(
            warning.triggers,
            ("liquidation_distance", "margin_ratio", "short_roe"),
        )
        self.assertAlmostEqual(warning.liquidation_distance_pct, 15)
        self.assertEqual(critical.level, "critical")
        self.assertEqual(critical.triggers, ("liquidation_distance",))

    def test_maximum_plan_reserves_round_trip_fees_from_free_balances(self) -> None:
        without_fees = build_maximum_open_order_plan(
            spot_free_krw=10_000,
            futures_free_usdt=100,
            spot_ask_krw=1_000,
            futures_price_usdt=1,
            usd_krw=1_000,
            slippage_bps=0,
            leverage=2,
            estimated_fee_bps_per_leg=0,
            amount_step=0.1,
            price_step=1,
        )
        with_fees = build_maximum_open_order_plan(
            spot_free_krw=10_000,
            futures_free_usdt=100,
            spot_ask_krw=1_000,
            futures_price_usdt=1,
            usd_krw=1_000,
            slippage_bps=0,
            leverage=2,
            estimated_fee_bps_per_leg=100,
            amount_step=0.1,
            price_step=1,
        )

        self.assertEqual(without_fees.base_size, 9.9)
        self.assertEqual(with_fees.base_size, 9.7)
        self.assertLess(with_fees.requested_krw, without_fees.requested_krw)

    def test_maximum_plan_matches_the_smaller_leveraged_exchange_capacity(self) -> None:
        plan = build_maximum_open_order_plan(
            spot_free_krw=90_000,
            futures_free_usdt=50,
            spot_ask_krw=1_000,
            futures_price_usdt=1,
            usd_krw=1_000,
            slippage_bps=0,
            leverage=2,
            estimated_fee_bps_per_leg=0,
            amount_step=0.001,
            price_step=1,
        )

        self.assertEqual(plan.limiting_venue, "bithumb")
        self.assertAlmostEqual(plan.maximum_hedge_notional_krw, 89_910)
        self.assertAlmostEqual(plan.maximum_futures_margin_krw, 44_955)
        self.assertEqual(plan.requested_krw, 134_865)

        foreign_limited = build_maximum_open_order_plan(
            spot_free_krw=120_000,
            futures_free_usdt=50,
            spot_ask_krw=1_000,
            futures_price_usdt=1,
            usd_krw=1_000,
            slippage_bps=0,
            leverage=2,
            estimated_fee_bps_per_leg=0,
            amount_step=0.001,
            price_step=1,
        )

        self.assertEqual(foreign_limited.limiting_venue, "binance")
        self.assertLess(foreign_limited.maximum_hedge_notional_krw, 100_000)

    def test_maximum_plan_uses_leverage_and_futures_margin_buffer(self) -> None:
        common = {
            "spot_free_krw": 1_000_000,
            "futures_free_usdt": 10,
            "spot_ask_krw": 1_000,
            "futures_price_usdt": 1,
            "usd_krw": 1_000,
            "slippage_bps": 0,
            "estimated_fee_bps_per_leg": 100,
            "amount_step": 1,
            "price_step": 1,
        }

        one_x = build_maximum_open_order_plan(leverage=1, **common)
        two_x = build_maximum_open_order_plan(leverage=2, **common)

        self.assertEqual(one_x.base_size, 9)
        self.assertEqual(two_x.base_size, 18)
        self.assertGreater(two_x.requested_krw, one_x.requested_krw)

    def test_plan_never_exceeds_configured_cap_at_worst_limit_price(self) -> None:
        capital_cap = 12_000
        plan = build_open_order_plan(
            requested_krw=capital_cap,
            spot_ask_krw=712.34,
            futures_price_usdt=0.5,
            usd_krw=1400,
            slippage_bps=40,
            leverage=2,
            capital_cap_krw=capital_cap,
            amount_step=0.0001,
            price_step=0.01,
        )
        self.assertLessEqual(plan.maximum_committed_capital_krw, capital_cap)
        self.assertAlmostEqual(
            plan.maximum_committed_capital_krw,
            plan.maximum_spot_spend_krw + plan.maximum_futures_margin_krw,
        )
        self.assertLessEqual(
            plan.base_size * plan.max_limit_price_krw,
            capital_cap,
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
                capital_cap_krw=10_000,
            )
        with self.assertRaises(RiskViolation):
            assert_live_order_cap(10_000.01, 10_000)

    def test_leverage_above_two_is_rejected(self) -> None:
        with self.assertRaises(RiskViolation):
            build_open_order_plan(
                requested_krw=9_000,
                spot_ask_krw=700,
                futures_price_usdt=0.5,
                usd_krw=1400,
                slippage_bps=0,
                leverage=3,
                capital_cap_krw=10_000,
            )
