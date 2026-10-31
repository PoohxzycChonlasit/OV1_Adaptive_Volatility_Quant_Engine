from __future__ import annotations

import gzip
import hashlib
import http.client
import json
from pathlib import Path
from typing import Any

import pytest

from ov1.market import tardis_metadata_streaming as streaming
from ov1.market import tardis_recovery as recovery


class FakeResponse:
    def __init__(
        self,
        body: bytes,
        *,
        status: int = 200,
        headers: dict[str, str] | None = None,
        fail_after: int | None = None,
        partial_on_failure: bytes = b"",
    ) -> None:
        self._body = body
        self._read = 0
        self._fail_after = fail_after
        self._partial_on_failure = partial_on_failure
        self.status = status
        self.headers = headers or {"Date": "Thu, 01 Oct 2026 00:00:00 GMT"}
        self.closed = False
        self.read_calls = 0
        self.read_timeouts: list[float] = []

    def read(self, size: int = -1) -> bytes:
        self.read_calls += 1
        if self._fail_after is not None and self._read >= self._fail_after:
            raise http.client.IncompleteRead(self._partial_on_failure, 1)
        if size < 0:
            size = len(self._body)
        if self._fail_after is not None:
            size = min(size, self._fail_after - self._read)
        value, self._body = self._body[:size], self._body[size:]
        self._read += len(value)
        return value

    def set_read_timeout(self, seconds: float) -> None:
        self.read_timeouts.append(seconds)

    def close(self) -> None:
        self.closed = True


def _metadata_request() -> recovery.RequestIdentity:
    return recovery.RequestIdentity(
        "OV1_TARDIS_METADATA_COMPLETION_AND_SAMPLE_003-METADATA-TEST",
        "GET",
        recovery.METADATA_URL,
        "metadata",
    )


def _dataset_request() -> recovery.RequestIdentity:
    symbol = "BTC_USDC-02OCT26-84000-C"
    return recovery.RequestIdentity(
        "OV1_TARDIS_METADATA_COMPLETION_AND_SAMPLE_003-OPTION-TEST",
        "GET",
        recovery.build_dataset_url(symbol),
        "dataset",
    )


def _capture(
    tmp_path: Path,
    response: FakeResponse,
    *,
    request: recovery.RequestIdentity | None = None,
    encoded_cap: int | None = None,
    decoded_cap: int | None = None,
    reservation: Any = None,
    memory_usage: Any = None,
    monotonic: Any = None,
) -> tuple[dict[str, Any], list[recovery.RequestIdentity]]:
    raw_dir = tmp_path / "raw"
    raw_dir.mkdir(exist_ok=True)
    reserved: list[recovery.RequestIdentity] = []
    calls = 0
    selected_request = request or _metadata_request()

    def reserve(value: recovery.RequestIdentity) -> None:
        reserved.append(value)
        if reservation is not None:
            reservation(value)

    def transport(url: str, *, timeout: float, accept_encoding: str) -> FakeResponse:
        nonlocal calls
        calls += 1
        assert url == selected_request.url
        assert timeout <= (180 if selected_request.kind == "metadata" else 60)
        assert accept_encoding == ("gzip" if selected_request.kind == "metadata" else "identity")
        return response

    kwargs: dict[str, Any] = {}
    if encoded_cap is not None:
        kwargs["encoded_body_limit_bytes"] = encoded_cap
    if decoded_cap is not None:
        kwargs["decoded_body_limit_bytes"] = decoded_cap
    if memory_usage is not None:
        kwargs["memory_usage"] = memory_usage
    if monotonic is not None:
        kwargs["monotonic"] = monotonic
    result = streaming.capture_streaming_get(
        selected_request,
        receipt_path=tmp_path / "evidence" / "capture.json",
        payload_path=raw_dir / "payload.bin",
        partial_payload_path=raw_dir / "payload.partial.bin",
        decoded_path=raw_dir / "decoded.json",
        partial_decoded_path=raw_dir / "decoded.partial.bin",
        reservation_check=reserve,
        transport=transport,
        timeout_seconds=30 if selected_request.kind == "metadata" else 30,
        mission_storage_paths=[raw_dir, tmp_path / "evidence"],
        memory_usage=memory_usage or (lambda: 32 * 1024 * 1024),
        **{key: value for key, value in kwargs.items() if key != "memory_usage"},
    )
    assert calls == 1
    return result, reserved


