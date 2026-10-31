"""Prepare exactly one immutable Package011 without authorizing measurement."""

from __future__ import annotations

import argparse
import copy
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from jsonschema import Draft202012Validator  # noqa: E402

from tools.market_data import prepare_r4b1c2_package010 as package010  # noqa: E402
from tools.market_data import profile_r4b1c2_resource_gap009 as profile  # noqa: E402
from tools.market_data.profile_r4a_throughput import SOURCE, SPOOL  # noqa: E402
from tools.market_data.r4_resource_plan import (  # noqa: E402
    PINNED_PLAN_SHA256,
    load_resource_plan,
)
from tools.market_data.r4b1c2_artifact_paths import build_artifact_paths  # noqa: E402
from tools.market_data.r4b1c2_eligibility import (  # noqa: E402
    BACKING_DEVICE_POLICY_ID,
    ELIGIBILITY_POLICY_ID,
    ELIGIBILITY_POLICY_VERSION,
    make_successor_eligibility_contract,
)

STARTING_HEAD = "bffbb174df1f7f86997b30cdf07959d3571d0abc"
PACKAGE009_SHA256 = "4f8f3f477bf74b1d1bd3183b9dc1e56a9c930368e5e3ff48ea52f7c7ec228afa"
PACKAGE010_SHA256 = "0226c3472e50ee092c0e91397ea7ac06f57a13af27ab2837448f77c59052b91a"
PACKAGE010_DELIVERY_HEAD = "c6a108b61cc7c325821dc11819855cae4e2e70a3"
PACKAGE010_PRELAUNCH_SHA256 = "21365317628e520e474eee0591be303f5b18d3744bac64746ad04f6a8a25f7fb"
REPAIR_RECEIPT = Path(
    "evidence/OV1-001/R4B1C2_SUCCESSOR_ELIGIBILITY_SOURCE_BUILD_CLOSURE/"
    "OV1-001_SUCCESSOR_MEASUREMENT_ELIGIBILITY_CONTRACT_REPAIR_EVIDENCE_RECEIPT.json"
)
PACKAGE009_PACKAGE = Path(
    "evidence/OV1-001/R4B1C2_INSTRUMENTED_RESOURCE_GAP_009_PREP/owner-run-package.json"
)
PACKAGE010_PACKAGE = Path(
    "evidence/OV1-001/R4B1C2_INSTRUMENTED_RESOURCE_GAP_010_PREP/owner-run-package.json"
)
PACKAGE010_RECEIPT = PACKAGE010_PACKAGE.with_name(
    "OV1-001_R4B1C2_INSTRUMENTED_RESOURCE_GAP_010_PREPARATION_EVIDENCE_RECEIPT.json"
)
PACKAGE011_DIR = Path("evidence/OV1-001/R4B1C2_INSTRUMENTED_RESOURCE_GAP_011_PREP")
PACKAGE011_PACKAGE = PACKAGE011_DIR / "owner-run-package.json"
PACKAGE011_RECEIPT = PACKAGE011_DIR / (
    "OV1-001_R4B1C2_INSTRUMENTED_RESOURCE_GAP_011_PREPARATION_EVIDENCE_RECEIPT.json"
)
PACKAGE011_OUTPUT = Path("evidence/OV1-001/owner_pilot_runs/R4B1C2-INSTRUMENTED-RESOURCE-GAP-011")
STARTUP_ROOT = Path("evidence/OV1-001/R4B1C2_PACKAGE011_STARTUP_QUALIFICATION")
STARTUP_RECEIPT_NAME = "OV1-001_R4B1C2_PACKAGE011_STARTUP_QUALIFICATION_RECEIPT.json"
BOUNDED_CHECK_IDS = (
    "package011_preparation_and_profile",
    "successor_eligibility_contract_tests",
    "source_build_progress_tests",
    "backing_device_observer_empty_match_tests",
    "whole_host_guard_synthetic_tests",
    "source_byte_accounting_tests",
    "helper_progress_stale_tests",
    "native_lifecycle_tests",
    "package_profile_and_resource_plan",
    "powershell_ast_parse",
    "ruff_check",
    "ruff_format",
    "mypy_changed_scope",
    "python_compile",
    "repository_preflight",
)
P10_EXTERNAL_PRELAUNCH = Path(
    "R4B1C2-Package010-PRELAUNCH-c6a108b61cc7c325821dc11819855cae4e2e70a3.json"
)

