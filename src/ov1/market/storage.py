from __future__ import annotations

import gzip
import hashlib
import json
import math
import os
import re
import time
import zlib
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from ov1.market.data import (
    DERIVATIVE_PRODUCT_SCOPE,
    ETH_OPTION_PRODUCT_SCOPE,
    ETH_RAW_PIPELINE_VERSION,
    MANIFEST_SCHEMA_VERSION_V2,
    NORMALIZER_VERSION_V2,
    OPTION_PRODUCT_SCOPE,
    PUBLIC_DERIBIT_METHOD_ALLOWLIST,
    ArtifactRef,
    CaptureFinalizationMetadata,
    CaptureManifest,
    CausalOrderViolation,
    ContinuityLifecycleValidator,
    ContinuityLifecycleViolation,
    RawCaptureRecord,
    canonical_json,
    channel_matches_product_scope,
    is_allowlisted_public_channel,
    is_eth_usdc_instrument_id,
    require_utc,
    sha256_text,
    utc_from_epoch_ms,
    validate_capture_request_params,
    validate_causal_order,
)
from ov1.market.data import (
    CaptureIntegrityError as CaptureIntegrityError,
)

_SESSION_ID = re.compile(r"^[A-Za-z0-9_-]{8,80}$")
_MAX_RECORD_BYTES = 24 * 1024 * 1024
_MAX_SESSION_BYTES = 512 * 1024 * 1024


def open_raw_capture_artifact(path: Path) -> Any:
    """Open canonical JSONL from an uncompressed or gzip raw artifact."""
    if path.name.endswith(".jsonl.gz"):
        return gzip.open(path, "rb")
    return path.open("rb")


def iter_raw_capture_artifact_lines(path: Path) -> Iterator[bytes]:
    """Read canonical JSONL lines from an uncompressed or gzip raw artifact."""
    with open_raw_capture_artifact(path) as stream:
        yield from stream


def _raw_chunk_files(directory: Path) -> set[str]:
    return {
        path.name
        for pattern in ("chunk-*.jsonl", "chunk-*.jsonl.gz")
        for path in directory.glob(pattern)
    }


def _sha256_path(path: Path) -> str:
    hasher = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            hasher.update(block)
    return hasher.hexdigest()


def _new_gzip_compressor() -> Any:
    return zlib.compressobj(
        level=6,
        method=zlib.DEFLATED,
        wbits=zlib.MAX_WBITS | 16,
        memLevel=8,
        strategy=zlib.Z_DEFAULT_STRATEGY,
    )


@dataclass(frozen=True, slots=True)
class VerifiedSession:
    directory: Path
    capture_manifest: CaptureManifest
    records: tuple[RawCaptureRecord, ...]
    artifact_hash_by_sequence: Mapping[int, tuple[str, str]]


@dataclass(frozen=True, slots=True)
class RawSessionStreamSummary:
    """Bounded-memory verification facts for a sealed capture session."""

    directory: Path
    capture_manifest: CaptureManifest
    first_records: tuple[RawCaptureRecord, ...]
    record_count: int
    market_message_count: int
    lifecycle_event_count: int
    instrument_ids: tuple[str, ...]
    gap_count: int
    unknown_gap_count: int
    disconnect_count: int
    reconnect_count: int
    last_record_sequence: int
    gap_record_sequences: tuple[int, ...]
    unknown_gap_record_sequences: tuple[int, ...]
    capture_stop_details: dict[str, Any]


_MAX_STREAMING_GAP_EVENTS = 8192


class CaptureAdmissionClosed(TimeoutError):
    """A market message reached the writer after its configured authority ended."""

    def __init__(self, elapsed_seconds: float) -> None:
        self.elapsed_seconds = elapsed_seconds
        super().__init__("market-data admission deadline has closed")


def _iter_verified_raw_records(
    directory: Path,
    manifest: CaptureManifest,
    *,
    progress_callback: Callable[[str, int, int], None] | None = None,
) -> Any:
    expected_sequence = 1
    for artifact in manifest.raw_artifacts:
        path = directory / artifact.file_name
        hasher = hashlib.sha256()
        stored_sha256: str | None = None
        count = 0
        first_sequence: int | None = None
        last_sequence: int | None = None
        try:
            if artifact.file_name.endswith(".jsonl.gz"):
                stored_sha256 = _sha256_path(path)
            for line_number, line in enumerate(iter_raw_capture_artifact_lines(path), start=1):
                if stored_sha256 is None:
                    hasher.update(line)
                if not line.endswith(b"\n"):
                    raise CaptureIntegrityError(
                        f"sealed raw chunk {artifact.file_name} is truncated"
                    )
                body = line[:-1]
                try:
                    json.loads(
                        body.decode("utf-8"),
                        object_pairs_hook=_strict_object,
                        parse_constant=_reject_json_constant,
                    )
                    record = RawCaptureRecord.model_validate_json(body)
                except (
                    UnicodeError,
                    json.JSONDecodeError,
                    ValidationError,
                    CaptureIntegrityError,
                ) as exc:
                    raise CaptureIntegrityError(
                        f"invalid raw record in {artifact.file_name} line {line_number}: {exc}"
                    ) from exc
                if canonical_json(record).encode("utf-8") + b"\n" != line:
                    raise CaptureIntegrityError(
                        f"noncanonical raw record at {artifact.file_name}:{line_number}"
                    )
                if record.record_sequence != expected_sequence:
                    raise CaptureIntegrityError(
                        "raw record sequences contain a duplicate, omission, or reordering"
                    )
                if record.capture_session_id != manifest.capture_session_id:
                    raise CaptureIntegrityError("raw record belongs to a different session")
                count += 1
                first_sequence = (
                    record.record_sequence if first_sequence is None else first_sequence
                )
                last_sequence = record.record_sequence
                expected_sequence += 1
                if progress_callback is not None:
                    progress_callback(artifact.file_name, len(line), 1)
                yield artifact, record
        except (OSError, EOFError, zlib.error) as exc:
            raise CaptureIntegrityError(
                f"cannot read raw chunk {artifact.file_name}: {exc}"
            ) from exc
        actual_sha256 = stored_sha256 or hasher.hexdigest()
        if actual_sha256 != artifact.sha256:
            raise CaptureIntegrityError(f"raw artifact hash mismatch: {artifact.file_name}")
        if count != artifact.record_count:
            raise CaptureIntegrityError(f"record count mismatch in {artifact.file_name}")
        if (
            count == 0
            or first_sequence != artifact.first_record_sequence
            or last_sequence != artifact.last_record_sequence
        ):
            raise CaptureIntegrityError(f"sequence bounds mismatch in {artifact.file_name}")


