from __future__ import annotations

import unittest
from dataclasses import fields, replace
from typing import Any

from ov1.market.causal_interval_diagnostic import (
    CausalIntervalDiagnosticInput,
    CausalIntervalDiagnosticStatus,
    CausalIntervalSupportProvenance,
    CausalObservationIdentity,
    diagnose_causal_intervals,
)
from ov1.market.time_evidence import UtcInterval

_SUPPORT = "a" * 64
_IDENTITIES = {
    "event": "venue:deribit:btc_usdc:index",
    "received": "host:utc-wall-clock",
    "ingested": "host:utc-wall-clock",
    "availability": "host:utc-wall-clock",
    "durability": "host:utc-wall-clock",
    "cutoff": "independent:utc-authority",
}


def _interval(lower: int, upper: int, role: str) -> UtcInterval:
    return UtcInterval(lower, upper, _IDENTITIES[role], _SUPPORT)


def _verified_supports() -> dict[str, CausalIntervalSupportProvenance]:
    return {
        role: CausalIntervalSupportProvenance(
            role=role,
            source_identity=identity,
            support_sha256=_SUPPORT,
            independently_verified=True,
            verifier_identity="synthetic-test-verifier",
            verification_receipt_sha256="b" * 64,
        )
        for role, identity in _IDENTITIES.items()
    }


def _valid_evidence(**overrides: Any) -> CausalIntervalDiagnosticInput:
    values: dict[str, Any] = {
        "identity": CausalObservationIdentity(
            source_id=_IDENTITIES["event"], session_id="session-001", observation_id="row-001"
        ),
        "event": _interval(100, 100, "event"),
        "received": _interval(110, 110, "received"),
        "ingested": _interval(120, 120, "ingested"),
        "availability": _interval(130, 130, "availability"),
        "durability": _interval(140, 140, "durability"),
        "cutoff": _interval(200, 200, "cutoff"),
        "delta_phys_ns": 100,
        "expected_source_identities": _IDENTITIES,
        "support_provenance": _verified_supports(),
        "clock_discontinuities": (),
        "clock_measurement_monotonic_ns": 1_000,
        "evaluated_at_monotonic_ns": 1_010,
        "max_clock_measurement_age_ns": 100,
        "clock_measurement_domain_identity": "qpc-domain-1",
        "evaluation_monotonic_domain_identity": "qpc-domain-1",
    }
    values.update(overrides)
    return CausalIntervalDiagnosticInput(**values)


