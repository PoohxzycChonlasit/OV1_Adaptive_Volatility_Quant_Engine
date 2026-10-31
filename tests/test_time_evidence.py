from __future__ import annotations

import hashlib
import json
import unittest
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator, FormatChecker  # type: ignore[import-untyped]

from ov1.market.data import canonical_json
from ov1.market.time_evidence import (
    ClockPairSample,
    IntervalConstraintStatus,
    UtcInterval,
    collect_local_clock_evidence,
    detect_clock_discontinuities,
    evaluate_causal_intervals,
    sample_local_clock_pair,
    verify_local_clock_evidence,
)

_SUPPORT = "a" * 64
_IDENTITIES = {
    "availability": "ov1.local.precise-wall-clock",
    "cutoff": "owner.registered-cutoff-clock",
    "event": "deribit.btc_usdc.index.timestamp",
}


def _interval(
    lower: int = 200,
    upper: int = 220,
    *,
    role: str = "availability",
    source_identity: str | None = None,
    support_sha256: str | None = _SUPPORT,
) -> UtcInterval:
    return UtcInterval(
        lower,
        upper,
        source_identity or _IDENTITIES[role],
        support_sha256,
    )


def _valid_kwargs() -> dict[str, Any]:
    return {
        "availability": _interval(200, 220),
        "cutoff": _interval(230, 240, role="cutoff"),
        "event": _interval(100, 120, role="event"),
        "delta_phys_ns": 150,
        "expected_source_identities": _IDENTITIES,
        "clock_discontinuities": (),
        "clock_measurement_monotonic_ns": 1_000,
        "evaluated_at_monotonic_ns": 1_050,
        "max_clock_measurement_age_ns": 100,
        "clock_measurement_domain_identity": "synthetic-qpc-domain",
        "evaluation_monotonic_domain_identity": "synthetic-qpc-domain",
    }


def _sample(
    wall: int,
    before: int,
    after: int,
    *,
    wall_source: str = "wall-A",
    monotonic_source: str = "qpc-A",
) -> ClockPairSample:
    return ClockPairSample(
        wall_utc_ns=wall,
        monotonic_before_ns=before,
        monotonic_after_ns=after,
        wall_source_identity=wall_source,
        monotonic_source_identity=monotonic_source,
        wall_reported_resolution_ns=None,
        wall_representation_quantum_ns=1,
        monotonic_resolution_ns=1,
    )


def _synthetic_evidence() -> dict[str, Any]:
    samples = [
        _sample(1_000_000_000, 100, 110).to_dict(),
        _sample(1_000_000_100, 200, 210).to_dict(),
    ]
    payload: dict[str, Any] = {
        "schema_version": "ov1.local_time_evidence.v2",
        "purpose": "Synthetic test fixture only.",
        "platform": "synthetic",
        "python_version": "3.12-test",
        "clock_error_bound": "UNKNOWN",
        "sources": {
            "wall_utc": {
                "identity": "wall-A",
                "reported_resolution_ns": None,
                "representation_quantum_ns": 1,
            },
            "monotonic": {"identity": "qpc-A", "resolution_ns": 1},
        },
        "measurement": {
            "sample_count": 2,
            "configured_interval_ms": 1,
            "configured_duration_ns": 1_000_000,
            "observed_monotonic_elapsed_ns": 100,
        },
        "discontinuities": [],
        "samples": samples,
        "limitations": ["Synthetic values are not real clock evidence."],
    }
    payload["sha256"] = hashlib.sha256(canonical_json(payload).encode("utf-8")).hexdigest()
    return payload


