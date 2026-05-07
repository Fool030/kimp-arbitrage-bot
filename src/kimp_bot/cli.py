from __future__ import annotations

import argparse

from kimp_bot.config import load_config
from kimp_bot.runner import BotRunner


def main() -> None:
    parser = argparse.ArgumentParser(description="Kimchi-premium arbitrage bot")
    parser.add_argument("--config", default="config/settings.yaml")
    parser.add_argument("--once", action="store_true", help="fetch one snapshot and decision")
    args = parser.parse_args()

    config = load_config(args.config)
    runner = BotRunner(config)

    if args.once:
        snapshot, action, message = runner.tick()
        print(f"symbol: {snapshot.symbol}")
        print(f"binance_usdt_price: {snapshot.binance_usdt_price}")
        print(f"bithumb_krw_price: {snapshot.bithumb_krw_price}")
        print(f"usd_krw_rate: {snapshot.usd_krw_rate}")
        print(f"kimp_pct: {snapshot.kimp_pct:.4f}")
        print(f"action: {action.value}")
        print(f"message: {message}")
        return

    runner.run_forever()


if __name__ == "__main__":
    main()
