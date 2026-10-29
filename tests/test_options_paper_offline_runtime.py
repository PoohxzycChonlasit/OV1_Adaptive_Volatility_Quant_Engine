"""Process/CLI acceptance tests for the offline-only USDT options runtime."""
from __future__ import annotations

import json
import hashlib
import os
import socket
import subprocess
import sys
import time
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from ov1.runtime.options_paper_offline import (
    RuntimeIntegrityError,
    StateDirectoryLock,
    inspect_state,
    request_stop,
    run_fixture,
)

D = Decimal
T0 = datetime(2026, 10, 28, 0, 0, tzinfo=UTC)
ROOT = Path(__file__).resolve().parents[1]
TERMINALS = tuple(map(D, ("80000", "82500", "82751.45", "83000", "84000")))
DAILY_NAVS = tuple(map(D, ("97.4320", "97.4320", "99.9465", "102.4320", "112.4320")))


def _iso(value: datetime) -> str:
    return value.isoformat().replace("+00:00", "Z")


def _candidate(
    decision: datetime,
    *,
    cycle_id: str,
    ask: str = "235",
    observed: datetime | None = None,
    max_age_seconds: int = 120,
    fee_classification: str | None = "DAILY_FEE_EXEMPT",
    provenance: str = "CONTROLLED_OFFLINE_FIXTURE",
    quote_currency: str = "USDT",
    quantity: str = "0.01",
    capacity: str = "0.01",
) -> dict[str, object]:
    expiry = decision + timedelta(hours=25)
    ticker_date = expiry.strftime("%d%b%y").upper()
    instrument = f"BTC-{ticker_date}-82500-C-USDT"
    observed = observed or decision - timedelta(seconds=30)
    return {
        "cycle_id": cycle_id,
        "decision_at_utc": _iso(decision),
        "contract": {
            "instrument_id": instrument,
            "underlying": "BTC",
            "option_type": "CALL",
            "strike": "82500",
            "quantity_unit": "BTC",
            "minimum_quantity": "0.01",
            "quantity_increment": "0.01",
            "price_tick": "5",
            "quote_currency": quote_currency,
            "settlement_currency": "USDT",
            "premium_unit": "USDT_PER_BTC",
            "fee_currency": "USDT",
            "fee_classification": fee_classification,
            "expiry_at_utc": _iso(expiry),
            "expiry_is_test_assumption": True,
            "fixture_contract_available": True,
            "is_long": True,
            "uses_borrowing": False,
        },
        "quantity_btc": quantity,
        "quote": {
            "instrument_id": instrument,
            "recorded_ask": ask,
            "fee_reference_index": "56000",
            "price_unit": "USDT_PER_BTC",
            "fixture_capacity_btc": capacity,
            "provenance": provenance,
            "source_observed_at_utc": _iso(observed),
            "decision_at_utc": _iso(decision),
            "max_quote_age_seconds": max_age_seconds,
            "source_timestamp_is_test_clock": True,
            "displayed_bid": None,
        },
    }


def _decision(
    event_id: str,
    when: datetime,
    *,
    candidate: dict[str, object] | None = None,
    cycle_id: str | None = None,
    reason: str = "NO_OPPORTUNITY",
) -> dict[str, object]:
    row: dict[str, object] = {
        "record_type": "EVENT",
        "event_id": event_id,
        "event_type": "DECISION",
        "event_time_utc": _iso(when),
        "available_at_utc": _iso(when),
    }
    if candidate is None:
        row.update({"action": "NO_TRADE", "reason": reason})
    else:
        row.update({"action": "LONG_CALL", "candidate": candidate})
        if cycle_id is not None:
            row["cycle_id"] = cycle_id
    return row


def _settlement(event_id: str, cycle_id: str, expiry: datetime, terminal: str) -> dict[str, object]:
    return {
        "record_type": "EVENT",
        "event_id": event_id,
        "event_type": "SETTLEMENT",
        "event_time_utc": _iso(expiry),
        "available_at_utc": _iso(expiry),
        "cycle_id": cycle_id,
        "terminal_index_usdt_per_btc": terminal,
    }


def _write_fixture(path: Path, events: list[dict[str, object]], *, fixture_id: str = "test-fixture") -> Path:
    header = {
        "record_type": "HEADER",
        "schema_version": "ov1.options.paper.fixture.v1",
        "fixture_id": fixture_id,
        "provenance": "CONTROLLED_OFFLINE_FIXTURE",
        "currency": "USDT",
        "initial_cash": "100.0000",
        "risk_fraction": "0.05",
        "network_allowed": False,
        "orders_allowed": False,
    }
    body = [header, *events]
    path.write_text(
        "".join(json.dumps(row, sort_keys=True, separators=(",", ":")) + "\n" for row in body),
        encoding="utf-8",
        newline="\n",
    )
    return path


def _one_cycle(terminal: Decimal, *, fee_classification: str = "DAILY_FEE_EXEMPT") -> list[dict[str, object]]:
    decision = T0
    candidate = _candidate(decision, cycle_id="cycle-001", fee_classification=fee_classification)
    expiry = datetime.fromisoformat(str(candidate["contract"]["expiry_at_utc"]).replace("Z", "+00:00"))
    return [
        _decision("decision-001", decision, candidate=candidate, cycle_id="cycle-001"),
        _settlement("settlement-001", "cycle-001", expiry, str(terminal)),
    ]


def _independent_daily_nav(terminal: Decimal) -> Decimal:
    """Independent Decimal cash-flow oracle; does not call OV1 payoff code."""
    quantity = D("0.01")
    strike = D("82500")
    fill = D("240")
    entry_fee = D("0.1680")
    intrinsic = max(terminal - strike, D("0"))
    return D("100.0000") - (quantity * fill + entry_fee) + quantity * intrinsic


