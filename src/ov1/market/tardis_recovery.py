"""Narrow, fail-closed capture helpers for OV1 Tardis evidence routes.

This module has explicit allowlists for public Deribit metadata, the first-of-month
incremental L2 sample route authorized by mission 002, and one exact public index
sample route. It is not a general historical-data client.
"""

from __future__ import annotations

import calendar
import csv
import datetime as dt
import gzip
import hashlib
import http.client
import io
import json
import math
import os
import re
import socket
import ssl
import time
import traceback
import zlib
from collections import Counter
from collections.abc import Callable, Iterable, Mapping
from contextlib import suppress
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from threading import Event, Timer
from typing import Any, Protocol
from urllib.parse import urlsplit

METADATA_URL = "https://api.tardis.dev/v1/exchanges/deribit"
DATASET_HOST = "datasets.tardis.dev"
PUBLIC_INDEX_SAMPLE_URL = (
    "https://api.tardis.dev/v1/data-feeds/deribit?"
    "from=2026-10-01T09:00:00.000Z&"
    "filters=%5B%7B%22channel%22%3A%22deribit_price_index%22%7D%5D&compression=gzip"
)
PUBLIC_INDEX_PRE_CUTOFF_SAMPLE_URL = (
    "https://api.tardis.dev/v1/data-feeds/deribit?"
    "from=2026-10-01T08:59:00.000Z&"
    "filters=%5B%7B%22channel%22%3A%22deribit_price_index%22%7D%5D&compression=gzip"
)
PUBLIC_INDEX_SAMPLE_URLS = frozenset((PUBLIC_INDEX_SAMPLE_URL, PUBLIC_INDEX_PRE_CUTOFF_SAMPLE_URL))
SAMPLE_DATE = dt.date(2026, 10, 1)
DATA_TYPE = "incremental_book_L2"
REQUEST_TIMEOUT_SECONDS = 30
SAMPLE_CONNECT_TIMEOUT_SECONDS = 10
SAMPLE_TOTAL_TIMEOUT_SECONDS = 60
MAX_COMPRESSED_BYTES = 16 * 1024 * 1024
MAX_METADATA_DECOMPRESSED_BYTES = 16 * 1024 * 1024
MAX_AGGREGATE_COMPRESSED_BYTES = 32 * 1024 * 1024
MAX_AGGREGATE_DECOMPRESSED_BYTES = 128 * 1024 * 1024
MAX_BOUNDED_SAMPLE_COMPRESSED_BYTES = 5 * 1024 * 1024
MAX_BOUNDED_SAMPLE_DECOMPRESSED_BYTES = 5 * 1024 * 1024
MAX_GZIP_MEMBERS = 1_024
GZIP_INPUT_CHUNK_BYTES = 4 * 1024
MAX_CSV_ROWS = 500_000
CHUNK_SIZE = 64 * 1024

_DATASET_PATH = re.compile(r"^/v1/deribit/incremental_book_L2/2026/10/01/([A-Z0-9_-]+)\.csv\.gz$")
_OPTION_SYMBOL = re.compile(r"^BTC_USDC-(\d{2}[A-Z]{3}\d{2})-(\d+(?:\.\d+)?)-([CP])$")
_FUTURE_SYMBOL = re.compile(r"^BTC_USDC-(\d{2}[A-Z]{3}\d{2})$")
_INDEX_CHANNEL = "deribit_price_index"
_INDEX_NAME = re.compile(r"^[a-z0-9]+(?:[_-][a-z0-9]+)*$")
_VENDOR_LOCAL_TIMESTAMP = re.compile(
    r"^(?P<seconds>\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})"
    r"(?:\.(?P<fraction>\d+))?Z$"
)
_SENSITIVE_HEADERS = {"authorization", "proxy-authorization", "set-cookie"}


class TardisCaptureError(ValueError):
    """Raised when a request identity or retained artifact violates the mission."""


class ReadableResponse(Protocol):
    status: int
    headers: Any

    def read(self, size: int = -1) -> bytes: ...

    def set_read_timeout(self, timeout_seconds: float) -> None: ...

    def close(self) -> None: ...


class ResponseTransport(Protocol):
    def __call__(self, url: str, *, timeout: float) -> ReadableResponse: ...


@dataclass(frozen=True)
class RequestIdentity:
    attempt_id: str
    method: str
    url: str
    kind: str


@dataclass(frozen=True)
class CaptureResult:
    receipt_path: Path
    body_path: Path | None
    partial_path: Path | None
    receipt: dict[str, Any]


class _HTTPSResponse:
    def __init__(
        self,
        response: http.client.HTTPResponse,
        connection: http.client.HTTPSConnection,
        response_socket: socket.socket | None,
    ):
        self._response = response
        self._connection = connection
        self._response_socket = response_socket
        self.status = response.status
        self.headers = response.headers

    def read(self, size: int = -1) -> bytes:
        # read1 returns available bytes without waiting to fill the whole request,
        # allowing the caller to retain each bounded chunk before its deadline.
        return self._response.read1(size)

    def set_read_timeout(self, timeout_seconds: float) -> None:
        if self._response_socket is not None:
            self._response_socket.settimeout(max(0.001, timeout_seconds))

    def close(self) -> None:
        if self._response_socket is not None:
            with suppress(OSError):
                self._response_socket.shutdown(socket.SHUT_RDWR)
        try:
            self._response.close()
        finally:
            try:
                self._connection.close()
            finally:
                if self._response_socket is not None:
                    self._response_socket.close()


def _timestamp() -> str:
    return dt.datetime.now(dt.UTC).isoformat(timespec="microseconds").replace("+00:00", "Z")


def _validate_request(request: RequestIdentity) -> tuple[str, str]:
    if request.method != "GET":
        raise TardisCaptureError("only GET is allowed")
    if not request.attempt_id or len(request.attempt_id) > 128:
        raise TardisCaptureError("attempt_id must be a bounded non-empty string")
    parsed = urlsplit(request.url)
    if parsed.scheme != "https" or parsed.username or parsed.password or parsed.port:
        raise TardisCaptureError("request must use HTTPS without credentials or a custom port")
    if request.kind == "metadata":
        if request.url != METADATA_URL or parsed.query or parsed.fragment:
            raise TardisCaptureError("metadata request URL must match the one authorized endpoint")
        return parsed.hostname or "", parsed.path
    if request.kind == "dataset":
        if parsed.hostname != DATASET_HOST or parsed.query or parsed.fragment:
            raise TardisCaptureError("dataset request host must be datasets.tardis.dev")
        if _DATASET_PATH.fullmatch(parsed.path) is None:
            raise TardisCaptureError("dataset path is outside the fixed date/type/symbol scope")
        return parsed.hostname, parsed.path
    if request.kind == "public_index_sample":
        if request.url not in PUBLIC_INDEX_SAMPLE_URLS:
            raise TardisCaptureError("sample request URL must match the exact predeclared route")
        if parsed.hostname != "api.tardis.dev" or parsed.fragment:
            raise TardisCaptureError("sample request authority or fragment is outside scope")
        return parsed.hostname, parsed.path + "?" + parsed.query
    raise TardisCaptureError("request kind must be metadata or dataset")


