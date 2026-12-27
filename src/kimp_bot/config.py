from __future__ import annotations

from dataclasses import dataclass, field, replace
from pathlib import Path
import os
import tempfile

from dotenv import load_dotenv
import yaml


DEFAULT_MAX_EXPERIMENT_KRW = 10_000.0
DEFAULT_ORDER_AMOUNT_KRW = 9_000.0
DEFAULT_TEST_INITIAL_CAPITAL_KRW = 20_000.0


@dataclass(frozen=True)
class TradingConfig:
    symbol: str = "XRP"
    order_amount_krw: float = DEFAULT_ORDER_AMOUNT_KRW
    poll_interval_seconds: int = 3
    entry_kimp_below_pct: float = 0.0
    exit_kimp_above_pct: float = 1.5
    stop_loss_enabled: bool = True
    stop_loss_kimp_below_pct: float = -1.5
    leverage: int = 2
    max_slippage_bps: int = 40
    order_fill_timeout_seconds: int = 8
    estimated_fee_bps_per_leg: float = 4.0
    auto_trade: bool = False
    live_trading: bool = False


@dataclass(frozen=True)
class RiskConfig:
    max_experiment_krw: float = DEFAULT_MAX_EXPERIMENT_KRW
    max_daily_entries: int = 3
    min_krw_balance: float = 5_000.0
    min_usdt_balance: float = 5.0
    liquidation_warning_distance_pct: float = 20.0
    liquidation_force_close_distance_pct: float = 5.0
    margin_ratio_warning_pct: float = 60.0
    margin_ratio_force_close_pct: float = 85.0
    short_roe_warning_pct: float = -70.0
    short_roe_force_close_pct: float = -85.0


@dataclass(frozen=True)
class PerformanceConfig:
    test_mode: bool = False
    initial_capital_krw: float = DEFAULT_TEST_INITIAL_CAPITAL_KRW


@dataclass(frozen=True)
class TelegramConfig:
    bot_token: str = field(default="", repr=False)
    chat_id: str = field(default="", repr=False)

    @property
    def enabled(self) -> bool:
        return bool(self.bot_token and self.chat_id)


@dataclass(frozen=True)
class AppConfig:
    trading: TradingConfig
    risk: RiskConfig
    performance: PerformanceConfig = PerformanceConfig()
    telegram: TelegramConfig = TelegramConfig()


def default_config() -> AppConfig:
    return AppConfig(trading=TradingConfig(), risk=RiskConfig())


def _mapping(value: object, name: str) -> dict:
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ValueError(f"{name} must be a mapping")
    return value


def _validate_fixed_execution_settings(root: dict, risk: dict) -> None:
    if "require_session_arm" in risk and risk["require_session_arm"] is not True:
        raise ValueError(
            "risk.require_session_arm is no longer configurable; "
            "live trading always requires a session arm"
        )

    exchanges = _mapping(root.get("exchanges"), "exchanges")
    for venue_name, expected_market_type in (("binance", "swap"), ("bithumb", "spot")):
        venue = _mapping(exchanges.get(venue_name), f"exchanges.{venue_name}")
        configured_market_type = venue.get("market_type")
        if configured_market_type is not None and (
            str(configured_market_type).strip().lower() != expected_market_type
        ):
            raise ValueError(
                f"exchanges.{venue_name}.market_type is fixed to {expected_market_type}"
            )


