from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, ROUND_DOWN


class RiskViolation(ValueError):
    pass


@dataclass(frozen=True)
class OpenOrderPlan:
    requested_krw: float
    max_limit_price_krw: float
    base_size: float
    maximum_spot_spend_krw: float
    maximum_futures_margin_krw: float
    maximum_committed_capital_krw: float
    leverage: int


def build_open_order_plan(
    *,
    requested_krw: float,
    spot_ask_krw: float,
    futures_price_usdt: float,
    usd_krw: float,
    slippage_bps: int,
    leverage: int,
    capital_cap_krw: float,
    amount_step: float = 0.000001,
    price_step: float = 0.0001,
) -> OpenOrderPlan:
    """Cap combined spot cash and estimated futures margin at the configured limit."""

    requested = Decimal(str(requested_krw))
    capital_cap = Decimal(str(capital_cap_krw))
    ask = Decimal(str(spot_ask_krw))
    futures_price = Decimal(str(futures_price_usdt))
    fx_rate = Decimal(str(usd_krw))
    if capital_cap <= 0:
        raise RiskViolation("Capital cap must be positive")
    if requested <= 0 or requested > capital_cap:
        raise RiskViolation(f"Requested amount must be at most {capital_cap_krw:.0f} KRW")
    if ask <= 0 or futures_price <= 0 or fx_rate <= 0:
        raise RiskViolation("Spot, futures, and FX prices must be positive")
    if leverage not in {1, 2}:
        raise RiskViolation("Binance leverage is hard-limited to 1x or 2x")
    if not 0 <= slippage_bps <= 200:
        raise RiskViolation("Slippage must be between 0 and 200 bps")

    price_quantum = Decimal(str(price_step))
    amount_quantum = Decimal(str(amount_step))
    price_multiplier = Decimal(1) + (Decimal(slippage_bps) / Decimal(10_000))
    limit_price = (ask * price_multiplier).quantize(price_quantum)
    if limit_price < ask * price_multiplier:
        limit_price += price_quantum
    futures_margin_per_base = (futures_price * fx_rate * price_multiplier) / Decimal(leverage)
    committed_capital_per_base = limit_price + futures_margin_per_base
    size = (
        (requested / committed_capital_per_base / amount_quantum)
        .to_integral_value(rounding=ROUND_DOWN)
        * amount_quantum
    )
    maximum_spot_spend = size * limit_price
    maximum_futures_margin = size * futures_margin_per_base
    maximum_committed_capital = maximum_spot_spend + maximum_futures_margin
    if size <= 0:
        raise RiskViolation("Order size rounds to zero")
    if maximum_committed_capital > requested or maximum_committed_capital > capital_cap:
        raise RiskViolation("Internal capital-cap invariant failed")
    return OpenOrderPlan(
        requested_krw=float(requested),
        max_limit_price_krw=float(limit_price),
        base_size=float(size),
        maximum_spot_spend_krw=float(maximum_spot_spend),
        maximum_futures_margin_krw=float(maximum_futures_margin),
        maximum_committed_capital_krw=float(maximum_committed_capital),
        leverage=leverage,
    )


def assert_live_order_cap(amount_krw: float, capital_cap_krw: float) -> None:
    if capital_cap_krw <= 0 or amount_krw <= 0 or amount_krw > capital_cap_krw:
        raise RiskViolation(
            f"Live trade blocked: {amount_krw:.2f} KRW exceeds the "
            f"{capital_cap_krw:.2f} KRW capital envelope"
        )
