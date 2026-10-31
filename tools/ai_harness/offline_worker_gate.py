"""Deterministic preflight gate for a single offline OV1 mission contract.

This module does not execute a task, authenticate owner approval, launch an
LLM, or provide a filesystem/network sandbox. A positive result means only
that the declared contract may proceed to a separate human preflight review.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from tools.ai_harness.mission_workflow import validate_contract

ROOT = Path(__file__).resolve().parents[2]
MAX_CONTRACT_BYTES = 1024 * 1024
MAX_WALL_CLOCK_SECONDS = 900
MAX_REPAIR_ATTEMPTS = 1
RUNTIME_RELATIVE_PATH = Path("data/evidence/runtime")
GATE_RUNTIME_NAME = "offline_worker_gate"
REPORT_DIRECTORY_NAME = "reports"
DISABLE_MARKER_NAME = "offline-worker.disabled"
OFFLINE_OPERATION_ALLOWLIST = frozenset(
    {
        "inspect_repository",
        "run_offline_tests",
        "write_task_owned_files",
        "write_task_evidence",
        "update_task_continuity",
        "verify_integrity_manifest",
    }
)


def _utc_now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def _sha256(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


def _base_report() -> dict[str, Any]:
    return {
        "schema": "ov1.offline_worker_gate.v1",
        "run_id": str(uuid.uuid4()),
        "recorded_at_utc": _utc_now(),
        "timestamp_source": "local host wall clock; independent UTC error bound UNKNOWN",
        "status": "BLOCKED",
        "task_id": None,
        "mission_id": None,
        "contract_path": None,
        "contract_sha256": None,
        "approval_provenance_hash_matches": None,
        "owner_approval_authenticated": False,
        "execution_started": False,
        "llm_invoked": False,
        "report_kind": "GATE_REPORT_NOT_EXECUTION_CHECKPOINT",
        "limits": {
            "max_tasks_per_run": 1,
            "max_wall_clock_seconds": MAX_WALL_CLOCK_SECONDS,
            "max_repair_attempts": MAX_REPAIR_ATTEMPTS,
            "max_agent_turns": "UNSUPPORTED_NOT_ENFORCED",
            "max_heavy_concurrency": 1,
        },
        "runtime_enforcement": {
            "task_execution": "NOT_IMPLEMENTED",
            "filesystem_sandbox": "UNSUPPORTED",
            "network_deny": "UNSUPPORTED",
            "wall_clock_termination": "UNSUPPORTED",
            "agent_turn_limit": "UNSUPPORTED",
            "global_heavy_lock": "UNSUPPORTED",
            "native_scheduler_pause_stops_active_run": "UNKNOWN",
        },
        "blockers": [],
    }


def _blocked(report: dict[str, Any], reason: str) -> dict[str, Any]:
    report["status"] = "BLOCKED"
    report["blockers"].append(reason)
    return report


def _inside(root: Path, candidate: Path) -> bool:
    try:
        candidate.resolve(strict=True).relative_to(root.resolve(strict=True))
    except (OSError, ValueError):
        return False
    return True


def _is_reparse_point(path: Path) -> bool:
    """Treat symbolic links and Windows junctions as unsafe output components."""
    try:
        is_junction = getattr(path, "is_junction", lambda: False)
        return path.is_symlink() or bool(is_junction())
    except OSError:
        return True


def _ensure_directory_chain(root: Path, parts: tuple[str, ...]) -> Path:
    """Create a repository-local directory chain without following reparse points."""
    resolved_root = root.resolve(strict=True)
    if not resolved_root.is_dir():
        raise NotADirectoryError(resolved_root)

    current = resolved_root
    for part in parts:
        current = current / part
        if _is_reparse_point(current):
            raise OSError(f"task runtime path contains a symlink or junction: {current}")
        if not current.exists():
            current.mkdir()
        if not current.is_dir() or _is_reparse_point(current):
            raise OSError(f"task runtime path is not a plain directory: {current}")
        if not _inside(resolved_root, current):
            raise OSError(f"task runtime path resolves outside the repository: {current}")
    return current


def _runtime_directory(repo_root: Path) -> Path:
    root = repo_root.resolve(strict=True)
    return _ensure_directory_chain(
        root,
        (*RUNTIME_RELATIVE_PATH.parts, GATE_RUNTIME_NAME),
    )


def _reports_directory(repo_root: Path) -> Path:
    runtime = _runtime_directory(repo_root)
    reports = runtime / REPORT_DIRECTORY_NAME
    if _is_reparse_point(reports):
        raise OSError(f"task report directory is a symlink or junction: {reports}")
    if not reports.exists():
        reports.mkdir()
    if not reports.is_dir() or _is_reparse_point(reports):
        raise OSError(f"task report path is not a plain directory: {reports}")
    if not _inside(repo_root.resolve(strict=True), reports):
        raise OSError(f"task report directory resolves outside the repository: {reports}")
    return reports


def _fixed_disable_marker(repo_root: Path) -> Path:
    return repo_root.resolve(strict=True) / RUNTIME_RELATIVE_PATH / DISABLE_MARKER_NAME


def _disable_marker_is_present(repo_root: Path) -> bool:
    """Fail closed if the fixed disable path is redirected or malformed."""
    root = repo_root.resolve(strict=True)
    current = root
    for part in RUNTIME_RELATIVE_PATH.parts:
        current = current / part
        if _is_reparse_point(current):
            return True
        if not current.exists():
            return False
        if not current.is_dir():
            return True
    marker = current / DISABLE_MARKER_NAME
    return _is_reparse_point(marker) or marker.exists()


def _validated_report_path(repo_root: Path, requested: Path) -> Path:
    """Require a new JSON report directly inside the fixed task-owned directory."""
    reports = _reports_directory(repo_root)
    if not requested.is_absolute():
        raise ValueError("report path must be absolute and inside the task report directory")
    candidate = Path(os.path.abspath(requested))
    if candidate.suffix.lower() != ".json":
        raise ValueError("report path must use a .json extension")
    if os.path.normcase(str(candidate.parent)) != os.path.normcase(str(reports)):
        raise ValueError("report path must be directly inside the task report directory")
    if _is_reparse_point(candidate):
        raise ValueError("report destination must not be a symlink or junction")
    if candidate.exists():
        raise FileExistsError(f"refusing to replace existing report: {candidate}")
    return candidate


def _git_value(root: Path, *args: str) -> str | None:
    try:
        result = subprocess.run(
            ["git", "-C", str(root), *args],
            capture_output=True,
            check=True,
            text=True,
            timeout=5,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return result.stdout.strip()


def evaluate_candidate(
    contract_path: Path | None,
    *,
    repo_root: Path = ROOT,
    disabled_marker: Path | None = None,
) -> dict[str, Any]:
    """Classify one explicit contract without executing any declared operation."""
    report = _base_report()
    root = repo_root.resolve()
    if disabled_marker is not None and disabled_marker.exists():
        report["status"] = "DISABLED"
        report["blockers"].append("offline worker gate disable marker is present")
        return report

    if contract_path is None:
        report["status"] = "IDLE"
        return report

    path = contract_path
    report["contract_path"] = str(path)
    if not path.exists():
        return _blocked(report, "task contract input is missing")
    if not path.is_file() or not _inside(root, path):
        return _blocked(report, "task contract must be a regular file inside this repository")

    try:
        if path.stat().st_size > MAX_CONTRACT_BYTES:
            return _blocked(report, "task contract exceeds the 1 MiB input limit")
        raw = path.read_bytes()
    except OSError as exc:
        return _blocked(report, f"task contract could not be read: {type(exc).__name__}")

    report["contract_sha256"] = _sha256(raw)
    try:
        contract = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return _blocked(report, "task contract is not valid UTF-8 JSON")
    if not isinstance(contract, dict):
        return _blocked(report, "task contract root must be a JSON object")

    report["task_id"] = contract.get("task_id")
    mission = contract.get("mission")
    if not isinstance(mission, dict):
        return _blocked(report, "bounded mission contract is required")
    report["mission_id"] = mission.get("mission_id")

    validation_errors = validate_contract(contract)
    if validation_errors:
        report["blockers"].extend(validation_errors)
        return report

    mission_id = str(mission["mission_id"])
    task_id = str(contract["task_id"])
    if "M041" in mission_id.upper() or "M041" in task_id.upper():
        return _blocked(report, "M041 is permanently excluded from unattended work")

    authorization = mission["authorization"]
    if authorization["status"] != "AUTHORIZED":
        return _blocked(report, "mission authorization status is not AUTHORIZED")

    provenance_path = root / authorization["provenance_path"]
    if not _inside(root, provenance_path) or not provenance_path.is_file():
        return _blocked(report, "approval provenance input is missing or outside the repository")
    try:
        if provenance_path.stat().st_size > MAX_CONTRACT_BYTES:
            return _blocked(report, "approval provenance input exceeds the 1 MiB limit")
        provenance_bytes = provenance_path.read_bytes()
    except OSError as exc:
        return _blocked(report, f"approval provenance could not be read: {type(exc).__name__}")
    provenance_matches = _sha256(provenance_bytes) == authorization["provenance_sha256"]
    report["approval_provenance_hash_matches"] = provenance_matches
    if not provenance_matches:
        return _blocked(report, "approval provenance hash does not match the contract")

    operation_names = set(mission["authorized_operations"])
    operation_names.update(authorization["approved_operations"])
    operation_names.update(mission["cancellation_cleanup_operations"])
    for step in mission["steps"]:
        operation_names.update(step["operations"])
    disallowed = sorted(operation_names - OFFLINE_OPERATION_ALLOWLIST)
    if disallowed:
        return _blocked(report, f"declared operation(s) are not allowlisted: {disallowed}")

    budgets = mission["budgets"]
    if budgets["max_wall_clock_seconds"] > MAX_WALL_CLOCK_SECONDS:
        return _blocked(report, "declared wall-clock budget exceeds 900 seconds")
    if budgets["max_repair_attempts"] > MAX_REPAIR_ATTEMPTS:
        return _blocked(report, "declared repair budget exceeds one attempt")
    if budgets["max_heavy_concurrency"] != 1:
        return _blocked(report, "declared heavy concurrency must equal one")

    baseline_root = Path(mission["baseline"]["repository_root"]).resolve()
    if os.path.normcase(str(baseline_root)) != os.path.normcase(str(root)):
        return _blocked(report, "mission baseline belongs to a different repository")
    actual_head = _git_value(root, "rev-parse", "HEAD")
    actual_branch = _git_value(root, "branch", "--show-current")
    if actual_head is None or actual_branch is None:
        return _blocked(report, "repository identity could not be read from Git")
    if mission["baseline"]["head"] != actual_head:
        return _blocked(report, "mission baseline HEAD does not match the current checkout")
    if mission["baseline"]["branch"] != actual_branch:
        return _blocked(report, "mission baseline branch does not match the current checkout")

    report["status"] = "PREFLIGHT_ELIGIBLE"
    report["limits"]["declared_wall_clock_seconds"] = budgets["max_wall_clock_seconds"]
    report["limits"]["declared_repair_attempts"] = budgets["max_repair_attempts"]
    report["approval_status_claim"] = authorization["status"]
    report["approval_provenance_reference"] = authorization["provenance_reference"]
    report["limitations"] = [
        "Hash matching proves file integrity, not owner identity or approval authenticity.",
        "PREFLIGHT_ELIGIBLE is not execution authority; execution_started remains false.",
        "Free-form task text and allowed-file scope are not enforced as a sandbox.",
        "Contract validation does not enforce network denial or stop a running agent "
        "at its budget.",
        "The existing mission workflow checkpoint must be revalidated before any "
        "separately authorized step.",
    ]
    return report


@contextmanager
def _gate_lock(repo_root: Path) -> Iterator[bool]:
    """Acquire the fixed repository-local lock used by cooperating gate processes."""
    path = _runtime_directory(repo_root) / "gate.lock"
    if _is_reparse_point(path):
        raise OSError(f"gate lock must not be a symlink or junction: {path}")
    if path.exists():
        lock_stat = path.stat()
        if not path.is_file() or lock_stat.st_size > 1 or lock_stat.st_nlink != 1:
            raise OSError(f"gate lock is not a valid task-owned lock file: {path}")
    with path.open("a+b") as stream:
        if _is_reparse_point(path):
            raise OSError(f"gate lock became a symlink or junction: {path}")
        stream.seek(0, os.SEEK_END)
        if stream.tell() == 0:
            stream.write(b"0")
            stream.flush()
            os.fsync(stream.fileno())
        stream.seek(0)
        acquired = False
        try:
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            acquired = True
        except (ImportError, OSError):
            yield False
            return
        try:
            yield True
        finally:
            if acquired:
                stream.seek(0)
                if os.name == "nt":
                    msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    fcntl.flock(stream.fileno(), fcntl.LOCK_UN)


def _write_report(path: Path, report: dict[str, Any], *, repo_root: Path) -> None:
    """Atomically create a new task-owned JSON report without replacing files."""
    path = _validated_report_path(repo_root, path)
    payload = json.dumps(report, ensure_ascii=False, sort_keys=True, indent=2) + "\n"
    temp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            newline="\n",
            dir=path.parent,
            prefix=f".{path.name}.",
            suffix=".tmp",
            delete=False,
        ) as stream:
            temp_path = Path(stream.name)
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        # A same-directory hard link atomically claims a previously absent name.
        # Unlike os.replace(), it cannot overwrite an existing evidence artifact.
        os.link(temp_path, path)
    finally:
        if temp_path is not None and temp_path.exists():
            temp_path.unlink()


def _run_once(
    contract_path: Path | None,
    report_path: Path | None = None,
    *,
    repo_root: Path,
    evaluator: Callable[..., dict[str, Any]] = evaluate_candidate,
) -> dict[str, Any]:
    """Run one gate decision and retain a report, including controlled interruption."""
    root = repo_root.resolve(strict=True)
    try:
        if _disable_marker_is_present(root):
            report = _base_report()
            report["status"] = "DISABLED"
            report["blockers"].append("offline worker gate disable marker is present or unsafe")
        else:
            with _gate_lock(root) as acquired:
                if not acquired:
                    report = _base_report()
                    report["status"] = "DUPLICATE_GATE_SKIPPED"
                    report["blockers"].append(
                        "another cooperating gate process holds the local lock"
                    )
                else:
                    report = evaluator(
                        contract_path, repo_root=root, disabled_marker=_fixed_disable_marker(root)
                    )
    except KeyboardInterrupt:
        report = _base_report()
        report["status"] = "INTERRUPTED"
        report["blockers"].append(
            "gate evaluation was interrupted; this report is not a task execution checkpoint"
        )
    requested_path = report_path or (
        _reports_directory(root) / f"offline-worker-gate-{report['run_id']}.json"
    )
    durable_path = _validated_report_path(root, requested_path)
    report["report_path"] = str(durable_path)
    _write_report(durable_path, report, repo_root=root)
    return report


def run_once(
    contract_path: Path | None,
    report_path: Path | None = None,
    *,
    evaluator: Callable[..., dict[str, Any]] = evaluate_candidate,
) -> dict[str, Any]:
    """Run one gate decision rooted at this installed M15 checkout."""
    return _run_once(contract_path, report_path, repo_root=ROOT, evaluator=evaluator)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--contract", type=Path, help="one explicit bounded task contract")
    parser.add_argument(
        "--report",
        type=Path,
        help="new JSON report directly inside the fixed task-owned runtime report directory",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        report = run_once(
            args.contract,
            args.report,
        )
    except (OSError, ValueError) as exc:
        print(f"gate report could not be persisted: {type(exc).__name__}", file=sys.stderr)
        return 2
    print(json.dumps(report, ensure_ascii=False, sort_keys=True))
    return 0 if report["status"] in {"IDLE", "PREFLIGHT_ELIGIBLE", "DUPLICATE_GATE_SKIPPED"} else 2


if __name__ == "__main__":
    raise SystemExit(main())
