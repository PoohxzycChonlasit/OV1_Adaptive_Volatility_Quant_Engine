"""Prepare the immutable Package 009 from the consumed Package 005 contract."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
P005_PACKAGE = ROOT / (
    "evidence/OV1-001/R4B1C2_INSTRUMENTED_RESOURCE_GAP_005_PREP/owner-run-package.json"
)
PREP = ROOT / "evidence/OV1-001/R4B1C2_INSTRUMENTED_RESOURCE_GAP_009_PREP"
PACKAGE = PREP / "owner-run-package.json"
RECEIPT = PREP / ("OV1-001_R4B1C2_INSTRUMENTED_RESOURCE_GAP_009_PREPARATION_EVIDENCE_RECEIPT.json")
STARTUP_RECEIPT_ROOT = ROOT / "evidence/OV1-001/R4B1C2_PACKAGE009_STARTUP_QUALIFICATION"
PACKAGE006_OUTPUT = ROOT / (
    "evidence/OV1-001/owner_pilot_runs/R4B1C2-INSTRUMENTED-RESOURCE-GAP-006"
)
PACKAGE006_TERMINAL = PACKAGE006_OUTPUT / "owner-resource-terminal-receipt.json"
PACKAGE006_MARKER = Path(os.environ.get("LOCALAPPDATA", "")) / (
    "OV1/R4B1C2-Package006-6b934dad3850aa19eabdcc44286963148308a4045ace8f7a60095f2849d162b1.consumed.json"
)
PACKAGE006_AUTHORIZATION = (
    Path(os.environ.get("LOCALAPPDATA", "")) / "OV1/R4B1C2-Package006-authorization.json"
)
PACKAGE006_AUTHORIZATION_SHA256 = "45975f178e6589ec43e0009a2b4e5ca2327567cef14c3c37bec3e9bc0063b13b"
PACKAGE006_MARKER_SHA256 = "5eec7e49563f5909cdcba87eaad8acd61dde3148715ee60536d75b83221d2949"
PACKAGE006_SHA256 = "6b934dad3850aa19eabdcc44286963148308a4045ace8f7a60095f2849d162b1"
PACKAGE006_DELIVERY_HEAD = "4c11ec8e07c2abf3e1b3b56756842195e395706a"
PACKAGE006_FORENSIC_RECEIPT = ROOT / (
    "evidence/OV1-001/R4B1C2_PACKAGE006_LIFECYCLE_FORENSIC_REPAIR/"
    "OV1-001_R4B1C2_PACKAGE006_LIFECYCLE_FORENSIC_REPAIR_RECEIPT.json"
)
PACKAGE007_PACKAGE = ROOT / (
    "evidence/OV1-001/R4B1C2_INSTRUMENTED_RESOURCE_GAP_007_PREP/owner-run-package.json"
)
PACKAGE007_PREPARATION_RECEIPT = ROOT / (
    "evidence/OV1-001/R4B1C2_INSTRUMENTED_RESOURCE_GAP_007_PREP/"
    "OV1-001_R4B1C2_INSTRUMENTED_RESOURCE_GAP_007_PREPARATION_EVIDENCE_RECEIPT.json"
)
PACKAGE007_ADJUDICATION_RECEIPT = ROOT / (
    "evidence/OV1-001/OV1-001_R4B1C2_PACKAGE007_TERMINAL_ADJUDICATION_RECEIPT.json"
)
PACKAGE007_OUTPUT = ROOT / (
    "evidence/OV1-001/owner_pilot_runs/R4B1C2-INSTRUMENTED-RESOURCE-GAP-007"
)
PACKAGE007_AUTHORIZATION = (
    Path(os.environ.get("LOCALAPPDATA", "")) / "OV1/R4B1C2-Package007-authorization.json"
)
PACKAGE007_MARKER = Path(os.environ.get("LOCALAPPDATA", "")) / (
    "OV1/R4B1C2-Package007-a1ef33f6210de6496f4803e10da12a3deae66a9c2485e6d1faa8c5c15c6c22e6.consumed.json"
)
PACKAGE007_PRELAUNCH = Path(os.environ.get("LOCALAPPDATA", "")) / (
    "OV1/R4B1C2-Package007-PRELAUNCH-2b0b3094becfed7a291ec753a89f85231412d1f7.json"
)
PACKAGE007_SHA256 = "a1ef33f6210de6496f4803e10da12a3deae66a9c2485e6d1faa8c5c15c6c22e6"
PACKAGE007_PREPARATION_RECEIPT_SHA256 = (
    "270d268f410f66cbacf525f2c7efd151c743eda9c39ce77ac2d855d0fc186e0f"
)
PACKAGE007_ADJUDICATION_RECEIPT_SHA256 = (
    "d1749f037c9b2ad6287ac652ee8c2001ae42800c11b1de640db86a62da2aa0a8"
)
PACKAGE007_AUTHORIZATION_SHA256 = "a36c5fba2d9db80a947ddd98e8dbab144d322f51c161d79439667133895a99ca"
PACKAGE007_MARKER_SHA256 = "df5e3fedbcfbd7e6599db218be3516eee16ad2a479331834afb6614fd4c91598"
PACKAGE007_PRELAUNCH_SHA256 = "05e328fc2b6e85c8c527eb3e09f961aef58292ae45ef1c6f4e0aaf7b03e98185"
PACKAGE007_DELIVERY_HEAD = "2b0b3094becfed7a291ec753a89f85231412d1f7"
PACKAGE007_ATTEMPT_ID = "4fe66d0d-c534-4f6c-8072-ac026f44ddb6"
PACKAGE008_PACKAGE = ROOT / (
    "evidence/OV1-001/R4B1C2_INSTRUMENTED_RESOURCE_GAP_008_PREP/owner-run-package.json"
)
PACKAGE008_PREPARATION_RECEIPT = ROOT / (
    "evidence/OV1-001/R4B1C2_INSTRUMENTED_RESOURCE_GAP_008_PREP/"
    "OV1-001_R4B1C2_INSTRUMENTED_RESOURCE_GAP_008_PREPARATION_EVIDENCE_RECEIPT.json"
)
PACKAGE008_ADJUDICATION_RECEIPT = ROOT / (
    "evidence/OV1-001/OV1-001_R4B1C2_PACKAGE008_TERMINAL_ADJUDICATION_RECEIPT.json"
)
PACKAGE008_RECONCILIATION_RECEIPT = ROOT / (
    "evidence/OV1-001/OV1-001_R4B1C2_SOURCE_BYTE_RECONCILIATION_EVIDENCE_RECEIPT.json"
)
PACKAGE008_REPAIR_RECEIPT = ROOT / (
    "evidence/OV1-001/OV1-001_R4B1C2_SOURCE_BYTE_ACCOUNTING_REPAIR_EVIDENCE_RECEIPT.json"
)
PACKAGE008_SHA256 = "3cee81a6ed75a31ca862086fc60a8cddcd4db6a86aed0d4465637f478310c4a9"
PACKAGE008_PREPARATION_RECEIPT_SHA256 = (
    "3bb256955c3f66e7339d3cefa76eb2bb8eeba1437c285eb4b8d0e20861dd8eb7"
)
PACKAGE008_ADJUDICATION_RECEIPT_SHA256 = (
    "89f487a19696712b529e1e6fe78163dfdcdfbf5a7f5aebc088105a9ded7ed0d3"
)
PACKAGE008_RECONCILIATION_RECEIPT_SHA256 = (
    "05245c78dd417d29438b9c71146d0591cdc2f6e55e7de5691b72a202e5823374"
)
PACKAGE008_REPAIR_RECEIPT_SHA256 = (
    "65019bde50c0739c5930f3ba97f8f2c2bed44e0cbb18dd19a95b451630ab569f"
)
PACKAGE008_CODE_COMMIT = "88633ffee65086daa71eab1ff2310642d1d438d1"
PACKAGE008_OUTPUT = ROOT / (
    "evidence/OV1-001/owner_pilot_runs/R4B1C2-INSTRUMENTED-RESOURCE-GAP-008"
)
P005_SHA256 = "7f6f8fb30df55363aff08ea3024754b41255d82dcdc2f1e4efe1c369ba70cdd3"
BRANCH = "task/ov1-001-historical-live-readonly-feasibility"
MAIN = "9daab97bfa9952436a649cceec78319cba2cb8bb"
REPAIRED_LAUNCHER_COMMIT = "ce5e36d44bb269e805d850c248354aab0b07b687"
OUTPUT_RELATIVE = Path("evidence/OV1-001/owner_pilot_runs/R4B1C2-INSTRUMENTED-RESOURCE-GAP-009")
P005_OUTPUT_RELATIVE = Path(
    "evidence/OV1-001/owner_pilot_runs/R4B1C2-INSTRUMENTED-RESOURCE-GAP-005"
)
P005_ARTIFACT_HASHES = {
    (
        "evidence/OV1-001/R4B1C2_INSTRUMENTED_RESOURCE_GAP_005_PREP/owner-run-package.json"
    ): P005_SHA256,
    (
        "evidence/OV1-001/R4B1C2_INSTRUMENTED_RESOURCE_GAP_005_PREP/"
        "OV1-001_R4B1C2_INSTRUMENTED_RESOURCE_GAP_005_PREPARATION_EVIDENCE_RECEIPT.json"
    ): "c0b1c483d465607d2ecc663d14fccaf32eab4fe0b2ae14e5f9d273696f978e37",
    (
        "evidence/OV1-001/owner_pilot_runs/"
        "R4B1C2-INSTRUMENTED-RESOURCE-GAP-005/measurement.stdout.log"
    ): "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
    (
        "evidence/OV1-001/owner_pilot_runs/"
        "R4B1C2-INSTRUMENTED-RESOURCE-GAP-005/measurement.stderr.log"
    ): "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
    (
        "evidence/OV1-001/owner_pilot_runs/"
        "R4B1C2-INSTRUMENTED-RESOURCE-GAP-005/one-use-consumption.json"
    ): "b945c4759218eaa6432974cff43e90280a82308e4a60fc8358d32c8f0ef3f8ce",
    (
        "evidence/OV1-001/owner_pilot_runs/"
        "R4B1C2-INSTRUMENTED-RESOURCE-GAP-005/owner-resource-terminal-receipt.json"
    ): "107e44ed0c4ff5965240856b01c10d88c0bbc50c56d24a77a890c9af79798660",
    (
        "evidence/OV1-001/owner_pilot_runs/"
        "R4B1C2-INSTRUMENTED-RESOURCE-GAP-005/process-tree-resource-samples.jsonl"
    ): "2b2f89aeb82491b1279697dd408e835844c0cdffdfd97485293db8d027710f8e",
    (
        "evidence/OV1-001/owner_pilot_runs/"
        "R4B1C2-INSTRUMENTED-RESOURCE-GAP-005/resource-gap-os-peak-process-tree.json"
    ): "4f9ece3f780c95d946445ee67c296a0f4fc57fa8a1924f3fecde37ade057d4d1",
    (
        "evidence/OV1-001/owner_pilot_runs/"
        "R4B1C2-INSTRUMENTED-RESOURCE-GAP-005/resource-gap-output-manifest.json"
    ): "8765b4484b65a33093e48a9025044d5349bdb173eee467b0fab78dd90ed1cf1f",
    (
        "evidence/OV1-001/owner_pilot_runs/"
        "R4B1C2-INSTRUMENTED-RESOURCE-GAP-005/resource-gap-wrapper-io-ledger.json"
    ): "e7943a8ba78492a09894011805cd19aec2649fdf1f968f150d10ebdea1048fa3",
    (
        "evidence/OV1-001/owner_pilot_runs/"
        "R4B1C2-INSTRUMENTED-RESOURCE-GAP-005/resource-gap-wrapper-phase-timing.json"
    ): "da0b0ca819fb316cf1204f6f88d7033f03c90158cdf0b7059f8a886e8d4c4b89",
}
P005_EXTERNAL_HASHES = {
    "R4B1C2-Package005-authorization.json": (
        "56c9e18f75d54f02414505f655c57ba70b87b70a157e4b876981770741362ef1"
    ),
    (
        "R4B1C2-Package005-7f6f8fb30df55363aff08ea3024754b41255d82dcdc2f1e4efe1c369ba70cdd3"
        ".consumed.json"
    ): "24741803e03e1921d05c416b62ed65d53897aa97514bc6082c9f0697b4c6486d",
    (
        "R4B1C2-Package005-PRELAUNCH-7f6f8fb30df55363aff08ea3024754b41255d82dcdc2f1e4efe1c369ba70cdd3"
        ".json"
    ): "4dcede72f8842065518bb45c4d01cf5943e41593dfcfe7232f9f7884c30d176e",
    (
        "R4B1C2-Package005-PRELAUNCH-FAIL-b16bd0f99436f4624999dd71ebaf6b878e044958310f4fa45365258358458a94"
        ".json"
    ): "97d00c9d2cca9f939738f843dbf81c2565d48f4a37538792f1e637048c38aade",
}
CODE_PATHS = {
    "configs/market_truth/deribit_btc_usdc.yaml",
    "src/ov1/market/data.py",
    "src/ov1/market/normalize.py",
    "src/ov1/market/replay_spool.py",
    "tests/fixtures/r4b1c2_delayed_progress_child.py",
    "tests/test_r4b1c2_package009.py",
    "tests/test_r4b1c2_resource.py",
    "tests/test_r4b1c2_resource_gap.py",
    "tests/test_r4b1c2_resource_gap_helpers.ps1",
    "tests/test_r4b1c2_resource_gap_native.ps1",
    "tests/test_r4b1c2_resource_gap_package009_startup.ps1",
    "tests/test_r4b1c2_source_byte_accounting.py",
    "tools/market_data/profile_r4a_throughput.py",
    "tools/market_data/profile_r4b1c2_resource_gap009.py",
    "tools/market_data/prepare_r4b1c2_package009.py",
    "tools/market_data/qualify_r4_replay.py",
    "tools/market_data/r4_resource_plan.py",
    "tools/market_data/r4b1c2_resource_gap_helpers.ps1",
    "tools/market_data/r4b1c2_resource_gap_native.cs",
    "tools/market_data/run_r4b1c2_resource_gap.ps1",
}


def _git(*args: str) -> str:
    result = subprocess.run(
        ["git", "-C", str(ROOT), *args],
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    return result.stdout.strip()


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _preserved_package005() -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    for relative, expected in P005_ARTIFACT_HASHES.items():
        path = ROOT / relative
        if path.is_symlink() or not path.is_file():
            raise RuntimeError(f"preserved Package 005 artifact missing or linked: {relative}")
        actual = _sha256(path)
        if actual != expected:
            raise RuntimeError(f"preserved Package 005 hash changed: {relative}")
        records.append({"path": relative, "bytes": path.stat().st_size, "sha256": actual})

    local_app_data = os.environ.get("LOCALAPPDATA")
    if not local_app_data:
        raise RuntimeError("LOCALAPPDATA is required to verify consumed Package 005 evidence")
    external_root = Path(local_app_data) / "OV1"
    for name, expected in P005_EXTERNAL_HASHES.items():
        path = external_root / name
        if path.is_symlink() or not path.is_file():
            raise RuntimeError(f"preserved external Package 005 artifact missing or linked: {path}")
        actual = _sha256(path)
        if actual != expected:
            raise RuntimeError(f"preserved external Package 005 hash changed: {path}")
        records.append({"path": str(path), "bytes": path.stat().st_size, "sha256": actual})
    return records


def _check_startup_receipt() -> tuple[dict[str, Any], str, str]:
    expected_scenarios = {
        "delayed-progress",
        "immediate-progress",
        "exit-zero-before-progress",
        "exit-nonzero-before-progress",
        "cancel-starting",
        "watchdog-starting",
        "wrapper-exception",
    }
    required_implementation_paths = {
        "tools/market_data/run_r4b1c2_resource_gap.ps1",
        "tools/market_data/r4b1c2_resource_gap_helpers.ps1",
        "tools/market_data/r4b1c2_resource_gap_native.cs",
        "tools/market_data/profile_r4b1c2_resource_gap009.py",
        "tests/test_r4b1c2_resource_gap_package009_startup.ps1",
        "tests/test_r4b1c2_resource_gap_native.ps1",
        "tests/test_r4b1c2_resource_gap.py",
        "tests/test_r4b1c2_package009.py",
        "tests/test_r4b1c2_source_byte_accounting.py",
        "tests/fixtures/r4b1c2_delayed_progress_child.py",
        "tools/market_data/prepare_r4b1c2_package009.py",
    }
    matching: list[tuple[dict[str, Any], bytes, Path]] = []
    receipt_name = "OV1-001_R4B1C2_PACKAGE009_STARTUP_QUALIFICATION_RECEIPT.json"
    candidates = STARTUP_RECEIPT_ROOT.rglob(receipt_name)
    for candidate in sorted(candidates):
        if not candidate.parent.name.startswith("PACKAGE009-STARTUP-"):
            continue
        if candidate.is_symlink() or not candidate.is_file():
            continue
        raw = candidate.read_bytes()
        try:
            receipt = json.loads(raw)
        except json.JSONDecodeError:
            continue
        if not isinstance(receipt, dict):
            continue
        implementation_hashes = receipt.get("implementation_sha256")
        if not isinstance(implementation_hashes, dict):
            continue
        if not required_implementation_paths.issubset(implementation_hashes):
            continue
        if any(
            not (ROOT / relative).is_file()
            or (ROOT / relative).is_symlink()
            or _sha256(ROOT / relative) != implementation_hashes[relative]
            for relative in required_implementation_paths
        ):
            continue
        matching.append((receipt, raw, candidate))
    if len(matching) != 1:
        raise RuntimeError(
            "expected one current production-path lifecycle qualification receipt, "
            f"found {len(matching)}"
        )
    receipt, raw, path = matching[0]
    scenarios = receipt.get("scenarios")
    if (
        receipt.get("verdict") != "PASS"
        or receipt.get("result") != "PASS"
        or receipt.get("package_006_measurement_launched") is not False
        or receipt.get("package_007_measurement_launched") is not False
        or receipt.get("package_009_measurement_launched") is not False
        or receipt.get("network_activity") is not False
        or receipt.get("preserved_source_traversal") is not False
        or receipt.get("fresh_production_spool") is not False
        or not isinstance(scenarios, list)
        or {row.get("scenario") for row in scenarios} != expected_scenarios
        or any(row.get("expected_outcome_met") is not True for row in scenarios)
    ):
        raise RuntimeError("lifecycle qualification receipt does not prove all required scenarios")
    delayed = next(row for row in scenarios if row["scenario"] == "delayed-progress")
    if (
        delayed.get("startup_heartbeat_count", 0) < 2
        or delayed.get("active_heartbeat_count", 0) < 1
        or delayed.get("starting_to_active_observed") is not True
        or delayed.get("measurement_child_launch_count") != 1
    ):
        raise RuntimeError("delayed-progress receipt lacks repeated STARTING then ACTIVE proof")
    output_state = receipt.get("package006_production_output_before_after")
    if (
        not isinstance(output_state, dict)
        or output_state.get("unchanged") is not True
        or output_state.get("directory_preexisted") is not True
        or output_state.get("before") != output_state.get("after")
    ):
        raise RuntimeError(
            "qualification did not prove Package 006 terminal output stayed unchanged"
        )
    expected_output = output_state["after"]
    actual_output = _tree_snapshot(PACKAGE006_OUTPUT)
    if expected_output != actual_output:
        raise RuntimeError(
            "Package 006 terminal output differs from lifecycle qualification snapshot"
        )
    package007_state = receipt.get("package007_terminal_output_before_after")
    if (
        not isinstance(package007_state, dict)
        or package007_state.get("unchanged") is not True
        or package007_state.get("directory_preexisted") is not True
        or package007_state.get("before") != package007_state.get("after")
    ):
        raise RuntimeError("qualification did not prove Package 007 output stayed unchanged")
    if package007_state["after"] != _tree_snapshot(PACKAGE007_OUTPUT):
        raise RuntimeError("Package 007 output differs from the synthetic qualification snapshot")
    package008_state = receipt.get("package008_production_output_before_after")
    if (
        not isinstance(package008_state, dict)
        or package008_state.get("unchanged") is not True
        or package008_state.get("directory_preexisted") is not True
        or package008_state.get("before") != package008_state.get("after")
        or package008_state["after"] != _tree_snapshot(PACKAGE008_OUTPUT)
    ):
        raise RuntimeError("Package 008 output differs from the startup qualification snapshot")
    package009_state = receipt.get("package009_production_output_before_after")
    if (
        not isinstance(package009_state, dict)
        or package009_state.get("unchanged") is not True
        or package009_state.get("directory_preexisted") is not False
        or package009_state.get("before") != []
        or package009_state.get("after") != []
        or (
            ROOT / "evidence/OV1-001/owner_pilot_runs/R4B1C2-INSTRUMENTED-RESOURCE-GAP-009"
        ).exists()
    ):
        raise RuntimeError("Package 009 output was not absent throughout synthetic qualification")
    relative_path = str(path.relative_to(ROOT)).replace("\\", "/")
    return receipt, hashlib.sha256(raw).hexdigest(), relative_path


def _tree_snapshot(directory: Path) -> list[dict[str, Any]]:
    if not directory.is_dir() or directory.is_symlink():
        raise RuntimeError(f"preserved Package 006 output is missing or linked: {directory}")
    records = []
    for path in sorted(directory.rglob("*")):
        if path.is_symlink():
            raise RuntimeError(f"linked Package 006 output member: {path}")
        if path.is_file():
            records.append(
                {
                    "path": path.relative_to(directory).as_posix(),
                    "bytes": path.stat().st_size,
                    "sha256": _sha256(path),
                }
            )
    return records


def _check_package006_consumption() -> dict[str, Any]:
    for path, expected in (
        (PACKAGE006_AUTHORIZATION, PACKAGE006_AUTHORIZATION_SHA256),
        (PACKAGE006_MARKER, PACKAGE006_MARKER_SHA256),
    ):
        if path.is_symlink() or not path.is_file() or _sha256(path) != expected:
            raise RuntimeError(f"consumed Package 006 external evidence changed: {path}")
    terminal_raw = PACKAGE006_TERMINAL.read_bytes()
    terminal = json.loads(terminal_raw)
    marker = json.loads(PACKAGE006_MARKER.read_bytes())
    if (
        terminal.get("result") != "INCOMPLETE"
        or terminal.get("terminal_reason") != "FINAL_PROCESS_ACCOUNTING_FAILURE"
        or terminal.get("delivery_head") != PACKAGE006_DELIVERY_HEAD
        or terminal.get("package_sha256") != PACKAGE006_SHA256
        or terminal.get("authorization_receipt_sha256") != PACKAGE006_AUTHORIZATION_SHA256
        or terminal.get("progress_available") is not False
        or terminal.get("io_ledger_classification_complete") is not False
        or marker.get("attempt_consumed") is not True
        or marker.get("no_retry") is not True
        or marker.get("measurement_child_started") is not False
    ):
        raise RuntimeError("Package 006 is not the expected consumed incomplete one-use attempt")
    forensic = PACKAGE006_FORENSIC_RECEIPT
    if forensic.is_symlink() or not forensic.is_file():
        raise RuntimeError("Package 006 lifecycle forensic repair receipt is missing or linked")
    forensic_receipt = json.loads(forensic.read_bytes())
    forensic_package = forensic_receipt.get("package006", {})
    forensic_terminal = forensic_package.get("terminal", {})
    forensic_authorization = forensic_package.get("owner_authorization", {})
    forensic_consumption = forensic_package.get("one_use", {})
    terminal_sha = hashlib.sha256(terminal_raw).hexdigest()
    if (
        forensic_receipt.get("result") != "PACKAGE006_INCOMPLETE_LIFECYCLE_REPAIR_QUALIFIED"
        or forensic_terminal.get("sha256") != terminal_sha
        or forensic_authorization.get("sha256") != PACKAGE006_AUTHORIZATION_SHA256
        or forensic_consumption.get("marker_sha256") != PACKAGE006_MARKER_SHA256
    ):
        raise RuntimeError("Package 006 forensic receipt does not bind its consumed attempt")
    return {
        "package_id": terminal.get("package_id"),
        "package_sha256": PACKAGE006_SHA256,
        "delivery_head": PACKAGE006_DELIVERY_HEAD,
        "result": terminal.get("result"),
        "terminal_reason": terminal.get("terminal_reason"),
        "authorization_receipt_sha256": PACKAGE006_AUTHORIZATION_SHA256,
        "consumption_marker_sha256": PACKAGE006_MARKER_SHA256,
        "terminal_receipt_sha256": terminal_sha,
        "attempt_consumed": True,
        "retry_permitted": False,
        "measurement_progress_available": False,
        "workload_traversal_admissible": False,
        "io_ledger_classification_complete": False,
        "forensic_receipt_sha256": _sha256(forensic),
    }


def _check_package007_consumption() -> dict[str, Any]:
    pinned_files = (
        (PACKAGE007_PACKAGE, PACKAGE007_SHA256),
        (PACKAGE007_PREPARATION_RECEIPT, PACKAGE007_PREPARATION_RECEIPT_SHA256),
        (PACKAGE007_ADJUDICATION_RECEIPT, PACKAGE007_ADJUDICATION_RECEIPT_SHA256),
        (PACKAGE007_AUTHORIZATION, PACKAGE007_AUTHORIZATION_SHA256),
        (PACKAGE007_MARKER, PACKAGE007_MARKER_SHA256),
        (PACKAGE007_PRELAUNCH, PACKAGE007_PRELAUNCH_SHA256),
    )
    for path, expected in pinned_files:
        if path.is_symlink() or not path.is_file() or _sha256(path) != expected:
            raise RuntimeError(f"immutable Package 007 evidence changed or is missing: {path}")

    package_raw = PACKAGE007_PACKAGE.read_bytes()
    package = json.loads(package_raw)
    prep = json.loads(PACKAGE007_PREPARATION_RECEIPT.read_bytes())
    adjudication = json.loads(PACKAGE007_ADJUDICATION_RECEIPT.read_bytes())
    authorization = json.loads(PACKAGE007_AUTHORIZATION.read_bytes())
    marker = json.loads(PACKAGE007_MARKER.read_bytes())
    prelaunch = json.loads(PACKAGE007_PRELAUNCH.read_bytes())
    terminal_path = PACKAGE007_OUTPUT / "owner-resource-terminal-receipt.json"
    terminal_raw = terminal_path.read_bytes()
    terminal = json.loads(terminal_raw)
    attempt = adjudication.get("attempt", {})
    io_accounting = adjudication.get("io_accounting", {})
    gaps = adjudication.get("resource_gap_adjudication", {})
    source_spool = adjudication.get("source_and_spool", {})

    if (
        hashlib.sha256(package_raw).hexdigest() != PACKAGE007_SHA256
        or package.get("package_id") != "OV1-001-R4B1C2-INSTRUMENTED-RESOURCE-GAP-007"
        or prep.get("package_id") != package.get("package_id")
        or prep.get("package_sha256") != PACKAGE007_SHA256
        or prep.get("verdict") != "PASS"
        or adjudication.get("result") != "INCOMPLETE"
        or adjudication.get("verdict") != "PASS_WITH_BLOCKERS"
        or attempt.get("attempt_id") != PACKAGE007_ATTEMPT_ID
        or attempt.get("package_id") != package.get("package_id")
        or attempt.get("package_sha256") != PACKAGE007_SHA256
        or attempt.get("launch_head") != PACKAGE007_DELIVERY_HEAD
        or attempt.get("authorization_consumed") is not True
        or attempt.get("no_retry") is not True
        or attempt.get("owner_authorization_sha256") != PACKAGE007_AUTHORIZATION_SHA256
        or adjudication.get("terminal_reason") != "CHILD_EXITED_BEFORE_PROGRESS"
        or prep.get("r4b2_ready") is not False
        or prep.get("r4b2_launched") is not False
        or prep.get("owner_authorization_present") is not False
        or terminal.get("attempt_id") != PACKAGE007_ATTEMPT_ID
        or terminal.get("package_id") != package.get("package_id")
        or terminal.get("package_sha256") != PACKAGE007_SHA256
        or terminal.get("delivery_head") != PACKAGE007_DELIVERY_HEAD
        or terminal.get("result") != "INCOMPLETE"
        or terminal.get("terminal_reason") != "CHILD_EXITED_BEFORE_PROGRESS"
        or terminal.get("authorization_receipt_sha256") != PACKAGE007_AUTHORIZATION_SHA256
        or terminal.get("progress_available") is not False
        or terminal.get("io_ledger_classification_complete") is not False
        or authorization.get("owner_authorized") is not True
        or authorization.get("attempt_count") != 1
        or authorization.get("package_id") != package.get("package_id")
        or authorization.get("package_sha256") != PACKAGE007_SHA256
        or authorization.get("delivery_head") != PACKAGE007_DELIVERY_HEAD
        or authorization.get("automatic_retry") is not False
        or authorization.get("automatic_r4b2_launch") is not False
        or marker.get("attempt_consumed") is not True
        or marker.get("no_retry") is not True
        or marker.get("measurement_child_started") is not False
        or marker.get("package_id") != package.get("package_id")
        or marker.get("package_sha256") != PACKAGE007_SHA256
        or io_accounting.get("ledger_closed") is not False
        or io_accounting.get("write_discrepancy_bytes") != 206
        or gaps.get("r4b2_ready") is not False
        or gaps.get("any_empirical_gap_closed") is not False
        or gaps.get("complete_attempt_io_bound_closed") is not False
        or gaps.get("finite_full_workload_timing_bound_closed") is not False
        or gaps.get("full_attempt_lifetime_rss_envelope_closed") is not False
        or source_spool.get("manifest_files_match_pins") is not True
        or source_spool.get("measurement_payload_traversal") is not False
        or source_spool.get("full_source_and_spool_payload_rehashed_after_attempt") is not False
    ):
        raise RuntimeError(
            "Package 007 is not the expected consumed incomplete nonreusable attempt"
        )

    prelaunch_result = prelaunch.get("wrapper_stdout_json", {})
    postconditions = prelaunch.get("postconditions", {})
    if (
        prelaunch.get("wrapper_exit_code") != 0
        or prelaunch_result.get("PRELAUNCH_VALIDATION") != "PASS"
        or prelaunch_result.get("CHILD_STARTED") != "NO"
        or prelaunch_result.get("head") != PACKAGE007_DELIVERY_HEAD
        or prelaunch_result.get("package_sha256") != PACKAGE007_SHA256
        or postconditions.get("package007_authorization_present") is not False
        or postconditions.get("package007_consumption_marker_present") is not False
        or postconditions.get("package007_output_directory_exists") is not False
    ):
        raise RuntimeError("Package 007's preserved final prelaunch record does not validate")

    frozen_files = adjudication.get("frozen_artifact_hashes", {}).get("files")
    if not isinstance(frozen_files, list) or len(frozen_files) != 12:
        raise RuntimeError("Package 007 frozen output inventory is incomplete")
    for record in frozen_files:
        raw_path = Path(record["path"])
        path = raw_path if raw_path.is_absolute() else ROOT / raw_path
        if (
            path.is_symlink()
            or not path.is_file()
            or path.stat().st_size != record.get("bytes")
            or _sha256(path) != record.get("sha256")
        ):
            raise RuntimeError(f"immutable Package 007 frozen artifact changed: {path}")

    terminal_sha = hashlib.sha256(terminal_raw).hexdigest()
    if terminal_sha != "00042b761b2de9bcb111267c60eeeb056a3cd87619a745d7c057da9aa861f22f":
        raise RuntimeError("Package 007 terminal receipt hash differs from adjudication")
    return {
        "package_id": package.get("package_id"),
        "package_sha256": PACKAGE007_SHA256,
        "preparation_receipt_sha256": PACKAGE007_PREPARATION_RECEIPT_SHA256,
        "adjudication_receipt_sha256": PACKAGE007_ADJUDICATION_RECEIPT_SHA256,
        "delivery_head": PACKAGE007_DELIVERY_HEAD,
        "attempt_id": PACKAGE007_ATTEMPT_ID,
        "result": terminal.get("result"),
        "terminal_reason": terminal.get("terminal_reason"),
        "authorization_receipt_sha256": PACKAGE007_AUTHORIZATION_SHA256,
        "consumption_marker_sha256": PACKAGE007_MARKER_SHA256,
        "prelaunch_receipt_sha256": PACKAGE007_PRELAUNCH_SHA256,
        "terminal_receipt_sha256": terminal_sha,
        "frozen_output_file_count": len(frozen_files),
        "attempt_consumed": True,
        "retry_permitted": False,
        "measurement_progress_available": False,
        "workload_traversal_admissible": False,
        "io_ledger_closed": False,
        "r4b2_ready": False,
    }


def _check_package008_consumption() -> dict[str, Any]:
    pinned_receipts = (
        (PACKAGE008_PACKAGE, PACKAGE008_SHA256),
        (PACKAGE008_PREPARATION_RECEIPT, PACKAGE008_PREPARATION_RECEIPT_SHA256),
        (PACKAGE008_ADJUDICATION_RECEIPT, PACKAGE008_ADJUDICATION_RECEIPT_SHA256),
        (PACKAGE008_RECONCILIATION_RECEIPT, PACKAGE008_RECONCILIATION_RECEIPT_SHA256),
        (PACKAGE008_REPAIR_RECEIPT, PACKAGE008_REPAIR_RECEIPT_SHA256),
    )
    for path, expected in pinned_receipts:
        if path.is_symlink() or not path.is_file() or _sha256(path) != expected:
            raise RuntimeError(f"immutable Package 008 receipt changed or is missing: {path}")

    package_raw = PACKAGE008_PACKAGE.read_bytes()
    package = json.loads(package_raw)
    preparation = json.loads(PACKAGE008_PREPARATION_RECEIPT.read_bytes())
    adjudication = json.loads(PACKAGE008_ADJUDICATION_RECEIPT.read_bytes())
    reconciliation = json.loads(PACKAGE008_RECONCILIATION_RECEIPT.read_bytes())
    repair = json.loads(PACKAGE008_REPAIR_RECEIPT.read_bytes())
    if (
        hashlib.sha256(package_raw).hexdigest() != PACKAGE008_SHA256
        or package.get("package_id") != "OV1-001-R4B1C2-INSTRUMENTED-RESOURCE-GAP-008"
        or package.get("code_commit") != PACKAGE008_CODE_COMMIT
        or package.get("source_bytes") != 2_489_906_215
        or preparation.get("package_sha256") != PACKAGE008_SHA256
        or preparation.get("verdict") != "PASS"
        or adjudication.get("package_id") != package.get("package_id")
        or adjudication.get("package_sha256") != PACKAGE008_SHA256
        or adjudication.get("authorization_consumed") is not True
        or adjudication.get("child_started") is not True
        or adjudication.get("terminal_result") != "INCOMPLETE"
        or adjudication.get("terminal_reason") != "CHILD_NONZERO_EXIT"
        or adjudication.get("retry_permitted") is not False
        or adjudication.get("measurement_complete") is not False
        or adjudication.get("r4b2_ready") is not False
        or adjudication.get("r4b2_launched") is not False
        or adjudication.get("live") != "BLOCKED"
        or repair.get("verdict") != "PASS_BOUNDED_SOURCE_BYTE_ACCOUNTING_REPAIR"
        or repair.get("implementation_commit_sha") != "e95b34bbd64a25643bef5e6a51ab988668ecd69c"
        or repair.get("real_source_metadata_check", {}).get("selected_file_count") != 51
        or repair.get("real_source_metadata_check", {}).get("aggregate_bytes") != 2_489_906_215
        or repair.get("real_source_metadata_check", {}).get("duplicate_selected_paths") != 0
        or repair.get("real_source_metadata_check", {}).get("source_payload_bytes_read") != 0
        or repair.get("source_spool_immutability", {}).get("source_payload_bytes_read") != 0
        or reconciliation.get("verdict") != "PASS_EXACT_ACCOUNTING_CAUSE_IDENTIFIED"
        or reconciliation.get("source_identity", {}).get("source_identity")
        != package.get("source_identity")
        or repair.get("package008_immutability", {}).get("artifact_count_verified") != 18
        or repair.get("package008_immutability", {}).get("artifact_hashes_unchanged") is not True
    ):
        raise RuntimeError("Package 008 or its repaired source-byte evidence contradicts its pins")

    frozen = repair.get("package008_immutability", {}).get("artifacts")
    if not isinstance(frozen, list) or len(frozen) != 18:
        raise RuntimeError("Package 008 frozen artifact inventory is incomplete")
    for artifact in frozen:
        path = Path(artifact["path"])
        if (
            path.is_symlink()
            or not path.is_file()
            or path.stat().st_size != artifact.get("bytes")
            or _sha256(path) != artifact.get("sha256")
        ):
            raise RuntimeError(f"immutable Package 008 artifact changed: {path}")

    for relative, expected in package.get("code_sha256", {}).items():
        raw = subprocess.run(
            ["git", "-C", str(ROOT), "show", f"{PACKAGE008_CODE_COMMIT}:{relative}"],
            check=True,
            capture_output=True,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        ).stdout
        if hashlib.sha256(raw).hexdigest() != expected:
            raise RuntimeError(f"Package 008 historical code pin differs: {relative}")

    return {
        "package_id": package.get("package_id"),
        "package_sha256": PACKAGE008_SHA256,
        "code_commit": PACKAGE008_CODE_COMMIT,
        "preparation_receipt_sha256": PACKAGE008_PREPARATION_RECEIPT_SHA256,
        "adjudication_receipt_sha256": PACKAGE008_ADJUDICATION_RECEIPT_SHA256,
        "reconciliation_receipt_sha256": PACKAGE008_RECONCILIATION_RECEIPT_SHA256,
        "repair_receipt_sha256": PACKAGE008_REPAIR_RECEIPT_SHA256,
        "attempt_id": adjudication.get("attempt_id"),
        "terminal_result": adjudication.get("terminal_result"),
        "terminal_reason": adjudication.get("terminal_reason"),
        "authorization_consumed": True,
        "retry_permitted": False,
        "measurement_complete": False,
        "traversal_a_started": adjudication.get("traversal_a_started"),
        "traversal_b_started": adjudication.get("traversal_b_started"),
        "frozen_artifact_count": len(frozen),
        "all_frozen_artifacts_match": True,
        "historical_code_pin_count": len(package.get("code_sha256", {})),
        "historical_code_pins_match": True,
        "r4b2_ready": False,
        "r4b2_launched": False,
        "live": "BLOCKED",
    }


def prepare(code_commit: str) -> dict[str, Any]:
    if len(code_commit) != 40 or any(ch not in "0123456789abcdef" for ch in code_commit):
        raise RuntimeError("code commit must be a lowercase full Git SHA")
    if _git("branch", "--show-current") != BRANCH:
        raise RuntimeError("Package 009 preparation is on the wrong branch")
    if _git("rev-parse", "HEAD") != code_commit or _git("rev-parse", "main") != MAIN:
        raise RuntimeError("code commit or main identity differs from the pinned repository state")
    _git("merge-base", "--is-ancestor", REPAIRED_LAUNCHER_COMMIT, code_commit)
    _git("merge-base", "--is-ancestor", "e95b34bbd64a25643bef5e6a51ab988668ecd69c", code_commit)
    if _git("status", "--porcelain=v1", "--untracked-files=all"):
        raise RuntimeError("Package 009 must be prepared from a clean code commit")
    from tools.ai_harness.manifest import verify_manifest

    manifest_result = verify_manifest(ROOT)
    if manifest_result.get("result") != "PASS":
        raise RuntimeError("code-commit integrity manifest does not verify")
    upstream = f"origin/{BRANCH}"
    probe = subprocess.run(
        ["git", "-C", str(ROOT), "show-ref", "--verify", "--quiet", f"refs/remotes/{upstream}"],
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    if probe.returncode != 0:
        raise RuntimeError(f"cached upstream ref is unavailable: {upstream}")
    behind = int(_git("rev-list", "--count", f"HEAD..{upstream}"))
    if behind != 0:
        raise RuntimeError(f"current branch is behind cached upstream by {behind} commit(s)")
    if PREP.exists() or (ROOT / OUTPUT_RELATIVE).exists():
        raise RuntimeError("Package 009 preparation or production output path already exists")

    p005_raw = P005_PACKAGE.read_bytes()
    if hashlib.sha256(p005_raw).hexdigest() != P005_SHA256:
        raise RuntimeError("consumed Package 005 bytes differ from the pinned baseline")
    p005 = json.loads(p005_raw)
    if p005.get("package_005_launched") is not False or p005.get("package_id") != (
        "OV1-001-R4B1C2-INSTRUMENTED-RESOURCE-GAP-005"
    ):
        raise RuntimeError("Package 005 template is not the expected immutable prepared package")
    startup_receipt, startup_sha, startup_path = _check_startup_receipt()
    package006_disposition = _check_package006_consumption()
    package007_disposition = _check_package007_consumption()
    package008_disposition = _check_package008_consumption()
    package005_preservation = _preserved_package005()

    from tools.market_data import profile_r4b1c2_resource_gap009 as profile

    source_metadata = profile.validate_source_metadata()
    output = ROOT / OUTPUT_RELATIVE
    package: dict[str, Any] = p005
    package.update(
        {
            "task_id": profile.TASK_ID,
            "package_id": profile.PACKAGE_ID,
            "package_path": str(PACKAGE.resolve()),
            "output_directory": str(output),
            "branch": BRANCH,
            "expected_main": MAIN,
            "upstream_ref": f"origin/{BRANCH}",
            "code_commit": code_commit,
            "expected_code_head": code_commit,
            "expected_package_parent": code_commit,
            "repaired_launcher_base_commit": REPAIRED_LAUNCHER_COMMIT,
            "package_005_launched": True,
            "package_006_launched": True,
            "package_007_launched": True,
            "package_008_launched": True,
            "package_009_launched": False,
            "r4b2_launched": False,
            "owner_resource_gap_measurement_authorization_present": False,
            "progress_heartbeat_seconds": 5,
            "progress_startup_timeout_seconds": 10,
            "progress_runtime_stale_timeout_seconds": 15,
            "source_selected_file_count": source_metadata["selected_file_count"],
            "source_selected_file_names_sha256": source_metadata["selected_file_names_sha256"],
            "source_selected_file_contract": profile.SOURCE_SELECTION_CONTRACT,
            "source_selected_duplicate_path_count": source_metadata["duplicate_selected_paths"],
            "source_bytes": source_metadata["selected_bytes"],
            "owner_authorization_receipt_path_rule": (
                r"LOCALAPPDATA\OV1\R4B1C2-Package009-authorization.json"
            ),
            "persistent_one_use_marker_path_rule": profile.PERSISTENT_ONE_USE_MARKER_PATH_RULE,
            "allowed_delivery_paths": sorted(profile.ALLOWED_DELIVERY_PATHS),
            "command_delivery": (
                "The final owner handoff supplies literal final delivery HEAD and package SHA-256. "
                "The external final prelaunch record binds both identities; no dynamic identity "
                "calculation or self-referential package field is used."
            ),
            "owner_command_exact": (
                "See the final handoff for the exact command with literal ExpectedHead and "
                "PackageSha256 values, plus the Package009 authorization receipt path."
            ),
            "prelaunch_only_command": (
                "pwsh -NoProfile -File tools/market_data/run_r4b1c2_resource_gap.ps1 "
                "-ExpectedHead <literal delivery HEAD> -PackageSha256 <literal Package009 SHA-256> "
                "-PrelaunchOnly; its external receipt records both values."
            ),
            "external_final_delivery_identity_binding": (
                "The immutable package cannot contain its own SHA-256 or the final commit SHA "
                "that includes its bytes. The actual final HEAD and exact package byte hash are "
                "therefore jointly attested by the external production prelaunch receipt and "
                "the final handoff; the wrapper verifies the literal supplied HEAD, package "
                "digest, direct code parent, allowlisted delivery tree, code pins, and clean tree."
            ),
            "package_005_preservation": {
                "disposition": "CONSUMED_INCOMPLETE_NONREUSABLE; immutable and not retried",
                "artifacts": package005_preservation,
            },
            "package_006_disposition": {
                **package006_disposition,
                "disposition": "CONSUMED_INCOMPLETE_NONREUSABLE; immutable and not retried",
                "terminal_output_files": startup_receipt[
                    "package006_production_output_before_after"
                ]["after"],
            },
            "package_007_disposition": {
                **package007_disposition,
                "disposition": "CONSUMED_INCOMPLETE_NONREUSABLE; immutable and not retried",
                "frozen_output_files": startup_receipt["package007_terminal_output_before_after"][
                    "after"
                ],
            },
            "package_008_disposition": {
                **package008_disposition,
                "disposition": "CONSUMED_INCOMPLETE_NONREUSABLE; immutable and not retried",
            },
            "startup_qualification": {
                "receipt_path": startup_path,
                "receipt_sha256": startup_sha,
                "result": "PASS",
                "scenarios": [row["scenario"] for row in startup_receipt["scenarios"]],
                "package_007_measurement_launched": False,
                "package_008_measurement_launched": False,
                "package_009_launched": False,
                "network_activity": False,
                "preserved_source_traversal": False,
                "fresh_production_spool": False,
            },
        }
    )
    package["cancel_command"] = str(package["cancel_command"]).replace(
        "Do not rerun this package", "Do not launch or rerun Package 009"
    )

    old_output = str(ROOT / P005_OUTPUT_RELATIVE)
    new_output = str(output)
    artifacts = package.get("artifact_paths")
    if not isinstance(artifacts, dict):
        raise RuntimeError("Package 005 artifact path map is malformed")
    for name, value in tuple(artifacts.items()):
        if not isinstance(value, str) or not value.startswith(old_output + os.sep):
            raise RuntimeError(f"Package 005 artifact path is not beneath its output: {name}")
        artifacts[name] = new_output + value[len(old_output) :]
    artifacts["heartbeat_history"] = str(output / "owner-wrapper-heartbeat-history.jsonl")

    binding = package.get("expected_head_binding")
    if not isinstance(binding, dict):
        raise RuntimeError("Package 005 expected HEAD binding is malformed")
    binding.update(
        {
            "code_commit_head": code_commit,
            "delivery_commit_parent": code_commit,
            "delivery_commit_paths": sorted(profile.ALLOWED_DELIVERY_PATHS),
            "owner_command_expected_head": (
                "The final handoff and external prelaunch receipt bind the exact literal final "
                "delivery HEAD together with this package SHA. The wrapper requires this code "
                "commit as direct parent, exact allowlisted delivery paths, a clean tree, and "
                "the expected branch/main."
            ),
        }
    )

    old_hashes = package.get("code_sha256")
    if not isinstance(old_hashes, dict):
        raise RuntimeError("Package 005 code pin map is malformed")
    code_paths = set(old_hashes) | CODE_PATHS
    package["code_sha256"] = {relative: _sha256(ROOT / relative) for relative in sorted(code_paths)}
    for relative in package["code_sha256"]:
        path = ROOT / relative
        if path.is_symlink() or not path.is_file() or not path.resolve().is_relative_to(ROOT):
            raise RuntimeError(
                f"code pin path is missing, linked, or outside repository: {relative}"
            )

    package_bytes = (
        json.dumps(package, sort_keys=True, indent=2, ensure_ascii=False) + "\n"
    ).encode("utf-8")
    package_sha = hashlib.sha256(package_bytes).hexdigest()
    local_app_data = os.environ.get("LOCALAPPDATA")
    if not local_app_data:
        raise RuntimeError("LOCALAPPDATA is required to verify Package 009 authorization absence")
    external_root = Path(local_app_data) / "OV1"
    authorization_path = external_root / "R4B1C2-Package009-authorization.json"
    marker_path = external_root / f"R4B1C2-Package009-{package_sha}.consumed.json"
    if authorization_path.exists() or marker_path.exists():
        raise RuntimeError("Package 009 authorization or one-use marker already exists")
    prep_record = {
        "task_id": profile.TASK_ID,
        "verdict": "PASS",
        "commands": [
            ".venv/Scripts/python.exe -m pytest -q tests/test_r4b1c2_resource_gap.py",
            ".venv/Scripts/python.exe -m pytest -q tests/test_r4b1c2_resource.py",
            ".venv/Scripts/python.exe -m pytest -q tests/test_r4b1c2_source_byte_accounting.py "
            "tests/test_r4b1c2_package009.py",
            "profile.validate_package(PACKAGE, package_sha) and "
            "profile.validate_source_metadata(validated_package)",
            "pwsh -NoProfile -File tests/test_r4b1c2_resource_gap_helpers.ps1",
            "pwsh -NoProfile -File tests/test_r4b1c2_resource_gap_native.ps1",
            "pwsh -NoProfile -File tests/test_r4b1c2_resource_gap_package009_startup.ps1",
            ".venv/Scripts/ruff.exe check tools/market_data/prepare_r4b1c2_package009.py "
            "tools/market_data/profile_r4b1c2_resource_gap009.py tests/test_r4b1c2_package009.py "
            "tests/test_r4b1c2_resource_gap.py tests/test_r4b1c2_source_byte_accounting.py "
            "tests/fixtures/r4b1c2_delayed_progress_child.py",
            "PowerShell: $env:MYPYPATH='src'; .venv\\Scripts\\mypy.exe --strict "
            "--explicit-package-bases --follow-imports=skip "
            "tools/market_data/prepare_r4b1c2_package009.py "
            "tools/market_data/profile_r4b1c2_resource_gap009.py "
            "tests/test_r4b1c2_package009.py",
            ".venv/Scripts/python.exe -m py_compile tools/market_data/prepare_r4b1c2_package009.py "
            "tools/market_data/profile_r4b1c2_resource_gap009.py tests/test_r4b1c2_package009.py "
            "tools/market_data/qualify_r4_replay.py tests/test_r4b1c2_resource_gap.py "
            "tests/fixtures/r4b1c2_delayed_progress_child.py",
            ".venv/Scripts/python.exe tools/ai_harness/manifest.py verify",
            ".venv/Scripts/python.exe tools/market_data/r4_resource_plan.py --validate "
            "evidence/OV1-001/R4B1C_RESOURCE_CONTRACT/r4b2-resource-plan-v1.json",
            ".venv/Scripts/python.exe tools/ai_harness/preflight.py",
            f".venv/Scripts/python.exe tools/market_data/prepare_r4b1c2_package009.py "
            f"--code-commit {code_commit}",
        ],
        "artifacts": [
            str(PACKAGE.relative_to(ROOT)).replace("\\", "/"),
            str(RECEIPT.relative_to(ROOT)).replace("\\", "/"),
            startup_path,
            str(PACKAGE006_FORENSIC_RECEIPT.relative_to(ROOT)).replace("\\", "/"),
            str(PACKAGE007_ADJUDICATION_RECEIPT.relative_to(ROOT)).replace("\\", "/"),
            str(PACKAGE008_PACKAGE.relative_to(ROOT)).replace("\\", "/"),
            str(PACKAGE008_PREPARATION_RECEIPT.relative_to(ROOT)).replace("\\", "/"),
            str(PACKAGE008_ADJUDICATION_RECEIPT.relative_to(ROOT)).replace("\\", "/"),
            str(PACKAGE008_RECONCILIATION_RECEIPT.relative_to(ROOT)).replace("\\", "/"),
            str(PACKAGE008_REPAIR_RECEIPT.relative_to(ROOT)).replace("\\", "/"),
        ],
        "claims": [
            {
                "claim": (
                    "Package 009 preserves the exact locked A+B workload, source identity, "
                    "non-executable Plan v1, resource limits, and single-use/no-retry scope."
                ),
                "evidence": (
                    f"Package SHA-256 {package_sha}; exact package JSON and source/plan fields."
                ),
            },
            {
                "claim": (
                    "The startup null-progress defect is qualified through the production "
                    "wrapper and native supervisor, including repeated STARTING heartbeats "
                    "before delayed valid progress and transition to ACTIVE."
                ),
                "evidence": (f"{startup_path} SHA-256 {startup_sha}."),
            },
            {
                "claim": (
                    "Packages 005, 006, 007, and 008 remain consumed, incomplete, and "
                    "nonreusable; Package 008 frozen evidence is byte-identical, Package 009 "
                    "is prepared without launch, and no Package 009 owner authorization is present."
                ),
                "evidence": (
                    "package_005_preservation, package_006_disposition, "
                    "package_007_disposition, package_008_disposition, and "
                    "startup_qualification objects in owner-run-package.json; Package 009 "
                    "output/auth/marker remain absent."
                ),
            },
            {
                "claim": (
                    "Package and final delivery identity avoid self-reference: the package "
                    "pins its code commit and allowed delivery shape, while the final external "
                    "prelaunch receipt and handoff bind literal final HEAD plus exact "
                    "package digest."
                ),
                "evidence": (
                    "expected_head_binding, external_final_delivery_identity_binding, and "
                    "final production prelaunch record."
                ),
            },
        ],
        "schema": "ov1.r4b1c2.package009.preparation.v1",
        "code_commit": code_commit,
        "repaired_launcher_base_commit": REPAIRED_LAUNCHER_COMMIT,
        "repaired_launcher_sha256": package["code_sha256"][
            "tools/market_data/run_r4b1c2_resource_gap.ps1"
        ],
        "package_id": profile.PACKAGE_ID,
        "package_sha256": package_sha,
        "package_bytes": len(package_bytes),
        "package_code_sha256": package["code_sha256"],
        "package_profile_validation": "PASS",
        "package005_preservation": package005_preservation,
        "package006_disposition": package006_disposition,
        "package007_disposition": package007_disposition,
        "package008_disposition": package008_disposition,
        "source_selection_qualification": source_metadata,
        "startup_qualification_receipt_sha256": startup_sha,
        "manifest_verification": "PASS",
        "prelaunch_validation": "PENDING_FINAL_DELIVERY_COMMIT",
        "post_delivery_prelaunch_record": (
            "Written outside Git after the final delivery commit with literal delivery HEAD "
            "and package SHA-256."
        ),
        "child_started": False,
        "package_006_launched": True,
        "package_007_launched": True,
        "package_008_launched": True,
        "package_009_launched": False,
        "owner_authorization_present": False,
        "consumption_marker_present": False,
        "measurement_output_present": False,
        "automatic_retry": False,
        "r4b2_ready": False,
        "r4b2_launched": False,
        "network_or_private_activity": False,
        "prepared_package_bytes_sha256": package_sha,
    }

    PREP.mkdir(parents=True, exist_ok=False)
    PACKAGE.write_bytes(package_bytes)
    validated_package = profile.validate_package(PACKAGE, package_sha)
    validated_source_metadata = profile.validate_source_metadata(validated_package)
    if validated_source_metadata != source_metadata:
        raise RuntimeError(
            "serialized Package 009 source contract differs from preparation metadata"
        )
    RECEIPT.write_text(
        json.dumps(prep_record, sort_keys=True, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    return {
        "package_id": profile.PACKAGE_ID,
        "package_sha256": package_sha,
        "package_bytes": len(package_bytes),
        "code_commit": code_commit,
        "package_path": str(PACKAGE),
        "receipt_path": str(RECEIPT),
        "package_009_launched": False,
        "owner_authorization_present": False,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--code-commit", required=True)
    args = parser.parse_args()
    try:
        print(json.dumps(prepare(args.code_commit), sort_keys=True, indent=2))
    except (OSError, RuntimeError, ValueError, subprocess.CalledProcessError) as exc:
        print(f"PACKAGE009_PREPARATION=FAIL: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
