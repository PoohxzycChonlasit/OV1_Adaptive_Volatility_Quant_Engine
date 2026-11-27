from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from ov1.accounting.paper_ledger import (
    PaperJournal,
    PaperJournalIntegrityError,
    PaperJournalProjectionStatus,
    PaperOptionExpiry,
    PaperProjectionTransitionStatus,
)
from ov1.domain.enums import OrderMode, OrderSide
from ov1.domain.models import OrderIntent
from ov1.execution.paper import (
    SYNTHETIC_FIXTURE_LABEL,
    SYNTHETIC_LONG_CALL_INSTRUMENT,
    SYNTHETIC_STRATEGY_ID,
    PaperCommand,
    PaperFill,
    PaperIntent,
    SyntheticBtcUsdcOptionContract,
)
from ov1.risk.bankroll import Currency, RiskCapitalState, synthetic_quantity_granularity
from ov1.risk.money_management import FinalFractionState
from ov1.risk.paper_entry_gate import (
    PaperEntryRiskInputs,
    PaperGateStatus,
    evaluate_paper_action_gate,
)
from ov1.settlement.linear_usdc import make_completed_synthetic_twap


D = Decimal
FIXTURE_ID = "projection-fixture-v1"
SESSION_ID = "projection-session-v1"
CONTRACT_ID = "BTC_USDC-01JAN30-100000-C"
EXPIRY = datetime(2030, 1, 1, 8, 0, tzinfo=UTC)
SOURCE_IDENTITY = hashlib.sha256(b"projection-source-v1").hexdigest()
BUY_TIME = datetime(2027, 1, 1, 9, 0, tzinfo=UTC)
CLOSE_TIME = datetime(2027, 1, 1, 9, 5, tzinfo=UTC)


def _journal(path: Path) -> PaperJournal:
    return PaperJournal(
        path,
        session_id=SESSION_ID,
        fixture_id=FIXTURE_ID,
        starting_cash=D("100.00"),
    )


def _command(
    journal: PaperJournal,
    *,
    action: str,
    timestamp: datetime,
    price: Decimal,
    fee: Decimal,
) -> PaperCommand:
    state = journal.state()
    quantity = D("0.01") if action == "BUY" else state.position_quantity
    side = OrderSide.BUY if action == "BUY" else OrderSide.SELL
    command_id = f"projection-{action.lower()}-{timestamp.minute}"
    intent_id = f"{command_id}:intent"
    contract = SyntheticBtcUsdcOptionContract(
        option_id=CONTRACT_ID,
        option_type="call",
        strike_usdc_per_btc=D("100000"),
        expiry_utc=EXPIRY,
    )
    order = OrderIntent(
        intent_id=intent_id,
        strategy_id=SYNTHETIC_STRATEGY_ID,
        instrument=SYNTHETIC_LONG_CALL_INSTRUMENT,
        side=side,
        quantity=float(quantity),
        mode=OrderMode.PAPER,
        created_at=timestamp,
    )
    intent = PaperIntent(
        command_id=command_id,
        fixture_id=FIXTURE_ID,
        order=order,
        quantity=quantity,
        option_contract=contract,
    )
    fill = PaperFill(
        fill_id=f"{command_id}:fill",
        intent_id=intent_id,
        fixture_id=FIXTURE_ID,
        instrument=SYNTHETIC_LONG_CALL_INSTRUMENT,
        side=side,
        quantity=quantity,
        price=price,
        fee=fee,
        timestamp=timestamp,
    )
    return PaperCommand(intent=intent, fill=fill)


def _apply_decision(journal: PaperJournal, *, action: str, timestamp: datetime) -> None:
    command = _command(
        journal,
        action=action,
        timestamp=timestamp,
        price=D("100") if action == "BUY" else D("150"),
        fee=D("0.125"),
    )
    journal.apply_synthetic_decision(
        quote_id=f"projection-{action.lower()}-{timestamp.minute}",
        action=action,
        reason_code="SYNTHETIC_TEST_DECISION",
        source_identity=SOURCE_IDENTITY,
        occurred_at_utc=timestamp,
        command=command,
    )


