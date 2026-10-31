"""Offline-only ungrouped BTC USDC option-book profile and reducer.

This module is deliberately not wired into a transport, capture entrypoint,
production channel allowlist, or S2 profile. Amounts are retained as exact
decimals under the options-specific underlying-coin documentation inference;
no future amount semantics or conversion is represented here.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any, Literal

from ov1.market.data import is_allowlisted_option_id

REDUCER_VERSION = "ov1.ungrouped_options_book_reducer.v1"
PROFILE_VERSION = "ov1.ungrouped_options_offline_profile.v1"
CAPS_VERSION = "ov1.ungrouped_options_reducer_caps.v1"

# These hard ceilings do not exceed the existing capture/session limits.
EXISTING_MAX_FRAME_BYTES = 4 * 1024 * 1024
EXISTING_MAX_SESSION_BYTES = 512 * 1024 * 1024
EXISTING_MAX_RECORDS = 50_000

# Smaller prototype-only ceilings. They are safety limits, not depth claims,
# measured resource requirements, or benchmark results.
PROTOTYPE_MAX_SESSION_BYTES = 64 * 1024 * 1024
PROTOTYPE_MAX_RECORDS = 10_000
PROTOTYPE_MAX_EPOCHS = 128
PROTOTYPE_MAX_ACTIONS_PER_MESSAGE = 10_000
PROTOTYPE_MAX_LEVELS_PER_SIDE = 4_096
PROTOTYPE_MAX_AGGREGATE_LEVELS = 8_192
PROTOTYPE_MAX_STAGED_LEVELS = 16_384
PROTOTYPE_MAX_NUMERIC_TOKEN_CHARS = 128
PROTOTYPE_MAX_NUMERIC_DIGITS = 64
PROTOTYPE_MAX_ABS_DECIMAL_EXPONENT = 100


class UngroupedBookError(ValueError):
    """A fail-closed rejection with a stable local diagnostic code."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code


@dataclass(frozen=True, slots=True)
class OfflineOptionsProfile:
    """Nonlaunchable, one-instrument synthetic profile for an option book."""

    instrument_id: str
    profile_version: str = PROFILE_VERSION
    product_scope: Literal["BTC_LINEAR_USDC_OPTIONS"] = "BTC_LINEAR_USDC_OPTIONS"
    channel_template: str = "book.{instrument_id}.100ms"
    fixture_only: bool = True
    network_enabled: bool = False
    capture_enabled: bool = False
    production_allowlist_enabled: bool = False
    includes_future: bool = False
    complete_s2_profile: bool = False

    def __post_init__(self) -> None:
        if not is_allowlisted_option_id(self.instrument_id):
            raise ValueError("offline profile requires one BTC_USDC option instrument")
        if (
            self.profile_version != PROFILE_VERSION
            or self.product_scope != "BTC_LINEAR_USDC_OPTIONS"
            or self.channel_template != "book.{instrument_id}.100ms"
            or not self.fixture_only
            or self.network_enabled
            or self.capture_enabled
            or self.production_allowlist_enabled
            or self.includes_future
            or self.complete_s2_profile
        ):
            raise ValueError("offline options profile safety boundary cannot be relaxed")

    @property
    def channel(self) -> str:
        return self.channel_template.format(instrument_id=self.instrument_id)


@dataclass(frozen=True, slots=True)
class ReducerCaps:
    """Finite parser, state, staging, and replay ceilings for this prototype."""

    max_message_bytes: int = EXISTING_MAX_FRAME_BYTES
    max_total_raw_bytes: int = PROTOTYPE_MAX_SESSION_BYTES
    max_replay_records: int = PROTOTYPE_MAX_RECORDS
    max_epochs: int = PROTOTYPE_MAX_EPOCHS
    max_actions_per_message: int = PROTOTYPE_MAX_ACTIONS_PER_MESSAGE
    max_levels_per_side: int = PROTOTYPE_MAX_LEVELS_PER_SIDE
    max_aggregate_levels: int = PROTOTYPE_MAX_AGGREGATE_LEVELS
    max_staged_levels: int = PROTOTYPE_MAX_STAGED_LEVELS
    max_numeric_token_chars: int = PROTOTYPE_MAX_NUMERIC_TOKEN_CHARS
    max_numeric_digits: int = PROTOTYPE_MAX_NUMERIC_DIGITS
    max_abs_decimal_exponent: int = PROTOTYPE_MAX_ABS_DECIMAL_EXPONENT
    caps_version: str = CAPS_VERSION

    def __post_init__(self) -> None:
        numeric_fields = (
            self.max_message_bytes,
            self.max_total_raw_bytes,
            self.max_replay_records,
            self.max_epochs,
            self.max_actions_per_message,
            self.max_levels_per_side,
            self.max_aggregate_levels,
            self.max_staged_levels,
            self.max_numeric_token_chars,
            self.max_numeric_digits,
            self.max_abs_decimal_exponent,
        )
        if any(
            isinstance(value, bool) or not isinstance(value, int) or value <= 0
            for value in numeric_fields
        ):
            raise ValueError("all reducer caps must be positive integers")
        if (
            self.caps_version != CAPS_VERSION
            or self.max_message_bytes > EXISTING_MAX_FRAME_BYTES
            or self.max_total_raw_bytes
            > min(PROTOTYPE_MAX_SESSION_BYTES, EXISTING_MAX_SESSION_BYTES)
            or self.max_replay_records > min(PROTOTYPE_MAX_RECORDS, EXISTING_MAX_RECORDS)
            or self.max_epochs > PROTOTYPE_MAX_EPOCHS
            or self.max_actions_per_message > PROTOTYPE_MAX_ACTIONS_PER_MESSAGE
            or self.max_levels_per_side > PROTOTYPE_MAX_LEVELS_PER_SIDE
            or self.max_aggregate_levels > PROTOTYPE_MAX_AGGREGATE_LEVELS
            or self.max_staged_levels > PROTOTYPE_MAX_STAGED_LEVELS
            or self.max_numeric_token_chars > PROTOTYPE_MAX_NUMERIC_TOKEN_CHARS
            or self.max_numeric_digits > PROTOTYPE_MAX_NUMERIC_DIGITS
            or self.max_abs_decimal_exponent > PROTOTYPE_MAX_ABS_DECIMAL_EXPONENT
            or self.max_aggregate_levels > 2 * self.max_levels_per_side
            or self.max_staged_levels < 2 * self.max_aggregate_levels
        ):
            raise ValueError("reducer caps cannot exceed or contradict the prototype ceilings")


