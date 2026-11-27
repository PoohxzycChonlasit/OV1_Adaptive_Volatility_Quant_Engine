"""Mission 003 streaming capture and bounded Tardis metadata extraction.

This is deliberately scoped to the one owner-authorized exchange metadata
response and its conditional first-of-month dataset samples. It is not a
general HTTP or JSON ingestion framework.
"""

from __future__ import annotations

import ctypes
import datetime as dt
import gzip
import hashlib
import http.client
import json
import math
import os
import re
import shutil
import ssl
import time
import zlib
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import urlsplit

from ov1.market import tardis_recovery as recovery

MIB = 1024 * 1024
MAX_METADATA_IDENTITY_BYTES = 256 * MIB
MAX_METADATA_GZIP_BYTES = 128 * MIB
MAX_DATASET_ENTITY_BYTES = 16 * MIB
MAX_GZIP_EXPANDED_BYTES = 256 * MIB
MAX_MISSION_DISK_BYTES = 768 * MIB
MAX_WORKING_MEMORY_BYTES = 1536 * MIB
MAX_REQUEST_TIMEOUT_SECONDS = 180
MAX_DATASET_TIMEOUT_SECONDS = 60
CHUNK_BYTES = 64 * 1024
DISK_RESERVATION_OVERHEAD = 128 * 1024

MAX_JSON_NESTING = 128
MAX_JSON_OBJECT_MEMBERS = 4096
MAX_JSON_STRING_BYTES = 1024 * 1024
MAX_JSON_SCALAR_ARRAY_ITEMS = 128
MAX_JSON_CANDIDATES = 200_000
MAX_JSON_DATASET_GROUPS = 4096
MAX_JSON_NODES = 50_000_000
MAX_JSON_EXTRACTED_BYTES = 64 * MIB
MAX_JSON_TOP_LEVEL_NAME_BYTES = 4 * MIB
MAX_CLASSIFIED_INSTRUMENTS = 20_000
_ROOT_CAPTURE_KEYS = {"id", "name", "availableSince", "availableTo"}
_DATASET_CAPTURE_KEYS = {
    "id",
    "name",
    "type",
    "dataType",
    "dataTypes",
    "availableSince",
    "availableTo",
    "exportedSince",
    "exportedUntil",
}

_NUMBER_BYTES = frozenset(b"0123456789+-.eE")
_WHITESPACE = frozenset(b" \t\r\n")
_COMPLEX = object()


class StreamingCaptureError(ValueError):
    """Raised when the authorized request or local resource contract is invalid."""


class ReadableResponse(Protocol):
    status: int
    headers: Any

    def read(self, size: int = -1) -> bytes: ...

    def close(self) -> None: ...


class StreamTransport(Protocol):
    def __call__(
        self, url: str, *, timeout: float, accept_encoding: str
    ) -> ReadableResponse: ...


def _utc_now() -> str:
    return dt.datetime.now(dt.UTC).isoformat(timespec="microseconds").replace("+00:00", "Z")


def _process_private_bytes() -> int:
    """Read committed process memory on Windows and peak RSS elsewhere."""
    if os.name == "nt":
        class _ProcessMemoryCounters(ctypes.Structure):
            _fields_ = [
                ("cb", ctypes.c_ulong),
                ("PageFaultCount", ctypes.c_ulong),
                ("PeakWorkingSetSize", ctypes.c_size_t),
                ("WorkingSetSize", ctypes.c_size_t),
                ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                ("PagefileUsage", ctypes.c_size_t),
                ("PeakPagefileUsage", ctypes.c_size_t),
                ("PrivateUsage", ctypes.c_size_t),
            ]

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        psapi = ctypes.WinDLL("psapi", use_last_error=True)
        kernel32.GetCurrentProcess.restype = ctypes.c_void_p
        counters = _ProcessMemoryCounters()
        counters.cb = ctypes.sizeof(counters)
        get_info = psapi.GetProcessMemoryInfo
        get_info.argtypes = [ctypes.c_void_p, ctypes.POINTER(_ProcessMemoryCounters), ctypes.c_ulong]
        get_info.restype = ctypes.c_int
        if not get_info(kernel32.GetCurrentProcess(), ctypes.byref(counters), counters.cb):
            raise OSError(ctypes.get_last_error(), "GetProcessMemoryInfo failed")
        return int(counters.PrivateUsage)
    try:
        import resource
    except ImportError as exc:  # pragma: no cover - platform-dependent fallback
        raise OSError("process memory measurement is unavailable") from exc
    value = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return int(value * (1024 if value < 10**9 else 1))


def _check_memory(memory_usage: Callable[[], int], limit: int, peak: list[int]) -> int:
    observed = memory_usage()
    if isinstance(observed, bool) or not isinstance(observed, int) or observed < 0:
        raise StreamingCaptureError("process memory measurement returned an invalid value")
    peak[0] = max(peak[0], observed)
    if observed > limit:
        raise StreamingCaptureError(f"process private memory exceeds {limit} bytes")
    return observed


def _storage_bytes(paths: Iterable[Path]) -> int:
    total = 0
    seen: set[Path] = set()
    for root in paths:
        if not root.exists():
            continue
        if root.is_file():
            candidates = [root]
        elif root.is_dir():
            candidates = root.rglob("*")
        else:
            raise StreamingCaptureError(f"mission storage path is not a regular file/directory: {root}")
        for candidate in candidates:
            if candidate in seen:
                continue
            seen.add(candidate)
            if candidate.is_symlink():
                raise StreamingCaptureError(f"mission storage contains a symlink: {candidate}")
            if candidate.is_file():
                total += candidate.stat().st_size
                if total > MAX_MISSION_DISK_BYTES:
                    raise StreamingCaptureError("mission storage already exceeds the disk budget")
    return total


def _sha256_file(path: Path, *, limit: int) -> tuple[str, int]:
    digest = hashlib.sha256()
    total = 0
    with path.open("rb") as stream:
        while chunk := stream.read(CHUNK_BYTES):
            total += len(chunk)
            if total > limit:
                raise StreamingCaptureError("file grew beyond its declared byte limit")
            digest.update(chunk)
    return digest.hexdigest(), total


def _atomic_json(path: Path, value: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    if path.exists() or temporary.exists():
        raise StreamingCaptureError(f"refusing to replace existing evidence: {path}")
    encoded = (json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False) + "\n").encode(
        "utf-8"
    )
    with temporary.open("xb") as stream:
        stream.write(encoded)
        stream.flush()
        os.fsync(stream.fileno())
    os.rename(temporary, path)


class _DeadlineResponse:
    def __init__(self, response: http.client.HTTPResponse, connection: http.client.HTTPSConnection):
        self._response = response
        self._connection = connection
        self.status = response.status
        self.headers = response.headers

    def read(self, size: int = -1) -> bytes:
        return self._response.read(size)

    def set_read_timeout(self, seconds: float) -> None:
        if self._connection.sock is not None:
            self._connection.sock.settimeout(seconds)

    def close(self) -> None:
        try:
            self._response.close()
        finally:
            self._connection.close()


def _https_stream_transport(
    url: str, *, timeout: float, accept_encoding: str
) -> ReadableResponse:
    parsed = urlsplit(url)
    host = parsed.hostname
    if parsed.scheme != "https" or not host or parsed.port or parsed.query or parsed.fragment:
        raise StreamingCaptureError("streaming transport requires the fixed HTTPS identity")
    connection = http.client.HTTPSConnection(
        host, timeout=timeout, context=ssl.create_default_context()
    )
    connection.request(
        "GET",
        parsed.path,
        headers={
            "Accept": "application/json, application/gzip, application/octet-stream",
            "Accept-Encoding": accept_encoding,
            "Connection": "close",
            "User-Agent": "OV1-Tardis-Metadata-003",
        },
    )
    return _DeadlineResponse(connection.getresponse(), connection)


