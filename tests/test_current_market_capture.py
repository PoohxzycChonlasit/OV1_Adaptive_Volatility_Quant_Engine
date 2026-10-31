from __future__ import annotations

import hashlib
import http.client
import json
import socket
import ssl
import time
from collections.abc import Callable
from pathlib import Path
from threading import Event, Thread
from urllib.parse import urlsplit

import pytest

from ov1.market.deribit.current_market_capture import (
    BODY_PACK_MAGIC,
    CaptureBudgetExceeded,
    CaptureError,
    CaptureLimits,
    CaptureStore,
    DuplicateAttempt,
    InvalidAuthorizedRequest,
    _DeadlineHTTPSConnection,
    _DeadlineSocket,
    _set_request_timeout,
    capture_once,
    create_verified_tls_context,
)


class FakeResponse:
    def __init__(
        self,
        *,
        status: int = 200,
        reason: str = "OK",
        body: bytes = b'{"jsonrpc":"2.0","id":1,"result":{"index_price":1.0}}',
        headers: tuple[tuple[str, str], ...] | None = None,
    ) -> None:
        self.status = status
        self.reason = reason
        self._body = body
        self._cursor = 0
        self._headers = headers or (("Content-Length", str(len(body))),)

    def getheaders(self) -> list[tuple[str, str]]:
        return list(self._headers)

    def read(self, amount: int = -1) -> bytes:
        if self._cursor >= len(self._body):
            return b""
        end = len(self._body) if amount < 0 else min(self._cursor + amount, len(self._body))
        chunk = self._body[self._cursor : end]
        self._cursor = end
        return chunk


