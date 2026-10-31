from __future__ import annotations

import gzip
import hashlib
import http.client
import socket
import time
from pathlib import Path
from threading import Event, Thread
from typing import Any

import pytest

from ov1.market import tardis_recovery as recovery


class FakeResponse:
    def __init__(
        self,
        status: int = 200,
        headers: dict[str, str] | None = None,
        body: bytes = b"{}",
        *,
        fail_after: int | None = None,
        read_error: Exception | None = None,
        close_error: Exception | None = None,
    ) -> None:
        self.status = status
        self.headers = headers or {"Date": "Thu, 01 Oct 2026 00:00:00 GMT"}
        self._body = body
        self._read = 0
        self.fail_after = fail_after
        self.read_error = read_error
        self.close_error = close_error
        self.closed = False
        self.read_calls = 0
        self.max_read_size = 0
        self.read_timeouts: list[float] = []

    def set_read_timeout(self, timeout_seconds: float) -> None:
        self.read_timeouts.append(timeout_seconds)

    def read(self, size: int = -1) -> bytes:
        self.read_calls += 1
        self.max_read_size = max(self.max_read_size, size)
        if self.read_error is not None:
            raise self.read_error
        if self.fail_after is not None and self._read >= self.fail_after:
            raise TimeoutError("fixture transport read timed out")
        if not self._body:
            return b""
        if size < 0:
            size = len(self._body)
        if self.fail_after is not None:
            size = min(size, self.fail_after - self._read)
        chunk, self._body = self._body[:size], self._body[size:]
        self._read += len(chunk)
        return chunk

    def close(self) -> None:
        self.closed = True
        if self.close_error is not None:
            raise self.close_error


def request() -> recovery.RequestIdentity:
    return recovery.RequestIdentity("unit-test-attempt-1", "GET", recovery.METADATA_URL, "metadata")


def capture_one(
    tmp_path: Path,
    response: FakeResponse | None = None,
    *,
    transport_error: Exception | None = None,
    max_body_bytes: int = recovery.MAX_COMPRESSED_BYTES,
    reservation: Any = None,
) -> tuple[recovery.CaptureResult, int, list[recovery.RequestIdentity]]:
    calls = 0
    reservations: list[recovery.RequestIdentity] = []

    def check(value: recovery.RequestIdentity) -> None:
        reservations.append(value)
        if reservation is not None:
            reservation(value)

    def transport(url: str, *, timeout: float) -> FakeResponse:
        nonlocal calls
        calls += 1
        assert url == recovery.METADATA_URL
        assert timeout == 30
        if transport_error is not None:
            raise transport_error
        assert response is not None
        return response

    result = recovery.capture_get(
        request(),
        receipt_path=tmp_path / "response.capture.json",
        body_path=tmp_path / "response.body.bin",
        partial_path=tmp_path / "response.partial.bin",
        reservation_check=check,
        transport=transport,
        max_body_bytes=max_body_bytes,
    )
    return result, calls, reservations


def test_capture_retains_exact_body_headers_dates_and_hash(tmp_path: Path) -> None:
    body = b'{"id":"deribit","availableSymbols":[],"datasets":[]}'
    fake = FakeResponse(
        headers={"Date": "Thu, 01 Oct 2026 00:00:00 GMT", "X-Test": "ok"}, body=body
    )
    result, calls, reservations = capture_one(tmp_path, fake)

    assert calls == 1
    assert len(reservations) == 1
    assert result.receipt_path.is_file()
    assert result.body_path == tmp_path / "response.body.bin"
    assert result.body_path.read_bytes() == body
    assert result.receipt["http_status"] == 200
    assert result.receipt["http_date"] == "Thu, 01 Oct 2026 00:00:00 GMT"
    assert result.receipt["body_complete"] is True
    assert result.receipt["body_bytes_retained"] == len(body)
    assert result.receipt["body_sha256"] == hashlib.sha256(body).hexdigest()
    assert result.receipt["reader_observed_sha256"] == hashlib.sha256(body).hexdigest()
    assert result.receipt["body_bytes_read_by_application"] == len(body)
    assert result.receipt["json_parse_status"] == "VALID"
    assert result.receipt["request"]["authentication"] is False
    assert not (tmp_path / "response.body.bin.tmp").exists()