@dataclass(frozen=True, slots=True)
class PipelineTimes:
    """Distinct local receipt, ingest, durable-write, and availability times."""

    received_at_ms: int | None
    ingested_at_ms: int | None
    durable_write_at_ms: int | None
    available_at_ms: int | None


@dataclass(frozen=True, slots=True)
class BookLevel:
    price: Decimal
    amount_btc: Decimal


@dataclass(frozen=True, slots=True)
class BookState:
    instrument_id: str
    epoch_id: str
    change_id: int
    source_timestamp_ms: int
    received_at_ms: int
    ingested_at_ms: int
    durable_write_at_ms: int
    available_at_ms: int
    bids: tuple[BookLevel, ...]
    asks: tuple[BookLevel, ...]


@dataclass(frozen=True, slots=True)
class RawBookEvidence:
    """Immutable raw fixture bytes and identity; over-cap bytes are not retained."""

    sequence: int
    raw_payload: bytes | None
    raw_sha256: str | None
    raw_size_bytes: int
    retained: bool
    retention_failure: str | None
    source_timestamp_ms: int | None
    pipeline_times: PipelineTimes
    change_id: int | None = None
    prev_change_id: int | None = None
    message_type: str | None = None


@dataclass(frozen=True, slots=True)
class EpochTranscript:
    epoch_id: str
    status: Literal["RESET", "FAILED", "CUTOFF_FROZEN", "AWAITING_SNAPSHOT", "HEALTHY"]
    failure_code: str | None
    events: tuple[RawBookEvidence, ...]
    last_change_id: int | None


@dataclass(frozen=True, slots=True)
class ReplayIdentity:
    profile_version: str
    reducer_version: str
    caps_version: str
    cap_configuration: tuple[tuple[str, int], ...]
    channel: str
    instrument_id: str
    epoch_id: str
    event_count: int
    event_hashes: tuple[str, ...]
    event_change_ids: tuple[int | None, ...]
    event_prev_change_ids: tuple[int | None, ...]
    event_message_types: tuple[str | None, ...]
    final_change_id: int
    final_state_sha256: str
    replay_sha256: str


@dataclass(frozen=True, slots=True)
class CutoffAssessment:
    cutoff_ms: int
    local_checks_passed: bool
    terminal_completeness: Literal["UNKNOWN"]
    strategy_eligible: Literal[False]
    reason: str


@dataclass(frozen=True, slots=True)
class _Action:
    action: Literal["new", "change", "delete"]
    price: Decimal
    amount_btc: Decimal


