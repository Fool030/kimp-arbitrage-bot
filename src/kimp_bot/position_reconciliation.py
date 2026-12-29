from __future__ import annotations

from dataclasses import dataclass, replace

from kimp_bot.core import MarketSnapshot
from kimp_bot.exchanges import BinanceFuturesClient, FuturesAccount, SpotAccount
from kimp_bot.state import PositionState

# Bithumb rejects KRW-market orders below this, so a smaller leftover cannot be sold.
MIN_SPOT_ORDER_KRW = 5_000


@dataclass(frozen=True)
class ExternalPositionNotice:
    detail: str
    spot_size: float
    short_size: float


@dataclass(frozen=True)
class ReconciliationDecision:
    position: PositionState
    activity: tuple[str, str] | None = None
    external_notice: ExternalPositionNotice | None = None
    automation_pause_reason: str | None = None
    position_sync_error: str | None = None
    clear_position_sync_error: bool = False


def is_usdt_futures_market(
    account: FuturesAccount | None,
    symbol: str,
) -> bool:
    if account is None:
        return False
    position = account.position
    return (
        account.collateral_currency.upper() == "USDT"
        and position.quote_currency.upper() == "USDT"
        and position.market is not None
        and position.market.upper() == BinanceFuturesClient.market_symbol(symbol)
    )


def reconcile_position(
    *,
    current: PositionState,
    spot_account: SpotAccount | None,
    futures_account: FuturesAccount | None,
    snapshot: MarketSnapshot,
) -> ReconciliationDecision:
    """Reconcile exchange balances without mutating service state or doing I/O."""

    if current.managed:
        return _reconcile_managed(
            current=current,
            spot_account=spot_account,
            futures_account=futures_account,
        )

    spot_size = spot_account.asset_total if spot_account else 0.0
    short_position = futures_account.position if futures_account else None
    valid_short_market = is_usdt_futures_market(futures_account, snapshot.symbol)
    short_size = (
        short_position.base_size
        if (valid_short_market and short_position is not None and short_position.side == "short")
        else 0.0
    )
    if short_size <= 0 and spot_size * snapshot.bithumb.bid < MIN_SPOT_ORDER_KRW:
        spot_size = 0.0
    matched_size = min(spot_size, short_size)
    detected_size = matched_size or max(spot_size, short_size)
    if detected_size <= 0:
        position = (
            PositionState(symbol=snapshot.symbol) if current.source == "external" else current
        )
        return ReconciliationDecision(position=position)

    if current.source == "external" and current.symbol == snapshot.symbol:
        position = replace(current)
        position.size = detected_size
        position.spot_size = spot_size
        position.short_size = short_size
        position.hedge_verified = matched_size > 0
        position.foreign_quote_currency = "USDT"
        return ReconciliationDecision(position=position)

    average_buy = spot_account.average_buy_price_krw if spot_account else None
    short_entry = (
        short_position.entry_price_usdt
        if valid_short_market and short_position is not None
        else None
    )
    position = PositionState(symbol=snapshot.symbol)
    position.open(
        size=detected_size,
        bithumb_price=average_buy or snapshot.bithumb.last,
        binance_price=short_entry or snapshot.binance.last,
        usd_krw=snapshot.usd_krw.last,
        source="external",
        managed=False,
        entry_estimated=True,
        hedge_verified=matched_size > 0,
        foreign_quote_currency="USDT",
        leverage=(
            short_position.leverage if valid_short_market and short_position is not None else None
        ),
    )
    position.spot_size = spot_size
    position.short_size = short_size
    if current.source == "external":
        return ReconciliationDecision(position=position)

    detail = (
        f"관찰 전용 헤지 {matched_size:g} {snapshot.symbol}"
        if matched_size > 0
        else f"짝이 맞지 않는 노출 {detected_size:g} {snapshot.symbol}"
    )
    activity_message = (
        f"Observe-only hedge: {matched_size:g} {snapshot.symbol}"
        if matched_size > 0
        else f"Unpaired account exposure: {detected_size:g} {snapshot.symbol}"
    )
    return ReconciliationDecision(
        position=position,
        activity=("Position detected", activity_message),
        external_notice=ExternalPositionNotice(
            detail=detail,
            spot_size=spot_size,
            short_size=short_size,
        ),
    )


def _reconcile_managed(
    *,
    current: PositionState,
    spot_account: SpotAccount | None,
    futures_account: FuturesAccount | None,
) -> ReconciliationDecision:
    if current.source == "simulation":
        return ReconciliationDecision(position=current)
    position = replace(current)
    if not spot_account or not futures_account:
        position.hedge_verified = False
        return ReconciliationDecision(
            position=position,
            automation_pause_reason="양 거래소의 managed hedge 검증 실패",
            position_sync_error=("Managed hedge could not be verified on both exchanges"),
        )

    short_position = futures_account.position
    valid_short_market = is_usdt_futures_market(
        futures_account,
        current.symbol,
    )
    actual_short = (
        short_position.base_size if valid_short_market and short_position.side == "short" else 0.0
    )
    actual_spot = spot_account.asset_total
    tolerance = max(current.size * 0.005, 0.000001)
    verified = actual_spot + tolerance >= current.size and actual_short + tolerance >= current.size
    position.spot_size = actual_spot
    position.short_size = actual_short
    position.hedge_verified = verified
    position.foreign_quote_currency = "USDT"
    if verified:
        return ReconciliationDecision(
            position=position,
            clear_position_sync_error=True,
        )
    return ReconciliationDecision(
        position=position,
        automation_pause_reason="실제 잔고와 managed hedge 불일치",
        position_sync_error=(
            "Managed hedge differs from exchange balances; automation was stopped"
        ),
    )
