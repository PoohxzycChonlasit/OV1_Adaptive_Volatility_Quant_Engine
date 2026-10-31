"""Strict, index-only BTC_USDC capture assessment using existing raw replay."""

from __future__ import annotations

import json
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation
from enum import StrEnum
from pathlib import Path
from typing import Any

from ov1.market.data import (
    DERIVATIVE_PRODUCT_SCOPE,
    MANIFEST_SCHEMA_VERSION_V2,
    NORMALIZER_VERSION_V2,
    NormalizedIndexPrice,
    RawCaptureRecord,
    canonical_json,
    require_utc,
    sha256_text,
    utc_from_epoch_ms,
)
from ov1.market.normalize import NormalizationError, replay_session
from ov1.market.storage import CaptureIntegrityError, VerifiedSession, verify_raw_session

BTC_USDC_INDEX_CHANNEL = "deribit_price_index.btc_usdc"
_DURABILITY_EVENT = "INDEX_ROW_POST_FSYNC_OBSERVED"
_DURABILITY_SEMANTICS = "OBSERVED_AFTER_RAW_RECORD_FILE_FSYNC_RETURNED"
_PROTOCOL_MARKET_RECORDS = {
    "public/subscribe",
    "public/test",
    "heartbeat.heartbeat",
    "heartbeat.test_request",
}


class IndexReferenceClassification(StrEnum):
    RAW_INDEX_OBSERVED = "RAW_INDEX_OBSERVED"
    CAUSAL_REFERENCE_QUALIFIED = "CAUSAL_REFERENCE_QUALIFIED"
    REFERENCE_REJECTED = "REFERENCE_REJECTED"
    COMPLETENESS_UNKNOWN = "COMPLETENESS_UNKNOWN"


@dataclass(frozen=True, slots=True)
class IndexReferenceCandidate:
    record_id: str
    raw_record_sequence: int
    raw_record_sha256: str
    price_usdc_per_btc: Decimal
    venue_event_time_utc: datetime
    local_received_time_utc: datetime
    local_ingested_time_utc: datetime
    available_to_strategy_time_utc: datetime
    first_durable_observation_utc: datetime


@dataclass(frozen=True, slots=True)
class IndexReferenceAssessment:
    capture_session_id: str | None
    decision_cutoff_utc: datetime
    classifications: tuple[IndexReferenceClassification, ...]
    candidate: IndexReferenceCandidate | None
    cutoff_prefix_raw_record_sequences: tuple[int, ...]
    observed_timestamp_deltas_ms: tuple[int, ...]
    freshness_policy: str
    venue_completeness: str
    clock_synchronization: str
    event_to_local_latency: str
    rejection_reasons: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class _ParsedNotification:
    index_name: str
    price: Decimal
    timestamp_ms: int
    event_time_utc: datetime


@dataclass(frozen=True, slots=True)
class _DurabilityObservation:
    marker: RawCaptureRecord
    observed_at_utc: datetime
    market_record_sha256: str


def _strict_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON key: {key}")
        result[key] = value
    return result


def _reject_json_constant(value: str) -> None:
    raise ValueError(f"invalid JSON constant: {value}")


def _strict_payload(raw_text: str) -> Any:
    return json.loads(
        raw_text,
        parse_float=Decimal,
        parse_int=int,
        parse_constant=_reject_json_constant,
        object_pairs_hook=_strict_object,
    )


def _parse_index_notification(record: RawCaptureRecord) -> _ParsedNotification:
    if record.channel_or_method != BTC_USDC_INDEX_CHANNEL:
        raise ValueError("market record is not from the exact BTC_USDC index channel")
    payload = _strict_payload(record.raw_payload_text)
    if not isinstance(payload, dict) or payload.get("method") != "subscription":
        raise ValueError("index record is not a subscription notification")
    params = payload.get("params")
    if not isinstance(params, dict) or params.get("channel") != BTC_USDC_INDEX_CHANNEL:
        raise ValueError("notification channel does not match the exact BTC_USDC index channel")
    data = params.get("data")
    if not isinstance(data, dict) or data.get("index_name") != "btc_usdc":
        raise ValueError("index notification does not identify btc_usdc")
    timestamp = data.get("timestamp")
    if isinstance(timestamp, bool) or not isinstance(timestamp, int) or timestamp < 0:
        raise ValueError(
            "index notification timestamp must be a nonnegative Unix millisecond integer"
        )
    value = data.get("price")
    if isinstance(value, bool) or not isinstance(value, (str, int, Decimal)):
        raise ValueError("index notification price must be a finite decimal")
    try:
        price = value if isinstance(value, Decimal) else Decimal(str(value))
        event_time = utc_from_epoch_ms(timestamp)
    except (InvalidOperation, ValueError, OverflowError, OSError) as exc:
        raise ValueError("index notification has an invalid price or venue timestamp") from exc
    if not price.is_finite() or price <= 0:
        raise ValueError("index notification price must be finite and positive")
    if record.event_time != event_time:
        raise ValueError("raw venue timestamp differs from the retained event_time")
    return _ParsedNotification("btc_usdc", price, timestamp, event_time)


