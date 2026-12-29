from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
import json
from pathlib import Path
import threading

from kimp_bot.core import MarketSnapshot


HISTORY_WINDOW = timedelta(hours=24)


@dataclass(frozen=True)
class PremiumPoint:
    time: str
    symbol: str
    kimp_pct: float
    # None in records written before these inputs were saved.
    bithumb_krw: float | None = None
    binance_usdt: float | None = None
    usd_krw: float | None = None
    usdt_krw: float | None = None
    fx_source: str | None = None
    fx_as_of: str | None = None

    @property
    def at(self) -> datetime:
        return datetime.fromisoformat(self.time)


class PremiumHistoryStore:
    """Save one premium reading per minute for good and serve the last 24 hours."""

    def __init__(self, path: str | Path = "data/premium_history.jsonl") -> None:
        self.path = Path(path)
        self._lock = threading.Lock()
        self._points: list[PremiumPoint] | None = None

    def record(self, snapshot: MarketSnapshot) -> None:
        with self._lock:
            points = self._recent(snapshot.timestamp)
            latest = next(
                (point for point in reversed(points) if point.symbol == snapshot.symbol), None
            )
            if latest is not None and _minute(latest.at) == _minute(snapshot.timestamp):
                return
            point = PremiumPoint(
                time=snapshot.timestamp.isoformat(),
                symbol=snapshot.symbol,
                kimp_pct=round(snapshot.kimp_pct, 4),
                bithumb_krw=snapshot.bithumb.last,
                binance_usdt=snapshot.binance.last,
                usd_krw=snapshot.usd_krw.last,
                usdt_krw=snapshot.usdt_krw.last if snapshot.usdt_krw else None,
                fx_source=snapshot.fx_source,
                fx_as_of=snapshot.fx_as_of.isoformat(),
            )
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a", encoding="utf-8") as history:
                history.write(json.dumps(asdict(point)) + "\n")
            points.append(point)

    def load(self, symbol: str, now: datetime) -> list[PremiumPoint]:
        with self._lock:
            return [point for point in self._recent(now) if point.symbol == symbol]

    def _recent(self, now: datetime) -> list[PremiumPoint]:
        """Hold only the last 24 hours in memory; the file keeps every reading."""

        cutoff = now - HISTORY_WINDOW
        if self._points is not None:
            self._points = [point for point in self._points if point.at >= cutoff]
        elif self.path.exists():
            with self.path.open(encoding="utf-8") as history:
                self._points = [
                    point
                    for line in history
                    if (point := _parse(line)) is not None and point.at >= cutoff
                ]
        else:
            self._points = []
        return self._points


def _minute(value: datetime) -> int:
    return int(value.timestamp() // 60)


def _parse(line: str) -> PremiumPoint | None:
    """Skip a line cut short by a crash instead of losing the whole history."""

    try:
        point = PremiumPoint(**json.loads(line))
        return point if point.at.tzinfo is not None else None
    except (TypeError, ValueError):
        return None