def _independent_non_daily_nav(terminal: Decimal) -> Decimal:
    quantity = D("0.01")
    strike = D("82500")
    entry_debit = D("2.5680")
    intrinsic_per_btc = max(terminal - strike, D("0"))
    gross = quantity * intrinsic_per_btc
    base_delivery_fee = terminal * D("0.00015") * quantity
    capped_delivery_fee = intrinsic_per_btc * D("0.125") * quantity
    settlement_fee = min(base_delivery_fee, capped_delivery_fee) if gross > 0 else D("0")
    return D("100.0000") - entry_debit + gross - settlement_fee


def test_process_runtime_multicycle_soak_uses_current_nav_and_reconciles(tmp_path: Path) -> None:
    d0 = T0
    d1 = d0 + timedelta(hours=1)
    d2 = d0 + timedelta(hours=2)
    exp1 = d2 + timedelta(hours=25)
    d2_open = d2 + timedelta(hours=1)
    d3 = exp1 + timedelta(hours=1)
    exp2 = d3 + timedelta(hours=26)
    d4 = exp2 + timedelta(hours=1)
    exp3 = d4 + timedelta(hours=25)
    events = [
        _decision("no-op-0", d0),
        _decision("stale-reject", d1, candidate=_candidate(
            d1, cycle_id="cycle-stale", observed=d1 - timedelta(hours=2), max_age_seconds=60,
        ), cycle_id="cycle-stale"),
        _decision("entry-1", d2, candidate=_candidate(d2, cycle_id="cycle-001"), cycle_id="cycle-001"),
        _decision("blocked-open-nav", d2_open, candidate=_candidate(d2_open, cycle_id="cycle-open"), cycle_id="cycle-open"),
        _settlement("settle-1", "cycle-001", exp1, "80000"),
        _decision("lower-nav-risk-reject", d3, candidate=_candidate(d3, cycle_id="cycle-low-nav", ask="465"), cycle_id="cycle-low-nav"),
        _decision("entry-2", d3 + timedelta(hours=1), candidate=_candidate(d3 + timedelta(hours=1), cycle_id="cycle-002"), cycle_id="cycle-002"),
        _settlement("settle-2", "cycle-002", exp2, "84000"),
        _decision("entry-3", d4, candidate=_candidate(d4, cycle_id="cycle-003", ask="465"), cycle_id="cycle-003"),
        _settlement("settle-3", "cycle-003", exp3, "82500"),
    ]
    fixture = _write_fixture(tmp_path / "soak.jsonl", events, fixture_id="80h-multicycle")
    result = run_fixture(fixture, tmp_path / "state")
    assert result["status"] == "COMPLETED"
    assert result["simulated_hours"] == "80.0"
    assert result["initial_cash"] == "100.0000"
    assert Decimal(result["ending_cash"]) == D("104.9960")
    assert Decimal(result["current_nav"]) == D("104.9960")
    assert result["active_position"] is None
    assert result["approved_entries"] == 3
    assert result["risk_rejections"] == 3
    assert result["no_trade_decisions"] == 2
    assert result["settlements"] == 3
    assert result["network_attempts"] == 0
    assert result["order_attempts"] == 0
    cycles = {row["cycle_id"]: row for row in result["cycles"]}
    assert Decimal(cycles["cycle-002"]["risk_budget"]) == D("4.871600")
    assert Decimal(cycles["cycle-low-nav"]["risk_load"]) == D("4.9180")
    assert cycles["cycle-low-nav"]["reason"] == "RISK_CAP_EXCEEDED"
    assert Decimal(cycles["cycle-003"]["risk_budget"]) == D("5.493200")
    assert Decimal(cycles["cycle-003"]["risk_load"]) == D("4.9180")
    assert cycles["cycle-003"]["status"] == "POSITION_CLOSED"
    decisions = {row["event_id"]: row for row in result["decisions"]}
    assert decisions["no-op-0"]["reason"] == "NO_OPPORTUNITY"
    assert decisions["stale-reject"]["reason"] == "STALE_QUOTE_FIXTURE"
    assert decisions["blocked-open-nav"]["reason"] == "CURRENT_NAV_UNKNOWN"


@pytest.mark.parametrize("terminal,expected", list(zip(TERMINALS, DAILY_NAVS, strict=True)))
def test_cli_lifecycle_daily_fee_exempt_matches_independent_decimal_oracle(
    tmp_path: Path, terminal: Decimal, expected: Decimal
) -> None:
    fixture = _write_fixture(tmp_path / "one.jsonl", _one_cycle(terminal))
    result = run_fixture(fixture, tmp_path / f"state-{terminal}")
    independent = _independent_daily_nav(terminal)
    assert independent == expected
    assert Decimal(result["ending_cash"]) == expected
    assert result["settlements"] == 1


def test_nondaily_conditional_delivery_fee_is_charged_once(tmp_path: Path) -> None:
    fixture = _write_fixture(
        tmp_path / "non-daily.jsonl",
        _one_cycle(D("83000"), fee_classification="NON_DAILY_CONDITIONAL"),
    )
    result = run_fixture(fixture, tmp_path / "state")
    independent = _independent_non_daily_nav(D("83000"))
    assert independent == D("102.3075")
    assert Decimal(result["ending_cash"]) == independent
    assert Decimal(result["fees_paid"]) == D("0.2925000")
    assert result["network_attempts"] == 0


def test_duplicate_decision_and_settlement_events_are_exactly_once(tmp_path: Path) -> None:
    events = _one_cycle(D("83000"))
    events.insert(1, dict(events[0]))
    events.append(dict(events[-1]))
    fixture = _write_fixture(tmp_path / "duplicates.jsonl", events)
    result = run_fixture(fixture, tmp_path / "state")
    assert Decimal(result["ending_cash"]) == D("102.4320")
    assert result["approved_entries"] == 1
    assert result["settlements"] == 1
    assert result["duplicate_events_ignored"] == 2