def _lifecycle_details(record: RawCaptureRecord) -> dict[str, Any]:
    payload = _strict_payload(record.raw_payload_text)
    if (
        not isinstance(payload, dict)
        or payload.get("lifecycle_kind") != record.lifecycle_kind
        or not isinstance(payload.get("details"), dict)
    ):
        raise ValueError("lifecycle details do not match their typed event")
    return payload["details"]


def _durability_observations(
    records: tuple[RawCaptureRecord, ...],
) -> dict[int, list[_DurabilityObservation]]:
    observed: dict[int, list[_DurabilityObservation]] = defaultdict(list)
    for marker in records:
        if marker.lifecycle_kind != _DURABILITY_EVENT:
            continue
        details = _lifecycle_details(marker)
        sequence = details.get("market_record_sequence")
        record_hash = details.get("market_record_sha256")
        timestamp_text = details.get("durability_observed_at_utc")
        if (
            isinstance(sequence, bool)
            or not isinstance(sequence, int)
            or sequence < 1
            or not isinstance(record_hash, str)
            or not isinstance(timestamp_text, str)
            or details.get("durability_semantics") != _DURABILITY_SEMANTICS
        ):
            raise ValueError("index durability marker is incomplete or has invalid semantics")
        try:
            observed_at = require_utc(
                datetime.fromisoformat(timestamp_text.replace("Z", "+00:00")),
                "durability_observed_at_utc",
            )
        except (ValueError, TypeError) as exc:
            raise ValueError("index durability marker timestamp is not explicit UTC") from exc
        observed[sequence].append(_DurabilityObservation(marker, observed_at, record_hash))
    return observed


def _failure(
    cutoff: datetime,
    reasons: list[str],
    *,
    session_id: str | None = None,
    observed: bool = False,
    candidate: IndexReferenceCandidate | None = None,
    prefix: tuple[int, ...] = (),
    timestamp_deltas_ms: tuple[int, ...] = (),
    freshness_policy: str = "UNKNOWN_PHYSICAL_REFERENCE_MAX_AGE_UNSPECIFIED",
) -> IndexReferenceAssessment:
    classifications = [IndexReferenceClassification.COMPLETENESS_UNKNOWN]
    if observed:
        classifications.append(IndexReferenceClassification.RAW_INDEX_OBSERVED)
    classifications.append(IndexReferenceClassification.REFERENCE_REJECTED)
    return IndexReferenceAssessment(
        capture_session_id=session_id,
        decision_cutoff_utc=cutoff,
        classifications=tuple(classifications),
        candidate=candidate,
        cutoff_prefix_raw_record_sequences=prefix,
        observed_timestamp_deltas_ms=timestamp_deltas_ms,
        freshness_policy=freshness_policy,
        venue_completeness="UNKNOWN_NO_VENUE_SEQUENCE_OR_VERIFIED_CADENCE_GUARANTEE",
        clock_synchronization="UNKNOWN",
        event_to_local_latency="UNKNOWN",
        rejection_reasons=tuple(sorted(set(reasons))),
    )


