from __future__ import annotations

import hashlib
import json
import socket
import time
from dataclasses import replace
from decimal import Decimal
from pathlib import Path

import pytest

from ov1.accounting.paper_ledger import (
    PaperJournal,
    PaperJournalProjectionSnapshot,
    PaperJournalProjectionStatus,
)
from ov1.risk.bankroll import (
    BankrollSnapshot,
    Currency,
    OpenRiskState,
    TreasurySnapshot,
)
from ov1.runtime.offline_paper_app import (
    OfflinePaperApplication,
    _risk_gated_quote_decision,
    _synthetic_paper_risk_inputs,
)
from ov1.runtime import offline_paper_app as offline_paper_app_module
from ov1.runtime.paper_session import PaperLoopAction

D = Decimal


def _forbid_network(monkeypatch) -> list[tuple[object, ...]]:
    attempts: list[tuple[object, ...]] = []

    def forbidden(*args: object, **kwargs: object) -> None:
        attempts.append(args)
        raise AssertionError("offline paper lifecycle attempted a network connection")

    monkeypatch.setattr(socket, "create_connection", forbidden)
    monkeypatch.setattr(socket.socket, "connect", forbidden)
    return attempts


def _finish(application: OfflinePaperApplication) -> None:
    application.start()
    deadline = time.monotonic() + 5
    while not application._complete and time.monotonic() < deadline:
        time.sleep(0.01)
    assert application._complete, "synthetic paper fixture did not finish within five seconds"


def _decision_events(application: OfflinePaperApplication) -> list[tuple[dict[str, object], str]]:
    snapshot = PaperJournal.read_only_snapshot(application._journal.path)
    result = []
    for event in snapshot.events:
        if event.event_type == "PAPER_DECISION":
            payload = json.loads(event.payload_json)
            result.append((payload, event.event_hash))
    return result


def _assert_risk_record(payload: dict[str, object]) -> dict[str, object]:
    decision = payload["risk_decision"]
    identity = payload["risk_decision_identity"]
    assert isinstance(decision, dict)
    assert isinstance(identity, str) and len(identity) == 64
    canonical = json.dumps(
        decision,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    ).encode("utf-8")
    assert hashlib.sha256(canonical).hexdigest() == identity
    assert decision["production_eligible"] is False
    return decision


class _FalseyMissingRiskFactory:
    def __init__(self) -> None:
        self.calls = 0

    def __call__(self, _projection, _quote):
        self.calls += 1
        return None

    def __bool__(self) -> bool:
        return False


def _overstated_cash_risk_inputs(projection, quote):
    inputs = _synthetic_paper_risk_inputs(projection, quote)
    assert inputs is not None
    nav = D("100.00")
    zero = D("0")
    bankroll = BankrollSnapshot(
        currency=Currency.USDC,
        total_strategy_nav=nav,
        active_trading_capital=nav,
        venue_equity=nav,
        free_collateral=nav,
        hedge_reserve=zero,
        fee_reserve=zero,
        settlement_reserve=zero,
        open_risk=zero,
        open_risk_state=OpenRiskState.VERIFIED_ZERO,
        locked_requirements=zero,
    )
    treasury = TreasurySnapshot(
        currency=Currency.USDC,
        total_strategy_nav=nav,
        off_venue_reserve=zero,
        venue_working_capital=nav,
        strategy_allocation=nav,
        hedge_reserve=zero,
        fee_settlement_buffer=zero,
        profit_lock=zero,
        withdrawable_cash=zero,
    )
    return replace(inputs, bankroll_snapshot=bankroll, treasury_snapshot=treasury)


