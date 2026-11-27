from __future__ import annotations

import hashlib
import json
import socket
import sys
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from ov1.accounting.paper_ledger import PaperJournal
from ov1.config.settings import Settings
from ov1.runtime.paper_session import (
    PaperLoopReason,
    SyntheticOptionQuote,
    SyntheticPaperScenario,
    run_synthetic_options_quote_loop,
    synthetic_options_quote_fixture,
)
from ov1.runtime.store import RuntimeStore
from ov1.runtime.supervisor import SYNTHETIC_FIXTURE_RUNTIME, RuntimeSupervisor


@pytest.mark.parametrize(
    ("scenario", "actions", "reasons", "fills", "cash", "pnl", "fees", "trips"),
    [
        (
            SyntheticPaperScenario.FAVORABLE,
            ["BUY", "HOLD", "CLOSE"],
            [
                "ENTRY_ASK_WITHIN_FIXTURE_LIMIT",
                "BID_WITHIN_FIXTURE_EXIT_BANDS",
                "EXIT_BID_AT_FIXTURE_TARGET",
            ],
            [("buy", "5.00"), ("sell", "6.00")],
            "1000.80",
            "0.80",
            "0.20",
            1,
        ),
        (
            SyntheticPaperScenario.ADVERSE,
            ["BUY", "HOLD", "CLOSE"],
            [
                "ENTRY_ASK_WITHIN_FIXTURE_LIMIT",
                "BID_WITHIN_FIXTURE_EXIT_BANDS",
                "EXIT_BID_AT_FIXTURE_RISK_LIMIT",
            ],
            [("buy", "5.00"), ("sell", "3.75")],
            "998.55",
            "-1.45",
            "0.20",
            1,
        ),
        (
            SyntheticPaperScenario.NO_OPPORTUNITY,
            ["NO_TRADE", "NO_TRADE"],
            ["ENTRY_ASK_ABOVE_FIXTURE_LIMIT", "ENTRY_ASK_ABOVE_FIXTURE_LIMIT"],
            [],
            "1000.00",
            "0",
            "0",
            0,
        ),
    ],
)
def test_fixed_scenarios_reconcile_exact_decimal_ledger(
    tmp_path: Path,
    scenario: SyntheticPaperScenario,
    actions: list[str],
    reasons: list[str],
    fills: list[tuple[str, str]],
    cash: str,
    pnl: str,
    fees: str,
    trips: int,
) -> None:
    result = run_synthetic_options_quote_loop(tmp_path / f"{scenario.value}.sqlite3", scenario)

    assert result["classification"] == "SYNTHETIC_FIXTURE_ONLY / NO_TRADE_AUTHORITY"
    trace = result["decision_trace"]
    assert [row["action"] for row in trace] == actions  # type: ignore[index]
    assert [row["reason_code"] for row in trace] == reasons  # type: ignore[index]
    assert {row["provenance"] for row in trace} == {"SYNTHETIC_FIXTURE"}  # type: ignore[index]
    journal = result["journal"]
    assert journal["cash_usdc"] == cash  # type: ignore[index]
    assert journal["position_contracts"] == "0"  # type: ignore[index]
    assert journal["fees_paid_usdc"] == fees  # type: ignore[index]
    assert journal["realized_net_pnl_usdc"] == pnl  # type: ignore[index]
    assert journal["completed_round_trips"] == trips  # type: ignore[index]
    assert result["runtime_safety"]["live_trading_enabled"] is False  # type: ignore[index]
    assert result["runtime_safety"]["owner_live_authorized"] is False  # type: ignore[index]
    assert result["runtime_safety"]["credentials_present"] is False  # type: ignore[index]
    assert result["execution_boundary"] == {
        "external_market_data_reads": 0,
        "external_network_requests": 0,
        "exchange_orders_submitted": 0,
        "wallet_or_signing_used": False,
    }

    persisted = PaperJournal.read_only_snapshot(Path(result["database_path"]))
    assert persisted.state is not None
    assert persisted.state.cash_balance == Decimal(cash)
    assert persisted.state.position_quantity == Decimal("0")
    assert persisted.state.realized_pnl == Decimal(pnl)
    assert persisted.state.fees_paid == Decimal(fees)
    assert persisted.state.completed_round_trips == trips
    fill_events = [
        json.loads(event.payload_json)
        for event in persisted.events
        if event.event_type in {"PAPER_BUY_OPEN", "PAPER_SELL_CLOSE"}
    ]
    assert [(event["side"], event["price"]) for event in fill_events] == fills


def test_restart_replays_partial_fixture_without_duplicate_fills(tmp_path: Path) -> None:
    database = tmp_path / "restartable-favorable.sqlite3"
    partial = run_synthetic_options_quote_loop(
        database,
        SyntheticPaperScenario.FAVORABLE,
        max_quotes=1,
    )
    assert partial["complete"] is False
    assert partial["journal"]["position_contracts"] == "1"  # type: ignore[index]
    assert PaperJournal(database).state().position_quantity == Decimal("1")
    assert len(PaperJournal(database).events()) == 2

    resumed = run_synthetic_options_quote_loop(database, SyntheticPaperScenario.FAVORABLE)
    replayed = run_synthetic_options_quote_loop(database, SyntheticPaperScenario.FAVORABLE)

    expected_actions = ["BUY", "HOLD", "CLOSE"]
    resumed_trace = resumed["decision_trace"]
    replayed_trace = replayed["decision_trace"]
    assert [row["action"] for row in resumed_trace] == expected_actions  # type: ignore[index]
    assert [row["action"] for row in replayed_trace] == expected_actions  # type: ignore[index]
    assert resumed["journal"]["cash_usdc"] == "1000.80"  # type: ignore[index]
    assert replayed["journal"]["cash_usdc"] == "1000.80"  # type: ignore[index]
    assert len(PaperJournal(database).events()) == 3
    assert PaperJournal(database).state().completed_round_trips == 1
    assert PaperJournal(database).state().position_quantity == Decimal("0")


