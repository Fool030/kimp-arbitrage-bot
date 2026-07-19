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
        self.assertLessEqual(config.trading.order_amount_krw, 10_000)
        self.assertFalse(config.trading.live_trading)

    def test_config_cannot_raise_cap_or_leverage(self) -> None:
        config = default_config()
        with self.assertRaises(ValueError):
            _validate(replace(config, trading=replace(config.trading, order_amount_krw=10_001)))
        with self.assertRaises(ValueError):
            _validate(replace(config, trading=replace(config.trading, leverage=3)))