def _sqlite_fingerprint(path: Path) -> dict[str, str]:
    return {
        file.name: hashlib.sha256(file.read_bytes()).hexdigest()
        for file in (path, Path(f"{path}-wal"), Path(f"{path}-shm"))
        if file.exists()
    }


def _append_pending_buy_decision_for_test(journal: PaperJournal) -> None:
    state = journal.state()
    quote_id = "injected-pending-buy"
    command_id = journal.paper_decision_command_id(state.session_id, quote_id)
    payload: dict[str, object] = {
        "action": "BUY",
        "fill_command_id": "injected-pending-buy-fill",
        "fixture_id": state.fixture_id,
        "provenance": SYNTHETIC_FIXTURE_LABEL,
        "quote_id": quote_id,
        "reason_code": "SYNTHETIC_TEST_PENDING",
        "source_identity": SOURCE_IDENTITY,
    }
    with journal._connect() as connection:
        connection.execute("BEGIN IMMEDIATE")
        journal._append_record(
            connection,
            session_id=state.session_id,
            command_id=command_id,
            event_type="PAPER_DECISION",
            occurred_at_utc=BUY_TIME,
            payload=payload,
            previous_hash=state.last_hash,
            sequence=state.last_sequence + 1,
        )
        connection.execute("COMMIT")


def _append_existing_event_as_tail(
    destination: PaperJournal,
    source_event_sequence: int,
    source_path: Path,
) -> None:
    source_event = PaperJournal.read_only_snapshot(source_path).events[source_event_sequence - 1]
    payload = json.loads(source_event.payload_json)
    state = destination.state()
    with destination._connect() as connection:
        connection.execute("BEGIN IMMEDIATE")
        destination._append_record(
            connection,
            session_id=source_event.session_id,
            command_id=source_event.command_id,
            event_type=source_event.event_type,
            occurred_at_utc=EXPIRY,
            payload=payload,
            previous_hash=state.last_hash,
            sequence=state.last_sequence + 1,
        )
        connection.execute("COMMIT")


def _append_broken_hash_link_for_test(journal: PaperJournal) -> None:
    state = journal.state()
    with journal._connect() as connection:
        connection.execute("BEGIN IMMEDIATE")
        journal._append_record(
            connection,
            session_id=state.session_id,
            command_id="injected-broken-hash-link",
            event_type="NO_TRADE",
            occurred_at_utc=BUY_TIME,
            payload={},
            previous_hash="f" * 64,
            sequence=state.last_sequence + 1,
        )
        connection.execute("COMMIT")


