from __future__ import annotations

import hashlib
import json
import os
import queue
import shutil
import socket
import sqlite3
import subprocess
import sys
import threading
import time
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest

from ov1.accounting.paper_ledger import PaperJournal
from ov1.market.deribit.public_http import DeribitPublicHTTP
from ov1.runtime.control_api import RuntimeControlServer
from ov1.runtime.offline_paper_app import (
    DEFAULT_INITIAL_PAPER_CASH_USDC,
    OfflinePaperApplication,
    validate_initial_cash_usdc,
)
from ov1.runtime.paper_session import SyntheticPaperScenario
from ov1.runtime.store import RuntimeStore
from ov1.runtime.supervisor import RuntimeOperationError


def _get_json(url: str) -> tuple[int, dict[str, object] | str]:
    with urlopen(url, timeout=3) as response:
        body = response.read().decode("utf-8")
        content_type = response.headers.get_content_type()
        return response.status, json.loads(body) if content_type == "application/json" else body


def _post_json(
    url: str, server: RuntimeControlServer, action: str
) -> tuple[int, dict[str, object]]:
    request = Request(
        f"{url}/api/control/{action}",
        data=b"",
        headers={"Origin": f"http://127.0.0.1:{server.port}"},
        method="POST",
    )
    try:
        response = urlopen(request, timeout=3)
    except HTTPError as exc:
        return exc.code, json.loads(exc.read().decode("utf-8"))
    with response:
        return response.status, json.loads(response.read().decode("utf-8"))


def _wait_for(
    app: OfflinePaperApplication, predicate: object, timeout: float = 4.0
) -> dict[str, object]:
    check = predicate
    deadline = time.monotonic() + timeout
    latest = app.status()
    while time.monotonic() < deadline:
        latest = app.status()
        if callable(check) and check(latest):
            return latest
        time.sleep(0.02)
    raise AssertionError(f"offline paper state did not reach expected condition: {latest}")


def _start_terminal_process(
    repository: Path,
    data_dir: Path,
    *,
    scenario: str = "favorable",
    pace_seconds: str = "1.5",
) -> tuple[subprocess.Popen[str], queue.Queue[str | None], threading.Thread]:
    environment = os.environ.copy()
    environment["PYTHONPATH"] = str(repository / "src")
    process = subprocess.Popen(
        [
            sys.executable,
            "-u",
            "-m",
            "ov1.cli",
            "paper-app",
            "--terminal",
            "--scenario",
            scenario,
            "--initial-cash-usdc",
            "100.00",
            "--data-dir",
            str(data_dir),
            "--pace-seconds",
            pace_seconds,
        ],
        cwd=repository,
        env=environment,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        bufsize=1,
    )
    assert process.stdout is not None
    output_queue: queue.Queue[str | None] = queue.Queue()

    def read_output() -> None:
        assert process.stdout is not None
        for line in process.stdout:
            output_queue.put(line)
        output_queue.put(None)

    reader = threading.Thread(target=read_output, daemon=True)
    reader.start()
    return process, output_queue, reader


def _start_post_commit_crash_process(
    repository: Path,
    data_dir: Path,
    *,
    crash_after_action: str,
    pace_seconds: str = "0.15",
) -> tuple[subprocess.Popen[str], queue.Queue[str | None], threading.Thread]:
    environment = os.environ.copy()
    environment["PYTHONPATH"] = str(repository / "src")
    environment["OV1_TEST_DATA_DIR"] = str(data_dir)
    environment["OV1_TEST_CRASH_AFTER_COMMIT_ACTION"] = crash_after_action
    environment["OV1_TEST_PACE_SECONDS"] = pace_seconds
    process_script = """
import os
import runpy
import sys

from ov1.accounting.paper_ledger import PaperJournal

crash_action = os.environ["OV1_TEST_CRASH_AFTER_COMMIT_ACTION"]
original = PaperJournal.apply_synthetic_decision

def crash_after_commit(self, *args, **kwargs):
    result = original(self, *args, **kwargs)
    if kwargs.get("action") == crash_action and not result.already_applied:
        os.write(1, f"INJECTED_AFTER_DURABLE_COMMIT:{crash_action}\\n".encode())
        os._exit(73)
    return result

PaperJournal.apply_synthetic_decision = crash_after_commit
sys.argv = [
    "ov1",
    "paper-app",
    "--terminal",
    "--scenario",
    "favorable",
    "--initial-cash-usdc",
    "100.00",
    "--data-dir",
    os.environ["OV1_TEST_DATA_DIR"],
    "--pace-seconds",
    os.environ["OV1_TEST_PACE_SECONDS"],
]
runpy.run_module("ov1.cli", run_name="__main__")
"""
    process = subprocess.Popen(
        [sys.executable, "-u", "-c", process_script],
        cwd=repository,
        env=environment,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        bufsize=1,
    )
    assert process.stdout is not None
    output_queue: queue.Queue[str | None] = queue.Queue()

    def read_output() -> None:
        assert process.stdout is not None
        for line in process.stdout:
            output_queue.put(line)
        output_queue.put(None)

    reader = threading.Thread(target=read_output, daemon=True)
    reader.start()
    return process, output_queue, reader


def _await_terminal_record(
    process: subprocess.Popen[str],
    output_queue: queue.Queue[str | None],
    records: list[dict[str, object]],
    predicate: object,
    *,
    timeout: float = 15.0,
) -> dict[str, object]:
    check = predicate
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            line = output_queue.get(timeout=0.1)
        except queue.Empty:
            if process.poll() is not None:
                break
            continue
        if line is None:
            break
        try:
            record = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(record, dict):
            continue
        records.append(record)
        if callable(check) and check(record):
            return record
    raise AssertionError(
        f"terminal process {process.pid} did not emit expected record; "
        f"exit={process.poll()} records={records}"
    )


def _finish_terminal_process(
    process: subprocess.Popen[str],
    output_queue: queue.Queue[str | None],
    reader: threading.Thread,
    records: list[dict[str, object]],
    *,
    terminate: bool,
) -> int:
    if terminate and process.poll() is None:
        process.terminate()
    exit_code = process.wait(timeout=10)
    reader.join(timeout=5)
    while True:
        try:
            line = output_queue.get_nowait()
        except queue.Empty:
            break
        if line is None:
            continue
        try:
            record = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(record, dict):
            records.append(record)
    return exit_code


