"""Bounded local UTC/monotonic observations and fail-closed interval checks.

This module records clock behavior under test. It does not synchronize the host,
establish UTC accuracy, or qualify a market reference by itself.
"""

from __future__ import annotations

import ctypes
import hashlib
import os
import platform
import re
import sys
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from pathlib import Path
from typing import Any

from ov1.market.data import canonical_json

_FILETIME_UNIX_EPOCH_TICKS = 116_444_736_000_000_000
_SHA256_PATTERN = re.compile(r"^[0-9a-f]{64}$")
_MAX_PROBE_NS = 30_000_000_000
_MAX_SAMPLE_COUNT = 301


class _FileTime(ctypes.Structure):
    _fields_ = [("low", ctypes.c_uint32), ("high", ctypes.c_uint32)]


def _load_precise_filetime_api() -> Callable[[Any], None] | None:
    if os.name != "nt":
        return None
    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        function = kernel32.GetSystemTimePreciseAsFileTime
        function.argtypes = [ctypes.POINTER(_FileTime)]
        function.restype = None
    except (AttributeError, OSError):
        return None
    return function


_PRECISE_FILETIME_API = _load_precise_filetime_api()


def _wall_clock_metadata() -> tuple[str, int | None, int]:
    if _PRECISE_FILETIME_API is not None:
        # FILETIME stores values in 100 ns units; this is representation granularity,
        # not a measured effective resolution or UTC accuracy bound.
        return "GetSystemTimePreciseAsFileTime", None, 100
    info = time.get_clock_info("time")
    return info.implementation, max(1, round(info.resolution * 1_000_000_000)), 1


def _read_utc_wall_ns() -> int:
    if _PRECISE_FILETIME_API is None:
        return time.time_ns()
    value = _FileTime()
    _PRECISE_FILETIME_API(ctypes.byref(value))
    ticks = (int(value.high) << 32) | int(value.low)
    return (ticks - _FILETIME_UNIX_EPOCH_TICKS) * 100


def _utc_iso_from_unix_ns(value: int) -> str:
    seconds, nanoseconds = divmod(value, 1_000_000_000)
    stamp = datetime.fromtimestamp(seconds, UTC) + timedelta(microseconds=nanoseconds // 1_000)
    return stamp.isoformat(timespec="microseconds").replace("+00:00", "Z")


@dataclass(frozen=True, slots=True)
class ClockPairSample:
    wall_utc_ns: int
    monotonic_before_ns: int
    monotonic_after_ns: int
    wall_source_identity: str
    monotonic_source_identity: str
    wall_reported_resolution_ns: int | None
    wall_representation_quantum_ns: int
    monotonic_resolution_ns: int

    def __post_init__(self) -> None:
        for name in (
            "wall_utc_ns",
            "monotonic_before_ns",
            "monotonic_after_ns",
            "wall_representation_quantum_ns",
            "monotonic_resolution_ns",
        ):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int):
                raise ValueError(f"{name} must be an integer")
        if self.wall_reported_resolution_ns is not None and (
            isinstance(self.wall_reported_resolution_ns, bool)
            or not isinstance(self.wall_reported_resolution_ns, int)
            or self.wall_reported_resolution_ns <= 0
        ):
            raise ValueError("wall_reported_resolution_ns must be positive or unknown")
        if self.monotonic_before_ns < 0 or self.monotonic_after_ns < self.monotonic_before_ns:
            raise ValueError("monotonic sampling bracket is invalid")
        if self.wall_representation_quantum_ns <= 0 or self.monotonic_resolution_ns <= 0:
            raise ValueError("representation quantum and monotonic resolution must be positive")
        if (
            not isinstance(self.wall_source_identity, str)
            or not self.wall_source_identity
            or not isinstance(self.monotonic_source_identity, str)
            or not self.monotonic_source_identity
        ):
            raise ValueError("clock source identities are required")

    @property
    def monotonic_midpoint_ns(self) -> int:
        return (self.monotonic_before_ns + self.monotonic_after_ns) // 2

    def to_dict(self) -> dict[str, Any]:
        return {
            "wall_utc_ns": self.wall_utc_ns,
            "wall_utc": _utc_iso_from_unix_ns(self.wall_utc_ns),
            "monotonic_before_ns": self.monotonic_before_ns,
            "monotonic_after_ns": self.monotonic_after_ns,
            "monotonic_bracket_width_ns": self.monotonic_after_ns - self.monotonic_before_ns,
            "wall_source_identity": self.wall_source_identity,
            "monotonic_source_identity": self.monotonic_source_identity,
            "wall_reported_resolution_ns": self.wall_reported_resolution_ns,
            "wall_representation_quantum_ns": self.wall_representation_quantum_ns,
            "monotonic_resolution_ns": self.monotonic_resolution_ns,
        }