def test_event_projection_reuses_reducer_and_reconciles_each_cash_transition(
    tmp_path: Path,
) -> None:
    path = tmp_path / "event-projection.sqlite3"
    journal = _journal(path)
    _apply_decision(journal, action="BUY", timestamp=BUY_TIME)
    _apply_decision(journal, action="CLOSE", timestamp=CLOSE_TIME)
    before = _sqlite_fingerprint(path)

    projection = PaperJournal.read_only_projection(path)

    assert projection.status is PaperJournalProjectionStatus.AVAILABLE
    assert projection.actionable is True
    assert [item.event_type for item in projection.events] == [
        "SESSION_OPENED",
        "PAPER_DECISION",
        "PAPER_BUY_OPEN",
        "PAPER_DECISION",
        "PAPER_SELL_CLOSE",
    ]
    assert [item.state.cash_balance for item in projection.events] == [
        D("100.00"),
        D("100.00"),
        D("98.875"),
        D("98.875"),
        D("100.250"),
    ]
    assert projection.events[1].transition_status is PaperProjectionTransitionStatus.PENDING
    assert projection.events[1].actionable is False
    assert projection.events[1].non_actionable_reason == "DECISION_REQUIRES_EXACT_FILL"
    assert projection.events[2].transition_status is PaperProjectionTransitionStatus.COMPLETE
    assert projection.events[2].state.position_quantity == D("0.01")
    assert projection.events[2].state.equity_usdc is None
    assert projection.events[3].transition_status is PaperProjectionTransitionStatus.PENDING
    assert projection.events[4].transition_status is PaperProjectionTransitionStatus.COMPLETE
    assert all(item.source_identity == SOURCE_IDENTITY for item in projection.events[1:])
    assert all(
        item.state.last_sequence == item.sequence and item.state.last_hash == item.event_hash
        for item in projection.events
    )
    final = projection.final_state
    assert final is not None
    assert final.initial_cash == D("100.00")
    assert final.cash_balance == D("100.250")
    assert final.position_quantity == 0
    assert final.fees_paid == D("0.250")
    assert final.realized_pnl == D("0.250")
    assert final.equity_usdc == D("100.250")
    assert _sqlite_fingerprint(path) == before

    reopened = PaperJournal(path)
    recovered = PaperJournal.read_only_projection(path)
    assert reopened.state() == final
    assert recovered.events == projection.events

    repo_root = Path(__file__).resolve().parents[1]
    environment = os.environ.copy()
    source_path = str(repo_root / "src")
    environment["PYTHONPATH"] = os.pathsep.join(
        part for part in (source_path, environment.get("PYTHONPATH", "")) if part
    )
    readback = subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "import json, sys; from pathlib import Path; "
                "from ov1.accounting.paper_ledger import PaperJournal; "
                "p=PaperJournal.read_only_projection(Path(sys.argv[1])); "
                "s=p.final_state; "
                "print(json.dumps({'status':p.status.value,'session_id':s.session_id,"
                "'cash':str(s.cash_balance),'position':str(s.position_quantity),"
                "'fees':str(s.fees_paid),'realized_pnl':str(s.realized_pnl),"
                "'sequence':s.last_sequence,'last_hash':s.last_hash,"
                "'events':[(e.sequence,e.command_id,e.event_hash,e.source_identity) "
                "for e in p.events]}))"
            ),
            str(path),
        ],
        check=False,
        capture_output=True,
        text=True,
        timeout=10,
        env=environment,
    )
    assert readback.returncode == 0, readback.stderr
    recovered_process = json.loads(readback.stdout)
    assert recovered_process["status"] == "AVAILABLE"
    assert recovered_process["session_id"] == SESSION_ID
    assert recovered_process["cash"] == "100.250"
    assert recovered_process["position"] == "0"
    assert recovered_process["fees"] == "0.250"
    assert recovered_process["realized_pnl"] == "0.250"
    assert recovered_process["sequence"] == final.last_sequence
    assert recovered_process["last_hash"] == final.last_hash
    assert recovered_process["events"] == [
        [item.sequence, item.command_id, item.event_hash, item.source_identity]
        for item in projection.events
    ]


def test_incomplete_decision_fill_tail_is_pending_and_non_actionable(tmp_path: Path) -> None:
    path = tmp_path / "pending-fill.sqlite3"
    journal = _journal(path)
    _append_pending_buy_decision_for_test(journal)

    projection = PaperJournal.read_only_projection(path)

    assert projection.status is PaperJournalProjectionStatus.PENDING
    assert projection.actionable is False
    assert projection.final_state is not None
    assert projection.final_state.cash_balance == D("100.00")
    assert projection.final_state.position_quantity == 0
    assert projection.events[-1].event_type == "PAPER_DECISION"
    assert projection.events[-1].transition_status is PaperProjectionTransitionStatus.PENDING
    assert projection.events[-1].non_actionable_reason == "DECISION_REQUIRES_EXACT_FILL"
    with pytest.raises(PaperJournalIntegrityError, match="missing its fill event"):
        PaperJournal.read_only_snapshot(path)


