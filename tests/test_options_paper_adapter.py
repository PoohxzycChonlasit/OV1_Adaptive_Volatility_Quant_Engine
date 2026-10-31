from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Literal

import pytest

from ov1.accounting.paper_ledger import PaperJournal, PaperJournalIntegrityError
from ov1.execution.economics import FillState, load_public_standard_option_fee_schedule
from ov1.execution.options_paper_adapter import (
    BTC_USDC_OPTION_RULES_VERSION,
    BtcUsdcLinearOptionRules,
    BtcUsdcOptionBookFixture,
    OptionPriceTickStep,
    OptionsPaperAdapterError,
    apply_btc_usdc_option_fixture_decision,
)
from ov1.market.data import (
    BookLevel,
    NormalizedCaptureEvent,
    NormalizedIndexPrice,
    NormalizedInstrument,
    NormalizedMarketRecord,
    NormalizedOptionBook,
    normalized_record_id,
)
from ov1.runtime.paper_session import apply_btc_usdc_options_fixture_decision

ROOT = Path(__file__).resolve().parents[1]
TRUTH_PACK = ROOT / "configs/market_truth/deribit_btc_usdc.yaml"
D = Decimal
FIXTURE_ID = "btc-usdc-option-fixture-v1"
T0 = datetime.now(UTC).replace(microsecond=0) + timedelta(hours=1)
EXPIRY = (T0 + timedelta(days=1)).replace(hour=8, minute=0, second=0, microsecond=0)
OPTION_ID = f"BTC_USDC-{EXPIRY.strftime('%d%b%y').upper()}-100000-C"


def _record(
    payload: object,
    sequence: int,
    timestamp: datetime,
    *,
    artifact_sha: str | None = None,
    session_id: str | None = None,
    source_channel: str | None = None,
    exchange_time: datetime | None = None,
    received_time: datetime | None = None,
    ingested_time: datetime | None = None,
    available_time: datetime | None = None,
    product_scope: str = "BTC_LINEAR_USDC_OPTIONS",
) -> NormalizedMarketRecord:
    session = session_id or f"SYNTHETIC_FIXTURE:{FIXTURE_ID}"
    artifact_id = f"SYNTHETIC_FIXTURE:{FIXTURE_ID}:records.json"
    raw_artifact_sha = artifact_sha or hashlib.sha256(artifact_id.encode()).hexdigest()
    raw_hash = hashlib.sha256(f"{FIXTURE_ID}:raw:{sequence}".encode()).hexdigest()
    record_id = normalized_record_id(
        capture_session_id=session,
        raw_artifact_id=artifact_id,
        raw_artifact_sha256=raw_artifact_sha,
        raw_record_sequence=sequence,
        raw_record_sha256=raw_hash,
        item_index=0,
    )
    stamp = timestamp
    exchange = exchange_time or stamp
    received = received_time or (stamp + timedelta(milliseconds=1))
    ingested = ingested_time or (stamp + timedelta(milliseconds=2))
    available = available_time or (stamp + timedelta(milliseconds=3))
    payload_instrument = getattr(payload, "instrument_id", None)
    return NormalizedMarketRecord(
        record_id=record_id,
        capture_session_id=session,
        product_scope=product_scope,
        source_channel_or_method=source_channel or "SYNTHETIC_FIXTURE:normalized",
        instrument_id=payload_instrument,
        raw_artifact_id=artifact_id,
        raw_artifact_sha256=raw_artifact_sha,
        raw_record_sequence=sequence,
        raw_record_sha256=raw_hash,
        raw_payload_sha256=hashlib.sha256(f"{FIXTURE_ID}:payload:{sequence}".encode()).hexdigest(),
        item_index=0,
        event_time=stamp,
        published_time=stamp,
        exchange_time=exchange,
        received_time=received,
        ingested_time=ingested,
        available_to_strategy_time=available,
        payload=payload,
    )


