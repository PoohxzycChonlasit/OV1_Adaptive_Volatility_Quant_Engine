"""Non-promotional diagnostics for supplied causal timestamp intervals.

This module checks caller-supplied evidence only. It performs no I/O, does not
authenticate supporting artifacts, and cannot qualify or admit a market source.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Any, Literal

from ov1.market.time_evidence import (
    IntervalConstraintStatus,
    UtcInterval,
    evaluate_causal_intervals,
)

_SHA256_PATTERN = re.compile(r"^[0-9a-f]{64}$")


class CausalIntervalDiagnosticStatus(StrEnum):
    PASS = "PASS"
    FAIL = "FAIL"
    UNKNOWN = "UNKNOWN"


@dataclass(frozen=True, slots=True)
class CausalObservationIdentity:
    """Exact source, session, and observation identities supplied by the caller."""

    source_id: str | None
    session_id: str | None
    observation_id: str | None


@dataclass(frozen=True, slots=True)
class CausalIntervalDiagnosticInput:
    """Evidence needed for an offline interval-consistency diagnostic."""

    identity: CausalObservationIdentity | None
    event: UtcInterval | None
    received: UtcInterval | None
    ingested: UtcInterval | None
    availability: UtcInterval | None
    durability: UtcInterval | None
    cutoff: UtcInterval | None
    delta_phys_ns: int | None
    expected_source_identities: Mapping[str, str] | None
    support_provenance: Mapping[str, CausalIntervalSupportProvenance] | None
    clock_discontinuities: Sequence[Mapping[str, Any]] | None
    clock_measurement_monotonic_ns: int | None
    evaluated_at_monotonic_ns: int | None
    max_clock_measurement_age_ns: int | None
    clock_measurement_domain_identity: str | None
    evaluation_monotonic_domain_identity: str | None


@dataclass(frozen=True, slots=True)
class CausalIntervalSupportProvenance:
    """External verification attestation bound to one interval's support hash."""

    role: str
    source_identity: str
    support_sha256: str
    independently_verified: bool | None
    verifier_identity: str | None
    verification_receipt_sha256: str | None


@dataclass(frozen=True, slots=True)
class CausalIntervalDiagnosticResult:
    """Conditional interval findings; never an admitted reference or outcome."""

    status: CausalIntervalDiagnosticStatus
    reasons: tuple[str, ...]
    identity: CausalObservationIdentity | None
    interval_supports: tuple[CausalIntervalSupportProvenance, ...]
    authority_scope: Literal["DIAGNOSTIC_ONLY"] = "DIAGNOSTIC_ONLY"


def _interval_is_supported(interval: UtcInterval | None) -> bool:
    return (
        isinstance(interval, UtcInterval)
        and isinstance(interval.lower_utc_ns, int)
        and not isinstance(interval.lower_utc_ns, bool)
        and isinstance(interval.upper_utc_ns, int)
        and not isinstance(interval.upper_utc_ns, bool)
        and interval.lower_utc_ns <= interval.upper_utc_ns
        and isinstance(interval.source_identity, str)
        and bool(interval.source_identity.strip())
        and isinstance(interval.support_sha256, str)
        and _SHA256_PATTERN.fullmatch(interval.support_sha256) is not None
    )


def _identity_reasons(
    identity: CausalObservationIdentity | None,
    expected_source_identities: Mapping[str, str] | None,
) -> tuple[set[str], bool]:
    reasons: set[str] = set()
    failed = False
    if identity is None:
        return {"OBSERVATION_IDENTITY_UNKNOWN"}, False
    if not isinstance(identity, CausalObservationIdentity):
        return {"OBSERVATION_IDENTITY_UNSUPPORTED_OR_INVALID"}, False
    for field_name, value in (
        ("SOURCE", identity.source_id),
        ("SESSION", identity.session_id),
        ("OBSERVATION", identity.observation_id),
    ):
        if not isinstance(value, str) or not value.strip():
            reasons.add(f"{field_name}_IDENTITY_UNKNOWN")
    if expected_source_identities is None:
        reasons.add("EXPECTED_SOURCE_IDENTITIES_UNKNOWN")
    else:
        expected_source = expected_source_identities.get("event")
        if not isinstance(expected_source, str) or not expected_source.strip():
            reasons.add("EVENT_EXPECTED_SOURCE_IDENTITY_UNKNOWN")
        elif (
            isinstance(identity.source_id, str)
            and identity.source_id.strip()
            and identity.source_id != expected_source
        ):
            reasons.add("OBSERVATION_SOURCE_IDENTITY_MISMATCH")
            failed = True
    return reasons, failed


