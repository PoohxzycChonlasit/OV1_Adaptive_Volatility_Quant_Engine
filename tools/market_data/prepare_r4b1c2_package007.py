"""Prepare the immutable Package 007 from the consumed Package 005 contract."""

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
PREP = ROOT / "evidence/OV1-001/R4B1C2_INSTRUMENTED_RESOURCE_GAP_007_PREP"
PACKAGE = PREP / "owner-run-package.json"
RECEIPT = PREP / ("OV1-001_R4B1C2_INSTRUMENTED_RESOURCE_GAP_007_PREPARATION_EVIDENCE_RECEIPT.json")
STARTUP_RECEIPT_ROOT = ROOT / ("evidence/OV1-001/R4B1C2_PACKAGE006_JOB_NOTIFICATION_QUALIFICATION")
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
P005_SHA256 = "7f6f8fb30df55363aff08ea3024754b41255d82dcdc2f1e4efe1c369ba70cdd3"
BRANCH = "task/ov1-001-historical-live-readonly-feasibility"
MAIN = "9daab97bfa9952436a649cceec78319cba2cb8bb"
OUTPUT_RELATIVE = Path("evidence/OV1-001/owner_pilot_runs/R4B1C2-INSTRUMENTED-RESOURCE-GAP-007")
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
    "tests/test_r4b1c2_resource_gap_startup.ps1",
    "tests/fixtures/r4b1c2_delayed_progress_child.py",
    "tools/market_data/prepare_r4b1c2_package007.py",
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
        "tools/market_data/profile_r4b1c2_resource_gap.py",
        "tests/test_r4b1c2_resource_gap_startup.ps1",
        "tests/test_r4b1c2_resource_gap_native.ps1",
        "tests/test_r4b1c2_resource_gap.py",
        "tests/fixtures/r4b1c2_delayed_progress_child.py",
        "tools/market_data/prepare_r4b1c2_package007.py",
    }
    matching: list[tuple[dict[str, Any], bytes, Path]] = []
    receipt_name = "OV1-001_R4B1C2_PACKAGE006_JOB_NOTIFICATION_QUALIFICATION_RECEIPT.json"
    candidates = STARTUP_RECEIPT_ROOT.rglob(receipt_name)
    for candidate in sorted(candidates):
        if not candidate.parent.name.startswith("REPAIR-JOB-EVENTS-"):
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


