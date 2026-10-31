from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import Any

import pytest

from tools.market_data import prepare_r4b1c2_package010 as package010
from tools.market_data import prepare_r4b1c2_package011 as package011
from tools.market_data import prepare_r4b1c2_package012 as preparation
from tools.market_data import profile_r4b1c2_resource_gap009 as profile
from tools.market_data.r4b1c2_eligibility import validate_successor_preparation_facts


@pytest.fixture(autouse=True)
def use_hash_pinned_historical_paths(monkeypatch: pytest.MonkeyPatch) -> None:
    p009_path = package010.ROOT / package010.PACKAGE009_PACKAGE
    p009_bytes = p009_path.read_bytes()
    assert hashlib.sha256(p009_bytes).hexdigest() == package010.PACKAGE009_SHA256
    p009 = json.loads(p009_bytes)
    package_root = Path(p009["repository_root"])
    assert package_root.is_absolute()
    assert package_root.resolve(strict=True) == package_root
    assert p009["package_path"] == str(package_root / package010.PACKAGE009_PACKAGE)
    monkeypatch.setattr(
        package010,
        "PACKAGE009_RUN_DIR",
        package_root / package010.PACKAGE009_RUN_DIR,
    )

    template_path = preparation.ROOT / preparation.PACKAGE010_PACKAGE
    template_bytes = template_path.read_bytes()
    assert hashlib.sha256(template_bytes).hexdigest() == preparation.PACKAGE010_SHA256
    template = json.loads(template_bytes)
    assert Path(template["repository_root"]) == package_root
    source = Path(template["source_path"])
    assert source.is_absolute()
    assert source.resolve(strict=True) == source
    monkeypatch.setattr(profile, "SOURCE", source)


def _package_candidate() -> dict[str, Any]:
    template = preparation._read_json(preparation.PACKAGE010_PACKAGE)
    source_metadata = profile.validate_source_metadata(template)
    startup = {
        "path": "evidence/OV1-001/R4B1C2_PACKAGE012_STARTUP_QUALIFICATION/test/receipt.json",
        "sha256": "b" * 64,
        "implementation_sha256": {
            relative: preparation._sha256(Path(relative))
            for relative in profile.PACKAGE012_REQUIRED_CODE_PATHS
        },
        "scenarios": preparation.EXPECTED_STARTUP_SCENARIOS,
    }
    package009 = package010._verify_package009_immutability()
    package010_disposition = package011._verify_package010_immutability(
        Path(os.environ["LOCALAPPDATA"]) / "OV1"
    )
    package011_disposition = {
        "package_id": profile.PACKAGE011_ID,
        "package_sha256": preparation.PACKAGE011_SHA256,
        "historical_prelaunch_sha256": preparation.PACKAGE011_PRELAUNCH_SHA256,
        "launched": False,
        "consumed": False,
        "superseded_for_execution": True,
    }
    package = preparation._build_package012(
        code_parent="a" * 40,
        template=template,
        source_metadata=source_metadata,
        package009_disposition=package009,
        package010_disposition=package010_disposition,
        package011_disposition=package011_disposition,
        startup=startup,
    )
    return package


def test_package012_identity_policies_source_and_complete_code_pins() -> None:
    context = profile._configure_package_context(profile.PACKAGE012_ID)
    package = _package_candidate()

    assert profile.PACKAGE012_ID == "OV1-001-R4B1C2-INSTRUMENTED-RESOURCE-GAP-012"
    assert context["task_id"] == profile.PACKAGE012_TASK_ID
    assert context["package_relative"] == profile.PACKAGE012_PACKAGE_RELATIVE
    assert set(profile.PACKAGE012_REQUIRED_CODE_PATHS).issubset(package["code_sha256"])
    assert all(
        preparation._sha256(Path(relative)) == digest
        for relative, digest in package["code_sha256"].items()
    )
    facts = validate_successor_preparation_facts(package, "d" * 64)
    assert facts["package_id"] == profile.PACKAGE012_ID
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
    assert package["plan_executable"] is False
    assert package["plan_t_limit_seconds"] is None
    assert package["package_012_prepared"] is True
    assert package["package_012_launched"] is False
    assert package["package_011_disposition"]["superseded_for_execution"] is True
    assert "measurement_authorization_eligibility" not in package
    assert "authorization_eligibility" not in package


