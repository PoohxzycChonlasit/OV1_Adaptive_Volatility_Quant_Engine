"""Fail-closed guards for bounded, owner-authorized multi-step missions.

This module validates contracts and checkpoints. It does not authenticate an
owner or execute an operation. Approval and evidence hashes are read from
bounded files under the repository root; caller-supplied digest maps are never
treated as observed evidence. Persist a returned reservation before launching
the corresponding operation.
"""

from __future__ import annotations

import copy
import hashlib
import json
import math
import os
import re
import stat
import subprocess
from collections.abc import Iterable
from datetime import UTC, datetime
from importlib import import_module
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any, Protocol, cast


class _ValidationError(Protocol):
    @property
    def message(self) -> str: ...

    @property
    def absolute_path(self) -> Iterable[str | int]: ...


class _SchemaValidator(Protocol):
    def iter_errors(self, instance: object) -> Iterable[_ValidationError]: ...

    def validate(self, instance: object) -> None: ...


class _SchemaValidatorType(Protocol):
    def __call__(self, schema: dict[str, Any], *, format_checker: object) -> _SchemaValidator: ...

    def check_schema(self, schema: dict[str, Any]) -> None: ...


class _FormatCheckerType(Protocol):
    def __call__(self) -> object: ...


_jsonschema = import_module("jsonschema")
Draft202012Validator = cast(_SchemaValidatorType, _jsonschema.Draft202012Validator)
FormatChecker = cast(_FormatCheckerType, _jsonschema.FormatChecker)

ROOT = Path(__file__).resolve().parents[2]
TASK_SCHEMA = ROOT / ".ai" / "harness" / "task_contract.schema.json"
RECEIPT_SCHEMA = ROOT / ".ai" / "harness" / "evidence_receipt.schema.json"
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
RESUME_PRECONDITIONS = {
    "SAME_REPOSITORY",
    "SAME_BRANCH",
    "SAME_HEAD",
    "WORKTREE_FINGERPRINT_MATCHES",
    "MISSION_CONTRACT_HASH_MATCHES",
    "APPROVAL_PROVENANCE_HASH_MATCHES",
    "EVIDENCE_HASHES_MATCH",
    "CUMULATIVE_BUDGETS_REMAIN",
    "SINGLE_WRITER_CONFIRMED",
}
MAX_FINGERPRINT_FILES = 2048
MAX_FINGERPRINT_PATH_CHARS = 512
MAX_FINGERPRINT_BYTES = 128 * 1024 * 1024
MAX_EVIDENCE_FILES = 2048
MAX_EVIDENCE_BYTES = 128 * 1024 * 1024
MAX_APPROVAL_BYTES = 1024 * 1024


class MissionContractError(ValueError):
    """Raised when a mission contract or initial checkpoint is invalid."""


def _utc_now() -> datetime:
    """Return current UTC; tests patch this seam with deterministic instants."""
    return datetime.now(UTC)


def _parse_utc_timestamp(value: object) -> datetime | None:
    if not isinstance(value, str) or not value.endswith("Z"):
        return None
    try:
        return datetime.fromisoformat(f"{value[:-1]}+00:00")
    except ValueError:
        return None


def _authorization_expiry_blocker(
    authorization: dict[str, Any], now_utc: datetime, *, require_expiry: bool
) -> str | None:
    """Require expiry at mission creation; honor it when present on a checkpoint."""
    expires_at_value = authorization.get("authorization_expires_at_utc")
    if expires_at_value is None:
        if require_expiry:
            return "mission authorization expiry is missing; reauthorization is required"
        return None
    expires_at = _parse_utc_timestamp(expires_at_value)
    if expires_at is None:
        return "mission authorization expiry is invalid; reauthorization is required"
    if now_utc.tzinfo is None or now_utc.utcoffset() is None:
        return "workflow UTC clock returned a timestamp without a UTC offset"
    if now_utc.astimezone(UTC) >= expires_at:
        return f"mission authorization expired at {expires_at_value}"
    return None


def canonical_sha256(value: Any) -> str:
    """Hash canonical JSON bytes so whitespace and key order do not matter."""
    encoded = json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _safe_relative_path(value: str) -> str:
    if not isinstance(value, str) or not value or "\x00" in value:
        raise ValueError("path must be a non-empty repository-relative string")
    normalized = value.replace("\\", "/")
    posix = PurePosixPath(normalized)
    windows = PureWindowsPath(value)
    if (
        posix.is_absolute()
        or windows.is_absolute()
        or windows.drive
        or any(part in {"", ".", ".."} for part in normalized.split("/"))
    ):
        raise ValueError(f"unsafe repository-relative path: {value}")
    return normalized


def sha256_file(path: Path, *, max_bytes: int = MAX_APPROVAL_BYTES) -> str:
    """Hash a bounded regular file without following symlinks."""
    info = path.lstat()
    if path.is_symlink() or not path.is_file():
        raise ValueError(f"hash source is not a regular non-symlink file: {path}")
    if info.st_size > max_bytes:
        raise ValueError(f"file exceeds {max_bytes} byte hash limit")
    digest = hashlib.sha256()
    consumed = 0
    with path.open("rb") as stream:
        while chunk := stream.read(64 * 1024):
            consumed += len(chunk)
            if consumed > max_bytes:
                raise ValueError(f"file grew beyond {max_bytes} byte hash limit")
            digest.update(chunk)
    return digest.hexdigest()


def _is_reparse_path(path: Path, info: os.stat_result) -> bool:
    """Reject symlinks and Windows junction/reparse points before opening bytes."""
    if stat.S_ISLNK(info.st_mode) or path.is_symlink():
        return True
    is_junction = getattr(path, "is_junction", None)
    if callable(is_junction) and is_junction():
        return True
    reparse_attribute = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
    return bool(getattr(info, "st_file_attributes", 0) & reparse_attribute)


def _validate_fingerprint_path(root: Path, relative: str) -> Path | None:
    """Validate one exact allowlisted file without following aliases."""
    rel = _safe_relative_path(relative)
    parts = rel.split("/")
    if any(part.casefold() == ".git" for part in parts):
        raise ValueError(f"fingerprint path cannot enter Git metadata: {relative}")
    if os.name == "nt" and any(":" in part for part in parts):
        raise ValueError(f"fingerprint path cannot name an NTFS alternate stream: {relative}")

    current = root
    for index, part in enumerate(parts):
        current = current / part
        try:
            info = current.lstat()
        except FileNotFoundError:
            return None
        if _is_reparse_path(current, info):
            raise ValueError(f"fingerprint path traverses a symlink or junction: {relative}")
        if index < len(parts) - 1 and not stat.S_ISDIR(info.st_mode):
            raise ValueError(f"fingerprint path parent is not a directory: {relative}")
        if index == len(parts) - 1:
            if not stat.S_ISREG(info.st_mode):
                raise ValueError(f"fingerprint path is not a regular file: {relative}")
            if getattr(info, "st_nlink", 1) > 1:
                raise ValueError(f"fingerprint path has a hard-link alias: {relative}")
            resolved = current.resolve(strict=True)
            if resolved != root and root not in resolved.parents:
                raise ValueError(f"fingerprint path escapes its approved root: {relative}")
            return current
    raise ValueError(f"fingerprint path is invalid: {relative}")


def _hash_relative_file(root: Path, relative: str, *, max_bytes: int) -> tuple[str, int]:
    rel = _safe_relative_path(relative)
    resolved_root = root.resolve(strict=True)
    current = resolved_root
    parts = rel.split("/")
    for part in parts[:-1]:
        current = current / part
        try:
            parent_info = current.lstat()
        except FileNotFoundError:
            raise ValueError(f"evidence path parent does not exist: {relative}") from None
        if _is_reparse_path(current, parent_info):
            raise ValueError(f"evidence path traverses a symlink or junction: {relative}")
        if not stat.S_ISDIR(parent_info.st_mode):
            raise ValueError(f"evidence path parent is not a directory: {relative}")
    target = current / parts[-1]
    info = target.lstat()
    if _is_reparse_path(target, info):
        raise ValueError(f"evidence path is a symlink or junction: {relative}")
    resolved_target = target.resolve(strict=True)
    if resolved_root not in resolved_target.parents:
        raise ValueError(f"evidence path escapes repository root: {relative}")
    if not stat.S_ISREG(info.st_mode):
        raise ValueError(f"evidence path is not a regular file: {relative}")
    if getattr(info, "st_nlink", 1) > 1:
        raise ValueError(f"evidence path has a hard-link alias: {relative}")
    if info.st_size > max_bytes:
        raise ValueError(f"evidence file exceeds {max_bytes} byte limit: {relative}")
    return sha256_file(target, max_bytes=max_bytes), info.st_size


def _declared_output_exists(root: Path, relative: str) -> bool:
    rel = _safe_relative_path(relative)
    current = root.resolve(strict=True)
    parts = rel.split("/")
    for part in parts[:-1]:
        current = current / part
        try:
            info = current.lstat()
        except FileNotFoundError:
            return False
        if _is_reparse_path(current, info):
            raise ValueError(f"declared output path traverses a symlink or junction: {relative}")
        if not stat.S_ISDIR(info.st_mode):
            raise ValueError(f"declared output parent is not a directory: {relative}")
    target = current / parts[-1]
    try:
        target_info = target.lstat()
    except FileNotFoundError:
        return False
    if _is_reparse_path(target, target_info):
        raise ValueError(f"declared output path is a symlink or junction: {relative}")
    return True


def _hash_relative_files(root: Path, paths: Iterable[str]) -> dict[str, str]:
    unique = sorted(set(paths))
    if len(unique) > MAX_EVIDENCE_FILES:
        raise ValueError(f"evidence exceeds {MAX_EVIDENCE_FILES} file limit")
    total_bytes = 0
    result: dict[str, str] = {}
    for relative in unique:
        digest, size = _hash_relative_file(
            root, relative, max_bytes=MAX_EVIDENCE_BYTES - total_bytes
        )
        total_bytes += size
        if total_bytes > MAX_EVIDENCE_BYTES:
            raise ValueError(f"evidence exceeds {MAX_EVIDENCE_BYTES} byte limit")
        result[relative] = digest
    return result


