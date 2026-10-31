from __future__ import annotations

import hashlib
import http.client
import json
import os
import sqlite3
import subprocess
import sys
import textwrap
import time
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from ov1.accounting.paper_ledger import PaperJournal
from ov1.domain.enums import OrderMode, OrderSide
from ov1.domain.models import OrderIntent
from ov1.execution.paper import (
    SYNTHETIC_FIXTURE_LABEL,
    SYNTHETIC_LONG_CALL_INSTRUMENT,
    SYNTHETIC_STRATEGY_ID,
    PaperCommand,
    PaperFill,
    PaperIntent,
)
from ov1.runtime.control_api import RuntimeControlServer
from ov1.runtime.control_room_adapter import OfflineControlRoomAdapter
from ov1.runtime.offline_paper_app import OfflinePaperApplication
from ov1.runtime.store import RuntimeEvent, RuntimeEventWindow, RuntimeStore, RuntimeStoreError


def _command(command_id: str, side: OrderSide, price: str, at: datetime) -> PaperCommand:
    intent_id = f"{command_id}:intent"
    order = OrderIntent(
        intent_id=intent_id,
        strategy_id=SYNTHETIC_STRATEGY_ID,
        instrument=SYNTHETIC_LONG_CALL_INSTRUMENT,
        side=side,
        quantity=1.0,
        mode=OrderMode.PAPER,
        created_at=at,
    )
    fill = PaperFill(
        fill_id=f"{command_id}:fill",
        intent_id=intent_id,
        fixture_id="offline-paper-v1-favorable",
        instrument=SYNTHETIC_LONG_CALL_INSTRUMENT,
        side=side,
        quantity=Decimal("1"),
        price=Decimal(price),
        fee=Decimal("0.10"),
        timestamp=at,
    )
    return PaperCommand(
        intent=PaperIntent(
            command_id=command_id,
            fixture_id="offline-paper-v1-favorable",
            order=order,
            quantity=Decimal("1"),
        ),
        fill=fill,
    )


def _next_time(journal: PaperJournal) -> datetime:
    value = journal.state().last_event_at_utc.replace("Z", "+00:00")
    return datetime.fromisoformat(value) + timedelta(microseconds=1)


def _runtime_status(session_id: str) -> dict[str, object]:
    return {
        "mode": "OFFLINE_PAPER",
        "paper_state": "PAPER_STOPPED",
        "state": "STOPPED",
        "session_id": session_id,
        "scenario": "FAVORABLE",
        "market_data_source": "SYNTHETIC_FIXTURE",
        "market_data_source_identity": "fixture-hash",
        "paper_authority": "NO_TRADE",
        "live_trading_enabled": False,
        "owner_live_authorized": False,
        "private_execution": "NOT_IMPLEMENTED",
        "emergency_stop_latched": False,
        "paper_replay": {
            "processed_quotes": 3,
            "total_quotes": 3,
            "complete": True,
            "active": False,
            "status": "REPLAY_COMPLETED",
        },
        "decision_trace": [],
        "model_evaluation": {
            "decision": "CLOSE",
            "no_trade_reason": "FIXTURE_EXIT_TARGET",
        },
    }


def _history_metadata(total: int, visible: int, limit: int = 200) -> dict[str, object]:
    return {
        "event_window_limit": limit,
        "total_event_count": total,
        "history_truncated": total > visible,
    }


def _decision_event(session_id: str, *, action: str = "NO_TRADE") -> dict[str, str]:
    return {
        "occurred_at_utc": "2026-10-22T00:00:01Z",
        "level": "INFO",
        "kind": "PAPER_DECISION",
        "message": json.dumps(
            {
                "session_id": session_id,
                "quote_id": "quote-boundary",
                "action": action,
                "reason_code": "INSUFFICIENT_PAPER_CASH_FOR_ENTRY",
                "quote_time_utc": "2026-10-22T00:00:00Z",
                "provenance": SYNTHETIC_FIXTURE_LABEL,
            }
        ),
    }


def _adapter(sessions: Path, evidence: Path) -> OfflineControlRoomAdapter:
    sessions.mkdir(parents=True, exist_ok=True)
    evidence.mkdir(parents=True, exist_ok=True)
    return OfflineControlRoomAdapter(sessions, evidence)


