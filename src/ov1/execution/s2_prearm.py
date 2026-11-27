"""Bounded S2 pre-arm readiness and immutable cutoff decision evidence.

This module consumes only the existing public collector's preserved records.
It performs no network, filesystem, launch, authorization, trial, OOS, or
trading operation.
"""

from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, InvalidOperation
from enum import StrEnum
from typing import Any

from ov1.execution.s2_capture_profile import (
    MAX_OPTION_INSTRUMENTS,
    MAX_TOTAL_INSTRUMENTS,
    CaptureProfileError,
    FutureInstrumentMetadata,
    NarrowS2CaptureProfile,
    OptionInstrumentMetadata,
    ProfileBook,
    ProfileIndexObservation,
    ProfileState,
    SelectedAtmPair,
    _require_source_identity,
    _require_utc,
    _valid_future,
    _validate_book,
    select_cutoff_atm_pair,
)
from ov1.market.data import (
    BookLevel,
    RawCaptureRecord,
    canonical_json,
    is_allowlisted_future_id,
    is_allowlisted_option_id,
)

_ZERO = Decimal("0")


class PrearmState(StrEnum):
    PREARM_NOT_STARTED = "PREARM_NOT_STARTED"
    PREARM_SUBSCRIBING = "PREARM_SUBSCRIBING"
    PREARM_AWAITING_SNAPSHOTS = "PREARM_AWAITING_SNAPSHOTS"
    PREARM_READY = "PREARM_READY"
    PREARM_FAILED = "PREARM_FAILED"


@dataclass(frozen=True, slots=True)
class AtmCutoffDecision:
    """Detached decision and every candidate's exact pre-cutoff book source."""

    profile_id: str
    cutoff_utc: datetime
    prearm_ready_at_utc: datetime
    source_session_id: str
    source_continuity_id: str
    source_connection_id: str
    subscribed_channels: tuple[str, ...]
    subscription_request_record_id: str
    subscription_request_record_sha256: str
    subscription_request_sequence: int
    subscription_request_at_utc: datetime
    subscription_ack_record_id: str
    subscription_ack_record_sha256: str
    subscription_ack_sequence: int
    subscription_ack_available_at_utc: datetime
    candidate_options: tuple[OptionInstrumentMetadata, ...]
    future_metadata: FutureInstrumentMetadata
    cutoff_books: tuple[ProfileBook, ...]
    selected_pair: SelectedAtmPair
    decision_sha256: str

    def lifecycle_details(self) -> dict[str, Any]:
        def book_reference(book: ProfileBook) -> dict[str, Any]:
            return {
                "instrument_id": book.instrument_id,
                "source_session_id": book.source_session_id,
                "source_record_id": book.source_record_id,
                "source_sequence": book.source_sequence,
                "source_record_sha256": book.source_record_sha256,
                "native_change_id": book.native_change_id,
                "expiration_utc": book.expiration_utc.isoformat(),
                "exchange_time_utc": book.exchange_time_utc.isoformat(),
                "available_at_utc": book.available_at_utc.isoformat(),
                "source_integrity_valid": book.source_integrity_valid,
                "sequence_gap_free": book.sequence_gap_free,
                "initial_snapshot_seen": book.initial_snapshot_seen,
            }

        selected = self.selected_pair
        return {
            "profile_id": self.profile_id,
            "cutoff_utc": self.cutoff_utc.isoformat(),
            "prearm_ready_at_utc": self.prearm_ready_at_utc.isoformat(),
            "source_session_id": self.source_session_id,
            "source_continuity_id": self.source_continuity_id,
            "source_connection_id": self.source_connection_id,
            "subscribed_channels": list(self.subscribed_channels),
            "subscription_request": {
                "source_record_id": self.subscription_request_record_id,
                "source_record_sha256": self.subscription_request_record_sha256,
                "source_sequence": self.subscription_request_sequence,
                "event_time_utc": self.subscription_request_at_utc.isoformat(),
            },
            "subscription_acknowledgment": {
                "source_record_id": self.subscription_ack_record_id,
                "source_record_sha256": self.subscription_ack_record_sha256,
                "source_sequence": self.subscription_ack_sequence,
                "available_at_utc": self.subscription_ack_available_at_utc.isoformat(),
            },
            "candidate_option_metadata": [
                {
                    "instrument_id": item.instrument_id,
                    "expiration_utc": item.expiration_utc.isoformat(),
                    "strike_usdc_per_btc": str(item.strike_usdc_per_btc),
                    "option_type": item.option_type,
                    "source_session_id": item.source_session_id,
                    "source_record_id": item.source_record_id,
                    "source_sequence": item.source_sequence,
                    "source_record_sha256": item.source_record_sha256,
                }
                for item in self.candidate_options
            ],
            "future_metadata": {
                "instrument_id": self.future_metadata.instrument_id,
                "expiration_utc": self.future_metadata.expiration_utc.isoformat(),
                "source_session_id": self.future_metadata.source_session_id,
                "source_record_id": self.future_metadata.source_record_id,
                "source_sequence": self.future_metadata.source_sequence,
                "source_record_sha256": self.future_metadata.source_record_sha256,
            },
            "selected_call_id": selected.call.instrument_id,
            "selected_put_id": selected.put.instrument_id,
            "selected_strike_usdc_per_btc": str(selected.call.strike_usdc_per_btc),
            "future_midpoint_usdc_per_btc": str(selected.future_midpoint_usdc_per_btc),
            "selected_call_cutoff_book": book_reference(selected.call_book),
            "selected_put_cutoff_book": book_reference(selected.put_book),
            "future_cutoff_book": book_reference(selected.future_book),
            "decision_index": {
                "index_name": selected.decision_index.index_name,
                "price_usdc_per_btc": str(selected.decision_index.price_usdc_per_btc),
                "exchange_time_utc": selected.decision_index.exchange_time_utc.isoformat(),
                "available_at_utc": selected.decision_index.available_at_utc.isoformat(),
                "source_session_id": selected.decision_index.source_session_id,
                "source_record_id": selected.decision_index.source_record_id,
                "source_sequence": selected.decision_index.source_sequence,
                "source_record_sha256": selected.decision_index.source_record_sha256,
            },
            "all_candidate_cutoff_books": [book_reference(book) for book in self.cutoff_books],
            "decision_sha256": self.decision_sha256,
        }


