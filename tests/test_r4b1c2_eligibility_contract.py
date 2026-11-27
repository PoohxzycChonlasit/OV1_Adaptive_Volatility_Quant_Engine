from __future__ import annotations

from copy import deepcopy
from typing import Any

import pytest

from tools.market_data.r4b1c2_eligibility import (
    BACKING_DEVICE_POLICY_ID,
    BACKING_DEVICE_POLICY_VERSION,
    DEVICE_MAPPING_CONTRACT,
    DEVICE_MAPPING_SIGNATURE_ALGORITHM,
    ELIGIBILITY_POLICY_ID,
    ELIGIBILITY_POLICY_VERSION,
    ELIGIBILITY_SCHEMA,
    PROCESS_ACCOUNTING_POLICY_ID,
    PROCESS_ACCOUNTING_POLICY_VERSION,
    PROCESS_ACCOUNTING_REQUIRED_INVARIANTS,
    RUNTIME_BOOLEAN_GATES,
    SUCCESSOR_REQUIRED_CODE_PATHS,
    EligibilityContractError,
    adjudicate_successor_eligibility,
    assert_measurement_entry_eligible,
    canonical_device_mapping_sha256,
    canonical_sha256,
    make_successor_eligibility_contract,
)

PACKAGE_SHA256 = "c" * 64
DELIVERY_HEAD = "d" * 40


def _mapping() -> dict[str, Any]:
    volumes = []
    for index, (role, drive_letter) in enumerate(
        zip(("source", "existing_spool", "output"), ("F", "G", "H"), strict=True),
        start=1,
    ):
        volumes.append(
            {
                "role": role,
                "path_root": f"{drive_letter}:\\",
                "drive_letter": drive_letter,
                "volume_unique_id": f"\\\\?\\Volume{{volume-{index}}}\\",
                "volume_path": f"\\\\?\\Volume{{volume-{index}}}\\",
                "file_system": "NTFS",
                "health_status": "Healthy",
                "operational_status": ["OK"],
                "disk_numbers": [1],
                "partitions": [
                    {
                        "disk_number": 1,
                        "partition_number": index,
                        "guid": f"partition-guid-{index}",
                        "unique_id": f"partition-id-{index}",
                        "offset_bytes": index * 1_048_576,
                        "size_bytes": 10_000_000_000 + index,
                        "type": "Basic",
                    }
                ],
            }
        )
    mapping = {
        "contract": DEVICE_MAPPING_CONTRACT,
        "signature_algorithm": DEVICE_MAPPING_SIGNATURE_ALGORITHM,
        "observed_at_utc": "2026-10-04T00:00:00Z",
        "volumes": volumes,
        "devices": [
            {
                "disk_number": 1,
                "unique_id": "device-identity-1",
                "serial_number": "SERIAL-1",
                "pnp_device_id": "SCSI\\DISK\\TARGET",
                "bus_type": "USB",
                "scsi_port": 1,
                "health_status": "Healthy",
                "operational_status": ["Online"],
                "model": "Synthetic Device",
                "path_id": "0:0:0:0",
            }
        ],
        "all_devices": [
            {
                "disk_number": 1,
                "model": "Synthetic Device",
                "pnp_device_id": "SCSI\\DISK\\TARGET",
                "scsi_port": 1,
                "serial_number": "SERIAL-1",
            }
        ],
    }
    mapping["signature"] = canonical_device_mapping_sha256(mapping)
    return mapping


def _package() -> dict[str, Any]:
    code_hashes = {
        path: f"{index % 10}" * 64
        for index, path in enumerate(sorted(SUCCESSOR_REQUIRED_CODE_PATHS), start=1)
    }
    qualifications = {
        name: {"path": f"evidence/qualification/{name}.json", "sha256": str(index) * 64}
        for index, name in enumerate(
            (
                "host_resource_guard",
                "backing_device_observer",
                "source_build_progress",
                "process_lifecycle",
            ),
            start=1,
        )
    }
    return {
        "package_id": "OV1-001-R4B1C2-INSTRUMENTED-RESOURCE-GAP-TEST",
        "source_identity": "f" * 64,
        "expected_code_head": "1" * 40,
        "minimum_free_ram_bytes": 1_140_850_688,
        "minimum_commit_headroom_bytes": 1_140_850_688,
        "code_sha256": code_hashes,
        "successor_eligibility_contract": make_successor_eligibility_contract(qualifications),
    }


