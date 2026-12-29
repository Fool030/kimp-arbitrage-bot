from dataclasses import replace
from pathlib import Path
import sys
import tempfile
import time
import unittest
from datetime import datetime, timezone
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from kimp_bot.config import default_config, load_config
from kimp_bot.core import MarketSnapshot, Quote
from kimp_bot.execution import CloseExecution, OpenExecution
from kimp_bot.exchanges import FuturesAccount, FuturesPosition, SpotAccount
from kimp_bot.fx import FxRate, FxUnavailable
from kimp_bot.risk import OpenOrderPlan
from kimp_bot.service import ServiceError, TradingService
from kimp_bot.state import AccountEquitySnapshot, PositionState, PositionStore


class AccountBithumb:
    def __init__(self) -> None:
        self.fx = 1400.0

    def fetch_quote(self, symbol: str) -> Quote:
        return Quote(bid=704, ask=705, last=704.5)

    def fetch_usdt_krw_quote(self) -> Quote:
        return Quote(bid=self.fx - 1, ask=self.fx + 1, last=self.fx)

    def fetch_account(self, symbol: str) -> SpotAccount:
        return SpotAccount(
            krw_free=100_000,
            krw_total=100_000,
            asset_free=20,
            asset_total=20,
            average_buy_price_krw=690,
        )

    def market_steps(self, symbol: str) -> tuple[float, float]:
        return 0.0001, 0.01


class AccountBinance:
    def fetch_quote(self, symbol: str) -> Quote:
        return Quote(bid=0.5, ask=0.501, last=0.5005)

    def fetch_account(self, symbol: str) -> FuturesAccount:
        return FuturesAccount(
            usdt_free=100,
            usdt_total=110,
            position=FuturesPosition(
                market="XRP/USDT:USDT",
                quote_currency="USDT",
                side="short",
                base_size=15,
                entry_price_usdt=0.49,
                mark_price_usdt=0.5005,
                unrealized_pnl_usdt=-0.1575,
                leverage=2,
                liquidation_price_usdt=1.1,
            ),
        )

    def base_amount_step(self, symbol: str) -> float:
        return 0.1


class AccountFx:
    def __init__(self, rate: float = 1400.0) -> None:
        self.rate = rate
        self.is_fallback = False

    def fetch_usd_krw(self) -> FxRate:
        return FxRate(
            rate=self.rate,
            source="Test USD/KRW",
            as_of=datetime.now(timezone.utc),
            is_fallback=self.is_fallback,
        )


class RecoveringFx(AccountFx):
    def __init__(self, rate: float = 1400.0) -> None:
        super().__init__(rate)
        self.available = False

    def fetch_usd_krw(self) -> FxRate:
        if not self.available:
            raise FxUnavailable("USD/KRW sources unavailable")
        return super().fetch_usd_krw()


class EstimatedOpenExecutor:
    live_trading = True

    def __init__(self) -> None:
        self.plan = OpenOrderPlan(
            requested_krw=5_250,
            max_limit_price_krw=705,
            base_size=4.9,
            maximum_spot_spend_krw=3_454.5,
            maximum_futures_margin_krw=1_725,
            maximum_committed_capital_krw=5_179.5,
            leverage=2,
        )

    def plan_open(self, snapshot, settings, capital_cap_krw) -> OpenOrderPlan:
        return self.plan

    def open_hedged_position(self, snapshot, settings, capital_cap_krw) -> OpenExecution:
        return OpenExecution(
            live=True,
            plan=self.plan,
            matched_size=4.9,
            bithumb_fill_price=705,
            binance_fill_price=0.501,
            spot_order_id="spot-1",
            futures_order_id="short-1",
            message="Live hedge opened: 4.9 XRP",
            entry_estimated=True,
        )


class AdaptiveMaxExecutor:
    live_trading = True

    def __init__(self) -> None:
        self.open_amounts: list[float] = []

    @staticmethod
    def _plan(requested_krw: float, spot_spend_krw: float) -> OpenOrderPlan:
        return OpenOrderPlan(
            requested_krw=requested_krw,
            max_limit_price_krw=705,
            base_size=10,
            maximum_spot_spend_krw=spot_spend_krw,
            maximum_futures_margin_krw=requested_krw - spot_spend_krw - 100,
            maximum_committed_capital_krw=requested_krw - 100,
            leverage=2,
        )

    def plan_max_open(self, snapshot, settings, spot_account, futures_account) -> OpenOrderPlan:
        if snapshot.bithumb.ask <= 705:
            return self._plan(12_000, 9_000)
        return self._plan(8_000, 7_000)

    def plan_open(self, snapshot, settings, capital_cap_krw) -> OpenOrderPlan:
        if settings.order_amount_krw > 8_000:
            return self._plan(settings.order_amount_krw, 10_000)
        return self._plan(settings.order_amount_krw, 7_000)

    def open_hedged_position(self, snapshot, settings, capital_cap_krw) -> OpenExecution:
        self.open_amounts.append(settings.order_amount_krw)
        plan = self.plan_open(snapshot, settings, capital_cap_krw)
        return OpenExecution(
            live=True,
            plan=plan,
            matched_size=plan.base_size,
            bithumb_fill_price=snapshot.bithumb.ask,
            binance_fill_price=snapshot.binance.ask,
            spot_order_id="spot-max",
            futures_order_id="short-max",
            message="Live maximum hedge opened",
        )


class TightBalanceBithumb(AccountBithumb):
    def fetch_account(self, symbol: str) -> SpotAccount:
        return SpotAccount(krw_free=10_000, krw_total=10_000)


class FlatBalanceBinance(AccountBinance):
    def fetch_account(self, symbol: str) -> FuturesAccount:
        return FuturesAccount(usdt_free=100, usdt_total=100)


class OtherQuotePositionBinance(AccountBinance):
    def fetch_account(self, symbol: str) -> FuturesAccount:
        return FuturesAccount(
            usdt_free=100,
            usdt_total=110,
            collateral_currency="USDC",
            position=FuturesPosition(
                market="XRP/USDC:USDC",
                quote_currency="USDC",
                side="short",
                base_size=15,
            ),
        )


class LiveCloseExecutor:
    live_trading = True

    def close_hedged_position(self, snapshot, size) -> CloseExecution:
        return CloseExecution(
            live=True,
            closed_size=size,
            spot_closed_size=size,
            short_closed_size=size,
            spot_residual_size=0.0,
            short_residual_size=0.0,
            bithumb_fill_price=704,
            binance_fill_price=0.501,
            message=f"Live hedge closed: {size:g} XRP",
        )


