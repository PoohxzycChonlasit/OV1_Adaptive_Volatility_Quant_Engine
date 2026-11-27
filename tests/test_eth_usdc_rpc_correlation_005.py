from __future__ import annotations

import hashlib
import io
import json
import threading
from datetime import UTC, datetime, timedelta
from urllib.error import HTTPError
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.request import ProxyHandler, Request, build_opener

import pytest

from ov1.market.deribit.eth_usdc_options import (
    MAX_INVENTORY_BODY_BYTES,
    BoundedDeribitPublicRpc,
    EthUsdcPublicDataError,
    PublicDataAuthorizationExpired,
    PublicResponseLimitExceeded,
)
from ov1.execution.eth_usdc_options_paper import EthUsdcPaperSettings
from tools.ov1_deribit_rpc_correlation_repair_005 import (
    AUTHORIZATION_EXPIRES_AT_UTC,
    MISSION_ID,
    run_rpc_correlation_repair,
)
from tools.ov1_eth_usdc_options_public_paper_cycle_004 import run_public_cycle
from tools.ov1_eth_usdc_options_public_cycle_006 import (
    AUTHORIZATION_EXPIRES_AT_UTC as MISSION_006_EXPIRES_AT_UTC,
    MISSION_ID as MISSION_006_ID,
    run_options_public_cycle_006,
)


NOW = datetime(2026, 11, 4, 12, 0, tzinfo=UTC)


class _Response:
    def __init__(self, body: bytes, *, declared_length: int | None = None):
        self.body = body
        self.position = 0
        self.status = 200
        length = len(body) if declared_length is None else declared_length
        self.headers = {
            "Content-Type": "application/json",
            "Content-Encoding": "identity",
            "Content-Length": str(length),
        }

    def getcode(self) -> int:
        return self.status

    def read(self, size: int = -1) -> bytes:
        if size < 0:
            size = len(self.body) - self.position
        value = self.body[self.position : self.position + size]
        self.position += len(value)
        return value

    def close(self) -> None:
        pass


class _Fixture:
    def __init__(self, build_body):
        self.build_body = build_body
        self.calls = []

    def opener_factory(self, *_handlers):
        outer = self

        class _Opener:
            def open(self, request, timeout: float):
                outer.calls.append(request)
                assert request.get_method() == "POST"
                assert request.headers.get("Content-type") == "application/json"
                assert 0 < timeout <= 30
                payload = json.loads(request.data.decode("utf-8"))
                return outer.build_body(payload)

        return _Opener()


def _jsonrpc(payload: dict[str, object], *, response_id=1, include_id: bool = True) -> bytes:
    result: dict[str, object] = {"jsonrpc": "2.0"}
    if include_id:
        result["id"] = response_id
    result["result"] = {"index_price": "2286.46", "estimated_delivery_price": "2286.46"}
    return json.dumps(result, separators=(",", ":")).encode("utf-8")


def _client(fixture: _Fixture, *, expiry: datetime | None = None) -> BoundedDeribitPublicRpc:
    return BoundedDeribitPublicRpc(
        timeout_seconds=10,
        capture_raw=False,
        authorization_expires_at_utc=expiry,
        opener_factory=fixture.opener_factory,
        clock=lambda: NOW,
    )


def test_post_records_matching_request_and_response_ids_and_hashes() -> None:
    fixture = _Fixture(lambda payload: _Response(_jsonrpc(payload)))
    client = _client(fixture)

    result = client.post("public/get_index_price", {"index_name": "eth_usdc"})

    request = result.request
    sent = json.loads(fixture.calls[0].data.decode("utf-8"))
    params_bytes = b'{"index_name":"eth_usdc"}'
    assert fixture.calls[0].get_method() == "POST"
    assert sent == {
        "id": 1,
        "jsonrpc": "2.0",
        "method": "public/get_index_price",
        "params": {"index_name": "eth_usdc"},
    }
    assert request.http_method == "POST"
    assert request.request_id == 1 and request.request_id_type == "integer"
    assert request.response_id_json == "1" and request.response_id_type == "integer"
    assert request.request_body_bytes == len(fixture.calls[0].data)
    assert request.request_body_sha256 == hashlib.sha256(fixture.calls[0].data).hexdigest()
    assert request.params_sha256 == hashlib.sha256(params_bytes).hexdigest()
    assert request.complete and request.http_status == 200
    summary = json.loads(request.response_summary_json or "{}")
    assert summary["fields"]["index_price"] == {
        "type": "string",
        "value": "2286.46",
        "value_truncated": False,
    }
    assert summary["fields"]["estimated_delivery_price"] == {
        "type": "string",
        "value": "2286.46",
        "value_truncated": False,
    }
    assert result.result == {"index_price": "2286.46", "estimated_delivery_price": "2286.46"}


