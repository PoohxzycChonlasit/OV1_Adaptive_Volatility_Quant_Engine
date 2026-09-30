from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from ctypes import wintypes
from pathlib import Path
from typing import Any

import pytest

from ov1.market import process_lifetime
from ov1.market.deribit.ov1_001_pilot import load_pilot_config
from ov1.market.process_lifetime import inspect_owner_run, launch_owner_pilot, request_graceful_stop
from tests.process_lifetime_helpers import seed_synthetic_run, start_synthetic_supervisor

pytestmark = pytest.mark.skipif(os.name != "nt", reason="qualifies Windows process lifetime APIs")


def _wait_for_terminal(run_dir: Path, *, timeout: float = 12.0) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        status = inspect_owner_run(run_dir)
        if status.get("terminal_receipt_present"):
            return status
        time.sleep(0.05)
    raise AssertionError(
        f"terminal receipt did not appear; latest state={inspect_owner_run(run_dir)}"
    )


def _wait_for_file(path: Path, *, timeout: float = 5.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if path.is_file():
            return
        time.sleep(0.02)
    raise AssertionError(f"expected file was not created: {path}")


def _wait_for_process_exit(pid: int, *, timeout: float = 5.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if process_lifetime.process_creation_identity(pid) is None:
            return
        time.sleep(0.02)
    raise AssertionError(f"process identity is still live after termination: pid={pid}")


def _python_child(code: str) -> list[str]:
    return [sys.executable, "-u", "-c", code]


def _force_process_exit(pid: int) -> None:
    kernel32 = process_lifetime._windows_kernel32()
    kernel32.OpenProcess.argtypes = [
        wintypes.DWORD,
        wintypes.BOOL,
        wintypes.DWORD,
    ]
    kernel32.OpenProcess.restype = wintypes.HANDLE
    handle = kernel32.OpenProcess(0x0001, False, pid)
    assert handle
    try:
        kernel32.TerminateProcess.argtypes = [
            wintypes.HANDLE,
            wintypes.UINT,
        ]
        kernel32.TerminateProcess.restype = wintypes.BOOL
        assert kernel32.TerminateProcess(handle, 0xC000013A)
    finally:
        kernel32.CloseHandle(handle)


def test_normal_child_exit_is_observed_but_does_not_prove_capture_completion(
    tmp_path: Path,
) -> None:
    run_dir = tmp_path / "normal"
    seed_synthetic_run(run_dir, _python_child("print('normal exit', flush=True)"))
    wrapper = start_synthetic_supervisor(run_dir)
    status = _wait_for_terminal(run_dir)
    assert status["process_state"] == "EXITED_OBSERVED"
    assert status["terminal"]["exit_code"] == 0
    assert status["capture_state"] == "CAPTURE_COMPLETION_UNPROVEN"
    assert wrapper.wait(timeout=5) == 1
    assert "normal exit" in (run_dir / "pilot-stdout.log").read_text()


def test_nonzero_child_exit_is_recorded_exactly_and_never_succeeds(tmp_path: Path) -> None:
    run_dir = tmp_path / "nonzero"
    seed_synthetic_run(run_dir, _python_child("raise SystemExit(23)"))
    wrapper = start_synthetic_supervisor(run_dir)
    status = _wait_for_terminal(run_dir)
    assert status["process_state"] == "EXITED_OBSERVED"
    assert status["terminal"]["exit_code"] == 23
    assert status["capture_state"] == "CAPTURE_COMPLETION_UNPROVEN"
    assert wrapper.wait(timeout=5) == 1


def test_abrupt_child_termination_is_observed_without_inventing_cause(tmp_path: Path) -> None:
    run_dir = tmp_path / "abrupt-child"
    seed_synthetic_run(run_dir, _python_child("import time; time.sleep(30)"))
    wrapper = start_synthetic_supervisor(run_dir)
    _wait_for_file(run_dir / "child.json")
    child = json.loads((run_dir / "child.json").read_text())
    _force_process_exit(child["identity"]["pid"])
    status = _wait_for_terminal(run_dir)
    assert status["process_state"] == "EXITED_OBSERVED"
    assert status["terminal"]["exit_code"] != 0
    assert status["terminal"]["classification"] == "CHILD_EXIT_OBSERVED"
    assert wrapper.wait(timeout=5) == 1


def test_supervisor_and_child_survive_initiating_shell_exit(tmp_path: Path) -> None:
    run_dir = tmp_path / "initiator-exited"
    code = (
        "from pathlib import Path; import sys; "
        "from tests.process_lifetime_helpers import "
        "seed_synthetic_run, start_synthetic_supervisor; "
        "p=Path(sys.argv[1]); "
        "seed_synthetic_run(p, [sys.executable, '-u', '-c', 'import time; time.sleep(0.7)']); "
        "start_synthetic_supervisor(p)"
    )
    result = subprocess.run([sys.executable, "-c", code, str(run_dir)], timeout=10, check=False)
    assert result.returncode == 0
    status = _wait_for_terminal(run_dir)
    assert status["terminal"]["exit_code"] == 0
    assert status["terminal"]["classification"] == "CHILD_EXIT_OBSERVED"


def test_wrapper_disappearance_leaves_child_unobserved_not_restarted(tmp_path: Path) -> None:
    run_dir = tmp_path / "wrapper-exited"
    seed_synthetic_run(run_dir, _python_child("import time; time.sleep(1.0)"))
    wrapper = start_synthetic_supervisor(run_dir)
    _wait_for_file(run_dir / "child.json")
    child = json.loads((run_dir / "child.json").read_text())
    _force_process_exit(wrapper.pid)
    _wait_for_process_exit(wrapper.pid)
    wrapper.wait(timeout=1)
    _force_process_exit(child["identity"]["pid"])
    _wait_for_process_exit(child["identity"]["pid"])
    status = inspect_owner_run(run_dir)
    assert status["state"] == "EXIT_UNOBSERVED"
    assert status["terminal_receipt_missing"] is True
    assert status["last_heartbeat"] is not None
    assert not (run_dir / "restart-count").exists()


def test_pid_start_identity_mismatch_is_not_treated_as_the_child(tmp_path: Path) -> None:
    run_dir = tmp_path / "identity-mismatch"
    seed_synthetic_run(run_dir, _python_child("import time; time.sleep(3)"))
    start_synthetic_supervisor(run_dir)
    _wait_for_file(run_dir / "child.json")
    child_path = run_dir / "child.json"
    child = json.loads(child_path.read_text())
    child["identity"]["creation_filetime"] = "0000000000000000"
    child_path.write_text(json.dumps(child))
    status = inspect_owner_run(run_dir)
    (run_dir / "identity-mismatch-inspection.json").write_text(
        json.dumps(status, sort_keys=True), encoding="utf-8"
    )
    assert status["state"] == "EXIT_UNOBSERVED"
    assert status["child_alive"] is False
    assert request_graceful_stop(run_dir)["stop_sent"] is False


def test_owner_stop_uses_windows_ctrl_break_and_pilot_handler(tmp_path: Path) -> None:
    run_dir = tmp_path / "owner-stop"
    code = """
import asyncio
import threading
from ov1.market.deribit.ov1_001_pilot import install_owner_stop_handlers

event = threading.Event()
install_owner_stop_handlers(event)
print("ready", flush=True)

async def main():
    while not event.is_set():
        await asyncio.sleep(0.05)
    print("stopped=" + str(event.is_set()), flush=True)

asyncio.run(main())
"""
    seed_synthetic_run(run_dir, _python_child(code), heartbeat_seconds=60)
    start_synthetic_supervisor(run_dir)
    _wait_for_file(run_dir / "child.json")
    deadline = time.monotonic() + 4
    while time.monotonic() < deadline and "ready" not in (run_dir / "pilot-stdout.log").read_text():
        time.sleep(0.03)
    assert "ready" in (run_dir / "pilot-stdout.log").read_text()
    assert request_graceful_stop(run_dir)["stop_sent"] is True
    status = _wait_for_terminal(run_dir)
    assert status["terminal"]["exit_code"] == 0
    assert status["terminal"]["classification"] == "OWNER_STOP_EXIT_OBSERVED"
    assert '"event":"OWNER_STOP_REQUESTED"' in (run_dir / "pilot-stdout.log").read_text()
    assert "stopped=True" in (run_dir / "pilot-stdout.log").read_text()


def test_ctrl_c_handler_records_graceful_stop_in_child(tmp_path: Path) -> None:
    run_dir = tmp_path / "ctrl-c"
    code = """
import signal
import threading
from ov1.market.deribit.ov1_001_pilot import install_owner_stop_handlers

event = threading.Event()
install_owner_stop_handlers(event)
signal.raise_signal(signal.SIGINT)
print("sigint_handled=" + str(event.is_set()), flush=True)
"""
    seed_synthetic_run(run_dir, _python_child(code))
    start_synthetic_supervisor(run_dir)
    status = _wait_for_terminal(run_dir)
    output = (run_dir / "pilot-stdout.log").read_text()
    assert status["terminal"]["exit_code"] == 0
    assert '"event":"OWNER_STOP_REQUESTED"' in output
    assert "sigint_handled=True" in output


def test_finalization_failure_remains_separate_from_observed_exit(tmp_path: Path) -> None:
    run_dir = tmp_path / "finalization-failure"
    session_id = "synthetic-finalize-0001"
    seed_synthetic_run(
        run_dir,
        _python_child("raise SystemExit(4)"),
        session_id=session_id,
    )
    session_dir = run_dir / "capture" / session_id
    session_dir.mkdir()
    (session_dir / "pilot-finalization.json").write_text(
        json.dumps(
            {
                "schema_version": "ov1.ov1_001_finalization.v1",
                "capture_session_id": session_id,
                "finalization_state": "FINALIZATION_FAILED",
                "completion_state": "INTERRUPTED",
                "capture_manifest_sha256": None,
            }
        ),
        encoding="utf-8",
    )
    start_synthetic_supervisor(run_dir)
    status = _wait_for_terminal(run_dir)
    assert status["process_state"] == "EXITED_OBSERVED"
    assert status["terminal"]["exit_code"] == 4
    assert status["terminal"]["finalization_state"] == "FINALIZATION_FAILED"
    assert status["terminal"]["capture_state"] == "CAPTURE_COMPLETION_UNPROVEN"


def test_launch_receipt_write_failure_fails_before_spawning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = Path("configs/research/ov1_001_minimum_data_pilot.yaml")
    _, config_hash = __import__(
        "ov1.market.deribit.ov1_001_pilot", fromlist=["load_pilot_config"]
    ).load_pilot_config(config)
    authorization = tmp_path / "owner-authorization.json"
    authorization.write_text(
        json.dumps(
            {
                "task_id": "OV1-001-FOUR-HOUR-PUBLIC-DATA-PILOT",
                "authorized": True,
                "scope": "PUBLIC_UNAUTHENTICATED_DERIBIT_MARKET_DATA_ONLY",
                "maximum_captures": 1,
                "maximum_duration_seconds": 14_400,
                "config_sha256": config_hash,
                "private_api_allowed": False,
                "orders_allowed": False,
            }
        ),
        encoding="utf-8",
    )
    spawned = False

    def fail_launch_receipt(path: Path, value: object) -> None:
        if path.name == "launch.json":
            raise OSError("injected durable write failure")
        raise AssertionError("unexpected receipt write")

    def spawn_must_not_run(_run_dir: Path) -> None:
        nonlocal spawned
        spawned = True
        raise AssertionError("child wrapper must not spawn")

    monkeypatch.setattr(process_lifetime, "_atomic_json", fail_launch_receipt)
    monkeypatch.setattr(
        process_lifetime,
        "_authorization_claim_path",
        lambda authorization_sha256: tmp_path / f"{authorization_sha256}.claim.json",
    )
    monkeypatch.setattr(process_lifetime, "_spawn_wrapper", spawn_must_not_run)
    with pytest.raises(OSError, match="injected durable write failure"):
        launch_owner_pilot(
            authorization_path=authorization,
            duration_seconds=14_400,
            output_root=tmp_path / "raw",
            config_path=config,
            run_root=tmp_path / "runs",
        )
    assert spawned is False


def test_one_capture_authorization_cannot_launch_twice(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = Path("configs/research/ov1_001_minimum_data_pilot.yaml")
    _, config_hash = load_pilot_config(config)
    authorization = tmp_path / "owner-authorization.json"
    authorization.write_text(
        json.dumps(
            {
                "task_id": "OV1-001-FOUR-HOUR-PUBLIC-DATA-PILOT",
                "authorized": True,
                "scope": "PUBLIC_UNAUTHENTICATED_DERIBIT_MARKET_DATA_ONLY",
                "maximum_captures": 1,
                "maximum_duration_seconds": 14_400,
                "config_sha256": config_hash,
                "private_api_allowed": False,
                "orders_allowed": False,
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(
        process_lifetime,
        "_authorization_claim_path",
        lambda authorization_sha256: tmp_path / f"{authorization_sha256}.claim.json",
    )
    spawned: list[Path] = []

    def record_synthetic_spawn(run_dir: Path) -> None:
        spawned.append(run_dir)
        launch = process_lifetime._read_json(run_dir / "launch.json")
        identity = process_lifetime._process_identity(os.getpid())
        launch["wrapper_identity"] = identity
        launch["child_identity"] = identity
        process_lifetime._atomic_json(run_dir / "launch.json", launch)
        process_lifetime._atomic_json(
            run_dir / "wrapper.json", {"run_id": launch["run_id"], "identity": identity}
        )
        (run_dir / "child.json").write_text(
            json.dumps(
                {
                    "run_id": launch["run_id"],
                    "identity": identity,
                }
            ),
            encoding="utf-8",
        )

    monkeypatch.setattr(process_lifetime, "_spawn_wrapper", record_synthetic_spawn)

    def launch_once() -> dict[str, Any]:
        return process_lifetime.launch_owner_pilot(
            authorization_path=authorization,
            duration_seconds=14_400,
            output_root=tmp_path / "raw",
            config_path=config,
            run_root=tmp_path / "runs",
        )

    first = launch_once()
    assert first["state"] == "RUNNING"
    first_run_dir = Path(first["run_dir"])
    launch_receipt = process_lifetime._read_json(first_run_dir / "launch.json")
    claim_path = launch_receipt["authorization_claim_path"]
    assert Path(claim_path).is_file()
    process_lifetime.validate_owner_pilot_child(
        first_run_dir,
        duration_seconds=14_400,
        output_root=tmp_path / "raw",
        config_path=config,
        session_id=launch_receipt["session_id"],
    )
    with pytest.raises(ValueError, match="already consumed"):
        launch_once()
    assert len(spawned) == 1


def test_worker_rejects_public_launch_without_one_use_claim(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = Path("configs/research/ov1_001_minimum_data_pilot.yaml")
    _, config_hash = load_pilot_config(config)
    authorization = tmp_path / "fresh-owner-authorization.json"
    authorization.write_text(
        json.dumps(
            {
                "task_id": "OV1-001-FOUR-HOUR-PUBLIC-DATA-PILOT",
                "authorized": True,
                "scope": "PUBLIC_UNAUTHENTICATED_DERIBIT_MARKET_DATA_ONLY",
                "maximum_captures": 1,
                "maximum_duration_seconds": 60,
                "config_sha256": config_hash,
                "private_api_allowed": False,
                "orders_allowed": False,
            }
        ),
        encoding="utf-8",
    )
    claim_path = tmp_path / "missing-claim.json"
    monkeypatch.setattr(
        process_lifetime, "_authorization_claim_path", lambda _authorization_sha256: claim_path
    )
    run_dir = tmp_path / "direct-worker"
    session_id = "synthetic-worker-0001"
    seed_synthetic_run(run_dir, _python_child("print('must not spawn')"), session_id=session_id)
    launch = process_lifetime._read_json(run_dir / "launch.json")
    launch.update(
        {
            "mode": "PUBLIC_PILOT",
            "session_id": session_id,
            "config_path": str(config.resolve()),
            "config_sha256": config_hash,
            "authorization_path": str(authorization.resolve()),
            "authorization_sha256": process_lifetime._sha256(authorization),
            "authorization_claim_path": str(claim_path),
            "requested_duration_seconds": 60,
            "child_argv": process_lifetime._pilot_child_argv(
                run_dir=run_dir,
                duration_seconds=60,
                output_root=run_dir / "capture",
                config_path=config,
                session_id=session_id,
            ),
        }
    )
    process_lifetime._atomic_json(run_dir / "launch.json", launch)
    with pytest.raises(ValueError, match="claim is absent"):
        process_lifetime.supervise_run(run_dir)
    assert not (run_dir / "child.json").exists()


def test_terminal_receipt_write_failure_is_explicit_in_last_heartbeat(tmp_path: Path) -> None:
    run_dir = tmp_path / "terminal-write-failure"
    seed_synthetic_run(run_dir, _python_child("print('exit', flush=True)"))
    (run_dir / "terminal.json").mkdir()
    wrapper = start_synthetic_supervisor(run_dir)
    assert wrapper.wait(timeout=10) == 5
    status = inspect_owner_run(run_dir)
    assert status["state"] == "TERMINAL_RECEIPT_MISSING"
    assert status["last_heartbeat"]["wrapper_state"] == "TERMINAL_RECEIPT_WRITE_FAILED"
    assert status["last_heartbeat"]["terminal_receipt_error"]


def test_incomplete_terminal_temp_is_not_interpreted_as_an_exit_receipt(tmp_path: Path) -> None:
    run_dir = tmp_path / "incomplete-receipt"
    seed_synthetic_run(run_dir, _python_child("raise SystemExit(0)"))
    (run_dir / "terminal.json.partial.tmp").write_text('{"exit_code":0', encoding="utf-8")
    status = inspect_owner_run(run_dir)
    assert status["state"] == "TERMINAL_RECEIPT_MISSING"
    assert status["incomplete_terminal_files"] == ["terminal.json.partial.tmp"]


def test_supervisor_does_not_restart_after_child_failure(tmp_path: Path) -> None:
    run_dir = tmp_path / "no-restart"
    marker = tmp_path / "start-count.txt"
    code = (
        f"from pathlib import Path; p=Path({str(marker)!r}); "
        "p.write_text((p.read_text() if p.exists() else '')+'x'); raise SystemExit(9)"
    )
    seed_synthetic_run(run_dir, _python_child(code))
    start_synthetic_supervisor(run_dir)
    status = _wait_for_terminal(run_dir)
    time.sleep(0.35)
    assert status["terminal"]["exit_code"] == 9
    assert marker.read_text() == "x"
