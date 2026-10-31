from __future__ import annotations

import gzip
import hashlib
import http.client
import json
import socket
import time
from pathlib import Path
from threading import Event, Thread
from typing import Any

import pytest

from ov1.market import tardis_recovery as recovery


class SampleResponse:
    def __init__(
        self,
        body: bytes,
        *,
        status: int = 200,
        headers: dict[str, str] | None = None,
        read_error: Exception | None = None,
    ) -> None:
        self.status = status
        self.headers = headers or {
            "Content-Type": "application/json",
            "Content-Encoding": "gzip",
            "Content-Length": str(len(body)),
        }
        self.body = body
        self.offset = 0
        self.read_error = read_error
        self.closed = False
        self.read_bytes = 0
        self.read_calls = 0

    def set_read_timeout(self, _timeout_seconds: float) -> None:
        return None

    def read(self, size: int = -1) -> bytes:
        self.read_calls += 1
        if self.read_error is not None:
            raise self.read_error
        if size < 0:
            size = len(self.body) - self.offset
        chunk = self.body[self.offset : self.offset + size]
        self.offset += len(chunk)
        self.read_bytes += len(chunk)
        return chunk

    def read1(self, size: int = -1) -> bytes:
        return self.read(size)

    def close(self) -> None:
        self.closed = True


def _subscription_record(
    channel: str,
    index_name: str | None = None,
    *,
    price: Any = 83500.25,
    timestamp: Any = 1790845200100,
) -> dict[str, Any]:
    if index_name is None and "." in channel:
        index_name = channel.rsplit(".", 1)[1]
    data: dict[str, Any] = {"price": price, "timestamp": timestamp}
    if index_name is not None:
        data["index_name"] = index_name
    return {
        "jsonrpc": "2.0",
        "method": "subscription",
        "params": {"channel": channel, "data": data},
    }


def _timestamped_line(
    record: dict[str, Any], vendor_local_timestamp: str = "2026-10-01T09:00:00.1000000Z"
) -> str:
    return f"{vendor_local_timestamp} {json.dumps(record, separators=(',', ':'), allow_nan=True)}\n"


def _compressed_ndjson(channel: str) -> bytes:
    return gzip.compress(_timestamped_line(_subscription_record(channel)).encode(), mtime=0)


def _inspect_payload(payload: str | bytes) -> dict[str, Any]:
    decoded = payload.encode() if isinstance(payload, str) else payload
    compressed = gzip.compress(decoded, mtime=0)
    return recovery._inspect_public_index_sample(
        compressed,
        response_status=200,
        headers=[
            {"name": "Content-Type", "value": "application/json"},
            {"name": "Content-Encoding", "value": "gzip"},
        ],
        body_complete=True,
        body_persisted=True,
        read_error=None,
        transport_error=None,
        persistence_error=None,
    )


def _capture(
    tmp_path: Path,
    response: Any,
) -> tuple[recovery.CaptureResult, list[tuple[str, float]], list[recovery.RequestIdentity]]:
    calls: list[tuple[str, float]] = []
    reservations: list[recovery.RequestIdentity] = []

    def transport(url: str, *, timeout: float) -> Any:
        calls.append((url, timeout))
        return response

    result = recovery.capture_public_index_sample(
        "m032-offline-fixture",
        receipt_path=tmp_path / "response.receipt.json",
        body_path=tmp_path / "response.body.bin",
        partial_path=tmp_path / "response.partial.bin",
        reservation_check=reservations.append,
        transport=transport,
    )
    return result, calls, reservations