def _file_map(root: Path) -> dict[str, bytes]:
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in root.rglob("*")
        if path.is_file()
    }


def test_adapter_exposes_validated_run_decisions_and_exact_accounting_read_only(
    tmp_path: Path,
) -> None:
    sessions = tmp_path / "sessions"
    evidence = tmp_path / "evidence"
    run_id = "a" * 32
    database = sessions / run_id / "paper.sqlite3"
    database.parent.mkdir(parents=True)
    journal = PaperJournal(
        database,
        session_id="offline-favorable-session",
        fixture_id="offline-paper-v1-favorable",
        starting_cash=Decimal("1000.00"),
    )
    journal.apply(_command("buy", OrderSide.BUY, "5.00", _next_time(journal)))
    journal.apply(_command("sell", OrderSide.SELL, "15.00", _next_time(journal)))
    before = _file_map(tmp_path)
    decisions = [
        {
            "kind": "PAPER_DECISION",
            "occurred_at_utc": "2026-10-22T00:00:01Z",
            "message": json.dumps(
                {
                    "session_id": "offline-favorable-session",
                    "quote_id": "q-1",
                    "action": "BUY",
                    "reason_code": "ENTRY_ASK_WITHIN_FIXTURE_LIMIT",
                    "quote_time_utc": "2026-10-22T00:00:00Z",
                    "provenance": SYNTHETIC_FIXTURE_LABEL,
                }
            ),
        },
        {
            "kind": "PAPER_DECISION",
            "occurred_at_utc": "2026-10-22T00:00:02Z",
            "message": json.dumps(
                {
                    "session_id": "offline-favorable-session",
                    "quote_id": "q-2",
                    "action": "CLOSE",
                    "reason_code": "EXIT_BID_AT_FIXTURE_TARGET",
                    "quote_time_utc": "2026-10-22T00:00:02Z",
                    "provenance": SYNTHETIC_FIXTURE_LABEL,
                }
            ),
        },
    ]

    model = _adapter(sessions, evidence).read(
        _runtime_status("offline-favorable-session"), decisions
    )

    assert model["schema_version"] == "ov1.control_room.v1"
    assert model["classification"] == "SYNTHETIC_FIXTURE / NO_TRADE"
    assert model["server_state"] == "SERVER_ONLINE"
    assert model["current_run_id"] == run_id
    run = model["current_run"]
    assert run is not None
    assert run["journal_status"] == "AVAILABLE"
    assert run["provenance"] == SYNTHETIC_FIXTURE_LABEL
    assert run["event_count"] == 3
    assert run["fill_event_count"] == 2
    assert run["reject_event_count"] == 0
    assert run["accounting"] == {
        "initial_cash": "1000.00",
        "cash_balance": "1009.80",
        "position_quantity": "0",
        "cost_basis": "0",
        "realized_fixture_pnl": "9.80",
        "net_pnl_if_flat": "9.80",
        "synthetic_fees": "0.20",
        "completed_round_trips": "1",
        "canonical_capital_tier": "UNKNOWN",
        "canonical_capital_tier_reason": (
            "Canonical tiers are USD-denominated; no USDC/USD conversion is configured. "
            "No risk budget is inferred."
        ),
    }
    assert [decision["action"] for decision in run["decisions"]] == ["BUY", "CLOSE"]
    assert run["risk_decisions_status"] == "UNKNOWN_NOT_PERSISTED_SEPARATELY"
    assert _file_map(tmp_path) == before


