from __future__ import annotations

import time

from kimp_bot.config import AppConfig
from kimp_bot.core import Action, MarketSnapshot
from kimp_bot.service import TradingService


class BotRunner:
    """Compatibility facade for scripts that used the original console runner."""

    def __init__(self, config: AppConfig) -> None:
        self.service = TradingService(config)

    def tick(self) -> tuple[MarketSnapshot, Action, str]:
        snapshot = self.service.poll_once(evaluate=False)
        state = self.service.get_state()
        action = Action(state["status"]["last_action"])
        errors = state["status"]["errors"]
        message = " · ".join(errors.values()) if errors else "Snapshot refreshed"
        return snapshot, action, message

    def run_forever(self) -> None:
        while True:
            snapshot, action, message = self.tick()
            print(
                f"{snapshot.symbol} kimp={snapshot.kimp_pct:.3f}% "
                f"binance={snapshot.binance.last:.4f}USDT "
                f"bithumb={snapshot.bithumb.last:.2f}KRW "
                f"fx={snapshot.usd_krw.last:.2f} action={action.value} {message}",
                flush=True,
            )
            time.sleep(self.service.settings.poll_interval_seconds)