class AsymmetricCloseExecutor:
    live_trading = True

    def close_hedged_position(self, snapshot, size) -> CloseExecution:
        return CloseExecution(
            live=True,
            closed_size=4,
            spot_closed_size=4,
            short_closed_size=10,
            spot_residual_size=6,
            short_residual_size=0,
            bithumb_fill_price=704,
            binance_fill_price=0.501,
            message="Live hedge closed: 4 XRP",
        )


class ClosingBalanceBithumb(AccountBithumb):
    def fetch_account(self, symbol: str) -> SpotAccount:
        return SpotAccount(krw_free=100_500_000, krw_total=100_500_000)


class ClosingBalanceBinance(AccountBinance):
    def fetch_account(self, symbol: str) -> FuturesAccount:
        return FuturesAccount(usdt_free=10_050, usdt_total=10_050)


class LiquidationWarningBinance(AccountBinance):
    def fetch_account(self, symbol: str) -> FuturesAccount:
        return FuturesAccount(
            usdt_free=20,
            usdt_total=100,
            maintenance_margin_usdt=60,
            margin_balance_usdt=100,
            margin_ratio_pct=60,
            position=FuturesPosition(
                market="XRP/USDT:USDT",
                side="short",
                base_size=4.9,
                entry_price_usdt=0.5,
                mark_price_usdt=0.6,
                unrealized_pnl_usdt=-0.98,
                leverage=2,
                liquidation_price_usdt=0.7,
                initial_margin_usdt=1.4,
                maintenance_margin_usdt=0.6,
                margin_ratio_pct=60,
                short_roe_pct=-70,
            ),
        )


class CriticalLiquidationBinance(AccountBinance):
    def fetch_account(self, symbol: str) -> FuturesAccount:
        return FuturesAccount(
            usdt_free=1,
            usdt_total=100,
            maintenance_margin_usdt=90,
            margin_balance_usdt=100,
            margin_ratio_pct=90,
            position=FuturesPosition(
                market="XRP/USDT:USDT",
                side="short",
                base_size=4.9,
                entry_price_usdt=0.5,
                mark_price_usdt=0.715,
                unrealized_pnl_usdt=-1.0535,
                leverage=2,
                liquidation_price_usdt=0.75,
                initial_margin_usdt=1.225,
                maintenance_margin_usdt=0.9,
                margin_ratio_pct=90,
                short_roe_pct=-86,
            ),
        )


class RecordingNotifier:
    def __init__(self) -> None:
        self.messages: list[str] = []

    def send(self, message: str) -> None:
        self.messages.append(message)


class FailingNotifier:
    def send(self, message: str) -> None:
        raise RuntimeError("telegram unavailable")


class FailingBinance(AccountBinance):
    def fetch_quote(self, symbol: str) -> Quote:
        raise RuntimeError("quote feed unavailable")


class FailingAccountBithumb(AccountBithumb):
    def fetch_account(self, symbol: str) -> SpotAccount:
        raise RuntimeError("Bithumb account unavailable")


def simulated_managed_service(
    path: Path,
    notifier: RecordingNotifier | None = None,
) -> TradingService:
    service = TradingService(
        default_config(),
        bithumb=AccountBithumb(),
        binance=AccountBinance(),
        fx=AccountFx(),
        store=PositionStore(path),
        private_api_enabled=False,
        notifier=notifier,
    )
    service._market = MarketSnapshot.now(
        "XRP",
        Quote(bid=0.5, ask=0.501, last=0.5005),
        Quote(bid=704, ask=705, last=704.5),
        Quote(bid=1400, ask=1400, last=1400),
    )
    position = PositionState(symbol="XRP")
    position.open(
        size=4.9,
        bithumb_price=705,
        binance_price=0.501,
        usd_krw=1400,
        source="simulation",
        managed=True,
    )
    service._position = position
    return service


