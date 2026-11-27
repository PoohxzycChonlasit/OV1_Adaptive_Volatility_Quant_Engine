"""Pure, non-launching S2 public capture profile and fixture validators.

This module defines the narrow evidence plan. It deliberately contains no
network, filesystem, capture, authorization, trial, OOS, or trading operation.
The bounded phase receiver is implemented separately; a structurally valid
profile never grants capture-launch, trial, OOS, or order authority.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, datetime, time, timedelta
from decimal import Decimal, localcontext
from enum import StrEnum
from typing import Literal

from ov1.execution.s2_cost_evaluator import (
    S2_ADVERSE_HORIZONS,
    S2_LEGGING_HORIZONS,
    S2_STRESS_TRADE_TRIGGER_WINDOW_SECONDS,
    derive_common_quantity_btc,
)
from ov1.market.data import (
    BookLevel,
    is_allowlisted_future_id,
    is_allowlisted_option_id,
    is_allowlisted_public_channel,
)

S2_CAPTURE_PROFILE_ID = "OV1_S2_NARROW_DEVELOPMENT_CAPTURE_V1"
S2_OPPORTUNITY_ID = "S2_DAILY_09UTC_MINIMUM_LOT_ATM_LONG_STRADDLE_TO_DELIVERY_NO_HEDGE"
DECISION_CUTOFF_UTC = time(9, 0, 0, tzinfo=UTC)
DAILY_EXPIRY_TIME_UTC = time(8, 0, 0, tzinfo=UTC)
MAX_BOOK_AGE = timedelta(milliseconds=100)
BOOK_DEPTH = 10
MAX_OPTION_INSTRUMENTS = 14  # 15 total derivative IDs less one matching future.
MAX_TOTAL_INSTRUMENTS = 15  # Existing derivative manifest-v2 limit.
MAX_CHANNELS = 64  # Existing derivative manifest-v2 limit.
MAX_RAW_SESSION_BYTES = 512 * 1024 * 1024  # CaptureSessionWriter default.
MAX_RAW_RECORDS = 50_000  # CaptureSessionWriter default.
MAX_RAW_RECORD_BYTES = 24 * 1024 * 1024  # Capture record hard limit.
MAX_WS_FRAME_BYTES = 4 * 1024 * 1024  # Existing public WebSocket limit.
MAX_HTTP_RESPONSE_BYTES = 16 * 1024 * 1024  # Existing public HTTP limit.
MAX_NORMALIZED_SESSION_BYTES = 512 * 1024 * 1024  # normalize_session_streaming cap.
MAX_METADATA_COPY_BYTES = 16 * 1024 * 1024
MAX_OUTCOME_RAW_BYTES = 16 * 1024 * 1024
MAX_OUTCOME_NORMALIZED_BYTES = 16 * 1024 * 1024
MAX_MANIFEST_AND_RECEIPT_BYTES = 32 * 1024 * 1024
MAX_FIXED_SESSION_OVERHEAD_BYTES = 32 * 1024 * 1024
S2_TERMINAL_RECORD_RESERVE = 3
S2_TERMINAL_BYTE_RESERVE = 64 * 1024
S2_STRESS_HORIZONS = tuple(
    sorted(
        {horizon for _, horizon in S2_LEGGING_HORIZONS}
        | {horizon for _, horizon in S2_ADVERSE_HORIZONS}
    )
)
S2_LEG_ORDER_IDS = ("CALL_THEN_PUT", "PUT_THEN_CALL")
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_ZERO = Decimal("0")


class ProfileState(StrEnum):
    PROFILE_READY = "PROFILE_READY"
    ATM_CAPTURE_CAUSALITY_BLOCKED = "ATM_CAPTURE_CAUSALITY_BLOCKED"
    MISSING_REQUIRED_CHANNEL = "MISSING_REQUIRED_CHANNEL"
    UNSUPPORTED_BOOK_DEPTH = "UNSUPPORTED_BOOK_DEPTH"
    UNBOUNDED_RETENTION = "UNBOUNDED_RETENTION"
    PROSPECTIVE_OUTCOME_INGESTION_GAP = "PROSPECTIVE_OUTCOME_INGESTION_GAP"
    SOURCE_CAPABILITY_UNKNOWN = "SOURCE_CAPABILITY_UNKNOWN"
    INVALID_DISCOVERY = "INVALID_DISCOVERY"
    INSUFFICIENT_EXECUTION_EVIDENCE = "INSUFFICIENT_EXECUTION_EVIDENCE"
    CAPTURE_PROFILE_CAP_EXCEEDED = "CAPTURE_PROFILE_CAP_EXCEEDED"


class CaptureProfileError(ValueError):
    """A deterministic profile or evidence check failed closed."""

    def __init__(self, state: ProfileState, message: str) -> None:
        super().__init__(message)
        self.state = state


@dataclass(frozen=True, slots=True)
class OptionInstrumentMetadata:
    instrument_id: str
    expiration_utc: datetime
    strike_usdc_per_btc: Decimal
    option_type: Literal["call", "put"]
    is_active: bool
    base_currency: str
    quote_currency: str
    settlement_currency: str
    min_trade_amount_btc: Decimal
    contract_size_btc_per_contract: Decimal
    available_at_utc: datetime
    source_session_id: str
    source_record_id: str
    source_sequence: int
    source_record_sha256: str


@dataclass(frozen=True, slots=True)
class FutureInstrumentMetadata:
    instrument_id: str
    expiration_utc: datetime
    is_active: bool
    base_currency: str
    quote_currency: str
    settlement_currency: str
    available_at_utc: datetime
    source_session_id: str
    source_record_id: str
    source_sequence: int
    source_record_sha256: str


@dataclass(frozen=True, slots=True)
class ProfileBook:
    instrument_id: str
    expiration_utc: datetime
    bids: tuple[BookLevel, ...]
    asks: tuple[BookLevel, ...]
    exchange_time_utc: datetime
    available_at_utc: datetime
    source_session_id: str
    source_record_id: str
    source_sequence: int
    source_record_sha256: str
    source_integrity_valid: bool
    sequence_gap_free: bool
    initial_snapshot_seen: bool
    native_change_id: int | None = None


@dataclass(frozen=True, slots=True)
class ProfileIndexObservation:
    index_name: str
    price_usdc_per_btc: Decimal
    exchange_time_utc: datetime | None
    available_at_utc: datetime
    source_session_id: str
    source_record_id: str
    source_sequence: int
    source_record_sha256: str
    source_integrity_valid: bool
    sequence_gap_free: bool


@dataclass(frozen=True, slots=True)
class NarrowS2CaptureProfile:
    profile_id: str
    opportunity_id: str
    source_methods: tuple[str, ...]
    decision_cutoff_utc: datetime
    target_expiry_utc: datetime | None
    candidate_options: tuple[OptionInstrumentMetadata, ...]
    prearm_option_ids: tuple[str, ...]
    candidate_strikes_usdc_per_btc: tuple[Decimal, ...]
    matching_future_id: str | None
    prearm_channels: tuple[str, ...]
    subscription_channels: tuple[str, ...]
    prearm_timeout_seconds: int | None
    prearm_readiness_rule: tuple[str, ...]
    stress_channels_for_selected_pair: tuple[str, ...]
    stress_legging_end_utc: datetime
    stress_trade_trigger_window_seconds: int | None
    latest_stress_end_utc: datetime | None
    outcome_phase_separate: bool
    market_session_count_per_opportunity: int
    outcome_session_count_per_opportunity: int
    explicit_gaps_preserved: bool
    uses_global_sequence: bool
    max_concurrent_public_subscriptions: int
    heavy_workload: bool
    max_heavy_concurrency: int
    capture_launch_authorized: bool
    trial_registration_enabled: bool
    oos_access_enabled: bool
    order_authority_enabled: bool
    live_enabled: bool
    retention_upper_bound_bytes: int
    validation_states: tuple[ProfileState, ...]

    @property
    def status(self) -> ProfileState:
        return self.validation_states[0] if self.validation_states else ProfileState.PROFILE_READY

    @property
    def ready(self) -> bool:
        return not self.validation_states

    @property
    def stress_trigger_start(self) -> datetime:
        return self.decision_cutoff_utc

    @property
    def stress_trigger_end(self) -> datetime | None:
        if self.stress_trade_trigger_window_seconds is None:
            return None
        return self.decision_cutoff_utc + timedelta(
            seconds=self.stress_trade_trigger_window_seconds
        )

    @property
    def latest_required_stress_book_time(self) -> datetime | None:
        return self.latest_stress_end_utc


@dataclass(frozen=True, slots=True)
class SelectedAtmPair:
    call: OptionInstrumentMetadata
    put: OptionInstrumentMetadata
    future_metadata: FutureInstrumentMetadata
    call_book: ProfileBook
    put_book: ProfileBook
    future_book: ProfileBook
    decision_index: ProfileIndexObservation
    quantity_btc: Decimal
    future_midpoint_usdc_per_btc: Decimal
    call_ask_vwap_usdc_per_btc: Decimal
    put_ask_vwap_usdc_per_btc: Decimal


@dataclass(frozen=True, slots=True)
class RetainedByteUsage:
    raw_market_bytes: int = 0
    normalized_market_bytes: int = 0
    metadata_copy_bytes: int = 0
    official_outcome_raw_bytes: int = 0
    official_outcome_normalized_bytes: int = 0
    manifests_and_receipts_bytes: int = 0
    fixed_session_overhead_bytes: int = 0


_BYTE_CAPS = {
    "raw_market_bytes": MAX_RAW_SESSION_BYTES,
    "normalized_market_bytes": MAX_NORMALIZED_SESSION_BYTES,
    "metadata_copy_bytes": MAX_METADATA_COPY_BYTES,
    "official_outcome_raw_bytes": MAX_OUTCOME_RAW_BYTES,
    "official_outcome_normalized_bytes": MAX_OUTCOME_NORMALIZED_BYTES,
    "manifests_and_receipts_bytes": MAX_MANIFEST_AND_RECEIPT_BYTES,
    "fixed_session_overhead_bytes": MAX_FIXED_SESSION_OVERHEAD_BYTES,
}
MAX_OPPORTUNITY_RETAINED_BYTES = sum(_BYTE_CAPS.values())


@dataclass(frozen=True, slots=True)
class S2CapDecision:
    category_id: str
    current_usage: int
    cap: int
    proposed_increment: int
    resulting_usage: int
    decision: str
    failure_reason: str | None = None
    terminal: bool = False
    is_measurement: bool = False


class S2ProfileCapLedger:
    """One opportunity-local source of truth for frozen S2 cap accounting."""

    _CAPS = {
        **_BYTE_CAPS,
        "raw_record_count": MAX_RAW_RECORDS,
        "websocket_frame_bytes": MAX_WS_FRAME_BYTES,
        "raw_record_bytes": MAX_RAW_RECORD_BYTES,
        "http_response_bytes": MAX_HTTP_RESPONSE_BYTES,
        "instrument_count": MAX_TOTAL_INSTRUMENTS,
        "channel_count": MAX_CHANNELS,
        "market_manifest_receipts_bytes": MAX_MANIFEST_AND_RECEIPT_BYTES // 2,
    }
    _BYTE_CATEGORIES = frozenset(_BYTE_CAPS)
    _MEASUREMENT_CATEGORIES = frozenset(
        {"websocket_frame_bytes", "raw_record_bytes", "http_response_bytes"}
    )

    def __init__(self) -> None:
        self._usage = {category_id: 0 for category_id in self._CAPS}

    def propose(
        self, category_id: str, proposed_increment: int, *, terminal: bool = False
    ) -> S2CapDecision:
        if category_id not in self._CAPS:
            raise KeyError(f"unknown S2 cap category: {category_id}")
        if category_id in self._MEASUREMENT_CATEGORIES:
            raise KeyError(f"{category_id} is measured per item and cannot accumulate usage")
        if (
            isinstance(proposed_increment, bool)
            or not isinstance(proposed_increment, int)
            or proposed_increment < 0
        ):
            raise ValueError("cap increment must be a nonnegative integer")
        current = self._usage[category_id]
        cap = self._CAPS[category_id]
        resulting = current + proposed_increment
        reason: str | None = None
        receipt_categories = {
            "manifests_and_receipts_bytes",
            "market_manifest_receipts_bytes",
        }
        effective_cap = cap
        if category_id in receipt_categories and not terminal:
            effective_cap -= S2_TERMINAL_BYTE_RESERVE
        if resulting > effective_cap:
            reason = f"{category_id} exceeds its frozen S2 profile cap"
        elif category_id in self._BYTE_CATEGORIES:
            aggregate = sum(
                self._usage[item] + (proposed_increment if item == category_id else 0)
                for item in self._BYTE_CATEGORIES
            )
            if aggregate > MAX_OPPORTUNITY_RETAINED_BYTES:
                reason = "total retained bytes exceed the frozen opportunity envelope"
        return S2CapDecision(
            category_id=category_id,
            current_usage=current,
            cap=cap,
            proposed_increment=proposed_increment,
            resulting_usage=resulting,
            decision="REJECT" if reason is not None else "ALLOW",
            failure_reason=reason,
            terminal=terminal,
        )

    def commit(self, decision: S2CapDecision) -> None:
        current = self._usage.get(decision.category_id)
        if (
            current is None
            or decision.category_id in self._MEASUREMENT_CATEGORIES
            or decision.is_measurement
            or decision.decision != "ALLOW"
            or current != decision.current_usage
            or decision.resulting_usage != current + decision.proposed_increment
        ):
            raise CaptureProfileError(
                ProfileState.CAPTURE_PROFILE_CAP_EXCEEDED,
                decision.failure_reason or "stale or rejected S2 cap proposal",
            )
        verified = self.propose(
            decision.category_id,
            decision.proposed_increment,
            terminal=decision.terminal,
        )
        if (
            verified.decision != "ALLOW"
            or verified.resulting_usage != decision.resulting_usage
            or verified.cap != decision.cap
        ):
            raise CaptureProfileError(
                ProfileState.CAPTURE_PROFILE_CAP_EXCEEDED,
                verified.failure_reason or "S2 profile cap changed before commit",
            )
        self._usage[decision.category_id] = decision.resulting_usage

    def admit(
        self, category_id: str, proposed_increment: int, *, terminal: bool = False
    ) -> S2CapDecision:
        decision = self.propose(category_id, proposed_increment, terminal=terminal)
        if decision.decision != "ALLOW":
            raise CaptureProfileError(
                ProfileState.CAPTURE_PROFILE_CAP_EXCEEDED,
                decision.failure_reason or "S2 profile cap exceeded",
            )
        self.commit(decision)
        return decision

    def usage(self, category_id: str) -> int:
        if category_id not in self._CAPS:
            raise KeyError(f"unknown S2 cap category: {category_id}")
        return self._usage[category_id]

    @property
    def retained_byte_usage(self) -> RetainedByteUsage:
        return RetainedByteUsage(
            **{category: self._usage[category] for category in self._BYTE_CATEGORIES}
        )

    @property
    def retained_bytes(self) -> int:
        return sum(self._usage[category] for category in self._BYTE_CATEGORIES)

    def measure(self, category_id: str, proposed_increment: int) -> S2CapDecision:
        """Check a per-frame or per-record maximum without accumulating usage."""
        if category_id not in self._MEASUREMENT_CATEGORIES:
            raise KeyError(f"S2 cap category is not a per-item limit: {category_id}")
        if (
            isinstance(proposed_increment, bool)
            or not isinstance(proposed_increment, int)
            or proposed_increment < 0
        ):
            raise ValueError("cap measurement must be a nonnegative integer")
        cap = self._CAPS[category_id]
        reason = (
            f"{category_id} exceeds its frozen S2 profile cap" if proposed_increment > cap else None
        )
        return S2CapDecision(
            category_id=category_id,
            current_usage=0,
            cap=cap,
            proposed_increment=proposed_increment,
            resulting_usage=proposed_increment,
            decision="REJECT" if reason is not None else "ALLOW",
            failure_reason=reason,
            is_measurement=True,
        )

    def validate(self) -> int:
        return validate_retained_byte_usage(self.retained_byte_usage)


def _require_utc(value: datetime, label: str) -> None:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() != timedelta(0):
        raise ValueError(f"{label} must be an aware UTC timestamp")


def _require_source_identity(
    session_id: str, record_id: str, sequence: int, sha256: str, label: str
) -> None:
    if not session_id or not record_id:
        raise ValueError(f"{label} requires session and record identities")
    if isinstance(sequence, bool) or not isinstance(sequence, int) or sequence < 1:
        raise ValueError(f"{label} sequence must be a positive integer")
    if not _SHA256.fullmatch(sha256):
        raise ValueError(f"{label} requires a lowercase SHA-256")


def _product_is_btc_usdc(base: str, quote: str, settlement: str) -> bool:
    return base == "BTC" and quote == "USDC" and settlement == "USDC"


def _valid_option(item: OptionInstrumentMetadata, cutoff: datetime) -> bool:
    _require_utc(item.expiration_utc, "option expiry")
    _require_utc(item.available_at_utc, "option metadata availability")
    _require_source_identity(
        item.source_session_id,
        item.source_record_id,
        item.source_sequence,
        item.source_record_sha256,
        "option metadata",
    )
    return (
        is_allowlisted_option_id(item.instrument_id)
        and item.is_active is True
        and item.option_type in {"call", "put"}
        and _product_is_btc_usdc(item.base_currency, item.quote_currency, item.settlement_currency)
        and item.expiration_utc > cutoff
        and item.expiration_utc.timetz() == DAILY_EXPIRY_TIME_UTC
        and item.available_at_utc <= cutoff
        and isinstance(item.strike_usdc_per_btc, Decimal)
        and item.strike_usdc_per_btc.is_finite()
        and item.strike_usdc_per_btc > _ZERO
        and isinstance(item.min_trade_amount_btc, Decimal)
        and item.min_trade_amount_btc.is_finite()
        and item.min_trade_amount_btc > _ZERO
        and isinstance(item.contract_size_btc_per_contract, Decimal)
        and item.contract_size_btc_per_contract.is_finite()
        and item.contract_size_btc_per_contract > _ZERO
    )


def _valid_future(item: FutureInstrumentMetadata, expiry: datetime, cutoff: datetime) -> bool:
    _require_utc(item.expiration_utc, "future expiry")
    _require_utc(item.available_at_utc, "future metadata availability")
    _require_source_identity(
        item.source_session_id,
        item.source_record_id,
        item.source_sequence,
        item.source_record_sha256,
        "future metadata",
    )
    return (
        is_allowlisted_future_id(item.instrument_id)
        and item.is_active is True
        and _product_is_btc_usdc(item.base_currency, item.quote_currency, item.settlement_currency)
        and item.expiration_utc == expiry
        and item.available_at_utc <= cutoff
    )


def _candidate_pairs(
    options: tuple[OptionInstrumentMetadata, ...],
) -> tuple[tuple[Decimal, OptionInstrumentMetadata, OptionInstrumentMetadata], ...]:
    by_strike: dict[Decimal, dict[str, OptionInstrumentMetadata]] = {}
    for item in options:
        sides = by_strike.setdefault(item.strike_usdc_per_btc, {})
        if item.option_type in sides:
            raise CaptureProfileError(
                ProfileState.INVALID_DISCOVERY,
                "duplicate active option metadata exists for one expiry, strike, and side",
            )
        sides[item.option_type] = item
    pairs = tuple(
        (strike, sides["call"], sides["put"])
        for strike, sides in sorted(by_strike.items())
        if set(sides) == {"call", "put"}
    )
    if not pairs:
        raise CaptureProfileError(
            ProfileState.INVALID_DISCOVERY,
            "target expiry has no same-strike open call/put pair",
        )
    return pairs


def _prearm_channels(option_ids: tuple[str, ...], future_id: str) -> tuple[str, ...]:
    channels = ["deribit_price_index.btc_usdc"]
    channels.extend(f"book.{item}.none.{BOOK_DEPTH}.100ms" for item in option_ids)
    channels.append(f"book.{future_id}.none.{BOOK_DEPTH}.100ms")
    selected = tuple(sorted(channels))
    if len(selected) > MAX_CHANNELS or not all(
        is_allowlisted_public_channel(channel) for channel in selected
    ):
        raise CaptureProfileError(
            ProfileState.MISSING_REQUIRED_CHANNEL,
            "pre-arm channels exceed or violate the existing public channel contract",
        )
    return selected


def _subscription_channels(
    prearm_channels: tuple[str, ...], option_ids: tuple[str, ...]
) -> tuple[str, ...]:
    selected = tuple(
        sorted(
            set(prearm_channels) | {f"trades.{instrument_id}.100ms" for instrument_id in option_ids}
        )
    )
    if len(selected) > MAX_CHANNELS or not all(
        is_allowlisted_public_channel(channel) for channel in selected
    ):
        raise CaptureProfileError(
            ProfileState.CAPTURE_PROFILE_CAP_EXCEEDED,
            "single-session phase subscription exceeds the frozen public channel cap",
        )
    return selected


def stress_channels_for_pair(call_id: str, put_id: str) -> tuple[str, ...]:
    if (
        call_id == put_id
        or not is_allowlisted_option_id(call_id)
        or not is_allowlisted_option_id(put_id)
    ):
        raise CaptureProfileError(
            ProfileState.MISSING_REQUIRED_CHANNEL,
            "stress scope must contain the selected BTC_USDC call and put only",
        )
    channels = tuple(
        sorted(
            channel
            for instrument_id in (call_id, put_id)
            for channel in (
                f"book.{instrument_id}.none.{BOOK_DEPTH}.100ms",
                f"trades.{instrument_id}.100ms",
            )
        )
    )
    if not all(is_allowlisted_public_channel(channel) for channel in channels):
        raise CaptureProfileError(
            ProfileState.MISSING_REQUIRED_CHANNEL,
            "selected-pair stress channels are not public-allowlisted",
        )
    return channels


def validate_phase_channels(actual: tuple[str, ...], expected: tuple[str, ...]) -> None:
    if actual != expected or len(set(actual)) != len(actual):
        raise CaptureProfileError(
            ProfileState.MISSING_REQUIRED_CHANNEL,
            "channel set differs from the exact sorted phase allowlist",
        )
    if not all(is_allowlisted_public_channel(channel) for channel in actual):
        raise CaptureProfileError(
            ProfileState.MISSING_REQUIRED_CHANNEL,
            "phase contains a non-allowlisted or unrelated channel",
        )


def build_narrow_s2_capture_profile(
    *,
    decision_cutoff_utc: datetime,
    option_metadata: tuple[OptionInstrumentMetadata, ...],
    future_metadata: tuple[FutureInstrumentMetadata, ...],
) -> NarrowS2CaptureProfile:
    """Build a deterministic plan from authoritative metadata, without launching capture."""
    _require_utc(decision_cutoff_utc, "decision cutoff")
    if decision_cutoff_utc.timetz() != DECISION_CUTOFF_UTC:
        raise ValueError("S2 scheduled decision cutoff must be exactly 09:00:00 UTC")
    if type(option_metadata) is not tuple or type(future_metadata) is not tuple:
        raise TypeError("discovery metadata inputs must be immutable tuples")

    eligible = tuple(item for item in option_metadata if _valid_option(item, decision_cutoff_utc))
    eligible_expiries = tuple(sorted({item.expiration_utc for item in eligible}))
    states: list[ProfileState] = []
    target_expiry = eligible_expiries[0] if eligible_expiries else None
    option_ids: tuple[str, ...] = ()
    candidate_options: tuple[OptionInstrumentMetadata, ...] = ()
    strikes: tuple[Decimal, ...] = ()
    future_id: str | None = None
    channels: tuple[str, ...] = ()

    if target_expiry is None:
        states.append(ProfileState.INVALID_DISCOVERY)
    else:
        target_options = tuple(item for item in eligible if item.expiration_utc == target_expiry)
        pairs = _candidate_pairs(target_options)
        candidate_options = tuple(item for _, call, put in pairs for item in (call, put))
        candidate_options = tuple(
            sorted(candidate_options, key=lambda item: (item.strike_usdc_per_btc, item.option_type))
        )
        option_ids = tuple(sorted(item.instrument_id for item in candidate_options))
        strikes = tuple(strike for strike, _, _ in pairs)
        if len(option_ids) > MAX_OPTION_INSTRUMENTS:
            states.extend(
                (
                    ProfileState.CAPTURE_PROFILE_CAP_EXCEEDED,
                    ProfileState.ATM_CAPTURE_CAUSALITY_BLOCKED,
                )
            )
        matching_futures = tuple(
            item
            for item in future_metadata
            if _valid_future(item, target_expiry, decision_cutoff_utc)
        )
        if len(matching_futures) != 1:
            states.append(ProfileState.INVALID_DISCOVERY)
        else:
            future_id = matching_futures[0].instrument_id
            if len(option_ids) + 1 > MAX_TOTAL_INSTRUMENTS:
                states.extend(
                    (
                        ProfileState.CAPTURE_PROFILE_CAP_EXCEEDED,
                        ProfileState.ATM_CAPTURE_CAUSALITY_BLOCKED,
                    )
                )
            if len(option_ids) <= MAX_OPTION_INSTRUMENTS:
                channels = _prearm_channels(option_ids, future_id)

    subscription_channels = _subscription_channels(channels, option_ids) if channels else ()
    ordered_states = tuple(dict.fromkeys(states))
    latest_stress_end = latest_stress_end_utc(
        decision_cutoff_utc, S2_STRESS_TRADE_TRIGGER_WINDOW_SECONDS
    )
    return NarrowS2CaptureProfile(
        profile_id=S2_CAPTURE_PROFILE_ID,
        opportunity_id=S2_OPPORTUNITY_ID,
        source_methods=("public/get_instruments", "public/subscribe", "public/test"),
        decision_cutoff_utc=decision_cutoff_utc,
        target_expiry_utc=target_expiry,
        candidate_options=candidate_options,
        prearm_option_ids=option_ids,
        candidate_strikes_usdc_per_btc=strikes,
        matching_future_id=future_id,
        prearm_channels=channels,
        subscription_channels=subscription_channels,
        prearm_timeout_seconds=None,
        prearm_readiness_rule=(
            "subscription confirmation matches the exact pre-arm channel set",
            "every candidate and the matching future has a complete grouped-book state "
            "with source identity",
            "change IDs increase on one connection; an optional previous ID must match; "
            "gaps and disconnects fail closed",
            "acknowledgment and initial books have exchange/source time no later than "
            "local availability, strictly before cutoff",
        ),
        stress_channels_for_selected_pair=(),
        stress_legging_end_utc=decision_cutoff_utc + max(S2_STRESS_HORIZONS),
        stress_trade_trigger_window_seconds=S2_STRESS_TRADE_TRIGGER_WINDOW_SECONDS,
        latest_stress_end_utc=latest_stress_end,
        outcome_phase_separate=True,
        market_session_count_per_opportunity=1,
        outcome_session_count_per_opportunity=1,
        explicit_gaps_preserved=True,
        uses_global_sequence=False,
        max_concurrent_public_subscriptions=1,
        heavy_workload=True,
        max_heavy_concurrency=1,
        capture_launch_authorized=False,
        trial_registration_enabled=False,
        oos_access_enabled=False,
        order_authority_enabled=False,
        live_enabled=False,
        retention_upper_bound_bytes=MAX_OPPORTUNITY_RETAINED_BYTES,
        validation_states=ordered_states,
    )


def _validate_book(
    book: ProfileBook,
    *,
    expected_instrument_id: str,
    expected_expiry_utc: datetime,
    cutoff_utc: datetime,
    session_id: str | None = None,
) -> None:
    if book.instrument_id != expected_instrument_id or book.expiration_utc != expected_expiry_utc:
        raise CaptureProfileError(
            ProfileState.INSUFFICIENT_EXECUTION_EVIDENCE,
            "book identity does not match the selected metadata instrument and expiry",
        )
    for label, value in (
        ("book expiry", book.expiration_utc),
        ("book exchange time", book.exchange_time_utc),
        ("book availability", book.available_at_utc),
    ):
        _require_utc(value, label)
    _require_source_identity(
        book.source_session_id,
        book.source_record_id,
        book.source_sequence,
        book.source_record_sha256,
        "book snapshot",
    )
    if (
        type(book.source_integrity_valid) is not bool
        or type(book.sequence_gap_free) is not bool
        or type(book.initial_snapshot_seen) is not bool
    ):
        raise ValueError("book integrity, sequence, and snapshot states must be exact booleans")
    if (
        not book.source_integrity_valid
        or not book.sequence_gap_free
        or not book.initial_snapshot_seen
        or book.exchange_time_utc > book.available_at_utc
        or book.available_at_utc > cutoff_utc
        or book.exchange_time_utc > cutoff_utc
        or cutoff_utc - book.available_at_utc > MAX_BOOK_AGE
        or cutoff_utc - book.exchange_time_utc > MAX_BOOK_AGE
        or (session_id is not None and book.source_session_id != session_id)
    ):
        raise CaptureProfileError(
            ProfileState.INSUFFICIENT_EXECUTION_EVIDENCE,
            "book is stale, post-cutoff, unavailable, gapped, or lacks source continuity",
        )
    if not book.bids or not book.asks or len(book.bids) > BOOK_DEPTH or len(book.asks) > BOOK_DEPTH:
        raise CaptureProfileError(
            ProfileState.UNSUPPORTED_BOOK_DEPTH,
            "book must contain one through ten bounded levels on both sides",
        )
    if any(
        type(level) is not BookLevel or level.price <= _ZERO or level.amount <= _ZERO
        for level in (*book.bids, *book.asks)
    ):
        raise CaptureProfileError(
            ProfileState.INSUFFICIENT_EXECUTION_EVIDENCE,
            "book levels must have positive price and displayed BTC amount",
        )
    if any(a.price < b.price for a, b in zip(book.bids, book.bids[1:], strict=False)) or any(
        a.price > b.price for a, b in zip(book.asks, book.asks[1:], strict=False)
    ):
        raise CaptureProfileError(
            ProfileState.INSUFFICIENT_EXECUTION_EVIDENCE,
            "book levels are not ordered best-to-worst",
        )
    if book.bids[0].price >= book.asks[0].price:
        raise CaptureProfileError(
            ProfileState.INSUFFICIENT_EXECUTION_EVIDENCE,
            "crossed or locked book cannot support the entry walk",
        )


def _ask_vwap(book: ProfileBook, quantity_btc: Decimal) -> Decimal:
    remaining = quantity_btc
    debit = _ZERO
    for level in book.asks:
        taken = min(remaining, level.amount)
        debit += taken * level.price
        remaining -= taken
        if remaining == _ZERO:
            return debit / quantity_btc
    raise CaptureProfileError(
        ProfileState.INSUFFICIENT_EXECUTION_EVIDENCE,
        "displayed ask depth cannot fully execute the metadata-derived common minimum",
    )


def select_cutoff_atm_pair(
    profile: NarrowS2CaptureProfile,
    *,
    future: FutureInstrumentMetadata,
    future_book: ProfileBook,
    option_books_by_id: dict[str, ProfileBook],
    index_observations: tuple[ProfileIndexObservation, ...],
) -> SelectedAtmPair:
    """Select by the causal matching-future midpoint and validate both cutoff books."""
    if profile.target_expiry_utc is None or profile.matching_future_id is None:
        raise CaptureProfileError(
            ProfileState.INVALID_DISCOVERY, "profile lacks a unique expiry/future"
        )
    if (
        future.instrument_id != profile.matching_future_id
        or future.expiration_utc != profile.target_expiry_utc
        or not _valid_future(future, profile.target_expiry_utc, profile.decision_cutoff_utc)
    ):
        raise CaptureProfileError(
            ProfileState.INVALID_DISCOVERY, "future metadata is not expiry-matched"
        )
    _validate_book(
        future_book,
        expected_instrument_id=future.instrument_id,
        expected_expiry_utc=profile.target_expiry_utc,
        cutoff_utc=profile.decision_cutoff_utc,
    )
    decision_index = select_cutoff_index_observation(
        index_observations,
        cutoff_utc=profile.decision_cutoff_utc,
        source_session_id=future_book.source_session_id,
    )
    future_mid = (future_book.bids[0].price + future_book.asks[0].price) / Decimal("2")
    if len(profile.prearm_option_ids) > MAX_OPTION_INSTRUMENTS:
        raise CaptureProfileError(
            ProfileState.ATM_CAPTURE_CAUSALITY_BLOCKED,
            "complete candidate strike set exceeds the existing derivative instrument cap",
        )
    pairs = _candidate_pairs(profile.candidate_options)
    with localcontext() as context:
        context.prec = 50
        selected_strike, call, put = min(
            pairs,
            key=lambda item: (
                abs((item[0] / future_mid).ln()),
                item[0],
            ),
        )
    del selected_strike
    if not {call.instrument_id, put.instrument_id} <= set(profile.prearm_option_ids):
        raise CaptureProfileError(
            ProfileState.ATM_CAPTURE_CAUSALITY_BLOCKED,
            "selected ATM pair is outside the persisted pre-arm instrument set",
        )
    call_book = option_books_by_id.get(call.instrument_id)
    put_book = option_books_by_id.get(put.instrument_id)
    if call_book is None or put_book is None:
        raise CaptureProfileError(
            ProfileState.INSUFFICIENT_EXECUTION_EVIDENCE,
            "selected call and put books must both exist at the decision cutoff",
        )
    _validate_book(
        call_book,
        expected_instrument_id=call.instrument_id,
        expected_expiry_utc=profile.target_expiry_utc,
        cutoff_utc=profile.decision_cutoff_utc,
        session_id=future_book.source_session_id,
    )
    _validate_book(
        put_book,
        expected_instrument_id=put.instrument_id,
        expected_expiry_utc=profile.target_expiry_utc,
        cutoff_utc=profile.decision_cutoff_utc,
        session_id=future_book.source_session_id,
    )
    quantity = derive_common_quantity_btc(
        call.min_trade_amount_btc,
        call.min_trade_amount_btc,
        put.min_trade_amount_btc,
        put.min_trade_amount_btc,
    )
    return SelectedAtmPair(
        call=call,
        put=put,
        future_metadata=future,
        call_book=call_book,
        put_book=put_book,
        future_book=future_book,
        decision_index=decision_index,
        quantity_btc=quantity,
        future_midpoint_usdc_per_btc=future_mid,
        call_ask_vwap_usdc_per_btc=_ask_vwap(call_book, quantity),
        put_ask_vwap_usdc_per_btc=_ask_vwap(put_book, quantity),
    )


def latest_stress_end_utc(
    decision_cutoff_utc: datetime, trade_trigger_window_seconds: int | None
) -> datetime | None:
    _require_utc(decision_cutoff_utc, "decision cutoff")
    if trade_trigger_window_seconds is None:
        return None
    if (
        isinstance(trade_trigger_window_seconds, bool)
        or not isinstance(trade_trigger_window_seconds, int)
        or trade_trigger_window_seconds < 0
    ):
        raise ValueError("trade trigger window must be a nonnegative integer")
    markout_horizon = max(S2_ADVERSE_HORIZONS, key=lambda item: item[1])[1]
    latest_trade_end = (
        decision_cutoff_utc + timedelta(seconds=trade_trigger_window_seconds) + markout_horizon
    )
    legging_end = decision_cutoff_utc + max(S2_LEGGING_HORIZONS, key=lambda item: item[1])[1]
    return max(latest_trade_end, legging_end)


def validate_index_name(index_name: str) -> None:
    if index_name != "btc_usdc":
        raise CaptureProfileError(
            ProfileState.MISSING_REQUIRED_CHANNEL,
            "S2 decision reference requires the exact btc_usdc index",
        )


def select_cutoff_index_observation(
    observations: tuple[ProfileIndexObservation, ...],
    *,
    cutoff_utc: datetime,
    source_session_id: str,
) -> ProfileIndexObservation:
    """Select the latest causal btc_usdc index record from one local source session."""
    _require_utc(cutoff_utc, "decision cutoff")
    if type(observations) is not tuple:
        raise TypeError("index observations must be an immutable tuple")
    eligible: list[ProfileIndexObservation] = []
    for item in observations:
        validate_index_name(item.index_name)
        if item.exchange_time_utc is None:
            raise CaptureProfileError(
                ProfileState.INSUFFICIENT_EXECUTION_EVIDENCE,
                "decision index has no exchange event time for causal qualification",
            )
        _require_utc(item.exchange_time_utc, "index exchange time")
        _require_utc(item.available_at_utc, "index availability")
        if item.available_at_utc > cutoff_utc or item.exchange_time_utc > cutoff_utc:
            continue
        _require_source_identity(
            item.source_session_id,
            item.source_record_id,
            item.source_sequence,
            item.source_record_sha256,
            "decision index",
        )
        if (
            item.source_session_id != source_session_id
            or not isinstance(item.price_usdc_per_btc, Decimal)
            or not item.price_usdc_per_btc.is_finite()
            or item.price_usdc_per_btc <= _ZERO
            or type(item.source_integrity_valid) is not bool
            or type(item.sequence_gap_free) is not bool
            or not item.source_integrity_valid
            or not item.sequence_gap_free
        ):
            raise CaptureProfileError(
                ProfileState.INSUFFICIENT_EXECUTION_EVIDENCE,
                "decision index lacks positive, source-bound, gap-free causal evidence",
            )
        eligible.append(item)
    if not eligible:
        raise CaptureProfileError(
            ProfileState.INSUFFICIENT_EXECUTION_EVIDENCE,
            "no causal btc_usdc index observation is available by the decision cutoff",
        )
    latest = max(eligible, key=lambda item: (item.available_at_utc, item.source_sequence))
    latest_exchange_time = latest.exchange_time_utc
    if latest_exchange_time is None:
        raise CaptureProfileError(
            ProfileState.INSUFFICIENT_EXECUTION_EVIDENCE,
            "latest causal btc_usdc index observation has no exchange event time",
        )
    if (
        latest_exchange_time > latest.available_at_utc
        or cutoff_utc - latest.available_at_utc > MAX_BOOK_AGE
        or cutoff_utc - latest_exchange_time > MAX_BOOK_AGE
    ):
        raise CaptureProfileError(
            ProfileState.INSUFFICIENT_EXECUTION_EVIDENCE,
            "latest causal btc_usdc index observation is stale or has invalid timestamp order",
        )
    return latest


def validate_retained_byte_usage(usage: RetainedByteUsage) -> int:
    """Enforce the finite opportunity envelope; callers must fail the profile on overflow."""
    total = 0
    for field_name, cap in _BYTE_CAPS.items():
        value = getattr(usage, field_name)
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise ValueError(f"{field_name} must be a nonnegative integer")
        if value > cap:
            raise CaptureProfileError(
                ProfileState.CAPTURE_PROFILE_CAP_EXCEEDED,
                f"{field_name} exceeds the frozen profile byte cap",
            )
        total += value
    if total > MAX_OPPORTUNITY_RETAINED_BYTES:
        raise CaptureProfileError(
            ProfileState.CAPTURE_PROFILE_CAP_EXCEEDED,
            "total retained bytes exceed the frozen opportunity envelope",
        )
    return total
