from __future__ import annotations

from dataclasses import dataclass
import os
import time
from typing import Any, Callable, TypeVar

import ccxt
import requests

from kimp_bot.bithumb_v2 import BithumbV2Error, BithumbV2PrivateClient
from kimp_bot.core import Quote


READ_RETRY_DELAYS = (0.25, 0.75)
ReadResult = TypeVar("ReadResult")


@dataclass(frozen=True)
class SpotAccount:
    krw_free: float = 0.0
    krw_total: float = 0.0
    asset_free: float = 0.0
    asset_total: float = 0.0
    average_buy_price_krw: float | None = None


@dataclass(frozen=True)
class FuturesPosition:
    market: str | None = None
    quote_currency: str = "USDT"
    side: str = "flat"
    base_size: float = 0.0
    entry_price_usdt: float | None = None
    mark_price_usdt: float | None = None
    unrealized_pnl_usdt: float = 0.0
    leverage: float | None = None
    liquidation_price_usdt: float | None = None
    initial_margin_usdt: float | None = None
    maintenance_margin_usdt: float | None = None
    margin_ratio_pct: float | None = None
    short_roe_pct: float | None = None


@dataclass(frozen=True)
class FuturesAccount:
    usdt_free: float = 0.0
    usdt_total: float = 0.0
    collateral_currency: str = "USDT"
    position: FuturesPosition = FuturesPosition()
    margin_balance_usdt: float | None = None
    maintenance_margin_usdt: float | None = None
    margin_ratio_pct: float | None = None


@dataclass(frozen=True)
class OrderFill:
    order_id: str
    filled_base: float
    average_price: float
    cost: float
    status: str


def _number(value: object, default: float = 0.0) -> float:
    try:
        return float(value) if value is not None else default
    except (TypeError, ValueError):
        return default


def _optional_number(value: object) -> float | None:
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _quote_from_ticker(ticker: dict[str, Any]) -> Quote:
    last = _number(ticker.get("last"))
    bid = _number(ticker.get("bid"), last)
    ask = _number(ticker.get("ask"), last)
    if not bid:
        bid = last
    if not ask:
        ask = last
    return Quote(bid=bid, ask=ask, last=last)


def _find_average_buy_price(info: object, symbol: str) -> float | None:
    wanted = {
        f"{symbol.lower()}_avg_buy_price",
        f"{symbol.lower()}_average_buy_price",
        "avg_buy_price",
        "average_buy_price",
    }
    if isinstance(info, dict):
        for key, value in info.items():
            if str(key).lower() in wanted:
                number = _number(value)
                if number > 0:
                    return number
        for value in info.values():
            found = _find_average_buy_price(value, symbol)
            if found:
                return found
    if isinstance(info, list):
        for value in info:
            found = _find_average_buy_price(value, symbol)
            if found:
                return found
    return None


def _retry_read(operation: Callable[[], ReadResult]) -> ReadResult:
    for attempt in range(len(READ_RETRY_DELAYS) + 1):
        try:
            return operation()
        except (ccxt.NetworkError, requests.Timeout, requests.ConnectionError):
            if attempt == len(READ_RETRY_DELAYS):
                raise
            time.sleep(READ_RETRY_DELAYS[attempt])
    raise AssertionError("unreachable")


