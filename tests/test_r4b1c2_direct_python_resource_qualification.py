from __future__ import annotations

import json
import socket
import uuid
from pathlib import Path
from typing import Any

import pytest

from tools.market_data import profile_r4b1c2_resource_gap009 as profile
from tools.market_data import qualify_r4b1c2_package014 as legacy_qualification
from tools.market_data import r4b1c2_direct_python_resource_qualification as direct


def _passing_result() -> dict[str, Any]:
    attempt_id = str(uuid.UUID("8432f269-90f2-4645-84d6-fa41683afb55"))
    launch_head = "a" * 40
    hashes = {path: "b" * 64 for path in direct_profile_paths()}
    environment = dict(profile.LOW_RESOURCE_V1_THREAD_ENVIRONMENT)
    return {
        "schema": direct.SCHEMA,
        "verdict": "PASS",
        "failure_code": None,
        "workload": direct.WORKLOAD,
        "package_id": profile.PACKAGE014_ID,
        "package_sha256": None,
        "package_sha256_status": "NOT_AVAILABLE_PACKAGE014_NOT_PREPARED",
        "source_id": profile.SOURCE_ID,
        "source_identity": profile.SOURCE_IDENTITY,
        "attempt_id": attempt_id,
        "one_use_consumed": True,
        "retry_permitted": False,
        "automatic_retry": False,
        "temporary_workspace_cleaned": True,
        "evidence_durable": True,
        "launch_head": launch_head,
        "provenance": {
            "launch_head": launch_head,
            "module": "tools.market_data.profile_r4b1c2_resource_gap009",
            "mode": direct.MODE,
            "python_executable_identity_verified": True,
            "python_executable": "C:/Python312/python.exe",
            "python_executable_sha256": "1" * 64,
            "python_version": "3.12.10",
            "arguments_sha256": "c" * 64,
            "implementation_file_sha256": hashes,
        },
        "process_identity": {
            "wrapper_pid": 88,
            "native_supervisor_pid": 101,
            "job_member_pids": [101],
            "python_self_pid": 101,
            "python_parent_pid": 88,
            "native_creation_filetime": 132_000_000_000,
            "python_creation_filetime": 132_000_000_000,
            "cim_creation_filetime_delta_100ns": 0,
            "image_path": "C:/Python312/python.exe",
            "image_path_matches_python": True,
            "command_line_hash_verified": True,
            "identity_verdict": "PASS_DIRECT_PYTHON_ROOT",
        },
        "readiness": {
            "state": "DIRECT_PYTHON_READY",
            "workload": direct.WORKLOAD,
            "attempt_id": attempt_id,
            "launch_head": launch_head,
            "fixture_initialized": True,
            "resource_accounting_active": True,
            "fixture_records": 10_000,
            "fixture_source_identity": "d" * 64,
            "fixture_inventory_sha256": "e" * 64,
            "spool_manifest_sha256": "f" * 64,
            "observed_at_utc": "2026-10-06T00:00:00Z",
        },
        "actual_thread_environment": environment,
        "actual_environment_binding": {
            "evidence_source": "DIRECT_PYTHON_SELF_REPORT",
            "attempt_id": attempt_id,
            "python_pid": 101,
            "parent_pid": 88,
            "creation_filetime": 132_000_000_000,
        },
        "resource_policy": {
            "profile_id": "LOW_RESOURCE_V1",
            "cpu_budget_mode": "ONE_LOGICAL_CORE_EQUIVALENT",
            "logical_processor_count": 8,
            "cpu_budget_cores": 1.0,
            "cpu_rate_basis_points": 1250,
            "cpu_rate_control_flags": 5,
            "cpu_control_configured_and_queried": True,
            "process_priority_class": 16384,
            "process_priority_observed_class": 16384,
            "process_priority_name": "BELOW_NORMAL",
            "process_priority_configured_for_child": True,
            "heavy_concurrency": 1,
            "worker_process_concurrency": 1,
            "worker_thread_concurrency": 1,
            "ov1_max_heavy_concurrency": "1",
            "configured_thread_environment": environment,
            "child_thread_environment": environment,
            "rss_cap_bytes": profile.RSS_CAP_BYTES,
            "available_ram_commit_reserve_bytes": 1_140_850_688,
            "administrative_watchdog_seconds": profile.ADMIN_STOP_SECONDS,
            "stale_threshold_seconds": profile.RUNTIME_PROGRESS_STALE_TIMEOUT_SECONDS,
        },
        "process_accounting": {
            "closed": True,
            "retained_process_evidence_complete": True,
            "retained_processes": [
                {
                    "pid": 101,
                    "creation_filetime": 132_000_000_000,
                    "metrics_complete": True,
                    "exit_code": 0,
                    "priority_class": 16384,
                }
            ],
            "exit_code": 0,
            "final_active_processes": 0,
            "unexpected_descendant": False,
            "metrics_complete": True,
            "priority_class": 16384,
        },
        "job_accounting": {
            "snapshot_complete": True,
            "total_processes": 1,
            "retained_process_count": 1,
            "active_processes": 0,
            "terminated_processes": 1,
            "new_process_notifications": 1,
            "exit_process_notifications": 1,
            "total_user_cpu_100ns": 70_000,
            "total_kernel_cpu_100ns": 30_000,
        },
        "cpu_accounting": {
            "process_user_100ns": 50_000,
            "process_kernel_100ns": 20_000,
            "job_total_user_100ns": 70_000,
            "job_total_kernel_100ns": 30_000,
        },
        "memory_accounting": {
            "current_rss_bytes": 0,
            "lifetime_peak_rss_bytes": 50_000_000,
            "rss_cap_bytes": profile.RSS_CAP_BYTES,
        },
        "io_accounting": {
            "read_operations": 40,
            "write_operations": 25,
            "read_transfer_bytes": 500_000,
            "write_transfer_bytes": 800_000,
        },
        "workload_result": {
            "result": "PASS",
            "check": "SMALL_REPLAY_FUNCTIONAL_SMOKE",
            "raw_cutoff": 10_000,
            "canonical_output_equal": True,
            "incremental_prefix_digest_equal": True,
            "diagnostics_equal": True,
            "distinct_replay_issuers": True,
            "source_unchanged": True,
            "spool_unchanged": True,
            "preserved_source_read": False,
            "full_measurement_workload": False,
        },
        "timing": {
            "started_at_utc": "2026-10-06T00:00:00Z",
            "readiness_at_utc": "2026-10-06T00:00:01Z",
            "exited_at_utc": "2026-10-06T00:00:02Z",
            "monotonic_elapsed_seconds": 2.0,
            "termination_request_at_utc": None,
            "termination_complete_at_utc": None,
        },
        "accounting_closed": True,
        "host_device_guards": {"prelaunch_pass": True, "final_pass": True},
        "safety": {
            "measurement_launched": False,
            "preserved_source_read": False,
            "full_measurement_workload": False,
            "package014_measurement": False,
            "owner_measurement_authorization_created": False,
            "network_accessed": False,
            "private_api_accessed": False,
            "account_accessed": False,
            "orders_placed": False,
            "trading_enabled": False,
            "promotion_enabled": False,
            "r4b2_launched": False,
            "R4B2_READY": "NO",
            "LIVE": "BLOCKED",
        },
    }


