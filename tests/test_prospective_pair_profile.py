from __future__ import annotations

import asyncio
import hashlib
import json
from dataclasses import fields, replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal as D
from pathlib import Path
from threading import Event

import pytest

from ov1.execution.prospective_pair_profile import (
    MAX_BOOK_AGE,
    PHYSICAL_FRESHNESS_DELTA_SECONDS,
    PHYSICAL_FRESHNESS_EFFECTIVE_BOUNDARY,
    PHYSICAL_FRESHNESS_POLICY_ATTACHMENT_SHA256,
    PHYSICAL_FRESHNESS_POLICY_MISSION,
    PHYSICAL_FRESHNESS_POLICY_VERSION,
    PHYSICAL_FRESHNESS_SCOPE,
    PHYSICAL_S0_FRESHNESS_POLICY,
    CausalTimingIntervals,
    OutcomeEvidenceState,
    PhysicalFreshnessPolicy,
    ProspectivePairError,
    ProspectivePairState,
    UtcTimeInterval,
    assess_causal_timing_intervals,
    assess_offline_pair_readiness,
    assess_physical_freshness,
    assess_record_bound_s0_freshness_intervals,
    assess_s0_freshness_intervals,
    build_prospective_pair_capture_profile,
    classify_delivery_outcome,
    create_prospective_pair_writer,
    next_day_daily_expiry_utc,
    open_prospective_pair_replay,
    select_three_strike_candidate,
    verify_candidate_replay_lineage,
    verify_replay_lineage_and_durability,
)
from ov1.execution.s2_capture_profile import (
    FutureInstrumentMetadata,
    OptionInstrumentMetadata,
    ProfileBook,
    ProfileIndexObservation,
)
from ov1.market.data import (
    DERIVATIVE_PRODUCT_SCOPE,
    MANIFEST_SCHEMA_VERSION_V2,
    NORMALIZER_VERSION_V2,
    BookLevel,
    NormalizedFutureBook,
    NormalizedIndexPrice,
    NormalizedInstrument,
    NormalizedOptionBook,
)
from ov1.market.deribit import public_capture
from ov1.market.deribit.delivery_prices import load_official_delivery_price_outcome
from ov1.market.normalize import VerifiedReplaySession, normalize_session
from ov1.market.storage import CaptureSessionWriter

CUTOFF = datetime(2026, 10, 7, 9, 0, tzinfo=UTC)
EXPIRY = datetime(2026, 10, 8, 8, 0, tzinfo=UTC)
HASH = "a" * 64
DISCOVERY_SESSION = "discovery-session"
MARKET_SESSION = "market-session"
FUTURE_ID = "BTC_USDC-08OCT26"


def _option(
    strike: int,
    side: str,
    *,
    expiry: datetime = EXPIRY,
    quote: str = "USDC",
    settlement: str = "USDC",
    active: bool = True,
    sequence: int | None = None,
) -> OptionInstrumentMetadata:
    suffix = "C" if side == "call" else "P"
    seq = sequence or strike + (1 if side == "call" else 2)
    return OptionInstrumentMetadata(
        instrument_id=f"BTC_USDC-08OCT26-{strike}-{suffix}",
        expiration_utc=expiry,
        strike_usdc_per_btc=D(strike),
        option_type=side,  # type: ignore[arg-type]
        is_active=active,
        base_currency="BTC",
        quote_currency=quote,
        settlement_currency=settlement,
        min_trade_amount_btc=D("0.01"),
        contract_size_btc_per_contract=D("1"),
        available_at_utc=CUTOFF - timedelta(minutes=2),
        source_session_id=DISCOVERY_SESSION,
        source_record_id=f"instrument-record-{seq}",
        source_sequence=seq,
        source_record_sha256=HASH,
    )


def _future(
    *,
    expiry: datetime = EXPIRY,
    instrument_id: str = FUTURE_ID,
    active: bool = True,
) -> FutureInstrumentMetadata:
    return FutureInstrumentMetadata(
        instrument_id=instrument_id,
        expiration_utc=expiry,
        is_active=active,
        base_currency="BTC",
        quote_currency="USDC",
        settlement_currency="USDC",
        available_at_utc=CUTOFF - timedelta(minutes=2),
        source_session_id=DISCOVERY_SESSION,
        source_record_id="future-instrument-record",
        source_sequence=100,
        source_record_sha256=HASH,
    )


def _index(
    *,
    index_name: str = "btc_usdc",
    available: datetime = CUTOFF - timedelta(seconds=2),
    exchange: datetime = CUTOFF - timedelta(seconds=3),
    session: str = DISCOVERY_SESSION,
    sequence: int = 101,
    price: str = "100000",
) -> ProfileIndexObservation:
    return ProfileIndexObservation(
        index_name=index_name,
        price_usdc_per_btc=D(price),
        exchange_time_utc=exchange,
        available_at_utc=available,
        source_session_id=session,
        source_record_id=f"index-record-{sequence}",
        source_sequence=sequence,
        source_record_sha256=HASH,
        source_integrity_valid=True,
        sequence_gap_free=True,
    )


def _options(
    strikes: tuple[int, ...] = (90_000, 100_000, 110_000),
) -> tuple[OptionInstrumentMetadata, ...]:
    return tuple(_option(strike, side) for strike in strikes for side in ("call", "put"))


def _profile(
    *,
    options: tuple[OptionInstrumentMetadata, ...] | None = None,
    future: tuple[FutureInstrumentMetadata, ...] | None = None,
    index: ProfileIndexObservation | None = None,
):
    return build_prospective_pair_capture_profile(
        decision_cutoff_utc=CUTOFF,
        prearm_index_observation=index or _index(),
        option_metadata=options or _options(),
        future_metadata=future or (_future(),),
    )


def _book(
    instrument_id: str,
    *,
    expiry: datetime = EXPIRY,
    bid: str = "9",
    ask: str = "10",
    amount: str = "1",
    exchange: datetime = CUTOFF - timedelta(milliseconds=50),
    available: datetime = CUTOFF - timedelta(milliseconds=25),
    session: str = MARKET_SESSION,
    sequence: int = 200,
    integrity: bool = True,
    gap_free: bool = True,
    snapshot: bool = True,
) -> ProfileBook:
    return ProfileBook(
        instrument_id=instrument_id,
        expiration_utc=expiry,
        bids=(BookLevel(price=D(bid), amount=D(amount)),),
        asks=(BookLevel(price=D(ask), amount=D(amount)),),
        exchange_time_utc=exchange,
        available_at_utc=available,
        source_session_id=session,
        source_record_id=f"book-record-{sequence}",
        source_sequence=sequence,
        source_record_sha256=HASH,
        source_integrity_valid=integrity,
        sequence_gap_free=gap_free,
        initial_snapshot_seen=snapshot,
    )