def sample_local_clock_pair(
    *,
    wall_clock_ns: Callable[[], int] | None = None,
    monotonic_clock_ns: Callable[[], int] | None = None,
    wall_source_identity: str | None = None,
    monotonic_source_identity: str | None = None,
    wall_reported_resolution_ns: int | None = None,
    wall_representation_quantum_ns: int | None = None,
    monotonic_resolution_ns: int | None = None,
) -> ClockPairSample:
    """Read local UTC inside a high-resolution monotonic sampling bracket."""
    wall_identity, reported_wall_resolution_ns, wall_quantum_ns = _wall_clock_metadata()
    monotonic_info = time.get_clock_info("perf_counter")
    wall_reader = wall_clock_ns or _read_utc_wall_ns
    monotonic_reader = monotonic_clock_ns or time.perf_counter_ns
    before = monotonic_reader()
    wall = wall_reader()
    after = monotonic_reader()
    return ClockPairSample(
        wall_utc_ns=wall,
        monotonic_before_ns=before,
        monotonic_after_ns=after,
        wall_source_identity=wall_source_identity or wall_identity,
        monotonic_source_identity=monotonic_source_identity or monotonic_info.implementation,
        wall_reported_resolution_ns=(
            reported_wall_resolution_ns
            if wall_reported_resolution_ns is None
            else wall_reported_resolution_ns
        ),
        wall_representation_quantum_ns=(wall_representation_quantum_ns or wall_quantum_ns),
        monotonic_resolution_ns=monotonic_resolution_ns
        or max(1, round(monotonic_info.resolution * 1_000_000_000)),
    )


def detect_clock_discontinuities(
    samples: Sequence[ClockPairSample],
) -> tuple[dict[str, Any], ...]:
    """Report observable clock anomalies without asserting their cause or UTC error."""
    findings: list[dict[str, Any]] = []
    for index, current in enumerate(samples):
        if index == 0:
            continue
        previous = samples[index - 1]
        if (
            current.wall_source_identity != previous.wall_source_identity
            or current.monotonic_source_identity != previous.monotonic_source_identity
            or current.wall_reported_resolution_ns != previous.wall_reported_resolution_ns
            or current.wall_representation_quantum_ns != previous.wall_representation_quantum_ns
            or current.monotonic_resolution_ns != previous.monotonic_resolution_ns
        ):
            findings.append({"after_sample": index, "kind": "SOURCE_IDENTITY_CHANGED"})
        if current.monotonic_midpoint_ns <= previous.monotonic_midpoint_ns:
            findings.append({"after_sample": index, "kind": "MONOTONIC_ORDERING_FAILURE"})
            continue
        wall_delta_ns = current.wall_utc_ns - previous.wall_utc_ns
        if wall_delta_ns < 0:
            findings.append(
                {
                    "after_sample": index,
                    "kind": "WALL_CLOCK_MOVED_BACKWARD",
                    "wall_delta_ns": wall_delta_ns,
                }
            )
        possible_monotonic_min_ns = current.monotonic_before_ns - previous.monotonic_after_ns
        possible_monotonic_max_ns = current.monotonic_after_ns - previous.monotonic_before_ns
        previous_allowance_ns = (
            previous.wall_reported_resolution_ns or previous.wall_representation_quantum_ns
        )
        current_allowance_ns = (
            current.wall_reported_resolution_ns or current.wall_representation_quantum_ns
        )
        # This representation-based allowance is only a diagnostic tolerance;
        # effective wall-clock resolution and UTC error remain unknown.
        wall_delta_diagnostic_tolerance_ns = previous_allowance_ns + current_allowance_ns
        if (
            wall_delta_ns < possible_monotonic_min_ns - wall_delta_diagnostic_tolerance_ns
            or wall_delta_ns > possible_monotonic_max_ns + wall_delta_diagnostic_tolerance_ns
        ):
            findings.append(
                {
                    "after_sample": index,
                    "kind": "WALL_MONOTONIC_DIVERGENCE",
                    "wall_delta_ns": wall_delta_ns,
                    "monotonic_elapsed_min_ns": possible_monotonic_min_ns,
                    "monotonic_elapsed_max_ns": possible_monotonic_max_ns,
                }
            )
    return tuple(findings)