def _instrument(
    *,
    instrument_id: str = OPTION_ID,
    option_type: str = "call",
    strike: Decimal = D("100000"),
    expiry: datetime = EXPIRY,
    base: str = "BTC",
    quote: str = "USDC",
    settlement: str = "USDC",
    contract_size: Decimal = D("1"),
    minimum: Decimal = D("0.01"),
    tick: Decimal = D("5"),
    state: str = "open",
) -> NormalizedMarketRecord:
    payload = NormalizedInstrument(
        record_type="instrument",
        instrument_id=instrument_id,
        product_kind="option",
        base_currency=base,
        quote_currency=quote,
        settlement_currency=settlement,
        option_type=option_type,
        strike=strike,
        expiration_time_utc=expiry,
        creation_time_utc=T0 - timedelta(days=2),
        contract_size=contract_size,
        min_trade_amount=minimum,
        tick_size=tick,
        state=state,
    )
    return _record(payload, 1, T0 - timedelta(seconds=2))


def _index(*, price: Decimal = D("100000"), timestamp: datetime | None = None) -> NormalizedMarketRecord:
    stamp = timestamp or (T0 - timedelta(milliseconds=20))
    return _record(
        NormalizedIndexPrice(record_type="index_price", index_name="btc_usdc", price=price),
        2,
        stamp,
    )


def _book(
    sequence: int,
    timestamp: datetime,
    *,
    bids: tuple[tuple[str, str], ...] = (("4900", "0.01"),),
    asks: tuple[tuple[str, str], ...] = (("5000", "0.005"), ("5100", "0.005")),
    change_id: int = 101,
    prev_change_id: int | None = None,
    instrument_id: str = OPTION_ID,
    product_scope: str = "BTC_LINEAR_USDC_OPTIONS",
    exchange_time: datetime | None = None,
    received_time: datetime | None = None,
    available_time: datetime | None = None,
    session_id: str | None = None,
    source_channel: str | None = None,
) -> NormalizedMarketRecord:
    payload = NormalizedOptionBook(
        record_type="option_book",
        instrument_id=instrument_id,
        bids=tuple(BookLevel(price=D(price), amount=D(amount)) for price, amount in bids),
        asks=tuple(BookLevel(price=D(price), amount=D(amount)) for price, amount in asks),
        change_id=change_id,
        prev_change_id=prev_change_id,
    )
    return _record(
        payload,
        sequence,
        timestamp,
        product_scope=product_scope,
        exchange_time=exchange_time,
        received_time=received_time,
        available_time=available_time,
        session_id=session_id,
        source_channel=source_channel,
    )


def _rules(
    *, minimum: str = "0.01", increment: str = "0.01", contract_size: str = "1"
) -> BtcUsdcLinearOptionRules:
    return BtcUsdcLinearOptionRules(
        version=BTC_USDC_OPTION_RULES_VERSION,
        contract_size_btc_per_contract=D(contract_size),
        minimum_quantity_btc=D(minimum),
        quantity_increment_btc=D(increment),
        price_tick_steps=(
            OptionPriceTickStep(D("1000"), D("5")),
            OptionPriceTickStep(None, D("20")),
        ),
    )


def _fixture(
    *,
    instrument: NormalizedMarketRecord | None = None,
    index: NormalizedMarketRecord | None = None,
    books: tuple[NormalizedMarketRecord, ...] | None = None,
    rules: BtcUsdcLinearOptionRules | None = None,
    fee_schedule=True,
    is_daily_expiry: bool | None = True,
    lifecycle: tuple[NormalizedMarketRecord, ...] = (),
    max_quote_age: timedelta = timedelta(seconds=2),
) -> BtcUsdcOptionBookFixture:
    if books is None:
        first_stamp = T0 + timedelta(milliseconds=3)
        second_stamp = T0 + timedelta(seconds=1, milliseconds=3)
        books = (
            _book(3, T0, available_time=first_stamp),
            _book(
                4,
                T0 + timedelta(seconds=1),
                bids=(("5200", "0.004"), ("5100", "0.006")),
                asks=(("5300", "0.01"),),
                change_id=102,
                prev_change_id=101,
                available_time=second_stamp,
            ),
        )
    return BtcUsdcOptionBookFixture(
        fixture_id=FIXTURE_ID,
        instrument_record=instrument or _instrument(),
        index_record=index or _index(),
        book_records=books,
        rules=rules or _rules(),
        fee_schedule=(
            load_public_standard_option_fee_schedule(TRUTH_PACK) if fee_schedule else None
        ),
        is_daily_expiry=is_daily_expiry,
        lifecycle_records=lifecycle,
        max_quote_age=max_quote_age,
    )


def _journal(path: Path) -> PaperJournal:
    return PaperJournal(
        path,
        session_id="options-fixture-paper-session",
        fixture_id=FIXTURE_ID,
        starting_cash=D("100.00"),
    )


