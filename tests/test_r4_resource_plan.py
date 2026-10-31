from __future__ import annotations

import copy
import json
import math
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any, cast

import pytest

from tools.market_data import qualify_r4_replay as qualification
from tools.market_data import r4_resource_plan as resource_plan

PLAN_PATH = (
    Path(__file__).resolve().parents[1]
    / "evidence/OV1-001/R4B1C_RESOURCE_CONTRACT/r4b2-resource-plan-v1.json"
)
PROCESS_TREE_HELPER = Path(__file__).resolve().parents[1] / "tools/market_data/r4_process_tree.ps1"
_WINDOWS_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def _blocked_document() -> dict[str, Any]:
    return cast(dict[str, Any], json.loads(PLAN_PATH.read_text(encoding="utf-8")))


def _make_executable_document() -> dict[str, Any]:
    document = copy.deepcopy(_blocked_document())
    document["technical_readiness"] = True
    document["readiness_blockers"] = []
    document["repository"]["expected_executable_head"] = "a" * 40
    document["owner_run_package"] = {
        "required_head": "a" * 40,
        "command": ["qualified-wrapper"],
        "authorization": False,
    }
    document["io_contract"]["projected_total_bytes"] = resource_plan.IO_HARD_CAP_BYTES // 2
    document["rss_contract"]["full_cutoff_bound_bytes"] = resource_plan.RSS_HARD_CAP_BYTES // 2
    document["timing_contract"]["probes_seconds"] = 2.1
    document["timing_contract"]["reporting_seconds"] = 0.5
    for phase in document["phase_ledger"]:
        phase["upper_seconds"] = 1
        phase["uncertainty_seconds"] = 0.5
    document["timing_contract"]["t_limit_seconds"] = math.ceil(16 * 1.5 + 2.1 + 0.5)
    document["plan_sha256"] = resource_plan.calculate_plan_sha256(document)
    return document


def test_committed_plan_is_hash_pinned_and_non_executable() -> None:
    plan = resource_plan.load_resource_plan(PLAN_PATH)
    assert plan.plan_sha256 == resource_plan.PINNED_PLAN_SHA256
    assert plan.executable is False
    assert plan.t_limit_seconds is None
    assert plan.document["technical_readiness"] is False


def test_plan_mutation_and_wrong_pin_are_rejected(tmp_path: Path) -> None:
    document = _blocked_document()
    mutated = copy.deepcopy(document)
    mutated["timing_contract"]["reporting_seconds"] = 1
    path = tmp_path / "mutated-plan.json"
    path.write_text(json.dumps(mutated), encoding="utf-8")
    with pytest.raises(resource_plan.ResourcePlanError, match="embedded hash"):
        resource_plan.load_resource_plan(path)

    with pytest.raises(resource_plan.ResourcePlanError, match="pinned plan identity"):
        resource_plan.validate_resource_plan(
            document,
            expected_sha256="0" * 64,
        )

    with pytest.raises(resource_plan.ResourcePlanError, match="missing or linked"):
        resource_plan.load_resource_plan(tmp_path / "missing.json")


def test_phase_ledger_and_numeric_domain_fail_closed() -> None:
    document = _blocked_document()
    missing = copy.deepcopy(document)
    missing["phase_ledger"].pop()
    missing["plan_sha256"] = resource_plan.calculate_plan_sha256(missing)
    with pytest.raises(resource_plan.ResourcePlanError, match="phases 01 through 16"):
        resource_plan.validate_resource_plan(
            missing,
            expected_sha256=missing["plan_sha256"],
        )

    nonfinite = copy.deepcopy(document)
    nonfinite["phase_ledger"][0]["upper_seconds"] = float("inf")
    with pytest.raises(resource_plan.ResourcePlanError, match="canonical JSON"):
        resource_plan.calculate_plan_sha256(nonfinite)

    invalid = _make_executable_document()
    invalid["phase_ledger"][3]["upper_seconds"] = -1
    invalid["plan_sha256"] = resource_plan.calculate_plan_sha256(invalid)
    with pytest.raises(resource_plan.ResourcePlanError, match="nonnegative"):
        resource_plan.validate_resource_plan(
            invalid,
            expected_sha256=invalid["plan_sha256"],
        )