class FakeConnection:
    def __init__(
        self,
        response: FakeResponse,
        *,
        on_request: Callable[[str, str, bytes | None, dict[str, str]], None] | None = None,
    ) -> None:
        self.response = response
        self.on_request = on_request
        self.request_count = 0
        self.close_count = 0
        self.request_args: tuple[str, str, bytes | None, dict[str, str] | None] | None = None

    def request(
        self,
        method: str,
        path: str,
        body: bytes | None = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        self.request_count += 1
        self.request_args = (method, path, body, headers)
        if self.on_request is not None:
            assert headers is not None
            self.on_request(method, path, body, headers)

    def getresponse(self) -> FakeResponse:
        return self.response

    def close(self) -> None:
        self.close_count += 1


def _store(tmp_path: Path) -> CaptureStore:
    directory = tmp_path / "mission"
    directory.mkdir(parents=True)
    store = CaptureStore(directory)
    store.create()
    return store


def _factory(
    connection: FakeConnection,
    *,
    expected_timeout: float = 20.0,
) -> Callable[[str, ssl.SSLContext, float], FakeConnection]:
    def create(host: str, context: ssl.SSLContext, timeout_seconds: float) -> FakeConnection:
        assert host == "www.deribit.com"
        assert context.verify_mode == ssl.CERT_REQUIRED
        assert context.check_hostname is True
        assert timeout_seconds == expected_timeout
        return connection

    return create


def _rpc_body(
    request_id: int, *, result: object | None = None, error: object | None = None
) -> bytes:
    envelope: dict[str, object] = {"jsonrpc": "2.0", "id": request_id}
    if error is not None:
        envelope["error"] = error
    else:
        envelope["result"] = result
    return json.dumps(envelope, separators=(",", ":")).encode()


def _book_result(instrument_name: str) -> dict[str, object]:
    return {
        "instrument_name": instrument_name,
        "timestamp": 1_792_000_000_000,
        "state": "open",
        "bids": [[0.012, 2.0]],
        "asks": [[0.013, 1.5]],
    }


def _ticker_result(
    instrument_name: str,
    *,
    state: str,
    delivery_price: object = ...,
) -> dict[str, object]:
    result: dict[str, object] = {
        "instrument_name": instrument_name,
        "state": state,
        "timestamp": 1_798_000_000_000,
    }
    if delivery_price is not ...:
        result["delivery_price"] = delivery_price
    return result


def test_tls_context_requires_certificate_and_hostname_verification() -> None:
    context = create_verified_tls_context()
    assert context.verify_mode == ssl.CERT_REQUIRED
    assert context.check_hostname is True


def test_index_route_reserves_before_post_and_persists_exact_body_provenance(
    tmp_path: Path,
) -> None:
    store = _store(tmp_path)
    raw = b'{"jsonrpc":"2.0","id":1,"result":{"index_price":65432.1}}'

    def inspect_reservation(
        method: str, path: str, body: bytes | None, headers: dict[str, str]
    ) -> None:
        records = [json.loads(line) for line in store.ledger_path.read_text().splitlines()]
        assert records[-1]["event"] == "RESERVED"
        assert records[-1]["retry_count"] == 0
        assert records[-1]["redirect_count"] == 0
        assert records[-1]["http_method"] == "POST"
        assert method == "POST"
        assert path == "/api/v2/public/get_index_price"
        assert body is not None
        request_body = json.loads(body)
        assert request_body == {
            "jsonrpc": "2.0",
            "method": "public/get_index_price",
            "params": {"index_name": "btc_usdc"},
            "id": 1,
        }
        assert headers == {
            "Accept": "application/json",
            "Content-Type": "application/json",
        }
        assert records[-1]["host"] == "www.deribit.com"
        assert records[-1]["scheme"] == "https"
        assert records[-1]["path"] == "/api/v2/public/get_index_price"
        assert records[-1]["query"] == ""
        assert records[-1]["url"] == "https://www.deribit.com" + path
        assert records[-1]["request_body_bytes"] == len(body)
        assert records[-1]["request_body_utf8"] == body.decode("utf-8")
        assert records[-1]["request_body_sha256"] == hashlib.sha256(body).hexdigest()
        assert (
            records[-1]["request_sha256"]
            == hashlib.sha256(b"POST\n" + records[-1]["url"].encode() + b"\n" + body).hexdigest()
        )

    connection = FakeConnection(FakeResponse(body=raw), on_request=inspect_reservation)
    result = capture_once(
        store,
        mission_id="OV1_CURRENT_MARKET_ECONOMIC_TRUTH_001",
        method="public/get_index_price",
        params={"index_name": "btc_usdc"},
        request_id=1,
        transport_factory=_factory(connection),  # type: ignore[arg-type]
    )

    assert result.http_status == 200
    assert result.failure_code is None
    assert result.body_complete is True
    assert (
        result.request_body_sha256
        == hashlib.sha256(
            json.dumps(
                {
                    "jsonrpc": "2.0",
                    "method": "public/get_index_price",
                    "params": {"index_name": "btc_usdc"},
                    "id": 1,
                },
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            ).encode("utf-8")
        ).hexdigest()
    )
    assert result.jsonrpc_response_id == 1
    assert result.request_started_at_utc.endswith("Z")
    assert result.response_headers_received_at_utc is not None
    assert result.evidence_available_at_utc is not None
    assert result.url == "https://www.deribit.com/api/v2/public/get_index_price"
    assert result.query == ""
    assert result.jsonrpc_result == {"index_price": 65432.1}
    assert result.jsonrpc_error is None
    assert result.retained_body_bytes == len(raw)
    assert result.retained_body_sha256 == hashlib.sha256(raw).hexdigest()
    assert result.body_pack_offset is not None
    with store.body_pack_path.open("rb") as stream:
        assert stream.read(len(BODY_PACK_MAGIC)) == BODY_PACK_MAGIC
        stream.seek(result.body_pack_offset)
        assert stream.read(result.retained_body_bytes) == raw
    records = [json.loads(line) for line in store.ledger_path.read_text().splitlines()]
    assert [record["event"] for record in records] == ["RESERVED", "RESULT"]
    assert records[-1]["retained_body_sha256"] == result.retained_body_sha256
    assert records[-1]["jsonrpc_outcome"] == "RESULT"
    assert records[-1]["jsonrpc_result_summary"] == {
        "type": "object",
        "field_names": ["index_price"],
    }
    assert records[-1]["evidence_available_at_utc"] == result.evidence_available_at_utc
    assert connection.request_count == 1
    assert connection.close_count == 1


@pytest.mark.parametrize("kind", ["option", "future"])
def test_catalog_routes_use_exact_method_specific_post_body(tmp_path: Path, kind: str) -> None:
    store = _store(tmp_path)
    connection = FakeConnection(FakeResponse(body=_rpc_body(1, result=[])))
    result = capture_once(
        store,
        mission_id="OV1_CURRENT_MARKET_ROUTE_FIX_AND_OBSERVATION_004",
        method="public/get_instruments",
        params={"currency": "USDC", "kind": kind, "expired": False},
        request_id=1,
        transport_factory=_factory(connection),  # type: ignore[arg-type]
    )

    expected_url = "https://www.deribit.com/api/v2/public/get_instruments"
    assert connection.request_args is not None
    method, target, body, headers = connection.request_args
    assert method == "POST"
    assert target == "/api/v2/public/get_instruments"
    assert body is not None
    assert headers == {
        "Accept": "application/json",
        "Content-Type": "application/json",
    }
    request_envelope = json.loads(body)
    assert request_envelope == {
        "jsonrpc": "2.0",
        "method": "public/get_instruments",
        "params": {"currency": "USDC", "kind": kind, "expired": False},
        "id": 1,
    }
    parsed = urlsplit(result.url)
    assert parsed.scheme == "https"
    assert parsed.netloc == "www.deribit.com"
    assert parsed.path == "/api/v2/public/get_instruments"
    assert parsed.query == ""
    assert result.url == expected_url
    assert result.jsonrpc_result == []
    reserved = json.loads(store.ledger_path.read_text().splitlines()[0])
    assert reserved["path"] == parsed.path
    assert reserved["query"] == ""
    assert reserved["url"] == result.url
    assert reserved["request_body_sha256"] == hashlib.sha256(body).hexdigest()
    assert result.jsonrpc_response_id == 1


@pytest.mark.parametrize(
    "instrument_name",
    [
        "BTC_USDC-TESTFIXTURE-OPTION-C",
        "BTC_USDC-TESTFIXTURE-OPTION-P",
        "BTC_USDC-TESTFIXTURE-FUTURE",
    ],
)
def test_order_book_route_uses_exact_metadata_name_and_depth_20(
    tmp_path: Path, instrument_name: str
) -> None:
    store = _store(tmp_path)
    connection = FakeConnection(
        FakeResponse(body=_rpc_body(1, result=_book_result(instrument_name)))
    )
    result = capture_once(
        store,
        mission_id="OV1_CURRENT_MARKET_ROUTE_FIX_AND_OBSERVATION_004",
        method="public/get_order_book",
        params={"instrument_name": instrument_name, "depth": 20},
        request_id=1,
        verified_instrument_names=(instrument_name,),
        transport_factory=_factory(connection),  # type: ignore[arg-type]
    )

    expected_url = "https://www.deribit.com/api/v2/public/get_order_book"
    assert connection.request_args is not None
    method, target, body, headers = connection.request_args
    assert method == "POST"
    assert target == "/api/v2/public/get_order_book"
    assert body is not None
    assert headers == {
        "Accept": "application/json",
        "Content-Type": "application/json",
    }
    assert json.loads(body) == {
        "jsonrpc": "2.0",
        "method": "public/get_order_book",
        "params": {"instrument_name": instrument_name, "depth": 20},
        "id": 1,
    }
    assert result.url == expected_url
    assert result.jsonrpc_result == _book_result(instrument_name)
    assert result.failure_code is None
    assert urlsplit(result.url).query == ""


@pytest.mark.parametrize(
    ("instrument_name", "state", "delivery_price"),
    [
        ("BTC_USDC-27SEP26", "closed", 86249.1),
        ("BTC_USDC-27SEP26", "delivered", 86249.1),
        ("BTC_USDC-27SEP26-84000-C", "archivized", ...),
        ("BTC_USDC-27SEP26-84000-C", "expired", ...),
    ],
)
def test_ticker_route_posts_exact_instrument_and_preserves_state_and_optional_price(
    tmp_path: Path,
    instrument_name: str,
    state: str,
    delivery_price: object,
) -> None:
    store = _store(tmp_path)
    result_value = _ticker_result(instrument_name, state=state, delivery_price=delivery_price)
    raw = _rpc_body(1, result=result_value)

    def inspect_reservation(
        method: str, path: str, body: bytes | None, headers: dict[str, str]
    ) -> None:
        records = [json.loads(line) for line in store.ledger_path.read_text().splitlines()]
        assert records[-1]["event"] == "RESERVED"
        assert records[-1]["retry_count"] == 0
        assert records[-1]["redirect_count"] == 0
        assert records[-1]["http_method"] == "POST"
        assert method == "POST"
        assert path == "/api/v2/public/ticker"
        assert body is not None
        assert json.loads(body) == {
            "jsonrpc": "2.0",
            "method": "public/ticker",
            "params": {"instrument_name": instrument_name},
            "id": 1,
        }
        assert headers == {
            "Accept": "application/json",
            "Content-Type": "application/json",
        }
        assert records[-1]["url"] == "https://www.deribit.com/api/v2/public/ticker"
        assert records[-1]["request_body_sha256"] == hashlib.sha256(body).hexdigest()

    connection = FakeConnection(FakeResponse(body=raw), on_request=inspect_reservation)
    result = capture_once(
        store,
        mission_id="OV1_PSTAR_EXPIRED_TICKER_PROBE_009A",
        method="public/ticker",
        params={"instrument_name": instrument_name},
        request_id=1,
        verified_instrument_names=(
            "BTC_USDC-27SEP26",
            "BTC_USDC-27SEP26-84000-C",
        ),
        limits=CaptureLimits(max_attempts=2),
        transport_factory=_factory(connection),  # type: ignore[arg-type]
    )

    assert result.http_status == 200
    assert result.failure_code is None
    assert result.body_complete is True
    assert result.jsonrpc_response_id == 1
    assert result.jsonrpc_result == result_value
    assert result.jsonrpc_error is None
    assert result.url == "https://www.deribit.com/api/v2/public/ticker"
    assert result.query == ""
    assert result.retained_body_bytes == len(raw)
    assert result.retained_body_sha256 == hashlib.sha256(raw).hexdigest()
    assert result.body_pack_offset is not None
    with store.body_pack_path.open("rb") as stream:
        assert stream.read(len(BODY_PACK_MAGIC)) == BODY_PACK_MAGIC
        stream.seek(result.body_pack_offset)
        assert stream.read(result.retained_body_bytes) == raw
    records = [json.loads(line) for line in store.ledger_path.read_text().splitlines()]
    assert [record["event"] for record in records] == ["RESERVED", "RESULT"]


@pytest.mark.parametrize(
    "result_value",
    [
        None,
        [],
        {"state": "closed", "timestamp": 1_798_000_000_000, "delivery_price": 86249.1},
        {
            "instrument_name": "BTC_USDC-27SEP26-84000-P",
            "state": "delivered",
            "timestamp": 1_798_000_000_000,
        },
        {
            "instrument_name": "BTC_USDC-27SEP26-84000-C",
            "state": "",
            "timestamp": 1_798_000_000_000,
        },
        {
            "instrument_name": "BTC_USDC-27SEP26-84000-C",
            "state": "closed",
            "timestamp": 1_798_000_000_000,
            "delivery_price": 0,
        },
        {
            "instrument_name": "BTC_USDC-27SEP26-84000-C",
            "state": "closed",
            "timestamp": 1_798_000_000_000,
            "delivery_price": -1,
        },
        {
            "instrument_name": "BTC_USDC-27SEP26-84000-C",
            "state": "closed",
            "timestamp": 1_798_000_000_000,
            "delivery_price": "86249.1",
        },
        {"instrument_name": "BTC_USDC-27SEP26-84000-C", "state": "closed"},
        {
            "instrument_name": "BTC_USDC-27SEP26-84000-C",
            "state": "closed",
            "timestamp": 0,
        },
        {
            "instrument_name": "BTC_USDC-27SEP26-84000-C",
            "state": "closed",
            "timestamp": 1.0,
        },
    ],
)
def test_ticker_rejects_missing_mismatched_or_invalid_result(
    tmp_path: Path, result_value: object
) -> None:
    store = _store(tmp_path)
    result = capture_once(
        store,
        mission_id="OV1_PSTAR_EXPIRED_TICKER_PROBE_009A",
        method="public/ticker",
        params={"instrument_name": "BTC_USDC-27SEP26-84000-C"},
        request_id=1,
        verified_instrument_names=("BTC_USDC-27SEP26-84000-C",),
        transport_factory=_factory(
            FakeConnection(FakeResponse(body=_rpc_body(1, result=result_value)))
        ),  # type: ignore[arg-type]
    )
    assert result.failure_code == "JSON_RPC_RESULT_INVALID"
    assert result.jsonrpc_result is None


def test_ticker_accepts_missing_or_null_delivery_price_as_missingness(tmp_path: Path) -> None:
    for label, value in (("absent", ...), ("null", None)):
        store = _store(tmp_path / label)
        result_value = _ticker_result(
            "BTC_USDC-27SEP26-84000-C", state="archivized", delivery_price=value
        )
        result = capture_once(
            store,
            mission_id="OV1_PSTAR_EXPIRED_TICKER_PROBE_009A",
            method="public/ticker",
            params={"instrument_name": "BTC_USDC-27SEP26-84000-C"},
            request_id=1,
            verified_instrument_names=("BTC_USDC-27SEP26-84000-C",),
            transport_factory=_factory(
                FakeConnection(FakeResponse(body=_rpc_body(1, result=result_value)))
            ),  # type: ignore[arg-type]
        )
        assert result.failure_code is None
        assert result.jsonrpc_result == result_value


def test_ticker_rejects_nonfinite_delivery_price(tmp_path: Path) -> None:
    store = _store(tmp_path)
    raw = (
        b'{"jsonrpc":"2.0","id":1,"result":{"instrument_name":"'
        b'BTC_USDC-27SEP26-84000-C","state":"closed","timestamp":1798000000000,"delivery_price":1e400}}'
    )
    result = capture_once(
        store,
        mission_id="OV1_PSTAR_EXPIRED_TICKER_PROBE_009A",
        method="public/ticker",
        params={"instrument_name": "BTC_USDC-27SEP26-84000-C"},
        request_id=1,
        verified_instrument_names=("BTC_USDC-27SEP26-84000-C",),
        transport_factory=_factory(FakeConnection(FakeResponse(body=raw))),  # type: ignore[arg-type]
    )
    assert result.failure_code == "JSON_RPC_RESULT_INVALID"
    assert result.retained_body_sha256 == hashlib.sha256(raw).hexdigest()


def test_ticker_jsonrpc_error_is_preserved_as_error(tmp_path: Path) -> None:
    store = _store(tmp_path)
    error = {"code": 11050, "message": "instrument_not_found"}
    result = capture_once(
        store,
        mission_id="OV1_PSTAR_EXPIRED_TICKER_PROBE_009A",
        method="public/ticker",
        params={"instrument_name": "BTC_USDC-27SEP26-84000-C"},
        request_id=1,
        verified_instrument_names=("BTC_USDC-27SEP26-84000-C",),
        transport_factory=_factory(FakeConnection(FakeResponse(body=_rpc_body(1, error=error)))),  # type: ignore[arg-type]
    )
    assert result.failure_code == "JSON_RPC_ERROR"
    assert result.jsonrpc_result is None
    assert result.jsonrpc_error == error


def test_ticker_rejects_unverified_instrument_before_reservation(tmp_path: Path) -> None:
    store = _store(tmp_path)
    connection = FakeConnection(FakeResponse())
    with pytest.raises(InvalidAuthorizedRequest, match="verified selected instruments"):
        capture_once(
            store,
            mission_id="OV1_PSTAR_EXPIRED_TICKER_PROBE_009A",
            method="public/ticker",
            params={"instrument_name": "BTC_USDC-27SEP26-84000-C"},
            request_id=1,
            transport_factory=_factory(connection),  # type: ignore[arg-type]
        )
    assert connection.request_count == 0
    assert store.ledger_path.read_bytes() == b""


def test_ticker_reservation_cannot_be_replayed(tmp_path: Path) -> None:
    store = _store(tmp_path)
    instrument_name = "BTC_USDC-27SEP26-84000-C"
    connection = FakeConnection(
        FakeResponse(
            body=_rpc_body(
                1,
                result=_ticker_result(instrument_name, state="delivered", delivery_price=86249.1),
            )
        )
    )
    capture_once(
        store,
        mission_id="OV1_PSTAR_EXPIRED_TICKER_PROBE_009A",
        method="public/ticker",
        params={"instrument_name": instrument_name},
        request_id=1,
        verified_instrument_names=(instrument_name,),
        limits=CaptureLimits(max_attempts=2),
        transport_factory=_factory(connection),  # type: ignore[arg-type]
    )
    with pytest.raises(DuplicateAttempt):
        capture_once(
            store,
            mission_id="OV1_PSTAR_EXPIRED_TICKER_PROBE_009A",
            method="public/ticker",
            params={"instrument_name": instrument_name},
            request_id=2,
            verified_instrument_names=(instrument_name,),
            limits=CaptureLimits(max_attempts=2),
            transport_factory=_factory(connection),  # type: ignore[arg-type]
        )
    records = [json.loads(line) for line in store.ledger_path.read_text().splitlines()]
    assert [record["event"] for record in records] == ["RESERVED", "RESULT"]
    assert connection.request_count == 1


def test_unauthorized_method_rejects_before_transport_and_reservation(tmp_path: Path) -> None:
    store = _store(tmp_path)
    connection = FakeConnection(FakeResponse())
    with pytest.raises(InvalidAuthorizedRequest, match="outside the mission allowlist"):
        capture_once(
            store,
            mission_id="OV1_CURRENT_MARKET_ROUTE_FIX_AND_OBSERVATION_004",
            method="private/buy",
            params={"instrument_name": "BTC_USDC-TEST", "amount": 1},
            request_id=1,
            transport_factory=_factory(connection),  # type: ignore[arg-type]
        )
    assert connection.request_count == 0
    assert store.ledger_path.read_bytes() == b""


@pytest.mark.parametrize(
    ("body", "expected_failure"),
    [
        (b"not-json", "JSON_RPC_RESPONSE_INVALID"),
        (b"[]", "JSON_RPC_RESPONSE_INVALID"),
        (
            b'{"jsonrpc":"2.0","id":true,"result":{"index_price":100.0}}',
            "JSON_RPC_RESPONSE_ID_INVALID",
        ),
        (
            b'{"jsonrpc":"2.0","result":{"index_price":100.0}}',
            "JSON_RPC_RESPONSE_ID_MISSING",
        ),
        (
            b'{"jsonrpc":"2.0","id":2,"result":{"index_price":100.0}}',
            "JSON_RPC_RESPONSE_ID_MISMATCH",
        ),
        (
            b'{"jsonrpc":"2.0","id":1.0,"result":{"index_price":100.0}}',
            "JSON_RPC_RESPONSE_ID_INVALID",
        ),
        (
            b'{"jsonrpc":"2.0","id":1,"result":{},"error":{"code":1,"message":"bad"}}',
            "JSON_RPC_RESPONSE_INVALID",
        ),
        (_rpc_body(1, result={"index_price": "100"}), "JSON_RPC_RESULT_INVALID"),
    ],
)
def test_malformed_jsonrpc_responses_are_not_success(
    tmp_path: Path, body: bytes, expected_failure: str
) -> None:
    store = _store(tmp_path)
    result = capture_once(
        store,
        mission_id="OV1_CURRENT_MARKET_ROUTE_FIX_AND_OBSERVATION_004",
        method="public/get_index_price",
        params={"index_name": "btc_usdc"},
        request_id=1,
        transport_factory=_factory(FakeConnection(FakeResponse(body=body))),  # type: ignore[arg-type]
    )
    assert result.failure_code == expected_failure
    assert result.body_complete is True
    assert result.retained_body_sha256 == hashlib.sha256(body).hexdigest()


def test_jsonrpc_response_id_must_match_exact_wire_request_id(
    tmp_path: Path,
) -> None:
    store = _store(tmp_path)
    body = _rpc_body(123, result={"index_price": 65432.1})
    result = capture_once(
        store,
        mission_id="OV1_CURRENT_MARKET_ROUTE_FIX_AND_OBSERVATION_004",
        method="public/get_index_price",
        params={"index_name": "btc_usdc"},
        request_id=1,
        transport_factory=_factory(FakeConnection(FakeResponse(body=body))),  # type: ignore[arg-type]
    )

    assert result.failure_code == "JSON_RPC_RESPONSE_ID_MISMATCH"
    assert result.request_id == 1
    assert result.jsonrpc_response_id == 123
    assert result.jsonrpc_result is None
    assert result.retained_body_sha256 == hashlib.sha256(body).hexdigest()


def test_http_and_jsonrpc_errors_remain_distinguishable(tmp_path: Path) -> None:
    error_body = _rpc_body(1, error={"code": 11050, "message": "bad_request"})
    http_store = _store(tmp_path / "http")
    http_result = capture_once(
        http_store,
        mission_id="OV1_CURRENT_MARKET_ROUTE_FIX_AND_OBSERVATION_004",
        method="public/get_index_price",
        params={"index_name": "btc_usdc"},
        request_id=1,
        transport_factory=_factory(
            FakeConnection(FakeResponse(status=400, reason="Bad Request", body=error_body))
        ),  # type: ignore[arg-type]
    )
    assert http_result.failure_code == "HTTP_STATUS_NOT_OK"
    assert http_result.jsonrpc_error == {"code": 11050, "message": "bad_request"}

    rpc_store = _store(tmp_path / "rpc")
    rpc_result = capture_once(
        rpc_store,
        mission_id="OV1_CURRENT_MARKET_ROUTE_FIX_AND_OBSERVATION_004",
        method="public/get_index_price",
        params={"index_name": "btc_usdc"},
        request_id=1,
        transport_factory=_factory(FakeConnection(FakeResponse(body=error_body))),  # type: ignore[arg-type]
    )
    assert rpc_result.failure_code == "JSON_RPC_ERROR"
    assert rpc_result.jsonrpc_error == {"code": 11050, "message": "bad_request"}
    assert rpc_result.jsonrpc_result is None


def test_expired_mission_deadline_stops_before_request_reservation(tmp_path: Path) -> None:
    store = _store(tmp_path)
    connection = FakeConnection(FakeResponse())
    with pytest.raises(CaptureBudgetExceeded, match="full request timeout allowance"):
        capture_once(
            store,
            mission_id="OV1_MARKET_HTTP_ID_CORRELATION_005",
            method="public/get_index_price",
            params={"index_name": "btc_usdc"},
            request_id=1,
            transport_factory=_factory(connection),  # type: ignore[arg-type]
            mission_deadline_monotonic=time.monotonic() + 10,
        )
    assert connection.request_count == 0
    assert store.ledger_path.read_bytes() == b""


@pytest.mark.parametrize("slow_stage", ["headers", "body"])
def test_absolute_deadline_interrupts_trickling_http_reads(slow_stage: str) -> None:
    client, peer = socket.socketpair()
    deadline = time.monotonic() + 0.16
    bounded_socket = _DeadlineSocket(client, deadline)
    response = http.client.HTTPResponse(bounded_socket)  # type: ignore[arg-type]

    def trickle(payload: bytes) -> None:
        for byte in payload:
            try:
                peer.send(bytes((byte,)))
            except OSError:
                return
            time.sleep(0.025)

    if slow_stage == "body":
        peer.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 10\r\n\r\n")
        worker_payload = b"0123456789"
    else:
        worker_payload = b"HTTP/1.1 200 OK\r\nX-Slow: never-finished"
    worker = Thread(target=trickle, args=(worker_payload,), daemon=True)
    worker.start()
    started = time.monotonic()
    try:
        if slow_stage == "headers":
            with pytest.raises(TimeoutError, match="monotonic deadline"):
                response.begin()
        else:
            response.begin()
            with pytest.raises(TimeoutError, match="monotonic deadline"):
                response.read(10)
        assert time.monotonic() - started < 0.6
    finally:
        response.close()
        bounded_socket.close()
        peer.close()
        worker.join(timeout=1)


def test_connection_close_preserves_response_file_until_body_is_read() -> None:
    client, peer = socket.socketpair()
    bounded_socket = _DeadlineSocket(client, time.monotonic() + 2)
    response = http.client.HTTPResponse(bounded_socket)  # type: ignore[arg-type]
    peer.sendall(b"HTTP/1.1 200 OK\r\nConnection: close\r\nContent-Length: 5\r\n\r\n")
    try:
        response.begin()
        bounded_socket.close()  # http.client closes here for a will-close response
        peer.sendall(b"hello")
        assert response.read(5) == b"hello"
        response.close()
        assert bounded_socket.fileno() == -1
    finally:
        bounded_socket.close()
        peer.close()


def test_capture_deadline_is_installed_before_connection_io() -> None:
    connection = _DeadlineHTTPSConnection(
        "www.deribit.com", timeout=20, context=create_verified_tls_context()
    )
    deadline = time.monotonic() + 1
    _set_request_timeout(
        connection,
        request_deadline_monotonic=deadline,
        maximum_timeout_seconds=20,
    )
    try:
        assert connection._request_deadline_monotonic == deadline
        assert connection.timeout is not None
        assert connection.timeout <= 1
    finally:
        connection.close()


def test_order_book_response_must_match_exact_requested_instrument(tmp_path: Path) -> None:
    requested = "BTC_USDC-TESTFIXTURE-OPTION-C"
    mismatched = "BTC_USDC-TESTFIXTURE-OPTION-P"
    store = _store(tmp_path)
    result = capture_once(
        store,
        mission_id="OV1_CURRENT_MARKET_ROUTE_FIX_AND_OBSERVATION_004",
        method="public/get_order_book",
        params={"instrument_name": requested, "depth": 20},
        request_id=1,
        verified_instrument_names=(requested,),
        transport_factory=_factory(
            FakeConnection(FakeResponse(body=_rpc_body(1, result=_book_result(mismatched))))
        ),  # type: ignore[arg-type]
    )
    assert result.failure_code == "JSON_RPC_RESULT_INVALID"
    assert result.jsonrpc_result is None


def test_http_status_has_precedence_over_content_length_failure_and_no_redirect(
    tmp_path: Path,
) -> None:
    store = _store(tmp_path)
    connection = FakeConnection(
        FakeResponse(
            status=302,
            reason="Found",
            body=b"redirect body",
            headers=(("Location", "https://example.invalid/"), ("Content-Length", "999")),
        )
    )
    result = capture_once(
        store,
        mission_id="OV1_CURRENT_MARKET_ECONOMIC_TRUTH_001",
        method="public/get_index_price",
        params={"index_name": "btc_usdc"},
        request_id=1,
        transport_factory=_factory(connection),  # type: ignore[arg-type]
    )

    assert result.http_status == 302
    assert result.failure_code == "HTTP_STATUS_NOT_OK"
    assert "CONTENT_LENGTH_MISMATCH" in result.failure_details
    assert result.body_complete is False
    assert connection.request_count == 1
    assert connection.close_count == 1
    assert [json.loads(line)["event"] for line in store.ledger_path.read_text().splitlines()] == [
        "RESERVED",
        "RESULT",
    ]


def test_success_with_short_content_length_is_unusable(tmp_path: Path) -> None:
    store = _store(tmp_path)
    connection = FakeConnection(FakeResponse(body=b"{}", headers=(("Content-Length", "5"),)))
    result = capture_once(
        store,
        mission_id="OV1_CURRENT_MARKET_ECONOMIC_TRUTH_001",
        method="public/get_index_price",
        params={"index_name": "btc_usdc"},
        request_id=1,
        transport_factory=_factory(connection),  # type: ignore[arg-type]
    )
    assert result.failure_code == "CONTENT_LENGTH_MISMATCH"
    assert result.body_complete is False


def test_allowlist_rejects_extra_params_and_unverified_instrument_names(tmp_path: Path) -> None:
    store = _store(tmp_path)
    connection = FakeConnection(FakeResponse())
    with pytest.raises(InvalidAuthorizedRequest):
        capture_once(
            store,
            mission_id="OV1_CURRENT_MARKET_ECONOMIC_TRUTH_001",
            method="public/get_index_price",
            params={"index_name": "btc_usdc", "extra": True},
            request_id=1,
            transport_factory=_factory(connection),  # type: ignore[arg-type]
        )
    assert connection.request_count == 0
    assert store.ledger_path.read_bytes() == b""

    with pytest.raises(InvalidAuthorizedRequest):
        capture_once(
            store,
            mission_id="OV1_CURRENT_MARKET_ECONOMIC_TRUTH_001",
            method="public/get_order_book",
            params={"instrument_name": "BTC_USDC-12OCT26-65000-C", "depth": 20},
            request_id=1,
            transport_factory=_factory(connection),  # type: ignore[arg-type]
        )
    assert connection.request_count == 0


def test_outcome_comparison_methods_capture_only_predeclared_requests(tmp_path: Path) -> None:
    store = _store(tmp_path)
    event_result = {
        "continuation": "opaque-token",
        "settlements": [
            {
                "type": "delivery",
                "timestamp": 1790496000123,
                "instrument_name": "BTC_USDC-27SEP26-84000-C",
                "index_price": 83501.44,
            }
        ],
    }
    price_result = {
        "records_total": 1672,
        "data": [{"date": "2026-09-27", "delivery_price": 83501.44}],
    }
    calls = (
        (
            "public/get_last_settlements_by_instrument",
            {
                "instrument_name": "BTC_USDC-27SEP26-84000-C",
                "type": "delivery",
                "count": 2,
                "search_start_timestamp": 1790582400000,
            },
            1,
            "/api/v2/public/get_last_settlements_by_instrument",
            event_result,
        ),
        (
            "public/get_delivery_prices",
            {"index_name": "btc_usdc", "offset": 0, "count": 1000},
            2,
            "/api/v2/public/get_delivery_prices",
            price_result,
        ),
    )

    for method, params, request_id, expected_path, response_value in calls:
        body = _rpc_body(request_id, result=response_value)
        connection = FakeConnection(FakeResponse(body=body))
        result = capture_once(
            store,
            mission_id="OV1_OFFICIAL_OUTCOME_CROSS_ENDPOINT_PROOF_024",
            method=method,
            params=params,
            request_id=request_id,
            limits=CaptureLimits(max_attempts=2),
            transport_factory=_factory(connection),  # type: ignore[arg-type]
        )
        assert result.failure_code is None
        assert result.jsonrpc_result == response_value
        assert result.retained_body_sha256 == hashlib.sha256(body).hexdigest()
        assert connection.request_args is not None
        assert connection.request_args[0] == "POST"
        assert connection.request_args[1] == expected_path
        assert connection.request_count == 1

    assert [json.loads(line)["event"] for line in store.ledger_path.read_text().splitlines()] == [
        "RESERVED",
        "RESULT",
        "RESERVED",
        "RESULT",
    ]


@pytest.mark.parametrize(
    ("method", "params"),
    [
        (
            "public/get_last_settlements_by_instrument",
            {
                "instrument_name": "BTC_USDC-27SEP26-84000-C",
                "type": "delivery",
                "count": 1,
                "search_start_timestamp": 1790582400000,
            },
        ),
        (
            "public/get_delivery_prices",
            {"index_name": "btc_usdc", "offset": 1000, "count": 1000},
        ),
        (
            "public/get_delivery_prices",
            {"index_name": "btc_usdc", "offset": 0, "count": 1000, "extra": True},
        ),
    ],
)
def test_outcome_comparison_rejects_out_of_scope_request_before_network(
    tmp_path: Path, method: str, params: dict[str, object]
) -> None:
    store = _store(tmp_path)
    connection = FakeConnection(FakeResponse())
    with pytest.raises(InvalidAuthorizedRequest):
        capture_once(
            store,
            mission_id="OV1_OFFICIAL_OUTCOME_CROSS_ENDPOINT_PROOF_024",
            method=method,
            params=params,
            request_id=1,
            limits=CaptureLimits(max_attempts=2),
            transport_factory=_factory(connection),  # type: ignore[arg-type]
        )
    assert connection.request_count == 0
    assert store.ledger_path.read_bytes() == b""


def test_oversize_response_retains_only_the_remaining_bounded_prefix(tmp_path: Path) -> None:
    store = _store(tmp_path)
    limits = CaptureLimits(max_body_bytes=4, max_retained_body_bytes=8)
    connection = FakeConnection(FakeResponse(body=b"12345", headers=(("Content-Length", "5"),)))
    result = capture_once(
        store,
        mission_id="OV1_CURRENT_MARKET_ECONOMIC_TRUTH_001",
        method="public/get_index_price",
        params={"index_name": "btc_usdc"},
        request_id=1,
        limits=limits,
        transport_factory=_factory(connection),  # type: ignore[arg-type]
    )
    assert result.failure_code == "RESPONSE_BODY_TOO_LARGE"
    assert result.body_complete is False
    assert result.retained_body_bytes == 4
    assert result.retained_body_sha256 == hashlib.sha256(b"1234").hexdigest()
    assert result.aggregate_retained_bytes == 4


def test_aggregate_budget_stops_before_a_new_request_reservation(tmp_path: Path) -> None:
    store = _store(tmp_path)
    limits = CaptureLimits(max_body_bytes=4, max_retained_body_bytes=4)
    first = FakeConnection(FakeResponse(body=b"1234"))
    capture_once(
        store,
        mission_id="OV1_CURRENT_MARKET_ECONOMIC_TRUTH_001",
        method="public/get_index_price",
        params={"index_name": "btc_usdc"},
        request_id=1,
        limits=limits,
        transport_factory=_factory(first),  # type: ignore[arg-type]
    )
    second = FakeConnection(FakeResponse(body=b"{}"))
    with pytest.raises(CaptureBudgetExceeded):
        capture_once(
            store,
            mission_id="OV1_CURRENT_MARKET_ECONOMIC_TRUTH_001",
            method="public/get_instruments",
            params={"currency": "USDC", "kind": "option", "expired": False},
            request_id=2,
            limits=limits,
            transport_factory=_factory(second),  # type: ignore[arg-type]
        )
    assert second.request_count == 0
    assert len(store.ledger_path.read_text().splitlines()) == 2


def test_duplicate_logical_request_cannot_be_retried(tmp_path: Path) -> None:
    store = _store(tmp_path)
    first = FakeConnection(FakeResponse(body=b"{}"))
    params: dict[str, object] = {"index_name": "btc_usdc"}
    capture_once(
        store,
        mission_id="OV1_CURRENT_MARKET_ECONOMIC_TRUTH_001",
        method="public/get_index_price",
        params=params,
        request_id=1,
        transport_factory=_factory(first),  # type: ignore[arg-type]
    )
    second = FakeConnection(FakeResponse(body=b"{}"))
    with pytest.raises(DuplicateAttempt):
        capture_once(
            store,
            mission_id="OV1_CURRENT_MARKET_ECONOMIC_TRUTH_001",
            method="public/get_index_price",
            params=params,
            request_id=2,
            transport_factory=_factory(second),  # type: ignore[arg-type]
        )
    assert first.request_count == 1
    assert second.request_count == 0
    assert len(store.ledger_path.read_text().splitlines()) == 2


def test_order_book_requires_verified_selected_instrument(tmp_path: Path) -> None:
    store = _store(tmp_path)
    name = "BTC_USDC-TESTFIXTURE-OPTION-C"
    connection = FakeConnection(FakeResponse(body=_rpc_body(1, result=_book_result(name))))
    result = capture_once(
        store,
        mission_id="OV1_CURRENT_MARKET_ECONOMIC_TRUTH_001",
        method="public/get_order_book",
        params={"instrument_name": name, "depth": 20},
        request_id=1,
        verified_instrument_names=(name,),
        transport_factory=_factory(connection),  # type: ignore[arg-type]
    )
    assert result.http_status == 200
    assert connection.request_count == 1


def test_transport_failure_is_recorded_once_without_retry(tmp_path: Path) -> None:
    store = _store(tmp_path)

    class FailingConnection(FakeConnection):
        def request(
            self,
            method: str,
            path: str,
            body: bytes | None = None,
            headers: dict[str, str] | None = None,
        ) -> None:
            self.request_count += 1
            raise OSError("fixture connection failure")

    connection = FailingConnection(FakeResponse())
    result = capture_once(
        store,
        mission_id="OV1_CURRENT_MARKET_ECONOMIC_TRUTH_001",
        method="public/get_index_price",
        params={"index_name": "btc_usdc"},
        request_id=1,
        transport_factory=_factory(connection),  # type: ignore[arg-type]
    )
    assert result.failure_code == "TRANSPORT_ERROR"
    assert result.http_status is None
    assert connection.request_count == 1
    assert [json.loads(line)["event"] for line in store.ledger_path.read_text().splitlines()] == [
        "RESERVED",
        "RESULT",
    ]


def test_unresolved_reservation_blocks_resume_and_next_request(tmp_path: Path) -> None:
    store = _store(tmp_path)
    store.reserve(
        {
            "event": "RESERVED",
            "attempt_id": "01-interrupted",
            "request_identity_sha256": "0" * 64,
            "method": "public/get_index_price",
            "params": {"index_name": "btc_usdc"},
        }
    )
    connection = FakeConnection(FakeResponse(body=b"{}"))
    with pytest.raises(CaptureError, match="prior reservation is unresolved"):
        capture_once(
            store,
            mission_id="OV1_CURRENT_MARKET_ECONOMIC_TRUTH_001",
            method="public/get_instruments",
            params={"currency": "USDC", "kind": "option", "expired": False},
            request_id=2,
            transport_factory=_factory(connection),  # type: ignore[arg-type]
        )
    assert connection.request_count == 0
    assert len(store.ledger_path.read_text().splitlines()) == 1


def test_global_capture_lock_prevents_parallel_request_attempts(tmp_path: Path) -> None:
    first_dir = tmp_path / "first"
    first_dir.mkdir()
    first_store = CaptureStore(first_dir)
    first_store.create()
    second_dir = tmp_path / "second"
    second_dir.mkdir()
    second_store = CaptureStore(second_dir)
    second_store.create()
    started = Event()
    release = Event()

    def hold_request(method: str, path: str, body: bytes | None, headers: dict[str, str]) -> None:
        started.set()
        assert release.wait(timeout=3)

    first_connection = FakeConnection(FakeResponse(body=b"{}"), on_request=hold_request)
    first_results: list[object] = []
    first_thread = Thread(
        target=lambda: first_results.append(
            capture_once(
                first_store,
                mission_id="OV1_CURRENT_MARKET_ECONOMIC_TRUTH_001",
                method="public/get_index_price",
                params={"index_name": "btc_usdc"},
                request_id=1,
                transport_factory=_factory(first_connection),  # type: ignore[arg-type]
            )
        )
    )
    first_thread.start()
    assert started.wait(timeout=2)
    second_connection = FakeConnection(FakeResponse(body=b"{}"))
    try:
        with pytest.raises(CaptureError, match="another request is already in flight"):
            capture_once(
                second_store,
                mission_id="OV1_CURRENT_MARKET_ECONOMIC_TRUTH_001",
                method="public/get_instruments",
                params={"currency": "USDC", "kind": "option", "expired": False},
                request_id=1,
                transport_factory=_factory(second_connection),  # type: ignore[arg-type]
            )
        assert second_store.ledger_path.read_bytes() == b""
        assert second_connection.request_count == 0
    finally:
        release.set()
        first_thread.join(timeout=3)
    assert not first_thread.is_alive()
    assert len(first_results) == 1