def test_loopback_api_runs_favorable_fixture_with_no_external_reader(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def no_deribit_call(*_args: object, **_kwargs: object) -> object:
        raise AssertionError("offline paper runtime attempted a Deribit call")

    monkeypatch.setattr(DeribitPublicHTTP, "call", no_deribit_call)
    real_create_connection = socket.create_connection
    remote_attempts: list[object] = []

    def loopback_only(
        address: tuple[object, ...], *args: object, **kwargs: object
    ) -> socket.socket:
        host = str(address[0])
        if host not in {"127.0.0.1", "localhost", "::1"}:
            remote_attempts.append(address)
            raise AssertionError(f"offline app attempted a non-loopback connection: {address}")
        return real_create_connection(address, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(socket, "create_connection", loopback_only)
    app = OfflinePaperApplication(tmp_path / "paper", "favorable", pace_seconds=0.2)
    server = RuntimeControlServer(app, port=0)
    server.start_background()
    try:
        assert server.host == "127.0.0.1"
        assert app.supervisor._index_reader is None
        status_code, page = _get_json(server.url)
        assert status_code == 200
        assert isinstance(page, str)
        assert "OFFLINE PAPER" in page or "offline" in page.lower()
        assert "SYNTHETIC_FIXTURE / NO_TRADE" in page

        status_code, status = _get_json(f"{server.url}api/status")
        assert status_code == 200
        assert isinstance(status, dict)
        assert status["mode"] == "OFFLINE_PAPER"
        assert status["paper_authority"] == "NO_TRADE"
        assert status["market_data_source"] == "SYNTHETIC_FIXTURE"
        assert status["live_trading_enabled"] is False
        assert status["owner_live_authorized"] is False
        assert status["paper_state"] == "PAPER_STOPPED"
        assert status["emergency_stop_state"] == "EMERGENCY_STOP_NOT_LATCHED"
        assert status["paper_replay"]["status"] == "REPLAY_STOPPED"  # type: ignore[index]
        assert status["paper_replay"]["active"] is False  # type: ignore[index]

        status_code, paper_before = _get_json(f"{server.url}api/paper")
        assert status_code == 200
        assert isinstance(paper_before, dict)
        assert paper_before["classification"] == "SYNTHETIC_FIXTURE"
        assert paper_before["initial_cash_usdc"] == "100.00"
        assert paper_before["cash_balance"] == "100.00"
        assert len(paper_before["event_history"]) == 1  # type: ignore[arg-type]
        before_sequence = paper_before["event_history"][-1]["sequence"]  # type: ignore[index]
        assert _post_json(server.url, server, "start")[0] == 200
        running = _wait_for(app, lambda current: current["paper_replay"]["active"] is True)
        assert running["paper_state"] == "PAPER_RUNNING"
        assert running["paper_replay"]["status"] == "REPLAY_ACTIVE"  # type: ignore[index]
        assert running["paper_replay"]["active"] is True  # type: ignore[index]
        finished = _wait_for(
            app,
            lambda current: current["state"] == "STOPPED" and current["paper_replay"]["complete"],
        )
        assert finished["decision_trace"] and len(finished["decision_trace"]) == 3  # type: ignore[arg-type]
        assert finished["paper_state"] == "PAPER_STOPPED"
        assert finished["paper_replay"]["status"] == "REPLAY_COMPLETED"  # type: ignore[index]
        assert finished["paper_replay"]["active"] is False  # type: ignore[index]

        status_code, paper_after = _get_json(f"{server.url}api/paper")
        assert status_code == 200
        assert isinstance(paper_after, dict)
        journal_state = PaperJournal.read_only_snapshot(Path(str(finished["journal_path"]))).state
        assert journal_state is not None
        assert journal_state.initial_cash == Decimal("100.00")
        assert journal_state.cash_balance == Decimal("100.80")
        assert journal_state.realized_pnl == Decimal("0.80")
        assert journal_state.fees_paid == Decimal("0.20")
        assert journal_state.position_quantity == Decimal("0")
        assert paper_after["initial_cash_usdc"] == "100.00"
        assert paper_after["cash_balance"] == "100.80"
        assert len(paper_after["event_history"]) == 6  # type: ignore[arg-type]
        assert paper_after["event_history"][-1]["sequence"] > before_sequence  # type: ignore[index]
        assert remote_attempts == []
        assert _post_json(server.url, server, "emergency-stop")[0] == 200
        blocked_code, blocked = _post_json(server.url, server, "start")
        assert blocked_code == 409
        assert "latched" in blocked["error"]  # type: ignore[operator]
        status_code, latched_status = _get_json(f"{server.url}api/status")
        assert status_code == 200  # Emergency Stop does not terminate the local HTTP server.
        assert latched_status["emergency_stop_latched"] is True  # type: ignore[index]
        assert latched_status["paper_state"] == "PAPER_STOPPED"  # type: ignore[index]
        assert latched_status["emergency_stop_state"] == "EMERGENCY_STOP_LATCHED"  # type: ignore[index]
    finally:
        app.stop()
        server.close()


def test_emergency_stop_confirmation_is_accessible_and_cancel_safe(tmp_path: Path) -> None:
    app = OfflinePaperApplication(tmp_path / "paper", "no-opportunity")
    server = RuntimeControlServer(app, port=0)
    server.start_background()
    try:
        status_code, page = _get_json(server.url)
        assert status_code == 200
        assert isinstance(page, str)
        assert '<dialog id="emergency-stop-dialog"' in page
        assert 'aria-labelledby="emergency-stop-title"' in page
        assert 'aria-describedby="emergency-stop-description"' in page
        assert 'value="cancel" data-emergency-stop-cancel' in page
        assert 'value="confirm" class="danger" data-emergency-stop-confirm' in page
        assert "window.confirm(" not in page
        assert "Emergency Stop cancelled; runtime state unchanged." in page
        assert 'id="server-state"' in page and "SERVER_ONLINE" in page
        assert 'id="emergency-state"' in page and "EMERGENCY_STOP_LATCHED" in page
        assert 'replay.status || (replay.complete ? "REPLAY_COMPLETED"' in page
        assert "does not stop this HTTP server" in page
        assert "Ctrl+C in the launcher terminal" in page
        assert 'id="control-guidance"' in page
        assert "Unavailable controls:" in page
        assert 'actionLabel + " rejected: "' in page
        assert 'show("state", "API UNAVAILABLE")' not in page
        assert 'action + " completed."' not in page
        assert "await confirmEmergencyStop()" in page
    finally:
        app.close()
        server.close()


def test_http_emergency_stop_during_replay_latches_and_keeps_status_readable(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def no_deribit_call(*_args: object, **_kwargs: object) -> object:
        raise AssertionError("offline paper runtime attempted a Deribit call")

    monkeypatch.setattr(DeribitPublicHTTP, "call", no_deribit_call)
    app = OfflinePaperApplication(tmp_path / "paper", "favorable", pace_seconds=0.35)
    server = RuntimeControlServer(app, port=0)
    server.start_background()
    try:
        assert server.host == "127.0.0.1"
        assert _post_json(server.url, server, "start")[0] == 200
        running = _wait_for(app, lambda current: current["paper_replay"]["processed_quotes"] >= 1)
        assert running["paper_replay"]["status"] == "REPLAY_ACTIVE"  # type: ignore[index]
        database = Path(str(running["journal_path"]))

        stop_code, stop_body = _post_json(server.url, server, "emergency-stop")
        assert stop_code == 200
        assert stop_body["state"] == "STOPPED"
        assert stop_body["emergency_stop_latched"] is True

        for _ in range(2):
            status_code, status = _get_json(f"{server.url}api/status")
            assert status_code == 200
            assert status["paper_state"] == "PAPER_STOPPED"  # type: ignore[index]
            assert status["emergency_stop_state"] == "EMERGENCY_STOP_LATCHED"  # type: ignore[index]
            assert status["paper_replay"]["active"] is False  # type: ignore[index]
            assert status["paper_replay"]["status"] == "REPLAY_STOPPED_E_STOP_LATCHED"  # type: ignore[index]

        paper_code, paper = _get_json(f"{server.url}api/paper")
        assert paper_code == 200
        assert paper["emergency_stop_latched"] is True  # type: ignore[index]
        state = PaperJournal.read_only_snapshot(database).state
        assert state is not None and state.position_quantity == Decimal("1")
        event_count = len(PaperJournal.read_only_snapshot(database).events)

        blocked_code, blocked = _post_json(server.url, server, "start")
        assert blocked_code == 409
        assert "latched" in blocked["error"]  # type: ignore[operator]
        time.sleep(0.4)
        assert len(PaperJournal.read_only_snapshot(database).events) == event_count

        status_code, page = _get_json(server.url)
        assert status_code == 200 and isinstance(page, str)
        assert "Emergency Stop" in page
    finally:
        app.close()
        server.close()


def test_api_pause_resume_stop_refuses_fresh_run_over_open_position(tmp_path: Path) -> None:
    app = OfflinePaperApplication(tmp_path / "paper", "adverse", pace_seconds=0.5)
    server = RuntimeControlServer(app, port=0)
    server.start_background()
    try:
        assert _post_json(server.url, server, "start")[0] == 200
        first_quote = _wait_for(
            app, lambda current: current["paper_replay"]["processed_quotes"] >= 1
        )
        assert first_quote["paper_replay"]["status"] == "REPLAY_ACTIVE"  # type: ignore[index]
        first_session = str(first_quote["session_id"])
        first_database = Path(str(first_quote["journal_path"]))
        assert _post_json(server.url, server, "pause")[0] == 200
        assert app.status()["paper_replay"]["status"] == "REPLAY_PAUSED"  # type: ignore[index]
        paused_at = app.status()["paper_replay"]["processed_quotes"]  # type: ignore[index]
        time.sleep(0.55)
        assert app.status()["paper_replay"]["processed_quotes"] == paused_at  # type: ignore[index]
        assert _post_json(server.url, server, "resume")[0] == 200
        _wait_for(app, lambda current: current["paper_replay"]["processed_quotes"] >= 2)
        assert _post_json(server.url, server, "stop")[0] == 200
        assert app.status()["paper_replay"]["status"] == "REPLAY_STOPPED"  # type: ignore[index]
        old_state = PaperJournal.read_only_snapshot(first_database).state
        assert old_state is not None
        assert old_state.position_quantity == Decimal("1")
        old_event_count = len(PaperJournal.read_only_snapshot(first_database).events)

        status_code, restarted = _post_json(server.url, server, "restart")
        assert status_code == 409
        assert "RECOVERY_BLOCKED" in restarted["error"]  # type: ignore[operator]
        assert app.status()["session_id"] == first_session
        assert len(list((tmp_path / "paper" / "sessions").iterdir())) == 1
        assert PaperJournal.read_only_snapshot(first_database).state == old_state
        assert len(PaperJournal.read_only_snapshot(first_database).events) == old_event_count
        assert app.status()["paper_replay"]["processed_quotes"] == 2  # type: ignore[index]
    finally:
        app.stop()
        server.close()


@pytest.mark.parametrize(
    ("scenario", "cash", "pnl", "fees", "position", "actions"),
    [
        (SyntheticPaperScenario.ADVERSE, "98.6080", "-1.3920", "0.1920", "0", ["BUY", "HOLD", "CLOSE"]),
        (SyntheticPaperScenario.NO_OPPORTUNITY, "100.00", "0", "0", "0", ["NO_TRADE", "NO_TRADE"]),
    ],
)
def test_offline_fixture_scenarios_complete_with_expected_accounting(
    tmp_path: Path,
    scenario: SyntheticPaperScenario,
    cash: str,
    pnl: str,
    fees: str,
    position: str,
    actions: list[str],
) -> None:
    app = OfflinePaperApplication(tmp_path / scenario.value, scenario, pace_seconds=0.05)
    try:
        app.start()
        final = _wait_for(
            app,
            lambda current: current["state"] == "STOPPED" and current["paper_replay"]["complete"],
        )
        journal_state = PaperJournal.read_only_snapshot(Path(str(final["journal_path"]))).state
        assert journal_state is not None
        assert str(journal_state.cash_balance) == cash
        assert str(journal_state.realized_pnl) == pnl
        assert str(journal_state.fees_paid) == fees
        assert str(journal_state.position_quantity) == position
        assert [row["action"] for row in final["decision_trace"]] == actions  # type: ignore[index]
        assert all(
            row["provenance"] == "SYNTHETIC_FIXTURE"
            for row in final["decision_trace"]  # type: ignore[index]
        )
    finally:
        app.close()


def test_default_cash_is_100_and_restart_preserves_initial_capital(tmp_path: Path) -> None:
    app = OfflinePaperApplication(tmp_path / "default-cash", pace_seconds=0.05)
    try:
        first_status = app.status()
        first_database = Path(str(first_status["journal_path"]))
        first_state = PaperJournal.read_only_snapshot(first_database).state
        assert first_state is not None
        assert app.initial_cash_usdc == DEFAULT_INITIAL_PAPER_CASH_USDC == Decimal("100.00")
        assert first_state.initial_cash == Decimal("100.00")
        assert first_status["initial_cash_usdc"] == "100.00"

        app.restart()
        restarted_status = app.status()
        restarted_state = PaperJournal.read_only_snapshot(
            Path(str(restarted_status["journal_path"]))
        ).state
        assert restarted_state is not None
        assert restarted_state.initial_cash == Decimal("100.00")
        assert restarted_status["initial_cash_usdc"] == "100.00"
        assert restarted_status["session_id"] != first_status["session_id"]
        assert PaperJournal.read_only_snapshot(first_database).state == first_state
    finally:
        app.close()


@pytest.mark.parametrize(
    "amount",
    [
        Decimal("0"),
        Decimal("-0.01"),
        Decimal("NaN"),
        Decimal("Infinity"),
        Decimal("100.001"),
        100.0,
    ],
)
def test_invalid_initial_cash_is_rejected_before_data_root_creation(
    tmp_path: Path, amount: object
) -> None:
    data_root = tmp_path / "must-not-be-created"
    with pytest.raises(ValueError, match="initial paper cash"):
        OfflinePaperApplication(data_root, initial_cash_usdc=amount)  # type: ignore[arg-type]
    assert not data_root.exists()


def test_cash_validation_normalizes_exact_cents_and_rejects_subcent_values() -> None:
    assert validate_initial_cash_usdc(Decimal("100.000")) == Decimal("100.00")
    with pytest.raises(ValueError, match="whole USDC cents"):
        validate_initial_cash_usdc(Decimal("100.001"))


def test_small_bankroll_uses_risk_gated_quantity_and_reconciles_fees(
    tmp_path: Path,
) -> None:
    app = OfflinePaperApplication(
        tmp_path / "unaffordable",
        "favorable",
        pace_seconds=0.05,
        initial_cash_usdc=Decimal("5.09"),
    )
    try:
        app.start()
        final = _wait_for(
            app,
            lambda current: current["state"] == "STOPPED" and current["paper_replay"]["complete"],
        )
        database = Path(str(final["journal_path"]))
        state = PaperJournal.read_only_snapshot(database).state
        assert state is not None
        assert state.initial_cash == Decimal("5.09")
        assert state.cash_balance == Decimal("5.1220")
        assert state.cash_balance >= 0
        assert state.position_quantity == 0
        assert state.realized_pnl == Decimal("0.0320")
        assert state.fees_paid == Decimal("0.0080")
        events = PaperJournal.read_only_snapshot(database).events
        decisions = final["decision_trace"]
        assert decisions[0]["action"] == "BUY"  # type: ignore[index]
        buy_payload = json.loads(next(
            event.payload_json
            for event in events
            if event.event_type == "PAPER_DECISION"
            and json.loads(event.payload_json)["action"] == "BUY"
        ))
        assert buy_payload["risk_decision"]["quantity_btc"] == "0.04"
        assert [event.event_type for event in events] == [
            "SESSION_OPENED",
            "PAPER_DECISION",
            "PAPER_BUY_OPEN",
            "PAPER_DECISION",
            "PAPER_DECISION",
            "PAPER_SELL_CLOSE",
        ]
    finally:
        app.close()


def test_explicit_legacy_1000_usdc_app_fixture_remains_available(tmp_path: Path) -> None:
    app = OfflinePaperApplication(
        tmp_path / "legacy-1000",
        "favorable",
        pace_seconds=0.05,
        initial_cash_usdc=Decimal("1000.00"),
    )
    try:
        app.start()
        final = _wait_for(
            app,
            lambda current: current["state"] == "STOPPED" and current["paper_replay"]["complete"],
        )
        state = PaperJournal.read_only_snapshot(Path(str(final["journal_path"]))).state
        assert state is not None
        assert state.initial_cash == Decimal("1000.00")
        assert state.cash_balance == Decimal("1000.80")
        assert state.realized_pnl == Decimal("0.80")
        assert state.fees_paid == Decimal("0.20")
    finally:
        app.close()


def test_emergency_stop_latch_survives_application_reopen_and_blocks_restart(
    tmp_path: Path,
) -> None:
    root = tmp_path / "paper"
    app = OfflinePaperApplication(root, "favorable", pace_seconds=0.05)
    first_database = Path(str(app.status()["journal_path"]))
    app.emergency_stop()
    latched_status = app.status()
    assert latched_status["emergency_stop_latched"] is True
    assert latched_status["state"] == "STOPPED"
    assert latched_status["paper_state"] == "PAPER_STOPPED"
    assert latched_status["emergency_stop_state"] == "EMERGENCY_STOP_LATCHED"
    assert latched_status["paper_replay"]["active"] is False  # type: ignore[index]
    assert latched_status["paper_replay"]["status"] == "REPLAY_STOPPED_E_STOP_LATCHED"  # type: ignore[index]
    with pytest.raises(RuntimeOperationError, match="latched"):
        app.start()
    with pytest.raises(RuntimeOperationError, match="latched"):
        app.restart()
    event_count = len(PaperJournal.read_only_snapshot(first_database).events)
    app.close()

    reopened = OfflinePaperApplication(root, "favorable", pace_seconds=0.05)
    try:
        assert reopened.status()["emergency_stop_latched"] is True
        assert reopened.status()["emergency_stop_state"] == "EMERGENCY_STOP_LATCHED"
        assert reopened.status()["paper_replay"]["status"] == "REPLAY_STOPPED_E_STOP_LATCHED"  # type: ignore[index]
        with pytest.raises(RuntimeOperationError, match="latched"):
            reopened.start()
        with pytest.raises(RuntimeOperationError, match="latched"):
            reopened.restart()
        assert len(PaperJournal.read_only_snapshot(first_database).events) == event_count
    finally:
        reopened.close()


def test_emergency_stop_stops_fixture_without_forcing_liquidation(tmp_path: Path) -> None:
    app = OfflinePaperApplication(tmp_path / "paper", "favorable", pace_seconds=0.4)
    try:
        app.start()
        after_buy = _wait_for(app, lambda current: current["paper_replay"]["processed_quotes"] >= 1)
        database = Path(str(after_buy["journal_path"]))
        app.emergency_stop()
        stopped = app.status()
        assert stopped["state"] == "STOPPED"
        assert stopped["emergency_stop_latched"] is True
        assert stopped["paper_state"] == "PAPER_STOPPED"
        assert stopped["emergency_stop_state"] == "EMERGENCY_STOP_LATCHED"
        assert stopped["paper_replay"]["active"] is False  # type: ignore[index]
        state = PaperJournal.read_only_snapshot(database).state
        assert state is not None
        assert state.position_quantity == Decimal("1")
        events = PaperJournal.read_only_snapshot(database).events
        assert [event.event_type for event in events] == [
            "SESSION_OPENED",
            "PAPER_DECISION",
            "PAPER_BUY_OPEN",
        ]
        time.sleep(0.45)
        assert len(PaperJournal.read_only_snapshot(database).events) == len(events)
    finally:
        app.close()


def test_data_directory_cannot_resolve_inside_repository(tmp_path: Path) -> None:
    repository_root = Path(__file__).resolve().parents[1]
    with pytest.raises(ValueError, match="outside the repository"):
        OfflinePaperApplication(repository_root / "tmp-paper", "favorable")


def test_offline_app_uses_explicit_evidence_root_and_fails_missing_closed(
    tmp_path: Path,
) -> None:
    evidence_root = tmp_path / "evidence"
    evidence_root.mkdir()
    app = OfflinePaperApplication(
        tmp_path / "paper",
        "no-opportunity",
        evidence_root=evidence_root,
    )
    try:
        model = app.read_control_room()
        assert len(model["evidence"]) == 4
        assert all(
            record["availability"] == "MISSING_OR_UNAVAILABLE" for record in model["evidence"]
        )
    finally:
        app.close()


def test_offline_app_rejects_relative_evidence_root(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="must be an absolute path"):
        OfflinePaperApplication(
            tmp_path / "paper",
            "no-opportunity",
            evidence_root=Path("relative-evidence"),
        )


def test_paper_app_cli_bypasses_environment_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    import sys

    from ov1 import cli
    from ov1.config.settings import Settings

    observed: list[tuple[str, str, int, float, str | None, Decimal, bool]] = []

    def capture(
        data_dir: str,
        scenario: str,
        port: int,
        pace: float,
        evidence_root: str | None,
        initial_cash: Decimal,
        terminal: bool,
    ) -> int:
        observed.append((data_dir, scenario, port, pace, evidence_root, initial_cash, terminal))
        return 0

    def forbidden_settings(*_args: object, **_kwargs: object) -> Settings:
        raise AssertionError("offline paper app must not load .env or credential settings")

    monkeypatch.setattr(cli, "_paper_app", capture)
    monkeypatch.setattr(Settings, "from_env", classmethod(forbidden_settings))
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "ov1",
            "paper-app",
            "--scenario",
            "no-opportunity",
            "--data-dir",
            "C:\\Temp\\ov1-offline",
            "--port",
            "8766",
            "--pace-seconds",
            "1.5",
            "--evidence-root",
            "C:\\Temp\\OV1-Evidence",
            "--initial-cash-usdc",
            "100.00",
            "--terminal",
        ],
    )
    with pytest.raises(SystemExit) as exit_result:
        cli.main()
    assert exit_result.value.code == 0
    assert observed == [
        (
            "C:\\Temp\\ov1-offline",
            "no-opportunity",
            8766,
            1.5,
            "C:\\Temp\\OV1-Evidence",
            Decimal("100.00"),
            True,
        )
    ]


def test_paper_app_cli_defaults_to_100_usdc(monkeypatch: pytest.MonkeyPatch) -> None:
    import sys

    from ov1 import cli

    observed: list[Decimal] = []

    def capture(
        data_dir: str,
        scenario: str,
        port: int,
        pace: float,
        evidence_root: str | None,
        initial_cash: Decimal,
        terminal: bool,
    ) -> int:
        observed.append(initial_cash)
        assert terminal is False
        return 0

    monkeypatch.setattr(cli, "_paper_app", capture)
    monkeypatch.setattr(
        sys,
        "argv",
        ["ov1", "paper-app", "--data-dir", "C:\\Temp\\ov1-default-cash"],
    )
    with pytest.raises(SystemExit) as exit_result:
        cli.main()
    assert exit_result.value.code == 0
    assert observed == [Decimal("100.00")]


@pytest.mark.parametrize(
    ("scenario", "cash", "pnl", "fees", "actions", "fill_count", "journal_count"),
    [
        ("favorable", "100.80", "0.80", "0.20", ["BUY", "HOLD", "CLOSE"], 2, 6),
        ("adverse", "98.55", "-1.45", "0.20", ["BUY", "HOLD", "CLOSE"], 2, 6),
        ("no-opportunity", "100.00", "0", "0", ["NO_TRADE", "NO_TRADE"], 0, 3),
    ],
)
def test_terminal_cli_reconciles_all_100_usdc_fixture_scenarios(
    tmp_path: Path,
    scenario: str,
    cash: str,
    pnl: str,
    fees: str,
    actions: list[str],
    fill_count: int,
    journal_count: int,
) -> None:
    repository = Path(__file__).resolve().parents[1]
    data_dir = tmp_path / scenario
    environment = os.environ.copy()
    environment["PYTHONPATH"] = str(repository / "src")
    completed = subprocess.run(
        [
            sys.executable,
            "-m",
            "ov1.cli",
            "paper-app",
            "--terminal",
            "--scenario",
            scenario,
            "--initial-cash-usdc",
            "100.00",
            "--data-dir",
            str(data_dir),
            "--pace-seconds",
            "0.05",
        ],
        cwd=repository,
        env=environment,
        capture_output=True,
        text=True,
        timeout=20,
        check=False,
    )
    assert completed.returncode == 0, completed.stdout + completed.stderr
    records = [json.loads(line) for line in completed.stdout.splitlines() if line.strip()]
    decisions = [record for record in records if record.get("record") == "DECISION"]
    journal_records = [record for record in records if record.get("record") == "JOURNAL_EVENT"]
    account_records = [record for record in records if record.get("record") == "ACCOUNT"]
    projection_records = [
        record for record in records if record.get("record") == "BANKROLL_PROJECTION"
    ]
    risk_gate_records = [record for record in records if record.get("record") == "PAPER_RISK_GATE"]
    authorization_records = [
        record for record in records if record.get("record") == "QUANT_ENTRY_AUTHORIZATION"
    ]
    final_records = [record for record in records if record.get("record") == "FINAL"]
    assert len(final_records) == 1
    final = final_records[0]
    assert [record["action"] for record in decisions] == actions
    assert all(record["source"] == "SYNTHETIC_FIXTURE" for record in decisions)
    assert all(record["action_kind"] == "FIXTURE_ACTION" for record in decisions)
    assert all(record["fixture_action"] == record["action"] for record in decisions)
    assert all(record["quant_entry_authorization"] == "NOT_GRANTED_BY_FIXTURE" for record in decisions)
    assert len({record["identity"] for record in decisions}) == len(decisions)
    assert len(journal_records) == journal_count - len(actions)
    assert len({record["identity"] for record in journal_records}) == len(journal_records)
    fill_events = {"PAPER_BUY_OPEN", "PAPER_SELL_CLOSE"}
    assert sum(record["event_type"] in fill_events for record in journal_records) == fill_count
    assert not any(
        record["runtime_state"] == "PAPER_STOPPED"
        and record["replay_status"] == "REPLAY_STOPPED"
        and record["processed_quotes"] < record["total_quotes"]
        for record in account_records
    )
    assert final["mode"] == "OFFLINE_PAPER"
    assert final["source"] == "SYNTHETIC_FIXTURE"
    assert final["initial_cash_usdc"] == "100.00"
    assert final["cash_usdc"] == cash
    assert final["equity_usdc"] == cash
    assert final["realized_pnl_usdc"] == pnl
    assert final["fees_paid_usdc"] == fees
    assert final["position_contracts"] == "0"
    assert final["runtime_state"] == "PAPER_STOPPED"
    assert final["replay_complete"] is True
    assert final["journal_status"] == "AVAILABLE"
    assert final["journal_integrity"] == "PASS"
    assert final["live_trading_enabled"] is False
    assert final["private_execution"] == "NOT_IMPLEMENTED"
    assert final["cash_currency"] == "USDC"
    assert final["projection_status"] == "COMPLETE"
    assert final["projection_actionable"] is True
    assert final["canonical_capital_tier"] == "UNKNOWN"
    assert "no USDC/USD conversion" in final["canonical_capital_tier_reason"]
    assert final["nav_usd"] == "UNKNOWN"
    assert final["reserves_usdc"] == "UNKNOWN"
    assert final["collateral_usdc"] == "UNKNOWN"
    assert len(authorization_records) == 1
    assert authorization_records[0]["status"] == "NOT_GRANTED"

    assert len(projection_records) == journal_count
    assert len({record["event_hash"] for record in projection_records}) == len(projection_records)
    assert [record["journal_sequence"] for record in projection_records] == list(
        range(1, journal_count + 1)
    )
    projected_events = PaperJournal.read_only_projection(Path(str(final["journal_path"]))).events
    assert [record["projection_status"] for record in projection_records] == [
        "COMPLETE" if event.actionable else "PENDING" for event in projected_events
    ]
    assert [record["actionable"] for record in projection_records] == [
        event.actionable for event in projected_events
    ]
    assert len({record["run_id"] for record in projection_records}) == 1
    assert all(record["cash_currency"] == "USDC" for record in projection_records)
    assert all(record["canonical_capital_tier"] == "UNKNOWN" for record in projection_records)
    assert all(record["nav_usd"] == "UNKNOWN" for record in projection_records)
    assert risk_gate_records
    assert all(record["quant_entry_authorization"] == "NOT_GRANTED" for record in risk_gate_records)
    assert all(record["production_eligible"] is False for record in risk_gate_records)

    journal_path = Path(str(final["journal_path"]))
    snapshot = PaperJournal.read_only_snapshot(journal_path)
    assert snapshot.status == "AVAILABLE"
    assert snapshot.state is not None
    assert snapshot.state.initial_cash == Decimal("100.00")
    assert snapshot.state.cash_balance == Decimal(cash)
    assert snapshot.state.realized_pnl == Decimal(pnl)
    assert snapshot.state.cash_balance - snapshot.state.initial_cash == snapshot.state.realized_pnl
    assert snapshot.state.fees_paid == Decimal(fees)
    assert snapshot.state.position_quantity == Decimal("0")
    assert snapshot.state.last_hash == final["last_event_hash"]
    assert len(snapshot.events) == journal_count
    assert [record["event_hash"] for record in projection_records] == [
        event.event_hash for event in snapshot.events
    ]
    assert [record["cash_usdc"] for record in projection_records] == [
        format(event.state.cash_balance, "f")
        for event in PaperJournal.read_only_projection(journal_path).events
    ]
    open_projection = next(
        (record for record in projection_records if record["position_contracts"] != "0"),
        None,
    )
    if fill_count:
        assert open_projection is not None
        assert open_projection["equity_usdc"] == "UNKNOWN"
        assert open_projection["equity_reason"] == "OPEN_POSITION_HAS_NO_VALIDATED_MARK"
    decision_events = [event for event in snapshot.events if event.event_type == "PAPER_DECISION"]
    assert len(decision_events) == len(actions)
    assert all(record["decision_id"] for record in decisions)
    assert all(record["event_hash"] for record in decisions)

    runtime_store = RuntimeStore(data_dir / "runtime-safety.sqlite3")
    persisted_decisions = [
        json.loads(event["message"])
        for event in runtime_store.recent_events(limit=200)
        if event["kind"] == "PAPER_DECISION"
    ]
    current_run = [
        event for event in persisted_decisions if event["session_id"] == final["session_id"]
    ]
    assert [event["action"] for event in reversed(current_run)] == actions
    if scenario == "no-opportunity":
        assert all(record["risk_rejection_code"] == "NONE" for record in decisions)
        assert all(record["event_type"] == "SESSION_OPENED" for record in journal_records)
        assert all(record["fill"] is None for record in journal_records)


def test_terminal_mode_never_constructs_server_and_rejects_non_100_cash(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from ov1 import cli

    def forbidden_market_call(*_args: object, **_kwargs: object) -> object:
        raise AssertionError("terminal mode attempted a market-data request")

    def forbidden_network_call(*_args: object, **_kwargs: object) -> object:
        raise AssertionError("terminal mode attempted a network connection")

    def forbidden_server(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("terminal mode must not construct RuntimeControlServer")

    monkeypatch.setattr(RuntimeControlServer, "__init__", forbidden_server)
    monkeypatch.setattr(
        DeribitPublicHTTP,
        "call",
        forbidden_market_call,
    )
    monkeypatch.setattr(socket, "create_connection", forbidden_network_call)

    valid_data_dir = tmp_path / "valid-terminal"
    valid_exit_code = cli._paper_app(
        str(valid_data_dir),
        "no-opportunity",
        8766,
        0.05,
        None,
        Decimal("100.00"),
        True,
    )
    assert valid_exit_code == 0
    valid_records = [
        json.loads(line)
        for line in capsys.readouterr().out.splitlines()
        if line.strip()
    ]
    valid_final = next(record for record in valid_records if record.get("record") == "FINAL")
    assert valid_final["cash_usdc"] == "100.00"

    data_dir = tmp_path / "invalid-capital"
    exit_code = cli._paper_app(
        str(data_dir),
        "favorable",
        8766,
        0.01,
        None,
        Decimal("100.01"),
        True,
    )
    assert exit_code == 2
    assert not data_dir.exists()


def test_terminal_ctrl_c_closes_safely_and_leaves_journal_reopenable(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from ov1 import cli

    original_stream = cli._stream_terminal_paper_state
    interruption_sent = False

    def interrupt_during_stream(
        application: OfflinePaperApplication,
        observations: dict[str, object],
    ) -> dict[str, object]:
        nonlocal interruption_sent
        if not interruption_sent:
            interruption_sent = True
            raise KeyboardInterrupt
        return original_stream(application, observations)

    monkeypatch.setattr(cli, "_stream_terminal_paper_state", interrupt_during_stream)
    data_dir = tmp_path / "interrupted-terminal"
    exit_code = cli._paper_app(
        str(data_dir),
        "favorable",
        8766,
        2.0,
        None,
        Decimal("100.00"),
        True,
    )
    assert exit_code == 130
    records = [json.loads(line) for line in capsys.readouterr().out.splitlines() if line.strip()]
    final = next(record for record in records if record.get("record") == "FINAL")
    assert final["shutdown_reason"] == "CTRL_C"
    assert final["runtime_state"] == "PAPER_STOPPED"
    start = next(record for record in records if record.get("record") == "START")
    snapshot = PaperJournal.read_only_snapshot(Path(str(start["journal_path"])))
    assert snapshot.status == "AVAILABLE"
    assert snapshot.state is not None
    assert snapshot.state.cash_balance == Decimal("100.00")
    assert snapshot.state.position_quantity == Decimal("0")


def test_terminal_open_position_recovers_across_os_processes_without_duplicate_fills(
    tmp_path: Path,
) -> None:
    from ov1.domain.enums import OrderSide
    from ov1.runtime.paper_session import _make_command, synthetic_options_quote_fixture

    repository = Path(__file__).resolve().parents[1]
    data_dir = tmp_path / "recoverable-paper"
    processes: list[tuple[subprocess.Popen[str], queue.Queue[str | None], threading.Thread]] = []

    def launch(target_dir: Path) -> tuple[subprocess.Popen[str], queue.Queue[str | None], threading.Thread]:
        started = _start_terminal_process(repository, target_dir)
        processes.append(started)
        return started

    try:
        process_a, queue_a, reader_a = launch(data_dir)
        records_a: list[dict[str, object]] = []
        start_a = _await_terminal_record(
            process_a, queue_a, records_a, lambda record: record.get("record") == "START"
        )
        buy_a = _await_terminal_record(
            process_a,
            queue_a,
            records_a,
            lambda record: record.get("record") == "DECISION" and record.get("action") == "BUY",
        )
        assert start_a["recovery_status"] == "NEW_SESSION"
        run_id = str(start_a["run_id"])
        session_id = str(start_a["session_id"])
        journal_path = Path(str(start_a["journal_path"]))
        first_snapshot = PaperJournal.read_only_snapshot(journal_path)
        assert first_snapshot.status == "AVAILABLE"
        assert first_snapshot.state is not None
        assert first_snapshot.state.session_id == session_id
        assert first_snapshot.state.cash_balance == Decimal("94.90")
        assert first_snapshot.state.position_quantity == Decimal("1")
        assert first_snapshot.state.fees_paid == Decimal("0.10")
        assert first_snapshot.state.realized_pnl == Decimal("0")
        assert buy_a["decision_id"]
        process_a_buy_projection = next(
            record
            for record in records_a
            if record.get("record") == "BANKROLL_PROJECTION"
            and record.get("event_type") == "PAPER_BUY_OPEN"
        )
        assert process_a_buy_projection["run_id"] == run_id
        assert process_a_buy_projection["session_id"] == session_id
        assert process_a_buy_projection["cash_usdc"] == "94.90"
        assert process_a_buy_projection["equity_usdc"] == "UNKNOWN"
        assert process_a_buy_projection["actionable"] is True
        process_a_exit = _finish_terminal_process(
            process_a, queue_a, reader_a, records_a, terminate=True
        )

        corrupt_dir = tmp_path / "corrupt-copy"
        shutil.copytree(data_dir, corrupt_dir)
        corrupt_journal = corrupt_dir / "sessions" / run_id / "paper.sqlite3"
        with sqlite3.connect(corrupt_journal) as connection:
            triggers = connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'trigger' AND tbl_name = 'paper_events'"
            ).fetchall()
            for (trigger_name,) in triggers:
                quoted_name = str(trigger_name).replace('"', '""')
                connection.execute(f'DROP TRIGGER "{quoted_name}"')
            connection.execute("UPDATE paper_events SET event_hash = ? WHERE sequence = 2", ("0" * 64,))
        before_corrupt_attempt = sorted(path.name for path in (corrupt_dir / "sessions").iterdir())
        corrupt_process, corrupt_queue, corrupt_reader = launch(corrupt_dir)
        corrupt_records: list[dict[str, object]] = []
        blocked = _await_terminal_record(
            corrupt_process,
            corrupt_queue,
            corrupt_records,
            lambda record: record.get("record") == "RECOVERY_BLOCKED",
        )
        corrupt_exit = _finish_terminal_process(
            corrupt_process, corrupt_queue, corrupt_reader, corrupt_records, terminate=False
        )
        assert corrupt_exit == 4
        assert blocked["action"] == "NO_TRADE"
        assert "integrity" in str(blocked["reason_code"]).lower()
        assert sorted(path.name for path in (corrupt_dir / "sessions").iterdir()) == before_corrupt_attempt
        original_after_corrupt = PaperJournal.read_only_snapshot(journal_path)
        assert original_after_corrupt.status == "AVAILABLE"
        assert original_after_corrupt.state is not None
        assert original_after_corrupt.state.position_quantity == Decimal("1")

        process_b, queue_b, reader_b = launch(data_dir)
        records_b: list[dict[str, object]] = []
        start_b = _await_terminal_record(
            process_b, queue_b, records_b, lambda record: record.get("record") == "START"
        )
        assert start_b["recovery_status"] == "RESUMED"
        assert start_b["restored_quote_cursor"] == 1
        assert start_b["run_id"] == run_id
        assert start_b["session_id"] == session_id
        hold_b = _await_terminal_record(
            process_b,
            queue_b,
            records_b,
            lambda record: record.get("record") == "DECISION" and record.get("action") == "HOLD",
        )
        assert hold_b["decision_id"]
        process_b_buy_projection = next(
            record
            for record in records_b
            if record.get("record") == "BANKROLL_PROJECTION"
            and record.get("event_type") == "PAPER_BUY_OPEN"
        )
        assert process_b_buy_projection["run_id"] == run_id
        assert process_b_buy_projection["event_hash"] == process_a_buy_projection["event_hash"]
        assert process_b_buy_projection["cash_usdc"] == "94.90"
        process_b_exit = _finish_terminal_process(
            process_b, queue_b, reader_b, records_b, terminate=True
        )
        second_snapshot = PaperJournal.read_only_snapshot(journal_path)
        assert second_snapshot.status == "AVAILABLE"
        assert second_snapshot.state is not None
        assert second_snapshot.state.session_id == session_id
        assert second_snapshot.state.cash_balance == Decimal("94.90")
        assert second_snapshot.state.position_quantity == Decimal("1")
        assert second_snapshot.state.fees_paid == Decimal("0.10")
        assert second_snapshot.state.realized_pnl == Decimal("0")

        process_c, queue_c, reader_c = launch(data_dir)
        records_c: list[dict[str, object]] = []
        start_c = _await_terminal_record(
            process_c, queue_c, records_c, lambda record: record.get("record") == "START"
        )
        assert start_c["recovery_status"] == "RESUMED"
        assert start_c["restored_quote_cursor"] == 2
        assert start_c["run_id"] == run_id
        assert start_c["session_id"] == session_id
        exit_code = process_c.wait(timeout=15)
        reader_c.join(timeout=5)
        assert exit_code == 0
        while True:
            try:
                line = queue_c.get_nowait()
            except queue.Empty:
                break
            if line is None:
                continue
            try:
                record = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(record, dict):
                records_c.append(record)
        final = next(record for record in records_c if record.get("record") == "FINAL")
        final_close_projection = next(
            record
            for record in records_c
            if record.get("record") == "BANKROLL_PROJECTION"
            and record.get("event_type") == "PAPER_SELL_CLOSE"
        )
        assert final_close_projection["cash_usdc"] == "100.80"
        assert final_close_projection["position_contracts"] == "0"
        assert final_close_projection["equity_usdc"] == "100.80"
        assert final["run_id"] == run_id
        assert final["session_id"] == session_id
        assert final["recovery_status"] == "RESUMED"
        assert final["restored_quote_cursor"] == 2
        assert final["initial_cash_usdc"] == "100.00"
        assert final["cash_usdc"] == "100.80"
        assert final["fees_paid_usdc"] == "0.20"
        assert final["realized_pnl_usdc"] == "0.80"
        assert final["position_contracts"] == "0"
        assert final["equity_usdc"] == "100.80"
        assert final["journal_integrity"] == "PASS"

        final_snapshot = PaperJournal.read_only_snapshot(journal_path)
        assert final_snapshot.status == "AVAILABLE"
        assert final_snapshot.state is not None
        assert final_snapshot.state.session_id == session_id
        assert final_snapshot.state.initial_cash == Decimal("100.00")
        assert final_snapshot.state.cash_balance == Decimal("100.80")
        assert final_snapshot.state.position_quantity == Decimal("0")
        assert final_snapshot.state.fees_paid == Decimal("0.20")
        assert final_snapshot.state.realized_pnl == Decimal("0.80")
        assert len(final_snapshot.events) == 6
        assert len({event.command_id for event in final_snapshot.events}) == 6
        assert [event.sequence for event in final_snapshot.events] == list(range(1, 7))
        previous_hash = "0" * 64
        for event in final_snapshot.events:
            assert event.previous_hash == previous_hash
            previous_hash = event.event_hash
        decision_events = [
            event for event in final_snapshot.events if event.event_type == "PAPER_DECISION"
        ]
        fill_events = [
            event
            for event in final_snapshot.events
            if event.event_type in {"PAPER_BUY_OPEN", "PAPER_SELL_CLOSE"}
        ]
        assert len(decision_events) == 3
        assert len(fill_events) == 2
        assert sum(event.event_type == "PAPER_BUY_OPEN" for event in fill_events) == 1
        assert sum(event.event_type == "PAPER_SELL_CLOSE" for event in fill_events) == 1

        closing_decision = next(
            record
            for record in records_c
            if record.get("record") == "DECISION" and record.get("action") == "CLOSE"
        )
        close_quote = synthetic_options_quote_fixture(SyntheticPaperScenario.FAVORABLE)[-1]
        duplicate_command = _make_command(
            command_id=f"{session_id}-{close_quote.quote_id}-sell",
            side=OrderSide.SELL,
            price=close_quote.bid,
            occurred_at=close_quote.timestamp,
            fixture_id=final_snapshot.state.fixture_id,
        )
        duplicate = PaperJournal(journal_path).apply_synthetic_decision(
            quote_id=close_quote.quote_id,
            action="CLOSE",
            reason_code=str(closing_decision["decision_reason_code"]),
            source_identity=str(closing_decision["source_identity"]),
            occurred_at_utc=close_quote.timestamp,
            command=duplicate_command,
        )
        assert duplicate.already_applied is True
        assert duplicate.state.last_hash == final_snapshot.state.last_hash
        assert duplicate.state.cash_balance == Decimal("100.80")
        assert duplicate.state.fees_paid == Decimal("0.20")
        assert len(PaperJournal.read_only_snapshot(journal_path).events) == 6

        receipt = {
            "mission": "OV1_TERMINAL_OPEN_POSITION_RECOVERY_001",
            "test": "test_terminal_open_position_recovers_across_os_processes_without_duplicate_fills",
            "captured_at_utc": datetime.now(UTC).isoformat(timespec="microseconds").replace(
                "+00:00", "Z"
            ),
            "processes": [
                {"role": "PROCESS_A_INTERRUPTED_AFTER_BUY", "pid": process_a.pid, "exit_code": process_a_exit},
                {"role": "CORRUPT_COPY_RECOVERY_ATTEMPT", "pid": corrupt_process.pid, "exit_code": corrupt_exit},
                {"role": "PROCESS_B_INTERRUPTED_AFTER_HOLD", "pid": process_b.pid, "exit_code": process_b_exit},
                {"role": "PROCESS_C_RESUMED_TO_COMPLETION", "pid": process_c.pid, "exit_code": exit_code},
            ],
            "run_id": run_id,
            "session_id": session_id,
            "journal_path": str(journal_path),
            "journal_sha256_after_close": hashlib.sha256(journal_path.read_bytes()).hexdigest(),
            "journal_integrity": final_snapshot.status,
            "journal_events": [
                {
                    "sequence": event.sequence,
                    "event_type": event.event_type,
                    "command_id": event.command_id,
                    "previous_hash": event.previous_hash,
                    "event_hash": event.event_hash,
                }
                for event in final_snapshot.events
            ],
            "process_a_account": {
                "cash_usdc": "94.90",
                "fees_usdc": "0.10",
                "position_contracts": "1",
                "realized_pnl_usdc": "0",
            },
            "process_b_recovery": {
                "status": start_b["recovery_status"],
                "restored_quote_cursor": start_b["restored_quote_cursor"],
                "cash_usdc": "94.90",
                "fees_usdc": "0.10",
                "position_contracts": "1",
                "realized_pnl_usdc": "0",
            },
            "process_c_recovery": {
                "status": final["recovery_status"],
                "restored_quote_cursor": final["restored_quote_cursor"],
                "cash_usdc": final["cash_usdc"],
                "fees_usdc": final["fees_paid_usdc"],
                "position_contracts": final["position_contracts"],
                "realized_pnl_usdc": final["realized_pnl_usdc"],
            },
            "corrupt_copy": {
                "recovery_status": "RECOVERY_BLOCKED",
                "reason_code": blocked["reason_code"],
                "exit_code": corrupt_exit,
                "original_journal_unchanged": original_after_corrupt.state.position_quantity
                == Decimal("1"),
            },
            "duplicate_close": {
                "already_applied": duplicate.already_applied,
                "cash_usdc": format(duplicate.state.cash_balance, "f"),
                "fees_usdc": format(duplicate.state.fees_paid, "f"),
                "event_count": len(PaperJournal.read_only_snapshot(journal_path).events),
                "last_hash_unchanged": duplicate.state.last_hash == final_snapshot.state.last_hash,
            },
        }
        (tmp_path / "two-process-recovery-receipt.json").write_text(
            json.dumps(receipt, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )
    finally:
        for process, _output_queue, reader in processes:
            if process.poll() is None:
                process.terminate()
                process.wait(timeout=10)
            reader.join(timeout=5)


def test_terminal_recovery_blocks_persisted_source_identity_mismatch(
    tmp_path: Path,
) -> None:
    repository = Path(__file__).resolve().parents[1]
    data_dir = tmp_path / "source-mismatch-paper"
    processes: list[tuple[subprocess.Popen[str], queue.Queue[str | None], threading.Thread]] = []
    try:
        process_a, queue_a, reader_a = _start_terminal_process(repository, data_dir)
        processes.append((process_a, queue_a, reader_a))
        records_a: list[dict[str, object]] = []
        start = _await_terminal_record(
            process_a, queue_a, records_a, lambda record: record.get("record") == "START"
        )
        _await_terminal_record(
            process_a,
            queue_a,
            records_a,
            lambda record: record.get("record") == "DECISION" and record.get("action") == "BUY",
        )
        run_id = str(start["run_id"])
        journal_path = Path(str(start["journal_path"]))
        process_a_exit = _finish_terminal_process(
            process_a, queue_a, reader_a, records_a, terminate=True
        )
        assert process_a_exit != 0
        open_snapshot = PaperJournal.read_only_snapshot(journal_path)
        assert open_snapshot.status == "AVAILABLE"
        assert open_snapshot.state is not None
        assert open_snapshot.state.position_quantity == Decimal("1")

        safety_store = RuntimeStore(data_dir / "runtime-safety.sqlite3")
        persisted = safety_store.load_snapshot()
        assert persisted is not None
        persisted["market_data_source_identity"] = "0" * 64
        safety_store.save_snapshot(persisted)

        process_b, queue_b, reader_b = _start_terminal_process(repository, data_dir)
        processes.append((process_b, queue_b, reader_b))
        records_b: list[dict[str, object]] = []
        blocked = _await_terminal_record(
            process_b,
            queue_b,
            records_b,
            lambda record: record.get("record") == "RECOVERY_BLOCKED",
        )
        process_b_exit = _finish_terminal_process(
            process_b, queue_b, reader_b, records_b, terminate=False
        )
        assert process_b_exit == 4
        assert "source identity differs" in str(blocked["reason_code"])
        assert sorted(path.name for path in (data_dir / "sessions").iterdir()) == [run_id]
        after = PaperJournal.read_only_snapshot(journal_path)
        assert after.status == "AVAILABLE"
        assert after.state is not None
        assert after.state.session_id == open_snapshot.state.session_id
        assert after.state.cash_balance == open_snapshot.state.cash_balance
        assert after.state.position_quantity == Decimal("1")
        assert len(after.events) == len(open_snapshot.events)
    finally:
        for process, _output_queue, reader in processes:
            if process.poll() is None:
                process.terminate()
                process.wait(timeout=10)
            reader.join(timeout=5)


def test_terminal_recovers_durable_buy_and_close_before_runtime_snapshot_commit(
    tmp_path: Path,
) -> None:
    from ov1.domain.enums import OrderSide
    from ov1.runtime.paper_session import _make_command, synthetic_options_quote_fixture

    repository = Path(__file__).resolve().parents[1]
    data_dir = tmp_path / "commit-boundary-paper"
    processes: list[tuple[subprocess.Popen[str], queue.Queue[str | None], threading.Thread]] = []

    def launch(
        crash_after_action: str | None = None,
    ) -> tuple[subprocess.Popen[str], queue.Queue[str | None], threading.Thread]:
        if crash_after_action is None:
            process = _start_terminal_process(repository, data_dir, pace_seconds="0.15")
        else:
            process = _start_post_commit_crash_process(
                repository,
                data_dir,
                crash_after_action=crash_after_action,
                pace_seconds="0.15",
            )
        processes.append(process)
        return process

    def finish_and_drain(
        process: subprocess.Popen[str],
        output_queue: queue.Queue[str | None],
        reader: threading.Thread,
        records: list[dict[str, object]],
    ) -> tuple[int, list[str]]:
        exit_code = process.wait(timeout=15)
        reader.join(timeout=5)
        remaining: list[str] = []
        while True:
            try:
                line = output_queue.get_nowait()
            except queue.Empty:
                break
            if line is None:
                continue
            remaining.append(line)
            try:
                record = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(record, dict):
                records.append(record)
        return exit_code, remaining

    try:
        process_a, queue_a, reader_a = launch("BUY")
        records_a: list[dict[str, object]] = []
        start_a = _await_terminal_record(
            process_a, queue_a, records_a, lambda record: record.get("record") == "START"
        )
        exit_a, output_a = finish_and_drain(process_a, queue_a, reader_a, records_a)
        assert exit_a == 73
        assert any("INJECTED_AFTER_DURABLE_COMMIT:BUY" in line for line in output_a)
        run_id = str(start_a["run_id"])
        session_id = str(start_a["session_id"])
        journal_path = Path(str(start_a["journal_path"]))
        after_buy = PaperJournal.read_only_snapshot(journal_path)
        assert after_buy.status == "AVAILABLE"
        assert after_buy.state is not None
        assert after_buy.state.cash_balance == Decimal("94.90")
        assert after_buy.state.fees_paid == Decimal("0.10")
        assert after_buy.state.position_quantity == Decimal("1")
        assert after_buy.state.realized_pnl == Decimal("0")
        assert [event.event_type for event in after_buy.events] == [
            "SESSION_OPENED",
            "PAPER_DECISION",
            "PAPER_BUY_OPEN",
        ]
        runtime_store = RuntimeStore(data_dir / "runtime-safety.sqlite3")
        runtime_after_buy = runtime_store.recent_event_window(200)
        assert not any(
            event.get("kind") == "PAPER_DECISION"
            and '"quote_id":"entry"' in str(event.get("message", ""))
            for event in runtime_after_buy.events
        )

        process_b, queue_b, reader_b = launch("CLOSE")
        records_b: list[dict[str, object]] = []
        start_b = _await_terminal_record(
            process_b, queue_b, records_b, lambda record: record.get("record") == "START"
        )
        assert start_b["recovery_status"] == "RESUMED"
        assert start_b["restored_quote_cursor"] == 1
        assert start_b["run_id"] == run_id
        assert start_b["session_id"] == session_id
        hold_b = _await_terminal_record(
            process_b,
            queue_b,
            records_b,
            lambda record: record.get("record") == "DECISION" and record.get("action") == "HOLD",
        )
        assert hold_b["decision_id"]
        exit_b, output_b = finish_and_drain(process_b, queue_b, reader_b, records_b)
        assert exit_b == 73
        assert any("INJECTED_AFTER_DURABLE_COMMIT:CLOSE" in line for line in output_b)

        after_close = PaperJournal.read_only_snapshot(journal_path)
        assert after_close.status == "AVAILABLE"
        assert after_close.state is not None
        assert after_close.state.cash_balance == Decimal("100.80")
        assert after_close.state.fees_paid == Decimal("0.20")
        assert after_close.state.position_quantity == Decimal("0")
        assert after_close.state.realized_pnl == Decimal("0.80")
        assert [event.event_type for event in after_close.events] == [
            "SESSION_OPENED",
            "PAPER_DECISION",
            "PAPER_BUY_OPEN",
            "PAPER_DECISION",
            "PAPER_DECISION",
            "PAPER_SELL_CLOSE",
        ]
        final_hash = after_close.state.last_hash
        final_journal_sha256 = hashlib.sha256(journal_path.read_bytes()).hexdigest()
        runtime_after_close = runtime_store.recent_event_window(200)
        assert not any(
            event.get("kind") == "PAPER_DECISION"
            and '"quote_id":"target"' in str(event.get("message", ""))
            for event in runtime_after_close.events
        )
        runtime_snapshot_after_close = runtime_store.load_snapshot()
        assert runtime_snapshot_after_close is not None
        assert runtime_snapshot_after_close["state"] in {"RUNNING", "PAUSED", "STOPPING", "DEGRADED"}

        process, output_queue, reader = launch()
        recovery_records: list[dict[str, object]] = []
        start = _await_terminal_record(
            process,
            output_queue,
            recovery_records,
            lambda record: record.get("record") == "START",
        )
        assert start["recovery_status"] == "RESUMED"
        assert start["restored_quote_cursor"] == 3
        assert start["run_id"] == run_id
        assert start["session_id"] == session_id
        final = _await_terminal_record(
            process,
            output_queue,
            recovery_records,
            lambda record: record.get("record") == "FINAL",
        )
        assert final["run_id"] == run_id
        assert final["session_id"] == session_id
        assert final["replay_complete"] is True
        assert final["processed_quotes"] == 3
        assert final["cash_usdc"] == "100.80"
        assert final["fees_paid_usdc"] == "0.20"
        assert final["position_contracts"] == "0"
        assert final["realized_pnl_usdc"] == "0.80"
        recovery_exit = finish_and_drain(process, output_queue, reader, recovery_records)[0]
        assert recovery_exit == 0

        after_recovery = PaperJournal.read_only_snapshot(journal_path)
        assert after_recovery.status == "AVAILABLE"
        assert after_recovery.state is not None
        assert after_recovery.state.last_hash == final_hash
        assert hashlib.sha256(journal_path.read_bytes()).hexdigest() == final_journal_sha256
        assert len(after_recovery.events) == 6
        assert sum(event.event_type == "PAPER_BUY_OPEN" for event in after_recovery.events) == 1
        assert sum(event.event_type == "PAPER_SELL_CLOSE" for event in after_recovery.events) == 1
        assert sorted(path.name for path in (data_dir / "sessions").iterdir()) == [run_id]

        quotes = synthetic_options_quote_fixture(SyntheticPaperScenario.FAVORABLE)
        decisions = {
            record["quote_id"]: record
            for record in recovery_records
            if record.get("record") == "DECISION"
        }
        duplicate_results: list[dict[str, object]] = []
        for quote, action, side, price in (
            (quotes[0], "BUY", OrderSide.BUY, quotes[0].ask),
            (quotes[-1], "CLOSE", OrderSide.SELL, quotes[-1].bid),
        ):
            decision = decisions[quote.quote_id]
            duplicate_command = _make_command(
                command_id=(
                    f"{session_id}-{quote.quote_id}-{'buy' if action == 'BUY' else 'sell'}"
                ),
                side=side,
                price=price,
                occurred_at=quote.timestamp,
                fixture_id=after_recovery.state.fixture_id,
            )
            duplicate = PaperJournal(journal_path).apply_synthetic_decision(
                quote_id=quote.quote_id,
                action=action,
                reason_code=str(decision["decision_reason_code"]),
                source_identity=str(decision["source_identity"]),
                occurred_at_utc=quote.timestamp,
                command=duplicate_command,
            )
            assert duplicate.already_applied is True
            assert duplicate.state.last_hash == final_hash
            assert duplicate.state.cash_balance == Decimal("100.80")
            assert duplicate.state.fees_paid == Decimal("0.20")
            duplicate_results.append(
                {
                    "action": action,
                    "quote_id": quote.quote_id,
                    "already_applied": duplicate.already_applied,
                    "cash_usdc": format(duplicate.state.cash_balance, "f"),
                    "fees_usdc": format(duplicate.state.fees_paid, "f"),
                    "last_hash_unchanged": duplicate.state.last_hash == final_hash,
                }
            )
        assert hashlib.sha256(journal_path.read_bytes()).hexdigest() == final_journal_sha256
        receipt = {
            "mission": "OV1_TERMINAL_JOURNAL_COMMIT_CRASH_WINDOW_001",
            "test": "test_terminal_recovers_durable_buy_and_close_before_runtime_snapshot_commit",
            "captured_at_utc": datetime.now(UTC).isoformat(timespec="microseconds").replace(
                "+00:00", "Z"
            ),
            "injection_boundary": (
                "PaperJournal.apply_synthetic_decision returned after its SQLite commit; "
                "process exited before RuntimeSupervisor._persist_locked recorded PAPER_DECISION."
            ),
            "processes": [
                {
                    "phase": "A_AFTER_BUY_COMMIT_BEFORE_RUNTIME_SNAPSHOT",
                    "pid": process_a.pid,
                    "exit_code": exit_a,
                },
                {
                    "phase": "B_AFTER_CLOSE_COMMIT_BEFORE_RUNTIME_SNAPSHOT",
                    "pid": process_b.pid,
                    "exit_code": exit_b,
                },
                {
                    "phase": "C_RESTART_AND_RECONCILE",
                    "pid": process.pid,
                    "exit_code": recovery_exit,
                },
            ],
            "run_id": run_id,
            "session_id": session_id,
            "journal_path": str(journal_path),
            "source": "SYNTHETIC_FIXTURE",
            "live_trading_enabled": False,
            "runtime_state_at_close_crash": runtime_snapshot_after_close["state"],
            "close_runtime_event_present_at_crash": False,
            "cursor_after_restart": start["restored_quote_cursor"],
            "pre_restart_after_buy": {
                "cash_usdc": format(after_buy.state.cash_balance, "f"),
                "fees_usdc": format(after_buy.state.fees_paid, "f"),
                "position_contracts": format(after_buy.state.position_quantity, "f"),
                "realized_pnl_usdc": format(after_buy.state.realized_pnl, "f"),
            },
            "pre_restart_after_close": {
                "cash_usdc": format(after_close.state.cash_balance, "f"),
                "fees_usdc": format(after_close.state.fees_paid, "f"),
                "position_contracts": format(after_close.state.position_quantity, "f"),
                "realized_pnl_usdc": format(after_close.state.realized_pnl, "f"),
                "journal_sha256": final_journal_sha256,
            },
            "post_restart": {
                "recovery_status": start["recovery_status"],
                "cash_usdc": format(after_recovery.state.cash_balance, "f"),
                "fees_usdc": format(after_recovery.state.fees_paid, "f"),
                "position_contracts": format(after_recovery.state.position_quantity, "f"),
                "realized_pnl_usdc": format(after_recovery.state.realized_pnl, "f"),
                "journal_sha256": hashlib.sha256(journal_path.read_bytes()).hexdigest(),
                "last_event_hash": after_recovery.state.last_hash,
                "event_count": len(after_recovery.events),
            },
            "journal_events": [
                {
                    "sequence": event.sequence,
                    "event_type": event.event_type,
                    "command_id": event.command_id,
                    "previous_hash": event.previous_hash,
                    "event_hash": event.event_hash,
                }
                for event in after_recovery.events
            ],
            "duplicate_commands": duplicate_results,
        }
        (tmp_path / "journal-commit-crash-window-receipt.json").write_text(
            json.dumps(receipt, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
    finally:
        for process, _output_queue, reader in processes:
            if process.poll() is None:
                process.terminate()
                process.wait(timeout=10)
            reader.join(timeout=5)


def test_terminal_blocks_ambiguous_completed_journals_with_active_runtime_snapshot(
    tmp_path: Path,
) -> None:
    data_dir = tmp_path / "ambiguous-completed-paper"
    for _ in range(2):
        application = OfflinePaperApplication(data_dir, "favorable", pace_seconds=0.05)
        try:
            application.start()

            def replay_completed(status: dict[str, object]) -> bool:
                replay = status.get("paper_replay")
                return isinstance(replay, dict) and replay.get("complete") is True

            completed = _wait_for(
                application,
                replay_completed,
            )
            replay = completed["paper_replay"]
            assert isinstance(replay, dict)
            assert replay["processed_quotes"] == 3
        finally:
            application.close()

    sessions_root = data_dir / "sessions"
    run_directories = sorted(sessions_root.iterdir())
    assert len(run_directories) == 2
    original_hashes = {
        run_directory.name: hashlib.sha256((run_directory / "paper.sqlite3").read_bytes()).hexdigest()
        for run_directory in run_directories
    }
    runtime_store = RuntimeStore(data_dir / "runtime-safety.sqlite3")
    persisted_runtime = runtime_store.load_snapshot()
    assert persisted_runtime is not None
    persisted_runtime["state"] = "RUNNING"
    runtime_store.save_snapshot(persisted_runtime)
    with sqlite3.connect(runtime_store.path) as connection:
        connection.execute("DELETE FROM runtime_events WHERE kind = 'PAPER_DECISION'")

    with pytest.raises(
        RuntimeOperationError,
        match="RECOVERY_BLOCKED: active runtime snapshot does not identify exactly one completed paper journal",
    ):
        OfflinePaperApplication(data_dir, "favorable", pace_seconds=0.05)

    assert sorted(path.name for path in sessions_root.iterdir()) == [
        run_directory.name for run_directory in run_directories
    ]
    assert {
        run_directory.name: hashlib.sha256((run_directory / "paper.sqlite3").read_bytes()).hexdigest()
        for run_directory in run_directories
    } == original_hashes


def test_terminal_account_snapshot_marks_open_position_equity_unknown(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from ov1 import cli

    app = OfflinePaperApplication(tmp_path / "open-position", "favorable", pace_seconds=0.1)
    observations: dict[str, object] = {
        "decisions": set(),
        "journal_events": set(),
        "account_states": set(),
    }
    try:
        app.start()
        deadline = time.monotonic() + 5.0
        snapshot = PaperJournal.read_only_snapshot(Path(str(app.status()["journal_path"])))
        while (
            snapshot.state is None or snapshot.state.position_quantity == 0
        ) and time.monotonic() < deadline:
            time.sleep(0.01)
            snapshot = PaperJournal.read_only_snapshot(Path(str(app.status()["journal_path"])))
        assert snapshot.state is not None
        assert snapshot.state.position_quantity == Decimal("1")
        status = cli._stream_terminal_paper_state(app, observations)
        assert status["paper_state"] == "PAPER_RUNNING"
    finally:
        app.close()

    records = [json.loads(line) for line in capsys.readouterr().out.splitlines() if line.strip()]
    account = next(record for record in records if record.get("record") == "ACCOUNT")
    assert account["equity_usdc"] == "UNKNOWN"
    assert account["position_contracts"] == "1"
    reopened = PaperJournal.read_only_snapshot(Path(app.status()["journal_path"]))
    assert reopened.status == "AVAILABLE"
    assert reopened.state is not None
    assert reopened.state.position_quantity == Decimal("1")


def test_terminal_trace_uses_one_consistent_projection_during_concurrent_append(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from ov1 import cli

    app = OfflinePaperApplication(
        tmp_path / "concurrent-journal-trace",
        SyntheticPaperScenario.NO_OPPORTUNITY,
        pace_seconds=30.0,
    )
    app.start()
    try:
        runtime_status = app.status()
        journal_path = Path(str(runtime_status["journal_path"]))
        writer = PaperJournal(journal_path)
        initial_state = writer.state()
        timestamp = datetime.fromisoformat(
            initial_state.last_event_at_utc.replace("Z", "+00:00")
        ) + timedelta(microseconds=1)
        source_identity = str(runtime_status["paper_fixture_source_identity"])
        original_projection_reader = PaperJournal.read_only_projection
        projection_reads = 0
        captured_projection = []
        writer_errors: list[BaseException] = []

        def concurrent_append() -> None:
            try:
                writer.apply_synthetic_decision(
                    quote_id="concurrent-after-snapshot",
                    action="NO_TRADE",
                    reason_code="CONCURRENT_APPEND_REGRESSION",
                    source_identity=source_identity,
                    occurred_at_utc=timestamp,
                    command=None,
                )
            except BaseException as exc:  # surface worker-thread failures in the test thread
                writer_errors.append(exc)

        def read_then_append(database_path: Path) -> object:
            nonlocal projection_reads
            projection_reads += 1
            projection = original_projection_reader(database_path)
            captured_projection.append(projection)
            append_thread = threading.Thread(target=concurrent_append, daemon=True)
            append_thread.start()
            append_thread.join(timeout=3.0)
            assert not append_thread.is_alive(), "concurrent journal append did not finish"
            if writer_errors:
                raise writer_errors[0]
            return projection

        monkeypatch.setattr(
            PaperJournal,
            "read_only_projection",
            staticmethod(read_then_append),
        )
        monkeypatch.setattr(
            PaperJournal,
            "read_only_snapshot",
            classmethod(
                lambda cls, database_path: pytest.fail(
                    "terminal trace must not perform a second journal snapshot read"
                )
            ),
        )
        monkeypatch.setattr(
            app,
            "read_synthetic_paper_journal",
            lambda: pytest.fail("terminal trace must not perform a second journal view read"),
        )

        observations: dict[str, object] = {
            "decisions": set(),
            "journal_events": set(),
            "account_states": set(),
        }
        status = cli._stream_terminal_paper_state(app, observations)
        assert projection_reads == 1
        assert status["decision_trace"] == []
        assert len(captured_projection) == 1
        original_view = captured_projection[0]
        assert original_view.final_state is not None
        assert original_view.final_state.last_sequence == 1

        records = [
            json.loads(line)
            for line in capsys.readouterr().out.splitlines()
            if line.strip()
        ]
        journal_records = [
            record
            for record in records
            if record.get("record")
            in {"BANKROLL_PROJECTION", "PAPER_RISK_GATE", "JOURNAL_EVENT", "ACCOUNT"}
        ]
        assert journal_records
        assert all(
            record.get("journal_sequence", record.get("sequence")) == 1
            for record in journal_records
        )
        emitted_hashes = {
            record.get("event_hash")
            or record.get("journal_state_hash")
            or record.get("last_event_hash")
            for record in journal_records
        }
        assert emitted_hashes == {original_view.final_state.last_hash}
        assert not [record for record in records if record.get("record") == "DECISION"]

    finally:
        app.close()

    after_append = original_projection_reader(journal_path)
    assert after_append.final_state is not None
    assert after_append.final_state.last_sequence == 2
    assert after_append.events[-1].event_type == "PAPER_DECISION"
    assert after_append.events[-1].event_hash != captured_projection[0].final_state.last_hash