def _assess_verified_session(
    session: VerifiedSession,
    replayed: tuple[Any, ...],
    cutoff: datetime,
    max_age: timedelta | None,
) -> IndexReferenceAssessment:
    reasons: list[str] = []
    records = session.records
    index_records = tuple(
        record
        for record in records
        if record.record_type == "market_data"
        and record.channel_or_method == BTC_USDC_INDEX_CHANNEL
    )
    observed = bool(index_records)
    manifest = session.capture_manifest
    if (
        manifest.product_scope != DERIVATIVE_PRODUCT_SCOPE
        or manifest.manifest_schema_version != MANIFEST_SCHEMA_VERSION_V2
        or manifest.normalizer_version != NORMALIZER_VERSION_V2
        or manifest.source_channels != (BTC_USDC_INDEX_CHANNEL,)
        or manifest.instrument_ids
    ):
        reasons.append("CAPTURE_SCOPE_IS_NOT_EXACT_INDEX_ONLY")

    normalized_by_sequence: dict[int, list[Any]] = defaultdict(list)
    for item in replayed:
        if isinstance(item.payload, NormalizedIndexPrice):
            normalized_by_sequence[item.raw_record_sequence].append(item)

    for record in records:
        if record.record_type != "market_data":
            continue
        if record.channel_or_method not in _PROTOCOL_MARKET_RECORDS | {BTC_USDC_INDEX_CHANNEL}:
            reasons.append("UNAUTHORIZED_MARKET_CHANNEL_PRESENT")

    requested = []
    confirmed = []
    stop_records: list[RawCaptureRecord] = []
    for record in records:
        try:
            if record.lifecycle_kind == "SUBSCRIPTION_REQUESTED":
                requested.append(_lifecycle_details(record).get("channels"))
            elif record.lifecycle_kind == "SUBSCRIPTION_CONFIRMED":
                confirmed.append(_lifecycle_details(record).get("channels"))
            elif record.lifecycle_kind == "CAPTURE_STOPPED":
                stop_records.append(record)
        except (ValueError, TypeError, json.JSONDecodeError):
            reasons.append(f"INVALID_LIFECYCLE_DETAILS:{record.record_sequence}")
    if requested != [[BTC_USDC_INDEX_CHANNEL]] or confirmed != [[BTC_USDC_INDEX_CHANNEL]]:
        reasons.append("EXACT_INDEX_SUBSCRIPTION_NOT_CONFIRMED")
    if len(stop_records) != 1:
        reasons.append("CAPTURE_SESSION_STOP_STATE_IS_INCOMPLETE")
    else:
        try:
            stop_details = _lifecycle_details(stop_records[0])
        except ValueError:
            stop_details = {}
            reasons.append("CAPTURE_STOP_DETAILS_INVALID")
        if (
            stop_details.get("capture_mode") != "BTC_USDC_INDEX_ONLY"
            or stop_details.get("stop_reason") != "DURATION_ELAPSED"
            or stop_details.get("subscription_confirmed") is not True
            or stop_details.get("index_data_received") is not True
        ):
            reasons.append("CAPTURE_SESSION_PARTIAL_OR_NOT_DURATION_COMPLETE")

    if any(
        record.lifecycle_kind in {"GAP_DETECTED", "DISCONNECTED", "CONNECTION_FAILED"}
        for record in records
    ):
        reasons.append("OBSERVED_DISCONNECT_OR_CONTINUITY_GAP")

    try:
        durable_by_sequence = _durability_observations(records)
    except (ValueError, TypeError, json.JSONDecodeError) as exc:
        durable_by_sequence = {}
        reasons.append(f"INVALID_DURABILITY_MARKER:{type(exc).__name__}")
    index_sequences = {record.record_sequence for record in index_records}
    if set(durable_by_sequence) - index_sequences:
        reasons.append("ORPHAN_DURABILITY_OBSERVATION_PRESENT")

    indexed: list[tuple[RawCaptureRecord, _ParsedNotification, Any, datetime]] = []
    previous_timestamp: int | None = None
    price_by_timestamp: dict[int, Decimal] = {}
    prefix_sequences: list[int] = []
    timestamp_deltas_ms: list[int] = []
    for raw in index_records:
        try:
            parsed = _parse_index_notification(raw)
            received = require_utc(raw.received_time, "received_time")
            ingested = require_utc(raw.ingested_time, "ingested_time")
            available = require_utc(raw.available_to_strategy_time, "available_to_strategy_time")
            if not received <= ingested <= available:
                raise ValueError(
                    "local receipt, ingestion and availability timestamps are unordered"
                )
            if parsed.event_time_utc > available:
                raise ValueError("venue event timestamp is later than local strategy availability")
        except (ValueError, TypeError, OverflowError, OSError, json.JSONDecodeError) as exc:
            reasons.append(f"INVALID_INDEX_OBSERVATION:{raw.record_sequence}:{type(exc).__name__}")
            continue

        matches = normalized_by_sequence.get(raw.record_sequence, [])
        if (
            len(matches) != 1
            or not isinstance(matches[0].payload, NormalizedIndexPrice)
            or matches[0].payload.index_name != parsed.index_name
            or matches[0].payload.price != parsed.price
            or matches[0].event_time != parsed.event_time_utc
        ):
            reasons.append(f"NORMALIZED_REPLAY_MISMATCH:{raw.record_sequence}")
            continue

        markers = durable_by_sequence.get(raw.record_sequence, [])
        if len(markers) != 1:
            reasons.append(f"DURABILITY_OBSERVATION_MISSING_OR_DUPLICATE:{raw.record_sequence}")
            continue
        observation = markers[0]
        if (
            observation.marker.record_sequence != raw.record_sequence + 1
            or observation.marker.continuity_id != raw.continuity_id
            or observation.marker.connection_id != raw.connection_id
            or observation.market_record_sha256 != sha256_text(canonical_json(raw))
            or observation.observed_at_utc < available
        ):
            reasons.append(f"DURABILITY_OBSERVATION_NOT_BOUND_OR_ORDERED:{raw.record_sequence}")
            continue

        if available > cutoff:
            continue
        # This conservative physical-reference evidence gate is stricter than
        # strategy availability: retained proof must also be durable by cutoff.
        if observation.observed_at_utc > cutoff:
            reasons.append(f"DURABILITY_OBSERVATION_AFTER_DECISION_CUTOFF:{raw.record_sequence}")
            continue
        prefix_sequences.append(raw.record_sequence)
        if previous_timestamp is not None:
            timestamp_deltas_ms.append(parsed.timestamp_ms - previous_timestamp)
        if parsed.timestamp_ms in price_by_timestamp:
            prior_price = price_by_timestamp[parsed.timestamp_ms]
            if prior_price != parsed.price:
                reasons.append(f"CONFLICTING_SAME_TIMESTAMP_PRICES:{raw.record_sequence}")
            else:
                reasons.append(f"DUPLICATE_EVENT_IDENTITY:{raw.record_sequence}")
        elif previous_timestamp is not None and parsed.timestamp_ms < previous_timestamp:
            reasons.append(f"NONMONOTONIC_VENUE_EVENT_TIME:{raw.record_sequence}")
        price_by_timestamp[parsed.timestamp_ms] = parsed.price
        previous_timestamp = parsed.timestamp_ms
        indexed.append((raw, parsed, matches[0], observation.observed_at_utc))

    candidate: IndexReferenceCandidate | None = None
    freshness_policy = (
        "UNKNOWN_PHYSICAL_REFERENCE_MAX_AGE_UNSPECIFIED"
        if max_age is None
        else f"EXPLICIT_MAX_AGE_{max_age.total_seconds():g}_SECONDS"
    )
    if indexed:
        raw, parsed, normalized, durable_at = max(
            indexed, key=lambda item: (item[0].available_to_strategy_time, item[0].record_sequence)
        )
        candidate = IndexReferenceCandidate(
            record_id=normalized.record_id,
            raw_record_sequence=raw.record_sequence,
            raw_record_sha256=sha256_text(canonical_json(raw)),
            price_usdc_per_btc=parsed.price,
            venue_event_time_utc=parsed.event_time_utc,
            local_received_time_utc=raw.received_time,
            local_ingested_time_utc=raw.ingested_time,
            available_to_strategy_time_utc=raw.available_to_strategy_time,
            first_durable_observation_utc=durable_at,
        )
        if max_age is None:
            reasons.append("PHYSICAL_REFERENCE_FRESHNESS_POLICY_UNKNOWN")
        elif (
            cutoff - candidate.available_to_strategy_time_utc > max_age
            or cutoff - candidate.venue_event_time_utc > max_age
        ):
            reasons.append("EXPLICIT_CUTOFF_FRESHNESS_LIMIT_EXCEEDED")
    else:
        reasons.append("NO_CAUSAL_INDEX_OBSERVATION_AVAILABLE_BY_CUTOFF")

    # The channel has no retained venue sequence or verified cadence guarantee.
    # Local record_sequence proves only the order of retained records, not completeness.
    reasons.append("VENUE_COMPLETENESS_UNKNOWN_NO_SEQUENCE_OR_CADENCE_GUARANTEE")
    return _failure(
        cutoff,
        reasons,
        session_id=manifest.capture_session_id,
        observed=observed,
        candidate=candidate,
        prefix=tuple(prefix_sequences),
        timestamp_deltas_ms=tuple(timestamp_deltas_ms),
        freshness_policy=freshness_policy,
    )


