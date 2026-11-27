from __future__ import annotations

import asyncio
import hashlib
import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from ov1.accounting.paper_ledger import (
    PaperIntentRejected,
    PaperJournal,
    PaperJournalIntegrityError,
    PaperOrderStatus,
)
from ov1.domain.enums import OrderMode, OrderSide
from ov1.domain.models import OrderIntent
from ov1.execution.eth_usdc_options_paper import (
    EthUsdcFeePolicy,
    EthUsdcOptionsPaperAdapter,
    EthUsdcPaperError,
    EthUsdcPaperSettings,
    standard_fee_policy,
    walk_marketable_depth,
)
from ov1.execution.paper import (
    ETH_USDC_OPTIONS_PROBE_STRATEGY_ID,
    PAPER_PUBLIC_MARKET_LABEL,
    SYNTHETIC_ETH_USDC_LONG_CALL_INSTRUMENT,
    PaperCommand,
    PaperFill,
    PaperIntent,
)
from ov1.market.deribit.eth_usdc_options import (
    EthUsdcInstrument,
    EthUsdcOrderBook,
    EthUsdcPriceLevel,
    FrozenEthUsdcCandidate,
    PublicJsonRpcResponse,
    PublicRequestEvidence,
)
from ov1.market.deribit.eth_usdc_options_stream import (
    ETH_USDC_INDEX_CHANNEL,
    BookStreamCaps,
    BookStreamFrameReceipt,
    BookStreamTranscript,
    StreamBookState,
    StreamIndexPrice,
    TEMPORAL_QUALITY_EVENT_ORDERED,
    TEMPORAL_QUALITY_SINGLE_POINT,
    TEMPORAL_QUALITY_UNQUALIFIED,
    ValidatedBookEvent,
    collect_one_public_book_session,
)
from ov1.runtime.eth_usdc_options_paper import (
    NON_ALPHA_ENGINEERING_PROBE,
    EthUsdcPublicCycleError,
    PersistentPendingOrderBookCallback,
    _normalized_persistent_event,
    _validate_callback_event_identity,
)

D = Decimal
ZERO = D("0")
EXPIRY = datetime(2026, 11, 5, 8, 0, tzinfo=UTC)
INDEX = D("2286.46")
SOURCE_IDENTITY = "b" * 64


def _instrument() -> EthUsdcInstrument:
    return EthUsdcInstrument.from_api(
        {
            "instrument_name": "ETH_USDC-5NOV26-2420-C",
            "instrument_id": 725264,
            "kind": "option",
            "instrument_type": "linear",
            "base_currency": "ETH",
            "quote_currency": "USDC",
            "counter_currency": "USDC",
            "settlement_currency": "USDC",
            "price_index": "eth_usdc",
            "state": "open",
            "is_active": True,
            "option_type": "call",
            "strike": D("2420"),
            "expiration_timestamp": int(EXPIRY.timestamp() * 1000),
            "contract_size": D("1"),
            "min_trade_amount": D("0.1"),
            "tick_size": D("0.2"),
            "tick_size_steps": [{"above_price": D("50"), "tick_size": D("1")}],
            "taker_commission": D("0.0003"),
        }
    )


def _candidate(instrument: EthUsdcInstrument | None = None) -> FrozenEthUsdcCandidate:
    selected = instrument or _instrument()
    return FrozenEthUsdcCandidate(
        instrument=selected,
        forward_index_usdc_per_eth=INDEX,
        selection_cutoff_utc=datetime(2026, 11, 3, 15, 15, tzinfo=UTC),
        threshold_usdc_per_eth=INDEX * D("1.05"),
        inventory_body_sha256="a" * 64,
        eligible_call_count=1,
        index_body_sha256="c" * 64,
        index_requested_at_utc=datetime(2026, 11, 3, 15, 14, 59, tzinfo=UTC),
        index_received_at_utc=datetime(2026, 11, 3, 15, 14, 59, 500000, tzinfo=UTC),
    )


def _book(
    at: datetime,
    *,
    bid: str = "3.0",
    ask: str = "3.8",
    bid_depth: str = "1",
    ask_depth: str = "1",
    change_id: int = 100,
) -> EthUsdcOrderBook:
    # New journals open at the actual wall clock. Keep historical market fixtures
    # after that event so the journal timestamp invariant is tested deterministically.
    fixture_floor = datetime.now(UTC) + timedelta(seconds=1)
    if at < fixture_floor:
        at = fixture_floor
    response_hash = hashlib.sha256(f"{at.isoformat()}:{bid}:{ask}".encode()).hexdigest()
    return EthUsdcOrderBook(
        instrument_name="ETH_USDC-5NOV26-2420-C",
        state="open",
        venue_timestamp_utc=at,
        local_requested_at_utc=at - timedelta(milliseconds=50),
        local_received_at_utc=at + timedelta(milliseconds=100),
        change_id=change_id,
        bids=(EthUsdcPriceLevel(D(bid), D(bid_depth)),),
        asks=(EthUsdcPriceLevel(D(ask), D(ask_depth)),),
        source_response_sha256=response_hash,
        temporal_quality=TEMPORAL_QUALITY_SINGLE_POINT,
        source_payload_sha256=response_hash,
    )


def _adapter(
    tmp_path: Path,
    *,
    probe: bool = False,
    fee_policy: EthUsdcFeePolicy | None = None,
    mission_id: str = "OV1_ETH_USDC_OPTIONS_PAPER_LIFECYCLE_003",
):
    journal_path = tmp_path / "paper.sqlite3"
    journal = PaperJournal(
        journal_path,
        session_id="eth-usdc-paper-session-003",
        fixture_id="eth-usdc-paper-fixture-003",
        starting_cash=D("100"),
    )
    policy = fee_policy or EthUsdcFeePolicy(
        taker_rate=D("0.0003"),
        option_premium_cap_fraction=D("0.125"),
        delivery_rate=D("0.00015"),
        delivery_cap_fraction=D("0.125"),
        schedule_id="CONTROLLED_FIXTURE_PUBLIC_SCENARIO",
        schedule_version="fixture-v1",
        schedule_effectivity="UNVERIFIED",
        daily_delivery_scope_resolved=True,
        daily_delivery_authority_from_utc=datetime(2026, 1, 1, tzinfo=UTC),
    )
    adapter = EthUsdcOptionsPaperAdapter(
        journal=journal,
        settings=EthUsdcPaperSettings(probe_enabled=probe),
        fee_policy=policy,
        evidence_directory=tmp_path / "paper-evidence",
        mission_id=mission_id,
    )
    return adapter, journal, journal_path


def _future_pending_context() -> tuple[EthUsdcInstrument, FrozenEthUsdcCandidate, datetime]:
    now = datetime.now(UTC).replace(microsecond=0)
    next_eight = now.replace(hour=8, minute=0, second=0)
    if next_eight <= now:
        next_eight += timedelta(days=1)
    expiry = next_eight + timedelta(days=2)
    name = f"ETH_USDC-{expiry.strftime('%d%b%y').upper()}-2420-C"
    instrument = EthUsdcInstrument.from_api(
        {
            "instrument_name": name,
            "instrument_id": 987654,
            "kind": "option",
            "instrument_type": "linear",
            "base_currency": "ETH",
            "quote_currency": "USDC",
            "counter_currency": "USDC",
            "settlement_currency": "USDC",
            "price_index": "eth_usdc",
            "state": "open",
            "is_active": True,
            "option_type": "call",
            "strike": D("2420"),
            "expiration_timestamp": int(expiry.timestamp() * 1000),
            "contract_size": D("1"),
            "min_trade_amount": D("0.1"),
            "tick_size": D("0.2"),
            "tick_size_steps": [{"above_price": D("50"), "tick_size": D("1")}],
            "taker_commission": D("0.0003"),
        }
    )
    candidate = replace(
        _candidate(instrument),
        selection_cutoff_utc=now,
        index_requested_at_utc=now - timedelta(milliseconds=200),
        index_received_at_utc=now - timedelta(milliseconds=100),
    )
    return instrument, candidate, expiry


def _pending_book(
    instrument: EthUsdcInstrument,
    at: datetime,
    *,
    bid: str = "3.0",
    ask: str,
    bid_depth: str = "1",
    ask_depth: str,
    change_id: int,
) -> EthUsdcOrderBook:
    book = _book(
        at,
        bid=bid,
        ask=ask,
        bid_depth=bid_depth,
        ask_depth=ask_depth,
        change_id=change_id,
    )
    return replace(
        book,
        instrument_name=instrument.instrument_name,
        continuity_state="WS_CONTIGUOUS_CHANGE_ID",
    )


def _index_at(book: EthUsdcOrderBook) -> datetime:
    return book.venue_timestamp_utc - timedelta(milliseconds=100)


def _persistent_filled_position(
    tmp_path: Path,
    *,
    order_id: str = "persistent-position-entry",
    mission_id: str = "OV1_ETH_USDC_OPTIONS_PAPER_LIFECYCLE_003",
):
    adapter, journal, journal_path = _adapter(
        tmp_path, probe=True, mission_id=mission_id
    )
    instrument, candidate, expiry = _future_pending_context()
    opened_book = _pending_book(
        instrument,
        datetime.now(UTC) + timedelta(seconds=5),
        ask="4.2",
        ask_depth="1",
        change_id=100,
    )
    adapter.open_pending_entry(
        order_id=order_id,
        candidate=candidate,
        instrument=instrument,
        book=opened_book,
        index_price_usdc_per_eth=INDEX,
        index_timestamp_utc=_index_at(opened_book),
        index_source_identity="d" * 64,
        server_time_ms=_server_ms(opened_book),
        source_identity=SOURCE_IDENTITY,
        limit_price_usdc_per_eth=D("4.0"),
        requested_quantity_eth=D("0.1"),
        explicit_probe_invocation=True,
    )
    fill_book = _pending_book(
        instrument,
        opened_book.venue_timestamp_utc + timedelta(seconds=1),
        ask="3.8",
        ask_depth="0.1",
        change_id=101,
    )
    fill_result = adapter.evaluate_pending_order_event(
        order_id=order_id,
        candidate=candidate,
        instrument=instrument,
        book=fill_book,
        index_price_usdc_per_eth=INDEX,
        index_timestamp_utc=_index_at(fill_book),
        index_source_identity="d" * 64,
        server_time_ms=_server_ms(fill_book),
        source_identity=SOURCE_IDENTITY,
        evaluated_at_utc=fill_book.local_received_at_utc + timedelta(milliseconds=100),
        explicit_probe_invocation=True,
    )
    assert fill_result.outcome == "ESTIMATED_FULL_FILL"
    return adapter, journal, journal_path, instrument, candidate, expiry, fill_book, fill_result


def _server_ms(book: EthUsdcOrderBook, *, age_ms: int = 1_000) -> int:
    return int(book.venue_timestamp_utc.timestamp() * 1000) + age_ms


def test_unqualified_quality_is_rejected_before_strategy_callback_and_order_evaluation(
    tmp_path: Path,
) -> None:
    instrument = _instrument()
    candidate = _candidate(instrument)
    at = datetime.now(UTC) + timedelta(seconds=2)
    qualified_fixture = _book(at)
    unqualified_book = replace(
        qualified_fixture,
        temporal_quality=TEMPORAL_QUALITY_UNQUALIFIED,
        temporal_quality_reason_code="EVENT_TIMESTAMP_REGRESSION",
        temporal_quality_trigger_payload_sha256=qualified_fixture.source_payload_sha256,
    )
    event = _validated_exit_event(
        instrument,
        at=at,
        change_id=101,
        prev_change_id=100,
        bids=(EthUsdcPriceLevel(D("3.8"), D("1")),),
    )
    unqualified_event = replace(
        event,
        book=replace(
            event.book,
            temporal_quality=TEMPORAL_QUALITY_UNQUALIFIED,
            temporal_quality_reason_code="EVENT_TIMESTAMP_REGRESSION",
            temporal_quality_trigger_payload_sha256=event.receipt.payload_sha256,
        ),
    )
    with pytest.raises(EthUsdcPublicCycleError, match="TEMPORAL_QUALITY_BLOCKED"):
        _validate_callback_event_identity(unqualified_event, instrument)

    adapter, journal, _ = _adapter(tmp_path, probe=True)
    before = len(journal.events())
    entry_result = adapter.evaluate_entry(
        candidate=candidate,
        instrument=instrument,
        book=unqualified_book,
        index_price_usdc_per_eth=INDEX,
        server_time_ms=_server_ms(unqualified_book),
        source_identity=SOURCE_IDENTITY,
        quote_id="temporal-unqualified-entry",
    )
    assert entry_result.decision == "NO_TRADE"
    assert entry_result.risk is None
    assert len(journal.events()) == before + 1
    assert journal.state().cash_balance == D("100")
    assert journal.state().aggregate_risk_exposure_usdc == D("0")
    assert journal.state().paper_orders == ()

    with pytest.raises(EthUsdcPaperError, match="temporal quality"):
        adapter.evaluate_pending_order_event(
            order_id="no-existing-order",
            candidate=candidate,
            instrument=instrument,
            book=unqualified_book,
            index_price_usdc_per_eth=INDEX,
            index_timestamp_utc=unqualified_book.venue_timestamp_utc - timedelta(milliseconds=100),
            index_source_identity="f" * 64,
            server_time_ms=_server_ms(unqualified_book),
            source_identity=SOURCE_IDENTITY,
            evaluated_at_utc=unqualified_book.local_received_at_utc + timedelta(milliseconds=100),
            explicit_probe_invocation=True,
        )
    assert len(journal.events()) == before + 1
    assert journal.state().cash_balance == D("100")
    assert journal.state().aggregate_risk_exposure_usdc == D("0")
    assert journal.state().paper_orders == ()