def test_executable_limit_is_derived_and_fixed_to_one_monotonic_deadline() -> None:
    document = _make_executable_document()
    plan = resource_plan.validate_resource_plan(
        document,
        expected_sha256=document["plan_sha256"],
        require_executable=True,
    )
    assert plan.t_limit_seconds == 27
    start_ns = 1_234_567_890
    deadline = resource_plan.derive_deadline_ns(plan, start_ns)
    assert deadline == start_ns + 27_000_000_000
    assert resource_plan.derive_deadline_ns(plan, start_ns) == deadline
    resource_plan.assert_deadline_agreement(
        plan_sha256=plan.plan_sha256,
        internal_plan_sha256=plan.plan_sha256,
        external_plan_sha256=plan.plan_sha256,
        internal_deadline_ns=deadline,
        external_deadline_ns=deadline,
    )

    with pytest.raises(resource_plan.ResourcePlanError, match="deadlines differ"):
        resource_plan.assert_deadline_agreement(
            plan_sha256=plan.plan_sha256,
            internal_plan_sha256=plan.plan_sha256,
            external_plan_sha256=plan.plan_sha256,
            internal_deadline_ns=deadline,
            external_deadline_ns=deadline + 1,
        )
    with pytest.raises(resource_plan.ResourcePlanError, match="identities differ"):
        resource_plan.assert_deadline_agreement(
            plan_sha256=plan.plan_sha256,
            internal_plan_sha256="f" * 64,
            external_plan_sha256=plan.plan_sha256,
            internal_deadline_ns=deadline,
            external_deadline_ns=deadline,
        )


def test_internal_clock_must_be_at_or_after_external_monotonic_start() -> None:
    resource_plan.validate_monotonic_origin(100, 100)
    resource_plan.validate_monotonic_origin(100, 101)
    with pytest.raises(resource_plan.ResourcePlanError, match="do not share an origin"):
        resource_plan.validate_monotonic_origin(101, 100)


@pytest.mark.skipif(
    shutil.which("powershell.exe") is None and shutil.which("powershell") is None,
    reason=".NET Stopwatch and Python monotonic comparison is Windows-specific",
)
def test_dotnet_stopwatch_and_python_monotonic_share_a_nanosecond_origin() -> None:
    powershell = shutil.which("powershell.exe") or shutil.which("powershell")
    assert powershell is not None
    before = time.perf_counter_ns()
    result = subprocess.run(
        [
            powershell,
            "-NoProfile",
            "-Command",
            "$t=[long][System.Diagnostics.Stopwatch]::GetTimestamp();"
            "$f=[long][System.Diagnostics.Stopwatch]::Frequency;"
            "[long][Math]::Floor((([double]$t/[double]$f)*1000000000.0))",
        ],
        check=True,
        timeout=5,
        capture_output=True,
        text=True,
        creationflags=_WINDOWS_CREATE_NO_WINDOW,
    )
    after = time.perf_counter_ns()
    observed = int(result.stdout.strip())
    assert before <= observed <= after


@pytest.mark.skipif(
    shutil.which("powershell.exe") is None and shutil.which("powershell") is None,
    reason="Hidden Windows console I/O behavior is Windows-specific",
)
def test_hidden_powershell_launch_preserves_output_and_exit_status() -> None:
    powershell = shutil.which("powershell.exe") or shutil.which("powershell")
    assert powershell is not None
    result = subprocess.run(
        [
            powershell,
            "-NoProfile",
            "-Command",
            "[Console]::Out.WriteLine('OV1_STDOUT'); "
            "[Console]::Error.WriteLine('OV1_STDERR'); exit 23",
        ],
        check=False,
        timeout=10,
        capture_output=True,
        text=True,
        creationflags=_WINDOWS_CREATE_NO_WINDOW,
    )
    assert result.stdout.strip() == "OV1_STDOUT"
    assert result.stderr.strip() == "OV1_STDERR"
    assert result.returncode == 23


