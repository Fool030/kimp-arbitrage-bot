from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone


@dataclass
class PositionState:
    symbol: str
    size: float = 0.0
    entry_kimp_pct: float | None = None
    opened_at: datetime | None = None

    @property
    def is_open(self) -> bool:
        return self.size > 0

    def open(self, size: float, kimp_pct: float) -> None:
        self.size = size
        self.entry_kimp_pct = kimp_pct
        self.opened_at = datetime.now(timezone.utc)

    def close(self) -> dict:
        summary = {
            "symbol": self.symbol,
            "size": self.size,
            "entry_kimp_pct": self.entry_kimp_pct,
            "opened_at": self.opened_at.isoformat() if self.opened_at else None,
            "closed_at": datetime.now(timezone.utc).isoformat(),
        }
        self.size = 0.0
        self.entry_kimp_pct = None
        self.opened_at = None
        return summary