def test_request_attempt_callback_runs_after_local_validation_and_before_network_open() -> None:
    fixture = _Fixture(lambda payload: _Response(_jsonrpc(payload)))
    client = _client(fixture)
    order: list[str] = []

    def on_attempt(sequence: int, url: str, requested_at_utc: str) -> None:
        order.append("attempt")
        assert sequence == 1
        assert url.endswith("/public/get_index_price")
        assert requested_at_utc.endswith("Z")

    original_factory = fixture.opener_factory

    def observed_factory(*handlers):
        original = original_factory(*handlers)

        class _ObservedOpener:
            def open(self, request, timeout: float):
                order.append("open")
                return original.open(request, timeout)

        return _ObservedOpener()

    client._opener_factory = observed_factory
    client.post(
        "public/get_index_price",
        {"index_name": "eth_usdc"},
        on_request_attempt=on_attempt,
    )
    assert order == ["attempt", "open"]


def test_capture_raw_mode_preserves_bounded_http_error_body_bytes() -> None:
    error_body = b"public response body"

    class _ErrorOpener:
        def open(self, _request, timeout: float):
            del timeout
            raise HTTPError(
                "https://www.deribit.com/api/v2/public/get_index_price",
                403,
                "Forbidden",
                {"Content-Type": "text/plain", "Content-Length": str(len(error_body))},
                io.BytesIO(error_body),
            )

    client = BoundedDeribitPublicRpc(
        capture_raw=True,
        opener_factory=lambda *_handlers: _ErrorOpener(),
        clock=lambda: NOW,
    )
    with pytest.raises(EthUsdcPublicDataError, match="HTTP 403"):
        client.post("public/get_index_price", {"index_name": "eth_usdc"})
    evidence = client.requests[0]
    assert evidence.raw_response_bytes == error_body
    assert evidence.body_sha256 == hashlib.sha256(error_body).hexdigest()


@pytest.mark.parametrize(
    ("response_id", "include_id", "expected_json", "expected_type"),
    [
        (9, True, "9", "integer"),
        (None, False, None, "missing"),
        (None, True, "null", "null"),
        ("1", True, '"1"', "string"),
    ],
)
def test_id_mismatch_missing_null_and_type_mismatch_are_recorded(
    response_id, include_id, expected_json, expected_type
) -> None:
    fixture = _Fixture(
        lambda payload: _Response(_jsonrpc(payload, response_id=response_id, include_id=include_id))
    )
    client = _client(fixture)

    with pytest.raises(EthUsdcPublicDataError, match="response ID"):
        client.post("public/get_index_price", {"index_name": "eth_usdc"})

    evidence = client.requests[0]
    assert len(client.requests) == 1
    assert evidence.complete and evidence.http_status == 200
    assert evidence.request_id == 1
    assert evidence.response_id_json == expected_json
    assert evidence.response_id_type == expected_type
    assert evidence.rejection_reason is not None
    assert (
        json.loads(evidence.response_summary_json or "{}")["fields"]["index_price"]["value"]
        == "2286.46"
    )


def test_http_200_rpc_error_is_rejected_and_receipted() -> None:
    def response(payload):
        body = json.dumps(
            {
                "jsonrpc": "2.0",
                "id": payload["id"],
                "error": {"code": 11050, "message": "bad_request"},
            },
            separators=(",", ":"),
        ).encode()
        return _Response(body)

    fixture = _Fixture(response)
    client = _client(fixture)
    with pytest.raises(EthUsdcPublicDataError, match="contains an error"):
        client.post("public/get_index_price", {"index_name": "eth_usdc"})

    evidence = client.requests[0]
    assert evidence.http_status == 200
    assert evidence.request_id == 1 and evidence.response_id_json == "1"
    assert evidence.rpc_error_code == 11050
    assert evidence.rpc_error_message == "bad_request"


