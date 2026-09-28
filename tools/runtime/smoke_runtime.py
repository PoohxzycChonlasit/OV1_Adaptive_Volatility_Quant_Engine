from __future__ import annotations

import argparse
import json
import os
import signal
import socket
import subprocess
import sys
import threading
import time
import uuid
from datetime import UTC, datetime
from decimal import Decimal
from http.client import HTTPException
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from ov1.config.settings import Settings
from ov1.market.data import NormalizedIndexPrice
from ov1.market.normalize import VerifiedReplaySession
from ov1.runtime.control_api import RuntimeControlServer
from ov1.runtime.store import RuntimeStore
from ov1.runtime.supervisor import (
    OwnerRuntimeState,
    RuntimeSupervisor,
)

ROOT = Path(__file__).resolve().parents[2]
R2_SESSION = ROOT / "evidence" / "OV1-000D" / "public_pilot_r2" / "20260927T183157Z-17c143071b"


def _utc_text() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _age_seconds(value: object) -> float | None:
    if not isinstance(value, str):
        return None
    try:
        observed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if observed.tzinfo is None:
        return None
    return max(0.0, (datetime.now(UTC) - observed.astimezone(UTC)).total_seconds())


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _api_request(
    port: int, path: str, method: str = "GET", timeout: float = 2.0
) -> tuple[int, Any, str | None]:
    headers: dict[str, str] = {}
    if method == "POST":
        headers["Origin"] = f"http://127.0.0.1:{port}"
    request = Request(
        f"http://127.0.0.1:{port}{path}",
        method=method,
        headers=headers,
    )
    try:
        with urlopen(request, timeout=timeout) as response:
            body = response.read().decode("utf-8")
            content_type = response.headers.get("Content-Type")
            return (
                response.status,
                json.loads(body) if "application/json" in (content_type or "") else body,
                content_type,
            )
    except HTTPError as exc:
        body = exc.read().decode("utf-8")
        try:
            payload: Any = json.loads(body)
        except json.JSONDecodeError:
            payload = body
        return exc.code, payload, exc.headers.get("Content-Type")
    except (URLError, HTTPException, TimeoutError, OSError) as exc:
        raise RuntimeError(f"local API request failed: {type(exc).__name__}") from exc


def _wait_for(
    predicate: Any,
    *,
    timeout_seconds: float,
    process: subprocess.Popen[bytes] | None = None,
) -> Any:
    deadline = time.monotonic() + timeout_seconds
    last: Any = None
    while time.monotonic() < deadline:
        if process is not None and process.poll() is not None:
            raise RuntimeError(f"runtime process exited with code {process.returncode}")
        try:
            last = predicate()
        except (RuntimeError, OSError, HTTPException):
            last = None
        if last:
            return last
        time.sleep(0.25)
    raise TimeoutError(f"smoke condition timed out; last observed value: {last!r}")


def _child_environment(database: Path) -> dict[str, str]:
    environment: dict[str, str] = {}
    for name in ("PATH", "SystemRoot", "WINDIR", "TEMP", "TMP", "PATHEXT", "COMSPEC"):
        value = os.environ.get(name)
        if value is not None:
            environment[name] = value
    environment.update(
        {
            "DERIBIT_ENV": "test",
            "OV1_ENV": "research",
            "OV1_LIVE_TRADING_ENABLED": "false",
            "OV1_OWNER_LIVE_AUTHORIZED": "false",
            "OV1_RUNTIME_DB": str(database),
        }
    )
    return environment


def _start_process(database: Path, log_path: Path) -> tuple[subprocess.Popen[bytes], int, Any]:
    port = _free_port()
    environment = _child_environment(database)
    environment["OV1_RUNTIME_PORT"] = str(port)
    log_stream = log_path.open("ab")
    creationflags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    command = (
        ["cmd.exe", "/c", str(ROOT / "run.bat")]
        if os.name == "nt"
        else [sys.executable, "-m", "ov1.runtime"]
    )
    process = subprocess.Popen(
        command,
        cwd=ROOT,
        env=environment,
        stdin=subprocess.DEVNULL,
        stdout=log_stream,
        stderr=subprocess.STDOUT,
        creationflags=creationflags,
    )
    return process, port, log_stream