def _selected(profile=None, *, books=None, future_book=None, index_observations=None):
    profile = profile or _profile()
    option_books = books or {
        item.instrument_id: _book(item.instrument_id, sequence=200 + index)
        for index, item in enumerate(profile.option_metadata)
    }
    return select_three_strike_candidate(
        profile,
        future_book=future_book or _book(FUTURE_ID, bid="99999", ask="100001", sequence=190),
        option_books_by_id=option_books,
        index_observations=index_observations
        or (
            _index(
                session=MARKET_SESSION,
                available=CUTOFF - timedelta(milliseconds=20),
                exchange=CUTOFF - timedelta(milliseconds=30),
                sequence=180,
            ),
        ),
    )


def test_profile_is_exact_next_day_expiry_bounded_and_has_no_authority() -> None:
    profile = _profile()

    assert next_day_daily_expiry_utc(CUTOFF) == EXPIRY
    assert (profile.target_expiry_utc - profile.decision_cutoff_utc).total_seconds() == 82_800
    assert len(profile.candidate_strikes_usdc_per_btc) == 3
    assert len(profile.option_ids) == 6
    assert FUTURE_ID in profile.instrument_ids
    assert profile.channels == tuple(sorted(profile.channels))
    assert all(
        channel.startswith(("book.", "ticker."))
        or channel
        in {
            "deribit_price_index.btc_usdc",
            "instrument.state.option.USDC",
            "instrument.state.future.USDC",
        }
        for channel in profile.channels
    )
    assert profile.launch_authorized is False
    assert profile.trial_registration_enabled is False
    assert profile.oos_access_enabled is False
    assert profile.order_authority_enabled is False
    assert profile.live_enabled is False


def test_profile_freezes_only_the_nearest_three_matched_strikes() -> None:
    profile = _profile(options=_options((80_000, 90_000, 100_000, 110_000, 120_000)))

    assert profile.candidate_strikes_usdc_per_btc == (D("90000"), D("100000"), D("110000"))
    assert len(profile.option_ids) == 6
    assert {item.strike_usdc_per_btc for item in profile.option_metadata} == {
        D("90000"),
        D("100000"),
        D("110000"),
    }


def test_profile_hash_and_capture_writer_bind_profile_without_launching(tmp_path: Path) -> None:
    profile = _profile()
    writer = create_prospective_pair_writer(
        tmp_path,
        session_id="prospective-pair-test-0001",
        capture_software_commit="test-commit",
        profile=profile,
        utc_clock=lambda: CUTOFF - timedelta(minutes=1),
        monotonic_clock=lambda: 1.0,
    )

    assert writer.records_post_fsync_observations is True
    assert writer.capture_config_hash == profile.profile_sha256
    assert tuple(writer.source_channels) == profile.channels
    assert writer.source_methods == ("public/subscribe", "public/test")
    assert writer.max_records == 50_000
    assert writer.max_session_bytes == 256 * 1024 * 1024
    assert writer.max_chunk_bytes == 16 * 1024 * 1024
    writer.stop()
    writer.seal()