def test_non_eth_index_parameter_is_rejected_before_transport() -> None:
    def response(payload):
        body = json.dumps(
            {
                "jsonrpc": "2.0",
                "id": payload["id"],
                "result": {"index_price": "2286.46", "estimated_delivery_price": "2286.46"},
            },
            separators=(",", ":"),
        ).encode()
        return _Response(body)

    fixture = _Fixture(response)
    client = _client(fixture)
    with pytest.raises(ValueError, match="must name eth_usdc exactly"):
        client.post("public/get_index_price", {"index_name": "btc_usd"})

    assert fixture.calls == []
    assert client.requests == []


def test_explicit_conflicting_index_echo_is_rejected() -> None:
    def response(payload):
        body = json.dumps(
            {
                "jsonrpc": "2.0",
                "id": payload["id"],
                "result": {
                    "index_name": "btc_usd",
                    "index_price": "65000",
                    "estimated_delivery_price": "65000",
                },
            },
            separators=(",", ":"),
        ).encode()
        return _Response(body)

    fixture = _Fixture(response)
    client = _client(fixture)
    with pytest.raises(EthUsdcPublicDataError, match="conflicting index_name"):
        client.post("public/get_index_price", {"index_name": "eth_usdc"})

    assert client.requests[0].rejection_reason == "index result contains a conflicting index_name"


def test_official_index_result_schema_does_not_require_index_name_echo() -> None:
    fixture = _Fixture(lambda payload: _Response(_jsonrpc(payload)))
    client = _client(fixture)

    response = client.post("public/get_index_price", {"index_name": "eth_usdc"})

    assert response.result == {"index_price": "2286.46", "estimated_delivery_price": "2286.46"}
    assert response.request.params == {"index_name": "eth_usdc"}


def test_index_result_requires_documented_estimated_delivery_price() -> None:
    def response(payload):
        body = json.dumps(
            {"jsonrpc": "2.0", "id": payload["id"], "result": {"index_price": "2286.46"}},
            separators=(",", ":"),
        ).encode()
        return _Response(body)

    fixture = _Fixture(response)
    client = _client(fixture)
    with pytest.raises(EthUsdcPublicDataError, match="estimated delivery price"):
        client.post("public/get_index_price", {"index_name": "eth_usdc"})
    assert client.requests[0].complete


@pytest.mark.parametrize(
    ("index_price", "delivery_price"),
    [("NaN", "10"), ("Infinity", "10"), ("not-a-number", "10"), ("10", "-Infinity")],
)
def test_malformed_or_nonfinite_index_prices_are_rejected(
    index_price: str, delivery_price: str
) -> None:
    def response(payload):
        body = json.dumps(
            {
                "jsonrpc": "2.0",
                "id": payload["id"],
                "result": {
                    "index_price": index_price,
                    "estimated_delivery_price": delivery_price,
                },
            },
            separators=(",", ":"),
        ).encode()
        return _Response(body)

    fixture = _Fixture(response)
    client = _client(fixture)
    with pytest.raises(EthUsdcPublicDataError, match="finite and positive|not a decimal"):
        client.post("public/get_index_price", {"index_name": "eth_usdc"})
    assert len(client.requests) == 1
    assert client.requests[0].complete
    assert client.requests[0].response_summary_json is not None


def test_inventory_result_outside_exact_filters_is_rejected() -> None:
    row = {"kind": "option", "settlement_currency": "BTC"}

    def response(payload):
        return _Response(
            json.dumps({"jsonrpc": "2.0", "id": payload["id"], "result": [row]}).encode()
        )

    fixture = _Fixture(response)
    client = _client(fixture)
    with pytest.raises(EthUsdcPublicDataError, match="outside its exact kind and USDC filters"):
        client.post(
            "public/get_instruments", {"currency": "USDC", "kind": "option", "expired": False}
        )

    assert len(client.requests) == 1
    assert client.requests[0].params == {"currency": "USDC", "kind": "option", "expired": False}


