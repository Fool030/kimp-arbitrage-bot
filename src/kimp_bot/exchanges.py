from __future__ import annotations

from dataclasses import dataclass
import os

import ccxt


@dataclass(frozen=True)
class Ticker:
    symbol: str
    last: float


class ExchangeClient:
    def fetch_last_price(self, symbol: str) -> Ticker:
        raise NotImplementedError


class BinanceFuturesClient(ExchangeClient):
    def __init__(self) -> None:
        self.exchange = ccxt.binance(
            {
                "apiKey": os.getenv("BINANCE_API_KEY"),
                "secret": os.getenv("BINANCE_API_SECRET"),
                "options": {"defaultType": "future"},
            }
        )

    def fetch_last_price(self, symbol: str) -> Ticker:
        market = f"{symbol}/USDT"
        ticker = self.exchange.fetch_ticker(market)
        return Ticker(symbol=market, last=float(ticker["last"]))


class BithumbSpotClient(ExchangeClient):
    def __init__(self) -> None:
        self.exchange = ccxt.bithumb(
            {
                "apiKey": os.getenv("BITHUMB_API_KEY"),
                "secret": os.getenv("BITHUMB_API_SECRET"),
            }
        )

    def fetch_last_price(self, symbol: str) -> Ticker:
        market = f"{symbol}/KRW"
        ticker = self.exchange.fetch_ticker(market)
        return Ticker(symbol=market, last=float(ticker["last"]))


class StaticFxClient:
    def __init__(self, usd_krw_rate: float | None = None) -> None:
        self.usd_krw_rate = usd_krw_rate or float(os.getenv("USD_KRW_RATE", "1350"))

    def fetch_usd_krw(self) -> float:
        return self.usd_krw_rate
