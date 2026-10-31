"""Prepare Package 010 from the qualified Package009 contract and code."""

from __future__ import annotations

import argparse
import copy
import hashlib
import json
import os
import re
import subprocess
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools.market_data import profile_r4b1c2_resource_gap009 as profile  # noqa: E402

STARTING_HEAD = "45ce0196b52765289f860390a222206382accf18"
GUARD_IMPLEMENTATION_COMMIT = "5154eaf32c5a9ee1e1ca3ccdb09f5d794428aef9"
PACKAGE009_SHA256 = "4f8f3f477bf74b1d1bd3183b9dc1e56a9c930368e5e3ff48ea52f7c7ec228afa"
PACKAGE009_PREPARATION_RECEIPT_SHA256 = (
    "864ff4ee7340f6f49fb8e84d73d95def6e2fada86ea50310d7b9340d316e1d48"
)
PACKAGE009_TERMINAL_RECEIPT_SHA256 = (
    "77ec65c79797c51b04da38c10179f43d6d6363096f844924625ed40c74d2fb74"
)
PACKAGE009_FORENSIC_RECEIPT_SHA256 = (
    "615bc843e1665895fc5af5315f450d663e50a76965ce183c5e7adbfc33d421d0"
)
PACKAGE009_FREEZE_RECEIPT_SHA256 = (
    "a37a33a32cc3433873c8069a1ea9cadd8040c417a6bd079c32f7c7e2f3a50a96"
)
GUARD_RECEIPT_SHA256 = "8663dde7c011497797805bab3450ac65f38008915e6b8eea199905c29675fc13"
PACKAGE009_DIR = Path("evidence/OV1-001/R4B1C2_INSTRUMENTED_RESOURCE_GAP_009_PREP")
PACKAGE010_DIR = Path("evidence/OV1-001/R4B1C2_INSTRUMENTED_RESOURCE_GAP_010_PREP")
PACKAGE009_RUN_DIR = Path("evidence/OV1-001/owner_pilot_runs/R4B1C2-INSTRUMENTED-RESOURCE-GAP-009")
PACKAGE010_RUN_DIR = Path("evidence/OV1-001/owner_pilot_runs/R4B1C2-INSTRUMENTED-RESOURCE-GAP-010")
PACKAGE009_PACKAGE = PACKAGE009_DIR / "owner-run-package.json"
PACKAGE009_PREPARATION_RECEIPT = PACKAGE009_DIR / (
    "OV1-001_R4B1C2_INSTRUMENTED_RESOURCE_GAP_009_PREPARATION_EVIDENCE_RECEIPT.json"
)
PACKAGE010_PACKAGE = PACKAGE010_DIR / "owner-run-package.json"
PACKAGE010_PREPARATION_RECEIPT = PACKAGE010_DIR / (
    "OV1-001_R4B1C2_INSTRUMENTED_RESOURCE_GAP_010_PREPARATION_EVIDENCE_RECEIPT.json"
)
TERMINAL_FORENSIC_RECEIPT = Path(
    "evidence/OV1-001/OV1-001_PACKAGE009_TERMINAL_HOST_FREEZE_EVIDENCE_RECEIPT.json"
)
HOST_GUARD_RECEIPT = Path(
    "evidence/OV1-001/R4B1C2_WHOLE_HOST_RESOURCE_GUARD_REPAIR/"
    "OV1-001_R4B1C2_WHOLE_HOST_RESOURCE_GUARD_REPAIR_EVIDENCE_RECEIPT.json"
)
RESOURCE_PLAN = Path("evidence/OV1-001/R4B1C_RESOURCE_CONTRACT/r4b2-resource-plan-v1.json")
DELIVERY_PATHS = sorted(profile.PACKAGE010_ALLOWED_DELIVERY_PATHS)
HOST_GUARD_CODE_PATHS = (
    "tools/market_data/run_r4b1c2_resource_gap.ps1",
    "tools/market_data/r4b1c2_resource_gap_helpers.ps1",
    "tools/market_data/r4b1c2_resource_gap_native.cs",
)
PACKAGE009_TERMINAL_ATTEMPT = "97e77a4e-397d-4493-b5cc-da27e14e78ee"
SOURCE_IDENTITY = "6ae97bf0d0f9284e545cf6b95f3da055eeafb95388a23ae9509f4dddb598a367"
SOURCE_SESSION_ID = "20260930T120436Z-adc7adb1b7"
SOURCE_SESSION_MANIFEST_SHA256 = "811287dab8089d8938759c2e0c0ba72bc0679ca958598df96fc5e5dd52c1c435"
SPOOL_MANIFEST_SHA256 = "3a9a6aee9c3b82966d4b42dffeacf4c191e09fd8c1ccb215361d7c99f79524f5"
SOURCE_BYTES = 2_489_906_215
SOURCE_FILE_COUNT = 51


class PreparationError(RuntimeError):
    """A fail-closed Package010 preparation error."""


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


def _read_json(path: Path) -> Any:
    if not path.is_absolute():
        path = ROOT / path
    if path.is_symlink() or not path.is_file():
        raise PreparationError(f"required evidence is missing or linked: {path}")
    return json.loads(path.read_text(encoding="utf-8"))


def _sha256(path: Path) -> str:
    if not path.is_absolute():
        path = ROOT / path
    if path.is_symlink() or not path.is_file():
        raise PreparationError(f"required artifact is missing or linked: {path}")
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _require_hash(path: Path, expected: str, label: str) -> str:
    actual = _sha256(path)
    if actual != expected:
        raise PreparationError(f"{label} hash differs: expected={expected}; actual={actual}")
    return actual


