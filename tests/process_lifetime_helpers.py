from __future__ import annotations

import json
import os
import subprocess
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from ov1.market.process_lifetime import (
    _WINDOWS_CREATE_NEW_PROCESS_GROUP,
    _WINDOWS_DETACHED_PROCESS,
    _hidden_startupinfo,
    _process_identity,
    _repo_root,
    _runtime_environment,
    _runtime_python_executable,
    _sha256,
    _startup_nonce_sha256,
)


def seed_synthetic_run(
    run_dir: Path,
    child_argv: list[str],
    *,
    heartbeat_seconds: float = 0.1,
    session_id: str | None = None,
    startup_nonce: str | None = None,
    requested_duration_seconds: int = 30,
) -> None:
    run_dir.mkdir(parents=True)
    run_id = f"test-{uuid.uuid4().hex}"
    capture_root = run_dir / "capture"
    capture_root.mkdir()
    config_path = _repo_root() / "configs/research/ov1_001_minimum_data_pilot.yaml"
    receipt: dict[str, Any] = {
        "schema_version": "ov1.owner_pilot_launch.v1",
        "run_id": run_id,
        "mode": "SYNTHETIC_TEST",
        "session_id": session_id,
        "repository_root": str(_repo_root()),
        "source_commit": "synthetic-test",
        "config_path": str(config_path),
        "config_sha256": _sha256(config_path),
        "authorization_path": None,
        "authorization_sha256": None,
        "child_argv": child_argv,
        "startup_nonce_sha256": (
            _startup_nonce_sha256(startup_nonce) if startup_nonce is not None else None
        ),
        "capture_output_root": str(capture_root),
        "stdout_path": str(run_dir / "pilot-stdout.log"),
        "stderr_path": str(run_dir / "pilot-stderr.log"),
        "launch_receipt_path": str(run_dir / "launch.json"),
        "terminal_receipt_path": str(run_dir / "terminal.json"),
        "heartbeat_path": str(run_dir / "heartbeat.json"),
        "requested_duration_seconds": requested_duration_seconds,
        "created_at_utc": datetime.now(UTC).isoformat(),
        "launcher_identity": _process_identity(os.getpid()),
        "wrapper_identity": None,
        "child_identity": None,
        "heartbeat_seconds": heartbeat_seconds,
        "private_api_allowed": False,
        "authenticated": False,
        "orders_enabled": False,
        "paper_execution_enabled": False,
        "live_trading_enabled": False,
    }
    (run_dir / "launch.json").write_text(json.dumps(receipt), encoding="utf-8")


def start_synthetic_supervisor(
    run_dir: Path, *, startup_nonce: str | None = None
) -> subprocess.Popen[bytes]:
    code = (
        "import sys; from pathlib import Path; "
        "from ov1.market.process_lifetime import supervise_run; "
        "raise SystemExit(supervise_run(Path(sys.argv[1]), allow_synthetic=True))"
    )
    stdout = (run_dir / "wrapper-stdout.log").open("ab", buffering=0)
    stderr = (run_dir / "wrapper-stderr.log").open("ab", buffering=0)
    try:
        return subprocess.Popen(
            [_runtime_python_executable(), "-u", "-c", code, str(run_dir)],
            cwd=_repo_root(),
            stdin=subprocess.DEVNULL,
            stdout=stdout,
            stderr=stderr,
            close_fds=True,
            env=_runtime_environment(startup_nonce=startup_nonce),
            creationflags=_WINDOWS_DETACHED_PROCESS | _WINDOWS_CREATE_NEW_PROCESS_GROUP,
            startupinfo=_hidden_startupinfo(),
        )
    finally:
        stdout.close()
        stderr.close()