def test_exact_usdc_future_inventory_and_dated_future_book_are_supported() -> None:
    future_name = "ETH_USDC-10NOV26"

    def response(payload):
        if payload["method"] == "public/get_instruments":
            result = [
                {
                    "instrument_name": future_name,
                    "kind": "future",
                    "settlement_currency": "USDC",
                }
            ]
        else:
            result = {"instrument_name": future_name, "timestamp": 1_794_195_000_000}
        return _Response(
            json.dumps({"jsonrpc": "2.0", "id": payload["id"], "result": result}).encode()
        )

    client = BoundedDeribitPublicRpc(
        capture_raw=True,
        max_request_count=2,
        opener_factory=_Fixture(response).opener_factory,
        clock=lambda: NOW,
    )
    inventory = client.post(
        "public/get_instruments",
        {"currency": "USDC", "kind": "future", "expired": False},
    )
    book = client.post(
        "public/get_order_book",
        {"instrument_name": future_name, "depth": 5},
    )

    assert inventory.result[0]["kind"] == "future"
    assert book.result["instrument_name"] == future_name
    assert book.raw_body is not None
    assert len(client.requests) == 2
    with pytest.raises(
        PublicResponseLimitExceeded,
        match="maximum configured public RPC request count",
    ):
        client.post("public/get_time", {})
    assert len(client.requests) == 2


def test_future_inventory_and_order_book_remain_strictly_scoped() -> None:
    fixture = _Fixture(lambda payload: _Response(_jsonrpc(payload)))
    client = _client(fixture)

    with pytest.raises(ValueError, match="exact option/future kind"):
        client.post("public/get_instruments", {"currency": "USDC", "kind": "any", "expired": False})
    with pytest.raises(ValueError, match="dated ETH_USDC option or future"):
        client.post("public/get_order_book", {"instrument_name": "ETH_USDC-PERPETUAL", "depth": 5})
    assert fixture.calls == []


def test_truncated_response_is_not_accepted() -> None:
    fixture = _Fixture(
        lambda payload: _Response(_jsonrpc(payload), declared_length=len(_jsonrpc(payload)) + 5)
    )
    client = _client(fixture)

    with pytest.raises(EthUsdcPublicDataError, match="ended before Content-Length"):
        client.post("public/get_index_price", {"index_name": "eth_usdc"})

    evidence = client.requests[0]
    assert not evidence.complete
    assert evidence.body_bytes > 0
    assert evidence.body_sha256 is not None
    assert evidence.response_id_json is None


def test_oversized_inventory_is_rejected_before_body_read() -> None:
    fixture = _Fixture(
        lambda _payload: _Response(b"", declared_length=MAX_INVENTORY_BODY_BYTES + 1)
    )
    client = _client(fixture)

    with pytest.raises(EthUsdcPublicDataError, match="declared response body exceeds its byte cap"):
        client.post(
            "public/get_instruments", {"currency": "USDC", "kind": "option", "expired": False}
        )

    assert len(client.requests) == 1
    assert client.requests[0].body_bytes == 0
    assert client.total_body_bytes == 0


def test_expired_mission_authorization_blocks_before_transport() -> None:
    fixture = _Fixture(lambda payload: _Response(_jsonrpc(payload)))
    client = _client(fixture, expiry=NOW)

    with pytest.raises(PublicDataAuthorizationExpired):
        client.post("public/get_index_price", {"index_name": "eth_usdc"})

    assert fixture.calls == []
    assert client.requests == []


def test_stdlib_transmits_get_json_body_over_loopback() -> None:
    captured: dict[str, object] = {}

    class _Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            length = int(self.headers.get("Content-Length", "0"))
            captured["method"] = self.command
            captured["path"] = self.path
            captured["content_type"] = self.headers.get("Content-Type")
            captured["content_length"] = length
            captured["body"] = self.rfile.read(length)
            response_body = b'{"jsonrpc":"2.0","id":2,"result":[]}'
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(response_body)))
            self.end_headers()
            self.wfile.write(response_body)

        def log_message(self, *_args) -> None:
            return

    server = HTTPServer(("127.0.0.1", 0), _Handler)
    server.timeout = 3
    body = json.dumps(
        {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "public/get_instruments",
            "params": {"currency": "USDC", "kind": "option", "expired": False},
        },
        sort_keys=True,
        separators=(",", ":"),
    ).encode()
    request = Request(
        f"http://127.0.0.1:{server.server_port}/api/v2/public/get_instruments",
        data=body,
        headers={"Content-Type": "application/json", "Accept-Encoding": "identity"},
        method="GET",
    )
    worker = threading.Thread(target=server.handle_request, daemon=True)
    worker.start()
    try:
        response = build_opener(ProxyHandler({})).open(request, timeout=3)
        response.read()
        worker.join(timeout=3)
    finally:
        server.server_close()

    assert captured["method"] == "GET"
    assert captured["path"] == "/api/v2/public/get_instruments"
    assert captured["content_type"] == "application/json"
    assert captured["content_length"] == len(body)
    assert captured["body"] == body
    assert json.loads(captured["body"])["params"] == {
        "currency": "USDC",
        "kind": "option",
        "expired": False,
    }