def _sample_pair_payload(sample: ClockPairSample) -> dict[str, Any]:
    return sample.to_dict()


def _seal_evidence(payload: dict[str, Any]) -> dict[str, Any]:
    digest = hashlib.sha256(canonical_json(payload).encode("utf-8")).hexdigest()
    return {**payload, "sha256": digest}


def collect_local_clock_evidence(
    *,
    sample_count: int = 11,
    interval_ms: int = 100,
) -> dict[str, Any]:
    """Collect a bounded foreground-only local clock sample series (maximum 30s)."""
    if isinstance(sample_count, bool) or not isinstance(sample_count, int):
        raise ValueError("sample_count must be an integer")
    if not 2 <= sample_count <= _MAX_SAMPLE_COUNT:
        raise ValueError(f"sample_count must be between 2 and {_MAX_SAMPLE_COUNT}")
    if isinstance(interval_ms, bool) or not isinstance(interval_ms, int) or interval_ms <= 0:
        raise ValueError("interval_ms must be a positive integer")
    configured_duration_ns = (sample_count - 1) * interval_ms * 1_000_000
    if configured_duration_ns > _MAX_PROBE_NS:
        raise ValueError("configured local clock probe exceeds 30 seconds")

    pairs: list[ClockPairSample] = []
    deadline_ns = time.perf_counter_ns() + _MAX_PROBE_NS
    for index in range(sample_count):
        if time.perf_counter_ns() >= deadline_ns:
            raise TimeoutError("local clock probe exceeded its 30-second elapsed-time budget")
        pairs.append(sample_local_clock_pair())
        if time.perf_counter_ns() > deadline_ns:
            raise TimeoutError("local clock probe exceeded its 30-second elapsed-time budget")
        if index + 1 < sample_count:
            remaining_ns = deadline_ns - time.perf_counter_ns()
            if remaining_ns <= 0:
                raise TimeoutError("local clock probe exceeded its 30-second elapsed-time budget")
            time.sleep(min(interval_ms / 1_000, remaining_ns / 1_000_000_000))

    first_midpoint = pairs[0].monotonic_midpoint_ns
    last_midpoint = pairs[-1].monotonic_midpoint_ns
    payload: dict[str, Any] = {
        "schema_version": "ov1.local_time_evidence.v2",
        "purpose": "Local wall/monotonic timing diagnostics; not an absolute UTC accuracy claim.",
        "platform": platform.platform(),
        "python_version": sys.version.split()[0],
        "clock_error_bound": "UNKNOWN",
        "sources": {
            "wall_utc": {
                "identity": pairs[0].wall_source_identity,
                "reported_resolution_ns": pairs[0].wall_reported_resolution_ns,
                "representation_quantum_ns": pairs[0].wall_representation_quantum_ns,
            },
            "monotonic": {
                "identity": pairs[0].monotonic_source_identity,
                "resolution_ns": pairs[0].monotonic_resolution_ns,
            },
        },
        "measurement": {
            "sample_count": len(pairs),
            "configured_interval_ms": interval_ms,
            "configured_duration_ns": configured_duration_ns,
            "observed_monotonic_elapsed_ns": last_midpoint - first_midpoint,
        },
        "discontinuities": list(detect_clock_discontinuities(pairs)),
        "samples": [_sample_pair_payload(sample) for sample in pairs],
        "limitations": [
            "The wall clock is the clock under observation, not an independent UTC authority.",
            "Reported resolution and representation quantum do not establish "
            "absolute UTC accuracy.",
            "No system clock adjustment history or bounded UTC error interval is provided.",
            "Wall/monotonic divergence is diagnostic and does not identify its cause.",
            "The elapsed-time deadline is checked between samples. OS suspension or a stalled "
            "clock API can still exceed the budget.",
        ],
    }
    return _seal_evidence(payload)


