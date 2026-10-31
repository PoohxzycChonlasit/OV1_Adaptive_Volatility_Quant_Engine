"""Direct-Python bounded resource qualification contract and workload entrypoint."""

from __future__ import annotations

import ctypes
import hashlib
import json
import math
import os
import re
import sys
from collections.abc import Callable, Iterator, Mapping
from contextlib import ExitStack, contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from unittest.mock import patch
from uuid import UUID

SCHEMA = "ov1.r4b1c2.direct-python-resource-qualification-result.v1"
WORKLOAD = "RESOURCE_REPLAY_SMOKE"
MODE = "DIRECT_PYTHON_RESOURCE_QUALIFICATION"
THREAD_ENVIRONMENT = (
    "OMP_NUM_THREADS",
    "OPENBLAS_NUM_THREADS",
    "MKL_NUM_THREADS",
    "NUMEXPR_NUM_THREADS",
    "BLIS_NUM_THREADS",
)
MAX_RESULT_BYTES = 1_048_576
MAX_PROGRESS_BYTES = 16_384
MAX_ERROR_TEXT = 512
HEAD_PATTERN = re.compile(r"^[0-9a-f]{40,64}$")


def canonical_json_bytes(value: Mapping[str, Any]) -> bytes:
    """Serialize a bounded contract value deterministically."""
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")


def argument_sha256(arguments: list[str]) -> str:
    """Hash exact argv tokens without persisting potentially sensitive command text."""
    return hashlib.sha256(canonical_json_bytes({"argv": arguments})).hexdigest()


def direct_python_argument_tokens(
    *,
    launch_head: str,
    wrapper_pid: int,
    attempt_id: str,
    ready_path: str,
    progress_path: str,
    result_path: str,
) -> tuple[str, ...]:
    """Return the fixed profile-module invocation used by the native root process."""
    return (
        "-m",
        "tools.market_data.profile_r4b1c2_resource_gap009",
        "--direct-python-resource-qualification",
        "--expected-head",
        launch_head,
        "--wrapper-pid",
        str(wrapper_pid),
        "--attempt-id",
        attempt_id,
        "--ready-path",
        ready_path,
        "--progress-path",
        progress_path,
        "--result-path",
        result_path,
    )


def actual_thread_environment(environ: Mapping[str, str | None]) -> dict[str, str | None]:
    """Capture only the five allowed actual runtime environment values."""
    return {name: environ.get(name) for name in THREAD_ENVIRONMENT}


def _safe_artifact_path(path: Path) -> Path:
    local_app_data = os.environ.get("LOCALAPPDATA")
    if not local_app_data:
        raise ValueError("LOCALAPPDATA is unavailable for direct qualification evidence")
    root = Path(local_app_data, "OV1").resolve(strict=True)
    resolved = path.resolve(strict=False)
    if not path.is_absolute() or root not in resolved.parents:
        raise ValueError("direct qualification artifacts must remain below LOCALAPPDATA\\OV1")
    if path.is_symlink() or path.parent.is_symlink():
        raise ValueError("direct qualification artifact path contains a symbolic link")
    if not path.parent.is_dir():
        raise ValueError("direct qualification attempt directory is unavailable")
    if path.exists():
        raise ValueError("direct qualification artifact already exists")
    return path