def test_normalization_rejects_dropped_temporal_quality_binding() -> None:
    instrument = _instrument()
    event = _validated_exit_event(
        instrument,
        at=datetime.now(UTC) + timedelta(seconds=2),
        change_id=101,
        prev_change_id=100,
        bids=(EthUsdcPriceLevel(D("3.8"), D("1")),),
    )
    diagnostic = _exit_event_clock(event)
    assert diagnostic["event_temporal_quality"] == TEMPORAL_QUALITY_EVENT_ORDERED
    normalized, _index, _evaluated_at, _server_time = _normalized_persistent_event(
        event, instrument, diagnostic
    )
    assert normalized.temporal_quality == event.book.temporal_quality
    assert normalized.source_payload_sha256 == event.receipt.payload_sha256

    metadata_dropped = dict(diagnostic)
    metadata_dropped.pop("event_temporal_quality")
    with pytest.raises(EthUsdcPublicCycleError, match="not bound to this exact book event"):
        _normalized_persistent_event(event, instrument, metadata_dropped)


def _validated_exit_event(
    instrument: EthUsdcInstrument,
    *,
    at: datetime,
    change_id: int,
    prev_change_id: int,
    bids: tuple[EthUsdcPriceLevel, ...],
    asks: tuple[EthUsdcPriceLevel, ...] | None = None,
) -> ValidatedBookEvent:
    at = at.astimezone(UTC)
    timestamp_ms = int(at.timestamp() * 1000)
    received_at = at + timedelta(milliseconds=100)
    processed_at = received_at + timedelta(milliseconds=10)
    sent_at = received_at - timedelta(milliseconds=50)
    index_received_at = received_at - timedelta(milliseconds=25)
    payload_sha256 = hashlib.sha256(
        f"{instrument.instrument_name}:{change_id}:{timestamp_ms}".encode()
    ).hexdigest()
    receipt = BookStreamFrameReceipt(
        sequence=change_id,
        payload_bytes=128,
        payload_sha256=payload_sha256,
        received_at_utc=received_at.isoformat(timespec="microseconds").replace("+00:00", "Z"),
        received_monotonic_ns=change_id * 1_000,
        frame_kind="book_change",
        channel=f"book.{instrument.instrument_name}.100ms",
        instrument_name=instrument.instrument_name,
        message_type="subscription",
        change_id=change_id,
        prev_change_id=prev_change_id,
        timestamp_ms=timestamp_ms,
        accepted=True,
        rejection_code=None,
    )
    index_reference = StreamIndexPrice(
        index_name="eth_usdc",
        price_usdc_per_eth=INDEX,
        timestamp_ms=timestamp_ms - 100,
        received_at_utc=index_received_at.isoformat(timespec="microseconds").replace(
            "+00:00", "Z"
        ),
        received_monotonic_ns=receipt.received_monotonic_ns - 1,
        payload_sha256=hashlib.sha256(f"index:{timestamp_ms}".encode()).hexdigest(),
    )
    stream_book = StreamBookState(
        instrument_name=instrument.instrument_name,
        timestamp_ms=timestamp_ms,
        change_id=change_id,
        bids=bids,
        asks=asks or (EthUsdcPriceLevel(D("3.8"), D("1")),),
        temporal_quality=TEMPORAL_QUALITY_EVENT_ORDERED,
        source_payload_sha256=payload_sha256,
    )
    return ValidatedBookEvent(
        receipt=receipt,
        book=stream_book,
        incremental_update_count=change_id - prev_change_id,
        sequence_continuity_verified=True,
        processed_at_utc=processed_at.isoformat(timespec="microseconds").replace(
            "+00:00", "Z"
        ),
        processed_monotonic_ns=receipt.received_monotonic_ns + 1,
        subscription_sent_at_utc=sent_at.isoformat(timespec="microseconds").replace(
            "+00:00", "Z"
        ),
        connection_liveness="ALIVE",
        index_reference=index_reference,
    )


def _exit_event_clock(event: ValidatedBookEvent, *, fresh: bool = True) -> dict[str, object]:
    from tools.ov1_eth_usdc_options_book_stream_008 import _event_clock_validation

    def clock_response(
        sequence: int,
        requested_at: datetime,
        received_at: datetime,
        *,
        offset_ms: int,
    ) -> PublicJsonRpcResponse:
        request = PublicRequestEvidence(
            sequence=sequence,
            method="public/get_time",
            params={},
            request_url="fixture://deribit/public/get_time",
            requested_at_utc=requested_at.isoformat(timespec="microseconds").replace(
                "+00:00", "Z"
            ),
            received_at_utc=received_at.isoformat(timespec="microseconds").replace(
                "+00:00", "Z"
            ),
            http_status=200,
            body_bytes=2,
            complete=True,
            body_sha256=hashlib.sha256(
                f"exit-clock-{sequence}-{event.book.change_id}".encode()
            ).hexdigest(),
            content_encoding=None,
        )
        midpoint_ms = (
            int(requested_at.timestamp() * 1000)
            + int(received_at.timestamp() * 1000)
        ) // 2
        return PublicJsonRpcResponse(request=request, result=midpoint_ms + offset_ms)

    received_at = datetime.fromisoformat(event.receipt.received_at_utc.replace("Z", "+00:00"))
    processed_at = datetime.fromisoformat(event.processed_at_utc.replace("Z", "+00:00"))
    before_requested = received_at - timedelta(milliseconds=20)
    before_received = received_at - timedelta(milliseconds=10)
    after_requested = max(datetime.now(UTC), processed_at) + timedelta(milliseconds=5)
    after_received = after_requested + timedelta(milliseconds=5)
    evaluation_at = after_received + timedelta(milliseconds=5)
    offset_ms = 0 if fresh else 2_500
    return _event_clock_validation(
        clock_response(1, before_requested, before_received, offset_ms=offset_ms),
        clock_response(2, after_requested, after_received, offset_ms=offset_ms),
        event,
        evaluation_at_utc=evaluation_at,
    )


def _full_exit_callback(
    adapter: EthUsdcOptionsPaperAdapter,
    *,
    candidate: FrozenEthUsdcCandidate,
    instrument: EthUsdcInstrument,
    order_id: str,
    quantity: Decimal,
    clock_diagnostic_for_event=None,
) -> PersistentPendingOrderBookCallback:
    return PersistentPendingOrderBookCallback(
        adapter=adapter,
        candidate=candidate,
        instrument=instrument,
        order_id=order_id,
        source_identity=SOURCE_IDENTITY,
        limit_price_usdc_per_eth=None,
        requested_quantity_eth=quantity,
        clock_diagnostic_for_event=(
            clock_diagnostic_for_event or _exit_event_clock
        ),
        mission_id="OV1_ETH_USDC_EVENT_DRIVEN_PAPER_GATE_009",
        explicit_probe_invocation=True,
        controlled_test_execution=True,
        execution_label=NON_ALPHA_ENGINEERING_PROBE,
        full_position_exit=True,
    )


def test_normal_strategy_cycle_is_no_trade_and_persists_decision(tmp_path: Path) -> None:
    adapter, journal, _ = _adapter(tmp_path, probe=False)
    book = _book(datetime(2026, 11, 4, 8, 0, tzinfo=UTC))

    result = adapter.evaluate_entry(
        candidate=_candidate(),
        instrument=_instrument(),
        book=book,
        index_price_usdc_per_eth=INDEX,
        server_time_ms=_server_ms(book),
        source_identity=SOURCE_IDENTITY,
        quote_id="normal-cycle-1",
    )

    assert (result.market_state, result.risk_state, result.strategy_state) == (
        "MARKET_VALID",
        "RISK_APPROVED_NO_SIGNAL",
        "NO_SIGNAL",
    )
    assert result.decision == "NO_TRADE"
    assert result.risk is not None
    assert result.risk.ask_notional_usdc == D("0.38")
    assert result.risk.maximum_possible_loss_usdc == D("0.450")
    assert result.risk.stressed_risk_load_usdc == D("0.470")
    assert result.risk.risk_budget_usdc == D("5")
    assert result.risk.risk_headroom_usdc == D("4.530")
    assert result.risk.effective_fee_status == "UNKNOWN"
    assert journal.state().paper_orders == ()
    assert journal.state().cash_balance == D("100")
    assert journal.state().position_quantity == D("0")
    events = journal.events()
    decision = json.loads(events[-1].payload_json)
    assert decision["action"] == "NO_TRADE"
    assert decision["reason_code"] == "NO_INDEPENDENT_STRATEGY_SIGNAL"
    receipt = json.loads(next((tmp_path / "paper-evidence").glob("*-decision.json")).read_text())
    assert D(receipt["evidence"]["risk"]["risk_load_usdc"]) == D("0.470")
    assert receipt["evidence"]["effective_fee_status"] == "UNKNOWN"
    assert receipt["evidence"]["optional_probe"]["outcome"] == "NOT_REQUESTED"
    assert len(list((tmp_path / "paper-evidence").glob("*-decision.json"))) == 1
    assert len(list((tmp_path / "paper-evidence").glob("*-journal.json"))) == 1


def test_eth_usdc_standard_fee_scenario_uses_published_upper_bound_and_unknown_effective_fee() -> None:
    policy = standard_fee_policy(_instrument())
    assert policy.schedule_id == "DERIBIT_PUBLISHED_LINEAR_USDC_OPTIONS_STANDARD"
    assert policy.schedule_version == "2026-11-02"
    assert policy.taker_rate == D("0.0003")
    assert policy.option_premium_cap_fraction == D("0.125")
    assert policy.delivery_rate == D("0.00015")
    assert policy.delivery_cap_fraction == D("0.125")
    assert policy.effective_fee_status == "UNKNOWN"
    assert policy.daily_delivery_scope_resolved is False
    assert policy.daily_delivery_authority_from_utc is None

    instrument_fee_override = standard_fee_policy(
        replace(_instrument(), taker_commission=D("0.0004"))
    )
    assert instrument_fee_override.taker_rate == D("0.0004")


def test_eth_usdc_published_fee_formula_uses_index_price_and_contract_multiplier() -> None:
    policy = standard_fee_policy(_instrument())
    index_price = D("2286.46")
    option_premium_per_eth = D("3.8")
    quantity_contracts = D("0.1")
    contract_size_eth = D("1")

    expected = min(
        D("0.0003") * index_price,
        D("0.125") * option_premium_per_eth,
    ) * quantity_contracts * contract_size_eth

    assert expected == D("0.04750")
    assert policy.fee(
        index_price=index_price,
        quantity_contracts=quantity_contracts,
        contract_size_eth_per_contract=contract_size_eth,
        option_premium_usdc_per_eth=option_premium_per_eth,
    ) == expected

    # A larger multiplier is applied after the per-underlying fee minimum.
    assert policy.fee(
        index_price=index_price,
        quantity_contracts=D("0.1"),
        contract_size_eth_per_contract=D("10"),
        option_premium_usdc_per_eth=option_premium_per_eth,
    ) == D("0.47500")


def test_legacy_probe_entry_cannot_bypass_persistent_event_evaluation(tmp_path: Path) -> None:
    adapter, journal, _ = _adapter(tmp_path, probe=True)
    book = _book(datetime(2026, 11, 4, 8, 0, tzinfo=UTC))

    result = adapter.evaluate_entry(
        candidate=_candidate(),
        instrument=_instrument(),
        book=book,
        index_price_usdc_per_eth=INDEX,
        server_time_ms=_server_ms(book),
        source_identity=SOURCE_IDENTITY,
        quote_id="probe-entry-1",
        explicit_probe_invocation=True,
    )

    assert result.decision == "NO_TRADE"
    assert result.reason == "PERSISTENT_EVENT_EVALUATION_REQUIRED"
    assert result.risk is not None and result.risk.permitted
    assert result.risk.ask_notional_usdc == D("0.38")
    assert result.risk.adverse_tick_allowance_usdc == D("0.02")
    assert result.risk.entry_fee_usdc == D("0.050")
    assert result.risk.one_tick_risk_reserve_usdc == D("0.02")
    assert result.risk.maximum_possible_loss_usdc == D("0.450")
    assert result.risk.stressed_risk_load_usdc == D("0.470")
    assert result.risk.risk_headroom_usdc == D("4.530")
    state = journal.state()
    assert state.cash_balance == D("100")
    assert state.position_quantity == ZERO
    assert state.cost_basis == ZERO
    assert state.fees_paid == ZERO
    assert result.evidence is not None
    assert result.evidence["legacy_immediate_probe"] == "DISABLED"
    assert result.evidence["required_order_path"] == "PERSISTENT_EVENT_EVALUATION"
    events = journal.events()
    assert all(event.event_type != "PAPER_BUY_OPEN" for event in events)
    decision_event = next(
        event for event in reversed(events) if event.event_type == "PAPER_DECISION"
    )
    assert json.loads(decision_event.payload_json)["reason_code"] == "PERSISTENT_EVENT_EVALUATION_REQUIRED"
    assert not list((tmp_path / "paper-evidence").glob("*pending-open*.json"))
    assert not list((tmp_path / "paper-evidence").glob("*pending-event*.json"))
    assert state.position_risk_reservation_usdc == ZERO