def _stop_process(process: subprocess.Popen[bytes], port: int) -> bool:
    if process.poll() is not None:
        return process.returncode == 0
    try:
        status, _, _ = _api_request(port, "/api/control/stop", "POST")
        if status not in {200, 409}:
            raise RuntimeError(f"runtime stop API returned HTTP {status}")
        shutdown_status, _, _ = _api_request(port, "/api/shutdown", "POST")
        if shutdown_status != 200:
            raise RuntimeError(f"runtime shutdown API returned HTTP {shutdown_status}")
        process.wait(timeout=10)
        return process.returncode == 0
    except (RuntimeError, TimeoutError):
        pass
    try:
        if os.name == "nt":
            process.send_signal(signal.CTRL_BREAK_EVENT)
        else:
            process.send_signal(signal.SIGINT)
        process.wait(timeout=10)
        return process.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        process.terminate()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=5)
        return False


def _live_process_smoke(
    database: Path,
    log_path: Path,
    duration_seconds: float,
) -> dict[str, object]:
    smoke_started = time.monotonic()
    smoke_deadline = smoke_started + duration_seconds
    results: dict[str, object] = {"one_command_entrypoint": "PASS"}
    process, port, log_stream = _start_process(database, log_path)
    results["launch_url"] = f"http://127.0.0.1:{port}/"
    clean_shutdown = True
    try:
        _wait_for(
            lambda: _api_request(port, "/", timeout=1.0)[0] == 200,
            timeout_seconds=min(15.0, duration_seconds),
            process=process,
        )
        status_code, page, _ = _api_request(port, "/")
        if status_code != 200 or "OV1 Local Control Center" not in page:
            raise RuntimeError("control page did not load")
        results["api_reachable"] = "PASS"
        results["web_ui_reachable"] = "PASS"

        def read_status() -> dict[str, Any] | None:
            code, body, _ = _api_request(port, "/api/status")
            return body if code == 200 and isinstance(body, dict) else None

        initial_status = _wait_for(
            read_status,
            timeout_seconds=min(15.0, duration_seconds),
            process=process,
        )
        if not isinstance(initial_status, dict):
            raise RuntimeError("runtime status response is invalid")
        freshness_deadline = time.monotonic() + min(35.0, duration_seconds)
        live_status: dict[str, Any] | None = None
        while time.monotonic() < freshness_deadline:
            code, body, _ = _api_request(port, "/api/status")
            if (
                code == 200
                and isinstance(body, dict)
                and body.get("market_data_source") == "DERIBIT_PUBLIC_TEST_HTTP"
                and body.get("market_data_status") == "FRESH"
                and body.get("market_data_sample_count", 0) >= 2
            ):
                live_status = body
                break
            time.sleep(0.25)
        if live_status is None:
            results["public_feed"] = "UNAVAILABLE_OR_NOT_FRESH"
            results["public_feed_last_status"] = initial_status
            _stop_process(process, port)
            process.wait(timeout=5)
            return {
                **results,
                "clean_shutdown": process.returncode == 0,
                "offline_replay_required": True,
                "elapsed_seconds": round(time.monotonic() - smoke_started, 3),
            }
        results["public_feed"] = "PASS"
        results["market_data_sample_count"] = live_status["market_data_sample_count"]
        results["market_data_age_seconds"] = live_status["market_data_age_seconds"]
        if live_status["last_decision"] != "NO_TRADE":
            raise RuntimeError("runtime did not report NO_TRADE")
        if live_status["mode"] != "NO_ORDER" or live_status["execution_validated"] is not False:
            raise RuntimeError("runtime safety status is not no-order")
        results["research_only_no_trade"] = "PASS"

        for action, expected_state in (
            ("stop", "STOPPED"),
            ("start", "RUNNING"),
            ("pause", "PAUSED"),
            ("resume", "RUNNING"),
            ("restart", "RUNNING"),
        ):
            code, response, _ = _api_request(port, f"/api/control/{action}", "POST")
            if code != 200:
                raise RuntimeError(f"{action} returned HTTP {code}: {response}")
            _wait_for(
                lambda expected=expected_state: (
                    _api_request(port, "/api/status")[1]["state"] == expected
                ),
                timeout_seconds=12.0,
                process=process,
            )
        results["start_pause_resume_stop_restart"] = "PASS"
        stopped_code, stopped_status, _ = _api_request(port, "/api/control/stop", "POST")
        if stopped_code != 200 or not isinstance(stopped_status, dict):
            raise RuntimeError("runtime did not stop before process restoration check")
        persisted_price = stopped_status.get("market_data_index_price")
        clean_shutdown = _stop_process(process, port)
        process.wait(timeout=10)
        log_stream.close()

        process, port, log_stream = _start_process(database, log_path)
        _wait_for(
            lambda: _api_request(port, "/api/status", timeout=1.0)[0] == 200,
            timeout_seconds=15.0,
            process=process,
        )
        restored_code, restored_status, _ = _api_request(port, "/api/status")
        if restored_code != 200 or not isinstance(restored_status, dict):
            raise RuntimeError("runtime state was not reachable after process restart")
        if restored_status.get("restart_count", 0) < 2:
            raise RuntimeError("runtime restart count was not restored")
        if restored_status.get("market_data_index_price") != persisted_price:
            raise RuntimeError("last market-data sample was not restored")
        results["process_restart_state_restoration"] = "PASS"
        results["restored_restart_count"] = restored_status["restart_count"]
        results["restored_index_price"] = persisted_price
        _wait_for(
            lambda: (
                status
                if (status := read_status()) is not None
                and status.get("state") == "RUNNING"
                and status.get("market_data_status") == "FRESH"
                else None
            ),
            timeout_seconds=15.0,
            process=process,
        )
        while time.monotonic() < smoke_deadline:
            code, current_status, _ = _api_request(port, "/api/status")
            if code != 200 or not isinstance(current_status, dict):
                raise RuntimeError("runtime status became unavailable during sustained smoke")
            market_age = current_status.get("market_data_age_seconds")
            heartbeat_age = _age_seconds(current_status.get("last_heartbeat_utc"))
            if (
                current_status.get("state") != "RUNNING"
                or current_status.get("market_data_status") != "FRESH"
                or current_status.get("market_data_source") != "DERIBIT_PUBLIC_TEST_HTTP"
                or current_status.get("last_decision") != "NO_TRADE"
                or not isinstance(market_age, (int, float))
                or market_age > 60.0
                or heartbeat_age is None
                or heartbeat_age > 30.0
            ):
                raise RuntimeError("runtime left safe running state during sustained smoke")
            time.sleep(min(2.0, max(0.0, smoke_deadline - time.monotonic())))
        _, sustained_status, _ = _api_request(port, "/api/status")
        if not isinstance(sustained_status, dict):
            raise RuntimeError("final sustained status response is invalid")
        results["sustained_run_seconds"] = round(time.monotonic() - smoke_started, 3)
        results["sustained_sample_count"] = sustained_status["market_data_sample_count"]
        results["sustained_heartbeat_utc"] = sustained_status["last_heartbeat_utc"]
        second_clean_shutdown = _stop_process(process, port)
        results["clean_shutdown"] = clean_shutdown and second_clean_shutdown
        process.wait(timeout=10)
        return results
    finally:
        if process.poll() is None:
            clean_shutdown = _stop_process(process, port) and clean_shutdown
        if not log_stream.closed:
            log_stream.close()
        results.setdefault("clean_shutdown", clean_shutdown)


