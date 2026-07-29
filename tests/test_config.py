from dataclasses import replace
from pathlib import Path
import os
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from kimp_bot.config import _validate, default_config, load_config


class ConfigTests(unittest.TestCase):
    def test_safe_requested_defaults(self) -> None:
        config = default_config()
        self.assertEqual(config.trading.symbol, "XRP")
        self.assertEqual(config.trading.entry_kimp_below_pct, 0.0)
        self.assertEqual(config.trading.exit_kimp_above_pct, 1.5)
        self.assertEqual(config.trading.leverage, 2)
        self.assertEqual(config.trading.estimated_fee_bps_per_leg, 4.0)
        self.assertLessEqual(
            config.trading.order_amount_krw,
            config.risk.max_experiment_krw,
        )
        self.assertFalse(config.trading.live_trading)
        self.assertFalse(config.performance.test_mode)
        self.assertEqual(config.performance.initial_capital_krw, 20_000)
        self.assertFalse(hasattr(config.risk, "require_session_arm"))
        self.assertFalse(hasattr(config, "binance_market_type"))
        self.assertFalse(hasattr(config, "bithumb_market_type"))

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
        with self.assertRaisesRegex(ValueError, "force close < warning"):
            _validate(
                replace(
                    config,
                    risk=replace(
                        config.risk,
                        liquidation_force_close_distance_pct=25,
                    ),
                )
            )
        with self.assertRaisesRegex(ValueError, "warning < force close"):
            _validate(
                replace(
                    config,
                    risk=replace(config.risk, margin_ratio_warning_pct=90),
                )
            )
        with self.assertRaisesRegex(ValueError, "force close < warning < 0"):
            _validate(
                replace(
                    config,
                    risk=replace(config.risk, short_roe_force_close_pct=-60),
                )
            )
        with self.assertRaisesRegex(ValueError, "initial_capital_krw must be positive"):
            _validate(
                replace(
                    config,
                    performance=replace(
                        config.performance,
                        initial_capital_krw=0,
                    ),
                )
            )

    def test_performance_test_mode_is_loaded_with_fixed_initial_capital(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            config_path = Path(temporary) / "settings.yaml"
            config_path.write_text(
                "performance:\n  test_mode: true\n  initial_capital_krw: 20000\n",
                encoding="utf-8",
            )

            config = load_config(config_path)

        self.assertTrue(config.performance.test_mode)
        self.assertEqual(config.performance.initial_capital_krw, 20_000)

    def test_telegram_credentials_are_loaded_from_environment(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            missing_config = Path(temporary) / "missing.yaml"
            with patch.dict(
                os.environ,
                {"TELEGRAM_BOT_TOKEN": "bot-token", "TELEGRAM_CHAT_ID": "chat-id"},
            ):
                config = load_config(missing_config)

        self.assertTrue(config.telegram.enabled)
        self.assertEqual(config.telegram.bot_token, "bot-token")
        self.assertEqual(config.telegram.chat_id, "chat-id")

    def test_partial_telegram_configuration_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            missing_config = Path(temporary) / "missing.yaml"
            with patch.dict(
                os.environ,
                {"TELEGRAM_BOT_TOKEN": "bot-token", "TELEGRAM_CHAT_ID": ""},
            ):
                with self.assertRaisesRegex(ValueError, "must be configured together"):
                    load_config(missing_config)

    def test_removed_execution_settings_cannot_weaken_fixed_safety_rules(self) -> None:
        invalid_settings = (
            (
                "risk:\n  require_session_arm: false\n",
                "always requires a session arm",
            ),
            (
                "exchanges:\n  binance:\n    market_type: spot\n",
                "binance.market_type is fixed to swap",
            ),
            (
                "exchanges:\n  bithumb:\n    market_type: swap\n",
                "bithumb.market_type is fixed to spot",
            ),
        )
        with tempfile.TemporaryDirectory() as temporary:
            config_path = Path(temporary) / "settings.yaml"
            for payload, error in invalid_settings:
                with self.subTest(payload=payload):
                    config_path.write_text(payload, encoding="utf-8")
                    with self.assertRaisesRegex(ValueError, error):
                        load_config(config_path)