def test_risk_rejection_and_insufficient_depth_create_no_fill(tmp_path: Path) -> None:
    adapter, journal, _ = _adapter(tmp_path, probe=True)
    at = datetime(2026, 11, 4, 8, 0, tzinfo=UTC)
    expensive = _book(at, bid="49.8", ask="50.0")
    risk_result = adapter.evaluate_entry(
        candidate=_candidate(),
        instrument=_instrument(),
        book=expensive,
        index_price_usdc_per_eth=INDEX,
        server_time_ms=_server_ms(expensive),
        source_identity=SOURCE_IDENTITY,
        quote_id="risk-reject-1",
        explicit_probe_invocation=True,
    )
    assert risk_result.decision == "NO_TRADE"
    assert risk_result.risk is not None and not risk_result.risk.permitted
    assert risk_result.risk.stressed_risk_load_usdc > D("5")
    assert journal.state().position_quantity == ZERO

    shallow = _book(at + timedelta(seconds=1), ask_depth="0.05")
    depth_result = adapter.evaluate_entry(
        candidate=_candidate(),
        instrument=_instrument(),
        book=shallow,
        index_price_usdc_per_eth=INDEX,
        server_time_ms=_server_ms(shallow),
        source_identity=SOURCE_IDENTITY,
        quote_id="depth-reject-1",
        explicit_probe_invocation=True,
    )
    assert depth_result.decision == "NO_TRADE"
    assert depth_result.reason == "INSUFFICIENT_DISPLAYED_DEPTH"
    assert journal.state().position_quantity == ZERO
    assert all(event.event_type != "PAPER_BUY_OPEN" for event in journal.events())


def test_stale_market_is_journaled_and_fails_closed(tmp_path: Path) -> None:
    adapter, journal, _ = _adapter(tmp_path, probe=True)
    book = _book(datetime(2026, 11, 4, 8, 0, tzinfo=UTC))

    result = adapter.evaluate_entry(
        candidate=_candidate(),
        instrument=_instrument(),
        book=book,
        index_price_usdc_per_eth=INDEX,
        server_time_ms=_server_ms(book, age_ms=3_000),
        source_identity=SOURCE_IDENTITY,
        quote_id="stale-market-1",
        explicit_probe_invocation=True,
    )

    assert result.market_state == "MARKET_INVALID"
    assert result.decision == "NO_TRADE"
    assert result.evidence["market_rejection_code"] == "BOOK_LAST_CHANGE_TOO_OLD"
    assert journal.state().cash_balance == D("100")
    assert journal.state().position_quantity == ZERO


@pytest.mark.parametrize(
    "candidate",
    [
        replace(_candidate(), selection_rule="UNREGISTERED_RULE"),
        replace(_candidate(), threshold_usdc_per_eth=D("2500")),
        replace(_candidate(), index_body_sha256=None),
    ],
)
def test_unfrozen_or_tampered_selection_cannot_create_a_probe_fill(
    tmp_path: Path, candidate: FrozenEthUsdcCandidate
) -> None:
    adapter, journal, _ = _adapter(tmp_path, probe=True)
    book = _book(datetime(2026, 11, 4, 8, 0, tzinfo=UTC))

    result = adapter.evaluate_entry(
        candidate=candidate,
        instrument=_instrument(),
        book=book,
        index_price_usdc_per_eth=INDEX,
        server_time_ms=_server_ms(book),
        source_identity=SOURCE_IDENTITY,
        quote_id="tampered-selection-1",
        explicit_probe_invocation=True,
    )

    assert result.market_state == "MARKET_INVALID"
    assert result.decision == "NO_TRADE"
    assert journal.state().position_quantity == ZERO
    assert all(event.event_type != "PAPER_BUY_OPEN" for event in journal.events())


def test_market_exit_fee_pnl_restart_and_duplicate_protection(tmp_path: Path) -> None:
    adapter, journal, journal_path, instrument, candidate, _, entry_book, entry_event = (
        _persistent_filled_position(tmp_path, order_id="restart-entry-order")
    )
    events_before_duplicate = journal.events()
    replayed = adapter.evaluate_pending_order_event(
        order_id="restart-entry-order",
        candidate=candidate,
        instrument=instrument,
        book=entry_book,
        index_price_usdc_per_eth=INDEX,
        index_timestamp_utc=_index_at(entry_book),
        index_source_identity="d" * 64,
        server_time_ms=_server_ms(entry_book),
        source_identity=SOURCE_IDENTITY,
        evaluated_at_utc=entry_book.local_received_at_utc + timedelta(milliseconds=100),
        explicit_probe_invocation=True,
    )
    assert replayed.journal_result.already_applied
    assert journal.events() == events_before_duplicate
    assert replayed.evidence_sha256 == entry_event.evidence_sha256

    recovered = PaperJournal(journal_path)
    resumed = EthUsdcOptionsPaperAdapter(
        journal=recovered,
        settings=EthUsdcPaperSettings(probe_enabled=True),
        fee_policy=adapter.fee_policy,
        evidence_directory=tmp_path / "paper-evidence",
    )
    exit_book = _pending_book(
        instrument,
        entry_book.venue_timestamp_utc + timedelta(seconds=61),
        bid="5.0",
        ask="5.2",
        ask_depth="1",
        change_id=102,
    )
    result = resumed.evaluate_exit(
        candidate=candidate,
        instrument=instrument,
        book=exit_book,
        index_price_usdc_per_eth=INDEX,
        server_time_ms=_server_ms(exit_book),
        source_identity=SOURCE_IDENTITY,
        quote_id="restart-exit-1",
    )
    assert result.decision == "PAPER_FILL"
    assert result.reason == "PREDEFINED_MAX_HOLD_EXIT"
    state = recovered.state()
    assert state.cash_balance == D("99.970")
    assert state.position_quantity == ZERO
    assert state.cost_basis == ZERO
    assert state.realized_pnl == D("-0.030")
    assert state.fees_paid == D("0.110")
    assert state.completed_round_trips == 1
    assert D(result.evidence["paper_accounting"]["equity_usdc"]) == D("99.970")
    assert result.evidence["paper_accounting"]["risk_reservation_usdc"] == "0"


def test_emergency_stop_closes_only_with_fresh_displayed_bids(tmp_path: Path) -> None:
    adapter, journal, _, instrument, candidate, _, entry, _ = (
        _persistent_filled_position(tmp_path, order_id="emergency-entry-order")
    )
    exit_book = _pending_book(
        instrument,
        entry.venue_timestamp_utc + timedelta(seconds=1),
        bid="3.0",
        ask="3.8",
        ask_depth="1",
        change_id=102,
    )
    result = adapter.evaluate_exit(
        candidate=candidate, instrument=instrument, book=exit_book,
        index_price_usdc_per_eth=INDEX, server_time_ms=_server_ms(exit_book),
        source_identity=SOURCE_IDENTITY, quote_id="emergency-exit-1", emergency_stop=True,
    )
    assert result.reason == "EMERGENCY_STOP"
    assert journal.state().position_quantity == ZERO


@pytest.mark.parametrize(
    ("terminal_index", "expected_fee", "expected_cash", "expected_reason"),
    [
        (D("2400"), D("0"), D("99.550"), "OTM_WORTHLESS_EXPIRY"),
        (D("2500"), D("0.0375"), D("107.5125"), "ITM_INTRINSIC_SETTLEMENT"),
    ],
)
def test_expiry_cash_settlement_has_one_conditional_delivery_fee(
    tmp_path: Path,
    terminal_index: Decimal,
    expected_fee: Decimal,
    expected_cash: Decimal,
    expected_reason: str,
) -> None:
    adapter, journal, _, instrument, candidate, expiry, _, _ = _persistent_filled_position(
        tmp_path, order_id=f"expiry-entry-order-{terminal_index}"
    )
    expiry_book = _pending_book(
        instrument,
        expiry + timedelta(seconds=1),
        bid="0.2",
        ask="0.4",
        ask_depth="1",
        change_id=102,
    )
    result = adapter.evaluate_exit(
        candidate=candidate, instrument=instrument, book=expiry_book,
        index_price_usdc_per_eth=terminal_index, server_time_ms=_server_ms(expiry_book),
        source_identity=SOURCE_IDENTITY, quote_id=f"expiry-close-{terminal_index}",
        expiry_settlement=True, delivery_fee_scope_resolved=terminal_index > D("2420"),
    )
    assert result.reason == expected_reason
    assert journal.state().cash_balance == expected_cash
    assert journal.state().position_quantity == ZERO
    assert journal.state().completed_round_trips == 1
    assert result.evidence is not None
    settlement = result.evidence["settlement"]
    assert D(settlement["delivery_fee_usdc"]) == expected_fee
    assert settlement["generated_future_delivery_fee_usdc"] == "0"
    assert "COLLAPSED_OPTION_CONVERSION" in settlement["model"]
    close_event = journal.events()[-1]
    assert close_event.event_type == "PAPER_OPTION_EXPIRY_SETTLEMENT"
    close_payload = json.loads(close_event.payload_json)
    assert close_payload["price"] == str(max(terminal_index - D("2420"), D("0")))
    receipt_path = next(
        (tmp_path / "paper-evidence").glob(f"*-expiry-close-{terminal_index}-decision.json")
    )
    receipt_bytes = receipt_path.read_bytes()
    assert json.loads(receipt_bytes)["evidence"]["settlement"] == settlement
    assert close_payload["evidence_sha256"] == hashlib.sha256(receipt_bytes).hexdigest()


def test_settings_are_fail_closed_and_one_shot_does_not_start_a_worker() -> None:
    defaults = EthUsdcPaperSettings.from_env({})
    assert not defaults.paper_live_enabled
    assert not defaults.probe_enabled
    assert not defaults.data_capture_enabled
    assert not defaults.autonomous_worker_enabled
    assert not defaults.autonomous_worker_requested
    assert defaults.initial_cash_usdc == D("100")
    assert defaults.max_risk_usdc == D("5")
    assert defaults.max_cycles == 1
    with pytest.raises(EthUsdcPaperError, match="real trading flags"):
        EthUsdcPaperSettings.from_env({"OV1_LIVE_TRADING_ENABLED": "true"})
    with pytest.raises(EthUsdcPaperError, match="frozen"):
        EthUsdcPaperSettings.from_env({"OV1_OPTIONS_PAPER_MAX_RISK_USDC": "6"})


def _after_journal_event(journal: PaperJournal, seconds: int = 1) -> datetime:
    last = datetime.fromisoformat(journal.state().last_event_at_utc.replace("Z", "+00:00"))
    return last + timedelta(seconds=seconds)


def _partial_entry_command(
    journal: PaperJournal,
    *,
    order_id: str,
    at: datetime,
    quantity: Decimal,
    price: Decimal,
) -> PaperCommand:
    intent = OrderIntent(
        intent_id=order_id,
        strategy_id=ETH_USDC_OPTIONS_PROBE_STRATEGY_ID,
        instrument=SYNTHETIC_ETH_USDC_LONG_CALL_INSTRUMENT,
        side=OrderSide.BUY,
        quantity=float(quantity),
        mode=OrderMode.PAPER,
        created_at=at,
    )
    return PaperCommand(
        intent=PaperIntent(
            command_id=f"{order_id}-command",
            fixture_id=journal.state().fixture_id,
            order=intent,
            quantity=quantity,
        ),
        fill=PaperFill(
            fill_id=f"{order_id}-fill",
            intent_id=order_id,
            fixture_id=journal.state().fixture_id,
            instrument=SYNTHETIC_ETH_USDC_LONG_CALL_INSTRUMENT,
            side=OrderSide.BUY,
            quantity=quantity,
            price=price,
            fee=D("0.05"),
            timestamp=at,
            provenance_label=PAPER_PUBLIC_MARKET_LABEL,
            evidence_sha256="d" * 64,
            risk_reservation_usdc=D("0.47"),
        ),
    )


