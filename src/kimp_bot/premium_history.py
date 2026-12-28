from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
import json
import os
from pathlib import Path
import tempfile
import threading

from kimp_bot.core import MarketSnapshot


HISTORY_WINDOW = timedelta(hours=24)
COMPACT_AFTER_APPENDS = 1_440


@dataclass(frozen=True)
class PremiumPoint:
    time: str
    symbol: str
    kimp_pct: float

    @property
    def at(self) -> datetime:
        return datetime.fromisoformat(self.time)


class PremiumHistoryStore:
    """Keep one premium reading per minute for the last 24 hours, across restarts."""

    def __init__(self, path: str | Path = "data/premium_history.jsonl") -> None:
        self.path = Path(path)
        self._lock = threading.Lock()
        self._points: list[PremiumPoint] | None = None
        self._appends = 0

    def record(self, snapshot: MarketSnapshot) -> None:
        with self._lock:
            points = self._loaded()
            latest = next(
                (point for point in reversed(points) if point.symbol == snapshot.symbol), None
            )
            if latest is not None and _minute(latest.at) == _minute(snapshot.timestamp):
                return
            point = PremiumPoint(
                time=snapshot.timestamp.isoformat(),
                symbol=snapshot.symbol,
                kimp_pct=round(snapshot.kimp_pct, 4),
            )
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a", encoding="utf-8") as history:
                history.write(json.dumps(asdict(point)) + "\n")
            points.append(point)
            self._appends += 1
            if self._appends >= COMPACT_AFTER_APPENDS:
                self._compact(snapshot.timestamp - HISTORY_WINDOW)

    def load(self, symbol: str, now: datetime) -> list[PremiumPoint]:
        cutoff = now - HISTORY_WINDOW
        with self._lock:
            return [
                point for point in self._loaded() if point.symbol == symbol and point.at >= cutoff
            ]

    def _loaded(self) -> list[PremiumPoint]:
        if self._points is None:
            lines = self.path.read_text(encoding="utf-8").splitlines() if self.path.exists() else []
            self._points = [point for line in lines if (point := _parse(line)) is not None]
            self._appends = len(self._points)
        return self._points

    def _compact(self, cutoff: datetime) -> None:
        self._points = [point for point in self._loaded() if point.at >= cutoff]
        fd, temporary_name = tempfile.mkstemp(
            dir=self.path.parent, prefix="premium-history-", text=True
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as temporary:
                temporary.writelines(json.dumps(asdict(point)) + "\n" for point in self._points)
            os.replace(temporary_name, self.path)
        finally:
            if os.path.exists(temporary_name):
                os.unlink(temporary_name)
        self._appends = 0


def _minute(value: datetime) -> int:
    return int(value.timestamp() // 60)


def _parse(line: str) -> PremiumPoint | None:
    """Skip a line cut short by a crash instead of losing the whole history."""

    try:
        point = PremiumPoint(**json.loads(line))
        return point if point.at.tzinfo is not None else None
    except (TypeError, ValueError):
        return None
