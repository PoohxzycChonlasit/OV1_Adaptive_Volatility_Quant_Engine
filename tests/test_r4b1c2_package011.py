from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import pytest

from tools.market_data import prepare_r4b1c2_package011 as preparation
from tools.market_data import profile_r4b1c2_resource_gap009 as profile


@pytest.fixture(autouse=True)
def use_hash_pinned_source_path(monkeypatch: pytest.MonkeyPatch) -> None:
    template_path = preparation.ROOT / preparation.PACKAGE010_PACKAGE
    template_bytes = template_path.read_bytes()
    assert hashlib.sha256(template_bytes).hexdigest() == preparation.PACKAGE010_SHA256
    template = json.loads(template_bytes)
    source = Path(template["source_path"])
    assert source.is_absolute()
    assert source.resolve(strict=True) == source
    monkeypatch.setattr(profile, "SOURCE", source)


def _prepared_package() -> tuple[dict[str, Any], str]:
    package_path = preparation.ROOT / preparation.PACKAGE011_PACKAGE
    raw = package_path.read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    profile._configure_package_context(profile.PACKAGE011_ID)
    package = json.loads(raw)
    assert isinstance(package, dict)
    return package, digest


def test_package011_builder_preserves_frozen_workload_and_separates_eligibility() -> None:
    template = preparation._read_json(preparation.PACKAGE010_PACKAGE)
    source_metadata = profile.validate_source_metadata(template)
    startup = {
        "path": "evidence/OV1-001/R4B1C2_PACKAGE011_STARTUP_QUALIFICATION/test/receipt.json",
        "sha256": "b" * 64,
        "implementation_sha256": {
            relative: "c" * 64 for relative in profile.PACKAGE011_REQUIRED_CODE_PATHS
        },
        "scenarios": [
            "delayed-progress",
            "immediate-progress",
            "exit-zero-before-progress",
            "exit-nonzero-before-progress",
            "cancel-starting",
            "watchdog-starting",
            "wrapper-exception",
        ],
    }
    p009 = {
        "retry_permitted": False,
        "terminal_receipt_sha256": "d" * 64,
        "terminal_forensic_receipt_sha256": "e" * 64,
        "frozen_output_file_count": 12,
        "persistent_consumption_marker_sha256": "f" * 64,
    }
    p010 = {
        "result": "PASS_UNCHANGED_UNLAUNCHED_UNCONSUMED_AUTHORIZATION_BLOCKED",
        "package_id": profile.PACKAGE010_ID,
        "package_sha256": preparation.PACKAGE010_SHA256,
        "preparation_receipt_sha256": "1" * 64,
        "external_prelaunch_sha256": preparation.PACKAGE010_PRELAUNCH_SHA256,
        "authorization_eligibility": "UNRESOLVED",
    }

    package = preparation._build_package(
        code_parent="a" * 40,
        template=template,
        source_metadata=source_metadata,
        package009_disposition=p009,
        package010_disposition=p010,
        startup=startup,
    )

    assert package["package_id"] == profile.PACKAGE011_ID
    assert package["task_id"] == profile.PACKAGE011_TASK_ID
    assert package["code_commit"] == "a" * 40
    assert package["expected_package_parent"] == "a" * 40
    assert package["source_identity"] == profile.SOURCE_IDENTITY
    assert package["source_selected_file_count"] == 51
    assert package["source_bytes"] == 2_489_906_215
    assert package["source_selected_duplicate_path_count"] == 0
    assert package["source_capture_manifest_occurrences"] == 1
    assert package["minimum_free_ram_bytes"] == 1_140_850_688
    assert package["minimum_commit_headroom_bytes"] == 1_140_850_688
    assert package["rss_cap_bytes"] == 603_979_776
    assert package["measurement_administrative_stop_seconds"] == 3_459
    assert package["plan_executable"] is False
    assert package["plan_t_limit_seconds"] is None
    assert package["process_member_limit_status"] == "PROCESS_MEMBER_NUMERIC_LIMIT_REQUIRED=NO"
    assert "measurement_authorization_eligibility" not in package
    assert "authorization_eligibility" not in package
    assert (
        package["successor_eligibility_contract"]["policy_id"]
        == "SUCCESSOR_MEASUREMENT_ELIGIBILITY"
    )
    assert package["successor_eligibility_contract"]["policy_version"] == 1
    assert package["backing_device_policy_id"] == "BACKING_DEVICE_RUNTIME_MONITORING_SUFFICIENT"
    assert package["package_011_prepared"] is True
    assert package["package_011_launched"] is False
    assert package["automatic_retry"] is False
    assert package["automatic_second_attempt"] is False
    assert package["automatic_r4b2_launch"] is False
    assert package["owner_resource_gap_measurement_authorization_present"] is False
    assert (
        package["qualified_host_guard"]["production_wrapper_qualification"]["receipt_sha256"]
        == "b" * 64
    )
    assert set(profile.PACKAGE011_REQUIRED_CODE_PATHS).issubset(package["code_sha256"])
    assert package["package_010_disposition"]["authorization_blocked"] is True
    assert package["package_010_disposition"]["retry_permitted"] is False
    assert "package_sha256" not in package