@pytest.mark.parametrize(
    ("sample_url", "expected_from"),
    [
        (recovery.PUBLIC_INDEX_SAMPLE_URL, "09:00:00.000Z"),
        (recovery.PUBLIC_INDEX_PRE_CUTOFF_SAMPLE_URL, "08:59:00.000Z"),
    ],
    ids=["existing-09-00-route", "new-pre-cutoff-08-59-route"],
)
def test_exact_path_entrypoint_uses_gzip_headers_and_preserves_compressed_hash(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, sample_url: str, expected_from: str
) -> None:
    compressed = _compressed_ndjson("deribit_price_index.btc_usdc")
    response = SampleResponse(compressed)

    class FakeHTTPSConnection:
        instance: FakeHTTPSConnection | None = None

        def __init__(self, host: str, *, timeout: float, context: Any) -> None:
            self.host = host
            self.timeout = timeout
            self.context = context
            self.sock = None
            self.request_args: tuple[str, str] | None = None
            self.request_headers: dict[str, str] = {}
            FakeHTTPSConnection.instance = self

        def request(self, method: str, target: str, *, headers: dict[str, str]) -> None:
            self.request_args = (method, target)
            self.request_headers = headers

        def getresponse(self) -> SampleResponse:
            return response

        def close(self) -> None:
            return None

    monkeypatch.setattr(recovery.http.client, "HTTPSConnection", FakeHTTPSConnection)
    reserved: list[recovery.RequestIdentity] = []
    result = recovery.capture_public_index_sample(
        "m032-default-transport-fixture",
        receipt_path=tmp_path / "response.receipt.json",
        body_path=tmp_path / "response.body.bin",
        partial_path=tmp_path / "response.partial.bin",
        reservation_check=reserved.append,
        sample_url=sample_url,
    )

    fake_connection = FakeHTTPSConnection.instance
    assert fake_connection is not None
    assert fake_connection.host == "api.tardis.dev"
    assert fake_connection.timeout == recovery.SAMPLE_CONNECT_TIMEOUT_SECONDS
    assert fake_connection.request_args == (
        "GET",
        f"/v1/data-feeds/deribit?from=2026-10-01T{expected_from}&"
        "filters=%5B%7B%22channel%22%3A%22deribit_price_index%22%7D%5D&compression=gzip",
    )
    assert fake_connection.request_headers["Accept-Encoding"] == "gzip"
    assert result.body_path is not None
    assert result.body_path.read_bytes() == compressed
    assert result.receipt["body_sha256"] == hashlib.sha256(compressed).hexdigest()
    assert result.receipt["body_bytes_read_by_application"] == len(compressed)
    assert result.receipt["sample_inspection"]["btc_usdc_index_record_count"] == 1
    assert result.receipt["sample_inspection"]["source_sample_confirmed"] is False
    assert len(reserved) == 1


def test_http_200_json_error_payload_is_classified_and_retained(tmp_path: Path) -> None:
    compressed = gzip.compress(b'{"error":{"message":"fixture error"}}', mtime=0)
    result, calls, reservations = _capture(tmp_path, SampleResponse(compressed))

    assert len(calls) == 1
    assert len(reservations) == 1
    assert result.receipt["http_status"] == 200
    assert result.receipt["sample_inspection"]["classification"] == "JSON_ERROR_PAYLOAD"
    assert result.receipt["failure_stage"] == "payload_classification"
    assert result.body_path is not None and result.body_path.read_bytes() == compressed


@pytest.mark.parametrize("content_length", [None, "correct"])
def test_missing_and_correct_content_length_are_read_once(
    tmp_path: Path, content_length: str | None
) -> None:
    compressed = _compressed_ndjson("deribit_price_index.btc_usdc")
    headers = {
        "Content-Type": "application/json",
        "Content-Encoding": "gzip",
    }
    if content_length == "correct":
        headers["Content-Length"] = str(len(compressed))
    response = SampleResponse(compressed, headers=headers)
    result, calls, _ = _capture(tmp_path, response)

    assert len(calls) == 1
    assert response.read_bytes == len(compressed)
    assert result.receipt["body_complete"] is True
    assert result.receipt["body_sha256"] == hashlib.sha256(compressed).hexdigest()