def _runtime(package: dict[str, Any]) -> dict[str, Any]:
    mapping = _mapping()
    signature = str(mapping["signature"])
    return {
        **{gate: True for gate in RUNTIME_BOOLEAN_GATES},
        "package_id": package["package_id"],
        "package_sha256": PACKAGE_SHA256,
        "delivery_head": DELIVERY_HEAD,
        "launch_head": DELIVERY_HEAD,
        "code_parent_head": package["expected_code_head"],
        "eligibility_policy": {
            "policy_id": ELIGIBILITY_POLICY_ID,
            "version": ELIGIBILITY_POLICY_VERSION,
        },
        "storage_policy": deepcopy(
            package["successor_eligibility_contract"]["backing_device_policy"]
        ),
        "process_accounting_policy_state": {
            "policy_id": PROCESS_ACCOUNTING_POLICY_ID,
            "version": PROCESS_ACCOUNTING_POLICY_VERSION,
            "numeric_member_limit_required": False,
            "required_invariants": list(PROCESS_ACCOUNTING_REQUIRED_INVARIANTS),
            "state": "NOT_STARTED",
            "child_started": False,
        },
        "source_identity": package["source_identity"],
        "code_sha256_manifest_sha256": canonical_sha256(package["code_sha256"]),
        "device_mapping_contract": DEVICE_MAPPING_CONTRACT,
        "device_mapping_signature_algorithm": DEVICE_MAPPING_SIGNATURE_ALGORITHM,
        "baseline_device_mapping_signature": signature,
        "current_device_mapping_signature": signature,
        "baseline_device_mapping": mapping,
        "current_device_mapping": deepcopy(mapping),
        "baseline_cursor_record_id": 100,
        "current_cursor_record_id": 101,
        "current_oldest_record_id": 1,
        "baseline_at_utc": "2026-10-04T00:00:00Z",
        "observed_at_utc": "2026-10-04T00:00:01Z",
        "host_memory_observation": {
            "valid": True,
            "commit_observation_current": True,
            "physical_total_bytes": 17_179_869_184,
            "physical_available_bytes": 2_147_483_648,
            "committed_bytes": 9_663_676_416,
            "commit_limit_bytes": 10_804_527_104,
            "commit_headroom_bytes": 1_140_850_688,
            "observed_at_utc": "2026-10-04T00:00:00.500Z",
        },
        "host_memory_thresholds": {
            "minimum_free_ram_bytes": package["minimum_free_ram_bytes"],
            "minimum_commit_headroom_bytes": package["minimum_commit_headroom_bytes"],
        },
        "host_memory_guard_state": "HOST_MEMORY_OK",
        "host_guard_state": "HOST_GUARD_OK",
        "relevant_new_events": [],
        "historical_relevant_event_count": 7,
    }


def test_immutable_policy_and_separate_prelaunch_evidence_adjudicate_eligible() -> None:
    package = _package()
    original = deepcopy(package)
    runtime = _runtime(package)
    evidence = adjudicate_successor_eligibility(
        package,
        package_sha256=PACKAGE_SHA256,
        runtime_observations=runtime,
    )

    assert package == original
    assert evidence["schema"] == ELIGIBILITY_SCHEMA
    assert evidence["authorization_eligibility"] == "ELIGIBLE"
    assert evidence["backing_device_policy_id"] == BACKING_DEVICE_POLICY_ID
    assert evidence["device_mapping_signature"] == runtime["baseline_device_mapping_signature"]
    assert evidence["event_baseline_cursor_record_id"] == 100
    assert evidence["reason_codes"] == []
    assert package.get("measurement_authorization_eligibility") is None
    assert package["successor_eligibility_contract"]["backing_device_policy"] == {
        "policy_id": BACKING_DEVICE_POLICY_ID,
        "version": 1,
        "historical_event_rule": (
            "IGNORE_RECORD_IDS_AT_OR_BEFORE_SUCCESSFULLY_ESTABLISHED_RUN_BASELINE"
        ),
        "stability_window_seconds": 0,
        "time_wait_required": False,
    }


