"""Narrow offline profile and evidence checks for a prospective BTC-USDC P/Q pair.

This module plans a bounded public-data window and evaluates replay-bound
three-strike structure. It does not launch capture, admit a source, register a
trial, or authorize orders.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, time, timedelta
from decimal import Decimal, localcontext
from enum import StrEnum
from pathlib import Path
from typing import Literal

from ov1.execution.s2_capture_profile import (
    BOOK_DEPTH,
    MAX_CHANNELS,
    MAX_OPTION_INSTRUMENTS,
    MAX_TOTAL_INSTRUMENTS,
    FutureInstrumentMetadata,
    OptionInstrumentMetadata,
    ProfileBook,
    ProfileIndexObservation,
)
from ov1.market.data import (
    DERIVATIVE_PRODUCT_SCOPE,
    MANIFEST_SCHEMA_VERSION_V2,
    NORMALIZER_VERSION_V2,
    BookLevel,
    NormalizedCaptureEvent,
    NormalizedFutureBook,
    NormalizedIndexPrice,
    NormalizedInstrument,
    NormalizedMarketRecord,
    NormalizedOptionBook,
    is_allowlisted_future_id,
    is_allowlisted_option_id,
    is_allowlisted_public_channel,
)
from ov1.market.normalize import (
    AuthoritativeCausalView,
    VerifiedReplaySession,
    normalize_session,
)
from ov1.market.storage import CaptureSessionWriter
from ov1.quant.contracts import require_causal_view

PROSPECTIVE_PAIR_CAPTURE_PROFILE_ID = "OV1_FIRST_PROSPECTIVE_PQ_CAPTURE_V1"
PROSPECTIVE_PAIR_OPPORTUNITY_ID = "BTC_USDC_NEXT_DAY_08UTC_THREE_STRIKE_DIAGNOSTIC"
PHYSICAL_FRESHNESS_POLICY_VERSION = "ov1.prospective.physical_s0_freshness_policy.v1"
PHYSICAL_FRESHNESS_POLICY_MISSION = "OV1_OWNER_POLICY_FREEZE_AND_FIRST_PAIR_GATE_INTEGRATION_001"
PHYSICAL_FRESHNESS_POLICY_ATTACHMENT_SHA256 = (
    "6701d7ff7b4dfaa02c5a62b7039eacbda5d2a09afae17b052df6ed0adfb7dcc2"
)
PHYSICAL_FRESHNESS_APPROVAL_REFERENCE = (
    f"current owner instruction {PHYSICAL_FRESHNESS_POLICY_MISSION}; "
    f"attachment sha256 {PHYSICAL_FRESHNESS_POLICY_ATTACHMENT_SHA256}"
)
PHYSICAL_FRESHNESS_DELTA_SECONDS = Decimal("5.0")
PHYSICAL_FRESHNESS_SCOPE = "PHYSICAL_S0_ONLY"
PHYSICAL_FRESHNESS_EFFECTIVE_BOUNDARY = "PROSPECTIVE_ONLY_NO_RETROACTIVE_RECLASSIFICATION"
DECISION_CUTOFF_UTC = time(9, 0, 0, tzinfo=UTC)
DAILY_EXPIRY_TIME_UTC = time(8, 0, 0, tzinfo=UTC)
PAIR_HORIZON_SECONDS = 82_800
MAX_BOOK_AGE = timedelta(milliseconds=100)
PROSPECTIVE_PAIR_STRIKE_COUNT = 3
PROSPECTIVE_PAIR_OPTION_CAP = PROSPECTIVE_PAIR_STRIKE_COUNT * 2
PROSPECTIVE_PAIR_RAW_RECORD_CAP = 50_000
PROSPECTIVE_PAIR_RAW_BYTES_CAP = 256 * 1024 * 1024
PROSPECTIVE_PAIR_CHUNK_BYTES_CAP = 16 * 1024 * 1024
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_MONOTONIC_SECONDS = re.compile(r"^(?:0|[1-9][0-9]*)(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?$")
_ZERO = Decimal("0")


class ProspectivePairState(StrEnum):
    PROFILE_READY = "PROFILE_READY"
    INVALID_CUTOFF = "INVALID_CUTOFF"
    INVALID_DISCOVERY = "INVALID_DISCOVERY"
    INVALID_PRODUCT = "INVALID_PRODUCT"
    INSUFFICIENT_PAIRED_STRIKES = "INSUFFICIENT_PAIRED_STRIKES"
    PROFILE_CAP_EXCEEDED = "PROFILE_CAP_EXCEEDED"
    INSUFFICIENT_CUTOFF_EVIDENCE = "INSUFFICIENT_CUTOFF_EVIDENCE"
    INVALID_REPLAY_LINEAGE = "INVALID_REPLAY_LINEAGE"
    MISSING_POST_FSYNC_EVIDENCE = "MISSING_POST_FSYNC_EVIDENCE"
    INVALID_POST_FSYNC_EVIDENCE = "INVALID_POST_FSYNC_EVIDENCE"


class ProspectivePairError(ValueError):
    """A prospective profile or evidence check failed closed."""

    def __init__(self, state: ProspectivePairState, message: str) -> None:
        super().__init__(message)
        self.state = state


class OutcomeEvidenceState(StrEnum):
    OUTCOME_DIAGNOSTIC = "OUTCOME_DIAGNOSTIC"
    OUTCOME_FINALITY_UNKNOWN = "OUTCOME_FINALITY_UNKNOWN"
    OUTCOME_ADMITTED = "OUTCOME_ADMITTED"


@dataclass(frozen=True, slots=True)
class ProspectivePairCaptureProfile:
    profile_id: str
    opportunity_id: str
    decision_cutoff_utc: datetime
    target_expiry_utc: datetime
    option_metadata: tuple[OptionInstrumentMetadata, ...]
    candidate_strikes_usdc_per_btc: tuple[Decimal, ...]
    option_ids: tuple[str, ...]
    prearm_index_observation: ProfileIndexObservation
    future_metadata: FutureInstrumentMetadata
    channels: tuple[str, ...]
    profile_sha256: str
    launch_authorized: Literal[False] = False
    trial_registration_enabled: Literal[False] = False
    oos_access_enabled: Literal[False] = False
    order_authority_enabled: Literal[False] = False
    live_enabled: Literal[False] = False

    @property
    def instrument_ids(self) -> tuple[str, ...]:
        return tuple(sorted((*self.option_ids, self.future_metadata.instrument_id)))


@dataclass(frozen=True, slots=True)
class ThreeStrikeCandidate:
    profile_id: str
    decision_cutoff_utc: datetime
    target_expiry_utc: datetime
    selected_strikes_usdc_per_btc: tuple[Decimal, Decimal, Decimal]
    selected_options: tuple[OptionInstrumentMetadata, ...]
    option_books: tuple[ProfileBook, ...]
    future_metadata: FutureInstrumentMetadata
    future_book: ProfileBook
    index_observation: ProfileIndexObservation
    future_midpoint_usdc_per_btc: Decimal
    source_record_ids: tuple[str, ...]
    qualification_level: Literal["THREE_STRIKE_STRUCTURE_ONLY"] = "THREE_STRIKE_STRUCTURE_ONLY"
    q_distribution_adequacy: Literal["NOT_ASSESSED"] = "NOT_ASSESSED"
    executable_fill_claim: Literal[False] = False


@dataclass(frozen=True, slots=True)
class PostFsyncObservation:
    target_record_sequence: int
    target_raw_record_sha256: str
    post_fsync_observed_utc: datetime
    post_fsync_observed_monotonic_seconds: float
    received_monotonic_seconds: float | None
    utc_clock_scope: Literal["local_wall_clock_unqualified"]


@dataclass(frozen=True, slots=True)
class PhysicalFreshnessPolicy:
    delta_phys_seconds: Decimal
    owner_approval_reference: str | None
    test_scope: Literal["PRODUCTION_POLICY", "SYNTHETIC_TEST_ONLY"]
    policy_version: str = PHYSICAL_FRESHNESS_POLICY_VERSION
    scope: str = PHYSICAL_FRESHNESS_SCOPE
    effective_boundary: str = PHYSICAL_FRESHNESS_EFFECTIVE_BOUNDARY
    qualification_evidence_present: Literal[False] = False

    def __post_init__(self) -> None:
        if self.test_scope not in {"PRODUCTION_POLICY", "SYNTHETIC_TEST_ONLY"}:
            raise ValueError("freshness policy scope is unsupported")
        if (
            not isinstance(self.delta_phys_seconds, Decimal)
            or not self.delta_phys_seconds.is_finite()
            or self.delta_phys_seconds <= _ZERO
        ):
            raise ValueError("Delta_phys must be an explicit finite positive duration in seconds")
        if self.test_scope == "PRODUCTION_POLICY":
            if (
                not isinstance(self.owner_approval_reference, str)
                or self.owner_approval_reference != PHYSICAL_FRESHNESS_APPROVAL_REFERENCE
            ):
                raise ValueError(
                    "production Delta_phys requires the recorded owner-policy identity"
                )
            if (
                self.delta_phys_seconds != PHYSICAL_FRESHNESS_DELTA_SECONDS
                or self.policy_version != PHYSICAL_FRESHNESS_POLICY_VERSION
                or self.scope != PHYSICAL_FRESHNESS_SCOPE
                or self.effective_boundary != PHYSICAL_FRESHNESS_EFFECTIVE_BOUNDARY
                or self.qualification_evidence_present is not False
            ):
                raise ValueError("production Delta_phys must match the frozen prospective policy")
        elif self.owner_approval_reference is not None:
            raise ValueError("synthetic test freshness values cannot carry owner approval")

    @property
    def policy_sha256(self) -> str:
        return hashlib.sha256(
            _canonical_json_bytes(_physical_freshness_policy_payload(self))
        ).hexdigest()


@dataclass(frozen=True, slots=True)
class UtcTimeInterval:
    """A mathematical UTC interval; carrying one does not attest its provenance."""

    lower_utc: datetime
    upper_utc: datetime
    clock_basis_identity: str


@dataclass(frozen=True, slots=True)
class CausalTimingIntervals:
    """Caller-supplied bounds for deterministic interval arithmetic only."""

    event: UtcTimeInterval | None
    first_receipt: UtcTimeInterval | None
    strategy_availability: UtcTimeInterval | None
    durable_completion: UtcTimeInterval | None
    decision_cutoff: UtcTimeInterval | None
    source_record_id: str | None
    source_record_sha256: str | None
    session_manifest_sha256: str | None
    heartbeat_complete: bool | None


@dataclass(frozen=True, slots=True)
class CausalTimingAssessment:
    interval_arithmetic_state: Literal["NOT_EVALUATED", "BLOCKED", "INTERVAL_CONSTRAINTS_SATISFIED"]
    qualification_state: Literal["UNKNOWN_UNVERIFIED_PROVENANCE"] = "UNKNOWN_UNVERIFIED_PROVENANCE"
    blockers: tuple[str, ...] = ()


def _canonical_json_bytes(value: object) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode(
        "utf-8"
    )


def _physical_freshness_policy_payload(policy: PhysicalFreshnessPolicy) -> dict[str, object]:
    approval: dict[str, object] | None = None
    if policy.test_scope == "PRODUCTION_POLICY":
        approval = {
            "source": "explicit current owner instruction",
            "mission_id": PHYSICAL_FRESHNESS_POLICY_MISSION,
            "attachment_sha256": PHYSICAL_FRESHNESS_POLICY_ATTACHMENT_SHA256,
            "approval_time_utc": None,
            "cryptographic_owner_identity_claim": False,
        }
    return {
        "policy_version": policy.policy_version,
        "parameter_name": "Delta_phys_seconds",
        "value": str(policy.delta_phys_seconds),
        "unit": "seconds",
        "scope": policy.scope,
        "owner_approval_provenance": approval,
        "effective_boundary": policy.effective_boundary,
        "related_contract_identity": PROSPECTIVE_PAIR_CAPTURE_PROFILE_ID,
        "qualification_evidence_present": policy.qualification_evidence_present,
    }


PHYSICAL_S0_FRESHNESS_POLICY = PhysicalFreshnessPolicy(
    delta_phys_seconds=PHYSICAL_FRESHNESS_DELTA_SECONDS,
    owner_approval_reference=PHYSICAL_FRESHNESS_APPROVAL_REFERENCE,
    test_scope="PRODUCTION_POLICY",
)


def assess_s0_freshness_intervals(
    event_time: UtcTimeInterval | None,
    decision_cutoff: UtcTimeInterval | None,
    *,
    policy: PhysicalFreshnessPolicy | None,
) -> str:
    """Evaluate only the interval arithmetic; this does not qualify provenance."""

    if policy is None:
        return "BLOCKED_DELTA_PHYS_NOT_APPROVED"
    if event_time is None:
        return "BLOCKED_EVENT_TIME_INTERVAL_UNAVAILABLE"
    if decision_cutoff is None:
        return "BLOCKED_CUTOFF_INTERVAL_UNAVAILABLE"
    try:
        _validate_utc_interval(event_time, "event time")
        _validate_utc_interval(decision_cutoff, "decision cutoff")
    except ValueError:
        return "BLOCKED_INVALID_UTC_INTERVAL"
    if event_time.clock_basis_identity != decision_cutoff.clock_basis_identity:
        return "BLOCKED_CLOCK_BASIS_MISMATCH"
    if event_time.upper_utc > decision_cutoff.lower_utc:
        return "BLOCKED_EVENT_AFTER_CUTOFF"
    conservative_age = _timedelta_seconds_decimal(decision_cutoff.upper_utc - event_time.lower_utc)
    if conservative_age > policy.delta_phys_seconds:
        return "BLOCKED_S0_STALE"
    return "INTERVAL_MATH_SATISFIED_NOT_QUALIFICATION"


def assess_record_bound_s0_freshness_intervals(
    evidence: CausalTimingIntervals,
    *,
    source_record_id: str,
    source_record_sha256: str,
    session_manifest_sha256: str | None,
    profile_decision_cutoff_utc: datetime,
    policy: PhysicalFreshnessPolicy | None,
) -> str:
    """Check D3 arithmetic only after binding intervals to the selected replay S0."""

    if (
        evidence.source_record_id != source_record_id
        or evidence.source_record_sha256 != source_record_sha256
        or _SHA256.fullmatch(evidence.source_record_sha256 or "") is None
        or session_manifest_sha256 is None
        or evidence.session_manifest_sha256 != session_manifest_sha256
        or _SHA256.fullmatch(evidence.session_manifest_sha256 or "") is None
    ):
        return "BLOCKED_SOURCE_RECORD_BINDING"
    cutoff = evidence.decision_cutoff
    if cutoff is None:
        return "BLOCKED_CUTOFF_INTERVAL_UNAVAILABLE"
    try:
        _validate_utc_interval(cutoff, "decision cutoff")
        _require_utc(profile_decision_cutoff_utc, "profile decision cutoff")
    except ValueError:
        return "BLOCKED_INVALID_CUTOFF_INTERVAL"
    if not cutoff.lower_utc <= profile_decision_cutoff_utc <= cutoff.upper_utc:
        return "BLOCKED_PROFILE_CUTOFF_MISMATCH"
    return assess_s0_freshness_intervals(evidence.event, cutoff, policy=policy)


def _timedelta_seconds_decimal(value: timedelta) -> Decimal:
    whole_seconds = value.days * 86_400 + value.seconds
    fractional_seconds = Decimal(value.microseconds) / Decimal(1_000_000)
    return Decimal(whole_seconds) + fractional_seconds


def assess_causal_timing_intervals(
    evidence: CausalTimingIntervals,
    *,
    expected_source_record_id: str,
    expected_source_record_sha256: str,
    expected_session_manifest_sha256: str | None,
) -> CausalTimingAssessment:
    """Check UTC interval arithmetic without treating caller data as attestation."""

    named_intervals = (
        ("E", evidence.event),
        ("R", evidence.first_receipt),
        ("A", evidence.strategy_availability),
        ("D", evidence.durable_completion),
        ("C", evidence.decision_cutoff),
    )
    blockers: list[str] = []
    if evidence.source_record_id != expected_source_record_id:
        blockers.append("selected source record identity is missing or mismatched")
    if (
        evidence.source_record_sha256 != expected_source_record_sha256
        or _SHA256.fullmatch(evidence.source_record_sha256 or "") is None
    ):
        blockers.append("selected raw record hash is missing or mismatched")
    if (
        expected_session_manifest_sha256 is None
        or evidence.session_manifest_sha256 != expected_session_manifest_sha256
        or _SHA256.fullmatch(evidence.session_manifest_sha256 or "") is None
    ):
        blockers.append("capture session manifest identity is missing or mismatched")
    if evidence.heartbeat_complete is not True:
        blockers.append("source heartbeat completeness is missing or false")
    intervals: dict[str, UtcTimeInterval] = {}
    for name, interval in named_intervals:
        if interval is None:
            blockers.append(f"{name} UTC interval is unavailable")
            continue
        try:
            _validate_utc_interval(interval, name)
        except ValueError:
            blockers.append(f"{name} UTC interval is malformed")
            continue
        intervals[name] = interval
    if len(intervals) == len(named_intervals):
        bases = {item.clock_basis_identity for item in intervals.values()}
        if len(bases) != 1:
            blockers.append("timing intervals do not share one declared UTC clock basis")
        event = intervals["E"]
        receipt = intervals["R"]
        available = intervals["A"]
        durable = intervals["D"]
        cutoff = intervals["C"]
        if event.upper_utc > receipt.lower_utc:
            blockers.append("E and R intervals do not establish event-before-receipt order")
        if receipt.upper_utc > available.lower_utc:
            blockers.append("R and A intervals do not establish receipt-before-availability order")
        if receipt.upper_utc > durable.lower_utc:
            blockers.append("R and D intervals do not establish receipt-before-durability order")
        if available.upper_utc > cutoff.lower_utc:
            blockers.append("A_upper is later than C_lower")
        if durable.upper_utc > cutoff.lower_utc:
            blockers.append("D_upper is later than C_lower")
    if blockers:
        return CausalTimingAssessment("BLOCKED", blockers=tuple(blockers))
    return CausalTimingAssessment("INTERVAL_CONSTRAINTS_SATISFIED")


def _validate_utc_interval(interval: UtcTimeInterval, name: str) -> None:
    if type(interval) is not UtcTimeInterval:
        raise ValueError(f"{name} must use the exact UTC interval type")
    _require_utc(interval.lower_utc, f"{name} lower bound")
    _require_utc(interval.upper_utc, f"{name} upper bound")
    if interval.upper_utc < interval.lower_utc:
        raise ValueError(f"{name} interval is reversed")
    if (
        not isinstance(interval.clock_basis_identity, str)
        or not interval.clock_basis_identity.strip()
    ):
        raise ValueError(f"{name} interval requires a declared clock basis")


@dataclass(frozen=True, slots=True)
class OutcomeEvidenceClassification:
    state: OutcomeEvidenceState
    outcome_identity: str | None
    limitations: tuple[str, ...]
    source_evidence_version: str | None = None
    source_evidence_identities: tuple[str, ...] = ()
    product_family: str | None = None
    index_name: str | None = None
    expiry_utc: datetime | None = None
    event_date: str | None = None
    outcome_value: Decimal | None = None
    price_unit: str | None = None
    endpoint: str | None = None
    request_identity: str | None = None
    request_identity_sha256: str | None = None
    response_sha256: str | None = None
    receipt_sha256: str | None = None
    retrieval_completed_utc: datetime | None = None
    availability_time_utc: datetime | None = None
    durable_evidence_identity: str | None = None
    durable_evidence_available_utc: datetime | None = None
    event_status: str | None = None
    revision_state: Literal["UNKNOWN_NOT_ASSERTED"] = "UNKNOWN_NOT_ASSERTED"
    evidence_completeness: Literal[
        "NO_CANONICAL_VERSIONED_EVIDENCE", "VERSIONED_IDENTITIES_RETAINED_FINALITY_UNKNOWN"
    ] = "NO_CANONICAL_VERSIONED_EVIDENCE"


@dataclass(frozen=True, slots=True)
class OfflinePairReadiness:
    integration_classification: Literal["FIRST_PAIR_OFFLINE_INTEGRATION_PARTIAL"]
    candidate: ThreeStrikeCandidate
    replay_durability_observation_count: int
    physical_reference_state: str
    physical_reference_record_id: str | None
    outcome: OutcomeEvidenceClassification
    offline_implementation_readiness: Literal["OFFLINE_IMPLEMENTATION_READY"] = (
        "OFFLINE_IMPLEMENTATION_READY"
    )
    diagnostic_capture_ready: Literal[False] = False
    scientific_capture_ready: Literal[False] = False
    structure_state: Literal["STRUCTURE_PRESENT"] = "STRUCTURE_PRESENT"
    causality_qualification_state: Literal["UNKNOWN_UNVERIFIED_PROVENANCE"] = (
        "UNKNOWN_UNVERIFIED_PROVENANCE"
    )
    freshness_qualification_state: str = "UNKNOWN"
    freshness_policy_version: str | None = None
    freshness_policy_sha256: str | None = None
    outcome_qualification_state: str = "UNKNOWN"
    pair_admission_state: Literal["NOT_QUALIFIED"] = "NOT_QUALIFIED"
    executable_ev_validated: Literal[False] = False
    timing_bounds_state: Literal["UNKNOWN_UNQUALIFIED_HOST_CLOCK"] = (
        "UNKNOWN_UNQUALIFIED_HOST_CLOCK"
    )
    timing_interval_arithmetic_state: Literal[
        "NOT_EVALUATED", "BLOCKED", "INTERVAL_CONSTRAINTS_SATISFIED"
    ] = "NOT_EVALUATED"
    freshness_interval_arithmetic_state: str = "NOT_EVALUATED"
    source_admission: Literal["NOT_ADMITTED"] = "NOT_ADMITTED"
    pstar_adequacy: Literal["NOT_ASSESSED"] = "NOT_ASSESSED"
    q_distribution_adequacy: Literal["NOT_ASSESSED"] = "NOT_ASSESSED"
    scientific_pair_admitted: Literal[False] = False
    diagnostic_capture_blockers: tuple[str, ...] = ()
    scientific_capture_blockers: tuple[str, ...] = ()
    blockers: tuple[str, ...] = ()


def next_day_daily_expiry_utc(decision_cutoff_utc: datetime) -> datetime:
    _require_utc(decision_cutoff_utc, "decision cutoff")
    if decision_cutoff_utc.timetz() != DECISION_CUTOFF_UTC:
        raise ProspectivePairError(
            ProspectivePairState.INVALID_CUTOFF,
            "prospective decision cutoff must be exactly 09:00:00 UTC",
        )
    return datetime.combine(
        decision_cutoff_utc.date() + timedelta(days=1), DAILY_EXPIRY_TIME_UTC, tzinfo=UTC
    )


def build_prospective_pair_capture_profile(
    *,
    decision_cutoff_utc: datetime,
    prearm_index_observation: ProfileIndexObservation,
    option_metadata: tuple[OptionInstrumentMetadata, ...],
    future_metadata: tuple[FutureInstrumentMetadata, ...],
) -> ProspectivePairCaptureProfile:
    """Build a deterministic prearm plan from exact next-day instrument metadata."""

    expiry = next_day_daily_expiry_utc(decision_cutoff_utc)
    if type(option_metadata) is not tuple or type(future_metadata) is not tuple:
        raise TypeError("instrument discovery inputs must be immutable tuples")
    _validate_prearm_index(prearm_index_observation, decision_cutoff_utc)
    index_spot = prearm_index_observation.price_usdc_per_btc
    if not index_spot.is_finite() or index_spot <= _ZERO:
        raise ProspectivePairError(
            ProspectivePairState.INVALID_DISCOVERY,
            "a positive causal btc_usdc index reference is required to bound prearm strikes",
        )

    active_options: list[OptionInstrumentMetadata] = []
    seen_option_ids: set[str] = set()
    for item in option_metadata:
        if item.expiration_utc != expiry or item.is_active is not True:
            continue
        _validate_option_metadata(item, decision_cutoff_utc)
        if item.instrument_id in seen_option_ids:
            raise ProspectivePairError(
                ProspectivePairState.INVALID_DISCOVERY,
                "duplicate option instrument metadata is present",
            )
        seen_option_ids.add(item.instrument_id)
        active_options.append(item)

    eligible_futures = tuple(
        item for item in future_metadata if item.expiration_utc == expiry and item.is_active is True
    )
    if len(eligible_futures) != 1:
        raise ProspectivePairError(
            ProspectivePairState.INVALID_DISCOVERY,
            "exactly one active BTC_USDC dated future must match the next-day expiry",
        )
    future = eligible_futures[0]
    _validate_future_metadata(future, decision_cutoff_utc, expiry)

    metadata_sessions = {item.source_session_id for item in active_options}
    metadata_sessions.add(future.source_session_id)
    metadata_sessions.add(prearm_index_observation.source_session_id)
    if len(metadata_sessions) != 1:
        raise ProspectivePairError(
            ProspectivePairState.INVALID_DISCOVERY,
            "option and future discovery must share one verified session identity",
        )

    pairs = _paired_options(tuple(active_options))
    if len(pairs) < 3:
        raise ProspectivePairError(
            ProspectivePairState.INSUFFICIENT_PAIRED_STRIKES,
            "at least three distinct active call/put strikes are required",
        )
    with localcontext() as context:
        context.prec = 50
        atm_pair = min(
            pairs,
            key=lambda pair: (
                abs((pair[0] / index_spot).ln()),
                pair[0],
            ),
        )
    below_pairs = tuple(pair for pair in pairs if pair[0] < atm_pair[0])
    above_pairs = tuple(pair for pair in pairs if pair[0] > atm_pair[0])
    if not below_pairs or not above_pairs:
        raise ProspectivePairError(
            ProspectivePairState.INSUFFICIENT_PAIRED_STRIKES,
            "the frozen three-strike profile requires one paired strike below and above ATM",
        )
    prearmed_pairs = (
        max(below_pairs, key=lambda pair: pair[0]),
        atm_pair,
        min(above_pairs, key=lambda pair: pair[0]),
    )
    selected_options = tuple(
        sorted(
            (item for _, call, put in prearmed_pairs for item in (call, put)),
            key=lambda item: (item.strike_usdc_per_btc, item.option_type),
        )
    )
    option_ids = tuple(sorted(item.instrument_id for item in selected_options))
    if (
        len(option_ids) != PROSPECTIVE_PAIR_OPTION_CAP
        or len(option_ids) > MAX_OPTION_INSTRUMENTS
        or len(option_ids) + 1 > MAX_TOTAL_INSTRUMENTS
    ):
        raise ProspectivePairError(
            ProspectivePairState.PROFILE_CAP_EXCEEDED,
            "bounded prearm must contain exactly six options and one matching future",
        )
    channels = _prospective_channels(option_ids, future.instrument_id)
    if len(channels) > MAX_CHANNELS:
        raise ProspectivePairError(
            ProspectivePairState.PROFILE_CAP_EXCEEDED,
            "bounded prearm exceeds the public channel limit",
        )
    profile_hash = _profile_hash(
        decision_cutoff_utc=decision_cutoff_utc,
        expiry=expiry,
        options=selected_options,
        prearm_index=prearm_index_observation,
        future=future,
        channels=channels,
    )
    return ProspectivePairCaptureProfile(
        profile_id=PROSPECTIVE_PAIR_CAPTURE_PROFILE_ID,
        opportunity_id=PROSPECTIVE_PAIR_OPPORTUNITY_ID,
        decision_cutoff_utc=decision_cutoff_utc,
        target_expiry_utc=expiry,
        option_metadata=selected_options,
        candidate_strikes_usdc_per_btc=tuple(pair[0] for pair in prearmed_pairs),
        option_ids=option_ids,
        prearm_index_observation=prearm_index_observation,
        future_metadata=future,
        channels=channels,
        profile_sha256=profile_hash,
    )


def create_prospective_pair_writer(
    output_root: Path,
    *,
    session_id: str,
    capture_software_commit: str,
    profile: ProspectivePairCaptureProfile,
    utc_clock: Callable[[], datetime] | None = None,
    monotonic_clock: Callable[[], float] | None = None,
) -> CaptureSessionWriter:
    """Create a bounded derivative writer configured for this profile."""

    _validate_profile(profile)
    writer = CaptureSessionWriter(
        output_root,
        session_id=session_id,
        capture_config_hash=profile.profile_sha256,
        capture_software_commit=capture_software_commit,
        source_methods=(
            "public/subscribe",
            "public/test",
        ),
        source_channels=profile.channels,
        max_chunk_bytes=PROSPECTIVE_PAIR_CHUNK_BYTES_CAP,
        max_records=PROSPECTIVE_PAIR_RAW_RECORD_CAP,
        max_session_bytes=PROSPECTIVE_PAIR_RAW_BYTES_CAP,
        product_scope=DERIVATIVE_PRODUCT_SCOPE,
        manifest_schema_version=MANIFEST_SCHEMA_VERSION_V2,
        normalizer_version=NORMALIZER_VERSION_V2,
        terminal_record_reserve=100,
        terminal_byte_reserve=8 * 1024 * 1024,
        manifest_cap_bytes=4 * 1024 * 1024,
        record_post_fsync_observations=True,
        utc_clock=utc_clock,
        monotonic_clock=monotonic_clock,
    )
    writer.set_instrument_ids(profile.instrument_ids)
    return writer


def select_three_strike_candidate(
    profile: ProspectivePairCaptureProfile,
    *,
    future_book: ProfileBook,
    option_books_by_id: dict[str, ProfileBook],
    index_observations: tuple[ProfileIndexObservation, ...],
) -> ThreeStrikeCandidate:
    """Select ATM and adjacent paired strikes using the matched future midpoint."""

    _validate_profile(profile)
    cutoff = profile.decision_cutoff_utc
    expiry = profile.target_expiry_utc
    future = profile.future_metadata
    _validate_book(
        future_book,
        expected_id=future.instrument_id,
        expected_expiry=expiry,
        cutoff=cutoff,
        expected_session=future_book.source_session_id,
    )
    if not future_book.bids or not future_book.asks:
        raise ProspectivePairError(
            ProspectivePairState.INSUFFICIENT_CUTOFF_EVIDENCE,
            "matching future requires a two-sided cutoff book",
        )
    future_mid = (future_book.bids[0].price + future_book.asks[0].price) / Decimal("2")
    if not future_mid.is_finite() or future_mid <= _ZERO:
        raise ProspectivePairError(
            ProspectivePairState.INSUFFICIENT_CUTOFF_EVIDENCE,
            "matching future midpoint is not positive and finite",
        )
    index_observation = _latest_index_observation(
        index_observations,
        cutoff=cutoff,
        expected_session=future_book.source_session_id,
    )
    pairs = _paired_options(profile.option_metadata)
    with localcontext() as context:
        context.prec = 50
        atm = min(pairs, key=lambda pair: (abs((pair[0] / future_mid).ln()), pair[0]))
    below = tuple(pair for pair in pairs if pair[0] < atm[0])
    above = tuple(pair for pair in pairs if pair[0] > atm[0])
    if not below or not above:
        raise ProspectivePairError(
            ProspectivePairState.INSUFFICIENT_PAIRED_STRIKES,
            "prearmed set does not bracket the future-selected ATM strike",
        )
    selected_pairs = (
        max(below, key=lambda pair: pair[0]),
        atm,
        min(above, key=lambda pair: pair[0]),
    )
    selected_strikes = tuple(pair[0] for pair in selected_pairs)
    if len(set(selected_strikes)) != 3:
        raise ProspectivePairError(
            ProspectivePairState.INSUFFICIENT_PAIRED_STRIKES,
            "selected local Q slice does not contain three distinct strikes",
        )

    selected_options = tuple(item for _, call, put in selected_pairs for item in (call, put))
    selected_books: list[ProfileBook] = []
    for option in selected_options:
        book = option_books_by_id.get(option.instrument_id)
        if book is None:
            raise ProspectivePairError(
                ProspectivePairState.INSUFFICIENT_CUTOFF_EVIDENCE,
                f"cutoff option book is missing for {option.instrument_id}",
            )
        _validate_book(
            book,
            expected_id=option.instrument_id,
            expected_expiry=expiry,
            cutoff=cutoff,
            expected_session=future_book.source_session_id,
        )
        required_depth = option.min_trade_amount_btc
        if _side_depth(book.asks) < required_depth or _side_depth(book.bids) < required_depth:
            raise ProspectivePairError(
                ProspectivePairState.INSUFFICIENT_CUTOFF_EVIDENCE,
                "displayed two-sided book depth is below the metadata minimum for "
                f"{option.instrument_id}",
            )
        selected_books.append(book)

    all_cutoff_books = (future_book, *selected_books)
    exchange_times = tuple(book.exchange_time_utc for book in all_cutoff_books)
    availability_times = tuple(book.available_at_utc for book in all_cutoff_books)
    if (
        max(exchange_times) - min(exchange_times) > MAX_BOOK_AGE
        or max(availability_times) - min(availability_times) > MAX_BOOK_AGE
    ):
        raise ProspectivePairError(
            ProspectivePairState.INSUFFICIENT_CUTOFF_EVIDENCE,
            "cross-leg temporal spread exceeds the configured 100 ms coherence limit",
        )
    source_ids = tuple(
        item
        for item in (
            *(option.source_record_id for _, call, put in selected_pairs for option in (call, put)),
            *(book.source_record_id for book in all_cutoff_books),
            index_observation.source_record_id,
            future.source_record_id,
        )
    )
    if len(set(source_ids)) != len(source_ids):
        raise ProspectivePairError(
            ProspectivePairState.INVALID_DISCOVERY,
            "candidate evidence identities must remain independent and unique",
        )
    return ThreeStrikeCandidate(
        profile_id=profile.profile_id,
        decision_cutoff_utc=cutoff,
        target_expiry_utc=expiry,
        selected_strikes_usdc_per_btc=selected_strikes,  # type: ignore[arg-type]
        selected_options=selected_options,
        option_books=tuple(selected_books),
        future_metadata=future,
        future_book=future_book,
        index_observation=index_observation,
        future_midpoint_usdc_per_btc=future_mid,
        source_record_ids=source_ids,
    )


def verify_replay_lineage_and_durability(
    replay: VerifiedReplaySession,
    view: AuthoritativeCausalView,
    *,
    source_record_ids: tuple[str, ...],
    cutoff_utc: datetime,
) -> tuple[PostFsyncObservation, ...]:
    """Bind every selected source to the causal replay and verify post-fsync receipts."""

    _require_utc(cutoff_utc, "cutoff")
    _, records = require_causal_view(replay, view)
    by_id = {record.record_id: record for record in records}
    selected: dict[int, NormalizedMarketRecord] = {}
    for record_id in source_record_ids:
        record = by_id.get(record_id)
        if record is None or record.payload.record_type == "capture_event":
            raise ProspectivePairError(
                ProspectivePairState.INVALID_REPLAY_LINEAGE,
                "selected source record is absent from the verified causal replay prefix",
            )
        selected[record.raw_record_sequence] = record

    observed: dict[int, PostFsyncObservation] = {}
    by_sequence = {record.raw_record_sequence: record for record in records}
    for record in records:
        if not isinstance(record.payload, NormalizedCaptureEvent):
            continue
        if record.payload.lifecycle_kind != "MARKET_RECORD_POST_FSYNC_OBSERVATION":
            continue
        try:
            details = json.loads(record.payload.details_json)
            if not isinstance(details, dict):
                raise ValueError("details are not an object")
            target_sequence = details.get("target_record_sequence")
            if type(target_sequence) is not int or target_sequence < 1:
                raise ValueError("receipt target sequence is missing or malformed")
            if target_sequence not in selected:
                continue
            target_hash = details.get("target_raw_record_sha256")
            target_payload_hash = details.get("target_raw_payload_sha256")
            observed_utc_raw = details.get("post_fsync_observed_utc")
            observed_monotonic_raw = details.get("post_fsync_observed_monotonic_seconds")
            received_monotonic_raw = details.get("received_monotonic_seconds")
            if (
                details.get("observation_version") != "ov1.market_record_post_fsync.v1"
                or type(target_hash) is not str
                or _SHA256.fullmatch(target_hash) is None
                or type(target_payload_hash) is not str
                or _SHA256.fullmatch(target_payload_hash) is None
                or type(observed_utc_raw) is not str
                or type(observed_monotonic_raw) is not str
                or _MONOTONIC_SECONDS.fullmatch(observed_monotonic_raw) is None
                or details.get("utc_clock_scope") != "local_wall_clock_unqualified"
                or details.get("monotonic_clock_scope") != "capture_process_only"
                or details.get("observation_semantics") != "write_flush_fsync_return_observed"
            ):
                raise ValueError("receipt fields are incomplete or unsupported")
            observed_monotonic = float(observed_monotonic_raw)
            if not math.isfinite(observed_monotonic) or observed_monotonic < 0:
                raise ValueError("receipt post-fsync monotonic value is invalid")
            if received_monotonic_raw is not None and (
                type(received_monotonic_raw) is not str
                or _MONOTONIC_SECONDS.fullmatch(received_monotonic_raw) is None
            ):
                raise ValueError("receipt receive monotonic value is malformed")
            received_monotonic = (
                float(received_monotonic_raw) if isinstance(received_monotonic_raw, str) else None
            )
            if received_monotonic is not None and (
                not math.isfinite(received_monotonic)
                or received_monotonic < 0
                or received_monotonic > observed_monotonic
            ):
                raise ValueError("receipt receive monotonic bracket does not verify")
            post_fsync = datetime.fromisoformat(observed_utc_raw)
            _require_utc(post_fsync, "post-fsync observation")
            target = by_sequence.get(target_sequence)
            if (
                target is None
                or target.payload.record_type == "capture_event"
                or target.raw_record_sha256 != target_hash
                or target.raw_payload_sha256 != target_payload_hash
                or record.raw_record_sequence <= target_sequence
                or post_fsync < target.available_to_strategy_time
                or record.event_time is None
                or record.event_time < post_fsync
            ):
                raise ValueError("receipt target hash, sequence, or time order does not verify")
            if target_sequence in observed:
                raise ValueError("duplicate post-fsync receipt exists for one source record")
            if (
                target.source_channel_or_method.startswith(("book.", "ticker."))
                or target.source_channel_or_method == "deribit_price_index.btc_usdc"
            ) and received_monotonic is None:
                raise ValueError("WebSocket source lost its monotonic receipt bracket")
            observed[target_sequence] = PostFsyncObservation(
                target_record_sequence=target_sequence,
                target_raw_record_sha256=target_hash,
                post_fsync_observed_utc=post_fsync,
                post_fsync_observed_monotonic_seconds=observed_monotonic,
                received_monotonic_seconds=received_monotonic,
                utc_clock_scope="local_wall_clock_unqualified",
            )
        except (TypeError, ValueError, json.JSONDecodeError) as exc:
            raise ProspectivePairError(
                ProspectivePairState.INVALID_POST_FSYNC_EVIDENCE,
                "post-fsync receipt failed readback validation",
            ) from exc

    missing = tuple(sequence for sequence in selected if sequence not in observed)
    if missing:
        raise ProspectivePairError(
            ProspectivePairState.MISSING_POST_FSYNC_EVIDENCE,
            "one or more selected source records lack a durable post-fsync receipt",
        )
    receipts = tuple(observed[sequence] for sequence in sorted(selected))
    if any(receipt.post_fsync_observed_utc > cutoff_utc for receipt in receipts):
        raise ProspectivePairError(
            ProspectivePairState.INSUFFICIENT_CUTOFF_EVIDENCE,
            "post-fsync observation occurred after the decision cutoff",
        )
    return receipts


def open_prospective_pair_replay(directory: Path) -> VerifiedReplaySession:
    """Require repaired pre-parse WebSocket evidence before issuing replay authority."""

    normalized = normalize_session(directory, require_websocket_frame_envelopes=True)
    if not normalized:
        raise ProspectivePairError(
            ProspectivePairState.INVALID_REPLAY_LINEAGE,
            "prospective capture session has no normalized source records",
        )
    return VerifiedReplaySession.from_directory(directory)


def verify_candidate_replay_lineage(
    replay: VerifiedReplaySession,
    view: AuthoritativeCausalView,
    *,
    profile: ProspectivePairCaptureProfile,
    candidate: ThreeStrikeCandidate,
    metadata_replay: VerifiedReplaySession | None = None,
    metadata_view: AuthoritativeCausalView | None = None,
) -> tuple[PostFsyncObservation, ...]:
    """Verify the profile, six legs, future, index, and fsync receipts in replay."""

    _validate_profile(profile)
    if candidate.profile_id != profile.profile_id:
        raise ProspectivePairError(
            ProspectivePairState.INVALID_REPLAY_LINEAGE,
            "three-strike candidate does not belong to the verified profile",
        )
    market_manifest = replay.capture_manifest
    if (
        market_manifest is None
        or market_manifest.capture_session_id != replay.capture_session_id
        or market_manifest.capture_config_hash != profile.profile_sha256
        or market_manifest.product_scope != DERIVATIVE_PRODUCT_SCOPE
        or market_manifest.manifest_schema_version != MANIFEST_SCHEMA_VERSION_V2
        or market_manifest.normalizer_version != NORMALIZER_VERSION_V2
        or market_manifest.instrument_ids != profile.instrument_ids
        or market_manifest.source_channels != profile.channels
    ):
        raise ProspectivePairError(
            ProspectivePairState.INVALID_REPLAY_LINEAGE,
            "market replay capture manifest does not match the hash-bound prospective profile",
        )
    metadata_source_replay = metadata_replay or replay
    metadata_source_view = metadata_view or view
    if (metadata_replay is None) != (metadata_view is None):
        raise TypeError("metadata replay and view must be provided together")
    _, market_records = require_causal_view(replay, view)
    _, metadata_records = require_causal_view(metadata_source_replay, metadata_source_view)
    market_by_id = {record.record_id: record for record in market_records}
    metadata_by_id = {record.record_id: record for record in metadata_records}

    def find_record(
        by_id: dict[str, NormalizedMarketRecord],
        record_id: str,
        expected_payload: type[object],
    ) -> NormalizedMarketRecord:
        record = by_id.get(record_id)
        if record is None or not isinstance(record.payload, expected_payload):
            raise ProspectivePairError(
                ProspectivePairState.INVALID_REPLAY_LINEAGE,
                "profile source identity is absent or has the wrong normalized payload type",
            )
        if (
            record.capture_session_id == ""
            or record.raw_record_sequence < 1
            or not _SHA256.fullmatch(record.raw_record_sha256)
            or not _SHA256.fullmatch(record.raw_payload_sha256)
            or record.received_time > record.ingested_time
            or record.ingested_time > record.available_to_strategy_time
        ):
            raise ProspectivePairError(
                ProspectivePairState.INVALID_REPLAY_LINEAGE,
                "normalized source has incomplete identity or causal availability times",
            )
        return record

    required_metadata_ids: set[str] = set()
    instrument_metadata: tuple[OptionInstrumentMetadata | FutureInstrumentMetadata, ...] = (
        *profile.option_metadata,
        profile.future_metadata,
    )
    for metadata in instrument_metadata:
        record = find_record(metadata_by_id, metadata.source_record_id, NormalizedInstrument)
        payload = record.payload
        assert isinstance(payload, NormalizedInstrument)
        if (
            payload.instrument_id != metadata.instrument_id
            or record.raw_record_sequence != metadata.source_sequence
            or record.raw_record_sha256 != metadata.source_record_sha256
            or record.capture_session_id != metadata.source_session_id
            or record.available_to_strategy_time != metadata.available_at_utc
            or record.source_channel_or_method != "public/get_instruments"
            or payload.expiration_time_utc != metadata.expiration_utc
            or payload.base_currency != metadata.base_currency
            or payload.quote_currency != metadata.quote_currency
            or payload.settlement_currency != metadata.settlement_currency
            or payload.state != "open"
        ):
            raise ProspectivePairError(
                ProspectivePairState.INVALID_REPLAY_LINEAGE,
                "instrument metadata does not match its replay-bound source record",
            )
        if isinstance(metadata, OptionInstrumentMetadata) and (
            payload.product_kind != "option"
            or payload.option_type != metadata.option_type
            or payload.strike != metadata.strike_usdc_per_btc
            or payload.min_trade_amount != metadata.min_trade_amount_btc
            or payload.contract_size != metadata.contract_size_btc_per_contract
        ):
            raise ProspectivePairError(
                ProspectivePairState.INVALID_REPLAY_LINEAGE,
                "option strike, side, or amount units differ from source metadata",
            )
        if isinstance(metadata, FutureInstrumentMetadata) and payload.product_kind != "future":
            raise ProspectivePairError(
                ProspectivePairState.INVALID_REPLAY_LINEAGE,
                "matching future metadata source is not a dated future",
            )
        required_metadata_ids.add(record.record_id)

    index = profile.prearm_index_observation
    index_record = find_record(metadata_by_id, index.source_record_id, NormalizedIndexPrice)
    if (
        getattr(index_record.payload, "record_type", None) != "index_price"
        or getattr(index_record.payload, "index_name", None) != "btc_usdc"
        or getattr(index_record.payload, "price", None) != index.price_usdc_per_btc
        or index_record.raw_record_sequence != index.source_sequence
        or index_record.raw_record_sha256 != index.source_record_sha256
        or index_record.capture_session_id != index.source_session_id
        or index_record.available_to_strategy_time != index.available_at_utc
        or index_record.source_channel_or_method != "public/get_index_price"
    ):
        raise ProspectivePairError(
            ProspectivePairState.INVALID_REPLAY_LINEAGE,
            "prearm index observation does not match its replay source record",
        )
    required_metadata_ids.add(index_record.record_id)

    market_index = candidate.index_observation
    market_index_record = find_record(
        market_by_id, market_index.source_record_id, NormalizedIndexPrice
    )
    if (
        getattr(market_index_record.payload, "index_name", None) != "btc_usdc"
        or getattr(market_index_record.payload, "price", None) != market_index.price_usdc_per_btc
        or market_index_record.raw_record_sequence != market_index.source_sequence
        or market_index_record.raw_record_sha256 != market_index.source_record_sha256
        or market_index_record.capture_session_id != market_index.source_session_id
        or market_index_record.available_to_strategy_time != market_index.available_at_utc
        or market_index_record.source_channel_or_method != "deribit_price_index.btc_usdc"
    ):
        raise ProspectivePairError(
            ProspectivePairState.INVALID_REPLAY_LINEAGE,
            "cutoff index observation does not match its replay source record",
        )
    required_market_ids = {market_index_record.record_id}

    books_by_id: dict[
        str,
        tuple[ProfileBook, type[NormalizedOptionBook] | type[NormalizedFutureBook]],
    ] = {book.source_record_id: (book, NormalizedOptionBook) for book in candidate.option_books}
    books_by_id[candidate.future_book.source_record_id] = (
        candidate.future_book,
        NormalizedFutureBook,
    )
    for record_id, (book, payload_type) in books_by_id.items():
        record = find_record(market_by_id, record_id, payload_type)
        payload = record.payload
        assert isinstance(payload, (NormalizedOptionBook, NormalizedFutureBook))
        if (
            record.instrument_id != book.instrument_id
            or record.raw_record_sequence != book.source_sequence
            or record.raw_record_sha256 != book.source_record_sha256
            or record.capture_session_id != book.source_session_id
            or record.available_to_strategy_time != book.available_at_utc
            or record.event_time != book.exchange_time_utc
            or record.source_channel_or_method
            != f"book.{book.instrument_id}.none.{BOOK_DEPTH}.100ms"
            or payload.instrument_id != book.instrument_id
            or payload.bids != book.bids
            or payload.asks != book.asks
        ):
            raise ProspectivePairError(
                ProspectivePairState.INVALID_REPLAY_LINEAGE,
                "cutoff book state differs from its verified normalized source record",
            )
        required_market_ids.add(record.record_id)

    selected_instruments = {candidate.future_metadata.instrument_id}
    selected_instruments.update(item.instrument_id for item in candidate.selected_options)
    for record in market_records:
        if not isinstance(record.payload, NormalizedCaptureEvent):
            continue
        if record.payload.lifecycle_kind != "GAP_DETECTED":
            continue
        try:
            details = json.loads(record.payload.details_json)
        except json.JSONDecodeError as exc:
            raise ProspectivePairError(
                ProspectivePairState.INVALID_REPLAY_LINEAGE,
                "capture gap event has malformed details",
            ) from exc
        affected_channels = (
            details.get("affected_channels", []) if isinstance(details, dict) else []
        )
        affected_channel = details.get("affected_channel") if isinstance(details, dict) else None
        if (
            record.payload.instrument_id in selected_instruments
            or isinstance(affected_channel, str)
            and any(affected_channel == channel for channel in profile.channels)
            or isinstance(affected_channels, list)
            and any(channel in profile.channels for channel in affected_channels)
        ):
            raise ProspectivePairError(
                ProspectivePairState.INVALID_REPLAY_LINEAGE,
                "selected profile contains a source sequence gap",
            )

    metadata_receipts = verify_replay_lineage_and_durability(
        metadata_source_replay,
        metadata_source_view,
        source_record_ids=tuple(sorted(required_metadata_ids)),
        cutoff_utc=profile.decision_cutoff_utc,
    )
    market_receipts = verify_replay_lineage_and_durability(
        replay,
        view,
        source_record_ids=tuple(sorted(required_market_ids)),
        cutoff_utc=profile.decision_cutoff_utc,
    )
    return (*metadata_receipts, *market_receipts)


def assess_physical_freshness(
    replay: VerifiedReplaySession,
    view: AuthoritativeCausalView,
    *,
    decision_cutoff_utc: datetime,
    target_expiry_utc: datetime,
    policy: PhysicalFreshnessPolicy | None,
) -> tuple[str, str | None]:
    """Check replay-issued S0 and fail closed when its UTC uncertainty is unavailable."""

    from ov1.quant.forecasting.physical import (
        DeliveryPricePStarError,
        capture_btc_usdc_decision_reference,
    )

    if policy is None:
        return "BLOCKED_DELTA_PHYS_NOT_APPROVED", None
    if policy.test_scope == "PRODUCTION_POLICY" and (
        policy.policy_sha256 != PHYSICAL_S0_FRESHNESS_POLICY.policy_sha256
    ):
        return "BLOCKED_OWNER_POLICY_IDENTITY", None
    try:
        reference = capture_btc_usdc_decision_reference(
            replay,
            view,
            decision_time_utc=decision_cutoff_utc,
            target_expiry_timestamp_ms=int(target_expiry_utc.timestamp() * 1000),
        )
        _, records = require_causal_view(replay, view)
    except (DeliveryPricePStarError, TypeError, ValueError):
        return "BLOCKED_S0_UNVERIFIED", None
    source = next(
        (record for record in records if record.record_id == reference.source_record_id), None
    )
    if (
        source is None
        or not isinstance(source.payload, NormalizedIndexPrice)
        or source.payload.index_name != "btc_usdc"
        or source.event_time is None
        or reference.reference_available_utc > decision_cutoff_utc
    ):
        return "BLOCKED_S0_UNVERIFIED", None
    if source.event_time > decision_cutoff_utc or (
        source.exchange_time is not None and source.exchange_time > decision_cutoff_utc
    ):
        return "BLOCKED_S0_FUTURE_EVENT", reference.source_record_id
    try:
        verify_replay_lineage_and_durability(
            replay,
            view,
            source_record_ids=(reference.source_record_id,),
            cutoff_utc=decision_cutoff_utc,
        )
    except ProspectivePairError as exc:
        return f"BLOCKED_S0_{exc.state.value}", reference.source_record_id
    if policy.test_scope == "SYNTHETIC_TEST_ONLY":
        return "BLOCKED_SOURCE_EVENT_INTERVAL_UNAVAILABLE", reference.source_record_id
    # Normalized records and fsync receipts retain nominal UTC timestamps, but
    # neither carries independently supported source-time uncertainty bounds.
    return "BLOCKED_SOURCE_EVENT_INTERVAL_UNAVAILABLE", reference.source_record_id


def classify_delivery_outcome(
    source_kind: Literal["PUBLIC_TICKER", "PUBLIC_GET_DELIVERY_PRICES", "UNKNOWN"],
    outcome: object | None,
    *,
    expected_expiry_utc: datetime | None = None,
    expected_opportunity_id: str | None = None,
    expected_market_session_identity: str | None = None,
    expected_market_session_manifest_sha256: str | None = None,
) -> OutcomeEvidenceClassification:
    """Keep ticker diagnostics separate from canonical outcome and finality claims."""

    if source_kind == "PUBLIC_TICKER":
        return OutcomeEvidenceClassification(
            state=OutcomeEvidenceState.OUTCOME_DIAGNOSTIC,
            outcome_identity=None,
            limitations=(
                "ticker delivery_price is diagnostic only",
                "ticker status does not establish publication finality or revision history",
            ),
        )
    if source_kind != "PUBLIC_GET_DELIVERY_PRICES" or outcome is None:
        return OutcomeEvidenceClassification(
            state=OutcomeEvidenceState.OUTCOME_DIAGNOSTIC,
            outcome_identity=None,
            limitations=("no canonical exact-expiry outcome attestation was supplied",),
        )
    try:
        from ov1.market.deribit.delivery_prices import (
            BTC_USDC_DAILY_EXPIRY_FAMILY,
            require_official_delivery_price_outcome,
        )

        official = require_official_delivery_price_outcome(outcome)
    except (TypeError, ValueError):
        return OutcomeEvidenceClassification(
            state=OutcomeEvidenceState.OUTCOME_DIAGNOSTIC,
            outcome_identity=None,
            limitations=("outcome lacks intact canonical source-evidence authority",),
        )

    def preserve_versioned_evidence(
        state: OutcomeEvidenceState, limitations: tuple[str, ...]
    ) -> OutcomeEvidenceClassification:
        return OutcomeEvidenceClassification(
            state=state,
            outcome_identity=official.outcome_identity,
            limitations=limitations,
            source_evidence_version=official.source_evidence_version,
            source_evidence_identities=official.source_evidence_identities,
            product_family=official.product_family,
            index_name=official.index_name,
            expiry_utc=official.expiry_utc,
            event_date=official.event_date.isoformat(),
            outcome_value=official.delivery_price,
            price_unit=official.price_unit,
            endpoint=official.endpoint,
            request_identity=official.request_identity,
            request_identity_sha256=official.request_identity_sha256,
            response_sha256=official.response_sha256,
            receipt_sha256=official.receipt_sha256,
            retrieval_completed_utc=official.retrieval_completed_utc,
            availability_time_utc=official.availability_time_utc,
            durable_evidence_identity=official.durable_evidence_identity,
            durable_evidence_available_utc=official.durable_evidence_available_utc,
            # The current official outcome model does not expose a venue event status.
            event_status=None,
            evidence_completeness="VERSIONED_IDENTITIES_RETAINED_FINALITY_UNKNOWN",
        )

    mismatch: list[str] = []
    missing_binding: list[str] = []
    if (
        official.product_family != "BTC_LINEAR_USDC_OPTIONS"
        or official.expiry_family != BTC_USDC_DAILY_EXPIRY_FAMILY
        or official.index_name != "btc_usdc"
        or official.price_unit != "USDC_PER_BTC"
        or official.payout_currency != "USDC"
    ):
        mismatch.append("outcome product, expiry family, index, or units do not match BTC_USDC")
    if expected_expiry_utc is not None and official.expiry_utc != expected_expiry_utc:
        mismatch.append("outcome exact expiry differs from the prospective profile")
    for actual, expected, label in (
        (official.scheduled_opportunity_id, expected_opportunity_id, "opportunity"),
        (official.market_session_identity, expected_market_session_identity, "market session"),
        (
            official.market_session_manifest_sha256,
            expected_market_session_manifest_sha256,
            "market manifest",
        ),
    ):
        if actual is not None and expected is not None and actual != expected:
            mismatch.append(f"outcome {label} binding differs from the prospective capture")
        elif actual is None or expected is None:
            missing_binding.append(f"exact {label} binding is unavailable")
    if mismatch:
        return preserve_versioned_evidence(
            OutcomeEvidenceState.OUTCOME_DIAGNOSTIC,
            tuple(mismatch),
        )
    return preserve_versioned_evidence(
        OutcomeEvidenceState.OUTCOME_FINALITY_UNKNOWN,
        (
            "API documentation and current truth do not establish exact TWAP equivalence",
            "publication finality, revision history, and retention are unknown",
            *missing_binding,
        ),
    )


def assess_offline_pair_readiness(
    replay: VerifiedReplaySession,
    view: AuthoritativeCausalView,
    *,
    profile: ProspectivePairCaptureProfile,
    future_book: ProfileBook,
    option_books_by_id: dict[str, ProfileBook],
    index_observations: tuple[ProfileIndexObservation, ...],
    outcome_source_kind: Literal["PUBLIC_TICKER", "PUBLIC_GET_DELIVERY_PRICES", "UNKNOWN"],
    outcome: object | None,
    freshness_policy: PhysicalFreshnessPolicy | None = PHYSICAL_S0_FRESHNESS_POLICY,
    timing_intervals: CausalTimingIntervals | None = None,
    metadata_replay: VerifiedReplaySession | None = None,
    metadata_view: AuthoritativeCausalView | None = None,
) -> OfflinePairReadiness:
    """Join profile, cutoff evidence, replay, S0 freshness, and outcome status."""

    candidate = select_three_strike_candidate(
        profile,
        future_book=future_book,
        option_books_by_id=option_books_by_id,
        index_observations=index_observations,
    )
    receipts = verify_candidate_replay_lineage(
        replay,
        view,
        profile=profile,
        candidate=candidate,
        metadata_replay=metadata_replay,
        metadata_view=metadata_view,
    )
    physical_state, physical_record_id = assess_physical_freshness(
        replay,
        view,
        decision_cutoff_utc=profile.decision_cutoff_utc,
        target_expiry_utc=profile.target_expiry_utc,
        policy=freshness_policy,
    )
    timing_assessment = CausalTimingAssessment("NOT_EVALUATED")
    freshness_interval_arithmetic_state = "NOT_EVALUATED"
    if timing_intervals is not None:
        _, replay_records = require_causal_view(replay, view)
        physical_record = next(
            (record for record in replay_records if record.record_id == physical_record_id), None
        )
        if physical_record is None or physical_record_id is None:
            timing_assessment = CausalTimingAssessment(
                "BLOCKED", blockers=("selected replay-issued S0 record is unavailable",)
            )
        else:
            timing_assessment = assess_causal_timing_intervals(
                timing_intervals,
                expected_source_record_id=physical_record.record_id,
                expected_source_record_sha256=physical_record.raw_record_sha256,
                expected_session_manifest_sha256=replay.session_manifest_sha256,
            )
            freshness_interval_arithmetic_state = assess_record_bound_s0_freshness_intervals(
                timing_intervals,
                source_record_id=physical_record.record_id,
                source_record_sha256=physical_record.raw_record_sha256,
                session_manifest_sha256=replay.session_manifest_sha256,
                profile_decision_cutoff_utc=profile.decision_cutoff_utc,
                policy=freshness_policy,
            )
    outcome_classification = classify_delivery_outcome(
        outcome_source_kind,
        outcome,
        expected_expiry_utc=profile.target_expiry_utc,
        expected_opportunity_id=profile.opportunity_id,
        expected_market_session_identity=replay.capture_session_id,
        expected_market_session_manifest_sha256=replay.session_manifest_sha256,
    )
    blockers = [
        "D2 is deferred: independent UTC intervals for E, R, A, D, and C have not been evidenced.",
        "Source admission remains NOT_ADMITTED under the current scientific gates.",
        "D3 policy is frozen prospectively, but scientific S0 freshness is not qualified without "
        "supported source-time uncertainty and UTC availability/durability bounds.",
        "Three strikes are a structural floor; full Q density support and "
        "adequacy are not assessed.",
        "P* sample adequacy is not assessed and no real prospective outcome pair exists.",
    ]
    if physical_state != "FRESHNESS_RULE_SATISFIED_SOURCE_ADMISSION_BLOCKED":
        blockers.append(f"Physical S0 qualification is {physical_state}.")
    if outcome_classification.state is not OutcomeEvidenceState.OUTCOME_ADMITTED:
        blockers.extend(outcome_classification.limitations)
    if timing_assessment.blockers:
        blockers.extend(timing_assessment.blockers)
    diagnostic_blockers = (
        "No separate owner authorization for a market-data capture was granted.",
        "Exact instruments are unverified; this mission authorizes no market request.",
        "The prospective profile remains non-launchable with launch_authorized=false.",
    )
    scientific_blockers = (
        "D2 UTC interval provenance and source heartbeat completeness are unknown.",
        "D3 source event-time uncertainty evidence is unavailable.",
        "Strategy availability and post-fsync durability lack independent UTC bounds.",
        "D5 finality, revision history, retention, and exact TWAP equivalence remain unknown.",
        "Source admission is NOT_ADMITTED; P* and Q adequacy are NOT_ASSESSED.",
    )
    return OfflinePairReadiness(
        integration_classification="FIRST_PAIR_OFFLINE_INTEGRATION_PARTIAL",
        candidate=candidate,
        replay_durability_observation_count=len(receipts),
        physical_reference_state=physical_state,
        physical_reference_record_id=physical_record_id,
        outcome=outcome_classification,
        freshness_qualification_state=physical_state,
        freshness_policy_version=(
            freshness_policy.policy_version if freshness_policy is not None else None
        ),
        freshness_policy_sha256=(
            freshness_policy.policy_sha256 if freshness_policy is not None else None
        ),
        outcome_qualification_state=outcome_classification.state.value,
        timing_interval_arithmetic_state=timing_assessment.interval_arithmetic_state,
        freshness_interval_arithmetic_state=freshness_interval_arithmetic_state,
        diagnostic_capture_blockers=diagnostic_blockers,
        scientific_capture_blockers=scientific_blockers,
        blockers=tuple(dict.fromkeys(blockers)),
    )


def _validate_option_metadata(item: OptionInstrumentMetadata, cutoff: datetime) -> None:
    _require_utc(item.expiration_utc, "option expiry")
    _require_utc(item.available_at_utc, "option metadata availability")
    _validate_source_identity(
        item.source_session_id,
        item.source_record_id,
        item.source_sequence,
        item.source_record_sha256,
    )
    if (
        not is_allowlisted_option_id(item.instrument_id)
        or item.is_active is not True
        or item.option_type not in {"call", "put"}
        or (item.base_currency, item.quote_currency, item.settlement_currency)
        != ("BTC", "USDC", "USDC")
        or item.available_at_utc > cutoff
        or item.strike_usdc_per_btc <= _ZERO
        or not item.strike_usdc_per_btc.is_finite()
        or item.min_trade_amount_btc <= _ZERO
        or not item.min_trade_amount_btc.is_finite()
        or item.contract_size_btc_per_contract <= _ZERO
        or not item.contract_size_btc_per_contract.is_finite()
    ):
        raise ProspectivePairError(
            ProspectivePairState.INVALID_PRODUCT,
            "option metadata has the wrong product, units, state, or numeric contract fields",
        )


def _validate_future_metadata(
    item: FutureInstrumentMetadata, cutoff: datetime, expiry: datetime
) -> None:
    _require_utc(item.expiration_utc, "future expiry")
    _require_utc(item.available_at_utc, "future metadata availability")
    _validate_source_identity(
        item.source_session_id,
        item.source_record_id,
        item.source_sequence,
        item.source_record_sha256,
    )
    if (
        not is_allowlisted_future_id(item.instrument_id)
        or item.is_active is not True
        or item.expiration_utc != expiry
        or item.available_at_utc > cutoff
        or (item.base_currency, item.quote_currency, item.settlement_currency)
        != ("BTC", "USDC", "USDC")
    ):
        raise ProspectivePairError(
            ProspectivePairState.INVALID_PRODUCT,
            "dated future metadata does not match exact expiry or BTC_USDC units",
        )


def _paired_options(
    options: tuple[OptionInstrumentMetadata, ...],
) -> tuple[tuple[Decimal, OptionInstrumentMetadata, OptionInstrumentMetadata], ...]:
    by_strike: dict[Decimal, dict[str, OptionInstrumentMetadata]] = {}
    for option in options:
        sides = by_strike.setdefault(option.strike_usdc_per_btc, {})
        if option.option_type in sides:
            raise ProspectivePairError(
                ProspectivePairState.INVALID_DISCOVERY,
                "duplicate call or put metadata exists at one expiry and strike",
            )
        sides[option.option_type] = option
    pairs = tuple(
        (strike, sides["call"], sides["put"])
        for strike, sides in sorted(by_strike.items())
        if set(sides) == {"call", "put"}
    )
    return pairs


def _prospective_channels(option_ids: tuple[str, ...], future_id: str) -> tuple[str, ...]:
    channels = [
        "deribit_price_index.btc_usdc",
        "instrument.state.option.USDC",
        "instrument.state.future.USDC",
    ]
    for instrument_id in (*option_ids, future_id):
        channels.extend(
            (
                f"book.{instrument_id}.none.{BOOK_DEPTH}.100ms",
                f"ticker.{instrument_id}.100ms",
            )
        )
    selected = tuple(sorted(set(channels)))
    if not all(is_allowlisted_public_channel(channel) for channel in selected):
        raise ProspectivePairError(
            ProspectivePairState.PROFILE_CAP_EXCEEDED,
            "prospective channel set violates the existing public allowlist",
        )
    return selected


def _profile_hash(
    *,
    decision_cutoff_utc: datetime,
    expiry: datetime,
    options: tuple[OptionInstrumentMetadata, ...],
    prearm_index: ProfileIndexObservation,
    future: FutureInstrumentMetadata,
    channels: tuple[str, ...],
) -> str:
    body = {
        "profile_id": PROSPECTIVE_PAIR_CAPTURE_PROFILE_ID,
        "opportunity_id": PROSPECTIVE_PAIR_OPPORTUNITY_ID,
        "decision_cutoff_utc": decision_cutoff_utc.isoformat(),
        "target_expiry_utc": expiry.isoformat(),
        "options": [
            {
                "instrument_id": item.instrument_id,
                "expiration_utc": item.expiration_utc.isoformat(),
                "strike": str(item.strike_usdc_per_btc),
                "option_type": item.option_type,
                "is_active": item.is_active,
                "base_currency": item.base_currency,
                "quote_currency": item.quote_currency,
                "settlement_currency": item.settlement_currency,
                "min_trade_amount_btc": str(item.min_trade_amount_btc),
                "contract_size_btc_per_contract": str(item.contract_size_btc_per_contract),
                "available_at_utc": item.available_at_utc.isoformat(),
                "source_session_id": item.source_session_id,
                "source_record_id": item.source_record_id,
                "source_sequence": item.source_sequence,
                "source_record_sha256": item.source_record_sha256,
            }
            for item in options
        ],
        "future": {
            "instrument_id": future.instrument_id,
            "expiration_utc": future.expiration_utc.isoformat(),
            "is_active": future.is_active,
            "base_currency": future.base_currency,
            "quote_currency": future.quote_currency,
            "settlement_currency": future.settlement_currency,
            "available_at_utc": future.available_at_utc.isoformat(),
            "source_session_id": future.source_session_id,
            "source_record_id": future.source_record_id,
            "source_sequence": future.source_sequence,
            "source_record_sha256": future.source_record_sha256,
        },
        "prearm_index": {
            "index_name": prearm_index.index_name,
            "price_usdc_per_btc": str(prearm_index.price_usdc_per_btc),
            "exchange_time_utc": (
                prearm_index.exchange_time_utc.isoformat()
                if prearm_index.exchange_time_utc is not None
                else None
            ),
            "available_at_utc": prearm_index.available_at_utc.isoformat(),
            "source_session_id": prearm_index.source_session_id,
            "source_record_id": prearm_index.source_record_id,
            "source_sequence": prearm_index.source_sequence,
            "source_record_sha256": prearm_index.source_record_sha256,
        },
        "channels": channels,
    }
    encoded = json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _latest_index_observation(
    observations: tuple[ProfileIndexObservation, ...],
    *,
    cutoff: datetime,
    expected_session: str,
) -> ProfileIndexObservation:
    eligible = tuple(
        item
        for item in observations
        if item.index_name == "btc_usdc"
        and item.source_session_id == expected_session
        and item.source_integrity_valid is True
        and item.sequence_gap_free is True
        and item.exchange_time_utc is not None
        and item.available_at_utc <= cutoff
        and item.exchange_time_utc <= item.available_at_utc
        and cutoff - item.available_at_utc <= MAX_BOOK_AGE
        and cutoff - item.exchange_time_utc <= MAX_BOOK_AGE
        and item.price_usdc_per_btc.is_finite()
        and item.price_usdc_per_btc > _ZERO
    )
    if not eligible:
        raise ProspectivePairError(
            ProspectivePairState.INSUFFICIENT_CUTOFF_EVIDENCE,
            "fresh, gap-free btc_usdc index evidence is absent at the cutoff",
        )
    latest_time = max(item.available_at_utc for item in eligible)
    latest = tuple(item for item in eligible if item.available_at_utc == latest_time)
    if len({item.price_usdc_per_btc for item in latest}) != 1:
        raise ProspectivePairError(
            ProspectivePairState.INSUFFICIENT_CUTOFF_EVIDENCE,
            "conflicting btc_usdc observations share the latest availability time",
        )
    return max(latest, key=lambda item: item.source_sequence)


def _validate_prearm_index(observation: ProfileIndexObservation, cutoff: datetime) -> None:
    if observation.exchange_time_utc is not None:
        _require_utc(observation.exchange_time_utc, "prearm index event time")
    _require_utc(observation.available_at_utc, "prearm index availability")
    _validate_source_identity(
        observation.source_session_id,
        observation.source_record_id,
        observation.source_sequence,
        observation.source_record_sha256,
    )
    if (
        observation.index_name != "btc_usdc"
        or observation.available_at_utc > cutoff
        or (
            observation.exchange_time_utc is not None
            and observation.exchange_time_utc > observation.available_at_utc
        )
        or observation.source_integrity_valid is not True
        or observation.sequence_gap_free is not True
        or not observation.price_usdc_per_btc.is_finite()
        or observation.price_usdc_per_btc <= _ZERO
    ):
        raise ProspectivePairError(
            ProspectivePairState.INVALID_DISCOVERY,
            "prearm strike-selection reference must be an available, verified btc_usdc observation",
        )


def _validate_book(
    book: ProfileBook,
    *,
    expected_id: str,
    expected_expiry: datetime,
    cutoff: datetime,
    expected_session: str,
) -> None:
    _require_utc(book.expiration_utc, "book expiry")
    _require_utc(book.exchange_time_utc, "book exchange time")
    _require_utc(book.available_at_utc, "book availability")
    _validate_source_identity(
        book.source_session_id,
        book.source_record_id,
        book.source_sequence,
        book.source_record_sha256,
    )
    if (
        book.instrument_id != expected_id
        or book.expiration_utc != expected_expiry
        or book.source_session_id != expected_session
        or type(book.source_integrity_valid) is not bool
        or type(book.sequence_gap_free) is not bool
        or type(book.initial_snapshot_seen) is not bool
        or not book.source_integrity_valid
        or not book.sequence_gap_free
        or not book.initial_snapshot_seen
        or book.exchange_time_utc > book.available_at_utc
        or book.available_at_utc > cutoff
        or cutoff - book.exchange_time_utc > MAX_BOOK_AGE
        or cutoff - book.available_at_utc > MAX_BOOK_AGE
    ):
        raise ProspectivePairError(
            ProspectivePairState.INSUFFICIENT_CUTOFF_EVIDENCE,
            "book identity, continuity, availability, or freshness is incomplete",
        )
    if not book.bids or not book.asks or len(book.bids) > BOOK_DEPTH or len(book.asks) > BOOK_DEPTH:
        raise ProspectivePairError(
            ProspectivePairState.INSUFFICIENT_CUTOFF_EVIDENCE,
            "book must contain one through ten bounded levels on both sides",
        )
    if any(
        type(level) is not BookLevel
        or not level.price.is_finite()
        or not level.amount.is_finite()
        or level.price <= _ZERO
        or level.amount <= _ZERO
        for level in (*book.bids, *book.asks)
    ):
        raise ProspectivePairError(
            ProspectivePairState.INSUFFICIENT_CUTOFF_EVIDENCE,
            "book levels must contain positive finite displayed prices and BTC amounts",
        )
    if any(a.price < b.price for a, b in zip(book.bids, book.bids[1:], strict=False)) or any(
        a.price > b.price for a, b in zip(book.asks, book.asks[1:], strict=False)
    ):
        raise ProspectivePairError(
            ProspectivePairState.INSUFFICIENT_CUTOFF_EVIDENCE,
            "book levels are not ordered best-to-worst",
        )
    if book.bids[0].price >= book.asks[0].price:
        raise ProspectivePairError(
            ProspectivePairState.INSUFFICIENT_CUTOFF_EVIDENCE,
            "crossed or locked book is not a valid cutoff observation",
        )


def _side_depth(levels: tuple[BookLevel, ...]) -> Decimal:
    return sum((level.amount for level in levels), _ZERO)


def _validate_source_identity(session: str, record: str, sequence: int, digest: str) -> None:
    if (
        not isinstance(session, str)
        or not session.strip()
        or not isinstance(record, str)
        or not record.strip()
        or isinstance(sequence, bool)
        or not isinstance(sequence, int)
        or sequence < 1
        or not isinstance(digest, str)
        or _SHA256.fullmatch(digest) is None
    ):
        raise ProspectivePairError(
            ProspectivePairState.INVALID_DISCOVERY,
            "source records require session, sequence, identity, and SHA-256",
        )


def _validate_profile(profile: ProspectivePairCaptureProfile) -> None:
    if type(profile) is not ProspectivePairCaptureProfile:
        raise TypeError("prospective capture profile must use the exact profile type")
    expected_expiry = next_day_daily_expiry_utc(profile.decision_cutoff_utc)
    _validate_prearm_index(profile.prearm_index_observation, profile.decision_cutoff_utc)
    for option in profile.option_metadata:
        _validate_option_metadata(option, profile.decision_cutoff_utc)
        if option.expiration_utc != expected_expiry:
            raise ProspectivePairError(
                ProspectivePairState.INVALID_DISCOVERY,
                "prospective profile contains an option with a different expiry",
            )
    _validate_future_metadata(profile.future_metadata, profile.decision_cutoff_utc, expected_expiry)
    if (
        len(
            {item.source_session_id for item in profile.option_metadata}
            | {
                profile.future_metadata.source_session_id,
                profile.prearm_index_observation.source_session_id,
            }
        )
        != 1
    ):
        raise ProspectivePairError(
            ProspectivePairState.INVALID_DISCOVERY,
            "profile metadata and prearm index source sessions differ",
        )
    expected_ids = tuple(sorted(item.instrument_id for item in profile.option_metadata))
    expected_channels = _prospective_channels(expected_ids, profile.future_metadata.instrument_id)
    expected_hash = _profile_hash(
        decision_cutoff_utc=profile.decision_cutoff_utc,
        expiry=expected_expiry,
        options=profile.option_metadata,
        prearm_index=profile.prearm_index_observation,
        future=profile.future_metadata,
        channels=expected_channels,
    )
    if (
        profile.profile_id != PROSPECTIVE_PAIR_CAPTURE_PROFILE_ID
        or profile.opportunity_id != PROSPECTIVE_PAIR_OPPORTUNITY_ID
        or profile.target_expiry_utc != expected_expiry
        or (profile.target_expiry_utc - profile.decision_cutoff_utc).total_seconds()
        != PAIR_HORIZON_SECONDS
        or profile.option_ids != expected_ids
        or profile.candidate_strikes_usdc_per_btc
        != tuple(pair[0] for pair in _paired_options(profile.option_metadata))
        or profile.channels != expected_channels
        or profile.profile_sha256 != expected_hash
        or profile.launch_authorized is not False
        or profile.trial_registration_enabled is not False
        or profile.oos_access_enabled is not False
        or profile.order_authority_enabled is not False
        or profile.live_enabled is not False
        or len(profile.option_ids) < 6
        or len(profile.option_ids) != PROSPECTIVE_PAIR_OPTION_CAP
        or len(profile.candidate_strikes_usdc_per_btc) != PROSPECTIVE_PAIR_STRIKE_COUNT
        or len(profile.option_ids) + 1 > MAX_TOTAL_INSTRUMENTS
    ):
        raise ProspectivePairError(
            ProspectivePairState.INVALID_DISCOVERY,
            "prospective profile hash, identity, exact expiry, or authority flags do not verify",
        )


def validate_prospective_pair_capture_profile(
    profile: ProspectivePairCaptureProfile,
) -> None:
    """Validate the immutable hash-bound profile before writer or receiver use."""

    _validate_profile(profile)


def _require_utc(value: datetime, name: str) -> None:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() != timedelta(0):
        raise ValueError(f"{name} must be an aware UTC timestamp")