def _canonical_json(value: object) -> bytes:
    return json.dumps(
        value,
        ensure_ascii=False,
        allow_nan=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")


def _decimal_string(value: Decimal) -> str:
    return format(value, "f")


class UngroupedOptionsBookReducer:
    """Bounded full-depth reducer for synthetic ungrouped option-book fixtures."""

    def __init__(
        self,
        profile: OfflineOptionsProfile,
        caps: ReducerCaps | None = None,
    ) -> None:
        self.profile = profile
        self.caps = caps or ReducerCaps()
        self._epoch_id: str | None = None
        self._status: Literal[
            "NO_EPOCH", "AWAITING_SNAPSHOT", "HEALTHY", "FAILED", "CUTOFF_FROZEN"
        ] = "NO_EPOCH"
        self._failure_code: str | None = None
        self._book: BookState | None = None
        self._events: list[RawBookEvidence] = []
        self._completed_epochs: list[EpochTranscript] = []
        self._used_epoch_ids: set[str] = set()
        self._total_raw_bytes = 0
        self._total_messages = 0
        self._last_pipeline_times: PipelineTimes | None = None
        self._cutoff_assessment: CutoffAssessment | None = None

    @property
    def status(self) -> str:
        return self._status

    @property
    def failure_code(self) -> str | None:
        return self._failure_code

    @property
    def book(self) -> BookState | None:
        """Return only a nonfailed local state; this profile never grants strategy authority."""
        if self._status in {"HEALTHY", "CUTOFF_FROZEN"}:
            return self._book
        return None

    @property
    def diagnostic_last_committed_book(self) -> BookState | None:
        """Expose the last atomic commit for test/audit diagnostics, never eligibility."""
        return self._book

    @property
    def current_events(self) -> tuple[RawBookEvidence, ...]:
        return tuple(self._events)

    @property
    def epoch_history(self) -> tuple[EpochTranscript, ...]:
        completed = tuple(self._completed_epochs)
        if self._epoch_id is None:
            return completed
        if self._status == "NO_EPOCH":
            return completed
        return completed + (self._transcript(self._status),)

    def begin_epoch(self, epoch_id: str) -> None:
        if not isinstance(epoch_id, str) or not epoch_id or len(epoch_id) > 128:
            raise UngroupedBookError("INVALID_EPOCH_ID", "epoch id must contain 1..128 characters")
        if epoch_id in self._used_epoch_ids:
            raise UngroupedBookError("EPOCH_ID_REUSED", "epoch ids must be unique")
        if len(self._used_epoch_ids) >= self.caps.max_epochs:
            self._fail("EPOCH_CAP")
            raise UngroupedBookError(
                "EPOCH_CAP", "recovery epochs exceed the local bounded history"
            )
        if self._epoch_id is not None:
            if self._status == "FAILED":
                prior_status: Literal["RESET", "FAILED", "CUTOFF_FROZEN"] = "FAILED"
            elif self._status == "CUTOFF_FROZEN":
                prior_status = "CUTOFF_FROZEN"
            else:
                prior_status = "RESET"
            self._completed_epochs.append(self._transcript(prior_status))
        self._used_epoch_ids.add(epoch_id)
        self._epoch_id = epoch_id
        self._status = "AWAITING_SNAPSHOT"
        self._failure_code = None
        self._book = None
        self._events = []
        self._last_pipeline_times = None
        self._cutoff_assessment = None

    def apply_raw(self, raw_payload: bytes, pipeline_times: PipelineTimes) -> BookState:
        if self._epoch_id is None:
            raise UngroupedBookError(
                "NO_ACTIVE_EPOCH", "begin a distinct epoch before applying input"
            )
        evidence = self._retain_input(raw_payload, pipeline_times)
        if self._status == "CUTOFF_FROZEN":
            self._fail("POST_CUTOFF_REPAIR")
            raise UngroupedBookError(
                "POST_CUTOFF_REPAIR", "a later message cannot revise the immutable cutoff"
            )
        if self._status == "FAILED":
            raise UngroupedBookError(
                "FAILED_EPOCH_TERMINAL", "failed epoch accepts no state-repair messages"
            )
        if self._status not in {"AWAITING_SNAPSHOT", "HEALTHY"}:
            self._fail("INVALID_EPOCH_STATE")
            raise UngroupedBookError("INVALID_EPOCH_STATE", "epoch is not accepting messages")

        try:
            value = self._parse_payload(raw_payload)
            body = self._extract_body(value)
            source_timestamp = self._required_int(body.get("timestamp"), "MISSING_SOURCE_TIME")
            evidence = self._update_evidence_timestamp(evidence, source_timestamp)
            self._validate_times(source_timestamp, pipeline_times)
            self._validate_pipeline_sequence(pipeline_times)
            self._validate_identity(body)
            change_id = self._required_int(body.get("change_id"), "INVALID_CHANGE_ID")
            previous_raw = body.get("prev_change_id")
            previous_id = (
                previous_raw
                if isinstance(previous_raw, int)
                and not isinstance(previous_raw, bool)
                and previous_raw >= 0
                else None
            )
            message_type_raw = body.get("type")
            message_type = message_type_raw if isinstance(message_type_raw, str) else None
            evidence = self._update_evidence_ids(evidence, change_id, previous_id, message_type)
            bids_raw = body.get("bids")
            asks_raw = body.get("asks")
            if not isinstance(bids_raw, list) or not isinstance(asks_raw, list):
                raise UngroupedBookError("INVALID_SNAPSHOT_OR_DELTA", "both sides must be arrays")

            if self._status == "AWAITING_SNAPSHOT":
                book = self._make_snapshot(
                    body, bids_raw, asks_raw, change_id, source_timestamp, pipeline_times
                )
            else:
                book = self._make_delta(
                    body, bids_raw, asks_raw, change_id, source_timestamp, pipeline_times
                )
            self._book = book
            self._last_pipeline_times = pipeline_times
            self._status = "HEALTHY"
            return book
        except UngroupedBookError as exc:
            self._fail(exc.code)
            raise
        except (
            InvalidOperation,
            RecursionError,
            OverflowError,
            UnicodeDecodeError,
            json.JSONDecodeError,
        ) as exc:
            self._fail("MALFORMED_PAYLOAD")
            raise UngroupedBookError(
                "MALFORMED_PAYLOAD", "fixture payload is not safely parseable"
            ) from exc
        except Exception as exc:
            self._fail("REDUCER_REJECTED_INPUT")
            raise UngroupedBookError(
                "REDUCER_REJECTED_INPUT", "unexpected input shape failed closed"
            ) from exc

    def finalize_cutoff(self, cutoff_ms: int) -> CutoffAssessment:
        if isinstance(cutoff_ms, bool) or not isinstance(cutoff_ms, int) or cutoff_ms < 0:
            self._fail("INVALID_CUTOFF")
            return CutoffAssessment(
                cutoff_ms=0,
                local_checks_passed=False,
                terminal_completeness="UNKNOWN",
                strategy_eligible=False,
                reason="INVALID_CUTOFF",
            )
        if self._cutoff_assessment is not None:
            if cutoff_ms == self._cutoff_assessment.cutoff_ms:
                return self._cutoff_assessment
            self._fail("CUTOFF_IMMUTABLE")
            return CutoffAssessment(
                cutoff_ms=cutoff_ms,
                local_checks_passed=False,
                terminal_completeness="UNKNOWN",
                strategy_eligible=False,
                reason="CUTOFF_IMMUTABLE",
            )
        if self._status != "HEALTHY" or self._book is None:
            self._fail("NO_HEALTHY_BOOK_AT_CUTOFF")
            return CutoffAssessment(
                cutoff_ms=cutoff_ms,
                local_checks_passed=False,
                terminal_completeness="UNKNOWN",
                strategy_eligible=False,
                reason="NO_HEALTHY_BOOK_AT_CUTOFF",
            )

        book = self._book
        if book.source_timestamp_ms > cutoff_ms or book.available_at_ms > cutoff_ms:
            self._fail("POST_CUTOFF_INPUT")
            reason = "POST_CUTOFF_INPUT"
            local_checks_passed = False
        elif cutoff_ms - book.source_timestamp_ms > 100:
            self._fail("STALE_AT_CUTOFF")
            reason = "STALE_AT_CUTOFF"
            local_checks_passed = False
        else:
            self._status = "CUTOFF_FROZEN"
            reason = "TERMINAL_COMPLETENESS_UNKNOWN"
            local_checks_passed = True
        assessment = CutoffAssessment(
            cutoff_ms=cutoff_ms,
            local_checks_passed=local_checks_passed,
            terminal_completeness="UNKNOWN",
            strategy_eligible=False,
            reason=reason,
        )
        self._cutoff_assessment = assessment
        return assessment

    def replay_identity(self) -> ReplayIdentity:
        if (
            self._epoch_id is None
            or self._book is None
            or self._status not in {"HEALTHY", "CUTOFF_FROZEN"}
        ):
            raise UngroupedBookError(
                "REPLAY_NOT_ELIGIBLE", "replay identity requires a nonfailed reconstructed epoch"
            )
        if any(
            not event.retained or event.raw_payload is None or event.raw_sha256 is None
            for event in self._events
        ):
            raise UngroupedBookError(
                "REPLAY_EVIDENCE_INCOMPLETE", "all replay inputs must be retained"
            )
        state_payload = self._state_payload(self._book)
        state_hash = hashlib.sha256(_canonical_json(state_payload)).hexdigest()
        event_hashes = tuple(event.raw_sha256 or "" for event in self._events)
        cap_configuration = tuple(
            sorted(
                (name, getattr(self.caps, name))
                for name in (
                    "max_message_bytes",
                    "max_total_raw_bytes",
                    "max_replay_records",
                    "max_epochs",
                    "max_actions_per_message",
                    "max_levels_per_side",
                    "max_aggregate_levels",
                    "max_staged_levels",
                    "max_numeric_token_chars",
                    "max_numeric_digits",
                    "max_abs_decimal_exponent",
                )
            )
        )
        identity_payload = {
            "profile_version": self.profile.profile_version,
            "reducer_version": REDUCER_VERSION,
            "caps_version": self.caps.caps_version,
            "cap_configuration": dict(cap_configuration),
            "channel": self.profile.channel,
            "instrument_id": self.profile.instrument_id,
            "epoch_id": self._epoch_id,
            "event_hashes": event_hashes,
            "event_change_ids": [event.change_id for event in self._events],
            "event_prev_change_ids": [event.prev_change_id for event in self._events],
            "event_message_types": [event.message_type for event in self._events],
            "event_times": [
                {
                    "source_timestamp_ms": event.source_timestamp_ms,
                    "received_at_ms": event.pipeline_times.received_at_ms,
                    "ingested_at_ms": event.pipeline_times.ingested_at_ms,
                    "durable_write_at_ms": event.pipeline_times.durable_write_at_ms,
                    "available_at_ms": event.pipeline_times.available_at_ms,
                }
                for event in self._events
            ],
            "final_change_id": self._book.change_id,
            "final_state_sha256": state_hash,
        }
        replay_hash = hashlib.sha256(_canonical_json(identity_payload)).hexdigest()
        return ReplayIdentity(
            profile_version=self.profile.profile_version,
            reducer_version=REDUCER_VERSION,
            caps_version=self.caps.caps_version,
            cap_configuration=cap_configuration,
            channel=self.profile.channel,
            instrument_id=self.profile.instrument_id,
            epoch_id=self._epoch_id,
            event_count=len(self._events),
            event_hashes=event_hashes,
            event_change_ids=tuple(event.change_id for event in self._events),
            event_prev_change_ids=tuple(event.prev_change_id for event in self._events),
            event_message_types=tuple(event.message_type for event in self._events),
            final_change_id=self._book.change_id,
            final_state_sha256=state_hash,
            replay_sha256=replay_hash,
        )

    @classmethod
    def replay_epoch(
        cls,
        profile: OfflineOptionsProfile,
        epoch_id: str,
        events: tuple[RawBookEvidence, ...],
        caps: ReducerCaps | None = None,
    ) -> UngroupedOptionsBookReducer:
        reducer = cls(profile, caps)
        reducer.begin_epoch(epoch_id)
        for event in events:
            if event.raw_payload is None or not event.retained:
                raise UngroupedBookError(
                    "REPLAY_EVIDENCE_INCOMPLETE", "raw fixture bytes were not retained"
                )
            reducer.apply_raw(event.raw_payload, event.pipeline_times)
        return reducer

    def _retain_input(self, raw_payload: bytes, times: PipelineTimes) -> RawBookEvidence:
        if not isinstance(raw_payload, bytes):
            self._fail("RAW_INPUT_NOT_IMMUTABLE")
            raise UngroupedBookError(
                "RAW_INPUT_NOT_IMMUTABLE", "raw fixture must be immutable bytes"
            )
        raw_size = len(raw_payload)
        if raw_size > self.caps.max_message_bytes:
            evidence = RawBookEvidence(
                sequence=self._total_messages + 1,
                raw_payload=None,
                raw_sha256=None,
                raw_size_bytes=raw_size,
                retained=False,
                retention_failure="MESSAGE_BYTES_CAP",
                source_timestamp_ms=None,
                pipeline_times=times,
            )
            self._events.append(evidence)
            self._total_messages += 1
            self._fail("MESSAGE_BYTES_CAP")
            raise UngroupedBookError(
                "MESSAGE_BYTES_CAP", "message exceeds the existing frame ceiling"
            )
        if self._total_messages >= self.caps.max_replay_records:
            self._fail("REPLAY_RECORD_CAP")
            raise UngroupedBookError(
                "REPLAY_RECORD_CAP", "replay work exceeds the prototype record ceiling"
            )
        raw_hash = hashlib.sha256(raw_payload).hexdigest()
        if self._total_raw_bytes + raw_size > self.caps.max_total_raw_bytes:
            evidence = RawBookEvidence(
                sequence=self._total_messages + 1,
                raw_payload=None,
                raw_sha256=raw_hash,
                raw_size_bytes=raw_size,
                retained=False,
                retention_failure="RAW_SESSION_BYTES_CAP",
                source_timestamp_ms=None,
                pipeline_times=times,
            )
            self._events.append(evidence)
            self._total_messages += 1
            self._fail("RAW_SESSION_BYTES_CAP")
            raise UngroupedBookError(
                "RAW_SESSION_BYTES_CAP",
                "retaining this message would exceed the local raw-byte cap",
            )
        evidence = RawBookEvidence(
            sequence=self._total_messages + 1,
            raw_payload=raw_payload,
            raw_sha256=raw_hash,
            raw_size_bytes=raw_size,
            retained=True,
            retention_failure=None,
            source_timestamp_ms=None,
            pipeline_times=times,
        )
        self._events.append(evidence)
        self._total_messages += 1
        self._total_raw_bytes += raw_size
        return evidence

    def _update_evidence_timestamp(
        self, evidence: RawBookEvidence, source_timestamp: int
    ) -> RawBookEvidence:
        updated = RawBookEvidence(
            sequence=evidence.sequence,
            raw_payload=evidence.raw_payload,
            raw_sha256=evidence.raw_sha256,
            raw_size_bytes=evidence.raw_size_bytes,
            retained=evidence.retained,
            retention_failure=evidence.retention_failure,
            source_timestamp_ms=source_timestamp,
            pipeline_times=evidence.pipeline_times,
            change_id=evidence.change_id,
            prev_change_id=evidence.prev_change_id,
            message_type=evidence.message_type,
        )
        self._events[-1] = updated
        return updated

    def _update_evidence_ids(
        self,
        evidence: RawBookEvidence,
        change_id: int,
        prev_change_id: int | None,
        message_type: str | None,
    ) -> RawBookEvidence:
        updated = RawBookEvidence(
            sequence=evidence.sequence,
            raw_payload=evidence.raw_payload,
            raw_sha256=evidence.raw_sha256,
            raw_size_bytes=evidence.raw_size_bytes,
            retained=evidence.retained,
            retention_failure=evidence.retention_failure,
            source_timestamp_ms=evidence.source_timestamp_ms,
            pipeline_times=evidence.pipeline_times,
            change_id=change_id,
            prev_change_id=prev_change_id,
            message_type=message_type,
        )
        self._events[-1] = updated
        return updated

    def _parse_payload(self, raw_payload: bytes) -> Any:
        if len(raw_payload) > self.caps.max_message_bytes:
            raise UngroupedBookError(
                "MESSAGE_BYTES_CAP", "message exceeds the configured frame ceiling"
            )
        try:
            text = raw_payload.decode("utf-8", errors="strict")
        except UnicodeDecodeError as exc:
            raise UngroupedBookError("INVALID_UTF8", "fixture bytes must be valid UTF-8") from exc

        def parse_number(token: str, *, integer: bool) -> int | Decimal:
            if len(token) > self.caps.max_numeric_token_chars:
                raise UngroupedBookError("NUMERIC_TOKEN_CAP", "numeric token is too long")
            if integer:
                digits = token.lstrip("-")
                if len(digits) > self.caps.max_numeric_digits:
                    raise UngroupedBookError("NUMERIC_DIGIT_CAP", "integer has too many digits")
                return int(token)
            value = Decimal(token)
            if not value.is_finite():
                raise UngroupedBookError("NONFINITE_NUMBER", "numeric values must be finite")
            parts = value.as_tuple()
            if len(parts.digits) > self.caps.max_numeric_digits:
                raise UngroupedBookError(
                    "NUMERIC_DIGIT_CAP", "decimal has too many significant digits"
                )
            if (
                not isinstance(parts.exponent, int)
                or abs(parts.exponent) > self.caps.max_abs_decimal_exponent
            ):
                raise UngroupedBookError(
                    "NUMERIC_EXPONENT_CAP", "decimal exponent exceeds the local bound"
                )
            return value

        def unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
            result: dict[str, Any] = {}
            for key, value in pairs:
                if key in result:
                    raise UngroupedBookError("DUPLICATE_JSON_KEY", f"duplicate object key: {key}")
                result[key] = value
            return result

        def reject_constant(token: str) -> None:
            raise UngroupedBookError("NONFINITE_NUMBER", f"invalid JSON constant: {token}")

        try:
            return json.loads(
                text,
                parse_int=lambda token: parse_number(token, integer=True),
                parse_float=lambda token: parse_number(token, integer=False),
                parse_constant=reject_constant,
                object_pairs_hook=unique_object,
            )
        except UngroupedBookError:
            raise
        except (json.JSONDecodeError, InvalidOperation, ValueError, RecursionError) as exc:
            raise UngroupedBookError(
                "MALFORMED_JSON", "fixture is not strict bounded JSON"
            ) from exc

    def _extract_body(self, value: Any) -> dict[str, Any]:
        if not isinstance(value, dict):
            raise UngroupedBookError("INVALID_ENVELOPE", "notification envelope must be an object")
        params = value.get("params")
        if not isinstance(params, dict) or params.get("channel") != self.profile.channel:
            raise UngroupedBookError(
                "CHANNEL_MISMATCH", "fixture channel must match the isolated profile"
            )
        body = params.get("data")
        if not isinstance(body, dict):
            raise UngroupedBookError("INVALID_ENVELOPE", "subscription data must be an object")
        return body

    @staticmethod
    def _required_int(value: Any, code: str) -> int:
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise UngroupedBookError(code, "field must be a nonnegative JSON integer")
        return int(value)

    def _validate_times(self, source_ms: int, times: PipelineTimes) -> None:
        fields = (
            times.received_at_ms,
            times.ingested_at_ms,
            times.durable_write_at_ms,
            times.available_at_ms,
        )
        if any(
            isinstance(value, bool) or not isinstance(value, int) or value < 0 for value in fields
        ):
            raise UngroupedBookError(
                "MISSING_LOCAL_TIME",
                "all local pipeline times must be nonnegative integer milliseconds",
            )
        assert times.received_at_ms is not None
        assert times.ingested_at_ms is not None
        assert times.durable_write_at_ms is not None
        assert times.available_at_ms is not None
        if not (
            source_ms <= times.received_at_ms <= times.ingested_at_ms <= times.available_at_ms
            and times.received_at_ms <= times.durable_write_at_ms
        ):
            raise UngroupedBookError(
                "NONCAUSAL_TIMESTAMP",
                "source, receipt, ingest, write, and availability order is invalid",
            )

    def _validate_pipeline_sequence(self, times: PipelineTimes) -> None:
        previous = self._last_pipeline_times
        if previous is None:
            return
        for name in ("received_at_ms", "ingested_at_ms", "durable_write_at_ms", "available_at_ms"):
            current_value = getattr(times, name)
            previous_value = getattr(previous, name)
            if not isinstance(current_value, int) or not isinstance(previous_value, int):
                raise UngroupedBookError(
                    "MISSING_LOCAL_TIME", f"{name} must be present on every accepted message"
                )
            if current_value < previous_value:
                raise UngroupedBookError(
                    "LOCAL_TIME_REGRESSION", f"{name} regressed within the fixture stream"
                )

    def _validate_identity(self, body: dict[str, Any]) -> None:
        if body.get("instrument_name") != self.profile.instrument_id:
            raise UngroupedBookError(
                "INSTRUMENT_MISMATCH", "payload instrument must match the option-only profile"
            )
        declared_type = body.get("type")
        if declared_type is not None:
            expected = "snapshot" if self._status == "AWAITING_SNAPSHOT" else "change"
            if declared_type != expected:
                raise UngroupedBookError(
                    "MESSAGE_TYPE_MISMATCH", f"expected {expected} in this epoch phase"
                )

    def _make_snapshot(
        self,
        body: dict[str, Any],
        bids_raw: list[Any],
        asks_raw: list[Any],
        change_id: int,
        source_timestamp: int,
        times: PipelineTimes,
    ) -> BookState:
        if self._status != "AWAITING_SNAPSHOT":
            raise UngroupedBookError(
                "SNAPSHOT_NOT_ALLOWED", "snapshot only seeds a newly started epoch"
            )
        total_levels = len(bids_raw) + len(asks_raw)
        if total_levels > self.caps.max_aggregate_levels:
            raise UngroupedBookError(
                "AGGREGATE_LEVEL_CAP", "snapshot exceeds the aggregate live-state cap"
            )
        if 2 * total_levels > self.caps.max_staged_levels:
            raise UngroupedBookError("STAGED_STATE_CAP", "snapshot exceeds the staged-state cap")
        bids = self._parse_snapshot_side(bids_raw, descending=True)
        asks = self._parse_snapshot_side(asks_raw, descending=False)
        self._validate_not_crossed(bids, asks)
        return self._make_state(change_id, source_timestamp, times, bids, asks)

    def _parse_snapshot_side(self, rows: list[Any], *, descending: bool) -> tuple[BookLevel, ...]:
        if len(rows) > self.caps.max_levels_per_side:
            raise UngroupedBookError(
                "SIDE_LEVEL_CAP", "snapshot side exceeds the local fail-closed level cap"
            )
        levels: list[BookLevel] = []
        seen: set[Decimal] = set()
        for row in rows:
            if not isinstance(row, list) or len(row) != 2:
                raise UngroupedBookError(
                    "MALFORMED_SNAPSHOT_LEVEL", "snapshot rows must be [price, amount]"
                )
            price = self._decimal_value(row[0], positive=True)
            amount = self._decimal_value(row[1], positive=True)
            if price in seen:
                raise UngroupedBookError(
                    "DUPLICATE_SNAPSHOT_PRICE", "snapshot side contains duplicate prices"
                )
            seen.add(price)
            levels.append(BookLevel(price=price, amount_btc=amount))
        prices = [level.price for level in levels]
        if prices != sorted(prices, reverse=descending):
            raise UngroupedBookError(
                "SNAPSHOT_ORDER_INVALID", "snapshot levels must be strictly price-ordered"
            )
        return tuple(levels)

    def _make_delta(
        self,
        body: dict[str, Any],
        bids_raw: list[Any],
        asks_raw: list[Any],
        change_id: int,
        source_timestamp: int,
        times: PipelineTimes,
    ) -> BookState:
        if self._book is None or self._status != "HEALTHY":
            raise UngroupedBookError(
                "MISSING_INITIAL_SNAPSHOT", "a healthy snapshot must seed each epoch"
            )
        previous_id = self._required_int(body.get("prev_change_id"), "MISSING_PREDECESSOR")
        if previous_id != self._book.change_id:
            raise UngroupedBookError(
                "PREDECESSOR_MISMATCH", "prev_change_id must equal the prior accepted change_id"
            )
        if change_id <= self._book.change_id:
            raise UngroupedBookError(
                "NONINCREASING_CHANGE_ID",
                "local conservative guard rejects duplicate or regressed ids",
            )
        if len(bids_raw) + len(asks_raw) > self.caps.max_actions_per_message:
            raise UngroupedBookError(
                "ACTION_CAP", "delta exceeds the local per-message action ceiling"
            )
        bid_actions = self._parse_actions(bids_raw)
        ask_actions = self._parse_actions(asks_raw)
        old_total = len(self._book.bids) + len(self._book.asks)
        bid_add_count = sum(action.action == "new" for action in bid_actions)
        ask_add_count = sum(action.action == "new" for action in ask_actions)
        add_count = bid_add_count + ask_add_count
        if (
            len(self._book.bids) + bid_add_count > self.caps.max_levels_per_side
            or len(self._book.asks) + ask_add_count > self.caps.max_levels_per_side
        ):
            raise UngroupedBookError("SIDE_LEVEL_CAP", "delta could exceed the per-side level cap")
        if old_total + add_count > self.caps.max_aggregate_levels:
            raise UngroupedBookError(
                "AGGREGATE_LEVEL_CAP", "delta could exceed the aggregate live-state cap"
            )
        if 2 * old_total + add_count > self.caps.max_staged_levels:
            raise UngroupedBookError(
                "STAGED_STATE_CAP", "atomic delta staging exceeds the local cap"
            )

        staged_bids = {level.price: level.amount_btc for level in self._book.bids}
        staged_asks = {level.price: level.amount_btc for level in self._book.asks}
        self._apply_actions(staged_bids, bid_actions)
        self._apply_actions(staged_asks, ask_actions)
        if (
            len(staged_bids) > self.caps.max_levels_per_side
            or len(staged_asks) > self.caps.max_levels_per_side
        ):
            raise UngroupedBookError("SIDE_LEVEL_CAP", "delta exceeds the local per-side level cap")
        if len(staged_bids) + len(staged_asks) > self.caps.max_aggregate_levels:
            raise UngroupedBookError(
                "AGGREGATE_LEVEL_CAP", "delta exceeds the aggregate live-state cap"
            )
        bids = tuple(
            BookLevel(price, amount) for price, amount in sorted(staged_bids.items(), reverse=True)
        )
        asks = tuple(BookLevel(price, amount) for price, amount in sorted(staged_asks.items()))
        self._validate_not_crossed(bids, asks)
        return self._make_state(change_id, source_timestamp, times, bids, asks)

    def _parse_actions(self, rows: list[Any]) -> tuple[_Action, ...]:
        actions: list[_Action] = []
        for row in rows:
            if not isinstance(row, list) or len(row) != 3:
                raise UngroupedBookError(
                    "MALFORMED_ACTION", "delta rows must be [action, price, amount]"
                )
            action, price_raw, amount_raw = row
            if not isinstance(action, str) or action not in {"new", "change", "delete"}:
                raise UngroupedBookError(
                    "UNKNOWN_ACTION", "delta action must be new, change, or delete"
                )
            if action == "new":
                action_kind: Literal["new", "change", "delete"] = "new"
            elif action == "change":
                action_kind = "change"
            else:
                action_kind = "delete"
            price = self._decimal_value(price_raw, positive=True)
            amount = self._decimal_value(
                amount_raw,
                positive=(action_kind != "delete"),
                nonnegative=(action_kind == "delete"),
            )
            actions.append(_Action(action=action_kind, price=price, amount_btc=amount))
        return tuple(actions)

    @staticmethod
    def _apply_actions(book: dict[Decimal, Decimal], actions: tuple[_Action, ...]) -> None:
        for row in actions:
            present = row.price in book
            if row.action == "new":
                if present:
                    raise UngroupedBookError("NEW_LEVEL_EXISTS", "new requires an absent price")
                book[row.price] = row.amount_btc
            elif row.action == "change":
                if not present:
                    raise UngroupedBookError(
                        "CHANGE_LEVEL_ABSENT", "change requires an existing price"
                    )
                book[row.price] = row.amount_btc
            else:
                if not present:
                    raise UngroupedBookError(
                        "DELETE_LEVEL_ABSENT", "delete requires an existing price"
                    )
                del book[row.price]

    def _decimal_value(
        self,
        value: Any,
        *,
        positive: bool = False,
        nonnegative: bool = False,
    ) -> Decimal:
        if isinstance(value, bool) or not isinstance(value, (int, Decimal)):
            raise UngroupedBookError("INVALID_LEVEL_NUMBER", "level values must be JSON numbers")
        try:
            result = value if isinstance(value, Decimal) else Decimal(value)
        except (InvalidOperation, ValueError) as exc:
            raise UngroupedBookError("INVALID_LEVEL_NUMBER", "level value is not decimal") from exc
        if not result.is_finite():
            raise UngroupedBookError("NONFINITE_NUMBER", "level values must be finite")
        if positive and result <= 0:
            raise UngroupedBookError(
                "NONPOSITIVE_LEVEL", "price and non-delete amount must be positive"
            )
        if nonnegative and result < 0:
            raise UngroupedBookError("NEGATIVE_DELETE_AMOUNT", "delete amount must be nonnegative")
        return result

    @staticmethod
    def _validate_not_crossed(bids: tuple[BookLevel, ...], asks: tuple[BookLevel, ...]) -> None:
        if bids and asks and bids[0].price >= asks[0].price:
            raise UngroupedBookError("CROSSED_BOOK", "staged best bid must be below the best ask")

    def _make_state(
        self,
        change_id: int,
        source_timestamp: int,
        times: PipelineTimes,
        bids: tuple[BookLevel, ...],
        asks: tuple[BookLevel, ...],
    ) -> BookState:
        assert self._epoch_id is not None
        assert times.received_at_ms is not None
        assert times.ingested_at_ms is not None
        assert times.durable_write_at_ms is not None
        assert times.available_at_ms is not None
        return BookState(
            instrument_id=self.profile.instrument_id,
            epoch_id=self._epoch_id,
            change_id=change_id,
            source_timestamp_ms=source_timestamp,
            received_at_ms=times.received_at_ms,
            ingested_at_ms=times.ingested_at_ms,
            durable_write_at_ms=times.durable_write_at_ms,
            available_at_ms=times.available_at_ms,
            bids=bids,
            asks=asks,
        )

    def _fail(self, code: str) -> None:
        if self._status not in {"FAILED", "NO_EPOCH"}:
            self._status = "FAILED"
            self._failure_code = code

    def _transcript(
        self,
        status: Literal["RESET", "FAILED", "CUTOFF_FROZEN", "AWAITING_SNAPSHOT", "HEALTHY"],
    ) -> EpochTranscript:
        assert self._epoch_id is not None
        return EpochTranscript(
            epoch_id=self._epoch_id,
            status=status,
            failure_code=self._failure_code,
            events=tuple(self._events),
            last_change_id=self._book.change_id if self._book is not None else None,
        )

    @staticmethod
    def _state_payload(book: BookState) -> dict[str, Any]:
        return {
            "instrument_id": book.instrument_id,
            "epoch_id": book.epoch_id,
            "change_id": book.change_id,
            "source_timestamp_ms": book.source_timestamp_ms,
            "received_at_ms": book.received_at_ms,
            "ingested_at_ms": book.ingested_at_ms,
            "durable_write_at_ms": book.durable_write_at_ms,
            "available_at_ms": book.available_at_ms,
            "bids": [
                [_decimal_string(level.price), _decimal_string(level.amount_btc)]
                for level in book.bids
            ],
            "asks": [
                [_decimal_string(level.price), _decimal_string(level.amount_btc)]
                for level in book.asks
            ],
        }