def test_executable_plan_rejects_missing_bound_or_authority_restoration() -> None:
    document = _make_executable_document()
    missing = copy.deepcopy(document)
    missing["phase_ledger"][7]["upper_seconds"] = None
    missing["plan_sha256"] = resource_plan.calculate_plan_sha256(missing)
    with pytest.raises(resource_plan.ResourcePlanError, match="phase without a finite bound"):
        resource_plan.validate_resource_plan(
            missing,
            expected_sha256=missing["plan_sha256"],
        )

    forbidden = copy.deepcopy(document)
    forbidden["restart_contract"]["durable_progress_is_authority"] = True
    forbidden["plan_sha256"] = resource_plan.calculate_plan_sha256(forbidden)
    with pytest.raises(resource_plan.ResourcePlanError, match="authority restoration"):
        resource_plan.validate_resource_plan(
            forbidden,
            expected_sha256=forbidden["plan_sha256"],
        )


def test_cumulative_io_never_resets_and_keeps_the_existing_caps() -> None:
    guard = resource_plan.CumulativeIOGuard()
    guard.record("source_pre_hash", 100)
    guard.record("semantic_source", 200)
    guard.record("authenticated_replay", 300)
    snapshot = guard.snapshot()
    assert snapshot["cumulative_bytes"] == 600
    assert snapshot["by_operation_bytes"] == {
        "authenticated_replay": 300,
        "semantic_source": 200,
        "source_pre_hash": 100,
    }
    assert not hasattr(guard, "reset")
    with pytest.raises(resource_plan.ResourcePlanError, match="exceeded"):
        guard.record("post_hash", resource_plan.IO_HARD_CAP_BYTES)

    assert resource_plan.RSS_HARD_CAP_BYTES == 603_979_776
    assert resource_plan.IO_HARD_CAP_BYTES == 64 * 1024**3
    assert resource_plan.MIN_FREE_RAM_BYTES == 1088 * 1024**2
    assert resource_plan.STARTUP_DISK_RESERVE_BYTES == 5632 * 1024**2
    assert resource_plan.EXPECTED_CONCURRENCY == 1


def test_heartbeat_is_coarse_and_terminal_failures_preserve_partial_progress() -> None:
    start = 1_000_000_000
    heartbeat = resource_plan.Heartbeat(start, start)
    assert not heartbeat.due(start + 4_999_999_999)
    assert heartbeat.due(start + 5_000_000_000)

    partial = {
        "stage": "TRAVERSAL_1_335835",
        "raw_cursor": 335835,
        "normalized_count": 385159,
        "cumulative_logical_io_bytes": 987654,
        "transcript_checkpoints": {"1:335835": {"raw_cursor": 335835}},
    }
    timeout = qualification._failure_receipt(
        task_id="synthetic",
        stage=str(partial["stage"]),
        exc=TimeoutError("deadline"),
        elapsed_seconds=5,
        progress=partial,
        plan_sha256="b" * 64,
    )
    cancelled = qualification._failure_receipt(
        task_id="synthetic",
        stage=str(partial["stage"]),
        exc=InterruptedError("owner stop"),
        elapsed_seconds=3,
        progress=partial,
    )
    assert timeout["result"] == cancelled["result"] == "INCOMPLETE"
    assert timeout["partial_progress"] == partial
    assert timeout["resource_plan_sha256"] == "b" * 64


def test_new_attempt_rejects_partial_output_without_composition(tmp_path: Path) -> None:
    qualification._ensure_fresh_attempt(tmp_path)
    (tmp_path / "r4b2-progress.json").write_text('{"stage":"TRAVERSAL_1"}', encoding="utf-8")
    with pytest.raises(FileExistsError, match="refusing resume or composition"):
        qualification._ensure_fresh_attempt(tmp_path)