def prepare(code_commit: str) -> dict[str, Any]:
    if len(code_commit) != 40 or any(ch not in "0123456789abcdef" for ch in code_commit):
        raise RuntimeError("code commit must be a lowercase full Git SHA")
    if _git("branch", "--show-current") != BRANCH:
        raise RuntimeError("Package 007 preparation is on the wrong branch")
    if _git("rev-parse", "HEAD") != code_commit or _git("rev-parse", "main") != MAIN:
        raise RuntimeError("code commit or main identity differs from the pinned repository state")
    if _git("status", "--porcelain=v1", "--untracked-files=all"):
        raise RuntimeError("Package 007 must be prepared from a clean code commit")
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
        raise RuntimeError("Package 007 preparation or production output path already exists")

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
    package005_preservation = _preserved_package005()

    from tools.market_data import profile_r4b1c2_resource_gap as profile

    output = ROOT / OUTPUT_RELATIVE
    package: dict[str, Any] = p005
    package.update(
        {
            "task_id": "OV1-001-R4B1C2-INSTRUMENTED-RESOURCE-GAP-PACKAGE-007-PREPARATION",
            "package_id": profile.PACKAGE_ID,
            "package_path": str(PACKAGE.resolve()),
            "output_directory": str(output),
            "branch": BRANCH,
            "expected_main": MAIN,
            "upstream_ref": f"origin/{BRANCH}",
            "code_commit": code_commit,
            "expected_code_head": code_commit,
            "expected_package_parent": code_commit,
            "package_005_launched": True,
            "package_006_launched": True,
            "package_007_launched": False,
            "r4b2_launched": False,
            "owner_resource_gap_measurement_authorization_present": False,
            "progress_heartbeat_seconds": 5,
            "progress_startup_timeout_seconds": 10,
            "progress_runtime_stale_timeout_seconds": 15,
            "owner_authorization_receipt_path_rule": (
                r"LOCALAPPDATA\OV1\R4B1C2-Package007-authorization.json"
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
                "PackageSha256 values, plus the Package007 authorization receipt path."
            ),
            "prelaunch_only_command": (
                "The final production prelaunch command used literal final delivery HEAD and "
                "literal Package007 SHA-256; its external receipt records both values."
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
            "startup_qualification": {
                "receipt_path": startup_path,
                "receipt_sha256": startup_sha,
                "result": "PASS",
                "scenarios": [row["scenario"] for row in startup_receipt["scenarios"]],
                "package_007_launched": False,
                "network_activity": False,
                "preserved_source_traversal": False,
                "fresh_production_spool": False,
            },
        }
    )
    package["cancel_command"] = str(package["cancel_command"]).replace(
        "Do not rerun this package", "Do not launch or rerun Package 007"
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
        raise RuntimeError("LOCALAPPDATA is required to verify Package 007 authorization absence")
    external_root = Path(local_app_data) / "OV1"
    authorization_path = external_root / "R4B1C2-Package007-authorization.json"
    marker_path = external_root / f"R4B1C2-Package007-{package_sha}.consumed.json"
    if authorization_path.exists() or marker_path.exists():
        raise RuntimeError("Package 007 authorization or one-use marker already exists")
    prep_record = {
        "task_id": "OV1-001-R4B1C2-INSTRUMENTED-RESOURCE-GAP-PACKAGE-007-PREPARATION",
        "verdict": "PASS",
        "commands": [
            ".venv/Scripts/python.exe -m pytest -q tests/test_r4b1c2_resource_gap.py",
            ".venv/Scripts/python.exe -m pytest -q tests/test_r4b1c2_resource.py",
            "pwsh -NoProfile -File tests/test_r4b1c2_resource_gap_helpers.ps1",
            "pwsh -NoProfile -File tests/test_r4b1c2_resource_gap_native.ps1",
            "pwsh -NoProfile -File tests/test_r4b1c2_resource_gap_startup.ps1",
            ".venv/Scripts/ruff.exe check tools/market_data/prepare_r4b1c2_package007.py "
            "tools/market_data/profile_r4b1c2_resource_gap.py tests/test_r4b1c2_resource_gap.py "
            "tests/fixtures/r4b1c2_delayed_progress_child.py",
            "PowerShell: $env:MYPYPATH='src'; .venv\\Scripts\\mypy.exe --strict "
            "--explicit-package-bases --follow-imports=skip "
            "tools/market_data/prepare_r4b1c2_package007.py "
            "tests/fixtures/r4b1c2_delayed_progress_child.py",
            ".venv/Scripts/python.exe -m py_compile tools/market_data/prepare_r4b1c2_package007.py "
            "tools/market_data/profile_r4b1c2_resource_gap.py tests/test_r4b1c2_resource_gap.py "
            "tests/fixtures/r4b1c2_delayed_progress_child.py",
            ".venv/Scripts/python.exe tools/ai_harness/manifest.py verify",
            ".venv/Scripts/python.exe tools/market_data/r4_resource_plan.py --validate "
            "evidence/OV1-001/R4B1C_RESOURCE_CONTRACT/r4b2-resource-plan-v1.json",
            ".venv/Scripts/python.exe tools/ai_harness/preflight.py",
            f".venv/Scripts/python.exe tools/market_data/prepare_r4b1c2_package007.py "
            f"--code-commit {code_commit}",
        ],
        "artifacts": [
            str(PACKAGE.relative_to(ROOT)).replace("\\", "/"),
            str(RECEIPT.relative_to(ROOT)).replace("\\", "/"),
            startup_path,
            str(PACKAGE006_FORENSIC_RECEIPT.relative_to(ROOT)).replace("\\", "/"),
        ],
        "claims": [
            {
                "claim": (
                    "Package 007 preserves the exact locked A+B workload, source identity, "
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
                    "Package 005 remains consumed, incomplete, nonreusable, and byte-identical; "
                    "Package 006 is also consumed and incomplete, while Package 007 has not "
                    "been launched and no fresh owner authorization is present."
                ),
                "evidence": (
                    "package_005_preservation, package_006_disposition, and "
                    "startup_qualification objects in "
                    "owner-run-package.json; no Package 007 production output or marker exists."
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
        "schema": "ov1.r4b1c2.package007.preparation.v1",
        "code_commit": code_commit,
        "package_id": profile.PACKAGE_ID,
        "package_sha256": package_sha,
        "package_bytes": len(package_bytes),
        "package_code_sha256": package["code_sha256"],
        "package005_preservation": package005_preservation,
        "package006_disposition": package006_disposition,
        "startup_qualification_receipt_sha256": startup_sha,
        "manifest_verification": "PASS",
        "prelaunch_validation": "PENDING_FINAL_DELIVERY_COMMIT",
        "post_delivery_prelaunch_record": (
            "Written outside Git after the final delivery commit with literal delivery HEAD "
            "and package SHA-256."
        ),
        "child_started": False,
        "package_006_launched": True,
        "package_007_launched": False,
        "owner_authorization_present": False,
        "r4b2_ready": False,
        "r4b2_launched": False,
        "network_or_private_activity": False,
        "prepared_package_bytes_sha256": package_sha,
    }

    PREP.mkdir(parents=True, exist_ok=False)
    PACKAGE.write_bytes(package_bytes)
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
        "package_007_launched": False,
        "owner_authorization_present": False,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--code-commit", required=True)
    args = parser.parse_args()
    try:
        print(json.dumps(prepare(args.code_commit), sort_keys=True, indent=2))
    except (OSError, RuntimeError, ValueError, subprocess.CalledProcessError) as exc:
        print(f"PACKAGE007_PREPARATION=FAIL: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