@pytest.mark.parametrize(
    ("compressed", "expected"),
    [
        (
            gzip.compress(b'{"channel":"deribit_price_index"}', mtime=0)[:-4],
            "INVALID_GZIP_CONTENT_ENCODING",
        ),
        (b"not-gzip", "INVALID_GZIP_CONTENT_ENCODING"),
    ],
    ids=["truncated", "malformed"],
)
def test_truncated_and_malformed_gzip_fail_closed(
    tmp_path: Path, compressed: bytes, expected: str
) -> None:
    result, calls, _ = _capture(tmp_path, SampleResponse(compressed))

    assert len(calls) == 1
    assert result.receipt["sample_inspection"]["classification"] == expected
    assert result.receipt["failure_stage"] == "decompression"
    assert result.body_path is not None
    assert result.body_path.read_bytes() == compressed


def test_compressed_cap_is_enforced_without_reading_overflow_byte(tmp_path: Path) -> None:
    raw = b"x" * (recovery.MAX_BOUNDED_SAMPLE_COMPRESSED_BYTES + 1)
    headers = {
        "Content-Type": "application/json",
        "Content-Encoding": "gzip",
        "Content-Length": str(len(raw)),
    }
    response = SampleResponse(raw, headers=headers)
    result, calls, _ = _capture(tmp_path, response)

    assert len(calls) == 1
    assert result.receipt["size_limit_exceeded"] is True
    assert (
        result.receipt["body_bytes_read_by_application"]
        == recovery.MAX_BOUNDED_SAMPLE_COMPRESSED_BYTES
    )
    assert response.read_bytes == recovery.MAX_BOUNDED_SAMPLE_COMPRESSED_BYTES
    assert result.receipt["failure_stage"] == "compressed_body_limit"
    assert result.partial_path is not None
    assert result.partial_path.stat().st_size == recovery.MAX_BOUNDED_SAMPLE_COMPRESSED_BYTES


def test_decompressed_cap_is_enforced_and_raw_body_hash_remains_exact(tmp_path: Path) -> None:
    compressed = gzip.compress(b"z" * (recovery.MAX_BOUNDED_SAMPLE_DECOMPRESSED_BYTES + 1), mtime=0)
    result, calls, _ = _capture(tmp_path, SampleResponse(compressed))

    assert len(calls) == 1
    assert result.receipt["sample_inspection"]["classification"] == "DECOMPRESSED_SIZE_LIMIT"
    assert result.receipt["sample_inspection"]["decompressed_bytes"] is None
    assert result.receipt["failure_stage"] == "decompression"
    assert result.receipt["body_sha256"] == hashlib.sha256(compressed).hexdigest()


def test_continuous_body_trickle_times_out_through_exact_path_entrypoint(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, record_property: pytest.RecordProperty
) -> None:
    timeout = 0.05
    monkeypatch.setattr(recovery, "SAMPLE_TOTAL_TIMEOUT_SECONDS", timeout)
    monkeypatch.setattr(recovery, "SAMPLE_CONNECT_TIMEOUT_SECONDS", timeout)
    client, peer = socket.socketpair()
    client.settimeout(2)
    peer.sendall(
        b"HTTP/1.1 200 OK\r\nConnection: close\r\n"
        b"Content-Type: application/json\r\nContent-Encoding: gzip\r\n"
        b"Content-Length: 100\r\n\r\n"
    )
    response = http.client.HTTPResponse(client)  # type: ignore[arg-type]
    response.begin()
    connection = http.client.HTTPSConnection("localhost")
    wrapped = recovery._HTTPSResponse(response, connection, client)
    transport_ready = Event()

    def trickle() -> None:
        if not transport_ready.wait(timeout=1):
            return
        for byte in range(100):
            try:
                peer.send(bytes((byte,)))
            except OSError:
                return
            time.sleep(0.01)

    calls: list[str] = []

    def transport(url: str, *, timeout: float) -> recovery.ReadableResponse:
        assert timeout == recovery.SAMPLE_CONNECT_TIMEOUT_SECONDS
        calls.append(url)
        transport_ready.set()
        return wrapped

    worker = Thread(target=trickle, daemon=True)
    worker.start()
    started = time.monotonic()
    try:
        result = recovery.capture_public_index_sample(
            "m032-trickle-fixture",
            receipt_path=tmp_path / "response.receipt.json",
            body_path=tmp_path / "response.body.bin",
            partial_path=tmp_path / "response.partial.bin",
            reservation_check=lambda _request: None,
            transport=transport,
        )
        assert time.monotonic() - started < 0.5
        assert len(calls) == 1
        assert result.receipt["failure_stage"] == "response_body_read"
        assert result.receipt["read_error"]["type"] == "TimeoutError"
        assert "Traceback" in result.receipt["read_error"]["traceback"]
        record_property("body_bytes_received", result.receipt["body_bytes_read_by_application"])
        record_property("exception_class", result.receipt["read_error"]["type"])
        record_property("failure_stage", result.receipt["failure_stage"])
        record_property("traceback", result.receipt["read_error"]["traceback"])
        assert (
            result.receipt["body_bytes_read_by_application"]
            == result.receipt["body_bytes_retained"]
        )
        assert result.receipt["body_bytes_read_by_application"] > 0
    finally:
        peer.close()
        worker.join(timeout=1)