def test_adapter_marks_absent_history_unknown_and_reads_only_fixed_receipts(
    tmp_path: Path,
) -> None:
    sessions = tmp_path / "sessions"
    evidence = tmp_path / "evidence"
    session_id = "offline-no-opportunity-session"
    database = sessions / ("b" * 32) / "paper.sqlite3"
    database.parent.mkdir(parents=True)
    PaperJournal(
        database,
        session_id=session_id,
        fixture_id="offline-paper-v1-no-opportunity",
        starting_cash=Decimal("1000.00"),
    )
    relative = (
        Path("OV1_P1A_AUTONOMOUS_OFFLINE_PAPER_LOOP")
        / "OV1_P1A_AUTONOMOUS_OFFLINE_PAPER_LOOP_EVIDENCE_RECEIPT.json"
    )
    receipt = evidence / relative
    receipt.parent.mkdir(parents=True)
    raw = json.dumps({"mission": "P1A", "result": "REPORTED_CLOSED"}).encode()
    receipt.write_bytes(raw)
    (receipt.parent / (receipt.name + ".sha256")).write_text(
        hashlib.sha256(raw).hexdigest() + "  receipt.json\n", encoding="ascii"
    )
    (evidence / "unlisted-research").mkdir()
    (evidence / "unlisted-research" / "do-not-read.json").write_text("{}", encoding="utf-8")

    model = _adapter(sessions, evidence).read(
        _runtime_status(session_id), [], event_history_metadata=_history_metadata(0, 0)
    )

    run = model["current_run"]
    assert run is not None
    assert run["decision_history_status"] == "NO_DECISIONS_RECORDED_YET"
    assert model["runtime_event_history"] == {
        "event_window_limit": 200,
        "total_event_count": 0,
        "history_truncated": False,
        "availability": "AVAILABLE",
        "counting_scope": (
            "All rows in the runtime-safety database's runtime_events table; "
            "not paper-journal events and not a per-run count."
        ),
        "completeness": "COMPLETE",
    }
    assert run["accounting"]["cash_balance"] == "1000.00"
    assert model["evidence"][0]["availability"] == "AVAILABLE"
    assert model["evidence"][0]["sidecar_status"] == "MATCH"
    assert model["evidence"][0]["recorded_result"] == "REPORTED_CLOSED"
    assert len(model["evidence"]) == 4
    assert all("unlisted-research" not in item["relative_path"] for item in model["evidence"])
    assert "market_source_rights_and_research_admission" in {
        gate["gate_id"] for gate in model["gates"]
    }
    assert (
        next(
            gate
            for gate in model["gates"]
            if gate["gate_id"] == "market_source_rights_and_research_admission"
        )["state"]
        == "UNKNOWN"
    )


@pytest.mark.parametrize("event_count", [0, 199, 200, 201, 202])
def test_runtime_event_window_counts_and_truncates_at_declared_bound(
    tmp_path: Path, event_count: int
) -> None:
    store = RuntimeStore(tmp_path / "runtime-safety.sqlite3")
    for index in range(event_count):
        store.save_snapshot(
            {"state": "STOPPED"},
            RuntimeEvent(
                occurred_at_utc=f"2026-10-22T00:{index // 60:02d}:{index % 60:02d}Z",
                level="INFO",
                kind="FIXTURE_EVENT",
                message=str(index),
            ),
        )

    window = store.recent_event_window(limit=200)

    assert window.event_window_limit == 200
    assert window.total_event_count == event_count
    assert len(window.events) == min(event_count, 200)
    assert window.history_truncated is (event_count > 200)
    assert window.metadata()["counting_scope"] == (
        "All rows in this runtime-safety database's runtime_events table; "
        "not paper-journal events and not a per-run count."
    )
    assert [event["message"] for event in window.events] == [
        str(index) for index in range(event_count - 1, max(-1, event_count - 201), -1)
    ]
    assert store.recent_events(limit=200) == window.events


@pytest.mark.parametrize(
    ("total_count", "expected_status"),
    [
        (0, "NO_DECISIONS_RECORDED_YET"),
        (199, "NO_DECISIONS_RECORDED_YET"),
        (200, "NO_DECISIONS_RECORDED_YET"),
        (201, "UNKNOWN_HISTORY_WINDOW_TRUNCATED"),
        (202, "UNKNOWN_HISTORY_WINDOW_TRUNCATED"),
    ],
)
def test_absent_decision_status_depends_on_history_completeness(
    tmp_path: Path, total_count: int, expected_status: str
) -> None:
    sessions = tmp_path / "sessions"
    session_id = "boundary-session"
    database = sessions / ("d" * 32) / "paper.sqlite3"
    database.parent.mkdir(parents=True)
    PaperJournal(
        database,
        session_id=session_id,
        fixture_id="offline-paper-v1-no-opportunity",
        starting_cash=Decimal("100.00"),
    )
    visible_count = min(total_count, 200)
    visible_events = [
        {
            "occurred_at_utc": f"2026-10-22T00:{index // 60:02d}:{index % 60:02d}Z",
            "level": "INFO",
            "kind": "HEARTBEAT",
            "message": "no decision in this event",
        }
        for index in range(visible_count)
    ]
    model = _adapter(sessions, tmp_path / "evidence").read(
        _runtime_status(session_id),
        visible_events,
        event_history_metadata=_history_metadata(total_count, visible_count),
    )

    run = model["current_run"]
    assert run is not None
    assert run["decisions"] == []
    assert run["decision_history_status"] == expected_status
    assert model["runtime_event_history"]["history_truncated"] is (total_count > 200)