def verify_local_clock_evidence(evidence: Mapping[str, Any]) -> bool:
    """Verify the payload self-hash and its paired-sample ordering and source identity."""
    supplied_hash = evidence.get("sha256")
    if not isinstance(supplied_hash, str) or not _SHA256_PATTERN.fullmatch(supplied_hash):
        return False
    payload = {key: value for key, value in evidence.items() if key != "sha256"}
    expected_hash = hashlib.sha256(canonical_json(payload).encode("utf-8")).hexdigest()
    if supplied_hash != expected_hash or evidence.get("schema_version") != (
        "ov1.local_time_evidence.v2"
    ):
        return False
    raw_samples = evidence.get("samples")
    if not isinstance(raw_samples, list) or not 2 <= len(raw_samples) <= _MAX_SAMPLE_COUNT:
        return False
    try:
        samples = tuple(
            ClockPairSample(
                wall_utc_ns=item["wall_utc_ns"],
                monotonic_before_ns=item["monotonic_before_ns"],
                monotonic_after_ns=item["monotonic_after_ns"],
                wall_source_identity=item["wall_source_identity"],
                monotonic_source_identity=item["monotonic_source_identity"],
                wall_reported_resolution_ns=item["wall_reported_resolution_ns"],
                wall_representation_quantum_ns=item["wall_representation_quantum_ns"],
                monotonic_resolution_ns=item["monotonic_resolution_ns"],
            )
            for item in raw_samples
            if isinstance(item, dict)
        )
    except (KeyError, TypeError, ValueError):
        return False
    if len(samples) != len(raw_samples):
        return False
    measurement = evidence.get("measurement")
    sources = evidence.get("sources")
    if not isinstance(measurement, dict) or not isinstance(sources, dict):
        return False
    recorded_sample_count = measurement.get("sample_count")
    if (
        isinstance(recorded_sample_count, bool)
        or not isinstance(recorded_sample_count, int)
        or recorded_sample_count != len(samples)
    ):
        return False
    interval_ms = measurement.get("configured_interval_ms")
    if isinstance(interval_ms, bool) or not isinstance(interval_ms, int) or interval_ms <= 0:
        return False
    configured_duration_ns = (len(samples) - 1) * interval_ms * 1_000_000
    observed_elapsed_ns = measurement.get("observed_monotonic_elapsed_ns")
    if (
        configured_duration_ns > _MAX_PROBE_NS
        or measurement.get("configured_duration_ns") != configured_duration_ns
        or isinstance(observed_elapsed_ns, bool)
        or not isinstance(observed_elapsed_ns, int)
        or not 0 <= observed_elapsed_ns <= _MAX_PROBE_NS
        or observed_elapsed_ns
        != samples[-1].monotonic_midpoint_ns - samples[0].monotonic_midpoint_ns
    ):
        return False
    first_sample = samples[0]
    wall_source = sources.get("wall_utc")
    monotonic_source = sources.get("monotonic")
    if not isinstance(wall_source, dict) or not isinstance(monotonic_source, dict):
        return False
    if (
        wall_source.get("identity") != first_sample.wall_source_identity
        or wall_source.get("reported_resolution_ns") != first_sample.wall_reported_resolution_ns
        or wall_source.get("representation_quantum_ns")
        != first_sample.wall_representation_quantum_ns
        or monotonic_source.get("identity") != first_sample.monotonic_source_identity
        or monotonic_source.get("resolution_ns") != first_sample.monotonic_resolution_ns
    ):
        return False
    for raw_sample, sample in zip(raw_samples, samples, strict=True):
        if (
            raw_sample.get("wall_utc") != _utc_iso_from_unix_ns(sample.wall_utc_ns)
            or raw_sample.get("monotonic_bracket_width_ns")
            != sample.monotonic_after_ns - sample.monotonic_before_ns
        ):
            return False
    if list(detect_clock_discontinuities(samples)) != evidence.get("discontinuities"):
        return False
    return evidence.get("clock_error_bound") == "UNKNOWN"