def test_entry_requires_matching_fresh_evidence_for_package_head_and_device() -> None:
    package = _package()
    runtime = _runtime(package)
    signature = runtime["current_device_mapping_signature"]
    evidence = adjudicate_successor_eligibility(
        package, package_sha256=PACKAGE_SHA256, runtime_observations=runtime
    )

    accepted = assert_measurement_entry_eligible(
        package,
        package_sha256=PACKAGE_SHA256,
        delivery_head=DELIVERY_HEAD,
        current_device_mapping_signature=signature,
        evidence=evidence,
    )
    assert accepted["authorization_eligibility"] == "ELIGIBLE"

    with pytest.raises(EligibilityContractError, match="does not bind"):
        assert_measurement_entry_eligible(
            package,
            package_sha256=PACKAGE_SHA256,
            delivery_head="2" * 40,
            current_device_mapping_signature=signature,
            evidence=evidence,
        )
    with pytest.raises(EligibilityContractError, match="does not bind"):
        assert_measurement_entry_eligible(
            package,
            package_sha256=PACKAGE_SHA256,
            delivery_head=DELIVERY_HEAD,
            current_device_mapping_signature="3" * 64,
            evidence=evidence,
        )


def test_static_unresolved_to_yes_field_is_rejected_instead_of_mutated() -> None:
    package = _package()
    package["measurement_authorization_eligibility"] = "YES"

    with pytest.raises(EligibilityContractError, match="separate runtime evidence"):
        adjudicate_successor_eligibility(
            package,
            package_sha256=PACKAGE_SHA256,
            runtime_observations=_runtime(package),
        )


def test_code_parent_and_delivery_head_are_bound_as_distinct_pins() -> None:
    package = _package()
    runtime = _runtime(package)

    evidence = adjudicate_successor_eligibility(
        package,
        package_sha256=PACKAGE_SHA256,
        runtime_observations=runtime,
    )

    assert evidence["authorization_eligibility"] == "ELIGIBLE"
    assert evidence["expected_code_head"] == "1" * 40
    assert evidence["delivery_head"] == DELIVERY_HEAD


def test_process_accounting_policy_cannot_drop_required_invariants() -> None:
    package = _package()
    package["successor_eligibility_contract"]["process_accounting_policy"][
        "required_invariants"
    ].pop()

    with pytest.raises(EligibilityContractError, match="policy identity or version differs"):
        adjudicate_successor_eligibility(
            package,
            package_sha256=PACKAGE_SHA256,
            runtime_observations=_runtime(package),
        )


def test_unknown_observations_remain_unresolved_and_known_failures_block() -> None:
    package = _package()
    missing = _runtime(package)
    del missing["host_resource_guard_pass"]
    unresolved = adjudicate_successor_eligibility(
        package, package_sha256=PACKAGE_SHA256, runtime_observations=missing
    )
    assert unresolved["authorization_eligibility"] == "UNRESOLVED"
    assert "RUNTIME_OBSERVATION_MISSING:host_resource_guard_pass" in unresolved["reason_codes"]

    fault = _runtime(package)
    fault["no_relevant_event_after_baseline"] = False
    blocked = adjudicate_successor_eligibility(
        package, package_sha256=PACKAGE_SHA256, runtime_observations=fault
    )
    assert blocked["authorization_eligibility"] == "BLOCKED"
    assert "RUNTIME_GATE_FAILED:no_relevant_event_after_baseline" in blocked["reason_codes"]


