"""Single-attempt, bounded GET capture for the OV1 current-market diagnostic.

This module deliberately supports only the public Deribit methods and exact
parameter sets authorized by OV1_CURRENT_MARKET_ECONOMIC_TRUTH_001. It is not a
general HTTP client or a trading interface.
"""

from __future__ import annotations

import hashlib
import http.client
import json
import math
import os
import ssl
import struct
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from threading import Lock
from typing import Protocol, cast
from urllib.parse import urlencode

BASE_HOST = "www.deribit.com"
_METHOD_PATHS = {
    "public/get_instruments": "/api/v2/public/get_instruments",
    "public/get_index_price": "/api/v2/public/get_index_price",
    "public/get_order_book": "/api/v2/public/get_order_book",
}
_QUERY_PARAMETER_ORDER = {
    "public/get_instruments": ("currency", "kind", "expired"),
    "public/get_index_price": ("index_name",),
    "public/get_order_book": ("instrument_name", "depth"),
}
BODY_PACK_NAME = "response-bodies.pack"
LEDGER_NAME = "request-ledger.jsonl"
BODY_PACK_MAGIC = b"OV1-CURRENT-MARKET-RESPONSES-V1\n"
READ_CHUNK_BYTES = 64 * 1024
_CAPTURE_LOCK = Lock()


class CaptureError(RuntimeError):
    """A bounded capture could not safely proceed."""


class CaptureBudgetExceeded(CaptureError):
    """No response-body retention budget remains for another attempt."""


class DuplicateAttempt(CaptureError):
    """The same logical request already has a durable reservation."""


class InvalidAuthorizedRequest(CaptureError):
    """A request is outside the exact owner-authorized method schema."""


@dataclass(frozen=True, slots=True)
class CaptureLimits:
    timeout_seconds: float = 20.0
    max_body_bytes: int = 8 * 1024 * 1024
    max_retained_body_bytes: int = 16 * 1024 * 1024
    max_attempts: int = 6

    def __post_init__(self) -> None:
        if self.timeout_seconds != 20.0:
            raise ValueError("this mission fixes each request timeout at 20 seconds")
        if self.max_body_bytes <= 0 or self.max_body_bytes > 8 * 1024 * 1024:
            raise ValueError("per-response retention limit must be within the 8 MiB mission cap")
        if self.max_retained_body_bytes <= 0 or self.max_retained_body_bytes > 16 * 1024 * 1024:
            raise ValueError("aggregate retention limit must be within the 16 MiB mission cap")
        if self.max_attempts <= 0 or self.max_attempts > 6:
            raise ValueError("attempt limit must be within the six-request mission cap")


_DEFAULT_LIMITS = CaptureLimits()


class _ReadableResponse(Protocol):
    def read(self, amount: int = -1) -> bytes: ...