def _header_values(headers: list[dict[str, str]], name: str) -> list[str]:
    target = name.lower()
    return [entry["value"] for entry in headers if entry["name"].lower() == target]


def _parse_content_length(headers: list[dict[str, str]]) -> tuple[int | None, str]:
    values = _header_values(headers, "content-length")
    if not values:
        return None, "NOT_PRESENT"
    parsed: list[int] = []
    for value in values:
        for token in value.split(","):
            token = token.strip()
            if not token or not token.isascii() or not token.isdigit():
                return None, "INVALID"
            parsed.append(int(token))
    if not parsed or len(set(parsed)) != 1:
        return None, "CONFLICTING"
    return parsed[0], "VALID"


def _content_encoding(headers: list[dict[str, str]]) -> tuple[str | None, str]:
    values = _header_values(headers, "content-encoding")
    if not values:
        return "identity", "OK"
    tokens = [token.strip().lower() for value in values for token in value.split(",")]
    if len(tokens) != 1 or tokens[0] not in {"identity", "gzip"}:
        return None, "UNSUPPORTED_CONTENT_ENCODING"
    return tokens[0], "OK"


def _framing(headers: list[dict[str, str]], content_length_status: str) -> tuple[str, str]:
    transfer = [token.strip().lower() for value in _header_values(headers, "transfer-encoding") for token in value.split(",")]
    if transfer:
        if content_length_status == "VALID":
            return "INVALID", "CONTENT_LENGTH_WITH_TRANSFER_ENCODING"
        if transfer != ["chunked"]:
            return "INVALID", "UNSUPPORTED_TRANSFER_ENCODING"
        return "CHUNKED", "OK"
    if content_length_status in {"INVALID", "CONFLICTING"}:
        return "INVALID", "INVALID_CONTENT_LENGTH"
    if content_length_status == "VALID":
        return "CONTENT_LENGTH", "OK"
    return "CLOSE_DELIMITED", "OK"


def _publish_temp(temp_path: Path, final_path: Path, *, limit: int) -> tuple[str, int]:
    if final_path.exists():
        raise StreamingCaptureError(f"refusing to replace existing capture: {final_path}")
    digest_before, count_before = _sha256_file(temp_path, limit=limit)
    os.rename(temp_path, final_path)
    digest_after, count_after = _sha256_file(final_path, limit=limit)
    if count_before != count_after or digest_before != digest_after:
        raise StreamingCaptureError("atomic publication readback differs from the fsynced file")
    return digest_after, count_after


def _decode_gzip_to_file(
    encoded_path: Path,
    decoded_path: Path,
    partial_path: Path,
    *,
    decoded_limit: int,
    disk_base_bytes: int,
    disk_already_written: int,
    memory_usage: Callable[[], int],
    memory_limit: int,
    peak_memory: list[int],
    deadline: float,
    monotonic: Callable[[], float],
) -> dict[str, Any]:
    target = decoded_path.with_name(decoded_path.name + ".tmp")
    if decoded_path.exists() or partial_path.exists() or target.exists():
        raise StreamingCaptureError("refusing to replace an existing decoded capture")
    decoded_count = 0
    overflow = False
    decode_error: dict[str, str] | None = None
    try:
        with target.open("xb") as output, encoded_path.open("rb") as source:
            with gzip.GzipFile(fileobj=source, mode="rb") as decompressor:
                while True:
                    remaining = decoded_limit - decoded_count
                    chunk = decompressor.read(min(CHUNK_BYTES, remaining + 1))
                    if not chunk:
                        break
                    retained = min(len(chunk), remaining)
                    if disk_base_bytes + disk_already_written + decoded_count + retained + DISK_RESERVATION_OVERHEAD > MAX_MISSION_DISK_BYTES:
                        raise StreamingCaptureError("mission disk budget would be exceeded during gzip expansion")
                    if retained:
                        output.write(chunk[:retained])
                        decoded_count += retained
                    _check_memory(memory_usage, memory_limit, peak_memory)
                    if len(chunk) > remaining:
                        overflow = True
                        break
                    if monotonic() >= deadline:
                        raise TimeoutError("overall request deadline expired during gzip expansion")
            output.flush()
            os.fsync(output.fileno())
    except (OSError, EOFError, zlib.error, TimeoutError, StreamingCaptureError) as exc:
        decode_error = {"type": type(exc).__name__, "message": str(exc)[:500]}
        try:
            with target.open("ab") as output:
                output.flush()
                os.fsync(output.fileno())
        except OSError as persist_exc:
            target.unlink(missing_ok=True)
            return {
                "status": "PERSISTENCE_ERROR",
                "decoded_bytes_retained": decoded_count,
                "decoded_sha256": None,
                "decoded_path": None,
                "round_trip_verified": False,
                "decode_error": {"type": type(persist_exc).__name__, "message": str(persist_exc)[:500]},
            }

    if decode_error is not None or overflow:
        target_path = partial_path
        status = "DECOMPRESSED_SIZE_LIMIT" if overflow else "INVALID_OR_INCOMPLETE_GZIP"
    else:
        target_path = decoded_path
        status = "OK"
    if target.exists() and decoded_count >= 0 and target.stat().st_size >= 0:
        try:
            digest, count = _publish_temp(target, target_path, limit=decoded_limit)
        except (OSError, StreamingCaptureError) as exc:
            target.unlink(missing_ok=True)
            return {
                "status": "PERSISTENCE_ERROR",
                "decoded_bytes_retained": decoded_count,
                "decoded_sha256": None,
                "decoded_path": None,
                "round_trip_verified": False,
                "decode_error": {"type": type(exc).__name__, "message": str(exc)[:500]},
            }
    else:
        digest, count = hashlib.sha256(b"").hexdigest(), 0
    return {
        "status": status,
        "decoded_bytes_retained": count,
        "decoded_sha256": digest if status == "OK" else None,
        "decoded_partial_sha256": digest if status != "OK" and count else None,
        "decoded_path": str(target_path) if status == "OK" else None,
        "decoded_partial_path": str(target_path) if status != "OK" and count else None,
        "round_trip_verified": False,
        "decode_error": decode_error,
    }


def _verify_gzip_round_trip(encoded_path: Path, decoded_path: Path, limit: int) -> tuple[bool, str, int]:
    digest = hashlib.sha256()
    total = 0
    try:
        with encoded_path.open("rb") as encoded, gzip.GzipFile(fileobj=encoded, mode="rb") as decompressor:
            with decoded_path.open("rb") as decoded:
                while True:
                    regenerated = decompressor.read(CHUNK_BYTES)
                    retained = decoded.read(CHUNK_BYTES)
                    if regenerated != retained:
                        return False, digest.hexdigest(), total
                    if not regenerated:
                        return True, digest.hexdigest(), total
                    total += len(regenerated)
                    if total > limit:
                        return False, digest.hexdigest(), total
                    digest.update(regenerated)
    except (OSError, EOFError, zlib.error):
        return False, digest.hexdigest(), total