@pytest.mark.parametrize(
    ("field", "value", "reason"),
    [
        ("current_device_mapping_signature", "2" * 64, "DEVICE_MAPPING_CHANGED"),
        ("source_identity", "2" * 64, "SOURCE_IDENTITY_MISMATCH"),
        ("code_sha256_manifest_sha256", "2" * 64, "CODE_HASH_MAP_MISMATCH"),
        ("package_sha256", "9" * 64, "PACKAGE_SHA256_MISMATCH"),
        ("package_id", "OV1-001-R4B1C2-DIFFERENT-PACKAGE", "PACKAGE_ID_MISMATCH"),
        ("code_parent_head", "2" * 40, "CODE_PARENT_HEAD_MISMATCH"),
        ("delivery_head", "2" * 40, "DELIVERY_LAUNCH_HEAD_MISMATCH"),
        ("launch_head", "2" * 40, "DELIVERY_LAUNCH_HEAD_MISMATCH"),
        ("current_cursor_record_id", 99, "EVENT_LOG_CURSOR_INVALID_OR_ROLLED_BACK"),
        ("current_oldest_record_id", 102, "EVENT_LOG_GAP_OR_ROLLOVER"),
        (
            "relevant_new_events",
            [
                {
                    "provider": "disk",
                    "id": 153,
                    "record_id": 101,
                    "timestamp_utc": "2026-10-04T00:00:01Z",
                    "data": {},
                    "values": [r"\Device\Harddisk1\DR1"],
                }
            ],
            "NEW_RELEVANT_DEVICE_EVENT",
        ),
    ],
)
def test_identity_storage_and_event_faults_block(field: str, value: Any, reason: str) -> None:
    package = _package()
    runtime = _runtime(package)
    runtime[field] = value

    evidence = adjudicate_successor_eligibility(
        package, package_sha256=PACKAGE_SHA256, runtime_observations=runtime
    )

    assert evidence["authorization_eligibility"] == "BLOCKED"
    assert reason in evidence["reason_codes"]


def test_raw_multiline_device_mapping_signature_is_rejected() -> None:
    package = _package()
    runtime = _runtime(package)
    raw_signature = "existing_spool|F|volume-guid|1\noutput|F|volume-guid|1\nsource|F|volume-guid|1"
    runtime["baseline_device_mapping_signature"] = raw_signature
    runtime["current_device_mapping_signature"] = raw_signature

    evidence = adjudicate_successor_eligibility(
        package, package_sha256=PACKAGE_SHA256, runtime_observations=runtime
    )

    assert evidence["authorization_eligibility"] == "UNRESOLVED"
    assert "DEVICE_MAPPING_SIGNATURE_INVALID" in evidence["reason_codes"]


def test_null_relevant_event_collection_is_rejected() -> None:
    package = _package()
    runtime = _runtime(package)
    runtime["relevant_new_events"] = None

    evidence = adjudicate_successor_eligibility(
        package, package_sha256=PACKAGE_SHA256, runtime_observations=runtime
    )

    assert evidence["authorization_eligibility"] == "UNRESOLVED"
    assert "RELEVANT_EVENT_LIST_INVALID" in evidence["reason_codes"]


def test_historical_prebaseline_events_do_not_create_a_random_wait_window() -> None:
    package = _package()
    runtime = _runtime(package)
    runtime["historical_relevant_event_count"] = 10_000
    runtime["observer_candidate_events"] = [
        {
            "provider": "disk",
            "id": 153,
            "record_id": 99,
            "timestamp_utc": "2026-10-03T23:59:59Z",
            "data": {},
            "values": [r"\Device\Harddisk1\DR1"],
        }
    ]
    evidence = adjudicate_successor_eligibility(
        package, package_sha256=PACKAGE_SHA256, runtime_observations=runtime
    )

    assert evidence["authorization_eligibility"] == "ELIGIBLE"
    assert evidence["runtime_observations"]["historical_relevant_event_count"] == 10_000
    assert (
        package["successor_eligibility_contract"]["backing_device_policy"]["time_wait_required"]
        is False
    )