def test_100_usdc_risk_gated_round_trip_and_restart_replay(tmp_path: Path, monkeypatch) -> None:
    attempts = _forbid_network(monkeypatch)
    data_dir = tmp_path / "risk-gated-paper"
    first = OfflinePaperApplication(data_dir, "favorable", pace_seconds=0.2)
    first.start()
    deadline = time.monotonic() + 5
    while first._cursor < 1 and time.monotonic() < deadline:
        time.sleep(0.01)
    assert first._cursor == 1
    first.pause()
    first.stop()

    first_events = _decision_events(first)
    assert len(first_events) == 1
    first_risk = _assert_risk_record(first_events[0][0])
    assert first_events[0][0]["action"] == "BUY"
    assert first_risk["quantity_btc"] == "0.96"
    first_projection = PaperJournal.read_only_projection(first._journal.path)
    prior_projection = PaperJournalProjectionSnapshot(
        PaperJournalProjectionStatus.AVAILABLE,
        first_projection.events[0].state,
        first_projection.events[:1],
    )
    action, reason_code, command, gate = _risk_gated_quote_decision(
        prior_projection,
        first._quotes[0],
        position_open=False,
        emergency_stop_latched=False,
        session_id=first._session_id,
        fixture_id=first._fixture_id,
        risk_inputs_factory=first._risk_inputs_factory,
    )
    assert action is PaperLoopAction.BUY and command is not None
    before_duplicate = len(PaperJournal(first._journal.path).events())
    duplicate = first._journal.apply_synthetic_decision(
        quote_id=first._quotes[0].quote_id,
        action=action.value,
        reason_code=reason_code,
        source_identity=first._fixture_source_identity,
        risk_decision_identity=gate.risk_decision_identity,
        risk_decision=gate.to_dict(),
        occurred_at_utc=first._quotes[0].timestamp,
        command=command,
    )
    assert duplicate.already_applied
    assert len(PaperJournal(first._journal.path).events()) == before_duplicate

    resumed = OfflinePaperApplication(data_dir, "favorable", pace_seconds=0.05)
    assert resumed._recovery_status == "RESUMED"
    assert resumed._cursor == 1
    _finish(resumed)
    resumed.stop()

    snapshot = PaperJournal.read_only_snapshot(resumed._journal.path)
    state = snapshot.state
    assert state is not None
    fills = [
        json.loads(event.payload_json)
        for event in snapshot.events
        if event.event_type in {"PAPER_BUY_OPEN", "PAPER_SELL_CLOSE"}
    ]
    decisions = _decision_events(resumed)
    assert [event.event_type for event in snapshot.events].count("PAPER_BUY_OPEN") == 1
    assert [event.event_type for event in snapshot.events].count("PAPER_SELL_CLOSE") == 1
    assert len(decisions) == 3
    assert all(_assert_risk_record(payload) for payload, _ in decisions)
    assert [D(str(fill["quantity"])) for fill in fills] == [D("0.96"), D("0.96")]
    assert [D(str(fill["fee"])) for fill in fills] == [D("0.096"), D("0.096")]
    assert state.initial_cash == D("100.00")
    assert state.cash_balance == D("100.768")
    assert state.fees_paid == D("0.192")
    assert state.realized_pnl == D("0.768")
    assert state.position_quantity == 0
    assert state.completed_round_trips == 1
    assert not attempts
    assert not any(
        event["kind"] in {"ORDER_ATTEMPT", "EXCHANGE_ORDER", "NETWORK_REQUEST"}
        for event in resumed.supervisor.store.recent_events(limit=200)
    )


def test_cash_and_missing_risk_paths_are_durable_no_trade(tmp_path: Path, monkeypatch) -> None:
    attempts = _forbid_network(monkeypatch)
    cash_app = OfflinePaperApplication(tmp_path / "cash", "no-opportunity", pace_seconds=0.05)
    _finish(cash_app)
    cash_snapshot = PaperJournal.read_only_snapshot(cash_app._journal.path)
    assert cash_snapshot.state is not None
    assert cash_snapshot.state.cash_balance == D("100.00")
    assert cash_snapshot.state.position_quantity == 0
    assert not any(
        event.event_type in {"PAPER_BUY_OPEN", "PAPER_SELL_CLOSE"}
        for event in cash_snapshot.events
    )
    assert all(_assert_risk_record(payload) for payload, _ in _decision_events(cash_app))

    missing_app = OfflinePaperApplication(
        tmp_path / "missing-risk",
        "favorable",
        pace_seconds=0.05,
        risk_inputs_factory=lambda _projection, _quote: None,
    )
    _finish(missing_app)
    missing_snapshot = PaperJournal.read_only_snapshot(missing_app._journal.path)
    assert missing_snapshot.state is not None
    assert missing_snapshot.state.cash_balance == D("100.00")
    assert missing_snapshot.state.position_quantity == 0
    assert not any(
        event.event_type in {"PAPER_BUY_OPEN", "PAPER_SELL_CLOSE"}
        for event in missing_snapshot.events
    )
    missing_decisions = _decision_events(missing_app)
    assert _assert_risk_record(missing_decisions[0][0])["reason_code"] == "RISK_POLICY_INPUTS_INCOMPLETE"
    assert not attempts