_CYCLE_EXPIRY_MS = int(datetime(2026, 11, 6, 8, 0, tzinfo=UTC).timestamp() * 1000)


def _cycle_instrument_row() -> dict[str, object]:
    return {
        "instrument_name": "ETH_USDC-6NOV26-2420-C",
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
        "expiration_timestamp": _CYCLE_EXPIRY_MS,
        "contract_size": "1",
        "min_trade_amount": "0.1",
        "tick_size": "0.2",
        "tick_size_steps": [{"above_price": "50", "tick_size": "1"}],
        "taker_commission": "0.0003",
    }


class _PaperCycleFixture:
    def __init__(self, *, fail_probe: bool = False, http_fail_probe: bool = False):
        self.fail_probe = fail_probe
        self.http_fail_probe = http_fail_probe
        self.calls: list[str] = []
        self.request_payloads: list[dict[str, object]] = []
        self.freeze_path: Path | None = None
        self.request_bodies: list[bytes] = []

    def opener_factory(self, *_handlers):
        outer = self

        class _Opener:
            def open(self, request, timeout: float):
                assert request.get_method() == "POST"
                assert request.headers.get("Content-type") == "application/json"
                assert 0 < timeout <= 30
                payload = json.loads(request.data.decode("utf-8"))
                outer.calls.append(payload["method"].removeprefix("public/"))
                outer.request_payloads.append(payload)
                outer.request_bodies.append(request.data)
                method = payload["method"]
                if outer.http_fail_probe and len(outer.calls) == 1:
                    raise HTTPError(
                        request.full_url,
                        403,
                        "Forbidden",
                        {"Content-Type": "application/json"},
                        None,
                    )
                if method == "public/get_index_price":
                    result: object = {
                        "index_price": "2286.46",
                        "estimated_delivery_price": "2286.46",
                    }
                elif method == "public/get_instruments":
                    result = [_cycle_instrument_row()]
                elif method == "public/get_time":
                    result = int(datetime.now(UTC).timestamp() * 1000)
                elif method == "public/get_instrument":
                    assert outer.freeze_path is not None and outer.freeze_path.exists()
                    result = _cycle_instrument_row()
                elif method == "public/get_order_book":
                    assert outer.freeze_path is not None and outer.freeze_path.exists()
                    result = {
                        "instrument_name": "ETH_USDC-6NOV26-2420-C",
                        "state": "open",
                        "timestamp": int(datetime.now(UTC).timestamp() * 1000),
                        "change_id": 12345,
                        "bids": [["3.0", "1"]],
                        "asks": [["3.8", "1"]],
                        "best_bid_price": "3.0",
                        "best_ask_price": "3.8",
                    }
                else:
                    raise AssertionError(f"unexpected public method: {method}")
                response_id = (
                    payload["id"] + 1
                    if outer.fail_probe and len(outer.calls) == 1
                    else payload["id"]
                )
                server_time_us = int(datetime.now(UTC).timestamp() * 1_000_000)
                body = json.dumps(
                    {
                        "jsonrpc": "2.0",
                        "id": response_id,
                        "result": result,
                        "usIn": server_time_us,
                        "usOut": server_time_us + 100,
                    },
                    separators=(",", ":"),
                ).encode()
                return _Response(body)

        return _Opener()


def _cycle_client(
    fixture: _PaperCycleFixture,
    *,
    prior_request_count: int = 0,
    prior_response_body_bytes: int = 0,
    authorization_expires_at_utc: datetime = AUTHORIZATION_EXPIRES_AT_UTC,
) -> BoundedDeribitPublicRpc:
    return BoundedDeribitPublicRpc(
        timeout_seconds=10,
        capture_raw=False,
        prior_request_count=prior_request_count,
        prior_response_body_bytes=prior_response_body_bytes,
        authorization_expires_at_utc=authorization_expires_at_utc,
        opener_factory=fixture.opener_factory,
        clock=lambda: datetime.now(UTC),
    )


