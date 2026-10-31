"""Execute the bounded OV1 Tardis source-access recovery mission.

The entry points are mission-specific. Each public GET is tied to a durable
mission-workflow reservation before the HTTPS transport is invoked.
"""

from __future__ import annotations

import argparse
import ctypes
import datetime as dt
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT))

from ov1.market import tardis_recovery as capture  # noqa: E402
from tools.ai_harness import mission_workflow as workflow  # noqa: E402

MISSION_ID = "OV1_TARDIS_SOURCE_ACCESS_RECOVERY_002"
CONTRACT_PATH = ROOT / f".ai/generated/{MISSION_ID}_MISSION_CONTRACT.json"
CHECKPOINT_PATH = ROOT / f".ai/generated/{MISSION_ID}_CHECKPOINT.json"
APPROVAL_PATH = ROOT / f".ai/generated/{MISSION_ID}_OWNER_AUTHORIZATION.txt"
EVIDENCE_DIR = ROOT / "evidence/OV1-001" / MISSION_ID
GENERATED_DIR = ROOT / ".ai/generated"
MAX_NEW_DISK_BYTES = 512 * 1024 * 1024
MAX_WORKING_MEMORY_BYTES = 1024 * 1024 * 1024
MAX_DATASET_REQUESTS = 2


class MissionRunError(RuntimeError):
    """Raised when the current checkpoint does not authorize the requested step."""


def _utc_now() -> str:
    return dt.datetime.now(dt.UTC).isoformat(timespec="microseconds").replace("+00:00", "Z")


def _read_json(path: Path) -> dict[str, Any]:
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise MissionRunError(f"expected JSON object in {path}")
    return value