def test_evidence_tampering_and_code_pin_change_fail_at_measurement_entry() -> None:
    package = _package()
    runtime = _runtime(package)
    signature = runtime["current_device_mapping_signature"]
    evidence = adjudicate_successor_eligibility(
        package,
        package_sha256=PACKAGE_SHA256,
        runtime_observations=runtime,
    )
    tampered = deepcopy(evidence)
    tampered["runtime_observations"]["host_resource_guard_pass"] = False
    with pytest.raises(EligibilityContractError, match="unresolved"):
        assert_measurement_entry_eligible(
            package,
            package_sha256=PACKAGE_SHA256,
            delivery_head=DELIVERY_HEAD,
            current_device_mapping_signature=signature,
            evidence=tampered,
        )

    changed_package = deepcopy(package)
    changed_package["code_sha256"]["src/ov1/market/normalize.py"] = "9" * 64
    with pytest.raises(EligibilityContractError, match="does not bind"):
        assert_measurement_entry_eligible(
            changed_package,
            package_sha256=PACKAGE_SHA256,
            delivery_head=DELIVERY_HEAD,
            current_device_mapping_signature=signature,
            evidence=evidence,
        )


def test_canonical_mapping_digest_ignores_property_order_and_display_format() -> None:
    mapping = _mapping()
    reordered = dict(reversed(list(mapping.items())))
    reordered["volumes"] = [
        dict(reversed(list(item.items()))) for item in reversed(mapping["volumes"])
    ]
    reordered["devices"] = [dict(reversed(list(mapping["devices"][0].items())))]
    reordered["all_devices"] = [dict(reversed(list(mapping["all_devices"][0].items())))]
    reordered["display_text"] = "source | F | volume-guid\noutput | H | volume-guid"
    mapping["display_text"] = "source|F|volume-guid\noutput|H|volume-guid"

    assert canonical_device_mapping_sha256(mapping) == canonical_device_mapping_sha256(reordered)
    assert len(canonical_device_mapping_sha256(mapping)) == 64


@pytest.mark.parametrize(
    ("target", "path", "value"),
    [
        ("device", "unique_id", "replacement-device-id"),
        ("volume", "volume_unique_id", "replacement-volume-id"),
        ("device", "serial_number", "SERIAL-REPLACED"),
    ],
)
def test_authority_bearing_mapping_changes_change_digest_and_block(
    target: str, path: str, value: str
) -> None:
    package = _package()
    runtime = _runtime(package)
    changed = deepcopy(runtime["current_device_mapping"])
    record = changed["devices"][0] if target == "device" else changed["volumes"][0]
    record[path] = value
    changed["signature"] = canonical_device_mapping_sha256(changed)
    runtime["current_device_mapping"] = changed
    runtime["current_device_mapping_signature"] = changed["signature"]

    evidence = adjudicate_successor_eligibility(
        package, package_sha256=PACKAGE_SHA256, runtime_observations=runtime
    )

    assert changed["signature"] != runtime["baseline_device_mapping_signature"]
    assert evidence["authorization_eligibility"] == "BLOCKED"
    assert "DEVICE_MAPPING_CHANGED" in evidence["reason_codes"]


def test_known_unrelated_event_candidates_serialize_as_successful_empty_relevant_list() -> None:
    package = _package()
    runtime = _runtime(package)
    runtime["observer_candidate_events"] = [
        {
            "provider": "disk",
            "id": 153,
            "record_id": 101,
            "timestamp_utc": "2026-10-04T00:00:01Z",
            "data": {},
            "values": [r"\Device\Harddisk0\DR0"],
        }
    ]
    runtime["relevant_new_events"] = []

    evidence = adjudicate_successor_eligibility(
        package, package_sha256=PACKAGE_SHA256, runtime_observations=runtime
    )

    assert evidence["authorization_eligibility"] == "ELIGIBLE"
    assert evidence["runtime_observations"]["relevant_new_events"] == []


@pytest.mark.parametrize(
    ("mutation", "reason"),
    [
        ("missing", "RUNTIME_OBSERVATION_MISSING:relevant_new_events"),
        ("malformed", "RELEVANT_EVENT_LIST_INVALID"),
    ],
)
def test_missing_or_malformed_event_collection_fails_closed(mutation: str, reason: str) -> None:
    package = _package()
    runtime = _runtime(package)
    if mutation == "missing":
        del runtime["relevant_new_events"]
    else:
        runtime["relevant_new_events"] = {"not": "a list"}

    evidence = adjudicate_successor_eligibility(
        package, package_sha256=PACKAGE_SHA256, runtime_observations=runtime
    )

    assert evidence["authorization_eligibility"] == "UNRESOLVED"
    assert reason in evidence["reason_codes"]


