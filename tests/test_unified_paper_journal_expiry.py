from __future__ import annotations

import hashlib
import http.client
import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from ov1.accounting.paper_ledger import (
    PaperIntentRejected,
    PaperJournal,
    PaperJournalIntegrityError,
    PaperOptionExpiry,
)
from ov1.config.settings import Settings
from ov1.domain.enums import OrderMode, OrderSide
from ov1.domain.models import OrderIntent
from ov1.execution.paper import (
    SYNTHETIC_FIXTURE_LABEL,
    SYNTHETIC_LONG_CALL_INSTRUMENT,
    SYNTHETIC_LONG_PUT_INSTRUMENT,
    SYNTHETIC_STRATEGY_ID,
    PaperCommand,
    PaperFill,
    PaperIntent,
    SyntheticBtcUsdcOptionContract,
)
from ov1.runtime.control_api import RuntimeControlServer
from ov1.runtime.store import RuntimeStore
from ov1.runtime.supervisor import SYNTHETIC_FIXTURE_RUNTIME, RuntimeSupervisor
from ov1.settlement.linear_usdc import make_completed_synthetic_twap

_D = Decimal
_FIXTURE_ID = "unified-expiry-fixture-v1"
_SOURCE_IDENTITY = hashlib.sha256(b"UNIFIED_PAPER_JOURNAL_EXPIRY").hexdigest()


def _expiry() -> datetime:
    now = datetime.now(UTC)
    candidate = now.replace(hour=8, minute=0, second=0, microsecond=0)
    return candidate if candidate > now else candidate + timedelta(days=1)


