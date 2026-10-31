"""Prepare one immutable Package012 without creating measurement authority."""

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

from tools.market_data import prepare_r4b1c2_package010 as package010  # noqa: E402
from tools.market_data import prepare_r4b1c2_package011 as package011  # noqa: E402
from tools.market_data import profile_r4b1c2_resource_gap009 as profile  # noqa: E402
from tools.market_data.profile_r4a_throughput import SPOOL  # noqa: E402
from tools.market_data.r4b1c2_artifact_paths import build_artifact_paths  # noqa: E402

STARTING_HEAD = profile.PACKAGE012_STARTING_HEAD
PACKAGE009_SHA256 = package011.PACKAGE009_SHA256
PACKAGE010_SHA256 = package011.PACKAGE010_SHA256
PACKAGE011_SHA256 = "1de8e22019280920f3a3a520972cee76597198e2db05276e26d1053c7b5fca0b"
PACKAGE011_RECEIPT_SHA256 = "e75cbc19a776582aa91cb177039b13dbc2a7213e8af50bc07b258e9a219be453"
PACKAGE011_DELIVERY_HEAD = "14720d0a1d1d4e7f99af1af81b2ce03a45a54ba7"
PACKAGE011_PRELAUNCH_SHA256 = "0817201ceebffe684901a07ae89cecc20f96fc13c4376b1e51f957697ca668f6"
REPAIR_RECEIPT = package011.REPAIR_RECEIPT
PACKAGE009_PACKAGE = package011.PACKAGE009_PACKAGE
PACKAGE010_PACKAGE = package011.PACKAGE010_PACKAGE
PACKAGE011_PACKAGE = package011.PACKAGE011_PACKAGE
PACKAGE011_RECEIPT = package011.PACKAGE011_RECEIPT
PACKAGE012_DIR = Path("evidence/OV1-001/R4B1C2_INSTRUMENTED_RESOURCE_GAP_012_PREP")
PACKAGE012_PACKAGE = PACKAGE012_DIR / "owner-run-package.json"
PACKAGE012_RECEIPT = PACKAGE012_DIR / (
    "OV1-001_R4B1C2_INSTRUMENTED_RESOURCE_GAP_012_PREPARATION_EVIDENCE_RECEIPT.json"
)
PACKAGE012_OUTPUT = profile.PACKAGE012_OUTPUT_RELATIVE
STARTUP_ROOT = Path("evidence/OV1-001/R4B1C2_PACKAGE012_STARTUP_QUALIFICATION")
STARTUP_RECEIPT_NAME = "OV1-001_R4B1C2_PACKAGE012_STARTUP_QUALIFICATION_RECEIPT.json"
SUPPORT_VERIFICATION_RECEIPT = Path(
    "evidence/OV1-001/R4B1C2_PACKAGE012_SUPPORT/"
    "OV1-001_R4B1C2_PACKAGE012_SUPPORT_EVIDENCE_RECEIPT.json"
)
PACKAGE011_EXTERNAL_PRELAUNCH = Path(
    "R4B1C2-Package011-PRELAUNCH-14720d0a1d1d4e7f99af1af81b2ce03a45a54ba7.json"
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
EXPECTED_VERIFICATION_CHECKS = {
    "package012_tests",
    "package011_immutability_regression",
    "eligibility_contract_tests",
    "mapping_signature_tests",
    "backing_device_observer_tests",
    "host_guard_tests",
    "source_build_progress_tests",
    "stale_guard_tests",
    "source_byte_accounting_tests",
    "startup_wrapper_qualification",
    "native_lifecycle_tests",
    "profile_resource_plan_schema",
    "evidence_schema_validation",
    "powershell_ast_parse",
    "ruff_check_and_format",
    "strict_mypy",
    "compileall",
    "repository_preflight",
    "manifest_verification",
    "git_diff_check",
}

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
        "package012_measurement_authorized",
    ],
    "properties": {
        "schema": {"const": "ov1.r4b1c2.package012.support-verification.v1"},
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
        "package012_measurement_authorized": {"const": False},
        "package012_authorization_present": {"const": False},
        "package012_consumption_marker_present": {"const": False},
        "package012_measurement_output_present": {"const": False},
    },
    "additionalProperties": True,
}