def test_continuous_header_trickle_is_interrupted_by_total_deadline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, record_property: pytest.RecordProperty
) -> None:
    timeout = 0.05
    monkeypatch.setattr(recovery, "SAMPLE_TOTAL_TIMEOUT_SECONDS", timeout)
    monkeypatch.setattr(recovery, "SAMPLE_CONNECT_TIMEOUT_SECONDS", timeout)
    client, peer = socket.socketpair()
    client.settimeout(2)
    response_started = Event()
    calls: list[tuple[str, str]] = []

    class LocalHTTPSConnection:
        def __init__(self, host: str, *, timeout: float, context: Any) -> None:
            self.host = host
            self.timeout = timeout
            self.context = context
            self.sock: socket.socket | None = client

        def request(self, method: str, target: str, *, headers: dict[str, str]) -> None:
            calls.append((method, target))
            assert headers["Accept-Encoding"] == "gzip"

        def getresponse(self) -> http.client.HTTPResponse:
            response_started.set()
            response = http.client.HTTPResponse(client)  # type: ignore[arg-type]
            response.begin()
            return response

        def close(self) -> None:
            if self.sock is not None:
                self.sock.close()

    monkeypatch.setattr(recovery.http.client, "HTTPSConnection", LocalHTTPSConnection)

    def trickle_header() -> None:
        if not response_started.wait(timeout=1):
            return
        try:
            peer.sendall(b"HTTP/1.1 200 OK")
            for _ in range(50):
                peer.sendall(b"x")
                time.sleep(0.01)
        except OSError:
            return

    worker = Thread(target=trickle_header, daemon=True)
    worker.start()
    started = time.monotonic()
    try:
        result = recovery.capture_public_index_sample(
            "m032-header-trickle-fixture",
            receipt_path=tmp_path / "response.receipt.json",
            body_path=tmp_path / "response.body.bin",
            partial_path=tmp_path / "response.partial.bin",
            reservation_check=lambda _request: None,
        )
        assert time.monotonic() - started < 0.5
        assert calls == [
            (
                "GET",
                "/v1/data-feeds/deribit?from=2026-10-01T09:00:00.000Z&"
                "filters=%5B%7B%22channel%22%3A%22deribit_price_index%22%7D%5D&compression=gzip",
            )
        ]
        assert result.receipt["http_status"] is None
        assert result.receipt["failure_stage"] == "transport"
        assert result.receipt["transport_error"]["type"] == "TimeoutError"
        assert "Traceback" in result.receipt["transport_error"]["traceback"]
        record_property("body_bytes_received", result.receipt["body_bytes_read_by_application"])
        record_property("exception_class", result.receipt["transport_error"]["type"])
        record_property("failure_stage", result.receipt["failure_stage"])
        record_property("traceback", result.receipt["transport_error"]["traceback"])
    finally:
        peer.close()
        worker.join(timeout=1)