class CausalIntervalDiagnosticTests(unittest.TestCase):
    def test_valid_bounded_intervals_pass_as_diagnostic_only(self) -> None:
        result = diagnose_causal_intervals(_valid_evidence())
        self.assertEqual(result.status, CausalIntervalDiagnosticStatus.PASS)
        self.assertEqual(result.reasons, ())
        self.assertEqual(result.authority_scope, "DIAGNOSTIC_ONLY")
        self.assertEqual(result.identity, _valid_evidence().identity)

    def test_missing_clock_uncertainty_remains_unknown(self) -> None:
        result = diagnose_causal_intervals(_valid_evidence(clock_measurement_monotonic_ns=None))
        self.assertEqual(result.status, CausalIntervalDiagnosticStatus.UNKNOWN)
        self.assertIn("CLOCK_MEASUREMENT_FRESHNESS_UNKNOWN", result.reasons)

    def test_unknown_delta_phys_remains_unknown(self) -> None:
        result = diagnose_causal_intervals(_valid_evidence(delta_phys_ns=None))
        self.assertEqual(result.status, CausalIntervalDiagnosticStatus.UNKNOWN)
        self.assertIn("DELTA_PHYS_UNKNOWN", result.reasons)

    def test_missing_required_durability_remains_unknown(self) -> None:
        result = diagnose_causal_intervals(_valid_evidence(durability=None))
        self.assertEqual(result.status, CausalIntervalDiagnosticStatus.UNKNOWN)
        self.assertIn("DURABILITY_INTERVAL_UNKNOWN", result.reasons)

    def test_unauthenticated_support_remains_unknown(self) -> None:
        provenance = _verified_supports()
        provenance["event"] = replace(
            provenance["event"], independently_verified=False, verifier_identity=None
        )
        result = diagnose_causal_intervals(_valid_evidence(support_provenance=provenance))
        self.assertEqual(result.status, CausalIntervalDiagnosticStatus.UNKNOWN)
        self.assertIn("EVENT_SUPPORT_AUTHENTICATION_UNKNOWN", result.reasons)

    def test_missing_support_provenance_remains_unknown(self) -> None:
        result = diagnose_causal_intervals(_valid_evidence(support_provenance=None))
        self.assertEqual(result.status, CausalIntervalDiagnosticStatus.UNKNOWN)
        self.assertIn("EVENT_SUPPORT_AUTHENTICATION_UNKNOWN", result.reasons)

    def test_missing_observation_identity_remains_unknown(self) -> None:
        identity = CausalObservationIdentity(None, "session-001", "row-001")
        result = diagnose_causal_intervals(_valid_evidence(identity=identity))
        self.assertEqual(result.status, CausalIntervalDiagnosticStatus.UNKNOWN)
        self.assertIn("SOURCE_IDENTITY_UNKNOWN", result.reasons)

    def test_support_hash_must_match_verification_attestation(self) -> None:
        provenance = _verified_supports()
        provenance["event"] = replace(provenance["event"], support_sha256="c" * 64)
        result = diagnose_causal_intervals(_valid_evidence(support_provenance=provenance))
        self.assertEqual(result.status, CausalIntervalDiagnosticStatus.FAIL)
        self.assertIn("EVENT_SUPPORT_BINDING_MISMATCH", result.reasons)

    def test_post_cutoff_availability_fails(self) -> None:
        result = diagnose_causal_intervals(
            _valid_evidence(availability=_interval(201, 205, "availability"))
        )
        self.assertEqual(result.status, CausalIntervalDiagnosticStatus.FAIL)
        self.assertIn("AVAILABILITY_NOT_BEFORE_CUTOFF_LOWER_BOUND", result.reasons)

    def test_post_cutoff_durability_fails(self) -> None:
        result = diagnose_causal_intervals(
            _valid_evidence(durability=_interval(200, 201, "durability"))
        )
        self.assertEqual(result.status, CausalIntervalDiagnosticStatus.FAIL)
        self.assertIn("DURABILITY_NOT_BEFORE_CUTOFF_LOWER_BOUND", result.reasons)

    def test_source_event_after_availability_fails(self) -> None:
        result = diagnose_causal_intervals(_valid_evidence(event=_interval(131, 135, "event")))
        self.assertEqual(result.status, CausalIntervalDiagnosticStatus.FAIL)
        self.assertIn("EVENT_NOT_BEFORE_AVAILABILITY_LOWER_BOUND", result.reasons)

    def test_source_event_after_receive_fails(self) -> None:
        result = diagnose_causal_intervals(_valid_evidence(event=_interval(115, 115, "event")))
        self.assertEqual(result.status, CausalIntervalDiagnosticStatus.FAIL)
        self.assertIn("EVENT_AFTER_RECEIVED_CONTRADICTION", result.reasons)

    def test_source_event_receive_interval_overlap_remains_unknown(self) -> None:
        result = diagnose_causal_intervals(
            _valid_evidence(
                event=_interval(105, 115, "event"),
                received=_interval(110, 120, "received"),
            )
        )
        self.assertEqual(result.status, CausalIntervalDiagnosticStatus.UNKNOWN)
        self.assertIn("EVENT_BEFORE_RECEIVED_UNKNOWN", result.reasons)

    def test_contradictory_local_ordering_fails(self) -> None:
        result = diagnose_causal_intervals(
            _valid_evidence(
                received=_interval(130, 140, "received"),
                ingested=_interval(110, 120, "ingested"),
            )
        )
        self.assertEqual(result.status, CausalIntervalDiagnosticStatus.FAIL)
        self.assertIn("RECEIVED_AFTER_INGESTED_CONTRADICTION", result.reasons)

    def test_overlapping_local_ordering_remains_unknown(self) -> None:
        result = diagnose_causal_intervals(
            _valid_evidence(
                received=_interval(100, 120, "received"),
                ingested=_interval(110, 130, "ingested"),
            )
        )
        self.assertEqual(result.status, CausalIntervalDiagnosticStatus.UNKNOWN)
        self.assertIn("RECEIVED_BEFORE_INGESTED_UNKNOWN", result.reasons)

    def test_invalid_provenance_and_source_identity_fail_closed(self) -> None:
        invalid_support = UtcInterval(110, 110, _IDENTITIES["received"], "bad")
        result = diagnose_causal_intervals(
            _valid_evidence(
                received=invalid_support,
                identity=CausalObservationIdentity("unexpected-source", "session-001", "row-001"),
            )
        )
        self.assertEqual(result.status, CausalIntervalDiagnosticStatus.FAIL)
        self.assertIn("RECEIVED_INTERVAL_UNSUPPORTED_OR_INVALID", result.reasons)
        self.assertIn("OBSERVATION_SOURCE_IDENTITY_MISMATCH", result.reasons)

    def test_exact_boundary_equalities_pass(self) -> None:
        point = 300
        result = diagnose_causal_intervals(
            _valid_evidence(
                event=_interval(point, point, "event"),
                received=_interval(point, point, "received"),
                ingested=_interval(point, point, "ingested"),
                availability=_interval(point, point, "availability"),
                durability=_interval(point, point, "durability"),
                cutoff=_interval(point, point, "cutoff"),
                delta_phys_ns=0,
            )
        )
        self.assertEqual(result.status, CausalIntervalDiagnosticStatus.PASS)

    def test_result_has_no_outcome_or_admission_authority(self) -> None:
        result = diagnose_causal_intervals(_valid_evidence())
        names = {field.name for field in fields(result)}
        self.assertEqual(result.authority_scope, "DIAGNOSTIC_ONLY")
        self.assertNotIn("official_outcome", names)
        self.assertNotIn("source_admitted", names)
        self.assertNotIn("qualified_pair", names)
        self.assertEqual(
            result.interval_supports[0].support_sha256,
            _SUPPORT,
        )

    def test_offline_evidence_contract_has_no_dataset_path(self) -> None:
        parameter_names = {field.name for field in fields(CausalIntervalDiagnosticInput)}
        self.assertFalse(any("path" in name or "directory" in name for name in parameter_names))


if __name__ == "__main__":
    unittest.main()