def _https_transport(
    url: str,
    *,
    timeout: float,
    accept_encoding: str = "identity",
    deadline_monotonic: float | None = None,
) -> ReadableResponse:
    parsed = urlsplit(url)
    host = parsed.hostname
    if host is None:
        raise TardisCaptureError("request URL has no hostname")
    context = ssl.create_default_context()
    if deadline_monotonic is not None:
        timeout = min(timeout, max(0.001, deadline_monotonic - time.monotonic()))
    connection = http.client.HTTPSConnection(host, timeout=timeout, context=context)
    target = parsed.path + ("?" + parsed.query if parsed.query else "")
    headers = {
        "Accept": "application/json, application/gzip, application/octet-stream",
        "Accept-Encoding": accept_encoding,
        "Connection": "close",
        "User-Agent": "OV1-Tardis-Recovery/002",
    }
    request_timer: Timer | None = None
    if deadline_monotonic is not None:
        delay = max(0.0, deadline_monotonic - time.monotonic())

        def interrupt_request() -> None:
            response_socket = connection.sock
            if response_socket is not None:
                with suppress(OSError):
                    response_socket.shutdown(socket.SHUT_RDWR)
                with suppress(OSError):
                    response_socket.close()
            connection.close()

        request_timer = Timer(delay, interrupt_request)
        request_timer.daemon = True
        request_timer.start()
    try:
        connection.request("GET", target, headers=headers)
        response_socket = connection.sock
        response = connection.getresponse()
        if deadline_monotonic is not None and time.monotonic() >= deadline_monotonic:
            raise TimeoutError("request deadline exceeded while receiving response headers")
        return _HTTPSResponse(response, connection, response_socket)
    except Exception:
        connection.close()
        raise
    finally:
        if request_timer is not None:
            request_timer.cancel()


def _headers(response: ReadableResponse) -> list[dict[str, str]]:
    source = response.headers
    raw_items = getattr(source, "raw_items", None)
    if callable(raw_items):
        values: Iterable[tuple[str, str]] = raw_items()
    elif isinstance(source, Mapping):
        values = ((str(key), str(value)) for key, value in source.items())
    else:
        values = ()
    result: list[dict[str, str]] = []
    for name, value in values:
        result.append(
            {
                "name": name,
                "value": "[REDACTED]" if name.lower() in _SENSITIVE_HEADERS else value,
            }
        )
    return result


def _header_value(headers: list[dict[str, str]], name: str) -> str | None:
    target = name.lower()
    for item in headers:
        if item["name"].lower() == target:
            return item["value"]
    return None


def _content_length(headers: list[dict[str, str]]) -> int | None:
    values = [item["value"].strip() for item in headers if item["name"].lower() == "content-length"]
    if not values:
        return None
    if len(set(values)) != 1:
        raise ValueError("conflicting Content-Length headers")
    value = values[0]
    if not value or len(value) > 20 or not value.isascii() or not value.isdigit():
        raise ValueError("invalid Content-Length header")
    return int(value)


def _read_response_body(
    response: ReadableResponse,
    *,
    max_body_bytes: int,
    timeout_seconds: float,
) -> tuple[bytes, bool, bool, dict[str, str] | None, int]:
    """Read only the allowed response prefix and keep body handling time-bounded."""
    retained = bytearray()
    complete = False
    declared_length: int | None = None
    over_limit = False
    application_bytes_received = 0
    read_error: dict[str, str] | None = None
    deadline_expired = Event()

    def interrupt_read() -> None:
        deadline_expired.set()
        with suppress(Exception):
            response.close()

    deadline = time.monotonic() + timeout_seconds
    deadline_timer = Timer(timeout_seconds, interrupt_read)
    deadline_timer.daemon = True
    deadline_timer.start()
    try:
        declared_length = _content_length(_headers(response))
        over_limit = declared_length is not None and declared_length > max_body_bytes
        while True:
            if deadline_expired.is_set() or time.monotonic() >= deadline:
                raise TimeoutError("response body exceeded its monotonic deadline")
            if declared_length is not None and len(retained) == declared_length:
                complete = True
                break
            remaining = max_body_bytes - len(retained)
            if remaining <= 0:
                over_limit = declared_length is None or declared_length > max_body_bytes
                break
            time_remaining = deadline - time.monotonic()
            if time_remaining <= 0:
                raise TimeoutError("response body exceeded its monotonic deadline")
            response.set_read_timeout(time_remaining)
            read_size = min(CHUNK_SIZE, remaining)
            if declared_length is not None:
                read_size = min(read_size, declared_length - len(retained))
            chunk = response.read(read_size)
            if not isinstance(chunk, bytes):
                raise TypeError("response reader must return bytes")
            application_bytes_received += len(chunk)
            if len(chunk) > read_size:
                remaining = max_body_bytes - len(retained)
                retained.extend(chunk[:remaining])
                over_limit = True
                raise ValueError("response reader returned more bytes than requested")
            retained.extend(chunk)
            if deadline_expired.is_set() or time.monotonic() >= deadline:
                raise TimeoutError("response body exceeded its monotonic deadline")
            if not chunk:
                if declared_length is not None and len(retained) != declared_length:
                    raise EOFError(
                        f"response ended at {len(retained)} bytes; Content-Length declared "
                        f"{declared_length}"
                    )
                complete = True
                break
            if declared_length is not None and len(retained) == declared_length:
                complete = True
                break
            if len(retained) == max_body_bytes:
                over_limit = declared_length is None or declared_length > max_body_bytes
                break
    except Exception as exc:
        partial = getattr(exc, "partial", b"")
        if isinstance(partial, bytes):
            application_bytes_received += len(partial)
            remaining = max_body_bytes - len(retained)
            over_limit = over_limit or len(partial) > remaining
            retained.extend(partial[:remaining])
        if deadline_expired.is_set() or time.monotonic() >= deadline:
            read_error = {
                "type": "TimeoutError",
                "message": "response body deadline exceeded",
                "traceback": traceback.format_exc(limit=8),
            }
            complete = False
        else:
            read_error = {
                "type": type(exc).__name__,
                "message": str(exc)[:500],
                "traceback": traceback.format_exc(limit=8),
            }
    finally:
        deadline_timer.cancel()
    return bytes(retained), complete, over_limit, read_error, application_bytes_received