def test_falsey_missing_risk_factory_fails_closed_and_replays(
    tmp_path: Path, monkeypatch
) -> None:
    attempts = _forbid_network(monkeypatch)
    actual_default_factory = offline_paper_app_module._synthetic_paper_risk_inputs
    default_calls = 0

    def tracked_default_factory(projection, quote):
        nonlocal default_calls
        default_calls += 1
        return actual_default_factory(projection, quote)

    monkeypatch.setattr(
        offline_paper_app_module,
        "_synthetic_paper_risk_inputs",
        tracked_default_factory,
    )
    factory = _FalseyMissingRiskFactory()
    data_dir = tmp_path / "falsey-missing-risk"
    first = OfflinePaperApplication(
        data_dir,
        "favorable",
        pace_seconds=0.2,
        risk_inputs_factory=factory,
    )
    assert first._risk_inputs_factory is factory
    first.start()
    deadline = time.monotonic() + 5
    while first._cursor < 1 and time.monotonic() < deadline:
        time.sleep(0.01)
    assert first._cursor == 1
    first.pause()
    first.stop()

    first_decisions = _decision_events(first)
    assert len(first_decisions) == 1
    first_payload, first_hash = first_decisions[0]
    first_risk = _assert_risk_record(first_payload)
    assert first_payload["action"] == "NO_TRADE"
    assert first_payload["reason_code"] == "RISK_POLICY_INPUTS_INCOMPLETE"
    assert first_risk["status"] != "PAPER_ACTION_ALLOWED"
    assert first_risk["quantity_btc"] == "0"
    assert factory.calls > 0
    assert default_calls == 0

    first_snapshot = PaperJournal.read_only_snapshot(first._journal.path)
    assert first_snapshot.state is not None
    assert first_snapshot.state.cash_balance == D("100.00")
    assert first_snapshot.state.position_quantity == 0
    assert not any(
        event.event_type in {"PAPER_BUY_OPEN", "PAPER_SELL_CLOSE"}
        for event in first_snapshot.events
    )

    resumed = OfflinePaperApplication(
        data_dir,
        "favorable",
        pace_seconds=0.05,
        risk_inputs_factory=factory,
    )
    assert resumed._recovery_status == "RESUMED"
    assert resumed._cursor == 1
    _finish(resumed)
    resumed.stop()

    resumed_snapshot = PaperJournal.read_only_snapshot(resumed._journal.path)
    assert resumed_snapshot.state is not None
    assert resumed_snapshot.state.cash_balance == D("100.00")
    assert resumed_snapshot.state.position_quantity == 0
    assert not any(
        event.event_type in {"PAPER_BUY_OPEN", "PAPER_SELL_CLOSE"}
        for event in resumed_snapshot.events
    )
    resumed_decisions = _decision_events(resumed)
    assert resumed_decisions[0][1] == first_hash
    assert all(
        _assert_risk_record(payload)["status"] != "PAPER_ACTION_ALLOWED"
        and _assert_risk_record(payload)["quantity_btc"] == "0"
        for payload, _ in resumed_decisions
    )
    assert factory.calls > 1
    assert default_calls == 0
    assert not attempts
    assert not any(
        event["kind"] in {"ORDER_ATTEMPT", "EXCHANGE_ORDER", "NETWORK_REQUEST"}
        for event in resumed.supervisor.store.recent_events(limit=200)
    )