def test_partial_order_fill_cancel_replays_with_exact_position_and_released_reserve(
    tmp_path: Path,
) -> None:
    adapter, journal, journal_path = _adapter(tmp_path, probe=False)
    order_id = "ETH_USDC-5NOV26-2420-C-partial-1"
    requested = D("0.2")
    partial_book = _book(_after_journal_event(journal), ask_depth="0.1")
    depth = walk_marketable_depth(
        partial_book.asks,
        requested,
        side="BUY",
        allow_partial=True,
    )
    assert depth.quantity_eth == D("0.1")
    assert depth.unfilled_quantity_eth == D("0.1")
    sell_depth = walk_marketable_depth(
        (EthUsdcPriceLevel(D("5"), D("1")), EthUsdcPriceLevel(D("4"), D("1"))),
        D("1.5"),
        side="SELL",
    )
    assert sell_depth.notional_usdc == D("7")
    assert sell_depth.worst_price_usdc_per_eth == D("4")
    pending_at = partial_book.local_received_at_utc
    pending = journal.record_paper_order_status(
        order_id=order_id,
        update_id="intent",
        instrument_id="ETH_USDC-5NOV26-2420-C",
        side=OrderSide.BUY,
        requested_quantity=requested,
        filled_quantity=ZERO,
        reserved_risk_usdc=D("0.94"),
        status=PaperOrderStatus.PENDING,
        source_identity=SOURCE_IDENTITY,
        reason_code="FIXTURE_ORDER_ACCEPTED",
        occurred_at_utc=pending_at,
    )
    assert pending.state.open_paper_orders[0].status is PaperOrderStatus.PENDING

    fill_at = pending_at + timedelta(seconds=1)
    fill_price = depth.average_price_usdc_per_eth + _instrument().effective_tick(
        depth.worst_price_usdc_per_eth
    )
    command = _partial_entry_command(
        journal,
        order_id=order_id,
        at=fill_at,
        quantity=depth.quantity_eth,
        price=fill_price,
    )
    journal.apply_synthetic_decision(
        quote_id="partial-fill-1",
        action="BUY",
        reason_code="FIXTURE_PARTIAL_FILL",
        source_identity=SOURCE_IDENTITY,
        occurred_at_utc=fill_at,
        command=command,
        provenance_label=PAPER_PUBLIC_MARKET_LABEL,
        decision_evidence_sha256="d" * 64,
    )
    partial_at = fill_at + timedelta(seconds=1)
    partial = journal.record_paper_order_status(
        order_id=order_id,
        update_id="partial",
        instrument_id="ETH_USDC-5NOV26-2420-C",
        side=OrderSide.BUY,
        requested_quantity=requested,
        filled_quantity=D("0.1"),
        reserved_risk_usdc=D("0.47"),
        status=PaperOrderStatus.PARTIALLY_FILLED,
        source_identity=SOURCE_IDENTITY,
        reason_code="VISIBLE_DEPTH_PARTIAL_FILL",
        occurred_at_utc=partial_at,
        fill_intent_id=order_id,
    )
    assert partial.state.open_paper_orders[0].remaining_quantity == D("0.1")

    recovered = PaperJournal(journal_path)
    recovered_state = recovered.state()
    assert recovered_state.position_quantity == D("0.1")
    assert recovered_state.position_risk_reservation_usdc == D("0.47")
    assert recovered_state.open_paper_orders[0].status is PaperOrderStatus.PARTIALLY_FILLED

    cancel_at = partial_at + timedelta(seconds=1)
    cancelled = recovered.record_paper_order_status(
        order_id=order_id,
        update_id="cancel-remainder",
        instrument_id="ETH_USDC-5NOV26-2420-C",
        side=OrderSide.BUY,
        requested_quantity=requested,
        filled_quantity=D("0.1"),
        reserved_risk_usdc=ZERO,
        status=PaperOrderStatus.CANCELLED,
        source_identity=SOURCE_IDENTITY,
        reason_code="UNFILLED_REMAINDER_CANCELLED",
        occurred_at_utc=cancel_at,
        fill_intent_id=order_id,
    )
    final = PaperJournal(journal_path).state()
    assert not final.open_paper_orders
    assert final.paper_orders[0].status is PaperOrderStatus.CANCELLED
    assert final.paper_orders[0].filled_quantity == D("0.1")
    assert final.cash_balance == D("99.55")
    assert final.position_quantity == D("0.1")
    assert final.position_risk_reservation_usdc == D("0.47")
    assert len([event for event in recovered.events() if event.event_type == "PAPER_BUY_OPEN"]) == 1
    duplicate = recovered.record_paper_order_status(
        order_id=order_id,
        update_id="cancel-remainder",
        instrument_id="ETH_USDC-5NOV26-2420-C",
        side=OrderSide.BUY,
        requested_quantity=requested,
        filled_quantity=D("0.1"),
        reserved_risk_usdc=ZERO,
        status=PaperOrderStatus.CANCELLED,
        source_identity=SOURCE_IDENTITY,
        reason_code="UNFILLED_REMAINDER_CANCELLED",
        occurred_at_utc=cancel_at,
        fill_intent_id=order_id,
    )
    assert duplicate.already_applied
    assert cancelled.event.event_hash == duplicate.event.event_hash


def test_pending_nonfill_and_cancel_are_durable_and_active_order_blocks_new_entry(
    tmp_path: Path,
) -> None:
    adapter, journal, journal_path = _adapter(tmp_path, probe=False)
    pending_at = _after_journal_event(journal)
    order_id = "ETH_USDC-5NOV26-2420-C-pending-1"
    journal.record_paper_order_status(
        order_id=order_id,
        update_id="intent",
        instrument_id="ETH_USDC-5NOV26-2420-C",
        side=OrderSide.BUY,
        requested_quantity=D("0.1"),
        filled_quantity=ZERO,
        reserved_risk_usdc=D("0.47"),
        status=PaperOrderStatus.PENDING,
        source_identity=SOURCE_IDENTITY,
        reason_code="FIXTURE_PENDING",
        occurred_at_utc=pending_at,
    )
    duplicate = journal.record_paper_order_status(
        order_id=order_id,
        update_id="intent",
        instrument_id="ETH_USDC-5NOV26-2420-C",
        side=OrderSide.BUY,
        requested_quantity=D("0.1"),
        filled_quantity=ZERO,
        reserved_risk_usdc=D("0.47"),
        status=PaperOrderStatus.PENDING,
        source_identity=SOURCE_IDENTITY,
        reason_code="FIXTURE_PENDING",
        occurred_at_utc=pending_at,
    )
    assert duplicate.already_applied
    assert len(journal.events()) == 2
    restored = PaperJournal(journal_path)
    assert restored.state().open_paper_orders[0].status is PaperOrderStatus.PENDING

    cancel_at = pending_at + timedelta(seconds=1)
    cancelled = restored.record_paper_order_status(
        order_id=order_id,
        update_id="cancel",
        instrument_id="ETH_USDC-5NOV26-2420-C",
        side=OrderSide.BUY,
        requested_quantity=D("0.1"),
        filled_quantity=ZERO,
        reserved_risk_usdc=ZERO,
        status=PaperOrderStatus.CANCELLED,
        source_identity=SOURCE_IDENTITY,
        reason_code="FIXTURE_CANCEL",
        occurred_at_utc=cancel_at,
    )
    assert not cancelled.state.open_paper_orders
    assert cancelled.state.cash_balance == D("100")
    assert cancelled.state.position_quantity == ZERO

    nofill_order = "ETH_USDC-5NOV26-2420-C-nofill-1"
    nofill_at = cancel_at + timedelta(seconds=1)
    restored.record_paper_order_status(
        order_id=nofill_order,
        update_id="intent",
        instrument_id="ETH_USDC-5NOV26-2420-C",
        side=OrderSide.BUY,
        requested_quantity=D("0.1"),
        filled_quantity=ZERO,
        reserved_risk_usdc=D("0.47"),
        status=PaperOrderStatus.PENDING,
        source_identity=SOURCE_IDENTITY,
        reason_code="FIXTURE_PENDING",
        occurred_at_utc=nofill_at,
    )
    nofill = restored.record_paper_order_status(
        order_id=nofill_order,
        update_id="no-visible-depth",
        instrument_id="ETH_USDC-5NOV26-2420-C",
        side=OrderSide.BUY,
        requested_quantity=D("0.1"),
        filled_quantity=ZERO,
        reserved_risk_usdc=ZERO,
        status=PaperOrderStatus.NO_FILL,
        source_identity=SOURCE_IDENTITY,
        reason_code="NO_VISIBLE_DEPTH",
        occurred_at_utc=nofill_at + timedelta(seconds=1),
    )
    nofill_record = next(
        order for order in nofill.state.paper_orders if order.order_id == nofill_order
    )
    assert nofill_record.status is PaperOrderStatus.NO_FILL
    assert nofill.state.cash_balance == D("100")

    active_order = "ETH_USDC-5NOV26-2420-C-active-after-restart"
    active_at = nofill_at + timedelta(seconds=2)
    restored.record_paper_order_status(
        order_id=active_order,
        update_id="intent",
        instrument_id="ETH_USDC-5NOV26-2420-C",
        side=OrderSide.BUY,
        requested_quantity=D("0.1"),
        filled_quantity=ZERO,
        reserved_risk_usdc=D("0.47"),
        status=PaperOrderStatus.PENDING,
        source_identity=SOURCE_IDENTITY,
        reason_code="FIXTURE_PENDING",
        occurred_at_utc=active_at,
    )
    book = _book(active_at + timedelta(seconds=2))
    blocked = adapter.evaluate_entry(
        candidate=_candidate(),
        instrument=_instrument(),
        book=book,
        index_price_usdc_per_eth=INDEX,
        server_time_ms=_server_ms(book),
        source_identity=SOURCE_IDENTITY,
        quote_id="blocked-by-active-order",
    )
    assert blocked.decision == "NO_TRADE"
    assert blocked.reason == "ACTIVE_PAPER_ORDER_REQUIRES_RECONCILIATION"


def test_order_updates_reject_unlinked_partial_fill_and_risk_cap_breach(tmp_path: Path) -> None:
    _, journal, _ = _adapter(tmp_path, probe=False)
    at = _after_journal_event(journal)
    order_id = "ETH_USDC-5NOV26-2420-C-invalid-partial"
    journal.record_paper_order_status(
        order_id=order_id,
        update_id="intent",
        instrument_id="ETH_USDC-5NOV26-2420-C",
        side=OrderSide.BUY,
        requested_quantity=D("0.2"),
        filled_quantity=ZERO,
        reserved_risk_usdc=D("0.94"),
        status=PaperOrderStatus.PENDING,
        source_identity=SOURCE_IDENTITY,
        reason_code="FIXTURE_PENDING",
        occurred_at_utc=at,
    )
    with pytest.raises(PaperJournalIntegrityError, match="fill does not match"):
        journal.record_paper_order_status(
            order_id=order_id,
            update_id="unlinked-partial",
            instrument_id="ETH_USDC-5NOV26-2420-C",
            side=OrderSide.BUY,
            requested_quantity=D("0.2"),
            filled_quantity=D("0.1"),
            reserved_risk_usdc=D("0.47"),
            status=PaperOrderStatus.PARTIALLY_FILLED,
            source_identity=SOURCE_IDENTITY,
            reason_code="INVALID",
            occurred_at_utc=at + timedelta(seconds=1),
            fill_intent_id=order_id,
        )
    assert journal.state().open_paper_orders[0].status is PaperOrderStatus.PENDING
    with pytest.raises(PaperIntentRejected, match="lifecycle bounds"):
        journal.record_paper_order_status(
            order_id="ETH_USDC-5NOV26-2420-C-over-cap",
            update_id="intent",
            instrument_id="ETH_USDC-5NOV26-2420-C",
            side=OrderSide.BUY,
            requested_quantity=D("0.1"),
            filled_quantity=ZERO,
            reserved_risk_usdc=D("5.01"),
            status=PaperOrderStatus.PENDING,
            source_identity=SOURCE_IDENTITY,
            reason_code="INVALID",
            occurred_at_utc=at + timedelta(seconds=2),
        )


def test_partial_paper_exit_is_rejected_by_full_position_accounting(tmp_path: Path) -> None:
    _, journal, _, instrument, _, _, _, _ = _persistent_filled_position(
        tmp_path, order_id="partial-exit-position-entry"
    )
    order_id = f"{instrument.instrument_name}-partial-exit"
    pending_at = _after_journal_event(journal)
    journal.record_paper_order_status(
        order_id=order_id,
        update_id="intent",
        instrument_id=instrument.instrument_name,
        side=OrderSide.SELL,
        requested_quantity=D("0.1"),
        filled_quantity=ZERO,
        reserved_risk_usdc=ZERO,
        status=PaperOrderStatus.PENDING,
        source_identity=SOURCE_IDENTITY,
        reason_code="FIXTURE_PENDING_EXIT",
        occurred_at_utc=pending_at,
    )
    with pytest.raises(PaperJournalIntegrityError, match="partial paper exits are unsupported"):
        journal.record_paper_order_status(
            order_id=order_id,
            update_id="partial",
            instrument_id=instrument.instrument_name,
            side=OrderSide.SELL,
            requested_quantity=D("0.1"),
            filled_quantity=D("0.05"),
            reserved_risk_usdc=ZERO,
            status=PaperOrderStatus.PARTIALLY_FILLED,
            source_identity=SOURCE_IDENTITY,
            reason_code="FIXTURE_PARTIAL_EXIT",
            occurred_at_utc=pending_at + timedelta(seconds=1),
            fill_intent_id=order_id,
        )
    assert journal.state().open_paper_orders[0].status is PaperOrderStatus.PENDING