@dataclass(frozen=True, slots=True)
class CaptureResult:
    attempt_id: str
    request_identity_sha256: str
    request_sha256: str
    method: str
    params: dict[str, object]
    url: str
    query: str
    request_id: int
    request_started_at_utc: str
    response_headers_received_at_utc: str | None
    evidence_available_at_utc: str | None
    capture_completed_at_utc: str
    http_status: int | None
    http_reason: str | None
    response_headers: tuple[tuple[str, str], ...]
    body_pack_offset: int | None
    retained_body_bytes: int
    retained_body_sha256: str | None
    body_complete: bool
    jsonrpc_result: object | None
    jsonrpc_error: dict[str, object] | None
    failure_code: str | None
    failure_details: tuple[str, ...]
    aggregate_retained_bytes: int

    def to_json_value(self) -> dict[str, object]:
        if type(self.jsonrpc_result) is list:
            result_summary: dict[str, object] | None = {
                "type": "array",
                "item_count": len(self.jsonrpc_result),
            }
        elif type(self.jsonrpc_result) is dict:
            result_summary = {
                "type": "object",
                "field_names": sorted(cast(dict[str, object], self.jsonrpc_result)),
            }
        else:
            result_summary = None
        error_summary: dict[str, object] | None = None
        if self.jsonrpc_error is not None:
            error_summary = {
                "code": self.jsonrpc_error.get("code"),
                "message": self.jsonrpc_error.get("message"),
                "data_in_complete_body": "data" in self.jsonrpc_error,
            }
        return {
            "attempt_id": self.attempt_id,
            "request_identity_sha256": self.request_identity_sha256,
            "request_sha256": self.request_sha256,
            "method": self.method,
            "params": self.params,
            "url": self.url,
            "query": self.query,
            "request_id": self.request_id,
            "request_started_at_utc": self.request_started_at_utc,
            "response_headers_received_at_utc": self.response_headers_received_at_utc,
            "evidence_available_at_utc": self.evidence_available_at_utc,
            "capture_completed_at_utc": self.capture_completed_at_utc,
            "http_status": self.http_status,
            "http_reason": self.http_reason,
            "response_headers": [[name, value] for name, value in self.response_headers],
            "body_pack_offset": self.body_pack_offset,
            "retained_body_bytes": self.retained_body_bytes,
            "retained_body_sha256": self.retained_body_sha256,
            "body_complete": self.body_complete,
            "jsonrpc_outcome": (
                "ERROR"
                if self.jsonrpc_error is not None
                else "RESULT"
                if self.jsonrpc_result is not None
                else "UNAVAILABLE"
            ),
            "jsonrpc_result_summary": result_summary,
            "jsonrpc_error": error_summary,
            "failure_code": self.failure_code,
            "failure_details": list(self.failure_details),
            "aggregate_retained_bytes": self.aggregate_retained_bytes,
        }


TransportFactory = Callable[[str, ssl.SSLContext, float], http.client.HTTPSConnection]


def create_verified_tls_context() -> ssl.SSLContext:
    """Build a TLS context that verifies the Deribit server certificate."""

    context = ssl.create_default_context()
    if context.verify_mode != ssl.CERT_REQUIRED or not context.check_hostname:
        raise CaptureError("TLS certificate and hostname verification are required")
    return context


def _default_transport_factory(
    host: str, context: ssl.SSLContext, timeout_seconds: float
) -> http.client.HTTPSConnection:
    if host != BASE_HOST:
        raise CaptureError("transport host is outside the exact production allowlist")
    return http.client.HTTPSConnection(host, timeout=timeout_seconds, context=context)


def _utc_now() -> str:
    return datetime.now(UTC).isoformat(timespec="microseconds").replace("+00:00", "Z")


def _canonical_json(value: object) -> bytes:
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")


def _validate_request(method: str, params: dict[str, object], request_id: int) -> None:
    if type(method) is not str:
        raise InvalidAuthorizedRequest("method must be one exact allowlisted public method")
    if type(request_id) is not int or request_id < 1 or request_id > 6:
        raise InvalidAuthorizedRequest("request_id must be an integer from 1 through 6")
    if type(params) is not dict:
        raise InvalidAuthorizedRequest("params must be a JSON object")

    if method == "public/get_instruments":
        if set(params) != {"currency", "kind", "expired"}:
            raise InvalidAuthorizedRequest(
                "get_instruments parameters must exactly match the mission schema"
            )
        kind = params.get("kind")
        if (
            params.get("currency") != "USDC"
            or type(kind) is not str
            or kind not in {"option", "future"}
            or type(params.get("expired")) is not bool
            or params.get("expired") is not False
        ):
            raise InvalidAuthorizedRequest(
                "only non-expired USDC option/future catalogs are authorized"
            )
        return

    if method == "public/get_index_price":
        if set(params) != {"index_name"} or params.get("index_name") != "btc_usdc":
            raise InvalidAuthorizedRequest("only the btc_usdc index-price request is authorized")
        return

    if method == "public/get_order_book":
        if set(params) != {"instrument_name", "depth"}:
            raise InvalidAuthorizedRequest(
                "order-book parameters must exactly match the mission schema"
            )
        instrument = params.get("instrument_name")
        if (
            type(instrument) is not str
            or not instrument.startswith("BTC_USDC-")
            or any(char.isspace() for char in instrument)
            or type(params.get("depth")) is not int
            or params.get("depth") != 20
        ):
            raise InvalidAuthorizedRequest(
                "only a verified BTC_USDC instrument at depth 20 is authorized"
            )
        return

    raise InvalidAuthorizedRequest(f"method is outside the mission allowlist: {method}")