def _apply(
    journal: PaperJournal,
    fixture: BtcUsdcOptionBookFixture,
    *,
    action: Literal["BUY", "CLOSE", "NO_TRADE"] = "BUY",
    quantity: Decimal = D("0.01"),
    book_index: int = 0,
    decision_time: datetime | None = None,
    reason: str = "SYNTHETIC_FIXTURE_DECISION",
):
    time = decision_time or fixture.book_records[book_index].available_to_strategy_time
    # Adapter tests exercise mechanical fixture fills; the runtime wrapper adds
    # the separate bankroll/risk-authority gate.
    return apply_btc_usdc_option_fixture_decision(
        journal,
        fixture,
        action=action,
        quantity_btc=quantity,
        book_index=book_index,
        decision_at_utc=time,
        reason_code=reason,
    )


def test_minimum_lot_buy_walks_asks_and_reconciles_100_usdc(tmp_path: Path) -> None:
    fixture = _fixture()
    journal = _journal(tmp_path / "buy.sqlite3")

    result = _apply(journal, fixture)

    assert result.status == "PAPER_FILLED"
    assert result.action == "BUY"
    assert result.market_fill is not None
    assert result.market_fill.state is FillState.FULL_FILL
    assert result.market_fill.vwap_usdc_per_btc == D("5050")
    assert result.premium_amount_usdc == D("50.50")
    assert result.fee_amount_usdc == D("0.300000")
    assert result.cash_usdc == D("49.200000")
    assert result.position_quantity_btc == D("0.01")
    assert result.equity_usdc is None
    assert result.fees_paid_usdc == D("0.300000")
    assert result.spread_cost_usdc == D("0.500")
    assert result.book_walk_cost_usdc == D("0.500")
    assert result.decision.fill_event is not None
    assert result.decision.fill_event.event_type == "PAPER_BUY_OPEN"
    assert len(journal.events()) == 3


def test_sell_walks_bids_and_round_trip_reconciles_fees_and_pnl(tmp_path: Path) -> None:
    fixture = _fixture()
    journal = _journal(tmp_path / "round-trip.sqlite3")
    entry = _apply(journal, fixture)
    exit_time = fixture.book_records[1].available_to_strategy_time

    result = _apply(
        journal,
        fixture,
        action="CLOSE",
        book_index=1,
        decision_time=exit_time,
    )

    assert entry.cash_usdc == D("49.200000")
    assert result.status == "PAPER_FILLED"
    assert result.market_fill is not None
    assert result.market_fill.vwap_usdc_per_btc == D("5140")
    assert result.premium_amount_usdc == D("51.40")
    assert result.fee_amount_usdc == D("0.300000")
    assert result.cash_usdc == D("100.300000")
    assert result.position_quantity_btc == D("0")
    assert result.fees_paid_usdc == D("0.600000")
    assert result.realized_pnl_usdc == D("0.300000")
    assert result.equity_usdc == D("100.300000")
    assert result.decision.fill_event is not None
    assert result.decision.fill_event.event_type == "PAPER_SELL_CLOSE"
    assert [event.event_type for event in journal.events()].count("PAPER_BUY_OPEN") == 1
    assert [event.event_type for event in journal.events()].count("PAPER_SELL_CLOSE") == 1


def test_small_premium_obeys_public_fee_cap(tmp_path: Path) -> None:
    small = _book(
        3,
        T0,
        bids=(("95", "0.01"),),
        asks=(("100", "0.01"),),
        available_time=T0 + timedelta(milliseconds=3),
    )
    fixture = _fixture(books=(small,))
    result = _apply(_journal(tmp_path / "fee-cap.sqlite3"), fixture)

    assert result.premium_amount_usdc == D("1.00")
    assert result.fee_amount_usdc == D("0.12500")
    assert result.cash_usdc == D("98.87500")