def test_non_200_is_captured_without_redirect_or_retry(tmp_path: Path) -> None:
    fake = FakeResponse(
        status=404, headers={"Date": "Thu, 01 Oct 2026 00:00:00 GMT"}, body=b"not found"
    )
    result, calls, _ = capture_one(tmp_path, fake)

    assert calls == 1
    assert result.receipt["http_status"] == 404
    assert result.receipt["body_complete"] is True
    assert result.body_path is not None and result.body_path.read_bytes() == b"not found"
    assert result.receipt["request"]["redirects_followed"] == 0
    assert result.receipt["request"]["retries"] == 0


def test_transport_timeout_does_not_fabricate_status_or_empty_body(tmp_path: Path) -> None:
    result, calls, _ = capture_one(tmp_path, transport_error=TimeoutError("timed out"))

    assert calls == 1
    assert result.receipt["http_status"] is None
    assert result.receipt["response_received"] is False
    assert result.receipt["body_complete"] is False
    assert result.receipt["body_path"] is None
    assert result.receipt["transport_error"]["type"] == "TimeoutError"
    assert result.body_path is None


def test_empty_complete_http_body_is_distinct_from_transport_failure(tmp_path: Path) -> None:
    result, _, _ = capture_one(tmp_path, FakeResponse(body=b""))

    assert result.receipt["http_status"] == 200
    assert result.receipt["response_received"] is True
    assert result.receipt["body_complete"] is True
    assert result.body_path is not None
    assert result.body_path.read_bytes() == b""
    assert result.receipt["body_sha256"] == hashlib.sha256(b"").hexdigest()
    assert result.receipt["json_parse_status"] == "EMPTY_BODY"


def test_invalid_json_and_missing_metadata_fields_are_explicit(tmp_path: Path) -> None:
    result, _, _ = capture_one(tmp_path, FakeResponse(body=b"{invalid"))
    assert result.receipt["json_parse_status"] == "INVALID_JSON"

    classification = recovery.reconcile_metadata({"id": "deribit"})
    assert classification["missing_expected_metadata_fields"] == [
        "availableSymbols[]",
        "datasets[]",
    ]
    assert classification["selected_option"] is None
    assert classification["dataset_requests_authorized_by_result"] is False


def test_duplicate_keys_and_nonfinite_json_are_rejected() -> None:
    assert recovery.parse_metadata_body(b'{"id":1,"id":2}')["parse_status"] == "INVALID_JSON"
    assert recovery.parse_metadata_body(b'{"x":NaN}')["parse_status"] == "INVALID_JSON"


def test_oversized_body_keeps_only_bounded_partial_bytes(tmp_path: Path) -> None:
    body = b"abcdefghijk"
    fake = FakeResponse(body=body)
    result, calls, _ = capture_one(tmp_path, fake, max_body_bytes=5)

    assert calls == 1
    assert result.receipt["size_limit_exceeded"] is True
    assert result.receipt["body_complete"] is False
    assert result.receipt["body_bytes_retained"] == 5
    assert result.body_path is None
    assert result.partial_path is not None
    assert result.partial_path.read_bytes() == b"abcde"
    assert result.receipt["partial_body_sha256"] == hashlib.sha256(b"abcde").hexdigest()
    assert result.receipt["reader_observed_sha256"] == hashlib.sha256(b"abcde").hexdigest()
    assert fake.read_calls == 1
    assert fake.max_read_size <= 5


def test_bounded_sample_compressed_cap_reads_no_overflow_byte(tmp_path: Path) -> None:
    cap = recovery.MAX_BOUNDED_SAMPLE_COMPRESSED_BYTES
    fake = FakeResponse(body=b"x" * (cap + 1))
    result, calls, _ = capture_one(tmp_path, fake, max_body_bytes=cap)

    assert calls == 1
    assert result.receipt["body_complete"] is False
    assert result.receipt["size_limit_exceeded"] is True
    assert result.receipt["body_bytes_retained"] == cap
    assert fake._read == cap
    assert fake.max_read_size <= recovery.CHUNK_SIZE
    assert result.partial_path is not None and result.partial_path.stat().st_size == cap
    assert result.receipt["reader_observed_sha256"] == hashlib.sha256(b"x" * cap).hexdigest()