def test_truncated_window_hides_old_no_trade_as_unknown_but_keeps_recent_decision(
    tmp_path: Path,
) -> None:
    sessions = tmp_path / "sessions"
    session_id = "hidden-decision-session"
    database = sessions / ("e" * 32) / "paper.sqlite3"
    database.parent.mkdir(parents=True)
    PaperJournal(
        database,
        session_id=session_id,
        fixture_id="offline-paper-v1-no-opportunity",
        starting_cash=Decimal("100.00"),
    )
    store = RuntimeStore(tmp_path / "runtime-safety.sqlite3")
    snapshot = {"state": "STOPPED"}
    for index in range(201):
        if index == 0:
            decision = json.loads(_decision_event(session_id)["message"])
            event = RuntimeEvent(
                occurred_at_utc="2026-10-22T00:00:00Z",
                level="INFO",
                kind="PAPER_DECISION",
                message=json.dumps(decision),
            )
        else:
            event = RuntimeEvent(
                occurred_at_utc=f"2026-10-22T00:{index // 60:02d}:{index % 60:02d}Z",
                level="INFO",
                kind="HEARTBEAT",
                message=str(index),
            )
        store.save_snapshot(snapshot, event)
    latest_window = store.recent_event_window(limit=200)
    model = _adapter(sessions, tmp_path / "evidence").read(
        _runtime_status(session_id),
        latest_window.events,
        event_history_metadata=latest_window.metadata(),
    )
    run = model["current_run"]
    assert run is not None
    assert run["decision_history_status"] == "UNKNOWN_HISTORY_WINDOW_TRUNCATED"
    assert run["decisions"] == []
    assert latest_window.total_event_count == 201
    assert len(latest_window.events) == 200

    decision = json.loads(_decision_event(session_id)["message"])
    store.save_snapshot(
        snapshot,
        RuntimeEvent(
            occurred_at_utc="2026-10-22T00:04:00Z",
            level="INFO",
            kind="PAPER_DECISION",
            message=json.dumps(decision),
        ),
    )
    visible_window = store.recent_event_window(limit=200)
    visible_model = _adapter(sessions, tmp_path / "evidence").read(
        _runtime_status(session_id),
        visible_window.events,
        event_history_metadata=visible_window.metadata(),
    )
    visible_run = visible_model["current_run"]
    assert visible_run is not None
    assert visible_run["decision_history_status"] == "AVAILABLE_BOUNDED_RUNTIME_EVENTS"
    assert len(visible_run["decisions"]) == 1
    assert visible_run["decisions"][0]["action"] == "NO_TRADE"
    assert visible_window.total_event_count == 202
    assert visible_window.history_truncated is True


def test_multiple_runs_do_not_convert_bounded_absence_into_no_decisions(
    tmp_path: Path,
) -> None:
    sessions = tmp_path / "sessions"
    old_session = "old-run-session"
    recent_session = "recent-run-session"
    old_database = sessions / ("f" * 32) / "paper.sqlite3"
    recent_database = sessions / ("1" * 32) / "paper.sqlite3"
    old_database.parent.mkdir(parents=True)
    recent_database.parent.mkdir(parents=True)
    PaperJournal(
        old_database,
        session_id=old_session,
        fixture_id="offline-paper-v1-no-opportunity",
        starting_cash=Decimal("100.00"),
    )
    PaperJournal(
        recent_database,
        session_id=recent_session,
        fixture_id="offline-paper-v1-no-opportunity",
        starting_cash=Decimal("100.00"),
    )
    status = _runtime_status(old_session)
    status["journal_path"] = str(old_database)
    events = [
        {
            "occurred_at_utc": f"2026-10-22T00:{index // 60:02d}:{index % 60:02d}Z",
            "level": "INFO",
            "kind": "HEARTBEAT",
            "message": str(index),
        }
        for index in range(199)
    ]
    events.append(_decision_event(recent_session))
    model = _adapter(sessions, tmp_path / "evidence").read(
        status, events, event_history_metadata=_history_metadata(202, 200)
    )

    by_session = {run["session_id"]: run for run in model["runs"]}
    assert by_session[old_session]["decision_history_status"] == (
        "UNKNOWN_HISTORY_WINDOW_TRUNCATED"
    )
    assert by_session[old_session]["decisions"] == []
    assert by_session[recent_session]["decision_history_status"] == (
        "AVAILABLE_BOUNDED_RUNTIME_EVENTS"
    )
    assert len(by_session[recent_session]["decisions"]) == 1