def _validate(config: AppConfig) -> AppConfig:
    trading = config.trading
    capital_cap = config.risk.max_experiment_krw
    symbol = trading.symbol.strip().upper()
    if not symbol or not symbol.isalnum():
        raise ValueError("trading.symbol must contain only letters and numbers")
    if capital_cap <= 0:
        raise ValueError("risk.max_experiment_krw must be positive")
    if not 0 < trading.order_amount_krw <= capital_cap:
        raise ValueError(f"trading.order_amount_krw must be between 0 and {capital_cap:.0f}")
    if trading.leverage not in {1, 2}:
        raise ValueError("trading.leverage must be 1 or 2")
    if not 1 <= trading.poll_interval_seconds <= 60:
        raise ValueError("trading.poll_interval_seconds must be between 1 and 60")
    if not 0 <= trading.max_slippage_bps <= 200:
        raise ValueError("trading.max_slippage_bps must be between 0 and 200")
    if not 1 <= trading.order_fill_timeout_seconds <= 60:
        raise ValueError("trading.order_fill_timeout_seconds must be between 1 and 60")
    if trading.entry_kimp_below_pct >= trading.exit_kimp_above_pct:
        raise ValueError("entry premium must be below exit premium")
    if trading.stop_loss_enabled and (
        trading.stop_loss_kimp_below_pct >= trading.entry_kimp_below_pct
    ):
        raise ValueError("stop-loss premium must be below entry premium")
    if config.risk.max_daily_entries < 1:
        raise ValueError("risk.max_daily_entries must be positive")
    if config.performance.initial_capital_krw <= 0:
        raise ValueError("performance.initial_capital_krw must be positive")
    risk = config.risk
    if not (0 < risk.liquidation_force_close_distance_pct < risk.liquidation_warning_distance_pct):
        raise ValueError("risk liquidation distance must satisfy 0 < force close < warning")
    if not (0 < risk.margin_ratio_warning_pct < risk.margin_ratio_force_close_pct <= 100):
        raise ValueError("risk margin ratio must satisfy 0 < warning < force close <= 100")
    if not (risk.short_roe_force_close_pct < risk.short_roe_warning_pct < 0):
        raise ValueError("risk short ROE must satisfy force close < warning < 0")
    return replace(config, trading=replace(trading, symbol=symbol))