def capture_streaming_get(
    request: recovery.RequestIdentity,
    *,
    receipt_path: Path,
    payload_path: Path,
    partial_payload_path: Path,
    decoded_path: Path,
    partial_decoded_path: Path,
    reservation_check: Callable[[recovery.RequestIdentity], None],
    transport: StreamTransport | None = None,
    timeout_seconds: float,
    mission_storage_paths: Iterable[Path],
    disk_budget_bytes: int = MAX_MISSION_DISK_BYTES,
    memory_limit_bytes: int = MAX_WORKING_MEMORY_BYTES,
    encoded_body_limit_bytes: int | None = None,
    decoded_body_limit_bytes: int | None = None,
    memory_usage: Callable[[], int] = _process_private_bytes,
    monotonic: Callable[[], float] = time.monotonic,
) -> dict[str, Any]:
    """Reserve and make one fixed HTTPS GET while writing the body directly to disk."""
    host, path = recovery._validate_request(request)
    timeout_cap = MAX_REQUEST_TIMEOUT_SECONDS if request.kind == "metadata" else MAX_DATASET_TIMEOUT_SECONDS
    if isinstance(timeout_seconds, bool) or not 0 < timeout_seconds <= timeout_cap:
        raise StreamingCaptureError(f"timeout must be in 0..{timeout_cap} seconds for this request kind")
    if disk_budget_bytes != MAX_MISSION_DISK_BYTES:
        if disk_budget_bytes <= 0 or disk_budget_bytes > MAX_MISSION_DISK_BYTES:
            raise StreamingCaptureError("disk budget cannot exceed the owner-authorized 768 MiB")
    if memory_limit_bytes <= 0 or memory_limit_bytes > MAX_WORKING_MEMORY_BYTES:
        raise StreamingCaptureError("working-memory limit cannot exceed the authorized 1.5 GiB")
    is_metadata = request.kind == "metadata"
    accept_encoding = "gzip" if is_metadata else "identity"
    authorized_encoded_limit = (
        max(MAX_METADATA_IDENTITY_BYTES, MAX_METADATA_GZIP_BYTES)
        if is_metadata
        else MAX_DATASET_ENTITY_BYTES
    )
    authorized_decoded_limit = MAX_GZIP_EXPANDED_BYTES if is_metadata else MAX_DATASET_ENTITY_BYTES
    if encoded_body_limit_bytes is not None and not 0 < encoded_body_limit_bytes <= authorized_encoded_limit:
        raise StreamingCaptureError("encoded body test cap exceeds the owner-authorized request cap")
    if decoded_body_limit_bytes is not None and not 0 < decoded_body_limit_bytes <= authorized_decoded_limit:
        raise StreamingCaptureError("decoded body test cap exceeds the owner-authorized request cap")
    decoded_limit = min(authorized_decoded_limit, decoded_body_limit_bytes or authorized_decoded_limit)
    worst_case_bytes = (
        MAX_METADATA_GZIP_BYTES + MAX_GZIP_EXPANDED_BYTES
        if is_metadata
        else MAX_DATASET_ENTITY_BYTES * 2
    )
    memory_peak = [0]
    memory_before = _check_memory(memory_usage, memory_limit_bytes, memory_peak)
    storage_before = _storage_bytes(mission_storage_paths)
    free_disk = shutil.disk_usage(payload_path.parent).free
    if storage_before + worst_case_bytes + DISK_RESERVATION_OVERHEAD > disk_budget_bytes:
        raise StreamingCaptureError("mission disk budget cannot reserve the maximum next response")
    if free_disk < worst_case_bytes + DISK_RESERVATION_OVERHEAD:
        raise StreamingCaptureError("free disk is below the bounded response reservation")
    request_started = _utc_now()
    reservation_check(request)
    invocation_started = _utc_now()
    start = monotonic()
    deadline = start + timeout_seconds
    response: ReadableResponse | None = None
    status_code: int | None = None
    headers: list[dict[str, str]] = []
    response_received: str | None = None
    read_error: dict[str, str] | None = None
    transport_error: dict[str, str] | None = None
    persistence_error: dict[str, str] | None = None
    content_length_status = "NOT_PRESENT"
    framing = "NOT_OBSERVED"
    content_length: int | None = None
    content_encoding: str | None = None
    payload_complete = False
    over_limit = False
    overflow_sentinel_bytes = 0
    payload_count = 0
    payload_digest: str | None = None
    body_status = "NOT_RECEIVED"
    temp_path: Path | None = None
    payload_published: Path | None = None
    partial_payload_published: Path | None = None

    try:
        open_transport = transport or _https_stream_transport
        response = open_transport(request.url, timeout=timeout_seconds, accept_encoding=accept_encoding)
        response_received = _utc_now()
        if monotonic() >= deadline:
            raise TimeoutError("overall request deadline expired before response processing")
        status_code = int(response.status)
        raw_items = getattr(response.headers, "raw_items", None)
        source: Iterable[tuple[str, str]]
        if callable(raw_items):
            source = raw_items()
        elif isinstance(response.headers, Mapping):
            source = ((str(key), str(value)) for key, value in response.headers.items())
        else:
            source = ()
        headers = [
            {"name": name, "value": "[REDACTED]" if name.lower() in {"authorization", "proxy-authorization", "set-cookie"} else value}
            for name, value in source
        ]
        content_encoding, encoding_status = _content_encoding(headers)
        content_length, content_length_status = _parse_content_length(headers)
        framing, framing_error = _framing(headers, content_length_status)
        if encoding_status != "OK":
            body_status = encoding_status
        elif framing_error != "OK":
            body_status = framing_error
        elif is_metadata and content_encoding == "gzip":
            encoded_limit = min(MAX_METADATA_GZIP_BYTES, encoded_body_limit_bytes or MAX_METADATA_GZIP_BYTES)
            body_status = "READY"
        elif is_metadata:
            encoded_limit = min(MAX_METADATA_IDENTITY_BYTES, encoded_body_limit_bytes or MAX_METADATA_IDENTITY_BYTES)
            body_status = "READY"
        else:
            encoded_limit = min(MAX_DATASET_ENTITY_BYTES, encoded_body_limit_bytes or MAX_DATASET_ENTITY_BYTES)
            body_status = "READY"

        if body_status == "READY" and content_length is not None and content_length > encoded_limit:
            over_limit = True
            body_status = "DECLARED_CONTENT_LENGTH_OVER_LIMIT"
        elif body_status == "READY":
            if payload_path.exists() or partial_payload_path.exists():
                raise StreamingCaptureError("refusing to overwrite an existing payload artifact")
            payload_path.parent.mkdir(parents=True, exist_ok=True)
            temp_path = payload_path.with_name(payload_path.name + ".tmp")
            if temp_path.exists():
                raise StreamingCaptureError("refusing to overwrite an existing payload temporary")
            with temp_path.open("xb") as output:
                while True:
                    _check_memory(memory_usage, memory_limit_bytes, memory_peak)
                    remaining = encoded_limit - payload_count
                    if remaining < 0:
                        over_limit = True
                        body_status = "TRANSFER_SIZE_LIMIT"
                        break
                    if content_length is not None:
                        needed = content_length - payload_count
                        if needed <= 0:
                            payload_complete = True
                            body_status = "CONTENT_LENGTH_COMPLETE"
                            break
                        request_size = min(CHUNK_BYTES, needed)
                    else:
                        request_size = min(CHUNK_BYTES, remaining + 1)
                    remaining_time = deadline - monotonic()
                    if remaining_time <= 0:
                        raise TimeoutError("overall request deadline expired")
                    set_timeout = getattr(response, "set_read_timeout", None)
                    if callable(set_timeout):
                        set_timeout(remaining_time)
                    chunk = response.read(request_size)
                    if not chunk:
                        if content_length is None:
                            payload_complete = True
                            body_status = "EOF_COMPLETE"
                        elif payload_count == content_length:
                            payload_complete = True
                            body_status = "CONTENT_LENGTH_COMPLETE"
                        else:
                            body_status = "CONTENT_LENGTH_TRUNCATED"
                        break
                    keep = min(len(chunk), remaining)
                    if keep:
                        prospective = storage_before + payload_count + keep + DISK_RESERVATION_OVERHEAD
                        if prospective > disk_budget_bytes:
                            raise StreamingCaptureError("mission disk budget reached during response capture")
                        output.write(chunk[:keep])
                        payload_count += keep
                    if len(chunk) > remaining:
                        over_limit = True
                        overflow_sentinel_bytes = len(chunk) - keep
                        body_status = "TRANSFER_SIZE_LIMIT"
                        break
                    if monotonic() >= deadline:
                        raise TimeoutError("overall request deadline expired")
                output.flush()
                os.fsync(output.fileno())
            if temp_path.exists():
                publish_complete = payload_complete and not over_limit and body_status in {"EOF_COMPLETE", "CONTENT_LENGTH_COMPLETE"}
                destination = payload_path if publish_complete else partial_payload_path
                payload_digest, payload_count = _publish_temp(temp_path, destination, limit=encoded_limit)
                if publish_complete:
                    payload_published = destination
                elif payload_count:
                    partial_payload_published = destination
        if payload_complete and content_length is not None and payload_count != content_length:
            payload_complete = False
            body_status = "CONTENT_LENGTH_MISMATCH"
    except (
        OSError,
        TimeoutError,
        http.client.HTTPException,
        ssl.SSLError,
        StreamingCaptureError,
        MemoryError,
    ) as exc:
        target = "transport_error" if response is None else "read_error"
        error = {"type": type(exc).__name__, "message": str(exc)[:500]}
        if target == "transport_error":
            transport_error = error
        else:
            read_error = error
            body_status = "READ_INTERRUPTED"
        if temp_path is not None and temp_path.exists():
            try:
                partial = getattr(exc, "partial", b"")
                if isinstance(partial, bytes) and partial:
                    remaining = max(0, encoded_limit - payload_count)
                    keep = partial[:remaining]
                    if keep:
                        with temp_path.open("ab") as output:
                            output.write(keep)
                            output.flush()
                            os.fsync(output.fileno())
                        payload_count += len(keep)
                    if len(partial) > remaining:
                        over_limit = True
                        overflow_sentinel_bytes += len(partial) - remaining
                else:
                    with temp_path.open("ab") as output:
                        output.flush()
                        os.fsync(output.fileno())
                digest, payload_count = _publish_temp(
                    temp_path,
                    partial_payload_path,
                    limit=encoded_limit if "encoded_limit" in locals() else MAX_METADATA_IDENTITY_BYTES,
                )
                payload_digest = digest
                if payload_count:
                    partial_payload_published = partial_payload_path
            except (OSError, StreamingCaptureError) as persist_exc:
                temp_path.unlink(missing_ok=True)
                persistence_error = {"type": type(persist_exc).__name__, "message": str(persist_exc)[:500]}
    finally:
        if response is not None:
            try:
                response.close()
            except OSError as exc:
                read_error = {"type": type(exc).__name__, "message": str(exc)[:500]}

    if temp_path is not None and temp_path.exists():
        temp_path.unlink(missing_ok=True)
    if read_error is not None:
        payload_complete = False
    if framing == "CONTENT_LENGTH" and content_length is not None and payload_count != content_length:
        payload_complete = False
        body_status = "CONTENT_LENGTH_MISMATCH"
    if body_status == "CONTENT_LENGTH_TRUNCATED":
        payload_complete = False
    response_complete = payload_complete and not over_limit and read_error is None and status_code is not None
    encoded_sha = payload_digest
    decoded_sha: str | None = None
    decoded_count = 0
    decoded_file: Path | None = None
    partial_decoded_file: Path | None = None
    decoded_status = "NOT_ATTEMPTED"
    round_trip_verified: bool | None = None
    decode_error: dict[str, str] | None = None

    if response_complete and content_encoding == "identity" and payload_published is not None:
        encoded_sha = payload_digest
        if payload_count <= decoded_limit:
            decoded_sha = payload_digest
            decoded_count = payload_count
            decoded_file = payload_published
            decoded_status = "IDENTITY_BODY"
            round_trip_verified = True
        else:
            decoded_count = payload_count
            decoded_status = "DECODED_SIZE_LIMIT"
    elif response_complete and content_encoding == "gzip" and payload_published is not None:
        decode_record = _decode_gzip_to_file(
            payload_published,
            decoded_path,
            partial_decoded_path,
            decoded_limit=decoded_limit,
            disk_base_bytes=storage_before,
            disk_already_written=payload_count,
            memory_usage=memory_usage,
            memory_limit=memory_limit_bytes,
            peak_memory=memory_peak,
            deadline=deadline,
            monotonic=monotonic,
        )
        decoded_status = str(decode_record["status"])
        decoded_count = int(decode_record["decoded_bytes_retained"])
        decoded_sha = decode_record.get("decoded_sha256")
        decoded_file = Path(decode_record["decoded_path"]) if decode_record.get("decoded_path") else None
        partial_decoded_file = Path(decode_record["decoded_partial_path"]) if decode_record.get("decoded_partial_path") else None
        decode_error = decode_record.get("decode_error")
        if decoded_file is not None:
            round_trip_verified, roundtrip_sha, roundtrip_count = _verify_gzip_round_trip(
                payload_published, decoded_file, decoded_limit
            )
            round_trip_verified = bool(round_trip_verified and roundtrip_sha == decoded_sha and roundtrip_count == decoded_count)
            if not round_trip_verified:
                decoded_status = "ROUND_TRIP_MISMATCH"
                decoded_sha = None
                decoded_file = None

    request_headers = {
        "Accept-Encoding": accept_encoding,
        "authentication": False,
        "proxy_used": False,
        "redirects_followed": 0,
        "retries": 0,
        "tls_verification": "DEFAULT_TRUST_STORE_REQUIRED",
    }
    capture = {
        "schema_version": 1,
        "mission_id": "OV1_TARDIS_METADATA_COMPLETION_AND_SAMPLE_003",
        "attempt_id": request.attempt_id,
        "request": {"method": request.method, "url": request.url, "kind": request.kind, "host": host, "path": path, **request_headers, "timeout_seconds": timeout_seconds},
        "request_started_utc": request_started,
        "transport_invocation_started_utc": invocation_started,
        "response_received_utc": response_received,
        "request_completed_utc": _utc_now(),
        "http_status": status_code,
        "http_date": next((value for value in _header_values(headers, "date")), None),
        "response_headers": headers,
        "response_complete": response_complete,
        "body_complete": response_complete,
        "body_status": body_status,
        "framing": framing,
        "content_length_header_bytes": content_length,
        "content_length_status": content_length_status,
        "content_length_validation": "MATCH" if content_length is not None and payload_complete and payload_count == content_length else ("NOT_PRESENT" if content_length is None else "MISMATCH"),
        "transfer_payload_bytes_retained": payload_count,
        "overflow_sentinel_bytes_not_retained": overflow_sentinel_bytes,
        "transfer_payload_sha256": encoded_sha,
        "transfer_payload_path": str(payload_published) if payload_published else None,
        "partial_transfer_payload_path": str(partial_payload_published) if partial_payload_published else None,
        "partial_transfer_payload_sha256": payload_digest if partial_payload_published else None,
        "content_encoding": content_encoding,
        "decoded_body_bytes": decoded_count,
        "decoded_body_sha256": decoded_sha,
        "decoded_body_path": str(decoded_file) if decoded_file else None,
        "partial_decoded_body_path": str(partial_decoded_file) if partial_decoded_file else None,
        "decoded_body_status": decoded_status,
        "gzip_round_trip_verified": round_trip_verified,
        "decode_error": decode_error,
        "transport_error": transport_error,
        "read_error": read_error,
        "persistence_error": persistence_error,
        "exact_wire_byte_total_available": False,
        "resource_accounting": {
            "mission_disk_bytes_before": storage_before,
            "mission_disk_bytes_after_capture": _storage_bytes(mission_storage_paths),
            "mission_disk_budget_bytes": disk_budget_bytes,
            "free_disk_bytes_before": free_disk,
            "max_process_private_bytes_observed": max(memory_peak[0], memory_before),
            "working_memory_limit_bytes": memory_limit_bytes,
        },
    }
    _atomic_json(receipt_path, capture)
    return capture


