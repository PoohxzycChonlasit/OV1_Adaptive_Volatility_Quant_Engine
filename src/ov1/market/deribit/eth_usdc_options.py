"""Bounded public JSON-RPC POST access and strict parsing for ETH_USDC options.

The reader is deliberately separate from the BTC-only WebSocket normalizer. It
accepts complete, explicitly correlated Deribit JSON-RPC POST responses, records
full-body provenance, and never follows redirects or retries a request.
"""

from __future__ import annotations

import hashlib
import json
import re
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Callable, Mapping

PRODUCTION_API = "https://www.deribit.com/api/v2"
MAX_PUBLIC_RPC_REQUESTS = 12
# Compatibility name for existing mission receipts and downstream callers.
MAX_PUBLIC_GET_REQUESTS = MAX_PUBLIC_RPC_REQUESTS
MAX_INVENTORY_BODY_BYTES = 16 * 1024 * 1024
MAX_TOTAL_BODY_BYTES = 20 * 1024 * 1024
MAX_BOOK_AGE_MS = 2_000
BODY_CHUNK_BYTES = 64 * 1024
ETH_USDC_SELECTION_RULE = "ETH_USDC_LINEAR_CALL_NEAREST_105PCT_EARLIEST_1D_7D_V1"
TEMPORAL_QUALITY_SINGLE_POINT = "SINGLE_POINT_OBSERVATION"
TEMPORAL_QUALITY_EVENT_ORDERED = "EVENT_TIME_ORDERED_WITHIN_EPOCH"
TEMPORAL_QUALITY_UNQUALIFIED = "TEMPORALLY_UNQUALIFIED"
TEMPORAL_QUALITY_UNKNOWN = "UNKNOWN"
KNOWN_TEMPORAL_QUALITIES = frozenset(
    {
        TEMPORAL_QUALITY_SINGLE_POINT,
        TEMPORAL_QUALITY_EVENT_ORDERED,
        TEMPORAL_QUALITY_UNQUALIFIED,
        TEMPORAL_QUALITY_UNKNOWN,
    }
)
STRATEGY_ADMISSIBLE_TEMPORAL_QUALITIES = frozenset(
    {TEMPORAL_QUALITY_SINGLE_POINT, TEMPORAL_QUALITY_EVENT_ORDERED}
)
MIN_SUPPORTED_EPOCH_MS = 946_684_800_000  # 2000-01-01T00:00:00Z
MAX_SUPPORTED_EPOCH_MS = 32_503_679_999_999  # last millisecond before 3000-01-01
GET_TIME_WINDOW_TOLERANCE_MS = 100

_INSTRUMENT_RE = re.compile(
    r"^ETH_USDC-(?P<expiry>[0-9]{1,2}[A-Z]{3}[0-9]{2})-"
    r"(?P<strike>[0-9]+(?:\.[0-9]+)?)-(?P<kind>[CP])$"
)
_DATED_FUTURE_RE = re.compile(r"^ETH_USDC-(?P<expiry>[0-9]{1,2}[A-Z]{3}[0-9]{2})$")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_ALLOWED_METHODS = frozenset(
    {
        "public/get_time",
        "public/get_instruments",
        "public/get_index_price",
        "public/get_instrument",
        "public/get_order_book",
        "public/ticker",
    }
)

# Explicit mission contracts are shared across the freeze, evidence, and paper
# boundaries. Keep these enumerated: an unknown mission ID must remain denied.
ETH_USDC_PAPER_EVIDENCE_MISSION_IDS = frozenset(
    {
        "OV1_ETH_USDC_OPTIONS_PAPER_LIFECYCLE_003",
        "OV1_ETH_USDC_OPTIONS_PUBLIC_PAPER_CYCLE_004",
        "OV1_DERIBIT_RPC_CORRELATION_REPAIR_005",
        "OV1_ETH_USDC_OPTIONS_PUBLIC_CYCLE_006",
        "OV1_ETH_USDC_ORDER_BOOK_FRESHNESS_DIAGNOSTIC_007",
        "OV1_ETH_USDC_OPTIONS_BOOK_STREAM_008",
        "OV1_ETH_USDC_EVENT_DRIVEN_PAPER_GATE_009",
        "OV1_ETH_USDC_EVENT_DRIVEN_PUBLIC_ACCEPTANCE_010",
        "OV1_PROSPECTIVE_CAUSAL_CAPTURE_001",
        "OV1_ETH_USDC_ACTIVE_CONTRACT_READONLY_PAPER_RUNTIME_SMOKE_001",
        "OV1_ETH_USDC_PUBLIC_EVENT_AGE_AND_CLOCK_TELEMETRY_SMOKE_002",
    }
)
ETH_USDC_STREAM_PAPER_MISSION_IDS = frozenset(
    {
        "OV1_ETH_USDC_OPTIONS_BOOK_STREAM_008",
        "OV1_ETH_USDC_EVENT_DRIVEN_PAPER_GATE_009",
        "OV1_ETH_USDC_EVENT_DRIVEN_PUBLIC_ACCEPTANCE_010",
        "OV1_PROSPECTIVE_CAUSAL_CAPTURE_001",
        "OV1_ETH_USDC_ACTIVE_CONTRACT_READONLY_PAPER_RUNTIME_SMOKE_001",
        "OV1_ETH_USDC_PUBLIC_EVENT_AGE_AND_CLOCK_TELEMETRY_SMOKE_002",
    }
)
ETH_USDC_EVENT_DRIVEN_PAPER_MISSION_IDS = frozenset(
    {
        "OV1_ETH_USDC_EVENT_DRIVEN_PAPER_GATE_009",
        "OV1_ETH_USDC_EVENT_DRIVEN_PUBLIC_ACCEPTANCE_010",
        "OV1_PROSPECTIVE_CAUSAL_CAPTURE_001",
        "OV1_ETH_USDC_ACTIVE_CONTRACT_READONLY_PAPER_RUNTIME_SMOKE_001",
        "OV1_ETH_USDC_PUBLIC_EVENT_AGE_AND_CLOCK_TELEMETRY_SMOKE_002",
    }
)
ETH_USDC_OBSERVATION_ONLY_RUNTIME_MISSION_ID = (
    "OV1_ETH_USDC_PUBLIC_OBSERVATION_ONLY_RUNTIME_SMOKE_001"
)
ETH_USDC_OBSERVATION_ONLY_MISSION_IDS = frozenset({ETH_USDC_OBSERVATION_ONLY_RUNTIME_MISSION_ID})


def _no_duplicate_json_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise EthUsdcPublicDataError("JSON response contains a duplicate object key")
        result[key] = value
    return result


def _reject_json_constant(value: str) -> None:
    raise EthUsdcPublicDataError(f"JSON response contains a nonstandard number: {value}")


def _json_type_name(value: object, *, present: bool = True) -> str:
    if not present:
        return "missing"
    if value is None:
        return "null"
    if type(value) is bool:
        return "boolean"
    if type(value) is int:
        return "integer"
    if type(value) is str:
        return "string"
    if type(value) is Decimal:
        return "number"
    if type(value) is list:
        return "array"
    if type(value) is dict:
        return "object"
    return type(value).__name__


def _encode_safe_summary(summary: dict[str, object]) -> str:
    encoded = json.dumps(summary, sort_keys=True, separators=(",", ":"))
    if len(encoded) > 2048:
        return json.dumps(
            {"result_type": summary.get("result_type"), "summary_truncated": True},
            sort_keys=True,
            separators=(",", ":"),
        )
    return encoded


class EthUsdcPublicDataError(ValueError):
    """A public response or ETH_USDC market observation is invalid."""

    def __init__(
        self,
        message: str,
        *,
        reason_code: str | None = None,
        diagnostic: dict[str, object] | None = None,
    ) -> None:
        super().__init__(message)
        self.reason_code = reason_code
        self.diagnostic = diagnostic


class PublicResponseLimitExceeded(EthUsdcPublicDataError):
    """A response could not be completed inside the declared body budget."""


class PublicDataAuthorizationExpired(EthUsdcPublicDataError):
    """The mission's UTC authorization expired before a new request began."""


@dataclass(frozen=True, slots=True)
class PublicRequestEvidence:
    sequence: int
    method: str
    params: dict[str, object]
    request_url: str
    requested_at_utc: str
    received_at_utc: str | None
    http_status: int | None
    body_bytes: int
    complete: bool
    body_sha256: str | None
    content_encoding: str | None
    redirect_followed: bool = False
    retry_count: int = 0
    error_code: str | None = None
    content_type: str | None = None
    http_method: str = "POST"
    request_id: int | str | None = None
    request_id_type: str | None = None
    response_id_json: str | None = None
    response_id_type: str | None = None
    response_jsonrpc: str | None = None
    request_body_bytes: int = 0
    request_body_sha256: str | None = None
    params_sha256: str | None = None
    rpc_error_code: int | None = None
    rpc_error_message: str | None = None
    server_us_in: int | None = None
    server_us_out: int | None = None
    rejection_reason: str | None = None
    response_summary_json: str | None = None
    raw_response_bytes: bytes | None = field(default=None, repr=False, compare=False)
    received_monotonic_ns: int | None = None


@dataclass(frozen=True, slots=True)
class PublicJsonRpcResponse:
    request: PublicRequestEvidence
    result: object
    raw_body: bytes | None = None


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(
        self, req: Any, fp: Any, code: int, msg: str, headers: Any, newurl: str
    ) -> None:
        del req, fp, code, msg, headers, newurl
        return None


