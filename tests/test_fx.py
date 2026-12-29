from datetime import datetime, timezone
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

import requests

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from kimp_bot.fx import FxRate, FxUnavailable, UsdKrwFxClient


class FakeResponse:
    def __init__(self, payload: dict, *, error: bool = False) -> None:
        self.payload = payload
        self.error = error

    def raise_for_status(self) -> None:
        if self.error:
            raise requests.HTTPError("test source failure")

    def json(self) -> dict:
        return self.payload


class FakeSession:
    def __init__(self, responses: list[FakeResponse]) -> None:
        self.responses = responses
        self.calls: list[str] = []
        self.kwargs: list[dict] = []

    def get(self, url: str, **kwargs) -> FakeResponse:
        self.calls.append(url)
        self.kwargs.append(kwargs)
        return self.responses.pop(0)


def yahoo_payload(rate: float) -> dict:
    return {
        "chart": {
            "result": [
                {
                    "meta": {
                        "currency": "KRW",
                        "regularMarketPrice": rate,
                        "regularMarketTime": int(datetime.now(timezone.utc).timestamp()),
                    }
                }
            ]
        }
    }


class FxTests(unittest.TestCase):
    def setUp(self) -> None:
        environment = patch.dict(os.environ, {"TWELVE_DATA_API_KEY": ""})
        environment.start()
        self.addCleanup(environment.stop)

    def test_twelve_data_is_primary_when_its_key_is_set(self) -> None:
        payload = {"symbol": "USD/KRW", "rate": 1340.12, "timestamp": 1_798_500_000}
        session = FakeSession([FakeResponse(payload)])
        with patch.dict(os.environ, {"TWELVE_DATA_API_KEY": "test-key"}):
            rate = UsdKrwFxClient(session=session).fetch_usd_krw()
        self.assertEqual(rate.rate, 1340.12)
        self.assertEqual(rate.source, "Twelve Data USD/KRW")
        self.assertEqual(rate.as_of, datetime.fromtimestamp(1_798_500_000, tz=timezone.utc))
        self.assertFalse(rate.is_fallback)
        self.assertEqual(session.kwargs[0]["headers"]["Authorization"], "apikey test-key")
        self.assertNotIn("test-key", session.calls[0] + str(session.kwargs[0]["params"]))

    def test_yahoo_is_used_when_twelve_data_fails(self) -> None:
        failures = {
            "http error": FakeResponse({}, error=True),
            "error payload": FakeResponse({"status": "error", "code": 429}),
            "wrong pair": FakeResponse({"symbol": "USD/JPY", "rate": 1340, "timestamp": 1}),
            "missing rate": FakeResponse({"symbol": "USD/KRW", "timestamp": 1}),
        }
        for name, failure in failures.items():
            with (
                self.subTest(name),
                patch.dict(os.environ, {"TWELVE_DATA_API_KEY": "test-key"}),
            ):
                session = FakeSession([failure, FakeResponse(yahoo_payload(1341.0))])
                rate = UsdKrwFxClient(session=session).fetch_usd_krw()
                self.assertEqual(rate.source, "Yahoo Finance USD/KRW")
                self.assertFalse(rate.is_fallback)

    def test_yahoo_usd_krw_is_primary_and_cached(self) -> None:
        session = FakeSession([FakeResponse(yahoo_payload(1487.46))])
        client = UsdKrwFxClient(session=session, cache_seconds=60)
        first = client.fetch_usd_krw()
        second = client.fetch_usd_krw()
        self.assertEqual(first.rate, 1487.46)
        self.assertEqual(first.source, "Yahoo Finance USD/KRW")
        self.assertFalse(first.is_fallback)
        self.assertEqual(second, first)
        self.assertEqual(len(session.calls), 1)

    def test_daily_usd_rate_is_used_only_as_fallback(self) -> None:
        fallback_payload = {
            "result": "success",
            "base_code": "USD",
            "time_last_update_unix": int(datetime.now(timezone.utc).timestamp()),
            "rates": {"KRW": 1486.87},
        }
        session = FakeSession([FakeResponse({}, error=True), FakeResponse(fallback_payload)])
        rate = UsdKrwFxClient(session=session).fetch_usd_krw()
        self.assertEqual(rate.rate, 1486.87)
        self.assertTrue(rate.is_fallback)
        self.assertIn("fallback", rate.source)

    def test_expired_cache_is_rejected_when_all_sources_fail(self) -> None:
        session = FakeSession([FakeResponse({}, error=True), FakeResponse({}, error=True)])
        client = UsdKrwFxClient(session=session, cache_seconds=60)
        client._cached = FxRate(
            rate=1_100,
            source="Expired test cache",
            as_of=datetime(2020, 1, 1, tzinfo=timezone.utc),
        )
        client._cache_deadline = 100.0

        with patch("kimp_bot.fx.time.monotonic", return_value=101.0):
            with self.assertRaisesRegex(
                FxUnavailable,
                "USD/KRW sources unavailable",
            ):
                client.fetch_usd_krw()

        self.assertEqual(len(session.calls), 2)