def save_config_changes(
    path: str | Path,
    config: AppConfig,
    changed_fields: set[str],
) -> None:
    """Atomically persist UI-editable fields without writing environment secrets."""

    config_path = Path(path)
    try:
        raw = (
            yaml.safe_load(config_path.read_text(encoding="utf-8")) if config_path.exists() else {}
        )
    except yaml.YAMLError as exc:
        raise ValueError(f"invalid YAML in {config_path}") from exc
    raw = dict(_mapping(raw or {}, "root"))
    trading = dict(_mapping(raw.get("trading"), "trading"))
    risk = dict(_mapping(raw.get("risk"), "risk"))
    risk.pop("require_session_arm", None)
    exchanges = raw.get("exchanges")
    if isinstance(exchanges, dict):
        remaining_exchanges = dict(exchanges)
        for venue_name in ("binance", "bithumb"):
            venue = remaining_exchanges.get(venue_name)
            if not isinstance(venue, dict):
                continue
            remaining_venue = dict(venue)
            remaining_venue.pop("market_type", None)
            if remaining_venue:
                remaining_exchanges[venue_name] = remaining_venue
            else:
                remaining_exchanges.pop(venue_name, None)
        if remaining_exchanges:
            raw["exchanges"] = remaining_exchanges
        else:
            raw.pop("exchanges", None)

    for field_name in changed_fields:
        if field_name == "max_experiment_krw":
            risk[field_name] = config.risk.max_experiment_krw
        else:
            trading[field_name] = getattr(config.trading, field_name)
    raw["trading"] = trading
    raw["risk"] = risk

    config_path.parent.mkdir(parents=True, exist_ok=True)
    payload = yaml.safe_dump(raw, allow_unicode=True, sort_keys=False)
    original_mode = config_path.stat().st_mode & 0o777 if config_path.exists() else None
    fd, temporary_name = tempfile.mkstemp(
        dir=config_path.parent,
        prefix="settings-",
        text=True,
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as temporary:
            temporary.write(payload)
            temporary.flush()
            os.fsync(temporary.fileno())
        if original_mode is not None:
            os.chmod(temporary_name, original_mode)
        os.replace(temporary_name, config_path)
    finally:
        if os.path.exists(temporary_name):
            os.unlink(temporary_name)


def load_config(path: str | Path = "config/settings.yaml") -> AppConfig:
    """Load settings, using safe built-in defaults when the local file is absent."""

    load_dotenv()
    defaults = default_config()
    config_path = Path(path)
    raw = yaml.safe_load(config_path.read_text(encoding="utf-8")) if config_path.exists() else {}
    raw = _mapping(raw or {}, "root")
    trading = _mapping(raw.get("trading"), "trading")
    risk = _mapping(raw.get("risk"), "risk")
    performance = _mapping(raw.get("performance"), "performance")
    _validate_fixed_execution_settings(raw, risk)
    requested_live = bool(trading.get("live_trading", defaults.trading.live_trading))
    live_enabled = requested_live and os.getenv("KIMP_LIVE_TRADING", "").lower() == "true"
    telegram_bot_token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    telegram_chat_id = os.getenv("TELEGRAM_CHAT_ID", "").strip()
    if bool(telegram_bot_token) != bool(telegram_chat_id):
        raise ValueError("TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID must be configured together")

    config = AppConfig(
        trading=TradingConfig(
            symbol=str(trading.get("symbol", defaults.trading.symbol)),
            order_amount_krw=float(
                trading.get("order_amount_krw", defaults.trading.order_amount_krw)
            ),
            poll_interval_seconds=int(
                trading.get("poll_interval_seconds", defaults.trading.poll_interval_seconds)
            ),
            entry_kimp_below_pct=float(
                trading.get("entry_kimp_below_pct", defaults.trading.entry_kimp_below_pct)
            ),
            exit_kimp_above_pct=float(
                trading.get("exit_kimp_above_pct", defaults.trading.exit_kimp_above_pct)
            ),
            stop_loss_enabled=bool(
                trading.get("stop_loss_enabled", defaults.trading.stop_loss_enabled)
            ),
            stop_loss_kimp_below_pct=float(
                trading.get(
                    "stop_loss_kimp_below_pct",
                    defaults.trading.stop_loss_kimp_below_pct,
                )
            ),
            leverage=int(trading.get("leverage", defaults.trading.leverage)),
            max_slippage_bps=int(
                trading.get("max_slippage_bps", defaults.trading.max_slippage_bps)
            ),
            order_fill_timeout_seconds=int(
                trading.get(
                    "order_fill_timeout_seconds",
                    defaults.trading.order_fill_timeout_seconds,
                )
            ),
            estimated_fee_bps_per_leg=float(
                trading.get(
                    "estimated_fee_bps_per_leg",
                    defaults.trading.estimated_fee_bps_per_leg,
                )
            ),
            auto_trade=bool(trading.get("auto_trade", defaults.trading.auto_trade)),
            live_trading=live_enabled,
        ),
        risk=RiskConfig(
            max_experiment_krw=float(
                risk.get("max_experiment_krw", defaults.risk.max_experiment_krw)
            ),
            max_daily_entries=int(risk.get("max_daily_entries", defaults.risk.max_daily_entries)),
            min_krw_balance=float(risk.get("min_krw_balance", defaults.risk.min_krw_balance)),
            min_usdt_balance=float(risk.get("min_usdt_balance", defaults.risk.min_usdt_balance)),
            liquidation_warning_distance_pct=float(
                risk.get(
                    "liquidation_warning_distance_pct",
                    defaults.risk.liquidation_warning_distance_pct,
                )
            ),
            liquidation_force_close_distance_pct=float(
                risk.get(
                    "liquidation_force_close_distance_pct",
                    defaults.risk.liquidation_force_close_distance_pct,
                )
            ),
            margin_ratio_warning_pct=float(
                risk.get(
                    "margin_ratio_warning_pct",
                    defaults.risk.margin_ratio_warning_pct,
                )
            ),
            margin_ratio_force_close_pct=float(
                risk.get(
                    "margin_ratio_force_close_pct",
                    defaults.risk.margin_ratio_force_close_pct,
                )
            ),
            short_roe_warning_pct=float(
                risk.get(
                    "short_roe_warning_pct",
                    defaults.risk.short_roe_warning_pct,
                )
            ),
            short_roe_force_close_pct=float(
                risk.get(
                    "short_roe_force_close_pct",
                    defaults.risk.short_roe_force_close_pct,
                )
            ),
        ),
        performance=PerformanceConfig(
            test_mode=bool(performance.get("test_mode", defaults.performance.test_mode)),
            initial_capital_krw=float(
                performance.get(
                    "initial_capital_krw",
                    defaults.performance.initial_capital_krw,
                )
            ),
        ),
        telegram=TelegramConfig(
            bot_token=telegram_bot_token,
            chat_id=telegram_chat_id,
        ),
    )
    return _validate(config)
