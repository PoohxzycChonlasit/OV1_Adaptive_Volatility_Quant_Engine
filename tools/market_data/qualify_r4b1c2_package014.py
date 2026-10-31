"""Run the one bounded Package014 replay smoke and bind its qualification evidence."""

from __future__ import annotations

import argparse
import ctypes
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import uuid
from collections.abc import Callable, Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

from ov1.market.normalize import VerifiedReplaySession, normalize_session_streaming
from ov1.market.replay_spool import spool_manifest_digest
from ov1.market.storage import CaptureSessionWriter
from tools.market_data import profile_r4b1c2_resource_gap009 as profile
from tools.market_data import qualify_r4_replay as qualification

ROOT = Path(__file__).resolve().parents[2]
STARTING_HEAD = profile.PACKAGE014_LEGACY_STARTING_HEAD
LEGACY_STARTING_HEAD = profile.PACKAGE014_LEGACY_STARTING_HEAD
DIRECT_STARTING_HEAD = profile.PACKAGE014_STARTING_HEAD
RAW_CUTOFF = 10_000
SYNTHETIC_SESSION_ID = "ov1-low-resource-smoke-20261005"
SOURCE_METHODS = ("public/get_index_price",)
CONFIG_HASH = hashlib.sha256(b"OV1 Package014 bounded synthetic replay smoke v1").hexdigest()
EXPECTED_DETERMINISTIC_CHECKS = frozenset(
    {
        "market_data_capture_tests",
        "low_resource_profile_tests",
        "python_ast_parse",
        "powershell_ast_parse",
        "ruff_check",
        "ruff_format_check",
        "strict_mypy",
        "git_diff_check",
        "manifest_verification",
    }
)
IMPLEMENTATION_PATHS = tuple(sorted(profile.PACKAGE014_QUALIFICATION_IMPLEMENTATION_PATHS))
DIRECT_IMPLEMENTATION_PATHS = tuple(
    sorted(profile.PACKAGE014_DIRECT_QUALIFICATION_IMPLEMENTATION_PATHS)
)
EXPECTED_DIRECT_DETERMINISTIC_CHECKS = EXPECTED_DETERMINISTIC_CHECKS | frozenset(
    {"direct_python_resource_qualification_tests"}
)
GIT_HEAD_PATTERN = re.compile(r"^[0-9a-f]{40,64}$")


class QualificationError(RuntimeError):
    """A bounded Package014 qualification check failed closed."""


def _current_git_head() -> str:
    try:
        result = subprocess.run(
            ["git", "-C", str(ROOT), "rev-parse", "--verify", "HEAD"],
            check=True,
            capture_output=True,
            text=True,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.CalledProcessError) as exc:
        raise QualificationError("repository HEAD is unavailable for qualification") from exc
    head = result.stdout.strip().lower()
    if GIT_HEAD_PATTERN.fullmatch(head) is None:
        raise QualificationError("repository HEAD is malformed for qualification")
    return head


def _confirm_launch_head(prelaunch_head: str, observed_head: str) -> str:
    if (
        GIT_HEAD_PATTERN.fullmatch(prelaunch_head) is None
        or GIT_HEAD_PATTERN.fullmatch(observed_head) is None
    ):
        raise QualificationError("prelaunch or launch HEAD is malformed")
    if observed_head != prelaunch_head:
        raise QualificationError("repository HEAD changed before one-use consumption")
    return observed_head


def _cpu_job_process_accounting_closed(cpu: dict[str, Any]) -> bool:
    total = cpu.get("job_total_processes")
    retained = cpu.get("retained_process_count")
    return (
        isinstance(total, int)
        and not isinstance(total, bool)
        and total >= 2
        and isinstance(retained, int)
        and not isinstance(retained, bool)
        and retained == total
    )


class _ProcessMemoryCounters(ctypes.Structure):
    _fields_ = [
        ("cb", ctypes.c_uint32),
        ("PageFaultCount", ctypes.c_uint32),
        ("PeakWorkingSetSize", ctypes.c_size_t),
        ("WorkingSetSize", ctypes.c_size_t),
        ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
        ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
        ("PagefileUsage", ctypes.c_size_t),
        ("PeakPagefileUsage", ctypes.c_size_t),
        ("PrivateUsage", ctypes.c_size_t),
    ]


def _working_set_bytes() -> tuple[int, int]:
    if os.name != "nt":
        raise QualificationError("The Package014 resource smoke requires Windows RSS metrics")
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    psapi = ctypes.WinDLL("psapi", use_last_error=True)
    get_current_process = kernel32.GetCurrentProcess
    get_current_process.argtypes = []
    get_current_process.restype = ctypes.c_void_p
    get_memory_info = psapi.GetProcessMemoryInfo
    get_memory_info.argtypes = [
        ctypes.c_void_p,
        ctypes.POINTER(_ProcessMemoryCounters),
        ctypes.c_uint32,
    ]
    get_memory_info.restype = ctypes.c_int
    counters = _ProcessMemoryCounters()
    counters.cb = ctypes.sizeof(counters)
    if not get_memory_info(get_current_process(), ctypes.byref(counters), counters.cb):
        raise ctypes.WinError(ctypes.get_last_error())
    return int(counters.WorkingSetSize), int(counters.PeakWorkingSetSize)