def test_identity_metadata_stream_is_persisted_and_hashed_after_close(tmp_path: Path) -> None:
    body = b'{"id":"deribit","availableSymbols":[],"datasets":[]}'
    response = FakeResponse(
        body,
        headers={
            "Date": "Thu, 01 Oct 2026 00:00:00 GMT",
            "Content-Length": str(len(body)),
            "X-Test": "recorded",
        },
    )
    result, reserved = _capture(tmp_path, response)

    assert len(reserved) == 1
    assert response.closed
    assert response.read_timeouts
    assert result["http_status"] == 200
    assert result["http_date"] == "Thu, 01 Oct 2026 00:00:00 GMT"
    assert result["body_complete"] is True
    assert result["content_encoding"] == "identity"
    assert result["framing"] == "CONTENT_LENGTH"
    assert result["content_length_validation"] == "MATCH"
    assert result["transfer_payload_bytes_retained"] == len(body)
    assert result["transfer_payload_sha256"] == hashlib.sha256(body).hexdigest()
    assert result["decoded_body_sha256"] == hashlib.sha256(body).hexdigest()
    assert Path(result["transfer_payload_path"]).read_bytes() == body
    assert result["decoded_body_path"] == result["transfer_payload_path"]
    assert result["gzip_round_trip_verified"] is True
    assert result["request"]["retries"] == result["request"]["redirects_followed"] == 0
    assert result["exact_wire_byte_total_available"] is False
    assert not list((tmp_path / "raw").glob("*.tmp"))


def test_gzip_metadata_keeps_encoded_payload_and_proves_exact_round_trip(tmp_path: Path) -> None:
    body = b'{"id":"deribit","availableSymbols":[],"datasets":[]}'
    encoded = gzip.compress(body, mtime=0)
    response = FakeResponse(
        encoded,
        headers={"Content-Encoding": "gzip", "Content-Length": str(len(encoded))},
    )
    result, _ = _capture(tmp_path, response)

    assert result["content_encoding"] == "gzip"
    assert result["transfer_payload_bytes_retained"] == len(encoded)
    assert result["transfer_payload_sha256"] == hashlib.sha256(encoded).hexdigest()
    assert result["decoded_body_bytes"] == len(body)
    assert result["decoded_body_sha256"] == hashlib.sha256(body).hexdigest()
    assert Path(result["transfer_payload_path"]).read_bytes() == encoded
    assert Path(result["decoded_body_path"]).read_bytes() == body
    assert result["gzip_round_trip_verified"] is True
    assert result["decoded_body_status"] == "OK"


def test_non_200_is_complete_but_never_promoted_to_metadata(tmp_path: Path) -> None:
    body = b"not found"
    result, _ = _capture(
        tmp_path,
        FakeResponse(body, status=404, headers={"Content-Length": str(len(body))}),
    )
    assert result["http_status"] == 404
    assert result["body_complete"] is True
    assert Path(result["transfer_payload_path"]).read_bytes() == body


def test_chunked_transfer_is_counted_after_http_framing_and_no_redirect(tmp_path: Path) -> None:
    body = b"chunked entity bytes"
    result, _ = _capture(
        tmp_path,
        FakeResponse(body, status=302, headers={"Transfer-Encoding": "chunked", "Location": "https://example.invalid"}),
    )
    assert result["framing"] == "CHUNKED"
    assert result["body_complete"] is True
    assert result["http_status"] == 302
    assert result["request"]["redirects_followed"] == 0
    assert result["transfer_payload_bytes_retained"] == len(body)


def test_declared_length_over_cap_is_rejected_without_reading_body(tmp_path: Path) -> None:
    response = FakeResponse(b"abcdef", headers={"Content-Length": "6"})
    result, reserved = _capture(tmp_path, response, encoded_cap=5)
    assert len(reserved) == 1
    assert response.read_calls == 0
    assert result["body_status"] == "DECLARED_CONTENT_LENGTH_OVER_LIMIT"
    assert result["body_complete"] is False
    assert result["transfer_payload_bytes_retained"] == 0
    assert result["transfer_payload_path"] is None


def test_unknown_length_overflow_keeps_one_sentinel_outside_retained_body(tmp_path: Path) -> None:
    response = FakeResponse(b"abcdef", headers={})
    result, _ = _capture(tmp_path, response, encoded_cap=5)
    assert result["body_complete"] is False
    assert result["body_status"] == "TRANSFER_SIZE_LIMIT"
    assert result["transfer_payload_bytes_retained"] == 5
    assert result["overflow_sentinel_bytes_not_retained"] == 1
    assert Path(result["partial_transfer_payload_path"]).read_bytes() == b"abcde"


