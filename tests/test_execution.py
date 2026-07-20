from dataclasses import replace
from pathlib import Path
import sys
import unittest

import ccxt

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from kimp_bot.config import default_config
from kimp_bot.core import MarketSnapshot, Quote
from kimp_bot.execution import ExecutionError, Executor
from kimp_bot.exchanges import BinanceFuturesClient, OrderFill


class FakeBithumb:
    def __init__(self) -> None:
        self.buy_calls: list[float] = []
        self.sell_calls: list[float] = []

    def market_steps(self, symbol: str) -> tuple[float, float]:
        return 0.0001, 0.01

    def place_limit_buy(
        self,
        symbol,
        amount,
        limit_price,
        timeout_seconds,
        capital_cap_krw,
    ):
        self.buy_calls.append(amount)
        return OrderFill("spot-1", amount, limit_price, amount * limit_price, "closed")

    def place_market_sell(self, symbol: str, amount: float):
        self.sell_calls.append(amount)
        return OrderFill("spot-sell", amount, 700, amount * 700, "closed")


class FailingBinance:
    def base_amount_step(self, symbol: str) -> float:
        return 0.1

    def set_leverage(self, symbol: str, leverage: int) -> None:
        pass

    def place_short(self, symbol: str, amount: float):
        raise RuntimeError("test hedge failure")


class OversizedFillBinance(FailingBinance):
    def __init__(self) -> None:
        self.close_calls: list[float] = []

    def place_short(self, symbol: str, amount: float):
        return OrderFill("short-1", amount, 2.0, amount * 2.0, "closed")

    def close_short(self, symbol: str, amount: float):
        self.close_calls.append(amount)
        return OrderFill("short-close", amount, 2.0, amount * 2.0, "closed")


class SuccessfulBinance(FailingBinance):
    def __init__(self) -> None:
        self.short_calls: list[float] = []

    def place_short(self, symbol: str, amount: float):
        self.short_calls.append(amount)
        return OrderFill("short-1", amount, 0.5, amount * 0.5, "closed")


class FuturesMarketExchange:
    precisionMode = ccxt.TICK_SIZE

    def load_markets(self) -> None:
        pass

    def market(self, symbol: str) -> dict:
        return {"contractSize": 1.0, "precision": {"amount": 0.1}}


def snapshot() -> MarketSnapshot:
    return MarketSnapshot.now(
        "XRP",
        Quote(bid=0.50, ask=0.501, last=0.5005),
        Quote(bid=699, ask=700, last=699.5),
        Quote(bid=1398, ask=1402, last=1400),
    )


class ExecutionTests(unittest.TestCase):
    def test_binance_base_amount_step_is_expressed_in_xrp(self) -> None:
        client = BinanceFuturesClient()
        client.exchange = FuturesMarketExchange()

        self.assertEqual(client.base_amount_step("XRP"), 0.1)

    def test_live_open_uses_same_binance_aligned_base_size_for_both_legs(self) -> None:
        bithumb = FakeBithumb()
        binance = SuccessfulBinance()
        executor = Executor(bithumb, binance, live_trading=True)
        config = default_config()
        settings = replace(config.trading, order_amount_krw=5_250)

        result = executor.open_hedged_position(
            snapshot(),
            settings,
            config.risk.max_experiment_krw,
        )

        self.assertEqual(result.plan.base_size, 4.9)
        self.assertEqual(bithumb.buy_calls, [4.9])
        self.assertEqual(binance.short_calls, [4.9])
        self.assertEqual(bithumb.sell_calls, [])

    def test_dry_run_uses_capped_equal_size_legs(self) -> None:
        bithumb = FakeBithumb()
        executor = Executor(bithumb, FailingBinance(), live_trading=False)
        config = default_config()
        result = executor.open_hedged_position(
            snapshot(),
            config.trading,
            config.risk.max_experiment_krw,
        )
        self.assertFalse(result.live)
        self.assertEqual(result.matched_size, result.plan.base_size)
        self.assertLessEqual(result.plan.maximum_committed_capital_krw, 10_000)
        self.assertLess(result.plan.maximum_spot_spend_krw, 10_000)
        self.assertEqual(bithumb.sell_calls, [])

    def test_spot_is_compensated_when_futures_hedge_fails(self) -> None:
        bithumb = FakeBithumb()
        executor = Executor(bithumb, FailingBinance(), live_trading=True)
        config = default_config()
        with self.assertRaises(ExecutionError) as caught:
            executor.open_hedged_position(
                snapshot(),
                config.trading,
                config.risk.max_experiment_krw,
            )
        self.assertIn("RuntimeError: test hedge failure", str(caught.exception))
        self.assertEqual(len(bithumb.sell_calls), 1)
        self.assertGreater(bithumb.sell_calls[0], 0)

    def test_both_legs_are_unwound_if_actual_capital_exceeds_cap(self) -> None:
        bithumb = FakeBithumb()
        binance = OversizedFillBinance()
        executor = Executor(bithumb, binance, live_trading=True)
        config = default_config()
        with self.assertRaises(ExecutionError):
            executor.open_hedged_position(
                snapshot(),
                config.trading,
                config.risk.max_experiment_krw,
            )
        self.assertEqual(len(bithumb.sell_calls), 1)
        self.assertEqual(len(binance.close_calls), 1)
