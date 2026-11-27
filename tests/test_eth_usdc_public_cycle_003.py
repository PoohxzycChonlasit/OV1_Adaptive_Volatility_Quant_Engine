from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import urlsplit

import pytest

from ov1.market.deribit.eth_usdc_options import (
    BoundedDeribitPublicRpc,
    EthUsdcPublicDataError,
    PublicResponseLimitExceeded,
    MAX_INVENTORY_BODY_BYTES,
    MAX_PUBLIC_GET_REQUESTS,
    MAX_TOTAL_BODY_BYTES,
)
from ov1.runtime.eth_usdc_options_paper import acquire_initial_snapshot


NOW = datetime(2026, 11, 4, 0, 0, tzinfo=UTC)
NOW_MS = int(NOW.timestamp() * 1000)
EXPIRY_MS = int(datetime(2026, 11, 5, 8, 0, tzinfo=UTC).timestamp() * 1000)


def _instrument_row() -> dict[str, object]:
    return {
        "instrument_name": "ETH_USDC-5NOV26-2420-C",
        "instrument_id": 725264,
        "kind": "option",
        "instrument_type": "linear",
        "base_currency": "ETH",
        "quote_currency": "USDC",
        "counter_currency": "USDC",
        "settlement_currency": "USDC",
        "price_index": "eth_usdc",
        "state": "open",
        "is_active": True,
        "option_type": "call",
        "strike": "2420",
        "expiration_timestamp": EXPIRY_MS,
        "contract_size": "1",
        "min_trade_amount": "0.1",
        "tick_size": "0.2",
        "tick_size_steps": [{"above_price": "50", "tick_size": "1"}],
        "taker_commission": "0.0003",
    }


class _Response:
    def __init__(self, body: bytes, *, content_length: str | None = None, status: int = 200):
        self.body = body
        self.position = 0
        self.status = status
        self.closed = False
        self.headers = {
            "Content-Type": "application/json",
            "Content-Encoding": "identity",
        }
        if content_length is not None:
            self.headers["Content-Length"] = content_length
        else:
            self.headers["Content-Length"] = str(len(body))

    def getcode(self) -> int:
        return self.status

    def read(self, size: int = -1) -> bytes:
        if size < 0:
            size = len(self.body) - self.position
        result = self.body[self.position : self.position + size]
        self.position += len(result)
        return result

    def close(self) -> None:
        self.closed = True


class _FakeDeribit:
    def __init__(self, *, freeze_path: Path | None = None):
        self.calls: list[tuple[str, dict[str, list[str]]]] = []
        self.freeze_path = freeze_path
        self.now_calls = 0
        self.overrides: dict[str, bytes] = {}

    def opener_factory(self, *_handlers):
        outer = self

        class _Opener:
            def open(self, request, timeout: float):
                assert request.get_method() == "POST"
                assert request.headers.get("Accept-encoding") == "identity"
                assert request.headers.get("Content-type") == "application/json"
                assert 0 < timeout <= 30
                parts = urlsplit(request.full_url)
                method = parts.path.rsplit("/", 1)[-1]
                request_payload = json.loads(request.data.decode("utf-8"))
                assert request_payload["jsonrpc"] == "2.0"
                assert request_payload["method"] == f"public/{method}"
                params = request_payload["params"]
                outer.calls.append((method, params))
                if method == "get_instruments":
                    result = [_instrument_row()]
                elif method == "get_index_price":
                    result = {"index_price": "2286.46", "estimated_delivery_price": "2286.46"}
                elif method == "get_time":
                    outer.now_calls += 1
                    result = NOW_MS + int((len(outer.calls) - 0.5) * 500)
                elif method == "get_instrument":
                    assert outer.freeze_path is None or outer.freeze_path.exists()
                    result = _instrument_row()
                elif method == "get_order_book":
                    result = {
                        "instrument_name": "ETH_USDC-5NOV26-2420-C",
                        "state": "open",
                        "timestamp": NOW_MS + int((len(outer.calls) - 0.5) * 500),
                        "change_id": 12345,
                        "bids": [["3.0", "1"]],
                        "asks": [["3.8", "1"]],
                        "best_bid_price": "3.0",
                        "best_ask_price": "3.8",
                    }
                else:
                    raise AssertionError(f"unexpected fake endpoint {method}")
                timing_ms = result if method == "get_time" else NOW_MS + int((len(outer.calls) - 0.5) * 500)
                envelope = {
                    "jsonrpc": "2.0",
                    "id": request_payload["id"],
                    "result": result,
                    "usIn": timing_ms * 1_000,
                    "usOut": timing_ms * 1_000 + 100,
                }
                body = outer.overrides.get(method)
                if body is None:
                    body = json.dumps(envelope, separators=(",", ":")).encode("utf-8")
                return _Response(body)

        return _Opener()


def _client(fake: _FakeDeribit) -> BoundedDeribitPublicRpc:
    return BoundedDeribitPublicRpc(
        capture_raw=False,
        opener_factory=fake.opener_factory,
        clock=lambda: NOW + timedelta(milliseconds=len(fake.calls) * 500),
    )