def test_known_content_length_completes_at_exact_length_without_probe_read(tmp_path: Path) -> None:
    body = b"known-length"
    fake = FakeResponse(headers={"Content-Length": str(len(body))}, body=body)
    result, calls, _ = capture_one(tmp_path, fake)

    assert calls == 1
    assert result.receipt["body_complete"] is True
    assert result.body_path is not None and result.body_path.read_bytes() == body
    assert fake._read == len(body)
    assert fake.read_calls == 1
    assert result.receipt["reader_observed_sha256"] == hashlib.sha256(body).hexdigest()


def test_missing_content_length_reads_to_eof_below_cap(tmp_path: Path) -> None:
    body = b"no-length"
    fake = FakeResponse(headers={"Content-Type": "application/octet-stream"}, body=body)
    result, calls, _ = capture_one(tmp_path, fake)

    assert calls == 1
    assert result.receipt["body_complete"] is True
    assert result.body_path is not None and result.body_path.read_bytes() == body
    assert fake._read == len(body)
    assert result.receipt["reader_observed_sha256"] == hashlib.sha256(body).hexdigest()


class SocketHTTPResponse:
    """A local socket-pair HTTP response; it never creates an outbound request."""

    def __init__(self, wire_headers: bytes) -> None:
        self.client, self.peer = socket.socketpair()
        self.client.settimeout(2)
        self.peer.sendall(wire_headers)
        self.response = http.client.HTTPResponse(self.client)  # type: ignore[arg-type]
        self.response.begin()
        self.status = self.response.status
        self.headers = self.response.headers
        self.read_started: Event | None = None

    def read(self, size: int = -1) -> bytes:
        return self.response.read(size)

    def set_read_timeout(self, timeout_seconds: float) -> None:
        self.client.settimeout(max(0.001, timeout_seconds))
        if self.read_started is not None:
            self.read_started.set()

    def close(self) -> None:
        self.response.close()
        self.peer.close()
        self.client.close()


def test_https_response_keeps_socket_for_timeout_after_connection_close() -> None:
    client, peer = socket.socketpair()
    response = http.client.HTTPResponse(client)  # type: ignore[arg-type]
    connection = http.client.HTTPSConnection("localhost")
    assert connection.sock is None
    wrapped = recovery._HTTPSResponse(response, connection, client)

    try:
        wrapped.set_read_timeout(0.125)
        assert client.gettimeout() == pytest.approx(0.125)
    finally:
        wrapped.close()
        peer.close()


def test_chunked_gzip_http_body_is_read_without_followup_request(tmp_path: Path) -> None:
    payload = b'{"event":"index"}\n'
    compressed = gzip.compress(payload, mtime=0)
    chunks = (compressed[:5], compressed[5:])
    chunked_body = b"".join(f"{len(chunk):X}\r\n".encode() + chunk + b"\r\n" for chunk in chunks)
    wire = (
        b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n"
        b"Content-Encoding: gzip\r\n\r\n"
        + chunked_body
        + b"0\r\n\r\n"
    )
    fake = SocketHTTPResponse(wire)
    calls = 0

    def transport(url: str, *, timeout: float) -> SocketHTTPResponse:
        nonlocal calls
        calls += 1
        assert url == recovery.METADATA_URL
        assert timeout == recovery.REQUEST_TIMEOUT_SECONDS
        return fake

    result = recovery.capture_get(
        request(),
        receipt_path=tmp_path / "chunked.capture.json",
        body_path=tmp_path / "chunked.body.bin",
        partial_path=tmp_path / "chunked.partial.bin",
        reservation_check=lambda _request: None,
        transport=transport,
    )

    try:
        assert calls == 1
        assert result.receipt["body_complete"] is True
        assert result.body_path is not None and result.body_path.read_bytes() == compressed
        decoded, status = recovery._decode_content(
            compressed,
            "gzip",
            recovery.MAX_BOUNDED_SAMPLE_DECOMPRESSED_BYTES,
            max_compressed_bytes=recovery.MAX_BOUNDED_SAMPLE_COMPRESSED_BYTES,
        )
        assert status == "OK"
        assert decoded == payload
        assert result.receipt["reader_observed_sha256"] == hashlib.sha256(compressed).hexdigest()
    finally:
        fake.close()


@pytest.mark.parametrize(
    "payload",
    [
        b'{"channel":"deribit_price_index.btc_usdc"}',
        b'2026-10-01T09:00:00.100Z {"channel":"deribit_price_index.btc_usdc"}\n',
    ],
    ids=["json", "ndjson"],
)
def test_valid_gzip_json_and_ndjson_decode_once(payload: bytes) -> None:
    compressed = gzip.compress(payload, mtime=0)
    decoded, status = recovery._decode_content(
        compressed,
        "gzip",
        recovery.MAX_BOUNDED_SAMPLE_DECOMPRESSED_BYTES,
        max_compressed_bytes=recovery.MAX_BOUNDED_SAMPLE_COMPRESSED_BYTES,
    )

    assert status == "OK"
    assert decoded == payload