def test_prospective_receiver_validates_exact_profile_before_network(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    profile = _profile()
    writer = create_prospective_pair_writer(
        tmp_path,
        session_id="prospective-receiver-test",
        capture_software_commit="test-commit",
        profile=profile,
    )

    connection_attempted = False

    def block_network(*_args: object, **_kwargs: object) -> object:
        nonlocal connection_attempted
        connection_attempted = True
        raise ConnectionRefusedError("mocked network boundary")

    def monotonic_clock() -> float:
        return 101.0 if connection_attempted else 100.0

    monkeypatch.setattr(public_capture.websockets, "connect", block_network)
    try:
        result = asyncio.run(
            public_capture.receive_public_prospective_pair_stream(
                writer,
                profile,
                deadline=101.0,
                clock_monotonic=monotonic_clock,
            )
        )
        assert connection_attempted is True
        assert result[2] is not None and result[2].startswith("ConnectionRefusedError:")
    finally:
        writer.stop()
        writer.seal()


def test_prospective_receiver_stops_after_one_transport_attempt(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    profile = _profile()
    writer = create_prospective_pair_writer(
        tmp_path,
        session_id="prospective-no-reconnect-test",
        capture_software_commit="test-commit",
        profile=profile,
    )
    connect_attempts = 0

    def fail_connect(*_args: object, **_kwargs: object) -> object:
        nonlocal connect_attempts
        connect_attempts += 1
        raise ConnectionRefusedError("single-attempt test")

    monkeypatch.setattr(public_capture.websockets, "connect", fail_connect)
    try:
        result = asyncio.run(
            public_capture.receive_public_prospective_pair_stream(
                writer,
                profile,
                deadline=110.0,
                clock_monotonic=lambda: 100.0,
            )
        )
        assert result[2] is not None and result[2].startswith("ConnectionRefusedError:")
        assert connect_attempts == 1
    finally:
        writer.stop()
        writer.seal()


def test_profile_hash_binds_all_selection_affecting_metadata(tmp_path: Path) -> None:
    profile = _profile()
    changed_option = replace(
        profile.option_metadata[0],
        min_trade_amount_btc=D("0.02"),
    )
    tampered = replace(
        profile,
        option_metadata=(changed_option, *profile.option_metadata[1:]),
    )

    with pytest.raises(ProspectivePairError) as raised:
        create_prospective_pair_writer(
            tmp_path,
            session_id="prospective-pair-hash-tamper-0001",
            capture_software_commit="test-commit",
            profile=tampered,
        )

    assert raised.value.state is ProspectivePairState.INVALID_DISCOVERY


def test_positive_candidate_claims_only_three_strike_structure() -> None:
    candidate = _selected()

    assert candidate.selected_strikes_usdc_per_btc == (D("90000"), D("100000"), D("110000"))
    assert len(candidate.selected_options) == 6
    assert candidate.qualification_level == "THREE_STRIKE_STRUCTURE_ONLY"
    assert candidate.q_distribution_adequacy == "NOT_ASSESSED"
    assert candidate.executable_fill_claim is False


def test_offline_replay_integrates_synthetic_pair_without_scientific_admission(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    metadata_time = CUTOFF - timedelta(minutes=2)
    expiry_ms = int(EXPIRY.timestamp() * 1000)
    option_items = [
        {
            "instrument_name": item.instrument_id,
            "kind": "option",
            "base_currency": "BTC",
            "quote_currency": "USDC",
            "settlement_currency": "USDC",
            "option_type": item.option_type,
            "strike": str(item.strike_usdc_per_btc),
            "expiration_timestamp": expiry_ms,
            "contract_size": "1",
            "min_trade_amount": "0.01",
            "state": "open",
        }
        for item in _options()
    ]
    instrument_items = [
        *option_items,
        {
            "instrument_name": FUTURE_ID,
            "kind": "future",
            "base_currency": "BTC",
            "quote_currency": "USDC",
            "settlement_currency": "USDC",
            "expiration_timestamp": expiry_ms,
            "contract_size": "1",
            "state": "open",
        },
    ]
    discovery_writer = CaptureSessionWriter(
        tmp_path / "discovery",
        session_id="synthetic-discovery-session",
        capture_config_hash="d" * 64,
        capture_software_commit="synthetic-fixture",
        source_methods=("public/get_instruments", "public/get_index_price"),
        source_channels=(),
        product_scope=DERIVATIVE_PRODUCT_SCOPE,
        manifest_schema_version=MANIFEST_SCHEMA_VERSION_V2,
        normalizer_version=NORMALIZER_VERSION_V2,
        record_post_fsync_observations=True,
        utc_clock=lambda: metadata_time,
        monotonic_clock=lambda: 1.0,
    )
    discovery_writer.set_instrument_ids(tuple(item["instrument_name"] for item in instrument_items))
    discovery_writer.append_market_message(
        raw_payload_text=json.dumps({"jsonrpc": "2.0", "id": 1, "result": instrument_items}),
        channel_or_method="public/get_instruments",
        transport="https",
        received_time=metadata_time,
        continuity_id="continuity-000",
        connection_id="https-public",
    )
    discovery_writer.append_market_message(
        raw_payload_text=json.dumps(
            {
                "jsonrpc": "2.0",
                "id": 2,
                "result": {
                    "index_name": "btc_usdc",
                    "index_price": "100000",
                    "timestamp": int(metadata_time.timestamp() * 1000),
                },
            }
        ),
        channel_or_method="public/get_index_price",
        transport="https",
        received_time=metadata_time,
        continuity_id="continuity-000",
        connection_id="https-public",
    )
    discovery_writer.stop()
    discovery_writer.seal()
    normalize_session(discovery_writer.directory)
    metadata_replay, metadata_view = _full_view(discovery_writer.directory)
    metadata_records = metadata_view.records
    instrument_records = tuple(
        record for record in metadata_records if isinstance(record.payload, NormalizedInstrument)
    )
    index_record = next(
        record for record in metadata_records if isinstance(record.payload, NormalizedIndexPrice)
    )
    option_metadata = tuple(
        OptionInstrumentMetadata(
            instrument_id=record.payload.instrument_id,
            expiration_utc=record.payload.expiration_time_utc,
            strike_usdc_per_btc=record.payload.strike,
            option_type=record.payload.option_type,
            is_active=record.payload.state == "open",
            base_currency=record.payload.base_currency,
            quote_currency=record.payload.quote_currency,
            settlement_currency=record.payload.settlement_currency,
            min_trade_amount_btc=record.payload.min_trade_amount,
            contract_size_btc_per_contract=record.payload.contract_size,
            available_at_utc=record.available_to_strategy_time,
            source_session_id=record.capture_session_id,
            source_record_id=record.record_id,
            source_sequence=record.raw_record_sequence,
            source_record_sha256=record.raw_record_sha256,
        )
        for record in instrument_records
        if record.payload.product_kind == "option"
    )
    future_record = next(
        record for record in instrument_records if record.payload.product_kind == "future"
    )
    future_metadata = FutureInstrumentMetadata(
        instrument_id=future_record.payload.instrument_id,
        expiration_utc=future_record.payload.expiration_time_utc,
        is_active=future_record.payload.state == "open",
        base_currency=future_record.payload.base_currency,
        quote_currency=future_record.payload.quote_currency,
        settlement_currency=future_record.payload.settlement_currency,
        available_at_utc=future_record.available_to_strategy_time,
        source_session_id=future_record.capture_session_id,
        source_record_id=future_record.record_id,
        source_sequence=future_record.raw_record_sequence,
        source_record_sha256=future_record.raw_record_sha256,
    )
    assert isinstance(index_record.payload, NormalizedIndexPrice)
    assert index_record.event_time is not None
    prearm_index = ProfileIndexObservation(
        index_name=index_record.payload.index_name,
        price_usdc_per_btc=index_record.payload.price,
        exchange_time_utc=index_record.event_time,
        available_at_utc=index_record.available_to_strategy_time,
        source_session_id=index_record.capture_session_id,
        source_record_id=index_record.record_id,
        source_sequence=index_record.raw_record_sequence,
        source_record_sha256=index_record.raw_record_sha256,
        source_integrity_valid=True,
        sequence_gap_free=True,
    )
    profile = build_prospective_pair_capture_profile(
        decision_cutoff_utc=CUTOFF,
        prearm_index_observation=prearm_index,
        option_metadata=option_metadata,
        future_metadata=(future_metadata,),
    )

    market_time = CUTOFF - timedelta(milliseconds=40)
    utc_tick = 0
    monotonic_tick = 100.0

    def market_utc_clock() -> datetime:
        nonlocal utc_tick
        utc_tick += 1
        return market_time + timedelta(microseconds=utc_tick)

    def market_monotonic_clock() -> float:
        nonlocal monotonic_tick
        monotonic_tick += 0.000001
        return monotonic_tick

    market_writer = create_prospective_pair_writer(
        tmp_path / "market",
        session_id="synthetic-market-session",
        capture_software_commit="synthetic-fixture",
        profile=profile,
        utc_clock=market_utc_clock,
        monotonic_clock=market_monotonic_clock,
    )
    stop_event = Event()
    event_timestamp = int((CUTOFF - timedelta(milliseconds=80)).timestamp() * 1000)

    class FakeWebSocket:
        def __init__(self) -> None:
            self.frames: list[str] = []

        async def send(self, request_text: str) -> None:
            request = json.loads(request_text)
            channels = request["params"]["channels"]
            self.frames = [
                json.dumps(
                    {
                        "jsonrpc": "2.0",
                        "id": request["id"],
                        "result": channels,
                    }
                )
            ]
            for channel in channels:
                if channel == "deribit_price_index.btc_usdc":
                    data = {
                        "index_name": "btc_usdc",
                        "index_price": "100000",
                        "timestamp": event_timestamp,
                    }
                elif channel.startswith("book."):
                    instrument_id = channel.split(".")[1]
                    is_future = instrument_id == FUTURE_ID
                    data = {
                        "instrument_name": instrument_id,
                        "change_id": 1,
                        "timestamp": event_timestamp,
                        "bids": [["99999" if is_future else "10", "1"]],
                        "asks": [["100001" if is_future else "11", "1"]],
                    }
                else:
                    continue
                self.frames.append(
                    json.dumps(
                        {
                            "jsonrpc": "2.0",
                            "method": "subscription",
                            "params": {"channel": channel, "data": data},
                        }
                    )
                )

        async def recv(self) -> str:
            frame = self.frames.pop(0)
            if not self.frames:
                stop_event.set()
            return frame

    class FakeConnection:
        def __init__(self) -> None:
            self.websocket = FakeWebSocket()

        async def __aenter__(self) -> FakeWebSocket:
            return self.websocket

        async def __aexit__(self, *_args: object) -> None:
            return None

    monkeypatch.setattr(public_capture.websockets, "connect", lambda *_a, **_k: FakeConnection())
    stream_result = asyncio.run(
        public_capture.receive_public_prospective_pair_stream(
            market_writer,
            profile,
            deadline=130.0,
            stop_event=stop_event,
            clock_utc=market_utc_clock,
            clock_monotonic=market_monotonic_clock,
        )
    )
    assert stream_result[:2] == (True, True)
    market_writer.stop()
    market_writer.seal()

    market_replay = open_prospective_pair_replay(market_writer.directory)
    while market_replay.step() is not None:
        pass
    market_view = market_replay.authoritative_view()
    option_books: dict[str, ProfileBook] = {}
    future_book: ProfileBook | None = None
    market_index: ProfileIndexObservation | None = None
    for record in market_view.records:
        if isinstance(record.payload, (NormalizedOptionBook, NormalizedFutureBook)):
            assert record.event_time is not None
            book = ProfileBook(
                instrument_id=record.payload.instrument_id,
                expiration_utc=EXPIRY,
                bids=record.payload.bids,
                asks=record.payload.asks,
                exchange_time_utc=record.event_time,
                available_at_utc=record.available_to_strategy_time,
                source_session_id=record.capture_session_id,
                source_record_id=record.record_id,
                source_sequence=record.raw_record_sequence,
                source_record_sha256=record.raw_record_sha256,
                source_integrity_valid=True,
                sequence_gap_free=True,
                initial_snapshot_seen=True,
            )
            if isinstance(record.payload, NormalizedFutureBook):
                future_book = book
            else:
                option_books[book.instrument_id] = book
        elif isinstance(record.payload, NormalizedIndexPrice):
            assert record.event_time is not None
            market_index = ProfileIndexObservation(
                index_name=record.payload.index_name,
                price_usdc_per_btc=record.payload.price,
                exchange_time_utc=record.event_time,
                available_at_utc=record.available_to_strategy_time,
                source_session_id=record.capture_session_id,
                source_record_id=record.record_id,
                source_sequence=record.raw_record_sequence,
                source_record_sha256=record.raw_record_sha256,
                source_integrity_valid=True,
                sequence_gap_free=True,
            )

    assert future_book is not None
    assert market_index is not None
    timing_intervals = _causal_timing_intervals(
        source_record_id=market_index.source_record_id,
        source_record_sha256=market_index.source_record_sha256,
        session_manifest_sha256=market_replay.session_manifest_sha256,
    )
    no_timing_readiness = assess_offline_pair_readiness(
        market_replay,
        market_view,
        profile=profile,
        future_book=future_book,
        option_books_by_id=option_books,
        index_observations=(market_index,),
        outcome_source_kind="UNKNOWN",
        outcome=None,
        metadata_replay=metadata_replay,
        metadata_view=metadata_view,
    )
    readiness = assess_offline_pair_readiness(
        market_replay,
        market_view,
        profile=profile,
        future_book=future_book,
        option_books_by_id=option_books,
        index_observations=(market_index,),
        freshness_policy=PHYSICAL_S0_FRESHNESS_POLICY,
        outcome_source_kind="UNKNOWN",
        outcome=None,
        timing_intervals=timing_intervals,
        metadata_replay=metadata_replay,
        metadata_view=metadata_view,
    )
    assert readiness.integration_classification == "FIRST_PAIR_OFFLINE_INTEGRATION_PARTIAL"
    assert no_timing_readiness.candidate == readiness.candidate
    assert no_timing_readiness.timing_interval_arithmetic_state == "NOT_EVALUATED"
    assert no_timing_readiness.freshness_interval_arithmetic_state == "NOT_EVALUATED"
    assert readiness.candidate.qualification_level == "THREE_STRIKE_STRUCTURE_ONLY"
    assert readiness.replay_durability_observation_count >= 8
    assert readiness.physical_reference_state == "BLOCKED_SOURCE_EVENT_INTERVAL_UNAVAILABLE"
    assert readiness.freshness_policy_version == PHYSICAL_FRESHNESS_POLICY_VERSION
    assert readiness.freshness_policy_sha256 == PHYSICAL_S0_FRESHNESS_POLICY.policy_sha256
    assert readiness.outcome.state is OutcomeEvidenceState.OUTCOME_DIAGNOSTIC
    assert readiness.outcome_qualification_state == "OUTCOME_DIAGNOSTIC"
    assert readiness.structure_state == "STRUCTURE_PRESENT"
    assert readiness.causality_qualification_state == "UNKNOWN_UNVERIFIED_PROVENANCE"
    assert readiness.timing_interval_arithmetic_state == "INTERVAL_CONSTRAINTS_SATISFIED"
    assert readiness.freshness_interval_arithmetic_state == "BLOCKED_S0_STALE"
    assert readiness.pair_admission_state == "NOT_QUALIFIED"
    assert readiness.offline_implementation_readiness == "OFFLINE_IMPLEMENTATION_READY"
    assert readiness.diagnostic_capture_ready is False
    assert readiness.scientific_capture_ready is False
    assert readiness.executable_ev_validated is False
    assert timedelta(milliseconds=100) == MAX_BOOK_AGE
    assert readiness.source_admission == "NOT_ADMITTED"
    assert readiness.pstar_adequacy == "NOT_ASSESSED"
    assert readiness.scientific_pair_admitted is False

    def assess_with_event_interval(lower: float, upper: float):
        event_intervals = replace(
            timing_intervals,
            event=_test_utc_interval(lower, upper),
            first_receipt=_test_utc_interval(upper + 0.1, upper + 0.2),
            strategy_availability=_test_utc_interval(upper + 0.3, upper + 0.4),
            durable_completion=_test_utc_interval(upper + 0.25, upper + 0.35),
        )
        return assess_offline_pair_readiness(
            market_replay,
            market_view,
            profile=profile,
            future_book=future_book,
            option_books_by_id=option_books,
            index_observations=(market_index,),
            outcome_source_kind="UNKNOWN",
            outcome=None,
            timing_intervals=event_intervals,
            metadata_replay=metadata_replay,
            metadata_view=metadata_view,
        )

    exact_boundary_readiness = assess_with_event_interval(-5.0, -5.0)
    younger_readiness = assess_with_event_interval(-4.9, -4.9)
    stale_readiness = assess_with_event_interval(-5.1, -5.1)
    assert (
        exact_boundary_readiness.freshness_interval_arithmetic_state
        == "INTERVAL_MATH_SATISFIED_NOT_QUALIFICATION"
    )
    assert (
        younger_readiness.freshness_interval_arithmetic_state
        == "INTERVAL_MATH_SATISFIED_NOT_QUALIFICATION"
    )
    assert stale_readiness.freshness_interval_arithmetic_state == "BLOCKED_S0_STALE"
    for item in (exact_boundary_readiness, younger_readiness, stale_readiness):
        assert item.freshness_qualification_state == "BLOCKED_SOURCE_EVENT_INTERVAL_UNAVAILABLE"
        assert item.causality_qualification_state == "UNKNOWN_UNVERIFIED_PROVENANCE"
        assert item.source_admission == "NOT_ADMITTED"
        assert item.scientific_pair_admitted is False
        assert item.diagnostic_capture_ready is False
        assert item.scientific_capture_ready is False


def test_missing_call_or_put_fails_before_profile_creation() -> None:
    with pytest.raises(ProspectivePairError) as raised:
        _profile(options=_options()[:-1])

    assert raised.value.state is ProspectivePairState.INSUFFICIENT_PAIRED_STRIKES


def test_wrong_expiry_and_wrong_dated_future_fail_closed() -> None:
    wrong_options = tuple(
        _option(strike, side, expiry=datetime(2026, 10, 9, 8, tzinfo=UTC))
        for strike in (90_000, 100_000, 110_000)
        for side in ("call", "put")
    )
    with pytest.raises(ProspectivePairError) as wrong_expiry:
        _profile(options=wrong_options)
    assert wrong_expiry.value.state is ProspectivePairState.INSUFFICIENT_PAIRED_STRIKES

    with pytest.raises(ProspectivePairError) as wrong_future:
        _profile(future=(_future(expiry=datetime(2026, 10, 9, 8, tzinfo=UTC)),))
    assert wrong_future.value.state is ProspectivePairState.INVALID_DISCOVERY


def test_wrong_option_settlement_currency_fails_closed() -> None:
    options = (_option(90_000, "call", settlement="USD"), *_options()[1:])
    with pytest.raises(ProspectivePairError) as raised:
        _profile(options=options)

    assert raised.value.state is ProspectivePairState.INVALID_PRODUCT


def test_wrong_prearm_index_and_contradictory_event_availability_fail_closed() -> None:
    with pytest.raises(ProspectivePairError) as wrong_index:
        _profile(index=_index(index_name="btc_usd"))
    assert wrong_index.value.state is ProspectivePairState.INVALID_DISCOVERY

    contradictory = _index(
        exchange=CUTOFF - timedelta(seconds=1),
        available=CUTOFF - timedelta(seconds=2),
    )
    with pytest.raises(ProspectivePairError) as bad_order:
        _profile(index=contradictory)
    assert bad_order.value.state is ProspectivePairState.INVALID_DISCOVERY


@pytest.mark.parametrize(
    ("mutation", "expected_state"),
    [
        ("missing", ProspectivePairState.INSUFFICIENT_CUTOFF_EVIDENCE),
        ("stale", ProspectivePairState.INSUFFICIENT_CUTOFF_EVIDENCE),
        ("crossed", ProspectivePairState.INSUFFICIENT_CUTOFF_EVIDENCE),
        ("depth", ProspectivePairState.INSUFFICIENT_CUTOFF_EVIDENCE),
        ("wrong_future", ProspectivePairState.INSUFFICIENT_CUTOFF_EVIDENCE),
        ("different_session", ProspectivePairState.INSUFFICIENT_CUTOFF_EVIDENCE),
    ],
)
def test_cutoff_leg_failures_do_not_join_invalid_observations(mutation, expected_state) -> None:
    profile = _profile()
    books = {
        item.instrument_id: _book(item.instrument_id, sequence=200 + index)
        for index, item in enumerate(profile.option_metadata)
    }
    future_book = _book(FUTURE_ID, bid="99999", ask="100001", sequence=190)
    if mutation == "missing":
        books.pop(profile.option_metadata[0].instrument_id)
    elif mutation == "stale":
        selected_id = profile.option_metadata[0].instrument_id
        books[selected_id] = _book(
            selected_id,
            exchange=CUTOFF - timedelta(milliseconds=150),
            sequence=205,
        )
    elif mutation == "crossed":
        selected_id = profile.option_metadata[0].instrument_id
        books[selected_id] = _book(selected_id, bid="11", ask="10", sequence=205)
    elif mutation == "depth":
        selected_id = profile.option_metadata[0].instrument_id
        books[selected_id] = _book(selected_id, amount="0.001", sequence=205)
    elif mutation == "wrong_future":
        future_book = _book("BTC_USDC-09OCT26", bid="99999", ask="100001", sequence=190)
    else:
        selected_id = profile.option_metadata[0].instrument_id
        books[selected_id] = _book(selected_id, session="other-market-session", sequence=205)

    with pytest.raises(ProspectivePairError) as raised:
        _selected(profile, books=books, future_book=future_book)

    assert raised.value.state is expected_state


def test_non_atomic_cross_leg_timestamps_fail_closed() -> None:
    profile = _profile()
    books = {
        item.instrument_id: _book(
            item.instrument_id,
            exchange=(
                CUTOFF - timedelta(milliseconds=150)
                if index == 0
                else CUTOFF - timedelta(milliseconds=10)
            ),
            available=CUTOFF - timedelta(milliseconds=5),
            sequence=200 + index,
        )
        for index, item in enumerate(profile.option_metadata)
    }
    future_book = _book(
        FUTURE_ID,
        bid="99999",
        ask="100001",
        exchange=CUTOFF - timedelta(milliseconds=10),
        available=CUTOFF - timedelta(milliseconds=5),
        sequence=190,
    )

    with pytest.raises(ProspectivePairError) as raised:
        _selected(profile, books=books, future_book=future_book)

    assert raised.value.state is ProspectivePairState.INSUFFICIENT_CUTOFF_EVIDENCE


def test_frozen_physical_freshness_policy_is_owner_bound_and_prospective() -> None:
    with pytest.raises(TypeError):
        PhysicalFreshnessPolicy()  # type: ignore[call-arg]
    with pytest.raises(ValueError, match="owner-policy identity"):
        PhysicalFreshnessPolicy(D("1"), None, "PRODUCTION_POLICY")
    with pytest.raises(ValueError, match="frozen prospective policy"):
        PhysicalFreshnessPolicy(
            D("5.1"), PHYSICAL_S0_FRESHNESS_POLICY.owner_approval_reference, "PRODUCTION_POLICY"
        )

    synthetic = PhysicalFreshnessPolicy(D("0.1"), None, "SYNTHETIC_TEST_ONLY")
    assert synthetic.test_scope == "SYNTHETIC_TEST_ONLY"
    assert PHYSICAL_S0_FRESHNESS_POLICY.delta_phys_seconds == D("5.0")
    assert PHYSICAL_S0_FRESHNESS_POLICY.scope == "PHYSICAL_S0_ONLY"
    assert PHYSICAL_S0_FRESHNESS_POLICY.effective_boundary == (
        "PROSPECTIVE_ONLY_NO_RETROACTIVE_RECLASSIFICATION"
    )
    assert PHYSICAL_S0_FRESHNESS_POLICY.qualification_evidence_present is False
    assert PHYSICAL_S0_FRESHNESS_POLICY.policy_version == PHYSICAL_FRESHNESS_POLICY_VERSION
    assert len(PHYSICAL_S0_FRESHNESS_POLICY.policy_sha256) == 64
    assert PHYSICAL_FRESHNESS_POLICY_MISSION == (
        "OV1_OWNER_POLICY_FREEZE_AND_FIRST_PAIR_GATE_INTEGRATION_001"
    )
    assert len(PHYSICAL_FRESHNESS_POLICY_ATTACHMENT_SHA256) == 64
    assert D("5.0") == PHYSICAL_FRESHNESS_DELTA_SECONDS
    assert PHYSICAL_FRESHNESS_SCOPE == "PHYSICAL_S0_ONLY"
    assert PHYSICAL_FRESHNESS_EFFECTIVE_BOUNDARY.startswith("PROSPECTIVE_ONLY")
    policy_path = (
        Path(__file__).resolve().parents[1]
        / "evidence"
        / "OV1-001"
        / "OV1_OWNER_POLICY_FREEZE_AND_FIRST_PAIR_GATE_INTEGRATION_001"
        / "physical_s0_freshness_policy.json"
    )
    policy_record = json.loads(policy_path.read_text(encoding="utf-8"))
    policy_definition = {
        key: value for key, value in policy_record.items() if key != "policy_sha256"
    }
    policy_definition_bytes = json.dumps(
        policy_definition, sort_keys=True, separators=(",", ":"), ensure_ascii=True
    ).encode("utf-8")
    assert hashlib.sha256(policy_definition_bytes).hexdigest() == (
        PHYSICAL_S0_FRESHNESS_POLICY.policy_sha256
    )
    assert policy_record["policy_sha256"] == PHYSICAL_S0_FRESHNESS_POLICY.policy_sha256


def _test_utc_interval(lower_seconds_from_cutoff: float, upper_seconds_from_cutoff: float):
    return UtcTimeInterval(
        lower_utc=CUTOFF + timedelta(seconds=lower_seconds_from_cutoff),
        upper_utc=CUTOFF + timedelta(seconds=upper_seconds_from_cutoff),
        clock_basis_identity="independent-utc-synthetic-fixture",
    )


def test_physical_freshness_uses_inclusive_conservative_interval_boundary() -> None:
    cutoff = _test_utc_interval(0, 0)
    exact_boundary = _test_utc_interval(-5, -5)
    younger = _test_utc_interval(-4.9, -4.9)
    older = _test_utc_interval(-5.1, -5.1)

    assert (
        assess_s0_freshness_intervals(exact_boundary, cutoff, policy=PHYSICAL_S0_FRESHNESS_POLICY)
        == "INTERVAL_MATH_SATISFIED_NOT_QUALIFICATION"
    )
    assert (
        assess_s0_freshness_intervals(younger, cutoff, policy=PHYSICAL_S0_FRESHNESS_POLICY)
        == "INTERVAL_MATH_SATISFIED_NOT_QUALIFICATION"
    )
    assert (
        assess_s0_freshness_intervals(older, cutoff, policy=PHYSICAL_S0_FRESHNESS_POLICY)
        == "BLOCKED_S0_STALE"
    )


def test_physical_freshness_rejects_future_missing_and_wide_intervals() -> None:
    cutoff = _test_utc_interval(0, 0)
    future_event = _test_utc_interval(0.1, 0.2)
    wide_event = _test_utc_interval(-5.2, -4.0)

    assert (
        assess_s0_freshness_intervals(future_event, cutoff, policy=PHYSICAL_S0_FRESHNESS_POLICY)
        == "BLOCKED_EVENT_AFTER_CUTOFF"
    )
    assert (
        assess_s0_freshness_intervals(None, cutoff, policy=PHYSICAL_S0_FRESHNESS_POLICY)
        == "BLOCKED_EVENT_TIME_INTERVAL_UNAVAILABLE"
    )
    assert (
        assess_s0_freshness_intervals(wide_event, cutoff, policy=PHYSICAL_S0_FRESHNESS_POLICY)
        == "BLOCKED_S0_STALE"
    )
    assert (
        assess_s0_freshness_intervals(
            _test_utc_interval(-1, -1), None, policy=PHYSICAL_S0_FRESHNESS_POLICY
        )
        == "BLOCKED_CUTOFF_INTERVAL_UNAVAILABLE"
    )
    assert (
        assess_s0_freshness_intervals(_test_utc_interval(-1, -1), cutoff, policy=None)
        == "BLOCKED_DELTA_PHYS_NOT_APPROVED"
    )
    mismatched_basis = replace(cutoff, clock_basis_identity="another-synthetic-clock-basis")
    assert (
        assess_s0_freshness_intervals(
            _test_utc_interval(-1, -1), mismatched_basis, policy=PHYSICAL_S0_FRESHNESS_POLICY
        )
        == "BLOCKED_CLOCK_BASIS_MISMATCH"
    )


def _causal_timing_intervals(**updates) -> CausalTimingIntervals:
    evidence = CausalTimingIntervals(
        event=_test_utc_interval(-10, -9.5),
        first_receipt=_test_utc_interval(-9, -8.8),
        strategy_availability=_test_utc_interval(-8, -7.8),
        durable_completion=_test_utc_interval(-8.5, -8.2),
        decision_cutoff=_test_utc_interval(0, 0),
        source_record_id=HASH,
        source_record_sha256="b" * 64,
        session_manifest_sha256="c" * 64,
        heartbeat_complete=True,
    )
    return replace(evidence, **updates)


def _assess_causal_timing(evidence: CausalTimingIntervals):
    return assess_causal_timing_intervals(
        evidence,
        expected_source_record_id=HASH,
        expected_source_record_sha256="b" * 64,
        expected_session_manifest_sha256="c" * 64,
    )


def test_causal_timing_interval_arithmetic_never_attests_provenance() -> None:
    assessment = _assess_causal_timing(_causal_timing_intervals())

    assert assessment.interval_arithmetic_state == "INTERVAL_CONSTRAINTS_SATISFIED"
    assert assessment.qualification_state == "UNKNOWN_UNVERIFIED_PROVENANCE"


def test_record_bound_freshness_intervals_reject_unbound_s0_and_cutoff() -> None:
    evidence = _causal_timing_intervals()
    expected = {
        "source_record_id": HASH,
        "source_record_sha256": "b" * 64,
        "session_manifest_sha256": "c" * 64,
        "profile_decision_cutoff_utc": CUTOFF,
        "policy": PHYSICAL_S0_FRESHNESS_POLICY,
    }

    assert (
        assess_record_bound_s0_freshness_intervals(
            replace(evidence, source_record_id="another-record"), **expected
        )
        == "BLOCKED_SOURCE_RECORD_BINDING"
    )
    assert (
        assess_record_bound_s0_freshness_intervals(
            replace(evidence, decision_cutoff=_test_utc_interval(1, 1)), **expected
        )
        == "BLOCKED_PROFILE_CUTOFF_MISMATCH"
    )


@pytest.mark.parametrize(
    ("field", "expected_blocker"),
    [
        ("event", "E UTC interval is unavailable"),
        ("first_receipt", "R UTC interval is unavailable"),
        ("decision_cutoff", "C UTC interval is unavailable"),
        ("strategy_availability", "A UTC interval is unavailable"),
        ("durable_completion", "D UTC interval is unavailable"),
    ],
)
def test_causal_timing_missing_utc_bounds_remain_blocked(field, expected_blocker) -> None:
    assessment = _assess_causal_timing(_causal_timing_intervals(**{field: None}))

    assert assessment.interval_arithmetic_state == "BLOCKED"
    assert expected_blocker in assessment.blockers
    assert assessment.qualification_state == "UNKNOWN_UNVERIFIED_PROVENANCE"


@pytest.mark.parametrize(
    ("updates", "expected_blocker"),
    [
        (
            {"source_record_id": "another-record"},
            "selected source record identity is missing or mismatched",
        ),
        (
            {"source_record_sha256": "not-a-sha256"},
            "selected raw record hash is missing or mismatched",
        ),
        (
            {"session_manifest_sha256": "d" * 64},
            "capture session manifest identity is missing or mismatched",
        ),
        (
            {"session_manifest_sha256": None},
            "capture session manifest identity is missing or mismatched",
        ),
    ],
)
def test_causal_timing_rejects_invalid_source_or_manifest_binding(
    updates: dict[str, object], expected_blocker: str
) -> None:
    assessment = _assess_causal_timing(_causal_timing_intervals(**updates))

    assert assessment.interval_arithmetic_state == "BLOCKED"
    assert expected_blocker in assessment.blockers
    assert assessment.qualification_state == "UNKNOWN_UNVERIFIED_PROVENANCE"


def test_causal_timing_rejects_after_cutoff_contradictions_and_incomplete_heartbeat() -> None:
    late_availability = replace(
        _causal_timing_intervals(),
        strategy_availability=_test_utc_interval(0.1, 0.2),
    )
    late_durable = replace(
        _causal_timing_intervals(),
        durable_completion=_test_utc_interval(0.1, 0.2),
    )
    contradictory = replace(
        _causal_timing_intervals(),
        first_receipt=_test_utc_interval(-9.8, -9.7),
    )
    mixed_clock_basis = replace(
        _causal_timing_intervals(),
        event=replace(
            _test_utc_interval(-10, -9.5),
            clock_basis_identity="another-synthetic-clock-basis",
        ),
    )
    incomplete = replace(_causal_timing_intervals(), heartbeat_complete=None)
    incomplete_false = replace(_causal_timing_intervals(), heartbeat_complete=False)

    assert "A_upper is later than C_lower" in _assess_causal_timing(late_availability).blockers
    assert "D_upper is later than C_lower" in _assess_causal_timing(late_durable).blockers
    assert any(
        "event-before-receipt" in item for item in _assess_causal_timing(contradictory).blockers
    )
    assert "timing intervals do not share one declared UTC clock basis" in (
        _assess_causal_timing(mixed_clock_basis).blockers
    )
    assert any(
        "heartbeat completeness" in item for item in _assess_causal_timing(incomplete).blockers
    )
    assert any(
        "heartbeat completeness" in item
        for item in _assess_causal_timing(incomplete_false).blockers
    )


def test_pre_freeze_outcome_remains_non_admitted_under_prospective_policy() -> None:
    root = Path(__file__).resolve().parents[1]
    historical = load_official_delivery_price_outcome(
        root,
        expiration_timestamp_ms=int(datetime(2026, 10, 5, 8, tzinfo=UTC).timestamp() * 1000),
    )

    classified = classify_delivery_outcome(
        "PUBLIC_GET_DELIVERY_PRICES",
        historical,
        expected_expiry_utc=historical.expiry_utc,
    )

    assert PHYSICAL_S0_FRESHNESS_POLICY.effective_boundary == (
        "PROSPECTIVE_ONLY_NO_RETROACTIVE_RECLASSIFICATION"
    )
    assert classified.state is OutcomeEvidenceState.OUTCOME_FINALITY_UNKNOWN
    assert classified.state is not OutcomeEvidenceState.OUTCOME_ADMITTED


def test_ticker_outcome_is_diagnostic_and_unattested_outcome_is_not_admitted() -> None:
    ticker = classify_delivery_outcome("PUBLIC_TICKER", object())
    unattested = classify_delivery_outcome("PUBLIC_GET_DELIVERY_PRICES", object())

    assert ticker.state is OutcomeEvidenceState.OUTCOME_DIAGNOSTIC
    assert unattested.state is OutcomeEvidenceState.OUTCOME_DIAGNOSTIC
    assert ticker.evidence_completeness == "NO_CANONICAL_VERSIONED_EVIDENCE"
    assert any("diagnostic only" in item for item in ticker.limitations)
    assert any("finality" in item or "revision" in item for item in ticker.limitations)


def test_official_outcome_must_match_profile_expiry() -> None:
    root = Path(__file__).resolve().parents[1]
    outcome = load_official_delivery_price_outcome(
        root,
        expiration_timestamp_ms=int(datetime(2026, 10, 5, 8, tzinfo=UTC).timestamp() * 1000),
    )
    wrong_expiry = classify_delivery_outcome(
        "PUBLIC_GET_DELIVERY_PRICES",
        outcome,
        expected_expiry_utc=EXPIRY,
        expected_opportunity_id="some-prospective-opportunity",
        expected_market_session_identity=MARKET_SESSION,
        expected_market_session_manifest_sha256=HASH,
    )
    exact_expiry = classify_delivery_outcome(
        "PUBLIC_GET_DELIVERY_PRICES",
        outcome,
        expected_expiry_utc=outcome.expiry_utc,
        expected_opportunity_id="some-prospective-opportunity",
        expected_market_session_identity=MARKET_SESSION,
        expected_market_session_manifest_sha256=HASH,
    )

    assert wrong_expiry.state is OutcomeEvidenceState.OUTCOME_DIAGNOSTIC
    assert any("exact expiry" in item for item in wrong_expiry.limitations)
    assert wrong_expiry.source_evidence_version == exact_expiry.source_evidence_version
    assert wrong_expiry.source_evidence_identities == exact_expiry.source_evidence_identities
    assert wrong_expiry.response_sha256 == exact_expiry.response_sha256
    assert exact_expiry.state is OutcomeEvidenceState.OUTCOME_FINALITY_UNKNOWN
    assert any("opportunity binding is unavailable" in item for item in exact_expiry.limitations)
    assert exact_expiry.product_family == "BTC_LINEAR_USDC_OPTIONS"
    assert exact_expiry.index_name == "btc_usdc"
    assert exact_expiry.expiry_utc == outcome.expiry_utc
    assert exact_expiry.outcome_value == outcome.delivery_price
    assert exact_expiry.price_unit == "USDC_PER_BTC"
    assert exact_expiry.request_identity == outcome.request_identity
    assert exact_expiry.request_identity_sha256 == outcome.request_identity_sha256
    assert exact_expiry.receipt_sha256 == outcome.receipt_sha256
    assert exact_expiry.availability_time_utc == outcome.availability_time_utc
    assert exact_expiry.event_status is None
    assert exact_expiry.revision_state == "UNKNOWN_NOT_ASSERTED"
    assert exact_expiry.evidence_completeness == ("VERSIONED_IDENTITIES_RETAINED_FINALITY_UNKNOWN")
    assert exact_expiry.state is not OutcomeEvidenceState.OUTCOME_ADMITTED

    def tamper(field_name: str, value: object):
        damaged = object.__new__(type(outcome))
        for item in fields(outcome):
            object.__setattr__(damaged, item.name, getattr(outcome, item.name))
        object.__setattr__(damaged, field_name, value)
        return damaged

    missing_response_identity = classify_delivery_outcome(
        "PUBLIC_GET_DELIVERY_PRICES",
        tamper("response_sha256", ""),
    )
    wrong_index = classify_delivery_outcome(
        "PUBLIC_GET_DELIVERY_PRICES",
        tamper("index_name", "btc_usd"),
    )
    assert missing_response_identity.state is OutcomeEvidenceState.OUTCOME_DIAGNOSTIC
    assert wrong_index.state is OutcomeEvidenceState.OUTCOME_DIAGNOSTIC
    assert missing_response_identity.state is not OutcomeEvidenceState.OUTCOME_ADMITTED
    assert wrong_index.state is not OutcomeEvidenceState.OUTCOME_ADMITTED


def _durable_index_session(
    root: Path, *, receipt: bool, malformed_receipt: bool = False
) -> tuple[Path, str]:
    now = CUTOFF - timedelta(seconds=2)
    tick = 0

    def utc_clock() -> datetime:
        nonlocal tick
        tick += 1
        return now + timedelta(milliseconds=tick)

    monotonic = 0.0

    def monotonic_clock() -> float:
        nonlocal monotonic
        monotonic += 0.1
        return monotonic

    writer = CaptureSessionWriter(
        root,
        session_id=f"durable-index-{int(receipt)}-0001",
        capture_config_hash=HASH,
        capture_software_commit="test-commit",
        source_methods=("public/get_index_price",),
        record_post_fsync_observations=receipt,
        utc_clock=utc_clock,
        monotonic_clock=monotonic_clock,
    )
    record = writer.append_market_message(
        raw_payload_text=json.dumps(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "result": {
                    "index_name": "btc_usdc",
                    "index_price": "100000",
                    "timestamp": int((now - timedelta(seconds=1)).timestamp() * 1000),
                },
            }
        ),
        channel_or_method="public/get_index_price",
        transport="https",
        received_time=now,
        continuity_id="continuity-000",
        connection_id="https-public",
    )
    if malformed_receipt:
        writer.append_lifecycle(
            "MARKET_RECORD_POST_FSYNC_OBSERVATION",
            details={"target_record_sequence": record.record_sequence},
        )
    writer.stop()
    writer.seal()
    normalize_session(writer.directory)
    return writer.directory, record.raw_payload_sha256


def _full_view(directory: Path):
    replay = VerifiedReplaySession.from_directory(directory)
    while replay.step() is not None:
        pass
    return replay, replay.authoritative_view()


def test_post_fsync_observation_is_read_back_and_keeps_clock_unqualified(tmp_path: Path) -> None:
    directory, _ = _durable_index_session(tmp_path, receipt=True)
    replay, view = _full_view(directory)
    index_record = next(
        record for record in view.records if isinstance(record.payload, NormalizedIndexPrice)
    )

    receipts = verify_replay_lineage_and_durability(
        replay,
        view,
        source_record_ids=(index_record.record_id,),
        cutoff_utc=CUTOFF,
    )

    assert len(receipts) == 1
    assert receipts[0].target_raw_record_sha256 == index_record.raw_record_sha256
    assert receipts[0].post_fsync_observed_utc >= index_record.available_to_strategy_time
    assert receipts[0].utc_clock_scope == "local_wall_clock_unqualified"
    assert replay.capture_manifest.capture_config_hash == HASH
    assert replay.session_manifest_sha256 is not None


def test_market_replay_with_other_capture_profile_cannot_bind_candidate(tmp_path: Path) -> None:
    profile = _profile()
    candidate = _selected(profile)
    directory, _ = _durable_index_session(tmp_path, receipt=True)
    replay, view = _full_view(directory)

    with pytest.raises(ProspectivePairError) as raised:
        verify_candidate_replay_lineage(
            replay,
            view,
            profile=profile,
            candidate=candidate,
        )

    assert raised.value.state is ProspectivePairState.INVALID_REPLAY_LINEAGE


def test_missing_post_fsync_observation_blocks_cutoff_evidence(tmp_path: Path) -> None:
    directory, _ = _durable_index_session(tmp_path, receipt=False)
    replay, view = _full_view(directory)
    index_record = next(
        record for record in view.records if isinstance(record.payload, NormalizedIndexPrice)
    )

    with pytest.raises(ProspectivePairError) as raised:
        verify_replay_lineage_and_durability(
            replay,
            view,
            source_record_ids=(index_record.record_id,),
            cutoff_utc=CUTOFF,
        )

    assert raised.value.state is ProspectivePairState.MISSING_POST_FSYNC_EVIDENCE


def test_missing_source_interval_blocks_production_s0_despite_local_clock(tmp_path: Path) -> None:
    directory, _ = _durable_index_session(tmp_path, receipt=True)
    replay, view = _full_view(directory)

    state, record_id = assess_physical_freshness(
        replay,
        view,
        decision_cutoff_utc=CUTOFF,
        target_expiry_utc=EXPIRY,
        policy=PHYSICAL_S0_FRESHNESS_POLICY,
    )

    assert state == "BLOCKED_SOURCE_EVENT_INTERVAL_UNAVAILABLE"
    assert record_id is not None


def test_pre_freeze_historical_s0_is_not_retroactively_qualified(tmp_path: Path) -> None:
    assert datetime(2026, 10, 16, tzinfo=UTC) > CUTOFF
    directory, _ = _durable_index_session(tmp_path, receipt=True)
    replay, view = _full_view(directory)

    state, record_id = assess_physical_freshness(
        replay,
        view,
        decision_cutoff_utc=CUTOFF,
        target_expiry_utc=EXPIRY,
        policy=PHYSICAL_S0_FRESHNESS_POLICY,
    )

    assert record_id is not None
    assert state == "BLOCKED_SOURCE_EVENT_INTERVAL_UNAVAILABLE"
    assert state != "FRESHNESS_RULE_SATISFIED_SOURCE_ADMISSION_BLOCKED"
    assert PHYSICAL_S0_FRESHNESS_POLICY.effective_boundary == (
        "PROSPECTIVE_ONLY_NO_RETROACTIVE_RECLASSIFICATION"
    )


def test_malformed_durability_receipt_fails_readback(tmp_path: Path) -> None:
    directory, _ = _durable_index_session(tmp_path, receipt=False, malformed_receipt=True)
    replay, view = _full_view(directory)
    index_record = next(
        record for record in view.records if isinstance(record.payload, NormalizedIndexPrice)
    )

    with pytest.raises(ProspectivePairError) as raised:
        verify_replay_lineage_and_durability(
            replay,
            view,
            source_record_ids=(index_record.record_id,),
            cutoff_utc=CUTOFF,
        )

    assert raised.value.state is ProspectivePairState.INVALID_POST_FSYNC_EVIDENCE