def verify_raw_session_stream(
    directory: Path,
    *,
    resource_callback: Callable[[], str | None] | None = None,
    progress_callback: Callable[[str, int, int], None] | None = None,
    _candidate_manifest: CaptureManifest | None = None,
) -> RawSessionStreamSummary:
    """Verify a sealed session without retaining its history in process memory."""
    directory = directory.resolve()
    partials = sorted(directory.glob("*.partial"))
    temporary = sorted(directory.glob("*.tmp"))
    if partials or temporary:
        names = ", ".join(path.name for path in partials + temporary)
        raise CaptureIntegrityError(f"session contains unsealed or temporary artifacts: {names}")
    manifest_path = directory / "capture-manifest.json"
    if _candidate_manifest is None:
        _read_json(manifest_path)
        try:
            manifest = CaptureManifest.model_validate_json(manifest_path.read_bytes())
        except ValidationError as exc:
            raise CaptureIntegrityError(f"capture manifest failed validation: {exc}") from exc
    else:
        if manifest_path.exists():
            raise CaptureIntegrityError(
                "candidate verification cannot replace an existing manifest"
            )
        manifest = _candidate_manifest
    if manifest.capture_session_id != directory.name:
        raise CaptureIntegrityError("capture manifest session ID does not match directory")
    actual_files = _raw_chunk_files(directory)
    expected_files = {artifact.file_name for artifact in manifest.raw_artifacts}
    if actual_files != expected_files:
        raise CaptureIntegrityError("raw chunk set does not match the sealed manifest")

    lifecycle = ContinuityLifecycleValidator()
    first_records: list[RawCaptureRecord] = []
    lifecycle_counts: dict[str, int] = {}
    channel_scope = set(manifest.source_channels)
    native_gaps: dict[tuple[Any, ...], list[int]] = {}
    trade_gaps: dict[tuple[Any, ...], list[int]] = {}
    unknown_gaps: dict[int, tuple[str | None, str | None]] = {}
    closed_gaps: set[int] = set()
    previous_native: dict[tuple[str, str, str], int] = {}
    previous_native_record_sequence: dict[tuple[str, str, str], int] = {}
    previous_trade: dict[tuple[str, str, str], int] = {}
    previous_trade_record_sequence: dict[tuple[str, str, str], int] = {}
    market_count = 0
    lifecycle_count = 0
    gap_count = 0
    unknown_gap_count = 0
    gap_record_sequences: list[int] = []
    unknown_gap_record_sequences: list[int] = []
    disconnect_count = 0
    reconnect_count = 0
    instrument_ids: set[str] = set()
    time_min: datetime | None = None
    time_max: datetime | None = None
    previous_record: RawCaptureRecord | None = None
    capture_stop_details: dict[str, Any] = {}
    timed_market_count = 0
    prior_connection_boundary = False
    requires_unknown_gap = False

    def has_gap(
        index: dict[tuple[Any, ...], list[int]], key: tuple[Any, ...], lower: int, upper: int
    ) -> bool:
        return any(lower < candidate < upper for candidate in index.get(key, ()))

    for verified_count, (_artifact, record) in enumerate(
        _iter_verified_raw_records(
            directory,
            manifest,
            progress_callback=progress_callback,
        ),
        start=1,
    ):
        if resource_callback is not None and verified_count % 1024 == 0:
            resource_failure = resource_callback()
            if resource_failure is not None:
                raise CaptureIntegrityError(
                    f"resource guard stopped raw verification: {resource_failure}"
                )
        lifecycle.accept(record)
        if len(first_records) < 64:
            first_records.append(record)
        if record.instrument_id is not None:
            instrument_ids.add(record.instrument_id)
        if requires_unknown_gap:
            if record.lifecycle_kind != "GAP_DETECTED" or record.gap_class != "GAP_UNKNOWN":
                raise CaptureIntegrityError(
                    "connection interruption is not followed by GAP_UNKNOWN"
                )
            requires_unknown_gap = False
        if record.lifecycle_kind in {"DISCONNECTED", "CONNECTION_FAILED"}:
            requires_unknown_gap = True
            prior_connection_boundary = True
        elif record.lifecycle_kind == "RECONNECTED":
            if not prior_connection_boundary:
                raise CaptureIntegrityError("reconnect lacks a preceding connection boundary")
            reconnect_count += 1

        if record.record_type == "market_data":
            market_count += 1
            finalization = manifest.finalization_metadata
            if (
                finalization is not None
                and finalization.data_admission_end_elapsed_seconds is not None
            ):
                offset = record.market_data_admission_elapsed_seconds
                if (
                    offset is None
                    or offset >= finalization.target_duration_seconds
                    or offset >= finalization.data_admission_end_elapsed_seconds
                ):
                    raise CaptureIntegrityError(
                        "market data lacks a strictly within-bound admission offset"
                    )
                timed_market_count += 1
            if (
                record.channel_or_method not in PUBLIC_DERIBIT_METHOD_ALLOWLIST
                and record.channel_or_method
                not in {"heartbeat.heartbeat", "heartbeat.test_request"}
                and record.channel_or_method not in channel_scope
            ):
                raise CaptureIntegrityError("raw record channel is absent from the sealed manifest")
            observed = record.available_to_strategy_time
            if observed is not None:
                time_min = observed if time_min is None else min(time_min, observed)
                time_max = observed if time_max is None else max(time_max, observed)
            source_key = (
                record.continuity_id,
                record.channel_or_method,
                record.instrument_id or "",
            )
            if record.native_change_id is not None:
                previous = previous_native.get(source_key)
                prior_sequence = previous_native_record_sequence.get(source_key, 0)
                expected_class: str | None = None
                first_missing: int | None = None
                last_missing: int | None = None
                if previous is not None:
                    if record.native_change_id <= previous:
                        expected_class = "GAP_UNKNOWN"
                    elif (
                        record.native_prev_change_id is not None
                        and record.native_prev_change_id != previous
                    ):
                        # A predecessor mismatch is evidence of an integrity
                        # problem, but does not prove exact missing numeric IDs.
                        expected_class = "GAP_UNKNOWN"
                if expected_class is not None:
                    key = (
                        record.continuity_id,
                        record.connection_id,
                        record.instrument_id,
                        record.channel_or_method,
                        previous,
                        record.native_change_id,
                        expected_class,
                        first_missing,
                        last_missing,
                    )
                    if not has_gap(native_gaps, key, prior_sequence, record.record_sequence):
                        raise CaptureIntegrityError(
                            "native sequence discontinuity lacks its matching gap evidence"
                        )
                previous_native[source_key] = record.native_change_id
                previous_native_record_sequence[source_key] = record.record_sequence
            if record.native_sequence_values:
                previous = previous_trade.get(source_key)
                prior_sequence = previous_trade_record_sequence.get(source_key, 0)
                for sequence in record.native_sequence_values:
                    expected_class = None
                    first_missing = None
                    last_missing = None
                    if previous is not None:
                        if sequence <= previous:
                            expected_class = "GAP_UNKNOWN"
                        elif sequence > previous + 1:
                            expected_class = "GAP_EXACT"
                            first_missing = previous + 1
                            last_missing = sequence - 1
                    if expected_class is not None:
                        key = (
                            record.continuity_id,
                            record.connection_id,
                            record.instrument_id,
                            record.channel_or_method,
                            previous,
                            sequence,
                            expected_class,
                            first_missing,
                            last_missing,
                        )
                        if not has_gap(trade_gaps, key, prior_sequence, record.record_sequence):
                            raise CaptureIntegrityError(
                                "trade sequence discontinuity lacks matching gap evidence"
                            )
                    previous = sequence
                previous_trade[source_key] = record.native_sequence_values[-1]
                previous_trade_record_sequence[source_key] = record.record_sequence
        else:
            lifecycle_count += 1
            assert record.lifecycle_kind is not None
            lifecycle_counts[record.lifecycle_kind] = (
                lifecycle_counts.get(record.lifecycle_kind, 0) + 1
            )
            if record.lifecycle_kind == "CAPTURE_STOPPED":
                try:
                    payload = json.loads(
                        record.raw_payload_text,
                        object_pairs_hook=_strict_object,
                        parse_constant=_reject_json_constant,
                    )
                except (json.JSONDecodeError, CaptureIntegrityError) as exc:
                    raise CaptureIntegrityError(
                        "capture stop lifecycle details are invalid"
                    ) from exc
                details = payload.get("details", {}) if isinstance(payload, dict) else {}
                if not isinstance(details, dict):
                    raise CaptureIntegrityError("capture stop lifecycle details must be an object")
                capture_stop_details = details
            if record.lifecycle_kind == "GAP_DETECTED":
                gap_count += 1
                gap_record_sequences.append(record.record_sequence)
                if record.gap_class == "GAP_UNKNOWN":
                    unknown_gap_count += 1
                    unknown_gap_record_sequences.append(record.record_sequence)
                    unknown_gaps[record.record_sequence] = (record.connection_id, record.gap_class)
                try:
                    payload = json.loads(
                        record.raw_payload_text,
                        object_pairs_hook=_strict_object,
                        parse_constant=_reject_json_constant,
                    )
                except (json.JSONDecodeError, CaptureIntegrityError) as exc:
                    raise CaptureIntegrityError("gap event has invalid lifecycle details") from exc
                details = payload.get("details", {}) if isinstance(payload, dict) else {}
                if isinstance(details, dict) and isinstance(details.get("affected_channel"), str):
                    channel = details["affected_channel"]
                    if details.get("sequence_type") == "trade_seq":
                        previous_id = details.get("previous_trade_sequence")
                        observed_id = details.get("observed_trade_sequence")
                        if (
                            isinstance(previous_id, int)
                            and not isinstance(previous_id, bool)
                            and isinstance(observed_id, int)
                            and not isinstance(observed_id, bool)
                        ):
                            key = (
                                record.continuity_id,
                                record.connection_id,
                                record.instrument_id,
                                channel,
                                previous_id,
                                observed_id,
                                record.gap_class,
                                record.gap_first_missing_id,
                                record.gap_last_missing_id,
                            )
                            trade_gaps.setdefault(key, []).append(record.record_sequence)
                    else:
                        previous_id = details.get(
                            "previous_observed_change_id", details.get("previous_change_id")
                        )
                        observed_id = details.get("observed_change_id")
                        if (
                            isinstance(previous_id, int)
                            and not isinstance(previous_id, bool)
                            and isinstance(observed_id, int)
                            and not isinstance(observed_id, bool)
                        ):
                            key = (
                                record.continuity_id,
                                record.connection_id,
                                record.instrument_id,
                                channel,
                                previous_id,
                                observed_id,
                                record.gap_class,
                                record.gap_first_missing_id,
                                record.gap_last_missing_id,
                            )
                            native_gaps.setdefault(key, []).append(record.record_sequence)
                if gap_count > _MAX_STREAMING_GAP_EVENTS:
                    raise CaptureIntegrityError("session exceeds the bounded lifecycle gap index")
            elif record.lifecycle_kind == "GAP_CLOSED":
                try:
                    payload = json.loads(
                        record.raw_payload_text,
                        object_pairs_hook=_strict_object,
                        parse_constant=_reject_json_constant,
                    )
                    details = payload.get("details", {}) if isinstance(payload, dict) else {}
                    gap_sequence = (
                        details.get("gap_record_sequence") if isinstance(details, dict) else None
                    )
                    prior_connection = (
                        details.get("gap_connection_id") if isinstance(details, dict) else None
                    )
                    resumed_connection = (
                        details.get("resumed_connection_id") if isinstance(details, dict) else None
                    )
                except (json.JSONDecodeError, CaptureIntegrityError) as exc:
                    raise CaptureIntegrityError("gap closure event has invalid details") from exc
                gap_fact = unknown_gaps.get(gap_sequence) if isinstance(gap_sequence, int) else None
                if (
                    isinstance(gap_sequence, bool)
                    or not isinstance(gap_sequence, int)
                    or gap_fact is None
                    or gap_fact[0] != prior_connection
                    or record.connection_id != resumed_connection
                    or gap_sequence in closed_gaps
                    or gap_sequence >= record.record_sequence
                ):
                    raise CaptureIntegrityError(
                        "gap closure does not match a unique earlier unknown gap"
                    )
                closed_gaps.add(gap_sequence)
            elif record.lifecycle_kind == "DISCONNECTED":
                disconnect_count += 1
            elif record.lifecycle_kind == "PUBLIC_REQUEST_SENT" and record.transport in {
                "https",
                "websocket",
            }:
                try:
                    request = json.loads(
                        record.raw_payload_text,
                        object_pairs_hook=_strict_object,
                        parse_constant=_reject_json_constant,
                    )
                except (json.JSONDecodeError, CaptureIntegrityError) as exc:
                    raise CaptureIntegrityError(
                        "stored outbound request is not strict JSON"
                    ) from exc
                if (
                    not isinstance(request, dict)
                    or set(request) != {"jsonrpc", "id", "method", "params"}
                    or request.get("jsonrpc") != "2.0"
                    or isinstance(request.get("id"), bool)
                    or not isinstance(request.get("id"), int)
                    or request.get("method") != record.channel_or_method
                    or record.channel_or_method not in manifest.source_methods
                ):
                    raise CaptureIntegrityError(
                        "stored outbound request exceeds the sealed method scope"
                    )
                try:
                    validate_capture_request_params(
                        record.channel_or_method,
                        request.get("params"),
                        manifest.source_channels,
                        product_scope=manifest.product_scope,
                    )
                except ValueError as exc:
                    raise CaptureIntegrityError(
                        "stored outbound request exceeds the sealed scope"
                    ) from exc
        previous_record = record

    lifecycle.finish()
    if requires_unknown_gap:
        raise CaptureIntegrityError("connection interruption is missing its gap record")
    if previous_record is None or previous_record.lifecycle_kind != "SESSION_SEAL_REQUESTED":
        raise CaptureIntegrityError("session seal request is not the final raw record")
    if previous_record.record_sequence != manifest.record_count:
        raise CaptureIntegrityError("manifest total record count mismatch")
    for required_kind in ("SESSION_STARTED", "CAPTURE_STOPPED", "SESSION_SEAL_REQUESTED"):
        if lifecycle_counts.get(required_kind, 0) != 1:
            raise CaptureIntegrityError(f"session lacks a unique {required_kind} lifecycle event")
    if not first_records or first_records[0].lifecycle_kind != "SESSION_STARTED":
        raise CaptureIntegrityError("session start is not the first raw record")
    if lifecycle_counts.get("CAPTURE_STOPPED") != 1 or manifest.record_count < 2:
        raise CaptureIntegrityError("capture stop lifecycle event is missing")
    if (
        market_count != manifest.market_message_count
        or lifecycle_count != manifest.lifecycle_event_count
        or gap_count != manifest.gap_count
        or unknown_gap_count != manifest.unknown_gap_count
        or disconnect_count != manifest.disconnect_count
        or reconnect_count != manifest.reconnect_count
    ):
        raise CaptureIntegrityError("manifest message, lifecycle, or gap summary mismatch")
    expected_time_bounds = (
        (time_min, time_max) if time_min is not None and time_max is not None else None
    )
    if manifest.time_bounds != expected_time_bounds:
        raise CaptureIntegrityError("manifest market-data time bounds mismatch")
    finalization = manifest.finalization_metadata
    if finalization is not None:
        if (
            finalization.last_sequence != manifest.record_count
            or finalization.gap_record_sequences != tuple(gap_record_sequences)
            or finalization.unknown_gap_record_sequences != tuple(unknown_gap_record_sequences)
        ):
            raise CaptureIntegrityError("manifest finalization cursor or gap identities mismatch")
        if finalization.data_admission_end_elapsed_seconds is not None:
            if timed_market_count != market_count:
                raise CaptureIntegrityError("not every market record has admission timing")
            expected_phase_details = {
                "data_admission_end_at_utc": (
                    finalization.data_admission_end_at_utc.isoformat().replace("+00:00", "Z")
                    if finalization.data_admission_end_at_utc is not None
                    else None
                ),
                "data_admission_end_elapsed_seconds": format(
                    finalization.data_admission_end_elapsed_seconds, ".17g"
                ),
                "data_admission_closed_at_utc": (
                    finalization.data_admission_closed_at_utc.isoformat().replace("+00:00", "Z")
                    if finalization.data_admission_closed_at_utc is not None
                    else None
                ),
                "data_admission_closed_elapsed_seconds": format(
                    finalization.data_admission_closed_elapsed_seconds, ".17g"
                ),
                "process_capture_stop_at_utc": (
                    finalization.process_capture_stop_at_utc.isoformat().replace("+00:00", "Z")
                    if finalization.process_capture_stop_at_utc is not None
                    else None
                ),
                "process_capture_stop_elapsed_seconds": format(
                    finalization.process_capture_stop_elapsed_seconds, ".17g"
                ),
                "data_admission_close_reason": finalization.data_admission_close_reason,
                "late_market_data_rejections": finalization.late_market_data_rejections,
            }
            if any(
                capture_stop_details.get(key) != value
                for key, value in expected_phase_details.items()
            ):
                raise CaptureIntegrityError(
                    "capture stop event disagrees with measured phase timing"
                )
        expected_stop_details = {
            "requested_duration_seconds": finalization.target_duration_seconds,
            "actual_duration_seconds": format(finalization.actual_duration_seconds, ".6f"),
            "completion_state": finalization.completion_state,
            "stop_reason": finalization.stop_reason,
            "last_sequence": manifest.record_count,
            "gap_record_sequences": list(finalization.gap_record_sequences),
            "unknown_gap_record_sequences": list(finalization.unknown_gap_record_sequences),
            "gap_sequence_list_complete": finalization.gap_sequence_list_complete,
        }
        if any(
            capture_stop_details.get(key) != value for key, value in expected_stop_details.items()
        ):
            raise CaptureIntegrityError("capture stop event disagrees with manifest finalization")
    return RawSessionStreamSummary(
        directory=directory,
        capture_manifest=manifest,
        first_records=tuple(first_records),
        record_count=manifest.record_count,
        market_message_count=market_count,
        lifecycle_event_count=lifecycle_count,
        instrument_ids=tuple(sorted(instrument_ids)),
        gap_count=gap_count,
        unknown_gap_count=unknown_gap_count,
        disconnect_count=disconnect_count,
        reconnect_count=reconnect_count,
        last_record_sequence=manifest.record_count,
        gap_record_sequences=tuple(gap_record_sequences),
        unknown_gap_record_sequences=tuple(unknown_gap_record_sequences),
        capture_stop_details=capture_stop_details,
    )