def _settings() -> Settings:
    return Settings(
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


def _open_option(
    journal: PaperJournal,
    *,
    option_type: str = "call",
    strike: str = "100000",
    option_id: str = "option-1",
    quantity: Decimal = _D("0.01"),
    premium_per_btc: Decimal = _D("100"),
    entry_fee: Decimal = _D("0.125"),
) -> PaperCommand:
    state = journal.state()
    timestamp = datetime.fromisoformat(state.last_event_at_utc.replace("Z", "+00:00")) + timedelta(
        microseconds=1
    )
    expiry = _expiry()
    contract = SyntheticBtcUsdcOptionContract(
        option_id=option_id,
        option_type=option_type,  # type: ignore[arg-type]
        strike_usdc_per_btc=_D(strike),
        expiry_utc=expiry,
    )
    instrument = (
        SYNTHETIC_LONG_PUT_INSTRUMENT if option_type == "put" else SYNTHETIC_LONG_CALL_INSTRUMENT
    )
    intent_id = f"buy-{option_id}:intent"
    order = OrderIntent(
        intent_id=intent_id,
        strategy_id=SYNTHETIC_STRATEGY_ID,
        instrument=instrument,
        side=OrderSide.BUY,
        quantity=float(quantity),
        mode=OrderMode.PAPER,
        created_at=timestamp,
    )
    command = PaperCommand(
        intent=PaperIntent(
            command_id=f"buy-{option_id}",
            fixture_id=_FIXTURE_ID,
            order=order,
            quantity=quantity,
            option_contract=contract,
        ),
        fill=PaperFill(
            fill_id=f"fill-{option_id}",
            intent_id=intent_id,
            fixture_id=_FIXTURE_ID,
            instrument=instrument,
            side=OrderSide.BUY,
            quantity=quantity,
            price=premium_per_btc,
            fee=entry_fee,
            timestamp=timestamp,
        ),
    )
    journal.apply(command)
    return command


def _expiry_command(
    contract: SyntheticBtcUsdcOptionContract, price: str
) -> PaperOptionExpiry:
    return PaperOptionExpiry(
        option_id=contract.option_id,
        twap=make_completed_synthetic_twap(
            contract.expiry_utc, (_D(price) for _ in range(450))
        ),
        occurred_at_utc=contract.expiry_utc,
    )


def _journal(path: Path) -> PaperJournal:
    return PaperJournal(
        path,
        session_id="unified-paper-expiry-session",
        fixture_id=_FIXTURE_ID,
        starting_cash=_D("100.00"),
    )


def _sqlite_files_fingerprint(path: Path) -> dict[str, str]:
    files = (path, Path(f"{path}-wal"), Path(f"{path}-shm"))
    return {
        item.name: hashlib.sha256(item.read_bytes()).hexdigest()
        for item in files
        if item.exists()
    }


def test_otm_expiry_reconciles_100_usdc_and_survives_restart(tmp_path: Path) -> None:
    path = tmp_path / "otm.sqlite3"
    journal = _journal(path)
    _open_option(journal)
    opened = journal.state()
    assert opened.cash_balance == _D("98.875")
    assert opened.equity_usdc is None

    command = _expiry_command(opened.option_contract, "90000")  # type: ignore[arg-type]
    result = journal.settle_option_expiry(command)
    assert [event.event_type for event in result.events] == ["PAPER_OPTION_EXPIRED_WORTHLESS"]
    assert result.state.cash_balance == _D("98.8750")
    assert result.state.realized_pnl == _D("-1.125")
    assert result.state.fees_paid == _D("0.125")
    assert result.state.position_quantity == 0
    assert result.state.completed_round_trips == 1
    assert result.state.equity_usdc == _D("98.8750")

    reopened = PaperJournal(path)
    replayed = reopened.state()
    assert replayed.cash_balance == _D("98.8750")
    assert replayed.realized_pnl == _D("-1.125")
    assert replayed.fees_paid == _D("0.125")
    assert replayed.position_quantity == 0
    assert len(reopened.events()) == 3


def test_itm_call_expiry_reconciles_delivery_fee_and_payoff_once(tmp_path: Path) -> None:
    journal = _journal(tmp_path / "itm-call.sqlite3")
    _open_option(journal)
    contract = journal.state().option_contract
    assert contract is not None

    result = journal.settle_option_expiry(_expiry_command(contract, "125000"))
    assert [event.event_type for event in result.events] == [
        "PAPER_OPTION_CONVERTED_TO_FUTURE_AT_STRIKE",
        "PAPER_EXPIRY_FUTURE_CASH_SETTLED",
    ]
    assert result.state.initial_cash == _D("100.00")
    assert result.state.cash_balance == _D("348.6875")
    assert result.state.realized_pnl == _D("248.6875")
    assert result.state.fees_paid == _D("0.3125")
    assert result.state.position_quantity == 0
    assert result.state.equity_usdc == result.state.cash_balance
    conversion = json.loads(result.events[0].payload_json)
    cash_settlement = json.loads(result.events[1].payload_json)
    assert _D(conversion["intrinsic_usdc"]) == _D("250")
    assert _D(conversion["cash_delta"]) == _D("-0.1875")
    assert _D(conversion["contract_multiplier_btc_per_contract"]) == _D("1")
    assert conversion["truth_pack_sha256"]
    assert _D(cash_settlement["future_pnl_usdc"]) == _D("250")
    assert cash_settlement["future_delivery_fee_usdc"] == "0"
    assert result.state.cash_balance == (
        _D("100") - _D("1") - _D("0.125") - _D("0.1875") + _D("250")
    )


def test_itm_put_and_atm_expiry_use_main_paper_journal(tmp_path: Path) -> None:
    put_journal = _journal(tmp_path / "itm-put.sqlite3")
    _open_option(put_journal, option_type="put")
    put_contract = put_journal.state().option_contract
    assert put_contract is not None
    put_state = put_journal.settle_option_expiry(
        _expiry_command(put_contract, "75000")
    ).state
    assert put_state.cash_balance == _D("348.7625")
    assert put_state.realized_pnl == _D("248.7625")
    assert put_state.fees_paid == _D("0.2375")
    assert put_state.position_quantity == 0

    atm_journal = _journal(tmp_path / "atm.sqlite3")
    _open_option(atm_journal)
    atm_contract = atm_journal.state().option_contract
    assert atm_contract is not None
    atm_result = atm_journal.settle_option_expiry(_expiry_command(atm_contract, "100000"))
    assert atm_result.events[0].event_type == "PAPER_OPTION_EXPIRED_ATM"
    assert atm_result.state.cash_balance == _D("98.875")
    assert atm_result.state.fees_paid == _D("0.125")
    assert atm_result.state.position_quantity == 0


def test_settlement_is_idempotent_after_reopen_and_rejects_changed_twap(
    tmp_path: Path,
) -> None:
    path = tmp_path / "duplicate.sqlite3"
    journal = _journal(path)
    _open_option(journal)
    contract = journal.state().option_contract
    assert contract is not None
    command = _expiry_command(contract, "125000")
    first = journal.settle_option_expiry(command)
    reopened = PaperJournal(path)
    repeated = reopened.settle_option_expiry(command)
    assert repeated.already_applied is True
    assert repeated.state.cash_balance == first.state.cash_balance
    assert repeated.state.fees_paid == first.state.fees_paid
    assert len(reopened.events()) == 4

    different = _expiry_command(contract, "126000")
    with pytest.raises(PaperIntentRejected, match="different TWAP evidence"):
        reopened.settle_option_expiry(different)
    assert reopened.state().cash_balance == _D("348.6875")


def test_itm_expiry_append_failure_rolls_back_both_events_and_cash(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    journal = _journal(tmp_path / "rollback.sqlite3")
    _open_option(journal)
    contract = journal.state().option_contract
    assert contract is not None
    command = _expiry_command(contract, "125000")
    original = journal._append_record
    calls = 0

    def fail_second(*args: object, **kwargs: object) -> object:
        nonlocal calls
        calls += 1
        if calls == 2:
            raise RuntimeError("injected failure between conversion and cash settlement")
        return original(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(journal, "_append_record", fail_second)
    with pytest.raises(RuntimeError, match="injected failure"):
        journal.settle_option_expiry(command)
    assert len(journal.events()) == 2
    assert journal.state().cash_balance == _D("98.875")
    assert journal.state().position_quantity == _D("0.01")

    monkeypatch.setattr(journal, "_append_record", original)
    result = journal.settle_option_expiry(command)
    assert result.state.cash_balance == _D("348.6875")
    assert len(journal.events()) == 4


def test_replay_rejects_a_persisted_incomplete_conversion_sequence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    journal = _journal(tmp_path / "incomplete.sqlite3")
    _open_option(journal)
    contract = journal.state().option_contract
    assert contract is not None
    command = _expiry_command(contract, "125000")
    original = journal._append_record
    first_record: dict[str, object] = {}
    calls = 0

    def capture_then_fail(*args: object, **kwargs: object) -> object:
        nonlocal calls
        calls += 1
        if calls == 1:
            first_record.update(kwargs)
            return original(*args, **kwargs)  # type: ignore[arg-type]
        raise RuntimeError("stop after conversion append")

    monkeypatch.setattr(journal, "_append_record", capture_then_fail)
    with pytest.raises(RuntimeError, match="after conversion"):
        journal.settle_option_expiry(command)
    assert len(journal.events()) == 2  # transaction rollback removed conversion

    monkeypatch.setattr(journal, "_append_record", original)
    with journal._connect() as connection:
        connection.execute("BEGIN IMMEDIATE")
        journal._append_record(
            connection,
            session_id=str(first_record["session_id"]),
            command_id=str(first_record["command_id"]),
            event_type=str(first_record["event_type"]),
            occurred_at_utc=first_record["occurred_at_utc"],  # type: ignore[arg-type]
            payload=first_record["payload"],  # type: ignore[arg-type]
            previous_hash=str(first_record["previous_hash"]),
            sequence=int(first_record["sequence"]),
        )
        connection.execute("COMMIT")

    with pytest.raises(PaperJournalIntegrityError, match="incomplete expiry sequence"):
        journal.state()


def test_untyped_legacy_call_cannot_expire_without_contract_metadata(tmp_path: Path) -> None:
    journal = _journal(tmp_path / "legacy-open.sqlite3")
    timestamp = datetime.fromisoformat(journal.state().last_event_at_utc.replace("Z", "+00:00")) + timedelta(
        microseconds=1
    )
    intent_id = "legacy-buy:intent"
    legacy = PaperCommand(
        intent=PaperIntent(
            command_id="legacy-buy",
            fixture_id=_FIXTURE_ID,
            order=OrderIntent(
                intent_id=intent_id,
                strategy_id=SYNTHETIC_STRATEGY_ID,
                instrument=SYNTHETIC_LONG_CALL_INSTRUMENT,
                side=OrderSide.BUY,
                quantity=0.01,
                mode=OrderMode.PAPER,
                created_at=timestamp,
            ),
            quantity=_D("0.01"),
        ),
        fill=PaperFill(
            fill_id="legacy-buy:fill",
            intent_id=intent_id,
            fixture_id=_FIXTURE_ID,
            instrument=SYNTHETIC_LONG_CALL_INSTRUMENT,
            side=OrderSide.BUY,
            quantity=_D("0.01"),
            price=_D("100"),
            fee=_D("0.125"),
            timestamp=timestamp,
        ),
    )
    journal.apply(legacy)
    with pytest.raises(PaperIntentRejected, match="typed paper option"):
        journal.settle_option_expiry(
            PaperOptionExpiry(
                option_id="legacy-buy:fill",
                twap=make_completed_synthetic_twap(
                    _expiry(), (_D("125000") for _ in range(450))
                ),
                occurred_at_utc=_expiry(),
            )
        )


def test_read_only_paper_api_projects_authoritative_expiry_state(tmp_path: Path) -> None:
    database = tmp_path / "api-paper.sqlite3"
    journal = _journal(database)
    _open_option(journal)
    contract = journal.state().option_contract
    assert contract is not None

    supervisor = RuntimeSupervisor(
        RuntimeStore(database),
        settings=_settings(),
        index_reader=lambda: pytest.fail("paper API accessed market data"),
        market_data_source=SYNTHETIC_FIXTURE_RUNTIME,
        market_data_source_identity=_SOURCE_IDENTITY,
    )
    server = RuntimeControlServer(supervisor, port=0)
    server.start_background()
    try:
        connection = http.client.HTTPConnection("127.0.0.1", server.port, timeout=3)
        connection.request("GET", "/api/paper")
        response = connection.getresponse()
        opened_payload = json.loads(response.read())
        connection.close()
        assert response.status == 200
        assert opened_payload["cash_balance"] == "98.875"
        assert opened_payload["equity_usdc"] is None
        assert opened_payload["equity_status"] == "UNKNOWN_OPEN_POSITION_LIQUIDATION_VALUE"
        assert opened_payload["open_positions"][0]["option_type"] == "call"

        journal.settle_option_expiry(_expiry_command(contract, "125000"))
        before_get = _sqlite_files_fingerprint(database)
        connection = http.client.HTTPConnection("127.0.0.1", server.port, timeout=3)
        connection.request("GET", "/api/paper")
        response = connection.getresponse()
        payload = json.loads(response.read())
        connection.close()
        assert response.status == 200
        assert _D(payload["cash_balance"]) == _D("348.6875")
        assert _D(payload["equity_usdc"]) == _D("348.6875")
        assert _D(payload["realized_fixture_pnl"]) == _D("248.6875")
        assert _D(payload["synthetic_fees"]) == _D("0.3125")
        assert payload["open_positions"] == []
        assert payload["settlement_status"] == "SETTLED"
        assert [item["event_type"] for item in payload["event_history"]][-2:] == [
            "PAPER_OPTION_CONVERTED_TO_FUTURE_AT_STRIKE",
            "PAPER_EXPIRY_FUTURE_CASH_SETTLED",
        ]
        assert all(
            item["payload"]["provenance"] == SYNTHETIC_FIXTURE_LABEL
            for item in payload["event_history"][1:]
        )
        assert _sqlite_files_fingerprint(database) == before_get
    finally:
        supervisor.stop()
        server.close()
