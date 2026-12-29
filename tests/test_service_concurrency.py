from __future__ import annotations

from dataclasses import replace
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from kimp_bot.config import default_config
from kimp_bot.execution import CloseExecution, ExecutionError, OpenExecution
from kimp_bot.risk import OpenOrderPlan
from kimp_bot.service import ServiceError, TradingService
from kimp_bot.state import PositionState, PositionStore
from tests.test_service import (
    AccountBinance,
    AccountBithumb,
    AccountFx,
    CriticalLiquidationBinance,
    FailingAccountBithumb,
    LiquidationWarningBinance,
    RecordingNotifier,
)


class BlockingOpenExecutor:
    live_trading = False

    def __init__(self) -> None:
        self.entered = threading.Event()
        self.release = threading.Event()
        self.calls = 0
        self.plan = OpenOrderPlan(
            requested_krw=9_000,
            max_limit_price_krw=705,
            base_size=8.5,
            maximum_spot_spend_krw=5_992.5,
            maximum_futures_margin_krw=2_992.5,
            maximum_committed_capital_krw=8_985,
            leverage=2,
        )

    def plan_open(self, snapshot, settings, capital_cap_krw) -> OpenOrderPlan:
        return self.plan

    def open_hedged_position(self, snapshot, settings, capital_cap_krw) -> OpenExecution:
        self.calls += 1
        self.entered.set()
        if not self.release.wait(2):
            raise TimeoutError("test did not release blocked open")
        return OpenExecution(
            live=False,
            plan=self.plan,
            matched_size=self.plan.base_size,
            bithumb_fill_price=snapshot.bithumb.ask,
            binance_fill_price=snapshot.binance.ask,
            spot_order_id="simulated",
            futures_order_id="simulated",
            message="Simulated hedge opened",
        )


class BlockingCloseExecutor:
    live_trading = True

    def __init__(self) -> None:
        self.entered = threading.Event()
        self.release = threading.Event()
        self.calls = 0

    def close_hedged_position(self, snapshot, size) -> CloseExecution:
        self.calls += 1
        self.entered.set()
        if not self.release.wait(2):
            raise TimeoutError("test did not release blocked close")
        return CloseExecution(
            live=True,
            closed_size=size,
            spot_closed_size=size,
            short_closed_size=size,
            spot_residual_size=0,
            short_residual_size=0,
            bithumb_fill_price=snapshot.bithumb.bid,
            binance_fill_price=snapshot.binance.ask,
            message="Live emergency hedge closed",
        )


class BlockingNotifier(RecordingNotifier):
    def __init__(self) -> None:
        super().__init__()
        self.entered = threading.Event()
        self.release = threading.Event()

    def send(self, message: str) -> None:
        if "KIMP hedge 체결" in message:
            self.entered.set()
            if not self.release.wait(2):
                raise TimeoutError("test did not release blocked notification")
        super().send(message)


class BlockingFirstNotifier(RecordingNotifier):
    def __init__(self) -> None:
        super().__init__()
        self.entered = threading.Event()
        self.release = threading.Event()

    def send(self, message: str) -> None:
        self.entered.set()
        if not self.release.wait(2):
            raise TimeoutError("test did not release blocked notification")
        super().send(message)


class BlockingAccountBithumb(AccountBithumb):
    def __init__(self) -> None:
        super().__init__()
        self.entered = threading.Event()
        self.release = threading.Event()

    def fetch_account(self, symbol: str):
        self.entered.set()
        if not self.release.wait(2):
            raise TimeoutError("test did not release blocked account fetch")
        return super().fetch_account(symbol)


class BlockingQuoteBinance(AccountBinance):
    def __init__(self) -> None:
        self.entered = threading.Event()
        self.release = threading.Event()

    def fetch_quote(self, symbol: str):
        self.entered.set()
        if not self.release.wait(2):
            raise TimeoutError("test did not release blocked quote fetch")
        return super().fetch_quote(symbol)


class BlockingPositionStore(PositionStore):
    def __init__(self, path: Path) -> None:
        super().__init__(path)
        self.entered = threading.Event()
        self.release = threading.Event()

    def save(self, position: PositionState) -> None:
        self.entered.set()
        if not self.release.wait(2):
            raise TimeoutError("test did not release blocked persistence")
        super().save(position)


class FailingPositionStore(PositionStore):
    def save(self, position: PositionState) -> None:
        raise OSError("position disk unavailable")