def _strict_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise CaptureIntegrityError(f"duplicate JSON key: {key}")
        result[key] = value
    return result


def _reject_json_constant(value: str) -> None:
    raise CaptureIntegrityError(f"invalid JSON numeric constant: {value}")


def _read_json(path: Path) -> Any:
    try:
        return json.loads(
            path.read_text(encoding="utf-8"),
            object_pairs_hook=_strict_object,
            parse_constant=_reject_json_constant,
        )
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise CaptureIntegrityError(f"cannot read valid JSON from {path.name}: {exc}") from exc


def _atomic_create(path: Path, content: bytes) -> None:
    temporary = path.with_name(f"{path.name}.tmp")
    if path.exists() or temporary.exists():
        raise CaptureIntegrityError(f"refusing to replace existing artifact {path.name}")
    with temporary.open("xb") as stream:
        stream.write(content)
        stream.flush()
        os.fsync(stream.fileno())
    os.rename(temporary, path)


def venue_times_from_payload(
    raw_text: str,
) -> tuple[datetime | None, datetime | None, int | None, int | None]:
    try:
        payload = json.loads(raw_text, parse_float=str, parse_int=int)
    except (json.JSONDecodeError, TypeError):
        return None, None, None, None
    data: Any = payload
    if isinstance(payload, dict):
        if isinstance(payload.get("params"), dict):
            data = payload["params"].get("data")
        elif isinstance(payload.get("result"), dict):
            data = payload["result"]
    if isinstance(data, list):
        data = data[0] if len(data) == 1 and isinstance(data[0], dict) else None
    if not isinstance(data, dict):
        return None, None, None, None
    raw_timestamp = data.get("timestamp")
    try:
        timestamp = utc_from_epoch_ms(raw_timestamp) if raw_timestamp is not None else None
    except (ValueError, OverflowError, OSError):
        timestamp = None
    change_id = data.get("change_id")
    prev_change_id = data.get("prev_change_id")
    return (
        None,
        timestamp,
        change_id if isinstance(change_id, int) and not isinstance(change_id, bool) else None,
        prev_change_id
        if isinstance(prev_change_id, int) and not isinstance(prev_change_id, bool)
        else None,
    )


def venue_trade_sequences_from_payload(raw_text: str) -> tuple[int, ...]:
    try:
        payload = json.loads(
            raw_text,
            object_pairs_hook=_strict_object,
            parse_constant=_reject_json_constant,
        )
    except (json.JSONDecodeError, CaptureIntegrityError):
        return ()
    data: Any = payload
    if isinstance(payload, dict):
        if isinstance(payload.get("params"), dict):
            data = payload["params"].get("data")
        elif isinstance(payload.get("result"), list):
            data = payload["result"]
    trades = data if isinstance(data, list) else [data]
    return tuple(
        item["trade_seq"]
        for item in trades
        if isinstance(item, dict)
        and isinstance(item.get("trade_seq"), int)
        and not isinstance(item.get("trade_seq"), bool)
    )