def test_event_query_failure_is_not_serialized_as_an_empty_observation() -> None:
    package = _package()
    runtime = _runtime(package)
    runtime["device_event_query_succeeded"] = False
    runtime["relevant_new_events"] = None

    evidence = adjudicate_successor_eligibility(
        package, package_sha256=PACKAGE_SHA256, runtime_observations=runtime
    )

    assert evidence["authorization_eligibility"] == "UNRESOLVED"
    assert "RUNTIME_GATE_FAILED:device_event_query_succeeded" in evidence["reason_codes"]
    assert "RELEVANT_EVENT_LIST_INVALID" in evidence["reason_codes"]


def test_malformed_typed_event_record_is_unresolved() -> None:
    package = _package()
    runtime = _runtime(package)
    runtime["relevant_new_events"] = [{"provider": "disk", "id": 153}]

    evidence = adjudicate_successor_eligibility(
        package, package_sha256=PACKAGE_SHA256, runtime_observations=runtime
    )

    assert evidence["authorization_eligibility"] == "UNRESOLVED"
    assert "RELEVANT_EVENT_RECORD_INVALID" in evidence["reason_codes"]


def test_caller_digest_cannot_override_structured_mapping_evidence() -> None:
    package = _package()
    runtime = _runtime(package)
    runtime["current_device_mapping_signature"] = "a" * 64

    evidence = adjudicate_successor_eligibility(
        package, package_sha256=PACKAGE_SHA256, runtime_observations=runtime
    )

    assert evidence["authorization_eligibility"] == "BLOCKED"
    assert "DEVICE_MAPPING_SIGNATURE_MISMATCH" in evidence["reason_codes"]


@pytest.mark.parametrize(
    ("field", "reason"),
    [
        ("threshold", "HOST_MEMORY_THRESHOLD_MISMATCH"),
        ("headroom", "HOST_MEMORY_COMMIT_ARITHMETIC_MISMATCH"),
    ],
)
def test_host_memory_thresholds_and_commit_math_are_bound(field: str, reason: str) -> None:
    package = _package()
    runtime = _runtime(package)
    if field == "threshold":
        runtime["host_memory_thresholds"]["minimum_commit_headroom_bytes"] += 1
    else:
        runtime["host_memory_observation"]["commit_headroom_bytes"] += 1

    evidence = adjudicate_successor_eligibility(
        package, package_sha256=PACKAGE_SHA256, runtime_observations=runtime
    )

    assert evidence["authorization_eligibility"] == "BLOCKED"
    assert reason in evidence["reason_codes"]


def test_policy_version_mismatch_blocks_and_package_code_head_are_bound() -> None:
    package = _package()
    runtime = _runtime(package)
    runtime["eligibility_policy"]["version"] = ELIGIBILITY_POLICY_VERSION + 1

    evidence = adjudicate_successor_eligibility(
        package, package_sha256=PACKAGE_SHA256, runtime_observations=runtime
    )

    assert evidence["authorization_eligibility"] == "BLOCKED"
    assert "ELIGIBILITY_POLICY_MISMATCH" in evidence["reason_codes"]


def test_storage_policy_version_mismatch_blocks() -> None:
    package = _package()
    runtime = _runtime(package)
    runtime["storage_policy"]["version"] = BACKING_DEVICE_POLICY_VERSION + 1

    evidence = adjudicate_successor_eligibility(
        package, package_sha256=PACKAGE_SHA256, runtime_observations=runtime
    )

    assert evidence["authorization_eligibility"] == "BLOCKED"
    assert "STORAGE_POLICY_MISMATCH" in evidence["reason_codes"]


def test_process_accounting_state_cannot_claim_a_child_started_at_prelaunch() -> None:
    package = _package()
    runtime = _runtime(package)
    runtime["process_accounting_policy_state"]["child_started"] = True

    evidence = adjudicate_successor_eligibility(
        package, package_sha256=PACKAGE_SHA256, runtime_observations=runtime
    )

    assert evidence["authorization_eligibility"] == "BLOCKED"
    assert "PROCESS_ACCOUNTING_POLICY_STATE_MISMATCH" in evidence["reason_codes"]