class ShortEmergencyCloseExecutor:
    live_trading = True

    def close_hedged_position(self, snapshot, size) -> CloseExecution:
        return CloseExecution(
            live=True,
            closed_size=size,
            spot_closed_size=size,
            short_closed_size=size,
            spot_residual_size=0,
            short_residual_size=0,
            bithumb_fill_price=snapshot.bithumb.bid,
            binance_fill_price=snapshot.binance.ask,
            message="Live emergency hedge partially closed",
        )


class FailingCloseExecutor:
    live_trading = False

    def close_hedged_position(self, snapshot, size):
        raise RuntimeError("close unavailable")


def automatic_open_service(
    store: PositionStore,
    *,
    notifier: RecordingNotifier | None = None,
) -> TradingService:
    config = default_config()
    config = replace(
        config,
        trading=replace(
            config.trading,
            auto_trade=True,
            entry_kimp_below_pct=1.0,
        ),
    )
    return TradingService(
        config,
        bithumb=AccountBithumb(),
        binance=AccountBinance(),
        fx=AccountFx(),
        store=store,
        private_api_enabled=False,
        notifier=notifier,
    )


class ServiceConcurrencyTests(unittest.TestCase):
    def setUp(self) -> None:
        # Automatic trades pause on weekends, so keep these tests independent of the day.
        weekday = patch("kimp_bot.core.fx_market_closed", return_value=False)
        weekday.start()
        self.addCleanup(weekday.stop)

    def test_account_fetch_does_not_block_state(self) -> None:
        bithumb = BlockingAccountBithumb()
        with tempfile.TemporaryDirectory() as temporary:
            service = TradingService(
                default_config(),
                bithumb=bithumb,
                binance=AccountBinance(),
                fx=AccountFx(),
                store=PositionStore(Path(temporary) / "position.json"),
                private_api_enabled=True,
                notifier=RecordingNotifier(),
            )
            errors: list[BaseException] = []
            cycle = threading.Thread(
                target=lambda: self._capture_errors(service.refresh_once, errors),
                daemon=True,
            )
            cycle.start()
            self.assertTrue(bithumb.entered.wait(1))
            try:
                state = self._state_without_waiting_for_external_io(service)
                self.assertEqual(state["market"]["symbol"], "XRP")
            finally:
                bithumb.release.set()
                cycle.join(2)
            self.assertFalse(cycle.is_alive())
            self.assertEqual(errors, [])

    def test_automatic_order_does_not_block_state_or_allow_a_second_trade(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            service = automatic_open_service(PositionStore(Path(temporary) / "position.json"))
            executor = BlockingOpenExecutor()
            service.executor = executor
            errors: list[BaseException] = []
            cycle = threading.Thread(
                target=lambda: self._capture_errors(service.run_cycle, errors),
                daemon=True,
            )
            cycle.start()
            self.assertTrue(executor.entered.wait(1))
            try:
                state = self._state_without_waiting_for_external_io(service)
                self.assertTrue(state["status"]["trade_in_progress"])
                with self.assertRaisesRegex(
                    ServiceError,
                    "Another trade is already in progress",
                ):
                    service.open_managed_position()
                with self.assertRaisesRegex(
                    ServiceError,
                    "Settings cannot be changed while a trade is in progress",
                ):
                    service.update_settings({"order_amount_krw": 8_000})
            finally:
                executor.release.set()
                cycle.join(2)
            self.assertFalse(cycle.is_alive())
            self.assertEqual(errors, [])
            self.assertEqual(executor.calls, 1)
            self.assertTrue(service.get_state()["position"]["is_open"])

    def test_automatic_notification_does_not_block_state(self) -> None:
        notifier = BlockingNotifier()
        with tempfile.TemporaryDirectory() as temporary:
            service = automatic_open_service(
                PositionStore(Path(temporary) / "position.json"),
                notifier=notifier,
            )
            errors: list[BaseException] = []
            cycle = threading.Thread(
                target=lambda: self._capture_errors(service.run_cycle, errors),
                daemon=True,
            )
            cycle.start()
            self.assertTrue(notifier.entered.wait(1))
            try:
                state = self._state_without_waiting_for_external_io(service)
                self.assertTrue(state["position"]["is_open"])
                self.assertFalse(state["status"]["trade_in_progress"])
            finally:
                notifier.release.set()
                cycle.join(2)
            self.assertFalse(cycle.is_alive())
            self.assertEqual(errors, [])

    def test_position_persistence_does_not_block_state(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            store = BlockingPositionStore(Path(temporary) / "position.json")
            service = automatic_open_service(store)
            errors: list[BaseException] = []
            cycle = threading.Thread(
                target=lambda: self._capture_errors(service.run_cycle, errors),
                daemon=True,
            )
            cycle.start()
            self.assertTrue(store.entered.wait(1))
            try:
                state = self._state_without_waiting_for_external_io(service)
                self.assertTrue(state["position"]["is_open"])
                self.assertTrue(state["status"]["trade_in_progress"])
            finally:
                store.release.set()
                cycle.join(2)
            self.assertFalse(cycle.is_alive())
            self.assertEqual(errors, [])

    def test_persistence_failure_does_not_reclassify_a_completed_order(self) -> None:
        notifier = RecordingNotifier()
        with tempfile.TemporaryDirectory() as temporary:
            service = automatic_open_service(
                FailingPositionStore(Path(temporary) / "position.json"),
                notifier=notifier,
            )

            service.run_cycle()
            state = service.get_state()

        self.assertTrue(state["position"]["is_open"])
        self.assertFalse(state["status"]["trade_in_progress"])
        self.assertFalse(state["status"]["automation_enabled"])
        self.assertFalse(state["status"]["session_armed"])
        self.assertIn("position_store", state["status"]["errors"])
        self.assertNotIn("execution", state["status"]["errors"])
        self.assertTrue(any("KIMP hedge 체결" in message for message in notifier.messages))

    def test_critical_liquidation_reserves_one_nonblocking_emergency_close(self) -> None:
        config = default_config()
        config = replace(config, trading=replace(config.trading, live_trading=True))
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
                notifier=RecordingNotifier(),
            )
            executor = BlockingCloseExecutor()
            service.executor = executor
            errors: list[BaseException] = []
            cycle = threading.Thread(
                target=lambda: self._capture_errors(service.run_cycle, errors),
                daemon=True,
            )
            cycle.start()
            self.assertTrue(executor.entered.wait(1))
            try:
                state = self._state_without_waiting_for_external_io(service)
                self.assertEqual(state["risk"]["binance_liquidation"]["level"], "critical")
                self.assertFalse(state["status"]["automation_enabled"])
                self.assertFalse(state["status"]["session_armed"])
                self.assertTrue(state["status"]["trade_in_progress"])
                with self.assertRaisesRegex(
                    ServiceError,
                    "Another trade is already in progress",
                ):
                    service.close_managed_position(
                        reason="liquidation_risk",
                        emergency=True,
                    )
                with self.assertRaisesRegex(
                    ServiceError,
                    "Another trade is already in progress",
                ):
                    service.arm_session("ARM 10000 KRW")
                with self.assertRaisesRegex(
                    ServiceError,
                    "Another trade is already in progress",
                ):
                    service.set_automation(True)
            finally:
                executor.release.set()
                cycle.join(2)
            self.assertFalse(cycle.is_alive())
            self.assertEqual(errors, [])
            self.assertEqual(executor.calls, 1)
            self.assertEqual(service.get_trade_logs()[0]["close_reason"], "liquidation_risk")

    def test_emergency_close_is_not_delayed_by_pending_notification(self) -> None:
        config = default_config()
        config = replace(config, trading=replace(config.trading, live_trading=True))
        notifier = BlockingFirstNotifier()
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
                bithumb=FailingAccountBithumb(),
                binance=CriticalLiquidationBinance(),
                fx=AccountFx(),
                store=store,
                private_api_enabled=True,
                notifier=notifier,
            )
            executor = BlockingCloseExecutor()
            service.executor = executor
            errors: list[BaseException] = []
            cycle = threading.Thread(
                target=lambda: self._capture_errors(service.run_cycle, errors),
                daemon=True,
            )
            cycle.start()
            self.assertTrue(executor.entered.wait(1))
            self.assertFalse(notifier.entered.is_set())
            executor.release.set()
            self.assertTrue(notifier.entered.wait(1))
            try:
                self._state_without_waiting_for_external_io(service)
            finally:
                notifier.release.set()
                cycle.join(2)

            self.assertFalse(cycle.is_alive())
            self.assertEqual(errors, [])

    def test_emergency_close_preserves_unpaired_managed_residual(self) -> None:
        config = default_config()
        config = replace(config, trading=replace(config.trading, live_trading=True))
        with tempfile.TemporaryDirectory() as temporary:
            store = PositionStore(Path(temporary) / "position.json")
            position = PositionState(symbol="XRP")
            position.open(
                size=10,
                bithumb_price=705,
                binance_price=0.5,
                usd_krw=1400,
                leverage=2,
                source="managed",
                managed=True,
            )
            position.spot_size = 10
            position.short_size = 5
            position.hedge_verified = False
            store.save(position)
            service = TradingService(
                config,
                bithumb=AccountBithumb(),
                binance=CriticalLiquidationBinance(),
                fx=AccountFx(),
                store=store,
                private_api_enabled=False,
                notifier=RecordingNotifier(),
            )
            service._market = service.refresh_once()
            service._position = position
            futures_account = CriticalLiquidationBinance().fetch_account("XRP")
            service._futures_account = replace(
                futures_account,
                position=replace(futures_account.position, base_size=5),
            )
            service.executor = ShortEmergencyCloseExecutor()

            service.close_managed_position(
                reason="liquidation_risk",
                emergency=True,
            )
            state = service.get_state()
            persisted = store.load()

        self.assertEqual(state["position"]["size"], 5)
        self.assertEqual(state["position"]["spot_size"], 5)
        self.assertEqual(state["position"]["short_size"], 0)
        self.assertFalse(state["position"]["hedge_verified"])
        self.assertIsNotNone(persisted)
        self.assertEqual(persisted.spot_size, 5)
        self.assertEqual(persisted.short_size, 0)

    def test_liquidation_warning_precedes_and_survives_failed_strategy_order(self) -> None:
        config = default_config()
        config = replace(
            config,
            trading=replace(
                config.trading,
                auto_trade=True,
                entry_kimp_below_pct=-1,
                exit_kimp_above_pct=0,
            ),
        )
        notifier = RecordingNotifier()
        with tempfile.TemporaryDirectory() as temporary:
            store = PositionStore(Path(temporary) / "position.json")
            position = PositionState(symbol="XRP")
            position.open(
                size=4.9,
                bithumb_price=705,
                binance_price=0.5,
                usd_krw=1400,
                source="managed",
                managed=True,
            )
            store.save(position)
            service = TradingService(
                config,
                bithumb=AccountBithumb(),
                binance=LiquidationWarningBinance(),
                fx=AccountFx(),
                store=store,
                private_api_enabled=True,
                notifier=notifier,
            )
            service.executor = FailingCloseExecutor()

            with self.assertRaisesRegex(ExecutionError, "close unavailable"):
                service.run_cycle()

        warning_index = next(
            index
            for index, message in enumerate(notifier.messages)
            if "Binance 청산 위험 경고" in message
        )
        error_index = next(
            index for index, message in enumerate(notifier.messages) if "KIMP bot 오류" in message
        )
        self.assertLess(warning_index, error_index)

    def test_settings_wait_for_poll_and_do_not_restore_stale_symbol_market(self) -> None:
        binance = BlockingQuoteBinance()
        with tempfile.TemporaryDirectory() as temporary:
            service = TradingService(
                default_config(),
                bithumb=AccountBithumb(),
                binance=binance,
                fx=AccountFx(),
                store=PositionStore(Path(temporary) / "position.json"),
                private_api_enabled=False,
                notifier=RecordingNotifier(),
            )
            cycle_errors: list[BaseException] = []
            update_errors: list[BaseException] = []
            update_completed = threading.Event()
            cycle = threading.Thread(
                target=lambda: self._capture_errors(service.refresh_once, cycle_errors),
                daemon=True,
            )

            def update_symbol() -> None:
                try:
                    service.update_settings({"symbol": "BTC"})
                except BaseException as exc:
                    update_errors.append(exc)
                finally:
                    update_completed.set()

            cycle.start()
            self.assertTrue(binance.entered.wait(1))
            update = threading.Thread(target=update_symbol, daemon=True)
            update.start()
            try:
                self.assertFalse(
                    update_completed.wait(0.1),
                    "settings changed while an old-symbol poll was in progress",
                )
            finally:
                binance.release.set()
                cycle.join(2)
                update.join(2)

            self.assertFalse(cycle.is_alive())
            self.assertFalse(update.is_alive())
            self.assertEqual(cycle_errors, [])
            self.assertEqual(update_errors, [])
            state = service.get_state()
            self.assertEqual(state["settings"]["symbol"], "BTC")
            self.assertIsNone(state["market"])

    def _state_without_waiting_for_external_io(self, service: TradingService) -> dict:
        result: list[dict] = []
        completed = threading.Event()

        def read_state() -> None:
            result.append(service.get_state())
            completed.set()

        reader = threading.Thread(target=read_state, daemon=True)
        reader.start()
        self.assertTrue(
            completed.wait(0.5),
            "get_state() waited for unrelated external I/O",
        )
        reader.join(1)
        return result[0]

    @staticmethod
    def _capture_errors(callback, errors: list[BaseException]) -> None:
        try:
            callback()
        except BaseException as exc:
            errors.append(exc)


if __name__ == "__main__":
    unittest.main()