def _request_target(method: str, params: dict[str, object]) -> tuple[str, str, str]:
    path = _METHOD_PATHS.get(method)
    parameter_order = _QUERY_PARAMETER_ORDER.get(method)
    if path is None or parameter_order is None:
        raise InvalidAuthorizedRequest(f"method is outside the HTTP route allowlist: {method}")

    query_values: list[tuple[str, str]] = []
    for name in parameter_order:
        value = params[name]
        if type(value) is bool:
            encoded_value = "true" if value else "false"
        elif type(value) in {int, str}:
            encoded_value = str(value)
        else:
            raise InvalidAuthorizedRequest(f"unsupported query value for {name}")
        query_values.append((name, encoded_value))

    query = urlencode(query_values)
    request_target = f"{path}?{query}"
    return path, query, request_target


def _unique_json_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON object key")
        result[key] = value
    return result


def _reject_json_constant(value: str) -> object:
    raise ValueError(f"invalid JSON constant: {value}")


def _finite_positive_number(value: object) -> bool:
    if type(value) not in {int, float}:
        return False
    number = cast(int | float, value)
    try:
        return math.isfinite(float(number)) and number > 0
    except (OverflowError, ValueError):
        return False


def _valid_book_levels(value: object, *, maximum_depth: int) -> bool:
    if type(value) is not list or len(value) > maximum_depth:
        return False
    return all(
        type(level) is list
        and len(level) == 2
        and _finite_positive_number(level[0])
        and _finite_positive_number(level[1])
        for level in cast(list[object], value)
    )


def _valid_jsonrpc_response_id(value: object) -> bool:
    # Query-string GETs carry method parameters, not a JSON-RPC request envelope
    # or request ID. Validate the response ID's documented shape without
    # comparing it to the local one-shot reservation sequence.
    return type(value) is int or (type(value) is str and bool(value))


def _parse_jsonrpc_response(
    body: bytes,
    *,
    method: str,
    params: dict[str, object],
) -> tuple[object | None, dict[str, object] | None, str | None]:
    try:
        decoded: object = json.loads(
            body.decode("utf-8"),
            object_pairs_hook=_unique_json_object,
            parse_constant=_reject_json_constant,
        )
    except (UnicodeDecodeError, json.JSONDecodeError, RecursionError, ValueError):
        return None, None, "JSON_RPC_RESPONSE_INVALID"

    if type(decoded) is not dict:
        return None, None, "JSON_RPC_RESPONSE_INVALID"
    envelope = cast(dict[str, object], decoded)
    response_id = envelope.get("id")
    if envelope.get("jsonrpc") != "2.0" or not _valid_jsonrpc_response_id(response_id):
        return None, None, "JSON_RPC_RESPONSE_INVALID"

    has_result = "result" in envelope
    has_error = "error" in envelope
    if has_result == has_error:
        return None, None, "JSON_RPC_RESPONSE_INVALID"
    if has_error:
        error = envelope["error"]
        if (
            type(error) is not dict
            or type(error.get("code")) is not int
            or type(error.get("message")) is not str
        ):
            return None, None, "JSON_RPC_RESPONSE_INVALID"
        return None, cast(dict[str, object], error), "JSON_RPC_ERROR"

    result = envelope["result"]
    if method == "public/get_instruments":
        if type(result) is not list or any(type(item) is not dict for item in result):
            return None, None, "JSON_RPC_RESULT_INVALID"
    elif method == "public/get_index_price":
        if type(result) is not dict or not _finite_positive_number(result.get("index_price")):
            return None, None, "JSON_RPC_RESULT_INVALID"
    elif method == "public/get_order_book":
        if (
            type(result) is not dict
            or result.get("instrument_name") != params.get("instrument_name")
            or type(result.get("timestamp")) is not int
            or cast(int, result.get("timestamp", 0)) <= 0
            or type(result.get("state")) is not str
            or not _valid_book_levels(result.get("bids"), maximum_depth=cast(int, params["depth"]))
            or not _valid_book_levels(result.get("asks"), maximum_depth=cast(int, params["depth"]))
        ):
            return None, None, "JSON_RPC_RESULT_INVALID"
    else:
        return None, None, "JSON_RPC_RESPONSE_INVALID"
    return result, None, None