def test_failed_mission_005_probe_persists_stop_and_never_requests_inventory(
    tmp_path: Path,
) -> None:
    output_dir = tmp_path / "rpc-005-probe-failed"
    fixture = _PaperCycleFixture(fail_probe=True)

    result = run_rpc_correlation_repair(
        output_dir,
        settings=EthUsdcPaperSettings(),
        owner_authorization_confirmed=True,
        explicit_probe_invocation=True,
        probe_client=_cycle_client(fixture),
        cycle_client_factory=lambda count, byte_count: _cycle_client(
            fixture,
            prior_request_count=count,
            prior_response_body_bytes=byte_count,
        ),
        now_utc=datetime.now(UTC),
    )

    assert result["mission_id"] == MISSION_ID
    assert result["disposition"] == "BLOCKED_PROBE_FAILED_NO_FURTHER_REQUESTS"
    assert result["request_count"] == 1
    assert result["inventory_requested"] is False
    assert result["paper_cycle_started"] is False
    assert fixture.calls == ["get_index_price"]
    assert result["probe_request"]["http_status"] == 200
    assert result["probe_request"]["body_complete"] is True
    assert result["probe_request"]["response_id_json"] == "2"
    assert "response ID" in result["probe_request"]["rejection_reason"]
    assert (output_dir / "stop-receipt.json").is_file()
    assert (output_dir / "SHA256SUMS.txt").is_file()
    assert not (output_dir / "paper-cycle").exists()


def test_http_entitlement_failure_is_recorded_and_stops_without_inventory(tmp_path: Path) -> None:
    output_dir = tmp_path / "rpc-005-http-failed"
    fixture = _PaperCycleFixture(http_fail_probe=True)

    result = run_rpc_correlation_repair(
        output_dir,
        settings=EthUsdcPaperSettings(),
        owner_authorization_confirmed=True,
        explicit_probe_invocation=True,
        probe_client=_cycle_client(fixture),
        now_utc=datetime.now(UTC),
    )

    assert result["disposition"] == "BLOCKED_PROBE_FAILED_NO_FURTHER_REQUESTS"
    assert result["request_count"] == 1
    assert fixture.calls == ["get_index_price"]
    assert result["probe_request"]["http_status"] == 403
    assert result["probe_request"]["error_code"] == "HTTP_ERROR"
    assert result["probe_request"]["rejection_reason"].startswith("HTTP 403 Forbidden")
    assert result["probe_request"]["body_complete"] is False


def test_successful_mission_005_probe_runs_only_the_existing_no_trade_cycle(tmp_path: Path) -> None:
    output_dir = tmp_path / "rpc-005-success"
    fixture = _PaperCycleFixture()
    fixture.freeze_path = output_dir / "paper-cycle" / "candidate-freeze.json"
    reservation_path = (
        Path(__file__).resolve().parents[1]
        / "evidence/OV1-001/OV1_ETH_USDC_OPTIONS_PAPER_LIFECYCLE_003/MISSION_RECEIPT.json"
    )
    reservation_hash = hashlib.sha256(reservation_path.read_bytes()).hexdigest()

    result = run_rpc_correlation_repair(
        output_dir,
        settings=EthUsdcPaperSettings(),
        owner_authorization_confirmed=True,
        explicit_probe_invocation=True,
        probe_client=_cycle_client(fixture),
        cycle_client_factory=lambda count, byte_count: _cycle_client(
            fixture,
            prior_request_count=count,
            prior_response_body_bytes=byte_count,
        ),
        now_utc=datetime.now(UTC),
    )

    assert result["disposition"] == "RPC_CORRELATION_VERIFIED_OPTIONS_PUBLIC_CYCLE_VERIFIED"
    assert result["root_cause"]["status"] == "UNKNOWN"
    assert result["probe"]["verified_index_price_usdc_per_eth"] == "2286.46"
    assert result["probe"]["request_id"] == 1
    assert result["probe"]["response_id_json"] == "1"
    assert result["paper_cycle"]["decision"] == "NO_TRADE"
    assert result["paper_cycle"]["paper_fill_count"] == 0
    assert result["paper_cycle"]["paper_accounting"]["cash_usdc"] == "100"
    assert result["paper_cycle"]["paper_accounting"]["position_quantity_eth"] == "0"
    assert result["paper_cycle"]["paper_accounting"]["realized_pnl_usdc"] == "0"
    assert result["paper_cycle"]["paper_accounting"]["fees_paid_usdc"] == "0"
    assert result["paper_cycle"]["fee_scenario"]["effective_fee_status"] == "UNKNOWN"
    assert result["resource_usage"]["request_count"] == 7
    assert result["resource_usage"]["inventory_response_body_bytes"] < MAX_INVENTORY_BODY_BYTES
    assert result["resource_usage"]["response_body_bytes"] == sum(
        receipt["body_bytes"] for receipt in result["requests"]
    )
    assert [payload["id"] for payload in fixture.request_payloads] == list(range(1, 8))
    assert [payload["method"] for payload in fixture.request_payloads] == [
        "public/get_index_price",
        "public/get_instruments",
        "public/get_index_price",
        "public/get_time",
        "public/get_instrument",
        "public/get_order_book",
        "public/get_time",
    ]
    assert all(payload["jsonrpc"] == "2.0" for payload in fixture.request_payloads)
    frozen = json.loads(fixture.freeze_path.read_text(encoding="utf-8"))
    assert frozen["mission_id"] == MISSION_ID
    assert frozen["option_price_inspected_before_freeze"] is False
    assert hashlib.sha256(reservation_path.read_bytes()).hexdigest() == reservation_hash
    assert result["private_api_calls"] == 0
    assert result["exchange_order_attempts"] == 0
    assert result["paid_spend_usd"] == "0"
    assert result["git_writes"] is False
    assert (output_dir / "summary.json").is_file()
    assert (output_dir / "report.md").is_file()
    assert (output_dir / "SHA256SUMS.txt").is_file()


