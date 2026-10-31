"""Single-attempt, bounded POST capture for the OV1 current-market diagnostic.

This module deliberately supports only a bounded set of public Deribit methods
and exact parameter sets authorized by OV1 missions. It is not a general HTTP
client or a trading interface.
"""

from __future__ import annotations

import errno
import hashlib
import http.client
import io
import json
import math
import os
import select
import socket
import ssl
import struct
import time
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from threading import Event, Lock, Thread
from typing import Protocol, cast

BASE_HOST = "www.deribit.com"
HTTP_METHOD = "POST"
_METHOD_PATHS = {
    "public/get_instruments": "/api/v2/public/get_instruments",
    "public/get_index_price": "/api/v2/public/get_index_price",
    "public/get_order_book": "/api/v2/public/get_order_book",
    "public/ticker": "/api/v2/public/ticker",
    "public/get_last_settlements_by_instrument": (
        "/api/v2/public/get_last_settlements_by_instrument"
    ),
    "public/get_delivery_prices": "/api/v2/public/get_delivery_prices",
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
    request_body_sha256: str
    request_body_bytes: int
    request_body_utf8: str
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
    jsonrpc_response_id: object | None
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
            "request_body_sha256": self.request_body_sha256,
            "request_body_bytes": self.request_body_bytes,
            "request_body_utf8": self.request_body_utf8,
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
            "jsonrpc_response_id": self.jsonrpc_response_id,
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
    return _DeadlineHTTPSConnection(host, timeout=timeout_seconds, context=context)


def _remaining_time(deadline_monotonic: float) -> float:
    remaining = deadline_monotonic - time.monotonic()
    if remaining <= 0:
        raise TimeoutError("request monotonic deadline exceeded")
    return remaining


def _wait_socket_ready(
    sock: socket.socket,
    *,
    read: bool,
    write: bool,
    deadline_monotonic: float,
) -> None:
    while True:
        remaining = _remaining_time(deadline_monotonic)
        readable, writable, exceptional = select.select(
            [sock] if read else [], [sock] if write else [], [sock], remaining
        )
        _remaining_time(deadline_monotonic)
        if exceptional:
            raise OSError("socket entered exceptional state")
        if readable or writable:
            return


def _resolve_addresses(
    host: str, port: int, *, deadline_monotonic: float
) -> list[tuple[int, int, int, str, tuple[object, ...]]]:
    """Bound blocking platform DNS lookup by the same absolute request deadline."""

    completed = Event()
    outcome: list[tuple[object, BaseException | None]] = []

    def resolve() -> None:
        try:
            outcome.append(
                (
                    socket.getaddrinfo(host, port, type=socket.SOCK_STREAM),
                    None,
                )
            )
        except BaseException as exc:  # the caller must receive resolver failures
            outcome.append((None, exc))
        finally:
            completed.set()

    Thread(target=resolve, name="ov1-deribit-dns", daemon=True).start()
    if not completed.wait(_remaining_time(deadline_monotonic)):
        raise TimeoutError("request monotonic deadline exceeded during DNS lookup")
    _remaining_time(deadline_monotonic)
    addresses, error = outcome[0]
    if error is not None:
        raise error
    return cast(list[tuple[int, int, int, str, tuple[object, ...]]], addresses)


class _DeadlineSocket:
    """Nonblocking socket adapter that applies one deadline to every I/O call."""

    def __init__(self, sock: socket.socket, deadline_monotonic: float) -> None:
        self._sock = sock
        self._deadline_monotonic = deadline_monotonic
        self._file_refs = 0
        self._close_requested = False
        self._socket_closed = False
        self._state_lock = Lock()
        self._sock.setblocking(False)

    def set_deadline(self, deadline_monotonic: float) -> None:
        self._deadline_monotonic = min(self._deadline_monotonic, deadline_monotonic)

    def settimeout(self, timeout: float | None) -> None:
        if timeout is None:
            return
        if timeout <= 0:
            raise ValueError("socket timeout must be positive")
        self.set_deadline(time.monotonic() + timeout)

    def fileno(self) -> int:
        return self._sock.fileno()

    def close(self) -> None:
        with self._state_lock:
            self._close_requested = True
            close_socket = self._file_refs == 0 and not self._socket_closed
            if close_socket:
                self._socket_closed = True
        if close_socket:
            self._sock.close()

    def _release_file(self) -> None:
        with self._state_lock:
            self._file_refs -= 1
            close_socket = (
                self._close_requested and self._file_refs == 0 and not self._socket_closed
            )
            if close_socket:
                self._socket_closed = True
        if close_socket:
            self._sock.close()

    def sendall(self, data: bytes) -> None:
        view = memoryview(data)
        sent_total = 0
        while sent_total < len(view):
            _remaining_time(self._deadline_monotonic)
            try:
                sent = self._sock.send(view[sent_total:])
            except (BlockingIOError, ssl.SSLWantWriteError):
                _wait_socket_ready(
                    self._sock,
                    read=False,
                    write=True,
                    deadline_monotonic=self._deadline_monotonic,
                )
                continue
            except ssl.SSLWantReadError:
                _wait_socket_ready(
                    self._sock,
                    read=True,
                    write=False,
                    deadline_monotonic=self._deadline_monotonic,
                )
                continue
            if sent <= 0:
                raise OSError("socket connection closed while sending")
            sent_total += sent

    def recv_into(self, buffer: object, nbytes: int = 0, flags: int = 0) -> int:
        view = memoryview(buffer)  # type: ignore[arg-type]
        count = len(view) if nbytes == 0 else min(nbytes, len(view))
        view = view[:count]
        while True:
            _remaining_time(self._deadline_monotonic)
            try:
                if flags:
                    return self._sock.recv_into(view, count, flags)
                return self._sock.recv_into(view, count)
            except (BlockingIOError, ssl.SSLWantReadError):
                _wait_socket_ready(
                    self._sock,
                    read=True,
                    write=False,
                    deadline_monotonic=self._deadline_monotonic,
                )
            except ssl.SSLWantWriteError:
                _wait_socket_ready(
                    self._sock,
                    read=False,
                    write=True,
                    deadline_monotonic=self._deadline_monotonic,
                )

    def makefile(self, mode: str, buffering: int | None = None) -> io.BufferedReader:
        if mode != "rb":
            raise OSError("the bounded HTTPS transport only supports binary response reads")
        with self._state_lock:
            if self._socket_closed:
                raise OSError("socket is closed")
            self._file_refs += 1
        try:
            raw = _DeadlineRawIO(self)
            return io.BufferedReader(raw, buffer_size=buffering or io.DEFAULT_BUFFER_SIZE)
        except BaseException:
            self._release_file()
            raise


class _DeadlineRawIO(io.RawIOBase):
    def __init__(self, sock: _DeadlineSocket) -> None:
        super().__init__()
        self._sock = sock

    def readable(self) -> bool:
        return True

    def readinto(self, buffer: object) -> int:
        if self.closed:
            raise ValueError("I/O operation on closed response stream")
        return self._sock.recv_into(buffer)

    def close(self) -> None:
        if not self.closed:
            try:
                super().close()
            finally:
                self._sock._release_file()


class _DeadlineHTTPSConnection(http.client.HTTPSConnection):
    """HTTPS connection whose DNS, connect, TLS, headers, and body share a deadline."""

    def __init__(self, host: str, *, timeout: float, context: ssl.SSLContext) -> None:
        super().__init__(host, timeout=timeout, context=context)
        self._ssl_context = context
        self._request_deadline_monotonic = time.monotonic() + timeout

    def set_deadline(self, deadline_monotonic: float) -> None:
        self._request_deadline_monotonic = min(self._request_deadline_monotonic, deadline_monotonic)
        if isinstance(self.sock, _DeadlineSocket):
            self.sock.set_deadline(self._request_deadline_monotonic)

    def connect(self) -> None:
        if getattr(self, "_tunnel_host", None) is not None:
            raise CaptureError("HTTP tunnels are outside the exact transport contract")
        port = self.port if self.port is not None else 443
        addresses = _resolve_addresses(
            self.host, port, deadline_monotonic=self._request_deadline_monotonic
        )
        failures: list[OSError] = []
        for family, socktype, proto, _canonname, sockaddr in addresses:
            raw_socket = socket.socket(family, socktype, proto)
            tls_socket: ssl.SSLSocket | None = None
            try:
                raw_socket.setblocking(False)
                error = raw_socket.connect_ex(sockaddr)
                pending_errors = {
                    errno.EINPROGRESS,
                    errno.EWOULDBLOCK,
                    errno.EALREADY,
                    errno.EINTR,
                    10035,
                    10036,
                    10037,
                }
                if error not in pending_errors | {0}:
                    raise OSError(error, os.strerror(error))
                if error:
                    _wait_socket_ready(
                        raw_socket,
                        read=False,
                        write=True,
                        deadline_monotonic=self._request_deadline_monotonic,
                    )
                    error = raw_socket.getsockopt(socket.SOL_SOCKET, socket.SO_ERROR)
                    if error:
                        raise OSError(error, os.strerror(error))
                tls_socket = self._ssl_context.wrap_socket(
                    raw_socket,
                    server_hostname=self.host,
                    do_handshake_on_connect=False,
                )
                tls_socket.setblocking(False)
                while True:
                    _remaining_time(self._request_deadline_monotonic)
                    try:
                        tls_socket.do_handshake()
                        break
                    except ssl.SSLWantReadError:
                        _wait_socket_ready(
                            tls_socket,
                            read=True,
                            write=False,
                            deadline_monotonic=self._request_deadline_monotonic,
                        )
                    except ssl.SSLWantWriteError:
                        _wait_socket_ready(
                            tls_socket,
                            read=False,
                            write=True,
                            deadline_monotonic=self._request_deadline_monotonic,
                        )
                self.sock = cast(
                    socket.socket,
                    _DeadlineSocket(tls_socket, self._request_deadline_monotonic),
                )
                return
            except TimeoutError:
                (tls_socket or raw_socket).close()
                raise
            except OSError as exc:
                (tls_socket or raw_socket).close()
                failures.append(exc)
        if failures:
            raise failures[-1]
        raise OSError("DNS returned no usable Deribit addresses")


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

    if method == "public/ticker":
        if set(params) != {"instrument_name"}:
            raise InvalidAuthorizedRequest("ticker parameters must contain only instrument_name")
        instrument = params.get("instrument_name")
        if (
            type(instrument) is not str
            or not instrument.startswith("BTC_USDC-")
            or any(char.isspace() for char in instrument)
        ):
            raise InvalidAuthorizedRequest("ticker requires one exact BTC_USDC instrument name")
        return

    if method == "public/get_last_settlements_by_instrument":
        if set(params) != {
            "instrument_name",
            "type",
            "count",
            "search_start_timestamp",
        }:
            raise InvalidAuthorizedRequest(
                "delivery-event parameters must exactly match the predeclared comparison"
            )
        if (
            params.get("instrument_name") != "BTC_USDC-27SEP26-84000-C"
            or params.get("type") != "delivery"
            or type(params.get("count")) is not int
            or params.get("count") != 2
            or type(params.get("search_start_timestamp")) is not int
            or params.get("search_start_timestamp") != 1790582400000
        ):
            raise InvalidAuthorizedRequest(
                "only the predeclared BTC_USDC option delivery-event comparison is authorized"
            )
        return

    if method == "public/get_delivery_prices":
        if set(params) != {"index_name", "offset", "count"}:
            raise InvalidAuthorizedRequest(
                "delivery-price parameters must exactly match the predeclared comparison"
            )
        if (
            params.get("index_name") != "btc_usdc"
            or type(params.get("offset")) is not int
            or params.get("offset") != 0
            or type(params.get("count")) is not int
            or params.get("count") != 1000
        ):
            raise InvalidAuthorizedRequest(
                "only the first 1,000 BTC_USDC delivery prices are authorized"
            )
        return

    raise InvalidAuthorizedRequest(f"method is outside the mission allowlist: {method}")


def _request_target(method: str, params: dict[str, object]) -> tuple[str, str, str]:
    path = _METHOD_PATHS.get(method)
    if path is None:
        raise InvalidAuthorizedRequest(f"method is outside the HTTP route allowlist: {method}")
    if type(params) is not dict:
        raise InvalidAuthorizedRequest("params must be a JSON object")
    return path, "", path


def _request_body(method: str, params: dict[str, object], request_id: int) -> bytes:
    if method not in _METHOD_PATHS:
        raise InvalidAuthorizedRequest(f"method is outside the HTTP body allowlist: {method}")
    return _canonical_json({"jsonrpc": "2.0", "method": method, "params": params, "id": request_id})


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
    # bool is deliberately rejected even though it is an int subclass.
    return type(value) is int or (type(value) is str and bool(value))


def _parse_jsonrpc_response(
    body: bytes,
    *,
    method: str,
    params: dict[str, object],
    expected_request_id: int,
) -> tuple[object | None, object | None, dict[str, object] | None, str | None]:
    try:
        decoded: object = json.loads(
            body.decode("utf-8"),
            object_pairs_hook=_unique_json_object,
            parse_constant=_reject_json_constant,
        )
    except (UnicodeDecodeError, json.JSONDecodeError, RecursionError, ValueError):
        return None, None, None, "JSON_RPC_RESPONSE_INVALID"

    if type(decoded) is not dict:
        return None, None, None, "JSON_RPC_RESPONSE_INVALID"
    envelope = cast(dict[str, object], decoded)
    response_id = envelope.get("id")
    if envelope.get("jsonrpc") != "2.0":
        return response_id, None, None, "JSON_RPC_RESPONSE_INVALID"
    if "id" not in envelope:
        return None, None, None, "JSON_RPC_RESPONSE_ID_MISSING"
    if not _valid_jsonrpc_response_id(response_id):
        return response_id, None, None, "JSON_RPC_RESPONSE_ID_INVALID"
    if response_id != expected_request_id:
        return response_id, None, None, "JSON_RPC_RESPONSE_ID_MISMATCH"

    has_result = "result" in envelope
    has_error = "error" in envelope
    if has_result == has_error:
        return response_id, None, None, "JSON_RPC_RESPONSE_INVALID"
    if has_error:
        error = envelope["error"]
        if (
            type(error) is not dict
            or type(error.get("code")) is not int
            or type(error.get("message")) is not str
        ):
            return response_id, None, None, "JSON_RPC_RESPONSE_INVALID"
        return response_id, None, cast(dict[str, object], error), "JSON_RPC_ERROR"

    result = envelope["result"]
    if method == "public/get_instruments":
        if type(result) is not list or any(type(item) is not dict for item in result):
            return response_id, None, None, "JSON_RPC_RESULT_INVALID"
    elif method == "public/get_index_price":
        if type(result) is not dict or not _finite_positive_number(result.get("index_price")):
            return response_id, None, None, "JSON_RPC_RESULT_INVALID"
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
            return response_id, None, None, "JSON_RPC_RESULT_INVALID"
    elif method == "public/ticker":
        if (
            type(result) is not dict
            or result.get("instrument_name") != params.get("instrument_name")
            or type(result.get("timestamp")) is not int
            or cast(int, result.get("timestamp", 0)) <= 0
            or type(result.get("state")) is not str
            or not cast(str, result.get("state", ""))
        ):
            return response_id, None, None, "JSON_RPC_RESULT_INVALID"
        ticker_result = cast(dict[str, object], result)
        if "delivery_price" in ticker_result:
            delivery_price = ticker_result["delivery_price"]
            if delivery_price is not None and not _finite_positive_number(delivery_price):
                return response_id, None, None, "JSON_RPC_RESULT_INVALID"
    elif method == "public/get_last_settlements_by_instrument":
        if (
            type(result) is not dict
            or type(result.get("settlements")) is not list
            or any(type(item) is not dict for item in cast(list[object], result["settlements"]))
        ):
            return response_id, None, None, "JSON_RPC_RESULT_INVALID"
    elif method == "public/get_delivery_prices":
        if (
            type(result) is not dict
            or type(result.get("records_total")) is not int
            or cast(int, result.get("records_total", -1)) < 0
            or type(result.get("data")) is not list
            or any(type(item) is not dict for item in cast(list[object], result["data"]))
        ):
            return response_id, None, None, "JSON_RPC_RESULT_INVALID"
    else:
        return response_id, None, None, "JSON_RPC_RESPONSE_INVALID"
    return response_id, result, None, None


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


def _set_request_timeout(
    connection: http.client.HTTPSConnection,
    *,
    request_deadline_monotonic: float,
    maximum_timeout_seconds: float,
) -> None:
    remaining = request_deadline_monotonic - time.monotonic()
    if remaining <= 0:
        raise TimeoutError("request monotonic deadline exceeded")
    timeout_seconds = min(maximum_timeout_seconds, remaining)
    if isinstance(connection, _DeadlineHTTPSConnection):
        connection.set_deadline(request_deadline_monotonic)
    connection.timeout = timeout_seconds
    sock = getattr(connection, "sock", None)
    if sock is not None:
        sock.settimeout(timeout_seconds)


def _bounded_read(
    response: _ReadableResponse,
    body_limit: int,
    *,
    before_read: Callable[[], None] | None = None,
    request_deadline_monotonic: float | None = None,
) -> tuple[bytes, bool, str | None]:
    data = bytearray()
    too_large = False
    read_error: str | None = None
    reader = cast(Callable[[int], bytes], response.read)
    while True:
        if (
            request_deadline_monotonic is not None
            and time.monotonic() >= request_deadline_monotonic
        ):
            read_error = "REQUEST_DEADLINE_EXCEEDED"
            break
        remaining = body_limit - len(data)
        read_size = min(READ_CHUNK_BYTES, remaining + 1)
        try:
            if before_read is not None:
                before_read()
            chunk = reader(read_size)
        except TimeoutError:
            read_error = "REQUEST_DEADLINE_EXCEEDED"
            break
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
    mission_deadline_monotonic: float | None = None,
) -> CaptureResult:
    """Durably reserve and perform exactly one authorized public HTTP POST."""

    if type(mission_id) is not str or not mission_id:
        raise ValueError("mission_id must be non-empty")
    if mission_deadline_monotonic is not None and (
        isinstance(mission_deadline_monotonic, bool)
        or not isinstance(mission_deadline_monotonic, (int, float))
        or not math.isfinite(mission_deadline_monotonic)
    ):
        raise ValueError("mission_deadline_monotonic must be finite when supplied")
    _validate_request(method, params, request_id)
    request_params = dict(params)
    path, query, request_target = _request_target(method, request_params)
    url = f"https://{BASE_HOST}{request_target}"
    request_body = _request_body(method, request_params, request_id)
    request_body_sha256 = hashlib.sha256(request_body).hexdigest()
    if (
        mission_deadline_monotonic is not None
        and mission_deadline_monotonic - time.monotonic() <= limits.timeout_seconds
    ):
        raise CaptureBudgetExceeded(
            "a full request timeout allowance does not remain before the mission deadline"
        )
    if method in {"public/get_order_book", "public/ticker"}:
        instrument = cast(str, request_params["instrument_name"])
        maximum_verified_names = 3 if method == "public/get_order_book" else 2
        if (
            type(verified_instrument_names) is not tuple
            or len(verified_instrument_names) > maximum_verified_names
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
                f"{method.rsplit('/', 1)[-1]} instrument must be one of the at most "
                f"{maximum_verified_names} verified selected instruments"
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
    request_hash = hashlib.sha256(
        HTTP_METHOD.encode("ascii") + b"\n" + url.encode("utf-8") + b"\n" + request_body
    ).hexdigest()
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
                "request_body_sha256": request_body_sha256,
                "request_id": request_id,
                "method": method,
                "params": request_params,
                "scheme": "https",
                "host": BASE_HOST,
                "path": path,
                "query": query,
                "url": url,
                "request_target": request_target,
                "request_body_bytes": len(request_body),
                "request_body_utf8": request_body.decode("utf-8"),
                "http_method": HTTP_METHOD,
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
    jsonrpc_response_id: object | None = None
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
    request_started_monotonic = time.monotonic()
    request_deadline_monotonic = request_started_monotonic + limits.timeout_seconds
    if mission_deadline_monotonic is not None:
        request_deadline_monotonic = min(request_deadline_monotonic, mission_deadline_monotonic)
    try:
        context = create_verified_tls_context()
        factory = transport_factory or _default_transport_factory
        connection = factory(BASE_HOST, context, limits.timeout_seconds)
        _set_request_timeout(
            connection,
            request_deadline_monotonic=request_deadline_monotonic,
            maximum_timeout_seconds=limits.timeout_seconds,
        )
        connection.request(
            HTTP_METHOD,
            request_target,
            body=request_body,
            headers={"Accept": "application/json", "Content-Type": "application/json"},
        )
        _set_request_timeout(
            connection,
            request_deadline_monotonic=request_deadline_monotonic,
            maximum_timeout_seconds=limits.timeout_seconds,
        )
        response = connection.getresponse()
        response_headers_received = _utc_now()
        status = int(response.status)
        reason = str(response.reason) if response.reason is not None else None
        headers = tuple((str(name), str(value)) for name, value in response.getheaders())
        body, too_large, read_error = _bounded_read(
            response,
            body_limit,
            before_read=lambda: _set_request_timeout(
                connection,
                request_deadline_monotonic=request_deadline_monotonic,
                maximum_timeout_seconds=limits.timeout_seconds,
            ),
            request_deadline_monotonic=request_deadline_monotonic,
        )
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
            primary_failure = (
                "REQUEST_DEADLINE_EXCEEDED"
                if read_error == "REQUEST_DEADLINE_EXCEEDED"
                else "RESPONSE_BODY_INCOMPLETE"
            )
        elif length_error:
            primary_failure = "CONTENT_LENGTH_INVALID"
        elif length_mismatch:
            primary_failure = "CONTENT_LENGTH_MISMATCH"
        if body_complete:
            (
                jsonrpc_response_id,
                jsonrpc_result,
                jsonrpc_error,
                jsonrpc_failure,
            ) = _parse_jsonrpc_response(
                body,
                method=method,
                params=request_params,
                expected_request_id=request_id,
            )
            if jsonrpc_failure is not None:
                details.append(jsonrpc_failure)
                if 200 <= status < 300 and primary_failure is None:
                    primary_failure = jsonrpc_failure
    except TimeoutError as exc:
        transport_error = f"{type(exc).__name__}:{str(exc)[:240]}"
        primary_failure = "REQUEST_DEADLINE_EXCEEDED"
        details.append(primary_failure)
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
        request_body_sha256=request_body_sha256,
        request_body_bytes=len(request_body),
        request_body_utf8=request_body.decode("utf-8"),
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
        jsonrpc_response_id=jsonrpc_response_id,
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
