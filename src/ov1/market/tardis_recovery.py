"""Narrow, fail-closed capture helpers for the OV1 Tardis recovery mission.

This module is intentionally limited to the one public Deribit metadata route and
the first-of-month incremental L2 sample route authorized by mission 002. It is
not a general historical-data client.
"""

from __future__ import annotations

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
import zlib
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from threading import Event, Timer
from typing import Any, Protocol
from urllib.parse import urlsplit

METADATA_URL = "https://api.tardis.dev/v1/exchanges/deribit"
DATASET_HOST = "datasets.tardis.dev"
SAMPLE_DATE = dt.date(2026, 10, 1)
DATA_TYPE = "incremental_book_L2"
REQUEST_TIMEOUT_SECONDS = 30
MAX_COMPRESSED_BYTES = 16 * 1024 * 1024
MAX_METADATA_DECOMPRESSED_BYTES = 16 * 1024 * 1024
MAX_AGGREGATE_COMPRESSED_BYTES = 32 * 1024 * 1024
MAX_AGGREGATE_DECOMPRESSED_BYTES = 128 * 1024 * 1024
MAX_BOUNDED_SAMPLE_COMPRESSED_BYTES = 5 * 1024 * 1024
MAX_BOUNDED_SAMPLE_DECOMPRESSED_BYTES = 5 * 1024 * 1024
MAX_CSV_ROWS = 500_000
CHUNK_SIZE = 64 * 1024

_DATASET_PATH = re.compile(r"^/v1/deribit/incremental_book_L2/2026/10/01/([A-Z0-9_-]+)\.csv\.gz$")
_OPTION_SYMBOL = re.compile(r"^BTC_USDC-(\d{2}[A-Z]{3}\d{2})-(\d+(?:\.\d+)?)-([CP])$")
_FUTURE_SYMBOL = re.compile(r"^BTC_USDC-(\d{2}[A-Z]{3}\d{2})$")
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
        return self._response.read(size)

    def set_read_timeout(self, timeout_seconds: float) -> None:
        if self._response_socket is not None:
            self._response_socket.settimeout(max(0.001, timeout_seconds))

    def close(self) -> None:
        if self._response_socket is not None:
            try:
                self._response_socket.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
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
    if parsed.query or parsed.fragment:
        raise TardisCaptureError("query strings and fragments are not allowed")
    if request.kind == "metadata":
        if request.url != METADATA_URL:
            raise TardisCaptureError("metadata request URL must match the one authorized endpoint")
        return parsed.hostname or "", parsed.path
    if request.kind == "dataset":
        if parsed.hostname != DATASET_HOST:
            raise TardisCaptureError("dataset request host must be datasets.tardis.dev")
        if _DATASET_PATH.fullmatch(parsed.path) is None:
            raise TardisCaptureError("dataset path is outside the fixed date/type/symbol scope")
        return parsed.hostname, parsed.path
    raise TardisCaptureError("request kind must be metadata or dataset")