def test_incomplete_itm_expiry_tail_keeps_cash_and_position_pending(tmp_path: Path) -> None:
    path = tmp_path / "pending-expiry.sqlite3"
    journal = _journal(path)
    buy = _command(
        journal,
        action="BUY",
        timestamp=BUY_TIME,
        price=D("100"),
        fee=D("0.125"),
    )
    journal.apply(buy)
    option = journal.state().option_contract
    assert option is not None
    twap = make_completed_synthetic_twap(EXPIRY, (D("125000") for _ in range(450)))
    complete_path = path.parent / "complete-expiry-source.sqlite3"
    complete = _journal(complete_path)
    complete_buy = _command(
        complete,
        action="BUY",
        timestamp=BUY_TIME,
        price=D("100"),
        fee=D("0.125"),
    )
    complete.apply(complete_buy)
    complete.settle_option_expiry(
        PaperOptionExpiry(
            option_id=CONTRACT_ID,
            twap=twap,
            occurred_at_utc=EXPIRY,
        )
    )
    complete_projection = PaperJournal.read_only_projection(complete_path)
    assert complete_projection.status is PaperJournalProjectionStatus.AVAILABLE
    assert [item.event_type for item in complete_projection.events] == [
        "SESSION_OPENED",
        "PAPER_BUY_OPEN",
        "PAPER_OPTION_CONVERTED_TO_FUTURE_AT_STRIKE",
        "PAPER_EXPIRY_FUTURE_CASH_SETTLED",
    ]
    assert [item.state.cash_balance for item in complete_projection.events] == [
        D("100.00"),
        D("98.875"),
        D("98.6875"),
        D("348.6875"),
    ]
    assert [item.transition_status for item in complete_projection.events] == [
        PaperProjectionTransitionStatus.COMPLETE,
        PaperProjectionTransitionStatus.COMPLETE,
        PaperProjectionTransitionStatus.PENDING,
        PaperProjectionTransitionStatus.COMPLETE,
    ]
    settled = complete_projection.final_state
    assert settled is not None
    assert settled.cash_balance == D("348.6875")
    assert settled.position_quantity == 0
    assert settled.fees_paid == D("0.3125")
    assert settled.realized_pnl == D("248.6875")
    assert settled.equity_usdc == D("348.6875")
    _append_existing_event_as_tail(journal, 3, complete_path)

    projection = PaperJournal.read_only_projection(path)

    assert projection.status is PaperJournalProjectionStatus.PENDING
    assert projection.actionable is False
    assert projection.events[-1].event_type == "PAPER_OPTION_CONVERTED_TO_FUTURE_AT_STRIKE"
    assert projection.events[-1].transition_status is PaperProjectionTransitionStatus.PENDING
    assert projection.events[-1].non_actionable_reason == (
        "ITM_EXPIRY_REQUIRES_FUTURE_CASH_SETTLEMENT"
    )
    assert projection.final_state is not None
    assert projection.final_state.position_quantity == D("0.01")
    assert projection.final_state.equity_usdc is None
    assert projection.final_state.cash_balance < D("98.875")
    with pytest.raises(PaperJournalIntegrityError, match="incomplete expiry sequence"):
        PaperJournal.read_only_snapshot(path)


def test_incomplete_or_uncalibrated_risk_inputs_produce_zero_quantity_no_trade(
    tmp_path: Path,
) -> None:
    path = tmp_path / "risk-gate.sqlite3"
    journal = _journal(path)
    projection = PaperJournal.read_only_projection(path)
    state = projection.final_state
    assert state is not None

    missing = evaluate_paper_action_gate(
        projection,
        "BUY",
        requested_instrument_id=CONTRACT_ID,
    )
    assert missing.status is PaperGateStatus.NO_TRADE
    assert missing.action == "NO_TRADE"
    assert missing.quantity_btc == 0
    assert missing.reason_code == "RISK_POLICY_INPUTS_INCOMPLETE"
    assert missing.cash_currency is Currency.USDC
    assert missing.cash_balance == D("100.00")
    assert journal.state().cash_balance == D("100.00")

    granularity = synthetic_quantity_granularity(
        instrument_id=CONTRACT_ID,
        quantity_step=D("0.01"),
        minimum_quantity=D("0.01"),
        scenario_id="projection-incomplete-risk",
    )
    incomplete = evaluate_paper_action_gate(
        projection,
        "BUY",
        risk_inputs=PaperEntryRiskInputs(
            journal_last_hash=state.last_hash,
            journal_cash_balance_usdc=state.cash_balance,
            granularity=granularity,
        ),
        requested_instrument_id=CONTRACT_ID,
    )
    assert incomplete.status is PaperGateStatus.NO_TRADE
    assert incomplete.quantity_btc == 0
    assert incomplete.risk_capital_state == RiskCapitalState.RISK_CAPITAL_INCOMPLETE.value
    assert {
        "venue_working_capital",
        "hedge_reserve",
        "fee_reserve",
        "settlement_operational_reserve",
        "open_risk",
        "locked_requirements",
    }.issubset(set(incomplete.risk_capital_missing_inputs))
    assert incomplete.final_fraction_state == FinalFractionState.FINAL_RISK_FRACTION_INCOMPLETE.value
    assert incomplete.quantity_state == "RISK_CALIBRATION_INCOMPLETE"
    assert incomplete.reason_code == "FINAL_RISK_FRACTION_INCOMPLETE"

    stale = evaluate_paper_action_gate(
        projection,
        "BUY",
        risk_inputs=PaperEntryRiskInputs(
            journal_last_hash="f" * 64,
            journal_cash_balance_usdc=D("100.00"),
        ),
        requested_instrument_id=CONTRACT_ID,
    )
    assert stale.status is PaperGateStatus.NO_TRADE
    assert stale.quantity_btc == 0
    assert stale.reason_code == "RISK_INPUTS_NOT_BOUND_TO_CURRENT_JOURNAL_STATE"