class BithumbSpotClient:
    def __init__(self) -> None:
        api_key = os.getenv("BITHUMB_API_KEY", "")
        api_secret = os.getenv("BITHUMB_API_SECRET", "")
        self.api_version = os.getenv("BITHUMB_API_VERSION", "2.0").strip()
        self.exchange = ccxt.bithumb(
            {
                "apiKey": api_key,
                "secret": api_secret,
                "enableRateLimit": True,
                "timeout": 10_000,
            }
        )
        self.private_v2 = (
            BithumbV2PrivateClient(api_key, api_secret)
            if not self.api_version.startswith("1")
            else None
        )

    @staticmethod
    def market_symbol(symbol: str) -> str:
        return f"{symbol.upper()}/KRW"

    def fetch_quote(self, symbol: str) -> Quote:
        ticker = _retry_read(
            lambda: self.exchange.fetch_ticker(self.market_symbol(symbol))
        )
        return _quote_from_ticker(ticker)

    def fetch_usdt_krw_quote(self) -> Quote:
        ticker = _retry_read(lambda: self.exchange.fetch_ticker("USDT/KRW"))
        return _quote_from_ticker(ticker)

    def fetch_account(self, symbol: str) -> SpotAccount:
        return _retry_read(lambda: self._fetch_account_once(symbol))

    def _fetch_account_once(self, symbol: str) -> SpotAccount:
        if self.private_v2 is not None:
            accounts = self.private_v2.fetch_accounts()
            by_currency = {str(item.get("currency") or "").upper(): item for item in accounts}
            krw = by_currency.get("KRW") or {}
            asset = by_currency.get(symbol.upper()) or {}
            krw_free = _number(krw.get("balance"))
            asset_free = _number(asset.get("balance"))
            return SpotAccount(
                krw_free=krw_free,
                krw_total=krw_free + _number(krw.get("locked")),
                asset_free=asset_free,
                asset_total=asset_free + _number(asset.get("locked")),
                average_buy_price_krw=_number(asset.get("avg_buy_price")) or None,
            )

        balance = self.exchange.fetch_balance()
        krw = balance.get("KRW") or {}
        asset = balance.get(symbol.upper()) or {}
        return SpotAccount(
            krw_free=_number(krw.get("free")),
            krw_total=_number(krw.get("total")),
            asset_free=_number(asset.get("free")),
            asset_total=_number(asset.get("total")),
            average_buy_price_krw=_find_average_buy_price(balance.get("info"), symbol),
        )

    def market_steps(self, symbol: str) -> tuple[float, float]:
        self.exchange.load_markets()
        market = self.exchange.market(self.market_symbol(symbol))
        precision = market.get("precision") or {}
        amount_step = _number(precision.get("amount"), 0.000001)
        price_step = _number(precision.get("price"), 0.0001)
        # CCXT precision can be a digit count on older modes. Conservative defaults
        # are used when it is not an explicit tick size.
        if amount_step >= 1:
            amount_step = 10 ** (-int(amount_step))
        if price_step >= 1:
            price_step = 10 ** (-int(price_step))
        return amount_step or 0.000001, price_step or 0.0001

    def place_limit_buy(
        self,
        symbol: str,
        amount: float,
        limit_price: float,
        timeout_seconds: int,
        capital_cap_krw: float,
    ) -> OrderFill:
        market = self.market_symbol(symbol)
        precise_amount = float(self.exchange.amount_to_precision(market, amount))
        precise_price = float(self.exchange.price_to_precision(market, limit_price))
        if precise_amount * precise_price > capital_cap_krw:
            capped_amount = capital_cap_krw / precise_price
            precise_amount = float(self.exchange.amount_to_precision(market, capped_amount))
        if precise_amount <= 0 or precise_amount * precise_price > capital_cap_krw:
            raise ValueError(
                f"Bithumb order blocked by the configured {capital_cap_krw:,.0f} KRW cap"
            )
        if self.private_v2 is not None:
            order = self.private_v2.create_order(
                {
                    "market": self.v2_market_symbol(symbol),
                    "side": "bid",
                    "order_type": "limit",
                    "price": self.exchange.price_to_precision(market, precise_price),
                    "volume": self.exchange.amount_to_precision(market, precise_amount),
                }
            )
            return self._wait_for_v2_order(order, timeout_seconds)
        order = self.exchange.create_order(
            market,
            "limit",
            "buy",
            precise_amount,
            precise_price,
        )
        return self._wait_for_order(market, order, timeout_seconds)

    def place_market_sell(self, symbol: str, amount: float) -> OrderFill:
        market = self.market_symbol(symbol)
        precise_amount = float(self.exchange.amount_to_precision(market, amount))
        if self.private_v2 is not None:
            order = self.private_v2.create_order(
                {
                    "market": self.v2_market_symbol(symbol),
                    "side": "ask",
                    "order_type": "market",
                    "volume": self.exchange.amount_to_precision(market, precise_amount),
                }
            )
            return self._wait_for_v2_order(order, 8)
        order = self.exchange.create_order(market, "market", "sell", precise_amount)
        return self._filled_order(market, order)

    @staticmethod
    def v2_market_symbol(symbol: str) -> str:
        return f"KRW-{symbol.upper()}"

    def _wait_for_v2_order(self, order: dict, timeout_seconds: int) -> OrderFill:
        assert self.private_v2 is not None
        order_id = str(order.get("order_id") or order.get("uuid") or "")
        if not order_id:
            raise RuntimeError("Bithumb API 2.0 order response did not include an order ID")
        deadline = time.monotonic() + timeout_seconds
        latest = order
        while time.monotonic() < deadline:
            latest = self.private_v2.fetch_order(order_id)
            if str(latest.get("state") or "").lower() in {"done", "cancel"}:
                break
            time.sleep(0.25)
        if str(latest.get("state") or "").lower() in {"wait", "watch", "pending"}:
            try:
                self.private_v2.cancel_order(order_id)
            except BithumbV2Error as exc:
                if exc.status_code not in {404, 422}:
                    raise
            latest = self.private_v2.fetch_order(order_id)
        return self._filled_v2_order(latest, order_id)

    @staticmethod
    def _filled_v2_order(order: dict, order_id: str) -> OrderFill:
        trades = order.get("trades") if isinstance(order.get("trades"), list) else []
        filled = _number(order.get("executed_volume"), _number(order.get("executed_quantity")))
        trade_cost = sum(
            _number(trade.get("funds"), _number(trade.get("trade_amount")))
            for trade in trades
            if isinstance(trade, dict)
        )
        if filled <= 0:
            filled = sum(
                _number(trade.get("volume"), _number(trade.get("trade_quantity")))
                for trade in trades
                if isinstance(trade, dict)
            )
        cost = _number(
            order.get("executed_funds"),
            _number(order.get("executed_amount"), trade_cost),
        )
        average = cost / filled if filled > 0 and cost > 0 else 0.0
        if average <= 0 and trades and filled > 0:
            weighted_cost = sum(
                _number(trade.get("price"), _number(trade.get("trade_price")))
                * _number(trade.get("volume"), _number(trade.get("trade_quantity")))
                for trade in trades
                if isinstance(trade, dict)
            )
            average = weighted_cost / filled if weighted_cost > 0 else 0.0
            cost = cost or weighted_cost
        if average <= 0:
            average = _number(order.get("price"), _number(order.get("order_price")))
            cost = cost or filled * average
        state = str(order.get("state") or "unknown").lower()
        status = {"wait": "open", "watch": "open", "done": "closed", "cancel": "canceled"}.get(
            state, state
        )
        return OrderFill(
            order_id=order_id,
            filled_base=filled,
            average_price=average,
            cost=cost,
            status=status,
        )

    def _wait_for_order(self, market: str, order: dict, timeout_seconds: int) -> OrderFill:
        order_id = str(order["id"])
        deadline = time.monotonic() + timeout_seconds
        latest = order
        while time.monotonic() < deadline:
            latest = self.exchange.fetch_order(order_id, market)
            if latest.get("status") in {"closed", "canceled", "rejected", "expired"}:
                break
            time.sleep(0.25)
        if latest.get("status") == "open":
            try:
                self.exchange.cancel_order(order_id, market)
            except (ccxt.OrderNotFound, ccxt.InvalidOrder):
                pass
            latest = self.exchange.fetch_order(order_id, market)
        return self._filled_order(market, latest)

    def _filled_order(self, market: str, order: dict) -> OrderFill:
        if order.get("id") and order.get("filled") is None:
            order = self.exchange.fetch_order(str(order["id"]), market)
        filled = _number(order.get("filled"))
        average = _number(order.get("average"), _number(order.get("price")))
        cost = _number(order.get("cost"), filled * average)
        return OrderFill(
            order_id=str(order.get("id", "unknown")),
            filled_base=filled,
            average_price=average,
            cost=cost,
            status=str(order.get("status", "unknown")),
        )