def _safe_regular_file(path: Path, *, must_exist: bool) -> None:
    try:
        path.lstat()
    except FileNotFoundError:
        if must_exist:
            raise CaptureError(f"required capture file is missing: {path.name}") from None
        return
    if path.is_symlink() or not path.is_file():
        raise CaptureError(f"capture path is not a regular non-symlink file: {path.name}")


def _write_all(fd: int, content: bytes) -> None:
    view = memoryview(content)
    while view:
        written = os.write(fd, view)
        if written <= 0:
            raise OSError("short write while persisting capture evidence")
        view = view[written:]


def _append_fsynced(path: Path, content: bytes) -> None:
    _safe_regular_file(path, must_exist=True)
    flags = os.O_WRONLY | os.O_APPEND | getattr(os, "O_BINARY", 0)
    fd = os.open(path, flags)
    try:
        _write_all(fd, content)
        os.fsync(fd)
    finally:
        os.close(fd)


class CaptureStore:
    """Append-only request ledger and length-framed raw response-body pack."""

    def __init__(self, directory: Path) -> None:
        self.directory = directory
        self.ledger_path = directory / LEDGER_NAME
        self.body_pack_path = directory / BODY_PACK_NAME

    def create(self) -> None:
        if (
            not self.directory.exists()
            or not self.directory.is_dir()
            or self.directory.is_symlink()
        ):
            raise CaptureError("mission evidence directory must exist as a regular directory")
        for path in (self.ledger_path, self.body_pack_path):
            if path.exists() or path.is_symlink():
                raise CaptureError(
                    f"capture output already exists; refusing overwrite: {path.name}"
                )
        self._create_fsynced(self.ledger_path, b"")
        self._create_fsynced(self.body_pack_path, BODY_PACK_MAGIC)
        self._fsync_directory()

    @staticmethod
    def _create_fsynced(path: Path, content: bytes) -> None:
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
        fd = os.open(path, flags, 0o600)
        try:
            _write_all(fd, content)
            os.fsync(fd)
        finally:
            os.close(fd)

    def _fsync_directory(self) -> None:
        try:
            fd = os.open(self.directory, os.O_RDONLY)
        except OSError:
            return
        try:
            os.fsync(fd)
        except OSError:
            # Windows does not consistently allow fsync on directory handles;
            # all created files themselves are already flushed and fsynced.
            pass
        finally:
            os.close(fd)

    def retained_body_bytes(self) -> int:
        _safe_regular_file(self.body_pack_path, must_exist=True)
        with self.body_pack_path.open("rb") as stream:
            if stream.read(len(BODY_PACK_MAGIC)) != BODY_PACK_MAGIC:
                raise CaptureError("response body pack magic does not match")
            total = 0
            while True:
                frame = stream.read(4)
                if frame == b"":
                    return total
                if len(frame) != 4:
                    raise CaptureError("response body pack ends in a partial frame header")
                (size,) = struct.unpack(">I", frame)
                body = stream.read(size)
                if len(body) != size:
                    raise CaptureError("response body pack ends in a partial body frame")
                total += size

    def _reservation_state(self) -> tuple[set[str], int, bool]:
        _safe_regular_file(self.ledger_path, must_exist=True)
        content = self.ledger_path.read_bytes()
        if len(content) > 1024 * 1024:
            raise CaptureError("request ledger exceeds the six-attempt safety bound")
        hashes: set[str] = set()
        reservation_count = 0
        pending_attempts: set[str] = set()
        completed_attempts: set[str] = set()
        for line in content.splitlines():
            if not line:
                continue
            try:
                record = json.loads(line)
            except json.JSONDecodeError as exc:
                raise CaptureError("request ledger contains malformed JSON") from exc
            if record.get("event") == "RESERVED":
                reservation_count += 1
                identity = record.get("request_identity_sha256")
                attempt_id = record.get("attempt_id")
                if type(identity) is not str or type(attempt_id) is not str:
                    raise CaptureError("request ledger reservation lacks identity")
                hashes.add(identity)
                pending_attempts.add(attempt_id)
            elif record.get("event") == "RESULT" and type(record.get("attempt_id")) is str:
                completed_attempts.add(cast(str, record["attempt_id"]))
        return hashes, reservation_count, bool(pending_attempts - completed_attempts)

    def reserve(self, record: dict[str, object]) -> None:
        line = _canonical_json(record) + b"\n"
        if len(line) > 64 * 1024:
            raise CaptureError("request reservation is unexpectedly large")
        _append_fsynced(self.ledger_path, line)

    def append_response(self, body: bytes) -> tuple[int, str]:
        _safe_regular_file(self.body_pack_path, must_exist=True)
        if len(body) > 16 * 1024 * 1024:
            raise CaptureError("response frame exceeds aggregate capture limit")
        with self.body_pack_path.open("rb") as stream:
            if stream.read(len(BODY_PACK_MAGIC)) != BODY_PACK_MAGIC:
                raise CaptureError("response body pack magic does not match")
            stream.seek(0, os.SEEK_END)
            frame_start = stream.tell()
        body_offset = frame_start + 4
        frame = struct.pack(">I", len(body)) + body
        _append_fsynced(self.body_pack_path, frame)
        with self.body_pack_path.open("rb") as stream:
            stream.seek(body_offset)
            observed = stream.read(len(body))
        expected_hash = hashlib.sha256(body).hexdigest()
        if observed != body or hashlib.sha256(observed).hexdigest() != expected_hash:
            raise CaptureError("persisted response bytes failed readback/hash verification")
        return body_offset, expected_hash


