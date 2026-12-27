from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import tempfile
import threading


@dataclass
class PositionState:
    symbol: str
    size: float = 0.0
    spot_size: float = 0.0
    short_size: float = 0.0
    entry_kimp_pct: float | None = None
    entry_bithumb_krw: float | None = None
    entry_binance_usdt: float | None = None
    entry_usd_krw: float | None = None
    entry_leverage: int | None = None
    opened_at: str | None = None
    source: str = "none"
    managed: bool = False
    entry_estimated: bool = False
    hedge_verified: bool = False
    foreign_quote_currency: str = "USDT"
    balance_baseline_at: str | None = None
    balance_baseline_bithumb_krw: float | None = None
    balance_baseline_binance_usdt: float | None = None
    balance_baseline_usd_krw: float | None = None
    balance_baseline_total_krw: float | None = None

    @property
    def is_open(self) -> bool:
        return self.size > 0

    @property
    def hedge_ratio(self) -> float:
        return self.short_size / self.spot_size if self.spot_size > 0 else 0.0

    def open(
        self,
        *,
        size: float,
        bithumb_price: float,
        binance_price: float,
        usd_krw: float,
        leverage: int | None = None,
        source: str = "managed",
        managed: bool = True,
        entry_estimated: bool = False,
        hedge_verified: bool = True,
        foreign_quote_currency: str = "USDT",
    ) -> None:
        self.size = size
        self.spot_size = size
        self.short_size = size
        self.entry_bithumb_krw = bithumb_price
        self.entry_binance_usdt = binance_price
        self.entry_usd_krw = usd_krw
        self.entry_leverage = leverage
        self.entry_kimp_pct = ((bithumb_price / (binance_price * usd_krw)) - 1) * 100
        self.opened_at = datetime.now(timezone.utc).isoformat()
        self.source = source
        self.managed = managed
        self.entry_estimated = entry_estimated
        self.hedge_verified = hedge_verified
        self.foreign_quote_currency = foreign_quote_currency

    def close(self) -> dict:
        summary = asdict(self)
        summary["closed_at"] = datetime.now(timezone.utc).isoformat()
        self.__dict__.update(PositionState(symbol=self.symbol).__dict__)
        return summary

    def to_dict(self) -> dict:
        result = asdict(self)
        result["is_open"] = self.is_open
        result["hedge_ratio"] = self.hedge_ratio
        return result

    def set_balance_baseline(self, snapshot: AccountEquitySnapshot) -> None:
        self.balance_baseline_at = snapshot.timestamp
        self.balance_baseline_bithumb_krw = snapshot.bithumb_equity_krw
        self.balance_baseline_binance_usdt = snapshot.binance_equity_usdt
        self.balance_baseline_usd_krw = snapshot.usd_krw
        self.balance_baseline_total_krw = snapshot.total_equity_krw


@dataclass(frozen=True)
class AccountEquitySnapshot:
    timestamp: str
    bithumb_equity_krw: float
    binance_equity_usdt: float
    usd_krw: float
    total_equity_krw: float


@dataclass(frozen=True)
class TradeLog:
    id: str
    symbol: str
    mode: str
    opened_at: str
    closed_at: str
    close_reason: str
    size: float
    residual_size: float
    leverage: int
    entry_bithumb_krw: float
    exit_bithumb_krw: float
    entry_binance_usdt: float
    exit_binance_usdt: float
    entry_kimp_pct: float
    exit_kimp_pct: float
    entry_usd_krw: float
    exit_usd_krw: float
    capital_krw: float
    spot_pnl_krw: float
    futures_pnl_usdt: float
    futures_pnl_krw: float
    gross_pnl_krw: float
    estimated_fees_krw: float
    net_pnl_krw: float
    return_pct: float
    entry_estimated: bool
    balance_before_at: str | None = None
    balance_after_at: str | None = None
    balance_before_bithumb_krw: float | None = None
    balance_after_bithumb_krw: float | None = None
    balance_before_binance_usdt: float | None = None
    balance_after_binance_usdt: float | None = None
    balance_before_usd_krw: float | None = None
    balance_after_usd_krw: float | None = None
    balance_before_total_krw: float | None = None
    balance_after_total_krw: float | None = None
    actual_pnl_krw: float | None = None
    roe_pct: float | None = None
    pnl_source: str = "model_estimate"
    actual_fx_pnl_krw: float | None = None
    account_pnl_krw: float | None = None
    deployed_capital_krw: float | None = None
    roe_capital_krw: float | None = None
    roe_mode: str = "deployed_capital"


class TradeLogStore:
    """Atomically persist completed trade records; API keys are never stored."""

    def __init__(self, path: str | Path = "data/trading_logs.json") -> None:
        self.path = Path(path)
        self._lock = threading.RLock()

    def load(self, limit: int = 100) -> list[TradeLog]:
        if limit <= 0:
            raise ValueError("trade log limit must be positive")
        with self._lock:
            records = self._load_all()
            return list(reversed(records[-limit:]))

    def append(self, trade: TradeLog) -> None:
        with self._lock:
            records = self._load_all()
            records.append(trade)
            self.path.parent.mkdir(parents=True, exist_ok=True)
            payload = json.dumps(
                [asdict(record) for record in records],
                indent=2,
                sort_keys=True,
            )
            fd, temporary_name = tempfile.mkstemp(
                dir=self.path.parent,
                prefix="trading-logs-",
                text=True,
            )
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as temporary:
                    temporary.write(payload)
                    temporary.flush()
                    os.fsync(temporary.fileno())
                os.replace(temporary_name, self.path)
            finally:
                if os.path.exists(temporary_name):
                    os.unlink(temporary_name)

    def _load_all(self) -> list[TradeLog]:
        if not self.path.exists():
            return []
        data = json.loads(self.path.read_text(encoding="utf-8"))
        if not isinstance(data, list):
            raise ValueError("trading log file must contain a list")
        return [TradeLog(**item) for item in data]


class PositionStore:
    """Persist only positions created by this application; API keys are never stored."""

    def __init__(self, path: str | Path = "data/managed_position.json") -> None:
        self.path = Path(path)

    def load(self) -> PositionState | None:
        if not self.path.exists():
            return None
        data = json.loads(self.path.read_text(encoding="utf-8"))
        if "entry_usdt_krw" in data and "entry_usd_krw" not in data:
            data["entry_usd_krw"] = data.pop("entry_usdt_krw")
        position = PositionState(**data)
        return (
            position
            if position.is_open and position.managed and position.source == "managed"
            else None
        )

    def save(self, position: PositionState) -> None:
        if not position.managed or position.source != "managed":
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(asdict(position), indent=2, sort_keys=True)
        fd, temporary_name = tempfile.mkstemp(dir=self.path.parent, prefix="position-", text=True)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as temporary:
                temporary.write(payload)
                temporary.flush()
                os.fsync(temporary.fileno())
            os.replace(temporary_name, self.path)
        finally:
            if os.path.exists(temporary_name):
                os.unlink(temporary_name)

    def clear(self) -> None:
        if self.path.exists():
            self.path.unlink()