class CaptureSessionWriter:
    """Create-only JSONL chunks; sessions are trusted only after atomic sealing."""

    def __init__(
        self,
        output_root: Path,
        *,
        session_id: str,
        capture_config_hash: str,
        capture_software_commit: str,
        source_methods: tuple[str, ...],
        source_channels: tuple[str, ...] = (),
        max_chunk_bytes: int = 32 * 1024 * 1024,
        max_records: int = 50_000,
        max_session_bytes: int = _MAX_SESSION_BYTES,
        product_scope: str = OPTION_PRODUCT_SCOPE,
        manifest_schema_version: str = "ov1.capture_manifest.v1",
        normalizer_version: str = "ov1.deribit_btc_usdc_normalizer.v1",
        data_admission_start_monotonic: float | None = None,
        data_admission_duration_seconds: int | None = None,
        data_admission_start_utc: datetime | None = None,
        s2_cap_ledger: Any | None = None,
        terminal_record_reserve: int = 0,
        terminal_byte_reserve: int = 0,
        manifest_cap_bytes: int | None = None,
        utc_clock: Callable[[], datetime] | None = None,
        monotonic_clock: Callable[[], float] | None = None,
        record_post_fsync_observations: bool = False,
        compress_raw_chunks: bool = False,
    ) -> None:
        if not _SESSION_ID.fullmatch(session_id):
            raise ValueError("session_id must be 8-80 ASCII letters, digits, '_' or '-'")
        if max_chunk_bytes < 1024 or max_records < 1 or max_session_bytes < 1024:
            raise ValueError("capture bounds must allow at least one record and 1 KiB")
        if type(record_post_fsync_observations) is not bool:
            raise ValueError("post-fsync observation setting must be an exact boolean")
        if type(compress_raw_chunks) is not bool:
            raise ValueError("raw chunk compression setting must be an exact boolean")
        if max_session_bytes > 8 * 1024 * 1024 * 1024:
            raise ValueError("capture session byte bound exceeds the absolute 8 GiB safety cap")
        if (
            isinstance(terminal_record_reserve, bool)
            or not isinstance(terminal_record_reserve, int)
            or terminal_record_reserve < 0
            or terminal_record_reserve >= max_records
        ):
            raise ValueError("terminal record reserve must be smaller than the session record cap")
        if (
            isinstance(terminal_byte_reserve, bool)
            or not isinstance(terminal_byte_reserve, int)
            or terminal_byte_reserve < 0
            or terminal_byte_reserve >= max_session_bytes
        ):
            raise ValueError("terminal byte reserve must be smaller than the session byte cap")
        if manifest_cap_bytes is not None and (
            isinstance(manifest_cap_bytes, bool)
            or not isinstance(manifest_cap_bytes, int)
            or manifest_cap_bytes < 1
        ):
            raise ValueError("manifest cap must be a positive integer")
        if product_scope == DERIVATIVE_PRODUCT_SCOPE and (
            manifest_schema_version != MANIFEST_SCHEMA_VERSION_V2
            or normalizer_version != NORMALIZER_VERSION_V2
        ):
            raise ValueError("derivative capture requires manifest and normalizer v2")
        if product_scope == OPTION_PRODUCT_SCOPE and (
            manifest_schema_version != "ov1.capture_manifest.v1"
            or normalizer_version != "ov1.deribit_btc_usdc_normalizer.v1"
        ):
            raise ValueError("the original options capture requires manifest and normalizer v1")
        if product_scope == ETH_OPTION_PRODUCT_SCOPE and (
            manifest_schema_version != "ov1.capture_manifest.v1"
            or normalizer_version != ETH_RAW_PIPELINE_VERSION
        ):
            raise ValueError("ETH options capture requires its explicit raw profile")
        if product_scope not in {
            OPTION_PRODUCT_SCOPE,
            DERIVATIVE_PRODUCT_SCOPE,
            ETH_OPTION_PRODUCT_SCOPE,
        }:
            raise ValueError("capture product scope is not supported")
        if compress_raw_chunks and product_scope != ETH_OPTION_PRODUCT_SCOPE:
            raise ValueError(
                "gzip raw chunks are enabled only for the ETH options recorder profile"
            )
        admission_values = (
            data_admission_start_monotonic,
            data_admission_duration_seconds,
            data_admission_start_utc,
        )
        if any(value is not None for value in admission_values) and any(
            value is None for value in admission_values
        ):
            raise ValueError("data-admission timing requires start clock, duration, and UTC time")
        if data_admission_duration_seconds is not None and (
            isinstance(data_admission_duration_seconds, bool)
            or not isinstance(data_admission_duration_seconds, int)
            or data_admission_duration_seconds < 1
        ):
            raise ValueError("data-admission duration must be a positive integer")
        if data_admission_start_monotonic is not None and (
            isinstance(data_admission_start_monotonic, bool)
            or not isinstance(data_admission_start_monotonic, (int, float))
            or not math.isfinite(data_admission_start_monotonic)
        ):
            raise ValueError("data-admission start clock must be finite")
        if data_admission_start_utc is not None:
            data_admission_start_utc = require_utc(
                data_admission_start_utc, "capture_started_at_utc"
            )
        output_root.mkdir(parents=True, exist_ok=True)
        self.directory = output_root / session_id
        self.directory.mkdir(parents=True, exist_ok=False)
        self.session_id = session_id
        self.capture_config_hash = capture_config_hash
        self.capture_software_commit = capture_software_commit
        self.product_scope = product_scope
        self.compress_raw_chunks = compress_raw_chunks
        self.manifest_schema_version = manifest_schema_version
        self.normalizer_version = normalizer_version
        self.source_methods = tuple(sorted(set(source_methods)))
        self.source_channels = tuple(sorted(set(source_channels)))
        if not set(self.source_methods) <= PUBLIC_DERIBIT_METHOD_ALLOWLIST:
            raise ValueError("capture session methods are outside the public Deribit allowlist")
        if not all(
            is_allowlisted_public_channel(item)
            and channel_matches_product_scope(item, self.product_scope)
            for item in self.source_channels
        ):
            raise ValueError("capture session channels are outside the public Deribit allowlist")
        self._instrument_ids: set[str] = set()
        self.max_chunk_bytes = max_chunk_bytes
        self.max_records = max_records
        self.max_session_bytes = max_session_bytes
        self.s2_cap_ledger = s2_cap_ledger
        self.terminal_record_reserve = terminal_record_reserve
        self.terminal_byte_reserve = terminal_byte_reserve
        self.manifest_cap_bytes = manifest_cap_bytes
        self._utc_clock = utc_clock or (lambda: datetime.now(UTC))
        self._monotonic_clock = monotonic_clock or time.monotonic
        self._record_post_fsync_observations = record_post_fsync_observations
        self._terminalization_started = False
        self._sequence = 0
        self._written_record_count = 0
        self._total_bytes = 0
        self._total_uncompressed_bytes = 0
        self._market_channel_counts: dict[str, int] = {}
        self._gap_count = 0
        self._unknown_gap_count = 0
        self._disconnect_count = 0
        self._reconnect_count = 0
        self._current_stream: Any = None
        self._current_compressor: Any = None
        self._current_partial: Path | None = None
        self._current_size = 0
        self._current_hasher: Any = None
        self._current_record_count = 0
        self._current_first_sequence: int | None = None
        self._current_last_sequence: int | None = None
        self._artifacts: list[dict[str, Any]] = []
        self._last_native_by_source: dict[tuple[str, str, str], int] = {}
        self._last_trade_sequence_by_source: dict[tuple[str, str, str], int] = {}
        self._lifecycle_validator = ContinuityLifecycleValidator()
        self._market_message_count = 0
        self._lifecycle_event_count = 0
        self._time_min: datetime | None = None
        self._time_max: datetime | None = None
        self._session_invalid = False
        self._started_at = data_admission_start_utc or self._utc_clock()
        self._data_admission_start_monotonic = data_admission_start_monotonic
        self._data_admission_duration_seconds = data_admission_duration_seconds
        self._data_admission_deadline_monotonic = (
            data_admission_start_monotonic + data_admission_duration_seconds
            if data_admission_start_monotonic is not None
            and data_admission_duration_seconds is not None
            else None
        )
        self._data_admission_deadline_utc = (
            self._started_at + timedelta(seconds=data_admission_duration_seconds)
            if data_admission_duration_seconds is not None
            else None
        )
        self._data_admission_closed_at_utc: datetime | None = None
        self._data_admission_closed_elapsed_seconds: float | None = None
        self._data_admission_end_at_utc: datetime | None = None
        self._data_admission_end_elapsed_seconds: float | None = None
        self._data_admission_close_reason: str | None = None
        self._late_market_data_rejections = 0
        self._ended_at: datetime | None = None
        self._sealed = False
        self._stopped = False
        self._raw_writer_closed = False
        self._chunks_hashed = False
        self._raw_prefix_validated = False
        self._manifest_written = False
        self._finalization_stage = "CAPTURING"
        self._finalization_metadata: CaptureFinalizationMetadata | None = None
        self._gap_record_sequences: list[int] = []
        self._unknown_gap_record_sequences: list[int] = []
        self.append_lifecycle(
            "SESSION_STARTED",
            details={"endpoint_class": "PRODUCTION_PUBLIC_READ_ONLY"},
            continuity_id="continuity-000",
        )

    @property
    def next_sequence(self) -> int:
        return self._sequence + 1

    @property
    def utc_clock(self) -> Callable[[], datetime]:
        return self._utc_clock

    @property
    def records_post_fsync_observations(self) -> bool:
        return self._record_post_fsync_observations

    @property
    def instrument_ids(self) -> tuple[str, ...]:
        return tuple(sorted(self._instrument_ids))

    @property
    def monotonic_clock(self) -> Callable[[], float]:
        return self._monotonic_clock

    @property
    def data_admission_deadline_monotonic(self) -> float | None:
        return self._data_admission_deadline_monotonic

    @property
    def raw_record_count(self) -> int:
        return self._written_record_count

    @property
    def total_bytes_written(self) -> int:
        return self._total_bytes

    @property
    def uncompressed_bytes_written(self) -> int:
        return self._total_uncompressed_bytes

    @property
    def market_channel_counts(self) -> dict[str, int]:
        return dict(self._market_channel_counts)

    @property
    def gap_count(self) -> int:
        return self._gap_count

    @property
    def unknown_gap_count(self) -> int:
        return self._unknown_gap_count

    @property
    def gap_record_sequences(self) -> tuple[int, ...]:
        return tuple(self._gap_record_sequences)

    @property
    def unknown_gap_record_sequences(self) -> tuple[int, ...]:
        return tuple(self._unknown_gap_record_sequences)

    @property
    def finalization_progress(self) -> dict[str, bool]:
        return {
            "raw_writer_closed": self._raw_writer_closed,
            "chunks_hashed": self._chunks_hashed,
            "raw_prefix_validated": self._raw_prefix_validated,
            "manifest_written": self._manifest_written,
        }

    @property
    def finalization_stage(self) -> str:
        return self._finalization_stage

    @property
    def data_admission_timing(self) -> dict[str, Any] | None:
        if self._data_admission_start_monotonic is None:
            return None
        if any(
            value is None
            for value in (
                self._data_admission_deadline_utc,
                self._data_admission_closed_at_utc,
                self._data_admission_closed_elapsed_seconds,
                self._data_admission_end_at_utc,
                self._data_admission_end_elapsed_seconds,
            )
        ):
            raise CaptureIntegrityError("configured data-admission gate was not durably closed")
        return {
            "data_admission_end_at_utc": self._data_admission_end_at_utc,
            "data_admission_end_elapsed_seconds": self._data_admission_end_elapsed_seconds,
            "data_admission_closed_at_utc": self._data_admission_closed_at_utc,
            "data_admission_closed_elapsed_seconds": self._data_admission_closed_elapsed_seconds,
            "late_market_data_rejections": self._late_market_data_rejections,
            "data_admission_close_reason": self._data_admission_close_reason,
        }

    def close_data_admission(self, *, reason: str) -> dict[str, Any] | None:
        if self._data_admission_start_monotonic is None:
            return None
        if self._data_admission_closed_at_utc is None:
            now_monotonic = self._monotonic_clock()
            now_utc = self._utc_clock()
            assert self._data_admission_start_monotonic is not None
            elapsed = now_monotonic - self._data_admission_start_monotonic
            assert self._data_admission_duration_seconds is not None
            assert self._data_admission_deadline_monotonic is not None
            assert self._data_admission_deadline_utc is not None
            if now_monotonic >= self._data_admission_deadline_monotonic:
                self._data_admission_end_at_utc = self._data_admission_deadline_utc
                self._data_admission_end_elapsed_seconds = float(
                    self._data_admission_duration_seconds
                )
            else:
                self._data_admission_end_at_utc = now_utc
                self._data_admission_end_elapsed_seconds = elapsed
            self._data_admission_closed_at_utc = now_utc
            self._data_admission_closed_elapsed_seconds = elapsed
            self._data_admission_close_reason = reason
        return self.data_admission_timing

    def close_data_admission_if_deadline_elapsed(self) -> bool:
        deadline = self._data_admission_deadline_monotonic
        if deadline is None:
            return False
        if self._data_admission_closed_at_utc is not None:
            return True
        if self._monotonic_clock() < deadline:
            return False
        self.close_data_admission(reason="DURATION_ELAPSED")
        return True

    def note_late_market_data_rejection(self) -> None:
        if self._data_admission_start_monotonic is not None:
            self._late_market_data_rejections += 1

    def _market_data_admission_sample(self) -> tuple[datetime, float | None]:
        if self._data_admission_start_monotonic is None:
            return self._utc_clock(), None
        now_monotonic = self._monotonic_clock()
        assert self._data_admission_start_monotonic is not None
        elapsed = now_monotonic - self._data_admission_start_monotonic
        deadline = self._data_admission_deadline_monotonic
        if self._data_admission_closed_at_utc is not None or (
            deadline is not None and now_monotonic >= deadline
        ):
            self._late_market_data_rejections += 1
            self.close_data_admission(reason="DURATION_ELAPSED")
            raise CaptureAdmissionClosed(elapsed)
        return self._utc_clock(), elapsed

    def set_source_channels(self, channels: tuple[str, ...]) -> None:
        self._ensure_open()
        selected = tuple(sorted(set(channels)))
        if not all(
            is_allowlisted_public_channel(item)
            and channel_matches_product_scope(item, self.product_scope)
            for item in selected
        ):
            raise ValueError("capture session channels are outside the public Deribit allowlist")
        self.source_channels = selected

    def set_instrument_ids(self, instrument_ids: tuple[str, ...]) -> None:
        self._ensure_open()
        if any(not isinstance(item, str) for item in instrument_ids) or (
            self.product_scope == ETH_OPTION_PRODUCT_SCOPE
            and any(not is_eth_usdc_instrument_id(item) for item in instrument_ids)
        ) or (
            self.product_scope != ETH_OPTION_PRODUCT_SCOPE
            and any(is_eth_usdc_instrument_id(item) for item in instrument_ids)
        ):
            raise ValueError("capture instrument IDs do not match the explicit product scope")
        self._instrument_ids.update(instrument_ids)

    def _ensure_open(self) -> None:
        if self._session_invalid:
            raise CausalOrderViolation(
                "CAUSAL_ORDER_VIOLATION: refusing to continue or seal an invalid writer session"
            )
        if self._sealed:
            raise CaptureIntegrityError("cannot append to a sealed session")

    def _open_chunk(self) -> None:
        if self._current_stream is not None:
            return
        self._raw_writer_closed = False
        self._chunks_hashed = False
        number = len(self._artifacts) + 1
        suffix = ".jsonl.gz" if self.compress_raw_chunks else ".jsonl"
        self._current_partial = self.directory / f"chunk-{number:05d}{suffix}.partial"
        self._current_stream = self._current_partial.open("xb")
        self._current_compressor = (
            _new_gzip_compressor() if self.compress_raw_chunks else None
        )
        self._current_hasher = hashlib.sha256()
        self._current_size = 0
        self._current_record_count = 0
        self._current_first_sequence = None
        self._current_last_sequence = None

    def append_market_message(
        self,
        *,
        raw_payload_text: str,
        channel_or_method: str,
        transport: str,
        received_time: datetime,
        continuity_id: str,
        connection_id: str | None = None,
        instrument_id: str | None = None,
        received_monotonic_seconds: float | None = None,
    ) -> RawCaptureRecord:
        self._ensure_open()
        if self._stopped:
            raise CaptureIntegrityError("cannot append market data after capture stop")
        if (
            channel_or_method not in PUBLIC_DERIBIT_METHOD_ALLOWLIST
            and channel_or_method not in {"heartbeat.heartbeat", "heartbeat.test_request"}
            and not channel_matches_product_scope(channel_or_method, self.product_scope)
        ):
            raise ValueError("market channel is outside the explicit capture product scope")
        if instrument_id is not None and (
            self.product_scope == ETH_OPTION_PRODUCT_SCOPE
        ) != is_eth_usdc_instrument_id(instrument_id):
            raise ValueError("market instrument is outside the explicit capture product scope")
        if received_monotonic_seconds is not None and (
            isinstance(received_monotonic_seconds, bool)
            or not isinstance(received_monotonic_seconds, (int, float))
            or not math.isfinite(received_monotonic_seconds)
            or received_monotonic_seconds < 0
        ):
            raise ValueError("received monotonic time must be a finite nonnegative number")
        self._market_data_admission_sample()
        exchange_time, event_time, change_id, prev_change_id = venue_times_from_payload(
            raw_payload_text
        )
        source_key = (continuity_id, channel_or_method, instrument_id or "")
        trade_sequences = (
            venue_trade_sequences_from_payload(raw_payload_text)
            if channel_or_method.startswith("trades.")
            else ()
        )
        previous_trade_sequence = self._last_trade_sequence_by_source.get(source_key)
        for trade_sequence in trade_sequences:
            if previous_trade_sequence is not None:
                if trade_sequence <= previous_trade_sequence:
                    self.append_lifecycle(
                        "GAP_DETECTED",
                        details={
                            "affected_channel": channel_or_method,
                            "sequence_type": "trade_seq",
                            "reason": "TRADE_SEQUENCE_DUPLICATE_OR_OUT_OF_ORDER",
                            "previous_trade_sequence": previous_trade_sequence,
                            "observed_trade_sequence": trade_sequence,
                        },
                        continuity_id=continuity_id,
                        connection_id=connection_id,
                        instrument_id=instrument_id,
                        gap_class="GAP_UNKNOWN",
                    )
                elif trade_sequence > previous_trade_sequence + 1:
                    self.append_lifecycle(
                        "GAP_DETECTED",
                        details={
                            "affected_channel": channel_or_method,
                            "sequence_type": "trade_seq",
                            "reason": "TRADE_SEQUENCE_DISCONTINUITY",
                            "previous_trade_sequence": previous_trade_sequence,
                            "observed_trade_sequence": trade_sequence,
                        },
                        continuity_id=continuity_id,
                        connection_id=connection_id,
                        instrument_id=instrument_id,
                        gap_class="GAP_EXACT",
                        gap_first_missing_id=previous_trade_sequence + 1,
                        gap_last_missing_id=trade_sequence - 1,
                    )
            previous_trade_sequence = trade_sequence
        previous_change_id = self._last_native_by_source.get(source_key)
        if change_id is not None and previous_change_id is not None:
            if change_id <= previous_change_id:
                self.append_lifecycle(
                    "GAP_DETECTED",
                    details={
                        "affected_channel": channel_or_method,
                        "reason": "NATIVE_CHANGE_ID_DUPLICATE_OR_OUT_OF_ORDER",
                        "previous_change_id": previous_change_id,
                        "observed_change_id": change_id,
                    },
                    continuity_id=continuity_id,
                    connection_id=connection_id,
                    instrument_id=instrument_id,
                    gap_class="GAP_UNKNOWN",
                )
            elif prev_change_id is not None and prev_change_id != previous_change_id:
                self.append_lifecycle(
                    "GAP_DETECTED",
                    details={
                        "affected_channel": channel_or_method,
                        "reason": "NATIVE_PREV_CHANGE_ID_MISMATCH",
                        "previous_observed_change_id": previous_change_id,
                        "venue_prev_change_id": prev_change_id,
                        "observed_change_id": change_id,
                    },
                    continuity_id=continuity_id,
                    connection_id=connection_id,
                    instrument_id=instrument_id,
                    gap_class="GAP_UNKNOWN",
                )
        record = self._make_record(
            record_type="market_data",
            source="DERIBIT_PUBLIC",
            transport=transport,
            channel_or_method=channel_or_method,
            raw_payload_text=raw_payload_text,
            continuity_id=continuity_id,
            connection_id=connection_id,
            instrument_id=instrument_id,
            event_time=event_time,
            exchange_time=exchange_time,
            received_time=received_time,
            native_change_id=change_id,
            native_prev_change_id=prev_change_id,
            native_sequence_values=trade_sequences,
        )
        record = self._append(record)
        if self._record_post_fsync_observations:
            durable_monotonic = self._monotonic_clock()
            if (
                isinstance(durable_monotonic, bool)
                or not isinstance(durable_monotonic, (int, float))
                or not math.isfinite(durable_monotonic)
                or durable_monotonic < 0
            ):
                self._session_invalid = True
                raise CaptureIntegrityError("post-fsync monotonic observation is invalid")
            try:
                durable_observed_utc = require_utc(self._utc_clock(), "post_fsync_observed_utc")
            except (TypeError, ValueError) as exc:
                self._session_invalid = True
                raise CaptureIntegrityError("post-fsync UTC observation is invalid") from exc
            self.append_lifecycle(
                "MARKET_RECORD_POST_FSYNC_OBSERVATION",
                details={
                    "observation_version": "ov1.market_record_post_fsync.v1",
                    "target_record_sequence": record.record_sequence,
                    "target_raw_record_sha256": sha256_text(canonical_json(record)),
                    "target_raw_payload_sha256": record.raw_payload_sha256,
                    "post_fsync_observed_utc": durable_observed_utc.isoformat(),
                    "post_fsync_observed_monotonic_seconds": repr(float(durable_monotonic)),
                    "received_monotonic_seconds": (
                        repr(float(received_monotonic_seconds))
                        if received_monotonic_seconds is not None
                        else None
                    ),
                    "monotonic_clock_scope": "capture_process_only",
                    "utc_clock_scope": "local_wall_clock_unqualified",
                    "observation_semantics": "write_flush_fsync_return_observed",
                },
                continuity_id=continuity_id,
                instrument_id=instrument_id,
            )
        if change_id is not None:
            self._last_native_by_source[source_key] = change_id
        if trade_sequences:
            self._last_trade_sequence_by_source[source_key] = trade_sequences[-1]
        return record

    def append_lifecycle(
        self,
        lifecycle_kind: str,
        *,
        details: dict[str, Any] | None = None,
        continuity_id: str = "continuity-000",
        connection_id: str | None = None,
        instrument_id: str | None = None,
        gap_class: str | None = None,
        gap_first_missing_id: int | None = None,
        gap_last_missing_id: int | None = None,
    ) -> RawCaptureRecord:
        self._ensure_open()
        if self._stopped and lifecycle_kind != "SESSION_SEAL_REQUESTED":
            raise CaptureIntegrityError("cannot append lifecycle events after capture stop")
        payload = {"lifecycle_kind": lifecycle_kind, "details": details or {}}
        record = self._make_record(
            record_type="lifecycle",
            source="OV1_LIFECYCLE",
            transport="internal",
            channel_or_method=f"lifecycle.{lifecycle_kind.lower()}",
            raw_payload_text=canonical_json(payload),
            continuity_id=continuity_id,
            connection_id=connection_id,
            instrument_id=instrument_id,
            event_time=self._utc_clock(),
            lifecycle_kind=lifecycle_kind,
            gap_class=gap_class,
            gap_first_missing_id=gap_first_missing_id,
            gap_last_missing_id=gap_last_missing_id,
        )
        self._append(record)
        return record

    def begin_terminalization(self) -> None:
        """Reserve ordinary capture capacity for a bounded terminal tail."""
        self._terminalization_started = True

    def append_outbound_request(
        self,
        *,
        method: str,
        raw_request_text: str,
        transport: str,
        continuity_id: str,
        connection_id: str | None = None,
        occurred_at_utc: datetime | None = None,
    ) -> RawCaptureRecord:
        if self._stopped:
            raise CaptureIntegrityError("cannot send public requests after capture stop")
        if method not in PUBLIC_DERIBIT_METHOD_ALLOWLIST:
            raise ValueError(f"outbound method is outside the public allowlist: {method}")
        if transport not in {"https", "websocket"}:
            raise ValueError("public requests must use HTTPS or WebSocket transport")
        try:
            request = json.loads(
                raw_request_text,
                object_pairs_hook=_strict_object,
                parse_constant=_reject_json_constant,
            )
        except (json.JSONDecodeError, CaptureIntegrityError) as exc:
            raise ValueError("outbound public request is not strict JSON") from exc
        if (
            not isinstance(request, dict)
            or set(request) != {"jsonrpc", "id", "method", "params"}
            or request.get("jsonrpc") != "2.0"
            or request.get("method") != method
            or isinstance(request.get("id"), bool)
            or not isinstance(request.get("id"), int)
            or not isinstance(request.get("params"), dict)
        ):
            raise ValueError("outbound request does not match the public JSON-RPC envelope")
        validate_capture_request_params(
            method,
            request["params"],
            self.source_channels,
            product_scope=self.product_scope,
        )
        request_time = (
            self._utc_clock()
            if occurred_at_utc is None
            else require_utc(occurred_at_utc, "public_request_occurred_at_utc")
        )
        record = self._make_record(
            record_type="lifecycle",
            source="OV1_LIFECYCLE",
            transport=transport,
            channel_or_method=method,
            raw_payload_text=raw_request_text,
            continuity_id=continuity_id,
            connection_id=connection_id,
            event_time=request_time,
            lifecycle_kind="PUBLIC_REQUEST_SENT",
        )
        self._append(record)
        return record

    def _make_record(self, **values: Any) -> RawCaptureRecord:
        admission_time: datetime | None = None
        admission_elapsed: float | None = None
        if values["record_type"] == "market_data":
            admission_time, admission_elapsed = self._market_data_admission_sample()
        now = admission_time or self._utc_clock()
        return RawCaptureRecord(
            capture_session_id=self.session_id,
            record_sequence=self.next_sequence,
            raw_payload_sha256=sha256_text(values["raw_payload_text"]),
            capture_software_commit=self.capture_software_commit,
            capture_config_hash=self.capture_config_hash,
            **values,
            ingested_time=now if values["record_type"] == "market_data" else None,
            available_to_strategy_time=(now if values["record_type"] == "market_data" else None),
            market_data_admission_elapsed_seconds=admission_elapsed,
        )

    def _append(self, record: RawCaptureRecord) -> RawCaptureRecord:
        self._ensure_open()
        if (
            record.capture_session_id != self.session_id
            or record.record_sequence != self.next_sequence
        ):
            raise CaptureIntegrityError("writer received a foreign or nonsequential record")
        if record.record_type == "market_data" and self._data_admission_start_monotonic is not None:
            try:
                admission_time, admission_elapsed = self._market_data_admission_sample()
            except CaptureAdmissionClosed:
                raise
            record = record.model_copy(
                update={
                    "ingested_time": admission_time,
                    "available_to_strategy_time": admission_time,
                    "market_data_admission_elapsed_seconds": admission_elapsed,
                }
            )
        data = (canonical_json(record) + "\n").encode("utf-8")
        if len(data) > _MAX_RECORD_BYTES:
            prefix = "CAPTURE_PROFILE_CAP_EXCEEDED: " if self.s2_cap_ledger is not None else ""
            raise CaptureIntegrityError(
                prefix + "raw capture record exceeds the 24 MiB safety bound"
            )
        if len(data) > self.max_chunk_bytes:
            raise CaptureIntegrityError("raw capture record exceeds the configured chunk bound")
        terminal_kind = record.lifecycle_kind in {
            "S2_PHASE_TERMINAL_STATUS",
            "CAPTURE_STOPPED",
            "SESSION_SEAL_REQUESTED",
        }
        terminal_admission = self._terminalization_started and terminal_kind
        record_limit = self.max_records - (
            0 if terminal_admission else self.terminal_record_reserve
        )
        byte_limit = self.max_session_bytes - (
            0 if terminal_admission else self.terminal_byte_reserve
        )
        if self._written_record_count + 1 > record_limit:
            prefix = "CAPTURE_PROFILE_CAP_EXCEEDED: " if self.s2_cap_ledger is not None else ""
            raise CaptureIntegrityError(
                prefix + "capture exceeded its configured record-count bound"
            )
        rotate_chunk_before_write = (
            self._current_stream is not None
            and self._current_size + len(data) > self.max_chunk_bytes
        )
        encoded_data = data
        rotated_chunk_tail = b""
        final_chunk_tail = b""
        if self.compress_raw_chunks:
            if rotate_chunk_before_write:
                assert self._current_compressor is not None
                rotated_chunk_tail = self._current_compressor.copy().flush(zlib.Z_FINISH)
                preview_compressor = _new_gzip_compressor()
            else:
                preview_compressor = (
                    self._current_compressor or _new_gzip_compressor()
                ).copy()
            encoded_data = preview_compressor.compress(data) + preview_compressor.flush(
                zlib.Z_SYNC_FLUSH
            )
            final_chunk_tail = preview_compressor.copy().flush(zlib.Z_FINISH)
        projected_stored_bytes = (
            self._total_bytes
            + len(rotated_chunk_tail)
            + len(encoded_data)
            + len(final_chunk_tail)
        )
        if projected_stored_bytes > byte_limit:
            prefix = "CAPTURE_PROFILE_CAP_EXCEEDED: " if self.s2_cap_ledger is not None else ""
            raise CaptureIntegrityError(
                prefix + "capture exceeded its configured session byte bound"
            )
        raw_bytes_decision = (
            self.s2_cap_ledger.propose("raw_market_bytes", len(data))
            if self.s2_cap_ledger is not None
            else None
        )
        raw_record_measure = (
            self.s2_cap_ledger.measure("raw_record_bytes", len(data))
            if self.s2_cap_ledger is not None
            else None
        )
        record_count_decision = (
            self.s2_cap_ledger.propose("raw_record_count", 1)
            if self.s2_cap_ledger is not None
            else None
        )
        for decision in (raw_bytes_decision, raw_record_measure, record_count_decision):
            if decision is not None and decision.decision != "ALLOW":
                raise CaptureIntegrityError(
                    "CAPTURE_PROFILE_CAP_EXCEEDED: "
                    + (decision.failure_reason or decision.category_id)
                )
        try:
            self._lifecycle_validator.accept(record)
        except (CausalOrderViolation, ContinuityLifecycleViolation):
            self._session_invalid = True
            raise
        try:
            if rotate_chunk_before_write:
                self._finish_chunk()
            self._open_chunk()
            assert self._current_stream is not None
            if self.compress_raw_chunks:
                assert self._current_compressor is not None
                actual_encoded_data = self._current_compressor.compress(data) + (
                    self._current_compressor.flush(zlib.Z_SYNC_FLUSH)
                )
                if actual_encoded_data != encoded_data:
                    self._session_invalid = True
                    raise CaptureIntegrityError("gzip preview differs from bytes written")
            self._current_stream.write(encoded_data)
            self._current_stream.flush()
            os.fsync(self._current_stream.fileno())
        except (OSError, zlib.error):
            self._session_invalid = True
            raise
        assert self._current_hasher is not None
        self._current_hasher.update(encoded_data)
        self._current_size += len(data)
        self._total_bytes += len(encoded_data)
        self._total_uncompressed_bytes += len(data)
        self._current_record_count += 1
        self._sequence = record.record_sequence
        if self._current_first_sequence is None:
            self._current_first_sequence = record.record_sequence
        self._current_last_sequence = record.record_sequence
        self._written_record_count += 1
        if raw_bytes_decision is not None or record_count_decision is not None:
            assert self.s2_cap_ledger is not None
            if raw_bytes_decision is not None:
                self.s2_cap_ledger.commit(raw_bytes_decision)
            if record_count_decision is not None:
                self.s2_cap_ledger.commit(record_count_decision)
        if record.instrument_id is not None:
            self._instrument_ids.add(record.instrument_id)
        if record.record_type == "market_data":
            self._market_message_count += 1
            self._market_channel_counts[record.channel_or_method] = (
                self._market_channel_counts.get(record.channel_or_method, 0) + 1
            )
            observed = record.available_to_strategy_time
            if observed is not None:
                self._time_min = (
                    observed if self._time_min is None else min(self._time_min, observed)
                )
                self._time_max = (
                    observed if self._time_max is None else max(self._time_max, observed)
                )
        else:
            self._lifecycle_event_count += 1
        if record.lifecycle_kind == "GAP_DETECTED":
            self._gap_count += 1
            if len(self._gap_record_sequences) < _MAX_STREAMING_GAP_EVENTS:
                self._gap_record_sequences.append(record.record_sequence)
            if record.gap_class == "GAP_UNKNOWN":
                self._unknown_gap_count += 1
                if len(self._unknown_gap_record_sequences) < _MAX_STREAMING_GAP_EVENTS:
                    self._unknown_gap_record_sequences.append(record.record_sequence)
        elif record.lifecycle_kind == "DISCONNECTED":
            self._disconnect_count += 1
        elif record.lifecycle_kind == "RECONNECTED":
            self._reconnect_count += 1
        return record

    def _finish_chunk(self) -> None:
        if (
            self._current_stream is None
            or self._current_partial is None
            or self._current_record_count == 0
        ):
            return
        if self._current_compressor is not None:
            tail = self._current_compressor.flush(zlib.Z_FINISH)
            self._current_stream.write(tail)
            assert self._current_hasher is not None
            self._current_hasher.update(tail)
            self._total_bytes += len(tail)
            self._current_compressor = None
        self._current_stream.flush()
        os.fsync(self._current_stream.fileno())
        self._current_stream.close()
        self._current_stream = None
        self._raw_writer_closed = True
        final_path = self._current_partial.with_suffix("")
        os.rename(self._current_partial, final_path)
        assert self._current_hasher is not None
        assert self._current_first_sequence is not None
        assert self._current_last_sequence is not None
        self._artifacts.append(
            {
                "artifact_id": final_path.name.split(".jsonl", 1)[0],
                "file_name": final_path.name,
                "sha256": self._current_hasher.hexdigest(),
                "record_count": self._current_record_count,
                "first_record_sequence": self._current_first_sequence,
                "last_record_sequence": self._current_last_sequence,
            }
        )
        self._current_partial = None
        self._current_size = 0
        self._current_hasher = None
        self._current_record_count = 0
        self._current_first_sequence = None
        self._current_last_sequence = None

    def stop(
        self,
        *,
        continuity_id: str = "continuity-000",
        details: dict[str, Any] | None = None,
        finalization_metadata: CaptureFinalizationMetadata | None = None,
        stopped_at_utc: datetime | None = None,
    ) -> datetime:
        if self._stopped:
            raise CaptureIntegrityError("capture stop was already recorded")
        self.append_lifecycle("CAPTURE_STOPPED", details=details, continuity_id=continuity_id)
        self._finalization_metadata = finalization_metadata
        self._stopped = True
        self._ended_at = (
            require_utc(stopped_at_utc, "process_capture_stop_at_utc")
            if stopped_at_utc is not None
            else self._utc_clock()
        )
        if self._ended_at < self._started_at:
            raise CaptureIntegrityError("process capture stop precedes capture start")
        self._finalization_stage = "CAPTURE_STOPPED"
        return self._ended_at

    def seal(self, *, ended_at_utc: datetime | None = None) -> CaptureManifest:
        self._ensure_open()
        if not self._stopped:
            ended_at_utc = self.stop()
        elif ended_at_utc is None:
            ended_at_utc = self._ended_at
        assert ended_at_utc is not None
        self._finalization_stage = "SESSION_SEAL_REQUESTED"
        self.append_lifecycle(
            "SESSION_SEAL_REQUESTED",
            details={"raw_chunks_will_be_sealed": True},
            continuity_id="continuity-000",
        )
        self._finalization_stage = "RAW_CHUNK_CLOSE_AND_HASH"
        self._finish_chunk()
        self._chunks_hashed = True
        sealed_at = self._utc_clock()
        if not self._artifacts:
            raise CaptureIntegrityError("cannot seal a session without a durable raw artifact")
        self._finalization_stage = "LIFECYCLE_VALIDATION"
        self._lifecycle_validator.finish()
        values: dict[str, Any] = {
            "capture_session_id": self.session_id,
            "manifest_schema_version": self.manifest_schema_version,
            "product_scope": self.product_scope,
            "normalizer_version": self.normalizer_version,
            "endpoint_class": "PRODUCTION_PUBLIC_READ_ONLY",
            "source_methods": self.source_methods,
            "source_channels": self.source_channels,
            "capture_config_hash": self.capture_config_hash,
            "capture_software_commit": self.capture_software_commit,
            "started_at_utc": self._started_at,
            "ended_at_utc": ended_at_utc,
            "sealed_at_utc": sealed_at,
            "raw_artifacts": tuple(ArtifactRef.model_validate(item) for item in self._artifacts),
            "record_count": self._written_record_count,
            "market_message_count": self._market_message_count,
            "lifecycle_event_count": self._lifecycle_event_count,
            "instrument_ids": tuple(sorted(self._instrument_ids)),
            "gap_count": self._gap_count,
            "unknown_gap_count": self._unknown_gap_count,
            "disconnect_count": self._disconnect_count,
            "reconnect_count": self._reconnect_count,
            "time_bounds": (
                (self._time_min, self._time_max)
                if self._time_min is not None and self._time_max is not None
                else None
            ),
            "finalization_metadata": self._finalization_metadata,
        }
        unvalidated = CaptureManifest.model_construct(
            **values,
            manifest_sha256="0" * 64,
        )
        manifest_hash = sha256_text(
            canonical_json(unvalidated.canonical_payload(include_hash=False))
        )
        manifest = CaptureManifest(**values, manifest_sha256=manifest_hash)
        manifest_bytes = (canonical_json(manifest) + "\n").encode("utf-8")
        if self.manifest_cap_bytes is not None and len(manifest_bytes) > self.manifest_cap_bytes:
            raise CaptureIntegrityError(
                "CAPTURE_PROFILE_CAP_EXCEEDED: market capture manifest exceeds its byte cap"
            )
        manifest_cap_decision = (
            self.s2_cap_ledger.propose("manifests_and_receipts_bytes", len(manifest_bytes))
            if self.s2_cap_ledger is not None
            else None
        )
        market_manifest_cap_decision = (
            self.s2_cap_ledger.propose("market_manifest_receipts_bytes", len(manifest_bytes))
            if self.s2_cap_ledger is not None
            else None
        )
        if any(
            decision is not None and decision.decision != "ALLOW"
            for decision in (manifest_cap_decision, market_manifest_cap_decision)
        ):
            raise CaptureIntegrityError(
                "CAPTURE_PROFILE_CAP_EXCEEDED: "
                + (
                    manifest_cap_decision.failure_reason
                    if manifest_cap_decision is not None
                    and manifest_cap_decision.decision != "ALLOW"
                    else market_manifest_cap_decision.failure_reason
                    if market_manifest_cap_decision is not None
                    else "manifest cap exceeded"
                )
            )
        # Publish a raw manifest only after a bounded read-back check accepts every chunk.
        self._finalization_stage = "RAW_READBACK_VALIDATION"
        verify_raw_session_stream(self.directory, _candidate_manifest=manifest)
        self._raw_prefix_validated = True
        self._finalization_stage = "MANIFEST_ATOMIC_WRITE"
        _atomic_create(
            self.directory / "capture-manifest.json",
            manifest_bytes,
        )
        if manifest_cap_decision is not None or market_manifest_cap_decision is not None:
            assert self.s2_cap_ledger is not None
            if manifest_cap_decision is not None:
                self.s2_cap_ledger.commit(manifest_cap_decision)
            if market_manifest_cap_decision is not None:
                self.s2_cap_ledger.commit(market_manifest_cap_decision)
        self._manifest_written = True
        self._sealed = True
        self._finalization_stage = "RAW_PREFIX_SEALED"
        return manifest