def test_content_length_truncation_is_not_published_as_complete(tmp_path: Path) -> None:
    result, _ = _capture(
        tmp_path,
        FakeResponse(b"abc", headers={"Content-Length": "5"}),
    )
    assert result["body_complete"] is False
    assert result["body_status"] == "CONTENT_LENGTH_TRUNCATED"
    assert result["content_length_validation"] == "MISMATCH"
    assert Path(result["partial_transfer_payload_path"]).read_bytes() == b"abc"
    assert result["transfer_payload_path"] is None


def test_incomplete_chunk_error_preserves_partial_body_and_stops(tmp_path: Path) -> None:
    response = FakeResponse(
        b"abc",
        headers={"Transfer-Encoding": "chunked"},
        fail_after=3,
        partial_on_failure=b"de",
    )
    result, _ = _capture(tmp_path, response)
    assert result["body_complete"] is False
    assert result["read_error"]["type"] == "IncompleteRead"
    assert Path(result["partial_transfer_payload_path"]).read_bytes() == b"abcde"


def test_invalid_content_length_and_unsupported_encoding_are_rejected(tmp_path: Path) -> None:
    malformed, _ = _capture(
        tmp_path / "length",
        FakeResponse(b"abc", headers={"Content-Length": "3, 4"}),
    )
    assert malformed["body_status"] == "INVALID_CONTENT_LENGTH"
    unsupported_response = FakeResponse(b"abc", headers={"Content-Encoding": "br"})
    unsupported, _ = _capture(tmp_path / "encoding", unsupported_response)
    assert unsupported["body_status"] == "UNSUPPORTED_CONTENT_ENCODING"
    assert unsupported_response.read_calls == 0


def test_gzip_crc_failure_and_expansion_limit_are_explicit(tmp_path: Path) -> None:
    body = b"a moderately sized metadata value"
    encoded = gzip.compress(body, mtime=0)
    corrupt = encoded[:-8] + b"badcrc!!"
    invalid, _ = _capture(
        tmp_path / "crc",
        FakeResponse(corrupt, headers={"Content-Encoding": "gzip", "Content-Length": str(len(corrupt))}),
    )
    assert invalid["body_complete"] is True
    assert invalid["decoded_body_status"] == "INVALID_OR_INCOMPLETE_GZIP"
    assert invalid["decoded_body_path"] is None

    expanded, _ = _capture(
        tmp_path / "expanded",
        FakeResponse(encoded, headers={"Content-Encoding": "gzip", "Content-Length": str(len(encoded))}),
        decoded_cap=8,
    )
    assert expanded["body_complete"] is True
    assert expanded["decoded_body_status"] == "DECOMPRESSED_SIZE_LIMIT"
    assert expanded["decoded_body_bytes"] == 8
    assert Path(expanded["partial_decoded_body_path"]).stat().st_size == 8


def test_request_deadline_and_memory_guard_fail_closed(tmp_path: Path) -> None:
    response = FakeResponse(b"slow", headers={})
    ticks = iter([10.0, 10.0, 10.0, 40.0])
    timed, _ = _capture(tmp_path / "deadline", response, monotonic=lambda: next(ticks))
    assert timed["body_complete"] is False
    assert timed["read_error"]["type"] == "TimeoutError"
    assert Path(timed["partial_transfer_payload_path"]).read_bytes() == b"slow"

    late_response = FakeResponse(b"must not be read", headers={})
    ticks = iter([10.0, 40.0])
    late, _ = _capture(
        tmp_path / "transport_deadline", late_response, monotonic=lambda: next(ticks)
    )
    assert late["body_complete"] is False
    assert late["read_error"]["type"] == "TimeoutError"
    assert late_response.read_calls == 0

    transport_calls = 0
    reservation_calls = 0

    def transport(url: str, *, timeout: float, accept_encoding: str) -> FakeResponse:
        nonlocal transport_calls
        transport_calls += 1
        return FakeResponse(b"{}")

    def reserve(_request: recovery.RequestIdentity) -> None:
        nonlocal reservation_calls
        reservation_calls += 1

    raw_dir = tmp_path / "memory" / "raw"
    raw_dir.mkdir(parents=True)
    with pytest.raises(streaming.StreamingCaptureError, match="exceeds"):
        streaming.capture_streaming_get(
            _metadata_request(),
            receipt_path=tmp_path / "memory" / "capture.json",
            payload_path=raw_dir / "body.bin",
            partial_payload_path=raw_dir / "body.partial.bin",
            decoded_path=raw_dir / "decoded.json",
            partial_decoded_path=raw_dir / "decoded.partial.bin",
            reservation_check=reserve,
            transport=transport,
            timeout_seconds=30,
            mission_storage_paths=[raw_dir],
            memory_usage=lambda: streaming.MAX_WORKING_MEMORY_BYTES + 1,
        )
    assert reservation_calls == transport_calls == 0