def test_concatenated_gzip_members_share_one_decompressed_limit() -> None:
    first = gzip.compress(b"first ", mtime=0)
    second = gzip.compress(b"member", mtime=0)
    compressed = first + second

    decoded, status = recovery._decode_content(
        compressed, "gzip", 12, max_compressed_bytes=len(compressed)
    )
    assert status == "OK"
    assert decoded == b"first member"
    assert recovery._decode_content(
        compressed, "gzip", 11, max_compressed_bytes=len(compressed)
    ) == (None, "DECOMPRESSED_SIZE_LIMIT")


def test_gzip_member_count_is_bounded() -> None:
    empty_member = gzip.compress(b"", mtime=0)
    compressed = empty_member * (recovery.MAX_GZIP_MEMBERS + 1)

    assert recovery._decode_content(
        compressed,
        "gzip",
        1,
        max_compressed_bytes=len(compressed),
    ) == (None, "GZIP_MEMBER_LIMIT")


def test_truncated_and_malformed_gzip_are_rejected() -> None:
    payload = b'{"channel":"deribit_price_index.btc_usdc"}'
    compressed = gzip.compress(payload, mtime=0)

    assert recovery._decode_content(
        compressed[:-4], "gzip", 1024, max_compressed_bytes=1024
    )[1] == "INVALID_GZIP_CONTENT_ENCODING"
    assert recovery._decode_content(
        b"not-a-gzip-member", "gzip", 1024, max_compressed_bytes=1024
    )[1] == "INVALID_GZIP_CONTENT_ENCODING"
    assert recovery._decode_content(
        b"", "gzip", 1024, max_compressed_bytes=1024
    )[1] == "INVALID_GZIP_CONTENT_ENCODING"


def test_compressed_and_decompressed_limits_are_independent() -> None:
    payload = b"x" * 256
    compressed = gzip.compress(payload, mtime=0)
    assert recovery._decode_content(
        compressed,
        "gzip",
        256,
        max_compressed_bytes=len(compressed) - 1,
    ) == (None, "COMPRESSED_SIZE_LIMIT")
    assert recovery._decode_content(
        compressed,
        "gzip",
        len(payload) - 1,
        max_compressed_bytes=len(compressed),
    ) == (None, "DECOMPRESSED_SIZE_LIMIT")


def test_five_mib_expansion_limit_fails_closed() -> None:
    payload = b"z" * (recovery.MAX_BOUNDED_SAMPLE_DECOMPRESSED_BYTES + 1)
    compressed = gzip.compress(payload, mtime=0)
    decoded, status = recovery._decode_content(
        compressed,
        "gzip",
        recovery.MAX_BOUNDED_SAMPLE_DECOMPRESSED_BYTES,
        max_compressed_bytes=recovery.MAX_BOUNDED_SAMPLE_COMPRESSED_BYTES,
    )

    assert decoded is None
    assert status == "DECOMPRESSED_SIZE_LIMIT"
    assert len(compressed) <= recovery.MAX_BOUNDED_SAMPLE_COMPRESSED_BYTES


def test_content_encoding_is_authoritative_and_double_decode_is_rejected() -> None:
    payload = b'{"channel":"deribit_price_index.btc_usdc"}'
    encoded_once = gzip.compress(payload, mtime=0)
    encoded_twice = gzip.compress(encoded_once, mtime=0)

    as_identity, identity_status = recovery._decode_content(
        encoded_once, None, 1024, max_compressed_bytes=1024
    )
    assert identity_status == "OK"
    assert as_identity == encoded_once
    assert recovery.parse_metadata_body(encoded_once)["parse_status"] == "INVALID_JSON"
    assert recovery._decode_content(
        encoded_twice, "gzip, gzip", 1024, max_compressed_bytes=1024
    ) == (None, "UNSUPPORTED_CONTENT_ENCODING")
    once_decoded, status = recovery._decode_content(
        encoded_twice, "gzip", 1024, max_compressed_bytes=1024
    )
    assert status == "OK"
    assert once_decoded == encoded_once
    assert recovery.parse_metadata_body(once_decoded, "identity")["parse_status"] == "INVALID_JSON"