def test_persistent_pending_order_partial_fill_restart_and_replay(tmp_path: Path) -> None:
    adapter, journal, journal_path = _adapter(tmp_path, probe=True)
    instrument, candidate, _ = _future_pending_context()
    base = datetime.now(UTC) + timedelta(seconds=5)
    opened_book = _pending_book(
        instrument, base, ask="3.8", ask_depth="1", change_id=100
    )
    opened = adapter.open_pending_entry(
        order_id="pending-event-order-001",
        candidate=candidate,
        instrument=instrument,
        book=opened_book,
        index_price_usdc_per_eth=INDEX,
        index_timestamp_utc=_index_at(opened_book),
        index_source_identity="d" * 64,
        server_time_ms=_server_ms(opened_book),
        source_identity=SOURCE_IDENTITY,
        limit_price_usdc_per_eth=D("3.0"),
        requested_quantity_eth=D("0.3"),
        explicit_probe_invocation=True,
    )
    assert opened.order.state.open_paper_orders[0].status is PaperOrderStatus.PENDING
    assert opened.order.state.cash_balance == D("100")
    assert opened.order.state.reserved_cash_usdc > ZERO
    assert opened.order.state.aggregate_risk_exposure_usdc <= D("5")
    opening_receipt = json.loads(opened.evidence_path.read_text(encoding="utf-8"))
    assert opening_receipt["classification"] == "SYNTHETIC_FIXTURE_PAPER_ORDER_MECHANICS"
    assert opening_receipt["best_bid_usdc_per_eth"] == "3.0"
    assert opening_receipt["best_bid_depth_eth"] == "1"
    assert opening_receipt["best_ask_usdc_per_eth"] == "3.8"
    assert opening_receipt["best_ask_depth_eth"] == "1"

    event_one = _pending_book(
        instrument,
        base + timedelta(seconds=1),
        ask="3.2",
        ask_depth="0.2",
        change_id=101,
    )
    no_fill = adapter.evaluate_pending_order_event(
        order_id=opened.order_id,
        candidate=candidate,
        instrument=instrument,
        book=event_one,
        index_price_usdc_per_eth=INDEX,
        index_timestamp_utc=_index_at(event_one),
        index_source_identity="d" * 64,
        server_time_ms=_server_ms(event_one),
        source_identity=SOURCE_IDENTITY,
        evaluated_at_utc=event_one.local_received_at_utc + timedelta(milliseconds=100),
        explicit_probe_invocation=True,
    )
    assert no_fill.outcome == "NO_MARKETABLE_DEPTH"
    assert no_fill.journal_result.state.open_paper_orders[0].status is PaperOrderStatus.PENDING
    assert no_fill.journal_result.state.cash_balance == D("100")
    assert no_fill.journal_result.state.position_quantity == ZERO

    # Restart after a non-fill; the next valid event may still act on the same order.
    adapter, journal, _ = _adapter(tmp_path, probe=True)
    event_two = _pending_book(
        instrument,
        base + timedelta(seconds=2),
        ask="2.8",
        ask_depth="0.1",
        change_id=102,
    )
    partial = adapter.evaluate_pending_order_event(
        order_id=opened.order_id,
        candidate=candidate,
        instrument=instrument,
        book=event_two,
        index_price_usdc_per_eth=INDEX,
        index_timestamp_utc=_index_at(event_two),
        index_source_identity="d" * 64,
        server_time_ms=_server_ms(event_two),
        source_identity=SOURCE_IDENTITY,
        evaluated_at_utc=event_two.local_received_at_utc + timedelta(milliseconds=100),
        explicit_probe_invocation=True,
    )
    partial_state = partial.journal_result.state
    assert partial.outcome == "ESTIMATED_PARTIAL_FILL"
    assert partial_state.paper_orders[-1].status is PaperOrderStatus.PARTIALLY_FILLED
    assert partial_state.paper_orders[-1].filled_quantity == D("0.1")
    assert partial_state.position_quantity == D("0.1")
    assert partial_state.cash_balance < D("100")
    assert partial_state.fees_paid > ZERO
    assert partial_state.position_risk_reservation_usdc > ZERO
    assert partial_state.reserved_cash_usdc > ZERO
    assert partial_state.aggregate_risk_exposure_usdc <= D("5")
    partial_receipt = json.loads(partial.evidence_path.read_text(encoding="utf-8"))
    assert partial_receipt["classification"] == "SYNTHETIC_FIXTURE_PAPER_ORDER_MECHANICS"
    assert partial_receipt["paper_accounting_after_estimate"]["cash_usdc"] == str(
        partial_state.cash_balance
    )
    assert partial_receipt["paper_accounting_after_estimate"]["position_quantity_eth"] == "0.1"
    assert (
        D(partial_receipt["paper_accounting_after_estimate"]["fees_paid_usdc"])
        == partial_state.fees_paid
    )

    # Same event after another restart is idempotent and adds no journal entries.
    event_count = len(journal.events())
    adapter, journal, _ = _adapter(tmp_path, probe=True)
    duplicate = adapter.evaluate_pending_order_event(
        order_id=opened.order_id,
        candidate=candidate,
        instrument=instrument,
        book=event_two,
        index_price_usdc_per_eth=INDEX,
        index_timestamp_utc=_index_at(event_two),
        index_source_identity="d" * 64,
        server_time_ms=_server_ms(event_two),
        source_identity=SOURCE_IDENTITY,
        evaluated_at_utc=event_two.local_received_at_utc + timedelta(milliseconds=100),
        explicit_probe_invocation=True,
    )
    assert duplicate.journal_result.already_applied
    assert len(journal.events()) == event_count
    assert duplicate.journal_result.state.position_quantity == D("0.1")

    event_three = _pending_book(
        instrument,
        base + timedelta(seconds=3),
        ask="2.8",
        ask_depth="0.2",
        change_id=103,
    )
    final = adapter.evaluate_pending_order_event(
        order_id=opened.order_id,
        candidate=candidate,
        instrument=instrument,
        book=event_three,
        index_price_usdc_per_eth=INDEX,
        index_timestamp_utc=_index_at(event_three),
        index_source_identity="d" * 64,
        server_time_ms=_server_ms(event_three),
        source_identity=SOURCE_IDENTITY,
        evaluated_at_utc=event_three.local_received_at_utc + timedelta(milliseconds=100),
        explicit_probe_invocation=True,
    )
    final_state = final.journal_result.state
    assert final.outcome == "ESTIMATED_FULL_FILL"
    assert final_state.paper_orders[-1].status is PaperOrderStatus.FILLED
    assert final_state.paper_orders[-1].filled_quantity == D("0.3")
    assert final_state.open_paper_orders == ()
    assert final_state.reserved_cash_usdc == ZERO
    assert final_state.position_quantity == D("0.3")
    assert final_state.position_risk_reservation_usdc <= D("5")
    assert final_state.aggregate_risk_exposure_usdc <= D("5")
    final_receipt = json.loads(final.evidence_path.read_text(encoding="utf-8"))
    assert final_receipt["paper_accounting_after_estimate"]["realized_pnl_usdc"] == "0"
    assert (
        D(final_receipt["paper_accounting_after_estimate"]["aggregate_risk_exposure_usdc"])
        <= D("5")
    )
    lifecycle = [event.event_type for event in journal.events()]
    assert lifecycle.count("PAPER_ORDER_EVALUATION") == 3
    assert lifecycle.count("PAPER_BUY_OPEN") == 2
    assert lifecycle.count("PAPER_DECISION") == 2
    assert len(list((tmp_path / "paper-evidence").glob("pending-event-*.json"))) == 6
    assert journal_path.is_file()


def test_persistent_pending_order_nonfill_cancel_and_risk_cap(tmp_path: Path) -> None:
    adapter, journal, _ = _adapter(tmp_path, probe=True)
    instrument, candidate, _ = _future_pending_context()
    base = datetime.now(UTC) + timedelta(seconds=5)
    opened_book = _pending_book(
        instrument, base, ask="3.8", ask_depth="1", change_id=200
    )
    opened = adapter.open_pending_entry(
        order_id="pending-cancel-order-001",
        candidate=candidate,
        instrument=instrument,
        book=opened_book,
        index_price_usdc_per_eth=INDEX,
        index_timestamp_utc=_index_at(opened_book),
        index_source_identity="d" * 64,
        server_time_ms=_server_ms(opened_book),
        source_identity=SOURCE_IDENTITY,
        limit_price_usdc_per_eth=D("3.0"),
        requested_quantity_eth=D("0.2"),
        explicit_probe_invocation=True,
    )
    for offset, change_id, ask, ask_depth in (
        (1, 201, "3.0", "1"),
        (2, 202, "2.8", "0.05"),
    ):
        event = _pending_book(
            instrument,
            base + timedelta(seconds=offset),
            ask=ask,
            ask_depth=ask_depth,
            change_id=change_id,
        )
        result = adapter.evaluate_pending_order_event(
            order_id=opened.order_id,
            candidate=candidate,
            instrument=instrument,
            book=event,
            index_price_usdc_per_eth=INDEX,
            index_timestamp_utc=_index_at(event),
            index_source_identity="d" * 64,
            server_time_ms=_server_ms(event),
            source_identity=SOURCE_IDENTITY,
            evaluated_at_utc=event.local_received_at_utc + timedelta(milliseconds=100),
            explicit_probe_invocation=True,
        )
        assert result.outcome == "NO_MARKETABLE_DEPTH"
    pending = journal.state().open_paper_orders[0]
    cancel_time = base + timedelta(seconds=3)
    cancelled = adapter.cancel_pending_order(
        order_id=opened.order_id,
        update_id="operator-cancel-001",
        source_identity=SOURCE_IDENTITY,
        reason_code="FIXTURE_CANCEL_AFTER_NONFILL",
        occurred_at_utc=cancel_time,
    )
    assert cancelled.state.open_paper_orders == ()
    assert cancelled.state.paper_orders[-1].status is PaperOrderStatus.CANCELLED
    assert cancelled.state.available_cash_usdc == D("100")
    assert cancelled.state.aggregate_risk_exposure_usdc == ZERO
    assert pending.reserved_cash_usdc > ZERO
    cancel_receipt = next(
        path
        for path in (tmp_path / "paper-evidence").glob("pending-cancel-*.json")
        if not path.name.endswith("-journal.json")
    )
    cancel_payload = json.loads(cancel_receipt.read_text(encoding="utf-8"))
    assert cancel_payload["classification"] == "SYNTHETIC_FIXTURE_PAPER_ORDER_MECHANICS"
    assert cancel_payload["released_reserved_cash_usdc"] == str(pending.reserved_cash_usdc)

    expensive = _pending_book(
        instrument,
        base + timedelta(seconds=4),
        ask="70",
        ask_depth="1",
        change_id=203,
    )
    with pytest.raises(EthUsdcPaperError, match="exceeds cash or shared risk"):
        adapter.open_pending_entry(
            order_id="pending-over-cap-order-001",
            candidate=candidate,
            instrument=instrument,
            book=expensive,
            index_price_usdc_per_eth=INDEX,
            index_timestamp_utc=_index_at(expensive),
            index_source_identity="d" * 64,
            server_time_ms=_server_ms(expensive),
            source_identity="e" * 64,
            limit_price_usdc_per_eth=D("60"),
            requested_quantity_eth=D("0.1"),
            explicit_probe_invocation=True,
        )
    assert all(
        item.order_id != "pending-over-cap-order-001"
        for item in journal.state().paper_orders
    )


def test_pending_order_rejects_gap_stale_and_cross_identity_events(tmp_path: Path) -> None:
    adapter, journal, _ = _adapter(tmp_path, probe=True)
    instrument, candidate, _ = _future_pending_context()
    base = datetime.now(UTC) + timedelta(seconds=5)
    opened_book = _pending_book(
        instrument, base, ask="3.8", ask_depth="1", change_id=300
    )
    opened = adapter.open_pending_entry(
        order_id="pending-invalid-event-order-001",
        candidate=candidate,
        instrument=instrument,
        book=opened_book,
        index_price_usdc_per_eth=INDEX,
        index_timestamp_utc=_index_at(opened_book),
        index_source_identity="d" * 64,
        server_time_ms=_server_ms(opened_book),
        source_identity=SOURCE_IDENTITY,
        limit_price_usdc_per_eth=D("3.0"),
        requested_quantity_eth=D("0.2"),
        explicit_probe_invocation=True,
    )
    gap = _pending_book(
        instrument,
        base + timedelta(seconds=1),
        ask="3.8",
        ask_depth="1",
        change_id=302,
    )
    with pytest.raises(EthUsdcPaperError, match="continuity"):
        adapter.evaluate_pending_order_event(
            order_id=opened.order_id,
            candidate=candidate,
            instrument=instrument,
            book=replace(gap, continuity_state="SEQUENCE_GAP"),
            index_price_usdc_per_eth=INDEX,
            index_timestamp_utc=_index_at(gap),
            index_source_identity="d" * 64,
            server_time_ms=_server_ms(gap),
            source_identity=SOURCE_IDENTITY,
            evaluated_at_utc=gap.local_received_at_utc + timedelta(milliseconds=100),
            explicit_probe_invocation=True,
        )
    wrong_identity = _pending_book(
        instrument,
        base + timedelta(seconds=1),
        ask="3.8",
        ask_depth="1",
        change_id=301,
    )
    with pytest.raises(EthUsdcPaperError, match="frozen source identity"):
        adapter.evaluate_pending_order_event(
            order_id=opened.order_id,
            candidate=candidate,
            instrument=instrument,
            book=wrong_identity,
            index_price_usdc_per_eth=INDEX,
            index_timestamp_utc=_index_at(wrong_identity),
            index_source_identity="d" * 64,
            server_time_ms=_server_ms(wrong_identity),
            source_identity="f" * 64,
            evaluated_at_utc=wrong_identity.local_received_at_utc + timedelta(milliseconds=100),
            explicit_probe_invocation=True,
        )
    with pytest.raises(EthUsdcPaperError, match="2000 ms evaluation-age guard"):
        adapter.evaluate_pending_order_event(
            order_id=opened.order_id,
            candidate=candidate,
            instrument=instrument,
            book=wrong_identity,
            index_price_usdc_per_eth=INDEX,
            index_timestamp_utc=_index_at(wrong_identity),
            index_source_identity="d" * 64,
            server_time_ms=_server_ms(wrong_identity),
            source_identity=SOURCE_IDENTITY,
            evaluated_at_utc=wrong_identity.venue_timestamp_utc + timedelta(seconds=3),
            explicit_probe_invocation=True,
        )
    with pytest.raises(EthUsdcPaperError, match="emergency stop"):
        adapter.evaluate_pending_order_event(
            order_id=opened.order_id,
            candidate=candidate,
            instrument=instrument,
            book=wrong_identity,
            index_price_usdc_per_eth=INDEX,
            index_timestamp_utc=_index_at(wrong_identity),
            index_source_identity="d" * 64,
            server_time_ms=_server_ms(wrong_identity),
            source_identity=SOURCE_IDENTITY,
            evaluated_at_utc=wrong_identity.local_received_at_utc + timedelta(milliseconds=100),
            explicit_probe_invocation=True,
            emergency_stop=True,
        )
    stale = _pending_book(
        instrument,
        base + timedelta(seconds=1),
        ask="3.8",
        ask_depth="1",
        change_id=301,
    )
    with pytest.raises(EthUsdcPaperError, match="index-to-book skew"):
        adapter.evaluate_pending_order_event(
            order_id=opened.order_id,
            candidate=candidate,
            instrument=instrument,
            book=stale,
            index_price_usdc_per_eth=INDEX,
            index_timestamp_utc=stale.venue_timestamp_utc - timedelta(seconds=3),
            index_source_identity="d" * 64,
            server_time_ms=_server_ms(stale),
            source_identity=SOURCE_IDENTITY,
            evaluated_at_utc=stale.local_received_at_utc + timedelta(milliseconds=100),
            explicit_probe_invocation=True,
        )
    assert journal.state().open_paper_orders[0].status is PaperOrderStatus.PENDING
    assert not any(
        event.event_type == "PAPER_ORDER_EVALUATION" for event in journal.events()
    )