def test_conflicting_duplicate_event_id_halts(tmp_path: Path) -> None:
    event = _decision("same-id", T0)
    altered = dict(event, reason="DIFFERENT_REASON")
    fixture = _write_fixture(tmp_path / "conflict.jsonl", [event, altered])
    with pytest.raises(RuntimeIntegrityError, match="conflicting duplicate"):
        run_fixture(fixture, tmp_path / "state")


def test_reused_cycle_id_cannot_create_second_entry(tmp_path: Path) -> None:
    events = _one_cycle(D("83000"))
    expiry = datetime.fromisoformat(str(_candidate(T0 + timedelta(hours=26), cycle_id="cycle-001")["contract"]["expiry_at_utc"]).replace("Z", "+00:00"))
    events.append(_decision(
        "decision-duplicate-cycle", expiry, candidate=_candidate(expiry, cycle_id="cycle-001"), cycle_id="cycle-001",
    ))
    fixture = _write_fixture(tmp_path / "duplicate-cycle.jsonl", events)
    result = run_fixture(fixture, tmp_path / "state")
    assert Decimal(result["ending_cash"]) == D("102.4320")
    assert result["approved_entries"] == 1
    assert len(result["cycles"]) == 1
    runtime_rows = [json.loads(line) for line in (tmp_path / "state" / "runtime_events.jsonl").read_text().splitlines()]
    duplicate = next(row for row in runtime_rows if row["event_id"] == "complete:decision-duplicate-cycle")
    assert duplicate["payload"]["outcome"] == "RISK_REJECTED"
    assert duplicate["payload"]["reason"] == "CYCLE_ALREADY_CLAIMED"


def test_future_or_unadmitted_candidate_fails_closed(tmp_path: Path) -> None:
    future = _candidate(T0, cycle_id="future", observed=T0 + timedelta(seconds=1))
    fixture = _write_fixture(tmp_path / "future.jsonl", [_decision("future", T0, candidate=future, cycle_id="future")])
    result = run_fixture(fixture, tmp_path / "future-state")
    assert result["approved_entries"] == 0
    assert result["risk_rejections"] == 1
    empirical = _candidate(T0, cycle_id="empirical", provenance="UNADMITTED_EMPIRICAL")
    fixture2 = _write_fixture(tmp_path / "empirical.jsonl", [_decision("empirical", T0, candidate=empirical, cycle_id="empirical")])
    result2 = run_fixture(fixture2, tmp_path / "empirical-state")
    assert result2["approved_entries"] == 0
    assert result2["cycles"][0]["reason"] == "SOURCE_ADMISSION_REQUIRED"


def test_early_settlement_and_misordered_events_are_rejected(tmp_path: Path) -> None:
    events = _one_cycle(D("83000"))
    settlement = dict(events[-1])
    settlement["event_time_utc"] = _iso(T0 + timedelta(hours=24))
    settlement["available_at_utc"] = settlement["event_time_utc"]
    fixture = _write_fixture(tmp_path / "early.jsonl", [events[0], settlement])
    with pytest.raises(RuntimeIntegrityError, match="before expiry"):
        run_fixture(fixture, tmp_path / "state")