def test_consumed_attempt_is_never_replayed(tmp_path: Path) -> None:
    consumed = False
    calls = 0

    def reserve(_request: recovery.RequestIdentity) -> None:
        nonlocal consumed
        if consumed:
            raise streaming.StreamingCaptureError("attempt already consumed")
        consumed = True

    def transport(url: str, *, timeout: float, accept_encoding: str) -> FakeResponse:
        nonlocal calls
        calls += 1
        return FakeResponse(b"{}", headers={"Content-Length": "2"})

    kwargs = {
        "receipt_path": tmp_path / "evidence" / "one.json",
        "payload_path": tmp_path / "raw" / "one.bin",
        "partial_payload_path": tmp_path / "raw" / "one.partial.bin",
        "decoded_path": tmp_path / "raw" / "one.decoded.json",
        "partial_decoded_path": tmp_path / "raw" / "one.decoded.partial.bin",
        "reservation_check": reserve,
        "transport": transport,
        "timeout_seconds": 30,
        "mission_storage_paths": [tmp_path],
        "memory_usage": lambda: 1024,
    }
    (tmp_path / "raw").mkdir()
    streaming.capture_streaming_get(_metadata_request(), **kwargs)
    retry_kwargs = dict(kwargs)
    retry_kwargs.update({
        "receipt_path": tmp_path / "evidence" / "two.json",
        "payload_path": tmp_path / "raw" / "two.bin",
        "partial_payload_path": tmp_path / "raw" / "two.partial.bin",
        "decoded_path": tmp_path / "raw" / "two.decoded.json",
        "partial_decoded_path": tmp_path / "raw" / "two.decoded.partial.bin",
    })
    with pytest.raises(streaming.StreamingCaptureError, match="already consumed"):
        streaming.capture_streaming_get(_metadata_request(), **retry_kwargs)
    assert calls == 1


def test_dataset_request_uses_exact_date_and_identity_negotiation(tmp_path: Path) -> None:
    compressed_csv = gzip.compress(b"exchange,symbol,timestamp\n", mtime=0)
    response = FakeResponse(compressed_csv, headers={"Content-Length": str(len(compressed_csv))})
    result, _ = _capture(tmp_path, response, request=_dataset_request())
    assert result["request"]["Accept-Encoding"] == "identity"
    assert result["request"]["url"].endswith("BTC_USDC-02OCT26-84000-C.csv.gz")
    assert Path(result["decoded_body_path"]).read_bytes() == compressed_csv


def _extract(tmp_path: Path, raw: bytes) -> dict[str, Any]:
    path = tmp_path / "metadata.json"
    path.write_bytes(raw)
    return streaming.extract_metadata_stream(path, memory_usage=lambda: 1024)


def test_streaming_json_extracts_distinct_available_and_dataset_symbols(tmp_path: Path) -> None:
    body = {
        "id": "deribit",
        "name": "Deribit",
        "availableSymbols": [
            {"id": "BTC_USDC-05OCT26-84000-C", "type": "option"},
            {"id": "BTC_USDC-02OCT26-84000-P", "type": "option"},
            {"id": "BTC_USDC-02OCT26-84000-C", "type": "option"},
            {"id": "BTC_USDC-02OCT26", "type": "future"},
        ],
        "datasets": [
            {
                "id": "incremental_book_L2",
                "symbols": [
                    {
                        "id": symbol,
                        "dataTypes": ["incremental_book_L2"],
                        "availableSince": "2026-01-01T00:00:00Z",
                        "availableTo": None,
                    }
                    for symbol in [
                        "BTC_USDC-05OCT26-84000-C",
                        "BTC_USDC-02OCT26-84000-P",
                        "BTC_USDC-02OCT26-84000-C",
                        "BTC_USDC-02OCT26",
                    ]
                ],
            }
        ],
        "unrelated": {"nested": [True, None, 3.5]},
    }
    parsed = _extract(tmp_path, json.dumps(body).encode())
    classified = streaming.classify_streaming_metadata(parsed)

    assert parsed["parse_status"] == "VALID"
    extraction = parsed["extraction"]
    assert extraction["root_fields"]["id"] == "deribit"
    assert extraction["available_symbols"]["item_count"] == 4
    assert extraction["datasets"]["groups"][0]["candidate_symbols"]
    assert classified["exchange_identity"] == "VERIFIED"
    assert classified["selected_option"]["symbol"] == "BTC_USDC-02OCT26-84000-C"
    assert classified["selected_option"]["product_identity"].startswith("VERIFIED")
    assert classified["selected_option"]["sample_date_coverage"]["status"] == "INFERENCE"
    assert classified["dataset_requests_authorized_by_result"] is True
    assert classified["exact_matched_expiry_future"] is None
    assert any("exact shared expiration_timestamp" in item for item in classified["limitations"])


