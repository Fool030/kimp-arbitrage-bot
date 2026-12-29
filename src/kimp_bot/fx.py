from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import os
import time

import requests


TWELVE_DATA_URL = "https://api.twelvedata.com/exchange_rate"
YAHOO_CHART_URL = "https://query1.finance.yahoo.com/v8/finance/chart/KRW%3DX"
OPEN_ER_API_URL = "https://open.er-api.com/v6/latest/USD"


class FxUnavailable(RuntimeError):
    pass


@dataclass(frozen=True)
class FxRate:
    rate: float
    source: str
    as_of: datetime
    is_fallback: bool = False

    def __post_init__(self) -> None:
        if not 500 <= self.rate <= 3_000:
            raise ValueError(f"USD/KRW rate is outside the safety range: {self.rate}")


class UsdKrwFxClient:
    """Fetch USD/KRW independently from crypto and stablecoin markets."""

    def __init__(
        self,
        *,
        session: requests.Session | None = None,
        cache_seconds: int = 60,
    ) -> None:
        self.session = session or requests.Session()
        self.cache_seconds = cache_seconds
        self._cached: FxRate | None = None
        self._cache_deadline = 0.0

    def fetch_usd_krw(self) -> FxRate:
        override = os.getenv("USD_KRW_RATE_OVERRIDE", "").strip()
        if override:
            return FxRate(
                rate=float(override),
                source="Manual USD/KRW override",
                as_of=datetime.now(timezone.utc),
                is_fallback=True,
            )

        now = time.monotonic()
        if self._cached and now < self._cache_deadline:
            return self._cached

        fetchers = [self._fetch_yahoo, self._fetch_open_er_api]
        if os.getenv("TWELVE_DATA_API_KEY", "").strip():
            fetchers.insert(0, self._fetch_twelve_data)

        errors: list[str] = []
        for fetcher in fetchers:
            try:
                result = fetcher()
                self._cached = result
                self._cache_deadline = now + self.cache_seconds
                return result
            except (KeyError, TypeError, ValueError, requests.RequestException) as exc:
                errors.append(f"{fetcher.__name__}: {exc}")

        raise FxUnavailable("USD/KRW sources unavailable: " + " | ".join(errors))

    def _fetch_twelve_data(self) -> FxRate:
        api_key = os.getenv("TWELVE_DATA_API_KEY", "").strip()
        response = self.session.get(
            TWELVE_DATA_URL,
            params={"symbol": "USD/KRW"},
            headers={"Authorization": f"apikey {api_key}"},
            timeout=5,
        )
        response.raise_for_status()
        payload = response.json()
        if payload.get("status") == "error":
            raise ValueError(f"Twelve Data returned error {payload.get('code')}")
        if payload["symbol"] != "USD/KRW":
            raise ValueError("Twelve Data response is not USD/KRW")
        return FxRate(
            rate=float(payload["rate"]),
            source="Twelve Data USD/KRW",
            as_of=datetime.fromtimestamp(int(payload["timestamp"]), tz=timezone.utc),
        )

    def _fetch_yahoo(self) -> FxRate:
        response = self.session.get(
            YAHOO_CHART_URL,
            params={"interval": "1m", "range": "1d"},
            headers={"User-Agent": "Mozilla/5.0 parallax-dashboard/0.2"},
            timeout=10,
        )
        response.raise_for_status()
        result = response.json()["chart"]["result"][0]
        meta = result["meta"]
        if str(meta.get("currency")) != "KRW":
            raise ValueError("Yahoo response currency is not KRW")
        timestamp = int(meta["regularMarketTime"])
        as_of = datetime.fromtimestamp(timestamp, tz=timezone.utc)
        if (datetime.now(timezone.utc) - as_of).days > 7:
            raise ValueError("Yahoo USD/KRW quote is more than seven days old")
        return FxRate(
            rate=float(meta["regularMarketPrice"]),
            source="Yahoo Finance USD/KRW",
            as_of=as_of,
        )

    def _fetch_open_er_api(self) -> FxRate:
        response = self.session.get(OPEN_ER_API_URL, timeout=10)
        response.raise_for_status()
        payload = response.json()
        if payload.get("result") != "success" or payload.get("base_code") != "USD":
            raise ValueError("ExchangeRate-API returned an unsuccessful response")
        return FxRate(
            rate=float(payload["rates"]["KRW"]),
            source="ExchangeRate-API daily fallback",
            as_of=datetime.fromtimestamp(int(payload["time_last_update_unix"]), tz=timezone.utc),
            is_fallback=True,
        )