def test_unaffordable_minimum_lot_persists_no_trade_without_fill(tmp_path: Path) -> None:
    expensive = _book(
        3,
        T0,
        bids=(("11980", "0.01"),),
        asks=(("12000", "0.01"),),
        available_time=T0 + timedelta(milliseconds=3),
    )
    fixture = _fixture(books=(expensive,))
    journal = _journal(tmp_path / "unaffordable.sqlite3")

    result = _apply(journal, fixture)

    assert result.status == "NO_TRADE"
    assert result.reason_code == "INSUFFICIENT_100_USDC_PAPER_CASH"
    assert result.premium_amount_usdc == D("120.00")
    assert result.fee_amount_usdc == D("0.300000")
    assert result.cash_usdc == D("100.00")
    assert result.position_quantity_btc == 0
    assert result.decision.fill_event is None
    assert [event.event_type for event in journal.events()] == ["SESSION_OPENED", "PAPER_DECISION"]


def test_bad_quantity_increment_is_no_trade(tmp_path: Path) -> None:
    journal = _journal(tmp_path / "bad-quantity.sqlite3")
    result = _apply(journal, _fixture(), quantity=D("0.015"))
    assert result.status == "NO_TRADE"
    assert result.reason_code == "QUANTITY_BELOW_MINIMUM_OR_INCREMENT"
    assert result.cash_usdc == D("100.00")
    assert result.decision.fill_event is None


def test_valid_quantity_increment_can_differ_from_minimum_lot(tmp_path: Path) -> None:
    rules = _rules(minimum="0.01", increment="0.005")
    book = _book(
        3,
        T0,
        asks=(("5000", "0.005"), ("5100", "0.005"), ("5200", "0.005")),
    )
    fixture = _fixture(rules=rules, books=(book,))
    result = _apply(_journal(tmp_path / "valid-step.sqlite3"), fixture, quantity=D("0.015"))
    assert result.status == "PAPER_FILLED"
    assert result.position_quantity_btc == D("0.015")


@pytest.mark.parametrize(
    ("instrument", "expected_reason"),
    [
        (_instrument(base="ETH"), "INSTRUMENT_CURRENCY_OR_PRODUCT_MISMATCH"),
        (_instrument(option_type="put"), "INSTRUMENT_OPTION_TYPE_STRIKE_OR_EXPIRY_MISMATCH"),
        (_instrument(strike=D("90000")), "INSTRUMENT_OPTION_TYPE_STRIKE_OR_EXPIRY_MISMATCH"),
        (_instrument(contract_size=D("0.1")), "CONTRACT_MULTIPLIER_MISMATCH"),
        (
            _instrument(minimum=D("0.02")),
            "MINIMUM_LOT_METADATA_MISMATCH",
        ),
    ],
)
def test_instrument_contract_metadata_rejections_are_durable_no_trade(
    tmp_path: Path,
    instrument: NormalizedMarketRecord,
    expected_reason: str,
) -> None:
    fixture = _fixture(instrument=instrument)
    result = _apply(_journal(tmp_path / f"metadata-{expected_reason}.sqlite3"), fixture)
    assert result.status == "NO_TRADE"
    assert result.reason_code == expected_reason
    assert result.decision.fill_event is None
    assert result.cash_usdc == D("100.00")


def test_option_price_off_tick_is_no_trade(tmp_path: Path) -> None:
    off_tick = _book(
        3,
        T0,
        bids=(("4900", "0.01"),),
        asks=(("5105", "0.01"),),
        available_time=T0 + timedelta(milliseconds=3),
    )
    result = _apply(_journal(tmp_path / "off-tick.sqlite3"), _fixture(books=(off_tick,)))
    assert result.reason_code == "OPTION_PRICE_OFF_TICK"
    assert result.status == "NO_TRADE"
    assert result.cash_usdc == D("100.00")


def test_missing_side_is_rejected_without_fill(tmp_path: Path) -> None:
    no_bid = _book(
        3,
        T0,
        bids=(),
        asks=(("5000", "0.01"),),
        available_time=T0 + timedelta(milliseconds=3),
    )
    result = _apply(_journal(tmp_path / "one-sided.sqlite3"), _fixture(books=(no_bid,)))
    assert result.status == "NO_TRADE"
    assert result.reason_code == "TWO_SIDED_BOOK_REQUIRED"


def test_crossed_or_locked_book_is_no_trade(tmp_path: Path) -> None:
    crossed = _book(
        3,
        T0,
        bids=(("5200", "0.01"),),
        asks=(("5200", "0.01"),),
        available_time=T0 + timedelta(milliseconds=3),
    )
    result = _apply(_journal(tmp_path / "crossed.sqlite3"), _fixture(books=(crossed,)))
    assert result.reason_code == "CROSSED_OR_LOCKED_BOOK"
    assert result.status == "NO_TRADE"


