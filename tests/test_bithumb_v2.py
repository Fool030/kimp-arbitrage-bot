from __future__ import annotations

import base64
import hashlib
import hmac
import json

import pytest

from kimp_bot.bithumb_v2 import BithumbV2Error, BithumbV2PrivateClient, _query_string


def _decode_segment(segment: str) -> dict:
    padded = segment + "=" * (-len(segment) % 4)
    return json.loads(base64.urlsafe_b64decode(padded))


class FakeResponse:
    def __init__(self, status_code: int, data: object) -> None:
        self.status_code = status_code
        self.data = data
        self.ok = 200 <= status_code < 300
        self.text = json.dumps(data)

    def json(self) -> object:
        return self.data


class FakeSession:
    def __init__(self, response: FakeResponse) -> None:
        self.response = response
        self.calls: list[tuple[str, str, dict]] = []

    def request(self, method: str, url: str, **kwargs):
        self.calls.append((method, url, kwargs))
        return self.response


def test_jwt_contains_query_hash_and_valid_hs256_signature():
    client = BithumbV2PrivateClient(
        "access",
        "secret",
        nonce_factory=lambda: "fixed-nonce",
        timestamp_factory=lambda: 1_700_000_000_000,
    )
    params = {
        "market": "KRW-XRP",
        "side": "bid",
        "order_type": "limit",
        "price": "700",
        "volume": "10",
    }

    token = client.authorization_token(params)
    header_segment, payload_segment, signature_segment = token.split(".")

    assert _decode_segment(header_segment) == {"alg": "HS256", "typ": "JWT"}
    assert _decode_segment(payload_segment) == {
        "access_key": "access",
        "nonce": "fixed-nonce",
        "timestamp": 1_700_000_000_000,
        "query_hash": hashlib.sha512(_query_string(params).encode()).hexdigest(),
        "query_hash_alg": "SHA512",
    }
    expected = hmac.new(
        b"secret", f"{header_segment}.{payload_segment}".encode(), hashlib.sha256
    ).digest()
    padded = signature_segment + "=" * (-len(signature_segment) % 4)
    assert base64.urlsafe_b64decode(padded) == expected


def test_fetch_accounts_uses_bearer_token_without_query_hash():
    session = FakeSession(
        FakeResponse(
            200,
            [{"currency": "KRW", "balance": "1234", "locked": "0"}],
        )
    )
    client = BithumbV2PrivateClient(
        "access",
        "secret",
        session=session,
        nonce_factory=lambda: "nonce",
        timestamp_factory=lambda: 123,
    )

    assert client.fetch_accounts()[0]["currency"] == "KRW"
    method, url, kwargs = session.calls[0]
    assert method == "GET"
    assert url == "https://api.bithumb.com/v1/accounts"
    token = kwargs["headers"]["Authorization"].removeprefix("Bearer ")
    assert _decode_segment(token.split(".")[1]) == {
        "access_key": "access",
        "nonce": "nonce",
        "timestamp": 123,
    }


def test_api_error_preserves_safe_bithumb_code():
    session = FakeSession(
        FakeResponse(401, {"error": {"name": "NotAllowIP", "message": "blocked IP"}})
    )
    client = BithumbV2PrivateClient("access", "secret", session=session)

    with pytest.raises(BithumbV2Error, match="NotAllowIP") as exc_info:
        client.fetch_accounts()

    assert exc_info.value.status_code == 401