class _JSONByteStream:
    """Small strict byte-level JSON reader that never builds the full document."""

    def __init__(
        self,
        stream: Any,
        *,
        byte_limit: int,
        memory_usage: Callable[[], int],
        memory_limit: int,
    ) -> None:
        self._stream = stream
        self._byte_limit = byte_limit
        self._memory_usage = memory_usage
        self._memory_limit = memory_limit
        self._memory_peak = [0]
        self._buffer = b""
        self._index = 0
        self.bytes_read = 0
        self.nodes = 0
        self.extracted_bytes = 0
        self.extracted_candidates = 0
        self.top_level_name_bytes = 0
        self.summary: dict[str, Any] = {
            "top_level_type": None,
            "top_level_fields": [],
            "root_fields": {},
            "available_symbols": {"shape": None, "item_count": 0, "record_type_counts": {}, "candidates": []},
            "datasets": {"shape": None, "item_count": 0, "groups": []},
            "extraction_limit_exceeded": False,
        }

    @property
    def peak_memory(self) -> int:
        return self._memory_peak[0]

    def _fill(self) -> bool:
        self._buffer = self._stream.read(CHUNK_BYTES)
        self._index = 0
        if not self._buffer:
            return False
        self.bytes_read += len(self._buffer)
        if self.bytes_read > self._byte_limit:
            raise StreamingCaptureError("decoded JSON exceeds the metadata body cap")
        _check_memory(self._memory_usage, self._memory_limit, self._memory_peak)
        return True

    def peek(self) -> int | None:
        if self._index >= len(self._buffer) and not self._fill():
            return None
        return self._buffer[self._index]

    def get(self) -> int | None:
        value = self.peek()
        if value is not None:
            self._index += 1
        return value

    def _space(self) -> None:
        while self.peek() in _WHITESPACE:
            self.get()

    def _expect(self, expected: int) -> None:
        value = self.get()
        if value != expected:
            raise ValueError(f"expected JSON byte {chr(expected)!r}, observed {value!r}")

    def _string(self) -> str:
        self._expect(ord('"'))
        token = bytearray(b'"')
        escaped = False
        while True:
            value = self.get()
            if value is None:
                raise ValueError("unterminated JSON string")
            token.append(value)
            if len(token) > MAX_JSON_STRING_BYTES:
                raise StreamingCaptureError("JSON string exceeds the bounded token limit")
            if value < 0x20:
                raise ValueError("unescaped control byte in JSON string")
            if escaped:
                escaped = False
            elif value == ord("\\"):
                escaped = True
            elif value == ord('"'):
                try:
                    decoded = json.loads(token.decode("utf-8"))
                except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
                    raise ValueError(f"invalid UTF-8/escape in JSON string: {exc}") from exc
                if not isinstance(decoded, str) or any(0xD800 <= ord(ch) <= 0xDFFF for ch in decoded):
                    raise ValueError("JSON string contains a non-scalar Unicode surrogate")
                return decoded

    def _number(self) -> int | float:
        token = bytearray()
        while (value := self.peek()) is not None and value in _NUMBER_BYTES:
            token.append(self.get())  # type: ignore[arg-type]
            if len(token) > 1024:
                raise StreamingCaptureError("JSON number exceeds the bounded token limit")
        try:
            parsed = json.loads(token.decode("ascii"))
        except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
            raise ValueError(f"invalid JSON number: {exc}") from exc
        if isinstance(parsed, float) and not math.isfinite(parsed):
            raise ValueError("non-finite JSON number")
        return parsed

    def _literal(self, literal: bytes, value: object) -> object:
        for expected in literal:
            self._expect(expected)
        return value

    def _node(self, depth: int) -> None:
        self.nodes += 1
        if depth > MAX_JSON_NESTING:
            raise StreamingCaptureError("JSON nesting exceeds the bounded depth")
        if self.nodes > MAX_JSON_NODES:
            raise StreamingCaptureError("JSON token count exceeds the bounded parser work limit")

    def _value(self, mode: str, path: tuple[str | int, ...], depth: int) -> Any:
        self._space()
        self._node(depth)
        first = self.peek()
        if first == ord("{"):
            if mode == "dataset":
                return self._object("dataset", path, depth)
            if mode == "record":
                return self._object("record", path, depth)
            self._object("ignore", path, depth)
            return _COMPLEX
        if first == ord("["):
            if mode in {"shallow", "dataset", "available_symbols", "dataset_symbols"}:
                return self._array(mode, path, depth)
            self._array("ignore", path, depth)
            return _COMPLEX
        if first == ord('"'):
            return self._string()
        if first == ord("t"):
            return self._literal(b"true", True)
        if first == ord("f"):
            return self._literal(b"false", False)
        if first == ord("n"):
            return self._literal(b"null", None)
        if first == ord("-") or first is not None and ord("0") <= first <= ord("9"):
            return self._number()
        raise ValueError(f"invalid JSON value start byte: {first!r}")

    def parse(self) -> dict[str, Any]:
        self._space()
        first = self.peek()
        if first == ord("{"):
            self.summary["top_level_type"] = "object"
            self._object("root", (), 0)
        else:
            self.summary["top_level_type"] = self._json_type(first)
            self._value("ignore", (), 0)
        self._space()
        if self.peek() is not None:
            raise ValueError("trailing non-whitespace content after the top-level JSON value")
        if self.bytes_read == 0:
            raise ValueError("empty JSON document")
        self.summary["top_level_fields"] = sorted(self.summary["top_level_fields"])
        self.summary["bytes_read"] = self.bytes_read
        self.summary["json_nodes"] = self.nodes
        self.summary["max_process_private_bytes_observed"] = self.peak_memory
        return self.summary

    @staticmethod
    def _json_type(first: int | None) -> str:
        if first is None:
            return "empty"
        if first == ord("["):
            return "array"
        if first == ord('"'):
            return "string"
        if first in {ord("t"), ord("f")}:
            return "boolean"
        if first == ord("n"):
            return "null"
        if first in _NUMBER_BYTES:
            return "number"
        return "invalid"

    def _object(self, mode: str, path: tuple[str | int, ...], depth: int) -> Any:
        self._expect(ord("{"))
        seen: set[str] = set()
        members = 0
        member_name_bytes = 0
        fields: dict[str, Any] = {}
        nested: list[str] = []
        group: dict[str, Any] = {
            "path": self._format_path(path),
            "fields": fields,
            "symbols_field": None,
            "symbol_count": 0,
            "record_type_counts": {},
            "candidate_symbols": [],
        }
        self._space()
        if self.peek() == ord("}"):
            self.get()
            if mode == "dataset":
                self._save_dataset_group(group)
            return _COMPLEX
        while True:
            self._space()
            if self.peek() != ord('"'):
                raise ValueError("JSON object member name must be a string")
            key = self._string()
            member_name_bytes += len(key.encode("utf-8"))
            if member_name_bytes > MAX_JSON_TOP_LEVEL_NAME_BYTES:
                raise StreamingCaptureError("JSON object member names exceed the bounded extraction size")
            if key in seen:
                raise ValueError(f"duplicate JSON object key: {key}")
            seen.add(key)
            members += 1
            if members > MAX_JSON_OBJECT_MEMBERS:
                raise StreamingCaptureError("JSON object has too many members")
            self._space()
            self._expect(ord(":"))
            self._space()
            if mode == "root":
                key_bytes = len(key.encode("utf-8"))
                self.top_level_name_bytes += key_bytes
                if self.top_level_name_bytes <= MAX_JSON_TOP_LEVEL_NAME_BYTES:
                    self.summary["top_level_fields"].append(key)
                else:
                    self.summary["extraction_limit_exceeded"] = True
                if key == "availableSymbols":
                    self.summary["available_symbols"]["shape"] = self._json_type(self.peek())
                    if self.peek() == ord("["):
                        self._array("available_symbols", (key,), depth + 1)
                    else:
                        self._value("ignore", (key,), depth + 1)
                elif key == "datasets":
                    self.summary["datasets"]["shape"] = self._json_type(self.peek())
                    self._value("dataset", (key,), depth + 1)
                elif key in _ROOT_CAPTURE_KEYS:
                    value = self._value("shallow", (key,), depth + 1)
                    if value is not _COMPLEX:
                        self._store_extracted(fields, key, value)
                else:
                    self._value("ignore", (key,), depth + 1)
            elif mode == "record":
                value = self._value("shallow", path + (key,), depth + 1)
                if value is _COMPLEX:
                    nested.append(key)
                else:
                    fields[key] = value
            elif mode == "dataset":
                if key in {"symbols", "availableSymbols"} and self.peek() == ord("["):
                    group["symbols_field"] = key
                    result = self._array("dataset_symbols", path + (key,), depth + 1, group=group)
                    group["symbol_count"] += result["item_count"]
                else:
                    value_mode = "shallow" if key == "dataTypes" else "dataset"
                    value = self._value(value_mode, path + (key,), depth + 1)
                    if value is not _COMPLEX and key in _DATASET_CAPTURE_KEYS:
                        self._store_extracted(fields, key, value)
                    else:
                        nested.append(key)
            else:
                self._value("ignore", path + (key,), depth + 1)
            self._space()
            separator = self.get()
            if separator == ord("}"):
                break
            if separator != ord(","):
                raise ValueError("expected comma or closing brace in JSON object")
        if mode == "root":
            self.summary["root_fields"] = fields
        elif mode == "record":
            fields["_nested_fields"] = sorted(nested) if nested else []
            return fields
        elif mode == "dataset":
            group["nested_fields"] = sorted(nested) if nested else []
            self._save_dataset_group(group)
        return _COMPLEX

    def _array(
        self,
        mode: str,
        path: tuple[str | int, ...],
        depth: int,
        *,
        group: dict[str, Any] | None = None,
    ) -> Any:
        self._expect(ord("["))
        count = 0
        scalar_values: list[Any] = []
        scalar_array_valid = True
        self._space()
        if self.peek() == ord("]"):
            self.get()
            return [] if mode == "shallow" else {"item_count": 0}
        while True:
            if mode == "available_symbols":
                item = self._value("record", path + (count,), depth + 1)
                self.summary["available_symbols"]["item_count"] += 1
                self._record_symbol_item(item, self.summary["available_symbols"], "availableSymbols")
            elif mode == "dataset_symbols":
                if group is None:
                    raise ValueError("dataset symbol array has no parent context")
                item = self._value("record", path + (count,), depth + 1)
                group["symbol_count"] += 0  # Count is added by the owning array below.
                self._record_symbol_item(item, group, self._format_path(path))
            elif mode == "dataset":
                self.summary["datasets"]["item_count"] += 1
                self._value("dataset", path + (count,), depth + 1)
            elif mode == "shallow":
                item = self._value("shallow", path + (count,), depth + 1)
                if item is _COMPLEX:
                    scalar_array_valid = False
                elif count < MAX_JSON_SCALAR_ARRAY_ITEMS:
                    scalar_values.append(item)
                else:
                    scalar_array_valid = False
            else:
                self._value("ignore", path + (count,), depth + 1)
            count += 1
            self._space()
            separator = self.get()
            if separator == ord("]"):
                break
            if separator != ord(","):
                raise ValueError("expected comma or closing bracket in JSON array")
            self._space()
        if mode == "shallow":
            return scalar_values if scalar_array_valid else _COMPLEX
        if mode == "available_symbols":
            return {"item_count": count}
        if mode == "dataset_symbols":
            return {"item_count": count}
        return _COMPLEX

    def _record_symbol_item(self, item: Any, target: dict[str, Any], source: str) -> None:
        if isinstance(item, dict):
            record = item
        elif isinstance(item, str):
            record = {"id": item, "_record_form": "string"}
        else:
            record = {"_record_form": type(item).__name__}
        type_value = record.get("type")
        type_key = type_value[:64] if isinstance(type_value, str) and len(type_value) <= 64 else (
            "LONG_TYPE_VALUE" if isinstance(type_value, str) else "MISSING_OR_NONSTRING"
        )
        counts = target.setdefault("record_type_counts", {})
        if type_key not in counts and len(counts) >= 512:
            type_key = "OTHER_TYPES"
        counts[type_key] = counts.get(type_key, 0) + 1
        if not self._potential_btc_record(record):
            return
        candidates = (
            target["candidate_symbols"]
            if "candidate_symbols" in target
            else target.setdefault("candidates", [])
        )
        estimate = self._estimate_value_bytes(record) + 128
        if (
            self.extracted_candidates >= MAX_JSON_CANDIDATES
            or self.extracted_bytes + estimate > MAX_JSON_EXTRACTED_BYTES
        ):
            self.summary["extraction_limit_exceeded"] = True
            return
        self.extracted_candidates += 1
        self.extracted_bytes += estimate
        candidates.append({"source": source, "fields": record})

    def _store_extracted(self, target: dict[str, Any], key: str, value: Any) -> None:
        estimate = len(key.encode("utf-8")) + self._estimate_value_bytes(value) + 32
        if self.extracted_bytes + estimate > MAX_JSON_EXTRACTED_BYTES:
            self.summary["extraction_limit_exceeded"] = True
            return
        self.extracted_bytes += estimate
        target[key] = value

    @staticmethod
    def _estimate_value_bytes(value: Any) -> int:
        if isinstance(value, str):
            return len(value.encode("utf-8"))
        if isinstance(value, list):
            return sum(_JSONByteStream._estimate_value_bytes(item) + 8 for item in value)
        if value is None or isinstance(value, (bool, int, float)):
            return 16
        if isinstance(value, dict):
            return sum(
                len(str(key).encode("utf-8")) + _JSONByteStream._estimate_value_bytes(item) + 16
                for key, item in value.items()
            )
        return 16

    @staticmethod
    def _potential_btc_record(record: dict[str, Any]) -> bool:
        def contains_btc(value: Any) -> bool:
            if isinstance(value, str):
                return "BTC" in value.upper()
            if isinstance(value, list):
                return any(contains_btc(item) for item in value)
            return False

        return any(contains_btc(value) for key, value in record.items() if not key.startswith("_"))

    def _save_dataset_group(self, group: dict[str, Any]) -> None:
        if group.get("symbols_field") is None and not group.get("fields"):
            return
        groups = self.summary["datasets"]["groups"]
        if len(groups) >= MAX_JSON_DATASET_GROUPS:
            self.summary["extraction_limit_exceeded"] = True
            return
        groups.append(group)

    @staticmethod
    def _format_path(path: tuple[str | int, ...]) -> str:
        rendered = "datasets"
        for item in path[1:]:
            rendered += f"[{item}]" if isinstance(item, int) else f".{item}"
        return rendered