def _read_records_from_chunks(
    directory: Path, artifacts: list[dict[str, Any]]
) -> list[RawCaptureRecord]:
    records: list[RawCaptureRecord] = []
    for artifact in artifacts:
        data = (directory / artifact["file_name"]).read_bytes()
        if not data.endswith(b"\n"):
            raise CaptureIntegrityError(f"sealed raw chunk {artifact['file_name']} is truncated")
        for line_number, line in enumerate(data.splitlines(), start=1):
            try:
                json.loads(line.decode("utf-8"), object_pairs_hook=_strict_object)
                item = RawCaptureRecord.model_validate_json(line)
            except (
                UnicodeError,
                json.JSONDecodeError,
                ValidationError,
                CaptureIntegrityError,
            ) as exc:
                raise CaptureIntegrityError(
                    f"invalid raw record in {artifact['file_name']} line {line_number}: {exc}"
                ) from exc
            records.append(item)
    return records


def verify_raw_session(directory: Path) -> VerifiedSession:
    directory = directory.resolve()
    partials = sorted(directory.glob("*.partial"))
    temporary = sorted(directory.glob("*.tmp"))
    if partials or temporary:
        names = ", ".join(path.name for path in partials + temporary)
        raise CaptureIntegrityError(f"session contains unsealed or temporary artifacts: {names}")
    manifest_path = directory / "capture-manifest.json"
    _read_json(manifest_path)
    try:
        manifest = CaptureManifest.model_validate_json(manifest_path.read_bytes())
    except ValidationError as exc:
        raise CaptureIntegrityError(f"capture manifest failed validation: {exc}") from exc
    if manifest.capture_session_id != directory.name:
        raise CaptureIntegrityError("capture manifest session ID does not match directory")
    actual_files = _raw_chunk_files(directory)
    expected_files = {artifact.file_name for artifact in manifest.raw_artifacts}
    if actual_files != expected_files:
        raise CaptureIntegrityError("raw chunk set does not match the sealed manifest")
    records: list[RawCaptureRecord] = []
    artifact_hash_by_sequence: dict[int, tuple[str, str]] = {}
    for artifact in manifest.raw_artifacts:
        path = directory / artifact.file_name
        stored_data = path.read_bytes()
        if hashlib.sha256(stored_data).hexdigest() != artifact.sha256:
            raise CaptureIntegrityError(f"raw artifact hash mismatch: {artifact.file_name}")
        try:
            data = (
                gzip.decompress(stored_data)
                if artifact.file_name.endswith(".jsonl.gz")
                else stored_data
            )
        except (OSError, EOFError, zlib.error) as exc:
            raise CaptureIntegrityError(
                f"compressed raw chunk {artifact.file_name} is invalid: {exc}"
            ) from exc
        if not data.endswith(b"\n"):
            raise CaptureIntegrityError(f"sealed raw chunk {artifact.file_name} is truncated")
        start_len = len(records)
        for line_number, line in enumerate(data.splitlines(), start=1):
            try:
                json.loads(line.decode("utf-8"), object_pairs_hook=_strict_object)
                record = RawCaptureRecord.model_validate_json(line)
            except (
                UnicodeError,
                json.JSONDecodeError,
                ValidationError,
                CaptureIntegrityError,
            ) as exc:
                raise CaptureIntegrityError(
                    f"invalid raw record in {artifact.file_name} line {line_number}: {exc}"
                ) from exc
            if canonical_json(record).encode("utf-8") + b"\n" != line + b"\n":
                raise CaptureIntegrityError(
                    f"noncanonical raw record at {artifact.file_name}:{line_number}"
                )
            records.append(record)
            artifact_hash_by_sequence[record.record_sequence] = (
                artifact.artifact_id,
                artifact.sha256,
            )
        chunk_records = records[start_len:]
        if len(chunk_records) != artifact.record_count:
            raise CaptureIntegrityError(f"record count mismatch in {artifact.file_name}")
        if (
            not chunk_records
            or chunk_records[0].record_sequence != artifact.first_record_sequence
            or chunk_records[-1].record_sequence != artifact.last_record_sequence
        ):
            raise CaptureIntegrityError(f"sequence bounds mismatch in {artifact.file_name}")
    if len(records) != manifest.record_count:
        raise CaptureIntegrityError("manifest total record count mismatch")
    if tuple(record.record_sequence for record in records) != tuple(range(1, len(records) + 1)):
        raise CaptureIntegrityError(
            "raw record sequences contain a duplicate, omission, or reordering"
        )
    if any(record.capture_session_id != manifest.capture_session_id for record in records):
        raise CaptureIntegrityError("raw record belongs to a different session")
    validate_causal_order(records)
    lifecycle_records = [record for record in records if record.record_type == "lifecycle"]
    lifecycle_kinds = [record.lifecycle_kind for record in lifecycle_records]
    for required_kind in ("SESSION_STARTED", "CAPTURE_STOPPED", "SESSION_SEAL_REQUESTED"):
        if lifecycle_kinds.count(required_kind) != 1:
            raise CaptureIntegrityError(f"session lacks a unique {required_kind} lifecycle event")
    if lifecycle_records[0].lifecycle_kind != "SESSION_STARTED":
        raise CaptureIntegrityError("session start is not the first lifecycle event")
    if records[0].lifecycle_kind != "SESSION_STARTED":
        raise CaptureIntegrityError("session start is not the first raw record")
    stopped_seq = next(
        record.record_sequence
        for record in lifecycle_records
        if record.lifecycle_kind == "CAPTURE_STOPPED"
    )
    sealed_seq = next(
        record.record_sequence
        for record in lifecycle_records
        if record.lifecycle_kind == "SESSION_SEAL_REQUESTED"
    )
    if stopped_seq >= sealed_seq:
        raise CaptureIntegrityError("capture stop must precede session sealing")
    if sealed_seq != len(records) or stopped_seq != len(records) - 1:
        raise CaptureIntegrityError("capture stop and seal request must be the final raw records")
    for index, record in enumerate(records):
        if record.lifecycle_kind in {"DISCONNECTED", "CONNECTION_FAILED"}:
            if index + 1 >= len(records):
                raise CaptureIntegrityError("connection interruption is missing its gap record")
            gap = records[index + 1]
            if gap.lifecycle_kind != "GAP_DETECTED" or gap.gap_class != "GAP_UNKNOWN":
                raise CaptureIntegrityError(
                    "connection interruption is not followed by GAP_UNKNOWN"
                )
        if record.lifecycle_kind == "RECONNECTED":
            prior_boundary = any(
                item.record_sequence < record.record_sequence
                and item.lifecycle_kind in {"DISCONNECTED", "CONNECTION_FAILED"}
                for item in records[:index]
            )
            if not prior_boundary:
                raise CaptureIntegrityError("reconnect lacks a preceding connection boundary")
    closed_gap_sequences: set[int] = set()
    gap_record_by_sequence = {
        record.record_sequence: record
        for record in records
        if record.lifecycle_kind == "GAP_DETECTED"
    }
    for record in records:
        if record.lifecycle_kind != "GAP_CLOSED":
            continue
        try:
            payload = json.loads(record.raw_payload_text, object_pairs_hook=_strict_object)
            details = payload.get("details", {}) if isinstance(payload, dict) else {}
            gap_sequence = details.get("gap_record_sequence") if isinstance(details, dict) else None
            previous_connection = (
                details.get("gap_connection_id") if isinstance(details, dict) else None
            )
            resumed_connection = (
                details.get("resumed_connection_id") if isinstance(details, dict) else None
            )
        except (json.JSONDecodeError, CaptureIntegrityError) as exc:
            raise CaptureIntegrityError("gap closure event has invalid details") from exc
        if isinstance(gap_sequence, bool) or not isinstance(gap_sequence, int):
            raise CaptureIntegrityError("gap closure event lacks a valid gap record sequence")
        gap_record = gap_record_by_sequence.get(gap_sequence)
        if (
            gap_record is None
            or gap_record.gap_class != "GAP_UNKNOWN"
            or gap_record.connection_id != previous_connection
            or record.connection_id != resumed_connection
            or gap_sequence in closed_gap_sequences
            or gap_sequence >= record.record_sequence
        ):
            raise CaptureIntegrityError("gap closure does not match a unique earlier unknown gap")
        closed_gap_sequences.add(gap_sequence)
    native_gap_events: dict[tuple[Any, ...], list[int]] = {}
    trade_gap_events: dict[tuple[Any, ...], list[int]] = {}
    for gap in records:
        if gap.lifecycle_kind != "GAP_DETECTED":
            continue
        try:
            payload = json.loads(gap.raw_payload_text, object_pairs_hook=_strict_object)
        except (json.JSONDecodeError, CaptureIntegrityError) as exc:
            raise CaptureIntegrityError("gap event has invalid lifecycle details") from exc
        details = payload.get("details", {}) if isinstance(payload, dict) else {}
        if not isinstance(details, dict):
            continue
        affected_channel = details.get("affected_channel")
        if not isinstance(affected_channel, str):
            continue
        if details.get("sequence_type") == "trade_seq":
            previous_sequence = details.get("previous_trade_sequence")
            observed_sequence = details.get("observed_trade_sequence")
            if (
                isinstance(previous_sequence, bool)
                or not isinstance(previous_sequence, int)
                or isinstance(observed_sequence, bool)
                or not isinstance(observed_sequence, int)
            ):
                raise CaptureIntegrityError("trade sequence gap lacks exact native identifiers")
            trade_gap_key = (
                gap.continuity_id,
                gap.connection_id,
                gap.instrument_id,
                affected_channel,
                previous_sequence,
                observed_sequence,
                gap.gap_class,
                gap.gap_first_missing_id,
                gap.gap_last_missing_id,
            )
            trade_gap_events.setdefault(trade_gap_key, []).append(gap.record_sequence)
            continue
        previous_sequence = details.get(
            "previous_observed_change_id", details.get("previous_change_id")
        )
        observed_sequence = details.get("observed_change_id")
        if (
            isinstance(previous_sequence, bool)
            or not isinstance(previous_sequence, int)
            or isinstance(observed_sequence, bool)
            or not isinstance(observed_sequence, int)
        ):
            continue
        native_gap_key = (
            gap.continuity_id,
            gap.connection_id,
            gap.instrument_id,
            affected_channel,
            previous_sequence,
            observed_sequence,
            gap.gap_class,
            gap.gap_first_missing_id,
            gap.gap_last_missing_id,
        )
        native_gap_events.setdefault(native_gap_key, []).append(gap.record_sequence)
    previous_native: dict[tuple[str, str, str], int] = {}
    previous_native_record_sequences: dict[tuple[str, str, str], int] = {}
    for record in records:
        if record.record_type != "market_data" or record.native_change_id is None:
            continue
        source_key = (record.continuity_id, record.channel_or_method, record.instrument_id or "")
        previous = previous_native.get(source_key)
        previous_record_sequence = previous_native_record_sequences.get(source_key, 0)
        expected_class: str | None = None
        first_missing: int | None = None
        last_missing: int | None = None
        if previous is not None:
            if record.native_change_id <= previous:
                expected_class = "GAP_UNKNOWN"
            elif (
                record.native_prev_change_id is not None
                and record.native_prev_change_id != previous
            ):
                # A predecessor mismatch is evidence of an integrity problem,
                # but numeric change-ID gaps do not prove an exact missing-ID
                # range unless the venue guarantees contiguous numbering.
                expected_class = "GAP_UNKNOWN"
        if expected_class is not None:
            key = (
                record.continuity_id,
                record.connection_id,
                record.instrument_id,
                record.channel_or_method,
                previous,
                record.native_change_id,
                expected_class,
                first_missing,
                last_missing,
            )
            candidates = native_gap_events.get(key, ())
            if not any(
                previous_record_sequence < gap_sequence < record.record_sequence
                for gap_sequence in candidates
            ):
                raise CaptureIntegrityError(
                    "native sequence discontinuity lacks its matching gap evidence"
                )
        previous_native[source_key] = record.native_change_id
        previous_native_record_sequences[source_key] = record.record_sequence
    previous_trade_sequences: dict[tuple[str, str, str], int] = {}
    previous_trade_record_sequences: dict[tuple[str, str, str], int] = {}
    for record in records:
        if record.record_type != "market_data" or not record.native_sequence_values:
            continue
        source_key = (record.continuity_id, record.channel_or_method, record.instrument_id or "")
        previous = previous_trade_sequences.get(source_key)
        previous_record_sequence = previous_trade_record_sequences.get(source_key, 0)
        for sequence in record.native_sequence_values:
            expected_trade_gap_class: str | None = None
            first_trade_missing: int | None = None
            last_trade_missing: int | None = None
            if previous is not None:
                if sequence <= previous:
                    expected_trade_gap_class = "GAP_UNKNOWN"
                elif sequence > previous + 1:
                    expected_trade_gap_class = "GAP_EXACT"
                    first_trade_missing = previous + 1
                    last_trade_missing = sequence - 1
            if expected_trade_gap_class is not None:
                gap_key = (
                    record.continuity_id,
                    record.connection_id,
                    record.instrument_id,
                    record.channel_or_method,
                    previous,
                    sequence,
                    expected_trade_gap_class,
                    first_trade_missing,
                    last_trade_missing,
                )
                candidates = trade_gap_events.get(gap_key, ())
                if not any(
                    previous_record_sequence < gap_sequence < record.record_sequence
                    for gap_sequence in candidates
                ):
                    raise CaptureIntegrityError(
                        "trade sequence discontinuity lacks matching gap evidence"
                    )
            previous = sequence
        if record.native_sequence_values:
            previous_trade_sequences[source_key] = record.native_sequence_values[-1]
            previous_trade_record_sequences[source_key] = record.record_sequence
    source_channels = set(manifest.source_channels)
    for record in records:
        if (
            record.record_type == "market_data"
            and record.channel_or_method not in PUBLIC_DERIBIT_METHOD_ALLOWLIST
            and record.channel_or_method not in {"heartbeat.heartbeat", "heartbeat.test_request"}
            and record.channel_or_method not in source_channels
        ):
            raise CaptureIntegrityError("raw record channel is absent from the sealed manifest")
        if record.lifecycle_kind == "PUBLIC_REQUEST_SENT" and record.transport in {
            "https",
            "websocket",
        }:
            try:
                request = json.loads(
                    record.raw_payload_text,
                    object_pairs_hook=_strict_object,
                    parse_constant=_reject_json_constant,
                )
            except (json.JSONDecodeError, CaptureIntegrityError) as exc:
                raise CaptureIntegrityError("stored outbound request is not strict JSON") from exc
            if (
                not isinstance(request, dict)
                or set(request) != {"jsonrpc", "id", "method", "params"}
                or request.get("jsonrpc") != "2.0"
                or isinstance(request.get("id"), bool)
                or not isinstance(request.get("id"), int)
                or request.get("method") != record.channel_or_method
                or record.channel_or_method not in manifest.source_methods
            ):
                raise CaptureIntegrityError(
                    "stored outbound request exceeds the sealed method scope"
                )
            try:
                validate_capture_request_params(
                    record.channel_or_method,
                    request.get("params"),
                    manifest.source_channels,
                    product_scope=manifest.product_scope,
                )
            except ValueError as exc:
                raise CaptureIntegrityError(
                    "stored outbound request exceeds the sealed scope"
                ) from exc
    market_count = sum(record.record_type == "market_data" for record in records)
    lifecycle_count = len(records) - market_count
    if (
        market_count != manifest.market_message_count
        or lifecycle_count != manifest.lifecycle_event_count
    ):
        raise CaptureIntegrityError("manifest message/lifecycle counts mismatch")
    gap_count = sum(record.lifecycle_kind == "GAP_DETECTED" for record in records)
    unknown_count = sum(
        record.lifecycle_kind == "GAP_DETECTED" and record.gap_class == "GAP_UNKNOWN"
        for record in records
    )
    if gap_count != manifest.gap_count or unknown_count != manifest.unknown_gap_count:
        raise CaptureIntegrityError("manifest gap summary mismatch")
    disconnect_count = sum(record.lifecycle_kind == "DISCONNECTED" for record in records)
    reconnect_count = sum(record.lifecycle_kind == "RECONNECTED" for record in records)
    if (disconnect_count, reconnect_count) != (manifest.disconnect_count, manifest.reconnect_count):
        raise CaptureIntegrityError("manifest continuity summary mismatch")
    available_times = [
        record.available_to_strategy_time
        for record in records
        if record.record_type == "market_data" and record.available_to_strategy_time is not None
    ]
    expected_time_bounds: tuple[datetime, datetime] | None = (
        (min(available_times), max(available_times)) if available_times else None
    )
    if manifest.time_bounds != expected_time_bounds:
        raise CaptureIntegrityError("manifest market-data time bounds mismatch")
    return VerifiedSession(directory, manifest, tuple(records), artifact_hash_by_sequence)


