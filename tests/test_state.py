from pathlib import Path
import json
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from kimp_bot.state import TradeLog, TradeLogStore


def trade_log(identifier: str, closed_at: str) -> TradeLog:
    return TradeLog(
        id=identifier,
        symbol="XRP",
        mode="simulation",
        opened_at="2026-07-21T00:00:00+00:00",
        closed_at=closed_at,
        close_reason="manual",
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
    )


class TradeLogStoreTests(unittest.TestCase):
    def test_logs_are_persisted_and_loaded_latest_first(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "trading_logs.json"
            store = TradeLogStore(path)
            store.append(trade_log("older", "2026-07-21T01:00:00+00:00"))
            store.append(trade_log("newer", "2026-07-21T02:00:00+00:00"))

            reloaded = TradeLogStore(path).load(limit=1)

        self.assertEqual([item.id for item in reloaded], ["newer"])

    def test_legacy_log_without_balance_fields_remains_readable(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "trading_logs.json"
            legacy = trade_log("legacy", "2026-07-21T01:00:00+00:00").__dict__.copy()
            path.write_text(json.dumps([legacy]), encoding="utf-8")

            reloaded = TradeLogStore(path).load()

        self.assertEqual(reloaded[0].id, "legacy")
        self.assertIsNone(reloaded[0].actual_pnl_krw)
        self.assertIsNone(reloaded[0].roe_pct)
        self.assertEqual(reloaded[0].pnl_source, "model_estimate")


if __name__ == "__main__":
    unittest.main()