def extract_metadata_stream(
    decoded_path: Path,
    *,
    max_decoded_bytes: int = MAX_GZIP_EXPANDED_BYTES,
    memory_limit_bytes: int = MAX_WORKING_MEMORY_BYTES,
    memory_usage: Callable[[], int] = _process_private_bytes,
) -> dict[str, Any]:
    """Validate the whole JSON stream and retain only exchange/symbol summaries."""
    if max_decoded_bytes <= 0 or max_decoded_bytes > MAX_GZIP_EXPANDED_BYTES:
        raise StreamingCaptureError("metadata parser cap exceeds the owner-authorized expansion limit")
    if decoded_path.is_symlink() or not decoded_path.is_file():
        return {"parse_status": "INVALID_INPUT_PATH", "decoded_bytes": None, "extraction": None}
    size = decoded_path.stat().st_size
    if size > max_decoded_bytes:
        return {"parse_status": "DECODED_SIZE_LIMIT", "decoded_bytes": size, "extraction": None}
    try:
        with decoded_path.open("rb") as source:
            parser = _JSONByteStream(
                source,
                byte_limit=max_decoded_bytes,
                memory_usage=memory_usage,
                memory_limit=memory_limit_bytes,
            )
            summary = parser.parse()
    except (OSError, ValueError, UnicodeError, json.JSONDecodeError, StreamingCaptureError, MemoryError) as exc:
        return {
            "parse_status": "RESOURCE_LIMIT" if isinstance(exc, (StreamingCaptureError, MemoryError)) else "INVALID_JSON",
            "parse_error": {"type": type(exc).__name__, "message": str(exc)[:500]},
            "decoded_bytes": size,
            "extraction": None,
            "max_process_private_bytes_observed": parser.peak_memory if "parser" in locals() else None,
        }
    return {
        "parse_status": "VALID_WITH_EXTRACTION_LIMIT" if summary["extraction_limit_exceeded"] else "VALID",
        "decoded_bytes": size,
        "decoded_sha256": _sha256_file(decoded_path, limit=max_decoded_bytes)[0],
        "extraction": summary,
    }


