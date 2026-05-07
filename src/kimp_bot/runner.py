from __future__ import annotations

import time

from kimp_bot.config import AppConfig
from kimp_bot.core import Action, MarketSnapshot, StrategyThresholds, decide_action
from kimp_bot.execution import Executor
from kimp_bot.exchanges import BinanceFuturesClient, BithumbSpotClient, StaticFxClient
from kimp_bot.state import PositionState


class BotRunner:
    def __init__(self, config: AppConfig) -> None:
        self.config = config
        self.binance = BinanceFuturesClient()
        self.bithumb = BithumbSpotClient()
        self.fx = StaticFxClient()
        self.executor = Executor(live_trading=config.trading.live_trading)
        self.position = PositionState(symbol=config.trading.symbol)

    def fetch_snapshot(self) -> MarketSnapshot:
        symbol = self.config.trading.symbol
        return MarketSnapshot(
            symbol=symbol,
            binance_usdt_price=self.binance.fetch_last_price(symbol).last,
            bithumb_krw_price=self.bithumb.fetch_last_price(symbol).last,
            usd_krw_rate=self.fx.fetch_usd_krw(),
        )

    def tick(self) -> tuple[MarketSnapshot, Action, str]:
        snapshot = self.fetch_snapshot()
        thresholds = StrategyThresholds(
            entry_kimp_below_pct=self.config.trading.entry_kimp_below_pct,
            exit_kimp_above_pct=self.config.trading.exit_kimp_above_pct,
            stop_loss_kimp_below_pct=self.config.trading.stop_loss_kimp_below_pct,
        )
        action = decide_action(snapshot.kimp_pct, self.position.is_open, thresholds)
        message = "No trade"

        if action is Action.OPEN:
            size = min(
                self.config.trading.base_order_size,
                self.config.trading.max_open_position_size,
            )
            result = self.executor.open_hedged_position(snapshot.symbol, size)
            self.position.open(size=size, kimp_pct=snapshot.kimp_pct)
            message = result.message
        elif action in {Action.CLOSE, Action.STOP_LOSS}:
            result = self.executor.close_hedged_position(snapshot.symbol, self.position.size)
            summary = self.position.close()
            message = f"{result.message}. Summary: {summary}"

        return snapshot, action, message

    def run_forever(self) -> None:
        while True:
            snapshot, action, message = self.tick()
            print(
                f"{snapshot.symbol} kimp={snapshot.kimp_pct:.3f}% "
                f"binance={snapshot.binance_usdt_price:.2f}USDT "
                f"bithumb={snapshot.bithumb_krw_price:.0f}KRW "
                f"fx={snapshot.usd_krw_rate:.2f} action={action.value} {message}",
                flush=True,
            )
            time.sleep(self.config.trading.poll_interval_seconds)