class PreparationError(RuntimeError):
    """Package012 preparation failed a frozen identity or safety gate."""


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


def _validate_receipt_schema(receipt: Mapping[str, Any]) -> None:
    errors = sorted(
        Draft202012Validator(PREPARATION_RECEIPT_SCHEMA).iter_errors(dict(receipt)),
        key=lambda error: list(error.absolute_path),
    )
    if errors:
        details = "; ".join(
            f"/{'/'.join(map(str, error.absolute_path))}: {error.message}" for error in errors
        )
        raise PreparationError(f"Package012 preparation receipt schema failed: {details}")


PREPARATION_RECEIPT_SCHEMA: dict[str, Any] = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "type": "object",
    "required": [
        "task_id",
        "verdict",
        "schema",
        "starting_head",
        "code_parent_head",
        "package009_immutability",
        "package010_immutability",
        "package011_disposition",
        "successor_repair_receipt",
        "package_id",
        "package_sha256",
        "package_path",
        "code_pin_count",
        "code_sha256",
        "source_identity",
        "session_identity",
        "spool_identity",
        "source_selection",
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
        "task_id": {"const": profile.PACKAGE012_TASK_ID},
        "verdict": {"const": "PASS_WITH_BLOCKERS"},
        "schema": {"const": "ov1.r4b1c2.package012.preparation.v1"},
        "starting_head": {"const": STARTING_HEAD},
        "package_id": {"const": profile.PACKAGE012_ID},
        "package_sha256": {"type": "string", "pattern": "^[0-9a-f]{64}$"},
        "package_path": {"const": PACKAGE012_PACKAGE.as_posix()},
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


def _verify_code_parent() -> tuple[str, dict[str, Any]]:
    code_parent = _git("rev-parse", "HEAD")
    if _git("rev-parse", f"{code_parent}^") != STARTING_HEAD:
        raise PreparationError("Package012 code parent is not a direct child of the required start")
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
        raise PreparationError("Package012 preparation is on the wrong branch")
    if _git("rev-parse", "main") != profile.EXPECTED_MAIN:
        raise PreparationError("main differs from the pinned repository identity")
    if _git("status", "--porcelain=v1", "--untracked-files=all"):
        raise PreparationError("Package012 preparation requires a clean code parent")
    relation = _git(
        "rev-list", "--left-right", "--count", f"origin/{profile.EXPECTED_BRANCH}...HEAD"
    )
    parts = relation.split()
    if len(parts) != 2 or parts[0] != "0":
        raise PreparationError("cached upstream is behind the Package012 code parent")
    if os.environ.get("OV1_MAX_HEAVY_CONCURRENCY", "1") != "1":
        raise PreparationError("OV1_MAX_HEAVY_CONCURRENCY must remain 1")
    from tools.ai_harness.manifest import verify_manifest

    manifest = verify_manifest(ROOT)
    if manifest.get("result") != "PASS":
        raise PreparationError("Package012 code-parent manifest does not verify")
    if (ROOT / PACKAGE012_DIR).exists() or (ROOT / PACKAGE012_OUTPUT).exists():
        raise PreparationError("Package012 preparation/output path already exists")
    local_app_data = os.environ.get("LOCALAPPDATA")
    if not local_app_data:
        raise PreparationError("LOCALAPPDATA is required for Package012 absence checks")
    external_root = Path(local_app_data) / "OV1"
    if not external_root.is_dir():
        raise PreparationError("established external OV1 evidence directory is unavailable")
    if any("package012" in item.name.lower() for item in external_root.iterdir()):
        raise PreparationError("Package012 external authorization/marker/prelaunch evidence exists")
    return code_parent, {
        "head": code_parent,
        "branch": profile.EXPECTED_BRANCH,
        "main": profile.EXPECTED_MAIN,
        "runtime_eligibility_repair_commit_is_ancestor": "99109fac8a5de6338ea3a3eba2bab662cf55101c",
        "cached_upstream_relation": relation,
        "manifest": manifest,
        "external_root": str(external_root),
        "max_heavy_concurrency": 1,
    }


def _verify_focused_verification() -> dict[str, Any]:
    record = _read_json(SUPPORT_VERIFICATION_RECEIPT)
    schema_errors = list(Draft202012Validator(SUPPORT_VERIFICATION_SCHEMA).iter_errors(record))
    if schema_errors:
        raise PreparationError("Package012 focused verification receipt schema failed")
    expected_hashes = {
        relative: _sha256(ROOT / relative) for relative in profile.PACKAGE012_REQUIRED_CODE_PATHS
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
        record.get("schema") != "ov1.r4b1c2.package012.support-verification.v1"
        or record.get("result") != "PASS"
        or record.get("starting_head") != STARTING_HEAD
        or record.get("heavy_workload_run") is not False
        or record.get("package012_measurement_authorized") is not False
        or record.get("implementation_sha256") != expected_hashes
        or observed_ids != EXPECTED_VERIFICATION_CHECKS
    ):
        raise PreparationError("Package012 focused verification receipt is incomplete or stale")
    return {
        "path": SUPPORT_VERIFICATION_RECEIPT.as_posix(),
        "sha256": _sha256(SUPPORT_VERIFICATION_RECEIPT),
        "result": "PASS",
        "checks": checks,
        "heavy_workload_run": False,
        "package012_measurement_authorized": False,
    }


def _verify_historical_packages(external_root: Path) -> dict[str, Any]:
    package009 = package010._verify_package009_immutability()
    package010_disposition = package011._verify_package010_immutability(external_root)
    package011_raw = (ROOT / PACKAGE011_PACKAGE).read_bytes()
    package011_sha = hashlib.sha256(package011_raw).hexdigest()
    if package011_sha != PACKAGE011_SHA256:
        raise PreparationError("Package011 immutable bytes changed")
    receipt = package011._read_json(PACKAGE011_RECEIPT)
    package011._validate_receipt_schema(receipt)
    receipt_sha = _sha256(PACKAGE011_RECEIPT)
    if (
        receipt_sha != PACKAGE011_RECEIPT_SHA256
        or receipt.get("package_sha256") != PACKAGE011_SHA256
    ):
        raise PreparationError("Package011 preparation receipt no longer binds its package")
    external_path = external_root / PACKAGE011_EXTERNAL_PRELAUNCH
    external_sha = _sha256(external_path)
    if external_sha != PACKAGE011_PRELAUNCH_SHA256:
        raise PreparationError("Package011 historical production prelaunch record changed")
    external = _read_json(external_path)
    outcome = external.get("outcome")
    if (
        external.get("package_id") != profile.PACKAGE011_ID
        or external.get("package_sha256") != PACKAGE011_SHA256
        or external.get("delivery_head") != PACKAGE011_DELIVERY_HEAD
        or not isinstance(outcome, dict)
        or outcome.get("PRELAUNCH_VALIDATION") != "PASS"
        or outcome.get("CHILD_STARTED") != "NO"
        or outcome.get("runtime_eligibility_adjudication") != "UNRESOLVED"
    ):
        raise PreparationError("Package011 historical production prelaunch identity differs")
    authorization = external_root / "R4B1C2-Package011-authorization.json"
    marker = external_root / f"R4B1C2-Package011-{PACKAGE011_SHA256}.consumed.json"
    if (
        authorization.exists()
        or marker.exists()
        or (ROOT / profile.PACKAGE011_OUTPUT_RELATIVE).exists()
    ):
        raise PreparationError("Package011 authorization, consumption, or output boundary changed")
    package011_disposition = {
        "result": "PASS_UNCHANGED_UNLAUNCHED_UNCONSUMED_SUPERSEDED_FOR_EXECUTION",
        "package_id": profile.PACKAGE011_ID,
        "package_sha256": package011_sha,
        "preparation_receipt_sha256": receipt_sha,
        "historical_prelaunch_path": PACKAGE011_EXTERNAL_PRELAUNCH.as_posix(),
        "historical_prelaunch_sha256": external_sha,
        "delivery_head": PACKAGE011_DELIVERY_HEAD,
        "prelaunch_validation": "PASS",
        "child_started": "NO",
        "runtime_eligibility": "UNRESOLVED",
        "launched": False,
        "consumed": False,
        "superseded_for_execution": True,
        "authorization_present": False,
        "consumption_marker_present": False,
        "measurement_output_present": False,
    }
    return {
        "package009": package009,
        "package010": package010_disposition,
        "package011": package011_disposition,
        "package011_disposition": package011_disposition,
        **package011_disposition,
        "package009_disposition": package009,
        "package010_disposition": package010_disposition,
    }


def _verify_startup_qualification() -> dict[str, Any]:
    current_hashes = {
        relative: _sha256(ROOT / relative)
        for relative in sorted(profile.PACKAGE012_REQUIRED_CODE_PATHS)
    }
    candidates = sorted((ROOT / STARTUP_ROOT).glob(f"PACKAGE012-STARTUP-*/{STARTUP_RECEIPT_NAME}"))
    matching: list[tuple[Path, dict[str, Any]]] = []
    for path in candidates:
        receipt = _read_json(path)
        if receipt.get("implementation_sha256") == current_hashes:
            matching.append((path, receipt))
    if len(matching) != 1:
        raise PreparationError("exactly one Package012 startup receipt must bind current code pins")
    path, receipt = matching[0]
    if (
        receipt.get("schema") != "ov1.r4b1c2.package012.startup-qualification.v1"
        or receipt.get("result") != "PASS"
        or receipt.get("verdict") != "PASS"
        or receipt.get("starting_head") != STARTING_HEAD
        or receipt.get("branch") != profile.EXPECTED_BRANCH
        or receipt.get("qualified_scenarios") != EXPECTED_STARTUP_SCENARIOS
        or receipt.get("package_012_measurement_launched") is not False
        or receipt.get("package_012_production_output_before_after", {}).get("unchanged")
        is not True
        or receipt.get("package_012_authorization_present") is not False
        or receipt.get("package_012_external_evidence_present") is not False
        or receipt.get("package_012_package_prepared") is not False
        or receipt.get("network_activity") is not False
        or receipt.get("preserved_source_traversal") is not False
        or receipt.get("fresh_production_spool") is not False
    ):
        raise PreparationError("Package012 production-wrapper startup qualification failed")
    return {
        "path": path.relative_to(ROOT).as_posix(),
        "sha256": _sha256(path),
        "result": "PASS",
        "scenarios": EXPECTED_STARTUP_SCENARIOS,
        "implementation_sha256": current_hashes,
    }


def _build_package012(
    *,
    code_parent: str,
    template: Mapping[str, Any],
    source_metadata: Mapping[str, Any],
    package009_disposition: Mapping[str, Any],
    package010_disposition: Mapping[str, Any],
    package011_disposition: Mapping[str, Any],
    startup: Mapping[str, Any],
) -> dict[str, Any]:
    package = package011._build_package(
        code_parent=code_parent,
        template=template,
        source_metadata=source_metadata,
        package009_disposition=package009_disposition,
        package010_disposition=package010_disposition,
        startup=startup,
    )
    package["task_id"] = profile.PACKAGE012_TASK_ID
    package["package_id"] = profile.PACKAGE012_ID
    package["package_path"] = str((ROOT / PACKAGE012_PACKAGE).resolve())
    package["output_directory"] = str((ROOT / PACKAGE012_OUTPUT).resolve())
    package["allowed_delivery_paths"] = sorted(profile.PACKAGE012_ALLOWED_DELIVERY_PATHS)
    package["code_sha256"] = {
        relative: _sha256(ROOT / relative)
        for relative in sorted(
            set(template.get("code_sha256", {})) | profile.PACKAGE012_REQUIRED_CODE_PATHS
        )
    }
    package["expected_head_binding"] = {
        "code_commit_head": code_parent,
        "delivery_commit_parent": code_parent,
        "delivery_commit_paths": sorted(profile.PACKAGE012_ALLOWED_DELIVERY_PATHS),
        "owner_command_expected_head": (
            "The external production nonlaunch record binds this immutable Package012 SHA-256 "
            "and literal delivery HEAD. The wrapper requires the exact code parent, allowlisted "
            "delivery paths, and a clean worktree."
        ),
    }
    package["artifact_paths"] = build_artifact_paths(ROOT, profile.PACKAGE012_ID)["artifact_paths"]
    package["owner_authorization_receipt_path_rule"] = (
        r"LOCALAPPDATA\OV1\R4B1C2-Package012-authorization.json"
    )
    package["cancel_command"] = (
        "In the same PowerShell console running the qualified wrapper, press Ctrl+C once; "
        "the wrapper cancels the child process tree and records an incomplete terminal state. "
        "This Package012 attempt is one-use and cannot be retried."
    )
    package["persistent_one_use_marker_path_rule"] = profile.PACKAGE012_MARKER_PATH_RULE
    package["prelaunch_only_command"] = (
        "pwsh -NoProfile -File tools/market_data/run_r4b1c2_resource_gap.ps1 "
        "-ExpectedHead <literal delivery HEAD> -PackageSha256 <literal Package012 SHA-256> "
        "-PrelaunchOnly"
    )
    package["owner_command_exact"] = (
        "This preparation grants no authorization. A fresh explicit owner authorization must "
        "bind this exact immutable Package012 SHA and delivery HEAD before one measurement "
        "attempt; eligibility evidence alone is not authorization."
    )
    package["one_use_rule"] = (
        "A fresh explicit owner authorization for this exact Package012 and delivery HEAD can "
        "permit one attempt only. Consumption marker creation, output collision, failure, "
        "cancellation, watchdog/resource guard, or uncertain terminal permanently consumes "
        "the one-use boundary; no retry or automatic second attempt is permitted."
    )
    package["package_011_disposition"] = dict(package011_disposition)
    package["package_011_prepared"] = True
    package["package_011_launched"] = False
    package["package_012_prepared"] = True
    package["package_012_launched"] = False
    package["prelaunch_only_child_started"] = False
    package["prelaunch_only_marker_created"] = False
    package["device_mapping_contract_id"] = "ov1.r4b1c2.device-mapping.v1"
    package["device_mapping_contract_version"] = 1
    package["backing_device_policy_version"] = 1
    package["startup_qualification"] = {
        **package["startup_qualification"],
        "package_011_measurement_launched": False,
        "package_012_measurement_launched": False,
    }
    package["failure_condition"] = [
        "Any failed package, source, resource, host, device, event, process, or one-use gate "
        "prevents measurement child creation.",
        "Any missing lifecycle, I/O, source, spool, or report evidence, cap breach, mismatch, "
        "controlled termination, or uncertain terminal is incomplete and permanently consumes "
        "Package012's one-use boundary.",
        "Package009 is consumed and nonreusable; Packages010 and 011 remain immutable and "
        "superseded; Package012 has no retry, automatic second attempt, or R4B2 launch.",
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
    repair_receipt_sha256: str,
    source_metadata: Mapping[str, Any],
    plan: Mapping[str, Any],
    focused_verification: Mapping[str, Any],
    startup: Mapping[str, Any],
    package: Mapping[str, Any],
    package_bytes: bytes,
    package_sha256: str,
) -> dict[str, Any]:
    return {
        "task_id": profile.PACKAGE012_TASK_ID,
        "verdict": "PASS_WITH_BLOCKERS",
        "schema": "ov1.r4b1c2.package012.preparation.v1",
        "starting_head": STARTING_HEAD,
        "starting_repository_state": dict(repository_state),
        "code_parent_head": code_parent,
        "delivery_head": "PENDING_DIRECT_CHILD_DELIVERY_COMMIT",
        "delivery_relationship": "Package012 delivery must be a direct child of code_parent_head.",
        "package009_immutability": historical["package009"],
        "package010_immutability": historical["package010"],
        "package011_disposition": package["package_011_disposition"],
        "successor_repair_receipt": {
            "path": REPAIR_RECEIPT.as_posix(),
            "sha256": repair_receipt_sha256,
            "verdict": "PASS",
            "successor_package_eligibility": "SUCCESSOR_PACKAGE_ELIGIBLE",
        },
        "package_id": profile.PACKAGE012_ID,
        "package_sha256": package_sha256,
        "package_bytes": len(package_bytes),
        "package_path": PACKAGE012_PACKAGE.as_posix(),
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
        "source_build_progress_binding": {
            "policy": (
                "typed monotonic SOURCE_BUILD checkpoints across verification, normalization, "
                "spool/index build, and publication"
            ),
            "stale_timeout_seconds": 15,
            "receipt_path": profile.SUCCESSOR_QUALIFICATION_RECEIPTS["source_build_progress"][
                "path"
            ],
            "receipt_sha256": profile.SUCCESSOR_QUALIFICATION_RECEIPTS["source_build_progress"][
                "sha256"
            ],
        },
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
            "package_profile_validation": "PASS",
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


def prepare() -> dict[str, Any]:
    code_parent, repository_state = _verify_code_parent()
    focused_verification = _verify_focused_verification()
    if (
        _sha256(REPAIR_RECEIPT)
        != "b9e6d70371f3f60363024f147770d2ea1f74cc86ce9557a03ef927220d7bde4e"
    ):
        raise PreparationError("successor repair receipt hash differs")
    repair = _read_json(REPAIR_RECEIPT)
    if repair.get("verdict") != "PASS":
        raise PreparationError("successor repair receipt is not PASS")
    external_root = Path(os.environ["LOCALAPPDATA"]) / "OV1"
    historical = _verify_historical_packages(external_root)
    startup = _verify_startup_qualification()
    template = _read_json(PACKAGE010_PACKAGE)
    if template.get("package_id") != profile.PACKAGE010_ID:
        raise PreparationError("Package010 frozen workload template identity differs")
    source_metadata, plan = package011._source_and_plan(template)
    package = _build_package012(
        code_parent=code_parent,
        template=template,
        source_metadata=source_metadata,
        package009_disposition=historical["package009_disposition"],
        package010_disposition=historical["package010_disposition"],
        package011_disposition=historical["package011_disposition"],
        startup=startup,
    )
    package_bytes = (
        json.dumps(package, sort_keys=True, indent=2, ensure_ascii=False) + "\n"
    ).encode("utf-8")
    package_sha256 = hashlib.sha256(package_bytes).hexdigest()
    if any("package012" in item.name.lower() for item in external_root.iterdir()):
        raise PreparationError("Package012 external evidence appeared during preparation")
    if (ROOT / PACKAGE012_DIR).exists() or (ROOT / PACKAGE012_OUTPUT).exists():
        raise PreparationError("Package012 output appeared before its one preparation")
    package_dir = ROOT / PACKAGE012_DIR
    package_dir.mkdir(parents=True, exist_ok=False)
    (ROOT / PACKAGE012_PACKAGE).write_bytes(package_bytes)
    profile._configure_package_context(profile.PACKAGE012_ID)
    validated_package = profile.validate_package(ROOT / PACKAGE012_PACKAGE, package_sha256)
    if profile.validate_source_metadata(validated_package) != source_metadata:
        raise PreparationError("serialized Package012 source metadata differs")
    receipt = _make_receipt(
        code_parent=code_parent,
        repository_state=repository_state,
        historical=historical,
        repair_receipt_sha256=_sha256(REPAIR_RECEIPT),
        source_metadata=source_metadata,
        plan=plan,
        focused_verification=focused_verification,
        startup=startup,
        package=validated_package,
        package_bytes=package_bytes,
        package_sha256=package_sha256,
    )
    _validate_receipt_schema(receipt)
    (ROOT / PACKAGE012_RECEIPT).write_text(
        json.dumps(receipt, sort_keys=True, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    marker = external_root / f"R4B1C2-Package012-{package_sha256}.consumed.json"
    authorization = external_root / "R4B1C2-Package012-authorization.json"
    if marker.exists() or authorization.exists() or (ROOT / PACKAGE012_OUTPUT).exists():
        raise PreparationError("Package012 preparation crossed an authority/output boundary")
    return {
        "result": "PASS_PACKAGE012_PREPARED",
        "package_id": profile.PACKAGE012_ID,
        "package_sha256": package_sha256,
        "package_path": str(ROOT / PACKAGE012_PACKAGE),
        "preparation_receipt_path": str(ROOT / PACKAGE012_RECEIPT),
        "preparation_receipt_sha256": _sha256(PACKAGE012_RECEIPT),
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
        print(f"PACKAGE012_PREPARATION=FAIL: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