def load_session_manifest(directory: Path) -> CaptureManifest:
    directory = directory.resolve()
    path = directory / "session-manifest.json"
    if not path.exists():
        return verify_raw_session(directory).capture_manifest
    _read_json(path)
    try:
        manifest = CaptureManifest.model_validate_json(path.read_bytes())
    except ValidationError as exc:
        raise CaptureIntegrityError(f"session manifest failed validation: {exc}") from exc
    base = verify_raw_session(directory).capture_manifest
    base_path = directory / "capture-manifest.json"
    if manifest.capture_session_id != base.capture_session_id:
        raise CaptureIntegrityError("final manifest belongs to a different capture session")
    if manifest.raw_capture_manifest_sha256 != hashlib.sha256(base_path.read_bytes()).hexdigest():
        raise CaptureIntegrityError("final session manifest does not match raw capture manifest")
    if (
        manifest.raw_artifacts != base.raw_artifacts
        or manifest.capture_config_hash != base.capture_config_hash
    ):
        raise CaptureIntegrityError("final session manifest changes sealed raw identity")
    if manifest.normalized_artifact_id is not None:
        normalized = directory / "normalized.jsonl"
        if (
            not normalized.exists()
            or hashlib.sha256(normalized.read_bytes()).hexdigest()
            != manifest.normalized_artifact_sha256
        ):
            raise CaptureIntegrityError("normalized artifact is missing or has a hash mismatch")
    return manifest
