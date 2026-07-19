from __future__ import annotations

import argparse
import json

import uvicorn

from kimp_bot.config import load_config
from kimp_bot.service import TradingService
from kimp_bot.web import create_app


def main() -> None:
    parser = argparse.ArgumentParser(description="Parallax market-neutral KIMP dashboard")
    parser.add_argument("--config", default="config/settings.yaml")
    parser.add_argument("--once", action="store_true", help="fetch and print one JSON snapshot")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()

    if args.host not in {"127.0.0.1", "localhost", "::1"}:
        parser.error("the trading dashboard may only bind to a loopback address")

    if args.once:
        service = TradingService(load_config(args.config))
        service.poll_once(evaluate=False)
        print(json.dumps(service.get_state(), indent=2, ensure_ascii=False))
        return

    uvicorn.run(create_app(args.config), host=args.host, port=args.port, reload=False)


if __name__ == "__main__":
    main()
