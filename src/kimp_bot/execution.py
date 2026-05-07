from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class ExecutionResult:
    live: bool
    message: str


class Executor:
    def __init__(self, live_trading: bool) -> None:
        self.live_trading = live_trading

    def open_hedged_position(self, symbol: str, size: float) -> ExecutionResult:
        if not self.live_trading:
            return ExecutionResult(
                live=False,
                message=f"DRY RUN: buy {size} {symbol} on Bithumb and short {size} {symbol} on Binance",
            )
        raise NotImplementedError("live order placement needs exchange-specific safety checks first")

    def close_hedged_position(self, symbol: str, size: float) -> ExecutionResult:
        if not self.live_trading:
            return ExecutionResult(
                live=False,
                message=f"DRY RUN: sell {size} {symbol} on Bithumb and close {size} {symbol} short on Binance",
            )
        raise NotImplementedError("live order placement needs exchange-specific safety checks first")