def direct_profile_paths() -> frozenset[str]:
    return profile.PACKAGE014_DIRECT_QUALIFICATION_IMPLEMENTATION_PATHS


def _validate(result: dict[str, Any]) -> tuple[str, ...]:
    return direct.validate_terminal_result(
        result,
        expected_launch_head="a" * 40,
        expected_attempt_id="8432f269-90f2-4645-84d6-fa41683afb55",
        expected_implementation_hashes={path: "b" * 64 for path in direct_profile_paths()},
    )


def test_direct_python_argument_shape_is_exact_and_has_no_nested_powershell() -> None:
    tokens = direct.direct_python_argument_tokens(
        launch_head="a" * 40,
        wrapper_pid=88,
        attempt_id="8432f269-90f2-4645-84d6-fa41683afb55",
        ready_path="C:/LocalAppData/OV1/ready.json",
        progress_path="C:/LocalAppData/OV1/progress.jsonl",
        result_path="C:/LocalAppData/OV1/result.json",
    )
    assert tokens[:3] == (
        "-m",
        "tools.market_data.profile_r4b1c2_resource_gap009",
        "--direct-python-resource-qualification",
    )
    assert "Start-Process" not in tokens
    runner = Path(direct.__file__).with_name("run_r4b1c2_direct_python_resource_qualification.ps1")
    script = runner.read_text(encoding="utf-8")
    assert "[Ov1R4B1C2Native]::Start(" in script
    assert "Start-Process" not in script
    assert "descendant.pid" not in script
    block = script.split("$implementationPaths = @(", 1)[1].split("\n)", 1)[0]
    pinned_paths = {
        line.strip().strip("',") for line in block.splitlines() if line.strip().startswith("'")
    }
    assert pinned_paths == profile.PACKAGE014_DIRECT_QUALIFICATION_IMPLEMENTATION_PATHS