def _content_length(headers: tuple[tuple[str, str], ...]) -> tuple[int | None, str | None]:
    values = [value.strip() for name, value in headers if name.lower() == "content-length"]
    if not values:
        return None, None
    if len(values) != 1 or not values[0].isdigit():
        return None, "CONTENT_LENGTH_INVALID"
    try:
        value = int(values[0])
    except ValueError:
        return None, "CONTENT_LENGTH_INVALID"
    return value, None


def _bounded_read(response: _ReadableResponse, body_limit: int) -> tuple[bytes, bool, str | None]:
    data = bytearray()
    too_large = False
    read_error: str | None = None
    reader = cast(Callable[[int], bytes], response.read)
    while True:
        remaining = body_limit - len(data)
        read_size = min(READ_CHUNK_BYTES, remaining + 1)
        try:
            chunk = reader(read_size)
        except http.client.IncompleteRead as exc:
            partial = bytes(exc.partial)
            if len(partial) > remaining:
                data.extend(partial[:remaining])
                too_large = True
            else:
                data.extend(partial)
            read_error = "INCOMPLETE_HTTP_BODY"
            break
        except (OSError, http.client.HTTPException) as exc:
            read_error = f"BODY_READ_ERROR:{type(exc).__name__}"
            break
        if not chunk:
            break
        if len(chunk) > remaining:
            data.extend(chunk[:remaining])
            too_large = True
            break
        data.extend(chunk)
    return bytes(data), too_large, read_error