def _parse_instrument_id(symbol: str, kind: str) -> dict[str, Any] | None:
    if kind == "option":
        match = recovery._OPTION_SYMBOL.fullmatch(symbol)
        if match is None:
            return None
        date_token = match.group(1)
        try:
            expiry = dt.date(2000 + int(date_token[-2:]), dt.datetime.strptime(date_token[2:5], "%b").month, int(date_token[:2]))
        except ValueError:
            return None
        return {"expiry_date": expiry.isoformat(), "expiry_token": date_token, "strike_token": match.group(2), "side": match.group(3)}
    if kind == "future":
        match = recovery._FUTURE_SYMBOL.fullmatch(symbol)
        if match is None:
            return None
        token = match.group(1)
        try:
            expiry = dt.date(2000 + int(token[-2:]), dt.datetime.strptime(token[2:5], "%b").month, int(token[:2]))
        except ValueError:
            return None
        return {"expiry_date": expiry.isoformat(), "expiry_token": token}
    return None


def _contract_field_check(fields: dict[str, Any], kind: str, parsed_id: dict[str, Any]) -> dict[str, Any]:
    expected = {
        "base_currency": "BTC",
        "quote_currency": "USDC",
        "settlement_currency": "USDC",
        "price_index": "btc_usdc",
    }
    observed = {key: fields[key] for key in expected if key in fields}
    contradictions = [key for key, value in observed.items() if value != expected[key]]
    option_type = fields.get("option_type")
    if kind == "option" and option_type is not None:
        expected_option = "call" if parsed_id.get("side") == "C" else "put"
        if str(option_type).strip().lower() not in {expected_option, parsed_id.get("side", "").lower()}:
            contradictions.append("option_type")
    timestamp = fields.get("expiration_timestamp")
    timestamp_date: str | None = None
    if timestamp is not None:
        if isinstance(timestamp, bool) or not isinstance(timestamp, int):
            contradictions.append("expiration_timestamp_type")
        else:
            try:
                timestamp_date = dt.datetime.fromtimestamp(timestamp / 1000, tz=dt.UTC).date().isoformat()
            except (OverflowError, OSError, ValueError):
                contradictions.append("expiration_timestamp_range")
            else:
                if timestamp_date != parsed_id["expiry_date"]:
                    contradictions.append("expiration_timestamp_date_mismatch")
    return {
        "status": "CONTRADICTED" if contradictions else "VERIFIED",
        "observed_fields": observed,
        "contradictory_fields": contradictions,
        "expiration_timestamp_date": timestamp_date,
    }


