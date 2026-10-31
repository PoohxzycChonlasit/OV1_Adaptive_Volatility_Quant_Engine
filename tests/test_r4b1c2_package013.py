from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import Any

import pytest

from tools.market_data import prepare_r4b1c2_package010 as package010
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

    p010_path = package012.ROOT / package012.PACKAGE010_PACKAGE
    p010_bytes = p010_path.read_bytes()
    assert hashlib.sha256(p010_bytes).hexdigest() == package012.PACKAGE010_SHA256
    p010 = json.loads(p010_bytes)
    assert Path(p010["repository_root"]) == package_root
    source = Path(p010["source_path"])
    assert source.is_absolute()
    assert source.resolve(strict=True) == source
    monkeypatch.setattr(profile, "SOURCE", source)
    monkeypatch.setattr(package011, "SOURCE", source)
    spool = Path(p010["existing_spool_path"])
    assert spool.is_absolute()
    assert spool.resolve(strict=True) == spool
    spool_manifest = spool / "spool-manifest.json"
    assert hashlib.sha256(spool_manifest.read_bytes()).hexdigest() == profile.SPOOL_SHA256
    monkeypatch.setattr(package011, "SPOOL", spool)

    p012_path = package012.ROOT / package012.PACKAGE012_PACKAGE
    p012_bytes = p012_path.read_bytes()
    assert hashlib.sha256(p012_bytes).hexdigest() == preparation.PACKAGE012_SHA256
    p012 = json.loads(p012_bytes)
    p012_root = Path(p012["repository_root"])
    assert p012_root == package_root
    pinned_heartbeat = Path(p012["artifact_paths"]["heartbeat"])
    assert pinned_heartbeat.is_absolute()
    wrapper_relative = Path(preparation.PACKAGE012_WRAPPER_EXPECTED_HEARTBEAT).relative_to(
        preparation.ROOT
    )
    wrapper_heartbeat = package_root / wrapper_relative
    monkeypatch.setattr(preparation, "PACKAGE012_PINNED_HEARTBEAT", str(pinned_heartbeat))
    monkeypatch.setattr(
        preparation,
        "PACKAGE012_WRAPPER_EXPECTED_HEARTBEAT",
        str(wrapper_heartbeat),
    )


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
    package_root = Path(package012_record["repository_root"])
    canonical_paths = validate_package_artifact_paths(package012_record, package_root)

    assert canonical_paths["output_directory"] == str(
        package_root / "evidence/OV1-001/owner_pilot_runs/R4B1C2-INSTRUMENTED-RESOURCE-GAP-012"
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


def test_complete_package_candidate_passes_profile_with_synthetic_startup_fixture(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    startup_receipt = (
        preparation.ROOT
        / preparation.STARTUP_ROOT
        / "PACKAGE013-STARTUP-25691004T214252Z-ffaf8ca5"
        / preparation.STARTUP_RECEIPT_NAME
    )
    historical_receipt = json.loads(startup_receipt.read_text(encoding="utf-8"))
    current_hashes = {
        relative: preparation._sha256(preparation.ROOT / relative)
        for relative in sorted(profile.PACKAGE013_REQUIRED_CODE_PATHS)
    }
    synthetic_receipt = dict(historical_receipt)
    synthetic_receipt["implementation_sha256"] = current_hashes
    synthetic_bytes = (
        json.dumps(synthetic_receipt, sort_keys=True, indent=2, ensure_ascii=False) + "\n"
    ).encode("utf-8")
    synthetic_sha256 = hashlib.sha256(synthetic_bytes).hexdigest()
    startup = {
        "path": startup_receipt.relative_to(preparation.ROOT).as_posix(),
        "sha256": synthetic_sha256,
        "implementation_sha256": current_hashes,
        "scenarios": preparation.EXPECTED_STARTUP_SCENARIOS,
    }

    real_sha256 = profile._sha256
    path_type = type(startup_receipt)
    real_read_text = path_type.read_text

    def read_synthetic_receipt(path: Path, *args: Any, **kwargs: Any) -> str:
        if path == startup_receipt:
            return synthetic_bytes.decode("utf-8")
        return real_read_text(path, *args, **kwargs)

    def hash_synthetic_receipt(path: Path, ledger: Any = None) -> str:
        if path == startup_receipt:
            if ledger is not None:
                ledger.record(path, "read", len(synthetic_bytes))
            return synthetic_sha256
        return real_sha256(path, ledger)

    # The in-memory overlay validates package shape; it is not a qualification receipt.
    monkeypatch.setattr(path_type, "read_text", read_synthetic_receipt)
    monkeypatch.setattr(profile, "_sha256", hash_synthetic_receipt)

    package = _candidate(startup)
    # Only this synthetic candidate is rebound; historical Package012 files remain untouched.
    package_root = preparation.ROOT
    package["repository_root"] = str(package_root)
    package["source_path"] = str(profile.SOURCE)
    package["existing_spool_path"] = str(profile.SPOOL)
    canonical_heartbeat = str(
        package_root / "evidence/OV1-001/owner_pilot_runs/"
        "R4B1C2-INSTRUMENTED-RESOURCE-GAP-012/owner-wrapper-heartbeat.json"
    )
    synthetic_stale_wrapper_path = str(
        package_root / "evidence/OV1/owner_pilot_runs/"
        "R4B1C2-INSTRUMENTED-RESOURCE-GAP-012/owner-wrapper-heartbeat.json"
    )
    package["package_012_disposition"]["canonical_path"] = canonical_heartbeat
    package["package_012_disposition"]["package_pinned_path"] = canonical_heartbeat
    package["package_012_disposition"]["stale_wrapper_expected_path"] = synthetic_stale_wrapper_path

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


def test_package013_startup_qualification_rejects_stale_historical_pins() -> None:
    startup_receipt = (
        preparation.ROOT
        / preparation.STARTUP_ROOT
        / "PACKAGE013-STARTUP-25691004T214252Z-ffaf8ca5"
        / preparation.STARTUP_RECEIPT_NAME
    )
    package_path = preparation.ROOT / preparation.PACKAGE013_PACKAGE
    preparation_receipt_path = preparation.ROOT / preparation.PACKAGE013_RECEIPT
    terminal_receipt_path = preparation.ROOT / profile.PACKAGE013_TERMINAL_RECEIPT
    output_path = preparation.ROOT / preparation.PACKAGE013_OUTPUT

    startup_receipt_sha256 = preparation._sha256(startup_receipt)
    package_sha256 = preparation._sha256(package_path)
    preparation_receipt_sha256 = preparation._sha256(preparation_receipt_path)
    terminal_receipt_sha256 = preparation._sha256(terminal_receipt_path)
    output_existed_before = output_path.exists()

    receipt = json.loads(startup_receipt.read_text(encoding="utf-8"))
    assert receipt["schema"] == "ov1.r4b1c2.package013.startup-qualification.v1"
    assert receipt["result"] == receipt["verdict"] == "PASS"
    assert startup_receipt_sha256 == (
        "d6fb31c38bfd30fc66cb515dc6d684d6f945610b299b11d1b0c0070c8c983fa3"
    )
    assert package_sha256 == profile.PACKAGE013_SHA256
    assert preparation_receipt_sha256 == (
        "54530bc0595139f140fdf8fb961a6430a13b2a2396e113158f4e210f2ec25553"
    )
    assert terminal_receipt_sha256 == profile.PACKAGE013_TERMINAL_RECEIPT_SHA256

    current_hashes = {
        relative: preparation._sha256(preparation.ROOT / relative)
        for relative in sorted(profile.PACKAGE013_REQUIRED_CODE_PATHS)
    }
    stale_paths = [
        relative
        for relative, digest in current_hashes.items()
        if receipt["implementation_sha256"].get(relative) != digest
    ]
    assert stale_paths
    assert "tests/test_r4b1c2_package013.py" in stale_paths

    with pytest.raises(
        preparation.PreparationError,
        match="exactly one Package013 startup receipt must bind current code pins",
    ):
        preparation._verify_startup_qualification()

    assert preparation._sha256(startup_receipt) == startup_receipt_sha256
    assert preparation._sha256(package_path) == package_sha256
    assert preparation._sha256(preparation_receipt_path) == preparation_receipt_sha256
    assert preparation._sha256(terminal_receipt_path) == terminal_receipt_sha256
    assert output_path.exists() is output_existed_before


def test_package013_context_rejects_unsupported_future_identity() -> None:
    with pytest.raises(profile.ResourceGapError, match="unexpected owner resource-gap package"):
        profile._configure_package_context("OV1-001-R4B1C2-INSTRUMENTED-RESOURCE-GAP-015")
