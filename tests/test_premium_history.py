from datetime import datetime, timedelta, timezone
import json
from unittest.mock import Mock

import pytest

from kimp_bot import premium_history
from kimp_bot.config import default_config
from kimp_bot.core import MarketSnapshot, Quote
from kimp_bot.premium_history import PremiumHistoryStore
from kimp_bot.service import TradingService
from kimp_bot.state import PositionStore
from tests.test_service import AccountBinance, AccountBithumb, AccountFx


NOW = datetime(2026, 12, 27, 5, 0, 10, tzinfo=timezone.utc)


def snapshot(at: datetime, *, bithumb: float = 1010.0, symbol: str = "XRP") -> MarketSnapshot:
    return MarketSnapshot(
        symbol=symbol,
        binance=Quote(bid=1.0, ask=1.0, last=1.0),
        bithumb=Quote(bid=bithumb, ask=bithumb, last=bithumb),
        usd_krw=Quote(bid=1000.0, ask=1000.0, last=1000.0),
        usdt_krw=None,
        fx_source="Test",
        fx_as_of=at,
        fx_is_fallback=False,
        timestamp=at,
    )


def test_history_survives_a_restart(tmp_path) -> None:
    path = tmp_path / "premium_history.jsonl"
    store = PremiumHistoryStore(path)
    store.record(snapshot(NOW - timedelta(minutes=1), bithumb=990.0))
    store.record(snapshot(NOW))

    reloaded = PremiumHistoryStore(path).load("XRP", NOW)

    assert [point.kimp_pct for point in reloaded] == [-1.0, 1.0]


def test_only_one_point_is_kept_per_minute_and_symbol(tmp_path) -> None:
    store = PremiumHistoryStore(tmp_path / "premium_history.jsonl")
    store.record(snapshot(NOW))
    store.record(snapshot(NOW + timedelta(seconds=3), bithumb=1020.0))
    store.record(snapshot(NOW + timedelta(seconds=6), symbol="BTC"))
    store.record(snapshot(NOW + timedelta(minutes=1), bithumb=1030.0))

    later = NOW + timedelta(minutes=1)
    assert [point.kimp_pct for point in store.load("XRP", later)] == [1.0, 3.0]
    assert len(store.load("BTC", later)) == 1


def test_points_older_than_a_day_are_not_returned(tmp_path) -> None:
    store = PremiumHistoryStore(tmp_path / "premium_history.jsonl")
    store.record(snapshot(NOW - timedelta(hours=25)))
    store.record(snapshot(NOW - timedelta(hours=23)))

    assert len(store.load("XRP", NOW)) == 1


def test_file_is_compacted_so_it_cannot_grow_forever(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(premium_history, "COMPACT_AFTER_APPENDS", 3)
    path = tmp_path / "premium_history.jsonl"
    store = PremiumHistoryStore(path)
    store.record(snapshot(NOW - timedelta(hours=30)))
    store.record(snapshot(NOW - timedelta(hours=29)))
    store.record(snapshot(NOW))

    assert len(path.read_text().splitlines()) == 1
    assert [item.name for item in tmp_path.iterdir()] == ["premium_history.jsonl"]


@pytest.mark.parametrize("damage", ['{"time": "2026-12-2', "[]", '{"time": "bad"}', "null"])
def test_a_damaged_line_does_not_lose_the_rest(tmp_path, damage) -> None:
    path = tmp_path / "premium_history.jsonl"
    good = {"time": NOW.isoformat(), "symbol": "XRP", "kimp_pct": 0.5}
    path.write_text(f"{json.dumps(good)}\n{damage}\n", encoding="utf-8")

    store = PremiumHistoryStore(path)

    assert [point.kimp_pct for point in store.load("XRP", NOW)] == [0.5]


def service(tmp_path) -> TradingService:
    return TradingService(
        default_config(),
        bithumb=AccountBithumb(),
        binance=AccountBinance(),
        fx=AccountFx(),
        store=PositionStore(tmp_path / "position.json"),
        private_api_enabled=True,
        notifier=Mock(),
    )


def test_service_serves_history_recorded_before_a_restart(tmp_path) -> None:
    service(tmp_path).refresh_once()

    history = service(tmp_path).get_premium_history()

    assert history["symbol"] == "XRP"
    assert history["window_hours"] == 24
    assert len(history["points"]) == 1
    assert set(history["points"][0]) == {"time", "kimp_pct"}


def test_a_history_failure_is_reported_without_stopping_the_cycle(tmp_path) -> None:
    trading = service(tmp_path)
    trading.premium_history.record = Mock(side_effect=OSError("disk full"))

    trading.run_cycle()

    state = trading.get_state()
    assert state["status"]["errors"]["premium_history"] == "disk full"
    assert state["position"]["is_open"]