def _dataset_type_evidence(group: dict[str, Any], record: dict[str, Any]) -> bool:
    values: list[Any] = []
    for source in (group.get("fields", {}), record):
        if isinstance(source, dict):
            values.extend(source.get(key) for key in ("id", "name", "type", "dataType", "dataTypes"))
    if any(value == recovery.DATA_TYPE for value in values):
        return True
    if any(isinstance(value, list) and recovery.DATA_TYPE in value for value in values):
        return True
    path_parts = re.split(r"[.\[\]]+", str(group.get("path", "")))
    return recovery.DATA_TYPE in path_parts


def _coverage_evidence(group: dict[str, Any], record: dict[str, Any]) -> dict[str, Any]:
    combined: dict[str, Any] = {}
    combined.update(group.get("fields", {}))
    combined.update(record)
    start = combined.get("availableSince")
    end = combined.get("availableTo")
    has_end = "availableTo" in combined
    sample_start = dt.datetime.combine(recovery.SAMPLE_DATE, dt.time.min, tzinfo=dt.UTC)
    sample_end = sample_start + dt.timedelta(days=1)
    parsed_start = recovery._utc_datetime(start)
    parsed_end = recovery._utc_datetime(end)
    if parsed_start is not None and parsed_start > sample_start:
        status = "CONTRADICTED"
    elif parsed_end is not None and parsed_end < sample_end:
        status = "CONTRADICTED"
    elif parsed_start is not None and parsed_end is not None:
        status = "VERIFIED"
    elif parsed_start is not None and has_end and end is None:
        status = "INFERENCE"
    else:
        status = "UNKNOWN"
    return {
        "status": status,
        "availableSince": start,
        "availableTo": end,
        "sample_date": recovery.SAMPLE_DATE.isoformat(),
        "basis": "metadata interval fields; a null availableTo is treated as an inference of open-ended availability",
    }


