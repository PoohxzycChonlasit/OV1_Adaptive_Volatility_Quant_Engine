from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import uuid
from ctypes import wintypes
from pathlib import Path
from typing import Any

import pytest

from ov1.market import process_lifetime
from ov1.market.deribit.ov1_001_pilot import load_pilot_config
from ov1.market.process_lifetime import (
    inspect_owner_run,
    launch_owner_pilot,
    request_graceful_stop,
)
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
    return [process_lifetime._runtime_python_executable(), "-u", "-c", code]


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


def test_production_owner_launch_binds_pilot_child_without_network(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = Path("configs/research/ov1_001_minimum_data_pilot.yaml").resolve()
    _, config_sha256 = load_pilot_config(config)
    authorization = tmp_path / "synthetic-local-authorization-fixture.json"
    authorization.write_text(
        json.dumps(
            {
                "synthetic_test_fixture": True,
                "task_id": "OV1-001-FOUR-HOUR-PUBLIC-DATA-PILOT",
                "authorized": True,
                "scope": "PUBLIC_UNAUTHENTICATED_DERIBIT_MARKET_DATA_ONLY",
                "maximum_captures": 1,
                "maximum_duration_seconds": 60,
                "config_sha256": config_sha256,
                "private_api_allowed": False,
                "orders_allowed": False,
            }
        ),
        encoding="utf-8",
    )
    sitecustomize = tmp_path / "sitecustomize.py"
    sitecustomize.write_text(
        "from ov1.market.deribit import ov1_001_pilot\n"
        "def _blocked_capture(**kwargs):\n"
        "    print('SYNTHETIC_NO_NETWORK_CAPTURE_BLOCK', flush=True)\n"
        "    raise RuntimeError('synthetic integration stopped before network capture')\n"
        "ov1_001_pilot.capture_public_pilot_session_sync = _blocked_capture\n",
        encoding="utf-8",
    )
    prior_pythonpath = os.environ.get("PYTHONPATH")
    monkeypatch.setenv(
        "PYTHONPATH",
        os.pathsep.join(part for part in (str(tmp_path), prior_pythonpath) if part),
    )
    output_root = tmp_path / "capture"
    launch_result = launch_owner_pilot(
        authorization_path=authorization,
        duration_seconds=60,
        output_root=output_root,
        config_path=config,
        run_root=tmp_path / "owner-runs",
    )
    run_dir = Path(launch_result["run_dir"])
    status = _wait_for_terminal(run_dir, timeout=15)

    assert status["process_state"] == "EXITED_OBSERVED"
    assert status["terminal"]["exit_code"] == 2
    child_output = (run_dir / "pilot-stdout.log").read_text(encoding="utf-8")
    assert "SYNTHETIC_NO_NETWORK_CAPTURE_BLOCK" in child_output
    assert "PILOT_START_FAILED" in child_output
    launch = process_lifetime._read_json(run_dir / "launch.json")
    child = process_lifetime._read_json(run_dir / "child.json")
    acknowledgement = process_lifetime._read_json(run_dir / "child-startup.json")
    wrapper_receipt = process_lifetime._read_json(run_dir / "wrapper.json")
    authorization_hash = process_lifetime._sha256(authorization)
    claim_path = process_lifetime._authorization_claim_path(authorization_hash)
    assert (
        Path(launch["child_argv"][0]).resolve()
        == Path(getattr(sys, "_base_executable", sys.executable)).resolve()
    )
    assert launch["spawn_identity"] == child["identity"] == acknowledgement["identity"]
    assert acknowledgement["parent_identity"] == launch["wrapper_identity"]
    assert acknowledgement["executable"] == launch["child_argv"][0]
    assert wrapper_receipt["executable"] == launch["child_argv"][0]
    assert child["startup_nonce_sha256"] == launch["startup_nonce_sha256"]
    assert child["startup_ack_sha256"] == process_lifetime._sha256(run_dir / "child-startup.json")
    assert not list(output_root.glob("*")) if output_root.exists() else True
    assert launch["authorization_path"] == str(authorization.resolve())
    assert process_lifetime._read_json(claim_path)["run_id"] == launch["run_id"]
    (run_dir / "integration-result.json").write_text(
        json.dumps(
            {
                "mode": "PRODUCTION_OWNER_LAUNCH_SYNTHETIC_AUTH_FIXTURE_NO_NETWORK",
                "owner_launcher": "launch_owner_pilot -> _spawn_wrapper -> supervise_run",
                "wrapper_identity": launch["wrapper_identity"],
                "wrapper_executable": wrapper_receipt["executable"],
                "popen_identity": launch["spawn_identity"],
                "child_reported_identity": acknowledgement["identity"],
                "child_parent_identity": acknowledgement["parent_identity"],
                "child_executable": acknowledgement["executable"],
                "child_argv": launch["child_argv"],
                "startup_nonce_sha256": launch["startup_nonce_sha256"],
                "startup_ack_sha256": child["startup_ack_sha256"],
                "pilot_validation_output": child_output,
                "terminal_classification": status["terminal"]["classification"],
                "terminal_exit_code": status["terminal"]["exit_code"],
                "capture_started": False,
                "capture_session_directory_created": False,
                "authorization_fixture_path": str(authorization),
                "authorization_fixture_only": True,
                "authorization_fixture_sha256": authorization_hash,
                "authorization_claim_path": str(claim_path),
                "authorization_claim_sha256": process_lifetime._sha256(claim_path),
                "network_stub_path": str(sitecustomize),
                "network_stub_sha256": process_lifetime._sha256(sitecustomize),
                "network_entrypoint_replaced_before_capture": True,
            },
            sort_keys=True,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    claim_path.unlink(missing_ok=True)


def test_startup_ack_rejects_wrong_process_and_cross_run_replay() -> None:
    nonce_a = uuid.uuid4().hex
    child_executable = process_lifetime._runtime_python_executable()
    identity = {"pid": 1234, "creation_filetime": "0000000000000001"}
    parent = {"pid": 4321, "creation_filetime": "0000000000000002"}
    launch_a = {
        "run_id": "run-a",
        "session_id": "session-a",
        "child_argv": [child_executable],
        "startup_nonce_sha256": process_lifetime._startup_nonce_sha256(nonce_a),
        "wrapper_identity": parent,
        "spawn_identity": identity,
    }
    acknowledgement_a = {
        "schema_version": process_lifetime._STARTUP_ACK_SCHEMA,
        "run_id": "run-a",
        "session_id": "session-a",
        "startup_nonce_sha256": launch_a["startup_nonce_sha256"],
        "identity": identity,
        "parent_identity": parent,
        "executable": child_executable,
    }
    assert process_lifetime._startup_ack_matches(
        acknowledgement_a, launch_a, spawn_identity=identity
    )

    wrong_pid = {**acknowledgement_a, "identity": {**identity, "pid": 1235}}
    wrong_creation = {
        **acknowledgement_a,
        "identity": {**identity, "creation_filetime": "0000000000000003"},
    }
    wrong_parent = {**acknowledgement_a, "parent_identity": identity}
    launch_b = {
        **launch_a,
        "run_id": "run-b",
        "session_id": "session-b",
        "startup_nonce_sha256": process_lifetime._startup_nonce_sha256(uuid.uuid4().hex),
    }
    assert not process_lifetime._startup_ack_matches(wrong_pid, launch_a, spawn_identity=identity)
    assert not process_lifetime._startup_ack_matches(
        wrong_creation, launch_a, spawn_identity=identity
    )
    assert not process_lifetime._startup_ack_matches(
        wrong_parent, launch_a, spawn_identity=identity
    )
    assert not process_lifetime._startup_ack_matches(
        acknowledgement_a, launch_b, spawn_identity=identity
    )


def test_startup_ack_from_prior_run_blocks_spawn(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    first_run = tmp_path / "startup-ack-first-run"
    first_nonce = uuid.uuid4().hex
    seed_synthetic_run(
        first_run,
        _python_child("print('first run')"),
        session_id="startup-first",
        startup_nonce=first_nonce,
    )
    first_launch = process_lifetime._read_json(first_run / "launch.json")
    first_ack = {
        "schema_version": process_lifetime._STARTUP_ACK_SCHEMA,
        "run_id": first_launch["run_id"],
        "session_id": first_launch["session_id"],
        "startup_nonce_sha256": first_launch["startup_nonce_sha256"],
        "identity": {"pid": 1234, "creation_filetime": "0000000000000001"},
        "parent_identity": {"pid": 4321, "creation_filetime": "0000000000000002"},
        "executable": first_launch["child_argv"][0],
    }
    first_ack_path = first_run / "child-startup.json"
    first_ack_path.write_text(json.dumps(first_ack), encoding="utf-8")

    second_run = tmp_path / "startup-ack-second-run"
    second_nonce = uuid.uuid4().hex
    marker = tmp_path / "second-run-child-started.txt"
    seed_synthetic_run(
        second_run,
        _python_child(f"from pathlib import Path; Path({str(marker)!r}).write_text('started')"),
        session_id="startup-second",
        startup_nonce=second_nonce,
    )
    (second_run / "child-startup.json").write_bytes(first_ack_path.read_bytes())
    monkeypatch.setenv(process_lifetime._STARTUP_NONCE_ENV, second_nonce)

    with pytest.raises(ValueError, match="startup acknowledgement already exists"):
        process_lifetime.supervise_run(second_run, allow_synthetic=True)
    assert not marker.exists()
    assert not (second_run / "child.json").exists()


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
        "from ov1.market.process_lifetime import _runtime_python_executable; "
        "p=Path(sys.argv[1]); "
        "seed_synthetic_run(p, [_runtime_python_executable(), '-u', '-c', "
        "'import time; time.sleep(0.7)']); "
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
    heartbeat_path = run_dir / "heartbeat.json"
    _wait_for_file(heartbeat_path, timeout=5.0)
    heartbeat = json.loads(heartbeat_path.read_text())
    assert isinstance(heartbeat, dict), f"heartbeat must be a JSON object: {heartbeat!r}"
    assert heartbeat.get("run_id") == child.get("run_id"), (
        f"heartbeat run identity did not match child receipt: {heartbeat!r}"
    )
    assert heartbeat.get("child_identity") == child.get("identity"), (
        f"heartbeat child identity did not match child receipt: {heartbeat!r}"
    )
    assert heartbeat.get("wrapper_identity", {}).get("pid") == wrapper.pid, (
        f"heartbeat wrapper identity did not match live supervisor: {heartbeat!r}"
    )
    assert heartbeat.get("wrapper_state") == "RUNNING", (
        f"expected a running wrapper heartbeat before termination: {heartbeat!r}"
    )
    assert heartbeat.get("child_state") == "RUNNING", (
        f"expected the child to be alive before wrapper termination: {heartbeat!r}"
    )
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

    def record_synthetic_spawn(run_dir: Path, *, startup_nonce: str) -> None:
        spawned.append(run_dir)
        launch = process_lifetime._read_json(run_dir / "launch.json")
        identity = process_lifetime._process_identity(os.getpid())
        wrapper_identity = process_lifetime._process_identity(os.getppid())
        launch["child_argv"][0] = sys.executable
        launch["wrapper_identity"] = wrapper_identity
        launch["spawn_identity"] = identity
        monkeypatch.setenv(process_lifetime._STARTUP_NONCE_ENV, startup_nonce)
        acknowledgement = {
            "schema_version": process_lifetime._STARTUP_ACK_SCHEMA,
            "run_id": launch["run_id"],
            "session_id": launch["session_id"],
            "startup_nonce_sha256": process_lifetime._startup_nonce_sha256(startup_nonce),
            "identity": identity,
            "parent_identity": wrapper_identity,
            "executable": sys.executable,
            "started_at_utc": process_lifetime._utc_now(),
        }
        ack_path = run_dir / "child-startup.json"
        process_lifetime._atomic_json(ack_path, acknowledgement)
        launch["child_identity"] = identity
        launch["startup_ack_sha256"] = process_lifetime._sha256(ack_path)
        process_lifetime._atomic_json(run_dir / "launch.json", launch)
        process_lifetime._atomic_json(
            run_dir / "wrapper.json",
            {"run_id": launch["run_id"], "identity": wrapper_identity},
        )
        (run_dir / "child.json").write_text(
            json.dumps(
                {
                    "run_id": launch["run_id"],
                    "identity": identity,
                    "startup_nonce_sha256": launch["startup_nonce_sha256"],
                    "startup_ack_sha256": launch["startup_ack_sha256"],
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
            "startup_nonce_sha256": process_lifetime._startup_nonce_sha256(
                "synthetic-missing-claim-nonce"
            ),
            "child_argv": process_lifetime._pilot_child_argv(
                run_dir=run_dir,
                duration_seconds=60,
                output_root=run_dir / "capture",
                config_path=config,
                session_id=session_id,
            ),
        }
    )
    monkeypatch.setenv(process_lifetime._STARTUP_NONCE_ENV, "synthetic-missing-claim-nonce")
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
