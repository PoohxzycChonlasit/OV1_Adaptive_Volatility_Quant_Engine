from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import math
import os
import re
import shutil
import sqlite3
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, is_dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path
from threading import Event
from typing import Any, NoReturn, Protocol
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
    ETH_OPTION_PRODUCT_SCOPE,
    ETH_RAW_PIPELINE_VERSION,
    MANIFEST_SCHEMA_VERSION_V2,
    NORMALIZER_VERSION_V2,
    OPTION_PRODUCT_SCOPE,
    PUBLIC_DERIBIT_METHOD_ALLOWLIST,
    CaptureIntegrityError,
    RawCaptureRecord,
    canonical_json,
    channel_matches_product_scope,
    is_allowlisted_eth_future_id,
    is_allowlisted_eth_option_id,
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
    open_raw_capture_artifact,
)

PRODUCTION_HTTP_URL = "https://www.deribit.com/api/v2"
PRODUCTION_WS_URL = "wss://www.deribit.com/ws/api/v2"
MAX_CAPTURE_SECONDS = 120
PREFERRED_CAPTURE_SECONDS = 30
MAX_OPTION_INSTRUMENTS = 2
OPTION_DEPTH = 10
MAX_HTTP_RESPONSE_BYTES = 16 * 1024 * 1024
MAX_WS_MESSAGE_BYTES = 4 * 1024 * 1024
MAX_WS_FRAME_EVIDENCE_PREFIX_BYTES = MAX_WS_MESSAGE_BYTES
ETH_RECORDER_WEBSOCKET_RECEIVE_QUEUE_BOUND = 32
ETH_RECORDER_WEBSOCKET_PROTOCOL_QUEUE_HIGH_WATER = 8
# Preserve the existing 32-frame budget: 23 application slots, one producer
# frame awaiting a slot, and the protocol reader's 8-frame high-water mark.
ETH_RECORDER_WEBSOCKET_APPLICATION_QUEUE_CAPACITY = 23
ETH_RECORDER_PRECOMMIT_MAX_DURATION_SECONDS = 150 * 60
ETH_RECORDER_PRECOMMIT_MAX_INBOUND_FRAMES = 64_000
ETH_RECORDER_PRECOMMIT_MAX_WEBSOCKET_ATTEMPTS = 1
MAX_CONSECUTIVE_WS_FAILURES = 8
WS_RECONNECT_INITIAL_BACKOFF_SECONDS = 1.0
WS_RECONNECT_MAX_BACKOFF_SECONDS = 30.0
WS_RECONNECT_STABLE_RESET_SECONDS = 60.0
ETH_RECORDER_MAX_DURATION_SECONDS = 4 * 60 * 60
ETH_RECORDER_MAX_RECONNECTS = 2
ETH_RECORDER_MAX_PUBLIC_REQUESTS = 8
ETH_RECORDER_RAW_ARCHIVE_BYTES = 256 * 1024 * 1024
ETH_RECORDER_PROCESS_RSS_BYTES = 512 * 1024 * 1024
ETH_RECORDER_TERMINAL_BYTE_RESERVE = 8 * 1024 * 1024
ETH_RECORDER_TERMINAL_RECORD_RESERVE = 2_048
ETH_RECORDER_REDUCER_ROTATE_MESSAGES = 450
ETH_RECORDER_REDUCER_ROTATE_BYTES = 3 * 1024 * 1024
ETH_RECORDER_REDUCER_ROTATE_SECONDS = 90.0
ETH_RECORDER_FINALIZATION_RESERVE_SECONDS = 300.0
ETH_RECORDER_SELECTION_RULE = (
    "EARLIEST_ELIGIBLE_EXPIRY_THEN_CALL_PUT_STRIKE_NEAREST_ETH_USDC_INDEX;"
    "LOWER_STRIKE_TIEBREAK;NO_PREMIUM_OR_OUTCOME_SELECTION;EXPIRY_AT_LEAST_CAPTURE_PLUS_65M"
)
PRECOMMIT_PUBLIC_SOURCE_VALIDATION_T0_BY_MISSION = {
    "OV1_ETH_USDC_PRECOMMIT_SELECTOR_PUBLIC_SOURCE_VALIDATION_001": datetime(
        2026, 11, 11, 20, 0, tzinfo=UTC
    ),
    "OV1_ETH_USDC_PRECOMMIT_SELECTOR_PUBLIC_SOURCE_VALIDATION_002": datetime(
        2026, 11, 12, 8, 0, tzinfo=UTC
    ),
}
PRECOMMIT_FULL_HORIZON_T0_BY_MISSION = {
    "OV1_ETH_USDC_PRECOMMIT_SELECTOR_FULL_HORIZON_OBSERVATION_001": datetime(
        2026, 11, 14, 8, 0, tzinfo=UTC
    ),
}
# The Dec 2 contract binds its exact whole-hour T0 in a separate one-shot
# owner authorization. This profile pins the observation date and safety caps;
# it never supplies or shifts the authorized T0.
PRECOMMIT_DEC02_ADMISSION_MISSION_ID = (
    "OV1_ETH_USDC_PRECOMMIT_SELECTOR_DEC02_FULL_HORIZON_OBSERVATION_001"
)
PRECOMMIT_FULL_HORIZON_DATE_BY_MISSION = {
    PRECOMMIT_DEC02_ADMISSION_MISSION_ID: "2026-12-02",
}
PUBLIC_CAPTURE_METHODS = PUBLIC_DERIBIT_METHOD_ALLOWLIST


class PublicIntegrationBlocked(RuntimeError):
    pass


class CaptureDeadlineReached(TimeoutError):
    pass


def _block_s2_capture_without_trusted_authority() -> NoReturn:
    """Keep S2 network capture disabled until a trusted owner grant is verifiable."""
    raise PermissionError(
        "S2 network capture is disabled because no trusted owner authorization verifier exists"
    )


def _require_authorized_precommit_source_validation_schedule(
    mission_id: str, schedule: Any
) -> None:
    expected_t0 = PRECOMMIT_PUBLIC_SOURCE_VALIDATION_T0_BY_MISSION.get(mission_id)
    if expected_t0 is None or schedule.t0_utc != expected_t0:
        raise ValueError(
            "production source validation requires the authorized mission identity and frozen T0"
        )


def _require_authorized_full_horizon_precommit_schedule(
    mission_id: str, schedule: Any
) -> None:
    """Bind production full-horizon opt-in to its single frozen mission/T0.

    The repository mission workflow validates the owner grant and its hash;
    this runtime allowlist independently prevents use of the opt-in path under
    another mission identity or a shifted schedule.
    """
    expected_t0 = PRECOMMIT_FULL_HORIZON_T0_BY_MISSION.get(mission_id)
    if expected_t0 is None or schedule.t0_utc != expected_t0:
        raise ValueError(
            "production full-horizon precommit requires the authorized "
            "mission identity and frozen T0"
        )


def _require_authorized_dec02_precommit_schedule(
    mission_id: str, schedule: Any
) -> None:
    """Bind Dec 2 to a separate authorization-supplied whole-hour T0."""
    expected_date = PRECOMMIT_FULL_HORIZON_DATE_BY_MISSION.get(mission_id)
    t0 = getattr(schedule, "t0_utc", None)
    if (
        expected_date is None
        or type(t0) is not datetime
        or t0.date().isoformat() != expected_date
        or t0.minute != 0
        or t0.second != 0
        or t0.microsecond != 0
    ):
        raise ValueError(
            "Dec 2 precommit requires its mission identity and a separately "
            "authorized UTC whole-hour T0 on 2026-12-02"
        )


def _validate_precommit_recorder_mode(
    mission_id: str,
    schedule: Any | None,
    *,
    source_validation_only: bool,
    fixture_transport_mode: bool,
) -> None:
    """Keep ordinary/source-validation modes intact and bind production opt-in."""
    if schedule is None:
        if mission_id in PRECOMMIT_FULL_HORIZON_DATE_BY_MISSION:
            raise ValueError("Dec 2 precommit profile requires a separately authorized frozen schedule")
        return
    from ov1.market.deribit.eth_usdc_precommit import PrecommitSchedule

    if type(schedule) is not PrecommitSchedule:
        raise ValueError("precommit research-readiness mode requires a frozen PrecommitSchedule")
    if fixture_transport_mode:
        return
    if source_validation_only:
        _require_authorized_precommit_source_validation_schedule(mission_id, schedule)
    elif mission_id in PRECOMMIT_FULL_HORIZON_DATE_BY_MISSION:
        _require_authorized_dec02_precommit_schedule(mission_id, schedule)
    else:
        _require_authorized_full_horizon_precommit_schedule(mission_id, schedule)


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
class EthUsdcRecorderOutcome:
    status: str
    session_directory: Path
    session_id: str
    manifest_sha256: str | None
    elapsed_seconds: float
    public_request_attempts: int
    websocket_connections: int
    reconnect_attempts: int
    raw_archive_bytes: int
    stop_reason: str
    error: str | None
    selected_instruments: tuple[str, ...]


@dataclass(frozen=True)
class _ReceivedWebSocketFrame:
    raw_frame: Any
    received_monotonic_ns: int
    received_monotonic_seconds: float
    received_at_utc: datetime


def _queued_websocket_frame_count(websocket: Any) -> int | None:
    receive_messages = getattr(websocket, "recv_messages", None)
    frames = getattr(receive_messages, "frames", None)
    qsize = getattr(frames, "qsize", None)
    if callable(qsize):
        try:
            count = qsize()
        except Exception:
            return None
        return count if type(count) is int and count >= 0 else None
    if frames is not None:
        try:
            count = len(frames)
        except Exception:
            return None
        return count if type(count) is int and count >= 0 else None
    return None


async def _run_blocking_capture_io(
    function: Callable[..., Any], /, *args: Any, **kwargs: Any
) -> Any:
    """Keep blocking capture I/O off the event loop and join it on cancellation."""
    operation = asyncio.create_task(asyncio.to_thread(function, *args, **kwargs))
    try:
        return await asyncio.shield(operation)
    except asyncio.CancelledError:
        await asyncio.gather(operation, return_exceptions=True)
        raise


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
    product_scope: str = OPTION_PRODUCT_SCOPE,
) -> str:
    require_capture_method(method)
    validate_capture_request_params(
        method, params, allowed_channels, product_scope=product_scope
    )
    return canonical_json({"jsonrpc": "2.0", "id": request_id, "method": method, "params": params})