def test_complete_selection_freezes_before_option_quote_and_uses_six_fake_gets(tmp_path: Path) -> None:
    freeze_path = tmp_path / "candidate-freeze.json"
    fake = _FakeDeribit(freeze_path=freeze_path)
    client = _client(fake)

    snapshot = acquire_initial_snapshot(
        client,
        freeze_path=freeze_path,
        repository_root=Path(__file__).resolve().parents[1],
        separate_owner_grant_confirmed=True,
    )

    assert len(fake.calls) == 6
    assert [name for name, _ in fake.calls] == [
        "get_instruments",
        "get_index_price",
        "get_time",
        "get_instrument",
        "get_order_book",
        "get_time",
    ]
    assert fake.calls[0][1] == {"currency": "USDC", "expired": False, "kind": "option"}
    assert snapshot.candidate.instrument.instrument_name == "ETH_USDC-5NOV26-2420-C"
    assert snapshot.instrument.contract_size_eth_per_contract == __import__("decimal").Decimal("1")
    assert snapshot.book.continuity_state == "UNPROVEN_SINGLE_REST_SNAPSHOT"
    assert snapshot.requests[0].complete and snapshot.requests[0].body_sha256
    assert snapshot.response_body_bytes == sum(item.body_bytes for item in snapshot.requests)
    frozen = json.loads(freeze_path.read_text(encoding="utf-8"))
    assert frozen["option_price_inspected_before_freeze"] is False
    assert frozen["instrument"]["instrument_name"] == snapshot.instrument.instrument_name
    assert frozen["index_body_sha256"] == snapshot.requests[1].body_sha256
    assert frozen["index_received_at_utc"] == snapshot.requests[1].received_at_utc
    assert snapshot.raw_responses == ()


def test_initial_snapshot_requires_separate_grant_before_any_request(tmp_path: Path) -> None:
    fake = _FakeDeribit()
    client = _client(fake)

    with pytest.raises(ValueError, match="separate owner grant"):
        acquire_initial_snapshot(
            client,
            freeze_path=tmp_path / "candidate-freeze.json",
            repository_root=Path(__file__).resolve().parents[1],
        )

    assert fake.calls == []
    assert client.requests == []


def test_complete_but_invalid_json_body_is_hashed_and_counted_once() -> None:
    fake = _FakeDeribit()
    invalid = b'{"jsonrpc":"2.0","result":1,"result":2}'
    fake.overrides["get_time"] = invalid
    client = _client(fake)

    with pytest.raises(EthUsdcPublicDataError, match="duplicate"):
        client.post("public/get_time")

    assert len(fake.calls) == 1
    assert len(client.requests) == 1
    request = client.requests[0]
    assert request.complete is True
    assert request.body_bytes == len(invalid)
    assert request.body_sha256 == hashlib.sha256(invalid).hexdigest()
    assert client.total_body_bytes == len(invalid)
    assert request.retry_count == 0
    assert request.redirect_followed is False


@pytest.mark.parametrize(
    "raw_body",
    [
        b'{"jsonrpc":"2.0","result":1}',
        b'{"jsonrpc":"2.0","id":2,"result":1}',
        b'{"jsonrpc":"2.0","id":true,"result":1}',
    ],
)
def test_jsonrpc_get_body_rejects_missing_or_mismatched_response_id(raw_body: bytes) -> None:
    fake = _FakeDeribit()
    fake.overrides["get_time"] = raw_body
    client = _client(fake)

    with pytest.raises(EthUsdcPublicDataError, match="response ID does not match"):
        client.post("public/get_time")

    assert len(fake.calls) == 1
    assert len(client.requests) == 1
    assert client.requests[0].complete
    assert client.requests[0].body_sha256 == hashlib.sha256(raw_body).hexdigest()


@pytest.mark.parametrize(
    ("method", "limit"),
    [
        ("public/get_instruments", MAX_INVENTORY_BODY_BYTES),
        ("public/get_time", MAX_TOTAL_BODY_BYTES),
    ],
)
def test_declared_body_over_resource_cap_stops_before_read(
    method: str, limit: int
) -> None:
    class _HugeBodyFake:
        def __init__(self):
            self.calls = 0
            self.response: _Response | None = None

        def factory(self, *_handlers):
            outer = self

            class _Opener:
                def open(self, request, timeout: float):
                    outer.calls += 1
                    outer.response = _Response(b"", content_length=str(limit + 1))
                    return outer.response

            return _Opener()

    fake = _HugeBodyFake()
    client = BoundedDeribitPublicRpc(opener_factory=fake.factory)
    params = {"currency": "USDC", "kind": "option", "expired": False} if method.endswith("get_instruments") else {}

    with pytest.raises(PublicResponseLimitExceeded):
        client.post(method, params)

    assert fake.calls == 1
    assert len(client.requests) == 1
    assert client.requests[0].body_bytes == 0
    assert client.total_body_bytes == 0
    assert fake.response is not None and fake.response.closed


def test_public_get_request_budget_is_hard_and_does_not_retry() -> None:
    fake = _FakeDeribit()
    client = _client(fake)
    for _ in range(MAX_PUBLIC_GET_REQUESTS):
        client.post("public/get_time")

    with pytest.raises(PublicResponseLimitExceeded, match="request count"):
        client.post("public/get_time")

    assert len(fake.calls) == MAX_PUBLIC_GET_REQUESTS
    assert len(client.requests) == MAX_PUBLIC_GET_REQUESTS


def test_mandatory_evidence_receipt_cannot_be_written_inside_repository(tmp_path: Path) -> None:
    from ov1.runtime.eth_usdc_options_paper import persist_mandatory_receipt

    repository_root = Path(__file__).resolve().parents[1]
    with pytest.raises(ValueError, match="outside the Git repository"):
        persist_mandatory_receipt(
            repository_root / "should-not-be-created.json",
            {"decision": "NO_TRADE"},
            repository_root=repository_root,
        )

    assert not (repository_root / "should-not-be-created.json").exists()
