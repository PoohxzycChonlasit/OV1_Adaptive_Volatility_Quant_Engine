"""Small Windows process boundary for the owner-operated OV1-001 pilot."""

from __future__ import annotations

import argparse
import contextlib
import ctypes
import hashlib
import json
import os
import subprocess
import sys
import time
import uuid
from ctypes import wintypes
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from ov1.market.deribit.ov1_001_pilot import load_pilot_config
from ov1.market.deribit.public_capture import _commit_id, _session_id

_HEARTBEAT_SECONDS = 15.0
_WINDOWS_DETACHED_PROCESS = 0x00000008
_WINDOWS_CREATE_NEW_PROCESS_GROUP = 0x00000200
_WINDOWS_CREATE_NEW_CONSOLE = 0x00000010
_WINDOWS_STARTF_USESHOWWINDOW = 0x00000001
_WINDOWS_SW_HIDE = 0
_WINDOWS_CTRL_BREAK_EVENT = 1
_WINDOWS_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_STARTUP_NONCE_ENV = "OV1_OWNER_STARTUP_NONCE"
_STARTUP_ACK_SCHEMA = "ov1.owner_pilot_child_startup.v1"
_STARTUP_ACK_TIMEOUT_SECONDS = 10.0


def _utc_now() -> str:
    return datetime.now(UTC).isoformat(timespec="microseconds").replace("+00:00", "Z")


def _canonical_bytes(value: Any) -> bytes:
    return (
        json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False) + "\n"
    ).encode()


def _atomic_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f"{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        with temporary.open("xb") as stream:
            stream.write(_canonical_bytes(value))
            stream.flush()
            os.fsync(stream.fileno())
        replace_deadline = time.monotonic() + 1.0
        while True:
            try:
                os.replace(temporary, path)
                break
            except PermissionError:
                if os.name != "nt" or time.monotonic() >= replace_deadline:
                    raise
                time.sleep(0.02)
        if os.name != "nt":
            descriptor = os.open(path.parent, os.O_RDONLY)
            try:
                os.fsync(descriptor)
            finally:
                os.close(descriptor)
    finally:
        with contextlib.suppress(FileNotFoundError):
            temporary.unlink()


