from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import Any

from kimp_bot.config import AppConfig, _validate, save_config_changes


EDITABLE_SETTINGS = frozenset(
    {
        "symbol",
        "order_amount_krw",
        "poll_interval_seconds",
        "entry_kimp_below_pct",
        "exit_kimp_above_pct",
        "stop_loss_enabled",
        "stop_loss_kimp_below_pct",
        "leverage",
        "max_slippage_bps",
        "order_fill_timeout_seconds",
        "estimated_fee_bps_per_leg",
        "max_experiment_krw",
    }
)


class SettingsUpdateError(RuntimeError):
    pass


class SettingsUpdater:
    """Validate and persist editable configuration without touching runtime state."""

    def __init__(self, path: str | Path | None) -> None:
        self.path = Path(path) if path is not None else None

    def check_supported(self, changes: dict[str, Any]) -> None:
        unknown = set(changes) - EDITABLE_SETTINGS
        if unknown:
            raise SettingsUpdateError(f"Unsupported settings: {', '.join(sorted(unknown))}")

    def prepare(
        self,
        current: AppConfig,
        changes: dict[str, Any],
    ) -> AppConfig:
        self.check_supported(changes)
        trading_changes = {
            key: value for key, value in changes.items() if key != "max_experiment_krw"
        }
        candidate_trading = replace(current.trading, **trading_changes)
        candidate_risk = current.risk
        if "max_experiment_krw" in changes:
            candidate_risk = replace(
                candidate_risk,
                max_experiment_krw=changes["max_experiment_krw"],
            )
        try:
            return _validate(
                replace(
                    current,
                    trading=candidate_trading,
                    risk=candidate_risk,
                )
            )
        except (TypeError, ValueError) as exc:
            raise SettingsUpdateError(str(exc)) from exc

    def persist(
        self,
        config: AppConfig,
        changed_fields: set[str],
    ) -> None:
        if self.path is None:
            return
        try:
            save_config_changes(self.path, config, changed_fields)
        except (OSError, ValueError) as exc:
            raise SettingsUpdateError(f"Failed to save settings: {exc}") from exc