def test_declared_length_truncation_is_not_labeled_complete(tmp_path: Path) -> None:
    body = b"short"
    fake = FakeResponse(headers={"Content-Length": "10"}, body=body)
    result, _, _ = capture_one(tmp_path, fake)

    assert result.receipt["body_complete"] is False
    assert result.receipt["read_error"]["type"] == "EOFError"
    assert result.partial_path is not None and result.partial_path.read_bytes() == body
    assert result.receipt["partial_body_sha256"] == hashlib.sha256(body).hexdigest()


def test_immediate_null_stream_failure_is_recorded_and_not_retried(tmp_path: Path) -> None:
    fake = FakeResponse(read_error=AttributeError("null response stream"))
    result, calls, reservations = capture_one(tmp_path, fake)

    assert calls == 1
    assert len(reservations) == 1
    assert result.receipt["body_complete"] is False
    assert result.receipt["read_error"]["type"] == "AttributeError"
    assert result.receipt["body_bytes_read_by_application"] == 0
    assert result.receipt["reader_observed_sha256"] == hashlib.sha256(b"").hexdigest()
    assert result.body_path is None and result.partial_path is None


def test_close_failure_does_not_overwrite_original_stream_error(tmp_path: Path) -> None:
    fake = FakeResponse(
        read_error=AttributeError("null response stream"),
        close_error=OSError("close failed"),
    )
    result, _, _ = capture_one(tmp_path, fake)

    assert result.receipt["read_error"]["type"] == "AttributeError"
    assert result.receipt["read_error"]["message"] == "null response stream"


def test_redirect_is_retained_without_following_or_retrying(tmp_path: Path) -> None:
    fake = FakeResponse(
        status=302,
        headers={"Location": "https://example.invalid/other", "Content-Length": "0"},
        body=b"",
    )
    result, calls, _ = capture_one(tmp_path, fake)

    assert calls == 1
    assert result.receipt["http_status"] == 302
    assert result.receipt["request"]["redirects_followed"] == 0
    assert result.receipt["request"]["retries"] == 0
    assert result.receipt["body_complete"] is True