def _git(root: Path, *args: str) -> bytes:
    result = subprocess.run(
        ["git", "-C", str(root), *args],
        check=True,
        capture_output=True,
        timeout=10,
    )
    return result.stdout


def repository_identity(
    root: Path,
    *,
    fingerprint_paths: Iterable[str],
    excluded_paths: Iterable[str] = (),
) -> dict[str, Any]:
    """Return a scoped identity for an explicit list of exact files.

    Paths are selected and validated before Git status or file-content reads.
    This is intentionally not a complete repository fingerprint.
    """
    resolved = root.resolve(strict=True)
    raw_scope = list(fingerprint_paths)
    if not raw_scope:
        raise ValueError("an explicit non-empty fingerprint_paths allowlist is required")
    if len(raw_scope) > MAX_FINGERPRINT_FILES:
        raise ValueError(f"fingerprint scope exceeds {MAX_FINGERPRINT_FILES} exact paths")
    scope: list[str] = []
    seen: set[str] = set()
    for raw_path in raw_scope:
        relative = _safe_relative_path(raw_path)
        if len(relative) > MAX_FINGERPRINT_PATH_CHARS:
            raise ValueError(
                f"fingerprint path exceeds {MAX_FINGERPRINT_PATH_CHARS} characters"
            )
        folded = relative.casefold()
        if folded in seen:
            raise ValueError(f"fingerprint paths contain a duplicate or case alias: {relative}")
        if relative.casefold() == "evidence":
            raise ValueError("the repository evidence root cannot be a fingerprint path")
        seen.add(folded)
        scope.append(relative)
    scope.sort()

    excluded = {_safe_relative_path(path) for path in excluded_paths}
    if os.name == "nt":
        excluded_folded = {path.casefold() for path in excluded}
        selected = [path for path in scope if path.casefold() not in excluded_folded]
    else:
        selected = [path for path in scope if path not in excluded]
    if not selected:
        raise ValueError("no fingerprint paths remain after declared evidence exclusions")

    # Resolve all selected paths before invoking Git or reading any file bytes.
    validated = {path: _validate_fingerprint_path(resolved, path) for path in selected}

    top_level = Path(os.fsdecode(_git(resolved, "rev-parse", "--show-toplevel").strip())).resolve()
    if top_level != resolved:
        raise ValueError(f"repository root mismatch: expected {resolved}, Git reports {top_level}")

    branch = os.fsdecode(_git(resolved, "branch", "--show-current").strip())
    head = os.fsdecode(_git(resolved, "rev-parse", "HEAD").strip())

    changes: list[dict[str, str]] = []
    total_bytes = 0
    status_by_path: dict[str, str] = {}
    literal_pathspecs = [f":(literal){relative}" for relative in selected]
    for offset in range(0, len(literal_pathspecs), 8):
        batch = literal_pathspecs[offset : offset + 8]
        status_raw = _git(
            resolved,
            "status",
            "--porcelain=v1",
            "-z",
            "--untracked-files=all",
            "--no-renames",
            "--",
            *batch,
        )
        for entry in (item for item in status_raw.split(b"\0") if item):
            if len(entry) < 4 or entry[2:3] != b" ":
                raise ValueError("unrecognized Git porcelain status entry")
            observed_path = os.fsdecode(entry[3:]).replace("\\", "/")
            if observed_path not in selected:
                raise ValueError(f"Git returned an aliased fingerprint path: {observed_path}")
            if observed_path in status_by_path:
                raise ValueError(f"Git returned a duplicate fingerprint path: {observed_path}")
            status_by_path[observed_path] = os.fsdecode(entry[:2])

    for relative in selected:
        path = validated[relative]
        item: dict[str, str] = {
            "status": status_by_path.get(relative, "  "),
            "path": relative,
        }
        if path is None:
            item["content_sha256"] = "MISSING"
        else:
            size = path.stat().st_size
            total_bytes += size
            if total_bytes > MAX_FINGERPRINT_BYTES:
                raise ValueError(
                    f"scoped files exceed {MAX_FINGERPRINT_BYTES} byte fingerprint limit"
                )
            item["content_sha256"] = sha256_file(path, max_bytes=MAX_FINGERPRINT_BYTES)
        changes.append(item)

    scoped_payload = {
        "fingerprint_mode": "SCOPED_EXPLICIT_FILES",
        "fingerprint_paths": selected,
        "changes": changes,
    }
    return {
        "repository_root": str(resolved),
        "branch": branch,
        "head": head,
        "worktree_sha256": canonical_sha256(scoped_payload),
        "fingerprint_mode": "SCOPED_EXPLICIT_FILES",
        "fingerprint_paths": selected,
    }


def _identity_exclusions(
    contract: dict[str, Any],
    progress: dict[str, Any] | None = None,
    additional: Iterable[str] = (),
) -> set[str]:
    mission = contract["mission"]
    excluded = {mission["checkpoint_artifact"]}
    excluded.add(mission["authorization"]["provenance_path"])
    excluded.update(
        path
        for step in mission["steps"]
        for path in [*step["expected_evidence"], *step.get("retry_evidence", [])]
    )
    if progress is not None:
        excluded.update(item["path"] for item in progress.get("evidence_hashes", []))
        cancellation = progress.get("cancellation")
        if cancellation is not None:
            excluded.add(cancellation["provenance_path"])
    excluded.update(additional)
    return {_safe_relative_path(path) for path in excluded}


def mission_repository_identity(
    root: Path,
    contract: dict[str, Any],
    progress: dict[str, Any] | None = None,
    *,
    additional_exclusions: Iterable[str] = (),
) -> dict[str, Any]:
    """Compute an identity with only the contract-declared output paths excluded."""
    return repository_identity(
        root,
        fingerprint_paths=contract["mission"]["fingerprint_paths"],
        excluded_paths=_identity_exclusions(contract, progress, additional_exclusions),
    )


def _schema_errors(contract: dict[str, Any]) -> list[str]:
    schema = json.loads(TASK_SCHEMA.read_text(encoding="utf-8"))
    validator = Draft202012Validator(schema, format_checker=FormatChecker())
    return [
        f"schema {'.'.join(str(part) for part in error.absolute_path) or '<root>'}: {error.message}"
        for error in validator.iter_errors(contract)
    ]