def test_validated_book_callback_drives_persistent_paper_order_across_restarts(
    tmp_path: Path,
) -> None:
    from tools.ov1_eth_usdc_options_book_stream_008 import _event_clock_validation

    mission_id = "OV1_ETH_USDC_EVENT_DRIVEN_PAPER_GATE_009"
    instrument, candidate, _ = _future_pending_context()
    (tmp_path / "normal-mode").mkdir()
    (tmp_path / "persistent-probe").mkdir()
    normal_adapter, normal_journal, _ = _adapter(
        tmp_path / "normal-mode", probe=False, mission_id=mission_id
    )
    assert normal_journal.state().position_quantity == ZERO
    with pytest.raises(EthUsdcPublicCycleError, match="probe gate"):
        PersistentPendingOrderBookCallback(
            adapter=normal_adapter,
            candidate=candidate,
            instrument=instrument,
            order_id="must-not-open-normal-mode",
            source_identity=SOURCE_IDENTITY,
            limit_price_usdc_per_eth=D("3.0"),
            requested_quantity_eth=D("0.3"),
            clock_diagnostic_for_event=lambda _event: {},
            mission_id=mission_id,
            explicit_probe_invocation=True,
            controlled_test_execution=True,
            execution_label=NON_ALPHA_ENGINEERING_PROBE,
        )

    paper_root = tmp_path / "persistent-probe"
    adapter, journal, journal_path = _adapter(
        paper_root, probe=True, mission_id=mission_id
    )
    order_id = "callback-persistent-order-002"
    with pytest.raises(EthUsdcPublicCycleError, match="mission ID is not authorized"):
        PersistentPendingOrderBookCallback(
            adapter=adapter,
            candidate=candidate,
            instrument=instrument,
            order_id="unauthorized-mission-order",
            source_identity=SOURCE_IDENTITY,
            limit_price_usdc_per_eth=D("3.0"),
            requested_quantity_eth=D("0.3"),
            clock_diagnostic_for_event=lambda _event: {},
            mission_id="UNAUTHORIZED_MISSION_ID",
            explicit_probe_invocation=True,
            controlled_test_execution=True,
            execution_label=NON_ALPHA_ENGINEERING_PROBE,
        )
    clock_sequence = 0

    def _utc(value: datetime) -> str:
        return value.astimezone(UTC).isoformat(timespec="microseconds").replace("+00:00", "Z")

    def _epoch_ms(value: datetime) -> int:
        epoch = datetime(1970, 1, 1, tzinfo=UTC)
        delta = value.astimezone(UTC) - epoch
        return delta.days * 86_400_000 + delta.seconds * 1_000 + delta.microseconds // 1_000

    def _clock_response(
        sequence: int,
        requested_at: datetime,
        received_at: datetime,
        *,
        server_offset_ms: int,
    ) -> PublicJsonRpcResponse:
        nonlocal clock_sequence
        clock_sequence += 1
        request = PublicRequestEvidence(
            sequence=sequence,
            method="public/get_time",
            params={},
            request_url="fixture://deribit/public/get_time",
            requested_at_utc=_utc(requested_at),
            received_at_utc=_utc(received_at),
            http_status=200,
            body_bytes=2,
            complete=True,
            body_sha256=hashlib.sha256(f"clock-{clock_sequence}".encode()).hexdigest(),
            content_encoding=None,
        )
        midpoint_ms = (_epoch_ms(requested_at) + _epoch_ms(received_at)) // 2
        return PublicJsonRpcResponse(
            request=request,
            result=midpoint_ms + server_offset_ms,
        )

    def _clock_diagnostic(event: ValidatedBookEvent) -> dict[str, object]:
        received_at = datetime.fromisoformat(event.receipt.received_at_utc.replace("Z", "+00:00"))
        processed_at = datetime.fromisoformat(event.processed_at_utc.replace("Z", "+00:00"))
        before_requested = received_at - timedelta(milliseconds=20)
        before_received = received_at - timedelta(milliseconds=10)
        after_requested = max(datetime.now(UTC), processed_at) + timedelta(milliseconds=5)
        after_received = after_requested + timedelta(milliseconds=5)
        evaluation_at = after_received + timedelta(milliseconds=5)
        server_offset = 2_500 if event.book.change_id == 103 else 0
        return _event_clock_validation(
            _clock_response(
                1,
                before_requested,
                before_received,
                server_offset_ms=server_offset,
            ),
            _clock_response(
                2,
                after_requested,
                after_received,
                server_offset_ms=server_offset,
            ),
            event,
            evaluation_at_utc=evaluation_at,
        )

    def _callback(active_adapter: EthUsdcOptionsPaperAdapter) -> PersistentPendingOrderBookCallback:
        return PersistentPendingOrderBookCallback(
            adapter=active_adapter,
            candidate=candidate,
            instrument=instrument,
            order_id=order_id,
            source_identity=SOURCE_IDENTITY,
            limit_price_usdc_per_eth=D("3.0"),
            requested_quantity_eth=D("0.3"),
            clock_diagnostic_for_event=_clock_diagnostic,
            mission_id=mission_id,
            explicit_probe_invocation=True,
            controlled_test_execution=True,
            execution_label=NON_ALPHA_ENGINEERING_PROBE,
        )

    class _FakeSocket:
        def __init__(self, frames: list[bytes]) -> None:
            self.frames = frames
            self.sent: list[str] = []

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def send(self, value: str) -> None:
            self.sent.append(value)

        async def recv(self) -> bytes:
            if not self.frames:
                raise TimeoutError
            return self.frames.pop(0)

    channel = f"book.{instrument.instrument_name}.100ms"
    channels = [channel, ETH_USDC_INDEX_CHANNEL]

    def _ack(request_id: int) -> bytes:
        return json.dumps(
            {"jsonrpc": "2.0", "id": request_id, "result": channels},
            separators=(",", ":"),
        ).encode()

    def _index(timestamp_ms: int) -> bytes:
        return json.dumps(
            {
                "jsonrpc": "2.0",
                "method": "subscription",
                "params": {
                    "channel": ETH_USDC_INDEX_CHANNEL,
                    "data": {
                        "index_name": "eth_usdc",
                        "timestamp": timestamp_ms,
                        "price": float(INDEX),
                    },
                },
            },
            separators=(",", ":"),
        ).encode()

    def _book_frame(
        *,
        kind: str,
        timestamp_ms: int,
        change_id: int,
        prev_change_id: int | None,
        bid_actions: list[list[object]],
        ask_actions: list[list[object]],
    ) -> bytes:
        body: dict[str, object] = {
            "instrument_name": instrument.instrument_name,
            "type": kind,
            "timestamp": timestamp_ms,
            "change_id": change_id,
            "bids": bid_actions,
            "asks": ask_actions,
        }
        if prev_change_id is not None:
            body["prev_change_id"] = prev_change_id
        return json.dumps(
            {
                "jsonrpc": "2.0",
                "method": "subscription",
                "params": {"channel": channel, "data": body},
            },
            separators=(",", ":"),
        ).encode()

    def _frames(
        *,
        request_id: int,
        base_ms: int,
        snapshot_change_id: int,
        snapshot_ask: str,
        snapshot_depth: str,
        updates: tuple[tuple[int, int, str, str, str], ...],
    ) -> list[bytes]:
        ask_price = float(snapshot_ask)
        ask_depth = float(snapshot_depth)
        frames = [
            _ack(request_id),
            _index(base_ms - 100),
            _book_frame(
                kind="snapshot",
                timestamp_ms=base_ms,
                change_id=snapshot_change_id,
                prev_change_id=None,
                bid_actions=[["new", 2.6, 1.0]],
                ask_actions=[["new", ask_price, ask_depth]],
            ),
        ]
        for offset, (change_id, prev_change_id, ask_mode, next_ask, next_depth) in enumerate(
            updates, start=1
        ):
            timestamp_ms = base_ms + offset * 100
            frames.append(_index(timestamp_ms - 100))
            if ask_mode == "replace":
                ask_actions: list[list[object]] = [
                    ["delete", ask_price, 0],
                    ["new", float(next_ask), float(next_depth)],
                ]
                ask_price = float(next_ask)
                ask_depth = float(next_depth)
            elif ask_mode == "resize":
                ask_actions = [["change", ask_price, float(next_depth)]]
                ask_depth = float(next_depth)
            else:
                raise AssertionError(f"unknown fixture ask update {ask_mode}")
            frames.append(
                _book_frame(
                    kind="change",
                    timestamp_ms=timestamp_ms,
                    change_id=change_id,
                    prev_change_id=prev_change_id,
                    bid_actions=[["change", 2.6, 1.0]],
                    ask_actions=ask_actions,
                )
            )
        return frames

    session_sockets: list[_FakeSocket] = []
    connect_urls: list[str] = []

    def _run_session(
        frames: list[bytes],
        active_callback: PersistentPendingOrderBookCallback,
        request_id: int,
    ) -> BookStreamTranscript:
        socket = _FakeSocket(frames)
        session_sockets.append(socket)

        def _connect(url: str, **_kwargs: object) -> _FakeSocket:
            connect_urls.append(url)
            return socket

        return asyncio.run(
            collect_one_public_book_session(
                instrument,
                authorization_expires_at_utc=datetime.now(UTC) + timedelta(minutes=2),
                request_id=request_id,
                caps=BookStreamCaps(
                    max_session_seconds=2.0,
                    max_received_messages=40,
                    max_total_payload_bytes=512 * 1024,
                ),
                websocket_connect=_connect,
                on_validated_event=active_callback,
                include_index_channel=True,
            )
        )

    base_one = _epoch_ms(datetime.now(UTC)) - 1_500
    callback_one = _callback(adapter)
    session_one = _run_session(
        _frames(
            request_id=71_001,
            base_ms=base_one,
            snapshot_change_id=100,
            snapshot_ask="3.8",
            snapshot_depth="1",
            updates=(
                (101, 100, "resize", "3.8", "1"),
                (102, 101, "replace", "3.2", "0.2"),
                (103, 102, "resize", "3.2", "0.2"),
            ),
        ),
        callback_one,
        71_001,
    )
    assert session_one.subscription_acknowledged
    assert session_one.failure_code is None
    assert session_one.stop_reason == "EVENT_HANDLER_STOP:MARKET_EVENT_REJECTED"
    assert [item["status"] for item in callback_one.receipts] == [
        "SNAPSHOT_NO_ORDER_ACTION",
        "PENDING_OPENED",
        "ORDER_EVALUATED",
        "MARKET_EVENT_REJECTED",
    ]
    assert callback_one.receipts[1]["outcome"] == "PENDING_NO_FILL_ON_OPEN_EVENT"
    assert callback_one.receipts[2]["outcome"] == "NO_MARKETABLE_DEPTH"
    assert callback_one.receipts[3]["event_clock_diagnostic"]["freshness_pass"] is False
    assert callback_one.receipts[3]["accounting_before"] == callback_one.receipts[3]["accounting_after"]
    after_session_one = journal.state()
    assert after_session_one.paper_orders[0].status is PaperOrderStatus.PENDING
    assert after_session_one.paper_orders[0].last_market_change_id == 102
    assert after_session_one.position_quantity == ZERO
    assert after_session_one.cash_balance == D("100")
    assert after_session_one.reserved_cash_usdc > ZERO
    assert after_session_one.aggregate_risk_exposure_usdc <= D("5")

    # Process restart: reconstruct the existing journal and adapter, then continue from a new snapshot epoch.
    adapter, journal, journal_path = _adapter(
        paper_root, probe=True, mission_id=mission_id
    )
    callback_two = _callback(adapter)
    base_two = max(_epoch_ms(datetime.now(UTC)) - 1_500, base_one + 500)
    session_two = _run_session(
        _frames(
            request_id=71_002,
            base_ms=base_two,
            snapshot_change_id=103,
            snapshot_ask="3.2",
            snapshot_depth="0.2",
            updates=((104, 103, "replace", "2.8", "0.1"),),
        ),
        callback_two,
        71_002,
    )
    assert session_two.subscription_acknowledged
    assert session_two.failure_code is None
    assert callback_two.receipts[-1]["status"] == "ORDER_EVALUATED"
    assert callback_two.receipts[-1]["outcome"] == "ESTIMATED_PARTIAL_FILL"
    partial_state = journal.state()
    assert partial_state.paper_orders[0].status is PaperOrderStatus.PARTIALLY_FILLED
    assert partial_state.paper_orders[0].filled_quantity == D("0.1")
    assert partial_state.position_quantity == D("0.1")
    assert partial_state.cash_balance < D("100")
    assert partial_state.fees_paid > ZERO
    assert partial_state.reserved_cash_usdc > ZERO
    assert partial_state.position_risk_reservation_usdc > ZERO
    assert partial_state.aggregate_risk_exposure_usdc <= D("5")
    partial_event = callback_two.last_validated_event
    assert partial_event is not None and partial_event.book.change_id == 104

    # Second restart and exact replay: the event is revalidated and the journal remains idempotent.
    adapter, journal, journal_path = _adapter(
        paper_root, probe=True, mission_id=mission_id
    )
    callback_three = _callback(adapter)
    before_duplicate_events = journal.events()
    duplicate_stop = callback_three(partial_event)
    after_duplicate_events = journal.events()
    assert duplicate_stop is None
    assert len(after_duplicate_events) == len(before_duplicate_events)
    assert callback_three.receipts[-1]["status"] == "DUPLICATE_REPLAY_NOOP"
    assert callback_three.receipts[-1]["accounting_before"] == callback_three.receipts[-1]["accounting_after"]

    # A broken update after reconnect is rejected by the existing stream reducer before the ledger callback.
    base_three = max(_epoch_ms(datetime.now(UTC)) - 1_500, base_two + 300)
    journal_before_gap = len(journal.events())
    session_three = _run_session(
        _frames(
            request_id=71_003,
            base_ms=base_three,
            snapshot_change_id=104,
            snapshot_ask="2.8",
            snapshot_depth="0.1",
            updates=((106, 105, "resize", "2.8", "0.1"),),
        ),
        callback_three,
        71_003,
    )
    assert session_three.failure_code == "SEQUENCE_GAP"
    assert len(journal.events()) == journal_before_gap
    assert session_three.frame_receipts[-1].accepted is False
    assert session_three.frame_receipts[-1].rejection_code == "SEQUENCE_GAP"

    # A fresh reconnect snapshot and its next linked update finish only the remainder.
    base_four = max(_epoch_ms(datetime.now(UTC)) - 1_500, base_two + 500)
    session_four = _run_session(
        _frames(
            request_id=71_004,
            base_ms=base_four,
            snapshot_change_id=104,
            snapshot_ask="2.8",
            snapshot_depth="0.1",
            updates=((105, 104, "resize", "2.8", "0.3"),),
        ),
        callback_three,
        71_004,
    )
    assert session_four.subscription_acknowledged
    assert session_four.failure_code is None
    assert session_four.stop_reason == "EVENT_HANDLER_STOP:PAPER_ORDER_TERMINAL", callback_three.receipts[-1]
    final_state = journal.state()
    assert final_state.paper_orders[0].status is PaperOrderStatus.FILLED
    assert final_state.paper_orders[0].filled_quantity == D("0.3")
    assert final_state.position_quantity == D("0.3")
    assert final_state.reserved_cash_usdc == ZERO
    assert final_state.cash_balance < D("100")
    assert final_state.fees_paid > ZERO
    assert final_state.realized_pnl == ZERO
    assert final_state.position_risk_reservation_usdc > ZERO
    assert final_state.aggregate_risk_exposure_usdc <= D("5")
    assert final_state.equity_usdc is None
    assert journal_path.is_file()

    session_transcripts = [session_one, session_two, session_three, session_four]
    session_receipts = [
        {
            "session_number": number,
            "request_id": transcript.request_id,
            "request_sha256": transcript.request_sha256,
            "channels": list(transcript.channels),
            "subscription_acknowledged": transcript.subscription_acknowledged,
            "stop_reason": transcript.stop_reason,
            "failure_code": transcript.failure_code,
            "received_message_count": transcript.received_message_count,
            "received_payload_bytes": transcript.received_payload_bytes,
            "snapshot_change_id": transcript.snapshot_change_id,
            "final_change_id": transcript.final_change_id,
            "incremental_update_count": transcript.incremental_update_count,
            "frame_receipts": [frame.to_dict() for frame in transcript.frame_receipts],
            "transcript_sha256": transcript.transcript_sha256,
        }
        for number, transcript in enumerate(session_transcripts, start=1)
    ]
    journal_receipts = [
        {
            "sequence": item.sequence,
            "event_type": item.event_type,
            "occurred_at_utc": item.occurred_at_utc,
            "previous_hash": item.previous_hash,
            "event_hash": item.event_hash,
            "payload": json.loads(item.payload_json),
        }
        for item in journal.events()
    ]
    timeline = {
        "classification": "SYNTHETIC_FIXTURE_ONLY_NON_ALPHA_ENGINEERING_PROBE",
        "mission_id": mission_id,
        "baseline_head": "4e83eff006ba53cd236db75bdb5a23eca3696d4d",
        "instrument_id": instrument.instrument_name,
        "selection_rule": candidate.selection_rule,
        "order_id": order_id,
        "probe_label": NON_ALPHA_ENGINEERING_PROBE,
        "controlled_test_execution": True,
        "sequence": ["snapshot ignored", "pending open", "no-fill", "stale reject", "restart", "partial fill", "restart", "duplicate replay", "sequence gap reject", "reconnect", "remaining fill"],
        "sessions": session_receipts,
        "callback_event_receipts": (
            callback_one.receipts + callback_two.receipts + callback_three.receipts
        ),
        "paper_journal_events": journal_receipts,
        "final_accounting": callback_three.receipts[-1]["accounting_after"],
        "request_counts": {"public_rest": 0, "real_websocket": 0, "private_api": 0, "exchange_orders": 0},
        "fake_websocket_connect_calls": len(connect_urls),
        "fake_websocket_urls": connect_urls,
        "risk_cap_usdc": "5",
        "starting_cash_usdc": "100",
        "fill_semantics": "SYNTHETIC_ESTIMATES_FROM_CONTROLLED_DISPLAYED_DEPTH_WITH_ADVERSE_TICK",
        "unrealized_pnl": "UNKNOWN_OPEN_OPTION_LIQUIDATION",
        "alpha_claim": False,
    }
    (tmp_path / "callback_to_ledger_timeline.json").write_text(
        json.dumps(timeline, sort_keys=True, indent=2, allow_nan=False) + "\n",
        encoding="utf-8",
    )
    assert len(connect_urls) == 4
    assert all(url == "wss://www.deribit.com/ws/api/v2" for url in connect_urls)
    assert all(socket.sent for socket in session_sockets)
    assert all(
        item["execution_label"] == NON_ALPHA_ENGINEERING_PROBE
        for item in callback_one.receipts
    )
    assert all(item["real_exchange_order"] is False for item in callback_one.receipts)
    for callback_receipt in (
        callback_one.receipts + callback_two.receipts + callback_three.receipts
    ):
        assert D(callback_receipt["accounting_after"]["aggregate_risk_exposure_usdc"]) <= D("5")


