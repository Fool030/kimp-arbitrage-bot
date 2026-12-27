from __future__ import annotations

from dataclasses import dataclass, replace
from decimal import Decimal, ROUND_DOWN


class RiskViolation(ValueError):
    pass


FUTURES_MARGIN_BUFFER_RATE = Decimal("0.05")
ROUND_TRIP_FEE_SIDES = Decimal(2)
SPOT_ORDER_BUFFER_RATE = Decimal("0.001")


@dataclass(frozen=True)
class OpenOrderPlan:
    requested_krw: float
    max_limit_price_krw: float
    base_size: float
    maximum_spot_spend_krw: float
    maximum_futures_margin_krw: float
    maximum_committed_capital_krw: float
    leverage: int
    maximum_hedge_notional_krw: float | None = None
    limiting_venue: str | None = None


@dataclass(frozen=True)
class BinanceLiquidationRisk:
    level: str
    liquidation_distance_pct: float | None
    margin_ratio_pct: float | None
    maintenance_margin_usdt: float | None
    short_roe_pct: float | None
    triggers: tuple[str, ...]


def assess_binance_liquidation_risk(
    *,
    mark_price_usdt: float | None,
    liquidation_price_usdt: float | None,
    margin_ratio_pct: float | None,
    maintenance_margin_usdt: float | None,
    short_roe_pct: float | None,
    warning_liquidation_distance_pct: float,
    force_close_liquidation_distance_pct: float,
    warning_margin_ratio_pct: float,
    force_close_margin_ratio_pct: float,
    warning_short_roe_pct: float,
    force_close_short_roe_pct: float,
) -> BinanceLiquidationRisk:
    liquidation_distance_pct = None
    if (
        mark_price_usdt is not None
        and mark_price_usdt > 0
        and liquidation_price_usdt is not None
        and liquidation_price_usdt > 0
    ):
        liquidation_distance_pct = (liquidation_price_usdt / mark_price_usdt - 1) * 100

    warning_triggers: list[str] = []
    critical_triggers: list[str] = []
    if liquidation_distance_pct is not None:
        if liquidation_distance_pct <= force_close_liquidation_distance_pct:
            critical_triggers.append("liquidation_distance")
        elif liquidation_distance_pct <= warning_liquidation_distance_pct:
            warning_triggers.append("liquidation_distance")
    if margin_ratio_pct is not None:
        if margin_ratio_pct >= force_close_margin_ratio_pct:
            critical_triggers.append("margin_ratio")
        elif margin_ratio_pct >= warning_margin_ratio_pct:
            warning_triggers.append("margin_ratio")
    if short_roe_pct is not None:
        if short_roe_pct <= force_close_short_roe_pct:
            critical_triggers.append("short_roe")
        elif short_roe_pct <= warning_short_roe_pct:
            warning_triggers.append("short_roe")

    if critical_triggers:
        level = "critical"
        triggers = critical_triggers
    elif warning_triggers:
        level = "warning"
        triggers = warning_triggers
    else:
        level = "safe"
        triggers = []
    return BinanceLiquidationRisk(
        level=level,
        liquidation_distance_pct=liquidation_distance_pct,
        margin_ratio_pct=margin_ratio_pct,
        maintenance_margin_usdt=maintenance_margin_usdt,
        short_roe_pct=short_roe_pct,
        triggers=tuple(triggers),
    )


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
    size = (requested / committed_capital_per_base / amount_quantum).to_integral_value(
        rounding=ROUND_DOWN
    ) * amount_quantum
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


def build_maximum_open_order_plan(
    *,
    spot_free_krw: float,
    futures_free_usdt: float,
    spot_ask_krw: float,
    futures_price_usdt: float,
    usd_krw: float,
    slippage_bps: int,
    leverage: int,
    estimated_fee_bps_per_leg: float,
    amount_step: float = 0.000001,
    price_step: float = 0.0001,
) -> OpenOrderPlan:
    """Build the largest whole-KRW plan covered by both free balances."""

    spot_free = Decimal(str(spot_free_krw))
    futures_free = Decimal(str(futures_free_usdt))
    ask = Decimal(str(spot_ask_krw))
    futures_price = Decimal(str(futures_price_usdt))
    fx_rate = Decimal(str(usd_krw))
    fee_rate = Decimal(str(estimated_fee_bps_per_leg)) / Decimal(10_000)
    amount_quantum = Decimal(str(amount_step))
    price_quantum = Decimal(str(price_step))
    if spot_free <= 0 or futures_free <= 0:
        raise RiskViolation("Both free account balances must be positive")
    if ask <= 0 or futures_price <= 0 or fx_rate <= 0:
        raise RiskViolation("Spot, futures, and FX prices must be positive")
    if leverage not in {1, 2}:
        raise RiskViolation("Binance leverage is hard-limited to 1x or 2x")
    if not 0 <= slippage_bps <= 200:
        raise RiskViolation("Slippage must be between 0 and 200 bps")
    if fee_rate < 0:
        raise RiskViolation("Estimated fee rate must not be negative")
    if amount_quantum <= 0 or price_quantum <= 0:
        raise RiskViolation("Order precision must be positive")

    price_multiplier = Decimal(1) + (Decimal(slippage_bps) / Decimal(10_000))
    limit_price = (ask * price_multiplier).quantize(price_quantum)
    if limit_price < ask * price_multiplier:
        limit_price += price_quantum
    buffered_futures_price = futures_price * price_multiplier

    spot_required_per_base = limit_price * (
        Decimal(1) + ROUND_TRIP_FEE_SIDES * fee_rate + SPOT_ORDER_BUFFER_RATE
    )
    futures_required_per_base = (buffered_futures_price / Decimal(leverage)) * (
        Decimal(1) + FUTURES_MARGIN_BUFFER_RATE
    ) + buffered_futures_price * ROUND_TRIP_FEE_SIDES * fee_rate
    maximum_spot_size = spot_free / spot_required_per_base
    maximum_futures_size = futures_free / futures_required_per_base
    limiting_venue = "bithumb" if maximum_spot_size <= maximum_futures_size else "binance"
    maximum_size = min(maximum_spot_size, maximum_futures_size)
    maximum_size = (maximum_size / amount_quantum).to_integral_value(
        rounding=ROUND_DOWN
    ) * amount_quantum
    if maximum_size <= 0:
        raise RiskViolation("Available balances round the maximum order size to zero")

    futures_margin_per_base_krw = buffered_futures_price * fx_rate / Decimal(leverage)
    capital_budget = (maximum_size * (limit_price + futures_margin_per_base_krw)).to_integral_value(
        rounding=ROUND_DOWN
    )
    if capital_budget <= 0:
        raise RiskViolation("Available balances are below a 1 KRW capital budget")

    plan = build_open_order_plan(
        requested_krw=float(capital_budget),
        spot_ask_krw=spot_ask_krw,
        futures_price_usdt=futures_price_usdt,
        usd_krw=usd_krw,
        slippage_bps=slippage_bps,
        leverage=leverage,
        capital_cap_krw=float(capital_budget),
        amount_step=amount_step,
        price_step=price_step,
    )
    return replace(
        plan,
        maximum_hedge_notional_krw=plan.maximum_spot_spend_krw,
        limiting_venue=limiting_venue,
    )


def assert_live_order_cap(amount_krw: float, capital_cap_krw: float) -> None:
    if capital_cap_krw <= 0 or amount_krw <= 0 or amount_krw > capital_cap_krw:
        raise RiskViolation(
            f"Live trade blocked: {amount_krw:.2f} KRW exceeds the "
            f"{capital_cap_krw:.2f} KRW capital envelope"
        )
