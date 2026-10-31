from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import Any

import pytest

from tools.market_data import prepare_r4b1c2_package011 as package011
from tools.market_data import prepare_r4b1c2_package012 as package012
from tools.market_data import prepare_r4b1c2_package013 as preparation
from tools.market_data import profile_r4b1c2_resource_gap009 as profile
from tools.market_data.r4b1c2_artifact_paths import (
    ARTIFACT_PATH_CONTRACT_ID,
    ARTIFACT_RELATIVE_PATHS,
    build_artifact_paths,
    validate_package_artifact_paths,
)
from tools.market_data.r4b1c2_eligibility import validate_successor_preparation_facts


def _candidate(startup: dict[str, Any] | None = None) -> dict[str, Any]:
    external_root = Path(os.environ["LOCALAPPDATA"]) / "OV1"
    historical = preparation._verify_historical_packages(external_root)
    template = package012._read_json(package012.PACKAGE010_PACKAGE)
    source_metadata, _ = package011._source_and_plan(template)
    if startup is None:
        startup = {
            "path": (
                "evidence/OV1-001/R4B1C2_PACKAGE013_STARTUP_QUALIFICATION/synthetic/receipt.json"
            ),
            "sha256": "b" * 64,
            "implementation_sha256": {
                relative: preparation._sha256(Path(relative))
                for relative in profile.PACKAGE013_REQUIRED_CODE_PATHS
            },
            "scenarios": preparation.EXPECTED_STARTUP_SCENARIOS,
        }
    return preparation._build_package013(
        code_parent="c" * 40,
        template=template,
        source_metadata=source_metadata,
        historical=historical,
        startup=startup,
    )


def test_package013_identity_uses_generic_artifact_paths_and_complete_code_pins() -> None:
    context = profile._configure_package_context(profile.PACKAGE013_ID)
    package = _candidate()
    expected_paths = build_artifact_paths(preparation.ROOT, profile.PACKAGE013_ID)

    assert profile.PACKAGE013_ID == "OV1-001-R4B1C2-INSTRUMENTED-RESOURCE-GAP-013"
    assert context["task_id"] == profile.PACKAGE013_TASK_ID
    assert context["package_relative"] == profile.PACKAGE013_PACKAGE_RELATIVE
    assert package["artifact_path_contract_id"] == ARTIFACT_PATH_CONTRACT_ID
    assert package["output_directory"] == expected_paths["output_directory"]
    assert package["artifact_paths"] == expected_paths["artifact_paths"]
    assert set(package["artifact_paths"]) == set(ARTIFACT_RELATIVE_PATHS)
    assert set(profile.PACKAGE013_REQUIRED_CODE_PATHS).issubset(package["code_sha256"])
    assert all(
        preparation._sha256(Path(relative)) == digest
        for relative, digest in package["code_sha256"].items()
    )
    facts = validate_successor_preparation_facts(package, "d" * 64)
    assert facts["package_id"] == profile.PACKAGE013_ID
    assert package["device_mapping_contract_id"] == "ov1.r4b1c2.device-mapping.v1"
    assert package["device_mapping_contract_version"] == 1
    assert package["backing_device_policy_id"] == "BACKING_DEVICE_RUNTIME_MONITORING_SUFFICIENT"
    assert package["backing_device_policy_version"] == 1
    assert package["successor_eligibility_policy_id"] == "SUCCESSOR_MEASUREMENT_ELIGIBILITY"
    assert package["successor_eligibility_policy_version"] == 1
    assert package["source_identity"] == profile.SOURCE_IDENTITY
    assert package["source_session_id"] == profile.SOURCE_ID
    assert package["source_session_manifest_sha256"] == profile.SESSION_MANIFEST_SHA256
    assert package["existing_spool_manifest_sha256"] == profile.SPOOL_SHA256
    assert package["source_selected_file_count"] == 51
    assert package["source_bytes"] == 2_489_906_215
    assert package["source_selected_duplicate_path_count"] == 0
    assert package["minimum_free_ram_bytes"] == 1_140_850_688
    assert package["minimum_commit_headroom_bytes"] == 1_140_850_688
    assert package["rss_cap_bytes"] == 603_979_776
    assert package["measurement_administrative_stop_seconds"] == 3_459
    assert package["package_012_disposition"]["failure_code"] == (
        "PACKAGE012_PRELAUNCH_ARTIFACT_PATH_ROOT_MISMATCH"
    )
    assert package["package_012_disposition"]["repair_failure_code"] == (
        "PACKAGE_ARTIFACT_PATH_MISMATCH"
    )
    assert package["package_012_disposition"]["retry_permitted"] is False
    assert package["package_013_prepared"] is True
    assert package["package_013_launched"] is False
    assert package["prelaunch_only_child_started"] is False
    assert package["prelaunch_only_marker_created"] is False
    assert package["plan_executable"] is False
    assert package["plan_t_limit_seconds"] is None
    assert package["automatic_retry"] is False
    assert package["automatic_second_attempt"] is False
    assert "measurement_authorization_eligibility" not in package
    assert "authorization_eligibility" not in package