def test_inconsistent_history_metadata_fails_to_unknown(tmp_path: Path) -> None:
    sessions = tmp_path / "sessions"
    session_id = "inconsistent-history-session"
    database = sessions / ("2" * 32) / "paper.sqlite3"
    database.parent.mkdir(parents=True)
    PaperJournal(
        database,
        session_id=session_id,
        fixture_id="offline-paper-v1-no-opportunity",
        starting_cash=Decimal("100.00"),
    )
    model = _adapter(sessions, tmp_path / "evidence").read(
        _runtime_status(session_id),
        [],
        event_history_metadata={
            "event_window_limit": 200,
            "total_event_count": 201,
            "history_truncated": False,
        },
    )

    run = model["current_run"]
    assert run is not None
    assert run["decision_history_status"] == "UNKNOWN_HISTORY_COMPLETENESS"
    assert model["runtime_event_history"]["completeness"] == "UNKNOWN"


def test_adapter_fails_closed_for_corrupt_journal(tmp_path: Path) -> None:
    sessions = tmp_path / "sessions"
    evidence = tmp_path / "evidence"
    database = sessions / ("c" * 32) / "paper.sqlite3"
    database.parent.mkdir(parents=True)
    journal = PaperJournal(
        database,
        session_id="corrupt-session",
        fixture_id="offline-paper-v1-favorable",
        starting_cash=Decimal("1000.00"),
    )
    journal.apply(_command("buy", OrderSide.BUY, "5.00", _next_time(journal)))
    with sqlite3.connect(database) as connection:
        connection.execute("DROP TRIGGER paper_events_no_update")
        connection.execute("UPDATE paper_events SET event_hash = ? WHERE sequence = 2", ("f" * 64,))

    status = _runtime_status("corrupt-session")
    status["journal_path"] = str(database)
    model = _adapter(sessions, evidence).read(status, [])

    assert model["current_run"] is not None
    assert model["current_run"]["journal_status"] == "CORRUPT"
    assert model["current_run"]["accounting"]["cash_balance"] is None
    assert model["current_run"]["events"] == []


