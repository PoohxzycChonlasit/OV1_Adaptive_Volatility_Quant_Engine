from __future__ import annotations

import hashlib
import json
import socket
import urllib.request
from pathlib import Path
from typing import Any

import pytest

from tools.market_data import profile_r4b1c2_resource_gap as resource_gap
from tools.market_data.profile_r4a_throughput import R4_RECEIPT_SHA256, SOURCE, SPOOL
from tools.market_data.r4_resource_plan import PINNED_PLAN_SHA256, load_resource_plan


def _valid_package(tmp_path: Path) -> tuple[Path, dict[str, Any]]:
    tmp_path.mkdir(parents=True, exist_ok=True)
    required_paths = {
        "tools/market_data/profile_r4b1c2_resource_gap.py",
        "tools/market_data/run_r4b1c2_resource_gap.ps1",
        "tools/market_data/r4b1c2_resource_gap_helpers.ps1",
        "tools/market_data/r4b1c2_resource_gap_native.cs",
        "tools/market_data/profile_r4a_throughput.py",
        "tools/market_data/r4_resource_plan.py",
        "tools/market_data/qualify_r4_replay.py",
        "configs/market_truth/deribit_btc_usdc.yaml",
        "src/ov1/market/data.py",
        "src/ov1/market/normalize.py",
        "src/ov1/market/replay_spool.py",
        "tests/test_r4b1c2_resource_gap.py",
        "tests/test_r4b1c2_resource_gap_helpers.ps1",
        "tests/test_r4b1c2_resource_gap_native.ps1",
        "tests/test_r4b1c2_resource_gap_startup.ps1",
        "tests/fixtures/r4b1c2_delayed_progress_child.py",
        "tools/market_data/prepare_r4b1c2_package007.py",
    }
    code_hashes = {
        relative: resource_gap._sha256(resource_gap.ROOT / relative)
        for relative in sorted(required_paths)
    }
    package_path = tmp_path / "owner-run-package.json"
    plan = load_resource_plan(resource_gap.PLAN, expected_sha256=PINNED_PLAN_SHA256)
    guards = plan.document["resource_guards"]
    package: dict[str, Any] = {
        "package_id": resource_gap.PACKAGE_ID,
        "task_id": "OV1-001-R4B1C2-INSTRUMENTED-RESOURCE-GAP-PACKAGE-007-PREPARATION",
        "source_session_id": resource_gap.SOURCE_ID,
        "source_identity": resource_gap.SOURCE_IDENTITY,
        "source_bytes": resource_gap.SOURCE_BYTES,
        "existing_spool_manifest_sha256": resource_gap.SPOOL_SHA256,
        "fresh_spool_manifest_sha256": resource_gap.SPOOL_SHA256,
        "fresh_spool_bytes_expected": resource_gap.SPOOL_BYTES,
        "target_raw_cutoff": resource_gap.TARGET_RAW,
        "expected_normalized_extent": resource_gap.TARGET_NORMALIZED,
        "rss_cap_bytes": resource_gap.RSS_CAP_BYTES,
        "authenticated_io_cap_bytes": resource_gap.IO_CAP_BYTES,
        "cumulative_logical_read_io_cap_bytes": resource_gap.IO_CAP_BYTES,
        "measurement_administrative_stop_seconds": resource_gap.ADMIN_STOP_SECONDS,
        "max_heavy_concurrency": 1,
        "traversal_b_enabled": True,
        "network_enabled": False,
        "private_api_enabled": False,
        "credentials_enabled": False,
        "account_access_enabled": False,
        "orders_enabled": False,
        "transfers_enabled": False,
        "paper_shadow_live_enabled": False,
        "promotion_enabled": False,
        "automatic_restart": False,
        "automatic_retry": False,
        "automatic_second_attempt": False,
        "automatic_r4b2_launch": False,
        "owner_resource_gap_measurement_authorization_present": False,
        "package_005_launched": True,
        "package_006_launched": True,
        "package_007_launched": False,
        "r4b2_launched": False,
        "progress_heartbeat_seconds": resource_gap.HEARTBEAT_SECONDS,
        "progress_startup_timeout_seconds": resource_gap.STARTUP_PROGRESS_TIMEOUT_SECONDS,
        "progress_runtime_stale_timeout_seconds": (
            resource_gap.RUNTIME_PROGRESS_STALE_TIMEOUT_SECONDS
        ),
        "plan_sha256": PINNED_PLAN_SHA256,
        "plan_file_sha256": resource_gap.PLAN_FILE_SHA256,
        "branch": resource_gap.EXPECTED_BRANCH,
        "expected_main": resource_gap.EXPECTED_MAIN,
        "source_capture_manifest_file_sha256": resource_gap.CAPTURE_MANIFEST_FILE_SHA256,
        "source_capture_manifest_sha256": resource_gap.CAPTURE_MANIFEST_SHA256,
        "source_session_manifest_file_sha256": resource_gap.SESSION_MANIFEST_FILE_SHA256,
        "source_session_manifest_sha256": resource_gap.SESSION_MANIFEST_SHA256,
        "capture_receipt_sha256": resource_gap.CAPTURE_RECEIPT_SHA256,
        "r2_receipt_sha256": resource_gap.R2_RECEIPT_SHA256,
        "r4_receipt_sha256": R4_RECEIPT_SHA256,
        "persistent_one_use_marker_path_rule": resource_gap.PERSISTENT_ONE_USE_MARKER_PATH_RULE,
        "upstream_ref": f"origin/{resource_gap.EXPECTED_BRANCH}",
        "required_io_classes": list(resource_gap.IO_CLASSES),
        "allowed_delivery_paths": sorted(resource_gap.ALLOWED_DELIVERY_PATHS),
        "minimum_free_ram_bytes": guards["minimum_free_ram_bytes"],
        "minimum_free_disk_during_run_bytes": guards["startup_free_disk_reserve_bytes"],
        "minimum_free_disk_before_start_bytes": guards["startup_free_disk_reserve_bytes"]
        + resource_gap.SPOOL_BYTES,
        "repository_root": str(resource_gap.ROOT),
        "source_path": str(SOURCE),
        "existing_spool_path": str(SPOOL),
        "output_directory": str(resource_gap.ROOT / resource_gap.OUTPUT_RELATIVE),
        "package_path": str(package_path.resolve()),
        "code_commit": "a" * 40,
        "expected_package_parent": "a" * 40,
        "code_sha256": code_hashes,
    }
    package_path.write_text(json.dumps(package, sort_keys=True), encoding="utf-8")
    return package_path, package