class LocalTimeEvidenceTests(unittest.TestCase):
    def test_local_clock_pair_records_wall_read_inside_monotonic_bracket(self) -> None:
        monotonic_values = iter((10, 20))
        sample = sample_local_clock_pair(
            wall_clock_ns=lambda: 1_000,
            monotonic_clock_ns=lambda: next(monotonic_values),
            wall_source_identity="synthetic-wall",
            monotonic_source_identity="synthetic-qpc",
            wall_reported_resolution_ns=None,
            wall_representation_quantum_ns=100,
            monotonic_resolution_ns=10,
        )
        self.assertEqual(sample.wall_utc_ns, 1_000)
        self.assertEqual((sample.monotonic_before_ns, sample.monotonic_after_ns), (10, 20))
        self.assertEqual(sample.to_dict()["monotonic_bracket_width_ns"], 10)

    def test_backward_wall_movement_is_reported(self) -> None:
        findings = detect_clock_discontinuities((_sample(1_000, 0, 10), _sample(900, 100, 110)))
        self.assertIn("WALL_CLOCK_MOVED_BACKWARD", {item["kind"] for item in findings})

    def test_forward_utc_step_is_reported_as_wall_monotonic_divergence(self) -> None:
        findings = detect_clock_discontinuities(
            (_sample(1_000, 0, 10), _sample(1_000_000_000, 100, 110))
        )
        self.assertIn("WALL_MONOTONIC_DIVERGENCE", {item["kind"] for item in findings})

    def test_nonincreasing_monotonic_midpoint_is_reported(self) -> None:
        findings = detect_clock_discontinuities((_sample(1_000, 100, 110), _sample(1_100, 90, 100)))
        self.assertIn("MONOTONIC_ORDERING_FAILURE", {item["kind"] for item in findings})

    def test_clock_source_identity_change_is_reported(self) -> None:
        findings = detect_clock_discontinuities(
            (_sample(1_000, 0, 10), _sample(1_100, 100, 110, wall_source="wall-B"))
        )
        self.assertIn("SOURCE_IDENTITY_CHANGED", {item["kind"] for item in findings})

    def test_local_evidence_is_self_hashed_and_keeps_utc_bound_unknown(self) -> None:
        evidence = _synthetic_evidence()
        self.assertEqual(evidence["clock_error_bound"], "UNKNOWN")
        self.assertTrue(verify_local_clock_evidence(evidence))
        tampered = {**evidence, "clock_error_bound": "0"}
        self.assertFalse(verify_local_clock_evidence(tampered))

    def test_local_evidence_reconciles_derived_bracket_fields(self) -> None:
        evidence = _synthetic_evidence()
        tampered = {**evidence, "samples": [dict(row) for row in evidence["samples"]]}
        tampered["samples"][0]["monotonic_bracket_width_ns"] += 1
        payload = {key: value for key, value in tampered.items() if key != "sha256"}
        tampered["sha256"] = hashlib.sha256(canonical_json(payload).encode("utf-8")).hexdigest()
        self.assertFalse(verify_local_clock_evidence(tampered))

    def test_local_evidence_rejects_sample_count_above_bounded_limit(self) -> None:
        evidence = _synthetic_evidence()
        samples = tuple(
            _sample(
                1_000_000_000 + index * 1_000_000,
                index * 1_000_000,
                index * 1_000_000 + 10,
            )
            for index in range(302)
        )
        evidence["samples"] = [sample.to_dict() for sample in samples]
        evidence["measurement"] = {
            "sample_count": len(samples),
            "configured_interval_ms": 1,
            "configured_duration_ns": (len(samples) - 1) * 1_000_000,
            "observed_monotonic_elapsed_ns": (
                samples[-1].monotonic_midpoint_ns - samples[0].monotonic_midpoint_ns
            ),
        }
        evidence["discontinuities"] = list(detect_clock_discontinuities(samples))
        evidence.pop("sha256")
        evidence["sha256"] = hashlib.sha256(canonical_json(evidence).encode("utf-8")).hexdigest()

        self.assertFalse(verify_local_clock_evidence(evidence))

    def test_local_evidence_rejects_observed_runtime_above_budget(self) -> None:
        evidence = _synthetic_evidence()
        samples = (
            _sample(1_000_000_000, 0, 10),
            _sample(32_000_000_000, 31_000_000_000, 31_000_000_010),
        )
        evidence["samples"] = [sample.to_dict() for sample in samples]
        evidence["measurement"]["observed_monotonic_elapsed_ns"] = (
            samples[-1].monotonic_midpoint_ns - samples[0].monotonic_midpoint_ns
        )
        evidence["discontinuities"] = list(detect_clock_discontinuities(samples))
        evidence.pop("sha256")
        evidence["sha256"] = hashlib.sha256(canonical_json(evidence).encode("utf-8")).hexdigest()

        self.assertFalse(verify_local_clock_evidence(evidence))

    def test_probe_duration_is_bounded(self) -> None:
        with self.assertRaises(ValueError):
            collect_local_clock_evidence(sample_count=301, interval_ms=101)

    def test_sidecar_matches_draft_2020_12_schema(self) -> None:
        evidence = _synthetic_evidence()
        root = Path(__file__).resolve().parents[1]
        schema = json.loads((root / "schemas" / "ov1_local_time_evidence.schema.json").read_text())
        Draft202012Validator.check_schema(schema)
        Draft202012Validator(schema, format_checker=FormatChecker()).validate(evidence)