def test_mission_005_expiry_blocks_before_output_and_public_request(tmp_path: Path) -> None:
    output_dir = tmp_path / "rpc-005-expired"
    fixture = _PaperCycleFixture()
    with pytest.raises(ValueError, match="authorization expired"):
        run_rpc_correlation_repair(
            output_dir,
            settings=EthUsdcPaperSettings(),
            owner_authorization_confirmed=True,
            explicit_probe_invocation=True,
            probe_client=_cycle_client(fixture),
            now_utc=AUTHORIZATION_EXPIRES_AT_UTC,
        )
    assert fixture.calls == []
    assert not output_dir.exists()


def test_mission_006_runs_probe_before_existing_no_trade_cycle_with_seven_requests(
    tmp_path: Path,
) -> None:
    output_dir = tmp_path / "public-cycle-006"
    fixture = _PaperCycleFixture()
    fixture.freeze_path = output_dir / "paper-cycle" / "candidate-freeze.json"

    result = run_options_public_cycle_006(
        output_dir,
        settings=EthUsdcPaperSettings(),
        owner_authorization_confirmed=True,
        explicit_probe_invocation=True,
        probe_client=_cycle_client(
            fixture,
            authorization_expires_at_utc=MISSION_006_EXPIRES_AT_UTC,
        ),
        cycle_client_factory=lambda count, byte_count: _cycle_client(
            fixture,
            prior_request_count=count,
            prior_response_body_bytes=byte_count,
            authorization_expires_at_utc=MISSION_006_EXPIRES_AT_UTC,
        ),
        now_utc=NOW,
    )

    assert result["mission_id"] == MISSION_006_ID
    assert result["disposition"] == "RPC_CORRELATION_VERIFIED_OPTIONS_PUBLIC_CYCLE_VERIFIED"
    assert result["probe"]["request_id"] == 1
    assert result["probe"]["response_id_json"] == "1"
    assert result["probe"]["response_field_summary_json"]
    fields = json.loads(result["probe"]["response_field_summary_json"])["fields"]
    assert fields["index_price"]["value"] == "2286.46"
    assert fields["estimated_delivery_price"]["value"] == "2286.46"
    assert result["paper_cycle"]["decision"] == "NO_TRADE"
    assert result["paper_cycle"]["paper_fill_count"] == 0
    assert result["paper_cycle"]["paper_accounting"]["cash_usdc"] == "100"
    assert result["resource_usage"]["request_count"] == 7
    assert result["resource_usage"]["response_body_bytes"] == sum(
        receipt["body_bytes"] for receipt in result["requests"]
    )
    assert [payload["id"] for payload in fixture.request_payloads] == list(range(1, 8))
    assert fixture.request_payloads[0]["params"] == {"index_name": "eth_usdc"}
    assert all(payload["jsonrpc"] == "2.0" for payload in fixture.request_payloads)
    assert fixture.calls == [
        "get_index_price",
        "get_instruments",
        "get_index_price",
        "get_time",
        "get_instrument",
        "get_order_book",
        "get_time",
    ]
    assert result["private_api_calls"] == 0
    assert result["exchange_order_attempts"] == 0
    assert result["paid_spend_usd"] == "0"
    frozen = json.loads(fixture.freeze_path.read_text(encoding="utf-8"))
    assert frozen["mission_id"] == MISSION_006_ID
    assert frozen["option_price_inspected_before_freeze"] is False