class _VerifiedReplayReader:
    def __init__(self, session_path: Path) -> None:
        replay = VerifiedReplaySession.from_directory(session_path)
        values: list[Decimal] = []
        while (step := replay.step()) is not None:
            for record in step.normalized_records:
                payload = record.payload
                if (
                    isinstance(payload, NormalizedIndexPrice)
                    and payload.index_name == "btc_usdc"
                    and payload.price is not None
                ):
                    values.append(payload.price)
        if len(values) < 2:
            raise RuntimeError("verified offline replay has fewer than two index samples")
        self.capture_session_id = replay.capture_session_id
        self.verified_source_identity = replay.verified_source_identity
        self.sample_count = len(values)
        self._values = tuple(values)
        self._position = 0
        self._lock = threading.Lock()

    def __call__(self) -> Decimal:
        with self._lock:
            value = self._values[self._position]
            self._position = (self._position + 1) % len(self._values)
            return value


def _wait_supervisor(
    supervisor: RuntimeSupervisor, predicate: Any, timeout_seconds: float = 5.0
) -> dict[str, object]:
    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline:
        status: dict[str, object] = supervisor.status()
        if predicate(status):
            return status
        time.sleep(0.01)
    raise TimeoutError(f"offline replay runtime condition timed out: {supervisor.status()}")


