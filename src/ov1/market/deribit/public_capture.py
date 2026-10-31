from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import math
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path
from threading import Event
from typing import Any, Protocol
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

import websockets

from ov1.execution.prospective_pair_profile import (
    ProspectivePairCaptureProfile,
    ProspectivePairError,
    ProspectivePairState,
    validate_prospective_pair_capture_profile,
)
from ov1.execution.s2_capture_profile import (
    MAX_MANIFEST_AND_RECEIPT_BYTES,
    MAX_RAW_RECORDS,
    MAX_RAW_SESSION_BYTES,
    MAX_TOTAL_INSTRUMENTS,
    S2_TERMINAL_BYTE_RESERVE,
    S2_TERMINAL_RECORD_RESERVE,
)
from ov1.execution.s2_phase_capture import (
    S2CapturePhase,
    S2MarketPhaseResult,
    S2PhaseCaptureRuntime,
    finalize_s2_market_session,
)
from ov1.market.data import (
    DERIVATIVE_PRODUCT_SCOPE,
    MANIFEST_SCHEMA_VERSION,
    MANIFEST_SCHEMA_VERSION_V2,
    NORMALIZER_VERSION,
    NORMALIZER_VERSION_V2,
    OPTION_PRODUCT_SCOPE,
    PUBLIC_DERIBIT_METHOD_ALLOWLIST,
    CaptureIntegrityError,
    RawCaptureRecord,
    canonical_json,
    is_allowlisted_future_id,
    is_allowlisted_instrument_id,
    is_allowlisted_option_id,
    is_allowlisted_public_channel,
    sha256_text,
    utc_from_epoch_ms,
    validate_capture_request_params,
)
from ov1.market.deribit.public_http import require_public_read_method
from ov1.market.normalize import NormalizationError, normalize_session
from ov1.market.storage import (
    CaptureAdmissionClosed,
    CaptureSessionWriter,
    load_session_manifest,
    verify_raw_session,
)

PRODUCTION_HTTP_URL = "https://www.deribit.com/api/v2"
PRODUCTION_WS_URL = "wss://www.deribit.com/ws/api/v2"
MAX_CAPTURE_SECONDS = 120
PREFERRED_CAPTURE_SECONDS = 30
ROUTE_C_INDEX_ONLY_PROFILE_ID = "OV1_ROUTE_C_INDEX_ONLY_DIAGNOSTIC_V1"
ROUTE_C_INDEX_ONLY_CHANNEL = "deribit_price_index.btc_usdc"
ROUTE_C_INDEX_ONLY_MAX_SESSION_BYTES = 16 * 1024 * 1024
ROUTE_C_INDEX_ONLY_MIN_SESSION_BYTES = 256 * 1024
ROUTE_C_INDEX_ONLY_MAX_RECORDS = 2_048
ROUTE_C_INDEX_ONLY_MIN_RECORDS = 32
ROUTE_C_INDEX_ONLY_UTC_QUALIFICATION_STATE = "UNKNOWN_UNVERIFIED_PROVENANCE"
MAX_OPTION_INSTRUMENTS = 2
OPTION_DEPTH = 10
MAX_HTTP_RESPONSE_BYTES = 16 * 1024 * 1024
MAX_WS_MESSAGE_BYTES = 4 * 1024 * 1024
MAX_WS_FRAME_EVIDENCE_PREFIX_BYTES = MAX_WS_MESSAGE_BYTES
MAX_CONSECUTIVE_WS_FAILURES = 8
WS_RECONNECT_INITIAL_BACKOFF_SECONDS = 1.0
WS_RECONNECT_MAX_BACKOFF_SECONDS = 30.0
WS_RECONNECT_STABLE_RESET_SECONDS = 60.0
PUBLIC_CAPTURE_METHODS = PUBLIC_DERIBIT_METHOD_ALLOWLIST


class PublicIntegrationBlocked(RuntimeError):
    pass


class CaptureDeadlineReached(TimeoutError):
    pass


def _append_websocket_frame_envelope(
    writer: CaptureSessionWriter,
    *,
    raw_frame_bytes: bytes,
    frame_encoding: str,
    subscription_request_id: int,
    subscription_request_record_sequence: int,
    received_at: datetime,
    received_monotonic: float,
    request_send_started_monotonic: float,
    request_send_completed_monotonic: float,
    response_request_contexts: tuple[dict[str, int | float | str], ...] = (),
    continuity_id: str,
    connection_id: str,
) -> None:
    retained = raw_frame_bytes[:MAX_WS_FRAME_EVIDENCE_PREFIX_BYTES]
    writer.append_lifecycle(
        "WEBSOCKET_FRAME_ENVELOPE",
        details={
            "capture_stage": "PRE_PARSE",
            "frame_encoding": frame_encoding,
            "frame_bytes_received": len(raw_frame_bytes),
            "frame_bytes_retained": len(retained),
            "frame_prefix_limit_bytes": MAX_WS_FRAME_EVIDENCE_PREFIX_BYTES,
            "frame_sha256": hashlib.sha256(raw_frame_bytes).hexdigest(),
            "frame_prefix_base64": base64.b64encode(retained).decode("ascii"),
            "frame_truncated": len(retained) != len(raw_frame_bytes),
            "subscription_request_id": subscription_request_id,
            "subscription_request_record_sequence": subscription_request_record_sequence,
            "received_at_utc": received_at.isoformat(),
            "received_monotonic_seconds": received_monotonic,
            "subscription_send_started_monotonic_seconds": request_send_started_monotonic,
            "subscription_send_completed_monotonic_seconds": request_send_completed_monotonic,
            "response_request_contexts": [dict(context) for context in response_request_contexts],
            "monotonic_clock_scope": "capture_process_only",
        },
        continuity_id=continuity_id,
        connection_id=connection_id,
    )


def _public_stream_error_is_protocol_failure(error: str | None) -> bool:
    return error is not None and error.startswith(f"{PublicIntegrationBlocked.__name__}:")


def _public_stream_result_is_complete(
    confirmed: bool, received_data: bool, error: str | None
) -> bool:
    return confirmed and received_data and error is None


def _websocket_closed_for_message_size(exc: BaseException) -> bool:
    return any(
        getattr(close, "code", None) == 1009
        for close in (getattr(exc, "rcvd", None), getattr(exc, "sent", None))
    )


@dataclass(frozen=True, slots=True)
class CaptureOutcome:
    status: str
    session_directory: Path
    session_id: str
    manifest_sha256: str | None
    normalized_record_count: int
    error: str | None
    elapsed_seconds: float


@dataclass(frozen=True, slots=True)
class RouteCIndexOnlyDiagnosticProfile:
    """A bounded physical-index-only diagnostic profile; never a qualification."""

    duration_seconds: int
    max_session_bytes: int = ROUTE_C_INDEX_ONLY_MAX_SESSION_BYTES
    max_records: int = ROUTE_C_INDEX_ONLY_MAX_RECORDS
    profile_id: str = ROUTE_C_INDEX_ONLY_PROFILE_ID
    channels: tuple[str, ...] = (ROUTE_C_INDEX_ONLY_CHANNEL,)

    @property
    def utc_qualification_state(self) -> str:
        return ROUTE_C_INDEX_ONLY_UTC_QUALIFICATION_STATE

    @property
    def profile_sha256(self) -> str:
        return sha256_text(
            canonical_json(
                {
                    "profile_id": self.profile_id,
                    "channels": self.channels,
                    "duration_seconds": self.duration_seconds,
                    "max_session_bytes": self.max_session_bytes,
                    "max_records": self.max_records,
                    "mode": "DIAGNOSTIC_ONLY",
                    "utc_qualification_state": self.utc_qualification_state,
                }
            )
        )


def build_route_c_index_only_diagnostic_profile(
    *,
    duration_seconds: int,
    max_session_bytes: int = ROUTE_C_INDEX_ONLY_MAX_SESSION_BYTES,
    max_records: int = ROUTE_C_INDEX_ONLY_MAX_RECORDS,
) -> RouteCIndexOnlyDiagnosticProfile:
    """Build the explicit singleton-channel Route C diagnostic profile."""

    profile = RouteCIndexOnlyDiagnosticProfile(
        duration_seconds=duration_seconds,
        max_session_bytes=max_session_bytes,
        max_records=max_records,
    )
    validate_route_c_index_only_diagnostic_profile(profile)
    return profile


def validate_route_c_index_only_diagnostic_profile(
    profile: RouteCIndexOnlyDiagnosticProfile,
) -> None:
    """Reject widened channels, duration, and resource bounds."""

    if type(profile) is not RouteCIndexOnlyDiagnosticProfile:
        raise ValueError("Route C requires its explicit index-only diagnostic profile")
    if profile.profile_id != ROUTE_C_INDEX_ONLY_PROFILE_ID:
        raise ValueError("Route C diagnostic profile identity is invalid")
    if type(profile.channels) is not tuple or profile.channels != (ROUTE_C_INDEX_ONLY_CHANNEL,):
        raise ValueError("Route C diagnostic profile admits exactly btc_usdc index price")
    if not all(is_allowlisted_public_channel(channel) for channel in profile.channels):
        raise ValueError("Route C diagnostic channel is outside the public channel allowlist")
    if (
        isinstance(profile.duration_seconds, bool)
        or not isinstance(profile.duration_seconds, int)
        or not 1 <= profile.duration_seconds <= MAX_CAPTURE_SECONDS
    ):
        raise ValueError(
            f"Route C diagnostic duration must be between 1 and {MAX_CAPTURE_SECONDS} seconds"
        )
    if (
        isinstance(profile.max_session_bytes, bool)
        or not isinstance(profile.max_session_bytes, int)
        or not ROUTE_C_INDEX_ONLY_MIN_SESSION_BYTES
        <= profile.max_session_bytes
        <= ROUTE_C_INDEX_ONLY_MAX_SESSION_BYTES
        or profile.max_session_bytes > MAX_RAW_SESSION_BYTES
    ):
        raise ValueError("Route C diagnostic byte cap is outside its bounded profile")
    if (
        isinstance(profile.max_records, bool)
        or not isinstance(profile.max_records, int)
        or not ROUTE_C_INDEX_ONLY_MIN_RECORDS
        <= profile.max_records
        <= ROUTE_C_INDEX_ONLY_MAX_RECORDS
        or profile.max_records > MAX_RAW_RECORDS
    ):
        raise ValueError("Route C diagnostic record cap is outside its bounded profile")


def route_c_external_utc_evidence_requirements() -> tuple[str, ...]:
    """Describe required future evidence; this profile has no qualifying verifier."""

    return (
        "independent verifier identity and trust basis",
        "raw evidence digest and verifier-derived UTC uncertainty bounds",
        "capture session id and unpredictable session challenge nonce",
        "monotonic clock domain and evidence bracketing capture start and stop",
        "same-session binding to the sealed manifest digest",
        "explicitly verified uncertainty and validity interval",
    )