def test_incomplete_new_entry_policy_does_not_block_risk_reducing_close(
    tmp_path: Path,
) -> None:
    journal = _journal(tmp_path / "close-risk-gate.sqlite3")
    journal.apply(
        _command(
            journal,
            action="BUY",
            timestamp=BUY_TIME,
            price=D("100"),
            fee=D("0.125"),
        )
    )
    projection = PaperJournal.read_only_projection(journal.path)

    close = evaluate_paper_action_gate(
        projection,
        "CLOSE",
        risk_inputs=None,
        requested_instrument_id=CONTRACT_ID,
    )

    assert close.status is PaperGateStatus.PAPER_ACTION_ALLOWED
    assert close.action == "CLOSE"
    assert close.quantity_btc == D("0.01")
    assert close.reason_code == "RISK_REDUCING_CLOSE_ALLOWED"


def test_pending_and_corrupt_journal_states_never_authorize_new_risk(tmp_path: Path) -> None:
    pending_path = tmp_path / "pending-gate.sqlite3"
    journal = _journal(pending_path)
    _append_pending_buy_decision_for_test(journal)
    pending = PaperJournal.read_only_projection(pending_path)
    decision = evaluate_paper_action_gate(
        pending,
        "BUY",
        requested_instrument_id=CONTRACT_ID,
    )
    assert decision.status is PaperGateStatus.NO_TRADE
    assert decision.quantity_btc == 0
    assert decision.reason_code == "JOURNAL_TRANSITION_PENDING"

    corrupt_path = tmp_path / "corrupt-gate.sqlite3"
    corrupt = _journal(corrupt_path)
    _append_broken_hash_link_for_test(corrupt)
    with pytest.raises(PaperJournalIntegrityError, match="hash chain is broken"):
        PaperJournal.read_only_projection(corrupt_path)


