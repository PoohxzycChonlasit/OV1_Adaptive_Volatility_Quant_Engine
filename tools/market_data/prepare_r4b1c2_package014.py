"""Prepare one immutable Package014 without creating measurement authority."""

from __future__ import annotations

import copy
import hashlib
import json
import os
import subprocess
import sys
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools.market_data import prepare_r4b1c2_package011 as package011  # noqa: E402
from tools.market_data import profile_r4b1c2_resource_gap009 as profile  # noqa: E402
from tools.market_data.r4b1c2_artifact_paths import (  # noqa: E402
    ARTIFACT_PATH_CONTRACT_ID,
    build_artifact_paths,
)

STARTING_HEAD = profile.PACKAGE014_STARTING_HEAD
PACKAGE013_TEMPLATE = profile.PACKAGE013_PACKAGE_RELATIVE
PACKAGE014_DIR = profile.PACKAGE014_PACKAGE_RELATIVE.parent
PACKAGE014_PACKAGE = profile.PACKAGE014_PACKAGE_RELATIVE
PACKAGE014_RECEIPT = PACKAGE014_DIR / (
    "OV1-001_R4B1C2_INSTRUMENTED_RESOURCE_GAP_014_PREPARATION_EVIDENCE_RECEIPT.json"
)
QUALIFICATION_RECEIPT = profile.PACKAGE014_QUALIFICATION_RECEIPT


class PreparationError(RuntimeError):
    """Package014 preparation failed a fixed identity or safety gate."""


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
        raise PreparationError(f"required preparation input is missing or linked: {path}")
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _read_json(path: Path) -> Any:
    if not path.is_absolute():
        path = ROOT / path
    if path.is_symlink() or not path.is_file():
        raise PreparationError(f"required JSON input is missing or linked: {path}")
    return json.loads(path.read_text(encoding="utf-8"))


def _external_root() -> Path:
    local_app_data = os.environ.get("LOCALAPPDATA")
    if not local_app_data:
        raise PreparationError("LOCALAPPDATA is required for authority/marker checks")
    root = Path(local_app_data) / "OV1"
    if root.is_symlink() or not root.is_dir():
        raise PreparationError("established LOCALAPPDATA\\OV1 evidence directory is unavailable")
    return root.resolve()


def _verify_repository_state() -> tuple[str, dict[str, Any]]:
    head = _git("rev-parse", "HEAD")
    if _git("rev-parse", f"{head}^") != STARTING_HEAD:
        raise PreparationError(
            "Package014 implementation commit is not a direct child of its verified start"
        )
    if _git("branch", "--show-current") != profile.EXPECTED_BRANCH:
        raise PreparationError("Package014 preparation is on the wrong branch")
    main = _git("rev-parse", "main")
    if main != profile.EXPECTED_MAIN:
        raise PreparationError("main differs from the pinned repository identity")
    if _git("status", "--porcelain=v1", "--untracked-files=all"):
        raise PreparationError("Package014 preparation requires a clean implementation commit")
    if os.environ.get("OV1_MAX_HEAVY_CONCURRENCY", "1") != "1":
        raise PreparationError("OV1_MAX_HEAVY_CONCURRENCY must remain 1")
    from tools.ai_harness.manifest import verify_manifest

    manifest = verify_manifest(ROOT)
    if manifest.get("result") != "PASS":
        raise PreparationError("implementation-commit integrity manifest does not verify")
    return head, {
        "head": head,
        "branch": profile.EXPECTED_BRANCH,
        "main": main,
        "worktree_clean": True,
        "index_clean": True,
        "manifest_result": manifest.get("result"),
        "manifest_entry_count": manifest.get("entry_count"),
        "max_heavy_concurrency": 1,
    }