def _atomic_replace_json(path: Path, value: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    encoded = (json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode(
        "utf-8"
    )
    with temporary.open("xb") as stream:
        stream.write(encoded)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temporary, path)


def _atomic_create_json(path: Path, value: dict[str, Any]) -> None:
    encoded = (json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode(
        "utf-8"
    )
    capture._atomic_create(path, encoded)


def _mission_context() -> tuple[dict[str, Any], dict[str, Any], str]:
    contract = _read_json(CONTRACT_PATH)
    checkpoint = _read_json(CHECKPOINT_PATH)
    approval_hash = hashlib.sha256(APPROVAL_PATH.read_bytes()).hexdigest()
    if approval_hash != contract["mission"]["authorization"]["provenance_sha256"]:
        raise MissionRunError("owner authorization provenance hash changed")
    return contract, checkpoint, approval_hash


def _reserve(step_id: str) -> tuple[dict[str, Any], dict[str, Any], int, str]:
    contract, progress, approval_hash = _mission_context()
    progress, decision = workflow.reserve_step(
        contract,
        progress,
        step_id=step_id,
        evidence_root=ROOT,
        actual_approval_sha256=approval_hash,
        writer_id="primary-luna",
        reserved_at_utc=_utc_now(),
    )
    latest = progress["step_attempts"][-1] if progress["step_attempts"] else None
    if not latest or latest.get("step_id") != step_id or latest.get("status") != "RESERVED":
        raise MissionRunError(f"mission workflow did not reserve {step_id}: {decision}")
    _atomic_replace_json(CHECKPOINT_PATH, progress)
    return contract, progress, int(latest["attempt"]), approval_hash


def _record(
    contract: dict[str, Any],
    progress: dict[str, Any],
    approval_hash: str,
    *,
    step_id: str,
    attempt: int,
    status: str,
    evidence_paths: list[str],
    reason: str | None = None,
    elapsed_seconds: float = 0,
    tests_passed: int = 0,
) -> dict[str, Any]:
    updated, decision = workflow.record_step_result(
        contract,
        progress,
        step_id=step_id,
        attempt_number=attempt,
        status=status,
        evidence_paths=evidence_paths,
        evidence_root=ROOT,
        actual_approval_sha256=approval_hash,
        writer_id="primary-luna",
        updated_at_utc=_utc_now(),
        reason=reason,
        elapsed_seconds=elapsed_seconds,
        tests_passed=tests_passed,
    )
    _atomic_replace_json(CHECKPOINT_PATH, updated)
    if decision["outcome"] == "BLOCKED" and not decision.get("next_step"):
        raise MissionRunError(f"checkpoint result is blocked: {decision['blockers']}")
    return decision


def _relative(path: Path) -> str:
    return path.resolve().relative_to(ROOT.resolve()).as_posix()


def _reservation_path(kind: str, attempt: int) -> Path:
    return GENERATED_DIR / f"{MISSION_ID}_{kind.upper()}_ATTEMPT_{attempt}_RESERVATION.json"


def _write_attempt_reservation(
    *, step_id: str, attempt: int, attempt_id: str, request: capture.RequestIdentity
) -> Path:
    path = _reservation_path(step_id, attempt)
    _atomic_create_json(
        path,
        {
            "mission_id": MISSION_ID,
            "step_id": step_id,
            "step_attempt": attempt,
            "attempt_id": attempt_id,
            "request_method": request.method,
            "request_url": request.url,
            "request_kind": request.kind,
            "authentication": False,
            "timeout_seconds": capture.REQUEST_TIMEOUT_SECONDS,
            "retry_limit": 0,
            "redirect_limit": 0,
            "network_attempt_budget_consumed_on_reservation": True,
            "reserved_at_utc": _utc_now(),
        },
    )
    return path


def _checkpoint_reservation_check(
    step_id: str, attempt: int, reservation_path: Path
) -> Callable[[capture.RequestIdentity], None]:
    expected_relative = _relative(reservation_path)

    def check(request: capture.RequestIdentity) -> None:
        current = _read_json(CHECKPOINT_PATH)
        matching = [
            item
            for item in current.get("step_attempts", [])
            if item.get("step_id") == step_id and item.get("attempt") == attempt
        ]
        if not matching or matching[-1].get("status") != "RESERVED":
            raise MissionRunError("HTTP transport has no unresolved durable mission reservation")
        saved = _read_json(reservation_path)
        if saved.get("attempt_id") != request.attempt_id:
            raise MissionRunError("unique request attempt identity changed before transport")
        if saved.get("request_url") != request.url or saved.get("request_method") != request.method:
            raise MissionRunError("request identity differs from the durable reservation")
        if saved.get("authentication") is not False or expected_relative == "":
            raise MissionRunError("request reservation is invalid")

    return check


def _expected_paths(step_id: str, attempt: int) -> list[str]:
    contract, _, _ = _mission_context()
    step = next(item for item in contract["mission"]["steps"] if item["step_id"] == step_id)
    if attempt > 1:
        retry_paths: list[str] = step.get("retry_evidence", [])
        return retry_paths
    expected_paths: list[str] = step["expected_evidence"]
    return expected_paths


def _run_command(argv: list[str]) -> dict[str, Any]:
    result = subprocess.run(argv, cwd=ROOT, capture_output=True, text=True, timeout=300)
    output = (result.stdout + "\n" + result.stderr).strip()
    count_match = re.search(r"(\d+) passed", output)
    return {
        "argv": [str(item) for item in argv],
        "exit_code": result.returncode,
        "tests_passed": int(count_match.group(1)) if count_match else 0,
        "output_tail": output[-1600:],
    }


class _FakeResponse:
    def __init__(self, status: int, headers: dict[str, str], body: bytes):
        self.status = status
        self.headers = headers
        self._body = body
        self.closed = False

    def read(self, size: int = -1) -> bytes:
        if not self._body:
            return b""
        if size < 0:
            size = len(self._body)
        chunk, self._body = self._body[:size], self._body[size:]
        return chunk

    def close(self) -> None:
        self.closed = True


def preflight_evidence() -> int:
    """Write the initial verified baseline and the two recovered root causes."""
    contract, progress, attempt, approval_hash = _reserve("PREFLIGHT_AND_IMPLEMENTATION")
    started = dt.datetime.now(dt.UTC)
    baseline = workflow.repository_identity(ROOT)
    if baseline["head"] != "27ee1fb4f4e6e653d214e73e2111f857954010f2":
        raise MissionRunError("HEAD changed from the user-reported baseline before implementation")
    preflight = {
        "mission_id": MISSION_ID,
        "starting_repository_identity": contract["mission"]["baseline"],
        "verified_repository_identity_before_implementation": baseline,
        "git_status_before_implementation": [
            "M tests/test_mission_workflow.py",
            "?? evidence/OV1-001/OV1_OVERNIGHT_ENGINEERING_CAMPAIGN_V2_20261010_M01_"
            "MISSION_CONTRACT.json",
            "?? evidence/OV1-001/OV1_OVERNIGHT_ENGINEERING_CAMPAIGN_V2_20261010_M01_PREFLIGHT.json",
            "?? evidence/OV1-001/OV1_OVERNIGHT_ENGINEERING_CAMPAIGN_V2_20261010_OWNER_"
            "AUTHORIZATION.txt",
            "?? evidence/OV1-001/OV1_OVERNIGHT_ENGINEERING_CAMPAIGN_V2_20261010_PLAN.json",
        ],
        "prior_mission": {
            "id": "OV1_HISTORICAL_SOURCE_ACCESS_BRIDGE_20261011_001",
            "outcome": (
                "INCONCLUSIVE_BLOCKED; prior metadata attempt FAILED locally and remains consumed"
            ),
            "receipt": (
                "evidence/OV1-001/OV1_HISTORICAL_SOURCE_ACCESS_BRIDGE_20261011_001_"
                "EVIDENCE_RECEIPT.json"
            ),
            "receipt_sha256": "c4c6ee139c3916198100b0650266995cc5fc8d6cb6cf6f06e16e9c28eb359d25",
            "zero_byte_body_interpretation": (
                "incomplete local artifact; not evidence of an empty HTTP body"
            ),
            "dataset_gets": 0,
        },
        "preflight_result": "PASS",
        "global_manifest_baseline": {
            "result": "FAIL",
            "expected_count": 2712,
            "hash_mismatch": {
                "path": "tests/test_mission_workflow.py",
                "manifest_sha256": (
                    "dd92904c9cd880cb8184fc10a67e953bae757fee0c21e8cfc1c5a90b24b6ec6d"
                ),
                "actual_sha256": "9f4f39a7372c186ba4b5189dbf331eb8702eb4e10bfc85ae9904b8efde29d680",
            },
            "untracked_files": 4,
            "mutation_policy": (
                "preserve all inherited paths; no manifest generation until owned paths "
                "can be scoped"
            ),
        },
        "previous_attempt_replayed": False,
        "network_requests_so_far": 0,
        "recorded_at_utc": _utc_now(),
        "objective_scope_risk_verification_and_acceptance": contract["success_criteria"],
    }
    causes = {
        "mission_id": MISSION_ID,
        "investigation_method": (
            "Recovered exact historical inline command source from the prior Codex task "
            "transcript, then reconciled it with the retained prior receipt and shared "
            "harness imports."
        ),
        "metadata_nameerror": {
            "error": "NameError: name 'capture' is not defined",
            "historical_command_execution_id": "exec-7cbaa7e9-4c0b-4de1-8d39-684246a088b4",
            "actual_code": (
                "capture = { ... 'new_disk_bytes_written': len(body) + "
                "len((json.dumps(capture, ...)).encode('utf-8')) ... }"
            ),
            "root_cause": (
                "The dict initializer evaluates its value expressions before binding the new "
                "capture variable. The embedded json.dumps(capture, ...) self-reference therefore "
                "raises NameError after the HTTP invocation/body write and before the HTTP capture "
                "receipt is persisted."
            ),
            "scope": (
                "previous mission-local inline capture script; not the shared "
                "mission_workflow helper"
            ),
        },
        "close_nameerror": {
            "error": "NameError: name 'hashlib' is not defined",
            "historical_command_execution_id": "exec-58e21c84-fdb9-4454-b5b6-afa231dbccf5",
            "actual_imports": (
                "from __future__ import annotations; import json, os, subprocess, sys"
            ),
            "actual_use": (
                "hashlib.sha256(...) was called while assembling body and capture artifact hashes"
            ),
            "root_cause": (
                "The close script referenced hashlib without importing it, so finalization "
                "stopped during local evidence assembly."
            ),
            "scope": (
                "previous mission-local close-preflight inline script; shared mission_workflow.py "
                "imports hashlib at module scope"
            ),
        },
        "prior_failure_reclassified": False,
        "evidence_source": (
            "prior conversation command transcript recovered via read_thread, corroborated "
            "against retained prior mission receipt and current shared helper source"
        ),
        "recorded_at_utc": _utc_now(),
    }
    preflight_path = ROOT / contract["mission"]["steps"][0]["expected_evidence"][0]
    causes_path = ROOT / contract["mission"]["steps"][0]["expected_evidence"][1]
    _atomic_create_json(preflight_path, preflight)
    _atomic_create_json(causes_path, causes)
    elapsed = (dt.datetime.now(dt.UTC) - started).total_seconds()
    decision = _record(
        contract,
        progress,
        approval_hash,
        step_id="PREFLIGHT_AND_IMPLEMENTATION",
        attempt=attempt,
        status="VERIFIED",
        evidence_paths=[_relative(preflight_path), _relative(causes_path)],
        elapsed_seconds=elapsed,
    )
    print(json.dumps({"status": "VERIFIED", "next_step": decision.get("next_step")}, indent=2))
    return 0


def _run_verification_commands() -> list[dict[str, Any]]:
    files = [
        "src/ov1/market/tardis_recovery.py",
        "tools/market_data/ov1_tardis_source_recovery_002.py",
        "tests/test_tardis_recovery.py",
    ]
    commands = [
        [
            sys.executable,
            "-m",
            "pytest",
            "tests/test_tardis_recovery.py",
            "tests/test_market_data_capture.py",
            "-v",
        ],
        [sys.executable, "-m", "ruff", "check", *files],
        [sys.executable, "-m", "ruff", "format", "--check", *files],
        [
            sys.executable,
            "-m",
            "mypy",
            "src/ov1/market/tardis_recovery.py",
            "tools/market_data/ov1_tardis_source_recovery_002.py",
        ],
        [sys.executable, "-m", "py_compile", *files],
    ]
    reports = [_run_command(command) for command in commands]
    return reports


def offline_dry_run() -> int:
    contract, progress, attempt, approval_hash = _reserve("OFFLINE_CAPTURE_DRY_RUN")
    paths = _expected_paths("OFFLINE_CAPTURE_DRY_RUN", attempt)
    if len(paths) != 4:
        raise MissionRunError("dry-run evidence path contract is malformed")
    body_path, receipt_path, verification_path, tests_path = [ROOT / path for path in paths]
    reservation_id = f"{MISSION_ID}-DRYRUN-{uuid.uuid4()}"
    request = capture.RequestIdentity(reservation_id, "GET", capture.METADATA_URL, "metadata")
    reservation_path = _write_attempt_reservation(
        step_id="OFFLINE_CAPTURE_DRY_RUN",
        attempt=attempt,
        attempt_id=reservation_id,
        request=request,
    )
    tests = _run_verification_commands()
    tests_passed = sum(item["tests_passed"] for item in tests)
    test_report = {
        "mission_id": MISSION_ID,
        "verification_commands": tests,
        "all_commands_passed": all(item["exit_code"] == 0 for item in tests),
        "tests_passed": tests_passed,
        "captured_at_utc": _utc_now(),
    }
    body = b'{"id":"deribit","availableSymbols":[],"datasets":[]}'
    fake_headers = {
        "Date": "Thu, 01 Oct 2026 00:00:00 GMT",
        "Content-Type": "application/json",
        "Content-Length": str(len(body)),
        "X-Fixture": "offline-dry-run",
    }
    invocation_count = 0

    def fake_transport(url: str, *, timeout: float) -> _FakeResponse:
        nonlocal invocation_count
        invocation_count += 1
        if url != capture.METADATA_URL or timeout != capture.REQUEST_TIMEOUT_SECONDS:
            raise MissionRunError("offline transport received an unexpected request identity")
        return _FakeResponse(200, fake_headers, body)

    checks: dict[str, Any] = {"test_commands": test_report}
    capture_result: capture.CaptureResult | None = None
    try:
        capture_result = capture.capture_get(
            request,
            receipt_path=receipt_path,
            body_path=body_path,
            partial_path=body_path.with_suffix(".partial.bin"),
            reservation_check=_checkpoint_reservation_check(
                "OFFLINE_CAPTURE_DRY_RUN", attempt, reservation_path
            ),
            transport=fake_transport,
        )
        body_readback = body_path.read_bytes()
        receipt = _read_json(receipt_path)
        parsed = capture.parse_metadata_body(body_readback)
        checks.update(
            {
                "exact_request_identity": request.url == capture.METADATA_URL
                and request.method == "GET",
                "attempt_reservation_accounted_before_transport": reservation_path.is_file()
                and _read_json(reservation_path)["attempt_id"] == reservation_id,
                "mock_transport_invocations": invocation_count,
                "http_status": receipt.get("http_status"),
                "http_date": receipt.get("http_date"),
                "utc_timestamps_present": all(
                    isinstance(receipt.get(field), str)
                    for field in (
                        "request_started_utc",
                        "response_received_utc",
                        "request_completed_utc",
                    )
                ),
                "body_complete": receipt.get("body_complete"),
                "body_bytes_match": body_readback == body,
                "atomic_publication_no_temp": not body_path.with_name(
                    body_path.name + ".tmp"
                ).exists(),
                "persisted_body_hash_matches": receipt.get("body_sha256")
                == hashlib.sha256(body_readback).hexdigest(),
                "headers_include_fixture": any(
                    item["name"].lower() == "x-fixture" and item["value"] == "offline-dry-run"
                    for item in receipt.get("response_headers", [])
                ),
                "json_parsing_deterministic": parsed.get("parse_status") == "VALID"
                and receipt.get("json_parse_status") == "VALID",
                "response_not_authenticated": receipt["request"]["authentication"] is False,
            }
        )
    except Exception as exc:
        checks["capture_error"] = {"type": type(exc).__name__, "message": str(exc)[:500]}
    tests_ok = test_report["all_commands_passed"]
    checks["passed"] = (
        bool(capture_result)
        and tests_ok
        and all(
            checks.get(key) == expected
            for key, expected in (
                ("exact_request_identity", True),
                ("attempt_reservation_accounted_before_transport", True),
                ("mock_transport_invocations", 1),
                ("http_status", 200),
                ("http_date", fake_headers["Date"]),
                ("body_complete", True),
                ("body_bytes_match", True),
                ("atomic_publication_no_temp", True),
                ("persisted_body_hash_matches", True),
                ("headers_include_fixture", True),
                ("json_parsing_deterministic", True),
                ("response_not_authenticated", True),
            )
        )
        and checks.get("utc_timestamps_present") is True
    )
    checks["mission_id"] = MISSION_ID
    checks["attempt_id"] = reservation_id
    checks["reservation_path"] = str(reservation_path)
    checks["captured_at_utc"] = _utc_now()
    _atomic_create_json(verification_path, checks)
    _atomic_create_json(tests_path, test_report)
    evidence_paths = [_relative(ROOT / path) for path in paths if (ROOT / path).is_file()]
    elapsed = 0.0
    next_decision = _record(
        contract,
        progress,
        approval_hash,
        step_id="OFFLINE_CAPTURE_DRY_RUN",
        attempt=attempt,
        status="VERIFIED" if checks["passed"] else "FAILED",
        evidence_paths=evidence_paths,
        reason=None
        if checks["passed"]
        else "Offline capture pipeline or required verification command failed.",
        elapsed_seconds=elapsed,
        tests_passed=tests_passed,
    )
    print(
        json.dumps(
            {
                "dry_run": checks,
                "next_step": next_decision.get("next_step"),
                "outcome": next_decision["outcome"],
            },
            indent=2,
        )
    )
    return 0 if checks["passed"] else 1


def available_memory_bytes() -> int:
    if os.name == "nt":

        class MemoryStatus(ctypes.Structure):
            _fields_ = [
                ("dwLength", ctypes.c_ulong),
                ("dwMemoryLoad", ctypes.c_ulong),
                ("ullTotalPhys", ctypes.c_ulonglong),
                ("ullAvailPhys", ctypes.c_ulonglong),
                ("ullTotalPageFile", ctypes.c_ulonglong),
                ("ullAvailPageFile", ctypes.c_ulonglong),
                ("ullTotalVirtual", ctypes.c_ulonglong),
                ("ullAvailVirtual", ctypes.c_ulonglong),
                ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
            ]

        value = MemoryStatus()
        value.dwLength = ctypes.sizeof(value)
        if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(value)):
            raise OSError("GlobalMemoryStatusEx failed")
        return int(value.ullAvailPhys)
    sysconf = getattr(os, "sysconf", None)
    if not callable(sysconf):
        raise OSError("available memory query is unavailable on this platform")
    pages = int(sysconf("SC_AVPHYS_PAGES"))
    page_size = int(sysconf("SC_PAGE_SIZE"))
    return int(pages * page_size)


def resource_preflight(max_request_bytes: int) -> dict[str, Any]:
    disk = shutil.disk_usage(ROOT)
    existing = (
        sum(path.stat().st_size for path in EVIDENCE_DIR.rglob("*") if path.is_file())
        if EVIDENCE_DIR.exists()
        else 0
    )
    free_memory = available_memory_bytes()
    remaining_disk = MAX_NEW_DISK_BYTES - existing
    return {
        "available_disk_bytes": disk.free,
        "mission_evidence_bytes_before_request": existing,
        "new_disk_budget_remaining_bytes": remaining_disk,
        "available_memory_bytes": free_memory,
        "working_memory_limit_bytes": MAX_WORKING_MEMORY_BYTES,
        "next_response_limit_bytes": max_request_bytes,
        "disk_guard_pass": disk.free >= max_request_bytes and remaining_disk >= max_request_bytes,
        "memory_guard_pass": free_memory >= MAX_WORKING_MEMORY_BYTES,
        "captured_at_utc": _utc_now(),
    }


def metadata_get() -> int:
    contract, progress, attempt, approval_hash = _reserve("METADATA_GET")
    reservation_id = f"{MISSION_ID}-METADATA-{uuid.uuid4()}"
    request = capture.RequestIdentity(reservation_id, "GET", capture.METADATA_URL, "metadata")
    reservation_path = _write_attempt_reservation(
        step_id="METADATA_GET", attempt=attempt, attempt_id=reservation_id, request=request
    )
    resource = resource_preflight(capture.MAX_COMPRESSED_BYTES)
    if not resource["disk_guard_pass"] or not resource["memory_guard_pass"]:
        observation = {
            "mission_id": MISSION_ID,
            "attempt_id": reservation_id,
            "request_invoked": False,
            "request_method": "GET",
            "request_url": capture.METADATA_URL,
            "http_status": None,
            "response_received": False,
            "response_complete": False,
            "reason": "resource_guard_failed_before_transport",
            "resource_preflight": resource,
        }
        path = EVIDENCE_DIR / "metadata.capture.json"
        _atomic_create_json(path, observation)
    else:
        result = capture.capture_get(
            request,
            receipt_path=EVIDENCE_DIR / "metadata.capture.json",
            body_path=EVIDENCE_DIR / "metadata.body.bin",
            partial_path=EVIDENCE_DIR / "metadata.partial.bin",
            reservation_check=_checkpoint_reservation_check(
                "METADATA_GET", attempt, reservation_path
            ),
            max_body_bytes=capture.MAX_COMPRESSED_BYTES,
        )
        observation = result.receipt
        observation["resource_preflight"] = resource
        _atomic_replace_json(EVIDENCE_DIR / "metadata.capture.json", observation)
    evidence_paths = [
        "evidence/OV1-001/OV1_TARDIS_SOURCE_ACCESS_RECOVERY_002/metadata.capture.json"
    ]
    _record(
        contract,
        progress,
        approval_hash,
        step_id="METADATA_GET",
        attempt=attempt,
        status="VERIFIED",
        evidence_paths=evidence_paths,
        elapsed_seconds=0,
    )
    print(json.dumps({"capture": observation, "resource_preflight": resource}, indent=2))
    return 0


def reconcile_metadata() -> int:
    contract, progress, attempt, approval_hash = _reserve("METADATA_RECONCILIATION")
    raw_capture = _read_json(EVIDENCE_DIR / "metadata.capture.json")
    metadata_value: object = None
    parse_result: dict[str, Any] = {"parse_status": "NOT_AVAILABLE", "metadata": None}
    if raw_capture.get("body_complete") is True and raw_capture.get("body_path"):
        body_path = Path(raw_capture["body_path"])
        if not body_path.is_absolute():
            body_path = ROOT / body_path
        body = body_path.read_bytes()
        encoding = None
        for header in raw_capture.get("response_headers", []):
            if header.get("name", "").lower() == "content-encoding":
                encoding = header.get("value")
                break
        parse_result = capture.parse_metadata_body(body, encoding)
        metadata_value = parse_result.get("metadata")
    classification = capture.reconcile_metadata(metadata_value)
    result = {
        "mission_id": MISSION_ID,
        "attempt_id": raw_capture.get("attempt_id"),
        "http_status": raw_capture.get("http_status"),
        "body_complete": raw_capture.get("body_complete"),
        "body_sha256": raw_capture.get("body_sha256"),
        "json_parse": {key: value for key, value in parse_result.items() if key != "metadata"},
        "classification": classification,
        "recorded_at_utc": _utc_now(),
    }
    output = EVIDENCE_DIR / "metadata-classification.json"
    _atomic_create_json(output, result)
    _record(
        contract,
        progress,
        approval_hash,
        step_id="METADATA_RECONCILIATION",
        attempt=attempt,
        status="VERIFIED",
        evidence_paths=[_relative(output)],
        elapsed_seconds=0,
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


def _dataset_get(step_id: str, selection_key: str, gate_filename: str, body_filename: str) -> int:
    contract, progress, attempt, approval_hash = _reserve(step_id)
    classification = _read_json(EVIDENCE_DIR / "metadata-classification.json")["classification"]
    selected = classification.get(selection_key)
    gate_path = EVIDENCE_DIR / gate_filename
    if selected is None:
        record = {
            "mission_id": MISSION_ID,
            "step_id": step_id,
            "request_invoked": False,
            "http_status": None,
            "reason": "metadata did not verify an eligible exact symbol for this request",
            "selected_identity": None,
            "request_limit_consumed": False,
            "recorded_at_utc": _utc_now(),
        }
        _atomic_create_json(gate_path, record)
    else:
        symbol = selected.get("symbol")
        if not isinstance(symbol, str):
            raise MissionRunError("selected metadata candidate has no exact symbol id")
        url = capture.build_dataset_url(symbol)
        request = capture.RequestIdentity(
            f"{MISSION_ID}-{step_id}-{uuid.uuid4()}", "GET", url, "dataset"
        )
        reservation_path = _write_attempt_reservation(
            step_id=step_id, attempt=attempt, attempt_id=request.attempt_id, request=request
        )
        dataset_reservations = sum(
            1
            for step_name in ("OPTION_DATASET_GET", "MATCHED_FUTURE_DATASET_GET")
            for _ in GENERATED_DIR.glob(f"{MISSION_ID}_{step_name}_ATTEMPT_*_RESERVATION.json")
        )
        if dataset_reservations > MAX_DATASET_REQUESTS:
            raise MissionRunError("the two-request aggregate dataset budget is exhausted")
        resource = resource_preflight(capture.MAX_COMPRESSED_BYTES)
        existing_dataset_receipts = [
            EVIDENCE_DIR / "option-dataset-attempt.json",
            EVIDENCE_DIR / "future-dataset-attempt.json",
        ]
        prior_compressed = 0
        for prior in existing_dataset_receipts:
            if prior.exists():
                prior_value = _read_json(prior)
                prior_compressed += int(prior_value.get("body_bytes_retained", 0))
        resource["aggregate_compressed_bytes_before_request"] = prior_compressed
        resource["aggregate_compressed_budget_bytes"] = capture.MAX_AGGREGATE_COMPRESSED_BYTES
        resource["aggregate_compressed_guard_pass"] = (
            prior_compressed + capture.MAX_COMPRESSED_BYTES
            <= capture.MAX_AGGREGATE_COMPRESSED_BYTES
        )
        gate_body_path = EVIDENCE_DIR / body_filename
        if (
            not resource["disk_guard_pass"]
            or not resource["memory_guard_pass"]
            or not resource["aggregate_compressed_guard_pass"]
        ):
            record = {
                "mission_id": MISSION_ID,
                "step_id": step_id,
                "attempt_id": request.attempt_id,
                "request_invoked": False,
                "http_status": None,
                "reason": "resource_guard_failed_before_transport",
                "selected_identity": selected,
                "request_url": url,
                "resource_preflight": resource,
                "request_limit_consumed": False,
                "recorded_at_utc": _utc_now(),
            }
            _atomic_create_json(gate_path, record)
        else:
            response = capture.capture_get(
                request,
                receipt_path=gate_path,
                body_path=gate_body_path,
                partial_path=gate_body_path.with_suffix(".partial.bin"),
                reservation_check=_checkpoint_reservation_check(step_id, attempt, reservation_path),
                max_body_bytes=capture.MAX_COMPRESSED_BYTES,
            )
            record = response.receipt
            record["selected_identity"] = selected
            record["resource_preflight"] = resource
            record["request_limit_consumed"] = True
    _record(
        contract,
        progress,
        approval_hash,
        step_id=step_id,
        attempt=attempt,
        status="VERIFIED",
        evidence_paths=[_relative(gate_path)],
        elapsed_seconds=0,
    )
    print(json.dumps(record, ensure_ascii=False, indent=2))
    return 0


def option_get() -> int:
    return _dataset_get(
        "OPTION_DATASET_GET",
        "selected_option",
        "option-dataset-attempt.json",
        "option-dataset.body.bin",
    )


def future_get() -> int:
    return _dataset_get(
        "MATCHED_FUTURE_DATASET_GET",
        "exact_matched_expiry_future",
        "future-dataset-attempt.json",
        "future-dataset.body.bin",
    )


def inspect_samples() -> int:
    contract, progress, attempt, approval_hash = _reserve("OFFLINE_SAMPLE_INSPECTION")
    classification = _read_json(EVIDENCE_DIR / "metadata-classification.json")["classification"]
    samples: list[dict[str, Any]] = []
    decompressed_total = 0
    for key, gate_name, body_name in (
        ("selected_option", "option-dataset-attempt.json", "option-dataset.body.bin"),
        ("exact_matched_expiry_future", "future-dataset-attempt.json", "future-dataset.body.bin"),
    ):
        selection = classification.get(key)
        gate = _read_json(EVIDENCE_DIR / gate_name)
        if (
            selection is None
            or gate.get("http_status") != 200
            or gate.get("body_complete") is not True
        ):
            samples.append(
                {
                    "symbol": selection.get("symbol") if isinstance(selection, dict) else None,
                    "status": "NOT_INSPECTED",
                    "reason": gate.get("reason") or "no complete HTTP 200 sample response",
                    "http_status": gate.get("http_status"),
                }
            )
            continue
        response_body = EVIDENCE_DIR / body_name
        info = capture.inspect_incremental_l2(
            response_body,
            expected_symbol=selection["symbol"],
            remaining_decompressed_bytes=max(
                0, capture.MAX_AGGREGATE_DECOMPRESSED_BYTES - decompressed_total
            ),
        )
        decompressed_total += int(info.get("decompressed_bytes", 0))
        info["raw_body_sha256"] = gate.get("body_sha256")
        info["dataset_symbol"] = selection["symbol"]
        info["capture_attempt_id"] = gate.get("attempt_id")
        samples.append(info)
    result = {
        "mission_id": MISSION_ID,
        "sample_date_utc": capture.SAMPLE_DATE.isoformat(),
        "data_type": capture.DATA_TYPE,
        "samples": samples,
        "aggregate_compressed_bytes": sum(
            int(_read_json(EVIDENCE_DIR / name).get("body_bytes_retained", 0))
            for name in ("option-dataset-attempt.json", "future-dataset-attempt.json")
        ),
        "aggregate_compressed_limit_bytes": capture.MAX_AGGREGATE_COMPRESSED_BYTES,
        "aggregate_decompressed_bytes": decompressed_total,
        "aggregate_decompressed_limit_bytes": capture.MAX_AGGREGATE_DECOMPRESSED_BYTES,
        "csv_row_limit": capture.MAX_CSV_ROWS,
        "profitability_metrics_computed": False,
        "recorded_at_utc": _utc_now(),
    }
    output = EVIDENCE_DIR / "offline-sample-inspection.json"
    _atomic_create_json(output, result)
    _record(
        contract,
        progress,
        approval_hash,
        step_id="OFFLINE_SAMPLE_INSPECTION",
        attempt=attempt,
        status="VERIFIED",
        evidence_paths=[_relative(output)],
        elapsed_seconds=0,
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


def route_decision() -> int:
    contract, progress, attempt, approval_hash = _reserve("SOURCE_ROUTE_DECISION")
    metadata_capture = _read_json(EVIDENCE_DIR / "metadata.capture.json")
    classification = _read_json(EVIDENCE_DIR / "metadata-classification.json")["classification"]
    inspection = _read_json(EVIDENCE_DIR / "offline-sample-inspection.json")
    samples = inspection["samples"]
    complete_samples = [item for item in samples if item.get("status") == "COMPLETE_INSPECTED"]
    metadata_valid = (
        metadata_capture.get("http_status") == 200
        and metadata_capture.get("body_complete") is True
        and _read_json(EVIDENCE_DIR / "metadata-classification.json")["json_parse"].get(
            "parse_status"
        )
        == "VALID"
    )
    sample_available = any(
        item.get("rows_processed", 0) > 0
        and item.get("snapshot_rows", 0) > 0
        and item.get("bad_rows", 0) == 0
        and item.get("symbol_mismatch_rows", 0) == 0
        and item.get("exchange_mismatch_rows", 0) == 0
        for item in complete_samples
    )
    if not metadata_valid:
        disposition = "SOURCE_UNRESOLVED"
        terminal_reason = "Metadata request did not yield a complete HTTP 200 strict-JSON response."
    elif sample_available:
        disposition = "SOURCE_CANDIDATE_FOR_OWNER_QUALIFICATION"
        terminal_reason = (
            "At least one exact eligible daily sample was retained and replay-inspected; "
            "independent qualification questions remain open."
        )
    elif classification.get("selected_option") is None:
        has_required_fields = not classification.get("missing_expected_metadata_fields")
        disposition = "SOURCE_PATH_INSUFFICIENT" if has_required_fields else "SOURCE_UNRESOLVED"
        terminal_reason = (
            "No eligible option identity passed the metadata, data-type, and date-coverage gate."
            if has_required_fields
            else (
                "Metadata omitted selection fields needed to distinguish absence from an "
                "incomplete response."
            )
        )
    else:
        attempted = _read_json(EVIDENCE_DIR / "option-dataset-attempt.json")
        status = attempted.get("http_status")
        disposition = "SOURCE_PATH_INSUFFICIENT" if status in {403, 404} else "SOURCE_UNRESOLVED"
        terminal_reason = (
            f"No complete sample was inspected; exact option dataset response status "
            f"was {status!r}."
        )

    assessment = {
        "A_exact_contract_identity": "VERIFIED"
        if classification.get("selected_option")
        else "UNKNOWN",
        "B_historical_symbol_availability": "VERIFIED"
        if classification.get("selected_option")
        else "UNKNOWN",
        "C_actual_sample_availability": "VERIFIED" if sample_available else "UNKNOWN",
        "D_replayability": "VERIFIED" if complete_samples else "UNKNOWN",
        "E_causal_timestamp_evidence": "UNKNOWN",
        "F_snapshot_depth_sufficiency": "VERIFIED"
        if any(item.get("snapshot_rows", 0) > 0 for item in complete_samples)
        else "UNKNOWN",
        "G_gap_incident_completeness": "UNKNOWN",
        "H_methodology_contract_versions": "UNKNOWN",
        "I_historical_outcome_authority": "UNKNOWN",
        "J_research_use_rights": "UNKNOWN",
        "K_full_archive_access_cost_feasibility": "UNKNOWN",
        "L_future_scientific_source_admission": "UNKNOWN",
    }
    result = {
        "mission_id": MISSION_ID,
        "source_route_disposition": disposition,
        "reason": terminal_reason,
        "metadata_fields_observed": classification.get("top_level_fields"),
        "selected_option": classification.get("selected_option"),
        "exact_matched_expiry_future": classification.get("exact_matched_expiry_future"),
        "assessment": assessment,
        "research_authority": (
            "source-feasibility inspection only; no research trial, P/Q fit, backtest, or EV "
            "calculation authorized"
        ),
        "economic_relevance": (
            "No source admission or executable economics established. The key remaining OV1 "
            "blocker is complete causal options and compatible hedge/outcome evidence with real "
            "execution-cost authority."
        ),
        "gates": {
            "S2": "FROZEN",
            "SOURCE_ADMISSION": "NOT_ADMITTED",
            "VALIDATED_EXECUTABLE_EV": "NO",
            "LOCKED_OOS": "UNTOUCHED",
            "LIVE": "BLOCKED",
        },
        "single_smallest_next_step": (
            "If a complete exact-symbol sample exists, separately authorize an offline "
            "source-qualification contract covering historical point-in-time availability, archive "
            "revision/completeness and gap evidence, research-use rights, and full-archive access "
            "feasibility; otherwise first resolve the specific metadata/sample-access blocker "
            "recorded above."
        ),
        "recorded_at_utc": _utc_now(),
    }
    output = EVIDENCE_DIR / "source-route-decision.json"
    _atomic_create_json(output, result)
    _record(
        contract,
        progress,
        approval_hash,
        step_id="SOURCE_ROUTE_DECISION",
        attempt=attempt,
        status="VERIFIED",
        evidence_paths=[_relative(output)],
        elapsed_seconds=0,
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


def cleanup() -> int:
    contract, progress, attempt, approval_hash = _reserve("CLEANUP")
    temporary_files = (
        sorted(
            str(path.relative_to(ROOT))
            for path in EVIDENCE_DIR.rglob("*")
            if path.is_file() and (path.name.endswith(".tmp") or path.name.endswith(".partial.tmp"))
        )
        if EVIDENCE_DIR.exists()
        else []
    )
    result = {
        "mission_id": MISSION_ID,
        "temporary_transport_files": temporary_files,
        "cleanup_status": "VERIFIED_NO_TEMPORARIES"
        if not temporary_files
        else "BLOCKED_TEMPORARIES_RETAINED",
        "cleanup_action": "No unknown temporary files were deleted.",
        "recorded_at_utc": _utc_now(),
    }
    output = EVIDENCE_DIR / "cleanup.json"
    _atomic_create_json(output, result)
    _record(
        contract,
        progress,
        approval_hash,
        step_id="CLEANUP",
        attempt=attempt,
        status="VERIFIED" if not temporary_files else "FAILED",
        evidence_paths=[_relative(output)],
        reason=None
        if not temporary_files
        else "Mission-scoped temporary transport files remain; preserved for review.",
        elapsed_seconds=0,
    )
    print(json.dumps(result, indent=2))
    return 0 if not temporary_files else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "command",
        choices=(
            "preflight-evidence",
            "offline-dry-run",
            "metadata-get",
            "reconcile-metadata",
            "option-get",
            "future-get",
            "inspect-samples",
            "route-decision",
            "cleanup",
        ),
    )
    args = parser.parse_args(argv)
    try:
        return {
            "preflight-evidence": preflight_evidence,
            "offline-dry-run": offline_dry_run,
            "metadata-get": metadata_get,
            "reconcile-metadata": reconcile_metadata,
            "option-get": option_get,
            "future-get": future_get,
            "inspect-samples": inspect_samples,
            "route-decision": route_decision,
            "cleanup": cleanup,
        }[args.command]()
    except (OSError, ValueError, KeyError, subprocess.SubprocessError, MissionRunError) as exc:
        print(
            json.dumps(
                {"status": "FAILED", "error": f"{type(exc).__name__}: {str(exc)[:800]}"}, indent=2
            ),
            file=sys.stderr,
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