PREPARATION_RECEIPT_SCHEMA: dict[str, Any] = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "type": "object",
    "required": [
        "task_id",
        "verdict",
        "schema",
        "starting_head",
        "package009_immutability",
        "package010_immutability",
        "successor_repair_receipt",
        "package_id",
        "package_sha256",
        "package_path",
        "code_parent_head",
        "code_pin_count",
        "code_sha256",
        "source_identity",
        "session_identity",
        "spool_identity",
        "source_selection",
        "policy_versions",
        "source_build_progress_binding",
        "host_resource_guard_binding",
        "backing_device_observer_binding",
        "eligibility_contract_binding",
        "process_member_numeric_limit_required",
        "resource_limits",
        "verification",
        "owner_authorization_present",
        "consumption_marker_present",
        "measurement_output_present",
        "R4B2_READY",
        "LIVE",
    ],
    "properties": {
        "task_id": {"const": profile.PACKAGE011_TASK_ID},
        "verdict": {"enum": ["PASS_WITH_BLOCKERS", "PASS"]},
        "schema": {"const": "ov1.r4b1c2.package011.preparation.v1"},
        "starting_head": {"const": STARTING_HEAD},
        "package_id": {"const": profile.PACKAGE011_ID},
        "package_sha256": {"type": "string", "pattern": "^[0-9a-f]{64}$"},
        "package_path": {"type": "string", "minLength": 1},
        "code_parent_head": {"type": "string", "pattern": "^[0-9a-f]{40}$"},
        "code_pin_count": {"type": "integer", "minimum": 1},
        "code_sha256": {"type": "object", "minProperties": 1},
        "source_identity": {"const": profile.SOURCE_IDENTITY},
        "source_selection": {"type": "object"},
        "policy_versions": {"type": "object"},
        "resource_limits": {"type": "object"},
        "verification": {"type": "object"},
        "owner_authorization_present": {"const": False},
        "consumption_marker_present": {"const": False},
        "measurement_output_present": {"const": False},
        "R4B2_READY": {"const": "NO"},
        "LIVE": {"const": "BLOCKED"},
    },
    "additionalProperties": True,
}


class PreparationError(RuntimeError):
    """Package011 preparation or evidence did not satisfy the frozen contract."""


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
        raise PreparationError(f"Package011 preparation receipt schema failed: {details}")


def _verify_initial_repository_state() -> tuple[str, dict[str, Any]]:
    code_parent = _git("rev-parse", "HEAD")
    if _git("rev-parse", f"{code_parent}^") != STARTING_HEAD:
        raise PreparationError(
            "Package011 code parent is not a direct child of the required start HEAD"
        )
    if _git("branch", "--show-current") != profile.EXPECTED_BRANCH:
        raise PreparationError("Package011 preparation is on the wrong branch")
    if _git("rev-parse", "main") != profile.EXPECTED_MAIN:
        raise PreparationError("main differs from the pinned repository identity")
    if _git("status", "--porcelain=v1", "--untracked-files=all"):
        raise PreparationError("Package011 preparation requires a clean code parent")
    relation = _git(
        "rev-list", "--left-right", "--count", f"origin/{profile.EXPECTED_BRANCH}...HEAD"
    )
    parts = relation.split()
    if len(parts) != 2 or parts[0] != "0":
        raise PreparationError("cached upstream is behind the Package011 code parent")
    if os.environ.get("OV1_MAX_HEAVY_CONCURRENCY", "1") != "1":
        raise PreparationError("OV1_MAX_HEAVY_CONCURRENCY must remain 1")
    from tools.ai_harness.manifest import verify_manifest

    manifest = verify_manifest(ROOT)
    if manifest.get("result") != "PASS":
        raise PreparationError("Package011 code-parent manifest does not verify")
    if (ROOT / PACKAGE011_DIR).exists() or (ROOT / PACKAGE011_OUTPUT).exists():
        raise PreparationError("Package011 preparation or measurement output already exists")
    local_app_data = os.environ.get("LOCALAPPDATA")
    if not local_app_data:
        raise PreparationError("LOCALAPPDATA is required for Package011 absence checks")
    external_root = Path(local_app_data) / "OV1"
    if not external_root.is_dir():
        raise PreparationError("established external OV1 evidence directory is unavailable")
    if any("package011" in item.name.lower() for item in external_root.iterdir()):
        raise PreparationError(
            "Package011 authorization, marker, or prelaunch evidence already exists"
        )
    return code_parent, {
        "head": code_parent,
        "branch": profile.EXPECTED_BRANCH,
        "main": profile.EXPECTED_MAIN,
        "cached_upstream_relation": relation,
        "manifest": manifest,
        "external_root": str(external_root),
        "max_heavy_concurrency": 1,
    }