def _offline_replay_smoke(database: Path, duration_seconds: float) -> dict[str, object]:
    smoke_started = time.monotonic()
    smoke_deadline = smoke_started + duration_seconds
    reader = _VerifiedReplayReader(R2_SESSION)
    settings = Settings(
        env="research",
        deribit_env="test",
        live_trading_enabled=False,
        owner_live_authorized=False,
        live_promotion_receipt="",
        deribit_client_id="",
        deribit_client_secret="",
        test_http_url="https://test.deribit.com/api/v2",
        prod_http_url="https://www.deribit.com/api/v2",
    )
    supervisor = RuntimeSupervisor(
        RuntimeStore(database),
        settings=settings,
        index_reader=reader,
        poll_interval_seconds=0.25,
        market_data_source="VERIFIED_OFFLINE_REPLAY",
        market_data_source_identity=reader.verified_source_identity,
    )
    server = RuntimeControlServer(supervisor, port=0)
    server.start_background()
    port = server.port
    checks: dict[str, object] = {
        "feed_source": "VERIFIED_OFFLINE_REPLAY",
        "capture_session_id": reader.capture_session_id,
        "verified_source_identity": reader.verified_source_identity,
        "verified_index_samples": reader.sample_count,
        "current_market_data_available": False,
        "one_command_api_and_ui": "PASS_IN_INITIAL_LIVE_PROCESS",
    }
    try:
        code, page, _ = _api_request(port, "/")
        if code != 200 or "OV1 Local Control Center" not in page:
            raise RuntimeError("offline smoke control page did not load")
        code, _, _ = _api_request(port, "/api/control/start", "POST")
        if code != 200:
            raise RuntimeError(f"offline replay start returned HTTP {code}")
        status = _wait_supervisor(
            supervisor,
            lambda value: (
                value["state"] == OwnerRuntimeState.RUNNING.value
                and value["market_data_status"] == "OFFLINE_REPLAY"
                and value["market_data_sample_count"] >= 2
            ),
        )
        if status["last_decision"] != "NO_TRADE":
            raise RuntimeError("offline replay safety gate did not return NO_TRADE")
        checks["offline_replay_no_trade"] = "PASS"
        checks["offline_replay_mode"] = status["market_data_status"]
        checks["market_data_sample_count"] = status["market_data_sample_count"]
        checks["market_data_age_seconds"] = status["market_data_age_seconds"]

        for action, expected_state in (
            ("pause", "PAUSED"),
            ("resume", "RUNNING"),
            ("stop", "STOPPED"),
            ("start", "RUNNING"),
            ("restart", "RUNNING"),
        ):
            code, response, _ = _api_request(port, f"/api/control/{action}", "POST")
            if code != 200:
                raise RuntimeError(f"offline replay {action} returned HTTP {code}: {response}")
            _wait_supervisor(
                supervisor,
                lambda value, expected=expected_state: value["state"] == expected,
            )
        checks["pause_resume_stop_restart"] = "PASS"
        supervisor.stop()
        before_restore = supervisor.status()
        restored = RuntimeSupervisor(
            RuntimeStore(database),
            settings=settings,
            index_reader=reader,
            poll_interval_seconds=0.25,
            market_data_source="VERIFIED_OFFLINE_REPLAY",
            market_data_source_identity=reader.verified_source_identity,
        )
        restored_status = restored.status()
        if restored_status["state"] != OwnerRuntimeState.STOPPED.value:
            raise RuntimeError("offline replay state did not restore as stopped")
        if restored_status["market_data_index_price"] != before_restore["market_data_index_price"]:
            raise RuntimeError("offline replay market-data state was not restored")
        restored_restart_count = restored_status["restart_count"]
        previous_restart_count = before_restore["restart_count"]
        if (
            not isinstance(restored_restart_count, int)
            or not isinstance(previous_restart_count, int)
            or restored_restart_count <= previous_restart_count
        ):
            raise RuntimeError("offline replay restart count did not advance")
        checks["state_persistence_and_restoration"] = "PASS"
        checks["restored_restart_count"] = restored_restart_count
        restored.start()
        _wait_supervisor(
            restored,
            lambda value: value["state"] == OwnerRuntimeState.RUNNING.value,
        )
        while time.monotonic() < smoke_deadline:
            current = restored.status()
            market_age = current.get("market_data_age_seconds")
            heartbeat_age = _age_seconds(current.get("last_heartbeat_utc"))
            if (
                current["state"] != OwnerRuntimeState.RUNNING.value
                or current["market_data_status"] != "OFFLINE_REPLAY"
                or current["last_decision"] != "NO_TRADE"
                or not isinstance(market_age, (int, float))
                or market_age > 60.0
                or heartbeat_age is None
                or heartbeat_age > 30.0
            ):
                raise RuntimeError("offline replay runtime left its safe test state")
            time.sleep(min(1.0, max(0.0, smoke_deadline - time.monotonic())))
        final_status = restored.status()
        restored.stop()
        checks["clean_shutdown"] = restored.status()["state"] == OwnerRuntimeState.STOPPED.value
        checks["sustained_run_seconds"] = round(time.monotonic() - smoke_started, 3)
        checks["sustained_sample_count"] = final_status["market_data_sample_count"]
        return checks
    finally:
        supervisor.stop()
        server.close()