def test_control_room_api_and_page_are_loopback_read_only(tmp_path: Path) -> None:
    application = OfflinePaperApplication(tmp_path / "offline-data", pace_seconds=0.05)
    server = RuntimeControlServer(application, host="127.0.0.1", port=0)
    server.start_background()
    try:
        application.start()
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            status = application.status()
            replay = status["paper_replay"]
            if (
                isinstance(replay, dict)
                and replay.get("complete") is True
                and status["state"] == "STOPPED"
            ):
                break
            time.sleep(0.02)
        assert status["state"] == "STOPPED"
        assert isinstance(status["paper_replay"], dict)
        assert status["paper_replay"]["complete"] is True  # type: ignore[index]
        run_database = Path(str(application.status()["journal_path"]))
        before = _file_map(application.root)
        connection = http.client.HTTPConnection("127.0.0.1", server.port, timeout=3)
        connection.request("GET", "/api/control-room")
        response = connection.getresponse()
        payload = json.loads(response.read())
        connection.close()
        assert response.status == 200
        assert payload["schema_version"] == "ov1.control_room.v1"
        assert payload["current_run"]["accounting"]["initial_cash"] == "100.00"
        assert payload["current_run"]["accounting"]["cash_balance"] == "100.80"
        assert payload["current_run"]["accounting"]["canonical_capital_tier"] == "UNKNOWN"
        assert payload["current_run"]["accounting"]["canonical_capital_tier_reason"] == (
            "Canonical tiers are USD-denominated; no USDC/USD conversion is configured. "
            "No risk budget is inferred."
        )
        assert payload["current_run"]["provenance"] == SYNTHETIC_FIXTURE_LABEL
        assert payload["current_run"]["fill_event_count"] == 2
        assert len(payload["current_run"]["decisions"]) == 3
        assert payload["current_runtime"]["decision_history_status"] == (
            "AVAILABLE_HASH_LINKED_PAPER_JOURNAL"
        )
        assert payload["runtime_event_history"]["event_window_limit"] == 200
        assert payload["runtime_event_history"]["total_event_count"] >= 1
        assert payload["runtime_event_history"]["history_truncated"] is False
        assert "not paper-journal events" in payload["runtime_event_history"]["counting_scope"]

        connection = http.client.HTTPConnection("127.0.0.1", server.port, timeout=3)
        connection.request("GET", "/api/paper")
        paper_response = connection.getresponse()
        paper_payload = json.loads(paper_response.read())
        connection.close()
        assert paper_response.status == 200
        accounting = payload["current_run"]["accounting"]
        assert paper_payload["initial_cash_usdc"] == accounting["initial_cash"]
        assert paper_payload["cash_balance"] == payload["current_run"]["accounting"]["cash_balance"]
        assert paper_payload["realized_fixture_pnl"] == accounting["realized_fixture_pnl"]
        assert paper_payload["synthetic_fees"] == accounting["synthetic_fees"]
        assert _file_map(application.root) == before
        assert run_database.is_file()

        connection = http.client.HTTPConnection("127.0.0.1", server.port, timeout=3)
        connection.request("GET", "/control-room")
        page = connection.getresponse()
        html = page.read().decode("utf-8")
        connection.close()
        assert page.status == 200
        assert all(
            label in html
            for label in ("Control Room", "Paper Runs", "Evidence Vault", "Data &amp; Safety Gates")
        )
        assert 'fetch("/api/control-room"' in html
        assert 'method: "GET"' in html
        assert "/api/control/" not in html
        assert "https://" not in html
        assert "http://" not in html
        assert 'method: "POST"' not in html
        assert "SYNTHETIC_FIXTURE / NO_TRADE" in html
        assert "Starting cash · USDC" in html
        assert "Canonical capital tier" in html
        assert "unknown(acc.canonical_capital_tier_reason)" in html
        assert 'id="decision-history-note"' in html
        assert 'id="run-decision-history-note"' in html
        assert "Older rows may contain decisions" in html
        assert "missing decisions must remain UNKNOWN" in html
        assert _file_map(application.root) == before
    finally:
        application.stop()
        server.close()