def test_stale_book_is_no_trade(tmp_path: Path) -> None:
    fixture = _fixture()
    book_time = fixture.book_records[0].available_to_strategy_time
    result = _apply(
        _journal(tmp_path / "stale.sqlite3"),
        fixture,
        decision_time=book_time + timedelta(seconds=3),
    )
    assert result.reason_code == "STALE_OPTION_BOOK"
    assert result.status == "NO_TRADE"


def test_gapped_book_sequence_is_no_trade(tmp_path: Path) -> None:
    first = _book(3, T0, available_time=T0 + timedelta(milliseconds=3))
    second = _book(
        4,
        T0 + timedelta(seconds=1),
        bids=(("5200", "0.01"),),
        asks=(("5300", "0.01"),),
        change_id=104,
        prev_change_id=103,
        available_time=T0 + timedelta(seconds=1, milliseconds=3),
    )
    result = _apply(
        _journal(tmp_path / "gap.sqlite3"),
        _fixture(books=(first, second)),
        book_index=1,
        decision_time=second.available_to_strategy_time,
    )
    assert result.reason_code == "BOOK_SEQUENCE_GAP"
    assert result.status == "NO_TRADE"


def test_insufficient_depth_keeps_position_open_on_failed_close(tmp_path: Path) -> None:
    first = _book(3, T0, available_time=T0 + timedelta(milliseconds=3))
    second = _book(
        4,
        T0 + timedelta(seconds=1),
        bids=(("5200", "0.005"),),
        asks=(("5300", "0.01"),),
        change_id=102,
        prev_change_id=101,
        available_time=T0 + timedelta(seconds=1, milliseconds=3),
    )
    fixture = _fixture(books=(first, second))
    journal = _journal(tmp_path / "insufficient-close.sqlite3")
    _apply(journal, fixture)

    result = _apply(
        journal,
        fixture,
        action="CLOSE",
        book_index=1,
        decision_time=second.available_to_strategy_time,
    )

    assert result.status == "NO_TRADE"
    assert result.reason_code == "INSUFFICIENT_VISIBLE_BOOK_DEPTH"
    assert result.market_fill is not None
    assert result.market_fill.state in {FillState.PARTIAL_FILL, FillState.INSUFFICIENT_DEPTH}
    assert result.cash_usdc == D("49.200000")
    assert result.position_quantity_btc == D("0.01")
    assert result.equity_usdc is None
    assert [event.event_type for event in journal.events()].count("PAPER_SELL_CLOSE") == 0


def test_missing_fee_schedule_fails_closed(tmp_path: Path) -> None:
    fixture = _fixture(fee_schedule=False)
    result = _apply(_journal(tmp_path / "missing-fee.sqlite3"), fixture)
    assert result.status == "NO_TRADE"
    assert result.reason_code == "VERSIONED_FEE_SCHEDULE_REQUIRED"
    assert result.cash_usdc == D("100.00")
    assert result.decision.fill_event is None


def test_missing_expiry_class_fails_closed_without_opening_position(tmp_path: Path) -> None:
    journal = _journal(tmp_path / "missing-expiry-class.sqlite3")
    result = _apply(journal, _fixture(is_daily_expiry=None))
    assert result.status == "NO_TRADE"
    assert result.reason_code == "OPTION_EXPIRY_CLASS_REQUIRED"
    assert result.cash_usdc == D("100.00")
    assert result.position_quantity_btc == 0
    assert journal.state().option_contract is None


def test_explicit_non_daily_expiry_class_is_retained_in_paperjournal(tmp_path: Path) -> None:
    journal = _journal(tmp_path / "non-daily-expiry.sqlite3")
    result = _apply(journal, _fixture(is_daily_expiry=False))
    assert result.status == "PAPER_FILLED"
    contract = journal.state().option_contract
    assert contract is not None
    assert contract.is_daily_expiry is False


def test_noncausal_record_timestamp_fails_closed(tmp_path: Path) -> None:
    bad = _book(
        3,
        T0,
        available_time=T0 + timedelta(milliseconds=3),
        exchange_time=T0 + timedelta(milliseconds=2),
        received_time=T0 + timedelta(milliseconds=1),
    )
    result = _apply(_journal(tmp_path / "noncausal.sqlite3"), _fixture(books=(bad,)))
    assert result.status == "NO_TRADE"
    assert result.reason_code == "NONCAUSAL_RECORD_TIMESTAMP_ORDER"
    assert result.cash_usdc == D("100.00")