class S2PrearmGate:
    """Single-connection readiness gate for one frozen S2 profile."""

    def __init__(
        self,
        *,
        profile: NarrowS2CaptureProfile,
        future: FutureInstrumentMetadata,
        prearm_timeout_seconds: int | float,
        started_at_utc: datetime,
        started_monotonic: float,
    ) -> None:
        if type(profile) is not NarrowS2CaptureProfile:
            raise TypeError("S2 pre-arm requires an exact narrow profile")
        if type(future) is not FutureInstrumentMetadata:
            raise TypeError("S2 pre-arm requires exact matching-future metadata")
        if (
            isinstance(prearm_timeout_seconds, bool)
            or not isinstance(prearm_timeout_seconds, (int, float))
            or not math.isfinite(float(prearm_timeout_seconds))
            or prearm_timeout_seconds <= 0
        ):
            raise ValueError("prearm_timeout_seconds must be finite and positive")
        _require_utc(started_at_utc, "pre-arm start time")
        if (
            isinstance(started_monotonic, bool)
            or not isinstance(started_monotonic, (int, float))
            or not math.isfinite(float(started_monotonic))
            or started_monotonic < 0
        ):
            raise ValueError("pre-arm monotonic start must be finite and nonnegative")
        if (
            profile.target_expiry_utc is None
            or profile.matching_future_id is None
            or profile.matching_future_id != future.instrument_id
            or future.expiration_utc != profile.target_expiry_utc
            or not _valid_future(future, profile.target_expiry_utc, profile.decision_cutoff_utc)
        ):
            raise CaptureProfileError(
                ProfileState.INVALID_DISCOVERY,
                "pre-arm requires the exact active matching-expiry future",
            )
        if started_at_utc >= profile.decision_cutoff_utc:
            raise CaptureProfileError(
                ProfileState.ATM_CAPTURE_CAUSALITY_BLOCKED,
                "pre-arm must begin strictly before the scheduled cutoff",
            )
        if (
            not profile.prearm_option_ids
            or len(profile.prearm_option_ids) > MAX_OPTION_INSTRUMENTS
            or len(profile.prearm_option_ids) + 1 > MAX_TOTAL_INSTRUMENTS
            or not profile.prearm_channels
        ):
            raise CaptureProfileError(
                ProfileState.ATM_CAPTURE_CAUSALITY_BLOCKED,
                "full target-expiry candidate set exceeds the bounded derivative manifest",
            )

        self.profile = profile
        self.future = future
        self.option_ids = profile.prearm_option_ids
        self.future_id = future.instrument_id
        # A single Deribit subscription is retained through the stress horizon.
        # Candidate trades are subscribed before ATM selection so no dynamic
        # unsubscribe/resubscribe boundary can hide source traffic.
        self.channels = profile.subscription_channels
        self.prearm_timeout_seconds = float(prearm_timeout_seconds)
        self.started_at_utc = started_at_utc
        self.started_monotonic = float(started_monotonic)
        self._state = PrearmState.PREARM_NOT_STARTED
        self._failure_reason: str | None = None
        self._session_id: str | None = None
        self._continuity_id: str | None = None
        self._connection_id: str | None = None
        self._subscription_request_sequence: int | None = None
        self._subscription_request_record: RawCaptureRecord | None = None
        self._subscription_ack_record: RawCaptureRecord | None = None
        self._subscription_ack_sequence: int | None = None
        self._subscription_ack_available_at: datetime | None = None
        self._books_by_id: dict[str, ProfileBook | None] = {
            instrument_id: None for instrument_id in (*self.option_ids, self.future_id)
        }
        self._initial_book_ids: set[str] = set()
        self._initial_book_available_by_id: dict[str, datetime] = {}
        self._last_change_id: dict[str, int] = {}
        self._index_observation: ProfileIndexObservation | None = None
        self._ready_at_utc: datetime | None = None
        self._completed_at_cutoff = False
        self._last_observed_record_sequence: int | None = None

    @property
    def state(self) -> PrearmState:
        return self._state

    @property
    def failure_reason(self) -> str | None:
        return self._failure_reason

    @property
    def is_failed(self) -> bool:
        return self._state is PrearmState.PREARM_FAILED

    @property
    def is_ready(self) -> bool:
        return self._state is PrearmState.PREARM_READY

    @property
    def decision_cutoff_utc(self) -> datetime:
        return self.profile.decision_cutoff_utc

    @property
    def continuity_id(self) -> str | None:
        return self._continuity_id

    @property
    def connection_id(self) -> str | None:
        return self._connection_id

    @property
    def cutoff_monotonic_deadline(self) -> float:
        """Map the frozen UTC cutoff onto the start-time monotonic clock."""
        return (
            self.started_monotonic
            + (self.profile.decision_cutoff_utc - self.started_at_utc).total_seconds()
        )

    @property
    def prearm_monotonic_deadline(self) -> float:
        """The caller-supplied timeout on the same monotonic clock."""
        return self.started_monotonic + self.prearm_timeout_seconds

    @property
    def ready_at_utc(self) -> datetime | None:
        return self._ready_at_utc

    @property
    def required_instrument_ids(self) -> tuple[str, ...]:
        return (*self.option_ids, self.future_id)

    @property
    def retained_book_state_count(self) -> int:
        return sum(book is not None for book in self._books_by_id.values())

    @property
    def retained_index_observation_count(self) -> int:
        return int(self._index_observation is not None)

    def begin_subscription(self, record: RawCaptureRecord, channels: tuple[str, ...]) -> None:
        if self._state is not PrearmState.PREARM_NOT_STARTED:
            self._fail("SUBSCRIPTION_STARTED_OUT_OF_ORDER")
            return
        if (
            type(record) is not RawCaptureRecord
            or record.record_type != "lifecycle"
            or record.lifecycle_kind != "PUBLIC_REQUEST_SENT"
            or record.channel_or_method != "public/subscribe"
            or channels != self.channels
            or not self._request_matches(record.raw_payload_text)
            or record.event_time is None
            or not record.capture_session_id
            or not record.continuity_id
            or not record.connection_id
        ):
            self._fail("SUBSCRIPTION_REQUEST_IDENTITY_INVALID")
            return
        if record.event_time >= self.profile.decision_cutoff_utc:
            self._fail("SUBSCRIPTION_REQUEST_NOT_BEFORE_CUTOFF")
            return
        self._session_id = record.capture_session_id
        self._continuity_id = record.continuity_id
        self._connection_id = record.connection_id
        self._subscription_request_sequence = record.record_sequence
        self._subscription_request_record = record
        self._last_observed_record_sequence = record.record_sequence
        self._state = PrearmState.PREARM_SUBSCRIBING

    def confirm_subscription(self, record: RawCaptureRecord, channels: tuple[str, ...]) -> None:
        if self._state not in {
            PrearmState.PREARM_SUBSCRIBING,
            PrearmState.PREARM_AWAITING_SNAPSHOTS,
        }:
            self._fail("SUBSCRIPTION_ACKNOWLEDGMENT_OUT_OF_ORDER")
            return
        if (
            type(record) is not RawCaptureRecord
            or record.record_type != "market_data"
            or record.channel_or_method != "public/subscribe"
            or channels != self.channels
            or not self._same_source(record)
            or self._subscription_request_sequence is None
            or record.record_sequence <= self._subscription_request_sequence
            or (
                self._last_observed_record_sequence is not None
                and record.record_sequence <= self._last_observed_record_sequence
            )
            or record.available_to_strategy_time is None
            or record.available_to_strategy_time >= self.profile.decision_cutoff_utc
            or not self._response_matches(record.raw_payload_text)
        ):
            self._fail("SUBSCRIPTION_ACKNOWLEDGMENT_INVALID")
            return
        self._subscription_ack_sequence = record.record_sequence
        self._subscription_ack_record = record
        self._last_observed_record_sequence = record.record_sequence
        self._subscription_ack_available_at = record.available_to_strategy_time
        self._state = PrearmState.PREARM_AWAITING_SNAPSHOTS
        self._maybe_ready()

    def observe_market_record(self, record: RawCaptureRecord) -> None:
        if self._state is PrearmState.PREARM_FAILED:
            return
        if self._state is PrearmState.PREARM_NOT_STARTED:
            self._fail("MARKET_DATA_BEFORE_SUBSCRIPTION_REQUEST")
            return
        if type(record) is not RawCaptureRecord or record.record_type != "market_data":
            self._fail("MARKET_RECORD_IDENTITY_INVALID")
            return
        if self._completed_at_cutoff:
            return
        if (
            self._last_observed_record_sequence is None
            or record.record_sequence <= self._last_observed_record_sequence
        ):
            self._fail("RAW_RECORD_SEQUENCE_NOT_INCREASING")
            return
        available = record.available_to_strategy_time
        source_time = record.exchange_time or record.event_time
        if available is None or source_time is None:
            self._fail("MARKET_RECORD_MISSING_CAUSAL_TIME")
            return
        if available > self.profile.decision_cutoff_utc:
            if self._state is not PrearmState.PREARM_READY:
                self._fail("INITIAL_BOOKS_NOT_READY_BEFORE_CUTOFF")
            return
        if not self._same_source(record):
            self._fail("MARKET_RECORD_SOURCE_IDENTITY_CHANGED")
            return
        if source_time > available:
            self._fail("SOURCE_TIME_AFTER_LOCAL_AVAILABILITY")
            return
        if record.channel_or_method == "deribit_price_index.btc_usdc":
            if record.instrument_id is not None:
                self._fail("INDEX_RECORD_INSTRUMENT_ID_INVALID")
                return
            self._last_observed_record_sequence = record.record_sequence
            self._observe_index(record, source_time, available)
            return
        instrument_id = self._book_instrument_id(record.channel_or_method)
        if instrument_id is None or instrument_id not in self._books_by_id:
            self._fail("MARKET_RECORD_OUTSIDE_PREARM_SET")
            return
        if record.instrument_id != instrument_id:
            self._fail("BOOK_RECORD_INSTRUMENT_ID_MISMATCH")
            return
        try:
            book = self._parse_grouped_book(record, instrument_id, source_time, available)
        except (ValueError, InvalidOperation, TypeError, KeyError) as exc:
            self._fail(f"INVALID_GROUPED_BOOK:{type(exc).__name__}")
            return
        previous = self._last_change_id.get(instrument_id)
        change_id = book.native_change_id
        if change_id is None or (previous is not None and change_id <= previous):
            self._fail("BOOK_CHANGE_ID_NOT_STRICTLY_INCREASING")
            return
        previous_from_source = record.native_prev_change_id
        if previous_from_source is not None and (
            previous is not None and previous_from_source != previous
        ):
            self._fail("BOOK_PREVIOUS_CHANGE_ID_MISMATCH")
            return
        self._last_change_id[instrument_id] = change_id
        self._last_observed_record_sequence = record.record_sequence
        if instrument_id not in self._initial_book_ids:
            self._initial_book_available_by_id[instrument_id] = book.available_at_utc
        self._books_by_id[instrument_id] = book
        self._initial_book_ids.add(instrument_id)
        self._maybe_ready()

    def check_clock(self, *, now_utc: datetime, now_monotonic: float) -> None:
        _require_utc(now_utc, "pre-arm clock UTC")
        if (
            isinstance(now_monotonic, bool)
            or not isinstance(now_monotonic, (int, float))
            or not math.isfinite(float(now_monotonic))
        ):
            self._fail("MONOTONIC_CLOCK_INVALID")
            return
        if self._state in {PrearmState.PREARM_READY, PrearmState.PREARM_FAILED}:
            return
        if now_monotonic < self.started_monotonic:
            self._fail("MONOTONIC_CLOCK_REGRESSION")
        elif now_monotonic - self.started_monotonic >= self.prearm_timeout_seconds:
            self._fail("PREARM_TIMEOUT_EXPIRED")
        elif now_utc >= self.profile.decision_cutoff_utc:
            self._fail("PREARM_CUTOFF_REACHED_BEFORE_READY")

    def fail(self, reason: str) -> None:
        self._fail(reason)

    def complete(self, *, now_utc: datetime, now_monotonic: float) -> None:
        self.check_clock(now_utc=now_utc, now_monotonic=now_monotonic)
        if self._state is PrearmState.PREARM_READY:
            if now_utc < self.profile.decision_cutoff_utc:
                self._fail("PREARM_STREAM_ENDED_BEFORE_CUTOFF")
            else:
                self._completed_at_cutoff = True
        else:
            self._fail("PREARM_STREAM_ENDED_BEFORE_READY")

    def cutoff_book_states(self) -> tuple[ProfileBook, ...]:
        if self._state is not PrearmState.PREARM_READY or not self._completed_at_cutoff:
            raise CaptureProfileError(
                ProfileState.ATM_CAPTURE_CAUSALITY_BLOCKED,
                self._failure_reason or "cutoff has not been reached and frozen",
            )
        cutoff = self.profile.decision_cutoff_utc
        chosen: list[ProfileBook] = []
        for instrument_id in self.required_instrument_ids:
            book = self._books_by_id[instrument_id]
            if book is None:
                raise CaptureProfileError(
                    ProfileState.INSUFFICIENT_EXECUTION_EVIDENCE,
                    f"no causal pre-cutoff full book state for {instrument_id}",
                )
            expiry = (
                self.future.expiration_utc
                if instrument_id == self.future_id
                else self.profile.target_expiry_utc
            )
            if expiry is None:
                raise CaptureProfileError(
                    ProfileState.INVALID_DISCOVERY,
                    "candidate cutoff book has no metadata-bound expiry",
                )
            _validate_book(
                book,
                expected_instrument_id=instrument_id,
                expected_expiry_utc=expiry,
                cutoff_utc=cutoff,
                session_id=self._session_id,
            )
            chosen.append(book)
        return tuple(sorted(chosen, key=lambda book: book.instrument_id))

    def freeze_decision(self) -> AtmCutoffDecision:
        books = self.cutoff_book_states()
        if (
            self._ready_at_utc is None
            or self._ready_at_utc >= self.profile.decision_cutoff_utc
            or self._session_id is None
            or self._continuity_id is None
            or self._connection_id is None
            or self._subscription_request_record is None
            or self._subscription_ack_record is None
        ):
            raise CaptureProfileError(
                ProfileState.ATM_CAPTURE_CAUSALITY_BLOCKED,
                "immutable ATM decision lacks strictly pre-cutoff readiness identity",
            )
        request_record = self._subscription_request_record
        acknowledgment_record = self._subscription_ack_record
        assert request_record is not None and request_record.event_time is not None
        assert (
            acknowledgment_record is not None
            and acknowledgment_record.available_to_strategy_time is not None
        )
        books_by_id = {book.instrument_id: book for book in books}
        selected = select_cutoff_atm_pair(
            self.profile,
            future=self.future,
            future_book=books_by_id[self.future_id],
            option_books_by_id={
                instrument_id: books_by_id[instrument_id] for instrument_id in self.option_ids
            },
            index_observations=(
                (self._index_observation,) if self._index_observation is not None else ()
            ),
        )
        digest_payload = {
            "profile_id": self.profile.profile_id,
            "cutoff_utc": self.profile.decision_cutoff_utc.isoformat(),
            "prearm_ready_at_utc": self._ready_at_utc.isoformat(),
            "session_id": self._session_id,
            "continuity_id": self._continuity_id,
            "connection_id": self._connection_id,
            "channels": list(self.channels),
            "subscription_request": {
                "record_id": self._record_id(request_record),
                "record_sha256": request_record.raw_payload_sha256,
                "record_sequence": request_record.record_sequence,
                "event_time_utc": request_record.event_time.isoformat(),
            },
            "subscription_acknowledgment": {
                "record_id": self._record_id(acknowledgment_record),
                "record_sha256": acknowledgment_record.raw_payload_sha256,
                "record_sequence": acknowledgment_record.record_sequence,
                "available_at_utc": acknowledgment_record.available_to_strategy_time.isoformat(),
            },
            "candidate_options": [
                {
                    "instrument_id": item.instrument_id,
                    "expiration_utc": item.expiration_utc.isoformat(),
                    "strike": str(item.strike_usdc_per_btc),
                    "side": item.option_type,
                    "source_session_id": item.source_session_id,
                    "source_record_id": item.source_record_id,
                    "source_sequence": item.source_sequence,
                    "source_record_sha256": item.source_record_sha256,
                }
                for item in self.profile.candidate_options
            ],
            "future_metadata": {
                "instrument_id": self.future.instrument_id,
                "expiration_utc": self.future.expiration_utc.isoformat(),
                "source_session_id": self.future.source_session_id,
                "source_record_id": self.future.source_record_id,
                "source_sequence": self.future.source_sequence,
                "source_record_sha256": self.future.source_record_sha256,
            },
            "selected_call": selected.call.instrument_id,
            "selected_put": selected.put.instrument_id,
            "selected_strike": str(selected.call.strike_usdc_per_btc),
            "future_midpoint": str(selected.future_midpoint_usdc_per_btc),
            "cutoff_books": [
                {
                    "instrument_id": book.instrument_id,
                    "source_session_id": book.source_session_id,
                    "source_record_id": book.source_record_id,
                    "source_sequence": book.source_sequence,
                    "source_record_sha256": book.source_record_sha256,
                    "native_change_id": book.native_change_id,
                    "exchange_time_utc": book.exchange_time_utc.isoformat(),
                    "available_at_utc": book.available_at_utc.isoformat(),
                }
                for book in books
            ],
            "decision_index": {
                "source_session_id": selected.decision_index.source_session_id,
                "source_record_id": selected.decision_index.source_record_id,
                "source_sequence": selected.decision_index.source_sequence,
                "source_record_sha256": selected.decision_index.source_record_sha256,
            },
        }
        digest = hashlib.sha256(canonical_json(digest_payload).encode("utf-8")).hexdigest()
        return AtmCutoffDecision(
            profile_id=self.profile.profile_id,
            cutoff_utc=self.profile.decision_cutoff_utc,
            prearm_ready_at_utc=self._ready_at_utc,
            source_session_id=self._session_id,
            source_continuity_id=self._continuity_id,
            source_connection_id=self._connection_id,
            subscribed_channels=self.channels,
            subscription_request_record_id=self._record_id(request_record),
            subscription_request_record_sha256=request_record.raw_payload_sha256,
            subscription_request_sequence=request_record.record_sequence,
            subscription_request_at_utc=request_record.event_time,
            subscription_ack_record_id=self._record_id(acknowledgment_record),
            subscription_ack_record_sha256=acknowledgment_record.raw_payload_sha256,
            subscription_ack_sequence=acknowledgment_record.record_sequence,
            subscription_ack_available_at_utc=acknowledgment_record.available_to_strategy_time,
            candidate_options=self.profile.candidate_options,
            future_metadata=self.future,
            cutoff_books=books,
            selected_pair=selected,
            decision_sha256=digest,
        )

    def _observe_index(
        self, record: RawCaptureRecord, source_time: datetime, available: datetime
    ) -> None:
        try:
            body = self._message_data(
                record.raw_payload_text, expected_channel=record.channel_or_method
            )
            index_name = body.get("index_name")
            price = self._positive_decimal(body.get("price"), "index price")
            _require_source_identity(
                record.capture_session_id,
                self._record_id(record),
                record.record_sequence,
                record.raw_payload_sha256,
                "index observation",
            )
            if index_name != "btc_usdc":
                raise ValueError("index channel identity mismatch")
            self._index_observation = ProfileIndexObservation(
                index_name="btc_usdc",
                price_usdc_per_btc=price,
                exchange_time_utc=source_time,
                available_at_utc=available,
                source_session_id=record.capture_session_id,
                source_record_id=self._record_id(record),
                source_sequence=record.record_sequence,
                source_record_sha256=record.raw_payload_sha256,
                source_integrity_valid=True,
                sequence_gap_free=True,
            )
        except (ValueError, InvalidOperation, TypeError, KeyError):
            self._fail("INVALID_BTC_USDC_INDEX_RECORD")

    def _parse_grouped_book(
        self,
        record: RawCaptureRecord,
        instrument_id: str,
        source_time: datetime,
        available: datetime,
    ) -> ProfileBook:
        body = self._message_data(
            record.raw_payload_text, expected_channel=record.channel_or_method
        )
        if body.get("instrument_name") != instrument_id:
            raise ValueError("book instrument does not match channel")
        notification_type = body.get("type")
        if notification_type not in (None, "snapshot"):
            raise ValueError("grouped channel must contain complete states, not deltas")
        change_id = body.get("change_id")
        if (
            isinstance(change_id, bool)
            or not isinstance(change_id, int)
            or change_id < 0
            or record.native_change_id != change_id
        ):
            raise ValueError("book change ID is missing or disagrees with the raw record")
        if record.native_prev_change_id != body.get("prev_change_id"):
            raise ValueError("book previous change ID disagrees with the raw record")
        previous_change_id = body.get("prev_change_id")
        if previous_change_id is not None and (
            isinstance(previous_change_id, bool)
            or not isinstance(previous_change_id, int)
            or previous_change_id < 0
        ):
            raise ValueError("book previous change ID is malformed")
        bids = self._levels(body.get("bids"), "bids")
        asks = self._levels(body.get("asks"), "asks")
        if not bids or not asks or bids[0].price >= asks[0].price:
            raise ValueError("grouped book must be two-sided, uncrossed, and unlocked")
        metadata_expiry = (
            self.profile.target_expiry_utc
            if instrument_id != self.future_id
            else self.future.expiration_utc
        )
        if metadata_expiry is None:
            raise ValueError("book has no metadata-bound expiry")
        _require_source_identity(
            record.capture_session_id,
            self._record_id(record),
            record.record_sequence,
            record.raw_payload_sha256,
            "book state",
        )
        return ProfileBook(
            instrument_id=instrument_id,
            expiration_utc=metadata_expiry,
            bids=bids,
            asks=asks,
            exchange_time_utc=source_time,
            available_at_utc=available,
            source_session_id=record.capture_session_id,
            source_record_id=self._record_id(record),
            source_sequence=record.record_sequence,
            source_record_sha256=record.raw_payload_sha256,
            source_integrity_valid=True,
            # No locally observed native-ID/predecessor anomaly; this does not
            # prove lossless source continuity for grouped books.
            sequence_gap_free=True,
            # Local admission of a book-shaped message, not source proof of
            # the grouped channel's unresolved initial-state semantics.
            initial_snapshot_seen=True,
            native_change_id=change_id,
        )

    @staticmethod
    def _levels(value: Any, label: str) -> tuple[BookLevel, ...]:
        if not isinstance(value, list) or len(value) > 10:
            raise ValueError(f"grouped book {label} must be a bounded level list")
        parsed: list[BookLevel] = []
        for row in value:
            if not isinstance(row, list) or len(row) != 2:
                raise ValueError("grouped book levels must be complete price/amount pairs")
            price = S2PrearmGate._positive_decimal(row[0], "book price")
            amount = S2PrearmGate._positive_decimal(row[1], "book amount")
            parsed.append(BookLevel(price=price, amount=amount))
        result = tuple(parsed)
        if len({level.price for level in result}) != len(result):
            raise ValueError(f"grouped book {label} contains duplicate price levels")
        if label == "bids" and any(
            left.price < right.price for left, right in zip(result, result[1:], strict=False)
        ):
            raise ValueError("grouped bids are not ordered best to worst")
        if label == "asks" and any(
            left.price > right.price for left, right in zip(result, result[1:], strict=False)
        ):
            raise ValueError("grouped asks are not ordered best to worst")
        return result

    @staticmethod
    def _positive_decimal(value: Any, label: str) -> Decimal:
        if isinstance(value, bool):
            raise ValueError(f"{label} is not numeric")
        parsed = value if isinstance(value, Decimal) else Decimal(str(value))
        if not parsed.is_finite() or parsed <= _ZERO:
            raise ValueError(f"{label} must be finite and positive")
        return parsed

    @staticmethod
    def _message_data(raw_payload_text: str, *, expected_channel: str) -> dict[str, Any]:
        message = json.loads(
            raw_payload_text,
            object_pairs_hook=S2PrearmGate._unique_object,
            parse_float=Decimal,
            parse_int=int,
        )
        if not isinstance(message, dict):
            raise ValueError("subscription notification must be an object")
        params = message.get("params")
        body = params.get("data") if isinstance(params, dict) else None
        if (
            message.get("jsonrpc") != "2.0"
            or message.get("method") != "subscription"
            or not isinstance(params, dict)
            or params.get("channel") != expected_channel
            or not isinstance(body, dict)
        ):
            raise ValueError("market message is not a subscription notification")
        return body

    def _maybe_ready(self) -> None:
        if self._state is PrearmState.PREARM_FAILED:
            return
        if (
            self._subscription_ack_available_at is None
            or not set(self.required_instrument_ids) <= self._initial_book_ids
        ):
            self._state = (
                PrearmState.PREARM_SUBSCRIBING
                if self._subscription_ack_available_at is None
                else PrearmState.PREARM_AWAITING_SNAPSHOTS
            )
            return
        ready_at = max(
            self._subscription_ack_available_at,
            *(
                self._initial_book_available_by_id[instrument_id]
                for instrument_id in self.required_instrument_ids
            ),
        )
        if ready_at >= self.profile.decision_cutoff_utc:
            self._fail("PREARM_READY_NOT_STRICTLY_BEFORE_CUTOFF")
            return
        self._ready_at_utc = ready_at
        self._state = PrearmState.PREARM_READY

    def _same_source(self, record: RawCaptureRecord) -> bool:
        return (
            record.capture_session_id == self._session_id
            and record.continuity_id == self._continuity_id
            and record.connection_id == self._connection_id
        )

    def _request_matches(self, payload: str) -> bool:
        try:
            request = json.loads(payload, object_pairs_hook=self._unique_object)
        except (json.JSONDecodeError, ValueError):
            return False
        return (
            isinstance(request, dict)
            and request.get("jsonrpc") == "2.0"
            and request.get("id") == 1
            and request.get("method") == "public/subscribe"
            and request.get("params") == {"channels": list(self.channels)}
        )

    @staticmethod
    def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("duplicate JSON key")
            result[key] = value
        return result

    def _response_matches(self, payload: str) -> bool:
        try:
            response = json.loads(payload, object_pairs_hook=self._unique_object)
        except (json.JSONDecodeError, ValueError):
            return False
        return (
            isinstance(response, dict)
            and response.get("jsonrpc") == "2.0"
            and response.get("id") == 1
            and not response.get("error")
            and isinstance(response.get("result"), list)
            and len(response["result"]) == len(self.channels)
            and all(isinstance(item, str) for item in response["result"])
            and tuple(sorted(response["result"])) == self.channels
        )

    def _book_instrument_id(self, channel: str) -> str | None:
        prefix = "book."
        suffix = ".none.10.100ms"
        if not channel.startswith(prefix) or not channel.endswith(suffix):
            return None
        instrument_id = channel[len(prefix) : -len(suffix)]
        if not (is_allowlisted_option_id(instrument_id) or is_allowlisted_future_id(instrument_id)):
            return None
        expected = set(self.option_ids) | {self.future_id}
        return instrument_id if instrument_id in expected else None

    @staticmethod
    def _record_id(record: RawCaptureRecord) -> str:
        return f"{record.capture_session_id}:{record.record_sequence}"

    def _fail(self, reason: str) -> None:
        if self._state is PrearmState.PREARM_FAILED:
            return
        self._failure_reason = reason
        self._state = PrearmState.PREARM_FAILED