def _atomic_create(path: Path, content: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    if path.exists() or temporary.exists():
        raise TardisCaptureError(f"refusing to replace an existing capture artifact: {path.name}")
    try:
        with temporary.open("xb") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        os.rename(temporary, path)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise


def _persisted_hash(path: Path, expected: bytes) -> tuple[str, int]:
    digest = hashlib.sha256()
    count = 0
    with path.open("rb") as stream:
        while chunk := stream.read(CHUNK_SIZE):
            count += len(chunk)
            digest.update(chunk)
    actual = digest.hexdigest()
    if count != len(expected) or actual != hashlib.sha256(expected).hexdigest():
        raise TardisCaptureError("persisted response readback does not match captured bytes")
    return actual, count


def capture_get(
    request: RequestIdentity,
    *,
    receipt_path: Path,
    body_path: Path,
    partial_path: Path,
    reservation_check: Callable[[RequestIdentity], None],
    transport: ResponseTransport | None = None,
    timeout_seconds: float = REQUEST_TIMEOUT_SECONDS,
    max_body_bytes: int = MAX_COMPRESSED_BYTES,
) -> CaptureResult:
    """Make one allowlisted reserved GET and atomically retain its raw response.

    Transport errors are captured as observations with unknown status. Redirects
    are returned without following them. An incomplete body is only written to a
    `.partial.bin` path and is never labeled complete.
    """
    host, path = _validate_request(request)
    is_public_sample = request.kind == "public_index_sample"
    required_timeout = SAMPLE_TOTAL_TIMEOUT_SECONDS if is_public_sample else REQUEST_TIMEOUT_SECONDS
    required_body_limit = MAX_BOUNDED_SAMPLE_COMPRESSED_BYTES if is_public_sample else None
    if timeout_seconds != required_timeout:
        raise TardisCaptureError(f"request timeout must be exactly {required_timeout} seconds")
    if is_public_sample:
        if max_body_bytes != required_body_limit:
            raise TardisCaptureError("sample compressed-body limit must be exactly 5 MiB")
    elif max_body_bytes < 0 or max_body_bytes > MAX_COMPRESSED_BYTES:
        raise TardisCaptureError("request body limit must be within 0..16 MiB")
    reservation_check(request)

    request_started = _timestamp()
    request_deadline = time.monotonic() + timeout_seconds if is_public_sample else None
    response: ReadableResponse | None = None
    response_status: int | None = None
    response_headers: list[dict[str, str]] = []
    transport_error: dict[str, str] | None = None
    read_error: dict[str, str] | None = None
    retained = b""
    application_bytes_received = 0
    complete = False
    over_limit = False
    response_received_at: str | None = None
    response_date: str | None = None
    execution_stage = "transport"
    try:
        if transport is not None:
            response = transport(
                request.url,
                timeout=(SAMPLE_CONNECT_TIMEOUT_SECONDS if is_public_sample else timeout_seconds),
            )
        elif is_public_sample:
            assert request_deadline is not None
            response = _https_transport(
                request.url,
                timeout=SAMPLE_CONNECT_TIMEOUT_SECONDS,
                accept_encoding="gzip",
                deadline_monotonic=request_deadline,
            )
        else:
            response = _https_transport(request.url, timeout=timeout_seconds)
        response_received_at = _timestamp()
        execution_stage = "response_headers"
        response_status = int(response.status)
        response_headers = _headers(response)
        response_date = _header_value(response_headers, "date")
        remaining_request_time = (
            request_deadline - time.monotonic() if request_deadline is not None else timeout_seconds
        )
        if remaining_request_time <= 0:
            raise TimeoutError("request deadline exceeded before response-body read")
        execution_stage = "response_body_read"
        (
            retained,
            complete,
            over_limit,
            read_error,
            application_bytes_received,
        ) = _read_response_body(
            response,
            max_body_bytes=max_body_bytes,
            timeout_seconds=remaining_request_time,
        )
    except Exception as exc:
        target = "transport_error" if execution_stage == "transport" else "read_error"
        if execution_stage == "transport" and response is not None:
            target = "read_error"
        if request_deadline is not None and time.monotonic() >= request_deadline:
            value = {
                "type": "TimeoutError",
                "message": "total request deadline exceeded",
                "traceback": traceback.format_exc(limit=8),
            }
        else:
            value = {
                "type": type(exc).__name__,
                "message": str(exc)[:500],
                "traceback": traceback.format_exc(limit=8),
            }
        if target == "transport_error":
            transport_error = value
        else:
            read_error = value
    finally:
        if response is not None:
            try:
                response.close()
            except Exception as exc:
                if read_error is None:
                    read_error = {
                        "type": type(exc).__name__,
                        "message": str(exc)[:500],
                        "traceback": traceback.format_exc(limit=8),
                    }
                    execution_stage = "response_close"

    raw = retained
    received_body_sha256 = hashlib.sha256(raw).hexdigest()
    body_published: Path | None = None
    partial_published: Path | None = None
    body_sha256: str | None = None
    partial_sha256: str | None = None
    persistence_error: dict[str, str] | None = None
    if complete and not over_limit and read_error is None and response_status is not None:
        try:
            _atomic_create(body_path, raw)
            body_sha256, readback_bytes = _persisted_hash(body_path, raw)
            if readback_bytes != len(raw):
                raise TardisCaptureError("persisted body byte count changed on readback")
            body_published = body_path
        except (OSError, TardisCaptureError) as exc:
            persistence_error = {"type": type(exc).__name__, "message": str(exc)[:500]}
    elif raw:
        try:
            _atomic_create(partial_path, raw)
            partial_sha256, readback_bytes = _persisted_hash(partial_path, raw)
            if readback_bytes != len(raw):
                raise TardisCaptureError("persisted partial byte count changed on readback")
            partial_published = partial_path
        except (OSError, TardisCaptureError) as exc:
            persistence_error = {"type": type(exc).__name__, "message": str(exc)[:500]}

    finished = _timestamp()
    sample_analysis: dict[str, Any] | None = None
    if request.kind == "metadata" and body_published is not None:
        parsing = parse_metadata_body(raw, _header_value(response_headers, "content-encoding"))
        parsing_status = parsing["parse_status"]
        json_field_names = parsing.get("top_level_fields")
    elif is_public_sample:
        sample_analysis = _inspect_public_index_sample(
            raw,
            response_status=response_status,
            headers=response_headers,
            body_complete=complete and not over_limit and read_error is None,
            body_persisted=body_published is not None,
            read_error=read_error,
            transport_error=transport_error,
            persistence_error=persistence_error,
        )
        parsing_status = sample_analysis["classification"]
        json_field_names = None
    else:
        parsing_status = "NOT_ATTEMPTED"
        json_field_names = None
    failure_stage = _failure_stage(
        is_public_sample=is_public_sample,
        response_status=response_status,
        complete=complete,
        over_limit=over_limit,
        read_error=read_error,
        transport_error=transport_error,
        persistence_error=persistence_error,
        sample_analysis=sample_analysis,
    )
    if (
        is_public_sample
        and read_error is not None
        and execution_stage
        in {
            "response_headers",
            "response_close",
        }
    ):
        failure_stage = execution_stage
    receipt: dict[str, Any] = {
        "schema_version": 1,
        "mission_id": "OV1_TARDIS_SOURCE_ACCESS_RECOVERY_002",
        "attempt_id": request.attempt_id,
        "request": {
            "method": request.method,
            "url": request.url,
            "kind": request.kind,
            "host": host,
            "path": path,
            "authentication": False,
            "proxy_used": False,
            "redirects_followed": 0,
            "retries": 0,
            "timeout_seconds": timeout_seconds,
            "connect_timeout_seconds": (
                SAMPLE_CONNECT_TIMEOUT_SECONDS if is_public_sample else timeout_seconds
            ),
            "total_deadline_seconds": timeout_seconds,
            "accept_encoding": "gzip" if is_public_sample else "identity",
            "tls_verification": "DEFAULT_TRUST_STORE_REQUIRED",
        },
        "request_started_utc": request_started,
        "response_received_utc": response_received_at,
        "request_completed_utc": finished,
        "evidence_available_utc": _timestamp(),
        "http_status": response_status,
        "http_date": response_date,
        "response_headers": response_headers,
        "response_received": response_status is not None,
        "response_complete": complete and not over_limit and read_error is None,
        "body_bytes_retained": len(raw),
        "body_bytes_read_by_application": application_bytes_received,
        "body_limit_bytes": max_body_bytes,
        "body_complete": complete and not over_limit and read_error is None,
        "body_sha256": body_sha256,
        "reader_observed_sha256": received_body_sha256,
        "body_path": str(body_published) if body_published is not None else None,
        "partial_body_path": str(partial_published) if partial_published is not None else None,
        "partial_body_sha256": partial_sha256,
        "size_limit_exceeded": over_limit,
        "transport_error": transport_error,
        "read_error": read_error,
        "persistence_error": persistence_error,
        "failure_stage": failure_stage,
        "json_parse_status": parsing_status,
        "json_top_level_fields": json_field_names,
    }
    if sample_analysis is not None:
        receipt["sample_inspection"] = sample_analysis
    serialized = (json.dumps(receipt, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode(
        "utf-8"
    )
    _atomic_create(receipt_path, serialized)
    return CaptureResult(receipt_path, body_published, partial_published, receipt)


def capture_public_index_sample(
    attempt_id: str,
    *,
    receipt_path: Path,
    body_path: Path,
    partial_path: Path,
    reservation_check: Callable[[RequestIdentity], None],
    transport: ResponseTransport | None = None,
    sample_url: str = PUBLIC_INDEX_SAMPLE_URL,
) -> CaptureResult:
    """Capture only one of the two fixed public Deribit index sample routes."""
    request = RequestIdentity(
        attempt_id=attempt_id,
        method="GET",
        url=sample_url,
        kind="public_index_sample",
    )
    return capture_get(
        request,
        receipt_path=receipt_path,
        body_path=body_path,
        partial_path=partial_path,
        reservation_check=reservation_check,
        transport=transport,
        timeout_seconds=SAMPLE_TOTAL_TIMEOUT_SECONDS,
        max_body_bytes=MAX_BOUNDED_SAMPLE_COMPRESSED_BYTES,
    )


def _strict_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON key: {key}")
        result[key] = value
    return result


def _reject_json_constant(value: str) -> None:
    raise ValueError(f"non-finite JSON number: {value}")


def _decode_content(
    raw: bytes,
    content_encoding: str | None,
    limit: int,
    *,
    max_compressed_bytes: int = MAX_COMPRESSED_BYTES,
) -> tuple[bytes | None, str]:
    encoding = (content_encoding or "identity").strip().lower()
    if limit < 0 or max_compressed_bytes < 0:
        raise ValueError("content byte limits must be non-negative")
    if len(raw) > max_compressed_bytes:
        return None, "COMPRESSED_SIZE_LIMIT"
    if "," in encoding:
        return None, "UNSUPPORTED_CONTENT_ENCODING"
    if encoding in {"", "identity"}:
        if len(raw) > limit:
            return None, "DECOMPRESSED_SIZE_LIMIT"
        return raw, "OK"
    if encoding != "gzip":
        return None, "UNSUPPORTED_CONTENT_ENCODING"
    if limit == 0:
        return None, "DECOMPRESSED_SIZE_LIMIT"
    if not raw:
        return None, "INVALID_GZIP_CONTENT_ENCODING"
    try:
        decoded = bytearray()
        input_offset = 0
        member_count = 0
        decompressor: Any | None = None
        while input_offset < len(raw):
            if decompressor is None:
                member_count += 1
                if member_count > MAX_GZIP_MEMBERS:
                    return None, "GZIP_MEMBER_LIMIT"
                decompressor = zlib.decompressobj(16 + zlib.MAX_WBITS)
            remaining_output = limit - len(decoded)
            if remaining_output <= 0:
                return None, "DECOMPRESSED_SIZE_LIMIT"
            input_chunk = raw[input_offset : input_offset + GZIP_INPUT_CHUNK_BYTES]
            decoded.extend(decompressor.decompress(input_chunk, max_length=remaining_output))
            if len(decoded) == limit:
                if (
                    decompressor.eof
                    and not decompressor.unused_data
                    and not decompressor.unconsumed_tail
                    and input_offset + len(input_chunk) == len(raw)
                ):
                    return bytes(decoded), "OK"
                return None, "DECOMPRESSED_SIZE_LIMIT"
            if decompressor.unconsumed_tail:
                return None, "DECOMPRESSED_SIZE_LIMIT"
            if decompressor.eof:
                consumed = len(input_chunk) - len(decompressor.unused_data)
                input_offset += consumed
                decompressor = None
            else:
                input_offset += len(input_chunk)
        if decompressor is not None and not decompressor.eof:
            return None, "INVALID_GZIP_CONTENT_ENCODING"
        return bytes(decoded), "OK"
    except zlib.error:
        return None, "INVALID_GZIP_CONTENT_ENCODING"


@dataclass(frozen=True)
class _ParsedSampleRecord:
    value: dict[str, Any]
    line_number: int | None
    vendor_local_timestamp: str | None
    vendor_local_order_key: tuple[int, Decimal] | None


@dataclass(frozen=True)
class _SampleIndexIdentity:
    is_index_record: bool
    channel: str | None = None
    index_name: str | None = None
    data: Mapping[str, Any] | None = None
    error: str | None = None


def _vendor_local_timestamp_order_key(value: str) -> tuple[int, Decimal] | None:
    match = _VENDOR_LOCAL_TIMESTAMP.fullmatch(value)
    if match is None:
        return None
    fraction = match.group("fraction") or ""
    if len(fraction) > 18:
        return None
    try:
        parsed_seconds = dt.datetime.strptime(match.group("seconds"), "%Y-%m-%dT%H:%M:%S")
        epoch_seconds = calendar.timegm(parsed_seconds.timetuple())
        fractional_second = Decimal(f"0.{fraction}") if fraction else Decimal(0)
    except (OverflowError, ValueError):
        return None
    return epoch_seconds, fractional_second


def _parse_sample_records(
    decoded: bytes,
) -> tuple[list[_ParsedSampleRecord] | None, str, list[int]]:
    try:
        text = decoded.decode("utf-8")
    except UnicodeDecodeError:
        return None, "INVALID_UTF8", []

    try:
        value = json.loads(
            text,
            object_pairs_hook=_strict_object,
            parse_constant=_reject_json_constant,
        )
        if isinstance(value, dict):
            if "error" in value:
                return None, "JSON_ERROR_PAYLOAD", []
            return [_ParsedSampleRecord(value, None, None, None)], "JSON_DOCUMENT", []
        if isinstance(value, list) and all(isinstance(item, dict) for item in value):
            if not value:
                return None, "EMPTY_FEED", []
            if any("error" in item for item in value):
                return None, "JSON_ERROR_PAYLOAD", []
            records = [_ParsedSampleRecord(item, None, None, None) for item in value]
            return records, "JSON_ARRAY", []
    except (json.JSONDecodeError, ValueError):
        pass

    records: list[_ParsedSampleRecord] = []
    disconnect_line_numbers: list[int] = []
    for line_number, raw_line in enumerate(text.splitlines(), start=1):
        line = raw_line.strip()
        if not line:
            # Tardis documents empty NDJSON lines as observed disconnect markers.
            disconnect_line_numbers.append(line_number)
            continue
        vendor_local_timestamp: str | None = None
        vendor_local_order_key: tuple[int, Decimal] | None = None
        try:
            value = json.loads(
                line,
                object_pairs_hook=_strict_object,
                parse_constant=_reject_json_constant,
            )
        except (json.JSONDecodeError, ValueError):
            brace = line.find("{")
            prefix = line[:brace].strip() if brace > 0 else ""
            if not prefix:
                return None, f"INVALID_NDJSON_LINE_{line_number}", disconnect_line_numbers
            vendor_local_order_key = _vendor_local_timestamp_order_key(prefix)
            if vendor_local_order_key is None:
                return None, f"INVALID_NDJSON_LINE_{line_number}", disconnect_line_numbers
            vendor_local_timestamp = prefix
            try:
                value = json.loads(
                    line[brace:],
                    object_pairs_hook=_strict_object,
                    parse_constant=_reject_json_constant,
                )
            except (json.JSONDecodeError, ValueError):
                return None, f"INVALID_NDJSON_LINE_{line_number}", disconnect_line_numbers
        if not isinstance(value, dict):
            return None, f"INVALID_NDJSON_LINE_{line_number}", disconnect_line_numbers
        if "error" in value:
            return None, "JSON_ERROR_PAYLOAD", disconnect_line_numbers
        records.append(
            _ParsedSampleRecord(
                value,
                line_number,
                vendor_local_timestamp,
                vendor_local_order_key,
            )
        )
    if not records:
        return None, "EMPTY_FEED", disconnect_line_numbers
    return records, "NDJSON", disconnect_line_numbers


def _index_channel_identity(channel: Any) -> tuple[bool, str | None, str | None]:
    if not isinstance(channel, str):
        return False, None, None
    folded = channel.casefold()
    if folded == _INDEX_CHANNEL:
        if channel != _INDEX_CHANNEL:
            return True, None, "INVALID_INDEX_CHANNEL"
        return True, None, None
    if folded.startswith(f"{_INDEX_CHANNEL}."):
        if not channel.startswith(f"{_INDEX_CHANNEL}."):
            return True, None, "INVALID_INDEX_CHANNEL"
        suffix = channel[len(_INDEX_CHANNEL) + 1 :]
        if not _INDEX_NAME.fullmatch(suffix):
            return True, None, "INVALID_INDEX_CHANNEL"
        return True, suffix, None
    if folded.startswith(_INDEX_CHANNEL):
        return True, None, "INVALID_INDEX_CHANNEL"
    return False, None, None


def _has_index_name_hint(*containers: Mapping[str, Any] | None) -> bool:
    return any(
        container is not None and any(key in container for key in ("index_name", "index"))
        for container in containers
    )


def _sample_index_identity(parsed: _ParsedSampleRecord) -> _SampleIndexIdentity:
    record = parsed.value
    params: Mapping[str, Any] | None = None
    nested = "params" in record
    raw_params = record.get("params")
    if nested and isinstance(raw_params, Mapping):
        params = raw_params
        channel = params.get("channel")
        raw_data = params.get("data")
    elif nested:
        channel = None
        raw_data = None
    else:
        channel = record.get("channel")
        raw_data = record.get("data", record)

    root_channel = record.get("channel")
    candidate, suffix, channel_error = _index_channel_identity(channel)
    root_candidate, _root_suffix, _root_error = _index_channel_identity(root_channel)
    if (
        nested
        and "channel" in record
        and record.get("channel") != channel
        and (candidate or root_candidate or _has_index_name_hint(record, params))
    ):
        return _SampleIndexIdentity(True, error="CONFLICTING_CHANNEL_FIELDS")

    data = raw_data if isinstance(raw_data, Mapping) else None
    hinted = _has_index_name_hint(record, params, data)
    if not candidate:
        # Explicit non-index channels are unrelated feed records, even if their
        # payload happens to contain a field named "index". A missing channel
        # with index identity hints is ambiguous and must fail closed below.
        if isinstance(channel, str) and channel:
            return _SampleIndexIdentity(False)
        if not hinted:
            return _SampleIndexIdentity(False)
    if channel_error is not None:
        return _SampleIndexIdentity(
            True,
            channel=channel if isinstance(channel, str) else None,
            error=channel_error,
        )
    if not isinstance(channel, str) or not channel:
        return _SampleIndexIdentity(True, error="MISSING_INDEX_CHANNEL")
    if data is None:
        return _SampleIndexIdentity(True, channel=channel, error="MISSING_INDEX_DATA")

    raw_index_name = data.get("index_name")
    if not isinstance(raw_index_name, str) or not _INDEX_NAME.fullmatch(raw_index_name):
        reason = "MISSING_INDEX_NAME" if raw_index_name is None else "INVALID_INDEX_NAME"
        return _SampleIndexIdentity(True, channel=channel, data=data, error=reason)
    index_name = raw_index_name

    aliases: list[Any] = []
    for container in (record, params, data):
        if container is None:
            continue
        for key in ("index_name", "index"):
            if key in container:
                aliases.append(container[key])
    if any(not isinstance(alias, str) or alias != index_name for alias in aliases):
        return _SampleIndexIdentity(
            True,
            channel=channel,
            index_name=index_name,
            data=data,
            error="CONFLICTING_INDEX_IDENTITY",
        )
    if suffix is not None and suffix != index_name:
        return _SampleIndexIdentity(
            True,
            channel=channel,
            index_name=index_name,
            data=data,
            error="CONFLICTING_INDEX_IDENTITY",
        )
    return _SampleIndexIdentity(True, channel, index_name, data)


def _positive_finite_index_price(value: Any) -> bool:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    try:
        return math.isfinite(value) and value > 0
    except OverflowError:
        return False


def _format_event_timestamp_ms(timestamp_ms: int) -> str | None:
    try:
        seconds, milliseconds = divmod(timestamp_ms, 1000)
        value = dt.datetime.fromtimestamp(seconds, tz=dt.UTC) + dt.timedelta(
            milliseconds=milliseconds
        )
    except (OverflowError, OSError, ValueError):
        return None
    return value.isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _sample_source_marker(parsed: _ParsedSampleRecord) -> list[dict[str, Any]]:
    containers: list[Mapping[str, Any]] = [parsed.value]
    params = parsed.value.get("params")
    if isinstance(params, Mapping):
        containers.append(params)
        data = params.get("data")
        if isinstance(data, Mapping):
            containers.append(data)
    data = parsed.value.get("data")
    if isinstance(data, Mapping):
        containers.append(data)
    marker_values = {"disconnect", "disconnected", "connection_lost", "gap", "feed_gap"}
    markers: list[dict[str, Any]] = []
    for container in containers:
        for key in ("type", "event", "status", "action"):
            value = container.get(key)
            if isinstance(value, str) and value.casefold() in marker_values:
                markers.append(
                    {"line_number": parsed.line_number, "kind": value.casefold(), "field": key}
                )
        for key in ("disconnect", "gap"):
            if container.get(key) is True:
                markers.append({"line_number": parsed.line_number, "kind": key, "field": key})
    return markers


def _inspect_public_index_sample(
    raw: bytes,
    *,
    response_status: int | None,
    headers: list[dict[str, str]],
    body_complete: bool,
    body_persisted: bool,
    read_error: dict[str, str] | None,
    transport_error: dict[str, str] | None,
    persistence_error: dict[str, str] | None,
) -> dict[str, Any]:
    result: dict[str, Any] = {
        "classification": "NOT_INSPECTED",
        "compressed_bytes_read": len(raw),
        "compressed_sha256": hashlib.sha256(raw).hexdigest(),
        "decompressed_bytes": None,
        "decompression_status": "NOT_ATTEMPTED",
        "content_type": _header_value(headers, "content-type"),
        "content_encoding": _header_value(headers, "content-encoding"),
        "record_count": None,
        "deribit_price_index_record_count": None,
        "btc_usdc_index_record_count": None,
        "identity_scope": "THIS_RESPONSE_ONLY",
        "source_sample_confirmed": False,
    }
    if transport_error is not None:
        result["classification"] = "TRANSPORT_FAILURE"
        return result
    if read_error is not None or not body_complete:
        result["classification"] = "INCOMPLETE_BODY"
        return result
    if persistence_error is not None or not body_persisted:
        result["classification"] = "BODY_NOT_DURABLY_RETAINED"
        return result
    if response_status is None:
        result["classification"] = "NO_HTTP_RESPONSE"
        return result
    if 300 <= response_status < 400:
        result["classification"] = "REDIRECT_REJECTED"
        return result
    if response_status != 200:
        result["classification"] = "HTTP_ERROR_RESPONSE"
        return result
    if not raw:
        result["classification"] = "EMPTY_RESPONSE"
        return result
    content_type = (_header_value(headers, "content-type") or "").split(";", 1)[0].strip().lower()
    if content_type not in {"application/json", "application/x-ndjson", "application/ndjson"}:
        result["classification"] = "UNSUPPORTED_CONTENT_TYPE"
        return result
    content_encodings = [
        item["value"].strip().lower()
        for item in headers
        if item["name"].lower() == "content-encoding"
    ]
    if content_encodings != ["gzip"]:
        result["classification"] = "CONTENT_ENCODING_NOT_EXACTLY_GZIP"
        return result
    decoded, status = _decode_content(
        raw,
        "gzip",
        MAX_BOUNDED_SAMPLE_DECOMPRESSED_BYTES,
        max_compressed_bytes=MAX_BOUNDED_SAMPLE_COMPRESSED_BYTES,
    )
    result["decompression_status"] = status
    if status != "OK" or decoded is None:
        result["classification"] = status
        return result
    result["decompressed_bytes"] = len(decoded)
    records, payload_kind, disconnect_line_numbers = _parse_sample_records(decoded)
    result["payload_kind"] = payload_kind
    result["disconnect_marker_line_numbers"] = disconnect_line_numbers
    result["disconnect_marker_count"] = len(disconnect_line_numbers)
    if records is None:
        result["classification"] = payload_kind
        return result
    channels: set[str] = set()
    index_record_count = 0
    btc_usdc_identity_count = 0
    invalid_index_records: list[dict[str, Any]] = []
    observations: list[dict[str, Any]] = []
    explicit_markers: list[dict[str, Any]] = []
    for parsed in records:
        identity = _sample_index_identity(parsed)
        raw_channel = parsed.value.get("channel")
        params = parsed.value.get("params")
        if isinstance(params, Mapping):
            raw_channel = params.get("channel")
        if isinstance(raw_channel, str):
            channels.add(raw_channel)
        explicit_markers.extend(_sample_source_marker(parsed))
        if not identity.is_index_record:
            continue
        index_record_count += 1
        if identity.error is not None:
            invalid_index_records.append(
                {"line_number": parsed.line_number, "reason": identity.error}
            )
            continue
        if identity.data is None or identity.index_name is None:
            invalid_index_records.append(
                {"line_number": parsed.line_number, "reason": "MISSING_INDEX_DATA"}
            )
            continue
        if identity.index_name == "btc_usdc":
            btc_usdc_identity_count += 1
        if not _positive_finite_index_price(identity.data.get("price")):
            invalid_index_records.append(
                {"line_number": parsed.line_number, "reason": "INVALID_INDEX_PRICE"}
            )
            continue
        timestamp_ms = identity.data.get("timestamp")
        if isinstance(timestamp_ms, bool) or not isinstance(timestamp_ms, int) or timestamp_ms <= 0:
            invalid_index_records.append(
                {"line_number": parsed.line_number, "reason": "INVALID_EVENT_TIMESTAMP"}
            )
            continue
        event_timestamp_utc = _format_event_timestamp_ms(timestamp_ms)
        if event_timestamp_utc is None:
            invalid_index_records.append(
                {"line_number": parsed.line_number, "reason": "INVALID_EVENT_TIMESTAMP"}
            )
            continue
        if parsed.vendor_local_timestamp is None or parsed.vendor_local_order_key is None:
            invalid_index_records.append(
                {"line_number": parsed.line_number, "reason": "MISSING_VENDOR_LOCAL_TIMESTAMP"}
            )
            continue
        if identity.index_name == "btc_usdc":
            observations.append(
                {
                    "line_number": parsed.line_number,
                    "channel": identity.channel,
                    "index_name": identity.index_name,
                    "event_timestamp_epoch_ms": timestamp_ms,
                    "event_timestamp_utc": event_timestamp_utc,
                    "vendor_local_timestamp": parsed.vendor_local_timestamp,
                    "price": identity.data["price"],
                }
            )

    target_timestamps = [item["event_timestamp_epoch_ms"] for item in observations]
    event_intervals_ms = [
        current - previous
        for previous, current in zip(target_timestamps, target_timestamps[1:], strict=False)
    ]
    seen_timestamps: set[int] = set()
    duplicate_timestamp_count = 0
    event_timestamp_regression_count = 0
    for timestamp_ms in target_timestamps:
        if timestamp_ms in seen_timestamps:
            duplicate_timestamp_count += 1
        seen_timestamps.add(timestamp_ms)
    for previous, current in zip(target_timestamps, target_timestamps[1:], strict=False):
        if current < previous:
            event_timestamp_regression_count += 1

    local_keys = [key for item in records if (key := item.vendor_local_order_key) is not None]
    local_records = [item for item in records if item.vendor_local_order_key is not None]
    local_ties = sum(
        current == previous for previous, current in zip(local_keys, local_keys[1:], strict=False)
    )
    local_descents = sum(
        current < previous for previous, current in zip(local_keys, local_keys[1:], strict=False)
    )
    target_local_values = [item["vendor_local_timestamp"] for item in observations]
    target_local_keys = [
        key
        for value in target_local_values
        if isinstance(value, str) and (key := _vendor_local_timestamp_order_key(value)) is not None
    ]
    target_local_descents = sum(
        current < previous
        for previous, current in zip(target_local_keys, target_local_keys[1:], strict=False)
    )
    prices = [float(item["price"]) for item in observations]
    interval_counts = Counter(event_intervals_ms)
    result.update(
        {
            "record_count": len(records),
            "deribit_price_index_record_count": index_record_count,
            "btc_usdc_index_record_count": btc_usdc_identity_count,
            "valid_btc_usdc_observation_count": len(observations),
            "distinct_channel_values": sorted(channels),
            "invalid_index_record_count": len(invalid_index_records),
            "invalid_index_records": invalid_index_records[:20],
            "btc_usdc_observations": observations,
            "btc_usdc_event_timestamps_strictly_increasing": (
                bool(target_timestamps)
                and duplicate_timestamp_count == 0
                and event_timestamp_regression_count == 0
            ),
            "btc_usdc_event_timestamp_ordering": (
                "NO_VALID_OBSERVATIONS"
                if not target_timestamps
                else "STRICTLY_INCREASING"
                if duplicate_timestamp_count == 0 and event_timestamp_regression_count == 0
                else "NONMONOTONIC"
            ),
            "btc_usdc_duplicate_event_timestamp_count": duplicate_timestamp_count,
            "btc_usdc_event_timestamp_regression_count": event_timestamp_regression_count,
            "btc_usdc_event_intervals_ms": event_intervals_ms,
            "btc_usdc_event_interval_counts_ms": {
                str(interval): count for interval, count in sorted(interval_counts.items())
            },
            "btc_usdc_price_min": min(prices) if prices else None,
            "btc_usdc_price_max": max(prices) if prices else None,
            "vendor_local_timestamp_record_count": len(local_records),
            "vendor_local_timestamp_missing_count": len(records) - len(local_records),
            "vendor_local_timestamp_adjacent_tie_count": local_ties,
            "vendor_local_timestamp_regression_count": local_descents,
            "vendor_local_timestamps_nondecreasing": local_descents == 0,
            "btc_usdc_vendor_local_timestamp_regression_count": target_local_descents,
            "btc_usdc_vendor_local_timestamp_adjacent_tie_count": sum(
                current == previous
                for previous, current in zip(target_local_keys, target_local_keys[1:], strict=False)
            ),
            "explicit_source_markers": explicit_markers,
            "source_gap_indicators": {
                "empty_line_disconnect_marker_count": len(disconnect_line_numbers),
                "empty_line_disconnect_marker_line_numbers": disconnect_line_numbers,
                "btc_usdc_event_intervals_ms": event_intervals_ms,
                "cadence_or_missingness_inferred": False,
            },
            "source_wide_completeness": "UNKNOWN",
        }
    )
    if invalid_index_records:
        result["classification"] = "INVALID_INDEX_RECORDS"
    elif duplicate_timestamp_count:
        result["classification"] = "DUPLICATE_BTC_USDC_EVENT_TIMESTAMP"
    elif event_timestamp_regression_count:
        result["classification"] = "BTC_USDC_EVENT_TIMESTAMP_ORDER_INVALID"
    elif local_descents or target_local_descents:
        result["classification"] = "VENDOR_LOCAL_TIMESTAMP_ORDER_INVALID"
    elif not index_record_count:
        result["classification"] = "VALID_JSON_NDJSON_WITHOUT_INDEX_CHANNEL_RECORDS"
    elif not btc_usdc_identity_count:
        result["classification"] = "VALID_FEED_NO_BTC_USDC_RECORD_IN_THIS_RESPONSE"
    else:
        result["classification"] = "VALID_FEED_BTC_USDC_RECORD_PRESENT_IN_THIS_RESPONSE"
    return result


def _failure_stage(
    *,
    is_public_sample: bool,
    response_status: int | None,
    complete: bool,
    over_limit: bool,
    read_error: dict[str, str] | None,
    transport_error: dict[str, str] | None,
    persistence_error: dict[str, str] | None,
    sample_analysis: dict[str, Any] | None,
) -> str | None:
    if transport_error is not None:
        return "transport"
    if read_error is not None:
        return "response_body_read"
    if over_limit:
        return "compressed_body_limit"
    if persistence_error is not None:
        return "body_persistence"
    if not is_public_sample:
        return None
    if response_status is None:
        return "response_headers"
    if 300 <= response_status < 400:
        return "redirect_rejected"
    if response_status != 200:
        return "http_status"
    if not complete:
        return "response_body_read"
    if sample_analysis is None:
        return "sample_inspection"
    classification = sample_analysis["classification"]
    if classification in {"EMPTY_RESPONSE", "EMPTY_FEED"}:
        return "empty_body"
    if classification in {
        "COMPRESSED_SIZE_LIMIT",
        "DECOMPRESSED_SIZE_LIMIT",
        "INVALID_GZIP_CONTENT_ENCODING",
        "UNSUPPORTED_CONTENT_ENCODING",
        "GZIP_MEMBER_LIMIT",
    }:
        return "decompression"
    if classification not in {
        "VALID_FEED_NO_BTC_USDC_RECORD_IN_THIS_RESPONSE",
        "VALID_FEED_BTC_USDC_RECORD_PRESENT_IN_THIS_RESPONSE",
    }:
        return "payload_classification"
    return None


def parse_metadata_body(raw: bytes, content_encoding: str | None = None) -> dict[str, Any]:
    """Parse strict JSON deterministically, preserving missing/invalid distinctions."""
    if not raw:
        return {"parse_status": "EMPTY_BODY", "metadata": None, "top_level_fields": None}
    decoded, decode_status = _decode_content(raw, content_encoding, MAX_METADATA_DECOMPRESSED_BYTES)
    if decode_status != "OK" or decoded is None:
        return {"parse_status": decode_status, "metadata": None, "top_level_fields": None}
    try:
        value = json.loads(
            decoded.decode("utf-8"),
            object_pairs_hook=_strict_object,
            parse_constant=_reject_json_constant,
        )
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
        return {
            "parse_status": "INVALID_JSON",
            "parse_error": f"{type(exc).__name__}: {str(exc)[:300]}",
            "metadata": None,
            "top_level_fields": None,
        }
    if not isinstance(value, dict):
        return {
            "parse_status": "VALID_NON_OBJECT_JSON",
            "metadata": value,
            "top_level_fields": None,
        }
    return {"parse_status": "VALID", "metadata": value, "top_level_fields": sorted(value)}


def _utc_datetime(value: object) -> dt.datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    candidate = value.strip()
    try:
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", candidate):
            parsed_date = dt.date.fromisoformat(candidate)
            return dt.datetime.combine(parsed_date, dt.time.min, tzinfo=dt.UTC)
        parsed = dt.datetime.fromisoformat(candidate.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None
    return parsed.astimezone(dt.UTC)


def _symbol_type(record: Mapping[str, Any]) -> str | None:
    for key in ("type", "kind"):
        value = record.get(key)
        if isinstance(value, str) and value.lower() in {"option", "future", "linear_future"}:
            return "future" if value.lower() == "linear_future" else value.lower()
    return None


def _available_symbol_records(metadata: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    raw = metadata.get("availableSymbols")
    if not isinstance(raw, list):
        return {}
    return {
        item["id"]: item
        for item in raw
        if isinstance(item, dict) and isinstance(item.get("id"), str)
    }


def _dataset_entries(metadata: Mapping[str, Any]) -> list[tuple[dict[str, Any], dict[str, Any]]]:
    raw = metadata.get("datasets")
    if not isinstance(raw, list):
        return []
    pairs: list[tuple[dict[str, Any], dict[str, Any]]] = []
    for dataset in raw:
        if not isinstance(dataset, dict):
            continue
        symbols = dataset.get("symbols")
        if not isinstance(symbols, list):
            continue
        for symbol in symbols:
            if isinstance(symbol, dict):
                pairs.append((dataset, symbol))
    return pairs


def _sample_exported_through(dataset: Mapping[str, Any], symbol: Mapping[str, Any]) -> bool:
    exported = _utc_datetime(symbol.get("exportedUntil")) or _utc_datetime(
        dataset.get("exportedUntil")
    )
    sample_end = dt.datetime.combine(SAMPLE_DATE + dt.timedelta(days=1), dt.time.min, tzinfo=dt.UTC)
    if exported is None or exported < sample_end:
        return False
    since = _utc_datetime(symbol.get("availableSince")) or _utc_datetime(
        dataset.get("availableSince")
    )
    if since is None or since > dt.datetime.combine(SAMPLE_DATE, dt.time.min, tzinfo=dt.UTC):
        return False
    available_to_value = symbol.get("availableTo", dataset.get("availableTo"))
    if available_to_value is not None:
        available_to = _utc_datetime(available_to_value)
        sample_start = dt.datetime.combine(SAMPLE_DATE, dt.time.min, tzinfo=dt.UTC)
        if available_to is None or available_to < sample_start:
            return False
    return True


def _data_type_supported(symbol: Mapping[str, Any]) -> bool:
    data_types = symbol.get("dataTypes")
    return isinstance(data_types, list) and DATA_TYPE in data_types


def _symbol_expiry(symbol: str, pattern: re.Pattern[str]) -> dt.date | None:
    match = pattern.fullmatch(symbol)
    if match is None:
        return None
    try:
        return dt.datetime.strptime(match.group(1), "%d%b%y").date()
    except ValueError:
        return None


def reconcile_metadata(metadata: object) -> dict[str, Any]:
    """Classify only exact metadata fields and documented Deribit symbol syntax."""
    fields = sorted(metadata) if isinstance(metadata, dict) else None
    available = _available_symbol_records(metadata) if isinstance(metadata, dict) else {}
    entries = _dataset_entries(metadata) if isinstance(metadata, dict) else []
    option_candidates: list[dict[str, Any]] = []
    future_candidates: list[dict[str, Any]] = []
    data_identity_rows: list[dict[str, Any]] = []
    for dataset, record in entries:
        symbol_id = record.get("id")
        if not isinstance(symbol_id, str):
            continue
        raw_symbol = available.get(symbol_id)
        supported = _data_type_supported(record)
        exported = _sample_exported_through(dataset, record)
        data_identity_rows.append(
            {
                "id": symbol_id,
                "data_types": record.get("dataTypes"),
                "available_since": record.get("availableSince", dataset.get("availableSince")),
                "available_to": record.get("availableTo", dataset.get("availableTo")),
                "exported_until": record.get("exportedUntil", dataset.get("exportedUntil")),
                "incremental_book_L2_supported": supported,
                "sample_date_exported_through_end": exported,
                "exact_id_in_available_symbols": raw_symbol is not None,
                "available_symbol_type": _symbol_type(raw_symbol) if raw_symbol else None,
            }
        )
        if raw_symbol is None or not supported or not exported:
            continue
        record_type = _symbol_type(raw_symbol)
        if record_type == "option":
            expiry = _symbol_expiry(symbol_id, _OPTION_SYMBOL)
            if expiry is None:
                continue
            days_after = (expiry - SAMPLE_DATE).days
            if 1 <= days_after <= 7:
                option_candidates.append(
                    {
                        "symbol": symbol_id,
                        "expiry": expiry.isoformat(),
                        "days_after_sample_date": days_after,
                        "basis": [
                            "exact id appears in availableSymbols and datasets.symbols",
                            "availableSymbols type/kind explicitly identifies option",
                            "official Deribit BTC_USDC option syntax anchors BTC, USDC, strike, "
                            "side, and expiry",
                            "datasets.symbols dataTypes includes incremental_book_L2",
                            "availableSince and exportedUntil cover the fixed sample date",
                        ],
                    }
                )
        elif record_type == "future":
            expiry = _symbol_expiry(symbol_id, _FUTURE_SYMBOL)
            if expiry is not None:
                future_candidates.append(
                    {
                        "symbol": symbol_id,
                        "expiry": expiry.isoformat(),
                        "basis": [
                            "exact id appears in availableSymbols and datasets.symbols",
                            "availableSymbols type/kind explicitly identifies future",
                            "official Deribit BTC_USDC linear future syntax and paired-expiry rule "
                            "anchor identity",
                            "datasets.symbols dataTypes includes incremental_book_L2",
                            "availableSince and exportedUntil cover the fixed sample date",
                        ],
                    }
                )
    option_candidates.sort(key=lambda item: (item["expiry"], item["symbol"]))
    selected_option = option_candidates[0] if option_candidates else None
    matched_future = None
    if selected_option is not None:
        matching = [
            item for item in future_candidates if item["expiry"] == selected_option["expiry"]
        ]
        matching.sort(key=lambda item: item["symbol"])
        matched_future = matching[0] if matching else None
    missing = []
    if not isinstance(metadata, dict):
        missing.extend(["top_level_object", "availableSymbols", "datasets"])
    else:
        if not isinstance(metadata.get("availableSymbols"), list):
            missing.append("availableSymbols[]")
        if not isinstance(metadata.get("datasets"), list):
            missing.append("datasets[]")
    return {
        "top_level_fields": fields,
        "actual_available_symbols_count": len(available),
        "actual_dataset_symbol_rows": len(data_identity_rows),
        "missing_expected_metadata_fields": missing,
        "dataset_symbol_classifications": data_identity_rows,
        "eligible_option_candidates": option_candidates,
        "selected_option": selected_option,
        "exact_matched_expiry_future": matched_future,
        "sample_date_utc": SAMPLE_DATE.isoformat(),
        "data_type": DATA_TYPE,
        "metadata_complete_for_selection": not missing,
        "dataset_requests_authorized_by_result": bool(selected_option),
        "future_request_authorized_by_result": bool(matched_future),
        "selection_rule": (
            "earliest expiry 1-7 calendar days after sample date, then lexicographically "
            "smallest exact dataset symbol"
        ),
        "note": (
            "Metadata selection evidence is retrospective and does not establish historical "
            "point-in-time availability or complete daily coverage."
        ),
    }


def build_dataset_url(symbol: str) -> str:
    if (
        _symbol_expiry(symbol, _OPTION_SYMBOL) is None
        and _symbol_expiry(symbol, _FUTURE_SYMBOL) is None
    ):
        raise TardisCaptureError(
            "dataset symbol must match the documented BTC_USDC option or future syntax"
        )
    if (
        _DATASET_PATH.fullmatch(f"/v1/deribit/{DATA_TYPE}/{SAMPLE_DATE:%Y/%m/%d}/{symbol}.csv.gz")
        is None
    ):
        raise TardisCaptureError("dataset symbol is not a valid exact authorized dataset identity")
    return f"https://{DATASET_HOST}/v1/deribit/{DATA_TYPE}/{SAMPLE_DATE:%Y/%m/%d}/{symbol}.csv.gz"


def _read_gzip_bounded(path: Path, max_decompressed_bytes: int) -> tuple[bytes | None, str, int]:
    decoded = bytearray()
    try:
        with gzip.open(path, "rb") as stream:
            while True:
                remaining = max_decompressed_bytes - len(decoded)
                chunk = stream.read(min(CHUNK_SIZE, remaining + 1))
                if not chunk:
                    return bytes(decoded), "COMPLETE", len(decoded)
                if len(chunk) > remaining:
                    return None, "DECOMPRESSED_SIZE_LIMIT", len(decoded)
                decoded.extend(chunk)
    except (OSError, EOFError, zlib.error) as exc:
        return None, f"INVALID_OR_INCOMPLETE_GZIP:{type(exc).__name__}", len(decoded)


def inspect_incremental_l2(
    body_path: Path,
    *,
    expected_symbol: str,
    remaining_decompressed_bytes: int = MAX_AGGREGATE_DECOMPRESSED_BYTES,
    max_rows: int = MAX_CSV_ROWS,
) -> dict[str, Any]:
    """Boundedly decode and inspect one complete sample without strategy metrics."""
    compressed_size = body_path.stat().st_size
    if compressed_size > MAX_COMPRESSED_BYTES:
        return {"status": "REJECTED_COMPRESSED_SIZE", "compressed_bytes": compressed_size}
    decoded, decode_status, decompressed_count = _read_gzip_bounded(
        body_path, remaining_decompressed_bytes
    )
    base: dict[str, Any] = {
        "expected_symbol": expected_symbol,
        "compressed_bytes": compressed_size,
        "decompressed_bytes": decompressed_count,
        "decompression_status": decode_status,
        "row_limit": max_rows,
        "rows_processed": 0,
        "native_sequence_gap_assessment": "UNKNOWN_NOT_PRESENT_IN_NORMALIZED_SCHEMA",
        "profitability_metrics_computed": False,
    }
    if decoded is None:
        base["status"] = "INCOMPLETE_REJECTED"
        return base
    try:
        text = decoded.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        base.update({"status": "INVALID_UTF8", "error": str(exc)[:300]})
        return base
    reader = csv.DictReader(io.StringIO(text, newline=""))
    columns = reader.fieldnames or []
    required = {
        "exchange",
        "symbol",
        "timestamp",
        "local_timestamp",
        "is_snapshot",
        "side",
        "price",
        "amount",
    }
    missing = sorted(required - set(columns))
    base["columns"] = columns
    base["missing_required_columns"] = missing
    if missing:
        base["status"] = "SCHEMA_INCOMPLETE"
        return base

    row_count = 0
    bad_rows = 0
    symbol_mismatches = 0
    exchange_mismatches = 0
    snapshots = 0
    pre_snapshot_rows = 0
    resets_after_first_snapshot = 0
    duplicate_rows = 0
    event_time_regressions = 0
    local_time_regressions = 0
    event_min: int | None = None
    event_max: int | None = None
    local_min: int | None = None
    local_max: int | None = None
    previous_event: int | None = None
    previous_local: int | None = None
    seen_hashes: set[bytes] = set()
    book_ready = False
    bids: dict[float, float] = {}
    asks: dict[float, float] = {}
    for row in reader:
        if row_count >= max_rows:
            base.update({"status": "ROW_LIMIT_EXCEEDED", "rows_processed": row_count})
            return base
        row_count += 1
        if row.get("symbol") != expected_symbol:
            symbol_mismatches += 1
        if (row.get("exchange") or "").lower() != "deribit":
            exchange_mismatches += 1
        try:
            event_time = int(row["timestamp"])
            local_time = int(row["local_timestamp"])
            price = float(row["price"])
            amount = float(row["amount"])
        except (TypeError, ValueError, KeyError):
            bad_rows += 1
            continue
        if not math.isfinite(price) or price <= 0 or not math.isfinite(amount) or amount < 0:
            bad_rows += 1
            continue
        event_min = event_time if event_min is None else min(event_min, event_time)
        event_max = event_time if event_max is None else max(event_max, event_time)
        local_min = local_time if local_min is None else min(local_min, local_time)
        local_max = local_time if local_max is None else max(local_max, local_time)
        if previous_event is not None and event_time < previous_event:
            event_time_regressions += 1
        if previous_local is not None and local_time < previous_local:
            local_time_regressions += 1
        previous_event = event_time
        previous_local = local_time
        row_signature = hashlib.sha256(
            json.dumps(row, sort_keys=True, separators=(",", ":")).encode("utf-8")
        ).digest()
        if row_signature in seen_hashes:
            duplicate_rows += 1
        else:
            seen_hashes.add(row_signature)
        is_snapshot = str(row.get("is_snapshot", "")).strip().lower() in {"true", "1"}
        if is_snapshot:
            snapshots += 1
            if book_ready:
                resets_after_first_snapshot += 1
            bids.clear()
            asks.clear()
            book_ready = True
        elif not book_ready:
            pre_snapshot_rows += 1
            continue
        side = str(row.get("side", "")).strip().lower()
        book = bids if side == "bid" else asks if side == "ask" else None
        if book is None:
            bad_rows += 1
            continue
        if amount == 0:
            book.pop(price, None)
        else:
            book[price] = amount

    crossed = bool(bids and asks and max(bids) >= min(asks))
    base.update(
        {
            "status": "COMPLETE_INSPECTED",
            "rows_processed": row_count,
            "bad_rows": bad_rows,
            "symbol_mismatch_rows": symbol_mismatches,
            "exchange_mismatch_rows": exchange_mismatches,
            "snapshot_rows": snapshots,
            "pre_snapshot_rows_ignored_for_book": pre_snapshot_rows,
            "resets_after_first_snapshot": resets_after_first_snapshot,
            "duplicate_exact_rows": duplicate_rows,
            "event_timestamp_regressions": event_time_regressions,
            "local_timestamp_regressions": local_time_regressions,
            "event_timestamp_min": event_min,
            "event_timestamp_max": event_max,
            "local_timestamp_min": local_min,
            "local_timestamp_max": local_max,
            "final_bid_level_count": len(bids),
            "final_ask_level_count": len(asks),
            "final_best_bid": max(bids) if bids else None,
            "final_best_ask": min(asks) if asks else None,
            "final_book_crossed_or_locked": crossed,
            "amount_semantics": (
                "absolute_updated_level_value; zero removes a level per reviewed Tardis schema"
            ),
            "native_sequence_gap_assessment": "UNKNOWN_NOT_PRESENT_IN_NORMALIZED_SCHEMA",
            "regular_observation_cadence_proves_completeness": False,
            "one_day_sample_proves_statistical_adequacy": False,
        }
    )
    return base
