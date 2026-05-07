from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import os

from dotenv import load_dotenv
import yaml


@dataclass(frozen=True)
class TradingConfig:
    symbol: str
    base_order_size: float
    poll_interval_seconds: int
    entry_kimp_below_pct: float
    exit_kimp_above_pct: float
    stop_loss_kimp_below_pct: float
    max_open_position_size: float
    live_trading: bool


@dataclass(frozen=True)
class RiskConfig:
    require_manual_live_confirmation: bool
    max_daily_trades: int
    min_krw_balance: float
    min_usdt_balance: float


@dataclass(frozen=True)
class AppConfig:
    trading: TradingConfig
    risk: RiskConfig
    binance_market_type: str
    bithumb_market_type: str


def _require_mapping(value: object, name: str) -> dict:
    if not isinstance(value, dict):
        raise ValueError(f"{name} must be a mapping")
    return value


def load_config(path: str | Path = "config/settings.yaml") -> AppConfig:
    load_dotenv()
    config_path = Path(path)
    if not config_path.exists():
        raise FileNotFoundError(
            f"Missing {config_path}. Copy config/settings.example.yaml to config/settings.yaml."
        )

    raw = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
    trading = _require_mapping(raw.get("trading"), "trading")
    risk = _require_mapping(raw.get("risk"), "risk")
    exchanges = _require_mapping(raw.get("exchanges"), "exchanges")
    binance = _require_mapping(exchanges.get("binance"), "exchanges.binance")
    bithumb = _require_mapping(exchanges.get("bithumb"), "exchanges.bithumb")

    live_enabled = bool(trading.get("live_trading", False)) and (
        os.getenv("KIMP_LIVE_TRADING", "").lower() == "true"
    )

    return AppConfig(
        trading=TradingConfig(
            symbol=str(trading["symbol"]).upper(),
            base_order_size=float(trading["base_order_size"]),
            poll_interval_seconds=int(trading["poll_interval_seconds"]),
            entry_kimp_below_pct=float(trading["entry_kimp_below_pct"]),
            exit_kimp_above_pct=float(trading["exit_kimp_above_pct"]),
            stop_loss_kimp_below_pct=float(trading["stop_loss_kimp_below_pct"]),
            max_open_position_size=float(trading["max_open_position_size"]),
            live_trading=live_enabled,
        ),
        risk=RiskConfig(
            require_manual_live_confirmation=bool(
                risk.get("require_manual_live_confirmation", True)
            ),
            max_daily_trades=int(risk["max_daily_trades"]),
            min_krw_balance=float(risk["min_krw_balance"]),
            min_usdt_balance=float(risk["min_usdt_balance"]),
        ),
        binance_market_type=str(binance.get("market_type", "future")),
        bithumb_market_type=str(bithumb.get("market_type", "spot")),
    )