def test_per_path_phase_io_and_authenticated_subset_do_not_double_count(
    tmp_path: Path,
) -> None:
    source_root = tmp_path / "source"
    output = tmp_path / "output"
    source_root.mkdir()
    output.mkdir()
    source_file = source_root / "chunk.bin"
    payload = b"abcdefgh"
    ledger = resource_gap.IoLedger(source_root, output)

    with resource_gap.OpenInstrumentation(ledger):
        ledger.set_phase("SOURCE_PRE_HASH")
        with source_file.open("wb") as stream:
            assert stream.write(payload) == len(payload)
        with source_file.open("rb") as stream:
            first = stream.read()
        ledger.mark_authenticated(source_file, len(first), len(first))

        ledger.set_phase("TRAVERSAL_A")
        with source_file.open("rb") as stream:
            second = stream.read()
        ledger.mark_authenticated(source_file, len(second), len(second))

    snapshot = ledger.snapshot()
    source_row = next(
        row
        for row in snapshot["files"]
        if row["path"] == str(source_file.resolve()) and row["class"] == "SOURCE"
    )
    traversal_row = next(
        row
        for row in snapshot["files"]
        if row["path"] == str(source_file.resolve()) and row["class"] == "TRAVERSAL_A"
    )
    assert source_row["write_bytes"] == len(payload)
    assert source_row["write_operations"] == 1
    assert source_row["read_bytes"] == len(payload)
    assert source_row["authenticated_logical_bytes_subset"] == len(payload)
    assert traversal_row["read_bytes"] == len(payload)
    assert traversal_row["authenticated_logical_bytes_subset"] == len(payload)
    assert snapshot["read_bytes"] == 2 * len(payload)
    assert snapshot["authenticated_logical_bytes"] == 2 * len(payload)