def test_package012_failure_is_reconciled_from_frozen_durable_evidence() -> None:
    external_root = Path(os.environ["LOCALAPPDATA"]) / "OV1"
    failure = preparation._verify_package012_failure(external_root)
    package012_record = package012._read_json(package012.PACKAGE012_PACKAGE)
    canonical_paths = validate_package_artifact_paths(package012_record, preparation.ROOT)

    assert canonical_paths["output_directory"] == str(
        preparation.ROOT / "evidence/OV1-001/owner_pilot_runs/R4B1C2-INSTRUMENTED-RESOURCE-GAP-012"
    )
    assert (
        canonical_paths["artifact_paths"]["heartbeat"]
        == package012_record["artifact_paths"]["heartbeat"]
    )
    assert failure["result"] == "PASS_UNCHANGED_FAILED_PRELAUNCH_UNLAUNCHED_UNCONSUMED_SUPERSEDED"
    assert failure["package_sha256"] == preparation.PACKAGE012_SHA256
    assert failure["delivery_head"] == preparation.PACKAGE012_DELIVERY_HEAD
    assert failure["failure_code"] == "PACKAGE012_PRELAUNCH_ARTIFACT_PATH_ROOT_MISMATCH"
    assert failure["repair_failure_code"] == "PACKAGE_ARTIFACT_PATH_MISMATCH"
    assert failure["logical_artifact_name"] == "heartbeat"
    assert failure["runtime_eligibility"] == "UNRESOLVED"
    assert failure["device_observation"] == "NOT_REACHED"
    assert failure["event_observation"] == "NOT_REACHED"
    assert failure["retry_permitted"] is False
    assert failure["authorization_present"] is False
    assert failure["consumption_marker_present"] is False
    assert failure["measurement_output_present"] is False


def test_complete_package_candidate_passes_profile_before_unique_package_write() -> None:
    startup = preparation._verify_startup_qualification()
    package = _candidate(startup)
    package_bytes = (
        json.dumps(package, sort_keys=True, indent=2, ensure_ascii=False) + "\n"
    ).encode("utf-8")
    package_sha256 = hashlib.sha256(package_bytes).hexdigest()
    profile._configure_package_context(profile.PACKAGE013_ID)

    validated = profile.validate_package(
        preparation.ROOT / preparation.PACKAGE013_PACKAGE,
        package_sha256,
        package_bytes=package_bytes,
    )

    assert validated["package_id"] == profile.PACKAGE013_ID
    assert len(package_sha256) == 64
    assert validated["artifact_path_contract_id"] == ARTIFACT_PATH_CONTRACT_ID
    assert not (preparation.ROOT / preparation.PACKAGE013_PACKAGE).exists()
    assert not (preparation.ROOT / preparation.PACKAGE013_OUTPUT).exists()


def test_package013_context_rejects_unsupported_future_identity() -> None:
    with pytest.raises(profile.ResourceGapError, match="unexpected owner resource-gap package"):
        profile._configure_package_context("OV1-001-R4B1C2-INSTRUMENTED-RESOURCE-GAP-014")