def test_socket_guard_records_zero_network_attempts(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    attempts: list[str] = []

    def denied(*_args: object, **_kwargs: object) -> None:
        attempts.append("socket")
        raise AssertionError("network attempt from offline runtime")

    monkeypatch.setattr(socket.socket, "connect", denied)
    monkeypatch.setattr(socket.socket, "connect_ex", denied)
    monkeypatch.setattr(socket, "create_connection", denied)
    fixture = _write_fixture(tmp_path / "no-network.jsonl", [_decision("no-op", T0)])
    result = run_fixture(fixture, tmp_path / "state")
    assert attempts == []
    assert result["network_attempts"] == 0


def test_runtime_refuses_a_second_writer(tmp_path: Path) -> None:
    state = tmp_path / "state"
    state.mkdir()
    with StateDirectoryLock(state):
        with pytest.raises(RuntimeError, match="writer lock"):
            with StateDirectoryLock(state):
                pass


def test_runtime_refuses_a_competing_process_writer(tmp_path: Path) -> None:
    state = tmp_path / "state"
    script = (
        "from pathlib import Path; from ov1.runtime.options_paper_offline import StateDirectoryLock; "
        "StateDirectoryLock(Path(r'" + str(state) + "')).__enter__()"
    )
    env = dict(os.environ)
    env["PYTHONPATH"] = str(ROOT / "src")
    with StateDirectoryLock(state):
        result = subprocess.run([sys.executable, "-c", script], env=env, capture_output=True, text=True, check=False)
    assert result.returncode != 0
    assert "writer lock" in result.stderr


def test_runtime_rejects_truncated_journal_before_append(tmp_path: Path) -> None:
    fixture = _write_fixture(tmp_path / "one.jsonl", _one_cycle(D("83000")))
    state = tmp_path / "state"
    run_fixture(fixture, state)
    journal = state / "cycles" / "cycle-001.jsonl"
    journal.write_bytes(journal.read_bytes().rstrip(b"\n"))
    with pytest.raises(RuntimeIntegrityError, match="terminal newline"):
        run_fixture(fixture, state, resume=True)


def test_fixture_mutation_after_run_is_not_resumed(tmp_path: Path) -> None:
    fixture = _write_fixture(tmp_path / "one.jsonl", _one_cycle(D("83000")))
    state = tmp_path / "state"
    run_fixture(fixture, state)
    fixture.write_text(fixture.read_text(encoding="utf-8") + "\n", encoding="utf-8")
    with pytest.raises(RuntimeIntegrityError, match="fixture hash mismatch"):
        run_fixture(fixture, state, resume=True)


def test_process_restart_after_durable_entry_does_not_double_debit(tmp_path: Path) -> None:
    fixture = _write_fixture(tmp_path / "one.jsonl", _one_cycle(D("83000")))
    state = tmp_path / "state"
    script = (
        "import os,sys; from pathlib import Path; "
        "from ov1.runtime.options_paper_offline import run_fixture; "
        "hook=lambda point,context: os._exit(86) if point=='after_entry_debit' else None; "
        "run_fixture(Path(sys.argv[1]),Path(sys.argv[2]),fault_hook=hook)"
    )
    env = dict(os.environ)
    env["PYTHONPATH"] = str(ROOT / "src")
    crashed = subprocess.run([sys.executable, "-c", script, str(fixture), str(state)], env=env, check=False)
    assert crashed.returncode == 86
    completed = run_fixture(fixture, state, resume=True)
    assert Decimal(completed["ending_cash"]) == D("102.4320")
    assert completed["approved_entries"] == 1
    assert completed["settlements"] == 1


def test_stop_after_unacknowledged_entry_reconciles_from_durable_journal(tmp_path: Path) -> None:
    decision = T0 + timedelta(hours=1)
    candidate = _candidate(decision, cycle_id="cycle-001")
    expiry = datetime.fromisoformat(str(candidate["contract"]["expiry_at_utc"]).replace("Z", "+00:00"))
    fixture = _write_fixture(tmp_path / "one.jsonl", [
        _decision("prior-no-trade", T0),
        _decision("decision-001", decision, candidate=candidate, cycle_id="cycle-001"),
        _settlement("settlement-001", "cycle-001", expiry, "83000"),
    ])
    state = tmp_path / "state"
    script = (
        "import os,sys; from pathlib import Path; "
        "from ov1.runtime.options_paper_offline import run_fixture; "
        "hook=lambda point,context: os._exit(86) if point=='after_entry_debit' else None; "
        "run_fixture(Path(sys.argv[1]),Path(sys.argv[2]),fault_hook=hook)"
    )
    env = dict(os.environ)
    env["PYTHONPATH"] = str(ROOT / "src")
    crashed = subprocess.run(
        [sys.executable, "-c", script, str(fixture), str(state)], env=env, check=False,
    )
    assert crashed.returncode == 86
    inspected_pending = inspect_state(state)
    assert Decimal(inspected_pending["latest_account"]["cash"]) == D("97.4320")
    assert inspected_pending["latest_account"]["known_nav"] is None
    assert inspected_pending["latest_account"]["position_quantity_btc"] == "0.01"
    request_stop(state)

    halted = run_fixture(fixture, state, resume=True)

    assert halted["status"] == "HALTED"
    assert Decimal(halted["ending_cash"]) == D("97.4320")
    assert halted["current_nav"] is None
    assert halted["active_position"]["cycle_id"] == "cycle-001"
    assert halted["active_position"]["state"] == "SIMULATED_ENTRY"
    assert Decimal(halted["active_position"]["quantity_btc"]) == D("0.01")
    assert Decimal(halted["active_position"]["risk_reservation"]) == D("2.6180")
    assert halted["settlements"] == 0
    assert halted["network_attempts"] == halted["order_attempts"] == 0
    rows = [json.loads(line) for line in (state / "runtime_events.jsonl").read_text().splitlines()]
    halt = [row for row in rows if row["event_type"] == "RUN_HALTED"]
    assert len(halt) == 1
    assert Decimal(halt[0]["payload"]["account"]["cash"]) == D("97.4320")
    inspected = inspect_state(state)
    assert inspected["latest_account"] == halt[0]["payload"]["account"]
    assert inspected["latest_account"]["known_nav"] is None
    assert inspected["latest_account"]["position_quantity_btc"] == "0.01"
    journal = state / "cycles" / "cycle-001.jsonl"
    journal_types = [json.loads(line)["event_type"] for line in journal.read_text().splitlines()]
    assert journal_types.count("SIMULATED_ENTRY") == 1
    assert journal_types.count("SIMULATED_SETTLEMENT") == 0


def _leave_durable_precheck(fixture: Path, state: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from ov1.accounting.usdt_paper_journal import JournalState, UsdtPaperJournal

    original = UsdtPaperJournal.record_risk_approved

    def interrupt_after_precheck(self: UsdtPaperJournal, payload: dict[str, object]):
        if self.snapshot.status is JournalState.PRECHECK:
            raise OSError("controlled interruption after durable PRECHECK")
        return original(self, payload)

    with monkeypatch.context() as scoped:
        scoped.setattr(UsdtPaperJournal, "record_risk_approved", interrupt_after_precheck)
        with pytest.raises(OSError, match="controlled interruption"):
            run_fixture(fixture, state)


def _leave_durable_rejection(fixture: Path, state: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from ov1.accounting.usdt_paper_journal import UsdtPaperJournal

    original = UsdtPaperJournal.record_precheck_rejected

    def interrupt_after_rejection(self: UsdtPaperJournal, payload: dict[str, object]):
        result = original(self, payload)
        if self.snapshot.status.value == "PRECHECK_REJECTED":
            raise OSError("controlled interruption after durable rejection")
        return result

    with monkeypatch.context() as scoped:
        scoped.setattr(UsdtPaperJournal, "record_precheck_rejected", interrupt_after_rejection)
        with pytest.raises(OSError, match="controlled interruption"):
            run_fixture(fixture, state)


def test_precheck_recovery_completes_once_when_not_halted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from ov1.accounting.usdt_paper_journal import JournalState, UsdtPaperJournal
    from ov1.risk.usdt_paper_authority import MoneyCurrency

    fixture = _write_fixture(tmp_path / "one.jsonl", _one_cycle(D("83000")))
    state = tmp_path / "state"
    _leave_durable_precheck(fixture, state, monkeypatch)
    journal_path = state / "cycles" / "cycle-001.jsonl"
    assert UsdtPaperJournal.from_jsonl(
        journal_path.read_text(), expected_currency=MoneyCurrency.USDT,
    ).snapshot.status is JournalState.PRECHECK

    resumed = run_fixture(fixture, state, resume=True)

    assert resumed["status"] == "COMPLETED"
    assert Decimal(resumed["ending_cash"]) == D("102.4320")
    assert resumed["approved_entries"] == resumed["settlements"] == 1
    assert resumed["network_attempts"] == resumed["order_attempts"] == 0
    assert resumed["decisions"][0]["risk_decision_status"] == "APPROVED"
    assert resumed["decisions"][0]["risk_decision_id"]


def test_recovered_precheck_rejection_retains_risk_decision_identity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    when = T0
    stale = _candidate(
        when, cycle_id="cycle-stale", observed=when-timedelta(hours=2), max_age_seconds=60,
    )
    fixture = _write_fixture(
        tmp_path / "stale.jsonl",
        [_decision("stale-decision", when, candidate=stale, cycle_id="cycle-stale")],
    )
    state = tmp_path / "state"
    _leave_durable_rejection(fixture, state, monkeypatch)

    resumed = run_fixture(fixture, state, resume=True)

    assert resumed["status"] == "COMPLETED"
    assert resumed["risk_rejections"] == 1
    assert resumed["approved_entries"] == resumed["settlements"] == 0
    decision = resumed["decisions"][0]
    assert decision["outcome"] == "RISK_REJECTED"
    assert decision["reason"] == "STALE_QUOTE_FIXTURE"
    assert decision["risk_decision_status"] == "REJECTED"
    assert decision["risk_decision_id"]


def test_halt_lock_wins_during_precheck_recovery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    fixture = _write_fixture(tmp_path / "one.jsonl", _one_cycle(D("83000")))
    state = tmp_path / "state"
    _leave_durable_precheck(fixture, state, monkeypatch)
    ready = tmp_path / "precheck-ready.flag"
    release = tmp_path / "precheck-release.flag"
    script = (
        "import json,sys,time; from pathlib import Path; "
        "from ov1.runtime.options_paper_offline import run_fixture; "
        "def_hook=None\n"
        "def hook(point,context):\n"
        "  if point=='before_precheck_recovery_lock':\n"
        "    Path(sys.argv[3]).write_text('ready'); deadline=time.monotonic()+10\n"
        "    while not Path(sys.argv[4]).exists():\n"
        "      if time.monotonic()>deadline: raise RuntimeError('barrier timeout')\n"
        "      time.sleep(.01)\n"
        "print(json.dumps(run_fixture(Path(sys.argv[1]),Path(sys.argv[2]),resume=True,fault_hook=hook)))"
    )
    env = dict(os.environ)
    env["PYTHONPATH"] = str(ROOT / "src")
    process = subprocess.Popen(
        [sys.executable, "-c", script, str(fixture), str(state), str(ready), str(release)],
        env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    )
    try:
        deadline = time.monotonic() + 10
        while not ready.exists() and time.monotonic() < deadline:
            time.sleep(.01)
        assert ready.exists(), "runner did not reach the PRECHECK recovery barrier"
        request_stop(state)
        release.write_text("release")
        stdout, stderr = process.communicate(timeout=15)
    finally:
        if process.poll() is None:
            release.write_text("release")
            process.kill()
            process.communicate(timeout=5)
    assert process.returncode == 0, stderr
    result = json.loads(stdout.strip().splitlines()[-1])
    assert result["status"] == "HALTED"
    assert result["approved_entries"] == 0
    assert result["settlements"] == 0
    assert result["active_position"] is None
    assert Decimal(result["ending_cash"]) == D("100.0000")
    journal = state / "cycles" / "cycle-001.jsonl"
    journal_types = [json.loads(line)["event_type"] for line in journal.read_text().splitlines()]
    assert journal_types.count("PRECHECK") == 1
    assert "RISK_APPROVED" not in journal_types
    assert "SIMULATED_ENTRY" not in journal_types
    assert "SIMULATED_SETTLEMENT" not in journal_types


def test_process_restart_after_settlement_credit_does_not_double_credit(tmp_path: Path) -> None:
    fixture = _write_fixture(tmp_path / "one.jsonl", _one_cycle(D("83000")))
    state = tmp_path / "state"
    script = (
        "import os,sys; from pathlib import Path; "
        "from ov1.runtime.options_paper_offline import run_fixture; "
        "hook=lambda point,context: os._exit(87) if point=='after_settlement_credit' else None; "
        "run_fixture(Path(sys.argv[1]),Path(sys.argv[2]),fault_hook=hook)"
    )
    env = dict(os.environ)
    env["PYTHONPATH"] = str(ROOT / "src")
    crashed = subprocess.run([sys.executable, "-c", script, str(fixture), str(state)], env=env, check=False)
    assert crashed.returncode == 87
    completed = run_fixture(fixture, state, resume=True)
    assert Decimal(completed["ending_cash"]) == D("102.4320")
    assert completed["settlements"] == 1


@pytest.mark.parametrize(
    "fault_point,exit_code",
    [
        ("before_risk_decision", 91),
        ("after_risk_approval_before_entry", 92),
        ("after_entry_debit", 93),
        ("after_position_open_before_ack", 94),
        ("before_settlement", 95),
        ("after_settlement_credit", 96),
        ("after_close_before_ack", 97),
        ("before_shutdown", 98),
    ],
)
def test_process_restart_recovers_each_durable_crash_boundary(
    tmp_path: Path, fault_point: str, exit_code: int,
) -> None:
    fixture = _write_fixture(tmp_path / "one.jsonl", _one_cycle(D("83000")))
    state = tmp_path / "state"
    script = (
        "import os,sys; from pathlib import Path; "
        "from ov1.runtime.options_paper_offline import run_fixture; "
        f"hook=lambda point,context: os._exit({exit_code}) if point=={fault_point!r} else None; "
        "run_fixture(Path(sys.argv[1]),Path(sys.argv[2]),fault_hook=hook)"
    )
    env = dict(os.environ)
    env["PYTHONPATH"] = str(ROOT / "src")
    crashed = subprocess.run([sys.executable, "-c", script, str(fixture), str(state)], env=env, check=False)
    assert crashed.returncode == exit_code, crashed.stderr
    resumed = run_fixture(fixture, state, resume=True)
    assert resumed["status"] == "COMPLETED"
    assert Decimal(resumed["ending_cash"]) == D("102.4320")
    assert resumed["approved_entries"] == 1
    assert resumed["settlements"] == 1
    assert resumed["network_attempts"] == resumed["order_attempts"] == 0
    decision = resumed["decisions"][0]
    assert decision["risk_decision_status"] == "APPROVED"
    assert decision["risk_decision_id"]


def test_crash_during_completed_event_replay_is_idempotent(tmp_path: Path) -> None:
    fixture = _write_fixture(tmp_path / "one.jsonl", _one_cycle(D("83000")))
    state = tmp_path / "state"
    paused = run_fixture(fixture, state, max_events=1)
    assert paused["status"] == "PAUSED"
    script = (
        "import os,sys; from pathlib import Path; "
        "from ov1.runtime.options_paper_offline import run_fixture; "
        "hook=lambda point,context: os._exit(99) if point=='during_replay' else None; "
        "run_fixture(Path(sys.argv[1]),Path(sys.argv[2]),resume=True,fault_hook=hook)"
    )
    env = dict(os.environ)
    env["PYTHONPATH"] = str(ROOT / "src")
    crashed = subprocess.run([sys.executable, "-c", script, str(fixture), str(state)], env=env, check=False)
    assert crashed.returncode == 99
    resumed = run_fixture(fixture, state, resume=True)
    assert resumed["status"] == "COMPLETED"
    assert Decimal(resumed["ending_cash"]) == D("102.4320")
    assert resumed["settlements"] == 1


def test_disk_full_before_entry_append_rolls_back_and_resumes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from pathlib import Path as PathType

    fixture = _write_fixture(tmp_path / "one.jsonl", _one_cycle(D("83000")))
    state = tmp_path / "state"
    real_open = PathType.open
    appends = 0

    def fail_entry_append(path: Path, mode: str = "r", *args: object, **kwargs: object):
        nonlocal appends
        if path.name == "cycle-001.jsonl" and mode == "a":
            appends += 1
            if appends == 4:
                raise OSError("simulated disk full")
        return real_open(path, mode, *args, **kwargs)

    monkeypatch.setattr(PathType, "open", fail_entry_append)
    with pytest.raises(OSError, match="disk full"):
        run_fixture(fixture, state)
    monkeypatch.setattr(PathType, "open", real_open)
    resumed = run_fixture(fixture, state, resume=True)
    assert resumed["status"] == "COMPLETED"
    assert Decimal(resumed["ending_cash"]) == D("102.4320")
    assert resumed["approved_entries"] == resumed["settlements"] == 1


def test_operator_stop_persists_halt_and_prevents_new_risk(tmp_path: Path) -> None:
    fixture = _write_fixture(
        tmp_path / "one.jsonl",
        [_decision("no-trade-before-stop", T0), *_one_cycle(D("83000"))],
    )
    state = tmp_path / "state"
    paused = run_fixture(fixture, state, max_events=1)
    assert paused["status"] == "PAUSED"
    request_stop(state)
    halted = run_fixture(fixture, state, resume=True)
    assert halted["status"] == "HALTED"
    assert halted["approved_entries"] == 0
    rows = [json.loads(line) for line in (state / "runtime_events.jsonl").read_text().splitlines()]
    halt = [row for row in rows if row["event_type"] == "RUN_HALTED"]
    assert len(halt) == 1
    assert halt[0]["payload"]["account"]["active_cycle_id"] is None
    assert Decimal(halt[0]["payload"]["account"]["cash"]) == D("100.0000")
    inspected = inspect_state(state)
    assert inspected["network_attempts"] == inspected["order_attempts"] == 0


def test_operator_stop_preserves_open_exposure_and_does_not_flatten(tmp_path: Path) -> None:
    fixture = _write_fixture(tmp_path / "one.jsonl", _one_cycle(D("83000")))
    state = tmp_path / "state"
    partial = run_fixture(fixture, state, max_events=1)
    assert partial["status"] == "PAUSED"
    assert partial["active_position"]["state"] == "POSITION_OPEN"
    request_stop(state)
    halted = run_fixture(fixture, state, resume=True)
    assert halted["status"] == "HALTED"
    assert halted["active_position"]["state"] == "POSITION_OPEN"
    assert Decimal(halted["active_position"]["risk_reservation"]) == D("2.6180")
    assert halted["settlements"] == 0
    rows = [json.loads(line) for line in (state / "runtime_events.jsonl").read_text().splitlines()]
    halt = [row for row in rows if row["event_type"] == "RUN_HALTED"]
    assert len(halt) == 1
    assert halt[0]["payload"]["account"]["active_cycle_id"] == "cycle-001"
    assert Decimal(halt[0]["payload"]["account"]["cash"]) == D("97.4320")


def test_clock_regression_and_corrupted_journal_checkpoint_fail_closed(tmp_path: Path) -> None:
    events = [_decision("later", T0 + timedelta(hours=2)), _decision("regressed", T0 + timedelta(hours=1))]
    fixture = _write_fixture(tmp_path / "clock.jsonl", events)
    with pytest.raises(RuntimeIntegrityError, match="out of event-time order"):
        run_fixture(fixture, tmp_path / "clock-state")

    clean_fixture = _write_fixture(tmp_path / "clean.jsonl", _one_cycle(D("83000")))
    state = tmp_path / "journal-state"
    run_fixture(clean_fixture, state)
    journal = state / "cycles" / "cycle-001.jsonl"
    raw = journal.read_bytes()
    journal.write_bytes(raw.replace(b"\"82500\"", b"\"82501\"", 1))
    with pytest.raises(RuntimeIntegrityError, match="does not replay|failed replay"):
        run_fixture(clean_fixture, state, resume=True)


def test_missing_pinned_payoff_dependency_fails_before_events(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import ov1.runtime.options_paper_offline as runtime_module

    fixture = _write_fixture(tmp_path / "one.jsonl", [_decision("no-op", T0)])
    state = tmp_path / "state"
    monkeypatch.setattr(runtime_module, "PAYOFF_V2_PATH", tmp_path / "missing-payoff-v2.py")
    with pytest.raises(RuntimeIntegrityError, match="required pinned module is missing"):
        run_fixture(fixture, state)
    assert not (state / "run_manifest.json").exists()
    assert not (state / "runtime_events.jsonl").exists()


def test_changed_or_missing_risk_policy_checkpoint_blocks_resume(tmp_path: Path) -> None:
    fixture = _write_fixture(tmp_path / "one.jsonl", [_decision("no-op", T0)])
    state = tmp_path / "state"
    run_fixture(fixture, state)
    manifest_path = state / "run_manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["policy_sha256"] = "0" * 64
    unsigned = {key: value for key, value in manifest.items() if key != "payload_sha256"}
    manifest["payload_sha256"] = hashlib.sha256(
        json.dumps(unsigned, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("utf-8")
    ).hexdigest()
    manifest_path.write_text(
        json.dumps(manifest, sort_keys=True, separators=(",", ":")) + "\n", encoding="utf-8",
    )
    with pytest.raises(RuntimeIntegrityError, match="runtime code, policy, or fixture identity changed"):
        run_fixture(fixture, state, resume=True)


def test_source_admission_header_cannot_be_changed_to_market_data(tmp_path: Path) -> None:
    fixture = _write_fixture(tmp_path / "one.jsonl", [_decision("no-op", T0)])
    rows = fixture.read_text(encoding="utf-8").splitlines()
    header = json.loads(rows[0])
    header["provenance"] = "PUBLIC_MARKET_DATA"
    rows[0] = json.dumps(header, sort_keys=True, separators=(",", ":"))
    fixture.write_text("\n".join(rows) + "\n", encoding="utf-8")
    with pytest.raises(RuntimeIntegrityError, match="source admission is blocked"):
        run_fixture(fixture, tmp_path / "state")


def test_missing_or_non_boolean_borrowing_flag_is_not_assumed_false(tmp_path: Path) -> None:
    fixture = _write_fixture(
        tmp_path / "missing-borrowing.jsonl",
        [_decision("missing-borrowing", T0, candidate=_candidate(T0, cycle_id="missing-flag"), cycle_id="missing-flag")],
    )
    rows = fixture.read_text(encoding="utf-8").splitlines()
    event = json.loads(rows[1])
    event["candidate"]["contract"].pop("uses_borrowing")
    rows[1] = json.dumps(event, sort_keys=True, separators=(",", ":"))
    fixture.write_text("\n".join(rows) + "\n", encoding="utf-8")
    state = tmp_path / "missing-state"
    with pytest.raises(RuntimeIntegrityError, match="contract metadata schema mismatch"):
        run_fixture(fixture, state)
    assert not list((state / "cycles").glob("*.jsonl"))

    candidate = _candidate(T0, cycle_id="string-false")
    candidate["contract"]["uses_borrowing"] = "false"  # type: ignore[index]
    fixture2 = _write_fixture(
        tmp_path / "string-false.jsonl",
        [_decision("string-false", T0, candidate=candidate, cycle_id="string-false")],
    )
    with pytest.raises(RuntimeIntegrityError, match="must be an explicit boolean"):
        run_fixture(fixture2, tmp_path / "string-false-state")


def test_writer_lock_symlink_cannot_modify_external_target(tmp_path: Path) -> None:
    fixture = _write_fixture(tmp_path / "one.jsonl", [_decision("no-op", T0)])
    state = tmp_path / "state"
    state.mkdir()
    external = tmp_path / "outside-lock-target.bin"
    external.write_bytes(b"")
    try:
        os.symlink(external, state / ".writer.lock")
    except (OSError, NotImplementedError) as exc:
        pytest.skip(f"symbolic links are unavailable in this environment: {exc}")
    before = external.read_bytes()
    with pytest.raises(RuntimeIntegrityError, match="symlink or reparse point"):
        run_fixture(fixture, state)
    assert external.read_bytes() == before


def test_writer_lock_hardlink_cannot_modify_external_target(tmp_path: Path) -> None:
    fixture = _write_fixture(tmp_path / "one.jsonl", [_decision("no-op", T0)])
    state = tmp_path / "state"
    state.mkdir()
    external = tmp_path / "outside-lock-hardlink-target.bin"
    external.write_bytes(b"")
    try:
        os.link(external, state / ".writer.lock")
    except (OSError, NotImplementedError) as exc:
        pytest.skip(f"hard links are unavailable in this environment: {exc}")
    before = external.read_bytes()
    with pytest.raises(RuntimeIntegrityError, match="multiple hard links"):
        run_fixture(fixture, state)
    assert external.read_bytes() == before


def test_cycles_reparse_point_guard_rejects_marked_directory(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fixture = _write_fixture(tmp_path / "one.jsonl", [_decision("no-op", T0)])
    state = tmp_path / "state"
    state.mkdir()
    cycles = state / "cycles"
    cycles.mkdir()
    outside = tmp_path / "outside-cycles"
    outside.mkdir()
    import ov1.runtime.options_paper_offline as runtime_module

    real_detection = runtime_module._is_reparse_point
    monkeypatch.setattr(
        runtime_module,
        "_is_reparse_point",
        lambda path: Path(path) == cycles or real_detection(Path(path)),
    )
    with pytest.raises(RuntimeIntegrityError, match="symlink or reparse point"):
        run_fixture(fixture, state)
    assert list(outside.iterdir()) == []
    assert list(cycles.iterdir()) == []


def test_stop_request_wins_race_before_new_risk_admission(tmp_path: Path) -> None:
    fixture = _write_fixture(tmp_path / "one.jsonl", _one_cycle(D("83000")))
    state = tmp_path / "state"
    ready = tmp_path / "runner-ready.flag"
    release = tmp_path / "runner-release.flag"
    script = (
        "import json,sys,time\nfrom pathlib import Path\n"
        "from ov1.runtime.options_paper_offline import run_fixture\n"
        "def hook(point,context):\n"
        "  if point=='after_halt_check_before_event':\n"
        "    Path(sys.argv[3]).write_text('ready');\n"
        "    deadline=time.monotonic()+10\n"
        "    while not Path(sys.argv[4]).exists():\n"
        "      if time.monotonic()>deadline: raise RuntimeError('barrier timeout')\n"
        "      time.sleep(.01)\n"
        "print(json.dumps(run_fixture(Path(sys.argv[1]),Path(sys.argv[2]),fault_hook=hook)))"
    )
    env = dict(os.environ)
    env["PYTHONPATH"] = str(ROOT / "src")
    process = subprocess.Popen(
        [sys.executable, "-c", script, str(fixture), str(state), str(ready), str(release)],
        env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    )
    try:
        deadline = time.monotonic() + 10
        while not ready.exists() and time.monotonic() < deadline:
            time.sleep(.01)
        assert ready.exists(), "runner did not reach the controlled stop race barrier"
        request_stop(state)
        release.write_text("release")
        stdout, stderr = process.communicate(timeout=15)
    finally:
        if process.poll() is None:
            release.write_text("release")
            process.kill()
            process.communicate(timeout=5)
    assert process.returncode == 0, stderr
    result = json.loads(stdout.strip().splitlines()[-1])
    assert result["status"] == "HALTED"
    assert result["approved_entries"] == 0
    assert result["settlements"] == 0
    assert result["decisions"][0]["outcome"] == "HALTED_NO_RISK"
    journal = state / "cycles" / "cycle-001.jsonl"
    journal_types = [json.loads(line)["event_type"] for line in journal.read_text().splitlines()]
    assert "RISK_APPROVED" not in journal_types
    assert "SIMULATED_ENTRY" not in journal_types


def test_completed_replay_is_byte_stable_and_does_not_duplicate_money_movement(tmp_path: Path) -> None:
    fixture = _write_fixture(tmp_path / "one.jsonl", _one_cycle(D("83000")))
    state = tmp_path / "state"
    first = run_fixture(fixture, state)
    event_hash_before = first["runtime_event_log_sha256"]
    second = run_fixture(fixture, state, resume=True)
    assert second["status"] == "COMPLETED"
    assert Decimal(second["ending_cash"]) == D("102.4320")
    assert second["runtime_event_log_sha256"] == event_hash_before
    assert second["approved_entries"] == second["settlements"] == 1


@pytest.mark.parametrize(
    "mutate,expected_reason",
    [
        (lambda c: c.update(quote_currency="USDC"), "QUOTE_CURRENCY_MISMATCH"),
        (lambda c: c.update(quantity="0.015"), "INVALID_QUANTITY_INCREMENT"),
        (lambda c: c.update(ask="236"), "INVALID_PRICE_TICK"),
        (lambda c: c.update(capacity="0.005"), "INSUFFICIENT_DISPLAYED_SIZE"),
        (lambda c: c.update(fee_classification=None), "UNKNOWN_FEE_CLASSIFICATION"),
        (lambda c: c.update(ask="475"), "RISK_CAP_EXCEEDED"),
        (lambda c: c.update(ask="10000"), "INSUFFICIENT_AVAILABLE_CASH"),
    ],
)
def test_actual_risk_authority_rejects_ineligible_candidate(
    tmp_path: Path, mutate: object, expected_reason: str,
) -> None:
    candidate = _candidate(T0, cycle_id="reject-case")
    contract = candidate["contract"]
    quote = candidate["quote"]
    assert isinstance(contract, dict) and isinstance(quote, dict)
    values = {"quote_currency": contract.get("quote_currency"), "quantity": candidate.get("quantity_btc"),
              "ask": quote.get("recorded_ask"), "capacity": quote.get("fixture_capacity_btc"),
              "fee_classification": contract.get("fee_classification")}
    mutate(values)  # type: ignore[operator]
    contract["quote_currency"] = values["quote_currency"]
    candidate["quantity_btc"] = values["quantity"]
    quote["recorded_ask"] = values["ask"]
    quote["fixture_capacity_btc"] = values["capacity"]
    contract["fee_classification"] = values["fee_classification"]
    fixture = _write_fixture(tmp_path / "reject.jsonl", [_decision("reject", T0, candidate=candidate, cycle_id="reject-case")])
    result = run_fixture(fixture, tmp_path / "state")
    assert result["approved_entries"] == 0
    assert result["risk_rejections"] == 1
    assert result["ending_cash"] == "100.0000"
    assert result["cycles"][0]["reason"] == expected_reason


def test_event_with_terminal_outcome_leakage_is_rejected(tmp_path: Path) -> None:
    event = _decision("leak", T0)
    event["terminal_index_usdt_per_btc"] = "90000"
    fixture = _write_fixture(tmp_path / "leak.jsonl", [event])
    with pytest.raises(RuntimeIntegrityError, match="schema mismatch"):
        run_fixture(fixture, tmp_path / "state")


def test_cli_has_mandatory_offline_flags_and_inspect_command(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    from ov1.runtime.options_paper_offline import main

    fixture = _write_fixture(tmp_path / "one.jsonl", _one_cycle(D("83000")))
    state = tmp_path / "state"
    assert main(["run", "--fixture", str(fixture), "--state-dir", str(state)]) == 2
    first = capsys.readouterr()
    assert "--no-network" in first.err or "--no-network" in first.out
    assert main(["run", "--fixture", str(fixture), "--state-dir", str(state), "--no-network", "--no-orders"]) == 0
    assert main(["inspect", "--state-dir", str(state), "--no-network", "--no-orders"]) == 0
    inspected = capsys.readouterr().out
    assert "COMPLETED" in inspected
    assert "RISK_APPROVED" in inspected
