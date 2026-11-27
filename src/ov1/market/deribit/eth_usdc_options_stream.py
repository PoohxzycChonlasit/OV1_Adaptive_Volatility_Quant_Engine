"""Bounded, one-connection public ETH_USDC option/index market stream.

The legacy mode consumes only ``book.<instrument>.100ms``. The prospective
causal mode adds the exact ``deribit_price_index.eth_usdc`` channel on the same
connection. Both modes keep no transport retry or reconnect path. The reducer
refuses malformed frames, identity mismatches, and book change-id gaps.
"""

from __future__ import annotations

import asyncio
import hashlib
import inspect
import json
import math
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any

from ov1.market.data import (
    ETH_OPTION_PRODUCT_SCOPE,
    channel_matches_product_scope,
    is_allowlisted_public_channel,
)
from ov1.market.deribit.eth_usdc_options import (
    MAX_SUPPORTED_EPOCH_MS,
    MIN_SUPPORTED_EPOCH_MS,
    KNOWN_TEMPORAL_QUALITIES,
    STRATEGY_ADMISSIBLE_TEMPORAL_QUALITIES,
    TEMPORAL_QUALITY_EVENT_ORDERED,
    TEMPORAL_QUALITY_SINGLE_POINT,
    TEMPORAL_QUALITY_UNQUALIFIED,
    TEMPORAL_QUALITY_UNKNOWN,
    EthUsdcInstrument,
    EthUsdcOrderBook,
    EthUsdcPriceLevel,
)

MISSION_ID = "OV1_ETH_USDC_OPTIONS_BOOK_STREAM_008"
PRODUCTION_WS_URL = "wss://www.deribit.com/ws/api/v2"
MAX_SESSION_SECONDS = 120.0
MAX_RECEIVED_MESSAGES = 500
MAX_TOTAL_PAYLOAD_BYTES = 4 * 1024 * 1024
MAX_BOOK_LEVELS_PER_SIDE = 4_096
MAX_BOOK_LEVELS_TOTAL = 8_192
MAX_JSON_NUMBER_DIGITS = 64
MAX_ABS_JSON_EXPONENT = 100
ETH_USDC_INDEX_CHANNEL = "deribit_price_index.eth_usdc"
MAX_INDEX_QUOTE_SKEW_MS = 2_000

# Observation quality and actionability are separate runtime dimensions.
OBSERVED_UNQUALIFIED = "OBSERVED_UNQUALIFIED"
OBSERVED_INVALID = "OBSERVED_INVALID"
ACTIONABLE_VERIFIED = "ACTIONABLE_VERIFIED"
ACTIONABILITY_BLOCKED = "ACTIONABILITY_BLOCKED"