def _extra_interval_reasons(
    role: str,
    interval: UtcInterval | None,
    expected_source_identities: Mapping[str, str] | None,
) -> tuple[set[str], bool, bool]:
    reasons: set[str] = set()
    failed = False
    unknown = False
    if interval is None:
        return {f"{role.upper()}_INTERVAL_UNKNOWN"}, False, True
    if not isinstance(interval, UtcInterval):
        return {f"{role.upper()}_INTERVAL_UNSUPPORTED_OR_INVALID"}, False, True
    if not _interval_is_supported(interval):
        reasons.add(f"{role.upper()}_INTERVAL_UNSUPPORTED_OR_INVALID")
        unknown = True
    if expected_source_identities is None:
        reasons.add("EXPECTED_SOURCE_IDENTITIES_UNKNOWN")
        unknown = True
    else:
        expected = expected_source_identities.get(role)
        if not isinstance(expected, str) or not expected.strip():
            reasons.add(f"{role.upper()}_EXPECTED_SOURCE_IDENTITY_UNKNOWN")
            unknown = True
        elif (
            isinstance(interval.source_identity, str)
            and interval.source_identity.strip()
            and interval.source_identity != expected
        ):
            reasons.add(f"{role.upper()}_SOURCE_IDENTITY_MISMATCH")
            failed = True
    return reasons, failed, unknown


def _support_provenance_reasons(
    role: str,
    interval: UtcInterval | None,
    support_provenance: Mapping[str, CausalIntervalSupportProvenance] | None,
) -> tuple[set[str], bool]:
    if support_provenance is None:
        return {f"{role.upper()}_SUPPORT_AUTHENTICATION_UNKNOWN"}, False
    provenance = support_provenance.get(role)
    if not isinstance(provenance, CausalIntervalSupportProvenance):
        return {f"{role.upper()}_SUPPORT_AUTHENTICATION_UNKNOWN"}, False
    if provenance.independently_verified is not True:
        return {f"{role.upper()}_SUPPORT_AUTHENTICATION_UNKNOWN"}, False
    if (
        not isinstance(provenance.verifier_identity, str)
        or not provenance.verifier_identity.strip()
        or not isinstance(provenance.verification_receipt_sha256, str)
        or _SHA256_PATTERN.fullmatch(provenance.verification_receipt_sha256) is None
    ):
        return {f"{role.upper()}_SUPPORT_AUTHENTICATION_UNKNOWN"}, False
    if not _interval_is_supported(interval):
        return {f"{role.upper()}_SUPPORT_BINDING_UNKNOWN"}, False
    assert interval is not None
    if (
        provenance.role != role
        or provenance.source_identity != interval.source_identity
        or provenance.support_sha256 != interval.support_sha256
    ):
        return {f"{role.upper()}_SUPPORT_BINDING_MISMATCH"}, True
    return set(), False


def _ordering_result(
    earlier_role: str,
    earlier: UtcInterval | None,
    later_role: str,
    later: UtcInterval | None,
) -> tuple[str | None, bool]:
    """Return a reason and whether it is a contradiction for an asserted order."""
    if not _interval_is_supported(earlier) or not _interval_is_supported(later):
        return None, False
    assert earlier is not None and later is not None
    assert earlier.lower_utc_ns is not None and earlier.upper_utc_ns is not None
    assert later.lower_utc_ns is not None and later.upper_utc_ns is not None
    if earlier.upper_utc_ns <= later.lower_utc_ns:
        return None, False
    if earlier.lower_utc_ns > later.upper_utc_ns:
        return f"{earlier_role.upper()}_AFTER_{later_role.upper()}_CONTRADICTION", True
    return f"{earlier_role.upper()}_BEFORE_{later_role.upper()}_UNKNOWN", False