def test_redirect_is_rejected_without_retry_or_second_request(tmp_path: Path) -> None:
    response = SampleResponse(
        b"",
        status=302,
        headers={"Location": "https://example.invalid/redirect", "Content-Length": "0"},
    )
    result, calls, _ = _capture(tmp_path, response)

    assert len(calls) == 1
    assert result.receipt["request"]["redirects_followed"] == 0
    assert result.receipt["request"]["retries"] == 0
    assert result.receipt["sample_inspection"]["classification"] == "REDIRECT_REJECTED"
    assert result.receipt["failure_stage"] == "redirect_rejected"


def test_empty_and_broken_streams_have_stage_and_exception_diagnostics(tmp_path: Path) -> None:
    empty = SampleResponse(
        b"",
        headers={
            "Content-Type": "application/json",
            "Content-Encoding": "gzip",
            "Content-Length": "0",
        },
    )
    empty_result, empty_calls, _ = _capture(tmp_path / "empty", empty)
    broken = SampleResponse(b"ignored", read_error=AttributeError("null response stream"))
    broken_result, broken_calls, _ = _capture(tmp_path / "broken", broken)

    assert len(empty_calls) == len(broken_calls) == 1
    assert empty_result.receipt["sample_inspection"]["classification"] == "EMPTY_RESPONSE"
    assert empty_result.receipt["failure_stage"] == "empty_body"
    assert broken_result.receipt["failure_stage"] == "response_body_read"
    assert broken_result.receipt["read_error"]["type"] == "AttributeError"
    assert "Traceback" in broken_result.receipt["read_error"]["traceback"]


@pytest.mark.parametrize(
    "url",
    [
        "https://evil.invalid/v1/data-feeds/deribit?from=2026-10-01T09:00:00.000Z&filters=%5B%7B%22channel%22%3A%22deribit_price_index%22%7D%5D&compression=gzip",
        recovery.PUBLIC_INDEX_SAMPLE_URL.replace("compression=gzip", "compression=identity"),
        recovery.PUBLIC_INDEX_SAMPLE_URL + "&extra=1",
        recovery.PUBLIC_INDEX_SAMPLE_URL.replace("api.tardis.dev", "user@api.tardis.dev"),
        recovery.PUBLIC_INDEX_PRE_CUTOFF_SAMPLE_URL.replace("08:59:00.000Z", "08:58:00.000Z"),
        recovery.PUBLIC_INDEX_PRE_CUTOFF_SAMPLE_URL.replace(
            "compression=gzip", "compression=identity"
        ),
    ],
    ids=["host", "query-value", "extra-query", "credentials", "other-time", "pre-cutoff-query"],
)
def test_exact_sample_allowlist_rejects_url_changes_before_reservation_or_transport(
    tmp_path: Path, url: str
) -> None:
    calls: list[str] = []
    reservations: list[recovery.RequestIdentity] = []

    def transport(target: str, *, timeout: float) -> SampleResponse:
        calls.append(target)
        return SampleResponse(b"")

    request = recovery.RequestIdentity("bad-url", "GET", url, "public_index_sample")
    with pytest.raises(recovery.TardisCaptureError):
        recovery.capture_get(
            request,
            receipt_path=tmp_path / "bad.receipt.json",
            body_path=tmp_path / "bad.body.bin",
            partial_path=tmp_path / "bad.partial.bin",
            reservation_check=reservations.append,
            transport=transport,
            timeout_seconds=recovery.SAMPLE_TOTAL_TIMEOUT_SECONDS,
            max_body_bytes=recovery.MAX_BOUNDED_SAMPLE_COMPRESSED_BYTES,
        )

    assert calls == []
    assert reservations == []