def test_actual_environment_serializes_only_the_five_values() -> None:
    values = {name: "1" for name in direct.THREAD_ENVIRONMENT}
    values["UNRELATED_SECRET_LIKE_VALUE"] = "must-not-be-copied"

    assert direct.actual_thread_environment(values) == {
        name: "1" for name in direct.THREAD_ENVIRONMENT
    }


def test_matching_direct_python_identity_and_complete_evidence_pass() -> None:
    assert _validate(_passing_result()) == ()


@pytest.mark.parametrize(
    ("path", "replacement", "expected_failure"),
    [
        (("process_identity", "python_self_pid"), 202, "PYTHON_PID_MISMATCH"),
        (
            ("process_identity", "python_creation_filetime"),
            132_000_000_001,
            "PROCESS_CREATION_IDENTITY_MISMATCH",
        ),
        (("launch_head",), "e" * 40, "LAUNCH_HEAD_MISMATCH"),
        (("resource_policy", "cpu_rate_basis_points"), 1251, "CPU_RATE_DERIVATION_MISMATCH"),
        (("resource_policy", "process_priority_class"), 32768, "PRIORITY_CLASS_MISMATCH"),
        (("job_accounting", "snapshot_complete"), False, "JOB_SNAPSHOT_INCOMPLETE"),
        (("process_accounting", "final_active_processes"), 1, "ACTIVE_PROCESSES_REMAIN"),
        (("process_accounting", "closed"), False, "PROCESS_ACCOUNTING_INCOMPLETE"),
        (
            ("memory_accounting", "lifetime_peak_rss_bytes"),
            profile.RSS_CAP_BYTES + 1,
            "RSS_LIMIT_BREACH",
        ),
        (("io_accounting", "read_operations"), None, "READ_OPERATIONS_INVALID"),
        (("workload_result", "result"), "FAIL", "WORKLOAD_FAILED"),
        (
            ("timing", "monotonic_elapsed_seconds"),
            profile.ADMIN_STOP_SECONDS,
            "ELAPSED_TIME_INVALID",
        ),
        (("temporary_workspace_cleaned",), False, "TEMPORARY_WORKSPACE_NOT_CLEANED"),
    ],
)
def test_contract_rejects_identity_policy_accounting_and_bound_violations(
    path: tuple[str, ...], replacement: Any, expected_failure: str
) -> None:
    result = _passing_result()
    target = result
    for field in path[:-1]:
        target = target[field]
    target[path[-1]] = replacement

    assert expected_failure in _validate(result)