def _verify_package013_disposition(external_root: Path) -> dict[str, Any]:
    receipt_path = ROOT / profile.PACKAGE013_TERMINAL_RECEIPT
    receipt_sha256 = _sha256(receipt_path)
    if receipt_sha256 != profile.PACKAGE013_TERMINAL_RECEIPT_SHA256:
        raise PreparationError("immutable Package013 terminal receipt hash differs")
    receipt = _read_json(receipt_path)
    authorization_path = external_root / "R4B1C2-Package013-authorization.json"
    marker_path = external_root / (f"R4B1C2-Package013-{profile.PACKAGE013_SHA256}.consumed.json")
    if (
        _sha256(authorization_path) != profile.PACKAGE013_AUTHORIZATION_SHA256
        or _sha256(marker_path) != profile.PACKAGE013_CONSUMPTION_MARKER_SHA256
    ):
        raise PreparationError(
            "Package013 owner authorization or consumed marker differs from its terminal receipt"
        )
    marker = _read_json(marker_path)
    attempt = receipt.get("attempt")
    authorization = receipt.get("authorization")
    recorded_marker_path = (
        authorization.get("consumption_marker_path") if isinstance(authorization, dict) else None
    )
    try:
        marker_path_matches = isinstance(recorded_marker_path, str) and Path(
            recorded_marker_path
        ).resolve(strict=True) == marker_path.resolve(strict=True)
    except OSError as exc:
        raise PreparationError(
            "Package013 receipt or consumed-marker path cannot be resolved"
        ) from exc
    if (
        not isinstance(attempt, dict)
        or not isinstance(authorization, dict)
        or receipt.get("verdict") != "INCOMPLETE"
        or receipt.get("delivery", {}).get("package_sha256") != profile.PACKAGE013_SHA256
        or receipt.get("delivery", {}).get("head") != profile.PACKAGE013_DELIVERY_HEAD
        or attempt.get("attempt_id") != profile.PACKAGE013_ATTEMPT_ID
        or attempt.get("child_started") is not True
        or attempt.get("authorization_consumed") is not True
        or attempt.get("measurement_complete") is not False
        or attempt.get("terminal_reason") != "COMPETING_HEAVY_PROCESS_APPEARED"
        or authorization.get("consumed") is not True
        or authorization.get("attempt_count") != 1
        or authorization.get("no_retry") is not True
        or authorization.get("consumption_marker_sha256")
        != profile.PACKAGE013_CONSUMPTION_MARKER_SHA256
        or authorization.get("artifact_sha256") != profile.PACKAGE013_AUTHORIZATION_SHA256
        or not marker_path_matches
        or receipt.get("process_accounting", {}).get("closed") is not True
        or receipt.get("io_accounting", {}).get("closed") is not False
        or receipt.get("timing", {}).get("timing_bound_closed") is not False
        or marker.get("package_id") != profile.PACKAGE013_ID
        or marker.get("package_sha256") != profile.PACKAGE013_SHA256
        or marker.get("attempt_id") != profile.PACKAGE013_ATTEMPT_ID
        or marker.get("attempt_consumed") is not True
        or marker.get("child_creation_authorized") is not True
    ):
        raise PreparationError(
            "durable Package013 receipt/marker do not prove its consumed incomplete attempt"
        )
    output_path = ROOT / profile.PACKAGE013_OUTPUT_RELATIVE
    if output_path.is_symlink() or not output_path.is_dir():
        raise PreparationError("Package013 partial measurement output is not present as recorded")
    return dict(profile.PACKAGE013_TERMINAL_DISPOSITION)