def test_noncausal_instrument_metadata_fails_closed(tmp_path: Path) -> None:
    bad = _record(
        _instrument().payload,
        1,
        T0 - timedelta(seconds=2),
        exchange_time=T0,
        received_time=T0 - timedelta(seconds=2) + timedelta(milliseconds=1),
    )
    journal = _journal(tmp_path / "noncausal-instrument.sqlite3")
    result = _apply(journal, _fixture(instrument=bad))
    assert result.status == "NO_TRADE"
    assert result.reason_code == "INSTRUMENT_NONCAUSAL_RECORD_TIMESTAMP_ORDER"
    assert result.cash_usdc == D("100.00")
    assert result.position_quantity_btc == 0


def test_capture_gap_event_blocks_decision(tmp_path: Path) -> None:
    gap_payload = NormalizedCaptureEvent(
        record_type="capture_event",
        lifecycle_kind="BOOK_GAP",
        continuity_id="synthetic-continuity",
        gap_class="GAP_EXACT",
        gap_first_missing_id=101,
        gap_last_missing_id=101,
        details_json="synthetic fixture gap",
    )
    gap = _record(gap_payload, 3, T0)
    first = _book(4, T0, available_time=T0 + timedelta(milliseconds=3))
    fixture = _fixture(books=(first,), lifecycle=(gap,))
    result = _apply(_journal(tmp_path / "capture-gap.sqlite3"), fixture)
    assert result.status == "NO_TRADE"
    assert result.reason_code == "CAPTURE_GAP_PRESENT"


def test_non_synthetic_provenance_is_rejected_without_journal_event(tmp_path: Path) -> None:
    realish = _book(
        3,
        T0,
        session_id="capture-actual-looking",
        source_channel="book.BTC_USDC-24OCT26-100000-C.none.10.100ms",
        available_time=T0 + timedelta(milliseconds=3),
    )
    fixture = _fixture(books=(realish,))
    journal = _journal(tmp_path / "provenance.sqlite3")
    before = tuple(event.event_hash for event in journal.events())

    with pytest.raises(OptionsPaperAdapterError, match="explicit synthetic provenance"):
        _apply(journal, fixture)

    assert tuple(event.event_hash for event in journal.events()) == before


def test_wrong_bankroll_is_rejected_without_fabricating_a_100_usdc_session(tmp_path: Path) -> None:
    journal = PaperJournal(
        tmp_path / "wrong-bankroll.sqlite3",
        session_id="wrong-bankroll-session",
        fixture_id=FIXTURE_ID,
        starting_cash=D("1000.00"),
    )
    with pytest.raises(OptionsPaperAdapterError, match="exactly 100.00 USDC"):
        _apply(journal, _fixture())
    assert journal.state().initial_cash == D("1000.00")
    assert len(journal.events()) == 1


def test_duplicate_entry_is_idempotent_after_journal_reopen(tmp_path: Path) -> None:
    fixture = _fixture()
    database = tmp_path / "duplicate.sqlite3"
    first_journal = _journal(database)
    first = _apply(first_journal, fixture)
    journal_after_reopen = PaperJournal(database)

    replay = _apply(journal_after_reopen, fixture)

    assert replay.status == "PAPER_FILLED"
    assert replay.decision.already_applied is True
    assert replay.decision.decision_event.event_hash == first.decision.decision_event.event_hash
    assert replay.decision.fill_event is not None
    assert first.decision.fill_event is not None
    assert replay.decision.fill_event.event_hash == first.decision.fill_event.event_hash
    assert replay.cash_usdc == D("49.200000")
    assert replay.fees_paid_usdc == D("0.300000")
    assert len(journal_after_reopen.events()) == 3