def test_configured_policy_cannot_replace_actual_runtime_environment() -> None:
    result = _passing_result()
    result["actual_thread_environment"] = dict(
        result["resource_policy"]["configured_thread_environment"]
    )
    result["actual_thread_environment"]["OPENBLAS_NUM_THREADS"] = "2"

    assert "ACTUAL_ENVIRONMENT_INVALID" in _validate(result)


def test_actual_job_snapshot_policy_is_required() -> None:
    result = _passing_result()
    result["resource_policy"]["child_thread_environment"]["OMP_NUM_THREADS"] = "2"
    assert "JOB_THREAD_POLICY_MISMATCH" in _validate(result)

    result = _passing_result()
    result["resource_policy"]["cpu_budget_mode"] = "UNBOUNDED"
    assert "CPU_BUDGET_MODE_MISMATCH" in _validate(result)


def test_missing_actual_environment_fails_closed() -> None:
    result = _passing_result()
    result["actual_thread_environment"].pop("NUMEXPR_NUM_THREADS")

    assert "ACTUAL_ENVIRONMENT_INVALID" in _validate(result)


@pytest.mark.parametrize(
    ("field", "replacement"),
    [
        ("attempt_id", "different-attempt"),
        ("python_pid", 303),
        ("parent_pid", 99),
        ("creation_filetime", 132_000_000_001),
    ],
)
def test_actual_environment_binding_requires_matching_attempt_and_python_identity(
    field: str, replacement: Any
) -> None:
    result = _passing_result()
    result["actual_environment_binding"][field] = replacement

    assert "ACTUAL_ENVIRONMENT_BINDING_INVALID" in _validate(result)


def test_job_and_process_cpu_rss_io_counters_are_required() -> None:
    result = _passing_result()
    result["cpu_accounting"]["process_user_100ns"] = None
    result["cpu_accounting"]["job_total_kernel_100ns"] = None
    result["io_accounting"]["write_operations"] = 0

    failures = _validate(result)
    assert "PROCESS_USER_100NS_INVALID" in failures
    assert "JOB_TOTAL_KERNEL_100NS_INVALID" in failures
    assert "PROCESS_WRITE_IO_DID_NOT_ADVANCE" in failures


def test_unexpected_descendant_cannot_silently_pass() -> None:
    result = _passing_result()
    result["process_identity"]["job_member_pids"] = [101, 202]
    result["process_accounting"]["unexpected_descendant"] = True
    result["job_accounting"].update(
        total_processes=2, retained_process_count=2, terminated_processes=2
    )

    failures = _validate(result)
    assert "JOB_MEMBER_IDENTITY_MISMATCH" in failures
    assert "UNEXPECTED_DESCENDANT" in failures
    assert "JOB_PROCESS_COUNT_MISMATCH" in failures
    assert "JOB_RETAINED_PROCESS_COUNT_MISMATCH" in failures


def test_readiness_and_safety_are_nonpromotional() -> None:
    result = _passing_result()
    result["readiness"]["state"] = "BUSINESS_READY"
    result["safety"]["orders_placed"] = True

    failures = _validate(result)
    assert "READINESS_STATE_INVALID" in failures
    assert "SAFETY_ORDERS_PLACED_INVALID" in failures


def test_direct_runner_persists_termination_request_before_job_call() -> None:
    script = (
        Path(direct.__file__)
        .with_name("run_r4b1c2_direct_python_resource_qualification.ps1")
        .read_text(encoding="utf-8")
    )
    request = script.index("Add-LifecycleEvent -State 'JOB_TERMINATION_REQUESTED'")
    terminate = script.index("$supervisor.Terminate([uint32]1)")
    returned = script.index("Add-LifecycleEvent -State 'JOB_TERMINATION_CALL_RETURNED'")
    completed = script.index("Add-LifecycleEvent -State 'JOB_TERMINATION_COMPLETED'")

    assert request < terminate < returned < completed
    assert "final_active_processes" in script