async def capture_route_c_index_only_diagnostic_session(
    *,
    output_root: Path,
    profile: RouteCIndexOnlyDiagnosticProfile,
    stop_event: Event | None = None,
) -> CaptureOutcome:
    """Capture one bounded index-only diagnostic using the existing durable path.

    The local timestamps and any exchange timestamp are retained as observations;
    no independent UTC verifier is configured, so this mode cannot qualify clock
    provenance, a physical pair, a formal trial, or a strategy result.
    """

    validate_route_c_index_only_diagnostic_profile(profile)
    start_monotonic = time.monotonic()
    start_utc = datetime.now(UTC)
    deadline = start_monotonic + profile.duration_seconds
    session_id = _session_id()
    session_nonce = uuid.uuid4().hex
    writer = CaptureSessionWriter(
        output_root,
        session_id=session_id,
        capture_config_hash=profile.profile_sha256,
        capture_software_commit=_commit_id(),
        source_methods=("public/subscribe", "public/test"),
        source_channels=profile.channels,
        max_chunk_bytes=min(
            32 * 1024 * 1024,
            profile.max_session_bytes - S2_TERMINAL_BYTE_RESERVE,
        ),
        max_records=profile.max_records,
        max_session_bytes=profile.max_session_bytes,
        product_scope=OPTION_PRODUCT_SCOPE,
        manifest_schema_version=MANIFEST_SCHEMA_VERSION,
        normalizer_version=NORMALIZER_VERSION,
        data_admission_start_monotonic=start_monotonic,
        data_admission_duration_seconds=profile.duration_seconds,
        data_admission_start_utc=start_utc,
        terminal_record_reserve=S2_TERMINAL_RECORD_RESERVE,
        terminal_byte_reserve=S2_TERMINAL_BYTE_RESERVE,
        record_post_fsync_observations=True,
    )
    writer.append_lifecycle(
        "ROUTE_C_INDEX_ONLY_DIAGNOSTIC_PROFILE_SELECTED",
        details={
            "profile_id": profile.profile_id,
            "profile_sha256": profile.profile_sha256,
            "channels": list(profile.channels),
            "duration_seconds": profile.duration_seconds,
            "max_session_bytes": profile.max_session_bytes,
            "max_records": profile.max_records,
            "session_challenge_nonce": session_nonce,
            "utc_qualification_state": profile.utc_qualification_state,
            "external_utc_evidence_requirements": list(
                route_c_external_utc_evidence_requirements()
            ),
            "scientific_qualification_claim": False,
        },
        continuity_id="continuity-000",
    )
    result_status = "INCONCLUSIVE_DIAGNOSTIC"
    error_text: str | None = None
    try:
        confirmed, received_data, stream_error = await _receive_public_stream(
            writer,
            channels=profile.channels,
            option_ids=(),
            include_perpetual=False,
            deadline=deadline,
            stop_event=stop_event,
            route_c_index_only_profile=profile,
            persist_frame_envelopes=True,
            allow_reconnect=False,
            max_queue_size=8,
        )
        if stream_error is not None:
            error_text = stream_error
            result_status = (
                "INCONCLUSIVE_DIAGNOSTIC"
                if stream_error == "OWNER_STOP_REQUESTED"
                else "FAIL_DIAGNOSTIC"
            )
        elif not confirmed or not received_data:
            error_text = "subscription confirmation or index data was not observed"
    except Exception as exc:
        error_text = f"{type(exc).__name__}: {str(exc)[:256]}"
        result_status = "FAIL_DIAGNOSTIC"
        try:
            writer.append_lifecycle(
                "ROUTE_C_INDEX_ONLY_DIAGNOSTIC_ERROR",
                details={"exception_type": type(exc).__name__, "reason": str(exc)[:256]},
                continuity_id="continuity-000",
            )
        except (CaptureAdmissionClosed, CaptureIntegrityError):
            pass
    writer.begin_terminalization()
    ended_at = writer.stop(
        continuity_id="continuity-000",
        details={
            "diagnostic_status": result_status,
            "diagnostic_error": error_text,
            "utc_qualification_state": profile.utc_qualification_state,
        },
    )
    writer.seal(ended_at_utc=ended_at)
    try:
        verified_raw = verify_raw_session(writer.directory)
        normalized = normalize_session(
            writer.directory,
            require_websocket_frame_envelopes=True,
        )
    except (CaptureIntegrityError, NormalizationError, OSError) as exc:
        verified_raw = None
        normalized = ()
        verification_error = (
            f"durable integrity/replay verification failed: {type(exc).__name__}: {exc}"
        )
        error_text = (
            f"{error_text}; {verification_error}"
            if error_text is not None
            else verification_error
        )
        result_status = "FAIL_DIAGNOSTIC"
    if verified_raw is not None:
        market_records = tuple(
            record for record in verified_raw.records if record.record_type == "market_data"
        )
        heartbeat_seen = any(
            record.channel_or_method in {"heartbeat.heartbeat", "heartbeat.test_request"}
            for record in market_records
        )
        heartbeat_response_seen = False
        for record in market_records:
            if record.channel_or_method != "public/test":
                continue
            try:
                response = json.loads(record.raw_payload_text)
            except (TypeError, json.JSONDecodeError):
                continue
            if isinstance(response, dict) and response.get("id") == 2 and not response.get("error"):
                heartbeat_response_seen = True
                break
        has_index = any(
            item.payload.record_type == "index_price" for item in normalized
        )
        has_only_index_channel = all(
            record.channel_or_method == ROUTE_C_INDEX_ONLY_CHANNEL
            or record.channel_or_method == "public/subscribe"
            or record.channel_or_method.startswith("heartbeat.")
            or record.channel_or_method == "public/test"
            for record in market_records
        )
        if result_status == "INCONCLUSIVE_DIAGNOSTIC" and error_text is None:
            if not heartbeat_seen or not heartbeat_response_seen:
                error_text = "complete source heartbeat exchange was not observed"
            elif not has_index:
                error_text = "no normalized btc_usdc index observation was observed"
            elif not has_only_index_channel:
                error_text = "raw session contains an unauthorized market channel"
            else:
                result_status = "PASS_DIAGNOSTIC"
        if not has_only_index_channel:
            result_status = "FAIL_DIAGNOSTIC"
            error_text = "raw session contains an unauthorized market channel"
    manifest = load_session_manifest(writer.directory)
    return CaptureOutcome(
        status=result_status,
        session_directory=writer.directory,
        session_id=session_id,
        manifest_sha256=manifest.manifest_sha256,
        normalized_record_count=len(normalized),
        error=error_text,
        elapsed_seconds=time.monotonic() - start_monotonic,
    )


def _queued_websocket_frame_count(websocket: Any) -> int | None:
    receive_messages = getattr(websocket, "recv_messages", None)
    frames = getattr(receive_messages, "frames", None)
    qsize = getattr(frames, "qsize", None)
    if callable(qsize):
        try:
            return max(0, int(qsize()))
        except (TypeError, ValueError):
            return None
    if frames is not None:
        try:
            return max(0, len(frames))
        except (TypeError, ValueError):
            return None
    return None


class S2PrearmStreamGate(Protocol):
    channels: tuple[str, ...]
    option_ids: tuple[str, ...]
    future_id: str

    @property
    def required_instrument_ids(self) -> tuple[str, ...]: ...

    @property
    def decision_cutoff_utc(self) -> datetime: ...

    @property
    def cutoff_monotonic_deadline(self) -> float: ...

    @property
    def prearm_monotonic_deadline(self) -> float: ...

    @property
    def continuity_id(self) -> str | None: ...

    @property
    def connection_id(self) -> str | None: ...

    @property
    def failure_reason(self) -> str | None: ...

    @property
    def is_failed(self) -> bool: ...

    @property
    def is_ready(self) -> bool: ...

    @property
    def state(self) -> Any: ...

    @property
    def ready_at_utc(self) -> datetime | None: ...

    def begin_subscription(self, record: RawCaptureRecord, channels: tuple[str, ...]) -> None: ...

    def confirm_subscription(self, record: RawCaptureRecord, channels: tuple[str, ...]) -> None: ...

    def observe_market_record(self, record: RawCaptureRecord) -> None: ...

    def check_clock(self, *, now_utc: datetime, now_monotonic: float) -> None: ...

    def complete(self, *, now_utc: datetime, now_monotonic: float) -> None: ...

    def fail(self, reason: str) -> None: ...

    def freeze_decision(self) -> Any: ...


def require_capture_method(method: str) -> None:
    if method not in PUBLIC_CAPTURE_METHODS:
        raise ValueError(f"collector method rejected before network execution: {method}")
    if method != "public/subscribe":
        require_public_read_method(method)


def build_public_ws_request(
    method: str,
    params: dict[str, Any],
    *,
    allowed_channels: tuple[str, ...],
    request_id: int,
) -> str:
    require_capture_method(method)
    validate_capture_request_params(method, params, allowed_channels)
    return canonical_json({"jsonrpc": "2.0", "id": request_id, "method": method, "params": params})


def build_public_channels(
    option_ids: tuple[str, ...], *, include_perpetual: bool
) -> tuple[str, ...]:
    if not 1 <= len(option_ids) <= MAX_OPTION_INSTRUMENTS:
        raise ValueError("collector accepts one or two BTC Linear USDC option instruments")
    if len(set(option_ids)) != len(option_ids):
        raise ValueError("option instrument IDs must be unique")
    if any(
        not is_allowlisted_instrument_id(item) or item == "BTC_USDC-PERPETUAL"
        for item in option_ids
    ):
        raise ValueError("collector option universe must contain only BTC Linear USDC options")
    channels = ["deribit_price_index.btc_usdc", "platform_state"]
    for instrument_id in option_ids:
        channels.extend(
            (
                f"book.{instrument_id}.none.{OPTION_DEPTH}.100ms",
                f"ticker.{instrument_id}.100ms",
                f"trades.{instrument_id}.100ms",
            )
        )
    if include_perpetual:
        perpetual = "BTC_USDC-PERPETUAL"
        channels.extend((f"ticker.{perpetual}.100ms", f"perpetual.{perpetual}.100ms"))
    return tuple(sorted(channels))


def validate_public_channels(
    channels: tuple[str, ...], option_ids: tuple[str, ...], *, include_perpetual: bool
) -> None:
    expected = build_public_channels(option_ids, include_perpetual=include_perpetual)
    if channels != expected:
        raise ValueError("requested channel set does not match the bounded BTC public feed")
    if not all(is_allowlisted_public_channel(channel) for channel in channels):
        raise ValueError("subscription channels are outside the public channel allowlist")


def build_public_pilot_channels(
    option_ids: tuple[str, ...], future_ids: tuple[str, ...]
) -> tuple[str, ...]:
    if len(option_ids) != 12 or len(set(option_ids)) != 12:
        raise ValueError("OV1-001 requires twelve unique paired BTC USDC option instruments")
    if any(not is_allowlisted_option_id(item) for item in option_ids):
        raise ValueError("OV1-001 option instruments must be BTC Linear USDC options")
    if len(future_ids) > 2 or len(set(future_ids)) != len(future_ids):
        raise ValueError("OV1-001 allows at most one matching future per selected expiry")
    if any(not is_allowlisted_future_id(item) for item in future_ids):
        raise ValueError("OV1-001 future instruments must be BTC Linear USDC futures")
    if set(option_ids) & set(future_ids):
        raise ValueError("option and future instrument sets must be disjoint")
    channels = [
        "deribit_price_index.btc_usdc",
        "platform_state",
        "instrument.state.option.USDC",
        "instrument.state.future.USDC",
    ]
    for instrument_id in (*option_ids, *future_ids, "BTC_USDC-PERPETUAL"):
        channels.extend(
            (
                f"book.{instrument_id}.none.{OPTION_DEPTH}.100ms",
                f"ticker.{instrument_id}.100ms",
                f"trades.{instrument_id}.100ms",
            )
        )
    channels.append("perpetual.BTC_USDC-PERPETUAL.100ms")
    selected = tuple(sorted(channels))
    if len(selected) > 64 or len(selected) != len(set(selected)):
        raise ValueError("OV1-001 channel set exceeds or duplicates its bounded universe")
    return selected


