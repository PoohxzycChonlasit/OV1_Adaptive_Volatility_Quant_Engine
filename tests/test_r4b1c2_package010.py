from __future__ import annotations

import json
from pathlib import Path

import pytest

from tools.market_data import prepare_r4b1c2_package010 as preparation
from tools.market_data import profile_r4b1c2_resource_gap009 as profile


def _build_package(*, source_bytes: int = preparation.SOURCE_BYTES) -> dict[str, object]:
    template = json.loads(
        (preparation.ROOT / preparation.PACKAGE009_PACKAGE).read_text(encoding="utf-8")
    )
    code_pins = {
        relative: "a" * 64 for relative in profile.PACKAGE010_REQUIRED_CODE_PATHS
    }
    return preparation.build_package_record(
        template,
        code_commit="b" * 40,
        code_sha256=code_pins,
        source_metadata={
            "result": "PASS_METADATA_ONLY",
            "selected_file_count": preparation.SOURCE_FILE_COUNT,
            "selected_bytes": source_bytes,
            "duplicate_selected_paths": 0,
            "capture_manifest_occurrences": 1,
            "payload_bytes_read": 0,
            "selected_file_names_sha256": profile.SOURCE_SELECTED_NAMES_SHA256,
        },
        package009_disposition={
            "retry_permitted": False,
            "terminal_receipt_sha256": preparation.PACKAGE009_TERMINAL_RECEIPT_SHA256,
            "terminal_forensic_receipt_sha256": preparation.PACKAGE009_FORENSIC_RECEIPT_SHA256,
            "frozen_output_file_count": 12,
            "persistent_consumption_marker_sha256": "c" * 64,
        },
        host_guard={
            "contract_id": profile.HOST_GUARD_CONTRACT_ID,
            "implementation_commit": preparation.GUARD_IMPLEMENTATION_COMMIT,
            "verdict": "PASS_WITH_BLOCKERS",
            "code_sha256": {
                relative: "d" * 64 for relative in preparation.HOST_GUARD_CODE_PATHS
            },
            "host_memory_observation_contract": {"contract": "memory"},
            "device_health_observation_contract": {"event_log": "record-id cursor"},
            "progress_device_classification_contract": {"contract": "classification"},
            "job_object_termination_contract": {"contract": "termination"},
        },
        startup_qualification={
            "result": "PASS",
            "receipt_path": "evidence/startup-receipt.json",
            "receipt_sha256": "e" * 64,
            "scenarios": ["a", "b", "c", "d", "e", "f", "g"],
        },
    )


def test_package010_builder_preserves_locked_workload_and_fails_closed() -> None:
    package = _build_package()

    assert package["package_id"] == profile.PACKAGE010_ID
    assert package["task_id"] == profile.PACKAGE010_TASK_ID
    assert package["package_009_launched"] is True
    assert package["package_010_launched"] is False
    assert package["package_010_prepared"] is True
    assert package["source_identity"] == preparation.SOURCE_IDENTITY
    assert package["source_session_id"] == preparation.SOURCE_SESSION_ID
    assert package["source_session_manifest_sha256"] == preparation.SOURCE_SESSION_MANIFEST_SHA256
    assert package["existing_spool_manifest_sha256"] == preparation.SPOOL_MANIFEST_SHA256
    assert package["source_selected_file_count"] == 51
    assert package["source_bytes"] == 2_489_906_215
    assert package["source_selected_duplicate_path_count"] == 0
    assert package["minimum_free_ram_bytes"] == 1_140_850_688
    assert package["minimum_commit_headroom_bytes"] == 1_140_850_688
    assert package["rss_cap_bytes"] == 603_979_776
    assert package["measurement_administrative_stop_seconds"] == 3_459
    assert package["plan_executable"] is False
    assert package["plan_t_limit_seconds"] is None
    assert package["process_member_limit_status"] == "UNRESOLVED"
    assert package["measurement_authorization_eligibility"] == "UNRESOLVED"
    assert package["package_009_disposition"]["retry_permitted"] is False
    assert (
        package["qualified_host_guard"]["implementation_commit"]
        == preparation.GUARD_IMPLEMENTATION_COMMIT
    )
    assert package["code_sha256"] == {
        key: "a" * 64 for key in profile.PACKAGE010_REQUIRED_CODE_PATHS
    }
    assert package["allowed_delivery_paths"] == preparation.DELIVERY_PATHS
    assert Path(str(package["output_directory"])) == (
        preparation.ROOT / preparation.PACKAGE010_RUN_DIR
    )
    assert all(
        "RESOURCE-GAP-010" in path
        for path in package["artifact_paths"].values()
        if "RESOURCE-GAP" in path
    )


def test_package010_builder_rejects_source_scope_or_authorization_expansion() -> None:
    with pytest.raises(preparation.PreparationError, match="selected-source metadata"):
        _build_package(source_bytes=preparation.SOURCE_BYTES + 1)

    with pytest.raises(preparation.PreparationError, match="Package009 retry boundary"):
        template = json.loads(
            (preparation.ROOT / preparation.PACKAGE009_PACKAGE).read_text(encoding="utf-8")
        )
        preparation.build_package_record(
            template,
            code_commit="b" * 40,
            code_sha256={
                relative: "a" * 64 for relative in profile.PACKAGE010_REQUIRED_CODE_PATHS
            },
            source_metadata={
                "result": "PASS_METADATA_ONLY",
                "selected_file_count": 51,
                "selected_bytes": preparation.SOURCE_BYTES,
                "duplicate_selected_paths": 0,
                "capture_manifest_occurrences": 1,
                "payload_bytes_read": 0,
            },
            package009_disposition={"retry_permitted": True},
            host_guard={},
            startup_qualification={"result": "PASS"},
        )
