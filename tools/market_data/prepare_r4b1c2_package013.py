"""Prepare one immutable Package013 without creating measurement authority."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from jsonschema import Draft202012Validator  # noqa: E402

from tools.market_data import prepare_r4b1c2_package011 as package011  # noqa: E402
from tools.market_data import prepare_r4b1c2_package012 as package012  # noqa: E402
from tools.market_data import profile_r4b1c2_resource_gap009 as profile  # noqa: E402
from tools.market_data.profile_r4a_throughput import SPOOL  # noqa: E402
from tools.market_data.r4b1c2_artifact_paths import (  # noqa: E402
    ARTIFACT_PATH_CONTRACT_ID,
    build_artifact_paths,
)

STARTING_HEAD = profile.PACKAGE013_STARTING_HEAD
PACKAGE012_SHA256 = "142ace4d589a0e1fcb8e69c0e13b691f17ada265b61cf90a920cf7720505f7cf"
PACKAGE012_RECEIPT_SHA256 = "4f88e44d45f4ab68cb4e4cb55a23f0250e71f2ff38eac01da41aacd1d5457fbb"
PACKAGE012_DELIVERY_HEAD = STARTING_HEAD
PACKAGE012_RECORD_SHA256 = "0bedb8790f1363d07e53690afacb8d24bd8e730e7e7c6453f7ac348c2f828f33"
PACKAGE012_ADJUDICATION_SHA256 = "14a7f75f7bd2a666c1b7968c17ffbbeabd66a1d2851129a6e2e016b9955603bd"
PACKAGE012_STDOUT_SHA256 = "565ba8d97819331c836159da6a85a4a6a1293caee3708de7af0cf0e0d8835509"
PACKAGE012_STDERR_SHA256 = "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"
PACKAGE012_REPAIR_FAILURE_CODE = "PACKAGE_ARTIFACT_PATH_MISMATCH"
PACKAGE012_ROOT_CAUSE_CODE = "PACKAGE012_PRELAUNCH_ARTIFACT_PATH_ROOT_MISMATCH"
PACKAGE012_PINNED_HEARTBEAT = str(
    ROOT
    / (
        "evidence/OV1-001/owner_pilot_runs/"
        "R4B1C2-INSTRUMENTED-RESOURCE-GAP-012/owner-wrapper-heartbeat.json"
    )
).replace("/", "\\")
PACKAGE012_WRAPPER_EXPECTED_HEARTBEAT = str(
    ROOT
    / (
        "evidence/OV1/owner_pilot_runs/"
        "R4B1C2-INSTRUMENTED-RESOURCE-GAP-012/owner-wrapper-heartbeat.json"
    )
).replace("/", "\\")
PACKAGE012_RECORD = Path(
    "R4B1C2-Package012-PRELAUNCH-7bc8f895b48bace371ad1ef9c65ba4e7cedefbf4.json"
)
PACKAGE012_ADJUDICATION = Path(
    "R4B1C2-Package012-PRELAUNCH-7bc8f895b48bace371ad1ef9c65ba4e7cedefbf4-adjudication.json"
)
PACKAGE012_STDOUT = Path(
    "R4B1C2-Package012-PRELAUNCH-7bc8f895b48bace371ad1ef9c65ba4e7cedefbf4.stdout.log"
)
PACKAGE012_STDERR = Path(
    "R4B1C2-Package012-PRELAUNCH-7bc8f895b48bace371ad1ef9c65ba4e7cedefbf4.stderr.log"
)
PACKAGE012_DIR = profile.PACKAGE012_PACKAGE_RELATIVE.parent
PACKAGE012_PACKAGE = profile.PACKAGE012_PACKAGE_RELATIVE
PACKAGE012_RECEIPT = PACKAGE012_DIR / (
    "OV1-001_R4B1C2_INSTRUMENTED_RESOURCE_GAP_012_PREPARATION_EVIDENCE_RECEIPT.json"
)
PACKAGE013_DIR = profile.PACKAGE013_PACKAGE_RELATIVE.parent
PACKAGE013_PACKAGE = profile.PACKAGE013_PACKAGE_RELATIVE
PACKAGE013_RECEIPT = PACKAGE013_DIR / (
    "OV1-001_R4B1C2_INSTRUMENTED_RESOURCE_GAP_013_PREPARATION_EVIDENCE_RECEIPT.json"
)
PACKAGE013_OUTPUT = profile.PACKAGE013_OUTPUT_RELATIVE
SUPPORT_RECEIPT = Path(
    "evidence/OV1-001/R4B1C2_PACKAGE013_SUPPORT/"
    "OV1-001_R4B1C2_PACKAGE013_SUPPORT_EVIDENCE_RECEIPT.json"
)
STARTUP_ROOT = Path("evidence/OV1-001/R4B1C2_PACKAGE013_STARTUP_QUALIFICATION")
STARTUP_RECEIPT_NAME = "OV1-001_R4B1C2_PACKAGE013_STARTUP_QUALIFICATION_RECEIPT.json"
REPAIR_RECEIPT = Path(
    "evidence/OV1-001/R4B1C2_GENERIC_ARTIFACT_PATH_REPAIR/"
    "OV1-001_R4B1C2_GENERIC_ARTIFACT_PATH_REPAIR_EVIDENCE_RECEIPT.json"
)

EXPECTED_VERIFICATION_CHECKS = frozenset(
    {
        "artifact_path_contract_tests",
        "package013_tests",
        "package012_immutability_regression",
        "package012_path_mismatch_reproduction",
        "eligibility_contract_tests",
        "mapping_signature_tests",
        "backing_device_observer_tests",
        "host_guard_tests",
        "source_build_progress_tests",
        "stale_guard_tests",
        "source_byte_accounting_tests",
        "startup_wrapper_qualification",
        "synthetic_prelaunch_only_contract",
        "native_lifecycle_tests",
        "package_profile_resource_plan_schema",
        "evidence_schema_validation",
        "powershell_ast_parse",
        "ruff_check_and_format",
        "strict_mypy",
        "compileall",
        "repository_preflight",
        "manifest_verification",
        "git_diff_check",
    }
)
EXPECTED_STARTUP_SCENARIOS = [
    "delayed-progress",
    "immediate-progress",
    "exit-zero-before-progress",
    "exit-nonzero-before-progress",
    "cancel-starting",
    "watchdog-starting",
    "wrapper-exception",
]
SUPPORT_VERIFICATION_SCHEMA: dict[str, Any] = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "type": "object",
    "required": [
        "schema",
        "result",
        "starting_head",
        "implementation_sha256",
        "checks",
        "heavy_workload_run",
        "package013_measurement_authorized",
        "package013_authorization_present",
        "package013_consumption_marker_present",
        "package013_measurement_output_present",
    ],
    "properties": {
        "schema": {"const": "ov1.r4b1c2.package013.support-verification.v1"},
        "result": {"const": "PASS"},
        "starting_head": {"const": STARTING_HEAD},
        "implementation_sha256": {"type": "object", "minProperties": 1},
        "checks": {
            "type": "array",
            "minItems": len(EXPECTED_VERIFICATION_CHECKS),
            "maxItems": len(EXPECTED_VERIFICATION_CHECKS),
            "items": {
                "type": "object",
                "required": ["check_id", "result", "exit_code", "command"],
                "properties": {
                    "check_id": {"enum": sorted(EXPECTED_VERIFICATION_CHECKS)},
                    "result": {"const": "PASS"},
                    "exit_code": {"const": 0},
                    "command": {"type": "array", "minItems": 1, "items": {"type": "string"}},
                },
            },
        },
        "heavy_workload_run": {"const": False},
        "package013_measurement_authorized": {"const": False},
        "package013_authorization_present": {"const": False},
        "package013_consumption_marker_present": {"const": False},
        "package013_measurement_output_present": {"const": False},
    },
    "additionalProperties": True,
}


class PreparationError(RuntimeError):
    """Package013 preparation failed a frozen identity or safety gate."""


PREPARATION_RECEIPT_SCHEMA: dict[str, Any] = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "type": "object",
    "required": [
        "task_id",
        "verdict",
        "schema",
        "starting_head",
        "code_parent_head",
        "package_012_failed_prelaunch",
        "canonical_artifact_path_contract",
        "package_id",
        "package_sha256",
        "package_path",
        "code_pin_count",
        "code_sha256",
        "source_identity",
        "session_identity",
        "spool_identity",
        "policy_versions",
        "mapping_contract",
        "resource_limits",
        "focused_verification",
        "owner_authorization_present",
        "consumption_marker_present",
        "measurement_output_present",
        "R4B2_READY",
        "LIVE",
    ],
    "properties": {
        "task_id": {"const": profile.PACKAGE013_TASK_ID},
        "verdict": {"const": "PASS_WITH_BLOCKERS"},
        "schema": {"const": "ov1.r4b1c2.package013.preparation.v1"},
        "starting_head": {"const": STARTING_HEAD},
        "package_id": {"const": profile.PACKAGE013_ID},
        "package_sha256": {"type": "string", "pattern": "^[0-9a-f]{64}$"},
        "package_path": {"const": PACKAGE013_PACKAGE.as_posix()},
        "code_parent_head": {"type": "string", "pattern": "^[0-9a-f]{40}$"},
        "code_pin_count": {"type": "integer", "minimum": 1},
        "code_sha256": {"type": "object", "minProperties": 1},
        "source_identity": {"const": profile.SOURCE_IDENTITY},
        "owner_authorization_present": {"const": False},
        "consumption_marker_present": {"const": False},
        "measurement_output_present": {"const": False},
        "R4B2_READY": {"const": "NO"},
        "LIVE": {"const": "BLOCKED"},
    },
    "additionalProperties": True,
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
    if not path.is_absolute():
        path = ROOT / path
    if path.is_symlink() or not path.is_file():
        raise PreparationError(f"required artifact is missing or linked: {path}")
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _read_json(path: Path) -> Any:
    if not path.is_absolute():
        path = ROOT / path
    if path.is_symlink() or not path.is_file():
        raise PreparationError(f"required JSON is missing or linked: {path}")
    return json.loads(path.read_text(encoding="utf-8"))


def _verify_code_parent() -> tuple[str, dict[str, Any], Path]:
    code_parent = _git("rev-parse", "HEAD")
    if _git("rev-parse", f"{code_parent}^") != STARTING_HEAD:
        raise PreparationError("Package013 code parent is not a direct child of its required start")
    subprocess.run(
        [
            "git",
            "-C",
            str(ROOT),
            "merge-base",
            "--is-ancestor",
            "99109fac8a5de6338ea3a3eba2bab662cf55101c",
            code_parent,
        ],
        check=True,
        capture_output=True,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    if _git("branch", "--show-current") != profile.EXPECTED_BRANCH:
        raise PreparationError("Package013 preparation is on the wrong branch")
    if _git("rev-parse", "main") != profile.EXPECTED_MAIN:
        raise PreparationError("main differs from the pinned repository identity")
    if _git("status", "--porcelain=v1", "--untracked-files=all"):
        raise PreparationError("Package013 preparation requires a clean implementation commit")
    relation = _git(
        "rev-list", "--left-right", "--count", f"origin/{profile.EXPECTED_BRANCH}...HEAD"
    )
    parts = relation.split()
    if len(parts) != 2 or parts[0] != "0":
        raise PreparationError("cached upstream is behind the Package013 implementation commit")
    if os.environ.get("OV1_MAX_HEAVY_CONCURRENCY", "1") != "1":
        raise PreparationError("OV1_MAX_HEAVY_CONCURRENCY must remain 1")
    from tools.ai_harness.manifest import verify_manifest

    manifest = verify_manifest(ROOT)
    if manifest.get("result") != "PASS":
        raise PreparationError("Package013 implementation-commit manifest does not verify")
    if (ROOT / PACKAGE013_DIR).exists() or (ROOT / PACKAGE013_OUTPUT).exists():
        raise PreparationError("Package013 preparation or output path already exists")
    local_app_data = os.environ.get("LOCALAPPDATA")
    if not local_app_data:
        raise PreparationError("LOCALAPPDATA is required for Package013 absence checks")
    external_root = Path(local_app_data) / "OV1"
    if not external_root.is_dir():
        raise PreparationError("established external OV1 evidence directory is unavailable")
    if any("package013" in item.name.lower() for item in external_root.iterdir()):
        raise PreparationError("Package013 external authorization, marker, or prelaunch exists")
    repair = _read_json(REPAIR_RECEIPT)
    if (
        repair.get("schema") != "ov1.r4b1c2.generic-artifact-path-repair.v1"
        or repair.get("result") != "PASS"
        or repair.get("starting_head") != STARTING_HEAD
        or repair.get("artifact_path_contract_id") != ARTIFACT_PATH_CONTRACT_ID
        or repair.get("package012_reproduction", {}).get("repair_failure_code")
        != PACKAGE012_REPAIR_FAILURE_CODE
    ):
        raise PreparationError("generic artifact-path repair receipt is missing or invalid")
    return (
        code_parent,
        {
            "head": code_parent,
            "branch": profile.EXPECTED_BRANCH,
            "main": profile.EXPECTED_MAIN,
            "cached_upstream_relation": relation,
            "manifest": manifest,
            "external_root": str(external_root),
            "max_heavy_concurrency": 1,
            "repair_receipt_path": REPAIR_RECEIPT.as_posix(),
            "repair_receipt_sha256": _sha256(REPAIR_RECEIPT),
        },
        external_root,
    )


def _verify_package012_failure(external_root: Path) -> dict[str, Any]:
    package_raw = (ROOT / PACKAGE012_PACKAGE).read_bytes()
    package_sha = hashlib.sha256(package_raw).hexdigest()
    receipt = package012._read_json(PACKAGE012_RECEIPT)
    package012._validate_receipt_schema(receipt)
    receipt_sha = _sha256(PACKAGE012_RECEIPT)
    if (
        package_sha != PACKAGE012_SHA256
        or receipt_sha != PACKAGE012_RECEIPT_SHA256
        or receipt.get("package_sha256") != PACKAGE012_SHA256
        or receipt.get("code_parent_head") != "9191e5fae03c41a310d86a943593ce4933120e59"
    ):
        raise PreparationError("Package012 immutable package or receipt identity changed")
    paths = {
        "record": external_root / PACKAGE012_RECORD,
        "adjudication": external_root / PACKAGE012_ADJUDICATION,
        "stdout": external_root / PACKAGE012_STDOUT,
        "stderr": external_root / PACKAGE012_STDERR,
    }
    expected_hashes = {
        "record": PACKAGE012_RECORD_SHA256,
        "adjudication": PACKAGE012_ADJUDICATION_SHA256,
        "stdout": PACKAGE012_STDOUT_SHA256,
        "stderr": PACKAGE012_STDERR_SHA256,
    }
    hashes = {name: _sha256(path) for name, path in paths.items()}
    if hashes != expected_hashes:
        raise PreparationError("Package012 external prelaunch evidence hashes changed")
    record = _read_json(paths["record"])
    adjudication = _read_json(paths["adjudication"])
    outcome = record.get("wrapper_output")
    if (
        record.get("package_id") != profile.PACKAGE012_ID
        or record.get("package_sha256") != PACKAGE012_SHA256
        or record.get("delivery_head") != PACKAGE012_DELIVERY_HEAD
        or record.get("wrapper_invocation_count") != 1
        or record.get("wrapper_exit_code") != 2
        or record.get("prelaunch_validation") != "FAIL"
        or record.get("child_started") != "NO"
        or not isinstance(outcome, dict)
        or outcome.get("PRELAUNCH_VALIDATION") != "FAIL"
        or outcome.get("CHILD_STARTED") != "NO"
        or outcome.get("terminal_reason") != "PRELAUNCH_VALIDATION_FAIL"
        or "Package 010 artifact path differs: heartbeat" not in str(outcome.get("error"))
        or adjudication.get("package_id") != profile.PACKAGE012_ID
        or adjudication.get("package_sha256") != PACKAGE012_SHA256
        or adjudication.get("delivery_head") != PACKAGE012_DELIVERY_HEAD
        or adjudication.get("PRELAUNCH_VALIDATION") != "FAIL"
        or adjudication.get("PACKAGE_PRELAUNCH_VALIDATION")
        != "FAIL_AT_ARTIFACT_PATH_BINDING; SUCCESS_FIELD_NOT_EMITTED"
        or adjudication.get("CHILD_STARTED") != "NO"
        or adjudication.get("failing_artifact_key") != "heartbeat"
        or adjudication.get("package_pinned_heartbeat_path") != PACKAGE012_PINNED_HEARTBEAT
        or adjudication.get("wrapper_expected_heartbeat_path")
        != PACKAGE012_WRAPPER_EXPECTED_HEARTBEAT
        or adjudication.get("runtime_eligibility_adjudication") != "UNRESOLVED"
        or adjudication.get("device_mapping_observation") != "NOT_REACHED"
        or adjudication.get("event_observation") != "NOT_REACHED"
        or adjudication.get("owner_authorization_present") != "NO"
        or adjudication.get("consumption_marker_present") != "NO"
        or adjudication.get("measurement_output_present") != "NO"
        or adjudication.get("measurement_child_started") is not False
        or adjudication.get("second_wrapper_invocation_performed") is not False
    ):
        raise PreparationError("Package012 failed-prelaunch disposition does not match evidence")
    authorization = external_root / "R4B1C2-Package012-authorization.json"
    marker = external_root / f"R4B1C2-Package012-{PACKAGE012_SHA256}.consumed.json"
    if (
        authorization.exists()
        or marker.exists()
        or (ROOT / profile.PACKAGE012_OUTPUT_RELATIVE).exists()
    ):
        raise PreparationError("Package012 authorization, consumption, or output boundary changed")
    return {
        "result": "PASS_UNCHANGED_FAILED_PRELAUNCH_UNLAUNCHED_UNCONSUMED_SUPERSEDED",
        "package_id": profile.PACKAGE012_ID,
        "package_sha256": package_sha,
        "preparation_receipt_sha256": receipt_sha,
        "code_parent_head": receipt["code_parent_head"],
        "delivery_head": PACKAGE012_DELIVERY_HEAD,
        "prelaunch_validation": "FAIL",
        "package_prelaunch_validation": adjudication["PACKAGE_PRELAUNCH_VALIDATION"],
        "child_started": "NO",
        "failure_code": PACKAGE012_ROOT_CAUSE_CODE,
        "repair_failure_code": PACKAGE012_REPAIR_FAILURE_CODE,
        "logical_artifact_name": "heartbeat",
        "canonical_path": PACKAGE012_PINNED_HEARTBEAT,
        "package_pinned_path": PACKAGE012_PINNED_HEARTBEAT,
        "stale_wrapper_expected_path": PACKAGE012_WRAPPER_EXPECTED_HEARTBEAT,
        "exact_wrapper_error": outcome["error"],
        "external_evidence_paths": {name: str(path) for name, path in paths.items()},
        "external_evidence_sha256": hashes,
        "runtime_eligibility": "UNRESOLVED",
        "device_observation": "NOT_REACHED",
        "event_observation": "NOT_REACHED",
        "launched": False,
        "consumed": False,
        "superseded_for_execution": True,
        "retry_permitted": False,
        "authorization_present": False,
        "consumption_marker_present": False,
        "measurement_output_present": False,
    }


def _verify_historical_packages(external_root: Path) -> dict[str, Any]:
    prior = package012._verify_historical_packages(external_root)
    package012_failure = _verify_package012_failure(external_root)
    return {
        **prior,
        "package_012_disposition": package012_failure,
        "package012": package012_failure,
    }


def _verify_focused_verification() -> dict[str, Any]:
    record = _read_json(SUPPORT_RECEIPT)
    schema_errors = list(Draft202012Validator(SUPPORT_VERIFICATION_SCHEMA).iter_errors(record))
    if schema_errors:
        raise PreparationError("Package013 focused verification receipt fails its JSON schema")
    expected_hashes = {
        relative: _sha256(ROOT / relative)
        for relative in sorted(profile.PACKAGE013_REQUIRED_CODE_PATHS)
    }
    checks = record.get("checks")
    observed_ids = (
        {
            row.get("check_id")
            for row in checks
            if isinstance(row, dict) and row.get("result") == "PASS" and row.get("exit_code") == 0
        }
        if isinstance(checks, list)
        else set()
    )
    if (
        record.get("schema") != "ov1.r4b1c2.package013.support-verification.v1"
        or record.get("result") != "PASS"
        or record.get("starting_head") != STARTING_HEAD
        or record.get("implementation_sha256") != expected_hashes
        or observed_ids != EXPECTED_VERIFICATION_CHECKS
        or len(checks) != len(EXPECTED_VERIFICATION_CHECKS)
        or record.get("heavy_workload_run") is not False
        or record.get("package013_measurement_authorized") is not False
        or record.get("package013_authorization_present") is not False
        or record.get("package013_consumption_marker_present") is not False
        or record.get("package013_measurement_output_present") is not False
    ):
        raise PreparationError("Package013 focused verification receipt is incomplete or stale")
    return {
        "path": SUPPORT_RECEIPT.as_posix(),
        "sha256": _sha256(SUPPORT_RECEIPT),
        "result": "PASS",
        "checks": checks,
        "heavy_workload_run": False,
        "package013_measurement_authorized": False,
    }


def _verify_startup_qualification() -> dict[str, Any]:
    current_hashes = {
        relative: _sha256(ROOT / relative)
        for relative in sorted(profile.PACKAGE013_REQUIRED_CODE_PATHS)
    }
    candidates = sorted((ROOT / STARTUP_ROOT).glob(f"PACKAGE013-STARTUP-*/{STARTUP_RECEIPT_NAME}"))
    matching: list[tuple[Path, dict[str, Any]]] = []
    for path in candidates:
        receipt = _read_json(path)
        if receipt.get("implementation_sha256") == current_hashes:
            matching.append((path, receipt))
    if len(matching) != 1:
        raise PreparationError("exactly one Package013 startup receipt must bind current code pins")
    path, receipt = matching[0]
    if (
        receipt.get("schema") != "ov1.r4b1c2.package013.startup-qualification.v1"
        or receipt.get("result") != "PASS"
        or receipt.get("verdict") != "PASS"
        or receipt.get("starting_head") != STARTING_HEAD
        or receipt.get("branch") != profile.EXPECTED_BRANCH
        or receipt.get("qualified_scenarios") != EXPECTED_STARTUP_SCENARIOS
        or receipt.get("package_013_measurement_launched") is not False
        or receipt.get("package_013_production_output_before_after", {}).get("unchanged")
        is not True
        or receipt.get("package_013_authorization_present") is not False
        or receipt.get("package_013_external_evidence_present") is not False
        or receipt.get("package_013_package_prepared") is not False
        or receipt.get("package_012_failed_output_before_after", {}).get("unchanged") is not True
        or receipt.get("package_012_authorization_present") is not False
        or receipt.get("package_012_consumption_marker_present") is not False
        or receipt.get("historical_packages_before_after", {}).get("unchanged") is not True
        or receipt.get("package_012_external_failure_evidence_before_after", {}).get("unchanged")
        is not True
        or receipt.get("owner_authorization_present") is not False
        or receipt.get("network_activity") is not False
        or receipt.get("preserved_source_traversal") is not False
        or receipt.get("fresh_production_spool") is not False
        or receipt.get("heavy_workload_run") is not False
    ):
        raise PreparationError("Package013 production-wrapper startup qualification failed")
    return {
        "path": path.relative_to(ROOT).as_posix(),
        "sha256": _sha256(path),
        "result": "PASS",
        "scenarios": EXPECTED_STARTUP_SCENARIOS,
        "implementation_sha256": current_hashes,
    }


def _build_package013(
    *,
    code_parent: str,
    template: Mapping[str, Any],
    source_metadata: Mapping[str, Any],
    historical: Mapping[str, Any],
    startup: Mapping[str, Any],
) -> dict[str, Any]:
    profile._configure_package_context(profile.PACKAGE013_ID)
    package = package012._build_package012(
        code_parent=code_parent,
        template=template,
        source_metadata=source_metadata,
        package009_disposition=historical["package009_disposition"],
        package010_disposition=historical["package010_disposition"],
        package011_disposition=historical["package011_disposition"],
        startup=startup,
    )
    package["task_id"] = profile.PACKAGE013_TASK_ID
    package["package_id"] = profile.PACKAGE013_ID
    package["package_path"] = str((ROOT / PACKAGE013_PACKAGE).resolve())
    package["output_directory"] = str((ROOT / PACKAGE013_OUTPUT).resolve())
    package["artifact_path_contract_id"] = ARTIFACT_PATH_CONTRACT_ID
    package["artifact_paths"] = build_artifact_paths(ROOT, profile.PACKAGE013_ID)["artifact_paths"]
    package["allowed_delivery_paths"] = sorted(profile.PACKAGE013_ALLOWED_DELIVERY_PATHS)
    package["code_sha256"] = {
        relative: _sha256(ROOT / relative)
        for relative in sorted(
            set(template.get("code_sha256", {})) | profile.PACKAGE013_REQUIRED_CODE_PATHS
        )
    }
    package["expected_head_binding"] = {
        "code_commit_head": code_parent,
        "delivery_commit_parent": code_parent,
        "delivery_commit_paths": sorted(profile.PACKAGE013_ALLOWED_DELIVERY_PATHS),
        "owner_command_expected_head": (
            "The external production nonlaunch record binds this immutable Package013 SHA-256 "
            "and literal delivery HEAD. The wrapper requires the exact code parent, allowlisted "
            "delivery paths, and a clean worktree."
        ),
    }
    package["owner_authorization_receipt_path_rule"] = (
        r"LOCALAPPDATA\OV1\R4B1C2-Package013-authorization.json"
    )
    package["persistent_one_use_marker_path_rule"] = profile.PACKAGE013_MARKER_PATH_RULE
    package["cancel_command"] = (
        "In the same PowerShell console running the qualified wrapper, press Ctrl+C once; "
        "the wrapper cancels the child process tree and records an incomplete terminal state. "
        "This Package013 attempt is one-use and cannot be retried."
    )
    package["prelaunch_only_command"] = (
        "pwsh -NoProfile -File tools/market_data/run_r4b1c2_resource_gap.ps1 "
        "-ExpectedHead <literal delivery HEAD> -PackageSha256 <literal Package013 SHA-256> "
        "-PrelaunchOnly"
    )
    package["owner_command_exact"] = (
        "This preparation grants no authorization. A fresh explicit owner authorization must "
        "bind this exact immutable Package013 SHA and delivery HEAD before one measurement "
        "attempt; eligibility evidence alone is not authorization."
    )
    package["one_use_rule"] = (
        "A fresh explicit owner authorization for this exact Package013 and delivery HEAD can "
        "permit one attempt only. Consumption marker creation, output collision, failure, "
        "cancellation, watchdog/resource guard, or uncertain terminal permanently consumes "
        "the one-use boundary; no retry or automatic second attempt is permitted."
    )
    package["package_012_disposition"] = dict(historical["package_012_disposition"])
    package["package_012_prepared"] = True
    package["package_012_launched"] = False
    package["package_013_prepared"] = True
    package["package_013_launched"] = False
    package["prelaunch_only_child_started"] = False
    package["prelaunch_only_marker_created"] = False
    package["startup_qualification"] = {
        **package["startup_qualification"],
        "package_012_measurement_launched": False,
        "package_013_measurement_launched": False,
    }
    package["failure_condition"] = [
        "Any failed package, source, resource, host, device, event, process, or one-use gate "
        "prevents measurement child creation.",
        "Any missing lifecycle, I/O, source, spool, or report evidence, cap breach, mismatch, "
        "controlled termination, or uncertain terminal is incomplete and permanently consumes "
        "Package013's one-use boundary.",
        "Package009 is consumed and nonreusable; Packages010–012 remain immutable. Package013 "
        "has no retry, automatic second attempt, or R4B2 launch.",
    ]
    package["package_content_hash_definition"] = (
        "SHA-256 of exact UTF-8 JSON package bytes including the final newline; the preparation "
        "receipt and external prelaunch record bind this value because the package omits its own "
        "digest."
    )
    return package


def _make_receipt(
    *,
    code_parent: str,
    repository_state: Mapping[str, Any],
    historical: Mapping[str, Any],
    source_metadata: Mapping[str, Any],
    plan: Mapping[str, Any],
    focused_verification: Mapping[str, Any],
    startup: Mapping[str, Any],
    package: Mapping[str, Any],
    package_bytes: bytes,
    package_sha256: str,
) -> dict[str, Any]:
    return {
        "task_id": profile.PACKAGE013_TASK_ID,
        "verdict": "PASS_WITH_BLOCKERS",
        "schema": "ov1.r4b1c2.package013.preparation.v1",
        "starting_head": STARTING_HEAD,
        "starting_repository_state": dict(repository_state),
        "code_parent_head": code_parent,
        "delivery_head": "PENDING_DIRECT_CHILD_DELIVERY_COMMIT",
        "delivery_relationship": "Package013 delivery must be a direct child of code_parent_head.",
        "package009_immutability": historical["package009"],
        "package010_immutability": historical["package010"],
        "package011_disposition": historical["package011_disposition"],
        "package_012_failed_prelaunch": historical["package_012_disposition"],
        "package_012_failure_evidence": {
            "record_path": str(
                historical["package_012_disposition"]["external_evidence_paths"]["record"]
            ),
            "record_sha256": historical["package_012_disposition"]["external_evidence_sha256"][
                "record"
            ],
            "adjudication_path": str(
                historical["package_012_disposition"]["external_evidence_paths"]["adjudication"]
            ),
            "adjudication_sha256": historical["package_012_disposition"][
                "external_evidence_sha256"
            ]["adjudication"],
        },
        "repair_evidence_receipt": {
            "path": REPAIR_RECEIPT.as_posix(),
            "sha256": repository_state["repair_receipt_sha256"],
            "result": "PASS",
        },
        "canonical_artifact_path_contract": {
            "contract_id": ARTIFACT_PATH_CONTRACT_ID,
            "project_evidence_root": "evidence/OV1-001",
            "owner_run_root": "evidence/OV1-001/owner_pilot_runs",
            "package_generation_changes_only_run_directory": True,
            "logical_artifact_count": 18,
        },
        "package_id": profile.PACKAGE013_ID,
        "package_sha256": package_sha256,
        "package_bytes": len(package_bytes),
        "package_path": PACKAGE013_PACKAGE.as_posix(),
        "code_pin_count": len(package["code_sha256"]),
        "code_sha256": package["code_sha256"],
        "source_identity": profile.SOURCE_IDENTITY,
        "session_identity": {
            "session_id": profile.SOURCE_ID,
            "manifest_sha256": profile.SESSION_MANIFEST_SHA256,
            "manifest_file_sha256": profile.SESSION_MANIFEST_FILE_SHA256,
        },
        "spool_identity": {
            "manifest_sha256": profile.SPOOL_SHA256,
            "path": str(SPOOL),
            "existing_spool_mutated": False,
            "fresh_workload_spool_created": False,
        },
        "source_selection": dict(source_metadata),
        "source_selection_contract": profile.SOURCE_SELECTION_CONTRACT,
        "source_selected_file_count": 51,
        "source_selected_bytes": 2_489_906_215,
        "duplicate_selected_paths": 0,
        "capture_manifest_occurrences": 1,
        "policy_versions": {
            "successor_eligibility": {
                "policy_id": "SUCCESSOR_MEASUREMENT_ELIGIBILITY",
                "version": 1,
            },
            "backing_device": {
                "policy_id": "BACKING_DEVICE_RUNTIME_MONITORING_SUFFICIENT",
                "version": 1,
            },
        },
        "mapping_contract": {
            "contract_id": "ov1.r4b1c2.device-mapping.v1",
            "version": 1,
            "signature_algorithm": "SHA256",
            "canonicalization": "sorted compact JSON, UTF-8 without BOM, explicit nulls",
            "health_validation_separate_from_identity_digest": True,
        },
        "source_build_progress_binding": profile.SUCCESSOR_QUALIFICATION_RECEIPTS[
            "source_build_progress"
        ],
        "host_resource_guard_binding": profile.SUCCESSOR_QUALIFICATION_RECEIPTS[
            "host_resource_guard"
        ],
        "backing_device_observer_binding": profile.SUCCESSOR_QUALIFICATION_RECEIPTS[
            "backing_device_observer"
        ],
        "eligibility_contract_binding": {
            "policy_id": "SUCCESSOR_MEASUREMENT_ELIGIBILITY",
            "version": 1,
            "qualified_control_evidence": package["successor_eligibility_contract"][
                "qualified_control_evidence"
            ],
            "runtime_evidence_separate": True,
            "child_entry_re_adjudication": True,
        },
        "production_wrapper_startup_qualification": {
            "path": startup["path"],
            "sha256": startup["sha256"],
            "result": "PASS",
            "scenarios": list(startup["scenarios"]),
        },
        "focused_verification": dict(focused_verification),
        "process_lifecycle_binding": profile.SUCCESSOR_QUALIFICATION_RECEIPTS["process_lifecycle"],
        "process_member_numeric_limit_required": "NO",
        "process_accounting_invariants": package["successor_eligibility_contract"][
            "process_accounting_policy"
        ]["required_invariants"],
        "resource_plan": dict(plan),
        "resource_limits": {
            "process_tree_rss_cap_bytes": 603_979_776,
            "available_physical_memory_floor_bytes": 1_140_850_688,
            "whole_host_commit_headroom_reserve_bytes": 1_140_850_688,
            "minimum_free_disk_during_run_bytes": package["minimum_free_disk_during_run_bytes"],
            "minimum_free_disk_before_start_bytes": package["minimum_free_disk_before_start_bytes"],
            "cumulative_logical_read_io_cap_bytes": 68_719_476_736,
            "administrative_watchdog_seconds": 3_459,
            "watchdog_is_R4B2_T_limit": False,
            "max_heavy_concurrency": 1,
        },
        "verification": {
            "package_creation": "PASS",
            "package_profile_validation": "PASS_IN_MEMORY_BEFORE_WRITE",
            "metadata_only_source_validation": "PASS",
            "resource_plan_validation": "PASS",
            "receipt_schema_validation": "PASS",
            "final_delivery_manifest": "PENDING_FINAL_DELIVERY_COMMIT",
            "production_prelaunch": "PENDING_FINAL_DELIVERY_COMMIT",
        },
        "owner_authorization_present": False,
        "consumption_marker_present": False,
        "measurement_output_present": False,
        "measurement_attempt_authorized": False,
        "existing_spool_payload_read_or_written": False,
        "source_payload_bytes_read": 0,
        "heavy_workload_run": False,
        "R4B2_READY": "NO",
        "LIVE": "BLOCKED",
        "created_at_utc": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
    }


def _validate_receipt_schema(receipt: Mapping[str, Any]) -> None:
    errors = sorted(
        Draft202012Validator(PREPARATION_RECEIPT_SCHEMA).iter_errors(dict(receipt)),
        key=lambda error: list(error.absolute_path),
    )
    if errors:
        details = "; ".join(
            f"/{'/'.join(map(str, error.absolute_path))}: {error.message}" for error in errors
        )
        raise PreparationError(f"Package013 preparation receipt schema failed: {details}")


def prepare() -> dict[str, Any]:
    code_parent, repository_state, external_root = _verify_code_parent()
    focused_verification = _verify_focused_verification()
    historical = _verify_historical_packages(external_root)
    startup = _verify_startup_qualification()
    template = package012._read_json(package012.PACKAGE010_PACKAGE)
    if template.get("package_id") != profile.PACKAGE010_ID:
        raise PreparationError("Package010 immutable workload template identity differs")
    source_metadata, plan = package011._source_and_plan(template)
    if (
        source_metadata.get("selected_file_count") != 51
        or source_metadata.get("selected_bytes") != 2_489_906_215
        or source_metadata.get("duplicate_selected_paths") != 0
        or source_metadata.get("capture_manifest_occurrences") != 1
        or source_metadata.get("payload_bytes_read") != 0
    ):
        raise PreparationError("metadata-only source validation differs from the fixed contract")
    package = _build_package013(
        code_parent=code_parent,
        template=template,
        source_metadata=source_metadata,
        historical=historical,
        startup=startup,
    )
    package_bytes = (
        json.dumps(package, sort_keys=True, indent=2, ensure_ascii=False) + "\n"
    ).encode("utf-8")
    package_sha256 = hashlib.sha256(package_bytes).hexdigest()
    profile._configure_package_context(profile.PACKAGE013_ID)
    validated_package = profile.validate_package(
        ROOT / PACKAGE013_PACKAGE,
        package_sha256,
        package_bytes=package_bytes,
    )
    if profile.validate_source_metadata(validated_package) != source_metadata:
        raise PreparationError("serialized Package013 source metadata differs")
    if validated_package.get("artifact_path_contract_id") != ARTIFACT_PATH_CONTRACT_ID:
        raise PreparationError("Package013 omitted its canonical artifact-path contract binding")
    receipt = _make_receipt(
        code_parent=code_parent,
        repository_state=repository_state,
        historical=historical,
        source_metadata=source_metadata,
        plan=plan,
        focused_verification=focused_verification,
        startup=startup,
        package=validated_package,
        package_bytes=package_bytes,
        package_sha256=package_sha256,
    )
    _validate_receipt_schema(receipt)
    authorization = external_root / "R4B1C2-Package013-authorization.json"
    marker = external_root / f"R4B1C2-Package013-{package_sha256}.consumed.json"
    if (
        authorization.exists()
        or marker.exists()
        or any("package013" in item.name.lower() for item in external_root.iterdir())
        or (ROOT / PACKAGE013_OUTPUT).exists()
        or (ROOT / PACKAGE013_DIR).exists()
    ):
        raise PreparationError(
            "Package013 preparation crossed its unique output or authority boundary"
        )

    package_dir = ROOT / PACKAGE013_DIR
    package_dir.mkdir(parents=True, exist_ok=False)
    package_path = ROOT / PACKAGE013_PACKAGE
    with package_path.open("xb") as stream:
        stream.write(package_bytes)
    receipt_path = ROOT / PACKAGE013_RECEIPT
    receipt_bytes = (
        json.dumps(receipt, sort_keys=True, indent=2, ensure_ascii=False) + "\n"
    ).encode("utf-8")
    with receipt_path.open("xb") as stream:
        stream.write(receipt_bytes)
    if _sha256(PACKAGE013_PACKAGE) != package_sha256:
        raise PreparationError("written immutable Package013 SHA-256 differs from candidate")
    profile.validate_package(package_path, package_sha256)
    if authorization.exists() or marker.exists() or (ROOT / PACKAGE013_OUTPUT).exists():
        raise PreparationError("Package013 preparation created authority, consumption, or output")
    return {
        "result": "PASS_PACKAGE013_PREPARED",
        "package_id": profile.PACKAGE013_ID,
        "package_sha256": package_sha256,
        "package_path": str(package_path),
        "preparation_receipt_path": str(receipt_path),
        "preparation_receipt_sha256": _sha256(PACKAGE013_RECEIPT),
        "code_parent_head": code_parent,
        "code_pin_count": len(package["code_sha256"]),
        "source_file_count": 51,
        "source_bytes": 2_489_906_215,
        "duplicate_paths": 0,
        "source_payload_bytes_read": 0,
        "authorization_present": False,
        "consumption_marker_present": False,
        "measurement_output_present": False,
        "R4B2_READY": "NO",
        "LIVE": "BLOCKED",
    }


def main() -> int:
    try:
        result = prepare()
        print(json.dumps(result, sort_keys=True))
    except (OSError, PreparationError, ValueError, KeyError, TypeError) as exc:
        print(f"PACKAGE013_PREPARATION=FAIL: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