class ServiceTests(unittest.TestCase):
    def setUp(self) -> None:
        # Automatic trades pause on weekends, so keep these tests independent of the day.
        weekday = patch("kimp_bot.core.fx_market_closed", return_value=False)
        weekday.start()
        self.addCleanup(weekday.stop)

    def test_poll_once_compatibility_adapter_delegates_with_a_warning(self) -> None:
        service = TradingService.__new__(TradingService)
        run_result = object()
        refresh_result = object()
        service.run_cycle = Mock(return_value=run_result)
        service.refresh_once = Mock(return_value=refresh_result)

        with self.assertWarns(DeprecationWarning):
            self.assertIs(service.poll_once(), run_result)
        with self.assertWarns(DeprecationWarning):
            self.assertIs(service.poll_once(evaluate=False), refresh_result)

        service.run_cycle.assert_called_once_with()
        service.refresh_once.assert_called_once_with()

    def test_fx_failure_blocks_strategy_until_rate_recovers(self) -> None:
        fx = RecoveringFx()
        with tempfile.TemporaryDirectory() as temporary:
            service = TradingService(
                default_config(),
                bithumb=AccountBithumb(),
                binance=AccountBinance(),
                fx=fx,
                store=PositionStore(Path(temporary) / "position.json"),
                private_api_enabled=False,
                notifier=RecordingNotifier(),
            )
            service._evaluate_strategy = Mock()

            with self.assertRaisesRegex(FxUnavailable, "sources unavailable"):
                service.run_cycle()

            failed = service.get_state()
            self.assertIn("fx", failed["status"]["errors"])
            self.assertFalse(failed["status"]["connected"])
            service._evaluate_strategy.assert_not_called()

            fx.available = True
            service.run_cycle()

            recovered = service.get_state()
            self.assertNotIn("fx", recovered["status"]["errors"])
            self.assertTrue(recovered["status"]["connected"])
            service._evaluate_strategy.assert_called_once()

    def test_refresh_updates_signal_without_orders_and_run_cycle_can_execute(self) -> None:
        config = default_config()
        config = replace(
            config,
            trading=replace(
                config.trading,
                entry_kimp_below_pct=1.0,
                auto_trade=True,
            ),
        )
        with tempfile.TemporaryDirectory() as temporary:
            service = TradingService(
                config,
                bithumb=AccountBithumb(),
                binance=AccountBinance(),
                fx=AccountFx(),
                store=PositionStore(Path(temporary) / "position.json"),
                private_api_enabled=False,
            )

            service.refresh_once()
            refreshed = service.get_state()
            self.assertEqual(refreshed["status"]["last_action"], "open")
            self.assertFalse(refreshed["position"]["is_open"])

            service.run_cycle()
            executed = service.get_state()
            self.assertEqual(executed["status"]["last_action"], "open")
            self.assertTrue(executed["position"]["is_open"])

    def test_automatic_stop_loss_preserves_the_stop_loss_action(self) -> None:
        config = default_config()
        config = replace(
            config,
            trading=replace(
                config.trading,
                auto_trade=True,
                entry_kimp_below_pct=1.0,
                stop_loss_kimp_below_pct=0.5,
            ),
        )
        with tempfile.TemporaryDirectory() as temporary:
            store = PositionStore(Path(temporary) / "position.json")
            position = PositionState(symbol="XRP")
            position.open(
                size=4.9,
                bithumb_price=705,
                binance_price=0.501,
                usd_krw=1400,
                source="simulation",
                managed=True,
            )
            service = TradingService(
                config,
                bithumb=AccountBithumb(),
                binance=AccountBinance(),
                fx=AccountFx(),
                store=store,
                private_api_enabled=False,
            )
            service._position = position

            service.run_cycle()
            state = service.get_state()
            logs = service.get_trade_logs()

        self.assertEqual(state["status"]["last_action"], "stop_loss")
        self.assertFalse(state["position"]["is_open"])
        self.assertEqual(logs[0]["close_reason"], "stop_loss")

    def test_backup_fx_rate_pauses_automatic_entry_until_a_live_rate_returns(self) -> None:
        config = default_config()
        config = replace(
            config,
            trading=replace(config.trading, auto_trade=True, entry_kimp_below_pct=1.0),
        )
        fx = AccountFx()
        fx.is_fallback = True
        notifier = RecordingNotifier()
        with tempfile.TemporaryDirectory() as temporary:
            service = TradingService(
                config,
                bithumb=AccountBithumb(),
                binance=AccountBinance(),
                fx=fx,
                store=PositionStore(Path(temporary) / "position.json"),
                private_api_enabled=False,
                notifier=notifier,
            )

            service.run_cycle()
            service.run_cycle()
            paused = service.get_state()
            self.assertFalse(paused["position"]["is_open"])
            self.assertIn("backup", paused["status"]["errors"]["fx_guard"])
            self.assertEqual(sum("fx_guard" in message for message in notifier.messages), 1)

            fx.is_fallback = False
            service.run_cycle()
            resumed = service.get_state()
            self.assertTrue(resumed["position"]["is_open"])
            self.assertNotIn("fx_guard", resumed["status"]["errors"])

    def test_backup_fx_rate_pauses_automatic_exits_but_not_manual_close(self) -> None:
        for thresholds in (
            {"exit_kimp_above_pct": 0.1, "entry_kimp_below_pct": 0.0},
            {"stop_loss_kimp_below_pct": 0.9, "entry_kimp_below_pct": 1.0},
        ):
            with self.subTest(thresholds), tempfile.TemporaryDirectory() as temporary:
                service = simulated_managed_service(Path(temporary) / "position.json")
                service.settings = replace(service.settings, **thresholds)
                service.fx.is_fallback = True
                service.set_automation(True)

                service.run_cycle()
                state = service.get_state()
                self.assertIn(state["status"]["last_action"], {"close", "stop_loss"})
                self.assertTrue(state["position"]["is_open"])

                service.close_managed_position()
                self.assertFalse(service.get_state()["position"]["is_open"])

    def test_refresh_replaces_a_stale_strategy_signal(self) -> None:
        config = default_config()
        config = replace(
            config,
            trading=replace(config.trading, entry_kimp_below_pct=1.0),
        )
        bithumb = AccountBithumb()
        with tempfile.TemporaryDirectory() as temporary:
            service = TradingService(
                config,
                bithumb=bithumb,
                binance=AccountBinance(),
                fx=AccountFx(),
                store=PositionStore(Path(temporary) / "position.json"),
                private_api_enabled=False,
            )
            service.refresh_once()
            self.assertEqual(service.get_state()["status"]["last_action"], "open")

            def fetch_high_quote(symbol: str) -> Quote:
                return Quote(bid=799, ask=800, last=799.5)

            bithumb.fetch_quote = fetch_high_quote
            service.refresh_once()
            self.assertEqual(service.get_state()["status"]["last_action"], "hold")

    def test_live_automation_and_regular_orders_require_session_arm(self) -> None:
        config = default_config()
        config = replace(config, trading=replace(config.trading, live_trading=True))
        with tempfile.TemporaryDirectory() as temporary:
            service = TradingService(
                config,
                store=PositionStore(Path(temporary) / "position.json"),
                private_api_enabled=False,
            )
            service._market = MarketSnapshot.now(
                "XRP",
                Quote(bid=0.5, ask=0.501, last=0.5005),
                Quote(bid=704, ask=705, last=704.5),
                Quote(bid=1400, ask=1400, last=1400),
            )

            with self.assertRaisesRegex(ServiceError, "Arm the live session"):
                service.set_automation(True)
            with self.assertRaisesRegex(ServiceError, "Live session is not armed"):
                service.open_managed_position()

            position = PositionState(symbol="XRP")
            position.open(
                size=4.9,
                bithumb_price=705,
                binance_price=0.501,
                usd_krw=1400,
                source="managed",
                managed=True,
            )
            service._position = position
            with self.assertRaisesRegex(ServiceError, "Live session is not armed"):
                service.close_managed_position()

    def test_liquidation_warning_is_sent_only_when_entering_the_risk_zone(self) -> None:
        notifier = RecordingNotifier()
        with tempfile.TemporaryDirectory() as temporary:
            service = TradingService(
                default_config(),
                bithumb=AccountBithumb(),
                binance=LiquidationWarningBinance(),
                fx=AccountFx(),
                store=PositionStore(Path(temporary) / "position.json"),
                private_api_enabled=True,
                notifier=notifier,
            )

            service.refresh_once()
            service.refresh_once()
            state = service.get_state()

        warnings = [message for message in notifier.messages if "Binance 청산 위험 경고" in message]
        self.assertEqual(len(warnings), 1)
        self.assertIn("청산가 거리", warnings[0])
        self.assertIn("증거금률", warnings[0])
        self.assertIn("유지증거금", warnings[0])
        self.assertIn("숏 ROE", warnings[0])
        self.assertEqual(state["risk"]["binance_liquidation"]["level"], "warning")

    def test_critical_liquidation_risk_force_closes_unarmed_managed_position(
        self,
    ) -> None:
        config = default_config()
        config = replace(config, trading=replace(config.trading, live_trading=True))
        notifier = RecordingNotifier()
        with tempfile.TemporaryDirectory() as temporary:
            store = PositionStore(Path(temporary) / "position.json")
            position = PositionState(symbol="XRP")
            position.open(
                size=4.9,
                bithumb_price=705,
                binance_price=0.5,
                usd_krw=1400,
                leverage=2,
                source="managed",
                managed=True,
            )
            store.save(position)
            service = TradingService(
                config,
                bithumb=AccountBithumb(),
                binance=CriticalLiquidationBinance(),
                fx=AccountFx(),
                store=store,
                private_api_enabled=True,
                notifier=notifier,
            )
            service.executor = LiveCloseExecutor()
            # The FX guard must never hold back an emergency close.
            service.fx.is_fallback = True
            self.assertFalse(service.get_state()["status"]["session_armed"])

            service.refresh_once()
            observed = service.get_state()
            self.assertTrue(observed["position"]["is_open"])
            self.assertEqual(service.get_trade_logs(), [])

            service.run_cycle()
            state = service.get_state()
            logs = service.get_trade_logs()

        self.assertFalse(state["position"]["is_open"])
        self.assertFalse(state["status"]["session_armed"])
        self.assertFalse(state["status"]["automation_enabled"])
        self.assertEqual(logs[0]["close_reason"], "liquidation_risk")
        message = next(
            message for message in notifier.messages if "Binance 청산 위험 강제청산" in message
        )
        self.assertIn("강제청산 발동 지표", message)
        self.assertIn("-86.00%", message)

    def test_global_live_order_switch_prevents_emergency_order(self) -> None:
        notifier = RecordingNotifier()
        with tempfile.TemporaryDirectory() as temporary:
            store = PositionStore(Path(temporary) / "position.json")
            position = PositionState(symbol="XRP")
            position.open(
                size=4.9,
                bithumb_price=705,
                binance_price=0.5,
                usd_krw=1400,
                leverage=2,
                source="managed",
                managed=True,
            )
            store.save(position)
            service = TradingService(
                default_config(),
                bithumb=AccountBithumb(),
                binance=CriticalLiquidationBinance(),
                fx=AccountFx(),
                store=store,
                private_api_enabled=True,
                notifier=notifier,
            )
            service.executor = LiveCloseExecutor()

            service.refresh_once()
            state = service.get_state()

        self.assertTrue(state["position"]["is_open"])
        message = next(
            message
            for message in notifier.messages
            if "Binance 청산 위험 · 강제청산 기준" in message
        )
        self.assertIn("라이브 주문이 비활성화", message)

    def test_automation_changes_send_notifications(self) -> None:
        notifier = RecordingNotifier()
        with tempfile.TemporaryDirectory() as temporary:
            service = simulated_managed_service(
                Path(temporary) / "position.json", notifier=notifier
            )

            service.set_automation(True)
            service.set_automation(True)
            service.set_automation(False)

        self.assertEqual(sum("자동매매 · ON" in message for message in notifier.messages), 1)
        self.assertEqual(sum("자동매매 · OFF" in message for message in notifier.messages), 1)

    def test_hourly_status_is_sent_once_per_interval(self) -> None:
        notifier = RecordingNotifier()
        with tempfile.TemporaryDirectory() as temporary:
            service = TradingService(
                default_config(),
                bithumb=AccountBithumb(),
                binance=AccountBinance(),
                fx=AccountFx(),
                store=PositionStore(Path(temporary) / "position.json"),
                private_api_enabled=False,
                notifier=notifier,
            )
            service.set_automation(True)
            service._last_hourly_notification_at = time.monotonic() - 3601

            service.refresh_once()
            service.refresh_once()

        hourly = [message for message in notifier.messages if "1시간 리포트" in message]
        self.assertEqual(len(hourly), 1)
        self.assertIn("김치 프리미엄", hourly[0])
        self.assertIn("진입 김프", hourly[0])
        self.assertIn("청산 김프", hourly[0])

    def test_close_notification_contains_trade_and_pnl_details(self) -> None:
        notifier = RecordingNotifier()
        with tempfile.TemporaryDirectory() as temporary:
            service = simulated_managed_service(
                Path(temporary) / "position.json", notifier=notifier
            )

            service.close_managed_position(reason="close")

        message = next(message for message in notifier.messages if "hedge 청산" in message)
        self.assertIn("진입 → 청산 김프", message)
        self.assertIn("Bithumb 매도 체결가", message)
        self.assertIn("Binance 숏 청산가", message)
        self.assertIn("예상 순손익", message)

    def test_close_persists_trade_log_with_prices_kimp_fx_and_return(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            service = simulated_managed_service(Path(temporary) / "position.json")

            service.close_managed_position(reason="close")
            logs = service.get_trade_logs()

        self.assertEqual(len(logs), 1)
        log = logs[0]
        self.assertEqual(log["symbol"], "XRP")
        self.assertEqual(log["mode"], "simulation")
        self.assertEqual(log["close_reason"], "close")
        self.assertEqual(log["entry_bithumb_krw"], 705)
        self.assertEqual(log["exit_bithumb_krw"], 704)
        self.assertEqual(log["entry_binance_usdt"], 0.501)
        self.assertEqual(log["exit_binance_usdt"], 0.501)
        self.assertEqual(log["entry_usd_krw"], 1400)
        self.assertEqual(log["exit_usd_krw"], 1400)
        self.assertAlmostEqual(
            log["entry_kimp_pct"],
            (705 / (0.501 * 1400) - 1) * 100,
        )
        self.assertAlmostEqual(
            log["exit_kimp_pct"],
            (704 / (0.501 * 1400) - 1) * 100,
        )
        self.assertAlmostEqual(
            log["return_pct"],
            log["net_pnl_krw"] / log["capital_krw"] * 100,
        )
        self.assertFalse(service.get_state()["position"]["is_open"])

    def test_asymmetric_close_persists_actual_leg_residuals_when_account_lookup_fails(
        self,
    ) -> None:
        config = default_config()
        config = replace(config, trading=replace(config.trading, live_trading=True))
        notifier = RecordingNotifier()
        with tempfile.TemporaryDirectory() as temporary:
            store = PositionStore(Path(temporary) / "position.json")
            service = TradingService(
                config,
                bithumb=FailingAccountBithumb(),
                binance=AccountBinance(),
                fx=AccountFx(),
                store=store,
                private_api_enabled=False,
                notifier=notifier,
            )
            service._market = MarketSnapshot.now(
                "XRP",
                Quote(bid=0.5, ask=0.501, last=0.5005),
                Quote(bid=704, ask=705, last=704.5),
                Quote(bid=1400, ask=1400, last=1400),
            )
            position = PositionState(symbol="XRP")
            position.open(
                size=10,
                bithumb_price=705,
                binance_price=0.501,
                usd_krw=1400,
                source="managed",
                managed=True,
            )
            service._position = position
            service._futures_account = AccountBinance().fetch_account("XRP")
            service.executor = AsymmetricCloseExecutor()
            service.arm_session("ARM 10000 KRW")
            service.set_automation(True)

            service.close_managed_position(reason="close")
            state = service.get_state()
            persisted = store.load()

        self.assertEqual(state["position"]["size"], 6)
        self.assertEqual(state["position"]["spot_size"], 6)
        self.assertEqual(state["position"]["short_size"], 0)
        self.assertFalse(state["position"]["hedge_verified"])
        self.assertIsNone(state["pnl"])
        self.assertFalse(state["status"]["automation_enabled"])
        self.assertIn("balance_snapshot", state["status"]["errors"])
        self.assertIn("position_sync", state["status"]["errors"])
        self.assertIsNotNone(persisted)
        self.assertEqual(persisted.spot_size, 6)
        self.assertEqual(persisted.short_size, 0)
        message = next(message for message in notifier.messages if "hedge 청산" in message)
        self.assertIn("Bithumb 현물 잔여", message)
        self.assertIn("6 XRP", message)
        self.assertIn("Binance 숏 잔여", message)
        self.assertIn("0 XRP", message)

    def test_live_close_uses_constant_fx_balance_delta_for_profit_and_roe(self) -> None:
        config = default_config()
        config = replace(config, trading=replace(config.trading, live_trading=True))
        with tempfile.TemporaryDirectory() as temporary:
            service = TradingService(
                config,
                bithumb=ClosingBalanceBithumb(),
                binance=ClosingBalanceBinance(),
                fx=AccountFx(),
                store=PositionStore(Path(temporary) / "position.json"),
                private_api_enabled=False,
            )
            service._market = MarketSnapshot.now(
                "XRP",
                Quote(bid=0.5, ask=0.501, last=0.5005),
                Quote(bid=704, ask=705, last=704.5),
                Quote(bid=1400, ask=1400, last=1400),
            )
            position = PositionState(symbol="XRP")
            position.open(
                size=4.9,
                bithumb_price=705,
                binance_price=0.501,
                usd_krw=1400,
                leverage=2,
                source="managed",
                managed=True,
            )
            position.set_balance_baseline(
                AccountEquitySnapshot(
                    timestamp="2026-07-21T00:00:00+00:00",
                    bithumb_equity_krw=100_000_000,
                    binance_equity_usdt=10_000,
                    usd_krw=1400,
                    total_equity_krw=114_000_000,
                )
            )
            service._position = position
            service._futures_account = AccountBinance().fetch_account("XRP")
            service.executor = LiveCloseExecutor()
            service.arm_session("ARM 10000 KRW")

            service.close_managed_position(reason="close")
            log = service.get_trade_logs()[0]
            service.config = replace(
                service.config,
                performance=replace(
                    service.config.performance,
                    test_mode=True,
                    initial_capital_krw=20_000,
                ),
            )
            test_mode_log = service.get_trade_logs()[0]
            service.benchmark = Mock()
            test_mode_performance = service.get_performance()

        self.assertEqual(log["pnl_source"], "constant_fx_balance")
        self.assertEqual(log["balance_before_total_krw"], 114_000_000)
        self.assertEqual(log["balance_after_total_krw"], 114_570_000)
        self.assertEqual(log["actual_pnl_krw"], 570_000)
        self.assertEqual(log["actual_fx_pnl_krw"], 0)
        self.assertEqual(log["account_pnl_krw"], 570_000)
        self.assertAlmostEqual(
            log["roe_pct"],
            log["actual_pnl_krw"] / log["deployed_capital_krw"] * 100,
        )
        self.assertEqual(test_mode_log["roe_mode"], "deployed_capital")
        self.assertEqual(
            test_mode_log["roe_capital_krw"],
            test_mode_log["deployed_capital_krw"],
        )
        self.assertAlmostEqual(
            test_mode_log["roe_pct"],
            test_mode_log["actual_pnl_krw"] / test_mode_log["deployed_capital_krw"] * 100,
        )
        self.assertEqual(test_mode_performance["summary"]["actual_trade_count"], 0)
        self.assertEqual(test_mode_performance["summary"]["excluded_trade_count"], 1)
        service.benchmark.fetch_closes.assert_not_called()

    def test_repeated_identical_error_sends_one_notification(self) -> None:
        notifier = RecordingNotifier()
        with tempfile.TemporaryDirectory() as temporary:
            service = TradingService(
                default_config(),
                bithumb=AccountBithumb(),
                binance=FailingBinance(),
                fx=AccountFx(),
                store=PositionStore(Path(temporary) / "position.json"),
                private_api_enabled=False,
                notifier=notifier,
            )

            with self.assertRaisesRegex(RuntimeError, "quote feed unavailable"):
                service.refresh_once()
            with self.assertRaisesRegex(RuntimeError, "quote feed unavailable"):
                service.refresh_once()

        errors = [message for message in notifier.messages if "KIMP bot 오류" in message]
        self.assertEqual(len(errors), 1)
        self.assertIn("binance_market", errors[0])
        self.assertIn("quote feed unavailable", errors[0])

    def test_error_notification_escapes_dynamic_html(self) -> None:
        notifier = RecordingNotifier()
        with tempfile.TemporaryDirectory() as temporary:
            service = TradingService(
                default_config(),
                store=PositionStore(Path(temporary) / "position.json"),
                private_api_enabled=False,
                notifier=notifier,
            )

            service._record_error("market<feed>", RuntimeError("bad <payload> & retry"))

        message = notifier.messages[-1]
        self.assertIn("market&lt;feed&gt;", message)
        self.assertIn("bad &lt;payload&gt; &amp; retry", message)
        self.assertNotIn("bad <payload>", message)

    def test_notification_failure_does_not_change_successful_trade_result(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            service = simulated_managed_service(Path(temporary) / "position.json")
            service.notifier = FailingNotifier()

            service.close_managed_position(reason="close")

        state = service.get_state()
        self.assertFalse(state["position"]["is_open"])
        self.assertIn("telegram", state["status"]["errors"])

    def test_manual_close_disables_automation(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            service = simulated_managed_service(Path(temporary) / "position.json")
            service.set_automation(True)

            service.close_managed_position()

            self.assertFalse(service.get_state()["status"]["automation_enabled"])

    def test_strategy_close_keeps_automation_enabled(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            service = simulated_managed_service(Path(temporary) / "position.json")
            service.set_automation(True)

            service.close_managed_position(reason="close")

            self.assertTrue(service.get_state()["status"]["automation_enabled"])

    def test_symmetric_partial_close_keeps_hedge_verified_and_automation_enabled(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            service = simulated_managed_service(Path(temporary) / "position.json")
            service.executor.close_hedged_position = Mock(
                return_value=CloseExecution(
                    live=False,
                    closed_size=2,
                    spot_closed_size=2,
                    short_closed_size=2,
                    spot_residual_size=2.9,
                    short_residual_size=2.9,
                    bithumb_fill_price=704,
                    binance_fill_price=0.501,
                    message="Simulated hedge closed: 2 XRP",
                )
            )
            service.set_automation(True)

            service.close_managed_position(reason="close")
            state = service.get_state()

        self.assertEqual(state["position"]["size"], 2.9)
        self.assertEqual(state["position"]["spot_size"], 2.9)
        self.assertEqual(state["position"]["short_size"], 2.9)
        self.assertTrue(state["position"]["hedge_verified"])
        self.assertTrue(state["status"]["automation_enabled"])
        self.assertIsNotNone(state["pnl"])

    def test_post_close_accounts_cap_stale_reported_residuals(self) -> None:
        config = default_config()
        config = replace(config, trading=replace(config.trading, live_trading=True))
        with tempfile.TemporaryDirectory() as temporary:
            store = PositionStore(Path(temporary) / "position.json")
            service = TradingService(
                config,
                bithumb=ClosingBalanceBithumb(),
                binance=ClosingBalanceBinance(),
                fx=AccountFx(),
                store=store,
                private_api_enabled=False,
            )
            service._market = MarketSnapshot.now(
                "XRP",
                Quote(bid=0.5, ask=0.501, last=0.5005),
                Quote(bid=704, ask=705, last=704.5),
                Quote(bid=1400, ask=1400, last=1400),
            )
            position = PositionState(symbol="XRP")
            position.open(
                size=10,
                bithumb_price=705,
                binance_price=0.501,
                usd_krw=1400,
                source="managed",
                managed=True,
            )
            service._position = position
            service._futures_account = AccountBinance().fetch_account("XRP")
            service.executor = Mock()
            service.executor.close_hedged_position.return_value = CloseExecution(
                live=True,
                closed_size=5,
                spot_closed_size=5,
                short_closed_size=5,
                spot_residual_size=5,
                short_residual_size=5,
                bithumb_fill_price=704,
                binance_fill_price=0.501,
                message="Live hedge closed: 5 XRP",
            )
            service.arm_session("ARM 10000 KRW")

            service.close_managed_position(reason="close")
            state = service.get_state()

        self.assertFalse(state["position"]["is_open"])
        self.assertIsNone(store.load())

    def test_estimated_fill_price_is_saved_as_a_managed_position(self) -> None:
        config = default_config()
        config = replace(config, trading=replace(config.trading, live_trading=True))
        notifier = RecordingNotifier()
        with tempfile.TemporaryDirectory() as temporary:
            store = PositionStore(Path(temporary) / "position.json")
            service = TradingService(
                config,
                bithumb=AccountBithumb(),
                binance=AccountBinance(),
                fx=AccountFx(),
                store=store,
                private_api_enabled=False,
                notifier=notifier,
            )
            service._market = MarketSnapshot.now(
                "XRP",
                Quote(bid=0.5, ask=0.501, last=0.5005),
                Quote(bid=704, ask=705, last=704.5),
                Quote(bid=1400, ask=1400, last=1400),
            )
            service._spot_account = SpotAccount(krw_free=100_000, krw_total=100_000)
            service._futures_account = FuturesAccount(usdt_free=100, usdt_total=100)
            service.executor = EstimatedOpenExecutor()
            service.arm_session("ARM 10000 KRW")

            service.open_managed_position()

            state = service.get_state()
            self.assertEqual(state["position"]["source"], "managed")
            self.assertTrue(state["position"]["managed"])
            self.assertTrue(state["position"]["entry_estimated"])
            self.assertIsNotNone(state["position"]["balance_baseline_at"])
            self.assertEqual(state["position"]["balance_baseline_total_krw"], 268_080)
            self.assertIsNotNone(store.load())
            message = next(message for message in notifier.messages if "KIMP hedge 체결" in message)
            self.assertIn("진입 김프", message)
            self.assertIn("Bithumb · Spot BUY", message)
            self.assertIn("Binance · Futures SHORT", message)
            self.assertEqual(message.count("체결가"), 2)
            self.assertIn("예상 투입자본", message)

    def test_cap_can_be_updated_and_change_disarms_live_session(self) -> None:
        config = default_config()
        config = replace(config, trading=replace(config.trading, live_trading=True))
        with tempfile.TemporaryDirectory() as temporary:
            service = TradingService(
                config,
                bithumb=AccountBithumb(),
                binance=AccountBinance(),
                fx=AccountFx(),
                store=PositionStore(Path(temporary) / "position.json"),
                private_api_enabled=False,
            )
            service.arm_session("ARM 10000 KRW")
            service.update_settings({"max_experiment_krw": 12_000, "order_amount_krw": 11_000})

            state = service.get_state()
            self.assertEqual(state["risk"]["max_experiment_krw"], 12_000)
            self.assertEqual(state["settings"]["order_amount_krw"], 11_000)
            self.assertEqual(state["risk"]["arm_phrase"], "ARM 12000 KRW")
            self.assertFalse(state["status"]["session_armed"])

    def test_maximum_arm_sets_balance_backed_cap_and_persists_it(self) -> None:
        config = default_config()
        config = replace(config, trading=replace(config.trading, live_trading=True))
        with tempfile.TemporaryDirectory() as temporary:
            config_path = Path(temporary) / "settings.yaml"
            config_path.write_text(
                """trading:
  order_amount_krw: 9000
  live_trading: true
risk:
  max_experiment_krw: 10000
""",
                encoding="utf-8",
            )
            service = TradingService(
                config,
                bithumb=AccountBithumb(),
                binance=AccountBinance(),
                fx=AccountFx(),
                store=PositionStore(Path(temporary) / "position.json"),
                config_path=config_path,
                private_api_enabled=False,
            )
            service._market = MarketSnapshot.now(
                "XRP",
                Quote(bid=0.5, ask=0.501, last=0.5005),
                Quote(bid=704, ask=705, last=704.5),
                Quote(bid=1400, ask=1400, last=1400),
            )
            service._spot_account = SpotAccount(krw_free=100_000, krw_total=100_000)
            service._futures_account = FuturesAccount(usdt_free=100, usdt_total=100)

            service.arm_max_session("ARM MAX")

            state = service.get_state()
            reloaded = load_config(config_path)

        maximum_cap = state["risk"]["max_experiment_krw"]
        maximum_notional = state["risk"]["maximum_hedge_notional_krw"]
        self.assertTrue(state["status"]["session_armed"])
        self.assertGreater(maximum_cap, 10_000)
        self.assertGreater(maximum_cap, maximum_notional)
        self.assertEqual(state["risk"]["maximum_cap_limiting_venue"], "bithumb")
        self.assertEqual(state["settings"]["order_amount_krw"], maximum_cap)
        self.assertEqual(reloaded.risk.max_experiment_krw, maximum_cap)
        self.assertEqual(reloaded.trading.order_amount_krw, maximum_cap)
        self.assertEqual(state["risk"]["arm_phrase"], f"ARM {maximum_cap:.0f} KRW")

    def test_maximum_arm_reduces_entry_budget_when_market_allocation_changes(self) -> None:
        config = default_config()
        config = replace(config, trading=replace(config.trading, live_trading=True))
        with tempfile.TemporaryDirectory() as temporary:
            service = TradingService(
                config,
                bithumb=TightBalanceBithumb(),
                binance=FlatBalanceBinance(),
                fx=AccountFx(),
                store=PositionStore(Path(temporary) / "position.json"),
                private_api_enabled=False,
            )
            executor = AdaptiveMaxExecutor()
            service.executor = executor
            service._market = MarketSnapshot.now(
                "XRP",
                Quote(bid=0.5, ask=0.501, last=0.5005),
                Quote(bid=704, ask=705, last=704.5),
                Quote(bid=1400, ask=1400, last=1400),
            )
            service._spot_account = SpotAccount(krw_free=10_000, krw_total=10_000)
            service._futures_account = FuturesAccount(usdt_free=100, usdt_total=100)
            service.arm_max_session("ARM MAX")
            service._market = MarketSnapshot.now(
                "XRP",
                Quote(bid=0.5, ask=0.501, last=0.5005),
                Quote(bid=714, ask=715, last=714.5),
                Quote(bid=1400, ask=1400, last=1400),
            )

            service.open_managed_position()

            state = service.get_state()

        self.assertEqual(executor.open_amounts, [8_000])
        self.assertEqual(state["risk"]["max_experiment_krw"], 12_000)
        self.assertEqual(state["settings"]["order_amount_krw"], 12_000)
        self.assertTrue(state["status"]["maximum_cap_armed"])
        self.assertTrue(state["position"]["is_open"])
        self.assertTrue(
            any("adjusted to current balances" in item["message"] for item in state["activity"])
        )

    def test_maximum_arm_rejects_wrong_phrase_without_changing_cap(self) -> None:
        config = default_config()
        config = replace(config, trading=replace(config.trading, live_trading=True))
        with tempfile.TemporaryDirectory() as temporary:
            service = TradingService(
                config,
                store=PositionStore(Path(temporary) / "position.json"),
                private_api_enabled=False,
            )

            with self.assertRaisesRegex(ServiceError, "ARM MAX"):
                service.arm_max_session("ARM 10000 KRW")

            state = service.get_state()

        self.assertFalse(state["status"]["session_armed"])
        self.assertEqual(state["risk"]["max_experiment_krw"], 10_000)

    def test_maximum_arm_reports_balance_validation_as_service_error(self) -> None:
        config = default_config()
        config = replace(config, trading=replace(config.trading, live_trading=True))
        with tempfile.TemporaryDirectory() as temporary:
            service = TradingService(
                config,
                store=PositionStore(Path(temporary) / "position.json"),
                private_api_enabled=False,
            )
            service._market = MarketSnapshot.now(
                "XRP",
                Quote(bid=0.5, ask=0.501, last=0.5005),
                Quote(bid=704, ask=705, last=704.5),
                Quote(bid=1400, ask=1400, last=1400),
            )
            service._spot_account = SpotAccount(krw_free=10_000, krw_total=10_000)
            service._futures_account = FuturesAccount(usdt_free=100, usdt_total=100)
            service.executor = Mock()
            service.executor.plan_max_open.return_value = OpenOrderPlan(
                requested_krw=30_000,
                max_limit_price_krw=705,
                base_size=20,
                maximum_spot_spend_krw=20_000,
                maximum_futures_margin_krw=9_000,
                maximum_committed_capital_krw=29_000,
                leverage=2,
            )

            with self.assertRaisesRegex(ServiceError, "Bithumb free balance"):
                service.arm_max_session("ARM MAX")

    def test_settings_update_is_persisted_and_reloaded(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            config_path = Path(temporary) / "settings.yaml"
            config_path.write_text(
                """trading:
  order_amount_krw: 9000
  live_trading: true
risk:
  max_experiment_krw: 10000
  require_session_arm: true
exchanges:
  binance:
    market_type: swap
  bithumb:
    market_type: spot
metadata:
  owner: local
""",
                encoding="utf-8",
            )
            initial = load_config(config_path)
            self.assertFalse(hasattr(initial.risk, "require_session_arm"))
            self.assertFalse(hasattr(initial, "binance_market_type"))
            self.assertFalse(hasattr(initial, "bithumb_market_type"))
            service = TradingService(
                initial,
                store=PositionStore(Path(temporary) / "position.json"),
                config_path=config_path,
                private_api_enabled=False,
            )

            service.update_settings({"max_experiment_krw": 12_000, "order_amount_krw": 12_000})
            reloaded = load_config(config_path)
            saved = config_path.read_text(encoding="utf-8")

        self.assertEqual(reloaded.risk.max_experiment_krw, 12_000)
        self.assertEqual(reloaded.trading.order_amount_krw, 12_000)
        self.assertIn("live_trading: true", saved)
        self.assertIn("owner: local", saved)
        self.assertNotIn("require_session_arm", saved)
        self.assertNotIn("market_type", saved)
        self.assertNotIn("TELEGRAM_BOT_TOKEN", saved)

    def test_existing_account_hedge_is_detected_and_observe_only(self) -> None:
        bithumb = AccountBithumb()
        fx = AccountFx()
        with tempfile.TemporaryDirectory() as temporary:
            service = TradingService(
                default_config(),
                bithumb=bithumb,
                binance=AccountBinance(),
                fx=fx,
                store=PositionStore(Path(temporary) / "position.json"),
                private_api_enabled=True,
            )
            service.refresh_once()
            first = service.get_state()
            self.assertEqual(first["position"]["source"], "external")
            self.assertFalse(first["position"]["managed"])
            self.assertTrue(first["position"]["hedge_verified"])
            self.assertEqual(first["position"]["size"], 15)
            entry_fx = first["position"]["entry_usd_krw"]

            fx.rate = 1410
            service.refresh_once()
            second = service.get_state()
            self.assertEqual(second["position"]["entry_usd_krw"], entry_fx)
            self.assertIsNotNone(second["pnl"])

            with self.assertRaises(ServiceError):
                service.open_managed_position()
            with self.assertRaises(ServiceError):
                service.close_managed_position()

    def test_symbol_change_clears_stale_market_snapshot(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            service = TradingService(
                default_config(),
                bithumb=AccountBithumb(),
                binance=AccountBinance(),
                fx=AccountFx(),
                store=PositionStore(Path(temporary) / "position.json"),
                private_api_enabled=False,
            )
            service.refresh_once()
            self.assertIsNotNone(service.get_state()["market"])
            service.update_settings({"symbol": "BTC"})
            self.assertIsNone(service.get_state()["market"])
            with self.assertRaises(ServiceError):
                service.open_managed_position()

    def test_persisted_managed_position_is_blocked_when_exchange_legs_mismatch(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            store = PositionStore(Path(temporary) / "position.json")
            position = PositionState(symbol="XRP")
            position.open(
                size=25,
                bithumb_price=690,
                binance_price=0.49,
                usd_krw=1400,
                source="managed",
                managed=True,
            )
            store.save(position)
            service = TradingService(
                default_config(),
                bithumb=AccountBithumb(),
                binance=AccountBinance(),
                fx=AccountFx(),
                store=store,
                private_api_enabled=True,
            )
            service.refresh_once()
            state = service.get_state()
            self.assertFalse(state["position"]["hedge_verified"])
            self.assertIn("position_sync", state["status"]["errors"])

    def test_persisted_managed_position_rejects_short_outside_usdt_market(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            store = PositionStore(Path(temporary) / "position.json")
            position = PositionState(symbol="XRP")
            position.open(
                size=15,
                bithumb_price=690,
                binance_price=0.49,
                usd_krw=1400,
                source="managed",
                managed=True,
            )
            store.save(position)
            service = TradingService(
                default_config(),
                bithumb=AccountBithumb(),
                binance=OtherQuotePositionBinance(),
                fx=AccountFx(),
                store=store,
                private_api_enabled=True,
            )

            service.refresh_once()
            state = service.get_state()

            self.assertFalse(state["position"]["hedge_verified"])
            self.assertEqual(state["position"]["short_size"], 0)
            self.assertIn("position_sync", state["status"]["errors"])

    def test_emergency_close_rejects_short_outside_usdt_market(self) -> None:
        config = default_config()
        config = replace(config, trading=replace(config.trading, live_trading=True))
        with tempfile.TemporaryDirectory() as temporary:
            service = TradingService(
                config,
                bithumb=AccountBithumb(),
                binance=OtherQuotePositionBinance(),
                fx=AccountFx(),
                store=PositionStore(Path(temporary) / "position.json"),
                private_api_enabled=False,
            )
            service._market = MarketSnapshot.now(
                "XRP",
                Quote(bid=0.5, ask=0.501, last=0.5005),
                Quote(bid=704, ask=705, last=704.5),
                Quote(bid=1400, ask=1400, last=1400),
            )
            position = PositionState(symbol="XRP")
            position.open(
                size=15,
                bithumb_price=690,
                binance_price=0.49,
                usd_krw=1400,
                source="managed",
                managed=True,
            )
            service._position = position
            service._futures_account = OtherQuotePositionBinance().fetch_account("XRP")
            service.executor = Mock()

            with self.assertRaisesRegex(ServiceError, "expected USDT market"):
                service.close_managed_position(reason="liquidation_risk", emergency=True)

            service.executor.close_hedged_position.assert_not_called()

    def test_account_lookup_failure_does_not_report_a_false_position_mismatch(self) -> None:
        config = default_config()
        config = replace(
            config,
            trading=replace(
                config.trading,
                entry_kimp_below_pct=-1,
                exit_kimp_above_pct=0,
            ),
        )
        notifier = RecordingNotifier()
        with tempfile.TemporaryDirectory() as temporary:
            store = PositionStore(Path(temporary) / "position.json")
            position = PositionState(symbol="XRP")
            position.open(
                size=15,
                bithumb_price=690,
                binance_price=0.49,
                usd_krw=1400,
                source="managed",
                managed=True,
            )
            store.save(position)
            service = TradingService(
                config,
                bithumb=FailingAccountBithumb(),
                binance=AccountBinance(),
                fx=AccountFx(),
                store=store,
                private_api_enabled=True,
                notifier=notifier,
            )

            service.run_cycle()
            state = service.get_state()

        self.assertTrue(state["position"]["hedge_verified"])
        self.assertEqual(state["status"]["last_action"], "hold")
        self.assertIn("bithumb_account", state["status"]["errors"])
        self.assertNotIn("position_sync", state["status"]["errors"])
        error_messages = [message for message in notifier.messages if "KIMP bot 오류" in message]
        self.assertEqual(len(error_messages), 1)
        self.assertIn("bithumb_account", error_messages[0])

    def test_account_reconciliation_is_skipped_while_a_trade_is_in_progress(self) -> None:
        notifier = RecordingNotifier()
        with tempfile.TemporaryDirectory() as temporary:
            service = TradingService(
                default_config(),
                bithumb=AccountBithumb(),
                binance=AccountBinance(),
                fx=AccountFx(),
                store=PositionStore(Path(temporary) / "position.json"),
                private_api_enabled=True,
                notifier=notifier,
            )
            service._trade_in_progress = True

            service.refresh_once()
            state = service.get_state()

        self.assertFalse(state["position"]["is_open"])
        self.assertEqual(state["status"]["last_action"], "hold")
        self.assertFalse(any("외부 포지션 감지" in message for message in notifier.messages))

    def test_second_service_cannot_poll_the_same_position_store(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            store_path = Path(temporary) / "position.json"
            first = TradingService(
                default_config(),
                store=PositionStore(store_path),
                private_api_enabled=False,
            )
            second = TradingService(
                default_config(),
                store=PositionStore(store_path),
                private_api_enabled=False,
            )
            first._acquire_instance_lock()
            try:
                with self.assertRaisesRegex(ServiceError, "Another KIMP bot instance"):
                    second.refresh_once()
            finally:
                first._release_instance_lock()

    def test_exchange_signatures_are_redacted_from_errors(self) -> None:
        message = TradingService._safe_error(
            RuntimeError("request?timestamp=1&signature=secret-signature&recvWindow=10000")
        )
        self.assertNotIn("secret-signature", message)
        self.assertIn("signature=<redacted>", message)