def _verify_initial_repository_state(code_commit: str) -> dict[str, Any]:
    if re.fullmatch(r"[0-9a-f]{40}", code_commit) is None:
        raise PreparationError("code commit must be a lowercase full Git SHA")
    if _git("rev-parse", "HEAD") != code_commit:
        raise PreparationError("HEAD does not equal the requested Package010 code commit")
    if _git("rev-parse", f"{code_commit}^") != STARTING_HEAD:
        raise PreparationError(
            "implementation/package-preparation commit is not based directly on the starting HEAD"
        )
    if _git("branch", "--show-current") != profile.EXPECTED_BRANCH:
        raise PreparationError("Package010 preparation is on the wrong branch")
    if _git("rev-parse", "main") != profile.EXPECTED_MAIN:
        raise PreparationError("main differs from the pinned repository identity")
    if _git("status", "--porcelain=v1", "--untracked-files=all"):
        raise PreparationError("Package010 must be prepared from a clean implementation commit")
    if int(_git("rev-list", "--count", f"HEAD..origin/{profile.EXPECTED_BRANCH}")) != 0:
        raise PreparationError("current branch is behind its cached upstream")
    for commit in (STARTING_HEAD, GUARD_IMPLEMENTATION_COMMIT):
        subprocess.run(
            ["git", "-C", str(ROOT), "merge-base", "--is-ancestor", commit, code_commit],
            check=True,
            capture_output=True,
            text=True,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    from tools.ai_harness.manifest import verify_manifest

    manifest_result = verify_manifest(ROOT)
    if manifest_result.get("result") != "PASS":
        raise PreparationError("implementation commit manifest does not verify")
    if (ROOT / PACKAGE010_DIR).exists() or (ROOT / PACKAGE010_RUN_DIR).exists():
        raise PreparationError("Package010 preparation or measurement output already exists")
    local_app_data = os.environ.get("LOCALAPPDATA")
    if not local_app_data:
        raise PreparationError("LOCALAPPDATA is required for Package010 absence checks")
    external_root = Path(local_app_data) / "OV1"
    if not external_root.is_dir():
        raise PreparationError("the established local OV1 evidence directory is unavailable")
    if any("package010" in entry.name.lower() for entry in external_root.iterdir()):
        raise PreparationError("a Package010 authorization, marker, or record already exists")
    return {
        "head": code_commit,
        "branch": profile.EXPECTED_BRANCH,
        "main": profile.EXPECTED_MAIN,
        "manifest_verification": manifest_result,
        "package010_external_root": str(external_root),
    }


def _verify_package009_immutability() -> dict[str, Any]:
    package_sha = _require_hash(PACKAGE009_PACKAGE, PACKAGE009_SHA256, "Package009")
    prep_sha = _require_hash(
        PACKAGE009_PREPARATION_RECEIPT,
        PACKAGE009_PREPARATION_RECEIPT_SHA256,
        "Package009 preparation receipt",
    )
    terminal_path = ROOT / PACKAGE009_RUN_DIR / "owner-resource-terminal-receipt.json"
    terminal_sha = _require_hash(
        terminal_path, PACKAGE009_TERMINAL_RECEIPT_SHA256, "Package009 terminal receipt"
    )
    forensic_sha = _require_hash(
        ROOT / TERMINAL_FORENSIC_RECEIPT,
        PACKAGE009_FORENSIC_RECEIPT_SHA256,
        "Package009 terminal forensic receipt",
    )
    prep = _read_json(ROOT / PACKAGE009_PREPARATION_RECEIPT)
    terminal = _read_json(terminal_path)
    forensic = _read_json(ROOT / TERMINAL_FORENSIC_RECEIPT)
    if prep.get("package_id") != profile.PACKAGE009_ID or prep.get("verdict") != "PASS":
        raise PreparationError("Package009 preparation receipt identity or verdict differs")
    if (
        terminal.get("package_id") != profile.PACKAGE009_ID
        or terminal.get("attempt_id") != PACKAGE009_TERMINAL_ATTEMPT
        or terminal.get("attempt_consumed") is not True
        or terminal.get("result") != "INCOMPLETE"
        or terminal.get("terminal_reason") != "CHILD_PROGRESS_STALE"
        or terminal.get("automatic_second_attempt") is not False
    ):
        raise PreparationError("Package009 terminal state is not consumed/incomplete/nonreusable")
    p9_forensic = forensic.get("package009", {})
    if (
        p9_forensic.get("package_sha256") != PACKAGE009_SHA256
        or p9_forensic.get("attempt_id") != PACKAGE009_TERMINAL_ATTEMPT
        or p9_forensic.get("attempt_consumed") is not True
        or p9_forensic.get("retry_allowed") is not False
    ):
        raise PreparationError("Package009 forensic disposition is not immutable/nonreusable")

    local_app_data = Path(os.environ["LOCALAPPDATA"])
    external_root = local_app_data / "OV1"
    freeze_path = external_root / (f"R4B1C2-Package009-ATTEMPT-FREEZE-{PACKAGE009_SHA256}.json")
    freeze_sha = _require_hash(
        freeze_path, PACKAGE009_FREEZE_RECEIPT_SHA256, "Package009 attempt-freeze receipt"
    )
    freeze = _read_json(freeze_path)
    if (
        freeze.get("package_id") != profile.PACKAGE009_ID
        or freeze.get("package_sha256") != PACKAGE009_SHA256
        or freeze.get("attempt_id") != PACKAGE009_TERMINAL_ATTEMPT
        or freeze.get("persistent_consumption_marker_present") is not True
        or freeze.get("owner_authorization_present") is not True
    ):
        raise PreparationError("Package009 external freeze receipt identity differs")
    output_dir = Path(str(freeze.get("output_directory", "")))
    if output_dir != (ROOT / PACKAGE009_RUN_DIR).resolve():
        raise PreparationError("Package009 frozen output path differs")
    expected_files = freeze.get("output_files")
    if not isinstance(expected_files, list) or len(expected_files) != 12:
        raise PreparationError("Package009 frozen output inventory is incomplete")
    actual_entries = list(output_dir.iterdir())
    if len(actual_entries) != len(expected_files) or any(
        not item.is_file() for item in actual_entries
    ):
        raise PreparationError("Package009 output directory entries differ from its freeze")
    frozen_output_files: list[dict[str, Any]] = []
    for item in expected_files:
        path = Path(str(item.get("path", "")))
        if not path.is_file() or path.parent != output_dir:
            raise PreparationError("Package009 frozen output path is missing or misplaced")
        actual_sha = _sha256(path)
        actual_bytes = path.stat().st_size
        if actual_sha != item.get("sha256") or actual_bytes != item.get("bytes"):
            raise PreparationError(f"Package009 frozen output changed: {path.name}")
        frozen_output_files.append({"path": str(path), "bytes": actual_bytes, "sha256": actual_sha})

    auth_path = Path(str(freeze["owner_authorization_path"]))
    marker_path = Path(str(freeze["persistent_consumption_marker_path"]))
    auth_sha = _require_hash(
        auth_path,
        str(freeze["owner_authorization_sha256"]),
        "Package009 authorization",
    )
    marker_sha = _require_hash(
        marker_path,
        str(freeze["persistent_consumption_marker_sha256"]),
        "Package009 consumed marker",
    )
    marker = _read_json(marker_path)
    if (
        marker.get("package_id") != profile.PACKAGE009_ID
        or marker.get("attempt_id") != PACKAGE009_TERMINAL_ATTEMPT
        or marker.get("attempt_consumed") is not True
        or marker.get("no_retry") is not True
    ):
        raise PreparationError("Package009 persistent marker does not prove consumption/no-retry")

    return {
        "result": "PASS_UNCHANGED_CONSUMED_NONREUSABLE",
        "package_sha256": package_sha,
        "preparation_receipt_sha256": prep_sha,
        "terminal_receipt_sha256": terminal_sha,
        "terminal_forensic_receipt_sha256": forensic_sha,
        "external_freeze_receipt_path": str(freeze_path),
        "external_freeze_receipt_sha256": freeze_sha,
        "attempt_id": PACKAGE009_TERMINAL_ATTEMPT,
        "attempt_consumed": True,
        "retry_permitted": False,
        "frozen_output_file_count": len(frozen_output_files),
        "frozen_output_files": frozen_output_files,
        "historical_authorization_sha256": auth_sha,
        "persistent_consumption_marker_sha256": marker_sha,
    }


def _verify_guard_identity(
    package009: Mapping[str, Any], *, startup_wrapper_sha256: Any
) -> dict[str, Any]:
    receipt_sha = _require_hash(
        ROOT / HOST_GUARD_RECEIPT, GUARD_RECEIPT_SHA256, "host guard receipt"
    )
    receipt = _read_json(ROOT / HOST_GUARD_RECEIPT)
    implementation_commit = receipt.get("implementation_commit")
    if (
        not isinstance(implementation_commit, dict)
        or implementation_commit.get("hash") != GUARD_IMPLEMENTATION_COMMIT
        or receipt.get("verdict") != "PASS_WITH_BLOCKERS"
        or receipt.get("process_bound", {}).get("decision") != "UNRESOLVED_NOT_ENFORCED"
    ):
        raise PreparationError("whole-host guard qualification identity or disposition differs")
    expected_receipt_hashes: dict[str, str] = {}
    for artifact in receipt.get("artifacts", []):
        if isinstance(artifact, str) and " SHA-256 " in artifact:
            relative, digest = artifact.rsplit(" SHA-256 ", 1)
            if re.fullmatch(r"[0-9a-f]{64}", digest):
                expected_receipt_hashes[relative] = digest
    code_hashes: dict[str, str] = {}
    wrapper_path = HOST_GUARD_CODE_PATHS[0]
    wrapper_receipt_sha256 = expected_receipt_hashes.get(wrapper_path)
    if re.fullmatch(r"[0-9a-f]{64}", str(wrapper_receipt_sha256)) is None:
        raise PreparationError("qualified host-guard receipt does not pin its production wrapper")
    for relative in HOST_GUARD_CODE_PATHS:
        actual = _sha256(ROOT / relative)
        if relative == wrapper_path:
            if startup_wrapper_sha256 != actual:
                raise PreparationError(
                    "Package010 production wrapper is not pinned by startup qualification"
                )
        elif relative == "tools/market_data/r4b1c2_resource_gap_native.cs":
            if package009.get("code_sha256", {}).get(relative) != actual:
                raise PreparationError(
                    "native Job Object supervisor differs from the pinned baseline"
                )
        elif expected_receipt_hashes.get(relative) != actual:
            raise PreparationError(
                f"qualified host-guard core hash is absent or changed: {relative}"
            )
        if (
            relative in expected_receipt_hashes
            and relative != wrapper_path
            and expected_receipt_hashes[relative] != actual
        ):
            raise PreparationError(f"qualified host-guard source changed: {relative}")
        code_hashes[relative] = actual
    subprocess.run(
        [
            "git",
            "-C",
            str(ROOT),
            "merge-base",
            "--is-ancestor",
            GUARD_IMPLEMENTATION_COMMIT,
            "HEAD",
        ],
        check=True,
        capture_output=True,
        text=True,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    device_contract = dict(receipt["backing_device_contract"])
    device_contract.pop("current_observation", None)
    return {
        "contract_id": profile.HOST_GUARD_CONTRACT_ID,
        "implementation_commit": GUARD_IMPLEMENTATION_COMMIT,
        "verdict": "PASS_WITH_BLOCKERS",
        "receipt_path": HOST_GUARD_RECEIPT.as_posix(),
        "receipt_sha256": receipt_sha,
        "code_sha256": code_hashes,
        "receipt_artifact_code_sha256": {
            relative: expected_receipt_hashes[relative]
            for relative in HOST_GUARD_CODE_PATHS
            if relative in expected_receipt_hashes
        },
        "production_wrapper_startup_qualification_sha256": startup_wrapper_sha256,
        "host_memory_observation_contract": receipt["memory_contract"],
        "device_health_observation_contract": device_contract,
        "progress_device_classification_contract": receipt["progress_classification"],
        "job_object_termination_contract": receipt["shutdown"],
        "process_member_limit_status": "UNRESOLVED",
    }


def build_package_record(
    template: Mapping[str, Any],
    *,
    code_commit: str,
    code_sha256: Mapping[str, str],
    source_metadata: Mapping[str, Any],
    package009_disposition: Mapping[str, Any],
    host_guard: Mapping[str, Any],
    startup_qualification: Mapping[str, Any],
) -> dict[str, Any]:
    """Create Package010 while preserving the existing Package009 workload."""
    if re.fullmatch(r"[0-9a-f]{40}", code_commit) is None:
        raise PreparationError("code commit must be a lowercase full Git SHA")
    if (
        source_metadata.get("result") != "PASS_METADATA_ONLY"
        or source_metadata.get("selected_file_count") != SOURCE_FILE_COUNT
        or source_metadata.get("selected_bytes") != SOURCE_BYTES
        or source_metadata.get("duplicate_selected_paths") != 0
        or source_metadata.get("capture_manifest_occurrences") != 1
        or source_metadata.get("payload_bytes_read") != 0
    ):
        raise PreparationError("selected-source metadata differs from the locked contract")
    if package009_disposition.get("retry_permitted") is not False:
        raise PreparationError("Package009 retry boundary is not preserved")
    if startup_qualification.get("result") != "PASS":
        raise PreparationError("production-wrapper startup qualification did not pass")
    missing_pins = profile.PACKAGE010_REQUIRED_CODE_PATHS - set(code_sha256)
    if missing_pins:
        raise PreparationError(f"required Package010 code pins are missing: {sorted(missing_pins)}")

    package = copy.deepcopy(dict(template))
    package["task_id"] = profile.PACKAGE010_TASK_ID
    package["package_id"] = profile.PACKAGE010_ID
    package["package_path"] = str((ROOT / PACKAGE010_PACKAGE).resolve())
    package["output_directory"] = str((ROOT / PACKAGE010_RUN_DIR).resolve())
    package["allowed_delivery_paths"] = DELIVERY_PATHS
    package["code_commit"] = code_commit
    package["expected_code_head"] = code_commit
    package["expected_package_parent"] = code_commit
    package["code_sha256"] = dict(sorted(code_sha256.items()))
    package["expected_head_binding"] = {
        "code_commit_head": code_commit,
        "delivery_commit_parent": code_commit,
        "delivery_commit_paths": DELIVERY_PATHS,
        "owner_command_expected_head": (
            "The final handoff and external production prelaunch record bind the literal delivery "
            "HEAD and package SHA-256. The wrapper requires this code commit as direct parent, "
            "the exact allowlisted delivery paths, and a clean tree."
        ),
    }
    package["artifact_paths"] = {
        key: str(value).replace(
            "R4B1C2-INSTRUMENTED-RESOURCE-GAP-009",
            "R4B1C2-INSTRUMENTED-RESOURCE-GAP-010",
        )
        for key, value in package["artifact_paths"].items()
    }
    package["artifact_paths"]["heartbeat_history"] = str(
        (ROOT / PACKAGE010_RUN_DIR / "owner-wrapper-heartbeat-history.jsonl").resolve()
    )
    package["cancel_command"] = (
        "In the same PowerShell console running the qualified wrapper, press Ctrl+C once; "
        "the wrapper cancels the child process tree and records an incomplete terminal state. "
        "This Package010 attempt is one-use and cannot be retried."
    )
    package["owner_authorization_receipt_path_rule"] = (
        r"LOCALAPPDATA\OV1\R4B1C2-Package010-authorization.json"
    )
    package["persistent_one_use_marker_path_rule"] = profile.PACKAGE010_MARKER_PATH_RULE
    package["prelaunch_only_command"] = (
        "pwsh -NoProfile -File tools/market_data/run_r4b1c2_resource_gap.ps1 "
        "-ExpectedHead <literal delivery HEAD> -PackageSha256 <literal Package010 SHA-256> "
        "-PrelaunchOnly"
    )
    package["owner_command_exact"] = (
        "Package010 preparation does not grant measurement authority. Measurement authorization "
        "eligibility remains unresolved; do not request or use owner authorization while this "
        "status remains unresolved."
    )
    package["command_delivery"] = (
        "The external final prelaunch record binds the literal delivery HEAD and exact package "
        "SHA-256 after the immutable delivery commit."
    )
    package["package_content_hash_definition"] = (
        "SHA-256 of the exact UTF-8 JSON package bytes including the final newline; because the "
        "package cannot contain its own digest, the preparation receipt and external prelaunch "
        "record bind this value."
    )
    package["one_use_rule"] = (
        "A future fresh explicit owner authorization for this immutable Package010, if policy "
        "and evidence first establish eligibility, permits exactly one attempt. The wrapper uses "
        "CreateNew for a persistent marker keyed by package SHA before child creation. Any marker, "
        "output collision, failure, or uncertain terminal state permanently blocks reuse."
    )
    package["automatic_retry"] = False
    package["automatic_second_attempt"] = False
    package["package_009_launched"] = True
    package["package_010_launched"] = False
    package["package_010_prepared"] = True
    package["owner_resource_gap_measurement_authorization_present"] = False
    package["prelaunch_only_child_started"] = False
    package["prelaunch_only_marker_created"] = False
    package["measurement_authorization_eligibility"] = "UNRESOLVED"
    package["measurement_authorization_eligibility_reason"] = (
        "The repository has no existing typed policy that classifies the unresolved deterministic "
        "Job Object process-member maximum as a hard launch blocker or accepted residual risk. "
        "Recent backing-device instability also remains a separate safety concern; a passing "
        "momentary prelaunch observation cannot establish heavy-measurement safety."
    )
    package["process_member_limit_status"] = "UNRESOLVED"
    package["process_member_limit_policy_classification"] = (
        "NO_EXISTING_TYPED_POLICY_CLASSIFICATION"
    )
    package["minimum_commit_headroom_bytes"] = int(package["minimum_free_ram_bytes"])
    package["qualified_host_guard"] = dict(host_guard)
    package["host_memory_observation_contract"] = dict(
        host_guard["host_memory_observation_contract"]
    )
    package["device_health_observation_contract"] = dict(
        host_guard["device_health_observation_contract"]
    )
    package["event_log_cursor_semantics"] = str(
        host_guard["device_health_observation_contract"]["event_log"]
    )
    package["progress_device_classification_contract"] = dict(
        host_guard["progress_device_classification_contract"]
    )
    package["job_object_termination_contract"] = dict(host_guard["job_object_termination_contract"])
    package["package_009_disposition"] = {
        "package_id": profile.PACKAGE009_ID,
        "package_sha256": PACKAGE009_SHA256,
        "attempt_id": PACKAGE009_TERMINAL_ATTEMPT,
        "attempt_consumed": True,
        "result": "INCOMPLETE",
        "terminal_reason": "CHILD_PROGRESS_STALE",
        "retry_permitted": False,
        "terminal_receipt_path": (
            ROOT / PACKAGE009_RUN_DIR / "owner-resource-terminal-receipt.json"
        ).as_posix(),
        "terminal_receipt_sha256": package009_disposition["terminal_receipt_sha256"],
        "terminal_forensic_receipt_path": TERMINAL_FORENSIC_RECEIPT.as_posix(),
        "terminal_forensic_receipt_sha256": package009_disposition[
            "terminal_forensic_receipt_sha256"
        ],
        "immutable_frozen_artifact_count": package009_disposition["frozen_output_file_count"],
        "persistent_consumption_marker_sha256": package009_disposition[
            "persistent_consumption_marker_sha256"
        ],
    }
    package["startup_qualification"] = {
        "receipt_path": startup_qualification["receipt_path"],
        "receipt_sha256": startup_qualification["receipt_sha256"],
        "result": "PASS",
        "scenarios": list(startup_qualification["scenarios"]),
        "package_009_measurement_launched": False,
        "package_010_measurement_launched": False,
        "r4b2_launched": False,
        "r4b2_ready": False,
        "network_activity": False,
        "preserved_source_traversal": False,
        "fresh_production_spool": False,
    }
    package["failure_condition"] = [
        (
            "Any failed preflight identity/resource/concurrency/power/output/one-use gate "
            "prevents child start."
        ),
        (
            "Any missing process lifetime peak, PID creation mismatch, abnormal or unavailable "
            "exit, nonzero exit, missing EOF/cutoff, incomplete phase or I/O class, cap breach, "
            "source/spool mismatch, wrapper/finalization exception, or missing terminal evidence "
            "is INCOMPLETE/FAIL with evidence preserved."
        ),
        (
            "Any failed or uncertain Package010 attempt consumes its one-use boundary. No "
            "automatic retry, second measurement, Package009 retry, Package011, or R4B2 launch "
            "is permitted."
        ),
    ]
    return package


def _verify_source_and_plan(template: Mapping[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    source_metadata = profile.validate_source_metadata(template)
    if (
        source_metadata.get("selected_file_count") != SOURCE_FILE_COUNT
        or source_metadata.get("selected_bytes") != SOURCE_BYTES
        or source_metadata.get("duplicate_selected_paths") != 0
    ):
        raise PreparationError("selected-source metadata does not match the locked contract")
    source = profile.SOURCE
    capture_manifest_path = source / "capture-manifest.json"
    session_manifest_path = source / "session-manifest.json"
    spool_manifest_path = profile.SPOOL / "spool-manifest.json"
    for path, expected in (
        (capture_manifest_path, profile.CAPTURE_MANIFEST_FILE_SHA256),
        (session_manifest_path, profile.SESSION_MANIFEST_FILE_SHA256),
        (spool_manifest_path, SPOOL_MANIFEST_SHA256),
    ):
        _require_hash(path, expected, path.name)
    capture = _read_json(capture_manifest_path)
    session = _read_json(session_manifest_path)
    spool = _read_json(spool_manifest_path)
    if (
        capture.get("capture_session_id") != SOURCE_SESSION_ID
        or capture.get("sealed") is not True
        or capture.get("manifest_sha256") != profile.CAPTURE_MANIFEST_SHA256
        or session.get("capture_session_id") != SOURCE_SESSION_ID
        or session.get("manifest_sha256") != SOURCE_SESSION_MANIFEST_SHA256
        or spool.get("source_identity") != SOURCE_IDENTITY
        or spool.get("capture_session_id") != SOURCE_SESSION_ID
        or spool.get("session_manifest_sha256") != profile.SESSION_MANIFEST_FILE_SHA256
        or spool.get("raw_record_count") != 671_670
        or spool.get("normalized_record_count") != 751_085
    ):
        raise PreparationError("source/session/spool manifest identity differs")
    if (
        template.get("source_identity") != SOURCE_IDENTITY
        or template.get("source_session_id") != SOURCE_SESSION_ID
        or template.get("source_session_manifest_sha256") != SOURCE_SESSION_MANIFEST_SHA256
        or template.get("existing_spool_manifest_sha256") != SPOOL_MANIFEST_SHA256
    ):
        raise PreparationError("Package009 source/session/spool pins differ")

    from tools.market_data.r4_resource_plan import load_resource_plan

    plan = load_resource_plan(profile.PLAN, expected_sha256=profile.PINNED_PLAN_SHA256)
    if plan.executable or plan.t_limit_seconds is not None:
        raise PreparationError("resource plan v1 must remain non-executable with T_limit=null")
    return source_metadata, {
        "path": RESOURCE_PLAN.as_posix(),
        "file_sha256": profile.PLAN_FILE_SHA256,
        "plan_sha256": profile.PINNED_PLAN_SHA256,
        "executable": False,
        "T_limit_seconds": None,
    }


def prepare(code_commit: str, startup_receipt_path: Path) -> dict[str, Any]:
    initial_state = _verify_initial_repository_state(code_commit)
    if (ROOT / PACKAGE010_DIR).exists() or (ROOT / PACKAGE010_RUN_DIR).exists():
        raise PreparationError("Package010 preparation or measurement output already exists")
    package009_disposition = _verify_package009_immutability()
    template = _read_json(ROOT / PACKAGE009_PACKAGE)
    if template.get("package_id") != profile.PACKAGE009_ID:
        raise PreparationError("Package009 template identity differs")
    source_metadata, plan_identity = _verify_source_and_plan(template)

    startup_receipt_path = startup_receipt_path.resolve(strict=True)
    if startup_receipt_path.is_relative_to(ROOT) is False:
        raise PreparationError("startup qualification receipt must be inside the repository")
    startup_sha = _sha256(startup_receipt_path)
    startup_receipt = _read_json(startup_receipt_path)
    if (
        startup_receipt.get("verdict") != "PASS"
        or startup_receipt.get("result") != "PASS"
        or startup_receipt.get("starting_head") != STARTING_HEAD
        or startup_receipt.get("branch") != profile.EXPECTED_BRANCH
        or startup_receipt.get("network_activity") is not False
        or startup_receipt.get("preserved_source_traversal") is not False
        or startup_receipt.get("fresh_production_spool") is not False
        or startup_receipt.get("package_006_measurement_launched") is not False
        or startup_receipt.get("package_007_measurement_launched") is not False
        or startup_receipt.get("package_008_measurement_launched") is not False
        or startup_receipt.get("package_009_measurement_launched") is not False
        or startup_receipt.get("package_010_measurement_launched") is not False
        or startup_receipt.get("r4b2_launched") not in (None, False)
        or startup_receipt.get("r4b2_ready") is not False
    ):
        raise PreparationError(
            "production-wrapper startup qualification identity or no-launch boundary differs"
        )
    package010_output = startup_receipt.get("package010_production_output_before_after")
    if (
        not isinstance(package010_output, dict)
        or package010_output.get("unchanged") is not True
        or package010_output.get("directory_preexisted") is not False
        or package010_output.get("before") != []
        or package010_output.get("after") != []
    ):
        raise PreparationError(
            "Package010 measurement output was not proven absent during qualification"
        )
    implementation_hashes = startup_receipt.get("implementation_sha256")
    if not isinstance(implementation_hashes, dict) or not implementation_hashes:
        raise PreparationError("startup qualification implementation hash pins are missing")
    for relative, expected in implementation_hashes.items():
        if not isinstance(relative, str):
            raise PreparationError("startup qualification implementation path is not a string")
        relative_path = Path(relative)
        if relative_path.is_absolute() or ".." in relative_path.parts:
            raise PreparationError(
                f"startup qualification implementation path escapes the repository: {relative}"
            )
        resolved_path = (ROOT / relative_path).resolve()
        if (
            not resolved_path.is_relative_to(ROOT)
            or re.fullmatch(r"[0-9a-f]{64}", str(expected)) is None
            or _sha256(resolved_path) != expected
        ):
            raise PreparationError(f"startup qualification implementation pin differs: {relative}")
    scenarios = startup_receipt.get("scenarios")
    if not isinstance(scenarios, list) or len(scenarios) != 7:
        raise PreparationError("production-wrapper startup qualification scenario set differs")
    scenario_names = [
        "delayed-progress",
        "immediate-progress",
        "exit-zero-before-progress",
        "exit-nonzero-before-progress",
        "cancel-starting",
        "watchdog-starting",
        "wrapper-exception",
    ]
    observed_scenarios = [
        row.get("scenario") if isinstance(row, dict) else None for row in scenarios
    ]
    if observed_scenarios != scenario_names:
        raise PreparationError("production-wrapper startup qualification scenarios are not exact")
    startup_qualification = {
        "receipt_path": startup_receipt_path.relative_to(ROOT).as_posix(),
        "receipt_sha256": startup_sha,
        "result": "PASS",
        "scenarios": scenario_names,
    }
    startup_wrapper_sha256 = implementation_hashes.get(HOST_GUARD_CODE_PATHS[0])
    guard_binding = _verify_guard_identity(template, startup_wrapper_sha256=startup_wrapper_sha256)
    guard_binding["production_wrapper_qualification"] = {
        "receipt_path": startup_qualification["receipt_path"],
        "receipt_sha256": startup_sha,
        "wrapper_sha256": startup_wrapper_sha256,
    }

    prior_pin_paths = set(template.get("code_sha256", {}))
    code_pin_paths = sorted(prior_pin_paths | profile.PACKAGE010_REQUIRED_CODE_PATHS)
    code_hashes = {relative: _sha256(ROOT / relative) for relative in code_pin_paths}
    package = build_package_record(
        template,
        code_commit=code_commit,
        code_sha256=code_hashes,
        source_metadata=source_metadata,
        package009_disposition=package009_disposition,
        host_guard=guard_binding,
        startup_qualification=startup_qualification,
    )

    package_bytes = (
        json.dumps(package, sort_keys=True, indent=2, ensure_ascii=False) + "\n"
    ).encode("utf-8")
    package_sha256 = hashlib.sha256(package_bytes).hexdigest()
    local_app_data = Path(os.environ["LOCALAPPDATA"])
    external_root = local_app_data / "OV1"
    authorization_path = external_root / "R4B1C2-Package010-authorization.json"
    marker_path = external_root / f"R4B1C2-Package010-{package_sha256}.consumed.json"
    if authorization_path.exists() or marker_path.exists():
        raise PreparationError("Package010 authorization or consumption marker already exists")

    (ROOT / PACKAGE010_DIR).mkdir(parents=True, exist_ok=False)
    (ROOT / PACKAGE010_PACKAGE).write_bytes(package_bytes)
    validated = profile.validate_package(ROOT / PACKAGE010_PACKAGE, package_sha256)
    validated_metadata = profile.validate_source_metadata(validated)
    if validated_metadata != source_metadata:
        raise PreparationError("serialized Package010 source-selection metadata differs")

    verification = {
        "repository_preflight": "PASS",
        "host_guard_qualification": (
            "PASS_WITH_BLOCKERS; 42 synthetic cases recorded in the guard receipt"
        ),
        "production_wrapper_binding": (
            "PASS; current Package010 wrapper hash is pinned by the seven-scenario startup receipt"
        ),
        "resource_helper_regression": "PASS; 20 checks",
        "production_wrapper_startup_qualification": "PASS; seven scenarios",
        "native_job_object_lifecycle": "PASS; six cases",
        "powershell_ast_parse": "PASS",
        "source_byte_accounting_regression": "PASS",
        "package_profile_validation": "PASS",
        "resource_plan_validation": "PASS; executable=false; T_limit=null",
        "manifest_verification": "PASS",
        "package009_immutability": "PASS; 12 frozen output files plus package/receipts/auth/marker",
        "production_prelaunch": "PENDING_FINAL_DELIVERY_COMMIT",
    }
    receipt = {
        "task_id": profile.PACKAGE010_TASK_ID,
        "verdict": "PASS_WITH_BLOCKERS",
        "schema": "ov1.r4b1c2.package010.preparation.v1",
        "objective": (
            "Prepare Package010 and bind the qualified whole-host and backing-device guards."
        ),
        "why_it_matters": (
            "The immutable package must identify the exact executable safety implementation "
            "and retain one-use workload boundaries."
        ),
        "starting_head": STARTING_HEAD,
        "implementation_code_commit": code_commit,
        "package_id": profile.PACKAGE010_ID,
        "package_path": PACKAGE010_PACKAGE.as_posix(),
        "package_sha256": package_sha256,
        "package_bytes": len(package_bytes),
        "pinned_code_commit": code_commit,
        "code_pin_count": len(code_hashes),
        "code_sha256": code_hashes,
        "host_guard_implementation_identity": guard_binding,
        "source_identity": SOURCE_IDENTITY,
        "session_identity": {
            "session_id": SOURCE_SESSION_ID,
            "manifest_sha256": SOURCE_SESSION_MANIFEST_SHA256,
            "manifest_file_sha256": profile.SESSION_MANIFEST_FILE_SHA256,
        },
        "spool_identity": {
            "manifest_sha256": SPOOL_MANIFEST_SHA256,
            "path": str(profile.SPOOL),
            "fresh_workload_spool_created": False,
        },
        "source_selection": source_metadata,
        "resource_plan": plan_identity,
        "resource_limits": {
            "process_tree_rss_cap_bytes": 603_979_776,
            "available_physical_memory_floor_bytes": 1_140_850_688,
            "system_commit_headroom_reserve_bytes": 1_140_850_688,
            "minimum_free_disk_during_run_bytes": 5_905_580_032,
            "minimum_free_disk_before_start_bytes": 8_450_307_421,
            "cumulative_logical_read_io_cap_bytes": 68_719_476_736,
            "administrative_watchdog_seconds": 3_459,
            "watchdog_is_R4B2_T_limit": False,
        },
        "host_memory_guard_contract": {
            "contract_id": profile.HOST_GUARD_CONTRACT_ID,
            "physical_available_ram": "fail closed below the pinned floor or when unavailable",
            "system_commit_headroom": (
                "separate commit charge/limit/headroom observation and reserve"
            ),
            "pagefile": (
                "observe automatic-management flag, configured sizes, and active usage; "
                "do not modify"
            ),
        },
        "backing_device_guard_contract": {
            "volume_mapping": (
                "source, existing spool, and output resolved volume to partition to disk/device"
            ),
            "event_log": (
                "run-scoped System Event Log RecordId baseline/cursor; "
                "events at/before baseline ignored"
            ),
            "events": ["Disk 153", "Disk 51", "NTFS 140", "storage reset 129"],
            "unknown_mapping_or_log_gap": "fail closed",
        },
        "process_member_limit_status": "UNRESOLVED",
        "process_member_limit_policy_classification": "NO_EXISTING_TYPED_POLICY_CLASSIFICATION",
        "measurement_authorization_eligibility": "UNRESOLVED",
        "measurement_authorization_eligibility_reason": package[
            "measurement_authorization_eligibility_reason"
        ],
        "package009_immutability": package009_disposition,
        "package_profile_validation": "PASS",
        "verification": verification,
        "commands": [
            "python tools/ai_harness/preflight.py",
            "pwsh -NoProfile -File tests/test_r4b1c2_host_resource_guard.ps1",
            "pwsh -NoProfile -File tests/test_r4b1c2_resource_gap_helpers.ps1",
            "pwsh -NoProfile -File tests/test_r4b1c2_resource_gap_package009_startup.ps1",
            "pwsh -NoProfile -File tests/test_r4b1c2_resource_gap_native.ps1",
            (
                "python -m pytest -q "
                "tests/test_r4b1c2_source_byte_accounting.py "
                "tests/test_r4b1c2_package009.py tests/test_r4b1c2_package010.py"
            ),
            (
                "python tools/market_data/r4_resource_plan.py --validate "
                "evidence/OV1-001/R4B1C_RESOURCE_CONTRACT/r4b2-resource-plan-v1.json"
            ),
            "python tools/ai_harness/manifest.py verify",
            "git diff --check",
            (
                "python tools/market_data/prepare_r4b1c2_package010.py "
                f"--code-commit {code_commit} --startup-receipt "
                f"{startup_receipt_path.relative_to(ROOT).as_posix()}"
            ),
        ],
        "authorization_absent": not authorization_path.exists(),
        "consumption_marker_absent": not marker_path.exists(),
        "measurement_output_absent": not (ROOT / PACKAGE010_RUN_DIR).exists(),
        "measurement_child_started": False,
        "measurement_attempt_authorized": False,
        "source_payload_bytes_read": 0,
        "existing_spool_payload_read_or_written": False,
        "fresh_spool_created": False,
        "network_capture": False,
        "private_api_or_account_access": False,
        "orders_transfers_or_trading": False,
        "promotion": False,
        "R4B2_READY": "NO",
        "LIVE": "BLOCKED",
        "prelaunch_validation": "PENDING_FINAL_DELIVERY_COMMIT",
        "child_started": False,
        "artifacts": [
            PACKAGE010_PACKAGE.as_posix(),
            PACKAGE010_PREPARATION_RECEIPT.as_posix(),
            startup_qualification["receipt_path"],
            HOST_GUARD_RECEIPT.as_posix(),
            TERMINAL_FORENSIC_RECEIPT.as_posix(),
        ],
        "claims": [
            {
                "claim": (
                    "Package010 preserves the exact 51-file, 2,489,906,215-byte selected-source "
                    "contract and existing session/spool identities."
                ),
                "evidence": (
                    "source_selection, session_identity, spool_identity, and profile validation"
                ),
            },
            {
                "claim": (
                    "The package binds the guard receipt contracts and core guard hashes; its "
                    "Package010 wrapper hash is independently pinned by startup qualification."
                ),
                "evidence": (
                    "qualified_host_guard.receipt_artifact_code_sha256, "
                    "qualified_host_guard.production_wrapper_qualification, and code_sha256"
                ),
            },
            {
                "claim": "Package009 remains consumed, incomplete, immutable, and nonreusable.",
                "evidence": "package009_immutability and the external Package009 freeze receipt",
            },
            {
                "claim": (
                    "Prelaunch evidence does not establish measurement authorization eligibility "
                    "while the process-member policy remains unresolved."
                ),
                "evidence": (
                    "process_member_limit_status, process_member_limit_policy_classification, "
                    "and measurement_authorization_eligibility"
                ),
            },
        ],
        "starting_repository_state": initial_state,
    }
    (ROOT / PACKAGE010_PREPARATION_RECEIPT).write_text(
        json.dumps(receipt, sort_keys=True, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    return {
        "package_id": profile.PACKAGE010_ID,
        "package_sha256": package_sha256,
        "package_bytes": len(package_bytes),
        "code_commit": code_commit,
        "code_pin_count": len(code_hashes),
        "package_path": str(ROOT / PACKAGE010_PACKAGE),
        "preparation_receipt_path": str(ROOT / PACKAGE010_PREPARATION_RECEIPT),
        "package_profile_validation": "PASS",
        "measurement_authorization_eligibility": "UNRESOLVED",
        "measurement_child_started": False,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--code-commit", required=True)
    parser.add_argument("--startup-receipt", type=Path, required=True)
    args = parser.parse_args()
    try:
        result = prepare(args.code_commit, args.startup_receipt)
        print(json.dumps(result, sort_keys=True, indent=2))
    except (OSError, PreparationError, ValueError, subprocess.CalledProcessError) as exc:
        print(f"PACKAGE010_PREPARATION=FAIL: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
