from __future__ import annotations

import hashlib
import json
import socket
import sqlite3
import sys
import threading
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from ov1.accounting.paper_ledger import (
    PaperDuplicateCommand,
    PaperInsufficientCash,
    PaperJournal,
    PaperJournalIntegrityError,
    PaperPersistenceError,
)
from ov1.config.settings import Settings
from ov1.domain.enums import OrderMode, OrderSide
from ov1.domain.models import OrderIntent
from ov1.execution.paper import (
    SYNTHETIC_FIXTURE_LABEL,
    SYNTHETIC_LONG_CALL_INSTRUMENT,
    SYNTHETIC_STRATEGY_ID,
    PaperCommand,
    PaperFill,
    PaperIntent,
    PaperIntentRejected,
)
from ov1.runtime.paper_session import run_synthetic_long_call_round_trip
from ov1.runtime.store import RuntimeStore
from ov1.runtime.supervisor import (
    SYNTHETIC_FIXTURE_RUNTIME,
    RuntimeOperationError,
    RuntimeSupervisor,
)

_FIXTURE_ID = "synthetic-long-call-fixture-v1"
_SOURCE_IDENTITY = hashlib.sha256(b"OV1_SYNTHETIC_PAPER_FIXTURE_V1").hexdigest()


def _settings(**overrides: object) -> Settings:
    values: dict[str, object] = {
        "env": "research",
        "deribit_env": "test",
        "live_trading_enabled": False,
        "owner_live_authorized": False,
        "live_promotion_receipt": "",
        "deribit_client_id": "",
        "deribit_client_secret": "",
        "test_http_url": "fixture://disabled.invalid/api/v2",
        "prod_http_url": "fixture://disabled.invalid/api/v2",
    }
    values.update(overrides)
    return Settings(**values)  # type: ignore[arg-type]


def _runtime(path: Path) -> RuntimeSupervisor:
    return RuntimeSupervisor(
        RuntimeStore(path),
        settings=_settings(),
        index_reader=lambda: pytest.fail("synthetic runtime attempted a market-data read"),
        market_data_source=SYNTHETIC_FIXTURE_RUNTIME,
        market_data_source_identity=_SOURCE_IDENTITY,
    )


def _command(
    *,
    command_id: str,
    side: OrderSide,
    price: Decimal,
    timestamp: datetime,
    quantity: Decimal = Decimal("1"),
    fee: Decimal = Decimal("0.10"),
) -> PaperCommand:
    intent_id = f"{command_id}:intent"
    order = OrderIntent(
        intent_id=intent_id,
        strategy_id=SYNTHETIC_STRATEGY_ID,
        instrument=SYNTHETIC_LONG_CALL_INSTRUMENT,
        side=side,
        quantity=float(quantity),
        mode=OrderMode.PAPER,
        created_at=timestamp,
    )
    return PaperCommand(
        intent=PaperIntent(
            command_id=command_id,
            fixture_id=_FIXTURE_ID,
            order=order,
            quantity=quantity,
        ),
        fill=PaperFill(
            fill_id=f"{command_id}:fill",
            intent_id=intent_id,
            fixture_id=_FIXTURE_ID,
            instrument=SYNTHETIC_LONG_CALL_INSTRUMENT,
            side=side,
            quantity=quantity,
            price=price,
            fee=fee,
            timestamp=timestamp,
        ),
    )


def _after_last_event(journal: PaperJournal) -> datetime:
    timestamp = datetime.fromisoformat(journal.state().last_event_at_utc.replace("Z", "+00:00"))
    return timestamp + timedelta(microseconds=1)


def _new_journal(path: Path, *, cash: Decimal = Decimal("1000.00")) -> PaperJournal:
    return PaperJournal(
        path,
        session_id="paper-test-session",
        fixture_id=_FIXTURE_ID,
        starting_cash=cash,
    )