def test_owner_package_does_not_grant_authorization_or_launch() -> None:
    document = _blocked_document()
    assert document["owner_run_package"] is None
    assert document["owner_policy"] == {
        "owner_initiated": True,
        "automatic_luna_launch": False,
        "owner_capture_authorization_present": False,
        "launch_permitted": False,
        "four_hour_rerun_ready": False,
    }


@pytest.mark.skipif(
    shutil.which("powershell.exe") is None and shutil.which("powershell") is None,
    reason="Windows PowerShell process-tree behavior is only available on Windows",
)
def test_powershell_process_tree_and_tracked_fallback_terminate_children(tmp_path: Path) -> None:
    powershell = shutil.which("powershell.exe") or shutil.which("powershell")
    assert powershell is not None
    pid_file = tmp_path / "grandchild.pid"
    root_script = tmp_path / "root.ps1"
    root_script.write_text(
        "$grandchild = Start-Process -FilePath 'powershell.exe' "
        "-ArgumentList @('-NoProfile','-Command','Start-Sleep -Seconds 30') "
        "-WindowStyle Hidden -PassThru\n"
        f"Set-Content -LiteralPath '{pid_file}' -Value $grandchild.Id\n"
        "Start-Sleep -Seconds 30\n",
        encoding="utf-8",
    )
    root = subprocess.Popen(
        [powershell, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(root_script)],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=_WINDOWS_CREATE_NO_WINDOW,
    )
    fallback: subprocess.Popen[bytes] | None = None
    try:
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline and not pid_file.exists():
            time.sleep(0.05)
        assert pid_file.exists(), "synthetic child did not report its descendant PID"
        grandchild_pid = int(pid_file.read_text(encoding="utf-8").strip())

        killer = tmp_path / "kill-tree.ps1"
        kill_code = (
            f". '{PROCESS_TREE_HELPER}'; "
            f"Stop-R4ProcessTree -RootProcessId {root.pid} -TrackedProcessIds @({root.pid}); "
            f"Stop-R4ProcessTree -RootProcessId 0 -TrackedProcessIds @({grandchild_pid})"
        )
        killer.write_text(kill_code, encoding="utf-8")
        subprocess.run(
            [powershell, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(killer)],
            check=True,
            timeout=10,
            capture_output=True,
            text=True,
            creationflags=_WINDOWS_CREATE_NO_WINDOW,
        )
        root.wait(timeout=5)
        check = subprocess.run(
            [
                powershell,
                "-NoProfile",
                "-Command",
                f"if (Get-Process -Id {grandchild_pid} -ErrorAction SilentlyContinue) {{ exit 1 }}",
            ],
            timeout=5,
            check=False,
            capture_output=True,
            text=True,
            creationflags=_WINDOWS_CREATE_NO_WINDOW,
        )
        assert check.returncode == 0

        fallback = subprocess.Popen(
            [powershell, "-NoProfile", "-Command", "Start-Sleep -Seconds 30"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=_WINDOWS_CREATE_NO_WINDOW,
        )
        fallback_script = tmp_path / "kill-tracked-fallback.ps1"
        fallback_script.write_text(
            f". '{PROCESS_TREE_HELPER}'; "
            f"Stop-R4ProcessTree -RootProcessId 0 -TrackedProcessIds @({fallback.pid})",
            encoding="utf-8",
        )
        subprocess.run(
            [powershell, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(fallback_script)],
            check=True,
            timeout=8,
            capture_output=True,
            text=True,
            creationflags=_WINDOWS_CREATE_NO_WINDOW,
        )
        fallback.wait(timeout=5)
    finally:
        if root.poll() is None:
            root.kill()
            root.wait(timeout=5)
        if fallback is not None and fallback.poll() is None:
            fallback.kill()
            fallback.wait(timeout=5)
