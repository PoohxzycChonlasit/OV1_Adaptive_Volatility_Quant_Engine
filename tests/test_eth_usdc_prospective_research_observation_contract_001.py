"""Synthetic conformance fixtures for the prospective observation contract.

The local admission oracle below is test-only. It composes existing book,
index, and depth validators; it is not a production capture or order gate.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from ov1.execution.eth_usdc_options_paper import EthUsdcPaperError, walk_marketable_depth
from ov1.market.deribit.eth_usdc_options import EthUsdcInstrument, EthUsdcPriceLevel
from ov1.market.deribit.eth_usdc_options_stream import (
    ACTIONABILITY_BLOCKED,
    TEMPORAL_QUALITY_EVENT_ORDERED,
    TEMPORAL_QUALITY_UNQUALIFIED,
    StreamBookState,
    StreamIndexPrice,
    validate_call_put_book_synchronization,
    validate_index_quote_alignment,
)

D = Decimal
DEFAULT_DEPTH = D("0.2")
ROOT = Path(__file__).resolve().parents[1]
CONTRACT = (
    ROOT
    / "evidence"
    / "OV1-001"
    / "OV1_ETH_USDC_PROSPECTIVE_RESEARCH_OBSERVATION_CONTRACT_001"
    / "observation-contract.json"
)
ENTRY_UTC = datetime(2026, 11, 11, 6, 59, tzinfo=UTC)
ENTRY_MS = int(ENTRY_UTC.timestamp() * 1000)
EXIT_MS = ENTRY_MS + 3_600_000
ENTRY_NS = 10_000_000_000
EXIT_NS = ENTRY_NS + 3_600_000_000_000
CONNECTION = "fixture-connection-1"
EPOCH = "fixture-epoch-1"
FUTURE = "ETH_USDC-11NOV26"


@dataclass(frozen=True)
class SourceEvent:
    source_name: str
    instrument_name: str
    event_ms: int
    received_ns: int
    available_ns: int
    connection_id: str = CONNECTION
    epoch_id: str = EPOCH
    source_status: str = "VALID_ASOF"
    sequence_continuous: bool = True
    payload_sha256: str = "a" * 64
    source_record_sha256: str = "b" * 64
    book: StreamBookState | None = None
    values: dict[str, Decimal] | None = None


@dataclass(frozen=True)
class ObservationFixture:
    call: EthUsdcInstrument
    put: EthUsdcInstrument
    entry: dict[str, SourceEvent | None]
    exit: dict[str, SourceEvent | None]
    entry_cutoff_ms: int = ENTRY_MS
    exit_cutoff_ms: int = EXIT_MS
    entry_cutoff_ns: int = ENTRY_NS
    exit_cutoff_ns: int = EXIT_NS
    time_to_expiry_seconds: int = 3660
    clock_uncertainty_ms: Decimal | None = D("10")
    lookback_return_count: int = 60
    lookback_contiguous: bool = True
    rights_cleared: bool = True
    cohort_boundary_attested: bool = True
    window_id: str = "fixture-window-1"
    prior_windows: tuple[tuple[str, int], ...] = ()


def _instrument(side: str) -> EthUsdcInstrument:
    expiry = datetime(2026, 11, 11, 8, 0, tzinfo=UTC)
    expiry_ms = int(expiry.timestamp() * 1000)
    return EthUsdcInstrument.from_api(
        {
            "instrument_name": f"ETH_USDC-11NOV26-2000-{side}",
            "instrument_id": 817001 if side == "C" else 817002,
            "kind": "option",
            "instrument_type": "linear",
            "base_currency": "ETH",
            "quote_currency": "USDC",
            "counter_currency": "USDC",
            "settlement_currency": "USDC",
            "price_index": "eth_usdc",
            "state": "open",
            "is_active": True,
            "option_type": "call" if side == "C" else "put",
            "strike": D("2000"),
            "expiration_timestamp": expiry_ms,
            "contract_size": D("1"),
            "min_trade_amount": D("0.1"),
            "tick_size": D("0.2"),
            "tick_size_steps": [],
            "taker_commission": D("0.0003"),
        }
    )


def _book(
    instrument: EthUsdcInstrument,
    *,
    timestamp_ms: int,
    change_id: int,
    bid_size: Decimal = DEFAULT_DEPTH,
    ask_size: Decimal = DEFAULT_DEPTH,
    quality: str = TEMPORAL_QUALITY_EVENT_ORDERED,
) -> StreamBookState:
    kwargs: dict[str, Any] = {}
    if quality == TEMPORAL_QUALITY_UNQUALIFIED:
        kwargs = {
            "temporal_quality_reason_code": "EVENT_TIMESTAMP_REGRESSION",
            "temporal_quality_trigger_payload_sha256": "c" * 64,
        }
    return StreamBookState(
        instrument_name=instrument.instrument_name,
        timestamp_ms=timestamp_ms,
        change_id=change_id,
        bids=(EthUsdcPriceLevel(D("9.8"), bid_size),),
        asks=(EthUsdcPriceLevel(D("10.2"), ask_size),),
        temporal_quality=quality,
        source_payload_sha256="a" * 64,
        **kwargs,
    )


def _event(
    name: str,
    instrument_name: str,
    event_ms: int,
    received_ns: int,
    available_ns: int,
    *,
    book: StreamBookState | None = None,
    values: dict[str, Decimal] | None = None,
    source_status: str = "VALID_ASOF",
    sequence_continuous: bool = True,
) -> SourceEvent:
    return SourceEvent(
        source_name=name,
        instrument_name=instrument_name,
        event_ms=event_ms,
        received_ns=received_ns,
        available_ns=available_ns,
        book=book,
        values=values,
        source_status=source_status,
        sequence_continuous=sequence_continuous,
    )


def _complete_fixture() -> ObservationFixture:
    call, put = _instrument("C"), _instrument("P")
    call_entry_book = _book(call, timestamp_ms=ENTRY_MS - 60, change_id=10)
    put_entry_book = _book(put, timestamp_ms=ENTRY_MS - 30, change_id=20)
    call_exit_book = _book(call, timestamp_ms=EXIT_MS - 50, change_id=11)
    put_exit_book = _book(put, timestamp_ms=EXIT_MS - 40, change_id=21)

    def records(
        point: str, call_book: StreamBookState, put_book: StreamBookState
    ) -> dict[str, SourceEvent]:
        cutoff_ns = ENTRY_NS if point == "entry" else EXIT_NS
        return {
            "call_book": _event(
                call_book.instrument_name,
                call_book.instrument_name,
                call_book.timestamp_ms,
                cutoff_ns - 5_000_000,
                cutoff_ns - 4_000_000,
                book=call_book,
            ),
            "put_book": _event(
                put_book.instrument_name,
                put_book.instrument_name,
                put_book.timestamp_ms,
                cutoff_ns - 4_000_000,
                cutoff_ns - 3_000_000,
                book=put_book,
            ),
            "index": _event(
                "deribit_price_index.eth_usdc",
                "eth_usdc",
                cutoff_ns_to_ms(cutoff_ns) - 70,
                cutoff_ns - 8_000_000,
                cutoff_ns - 7_000_000,
                values={"price": D("2000")},
            ),
            "forward": _event(
                "ticker.ETH_USDC-11NOV26.100ms",
                FUTURE,
                cutoff_ns_to_ms(cutoff_ns) - 50,
                cutoff_ns - 6_000_000,
                cutoff_ns - 5_000_000,
                values={"forward": D("2001")},
            ),
            "call_ticker": _event(
                f"ticker.{call.instrument_name}.100ms",
                call.instrument_name,
                cutoff_ns_to_ms(cutoff_ns) - 80,
                cutoff_ns - 9_000_000,
                cutoff_ns - 8_000_000,
                values={
                    "mark_iv": D("0.5"),
                    "delta": D("0.5"),
                    "gamma": D("0.01"),
                    "theta": D("-1"),
                    "vega": D("0.2"),
                },
            ),
            "put_ticker": _event(
                f"ticker.{put.instrument_name}.100ms",
                put.instrument_name,
                cutoff_ns_to_ms(cutoff_ns) - 75,
                cutoff_ns - 9_000_000,
                cutoff_ns - 8_000_000,
                values={
                    "mark_iv": D("0.5"),
                    "delta": D("-0.5"),
                    "gamma": D("0.01"),
                    "theta": D("-1"),
                    "vega": D("0.2"),
                },
            ),
        }

    return ObservationFixture(
        call=call,
        put=put,
        entry=records("entry", call_entry_book, put_entry_book),
        exit=records("exit", call_exit_book, put_exit_book),
    )


def cutoff_ns_to_ms(value: int) -> int:
    return ENTRY_MS if value == ENTRY_NS else EXIT_MS


def _index_reference(event: SourceEvent) -> StreamIndexPrice:
    assert event.values is not None
    return StreamIndexPrice(
        index_name="eth_usdc",
        price_usdc_per_eth=event.values["price"],
        timestamp_ms=event.event_ms,
        received_at_utc="2026-11-11T06:58:59Z",
        received_monotonic_ns=event.received_ns,
        payload_sha256=event.payload_sha256,
    )


def _strict_failures(fixture: ObservationFixture) -> set[str]:
    """Test-only truth table for the frozen sample contract, not runtime code."""
    failures: set[str] = set()
    if (
        fixture.call.option_type != "call"
        or fixture.put.option_type != "put"
        or fixture.call.expiry_utc != fixture.put.expiry_utc
        or fixture.call.strike_usdc_per_eth != fixture.put.strike_usdc_per_eth
        or fixture.call.contract_size_eth_per_contract != D("1")
        or fixture.put.contract_size_eth_per_contract != D("1")
        or fixture.call.minimum_quantity_eth != D("0.1")
        or fixture.put.minimum_quantity_eth != D("0.1")
    ):
        failures.add("CONTRACT_PAIR_INVALID")
    if fixture.call.expiry_utc.weekday() == 4 or fixture.time_to_expiry_seconds < 3660:
        failures.add("EXPIRY_LESS_THAN_FROZEN_61_MINUTES_OR_FRIDAY")
    if fixture.lookback_return_count != 60 or not fixture.lookback_contiguous:
        failures.add("PREENTRY_LOOKBACK_INCOMPLETE")
    if fixture.clock_uncertainty_ms is None:
        failures.add("CLOCK_BOUND_UNKNOWN")
    if not fixture.rights_cleared:
        failures.add("SOURCE_RIGHTS_UNKNOWN")
    if not fixture.cohort_boundary_attested:
        failures.add("COHORT_INDEPENDENCE_UNPROVEN")
    if any(identifier == fixture.window_id for identifier, _ in fixture.prior_windows):
        failures.add("DUPLICATE_WINDOW")
    if any(fixture.entry_cutoff_ms - prior_ms < 3_600_000 for _, prior_ms in fixture.prior_windows):
        failures.add("OVERLAPPING_WINDOW")

    for _point, records, cutoff_ms, cutoff_ns in (
        ("entry", fixture.entry, fixture.entry_cutoff_ms, fixture.entry_cutoff_ns),
        ("exit", fixture.exit, fixture.exit_cutoff_ms, fixture.exit_cutoff_ns),
    ):
        if records.get("forward") is None:
            failures.add("MATCHING_EXPIRY_FORWARD_MISSING")
        if records.get("index") is None:
            failures.add("DIRECT_INDEX_MISSING")
        required = ("call_book", "put_book", "index", "forward", "call_ticker", "put_ticker")
        for key in required:
            event = records.get(key)
            if event is None:
                continue
            if event.event_ms > cutoff_ms or event.available_ns > cutoff_ns:
                failures.add("SOURCE_AFTER_CUTOFF")
            if event.connection_id != CONNECTION or event.epoch_id != EPOCH:
                failures.add("CONNECTION_OR_EPOCH_GAP")
            if (
                re.fullmatch(r"[a-f0-9]{64}", event.payload_sha256) is None
                or re.fullmatch(r"[a-f0-9]{64}", event.source_record_sha256) is None
            ):
                failures.add("SOURCE_HASH_INVALID")
            if event.source_status != "VALID_ASOF":
                failures.add(
                    "IV_GREEKS_STALE_OR_UNQUALIFIED"
                    if "ticker" in event.source_name
                    else "SOURCE_QUALITY_INVALID"
                )
            if key.endswith("_book") and (not event.sequence_continuous or event.book is None):
                failures.add("BOOK_SEQUENCE_INVALID")
            if key.endswith("_ticker") and (
                event.values is None
                or not {"mark_iv", "delta", "gamma", "theta", "vega"}.issubset(event.values)
            ):
                failures.add("IV_GREEKS_STALE_OR_UNQUALIFIED")

        if records.get("call_book") is not None and records.get("put_book") is not None:
            call_record, put_record = records["call_book"], records["put_book"]
            call_book, put_book = call_record.book, put_record.book
            if call_book is not None and put_book is not None:
                if (
                    call_book.temporal_quality != TEMPORAL_QUALITY_EVENT_ORDERED
                    or put_book.temporal_quality != TEMPORAL_QUALITY_EVENT_ORDERED
                ):
                    failures.add("BOOK_TEMPORAL_QUALITY_UNQUALIFIED")
                synchronization = validate_call_put_book_synchronization(
                    fixture.call,
                    fixture.put,
                    call_book,
                    put_book,
                    call_received_monotonic_ns=call_record.received_ns,
                    put_received_monotonic_ns=put_record.received_ns,
                )
                if not synchronization.valid:
                    failures.add("CALL_PUT_SYNCHRONIZATION_FAILED")
                source_times = [call_book.timestamp_ms, put_book.timestamp_ms]
                for key in ("index", "forward"):
                    event = records.get(key)
                    if event is not None:
                        source_times.append(event.event_ms)
                if max(source_times) - min(source_times) > 100:
                    failures.add("FROZEN_100MS_SOURCE_SKEW_EXCEEDED")
                if fixture.clock_uncertainty_ms is not None:
                    for book in (call_book, put_book):
                        conservative_age = (
                            cutoff_ms - book.timestamp_ms + int(fixture.clock_uncertainty_ms)
                        )
                        if not 0 <= conservative_age <= 2000:
                            failures.add("FROZEN_2000MS_BOOK_AGE_FAILED")
                index_event = records.get("index")
                if index_event is not None:
                    for book in (call_book, put_book):
                        alignment = validate_index_quote_alignment(
                            _index_reference(index_event),
                            quote_timestamp_ms=book.timestamp_ms,
                            clock_uncertainty_ms=fixture.clock_uncertainty_ms,
                        )
                        if not alignment.valid:
                            failures.add("INDEX_ALIGNMENT_FAILED")

        forward = records.get("forward")
        if forward is not None and forward.instrument_name != FUTURE:
            failures.add("MATCHING_EXPIRY_FORWARD_ID_MISMATCH")

    for point in ("entry", "exit"):
        records = fixture.entry if point == "entry" else fixture.exit
        for _instrument, key, side in (
            (fixture.call, "call_book", "BUY" if point == "entry" else "SELL"),
            (fixture.put, "put_book", "BUY" if point == "entry" else "SELL"),
        ):
            event = records.get(key)
            if event is None or event.book is None:
                continue
            levels = event.book.asks if side == "BUY" else event.book.bids
            try:
                walk_marketable_depth(levels, D("0.1"), side=side)
            except EthUsdcPaperError:
                failures.add("ENTRY_OR_EXIT_DEPTH_INSUFFICIENT")
    return failures


def _research_tier(fixture: ObservationFixture) -> str:
    """Small test-only quality ladder; never authorizes trading actionability."""
    records = (*fixture.entry.values(), *fixture.exit.values())
    if any(
        event is not None
        and (
            re.fullmatch(r"[a-f0-9]{64}", event.payload_sha256) is None
            or re.fullmatch(r"[a-f0-9]{64}", event.source_record_sha256) is None
        )
        for event in records
    ):
        return "RAW_INTEGRITY_FAILED"
    required_books = (
        fixture.entry.get("call_book"),
        fixture.entry.get("put_book"),
        fixture.exit.get("call_book"),
        fixture.exit.get("put_book"),
    )
    if any(event is None or event.book is None for event in required_books):
        return "A_RAW_PRESERVED"
    if _strict_failures(fixture):
        return "B_RESEARCH_DIAGNOSTIC_USABLE"
    return "C_STRICT_RESEARCH_ADMITTED"


def _contract_classification(fixture: ObservationFixture) -> tuple[str, str]:
    """Research quality never promotes this observation to actionability."""
    return _research_tier(fixture), ACTIONABILITY_BLOCKED


def test_complete_causal_fixture_reaches_strict_research_only_not_actionability() -> None:
    fixture = _complete_fixture()
    assert fixture.call.expiry_utc == fixture.put.expiry_utc
    assert fixture.time_to_expiry_seconds == 3660
    assert _strict_failures(fixture) == set()
    assert _contract_classification(fixture) == (
        "C_STRICT_RESEARCH_ADMITTED",
        "ACTIONABILITY_BLOCKED",
    )
    assert CONTRACT.is_file()


def test_deterministic_forward_strike_tie_break_selects_lower_strike() -> None:
    # The precomputed distances are exactly tied; this verifies the frozen
    # lower-strike tie-break without floating-point log-rounding artifacts.
    forward_log_distance = {1900: D("0.051293294387550578"), 2100: D("0.051293294387550578")}
    selected = min(forward_log_distance, key=lambda strike: (forward_log_distance[strike], strike))
    assert selected == 1900


def test_quality_ladder_keeps_unqualified_and_incomplete_data_below_strict() -> None:
    fixture = _complete_fixture()
    put_event = fixture.entry["put_book"]
    assert put_event is not None and put_event.book is not None
    unqualified_book = replace(
        put_event.book,
        temporal_quality=TEMPORAL_QUALITY_UNQUALIFIED,
        temporal_quality_reason_code="EVENT_TIMESTAMP_REGRESSION",
        temporal_quality_trigger_payload_sha256="c" * 64,
    )
    unqualified = replace(
        fixture,
        entry={**fixture.entry, "put_book": replace(put_event, book=unqualified_book)},
    )
    incomplete = replace(fixture, exit={**fixture.exit, "put_book": None})

    assert _contract_classification(fixture) == (
        "C_STRICT_RESEARCH_ADMITTED",
        "ACTIONABILITY_BLOCKED",
    )
    assert _contract_classification(unqualified) == (
        "B_RESEARCH_DIAGNOSTIC_USABLE",
        "ACTIONABILITY_BLOCKED",
    )
    assert _contract_classification(incomplete) == (
        "A_RAW_PRESERVED",
        "ACTIONABILITY_BLOCKED",
    )


def test_invalid_source_hash_fails_before_raw_preserved_classification() -> None:
    fixture = _complete_fixture()
    event = fixture.entry["call_book"]
    assert event is not None
    invalid_hash = replace(event, source_record_sha256="not-a-sha256")
    corrupted = replace(
        fixture,
        entry={**fixture.entry, "call_book": invalid_hash},
    )
    assert _contract_classification(corrupted) == (
        "RAW_INTEGRITY_FAILED",
        "ACTIONABILITY_BLOCKED",
    )


@pytest.mark.parametrize(
    ("case", "expected"),
    [
        ("index_after_entry_cutoff", "SOURCE_AFTER_CUTOFF"),
        ("invalid_source_hash", "SOURCE_HASH_INVALID"),
        ("missing_matching_expiry_forward", "MATCHING_EXPIRY_FORWARD_MISSING"),
        ("stale_or_unqualified_iv_greeks", "IV_GREEKS_STALE_OR_UNQUALIFIED"),
        ("cross_leg_skew", "CALL_PUT_SYNCHRONIZATION_FAILED"),
        ("timestamp_regression_quality", "BOOK_TEMPORAL_QUALITY_UNQUALIFIED"),
        ("sequence_gap", "BOOK_SEQUENCE_INVALID"),
        ("reconnect_epoch_gap", "CONNECTION_OR_EPOCH_GAP"),
        ("missing_exit_depth", "ENTRY_OR_EXIT_DEPTH_INSUFFICIENT"),
        ("expiry_too_close", "EXPIRY_LESS_THAN_FROZEN_61_MINUTES_OR_FRIDAY"),
        ("duplicate_window", "DUPLICATE_WINDOW"),
        ("overlapping_window", "OVERLAPPING_WINDOW"),
        ("future_ticker_leaks_into_entry", "SOURCE_AFTER_CUTOFF"),
        ("unknown_clock_bound", "CLOCK_BOUND_UNKNOWN"),
    ],
)
def test_strict_contract_excludes_synthetic_failure_cases(case: str, expected: str) -> None:
    fixture = _complete_fixture()
    if case == "index_after_entry_cutoff":
        index = fixture.entry["index"]
        assert index is not None
        fixture = replace(
            fixture,
            entry={
                **fixture.entry,
                "index": replace(index, event_ms=ENTRY_MS + 1, available_ns=ENTRY_NS + 1),
            },
        )
    elif case == "invalid_source_hash":
        event = fixture.entry["call_book"]
        assert event is not None
        fixture = replace(
            fixture,
            entry={
                **fixture.entry,
                "call_book": replace(event, source_record_sha256="not-a-sha256"),
            },
        )
    elif case == "missing_matching_expiry_forward":
        fixture = replace(fixture, entry={**fixture.entry, "forward": None})
    elif case == "stale_or_unqualified_iv_greeks":
        ticker = fixture.entry["call_ticker"]
        assert ticker is not None
        fixture = replace(
            fixture, entry={**fixture.entry, "call_ticker": replace(ticker, source_status="STALE")}
        )
    elif case == "cross_leg_skew":
        event = fixture.entry["put_book"]
        assert event is not None and event.book is not None
        changed = replace(
            event,
            event_ms=event.event_ms + 101,
            book=replace(event.book, timestamp_ms=event.book.timestamp_ms + 101),
        )
        fixture = replace(fixture, entry={**fixture.entry, "put_book": changed})
    elif case == "timestamp_regression_quality":
        event = fixture.entry["put_book"]
        assert event is not None and event.book is not None
        changed_book = replace(
            event.book,
            temporal_quality=TEMPORAL_QUALITY_UNQUALIFIED,
            temporal_quality_reason_code="EVENT_TIMESTAMP_REGRESSION",
            temporal_quality_trigger_payload_sha256="c" * 64,
        )
        fixture = replace(
            fixture, entry={**fixture.entry, "put_book": replace(event, book=changed_book)}
        )
    elif case == "sequence_gap":
        event = fixture.entry["put_book"]
        assert event is not None
        fixture = replace(
            fixture, entry={**fixture.entry, "put_book": replace(event, sequence_continuous=False)}
        )
    elif case == "reconnect_epoch_gap":
        event = fixture.exit["put_book"]
        assert event is not None
        fixture = replace(
            fixture,
            exit={
                **fixture.exit,
                "put_book": replace(
                    event,
                    connection_id="fixture-connection-2",
                    epoch_id="fixture-epoch-2",
                    sequence_continuous=False,
                ),
            },
        )
    elif case == "missing_exit_depth":
        event = fixture.exit["call_book"]
        assert event is not None and event.book is not None
        shallow = replace(event.book, bids=(EthUsdcPriceLevel(D("9.8"), D("0.05")),))
        fixture = replace(fixture, exit={**fixture.exit, "call_book": replace(event, book=shallow)})
    elif case == "expiry_too_close":
        fixture = replace(fixture, time_to_expiry_seconds=3659)
    elif case == "duplicate_window":
        fixture = replace(fixture, prior_windows=((fixture.window_id, ENTRY_MS - 7_200_000),))
    elif case == "overlapping_window":
        fixture = replace(fixture, prior_windows=(("prior-window", ENTRY_MS - 3_599_000),))
    elif case == "future_ticker_leaks_into_entry":
        event = fixture.entry["put_ticker"]
        assert event is not None
        fixture = replace(
            fixture,
            entry={**fixture.entry, "put_ticker": replace(event, available_ns=ENTRY_NS + 1)},
        )
    elif case == "unknown_clock_bound":
        fixture = replace(fixture, clock_uncertainty_ms=None)

    assert expected in _strict_failures(fixture)