def test_control_room_api_discloses_truncated_history_without_get_mutation(
    tmp_path: Path,
) -> None:
    root = tmp_path / "offline-data"
    evidence = tmp_path / "evidence"
    application = OfflinePaperApplication(
        root,
        "no-opportunity",
        pace_seconds=0.05,
        evidence_root=evidence,
    )
    initial_status = application.status()
    session_id = str(initial_status["session_id"])
    store = application.supervisor.store
    persisted = store.load_snapshot()
    assert persisted is not None
    decision = json.loads(_decision_event(session_id)["message"])
    store.save_snapshot(
        persisted,
        RuntimeEvent(
            occurred_at_utc="2026-10-22T00:00:01Z",
            level="INFO",
            kind="PAPER_DECISION",
            message=json.dumps(decision),
        ),
    )
    for index in range(200):
        occurred = datetime(2026, 10, 22, tzinfo=UTC) + timedelta(seconds=index + 2)
        store.save_snapshot(
            persisted,
            RuntimeEvent(
                occurred_at_utc=occurred.isoformat().replace("+00:00", "Z"),
                level="INFO",
                kind="HEARTBEAT",
                message=f"bounded filler {index}",
            ),
        )
    expected_window = store.recent_event_window(limit=200)
    assert expected_window.total_event_count == 202
    assert expected_window.history_truncated is True
    journal_path = Path(str(initial_status["journal_path"]))
    journal_before = journal_path.read_bytes()
    journal_snapshot_before = PaperJournal.read_only_snapshot(journal_path)
    runtime_snapshot_before = store.load_snapshot()
    server = RuntimeControlServer(application, host="127.0.0.1", port=0)
    server.start_background()
    try:
        connection = http.client.HTTPConnection("127.0.0.1", server.port, timeout=3)
        connection.request("GET", "/api/control-room")
        response = connection.getresponse()
        payload = json.loads(response.read())
        connection.close()
        assert response.status == 200
        history = payload["runtime_event_history"]
        assert history["event_window_limit"] == 200
        assert history["total_event_count"] == 202
        assert history["history_truncated"] is True
        assert history["completeness"] == "TRUNCATED"
        assert "per-run count" in history["counting_scope"]
        run = payload["current_run"]
        assert run is not None
        assert run["decision_history_status"] == "UNKNOWN_HISTORY_WINDOW_TRUNCATED"
        assert payload["current_runtime"]["decision_history_status"] == (
            "UNKNOWN_HISTORY_WINDOW_TRUNCATED"
        )
        assert run["decisions"] == []
        assert run["decision_history_status"] != "NO_DECISIONS_RECORDED_YET"
        assert run["accounting"]["initial_cash"] == "100.00"
        assert run["accounting"]["cash_balance"] == "100.00"
        assert run["accounting"]["position_quantity"] == "0"
        assert run["accounting"]["synthetic_fees"] == "0"
        assert run["accounting"]["realized_fixture_pnl"] == "0"

        connection = http.client.HTTPConnection("127.0.0.1", server.port, timeout=3)
        connection.request("GET", "/control-room")
        page = connection.getresponse()
        html = page.read().decode("utf-8")
        connection.close()
        assert page.status == 200
        assert "TRUNCATED — showing at most " in html
        assert "Older rows may contain decisions; an absent decision is UNKNOWN." in html

        assert store.recent_event_window(limit=200) == expected_window
        assert store.load_snapshot() == runtime_snapshot_before
        assert journal_path.read_bytes() == journal_before
        assert PaperJournal.read_only_snapshot(journal_path) == journal_snapshot_before
    finally:
        application.close()
        server.close()