def test_two_process_restart_preserves_source_command_and_ledger_once(tmp_path: Path) -> None:
    fixture = _fixture()
    database = tmp_path / "two-process.sqlite3"
    first_process_journal = _journal(database)
    entry = _apply(first_process_journal, fixture)
    fixture_json = tmp_path / "fixture.json"
    fixture_json.write_text(
        json.dumps(
            {
                "fixture_id": fixture.fixture_id,
                "instrument_record": fixture.instrument_record.model_dump(mode="json"),
                "index_record": fixture.index_record.model_dump(mode="json"),
                "book_records": [record.model_dump(mode="json") for record in fixture.book_records],
                "is_daily_expiry": fixture.is_daily_expiry,
                "rules": {
                    "version": fixture.rules.version,
                    "contract_size": str(fixture.rules.contract_size_btc_per_contract),
                    "minimum": str(fixture.rules.minimum_quantity_btc),
                    "increment": str(fixture.rules.quantity_increment_btc),
                    "tick_steps": [
                        [
                            None
                            if step.through_price_inclusive is None
                            else str(step.through_price_inclusive),
                            str(step.tick_size_usdc_per_btc),
                        ]
                        for step in fixture.rules.price_tick_steps
                    ],
                },
            },
            sort_keys=True,
        ),
        encoding="utf-8",
    )
    child = r"""
import json, os, sys
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from ov1.accounting.paper_ledger import PaperJournal
from ov1.execution.economics import load_public_standard_option_fee_schedule
from ov1.execution.options_paper_adapter import BtcUsdcLinearOptionRules, BtcUsdcOptionBookFixture, OptionPriceTickStep, apply_btc_usdc_option_fixture_decision
from ov1.market.data import NormalizedMarketRecord
data=json.loads(Path(sys.argv[2]).read_text(encoding="utf-8"))
rules_data=data["rules"]
rules=BtcUsdcLinearOptionRules(version=rules_data["version"], contract_size_btc_per_contract=Decimal(rules_data["contract_size"]), minimum_quantity_btc=Decimal(rules_data["minimum"]), quantity_increment_btc=Decimal(rules_data["increment"]), price_tick_steps=tuple(OptionPriceTickStep(None if row[0] is None else Decimal(row[0]), Decimal(row[1])) for row in rules_data["tick_steps"]))
fee=load_public_standard_option_fee_schedule(Path("configs/market_truth/deribit_btc_usdc.yaml"))
fixture=BtcUsdcOptionBookFixture(fixture_id=data["fixture_id"], instrument_record=NormalizedMarketRecord.model_validate_json(json.dumps(data["instrument_record"])), index_record=NormalizedMarketRecord.model_validate_json(json.dumps(data["index_record"])), book_records=tuple(NormalizedMarketRecord.model_validate_json(json.dumps(row)) for row in data["book_records"]), rules=rules, fee_schedule=fee, is_daily_expiry=data["is_daily_expiry"])
journal=PaperJournal(Path(sys.argv[1]))
buy=apply_btc_usdc_option_fixture_decision(journal, fixture, action="BUY", quantity_btc=Decimal("0.01"), book_index=0, decision_at_utc=datetime.fromisoformat(data["book_records"][0]["available_to_strategy_time"].replace("Z", "+00:00")))
close_time=datetime.fromisoformat(data["book_records"][1]["available_to_strategy_time"].replace("Z", "+00:00"))
closed=apply_btc_usdc_option_fixture_decision(journal, fixture, action="CLOSE", quantity_btc=Decimal("0.01"), book_index=1, decision_at_utc=close_time)
print(json.dumps({"pid":os.getpid(),"duplicate_buy":buy.decision.already_applied,"close_already_applied":closed.decision.already_applied,"run_id":journal.state().session_id,"cash":str(journal.state().cash_balance),"fees":str(journal.state().fees_paid),"position":str(journal.state().position_quantity),"pnl":str(journal.state().realized_pnl),"event_count":len(journal.events())},sort_keys=True))
"""
    env = os.environ.copy()
    src_path = str(ROOT / "src")
    env["PYTHONPATH"] = src_path + os.pathsep + env.get("PYTHONPATH", "")
    completed = subprocess.run(
        [sys.executable, "-c", child, str(database), str(fixture_json)],
        cwd=ROOT,
        env=env,
        capture_output=True,
        check=False,
        text=True,
        timeout=30,
    )

    assert completed.returncode == 0, completed.stderr
    recovered = json.loads(completed.stdout.strip())
    state = PaperJournal(database).state()
    events = PaperJournal(database).events()
    assert recovered["pid"] != os.getpid()
    assert recovered["duplicate_buy"] is True
    assert recovered["close_already_applied"] is False
    assert recovered["run_id"] == "options-fixture-paper-session"
    assert recovered["cash"] == "100.300000"
    assert recovered["fees"] == "0.600000"
    assert recovered["position"] == "0"
    assert recovered["pnl"] == "0.300000"
    assert recovered["event_count"] == 5
    assert state.cash_balance == D("100.300000")
    assert state.equity_usdc == D("100.300000")
    assert state.position_quantity == 0
    assert state.fees_paid == D("0.600000")
    assert state.realized_pnl == D("0.300000")
    assert len([event for event in events if event.event_type == "PAPER_BUY_OPEN"]) == 1
    assert len([event for event in events if event.event_type == "PAPER_SELL_CLOSE"]) == 1
    assert len({event.command_id for event in events}) == len(events)
    assert entry.decision.fill_event is not None