def _create_json_once(path: Path, value: Any) -> None:
    """Durably create a receipt without replacing an earlier run's evidence."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("xb") as stream:
        stream.write(_canonical_bytes(value))
        stream.flush()
        os.fsync(stream.fileno())


def _read_json(path: Path) -> dict[str, Any]:
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError(f"receipt must contain a JSON object: {path.name}")
    return value


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _authorization_claim_path(authorization_sha256: str) -> Path:
    return (
        _repo_root()
        / "evidence"
        / "OV1-001"
        / "owner_authorization_claims"
        / f"{authorization_sha256}.json"
    )


def _claim_authorization(authorization_sha256: str, *, run_id: str, session_id: str) -> Path:
    path = _authorization_claim_path(authorization_sha256)
    path.parent.mkdir(parents=True, exist_ok=True)
    receipt = {
        "schema_version": "ov1.owner_pilot_authorization_claim.v1",
        "authorization_sha256": authorization_sha256,
        "run_id": run_id,
        "session_id": session_id,
        "claimed_at_utc": _utc_now(),
    }
    try:
        with path.open("xb") as stream:
            stream.write(_canonical_bytes(receipt))
            stream.flush()
            os.fsync(stream.fileno())
    except FileExistsError as exc:
        raise ValueError("this one-capture owner authorization was already consumed") from exc
    if _read_json(path) != receipt:
        raise OSError("owner authorization claim read-back mismatch; child was not started")
    return path


def _sync_file(path: Path) -> None:
    if path.exists():
        with path.open("ab") as stream:
            os.fsync(stream.fileno())


def _windows_kernel32() -> Any:
    if os.name != "nt":
        raise OSError("the qualified pilot owner process boundary currently requires Windows")
    return ctypes.WinDLL("kernel32", use_last_error=True)


def process_creation_identity(pid: int) -> str | None:
    """Return active process creation FILETIME, or None if the PID is not active."""
    kernel32 = _windows_kernel32()
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.GetProcessTimes.argtypes = [
        wintypes.HANDLE,
        ctypes.POINTER(wintypes.FILETIME),
        ctypes.POINTER(wintypes.FILETIME),
        ctypes.POINTER(wintypes.FILETIME),
        ctypes.POINTER(wintypes.FILETIME),
    ]
    kernel32.GetProcessTimes.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL
    kernel32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    kernel32.GetExitCodeProcess.restype = wintypes.BOOL
    handle = kernel32.OpenProcess(_WINDOWS_PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        error = ctypes.get_last_error()
        if error in {6, 87, 1168}:
            return None
        raise OSError(error, "OpenProcess failed while checking process identity")
    creation = ctypes.wintypes.FILETIME()
    exited = ctypes.wintypes.FILETIME()
    kernel = ctypes.wintypes.FILETIME()
    user = ctypes.wintypes.FILETIME()
    try:
        if not kernel32.GetProcessTimes(
            handle,
            ctypes.byref(creation),
            ctypes.byref(exited),
            ctypes.byref(kernel),
            ctypes.byref(user),
        ):
            raise ctypes.WinError(ctypes.get_last_error())
        exit_code = wintypes.DWORD()
        if not kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
            raise ctypes.WinError(ctypes.get_last_error())
        if exit_code.value != 259:  # STILL_ACTIVE
            return None
        return f"{creation.dwHighDateTime:08x}{creation.dwLowDateTime:08x}"
    finally:
        kernel32.CloseHandle(handle)


def _identity_matches(identity: dict[str, Any] | None) -> bool:
    if not isinstance(identity, dict):
        return False
    pid = identity.get("pid")
    start = identity.get("creation_filetime")
    if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0 or not isinstance(start, str):
        return False
    try:
        return process_creation_identity(pid) == start
    except OSError:
        return False


def _process_identity(pid: int) -> dict[str, Any]:
    creation = process_creation_identity(pid)
    if creation is None:
        raise RuntimeError(f"process {pid} exited before its creation identity was recorded")
    return {"pid": pid, "creation_filetime": creation}


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[3]


def _runtime_python_executable() -> str:
    """Use the actual interpreter image rather than a venv launcher shim."""
    executable = getattr(sys, "_base_executable", None) or sys.executable
    return str(Path(executable).resolve())


def _runtime_environment(*, startup_nonce: str | None = None) -> dict[str, str]:
    """Keep the active source and installed packages available to the base interpreter."""
    environment = os.environ.copy()
    environment.pop(_STARTUP_NONCE_ENV, None)
    inherited_paths = environment.get("PYTHONPATH", "").split(os.pathsep)
    import_paths = [str((_repo_root() / "src").resolve())]
    for candidate in (*sys.path, *inherited_paths):
        if candidate and Path(candidate).name.casefold() == "site-packages":
            resolved = str(Path(candidate).resolve())
            if Path(resolved).is_dir():
                import_paths.append(resolved)
    unique_paths: list[str] = []
    seen: set[str] = set()
    for candidate in (*import_paths, *inherited_paths):
        if not candidate:
            continue
        key = os.path.normcase(os.path.abspath(candidate))
        if key not in seen:
            seen.add(key)
            unique_paths.append(candidate)
    if unique_paths:
        environment["PYTHONPATH"] = os.pathsep.join(unique_paths)
    if startup_nonce is not None:
        environment[_STARTUP_NONCE_ENV] = startup_nonce
    return environment


def _startup_nonce_sha256(startup_nonce: str) -> str:
    return hashlib.sha256(startup_nonce.encode("ascii")).hexdigest()


def _startup_ack_matches(
    acknowledgement: dict[str, Any],
    launch: dict[str, Any],
    *,
    spawn_identity: dict[str, Any] | None,
) -> bool:
    child_argv = launch.get("child_argv")
    return (
        acknowledgement.get("schema_version") == _STARTUP_ACK_SCHEMA
        and acknowledgement.get("run_id") == launch.get("run_id")
        and acknowledgement.get("session_id") == launch.get("session_id")
        and acknowledgement.get("startup_nonce_sha256") == launch.get("startup_nonce_sha256")
        and isinstance(spawn_identity, dict)
        and acknowledgement.get("identity") == spawn_identity
        and acknowledgement.get("parent_identity") == launch.get("wrapper_identity")
        and isinstance(child_argv, list)
        and bool(child_argv)
        and acknowledgement.get("executable") == child_argv[0]
        and launch.get("spawn_identity") == spawn_identity
        and isinstance(launch.get("startup_nonce_sha256"), str)
        and len(launch["startup_nonce_sha256"]) == 64
    )


def _write_child_startup_ack(
    run_dir: Path, *, launch: dict[str, Any], session_id: str | None
) -> dict[str, Any]:
    startup_nonce = os.environ.get(_STARTUP_NONCE_ENV)
    expected_nonce_hash = launch.get("startup_nonce_sha256")
    if (
        not isinstance(startup_nonce, str)
        or not startup_nonce
        or not isinstance(expected_nonce_hash, str)
        or _startup_nonce_sha256(startup_nonce) != expected_nonce_hash
    ):
        raise ValueError("owner child startup nonce is absent or does not match this run")
    if not isinstance(launch.get("run_id"), str) or launch.get("session_id") != session_id:
        raise ValueError("owner child startup run or session identity does not match")
    identity = _process_identity(os.getpid())
    parent_identity = _process_identity(os.getppid())
    acknowledgement = {
        "schema_version": _STARTUP_ACK_SCHEMA,
        "run_id": launch["run_id"],
        "session_id": session_id,
        "startup_nonce_sha256": expected_nonce_hash,
        "identity": identity,
        "parent_identity": parent_identity,
        "executable": sys.executable,
        "started_at_utc": _utc_now(),
    }
    acknowledgement_path = run_dir / "child-startup.json"
    if acknowledgement_path.exists():
        existing = _read_json(acknowledgement_path)
        if (
            existing.get("schema_version") != _STARTUP_ACK_SCHEMA
            or existing.get("run_id") != acknowledgement["run_id"]
            or existing.get("session_id") != acknowledgement["session_id"]
            or existing.get("startup_nonce_sha256") != expected_nonce_hash
            or existing.get("identity") != identity
            or existing.get("parent_identity") != parent_identity
            or existing.get("executable") != sys.executable
        ):
            raise ValueError(
                "owner child startup acknowledgement is stale or belongs to another process"
            )
        return existing
    _create_json_once(acknowledgement_path, acknowledgement)
    return acknowledgement


def _validate_authorization(
    path: Path, *, duration_seconds: int, config_sha256: str
) -> tuple[Path, str]:
    receipt_path = path.resolve(strict=True)
    receipt = _read_json(receipt_path)
    max_duration = receipt.get("maximum_duration_seconds")
    max_captures = receipt.get("maximum_captures")
    if (
        receipt.get("authorized") is not True
        or receipt.get("scope") != "PUBLIC_UNAUTHENTICATED_DERIBIT_MARKET_DATA_ONLY"
        or isinstance(max_captures, bool)
        or max_captures != 1
        or isinstance(max_duration, bool)
        or not isinstance(max_duration, int)
        or not duration_seconds <= max_duration <= 14_400
        or receipt.get("config_sha256") != config_sha256
        or receipt.get("task_id") != "OV1-001-FOUR-HOUR-PUBLIC-DATA-PILOT"
    ):
        raise ValueError("owner authorization receipt does not cover this exact public pilot")
    if (
        receipt.get("private_api_allowed") is not False
        or receipt.get("orders_allowed") is not False
    ):
        raise ValueError("authorization must explicitly exclude private APIs and orders")
    return receipt_path, _sha256(receipt_path)


def _hidden_startupinfo() -> subprocess.STARTUPINFO:
    startup = subprocess.STARTUPINFO()
    startup.dwFlags |= _WINDOWS_STARTF_USESHOWWINDOW
    startup.wShowWindow = _WINDOWS_SW_HIDE
    return startup


def _spawn_wrapper(run_dir: Path, *, startup_nonce: str) -> subprocess.Popen[bytes]:
    if os.name != "nt":
        raise OSError("owner pilot wrapper launch is qualified for Windows only")
    stdout = (run_dir / "wrapper-stdout.log").open("ab", buffering=0)
    stderr = (run_dir / "wrapper-stderr.log").open("ab", buffering=0)
    try:
        return subprocess.Popen(
            [
                _runtime_python_executable(),
                "-u",
                "-m",
                "ov1.market.process_lifetime",
                "--worker",
                "--run-dir",
                str(run_dir),
            ],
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


def _pilot_child_argv(
    *,
    run_dir: Path,
    duration_seconds: int,
    output_root: Path,
    config_path: Path,
    session_id: str,
) -> list[str]:
    return [
        _runtime_python_executable(),
        "-u",
        "-m",
        "ov1",
        "data",
        "pilot",
        "--duration-seconds",
        str(duration_seconds),
        "--output-dir",
        str(output_root.resolve()),
        "--config",
        str(config_path.resolve()),
        "--session-id",
        session_id,
        "--owner-run-dir",
        str(run_dir.resolve()),
    ]


def launch_owner_pilot(
    *,
    authorization_path: Path,
    duration_seconds: int,
    output_root: Path,
    config_path: Path,
    run_root: Path,
) -> dict[str, Any]:
    if os.name != "nt":
        raise OSError("owner pilot wrapper launch is qualified for Windows only")
    if not output_root.is_absolute():
        raise ValueError("capture output root must be absolute")
    if not run_root.is_absolute():
        raise ValueError("owner run root must be absolute")
    if output_root.drive.upper() == "F:" and output_root.resolve().drive.upper() != "F:":
        raise ValueError("capture output root must resolve on F:")
    if run_root.drive.upper() == "F:" and run_root.resolve().drive.upper() != "F:":
        raise ValueError("owner run root must resolve on F:")
    if isinstance(duration_seconds, bool) or not isinstance(duration_seconds, int):
        raise ValueError("duration must be an integer")
    config, config_sha256 = load_pilot_config(config_path)
    if not 60 <= duration_seconds <= config.max_duration_seconds:
        raise ValueError("duration is outside the validated pilot configuration bound")
    auth_path, authorization_sha256 = _validate_authorization(
        authorization_path, duration_seconds=duration_seconds, config_sha256=config_sha256
    )
    root = _repo_root()
    commit = _commit_id()
    run_id = f"{datetime.now(UTC).strftime('%Y%m%dT%H%M%SZ')}-{uuid.uuid4().hex[:10]}"
    session_id = _session_id()
    resolved_run_root = run_root.resolve()
    run_dir = resolved_run_root / run_id
    capture_dir = output_root.resolve()
    if run_dir.exists():
        raise FileExistsError("owner run directory already exists")
    if (capture_dir / session_id).exists():
        raise FileExistsError("intended capture session directory already exists")
    authorization_claim_path = _claim_authorization(
        authorization_sha256, run_id=run_id, session_id=session_id
    )
    startup_nonce = uuid.uuid4().hex
    run_dir.mkdir(parents=True)
    child_argv = _pilot_child_argv(
        run_dir=run_dir,
        duration_seconds=duration_seconds,
        output_root=capture_dir,
        config_path=config_path,
        session_id=session_id,
    )
    receipt = {
        "schema_version": "ov1.owner_pilot_launch.v1",
        "run_id": run_id,
        "mode": "PUBLIC_PILOT",
        "state": "PREPARED",
        "session_id": session_id,
        "repository_root": str(root),
        "source_commit": commit,
        "config_path": str(config_path.resolve()),
        "config_sha256": config_sha256,
        "authorization_path": str(auth_path),
        "authorization_sha256": authorization_sha256,
        "authorization_claim_path": str(authorization_claim_path),
        "child_argv": child_argv,
        "startup_nonce_sha256": _startup_nonce_sha256(startup_nonce),
        "capture_output_root": str(capture_dir),
        "stdout_path": str(run_dir / "pilot-stdout.log"),
        "stderr_path": str(run_dir / "pilot-stderr.log"),
        "launch_receipt_path": str(run_dir / "launch.json"),
        "terminal_receipt_path": str(run_dir / "terminal.json"),
        "heartbeat_path": str(run_dir / "heartbeat.json"),
        "requested_duration_seconds": duration_seconds,
        "created_at_utc": _utc_now(),
        "launcher_identity": _process_identity(os.getpid()),
        "wrapper_identity": None,
        "child_identity": None,
        "private_api_allowed": False,
        "authenticated": False,
        "orders_enabled": False,
        "paper_execution_enabled": False,
        "live_trading_enabled": False,
    }
    _atomic_json(run_dir / "launch.json", receipt)
    if _read_json(run_dir / "launch.json") != receipt:
        raise OSError("durable launch receipt read-back mismatch; child was not started")
    _spawn_wrapper(run_dir, startup_nonce=startup_nonce)
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        if (run_dir / "child.json").is_file():
            return {"run_id": run_id, "run_dir": str(run_dir), "state": "RUNNING"}
        worker = (
            _read_json(run_dir / "wrapper.json") if (run_dir / "wrapper.json").is_file() else None
        )
        if worker is not None and not _identity_matches(worker.get("identity")):
            break
        time.sleep(0.05)
    return {"run_id": run_id, "run_dir": str(run_dir), **inspect_owner_run(run_dir)}


def validate_owner_pilot_child(
    run_dir: Path,
    *,
    duration_seconds: int,
    output_root: Path,
    config_path: Path,
    session_id: str | None,
) -> None:
    """Require a live, matching one-use owner launch before CLI pilot capture."""
    if os.name != "nt":
        raise OSError("owner pilot child validation is qualified for Windows only")
    run_dir = run_dir.resolve(strict=True)
    launch = _read_json(run_dir / "launch.json")
    acknowledgement = _write_child_startup_ack(run_dir, launch=launch, session_id=session_id)
    acknowledgement_path = run_dir / "child-startup.json"
    acknowledgement_sha256 = _sha256(acknowledgement_path)
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        launch = _read_json(run_dir / "launch.json")
        child = _read_json(run_dir / "child.json") if (run_dir / "child.json").is_file() else None
        child_identity = (
            child.get("identity")
            if child is not None and isinstance(child.get("identity"), dict)
            else None
        )
        current_identity = process_creation_identity(os.getpid())
        if (
            child is not None
            and child_identity is not None
            and current_identity is not None
            and child.get("run_id") == launch.get("run_id")
            and child_identity == {"pid": os.getpid(), "creation_filetime": current_identity}
            and launch.get("child_identity") == child_identity
            and launch.get("spawn_identity") == child_identity
            and child.get("startup_nonce_sha256") == acknowledgement["startup_nonce_sha256"]
            and launch.get("startup_nonce_sha256") == acknowledgement["startup_nonce_sha256"]
            and child.get("startup_ack_sha256") == acknowledgement_sha256
            and launch.get("startup_ack_sha256") == acknowledgement_sha256
            and _startup_ack_matches(
                acknowledgement,
                launch,
                spawn_identity=child_identity,
            )
        ):
            break
        time.sleep(0.05)
    else:
        raise ValueError("current process is not the child recorded by the owner wrapper")
    if (
        launch.get("mode") != "PUBLIC_PILOT"
        or launch.get("requested_duration_seconds") != duration_seconds
        or launch.get("session_id") != session_id
        or Path(launch.get("capture_output_root", "")).resolve() != output_root.resolve()
        or Path(launch.get("config_path", "")).resolve() != config_path.resolve()
    ):
        raise ValueError("owner launch receipt does not match this pilot invocation")
    _, config_sha256 = load_pilot_config(config_path)
    auth_path, auth_sha256 = _validate_authorization(
        Path(launch["authorization_path"]),
        duration_seconds=duration_seconds,
        config_sha256=config_sha256,
    )
    if (
        auth_path != Path(launch["authorization_path"])
        or auth_sha256 != launch.get("authorization_sha256")
        or config_sha256 != launch.get("config_sha256")
    ):
        raise ValueError("owner authorization or pilot configuration changed after launch")
    claim_path = _authorization_claim_path(auth_sha256)
    if Path(launch.get("authorization_claim_path", "")).resolve() != claim_path.resolve():
        raise ValueError("owner launch receipt does not reference the canonical one-use claim")
    claim = _read_json(claim_path)
    if (
        claim.get("authorization_sha256") != auth_sha256
        or claim.get("run_id") != launch.get("run_id")
        or claim.get("session_id") != session_id
    ):
        raise ValueError("owner one-use authorization claim does not match this run")
    wrapper = _read_json(run_dir / "wrapper.json")
    if wrapper.get("identity") != launch.get("wrapper_identity") or not _identity_matches(
        wrapper.get("identity")
    ):
        raise ValueError("owner wrapper identity is absent or no longer active")


def _filetime_console_signal(pid: int) -> None:
    kernel32 = _windows_kernel32()
    kernel32.FreeConsole.restype = wintypes.BOOL
    kernel32.AttachConsole.argtypes = [wintypes.DWORD]
    kernel32.AttachConsole.restype = wintypes.BOOL
    kernel32.SetConsoleCtrlHandler.argtypes = [ctypes.c_void_p, wintypes.BOOL]
    kernel32.SetConsoleCtrlHandler.restype = wintypes.BOOL
    kernel32.GenerateConsoleCtrlEvent.argtypes = [wintypes.DWORD, wintypes.DWORD]
    kernel32.GenerateConsoleCtrlEvent.restype = wintypes.BOOL
    kernel32.FreeConsole()
    if not kernel32.AttachConsole(pid):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        if not kernel32.SetConsoleCtrlHandler(None, True):
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            if not kernel32.GenerateConsoleCtrlEvent(_WINDOWS_CTRL_BREAK_EVENT, pid):
                raise ctypes.WinError(ctypes.get_last_error())
        finally:
            kernel32.SetConsoleCtrlHandler(None, False)
    finally:
        kernel32.FreeConsole()


def request_graceful_stop(run_dir: Path) -> dict[str, Any]:
    run_dir = run_dir.resolve(strict=True)
    launch = _read_json(run_dir / "launch.json")
    child = _read_json(run_dir / "child.json") if (run_dir / "child.json").exists() else None
    if child is None or not _identity_matches(child.get("identity")):
        return {"state": "EXIT_UNOBSERVED", "stop_sent": False, "terminal_receipt_present": False}
    stop = {
        "request": "GRACEFUL_CTRL_BREAK",
        "requested_at_utc": _utc_now(),
        "run_id": launch["run_id"],
        "child_identity": child["identity"],
    }
    _atomic_json(run_dir / "stop-request.json", stop)
    _filetime_console_signal(child["identity"]["pid"])
    return {"state": "STOP_REQUESTED", "stop_sent": True, "run_id": launch["run_id"]}


def inspect_owner_run(run_dir: Path) -> dict[str, Any]:
    run_dir = run_dir.resolve(strict=True)
    launch_path = run_dir / "launch.json"
    if not launch_path.is_file():
        return {"state": "TERMINAL_RECEIPT_MISSING", "error": "launch receipt is absent"}
    launch = _read_json(launch_path)
    terminal_path = run_dir / "terminal.json"
    terminal_tmp = tuple(run_dir.glob("terminal.json.*.tmp"))
    if terminal_path.exists():
        try:
            terminal = _read_json(terminal_path)
            if terminal.get("run_id") != launch.get("run_id"):
                raise ValueError("terminal receipt run identity mismatch")
            if terminal.get("child_identity") != launch.get("child_identity"):
                raise ValueError("terminal receipt process identity mismatch")
            finalization_state = terminal.get("finalization_state", "UNKNOWN")
            return {
                "state": (
                    "FINALIZATION_FAILED"
                    if finalization_state in {"FINALIZATION_FAILED", "UNSEALABLE"}
                    else "TERMINAL_RECEIPT_PRESENT"
                ),
                "process_state": "EXITED_OBSERVED",
                "terminal_receipt_present": True,
                "capture_state": terminal.get("capture_state", "CAPTURE_COMPLETION_UNPROVEN"),
                "finalization_state": terminal.get("finalization_state", "UNKNOWN"),
                "exit_code": terminal.get("exit_code"),
                "terminal": terminal,
            }
        except (OSError, ValueError, json.JSONDecodeError) as exc:
            try:
                heartbeat = _read_json(run_dir / "heartbeat.json")
            except (OSError, ValueError, json.JSONDecodeError):
                heartbeat = None
            return {
                "state": "TERMINAL_RECEIPT_MISSING",
                "error": str(exc),
                "terminal_receipt_present": True,
                "last_heartbeat": heartbeat,
            }
    if terminal_tmp:
        return {
            "state": "TERMINAL_RECEIPT_MISSING",
            "incomplete_terminal_files": [p.name for p in terminal_tmp],
        }
    wrapper = _read_json(run_dir / "wrapper.json") if (run_dir / "wrapper.json").is_file() else None
    child = _read_json(run_dir / "child.json") if (run_dir / "child.json").is_file() else None
    heartbeat = (
        _read_json(run_dir / "heartbeat.json") if (run_dir / "heartbeat.json").is_file() else None
    )
    wrapper_alive = bool(wrapper and _identity_matches(wrapper.get("identity")))
    child_alive = bool(child and _identity_matches(child.get("identity")))
    if wrapper_alive and child_alive:
        state = "STOP_REQUESTED" if (run_dir / "stop-request.json").is_file() else "RUNNING"
    elif child_alive:
        state = "WRAPPER_MISSING_CHILD_RUNNING"
    elif child is not None or wrapper is not None:
        state = "EXIT_UNOBSERVED"
    else:
        state = "TERMINAL_RECEIPT_MISSING"
    return {
        "state": state,
        "process_state": "RUNNING" if child_alive else "EXIT_UNOBSERVED",
        "wrapper_alive": wrapper_alive,
        "child_alive": child_alive,
        "terminal_receipt_present": False,
        "terminal_receipt_missing": True,
        "stop_requested": (run_dir / "stop-request.json").is_file(),
        "last_heartbeat": heartbeat,
        "child_identity": child.get("identity") if child else None,
        "wrapper_identity": wrapper.get("identity") if wrapper else None,
        "run_id": launch.get("run_id"),
    }


def _pilot_finalization(launch: dict[str, Any], run_dir: Path) -> dict[str, Any]:
    session_dir = Path(launch["capture_output_root"]) / launch["session_id"]
    report_path = session_dir / "pilot-finalization.json"
    if not report_path.is_file():
        return {"state": "UNKNOWN", "path": str(report_path), "sha256": None}
    try:
        from ov1.market.data import CaptureManifest
        from ov1.market.deribit.ov1_001_pilot import PilotFinalizationReport

        report_bytes = report_path.read_bytes()
        raw_report = _read_json(report_path)
        reported_state = raw_report.get("finalization_state", "INVALID")
        try:
            report = PilotFinalizationReport.model_validate_json(report_bytes)
        except ValueError as exc:
            return {
                "state": reported_state if isinstance(reported_state, str) else "INVALID",
                "integrity": "FAIL",
                "path": str(report_path),
                "sha256": _sha256(report_path),
                "error": str(exc),
            }
        launch_bindings = (
            (report.capture_session_id, launch.get("session_id"), "session"),
            (report.running_commit, launch.get("source_commit"), "source commit"),
            (report.config_file_sha256, launch.get("config_sha256"), "configuration hash"),
            (
                report.target_duration_seconds,
                launch.get("requested_duration_seconds"),
                "requested duration",
            ),
        )
        for observed, expected, label in launch_bindings:
            if observed != expected:
                raise ValueError(f"finalization report does not bind to launched {label}")
        if report.finalization_state in {"FINALIZATION_FAILED", "UNSEALABLE"}:
            return {
                "state": report.finalization_state,
                "integrity": "PASS",
                "path": str(report_path),
                "sha256": _sha256(report_path),
                "capture_manifest_sha256": report.capture_manifest_sha256,
                "data_admission_within_bound": report.data_admission_within_bound,
            }
        raw_manifest_path = session_dir / "capture-manifest.json"
        manifest = CaptureManifest.model_validate_json(raw_manifest_path.read_bytes())
        if report.capture_manifest_sha256 != manifest.manifest_sha256:
            raise ValueError("finalization report does not bind to the raw capture manifest")
        raw_finalization = manifest.finalization_metadata
        if (
            manifest.capture_session_id != report.capture_session_id
            or manifest.capture_config_hash != report.capture_config_hash
            or manifest.capture_software_commit != report.running_commit
            or raw_finalization is None
            or raw_finalization.target_duration_seconds != report.target_duration_seconds
            or raw_finalization.actual_duration_seconds != report.actual_duration_seconds
        ):
            raise ValueError(
                "finalization report disagrees with manifest capture identity or timing"
            )
        if report.schema_version == "ov1.ov1_001_finalization.v2" and (
            manifest.started_at_utc != report.capture_started_at_utc
            or manifest.ended_at_utc != report.process_capture_stop_at_utc
            or raw_finalization.data_admission_end_at_utc != report.data_admission_end_at_utc
            or raw_finalization.data_admission_end_elapsed_seconds
            != report.data_admission_end_elapsed_seconds
            or raw_finalization.data_admission_closed_at_utc != report.data_admission_closed_at_utc
            or raw_finalization.data_admission_closed_elapsed_seconds
            != report.data_admission_closed_elapsed_seconds
            or raw_finalization.process_capture_stop_at_utc != report.process_capture_stop_at_utc
            or raw_finalization.process_capture_stop_elapsed_seconds
            != report.process_capture_stop_elapsed_seconds
            or raw_finalization.data_admission_close_reason != report.data_admission_close_reason
            or raw_finalization.late_market_data_rejections != report.late_market_data_rejections
        ):
            raise ValueError("finalization report disagrees with measured manifest phase timing")
        if (
            not (session_dir / "normalized.jsonl").is_file()
            or not (session_dir / "session-manifest.json").is_file()
        ):
            raise ValueError("finalization report lacks normalized session artifacts")
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        return {"state": "INVALID", "path": str(report_path), "error": str(exc), "sha256": None}
    return {
        "state": report.finalization_state,
        "integrity": "PASS",
        "completion_state": report.completion_state,
        "data_admission_within_bound": report.data_admission_within_bound,
        "path": str(report_path),
        "sha256": _sha256(report_path),
        "capture_manifest_sha256": report.capture_manifest_sha256,
    }


def supervise_run(run_dir: Path, *, allow_synthetic: bool = False) -> int:
    run_dir = run_dir.resolve(strict=True)
    launch_path = run_dir / "launch.json"
    launch = _read_json(launch_path)
    wrapper_identity = _process_identity(os.getpid())
    wrapper_receipt = {
        "run_id": launch["run_id"],
        "identity": wrapper_identity,
        "executable": sys.executable,
        "started_at_utc": _utc_now(),
    }
    _atomic_json(run_dir / "wrapper.json", wrapper_receipt)
    launch["wrapper_identity"] = wrapper_identity
    _atomic_json(launch_path, launch)
    if launch.get("mode") != "PUBLIC_PILOT" and not allow_synthetic:
        raise ValueError("synthetic child execution is available only to local tests")
    startup_nonce = os.environ.get(_STARTUP_NONCE_ENV)
    startup_nonce_hash = launch.get("startup_nonce_sha256")
    startup_required = isinstance(startup_nonce_hash, str)
    if launch.get("mode") == "PUBLIC_PILOT" and not startup_required:
        raise ValueError("public owner launch lacks its durable child startup nonce")
    if startup_required and (
        not isinstance(startup_nonce, str)
        or _startup_nonce_sha256(startup_nonce) != startup_nonce_hash
    ):
        raise ValueError("owner worker startup nonce does not match its launch receipt")
    if launch.get("mode") == "PUBLIC_PILOT":
        config, config_hash = load_pilot_config(Path(launch["config_path"]))
        auth_path, auth_hash = _validate_authorization(
            Path(launch["authorization_path"]),
            duration_seconds=launch["requested_duration_seconds"],
            config_sha256=config_hash,
        )
        if config_hash != launch["config_sha256"] or auth_hash != launch["authorization_sha256"]:
            raise ValueError("launch config or authorization changed after preparation")
        if auth_path != Path(launch["authorization_path"]):
            raise ValueError("authorization identity changed")
        expected_child_argv = _pilot_child_argv(
            run_dir=run_dir,
            duration_seconds=launch["requested_duration_seconds"],
            output_root=Path(launch["capture_output_root"]),
            config_path=Path(launch["config_path"]),
            session_id=launch["session_id"],
        )
        if launch.get("child_argv") != expected_child_argv:
            raise ValueError("owner worker child command does not match the fixed public pilot")
        expected_claim_path = _authorization_claim_path(auth_hash)
        if Path(launch.get("authorization_claim_path", "")).resolve() != (
            expected_claim_path.resolve()
        ):
            raise ValueError("owner worker launch lacks the canonical one-use authorization claim")
        try:
            claim = _read_json(expected_claim_path)
        except OSError as exc:
            raise ValueError("owner worker authorization claim is absent") from exc
        if (
            claim.get("authorization_sha256") != auth_hash
            or claim.get("run_id") != launch.get("run_id")
            or claim.get("session_id") != launch.get("session_id")
        ):
            raise ValueError("owner worker authorization claim does not match this launch")
    started_monotonic = time.monotonic_ns()
    stdout_path = run_dir / "pilot-stdout.log"
    stderr_path = run_dir / "pilot-stderr.log"
    try:
        startup_ack_path = run_dir / "child-startup.json"
        if startup_required and startup_ack_path.exists():
            raise ValueError("owner child startup acknowledgement already exists")
        creationflags = _WINDOWS_CREATE_NEW_CONSOLE
        creationflags |= _WINDOWS_CREATE_NEW_PROCESS_GROUP
        with (
            stdout_path.open("ab", buffering=0) as stdout_stream,
            stderr_path.open("ab", buffering=0) as stderr_stream,
        ):
            process = subprocess.Popen(
                launch["child_argv"],
                cwd=launch.get("repository_root", str(_repo_root())),
                stdin=subprocess.DEVNULL,
                stdout=stdout_stream,
                stderr=stderr_stream,
                close_fds=True,
                env=_runtime_environment(startup_nonce=startup_nonce if startup_required else None),
                creationflags=creationflags,
                startupinfo=_hidden_startupinfo(),
            )
        child_identity = _process_identity(process.pid)
        startup_ack: dict[str, Any] | None = None
        startup_ack_sha256: str | None = None
        if startup_required:
            launch["spawn_identity"] = child_identity
            _atomic_json(launch_path, launch)
            startup_deadline = time.monotonic() + _STARTUP_ACK_TIMEOUT_SECONDS
            while time.monotonic() < startup_deadline:
                if startup_ack_path.is_file():
                    try:
                        candidate = _read_json(startup_ack_path)
                    except (OSError, ValueError, json.JSONDecodeError):
                        candidate = None
                    if candidate is not None:
                        if not _startup_ack_matches(
                            candidate, launch, spawn_identity=child_identity
                        ):
                            raise ValueError(
                                "owner child startup acknowledgement did not match "
                                "the spawned process"
                            )
                        startup_ack = candidate
                        startup_ack_sha256 = _sha256(startup_ack_path)
                        break
                if process.poll() is not None:
                    raise ValueError("owner child exited before its startup acknowledgement")
                time.sleep(0.05)
            if startup_ack is None or startup_ack_sha256 is None:
                raise ValueError("owner child startup acknowledgement was not observed")
            launch["startup_ack_sha256"] = startup_ack_sha256
            launch["child_identity"] = child_identity
            _atomic_json(launch_path, launch)
        child_receipt = {
            "run_id": launch["run_id"],
            "identity": child_identity,
            "started_at_utc": _utc_now(),
        }
        if startup_required:
            child_receipt.update(
                {
                    "startup_nonce_sha256": startup_nonce_hash,
                    "startup_ack_sha256": startup_ack_sha256,
                }
            )
        else:
            launch["child_identity"] = child_identity
            _atomic_json(launch_path, launch)
        _atomic_json(run_dir / "child.json", child_receipt)
    except BaseException:
        try:
            if "process" in locals() and process.poll() is None:
                process.kill()
                process.wait(timeout=5)
        except Exception:
            pass
        raise
    last_heartbeat = 0.0
    stop_requested = False
    try:
        while True:
            return_code = process.poll()
            now = time.monotonic()
            if now - last_heartbeat >= float(launch.get("heartbeat_seconds", _HEARTBEAT_SECONDS)):
                stop_requested = (run_dir / "stop-request.json").is_file()
                _atomic_json(
                    run_dir / "heartbeat.json",
                    {
                        "run_id": launch["run_id"],
                        "wrapper_identity": wrapper_identity,
                        "child_identity": child_identity,
                        "wrapper_state": "RUNNING",
                        "child_state": "EXITED" if return_code is not None else "RUNNING",
                        "observed_at_utc": _utc_now(),
                        "monotonic_elapsed_ns": time.monotonic_ns() - started_monotonic,
                        "stop_requested": stop_requested,
                    },
                )
                _sync_file(stdout_path)
                _sync_file(stderr_path)
                last_heartbeat = now
            if return_code is not None:
                break
            time.sleep(0.2)
        _sync_file(stdout_path)
        _sync_file(stderr_path)
        stop_requested = (run_dir / "stop-request.json").is_file()
        finalization = (
            _pilot_finalization(launch, run_dir)
            if launch.get("session_id") is not None
            else {"state": "NOT_APPLICABLE"}
        )
        capture_complete = bool(
            return_code == 0
            and finalization.get("state") == "REPLAY_VALIDATED"
            and finalization.get("completion_state") == "DURATION_COMPLETE"
            and finalization.get("data_admission_within_bound") is True
            and finalization.get("capture_manifest_sha256")
        )
        terminal = {
            "run_id": launch["run_id"],
            "child_identity": child_identity,
            "wrapper_identity": wrapper_identity,
            "exit_code": return_code,
            "observed_at_utc": _utc_now(),
            "elapsed_monotonic_ns": time.monotonic_ns() - started_monotonic,
            "classification": (
                "OWNER_STOP_EXIT_OBSERVED" if stop_requested else "CHILD_EXIT_OBSERVED"
            ),
            "stop_request": _read_json(run_dir / "stop-request.json") if stop_requested else None,
            "finalization_state": finalization.get("state", "UNKNOWN"),
            "finalization": finalization,
            "capture_state": "CAPTURE_COMPLETE"
            if capture_complete
            else "CAPTURE_COMPLETION_UNPROVEN",
            "stdout_path": str(stdout_path),
            "stderr_path": str(stderr_path),
            "stdout_sha256": _sha256(stdout_path) if stdout_path.exists() else None,
            "stderr_sha256": _sha256(stderr_path) if stderr_path.exists() else None,
        }
        try:
            _atomic_json(run_dir / "terminal.json", terminal)
        except OSError as exc:
            _atomic_json(
                run_dir / "heartbeat.json",
                {
                    "run_id": launch["run_id"],
                    "wrapper_identity": wrapper_identity,
                    "child_identity": child_identity,
                    "wrapper_state": "TERMINAL_RECEIPT_WRITE_FAILED",
                    "child_state": "EXITED",
                    "observed_at_utc": _utc_now(),
                    "monotonic_elapsed_ns": time.monotonic_ns() - started_monotonic,
                    "stop_requested": stop_requested,
                    "terminal_receipt_error": f"{type(exc).__name__}: {str(exc)[:512]}",
                },
            )
            return 5
        return 0 if capture_complete else 1
    except BaseException as exc:
        with contextlib.suppress(OSError):
            _atomic_json(
                run_dir / "heartbeat.json",
                {
                    "run_id": launch["run_id"],
                    "wrapper_identity": wrapper_identity,
                    "child_identity": child_identity,
                    "wrapper_state": "SUPERVISOR_ERROR",
                    "child_state": "EXITED" if process.poll() is not None else "RUNNING_UNKNOWN",
                    "observed_at_utc": _utc_now(),
                    "monotonic_elapsed_ns": time.monotonic_ns() - started_monotonic,
                    "error_type": type(exc).__name__,
                    "error": str(exc)[:512],
                },
            )
        return 5


def inspect_and_print(run_dir: Path) -> int:
    try:
        result = inspect_owner_run(run_dir)
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        result = {"state": "TERMINAL_RECEIPT_MISSING", "error": str(exc)}
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0


def stop_and_print(run_dir: Path) -> int:
    try:
        result = request_graceful_stop(run_dir)
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        result = {"state": "STOP_FAILED", "error": str(exc)}
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0 if result.get("stop_sent") else 3


def _main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--worker", action="store_true")
    parser.add_argument("--run-dir", type=Path)
    args = parser.parse_args()
    if not args.worker or args.run_dir is None:
        return 2
    try:
        return supervise_run(args.run_dir)
    except BaseException as exc:
        run_dir = args.run_dir
        with contextlib.suppress(OSError, ValueError, json.JSONDecodeError):
            launch = _read_json(run_dir / "launch.json")
            if not (run_dir / "child.json").exists():
                wrapper = (
                    _read_json(run_dir / "wrapper.json")
                    if (run_dir / "wrapper.json").exists()
                    else {}
                )
                _atomic_json(
                    run_dir / "terminal.json",
                    {
                        "run_id": launch.get("run_id"),
                        "child_identity": launch.get("child_identity"),
                        "wrapper_identity": wrapper.get("identity"),
                        "exit_code": 5,
                        "observed_at_utc": _utc_now(),
                        "classification": "WRAPPER_FAILED_BEFORE_CHILD",
                        "error_type": type(exc).__name__,
                        "error": str(exc)[:512],
                        "finalization_state": "UNKNOWN",
                        "capture_state": "CAPTURE_COMPLETION_UNPROVEN",
                    },
                )
        with contextlib.suppress(OSError):
            _atomic_json(
                run_dir / "heartbeat.json",
                {
                    "wrapper_state": "START_FAILED",
                    "observed_at_utc": _utc_now(),
                    "error_type": type(exc).__name__,
                    "error": str(exc)[:512],
                },
            )
        return 5


if __name__ == "__main__":
    raise SystemExit(_main())