def validate_public_pilot_channels(
    channels: tuple[str, ...], option_ids: tuple[str, ...], future_ids: tuple[str, ...]
) -> None:
    expected = build_public_pilot_channels(option_ids, future_ids)
    if channels != expected:
        raise ValueError("requested channels do not match the bounded OV1-001 public feed")
    if not all(is_allowlisted_public_channel(channel) for channel in channels):
        raise ValueError("OV1-001 subscription channels are outside the public allowlist")


def _session_id() -> str:
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    return f"{stamp}-{uuid.uuid4().hex[:10]}"


def _commit_id() -> str:
    import subprocess

    result = subprocess.run(
        ["git", "rev-parse", "--verify", "HEAD"],
        check=True,
        capture_output=True,
        text=True,
        timeout=5,
    )
    value = result.stdout.strip()
    if not value or any(char not in "0123456789abcdef" for char in value.lower()):
        raise RuntimeError("cannot identify the capture software commit")
    return value


def _config_hash(duration_seconds: int) -> str:
    config = {
        "venue": "DERIBIT",
        "product_scope": "BTC_LINEAR_USDC_OPTIONS",
        "endpoint_class": "PRODUCTION_PUBLIC_READ_ONLY",
        "http_url": PRODUCTION_HTTP_URL,
        "websocket_url": PRODUCTION_WS_URL,
        "duration_seconds": duration_seconds,
        "max_duration_seconds": MAX_CAPTURE_SECONDS,
        "option_universe_cap": MAX_OPTION_INSTRUMENTS,
        "book_depth": OPTION_DEPTH,
        "interval": "100ms",
        "methods": sorted(PUBLIC_CAPTURE_METHODS),
        "raw_interval_allowed": False,
        "private_api_allowed": False,
        "live_trading_enabled": False,
        "owner_live_authorized": False,
    }
    return sha256_text(canonical_json(config))