class BoundedDeribitPublicRpc:
    """One-process public JSON-RPC POST client with strict response caps."""

    def __init__(
        self,
        *,
        base_url: str = PRODUCTION_API,
        timeout_seconds: float = 10.0,
        capture_raw: bool = False,
        prior_request_count: int = 0,
        max_request_count: int = MAX_PUBLIC_RPC_REQUESTS,
        prior_response_body_bytes: int = 0,
        authorization_expires_at_utc: datetime | None = None,
        opener_factory: Callable[..., Any] = urllib.request.build_opener,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        if base_url != PRODUCTION_API:
            raise ValueError("ETH_USDC public recovery is pinned to the production Deribit API")
        if type(timeout_seconds) not in (int, float) or not 0 < timeout_seconds <= 30:
            raise ValueError("public POST timeout must be in (0, 30] seconds")
        if type(capture_raw) is not bool:
            raise ValueError("capture_raw must be an exact bool")
        if authorization_expires_at_utc is not None and (
            type(authorization_expires_at_utc) is not datetime
            or authorization_expires_at_utc.tzinfo is None
            or authorization_expires_at_utc.utcoffset() != timedelta(0)
        ):
            raise ValueError("authorization expiry must be an aware UTC datetime")
        if (
            type(prior_request_count) is not int
            or prior_request_count < 0
            or type(max_request_count) is not int
            or max_request_count < 1
            or max_request_count > MAX_PUBLIC_RPC_REQUESTS
            or prior_request_count > max_request_count
            or type(prior_response_body_bytes) is not int
            or prior_response_body_bytes < 0
            or prior_response_body_bytes > MAX_TOTAL_BODY_BYTES
        ):
            raise ValueError("prior public request usage must fit the mission limits")
        self.base_url = base_url.rstrip("/")
        self.timeout_seconds = float(timeout_seconds)
        self.capture_raw = capture_raw
        self.prior_request_count = prior_request_count
        self.max_request_count = max_request_count
        self.authorization_expires_at_utc = authorization_expires_at_utc
        self._opener_factory = opener_factory
        self._clock = clock
        self.requests: list[PublicRequestEvidence] = []
        self.total_body_bytes = prior_response_body_bytes

    def post(
        self,
        method: str,
        params: Mapping[str, object] | None = None,
        *,
        on_request_attempt: Callable[[int, str, str], None] | None = None,
    ) -> PublicJsonRpcResponse:
        if method not in _ALLOWED_METHODS:
            raise ValueError("method is outside the ETH_USDC public RPC allowlist")
        normalized = dict(params or {})
        self._validate_params(method, normalized)
        if self.prior_request_count + len(self.requests) >= self.max_request_count:
            raise PublicResponseLimitExceeded("maximum configured public RPC request count reached")

        url = f"{self.base_url}/{method}"
        request_time = self._clock()
        if (
            self.authorization_expires_at_utc is not None
            and request_time >= self.authorization_expires_at_utc
        ):
            raise PublicDataAuthorizationExpired(
                "mission authorization expired before public request"
            )
        requested = self._utc_text(request_time)
        sequence = self.prior_request_count + len(self.requests) + 1
        request_id: int | str = sequence
        request_payload = json.dumps(
            {"jsonrpc": "2.0", "id": request_id, "method": method, "params": normalized},
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
        request_body_sha256 = hashlib.sha256(request_payload).hexdigest()
        params_payload = json.dumps(normalized, sort_keys=True, separators=(",", ":")).encode(
            "utf-8"
        )
        params_sha256 = hashlib.sha256(params_payload).hexdigest()
        headers = {
            "Accept": "application/json",
            "Content-Type": "application/json",
            "Accept-Encoding": "identity",
        }
        req = urllib.request.Request(url, data=request_payload, headers=headers, method="POST")
        # A fresh no-redirect opener is used per call. Disable environment proxy
        # discovery so the request route is explicit; urllib has no retry layer.
        opener = self._opener_factory(_NoRedirect(), urllib.request.ProxyHandler({}))
        response: Any | None = None
        status: int | None = None
        encoding: str | None = None
        content_type: str | None = None
        body = bytearray()
        body_complete = False
        body_accounted = False
        response_id_json: str | None = None
        response_id_type: str | None = None
        response_jsonrpc: str | None = None
        rpc_error_code: int | None = None
        rpc_error_message: str | None = None
        server_us_in: int | None = None
        server_us_out: int | None = None
        rejection_reason: str | None = None
        response_summary_json: str | None = None
        try:
            if on_request_attempt is not None:
                on_request_attempt(sequence, url, requested)
            response = opener.open(req, timeout=self.timeout_seconds)
            status = int(getattr(response, "status", response.getcode()))
            if status != 200:
                raise EthUsdcPublicDataError(f"public POST returned HTTP {status}")
            headers_obj = getattr(response, "headers", {})
            content_type = str(headers_obj.get("Content-Type", "")).split(";", 1)[0].strip().lower()
            if content_type != "application/json":
                raise EthUsdcPublicDataError("response Content-Type is not application/json")
            encoding = str(headers_obj.get("Content-Encoding", "identity")).strip().lower()
            if encoding not in {"", "identity"}:
                raise EthUsdcPublicDataError("compressed Content-Encoding is not accepted")
            remaining_total = MAX_TOTAL_BODY_BYTES - self.total_body_bytes
            response_limit = (
                MAX_INVENTORY_BODY_BYTES if method == "public/get_instruments" else remaining_total
            )
            response_limit = min(response_limit, remaining_total)
            if response_limit <= 0:
                raise PublicResponseLimitExceeded("aggregate public response-body cap reached")
            content_length_raw = headers_obj.get("Content-Length")
            content_length: int | None = None
            if content_length_raw is not None:
                try:
                    content_length = int(content_length_raw)
                except (TypeError, ValueError) as exc:
                    raise EthUsdcPublicDataError("invalid Content-Length header") from exc
                if content_length < 0:
                    raise EthUsdcPublicDataError("negative Content-Length header")
                if content_length > response_limit:
                    raise PublicResponseLimitExceeded("declared response body exceeds its byte cap")
                while len(body) < content_length:
                    chunk = response.read(min(BODY_CHUNK_BYTES, content_length - len(body)))
                    if not chunk:
                        raise EthUsdcPublicDataError(
                            "HTTP response body ended before Content-Length"
                        )
                    body.extend(chunk)
            else:
                while True:
                    available = response_limit - len(body)
                    if available <= 0:
                        # Without Content-Length, EOF cannot be proven without reading past the cap.
                        raise PublicResponseLimitExceeded(
                            "response reached cap before EOF was proven"
                        )
                    chunk = response.read(min(BODY_CHUNK_BYTES, available))
                    if not chunk:
                        break
                    body.extend(chunk)
                    if len(body) == response_limit:
                        raise PublicResponseLimitExceeded(
                            "response reached cap before EOF was proven"
                        )

            body_complete = True
            self.total_body_bytes += len(body)
            body_accounted = True
            digest = hashlib.sha256(body).hexdigest()
            try:
                parsed = json.loads(
                    bytes(body).decode("utf-8"),
                    parse_float=Decimal,
                    parse_int=int,
                    parse_constant=_reject_json_constant,
                    object_pairs_hook=_no_duplicate_json_keys,
                )
            except (UnicodeDecodeError, json.JSONDecodeError, InvalidOperation) as exc:
                raise EthUsdcPublicDataError("complete response is not valid UTF-8 JSON") from exc
            if type(parsed) is dict:
                response_jsonrpc = (
                    parsed.get("jsonrpc") if type(parsed.get("jsonrpc")) is str else None
                )
                response_id = parsed.get("id")
                response_id_type = _json_type_name(response_id, present="id" in parsed)
                response_id_json = (
                    json.dumps(response_id, sort_keys=True, separators=(",", ":"), default=str)
                    if "id" in parsed
                    else None
                )
                server_us_in = parsed.get("usIn") if type(parsed.get("usIn")) is int else None
                server_us_out = parsed.get("usOut") if type(parsed.get("usOut")) is int else None
                if "result" in parsed:
                    response_summary_json = self._safe_result_summary(method, parsed["result"])
            if type(parsed) is not dict:
                rejection_reason = "response is not a JSON-RPC object"
                raise EthUsdcPublicDataError(rejection_reason)
            if response_jsonrpc != "2.0":
                rejection_reason = "response jsonrpc version is not exactly 2.0"
                raise EthUsdcPublicDataError(rejection_reason)
            response_id = parsed.get("id")
            if (
                type(response_id) not in (int, str)
                or type(response_id) is not type(request_id)
                or response_id != request_id
            ):
                rejection_reason = (
                    "JSON-RPC response ID does not match the explicit request ID type and value"
                )
                raise EthUsdcPublicDataError(rejection_reason)
            if "error" in parsed:
                rpc_error = parsed["error"]
                if type(rpc_error) is dict:
                    rpc_error_code = (
                        rpc_error.get("code") if type(rpc_error.get("code")) is int else None
                    )
                    rpc_error_message = (
                        rpc_error.get("message") if type(rpc_error.get("message")) is str else None
                    )
                rejection_reason = "JSON-RPC response contains an error"
                raise EthUsdcPublicDataError(rejection_reason)
            if "result" not in parsed:
                rejection_reason = "JSON-RPC success response has no result"
                raise EthUsdcPublicDataError(rejection_reason)
            self._validate_result(method, normalized, parsed["result"])
            received = self._utc_text(self._clock())
            evidence = PublicRequestEvidence(
                sequence=sequence,
                method=method,
                params=normalized,
                request_url=url,
                requested_at_utc=requested,
                received_at_utc=received,
                http_status=status,
                body_bytes=len(body),
                complete=True,
                body_sha256=digest,
                content_encoding=encoding,
                content_type=content_type,
                http_method="POST",
                request_id=request_id,
                request_id_type=_json_type_name(request_id),
                response_id_json=response_id_json,
                response_id_type=response_id_type,
                response_jsonrpc=response_jsonrpc,
                request_body_bytes=len(request_payload),
                request_body_sha256=request_body_sha256,
                params_sha256=params_sha256,
                rpc_error_code=rpc_error_code,
                rpc_error_message=rpc_error_message,
                server_us_in=server_us_in,
                server_us_out=server_us_out,
                response_summary_json=response_summary_json,
                received_monotonic_ns=time.monotonic_ns(),
            )
            self.requests.append(evidence)
            return PublicJsonRpcResponse(
                evidence,
                parsed["result"],
                bytes(body) if self.capture_raw else None,
            )
        except urllib.error.HTTPError as exc:
            status = int(exc.code)
            error_headers = getattr(exc, "headers", None)
            if error_headers is not None:
                content_type = (
                    str(error_headers.get("Content-Type", "")).split(";", 1)[0].strip().lower()
                )
                encoding = str(error_headers.get("Content-Encoding", "identity")).strip().lower()
            if self.capture_raw:
                remaining = max(0, MAX_TOTAL_BODY_BYTES - self.total_body_bytes)
                try:
                    error_body = exc.read(min(BODY_CHUNK_BYTES, remaining + 1)) if remaining else b""
                except OSError:
                    error_body = b""
                if error_body:
                    body.extend(error_body[:remaining])
                    if len(error_body) <= remaining:
                        body_complete = len(error_body) < BODY_CHUNK_BYTES
            self._record_failure(
                sequence=sequence,
                method=method,
                params=normalized,
                url=url,
                requested=requested,
                status=status,
                encoding=encoding,
                body=bytes(body),
                body_complete=body_complete,
                body_accounted=body_accounted,
                content_type=content_type,
                error_code="HTTP_ERROR_OR_REDIRECT" if 300 <= status < 400 else "HTTP_ERROR",
                request_id=request_id,
                request_body_bytes=len(request_payload),
                request_body_sha256=request_body_sha256,
                params_sha256=params_sha256,
                response_id_json=response_id_json,
                response_id_type=response_id_type,
                response_jsonrpc=response_jsonrpc,
                rpc_error_code=rpc_error_code,
                rpc_error_message=rpc_error_message,
                server_us_in=server_us_in,
                server_us_out=server_us_out,
                rejection_reason=f"HTTP {status} {str(exc.reason)[:120]}; no redirect or retry",
            )
            raise EthUsdcPublicDataError(
                f"public POST stopped on HTTP {status}; no redirect/retry"
            ) from exc
        except PublicResponseLimitExceeded:
            self._record_failure(
                sequence=sequence,
                method=method,
                params=normalized,
                url=url,
                requested=requested,
                status=status,
                encoding=encoding,
                body=bytes(body),
                body_complete=body_complete,
                body_accounted=body_accounted,
                content_type=content_type,
                error_code="RESPONSE_LIMIT_OR_COMPLETENESS_BREACH",
                request_id=request_id,
                request_body_bytes=len(request_payload),
                request_body_sha256=request_body_sha256,
                params_sha256=params_sha256,
                response_id_json=response_id_json,
                response_id_type=response_id_type,
                response_jsonrpc=response_jsonrpc,
                rpc_error_code=rpc_error_code,
                rpc_error_message=rpc_error_message,
                server_us_in=server_us_in,
                server_us_out=server_us_out,
                response_summary_json=response_summary_json,
                rejection_reason=rejection_reason,
            )
            raise
        except Exception as exc:
            self._record_failure(
                sequence=sequence,
                method=method,
                params=normalized,
                url=url,
                requested=requested,
                status=status,
                encoding=encoding,
                body=bytes(body),
                body_complete=body_complete,
                body_accounted=body_accounted,
                content_type=content_type,
                error_code="PUBLIC_RPC_FAILED",
                request_id=request_id,
                request_body_bytes=len(request_payload),
                request_body_sha256=request_body_sha256,
                params_sha256=params_sha256,
                response_id_json=response_id_json,
                response_id_type=response_id_type,
                response_jsonrpc=response_jsonrpc,
                rpc_error_code=rpc_error_code,
                rpc_error_message=rpc_error_message,
                server_us_in=server_us_in,
                server_us_out=server_us_out,
                response_summary_json=response_summary_json,
                rejection_reason=rejection_reason or str(exc)[:240],
            )
            raise
        finally:
            if response is not None:
                response.close()

    def _record_failure(
        self,
        *,
        sequence: int,
        method: str,
        params: dict[str, object],
        url: str,
        requested: str,
        status: int | None,
        encoding: str | None,
        body: bytes,
        body_complete: bool,
        body_accounted: bool,
        content_type: str | None,
        error_code: str,
        request_id: int | str | None = None,
        request_body_bytes: int = 0,
        request_body_sha256: str | None = None,
        params_sha256: str | None = None,
        response_id_json: str | None = None,
        response_id_type: str | None = None,
        response_jsonrpc: str | None = None,
        rpc_error_code: int | None = None,
        rpc_error_message: str | None = None,
        server_us_in: int | None = None,
        server_us_out: int | None = None,
        response_summary_json: str | None = None,
        rejection_reason: str | None = None,
    ) -> None:
        # Count consumed body bytes once. Preserve a complete-body digest even when
        # JSON or JSON-RPC validation fails after the body reached EOF.
        if not body_accounted:
            self.total_body_bytes += len(body)
        self.requests.append(
            PublicRequestEvidence(
                sequence=sequence,
                method=method,
                params=params,
                request_url=url,
                requested_at_utc=requested,
                received_at_utc=self._utc_text(self._clock()),
                http_status=status,
                body_bytes=len(body),
                complete=body_complete,
                body_sha256=hashlib.sha256(body).hexdigest() if body_complete or body else None,
                content_encoding=encoding,
                content_type=content_type,
                error_code=error_code,
                http_method="POST",
                request_id=request_id,
                request_id_type=_json_type_name(request_id) if request_id is not None else None,
                response_id_json=response_id_json,
                response_id_type=response_id_type,
                response_jsonrpc=response_jsonrpc,
                request_body_bytes=request_body_bytes,
                request_body_sha256=request_body_sha256,
                params_sha256=params_sha256,
                rpc_error_code=rpc_error_code,
                rpc_error_message=rpc_error_message,
                server_us_in=server_us_in,
                server_us_out=server_us_out,
                response_summary_json=response_summary_json,
                rejection_reason=rejection_reason,
                raw_response_bytes=bytes(body) if self.capture_raw and body else None,
                received_monotonic_ns=time.monotonic_ns(),
            )
        )

    @staticmethod
    def _safe_result_summary(method: str, result: object) -> str:
        """Return bounded, non-raw evidence for fields needed to audit this response."""

        def scalar(value: object) -> dict[str, object]:
            field: dict[str, object] = {"type": _json_type_name(value)}
            if value is None or type(value) is bool:
                field["value"] = value
            elif type(value) is int:
                field["value"] = str(value)[:96]
            elif type(value) in (str, Decimal):
                string_value = str(value)
                field["value"] = string_value[:48]
                field["value_truncated"] = len(string_value) > 48
            return field

        if type(result) is dict:
            if method == "public/ticker":
                important = (
                    "instrument_name",
                    "timestamp",
                    "best_bid_price",
                    "best_ask_price",
                )
                fields = {name: scalar(result[name]) for name in important if name in result}
                return _encode_safe_summary(
                    {
                        "result_type": "object",
                        "field_count": len(result),
                        "fields": fields,
                        "fields_omitted": max(0, len(result) - len(fields)),
                    }
                )
            if method == "public/get_order_book":
                important = (
                    "instrument_name",
                    "state",
                    "timestamp",
                    "change_id",
                    "best_bid_price",
                    "best_bid_amount",
                    "best_ask_price",
                    "best_ask_amount",
                )
                fields = {name: scalar(result[name]) for name in important if name in result}
                for name in ("bids", "asks"):
                    raw_levels = result.get(name)
                    if type(raw_levels) is list:
                        levels: list[object] = []
                        for row in raw_levels[:5]:
                            if type(row) in (list, tuple):
                                levels.append([scalar(value) for value in row[:2]])
                            else:
                                levels.append({"type": _json_type_name(row)})
                        fields[name] = {
                            "type": "array",
                            "count": len(raw_levels),
                            "top_levels": levels,
                            "levels_omitted": max(0, len(raw_levels) - len(levels)),
                        }
                    else:
                        fields[name] = {"type": _json_type_name(raw_levels, present=name in result)}
                summary: dict[str, object] = {
                    "result_type": "object",
                    "field_count": len(result),
                    "fields": fields,
                    "fields_omitted": max(0, len(result) - len(fields)),
                }
                return _encode_safe_summary(summary)
            if method == "public/get_instrument":
                important = (
                    "instrument_name",
                    "instrument_id",
                    "state",
                    "is_active",
                    "expiration_timestamp",
                    "instrument_type",
                    "kind",
                    "base_currency",
                    "quote_currency",
                    "counter_currency",
                    "settlement_currency",
                    "price_index",
                    "contract_size",
                    "min_trade_amount",
                    "tick_size",
                )
                fields = {name: scalar(result[name]) for name in important if name in result}
                summary = {
                    "result_type": "object",
                    "field_count": len(result),
                    "fields": fields,
                    "fields_omitted": max(0, len(result) - len(fields)),
                }
                return _encode_safe_summary(summary)
            fields: dict[str, object] = {}
            index_value_fields = {"index_name", "index_price", "estimated_delivery_price"}
            for raw_name in sorted(result)[:16]:
                if type(raw_name) is not str:
                    continue
                name = raw_name[:64]
                value = result[raw_name]
                field: dict[str, object] = {"type": _json_type_name(value)}
                if method == "public/get_index_price" and raw_name in index_value_fields:
                    if value is None or type(value) is bool:
                        field["value"] = value
                    elif type(value) is int:
                        field["value"] = str(value)[:96]
                    elif type(value) is str:
                        field["value"] = value[:96]
                        field["value_truncated"] = len(value) > 96
                    elif type(value) is Decimal:
                        string_value = str(value)
                        field["value"] = string_value[:96]
                        field["value_truncated"] = len(string_value) > 96
                fields[name] = field
            summary: dict[str, object] = {
                "result_type": "object",
                "field_count": len(result),
                "fields": fields,
                "fields_omitted": max(0, len(result) - len(fields)),
            }
        elif type(result) is list:
            summary = {
                "result_type": "array",
                "item_count": len(result),
                "first_item_type": _json_type_name(result[0]) if result else None,
            }
        elif method == "public/get_time":
            summary = {"result_type": _json_type_name(result), "value": scalar(result)["value"]}
        else:
            summary = {"result_type": _json_type_name(result)}
        return _encode_safe_summary(summary)

    @staticmethod
    def _validate_result(method: str, params: dict[str, object], result: object) -> None:
        if method == "public/get_instruments":
            if type(result) is not list or not result:
                raise EthUsdcPublicDataError("inventory result must be a nonempty complete array")
            expected_kind = params.get("kind")
            for row in result:
                if (
                    type(row) is not dict
                    or row.get("kind") != expected_kind
                    or row.get("settlement_currency") != "USDC"
                ):
                    raise EthUsdcPublicDataError(
                        "inventory response contains a row outside its exact kind and USDC filters"
                    )
            return
        if method == "public/get_index_price":
            if type(result) is not dict or (
                "index_name" in result and result.get("index_name") != params.get("index_name")
            ):
                raise EthUsdcPublicDataError("index result contains a conflicting index_name")
            parse_index_price(result)
            return
        if method == "public/get_time":
            parse_server_time(result)
            return
        if method == "public/ticker":
            if type(result) is not dict or result.get("instrument_name") != params.get(
                "instrument_name"
            ):
                raise EthUsdcPublicDataError(
                    "ticker result does not match the exact requested instrument_name"
                )
            _parse_epoch_milliseconds(
                result.get("timestamp"),
                reason_code="TICKER_TIMESTAMP_INVALID",
                label="ticker timestamp",
            )
            bid = _positive_decimal(result.get("best_bid_price"), "ticker best_bid_price")
            ask = _positive_decimal(result.get("best_ask_price"), "ticker best_ask_price")
            if bid > ask:
                raise EthUsdcPublicDataError("ticker best bid exceeds best ask")
            return
        if type(result) is not dict or result.get("instrument_name") != params.get(
            "instrument_name"
        ):
            raise EthUsdcPublicDataError(
                "instrument result does not match the requested instrument_name"
            )

    @staticmethod
    def _validate_params(method: str, params: dict[str, object]) -> None:
        if method == "public/get_instruments":
            if params not in (
                {"currency": "USDC", "kind": "option", "expired": False},
                {"currency": "USDC", "kind": "future", "expired": False},
            ):
                raise ValueError(
                    "inventory request must use currency=USDC, exact "
                    "option/future kind, expired=false"
                )
            return
        if method == "public/get_index_price":
            if params != {"index_name": "eth_usdc"}:
                raise ValueError("index request must name eth_usdc exactly")
            return
        if method == "public/get_time":
            if params:
                raise ValueError("get_time does not accept query parameters")
            return
        name = params.get("instrument_name")
        if type(name) is not str:
            raise ValueError("instrument requests require one exact ETH_USDC instrument ID")
        is_option = _INSTRUMENT_RE.fullmatch(name) is not None
        is_dated_future = _DATED_FUTURE_RE.fullmatch(name) is not None
        if method == "public/ticker":
            if not is_dated_future or params != {"instrument_name": name}:
                raise ValueError("public/ticker requires one exact dated ETH_USDC future ID")
            return
        if method == "public/get_instrument" and not is_option:
            raise ValueError("get_instrument may inspect only one exact ETH_USDC option ID")
        if method == "public/get_instrument" and params != {"instrument_name": name}:
            raise ValueError("get_instrument may inspect only the selected instrument")
        if method == "public/get_order_book" and not (is_option or is_dated_future):
            raise ValueError(
                "order-book requests require one exact dated ETH_USDC option or future ID"
            )
        if method == "public/get_order_book" and params != {"instrument_name": name, "depth": 5}:
            raise ValueError("order-book requests require the selected ID and fixed depth=5")

    @staticmethod
    def _utc_text(value: datetime) -> str:
        if type(value) is not datetime or value.tzinfo is None or value.utcoffset() != timedelta(0):
            raise ValueError("public request clock must return an aware UTC datetime")
        return value.isoformat(timespec="microseconds").replace("+00:00", "Z")


# Compatibility import for earlier mission code; transport is now JSON-RPC POST.
BoundedDeribitPublicGet = BoundedDeribitPublicRpc


@dataclass(frozen=True, slots=True)
class EthUsdcTickStep:
    above_price: Decimal
    tick_size: Decimal


@dataclass(frozen=True, slots=True)
class EthUsdcInstrument:
    instrument_name: str
    instrument_id: int
    option_type: str
    strike_usdc_per_eth: Decimal
    expiry_utc: datetime
    base_currency: str
    quote_currency: str
    counter_currency: str
    settlement_currency: str
    price_index: str
    instrument_type: str
    kind: str
    state: str
    is_active: bool
    contract_size_eth_per_contract: Decimal
    minimum_quantity_eth: Decimal
    quantity_increment_eth: Decimal
    tick_size_usdc_per_eth: Decimal
    tick_steps: tuple[EthUsdcTickStep, ...]
    taker_commission: Decimal

    @classmethod
    def from_api(cls, row: object) -> EthUsdcInstrument:
        if type(row) is not dict:
            raise EthUsdcPublicDataError("instrument row must be an object")
        name = row.get("instrument_name")
        match = _INSTRUMENT_RE.fullmatch(name) if type(name) is str else None
        if match is None:
            raise EthUsdcPublicDataError("instrument name is not a valid ETH_USDC option ID")
        required_identity = {
            "kind": "option",
            "instrument_type": "linear",
            "base_currency": "ETH",
            "quote_currency": "USDC",
            "counter_currency": "USDC",
            "settlement_currency": "USDC",
            "price_index": "eth_usdc",
            "state": "open",
            "is_active": True,
        }
        if any(row.get(key) != expected for key, expected in required_identity.items()):
            raise EthUsdcPublicDataError(
                "instrument identity/state is not active ETH_USDC linear option"
            )
        option_type = "call" if match.group("kind") == "C" else "put"
        if row.get("option_type") != option_type:
            raise EthUsdcPublicDataError("option type conflicts with the frozen instrument ID")
        strike = _positive_decimal(row.get("strike"), "strike")
        if strike != _positive_decimal(match.group("strike"), "instrument ID strike"):
            raise EthUsdcPublicDataError("strike value conflicts with the instrument ID")
        expiration_ms = row.get("expiration_timestamp")
        if (
            type(expiration_ms) not in (int, Decimal)
            or expiration_ms <= 0
            or Decimal(expiration_ms) != Decimal(int(expiration_ms))
        ):
            raise EthUsdcPublicDataError("expiration_timestamp must be a positive integer")
        expiration_ms = int(expiration_ms)
        epoch = datetime(1970, 1, 1, tzinfo=UTC)
        expiry = epoch + timedelta(milliseconds=expiration_ms)
        try:
            id_expiry = datetime.strptime(match.group("expiry").upper(), "%d%b%y").date()
        except ValueError as exc:
            raise EthUsdcPublicDataError("instrument ID expiry is invalid") from exc
        if expiry.date() != id_expiry or expiry.time().isoformat() != "08:00:00":
            raise EthUsdcPublicDataError(
                "expiry timestamp conflicts with the dated 08:00 UTC instrument ID"
            )
        contract_size = _positive_decimal(row.get("contract_size"), "contract_size")
        if contract_size != Decimal("1"):
            raise EthUsdcPublicDataError(
                "ETH_USDC paper adapter requires the verified 1 ETH multiplier"
            )
        minimum = _positive_decimal(row.get("min_trade_amount"), "min_trade_amount")
        increment = _positive_decimal(row.get("min_trade_amount"), "quantity increment")
        tick = _positive_decimal(row.get("tick_size"), "tick_size")
        raw_steps = row.get("tick_size_steps", [])
        if type(raw_steps) is not list:
            raise EthUsdcPublicDataError("tick_size_steps must be a list")
        steps: list[EthUsdcTickStep] = []
        for item in raw_steps:
            if type(item) is not dict:
                raise EthUsdcPublicDataError("tick schedule row must be an object")
            steps.append(
                EthUsdcTickStep(
                    _positive_decimal(item.get("above_price"), "tick boundary"),
                    _positive_decimal(item.get("tick_size"), "step tick size"),
                )
            )
        if [item.above_price for item in steps] != sorted({item.above_price for item in steps}):
            raise EthUsdcPublicDataError("tick schedule boundaries must be unique and ascending")
        instrument_id = row.get("instrument_id")
        if type(instrument_id) is not int or instrument_id <= 0:
            raise EthUsdcPublicDataError("instrument_id must be a positive integer")
        return cls(
            instrument_name=name,
            instrument_id=instrument_id,
            option_type=option_type,
            strike_usdc_per_eth=strike,
            expiry_utc=expiry,
            base_currency="ETH",
            quote_currency="USDC",
            counter_currency="USDC",
            settlement_currency="USDC",
            price_index="eth_usdc",
            instrument_type="linear",
            kind="option",
            state="open",
            is_active=True,
            contract_size_eth_per_contract=contract_size,
            minimum_quantity_eth=minimum,
            quantity_increment_eth=increment,
            tick_size_usdc_per_eth=tick,
            tick_steps=tuple(steps),
            taker_commission=_nonnegative_decimal(row.get("taker_commission"), "taker_commission"),
        )

    def effective_tick(self, price: Decimal) -> Decimal:
        if type(price) is not Decimal or not price.is_finite() or price <= 0:
            raise ValueError("price must be a finite positive Decimal")
        tick = self.tick_size_usdc_per_eth
        for step in self.tick_steps:
            if price > step.above_price:
                tick = step.tick_size
            else:
                break
        return tick

    def price_is_on_tick(self, price: Decimal) -> bool:
        tick = self.effective_tick(price)
        return (price / tick) == (price / tick).to_integral_value()


@dataclass(frozen=True, slots=True)
class EthUsdcPriceLevel:
    price_usdc_per_eth: Decimal
    amount_eth: Decimal


@dataclass(frozen=True, slots=True)
class EthUsdcOrderBook:
    instrument_name: str
    state: str
    venue_timestamp_utc: datetime
    local_requested_at_utc: datetime
    local_received_at_utc: datetime
    change_id: int
    bids: tuple[EthUsdcPriceLevel, ...]
    asks: tuple[EthUsdcPriceLevel, ...]
    source_response_sha256: str
    continuity_state: str = "UNPROVEN_SINGLE_REST_SNAPSHOT"
    # This describes event-time ordering only. It does not establish UTC clock
    # accuracy, event freshness, or trading actionability.
    temporal_quality: str = TEMPORAL_QUALITY_UNKNOWN
    temporal_quality_reason_code: str | None = None
    source_payload_sha256: str | None = None
    temporal_quality_trigger_payload_sha256: str | None = None

    @classmethod
    def from_api(
        cls,
        result: object,
        *,
        instrument: EthUsdcInstrument,
        request: PublicRequestEvidence,
    ) -> EthUsdcOrderBook:
        if type(result) is not dict:
            raise EthUsdcPublicDataError(
                "order-book result must be an object", reason_code="BOOK_DEPTH_INVALID"
            )
        if result.get("instrument_name") != instrument.instrument_name:
            raise EthUsdcPublicDataError(
                "order-book instrument does not match the frozen option",
                reason_code="BOOK_INSTRUMENT_MISMATCH",
            )
        if result.get("state") != "open":
            raise EthUsdcPublicDataError(
                "order-book state is not open", reason_code="BOOK_STATE_NOT_OPEN"
            )
        if "timestamp" not in result:
            raise EthUsdcPublicDataError(
                "book timestamp is missing", reason_code="BOOK_TIMESTAMP_MISSING"
            )
        timestamp_ms = result.get("timestamp")
        change_id = result.get("change_id")
        normalized_timestamp = _parse_epoch_milliseconds(
            timestamp_ms, reason_code="BOOK_TIMESTAMP_INVALID", label="book timestamp"
        )
        if type(change_id) is not int or change_id <= 0:
            raise EthUsdcPublicDataError(
                "book change_id must be a positive sequence value",
                reason_code="BOOK_DEPTH_INVALID",
            )
        if request.body_sha256 is None or not _SHA256_RE.fullmatch(request.body_sha256):
            raise EthUsdcPublicDataError("order-book source response lacks a complete body hash")
        try:
            bids = _parse_levels(result.get("bids"), "bids")
            asks = _parse_levels(result.get("asks"), "asks")
        except EthUsdcPublicDataError as exc:
            raise EthUsdcPublicDataError(str(exc), reason_code="BOOK_DEPTH_INVALID") from exc
        if not bids or not asks:
            raise EthUsdcPublicDataError(
                "two-sided displayed depth is required", reason_code="BOOK_DEPTH_INVALID"
            )
        if bids[0].price_usdc_per_eth >= asks[0].price_usdc_per_eth:
            raise EthUsdcPublicDataError(
                "book is crossed or locked", reason_code="BOOK_DEPTH_INVALID"
            )
        if bids != tuple(sorted(bids, key=lambda item: item.price_usdc_per_eth, reverse=True)):
            raise EthUsdcPublicDataError(
                "bid levels are not sorted best-to-worst", reason_code="BOOK_DEPTH_INVALID"
            )
        if asks != tuple(sorted(asks, key=lambda item: item.price_usdc_per_eth)):
            raise EthUsdcPublicDataError(
                "ask levels are not sorted best-to-worst", reason_code="BOOK_DEPTH_INVALID"
            )
        if any(
            not instrument.price_is_on_tick(level.price_usdc_per_eth) for level in (*bids, *asks)
        ):
            raise EthUsdcPublicDataError(
                "book contains a price outside the effective tick schedule",
                reason_code="BOOK_DEPTH_INVALID",
            )
        try:
            if (
                result.get("best_bid_price") is not None
                and _positive_decimal(result["best_bid_price"], "best bid")
                != bids[0].price_usdc_per_eth
            ):
                raise EthUsdcPublicDataError("best bid field disagrees with displayed levels")
            if (
                result.get("best_ask_price") is not None
                and _positive_decimal(result["best_ask_price"], "best ask")
                != asks[0].price_usdc_per_eth
            ):
                raise EthUsdcPublicDataError("best ask field disagrees with displayed levels")
            if (
                result.get("best_bid_amount") is not None
                and _positive_decimal(result["best_bid_amount"], "best bid amount")
                != bids[0].amount_eth
            ):
                raise EthUsdcPublicDataError("best bid amount disagrees with displayed levels")
            if (
                result.get("best_ask_amount") is not None
                and _positive_decimal(result["best_ask_amount"], "best ask amount")
                != asks[0].amount_eth
            ):
                raise EthUsdcPublicDataError("best ask amount disagrees with displayed levels")
        except EthUsdcPublicDataError as exc:
            raise EthUsdcPublicDataError(str(exc), reason_code="BOOK_DEPTH_INVALID") from exc
        try:
            requested_at = _parse_utc_text(request.requested_at_utc)
            received_at = _parse_utc_text(request.received_at_utc or "")
        except EthUsdcPublicDataError as exc:
            raise EthUsdcPublicDataError(str(exc), reason_code="CLOCK_REFERENCE_INVALID") from exc
        if received_at < requested_at:
            raise EthUsdcPublicDataError(
                "local receive timestamp precedes request time",
                reason_code="CLOCK_REFERENCE_INVALID",
            )
        return cls(
            instrument_name=instrument.instrument_name,
            state="open",
            venue_timestamp_utc=_epoch_ms_to_utc(normalized_timestamp),
            local_requested_at_utc=requested_at,
            local_received_at_utc=received_at,
            change_id=change_id,
            bids=bids,
            asks=asks,
            source_response_sha256=request.body_sha256,
            temporal_quality=TEMPORAL_QUALITY_SINGLE_POINT,
            source_payload_sha256=request.body_sha256,
        )

    def validate_temporal_quality(self) -> None:
        if (
            type(self.temporal_quality) is not str
            or self.temporal_quality not in KNOWN_TEMPORAL_QUALITIES
        ):
            raise EthUsdcPublicDataError(
                "book temporal quality is missing or unknown",
                reason_code="BOOK_TEMPORAL_QUALITY_BLOCKED",
            )
        if self.temporal_quality == TEMPORAL_QUALITY_UNQUALIFIED:
            if (
                type(self.temporal_quality_reason_code) is not str
                or self.temporal_quality_reason_code not in {
                    "EVENT_TIMESTAMP_REGRESSION",
                    "TEMPORAL_QUALITY_STICKY",
                }
                or type(self.temporal_quality_trigger_payload_sha256) is not str
                or _SHA256_RE.fullmatch(self.temporal_quality_trigger_payload_sha256) is None
            ):
                raise EthUsdcPublicDataError(
                    "unqualified book lacks its original timestamp-regression provenance",
                    reason_code="BOOK_TEMPORAL_QUALITY_BLOCKED",
                )
        elif (
            self.temporal_quality_reason_code is not None
            or self.temporal_quality_trigger_payload_sha256 is not None
        ):
            raise EthUsdcPublicDataError(
                "qualified book carries inconsistent temporal-regression metadata",
                reason_code="BOOK_TEMPORAL_QUALITY_BLOCKED",
            )
        if self.temporal_quality not in STRATEGY_ADMISSIBLE_TEMPORAL_QUALITIES:
            raise EthUsdcPublicDataError(
                "book temporal quality is missing, unknown, or unqualified",
                reason_code="BOOK_TEMPORAL_QUALITY_BLOCKED",
            )
        if self.source_payload_sha256 is None:
            raise EthUsdcPublicDataError(
                "book temporal quality is not bound to a source payload",
                reason_code="BOOK_TEMPORAL_QUALITY_BLOCKED",
            )
        if self.source_payload_sha256 is not None and (
            type(self.source_payload_sha256) is not str
            or _SHA256_RE.fullmatch(self.source_payload_sha256) is None
        ):
            raise EthUsdcPublicDataError(
                "book source payload hash is invalid",
                reason_code="BOOK_TEMPORAL_QUALITY_BLOCKED",
            )

    def validate_freshness(
        self,
        server_time_ms: int | datetime,
        *,
        max_age_ms: int = MAX_BOOK_AGE_MS,
    ) -> None:
        if type(max_age_ms) is not int or max_age_ms <= 0:
            raise EthUsdcPublicDataError(
                "freshness threshold must be a positive integer milliseconds value",
                reason_code="CLOCK_REFERENCE_INVALID",
            )
        if type(server_time_ms) is int:
            try:
                normalized_server_ms = Decimal(
                    _parse_epoch_milliseconds(
                        server_time_ms,
                        reason_code="CLOCK_REFERENCE_INVALID",
                        label="server time",
                    )
                )
            except EthUsdcPublicDataError:
                raise
        elif type(server_time_ms) is datetime:
            if server_time_ms.tzinfo is None or server_time_ms.utcoffset() != timedelta(0):
                raise EthUsdcPublicDataError(
                    "server-time datetime must be timezone-aware UTC",
                    reason_code="CLOCK_REFERENCE_INVALID",
                )
            normalized_server_ms = _datetime_to_epoch_ms(server_time_ms)
            if (
                normalized_server_ms < MIN_SUPPORTED_EPOCH_MS
                or normalized_server_ms > MAX_SUPPORTED_EPOCH_MS
            ):
                raise EthUsdcPublicDataError(
                    "server-time datetime is outside the supported epoch range",
                    reason_code="CLOCK_REFERENCE_INVALID",
                )
        else:
            raise EthUsdcPublicDataError(
                "server-time bracket is required",
                reason_code="CLOCK_REFERENCE_INVALID",
            )
        venue_ms = _datetime_to_epoch_ms(self.venue_timestamp_utc)
        age_ms = normalized_server_ms - venue_ms
        if age_ms < 0:
            raise EthUsdcPublicDataError(
                "order-book timestamp is later than the server-time reference",
                reason_code="BOOK_TIMESTAMP_FUTURE",
            )
        if age_ms > max_age_ms:
            raise EthUsdcPublicDataError(
                "order-book timestamp exceeds the maximum last-change age",
                reason_code="BOOK_LAST_CHANGE_TOO_OLD",
            )
        if self.local_received_at_utc < self.local_requested_at_utc:
            raise EthUsdcPublicDataError(
                "local receive timestamp precedes request time",
                reason_code="CLOCK_REFERENCE_INVALID",
            )


def diagnose_order_book_observation(
    result: object,
    *,
    instrument: EthUsdcInstrument,
    book_request: PublicRequestEvidence,
    get_time_before: PublicJsonRpcResponse,
    get_time_after: PublicJsonRpcResponse,
    max_age_ms: int = MAX_BOOK_AGE_MS,
) -> tuple[EthUsdcOrderBook, dict[str, object]]:
    """Validate one REST snapshot and return bounded timing/quality evidence."""
    diagnostic = _freshness_diagnostic_base(
        result,
        book_request=book_request,
        get_time_before=get_time_before,
        get_time_after=get_time_after,
        max_age_ms=max_age_ms,
    )
    try:
        before_ms, before_timing = _validate_get_time_reference(get_time_before, "before")
        after_ms, after_timing = _validate_get_time_reference(get_time_after, "after")
        diagnostic["get_time_before"] = before_timing
        diagnostic["get_time_after"] = after_timing
        diagnostic["local_clock_offset_estimates"] = {
            "before_server_minus_local_ms": before_timing[
                "local_clock_offset_server_minus_local_ms"
            ],
            "before_uncertainty_ms": before_timing["clock_offset_uncertainty_ms"],
            "after_server_minus_local_ms": after_timing["local_clock_offset_server_minus_local_ms"],
            "after_uncertainty_ms": after_timing["clock_offset_uncertainty_ms"],
        }
        if after_ms < before_ms:
            raise EthUsdcPublicDataError(
                "Deribit get_time reference regressed across the order-book request",
                reason_code="CLOCK_REFERENCE_INVALID",
            )
        if type(book_request) is not PublicRequestEvidence:
            raise EthUsdcPublicDataError(
                "order-book request receipt is missing", reason_code="CLOCK_REFERENCE_INVALID"
            )
        request_started = _parse_utc_text(book_request.requested_at_utc)
        response_received = _parse_utc_text(book_request.received_at_utc or "")
        before_received = _parse_utc_text(get_time_before.request.received_at_utc or "")
        after_requested = _parse_utc_text(get_time_after.request.requested_at_utc)
        if not (before_received <= request_started and response_received <= after_requested):
            raise EthUsdcPublicDataError(
                "local request/receive windows do not bracket the order-book request",
                reason_code="CLOCK_REFERENCE_INVALID",
            )
        book = EthUsdcOrderBook.from_api(result, instrument=instrument, request=book_request)
        book.validate_freshness(after_ms, max_age_ms=max_age_ms)
        venue_ms = _datetime_to_epoch_ms(book.venue_timestamp_utc)
        diagnostic.update(
            {
                "normalized_venue_timestamp_utc": _utc_text(book.venue_timestamp_utc),
                "computed_book_age_ms": {
                    "at_get_time_before": _decimal_text(Decimal(before_ms) - venue_ms),
                    "at_get_time_after": _decimal_text(Decimal(after_ms) - venue_ms),
                },
                "book_state": book.state,
                "change_id": book.change_id,
                "temporal_quality": book.temporal_quality,
                "best_bid": _level_payload(book.bids[0]),
                "best_ask": _level_payload(book.asks[0]),
                "displayed_bids_top_5": [_level_payload(level) for level in book.bids[:5]],
                "displayed_asks_top_5": [_level_payload(level) for level in book.asks[:5]],
                "validation": "PASS",
                "reason_code": None,
                "failing_predicate": None,
                "book_continuity": book.continuity_state,
            }
        )
        return book, diagnostic
    except EthUsdcPublicDataError as exc:
        reason_code = exc.reason_code or "CLOCK_REFERENCE_INVALID"
        diagnostic.update(
            {
                "reason_code": reason_code,
                "validation": "REJECTED",
                "failing_predicate": _freshness_predicate(reason_code),
                "reader_error": str(exc)[:240],
                "book_continuity": "UNPROVEN_SINGLE_REST_SNAPSHOT",
            }
        )
        raise EthUsdcPublicDataError(
            str(exc), reason_code=reason_code, diagnostic=diagnostic
        ) from exc


def _parse_epoch_milliseconds(
    value: object,
    *,
    reason_code: str,
    label: str,
) -> int:
    if type(value) not in (int, Decimal):
        raise EthUsdcPublicDataError(
            f"{label} must be an integer epoch-milliseconds value",
            reason_code=reason_code,
        )
    number = Decimal(value)
    if (
        not number.is_finite()
        or number != number.to_integral_value()
        or number < MIN_SUPPORTED_EPOCH_MS
        or number > MAX_SUPPORTED_EPOCH_MS
    ):
        raise EthUsdcPublicDataError(
            f"{label} is outside the supported integer epoch-milliseconds range",
            reason_code=reason_code,
        )
    return int(number)


def _epoch_ms_to_utc(value: int) -> datetime:
    return datetime(1970, 1, 1, tzinfo=UTC) + timedelta(milliseconds=value)


def _datetime_to_epoch_ms(value: datetime) -> Decimal:
    if value.tzinfo is None or value.utcoffset() != timedelta(0):
        raise EthUsdcPublicDataError(
            "timestamp datetime must be timezone-aware UTC",
            reason_code="CLOCK_REFERENCE_INVALID",
        )
    delta = value.astimezone(UTC) - datetime(1970, 1, 1, tzinfo=UTC)
    return Decimal(delta.days * 86_400_000 + delta.seconds * 1_000) + Decimal(
        delta.microseconds
    ) / Decimal(1_000)


def _datetime_to_epoch_us(value: datetime) -> int:
    delta = value.astimezone(UTC) - datetime(1970, 1, 1, tzinfo=UTC)
    return ((delta.days * 86_400 + delta.seconds) * 1_000_000) + delta.microseconds


def _utc_text(value: datetime) -> str:
    return value.astimezone(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _decimal_text(value: Decimal) -> str:
    return format(value, "f")


def _level_payload(level: EthUsdcPriceLevel) -> dict[str, str]:
    return {
        "price_usdc_per_eth": str(level.price_usdc_per_eth),
        "amount_eth": str(level.amount_eth),
    }


def _safe_diagnostic_scalar(value: object) -> object:
    if value is None or type(value) is bool:
        return value
    if type(value) in (int, Decimal, str):
        return str(value)[:96]
    return {"type": _json_type_name(value)}


def _safe_raw_levels(value: object) -> list[object]:
    if type(value) is not list:
        return []
    safe: list[object] = []
    for row in value[:5]:
        if type(row) in (list, tuple):
            safe.append([_safe_diagnostic_scalar(item) for item in row[:2]])
        else:
            safe.append({"type": _json_type_name(row)})
    return safe


def _freshness_diagnostic_base(
    result: object,
    *,
    book_request: PublicRequestEvidence,
    get_time_before: PublicJsonRpcResponse,
    get_time_after: PublicJsonRpcResponse,
    max_age_ms: int,
) -> dict[str, object]:
    is_object = type(result) is dict
    raw_timestamp = result.get("timestamp") if is_object else None
    normalized_timestamp: str | None = None
    timestamp_ms: int | None = None
    if is_object and "timestamp" in result:
        try:
            timestamp_ms = _parse_epoch_milliseconds(
                raw_timestamp,
                reason_code="BOOK_TIMESTAMP_INVALID",
                label="book timestamp",
            )
            normalized_timestamp = (
                _epoch_ms_to_utc(timestamp_ms)
                .isoformat(timespec="milliseconds")
                .replace("+00:00", "Z")
            )
        except EthUsdcPublicDataError:
            pass

    def time_ref(value: PublicJsonRpcResponse) -> dict[str, object]:
        if (
            type(value) is not PublicJsonRpcResponse
            or type(value.request) is not PublicRequestEvidence
        ):
            return {"available": False}
        return {
            "available": True,
            "value_ms": _safe_diagnostic_scalar(value.result),
            "requested_at_utc": value.request.requested_at_utc,
            "received_at_utc": value.request.received_at_utc,
            "server_us_in": value.request.server_us_in,
            "server_us_out": value.request.server_us_out,
            "response_id_json": value.request.response_id_json,
            "response_id_type": value.request.response_id_type,
            "response_jsonrpc": value.request.response_jsonrpc,
            "body_bytes": value.request.body_bytes,
            "body_sha256": value.request.body_sha256,
        }

    requested_at: datetime | None = None
    received_at: datetime | None = None
    transport_latency_ms: str | None = None
    if type(book_request) is PublicRequestEvidence:
        try:
            requested_at = _parse_utc_text(book_request.requested_at_utc)
            received_at = _parse_utc_text(book_request.received_at_utc or "")
            transport_latency_ms = _decimal_text(
                (_datetime_to_epoch_ms(received_at) - _datetime_to_epoch_ms(requested_at))
            )
        except EthUsdcPublicDataError:
            pass

    return {
        "schema_version": "OV1_ORDER_BOOK_FRESHNESS_DIAGNOSTIC_V1",
        "raw_venue_timestamp_ms": (
            _safe_diagnostic_scalar(raw_timestamp) if is_object and "timestamp" in result else None
        ),
        "raw_venue_timestamp_type": (
            _json_type_name(raw_timestamp, present="timestamp" in result)
            if is_object
            else "missing"
        ),
        "book_instrument_name": (
            _safe_diagnostic_scalar(result.get("instrument_name")) if is_object else None
        ),
        "order_book_response_sha256": getattr(book_request, "body_sha256", None),
        "normalized_venue_timestamp_utc": normalized_timestamp,
        "local_request_utc": (
            requested_at.isoformat(timespec="microseconds").replace("+00:00", "Z")
            if requested_at is not None
            else getattr(book_request, "requested_at_utc", None)
        ),
        "local_receive_utc": (
            received_at.isoformat(timespec="microseconds").replace("+00:00", "Z")
            if received_at is not None
            else getattr(book_request, "received_at_utc", None)
        ),
        "snapshot_transport_latency_ms": transport_latency_ms,
        "order_book_server_us_in": getattr(book_request, "server_us_in", None),
        "order_book_server_us_out": getattr(book_request, "server_us_out", None),
        "get_time_before": time_ref(get_time_before),
        "get_time_after": time_ref(get_time_after),
        "local_clock_offset_estimates": {
            "before_server_minus_local_ms": None,
            "before_uncertainty_ms": None,
            "after_server_minus_local_ms": None,
            "after_uncertainty_ms": None,
        },
        "computed_book_age_ms": {
            "at_get_time_before": (
                _decimal_text(Decimal(parse_server_time(get_time_before.result)) - timestamp_ms)
                if timestamp_ms is not None
                and type(get_time_before) is PublicJsonRpcResponse
                and type(get_time_before.result) is int
                and MIN_SUPPORTED_EPOCH_MS <= get_time_before.result <= MAX_SUPPORTED_EPOCH_MS
                else None
            ),
            "at_get_time_after": (
                _decimal_text(Decimal(parse_server_time(get_time_after.result)) - timestamp_ms)
                if timestamp_ms is not None
                and type(get_time_after) is PublicJsonRpcResponse
                and type(get_time_after.result) is int
                and MIN_SUPPORTED_EPOCH_MS <= get_time_after.result <= MAX_SUPPORTED_EPOCH_MS
                else None
            ),
        },
        "accepted_freshness_threshold_ms": max_age_ms,
        "book_state": _safe_diagnostic_scalar(result.get("state")) if is_object else None,
        "change_id": _safe_diagnostic_scalar(result.get("change_id")) if is_object else None,
        "best_bid": {
            "price_usdc_per_eth": _safe_diagnostic_scalar(result.get("best_bid_price")),
            "amount_eth": _safe_diagnostic_scalar(result.get("best_bid_amount")),
        }
        if is_object
        else None,
        "best_ask": {
            "price_usdc_per_eth": _safe_diagnostic_scalar(result.get("best_ask_price")),
            "amount_eth": _safe_diagnostic_scalar(result.get("best_ask_amount")),
        }
        if is_object
        else None,
        "displayed_bids_top_5": _safe_raw_levels(result.get("bids")) if is_object else [],
        "displayed_asks_top_5": _safe_raw_levels(result.get("asks")) if is_object else [],
        "book_continuity": "UNPROVEN_SINGLE_REST_SNAPSHOT",
        "validation": "NOT_EVALUATED",
        "reason_code": None,
        "failing_predicate": None,
    }


def _validate_get_time_reference(
    response: PublicJsonRpcResponse,
    label: str,
) -> tuple[int, dict[str, object]]:
    if (
        type(response) is not PublicJsonRpcResponse
        or type(response.request) is not PublicRequestEvidence
    ):
        raise EthUsdcPublicDataError(
            f"{label} get_time response is unavailable", reason_code="CLOCK_REFERENCE_INVALID"
        )
    request = response.request
    if (
        request.method != "public/get_time"
        or request.params != {}
        or request.http_method != "POST"
        or request.http_status != 200
        or not request.complete
        or request.body_bytes <= 0
        or type(request.body_sha256) is not str
        or not _SHA256_RE.fullmatch(request.body_sha256)
        or request.response_jsonrpc != "2.0"
        or type(request.request_id) not in (int, str)
        or request.request_id_type != _json_type_name(request.request_id)
        or request.response_id_type != request.request_id_type
        or request.response_id_json
        != json.dumps(request.request_id, sort_keys=True, separators=(",", ":"))
        or request.retry_count != 0
        or request.redirect_followed
    ):
        raise EthUsdcPublicDataError(
            f"{label} get_time receipt is incomplete or uncorrelated",
            reason_code="CLOCK_REFERENCE_INVALID",
        )
    time_ms = parse_server_time(response.result)
    request_started = _parse_utc_text(request.requested_at_utc)
    response_received = _parse_utc_text(request.received_at_utc or "")
    if response_received < request_started:
        raise EthUsdcPublicDataError(
            f"{label} get_time local clock regressed during the response",
            reason_code="CLOCK_REFERENCE_INVALID",
        )
    server_in = request.server_us_in
    server_out = request.server_us_out
    min_epoch_us = MIN_SUPPORTED_EPOCH_MS * 1_000
    max_epoch_us = MAX_SUPPORTED_EPOCH_MS * 1_000
    if (
        type(server_in) is not int
        or type(server_out) is not int
        or not min_epoch_us <= server_in <= max_epoch_us
        or not min_epoch_us <= server_out <= max_epoch_us
        or server_out < server_in
    ):
        raise EthUsdcPublicDataError(
            f"{label} get_time server timing fields are missing or invalid",
            reason_code="CLOCK_REFERENCE_INVALID",
        )
    time_us = Decimal(time_ms) * Decimal(1_000)
    tolerance_us = Decimal(GET_TIME_WINDOW_TOLERANCE_MS * 1_000)
    if time_us < Decimal(server_in) - tolerance_us or time_us > Decimal(server_out) + tolerance_us:
        raise EthUsdcPublicDataError(
            f"{label} get_time value conflicts with its Deribit server timing window",
            reason_code="CLOCK_REFERENCE_INVALID",
        )

    local_send_us = _datetime_to_epoch_us(request_started)
    local_receive_us = _datetime_to_epoch_us(response_received)
    offset_us = (
        Decimal(server_in - local_send_us) + Decimal(server_out - local_receive_us)
    ) / Decimal(2)
    local_elapsed_us = local_receive_us - local_send_us
    server_elapsed_us = server_out - server_in
    uncertainty_us = (
        Decimal(local_elapsed_us - server_elapsed_us) / Decimal(2)
        if local_elapsed_us >= server_elapsed_us
        else None
    )
    timing = {
        "value_ms": time_ms,
        "requested_at_utc": request.requested_at_utc,
        "received_at_utc": request.received_at_utc,
        "server_us_in": server_in,
        "server_us_out": server_out,
        "body_bytes": request.body_bytes,
        "body_sha256": request.body_sha256,
        "local_clock_offset_server_minus_local_ms": _decimal_text(offset_us / Decimal(1_000)),
        "clock_offset_uncertainty_ms": (
            _decimal_text(uncertainty_us / Decimal(1_000)) if uncertainty_us is not None else None
        ),
    }
    return time_ms, timing


def _freshness_predicate(reason_code: str) -> str:
    return {
        "BOOK_TIMESTAMP_MISSING": "result.timestamp is present",
        "BOOK_TIMESTAMP_INVALID": (
            "result.timestamp is an exact integer epoch-milliseconds value in the supported range; "
            "seconds and microseconds are rejected"
        ),
        "BOOK_TIMESTAMP_FUTURE": "book timestamp is no later than the after-book get_time value",
        "BOOK_LAST_CHANGE_TOO_OLD": "after-book get_time minus book timestamp is at most 2000 ms",
        "CLOCK_REFERENCE_INVALID": (
            "both correlated UTC get_time responses, local windows, server timing fields, "
            "and monotonic bracket are valid"
        ),
        "BOOK_STATE_NOT_OPEN": "result.state equals open",
        "BOOK_DEPTH_INVALID": (
            "bids and asks are finite, positive, nonempty, sorted, tick-valid, uncrossed, "
            "and displayed quantities agree with top levels"
        ),
        "BOOK_INSTRUMENT_MISMATCH": "result.instrument_name equals the frozen instrument ID",
    }.get(reason_code, "all required order-book observation predicates pass")


@dataclass(frozen=True, slots=True)
class FrozenEthUsdcCandidate:
    instrument: EthUsdcInstrument
    forward_index_usdc_per_eth: Decimal
    selection_cutoff_utc: datetime
    threshold_usdc_per_eth: Decimal
    inventory_body_sha256: str
    eligible_call_count: int
    selection_rule: str = ETH_USDC_SELECTION_RULE
    index_body_sha256: str | None = None
    index_requested_at_utc: datetime | None = None
    index_received_at_utc: datetime | None = None


def parse_inventory(result: object) -> tuple[dict[str, object], ...]:
    if type(result) is not list or not result:
        raise EthUsdcPublicDataError("instrument inventory must be a nonempty complete array")
    rows: list[dict[str, object]] = []
    names: set[str] = set()
    ids: set[int] = set()
    for item in result:
        if type(item) is not dict:
            raise EthUsdcPublicDataError("inventory contains a non-object row")
        name = item.get("instrument_name")
        identifier = item.get("instrument_id")
        if type(name) is not str or not name or type(identifier) is not int or identifier <= 0:
            raise EthUsdcPublicDataError("inventory row lacks a valid unique identity")
        if name in names or identifier in ids:
            raise EthUsdcPublicDataError("inventory contains duplicate instrument identity")
        names.add(name)
        ids.add(identifier)
        rows.append(item)
    return tuple(rows)


def select_candidate(
    rows: tuple[dict[str, object], ...],
    *,
    index_price_usdc_per_eth: Decimal,
    cutoff_utc: datetime,
    inventory_sha256: str,
    index_response: PublicRequestEvidence,
) -> FrozenEthUsdcCandidate:
    if (
        type(index_price_usdc_per_eth) is not Decimal
        or not index_price_usdc_per_eth.is_finite()
        or index_price_usdc_per_eth <= 0
    ):
        raise EthUsdcPublicDataError("causal eth_usdc index must be a finite positive Decimal")
    if (
        type(cutoff_utc) is not datetime
        or cutoff_utc.tzinfo is None
        or cutoff_utc.utcoffset() != timedelta(0)
    ):
        raise EthUsdcPublicDataError("selection cutoff must be aware UTC")
    if not _SHA256_RE.fullmatch(inventory_sha256):
        raise EthUsdcPublicDataError("complete inventory SHA-256 is required")
    if (
        type(index_response) is not PublicRequestEvidence
        or index_response.method != "public/get_index_price"
        or index_response.params != {"index_name": "eth_usdc"}
        or index_response.http_status != 200
        or not index_response.complete
        or type(index_response.body_sha256) is not str
        or not _SHA256_RE.fullmatch(index_response.body_sha256)
        or index_response.content_type != "application/json"
        or index_response.received_at_utc is None
    ):
        raise EthUsdcPublicDataError(
            "complete hash-bound eth_usdc index response is required for selection"
        )
    index_requested_at = _parse_utc_text(index_response.requested_at_utc)
    index_received_at = _parse_utc_text(index_response.received_at_utc)
    if index_received_at < index_requested_at:
        raise EthUsdcPublicDataError("index response receive time precedes its request time")
    for row in rows:
        if row.get("kind") != "option" or row.get("settlement_currency") != "USDC":
            raise EthUsdcPublicDataError(
                "inventory contains a product outside the requested option/USDC filters"
            )
        expiration_ms = row.get("expiration_timestamp")
        if (
            type(expiration_ms) not in (int, Decimal)
            or expiration_ms <= 0
            or Decimal(expiration_ms) != Decimal(int(expiration_ms))
        ):
            raise EthUsdcPublicDataError("inventory row has an invalid expiration_timestamp")
        expiration_utc = datetime(1970, 1, 1, tzinfo=UTC) + timedelta(
            milliseconds=int(expiration_ms)
        )
        if expiration_utc <= cutoff_utc:
            raise EthUsdcPublicDataError(
                "expired=false inventory response includes an already-expired instrument"
            )
    eligible: list[EthUsdcInstrument] = []
    for row in rows:
        name = row["instrument_name"]
        if (
            not isinstance(name, str)
            or not name.startswith("ETH_USDC-")
            or row.get("kind") != "option"
        ):
            continue
        if (
            row.get("instrument_type") != "linear"
            or row.get("base_currency") != "ETH"
            or row.get("quote_currency") != "USDC"
            or row.get("counter_currency") != "USDC"
            or row.get("settlement_currency") != "USDC"
            or row.get("price_index") != "eth_usdc"
            or row.get("state") != "open"
            or row.get("is_active") is not True
        ):
            continue
        instrument = EthUsdcInstrument.from_api(row)
        dte = instrument.expiry_utc - cutoff_utc
        if timedelta(hours=24) <= dte <= timedelta(days=7):
            eligible.append(instrument)
    threshold = index_price_usdc_per_eth * Decimal("1.05")
    calls = [
        item
        for item in eligible
        if item.option_type == "call" and item.strike_usdc_per_eth >= threshold
    ]
    if not calls:
        raise EthUsdcPublicDataError("no eligible active call satisfies the frozen 105%-OTM rule")
    earliest_expiry = min(item.expiry_utc for item in calls)
    earliest = [item for item in calls if item.expiry_utc == earliest_expiry]
    selected = min(
        earliest,
        key=lambda item: (item.strike_usdc_per_eth, item.instrument_name, item.instrument_id),
    )
    return FrozenEthUsdcCandidate(
        selected,
        index_price_usdc_per_eth,
        cutoff_utc,
        threshold,
        inventory_sha256,
        len(calls),
        index_body_sha256=index_response.body_sha256,
        index_requested_at_utc=index_requested_at,
        index_received_at_utc=index_received_at,
    )


def freeze_candidate(
    candidate: FrozenEthUsdcCandidate,
    path: Path,
    *,
    repository_root: Path,
    mission_id: str = "OV1_ETH_USDC_OPTIONS_PAPER_LIFECYCLE_003",
) -> Path:
    if (
        mission_id not in ETH_USDC_PAPER_EVIDENCE_MISSION_IDS
        and mission_id not in ETH_USDC_OBSERVATION_ONLY_MISSION_IDS
    ):
        raise ValueError("candidate freeze mission ID is not authorized by this adapter")
    target = Path(path).expanduser().resolve()
    root = Path(repository_root).resolve()
    if target == root or root in target.parents:
        raise ValueError("candidate freeze must be persisted outside the Git repository")
    if target.exists():
        raise FileExistsError("candidate freeze already exists; refusing to overwrite")
    if (
        type(candidate.index_body_sha256) is not str
        or not _SHA256_RE.fullmatch(candidate.index_body_sha256)
        or type(candidate.index_requested_at_utc) is not datetime
        or type(candidate.index_received_at_utc) is not datetime
        or candidate.index_received_at_utc < candidate.index_requested_at_utc
    ):
        raise ValueError("candidate freeze requires hash-bound causal index request evidence")
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "mission_id": mission_id,
        "selection_rule": candidate.selection_rule,
        "frozen_at_utc": datetime.now(UTC)
        .isoformat(timespec="microseconds")
        .replace("+00:00", "Z"),
        "selection_cutoff_utc": candidate.selection_cutoff_utc.isoformat(
            timespec="microseconds"
        ).replace("+00:00", "Z"),
        "inventory_body_sha256": candidate.inventory_body_sha256,
        "index_body_sha256": candidate.index_body_sha256,
        "index_requested_at_utc": candidate.index_requested_at_utc.isoformat(
            timespec="microseconds"
        ).replace("+00:00", "Z"),
        "index_received_at_utc": candidate.index_received_at_utc.isoformat(
            timespec="microseconds"
        ).replace("+00:00", "Z"),
        "forward_index_usdc_per_eth": str(candidate.forward_index_usdc_per_eth),
        "threshold_usdc_per_eth": str(candidate.threshold_usdc_per_eth),
        "eligible_call_count": candidate.eligible_call_count,
        "instrument": _instrument_evidence(candidate.instrument),
        "option_price_inspected_before_freeze": False,
    }
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, indent=2) + "\n"
    with target.open("x", encoding="utf-8", newline="\n") as stream:
        stream.write(encoded)
        stream.flush()
        import os

        os.fsync(stream.fileno())
    return target


def parse_index_price(result: object) -> Decimal:
    if type(result) is not dict:
        raise EthUsdcPublicDataError("index response must be an object")
    if "index_name" in result and result.get("index_name") != "eth_usdc":
        raise EthUsdcPublicDataError("index response contains a conflicting index_name")
    index_price = _positive_decimal(result.get("index_price"), "eth_usdc index price")
    _positive_decimal(result.get("estimated_delivery_price"), "estimated delivery price")
    return index_price


def parse_server_time(result: object) -> int:
    if type(result) is not int:
        raise EthUsdcPublicDataError(
            "public/get_time must return an integer epoch-milliseconds value",
            reason_code="CLOCK_REFERENCE_INVALID",
        )
    return _parse_epoch_milliseconds(
        result,
        reason_code="CLOCK_REFERENCE_INVALID",
        label="public/get_time result",
    )


def _instrument_evidence(value: EthUsdcInstrument) -> dict[str, object]:
    return {
        "instrument_name": value.instrument_name,
        "instrument_id": value.instrument_id,
        "option_type": value.option_type,
        "strike_usdc_per_eth": str(value.strike_usdc_per_eth),
        "expiry_utc": value.expiry_utc.isoformat(timespec="milliseconds").replace("+00:00", "Z"),
        "base_currency": value.base_currency,
        "quote_currency": value.quote_currency,
        "counter_currency": value.counter_currency,
        "settlement_currency": value.settlement_currency,
        "price_index": value.price_index,
        "instrument_type": value.instrument_type,
        "kind": value.kind,
        "state": value.state,
        "is_active": value.is_active,
        "contract_size_eth_per_contract": str(value.contract_size_eth_per_contract),
        "minimum_quantity_eth": str(value.minimum_quantity_eth),
        "quantity_increment_eth": str(value.quantity_increment_eth),
        "tick_size_usdc_per_eth": str(value.tick_size_usdc_per_eth),
        "tick_steps": [
            {"above_price": str(item.above_price), "tick_size": str(item.tick_size)}
            for item in value.tick_steps
        ],
        "taker_commission": str(value.taker_commission),
    }


def _parse_levels(value: object, field: str) -> tuple[EthUsdcPriceLevel, ...]:
    if type(value) is not list:
        raise EthUsdcPublicDataError(f"{field} must be a list of [price, amount] rows")
    levels: list[EthUsdcPriceLevel] = []
    for row in value:
        if type(row) not in (list, tuple) or len(row) < 2:
            raise EthUsdcPublicDataError(f"{field} contains an invalid level")
        levels.append(
            EthUsdcPriceLevel(
                _positive_decimal(row[0], f"{field} price"),
                _positive_decimal(row[1], f"{field} amount"),
            )
        )
    return tuple(levels)


def _positive_decimal(value: object, name: str) -> Decimal:
    number = _decimal(value, name)
    if not number.is_finite() or number <= 0:
        raise EthUsdcPublicDataError(f"{name} must be finite and positive")
    return number


def _nonnegative_decimal(value: object, name: str) -> Decimal:
    number = _decimal(value, name)
    if not number.is_finite() or number < 0:
        raise EthUsdcPublicDataError(f"{name} must be finite and nonnegative")
    return number


def _decimal(value: object, name: str) -> Decimal:
    if type(value) is Decimal:
        return value
    if type(value) in (str, int):
        try:
            return Decimal(str(value))
        except InvalidOperation as exc:
            raise EthUsdcPublicDataError(f"{name} is not a decimal value") from exc
    raise EthUsdcPublicDataError(f"{name} must use a decimal JSON number or string")


def _parse_utc_text(value: str) -> datetime:
    if type(value) is not str or not value.endswith("Z"):
        raise EthUsdcPublicDataError("timestamp must be a UTC Z string")
    try:
        return datetime.fromisoformat(value[:-1] + "+00:00")
    except ValueError as exc:
        raise EthUsdcPublicDataError("timestamp is malformed") from exc