def _https_transport(url: str, *, timeout: float) -> ReadableResponse:
    parsed = urlsplit(url)
    host = parsed.hostname
    if host is None:
        raise TardisCaptureError("request URL has no hostname")
    context = ssl.create_default_context()
    connection = http.client.HTTPSConnection(host, timeout=timeout, context=context)
    path = parsed.path
    connection.request(
        "GET",
        path,
        headers={
            "Accept": "application/json, application/gzip, application/octet-stream",
            "Accept-Encoding": "identity",
            "Connection": "close",
            "User-Agent": "OV1-Tardis-Recovery/002",
        },
    )
    response_socket = connection.sock
    return _HTTPSResponse(connection.getresponse(), connection, response_socket)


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
) -> tuple[bytes, bool, bool, dict[str, str] | None]:
    """Read only the allowed response prefix and keep body handling time-bounded."""
    retained = bytearray()
    complete = False
    declared_length: int | None = None
    over_limit = False
    read_error: dict[str, str] | None = None
    deadline_expired = Event()

    def interrupt_read() -> None:
        deadline_expired.set()
        try:
            response.close()
        except Exception:
            pass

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
            if deadline_expired.is_set() or time.monotonic() >= deadline:
                raise TimeoutError("response body exceeded its monotonic deadline")
            if not isinstance(chunk, bytes):
                raise TypeError("response reader must return bytes")
            if len(chunk) > read_size:
                raise ValueError("response reader returned more bytes than requested")
            if not chunk:
                if declared_length is not None and len(retained) != declared_length:
                    raise EOFError(
                        f"response ended at {len(retained)} bytes; Content-Length declared "
                        f"{declared_length}"
                    )
                complete = True
                break
            retained.extend(chunk)
            if declared_length is not None and len(retained) == declared_length:
                complete = True
                break
            if len(retained) == max_body_bytes:
                over_limit = declared_length is None or declared_length > max_body_bytes
                break
    except Exception as exc:
        partial = getattr(exc, "partial", b"")
        if isinstance(partial, bytes):
            remaining = max_body_bytes - len(retained)
            over_limit = over_limit or len(partial) > remaining
            retained.extend(partial[:remaining])
        if deadline_expired.is_set() or time.monotonic() >= deadline:
            read_error = {"type": "TimeoutError", "message": "response body deadline exceeded"}
            complete = False
        else:
            read_error = {"type": type(exc).__name__, "message": str(exc)[:500]}
    finally:
        deadline_timer.cancel()
    return bytes(retained), complete, over_limit, read_error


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
    """Make one reserved GET and atomically retain its bounded raw response.

    Transport errors are captured as observations with unknown status. Redirects
    are returned without following them. An incomplete body is only written to a
    `.partial.bin` path and is never labeled complete.
    """
    host, path = _validate_request(request)
    if timeout_seconds != REQUEST_TIMEOUT_SECONDS:
        raise TardisCaptureError("mission request timeout must be exactly 30 seconds")
    if max_body_bytes < 0 or max_body_bytes > MAX_COMPRESSED_BYTES:
        raise TardisCaptureError("request body limit must be within 0..16 MiB")
    reservation_check(request)

    request_started = _timestamp()
    response: ReadableResponse | None = None
    response_status: int | None = None
    response_headers: list[dict[str, str]] = []
    transport_error: dict[str, str] | None = None
    read_error: dict[str, str] | None = None
    retained = b""
    complete = False
    over_limit = False
    response_received_at: str | None = None
    response_date: str | None = None
    try:
        open_transport = transport or _https_transport
        response = open_transport(request.url, timeout=timeout_seconds)
        response_received_at = _timestamp()
        response_status = int(response.status)
        response_headers = _headers(response)
        response_date = _header_value(response_headers, "date")
        retained, complete, over_limit, read_error = _read_response_body(
            response,
            max_body_bytes=max_body_bytes,
            timeout_seconds=timeout_seconds,
        )
    except Exception as exc:
        target = "transport_error" if response is None else "read_error"
        value = {"type": type(exc).__name__, "message": str(exc)[:500]}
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
                    read_error = {"type": type(exc).__name__, "message": str(exc)[:500]}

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
    if request.kind == "metadata" and body_published is not None:
        parsing = parse_metadata_body(raw, _header_value(response_headers, "content-encoding"))
        parsing_status = parsing["parse_status"]
        json_field_names = parsing.get("top_level_fields")
    else:
        parsing_status = "NOT_ATTEMPTED"
        json_field_names = None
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
        "body_bytes_read_by_application": len(raw),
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
        "json_parse_status": parsing_status,
        "json_top_level_fields": json_field_names,
    }
    serialized = (json.dumps(receipt, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode(
        "utf-8"
    )
    _atomic_create(receipt_path, serialized)
    return CaptureResult(receipt_path, body_published, partial_published, receipt)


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
    try:
        with gzip.GzipFile(fileobj=io.BytesIO(raw), mode="rb") as stream:
            chunks: list[bytes] = []
            total = 0
            while True:
                chunk = stream.read(min(CHUNK_SIZE, limit - total + 1))
                if not chunk:
                    return b"".join(chunks), "OK"
                total += len(chunk)
                if total > limit:
                    return None, "DECOMPRESSED_SIZE_LIMIT"
                chunks.append(chunk)
    except (OSError, EOFError, zlib.error):
        return None, "INVALID_GZIP_CONTENT_ENCODING"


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