def test_future_requires_exact_expiry_timestamp_and_matching_index(tmp_path: Path) -> None:
    timestamp = 1_790_928_000_000
    symbols = [
        {"id": "BTC_USDC-02OCT26-84000-C", "type": "option", "expiration_timestamp": timestamp, "price_index": "btc_usdc"},
        {"id": "BTC_USDC-02OCT26", "type": "future", "expiration_timestamp": timestamp, "price_index": "btc_usdc"},
    ]
    data_rows = [
        {"id": item["id"], "dataTypes": ["incremental_book_L2"], "availableSince": "2026-01-01T00:00:00Z", "availableTo": None}
        for item in symbols
    ]
    parsed = _extract(tmp_path, json.dumps({"id": "deribit", "availableSymbols": symbols, "datasets": [{"id": "incremental_book_L2", "symbols": data_rows}]}).encode())
    classified = streaming.classify_streaming_metadata(parsed)
    assert classified["exact_matched_expiry_future"]["symbol"] == "BTC_USDC-02OCT26"


def test_parser_rejects_duplicate_keys_invalid_utf8_trailing_and_nonfinite(tmp_path: Path) -> None:
    invalid_documents = [
        b'{"id":"deribit","nested":{"x":1,"x":2}}',
        b'{"id":"deribit","value":"\xff"}',
        b'{"id":"deribit"} trailing',
        b'{"id":"deribit","value":NaN}',
        b'{"id":"deribit","value":01}',
        b'{"id":"deribit","value":1e400}',
    ]
    for index, raw in enumerate(invalid_documents):
        path = tmp_path / f"bad-{index}.json"
        path.write_bytes(raw)
        result = streaming.extract_metadata_stream(path, memory_usage=lambda: 1024)
        assert result["parse_status"] == "INVALID_JSON"
        assert result["extraction"] is None


def test_missing_metadata_fields_and_non_object_json_remain_unknown(tmp_path: Path) -> None:
    parsed = _extract(tmp_path, b'{"id":"deribit"}')
    classified = streaming.classify_streaming_metadata(parsed)
    assert parsed["parse_status"] == "VALID"
    assert classified["exchange_identity"] == "VERIFIED"
    assert classified["selected_option"] is None
    assert classified["dataset_requests_authorized_by_result"] is False

    other = _extract(tmp_path, b"[]")
    assert other["parse_status"] == "VALID"
    assert streaming.classify_streaming_metadata(other)["exchange_identity"] == "UNKNOWN"


def test_sample_date_coverage_and_exact_dataset_id_are_required(tmp_path: Path) -> None:
    symbol = "BTC_USDC-02OCT26-84000-C"
    body = {
        "id": "deribit",
        "availableSymbols": [{"id": symbol, "type": "option"}],
        "datasets": [{
            "id": "incremental_book_L2",
            "symbols": [{
                "id": symbol + "-alias",
                "dataTypes": ["incremental_book_L2"],
                "availableSince": "2026-01-01T00:00:00Z",
                "availableTo": None,
            }],
        }],
    }
    classified = streaming.classify_streaming_metadata(_extract(tmp_path, json.dumps(body).encode()))
    assert classified["dataset_requests_authorized_by_result"] is False
    assert classified["selected_option"] is None

    body["datasets"][0]["symbols"][0]["id"] = symbol
    del body["datasets"][0]["symbols"][0]["availableTo"]
    classified = streaming.classify_streaming_metadata(_extract(tmp_path, json.dumps(body).encode()))
    assert classified["dataset_requests_authorized_by_result"] is False


def test_json_depth_and_body_limits_are_bounded(tmp_path: Path) -> None:
    too_deep = b'{"id":"deribit","nested":' + b"[" * (streaming.MAX_JSON_NESTING + 1) + b"0" + b"]" * (streaming.MAX_JSON_NESTING + 1) + b"}"
    path = tmp_path / "too-deep.json"
    path.write_bytes(too_deep)
    result = streaming.extract_metadata_stream(path, memory_usage=lambda: 1024)
    assert result["parse_status"] == "RESOURCE_LIMIT"

    path.write_bytes(b"{}" * 20)
    limited = streaming.extract_metadata_stream(path, max_decoded_bytes=8, memory_usage=lambda: 1024)
    assert limited["parse_status"] == "DECODED_SIZE_LIMIT"