def test_frozen_package011_bytes_are_intact_but_old_code_pins_are_superseded() -> None:
    package, digest = _prepared_package()
    package_path = preparation.ROOT / preparation.PACKAGE011_PACKAGE
    receipt_path = preparation.ROOT / preparation.PACKAGE011_RECEIPT
    receipt = preparation._read_json(receipt_path)
    preparation._validate_receipt_schema(receipt)

    assert package["package_id"] == profile.PACKAGE011_ID
    assert digest == receipt["package_sha256"]
    assert receipt["package_bytes"] == package_path.stat().st_size
    package_root = Path(package["repository_root"])
    assert package_root.is_absolute()
    assert package_root.resolve(strict=True) == package_root
    assert package["package_path"] == str((package_root / preparation.PACKAGE011_PACKAGE).resolve())
    assert package["output_directory"] == str(
        (package_root / profile.PACKAGE011_OUTPUT_RELATIVE).resolve()
    )
    assert package["process_member_limit_status"] == "PROCESS_MEMBER_NUMERIC_LIMIT_REQUIRED=NO"
    assert "measurement_authorization_eligibility" not in package
    assert "authorization_eligibility" not in package
    assert set(profile.PACKAGE011_REQUIRED_CODE_PATHS).issubset(package["code_sha256"])
    changed_pins = []
    for relative, expected in package["code_sha256"].items():
        path = preparation.ROOT / relative
        assert path.is_file()
        if preparation._sha256(path) != expected:
            changed_pins.append(relative)
    assert changed_pins
    with pytest.raises(
        profile.ResourceGapError,
        match="repository/source path differs from pinned profile",
    ):
        profile.validate_package(package_path, digest)

    source_metadata = profile.validate_source_metadata(package)
    assert source_metadata["selected_file_count"] == 51
    assert source_metadata["selected_bytes"] == 2_489_906_215
    assert source_metadata["duplicate_selected_paths"] == 0
    assert source_metadata["capture_manifest_occurrences"] == 1
    assert source_metadata["payload_bytes_read"] == 0
    assert receipt["source_identity"] == profile.SOURCE_IDENTITY
    assert receipt["session_identity"]["session_id"] == profile.SOURCE_ID
    assert receipt["session_identity"]["manifest_sha256"] == profile.SESSION_MANIFEST_SHA256
    assert receipt["spool_identity"]["manifest_sha256"] == profile.SPOOL_SHA256
    assert receipt["owner_authorization_present"] is False
    assert receipt["consumption_marker_present"] is False
    assert receipt["measurement_output_present"] is False
    assert receipt["heavy_workload_run"] is False
    assert receipt["R4B2_READY"] == "NO"
    assert receipt["LIVE"] == "BLOCKED"


def test_package009_and_package010_package_bytes_remain_frozen() -> None:
    assert preparation._sha256(preparation.PACKAGE009_PACKAGE) == preparation.PACKAGE009_SHA256
    assert preparation._sha256(preparation.PACKAGE010_PACKAGE) == preparation.PACKAGE010_SHA256
    assert not (preparation.ROOT / profile.PACKAGE011_OUTPUT_RELATIVE).exists()


def test_receipt_schema_rejects_a_false_authorization_claim() -> None:
    receipt: dict[str, Any] = {
        "task_id": profile.PACKAGE011_TASK_ID,
        "verdict": "PASS_WITH_BLOCKERS",
        "schema": "ov1.r4b1c2.package011.preparation.v1",
        "starting_head": preparation.STARTING_HEAD,
        "package_id": profile.PACKAGE011_ID,
        "package_sha256": "a" * 64,
        "package_path": "package.json",
        "code_parent_head": "b" * 40,
        "code_pin_count": 1,
        "code_sha256": {"file.py": "c" * 64},
        "source_identity": profile.SOURCE_IDENTITY,
        "source_selection": {},
        "policy_versions": {},
        "resource_limits": {},
        "verification": {},
        "owner_authorization_present": True,
        "consumption_marker_present": False,
        "measurement_output_present": False,
        "R4B2_READY": "NO",
        "LIVE": "BLOCKED",
    }

    with pytest.raises(preparation.PreparationError, match="receipt schema failed"):
        preparation._validate_receipt_schema(receipt)