class EthUsdcBookStreamError(ValueError):
    """Stable fail-closed stream diagnostic."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code


@dataclass(frozen=True, slots=True)
class BookStreamCaps:
    """Mission ceilings; tests may tighten but cannot relax any ceiling."""

    max_session_seconds: float = MAX_SESSION_SECONDS
    max_received_messages: int = MAX_RECEIVED_MESSAGES
    max_total_payload_bytes: int = MAX_TOTAL_PAYLOAD_BYTES
    max_levels_per_side: int = MAX_BOOK_LEVELS_PER_SIDE
    max_total_levels: int = MAX_BOOK_LEVELS_TOTAL

    def __post_init__(self) -> None:
        if (
            isinstance(self.max_session_seconds, bool)
            or not isinstance(self.max_session_seconds, (int, float))
            or not math.isfinite(float(self.max_session_seconds))
            or not 0 < self.max_session_seconds <= MAX_SESSION_SECONDS
            or type(self.max_received_messages) is not int
            or not 1 <= self.max_received_messages <= MAX_RECEIVED_MESSAGES
            or type(self.max_total_payload_bytes) is not int
            or not 1 <= self.max_total_payload_bytes <= MAX_TOTAL_PAYLOAD_BYTES
            or type(self.max_levels_per_side) is not int
            or not 1 <= self.max_levels_per_side <= MAX_BOOK_LEVELS_PER_SIDE
            or type(self.max_total_levels) is not int
            or not 2 <= self.max_total_levels <= MAX_BOOK_LEVELS_TOTAL
            or self.max_total_levels > self.max_levels_per_side * 2
        ):
            raise ValueError("stream caps exceed or contradict Mission 008 ceilings")


@dataclass(frozen=True, slots=True)
class BookStreamFrameReceipt:
    sequence: int
    payload_bytes: int
    payload_sha256: str
    received_at_utc: str
    received_monotonic_ns: int
    frame_kind: str
    channel: str | None
    instrument_name: str | None
    message_type: str | None
    change_id: int | None
    prev_change_id: int | None
    timestamp_ms: int | None
    accepted: bool
    rejection_code: str | None

    def to_dict(self) -> dict[str, object]:
        return {
            "sequence": self.sequence,
            "payload_bytes": self.payload_bytes,
            "payload_sha256": self.payload_sha256,
            "received_at_utc": self.received_at_utc,
            "received_monotonic_ns": self.received_monotonic_ns,
            "frame_kind": self.frame_kind,
            "channel": self.channel,
            "instrument_name": self.instrument_name,
            "message_type": self.message_type,
            "change_id": self.change_id,
            "prev_change_id": self.prev_change_id,
            "timestamp_ms": self.timestamp_ms,
            "accepted": self.accepted,
            "rejection_code": self.rejection_code,
        }


@dataclass(frozen=True, slots=True)
class StreamBookState:
    instrument_name: str
    timestamp_ms: int
    change_id: int
    bids: tuple[EthUsdcPriceLevel, ...]
    asks: tuple[EthUsdcPriceLevel, ...]
    temporal_quality: str = TEMPORAL_QUALITY_UNKNOWN
    temporal_quality_reason_code: str | None = None
    source_payload_sha256: str | None = None
    temporal_quality_trigger_payload_sha256: str | None = None

    def __post_init__(self) -> None:
        if (
            type(self.temporal_quality) is not str
            or self.temporal_quality not in KNOWN_TEMPORAL_QUALITIES
        ):
            raise ValueError("stream book temporal quality is unknown")
        if self.temporal_quality == TEMPORAL_QUALITY_UNQUALIFIED:
            if (
                type(self.temporal_quality_reason_code) is not str
                or self.temporal_quality_reason_code not in {
                    "EVENT_TIMESTAMP_REGRESSION",
                    "TEMPORAL_QUALITY_STICKY",
                }
                or type(self.temporal_quality_trigger_payload_sha256) is not str
                or len(self.temporal_quality_trigger_payload_sha256) != 64
                or any(
                    ch not in "0123456789abcdef"
                    for ch in self.temporal_quality_trigger_payload_sha256
                )
            ):
                raise ValueError(
                    "temporally unqualified state requires its original regression evidence"
                )
        elif (
            self.temporal_quality_reason_code is not None
            or self.temporal_quality_trigger_payload_sha256 is not None
        ):
            raise ValueError("qualified temporal state cannot carry regression metadata")
        if self.source_payload_sha256 is not None and (
            type(self.source_payload_sha256) is not str
            or len(self.source_payload_sha256) != 64
            or any(ch not in "0123456789abcdef" for ch in self.source_payload_sha256)
        ):
            raise ValueError("stream book source payload hash is invalid")
        if (
            self.temporal_quality != TEMPORAL_QUALITY_UNKNOWN
            and self.source_payload_sha256 is None
        ):
            raise ValueError(
                "qualified or unqualified stream book requires its source payload hash"
            )

    def to_dict(self) -> dict[str, object]:
        return {
            "instrument_name": self.instrument_name,
            "timestamp_ms": self.timestamp_ms,
            "change_id": self.change_id,
            "bids": [
                {
                    "price_usdc_per_eth": str(level.price_usdc_per_eth),
                    "amount_eth": str(level.amount_eth),
                }
                for level in self.bids
            ],
            "asks": [
                {
                    "price_usdc_per_eth": str(level.price_usdc_per_eth),
                    "amount_eth": str(level.amount_eth),
                }
                for level in self.asks
            ],
            "temporal_quality": self.temporal_quality,
            "temporal_quality_reason_code": self.temporal_quality_reason_code,
            "source_payload_sha256": self.source_payload_sha256,
            "temporal_quality_trigger_payload_sha256": self.temporal_quality_trigger_payload_sha256,
        }

    @classmethod
    def from_dict(cls, value: object) -> StreamBookState:
        if type(value) is not dict:
            raise EthUsdcBookStreamError(
                "BOOK_STATE_INVALID", "serialized book state must be an object"
            )
        required = {"instrument_name", "timestamp_ms", "change_id", "bids", "asks"}
        optional = {
            "temporal_quality", "temporal_quality_reason_code", "source_payload_sha256",
            "temporal_quality_trigger_payload_sha256",
        }
        if not required.issubset(value) or set(value) - (required | optional):
            raise EthUsdcBookStreamError(
                "BOOK_STATE_INVALID", "serialized book state has missing or extra fields"
            )
        instrument_name = value.get("instrument_name")
        timestamp_ms = value.get("timestamp_ms")
        change_id = value.get("change_id")
        if (
            type(instrument_name) is not str
            or not instrument_name
            or type(timestamp_ms) is not int
            or not MIN_SUPPORTED_EPOCH_MS <= timestamp_ms <= MAX_SUPPORTED_EPOCH_MS
            or type(change_id) is not int
            or change_id <= 0
        ):
            raise EthUsdcBookStreamError(
                "BOOK_STATE_INVALID", "serialized book identity or time is invalid"
            )
        quality = value.get("temporal_quality", TEMPORAL_QUALITY_UNKNOWN)
        if type(quality) is not str or quality not in KNOWN_TEMPORAL_QUALITIES:
            raise EthUsdcBookStreamError(
                "TEMPORAL_QUALITY_INVALID", "serialized temporal quality is unknown"
            )

        def decode_side(raw: object, label: str) -> tuple[EthUsdcPriceLevel, ...]:
            if type(raw) is not list:
                raise EthUsdcBookStreamError(
                    "BOOK_STATE_INVALID", f"serialized {label} must be an array"
                )
            levels: list[EthUsdcPriceLevel] = []
            for item in raw:
                if type(item) is not dict or set(item) != {"price_usdc_per_eth", "amount_eth"}:
                    raise EthUsdcBookStreamError(
                        "BOOK_STATE_INVALID", f"serialized {label} level is malformed"
                    )
                try:
                    price = Decimal(item["price_usdc_per_eth"])
                    amount = Decimal(item["amount_eth"])
                except (InvalidOperation, TypeError, ValueError) as exc:
                    raise EthUsdcBookStreamError(
                        "BOOK_STATE_INVALID", f"serialized {label} number is invalid"
                    ) from exc
                if not price.is_finite() or price <= 0 or not amount.is_finite() or amount <= 0:
                    raise EthUsdcBookStreamError(
                        "BOOK_STATE_INVALID", f"serialized {label} number is outside its domain"
                    )
                levels.append(EthUsdcPriceLevel(price, amount))
            return tuple(levels)

        try:
            return cls(
                instrument_name=instrument_name,
                timestamp_ms=timestamp_ms,
                change_id=change_id,
                bids=decode_side(value["bids"], "bids"),
                asks=decode_side(value["asks"], "asks"),
                temporal_quality=quality,
                temporal_quality_reason_code=value.get("temporal_quality_reason_code"),
                source_payload_sha256=value.get("source_payload_sha256"),
                temporal_quality_trigger_payload_sha256=value.get("temporal_quality_trigger_payload_sha256"),
            )
        except (TypeError, ValueError) as exc:
            raise EthUsdcBookStreamError(
                "TEMPORAL_QUALITY_INVALID"
                if quality
                in {
                    TEMPORAL_QUALITY_EVENT_ORDERED,
                    TEMPORAL_QUALITY_SINGLE_POINT,
                    TEMPORAL_QUALITY_UNQUALIFIED,
                }
                else "BOOK_STATE_INVALID",
                "serialized book state quality or levels are inconsistent",
            ) from exc


@dataclass(frozen=True, slots=True)
class BookTemporalQualityReceipt:
    """Immutable quality sidecar bound to one archived source record and book state."""

    capture_session_id: str
    connection_id: str
    observation_epoch_id: str
    instrument_name: str
    record_sequence: int
    change_id: int
    prev_change_id: int | None
    source_payload_sha256: str
    trigger_payload_sha256: str | None
    source_record_sha256: str
    source_manifest_sha256: str
    book_state_sha256: str
    temporal_quality: str
    reason_code: str | None = None
    schema_version: str = "ov1.eth_usdc.book_temporal_quality.v1"

    def __post_init__(self) -> None:
        strings = (
            self.capture_session_id,
            self.connection_id,
            self.observation_epoch_id,
            self.instrument_name,
        )
        hashes = (
            self.source_payload_sha256,
            self.source_record_sha256,
            self.source_manifest_sha256,
            self.book_state_sha256,
        )
        if (
            any(type(item) is not str or not item for item in strings)
            or type(self.record_sequence) is not int
            or self.record_sequence <= 0
            or type(self.change_id) is not int
            or self.change_id <= 0
            or (
                self.prev_change_id is not None
                and (type(self.prev_change_id) is not int or self.prev_change_id <= 0)
            )
            or any(
                type(item) is not str
                or len(item) != 64
                or any(ch not in "0123456789abcdef" for ch in item)
                for item in hashes
            )
            or type(self.temporal_quality) is not str
            or self.temporal_quality not in KNOWN_TEMPORAL_QUALITIES - {TEMPORAL_QUALITY_UNKNOWN}
            or (
                self.temporal_quality == TEMPORAL_QUALITY_UNQUALIFIED
                and (
                    type(self.reason_code) is not str
                    or self.reason_code not in {
                        "EVENT_TIMESTAMP_REGRESSION",
                        "TEMPORAL_QUALITY_STICKY",
                    }
                    or type(self.trigger_payload_sha256) is not str
                    or len(self.trigger_payload_sha256) != 64
                    or any(ch not in "0123456789abcdef" for ch in self.trigger_payload_sha256)
                )
            )
            or (
                self.temporal_quality != TEMPORAL_QUALITY_UNQUALIFIED
                and self.reason_code is not None
            )
            or (
                self.temporal_quality != TEMPORAL_QUALITY_UNQUALIFIED
                and self.trigger_payload_sha256 is not None
            )
            or self.schema_version != "ov1.eth_usdc.book_temporal_quality.v1"
        ):
            raise ValueError("book temporal quality receipt is incomplete or inconsistent")

    @classmethod
    def bind(
        cls,
        book: StreamBookState,
        *,
        capture_session_id: str,
        connection_id: str,
        observation_epoch_id: str,
        record_sequence: int,
        prev_change_id: int | None,
        source_payload_sha256: str,
        source_record_sha256: str,
        source_manifest_sha256: str,
        trigger_payload_sha256: str | None = None,
        reason_code: str | None = None,
    ) -> BookTemporalQualityReceipt:
        state_hash = hashlib.sha256(_canonical_json(book.to_dict())).hexdigest()
        receipt = cls(
            capture_session_id=capture_session_id,
            connection_id=connection_id,
            observation_epoch_id=observation_epoch_id,
            instrument_name=book.instrument_name,
            record_sequence=record_sequence,
            change_id=book.change_id,
            prev_change_id=prev_change_id,
            source_payload_sha256=source_payload_sha256,
            trigger_payload_sha256=(
                book.temporal_quality_trigger_payload_sha256
                if trigger_payload_sha256 is None
                else trigger_payload_sha256
            ),
            source_record_sha256=source_record_sha256,
            source_manifest_sha256=source_manifest_sha256,
            book_state_sha256=state_hash,
            temporal_quality=book.temporal_quality,
            reason_code=(
                book.temporal_quality_reason_code if reason_code is None else reason_code
            ),
        )
        receipt.verify_book_state(book)
        return receipt

    def to_dict(self) -> dict[str, object]:
        return {
            "schema_version": self.schema_version,
            "capture_session_id": self.capture_session_id,
            "connection_id": self.connection_id,
            "observation_epoch_id": self.observation_epoch_id,
            "instrument_name": self.instrument_name,
            "record_sequence": self.record_sequence,
            "change_id": self.change_id,
            "prev_change_id": self.prev_change_id,
            "source_payload_sha256": self.source_payload_sha256,
            "trigger_payload_sha256": self.trigger_payload_sha256,
            "source_record_sha256": self.source_record_sha256,
            "source_manifest_sha256": self.source_manifest_sha256,
            "book_state_sha256": self.book_state_sha256,
            "temporal_quality": self.temporal_quality,
            "reason_code": self.reason_code,
        }

    @classmethod
    def from_dict(cls, value: object) -> BookTemporalQualityReceipt:
        fields = {
            "schema_version", "capture_session_id", "connection_id", "observation_epoch_id",
            "instrument_name", "record_sequence", "change_id", "prev_change_id",
            "source_payload_sha256", "source_record_sha256", "source_manifest_sha256",
            "book_state_sha256", "temporal_quality", "reason_code", "trigger_payload_sha256",
        }
        if type(value) is not dict or set(value) != fields:
            raise EthUsdcBookStreamError(
                "TEMPORAL_QUALITY_RECEIPT_INVALID", "quality receipt shape is invalid"
            )
        try:
            return cls(
                schema_version=value["schema_version"],
                capture_session_id=value["capture_session_id"],
                connection_id=value["connection_id"],
                observation_epoch_id=value["observation_epoch_id"],
                instrument_name=value["instrument_name"],
                record_sequence=value["record_sequence"],
                change_id=value["change_id"],
                prev_change_id=value["prev_change_id"],
                source_payload_sha256=value["source_payload_sha256"],
                trigger_payload_sha256=value["trigger_payload_sha256"],
                source_record_sha256=value["source_record_sha256"],
                source_manifest_sha256=value["source_manifest_sha256"],
                book_state_sha256=value["book_state_sha256"],
                temporal_quality=value["temporal_quality"],
                reason_code=value["reason_code"],
            )
        except (TypeError, ValueError) as exc:
            raise EthUsdcBookStreamError(
                "TEMPORAL_QUALITY_RECEIPT_INVALID", "quality receipt is inconsistent"
            ) from exc

    def verify_book_state(self, book: StreamBookState) -> None:
        if type(book) is not StreamBookState:
            raise EthUsdcBookStreamError(
                "TEMPORAL_QUALITY_BINDING_MISMATCH",
                "quality receipt does not bind a book state",
            )
        state_hash = hashlib.sha256(_canonical_json(book.to_dict())).hexdigest()
        if (
            book.instrument_name != self.instrument_name
            or book.change_id != self.change_id
            or book.temporal_quality != self.temporal_quality
            or book.source_payload_sha256 != self.source_payload_sha256
            or book.temporal_quality_trigger_payload_sha256 != self.trigger_payload_sha256
            or state_hash != self.book_state_sha256
        ):
            raise EthUsdcBookStreamError(
                "TEMPORAL_QUALITY_BINDING_MISMATCH",
                "quality receipt does not bind this book state",
            )


@dataclass(frozen=True, slots=True)
class StreamIndexPrice:
    """One venue-timestamped ETH_USDC index notification and its local receipt."""

    index_name: str
    price_usdc_per_eth: Decimal
    timestamp_ms: int
    received_at_utc: str
    received_monotonic_ns: int
    payload_sha256: str

    def to_dict(self) -> dict[str, object]:
        return {
            "index_name": self.index_name,
            "price_usdc_per_eth": str(self.price_usdc_per_eth),
            "venue_timestamp_ms": self.timestamp_ms,
            "local_received_at_utc": self.received_at_utc,
            "local_received_monotonic_ns": self.received_monotonic_ns,
            "payload_sha256": self.payload_sha256,
        }


@dataclass(frozen=True, slots=True)
class ValidatedBookEvent:
    """One accepted snapshot/change with both receipt and processing clocks."""

    receipt: BookStreamFrameReceipt
    book: StreamBookState
    incremental_update_count: int
    sequence_continuity_verified: bool
    processed_at_utc: str
    processed_monotonic_ns: int
    subscription_sent_at_utc: str
    connection_liveness: str
    session_remaining_seconds: float = MAX_SESSION_SECONDS
    index_reference: StreamIndexPrice | None = None


@dataclass(frozen=True, slots=True)
class IndexQuoteAlignment:
    valid: bool
    reason_code: str | None
    index_name: str | None
    index_price_usdc_per_eth: str | None
    index_timestamp_ms: int | None
    quote_timestamp_ms: int
    time_skew_ms: int | None
    clock_uncertainty_ms: str | None
    conservative_skew_ms: str | None
    maximum_skew_ms: int

    def to_dict(self) -> dict[str, object]:
        return {
            "validation": "PASS" if self.valid else "FAIL",
            "reason_code": self.reason_code,
            "index_name": self.index_name,
            "index_price_usdc_per_eth": self.index_price_usdc_per_eth,
            "index_timestamp_ms": self.index_timestamp_ms,
            "quote_timestamp_ms": self.quote_timestamp_ms,
            "index_to_quote_skew_ms": self.time_skew_ms,
            "clock_uncertainty_ms": self.clock_uncertainty_ms,
            "conservative_skew_with_uncertainty_ms": self.conservative_skew_ms,
            "maximum_skew_ms": self.maximum_skew_ms,
        }


@dataclass(frozen=True, slots=True)
class PairBookSynchronization:
    """Observable Call/Put synchronization, separate from UTC freshness authority."""

    valid: bool
    reason_code: str | None
    call_timestamp_ms: int
    put_timestamp_ms: int
    event_time_skew_ms: int
    call_received_monotonic_ns: int
    put_received_monotonic_ns: int
    local_receive_skew_ns: int
    local_receive_skew_ms: Decimal
    maximum_event_time_skew_ms: int
    maximum_local_receive_skew_ms: int
    trading_freshness_qualification: str = "UNKNOWN_CLOCK_BOUND_UNKNOWN"

    def to_dict(self) -> dict[str, object]:
        return {
            "valid": self.valid,
            "reason_code": self.reason_code,
            "call_venue_last_book_change_timestamp_ms": self.call_timestamp_ms,
            "put_venue_last_book_change_timestamp_ms": self.put_timestamp_ms,
            "venue_event_time_skew_ms": self.event_time_skew_ms,
            "call_last_change_received_monotonic_ns": self.call_received_monotonic_ns,
            "put_last_change_received_monotonic_ns": self.put_received_monotonic_ns,
            "local_receive_skew_ns": self.local_receive_skew_ns,
            "local_receive_skew_ms": str(self.local_receive_skew_ms),
            "maximum_event_time_skew_ms": self.maximum_event_time_skew_ms,
            "maximum_local_receive_skew_ms": self.maximum_local_receive_skew_ms,
            "trading_freshness_qualification": self.trading_freshness_qualification,
        }


def validate_call_put_book_synchronization(
    call_instrument: EthUsdcInstrument,
    put_instrument: EthUsdcInstrument,
    call_book: StreamBookState,
    put_book: StreamBookState,
    *,
    call_received_monotonic_ns: int,
    put_received_monotonic_ns: int,
    maximum_event_time_skew_ms: int = 100,
    maximum_local_receive_skew_ms: int = 2_000,
) -> PairBookSynchronization:
    """Apply the frozen pair synchronization gates without qualifying UTC age."""
    if (
        type(call_instrument) is not EthUsdcInstrument
        or type(put_instrument) is not EthUsdcInstrument
        or call_instrument.option_type != "call"
        or put_instrument.option_type != "put"
        or call_instrument.instrument_name == put_instrument.instrument_name
        or call_instrument.expiry_utc != put_instrument.expiry_utc
        or call_instrument.strike_usdc_per_eth != put_instrument.strike_usdc_per_eth
        or call_instrument.instrument_id == put_instrument.instrument_id
        or type(call_book) is not StreamBookState
        or type(put_book) is not StreamBookState
        or call_book.instrument_name != call_instrument.instrument_name
        or put_book.instrument_name != put_instrument.instrument_name
        or type(call_received_monotonic_ns) is not int
        or type(put_received_monotonic_ns) is not int
        or call_received_monotonic_ns < 0
        or put_received_monotonic_ns < 0
        or type(maximum_event_time_skew_ms) is not int
        or not 0 < maximum_event_time_skew_ms <= 100
        or type(maximum_local_receive_skew_ms) is not int
        or not 0 < maximum_local_receive_skew_ms <= 2_000
    ):
        raise ValueError("Call/Put synchronization inputs do not match the frozen pair contract")
    event_skew = abs(call_book.timestamp_ms - put_book.timestamp_ms)
    receive_skew_ns = abs(call_received_monotonic_ns - put_received_monotonic_ns)
    receive_skew_ms = Decimal(receive_skew_ns) / Decimal(1_000_000)
    event_ok = event_skew <= maximum_event_time_skew_ms
    receive_ok = receive_skew_ns <= maximum_local_receive_skew_ms * 1_000_000
    temporal_quality_ok = (
        call_book.temporal_quality in STRATEGY_ADMISSIBLE_TEMPORAL_QUALITIES
        and put_book.temporal_quality in STRATEGY_ADMISSIBLE_TEMPORAL_QUALITIES
    )
    reasons = []
    if not event_ok:
        reasons.append("EVENT_TIME_SKEW_EXCEEDS_100_MS")
    if not receive_ok:
        reasons.append("LOCAL_RECEIVE_SKEW_EXCEEDS_2000_MS")
    if not temporal_quality_ok:
        reasons.append("PAIR_TEMPORAL_QUALITY_UNKNOWN_OR_UNQUALIFIED")
    return PairBookSynchronization(
        valid=event_ok and receive_ok and temporal_quality_ok,
        reason_code=";".join(reasons) if reasons else None,
        call_timestamp_ms=call_book.timestamp_ms,
        put_timestamp_ms=put_book.timestamp_ms,
        event_time_skew_ms=event_skew,
        call_received_monotonic_ns=call_received_monotonic_ns,
        put_received_monotonic_ns=put_received_monotonic_ns,
        local_receive_skew_ns=receive_skew_ns,
        local_receive_skew_ms=receive_skew_ms,
        maximum_event_time_skew_ms=maximum_event_time_skew_ms,
        maximum_local_receive_skew_ms=maximum_local_receive_skew_ms,
    )


def validate_index_quote_alignment(
    index_reference: StreamIndexPrice | None,
    *,
    quote_timestamp_ms: int,
    clock_uncertainty_ms: object,
    maximum_skew_ms: int = MAX_INDEX_QUOTE_SKEW_MS,
) -> IndexQuoteAlignment:
    """Fail closed unless a prior venue index sample is within the skew budget.

    Clock uncertainty is added to the observed venue timestamp gap. Applying
    that uncertainty can only make the admission test stricter.
    """
    if (
        type(quote_timestamp_ms) is not int
        or quote_timestamp_ms < MIN_SUPPORTED_EPOCH_MS
        or quote_timestamp_ms > MAX_SUPPORTED_EPOCH_MS
        or type(maximum_skew_ms) is not int
        or not 0 < maximum_skew_ms <= MAX_INDEX_QUOTE_SKEW_MS
    ):
        raise ValueError("quote timestamp and skew ceiling must be valid bounded integers")
    index_name = index_reference.index_name if type(index_reference) is StreamIndexPrice else None
    index_price = (
        str(index_reference.price_usdc_per_eth) if type(index_reference) is StreamIndexPrice else None
    )
    index_timestamp = index_reference.timestamp_ms if type(index_reference) is StreamIndexPrice else None
    if type(index_reference) is not StreamIndexPrice:
        return IndexQuoteAlignment(
            False, "INDEX_REFERENCE_MISSING", None, None, None, quote_timestamp_ms,
            None, None, None, maximum_skew_ms,
        )
    if index_name != "eth_usdc" or not index_reference.price_usdc_per_eth.is_finite() or index_reference.price_usdc_per_eth <= 0:
        return IndexQuoteAlignment(
            False, "INDEX_IDENTITY_OR_PRICE_INVALID", index_name, index_price, index_timestamp,
            quote_timestamp_ms, None, None, None, maximum_skew_ms,
        )
    if (
        type(index_timestamp) is not int
        or index_timestamp < MIN_SUPPORTED_EPOCH_MS
        or index_timestamp > MAX_SUPPORTED_EPOCH_MS
    ):
        return IndexQuoteAlignment(
            False, "INDEX_TIMESTAMP_INVALID", index_name, index_price, index_timestamp,
            quote_timestamp_ms, None, None, None, maximum_skew_ms,
        )
    try:
        uncertainty = Decimal(str(clock_uncertainty_ms))
    except (InvalidOperation, ValueError, TypeError):
        uncertainty = Decimal("NaN")
    if not uncertainty.is_finite() or uncertainty < 0:
        return IndexQuoteAlignment(
            False, "CLOCK_UNCERTAINTY_INVALID", index_name, index_price, index_timestamp,
            quote_timestamp_ms, None, None, None, maximum_skew_ms,
        )
    skew = quote_timestamp_ms - index_timestamp
    if skew < 0:
        return IndexQuoteAlignment(
            False, "INDEX_TIMESTAMP_AFTER_QUOTE", index_name, index_price, index_timestamp,
            quote_timestamp_ms, skew, str(uncertainty), None, maximum_skew_ms,
        )
    conservative_skew = Decimal(skew) + uncertainty
    valid = conservative_skew <= Decimal(maximum_skew_ms)
    return IndexQuoteAlignment(
        valid,
        None if valid else "INDEX_QUOTE_SKEW_EXCEEDS_2000_MS_WITH_UNCERTAINTY",
        index_name,
        index_price,
        index_timestamp,
        quote_timestamp_ms,
        skew,
        str(uncertainty),
        str(conservative_skew),
        maximum_skew_ms,
    )


@dataclass(frozen=True, slots=True)
class BookStreamTranscript:
    instrument_name: str
    channel: str
    channels: tuple[str, ...]
    request_id: int
    request_sha256: str
    subscription_acknowledged: bool
    connection_opened_at_utc: str
    subscription_sent_at_utc: str | None
    connection_closed_at_utc: str
    elapsed_seconds: float
    stop_reason: str
    failure_code: str | None
    received_message_count: int
    received_payload_bytes: int
    snapshot_change_id: int | None
    incremental_update_count: int
    first_update_change_id: int | None
    final_change_id: int | None
    final_timestamp_ms: int | None
    frame_receipts: tuple[BookStreamFrameReceipt, ...]
    final_book: StreamBookState | None
    final_index_price: StreamIndexPrice | None
    transcript_sha256: str
    instrument_streams: tuple[dict[str, object], ...] = ()

    @property
    def sequence_continuity_verified(self) -> bool:
        return (
            self.subscription_acknowledged
            and self.snapshot_change_id is not None
            and self.incremental_update_count > 0
            and self.failure_code is None
            and self.final_book is not None
        )

    def to_dict(self) -> dict[str, object]:
        return {
            "instrument_name": self.instrument_name,
            "channel": self.channel,
            "channels": list(self.channels),
            "request_id": self.request_id,
            "request_sha256": self.request_sha256,
            "subscription_acknowledged": self.subscription_acknowledged,
            "connection_opened_at_utc": self.connection_opened_at_utc,
            "subscription_sent_at_utc": self.subscription_sent_at_utc,
            "connection_closed_at_utc": self.connection_closed_at_utc,
            "elapsed_seconds": self.elapsed_seconds,
            "stop_reason": self.stop_reason,
            "failure_code": self.failure_code,
            "received_message_count": self.received_message_count,
            "received_payload_bytes": self.received_payload_bytes,
            "snapshot_change_id": self.snapshot_change_id,
            "incremental_update_count": self.incremental_update_count,
            "first_update_change_id": self.first_update_change_id,
            "final_change_id": self.final_change_id,
            "final_timestamp_ms": self.final_timestamp_ms,
            "sequence_continuity_verified": self.sequence_continuity_verified,
            "frame_receipts": [item.to_dict() for item in self.frame_receipts],
            "final_book": _book_payload(self.final_book) if self.final_book else None,
            "final_index_price": self.final_index_price.to_dict() if self.final_index_price else None,
            "instrument_streams": list(self.instrument_streams),
            "transcript_sha256": self.transcript_sha256,
        }

    def to_order_book(
        self,
        *,
        subscription_requested_at_utc: datetime,
        continuity_state: str = "WS_CONTIGUOUS_CHANGE_ID",
    ) -> EthUsdcOrderBook:
        if not self.sequence_continuity_verified or self.final_book is None:
            raise EthUsdcBookStreamError(
                "STREAM_NOT_CONTIGUOUS", "a passing snapshot and at least one linked update are required"
            )
        if continuity_state != "WS_CONTIGUOUS_CHANGE_ID":
            raise ValueError("stream continuity label cannot be weakened or changed")
        if (
            type(subscription_requested_at_utc) is not datetime
            or subscription_requested_at_utc.tzinfo is None
            or subscription_requested_at_utc.utcoffset() != timedelta(0)
        ):
            raise ValueError("subscription request time must be aware UTC")
        final_frame = next(
            item
            for item in reversed(self.frame_receipts)
            if item.accepted and item.frame_kind == "book_change"
        )
        return EthUsdcOrderBook(
            instrument_name=self.instrument_name,
            state="open",
            venue_timestamp_utc=_epoch_ms_to_utc(self.final_book.timestamp_ms),
            local_requested_at_utc=subscription_requested_at_utc,
            local_received_at_utc=_parse_utc(final_frame.received_at_utc),
            change_id=self.final_book.change_id,
            bids=self.final_book.bids,
            asks=self.final_book.asks,
            source_response_sha256=self.transcript_sha256,
            continuity_state=continuity_state,
            temporal_quality=self.final_book.temporal_quality,
            temporal_quality_reason_code=self.final_book.temporal_quality_reason_code,
            source_payload_sha256=self.final_book.source_payload_sha256,
            temporal_quality_trigger_payload_sha256=(
                self.final_book.temporal_quality_trigger_payload_sha256
            ),
        )


def _json_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise EthUsdcBookStreamError("DUPLICATE_JSON_KEY", "JSON object has duplicate keys")
        result[key] = value
    return result


def _reject_json_constant(value: str) -> None:
    raise EthUsdcBookStreamError("NONFINITE_JSON_NUMBER", f"JSON token {value} is not finite")


def _strict_json(payload: bytes) -> object:
    try:
        return json.loads(
            payload.decode("utf-8"),
            parse_float=Decimal,
            parse_int=int,
            parse_constant=_reject_json_constant,
            object_pairs_hook=_json_object,
        )
    except EthUsdcBookStreamError:
        raise
    except (UnicodeDecodeError, json.JSONDecodeError, InvalidOperation, RecursionError) as exc:
        raise EthUsdcBookStreamError("MALFORMED_JSON", "frame is not bounded strict UTF-8 JSON") from exc


def _json_number(value: object, label: str, *, allow_zero: bool = False) -> Decimal:
    if type(value) is Decimal:
        number = value
    elif type(value) is int:
        number = Decimal(value)
    else:
        raise EthUsdcBookStreamError("INVALID_BOOK_NUMBER", f"{label} must be a JSON number")
    if (
        not number.is_finite()
        or len(number.as_tuple().digits) > MAX_JSON_NUMBER_DIGITS
        or abs(number.as_tuple().exponent) > MAX_ABS_JSON_EXPONENT
        or number.adjusted() < -MAX_ABS_JSON_EXPONENT
        or number.adjusted() > MAX_ABS_JSON_EXPONENT
        or (number < 0 if allow_zero else number <= 0)
    ):
        raise EthUsdcBookStreamError("INVALID_BOOK_NUMBER", f"{label} is outside the finite numeric domain")
    return number


def _positive_sequence(value: object, label: str) -> int:
    if type(value) is not int or not 0 < value <= (2**64 - 1):
        raise EthUsdcBookStreamError("INVALID_CHANGE_ID", f"{label} must be a positive uint64")
    return value


def _book_payload(book: StreamBookState | None) -> dict[str, object] | None:
    if book is None:
        return None
    return {
        "instrument_name": book.instrument_name,
        "timestamp_ms": book.timestamp_ms,
        "change_id": book.change_id,
        "temporal_quality": book.temporal_quality,
        "temporal_quality_reason_code": book.temporal_quality_reason_code,
        "source_payload_sha256": book.source_payload_sha256,
        "temporal_quality_trigger_payload_sha256": book.temporal_quality_trigger_payload_sha256,
        "bids": [
            {"price_usdc_per_eth": str(level.price_usdc_per_eth), "amount_eth": str(level.amount_eth)}
            for level in book.bids
        ],
        "asks": [
            {"price_usdc_per_eth": str(level.price_usdc_per_eth), "amount_eth": str(level.amount_eth)}
            for level in book.asks
        ],
    }


def _canonical_json(value: object) -> bytes:
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    ).encode("utf-8")


def _epoch_ms_to_utc(value: int) -> datetime:
    return datetime(1970, 1, 1, tzinfo=UTC) + timedelta(milliseconds=value)


def _parse_utc(value: str) -> datetime:
    if type(value) is not str or not value.endswith("Z"):
        raise ValueError("UTC timestamp must end in Z")
    return datetime.fromisoformat(value[:-1] + "+00:00")


def _utc_text(value: datetime) -> str:
    return value.astimezone(UTC).isoformat(timespec="microseconds").replace("+00:00", "Z")


class EthUsdcOrderBookStreamReducer:
    """Snapshot/delta reducer with explicit research-only timestamp tolerance."""

    def __init__(
        self,
        instrument: EthUsdcInstrument,
        caps: BookStreamCaps | None = None,
        *,
        include_index_channel: bool = False,
        subscription_channels: tuple[str, ...] | None = None,
        allow_empty_book_sides: bool = False,
        temporal_quality_mode: str = "STRICT",
    ) -> None:
        if type(instrument) is not EthUsdcInstrument:
            raise TypeError("one validated ETH_USDC instrument is required")
        if (
            instrument.base_currency != "ETH"
            or instrument.quote_currency != "USDC"
            or instrument.settlement_currency != "USDC"
            or instrument.instrument_type != "linear"
            or instrument.kind != "option"
            or not instrument.is_active
            or instrument.state != "open"
        ):
            raise ValueError("stream reducer only accepts an active ETH_USDC linear option")
        self.instrument = instrument
        self.channel = f"book.{instrument.instrument_name}.100ms"
        if type(include_index_channel) is not bool:
            raise TypeError("index channel mode must be an explicit boolean")
        if type(allow_empty_book_sides) is not bool:
            raise TypeError("empty book side mode must be an explicit boolean")
        if temporal_quality_mode not in {"STRICT", "RESEARCH_DIAGNOSTIC"}:
            raise ValueError("temporal quality mode must be STRICT or RESEARCH_DIAGNOSTIC")
        self.include_index_channel = include_index_channel
        self.allow_empty_book_sides = allow_empty_book_sides
        self.temporal_quality_mode = temporal_quality_mode
        self.index_channel = ETH_USDC_INDEX_CHANNEL if include_index_channel else None
        default_channels = (
            (self.channel, ETH_USDC_INDEX_CHANNEL)
            if include_index_channel
            else (self.channel,)
        )
        channels: tuple[str, ...]
        if subscription_channels is None:
            channels = default_channels
        elif (
            type(subscription_channels) is not tuple
            or not 1 <= len(subscription_channels) <= 8
            or any(type(channel) is not str or not channel for channel in subscription_channels)
            or len(set(subscription_channels)) != len(subscription_channels)
            or self.channel not in subscription_channels
            or (include_index_channel and ETH_USDC_INDEX_CHANNEL not in subscription_channels)
            or not all(
                is_allowlisted_public_channel(channel)
                and channel_matches_product_scope(channel, ETH_OPTION_PRODUCT_SCOPE)
                for channel in subscription_channels
            )
        ):
            raise ValueError("subscription channels must be a bounded ETH_USDC public feed set")
        else:
            channels = subscription_channels
        self.channels = channels
        self.caps = caps or BookStreamCaps()
        self.subscription_acknowledged = False
        self.failure_code: str | None = None
        self._snapshot_change_id: int | None = None
        self._incremental_count = 0
        self._first_update_change_id: int | None = None
        self._last_timestamp_ms: int | None = None
        self._last_change_id: int | None = None
        self._temporal_quality = TEMPORAL_QUALITY_UNKNOWN
        self._temporal_quality_reason_code: str | None = None
        self._source_payload_sha256: str | None = None
        self._temporal_quality_trigger_payload_sha256: str | None = None
        self._bids: dict[Decimal, Decimal] = {}
        self._asks: dict[Decimal, Decimal] = {}
        self._frames: list[BookStreamFrameReceipt] = []
        self._received_bytes = 0
        self._last_received_at_utc: datetime | None = None
        self._last_received_monotonic_ns: int | None = None
        self._last_index_timestamp_ms: int | None = None
        self._index_price: StreamIndexPrice | None = None

    @property
    def frame_receipts(self) -> tuple[BookStreamFrameReceipt, ...]:
        return tuple(self._frames)

    @property
    def received_message_count(self) -> int:
        return len(self._frames)

    @property
    def received_payload_bytes(self) -> int:
        return self._received_bytes

    @property
    def incremental_update_count(self) -> int:
        return self._incremental_count

    @property
    def snapshot_change_id(self) -> int | None:
        return self._snapshot_change_id

    @property
    def final_change_id(self) -> int | None:
        return self._last_change_id

    @property
    def final_timestamp_ms(self) -> int | None:
        return self._last_timestamp_ms

    @property
    def first_update_change_id(self) -> int | None:
        return self._first_update_change_id

    @property
    def book_state(self) -> StreamBookState | None:
        if self._last_change_id is None or self._last_timestamp_ms is None:
            return None
        return StreamBookState(
            instrument_name=self.instrument.instrument_name,
            timestamp_ms=self._last_timestamp_ms,
            change_id=self._last_change_id,
            bids=tuple(
                EthUsdcPriceLevel(price, amount)
                for price, amount in sorted(self._bids.items(), reverse=True)
            ),
            asks=tuple(
                EthUsdcPriceLevel(price, amount)
                for price, amount in sorted(self._asks.items())
            ),
            temporal_quality=self._temporal_quality,
            temporal_quality_reason_code=self._temporal_quality_reason_code,
            source_payload_sha256=self._source_payload_sha256,
            temporal_quality_trigger_payload_sha256=self._temporal_quality_trigger_payload_sha256,
        )

    def seed_continuation(
        self,
        book: StreamBookState,
        *,
        original_snapshot_change_id: int,
        cumulative_incremental_update_count: int,
        first_update_change_id: int | None,
        verified_subscription_ack_sha256: str,
    ) -> None:
        """Continue one bounded reducer segment from a state already verified on this socket.

        The caller must use this only for an internal memory-boundary rotation on
        the same connection. Reconnects start a new reducer and still require a
        venue snapshot.
        """
        if (
            self._frames
            or self._last_change_id is not None
            or self.subscription_acknowledged
            or type(book) is not StreamBookState
            or book.instrument_name != self.instrument.instrument_name
            or type(original_snapshot_change_id) is not int
            or original_snapshot_change_id <= 0
            or type(cumulative_incremental_update_count) is not int
            or cumulative_incremental_update_count < 0
            or (
                first_update_change_id is not None
                and (type(first_update_change_id) is not int or first_update_change_id <= 0)
            )
            or (cumulative_incremental_update_count == 0) != (first_update_change_id is None)
            or (
                first_update_change_id is not None
                and not original_snapshot_change_id < first_update_change_id
            )
            or type(verified_subscription_ack_sha256) is not str
            or len(verified_subscription_ack_sha256) != 64
            or any(char not in "0123456789abcdef" for char in verified_subscription_ack_sha256)
        ):
            raise ValueError("reducer continuation checkpoint is invalid")
        if (
            type(book.timestamp_ms) is not int
            or book.timestamp_ms < MIN_SUPPORTED_EPOCH_MS
            or book.timestamp_ms > MAX_SUPPORTED_EPOCH_MS
            or type(book.change_id) is not int
            or book.change_id <= 0
            or original_snapshot_change_id > book.change_id
            or (
                cumulative_incremental_update_count == 0
                and original_snapshot_change_id != book.change_id
            )
            or (
                cumulative_incremental_update_count > 0
                and original_snapshot_change_id >= book.change_id
            )
            or (
                first_update_change_id is not None
                and first_update_change_id > book.change_id
            )
        ):
            raise ValueError("reducer continuation book identity is invalid")
        bids = tuple(book.bids)
        asks = tuple(book.asks)
        if any(type(level) is not EthUsdcPriceLevel for level in (*bids, *asks)):
            raise ValueError("reducer continuation levels have invalid types")
        bid_prices = tuple(level.price_usdc_per_eth for level in bids)
        ask_prices = tuple(level.price_usdc_per_eth for level in asks)
        if (
            len(set(bid_prices)) != len(bid_prices)
            or len(set(ask_prices)) != len(ask_prices)
            or bid_prices != tuple(sorted(bid_prices, reverse=True))
            or ask_prices != tuple(sorted(ask_prices))
        ):
            raise ValueError("reducer continuation levels are not unique and price ordered")
        self._validate_book(bids, asks)
        for level in (*bids, *asks):
            if (
                not self.instrument.price_is_on_tick(level.price_usdc_per_eth)
                or not level.price_usdc_per_eth.is_finite()
                or not level.amount_eth.is_finite()
                or level.price_usdc_per_eth <= 0
                or level.amount_eth <= 0
            ):
                raise ValueError("reducer continuation levels violate the instrument contract")
        self._bids = {level.price_usdc_per_eth: level.amount_eth for level in bids}
        self._asks = {level.price_usdc_per_eth: level.amount_eth for level in asks}
        self._temporal_quality = book.temporal_quality
        self._temporal_quality_reason_code = book.temporal_quality_reason_code
        self._source_payload_sha256 = book.source_payload_sha256
        self._temporal_quality_trigger_payload_sha256 = book.temporal_quality_trigger_payload_sha256
        self._last_timestamp_ms = book.timestamp_ms
        self._last_change_id = book.change_id
        self._snapshot_change_id = original_snapshot_change_id
        self._incremental_count = cumulative_incremental_update_count
        self._first_update_change_id = first_update_change_id
        self.subscription_acknowledged = True

    def seed_index_continuation(
        self,
        index_price: StreamIndexPrice,
        *,
        verified_subscription_ack_sha256: str,
    ) -> None:
        """Continue a bounded index validator segment on the same socket."""
        if (
            self._frames
            or self.subscription_acknowledged
            or not self.include_index_channel
            or type(index_price) is not StreamIndexPrice
            or index_price.index_name != "eth_usdc"
            or not index_price.price_usdc_per_eth.is_finite()
            or index_price.price_usdc_per_eth <= 0
            or type(index_price.timestamp_ms) is not int
            or index_price.timestamp_ms < MIN_SUPPORTED_EPOCH_MS
            or index_price.timestamp_ms > MAX_SUPPORTED_EPOCH_MS
            or type(verified_subscription_ack_sha256) is not str
            or len(verified_subscription_ack_sha256) != 64
            or any(char not in "0123456789abcdef" for char in verified_subscription_ack_sha256)
        ):
            raise ValueError("index reducer continuation checkpoint is invalid")
        self._index_price = index_price
        self._last_index_timestamp_ms = index_price.timestamp_ms
        self.subscription_acknowledged = True

    @property
    def index_price(self) -> StreamIndexPrice | None:
        return self._index_price

    def feed(
        self,
        raw_payload: str | bytes,
        *,
        received_at_utc: datetime,
        received_monotonic_ns: int,
        expected_request_id: int,
    ) -> BookStreamFrameReceipt:
        payload = raw_payload.encode("utf-8") if type(raw_payload) is str else raw_payload
        if type(payload) is not bytes:
            raise TypeError("WebSocket data frame must be text or bytes")
        if (
            type(received_at_utc) is not datetime
            or received_at_utc.tzinfo is None
            or received_at_utc.utcoffset() != timedelta(0)
            or type(received_monotonic_ns) is not int
            or received_monotonic_ns < 0
            or type(expected_request_id) is not int
            or expected_request_id <= 0
        ):
            raise ValueError("frame receipt clock or subscription request identity is invalid")
        sequence = len(self._frames) + 1
        self._received_bytes += len(payload)
        payload_hash = hashlib.sha256(payload).hexdigest()
        parsed: object | None = None
        try:
            if (
                self._last_received_monotonic_ns is not None
                and received_monotonic_ns < self._last_received_monotonic_ns
            ):
                raise EthUsdcBookStreamError(
                    "LOCAL_MONOTONIC_CLOCK_REGRESSION", "local monotonic receipt clock must increase"
                )
            self._last_received_at_utc = received_at_utc
            self._last_received_monotonic_ns = received_monotonic_ns
            if len(payload) > self.caps.max_total_payload_bytes:
                raise EthUsdcBookStreamError("FRAME_PAYLOAD_LIMIT", "one frame exceeds the remaining payload ceiling")
            if self._received_bytes > self.caps.max_total_payload_bytes:
                raise EthUsdcBookStreamError("TOTAL_PAYLOAD_LIMIT", "received payload exceeds the 4 MiB session cap")
            if sequence > self.caps.max_received_messages:
                raise EthUsdcBookStreamError("MESSAGE_COUNT_LIMIT", "received message count exceeds the 500-message cap")
            if self.failure_code is not None:
                raise EthUsdcBookStreamError("FAILED_STREAM_TERMINAL", "a failed stream accepts no further frames")
            parsed = _strict_json(payload)
            if type(parsed) is not dict:
                raise EthUsdcBookStreamError("INVALID_RPC_ENVELOPE", "top-level frame must be an object")
            if parsed.get("jsonrpc") != "2.0":
                raise EthUsdcBookStreamError("INVALID_JSONRPC_VERSION", "frame must declare JSON-RPC 2.0")
            if "id" in parsed:
                self._accept_subscription_ack(parsed, expected_request_id)
                kind = "subscription_ack"
                channel = None
                instrument_name = None
                message_type = None
                change_id = None
                prev_change_id = None
                timestamp_ms = None
            else:
                params = parsed.get("params")
                channel = params.get("channel") if type(params) is dict else None
                if self.include_index_channel and channel == ETH_USDC_INDEX_CHANNEL:
                    index_name, price, timestamp_ms = self._accept_index_notification(parsed)
                    self._index_price = StreamIndexPrice(
                        index_name=index_name,
                        price_usdc_per_eth=price,
                        timestamp_ms=timestamp_ms,
                        received_at_utc=_utc_text(received_at_utc),
                        received_monotonic_ns=received_monotonic_ns,
                        payload_sha256=payload_hash,
                    )
                    instrument_name = None
                    message_type = "index_price"
                    change_id = None
                    prev_change_id = None
                    kind = "index_price"
                else:
                    channel, instrument_name, message_type, change_id, prev_change_id, timestamp_ms = (
                        self._accept_book_notification(parsed)
                    )
                    kind = "book_snapshot" if message_type == "snapshot" else "book_change"
            receipt = BookStreamFrameReceipt(
                sequence=sequence,
                payload_bytes=len(payload),
                payload_sha256=payload_hash,
                received_at_utc=_utc_text(received_at_utc),
                received_monotonic_ns=received_monotonic_ns,
                frame_kind=kind,
                channel=channel,
                instrument_name=instrument_name,
                message_type=message_type,
                change_id=change_id,
                prev_change_id=prev_change_id,
                timestamp_ms=timestamp_ms,
                accepted=True,
                rejection_code=None,
            )
            if kind in {"book_snapshot", "book_change"}:
                self._source_payload_sha256 = payload_hash
                if (
                    self._temporal_quality == TEMPORAL_QUALITY_UNQUALIFIED
                    and self._temporal_quality_trigger_payload_sha256 is None
                ):
                    self._temporal_quality_trigger_payload_sha256 = payload_hash
            self._frames.append(receipt)
            return receipt
        except EthUsdcBookStreamError as exc:
            self.failure_code = self.failure_code or exc.code
            data = parsed.get("params", {}) if type(parsed) is dict else {}
            data = data if type(data) is dict else {}
            body = data.get("data", {})
            body = body if type(body) is dict else {}
            self._frames.append(
                BookStreamFrameReceipt(
                    sequence=sequence,
                    payload_bytes=len(payload),
                    payload_sha256=payload_hash,
                    received_at_utc=_utc_text(received_at_utc),
                    received_monotonic_ns=received_monotonic_ns,
                    frame_kind="rejected_frame",
                    channel=data.get("channel") if type(data.get("channel")) is str else None,
                    instrument_name=body.get("instrument_name") if type(body.get("instrument_name")) is str else None,
                    message_type=body.get("type") if type(body.get("type")) is str else None,
                    change_id=body.get("change_id") if type(body.get("change_id")) is int else None,
                    prev_change_id=body.get("prev_change_id") if type(body.get("prev_change_id")) is int else None,
                    timestamp_ms=body.get("timestamp") if type(body.get("timestamp")) is int else None,
                    accepted=False,
                    rejection_code=exc.code,
                )
            )
            raise

    def _accept_subscription_ack(self, value: dict[str, Any], expected_request_id: int) -> None:
        if self.subscription_acknowledged:
            raise EthUsdcBookStreamError("DUPLICATE_SUBSCRIPTION_ACK", "only one ack is expected")
        if type(value.get("id")) is not int or value.get("id") != expected_request_id:
            raise EthUsdcBookStreamError("SUBSCRIPTION_ACK_ID_MISMATCH", "ack id must match the request exactly")
        if "error" in value:
            raise EthUsdcBookStreamError("SUBSCRIPTION_REJECTED", "public/subscribe returned an error")
        result = value.get("result")
        if (
            type(result) is not list
            or len(result) != len(self.channels)
            or any(type(channel) is not str for channel in result)
            or len(set(result)) != len(result)
            or set(result) != set(self.channels)
        ):
            raise EthUsdcBookStreamError("SUBSCRIPTION_CHANNEL_MISMATCH", "ack must confirm the exact requested channels")
        self.subscription_acknowledged = True

    def _accept_book_notification(
        self, value: dict[str, Any]
    ) -> tuple[str, str, str, int, int | None, int]:
        if not self.subscription_acknowledged:
            raise EthUsdcBookStreamError("NOTIFICATION_BEFORE_ACK", "subscription ack must precede book data")
        if value.get("method") != "subscription" or "params" not in value:
            raise EthUsdcBookStreamError("UNEXPECTED_WS_MESSAGE", "only subscription notifications are accepted")
        params = value.get("params")
        if type(params) is not dict or params.get("channel") != self.channel:
            raise EthUsdcBookStreamError("SUBSCRIPTION_CHANNEL_MISMATCH", "notification must match the frozen channel")
        body = params.get("data")
        if type(body) is not dict or body.get("instrument_name") != self.instrument.instrument_name:
            raise EthUsdcBookStreamError("INSTRUMENT_MISMATCH", "notification must match the frozen instrument")
        message_type = body.get("type")
        expected_type = "snapshot" if self._last_change_id is None else "change"
        if message_type != expected_type:
            code = "INITIAL_SNAPSHOT_REQUIRED" if self._last_change_id is None else "UNEXPECTED_SNAPSHOT_OR_TYPE"
            raise EthUsdcBookStreamError(code, f"expected first {expected_type} and then change notifications")
        timestamp_ms = body.get("timestamp")
        if (
            type(timestamp_ms) is not int
            or timestamp_ms < MIN_SUPPORTED_EPOCH_MS
            or timestamp_ms > MAX_SUPPORTED_EPOCH_MS
        ):
            raise EthUsdcBookStreamError("INVALID_EVENT_TIMESTAMP", "event timestamp must be integer epoch milliseconds")
        change_id = _positive_sequence(body.get("change_id"), "change_id")
        timestamp_regressed = (
            self._last_timestamp_ms is not None and timestamp_ms < self._last_timestamp_ms
        )
        if timestamp_regressed and self.temporal_quality_mode == "STRICT":
            raise EthUsdcBookStreamError("EVENT_TIMESTAMP_REGRESSION", "book event timestamp regressed")
        bids_raw = body.get("bids")
        asks_raw = body.get("asks")
        if type(bids_raw) is not list or type(asks_raw) is not list:
            raise EthUsdcBookStreamError("INVALID_BOOK_LEVELS", "bids and asks must both be arrays")
        if message_type == "snapshot":
            if "prev_change_id" in body:
                raise EthUsdcBookStreamError("SNAPSHOT_HAS_PREDECESSOR", "initial full snapshot must not carry a predecessor")
            bids = self._parse_snapshot_side(bids_raw, "bids")
            asks = self._parse_snapshot_side(asks_raw, "asks")
            self._validate_book(bids, asks)
            self._bids = {level.price_usdc_per_eth: level.amount_eth for level in bids}
            self._asks = {level.price_usdc_per_eth: level.amount_eth for level in asks}
            self._snapshot_change_id = change_id
        else:
            previous_id = _positive_sequence(body.get("prev_change_id"), "prev_change_id")
            if previous_id != self._last_change_id:
                raise EthUsdcBookStreamError("SEQUENCE_GAP", "prev_change_id does not match the last accepted change_id")
            if change_id <= previous_id:
                raise EthUsdcBookStreamError("NONINCREASING_CHANGE_ID", "change_id must increase but need not be adjacent")
            if not bids_raw and not asks_raw:
                raise EthUsdcBookStreamError("EMPTY_BOOK_CHANGE", "incremental update must contain at least one action")
            bids = self._apply_actions(self._bids, bids_raw, "bids")
            asks = self._apply_actions(self._asks, asks_raw, "asks")
            self._validate_book(bids, asks)
            self._bids = {level.price_usdc_per_eth: level.amount_eth for level in bids}
            self._asks = {level.price_usdc_per_eth: level.amount_eth for level in asks}
            self._incremental_count += 1
            self._first_update_change_id = self._first_update_change_id or change_id
        self._last_change_id = change_id
        self._last_timestamp_ms = timestamp_ms
        if message_type == "snapshot":
            self._temporal_quality = TEMPORAL_QUALITY_SINGLE_POINT
            self._temporal_quality_reason_code = None
            self._temporal_quality_trigger_payload_sha256 = None
        elif timestamp_regressed:
            # Preserve sequence-valid observations for research diagnostics, but
            # keep the temporal warning sticky through the rest of this epoch.
            self._temporal_quality = TEMPORAL_QUALITY_UNQUALIFIED
            self._temporal_quality_reason_code = "EVENT_TIMESTAMP_REGRESSION"
        elif self._temporal_quality == TEMPORAL_QUALITY_SINGLE_POINT:
            self._temporal_quality = TEMPORAL_QUALITY_EVENT_ORDERED
        return self.channel, self.instrument.instrument_name, message_type, change_id, (
            None if message_type == "snapshot" else previous_id
        ), timestamp_ms

    def _accept_index_notification(self, value: dict[str, Any]) -> tuple[str, Decimal, int]:
        if not self.subscription_acknowledged:
            raise EthUsdcBookStreamError("NOTIFICATION_BEFORE_ACK", "subscription ack must precede index data")
        if value.get("method") != "subscription" or "params" not in value:
            raise EthUsdcBookStreamError("UNEXPECTED_WS_MESSAGE", "only subscription notifications are accepted")
        params = value.get("params")
        if type(params) is not dict or params.get("channel") != ETH_USDC_INDEX_CHANNEL:
            raise EthUsdcBookStreamError("INDEX_CHANNEL_MISMATCH", "notification must match the exact ETH_USDC index channel")
        body = params.get("data")
        if type(body) is not dict or body.get("index_name") != "eth_usdc":
            raise EthUsdcBookStreamError("INDEX_IDENTITY_MISMATCH", "index_name must be exactly eth_usdc")
        timestamp_ms = body.get("timestamp")
        if (
            type(timestamp_ms) is not int
            or timestamp_ms < MIN_SUPPORTED_EPOCH_MS
            or timestamp_ms > MAX_SUPPORTED_EPOCH_MS
        ):
            raise EthUsdcBookStreamError("INVALID_INDEX_TIMESTAMP", "index timestamp must be integer epoch milliseconds")
        if self._last_index_timestamp_ms is not None and timestamp_ms < self._last_index_timestamp_ms:
            raise EthUsdcBookStreamError("INDEX_TIMESTAMP_REGRESSION", "index timestamp regressed")
        raw_index_price = body.get("index_price")
        raw_price = body.get("price")
        if raw_index_price is None and raw_price is None:
            raise EthUsdcBookStreamError("INDEX_PRICE_MISSING", "index_price or price is required")
        price = _json_number(
            raw_index_price if raw_index_price is not None else raw_price,
            "ETH_USDC index price",
        )
        if raw_index_price is not None and raw_price is not None:
            alternate = _json_number(raw_price, "ETH_USDC alternate index price")
            if alternate != price:
                raise EthUsdcBookStreamError("CONFLICTING_INDEX_PRICE_FIELDS", "price and index_price disagree")
        self._last_index_timestamp_ms = timestamp_ms
        return "eth_usdc", price, timestamp_ms

    def _parse_snapshot_side(self, rows: list[Any], side: str) -> tuple[EthUsdcPriceLevel, ...]:
        if (not rows and not self.allow_empty_book_sides) or len(rows) > self.caps.max_levels_per_side:
            raise EthUsdcBookStreamError("SNAPSHOT_DEPTH_INVALID", f"{side} must be nonempty and within the level cap")
        output: list[EthUsdcPriceLevel] = []
        seen: set[Decimal] = set()
        for row in rows:
            if type(row) is not list or len(row) != 3 or row[0] != "new":
                raise EthUsdcBookStreamError("MALFORMED_SNAPSHOT_LEVEL", "snapshot levels must be ['new', price, amount]")
            price = _json_number(row[1], f"{side} price")
            amount = _json_number(row[2], f"{side} amount")
            if price in seen:
                raise EthUsdcBookStreamError("DUPLICATE_SNAPSHOT_PRICE", f"{side} contains duplicate prices")
            seen.add(price)
            if not self.instrument.price_is_on_tick(price):
                raise EthUsdcBookStreamError("PRICE_OFF_TICK", f"{side} price violates the effective tick schedule")
            output.append(EthUsdcPriceLevel(price, amount))
        prices = [level.price_usdc_per_eth for level in output]
        ordered = sorted(prices, reverse=side == "bids")
        if prices != ordered:
            raise EthUsdcBookStreamError("SNAPSHOT_ORDER_INVALID", f"{side} is not ordered best-to-worst")
        return tuple(output)

    def _apply_actions(
        self, existing: dict[Decimal, Decimal], rows: list[Any], side: str
    ) -> tuple[EthUsdcPriceLevel, ...]:
        if len(rows) > self.caps.max_received_messages:
            raise EthUsdcBookStreamError("ACTION_COUNT_LIMIT", "one update exceeds the bounded action count")
        staged = dict(existing)
        touched: set[Decimal] = set()
        for row in rows:
            if (
                type(row) is not list
                or len(row) != 3
                or type(row[0]) is not str
                or row[0] not in {"new", "change", "delete"}
            ):
                raise EthUsdcBookStreamError("MALFORMED_BOOK_ACTION", "updates must be [action, price, amount]")
            action = row[0]
            price = _json_number(row[1], f"{side} action price")
            if price in touched:
                raise EthUsdcBookStreamError("DUPLICATE_BOOK_ACTION", "an update may touch each price at most once per side")
            touched.add(price)
            if not self.instrument.price_is_on_tick(price):
                raise EthUsdcBookStreamError("PRICE_OFF_TICK", f"{side} update violates the effective tick schedule")
            amount = _json_number(row[2], f"{side} action amount", allow_zero=action == "delete")
            present = price in staged
            if action == "new":
                if present:
                    raise EthUsdcBookStreamError("NEW_LEVEL_EXISTS", "new action requires an absent price")
                staged[price] = amount
            elif action == "change":
                if not present:
                    raise EthUsdcBookStreamError("CHANGE_LEVEL_ABSENT", "change action requires an existing price")
                staged[price] = amount
            else:
                if not present or amount != 0:
                    raise EthUsdcBookStreamError("DELETE_LEVEL_INVALID", "delete action requires a present price and zero amount")
                del staged[price]
        if len(staged) > self.caps.max_levels_per_side:
            raise EthUsdcBookStreamError("SIDE_LEVEL_LIMIT", f"{side} exceeds the maximum level count")
        return tuple(
            EthUsdcPriceLevel(price, amount)
            for price, amount in sorted(staged.items(), reverse=side == "bids")
        )

    def _validate_book(
        self, bids: tuple[EthUsdcPriceLevel, ...], asks: tuple[EthUsdcPriceLevel, ...]
    ) -> None:
        if not self.allow_empty_book_sides and (not bids or not asks):
            raise EthUsdcBookStreamError("TWO_SIDED_BOOK_REQUIRED", "book must retain positive bid and ask depth")
        if len(bids) > self.caps.max_levels_per_side or len(asks) > self.caps.max_levels_per_side:
            raise EthUsdcBookStreamError("SIDE_LEVEL_LIMIT", "book side exceeds the maximum level count")
        if len(bids) + len(asks) > self.caps.max_total_levels:
            raise EthUsdcBookStreamError("TOTAL_LEVEL_LIMIT", "book exceeds the total live level cap")
        if bids and asks and bids[0].price_usdc_per_eth >= asks[0].price_usdc_per_eth:
            raise EthUsdcBookStreamError("CROSSED_BOOK", "best bid must remain below best ask")


async def collect_one_public_book_session(
    instrument: EthUsdcInstrument,
    *,
    authorization_expires_at_utc: datetime,
    additional_instruments: tuple[EthUsdcInstrument, ...] = (),
    request_id: int | None = None,
    caps: BookStreamCaps | None = None,
    websocket_connect: Callable[..., Any] | None = None,
    on_validated_event: Callable[
        [ValidatedBookEvent], str | None | Awaitable[str | None]
    ] | None = None,
    on_raw_frame: Callable[[bytes, int, datetime, int], None] | None = None,
    include_index_channel: bool = False,
) -> BookStreamTranscript:
    """Open one public socket for one book or a frozen same-pair Call/Put pair."""
    active_caps = caps or BookStreamCaps()
    if (
        type(authorization_expires_at_utc) is not datetime
        or authorization_expires_at_utc.tzinfo is None
        or authorization_expires_at_utc.utcoffset() != timedelta(0)
    ):
        raise ValueError("explicit UTC mission expiry is required")
    if request_id is None:
        request_id = time.time_ns() // 1_000
    if type(request_id) is not int or request_id <= 0 or request_id > (2**63 - 1):
        raise ValueError("subscription request ID must be a positive bounded integer")
    if type(additional_instruments) is not tuple or len(additional_instruments) > 1:
        raise ValueError("at most one additional selected option may share this public session")
    instruments = (instrument, *additional_instruments)
    if len(instruments) == 2:
        call_put = {item.option_type for item in instruments if type(item) is EthUsdcInstrument}
        if (
            len(call_put) != 2
            or call_put != {"call", "put"}
            or instruments[0].expiry_utc != instruments[1].expiry_utc
            or instruments[0].strike_usdc_per_eth != instruments[1].strike_usdc_per_eth
            or instruments[0].instrument_name == instruments[1].instrument_name
            or include_index_channel
        ):
            raise ValueError("two-book mode requires the exact same-expiry, same-strike Call/Put pair")
    channels = tuple(f"book.{item.instrument_name}.100ms" for item in instruments)
    if len(set(channels)) != len(channels):
        raise ValueError("selected book channels must be unique")
    reducers = tuple(
        EthUsdcOrderBookStreamReducer(
            item,
            active_caps,
            include_index_channel=include_index_channel if len(instruments) == 1 else False,
            subscription_channels=channels if len(instruments) > 1 else None,
        )
        for item in instruments
    )
    reducer = reducers[0]
    channel = reducer.channel
    channels = reducer.channels
    reducer_by_channel = {item.channel: item for item in reducers}
    request_text = json.dumps(
        {
            "jsonrpc": "2.0",
            "id": request_id,
            "method": "public/subscribe",
            "params": {"channels": list(channels)},
        },
        sort_keys=True,
        separators=(",", ":"),
    )
    request_hash = hashlib.sha256(request_text.encode("utf-8")).hexdigest()
    # Use the high-resolution monotonic clock for this session's deadlines and
    # stamps. On Windows, ``time.monotonic`` may use 15.625 ms GetTickCount64
    # ticks while ``perf_counter`` is QueryPerformanceCounter-backed.
    clock = time.perf_counter
    monotonic_started = clock()
    wall_started = datetime.now(UTC)
    stop_reason = "NOT_STARTED"
    failure_code: str | None = None
    connection_opened_at: datetime | None = None
    subscription_sent_at: datetime | None = None
    raw_frame_count = 0
    raw_payload_bytes = 0
    websocket_connect = websocket_connect or _default_websocket_connect
    if wall_started >= authorization_expires_at_utc:
        stop_reason = "AUTHORIZATION_EXPIRED_BEFORE_CONNECT"
        failure_code = "AUTHORIZATION_EXPIRED"
    else:
        remaining_auth = max(0.0, (authorization_expires_at_utc - wall_started).total_seconds())
        session_budget = min(float(active_caps.max_session_seconds), remaining_auth)
        close_reserve_seconds = min(2.0, session_budget * 0.05)
        deadline = monotonic_started + max(0.0, session_budget - close_reserve_seconds)
        try:
            async with websocket_connect(
                PRODUCTION_WS_URL,
                open_timeout=min(10.0, session_budget),
                close_timeout=close_reserve_seconds,
                ping_interval=None,
                max_size=active_caps.max_total_payload_bytes,
                max_queue=1,
                compression=None,
            ) as websocket:
                connection_opened_at = datetime.now(UTC)
                subscription_sent_at = datetime.now(UTC)
                await websocket.send(request_text)
                stop_reason = "SESSION_TIME_LIMIT"
                while True:
                    remaining = min(deadline - clock(), (authorization_expires_at_utc - datetime.now(UTC)).total_seconds())
                    if remaining <= 0:
                        stop_reason = "AUTHORIZATION_EXPIRY" if datetime.now(UTC) >= authorization_expires_at_utc else "SESSION_TIME_LIMIT"
                        break
                    try:
                        raw = await asyncio.wait_for(websocket.recv(), timeout=remaining)
                    except asyncio.TimeoutError:
                        stop_reason = "SESSION_TIME_LIMIT"
                        break
                    received_monotonic_ns = time.perf_counter_ns()
                    received_at = datetime.now(UTC)
                    raw_payload = raw.encode("utf-8") if isinstance(raw, str) else raw
                    raw_frame_count += 1
                    raw_payload_bytes += len(raw_payload) if isinstance(raw_payload, bytes) else 0
                    if on_raw_frame is not None and isinstance(raw_payload, bytes):
                        on_raw_frame(
                            raw_payload,
                            raw_frame_count,
                            received_at,
                            received_monotonic_ns,
                        )
                    frame_reducer: EthUsdcOrderBookStreamReducer = reducer
                    receipt: BookStreamFrameReceipt
                    try:
                        try:
                            parsed = _strict_json(raw_payload)
                        except EthUsdcBookStreamError:
                            reducer.feed(
                                raw_payload,
                                received_at_utc=received_at,
                                received_monotonic_ns=received_monotonic_ns,
                                expected_request_id=request_id,
                            )
                            raise
                        if type(parsed) is dict and "id" in parsed:
                            receipt = reducer.feed(
                                raw_payload,
                                received_at_utc=received_at,
                                received_monotonic_ns=received_monotonic_ns,
                                expected_request_id=request_id,
                            )
                            for active_reducer in reducers[1:]:
                                active_reducer.feed(
                                    raw_payload,
                                    received_at_utc=received_at,
                                    received_monotonic_ns=received_monotonic_ns,
                                    expected_request_id=request_id,
                                )
                        else:
                            params = parsed.get("params") if type(parsed) is dict else None
                            notification_channel = (
                                params.get("channel") if type(params) is dict else None
                            )
                            if type(notification_channel) is str:
                                selected_reducer = reducer_by_channel.get(notification_channel)
                                if (
                                    selected_reducer is None
                                    and len(reducers) == 1
                                    and include_index_channel
                                ):
                                    selected_reducer = reducer
                            else:
                                selected_reducer = None
                            if selected_reducer is None:
                                frame_reducer = reducer
                            else:
                                frame_reducer = selected_reducer
                            receipt = frame_reducer.feed(
                                raw_payload,
                                received_at_utc=received_at,
                                received_monotonic_ns=received_monotonic_ns,
                                expected_request_id=request_id,
                            )
                    except EthUsdcBookStreamError as exc:
                        failure_code = exc.code
                        stop_reason = "VALIDATION_STOP"
                        break
                    if (
                        on_validated_event is not None
                        and receipt.accepted
                        and receipt.frame_kind in {"book_snapshot", "book_change"}
                    ):
                        current_book = frame_reducer.book_state
                        if current_book is None:
                            failure_code = "VALIDATED_EVENT_HAS_NO_BOOK_STATE"
                            stop_reason = "EVENT_HANDLER_FAILURE"
                            break
                        socket_state = getattr(websocket, "state", None)
                        socket_state_name = getattr(socket_state, "name", None)
                        connection_liveness = (
                            f"WEBSOCKET_{socket_state_name}"
                            if type(socket_state_name) is str
                            else "APPLICATION_FRAME_RECEIVED_ON_ACTIVE_SESSION"
                        )
                        event = ValidatedBookEvent(
                            receipt=receipt,
                            book=current_book,
                            incremental_update_count=frame_reducer.incremental_update_count,
                            sequence_continuity_verified=(
                                frame_reducer.subscription_acknowledged
                                and frame_reducer.snapshot_change_id is not None
                                and frame_reducer.incremental_update_count > 0
                                and frame_reducer.failure_code is None
                            ),
                            processed_at_utc=_utc_text(datetime.now(UTC)),
                            processed_monotonic_ns=time.perf_counter_ns(),
                            subscription_sent_at_utc=_utc_text(subscription_sent_at or connection_opened_at or wall_started),
                            connection_liveness=connection_liveness,
                            session_remaining_seconds=max(0.0, deadline - clock()),
                            index_reference=frame_reducer.index_price,
                        )
                        try:
                            handler_stop = on_validated_event(event)
                            if inspect.isawaitable(handler_stop):
                                handler_stop = await handler_stop
                        except Exception as exc:
                            failure_code = f"EVENT_HANDLER_FAILURE:{type(exc).__name__}"
                            stop_reason = "EVENT_HANDLER_FAILURE"
                            break
                        if handler_stop is not None:
                            if (
                                type(handler_stop) is not str
                                or not handler_stop
                                or len(handler_stop) > 64
                                or any(character not in "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_" for character in handler_stop)
                            ):
                                failure_code = "EVENT_HANDLER_STOP_CODE_INVALID"
                                stop_reason = "EVENT_HANDLER_FAILURE"
                            else:
                                stop_reason = f"EVENT_HANDLER_STOP:{handler_stop}"
                            break
                    if raw_frame_count >= active_caps.max_received_messages:
                        stop_reason = "MESSAGE_COUNT_LIMIT"
                        break
                    if raw_payload_bytes >= active_caps.max_total_payload_bytes:
                        stop_reason = "PAYLOAD_BYTE_LIMIT"
                        break
        except Exception as exc:
            # No reconnect or retry is possible. Keep a bounded local failure reason.
            response = getattr(exc, "response", None)
            status_code = getattr(response, "status_code", getattr(response, "status", None))
            if type(status_code) is not int:
                status_code = getattr(exc, "status_code", None)
            if type(status_code) is int and status_code in {401, 403, 407, 429, 451}:
                failure_code = f"SOURCE_ACCESS_BLOCKED_HTTP_{status_code}"
            else:
                failure_code = failure_code or f"CONNECTION_OR_TRANSPORT_FAILURE:{type(exc).__name__}"
            stop_reason = "CONNECTION_OR_TRANSPORT_FAILURE"
    monotonic_ended = clock()
    wall_ended = datetime.now(UTC)
    elapsed = max(0.0, monotonic_ended - monotonic_started)
    instrument_streams: tuple[dict[str, object], ...] = tuple(
        {
            "instrument_name": active_reducer.instrument.instrument_name,
            "channel": active_reducer.channel,
            "subscription_acknowledged": active_reducer.subscription_acknowledged,
            "failure_code": active_reducer.failure_code,
            "snapshot_change_id": active_reducer.snapshot_change_id,
            "incremental_update_count": active_reducer.incremental_update_count,
            "first_update_change_id": active_reducer.first_update_change_id,
            "final_change_id": active_reducer.final_change_id,
            "final_timestamp_ms": active_reducer.final_timestamp_ms,
            "sequence_continuity_verified": (
                active_reducer.subscription_acknowledged
                and active_reducer.snapshot_change_id is not None
                and active_reducer.incremental_update_count > 0
                and active_reducer.failure_code is None
                and active_reducer.book_state is not None
            ),
            "frame_receipts": [item.to_dict() for item in active_reducer.frame_receipts],
            "final_book": _book_payload(active_reducer.book_state),
        }
        for active_reducer in reducers
    )
    final_failure_code = failure_code or next(
        (item.failure_code for item in reducers if item.failure_code is not None),
        None,
    )
    partial = {
        "instrument_name": instrument.instrument_name,
        "channel": channel,
        "channels": list(channels),
        "request_id": request_id,
        "request_sha256": request_hash,
        "subscription_acknowledged": all(item.subscription_acknowledged for item in reducers),
        "connection_opened_at_utc": _utc_text(connection_opened_at or wall_started),
        "subscription_sent_at_utc": _utc_text(subscription_sent_at) if subscription_sent_at else None,
        "connection_closed_at_utc": _utc_text(wall_ended),
        "elapsed_seconds": round(elapsed, 6),
        "stop_reason": stop_reason,
        "failure_code": final_failure_code,
        "received_message_count": raw_frame_count,
        "received_payload_bytes": raw_payload_bytes,
        "snapshot_change_id": reducer.snapshot_change_id,
        "incremental_update_count": reducer.incremental_update_count,
        "first_update_change_id": reducer.first_update_change_id,
        "final_change_id": reducer.final_change_id,
        "final_timestamp_ms": reducer.final_timestamp_ms,
        "frame_receipts": [item.to_dict() for item in reducer.frame_receipts],
        "final_book": _book_payload(reducer.book_state),
        "final_index_price": reducer.index_price.to_dict() if reducer.index_price else None,
    }
    if len(reducers) > 1:
        partial["instrument_streams"] = list(instrument_streams)
    transcript_hash = hashlib.sha256(_canonical_json(partial)).hexdigest()
    return BookStreamTranscript(
        instrument_name=instrument.instrument_name,
        channel=channel,
        channels=channels,
        request_id=request_id,
        request_sha256=request_hash,
        subscription_acknowledged=all(item.subscription_acknowledged for item in reducers),
        connection_opened_at_utc=_utc_text(connection_opened_at or wall_started),
        subscription_sent_at_utc=_utc_text(subscription_sent_at) if subscription_sent_at else None,
        connection_closed_at_utc=_utc_text(wall_ended),
        elapsed_seconds=round(elapsed, 6),
        stop_reason=stop_reason,
        failure_code=final_failure_code,
        received_message_count=raw_frame_count,
        received_payload_bytes=raw_payload_bytes,
        snapshot_change_id=reducer.snapshot_change_id,
        incremental_update_count=reducer.incremental_update_count,
        first_update_change_id=reducer.first_update_change_id,
        final_change_id=reducer.final_change_id,
        final_timestamp_ms=reducer.final_timestamp_ms,
        frame_receipts=reducer.frame_receipts,
        final_book=reducer.book_state,
        final_index_price=reducer.index_price,
        transcript_sha256=transcript_hash,
        instrument_streams=instrument_streams if len(reducers) > 1 else (),
    )


def _default_websocket_connect(*args: Any, **kwargs: Any) -> Any:
    try:
        from websockets.asyncio.client import connect
    except ImportError:
        from websockets import connect  # type: ignore[no-redef]
    return connect(*args, **kwargs)