def _inventory(root: Path, *, exclude: tuple[str, ...] = ()) -> dict[str, Any]:
    if not root.is_dir() or root.is_symlink():
        raise QualificationError(f"inventory root is missing or linked: {root}")
    rows: list[dict[str, Any]] = []
    for path in sorted(root.rglob("*")):
        relative = path.relative_to(root).as_posix()
        if any(relative == item or relative.startswith(item.rstrip("/") + "/") for item in exclude):
            continue
        if path.is_symlink():
            raise QualificationError(f"qualification fixture contains a symbolic link: {path}")
        if path.is_file():
            data = path.read_bytes()
            rows.append(
                {
                    "path": relative,
                    "bytes": len(data),
                    "sha256": hashlib.sha256(data).hexdigest(),
                }
            )
    encoded = json.dumps(rows, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode(
        "utf-8"
    )
    return {
        "file_count": len(rows),
        "total_bytes": sum(int(row["bytes"]) for row in rows),
        "sha256": hashlib.sha256(encoded).hexdigest(),
        "files": rows,
    }


def _external_qualification_path(path: Path) -> Path:
    if os.name != "nt":
        raise QualificationError(
            "Package014 qualification artifacts require the Windows owner profile"
        )
    local_app_data = os.environ.get("LOCALAPPDATA")
    if not local_app_data:
        raise QualificationError("LOCALAPPDATA is unavailable for one-use qualification artifacts")
    owner_root = (Path(local_app_data) / "OV1").resolve()
    resolved = path.resolve()
    if not resolved.is_relative_to(owner_root):
        raise QualificationError(
            "qualification result and marker must stay under LOCALAPPDATA\\OV1"
        )
    if path.is_symlink():
        raise QualificationError(f"qualification path is a symbolic link: {path}")
    return resolved


def _implementation_hashes() -> dict[str, str]:
    return {relative: _sha256(ROOT / relative) for relative in IMPLEMENTATION_PATHS}


def _direct_implementation_hashes() -> dict[str, str]:
    return {relative: _sha256(ROOT / relative) for relative in DIRECT_IMPLEMENTATION_PATHS}


def _write_consumption_marker(path: Path, *, check_id: str, prelaunch_head: str) -> dict[str, Any]:
    resolved = _external_qualification_path(path)
    resolved.parent.mkdir(parents=True, exist_ok=True)
    launch_head = _confirm_launch_head(prelaunch_head, _current_git_head())
    # starting_head is the Package014 base; launch_head binds this execution.
    payload = {
        "schema": "ov1.r4b1c2.package014.qualification-consumption.v1",
        "package_id": profile.PACKAGE014_ID,
        "check_id": check_id,
        "starting_head": LEGACY_STARTING_HEAD,
        "launch_head": launch_head,
        "consumed_at_utc": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
        "attempt_id": str(uuid.uuid4()),
        "qualification_script_sha256": _sha256(Path(__file__)),
        "implementation_file_sha256": _implementation_hashes(),
        "automatic_retry": False,
        "retry_permitted": False,
    }
    encoded = (json.dumps(payload, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode(
        "utf-8"
    )
    _confirm_launch_head(prelaunch_head, _current_git_head())
    flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY
    if hasattr(os, "O_BINARY"):
        flags |= os.O_BINARY
    descriptor = os.open(resolved, flags, 0o600)
    with os.fdopen(descriptor, "wb") as stream:
        stream.write(encoded)
        stream.flush()
        os.fsync(stream.fileno())
    return {
        "path": str(resolved),
        "sha256": hashlib.sha256(encoded).hexdigest(),
        "attempt_id": payload["attempt_id"],
        "starting_head": payload["starting_head"],
        "launch_head": launch_head,
        "consumed_at_utc": payload["consumed_at_utc"],
    }


def _write_result_exclusive(path: Path, result: dict[str, Any]) -> None:
    resolved = _external_qualification_path(path)
    resolved.parent.mkdir(parents=True, exist_ok=True)
    payload = (json.dumps(result, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode(
        "utf-8"
    )
    flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY
    if hasattr(os, "O_BINARY"):
        flags |= os.O_BINARY
    descriptor = os.open(resolved, flags, 0o600)
    with os.fdopen(descriptor, "wb") as stream:
        stream.write(payload)
        stream.flush()
        os.fsync(stream.fileno())


def _read_consumption_marker(
    path: Path,
    *,
    expected_check: str,
    implementation_paths: tuple[str, ...] = IMPLEMENTATION_PATHS,
    starting_head: str = LEGACY_STARTING_HEAD,
) -> dict[str, Any]:
    resolved = _external_qualification_path(path)
    payload = resolved.read_bytes()
    marker = json.loads(payload)
    if (
        not isinstance(marker, dict)
        or marker.get("schema") != "ov1.r4b1c2.package014.qualification-consumption.v1"
        or marker.get("package_id") != profile.PACKAGE014_ID
        or marker.get("check_id") != expected_check
        or marker.get("starting_head") != starting_head
        or GIT_HEAD_PATTERN.fullmatch(str(marker.get("launch_head", ""))) is None
        or GIT_HEAD_PATTERN.fullmatch(str(marker.get("qualification_script_sha256", ""))) is None
        or not isinstance(marker.get("attempt_id"), str)
        or not marker["attempt_id"].strip()
        or marker.get("automatic_retry") is not False
        or marker.get("retry_permitted") is not False
        or not isinstance(marker.get("implementation_file_sha256"), dict)
        or set(marker["implementation_file_sha256"]) != set(implementation_paths)
    ):
        raise QualificationError(f"{expected_check} one-use consumption marker is invalid")
    return {
        "path": str(resolved),
        "sha256": hashlib.sha256(payload).hexdigest(),
        "attempt_id": marker.get("attempt_id"),
        "starting_head": marker["starting_head"],
        "launch_head": marker["launch_head"],
        "qualification_script_sha256": marker["qualification_script_sha256"],
        "consumed_at_utc": marker.get("consumed_at_utc"),
        "implementation_file_sha256": marker["implementation_file_sha256"],
    }


def _spool_root_for(source: Path) -> Path:
    root = source.parent / ".ov1-replay-spools"
    candidates = [path for path in root.iterdir() if path.is_dir() and not path.is_symlink()]
    if len(candidates) != 1:
        raise QualificationError(f"expected one authenticated spool, found {len(candidates)}")
    return candidates[0]


def _make_synthetic_session(directory: Path) -> Path:
    writer = CaptureSessionWriter(
        directory,
        session_id=SYNTHETIC_SESSION_ID,
        capture_config_hash=CONFIG_HASH,
        capture_software_commit="package014-low-resource-qualification",
        source_methods=SOURCE_METHODS,
        max_chunk_bytes=8 * 1024 * 1024,
    )
    base = datetime(2026, 10, 5, 0, 0, tzinfo=UTC)
    for sequence in range(1, RAW_CUTOFF + 1):
        observed_at = base + timedelta(milliseconds=sequence * 100)
        payload = {
            "jsonrpc": "2.0",
            "id": sequence,
            "result": {
                "index_name": "btc_usdc",
                "index_price": 60_000.0 + sequence / 10_000.0,
                "timestamp": int(observed_at.timestamp() * 1000),
            },
        }
        writer.append_market_message(
            raw_payload_text=json.dumps(payload, separators=(",", ":")),
            channel_or_method="public/get_index_price",
            transport="https",
            received_time=observed_at,
            continuity_id="continuity-000",
            connection_id="https-public",
        )
    writer.stop()
    sealed = writer.seal()
    if sealed.record_count != RAW_CUTOFF:
        raise QualificationError(
            f"synthetic session raw record count differs: {sealed.record_count}"
        )
    normalize_session_streaming(writer.directory)
    return writer.directory


def _run_small_replay_smoke(
    *,
    on_ready: Callable[[Mapping[str, Any]], None] | None = None,
    on_progress: Callable[[str, Mapping[str, Any] | None], None] | None = None,
) -> dict[str, Any]:
    wall_started = time.perf_counter_ns()
    cpu_started = time.process_time_ns()
    with tempfile.TemporaryDirectory(prefix="ov1-package014-smoke-") as temporary:
        source_root = Path(temporary) / SYNTHETIC_SESSION_ID
        source_root.mkdir(parents=True)
        source = _make_synthetic_session(source_root)
        source_before = _inventory(source)

        replay_a = VerifiedReplaySession.from_directory(source)
        spool_root = _spool_root_for(source)
        spool_before = _inventory(spool_root)
        spool_manifest_before = spool_manifest_digest(spool_root)
        if on_ready is not None:
            on_ready(
                {
                    "fixture_initialized": True,
                    "resource_accounting_active": True,
                    "fixture_records": RAW_CUTOFF,
                    "fixture_source_identity": replay_a.verified_source_identity,
                    "fixture_inventory_sha256": source_before["sha256"],
                    "spool_manifest_sha256": spool_manifest_before,
                }
            )
        observer = qualification._IncrementalDiagnosticObserver(replay_a)
        proof_a = qualification._traverse(
            replay_a,
            traversal=1,
            cutoffs=(RAW_CUTOFF,),
            diagnostics=qualification._diagnostics,
            diagnostic_observer=observer,
        )
        if on_progress is not None:
            on_progress("TRAVERSAL_A_COMPLETE", {"raw_records": proof_a.raw_steps})
        replay_b = VerifiedReplaySession.from_directory(source)
        proof_b = qualification._traverse(
            replay_b,
            traversal=2,
            cutoffs=(RAW_CUTOFF,),
            foreign_views=proof_a.views,
            incremental_prefix_digests=False,
        )
        if on_progress is not None:
            on_progress("TRAVERSAL_B_COMPLETE", {"raw_records": proof_b.raw_steps})
        qualification._compare_traversals(proof_a, proof_b)
        legacy_diagnostics = qualification._diagnostics(replay_b, replay_b.authoritative_view())
        incremental_diagnostics = proof_a.diagnostics[str(RAW_CUTOFF)]
        if incremental_diagnostics != legacy_diagnostics:
            raise QualificationError("incremental and legacy diagnostic outputs differ")
        qualification._assert_nonpromotional_diagnostics(incremental_diagnostics)

        binding_a = qualification._canonical_view_bindings(proof_a)
        binding_b = qualification._canonical_view_bindings(proof_b)
        if binding_a != binding_b:
            raise QualificationError("canonical view bindings differ between digest paths")
        prefix_a = binding_a[str(RAW_CUTOFF)]["prefix_sha256"]
        prefix_b = binding_b[str(RAW_CUTOFF)]["prefix_sha256"]
        if prefix_a != prefix_b:
            raise QualificationError("incremental canonical prefix digest differs from legacy")
        if (
            proof_a.raw_steps != RAW_CUTOFF
            or proof_b.raw_steps != RAW_CUTOFF
            or proof_a.eof_observed is not True
            or proof_b.eof_observed is not True
        ):
            raise QualificationError("small replay smoke missed the exact cutoff or EOF")

        source_after = _inventory(source)
        spool_after = _inventory(spool_root)
        spool_manifest_after = spool_manifest_digest(spool_root)
        if source_before != source_after:
            raise QualificationError("synthetic source changed during authenticated replay")
        if spool_before != spool_after or spool_manifest_before != spool_manifest_after:
            raise QualificationError("authenticated replay spool changed during traversal")
        if replay_a.verified_source_identity != replay_b.verified_source_identity:
            raise QualificationError("independent replay issuers have different source identity")

        if on_progress is not None:
            on_progress("REPLAY_SMOKE_VERIFIED", {"raw_records": RAW_CUTOFF})

        wall_seconds = (time.perf_counter_ns() - wall_started) / 1_000_000_000
        cpu_seconds = (time.process_time_ns() - cpu_started) / 1_000_000_000
        current_rss, peak_rss = _working_set_bytes()
        diag_bytes = json.dumps(
            incremental_diagnostics,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        ).encode("utf-8")
        return {
            "result": "PASS",
            "check": "SMALL_REPLAY_FUNCTIONAL_SMOKE",
            "raw_cutoff": RAW_CUTOFF,
            "synthetic_session_id": SYNTHETIC_SESSION_ID,
            "synthetic_source_identity": replay_a.verified_source_identity,
            "source_file_count": source_before["file_count"],
            "source_bytes": source_before["total_bytes"],
            "source_inventory_sha256_before": source_before["sha256"],
            "source_inventory_sha256_after": source_after["sha256"],
            "source_unchanged": source_before == source_after,
            "spool_manifest_sha256_before": spool_manifest_before,
            "spool_manifest_sha256_after": spool_manifest_after,
            "spool_inventory_sha256_before": spool_before["sha256"],
            "spool_inventory_sha256_after": spool_after["sha256"],
            "spool_unchanged": spool_before == spool_after,
            "traversal_a_raw_records": proof_a.raw_steps,
            "traversal_b_raw_records": proof_b.raw_steps,
            "traversal_a_eof": proof_a.eof_observed,
            "traversal_b_eof": proof_b.eof_observed,
            "distinct_replay_issuers": proof_a.issuer_identity != proof_b.issuer_identity,
            "canonical_output_equal": proof_a.checkpoints == proof_b.checkpoints
            and binding_a == binding_b,
            "incremental_prefix_digest_sha256": prefix_a,
            "legacy_prefix_digest_sha256": prefix_b,
            "incremental_prefix_digest_equal": prefix_a == prefix_b,
            "diagnostics_equal": incremental_diagnostics == legacy_diagnostics,
            "diagnostics_sha256": hashlib.sha256(diag_bytes).hexdigest(),
            "diagnostic_cutoff_count": len(incremental_diagnostics),
            "preserved_source_read": False,
            "full_measurement_workload": False,
            "package013_retry": False,
            "package014_measurement": False,
            "wall_seconds": round(wall_seconds, 6),
            "process_cpu_seconds": round(cpu_seconds, 6),
            "current_working_set_bytes_at_end": current_rss,
            "process_peak_working_set_bytes": peak_rss,
        }


def _sha256(path: Path) -> str:
    if path.is_symlink() or not path.is_file():
        raise QualificationError(f"qualification evidence is missing or linked: {path}")
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _write_qualification_receipt(
    cpu_path: Path,
    smoke_path: Path,
    cpu_marker_path: Path,
    smoke_marker_path: Path,
    deterministic_path: Path,
) -> dict[str, Any]:
    cpu_path = _external_qualification_path(cpu_path)
    smoke_path = _external_qualification_path(smoke_path)
    cpu_marker = _read_consumption_marker(cpu_marker_path, expected_check="CPU_CONTROL_SYNTHETIC")
    smoke_marker = _read_consumption_marker(
        smoke_marker_path, expected_check="SMALL_REPLAY_FUNCTIONAL_SMOKE"
    )
    deterministic_path = _external_qualification_path(deterministic_path)
    launch_head = _confirm_launch_head(_current_git_head(), cpu_marker["launch_head"])
    _confirm_launch_head(launch_head, smoke_marker["launch_head"])
    deterministic_bytes = deterministic_path.read_bytes()
    deterministic = json.loads(deterministic_bytes)
    if not isinstance(deterministic, dict):
        raise QualificationError("deterministic verification receipt must be a JSON object")
    deterministic_checks = deterministic.get("checks") if isinstance(deterministic, dict) else None
    if not isinstance(deterministic_checks, list):
        raise QualificationError("deterministic verification receipt has no check list")
    deterministic_code_hashes = (
        deterministic.get("implementation_file_sha256") if isinstance(deterministic, dict) else None
    )
    check_ids = (
        {row.get("check_id") for row in deterministic_checks if isinstance(row, dict)}
        if isinstance(deterministic_checks, list)
        else set()
    )
    if (
        not isinstance(deterministic, dict)
        or deterministic.get("schema") != "ov1.r4b1c2.package014.deterministic-verification.v1"
        or deterministic.get("result") != "PASS"
        or deterministic.get("starting_head") != STARTING_HEAD
        or not isinstance(deterministic_code_hashes, dict)
        or set(deterministic_code_hashes) != set(IMPLEMENTATION_PATHS)
        or deterministic_code_hashes != _implementation_hashes()
        or cpu_marker["implementation_file_sha256"] != deterministic_code_hashes
        or smoke_marker["implementation_file_sha256"] != deterministic_code_hashes
        or cpu_marker["qualification_script_sha256"]
        != deterministic_code_hashes.get("tests/test_r4b1c2_low_resource_v1.ps1")
        or smoke_marker["qualification_script_sha256"]
        != deterministic_code_hashes.get("tools/market_data/qualify_r4b1c2_package014.py")
        or check_ids != EXPECTED_DETERMINISTIC_CHECKS
        or any(
            not isinstance(row, dict) or row.get("result") != "PASS" or row.get("exit_code") != 0
            for row in deterministic_checks
        )
    ):
        raise QualificationError("deterministic verification receipt is incomplete or failed")
    cpu = json.loads(cpu_path.read_text(encoding="utf-8"))
    smoke = json.loads(smoke_path.read_text(encoding="utf-8"))
    if (
        cpu.get("result") != "PASS"
        or cpu.get("check") != "CPU_CONTROL_SYNTHETIC"
        or cpu.get("attempt_id") != cpu_marker["attempt_id"]
        or float(cpu.get("elapsed_seconds", 10.0)) >= 10.0
        or cpu.get("process_accounting_closed") is not True
        or cpu.get("one_logical_core_equivalent_not_exceeded") is not True
        or cpu.get("cpu_rate_control_flags") != 5
        or cpu.get("priority_class") != "BELOW_NORMAL"
        or cpu.get("process_priority_class") != 16384
        or cpu.get("process_priority_configured_for_child") is not True
        or cpu.get("all_retained_processes_below_normal") is not True
        or cpu.get("parent_descendant_in_same_job") is not True
        or cpu.get("configured_thread_policy") != profile.LOW_RESOURCE_V1_THREAD_ENVIRONMENT
        or not profile.low_resource_v1_actual_writer_environment_valid(cpu)
        or cpu.get("consumption_marker_sha256") != cpu_marker["sha256"]
        or not _cpu_job_process_accounting_closed(cpu)
        or cpu.get("final_active_processes") != 0
    ):
        raise QualificationError("CPU-control synthetic result failed its fixed limits")
    if (
        smoke.get("result") != "PASS"
        or smoke.get("check") != "SMALL_REPLAY_FUNCTIONAL_SMOKE"
        or smoke.get("attempt_id") != smoke_marker["attempt_id"]
        or smoke.get("raw_cutoff") != RAW_CUTOFF
        or smoke.get("canonical_output_equal") is not True
        or smoke.get("incremental_prefix_digest_equal") is not True
        or smoke.get("diagnostics_equal") is not True
        or smoke.get("source_unchanged") is not True
        or smoke.get("spool_unchanged") is not True
        or smoke.get("distinct_replay_issuers") is not True
        or smoke.get("traversal_a_raw_records") != RAW_CUTOFF
        or smoke.get("traversal_b_raw_records") != RAW_CUTOFF
        or not isinstance(smoke.get("process_peak_working_set_bytes"), int)
        or not 0 < smoke.get("process_peak_working_set_bytes") <= profile.RSS_CAP_BYTES
        or smoke.get("preserved_source_read") is not False
        or smoke.get("full_measurement_workload") is not False
        or smoke.get("package013_retry") is not False
        or smoke.get("package014_measurement") is not False
        or smoke.get("consumption_marker_sha256") != smoke_marker["sha256"]
    ):
        raise QualificationError("small replay smoke failed its exact equivalence/integrity checks")

    code_hashes = dict(deterministic_code_hashes)
    cpu_bytes = cpu_path.read_bytes()
    smoke_bytes = smoke_path.read_bytes()
    cpu_result_sha256 = hashlib.sha256(cpu_bytes).hexdigest()
    smoke_result_sha256 = hashlib.sha256(smoke_bytes).hexdigest()
    receipt = {
        "schema": "ov1.r4b1c2.package014.low-resource-qualification.v1",
        "verdict": "PASS",
        "starting_head": STARTING_HEAD,
        "launch_head": launch_head,
        "implementation_file_sha256": code_hashes,
        "resource_profile": "LOW_RESOURCE_V1",
        "cpu_control_synthetic": {
            "result": cpu,
            "result_path": str(cpu_path),
            "result_sha256": cpu_result_sha256,
            "consumption_marker": cpu_marker,
            "maximum_elapsed_seconds": 10,
        },
        "small_replay_smoke": {
            "result": smoke,
            "result_path": str(smoke_path),
            "result_sha256": smoke_result_sha256,
            "consumption_marker": smoke_marker,
            "raw_cutoff": RAW_CUTOFF,
        },
        "deterministic_verification": {
            "result": "PASS",
            "path": str(deterministic_path),
            "sha256": hashlib.sha256(deterministic_bytes).hexdigest(),
            "receipt": deterministic,
        },
        "source_verify_spool_build_single_pass": dict(
            profile.SOURCE_VERIFY_SPOOL_BUILD_SINGLE_PASS
        ),
        "measurement_launched": False,
        "network_accessed": False,
        "preserved_source_read": False,
        "full_measurement_workload": False,
        "package013_retry": False,
        "package014_measurement": False,
        "owner_authorization_created": False,
        "package014_measurement_consumption_marker_created": False,
        "R4B2_READY": "NO",
        "LIVE": "BLOCKED",
        "created_at_utc": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
    }
    receipt_path = ROOT / profile.PACKAGE014_QUALIFICATION_RECEIPT
    receipt_path.parent.mkdir(parents=True, exist_ok=False)
    payload = (json.dumps(receipt, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode(
        "utf-8"
    )
    with receipt_path.open("xb") as stream:
        stream.write(payload)
        stream.flush()
        os.fsync(stream.fileno())
    return {
        "result": "PASS",
        "starting_head": STARTING_HEAD,
        "launch_head": launch_head,
        "receipt_path": receipt_path.relative_to(ROOT).as_posix(),
        "receipt_sha256": hashlib.sha256(payload).hexdigest(),
        "cpu_result_sha256": cpu_result_sha256,
        "smoke_result_sha256": smoke_result_sha256,
        "cpu_consumption_marker_sha256": cpu_marker["sha256"],
        "smoke_consumption_marker_sha256": smoke_marker["sha256"],
        "LOW_RESOURCE_V1": "PASS",
        "measurement_launched": False,
        "R4B2_READY": "NO",
        "LIVE": "BLOCKED",
    }


def _read_direct_consumption_marker(path: Path) -> dict[str, Any]:
    resolved = _external_qualification_path(path)
    payload = resolved.read_bytes()
    marker = json.loads(payload)
    if not isinstance(marker, dict):
        raise QualificationError("direct Python one-use marker must be a JSON object")
    hashes = marker.get("implementation_file_sha256")
    try:
        UUID(str(marker.get("attempt_id", "")))
    except ValueError as exc:
        raise QualificationError("direct Python marker attempt identity is not a UUID") from exc
    if (
        marker.get("schema") != "ov1.r4b1c2.package014.direct-python-consumption.v1"
        or marker.get("package_id") != profile.PACKAGE014_ID
        or marker.get("check_id") != "DIRECT_PYTHON_RESOURCE_REPLAY_SMOKE"
        or marker.get("source_id") != profile.SOURCE_ID
        or marker.get("source_identity") != profile.SOURCE_IDENTITY
        or marker.get("starting_head") != DIRECT_STARTING_HEAD
        or GIT_HEAD_PATTERN.fullmatch(str(marker.get("launch_head", ""))) is None
        or marker.get("attempt_consumed") is not True
        or marker.get("child_creation_authorized") is not True
        or marker.get("owner_initiated") is not True
        or marker.get("owner_measurement_authorization_created") is not False
        or marker.get("automatic_retry") is not False
        or marker.get("retry_permitted") is not False
        or marker.get("measurement_launched") is not False
        or marker.get("package014_measurement") is not False
        or not isinstance(hashes, dict)
        or set(hashes) != set(DIRECT_IMPLEMENTATION_PATHS)
        or hashes != _direct_implementation_hashes()
        or marker.get("qualification_script_sha256")
        != hashes.get("tools/market_data/run_r4b1c2_direct_python_resource_qualification.ps1")
    ):
        raise QualificationError("direct Python one-use marker is invalid or code identity changed")
    return {
        "path": str(resolved),
        "sha256": hashlib.sha256(payload).hexdigest(),
        "attempt_id": marker["attempt_id"],
        "starting_head": marker["starting_head"],
        "launch_head": marker["launch_head"],
        "consumed_at_utc": marker.get("consumed_at_utc"),
        "implementation_file_sha256": hashes,
    }


def _write_direct_python_qualification_receipt(
    direct_result_path: Path,
    direct_marker_path: Path,
    deterministic_path: Path,
) -> dict[str, Any]:
    direct_result_path = _external_qualification_path(direct_result_path)
    direct_marker = _read_direct_consumption_marker(direct_marker_path)
    deterministic_path = _external_qualification_path(deterministic_path)
    launch_head = _confirm_launch_head(direct_marker["launch_head"], _current_git_head())
    implementation_hashes = _direct_implementation_hashes()
    deterministic_bytes = deterministic_path.read_bytes()
    deterministic = json.loads(deterministic_bytes)
    if not isinstance(deterministic, dict):
        raise QualificationError("direct qualification verification receipt must be a JSON object")
    checks = deterministic.get("checks")
    hashes = deterministic.get("implementation_file_sha256")
    check_ids = (
        {row.get("check_id") for row in checks if isinstance(row, dict)}
        if isinstance(checks, list)
        else set()
    )
    if (
        deterministic.get("schema") != "ov1.r4b1c2.package014.deterministic-verification.v1"
        or deterministic.get("result") != "PASS"
        or deterministic.get("starting_head") != DIRECT_STARTING_HEAD
        or not isinstance(hashes, dict)
        or set(hashes) != set(DIRECT_IMPLEMENTATION_PATHS)
        or hashes != implementation_hashes
        or check_ids != EXPECTED_DIRECT_DETERMINISTIC_CHECKS
        or not isinstance(checks, list)
        or any(
            not isinstance(row, dict) or row.get("result") != "PASS" or row.get("exit_code") != 0
            for row in checks
        )
    ):
        raise QualificationError("direct qualification deterministic verification is incomplete")

    result_bytes = direct_result_path.read_bytes()
    direct_result = json.loads(result_bytes)
    if not isinstance(direct_result, dict):
        raise QualificationError("direct Python terminal result must be a JSON object")
    from tools.market_data.r4b1c2_direct_python_resource_qualification import (
        validate_terminal_result,
    )

    violations = validate_terminal_result(
        direct_result,
        expected_launch_head=launch_head,
        expected_attempt_id=direct_marker["attempt_id"],
        expected_implementation_hashes=implementation_hashes,
    )
    if (
        violations
        or direct_result.get("consumption_marker_sha256") != direct_marker["sha256"]
        or Path(str(direct_result.get("result_path", ""))).resolve() != direct_result_path
        or direct_result.get("one_use_consumed") is not True
    ):
        details = ", ".join(violations) if violations else "result/marker binding mismatch"
        raise QualificationError(f"direct Python result failed its fixed contract: {details}")

    result_sha256 = hashlib.sha256(result_bytes).hexdigest()
    receipt = {
        "schema": "ov1.r4b1c2.package014.low-resource-qualification.v2",
        "verdict": "PASS",
        "starting_head": DIRECT_STARTING_HEAD,
        "launch_head": launch_head,
        "implementation_file_sha256": implementation_hashes,
        "resource_profile": "LOW_RESOURCE_V1",
        "qualification_method": "DIRECT_PYTHON_RESOURCE_REPLAY_SMOKE",
        "package_sha256": None,
        "package_sha256_status": "NOT_AVAILABLE_PACKAGE014_NOT_PREPARED",
        "direct_python_resource_qualification": {
            "result": direct_result,
            "result_path": str(direct_result_path),
            "result_sha256": result_sha256,
            "consumption_marker": direct_marker,
        },
        "deterministic_verification": {
            "result": "PASS",
            "path": str(deterministic_path),
            "sha256": hashlib.sha256(deterministic_bytes).hexdigest(),
            "receipt": deterministic,
        },
        "source_verify_spool_build_single_pass": dict(
            profile.SOURCE_VERIFY_SPOOL_BUILD_SINGLE_PASS
        ),
        "measurement_launched": False,
        "network_accessed": False,
        "preserved_source_read": False,
        "full_measurement_workload": False,
        "package013_retry": False,
        "package014_measurement": False,
        "owner_authorization_created": False,
        "package014_measurement_consumption_marker_created": False,
        "R4B2_READY": "NO",
        "LIVE": "BLOCKED",
        "created_at_utc": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
    }
    receipt_path = ROOT / profile.PACKAGE014_QUALIFICATION_RECEIPT
    receipt_path.parent.mkdir(parents=True, exist_ok=False)
    payload = (json.dumps(receipt, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode(
        "utf-8"
    )
    with receipt_path.open("xb") as stream:
        stream.write(payload)
        stream.flush()
        os.fsync(stream.fileno())
    return {
        "result": "PASS",
        "starting_head": DIRECT_STARTING_HEAD,
        "launch_head": launch_head,
        "receipt_path": receipt_path.relative_to(ROOT).as_posix(),
        "receipt_sha256": hashlib.sha256(payload).hexdigest(),
        "direct_result_sha256": result_sha256,
        "direct_consumption_marker_sha256": direct_marker["sha256"],
        "R4B2_READY": "NO",
        "LIVE": "BLOCKED",
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--small-replay-smoke", action="store_true")
    mode.add_argument("--finalize", action="store_true")
    mode.add_argument("--finalize-direct-python", action="store_true")
    parser.add_argument("--result-json", type=Path)
    parser.add_argument("--consumption-marker", type=Path)
    parser.add_argument("--cpu-result", type=Path)
    parser.add_argument("--smoke-result", type=Path)
    parser.add_argument("--cpu-consumption-marker", type=Path)
    parser.add_argument("--smoke-consumption-marker", type=Path)
    parser.add_argument("--deterministic-results", type=Path)
    parser.add_argument("--direct-python-result", type=Path)
    parser.add_argument("--direct-python-consumption-marker", type=Path)
    args = parser.parse_args()
    try:
        if args.small_replay_smoke:
            prelaunch_head = _current_git_head()
            if args.result_json is None or args.consumption_marker is None:
                parser.error("--small-replay-smoke requires --result-json and --consumption-marker")
            resolved_result = _external_qualification_path(args.result_json)
            resolved_marker = _external_qualification_path(args.consumption_marker)
            if resolved_result.exists() or resolved_marker.exists():
                raise QualificationError(
                    "small replay smoke result or one-use marker already exists"
                )
            marker = _write_consumption_marker(
                args.consumption_marker,
                check_id="SMALL_REPLAY_FUNCTIONAL_SMOKE",
                prelaunch_head=prelaunch_head,
            )
            result = _run_small_replay_smoke()
            result["starting_head"] = STARTING_HEAD
            result["launch_head"] = marker["launch_head"]
            result["attempt_id"] = marker["attempt_id"]
            result["consumption_marker_sha256"] = marker["sha256"]
            _write_result_exclusive(args.result_json, result)
        elif args.finalize_direct_python:
            if (
                args.direct_python_result is None
                or args.direct_python_consumption_marker is None
                or args.deterministic_results is None
            ):
                parser.error(
                    "--finalize-direct-python requires direct result, one-use marker, "
                    "and deterministic results"
                )
            result = _write_direct_python_qualification_receipt(
                args.direct_python_result,
                args.direct_python_consumption_marker,
                args.deterministic_results,
            )
        else:
            if (
                args.cpu_result is None
                or args.smoke_result is None
                or args.cpu_consumption_marker is None
                or args.smoke_consumption_marker is None
                or args.deterministic_results is None
            ):
                parser.error(
                    "--finalize requires CPU/smoke result paths and both consumption markers"
                )
            result = _write_qualification_receipt(
                args.cpu_result,
                args.smoke_result,
                args.cpu_consumption_marker,
                args.smoke_consumption_marker,
                args.deterministic_results,
            )
        print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    except (OSError, ValueError, QualificationError, TypeError) as exc:
        print(f"PACKAGE014_QUALIFICATION=FAIL: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