def test_mission_006_probe_environment_gate_and_expiry_block_before_request(tmp_path: Path) -> None:
    fixture = _PaperCycleFixture()
    enabled_output = tmp_path / "probe-enabled"
    with pytest.raises(ValueError, match="engineering-probe environment gate"):
        run_options_public_cycle_006(
            enabled_output,
            settings=EthUsdcPaperSettings(probe_enabled=True),
            owner_authorization_confirmed=True,
            explicit_probe_invocation=True,
            probe_client=_cycle_client(
                fixture,
                authorization_expires_at_utc=MISSION_006_EXPIRES_AT_UTC,
            ),
            now_utc=NOW,
        )
    assert fixture.calls == []
    assert not enabled_output.exists()

    expired_output = tmp_path / "expired"
    with pytest.raises(ValueError, match="authorization expired"):
        run_options_public_cycle_006(
            expired_output,
            settings=EthUsdcPaperSettings(),
            owner_authorization_confirmed=True,
            explicit_probe_invocation=True,
            probe_client=_cycle_client(
                fixture,
                authorization_expires_at_utc=MISSION_006_EXPIRES_AT_UTC,
            ),
            now_utc=MISSION_006_EXPIRES_AT_UTC,
        )
    assert fixture.calls == []
    assert not expired_output.exists()


def test_mission_006_rejects_fabricated_or_nonfinite_prior_probe_summary(tmp_path: Path) -> None:
    fixture = _PaperCycleFixture()
    output_dir = tmp_path / "invalid-prior-probe"
    receipt = {
        "sequence": 1,
        "method": "public/get_index_price",
        "http_method": "POST",
        "params": {"index_name": "eth_usdc"},
        "params_sha256": hashlib.sha256(b'{"index_name":"eth_usdc"}').hexdigest(),
        "request_url": "https://www.deribit.com/api/v2/public/get_index_price",
        "request_id": 1,
        "request_id_type": "integer",
        "response_id_json": "1",
        "response_id_type": "integer",
        "response_jsonrpc": "2.0",
        "requested_at_utc": "2026-11-04T12:00:00.000000Z",
        "received_at_utc": "2026-11-04T12:00:00.100000Z",
        "http_status": 200,
        "request_body_bytes": 64,
        "request_body_sha256": "a" * 64,
        "body_bytes": 100,
        "body_complete": True,
        "body_sha256": "b" * 64,
        "content_type": "application/json",
        "content_encoding": "identity",
        "retry_count": 0,
        "redirect_followed": False,
        "error_code": None,
        "rpc_error_code": None,
        "rpc_error_message": None,
        "rejection_reason": None,
        "response_summary_json": json.dumps(
            {
                "result_type": "object",
                "field_count": 2,
                "fields": {
                    "index_price": {"type": "string", "value": "NaN", "value_truncated": False},
                    "estimated_delivery_price": {
                        "type": "string",
                        "value": "10",
                        "value_truncated": False,
                    },
                },
                "fields_omitted": 0,
            },
            sort_keys=True,
            separators=(",", ":"),
        ),
    }

    with pytest.raises(ValueError, match="complete correlated public POST"):
        run_public_cycle(
            output_dir,
            settings=EthUsdcPaperSettings(),
            owner_authorization_confirmed=True,
            prior_request_receipts=(receipt,),
            mission_id=MISSION_006_ID,
            authorization_expires_at_utc=MISSION_006_EXPIRES_AT_UTC,
            client=_cycle_client(
                fixture,
                prior_request_count=1,
                prior_response_body_bytes=100,
                authorization_expires_at_utc=MISSION_006_EXPIRES_AT_UTC,
            ),
            now_utc=NOW,
        )
    assert fixture.calls == []
    assert not output_dir.exists()