def test_synthetic_long_call_round_trip_is_exact_and_latches_stop(tmp_path: Path) -> None:
    database = tmp_path / "paper-demo.sqlite3"

    result = run_synthetic_long_call_round_trip(database)

    assert result["classification"] == "SYNTHETIC_FIXTURE_ONLY"
    assert result["runtime_source"] == SYNTHETIC_FIXTURE_RUNTIME
    assert result["fixture"]["provenance"] == SYNTHETIC_FIXTURE_LABEL  # type: ignore[index]
    journal = result["journal"]
    assert journal["accepted_command_events"] == ["PAPER_BUY_OPEN", "PAPER_SELL_CLOSE"]  # type: ignore[index]
    assert journal["event_count_including_session_open"] == 3  # type: ignore[index]
    assert journal["cash_usdc"] == "1009.80"  # type: ignore[index]
    assert journal["position_contracts"] == "0"  # type: ignore[index]
    assert journal["fees_paid_usdc"] == "0.20"  # type: ignore[index]
    assert journal["realized_net_pnl_usdc"] == "9.80"  # type: ignore[index]
    assert journal["net_pnl_if_flat_usdc"] == "9.80"  # type: ignore[index]
    assert journal["completed_round_trips"] == 1  # type: ignore[index]
    safety = result["runtime_safety"]
    assert safety["state_after_emergency_stop"] == "STOPPED"  # type: ignore[index]
    assert safety["emergency_stop_latched"] is True  # type: ignore[index]
    assert safety["emergency_stop_event_count"] == 1  # type: ignore[index]
    assert safety["start_after_latch"]["blocked"] is True  # type: ignore[index]
    assert safety["new_paper_exposure_after_latch"]["blocked"] is True  # type: ignore[index]
    assert safety["live_trading_enabled"] is False  # type: ignore[index]
    assert safety["owner_live_authorized"] is False  # type: ignore[index]
    assert safety["private_execution"] == "NOT_IMPLEMENTED"  # type: ignore[index]
    assert result["execution_boundary"]["external_market_data_reads"] == 0  # type: ignore[index]
    assert result["execution_boundary"]["orders_submitted"] == 0  # type: ignore[index]


def test_duplicate_command_is_rejected_without_second_application(tmp_path: Path) -> None:
    database = tmp_path / "paper-duplicate.sqlite3"
    journal = _new_journal(database)
    command = _command(
        command_id="buy-once",
        side=OrderSide.BUY,
        price=Decimal("5.00"),
        timestamp=_after_last_event(journal),
    )

    accepted = journal.apply(command)
    with pytest.raises(PaperDuplicateCommand):
        journal.apply(command)

    assert accepted.state.cash_balance == Decimal("994.90")
    assert journal.state().cash_balance == Decimal("994.90")
    assert len(journal.events()) == 2


def test_concurrent_duplicate_command_is_committed_once(tmp_path: Path) -> None:
    database = tmp_path / "paper-concurrent-duplicate.sqlite3"
    first = _new_journal(database)
    second = PaperJournal(database)
    command = _command(
        command_id="concurrent-buy-once",
        side=OrderSide.BUY,
        price=Decimal("5.00"),
        timestamp=_after_last_event(first),
    )
    barrier = threading.Barrier(3)
    outcomes: list[str] = []

    def submit(journal: PaperJournal) -> None:
        barrier.wait(timeout=2)
        try:
            journal.apply(command)
        except PaperDuplicateCommand:
            outcomes.append("DUPLICATE")
        except BaseException as exc:
            outcomes.append(f"ERROR:{type(exc).__name__}:{exc}")
        else:
            outcomes.append("ACCEPTED")

    threads = [threading.Thread(target=submit, args=(journal,)) for journal in (first, second)]
    for thread in threads:
        thread.start()
    barrier.wait(timeout=2)
    for thread in threads:
        thread.join(timeout=3)

    assert all(not thread.is_alive() for thread in threads)
    assert sorted(outcomes) == ["ACCEPTED", "DUPLICATE"]
    restored = PaperJournal(database)
    assert restored.state().cash_balance == Decimal("994.90")
    assert restored.state().position_quantity == Decimal("1")
    assert len(restored.events()) == 2


