from pathlib import Path
import sys
import unittest

import requests

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from kimp_bot.telegram import TelegramNotificationError, TelegramNotifier


class FakeResponse:
    def __init__(self, status_code: int = 200, payload: dict | None = None) -> None:
        self.status_code = status_code
        self.payload = payload if payload is not None else {"ok": True}

    def json(self) -> dict:
        return self.payload


class FakeSession:
    def __init__(
        self, response: FakeResponse | None = None, error: Exception | None = None
    ) -> None:
        self.response = response or FakeResponse()
        self.error = error
        self.calls: list[tuple[str, dict, float]] = []

    def post(self, url: str, *, json: dict, timeout: float) -> FakeResponse:
        self.calls.append((url, json, timeout))
        if self.error:
            raise self.error
        return self.response


class TelegramNotifierTests(unittest.TestCase):
    def test_send_message_uses_configured_bot_and_chat(self) -> None:
        session = FakeSession()
        notifier = TelegramNotifier("test-token", "12345", session=session)

        notifier.send("상태 알림")

        url, payload, timeout = session.calls[0]
        self.assertEqual(url, "https://api.telegram.org/bottest-token/sendMessage")
        self.assertEqual(payload["chat_id"], "12345")
        self.assertEqual(payload["text"], "상태 알림")
        self.assertEqual(payload["parse_mode"], "HTML")
        self.assertEqual(timeout, 5.0)

    def test_api_error_is_reported_without_exposing_token(self) -> None:
        session = FakeSession(error=requests.ConnectionError("tokenized URL"))
        notifier = TelegramNotifier("secret-token", "12345", session=session)

        with self.assertRaises(TelegramNotificationError) as caught:
            notifier.send("test")

        self.assertNotIn("secret-token", str(caught.exception))
        self.assertNotIn("tokenized URL", str(caught.exception))

    def test_unsuccessful_api_payload_raises(self) -> None:
        session = FakeSession(FakeResponse(400, {"ok": False, "description": "Bad Request"}))
        notifier = TelegramNotifier("test-token", "12345", session=session)

        with self.assertRaisesRegex(TelegramNotificationError, "Bad Request"):
            notifier.send("test")