def main() -> int:
    parser = argparse.ArgumentParser(description="Bounded no-order runtime integration smoke.")
    parser.add_argument("--duration-seconds", type=int, default=90)
    args = parser.parse_args()
    if not 60 <= args.duration_seconds <= 180:
        parser.error("--duration-seconds must be between 60 and 180")

    started_at = _utc_text()
    smoke_started = time.monotonic()
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    run_id = f"{stamp}-{uuid.uuid4().hex[:8]}"
    runtime_dir = ROOT / "data" / "evidence" / "runtime" / "smoke" / run_id
    runtime_dir.mkdir(parents=True, exist_ok=False)
    database = runtime_dir / "runtime.sqlite3"
    log_path = runtime_dir / "runtime.log"
    receipt_path = ROOT / "evidence" / "OV1-RUNTIME" / f"OV1-RUNTIME-SMOKE-{run_id}.json"

    checks: dict[str, object] = {
        "task_id": "OV1-RUNTIME-VERTICAL-SLICE-001",
        "mode": "BOUNDED_NO_ORDER_SMOKE",
        "started_at_utc": started_at,
        "duration_seconds": args.duration_seconds,
        "database_path": str(database.relative_to(ROOT)),
        "log_path": str(log_path.relative_to(ROOT)),
        "owner_4h_test_launched": False,
        "live_trading_enabled": False,
        "owner_live_authorized": False,
        "deribit_env": "test",
        "private_execution": "NOT_IMPLEMENTED",
        "orders_placed": False,
    }
    result = 1
    try:
        live_result = _live_process_smoke(
            database,
            log_path,
            float(args.duration_seconds),
        )
        checks["one_command_process"] = live_result
        if live_result.get("public_feed") == "PASS":
            checks["smoke_data_mode"] = "LIVE_PUBLIC_TEST_HTTP"
            result = 0
        elif live_result.get("offline_replay_required") is True:
            elapsed = live_result.get("elapsed_seconds")
            if not isinstance(elapsed, (int, float)):
                raise RuntimeError("offline fallback is missing measured live-smoke duration")
            remaining = max(60.0, args.duration_seconds - float(elapsed))
            offline_result = _offline_replay_smoke(database, remaining)
            checks["offline_replay_fallback"] = offline_result
            checks["smoke_data_mode"] = "VERIFIED_OFFLINE_REPLAY"
            result = 0 if offline_result.get("clean_shutdown") is True else 1
        else:
            raise RuntimeError("public runtime smoke failed before offline fallback")
        checks["result"] = "PASS" if result == 0 else "FAIL"
    except Exception as exc:
        checks["result"] = "FAIL"
        checks["failure"] = f"{type(exc).__name__}: {str(exc)[:500]}"
    finally:
        checks["elapsed_seconds"] = round(time.monotonic() - smoke_started, 3)
        checks["finished_at_utc"] = _utc_text()
        receipt_path.write_text(
            json.dumps(checks, indent=2, sort_keys=True, allow_nan=False) + "\n",
            encoding="utf-8",
        )
        print(json.dumps({"receipt": str(receipt_path), **checks}, indent=2, sort_keys=True))
    return result


if __name__ == "__main__":
    raise SystemExit(main())
