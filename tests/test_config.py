from dataclasses import replace
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from kimp_bot.config import _validate, default_config


class ConfigTests(unittest.TestCase):
    def test_safe_requested_defaults(self) -> None:
        config = default_config()
        self.assertEqual(config.trading.symbol, "XRP")
        self.assertEqual(config.trading.entry_kimp_below_pct, 0.0)
        self.assertEqual(config.trading.exit_kimp_above_pct, 1.5)
        self.assertEqual(config.trading.leverage, 2)
        self.assertLessEqual(
            config.trading.order_amount_krw,
            config.risk.max_experiment_krw,
        )
        self.assertFalse(config.trading.live_trading)

    def test_cap_is_configurable_but_order_cannot_exceed_it(self) -> None:
        config = default_config()
        raised_cap = replace(config.risk, max_experiment_krw=12_000)
        validated = _validate(
            replace(
                config,
                trading=replace(config.trading, order_amount_krw=12_000),
                risk=raised_cap,
            )
        )
        self.assertEqual(validated.risk.max_experiment_krw, 12_000)
        with self.assertRaises(ValueError):
            _validate(
                replace(
                    config,
                    trading=replace(config.trading, order_amount_krw=12_001),
                    risk=raised_cap,
                )
            )

    def test_invalid_risk_and_leverage_settings_are_rejected(self) -> None:
        config = default_config()
        with self.assertRaises(ValueError):
            _validate(replace(config, risk=replace(config.risk, max_experiment_krw=0)))
        with self.assertRaises(ValueError):
            _validate(replace(config, trading=replace(config.trading, leverage=3)))