def capture_once(
    store: CaptureStore,
    *,
    mission_id: str,
    method: str,
    params: dict[str, object],
    request_id: int,
    verified_instrument_names: tuple[str, ...] = (),
    limits: CaptureLimits = _DEFAULT_LIMITS,
    transport_factory: TransportFactory | None = None,
) -> CaptureResult:
    """Durably reserve and perform exactly one authorized public HTTP GET."""

    if type(mission_id) is not str or not mission_id:
        raise ValueError("mission_id must be non-empty")
    _validate_request(method, params, request_id)
    request_params = dict(params)
    path, query, request_target = _request_target(method, request_params)
    url = f"https://{BASE_HOST}{request_target}"
    if method == "public/get_order_book":
        instrument = cast(str, request_params["instrument_name"])
        if (
            type(verified_instrument_names) is not tuple
            or len(verified_instrument_names) > 3
            or any(
                type(name) is not str
                or not name.startswith("BTC_USDC-")
                or any(char.isspace() for char in name)
                for name in verified_instrument_names
            )
            or len(set(verified_instrument_names)) != len(verified_instrument_names)
            or instrument not in verified_instrument_names
        ):
            raise InvalidAuthorizedRequest(
                "order-book instrument must be one of the at most three "
                "verified selected instruments"
            )
    _safe_regular_file(store.ledger_path, must_exist=True)
    _safe_regular_file(store.body_pack_path, must_exist=True)
    retained_before = store.retained_body_bytes()
    remaining_aggregate = limits.max_retained_body_bytes - retained_before
    if remaining_aggregate <= 0:
        raise CaptureBudgetExceeded("aggregate response-body retention budget is exhausted")
    body_limit = min(limits.max_body_bytes, remaining_aggregate)

    logical_request = {"method": method, "params": request_params}
    request_identity = hashlib.sha256(_canonical_json(logical_request)).hexdigest()
    reserved_hashes, reservation_count, unresolved_reservation = store._reservation_state()
    if unresolved_reservation:
        raise CaptureError(
            "a prior reservation is unresolved; resume must not repeat or advance capture"
        )
    if reservation_count >= limits.max_attempts:
        raise CaptureBudgetExceeded("six-attempt request budget is exhausted")
    if request_id != reservation_count + 1:
        raise InvalidAuthorizedRequest(
            "request_id must match the next single-attempt sequence number"
        )
    if request_identity in reserved_hashes:
        raise DuplicateAttempt("this exact method/parameter request was already reserved")
    request_hash = hashlib.sha256(f"GET\n{url}".encode()).hexdigest()
    attempt_id = f"{request_id:02d}-{request_identity[:16]}"
    reserved_at = _utc_now()
    if not _CAPTURE_LOCK.acquire(blocking=False):
        raise CaptureError("another request is already in flight")
    try:
        store.reserve(
            {
                "event": "RESERVED",
                "mission_id": mission_id,
                "attempt_id": attempt_id,
                "request_identity_sha256": request_identity,
                "request_sha256": request_hash,
                "request_id": request_id,
                "method": method,
                "params": request_params,
                "scheme": "https",
                "host": BASE_HOST,
                "path": path,
                "query": query,
                "url": url,
                "request_target": request_target,
                "request_body_bytes": 0,
                "http_method": "GET",
                "reserved_at_utc": reserved_at,
                "timeout_seconds": limits.timeout_seconds,
                "max_response_body_bytes": body_limit,
                "remaining_aggregate_retention_before_request_bytes": remaining_aggregate,
                "retry_count": 0,
                "redirect_count": 0,
                "tls_verification": "REQUIRED",
            }
        )
    except BaseException:
        _CAPTURE_LOCK.release()
        raise

    request_started = _utc_now()
    connection: http.client.HTTPSConnection | None = None
    response_headers_received: str | None = None
    evidence_available: str | None = None
    status: int | None = None
    reason: str | None = None
    headers: tuple[tuple[str, str], ...] = ()
    jsonrpc_result: object | None = None
    jsonrpc_error: dict[str, object] | None = None
    body = b""
    too_large = False
    read_error: str | None = None
    transport_error: str | None = None
    body_complete = False
    primary_failure: str | None = None
    details: list[str] = []
    body_offset: int | None = None
    body_hash: str | None = None
    retained_after = retained_before
    try:
        context = create_verified_tls_context()
        factory = transport_factory or _default_transport_factory
        connection = factory(BASE_HOST, context, limits.timeout_seconds)
        connection.request(
            "GET",
            request_target,
            headers={"Accept": "application/json"},
        )
        response = connection.getresponse()
        response_headers_received = _utc_now()
        status = int(response.status)
        reason = str(response.reason) if response.reason is not None else None
        headers = tuple((str(name), str(value)) for name, value in response.getheaders())
        body, too_large, read_error = _bounded_read(response, body_limit)
        declared_length, length_error = _content_length(headers)
        if length_error:
            details.append(length_error)
        length_mismatch = declared_length is not None and declared_length != len(body)
        if length_mismatch:
            details.append("CONTENT_LENGTH_MISMATCH")
        if too_large:
            details.append("RESPONSE_BODY_TOO_LARGE")
        if read_error:
            details.append(read_error)

        body_complete = (
            not too_large and read_error is None and not length_mismatch and not length_error
        )
        # HTTP status has deliberate precedence over body-size and length errors.
        if status < 200 or status >= 300:
            primary_failure = "HTTP_STATUS_NOT_OK"
        elif too_large:
            primary_failure = "RESPONSE_BODY_TOO_LARGE"
        elif read_error:
            primary_failure = "RESPONSE_BODY_INCOMPLETE"
        elif length_error:
            primary_failure = "CONTENT_LENGTH_INVALID"
        elif length_mismatch:
            primary_failure = "CONTENT_LENGTH_MISMATCH"
        if body_complete:
            jsonrpc_result, jsonrpc_error, jsonrpc_failure = _parse_jsonrpc_response(
                body, method=method, params=request_params
            )
            if jsonrpc_failure is not None:
                details.append(jsonrpc_failure)
                if 200 <= status < 300 and primary_failure is None:
                    primary_failure = jsonrpc_failure
    except (OSError, ssl.SSLError, http.client.HTTPException, CaptureError) as exc:
        transport_error = f"{type(exc).__name__}:{str(exc)[:240]}"
        primary_failure = "TRANSPORT_ERROR"
        details.append(primary_failure)
    finally:
        if connection is not None:
            with suppress(OSError):
                connection.close()
        _CAPTURE_LOCK.release()

    if response_headers_received is not None:
        body_offset, body_hash = store.append_response(body)
        retained_after += len(body)
        evidence_available = _utc_now()
    completed = _utc_now()
    result = CaptureResult(
        attempt_id=attempt_id,
        request_identity_sha256=request_identity,
        request_sha256=request_hash,
        method=method,
        params=request_params,
        url=url,
        query=query,
        request_id=request_id,
        request_started_at_utc=request_started,
        response_headers_received_at_utc=response_headers_received,
        evidence_available_at_utc=evidence_available,
        capture_completed_at_utc=completed,
        http_status=status,
        http_reason=reason,
        response_headers=headers,
        body_pack_offset=body_offset,
        retained_body_bytes=len(body),
        retained_body_sha256=body_hash,
        body_complete=body_complete,
        jsonrpc_result=jsonrpc_result,
        jsonrpc_error=jsonrpc_error,
        failure_code=primary_failure,
        failure_details=tuple(details),
        aggregate_retained_bytes=retained_after,
    )
    outcome = result.to_json_value()
    outcome.update(
        {"event": "RESULT", "mission_id": mission_id, "transport_error": transport_error}
    )
    store.reserve(outcome)
    return result