def diagnose_causal_intervals(
    evidence: CausalIntervalDiagnosticInput,
) -> CausalIntervalDiagnosticResult:
    """Check supplied time bounds without granting scientific or market authority.

    Each interval must retain a source identity and support hash, plus an
    independently verified, hash-bound provenance attestation. This function
    checks that the attestation is present and internally bound; it does not
    authenticate the verifier or receipt. Without the external attestation the
    result remains UNKNOWN.
    """
    expected = evidence.expected_source_identities
    if not isinstance(expected, Mapping):
        expected_identities: Mapping[str, str] | None = None
    else:
        expected_identities = expected

    raw_intervals = {
        "event": evidence.event,
        "received": evidence.received,
        "ingested": evidence.ingested,
        "availability": evidence.availability,
        "durability": evidence.durability,
        "cutoff": evidence.cutoff,
    }
    intervals: dict[str, UtcInterval | None] = {}
    reasons: set[str] = set()
    for role, interval in raw_intervals.items():
        if interval is not None and not isinstance(interval, UtcInterval):
            reasons.add(f"{role.upper()}_INTERVAL_UNSUPPORTED_OR_INVALID")
            intervals[role] = None
        else:
            intervals[role] = interval

    identity_reasons, identity_failed = _identity_reasons(evidence.identity, expected_identities)
    reasons.update(identity_reasons)
    base_result = evaluate_causal_intervals(
        availability=intervals["availability"],
        cutoff=intervals["cutoff"],
        event=intervals["event"],
        delta_phys_ns=evidence.delta_phys_ns,
        expected_source_identities=expected_identities,
        clock_discontinuities=evidence.clock_discontinuities,
        clock_measurement_monotonic_ns=evidence.clock_measurement_monotonic_ns,
        evaluated_at_monotonic_ns=evidence.evaluated_at_monotonic_ns,
        max_clock_measurement_age_ns=evidence.max_clock_measurement_age_ns,
        clock_measurement_domain_identity=evidence.clock_measurement_domain_identity,
        evaluation_monotonic_domain_identity=evidence.evaluation_monotonic_domain_identity,
    )
    reasons.update(base_result.reasons)
    failed = identity_failed or base_result.status is IntervalConstraintStatus.FAIL
    unknown = base_result.status is IntervalConstraintStatus.UNKNOWN

    for role in ("received", "ingested", "durability"):
        local_reasons, local_failed, local_unknown = _extra_interval_reasons(
            role, intervals[role], expected_identities
        )
        reasons.update(local_reasons)
        failed = failed or local_failed
        unknown = unknown or local_unknown

    support_provenance = evidence.support_provenance
    if not isinstance(support_provenance, Mapping):
        support_provenance = None
    for role, interval in intervals.items():
        provenance_reasons, provenance_failed = _support_provenance_reasons(
            role, interval, support_provenance
        )
        reasons.update(provenance_reasons)
        failed = failed or provenance_failed
        unknown = unknown or (bool(provenance_reasons) and not provenance_failed)

    for earlier_role, later_role in (
        ("event", "received"),
        ("received", "ingested"),
        ("ingested", "availability"),
        ("availability", "durability"),
    ):
        reason, contradiction = _ordering_result(
            earlier_role,
            intervals[earlier_role],
            later_role,
            intervals[later_role],
        )
        if reason is not None:
            reasons.add(reason)
            if contradiction:
                failed = True
            else:
                unknown = True

    durability = evidence.durability
    if not isinstance(durability, UtcInterval):
        durability = None
    cutoff = intervals["cutoff"]
    if _interval_is_supported(durability) and _interval_is_supported(cutoff):
        assert durability is not None and durability.upper_utc_ns is not None
        assert cutoff is not None and cutoff.lower_utc_ns is not None
        if durability.upper_utc_ns > cutoff.lower_utc_ns:
            reasons.add("DURABILITY_NOT_BEFORE_CUTOFF_LOWER_BOUND")
            failed = True

    status = (
        CausalIntervalDiagnosticStatus.FAIL
        if failed
        else CausalIntervalDiagnosticStatus.UNKNOWN
        if unknown or reasons
        else CausalIntervalDiagnosticStatus.PASS
    )
    return CausalIntervalDiagnosticResult(
        status=status,
        reasons=tuple(sorted(reasons)),
        identity=evidence.identity,
        interval_supports=tuple(
            provenance
            for role in intervals
            if support_provenance is not None
            and isinstance(
                provenance := support_provenance.get(role), CausalIntervalSupportProvenance
            )
        ),
    )