def test_valid_index_feed_without_btc_usdc_is_response_scoped_only(tmp_path: Path) -> None:
    compressed = _compressed_ndjson("deribit_price_index.eth_usdc")
    result, calls, _ = _capture(tmp_path, SampleResponse(compressed))

    assert len(calls) == 1
    analysis = result.receipt["sample_inspection"]
    assert analysis["classification"] == "VALID_FEED_NO_BTC_USDC_RECORD_IN_THIS_RESPONSE"
    assert analysis["deribit_price_index_record_count"] == 1
    assert analysis["btc_usdc_index_record_count"] == 0
    assert analysis["identity_scope"] == "THIS_RESPONSE_ONLY"
    assert analysis["source_sample_confirmed"] is False


def test_real_schema_nested_btc_usdc_record_is_classified_with_exact_timestamps() -> None:
    local_timestamp = "2026-10-01T09:00:00.5026317Z"
    analysis = _inspect_payload(
        _timestamped_line(
            _subscription_record(
                "deribit_price_index.btc_usdc",
                "btc_usdc",
                price=83513.64,
                timestamp=1790845200490,
            ),
            local_timestamp,
        )
    )

    assert analysis["classification"] == "VALID_FEED_BTC_USDC_RECORD_PRESENT_IN_THIS_RESPONSE"
    assert analysis["btc_usdc_index_record_count"] == 1
    assert analysis["valid_btc_usdc_observation_count"] == 1
    observation = analysis["btc_usdc_observations"][0]
    assert observation["channel"] == "deribit_price_index.btc_usdc"
    assert observation["index_name"] == "btc_usdc"
    assert observation["event_timestamp_epoch_ms"] == 1790845200490
    assert observation["event_timestamp_utc"] == "2026-10-01T09:00:00.490Z"
    assert observation["vendor_local_timestamp"] == local_timestamp
    assert observation["price"] == 83513.64
    assert analysis["source_wide_completeness"] == "UNKNOWN"
    assert analysis["source_sample_confirmed"] is False


def test_base_index_channel_requires_and_accepts_exact_index_name() -> None:
    analysis = _inspect_payload(
        _timestamped_line(_subscription_record("deribit_price_index", "btc_usdc"))
    )

    assert analysis["classification"] == "VALID_FEED_BTC_USDC_RECORD_PRESENT_IN_THIS_RESPONSE"
    assert analysis["btc_usdc_index_record_count"] == 1


def test_malformed_case_variant_of_index_channel_is_rejected() -> None:
    analysis = _inspect_payload(
        _timestamped_line(_subscription_record("DERIBIT_PRICE_INDEX.btc_usdc", "btc_usdc"))
    )

    assert analysis["classification"] == "INVALID_INDEX_RECORDS"
    assert analysis["invalid_index_records"][0]["reason"] == "INVALID_INDEX_CHANNEL"


def test_unrelated_channel_and_channel_free_metadata_are_not_index_records() -> None:
    unrelated = {
        "jsonrpc": "2.0",
        "method": "subscription",
        "params": {"channel": "deribit_book_snapshot.BTC_USDC-27SEP26", "data": {}},
    }
    marker = {"jsonrpc": "2.0", "method": "disconnect", "params": {"type": "disconnect"}}
    analysis = _inspect_payload(_timestamped_line(unrelated) + _timestamped_line(marker))

    assert analysis["classification"] == "VALID_JSON_NDJSON_WITHOUT_INDEX_CHANNEL_RECORDS"
    assert analysis["deribit_price_index_record_count"] == 0
    assert len(analysis["explicit_source_markers"]) == 1


@pytest.mark.parametrize(
    ("channel", "index_name"),
    [
        ("deribit_price_index.eth_usdc", "eth_usdc"),
        ("deribit_price_index.btc_usd", "btc_usd"),
        ("deribit_price_index.drbfix-btc_usdc", "drbfix-btc_usdc"),
    ],
    ids=["eth-usdc", "btc-usd-is-not-btc-usdc", "non-target-hyphenated-index"],
)
def test_other_exact_index_identities_are_not_btc_usdc(channel: str, index_name: str) -> None:
    analysis = _inspect_payload(_timestamped_line(_subscription_record(channel, index_name)))

    assert analysis["classification"] == "VALID_FEED_NO_BTC_USDC_RECORD_IN_THIS_RESPONSE"
    assert analysis["deribit_price_index_record_count"] == 1
    assert analysis["btc_usdc_index_record_count"] == 0
    assert analysis["identity_scope"] == "THIS_RESPONSE_ONLY"