def test_callback_driven_full_position_exit_reconciles_after_restart_and_replay(
    tmp_path: Path,
) -> None:
    mission_id = "OV1_ETH_USDC_EVENT_DRIVEN_PAPER_GATE_009"
    adapter, journal, journal_path, instrument, candidate, _, entry_book, _ = (
        _persistent_filled_position(
            tmp_path,
            order_id="full-exit-entry-order-003",
            mission_id=mission_id,
        )
    )
    initial_state = journal.state()
    quantity = initial_state.position_quantity
    assert quantity == D("0.1")
    assert initial_state.position_risk_reservation_usdc > ZERO
    order_id = "full-exit-order-003"
    first_at = entry_book.venue_timestamp_utc + timedelta(seconds=3)
    intent_event = _validated_exit_event(
        instrument,
        at=first_at,
        change_id=102,
        prev_change_id=101,
        bids=(EthUsdcPriceLevel(D("2.6"), D("0.1")),),
    )

    stale_callback = _full_exit_callback(
        adapter,
        candidate=candidate,
        instrument=instrument,
        order_id=order_id,
        quantity=quantity,
        clock_diagnostic_for_event=lambda event: _exit_event_clock(event, fresh=False),
    )
    before_stale = journal.events()
    assert stale_callback(intent_event) == "MARKET_EVENT_REJECTED"
    assert stale_callback.receipts[-1]["status"] == "MARKET_EVENT_REJECTED"
    assert journal.events() == before_stale

    callback = _full_exit_callback(
        adapter,
        candidate=candidate,
        instrument=instrument,
        order_id=order_id,
        quantity=quantity,
    )
    assert callback(intent_event) is None
    pending_state = journal.state()
    pending_order = next(item for item in pending_state.paper_orders if item.order_id == order_id)
    assert pending_order.side is OrderSide.SELL
    assert pending_order.status is PaperOrderStatus.PENDING
    assert pending_order.requested_quantity == quantity
    assert pending_order.reserved_cash_usdc == ZERO
    assert pending_order.reserved_risk_usdc == ZERO
    assert callback.receipts[-1]["status"] == "EXIT_PENDING"
    assert callback.receipts[-1]["outcome"] == "EXIT_PENDING_NO_FILL_ON_INTENT_EVENT"
    assert pending_state.position_quantity == quantity
    assert pending_state.cost_basis == initial_state.cost_basis
    assert pending_state.cash_balance == initial_state.cash_balance
    assert pending_state.position_risk_reservation_usdc == initial_state.position_risk_reservation_usdc
    assert pending_state.aggregate_risk_exposure_usdc == initial_state.aggregate_risk_exposure_usdc

    nofill_event = _validated_exit_event(
        instrument,
        at=first_at + timedelta(seconds=1),
        change_id=103,
        prev_change_id=102,
        bids=(EthUsdcPriceLevel(D("2.4"), D("0.05")),),
    )
    assert callback(nofill_event) is None
    nofill_state = journal.state()
    assert callback.receipts[-1]["status"] == "EXIT_PENDING"
    assert callback.receipts[-1]["outcome"] == "NO_MARKETABLE_DEPTH"
    assert nofill_state.open_paper_orders[0].status is PaperOrderStatus.PENDING
    assert nofill_state.position_quantity == quantity
    assert nofill_state.cost_basis == initial_state.cost_basis
    assert nofill_state.cash_balance == initial_state.cash_balance
    assert nofill_state.fees_paid == initial_state.fees_paid
    assert nofill_state.realized_pnl == initial_state.realized_pnl
    assert nofill_state.aggregate_risk_exposure_usdc == initial_state.aggregate_risk_exposure_usdc

    with pytest.raises(PaperJournalIntegrityError, match="partial paper exits are unsupported"):
        journal.record_paper_order_status(
            order_id=order_id,
            update_id="unsupported-partial",
            instrument_id=instrument.instrument_name,
            side=OrderSide.SELL,
            requested_quantity=quantity,
            filled_quantity=quantity / D("2"),
            reserved_risk_usdc=ZERO,
            status=PaperOrderStatus.PARTIALLY_FILLED,
            source_identity=SOURCE_IDENTITY,
            reason_code="UNSUPPORTED_PARTIAL_EXIT",
            occurred_at_utc=_after_journal_event(journal),
            fill_intent_id=order_id,
        )
    assert journal.state().open_paper_orders[0].status is PaperOrderStatus.PENDING

    nofill_event_count = len(journal.events())
    assert callback(nofill_event) is None
    assert callback.receipts[-1]["status"] == "DUPLICATE_REPLAY_NOOP"
    assert callback.receipts[-1]["accounting_before"] == callback.receipts[-1]["accounting_after"]
    assert len(journal.events()) == nofill_event_count

    # Reconstruct both adapter and callback from SQLite after the no-fill checkpoint.
    adapter, journal, _ = _adapter(
        tmp_path, probe=True, mission_id=mission_id
    )
    restarted_callback = _full_exit_callback(
        adapter,
        candidate=candidate,
        instrument=instrument,
        order_id=order_id,
        quantity=quantity,
    )
    next_at = first_at + timedelta(seconds=2)
    valid_update = _validated_exit_event(
        instrument,
        at=next_at,
        change_id=104,
        prev_change_id=103,
        bids=(EthUsdcPriceLevel(D("2.4"), D("0.1")),),
    )
    before_rejected_events = journal.events()
    out_of_order_event = _validated_exit_event(
        instrument,
        at=first_at + timedelta(milliseconds=500),
        change_id=103,
        prev_change_id=102,
        bids=(EthUsdcPriceLevel(D("2.4"), D("0.1")),),
    )
    assert restarted_callback(out_of_order_event) == "MARKET_EVENT_REJECTED"
    assert journal.events() == before_rejected_events
    mismatched_event = replace(
        valid_update,
        book=replace(valid_update.book, instrument_name="ETH_USDC-OTHER-2420-C"),
    )
    assert restarted_callback(mismatched_event) == "MARKET_EVENT_REJECTED"
    assert journal.events() == before_rejected_events
    sequence_gap_event = replace(valid_update, sequence_continuity_verified=False)
    assert restarted_callback(sequence_gap_event) == "MARKET_EVENT_REJECTED"
    assert journal.events() == before_rejected_events
    assert restarted_callback(valid_update) == "POSITION_CLOSED"
    assert restarted_callback.receipts[-1]["status"] == "POSITION_CLOSED"
    assert restarted_callback.receipts[-1]["outcome"] == "ESTIMATED_FULL_FILL"

    closed_state = journal.state()
    entry_fill = next(
        event for event in journal.events() if event.event_type == "PAPER_BUY_OPEN"
    )
    close_fill = next(
        event for event in journal.events() if event.event_type == "PAPER_SELL_CLOSE"
    )
    entry_payload = json.loads(entry_fill.payload_json)
    close_payload = json.loads(close_fill.payload_json)
    entry_quantity = D(entry_payload["quantity"])
    entry_fee = D(entry_payload["fee"])
    entry_cost = entry_quantity * D(entry_payload["price"]) + entry_fee
    exit_quantity = D(close_payload["quantity"])
    exit_fee = D(close_payload["fee"])
    exit_proceeds = exit_quantity * D(close_payload["price"]) - exit_fee
    expected_realized = exit_proceeds - entry_cost
    expected_exit_fee = adapter.fee_policy.fee(
        index_price=INDEX,
        quantity_contracts=exit_quantity / instrument.contract_size_eth_per_contract,
        contract_size_eth_per_contract=instrument.contract_size_eth_per_contract,
        option_premium_usdc_per_eth=D(close_payload["price"]),
    )
    assert exit_fee == expected_exit_fee
    assert closed_state.paper_orders[-1].status is PaperOrderStatus.FILLED
    assert closed_state.paper_orders[-1].filled_quantity == quantity
    assert closed_state.position_quantity == ZERO
    assert closed_state.cost_basis == ZERO
    assert closed_state.cash_balance == D("100") + expected_realized
    assert closed_state.realized_pnl == expected_realized
    assert closed_state.fees_paid == entry_fee + exit_fee
    assert closed_state.reserved_cash_usdc == ZERO
    assert closed_state.open_paper_orders == ()
    assert closed_state.position_risk_reservation_usdc == ZERO
    assert closed_state.aggregate_risk_exposure_usdc == ZERO
    assert closed_state.equity_usdc == closed_state.cash_balance
    exit_evidence = [
        json.loads(path.read_text(encoding="utf-8"))
        for path in (tmp_path / "paper-evidence").glob("pending-event-*.json")
    ]
    close_receipt = next(
        receipt
        for receipt in exit_evidence
        if receipt.get("event_type") == "PAPER_FULL_POSITION_EXIT_EVALUATION"
        and receipt["evaluation"]["outcome"] == "ESTIMATED_FULL_FILL"
    )
    assert close_receipt["classification"] == (
        "SYNTHETIC_FIXTURE_ONLY_NON_ALPHA_ENGINEERING_PROBE"
    )
    assert close_receipt["execution_model"]["fill_is_synthetic_estimate"] is True
    assert close_receipt["execution_model"]["passive_price_touch_is_fill_evidence"] is False
    assert close_receipt["fee_policy"]["modeled_exit_fee_usdc"] == str(exit_fee)

    # A persisted full exit survives a second restart; replay and a second close cannot double-count.
    final_event_count = len(journal.events())
    final_event_hash = closed_state.last_hash
    adapter, journal, _ = _adapter(tmp_path, probe=True, mission_id=mission_id)
    terminal_callback = _full_exit_callback(
        adapter,
        candidate=candidate,
        instrument=instrument,
        order_id=order_id,
        quantity=quantity,
    )
    assert terminal_callback(valid_update) == "PAPER_ORDER_TERMINAL"
    assert terminal_callback.receipts[-1]["status"] == "TERMINAL_ORDER_NOOP"
    duplicate_exit_callback = _full_exit_callback(
        adapter,
        candidate=candidate,
        instrument=instrument,
        order_id="duplicate-close-attempt-003",
        quantity=quantity,
    )
    assert duplicate_exit_callback(valid_update) == "MARKET_EVENT_REJECTED"
    assert duplicate_exit_callback.receipts[-1]["status"] == "MARKET_EVENT_REJECTED"
    assert len(journal.events()) == final_event_count
    assert journal.state().last_hash == final_event_hash
    assert journal.state().realized_pnl == expected_realized

    projection = PaperJournal.read_only_projection(journal_path)
    assert projection.status.value == "AVAILABLE"
    projected_events = [
        {
            "sequence": event.sequence,
            "event_type": event.event_type,
            "occurred_at_utc": event.occurred_at_utc,
            "previous_hash": event.previous_hash,
            "event_hash": event.event_hash,
            "paper_accounting_after": {
                "cash_usdc": str(event.state.cash_balance),
                "reserved_cash_usdc": str(event.state.reserved_cash_usdc),
                "position_quantity_eth": str(event.state.position_quantity),
                "cost_basis_usdc": str(event.state.cost_basis),
                "entry_and_exit_fees_paid_usdc": str(event.state.fees_paid),
                "realized_pnl_usdc": str(event.state.realized_pnl),
                "position_risk_reservation_usdc": str(
                    event.state.position_risk_reservation_usdc
                ),
                "outstanding_order_risk_usdc": str(
                    sum((item.reserved_risk_usdc for item in event.state.open_paper_orders), ZERO)
                ),
                "aggregate_risk_exposure_usdc": str(
                    event.state.aggregate_risk_exposure_usdc
                ),
            },
            "payload": json.loads(event.payload_json),
        }
        for event in projection.events
    ]
    timeline = {
        "classification": "SYNTHETIC_FIXTURE_ONLY_NON_ALPHA_ENGINEERING_PROBE",
        "experiment_id": "CALLBACK_DRIVEN_FULL_POSITION_EXIT_003",
        "mission_id": mission_id,
        "baseline_head": "4e83eff006ba53cd236db75bdb5a23eca3696d4d",
        "instrument_id": instrument.instrument_name,
        "order_id": order_id,
        "execution_label": NON_ALPHA_ENGINEERING_PROBE,
        "controlled_replay": [
            "POSITION_OPEN",
            "STALE_EVENT_REJECTED",
            "EXIT_PENDING",
            "NO_FILL_INSUFFICIENT_BID_DEPTH",
            "PARTIAL_EXIT_REJECTED",
            "DUPLICATE_NO_FILL_REPLAY_NOOP",
            "RESTART_BEFORE_EXIT",
            "OUT_OF_ORDER_EVENT_REJECTED",
            "MISMATCHED_EVENT_REJECTED",
            "SEQUENCE_GAP_REJECTED",
            "VALID_BOOK_UPDATE",
            "FULL_EXIT_ESTIMATE",
            "POSITION_CLOSED",
            "RESTART_AFTER_EXIT",
            "DUPLICATE_CLOSE_ATTEMPTS_NOOP",
            "ACCOUNTING_RECONCILIATION",
        ],
        "starting_cash_usdc": "100",
        "maximum_aggregate_risk_usdc": "5",
        "contract_multiplier_eth_per_contract": str(
            instrument.contract_size_eth_per_contract
        ),
        "closed_accounting": {
            "cash_usdc": str(closed_state.cash_balance),
            "reserved_cash_usdc": str(closed_state.reserved_cash_usdc),
            "position_quantity_eth": str(closed_state.position_quantity),
            "cost_basis_usdc": str(closed_state.cost_basis),
            "entry_fee_usdc": str(entry_fee),
            "exit_fee_usdc": str(exit_fee),
            "total_fees_paid_usdc": str(closed_state.fees_paid),
            "realized_net_pnl_usdc": str(closed_state.realized_pnl),
            "position_risk_reservation_usdc": str(
                closed_state.position_risk_reservation_usdc
            ),
            "outstanding_order_risk_usdc": "0",
            "aggregate_risk_exposure_usdc": str(
                closed_state.aggregate_risk_exposure_usdc
            ),
        },
        "callback_receipts": (
            stale_callback.receipts
            + callback.receipts
            + restarted_callback.receipts
            + terminal_callback.receipts
            + duplicate_exit_callback.receipts
        ),
        "paper_journal_events": projected_events,
        "network_requests": 0,
        "private_api_attempts": 0,
        "exchange_orders": 0,
        "alpha_claim": False,
        "all_fills_are_synthetic_estimates": True,
    }
    (tmp_path / "callback_full_position_exit_timeline.json").write_text(
        json.dumps(timeline, sort_keys=True, indent=2, allow_nan=False) + "\n",
        encoding="utf-8",
    )


