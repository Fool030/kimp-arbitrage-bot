from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
from typing import Any, Callable, Mapping, Sequence
from urllib.parse import unquote, urlencode
import uuid

import requests


class BithumbV2Error(RuntimeError):
    def __init__(self, status_code: int, code: str, message: str) -> None:
        self.status_code = status_code
        self.code = code
        detail = f" {message}" if message and message != code else ""
        super().__init__(f"Bithumb API 2.0 HTTP {status_code} {code}:{detail}".rstrip(":"))


def _base64url(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).rstrip(b"=").decode("ascii")


def _query_string(params: Mapping[str, Any]) -> str:
    pairs: list[tuple[str, Any]] = []
    for key, value in params.items():
        if isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
            pairs.extend((f"{key}[]", item) for item in value)
        elif value is not None:
            pairs.append((key, value))
    # Bithumb's examples hash the decoded query form, including literal [] for arrays.
    return unquote(urlencode(pairs))


class BithumbV2PrivateClient:
    """Minimal Bithumb API 2.0 private REST client using per-request JWTs."""

    def __init__(
        self,
        access_key: str,
        secret_key: str,
        *,
        session: requests.Session | Any | None = None,
        timeout_seconds: float = 10.0,
        nonce_factory: Callable[[], object] = uuid.uuid4,
        timestamp_factory: Callable[[], int] | None = None,
    ) -> None:
        self.access_key = access_key.strip()
        self.secret_key = secret_key.strip()
        self.session = session or requests.Session()
        self.timeout_seconds = timeout_seconds
        self.nonce_factory = nonce_factory
        self.timestamp_factory = timestamp_factory or (lambda: int(time.time() * 1000))

    def authorization_token(self, params: Mapping[str, Any] | None = None) -> str:
        if not self.access_key or not self.secret_key:
            raise ValueError("Bithumb API 2.0 key and secret are required")

        payload: dict[str, Any] = {
            "access_key": self.access_key,
            "nonce": str(self.nonce_factory()),
            "timestamp": self.timestamp_factory(),
        }
        if params:
            query = _query_string(params)
            payload["query_hash"] = hashlib.sha512(query.encode("utf-8")).hexdigest()
            payload["query_hash_alg"] = "SHA512"

        header_segment = _base64url(
            json.dumps({"alg": "HS256", "typ": "JWT"}, separators=(",", ":")).encode("utf-8")
        )
        payload_segment = _base64url(
            json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        )
        signing_input = f"{header_segment}.{payload_segment}".encode("ascii")
        signature = hmac.new(
            self.secret_key.encode("utf-8"), signing_input, hashlib.sha256
        ).digest()
        return f"{signing_input.decode('ascii')}.{_base64url(signature)}"

    def request(
        self,
        method: str,
        path: str,
        params: Mapping[str, Any] | None = None,
    ) -> Any:
        request_params = dict(params or {})
        headers = {
            "Accept": "application/json",
            "Authorization": f"Bearer {self.authorization_token(request_params)}",
            "Content-Type": "application/json; charset=utf-8",
        }
        method = method.upper()
        kwargs: dict[str, Any] = {
            "headers": headers,
            "timeout": self.timeout_seconds,
        }
        if method in {"GET", "DELETE"}:
            kwargs["params"] = request_params or None
        else:
            kwargs["json"] = request_params or None

        response = self.session.request(
            method,
            f"https://api.bithumb.com{path}",
            **kwargs,
        )
        try:
            data = response.json()
        except ValueError as exc:
            if response.ok:
                raise RuntimeError("Bithumb API 2.0 returned a non-JSON response") from exc
            raise BithumbV2Error(
                response.status_code, "invalid_response", response.text[:160]
            ) from exc

        if not response.ok:
            code, message = self._error_details(data)
            raise BithumbV2Error(response.status_code, code, message)
        return data

    @staticmethod
    def _error_details(data: object) -> tuple[str, str]:
        if isinstance(data, dict):
            error = data.get("error")
            if isinstance(error, dict):
                code = str(error.get("name") or error.get("code") or "api_error")
                return code, str(error.get("message") or code)
            code = str(data.get("name") or data.get("code") or "api_error")
            return code, str(data.get("message") or code)
        return "api_error", str(data)[:160]

    def fetch_accounts(self) -> list[dict[str, Any]]:
        data = self.request("GET", "/v1/accounts")
        if not isinstance(data, list):
            raise RuntimeError("Bithumb API 2.0 accounts response was not a list")
        return [item for item in data if isinstance(item, dict)]

    def create_order(self, params: Mapping[str, Any]) -> dict[str, Any]:
        data = self.request("POST", "/v2/orders", params)
        if not isinstance(data, dict):
            raise RuntimeError("Bithumb API 2.0 order response was not an object")
        return data

    def fetch_order(self, order_id: str) -> dict[str, Any]:
        data = self.request("GET", "/v1/order", {"uuid": order_id})
        if not isinstance(data, dict):
            raise RuntimeError("Bithumb API 2.0 order lookup response was not an object")
        return data

    def cancel_order(self, order_id: str) -> dict[str, Any]:
        data = self.request("DELETE", "/v2/order", {"order_id": order_id})
        if not isinstance(data, dict):
            raise RuntimeError("Bithumb API 2.0 cancellation response was not an object")
        return data