def test_missing_nested_channel_is_rejected_as_ambiguous_identity() -> None:
    record = {
        "jsonrpc": "2.0",
        "method": "subscription",
        "params": {
            "data": {"index_name": "btc_usdc", "price": 83500.0, "timestamp": 1790845200100}
        },
    }
    analysis = _inspect_payload(_timestamped_line(record))

    assert analysis["classification"] == "INVALID_INDEX_RECORDS"
    assert analysis["btc_usdc_index_record_count"] == 0
    assert analysis["invalid_index_records"][0]["reason"] == "MISSING_INDEX_CHANNEL"


def test_missing_nested_index_name_is_rejected() -> None:
    record = _subscription_record("deribit_price_index.btc_usdc")
    record["params"]["data"].pop("index_name")
    analysis = _inspect_payload(_timestamped_line(record))

    assert analysis["classification"] == "INVALID_INDEX_RECORDS"
    assert analysis["btc_usdc_index_record_count"] == 0
    assert analysis["invalid_index_records"][0]["reason"] == "MISSING_INDEX_NAME"


@pytest.mark.parametrize(
    "record_update",
    [
        {
            "params": {
                "channel": "deribit_price_index.btc_usdc",
                "data": {"index_name": "eth_usdc", "price": 83500.0, "timestamp": 1790845200100},
            }
        },
        {"index_name": "eth_usdc"},
    ],
    ids=["dotted-channel-conflict", "root-index-name-conflict"],
)
def test_conflicting_channel_or_index_fields_are_rejected(
    record_update: dict[str, Any],
) -> None:
    record = _subscription_record("deribit_price_index.btc_usdc")
    record.update(record_update)
    analysis = _inspect_payload(_timestamped_line(record))

    assert analysis["classification"] == "INVALID_INDEX_RECORDS"
    assert analysis["valid_btc_usdc_observation_count"] == 0
    assert analysis["invalid_index_records"][0]["reason"] == "CONFLICTING_INDEX_IDENTITY"


@pytest.mark.parametrize("price", [-1, 0, "NaN", None])
def test_nonpositive_or_nonnumeric_prices_are_rejected(price: Any) -> None:
    analysis = _inspect_payload(
        _timestamped_line(_subscription_record("deribit_price_index.btc_usdc", price=price))
    )

    assert analysis["classification"] == "INVALID_INDEX_RECORDS"
    assert analysis["valid_btc_usdc_observation_count"] == 0
    assert analysis["invalid_index_records"][0]["reason"] == "INVALID_INDEX_PRICE"


def test_nonfinite_json_number_is_rejected() -> None:
    line = _timestamped_line(_subscription_record("deribit_price_index.btc_usdc"))
    line = line.replace('"price":83500.25', '"price":1e400')
    analysis = _inspect_payload(line)

    assert analysis["classification"] == "INVALID_INDEX_RECORDS"
    assert analysis["valid_btc_usdc_observation_count"] == 0
    assert analysis["invalid_index_records"][0]["reason"] == "INVALID_INDEX_PRICE"


@pytest.mark.parametrize("missing", ["price", "timestamp"])
def test_missing_index_measurements_are_rejected(missing: str) -> None:
    record = _subscription_record("deribit_price_index.btc_usdc")
    record["params"]["data"].pop(missing)
    analysis = _inspect_payload(_timestamped_line(record))

    assert analysis["classification"] == "INVALID_INDEX_RECORDS"
    assert analysis["valid_btc_usdc_observation_count"] == 0
    assert analysis["invalid_index_records"][0]["reason"] == (
        "INVALID_INDEX_PRICE" if missing == "price" else "INVALID_EVENT_TIMESTAMP"
    )