def test_persisted_emergency_stop_prevents_synthetic_entry(tmp_path: Path) -> None:
    scenario = SyntheticPaperScenario.FAVORABLE
    database = tmp_path / "latched-paper-loop.sqlite3"
    session_id = f"paper-loop-{scenario.value.lower()}-v1"
    fixture_id = f"ov1-synthetic-options-loop-v1:{scenario.value.lower()}"
    settings = Settings(
        env="research",
        deribit_env="test",
        live_trading_enabled=False,
        owner_live_authorized=False,
        live_promotion_receipt="",
        deribit_client_id="",
        deribit_client_secret="",
        test_http_url="fixture://disabled.invalid/api/v2",
        prod_http_url="fixture://disabled.invalid/api/v2",
    )
    supervisor = RuntimeSupervisor(
        RuntimeStore(database),
        settings=settings,
        index_reader=lambda: pytest.fail("synthetic paper loop attempted a market-data read"),
        market_data_source=SYNTHETIC_FIXTURE_RUNTIME,
        market_data_source_identity=hashlib.sha256(
            b"OV1_SYNTHETIC_OPTIONS_QUOTE_LOOP_FIXTURE_V1"
        ).hexdigest(),
    )
    PaperJournal(
        database,
        session_id=session_id,
        fixture_id=fixture_id,
        starting_cash=Decimal("1000.00"),
    )
    supervisor.emergency_stop()

    result = run_synthetic_options_quote_loop(database, scenario)

    trace = result["decision_trace"]
    assert [row["action"] for row in trace] == ["NO_TRADE"] * 3  # type: ignore[index]
    assert {row["reason_code"] for row in trace} == {  # type: ignore[union-attr]
        PaperLoopReason.EMERGENCY_STOP_LATCHED.value
    }
    assert result["journal"]["accepted_commands"] == []  # type: ignore[index]
    assert result["journal"]["position_contracts"] == "0"  # type: ignore[index]
    assert result["runtime_safety"]["emergency_stop_latched"] is True  # type: ignore[index]
    assert len(PaperJournal(database).events()) == 1


def test_quote_contract_rejects_invalid_prices_and_non_utc_time() -> None:
    timestamp = datetime(2030, 1, 1, tzinfo=UTC)
    with pytest.raises(ValueError, match="bid above ask"):
        SyntheticOptionQuote("crossed", timestamp, Decimal("6"), Decimal("5"))
    with pytest.raises(ValueError, match="positive Decimal"):
        SyntheticOptionQuote("zero-bid", timestamp, Decimal("0"), Decimal("1"))
    with pytest.raises(ValueError, match="timezone-aware UTC"):
        SyntheticOptionQuote("naive", datetime(2030, 1, 1), Decimal("1"), Decimal("2"))


def test_fixture_is_chronological_and_policy_exposes_required_actions() -> None:
    favorable = synthetic_options_quote_fixture(SyntheticPaperScenario.FAVORABLE)
    adverse = synthetic_options_quote_fixture(SyntheticPaperScenario.ADVERSE)
    no_opportunity = synthetic_options_quote_fixture(SyntheticPaperScenario.NO_OPPORTUNITY)

    assert all(
        right.timestamp > left.timestamp
        for left, right in zip(favorable, favorable[1:], strict=False)
    )
    assert adverse[-1].bid == Decimal("3.75")
    assert no_opportunity[0].ask > Decimal("5.00")


def test_cli_loop_is_offline_and_does_not_read_environment_or_dotenv(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from ov1 import cli
    from ov1.market.deribit.public_http import DeribitPublicHTTP

    database = tmp_path / "cli-paper-loop.sqlite3"

    def forbidden_settings(*_args: object, **_kwargs: object) -> Settings:
        raise AssertionError("paper-loop CLI must not read process or dotenv settings")

    monkeypatch.setattr(Settings, "from_env", classmethod(forbidden_settings))
    monkeypatch.setattr(
        DeribitPublicHTTP,
        "call",
        lambda *_args, **_kwargs: pytest.fail("paper-loop CLI attempted public HTTP"),
    )
    monkeypatch.setattr(
        socket,
        "create_connection",
        lambda *_args, **_kwargs: pytest.fail("paper-loop CLI attempted a network socket"),
    )
    monkeypatch.setattr(
        socket.socket,
        "connect",
        lambda *_args, **_kwargs: pytest.fail("paper-loop CLI attempted socket connect"),
    )
    monkeypatch.setattr(
        sys,
        "argv",
        ["ov1", "paper-loop-demo", "--scenario", "favorable", "--database", str(database)],
    )

    with pytest.raises(SystemExit) as result:
        cli.main()

    assert result.value.code == 0
    payload = json.loads(capsys.readouterr().out)
    assert [row["action"] for row in payload["decision_trace"]] == ["BUY", "HOLD", "CLOSE"]
    assert payload["execution_boundary"]["external_network_requests"] == 0
    assert payload["execution_boundary"]["exchange_orders_submitted"] == 0