def validate_contract(contract: dict[str, Any]) -> list[str]:
    """Validate schema plus mission-level authorization and replay invariants."""
    errors = _schema_errors(contract)
    if errors:
        return sorted(set(errors))
    mission = contract.get("mission")
    if not isinstance(mission, dict):
        return ["mission object is required for mission workflow validation"]

    try:
        fingerprint_paths = [
            _safe_relative_path(path) for path in mission["fingerprint_paths"]
        ]
    except (KeyError, TypeError, ValueError) as exc:
        return [f"mission fingerprint_paths is unsafe or missing: {exc}"]
    folded_paths = [path.casefold() for path in fingerprint_paths]
    if len(folded_paths) != len(set(folded_paths)):
        errors.append("mission fingerprint_paths contains duplicate or case-aliased files")
    if any(path.casefold() == "evidence" for path in fingerprint_paths):
        errors.append("mission fingerprint_paths cannot include the broad evidence directory")
    folded_set = set(folded_paths)
    if any(
        any(
            f"{path.casefold()}/".startswith(f"{other}/")
            for other in folded_set
            if other != path.casefold()
        )
        for path in fingerprint_paths
    ):
        errors.append("mission fingerprint_paths cannot contain overlapping file and parent paths")

    authorization = mission["authorization"]
    expiry_value = authorization.get("authorization_expires_at_utc")
    if expiry_value is not None:
        approved_at = _parse_utc_timestamp(authorization.get("approved_at_utc"))
        expires_at = _parse_utc_timestamp(expiry_value)
        if approved_at is None:
            errors.append("approved_at_utc must be a valid UTC timestamp")
        if expires_at is None:
            errors.append("authorization_expires_at_utc must be a valid UTC timestamp")
        elif approved_at is not None and expires_at <= approved_at:
            errors.append("authorization_expires_at_utc must be later than approved_at_utc")
    authorized = set(mission["authorized_operations"])
    approved = set(authorization["approved_operations"])
    forbidden = set(mission["forbidden_actions"])
    cleanup_operations = set(mission["cancellation_cleanup_operations"])
    if not authorized.issubset(approved):
        errors.append("authorized_operations must be a subset of approval approved_operations")
    if authorized & forbidden:
        errors.append("an operation cannot be both authorized and forbidden")
    if not cleanup_operations.issubset(authorized):
        errors.append("cancellation cleanup operations must be within mission authorization")
    if cleanup_operations & forbidden:
        errors.append("a cancellation cleanup operation cannot be forbidden")

    steps = mission["steps"]
    by_id: dict[str, dict[str, Any]] = {}
    for step in steps:
        step_id = step["step_id"]
        if step_id in by_id:
            errors.append(f"duplicate step_id: {step_id}")
        by_id[step_id] = step
        if not set(step["operations"]).issubset(authorized):
            errors.append(f"step {step_id} uses an operation outside mission authorization")
        if step.get("owner_approval_required") is False and not step["exit_predicates"]:
            errors.append(f"step {step_id} must name at least one exit predicate")

    orders = [step["order"] for step in steps]
    if len(orders) != len(set(orders)) or sorted(orders) != list(range(1, len(orders) + 1)):
        errors.append("step order values must be unique and contiguous from 1")
    order_by_id = {step_id: step["order"] for step_id, step in by_id.items()}
    repair_by_target: dict[str, list[dict[str, Any]]] = {}
    for step_id, step in by_id.items():
        for dependency in step["depends_on"]:
            if dependency not in by_id:
                errors.append(f"step {step_id} depends on unknown step {dependency}")
            elif order_by_id[dependency] >= order_by_id[step_id]:
                errors.append(f"step {step_id} dependency {dependency} must have an earlier order")
        if step.get("kind", "ACTION") == "REPAIR":
            target_id = step.get("repair_of")
            if not isinstance(target_id, str):
                errors.append(f"repair step {step_id} must name a string repair target")
                continue
            target = by_id.get(target_id)
            if target is None or target.get("kind", "ACTION") != "VERIFICATION":
                errors.append(f"repair step {step_id} must target a verification step")
            if target_id not in step["depends_on"]:
                errors.append(f"repair step {step_id} must depend on its failed verification")
            repair_by_target.setdefault(str(target_id), []).append(step)

    for target_id, repairs in repair_by_target.items():
        if len(repairs) > 1:
            errors.append(f"verification {target_id} has more than one declared repair step")

    predicates = mission["predicates"]
    predicate_by_id: dict[str, dict[str, Any]] = {}
    for predicate in predicates:
        predicate_id = predicate["predicate_id"]
        if predicate_id in predicate_by_id:
            errors.append(f"duplicate predicate_id: {predicate_id}")
        predicate_by_id[predicate_id] = predicate
        kind = predicate["kind"]
        if kind == "STEP_VERIFIED" and predicate.get("step_id") not in by_id:
            errors.append(f"predicate {predicate_id} must reference a known step")
        elif kind == "EVIDENCE_HASH_MATCHES":
            if not predicate.get("evidence_path") or not SHA256_RE.fullmatch(
                str(predicate.get("sha256", ""))
            ):
                errors.append(f"predicate {predicate_id} requires an evidence path and SHA-256")
        elif kind == "CLEANUP_COMPLETE" and (
            predicate.get("step_id") not in by_id
            or by_id[predicate.get("step_id", "")].get("kind") != "CLEANUP"
        ):
            errors.append(f"predicate {predicate_id} must reference a known cleanup step")
        elif kind == "MIN_TESTS_PASSED" and not isinstance(predicate.get("minimum"), int):
            errors.append(f"predicate {predicate_id} requires a minimum test count")

    budgets = mission["budgets"]
    reserved_paths: set[str] = set()
    for label, raw_path in (
        ("checkpoint_artifact", mission["checkpoint_artifact"]),
        ("approval provenance", authorization["provenance_path"]),
    ):
        try:
            safe_path = _safe_relative_path(raw_path)
            if safe_path in reserved_paths:
                errors.append(f"{label} path duplicates another reserved path")
            reserved_paths.add(safe_path)
        except ValueError as exc:
            errors.append(f"{label} path is invalid: {exc}")

    allowed_evidence = {
        path
        for step in steps
        for path in [*step["expected_evidence"], *step.get("retry_evidence", [])]
    }
    declared_evidence = [
        path
        for step in steps
        for path in [*step["expected_evidence"], *step.get("retry_evidence", [])]
    ]
    if len(declared_evidence) != len(allowed_evidence):
        errors.append(
            "each expected or retry evidence path must belong to exactly one step attempt"
        )
    for step in steps:
        kind = step.get("kind", "ACTION")
        if (
            kind == "VERIFICATION"
            and any(
                repair.get("repair_of") == step["step_id"]
                for repair in steps
                if repair.get("kind") == "REPAIR"
            )
            and not step.get("retry_evidence")
        ):
            errors.append(
                f"verification {step['step_id']} requires retry_evidence when repair is declared"
            )
        if (
            kind == "REPAIR"
            and budgets.get("max_repair_attempts", 0) > 1
            and not step.get("retry_evidence")
        ):
            errors.append(
                f"repair step {step['step_id']} requires retry_evidence "
                "for repeated repair attempts"
            )
        for path in step.get("retry_evidence", []):
            try:
                safe_path = _safe_relative_path(path)
            except ValueError as exc:
                errors.append(f"step {step['step_id']} retry evidence path is invalid: {exc}")
                continue
            if safe_path in reserved_paths:
                errors.append(
                    f"retry evidence path conflicts with checkpoint or provenance: {safe_path}"
                )
    for predicate in predicates:
        if predicate["kind"] == "EVIDENCE_HASH_MATCHES":
            try:
                path = _safe_relative_path(predicate["evidence_path"])
            except ValueError as exc:
                errors.append(
                    f"predicate {predicate['predicate_id']} has unsafe evidence path: {exc}"
                )
            else:
                if path not in allowed_evidence:
                    errors.append(
                        f"predicate {predicate['predicate_id']} evidence path "
                        "must be declared by a step"
                    )
    for step_id, step in by_id.items():
        unknown = set(step["exit_predicates"]) - set(predicate_by_id)
        if unknown:
            errors.append(f"step {step_id} references unknown predicates: {sorted(unknown)}")
    unknown_acceptance = set(mission["acceptance_predicates"]) - set(predicate_by_id)
    if unknown_acceptance:
        errors.append(
            f"acceptance_predicates references unknown predicates: {sorted(unknown_acceptance)}"
        )

    required_preconditions = set(mission["resume_preconditions"])
    if required_preconditions != RESUME_PRECONDITIONS:
        errors.append(
            "resume_preconditions must include every required identity, evidence, "
            "budget, and writer check"
        )
    if len(steps) > budgets["max_internal_steps"]:
        errors.append("max_internal_steps must accommodate each declared step at least once")
    max_repairs = budgets["max_repair_attempts"]
    if max_repairs and budgets["max_internal_steps"] < len(steps) + 2 * max_repairs - 1:
        errors.append(
            "max_internal_steps must accommodate declared steps and the full repair/retry budget"
        )

    cleanup_id = mission["cancel_cleanup_step_id"]
    cleanup = by_id.get(cleanup_id)
    if cleanup is None or cleanup.get("kind") != "CLEANUP":
        errors.append("cancel_cleanup_step_id must identify a declared CLEANUP step")
    elif set(cleanup["operations"]) != cleanup_operations:
        errors.append(
            "cancellation_cleanup_operations must exactly match the declared cleanup step"
        )

    for path in allowed_evidence:
        try:
            safe_path = _safe_relative_path(path)
        except ValueError as exc:
            errors.append(f"step evidence path is invalid: {exc}")
            continue
        if safe_path in reserved_paths:
            errors.append(
                f"evidence path conflicts with a checkpoint or provenance path: {safe_path}"
            )
    return sorted(set(errors))