def _verify_package010_immutability(external_root: Path) -> dict[str, Any]:
    package_sha = _sha256(PACKAGE010_PACKAGE)
    if package_sha != PACKAGE010_SHA256:
        raise PreparationError("Package010 bytes changed")
    package = _read_json(PACKAGE010_PACKAGE)
    receipt = _read_json(PACKAGE010_RECEIPT)
    receipt_sha = _sha256(PACKAGE010_RECEIPT)
    if (
        package.get("package_id") != profile.PACKAGE010_ID
        or package.get("measurement_authorization_eligibility") != "UNRESOLVED"
        or package.get("package_010_launched") is not False
        or package.get("automatic_retry") is not False
        or package.get("automatic_second_attempt") is not False
        or receipt.get("package_id") != profile.PACKAGE010_ID
        or receipt.get("package_sha256") != PACKAGE010_SHA256
        or receipt.get("verdict") != "PASS_WITH_BLOCKERS"
    ):
        raise PreparationError("Package010 preparation identity or blocked state differs")
    external_prelaunch_path = external_root / P10_EXTERNAL_PRELAUNCH
    external_prelaunch_sha = _sha256(external_prelaunch_path)
    if external_prelaunch_sha != PACKAGE010_PRELAUNCH_SHA256:
        raise PreparationError("Package010 external prelaunch record changed")
    external = _read_json(external_prelaunch_path)
    stdout = external.get("wrapper_stdout_json")
    if (
        external.get("package_id") != profile.PACKAGE010_ID
        or external.get("package_sha256") != PACKAGE010_SHA256
        or external.get("delivery_head") != PACKAGE010_DELIVERY_HEAD
        or external.get("wrapper_exit_code") != 0
        or external.get("wrapper_stdout_json_valid") is not True
        or not isinstance(stdout, dict)
        or stdout.get("PRELAUNCH_VALIDATION") != "PASS"
        or stdout.get("CHILD_STARTED") != "NO"
        or stdout.get("MEASUREMENT_AUTHORIZATION_ELIGIBILITY") != "UNRESOLVED"
        or stdout.get("OWNER_AUTHORIZATION_PRESENT") != "NO"
        or stdout.get("CONSUMPTION_MARKER_PRESENT") != "NO"
        or stdout.get("MEASUREMENT_OUTPUT_PRESENT") != "NO"
    ):
        raise PreparationError(
            "Package010 external prelaunch evidence is not a valid nonlaunch PASS"
        )
    authorization = external_root / "R4B1C2-Package010-authorization.json"
    marker = external_root / f"R4B1C2-Package010-{PACKAGE010_SHA256}.consumed.json"
    output = ROOT / "evidence/OV1-001/owner_pilot_runs/R4B1C2-INSTRUMENTED-RESOURCE-GAP-010"
    if authorization.exists() or marker.exists() or output.exists():
        raise PreparationError("Package010 authorization, consumption, or output boundary changed")
    return {
        "result": "PASS_UNCHANGED_UNLAUNCHED_UNCONSUMED_AUTHORIZATION_BLOCKED",
        "package_id": profile.PACKAGE010_ID,
        "package_sha256": package_sha,
        "preparation_receipt_sha256": receipt_sha,
        "external_prelaunch_path": str(external_prelaunch_path),
        "external_prelaunch_sha256": external_prelaunch_sha,
        "delivery_head": PACKAGE010_DELIVERY_HEAD,
        "prelaunch_validation": "PASS",
        "child_started": "NO",
        "authorization_present": False,
        "consumption_marker_present": False,
        "measurement_output_present": False,
        "authorization_eligibility": "UNRESOLVED",
    }


def _verify_startup_qualification() -> dict[str, Any]:
    matches = sorted((ROOT / STARTUP_ROOT).glob(f"PACKAGE011-STARTUP-*/{STARTUP_RECEIPT_NAME}"))
    current_matches: list[tuple[Path, dict[str, Any]]] = []
    current_code_hashes = {
        relative: _sha256(ROOT / relative) for relative in profile.PACKAGE011_REQUIRED_CODE_PATHS
    }
    for candidate in matches:
        candidate_receipt = _read_json(candidate)
        implementation_hashes = candidate_receipt.get("implementation_sha256")
        if not isinstance(implementation_hashes, dict):
            raise PreparationError(f"startup qualification code hash map is malformed: {candidate}")
        if all(
            implementation_hashes.get(path) == digest
            for path, digest in current_code_hashes.items()
        ):
            current_matches.append((candidate, candidate_receipt))
    if len(current_matches) != 1:
        raise PreparationError(
            "exactly one Package011 startup receipt must bind the current executable code hashes"
        )
    receipt_path, receipt = current_matches[0]
    digest = _sha256(receipt_path)
    scenarios = receipt.get("scenarios")
    expected_scenarios = [
        "delayed-progress",
        "immediate-progress",
        "exit-zero-before-progress",
        "exit-nonzero-before-progress",
        "cancel-starting",
        "watchdog-starting",
        "wrapper-exception",
    ]
    observed_scenarios = (
        [row.get("scenario") for row in scenarios if isinstance(row, dict)]
        if isinstance(scenarios, list)
        else []
    )
    implementation = receipt.get("implementation_sha256")
    if (
        receipt.get("verdict") != "PASS"
        or receipt.get("result") != "PASS"
        or receipt.get("starting_head") != STARTING_HEAD
        or receipt.get("branch") != profile.EXPECTED_BRANCH
        or observed_scenarios != expected_scenarios
        or receipt.get("package_011_measurement_launched") is not False
        or receipt.get("package_010_measurement_launched") is not False
        or receipt.get("r4b2_launched") is not False
        or receipt.get("network_activity") is not False
        or receipt.get("preserved_source_traversal") is not False
        or receipt.get("fresh_production_spool") is not False
        or not isinstance(implementation, dict)
    ):
        raise PreparationError("Package011 production-wrapper startup qualification failed")
    for relative in profile.PACKAGE011_REQUIRED_CODE_PATHS:
        expected = implementation.get(relative)
        if not isinstance(expected, str) or _sha256(ROOT / relative) != expected:
            raise PreparationError(f"startup qualification code identity differs: {relative}")
    output_record = receipt.get("package_011_production_output_before_after")
    if (
        not isinstance(output_record, dict)
        or output_record.get("unchanged") is not True
        or output_record.get("directory_preexisted") is not False
        or output_record.get("before") != []
        or output_record.get("after") != []
    ):
        raise PreparationError(
            "Package011 output absence was not preserved by startup qualification"
        )
    return {
        "path": receipt_path.relative_to(ROOT).as_posix(),
        "sha256": digest,
        "result": "PASS",
        "scenarios": expected_scenarios,
        "implementation_sha256": implementation,
    }