def test_insufficient_cash_rejection_preserves_journal_state(tmp_path: Path) -> None:
    journal = _new_journal(tmp_path / "paper-insufficient.sqlite3", cash=Decimal("5.00"))
    before = journal.state()
    command = _command(
        command_id="buy-too-large",
        side=OrderSide.BUY,
        price=Decimal("5.00"),
        timestamp=_after_last_event(journal),
    )

    with pytest.raises(PaperInsufficientCash):
        journal.apply(command)

    after = journal.state()
    assert after == before
    assert len(journal.events()) == 1


def test_timestamp_regression_is_rejected_before_persisting(tmp_path: Path) -> None:
    journal = _new_journal(tmp_path / "paper-time.sqlite3")
    regressed = _after_last_event(journal) - timedelta(seconds=1)
    command = _command(
        command_id="buy-time-regressed",
        side=OrderSide.BUY,
        price=Decimal("5.00"),
        timestamp=regressed,
    )

    with pytest.raises(PaperIntentRejected, match="timestamp regressed"):
        journal.apply(command)

    assert len(journal.events()) == 1


def test_journal_append_only_triggers_reject_update_and_delete(tmp_path: Path) -> None:
    database = tmp_path / "paper-append-only.sqlite3"
    journal = _new_journal(database)
    with sqlite3.connect(database) as connection:
        with pytest.raises(sqlite3.IntegrityError, match="append only"):
            connection.execute("UPDATE paper_events SET event_type = 'ALTERED' WHERE sequence = 1")
        with pytest.raises(sqlite3.IntegrityError, match="append only"):
            connection.execute("DELETE FROM paper_events WHERE sequence = 1")
    assert len(journal.events()) == 1


def test_tampered_event_fails_closed_on_reopen(tmp_path: Path) -> None:
    database = tmp_path / "paper-corrupt.sqlite3"
    journal = _new_journal(database)
    command = _command(
        command_id="buy-for-corruption-test",
        side=OrderSide.BUY,
        price=Decimal("5.00"),
        timestamp=_after_last_event(journal),
    )
    journal.apply(command)

    with sqlite3.connect(database) as connection:
        connection.execute("DROP TRIGGER paper_events_no_update")
        row = connection.execute(
            "SELECT record_json FROM paper_events WHERE sequence = 2"
        ).fetchone()
        record = json.loads(row[0])
        record["payload"]["price"] = "6.00"
        tampered = json.dumps(record, sort_keys=True, separators=(",", ":"))
        connection.execute(
            "UPDATE paper_events SET record_json = ? WHERE sequence = 2", (tampered,)
        )
        connection.execute(
            "CREATE TRIGGER paper_events_no_update BEFORE UPDATE ON paper_events "
            "BEGIN SELECT RAISE(ABORT, 'paper journal is append only'); END"
        )

    with pytest.raises(PaperJournalIntegrityError, match="hash does not match"):
        PaperJournal(database)


def test_persistence_failure_rolls_back_command_and_fails_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    database = tmp_path / "paper-persistence.sqlite3"
    journal = _new_journal(database)
    command = _command(
        command_id="buy-persistence-failure",
        side=OrderSide.BUY,
        price=Decimal("5.00"),
        timestamp=_after_last_event(journal),
    )

    def fail_append(*_args: object, **_kwargs: object) -> None:
        raise sqlite3.OperationalError("injected bounded persistence failure")

    monkeypatch.setattr(journal, "_append_record", fail_append)
    with pytest.raises(PaperPersistenceError, match="not confirmed durable"):
        journal.apply(command)

    restored = PaperJournal(database)
    assert restored.state().cash_balance == Decimal("1000.00")
    assert restored.state().position_quantity == Decimal(0)
    assert len(restored.events()) == 1