def _latest_attempts(attempts: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    latest: dict[str, dict[str, Any]] = {}
    for attempt in attempts:
        latest[attempt["step_id"]] = attempt
    return latest


def _attempt_count(attempts: list[dict[str, Any]], step_id: str) -> int:
    return sum(1 for item in attempts if item["step_id"] == step_id)


def _evidence_for_attempt(step: dict[str, Any], attempt_number: int) -> list[str]:
    if attempt_number > 1 and step.get("retry_evidence"):
        return list(step["retry_evidence"])
    return list(step["expected_evidence"])


def _derived_tests_passed(attempts: list[dict[str, Any]]) -> int:
    return sum(item.get("tests_passed", 0) for item in attempts)


def _predicate_results(
    mission: dict[str, Any],
    attempts: list[dict[str, Any]],
    evidence_hashes: dict[str, str],
    actual_identity: dict[str, str],
) -> dict[str, bool]:
    latest = _latest_attempts(attempts)
    by_id = {step["step_id"]: step for step in mission["steps"]}
    tests_passed = _derived_tests_passed(attempts)
    results: dict[str, bool] = {}
    for predicate in mission["predicates"]:
        kind = predicate["kind"]
        if kind == "STEP_VERIFIED":
            result = latest.get(predicate["step_id"], {}).get("status") == "VERIFIED"
        elif kind == "EVIDENCE_HASH_MATCHES":
            result = evidence_hashes.get(predicate["evidence_path"]) == predicate["sha256"]
        elif kind == "NO_OPEN_BLOCKERS":
            result = not any(
                attempt.get("status") in {"FAILED", "RESERVED"} for attempt in latest.values()
            )
        elif kind == "CLEANUP_COMPLETE":
            result = (
                latest.get(predicate["step_id"], {}).get("status") == "VERIFIED"
                and by_id[predicate["step_id"]].get("kind") == "CLEANUP"
            )
        elif kind == "MIN_TESTS_PASSED":
            result = tests_passed >= predicate["minimum"]
        elif kind == "NO_CHANGE":
            result = actual_identity == mission["baseline"]
        else:
            result = False
        results[predicate["predicate_id"]] = result
    return results


def _decision(
    outcome: str,
    blockers: list[str],
    *,
    terminal: bool = False,
    step: dict[str, Any] | None = None,
    attempt: int | None = None,
    remaining: dict[str, float | int] | None = None,
) -> dict[str, Any]:
    return {
        "outcome": outcome,
        "terminal": terminal,
        "next_step": (
            {"step_id": step["step_id"], "attempt": attempt, "operations": list(step["operations"])}
            if step is not None
            else None
        ),
        "blockers": blockers,
        "remaining_budgets": remaining or {},
    }


def _remaining_budgets(
    mission: dict[str, Any], attempts: list[dict[str, Any]], runtime_seconds: float
) -> dict[str, float | int]:
    budgets = mission["budgets"]
    by_id = {step["step_id"]: step for step in mission["steps"]}
    repairs = sum(1 for item in attempts if by_id.get(item["step_id"], {}).get("kind") == "REPAIR")
    return {
        "wall_clock_seconds": max(0.0, budgets["max_wall_clock_seconds"] - runtime_seconds),
        "internal_steps": max(0, budgets["max_internal_steps"] - len(attempts)),
        "repair_attempts": max(0, budgets["max_repair_attempts"] - repairs),
        "cancellation_cleanup_attempts": max(
            0,
            budgets["max_cancellation_cleanup_attempts"]
            - sum(1 for item in attempts if item.get("cancellation_cleanup")),
        ),
    }


def _candidate_dependency_error(
    step: dict[str, Any], latest: dict[str, dict[str, Any]], *, repair_target: str | None = None
) -> str | None:
    for dependency in step["depends_on"]:
        if not isinstance(dependency, str):
            return "invalid dependency identifier"
        item = latest.get(dependency)
        if repair_target == dependency and item is not None and item["status"] == "FAILED":
            continue
        if item is None or item["status"] != "VERIFIED":
            return dependency
    return None


def _plan_next(
    contract: dict[str, Any],
    attempts: list[dict[str, Any]],
    evidence_hashes: dict[str, str],
    actual_identity: dict[str, str],
    *,
    cancellation_active: bool,
    cancellation_approved_operations: set[str] | None = None,
    runtime_seconds: float = 0,
) -> dict[str, Any]:
    mission = contract["mission"]
    budgets = mission["budgets"]
    ordered = sorted(mission["steps"], key=lambda item: item["order"])
    by_id = {step["step_id"]: step for step in ordered}
    latest = _latest_attempts(attempts)
    repairs_used = sum(1 for item in attempts if by_id[item["step_id"]].get("kind") == "REPAIR")
    remaining = _remaining_budgets(mission, attempts, runtime_seconds)

    unresolved = [item for item in attempts if item["status"] == "RESERVED"]
    if unresolved:
        item = unresolved[0]
        return _decision(
            "BLOCKED",
            [
                f"step {item['step_id']} attempt {item['attempt']} was consumed "
                "without a result; do not rerun it"
            ],
            remaining=remaining,
        )

    if cancellation_active:
        cleanup = by_id[mission["cancel_cleanup_step_id"]]
        cleanup_attempt = latest.get(cleanup["step_id"])
        if cleanup_attempt is not None:
            if cleanup_attempt["status"] == "FAILED":
                return _decision(
                    "FAILED",
                    ["cancellation cleanup failed; preserve evidence and stop"],
                    terminal=True,
                    remaining=remaining,
                )
            if cleanup_attempt["status"] == "VERIFIED":
                return _decision("CANCELLED", [], terminal=True, remaining=remaining)
            return _decision(
                "BLOCKED", ["cancellation cleanup reservation is unresolved"], remaining=remaining
            )
        approved = cancellation_approved_operations or set()
        if set(cleanup["operations"]) != set(mission["cancellation_cleanup_operations"]):
            return _decision(
                "BLOCKED", ["cancellation cleanup operations differ from contract"], terminal=True
            )
        if set(cleanup["operations"]) != approved:
            return _decision(
                "BLOCKED",
                ["cancellation approval does not exactly authorize cleanup operations"],
                terminal=True,
            )
        if len(attempts) >= budgets["max_internal_steps"]:
            return _decision(
                "FAILED",
                ["internal-step budget exhausted before cancellation cleanup"],
                terminal=True,
            )
        if budgets["max_cancellation_cleanup_attempts"] < 1:
            return _decision("FAILED", ["cancellation cleanup budget exhausted"], terminal=True)
        return _decision("IN_PROGRESS", [], step=cleanup, attempt=1, remaining=remaining)

    failed_verifications = [
        step
        for step in ordered
        if step.get("kind") == "VERIFICATION"
        and latest.get(step["step_id"], {}).get("status") == "FAILED"
    ]
    if failed_verifications:
        verifier = failed_verifications[-1]
        verifier_id = verifier["step_id"]
        repair = next(
            (
                step
                for step in ordered
                if step.get("kind") == "REPAIR" and step.get("repair_of") == verifier_id
            ),
            None,
        )
        if repair is None:
            return _decision(
                "FAILED",
                [f"verification {verifier_id} failed without an authorized repair"],
                terminal=True,
                remaining=remaining,
            )
        verifier_position = max(
            i for i, item in enumerate(attempts) if item["step_id"] == verifier_id
        )
        repair_positions = [
            i for i, item in enumerate(attempts) if item["step_id"] == repair["step_id"]
        ]
        repair_after_failure = bool(repair_positions and repair_positions[-1] > verifier_position)
        repair_latest = latest.get(repair["step_id"])
        if repair_after_failure and repair_latest and repair_latest["status"] == "VERIFIED":
            candidate = verifier
            attempt_number = latest[verifier_id]["attempt"] + 1
            dependency_error = _candidate_dependency_error(candidate, latest)
            if dependency_error:
                return _decision(
                    "BLOCKED",
                    [f"verification retry prerequisite {dependency_error} is not verified"],
                    remaining=remaining,
                )
            if candidate.get("owner_approval_required"):
                return _decision(
                    "BLOCKED",
                    [f"step {verifier_id} retry requires owner approval outside this mission"],
                    terminal=True,
                    remaining=remaining,
                )
            if len(attempts) >= budgets["max_internal_steps"]:
                return _decision(
                    "FAILED",
                    ["cumulative internal-step budget exhausted before verification retry"],
                    terminal=True,
                    remaining=remaining,
                )
            return _decision(
                "IN_PROGRESS", [], step=candidate, attempt=attempt_number, remaining=remaining
            )

        if repairs_used >= budgets["max_repair_attempts"]:
            return _decision(
                "FAILED",
                [f"repair budget exhausted after verification {verifier_id} failed"],
                terminal=True,
                remaining=remaining,
            )
        dependency_error = _candidate_dependency_error(repair, latest, repair_target=verifier_id)
        if dependency_error:
            return _decision(
                "BLOCKED",
                [f"repair prerequisite {dependency_error} is not verified"],
                remaining=remaining,
            )
        if repair.get("owner_approval_required"):
            return _decision(
                "BLOCKED",
                [f"repair step {repair['step_id']} requires owner approval outside this mission"],
                terminal=True,
                remaining=remaining,
            )
        if len(attempts) >= budgets["max_internal_steps"]:
            return _decision(
                "FAILED",
                ["cumulative internal-step budget exhausted before repair"],
                terminal=True,
                remaining=remaining,
            )
        return _decision(
            "IN_PROGRESS",
            [],
            step=repair,
            attempt=_attempt_count(attempts, repair["step_id"]) + 1,
            remaining=remaining,
        )

    for step in ordered:
        step_id = step["step_id"]
        kind = step.get("kind", "ACTION")
        prior = latest.get(step_id)
        if kind == "REPAIR":
            target = latest.get(step.get("repair_of", ""))
            if target is None or target["status"] != "FAILED":
                continue
        elif prior is not None and prior["status"] == "VERIFIED":
            continue
        elif prior is not None and prior["status"] == "FAILED":
            return _decision(
                "FAILED",
                [f"step {step_id} failed without an eligible repair path"],
                terminal=True,
                remaining=remaining,
            )

        if step.get("owner_approval_required"):
            return _decision(
                "BLOCKED",
                [f"step {step_id} requires owner approval outside this mission"],
                terminal=True,
                remaining=remaining,
            )
        dependency_error = _candidate_dependency_error(
            step,
            latest,
            repair_target=step.get("repair_of") if kind == "REPAIR" else None,
        )
        if dependency_error:
            return _decision(
                "BLOCKED",
                [f"step {step_id} prerequisite {dependency_error} is not verified"],
                remaining=remaining,
            )
        if len(attempts) >= budgets["max_internal_steps"]:
            return _decision(
                "FAILED",
                ["cumulative internal-step budget exhausted"],
                terminal=True,
                remaining=remaining,
            )
        if kind == "REPAIR" and repairs_used >= budgets["max_repair_attempts"]:
            return _decision(
                "FAILED",
                ["cumulative automatic-repair budget exhausted"],
                terminal=True,
                remaining=remaining,
            )
        return _decision(
            "IN_PROGRESS",
            [],
            step=step,
            attempt=_attempt_count(attempts, step_id) + 1,
            remaining=remaining,
        )

    required_steps = [step for step in ordered if step.get("kind", "ACTION") != "REPAIR"]
    unverified = [
        step["step_id"]
        for step in required_steps
        if latest.get(step["step_id"], {}).get("status") != "VERIFIED"
    ]
    if unverified:
        return _decision(
            "BLOCKED",
            [f"required steps are not verified: {', '.join(unverified)}"],
            remaining=remaining,
        )
    predicates = _predicate_results(mission, attempts, evidence_hashes, actual_identity)
    unsatisfied = [
        predicate_id
        for predicate_id in mission["acceptance_predicates"]
        if not predicates[predicate_id]
    ]
    if unsatisfied:
        return _decision(
            "BLOCKED",
            [f"acceptance predicates are false: {', '.join(unsatisfied)}"],
            terminal=True,
            remaining=remaining,
        )
    return _decision("COMPLETED", [], terminal=True, remaining=remaining)


def _validate_progress_schema(progress: dict[str, Any]) -> list[str]:
    try:
        receipt_schema = json.loads(RECEIPT_SCHEMA.read_text(encoding="utf-8"))
        wrapper_schema = {
            "$schema": receipt_schema["$schema"],
            "$ref": "#/$defs/MissionProgress",
            "$defs": receipt_schema["$defs"],
        }
        validator = Draft202012Validator(wrapper_schema, format_checker=FormatChecker())
        return [error.message for error in validator.iter_errors(progress)]
    except (OSError, json.JSONDecodeError, KeyError) as exc:
        return [f"mission receipt schema unavailable or invalid: {exc}"]


def _validate_progress_semantics(
    contract: dict[str, Any],
    progress: dict[str, Any],
    evidence_hashes: dict[str, str],
    actual_identity: dict[str, str],
) -> list[str]:
    errors = _validate_progress_schema(progress)
    if errors:
        return [f"invalid mission checkpoint schema: {item}" for item in errors]
    mission = contract["mission"]
    step_by_id = {step["step_id"]: step for step in mission["steps"]}
    attempts = progress["step_attempts"]
    metrics = progress["metrics"]
    int_metric_names = (
        "internal_steps_started",
        "internal_steps_completed",
        "owner_handoffs",
        "unexpected_handoffs",
        "resume_count",
        "automatic_repairs",
        "cancellation_cleanup_attempts",
        "tests_passed",
    )
    for name in int_metric_names:
        value = metrics[name]
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            errors.append(f"metric {name} must be a non-negative integer")
    for name in ("runtime_seconds", "resume_elapsed_seconds", "owner_attention_seconds"):
        value = metrics[name]
        if value == "UNKNOWN" and name == "owner_attention_seconds":
            continue
        if (
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not math.isfinite(value)
            or value < 0
        ):
            errors.append(f"metric {name} must be finite and non-negative")
    if metrics["token_usage"] != "UNKNOWN" and (
        isinstance(metrics["token_usage"], bool)
        or not isinstance(metrics["token_usage"], int)
        or metrics["token_usage"] < 0
    ):
        errors.append("metric token_usage must be a non-negative integer or UNKNOWN")
    if len(attempts) > mission["budgets"]["max_internal_steps"]:
        errors.append("checkpoint exceeds max_internal_steps")

    evidence_map: dict[str, str] = {}
    for item in progress["evidence_hashes"]:
        path = item["path"]
        if path in evidence_map:
            errors.append(f"duplicate checkpoint evidence path: {path}")
        evidence_map[path] = item["sha256"]
        try:
            _safe_relative_path(path)
        except ValueError:
            errors.append(f"unsafe checkpoint evidence path: {path}")
    if evidence_map != evidence_hashes:
        errors.append("checkpoint evidence map differs from freshly hashed repository files")

    union: dict[str, str] = {}
    per_step_counts: dict[str, int] = {}
    unresolved_positions: list[int] = []
    for index, attempt in enumerate(attempts):
        step_id = attempt["step_id"]
        step = step_by_id.get(step_id)
        if step is None:
            errors.append(f"checkpoint contains unknown step_id: {step_id}")
            continue
        expected_number = per_step_counts.get(step_id, 0) + 1
        per_step_counts[step_id] = expected_number
        if attempt["attempt"] != expected_number:
            errors.append(f"step {step_id} attempt numbers must be contiguous from 1")
        if attempt["status"] == "RESERVED":
            unresolved_positions.append(index)
            if (
                attempt["evidence"]
                or "reason" in attempt
                or "tests_passed" in attempt
                or "elapsed_seconds" in attempt
            ):
                errors.append(f"reserved step {step_id} cannot contain a result")
            continue
        if "tests_passed" not in attempt or "elapsed_seconds" not in attempt:
            errors.append(f"resolved attempt {step_id} requires tests_passed and elapsed_seconds")
            continue
        tests = attempt["tests_passed"]
        elapsed = attempt["elapsed_seconds"]
        if isinstance(tests, bool) or not isinstance(tests, int) or tests < 0:
            errors.append(f"resolved attempt {step_id} tests_passed must be non-negative")
        if (
            isinstance(elapsed, bool)
            or not isinstance(elapsed, (int, float))
            or not math.isfinite(elapsed)
            or elapsed < 0
        ):
            errors.append(
                f"resolved attempt {step_id} elapsed_seconds must be finite and non-negative"
            )
        if attempt["status"] == "FAILED" and not attempt.get("reason"):
            errors.append(f"failed attempt {step_id} requires a reason")
        attempt_expected = set(_evidence_for_attempt(step, attempt["attempt"]))
        if attempt["status"] == "VERIFIED" and not attempt_expected.issubset(
            {item["path"] for item in attempt["evidence"]}
        ):
            errors.append(f"verified attempt {step_id} is missing expected evidence")
        local_paths: set[str] = set()
        for evidence in attempt["evidence"]:
            path = evidence["path"]
            digest = evidence["sha256"]
            if path in local_paths:
                errors.append(f"attempt {step_id} repeats evidence path {path}")
            local_paths.add(path)
            if path not in attempt_expected:
                errors.append(f"attempt {step_id} uses undeclared evidence path {path}")
            if evidence_map.get(path) != digest:
                errors.append(
                    f"attempt {step_id} evidence is absent from checkpoint hash map: {path}"
                )
            prior_digest = union.get(path)
            if prior_digest is not None and prior_digest != digest:
                errors.append(f"evidence path changed across attempts: {path}")
            union[path] = digest
    if unresolved_positions and unresolved_positions != [len(attempts) - 1]:
        errors.append("only the final checkpoint attempt may be RESERVED")
    if len(unresolved_positions) > 1:
        errors.append("checkpoint may contain only one unresolved reservation")
    if set(union) != set(evidence_map):
        errors.append("checkpoint evidence hash map must exactly cover attempt evidence")
    if any(item["step_id"] not in step_by_id for item in attempts):
        return sorted(set(errors))
    if any(item["status"] != "RESERVED" and "repository_identity" not in item for item in attempts):
        errors.append("every resolved attempt must bind its result repository identity")

    cancellation = progress["cancellation"]
    cancellation_after: int | None = None
    approved_operations: set[str] | None = None
    if cancellation is not None:
        raw_cancellation_after = cancellation["requested_after_attempts"]
        if (
            isinstance(raw_cancellation_after, bool)
            or not isinstance(raw_cancellation_after, int)
            or raw_cancellation_after < 0
        ):
            errors.append("cancellation requested_after_attempts must be a non-negative integer")
            return sorted(set(errors))
        cancellation_after = raw_cancellation_after
        approved_operations = set(cancellation["approved_operations"])
        if cancellation_after > len(attempts):
            errors.append("cancellation requested_after_attempts exceeds recorded attempts")
        cleanup_id = mission["cancel_cleanup_step_id"]
        cleanup_ops = set(step_by_id[cleanup_id]["operations"])
        if approved_operations != cleanup_ops:
            errors.append("cancellation approved_operations must exactly match cleanup operations")
        if cleanup_ops != set(mission["cancellation_cleanup_operations"]):
            errors.append("cancellation cleanup operations differ from mission contract")
        if any(item["step_id"] == cleanup_id for item in attempts[:cancellation_after]):
            errors.append("cancellation cannot reuse a cleanup attempt started before approval")
        if any(item["step_id"] != cleanup_id for item in attempts[cancellation_after:]):
            errors.append("only the declared cleanup step may run after cancellation approval")
        if (
            len(attempts[cancellation_after:])
            > mission["budgets"]["max_cancellation_cleanup_attempts"]
        ):
            errors.append("cancellation cleanup attempt budget exceeded")
        cleanup_latest = _latest_attempts(attempts).get(cleanup_id)
        expected_cleanup_status = (
            "PENDING"
            if cleanup_latest is None or cleanup_latest["status"] == "RESERVED"
            else cleanup_latest["status"]
        )
        if (
            cancellation["cleanup_step_id"] != cleanup_id
            or cancellation["cleanup_status"] != expected_cleanup_status
            or cancellation["evidence_preserved"] is not True
        ):
            errors.append(
                "cancellation cleanup status/evidence state does not match its recorded attempt"
            )
    elif progress["terminal_outcome"] == "CANCELLED":
        errors.append("CANCELLED checkpoint requires a cancellation approval record")

    for index, attempt in enumerate(attempts):
        expected_cancel_cleanup = cancellation_after is not None and index >= cancellation_after
        if bool(attempt.get("cancellation_cleanup", False)) != expected_cancel_cleanup:
            errors.append(
                f"attempt {attempt['step_id']} cancellation cleanup marker is inconsistent"
            )

    if errors:
        return sorted(set(errors))

    # Replay each reservation against the same scheduler used for live decisions.
    prefix: list[dict[str, Any]] = []
    prefix_evidence: dict[str, str] = {}
    for index, attempt in enumerate(attempts):
        cancel_active = cancellation_after is not None and index >= cancellation_after
        before_identity = prefix[-1]["repository_identity"] if prefix else mission["baseline"]
        plan = _plan_next(
            contract,
            prefix,
            prefix_evidence,
            before_identity,
            cancellation_active=cancel_active,
            cancellation_approved_operations=approved_operations if cancel_active else None,
        )
        expected = plan.get("next_step")
        if plan["outcome"] != "IN_PROGRESS" or expected is None:
            errors.append(
                f"attempt {attempt['step_id']} is not eligible at position {index + 1}: "
                f"{plan['blockers']}"
            )
            break
        if (attempt["step_id"], attempt["attempt"]) != (expected["step_id"], expected["attempt"]):
            errors.append(
                f"attempt {attempt['step_id']}#{attempt['attempt']} bypasses scheduled step "
                f"{expected['step_id']}#{expected['attempt']}"
            )
            break
        if attempt["status"] != "RESERVED":
            result_identity = attempt["repository_identity"]
            if result_identity["repository_root"] != before_identity["repository_root"]:
                errors.append(f"attempt {attempt['step_id']} changed repository root")
            if result_identity["branch"] != before_identity["branch"]:
                errors.append(f"attempt {attempt['step_id']} changed branch")
            if (
                result_identity["head"] != before_identity["head"]
                and "git_commit" not in step_by_id[attempt["step_id"]]["operations"]
            ):
                errors.append(
                    f"attempt {attempt['step_id']} changed HEAD without git_commit authorization"
                )
        if attempt["status"] == "VERIFIED":
            current_evidence = dict(prefix_evidence)
            current_evidence.update({item["path"]: item["sha256"] for item in attempt["evidence"]})
            partial = prefix + [attempt]
            result_identity = attempt.get("repository_identity", before_identity)
            predicates = _predicate_results(mission, partial, current_evidence, result_identity)
            unsatisfied = [
                predicate_id
                for predicate_id in step_by_id[attempt["step_id"]]["exit_predicates"]
                if not predicates[predicate_id]
            ]
            if unsatisfied:
                errors.append(
                    f"verified attempt {attempt['step_id']} has false exit predicates: "
                    f"{unsatisfied}"
                )
        prefix.append(attempt)
        prefix_evidence.update({item["path"]: item["sha256"] for item in attempt["evidence"]})

    actual_started = len(attempts)
    actual_completed = sum(1 for item in attempts if item["status"] == "VERIFIED")
    actual_repairs = sum(
        1 for item in attempts if step_by_id.get(item["step_id"], {}).get("kind") == "REPAIR"
    )
    actual_tests = sum(item.get("tests_passed", 0) for item in attempts)
    actual_cancel_cleanup = (
        sum(
            1
            for item in attempts[cancellation_after:]
            if item["step_id"] == mission["cancel_cleanup_step_id"]
        )
        if cancellation_after is not None
        else 0
    )
    derived = {
        "internal_steps_started": actual_started,
        "internal_steps_completed": actual_completed,
        "automatic_repairs": actual_repairs,
        "tests_passed": actual_tests,
        "cancellation_cleanup_attempts": actual_cancel_cleanup,
    }
    for name, expected in derived.items():
        if metrics[name] != expected:
            errors.append(f"metric {name} does not match recorded attempts")
    actual_runtime = sum(float(item.get("elapsed_seconds", 0)) for item in attempts) + float(
        metrics["resume_elapsed_seconds"]
    )
    if not math.isclose(metrics["runtime_seconds"], actual_runtime, rel_tol=0, abs_tol=1e-9):
        errors.append("metric runtime_seconds does not match recorded step/resume elapsed time")
    if actual_repairs > mission["budgets"]["max_repair_attempts"]:
        errors.append("checkpoint exceeds automatic-repair budget")
    expected_saved_identity = (
        attempts[-1]["repository_identity"]
        if attempts and attempts[-1]["status"] != "RESERVED"
        else (
            attempts[-2]["repository_identity"]
            if len(attempts) > 1 and attempts[-1]["status"] == "RESERVED"
            else mission["baseline"]
        )
    )
    if progress.get("repository_identity") != expected_saved_identity:
        errors.append("checkpoint repository identity does not match the latest resolved attempt")
    return sorted(set(errors))


def _fresh_evidence(root: Path, progress: dict[str, Any]) -> dict[str, str]:
    paths = [item["path"] for item in progress.get("evidence_hashes", [])]
    return _hash_relative_files(root, paths)


def _checkpoint_preflight(
    contract: dict[str, Any],
    progress: dict[str, Any],
    *,
    evidence_root: Path,
    actual_approval_sha256: str,
    writer_id: str,
    additional_exclusions: Iterable[str] = (),
) -> tuple[list[str], dict[str, str], dict[str, str]]:
    errors = validate_contract(contract)
    if errors:
        return [f"invalid mission contract: {item}" for item in errors], {}, {}
    schema_errors = _validate_progress_schema(progress)
    if schema_errors:
        return [f"invalid mission checkpoint schema: {item}" for item in schema_errors], {}, {}
    mission = contract["mission"]
    if progress.get("mission_id") != mission["mission_id"]:
        errors.append("mission_id mismatch")
    if progress.get("contract_sha256") != canonical_sha256(contract):
        errors.append("mission contract hash changed")
    expected_approval = mission["authorization"]["provenance_sha256"]
    if progress.get("approval_provenance_sha256") != expected_approval:
        errors.append("checkpoint approval provenance hash does not match contract")
    if mission["authorization"]["status"] != "AUTHORIZED":
        errors.append(f"mission authorization status is {mission['authorization']['status']}")
    if (
        progress.get("single_writer_id") != mission["single_writer_id"]
        or writer_id != mission["single_writer_id"]
    ):
        errors.append("single-writer identity mismatch")
    try:
        root = evidence_root.resolve(strict=True)
        approval_observed, _ = _hash_relative_file(
            root, mission["authorization"]["provenance_path"], max_bytes=MAX_APPROVAL_BYTES
        )
        if approval_observed != expected_approval or actual_approval_sha256 != approval_observed:
            errors.append("approval provenance source hash changed or does not match contract")
        identity = mission_repository_identity(
            root, contract, progress, additional_exclusions=additional_exclusions
        )
        saved_identity = progress.get("repository_identity", {})
        for key, label in (
            ("repository_root", "repository root"),
            ("branch", "branch"),
            ("head", "HEAD"),
            ("worktree_sha256", "worktree fingerprint"),
            ("fingerprint_mode", "fingerprint mode"),
            ("fingerprint_paths", "fingerprint scope"),
        ):
            if identity.get(key) != saved_identity.get(key):
                errors.append(f"{label} drift since checkpoint")
        evidence = _fresh_evidence(root, progress)
        saved_evidence = {
            item["path"]: item["sha256"] for item in progress.get("evidence_hashes", [])
        }
        for path, digest in saved_evidence.items():
            if evidence.get(path) != digest:
                errors.append(f"checkpoint evidence hash mismatch: {path}")
        unresolved = next(
            (
                item
                for item in progress.get("step_attempts", [])
                if item.get("status") == "RESERVED"
            ),
            None,
        )
        allowed_pending_outputs: set[str] = set()
        if unresolved is not None:
            pending_step = next(
                (step for step in mission["steps"] if step["step_id"] == unresolved["step_id"]),
                None,
            )
            if pending_step is None:
                errors.append(
                    f"checkpoint contains unknown reserved step_id: {unresolved['step_id']}"
                )
            else:
                allowed_pending_outputs = set(
                    _evidence_for_attempt(pending_step, unresolved["attempt"])
                )
        for step in mission["steps"]:
            for path in [*step["expected_evidence"], *step.get("retry_evidence", [])]:
                if (
                    path not in saved_evidence
                    and path not in allowed_pending_outputs
                    and _declared_output_exists(root, path)
                ):
                    errors.append(f"unrecorded declared evidence already exists: {path}")
        cancellation = progress.get("cancellation")
        if cancellation is not None:
            cancel_digest, _ = _hash_relative_file(
                root, cancellation["provenance_path"], max_bytes=MAX_APPROVAL_BYTES
            )
            if cancel_digest != cancellation["provenance_sha256"]:
                errors.append("cancellation approval provenance source hash changed")
        errors.extend(_validate_progress_semantics(contract, progress, evidence, identity))
        return sorted(set(errors)), identity, evidence
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        errors.append(f"could not verify current repository/evidence state: {exc}")
        return sorted(set(errors)), {}, {}


def _evaluate_validated(
    contract: dict[str, Any],
    progress: dict[str, Any],
    identity: dict[str, str],
    evidence: dict[str, str],
    *,
    elapsed_seconds: float,
) -> dict[str, Any]:
    if (
        isinstance(elapsed_seconds, bool)
        or not isinstance(elapsed_seconds, (int, float))
        or not math.isfinite(elapsed_seconds)
        or elapsed_seconds < 0
    ):
        return _decision(
            "FAILED", ["elapsed_seconds must be finite and non-negative"], terminal=True
        )
    mission = contract["mission"]
    metrics = progress["metrics"]
    projected_runtime = metrics["runtime_seconds"] + elapsed_seconds
    if projected_runtime > mission["budgets"]["max_wall_clock_seconds"]:
        return _decision(
            "FAILED",
            ["cumulative wall-clock budget exhausted before next step"],
            terminal=True,
        )
    cancellation = progress.get("cancellation")
    cancel_after = cancellation["requested_after_attempts"] if cancellation is not None else None
    cancel_active = cancel_after is not None and len(progress["step_attempts"]) >= cancel_after
    cancellation_approved_operations = (
        set(cancellation["approved_operations"])
        if cancellation is not None and cancel_active
        else None
    )
    plan = _plan_next(
        contract,
        progress["step_attempts"],
        evidence,
        identity,
        cancellation_active=cancel_active,
        cancellation_approved_operations=cancellation_approved_operations,
        runtime_seconds=projected_runtime,
    )
    if (
        projected_runtime >= mission["budgets"]["max_wall_clock_seconds"]
        and plan["outcome"] == "IN_PROGRESS"
    ):
        return _decision(
            "FAILED",
            ["cumulative wall-clock budget exhausted before next step"],
            terminal=True,
            remaining=plan["remaining_budgets"],
        )
    stored = progress.get("terminal_outcome")
    if stored in {"COMPLETED", "CANCELLED", "FAILED", "BLOCKED"}:
        if plan["outcome"] != stored:
            return _decision(
                "BLOCKED",
                [
                    f"stored terminal status {stored} does not match revalidated "
                    f"outcome {plan['outcome']}"
                ],
                terminal=True,
            )
        return plan
    return plan


def evaluate_checkpoint(
    contract: dict[str, Any],
    progress: dict[str, Any],
    *,
    evidence_root: Path,
    actual_approval_sha256: str,
    writer_id: str,
    elapsed_seconds: float = 0,
) -> dict[str, Any]:
    """Return only the next contract-authorized step or a fail-closed result."""
    errors, identity, evidence = _checkpoint_preflight(
        contract,
        progress,
        evidence_root=evidence_root,
        actual_approval_sha256=actual_approval_sha256,
        writer_id=writer_id,
    )
    if errors:
        return _decision("BLOCKED", errors, terminal=False)
    decision = _evaluate_validated(
        contract, progress, identity, evidence, elapsed_seconds=elapsed_seconds
    )
    if (
        progress.get("terminal_outcome") == "IN_PROGRESS"
        and decision["outcome"] == "IN_PROGRESS"
        and decision["next_step"] is not None
    ):
        expiry_blocker = _authorization_expiry_blocker(
            contract["mission"]["authorization"], _utc_now(), require_expiry=False
        )
        if expiry_blocker is not None:
            return _decision(
                "BLOCKED",
                [expiry_blocker],
                remaining=decision["remaining_budgets"],
            )
    return decision


def _apply_decision(progress: dict[str, Any], decision: dict[str, Any]) -> dict[str, Any]:
    result = copy.deepcopy(progress)
    next_step = decision["next_step"]
    result["next_step_id"] = next_step["step_id"] if next_step else None
    result["open_blockers"] = list(decision["blockers"])
    if decision["terminal"]:
        result["terminal_outcome"] = decision["outcome"]
    else:
        result["terminal_outcome"] = "IN_PROGRESS"
    return result


def initialize_checkpoint(
    contract: dict[str, Any],
    *,
    evidence_root: Path,
    actual_approval_sha256: str,
    writer_id: str,
    updated_at_utc: str,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Create an initial checkpoint only when the live baseline and approval match."""
    errors = validate_contract(contract)
    if errors:
        raise MissionContractError("; ".join(errors))
    mission = contract["mission"]
    if mission["authorization"]["status"] != "AUTHORIZED":
        raise MissionContractError(
            f"mission authorization status is {mission['authorization']['status']}"
        )
    expiry_blocker = _authorization_expiry_blocker(
        mission["authorization"], _utc_now(), require_expiry=True
    )
    if expiry_blocker is not None:
        raise MissionContractError(expiry_blocker)
    if writer_id != mission["single_writer_id"]:
        raise MissionContractError("initial writer does not match mission single_writer_id")
    try:
        root = evidence_root.resolve(strict=True)
        approval_digest, _ = _hash_relative_file(
            root, mission["authorization"]["provenance_path"], max_bytes=MAX_APPROVAL_BYTES
        )
        if (
            approval_digest != mission["authorization"]["provenance_sha256"]
            or actual_approval_sha256 != approval_digest
        ):
            raise MissionContractError(
                "actual approval provenance file hash does not match contract"
            )
        identity = mission_repository_identity(root, contract)
        for step in mission["steps"]:
            for path in [*step["expected_evidence"], *step.get("retry_evidence", [])]:
                if _declared_output_exists(root, path):
                    raise MissionContractError(
                        f"declared evidence output must be absent at mission start: {path}"
                    )
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        raise MissionContractError(
            f"could not verify initial repository/approval state: {exc}"
        ) from exc
    if identity != mission["baseline"]:
        raise MissionContractError("initial repository identity differs from authorized baseline")
    progress: dict[str, Any] = {
        "mission_id": mission["mission_id"],
        "contract_sha256": canonical_sha256(contract),
        "approval_provenance_sha256": approval_digest,
        "repository_identity": copy.deepcopy(identity),
        "single_writer_id": writer_id,
        "step_attempts": [],
        "next_step_id": None,
        "evidence_hashes": [],
        "open_blockers": [],
        "terminal_outcome": "IN_PROGRESS",
        "cancellation": None,
        "metrics": {
            "internal_steps_started": 0,
            "internal_steps_completed": 0,
            "owner_handoffs": 0,
            "unexpected_handoffs": 0,
            "resume_count": 0,
            "automatic_repairs": 0,
            "cancellation_cleanup_attempts": 0,
            "resume_elapsed_seconds": 0.0,
            "runtime_seconds": 0.0,
            "tests_passed": 0,
            "token_usage": "UNKNOWN",
            "owner_attention_seconds": "UNKNOWN",
        },
        "updated_at_utc": updated_at_utc,
    }
    decision = evaluate_checkpoint(
        contract,
        progress,
        evidence_root=root,
        actual_approval_sha256=approval_digest,
        writer_id=writer_id,
    )
    if decision["outcome"] == "BLOCKED" and any(
        blocker.startswith("mission authorization expiry")
        or blocker.startswith("mission authorization expired")
        for blocker in decision["blockers"]
    ):
        raise MissionContractError("; ".join(decision["blockers"]))
    return _apply_decision(progress, decision), decision


def resume_checkpoint(
    contract: dict[str, Any],
    progress: dict[str, Any],
    *,
    evidence_root: Path,
    actual_approval_sha256: str,
    writer_id: str,
    elapsed_seconds: float,
    updated_at_utc: str,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Revalidate every resume precondition and count only an executable resume."""
    decision = evaluate_checkpoint(
        contract,
        progress,
        evidence_root=evidence_root,
        actual_approval_sha256=actual_approval_sha256,
        writer_id=writer_id,
        elapsed_seconds=elapsed_seconds,
    )
    result = _apply_decision(progress, decision)
    if decision["outcome"] == "IN_PROGRESS" and decision["next_step"] is not None:
        result["metrics"]["resume_count"] += 1
        result["metrics"]["runtime_seconds"] += elapsed_seconds
        result["metrics"]["resume_elapsed_seconds"] += elapsed_seconds
        result["updated_at_utc"] = updated_at_utc
    elif (
        progress.get("terminal_outcome") == "IN_PROGRESS"
        and decision["outcome"] == "FAILED"
        and "cumulative wall-clock budget exhausted before next step" in decision["blockers"]
        and not isinstance(elapsed_seconds, bool)
        and isinstance(elapsed_seconds, (int, float))
        and math.isfinite(elapsed_seconds)
        and elapsed_seconds >= 0
    ):
        # Preserve elapsed time when a valid resume reaches the cutoff, so the
        # terminal failure can be revalidated from the persisted checkpoint.
        result["metrics"]["runtime_seconds"] += elapsed_seconds
        result["metrics"]["resume_elapsed_seconds"] += elapsed_seconds
        result["updated_at_utc"] = updated_at_utc
    return result, decision


def reserve_step(
    contract: dict[str, Any],
    progress: dict[str, Any],
    *,
    step_id: str,
    evidence_root: Path,
    actual_approval_sha256: str,
    writer_id: str,
    reserved_at_utc: str,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Persist a consumed attempt before launch; unresolved reservations never rerun."""
    decision = evaluate_checkpoint(
        contract,
        progress,
        evidence_root=evidence_root,
        actual_approval_sha256=actual_approval_sha256,
        writer_id=writer_id,
    )
    planned = decision.get("next_step")
    if decision["outcome"] != "IN_PROGRESS" or planned is None or planned["step_id"] != step_id:
        return _apply_decision(progress, decision), decision
    mission = contract["mission"]
    step = next(item for item in mission["steps"] if item["step_id"] == step_id)
    result = copy.deepcopy(progress)
    expiry_blocker = _authorization_expiry_blocker(
        mission["authorization"], _utc_now(), require_expiry=False
    )
    if expiry_blocker is not None:
        blocked = _decision("BLOCKED", [expiry_blocker], remaining=decision["remaining_budgets"])
        return _apply_decision(progress, blocked), blocked
    result["step_attempts"].append(
        {"step_id": step_id, "attempt": planned["attempt"], "status": "RESERVED", "evidence": []}
    )
    result["metrics"]["internal_steps_started"] += 1
    if step.get("kind") == "REPAIR":
        result["metrics"]["automatic_repairs"] += 1
    if result.get("cancellation") is not None:
        result["metrics"]["cancellation_cleanup_attempts"] += 1
        result["step_attempts"][-1]["cancellation_cleanup"] = True
    result["next_step_id"] = None
    result["updated_at_utc"] = reserved_at_utc
    waiting = _decision(
        "BLOCKED",
        [
            f"step {step_id} attempt {planned['attempt']} is consumed and must "
            "be resolved; do not rerun it"
        ],
    )
    return _apply_decision(result, waiting), waiting


def record_step_result(
    contract: dict[str, Any],
    progress: dict[str, Any],
    *,
    step_id: str,
    attempt_number: int,
    status: str,
    evidence_paths: list[str],
    evidence_root: Path,
    actual_approval_sha256: str,
    writer_id: str,
    updated_at_utc: str,
    reason: str | None = None,
    elapsed_seconds: float = 0,
    tests_passed: int = 0,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Resolve one consumed attempt using fresh file hashes and immutable paths."""
    result = copy.deepcopy(progress)
    step = next(
        (
            item
            for item in contract.get("mission", {}).get("steps", [])
            if item.get("step_id") == step_id
        ),
        None,
    )
    if step is None:
        return result, _decision("BLOCKED", [f"unknown step_id: {step_id}"])
    errors, current_identity, existing_evidence = _checkpoint_preflight(
        contract,
        progress,
        evidence_root=evidence_root,
        actual_approval_sha256=actual_approval_sha256,
        writer_id=writer_id,
    )
    # A reserved operation may change files or commit, so the old worktree hash
    # is expected to differ. Root, branch, approval, evidence, and replay still
    # have to validate before its result can be recorded.
    drift = [
        item
        for item in errors
        if "worktree fingerprint drift" not in item and "HEAD drift" not in item
    ]
    if drift:
        return result, _decision("BLOCKED", drift)
    previous_identity = progress.get("repository_identity", {})
    if current_identity.get("repository_root") != previous_identity.get("repository_root"):
        return result, _decision("BLOCKED", ["repository root changed while step was consumed"])
    if current_identity.get("branch") != previous_identity.get("branch"):
        return result, _decision("BLOCKED", ["branch changed while step was consumed"])
    if (
        current_identity.get("head") != previous_identity.get("head")
        and "git_commit" not in step["operations"]
    ):
        return result, _decision(
            "BLOCKED", ["HEAD changed without an explicitly authorized git_commit operation"]
        )
    if status not in {"VERIFIED", "FAILED"}:
        return result, _decision("BLOCKED", ["result status must be VERIFIED or FAILED"])
    if (
        isinstance(elapsed_seconds, bool)
        or not isinstance(elapsed_seconds, (int, float))
        or not math.isfinite(elapsed_seconds)
        or elapsed_seconds < 0
    ):
        return result, _decision("BLOCKED", ["elapsed_seconds must be finite and non-negative"])
    if isinstance(tests_passed, bool) or not isinstance(tests_passed, int) or tests_passed < 0:
        return result, _decision("BLOCKED", ["tests_passed must be a non-negative integer"])
    attempts = result.get("step_attempts", [])
    if (
        not attempts
        or attempts[-1].get("step_id") != step_id
        or attempts[-1].get("attempt") != attempt_number
        or attempts[-1].get("status") != "RESERVED"
    ):
        return result, _decision(
            "BLOCKED",
            [
                f"no final unresolved reservation for {step_id} attempt {attempt_number}; "
                "never synthesize a result"
            ],
        )
    if status == "FAILED" and not reason:
        return result, _decision("BLOCKED", ["failed step result must preserve a reason"])
    if not evidence_paths:
        return result, _decision(
            "BLOCKED", ["step result must preserve at least one evidence file"]
        )
    if len(set(evidence_paths)) != len(evidence_paths):
        return result, _decision("BLOCKED", ["step result repeats an evidence path"])
    attempt_expected = set(_evidence_for_attempt(step, attempt_number))
    if not set(evidence_paths).issubset(attempt_expected):
        return result, _decision(
            "BLOCKED", ["step result includes evidence outside its declared paths"]
        )
    if status == "VERIFIED" and not attempt_expected.issubset(set(evidence_paths)):
        missing = sorted(attempt_expected - set(evidence_paths))
        return result, _decision(
            "BLOCKED", [f"verified result is missing expected evidence: {', '.join(missing)}"]
        )
    try:
        fresh_new = _hash_relative_files(evidence_root.resolve(strict=True), evidence_paths)
    except (OSError, ValueError) as exc:
        return result, _decision("BLOCKED", [f"could not hash result evidence: {exc}"])
    old_hashes = {item["path"]: item["sha256"] for item in progress["evidence_hashes"]}
    for path, digest in fresh_new.items():
        if path in old_hashes and old_hashes[path] != digest:
            return result, _decision(
                "BLOCKED", [f"evidence path was mutated after capture: {path}"]
            )

    attempt = attempts[-1]
    attempt["status"] = status
    attempt["repository_identity"] = current_identity
    attempt["evidence"] = [
        {"path": path, "sha256": digest} for path, digest in sorted(fresh_new.items())
    ]
    attempt["tests_passed"] = tests_passed
    attempt["elapsed_seconds"] = float(elapsed_seconds)
    if status == "FAILED":
        attempt["reason"] = reason or "unspecified failure"
    known = dict(old_hashes)
    known.update(fresh_new)
    result["evidence_hashes"] = [
        {"path": path, "sha256": digest} for path, digest in sorted(known.items())
    ]
    result["repository_identity"] = current_identity
    result["metrics"]["runtime_seconds"] += float(elapsed_seconds)
    result["metrics"]["tests_passed"] += tests_passed
    if status == "VERIFIED":
        predicates = _predicate_results(contract["mission"], attempts, known, current_identity)
        unsatisfied = [
            predicate_id for predicate_id in step["exit_predicates"] if not predicates[predicate_id]
        ]
        if unsatisfied:
            attempt["status"] = "FAILED"
            attempt["reason"] = "step exit predicates are false: " + ", ".join(unsatisfied)
            status = "FAILED"
    if status == "VERIFIED":
        result["metrics"]["internal_steps_completed"] += 1
    if (
        result.get("cancellation") is not None
        and step_id == result["cancellation"]["cleanup_step_id"]
    ):
        result["cancellation"]["cleanup_status"] = "VERIFIED" if status == "VERIFIED" else "FAILED"
    result["updated_at_utc"] = updated_at_utc
    decision = evaluate_checkpoint(
        contract,
        result,
        evidence_root=evidence_root,
        actual_approval_sha256=actual_approval_sha256,
        writer_id=writer_id,
    )
    result = _apply_decision(result, decision)
    return result, decision


def request_cancellation(
    contract: dict[str, Any],
    progress: dict[str, Any],
    *,
    owner_approval: dict[str, Any] | None,
    actual_cancellation_approval_sha256: str | None,
    evidence_root: Path,
    actual_approval_sha256: str,
    writer_id: str,
    updated_at_utc: str,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Record separate owner approval and schedule only the predeclared cleanup."""
    if not owner_approval:
        decision = _decision("BLOCKED", ["explicit cancellation owner approval is required"])
        return _apply_decision(progress, decision), decision
    approval_path = owner_approval.get("provenance_path")
    if not isinstance(approval_path, str):
        decision = _decision("BLOCKED", ["cancellation approval provenance path is invalid"])
        return _apply_decision(progress, decision), decision
    try:
        safe_approval_path = _safe_relative_path(approval_path)
    except (TypeError, ValueError):
        decision = _decision("BLOCKED", ["cancellation approval provenance path is invalid"])
        return _apply_decision(progress, decision), decision
    errors, identity, evidence = _checkpoint_preflight(
        contract,
        progress,
        evidence_root=evidence_root,
        actual_approval_sha256=actual_approval_sha256,
        writer_id=writer_id,
        additional_exclusions=[safe_approval_path],
    )
    if errors:
        decision = _decision("BLOCKED", errors)
        return _apply_decision(progress, decision), decision
    if (
        progress.get("terminal_outcome") in {"COMPLETED", "FAILED", "CANCELLED"}
        or progress.get("cancellation") is not None
    ):
        decision = _decision(
            "BLOCKED",
            ["cannot cancel a completed, failed, or already-cancelled mission"],
            terminal=True,
        )
        return _apply_decision(progress, decision), decision
    if any(item["status"] == "RESERVED" for item in progress.get("step_attempts", [])):
        decision = _decision(
            "BLOCKED", ["resolve consumed step before cancellation; do not rerun it"]
        )
        return _apply_decision(progress, decision), decision
    mission = contract["mission"]
    cleanup = next(
        step for step in mission["steps"] if step["step_id"] == mission["cancel_cleanup_step_id"]
    )
    if any(item["step_id"] == cleanup["step_id"] for item in progress["step_attempts"]):
        decision = _decision(
            "BLOCKED", ["cancellation cannot replay a cleanup step already consumed"]
        )
        return _apply_decision(progress, decision), decision
    metrics = progress["metrics"]
    if metrics["internal_steps_started"] >= mission["budgets"]["max_internal_steps"]:
        decision = _decision(
            "FAILED", ["internal-step budget exhausted before cancellation cleanup"], terminal=True
        )
        return _apply_decision(progress, decision), decision
    if metrics["runtime_seconds"] >= mission["budgets"]["max_wall_clock_seconds"]:
        decision = _decision(
            "FAILED", ["wall-clock budget exhausted before cancellation cleanup"], terminal=True
        )
        return _apply_decision(progress, decision), decision

    normal_plan = _plan_next(
        contract,
        progress["step_attempts"],
        evidence,
        identity,
        cancellation_active=False,
    )
    if normal_plan["outcome"] not in {"IN_PROGRESS", "BLOCKED"}:
        decision = _decision(
            "BLOCKED", [f"cancellation is unavailable after {normal_plan['outcome']} mission state"]
        )
        return _apply_decision(progress, decision), decision

    required = {
        "approved_by",
        "approval_id",
        "provenance_reference",
        "provenance_path",
        "provenance_sha256",
        "approved_operations",
    }
    if not required.issubset(owner_approval):
        decision = _decision("BLOCKED", ["cancellation approval record is incomplete"])
        return _apply_decision(progress, decision), decision
    if not all(
        isinstance(owner_approval[name], str) and owner_approval[name]
        for name in ("approved_by", "approval_id", "provenance_reference")
    ):
        decision = _decision(
            "BLOCKED", ["cancellation approval identity fields must be non-empty strings"]
        )
        return _apply_decision(progress, decision), decision
    if owner_approval["provenance_path"] != safe_approval_path:
        decision = _decision(
            "BLOCKED", ["cancellation approval provenance path changed during validation"]
        )
        return _apply_decision(progress, decision), decision
    approval_digest = owner_approval["provenance_sha256"]
    if not isinstance(approval_digest, str) or not SHA256_RE.fullmatch(approval_digest):
        decision = _decision(
            "BLOCKED", ["cancellation approval provenance is not a SHA-256 digest"]
        )
        return _apply_decision(progress, decision), decision
    try:
        observed, _ = _hash_relative_file(
            evidence_root.resolve(strict=True), safe_approval_path, max_bytes=MAX_APPROVAL_BYTES
        )
    except (OSError, ValueError) as exc:
        decision = _decision(
            "BLOCKED", [f"could not verify cancellation approval provenance: {exc}"]
        )
        return _apply_decision(progress, decision), decision
    if observed != approval_digest or actual_cancellation_approval_sha256 != observed:
        decision = _decision("BLOCKED", ["cancellation approval provenance hash mismatch"])
        return _apply_decision(progress, decision), decision
    approved_operations = owner_approval["approved_operations"]
    if not isinstance(approved_operations, list) or any(
        not isinstance(item, str) for item in approved_operations
    ):
        decision = _decision(
            "BLOCKED", ["cancellation approved_operations must be a list of operation names"]
        )
        return _apply_decision(progress, decision), decision
    if len(approved_operations) != len(set(approved_operations)) or set(approved_operations) != set(
        cleanup["operations"]
    ):
        decision = _decision(
            "BLOCKED", ["cancellation approval must exactly match declared cleanup operations"]
        )
        return _apply_decision(progress, decision), decision

    result = copy.deepcopy(progress)
    result["cancellation"] = {
        "approved_by": owner_approval["approved_by"],
        "approval_id": owner_approval["approval_id"],
        "provenance_reference": owner_approval["provenance_reference"],
        "provenance_path": safe_approval_path,
        "provenance_sha256": observed,
        "approved_operations": sorted(approved_operations),
        "evidence_preserved": True,
        "cleanup_step_id": mission["cancel_cleanup_step_id"],
        "cleanup_status": "PENDING",
        "requested_after_attempts": len(progress["step_attempts"]),
    }
    result["terminal_outcome"] = "IN_PROGRESS"
    result["repository_identity"] = identity
    result["updated_at_utc"] = updated_at_utc
    decision = evaluate_checkpoint(
        contract,
        result,
        evidence_root=evidence_root,
        actual_approval_sha256=actual_approval_sha256,
        writer_id=writer_id,
    )
    return _apply_decision(result, decision), decision


def record_owner_handoff(progress: dict[str, Any], *, unexpected: bool = False) -> dict[str, Any]:
    """Record a real human handoff; routine continuation is not a handoff."""
    result = copy.deepcopy(progress)
    result["metrics"]["owner_handoffs"] += 1
    if unexpected:
        result["metrics"]["unexpected_handoffs"] += 1
    return result