def test_historical_package_bytes_are_unchanged_and_package011_pins_are_stale() -> None:
    assert preparation._sha256(preparation.PACKAGE009_PACKAGE) == preparation.PACKAGE009_SHA256
    assert preparation._sha256(preparation.PACKAGE010_PACKAGE) == preparation.PACKAGE010_SHA256
    assert preparation._sha256(preparation.PACKAGE011_PACKAGE) == preparation.PACKAGE011_SHA256
    assert (
        preparation._sha256(preparation.PACKAGE011_RECEIPT) == preparation.PACKAGE011_RECEIPT_SHA256
    )

    package_path = preparation.ROOT / package011.PACKAGE011_PACKAGE
    package_sha = hashlib.sha256(package_path.read_bytes()).hexdigest()
    old_package = json.loads(package_path.read_text(encoding="utf-8"))
    changed_pins = [
        relative
        for relative, expected in old_package["code_sha256"].items()
        if preparation._sha256(Path(relative)) != expected
    ]
    assert changed_pins
    profile._configure_package_context(profile.PACKAGE011_ID)
    with pytest.raises(
        profile.ResourceGapError,
        match="repository/source path differs from pinned profile",
    ):
        profile.validate_package(package_path, package_sha)


def test_historical_package011_prelaunch_uses_its_pinned_record_schema() -> None:
    historical = preparation._verify_historical_packages(Path(os.environ["LOCALAPPDATA"]) / "OV1")

    assert historical["package_sha256"] == preparation.PACKAGE011_SHA256
    assert historical["delivery_head"] == preparation.PACKAGE011_DELIVERY_HEAD
    assert historical["prelaunch_validation"] == "PASS"
    assert historical["child_started"] == "NO"
    assert historical["runtime_eligibility"] == "UNRESOLVED"
    assert historical["superseded_for_execution"] is True
    assert historical["package011"]["package_id"] == profile.PACKAGE011_ID
    assert historical["package009"]["result"] == "PASS_UNCHANGED_CONSUMED_NONREUSABLE"
    assert (
        historical["package010"]["result"]
        == "PASS_UNCHANGED_UNLAUNCHED_UNCONSUMED_AUTHORIZATION_BLOCKED"
    )


def test_package012_has_no_static_authority_and_prelaunch_returns_before_consumption() -> None:
    package = _package_candidate()
    wrapper = (preparation.ROOT / "tools/market_data/run_r4b1c2_resource_gap.ps1").read_text(
        encoding="utf-8"
    )
    prelaunch_start = wrapper.index("    if ($PrelaunchOnly) {")
    prelaunch_return = wrapper.index("        return", prelaunch_start)
    marker_creation = wrapper.index(
        "[IO.File]::Open($persistentOneUsePath, [IO.FileMode]::CreateNew"
    )
    output_creation = wrapper.index(
        "[void][IO.Directory]::CreateDirectory($output)", marker_creation
    )

    assert package["owner_resource_gap_measurement_authorization_present"] is False
    assert package["prelaunch_only_child_started"] is False
    assert package["prelaunch_only_marker_created"] is False
    assert package["automatic_retry"] is False
    assert package["automatic_second_attempt"] is False
    assert "package_012_prepared" in wrapper and "package_012_launched" in wrapper
    assert prelaunch_start < prelaunch_return < marker_creation < output_creation
    assert not (preparation.ROOT / profile.PACKAGE012_OUTPUT_RELATIVE).exists()


def test_package012_profile_rejects_other_successor_identity() -> None:
    with pytest.raises(profile.ResourceGapError, match="unexpected owner resource-gap package"):
        profile._configure_package_context("OV1-001-R4B1C2-INSTRUMENTED-RESOURCE-GAP-015")