def test_control_room_reports_unavailable_runtime_event_history_as_unknown(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    application = OfflinePaperApplication(
        tmp_path / "unavailable-history",
        "no-opportunity",
        pace_seconds=0.05,
        evidence_root=tmp_path / "evidence",
    )

    def unavailable_window(*, limit: int = 200) -> RuntimeEventWindow:
        raise RuntimeStoreError("test-only unavailable event history")

    monkeypatch.setattr(application.supervisor, "recent_event_window", unavailable_window)
    server = RuntimeControlServer(application, host="127.0.0.1", port=0)
    server.start_background()
    try:
        connection = http.client.HTTPConnection("127.0.0.1", server.port, timeout=3)
        connection.request("GET", "/api/control-room")
        response = connection.getresponse()
        payload = json.loads(response.read())
        connection.close()

        assert response.status == 200
        assert payload["runtime_event_history"]["availability"] == "UNAVAILABLE"
        assert payload["runtime_event_history"]["completeness"] == "UNKNOWN"
        assert payload["runtime_event_history"]["total_event_count"] is None
        assert payload["runtime_event_history"]["history_truncated"] is None
        run = payload["current_run"]
        assert run is not None
        assert run["decision_history_status"] == "UNKNOWN_HISTORY_COMPLETENESS"
        assert payload["current_runtime"]["decision_history_status"] == (
            "UNKNOWN_HISTORY_COMPLETENESS"
        )
        assert run["decisions"] == []

        connection = http.client.HTTPConnection("127.0.0.1", server.port, timeout=3)
        connection.request("GET", "/control-room")
        page = connection.getresponse()
        html = page.read().decode("utf-8")
        connection.close()
        assert page.status == 200
        assert "persisted runtime-event history could not be read" in html
        assert "a missing decision is UNKNOWN" in html
    finally:
        application.close()
        server.close()


def test_truncated_legacy_decision_history_blocks_restart_fail_closed(
    tmp_path: Path,
) -> None:
    root = tmp_path / "restart-data"
    evidence = tmp_path / "evidence"
    repository = Path(__file__).resolve().parents[1]
    env = os.environ.copy()
    existing_pythonpath = env.get("PYTHONPATH")
    env["PYTHONPATH"] = os.pathsep.join(
        part for part in (str(repository / "src"), existing_pythonpath) if part
    )
    seed_script = textwrap.dedent(
        r"""
        import hashlib
        import json
        import sys
        from datetime import datetime, timedelta, timezone
        from pathlib import Path
        from ov1.runtime.offline_paper_app import OfflinePaperApplication
        from ov1.runtime.store import RuntimeEvent

        root = Path(sys.argv[1])
        evidence = Path(sys.argv[2])
        app = OfflinePaperApplication(root, "no-opportunity", evidence_root=evidence)
        status = app.status()
        session_id = str(status["session_id"])
        store = app.supervisor.store
        persisted = store.load_snapshot()
        assert persisted is not None
        decision = {
            "session_id": session_id,
            "quote_id": "old-no-trade",
            "action": "NO_TRADE",
            "reason_code": "INSUFFICIENT_PAPER_CASH_FOR_ENTRY",
            "quote_time_utc": "2026-10-22T00:00:00Z",
            "provenance": "SYNTHETIC_FIXTURE",
        }
        start = datetime(2026, 10, 22, tzinfo=timezone.utc)
        store.save_snapshot(persisted, RuntimeEvent(
            (start + timedelta(seconds=1)).isoformat().replace("+00:00", "Z"),
            "INFO", "PAPER_DECISION", json.dumps(decision)))
        for index in range(200):
            occurred = (start + timedelta(seconds=index + 2)).isoformat().replace("+00:00", "Z")
            store.save_snapshot(persisted, RuntimeEvent(
                occurred, "INFO", "HEARTBEAT", f"filler {index}"))
        journal = Path(str(status["journal_path"]))
        app.close()
        print(json.dumps({
            "session_id": session_id,
            "journal_path": str(journal),
            "journal_sha256": hashlib.sha256(journal.read_bytes()).hexdigest(),
            "event_count": store.recent_event_window(200).total_event_count,
        }))
        """
    )
    seeded = subprocess.run(
        [sys.executable, "-c", seed_script, str(root), str(evidence)],
        cwd=repository,
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
    )
    seed_result = json.loads(seeded.stdout.strip().splitlines()[-1])
    assert seed_result["event_count"] == 202

    read_script = textwrap.dedent(
        r"""
        import hashlib
        import json
        import sys
        from pathlib import Path
        from ov1.runtime.offline_paper_app import OfflinePaperApplication
        from ov1.runtime.supervisor import RuntimeOperationError

        root = Path(sys.argv[1])
        evidence = Path(sys.argv[2])
        journal = Path(sys.argv[4])
        try:
            app = OfflinePaperApplication(root, "no-opportunity", evidence_root=evidence)
        except RuntimeOperationError as exc:
            print(json.dumps({
                "recovery_status": "RECOVERY_BLOCKED",
                "reason": str(exc),
                "journal_sha256": hashlib.sha256(journal.read_bytes()).hexdigest(),
            }))
            raise SystemExit(0)
        try:
            print(json.dumps({"recovery_status": "UNEXPECTEDLY_RESUMED"}))
        finally:
            app.close()
        """
    )
    read_back = subprocess.run(
        [
            sys.executable,
            "-c",
            read_script,
            str(root),
            str(evidence),
            str(seed_result["session_id"]),
            str(seed_result["journal_path"]),
        ],
        cwd=repository,
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
    )
    result = json.loads(read_back.stdout.strip().splitlines()[-1])
    assert result["recovery_status"] == "RECOVERY_BLOCKED"
    assert "truncated runtime history" in result["reason"]
    assert result["journal_sha256"] == seed_result["journal_sha256"]


def test_control_room_fails_closed_when_adapter_is_not_available(tmp_path: Path) -> None:
    class NoAdapterTarget:
        pass

    server = RuntimeControlServer(NoAdapterTarget(), host="127.0.0.1", port=0)  # type: ignore[arg-type]
    server.start_background()

    def request(path: str) -> tuple[int, bytes]:
        connection = http.client.HTTPConnection("127.0.0.1", server.port, timeout=3)
        connection.request("GET", path)
        response = connection.getresponse()
        result = response.status, response.read()
        connection.close()
        return result

    try:
        status, body = request("/api/control-room")
        assert status == 503
        assert json.loads(body)["status"] == "UNAVAILABLE"
        status, body = request("/control-room")
        assert status == 200
        html = body.decode("utf-8")
        assert "SYNTHETIC_FIXTURE / NO_TRADE" in html
        assert 'fetch("/api/control-room"' in html
    finally:
        server.close()