def assess_index_only_capture(
    session_directory: Path,
    *,
    decision_cutoff_utc: datetime,
    max_age: timedelta | None = None,
) -> IndexReferenceAssessment:
    """Replay a sealed index-only session and fail closed on incomplete source authority."""
    cutoff = require_utc(decision_cutoff_utc, "decision_cutoff_utc")
    if max_age is not None and (not isinstance(max_age, timedelta) or max_age < timedelta(0)):
        raise ValueError("max_age must be a nonnegative timedelta when supplied")
    try:
        session = verify_raw_session(session_directory)
    except (CaptureIntegrityError, OSError, ValueError) as exc:
        return _failure(
            cutoff,
            [f"RAW_SESSION_OR_REPLAY_REJECTED:{type(exc).__name__}"],
        )
    try:
        replayed = replay_session(session_directory)
    except (CaptureIntegrityError, NormalizationError, OSError, ValueError) as exc:
        observed = any(
            record.record_type == "market_data"
            and record.channel_or_method == BTC_USDC_INDEX_CHANNEL
            for record in session.records
        )
        return _failure(
            cutoff,
            [f"RAW_SESSION_OR_REPLAY_REJECTED:{type(exc).__name__}"],
            session_id=session.capture_manifest.capture_session_id,
            observed=observed,
        )
    return _assess_verified_session(session, replayed, cutoff, max_age)
