from datetime import datetime, timezone

from kimp_bot.core import Action, MarketSnapshot, Quote
from kimp_bot.runner import BotRunner


class StrategyCycleService:
    def __init__(self) -> None:
        self.cycles = 0
        quote = Quote(bid=1.0, ask=1.0, last=1.0)
        self.snapshot = MarketSnapshot(
            symbol="XRP",
            binance=quote,
            bithumb=quote,
            usd_krw=quote,
            usdt_krw=None,
            fx_source="test",
            fx_as_of=datetime.now(timezone.utc),
            fx_is_fallback=False,
            timestamp=datetime.now(timezone.utc),
        )

    def refresh_once(self) -> MarketSnapshot:
        self.cycles += 1
        return self.snapshot

    def get_state(self) -> dict:
        return {
            "status": {
                "last_action": "open",
                "errors": {},
            }
        }


def test_tick_refreshes_the_strategy_signal_without_running_orders() -> None:
    service = StrategyCycleService()
    runner = BotRunner.__new__(BotRunner)
    runner.service = service

    snapshot, action, message = runner.tick()

    assert snapshot is service.snapshot
    assert action is Action.OPEN
    assert message == "Snapshot refreshed"
    assert service.cycles == 1