def test_fresh_spool_sidecar_and_report_io_classes_are_distinct(tmp_path: Path) -> None:
    output = tmp_path / "output"
    spool = output / ".ov1-replay-spools" / "fresh"
    spool.mkdir(parents=True)
    spool_file = spool / "block.bin"
    ledger = resource_gap.IoLedger(tmp_path / "source", output)

    with resource_gap.OpenInstrumentation(ledger):
        ledger.set_phase("SOURCE_BUILD")
        with spool_file.open("wb") as stream:
            stream.write(b"spool")
        spool_temp = spool / ".block.tmp"
        with spool_temp.open("wb") as stream:
            stream.write(b"t")
        ledger.set_phase("SPOOL_VERIFY_PRE")
        with spool_file.open("rb") as stream:
            assert stream.read() == b"spool"
        resource_gap._atomic_json(
            output / resource_gap.PROGRESS_NAME, {"phase": "SOURCE_BUILD"}, ledger
        )
        resource_gap._atomic_json(
            output / resource_gap.REPORT_NAME, {"result": "MEASUREMENT_COMPLETE"}, ledger
        )

    snapshot = ledger.snapshot()
    assert snapshot["by_class"]["SPOOL_BUILD_OUTPUT"]["write_bytes"] == 5
    assert snapshot["by_class"]["SPOOL_VERIFY"]["read_bytes"] == 5
    assert snapshot["by_class"]["PROGRESS"]["write_bytes"] > 0
    assert snapshot["by_class"]["REPORT"]["write_bytes"] > 0
    assert snapshot["by_class"]["TEMP_FILES"]["write_bytes"] == 1
    assert snapshot["by_class"]["TEMP_FILES"]["write_operations"] == 4
    report_row = next(
        row
        for row in snapshot["files"]
        if row["path"] == str((output / resource_gap.REPORT_NAME).resolve())
    )
    assert report_row["class"] == "REPORT"
    assert report_row["write_bytes"] > 0


