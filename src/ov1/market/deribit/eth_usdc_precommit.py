"""Offline, fail-closed precommit selection for ETH_USDC Options research.

This module does not acquire data, evaluate a strategy, or authorize trading.
It accepts already captured, provenance-bound inputs so a prospective v2
selection protocol can be tested without changing the production recorder.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation

from ov1.market.deribit.eth_usdc_options import (
    KNOWN_TEMPORAL_QUALITIES,
    TEMPORAL_QUALITY_EVENT_ORDERED,
    TEMPORAL_QUALITY_SINGLE_POINT,
    TEMPORAL_QUALITY_UNKNOWN,
    TEMPORAL_QUALITY_UNQUALIFIED,
    EthUsdcInstrument,
)
from ov1.market.deribit.public_capture import (
    build_eth_usdc_recorder_channels,
    select_eth_usdc_matching_expiry_future,
)

SELECT_LEAD_SECONDS = 75 * 60
SNAPSHOT_PRIMING_LEAD_SECONDS = 61 * 60
OUTCOME_HORIZON_SECONDS = 60 * 60
MIN_TTE_AT_T0_SECONDS = 61 * 60
MAX_EVENT_SKEW_MS = 100
MAX_LOCAL_PAIR_RECEIVE_SKEW_MS = 2_000
EXPECTED_CHANNEL_COUNT = 6
FORWARD_REFERENCE_BASIS = "EXACT_MATCHING_EXPIRY_FUTURE_TICKER_BBO_MIDPOINT"
RULE_VERSION = "ETH_USDC_PRECOMMITTED_FORWARD_PAIR_V2_OFFLINE"
_HASH_RE = re.compile(r"^[0-9a-f]{64}$")


class PrecommitSelectionError(ValueError):
    """Stable, fail-closed selection or observation diagnostic."""

    def __init__(self, reason_code: str, message: str) -> None:
        super().__init__(f"{reason_code}: {message}")
        self.reason_code = reason_code


def _require_utc(value: datetime, label: str) -> None:
    if type(value) is not datetime or value.tzinfo is None or value.utcoffset() != timedelta(0):
        raise ValueError(f"{label} must be timezone-aware UTC")


def _require_hash(value: str, label: str) -> None:
    if type(value) is not str or _HASH_RE.fullmatch(value) is None:
        raise ValueError(f"{label} must be a lowercase SHA-256 hex digest")


def _epoch_ms_to_utc(value: int) -> datetime:
    if type(value) is not int or value <= 0:
        raise ValueError("venue timestamp must be positive epoch milliseconds")
    return datetime.fromtimestamp(value / 1_000, tz=UTC)


def _positive_decimal(value: Decimal, label: str) -> Decimal:
    if type(value) is not Decimal or not value.is_finite() or value <= 0:
        raise ValueError(f"{label} must be a finite positive Decimal")
    return value


def _same_pair_units(call: EthUsdcInstrument, put: EthUsdcInstrument) -> bool:
    return (
        call.expiry_utc == put.expiry_utc
        and call.strike_usdc_per_eth == put.strike_usdc_per_eth
        and call.base_currency == put.base_currency
        and call.quote_currency == put.quote_currency
        and call.counter_currency == put.counter_currency
        and call.settlement_currency == put.settlement_currency
        and call.contract_size_eth_per_contract == put.contract_size_eth_per_contract
        and call.minimum_quantity_eth == put.minimum_quantity_eth
        and call.quantity_increment_eth == put.quantity_increment_eth
        and call.tick_size_usdc_per_eth == put.tick_size_usdc_per_eth
        and call.tick_steps == put.tick_steps
    )


@dataclass(frozen=True, slots=True)
class PrecommitSchedule:
    """One fixed UTC whole-hour T0 paired with its process-monotonic anchor."""

    t0_utc: datetime
    t0_monotonic_ns: int

    def __post_init__(self) -> None:
        _require_utc(self.t0_utc, "T0")
        if (
            self.t0_utc.minute != 0
            or self.t0_utc.second != 0
            or self.t0_utc.microsecond != 0
            or type(self.t0_monotonic_ns) is not int
            or self.t0_monotonic_ns < SELECT_LEAD_SECONDS * 1_000_000_000
        ):
            raise ValueError("T0 must be a UTC whole hour with a valid monotonic anchor")

    @property
    def t_select_utc(self) -> datetime:
        return self.t0_utc - timedelta(seconds=SELECT_LEAD_SECONDS)

    @property
    def t_select_monotonic_ns(self) -> int:
        return self.t0_monotonic_ns - SELECT_LEAD_SECONDS * 1_000_000_000

    @property
    def snapshot_deadline_utc(self) -> datetime:
        return self.t0_utc - timedelta(seconds=SNAPSHOT_PRIMING_LEAD_SECONDS)

    @property
    def snapshot_deadline_monotonic_ns(self) -> int:
        return self.t0_monotonic_ns - SNAPSHOT_PRIMING_LEAD_SECONDS * 1_000_000_000

    @property
    def outcome_cutoff_utc(self) -> datetime:
        return self.t0_utc + timedelta(seconds=OUTCOME_HORIZON_SECONDS)

    @property
    def outcome_cutoff_monotonic_ns(self) -> int:
        return self.t0_monotonic_ns + OUTCOME_HORIZON_SECONDS * 1_000_000_000


@dataclass(frozen=True, slots=True)
class FutureTickerEvidence:
    """Exact-expiry future BBO and provenance as observed before a cutoff.

    The midpoint is only a deterministic strike-selection reference. It is not
    a fill, an executable price, or proof of strict time qualification.
    """

    instrument_name: str
    best_bid: Decimal
    best_ask: Decimal
    venue_timestamp_ms: int
    received_monotonic_ns: int
    source_payload_sha256: str
    temporal_quality: str

    def __post_init__(self) -> None:
        if type(self.instrument_name) is not str or not self.instrument_name:
            raise ValueError("future ticker instrument identity is required")
        _positive_decimal(self.best_bid, "future best bid")
        _positive_decimal(self.best_ask, "future best ask")
        if self.best_ask < self.best_bid:
            raise ValueError("future ticker BBO is crossed")
        _epoch_ms_to_utc(self.venue_timestamp_ms)
        if type(self.received_monotonic_ns) is not int or self.received_monotonic_ns < 0:
            raise ValueError("future receive time must be process-monotonic nanoseconds")
        _require_hash(self.source_payload_sha256, "future payload hash")
        if (
            type(self.temporal_quality) is not str
            or self.temporal_quality not in KNOWN_TEMPORAL_QUALITIES
        ):
            raise ValueError("future temporal quality is missing or unknown")

    @property
    def reference_mid(self) -> Decimal:
        return (self.best_bid + self.best_ask) / Decimal(2)


@dataclass(frozen=True, slots=True)
class PrecommittedPair:
    rule_version: str
    call: EthUsdcInstrument
    put: EthUsdcInstrument
    matching_future_name: str
    selection_forward_basis: str
    selection_forward_mid: Decimal
    selection_forward_bid: Decimal
    selection_forward_ask: Decimal
    selection_log_moneyness: Decimal
    selection_asof_utc: datetime
    selection_asof_monotonic_ns: int
    selection_started_at_utc: datetime
    selection_started_at_monotonic_ns: int
    selection_scheduling_lateness_ns: int
    option_catalog_sha256: str
    option_catalog_available_monotonic_ns: int
    future_catalog_sha256: str
    future_catalog_available_monotonic_ns: int
    forward_payload_sha256: str
    forward_event_timestamp_ms: int
    forward_received_monotonic_ns: int
    forward_temporal_quality: str
    channels: tuple[str, ...]
    temporal_quality: str
    absolute_clock_bound: str
    actionability: str


@dataclass(frozen=True, slots=True)
class IndexMinutePoint:
    event_time_utc: datetime
    received_monotonic_ns: int
    value: Decimal
    source_payload_sha256: str
    temporal_quality: str = TEMPORAL_QUALITY_UNQUALIFIED

    def __post_init__(self) -> None:
        _require_utc(self.event_time_utc, "index event time")
        _positive_decimal(self.value, "index value")
        if type(self.received_monotonic_ns) is not int or self.received_monotonic_ns < 0:
            raise ValueError("index receive time must be process-monotonic nanoseconds")
        _require_hash(self.source_payload_sha256, "index payload hash")
        if (
            type(self.temporal_quality) is not str
            or self.temporal_quality not in KNOWN_TEMPORAL_QUALITIES
        ):
            raise ValueError("index temporal quality is missing or unknown")


@dataclass(frozen=True, slots=True)
class IndexPreRollEvidence:
    started_monotonic_ns: int
    minute_points: tuple[IndexMinutePoint, ...]

    def __post_init__(self) -> None:
        if (
            type(self.started_monotonic_ns) is not int
            or self.started_monotonic_ns < 0
            or type(self.minute_points) is not tuple
            or any(type(point) is not IndexMinutePoint for point in self.minute_points)
        ):
            raise ValueError("index pre-roll must contain typed points and a monotonic start")


@dataclass(frozen=True, slots=True)
class BookCheckpointEvidence:
    instrument_name: str
    connection_epoch_id: str
    subscription_sent_monotonic_ns: int
    snapshot_received_monotonic_ns: int
    latest_received_monotonic_ns: int
    snapshot_change_id: int
    latest_change_id: int
    sequence_contiguous: bool
    gap_since_t_select: bool
    venue_timestamp_ms: int
    best_bid: Decimal
    best_ask: Decimal
    temporal_quality: str
    source_payload_sha256: str

    def __post_init__(self) -> None:
        if (
            type(self.instrument_name) is not str
            or not self.instrument_name
            or type(self.connection_epoch_id) is not str
            or not self.connection_epoch_id
        ):
            raise ValueError("book checkpoint instrument and epoch identity are required")
        if (
            type(self.subscription_sent_monotonic_ns) is not int
            or type(self.snapshot_received_monotonic_ns) is not int
            or type(self.latest_received_monotonic_ns) is not int
            or self.subscription_sent_monotonic_ns < 0
            or self.snapshot_received_monotonic_ns < 0
            or self.latest_received_monotonic_ns < self.snapshot_received_monotonic_ns
            or self.subscription_sent_monotonic_ns > self.snapshot_received_monotonic_ns
            or type(self.snapshot_change_id) is not int
            or type(self.latest_change_id) is not int
            or self.snapshot_change_id <= 0
            or self.latest_change_id < self.snapshot_change_id
            or type(self.sequence_contiguous) is not bool
            or type(self.gap_since_t_select) is not bool
        ):
            raise ValueError("book checkpoint sequence or receive chronology is invalid")
        _epoch_ms_to_utc(self.venue_timestamp_ms)
        _positive_decimal(self.best_bid, "option best bid")
        _positive_decimal(self.best_ask, "option best ask")
        if self.best_ask <= self.best_bid:
            raise ValueError("option book must be two-sided and uncrossed")
        if (
            type(self.temporal_quality) is not str
            or self.temporal_quality not in KNOWN_TEMPORAL_QUALITIES
        ):
            raise ValueError("book temporal quality is missing or unknown")
        _require_hash(self.source_payload_sha256, "book payload hash")


@dataclass(frozen=True, slots=True)
class PrecommitT0Assessment:
    status: str
    reasons: tuple[str, ...]
    call_instrument_name: str
    put_instrument_name: str
    selection_log_moneyness: Decimal
    t0_log_moneyness: Decimal | None
    log_moneyness_change: Decimal | None
    research_diagnostic_usable: bool
    strict_research_admitted: bool
    trading_actionable: bool
    absolute_clock_bound: str
    actionability: str
    temporal_quality: str
    connection_epoch_id: str | None
    source_payload_sha256s: tuple[str, ...]
    raw_preservation_verified_by_component: bool = field(default=False, init=False)
    strategy_evaluations: int = field(default=0, init=False)
    paper_orders: int = field(default=0, init=False)
    exchange_orders: int = field(default=0, init=False)
    fills: int = field(default=0, init=False)


@dataclass(frozen=True, slots=True)
class PrecommitEndpointAssessment:
    status: str
    reasons: tuple[str, ...]
    cutoff_utc: datetime
    call_instrument_name: str
    put_instrument_name: str
    research_diagnostic_usable: bool
    strict_research_admitted: bool
    trading_actionable: bool
    temporal_quality: str
    absolute_clock_bound: str
    actionability: str
    source_payload_sha256s: tuple[str, ...]


def _select_expiry_pairs(
    option_rows: tuple[dict[str, object], ...] | list[dict[str, object]],
    *,
    t0_utc: datetime,
) -> dict[datetime, list[tuple[Decimal, EthUsdcInstrument, EthUsdcInstrument]]]:
    floor = t0_utc + timedelta(seconds=MIN_TTE_AT_T0_SECONDS)
    grouped: dict[tuple[datetime, Decimal], dict[str, EthUsdcInstrument]] = {}
    ambiguous: set[tuple[datetime, Decimal]] = set()
    for row in option_rows:
        if type(row) is not dict:
            continue
        try:
            instrument = EthUsdcInstrument.from_api(row)
        except (TypeError, ValueError, ArithmeticError):
            continue
        if (
            not instrument.is_active
            or instrument.expiry_utc < floor
            or instrument.expiry_utc.date().weekday() == 4
        ):
            continue
        key = (instrument.expiry_utc, instrument.strike_usdc_per_eth)
        if key in ambiguous:
            continue
        sides = grouped.setdefault(key, {})
        prior = sides.get(instrument.option_type)
        if prior is not None and prior != instrument:
            grouped.pop(key, None)
            ambiguous.add(key)
            continue
        sides[instrument.option_type] = instrument

    by_expiry: dict[datetime, list[tuple[Decimal, EthUsdcInstrument, EthUsdcInstrument]]] = {}
    for (expiry, strike), sides in grouped.items():
        call = sides.get("call")
        put = sides.get("put")
        if call is None or put is None or not _same_pair_units(call, put):
            continue
        by_expiry.setdefault(expiry, []).append((strike, call, put))
    return by_expiry


def select_precommit_future_target(
    option_rows: tuple[dict[str, object], ...] | list[dict[str, object]],
    future_rows: tuple[dict[str, object], ...] | list[dict[str, object]],
    schedule: PrecommitSchedule,
    *,
    option_catalog_complete: bool,
    future_catalog_complete: bool,
) -> tuple[datetime, dict[str, object]]:
    """Resolve the future ticker request needed by the frozen selector.

    This selects only the earliest expiry with at least one valid complete
    Call/Put pair. Strike selection remains exclusively in
    ``select_precommitted_pair`` after the exact future ticker is validated.
    """
    if type(schedule) is not PrecommitSchedule:
        raise TypeError("precommit future targeting requires a typed frozen schedule")
    if type(option_rows) not in (tuple, list) or type(future_rows) not in (tuple, list):
        raise TypeError("instrument catalogs must be finite tuple/list snapshots")
    if option_catalog_complete is not True or future_catalog_complete is not True:
        raise PrecommitSelectionError(
            "CATALOG_INCOMPLETE", "future targeting requires complete option and future catalogs"
        )
    pairs_by_expiry = _select_expiry_pairs(option_rows, t0_utc=schedule.t0_utc)
    if not pairs_by_expiry:
        raise PrecommitSelectionError(
            "NO_ELIGIBLE_PAIR", "no complete active pair meets expiry and unit rules"
        )
    expiry = min(pairs_by_expiry)
    future = select_eth_usdc_matching_expiry_future(future_rows, expiry_utc=expiry)
    if future is None:
        raise PrecommitSelectionError(
            "MATCHING_EXPIRY_FUTURE_MISSING",
            "earliest eligible expiry lacks an exact active future; no later-expiry fallback",
        )
    return expiry, future


def future_ticker_evidence_from_result(
    result: object,
    *,
    future_metadata: dict[str, object],
    expected_expiry_utc: datetime,
    received_monotonic_ns: int,
    source_payload_sha256: str,
) -> FutureTickerEvidence:
    """Map one raw RPC ticker result into provenance-bound forward evidence."""
    if type(future_metadata) is not dict or type(result) is not dict:
        raise PrecommitSelectionError(
            "FUTURE_TICKER_SCHEMA_INVALID", "future metadata and ticker result must be objects"
        )
    exact_future = select_eth_usdc_matching_expiry_future(
        [future_metadata], expiry_utc=expected_expiry_utc
    )
    if exact_future is None:
        raise PrecommitSelectionError(
            "FUTURE_METADATA_IDENTITY_INVALID",
            "ticker target metadata is not active for the exact selected expiry",
        )
    instrument_name = exact_future.get("instrument_name")
    if result.get("instrument_name") != instrument_name:
        raise PrecommitSelectionError(
            "FUTURE_TICKER_IDENTITY_MISMATCH", "ticker payload instrument differs from its exact request"
        )
    timestamp = result.get("timestamp")
    if type(timestamp) is not int:
        raise PrecommitSelectionError(
            "FUTURE_TICKER_TIMESTAMP_INVALID", "ticker venue timestamp must be integer milliseconds"
        )
    try:
        _epoch_ms_to_utc(timestamp)
        bid = _positive_decimal(result.get("best_bid_price"), "future ticker bid")
        ask = _positive_decimal(result.get("best_ask_price"), "future ticker ask")
    except (TypeError, ValueError, ArithmeticError) as exc:
        raise PrecommitSelectionError(
            "FUTURE_TICKER_BBO_INVALID", "future ticker BBO or timestamp is invalid"
        ) from exc
    if bid > ask:
        raise PrecommitSelectionError(
            "FUTURE_TICKER_BBO_CROSSED", "future ticker best bid exceeds best ask"
        )
    return FutureTickerEvidence(
        instrument_name=str(instrument_name),
        best_bid=bid,
        best_ask=ask,
        venue_timestamp_ms=timestamp,
        received_monotonic_ns=received_monotonic_ns,
        source_payload_sha256=source_payload_sha256,
        temporal_quality=TEMPORAL_QUALITY_UNQUALIFIED,
    )


def select_precommitted_pair(
    option_rows: tuple[dict[str, object], ...] | list[dict[str, object]],
    future_rows: tuple[dict[str, object], ...] | list[dict[str, object]],
    future_ticker: FutureTickerEvidence | None,
    schedule: PrecommitSchedule,
    *,
    option_catalog_sha256: str,
    future_catalog_sha256: str,
    option_catalog_complete: bool,
    future_catalog_complete: bool,
    option_catalog_available_monotonic_ns: int,
    future_catalog_available_monotonic_ns: int,
    selection_asof_monotonic_ns: int,
    selection_started_at_utc: datetime,
    selection_started_at_monotonic_ns: int,
) -> PrecommittedPair:
    """Freeze the earliest eligible exact Call/Put pair using future BBO midpoint.

    No index, premium, liquidity, outcome, or post-selection input is accepted
    by this interface. Missing source data aborts; it never falls through to a
    later expiry or replacement pair.
    """
    if type(schedule) is not PrecommitSchedule:
        raise TypeError("precommit selection requires a typed frozen schedule")
    if type(option_rows) not in (tuple, list) or type(future_rows) not in (tuple, list):
        raise TypeError("instrument catalogs must be finite tuple/list snapshots")
    if option_catalog_complete is not True or future_catalog_complete is not True:
        raise PrecommitSelectionError(
            "CATALOG_INCOMPLETE", "selection requires complete option and future catalogs"
        )
    if (
        type(option_catalog_available_monotonic_ns) is not int
        or type(future_catalog_available_monotonic_ns) is not int
        or option_catalog_available_monotonic_ns < 0
        or future_catalog_available_monotonic_ns < 0
        or option_catalog_available_monotonic_ns > schedule.t_select_monotonic_ns
        or future_catalog_available_monotonic_ns > schedule.t_select_monotonic_ns
    ):
        raise PrecommitSelectionError(
            "CATALOG_RECEIVED_AFTER_SELECTION",
            "option and future metadata must be available before the frozen cutoff",
        )
    if (
        type(selection_asof_monotonic_ns) is not int
        or selection_asof_monotonic_ns != schedule.t_select_monotonic_ns
    ):
        raise PrecommitSelectionError(
            "SELECTION_CUTOFF_MISMATCH", "selection must use frozen T_SELECT"
        )
    _require_utc(selection_started_at_utc, "selection processing start time")
    if (
        type(selection_started_at_monotonic_ns) is not int
        or selection_started_at_monotonic_ns < schedule.t_select_monotonic_ns
    ):
        raise PrecommitSelectionError(
            "SELECTION_STARTED_BEFORE_CUTOFF",
            "selection processing must start at or after the immutable T_SELECT cutoff",
        )
    if selection_started_at_monotonic_ns > schedule.snapshot_deadline_monotonic_ns:
        raise PrecommitSelectionError(
            "SELECTION_PRIMING_DEADLINE_MISSED",
            "selection processing started after the existing snapshot-priming deadline",
        )
    _require_hash(option_catalog_sha256, "option catalog hash")
    _require_hash(future_catalog_sha256, "future catalog hash")

    expiry, future_metadata = select_precommit_future_target(
        option_rows,
        future_rows,
        schedule,
        option_catalog_complete=option_catalog_complete,
        future_catalog_complete=future_catalog_complete,
    )
    pairs_by_expiry = _select_expiry_pairs(option_rows, t0_utc=schedule.t0_utc)
    if future_ticker is None:
        raise PrecommitSelectionError(
            "FORWARD_UNAVAILABLE_AT_SELECTION",
            "no exact-expiry future ticker was available by T_SELECT",
        )
    if type(future_ticker) is not FutureTickerEvidence:
        raise TypeError("future selection evidence must use FutureTickerEvidence")
    if future_ticker.instrument_name != future_metadata["instrument_name"]:
        raise PrecommitSelectionError(
            "FUTURE_IDENTITY_MISMATCH", "future evidence does not match selected expiry"
        )
    if future_ticker.received_monotonic_ns > schedule.t_select_monotonic_ns:
        raise PrecommitSelectionError(
            "FORWARD_RECEIVED_AFTER_SELECTION", "future evidence arrived after T_SELECT"
        )
    if _epoch_ms_to_utc(future_ticker.venue_timestamp_ms) > schedule.t_select_utc:
        raise PrecommitSelectionError(
            "FORWARD_EVENT_AFTER_SELECTION", "future event timestamp is after T_SELECT"
        )
    if future_ticker.temporal_quality in {TEMPORAL_QUALITY_UNKNOWN}:
        raise PrecommitSelectionError(
            "FORWARD_QUALITY_UNKNOWN", "future event quality cannot support selection"
        )
    if future_ticker.temporal_quality not in {
        TEMPORAL_QUALITY_SINGLE_POINT,
        TEMPORAL_QUALITY_EVENT_ORDERED,
        TEMPORAL_QUALITY_UNQUALIFIED,
    }:
        raise PrecommitSelectionError(
            "FORWARD_QUALITY_INVALID", "future event is not a recognized observation"
        )

    reference_mid = future_ticker.reference_mid
    eligible_pairs = pairs_by_expiry[expiry]
    try:
        strike, call, put = min(
            eligible_pairs,
            key=lambda item: (
                abs((item[0] / reference_mid).ln()),
                item[0],
                item[1].instrument_name,
                item[2].instrument_name,
            ),
        )
        selected_log_moneyness = (strike / reference_mid).ln()
    except (InvalidOperation, ArithmeticError, ValueError) as exc:
        raise PrecommitSelectionError(
            "MONEYNESS_CALCULATION_FAILED", "forward moneyness is undefined"
        ) from exc

    channels = build_eth_usdc_recorder_channels(
        call.instrument_name,
        put.instrument_name,
        str(future_metadata["instrument_name"]),
    )
    if len(channels) != EXPECTED_CHANNEL_COUNT:
        raise PrecommitSelectionError(
            "CHANNEL_BUDGET_MISMATCH", "selected pair must use exactly six existing channels"
        )
    return PrecommittedPair(
        rule_version=RULE_VERSION,
        call=call,
        put=put,
        matching_future_name=str(future_metadata["instrument_name"]),
        selection_forward_basis=FORWARD_REFERENCE_BASIS,
        selection_forward_mid=reference_mid,
        selection_forward_bid=future_ticker.best_bid,
        selection_forward_ask=future_ticker.best_ask,
        selection_log_moneyness=selected_log_moneyness,
        selection_asof_utc=schedule.t_select_utc,
        selection_asof_monotonic_ns=schedule.t_select_monotonic_ns,
        selection_started_at_utc=selection_started_at_utc,
        selection_started_at_monotonic_ns=selection_started_at_monotonic_ns,
        selection_scheduling_lateness_ns=(
            selection_started_at_monotonic_ns - schedule.t_select_monotonic_ns
        ),
        option_catalog_sha256=option_catalog_sha256,
        option_catalog_available_monotonic_ns=option_catalog_available_monotonic_ns,
        future_catalog_sha256=future_catalog_sha256,
        future_catalog_available_monotonic_ns=future_catalog_available_monotonic_ns,
        forward_payload_sha256=future_ticker.source_payload_sha256,
        forward_event_timestamp_ms=future_ticker.venue_timestamp_ms,
        forward_received_monotonic_ns=future_ticker.received_monotonic_ns,
        forward_temporal_quality=future_ticker.temporal_quality,
        channels=channels,
        temporal_quality=TEMPORAL_QUALITY_UNQUALIFIED,
        absolute_clock_bound="UNKNOWN",
        actionability="ACTIONABILITY_BLOCKED",
    )


def _validate_index_preroll(
    preroll: IndexPreRollEvidence,
    schedule: PrecommitSchedule,
) -> tuple[str, ...]:
    reasons: list[str] = []
    if type(preroll) is not IndexPreRollEvidence:
        return ("INDEX_PREROLL_MISSING",)
    if (
        type(preroll.started_monotonic_ns) is not int
        or preroll.started_monotonic_ns > schedule.snapshot_deadline_monotonic_ns
    ):
        reasons.append("INDEX_PREROLL_STARTED_LATE")
    expected_times = tuple(
        schedule.t0_utc - timedelta(minutes=offset) for offset in range(60, -1, -1)
    )
    points = preroll.minute_points
    if type(points) is not tuple or len(points) != 61:
        reasons.append("INDEX_PREROLL_REQUIRES_61_MINUTE_POINTS")
        return tuple(reasons)
    if tuple(point.event_time_utc for point in points) != expected_times:
        reasons.append("INDEX_PREROLL_MINUTES_NOT_CONTIGUOUS_OR_CAUSAL")
    if any(point.received_monotonic_ns > schedule.t0_monotonic_ns for point in points):
        reasons.append("INDEX_PREROLL_POINT_RECEIVED_AFTER_T0")
    if any(point.event_time_utc > schedule.t0_utc for point in points):
        reasons.append("INDEX_PREROLL_EVENT_AFTER_T0")
    if any(
        left.received_monotonic_ns >= right.received_monotonic_ns
        for left, right in zip(points, points[1:], strict=False)
    ):
        reasons.append("INDEX_PREROLL_RECEIVE_ORDER_INVALID")
    return tuple(reasons)


def evaluate_precommit_at_t0(
    schedule: PrecommitSchedule,
    selection: PrecommittedPair,
    *,
    call_book: BookCheckpointEvidence,
    put_book: BookCheckpointEvidence,
    index_preroll: IndexPreRollEvidence,
    t0_forward: FutureTickerEvidence | None,
) -> PrecommitT0Assessment:
    """Evaluate only the frozen pair at T0; report diagnostics and fail closed."""
    reasons: list[str] = []
    if selection.rule_version != RULE_VERSION:
        reasons.append("PRECOMMIT_RULE_IDENTITY_MISMATCH")
    if selection.selection_asof_monotonic_ns != schedule.t_select_monotonic_ns:
        reasons.append("SELECTION_CUTOFF_MISMATCH")
    if call_book.instrument_name != selection.call.instrument_name:
        reasons.append("CALL_IDENTITY_MISMATCH")
    if put_book.instrument_name != selection.put.instrument_name:
        reasons.append("PUT_IDENTITY_MISMATCH")
    if call_book.connection_epoch_id != put_book.connection_epoch_id:
        reasons.append("CALL_PUT_EPOCH_MISMATCH")
    if call_book.gap_since_t_select or put_book.gap_since_t_select:
        reasons.append("CONNECTION_GAP_SINCE_SELECTION")
    if not call_book.sequence_contiguous or not put_book.sequence_contiguous:
        reasons.append("BOOK_SEQUENCE_GAP")
    if (
        call_book.temporal_quality == TEMPORAL_QUALITY_UNKNOWN
        or put_book.temporal_quality == TEMPORAL_QUALITY_UNKNOWN
    ):
        reasons.append("BOOK_QUALITY_UNKNOWN")
    if type(index_preroll) is IndexPreRollEvidence and any(
        point.temporal_quality == TEMPORAL_QUALITY_UNKNOWN for point in index_preroll.minute_points
    ):
        reasons.append("INDEX_QUALITY_UNKNOWN")
    if (
        call_book.subscription_sent_monotonic_ns < schedule.t_select_monotonic_ns
        or put_book.subscription_sent_monotonic_ns < schedule.t_select_monotonic_ns
    ):
        reasons.append("BOOK_SUBSCRIPTION_BEFORE_PAIR_SELECTION")
    if (
        call_book.subscription_sent_monotonic_ns > schedule.snapshot_deadline_monotonic_ns
        or put_book.subscription_sent_monotonic_ns > schedule.snapshot_deadline_monotonic_ns
    ):
        reasons.append("BOOK_SUBSCRIPTION_AFTER_PRIMING_DEADLINE")
    if (
        call_book.snapshot_received_monotonic_ns > schedule.snapshot_deadline_monotonic_ns
        or put_book.snapshot_received_monotonic_ns > schedule.snapshot_deadline_monotonic_ns
    ):
        reasons.append("BOOK_SNAPSHOT_AFTER_PRIMING_DEADLINE")
    if (
        call_book.latest_received_monotonic_ns > schedule.t0_monotonic_ns
        or put_book.latest_received_monotonic_ns > schedule.t0_monotonic_ns
    ):
        reasons.append("BOOK_STATE_RECEIVED_AFTER_T0")
    if (
        _epoch_ms_to_utc(call_book.venue_timestamp_ms) > schedule.t0_utc
        or _epoch_ms_to_utc(put_book.venue_timestamp_ms) > schedule.t0_utc
    ):
        reasons.append("BOOK_EVENT_AFTER_T0")

    reasons.extend(_validate_index_preroll(index_preroll, schedule))
    if t0_forward is None:
        reasons.append("T0_FORWARD_MISSING")
    elif type(t0_forward) is not FutureTickerEvidence:
        raise TypeError("T0 future observation must use FutureTickerEvidence")
    elif t0_forward.instrument_name != selection.matching_future_name:
        reasons.append("T0_FUTURE_IDENTITY_MISMATCH")
    if t0_forward is not None and t0_forward.received_monotonic_ns > schedule.t0_monotonic_ns:
        reasons.append("T0_FORWARD_RECEIVED_AFTER_CUTOFF")
    if t0_forward is not None and _epoch_ms_to_utc(t0_forward.venue_timestamp_ms) > schedule.t0_utc:
        reasons.append("T0_FORWARD_EVENT_AFTER_CUTOFF")
    if t0_forward is not None and t0_forward.temporal_quality == TEMPORAL_QUALITY_UNKNOWN:
        reasons.append("T0_FORWARD_QUALITY_UNKNOWN")

    event_times = [
        call_book.venue_timestamp_ms,
        put_book.venue_timestamp_ms,
        int(schedule.t0_utc.timestamp() * 1_000),
    ]
    if t0_forward is not None:
        event_times.append(t0_forward.venue_timestamp_ms)
    # Use the latest available pre-roll event at or before T0 for the event-skew check.
    if type(index_preroll) is IndexPreRollEvidence and index_preroll.minute_points:
        event_times[2] = int(index_preroll.minute_points[-1].event_time_utc.timestamp() * 1_000)
    if max(event_times) - min(event_times) > MAX_EVENT_SKEW_MS:
        reasons.append("EVENT_SKEW_GT_100MS")
    local_times = [
        call_book.latest_received_monotonic_ns,
        put_book.latest_received_monotonic_ns,
    ]
    if t0_forward is not None:
        local_times.append(t0_forward.received_monotonic_ns)
    if type(index_preroll) is IndexPreRollEvidence and index_preroll.minute_points:
        local_times.append(index_preroll.minute_points[-1].received_monotonic_ns)
    if (max(local_times) - min(local_times)) > MAX_LOCAL_PAIR_RECEIVE_SKEW_MS * 1_000_000:
        reasons.append("LOCAL_RECEIVE_SKEW_GT_2000MS")

    # No hard UTC clock-error/drift bound exists in the current product state.
    reasons.extend(("CLOCK_DRIFT_BOUND_UNKNOWN", "EVENT_AGE_UNVERIFIED"))
    fatal_reasons = {
        "PRECOMMIT_RULE_IDENTITY_MISMATCH",
        "SELECTION_CUTOFF_MISMATCH",
        "CALL_IDENTITY_MISMATCH",
        "PUT_IDENTITY_MISMATCH",
        "CALL_PUT_EPOCH_MISMATCH",
        "CONNECTION_GAP_SINCE_SELECTION",
        "BOOK_SEQUENCE_GAP",
        "BOOK_SUBSCRIPTION_BEFORE_PAIR_SELECTION",
        "BOOK_SUBSCRIPTION_AFTER_PRIMING_DEADLINE",
        "BOOK_QUALITY_UNKNOWN",
        "INDEX_QUALITY_UNKNOWN",
        "BOOK_SNAPSHOT_AFTER_PRIMING_DEADLINE",
        "BOOK_STATE_RECEIVED_AFTER_T0",
        "BOOK_EVENT_AFTER_T0",
        "INDEX_PREROLL_MISSING",
        "INDEX_PREROLL_STARTED_LATE",
        "INDEX_PREROLL_REQUIRES_61_MINUTE_POINTS",
        "INDEX_PREROLL_MINUTES_NOT_CONTIGUOUS_OR_CAUSAL",
        "INDEX_PREROLL_POINT_RECEIVED_AFTER_T0",
        "INDEX_PREROLL_EVENT_AFTER_T0",
        "INDEX_PREROLL_RECEIVE_ORDER_INVALID",
        "T0_FUTURE_IDENTITY_MISMATCH",
        "T0_FORWARD_MISSING",
        "T0_FORWARD_RECEIVED_AFTER_CUTOFF",
        "T0_FORWARD_EVENT_AFTER_CUTOFF",
        "T0_FORWARD_QUALITY_UNKNOWN",
        "EVENT_SKEW_GT_100MS",
        "LOCAL_RECEIVE_SKEW_GT_2000MS",
    }
    has_data_failure = any(reason in fatal_reasons for reason in reasons)
    t0_moneyness: Decimal | None = None
    moneyness_change: Decimal | None = None
    if t0_forward is None:
        has_data_failure = True
    elif t0_forward.instrument_name == selection.matching_future_name:
        try:
            t0_moneyness = (selection.call.strike_usdc_per_eth / t0_forward.reference_mid).ln()
            moneyness_change = t0_moneyness - selection.selection_log_moneyness
        except (InvalidOperation, ArithmeticError, ValueError):
            reasons.append("T0_MONEYNESS_CALCULATION_FAILED")
            has_data_failure = True
    else:
        has_data_failure = True

    unique_reasons = tuple(dict.fromkeys(reasons))
    index_source_hashes = (
        tuple(point.source_payload_sha256 for point in index_preroll.minute_points)
        if type(index_preroll) is IndexPreRollEvidence
        else ()
    )
    t0_forward_hashes = (t0_forward.source_payload_sha256,) if t0_forward is not None else ()
    return PrecommitT0Assessment(
        status="ABSTAIN" if has_data_failure else "UNQUALIFIED_DIAGNOSTIC_ONLY",
        reasons=unique_reasons,
        call_instrument_name=selection.call.instrument_name,
        put_instrument_name=selection.put.instrument_name,
        selection_log_moneyness=selection.selection_log_moneyness,
        t0_log_moneyness=t0_moneyness,
        log_moneyness_change=moneyness_change,
        research_diagnostic_usable=not has_data_failure,
        strict_research_admitted=False,
        trading_actionable=False,
        absolute_clock_bound="UNKNOWN",
        actionability="ACTIONABILITY_BLOCKED",
        temporal_quality=TEMPORAL_QUALITY_UNQUALIFIED,
        connection_epoch_id=(
            call_book.connection_epoch_id
            if call_book.connection_epoch_id == put_book.connection_epoch_id
            else None
        ),
        source_payload_sha256s=(
            call_book.source_payload_sha256,
            put_book.source_payload_sha256,
            *index_source_hashes,
            *t0_forward_hashes,
        ),
    )


def fixed_horizon_cutoff(schedule: PrecommitSchedule) -> tuple[datetime, int]:
    """Return the only allowed outcome cutoff; no sliding or extension exists."""
    return schedule.outcome_cutoff_utc, schedule.outcome_cutoff_monotonic_ns


def evaluate_fixed_horizon_endpoint(
    schedule: PrecommitSchedule,
    selection: PrecommittedPair,
    *,
    t0_assessment: PrecommitT0Assessment,
    call_book: BookCheckpointEvidence,
    put_book: BookCheckpointEvidence,
) -> PrecommitEndpointAssessment:
    """Validate the exact T0+60 as-of book pair without extending the horizon."""
    cutoff_utc, cutoff_monotonic_ns = fixed_horizon_cutoff(schedule)
    cutoff_ms = int(cutoff_utc.timestamp() * 1_000)
    reasons: list[str] = []
    if not t0_assessment.research_diagnostic_usable or t0_assessment.connection_epoch_id is None:
        reasons.append("T0_BASELINE_NOT_DIAGNOSTIC_USABLE")
    if (
        t0_assessment.call_instrument_name != selection.call.instrument_name
        or t0_assessment.put_instrument_name != selection.put.instrument_name
    ):
        reasons.append("T0_BASELINE_PAIR_IDENTITY_MISMATCH")
    if call_book.instrument_name != selection.call.instrument_name:
        reasons.append("EXIT_CALL_IDENTITY_MISMATCH")
    if put_book.instrument_name != selection.put.instrument_name:
        reasons.append("EXIT_PUT_IDENTITY_MISMATCH")
    if (
        t0_assessment.connection_epoch_id is None
        or call_book.connection_epoch_id != t0_assessment.connection_epoch_id
        or put_book.connection_epoch_id != t0_assessment.connection_epoch_id
    ):
        reasons.append("EXIT_CONNECTION_EPOCH_MISMATCH")
    if call_book.gap_since_t_select or put_book.gap_since_t_select:
        reasons.append("EXIT_CONNECTION_GAP")
    if not call_book.sequence_contiguous or not put_book.sequence_contiguous:
        reasons.append("EXIT_SEQUENCE_GAP")
    if (
        call_book.snapshot_received_monotonic_ns > schedule.snapshot_deadline_monotonic_ns
        or put_book.snapshot_received_monotonic_ns > schedule.snapshot_deadline_monotonic_ns
    ):
        reasons.append("EXIT_BOOK_SNAPSHOT_PRIMING_INVALID")
    if (
        call_book.subscription_sent_monotonic_ns < schedule.t_select_monotonic_ns
        or put_book.subscription_sent_monotonic_ns < schedule.t_select_monotonic_ns
        or call_book.subscription_sent_monotonic_ns > schedule.snapshot_deadline_monotonic_ns
        or put_book.subscription_sent_monotonic_ns > schedule.snapshot_deadline_monotonic_ns
    ):
        reasons.append("EXIT_SUBSCRIPTION_WINDOW_INVALID")
    if (
        call_book.latest_received_monotonic_ns > cutoff_monotonic_ns
        or put_book.latest_received_monotonic_ns > cutoff_monotonic_ns
    ):
        reasons.append("EXIT_STATE_RECEIVED_AFTER_FIXED_CUTOFF")
    if call_book.venue_timestamp_ms > cutoff_ms or put_book.venue_timestamp_ms > cutoff_ms:
        reasons.append("EXIT_EVENT_AFTER_FIXED_CUTOFF")
    if (
        call_book.temporal_quality == TEMPORAL_QUALITY_UNKNOWN
        or put_book.temporal_quality == TEMPORAL_QUALITY_UNKNOWN
    ):
        reasons.append("EXIT_QUALITY_UNKNOWN")
    if abs(call_book.venue_timestamp_ms - put_book.venue_timestamp_ms) > MAX_EVENT_SKEW_MS:
        reasons.append("EXIT_EVENT_SKEW_GT_100MS")
    if (
        abs(call_book.latest_received_monotonic_ns - put_book.latest_received_monotonic_ns)
        > MAX_LOCAL_PAIR_RECEIVE_SKEW_MS * 1_000_000
    ):
        reasons.append("EXIT_LOCAL_RECEIVE_SKEW_GT_2000MS")
    reasons.extend(("CLOCK_DRIFT_BOUND_UNKNOWN", "EVENT_AGE_UNVERIFIED"))
    unique_reasons = tuple(dict.fromkeys(reasons))
    data_failure = any(
        reason not in {"CLOCK_DRIFT_BOUND_UNKNOWN", "EVENT_AGE_UNVERIFIED"}
        for reason in unique_reasons
    )
    return PrecommitEndpointAssessment(
        status="ABSTAIN" if data_failure else "UNQUALIFIED_DIAGNOSTIC_ONLY",
        reasons=unique_reasons,
        cutoff_utc=cutoff_utc,
        call_instrument_name=selection.call.instrument_name,
        put_instrument_name=selection.put.instrument_name,
        research_diagnostic_usable=not data_failure,
        strict_research_admitted=False,
        trading_actionable=False,
        temporal_quality=TEMPORAL_QUALITY_UNQUALIFIED,
        absolute_clock_bound="UNKNOWN",
        actionability="ACTIONABILITY_BLOCKED",
        source_payload_sha256s=(
            call_book.source_payload_sha256,
            put_book.source_payload_sha256,
        ),
    )