def build_public_channels(
    option_ids: tuple[str, ...], *, include_perpetual: bool
) -> tuple[str, ...]:
    if not 1 <= len(option_ids) <= MAX_OPTION_INSTRUMENTS:
        raise ValueError("collector accepts one or two BTC Linear USDC option instruments")
    if len(set(option_ids)) != len(option_ids):
        raise ValueError("option instrument IDs must be unique")
    if any(
        not item.startswith("BTC_USDC-")
        or not is_allowlisted_instrument_id(item)
        or item == "BTC_USDC-PERPETUAL"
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


def select_eth_usdc_recorder_pair(
    option_rows: Any,
    index_result: Any,
    *,
    now_utc: datetime,
    duration_seconds: int,
) -> tuple[Any, Any]:
    """Select one fixed Call/Put pair without using premium, liquidity, or outcomes."""
    from ov1.market.deribit.eth_usdc_options import EthUsdcInstrument, parse_index_price

    if (
        type(now_utc) is not datetime
        or now_utc.tzinfo is None
        or now_utc.utcoffset() != timedelta(0)
        or type(duration_seconds) is not int
        or not 1 <= duration_seconds <= ETH_RECORDER_MAX_DURATION_SECONDS
        or type(option_rows) is not list
    ):
        raise ValueError("ETH recorder selection inputs are not within the bounded contract")
    index_price = parse_index_price(index_result)
    expiry_floor = now_utc + timedelta(seconds=duration_seconds + 65 * 60)
    by_expiry_strike: dict[tuple[datetime, Decimal], dict[str, EthUsdcInstrument]] = {}
    ambiguous_groups: set[tuple[datetime, Decimal]] = set()
    for row in option_rows:
        if (
            type(row) is not dict
            or row.get("kind") != "option"
            or row.get("base_currency") != "ETH"
            or row.get("quote_currency") != "USDC"
            or row.get("settlement_currency") != "USDC"
        ):
            continue
        try:
            instrument = EthUsdcInstrument.from_api(row)
        except (TypeError, ValueError, ArithmeticError):
            continue
        if instrument.expiry_utc < expiry_floor:
            continue
        pair_key = (instrument.expiry_utc, instrument.strike_usdc_per_eth)
        if pair_key in ambiguous_groups:
            continue
        sides = by_expiry_strike.setdefault(pair_key, {})
        prior = sides.get(instrument.option_type)
        if prior is not None and prior != instrument:
            # Ambiguous duplicate metadata makes this Call/Put group ineligible.
            sides.pop("call", None)
            sides.pop("put", None)
            ambiguous_groups.add(pair_key)
            continue
        sides[instrument.option_type] = instrument

    candidates: list[tuple[datetime, Decimal, Decimal, str, str, EthUsdcInstrument, EthUsdcInstrument]] = []
    for (expiry, strike), sides in by_expiry_strike.items():
        call = sides.get("call")
        put = sides.get("put")
        if call is None or put is None:
            continue
        if (
            call.contract_size_eth_per_contract != put.contract_size_eth_per_contract
            or call.minimum_quantity_eth != put.minimum_quantity_eth
            or call.quantity_increment_eth != put.quantity_increment_eth
            or call.tick_size_usdc_per_eth != put.tick_size_usdc_per_eth
            or call.tick_steps != put.tick_steps
        ):
            continue
        candidates.append(
            (
                expiry,
                abs(strike - index_price),
                strike,
                call.instrument_name,
                put.instrument_name,
                call,
                put,
            )
        )
    if not candidates:
        raise PublicIntegrationBlocked(
            "no active same-expiry ETH_USDC Call/Put pair meets the fixed horizon and unit rules"
        )
    selected = min(candidates, key=lambda item: item[:5])
    return selected[5], selected[6]


def select_eth_usdc_matching_expiry_future(
    future_rows: Any, *, expiry_utc: datetime
) -> dict[str, Any] | None:
    """Return only a metadata row for the exact selected expiry; never substitute."""
    if type(future_rows) is not list:
        raise ValueError("matching-expiry future catalog must be an array")
    epoch = datetime(1970, 1, 1, tzinfo=UTC)
    delta = expiry_utc - epoch
    expiry_ms = delta.days * 86_400_000 + delta.seconds * 1_000 + delta.microseconds // 1_000
    eligible = [
        row
        for row in future_rows
        if type(row) is dict
        and row.get("kind") == "future"
        and row.get("instrument_type") == "linear"
        and row.get("base_currency") == "ETH"
        and row.get("quote_currency") == "USDC"
        and row.get("settlement_currency") == "USDC"
        and row.get("price_index") == "eth_usdc"
        and row.get("state") == "open"
        and row.get("is_active") is True
        and row.get("expiration_timestamp") == expiry_ms
        and type(row.get("instrument_name")) is str
        and is_allowlisted_eth_future_id(row["instrument_name"])
    ]
    if not eligible:
        return None
    return min(eligible, key=lambda item: item["instrument_name"])


def build_eth_usdc_recorder_channels(
    call_instrument_name: str,
    put_instrument_name: str,
    matching_future_name: str | None,
) -> tuple[str, ...]:
    if (
        not is_allowlisted_eth_option_id(call_instrument_name)
        or not is_allowlisted_eth_option_id(put_instrument_name)
        or call_instrument_name == put_instrument_name
        or (matching_future_name is not None and not is_allowlisted_eth_future_id(matching_future_name))
    ):
        raise ValueError("recorder channel instruments do not match the ETH_USDC selection")
    channels = {
        "deribit_price_index.eth_usdc",
        f"book.{call_instrument_name}.100ms",
        f"book.{put_instrument_name}.100ms",
        f"ticker.{call_instrument_name}.100ms",
        f"ticker.{put_instrument_name}.100ms",
    }
    if matching_future_name is not None:
        channels.add(f"ticker.{matching_future_name}.100ms")
    result = tuple(sorted(channels))
    if not all(
        is_allowlisted_public_channel(channel)
        and channel_matches_product_scope(channel, ETH_OPTION_PRODUCT_SCOPE)
        for channel in result
    ):
        raise ValueError("recorder channels are outside the frozen ETH_USDC public allowlist")
    return result


def _eth_recorder_json_default(value: object) -> object:
    if isinstance(value, Decimal):
        if not value.is_finite():
            raise TypeError("nonfinite Decimal cannot be written to recorder evidence")
        return str(value)
    if isinstance(value, datetime):
        if value.tzinfo is None or value.utcoffset() != UTC.utcoffset(value):
            raise TypeError("recorder evidence timestamps must be UTC")
        return value.astimezone(UTC).isoformat(timespec="microseconds").replace("+00:00", "Z")
    if isinstance(value, Path):
        return str(value)
    if is_dataclass(value):
        fields = getattr(value, "__dataclass_fields__", {})
        return {
            name: getattr(value, name)
            for name in fields
            if name != "raw_response_bytes"
        }
    raise TypeError(f"unsupported recorder evidence value {type(value).__name__}")


def _write_eth_recorder_json(path: Path, payload: object) -> None:
    data = json.dumps(
        payload,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
        default=_eth_recorder_json_default,
    ).encode("utf-8")
    with path.open("xb") as stream:
        stream.write(data + b"\n")
        stream.flush()
        os.fsync(stream.fileno())


def _append_eth_recorder_jsonl(path: Path, payload: object) -> None:
    data = json.dumps(
        payload,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
        default=_eth_recorder_json_default,
    ).encode("utf-8")
    with path.open("ab") as stream:
        stream.write(data + b"\n")
        stream.flush()
        os.fsync(stream.fileno())


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while block := stream.read(1024 * 1024):
            digest.update(block)
    return digest.hexdigest()


def _write_eth_recorder_bytes(path: Path, payload: bytes) -> str:
    if type(payload) is not bytes:
        raise TypeError("raw HTTP evidence must be bytes")
    with path.open("xb") as stream:
        stream.write(payload)
        stream.flush()
        os.fsync(stream.fileno())
    return hashlib.sha256(payload).hexdigest()


def _utc_from_record(value: str) -> datetime:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None or parsed.utcoffset() != timedelta(0):
        raise ValueError("recorded public API timestamp is not UTC")
    return parsed.astimezone(UTC)


def _eth_recorder_rpc_call(
    writer: CaptureSessionWriter,
    client: Any,
    *,
    method: str,
    params: dict[str, object],
    continuity_id: str,
    requests_path: Path,
    deadline_monotonic: float,
    authorization_expires_at_utc: datetime,
) -> tuple[Any, Any]:
    from ov1.market.deribit.eth_usdc_options import (
        PublicDataAuthorizationExpired,
    )

    if (
        time.monotonic() >= deadline_monotonic
        or datetime.now(UTC) >= authorization_expires_at_utc
    ):
        raise PublicDataAuthorizationExpired(
            "bounded mission time or owner authorization expired before public request"
        )
    request_id = client.prior_request_count + len(client.requests) + 1
    request_text = canonical_json(
        {"jsonrpc": "2.0", "id": request_id, "method": method, "params": params}
    )
    request_started_monotonic_ns = time.perf_counter_ns()
    prior_evidence_count = len(client.requests)
    request_recorded = False

    def record_request_attempt(sequence: int, request_url: str, requested_at_utc: str) -> None:
        nonlocal request_recorded
        if sequence != request_id or request_url != f"https://www.deribit.com/api/v2/{method}":
            raise PublicIntegrationBlocked("public RPC attempt identity differs from its frozen request")
        writer.append_outbound_request(
            method=method,
            raw_request_text=request_text,
            transport="https",
            continuity_id=continuity_id,
            connection_id="https-public",
            occurred_at_utc=_utc_from_record(requested_at_utc),
        )
        request_recorded = True

    try:
        response = client.post(method, params, on_request_attempt=record_request_attempt)
    except Exception as exc:
        request_completed_monotonic_ns = time.perf_counter_ns()
        evidence = (
            client.requests[-1]
            if len(client.requests) > prior_evidence_count
            else None
        )
        if not request_recorded:
            writer.append_lifecycle(
                "PUBLIC_REQUEST_ATTEMPTED_NO_RECEIPT",
                details={"request_attempt": request_id, "method": method},
            )
        response_file: str | None = None
        raw_failure = getattr(evidence, "raw_response_bytes", None)
        if type(raw_failure) is bytes and raw_failure:
            response_file = f"http-response-{request_id:02d}.raw"
            raw_failure_sha256 = _write_eth_recorder_bytes(
                writer.directory / response_file, raw_failure
            )
        else:
            raw_failure_sha256 = None
        _append_eth_recorder_jsonl(
            requests_path,
            {
                "request_attempt": request_id,
                "method": method,
                "params": params,
                "request_started_monotonic_ns": request_started_monotonic_ns,
                "request_completed_monotonic_ns": request_completed_monotonic_ns,
                "elapsed_monotonic_ns": request_completed_monotonic_ns
                - request_started_monotonic_ns,
                "failure": f"{type(exc).__name__}: {str(exc)[:256]}",
                "provider_evidence": evidence,
                "raw_response_file": response_file,
                "raw_response_sha256": raw_failure_sha256,
                "retry_count": 0,
                "redirect_followed": False,
            },
        )
        writer.append_lifecycle(
            "PUBLIC_REQUEST_FAILED",
            details={
                "request_attempt": request_id,
                "method": method,
                "failure_class": type(exc).__name__,
                "retry_count": 0,
            },
            continuity_id=continuity_id,
            connection_id="https-public",
        )
        raise
    request_completed_monotonic_ns = time.perf_counter_ns()
    evidence = response.request
    if evidence.sequence != request_id or evidence.method != method:
        raise PublicIntegrationBlocked("public RPC request receipt differs from the sent request")
    if evidence.redirect_followed or evidence.retry_count != 0:
        raise PublicIntegrationBlocked("public RPC adapter followed a redirect or retry")
    writer.append_outbound_request(
        method=method,
        raw_request_text=request_text,
        transport="https",
        continuity_id=continuity_id,
        connection_id="https-public",
        occurred_at_utc=_utc_from_record(evidence.requested_at_utc),
    )
    raw_body = response.raw_body
    if type(raw_body) is not bytes or hashlib.sha256(raw_body).hexdigest() != evidence.body_sha256:
        raise PublicIntegrationBlocked("public RPC raw response bytes are missing or hash-mismatched")
    try:
        raw_text = raw_body.decode("utf-8", errors="strict")
    except UnicodeError as exc:
        raise PublicIntegrationBlocked("public RPC response was not strict UTF-8") from exc
    response_file = f"http-response-{request_id:02d}.raw"
    response_file_sha256 = _write_eth_recorder_bytes(
        writer.directory / response_file, raw_body
    )
    if response_file_sha256 != evidence.body_sha256:
        raise PublicIntegrationBlocked("archived HTTP response bytes differ from the provider digest")
    response_record = writer.append_market_message(
        raw_payload_text=raw_text,
        channel_or_method=method,
        transport="https",
        received_time=_utc_from_record(evidence.received_at_utc),
        continuity_id=continuity_id,
        connection_id="https-public",
        received_monotonic_seconds=request_completed_monotonic_ns / 1_000_000_000,
    )
    _append_eth_recorder_jsonl(
        requests_path,
        {
            "request_attempt": request_id,
            "method": method,
            "params": params,
            "request_started_monotonic_ns": request_started_monotonic_ns,
            "request_completed_monotonic_ns": request_completed_monotonic_ns,
            "elapsed_monotonic_ns": request_completed_monotonic_ns
            - request_started_monotonic_ns,
            "provider_evidence": evidence,
            "raw_response_sha256": evidence.body_sha256,
            "raw_response_file": response_file,
            "raw_record_sequence": response_record.record_sequence,
            "retry_count": 0,
            "redirect_followed": False,
        },
    )
    return response.result, evidence


def _eth_recorder_depth_at_quantity(
    book: Any, quantity_eth: Decimal
) -> dict[str, object] | None:
    if book is None or not quantity_eth.is_finite() or quantity_eth <= 0:
        return None
    sides: dict[str, object] = {}
    for name, levels in (("bid", book.bids), ("ask", book.asks)):
        remaining = quantity_eth
        quote_value = Decimal(0)
        displayed = Decimal(0)
        for level in levels:
            take = min(remaining, level.amount_eth)
            quote_value += take * level.price_usdc_per_eth
            displayed += take
            remaining -= take
            if remaining == 0:
                break
        sides[name] = {
            "displayed_quantity_eth": str(displayed),
            "requested_quantity_eth": str(quantity_eth),
            "sufficient_displayed_depth": remaining == 0,
            "notional_usdc_for_requested_quantity": (
                str(quote_value) if remaining == 0 else None
            ),
            "top_price_usdc_per_eth": (
                str(levels[0].price_usdc_per_eth) if levels else None
            ),
            "level_count": len(levels),
        }
    return {
        "instrument_name": book.instrument_name,
        "venue_timestamp_ms": book.timestamp_ms,
        "change_id": book.change_id,
        "bid": sides["bid"],
        "ask": sides["ask"],
    }


def _eth_recorder_nonoverlapping_hour_windows(receive_span_seconds: float) -> int:
    if not math.isfinite(receive_span_seconds) or receive_span_seconds <= 0:
        return 0
    return math.floor(receive_span_seconds / 3_600)


def _sqlite_integrity_snapshot(source_path: Path, snapshot_path: Path) -> str:
    if not source_path.is_file():
        raise FileNotFoundError("expected local runtime database is missing")
    source = sqlite3.connect(source_path)
    target = sqlite3.connect(snapshot_path)
    try:
        source.backup(target)
        result = target.execute("PRAGMA integrity_check").fetchone()
        if result is None or result[0] != "ok":
            raise sqlite3.DatabaseError("SQLite snapshot integrity check failed")
        target.commit()
        return str(result[0])
    finally:
        target.close()
        source.close()


def _eth_recorder_stream_diagnostics(
    directory: Path,
    *,
    capture_manifest: Any,
    call_instrument: Any | None,
    put_instrument: Any | None,
    final_books: dict[str, Any],
) -> dict[str, Any]:
    from ov1.market.data import RawCaptureRecord

    channel_counts: dict[str, int] = {}
    instrument_counts: dict[str, int] = {}
    per_channel_bounds: dict[str, dict[str, str]] = {}
    quote_spread: dict[str, dict[str, float | int]] = {}
    iv_counts: dict[str, int] = {}
    greek_counts: dict[str, int] = {}
    index_count = 0
    index_return_count = 0
    realized_variance = 0.0
    previous_index: float | None = None
    previous_index_continuity_id: str | None = None
    connection_bounds: dict[str, list[datetime]] = {}
    market_count = 0

    def update_quote_stats(instrument_id: str, data: dict[str, Any]) -> None:
        bid = data.get("best_bid_price")
        ask = data.get("best_ask_price")
        if bid is None or ask is None:
            return
        try:
            bid_value = Decimal(str(bid))
            ask_value = Decimal(str(ask))
        except (InvalidOperation, ValueError):
            return
        if not bid_value.is_finite() or not ask_value.is_finite() or bid_value <= 0 or ask_value <= bid_value:
            return
        spread_bps = float((ask_value - bid_value) / ((ask_value + bid_value) / 2) * Decimal(10_000))
        stats = quote_spread.setdefault(
            instrument_id,
            {"count": 0, "sum_bps": 0.0, "min_bps": spread_bps, "max_bps": spread_bps},
        )
        stats["count"] = int(stats["count"]) + 1
        stats["sum_bps"] = float(stats["sum_bps"]) + spread_bps
        stats["min_bps"] = min(float(stats["min_bps"]), spread_bps)
        stats["max_bps"] = max(float(stats["max_bps"]), spread_bps)

    for artifact in capture_manifest.raw_artifacts:
        with open_raw_capture_artifact(directory / artifact.file_name) as stream:
            for line in stream:
                record = RawCaptureRecord.model_validate_json(line)
                if record.record_type != "market_data":
                    continue
                market_count += 1
                channel = record.channel_or_method
                channel_counts[channel] = channel_counts.get(channel, 0) + 1
                if record.instrument_id is not None:
                    instrument_counts[record.instrument_id] = (
                        instrument_counts.get(record.instrument_id, 0) + 1
                    )
                received = record.received_time
                if received is not None and record.connection_id is not None:
                    bounds = connection_bounds.setdefault(record.connection_id, [received, received])
                    bounds[0] = min(bounds[0], received)
                    bounds[1] = max(bounds[1], received)
                if received is not None:
                    bounds_key = channel
                    current = per_channel_bounds.get(bounds_key)
                    if current is None:
                        per_channel_bounds[bounds_key] = {
                            "first_received_at_utc": received.isoformat().replace("+00:00", "Z"),
                            "last_received_at_utc": received.isoformat().replace("+00:00", "Z"),
                        }
                    else:
                        current["last_received_at_utc"] = received.isoformat().replace("+00:00", "Z")
                if channel == "deribit_price_index.eth_usdc":
                    if record.continuity_id != previous_index_continuity_id:
                        previous_index = None
                        previous_index_continuity_id = record.continuity_id
                    try:
                        parsed = json.loads(record.raw_payload_text, parse_float=Decimal, parse_int=int)
                        data = parsed["params"]["data"]
                        value = float(data.get("index_price", data.get("price")))
                        if math.isfinite(value) and value > 0:
                            index_count += 1
                            if previous_index is not None and previous_index > 0:
                                delta = math.log(value / previous_index)
                                realized_variance += delta * delta
                                index_return_count += 1
                            previous_index = value
                    except (ValueError, TypeError, KeyError, json.JSONDecodeError, ZeroDivisionError):
                        pass
                elif channel.startswith("ticker.") and record.instrument_id is not None:
                    try:
                        parsed = json.loads(record.raw_payload_text, parse_float=Decimal, parse_int=int)
                        data = parsed["params"]["data"]
                    except (ValueError, TypeError, KeyError, json.JSONDecodeError):
                        continue
                    update_quote_stats(record.instrument_id, data)
                    if any(data.get(name) is not None for name in ("mark_iv", "bid_iv", "ask_iv", "implied_volatility")):
                        iv_counts[record.instrument_id] = iv_counts.get(record.instrument_id, 0) + 1
                    greeks = data.get("greeks")
                    if isinstance(greeks, dict) and all(
                        greeks.get(name) is not None for name in ("delta", "gamma", "vega", "theta")
                    ):
                        greek_counts[record.instrument_id] = greek_counts.get(record.instrument_id, 0) + 1

    connection_seconds = {
        connection_id: max(0.0, (bounds[1] - bounds[0]).total_seconds())
        for connection_id, bounds in connection_bounds.items()
    }
    longest_market_receive_span_seconds = max(connection_seconds.values(), default=0.0)
    potential_windows = _eth_recorder_nonoverlapping_hour_windows(
        longest_market_receive_span_seconds
    )
    call = _eth_recorder_depth_at_quantity(
        final_books.get(call_instrument.instrument_name) if call_instrument else None,
        call_instrument.minimum_quantity_eth if call_instrument else Decimal(0),
    )
    put = _eth_recorder_depth_at_quantity(
        final_books.get(put_instrument.instrument_name) if put_instrument else None,
        put_instrument.minimum_quantity_eth if put_instrument else Decimal(0),
    )
    pair_premium: str | None = None
    pair_premium_eligible = False
    if call and put:
        call_ask = call["ask"]
        put_ask = put["ask"]
        if (
            isinstance(call_ask, dict)
            and isinstance(put_ask, dict)
            and call_ask.get("sufficient_displayed_depth") is True
            and put_ask.get("sufficient_displayed_depth") is True
        ):
            pair_premium = str(
                Decimal(str(call_ask["notional_usdc_for_requested_quantity"]))
                + Decimal(str(put_ask["notional_usdc_for_requested_quantity"]))
            )
            pair_premium_eligible = True
    for stats in quote_spread.values():
        count = int(stats["count"])
        stats["mean_bps"] = float(stats["sum_bps"]) / count if count else 0.0
        stats.pop("sum_bps", None)
    return {
        "streaming_raw_verification": "NOT_RUN",
        "market_event_count": market_count,
        "event_counts_by_channel": dict(sorted(channel_counts.items())),
        "event_counts_by_instrument": dict(sorted(instrument_counts.items())),
        "channel_receive_bounds": dict(sorted(per_channel_bounds.items())),
        "connection_market_receive_span_seconds": dict(sorted(connection_seconds.items())),
        "sequence_gap_count_from_capture_manifest": capture_manifest.gap_count,
        "unknown_sequence_gap_count_from_capture_manifest": capture_manifest.unknown_gap_count,
        "reconnect_count_from_capture_manifest": capture_manifest.reconnect_count,
        "timestamp_semantics": {
            "venue_event_time": "Raw payload event timestamp where present; book timestamp is the exchange last-book-change timestamp.",
            "local_receive_time": "UTC wall clock recorded immediately after WebSocket recv returns.",
            "ingested_and_available_to_strategy_time": "Capture-writer persistence boundary timestamps; no strategy was enabled.",
            "absolute_clock_confidence": "UNKNOWN; this engineering dataset is not trading-actionable.",
        },
        "ticker_spread_bps": dict(sorted(quote_spread.items())),
        "iv_observation_count_by_instrument": dict(sorted(iv_counts.items())),
        "full_greek_observation_count_by_instrument": dict(sorted(greek_counts.items())),
        "index_observation_count": index_count,
        "index_return_count": index_return_count,
        "unannualized_realized_variance_sum_of_squared_log_returns": realized_variance,
        "latest_book_depth_at_minimum_quantity": {"call": call, "put": put},
        "conditional_pair_premium": {
            "minimum_quantity_units": "ETH",
            "gross_ask_premium_debit_usdc": pair_premium,
            "both_legs_have_displayed_minimum_ask_depth": pair_premium_eligible,
            "execution_classification": "OBSERVED_QUOTE_ONLY_NOT_A_FILL",
            "account_effective_fees": "UNKNOWN",
            "future_exit_costs": "UNKNOWN",
            "settlement_liability": "UNKNOWN",
            "net_max_loss": "UNKNOWN",
        },
        "potential_nonoverlapping_60_minute_windows_by_market_receive_span": potential_windows,
        "window_note": "A receive-span coverage upper bound only; not complete causal outcomes, not independent windows, and not S1 admission.",
    }


async def capture_public_eth_usdc_recorder_session(
    *,
    mission_id: str,
    authorization_mission_id: str,
    output_root: Path,
    duration_seconds: int,
    approved_at_utc: datetime,
    authorization_expires_at_utc: datetime,
    approval_reference: str | None = None,
    stop_event: Event | None = None,
    _rpc_client_factory: Callable[..., Any] | None = None,
    _websocket_connect: Callable[..., Any] | None = None,
    precommit_schedule: Any | None = None,
    source_validation_only: bool = False,
    _precommit_sleep: Callable[[float], Any] = asyncio.sleep,
) -> EthUsdcRecorderOutcome:
    """Run one finite read-only ETH_USDC Options data-recorder pilot."""
    from ov1.accounting.paper_ledger import PaperJournal
    from ov1.execution.paper import (
        CONTROLLED_SYNTHETIC_FIXTURE_LABEL,
        REAL_PUBLIC_MARKET_OBSERVATION_LABEL,
    )
    from ov1.market.deribit.eth_usdc_options import (
        BoundedDeribitPublicRpc,
        EthUsdcInstrument,
        PublicDataAuthorizationExpired,
        PublicResponseLimitExceeded,
        parse_index_price,
    )
    from ov1.market.deribit.eth_usdc_options_stream import (
        BookStreamCaps,
        EthUsdcBookStreamError,
        EthUsdcOrderBookStreamReducer,
    )
    from ov1.market.storage import verify_raw_session_stream
    from ov1.runtime.store import RuntimeEvent, RuntimeStore

    if (
        type(mission_id) is not str
        or re.fullmatch(r"[A-Z0-9][A-Z0-9_-]{2,127}", mission_id) is None
        or type(authorization_mission_id) is not str
        or authorization_mission_id != mission_id
        or type(duration_seconds) is not int
        or not 60 <= duration_seconds <= ETH_RECORDER_MAX_DURATION_SECONDS
        or type(approved_at_utc) is not datetime
        or approved_at_utc.tzinfo is None
        or approved_at_utc.utcoffset() != timedelta(0)
        or type(authorization_expires_at_utc) is not datetime
        or authorization_expires_at_utc.tzinfo is None
        or authorization_expires_at_utc.utcoffset() != timedelta(0)
        or approved_at_utc >= authorization_expires_at_utc
        or type(source_validation_only) is not bool
        or (
            approval_reference is not None
            and (
                type(approval_reference) is not str
                or not approval_reference.strip()
                or len(approval_reference) > 512
            )
        )
    ):
        raise ValueError(
            "ETH recorder authorization, mission identity or duration is outside the bounded contract"
        )
    fixture_transport_mode = _rpc_client_factory is not None or _websocket_connect is not None
    if fixture_transport_mode and (_rpc_client_factory is None or _websocket_connect is None):
        raise ValueError("fixture recorder mode requires both fake RPC and WebSocket transports")
    if source_validation_only and precommit_schedule is None:
        raise ValueError("source-validation-only mode requires a frozen precommit schedule")
    if source_validation_only and duration_seconds > 600:
        raise ValueError("source-validation-only mode is capped at 600 seconds")
    dec02_admission_profile = mission_id in PRECOMMIT_FULL_HORIZON_DATE_BY_MISSION
    if (
        dec02_admission_profile
        and not source_validation_only
        and duration_seconds > ETH_RECORDER_PRECOMMIT_MAX_DURATION_SECONDS
    ):
        raise ValueError("Dec 2 precommit wall-time limit is 150 minutes")
    _validate_precommit_recorder_mode(
        mission_id,
        precommit_schedule,
        source_validation_only=source_validation_only,
        fixture_transport_mode=fixture_transport_mode,
    )
    if not fixture_transport_mode and approval_reference is None:
        raise ValueError("production recorder capture requires an approval-message reference")
    data_classification = (
        "CONTROLLED_SYNTHETIC_FIXTURE"
        if fixture_transport_mode
        else "REAL_PUBLIC_MARKET_OBSERVATION"
    )
    experiment_purpose = (
        "NON_ALPHA_ENGINEERING_PROBE"
        if fixture_transport_mode
        else "ENGINEERING_RUNTIME_ONLY"
    )
    dataset_classification = (
        "CONTROLLED_SYNTHETIC_FIXTURE"
        if fixture_transport_mode
        else "PROSPECTIVE_ENGINEERING_RESEARCH"
    )
    paper_provenance_label = (
        CONTROLLED_SYNTHETIC_FIXTURE_LABEL
        if fixture_transport_mode
        else REAL_PUBLIC_MARKET_OBSERVATION_LABEL
    )

    from ov1.market.deribit.ov1_001_pilot import (
        available_memory_bytes,
        process_tree_resource_snapshot,
    )

    output_root.mkdir(parents=True, exist_ok=True)
    disk_before = shutil.disk_usage(output_root).free
    archive_limit_bytes = (
        min(ETH_RECORDER_RAW_ARCHIVE_BYTES, 32 * 1024 * 1024)
        if source_validation_only
        else ETH_RECORDER_RAW_ARCHIVE_BYTES
    )
    writer_archive_limit_bytes = archive_limit_bytes - 1024 * 1024
    resource_archive_soft_stop_bytes = archive_limit_bytes - 8 * 1024 * 1024
    stream_archive_soft_stop_bytes = (
        resource_archive_soft_stop_bytes
        if source_validation_only
        else 208 * 1024 * 1024
    )
    session_max_reconnect_attempts = (
        0
        if source_validation_only or dec02_admission_profile
        else ETH_RECORDER_MAX_RECONNECTS
    )
    session_max_inbound_frames = (
        ETH_RECORDER_PRECOMMIT_MAX_INBOUND_FRAMES
        if dec02_admission_profile and precommit_schedule is not None
        else None
    )
    memory_before = available_memory_bytes()
    tree_before = process_tree_resource_snapshot()
    if (
        disk_before < archive_limit_bytes + 512 * 1024 * 1024
        or memory_before is None
        or int(tree_before["tree_rss_bytes"]) > ETH_RECORDER_PROCESS_RSS_BYTES
    ):
        raise PublicIntegrationBlocked("ETH recorder resource preflight failed before network acquisition")
    started_at_utc = datetime.now(UTC)
    if started_at_utc >= authorization_expires_at_utc:
        raise PublicDataAuthorizationExpired("owner authorization expired before recorder start")
    started_monotonic = time.monotonic()
    started_monotonic_ns = time.monotonic_ns() if precommit_schedule is not None else None
    if precommit_schedule is not None:
        if (
            precommit_schedule.t_select_monotonic_ns < int(started_monotonic_ns)
            or (
                not source_validation_only
                and (
                    precommit_schedule.outcome_cutoff_monotonic_ns
                    + int(ETH_RECORDER_FINALIZATION_RESERVE_SECONDS * 1_000_000_000)
                    > int(started_monotonic_ns) + duration_seconds * 1_000_000_000
                    or precommit_schedule.outcome_cutoff_utc
                    + timedelta(seconds=ETH_RECORDER_FINALIZATION_RESERVE_SECONDS)
                    >= authorization_expires_at_utc
                )
            )
            or (
                source_validation_only
                and precommit_schedule.t_select_monotonic_ns
                >= int(started_monotonic_ns) + duration_seconds * 1_000_000_000
            )
        ):
            raise PublicIntegrationBlocked(
                "frozen T_SELECT/T0+60 deadlines are outside session or authorization bounds"
            )
    session_id = _session_id()
    capture_config = {
        "mission_id": mission_id,
        "session_id": session_id,
        "duration_seconds": duration_seconds,
        "approved_at_utc": approved_at_utc.isoformat(timespec="microseconds").replace("+00:00", "Z"),
        "authorization_expires_at_utc": authorization_expires_at_utc.isoformat(timespec="microseconds").replace("+00:00", "Z"),
        "approval_reference": approval_reference,
        "data_classification": data_classification,
        "experiment_purpose": experiment_purpose,
        "dataset_classification": dataset_classification,
        "source_validation_only": source_validation_only,
        "source_validation_acceptance": (
            "public source and pair/snapshot smoke only; not the full 61-minute pre-roll, T0 observation, 60-minute outcome, S1 admission, or trading authorization"
            if source_validation_only
            else None
        ),
        "raw_capture_compression": "gzip",
        "selection_rule": (
            "ETH_USDC_PRECOMMITTED_FORWARD_PAIR_V2_OFFLINE"
            if precommit_schedule is not None
            else ETH_RECORDER_SELECTION_RULE
        ),
        "precommit_schedule": (
            {
                "t_select_utc": precommit_schedule.t_select_utc.isoformat().replace("+00:00", "Z"),
                "t_select_monotonic_ns": precommit_schedule.t_select_monotonic_ns,
                "t0_utc": precommit_schedule.t0_utc.isoformat().replace("+00:00", "Z"),
                "t0_monotonic_ns": precommit_schedule.t0_monotonic_ns,
                "outcome_cutoff_utc": precommit_schedule.outcome_cutoff_utc.isoformat().replace("+00:00", "Z"),
                "outcome_cutoff_monotonic_ns": precommit_schedule.outcome_cutoff_monotonic_ns,
            }
            if precommit_schedule is not None
            else None
        ),
        "limits": {
            "public_rest_requests": ETH_RECORDER_MAX_PUBLIC_REQUESTS,
            "websocket_initial_plus_reconnects": 1 + session_max_reconnect_attempts,
            "reconnects": session_max_reconnect_attempts,
            "websocket_connection_attempts": (
                ETH_RECORDER_PRECOMMIT_MAX_WEBSOCKET_ATTEMPTS
                if dec02_admission_profile
                else None
            ),
            "inbound_websocket_frames": session_max_inbound_frames,
            "wall_time_seconds": (
                ETH_RECORDER_PRECOMMIT_MAX_DURATION_SECONDS
                if dec02_admission_profile
                else None
            ),
            "raw_archive_bytes": archive_limit_bytes,
            "process_tree_rss_bytes": ETH_RECORDER_PROCESS_RSS_BYTES,
            "finalization_reserve_seconds": ETH_RECORDER_FINALIZATION_RESERVE_SECONDS,
            "channels": 6 if precommit_schedule is not None else 8,
        },
        "strategy_evaluations": 0,
        "orders_enabled": False,
        "paper_orders_enabled": False,
        "live_trading_enabled": False,
        "strategy_actionability": "PARKED",
        "private_api_allowed": False,
    }
    config_hash = hashlib.sha256(canonical_json(capture_config).encode("utf-8")).hexdigest()
    source_methods = (
        "public/get_index_price",
        "public/get_instruments",
        "public/get_instrument",
        *(("public/ticker",) if precommit_schedule is not None else ()),
        "public/subscribe",
    )
    writer = CaptureSessionWriter(
        output_root,
        session_id=session_id,
        capture_config_hash=config_hash,
        capture_software_commit=_commit_id(),
        source_methods=source_methods,
        max_chunk_bytes=4 * 1024 * 1024,
        max_records=1_900_000,
        max_session_bytes=(
            writer_archive_limit_bytes
            if source_validation_only
            else 224 * 1024 * 1024
        ),
        terminal_record_reserve=ETH_RECORDER_TERMINAL_RECORD_RESERVE,
        terminal_byte_reserve=ETH_RECORDER_TERMINAL_BYTE_RESERVE,
        manifest_cap_bytes=8 * 1024 * 1024,
        product_scope=ETH_OPTION_PRODUCT_SCOPE,
        normalizer_version=ETH_RAW_PIPELINE_VERSION,
        compress_raw_chunks=True,
        data_admission_start_monotonic=started_monotonic,
        data_admission_duration_seconds=duration_seconds,
        data_admission_start_utc=started_at_utc,
        record_post_fsync_observations=True,
    )
    directory = writer.directory
    approval_path = directory / "owner-authorization.json"
    preregistration_path = directory / "pilot-preregistration.json"
    requests_path = directory / "public-request-receipts.jsonl"
    control_frames_path = directory / "websocket-control-frames.jsonl"
    resources_path = directory / "resource-observations.jsonl"
    authorization_record: dict[str, object] = {
        "mission_id": capture_config["mission_id"],
        "authorization_mode": "TEST_FIXTURE_ONLY" if fixture_transport_mode else "OWNER_APPROVED",
        "approval_reference": approval_reference,
        "data_classification": data_classification,
        "experiment_purpose": experiment_purpose,
        "dataset_classification": dataset_classification,
        "source_validation_only": source_validation_only,
    }
    if fixture_transport_mode:
        authorization_record["owner_approval"] = "NOT_APPLICABLE_OFFLINE_FIXTURE_RUN"
        authorization_record["fixture_time_bounds"] = {
            "test_input_start_utc": approved_at_utc,
            "test_input_expiry_utc": authorization_expires_at_utc,
        }
    else:
        authorization_record.update(
            {
                "approved_at_utc": approved_at_utc,
                "authorization_expires_at_utc": authorization_expires_at_utc,
                "approved_scope": (
                    "one public read-only Deribit ETH_USDC precommit source-validation attempt, "
                    "maximum 600 seconds, 8 REST requests, one WebSocket, six channels, "
                    "zero reconnects, 32 MiB archive, 512 MiB process RSS"
                    if source_validation_only
                    else (
                        "one public read-only Dec 2 Deribit ETH_USDC precommit attempt, "
                        "maximum 150 minutes, 8 REST requests, 64,000 inbound WebSocket frames, "
                        "one WebSocket attempt, zero reconnects, 32-frame combined receive queue, "
                        "256 MiB archive, 512 MiB process RSS"
                        if dec02_admission_profile
                        else "one public read-only Deribit ETH_USDC Options recorder pilot, maximum four hours"
                    )
                ),
                "prohibited": ["orders", "private_api", "wallet", "real_capital", "paid_data", "M033", "Mission013", "git_delivery", "deployment"],
            }
        )
    _write_eth_recorder_json(approval_path, authorization_record)
    _write_eth_recorder_json(
        preregistration_path,
        {
            "mission_id": capture_config["mission_id"],
            "source_validation_only": source_validation_only,
            "selection_rule": (
                "ETH_USDC_PRECOMMITTED_FORWARD_PAIR_V2_OFFLINE"
                if precommit_schedule is not None
                else ETH_RECORDER_SELECTION_RULE
            ),
            "eligible_pair": "same-expiry same-strike active ETH_USDC Call/Put with matching units and exact option metadata",
            "minimum_expiry_buffer": "requested capture duration plus 65 minutes",
            "selection_inputs": (
                [
                    "public active option catalog available by T_SELECT",
                    "public active matching-expiry future catalog available by T_SELECT",
                    "exact future public/ticker BBO with raw response hash and monotonic availability",
                ]
                if precommit_schedule is not None
                else ["public active option catalog", "ETH_USDC index price"]
            ),
            "selection_excludes": ["premium", "spread", "liquidity", "future outcomes"],
            "channels": "selected Call/Put book and ticker, ETH_USDC index, exact-expiry future ticker only when metadata exists",
            "duration_limit_seconds": duration_seconds,
            "authorization_expires_at_utc": authorization_expires_at_utc,
            "authorization_mode": "TEST_FIXTURE_ONLY" if fixture_transport_mode else "OWNER_APPROVED",
            "resource_limits": capture_config["limits"],
            "data_classification": data_classification,
            "purpose": experiment_purpose,
            "dataset_classification": dataset_classification,
            "s1_admission": "PROHIBITED",
            "strategy_evaluations": 0,
            "normal_strategy_mode": "NO_TRADE",
        },
    )
    for empty_path in (requests_path, control_frames_path, resources_path):
        with empty_path.open("xb") as stream:
            stream.flush()
            os.fsync(stream.fileno())

    runtime_store = RuntimeStore(directory / "runtime-safety.sqlite")
    runtime_store.save_snapshot(
        {
            "session_id": session_id,
            "runtime_mode": "OBSERVATION_ONLY",
            "normal_strategy_mode": "NO_TRADE",
            "actionability": "PARKED",
            "strategy_evaluations": 0,
            "orders": 0,
            "fills": 0,
            "data_classification": data_classification,
            "experiment_purpose": experiment_purpose,
            "source_validation_only": source_validation_only,
            "started_at_utc": started_at_utc.isoformat().replace("+00:00", "Z"),
        },
        RuntimeEvent(
            occurred_at_utc=started_at_utc.isoformat().replace("+00:00", "Z"),
            level="INFO",
            kind="ETH_RECORDER_STARTED",
            message="observation-only public recorder started; strategy execution disabled",
        ),
    )
    paper_journal = PaperJournal(
        directory / "paper-journal.sqlite",
        session_id=session_id,
        fixture_id=f"recorder-{session_id}",
        starting_cash=Decimal("100"),
        session_provenance_label=paper_provenance_label,
    )

    status = "DATA_RECORDER_PILOT_PARTIAL"
    stop_reason = "NOT_STARTED"
    error: str | None = None
    client_factory = _rpc_client_factory or BoundedDeribitPublicRpc
    client = client_factory(
        capture_raw=True,
        max_request_count=ETH_RECORDER_MAX_PUBLIC_REQUESTS,
        authorization_expires_at_utc=authorization_expires_at_utc,
        timeout_seconds=10.0,
    )
    continuity_id = "continuity-000"
    call_instrument: Any | None = None
    put_instrument: Any | None = None
    selected_future: dict[str, Any] | None = None
    channels: tuple[str, ...] = ()
    websocket_connections = 0
    reconnect_attempts = 0
    subscription_requests = 0
    received_frames = 0
    accepted_book_events = 0
    accepted_book_changes_by_instrument: dict[str, int] = {}
    snapshot_instruments: set[str] = set()
    maximum_queue_depth: int | None = None
    receive_queue_depth_at_stop: int | None = None
    pending_receive_frames_at_stop = 0
    pending_received_frame_sha256: str | None = None
    receive_queue_depth_state_at_stop = "NOT_OBSERVED"
    resource_peak_rss = int(tree_before["tree_rss_bytes"])
    resource_minimum_available_ram = memory_before
    last_resource_sample = float("-inf")
    last_cpu_seconds: float | None = None
    final_books: dict[str, Any] = {}
    book_timestamp_anomalies: list[dict[str, Any]] = []
    raw_only_book_frames: dict[str, int] = {}
    book_observation_epochs: list[dict[str, Any]] = []
    reducers: tuple[Any, Any, Any] | None = None
    precommit_pair_frozen = False
    ack_sha256: str | None = None
    source_validation_result = "NOT_REQUESTED"
    stream_started_monotonic: float | None = None
    maximum_continuous_connection_seconds = 0.0

    def resource_sample(*, force: bool = False, queue_depth: int | None = None) -> str | None:
        nonlocal last_resource_sample, last_cpu_seconds, resource_peak_rss
        nonlocal resource_minimum_available_ram
        now = time.monotonic()
        if not force and now - last_resource_sample < 5.0:
            return None
        snapshot = process_tree_resource_snapshot()
        rss = int(snapshot["tree_rss_bytes"])
        cpu = float(snapshot["tree_cpu_seconds"])
        available = snapshot.get("available_ram_bytes")
        disk_free = shutil.disk_usage(directory).free
        row = {
            "sampled_at_utc": datetime.now(UTC),
            "elapsed_seconds": round(now - started_monotonic, 3),
            "process_tree_rss_bytes": rss,
            "peak_process_tree_rss_bytes": max(resource_peak_rss, rss),
            "process_tree_cpu_seconds": cpu,
            "process_tree_cpu_delta_seconds": 0.0 if last_cpu_seconds is None else max(0.0, cpu - last_cpu_seconds),
            "system_available_ram_bytes": available,
            "minimum_system_available_ram_bytes": available if resource_minimum_available_ram is None else min(resource_minimum_available_ram, int(available)) if available is not None else resource_minimum_available_ram,
            "free_disk_bytes": disk_free,
            "raw_capture_bytes": writer.total_bytes_written,
            "raw_capture_records": writer.raw_record_count,
            "receive_queue_depth": queue_depth,
            "receive_queue_bound": ETH_RECORDER_WEBSOCKET_RECEIVE_QUEUE_BOUND,
        }
        _append_eth_recorder_jsonl(resources_path, row)
        resource_peak_rss = max(resource_peak_rss, rss)
        if available is not None:
            resource_minimum_available_ram = (
                int(available)
                if resource_minimum_available_ram is None
                else min(resource_minimum_available_ram, int(available))
            )
        last_cpu_seconds = cpu
        last_resource_sample = now
        if rss > ETH_RECORDER_PROCESS_RSS_BYTES:
            return "PROCESS_RSS_LIMIT"
        if disk_free < 512 * 1024 * 1024:
            return "FREE_DISK_SAFETY_FLOOR"
        session_bytes = sum(item.stat().st_size for item in directory.iterdir() if item.is_file())
        if session_bytes >= resource_archive_soft_stop_bytes:
            return "RAW_ARCHIVE_BUDGET"
        return None

    def ensure_authority_time() -> str | None:
        if datetime.now(UTC) >= authorization_expires_at_utc:
            return "AUTHORIZATION_EXPIRED"
        if time.monotonic() - started_monotonic >= duration_seconds:
            return "DURATION_ELAPSED"
        return None

    async def do_rpc(method: str, params: dict[str, object]) -> tuple[Any, Any]:
        remaining = duration_seconds - (time.monotonic() - started_monotonic)
        if remaining <= 0 or datetime.now(UTC) >= authorization_expires_at_utc:
            raise PublicDataAuthorizationExpired("capture duration or authorization expired before REST request")
        deadline_monotonic = started_monotonic + duration_seconds
        original_timeout: float | None = None
        if precommit_schedule is not None:
            phase_deadline_ns = (
                precommit_schedule.snapshot_deadline_monotonic_ns
                if precommit_pair_frozen
                else precommit_schedule.t_select_monotonic_ns
            )
            deadline_monotonic = min(
                deadline_monotonic, phase_deadline_ns / 1_000_000_000
            )
            request_remaining = deadline_monotonic - time.monotonic()
            if request_remaining <= 0:
                raise PublicIntegrationBlocked("PRECOMMIT_REQUEST_DEADLINE_MISSED")
            if hasattr(client, "timeout_seconds"):
                original_timeout = float(client.timeout_seconds)
                client.timeout_seconds = min(original_timeout, request_remaining)
        try:
            return _eth_recorder_rpc_call(
                writer,
                client,
                method=method,
                params=params,
                continuity_id="continuity-000",
                requests_path=requests_path,
                deadline_monotonic=deadline_monotonic,
                authorization_expires_at_utc=authorization_expires_at_utc,
            )
        finally:
            if original_timeout is not None:
                client.timeout_seconds = original_timeout

    try:
        writer.append_lifecycle(
            "ETH_RECORDER_PREREGISTERED",
            details={
                "config_hash": config_hash,
                "selection_rule": (
                    "ETH_USDC_PRECOMMITTED_FORWARD_PAIR_V2_OFFLINE"
                    if precommit_schedule is not None
                    else ETH_RECORDER_SELECTION_RULE
                ),
            },
        )
        resource_reason = resource_sample(force=True)
        if resource_reason is not None:
            raise PublicIntegrationBlocked(f"resource guard failed before first request: {resource_reason}")
        index_result, index_receipt = await do_rpc("public/get_index_price", {"index_name": "eth_usdc"})
        option_rows, option_catalog_receipt = await do_rpc(
            "public/get_instruments", {"currency": "USDC", "kind": "option", "expired": False}
        )
        future_rows, future_catalog_receipt = await do_rpc(
            "public/get_instruments", {"currency": "USDC", "kind": "future", "expired": False}
        )
        precommitted_pair: Any | None = None
        precommit_future_ticker: Any | None = None
        precommit_index_points: list[Any] = []
        precommit_book_snapshot_times: dict[str, int] = {}
        precommit_book_latest_times: dict[str, int] = {}
        precommit_t0_assessment: Any | None = None
        precommit_endpoint_assessment: Any | None = None
        precommit_subscription_sent_ns: int | None = None
        precommit_index_preroll_started_ns: int | None = None
        precommit_initial_index_available_ns: int | None = None
        precommit_t0_done = False
        precommit_endpoint_done = False
        if precommit_schedule is not None:
            from ov1.market.deribit.eth_usdc_precommit import (
                PrecommitSelectionError,
                future_ticker_evidence_from_result,
                select_precommit_future_target,
                select_precommitted_pair,
            )

            def received_ns(receipt: Any, label: str) -> int:
                value = getattr(receipt, "received_monotonic_ns", None)
                if type(value) is not int or value < 0:
                    raise PublicIntegrationBlocked(f"{label} has no trustworthy process-monotonic availability")
                if value > precommit_schedule.t_select_monotonic_ns:
                    raise PrecommitSelectionError(
                        "CATALOG_RECEIVED_AFTER_SELECTION", f"{label} arrived after frozen T_SELECT"
                    )
                return value

            option_catalog_ns = received_ns(option_catalog_receipt, "option catalog")
            future_catalog_ns = received_ns(future_catalog_receipt, "future catalog")
            index_available_ns = received_ns(index_receipt, "ETH_USDC index pre-roll seed")
            precommit_initial_index_available_ns = index_available_ns
            if (
                type(option_catalog_receipt.body_sha256) is not str
                or type(future_catalog_receipt.body_sha256) is not str
            ):
                raise PublicIntegrationBlocked("precommit catalogs lack raw response hashes")
            target_expiry, selected_future = select_precommit_future_target(
                option_rows,
                future_rows,
                precommit_schedule,
                option_catalog_complete=True,
                future_catalog_complete=True,
            )
            future_name = selected_future.get("instrument_name")
            if type(future_name) is not str:
                raise PublicIntegrationBlocked("matching-expiry future has no exact instrument identity")
            ticker_result, ticker_receipt = await do_rpc(
                "public/ticker", {"instrument_name": future_name}
            )
            ticker_received_ns = getattr(ticker_receipt, "received_monotonic_ns", None)
            ticker_hash = getattr(ticker_receipt, "body_sha256", None)
            if type(ticker_received_ns) is not int or type(ticker_hash) is not str:
                raise PublicIntegrationBlocked("matching future ticker lacks raw hash or monotonic availability")
            precommit_future_ticker = future_ticker_evidence_from_result(
                ticker_result,
                future_metadata=selected_future,
                expected_expiry_utc=target_expiry,
                received_monotonic_ns=ticker_received_ns,
                source_payload_sha256=ticker_hash,
            )
            now_ns = time.monotonic_ns()
            while now_ns < precommit_schedule.t_select_monotonic_ns:
                remaining_ns = precommit_schedule.t_select_monotonic_ns - now_ns
                await _precommit_sleep(remaining_ns / 1_000_000_000)
                now_ns = time.monotonic_ns()
            selection_started_at_utc = datetime.now(UTC)
            selection_started_at_monotonic_ns = time.monotonic_ns()
            if (
                selection_started_at_monotonic_ns
                > precommit_schedule.snapshot_deadline_monotonic_ns
            ):
                raise PrecommitSelectionError(
                    "SELECTION_PRIMING_DEADLINE_MISSED",
                    "scheduler resumed after the existing snapshot-priming deadline",
                )
            # T_SELECT is the immutable input cutoff, not a required scheduler
            # wakeup nanosecond. Input event/availability times are validated by
            # select_precommitted_pair; deadline enforcement follows below.
            precommitted_pair = select_precommitted_pair(
                option_rows,
                future_rows,
                precommit_future_ticker,
                precommit_schedule,
                option_catalog_sha256=option_catalog_receipt.body_sha256,
                future_catalog_sha256=future_catalog_receipt.body_sha256,
                option_catalog_complete=True,
                future_catalog_complete=True,
                option_catalog_available_monotonic_ns=option_catalog_ns,
                future_catalog_available_monotonic_ns=future_catalog_ns,
                selection_asof_monotonic_ns=precommit_schedule.t_select_monotonic_ns,
                selection_started_at_utc=selection_started_at_utc,
                selection_started_at_monotonic_ns=selection_started_at_monotonic_ns,
            )
            precommit_pair_frozen = True
            call_instrument, put_instrument = precommitted_pair.call, precommitted_pair.put
            selection_time = selection_started_at_utc
            exact_call, _ = await do_rpc(
                "public/get_instrument", {"instrument_name": call_instrument.instrument_name}
            )
            exact_put, _ = await do_rpc(
                "public/get_instrument", {"instrument_name": put_instrument.instrument_name}
            )
        else:
            selection_time = datetime.now(UTC)
            call_instrument, put_instrument = select_eth_usdc_recorder_pair(
                option_rows,
                index_result,
                now_utc=selection_time,
                duration_seconds=duration_seconds,
            )
            exact_call, _ = await do_rpc(
                "public/get_instrument", {"instrument_name": call_instrument.instrument_name}
            )
            exact_put, _ = await do_rpc(
                "public/get_instrument", {"instrument_name": put_instrument.instrument_name}
            )
        exact_call_instrument = EthUsdcInstrument.from_api(exact_call)
        exact_put_instrument = EthUsdcInstrument.from_api(exact_put)
        if (
            exact_call_instrument != call_instrument
            or exact_put_instrument != put_instrument
            or exact_call_instrument.option_type != "call"
            or exact_put_instrument.option_type != "put"
            or exact_call_instrument.expiry_utc != exact_put_instrument.expiry_utc
            or exact_call_instrument.strike_usdc_per_eth != exact_put_instrument.strike_usdc_per_eth
        ):
            raise PublicIntegrationBlocked("exact contract metadata differs from the preregistered active pair")
        call_instrument, put_instrument = exact_call_instrument, exact_put_instrument
        selected_future = select_eth_usdc_matching_expiry_future(
            future_rows, expiry_utc=call_instrument.expiry_utc
        )
        if (
            precommit_schedule is not None
            and (
                selected_future is None
                or precommit_future_ticker is None
                or selected_future.get("instrument_name")
                != precommitted_pair.matching_future_name
            )
        ):
            raise PublicIntegrationBlocked("frozen pair and exact matching-expiry future diverged")
        future_name = selected_future.get("instrument_name") if selected_future else None
        channels = build_eth_usdc_recorder_channels(
            call_instrument.instrument_name, put_instrument.instrument_name, future_name
        )
        if precommit_schedule is not None and len(channels) != 6:
            raise PublicIntegrationBlocked("precommit subscription plan must contain exactly six channels")
        writer.set_instrument_ids(
            tuple(
                sorted(
                    (
                        call_instrument.instrument_name,
                        put_instrument.instrument_name,
                        *((future_name,) if isinstance(future_name, str) else ()),
                    )
                )
            )
        )
        writer.set_source_channels(channels)
        if precommitted_pair is not None:
            writer.append_lifecycle(
                "PRECOMMIT_PAIR_FROZEN",
                details={
                    "rule_version": precommitted_pair.rule_version,
                    "selection_asof_utc": (
                        precommitted_pair.selection_asof_utc.isoformat().replace("+00:00", "Z")
                    ),
                    "selection_asof_monotonic_ns": precommitted_pair.selection_asof_monotonic_ns,
                    "selection_started_at_utc": (
                        precommitted_pair.selection_started_at_utc.isoformat().replace(
                            "+00:00", "Z"
                        )
                    ),
                    "selection_started_at_monotonic_ns": (
                        precommitted_pair.selection_started_at_monotonic_ns
                    ),
                    "selection_scheduling_lateness_ns": (
                        precommitted_pair.selection_scheduling_lateness_ns
                    ),
                    "call_instrument_name": precommitted_pair.call.instrument_name,
                    "put_instrument_name": precommitted_pair.put.instrument_name,
                    "matching_future_name": precommitted_pair.matching_future_name,
                    "forward_mid": str(precommitted_pair.selection_forward_mid),
                    "forward_payload_sha256": precommitted_pair.forward_payload_sha256,
                    "option_catalog_sha256": precommitted_pair.option_catalog_sha256,
                    "future_catalog_sha256": precommitted_pair.future_catalog_sha256,
                    "channels": channels,
                    "replacement_allowed": False,
                    "strict_admission": False,
                    "trading_actionability": "PARKED",
                },
            )
        _write_eth_recorder_json(
            directory / "selected-instruments.json",
            {
                "session_id": session_id,
                "selection_time_utc": selection_time,
                "selection_rule": (
                    "ETH_USDC_PRECOMMITTED_FORWARD_PAIR_V2_OFFLINE"
                    if precommit_schedule is not None
                    else ETH_RECORDER_SELECTION_RULE
                ),
                "index_price_usdc_per_eth": parse_index_price(index_result),
                "call_metadata": exact_call,
                "put_metadata": exact_put,
                "matching_expiry_future_metadata": selected_future,
                "channels": channels,
                "data_classification": data_classification,
                "experiment_purpose": experiment_purpose,
                "dataset_classification": dataset_classification,
                "absolute_clock_confidence": "UNKNOWN",
                "strategy_actionability": "PARKED",
                "precommit_selection": precommitted_pair,
                "precommit_future_ticker": precommit_future_ticker,
                "precommit_request_count_at_selection": getattr(client, "prior_request_count", 0)
                + len(getattr(client, "requests", ())),
                "precommit_selection_cutoff_utc": (
                    precommit_schedule.t_select_utc if precommit_schedule is not None else None
                ),
                "precommit_selection_cutoff_monotonic_ns": (
                    precommit_schedule.t_select_monotonic_ns
                    if precommit_schedule is not None
                    else None
                ),
                "precommit_selection_started_at_monotonic_ns": (
                    precommitted_pair.selection_started_at_monotonic_ns
                    if precommitted_pair is not None
                    else None
                ),
                "precommit_selection_scheduling_lateness_ns": (
                    precommitted_pair.selection_scheduling_lateness_ns
                    if precommitted_pair is not None
                    else None
                ),
                "precommit_initial_index_available_monotonic_ns": precommit_initial_index_available_ns,
                "precommit_index_preroll_started_monotonic_ns": precommit_index_preroll_started_ns,
            },
        )
        runtime_store.save_snapshot(
            {
                "session_id": session_id,
                "runtime_mode": "OBSERVATION_ONLY",
                "normal_strategy_mode": "NO_TRADE",
                "actionability": "PARKED",
                "strategy_evaluations": 0,
                "orders": 0,
                "fills": 0,
                "data_classification": data_classification,
                "experiment_purpose": experiment_purpose,
                "dataset_classification": dataset_classification,
                "selected_instruments": [call_instrument.instrument_name, put_instrument.instrument_name],
                "updated_at_utc": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
            },
            RuntimeEvent(
                occurred_at_utc=datetime.now(UTC).isoformat().replace("+00:00", "Z"),
                level="INFO",
                kind="ETH_RECORDER_PAIR_SELECTED",
                message="fixed-rule active Call/Put pair selected for observation-only recording",
            ),
        )

        from ov1.market.deribit.eth_usdc_options_stream import (
            EthUsdcOrderBookStreamReducer,
        )

        caps = BookStreamCaps()
        def new_reducers() -> tuple[Any, Any, Any]:
            return (
                # Observation capture retains an empty side as unavailable depth.
                EthUsdcOrderBookStreamReducer(
                    call_instrument,
                    caps,
                    subscription_channels=channels,
                    allow_empty_book_sides=True,
                ),
                EthUsdcOrderBookStreamReducer(
                    put_instrument,
                    caps,
                    subscription_channels=channels,
                    allow_empty_book_sides=True,
                ),
                EthUsdcOrderBookStreamReducer(
                    call_instrument,
                    caps,
                    include_index_channel=True,
                    subscription_channels=channels,
                ),
            )

        reducers = new_reducers()
        max_duration_deadline = started_monotonic + duration_seconds
        auth_remaining = max(0.0, (authorization_expires_at_utc - datetime.now(UTC)).total_seconds())
        deadline = min(
            max_duration_deadline,
            time.monotonic() + max(0.0, auth_remaining - ETH_RECORDER_FINALIZATION_RESERVE_SECONDS),
        )
        if precommit_schedule is not None:
            deadline = min(
                deadline,
                precommit_schedule.outcome_cutoff_monotonic_ns / 1_000_000_000,
            )

        def precommit_book_checkpoint(instrument_name: str) -> Any | None:
            if precommit_schedule is None or reducers is None or precommit_subscription_sent_ns is None:
                return None
            from ov1.market.deribit.eth_usdc_precommit import BookCheckpointEvidence

            index = 0 if instrument_name == call_instrument.instrument_name else 1
            reducer = reducers[index]
            book = reducer.book_state
            snapshot_received_ns = precommit_book_snapshot_times.get(instrument_name)
            latest_received_ns = precommit_book_latest_times.get(instrument_name)
            if (
                book is None
                or not book.bids
                or not book.asks
                or snapshot_received_ns is None
                or latest_received_ns is None
                or reducer.snapshot_change_id is None
                or reducer.final_change_id is None
                or book.source_payload_sha256 is None
            ):
                return None
            try:
                return BookCheckpointEvidence(
                    instrument_name=instrument_name,
                    connection_epoch_id=continuity_id,
                    subscription_sent_monotonic_ns=precommit_subscription_sent_ns,
                    snapshot_received_monotonic_ns=snapshot_received_ns,
                    latest_received_monotonic_ns=latest_received_ns,
                    snapshot_change_id=reducer.snapshot_change_id,
                    latest_change_id=reducer.final_change_id,
                    sequence_contiguous=reducer.failure_code is None,
                    gap_since_t_select=False,
                    venue_timestamp_ms=book.timestamp_ms,
                    best_bid=book.bids[0].price_usdc_per_eth,
                    best_ask=book.asks[0].price_usdc_per_eth,
                    temporal_quality=book.temporal_quality,
                    source_payload_sha256=book.source_payload_sha256,
                )
            except (TypeError, ValueError):
                return None

        def assess_precommit_deadlines(asof_monotonic_ns: int) -> bool:
            nonlocal precommit_t0_assessment, precommit_endpoint_assessment
            nonlocal precommit_t0_done, precommit_endpoint_done
            if precommit_schedule is None or reducers is None:
                return False
            from ov1.market.deribit.eth_usdc_precommit import (
                IndexPreRollEvidence,
                evaluate_fixed_horizon_endpoint,
                evaluate_precommit_at_t0,
            )

            if not precommit_t0_done and asof_monotonic_ns >= precommit_schedule.t0_monotonic_ns:
                call_checkpoint = precommit_book_checkpoint(call_instrument.instrument_name)
                put_checkpoint = precommit_book_checkpoint(put_instrument.instrument_name)
                preroll = IndexPreRollEvidence(
                    started_monotonic_ns=(
                        precommit_index_preroll_started_ns
                        if precommit_index_preroll_started_ns is not None
                        else precommit_schedule.snapshot_deadline_monotonic_ns + 1
                    ),
                    minute_points=tuple(precommit_index_points),
                )
                if call_checkpoint is not None and put_checkpoint is not None and precommitted_pair is not None:
                    precommit_t0_assessment = evaluate_precommit_at_t0(
                        precommit_schedule,
                        precommitted_pair,
                        call_book=call_checkpoint,
                        put_book=put_checkpoint,
                        index_preroll=preroll,
                        t0_forward=precommit_future_ticker,
                    )
                    result: object = precommit_t0_assessment
                else:
                    result = {
                        "status": "ABSTAIN",
                        "reasons": ["CALL_PUT_TWO_SIDED_BOOK_CHECKPOINT_MISSING"],
                        "strict_research_admitted": False,
                        "trading_actionable": False,
                        "actionability": "ACTIONABILITY_BLOCKED",
                        "temporal_quality": "TEMPORALLY_UNQUALIFIED",
                    }
                _append_eth_recorder_jsonl(
                    directory / "precommit-assessments.jsonl",
                    {
                        "session_id": session_id,
                        "stage": "T0",
                        "cutoff_utc": precommit_schedule.t0_utc,
                        "cutoff_monotonic_ns": precommit_schedule.t0_monotonic_ns,
                        "selection": precommitted_pair,
                        "index_preroll_started_monotonic_ns": preroll.started_monotonic_ns,
                        "index_preroll_point_count": len(preroll.minute_points),
                        "assessment": result,
                        "strategy_evaluations": 0,
                        "orders": 0,
                        "fills": 0,
                    },
                )
                writer.append_lifecycle(
                    "PRECOMMIT_T0_ASSESSED",
                    details={"status": getattr(result, "status", "ABSTAIN"), "fixed_cutoff": True},
                    continuity_id=continuity_id,
                )
                precommit_t0_done = True

            if (
                not precommit_endpoint_done
                and asof_monotonic_ns >= precommit_schedule.outcome_cutoff_monotonic_ns
            ):
                call_checkpoint = precommit_book_checkpoint(call_instrument.instrument_name)
                put_checkpoint = precommit_book_checkpoint(put_instrument.instrument_name)
                if (
                    call_checkpoint is not None
                    and put_checkpoint is not None
                    and precommitted_pair is not None
                    and precommit_t0_assessment is not None
                ):
                    precommit_endpoint_assessment = evaluate_fixed_horizon_endpoint(
                        precommit_schedule,
                        precommitted_pair,
                        t0_assessment=precommit_t0_assessment,
                        call_book=call_checkpoint,
                        put_book=put_checkpoint,
                    )
                    endpoint_result: object = precommit_endpoint_assessment
                else:
                    endpoint_result = {
                        "status": "ABSTAIN",
                        "reasons": ["T0_OR_ENDPOINT_BOOK_CHECKPOINT_MISSING"],
                        "strict_research_admitted": False,
                        "trading_actionable": False,
                        "actionability": "ACTIONABILITY_BLOCKED",
                        "temporal_quality": "TEMPORALLY_UNQUALIFIED",
                    }
                _append_eth_recorder_jsonl(
                    directory / "precommit-assessments.jsonl",
                    {
                        "session_id": session_id,
                        "stage": "T0_PLUS_60M",
                        "cutoff_utc": precommit_schedule.outcome_cutoff_utc,
                        "cutoff_monotonic_ns": precommit_schedule.outcome_cutoff_monotonic_ns,
                        "selection": precommitted_pair,
                        "assessment": endpoint_result,
                        "strategy_evaluations": 0,
                        "orders": 0,
                        "fills": 0,
                    },
                )
                writer.append_lifecycle(
                    "PRECOMMIT_FIXED_ENDPOINT_REACHED",
                    details={"status": getattr(endpoint_result, "status", "ABSTAIN"), "no_extension": True},
                    continuity_id=continuity_id,
                )
                precommit_endpoint_done = True
                return True
            return False

        connection_attempt = 0
        ever_connected = False
        while stop_reason == "NOT_STARTED":
            time_reason = ensure_authority_time()
            if time_reason is not None:
                stop_reason = time_reason
                break
            if stop_event is not None and stop_event.is_set():
                stop_reason = "OWNER_STOP"
                break
            if (
                dec02_admission_profile
                and connection_attempt >= ETH_RECORDER_PRECOMMIT_MAX_WEBSOCKET_ATTEMPTS
            ):
                stop_reason = "RESOURCE_SAFETY"
                error = "PRECOMMIT_WEBSOCKET_ATTEMPT_LIMIT"
                break
            if source_validation_only and websocket_connections >= 1:
                stop_reason = "SOURCE_VALIDATION_CONNECTION_LIMIT"
                error = "source-validation-only mode permits one WebSocket connection"
                break
            connection_id = f"eth-ws-{connection_attempt:03d}"
            continuity_id = f"continuity-{connection_attempt + 1:03d}"
            if connection_attempt > 0:
                reconnect_attempts += 1
                writer.append_lifecycle(
                    "RECONNECTING" if ever_connected else "CONNECT_RETRYING",
                    details={"attempt": reconnect_attempts, "fresh_sequence_epoch": True},
                    continuity_id=continuity_id,
                    connection_id=connection_id,
                )
            writer.append_lifecycle(
                "CONNECTING",
                details={"endpoint_class": "PRODUCTION_PUBLIC_READ_ONLY", "attempt": connection_attempt + 1},
                continuity_id=continuity_id,
                connection_id=connection_id,
            )
            connected = False
            connection_started = time.monotonic()
            protocol_failure = False
            network_failure: str | None = None
            invalidated_book_instruments: set[str] = set()
            receiver_task: asyncio.Task[None] | None = None
            receiver_stop: asyncio.Event | None = None
            receiver_done: asyncio.Event | None = None
            receiver_saturated: asyncio.Event | None = None
            receiver_queue_state_unknown: asyncio.Event | None = None
            receiver_frame_limit_reached: asyncio.Event | None = None
            receive_queue: asyncio.Queue[_ReceivedWebSocketFrame] | None = None
            receiver_errors: list[Exception] = []
            receiver_pending_frame: list[_ReceivedWebSocketFrame | None] = [None]
            try:
                remaining = max(0.0, deadline - time.monotonic())
                if (
                    precommit_schedule is not None
                    and time.monotonic_ns() > precommit_schedule.snapshot_deadline_monotonic_ns
                ):
                    stop_reason = "PRECOMMIT_PRIMING_DEADLINE_MISSED"
                    error = "six-channel subscription could not start before the frozen snapshot deadline"
                    break
                if remaining <= 0:
                    if datetime.now(UTC) >= authorization_expires_at_utc:
                        stop_reason = "AUTHORIZATION_EXPIRED"
                    elif time.monotonic() - started_monotonic >= duration_seconds:
                        stop_reason = "DURATION_ELAPSED"
                    else:
                        stop_reason = "AUTHORIZATION_FINALIZATION_CUTOFF"
                    writer.append_lifecycle(
                        "CONNECTION_FAILED",
                        details={"reason": stop_reason},
                        continuity_id=continuity_id,
                        connection_id=connection_id,
                    )
                    writer.append_lifecycle(
                        "GAP_DETECTED",
                        details={"reason": stop_reason, "no_stream_data_admitted": True},
                        continuity_id=continuity_id,
                        connection_id=connection_id,
                        gap_class="GAP_UNKNOWN",
                    )
                    break
                websocket_connect = _websocket_connect or websockets.connect
                use_bounded_receive_pipeline = (
                    precommit_schedule is not None and not source_validation_only
                )
                websocket_receive_queue_high_water = (
                    ETH_RECORDER_WEBSOCKET_PROTOCOL_QUEUE_HIGH_WATER
                    if use_bounded_receive_pipeline
                    else ETH_RECORDER_WEBSOCKET_RECEIVE_QUEUE_BOUND
                )
                async with websocket_connect(
                    PRODUCTION_WS_URL,
                    open_timeout=min(8.0, remaining),
                    close_timeout=2,
                    ping_interval=20,
                    ping_timeout=10,
                    max_size=MAX_WS_MESSAGE_BYTES,
                    max_queue=websocket_receive_queue_high_water,
                ) as websocket:
                    connected = True
                    if ever_connected:
                        # A reconnect starts from fresh snapshots; never carry a prior book across its gap.
                        final_books.clear()
                    reducers = new_reducers()
                    channel_snapshots: set[str] = set()
                    ack_sha256 = None
                    websocket_connections += 1
                    writer.append_lifecycle(
                        "CONNECTED",
                        details={"endpoint_class": "PRODUCTION_PUBLIC_READ_ONLY"},
                        continuity_id=continuity_id,
                        connection_id=connection_id,
                    )
                    if ever_connected:
                        writer.append_lifecycle(
                            "RECONNECTED",
                            details={
                                "attempt": reconnect_attempts,
                                "new_sequence_epoch": True,
                                "fresh_book_snapshots_required": True,
                                "prior_book_state_reused": False,
                            },
                            continuity_id=continuity_id,
                            connection_id=connection_id,
                        )
                    ever_connected = True
                    if (
                        use_bounded_receive_pipeline
                        and _queued_websocket_frame_count(websocket) is None
                    ):
                        stop_reason = "RESOURCE_SAFETY"
                        error = "WEBSOCKET_RECEIVE_QUEUE_DEPTH_UNKNOWN"
                        receive_queue_depth_state_at_stop = "UNKNOWN"
                        break
                    request_text = build_public_ws_request(
                        "public/subscribe",
                        {"channels": list(channels)},
                        allowed_channels=channels,
                        request_id=1,
                        product_scope=ETH_OPTION_PRODUCT_SCOPE,
                    )
                    if precommit_schedule is not None:
                        precommit_subscription_sent_ns = time.monotonic_ns()
                        precommit_index_preroll_started_ns = precommit_subscription_sent_ns
                        if (
                            precommit_subscription_sent_ns < precommit_schedule.t_select_monotonic_ns
                            or precommit_subscription_sent_ns
                            > precommit_schedule.snapshot_deadline_monotonic_ns
                        ):
                            stop_reason = "PRECOMMIT_PRIMING_DEADLINE_MISSED"
                            error = "subscription send was outside the frozen precommit priming interval"
                            writer.append_lifecycle(
                                "PRECOMMIT_PRIMING_DEADLINE_MISSED",
                                details={
                                    "subscription_send_attempt_monotonic_ns": (
                                        precommit_subscription_sent_ns
                                    ),
                                    "snapshot_deadline_monotonic_ns": (
                                        precommit_schedule.snapshot_deadline_monotonic_ns
                                    ),
                                    "subscription_sent": False,
                                },
                                continuity_id=continuity_id,
                                connection_id=connection_id,
                            )
                            break
                    request_record = writer.append_outbound_request(
                        method="public/subscribe",
                        raw_request_text=request_text,
                        transport="websocket",
                        continuity_id=continuity_id,
                        connection_id=connection_id,
                    )
                    subscription_requests += 1
                    subscription_details: dict[str, object] = {
                        "channels": channels,
                        "request_record_sequence": request_record.record_sequence,
                    }
                    if precommit_schedule is not None:
                        subscription_details.update(
                            {
                                "precommit_index_preroll_started_monotonic_ns": (
                                    precommit_index_preroll_started_ns
                                ),
                                "precommit_snapshot_deadline_monotonic_ns": (
                                    precommit_schedule.snapshot_deadline_monotonic_ns
                                ),
                            }
                        )
                    writer.append_lifecycle(
                        "SUBSCRIPTION_REQUESTED",
                        details=subscription_details,
                        continuity_id=continuity_id,
                        connection_id=connection_id,
                    )
                    await websocket.send(request_text)
                    if use_bounded_receive_pipeline:
                        receive_queue = asyncio.Queue(
                            maxsize=ETH_RECORDER_WEBSOCKET_APPLICATION_QUEUE_CAPACITY
                        )
                        receiver_stop = asyncio.Event()
                        receiver_done = asyncio.Event()
                        receiver_saturated = asyncio.Event()
                        receiver_queue_state_unknown = asyncio.Event()
                        receiver_frame_limit_reached = asyncio.Event()

                        def queued_receive_depth() -> int | None:
                            socket_depth = _queued_websocket_frame_count(websocket)
                            if socket_depth is None:
                                return None
                            pending_depth = int(receiver_pending_frame[0] is not None)
                            return receive_queue.qsize() + socket_depth + pending_depth

                        async def receive_websocket_frames() -> None:
                            nonlocal received_frames, maximum_queue_depth
                            assert receive_queue is not None
                            assert receiver_stop is not None
                            assert receiver_done is not None
                            assert receiver_saturated is not None
                            assert receiver_queue_state_unknown is not None
                            assert receiver_frame_limit_reached is not None
                            assert precommit_schedule is not None
                            try:
                                while not receiver_stop.is_set():
                                    if (
                                        session_max_inbound_frames is not None
                                        and received_frames >= session_max_inbound_frames
                                    ):
                                        receiver_frame_limit_reached.set()
                                        return
                                    receive_deadline_ns = min(
                                        precommit_schedule.outcome_cutoff_monotonic_ns,
                                        int(deadline * 1_000_000_000),
                                    )
                                    remaining_deadline = (
                                        receive_deadline_ns - time.monotonic_ns()
                                    ) / 1_000_000_000
                                    authorization_remaining = (
                                        authorization_expires_at_utc - datetime.now(UTC)
                                    ).total_seconds()
                                    timeout = min(
                                        1.0,
                                        remaining_deadline,
                                        authorization_remaining,
                                    )
                                    if timeout <= 0:
                                        return
                                    try:
                                        raw_frame = await asyncio.wait_for(
                                            websocket.recv(), timeout=timeout
                                        )
                                    except TimeoutError:
                                        continue
                                    frame = _ReceivedWebSocketFrame(
                                        raw_frame=raw_frame,
                                        received_monotonic_ns=time.monotonic_ns(),
                                        received_monotonic_seconds=time.monotonic(),
                                        received_at_utc=datetime.now(UTC),
                                    )
                                    received_frames += 1
                                    receiver_pending_frame[0] = frame
                                    await receive_queue.put(frame)
                                    receiver_pending_frame[0] = None
                                    queue_depth = queued_receive_depth()
                                    if queue_depth is None:
                                        receiver_queue_state_unknown.set()
                                        return
                                    maximum_queue_depth = max(
                                        maximum_queue_depth or 0, queue_depth
                                    )
                                    if (
                                        queue_depth
                                        >= ETH_RECORDER_WEBSOCKET_RECEIVE_QUEUE_BOUND
                                    ):
                                        receiver_saturated.set()
                                        return
                            except asyncio.CancelledError:
                                raise
                            except Exception as exc:
                                receiver_errors.append(exc)
                            finally:
                                receiver_done.set()

                        receiver_task = asyncio.create_task(
                            receive_websocket_frames(),
                            name="ov1-eth-usdc-bounded-websocket-receiver",
                        )
                    ack_confirmed = False
                    stream_started_monotonic = time.monotonic()
                    segment_started_monotonic = stream_started_monotonic
                    while True:
                        if stop_event is not None and stop_event.is_set():
                            stop_reason = "OWNER_STOP"
                            break
                        has_pending_receive = (
                            receive_queue is not None and not receive_queue.empty()
                        )
                        if (
                            not has_pending_receive
                            and receiver_queue_state_unknown is not None
                            and receiver_queue_state_unknown.is_set()
                        ):
                            stop_reason = "RESOURCE_SAFETY"
                            error = "WEBSOCKET_RECEIVE_QUEUE_DEPTH_UNKNOWN"
                            receive_queue_depth_state_at_stop = "UNKNOWN"
                            break
                        if (
                            not has_pending_receive
                            and receiver_frame_limit_reached is not None
                            and receiver_frame_limit_reached.is_set()
                        ):
                            stop_reason = "RESOURCE_SAFETY"
                            error = "WEBSOCKET_INBOUND_FRAME_LIMIT"
                            break
                        time_reason = (
                            None if has_pending_receive else ensure_authority_time()
                        )
                        if time_reason is not None:
                            stop_reason = time_reason
                            break
                        now = time.monotonic()
                        if (
                            not has_pending_receive
                            and precommit_schedule is not None
                            and assess_precommit_deadlines(time.monotonic_ns())
                        ):
                            stop_reason = "PRECOMMIT_FIXED_ENDPOINT_REACHED"
                            break
                        if not has_pending_receive and now >= deadline:
                            if (
                                precommit_schedule is not None
                                and time.monotonic_ns()
                                >= precommit_schedule.outcome_cutoff_monotonic_ns
                            ):
                                assess_precommit_deadlines(
                                    precommit_schedule.outcome_cutoff_monotonic_ns
                                )
                                stop_reason = "PRECOMMIT_FIXED_ENDPOINT_REACHED"
                            elif datetime.now(UTC) >= authorization_expires_at_utc:
                                stop_reason = "AUTHORIZATION_EXPIRED"
                            elif now - started_monotonic >= duration_seconds:
                                stop_reason = "DURATION_ELAPSED"
                            else:
                                stop_reason = "AUTHORIZATION_FINALIZATION_CUTOFF"
                            break
                        if (
                            not has_pending_receive
                            and now - stream_started_monotonic >= 120.0
                            and (not ack_confirmed or len(channel_snapshots) < 2)
                        ):
                            stop_reason = "STARTUP_MARKET_DATA_TIMEOUT"
                            error = "subscription acknowledgement or both initial option snapshots were not observed within 120 seconds"
                            break
                        queue_depth = (
                            queued_receive_depth()
                            if receive_queue is not None
                            else _queued_websocket_frame_count(websocket)
                        )
                        if queue_depth is None and receiver_queue_state_unknown is not None:
                            receiver_queue_state_unknown.set()
                            if receiver_stop is not None:
                                receiver_stop.set()
                            if not has_pending_receive:
                                stop_reason = "RESOURCE_SAFETY"
                                error = "WEBSOCKET_RECEIVE_QUEUE_DEPTH_UNKNOWN"
                                receive_queue_depth_state_at_stop = "UNKNOWN"
                                break
                        if queue_depth is not None:
                            receive_queue_depth_state_at_stop = "KNOWN"
                            maximum_queue_depth = max(maximum_queue_depth or 0, queue_depth)
                            if (
                                queue_depth
                                >= ETH_RECORDER_WEBSOCKET_RECEIVE_QUEUE_BOUND
                                or (
                                    receiver_saturated is not None
                                    and receiver_saturated.is_set()
                                )
                            ):
                                stop_reason = "RESOURCE_SAFETY"
                                error = "WEBSOCKET_RECEIVE_QUEUE_LIMIT"
                                receive_queue_depth_at_stop = queue_depth
                                break
                        if writer.total_bytes_written >= stream_archive_soft_stop_bytes:
                            stop_reason = "RESOURCE_SAFETY"
                            error = "RAW_ARCHIVE_BUDGET"
                            break
                        if writer.raw_record_count >= writer.max_records - 5_000:
                            stop_reason = "RESOURCE_SAFETY"
                            error = "RAW_RECORD_BUDGET"
                            break
                        resource_reason = (
                            await _run_blocking_capture_io(
                                resource_sample, queue_depth=queue_depth
                            )
                            if receive_queue is not None
                            else resource_sample(queue_depth=queue_depth)
                        )
                        if resource_reason is not None:
                            stop_reason = "RESOURCE_SAFETY"
                            error = resource_reason
                            break
                        minimum_receive_timeout = 0.001 if precommit_schedule is not None else 0.05
                        receive_timeout = min(1.0, max(minimum_receive_timeout, deadline - now))
                        if receive_queue is not None:
                            if receiver_done is not None and receiver_done.is_set() and receive_queue.empty():
                                if receiver_errors:
                                    raise receiver_errors[0]
                                continue
                            try:
                                received_frame = await asyncio.wait_for(
                                    receive_queue.get(), timeout=receive_timeout
                                )
                            except TimeoutError:
                                continue
                            raw_frame = received_frame.raw_frame
                            received_monotonic_ns = received_frame.received_monotonic_ns
                            received_monotonic_seconds = (
                                received_frame.received_monotonic_seconds
                            )
                            received_at_utc = received_frame.received_at_utc
                            if received_at_utc >= authorization_expires_at_utc:
                                stop_reason = "AUTHORIZATION_EXPIRED"
                                raw_bytes_for_receipt = (
                                    raw_frame.encode("utf-8")
                                    if isinstance(raw_frame, str)
                                    else bytes(raw_frame)
                                    if isinstance(raw_frame, (bytes, bytearray))
                                    else None
                                )
                                pending_received_frame_sha256 = (
                                    hashlib.sha256(raw_bytes_for_receipt).hexdigest()
                                    if raw_bytes_for_receipt is not None
                                    else None
                                )
                                pending_receive_frames_at_stop = max(
                                    pending_receive_frames_at_stop, 1
                                )
                                receive_queue_depth_at_stop = max(
                                    receive_queue_depth_at_stop or 0,
                                    pending_receive_frames_at_stop,
                                )
                                break
                            if (
                                received_monotonic_ns
                                > precommit_schedule.outcome_cutoff_monotonic_ns
                            ):
                                assess_precommit_deadlines(
                                    precommit_schedule.outcome_cutoff_monotonic_ns
                                )
                                stop_reason = "PRECOMMIT_FIXED_ENDPOINT_REACHED"
                                raw_bytes_for_receipt = (
                                    raw_frame.encode("utf-8")
                                    if isinstance(raw_frame, str)
                                    else bytes(raw_frame)
                                    if isinstance(raw_frame, (bytes, bytearray))
                                    else None
                                )
                                pending_received_frame_sha256 = (
                                    hashlib.sha256(raw_bytes_for_receipt).hexdigest()
                                    if raw_bytes_for_receipt is not None
                                    else None
                                )
                                pending_receive_frames_at_stop = max(
                                    pending_receive_frames_at_stop, 1
                                )
                                receive_queue_depth_at_stop = max(
                                    receive_queue_depth_at_stop or 0,
                                    pending_receive_frames_at_stop,
                                )
                                break
                            now = received_monotonic_seconds
                        else:
                            try:
                                raw_frame = await asyncio.wait_for(
                                    websocket.recv(), timeout=receive_timeout
                                )
                            except TimeoutError:
                                continue
                            if (
                                datetime.now(UTC) >= authorization_expires_at_utc
                                or (
                                    time.monotonic() >= deadline
                                    and precommit_schedule is None
                                )
                            ):
                                if datetime.now(UTC) >= authorization_expires_at_utc:
                                    stop_reason = "AUTHORIZATION_EXPIRED"
                                elif time.monotonic() - started_monotonic >= duration_seconds:
                                    stop_reason = "DURATION_ELAPSED"
                                else:
                                    stop_reason = "AUTHORIZATION_FINALIZATION_CUTOFF"
                                break
                            received_monotonic_ns = (
                                time.monotonic_ns()
                                if precommit_schedule is not None
                                else time.perf_counter_ns()
                            )
                            received_monotonic_seconds = time.monotonic()
                            received_at_utc = datetime.now(UTC)
                            received_frames += 1
                        if precommit_schedule is not None:
                            if received_monotonic_ns > precommit_schedule.t0_monotonic_ns:
                                assess_precommit_deadlines(precommit_schedule.t0_monotonic_ns)
                            if (
                                received_monotonic_ns
                                > precommit_schedule.outcome_cutoff_monotonic_ns
                            ):
                                assess_precommit_deadlines(
                                    precommit_schedule.outcome_cutoff_monotonic_ns
                                )
                                stop_reason = "PRECOMMIT_FIXED_ENDPOINT_REACHED"
                                break
                        if not isinstance(raw_frame, str):
                            writer.append_lifecycle(
                                "INVALID_WEBSOCKET_FRAME",
                                details={"reason": "binary frame is outside the public JSON text feed contract", "payload_sha256": hashlib.sha256(bytes(raw_frame)).hexdigest() if isinstance(raw_frame, bytes) else None},
                                continuity_id=continuity_id,
                                connection_id=connection_id,
                            )
                            raise PublicIntegrationBlocked("Deribit public feed returned a non-text frame")
                        raw_bytes = raw_frame.encode("utf-8")
                        if len(raw_bytes) > MAX_WS_MESSAGE_BYTES:
                            raise PublicIntegrationBlocked("WebSocket frame exceeded the 4 MiB bound")
                        try:
                            parsed = json.loads(raw_frame, parse_float=Decimal, parse_int=int)
                        except (json.JSONDecodeError, InvalidOperation) as exc:
                            raise PublicIntegrationBlocked("WebSocket frame is not valid JSON") from exc
                        if type(parsed) is not dict or parsed.get("jsonrpc") != "2.0":
                            raise PublicIntegrationBlocked("WebSocket frame is not an identified JSON-RPC object")
                        if "id" in parsed:
                            if ack_confirmed:
                                raise PublicIntegrationBlocked("duplicate subscription acknowledgement")
                            try:
                                for reducer in reducers:
                                    reducer.feed(
                                        raw_frame,
                                        received_at_utc=received_at_utc,
                                        received_monotonic_ns=received_monotonic_ns,
                                        expected_request_id=1,
                                    )
                            except EthUsdcBookStreamError:
                                _append_eth_recorder_jsonl(
                                    control_frames_path,
                                    {
                                        "session_id": session_id,
                                        "connection_id": connection_id,
                                        "continuity_id": continuity_id,
                                        "frame_kind": "INVALID_SUBSCRIPTION_ACK",
                                        "received_at_utc": received_at_utc,
                                        "received_monotonic_ns": received_monotonic_ns,
                                        "payload_sha256": hashlib.sha256(raw_bytes).hexdigest(),
                                        "raw_payload_text": raw_frame,
                                    },
                                )
                                raise
                            ack_confirmed = True
                            ack_sha256 = hashlib.sha256(raw_bytes).hexdigest()
                            _append_eth_recorder_jsonl(
                                control_frames_path,
                                {
                                    "session_id": session_id,
                                    "connection_id": connection_id,
                                    "continuity_id": continuity_id,
                                    "frame_kind": "SUBSCRIPTION_ACK",
                                    "received_at_utc": received_at_utc,
                                    "received_monotonic_ns": received_monotonic_ns,
                                    "payload_sha256": ack_sha256,
                                    "raw_payload_text": raw_frame,
                                },
                            )
                            if (
                                precommit_schedule is not None
                                and received_monotonic_ns
                                > precommit_schedule.snapshot_deadline_monotonic_ns
                            ):
                                stop_reason = "PRECOMMIT_PRIMING_DEADLINE_MISSED"
                                error = "subscription acknowledgment arrived after frozen priming deadline"
                                break
                            writer.append_lifecycle(
                                "SUBSCRIPTION_CONFIRMED",
                                details={"channels": channels, "ack_sha256": ack_sha256, "order_independent_exact_set": True},
                                continuity_id=continuity_id,
                                connection_id=connection_id,
                            )
                            continue
                        params = parsed.get("params")
                        if not ack_confirmed:
                            _append_eth_recorder_jsonl(
                                control_frames_path,
                                {
                                    "session_id": session_id,
                                    "connection_id": connection_id,
                                    "continuity_id": continuity_id,
                                    "frame_kind": "NOTIFICATION_BEFORE_ACK",
                                    "received_at_utc": received_at_utc,
                                    "received_monotonic_ns": received_monotonic_ns,
                                    "payload_sha256": hashlib.sha256(raw_bytes).hexdigest(),
                                    "raw_payload_text": raw_frame,
                                },
                            )
                            raise PublicIntegrationBlocked("notification arrived before the exact subscription acknowledgement")
                        if parsed.get("method") != "subscription" or type(params) is not dict:
                            raise PublicIntegrationBlocked("unexpected non-subscription WebSocket message")
                        channel = params.get("channel")
                        if type(channel) is not str or channel not in channels:
                            raise PublicIntegrationBlocked("WebSocket notification channel is missing or unrequested")
                        data = params.get("data")
                        if type(data) is not dict:
                            raise PublicIntegrationBlocked("WebSocket notification body is not an object")
                        instrument_id: str | None = None
                        if channel.startswith("book."):
                            instrument_id = channel.split(".")[1]
                            if data.get("instrument_name") != instrument_id:
                                raise PublicIntegrationBlocked("book channel and payload instrument differ")
                        elif channel.startswith("ticker."):
                            instrument_id = channel.split(".")[1]
                            if data.get("instrument_name") != instrument_id:
                                raise PublicIntegrationBlocked("ticker channel and payload instrument differ")
                            timestamp = data.get("timestamp")
                            if type(timestamp) is not int or not 946_684_800_000 <= timestamp <= 32_503_679_999_999:
                                raise PublicIntegrationBlocked("ticker timestamp is invalid")
                        elif channel == "deribit_price_index.eth_usdc":
                            if data.get("index_name") != "eth_usdc":
                                raise PublicIntegrationBlocked("index notification has an unexpected index identity")
                        else:
                            raise PublicIntegrationBlocked("notification is outside the preregistered ETH_USDC channels")
                        if receive_queue is not None:
                            await _run_blocking_capture_io(
                                writer.append_market_message,
                                raw_payload_text=raw_frame,
                                channel_or_method=channel,
                                transport="websocket",
                                received_time=received_at_utc,
                                continuity_id=continuity_id,
                                connection_id=connection_id,
                                instrument_id=instrument_id,
                                received_monotonic_seconds=received_monotonic_seconds,
                            )
                        else:
                            writer.append_market_message(
                                raw_payload_text=raw_frame,
                                channel_or_method=channel,
                                transport="websocket",
                                received_time=received_at_utc,
                                continuity_id=continuity_id,
                                connection_id=connection_id,
                                instrument_id=instrument_id,
                                received_monotonic_seconds=received_monotonic_seconds,
                            )
                        if channel.startswith("book."):
                            if not isinstance(instrument_id, str):
                                raise PublicIntegrationBlocked("book notification has no instrument identity")
                            if instrument_id in invalidated_book_instruments:
                                raw_only_book_frames[instrument_id] = (
                                    raw_only_book_frames.get(instrument_id, 0) + 1
                                )
                            else:
                                reducer = (
                                    reducers[0]
                                    if instrument_id == call_instrument.instrument_name
                                    else reducers[1]
                                )
                                try:
                                    receipt = reducer.feed(
                                        raw_frame,
                                        received_at_utc=received_at_utc,
                                        received_monotonic_ns=received_monotonic_ns,
                                        expected_request_id=1,
                                    )
                                except EthUsdcBookStreamError as exc:
                                    if exc.code != "EVENT_TIMESTAMP_REGRESSION":
                                        raise
                                    body = data
                                    previous_change_id = reducer.final_change_id
                                    change_id = body.get("change_id")
                                    prev_change_id = body.get("prev_change_id")
                                    reconnect_available = (
                                        reconnect_attempts < session_max_reconnect_attempts
                                    )
                                    anomaly = {
                                        "connection_id": connection_id,
                                        "continuity_id": continuity_id,
                                        "instrument_id": instrument_id,
                                        "reason_code": exc.code,
                                        "last_accepted_venue_timestamp_ms": (
                                            reducer.final_timestamp_ms
                                        ),
                                        "observed_venue_timestamp_ms": body.get("timestamp"),
                                        "last_accepted_change_id": previous_change_id,
                                        "observed_change_id": change_id,
                                        "observed_prev_change_id": prev_change_id,
                                        "sequence_link_matches_last_accepted_change_id": (
                                            type(change_id) is int
                                            and type(prev_change_id) is int
                                            and prev_change_id == previous_change_id
                                            and change_id > prev_change_id
                                        ),
                                        "raw_payload_sha256": hashlib.sha256(raw_bytes).hexdigest(),
                                        "reconstruction_after_event": "RAW_ONLY_NOT_REDUCED",
                                        "trading_actionability": "BLOCKED",
                                        "recovery_action": (
                                            "FORCE_FRESH_SNAPSHOT_RECONNECT"
                                            if reconnect_available
                                            else "RAW_ONLY_RECONNECT_BUDGET_EXHAUSTED"
                                        ),
                                        "recovery_target_continuity_id": (
                                            f"continuity-{connection_attempt + 2:03d}"
                                            if reconnect_available
                                            else None
                                        ),
                                    }
                                    book_timestamp_anomalies.append(anomaly)
                                    invalidated_book_instruments.add(instrument_id)
                                    final_books.pop(instrument_id, None)
                                    writer.append_lifecycle(
                                        "BOOK_RECONSTRUCTION_INVALIDATED",
                                        details=anomaly,
                                        continuity_id=continuity_id,
                                        connection_id=connection_id,
                                    )
                                    if reconnect_available:
                                        # Close this epoch at the anomaly. The next connection must prime from fresh snapshots.
                                        network_failure = "BOOK_TIMESTAMP_REGRESSION_RECOVERY"
                                        break
                                else:
                                    if receipt.accepted and receipt.frame_kind in {"book_snapshot", "book_change"}:
                                        accepted_book_events += 1
                                        if precommit_schedule is not None:
                                            precommit_book_latest_times[instrument_id] = (
                                                received_monotonic_ns
                                            )
                                    if (
                                        source_validation_only
                                        and receipt.accepted
                                        and receipt.frame_kind == "book_change"
                                    ):
                                        accepted_book_changes_by_instrument[instrument_id] = (
                                            accepted_book_changes_by_instrument.get(instrument_id, 0) + 1
                                        )
                                    if receipt.frame_kind == "book_snapshot":
                                        channel_snapshots.add(channel)
                                        snapshot_instruments.add(instrument_id)
                                        if precommit_schedule is not None:
                                            if (
                                                received_monotonic_ns
                                                > precommit_schedule.snapshot_deadline_monotonic_ns
                                            ):
                                                stop_reason = "PRECOMMIT_PRIMING_DEADLINE_MISSED"
                                                error = "book snapshot arrived after frozen priming deadline"
                                                break
                                            precommit_book_snapshot_times[instrument_id] = (
                                                received_monotonic_ns
                                            )
                                        epoch = {
                                            "epoch_id": f"{continuity_id}:{instrument_id}",
                                            "connection_id": connection_id,
                                            "continuity_id": continuity_id,
                                            "instrument_id": instrument_id,
                                            "snapshot_change_id": receipt.change_id,
                                            "snapshot_timestamp_ms": receipt.timestamp_ms,
                                            "reason": (
                                                "FRESH_RECONNECT_SNAPSHOT"
                                                if connection_attempt > 0
                                                else "INITIAL_SNAPSHOT"
                                            ),
                                            "prior_book_state_reused": False,
                                        }
                                        book_observation_epochs.append(epoch)
                                        writer.append_lifecycle(
                                            "BOOK_OBSERVATION_EPOCH_STARTED",
                                            details=epoch,
                                            continuity_id=continuity_id,
                                            connection_id=connection_id,
                                        )
                                    if reducer.book_state is not None:
                                        final_books[instrument_id] = reducer.book_state
                                    if (
                                        source_validation_only
                                        and ack_sha256 is not None
                                        and len(channels) == 6
                                        and len(set(channels)) == 6
                                        and len(snapshot_instruments) == 2
                                        and precommitted_pair is not None
                                        and reducers[0].snapshot_change_id is not None
                                        and reducers[1].snapshot_change_id is not None
                                        and all(
                                            accepted_book_changes_by_instrument.get(
                                                item.instrument_name, 0
                                            ) > 0
                                            for item in (call_instrument, put_instrument)
                                        )
                                        and all(
                                            item.failure_code is None
                                            and item.final_change_id is not None
                                            and item.final_change_id > (item.snapshot_change_id or 0)
                                            for item in reducers[:2]
                                        )
                                    ):
                                        writer.append_lifecycle(
                                            "PRECOMMIT_SOURCE_VALIDATION_COMPLETE",
                                            details={
                                                "exact_six_channel_ack_hash": ack_sha256,
                                                "call_snapshot_change_id": reducers[0].snapshot_change_id,
                                                "put_snapshot_change_id": reducers[1].snapshot_change_id,
                                                "call_final_change_id": reducers[0].final_change_id,
                                                "put_final_change_id": reducers[1].final_change_id,
                                                "accepted_book_changes_by_instrument": dict(
                                                    accepted_book_changes_by_instrument
                                                ),
                                                "research_admission": False,
                                                "trading_actionability": "PARKED",
                                            },
                                            continuity_id=continuity_id,
                                            connection_id=connection_id,
                                        )
                                        stop_reason = "SOURCE_VALIDATION_COMPLETE"
                                        break
                        elif channel == "deribit_price_index.eth_usdc":
                            index_receipt = reducers[2].feed(
                                raw_frame,
                                received_at_utc=received_at_utc,
                                received_monotonic_ns=received_monotonic_ns,
                                expected_request_id=1,
                            )
                            if (
                                precommit_schedule is not None
                                and index_receipt.accepted
                                and index_receipt.frame_kind == "index_price"
                                and index_receipt.timestamp_ms is not None
                                and index_receipt.timestamp_ms % 60_000 == 0
                                and received_monotonic_ns <= precommit_schedule.t0_monotonic_ns
                                and reducers[2].index_price is not None
                            ):
                                from ov1.market.deribit.eth_usdc_precommit import IndexMinutePoint

                                index_price = reducers[2].index_price
                                event_time = datetime.fromtimestamp(
                                    index_price.timestamp_ms / 1_000, tz=UTC
                                )
                                point = IndexMinutePoint(
                                    event_time_utc=event_time,
                                    received_monotonic_ns=received_monotonic_ns,
                                    value=index_price.price_usdc_per_eth,
                                    source_payload_sha256=index_receipt.payload_sha256,
                                    temporal_quality="TEMPORALLY_UNQUALIFIED",
                                )
                                if not any(
                                    prior.event_time_utc == point.event_time_utc
                                    for prior in precommit_index_points
                                ):
                                    precommit_index_points.append(point)
                        elif (
                            precommit_schedule is not None
                            and selected_future is not None
                            and channel == f"ticker.{selected_future.get('instrument_name')}.100ms"
                        ):
                            from ov1.market.deribit.eth_usdc_precommit import (
                                PrecommitSelectionError,
                                future_ticker_evidence_from_result,
                            )

                            try:
                                precommit_future_ticker = future_ticker_evidence_from_result(
                                    data,
                                    future_metadata=selected_future,
                                    expected_expiry_utc=call_instrument.expiry_utc,
                                    received_monotonic_ns=received_monotonic_ns,
                                    source_payload_sha256=hashlib.sha256(raw_bytes).hexdigest(),
                                )
                            except PrecommitSelectionError as exc:
                                _append_eth_recorder_jsonl(
                                    directory / "precommit-source-rejections.jsonl",
                                    {
                                        "session_id": session_id,
                                        "source": "matching_expiry_future_ticker",
                                        "reason": exc.reason_code,
                                        "payload_sha256": hashlib.sha256(raw_bytes).hexdigest(),
                                        "received_monotonic_ns": received_monotonic_ns,
                                    },
                                )
                        if precommit_schedule is not None:
                            assess_precommit_deadlines(received_monotonic_ns)
                        if (
                            ack_sha256 is not None
                            and all(reducer.received_message_count < ETH_RECORDER_REDUCER_ROTATE_MESSAGES for reducer in reducers)
                            and all(reducer.received_payload_bytes < ETH_RECORDER_REDUCER_ROTATE_BYTES for reducer in reducers)
                            and now - segment_started_monotonic < ETH_RECORDER_REDUCER_ROTATE_SECONDS
                        ):
                            continue
                        if len(channel_snapshots) < 2 or ack_sha256 is None:
                            raise PublicIntegrationBlocked("bounded reducer rotation occurred before both book snapshots")
                        prior_books = (reducers[0].book_state, reducers[1].book_state)
                        prior_index = reducers[2].index_price
                        if (
                            any(
                                prior_books[index] is None
                                for index, instrument in enumerate(
                                    (call_instrument, put_instrument)
                                )
                                if instrument.instrument_name not in invalidated_book_instruments
                            )
                            or prior_index is None
                        ):
                            raise PublicIntegrationBlocked("bounded reducer continuation state is incomplete")
                        new_reducer_set = new_reducers()
                        for index in (0, 1):
                            instrument = call_instrument if index == 0 else put_instrument
                            if instrument.instrument_name in invalidated_book_instruments:
                                continue
                            prior_reducer = reducers[index]
                            new_reducer_set[index].seed_continuation(
                                prior_books[index],
                                original_snapshot_change_id=prior_reducer.snapshot_change_id or 0,
                                cumulative_incremental_update_count=prior_reducer.incremental_update_count,
                                first_update_change_id=prior_reducer.first_update_change_id,
                                verified_subscription_ack_sha256=ack_sha256,
                            )
                        new_reducer_set[2].seed_index_continuation(
                            prior_index,
                            verified_subscription_ack_sha256=ack_sha256,
                        )
                        writer.append_lifecycle(
                            "REDUCER_SEGMENT_ROTATED",
                            details={
                                "same_websocket_continuity": True,
                                "snapshot_change_ids": [
                                    None if item is None else item.change_id for item in prior_books
                                ],
                                "index_timestamp_ms": prior_index.timestamp_ms,
                                "ack_sha256": ack_sha256,
                            },
                            continuity_id=continuity_id,
                            connection_id=connection_id,
                        )
                        reducers = new_reducer_set
                        segment_started_monotonic = time.monotonic()
            except EthUsdcBookStreamError as exc:
                protocol_failure = True
                stop_reason = "PUBLIC_CONTRACT"
                error = f"{exc.code}: {str(exc)[:192]}"
            except (PublicIntegrationBlocked, CaptureIntegrityError, ValueError, TypeError) as exc:
                protocol_failure = True
                stop_reason = "PUBLIC_CONTRACT"
                error = f"{type(exc).__name__}: {str(exc)[:192]}"
            except Exception as exc:
                network_failure = f"{type(exc).__name__}: {str(exc)[:192]}"
            finally:
                if receiver_stop is not None:
                    receiver_stop.set()
                if receiver_task is not None:
                    receiver_task.cancel()
                    await asyncio.gather(receiver_task, return_exceptions=True)
                if receive_queue is not None:
                    socket_depth = _queued_websocket_frame_count(websocket)
                    pending_depth = int(receiver_pending_frame[0] is not None)
                    known_pending_depth = receive_queue.qsize() + pending_depth
                    pending_receive_frames_at_stop = max(
                        pending_receive_frames_at_stop,
                        known_pending_depth + (socket_depth or 0),
                    )
                    if socket_depth is None:
                        receive_queue_depth_state_at_stop = "UNKNOWN"
                        receive_queue_depth_at_stop = None
                    else:
                        receive_queue_depth_state_at_stop = "KNOWN"
                        receive_queue_depth_at_stop = max(
                            receive_queue_depth_at_stop or 0,
                            known_pending_depth + socket_depth,
                        )
                    pending_frame = receiver_pending_frame[0]
                    if pending_frame is not None and isinstance(
                        pending_frame.raw_frame, str
                    ):
                        pending_received_frame_sha256 = hashlib.sha256(
                            pending_frame.raw_frame.encode("utf-8")
                        ).hexdigest()
                if connected:
                    connection_duration = max(0.0, time.monotonic() - connection_started)
                    maximum_continuous_connection_seconds = max(
                        maximum_continuous_connection_seconds, connection_duration
                    )
                    writer.append_lifecycle(
                        "CONNECTION_CLOSED"
                        if network_failure is None and not protocol_failure
                        else "DISCONNECTED",
                        details={"reason": "bounded session end" if network_failure is None and not protocol_failure else "transport or protocol termination", "duration_seconds": round(connection_duration, 3)},
                        continuity_id=continuity_id,
                        connection_id=connection_id,
                    )
                elif stop_reason == "NOT_STARTED":
                    writer.append_lifecycle(
                        "CONNECTION_FAILED",
                        details={"reason": network_failure or "connection ended before open"},
                        continuity_id=continuity_id,
                        connection_id=connection_id,
                    )
                if connected and (network_failure is not None or protocol_failure):
                    # A closed connection invalidates every book until the next fresh snapshot.
                    final_books.clear()
                    writer.append_lifecycle(
                        "GAP_DETECTED",
                        details={"reason": network_failure or error or "protocol failure", "sequence_epoch_ended": True},
                        continuity_id=continuity_id,
                        connection_id=connection_id,
                        gap_class="GAP_UNKNOWN",
                    )
                elif not connected and network_failure is not None:
                    writer.append_lifecycle(
                        "GAP_DETECTED",
                        details={"reason": network_failure, "sequence_epoch_ended": True},
                        continuity_id=continuity_id,
                        connection_id=connection_id,
                        gap_class="GAP_UNKNOWN",
                    )
            if protocol_failure:
                break
            if network_failure is None:
                if stop_reason == "NOT_STARTED":
                    stop_reason = "NETWORK"
                    error = "WebSocket connection ended without a bounded stop condition"
                break
            if precommit_schedule is not None:
                stop_reason = "PRECOMMIT_CONNECTION_GAP"
                error = network_failure
                break
            if reconnect_attempts >= session_max_reconnect_attempts:
                stop_reason = "NETWORK"
                error = network_failure
                break
            connection_attempt += 1
            writer.append_lifecycle(
                "CAPTURE_RECONNECT_SCHEDULED",
                details={"next_attempt": connection_attempt + 1, "maximum_reconnects": session_max_reconnect_attempts, "reason": network_failure},
                continuity_id="continuity-000",
            )
            if ensure_authority_time() is not None:
                stop_reason = ensure_authority_time() or "AUTHORIZATION_EXPIRED"
                break
        if stop_reason != "AUTHORIZATION_EXPIRED":
            final_resource_reason = resource_sample(
                force=True,
                queue_depth=maximum_queue_depth,
            )
            if final_resource_reason is not None:
                stop_reason = "RESOURCE_SAFETY"
                error = final_resource_reason
        if source_validation_only:
            source_validation_pass = (
                stop_reason == "SOURCE_VALIDATION_COMPLETE"
                and precommitted_pair is not None
                and ack_sha256 is not None
                and subscription_requests == 1
                and websocket_connections == 1
                and reconnect_attempts == 0
                and len(channels) == 6
                and len(set(channels)) == 6
                and len(snapshot_instruments) == 2
                and len(client.requests) <= ETH_RECORDER_MAX_PUBLIC_REQUESTS
                and all(
                    accepted_book_changes_by_instrument.get(item.instrument_name, 0) > 0
                    for item in (call_instrument, put_instrument)
                )
                and reducers is not None
                and all(
                    item.failure_code is None
                    and item.snapshot_change_id is not None
                    and item.final_change_id is not None
                    and item.final_change_id > item.snapshot_change_id
                    for item in reducers[:2]
                )
                and error is None
            )
            if source_validation_pass:
                source_validation_result = "PASS_SOURCE_SELECTION_ACK_SNAPSHOTS_AND_BOTH_BOOK_SEQUENCE_UPDATES"
                status = "PRECOMMIT_SOURCE_VALIDATION_ONLY_COMPLETE"
            else:
                source_validation_result = "INCOMPLETE_OR_FAILED_CLOSED"
                if error is None:
                    error = (
                        "source validation did not observe a frozen pair, exact six-channel acknowledgment, "
                        "both snapshots, and one contiguous incremental update per option leg"
                    )
                status = (
                    "DATA_RECORDER_PILOT_FAIL"
                    if stop_reason == "PUBLIC_CONTRACT"
                    else "PRECOMMIT_SOURCE_VALIDATION_ONLY_INCOMPLETE"
                )
        elif stop_reason == "PRECOMMIT_FIXED_ENDPOINT_REACHED":
            status = "PRECOMMIT_RESEARCH_READINESS_COMPLETE"
        elif stop_reason == "PRECOMMIT_PRIMING_DEADLINE_MISSED":
            status = "PRECOMMIT_RESEARCH_READINESS_ABSTAINED"
        elif stop_reason == "DURATION_ELAPSED" and len(snapshot_instruments) == 2:
            status = "DATA_RECORDER_PILOT_PASS"
        elif stop_reason == "DURATION_ELAPSED":
            status = "DATA_RECORDER_PILOT_PARTIAL"
            error = error or "capture duration elapsed without initial snapshots for both option books"
        elif stop_reason in {
            "AUTHORIZATION_EXPIRED",
            "AUTHORIZATION_FINALIZATION_CUTOFF",
            "OWNER_STOP",
            "RESOURCE_SAFETY",
            "NETWORK",
            "STARTUP_MARKET_DATA_TIMEOUT",
        }:
            status = "DATA_RECORDER_PILOT_PARTIAL"
        elif stop_reason == "PUBLIC_CONTRACT":
            status = "DATA_RECORDER_PILOT_FAIL"
        else:
            status = "DATA_RECORDER_PILOT_PARTIAL"
    except PublicDataAuthorizationExpired as exc:
        stop_reason = "AUTHORIZATION_EXPIRED"
        status = "DATA_RECORDER_PILOT_PARTIAL"
        error = f"{type(exc).__name__}: {str(exc)[:256]}"
    except (PublicIntegrationBlocked, OSError, TimeoutError, PublicResponseLimitExceeded) as exc:
        stop_reason = "RESOURCE_SAFETY" if "resource" in str(exc).lower() else "NETWORK"
        status = "DATA_RECORDER_PILOT_PARTIAL"
        error = f"{type(exc).__name__}: {str(exc)[:256]}"
    except Exception as exc:
        stop_reason = "CAPTURE_ERROR"
        status = "DATA_RECORDER_PILOT_FAIL"
        error = f"{type(exc).__name__}: {str(exc)[:256]}"
    finally:
        try:
            writer.close_data_admission(
                reason=(
                    "DURATION_ELAPSED"
                    if stop_reason == "DURATION_ELAPSED"
                    else "OWNER_STOP"
                    if stop_reason == "OWNER_STOP"
                    else "CAPTURE_STOP"
                )
            )
            writer.begin_terminalization()
            writer.stop(
                continuity_id="continuity-000",
                details={
                    "mission_id": capture_config["mission_id"],
                    "stop_reason": stop_reason,
                    "status": status,
                    "error": error,
                    "strategy_evaluations": 0,
                    "orders": 0,
                    "fills": 0,
                    "receive_queue_bound": ETH_RECORDER_WEBSOCKET_RECEIVE_QUEUE_BOUND,
                    "receive_queue_depth_at_stop": receive_queue_depth_at_stop,
                    "receive_queue_depth_state_at_stop": receive_queue_depth_state_at_stop,
                    "unprocessed_receive_frames_at_stop": pending_receive_frames_at_stop,
                    "pending_received_frame_sha256": pending_received_frame_sha256,
                },
            )
            writer.seal()
        except Exception as finalization_exc:
            status = "DATA_RECORDER_PILOT_FAIL"
            error = f"finalization {type(finalization_exc).__name__}: {str(finalization_exc)[:192]}"

    capture_ended_monotonic = time.monotonic()
    ended_at_utc = datetime.now(UTC)
    capture_elapsed_seconds = max(0.0, capture_ended_monotonic - started_monotonic)
    journal_state = paper_journal.state()
    paper_fill_order_count = 0
    for order in journal_state.paper_orders:
        if order.filled_quantity > 0:
            paper_fill_order_count += 1
    accounting = {
        "starting_cash_usdc": str(journal_state.initial_cash),
        "final_cash_usdc": str(journal_state.cash_balance),
        "position_quantity": str(journal_state.position_quantity),
        "cost_basis_usdc": str(journal_state.cost_basis),
        "realized_pnl_usdc": str(journal_state.realized_pnl),
        "fees_paid_usdc": str(journal_state.fees_paid),
        "reserved_cash_usdc": str(journal_state.reserved_cash_usdc),
        "aggregate_risk_usdc": str(journal_state.aggregate_risk_exposure_usdc),
        "aggregate_risk_cap_usdc": "5",
        "orders": len(journal_state.paper_orders),
        "paper_fills": paper_fill_order_count,
        "strategy_evaluations": 0,
    }
    if (
        journal_state.initial_cash != Decimal("100")
        or journal_state.cash_balance != Decimal("100")
        or journal_state.position_quantity != 0
        or journal_state.cost_basis != 0
        or journal_state.realized_pnl != 0
        or journal_state.fees_paid != 0
        or journal_state.reserved_cash_usdc != 0
        or journal_state.aggregate_risk_exposure_usdc != 0
        or journal_state.paper_orders
    ):
        status = "DATA_RECORDER_PILOT_FAIL"
        error = "flat paper-account invariant failed"
    runtime_store.save_snapshot(
        {
            "session_id": session_id,
            "runtime_mode": "OBSERVATION_ONLY",
            "normal_strategy_mode": "NO_TRADE",
            "actionability": "PARKED",
            "strategy_evaluations": 0,
            "orders": 0,
            "fills": 0,
            "data_classification": data_classification,
            "experiment_purpose": experiment_purpose,
            "dataset_classification": dataset_classification,
            "stop_reason": stop_reason,
            "updated_at_utc": ended_at_utc.isoformat().replace("+00:00", "Z"),
        },
        RuntimeEvent(
            occurred_at_utc=ended_at_utc.isoformat().replace("+00:00", "Z"),
            level="INFO" if status != "DATA_RECORDER_PILOT_FAIL" else "ERROR",
            kind="ETH_RECORDER_STOPPED",
            message=f"bounded observation-only recorder stopped: {stop_reason}",
        ),
    )

    integrity: dict[str, str] = {}
    manifest_sha256: str | None = None
    try:
        if (directory / "capture-manifest.json").is_file():
            raw_summary = verify_raw_session_stream(directory)
            integrity["raw_capture"] = "PASS"
            stream_report = _eth_recorder_stream_diagnostics(
                directory,
                capture_manifest=raw_summary.capture_manifest,
                call_instrument=call_instrument,
                put_instrument=put_instrument,
                final_books=final_books,
            )
            stream_report["book_reconstruction"] = {
                "timestamp_anomalies": book_timestamp_anomalies,
                "raw_only_book_frames_after_anomaly_by_instrument": dict(
                    sorted(raw_only_book_frames.items())
                ),
                "observation_epochs": book_observation_epochs,
                "anomalous_instrument_actionability": "BLOCKED",
            }
            stream_report["streaming_raw_verification"] = "PASS"
        else:
            stream_report = {
                "streaming_raw_verification": "UNKNOWN",
                "reason": "capture did not produce a sealed raw manifest",
            }
            integrity["raw_capture"] = "UNKNOWN"
        runtime_snapshot = directory / "runtime-safety-snapshot.sqlite"
        paper_snapshot = directory / "paper-journal-snapshot.sqlite"
        integrity["runtime_database"] = _sqlite_integrity_snapshot(
            directory / "runtime-safety.sqlite", runtime_snapshot
        )
        integrity["paper_database"] = _sqlite_integrity_snapshot(
            directory / "paper-journal.sqlite", paper_snapshot
        )
        reopened_runtime_snapshot = RuntimeStore(directory / "runtime-safety.sqlite").load_snapshot()
        if (
            reopened_runtime_snapshot is None
            or reopened_runtime_snapshot.get("session_id") != session_id
            or reopened_runtime_snapshot.get("runtime_mode") != "OBSERVATION_ONLY"
            or reopened_runtime_snapshot.get("normal_strategy_mode") != "NO_TRADE"
            or reopened_runtime_snapshot.get("actionability") != "PARKED"
            or reopened_runtime_snapshot.get("strategy_evaluations") != 0
            or reopened_runtime_snapshot.get("orders") != 0
            or reopened_runtime_snapshot.get("fills") != 0
            or reopened_runtime_snapshot.get("data_classification") != data_classification
            or reopened_runtime_snapshot.get("experiment_purpose") != experiment_purpose
            or reopened_runtime_snapshot.get("dataset_classification") != dataset_classification
        ):
            raise PublicIntegrationBlocked("reopened runtime safety state differs from observation-only contract")
        integrity["runtime_snapshot_reopen"] = "PASS"
        paper_view = PaperJournal.read_only_snapshot(paper_snapshot)
        if (
            paper_view.status != "AVAILABLE"
            or paper_view.state is None
            or paper_view.state.session_id != session_id
            or paper_view.state.initial_cash != Decimal("100")
            or paper_view.state.cash_balance != Decimal("100")
            or paper_view.state.position_quantity != 0
            or paper_view.state.reserved_cash_usdc != 0
            or paper_view.state.aggregate_risk_exposure_usdc != 0
            or paper_view.state.paper_orders
        ):
            raise PublicIntegrationBlocked("reopened paper journal differs from flat no-order contract")
        integrity["paper_journal_replay"] = paper_view.status
    except Exception as exc:
        status = "DATA_RECORDER_PILOT_FAIL"
        error = f"offline verification {type(exc).__name__}: {str(exc)[:192]}"
        stream_report = {"streaming_raw_verification": "FAIL", "reason": error}

    resource_observations: list[dict[str, Any]] = []
    with resources_path.open("r", encoding="utf-8") as resource_stream:
        for line in resource_stream:
            if line.strip():
                resource_observations.append(json.loads(line))
    resource_summary = {
        "initial_process_tree_rss_bytes": int(tree_before["tree_rss_bytes"]),
        "peak_process_tree_rss_bytes": resource_peak_rss,
        "process_rss_limit_bytes": ETH_RECORDER_PROCESS_RSS_BYTES,
        "initial_system_available_ram_bytes": memory_before,
        "minimum_system_available_ram_bytes": resource_minimum_available_ram,
        "initial_free_disk_bytes": disk_before,
        "actual_session_directory_bytes": sum(item.stat().st_size for item in directory.iterdir() if item.is_file()),
        "raw_capture_bytes": writer.total_bytes_written,
        "raw_capture_uncompressed_bytes": writer.uncompressed_bytes_written,
        "raw_capture_compression": "gzip",
        "raw_archive_limit_bytes": archive_limit_bytes,
        "maximum_receive_queue_depth": maximum_queue_depth,
        "receive_queue_bound": ETH_RECORDER_WEBSOCKET_RECEIVE_QUEUE_BOUND,
        "receive_queue_depth_at_stop": receive_queue_depth_at_stop,
        "receive_queue_depth_state_at_stop": receive_queue_depth_state_at_stop,
        "unprocessed_receive_frames_at_stop": pending_receive_frames_at_stop,
        "resource_samples": len(resource_observations),
        "process_tree_cpu_seconds_observed": resource_observations[-1]["process_tree_cpu_seconds"] if resource_observations else None,
        "process_tree_cpu_seconds_since_first_sample": sum(
            float(item.get("process_tree_cpu_delta_seconds", 0.0))
            for item in resource_observations
        ),
        "recovery_scope": "new RuntimeStore and read-only PaperJournal objects reopened after capture; not an OS process restart",
    }
    report = {
        "mission_id": capture_config["mission_id"],
        "session_id": session_id,
        "status": status,
        "stop_reason": stop_reason,
        "source_validation_only": source_validation_only,
        "source_validation_result": source_validation_result,
        "accepted_book_changes_by_instrument": dict(accepted_book_changes_by_instrument),
        "error": error,
        "started_at_utc": started_at_utc,
        "ended_at_utc": ended_at_utc,
        "elapsed_seconds": capture_elapsed_seconds,
        "post_capture_verification_seconds": round(
            max(0.0, time.monotonic() - capture_ended_monotonic), 3
        ),
        "authorization": {
            "mode": "TEST_FIXTURE_ONLY" if fixture_transport_mode else "OWNER_APPROVED",
            "approved_at_utc": None if fixture_transport_mode else approved_at_utc,
            "expires_at_utc": authorization_expires_at_utc,
            "approval_reference": approval_reference,
            "stopped_before_or_at_expiry": datetime.now(UTC) >= authorization_expires_at_utc or stop_reason == "AUTHORIZATION_EXPIRED",
        },
        "network": {
            "public_rest_request_attempts": len(client.requests),
            "public_rest_request_limit": ETH_RECORDER_MAX_PUBLIC_REQUESTS,
            "websocket_connections_opened": websocket_connections,
            "websocket_reconnect_attempts": reconnect_attempts,
            "websocket_subscription_requests": subscription_requests,
            "websocket_frames_received": received_frames,
            "websocket_frame_limit": session_max_inbound_frames,
            "accepted_book_events": accepted_book_events,
            "channels": channels,
        },
        "selected_instruments": [item for item in (getattr(call_instrument, "instrument_name", None), getattr(put_instrument, "instrument_name", None)) if item],
        "matching_expiry_future": selected_future.get("instrument_name") if selected_future else None,
        "classification": data_classification,
        "purpose": experiment_purpose,
        "dataset_classification": dataset_classification,
        "alpha_admission": "PROHIBITED",
        "strategy_mode": "NO_TRADE",
        "strategy_actionability": "PARKED",
        "strategy_evaluations": 0,
        "paper_orders": 0,
        "exchange_orders": 0,
        "fills": 0,
        "accounting": accounting,
        "resources": resource_summary,
        "integrity": integrity,
        "diagnostics": stream_report,
        "research_observation_complete": False if source_validation_only else None,
        "t0_or_fixed_horizon_assessed": False if source_validation_only else None,
    }
    _write_eth_recorder_json(directory / "diagnostics-report.json", report)
    _write_eth_recorder_json(
        directory / "final-receipt.json",
        {
            "session_id": session_id,
            "mission_id": capture_config["mission_id"],
            "status": status,
            "stop_reason": stop_reason,
            "source_validation_only": source_validation_only,
            "source_validation_result": source_validation_result,
            "research_observation_complete": False if source_validation_only else None,
            "data_classification": data_classification,
            "experiment_purpose": experiment_purpose,
            "dataset_classification": dataset_classification,
            "strategy_actionability": "PARKED",
            "started_at_utc": started_at_utc,
            "ended_at_utc": ended_at_utc,
            "public_rest_request_attempts": len(client.requests),
            "websocket_connections_opened": websocket_connections,
            "websocket_reconnect_attempts": reconnect_attempts,
            "subscription_requests": subscription_requests,
            "strategy_evaluations": 0,
            "orders": 0,
            "fills": 0,
            "accounting": accounting,
            "error": error,
            "sha256_manifest_file": "sha256-manifest.json",
        },
    )
    integrity_manifest: dict[str, Any] = {
        "session_id": session_id,
        "algorithm": "SHA-256",
        "files": [
            {
                "file": item.name,
                "size_bytes": item.stat().st_size,
                "sha256": _sha256_file(item),
            }
            for item in sorted(directory.iterdir(), key=lambda path: path.name)
            if item.is_file() and item.name != "sha256-manifest.json"
        ],
    }
    _write_eth_recorder_json(directory / "sha256-manifest.json", integrity_manifest)
    for item in integrity_manifest["files"]:
        path = directory / str(item["file"])
        if path.stat().st_size != item["size_bytes"] or _sha256_file(path) != item["sha256"]:
            status = "DATA_RECORDER_PILOT_FAIL"
            error = f"SHA-256 manifest verification failed for {path.name}"
            break
    manifest_sha256 = _sha256_file(directory / "sha256-manifest.json")
    return EthUsdcRecorderOutcome(
        status=status,
        session_directory=directory,
        session_id=session_id,
        manifest_sha256=manifest_sha256,
        elapsed_seconds=capture_elapsed_seconds,
        public_request_attempts=len(client.requests),
        websocket_connections=websocket_connections,
        reconnect_attempts=reconnect_attempts,
        raw_archive_bytes=sum(item.stat().st_size for item in directory.iterdir() if item.is_file()),
        stop_reason=stop_reason,
        error=error,
        selected_instruments=tuple(
            item
            for item in (
                getattr(call_instrument, "instrument_name", None),
                getattr(put_instrument, "instrument_name", None),
            )
            if isinstance(item, str)
        ),
    )


def capture_public_eth_usdc_recorder_session_sync(**kwargs: Any) -> EthUsdcRecorderOutcome:
    return asyncio.run(capture_public_eth_usdc_recorder_session(**kwargs))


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
    persist_frame_envelopes: bool = False,
    allow_reconnect: bool = True,
    max_queue_size: int = 32,
    clock_utc: Callable[[], datetime] | None = None,
    clock_monotonic: Callable[[], float] | None = None,
) -> tuple[bool, bool, str | None]:
    if s2_prearm_gate is not None or s2_phase_runtime is not None:
        _block_s2_capture_without_trusted_authority()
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
                        if not isinstance(result, list) or set(result) != set(channels):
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
    _block_s2_capture_without_trusted_authority()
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
    _block_s2_capture_without_trusted_authority()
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