def test_pending_full_exit_rejects_fee_and_cash_accounting_discrepancies(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    mission_id = "OV1_ETH_USDC_EVENT_DRIVEN_PAPER_GATE_009"
    adapter, journal, _, instrument, candidate, _, entry_book, _ = (
        _persistent_filled_position(
            tmp_path,
            order_id="mismatch-exit-entry-order-003",
            mission_id=mission_id,
        )
    )
    quantity = journal.state().position_quantity
    intent_book = _pending_book(
        instrument,
        entry_book.venue_timestamp_utc + timedelta(seconds=3),
        bid="2.6",
        bid_depth=str(quantity),
        ask="3.8",
        ask_depth="1",
        change_id=102,
    )
    adapter.open_pending_full_position_exit(
        order_id="mismatch-exit-order-003",
        candidate=candidate,
        instrument=instrument,
        book=intent_book,
        index_price_usdc_per_eth=INDEX,
        index_timestamp_utc=_index_at(intent_book),
        index_source_identity="d" * 64,
        server_time_ms=_server_ms(intent_book),
        source_identity=SOURCE_IDENTITY,
        requested_quantity_eth=quantity,
        explicit_probe_invocation=True,
    )

    def exit_event(change_id: int, offset_seconds: int) -> EthUsdcOrderBook:
        return _pending_book(
            instrument,
            entry_book.venue_timestamp_utc + timedelta(seconds=3 + offset_seconds),
            bid="2.4",
            bid_depth=str(quantity),
            ask="3.8",
            ask_depth="1",
            change_id=change_id,
        )

    fee_event = exit_event(103, 1)
    original_apply = journal.apply_paper_order_market_event

    def apply_with_wrong_fee(**kwargs):
        payload = dict(kwargs["evaluation_payload"])
        payload["estimated_fee_usdc"] = "0"
        return original_apply(**{**kwargs, "evaluation_payload": payload})

    monkeypatch.setattr(journal, "apply_paper_order_market_event", apply_with_wrong_fee)
    state_before_fee = journal.state()
    events_before_fee = journal.events()
    with pytest.raises(PaperIntentRejected, match="differs from its evaluated price, size, fee"):
        adapter.evaluate_pending_full_position_exit_event(
            order_id="mismatch-exit-order-003",
            candidate=candidate,
            instrument=instrument,
            book=fee_event,
            index_price_usdc_per_eth=INDEX,
            index_timestamp_utc=_index_at(fee_event),
            index_source_identity="d" * 64,
            server_time_ms=_server_ms(fee_event),
            source_identity=SOURCE_IDENTITY,
            evaluated_at_utc=fee_event.local_received_at_utc + timedelta(milliseconds=100),
            explicit_probe_invocation=True,
        )
    assert journal.events() == events_before_fee
    assert journal.state() == state_before_fee
    monkeypatch.setattr(journal, "apply_paper_order_market_event", original_apply)

    accounting_event = exit_event(104, 2)
    original_command_payload = journal._command_payload

    def command_payload_with_wrong_cash_delta(command, *, state):
        payload = original_command_payload(command, state=state)
        if command.fill.side is OrderSide.SELL:
            payload["cash_delta"] = str(D(payload["cash_delta"]) + D("0.01"))
        return payload

    monkeypatch.setattr(journal, "_command_payload", command_payload_with_wrong_cash_delta)
    events_before_accounting = journal.events()
    state_before_accounting = journal.state()
    with pytest.raises(PaperJournalIntegrityError, match="paper sell ledger arithmetic"):
        adapter.evaluate_pending_full_position_exit_event(
            order_id="mismatch-exit-order-003",
            candidate=candidate,
            instrument=instrument,
            book=accounting_event,
            index_price_usdc_per_eth=INDEX,
            index_timestamp_utc=_index_at(accounting_event),
            index_source_identity="d" * 64,
            server_time_ms=_server_ms(accounting_event),
            source_identity=SOURCE_IDENTITY,
            evaluated_at_utc=accounting_event.local_received_at_utc
            + timedelta(milliseconds=100),
            explicit_probe_invocation=True,
        )
    assert journal.events() == events_before_accounting
    assert journal.state() == state_before_accounting
    assert journal.state().open_paper_orders[0].status is PaperOrderStatus.PENDING
    assert journal.state().position_quantity == quantity
    assert journal.state().position_risk_reservation_usdc == state_before_accounting.position_risk_reservation_usdc

