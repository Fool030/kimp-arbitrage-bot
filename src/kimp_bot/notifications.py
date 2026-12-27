from __future__ import annotations

from datetime import datetime, timezone
from html import escape
from zoneinfo import ZoneInfo

from kimp_bot.config import TradingConfig
from kimp_bot.core import MarketSnapshot, PnlBreakdown
from kimp_bot.execution import CloseExecution, OpenExecution
from kimp_bot.exchanges import FuturesAccount, SpotAccount
from kimp_bot.risk import BinanceLiquidationRisk
from kimp_bot.state import PositionState, TradeLog


SEOUL_TIMEZONE = ZoneInfo("Asia/Seoul")


class NotificationFormatter:
    """Render Telegram HTML from explicit immutable inputs."""

    @staticmethod
    def _html(value: object) -> str:
        return escape(str(value), quote=False)

    @classmethod
    def _line(cls, label: str, value: object) -> str:
        return f"• <b>{cls._html(label)}</b>  <code>{cls._html(value)}</code>"

    @classmethod
    def _pre(cls, *lines: str) -> str:
        return f"<pre>{cls._html(chr(10).join(lines))}</pre>"

    @staticmethod
    def _timestamp(value: datetime) -> str:
        return value.astimezone(SEOUL_TIMEZONE).strftime("%Y-%m-%d %H:%M:%S KST")

    @classmethod
    def _now(cls) -> str:
        return cls._timestamp(datetime.now(timezone.utc))

    @classmethod
    def service_event(
        cls,
        *,
        event: str,
        live_trading: bool,
        automation_enabled: bool,
        symbol: str,
        max_experiment_krw: float,
    ) -> str:
        mode = "LIVE" if live_trading else "SIMULATION"
        automation = "ON" if automation_enabled else "OFF"
        return (
            f"🤖 <b>KIMP BOT · {cls._html(event)}</b>\n"
            f"<code>{mode} · {cls._html(symbol)} · AUTO {automation}</code>\n\n"
            "💰 <b>운영 한도</b>\n"
            f"{cls._line('최대 자본', f'{max_experiment_krw:,.0f} KRW')}\n\n"
            f"🕒 <code>{cls._now()}</code>"
        )

    @classmethod
    def automation(
        cls,
        *,
        enabled: bool,
        reason: str,
        live_trading: bool,
        settings: TradingConfig,
        market: MarketSnapshot | None,
    ) -> str:
        title = "🟢 <b>자동매매 · ON</b>" if enabled else "⚪️ <b>자동매매 · OFF</b>"
        mode = "LIVE" if live_trading else "SIMULATION"
        lines = [
            title,
            f"<code>{mode} · {cls._html(settings.symbol)}</code>",
            "",
            "🎯 <b>전략 설정</b>",
            cls._line("변경 사유", reason),
            cls._pre(
                f"진입  ≤ {settings.entry_kimp_below_pct:.3f}%",
                f"청산  ≥ {settings.exit_kimp_above_pct:.3f}%",
            ),
        ]
        if market:
            lines.extend(
                [
                    "",
                    "📊 <b>현재 김프</b>",
                    cls._pre(
                        f"현재  {market.kimp_pct:+.3f}%",
                        f"진입  {market.entry_kimp_pct:+.3f}%",
                        f"청산  {market.exit_kimp_pct:+.3f}%",
                    ),
                ]
            )
        lines.extend(["", f"🕒 <code>{cls._now()}</code>"])
        return "\n".join(lines)

    @classmethod
    def hourly_status(
        cls,
        *,
        snapshot: MarketSnapshot,
        position: PositionState,
        pnl: PnlBreakdown | None,
        spot_account: SpotAccount | None,
        futures_account: FuturesAccount | None,
        daily_entries: int,
        max_daily_entries: int,
    ) -> str:
        lines = [
            "⏱ <b>AUTO TRADING · 1시간 리포트</b>",
            f"<code>{cls._html(snapshot.symbol)} · AUTO ON</code>",
            "",
            "📊 <b>김치 프리미엄</b>",
            cls._pre(
                f"현재 김프  {snapshot.kimp_pct:+.3f}%  (last)",
                f"진입 김프  {snapshot.entry_kimp_pct:+.3f}%  (ask / bid)",
                f"청산 김프  {snapshot.exit_kimp_pct:+.3f}%  (bid / ask)",
            ),
            "",
            "💹 <b>시장 가격</b>",
            cls._pre(
                f"Bithumb   {snapshot.bithumb.last:,.4f} KRW",
                f"Binance   {snapshot.binance.last:,.6f} USDT",
                f"USD/KRW   {snapshot.usd_krw.last:,.2f}",
            ),
            cls._line("환율 소스", snapshot.fx_source),
        ]
        if snapshot.usdt_krw:
            lines.append(
                cls._line(
                    "USDT/KRW",
                    (f"{snapshot.usdt_krw.last:,.2f} · FX 괴리 {snapshot.usdt_fx_gap_pct:+.3f}%"),
                )
            )
        lines.extend(["", "📦 <b>포지션</b>"])
        if position.is_open:
            entry_kimp = position.entry_kimp_pct
            entry_kimp_text = f"{entry_kimp:.3f}%" if entry_kimp is not None else "N/A"
            lines.append(
                cls._line(
                    "보유",
                    f"{position.size:g} {snapshot.symbol} · 진입 {entry_kimp_text}",
                )
            )
            if pnl:
                lines.append(
                    cls._pre(
                        f"총손익    {pnl.gross_pnl_krw:+,.0f} KRW",
                        f"수수료    {pnl.estimated_fees_krw:,.0f} KRW",
                        f"순손익    {pnl.net_pnl_krw:+,.0f} KRW",
                    )
                )
        else:
            lines.append("<code>포지션 없음</code>")
        balance_lines = []
        if spot_account:
            balance_lines.append(f"Bithumb   {spot_account.krw_free:,.0f} KRW")
        if futures_account:
            balance_lines.append(f"Binance   {futures_account.usdt_free:,.2f} USDT")
        if balance_lines:
            lines.extend(["", "💰 <b>가용 잔고</b>", cls._pre(*balance_lines)])
        lines.extend(
            [
                "",
                cls._line("오늘 진입", f"{daily_entries} / {max_daily_entries}"),
                f"🕒 <code>{cls._timestamp(snapshot.timestamp)}</code>",
            ]
        )
        return "\n".join(lines)

    @classmethod
    def open_position(
        cls,
        *,
        snapshot: MarketSnapshot,
        result: OpenExecution,
        position: PositionState,
    ) -> str:
        mode = "LIVE" if result.live else "SIMULATION"
        price_note = "시세 기반 추정" if result.entry_estimated else "거래소 체결가"
        spot_notional = result.matched_size * result.bithumb_fill_price
        futures_notional = result.matched_size * result.binance_fill_price
        entry_kimp = position.entry_kimp_pct
        entry_kimp_text = f"{entry_kimp:+.3f}%" if entry_kimp is not None else "N/A"
        return (
            "✅ <b>KIMP hedge 체결</b>\n"
            f"<code>{mode} · {cls._html(snapshot.symbol)} · {result.matched_size:g}</code>\n\n"
            "📌 <b>체결 요약</b>\n"
            f"{cls._line('진입 김프', entry_kimp_text)}\n"
            f"{cls._line('가격 기준', price_note)}\n\n"
            "🏦 <b>Bithumb · Spot BUY</b>\n"
            f"{cls._line('체결가', f'{result.bithumb_fill_price:,.4f} KRW')}\n"
            f"{cls._line('체결금액', f'{spot_notional:,.0f} KRW')}\n\n"
            "🌐 <b>Binance · Futures SHORT</b>\n"
            f"{cls._line('체결가', f'{result.binance_fill_price:,.6f} USDT')}\n"
            f"{cls._line('명목금액', f'{futures_notional:,.4f} USDT')}\n"
            f"{cls._line('레버리지', f'{result.plan.leverage}x')}\n\n"
            "💰 <b>자본</b>\n"
            f"{cls._line('USD/KRW', f'{snapshot.usd_krw.last:,.2f}')}\n"
            f"{cls._line('예상 투입자본', f'{result.plan.maximum_committed_capital_krw:,.0f} KRW')}\n\n"
            "🧾 <b>주문 ID</b>\n"
            f"{cls._line('Spot', result.spot_order_id)}\n"
            f"{cls._line('Futures', result.futures_order_id)}\n\n"
            f"🕒 <code>{cls._now()}</code>"
        )

    @classmethod
    def liquidation_risk(
        cls,
        *,
        symbol: str,
        risk: BinanceLiquidationRisk,
        action: str,
    ) -> str:
        title = (
            "🚨 <b>Binance 청산 위험 · 강제청산 기준</b>"
            if risk.level == "critical"
            else "⚠️ <b>Binance 청산 위험 경고</b>"
        )
        liquidation_distance = cls._risk_pct(risk.liquidation_distance_pct)
        margin_ratio = cls._risk_pct(risk.margin_ratio_pct)
        maintenance_margin = cls._risk_usdt(risk.maintenance_margin_usdt)
        short_roe = cls._risk_pct(risk.short_roe_pct, signed=True)
        trigger_labels = {
            "liquidation_distance": "청산가 거리",
            "margin_ratio": "증거금률",
            "short_roe": "숏 ROE",
        }
        triggers = ", ".join(trigger_labels.get(item, item) for item in risk.triggers)
        return (
            f"{title}\n"
            f"<code>{cls._html(symbol)} · {risk.level.upper()}</code>\n\n"
            "📉 <b>Binance 포지션 위험 지표</b>\n"
            f"{cls._line('청산가 거리', liquidation_distance)}\n"
            f"{cls._line('증거금률', margin_ratio)}\n"
            f"{cls._line('유지증거금', maintenance_margin)}\n"
            f"{cls._line('숏 ROE', short_roe)}\n"
            f"{cls._line('발동 기준', triggers)}\n\n"
            f"{cls._line('조치', action)}\n\n"
            f"🕒 <code>{cls._now()}</code>"
        )

    @classmethod
    def close_position(
        cls,
        *,
        snapshot: MarketSnapshot,
        result: CloseExecution,
        position: PositionState,
        reason: str,
        trade_log: TradeLog,
        liquidation_risk: BinanceLiquidationRisk | None,
    ) -> str:
        reason_label = {
            "manual": "수동 청산",
            "close": "목표 김프 도달",
            "stop_loss": "손절 기준 도달",
            "liquidation_risk": "Binance 청산 위험 강제청산",
        }.get(reason, reason)
        residual = "부분 청산" if result.residual_size > 0 else "전량 청산"
        residual_block = ""
        if result.residual_size > 0:
            residual_block = (
                f"{cls._line('Bithumb 현물 잔여', f'{result.spot_residual_size:g} {snapshot.symbol}')}\n"
                f"{cls._line('Binance 숏 잔여', f'{result.short_residual_size:g} {snapshot.symbol}')}\n"
            )
        pnl_block = cls._pre(
            f"현물         {trade_log.spot_pnl_krw:+,.0f} KRW",
            (
                f"선물         {trade_log.futures_pnl_krw:+,.0f} KRW  "
                f"({trade_log.futures_pnl_usdt:+,.4f} USDT)"
            ),
            f"총손익       {trade_log.gross_pnl_krw:+,.0f} KRW",
            f"예상 수수료  {trade_log.estimated_fees_krw:,.0f} KRW",
            f"예상 순손익  {trade_log.net_pnl_krw:+,.0f} KRW",
        )
        actual_block = ""
        if trade_log.actual_pnl_krw is not None and trade_log.roe_pct is not None:
            roe_basis = (
                f"{cls._line('테스트 ROE 기준', f'{trade_log.roe_capital_krw:,.0f} KRW')}\n"
                if (
                    trade_log.roe_mode == "initial_capital_test"
                    and trade_log.roe_capital_krw is not None
                )
                else ""
            )
            actual_block = (
                "💳 <b>실제 잔고 · 진입 환율 고정</b>\n"
                f"{cls._line('김프 거래 손익', f'{trade_log.actual_pnl_krw:+,.0f} KRW')}\n"
                f"{cls._line('환율 손익', f'{trade_log.actual_fx_pnl_krw:+,.0f} KRW')}\n"
                f"{cls._line('총자산 변화', f'{trade_log.account_pnl_krw:+,.0f} KRW')}\n"
                f"{cls._line('투입자본', f'{trade_log.deployed_capital_krw:,.0f} KRW')}\n"
                f"{roe_basis}"
                f"{cls._line('거래 ROE', f'{trade_log.roe_pct:+.4f}%')}\n\n"
            )
        risk_block = ""
        if reason == "liquidation_risk" and liquidation_risk is not None:
            risk_block = (
                "🚨 <b>강제청산 발동 지표</b>\n"
                f"{cls._line('청산가 거리', cls._risk_pct(liquidation_risk.liquidation_distance_pct))}\n"
                f"{cls._line('증거금률', cls._risk_pct(liquidation_risk.margin_ratio_pct))}\n"
                f"{cls._line('유지증거금', cls._risk_usdt(liquidation_risk.maintenance_margin_usdt))}\n"
                f"{cls._line('숏 ROE', cls._risk_pct(liquidation_risk.short_roe_pct, signed=True))}\n\n"
            )
        return (
            "🏁 <b>KIMP hedge 청산</b>\n"
            f"<code>{'LIVE' if result.live else 'SIMULATION'} · "
            f"{cls._html(snapshot.symbol)} · {result.closed_size:g}</code>\n\n"
            "🎯 <b>청산 결과</b>\n"
            f"{cls._line('사유', reason_label)}\n"
            f"{cls._line('상태', residual)}\n"
            f"{cls._line('청산 수량', f'{result.closed_size:g} {snapshot.symbol}')}\n"
            f"{residual_block}\n"
            f"{risk_block}"
            "📊 <b>김치 프리미엄</b>\n"
            f"{cls._line('진입 → 청산 김프', f'{trade_log.entry_kimp_pct:+.3f}% → {trade_log.exit_kimp_pct:+.3f}%')}\n\n"
            "💱 <b>청산 체결가</b>\n"
            f"{cls._line('Bithumb 매도 체결가', f'{trade_log.exit_bithumb_krw:,.4f} KRW')}\n"
            f"{cls._line('Binance 숏 청산가', f'{trade_log.exit_binance_usdt:,.6f} USDT')}\n\n"
            f"{actual_block}"
            "💰 <b>예상 손익</b>\n"
            f"{pnl_block}\n\n"
            f"🕒 <code>{cls._now()}</code>"
        )

    @classmethod
    def external_position(
        cls,
        *,
        symbol: str,
        detail: str,
        spot_size: float,
        short_size: float,
    ) -> str:
        return (
            "⚠️ <b>외부 포지션 감지</b>\n"
            "<code>OBSERVE ONLY</code>\n\n"
            f"{cls._line('상태', detail)}\n"
            f"{cls._line('Bithumb 현물', f'{spot_size:g} {symbol}')}\n"
            f"{cls._line('Binance 숏', f'{short_size:g} {symbol}')}\n\n"
            "앱이 생성한 포지션이 아니므로 자동 청산하지 않습니다."
        )

    @classmethod
    def session_armed(cls, max_experiment_krw: float) -> str:
        return (
            "🔐 <b>라이브 세션 무장</b>\n"
            "<code>LIVE ORDERS ENABLED</code>\n\n"
            f"{cls._line('자본 한도', f'{max_experiment_krw:,.0f} KRW')}\n\n"
            "이 프로세스에서 실제 주문이 허용되었습니다."
        )

    @classmethod
    def maximum_session_armed(
        cls,
        *,
        maximum_hedge_notional_krw: float,
        limiting_venue_label: str,
        maximum_spot_spend_krw: float,
        maximum_futures_margin_krw: float,
        maximum_cap: float,
    ) -> str:
        return (
            "🔐 <b>최대 자본으로 라이브 세션 무장</b>\n"
            "<code>LIVE ORDERS ENABLED · MAX</code>\n\n"
            f"{cls._line('최대 헤지 명목가치', f'{maximum_hedge_notional_krw:,.0f} KRW')}\n"
            f"{cls._line('제한 거래소', limiting_venue_label)}\n"
            f"{cls._line('예상 현물 매수', f'{maximum_spot_spend_krw:,.0f} KRW')}\n"
            f"{cls._line('예상 선물 증거금', f'{maximum_futures_margin_krw:,.0f} KRW')}\n"
            f"{cls._line('내부 자본 한도', f'{maximum_cap:,.0f} KRW')}\n\n"
            "왕복 예상 수수료와 선물 증거금 버퍼를 제외한 현재 최대치입니다."
        )

    @staticmethod
    def session_disarmed() -> str:
        return (
            "🔓 <b>라이브 세션 무장 해제</b>\n"
            "<code>LIVE ORDERS DISABLED</code>\n\n"
            "실제 주문과 자동매매가 중지되었습니다."
        )

    @classmethod
    def error(
        cls,
        *,
        automation_enabled: bool,
        source: str,
        error_type: str,
        message: str,
        market: MarketSnapshot | None,
    ) -> str:
        lines = [
            "🚨 <b>KIMP bot 오류</b>",
            f"<code>AUTO {'ON' if automation_enabled else 'OFF'}</code>",
            "",
            "🔎 <b>오류 정보</b>",
            cls._line("영역", source),
            cls._line("유형", error_type),
            f"<blockquote>{cls._html(message)}</blockquote>",
        ]
        if market:
            lines.extend(
                [
                    "📊 <b>발생 시점 시장</b>",
                    cls._line("김프 / 심볼", f"{market.kimp_pct:+.3f}% · {market.symbol}"),
                ]
            )
        else:
            lines.extend(["📊 <b>발생 시점 시장</b>", "<code>데이터 준비 전</code>"])
        lines.extend(["", f"🕒 <code>{cls._now()}</code>"])
        return "\n".join(lines)

    @staticmethod
    def _risk_pct(value: float | None, *, signed: bool = False) -> str:
        if value is None:
            return "N/A"
        return f"{value:+.2f}%" if signed else f"{value:.2f}%"

    @staticmethod
    def _risk_usdt(value: float | None) -> str:
        return "N/A" if value is None else f"{value:.4f} USDT"