def _verify_low_resource_qualification(expected_launch_head: str) -> tuple[dict[str, Any], str]:
    receipt_path = ROOT / QUALIFICATION_RECEIPT
    digest = _sha256(receipt_path)
    receipt = _read_json(receipt_path)
    if (
        not isinstance(receipt, dict)
        or receipt.get("schema") != "ov1.r4b1c2.package014.low-resource-qualification.v2"
        or receipt.get("verdict") != "PASS"
        or receipt.get("starting_head") != STARTING_HEAD
        or receipt.get("launch_head") != expected_launch_head
        or receipt.get("measurement_launched") is not False
        or receipt.get("network_accessed") is not False
        or receipt.get("preserved_source_read") is not False
        or receipt.get("full_measurement_workload") is not False
        or receipt.get("package013_retry") is not False
        or receipt.get("package014_measurement") is not False
        or receipt.get("owner_authorization_created") is not False
        or receipt.get("package014_measurement_consumption_marker_created") is not False
        or receipt.get("source_verify_spool_build_single_pass")
        != profile.SOURCE_VERIFY_SPOOL_BUILD_SINGLE_PASS
        or receipt.get("R4B2_READY") != "NO"
        or receipt.get("LIVE") != "BLOCKED"
    ):
        raise PreparationError("Package014 low-resource qualification receipt is absent or invalid")
    implementation_hashes = receipt.get("implementation_file_sha256")
    if not isinstance(implementation_hashes, dict) or set(implementation_hashes) != set(
        profile.PACKAGE014_DIRECT_QUALIFICATION_IMPLEMENTATION_PATHS
    ):
        raise PreparationError("qualification receipt implementation hash set is incomplete")
    direct = receipt.get("direct_python_resource_qualification")
    if not isinstance(direct, dict):
        raise PreparationError("direct-Python qualification result binding is missing")
    result_path_text = direct.get("result_path")
    marker_binding = direct.get("consumption_marker")
    if not isinstance(marker_binding, dict):
        raise PreparationError("direct-Python consumption marker binding is malformed")
    marker_path_text = marker_binding.get("path")
    if not isinstance(result_path_text, str) or not isinstance(marker_path_text, str):
        raise PreparationError("direct-Python qualification artifact paths are malformed")
    result_path = Path(result_path_text)
    marker_path = Path(marker_path_text)
    for evidence_path, expected_hash in (
        (result_path, direct.get("result_sha256")),
        (marker_path, marker_binding.get("sha256") if isinstance(marker_binding, dict) else None),
    ):
        if (
            not evidence_path.is_absolute()
            or evidence_path.is_symlink()
            or not evidence_path.is_file()
            or profile._package014_external_evidence_path(evidence_path) != evidence_path
            or not isinstance(expected_hash, str)
            or _sha256(evidence_path) != expected_hash
        ):
            raise PreparationError("direct-Python qualification evidence is missing or changed")
    direct_result = _read_json(result_path)
    direct_marker = _read_json(marker_path)
    if not profile.package014_direct_python_provenance_valid(
        receipt, direct_marker, implementation_hashes, code_commit=expected_launch_head
    ):
        raise PreparationError("direct-Python qualification provenance is invalid")
    from tools.market_data.r4b1c2_direct_python_resource_qualification import (
        validate_terminal_result,
    )

    failures = validate_terminal_result(
        direct_result,
        expected_launch_head=expected_launch_head,
        expected_attempt_id=str(direct_marker.get("attempt_id", "")),
        expected_implementation_hashes=implementation_hashes,
    )
    if failures or direct_result.get("consumption_marker_sha256") != marker_binding.get("sha256"):
        raise PreparationError(
            "direct-Python qualification resource evidence failed closed validation: "
            + ", ".join(failures)
        )
    return receipt, digest


