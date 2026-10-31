"""Synthetic, local-only child used to qualify Package 006 startup progress."""

from __future__ import annotations

import argparse
import ctypes
import json
import os
import socket
import sys
import time
import urllib.request
from pathlib import Path
from typing import Any, cast

PACKAGE_ID = "OV1-001-R4B1C2-STARTUP-QUALIFICATION-SYNTHETIC"
PACKAGE_SHA256 = "0" * 64


def _deny_network(*_args: Any, **_kwargs: Any) -> Any:
    raise RuntimeError("network is disabled in the startup qualification child")


def _creation_filetime(pid: int) -> int:
    class FileTime(ctypes.Structure):
        _fields_ = [("low", ctypes.c_uint32), ("high", ctypes.c_uint32)]

    handle = ctypes.windll.kernel32.OpenProcess(0x1000, False, pid)
    if not handle:
        raise OSError("OpenProcess failed for synthetic child identity")
    try:
        creation, exit_time, kernel, user = FileTime(), FileTime(), FileTime(), FileTime()
        ok = ctypes.windll.kernel32.GetProcessTimes(
            handle,
            ctypes.byref(creation),
            ctypes.byref(exit_time),
            ctypes.byref(kernel),
            ctypes.byref(user),
        )
        if not ok:
            raise OSError("GetProcessTimes failed for synthetic child identity")
        return cast(int, (creation.high << 32) | creation.low)
    finally:
        ctypes.windll.kernel32.CloseHandle(handle)


def _atomic_json(path: Path, value: dict[str, Any]) -> None:
    temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    payload = (json.dumps(value, sort_keys=True, separators=(",", ":")) + "\n").encode()
    with temporary.open("xb") as stream:
        stream.write(payload)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temporary, path)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--attempt-id", required=True)
    parser.add_argument("--delay-seconds", type=float, default=6.5)
    parser.add_argument(
        "--scenario",
        choices=("delayed", "immediate", "exit-zero", "exit-nonzero"),
        default="delayed",
    )
    args = parser.parse_args()
    if os.name != "nt":
        raise RuntimeError("the native owner wrapper qualification is Windows-only")
    setattr(socket, "socket", _deny_network)  # noqa: B010 - synthetic network boundary
    setattr(socket, "create_connection", _deny_network)  # noqa: B010 - synthetic network boundary
    setattr(urllib.request, "urlopen", _deny_network)  # noqa: B010 - synthetic network boundary
    output = args.output.resolve(strict=True)
    qualification_path = str(output).upper()
    if not any(
        marker in qualification_path
        for marker in (
            "R4B1C2_PACKAGE006_JOB_NOTIFICATION_QUALIFICATION",
            "R4B1C2_PACKAGE009_STARTUP_QUALIFICATION",
            "R4B1C2_PACKAGE011_STARTUP_QUALIFICATION",
            "R4B1C2_PACKAGE012_STARTUP_QUALIFICATION",
            "R4B1C2_PACKAGE013_STARTUP_QUALIFICATION",
        )
    ):
        raise RuntimeError("synthetic child output escaped its qualification directory")
    started = time.monotonic()
    pid = os.getpid()
    creation_filetime = _creation_filetime(pid)
    _atomic_json(
        output / "synthetic-child-started.json",
        {
            "pid": pid,
            "parent_pid": os.getppid(),
            "creation_filetime": creation_filetime,
            "executable": str(Path(sys.executable).resolve()),
            "network_disabled": True,
        },
    )
    if args.scenario in {"exit-zero", "exit-nonzero"}:
        time.sleep(args.delay_seconds)
        return 0 if args.scenario == "exit-zero" else 23
    if args.scenario == "delayed":
        time.sleep(args.delay_seconds)
    progress = {
        "package_id": PACKAGE_ID,
        "package_sha256": PACKAGE_SHA256,
        "attempt_id": args.attempt_id,
        "child_pid": pid,
        "child_creation_filetime": creation_filetime,
        "progress_sequence": 1,
        "phase": "SYNTHETIC_ACTIVE",
        "raw_cursor": 1,
        "normalized_cursor": 1,
        "traversal": None,
        "logical_io_read_bytes": 0,
        "logical_io_write_bytes": 0,
        "elapsed_seconds": time.monotonic() - started,
        "terminal_state": "RUNNING",
    }
    _atomic_json(output / "resource-gap-progress.json", progress)
    active_marker = output / "wrapper-observed-active.json"
    deadline = time.monotonic() + 15.0
    while not active_marker.is_file() and time.monotonic() < deadline:
        time.sleep(0.025)
    if not active_marker.is_file():
        raise TimeoutError("wrapper did not acknowledge synthetic progress")
    progress["progress_sequence"] = 2
    progress["phase"] = "SYNTHETIC_COMPLETE"
    progress["terminal_state"] = "COMPLETE"
    progress["elapsed_seconds"] = time.monotonic() - started
    _atomic_json(output / "resource-gap-progress.json", progress)
    _atomic_json(
        output / "synthetic-child-terminal.json",
        {
            "package_id": PACKAGE_ID,
            "package_sha256": PACKAGE_SHA256,
            "attempt_id": args.attempt_id,
            "child_pid": pid,
            "child_creation_filetime": creation_filetime,
            "exit_code": 0,
            "result": "SYNTHETIC_COMPLETE",
            "network": False,
            "preserved_source_read": False,
            "fresh_production_spool_created": False,
        },
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