def _http_call(
    writer: CaptureSessionWriter,
    *,
    method: str,
    params: dict[str, Any],
    timeout: float,
    continuity_id: str,
) -> tuple[str, Any]:
    require_capture_method(method)
    if method in {"public/subscribe", "public/test"}:
        raise ValueError(f"{method} is not callable through the HTTP capture path")
    request_text = canonical_json(
        {"jsonrpc": "2.0", "id": writer.next_sequence, "method": method, "params": params}
    )
    writer.append_outbound_request(
        method=method,
        raw_request_text=request_text,
        transport="https",
        continuity_id=continuity_id,
        connection_id="https-public",
    )
    request = Request(
        PRODUCTION_HTTP_URL,
        data=request_text.encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urlopen(request, timeout=timeout) as response:  # noqa: S310 - fixed public Deribit URL
            body = response.read(MAX_HTTP_RESPONSE_BYTES + 1)
    except HTTPError as exc:
        body = exc.read(MAX_HTTP_RESPONSE_BYTES + 1)
        if len(body) <= MAX_HTTP_RESPONSE_BYTES:
            try:
                raw_text = body.decode("utf-8", errors="strict")
            except UnicodeError:
                writer.append_lifecycle(
                    "HTTP_ERROR_BODY_NOT_UTF8",
                    details={
                        "method": method,
                        "status": exc.code,
                        "body_bytes": len(body),
                        "body_sha256": hashlib.sha256(body).hexdigest(),
                    },
                    continuity_id=continuity_id,
                    connection_id="https-public",
                )
            else:
                writer.append_market_message(
                    raw_payload_text=raw_text,
                    channel_or_method=method,
                    transport="https",
                    received_time=datetime.now(UTC),
                    continuity_id=continuity_id,
                    connection_id="https-public",
                )
        raise PublicIntegrationBlocked(f"Deribit public HTTP returned status {exc.code}") from exc
    except (URLError, TimeoutError, OSError) as exc:
        raise PublicIntegrationBlocked(
            f"Deribit public HTTP unavailable: {type(exc).__name__}: {exc}"
        ) from exc
    if len(body) > MAX_HTTP_RESPONSE_BYTES:
        writer.append_lifecycle(
            "HTTP_RESPONSE_LIMIT_EXCEEDED",
            details={"method": method, "response_limit_bytes": MAX_HTTP_RESPONSE_BYTES},
            continuity_id=continuity_id,
            connection_id="https-public",
        )
        raise PublicIntegrationBlocked(
            "Deribit public HTTP response exceeded the 16 MiB response bound"
        )
    try:
        raw_text = body.decode("utf-8", errors="strict")
    except UnicodeError as exc:
        writer.append_lifecycle(
            "HTTP_RESPONSE_NOT_UTF8",
            details={
                "method": method,
                "response_bytes": len(body),
                "response_sha256": hashlib.sha256(body).hexdigest(),
            },
            continuity_id=continuity_id,
            connection_id="https-public",
        )
        raise PublicIntegrationBlocked("Deribit public HTTP returned non-UTF-8 bytes") from exc
    writer.append_market_message(
        raw_payload_text=raw_text,
        channel_or_method=method,
        transport="https",
        received_time=datetime.now(UTC),
        continuity_id=continuity_id,
        connection_id="https-public",
    )
    try:
        parsed = json.loads(raw_text, parse_float=Decimal, parse_int=int)
    except json.JSONDecodeError as exc:
        raise PublicIntegrationBlocked("Deribit public HTTP returned invalid JSON") from exc
    if isinstance(parsed, dict) and parsed.get("error"):
        raise PublicIntegrationBlocked(f"Deribit public method rejected: {method}")
    return raw_text, parsed


def _select_option_ids(instruments: Any, index_result: Any, *, now: datetime) -> tuple[str, ...]:
    if not isinstance(instruments, list) or not isinstance(index_result, dict):
        raise PublicIntegrationBlocked("instrument/index discovery response shape is unavailable")
    spot_value = index_result.get("index_price")
    try:
        spot = Decimal(str(spot_value))
    except (InvalidOperation, TypeError) as exc:
        raise PublicIntegrationBlocked("BTC USDC index observation is missing or invalid") from exc
    if not spot.is_finite() or spot <= 0:
        raise PublicIntegrationBlocked("BTC USDC index observation is nonpositive or nonfinite")
    latest = now + timedelta(days=7)
    candidates: list[tuple[datetime, Decimal, str, str]] = []
    for item in instruments:
        if not isinstance(item, dict):
            continue
        if (
            item.get("kind") != "option"
            or item.get("base_currency") != "BTC"
            or item.get("quote_currency") != "USDC"
            or item.get("settlement_currency") != "USDC"
            or item.get("is_active") is not True
            or not isinstance(item.get("instrument_name"), str)
            or not is_allowlisted_instrument_id(item["instrument_name"])
            or item["instrument_name"] == "BTC_USDC-PERPETUAL"
            or item.get("option_type") not in {"call", "put"}
            or isinstance(item.get("expiration_timestamp"), bool)
            or not isinstance(item.get("expiration_timestamp"), int)
        ):
            continue
        try:
            expiry = utc_from_epoch_ms(item["expiration_timestamp"])
        except (ValueError, OverflowError, OSError):
            continue
        if expiry <= now or expiry > latest:
            continue
        try:
            strike = Decimal(str(item["strike"]))
        except (KeyError, InvalidOperation):
            continue
        if not strike.is_finite() or strike <= 0:
            continue
        candidates.append(
            (expiry, abs(strike - spot), item["option_type"], item["instrument_name"])
        )
    if not candidates:
        raise PublicIntegrationBlocked(
            "no BTC Linear USDC options were listed within the seven-day scope"
        )
    nearest_expiry = min(candidate[0] for candidate in candidates)
    nearest_expiry_candidates = [item for item in candidates if item[0] == nearest_expiry]
    selected: list[str] = []
    for side in ("call", "put"):
        side_candidates = [item for item in nearest_expiry_candidates if item[2] == side]
        if side_candidates:
            selected.append(min(side_candidates, key=lambda item: (item[1], item[3]))[3])
    if not selected:
        selected.append(min(nearest_expiry_candidates, key=lambda item: (item[1], item[3]))[3])
    return tuple(selected[:MAX_OPTION_INSTRUMENTS])


def _instrument_result(value: Any) -> Any:
    return value.get("result") if isinstance(value, dict) else None


def _channel_instrument(channel: str) -> str | None:
    parts = channel.split(".")
    if len(parts) >= 3 and parts[0] in {"book", "ticker", "trades", "perpetual"}:
        return parts[1]
    return None


def _record_selected_market_staleness(
    writer: CaptureSessionWriter,
    *,
    last_seen_by_kind: dict[str, dict[str, float]],
    stale_alerted: dict[tuple[str, str], float],
    now_monotonic: float,
    stale_after_seconds: float,
    continuity_id: str,
    connection_id: str,
) -> None:
    for market_data_kind, observations in last_seen_by_kind.items():
        for instrument_id, last_seen in observations.items():
            key = (market_data_kind, instrument_id)
            age_seconds = max(0.0, now_monotonic - last_seen)
            if age_seconds > stale_after_seconds and key not in stale_alerted:
                writer.append_lifecycle(
                    "PILOT_MARKET_DATA_STALE",
                    details={
                        "instrument_id": instrument_id,
                        "market_data_kind": market_data_kind,
                        "stale_seconds": round(age_seconds, 3),
                        "stale_threshold_seconds": stale_after_seconds,
                    },
                    continuity_id=continuity_id,
                    connection_id=connection_id,
                    instrument_id=instrument_id,
                )
                stale_alerted[key] = now_monotonic
            elif age_seconds <= stale_after_seconds and key in stale_alerted:
                writer.append_lifecycle(
                    "PILOT_MARKET_DATA_RECOVERED",
                    details={
                        "instrument_id": instrument_id,
                        "market_data_kind": market_data_kind,
                        "stale_episode_duration_seconds": round(
                            now_monotonic - stale_alerted[key], 3
                        ),
                    },
                    continuity_id=continuity_id,
                    connection_id=connection_id,
                    instrument_id=instrument_id,
                )
                del stale_alerted[key]


async def _receive_public_stream(
    writer: CaptureSessionWriter,
    *,
    channels: tuple[str, ...],
    option_ids: tuple[str, ...],
    include_perpetual: bool,
    deadline: float,
    future_ids: tuple[str, ...] = (),
    pilot_mode: bool = False,
    selected_instrument_ids: tuple[str, ...] = (),
    progress_callback: Callable[[], None] | None = None,
    resource_callback: Callable[[int | None], str | None] | None = None,
    stop_event: Event | None = None,
    startup_timeout_seconds: float = 120.0,
    index_stale_seconds: float = 60.0,
    ticker_stale_seconds: float = 120.0,
    session_soft_limit_bytes: int = 400 * 1024 * 1024,
    s2_prearm_gate: S2PrearmStreamGate | None = None,
    s2_phase_runtime: S2PhaseCaptureRuntime | None = None,
    prospective_pair_profile: ProspectivePairCaptureProfile | None = None,
    route_c_index_only_profile: RouteCIndexOnlyDiagnosticProfile | None = None,
    persist_frame_envelopes: bool = False,
    allow_reconnect: bool = True,
    max_queue_size: int = 32,
    clock_utc: Callable[[], datetime] | None = None,
    clock_monotonic: Callable[[], float] | None = None,
) -> tuple[bool, bool, str | None]:
    utc_now = clock_utc or (lambda: datetime.now(UTC))
    monotonic_now = clock_monotonic or time.monotonic
    if type(allow_reconnect) is not bool or not 1 <= max_queue_size <= 32:
        raise ValueError("public WebSocket reconnect and queue limits are invalid")
    if s2_phase_runtime is not None and (
        s2_prearm_gate is not s2_phase_runtime.prearm_gate
        or s2_phase_runtime.phase is S2CapturePhase.FAILED
        or deadline != s2_phase_runtime.stress_end_monotonic_deadline
    ):
        raise ValueError("S2 phase receiver differs from its finite runtime deadlines")
    if route_c_index_only_profile is not None:
        validate_route_c_index_only_diagnostic_profile(route_c_index_only_profile)
        if (
            s2_prearm_gate is not None
            or s2_phase_runtime is not None
            or prospective_pair_profile is not None
            or pilot_mode
            or include_perpetual
            or option_ids
            or future_ids
            or selected_instrument_ids
            or channels != route_c_index_only_profile.channels
            or tuple(writer.source_channels) != route_c_index_only_profile.channels
            or writer.capture_config_hash != route_c_index_only_profile.profile_sha256
            or writer.product_scope != OPTION_PRODUCT_SCOPE
            or writer.manifest_schema_version != MANIFEST_SCHEMA_VERSION
            or writer.normalizer_version != NORMALIZER_VERSION
            or writer.instrument_ids
            or writer.source_methods != ("public/subscribe", "public/test")
            or writer.max_records != route_c_index_only_profile.max_records
            or writer.max_session_bytes != route_c_index_only_profile.max_session_bytes
            or writer.terminal_record_reserve != S2_TERMINAL_RECORD_RESERVE
            or writer.terminal_byte_reserve != S2_TERMINAL_BYTE_RESERVE
            or writer.s2_cap_ledger is not None
            or writer.data_admission_deadline_monotonic != deadline
            or not writer.records_post_fsync_observations
            or not persist_frame_envelopes
            or allow_reconnect
            or max_queue_size > 8
        ):
            raise ValueError(
                "Route C receiver inputs differ from its exact diagnostic profile or writer"
            )
    if prospective_pair_profile is not None:
        validate_prospective_pair_capture_profile(prospective_pair_profile)
        if (
            s2_prearm_gate is not None
            or s2_phase_runtime is not None
            or pilot_mode
            or include_perpetual
            or not persist_frame_envelopes
            or channels != prospective_pair_profile.channels
            or option_ids != prospective_pair_profile.option_ids
            or future_ids != (prospective_pair_profile.future_metadata.instrument_id,)
            or selected_instrument_ids != prospective_pair_profile.instrument_ids
            or tuple(writer.source_channels) != prospective_pair_profile.channels
            or writer.capture_config_hash != prospective_pair_profile.profile_sha256
            or writer.product_scope != DERIVATIVE_PRODUCT_SCOPE
            or writer.manifest_schema_version != MANIFEST_SCHEMA_VERSION_V2
            or writer.normalizer_version != NORMALIZER_VERSION_V2
            or writer.instrument_ids != prospective_pair_profile.instrument_ids
            or writer.source_methods
            != (
                "public/subscribe",
                "public/test",
            )
            or not writer.records_post_fsync_observations
        ):
            raise ProspectivePairError(
                ProspectivePairState.INVALID_DISCOVERY,
                "prospective receiver inputs differ from the hash-bound profile or lack "
                "durable timing observations",
            )
    if s2_prearm_gate is not None:
        expected_channels = tuple(sorted(s2_prearm_gate.channels))
        if (
            pilot_mode
            or include_perpetual
            or channels != expected_channels
            or option_ids != s2_prearm_gate.option_ids
            or future_ids != (s2_prearm_gate.future_id,)
            or len(channels) > 64
            or not all(is_allowlisted_public_channel(channel) for channel in channels)
        ):
            raise ValueError("S2 pre-arm stream differs from its exact bounded plan")
    elif route_c_index_only_profile is not None:
        if not all(is_allowlisted_public_channel(channel) for channel in channels):
            raise ValueError("Route C diagnostic channels are outside the public allowlist")
    elif prospective_pair_profile is not None:
        if (
            prospective_pair_profile.profile_id != "OV1_FIRST_PROSPECTIVE_PQ_CAPTURE_V1"
            or prospective_pair_profile.launch_authorized
            or prospective_pair_profile.order_authority_enabled
            or prospective_pair_profile.live_enabled
            or not all(is_allowlisted_public_channel(channel) for channel in channels)
        ):
            raise ValueError("prospective profile is invalid or carries forbidden authority")
    elif pilot_mode:
        if not include_perpetual:
            raise ValueError("OV1-001 requires the BTC USDC perpetual")
        validate_public_pilot_channels(channels, option_ids, future_ids)
    else:
        validate_public_channels(channels, option_ids, include_perpetual=include_perpetual)
    if persist_frame_envelopes and (
        pilot_mode or s2_prearm_gate is not None or s2_phase_runtime is not None
    ):
        raise ValueError("raw frame envelopes are limited to the bounded public capture path")
    allowed_channels = channels
    subscription_confirmed = False
    received_subscription_data = False
    last_error: str | None = None
    ever_connected = False
    pending_gap_sequence: int | None = None
    pending_gap_connection_id: str | None = None
    stream_started = monotonic_now()
    last_index_seen = stream_started
    last_progress = stream_started
    last_resource_check = stream_started
    last_ticker_by_instrument: dict[str, float] = {}
    last_book_by_instrument: dict[str, float] = {}
    stale_alerted: dict[tuple[str, str], float] = {}
    books_seen: set[str] = set()
    tickers_seen: set[str] = set()
    pending_response_requests: dict[int, dict[str, int | float | str]] = {}
    required_ids = set(selected_instrument_ids)
    attempt = 0
    consecutive_failures = 0
    retry_delay_seconds = 0.0

    def fail_s2_prearm(reason: str | None = None) -> tuple[bool, bool, str]:
        assert s2_prearm_gate is not None
        if reason is not None:
            s2_prearm_gate.fail(reason)
        failure_reason = s2_prearm_gate.failure_reason or "S2_PREARM_FAILED"
        state = getattr(s2_prearm_gate.state, "value", str(s2_prearm_gate.state))
        writer.close_data_admission(reason="S2_PREARM_FAILED")
        writer.append_lifecycle(
            "S2_PREARM_FAILED",
            details={
                "reason": failure_reason,
                "state": state,
                "connection_id": s2_prearm_gate.connection_id,
            },
            continuity_id=s2_prearm_gate.continuity_id or "continuity-000",
        )
        return (
            subscription_confirmed,
            received_subscription_data,
            f"S2_PREARM_FAILED:{failure_reason}",
        )

    def fail_s2_runtime(reason: str) -> tuple[bool, bool, str]:
        assert s2_phase_runtime is not None
        s2_phase_runtime.fail(reason)
        return subscription_confirmed, received_subscription_data, f"S2_PHASE_FAILED:{reason}"

    def finish_s2_prearm_cutoff() -> tuple[bool, bool, str | None]:
        assert s2_prearm_gate is not None
        now_utc = utc_now()
        now_monotonic = monotonic_now()
        s2_prearm_gate.complete(now_utc=now_utc, now_monotonic=now_monotonic)
        if s2_prearm_gate.is_failed:
            return fail_s2_prearm()
        writer.close_data_admission(reason="S2_PREARM_CUTOFF")
        writer.append_lifecycle(
            "S2_PREARM_CUTOFF",
            details={"decision_cutoff_utc": s2_prearm_gate.decision_cutoff_utc.isoformat()},
            continuity_id=s2_prearm_gate.continuity_id or "continuity-000",
            connection_id=s2_prearm_gate.connection_id,
        )
        return subscription_confirmed, received_subscription_data, None

    def freeze_s2_phase_cutoff() -> tuple[bool, bool, str | None]:
        assert s2_phase_runtime is not None
        try:
            s2_phase_runtime.freeze_cutoff(
                now_utc=utc_now(), now_monotonic=monotonic_now(), writer=writer
            )
        except Exception as exc:
            return fail_s2_runtime(f"CUTOFF_DECISION_FAILED:{type(exc).__name__}")
        return subscription_confirmed, received_subscription_data, None

    def finish_s2_phase_stream() -> tuple[bool, bool, str | None]:
        assert s2_phase_runtime is not None
        s2_phase_runtime.begin_finalization(now_monotonic=monotonic_now())
        if s2_phase_runtime.phase is S2CapturePhase.FAILED:
            return (
                subscription_confirmed,
                received_subscription_data,
                s2_phase_runtime.failure_reason or "STRESS_EVIDENCE_INCOMPLETE",
            )
        return subscription_confirmed, received_subscription_data, None

    while monotonic_now() < deadline:
        if s2_prearm_gate is not None:
            if s2_phase_runtime is not None:
                s2_phase_runtime.check_prearm_clock(
                    now_utc=utc_now(), now_monotonic=monotonic_now()
                )
                if s2_phase_runtime.phase is S2CapturePhase.FAILED:
                    return fail_s2_runtime(s2_phase_runtime.failure_reason or "PREARM_FAILED")
                if (
                    not s2_phase_runtime.cutoff_decision
                    and monotonic_now() >= s2_phase_runtime.cutoff_monotonic_deadline
                ):
                    cutoff_result = freeze_s2_phase_cutoff()
                    if cutoff_result[2] is not None:
                        return cutoff_result
            else:
                s2_prearm_gate.check_clock(now_utc=utc_now(), now_monotonic=monotonic_now())
            if s2_prearm_gate.is_failed:
                return fail_s2_prearm()
        if attempt > 0 and retry_delay_seconds > 0:
            retry_deadline = min(deadline, monotonic_now() + retry_delay_seconds)
            while monotonic_now() < retry_deadline:
                if stop_event is not None and stop_event.is_set():
                    if s2_phase_runtime is not None:
                        return fail_s2_runtime("OWNER_STOP_REQUESTED")
                    if s2_prearm_gate is not None:
                        return fail_s2_prearm("OWNER_STOP_REQUESTED")
                    writer.close_data_admission(reason="OWNER_STOP")
                    writer.append_lifecycle(
                        "OWNER_STOP_REQUESTED",
                        details={"safe_shutdown": True},
                        continuity_id="continuity-000",
                    )
                    return (
                        subscription_confirmed,
                        received_subscription_data,
                        "OWNER_STOP_REQUESTED",
                    )
                await asyncio.sleep(min(1.0, retry_deadline - monotonic_now()))
        if monotonic_now() >= deadline:
            if s2_phase_runtime is not None:
                return finish_s2_phase_stream()
            break
        if stop_event is not None and stop_event.is_set():
            if s2_phase_runtime is not None:
                return fail_s2_runtime("OWNER_STOP_REQUESTED")
            if s2_prearm_gate is not None:
                return fail_s2_prearm("OWNER_STOP_REQUESTED")
            writer.close_data_admission(reason="OWNER_STOP")
            writer.append_lifecycle(
                "OWNER_STOP_REQUESTED",
                details={"safe_shutdown": True},
                continuity_id="continuity-000",
            )
            return (
                subscription_confirmed,
                received_subscription_data,
                "OWNER_STOP_REQUESTED",
            )
        connection_id = f"ws-{attempt:03d}-{uuid.uuid4().hex[:8]}"
        continuity_id = f"continuity-{attempt:03d}"
        connected = False
        connected_at: float | None = None
        if attempt > 0:
            writer.append_lifecycle(
                "RECONNECTING" if ever_connected else "CONNECT_RETRYING",
                details={"attempt": attempt, "new_continuity_boundary": True},
                continuity_id=continuity_id,
                connection_id=connection_id,
            )
        remaining = deadline - monotonic_now()
        if remaining <= 0:
            if attempt > 0:
                # A retry was announced; close its lifecycle cleanly before stopping.
                writer.append_lifecycle(
                    "CONNECTING",
                    details={"endpoint_class": "PRODUCTION_PUBLIC_READ_ONLY", "attempt": attempt},
                    continuity_id=continuity_id,
                    connection_id=connection_id,
                )
                writer.append_lifecycle(
                    "CONNECTION_FAILED",
                    details={
                        "reason": "capture deadline elapsed before connect",
                        "attempt": attempt,
                    },
                    continuity_id=continuity_id,
                    connection_id=connection_id,
                )
                writer.append_lifecycle(
                    "GAP_DETECTED",
                    details={"reason": "capture deadline elapsed before reconnect"},
                    continuity_id=continuity_id,
                    connection_id=connection_id,
                    gap_class="GAP_UNKNOWN",
                )
            break
        writer.append_lifecycle(
            "CONNECTING",
            details={"endpoint_class": "PRODUCTION_PUBLIC_READ_ONLY", "attempt": attempt},
            continuity_id=continuity_id,
            connection_id=connection_id,
        )
        try:
            remaining = deadline - monotonic_now()
            if remaining <= 0:
                last_error = "capture deadline elapsed before WebSocket connect"
                writer.append_lifecycle(
                    "CONNECTION_FAILED",
                    details={"reason": last_error, "attempt": attempt},
                    continuity_id=continuity_id,
                    connection_id=connection_id,
                )
                writer.append_lifecycle(
                    "GAP_DETECTED",
                    details={"reason": last_error},
                    continuity_id=continuity_id,
                    connection_id=connection_id,
                    gap_class="GAP_UNKNOWN",
                )
                break
            async with websockets.connect(
                PRODUCTION_WS_URL,
                open_timeout=min(8.0, remaining),
                close_timeout=2,
                ping_interval=20,
                ping_timeout=10,
                max_size=MAX_WS_MESSAGE_BYTES + int(persist_frame_envelopes),
                max_queue=max_queue_size,
            ) as websocket:
                connected = True
                connected_at = monotonic_now()
                writer.append_lifecycle(
                    "CONNECTED",
                    details={"endpoint_class": "PRODUCTION_PUBLIC_READ_ONLY"},
                    continuity_id=continuity_id,
                    connection_id=connection_id,
                )
                if ever_connected:
                    writer.append_lifecycle(
                        "RECONNECTED",
                        details={"attempt": attempt, "new_continuity_boundary": True},
                        continuity_id=continuity_id,
                        connection_id=connection_id,
                    )
                if pending_gap_sequence is not None:
                    writer.append_lifecycle(
                        "GAP_CLOSED",
                        details={
                            "gap_record_sequence": pending_gap_sequence,
                            "gap_connection_id": pending_gap_connection_id,
                            "resumed_connection_id": connection_id,
                        },
                        continuity_id=continuity_id,
                        connection_id=connection_id,
                    )
                    pending_gap_sequence = None
                    pending_gap_connection_id = None
                ever_connected = True
                request_text = build_public_ws_request(
                    "public/subscribe",
                    {"channels": list(channels)},
                    allowed_channels=allowed_channels,
                    request_id=1,
                )
                request_record = writer.append_outbound_request(
                    method="public/subscribe",
                    raw_request_text=request_text,
                    transport="websocket",
                    continuity_id=continuity_id,
                    connection_id=connection_id,
                )
                if s2_phase_runtime is not None:
                    s2_phase_runtime.subscription_started(request_record, channels)
                    if s2_phase_runtime.phase is S2CapturePhase.FAILED:
                        return fail_s2_runtime(
                            s2_phase_runtime.failure_reason or "PREARM_SUBSCRIPTION_FAILED"
                        )
                elif s2_prearm_gate is not None:
                    s2_prearm_gate.begin_subscription(request_record, channels)
                    if s2_prearm_gate.is_failed:
                        return fail_s2_prearm()
                    writer.append_lifecycle(
                        "S2_PREARM_STATE",
                        details={"state": s2_prearm_gate.state.value},
                        continuity_id=continuity_id,
                        connection_id=connection_id,
                    )
                writer.append_lifecycle(
                    "SUBSCRIPTION_REQUESTED",
                    details={"channels": list(channels)},
                    continuity_id=continuity_id,
                    connection_id=connection_id,
                )
                request_send_started_monotonic = (
                    monotonic_now() if persist_frame_envelopes else None
                )
                await websocket.send(request_text)
                request_send_completed_monotonic = (
                    monotonic_now() if persist_frame_envelopes else None
                )
                while True:
                    now_monotonic = monotonic_now()
                    if s2_prearm_gate is not None:
                        if s2_phase_runtime is not None:
                            s2_phase_runtime.check_prearm_clock(
                                now_utc=utc_now(), now_monotonic=now_monotonic
                            )
                            if s2_phase_runtime.phase is S2CapturePhase.FAILED:
                                return fail_s2_runtime(
                                    s2_phase_runtime.failure_reason or "PREARM_FAILED"
                                )
                            if (
                                not s2_phase_runtime.cutoff_decision
                                and now_monotonic >= s2_phase_runtime.cutoff_monotonic_deadline
                            ):
                                cutoff_result = freeze_s2_phase_cutoff()
                                if cutoff_result[2] is not None:
                                    return cutoff_result
                        else:
                            s2_prearm_gate.check_clock(
                                now_utc=utc_now(), now_monotonic=now_monotonic
                            )
                        if s2_prearm_gate.is_failed:
                            return fail_s2_prearm()
                    if s2_phase_runtime is not None and now_monotonic >= deadline:
                        queued_frames = _queued_websocket_frame_count(websocket)
                        if queued_frames is None:
                            return fail_s2_runtime(
                                "SUBSCRIBED_FRAME_QUEUE_STATE_UNVERIFIED_AT_STRESS_END"
                            )
                        if queued_frames:
                            return fail_s2_runtime(
                                f"SUBSCRIBED_FRAMES_PENDING_AT_STRESS_END:{queued_frames}"
                            )
                        return finish_s2_phase_stream()
                    if stop_event is not None and stop_event.is_set():
                        if s2_phase_runtime is not None:
                            return fail_s2_runtime("OWNER_STOP_REQUESTED")
                        if s2_prearm_gate is not None:
                            return fail_s2_prearm("OWNER_STOP_REQUESTED")
                        writer.append_lifecycle(
                            "OWNER_STOP_REQUESTED",
                            details={"safe_shutdown": True},
                            continuity_id=continuity_id,
                            connection_id=connection_id,
                        )
                        return (
                            subscription_confirmed,
                            received_subscription_data,
                            "OWNER_STOP_REQUESTED",
                        )
                    if pilot_mode:
                        stop_reason: str | None = None
                        if writer.total_bytes_written >= session_soft_limit_bytes:
                            stop_reason = "SESSION_SOFT_BYTE_LIMIT_REACHED"
                        elif writer.raw_record_count >= writer.max_records - 1000:
                            stop_reason = "SESSION_RECORD_SAFETY_LIMIT_REACHED"
                        elif now_monotonic - last_index_seen > index_stale_seconds:
                            stop_reason = "INDEX_DATA_STALE"
                        elif now_monotonic - stream_started > startup_timeout_seconds and (
                            required_ids - books_seen or required_ids - tickers_seen
                        ):
                            stop_reason = "REQUIRED_INSTRUMENT_BOOK_OR_TICKER_MISSING"
                        if stop_reason is not None:
                            writer.append_lifecycle(
                                "PILOT_STOP_HEALTH_OR_RESOURCE_LIMIT",
                                details={"reason": stop_reason},
                                continuity_id=continuity_id,
                                connection_id=connection_id,
                            )
                            return subscription_confirmed, received_subscription_data, stop_reason
                        _record_selected_market_staleness(
                            writer,
                            last_seen_by_kind={
                                "book": last_book_by_instrument,
                                "ticker": last_ticker_by_instrument,
                            },
                            stale_alerted=stale_alerted,
                            now_monotonic=now_monotonic,
                            stale_after_seconds=ticker_stale_seconds,
                            continuity_id=continuity_id,
                            connection_id=connection_id,
                        )
                    if (
                        pilot_mode
                        and resource_callback is not None
                        and now_monotonic - last_resource_check >= 1.0
                    ):
                        queue_depth: int | None = None
                        receive_messages = getattr(websocket, "recv_messages", None)
                        frames = getattr(receive_messages, "frames", None)
                        qsize = getattr(frames, "qsize", None)
                        if callable(qsize):
                            try:
                                queue_depth = int(qsize())
                            except (TypeError, ValueError):
                                queue_depth = None
                        elif frames is not None:
                            try:
                                queue_depth = len(frames)
                            except (TypeError, ValueError):
                                queue_depth = None
                        resource_reason = resource_callback(queue_depth)
                        last_resource_check = now_monotonic
                        if resource_reason is not None:
                            writer.close_data_admission(reason="CAPTURE_STOP")
                            writer.append_lifecycle(
                                "PILOT_STOP_RESOURCE_LIMIT",
                                details={"reason": resource_reason},
                                continuity_id=continuity_id,
                                connection_id=connection_id,
                            )
                            return (
                                subscription_confirmed,
                                received_subscription_data,
                                f"RESOURCE_SAFETY:{resource_reason}",
                            )
                    if progress_callback is not None and now_monotonic - last_progress >= 30.0:
                        progress_callback()
                        last_progress = now_monotonic
                    remaining = max(0.0, deadline - monotonic_now())
                    receive_remaining = remaining
                    if s2_prearm_gate is not None and not s2_prearm_gate.is_ready:
                        receive_remaining = min(
                            remaining,
                            s2_prearm_gate.prearm_monotonic_deadline - monotonic_now(),
                        )
                        if receive_remaining <= 0:
                            s2_prearm_gate.check_clock(
                                now_utc=utc_now(), now_monotonic=monotonic_now()
                            )
                            if s2_prearm_gate.is_failed:
                                return fail_s2_prearm()
                            continue
                    try:
                        raw_text = await asyncio.wait_for(
                            websocket.recv(),
                            timeout=(
                                min(1.0, receive_remaining)
                                if pilot_mode or s2_prearm_gate is not None
                                else max(0.05, remaining)
                            ),
                        )
                    except TimeoutError as exc:
                        if persist_frame_envelopes and pending_response_requests:
                            raise PublicIntegrationBlocked(
                                "heartbeat test response was not observed before receive timeout"
                            ) from exc
                        if s2_phase_runtime is not None and monotonic_now() >= deadline:
                            queued_frames = _queued_websocket_frame_count(websocket)
                            if queued_frames is None:
                                return fail_s2_runtime(
                                    "SUBSCRIBED_FRAME_QUEUE_STATE_UNVERIFIED_AT_STRESS_END"
                                )
                            if queued_frames:
                                return fail_s2_runtime(
                                    f"SUBSCRIBED_FRAMES_PENDING_AT_STRESS_END:{queued_frames}"
                                )
                            return finish_s2_phase_stream()
                        if (
                            pilot_mode or s2_prearm_gate is not None
                        ) and monotonic_now() < deadline:
                            if s2_phase_runtime is not None:
                                s2_phase_runtime.check_prearm_clock(
                                    now_utc=utc_now(), now_monotonic=monotonic_now()
                                )
                                if s2_phase_runtime.phase is S2CapturePhase.FAILED:
                                    return fail_s2_runtime(
                                        s2_phase_runtime.failure_reason or "PREARM_FAILED"
                                    )
                                if (
                                    not s2_phase_runtime.cutoff_decision
                                    and monotonic_now()
                                    >= s2_phase_runtime.cutoff_monotonic_deadline
                                ):
                                    cutoff_result = freeze_s2_phase_cutoff()
                                    if cutoff_result[2] is not None:
                                        return cutoff_result
                            elif s2_prearm_gate is not None:
                                s2_prearm_gate.check_clock(
                                    now_utc=utc_now(), now_monotonic=monotonic_now()
                                )
                                if s2_prearm_gate.is_failed:
                                    return fail_s2_prearm()
                            continue
                        break
                    frame_received_monotonic = monotonic_now()
                    received_at = utc_now() if persist_frame_envelopes else None
                    if persist_frame_envelopes and isinstance(raw_text, (str, bytes)):
                        if received_at is None or (
                            request_send_started_monotonic is None
                            or request_send_completed_monotonic is None
                        ):
                            raise CaptureIntegrityError(
                                "subscription send monotonic bracket is unavailable"
                            )
                        raw_frame_bytes = (
                            raw_text.encode("utf-8") if isinstance(raw_text, str) else raw_text
                        )
                        _append_websocket_frame_envelope(
                            writer,
                            raw_frame_bytes=raw_frame_bytes,
                            frame_encoding=("utf-8" if isinstance(raw_text, str) else "binary"),
                            subscription_request_id=1,
                            subscription_request_record_sequence=request_record.record_sequence,
                            received_at=received_at,
                            received_monotonic=frame_received_monotonic,
                            request_send_started_monotonic=request_send_started_monotonic,
                            request_send_completed_monotonic=request_send_completed_monotonic,
                            response_request_contexts=tuple(pending_response_requests.values()),
                            continuity_id=continuity_id,
                            connection_id=connection_id,
                        )
                    if s2_prearm_gate is not None and s2_phase_runtime is None:
                        s2_prearm_gate.check_clock(now_utc=utc_now(), now_monotonic=monotonic_now())
                        if s2_prearm_gate.is_failed:
                            return fail_s2_prearm()
                    if s2_phase_runtime is not None:
                        if (
                            not s2_phase_runtime.cutoff_decision
                            and monotonic_now() >= s2_phase_runtime.cutoff_monotonic_deadline
                        ):
                            cutoff_result = freeze_s2_phase_cutoff()
                            if cutoff_result[2] is not None:
                                return cutoff_result
                    elif s2_prearm_gate is not None and monotonic_now() >= deadline:
                        return finish_s2_prearm_cutoff()
                    if writer.close_data_admission_if_deadline_elapsed():
                        writer.note_late_market_data_rejection()
                        if s2_prearm_gate is not None:
                            return finish_s2_prearm_cutoff()
                        if persist_frame_envelopes and pending_response_requests:
                            raise PublicIntegrationBlocked(
                                "heartbeat test response was not observed before "
                                "data admission closed"
                            )
                        return subscription_confirmed, received_subscription_data, None
                    if not isinstance(raw_text, str):
                        raise PublicIntegrationBlocked(
                            "unexpected non-text Deribit WebSocket frame"
                        )
                    frame_bytes = len(raw_text.encode("utf-8"))
                    if frame_bytes > MAX_WS_MESSAGE_BYTES:
                        raise PublicIntegrationBlocked(
                            "CAPTURE_PROFILE_CAP_EXCEEDED: WebSocket frame exceeds 4 MiB"
                        )
                    if s2_phase_runtime is not None:
                        frame_cap = s2_phase_runtime.cap_ledger.measure(
                            "websocket_frame_bytes", frame_bytes
                        )
                        if frame_cap.decision != "ALLOW":
                            raise PublicIntegrationBlocked(
                                "CAPTURE_PROFILE_CAP_EXCEEDED: "
                                + (frame_cap.failure_reason or "WebSocket frame cap exceeded")
                            )
                    if received_at is None:
                        received_at = utc_now()
                    try:
                        message = json.loads(raw_text, parse_float=Decimal, parse_int=int)
                    except json.JSONDecodeError as exc:
                        raise PublicIntegrationBlocked(
                            "Deribit WebSocket frame is not valid JSON"
                        ) from exc
                    except (ValueError, InvalidOperation, RecursionError) as exc:
                        if not persist_frame_envelopes:
                            raise
                        raise PublicIntegrationBlocked(
                            f"Deribit WebSocket frame parser failed ({type(exc).__name__})"
                        ) from exc
                    method = message.get("method") if isinstance(message, dict) else None
                    if method == "subscription":
                        params = message.get("params", {})
                        channel = params.get("channel") if isinstance(params, dict) else None
                        data = params.get("data") if isinstance(params, dict) else None
                        if not isinstance(channel, str) or channel not in allowed_channels:
                            raise PublicIntegrationBlocked(
                                "venue sent an unrequested public channel"
                            )
                        payload_validation_failure: str | None = None
                        instrument_id = None
                        if isinstance(data, dict) and isinstance(data.get("instrument_name"), str):
                            instrument_id = data["instrument_name"]
                        channel_instrument_id = _channel_instrument(channel)
                        if channel_instrument_id is not None:
                            if instrument_id is not None and instrument_id != channel_instrument_id:
                                payload_validation_failure = (
                                    "subscription payload instrument does not match its channel"
                                )
                            instrument_id = channel_instrument_id
                        elif channel.startswith("instrument.state."):
                            if instrument_id not in required_ids:
                                instrument_id = None
                        elif instrument_id is not None:
                            payload_validation_failure = (
                                "instrument-bearing payload arrived on a non-instrument channel"
                            )
                        market_record = writer.append_market_message(
                            raw_payload_text=raw_text,
                            channel_or_method=channel,
                            transport="websocket",
                            received_time=received_at,
                            continuity_id=continuity_id,
                            connection_id=connection_id,
                            instrument_id=instrument_id,
                            received_monotonic_seconds=(
                                frame_received_monotonic if persist_frame_envelopes else None
                            ),
                        )
                        if payload_validation_failure is not None:
                            raise PublicIntegrationBlocked(payload_validation_failure)
                        if s2_phase_runtime is not None:
                            s2_phase_runtime.observe_market_record(
                                market_record,
                                received_monotonic=frame_received_monotonic,
                            )
                            if writer.gap_count:
                                return fail_s2_runtime("SOURCE_SEQUENCE_GAP_DETECTED")
                            if s2_phase_runtime.phase is S2CapturePhase.FAILED:
                                return fail_s2_runtime(
                                    s2_phase_runtime.failure_reason or "STRESS_EVIDENCE_INVALID"
                                )
                        elif s2_prearm_gate is not None and (
                            channel == "deribit_price_index.btc_usdc" or channel.startswith("book.")
                        ):
                            prior_state = s2_prearm_gate.state
                            s2_prearm_gate.observe_market_record(market_record)
                            if s2_prearm_gate.is_failed:
                                return fail_s2_prearm()
                            if s2_prearm_gate.state is not prior_state:
                                writer.append_lifecycle(
                                    "S2_PREARM_STATE",
                                    details={
                                        "state": s2_prearm_gate.state.value,
                                        "ready_at_utc": (
                                            s2_prearm_gate.ready_at_utc.isoformat()
                                            if s2_prearm_gate.ready_at_utc is not None
                                            else None
                                        ),
                                    },
                                    continuity_id=continuity_id,
                                    connection_id=connection_id,
                                )
                        received_subscription_data = True
                        if prospective_pair_profile is not None and writer.gap_count:
                            return (
                                subscription_confirmed,
                                received_subscription_data,
                                "SOURCE_SEQUENCE_GAP_DETECTED",
                            )
                        observed_at = monotonic_now()
                        if channel == "deribit_price_index.btc_usdc":
                            last_index_seen = observed_at
                        if channel.startswith("ticker.") and instrument_id is not None:
                            tickers_seen.add(instrument_id)
                            last_ticker_by_instrument[instrument_id] = observed_at
                        if channel.startswith("book.") and instrument_id is not None:
                            books_seen.add(instrument_id)
                            last_book_by_instrument[instrument_id] = observed_at
                        if (
                            pilot_mode
                            and channel.startswith("instrument.state.")
                            and instrument_id in required_ids
                            and isinstance(data, dict)
                            and data.get("state") != "open"
                        ):
                            state_value = data.get("state")
                            writer.close_data_admission(reason="CAPTURE_STOP")
                            writer.append_lifecycle(
                                "PILOT_STOP_INSTRUMENT_STATE_TRANSITION",
                                details={"instrument_id": instrument_id, "state": state_value},
                                continuity_id=continuity_id,
                                connection_id=connection_id,
                                instrument_id=instrument_id,
                            )
                            return (
                                subscription_confirmed,
                                received_subscription_data,
                                f"UNEXPECTED_SELECTED_INSTRUMENT_STATE:{state_value}",
                            )
                        if progress_callback is not None and observed_at - last_progress >= 30.0:
                            progress_callback()
                            last_progress = observed_at
                    elif isinstance(message, dict) and message.get("id") == 1:
                        response_record = writer.append_market_message(
                            raw_payload_text=raw_text,
                            channel_or_method="public/subscribe",
                            transport="websocket",
                            received_time=received_at,
                            continuity_id=continuity_id,
                            connection_id=connection_id,
                            received_monotonic_seconds=(
                                frame_received_monotonic if persist_frame_envelopes else None
                            ),
                        )
                        if message.get("error"):
                            raise PublicIntegrationBlocked(
                                "public/subscribe was rejected by Deribit"
                            )
                        result = message.get("result")
                        if route_c_index_only_profile is not None:
                            acknowledgement_matches = result == list(channels)
                        else:
                            acknowledgement_matches = isinstance(result, list) and set(
                                result
                            ) == set(channels)
                        if not acknowledgement_matches:
                            raise PublicIntegrationBlocked(
                                "subscription confirmation did not match requested channels"
                            )
                        subscription_confirmed = True
                        if s2_phase_runtime is not None:
                            s2_phase_runtime.subscription_confirmed(
                                response_record, tuple(sorted(result))
                            )
                            if s2_phase_runtime.phase is S2CapturePhase.FAILED:
                                return fail_s2_runtime(
                                    s2_phase_runtime.failure_reason
                                    or "PREARM_ACKNOWLEDGMENT_FAILED"
                                )
                        elif s2_prearm_gate is not None:
                            prior_state = s2_prearm_gate.state
                            s2_prearm_gate.confirm_subscription(
                                response_record, tuple(sorted(result))
                            )
                            if s2_prearm_gate.is_failed:
                                return fail_s2_prearm()
                            if s2_prearm_gate.state is not prior_state:
                                writer.append_lifecycle(
                                    "S2_PREARM_STATE",
                                    details={"state": s2_prearm_gate.state.value},
                                    continuity_id=continuity_id,
                                    connection_id=connection_id,
                                )
                        writer.append_lifecycle(
                            "SUBSCRIPTION_CONFIRMED",
                            details={"channels": list(channels)},
                            continuity_id=continuity_id,
                            connection_id=connection_id,
                        )
                    elif isinstance(message, dict) and method in {"heartbeat", "test_request"}:
                        writer.append_lifecycle(
                            "HEARTBEAT",
                            details={"method": method, "params": message.get("params", {})},
                            continuity_id=continuity_id,
                            connection_id=connection_id,
                        )
                        heartbeat_record = writer.append_market_message(
                            raw_payload_text=raw_text,
                            channel_or_method=f"heartbeat.{method}",
                            transport="websocket",
                            received_time=received_at,
                            continuity_id=continuity_id,
                            connection_id=connection_id,
                            received_monotonic_seconds=(
                                frame_received_monotonic if persist_frame_envelopes else None
                            ),
                        )
                        if s2_phase_runtime is not None:
                            s2_phase_runtime.observe_market_record(
                                heartbeat_record,
                                received_monotonic=frame_received_monotonic,
                            )
                            if writer.gap_count:
                                return fail_s2_runtime("SOURCE_SEQUENCE_GAP_DETECTED")
                        heartbeat_params = message.get("params", {})
                        asks_for_test = method == "test_request" or (
                            method == "heartbeat"
                            and isinstance(heartbeat_params, dict)
                            and heartbeat_params.get("type") == "test_request"
                        )
                        if asks_for_test:
                            if persist_frame_envelopes and 2 in pending_response_requests:
                                raise PublicIntegrationBlocked(
                                    "prior heartbeat test response is incomplete"
                                )
                            heartbeat_request = build_public_ws_request(
                                "public/test", {}, allowed_channels=allowed_channels, request_id=2
                            )
                            heartbeat_request_record = writer.append_outbound_request(
                                method="public/test",
                                raw_request_text=heartbeat_request,
                                transport="websocket",
                                continuity_id=continuity_id,
                                connection_id=connection_id,
                            )
                            heartbeat_send_started_monotonic = (
                                monotonic_now() if persist_frame_envelopes else None
                            )
                            await websocket.send(heartbeat_request)
                            heartbeat_send_completed_monotonic = (
                                monotonic_now() if persist_frame_envelopes else None
                            )
                            if persist_frame_envelopes:
                                if (
                                    heartbeat_send_started_monotonic is None
                                    or heartbeat_send_completed_monotonic is None
                                ):
                                    raise CaptureIntegrityError(
                                        "heartbeat request send timing bracket is unavailable"
                                    )
                                pending_response_requests[2] = {
                                    "request_id": 2,
                                    "request_record_sequence": (
                                        heartbeat_request_record.record_sequence
                                    ),
                                    "request_method": "public/test",
                                    "send_started_monotonic_seconds": (
                                        heartbeat_send_started_monotonic
                                    ),
                                    "send_completed_monotonic_seconds": (
                                        heartbeat_send_completed_monotonic
                                    ),
                                }
                    elif isinstance(message, dict) and (
                        message.get("id") == 2
                        and (
                            not persist_frame_envelopes
                            or message.get("id") in pending_response_requests
                        )
                    ):
                        test_record = writer.append_market_message(
                            raw_payload_text=raw_text,
                            channel_or_method="public/test",
                            transport="websocket",
                            received_time=received_at,
                            continuity_id=continuity_id,
                            connection_id=connection_id,
                            received_monotonic_seconds=(
                                frame_received_monotonic if persist_frame_envelopes else None
                            ),
                        )
                        if s2_phase_runtime is not None:
                            s2_phase_runtime.observe_market_record(
                                test_record,
                                received_monotonic=frame_received_monotonic,
                            )
                            if writer.gap_count:
                                return fail_s2_runtime("SOURCE_SEQUENCE_GAP_DETECTED")
                        if message.get("error"):
                            raise PublicIntegrationBlocked(
                                "Deribit public heartbeat test request failed"
                            )
                        if persist_frame_envelopes:
                            del pending_response_requests[2]
                    else:
                        raise PublicIntegrationBlocked(
                            "unrecognized Deribit public WebSocket response"
                        )
                    if monotonic_now() >= deadline:
                        if s2_phase_runtime is not None:
                            queued_frames = _queued_websocket_frame_count(websocket)
                            if queued_frames is None:
                                return fail_s2_runtime(
                                    "SUBSCRIBED_FRAME_QUEUE_STATE_UNVERIFIED_AT_STRESS_END"
                                )
                            if queued_frames:
                                return fail_s2_runtime(
                                    f"SUBSCRIBED_FRAMES_PENDING_AT_STRESS_END:{queued_frames}"
                                )
                            return finish_s2_phase_stream()
                        if s2_prearm_gate is not None:
                            return finish_s2_prearm_cutoff()
                        if persist_frame_envelopes and pending_response_requests:
                            raise PublicIntegrationBlocked(
                                "heartbeat test response was not observed before capture deadline"
                            )
                        writer.close_data_admission(reason="DURATION_ELAPSED")
                        return subscription_confirmed, received_subscription_data, None
                return subscription_confirmed, received_subscription_data, None
        except CaptureAdmissionClosed:
            if s2_phase_runtime is not None:
                return fail_s2_runtime("RAW_DATA_ADMISSION_CLOSED_BEFORE_STRESS_END")
            if s2_prearm_gate is not None:
                return finish_s2_prearm_cutoff()
            if persist_frame_envelopes and pending_response_requests:
                return (
                    subscription_confirmed,
                    received_subscription_data,
                    "PublicIntegrationBlocked: heartbeat test response was not observed "
                    "before data admission closed",
                )
            writer.close_data_admission(reason="DURATION_ELAPSED")
            return subscription_confirmed, received_subscription_data, None
        except (
            OSError,
            TimeoutError,
            websockets.exceptions.WebSocketException,
            PublicIntegrationBlocked,
        ) as exc:
            message_size_rejected = persist_frame_envelopes and _websocket_closed_for_message_size(
                exc
            )
            last_error = (
                "PublicIntegrationBlocked: WebSocket message-size close (1009) "
                "before application frame delivery"
                if message_size_rejected
                else f"{type(exc).__name__}: {exc}"
            )
            if persist_frame_envelopes and pending_response_requests:
                last_error = (
                    "PublicIntegrationBlocked: heartbeat test response was not observed "
                    f"before connection ended ({type(exc).__name__})"
                )
            if s2_phase_runtime is not None:
                return fail_s2_runtime(
                    f"TRANSPORT_OR_PROTOCOL_FAILURE:{type(exc).__name__}:{str(exc)[:160]}"
                )
            if message_size_rejected:
                writer.append_lifecycle(
                    "WEBSOCKET_FRAME_LIMIT_REJECTED",
                    details={
                        "reason": "WEBSOCKET_MESSAGE_TOO_BIG_CLOSE",
                        "capture_stage": "TRANSPORT_REJECTED_BEFORE_APP_RECEIPT",
                        "configured_client_frame_limit_bytes": MAX_WS_MESSAGE_BYTES,
                        "raw_frame_available": False,
                        "frame_bytes_received": None,
                        "frame_sha256": None,
                        "observed_at_utc": utc_now().isoformat(),
                        "observed_monotonic_seconds": monotonic_now(),
                    },
                    continuity_id=continuity_id,
                    connection_id=connection_id,
                )
            writer.append_lifecycle(
                "DISCONNECTED" if connected else "CONNECTION_FAILED",
                details={"reason": last_error, "attempt": attempt},
                continuity_id=continuity_id,
                connection_id=connection_id,
            )
            gap_record = writer.append_lifecycle(
                "GAP_DETECTED",
                details={
                    "affected_channels": list(channels),
                    "reason": "WEBSOCKET_DISCONNECT_OR_FAILED_CONNECT",
                    "connection_id": connection_id,
                },
                continuity_id=continuity_id,
                connection_id=connection_id,
                gap_class="GAP_UNKNOWN",
            )
            pending_gap_sequence = gap_record.record_sequence
            pending_gap_connection_id = connection_id
            if s2_prearm_gate is not None:
                return fail_s2_prearm(f"TRANSPORT_DISCONNECT_OR_GAP:{type(exc).__name__}")
            if not allow_reconnect:
                break
            if (
                isinstance(exc, PublicIntegrationBlocked)
                or message_size_rejected
                or (persist_frame_envelopes and pending_response_requests)
            ):
                break
            failed_at = monotonic_now()
            if connected_at is not None and failed_at - connected_at >= (
                WS_RECONNECT_STABLE_RESET_SECONDS
            ):
                consecutive_failures = 1
            else:
                consecutive_failures += 1
            if consecutive_failures >= MAX_CONSECUTIVE_WS_FAILURES or failed_at >= deadline:
                if failed_at >= deadline:
                    writer.close_data_admission(reason="DURATION_ELAPSED")
                break
            retry_delay_seconds = min(
                WS_RECONNECT_MAX_BACKOFF_SECONDS,
                WS_RECONNECT_INITIAL_BACKOFF_SECONDS * (2 ** (consecutive_failures - 1)),
            )
            attempt += 1
    writer.close_data_admission_if_deadline_elapsed()
    if s2_phase_runtime is not None:
        return finish_s2_phase_stream()
    if s2_prearm_gate is not None:
        return finish_s2_prearm_cutoff()
    return subscription_confirmed, received_subscription_data, last_error


async def receive_public_prospective_pair_stream(
    writer: CaptureSessionWriter,
    profile: ProspectivePairCaptureProfile,
    *,
    deadline: float,
    progress_callback: Callable[[], None] | None = None,
    resource_callback: Callable[[int | None], str | None] | None = None,
    stop_event: Event | None = None,
    startup_timeout_seconds: float = 30.0,
    clock_utc: Callable[[], datetime] | None = None,
    clock_monotonic: Callable[[], float] | None = None,
) -> tuple[bool, bool, str | None]:
    """Run the existing framed receiver with one exact prospective profile."""

    validate_prospective_pair_capture_profile(profile)
    monotonic_now = clock_monotonic or time.monotonic
    remaining = deadline - monotonic_now()
    if not math.isfinite(remaining) or not 0 < remaining <= MAX_CAPTURE_SECONDS:
        raise ValueError("prospective capture deadline must be positive and at most 120 seconds")
    if not writer.records_post_fsync_observations:
        raise ProspectivePairError(
            ProspectivePairState.INVALID_DISCOVERY,
            "prospective capture requires opt-in post-fsync observations",
        )
    return await _receive_public_stream(
        writer,
        channels=profile.channels,
        option_ids=profile.option_ids,
        future_ids=(profile.future_metadata.instrument_id,),
        selected_instrument_ids=profile.instrument_ids,
        include_perpetual=False,
        pilot_mode=False,
        deadline=deadline,
        progress_callback=progress_callback,
        resource_callback=resource_callback,
        stop_event=stop_event,
        startup_timeout_seconds=startup_timeout_seconds,
        prospective_pair_profile=profile,
        persist_frame_envelopes=True,
        allow_reconnect=False,
        max_queue_size=8,
        clock_utc=clock_utc,
        clock_monotonic=clock_monotonic,
    )


async def receive_public_s2_prearm_stream(
    writer: CaptureSessionWriter,
    gate: S2PrearmStreamGate,
    *,
    stop_event: Event | None = None,
) -> Any:
    """Reuse the production public receiver for one exact S2 pre-arm session."""
    channels = tuple(sorted(gate.channels))
    if (
        writer.product_scope != DERIVATIVE_PRODUCT_SCOPE
        or writer.manifest_schema_version != MANIFEST_SCHEMA_VERSION_V2
        or writer.normalizer_version != NORMALIZER_VERSION_V2
        or writer.source_channels != channels
        or "public/subscribe" not in writer.source_methods
        or len(channels) > 64
        or len(gate.required_instrument_ids) > 15
    ):
        raise ValueError("capture writer is not configured for the exact bounded S2 plan")
    writer.set_instrument_ids(gate.required_instrument_ids)
    confirmed, received, error = await _receive_public_stream(
        writer,
        channels=channels,
        option_ids=gate.option_ids,
        include_perpetual=False,
        deadline=gate.cutoff_monotonic_deadline,
        future_ids=(gate.future_id,),
        stop_event=stop_event,
        s2_prearm_gate=gate,
    )
    if error is not None or not confirmed or not received or not gate.is_ready:
        if not gate.is_failed:
            gate.fail(error or "S2_PREARM_STREAM_INCOMPLETE")
            writer.close_data_admission(reason="S2_PREARM_FAILED")
            writer.append_lifecycle(
                "S2_PREARM_FAILED",
                details={
                    "reason": gate.failure_reason or "S2_PREARM_STREAM_INCOMPLETE",
                    "state": getattr(gate.state, "value", str(gate.state)),
                    "connection_id": gate.connection_id,
                },
                continuity_id=gate.continuity_id or "continuity-000",
            )
        raise PublicIntegrationBlocked(error or "S2 pre-arm ended without a valid cutoff decision")
    decision = gate.freeze_decision()
    writer.append_lifecycle(
        "S2_ATM_CUTOFF_DECISION",
        details=decision.lifecycle_details(),
        continuity_id=decision.source_continuity_id,
        connection_id=decision.source_connection_id,
    )
    return decision


async def receive_public_s2_market_phase_stream(
    writer: CaptureSessionWriter,
    runtime: S2PhaseCaptureRuntime,
    *,
    stop_event: Event | None = None,
    clock_utc: Callable[[], datetime] | None = None,
    clock_monotonic: Callable[[], float] | None = None,
) -> S2MarketPhaseResult:
    """Run one finite subscribed session through cutoff, stress, seal, and handoff."""
    profile = runtime.profile
    gate = runtime.prearm_gate
    channels = profile.subscription_channels
    writer_utc_clock = getattr(writer, "utc_clock", None)
    writer_monotonic_clock = getattr(writer, "monotonic_clock", None)
    resolved_utc_clock = clock_utc or writer_utc_clock or (lambda: datetime.now(UTC))
    resolved_monotonic_clock = clock_monotonic or writer_monotonic_clock or time.monotonic
    if (
        writer.product_scope != DERIVATIVE_PRODUCT_SCOPE
        or writer.manifest_schema_version != MANIFEST_SCHEMA_VERSION_V2
        or writer.normalizer_version != NORMALIZER_VERSION_V2
        or writer.source_channels != channels
        or writer.s2_cap_ledger is not runtime.cap_ledger
        or (writer_utc_clock is not None and resolved_utc_clock != writer_utc_clock)
        or (
            writer_monotonic_clock is not None
            and resolved_monotonic_clock != writer_monotonic_clock
        )
        or getattr(writer, "data_admission_deadline_monotonic", None) is not None
        or writer.max_records != MAX_RAW_RECORDS
        or writer.max_session_bytes != MAX_RAW_SESSION_BYTES
        or writer.terminal_record_reserve != S2_TERMINAL_RECORD_RESERVE
        or writer.terminal_byte_reserve != S2_TERMINAL_BYTE_RESERVE
        or writer.manifest_cap_bytes != MAX_MANIFEST_AND_RECEIPT_BYTES // 2
        or len(channels) > 64
        or len(gate.required_instrument_ids) > MAX_TOTAL_INSTRUMENTS
        or "public/subscribe" not in writer.source_methods
    ):
        raise ValueError("S2 phase writer is not configured for the exact frozen profile caps")
    if runtime.cap_ledger.usage("channel_count") or runtime.cap_ledger.usage("instrument_count"):
        raise ValueError("S2 phase channel and instrument caps may only be admitted once")
    runtime.cap_ledger.admit("channel_count", len(channels))
    runtime.cap_ledger.admit("instrument_count", len(gate.required_instrument_ids))
    writer.set_instrument_ids(gate.required_instrument_ids)
    error: str | None = None
    try:
        confirmed, received, error = await _receive_public_stream(
            writer,
            channels=channels,
            option_ids=gate.option_ids,
            include_perpetual=False,
            deadline=runtime.stress_end_monotonic_deadline,
            future_ids=(gate.future_id,),
            stop_event=stop_event,
            s2_prearm_gate=gate,
            s2_phase_runtime=runtime,
            clock_utc=resolved_utc_clock,
            clock_monotonic=resolved_monotonic_clock,
        )
        if error is not None:
            runtime.fail(error[:256])
        elif not confirmed or not received:
            runtime.fail("S2_PHASE_STREAM_INCOMPLETE")
    except Exception as exc:
        runtime.fail(f"S2_PHASE_RECEIVER_FAILED:{type(exc).__name__}:{str(exc)[:192]}")
    monotonic_now = resolved_monotonic_clock
    utc_now = resolved_utc_clock
    if runtime.phase is not S2CapturePhase.FAILED:
        runtime.begin_finalization(now_monotonic=monotonic_now())
    return finalize_s2_market_session(
        writer=writer,
        runtime=runtime,
        ended_at_utc=utc_now(),
    )


async def capture_public_session(
    *,
    output_root: Path,
    duration_seconds: int,
) -> CaptureOutcome:
    if isinstance(duration_seconds, bool) or not isinstance(duration_seconds, int):
        raise ValueError("duration_seconds must be an integer")
    if not 1 <= duration_seconds <= MAX_CAPTURE_SECONDS:
        raise ValueError(f"duration_seconds must be between 1 and {MAX_CAPTURE_SECONDS}")
    start_monotonic = time.monotonic()
    deadline = start_monotonic + duration_seconds
    session_id = _session_id()
    continuity_id = "continuity-000"
    source_methods = (
        "public/get_instruments",
        "public/get_index_price",
        "public/get_instrument",
        "public/subscribe",
        "public/test",
    )
    writer = CaptureSessionWriter(
        output_root,
        session_id=session_id,
        capture_config_hash=_config_hash(duration_seconds),
        capture_software_commit=_commit_id(),
        source_methods=source_methods,
    )
    result_status = "PASS"
    error_text: str | None = None
    try:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise CaptureDeadlineReached("capture deadline elapsed before public discovery")
        _, index_response = _http_call(
            writer,
            method="public/get_index_price",
            params={"index_name": "btc_usdc"},
            timeout=min(8.0, remaining),
            continuity_id=continuity_id,
        )
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise CaptureDeadlineReached("capture deadline elapsed during public discovery")
        _, options_response = _http_call(
            writer,
            method="public/get_instruments",
            params={"currency": "USDC", "kind": "option", "expired": False},
            timeout=min(8.0, remaining),
            continuity_id=continuity_id,
        )
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise CaptureDeadlineReached("capture deadline elapsed during public discovery")
        selected_options = _select_option_ids(
            _instrument_result(options_response),
            _instrument_result(index_response),
            now=datetime.now(UTC),
        )
        perpetual_available = False
        try:
            perpetual_timeout = min(5.0, deadline - time.monotonic())
            if perpetual_timeout <= 0:
                raise CaptureDeadlineReached("capture deadline elapsed before perpetual discovery")
            _, perpetual_response = _http_call(
                writer,
                method="public/get_instrument",
                params={"instrument_name": "BTC_USDC-PERPETUAL"},
                timeout=perpetual_timeout,
                continuity_id=continuity_id,
            )
            perpetual = _instrument_result(perpetual_response)
            perpetual_available = (
                isinstance(perpetual, dict)
                and perpetual.get("instrument_name") == "BTC_USDC-PERPETUAL"
                and perpetual.get("base_currency") == "BTC"
                and perpetual.get("quote_currency") == "USDC"
                and perpetual.get("settlement_currency") == "USDC"
            )
        except PublicIntegrationBlocked as exc:
            writer.append_lifecycle(
                "PERPETUAL_DISCOVERY_UNAVAILABLE",
                details={"reason": str(exc)},
                continuity_id=continuity_id,
            )
        channels = build_public_channels(selected_options, include_perpetual=perpetual_available)
        validate_public_channels(channels, selected_options, include_perpetual=perpetual_available)
        writer.set_instrument_ids(
            selected_options + (("BTC_USDC-PERPETUAL",) if perpetual_available else ())
        )
        writer.set_source_channels(channels)
        confirmed, got_data, ws_error = await _receive_public_stream(
            writer,
            channels=channels,
            option_ids=selected_options,
            include_perpetual=perpetual_available,
            deadline=deadline,
            persist_frame_envelopes=True,
        )
        if not _public_stream_result_is_complete(confirmed, got_data, ws_error):
            result_status = "PUBLIC_INTEGRATION_BLOCKED_EXTERNAL"
            error_text = (
                ws_error or "no subscription confirmation or market-data notification was observed"
            )
            writer.append_lifecycle(
                "PUBLIC_INTEGRATION_BLOCKED_EXTERNAL",
                details={"reason": error_text, "endpoint_class": "PRODUCTION_PUBLIC_READ_ONLY"},
                continuity_id="continuity-000",
            )
    except (PublicIntegrationBlocked, CaptureDeadlineReached, OSError, TimeoutError) as exc:
        result_status = "PUBLIC_INTEGRATION_BLOCKED_EXTERNAL"
        error_text = f"{type(exc).__name__}: {exc}"
        writer.append_lifecycle(
            "PUBLIC_INTEGRATION_BLOCKED_EXTERNAL",
            details={"reason": error_text, "endpoint_class": "PRODUCTION_PUBLIC_READ_ONLY"},
            continuity_id=continuity_id,
        )
    except Exception as exc:
        writer.append_lifecycle(
            "CAPTURE_ERROR",
            details={"exception_type": type(exc).__name__, "reason": str(exc)},
            continuity_id=continuity_id,
        )
        raise
    ended_at = writer.stop(continuity_id=continuity_id)
    writer.seal(ended_at_utc=ended_at)
    try:
        normalized = normalize_session(
            writer.directory,
            require_websocket_frame_envelopes=True,
        )
    except NormalizationError as exc:
        normalized = ()
        result_status = "PUBLIC_INTEGRATION_BLOCKED_EXTERNAL"
        error_text = f"public response could not be normalized: {exc}"
    if result_status == "PASS" and (
        not normalized
        or not any(item.payload.record_type == "option_book" for item in normalized)
        or not any(item.payload.record_type == "option_ticker" for item in normalized)
        or not any(item.payload.record_type == "index_price" for item in normalized)
        or (
            perpetual_available
            and not any(
                item.payload.record_type in {"future_perp_state", "funding"} for item in normalized
            )
        )
    ):
        result_status = "PUBLIC_INTEGRATION_BLOCKED_EXTERNAL"
        error_text = "capture missed one or more required bounded public-data classes"
    elapsed = time.monotonic() - start_monotonic
    return CaptureOutcome(
        status=result_status,
        session_directory=writer.directory,
        session_id=session_id,
        manifest_sha256=load_session_manifest(writer.directory).manifest_sha256,
        normalized_record_count=len(normalized),
        error=error_text,
        elapsed_seconds=elapsed,
    )


def capture_public_session_sync(*, output_root: Path, duration_seconds: int) -> CaptureOutcome:
    return asyncio.run(
        capture_public_session(output_root=output_root, duration_seconds=duration_seconds)
    )