class CausalIntervalEvaluationTests(unittest.TestCase):
    def test_valid_bounded_synthetic_case_passes_constraints_only(self) -> None:
        result = evaluate_causal_intervals(**_valid_kwargs())
        self.assertEqual(result.status, IntervalConstraintStatus.PASS)
        self.assertEqual(result.reasons, ())

    def test_availability_interval_crossing_cutoff_fails(self) -> None:
        values = _valid_kwargs()
        values["availability"] = _interval(200, 235)
        result = evaluate_causal_intervals(**values)
        self.assertEqual(result.status, IntervalConstraintStatus.FAIL)
        self.assertIn("AVAILABILITY_NOT_BEFORE_CUTOFF_LOWER_BOUND", result.reasons)

    def test_event_newer_than_availability_fails(self) -> None:
        values = _valid_kwargs()
        values["event"] = _interval(205, 215, role="event")
        result = evaluate_causal_intervals(**values)
        self.assertEqual(result.status, IntervalConstraintStatus.FAIL)
        self.assertIn("EVENT_NOT_BEFORE_AVAILABILITY_LOWER_BOUND", result.reasons)

    def test_stale_source_event_fails(self) -> None:
        values = _valid_kwargs()
        values["event"] = _interval(70, 80, role="event")
        result = evaluate_causal_intervals(**values)
        self.assertEqual(result.status, IntervalConstraintStatus.FAIL)
        self.assertIn("EVENT_OLDER_THAN_DELTA_PHYS", result.reasons)

    def test_missing_uncertainty_interval_fails_closed_unknown(self) -> None:
        values = _valid_kwargs()
        values["availability"] = None
        result = evaluate_causal_intervals(**values)
        self.assertEqual(result.status, IntervalConstraintStatus.UNKNOWN)
        self.assertIn("AVAILABILITY_INTERVAL_UNKNOWN", result.reasons)

    def test_malformed_uncertainty_interval_fails_closed_unknown(self) -> None:
        values = _valid_kwargs()
        values["cutoff"] = UtcInterval(None, 240, _IDENTITIES["cutoff"], _SUPPORT)
        result = evaluate_causal_intervals(**values)
        self.assertEqual(result.status, IntervalConstraintStatus.UNKNOWN)
        self.assertIn("CUTOFF_INTERVAL_UNSUPPORTED_OR_INVALID", result.reasons)

    def test_source_identity_change_fails(self) -> None:
        values = _valid_kwargs()
        values["event"] = _interval(100, 120, role="event", source_identity="changed")
        result = evaluate_causal_intervals(**values)
        self.assertEqual(result.status, IntervalConstraintStatus.FAIL)
        self.assertIn("EVENT_SOURCE_IDENTITY_MISMATCH", result.reasons)

    def test_stale_clock_measurement_fails(self) -> None:
        values = _valid_kwargs()
        values["evaluated_at_monotonic_ns"] = 1_101
        result = evaluate_causal_intervals(**values)
        self.assertEqual(result.status, IntervalConstraintStatus.FAIL)
        self.assertIn("CLOCK_MEASUREMENT_STALE", result.reasons)

    def test_monotonic_measurement_domain_mismatch_fails(self) -> None:
        values = _valid_kwargs()
        values["evaluation_monotonic_domain_identity"] = "different-qpc-domain"
        result = evaluate_causal_intervals(**values)
        self.assertEqual(result.status, IntervalConstraintStatus.FAIL)
        self.assertIn("MONOTONIC_DOMAIN_IDENTITY_MISMATCH", result.reasons)

    def test_clock_step_evidence_fails_closed(self) -> None:
        values = _valid_kwargs()
        values["clock_discontinuities"] = ({"kind": "WALL_MONOTONIC_DIVERGENCE"},)
        result = evaluate_causal_intervals(**values)
        self.assertEqual(result.status, IntervalConstraintStatus.FAIL)
        self.assertIn("CLOCK_DISCONTINUITY_OBSERVED", result.reasons)

    def test_missing_delta_phys_remains_unknown(self) -> None:
        values = _valid_kwargs()
        values["delta_phys_ns"] = None
        result = evaluate_causal_intervals(**values)
        self.assertEqual(result.status, IntervalConstraintStatus.UNKNOWN)
        self.assertIn("DELTA_PHYS_UNKNOWN", result.reasons)

    def test_missing_clock_measurement_freshness_policy_is_unknown(self) -> None:
        values = _valid_kwargs()
        values["max_clock_measurement_age_ns"] = None
        result = evaluate_causal_intervals(**values)
        self.assertEqual(result.status, IntervalConstraintStatus.UNKNOWN)
        self.assertIn("CLOCK_MEASUREMENT_FRESHNESS_UNKNOWN", result.reasons)


if __name__ == "__main__":
    unittest.main()