def test_logical_read_cap_fails_closed_without_reset(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    path = tmp_path / "input.bin"
    path.write_bytes(b"four")
    ledger = resource_gap.IoLedger(tmp_path, tmp_path / "out")
    monkeypatch.setattr(resource_gap, "IO_CAP_BYTES", 3)
    with (
        resource_gap.OpenInstrumentation(ledger),
        path.open("rb") as stream,
        pytest.raises(resource_gap.ResourceGapError),
    ):
        stream.read()
    assert ledger.total_read_bytes == 4


def test_phase_timing_is_disjoint_and_preserves_the_sixteen_phase_identity() -> None:
    timer = resource_gap.PhaseRecorder()
    with (
        timer.span("04", "source semantic verification", role="INCLUSIVE_PARENT"),
        timer.span("04S", "fresh spool builder subphase"),
    ):
        pass
    with timer.span("03", "fresh spool pre-verification"):
        pass
    with (
        timer.span("13", "Traversal B probes and comparison", role="PHASE_13_PARENT"),
        timer.span(
            "13C",
            "foreign-view and A/B comparison",
            inclusion="NON-ADDITIVE COMPONENT OF PHASE 13",
        ),
    ):
        pass
    with timer.span("06", "A inclusive", role="INCLUSIVE_PARENT"):
        with timer.span("07", "A digest"):
            pass
        with timer.span("08", "A probes"):
            pass
        with timer.span("09", "A diagnostics"):
            pass
    for phase_id in (
        "01",
        "02",
        "05",
        "10",
        "11",
        "12",
        "14",
        "15",
        "16",
    ):
        with timer.span(phase_id, f"phase {phase_id}"):
            pass

    ledger = resource_gap._phase_ledger_16(timer)
    assert len(ledger) == 16
    assert [row["phase_id"] for row in ledger] == [f"{i:02d}" for i in range(1, 17)]
    assert all(row["classification"] == "MEASURED_SINGLE_ATTEMPT" for row in ledger)
    assert ledger[2]["phase_id"] == "03"
    assert ledger[3]["phase_id"] == "04"
    assert ledger[3]["subtracted_child_wall_seconds"] >= 0
    assert ledger[5]["phase_id"] == "06"
    assert ledger[5]["subtracted_child_wall_seconds"] >= 0
    assert ledger[6]["phase_id"] == "07"
    assert ledger[7]["phase_id"] == "08"
    assert ledger[8]["phase_id"] == "09"
    assert ledger[10]["phase_id"] == "11"
    assert ledger[11]["phase_id"] == "12"
    assert ledger[12]["phase_id"] == "13"
    assert ledger[15]["phase_id"] == "16"
    phase_13 = timer.aggregate("13", "phase 13")
    comparison = timer.aggregate("13C", "comparison component")
    assert comparison["start_monotonic_ns"] >= phase_13["start_monotonic_ns"]
    assert comparison["end_monotonic_ns"] <= phase_13["end_monotonic_ns"]


def test_package_identity_hash_source_and_code_pins_fail_closed(tmp_path: Path) -> None:
    assert (
        resource_gap.PERSISTENT_ONE_USE_MARKER_PATH_RULE
        == r"LOCALAPPDATA\OV1\R4B1C2-Package007-{sha256}.consumed.json"
    )
    path, package = _valid_package(tmp_path)
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    assert resource_gap.validate_package(path, digest)["package_id"] == resource_gap.PACKAGE_ID

    package["persistent_one_use_marker_path_rule"] = "wrong"
    path.write_text(json.dumps(package, sort_keys=True), encoding="utf-8")
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    with pytest.raises(resource_gap.ResourceGapError, match="persistent_one_use_marker_path_rule"):
        resource_gap.validate_package(path, digest)

    with pytest.raises(resource_gap.ResourceGapError, match="SHA-256"):
        resource_gap.validate_package(path, "0" * 64)

    package["source_identity"] = "0" * 64
    path.write_text(json.dumps(package, sort_keys=True), encoding="utf-8")
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    with pytest.raises(resource_gap.ResourceGapError, match="source_identity"):
        resource_gap.validate_package(path, digest)

    _, package = _valid_package(tmp_path / "second")
    package["code_sha256"]["tools/market_data/qualify_r4_replay.py"] = "0" * 64
    path = tmp_path / "second" / "owner-run-package.json"
    path.write_text(json.dumps(package, sort_keys=True), encoding="utf-8")
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    with pytest.raises(resource_gap.ResourceGapError, match="code pin mismatch"):
        resource_gap.validate_package(path, digest)


def test_network_entry_points_are_disabled_and_raise(monkeypatch: pytest.MonkeyPatch) -> None:
    original_socket = socket.socket
    original_create_connection = socket.create_connection
    original_urlopen = urllib.request.urlopen
    monkeypatch.setattr(socket, "socket", original_socket)
    monkeypatch.setattr(socket, "create_connection", original_create_connection)
    monkeypatch.setattr(urllib.request, "urlopen", original_urlopen)
    resource_gap._disable_network()
    with pytest.raises(resource_gap.ResourceGapError, match="network access is disabled"):
        socket.socket()
    with pytest.raises(resource_gap.ResourceGapError, match="network access is disabled"):
        socket.create_connection(("example.invalid", 443))
    with pytest.raises(resource_gap.ResourceGapError, match="network access is disabled"):
        urllib.request.urlopen("https://example.invalid")