def classify_streaming_metadata(parsed: dict[str, Any]) -> dict[str, Any]:
    """Cross-reference complete metadata IDs with the local BTC_USDC product contract."""
    output: dict[str, Any] = {
        "classification_status": "UNKNOWN",
        "exchange_identity": "UNKNOWN",
        "schema_fields": [],
        "available_symbol_count": 0,
        "dataset_group_count": 0,
        "option_candidates": [],
        "future_candidates": [],
        "eligible_option_ids": [],
        "eligible_option_count": 0,
        "selected_option": None,
        "exact_matched_expiry_future": None,
        "dataset_requests_authorized_by_result": False,
        "limitations": [],
    }

    def report_candidate(item: dict[str, Any]) -> dict[str, Any]:
        return {
            "symbol": item["symbol"],
            "kind": item["kind"],
            "expiry_date": item["expiry_date"],
            "expiry_evidence": item["expiry_evidence"],
            "days_after_sample_date": item.get("days_after_sample_date"),
            "option_side": item.get("option_side"),
            "product_identity": item["product_identity"],
            "contract_field_check": item["contract_field_check"],
            "dataset_type_support": item["dataset_type_support"],
            "dataset_record_match_count": item["dataset_record_match_count"],
            "sample_date_coverage": item["sample_date_coverage"],
        }
    if parsed.get("parse_status") not in {"VALID", "VALID_WITH_EXTRACTION_LIMIT"}:
        output["limitations"].append("complete strict JSON extraction was not available")
        return output
    extraction = parsed.get("extraction")
    if not isinstance(extraction, dict) or extraction.get("top_level_type") != "object":
        output["limitations"].append("metadata top level is not an object")
        return output
    output["schema_fields"] = extraction.get("top_level_fields", [])
    output["exchange_identity"] = "VERIFIED" if extraction.get("root_fields", {}).get("id") == "deribit" else "CONTRADICTED"
    available = extraction.get("available_symbols", {})
    datasets = extraction.get("datasets", {})
    output["available_symbol_count"] = available.get("item_count", 0)
    output["dataset_group_count"] = len(datasets.get("groups", []))
    if output["exchange_identity"] != "VERIFIED":
        output["limitations"].append("top-level exchange id is absent or does not equal deribit")
        return output
    if extraction.get("extraction_limit_exceeded"):
        output["limitations"].append("bounded candidate/group retention limit was reached; no symbol request is eligible")
        return output

    available_by_id: dict[str, dict[str, Any]] = {}
    for item in available.get("candidates", []):
        fields = item.get("fields", {})
        symbol = fields.get("id")
        kind = fields.get("type")
        if not isinstance(symbol, str) or not isinstance(kind, str):
            continue
        if kind in {"option", "future"}:
            available_by_id[symbol] = fields
    dataset_rows_by_id: dict[str, list[tuple[dict[str, Any], dict[str, Any]]]] = {}
    for group in datasets.get("groups", []):
        for item in group.get("candidate_symbols", []):
            fields = item.get("fields", {})
            symbol = fields.get("id")
            if isinstance(symbol, str):
                dataset_rows_by_id.setdefault(symbol, []).append((group, fields))

    options: list[dict[str, Any]] = []
    futures: list[dict[str, Any]] = []
    classified_count = 0
    for symbol, fields in available_by_id.items():
        kind = fields.get("type")
        parsed_id = _parse_instrument_id(symbol, kind)
        if parsed_id is None or not symbol.startswith("BTC_USDC-"):
            continue
        contract_check = _contract_field_check(fields, kind, parsed_id)
        if contract_check["status"] == "CONTRADICTED":
            output["limitations"].append(
                f"candidate {symbol} has contradictory instrument metadata fields"
            )
            continue
        classified_count += 1
        if classified_count > MAX_CLASSIFIED_INSTRUMENTS:
            output["limitations"].append("classified BTC_USDC instrument count exceeded the bounded candidate limit")
            output["classification_status"] = "UNKNOWN"
            return output
        matching_rows = dataset_rows_by_id.get(symbol, [])
        dataset_supported = any(_dataset_type_evidence(group, record) for group, record in matching_rows)
        coverage = next(
            (
                _coverage_evidence(group, record)
                for group, record in matching_rows
                if _dataset_type_evidence(group, record)
            ),
            {"status": "UNKNOWN", "availableSince": None, "availableTo": None, "sample_date": recovery.SAMPLE_DATE.isoformat()},
        )
        item = {
            "symbol": symbol,
            "kind": kind,
            "raw_available_symbol_record": fields,
            "dataset_record_match_count": len(matching_rows),
            "dataset_record_match": matching_rows[0][1] if matching_rows else None,
            "dataset_type_support": "VERIFIED" if dataset_supported else "UNKNOWN",
            "sample_date_coverage": coverage,
            "product_identity": "VERIFIED_BY_METADATA_TYPE_AND_LOCAL_BTC_USDC_PRODUCT_MAPPING",
            "contract_field_check": contract_check,
            "expiry_date": parsed_id["expiry_date"],
            "expiry_evidence": "INFERENCE_FROM_DOCUMENTED_BTC_USDC_SYMBOL_FORMAT" if "expiration_timestamp" not in fields else "METADATA_FIELD_PRESENT",
        }
        if kind == "option":
            expiry = dt.date.fromisoformat(parsed_id["expiry_date"])
            days = (expiry - recovery.SAMPLE_DATE).days
            item["days_after_sample_date"] = days
            item["option_side"] = parsed_id["side"]
            if 1 <= days <= 7 and dataset_supported and coverage["status"] in {"VERIFIED", "INFERENCE"}:
                options.append(item)
        elif dataset_supported and coverage["status"] in {"VERIFIED", "INFERENCE"}:
            futures.append(item)
    options.sort(key=lambda item: (item["days_after_sample_date"], item["symbol"]))
    futures.sort(key=lambda item: (item["expiry_date"], item["symbol"]))
    output["option_candidates"] = [report_candidate(item) for item in options]
    output["future_candidates"] = [report_candidate(item) for item in futures]
    output["eligible_option_ids"] = [item["symbol"] for item in options]
    output["eligible_option_count"] = len(options)
    if options:
        output["selected_option"] = report_candidate(options[0])
        output["dataset_requests_authorized_by_result"] = True
        selected_expiry = options[0]["expiry_date"]
        matched = [
            item for item in futures
            if item["expiry_date"] == selected_expiry
            and item["dataset_type_support"] == "VERIFIED"
            and item["sample_date_coverage"]["status"] in {"VERIFIED", "INFERENCE"}
        ]
        if matched:
            option_fields = options[0]["raw_available_symbol_record"]
            exact_timestamp = option_fields.get("expiration_timestamp")
            timestamp_matches = [
                item
                for item in matched
                if item["raw_available_symbol_record"].get("expiration_timestamp") == exact_timestamp
                and exact_timestamp is not None
                and option_fields.get("price_index") == "btc_usdc"
                and item["raw_available_symbol_record"].get("price_index") == "btc_usdc"
            ]
            if timestamp_matches:
                output["exact_matched_expiry_future"] = report_candidate(timestamp_matches[0])
            else:
                output["limitations"].append("same date token exists, but no exact shared expiration_timestamp proves a compatible matched future")
    else:
        output["limitations"].append("no exact BTC_USDC option passed metadata type, dataset support, sample coverage, and 1-7 day expiry gates")
    output["classification_status"] = "VERIFIED" if output["eligible_option_count"] else "UNKNOWN"
    return output