def test_body_deadline_is_absolute_for_trickling_local_response(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    timeout = 0.05
    monkeypatch.setattr(recovery, "REQUEST_TIMEOUT_SECONDS", timeout)
    client, peer = socket.socketpair()
    client.settimeout(2)
    peer.sendall(
        b"HTTP/1.1 200 OK\r\nConnection: close\r\nContent-Length: 100\r\n\r\n"
    )
    http_response = http.client.HTTPResponse(client)  # type: ignore[arg-type]
    http_response.begin()
    connection = http.client.HTTPSConnection("localhost")
    assert connection.sock is None
    response = recovery._HTTPSResponse(http_response, connection, client)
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

    def transport(_url: str, *, timeout: float) -> recovery.ReadableResponse:
        assert timeout == recovery.REQUEST_TIMEOUT_SECONDS
        transport_ready.set()
        return response

    worker = Thread(target=trickle, daemon=True)
    worker.start()
    started = time.monotonic()
    try:
        result = recovery.capture_get(
            request(),
            receipt_path=tmp_path / "deadline.capture.json",
            body_path=tmp_path / "deadline.body.bin",
            partial_path=tmp_path / "deadline.partial.bin",
            reservation_check=lambda _request: None,
            transport=transport,
            timeout_seconds=timeout,
            max_body_bytes=100,
        )
        assert time.monotonic() - started < 0.5
        assert result.receipt["body_complete"] is False
        assert result.receipt["read_error"]["type"] == "TimeoutError"
    finally:
        peer.close()
        worker.join(timeout=1)


def test_interrupted_body_write_never_publishes_complete_body(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = 0

    def fail_fsync(_descriptor: int) -> None:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise OSError("simulated interrupted body write")
        return None

    monkeypatch.setattr(recovery.os, "fsync", fail_fsync)
    result, _, _ = capture_one(tmp_path, FakeResponse(body=b"complete response bytes"))

    assert result.receipt["body_complete"] is True
    assert result.receipt["body_path"] is None
    assert result.receipt["persistence_error"]["type"] == "OSError"
    assert result.body_path is None
    assert not (tmp_path / "response.body.bin").exists()
    assert not (tmp_path / "response.body.bin.tmp").exists()
    assert result.receipt_path.is_file()


def test_consumed_reservation_is_not_replayed_or_retried(tmp_path: Path) -> None:
    consumed = False
    calls = 0

    def reservation(value: recovery.RequestIdentity) -> None:
        nonlocal consumed
        assert value.attempt_id == "unit-test-attempt-1"
        if consumed:
            raise recovery.TardisCaptureError("attempt already consumed")
        consumed = True

    def transport(url: str, *, timeout: float) -> FakeResponse:
        nonlocal calls
        calls += 1
        return FakeResponse(body=b"{}")

    recovery.capture_get(
        request(),
        receipt_path=tmp_path / "one.capture.json",
        body_path=tmp_path / "one.body.bin",
        partial_path=tmp_path / "one.partial.bin",
        reservation_check=reservation,
        transport=transport,
    )
    with pytest.raises(recovery.TardisCaptureError, match="already consumed"):
        recovery.capture_get(
            request(),
            receipt_path=tmp_path / "two.capture.json",
            body_path=tmp_path / "two.body.bin",
            partial_path=tmp_path / "two.partial.bin",
            reservation_check=reservation,
            transport=transport,
        )
    assert calls == 1


def test_read_failure_preserves_partial_not_complete_body(tmp_path: Path) -> None:
    response = FakeResponse(body=b"abcdefghij", fail_after=5)
    result, calls, _ = capture_one(tmp_path, response)

    assert calls == 1
    assert result.receipt["http_status"] == 200
    assert result.receipt["body_complete"] is False
    assert result.receipt["read_error"]["type"] == "TimeoutError"
    assert result.body_path is None
    assert result.partial_path is not None
    assert result.partial_path.read_bytes() == b"abcde"


def test_url_allowlist_rejects_alternative_hosts_paths_and_auth() -> None:
    with pytest.raises(recovery.TardisCaptureError):
        recovery.build_dataset_url("BTC-PERPETUAL")
    with pytest.raises(recovery.TardisCaptureError):
        recovery._validate_request(
            recovery.RequestIdentity(
                "x", "GET", "https://api.tardis.dev/v1/instruments/deribit", "metadata"
            )
        )
    with pytest.raises(recovery.TardisCaptureError):
        recovery._validate_request(
            recovery.RequestIdentity(
                "x",
                "GET",
                "https://other.invalid/v1/deribit/incremental_book_L2/2026/10/01/BTC_USDC-02OCT26-84000-C.csv.gz",
                "dataset",
            )
        )
    with pytest.raises(recovery.TardisCaptureError):
        recovery._validate_request(
            recovery.RequestIdentity("x", "POST", recovery.METADATA_URL, "metadata")
        )


def _sample_metadata() -> dict[str, Any]:
    symbols = [
        {"id": "BTC_USDC-05OCT26-84000-C", "type": "option"},
        {"id": "BTC_USDC-02OCT26-84000-P", "type": "option"},
        {"id": "BTC_USDC-02OCT26-84000-C", "type": "option"},
        {"id": "BTC_USDC-02OCT26", "type": "future"},
        {"id": "BTC_USDC-05OCT26", "type": "future"},
    ]
    datasets = [
        {
            "exportedUntil": "2026-10-02T00:00:00Z",
            "symbols": [
                {
                    "id": item["id"],
                    "dataTypes": ["incremental_book_L2"],
                    "availableSince": "2026-01-01T00:00:00Z",
                    "availableTo": None,
                }
            ],
        }
        for item in symbols
    ]
    return {"id": "deribit", "availableSymbols": symbols, "datasets": datasets}


def test_metadata_reconciliation_selects_earliest_exact_option_and_matched_future() -> None:
    result = recovery.reconcile_metadata(_sample_metadata())

    assert result["selected_option"]["symbol"] == "BTC_USDC-02OCT26-84000-C"
    assert result["selected_option"]["days_after_sample_date"] == 1
    assert result["exact_matched_expiry_future"]["symbol"] == "BTC_USDC-02OCT26"
    assert recovery.build_dataset_url(result["selected_option"]["symbol"]) == (
        "https://datasets.tardis.dev/v1/deribit/incremental_book_L2/2026/10/01/"
        "BTC_USDC-02OCT26-84000-C.csv.gz"
    )


def test_metadata_reconciliation_needs_exact_matching_and_coverage() -> None:
    metadata = _sample_metadata()
    for dataset in metadata["datasets"]:
        dataset["exportedUntil"] = "2026-10-01T23:59:59Z"
    result = recovery.reconcile_metadata(metadata)

    assert result["selected_option"] is None
    assert result["exact_matched_expiry_future"] is None


def _sample_csv(symbol: str) -> bytes:
    rows = [
        "exchange,symbol,timestamp,local_timestamp,is_snapshot,side,price,amount",
        f"deribit,{symbol},1790812800000,1790812800001,true,bid,100,2",
        f"deribit,{symbol},1790812800000,1790812801,true,ask,101,3",
        f"deribit,{symbol},1790812802,1790812803,false,bid,100,0",
        f"deribit,{symbol},1790812804,1790812805,false,bid,99,1",
    ]
    return ("\n".join(rows) + "\n").encode("utf-8")


def test_gzip_inspection_checks_rows_snapshots_depth_and_gaps(tmp_path: Path) -> None:
    symbol = "BTC_USDC-02OCT26-84000-C"
    body_path = tmp_path / "sample.csv.gz"
    body_path.write_bytes(gzip.compress(_sample_csv(symbol)))

    result = recovery.inspect_incremental_l2(body_path, expected_symbol=symbol)

    assert result["status"] == "COMPLETE_INSPECTED"
    assert result["rows_processed"] == 4
    assert result["snapshot_rows"] == 2
    assert result["final_bid_level_count"] == 1
    assert result["final_best_bid"] == 99.0
    assert result["final_best_ask"] == 101.0
    assert result["native_sequence_gap_assessment"] == "UNKNOWN_NOT_PRESENT_IN_NORMALIZED_SCHEMA"
    assert result["profitability_metrics_computed"] is False


def test_gzip_integrity_and_decompressed_caps_fail_closed(tmp_path: Path) -> None:
    raw = _sample_csv("BTC_USDC-02OCT26-84000-C")
    compressed_path = tmp_path / "sample.csv.gz"
    compressed_path.write_bytes(gzip.compress(raw)[:-5])
    invalid = recovery.inspect_incremental_l2(
        compressed_path, expected_symbol="BTC_USDC-02OCT26-84000-C"
    )
    assert invalid["status"] == "INCOMPLETE_REJECTED"

    compressed_path.write_bytes(gzip.compress(raw))
    oversized = recovery.inspect_incremental_l2(
        compressed_path,
        expected_symbol="BTC_USDC-02OCT26-84000-C",
        remaining_decompressed_bytes=32,
    )
    assert oversized["status"] == "INCOMPLETE_REJECTED"
    assert oversized["decompression_status"] == "DECOMPRESSED_SIZE_LIMIT"


def test_csv_row_limit_and_exact_symbol_are_enforced(tmp_path: Path) -> None:
    raw = _sample_csv("BTC_USDC-02OCT26-84000-C")
    path = tmp_path / "sample.csv.gz"
    path.write_bytes(gzip.compress(raw))
    capped = recovery.inspect_incremental_l2(
        path, expected_symbol="BTC_USDC-02OCT26-84000-C", max_rows=2
    )
    assert capped["status"] == "ROW_LIMIT_EXCEEDED"

    mismatched = recovery.inspect_incremental_l2(path, expected_symbol="BTC_USDC-02OCT26-84000-P")
    assert mismatched["symbol_mismatch_rows"] == 4


def test_metadata_content_encoding_is_bounded_and_validated() -> None:
    raw = b'{"id":"deribit"}'
    encoded = gzip.compress(raw)
    result = recovery.parse_metadata_body(encoded, "gzip")
    assert result["parse_status"] == "VALID"
    limited = recovery._decode_content(encoded, "gzip", len(raw) - 1)
    assert limited[1] == "DECOMPRESSED_SIZE_LIMIT"
    assert recovery._decode_content(encoded, "br", 100)[1] == "UNSUPPORTED_CONTENT_ENCODING"


def test_sensitive_response_headers_are_redacted(tmp_path: Path) -> None:
    result, _, _ = capture_one(
        tmp_path,
        FakeResponse(
            headers={"Set-Cookie": "session=secret", "Date": "Thu, 01 Oct 2026 00:00:00 GMT"}
        ),
    )
    assert {item["name"]: item["value"] for item in result.receipt["response_headers"]}[
        "Set-Cookie"
    ] == "[REDACTED]"