def _build_package(
    *,
    code_parent: str,
    template: Mapping[str, Any],
    source_metadata: Mapping[str, Any],
    resource_profile: Mapping[str, Any],
    p13_disposition: Mapping[str, Any],
    qualification: Mapping[str, Any],
    qualification_sha256: str,
) -> dict[str, Any]:
    package = copy.deepcopy(dict(template))
    package["task_id"] = profile.PACKAGE014_TASK_ID
    package["package_id"] = profile.PACKAGE014_ID
    package["package_path"] = str((ROOT / PACKAGE014_PACKAGE).resolve())
    package["output_directory"] = str((ROOT / profile.PACKAGE014_OUTPUT_RELATIVE).resolve())
    package["artifact_path_contract_id"] = ARTIFACT_PATH_CONTRACT_ID
    package["artifact_paths"] = build_artifact_paths(ROOT, profile.PACKAGE014_ID)["artifact_paths"]
    package["allowed_delivery_paths"] = sorted(profile.PACKAGE014_ALLOWED_DELIVERY_PATHS)
    package["code_commit"] = code_parent
    package["expected_code_head"] = code_parent
    package["expected_package_parent"] = code_parent
    package["code_sha256"] = {
        relative: _sha256(ROOT / relative)
        for relative in sorted(
            set(template.get("code_sha256", {})) | profile.PACKAGE014_REQUIRED_CODE_PATHS
        )
    }
    package["expected_head_binding"] = {
        "code_commit_head": code_parent,
        "delivery_commit_parent": code_parent,
        "delivery_commit_paths": sorted(profile.PACKAGE014_ALLOWED_DELIVERY_PATHS),
        "owner_command_expected_head": (
            "The external production nonlaunch record binds this immutable Package014 SHA-256 "
            "and literal delivery HEAD. The wrapper requires the exact code parent, allowlisted "
            "delivery paths, and a clean worktree."
        ),
    }
    package["owner_authorization_receipt_path_rule"] = (
        r"LOCALAPPDATA\OV1\R4B1C2-Package014-authorization.json"
    )
    package["persistent_one_use_marker_path_rule"] = profile.PACKAGE014_MARKER_PATH_RULE
    package["prelaunch_only_command"] = (
        "pwsh -NoProfile -File tools/market_data/run_r4b1c2_resource_gap.ps1 "
        "-ExpectedHead <literal delivery HEAD> -PackageSha256 <literal Package014 SHA-256> "
        "-PrelaunchOnly"
    )
    package["cancel_command"] = (
        "In the same PowerShell console running the qualified wrapper, press Ctrl+C once; "
        "the wrapper cancels the child process tree and records an incomplete terminal state. "
        "The Package014 measurement boundary is one-use and cannot be retried."
    )
    package["owner_command_exact"] = (
        "This preparation grants no authorization. A fresh explicit owner authorization must "
        "bind this exact immutable Package014 SHA and delivery HEAD before one measurement "
        "attempt; eligibility evidence alone is not authorization."
    )
    package["one_use_rule"] = (
        "A fresh explicit owner authorization for this exact Package014 and delivery HEAD can "
        "permit one attempt only. Consumption marker creation, output collision, failure, "
        "cancellation, watchdog/resource guard, or uncertain terminal permanently consumes "
        "the one-use boundary; no retry or automatic second attempt is permitted."
    )
    package["purpose"] = (
        "One-use local preserved-data full-cutoff A+B measurement under LOW_RESOURCE_V1. "
        "This is not R4B2, a capture, or a trading action."
    )
    package["success_condition"] = [
        "Final delivery HEAD is clean, on the pinned branch, directly parented by code_commit, "
        "and contains exactly allowed_delivery_paths.",
        "A fresh explicit owner authorization binds this exact Package014 SHA and delivery HEAD "
        "before one local preserved-data A+B attempt.",
        "The existing Job Object applies the package-derived one-logical-core hard cap; the "
        "suspended child starts BELOW_NORMAL and uses only the five package-bound native-thread "
        "limits.",
        "Package/source/plan/receipt/code pins match; fresh output and package-SHA-derived "
        "one-use marker are absent; host, device, RAM, disk, and concurrency gates pass.",
        "All process, RSS, logical-I/O, progress, traversal, canonical digest, diagnostic, "
        "source, spool, and terminal evidence closes under the unchanged limits.",
        "No network, private API, credentials, account, order, transfer, trading, promotion, "
        "automatic retry, or R4B2 activity occurs.",
    ]
    package["failure_condition"] = [
        "Any failed package, source, resource, host, device, event, process, or one-use gate "
        "prevents measurement child creation.",
        "Any missing lifecycle, I/O, source, spool, or report evidence, cap breach, mismatch, "
        "controlled termination, or uncertain terminal is incomplete and permanently consumes "
        "Package014's one-use boundary.",
        "Package013's authorization was consumed by its incomplete attempt and is non-reusable. "
        "Package014 permits no retry, automatic second attempt, or R4B2 launch.",
    ]
    package["package_content_hash_definition"] = (
        "SHA-256 of exact UTF-8 JSON package bytes including the final newline; the preparation "
        "receipt and external prelaunch record bind this value because the package omits its own "
        "digest."
    )
    package["package_013_disposition"] = dict(p13_disposition)
    package["package_013_prepared"] = True
    package["package_013_launched"] = True
    package["package_014_prepared"] = True
    package["package_014_launched"] = False
    package["prelaunch_only_child_started"] = False
    package["prelaunch_only_marker_created"] = False
    package["owner_resource_gap_measurement_authorization_present"] = False
    package["resource_profile"] = dict(resource_profile)
    package["source_verify_spool_build_single_pass"] = dict(
        profile.SOURCE_VERIFY_SPOOL_BUILD_SINGLE_PASS
    )
    package["low_resource_qualification"] = {
        "result": "PASS",
        "receipt_path": QUALIFICATION_RECEIPT.as_posix(),
        "receipt_sha256": qualification_sha256,
        "implementation_file_sha256": dict(qualification["implementation_file_sha256"]),
    }
    package["low_resource_qualification_receipt_sha256"] = qualification_sha256
    package["source_metadata_preparation"] = dict(source_metadata)
    return package