def test_risk_factory_none_default_truthy_valid_and_invalid_input(
    tmp_path: Path, monkeypatch
) -> None:
    attempts = _forbid_network(monkeypatch)
    actual_default_factory = offline_paper_app_module._synthetic_paper_risk_inputs
    default_calls = 0

    def tracked_default_factory(projection, quote):
        nonlocal default_calls
        default_calls += 1
        return actual_default_factory(projection, quote)

    monkeypatch.setattr(
        offline_paper_app_module,
        "_synthetic_paper_risk_inputs",
        tracked_default_factory,
    )
    default_app = OfflinePaperApplication(
        tmp_path / "explicit-none-default",
        "favorable",
        pace_seconds=0.05,
        risk_inputs_factory=None,
    )
    assert default_app._risk_inputs_factory is tracked_default_factory
    _finish(default_app)
    assert default_calls > 0
    assert any(
        event.event_type == "PAPER_BUY_OPEN"
        for event in PaperJournal.read_only_snapshot(default_app._journal.path).events
    )

    valid_factory_calls = 0

    def truthy_valid_factory(projection, quote):
        nonlocal valid_factory_calls
        valid_factory_calls += 1
        return actual_default_factory(projection, quote)

    assert bool(truthy_valid_factory)
    valid_app = OfflinePaperApplication(
        tmp_path / "truthy-valid-factory",
        "favorable",
        pace_seconds=0.05,
        risk_inputs_factory=truthy_valid_factory,
    )
    assert valid_app._risk_inputs_factory is truthy_valid_factory
    _finish(valid_app)
    assert valid_factory_calls > 0
    assert any(
        event.event_type == "PAPER_BUY_OPEN"
        for event in PaperJournal.read_only_snapshot(valid_app._journal.path).events
    )

    invalid_data_dir = tmp_path / "invalid-factory"
    with pytest.raises(ValueError, match="must be callable"):
        OfflinePaperApplication(
            invalid_data_dir,
            "favorable",
            risk_inputs_factory=object(),  # type: ignore[arg-type]
        )
    assert not invalid_data_dir.exists()
    assert not attempts


def test_below_minimum_and_risk_capital_above_cash_reject_deterministically(
    tmp_path: Path, monkeypatch
) -> None:
    attempts = _forbid_network(monkeypatch)

    def below_minimum(projection, quote):
        inputs = _synthetic_paper_risk_inputs(projection, quote)
        assert inputs is not None and inputs.fraction_inputs is not None
        fractions = tuple(
            replace(item, value=D("0.0001")) if item.name == "f_strategy" else item
            for item in inputs.fraction_inputs
        )
        return replace(inputs, fraction_inputs=fractions)

    below_app = OfflinePaperApplication(
        tmp_path / "below-minimum",
        "favorable",
        pace_seconds=0.05,
        risk_inputs_factory=below_minimum,
    )
    _finish(below_app)
    below_payload = _decision_events(below_app)[0][0]
    below_risk = _assert_risk_record(below_payload)
    assert below_payload["action"] == "NO_TRADE"
    assert below_risk["quantity_btc"] == "0"
    assert below_risk["quantity_state"] == "NO_TRADE_CAPITAL_INFEASIBLE"

    cash_short_app = OfflinePaperApplication(
        tmp_path / "risk-capital-exceeds-cash",
        "favorable",
        pace_seconds=0.05,
        initial_cash_usdc=D("1.00"),
        risk_inputs_factory=_overstated_cash_risk_inputs,
    )
    _finish(cash_short_app)
    cash_short_payload = _decision_events(cash_short_app)[0][0]
    cash_short_risk = _assert_risk_record(cash_short_payload)
    assert cash_short_payload["action"] == "NO_TRADE"
    assert cash_short_risk["reason_code"] == "RISK_CAPITAL_EXCEEDS_AVAILABLE_PAPER_CASH"
    assert cash_short_risk["quantity_btc"] == "0"
    assert not attempts