class BinanceFuturesClient:
    def __init__(self) -> None:
        self.exchange = ccxt.binanceusdm(
            {
                "apiKey": os.getenv("BINANCE_API_KEY", ""),
                "secret": os.getenv("BINANCE_API_SECRET", ""),
                "enableRateLimit": True,
                "timeout": 10_000,
                "options": {
                    "defaultType": "swap",
                    "fetchCurrencies": False,
                    "adjustForTimeDifference": True,
                },
            }
        )

    @staticmethod
    def market_symbol(symbol: str) -> str:
        return f"{symbol.upper()}/USDT:USDT"

    def fetch_quote(self, symbol: str) -> Quote:
        ticker = _retry_read(
            lambda: self.exchange.fetch_ticker(self.market_symbol(symbol))
        )
        return _quote_from_ticker(ticker)

    def fetch_account(self, symbol: str) -> FuturesAccount:
        return _retry_read(lambda: self._fetch_account_once(symbol))

    def _fetch_account_once(self, symbol: str) -> FuturesAccount:
        market = self.market_symbol(symbol)
        balance = self.exchange.fetch_balance()
        fetch_positions_risk = getattr(self.exchange, "fetch_positions_risk", None)
        positions = (
            fetch_positions_risk([market])
            if fetch_positions_risk is not None
            else self.exchange.fetch_positions()
        )
        same_asset = [
            item
            for item in positions
            if str(item.get("symbol") or "").upper().startswith(f"{symbol.upper()}/")
        ]
        parsed = [self._parse_position(item) for item in same_asset]
        selected = next(
            (
                item
                for item in parsed
                if item.market == market and item.side == "short" and item.base_size > 0
            ),
            None,
        )
        if selected is None:
            selected = next(
                (item for item in parsed if item.side == "short" and item.base_size > 0),
                None,
            )
        if selected is None:
            selected = next((item for item in parsed if item.market == market), FuturesPosition())
        collateral = balance.get(selected.quote_currency) or {}
        info = balance.get("info") if isinstance(balance.get("info"), dict) else {}
        margin_balance = _optional_number(info.get("totalMarginBalance"))
        maintenance_margin = _optional_number(info.get("totalMaintMargin"))
        margin_ratio_pct = None
        if margin_balance is not None and margin_balance > 0 and maintenance_margin is not None:
            margin_ratio_pct = maintenance_margin / margin_balance * 100
        if maintenance_margin is None:
            maintenance_margin = selected.maintenance_margin_usdt
        if margin_ratio_pct is None:
            margin_ratio_pct = selected.margin_ratio_pct
        return FuturesAccount(
            usdt_free=_number(collateral.get("free")),
            usdt_total=_number(collateral.get("total")),
            collateral_currency=selected.quote_currency,
            position=selected,
            margin_balance_usdt=margin_balance,
            maintenance_margin_usdt=maintenance_margin,
            margin_ratio_pct=margin_ratio_pct,
        )

    def _parse_position(self, position: dict | None) -> FuturesPosition:
        if not position:
            return FuturesPosition()
        contracts = _number(position.get("contracts"))
        contract_size = _number(position.get("contractSize"), 1.0) or 1.0
        base_size = contracts * contract_size
        side = str(position.get("side") or "flat").lower()
        if side not in {"long", "short"} or base_size <= 0:
            side = "flat"
            base_size = 0.0
        initial_margin = _optional_number(position.get("initialMargin"))
        maintenance_margin = _optional_number(position.get("maintenanceMargin"))
        margin_ratio = _optional_number(position.get("marginRatio"))
        short_roe = _optional_number(position.get("percentage"))
        unrealized_pnl = _number(position.get("unrealizedPnl"))
        if short_roe is None and initial_margin is not None and initial_margin > 0:
            short_roe = unrealized_pnl / initial_margin * 100
        return FuturesPosition(
            market=str(position.get("symbol")) if position.get("symbol") else None,
            quote_currency=(
                str(position.get("symbol")).split("/")[1].split(":")[0]
                if "/" in str(position.get("symbol") or "")
                else "USDT"
            ),
            side=side,
            base_size=base_size,
            entry_price_usdt=_number(position.get("entryPrice")) or None,
            mark_price_usdt=_number(position.get("markPrice")) or None,
            unrealized_pnl_usdt=unrealized_pnl,
            leverage=_number(position.get("leverage")) or None,
            liquidation_price_usdt=_number(position.get("liquidationPrice")) or None,
            initial_margin_usdt=initial_margin,
            maintenance_margin_usdt=maintenance_margin,
            margin_ratio_pct=margin_ratio * 100 if margin_ratio is not None else None,
            short_roe_pct=short_roe,
        )

    def set_leverage(self, symbol: str, leverage: int) -> None:
        if leverage not in {1, 2}:
            raise ValueError("Leverage is hard-limited to 1x or 2x")
        self.exchange.set_leverage(leverage, self.market_symbol(symbol))

    def base_amount_step(self, symbol: str) -> float:
        market_symbol = self.market_symbol(symbol)
        self.exchange.load_markets()
        market = self.exchange.market(market_symbol)
        contract_size = _number(market.get("contractSize"), 1.0) or 1.0
        amount_precision = _number((market.get("precision") or {}).get("amount"))
        if amount_precision <= 0:
            raise RuntimeError(f"Binance amount precision is unavailable for {market_symbol}")
        if self.exchange.precisionMode == ccxt.TICK_SIZE:
            contract_step = amount_precision
        else:
            contract_step = 10 ** (-int(amount_precision))
        return contract_step * contract_size

    def place_short(self, symbol: str, base_amount: float) -> OrderFill:
        return self._place_futures_order(symbol, "sell", base_amount, reduce_only=False)

    def close_short(self, symbol: str, base_amount: float) -> OrderFill:
        return self._place_futures_order(symbol, "buy", base_amount, reduce_only=True)

    def _place_futures_order(
        self,
        symbol: str,
        side: str,
        base_amount: float,
        *,
        reduce_only: bool,
    ) -> OrderFill:
        market_symbol = self.market_symbol(symbol)
        self.exchange.load_markets()
        market = self.exchange.market(market_symbol)
        contract_size = _number(market.get("contractSize"), 1.0) or 1.0
        contracts = base_amount / contract_size
        precise_contracts = float(self.exchange.amount_to_precision(market_symbol, contracts))
        params: dict[str, object] = {}
        hedged = False
        try:
            hedged = bool(self.exchange.fetch_position_mode(market_symbol).get("hedged"))
        except (ccxt.NotSupported, ccxt.ExchangeError):
            hedged = False
        if hedged:
            params["positionSide"] = "SHORT"
        elif reduce_only:
            params["reduceOnly"] = True
        order = self.exchange.create_order(
            market_symbol,
            "market",
            side,
            precise_contracts,
            None,
            params,
        )
        average = _number(order.get("average"), _number(order.get("price")))
        filled_missing = order.get("filled") is None
        if order.get("id") and (filled_missing or average <= 0):
            try:
                order = self.exchange.fetch_order(str(order["id"]), market_symbol)
            except ccxt.BaseError:
                if filled_missing:
                    raise
        filled_contracts = _number(order.get("filled"), precise_contracts)
        average = _number(order.get("average"), _number(order.get("price")))
        filled_base = filled_contracts * contract_size
        cost = _number(order.get("cost"))
        if average <= 0 and filled_base > 0 and cost > 0:
            average = cost / filled_base
        return OrderFill(
            order_id=str(order.get("id", "unknown")),
            filled_base=filled_base,
            average_price=average,
            cost=cost or filled_base * average,
            status=str(order.get("status", "unknown")),
        )


def private_api_keys_configured() -> dict[str, bool]:
    return {
        "bithumb": bool(os.getenv("BITHUMB_API_KEY") and os.getenv("BITHUMB_API_SECRET")),
        "binance": bool(os.getenv("BINANCE_API_KEY") and os.getenv("BINANCE_API_SECRET")),
    }