def write_local_clock_evidence(path: Path, evidence: Mapping[str, Any]) -> str:
    """Create and fsync a new self-hashed evidence file without overwriting prior evidence."""
    if not verify_local_clock_evidence(evidence):
        raise ValueError("local clock evidence failed self-hash or semantic validation")
    path.parent.mkdir(parents=True, exist_ok=True)
    data = (canonical_json(dict(evidence)) + "\n").encode("utf-8")
    digest = hashlib.sha256(data).hexdigest()
    with path.open("xb") as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())
    return digest


class IntervalConstraintStatus(StrEnum):
    PASS = "INTERVAL_CONSTRAINTS_PASS"
    FAIL = "INTERVAL_CONSTRAINTS_FAIL"
    UNKNOWN = "INTERVAL_CONSTRAINTS_UNKNOWN"


@dataclass(frozen=True, slots=True)
class UtcInterval:
    lower_utc_ns: int | None
    upper_utc_ns: int | None
    source_identity: str | None
    support_sha256: str | None


@dataclass(frozen=True, slots=True)
class IntervalConstraintResult:
    status: IntervalConstraintStatus
    reasons: tuple[str, ...]


def evaluate_causal_intervals(
    *,
    availability: UtcInterval | None,
    cutoff: UtcInterval | None,
    event: UtcInterval | None,
    delta_phys_ns: int | None,
    expected_source_identities: Mapping[str, str] | None,
    clock_discontinuities: Sequence[Mapping[str, Any]] | None,
    clock_measurement_monotonic_ns: int | None,
    evaluated_at_monotonic_ns: int | None,
    max_clock_measurement_age_ns: int | None,
    clock_measurement_domain_identity: str | None,
    evaluation_monotonic_domain_identity: str | None,
) -> IntervalConstraintResult:
    """Check M035's conservative inequalities; this is not source admission.

    The caller must independently verify that each interval's supporting evidence
    actually justifies its bounds and identity. Unknown evidence fails closed.
    """
    intervals = {"availability": availability, "cutoff": cutoff, "event": event}
    reasons: list[str] = []
    for role, interval in intervals.items():
        if interval is None:
            reasons.append(f"{role.upper()}_INTERVAL_UNKNOWN")
            continue
        if (
            isinstance(interval.lower_utc_ns, bool)
            or not isinstance(interval.lower_utc_ns, int)
            or isinstance(interval.upper_utc_ns, bool)
            or not isinstance(interval.upper_utc_ns, int)
            or interval.lower_utc_ns > interval.upper_utc_ns
            or not isinstance(interval.source_identity, str)
            or not interval.source_identity
            or not isinstance(interval.support_sha256, str)
            or not _SHA256_PATTERN.fullmatch(interval.support_sha256)
        ):
            reasons.append(f"{role.upper()}_INTERVAL_UNSUPPORTED_OR_INVALID")

    if expected_source_identities is None:
        reasons.append("EXPECTED_SOURCE_IDENTITIES_UNKNOWN")
    else:
        for role, interval in intervals.items():
            expected_identity = expected_source_identities.get(role)
            if not isinstance(expected_identity, str) or not expected_identity:
                reasons.append(f"{role.upper()}_EXPECTED_SOURCE_IDENTITY_UNKNOWN")
            elif interval is not None and interval.source_identity != expected_identity:
                reasons.append(f"{role.upper()}_SOURCE_IDENTITY_MISMATCH")

    if delta_phys_ns is None:
        reasons.append("DELTA_PHYS_UNKNOWN")
    elif isinstance(delta_phys_ns, bool) or not isinstance(delta_phys_ns, int) or delta_phys_ns < 0:
        reasons.append("DELTA_PHYS_INVALID")

    if clock_discontinuities is None:
        reasons.append("CLOCK_DISCONTINUITY_EVIDENCE_UNKNOWN")
    elif clock_discontinuities:
        reasons.append("CLOCK_DISCONTINUITY_OBSERVED")

    age_inputs = (
        clock_measurement_monotonic_ns,
        evaluated_at_monotonic_ns,
        max_clock_measurement_age_ns,
    )
    if any(value is None for value in age_inputs):
        reasons.append("CLOCK_MEASUREMENT_FRESHNESS_UNKNOWN")
    elif any(isinstance(value, bool) or not isinstance(value, int) for value in age_inputs):
        reasons.append("CLOCK_MEASUREMENT_FRESHNESS_INVALID")
    else:
        assert clock_measurement_monotonic_ns is not None
        assert evaluated_at_monotonic_ns is not None
        assert max_clock_measurement_age_ns is not None
        age_ns = evaluated_at_monotonic_ns - clock_measurement_monotonic_ns
        if age_ns < 0 or max_clock_measurement_age_ns < 0:
            reasons.append("CLOCK_MEASUREMENT_MONOTONIC_ORDER_INVALID")
        elif age_ns > max_clock_measurement_age_ns:
            reasons.append("CLOCK_MEASUREMENT_STALE")
    if (
        not isinstance(clock_measurement_domain_identity, str)
        or not clock_measurement_domain_identity
        or not isinstance(evaluation_monotonic_domain_identity, str)
        or not evaluation_monotonic_domain_identity
    ):
        reasons.append("MONOTONIC_DOMAIN_IDENTITY_UNKNOWN")
    elif clock_measurement_domain_identity != evaluation_monotonic_domain_identity:
        reasons.append("MONOTONIC_DOMAIN_IDENTITY_MISMATCH")

    if reasons:
        hard_fail = any(
            reason.endswith("MISMATCH")
            or reason
            in {
                "CLOCK_DISCONTINUITY_OBSERVED",
                "CLOCK_MEASUREMENT_MONOTONIC_ORDER_INVALID",
                "CLOCK_MEASUREMENT_STALE",
                "MONOTONIC_DOMAIN_IDENTITY_MISMATCH",
                "DELTA_PHYS_INVALID",
            }
            for reason in reasons
        )
        status = IntervalConstraintStatus.FAIL if hard_fail else IntervalConstraintStatus.UNKNOWN
        return IntervalConstraintResult(status, tuple(sorted(set(reasons))))

    assert availability is not None and availability.lower_utc_ns is not None
    assert availability.upper_utc_ns is not None
    assert cutoff is not None
    assert cutoff.lower_utc_ns is not None and cutoff.upper_utc_ns is not None
    assert event is not None and event.lower_utc_ns is not None and event.upper_utc_ns is not None
    assert delta_phys_ns is not None
    inequalities: list[str] = []
    if availability.upper_utc_ns > cutoff.lower_utc_ns:
        inequalities.append("AVAILABILITY_NOT_BEFORE_CUTOFF_LOWER_BOUND")
    if event.upper_utc_ns > availability.lower_utc_ns:
        inequalities.append("EVENT_NOT_BEFORE_AVAILABILITY_LOWER_BOUND")
    if cutoff.upper_utc_ns - event.lower_utc_ns > delta_phys_ns:
        inequalities.append("EVENT_OLDER_THAN_DELTA_PHYS")
    if inequalities:
        return IntervalConstraintResult(IntervalConstraintStatus.FAIL, tuple(sorted(inequalities)))
    return IntervalConstraintResult(IntervalConstraintStatus.PASS, ())