def test_conflicting_replay_identity_fails_closed(tmp_path: Path) -> None:
    fixture = _fixture()
    journal = _journal(tmp_path / "identity-mismatch.sqlite3")
    _apply(journal, fixture)
    changed_rules = _rules(minimum="0.01", increment="0.005")
    changed_fixture = _fixture(rules=changed_rules)
    second_book = changed_fixture.book_records[1]
    # Same journal/source fixture ID, but a different durable assumptions identity.
    with pytest.raises(PaperJournalIntegrityError, match="source identity changed"):
        _apply(
            journal,
            changed_fixture,
            action="CLOSE",
            book_index=1,
            decision_time=second_book.available_to_strategy_time,
        )


def test_changed_normalized_book_payload_fails_closed_even_if_lineage_id_reused(
    tmp_path: Path,
) -> None:
    original = _fixture()
    journal = _journal(tmp_path / "changed-book-payload.sqlite3")
    _apply(journal, original)
    changed_first_book = _book(
        3,
        T0,
        asks=(("5000", "0.004"), ("5100", "0.006")),
        available_time=T0 + timedelta(milliseconds=3),
    )
    changed = _fixture(books=(changed_first_book, original.book_records[1]))
    assert changed_first_book.record_id == original.book_records[0].record_id
    with pytest.raises(PaperJournalIntegrityError, match="source identity changed"):
        _apply(journal, changed)


def test_fee_schedule_is_explicitly_public_scenario_not_account_fee(tmp_path: Path) -> None:
    result = _apply(_journal(tmp_path / "fee-state.sqlite3"), _fixture())
    assert result.fee_assessment is not None
    assert result.fee_assessment.account_tier_state == "ACCOUNT_SPECIFIC_UNVERIFIED"
    assert result.fee_assessment.schedule_id == "DERIBIT_PUBLIC_STANDARD_OPTION_SCENARIO"
    assert result.fee_assessment.schedule_version
    assert result.fee_assessment.scenario_amount_usdc == D("0.300000")


def test_runtime_wrapper_persists_no_trade_when_entry_risk_policy_is_missing(
    tmp_path: Path,
) -> None:
    fixture = _fixture()
    journal = _journal(tmp_path / "runtime-risk-gate.sqlite3")

    result = apply_btc_usdc_options_fixture_decision(
        journal,
        fixture,
        action="BUY",
        quantity_btc=D("0.01"),
        book_index=0,
        decision_at_utc=fixture.book_records[0].available_to_strategy_time,
    )

    assert result.status == "NO_TRADE"
    assert result.action == "NO_TRADE"
    assert result.reason_code == "RISK_POLICY_INPUTS_INCOMPLETE"
    assert result.market_fill is None
    assert journal.state().cash_balance == D("100.00")
    assert journal.state().position_quantity == 0
    assert [event.event_type for event in journal.events()] == [
        "SESSION_OPENED",
        "PAPER_DECISION",
    ]


def test_runtime_wrapper_allows_risk_reducing_close_without_entry_sizing_policy(
    tmp_path: Path,
) -> None:
    fixture = _fixture()
    journal = _journal(tmp_path / "runtime-close-gate.sqlite3")
    _apply(journal, fixture)

    result = apply_btc_usdc_options_fixture_decision(
        journal,
        fixture,
        action="CLOSE",
        quantity_btc=D("999"),
        book_index=1,
        decision_at_utc=fixture.book_records[1].available_to_strategy_time,
    )

    assert result.status == "PAPER_FILLED"
    assert result.action == "CLOSE"
    assert result.position_quantity_btc == 0
    assert journal.state().position_quantity == 0