def test_emergency_stop_serializes_with_paper_exposure_and_blocks_future_commands(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    database = tmp_path / "paper-stop-race.sqlite3"
    supervisor = _runtime(database)
    journal = _new_journal(database)
    buy = _command(
        command_id="buy-before-stop",
        side=OrderSide.BUY,
        price=Decimal("5.00"),
        timestamp=_after_last_event(journal),
    )
    callback_entered = threading.Event()
    release_callback = threading.Event()
    stop_blocked_on_runtime_lock = threading.Event()
    stop_completed = threading.Event()
    failures: list[BaseException] = []

    class ObservedRLock:
        def __init__(self) -> None:
            self._lock = threading.RLock()

        def __enter__(self) -> ObservedRLock:
            if threading.current_thread().name == "paper-stop-worker":
                if not self._lock.acquire(blocking=False):
                    stop_blocked_on_runtime_lock.set()
                    self._lock.acquire()
            else:
                self._lock.acquire()
            return self

        def __exit__(self, *_args: object) -> None:
            self._lock.release()

    monkeypatch.setattr(supervisor, "_lock", ObservedRLock())
    original_apply = journal.apply
    journal_apply_count = 0

    def blocked_apply(command: PaperCommand) -> object:
        nonlocal journal_apply_count
        journal_apply_count += 1
        callback_entered.set()
        if not release_callback.wait(timeout=2):
            raise TimeoutError("test did not release the bounded paper command")
        return original_apply(command)

    monkeypatch.setattr(journal, "apply", blocked_apply)

    def paper_worker() -> None:
        try:
            supervisor.apply_synthetic_paper_command(journal, buy)
        except BaseException as exc:  # make thread failures visible in the test thread
            failures.append(exc)

    def stop_worker() -> None:
        try:
            supervisor.emergency_stop()
        except BaseException as exc:
            failures.append(exc)
        finally:
            stop_completed.set()

    paper_thread = threading.Thread(target=paper_worker)
    stop_thread = threading.Thread(target=stop_worker, name="paper-stop-worker")
    paper_thread.start()
    assert callback_entered.wait(timeout=2)
    stop_thread.start()
    assert stop_blocked_on_runtime_lock.wait(timeout=2)
    assert not stop_completed.is_set()
    release_callback.set()
    paper_thread.join(timeout=2)
    stop_thread.join(timeout=2)

    assert not paper_thread.is_alive()
    assert not stop_thread.is_alive()
    assert failures == []
    assert journal.state().position_quantity == Decimal("1")
    assert supervisor.status()["emergency_stop_latched"] is True

    blocked_buy = _command(
        command_id="buy-after-stop",
        side=OrderSide.BUY,
        price=Decimal("5.00"),
        timestamp=_after_last_event(journal),
    )
    with pytest.raises(RuntimeOperationError, match="emergency stop is latched"):
        supervisor.apply_synthetic_paper_command(journal, blocked_buy)
    assert journal_apply_count == 1
    assert len(journal.events()) == 2


def test_fixture_runtime_cannot_start_even_without_latched_stop(tmp_path: Path) -> None:
    supervisor = _runtime(tmp_path / "paper-no-start.sqlite3")

    with pytest.raises(RuntimeOperationError, match="cannot be started"):
        supervisor.start()

    assert supervisor.status()["state"] == "STOPPED"


def test_cli_fixture_demo_does_not_load_dotenv_or_environment_settings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from ov1 import cli
    from ov1.market.deribit.public_http import DeribitPublicHTTP

    database = tmp_path / "paper-cli.sqlite3"

    def forbidden_settings(*_args: object, **_kwargs: object) -> Settings:
        raise AssertionError("fixture CLI must not read environment or dotenv settings")

    monkeypatch.setattr(Settings, "from_env", classmethod(forbidden_settings))
    monkeypatch.setattr(
        DeribitPublicHTTP,
        "call",
        lambda *_args, **_kwargs: pytest.fail("fixture CLI attempted a public HTTP call"),
    )
    monkeypatch.setattr(
        socket,
        "create_connection",
        lambda *_args, **_kwargs: pytest.fail("fixture CLI attempted an external socket"),
    )
    monkeypatch.setattr(
        sys,
        "argv",
        ["ov1", "paper-fixture-demo", "--database", str(database)],
    )
    with pytest.raises(SystemExit) as result:
        cli.main()

    assert result.value.code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["journal"]["cash_usdc"] == "1009.80"
    assert payload["execution_boundary"]["orders_submitted"] == 0
    assert payload["runtime_safety"]["emergency_stop_latched"] is True