def test_terminal_bankroll_trace_uses_projection_and_keeps_pending_non_actionable(
    tmp_path: Path,
) -> None:
    from ov1.cli import _terminal_projection_records

    path = tmp_path / "terminal-bankroll-trace.sqlite3"
    journal = _journal(path)
    _apply_decision(journal, action="BUY", timestamp=BUY_TIME)
    before_open_trace = _sqlite_fingerprint(path)
    open_projection = PaperJournal.read_only_projection(path)
    open_records = _terminal_projection_records(
        open_projection,
        run_id="trace-run-v1",
        canonical_capital_tier_reason=(
            "Canonical tiers are USD-denominated; no USDC/USD conversion is configured."
        ),
    )
    assert _sqlite_fingerprint(path) == before_open_trace

    open_events = [record for record in open_records if record["record"] == "BANKROLL_PROJECTION"]
    assert [record["journal_sequence"] for record in open_events] == [1, 2, 3]
    assert [record["event_hash"] for record in open_events] == [
        event.event_hash for event in open_projection.events
    ]
    assert open_events[-1]["cash_usdc"] == "98.875"
    assert open_events[-1]["cash_currency"] == "USDC"
    assert open_events[-1]["position_contracts"] == "0.01"
    assert open_events[-1]["equity_usdc"] == "UNKNOWN"
    assert open_events[-1]["equity_reason"] == "OPEN_POSITION_HAS_NO_VALIDATED_MARK"
    assert open_events[-1]["source_identity"] == SOURCE_IDENTITY
    assert open_events[-1]["projection_status"] == "COMPLETE"
    assert open_events[-1]["actionable"] is True

    open_gate = next(record for record in open_records if record["record"] == "PAPER_RISK_GATE")
    assert open_gate["cash_balance_usdc"] == "98.875"
    assert open_gate["canonical_capital_tier"] == "UNKNOWN"
    assert open_gate["nav_usd"] == "UNKNOWN"
    assert open_gate["reserves_usdc"] == "UNKNOWN"
    assert open_gate["collateral_usdc"] == "UNKNOWN"
    assert open_gate["entry_gate"]["action"] == "NO_TRADE"
    assert open_gate["entry_gate"]["reason_code"] == "EXPOSURE_ALREADY_OPEN"
    assert open_gate["entry_gate"]["quantity_btc"] == "0"
    assert open_gate["risk_reducing_close_eligibility"] == "ELIGIBLE"
    assert open_gate["close_gate"]["reason_code"] == "RISK_REDUCING_CLOSE_ALLOWED"
    assert open_gate["quant_entry_authorization"] == "NOT_GRANTED"

    _apply_decision(journal, action="CLOSE", timestamp=CLOSE_TIME)
    before_close_trace = _sqlite_fingerprint(path)
    closed_projection = PaperJournal.read_only_projection(path)
    closed_records = _terminal_projection_records(
        closed_projection,
        run_id="trace-run-v1",
        canonical_capital_tier_reason="No approved USD/USDC conversion is configured.",
    )
    assert _sqlite_fingerprint(path) == before_close_trace
    closed_events = [record for record in closed_records if record["record"] == "BANKROLL_PROJECTION"]
    assert D(closed_events[-1]["cash_usdc"]) == D("100.25")
    assert D(closed_events[-1]["fees_paid_usdc"]) == D("0.250")
    assert D(closed_events[-1]["realized_pnl_usdc"]) == D("0.250")
    assert closed_events[-1]["position_contracts"] == "0"
    assert D(closed_events[-1]["equity_usdc"]) == D("100.25")
    closed_gate = next(record for record in closed_records if record["record"] == "PAPER_RISK_GATE")
    assert closed_gate["entry_gate"]["action"] == "NO_TRADE"
    assert closed_gate["entry_gate"]["quantity_btc"] == "0"
    assert closed_gate["entry_gate"]["reason_code"] == "QUANTITY_GRANULARITY_UNKNOWN"
    assert closed_gate["risk_policy_inputs_status"] == "INCOMPLETE"
    assert {
        "venue_working_capital",
        "hedge_reserve",
        "fee_reserve",
        "settlement_operational_reserve",
        "open_risk",
        "locked_requirements",
    }.issubset(set(closed_gate["entry_gate"]["risk_capital_missing_inputs"]))
    assert closed_gate["risk_reducing_close_eligibility"] == "NOT_ELIGIBLE"
    assert closed_gate["close_gate"]["reason_code"] == "NO_OPEN_POSITION_TO_CLOSE"

    # Re-opening the same journal in a fresh journal object preserves the exact trace identities.
    reopened = PaperJournal(path)
    restarted_projection = PaperJournal.read_only_projection(path)
    restarted_records = _terminal_projection_records(
        restarted_projection,
        run_id="trace-run-v1",
        canonical_capital_tier_reason="No approved USD/USDC conversion is configured.",
    )
    assert reopened.state().last_hash == closed_projection.final_state.last_hash
    assert [record["event_hash"] for record in restarted_records if record["record"] == "BANKROLL_PROJECTION"] == [
        record["event_hash"] for record in closed_events
    ]
    assert _sqlite_fingerprint(path) == before_close_trace

    pending_path = tmp_path / "terminal-bankroll-pending.sqlite3"
    pending_journal = _journal(pending_path)
    _append_pending_buy_decision_for_test(pending_journal)
    pending_fingerprint = _sqlite_fingerprint(pending_path)
    pending_projection = PaperJournal.read_only_projection(pending_path)
    pending_records = _terminal_projection_records(
        pending_projection,
        run_id="pending-trace-run-v1",
        canonical_capital_tier_reason="No approved USD/USDC conversion is configured.",
    )
    assert _sqlite_fingerprint(pending_path) == pending_fingerprint
    pending_events = [
        record for record in pending_records if record["record"] == "BANKROLL_PROJECTION"
    ]
    assert pending_projection.status is PaperJournalProjectionStatus.PENDING
    assert pending_events[-1]["projection_status"] == "PENDING"
    assert pending_events[-1]["transition_status"] == "PENDING"
    assert pending_events[-1]["actionable"] is False
    assert pending_events[-1]["actionability"] == "NON_ACTIONABLE"
    pending_gate = next(record for record in pending_records if record["record"] == "PAPER_RISK_GATE")
    assert pending_gate["entry_gate"]["action"] == "NO_TRADE"
    assert pending_gate["entry_gate"]["quantity_btc"] == "0"
    assert pending_gate["entry_gate"]["reason_code"] == "JOURNAL_TRANSITION_PENDING"
    assert pending_gate["risk_reducing_close_eligibility"] == "NOT_ELIGIBLE"
    assert pending_gate["close_gate"]["reason_code"] == "JOURNAL_TRANSITION_PENDING"


