from __future__ import annotations

from html import escape, unescape
import re
from typing import Any, Protocol

import requests


TELEGRAM_MESSAGE_LIMIT = 4096


class NotificationSender(Protocol):
    def send(self, message: str) -> None: ...


class TelegramNotificationError(RuntimeError):
    pass


class TelegramNotifier:
    """Small outbound-only Telegram Bot API client."""

    def __init__(
        self,
        bot_token: str,
        chat_id: str,
        *,
        session: requests.Session | Any | None = None,
        timeout_seconds: float = 5.0,
    ) -> None:
        self.bot_token = bot_token.strip()
        self.chat_id = chat_id.strip()
        self.session = session or requests.Session()
        self.timeout_seconds = timeout_seconds

    @property
    def enabled(self) -> bool:
        return bool(self.bot_token and self.chat_id)

    def send(self, message: str) -> None:
        if not self.enabled:
            return
        text = message.strip()
        if not text:
            return
        if len(text) > TELEGRAM_MESSAGE_LIMIT:
            plain_text = unescape(re.sub(r"<[^>]+>", "", text))
            text = escape(plain_text[: TELEGRAM_MESSAGE_LIMIT - 16]) + "\n…(내용 생략)"

        try:
            response = self.session.post(
                f"https://api.telegram.org/bot{self.bot_token}/sendMessage",
                json={
                    "chat_id": self.chat_id,
                    "text": text,
                    "parse_mode": "HTML",
                    "disable_web_page_preview": True,
                },
                timeout=self.timeout_seconds,
            )
        except requests.RequestException as exc:
            # Do not include the exception text because requests may embed the tokenized URL.
            raise TelegramNotificationError(
                f"Telegram request failed: {exc.__class__.__name__}"
            ) from exc

        try:
            payload = response.json()
        except ValueError:
            payload = {}
        if response.status_code >= 400 or not payload.get("ok", False):
            description = str(payload.get("description") or "unknown API response")[:240]
            raise TelegramNotificationError(
                f"Telegram API HTTP {response.status_code}: {description}"
            )