def test_duplicate_btc_usdc_event_timestamp_is_reported_and_rejected() -> None:
    records = [
        _timestamped_line(
            _subscription_record("deribit_price_index.btc_usdc", timestamp=1790845200100 + offset),
            f"2026-10-01T09:00:00.{100 + index:03d}0000Z",
        )
        for index, offset in enumerate((0, 0))
    ]
    analysis = _inspect_payload("".join(records))

    assert analysis["classification"] == "DUPLICATE_BTC_USDC_EVENT_TIMESTAMP"
    assert analysis["btc_usdc_duplicate_event_timestamp_count"] == 1
    assert analysis["valid_btc_usdc_observation_count"] == 2


def test_btc_usdc_event_order_regression_is_not_sorted_or_hidden() -> None:
    records = [
        _timestamped_line(
            _subscription_record("deribit_price_index.btc_usdc", timestamp=timestamp),
            local_timestamp,
        )
        for timestamp, local_timestamp in (
            (1790845200200, "2026-10-01T09:00:00.2000000Z"),
            (1790845200100, "2026-10-01T09:00:00.3000000Z"),
        )
    ]
    analysis = _inspect_payload("".join(records))

    assert analysis["classification"] == "BTC_USDC_EVENT_TIMESTAMP_ORDER_INVALID"
    assert analysis["btc_usdc_event_timestamp_regression_count"] == 1
    assert [item["event_timestamp_epoch_ms"] for item in analysis["btc_usdc_observations"]] == [
        1790845200200,
        1790845200100,
    ]


def test_vendor_local_timestamp_precision_and_ties_are_preserved() -> None:
    local_timestamp = "2026-10-01T09:00:00.5026317Z"
    records = [
        _timestamped_line(
            _subscription_record("deribit_price_index.btc_usdc", timestamp=timestamp),
            local_timestamp,
        )
        for timestamp in (1790845200100, 1790845200200)
    ]
    analysis = _inspect_payload("".join(records))

    assert analysis["classification"] == "VALID_FEED_BTC_USDC_RECORD_PRESENT_IN_THIS_RESPONSE"
    assert [item["vendor_local_timestamp"] for item in analysis["btc_usdc_observations"]] == [
        local_timestamp,
        local_timestamp,
    ]
    assert analysis["vendor_local_timestamp_adjacent_tie_count"] == 1
    assert analysis["btc_usdc_vendor_local_timestamp_adjacent_tie_count"] == 1


def test_vendor_local_timestamp_regression_is_rejected() -> None:
    records = [
        _timestamped_line(
            _subscription_record("deribit_price_index.btc_usdc", timestamp=timestamp),
            local_timestamp,
        )
        for timestamp, local_timestamp in (
            (1790845200100, "2026-10-01T09:00:00.3000000Z"),
            (1790845200200, "2026-10-01T09:00:00.2000000Z"),
        )
    ]
    analysis = _inspect_payload("".join(records))

    assert analysis["classification"] == "VENDOR_LOCAL_TIMESTAMP_ORDER_INVALID"
    assert analysis["vendor_local_timestamp_regression_count"] == 1


def test_blank_ndjson_line_is_preserved_as_disconnect_marker() -> None:
    line = _timestamped_line(_subscription_record("deribit_price_index.btc_usdc"))
    analysis = _inspect_payload(line + "\n")

    assert analysis["classification"] == "VALID_FEED_BTC_USDC_RECORD_PRESENT_IN_THIS_RESPONSE"
    assert analysis["disconnect_marker_line_numbers"] == [2]
    assert analysis["source_gap_indicators"]["empty_line_disconnect_marker_count"] == 1
    assert analysis["source_gap_indicators"]["cadence_or_missingness_inferred"] is False


def test_empty_and_invalid_ndjson_payloads_fail_closed() -> None:
    empty = _inspect_payload(b"")
    invalid = _inspect_payload("not-json\n")

    assert empty["classification"] == "EMPTY_FEED"
    assert invalid["classification"] == "INVALID_NDJSON_LINE_1"