def test_timeout_paths_are_typed_and_direct_workload_is_network_blocked() -> None:
    script = (
        Path(direct.__file__)
        .with_name("run_r4b1c2_direct_python_resource_qualification.ps1")
        .read_text(encoding="utf-8")
    )
    assert "PYTHON_READINESS_TIMEOUT" in script
    assert "WATCHDOG_TIMEOUT" in script
    with (
        direct._network_disabled(),
        pytest.raises(RuntimeError, match="network access is disabled"),
    ):
        socket.getaddrinfo("localhost", 443)


def test_direct_python_startup_failure_has_a_typed_durable_result(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    owner_root = tmp_path / "OV1"
    attempt_dir = owner_root / "attempt"
    attempt_dir.mkdir(parents=True)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setattr(
        direct,
        "_identity_payload",
        lambda: {"pid": 202, "parent_pid": 101, "creation_filetime": 88},
    )

    payload = direct.run_workload(
        attempt_id="8432f269-90f2-4645-84d6-fa41683afb55",
        launch_head="a" * 40,
        wrapper_pid=101,
        ready_path=attempt_dir / "ready.json",
        progress_path=attempt_dir / "progress.jsonl",
        result_path=attempt_dir / "result.json",
        smoke_runner=lambda **_kwargs: (_ for _ in ()).throw(
            RuntimeError("fixture startup failed")
        ),
    )

    assert payload["result"] == "FAIL"
    assert payload["failure_code"] == "PYTHON_STARTUP_FAILED"
    assert (
        json.loads((attempt_dir / "result.json").read_text(encoding="utf-8"))["failure_code"]
        == "PYTHON_STARTUP_FAILED"
    )


def test_workload_failure_after_readiness_is_typed_without_running_replay(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    owner_root = tmp_path / "OV1"
    attempt_dir = owner_root / "attempt"
    attempt_dir.mkdir(parents=True)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    for name in direct.THREAD_ENVIRONMENT:
        monkeypatch.setenv(name, "1")
    monkeypatch.setattr(
        direct,
        "_identity_payload",
        lambda: {"pid": 202, "parent_pid": 101, "creation_filetime": 88},
    )

    def fail_after_ready(*, on_ready: Any, on_progress: Any) -> dict[str, Any]:
        on_ready({"fixture_initialized": True, "resource_accounting_active": True})
        on_progress("TRAVERSAL_A_COMPLETE", {"raw_records": 0})
        raise RuntimeError("bounded fixture failure")

    payload = direct.run_workload(
        attempt_id="8432f269-90f2-4645-84d6-fa41683afb55",
        launch_head="a" * 40,
        wrapper_pid=101,
        ready_path=attempt_dir / "ready.json",
        progress_path=attempt_dir / "progress.jsonl",
        result_path=attempt_dir / "result.json",
        smoke_runner=fail_after_ready,
    )

    assert payload["readiness_state"] == "DIRECT_PYTHON_READY"
    assert payload["failure_code"] == "WORKLOAD_FAILED"
    assert (attempt_dir / "ready.json").is_file()
    assert (attempt_dir / "progress.jsonl").is_file()


def test_historical_powershell_failure_result_remains_readable() -> None:
    historical = {
        "result": "FAIL",
        "check": "CPU_CONTROL_SYNTHETIC",
        "failure_code": "READINESS_TIMEOUT",
        "native_thread_environment": dict(profile.LOW_RESOURCE_V1_THREAD_ENVIRONMENT),
    }
    decoded = json.loads(json.dumps(historical))

    assert decoded["check"] == "CPU_CONTROL_SYNTHETIC"
    assert not profile.low_resource_v1_actual_writer_environment_valid(decoded)


def test_historical_consumed_marker_remains_non_retryable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    marker_path = tmp_path / "historical-marker.json"
    hashes = {path: "c" * 64 for path in profile.PACKAGE014_QUALIFICATION_IMPLEMENTATION_PATHS}
    marker_path.write_text(
        json.dumps(
            {
                "schema": "ov1.r4b1c2.package014.qualification-consumption.v1",
                "package_id": profile.PACKAGE014_ID,
                "check_id": "CPU_CONTROL_SYNTHETIC",
                "starting_head": profile.PACKAGE014_LEGACY_STARTING_HEAD,
                "launch_head": "d" * 40,
                "attempt_id": "legacy-consumed-attempt",
                "qualification_script_sha256": "e" * 64,
                "implementation_file_sha256": hashes,
                "automatic_retry": False,
                "retry_permitted": False,
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(legacy_qualification, "_external_qualification_path", lambda path: path)

    marker = legacy_qualification._read_consumption_marker(
        marker_path, expected_check="CPU_CONTROL_SYNTHETIC"
    )

    assert marker["attempt_id"] == "legacy-consumed-attempt"
    assert not json.loads(marker_path.read_text(encoding="utf-8"))["retry_permitted"]


def test_direct_package_provenance_binds_one_use_and_launch_head() -> None:
    result = _passing_result()
    launch_head = result["launch_head"]
    hashes = result["provenance"]["implementation_file_sha256"]
    marker = {
        "schema": "ov1.r4b1c2.package014.direct-python-consumption.v1",
        "package_id": profile.PACKAGE014_ID,
        "check_id": "DIRECT_PYTHON_RESOURCE_REPLAY_SMOKE",
        "source_id": profile.SOURCE_ID,
        "source_identity": profile.SOURCE_IDENTITY,
        "starting_head": profile.PACKAGE014_STARTING_HEAD,
        "launch_head": launch_head,
        "attempt_id": result["attempt_id"],
        "attempt_consumed": True,
        "child_creation_authorized": True,
        "owner_initiated": True,
        "owner_measurement_authorization_created": False,
        "automatic_retry": False,
        "retry_permitted": False,
        "measurement_launched": False,
        "package014_measurement": False,
        "implementation_file_sha256": hashes,
        "qualification_script_sha256": hashes[
            "tools/market_data/run_r4b1c2_direct_python_resource_qualification.ps1"
        ],
    }
    receipt = {
        "schema": "ov1.r4b1c2.package014.low-resource-qualification.v2",
        "starting_head": profile.PACKAGE014_STARTING_HEAD,
        "launch_head": launch_head,
        "implementation_file_sha256": hashes,
        "direct_python_resource_qualification": {
            "result": result,
            "consumption_marker": {"attempt_id": result["attempt_id"], "launch_head": launch_head},
        },
    }

    assert profile.package014_direct_python_provenance_valid(
        receipt, marker, hashes, code_commit=launch_head
    )
    assert not profile.package014_direct_python_provenance_valid(
        receipt, marker, hashes, code_commit="f" * 40
    )
    marker["retry_permitted"] = True
    assert not profile.package014_direct_python_provenance_valid(
        receipt, marker, hashes, code_commit=launch_head
    )


def test_result_and_progress_bounds_are_finite() -> None:
    assert direct.MAX_RESULT_BYTES == 1_048_576
    assert direct.MAX_PROGRESS_BYTES == 16_384
    assert direct.MAX_ERROR_TEXT == 512


def test_result_and_progress_writers_reject_oversized_evidence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    owner_root = tmp_path / "OV1"
    attempt_dir = owner_root / "attempt"
    attempt_dir.mkdir(parents=True)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    with pytest.raises(ValueError, match="fixed size bound"):
        direct._write_exclusive(attempt_dir / "oversized.json", {"content": "too-large"}, 1)
    monkeypatch.setattr(direct, "MAX_PROGRESS_BYTES", 1)
    with pytest.raises(ValueError, match="fixed size bound"):
        direct._append_progress(attempt_dir / "progress.jsonl", {"sequence": 0})