def _write_exclusive(path: Path, value: Mapping[str, Any], maximum_bytes: int) -> None:
    payload = canonical_json_bytes(value) + b"\n"
    if len(payload) > maximum_bytes:
        raise ValueError("direct qualification artifact exceeds its fixed size bound")
    target = _safe_artifact_path(path)
    descriptor = os.open(target, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    try:
        with os.fdopen(descriptor, "wb", closefd=False) as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
    finally:
        os.close(descriptor)


def _append_progress(path: Path, value: Mapping[str, Any]) -> None:
    payload = canonical_json_bytes(value) + b"\n"
    target = path.resolve(strict=False)
    local_app_data = os.environ.get("LOCALAPPDATA")
    if not local_app_data or Path(local_app_data, "OV1").resolve(strict=True) not in target.parents:
        raise ValueError("direct qualification progress must remain below LOCALAPPDATA\\OV1")
    if path.is_symlink() or path.parent.is_symlink() or not path.parent.is_dir():
        raise ValueError("direct qualification progress path is unsafe")
    current_size = path.stat().st_size if path.exists() else 0
    if current_size + len(payload) > MAX_PROGRESS_BYTES:
        raise ValueError("direct qualification progress trace exceeds its fixed size bound")
    descriptor = os.open(path, os.O_CREAT | os.O_APPEND | os.O_WRONLY, 0o600)
    try:
        with os.fdopen(descriptor, "ab", closefd=False) as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
    finally:
        os.close(descriptor)


def _current_creation_filetime() -> int:
    if os.name != "nt":
        raise OSError("direct qualification process identity is Windows-only")

    class FileTime(ctypes.Structure):
        _fields_ = [("low", ctypes.c_uint32), ("high", ctypes.c_uint32)]

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    get_times = kernel32.GetProcessTimes
    get_times.argtypes = [
        ctypes.c_void_p,
        ctypes.POINTER(FileTime),
        ctypes.POINTER(FileTime),
        ctypes.POINTER(FileTime),
        ctypes.POINTER(FileTime),
    ]
    get_times.restype = ctypes.c_int
    created, exited, kernel, user = FileTime(), FileTime(), FileTime(), FileTime()
    process = kernel32.GetCurrentProcess()
    if not get_times(
        process,
        ctypes.byref(created),
        ctypes.byref(exited),
        ctypes.byref(kernel),
        ctypes.byref(user),
    ):
        raise ctypes.WinError(ctypes.get_last_error())
    return (int(created.high) << 32) | int(created.low)


def _identity_payload() -> dict[str, int]:
    return {
        "pid": os.getpid(),
        "parent_pid": os.getppid(),
        "creation_filetime": _current_creation_filetime(),
    }


@contextmanager
def _network_disabled() -> Iterator[None]:
    """Block socket creation/connect and URL entry points for this local smoke."""

    def blocked(*_args: Any, **_kwargs: Any) -> Any:
        raise RuntimeError("network access is disabled for direct local qualification")

    with ExitStack() as stack:
        for target in (
            "socket.create_connection",
            "socket.getaddrinfo",
            "socket.socket.connect",
            "socket.socket.connect_ex",
            "urllib.request.urlopen",
            "http.client.HTTPConnection.connect",
            "http.client.HTTPSConnection.connect",
        ):
            stack.enter_context(patch(target, side_effect=blocked))
        yield


def run_workload(
    *,
    attempt_id: str,
    launch_head: str,
    wrapper_pid: int,
    ready_path: Path,
    progress_path: Path,
    result_path: Path,
    smoke_runner: Callable[..., dict[str, Any]],
) -> dict[str, Any]:
    """Run the existing local synthetic replay smoke as the constrained Python root."""
    try:
        attempt_id = str(UUID(attempt_id))
    except ValueError as exc:
        raise ValueError("attempt identity is not a canonical UUID") from exc
    if HEAD_PATTERN.fullmatch(launch_head) is None or wrapper_pid <= 0:
        raise ValueError("direct qualification provenance is malformed")
    identity = _identity_payload()
    if identity["parent_pid"] != wrapper_pid:
        raise ValueError("direct Python parent PID differs from the operator wrapper")
    actual_environment = actual_thread_environment(os.environ)
    configured_environment = {name: "1" for name in THREAD_ENVIRONMENT}
    progress_sequence = 0
    ready_written = False

    def progress(state: str, *, detail: Mapping[str, Any] | None = None) -> None:
        nonlocal progress_sequence
        row: dict[str, Any] = {
            "schema": "ov1.r4b1c2.direct-python-progress.v1",
            "attempt_id": attempt_id,
            "launch_head": launch_head,
            "pid": identity["pid"],
            "creation_filetime": identity["creation_filetime"],
            "sequence": progress_sequence,
            "state": state,
            "observed_at_utc": datetime.now(UTC).isoformat(),
        }
        if detail is not None:
            row["detail"] = dict(detail)
        _append_progress(progress_path, row)
        progress_sequence += 1

    def ready(detail: Mapping[str, Any]) -> None:
        nonlocal ready_written
        if ready_written:
            raise ValueError("direct Python readiness may be published only once")
        readiness = {
            "schema": "ov1.r4b1c2.direct-python-readiness.v1",
            "state": "DIRECT_PYTHON_READY",
            "workload": WORKLOAD,
            "package_id": "OV1-001-R4B1C2-INSTRUMENTED-RESOURCE-GAP-014",
            "source_id": "20260930T120436Z-adc7adb1b7",
            "source_identity": "6ae97bf0d0f9284e545cf6b95f3da055eeafb95388a23ae9509f4dddb598a367",
            "attempt_id": attempt_id,
            "launch_head": launch_head,
            "identity": identity,
            "actual_thread_environment": actual_environment,
            "configured_thread_policy": configured_environment,
            "environment_binding": {
                "evidence_source": "DIRECT_PYTHON_SELF_REPORT",
                "attempt_id": attempt_id,
                "python_pid": identity["pid"],
                "parent_pid": identity["parent_pid"],
                "creation_filetime": identity["creation_filetime"],
            },
            "detail": dict(detail),
            "observed_at_utc": datetime.now(UTC).isoformat(),
        }
        _write_exclusive(ready_path, readiness, MAX_RESULT_BYTES)
        ready_written = True
        progress("DIRECT_PYTHON_READY", detail=detail)

    def advance(state: str, detail: Mapping[str, Any] | None = None) -> None:
        if not ready_written:
            raise ValueError("direct Python progress cannot precede readiness")
        progress(state, detail=detail)

    try:
        with _network_disabled():
            smoke = smoke_runner(on_ready=ready, on_progress=advance)
        if not ready_written:
            raise ValueError("bounded replay smoke completed without direct Python readiness")
        payload = {
            "schema": SCHEMA,
            "result": "PASS" if smoke.get("result") == "PASS" else "FAIL",
            "check": "DIRECT_PYTHON_RESOURCE_REPLAY_SMOKE",
            "failure_code": None if smoke.get("result") == "PASS" else "WORKLOAD_FAILED",
            "workload": WORKLOAD,
            "package_id": "OV1-001-R4B1C2-INSTRUMENTED-RESOURCE-GAP-014",
            "source_id": "20260930T120436Z-adc7adb1b7",
            "source_identity": "6ae97bf0d0f9284e545cf6b95f3da055eeafb95388a23ae9509f4dddb598a367",
            "attempt_id": attempt_id,
            "launch_head": launch_head,
            "identity": identity,
            "actual_thread_environment": actual_environment,
            "configured_thread_policy": configured_environment,
            "environment_binding": {
                "evidence_source": "DIRECT_PYTHON_SELF_REPORT",
                "attempt_id": attempt_id,
                "python_pid": identity["pid"],
                "parent_pid": identity["parent_pid"],
                "creation_filetime": identity["creation_filetime"],
            },
            "readiness_state": "DIRECT_PYTHON_READY",
            "readiness_observed": ready_written,
            "workload_result": smoke,
            "temporary_workspace_cleaned": True,
            "preserved_source_read": False,
            "full_measurement_workload": False,
            "package014_measurement": False,
            "measurement_launched": False,
            "network_accessed": False,
            "private_api_accessed": False,
            "account_accessed": False,
            "orders_placed": False,
            "trading_enabled": False,
            "promotion_enabled": False,
            "r4b2_launched": False,
            "R4B2_READY": "NO",
            "LIVE": "BLOCKED",
            "completed_at_utc": datetime.now(UTC).isoformat(),
        }
        progress("RESOURCE_REPLAY_SMOKE_COMPLETE", detail={"result": payload["result"]})
        _write_exclusive(result_path, payload, MAX_RESULT_BYTES)
        return payload
    except Exception as exc:
        failure = {
            "schema": SCHEMA,
            "result": "FAIL",
            "check": "DIRECT_PYTHON_RESOURCE_REPLAY_SMOKE",
            "failure_code": "WORKLOAD_FAILED" if ready_written else "PYTHON_STARTUP_FAILED",
            "error_type": type(exc).__name__[:80],
            "error_message": str(exc)[:MAX_ERROR_TEXT],
            "attempt_id": attempt_id,
            "launch_head": launch_head,
            "identity": identity,
            "readiness_state": "DIRECT_PYTHON_READY" if ready_written else "NOT_READY",
            "preserved_source_read": False,
            "package014_measurement": False,
            "measurement_launched": False,
            "network_accessed": False,
            "private_api_accessed": False,
            "account_accessed": False,
            "orders_placed": False,
            "trading_enabled": False,
            "promotion_enabled": False,
            "r4b2_launched": False,
            "R4B2_READY": "NO",
            "LIVE": "BLOCKED",
            "completed_at_utc": datetime.now(UTC).isoformat(),
        }
        _write_exclusive(result_path, failure, MAX_RESULT_BYTES)
        return failure


def validate_terminal_result(
    result: Any,
    *,
    expected_launch_head: str,
    expected_attempt_id: str,
    expected_implementation_hashes: Mapping[str, str] | None = None,
) -> tuple[str, ...]:
    """Return all fail-closed Package014 direct-qualification contract violations."""
    if not isinstance(result, dict):
        return ("RESULT_NOT_OBJECT",)
    from tools.market_data import profile_r4b1c2_resource_gap009 as profile

    failures: list[str] = []

    def require(condition: bool, code: str) -> None:
        if not condition:
            failures.append(code)

    identity = result.get("process_identity")
    process = result.get("process_accounting")
    job = result.get("job_accounting")
    cpu = result.get("cpu_accounting")
    memory = result.get("memory_accounting")
    io = result.get("io_accounting")
    readiness = result.get("readiness")
    smoke = result.get("workload_result")
    policy = result.get("resource_policy")
    timing = result.get("timing")
    safety = result.get("safety")
    provenance = result.get("provenance")
    accounting_closed = result.get("accounting_closed")

    require(result.get("schema") == SCHEMA, "RESULT_SCHEMA_INVALID")
    require(result.get("verdict") == "PASS", "RESULT_NOT_PASS")
    require(result.get("workload") == WORKLOAD, "WORKLOAD_CLASS_INVALID")
    require(result.get("attempt_id") == expected_attempt_id, "ATTEMPT_ID_MISMATCH")
    require(result.get("launch_head") == expected_launch_head, "LAUNCH_HEAD_MISMATCH")
    require(result.get("package_id") == profile.PACKAGE014_ID, "PACKAGE_ID_MISMATCH")
    require(result.get("package_sha256") is None, "PACKAGE_SHA256_UNEXPECTED")
    require(
        result.get("package_sha256_status") == "NOT_AVAILABLE_PACKAGE014_NOT_PREPARED",
        "PACKAGE_SHA256_STATUS_INVALID",
    )
    require(result.get("source_id") == profile.SOURCE_ID, "SOURCE_ID_MISMATCH")
    require(result.get("source_identity") == profile.SOURCE_IDENTITY, "SOURCE_IDENTITY_MISMATCH")
    require(result.get("one_use_consumed") is True, "ONE_USE_NOT_CONSUMED")
    require(result.get("retry_permitted") is False, "RETRY_NOT_PROHIBITED")
    require(result.get("automatic_retry") is False, "AUTOMATIC_RETRY_NOT_PROHIBITED")
    require(result.get("temporary_workspace_cleaned") is True, "TEMPORARY_WORKSPACE_NOT_CLEANED")
    require(result.get("evidence_durable") is True, "EVIDENCE_NOT_DURABLE")
    require(isinstance(provenance, dict), "PROVENANCE_MISSING")
    if isinstance(provenance, dict):
        require(provenance.get("launch_head") == expected_launch_head, "PROVENANCE_HEAD_MISMATCH")
        require(
            provenance.get("module") == "tools.market_data.profile_r4b1c2_resource_gap009",
            "MODULE_MISMATCH",
        )
        require(provenance.get("mode") == MODE, "MODE_MISMATCH")
        require(
            provenance.get("python_executable_identity_verified") is True,
            "PYTHON_EXECUTABLE_UNVERIFIED",
        )
        require(
            isinstance(provenance.get("python_executable"), str)
            and bool(provenance["python_executable"].strip()),
            "PYTHON_EXECUTABLE_MISSING",
        )
        executable_hash = provenance.get("python_executable_sha256")
        require(
            isinstance(executable_hash, str)
            and re.fullmatch(r"[0-9a-f]{64}", executable_hash) is not None,
            "PYTHON_EXECUTABLE_HASH_INVALID",
        )
        require(
            isinstance(provenance.get("python_version"), str)
            and bool(provenance["python_version"].strip()),
            "PYTHON_VERSION_MISSING",
        )
        argument_hash = provenance.get("arguments_sha256")
        require(
            isinstance(argument_hash, str)
            and re.fullmatch(r"[0-9a-f]{64}", argument_hash) is not None,
            "ARGUMENT_HASH_INVALID",
        )
        implementation_hashes = provenance.get("implementation_file_sha256")
        require(isinstance(implementation_hashes, dict), "IMPLEMENTATION_HASHES_MISSING")
        if isinstance(implementation_hashes, dict):
            require(
                all(
                    re.fullmatch(r"[0-9a-f]{64}", str(value))
                    for value in implementation_hashes.values()
                ),
                "IMPLEMENTATION_HASH_INVALID",
            )
            if expected_implementation_hashes is not None:
                require(
                    dict(implementation_hashes) == dict(expected_implementation_hashes),
                    "IMPLEMENTATION_HASH_MISMATCH",
                )

    require(isinstance(readiness, dict), "READINESS_MISSING")
    if isinstance(readiness, dict):
        require(readiness.get("state") == "DIRECT_PYTHON_READY", "READINESS_STATE_INVALID")
        require(readiness.get("attempt_id") == expected_attempt_id, "READINESS_ATTEMPT_MISMATCH")
        require(readiness.get("launch_head") == expected_launch_head, "READINESS_HEAD_MISMATCH")
        require(readiness.get("workload") == WORKLOAD, "READINESS_WORKLOAD_MISMATCH")
        require(readiness.get("fixture_initialized") is True, "READINESS_FIXTURE_MISSING")
        require(
            readiness.get("resource_accounting_active") is True, "READINESS_ACCOUNTING_NOT_ACTIVE"
        )

    require(isinstance(identity, dict), "PROCESS_IDENTITY_MISSING")
    if isinstance(identity, dict):
        root_pid = identity.get("native_supervisor_pid")
        require(type(root_pid) is int and root_pid > 0, "NATIVE_ROOT_PID_INVALID")
        require(identity.get("job_member_pids") == [root_pid], "JOB_MEMBER_IDENTITY_MISMATCH")
        require(identity.get("python_self_pid") == root_pid, "PYTHON_PID_MISMATCH")
        require(
            identity.get("python_parent_pid") == identity.get("wrapper_pid"),
            "PYTHON_PARENT_MISMATCH",
        )
        require(
            identity.get("native_creation_filetime") == identity.get("python_creation_filetime"),
            "PROCESS_CREATION_IDENTITY_MISMATCH",
        )
        require(
            identity.get("identity_verdict") == "PASS_DIRECT_PYTHON_ROOT",
            "PROCESS_IDENTITY_NOT_PASS",
        )
        require(identity.get("image_path_matches_python") is True, "PYTHON_IMAGE_MISMATCH")
        require(identity.get("command_line_hash_verified") is True, "COMMAND_LINE_UNVERIFIED")
        cim_delta = identity.get("cim_creation_filetime_delta_100ns")
        require(type(cim_delta) is int and 0 <= cim_delta <= 10, "CIM_CREATION_IDENTITY_MISMATCH")

    require(isinstance(policy, dict), "RESOURCE_POLICY_MISSING")
    if isinstance(policy, dict):
        processor_count = policy.get("logical_processor_count")
        cpu_rate = policy.get("cpu_rate_basis_points")
        require(policy.get("profile_id") == "LOW_RESOURCE_V1", "RESOURCE_PROFILE_MISMATCH")
        require(
            policy.get("cpu_budget_mode") == "ONE_LOGICAL_CORE_EQUIVALENT",
            "CPU_BUDGET_MODE_MISMATCH",
        )
        require(
            type(processor_count) is int and processor_count > 0, "LOGICAL_PROCESSOR_COUNT_INVALID"
        )
        require(
            type(cpu_rate) is int
            and type(processor_count) is int
            and cpu_rate == 10000 // processor_count,
            "CPU_RATE_DERIVATION_MISMATCH",
        )
        require(policy.get("cpu_budget_cores") == 1.0, "CPU_BUDGET_CHANGED")
        require(policy.get("cpu_rate_control_flags") == 5, "CPU_HARD_CAP_FLAGS_MISMATCH")
        require(policy.get("cpu_control_configured_and_queried") is True, "CPU_CONTROL_UNVERIFIED")
        require(policy.get("process_priority_class") == 16384, "PRIORITY_CLASS_MISMATCH")
        require(
            policy.get("process_priority_observed_class") == 16384,
            "OBSERVED_PRIORITY_CLASS_MISMATCH",
        )
        require(policy.get("process_priority_name") == "BELOW_NORMAL", "PRIORITY_NAME_MISMATCH")
        require(
            policy.get("process_priority_configured_for_child") is True, "PRIORITY_NOT_CONFIGURED"
        )
        require(policy.get("heavy_concurrency") == 1, "HEAVY_CONCURRENCY_MISMATCH")
        require(
            policy.get("worker_process_concurrency") == 1, "WORKER_PROCESS_CONCURRENCY_MISMATCH"
        )
        require(policy.get("worker_thread_concurrency") == 1, "WORKER_THREAD_CONCURRENCY_MISMATCH")
        require(
            policy.get("ov1_max_heavy_concurrency") == "1", "HEAVY_CONCURRENCY_SETTING_MISMATCH"
        )
        configured = policy.get("configured_thread_environment")
        child_environment = policy.get("child_thread_environment")
        require(
            configured == profile.LOW_RESOURCE_V1_THREAD_ENVIRONMENT,
            "CONFIGURED_THREAD_POLICY_MISMATCH",
        )
        require(
            child_environment == profile.LOW_RESOURCE_V1_THREAD_ENVIRONMENT,
            "JOB_THREAD_POLICY_MISMATCH",
        )
        require(policy.get("rss_cap_bytes") == profile.RSS_CAP_BYTES, "RSS_CAP_MISMATCH")
        require(
            policy.get("available_ram_commit_reserve_bytes") == 1_140_850_688,
            "HOST_RESERVE_MISMATCH",
        )
        require(
            policy.get("administrative_watchdog_seconds") == profile.ADMIN_STOP_SECONDS,
            "ADMIN_WATCHDOG_MISMATCH",
        )
        require(
            policy.get("stale_threshold_seconds") == profile.RUNTIME_PROGRESS_STALE_TIMEOUT_SECONDS,
            "STALE_THRESHOLD_MISMATCH",
        )

    actual_env = result.get("actual_thread_environment")
    require(
        isinstance(actual_env, dict)
        and set(actual_env) == set(profile.LOW_RESOURCE_V1_THREAD_ENVIRONMENT)
        and all(
            type(actual_env.get(key)) is str and actual_env[key] == "1"
            for key in profile.LOW_RESOURCE_V1_THREAD_ENVIRONMENT
        ),
        "ACTUAL_ENVIRONMENT_INVALID",
    )
    env_binding = result.get("actual_environment_binding")
    require(
        isinstance(env_binding, dict)
        and env_binding.get("evidence_source") == "DIRECT_PYTHON_SELF_REPORT"
        and env_binding.get("attempt_id") == expected_attempt_id
        and isinstance(identity, dict)
        and env_binding.get("python_pid") == identity.get("python_self_pid")
        and env_binding.get("parent_pid") == identity.get("python_parent_pid")
        and env_binding.get("creation_filetime") == identity.get("python_creation_filetime"),
        "ACTUAL_ENVIRONMENT_BINDING_INVALID",
    )

    require(isinstance(process, dict), "PROCESS_ACCOUNTING_MISSING")
    if isinstance(process, dict):
        require(process.get("closed") is True, "PROCESS_ACCOUNTING_INCOMPLETE")
        require(process.get("exit_code") == 0, "PROCESS_EXIT_NOT_CLEAN")
        require(process.get("final_active_processes") == 0, "ACTIVE_PROCESSES_REMAIN")
        require(process.get("unexpected_descendant") is False, "UNEXPECTED_DESCENDANT")
        retained = process.get("retained_processes")
        require(
            process.get("retained_process_evidence_complete") is True,
            "RETAINED_PROCESS_EVIDENCE_INCOMPLETE",
        )
        require(isinstance(retained, list) and len(retained) == 1, "RETAINED_PROCESS_SET_INVALID")
        if isinstance(retained, list) and len(retained) == 1 and isinstance(identity, dict):
            root = retained[0]
            require(
                root.get("pid") == identity.get("native_supervisor_pid"),
                "RETAINED_ROOT_PID_MISMATCH",
            )
            require(
                root.get("creation_filetime") == identity.get("native_creation_filetime"),
                "RETAINED_ROOT_CREATION_MISMATCH",
            )
            require(root.get("metrics_complete") is True, "RETAINED_ROOT_METRICS_INCOMPLETE")
            require(root.get("exit_code") == 0, "RETAINED_ROOT_EXIT_NOT_CLEAN")
            require(root.get("priority_class") == 16384, "RETAINED_ROOT_PRIORITY_MISMATCH")
    require(isinstance(job, dict), "JOB_ACCOUNTING_MISSING")
    if isinstance(job, dict):
        require(job.get("snapshot_complete") is True, "JOB_SNAPSHOT_INCOMPLETE")
        require(job.get("total_processes") == 1, "JOB_PROCESS_COUNT_MISMATCH")
        require(job.get("retained_process_count") == 1, "JOB_RETAINED_PROCESS_COUNT_MISMATCH")
        require(job.get("active_processes") == 0, "JOB_ACTIVE_PROCESSES_REMAIN")
        require(job.get("terminated_processes") == 1, "JOB_TERMINATED_PROCESS_COUNT_MISMATCH")
        require(job.get("new_process_notifications") == 1, "JOB_NEW_PROCESS_NOTIFICATION_MISMATCH")
        require(
            job.get("exit_process_notifications") == 1, "JOB_EXIT_PROCESS_NOTIFICATION_MISMATCH"
        )

    require(isinstance(cpu, dict), "CPU_ACCOUNTING_MISSING")
    if isinstance(cpu, dict):
        for field in (
            "process_user_100ns",
            "process_kernel_100ns",
            "job_total_user_100ns",
            "job_total_kernel_100ns",
        ):
            require(type(cpu.get(field)) is int and cpu[field] >= 0, f"{field.upper()}_INVALID")
        require(
            type(cpu.get("process_user_100ns")) is int
            and type(cpu.get("process_kernel_100ns")) is int
            and cpu["process_user_100ns"] + cpu["process_kernel_100ns"] > 0,
            "PROCESS_CPU_DID_NOT_ADVANCE",
        )
        require(
            type(cpu.get("job_total_user_100ns")) is int
            and type(cpu.get("job_total_kernel_100ns")) is int
            and cpu["job_total_user_100ns"] + cpu["job_total_kernel_100ns"] > 0,
            "JOB_CPU_DID_NOT_ADVANCE",
        )

    require(isinstance(memory, dict), "MEMORY_ACCOUNTING_MISSING")
    if isinstance(memory, dict):
        peak = memory.get("lifetime_peak_rss_bytes")
        cap = memory.get("rss_cap_bytes")
        require(
            type(peak) is int and type(cap) is int and cap == profile.RSS_CAP_BYTES,
            "RSS_EVIDENCE_INVALID",
        )
        require(type(peak) is int and 0 < peak <= profile.RSS_CAP_BYTES, "RSS_LIMIT_BREACH")
        require(
            type(memory.get("current_rss_bytes")) is int and memory["current_rss_bytes"] >= 0,
            "CURRENT_RSS_INVALID",
        )

    require(isinstance(io, dict), "IO_ACCOUNTING_MISSING")
    if isinstance(io, dict):
        for field in (
            "read_operations",
            "write_operations",
            "read_transfer_bytes",
            "write_transfer_bytes",
        ):
            require(type(io.get(field)) is int and io[field] >= 0, f"{field.upper()}_INVALID")
        require(
            type(io.get("read_operations")) is int and io["read_operations"] > 0,
            "PROCESS_READ_IO_DID_NOT_ADVANCE",
        )
        require(
            type(io.get("write_operations")) is int and io["write_operations"] > 0,
            "PROCESS_WRITE_IO_DID_NOT_ADVANCE",
        )

    require(isinstance(smoke, dict), "WORKLOAD_RESULT_MISSING")
    if isinstance(smoke, dict):
        require(smoke.get("result") == "PASS", "WORKLOAD_FAILED")
        require(smoke.get("check") == "SMALL_REPLAY_FUNCTIONAL_SMOKE", "WORKLOAD_CHECK_MISMATCH")
        require(smoke.get("raw_cutoff") == 10_000, "WORKLOAD_CUTOFF_MISMATCH")
        for field in (
            "canonical_output_equal",
            "incremental_prefix_digest_equal",
            "diagnostics_equal",
            "distinct_replay_issuers",
            "source_unchanged",
            "spool_unchanged",
        ):
            require(smoke.get(field) is True, f"SMOKE_{field.upper()}_FAILED")
        require(smoke.get("preserved_source_read") is False, "PRESERVED_SOURCE_READ")
        require(smoke.get("full_measurement_workload") is False, "FULL_WORKLOAD_FLAGGED")

    require(isinstance(timing, dict), "TIMING_MISSING")
    if isinstance(timing, dict):
        elapsed = timing.get("monotonic_elapsed_seconds")
        elapsed_is_valid = (
            isinstance(elapsed, (int, float))
            and not isinstance(elapsed, bool)
            and math.isfinite(elapsed)
            and 0 <= elapsed < profile.ADMIN_STOP_SECONDS
        )
        require(
            elapsed_is_valid,
            "ELAPSED_TIME_INVALID",
        )
        require(isinstance(timing.get("started_at_utc"), str), "START_TIME_MISSING")
        require(isinstance(timing.get("readiness_at_utc"), str), "READINESS_TIME_MISSING")
        require(isinstance(timing.get("exited_at_utc"), str), "EXIT_TIME_MISSING")
        require(timing.get("termination_request_at_utc") is None, "SUCCESS_TERMINATION_REQUESTED")
        require(
            timing.get("termination_complete_at_utc") is None,
            "SUCCESS_TERMINATION_COMPLETION_UNEXPECTED",
        )

    require(accounting_closed is True, "ACCOUNTING_NOT_CLOSED")
    require(isinstance(result.get("host_device_guards"), dict), "HOST_DEVICE_GUARDS_MISSING")
    if isinstance(result.get("host_device_guards"), dict):
        require(result["host_device_guards"].get("prelaunch_pass") is True, "HOST_GUARD_FAILURE")
        require(result["host_device_guards"].get("final_pass") is True, "DEVICE_GUARD_FAILURE")
    require(isinstance(safety, dict), "SAFETY_FIELDS_MISSING")
    if isinstance(safety, dict):
        for field in (
            "measurement_launched",
            "preserved_source_read",
            "full_measurement_workload",
            "package014_measurement",
            "owner_measurement_authorization_created",
            "network_accessed",
            "private_api_accessed",
            "account_accessed",
            "orders_placed",
            "trading_enabled",
            "promotion_enabled",
            "r4b2_launched",
        ):
            require(safety.get(field) is False, f"SAFETY_{field.upper()}_INVALID")
        require(safety.get("R4B2_READY") == "NO", "R4B2_READY_INVALID")
        require(safety.get("LIVE") == "BLOCKED", "LIVE_STATUS_INVALID")

    return tuple(failures)


def run_cli(
    *,
    attempt_id: str,
    launch_head: str,
    wrapper_pid: int,
    ready_path: Path,
    progress_path: Path,
    result_path: Path,
) -> int:
    """CLI bridge invoked only by the profile module's explicit qualification mode."""
    try:
        from tools.market_data.qualify_r4b1c2_package014 import _run_small_replay_smoke

        result = run_workload(
            attempt_id=attempt_id,
            launch_head=launch_head,
            wrapper_pid=wrapper_pid,
            ready_path=ready_path,
            progress_path=progress_path,
            result_path=result_path,
            smoke_runner=_run_small_replay_smoke,
        )
    except Exception as exc:
        print(
            f"DIRECT_PYTHON_QUALIFICATION=FAIL: {type(exc).__name__}: {str(exc)[:MAX_ERROR_TEXT]}",
            file=sys.stderr,
        )
        return 2
    print(f"DIRECT_PYTHON_QUALIFICATION={result['result']}")
    return 0 if result["result"] == "PASS" else 2
