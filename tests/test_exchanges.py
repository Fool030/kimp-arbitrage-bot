from unittest.mock import patch

import ccxt
import requests

from kimp_bot.exchanges import BinanceFuturesClient, BithumbSpotClient


class FlakyTickerExchange:
    def __init__(self) -> None:
        self.calls = 0

    def fetch_ticker(self, market: str) -> dict:
        self.calls += 1
        if self.calls < 3:
            raise ccxt.NetworkError("temporary Bithumb network error")
        return {"bid": 700, "ask": 701, "last": 700.5}


class FlakyPrivateClient:
    def __init__(self) -> None:
        self.calls = 0

    def fetch_accounts(self) -> list[dict]:
        self.calls += 1
        if self.calls == 1:
            raise requests.ReadTimeout("temporary Bithumb timeout")
        return [
            {"currency": "KRW", "balance": "1000", "locked": "20"},
            {
                "currency": "XRP",
                "balance": "4.5",
                "locked": "0.2",
                "avg_buy_price": "700",
            },
        ]


class FlakyBinanceExchange:
    def __init__(self) -> None:
        self.ticker_calls = 0
        self.balance_calls = 0

    def fetch_ticker(self, market: str) -> dict:
        self.ticker_calls += 1
        if self.ticker_calls < 3:
            raise ccxt.NetworkError("temporary Binance network error")
        return {"bid": 1.14, "ask": 1.15, "last": 1.145}

    def fetch_balance(self) -> dict:
        self.balance_calls += 1
        if self.balance_calls < 3:
            raise ccxt.NetworkError("temporary Binance account network error")
        return {"USDT": {"free": 100, "total": 120}}

    def fetch_positions(self) -> list[dict]:
        return []


def test_bithumb_quote_retries_a_transient_timeout():
    client = BithumbSpotClient.__new__(BithumbSpotClient)
    client.exchange = FlakyTickerExchange()

    with patch("kimp_bot.exchanges.time.sleep") as sleep:
        quote = client.fetch_quote("XRP")

    assert quote.last == 700.5
    assert client.exchange.calls == 3
    assert sleep.call_count == 2


def test_bithumb_account_retries_a_transient_timeout():
    client = BithumbSpotClient.__new__(BithumbSpotClient)
    client.private_v2 = FlakyPrivateClient()

    with patch("kimp_bot.exchanges.time.sleep") as sleep:
        account = client.fetch_account("XRP")

    assert account.krw_total == 1020
    assert account.asset_total == 4.7
    assert client.private_v2.calls == 2
    sleep.assert_called_once()


def test_binance_quote_retries_twice_before_succeeding():
    client = BinanceFuturesClient.__new__(BinanceFuturesClient)
    client.exchange = FlakyBinanceExchange()

    with patch("kimp_bot.exchanges.time.sleep") as sleep:
        quote = client.fetch_quote("XRP")

    assert quote.last == 1.145
    assert client.exchange.ticker_calls == 3
    assert sleep.call_count == 2


def test_binance_account_retries_twice_before_succeeding():
    client = BinanceFuturesClient.__new__(BinanceFuturesClient)
    client.exchange = FlakyBinanceExchange()

    with patch("kimp_bot.exchanges.time.sleep") as sleep:
        account = client.fetch_account("XRP")

    assert account.usdt_free == 100
    assert account.usdt_total == 120
    assert client.exchange.balance_calls == 3
    assert sleep.call_count == 2