def _source_and_plan(template: Mapping[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    metadata = profile.validate_source_metadata(template)
    if (
        metadata.get("selected_file_count") != 51
        or metadata.get("selected_bytes") != 2_489_906_215
        or metadata.get("duplicate_selected_paths") != 0
        or metadata.get("capture_manifest_occurrences") != 1
        or metadata.get("payload_bytes_read") != 0
    ):
        raise PreparationError("metadata-only source accounting differs from the frozen identity")
    capture_path = SOURCE / "capture-manifest.json"
    session_path = SOURCE / "session-manifest.json"
    spool_path = SPOOL / "spool-manifest.json"
    for path, expected in (
        (capture_path, profile.CAPTURE_MANIFEST_FILE_SHA256),
        (session_path, profile.SESSION_MANIFEST_FILE_SHA256),
        (spool_path, profile.SPOOL_SHA256),
    ):
        if _sha256(path) != expected:
            raise PreparationError(f"pinned metadata identity changed: {path.name}")
    capture = _read_json(capture_path)
    session = _read_json(session_path)
    spool = _read_json(spool_path)
    if (
        capture.get("capture_session_id") != profile.SOURCE_ID
        or capture.get("sealed") is not True
        or capture.get("manifest_sha256") != profile.CAPTURE_MANIFEST_SHA256
        or session.get("capture_session_id") != profile.SOURCE_ID
        or session.get("manifest_sha256") != profile.SESSION_MANIFEST_SHA256
        or spool.get("source_identity") != profile.SOURCE_IDENTITY
        or spool.get("raw_record_count") != 671_670
        or spool.get("normalized_record_count") != 751_085
    ):
        raise PreparationError("source/session/existing-spool identity differs")
    plan = load_resource_plan(profile.PLAN, expected_sha256=PINNED_PLAN_SHA256)
    if plan.executable or plan.t_limit_seconds is not None:
        raise PreparationError("resource plan must remain non-executable with T_limit=null")
    return metadata, {
        "path": "evidence/OV1-001/R4B1C_RESOURCE_CONTRACT/r4b2-resource-plan-v1.json",
        "file_sha256": profile.PLAN_FILE_SHA256,
        "plan_sha256": PINNED_PLAN_SHA256,
        "executable": False,
        "T_limit_seconds": None,
    }


def _host_guard_binding(template: Mapping[str, Any], startup: Mapping[str, Any]) -> dict[str, Any]:
    existing = template.get("qualified_host_guard")
    if not isinstance(existing, dict):
        raise PreparationError("Package010 qualified host-guard binding is unavailable")
    guard = copy.deepcopy(existing)
    guard["production_wrapper_qualification"] = {
        "receipt_path": startup["path"],
        "receipt_sha256": startup["sha256"],
        "wrapper_sha256": startup["implementation_sha256"][
            "tools/market_data/run_r4b1c2_resource_gap.ps1"
        ],
    }
    return guard


def _build_package(
    *,
    code_parent: str,
    template: Mapping[str, Any],
    source_metadata: Mapping[str, Any],
    package009_disposition: Mapping[str, Any],
    package010_disposition: Mapping[str, Any],
    startup: Mapping[str, Any],
) -> dict[str, Any]:
    prior_paths = set(template.get("code_sha256", {}))
    prior_paths.update(profile.PACKAGE010_REQUIRED_CODE_PATHS)
    prior_paths.update(profile.PACKAGE011_REQUIRED_CODE_PATHS)
    code_sha256 = {relative: _sha256(ROOT / relative) for relative in sorted(prior_paths)}
    host_guard = _host_guard_binding(template, startup)
    startup_info = {
        "receipt_path": startup["path"],
        "receipt_sha256": startup["sha256"],
        "result": "PASS",
        "scenarios": list(startup["scenarios"]),
    }
    package = package010.build_package_record(
        template,
        code_commit=code_parent,
        code_sha256=code_sha256,
        source_metadata=source_metadata,
        package009_disposition=package009_disposition,
        host_guard=host_guard,
        startup_qualification=startup_info,
    )
    package["task_id"] = profile.PACKAGE011_TASK_ID
    package["package_id"] = profile.PACKAGE011_ID
    package["package_path"] = str((ROOT / PACKAGE011_PACKAGE).resolve())
    package["output_directory"] = str((ROOT / PACKAGE011_OUTPUT).resolve())
    package["allowed_delivery_paths"] = sorted(profile.PACKAGE011_ALLOWED_DELIVERY_PATHS)
    package["expected_head_binding"] = {
        "code_commit_head": code_parent,
        "delivery_commit_parent": code_parent,
        "delivery_commit_paths": sorted(profile.PACKAGE011_ALLOWED_DELIVERY_PATHS),
        "owner_command_expected_head": (
            "The final external production nonlaunch prelaunch binds the literal delivery HEAD, "
            "Package011 SHA-256, and fixed package path. The wrapper requires the code parent, "
            "exact allowlisted delivery paths, and a clean worktree."
        ),
    }
    package["artifact_paths"] = build_artifact_paths(ROOT, profile.PACKAGE011_ID)["artifact_paths"]
    package["owner_authorization_receipt_path_rule"] = (
        r"LOCALAPPDATA\OV1\R4B1C2-Package011-authorization.json"
    )
    package["persistent_one_use_marker_path_rule"] = profile.PACKAGE011_MARKER_PATH_RULE
    package["prelaunch_only_command"] = (
        "pwsh -NoProfile -File tools/market_data/run_r4b1c2_resource_gap.ps1 "
        "-ExpectedHead <literal delivery HEAD> "
        "-PackageSha256 <literal Package011 SHA-256> -PrelaunchOnly"
    )
    package["owner_command_exact"] = (
        "This preparation does not grant authorization. A separate fresh explicit owner "
        "authorization must bind this immutable Package011 SHA and exact delivery HEAD before "
        "one local measurement attempt; any consumption boundary permanently prohibits retry."
    )
    package["command_delivery"] = (
        "Run the package-defined PrelaunchOnly command once after the immutable delivery commit; "
        "persist its external record outside Git and do not commit afterward."
    )
    package["one_use_rule"] = (
        "Only a fresh explicit owner authorization for this exact Package011 and delivery HEAD "
        "can permit one measurement attempt. CreateNew consumption markers, output collisions, "
        "failures, cancellation, watchdog/resource guards, and uncertain terminals consume the "
        "one-use boundary permanently; no automatic retry or second attempt is permitted."
    )
    package["automatic_retry"] = False
    package["automatic_second_attempt"] = False
    package["package_009_launched"] = True
    package["package_010_launched"] = False
    package["package_010_prepared"] = True
    package["package_011_prepared"] = True
    package["package_011_launched"] = False
    package["owner_resource_gap_measurement_authorization_present"] = False
    package["prelaunch_only_child_started"] = False
    package["prelaunch_only_marker_created"] = False
    package.pop("measurement_authorization_eligibility", None)
    package.pop("measurement_authorization_eligibility_reason", None)
    package.pop("authorization_eligibility", None)
    package["process_member_limit_status"] = "PROCESS_MEMBER_NUMERIC_LIMIT_REQUIRED=NO"
    package["process_member_limit_policy_classification"] = (
        "NO_NUMERIC_LIMIT_REQUIRED_JOB_CONTAINMENT_AND_COMPLETE_ACCOUNTING_REQUIRED"
    )
    package["minimum_commit_headroom_bytes"] = 1_140_850_688
    package["successor_eligibility_contract"] = make_successor_eligibility_contract(
        profile.SUCCESSOR_QUALIFICATION_RECEIPTS
    )
    package["successor_eligibility_policy_id"] = ELIGIBILITY_POLICY_ID
    package["successor_eligibility_policy_version"] = ELIGIBILITY_POLICY_VERSION
    package["backing_device_policy_id"] = BACKING_DEVICE_POLICY_ID
    package["startup_qualification"] = {
        **startup_info,
        "package_009_measurement_launched": False,
        "package_010_measurement_launched": False,
        "package_011_measurement_launched": False,
        "r4b2_launched": False,
        "r4b2_ready": False,
        "network_activity": False,
        "preserved_source_traversal": False,
        "fresh_production_spool": False,
    }
    package["startup_qualification_receipt_sha256"] = startup["sha256"]
    package["package_010_disposition"] = dict(package010_disposition)
    package["package_010_disposition"]["package_id"] = profile.PACKAGE010_ID
    package["package_010_disposition"]["package_sha256"] = PACKAGE010_SHA256
    package["package_010_disposition"]["launched"] = False
    package["package_010_disposition"]["consumed"] = False
    package["package_010_disposition"]["authorization_blocked"] = True
    package["package_010_disposition"]["retry_permitted"] = False
    package["source_selected_file_count"] = 51
    package["source_bytes"] = 2_489_906_215
    package["source_selected_duplicate_path_count"] = 0
    package["source_selected_file_names_sha256"] = profile.SOURCE_SELECTED_NAMES_SHA256
    package["source_selected_file_contract"] = profile.SOURCE_SELECTION_CONTRACT
    package["source_capture_manifest_occurrences"] = 1
    package["required_io_classes"] = list(profile.IO_CLASSES)
    package["failure_condition"] = [
        "Any failed package, source, resource, host, device, event, process, or one-use gate "
        "prevents measurement child creation.",
        "Any missing lifecycle/I/O/source/spool/report evidence, cap breach, mismatch, "
        "controlled termination, or uncertain terminal is incomplete and permanently consumes "
        "Package011's one-use boundary.",
        "Package009 and Package010 remain immutable; Package011 has no retry, no second attempt, "
        "and no automatic R4B2 launch.",
    ]
    return package


def _verify_package011_absence(external_root: Path, package_sha256: str | None = None) -> None:
    if (ROOT / PACKAGE011_DIR).exists() or (ROOT / PACKAGE011_OUTPUT).exists():
        raise PreparationError("Package011 preparation/output path already exists")
    names = [item.name.lower() for item in external_root.iterdir()]
    if any("package011" in name for name in names):
        raise PreparationError("Package011 external authorization/marker/prelaunch evidence exists")
    if package_sha256 is not None:
        marker = external_root / f"R4B1C2-Package011-{package_sha256}.consumed.json"
        if marker.exists():
            raise PreparationError("Package011 consumption marker already exists")


def _make_receipt(
    *,
    code_parent: str,
    repository_state: Mapping[str, Any],
    package009_disposition: Mapping[str, Any],
    package010_disposition: Mapping[str, Any],
    source_metadata: Mapping[str, Any],
    plan: Mapping[str, Any],
    startup: Mapping[str, Any],
    package: Mapping[str, Any],
    package_bytes: bytes,
    package_sha256: str,
) -> dict[str, Any]:
    return {
        "task_id": profile.PACKAGE011_TASK_ID,
        "verdict": "PASS_WITH_BLOCKERS",
        "schema": "ov1.r4b1c2.package011.preparation.v1",
        "objective": (
            "Prepare immutable Package011 and complete one production nonlaunch prelaunch."
        ),
        "why_it_matters": (
            "Bind repaired executable code and current eligibility policy while retaining "
            "one-use and no-trading boundaries."
        ),
        "starting_head": STARTING_HEAD,
        "starting_repository_state": dict(repository_state),
        "package009_immutability": dict(package009_disposition),
        "package010_immutability": dict(package010_disposition),
        "successor_repair_receipt": {
            "path": REPAIR_RECEIPT.as_posix(),
            "sha256": _sha256(REPAIR_RECEIPT),
            "verdict": "PASS",
            "successor_package_eligibility": "SUCCESSOR_PACKAGE_ELIGIBLE",
        },
        "package_id": profile.PACKAGE011_ID,
        "package_sha256": package_sha256,
        "package_bytes": len(package_bytes),
        "package_path": PACKAGE011_PACKAGE.as_posix(),
        "code_parent_head": code_parent,
        "delivery_head": "PENDING_DIRECT_CHILD_DELIVERY_COMMIT",
        "delivery_relationship": (
            "Package011 delivery commit must be a direct child of code_parent_head."
        ),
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
                "policy_id": ELIGIBILITY_POLICY_ID,
                "version": ELIGIBILITY_POLICY_VERSION,
            },
            "backing_device": {"policy_id": BACKING_DEVICE_POLICY_ID, "version": 1},
        },
        "source_build_progress_binding": {
            "policy": (
                "typed monotonic SOURCE_BUILD checkpoints across verification, normalization, "
                "spool/index build and publication"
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
            "policy_id": ELIGIBILITY_POLICY_ID,
            "version": ELIGIBILITY_POLICY_VERSION,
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
            "production_prelaunch": "PENDING_FINAL_DELIVERY_COMMIT",
            "bounded_verification": "PENDING_PACKAGE011_VERIFICATION_COMPLETION",
        },
        "startup_qualification_path": startup["path"],
        "startup_qualification_sha256": startup["sha256"],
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
    code_parent, repository_state = _verify_initial_repository_state()
    if (
        _sha256(REPAIR_RECEIPT)
        != "b9e6d70371f3f60363024f147770d2ea1f74cc86ce9557a03ef927220d7bde4e"
    ):
        raise PreparationError("successor eligibility/source-build repair receipt hash differs")
    repair = _read_json(REPAIR_RECEIPT)
    if repair.get("verdict") != "PASS":
        raise PreparationError("successor eligibility/source-build repair receipt is not PASS")
    if _sha256(PACKAGE009_PACKAGE) != PACKAGE009_SHA256:
        raise PreparationError("Package009 package bytes differ")
    package009_disposition = package010._verify_package009_immutability()
    external_root = Path(os.environ["LOCALAPPDATA"]) / "OV1"
    package010_disposition = _verify_package010_immutability(external_root)
    _verify_package011_absence(external_root)
    startup = _verify_startup_qualification()
    package009_template = _read_json(PACKAGE009_PACKAGE)
    if package009_template.get("package_id") != profile.PACKAGE009_ID:
        raise PreparationError("Package009 canonical workload template identity differs")
    package010_template = _read_json(PACKAGE010_PACKAGE)
    if package010_template.get("package_id") != profile.PACKAGE010_ID:
        raise PreparationError("Package010 immutable package identity differs")
    source_metadata, plan = _source_and_plan(package010_template)
    package = _build_package(
        code_parent=code_parent,
        template=package010_template,
        source_metadata=source_metadata,
        package009_disposition=package009_disposition,
        package010_disposition=package010_disposition,
        startup=startup,
    )
    package_bytes = (
        json.dumps(package, sort_keys=True, indent=2, ensure_ascii=False) + "\n"
    ).encode("utf-8")
    package_sha256 = hashlib.sha256(package_bytes).hexdigest()
    _verify_package011_absence(external_root, package_sha256)
    profile._configure_package_context(profile.PACKAGE011_ID)
    (ROOT / PACKAGE011_DIR).mkdir(parents=True, exist_ok=False)
    (ROOT / PACKAGE011_PACKAGE).write_bytes(package_bytes)
    package = profile.validate_package(ROOT / PACKAGE011_PACKAGE, package_sha256)
    metadata_check = profile.validate_source_metadata(package)
    if metadata_check != source_metadata:
        raise PreparationError("serialized Package011 source metadata differs")
    receipt = _make_receipt(
        code_parent=code_parent,
        repository_state=repository_state,
        package009_disposition=package009_disposition,
        package010_disposition=package010_disposition,
        source_metadata=source_metadata,
        plan=plan,
        startup=startup,
        package=package,
        package_bytes=package_bytes,
        package_sha256=package_sha256,
    )
    _validate_receipt_schema(receipt)
    (ROOT / PACKAGE011_RECEIPT).write_text(
        json.dumps(receipt, sort_keys=True, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    return {
        "result": "PASS_PACKAGE011_PREPARED",
        "package_id": profile.PACKAGE011_ID,
        "package_sha256": package_sha256,
        "package_path": str(ROOT / PACKAGE011_PACKAGE),
        "preparation_receipt_path": str(ROOT / PACKAGE011_RECEIPT),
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


def run_bounded_verification() -> dict[str, Any]:
    package_path = ROOT / PACKAGE011_PACKAGE
    package_bytes = package_path.read_bytes()
    package_sha256 = hashlib.sha256(package_bytes).hexdigest()
    profile._configure_package_context(profile.PACKAGE011_ID)
    profile.validate_package(package_path, package_sha256)
    if os.environ.get("OV1_MAX_HEAVY_CONCURRENCY", "1") != "1":
        raise PreparationError("OV1_MAX_HEAVY_CONCURRENCY must remain 1 during verification")
    local_app_data = os.environ.get("LOCALAPPDATA")
    if not local_app_data:
        raise PreparationError("LOCALAPPDATA is required for Package011 boundary verification")
    external_root = Path(local_app_data) / "OV1"
    if any("package011" in item.name.lower() for item in external_root.iterdir()):
        raise PreparationError("Package011 authorization, marker, or prelaunch evidence exists")
    if (ROOT / PACKAGE011_OUTPUT).exists():
        raise PreparationError("Package011 measurement output appeared during preparation")

    python = sys.executable
    pwsh = shutil.which("pwsh")
    if not pwsh:
        raise PreparationError(
            "PowerShell 7 (pwsh) is required for bounded Package011 verification"
        )
    changed_python = [
        "tools/market_data/r4b1c2_eligibility.py",
        "tools/market_data/profile_r4b1c2_resource_gap009.py",
        "tools/market_data/prepare_r4b1c2_package011.py",
        "tests/test_r4b1c2_package011.py",
        "tests/fixtures/r4b1c2_delayed_progress_child.py",
    ]
    ps_ast_paths = [
        "tools/market_data/run_r4b1c2_resource_gap.ps1",
        "tools/market_data/r4b1c2_resource_gap_helpers.ps1",
        "tests/test_r4b1c2_package011_startup.ps1",
        "tests/test_r4b1c2_backing_device_observer.ps1",
        "tests/test_r4b1c2_host_resource_guard.ps1",
        "tests/test_r4b1c2_resource_gap_native.ps1",
    ]
    ps_ast_source = (
        "$paths=@(" + ",".join(f"'{path}'" for path in ps_ast_paths) + "); "
        "foreach($path in $paths){$tokens=$null;$errors=$null;"
        "[void][System.Management.Automation.Language.Parser]::ParseFile("
        "(Resolve-Path -LiteralPath $path).Path,[ref]$tokens,[ref]$errors);"
        "if($errors.Count -gt 0){$errors|ForEach-Object{Write-Error "
        "($path+': '+$_.Message)};exit 1}};"
        "'POWERSHELL_AST_PASS'"
    )
    mypy_environment = os.environ.copy()
    mypy_environment["MYPYPATH"] = str(ROOT / "src")
    commands: list[tuple[str, list[str], dict[str, str] | None]] = [
        (
            "package011_preparation_and_profile",
            [python, "-m", "pytest", "-o", "addopts=", "-q", "tests/test_r4b1c2_package011.py"],
            None,
        ),
        (
            "successor_eligibility_contract_tests",
            [
                python,
                "-m",
                "pytest",
                "-o",
                "addopts=",
                "-q",
                "tests/test_r4b1c2_eligibility_contract.py",
            ],
            None,
        ),
        (
            "source_build_progress_tests",
            [
                python,
                "-m",
                "pytest",
                "-o",
                "addopts=",
                "-q",
                "tests/test_r4b1c2_source_build_progress.py",
            ],
            None,
        ),
        (
            "backing_device_observer_empty_match_tests",
            [
                pwsh,
                "-NoProfile",
                "-NonInteractive",
                "-File",
                "tests/test_r4b1c2_backing_device_observer.ps1",
            ],
            None,
        ),
        (
            "whole_host_guard_synthetic_tests",
            [
                pwsh,
                "-NoProfile",
                "-NonInteractive",
                "-File",
                "tests/test_r4b1c2_host_resource_guard.ps1",
            ],
            None,
        ),
        (
            "source_byte_accounting_tests",
            [
                python,
                "-m",
                "pytest",
                "-o",
                "addopts=",
                "-q",
                "tests/test_r4b1c2_source_byte_accounting.py",
            ],
            None,
        ),
        (
            "helper_progress_stale_tests",
            [
                pwsh,
                "-NoProfile",
                "-NonInteractive",
                "-File",
                "tests/test_r4b1c2_resource_gap_helpers.ps1",
            ],
            None,
        ),
        (
            "native_lifecycle_tests",
            [
                pwsh,
                "-NoProfile",
                "-NonInteractive",
                "-File",
                "tests/test_r4b1c2_resource_gap_native.ps1",
            ],
            None,
        ),
        (
            "package_profile_and_resource_plan",
            [
                python,
                "-m",
                "pytest",
                "-o",
                "addopts=",
                "-q",
                "tests/test_r4b1c2_package009.py",
                "tests/test_r4b1c2_package010.py",
                "tests/test_r4_resource_plan.py",
            ],
            None,
        ),
        (
            "powershell_ast_parse",
            [pwsh, "-NoProfile", "-NonInteractive", "-Command", ps_ast_source],
            None,
        ),
        ("ruff_check", [python, "-m", "ruff", "check", *changed_python], None),
        ("ruff_format", [python, "-m", "ruff", "format", "--check", *changed_python], None),
        (
            "mypy_changed_scope",
            [
                python,
                "-m",
                "mypy",
                "--strict",
                "--follow-imports=silent",
                "--explicit-package-bases",
                "--disable-error-code",
                "valid-type",
                "--disable-error-code",
                "import-untyped",
                "tools/market_data/profile_r4b1c2_resource_gap009.py",
                "tools/market_data/prepare_r4b1c2_package011.py",
                "tests/test_r4b1c2_package011.py",
            ],
            mypy_environment,
        ),
        ("python_compile", [python, "-m", "compileall", "-q", *changed_python], None),
        ("repository_preflight", [python, "tools/ai_harness/preflight.py"], None),
    ]
    checks: dict[str, dict[str, Any]] = {}
    for check_id, command, environment in commands:
        started = time.monotonic()
        result = subprocess.run(
            command,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            cwd=ROOT,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=environment,
            timeout=180,
            check=False,
        )
        stdout = result.stdout or ""
        stderr = result.stderr or ""
        check = {
            "result": "PASS" if result.returncode == 0 else "FAIL",
            "command": command,
            "return_code": result.returncode,
            "duration_seconds": round(time.monotonic() - started, 3),
            "stdout_sha256": hashlib.sha256(stdout.encode("utf-8")).hexdigest(),
            "stderr_sha256": hashlib.sha256(stderr.encode("utf-8")).hexdigest(),
            "stdout_tail": stdout[-2_000:],
            "stderr_tail": stderr[-2_000:],
        }
        checks[check_id] = check
        if result.returncode != 0:
            raise PreparationError(
                f"bounded verification failed at {check_id}: exit={result.returncode}; "
                f"stdout={check['stdout_tail']!r}; stderr={check['stderr_tail']!r}"
            )

    startup = _verify_startup_qualification()
    if set(checks) != set(BOUNDED_CHECK_IDS):
        raise PreparationError("bounded verification command inventory is incomplete")
    receipt = _read_json(PACKAGE011_RECEIPT)
    if receipt.get("package_sha256") != package_sha256:
        raise PreparationError("preparation receipt and Package011 SHA differ")
    receipt["verification"]["bounded_verification"] = checks
    receipt["verification"]["bounded_verification_record"] = {
        "schema": "ov1.r4b1c2.package011.bounded-verification.v1",
        "result": "PASS",
        "checks": list(BOUNDED_CHECK_IDS),
        "production_wrapper_startup_qualification": startup,
        "heavy_workload_run": False,
    }
    _validate_receipt_schema(receipt)
    (ROOT / PACKAGE011_RECEIPT).write_text(
        json.dumps(receipt, sort_keys=True, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    return {
        "result": "PASS_PACKAGE011_BOUNDED_VERIFICATION",
        "package_sha256": package_sha256,
        "checks": {key: value["result"] for key, value in checks.items()},
        "startup_qualification_receipt": startup,
        "heavy_workload_run": False,
        "receipt_path": str(ROOT / PACKAGE011_RECEIPT),
        "receipt_sha256": _sha256(PACKAGE011_RECEIPT),
    }


def finalize_verification() -> dict[str, Any]:
    package_bytes = (ROOT / PACKAGE011_PACKAGE).read_bytes()
    package_sha256 = hashlib.sha256(package_bytes).hexdigest()
    profile._configure_package_context(profile.PACKAGE011_ID)
    profile.validate_package(ROOT / PACKAGE011_PACKAGE, package_sha256)
    receipt = _read_json(PACKAGE011_RECEIPT)
    if receipt.get("package_sha256") != package_sha256:
        raise PreparationError("preparation receipt and Package011 SHA differ")
    bounded = receipt.get("verification", {}).get("bounded_verification")
    record = receipt.get("verification", {}).get("bounded_verification_record")
    if (
        not isinstance(bounded, dict)
        or set(bounded) != set(BOUNDED_CHECK_IDS)
        or any(
            not isinstance(item, dict)
            or item.get("result") != "PASS"
            or item.get("return_code") != 0
            for item in bounded.values()
        )
        or not isinstance(record, dict)
        or record.get("schema") != "ov1.r4b1c2.package011.bounded-verification.v1"
        or record.get("result") != "PASS"
        or record.get("checks") != list(BOUNDED_CHECK_IDS)
        or record.get("heavy_workload_run") is not False
    ):
        raise PreparationError(
            "Package011 bounded verification lacks complete command-backed PASS results"
        )
    startup = _verify_startup_qualification()
    if record.get("production_wrapper_startup_qualification") != startup:
        raise PreparationError(
            "Package011 startup qualification receipt changed after bounded verification"
        )
    receipt["verification"]["code_parent_manifest"] = "PASS"
    receipt["verification"]["final_delivery_manifest"] = "PENDING_FINAL_DELIVERY_COMMIT"
    receipt["verification"]["final_staged_diff_check"] = "PENDING_FINAL_DELIVERY_COMMIT"
    receipt["verification"]["production_prelaunch"] = "PENDING_FINAL_DELIVERY_COMMIT"
    _validate_receipt_schema(receipt)
    (ROOT / PACKAGE011_RECEIPT).write_text(
        json.dumps(receipt, sort_keys=True, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    return {
        "result": "PASS_PACKAGE011_VERIFICATION_RECEIPT_FINALIZED",
        "package_sha256": package_sha256,
        "receipt_path": str(ROOT / PACKAGE011_RECEIPT),
        "receipt_sha256": _sha256(PACKAGE011_RECEIPT),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_mutually_exclusive_group()
    actions.add_argument("--run-bounded-verification", action="store_true")
    actions.add_argument("--finalize-verification", action="store_true")
    args = parser.parse_args()
    try:
        if args.run_bounded_verification:
            result = run_bounded_verification()
        elif args.finalize_verification:
            result = finalize_verification()
        else:
            result = prepare()
        print(json.dumps(result, sort_keys=True))
    except (OSError, PreparationError, ValueError, KeyError, TypeError) as exc:
        print(f"PACKAGE011_PREPARATION=FAIL: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
