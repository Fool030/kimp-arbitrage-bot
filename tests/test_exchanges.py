from unittest.mock import patch

import ccxt
import pytest
import requests

from kimp_bot.core import Quote
from kimp_bot.exchanges import BinanceFuturesClient, BithumbSpotClient


class FlakyTickerExchange:
    def __init__(self) -> None:
        self.calls = 0

    def fetch_ticker(self, market: str) -> dict:
        self.calls += 1
        if self.calls < 3:
            raise ccxt.NetworkError("temporary Bithumb network error")
        return {"bid": None, "ask": None, "last": 700.5}

    def fetch_order_book(self, market: str, limit: int) -> dict:
        return {"bids": [[700, 10], [699, 20]], "asks": [[701, 10], [702, 20]]}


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
        return {"bid": None, "ask": None, "last": 1.145}

    def fetch_order_book(self, market: str, limit: int) -> dict:
        return {"bids": [[1.14, 10], [1.13, 20]], "asks": [[1.15, 10], [1.16, 20]]}

    def fetch_balance(self) -> dict:
        self.balance_calls += 1
        if self.balance_calls < 3:
            raise ccxt.NetworkError("temporary Binance account network error")
        return {"USDT": {"free": 100, "total": 120}}

    def fetch_positions(self) -> list[dict]:
        return []


class BinanceRiskPositionExchange(FlakyBinanceExchange):
    def __init__(self) -> None:
        super().__init__()
        self.balance_calls = 2
        self.requested_symbols: list[str] | None = None

    def fetch_balance(self) -> dict:
        return {
            "USDT": {"free": 80, "total": 100},
            "info": {
                "totalMarginBalance": "90",
                "totalMaintMargin": "54",
            },
        }

    def fetch_positions(self) -> list[dict]:
        raise AssertionError("risk monitoring must use Binance position-risk data")

    def fetch_positions_risk(self, symbols: list[str]) -> list[dict]:
        self.requested_symbols = symbols
        return [
            {
                "symbol": "XRP/USDT:USDT",
                "side": "short",
                "contracts": 20,
                "contractSize": 1,
                "entryPrice": 0.5,
                "markPrice": 0.7,
                "unrealizedPnl": -4,
                "leverage": 2,
                "liquidationPrice": 0.75,
                "initialMargin": 5,
                "maintenanceMargin": 0.5,
                "marginRatio": 0.1,
                "percentage": -80,
            }
        ]


class BinanceOtherQuotePositionExchange:
    def fetch_balance(self) -> dict:
        return {
            "USDT": {"free": 80, "total": 100},
            "USDC": {"free": 40, "total": 50},
        }

    def fetch_positions(self) -> list[dict]:
        return [
            {
                "symbol": "XRP/USDC:USDC",
                "side": "short",
                "contracts": 20,
                "contractSize": 1,
            }
        ]


class BookExchange:
    def __init__(self, bids: list, asks: list) -> None:
        self.book = {"bids": bids, "asks": asks}

    def fetch_ticker(self, market: str) -> dict:
        return {"bid": None, "ask": None, "last": 100.0}

    def fetch_order_book(self, market: str, limit: int) -> dict:
        return self.book


@pytest.mark.parametrize("client_class", [BithumbSpotClient, BinanceFuturesClient])
def test_quote_uses_best_order_book_prices_when_ticker_has_no_bid_or_ask(client_class):
    client = client_class.__new__(client_class)
    client.exchange = BookExchange(bids=[[99.0, 1], [98.0, 1]], asks=[[101.0, 1], [102.0, 1]])

    assert client.fetch_quote("XRP") == Quote(bid=99.0, ask=101.0, last=100.0)


@pytest.mark.parametrize("client_class", [BithumbSpotClient, BinanceFuturesClient])
@pytest.mark.parametrize(("bids", "asks"), [([], [[101.0, 1]]), ([[99.0, 1]], [])])
def test_quote_fails_instead_of_using_last_price_for_an_empty_side(client_class, bids, asks):
    client = client_class.__new__(client_class)
    client.exchange = BookExchange(bids=bids, asks=asks)

    with pytest.raises(ValueError, match="order book"):
        client.fetch_quote("XRP")


def test_bithumb_quote_retries_a_transient_timeout():
    client = BithumbSpotClient.__new__(BithumbSpotClient)
    client.exchange = FlakyTickerExchange()

    with patch("kimp_bot.exchanges.time.sleep") as sleep:
        quote = client.fetch_quote("XRP")

    assert quote.last == 700.5
    assert client.exchange.calls == 3
    assert sleep.call_count == 2


def test_exchange_clients_use_the_fixed_spot_and_perpetual_markets():
    with (
        patch("kimp_bot.exchanges.ccxt.bithumb") as bithumb_factory,
        patch("kimp_bot.exchanges.ccxt.binanceusdm") as binance_factory,
    ):
        BithumbSpotClient()
        BinanceFuturesClient()

    assert BithumbSpotClient.market_symbol("xrp") == "XRP/KRW"
    assert BinanceFuturesClient.market_symbol("xrp") == "XRP/USDT:USDT"
    bithumb_factory.assert_called_once()
    binance_options = binance_factory.call_args.args[0]["options"]
    assert binance_options["defaultType"] == "swap"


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


def test_binance_account_exposes_liquidation_margin_and_roe_metrics():
    client = BinanceFuturesClient.__new__(BinanceFuturesClient)
    client.exchange = BinanceRiskPositionExchange()

    account = client.fetch_account("XRP")

    assert client.exchange.requested_symbols == ["XRP/USDT:USDT"]
    assert account.margin_balance_usdt == 90
    assert account.maintenance_margin_usdt == 54
    assert account.margin_ratio_pct == 60
    assert account.position.initial_margin_usdt == 5
    assert account.position.maintenance_margin_usdt == 0.5
    assert account.position.margin_ratio_pct == 10
    assert account.position.short_roe_pct == -80


def test_binance_account_ignores_same_asset_position_outside_usdt_market():
    client = BinanceFuturesClient.__new__(BinanceFuturesClient)
    client.exchange = BinanceOtherQuotePositionExchange()

    account = client.fetch_account("XRP")

    assert account.usdt_free == 80
    assert account.usdt_total == 100
    assert account.collateral_currency == "USDT"
    assert account.position.side == "flat"
    assert account.position.base_size == 0