def prepare() -> dict[str, Any]:
    code_parent, repository_state = _verify_repository_state()
    external_root = _external_root()
    p13_disposition = _verify_package013_disposition(external_root)
    qualification, qualification_sha256 = _verify_low_resource_qualification(code_parent)
    if (ROOT / PACKAGE014_DIR).exists():
        raise PreparationError("Package014 preparation path already exists")
    if (ROOT / profile.PACKAGE014_OUTPUT_RELATIVE).exists():
        raise PreparationError("Package014 measurement output path already exists")
    package013_template_path = ROOT / PACKAGE013_TEMPLATE
    if _sha256(package013_template_path) != profile.PACKAGE013_SHA256:
        raise PreparationError("immutable Package013 workload template hash differs")
    template = _read_json(package013_template_path)
    if (
        template.get("package_id") != profile.PACKAGE013_ID
        or template.get("source_identity") != profile.SOURCE_IDENTITY
        or template.get("existing_spool_manifest_sha256") != profile.SPOOL_SHA256
    ):
        raise PreparationError("Package013 workload template identity differs")
    profile._configure_package_context(profile.PACKAGE013_ID)
    source_metadata, plan = package011._source_and_plan(template)
    if source_metadata.get("payload_bytes_read") != 0:
        raise PreparationError("Package014 preparation read preserved source payload bytes")
    processor_count = os.cpu_count()
    if type(processor_count) is not int:
        raise PreparationError("host logical processor count is unavailable")
    resource_profile = profile.low_resource_v1_profile(processor_count)
    package = _build_package(
        code_parent=code_parent,
        template=template,
        source_metadata=source_metadata,
        resource_profile=resource_profile,
        p13_disposition=p13_disposition,
        qualification=qualification,
        qualification_sha256=qualification_sha256,
    )
    package_bytes = (
        json.dumps(package, sort_keys=True, indent=2, ensure_ascii=False) + "\n"
    ).encode("utf-8")
    package_sha256 = hashlib.sha256(package_bytes).hexdigest()
    marker_path = external_root / f"R4B1C2-Package014-{package_sha256}.consumed.json"
    authorization_path = external_root / "R4B1C2-Package014-authorization.json"
    if marker_path.exists() or authorization_path.exists():
        raise PreparationError(
            "Package014 authorization or package-specific consumption marker already exists"
        )
    profile._configure_package_context(profile.PACKAGE014_ID)
    validated_package = profile.validate_package(
        ROOT / PACKAGE014_PACKAGE,
        package_sha256,
        package_bytes=package_bytes,
    )
    if profile.validate_source_metadata(validated_package) != source_metadata:
        raise PreparationError("serialized Package014 source metadata differs")
    receipt = {
        "schema": "ov1.r4b1c2.package014.preparation.v1",
        "task_id": profile.PACKAGE014_TASK_ID,
        "verdict": "PASS_WITH_BLOCKERS",
        "starting_head": STARTING_HEAD,
        "implementation_head": code_parent,
        "delivery_head": "PENDING_DIRECT_CHILD_DELIVERY_COMMIT",
        "starting_repository_state": repository_state,
        "package_id": profile.PACKAGE014_ID,
        "package_sha256": package_sha256,
        "package_bytes": len(package_bytes),
        "package_path": PACKAGE014_PACKAGE.as_posix(),
        "code_pin_count": len(package["code_sha256"]),
        "code_sha256": package["code_sha256"],
        "package013_disposition": p13_disposition,
        "low_resource_qualification": {
            "path": QUALIFICATION_RECEIPT.as_posix(),
            "sha256": qualification_sha256,
            "verdict": "PASS",
        },
        "resource_profile": resource_profile,
        "source_verify_spool_build_single_pass": dict(
            profile.SOURCE_VERIFY_SPOOL_BUILD_SINGLE_PASS
        ),
        "source_identity": profile.SOURCE_IDENTITY,
        "source_selected_file_count": source_metadata["selected_file_count"],
        "source_selected_bytes": source_metadata["selected_bytes"],
        "duplicate_selected_paths": source_metadata["duplicate_selected_paths"],
        "source_payload_bytes_read": source_metadata["payload_bytes_read"],
        "session_identity": {
            "session_id": profile.SOURCE_ID,
            "manifest_sha256": profile.SESSION_MANIFEST_SHA256,
        },
        "spool_identity": {
            "manifest_sha256": profile.SPOOL_SHA256,
            "path": str(cast(Any, profile).SPOOL),
            "existing_spool_mutated": False,
        },
        "resource_plan": plan,
        "owner_authorization_present": False,
        "package014_consumption_marker_present": False,
        "measurement_output_present": False,
        "measurement_launched": False,
        "child_started": "NO",
        "R4B2_READY": "NO",
        "LIVE": "BLOCKED",
        "created_at_utc": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
    }
    if (
        (ROOT / profile.PACKAGE014_OUTPUT_RELATIVE).exists()
        or authorization_path.exists()
        or marker_path.exists()
    ):
        raise PreparationError("Package014 authority/output boundary changed during preparation")
    package_path = ROOT / PACKAGE014_PACKAGE
    receipt_path = ROOT / PACKAGE014_RECEIPT
    package_dir = ROOT / PACKAGE014_DIR
    package_dir.mkdir(parents=True, exist_ok=False)
    with package_path.open("xb") as stream:
        stream.write(package_bytes)
        stream.flush()
        os.fsync(stream.fileno())
    receipt_bytes = (
        json.dumps(receipt, sort_keys=True, indent=2, ensure_ascii=False) + "\n"
    ).encode("utf-8")
    with receipt_path.open("xb") as stream:
        stream.write(receipt_bytes)
        stream.flush()
        os.fsync(stream.fileno())
    if _sha256(package_path) != package_sha256:
        raise PreparationError("written immutable Package014 SHA-256 differs")
    profile.validate_package(package_path, package_sha256)
    if (
        (ROOT / profile.PACKAGE014_OUTPUT_RELATIVE).exists()
        or authorization_path.exists()
        or marker_path.exists()
    ):
        raise PreparationError("Package014 preparation created authority, consumption, or output")
    return {
        "result": "PASS_PACKAGE014_PREPARED",
        "package_id": profile.PACKAGE014_ID,
        "package_sha256": package_sha256,
        "package_path": str(package_path),
        "preparation_receipt_path": str(receipt_path),
        "preparation_receipt_sha256": _sha256(receipt_path),
        "code_parent_head": code_parent,
        "code_pin_count": len(package["code_sha256"]),
        "source_file_count": source_metadata["selected_file_count"],
        "source_bytes": source_metadata["selected_bytes"],
        "source_payload_bytes_read": source_metadata["payload_bytes_read"],
        "owner_authorization_present": False,
        "measurement_consumption_marker_present": False,
        "measurement_output_present": False,
        "R4B2_READY": "NO",
        "LIVE": "BLOCKED",
    }


def main() -> int:
    try:
        result = prepare()
        print(json.dumps(result, sort_keys=True))
    except (OSError, PreparationError, ValueError, KeyError, TypeError) as exc:
        print(f"PACKAGE014_PREPARATION=FAIL: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