def test_terminal_decision_trace_preserves_pending_action_and_reason(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from ov1 import cli

    path = tmp_path / "terminal-pending-decision-trace.sqlite3"
    journal = _journal(path)
    _append_pending_buy_decision_for_test(journal)
    before = _sqlite_fingerprint(path)

    class RuntimeStatusOnly:
        def status(self, *, include_paper_decision_trace: bool = True) -> dict[str, object]:
            assert include_paper_decision_trace is False
            return {
                "canonical_capital_tier": "UNKNOWN",
                "canonical_capital_tier_reason": "No approved currency conversion.",
                "journal_path": str(path),
                "paper_replay": {
                    "processed_quotes": 0,
                    "total_quotes": 3,
                    "complete": False,
                    "status": "RUNNING",
                },
                "paper_state": "PAPER_RUNNING",
                "run_id": "pending-terminal-run",
                "session_id": SESSION_ID,
                "state": "RUNNING",
            }

        def read_synthetic_paper_journal(self) -> object:
            pytest.fail("terminal trace must use only its validated projection")

    observations: dict[str, object] = {
        "decisions": set(),
        "journal_events": set(),
        "account_states": set(),
    }
    status = cli._stream_terminal_paper_state(RuntimeStatusOnly(), observations)  # type: ignore[arg-type]
    assert _sqlite_fingerprint(path) == before
    assert status["decision_history_status"] == "AVAILABLE_HASH_LINKED_PAPER_JOURNAL"
    decision = status["decision_trace"]
    assert isinstance(decision, list) and len(decision) == 1
    assert decision[0]["action"] == "BUY"
    assert decision[0]["reason_code"] == "SYNTHETIC_TEST_PENDING"
    assert decision[0]["projection_status"] == "PENDING"
    assert decision[0]["projection_actionable"] is False
    assert decision[0]["non_actionable_reason"] == "DECISION_REQUIRES_EXACT_FILL"

    records = [
        json.loads(line)
        for line in capsys.readouterr().out.splitlines()
        if line.strip()
    ]
    terminal_decision = next(record for record in records if record["record"] == "DECISION")
    assert terminal_decision["action"] == "BUY"
    assert terminal_decision["decision_reason_code"] == "SYNTHETIC_TEST_PENDING"
    assert terminal_decision["projection_status"] == "PENDING"
    assert terminal_decision["projection_actionable"] is False
    assert terminal_decision["non_actionable_reason"] == "DECISION_REQUIRES_EXACT_FILL"
    assert terminal_decision["quant_entry_authorization"] == "NOT_GRANTED_BY_FIXTURE"
    risk_gate = next(record for record in records if record["record"] == "PAPER_RISK_GATE")
    pending_view = observations["journal_projection"]
    assert pending_view.final_state is not None  # type: ignore[union-attr]
    assert risk_gate["entry_gate"]["action"] == "NO_TRADE"
    assert risk_gate["entry_gate"]["reason_code"] == "JOURNAL_TRANSITION_PENDING"
    assert risk_gate["journal_sequence"] == 2
    assert risk_gate["journal_state_hash"] == pending_view.final_state.last_hash  # type: ignore[union-attr]
    assert pending_view.final_state.cash_balance == D("100.00")  # type: ignore[union-attr]
    assert pending_view.final_state.position_quantity == D("0")  # type: ignore[union-attr]


