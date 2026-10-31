from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal as D

import pytest

from ov1.execution.s2_capture_profile import (
    BOOK_DEPTH,
    DECISION_CUTOFF_UTC,
    MAX_CHANNELS,
    MAX_FIXED_SESSION_OVERHEAD_BYTES,
    MAX_HTTP_RESPONSE_BYTES,
    MAX_MANIFEST_AND_RECEIPT_BYTES,
    MAX_METADATA_COPY_BYTES,
    MAX_NORMALIZED_SESSION_BYTES,
    MAX_OPPORTUNITY_RETAINED_BYTES,
    MAX_OPTION_INSTRUMENTS,
    MAX_OUTCOME_NORMALIZED_BYTES,
    MAX_OUTCOME_RAW_BYTES,
    MAX_RAW_RECORD_BYTES,
    MAX_RAW_RECORDS,
    MAX_RAW_SESSION_BYTES,
    MAX_WS_FRAME_BYTES,
    S2_CAPTURE_PROFILE_ID,
    S2_LEG_ORDER_IDS,
    S2_STRESS_HORIZONS,
    CaptureProfileError,
    FutureInstrumentMetadata,
    OptionInstrumentMetadata,
    ProfileBook,
    ProfileIndexObservation,
    ProfileState,
    RetainedByteUsage,
    S2CapDecision,
    S2ProfileCapLedger,
    build_narrow_s2_capture_profile,
    latest_stress_end_utc,
    select_cutoff_atm_pair,
    select_cutoff_index_observation,
    stress_channels_for_pair,
    validate_index_name,
    validate_phase_channels,
    validate_retained_byte_usage,
)
from ov1.market.data import (
    PUBLIC_DERIBIT_METHOD_ALLOWLIST,
    BookLevel,
    is_allowlisted_public_channel,
)

CUTOFF = datetime(2026, 10, 7, 9, 0, tzinfo=UTC)
EXPIRY = datetime(2026, 10, 8, 8, 0, tzinfo=UTC)
FUTURE_ID = "BTC_USDC-08OCT26"
SESSION = "fixture-market-session"
SHA = "a" * 64


def _option(
    strike: int,
    side: str,
    *,
    expiry: datetime = EXPIRY,
    instrument_date: str = "08OCT26",
    min_amount: str | None = None,
    base: str = "BTC",
    quote: str = "USDC",
    settlement: str = "USDC",
    active: bool = True,
    available: datetime = CUTOFF - timedelta(minutes=2),
    sequence: int = 1,
) -> OptionInstrumentMetadata:
    suffix = "C" if side == "call" else "P"
    return OptionInstrumentMetadata(
        instrument_id=f"BTC_USDC-{instrument_date}-{strike}-{suffix}",
        expiration_utc=expiry,
        strike_usdc_per_btc=D(strike),
        option_type=side,  # type: ignore[arg-type]
        is_active=active,
        base_currency=base,
        quote_currency=quote,
        settlement_currency=settlement,
        min_trade_amount_btc=D(min_amount or ("0.01" if side == "call" else "0.02")),
        contract_size_btc_per_contract=D("1"),
        available_at_utc=available,
        source_session_id="fixture-discovery-session",
        source_record_id=f"metadata-{strike}-{side}-{sequence}",
        source_sequence=sequence,
        source_record_sha256=SHA,
    )


def _future(
    *,
    expiry: datetime = EXPIRY,
    instrument_id: str = FUTURE_ID,
    available: datetime = CUTOFF - timedelta(minutes=2),
) -> FutureInstrumentMetadata:
    return FutureInstrumentMetadata(
        instrument_id=instrument_id,
        expiration_utc=expiry,
        is_active=True,
        base_currency="BTC",
        quote_currency="USDC",
        settlement_currency="USDC",
        available_at_utc=available,
        source_session_id="fixture-discovery-session",
        source_record_id="future-metadata-1",
        source_sequence=20,
        source_record_sha256=SHA,
    )


def _options(
    *, strikes: tuple[int, ...] = (90_000, 100_000, 110_000)
) -> tuple[OptionInstrumentMetadata, ...]:
    return tuple(
        _option(strike, side, sequence=index + 1)
        for index, (strike, side) in enumerate(
            (strike, side) for strike in strikes for side in ("call", "put")
        )
    )


def _profile(
    *,
    options: tuple[OptionInstrumentMetadata, ...] | None = None,
    futures: tuple[FutureInstrumentMetadata, ...] | None = None,
    cutoff: datetime = CUTOFF,
):
    return build_narrow_s2_capture_profile(
        decision_cutoff_utc=cutoff,
        option_metadata=options if options is not None else _options(),
        future_metadata=futures if futures is not None else (_future(),),
    )


def _book(
    instrument_id: str,
    *,
    expiry: datetime = EXPIRY,
    bid: str = "9",
    asks: tuple[tuple[str, str], ...] = (("10", "0.05"),),
    exchange_time: datetime = CUTOFF - timedelta(milliseconds=50),
    available: datetime = CUTOFF - timedelta(milliseconds=25),
    session: str = SESSION,
    integrity: bool = True,
    gap_free: bool = True,
    snapshot_seen: bool = True,
    sequence: int = 100,
) -> ProfileBook:
    return ProfileBook(
        instrument_id=instrument_id,
        expiration_utc=expiry,
        bids=(BookLevel(price=D(bid), amount=D("1")),),
        asks=tuple(BookLevel(price=D(price), amount=D(amount)) for price, amount in asks),
        exchange_time_utc=exchange_time,
        available_at_utc=available,
        source_session_id=session,
        source_record_id=f"book-{instrument_id}-{sequence}",
        source_sequence=sequence,
        source_record_sha256=SHA,
        source_integrity_valid=integrity,
        sequence_gap_free=gap_free,
        initial_snapshot_seen=snapshot_seen,
    )


def _index(
    *,
    name: str = "btc_usdc",
    available: datetime = CUTOFF - timedelta(milliseconds=20),
    exchange: datetime | None = CUTOFF - timedelta(milliseconds=25),
    sequence: int = 80,
    session: str = SESSION,
) -> ProfileIndexObservation:
    return ProfileIndexObservation(
        index_name=name,
        price_usdc_per_btc=D("100000"),
        exchange_time_utc=exchange,
        available_at_utc=available,
        source_session_id=session,
        source_record_id=f"index-{sequence}",
        source_sequence=sequence,
        source_record_sha256=SHA,
        source_integrity_valid=True,
        sequence_gap_free=True,
    )


def _selected(profile=None, *, future_book=None, option_books=None, index_observations=None):
    profile = profile or _profile()
    return select_cutoff_atm_pair(
        profile,
        future=_future(),
        future_book=future_book or _book(FUTURE_ID, bid="99999", asks=(("100001", "1"),)),
        option_books_by_id=option_books
        or {
            item.instrument_id: _book(
                item.instrument_id,
                bid="9" if item.option_type == "call" else "7",
                asks=(("10", "0.01"), ("11", "0.02"))
                if item.option_type == "call"
                else (("8", "0.05"),),
                sequence=200 + index,
            )
            for index, item in enumerate(profile.candidate_options)
        },
        index_observations=((_index(),) if index_observations is None else index_observations),
    )


def test_cutoff_is_exactly_nine_utc():
    assert CUTOFF.timetz() == DECISION_CUTOFF_UTC
    with pytest.raises(ValueError, match="exactly 09:00:00 UTC"):
        _profile(cutoff=CUTOFF + timedelta(seconds=1))


def test_next_eligible_daily_expiry_comes_from_metadata():
    later = datetime(2026, 10, 9, 8, 0, tzinfo=UTC)
    later_options = tuple(
        _option(strike, side, expiry=later, instrument_date="09OCT26", sequence=50 + i)
        for i, (strike, side) in enumerate(
            (strike, side) for strike in (120_000, 130_000) for side in ("call", "put")
        )
    )
    profile = _profile(
        options=_options() + later_options,
        futures=(_future(), _future(expiry=later, instrument_id="BTC_USDC-09OCT26")),
    )
    assert profile.target_expiry_utc == EXPIRY
    assert profile.target_expiry_utc.hour == 8
    assert later > profile.target_expiry_utc


def test_expiry_name_text_does_not_override_metadata():
    mismatched_name = tuple(
        _option(100_000, side, instrument_date="09OCT26") for side in ("call", "put")
    )
    profile = _profile(options=mismatched_name)
    assert profile.target_expiry_utc == EXPIRY
    assert all("09OCT26" in item for item in profile.prearm_option_ids)


def test_wrong_expiry_future_is_rejected():
    wrong = _future(expiry=datetime(2026, 10, 9, 8, 0, tzinfo=UTC))
    profile = _profile(futures=(wrong,))
    assert ProfileState.INVALID_DISCOVERY in profile.validation_states
    with pytest.raises(CaptureProfileError) as caught:
        select_cutoff_atm_pair(
            profile,
            future=wrong,
            future_book=_book(wrong.instrument_id, expiry=wrong.expiration_utc),
            option_books_by_id={},
            index_observations=(_index(),),
        )
    assert caught.value.state is ProfileState.INVALID_DISCOVERY


def test_only_btc_usdc_option_metadata_is_selected():
    unrelated = _option(80_000, "call", base="ETH", sequence=88)
    profile = _profile(options=_options() + (unrelated,))
    assert unrelated.instrument_id not in profile.prearm_option_ids
    assert all(item.startswith("BTC_USDC-") for item in profile.prearm_option_ids)


@pytest.mark.parametrize("unpaired_side", ["call", "put"])
def test_unpaired_call_or_put_strike_is_excluded(unpaired_side):
    unpaired = _option(80_000, unpaired_side, sequence=90)
    profile = _profile(options=_options() + (unpaired,))
    assert unpaired.instrument_id not in profile.prearm_option_ids
    assert D("80000") not in profile.candidate_strikes_usdc_per_btc


def test_prearm_scope_contains_no_perpetual():
    profile = _profile()
    assert all("PERPETUAL" not in channel for channel in profile.prearm_channels)


def test_only_exact_matching_future_is_retained():
    unrelated = _future(
        expiry=datetime(2026, 10, 9, 8, 0, tzinfo=UTC), instrument_id="BTC_USDC-09OCT26"
    )
    profile = _profile(futures=(_future(), unrelated))
    assert profile.matching_future_id == FUTURE_ID
    assert all(
        FUTURE_ID in channel
        or channel == "deribit_price_index.btc_usdc"
        or any(option_id in channel for option_id in profile.prearm_option_ids)
        for channel in profile.prearm_channels
    )
    assert not any("09OCT26" in channel for channel in profile.prearm_channels)


def test_missing_matching_future_fails_discovery():
    profile = _profile(futures=())
    assert profile.matching_future_id is None
    assert ProfileState.INVALID_DISCOVERY in profile.validation_states
    assert profile.prearm_channels == ()


def test_multiple_matching_futures_fail_discovery():
    profile = _profile(futures=(_future(), _future()))
    assert profile.matching_future_id is None
    assert ProfileState.INVALID_DISCOVERY in profile.validation_states
    assert profile.prearm_channels == ()


def test_second_expiry_options_are_not_prearmed():
    later_expiry = datetime(2026, 10, 9, 8, 0, tzinfo=UTC)
    later_options = tuple(
        _option(120_000, side, expiry=later_expiry, instrument_date="09OCT26", sequence=50 + i)
        for i, side in enumerate(("call", "put"))
    )
    profile = _profile(
        options=_options() + later_options,
        futures=(_future(), _future(expiry=later_expiry, instrument_id="BTC_USDC-09OCT26")),
    )
    assert profile.target_expiry_utc == EXPIRY
    assert all(item.expiration_utc == EXPIRY for item in profile.candidate_options)


def test_future_midpoint_is_the_causal_strike_reference():
    selected = _selected()
    assert selected.future_midpoint_usdc_per_btc == D("100000")
    assert selected.call.strike_usdc_per_btc == D("100000")
    assert selected.put.strike_usdc_per_btc == D("100000")


def test_atm_selection_uses_future_midpoint_not_index_or_name():
    profile = _profile(options=_options(strikes=(90_000, 100_000, 110_000)))
    selected = _selected(profile=profile)
    assert selected.call.strike_usdc_per_btc == D("100000")
    assert selected.put.strike_usdc_per_btc == D("100000")


def test_exact_log_distance_tie_uses_lower_strike():
    profile = _profile(options=_options(strikes=(80_000, 125_000)))
    selected = _selected(profile=profile)
    assert selected.future_midpoint_usdc_per_btc == D("100000")
    assert selected.call.strike_usdc_per_btc == D("80000")
    assert selected.put.strike_usdc_per_btc == D("80000")


def test_selected_call_and_put_books_must_both_exist_at_cutoff():
    profile = _profile()
    books = {item.instrument_id: _book(item.instrument_id) for item in profile.candidate_options}
    atm_ids = {
        item.instrument_id
        for item in profile.candidate_options
        if item.strike_usdc_per_btc == D("100000")
    }
    books.pop(sorted(atm_ids)[0])
    with pytest.raises(CaptureProfileError, match="both exist") as caught:
        _selected(profile, option_books=books)
    assert caught.value.state is ProfileState.INSUFFICIENT_EXECUTION_EVIDENCE


@pytest.mark.parametrize("option_type", ["call", "put"])
def test_post_cutoff_book_cannot_fabricate_cutoff_evidence(option_type):
    profile = _profile()
    books = {item.instrument_id: _book(item.instrument_id) for item in profile.candidate_options}
    atm_call = next(
        item
        for item in profile.candidate_options
        if item.strike_usdc_per_btc == D("100000") and item.option_type == option_type
    )
    books[atm_call.instrument_id] = _book(
        atm_call.instrument_id,
        exchange_time=CUTOFF + timedelta(milliseconds=1),
        available=CUTOFF + timedelta(milliseconds=2),
    )
    with pytest.raises(CaptureProfileError) as caught:
        _selected(profile, option_books=books)
    assert caught.value.state is ProfileState.INSUFFICIENT_EXECUTION_EVIDENCE


def test_complete_candidate_strikes_are_in_prearm_set():
    profile = _profile()
    selected = _selected(profile)
    assert {selected.call.instrument_id, selected.put.instrument_id} <= set(
        profile.prearm_option_ids
    )


def test_selected_pair_outside_prearm_set_fails_closed():
    profile = _profile()
    selected_call = next(
        item
        for item in profile.candidate_options
        if item.strike_usdc_per_btc == D("100000") and item.option_type == "call"
    )
    selected_put = next(
        item
        for item in profile.candidate_options
        if item.strike_usdc_per_btc == D("100000") and item.option_type == "put"
    )
    narrowed = replace(
        profile,
        prearm_option_ids=tuple(
            item
            for item in profile.prearm_option_ids
            if item not in {selected_call.instrument_id, selected_put.instrument_id}
        ),
    )
    with pytest.raises(CaptureProfileError) as caught:
        _selected(narrowed)
    assert caught.value.state is ProfileState.ATM_CAPTURE_CAUSALITY_BLOCKED


def test_book_age_at_exactly_one_hundred_ms_is_accepted():
    exact = CUTOFF - timedelta(milliseconds=100)
    profile = _profile()
    books = {
        item.instrument_id: _book(
            item.instrument_id,
            exchange_time=exact,
            available=CUTOFF - timedelta(milliseconds=1),
        )
        for item in profile.candidate_options
    }
    selected = _selected(profile, option_books=books)
    assert selected.call.instrument_id and selected.put.instrument_id


def test_book_older_than_one_hundred_ms_is_rejected():
    stale = CUTOFF - timedelta(milliseconds=101)
    profile = _profile()
    books = {
        item.instrument_id: _book(item.instrument_id, exchange_time=stale)
        for item in profile.candidate_options
    }
    with pytest.raises(CaptureProfileError) as caught:
        _selected(profile, option_books=books)
    assert caught.value.state is ProfileState.INSUFFICIENT_EXECUTION_EVIDENCE


def test_book_available_before_its_exchange_timestamp_is_rejected():
    profile = _profile()
    books = {item.instrument_id: _book(item.instrument_id) for item in profile.candidate_options}
    atm_call = next(
        item
        for item in profile.candidate_options
        if item.strike_usdc_per_btc == D("100000") and item.option_type == "call"
    )
    books[atm_call.instrument_id] = _book(
        atm_call.instrument_id,
        exchange_time=CUTOFF - timedelta(milliseconds=20),
        available=CUTOFF - timedelta(milliseconds=25),
    )
    with pytest.raises(CaptureProfileError) as caught:
        _selected(profile, option_books=books)
    assert caught.value.state is ProfileState.INSUFFICIENT_EXECUTION_EVIDENCE


def test_crossed_book_is_rejected():
    profile = _profile()
    books = {
        item.instrument_id: _book(item.instrument_id, bid="11")
        for item in profile.candidate_options
    }
    with pytest.raises(CaptureProfileError, match="crossed") as caught:
        _selected(profile, option_books=books)
    assert caught.value.state is ProfileState.INSUFFICIENT_EXECUTION_EVIDENCE


def test_crossed_matching_future_book_is_rejected():
    profile = _profile()
    with pytest.raises(CaptureProfileError, match="crossed") as caught:
        _selected(
            profile,
            future_book=_book(FUTURE_ID, bid="100002", asks=(("100001", "1"),)),
        )
    assert caught.value.state is ProfileState.INSUFFICIENT_EXECUTION_EVIDENCE


def test_book_deeper_than_the_normalizer_contract_is_rejected():
    profile = _profile()
    books = {item.instrument_id: _book(item.instrument_id) for item in profile.candidate_options}
    call = next(
        item
        for item in profile.candidate_options
        if item.strike_usdc_per_btc == D("100000") and item.option_type == "call"
    )
    books[call.instrument_id] = _book(
        call.instrument_id,
        asks=tuple((str(10 + i), "0.01") for i in range(11)),
    )
    with pytest.raises(CaptureProfileError) as caught:
        _selected(profile, option_books=books)
    assert caught.value.state is ProfileState.UNSUPPORTED_BOOK_DEPTH


def test_insufficient_ask_depth_is_not_replaced_by_mark_or_mid():
    profile = _profile()
    books = {item.instrument_id: _book(item.instrument_id) for item in profile.candidate_options}
    call = next(
        item
        for item in profile.candidate_options
        if item.strike_usdc_per_btc == D("100000") and item.option_type == "call"
    )
    books[call.instrument_id] = _book(call.instrument_id, asks=(("10", "0.01"),))
    with pytest.raises(CaptureProfileError, match="displayed ask depth") as caught:
        _selected(profile, option_books=books)
    assert caught.value.state is ProfileState.INSUFFICIENT_EXECUTION_EVIDENCE


def test_common_metadata_minimum_quantity_is_preserved():
    selected = _selected()
    assert selected.call.min_trade_amount_btc == D("0.01")
    assert selected.put.min_trade_amount_btc == D("0.02")
    assert selected.quantity_btc == D("0.02")


def test_cutoff_books_require_source_identity_integrity_and_sequence():
    profile = _profile()
    books = {
        item.instrument_id: _book(item.instrument_id, gap_free=False)
        for item in profile.candidate_options
    }
    with pytest.raises(CaptureProfileError) as caught:
        _selected(profile, option_books=books)
    assert caught.value.state is ProfileState.INSUFFICIENT_EXECUTION_EVIDENCE


def test_reconstructed_cutoff_book_requires_an_initial_snapshot_in_its_chain():
    profile = _profile()
    books = {item.instrument_id: _book(item.instrument_id) for item in profile.candidate_options}
    atm_call = next(
        item
        for item in profile.candidate_options
        if item.strike_usdc_per_btc == D("100000") and item.option_type == "call"
    )
    books[atm_call.instrument_id] = _book(atm_call.instrument_id, snapshot_seen=False)
    with pytest.raises(CaptureProfileError) as caught:
        _selected(profile, option_books=books)
    assert caught.value.state is ProfileState.INSUFFICIENT_EXECUTION_EVIDENCE


def test_decision_index_is_exactly_btc_usdc():
    validate_index_name("btc_usdc")
    with pytest.raises(CaptureProfileError):
        validate_index_name("btc_usd")


def test_latest_causal_btc_usdc_index_is_selected_without_post_cutoff_lookahead():
    older = _index(available=CUTOFF - timedelta(seconds=1), sequence=70)
    latest = _index(available=CUTOFF - timedelta(milliseconds=10), sequence=90)
    later = _index(
        available=CUTOFF + timedelta(milliseconds=1),
        exchange=CUTOFF + timedelta(milliseconds=1),
        sequence=100,
    )
    chosen = select_cutoff_index_observation(
        (older, latest, later), cutoff_utc=CUTOFF, source_session_id=SESSION
    )
    assert chosen.source_record_id == latest.source_record_id
    assert chosen.available_at_utc <= CUTOFF


def test_index_reference_is_preserved_with_selected_book_lineage():
    selected = _selected()
    assert selected.decision_index.index_name == "btc_usdc"
    assert selected.call_book.source_record_sha256 == SHA
    assert selected.put_book.source_record_sha256 == SHA
    assert selected.future_book.source_record_sha256 == SHA
    assert selected.future_metadata.source_record_sha256 == SHA


def test_btc_usd_index_observation_is_rejected_in_the_cutoff_selection():
    with pytest.raises(CaptureProfileError) as caught:
        _selected(index_observations=(_index(name="btc_usd"),))
    assert caught.value.state is ProfileState.MISSING_REQUIRED_CHANNEL


def test_missing_or_gapped_index_observation_fails_closed():
    with pytest.raises(CaptureProfileError) as missing:
        _selected(index_observations=())
    assert missing.value.state is ProfileState.INSUFFICIENT_EXECUTION_EVIDENCE
    gapped = replace(_index(), sequence_gap_free=False)
    with pytest.raises(CaptureProfileError) as gap:
        _selected(index_observations=(gapped,))
    assert gap.value.state is ProfileState.INSUFFICIENT_EXECUTION_EVIDENCE


def test_index_without_exchange_event_time_cannot_qualify_causally():
    missing_event_time = _index(exchange=None)
    with pytest.raises(CaptureProfileError) as caught:
        select_cutoff_index_observation(
            (missing_event_time,), cutoff_utc=CUTOFF, source_session_id=SESSION
        )
    assert caught.value.state is ProfileState.INSUFFICIENT_EXECUTION_EVIDENCE


def test_stale_latest_causal_index_observation_is_rejected():
    stale = _index(
        available=CUTOFF - timedelta(milliseconds=101),
        exchange=CUTOFF - timedelta(milliseconds=105),
    )
    with pytest.raises(CaptureProfileError) as caught:
        _selected(index_observations=(stale,))
    assert caught.value.state is ProfileState.INSUFFICIENT_EXECUTION_EVIDENCE


def test_only_frozen_stress_horizons_are_declared():
    assert (
        timedelta(milliseconds=100),
        timedelta(seconds=1),
        timedelta(seconds=5),
        timedelta(seconds=30),
    ) == S2_STRESS_HORIZONS


def test_no_additional_stress_horizons_or_leg_orders_are_introduced():
    assert len(S2_STRESS_HORIZONS) == 4
    assert S2_LEG_ORDER_IDS == ("CALL_THEN_PUT", "PUT_THEN_CALL")


def test_stress_trade_window_and_latest_book_cap_are_frozen():
    profile = _profile()
    assert profile.stress_trade_trigger_window_seconds == 30
    assert profile.stress_trigger_start == CUTOFF
    assert profile.stress_trigger_end == CUTOFF + timedelta(seconds=30)
    assert profile.latest_required_stress_book_time == CUTOFF + timedelta(seconds=60)
    assert profile.ready is True
    assert profile.capture_launch_authorized is False
    assert profile.subscription_channels == tuple(sorted(profile.subscription_channels))
    assert all(
        f"trades.{item.instrument_id}.100ms" in profile.subscription_channels
        for item in profile.candidate_options
    )


def test_stress_trade_window_latest_end_is_deterministic():
    assert latest_stress_end_utc(CUTOFF, 5) == CUTOFF + timedelta(seconds=35)
    assert latest_stress_end_utc(CUTOFF, 0) == CUTOFF + timedelta(seconds=30)


def test_terminal_cap_is_trigger_window_plus_markout_horizon():
    window = 30
    boundary_trade = CUTOFF + timedelta(seconds=window)
    latest = latest_stress_end_utc(CUTOFF, window)
    assert latest == boundary_trade + timedelta(seconds=30)


def test_high_rate_legging_capture_ends_after_thirty_seconds():
    profile = _profile()
    assert profile.stress_legging_end_utc == CUTOFF + timedelta(seconds=30)


def test_profile_does_not_plan_continuous_twenty_three_hour_capture():
    profile = _profile()
    assert profile.stress_legging_end_utc - CUTOFF < timedelta(hours=23)
    assert profile.latest_required_stress_book_time == CUTOFF + timedelta(seconds=60)


def test_official_outcome_is_a_separate_implemented_phase_without_launch_authority():
    profile = _profile()
    assert profile.outcome_phase_separate is True
    assert ProfileState.PROSPECTIVE_OUTCOME_INGESTION_GAP not in profile.validation_states
    assert profile.ready is True
    assert profile.capture_launch_authorized is False


def test_profile_structure_readiness_does_not_authorize_launch():
    profile = _profile()
    assert profile.status is ProfileState.PROFILE_READY
    assert ProfileState.ATM_CAPTURE_CAUSALITY_BLOCKED not in profile.validation_states
    assert ProfileState.PROSPECTIVE_OUTCOME_INGESTION_GAP not in profile.validation_states


def test_sessions_keep_local_identity_and_explicit_inter_session_gaps():
    profile = _profile()
    assert profile.market_session_count_per_opportunity == 1
    assert profile.outcome_session_count_per_opportunity == 1
    assert profile.explicit_gaps_preserved is True
    assert profile.uses_global_sequence is False


def test_channel_scope_is_sorted_literal_and_deterministic():
    left = _profile()
    right = _profile()
    assert left.prearm_channels == right.prearm_channels
    assert left.prearm_channels == tuple(sorted(left.prearm_channels))
    assert all(is_allowlisted_public_channel(item) for item in left.prearm_channels)


def test_source_methods_are_public_allowlisted_and_have_named_consumers():
    profile = _profile()
    assert profile.source_methods == (
        "public/get_instruments",
        "public/subscribe",
        "public/test",
    )
    assert set(profile.source_methods) <= PUBLIC_DERIBIT_METHOD_ALLOWLIST


def test_phase_channels_reject_extra_unrelated_channels():
    profile = _profile()
    with pytest.raises(CaptureProfileError):
        validate_phase_channels(
            profile.prearm_channels + ("ticker.BTC_USDC-PERPETUAL.100ms",), profile.prearm_channels
        )


def test_selected_pair_stress_channels_have_only_books_and_trades():
    profile = _profile()
    selected = _selected(profile)
    channels = stress_channels_for_pair(selected.call.instrument_id, selected.put.instrument_id)
    assert len(channels) == 4
    assert all(channel.startswith(("book.", "trades.")) for channel in channels)
    assert not any("PERPETUAL" in channel or "BTC_USDC-09OCT26" in channel for channel in channels)


def test_instrument_overflow_is_reported_without_truncating_candidates():
    at_cap = _profile(options=_options(strikes=tuple(range(80_000, 150_000, 10_000))))
    assert len(at_cap.candidate_strikes_usdc_per_btc) == 7
    assert len(at_cap.prearm_option_ids) == 14
    assert len(at_cap.prearm_channels) == 16
    assert len(at_cap.subscription_channels) == 30
    assert ProfileState.CAPTURE_PROFILE_CAP_EXCEEDED not in at_cap.validation_states

    over_cap = _options(strikes=tuple(range(80_000, 160_000, 10_000)))
    profile = _profile(options=over_cap)
    assert len(profile.prearm_option_ids) == 16
    assert ProfileState.CAPTURE_PROFILE_CAP_EXCEEDED in profile.validation_states
    assert ProfileState.ATM_CAPTURE_CAUSALITY_BLOCKED in profile.validation_states
    assert profile.prearm_channels == ()
    assert profile.subscription_channels == ()


def test_manifest_instrument_and_channel_caps_are_finite():
    assert MAX_OPTION_INSTRUMENTS == 14
    assert MAX_CHANNELS == 64
    assert BOOK_DEPTH == 10


def test_raw_message_and_byte_caps_are_finite_and_reused():
    assert MAX_RAW_SESSION_BYTES == 512 * 1024 * 1024
    assert MAX_RAW_RECORDS == 50_000
    assert MAX_RAW_RECORD_BYTES == 24 * 1024 * 1024
    assert MAX_WS_FRAME_BYTES == 4 * 1024 * 1024
    assert MAX_HTTP_RESPONSE_BYTES == 16 * 1024 * 1024


def test_byte_usage_at_profile_caps_is_finite_and_deterministic():
    usage = RetainedByteUsage(
        raw_market_bytes=MAX_RAW_SESSION_BYTES,
        normalized_market_bytes=MAX_NORMALIZED_SESSION_BYTES,
        metadata_copy_bytes=16 * 1024 * 1024,
        official_outcome_raw_bytes=MAX_OUTCOME_RAW_BYTES,
        official_outcome_normalized_bytes=MAX_OUTCOME_NORMALIZED_BYTES,
        manifests_and_receipts_bytes=MAX_MANIFEST_AND_RECEIPT_BYTES,
        fixed_session_overhead_bytes=32 * 1024 * 1024,
    )
    assert validate_retained_byte_usage(usage) == MAX_OPPORTUNITY_RETAINED_BYTES


def test_byte_cap_exhaustion_fails_closed_without_truncation_state():
    usage = RetainedByteUsage(raw_market_bytes=MAX_RAW_SESSION_BYTES + 1)
    with pytest.raises(CaptureProfileError) as caught:
        validate_retained_byte_usage(usage)
    assert caught.value.state is ProfileState.CAPTURE_PROFILE_CAP_EXCEEDED


def test_each_supporting_artifact_category_has_a_cap():
    assert MAX_MANIFEST_AND_RECEIPT_BYTES > 0
    assert MAX_OUTCOME_RAW_BYTES > 0
    assert MAX_OUTCOME_NORMALIZED_BYTES > 0
    assert (
        sum(
            (
                MAX_RAW_SESSION_BYTES,
                MAX_NORMALIZED_SESSION_BYTES,
                16 * 1024 * 1024,
                MAX_OUTCOME_RAW_BYTES,
                MAX_OUTCOME_NORMALIZED_BYTES,
                MAX_MANIFEST_AND_RECEIPT_BYTES,
                32 * 1024 * 1024,
            )
        )
        == MAX_OPPORTUNITY_RETAINED_BYTES
    )


def test_retention_byte_math_is_independent_of_average_throughput():
    assert validate_retained_byte_usage(RetainedByteUsage()) == 0
    assert MAX_OPPORTUNITY_RETAINED_BYTES == 1_136 * 1024 * 1024


@pytest.mark.parametrize(
    ("category_id", "cap"),
    (
        ("raw_market_bytes", MAX_RAW_SESSION_BYTES),
        ("raw_record_count", MAX_RAW_RECORDS),
    ),
)
def test_profile_ledger_allows_exact_raw_cap_and_rejects_cap_plus_one(category_id, cap):
    ledger = S2ProfileCapLedger()
    first = ledger.propose(category_id, cap - 1)
    assert first.decision == "ALLOW"
    ledger.commit(first)
    exact = ledger.propose(category_id, 1)
    assert exact.current_usage == cap - 1
    assert exact.resulting_usage == cap
    assert exact.decision == "ALLOW"
    ledger.commit(exact)
    over = ledger.propose(category_id, 1)
    assert over.decision == "REJECT"
    assert over.failure_reason is not None
    assert over.resulting_usage == cap + 1


@pytest.mark.parametrize(
    ("category_id", "cap"),
    (
        ("normalized_market_bytes", MAX_NORMALIZED_SESSION_BYTES),
        ("metadata_copy_bytes", MAX_METADATA_COPY_BYTES),
        ("official_outcome_raw_bytes", MAX_OUTCOME_RAW_BYTES),
        ("official_outcome_normalized_bytes", MAX_OUTCOME_NORMALIZED_BYTES),
        ("fixed_session_overhead_bytes", MAX_FIXED_SESSION_OVERHEAD_BYTES),
    ),
)
def test_profile_ledger_enforces_each_remaining_byte_category(category_id, cap):
    ledger = S2ProfileCapLedger()
    ledger.admit(category_id, cap)
    assert ledger.usage(category_id) == cap
    assert ledger.propose(category_id, 1).decision == "REJECT"


def test_profile_ledger_measures_frame_and_record_caps_without_accumulating_them():
    ledger = S2ProfileCapLedger()
    assert ledger.measure("websocket_frame_bytes", MAX_WS_FRAME_BYTES).decision == "ALLOW"
    assert ledger.measure("websocket_frame_bytes", MAX_WS_FRAME_BYTES + 1).decision == "REJECT"
    assert ledger.measure("raw_record_bytes", MAX_RAW_RECORD_BYTES).decision == "ALLOW"
    assert ledger.measure("raw_record_bytes", MAX_RAW_RECORD_BYTES + 1).decision == "REJECT"
    assert ledger.measure("http_response_bytes", MAX_HTTP_RESPONSE_BYTES).decision == "ALLOW"
    assert ledger.measure("http_response_bytes", MAX_HTTP_RESPONSE_BYTES + 1).decision == "REJECT"
    assert ledger.usage("websocket_frame_bytes") == 0
    assert ledger.usage("raw_record_bytes") == 0


def test_profile_ledger_preserves_receipt_reserve_and_revalidates_commits():
    ledger = S2ProfileCapLedger()
    ordinary_cap = MAX_MANIFEST_AND_RECEIPT_BYTES - 64 * 1024
    ledger.admit("manifests_and_receipts_bytes", ordinary_cap)
    assert ledger.propose("manifests_and_receipts_bytes", 1).decision == "REJECT"
    terminal = ledger.propose("manifests_and_receipts_bytes", 64 * 1024, terminal=True)
    assert terminal.decision == "ALLOW"
    ledger.commit(terminal)
    assert ledger.usage("manifests_and_receipts_bytes") == MAX_MANIFEST_AND_RECEIPT_BYTES

    forged = S2CapDecision(
        category_id="metadata_copy_bytes",
        current_usage=0,
        cap=16 * 1024 * 1024,
        proposed_increment=(16 * 1024 * 1024) + 1,
        resulting_usage=(16 * 1024 * 1024) + 1,
        decision="ALLOW",
    )
    with pytest.raises(CaptureProfileError):
        ledger.commit(forged)
    with pytest.raises(CaptureProfileError):
        ledger.commit(ledger.measure("websocket_frame_bytes", MAX_WS_FRAME_BYTES))


def test_profile_ledger_reconciles_every_byte_category_to_the_frozen_envelope():
    ledger = S2ProfileCapLedger()
    caps = {
        "raw_market_bytes": MAX_RAW_SESSION_BYTES,
        "normalized_market_bytes": MAX_NORMALIZED_SESSION_BYTES,
        "metadata_copy_bytes": 16 * 1024 * 1024,
        "official_outcome_raw_bytes": MAX_OUTCOME_RAW_BYTES,
        "official_outcome_normalized_bytes": MAX_OUTCOME_NORMALIZED_BYTES,
        "manifests_and_receipts_bytes": MAX_MANIFEST_AND_RECEIPT_BYTES,
        "fixed_session_overhead_bytes": 32 * 1024 * 1024,
    }
    for category_id, cap in caps.items():
        ledger.admit(
            category_id,
            cap,
            terminal=category_id == "manifests_and_receipts_bytes",
        )
    assert ledger.validate() == MAX_OPPORTUNITY_RETAINED_BYTES
    assert ledger.retained_bytes == 1_136 * 1024 * 1024
    assert ledger.propose("raw_market_bytes", 1).decision == "REJECT"


def test_profile_ledger_enforces_instrument_and_channel_counts():
    ledger = S2ProfileCapLedger()
    ledger.admit("instrument_count", 15)
    ledger.admit("channel_count", MAX_CHANNELS)
    assert ledger.propose("instrument_count", 1).decision == "REJECT"
    assert ledger.propose("channel_count", 1).decision == "REJECT"


def test_index_channel_is_only_btc_usdc():
    profile = _profile()
    assert "deribit_price_index.btc_usdc" in profile.prearm_channels
    assert not any(channel.rsplit(".", 1)[-1] == "btc_usd" for channel in profile.prearm_channels)


def test_private_account_order_and_position_channels_are_rejected():
    for channel in (
        "user.portfolio.BTC_USDC",
        "private/get_positions",
        "orders.BTC_USDC",
        "positions.BTC_USDC",
    ):
        assert not is_allowlisted_public_channel(channel)


def test_profile_has_no_order_trial_oos_or_live_authority():
    profile = _profile()
    assert profile.capture_launch_authorized is False
    assert profile.trial_registration_enabled is False
    assert profile.oos_access_enabled is False
    assert profile.order_authority_enabled is False
    assert profile.live_enabled is False


def test_profile_does_not_launch_or_claim_readiness():
    profile = _profile()
    assert profile.profile_id == S2_CAPTURE_PROFILE_ID
    assert profile.status is ProfileState.PROFILE_READY
    assert profile.ready is True
    assert profile.capture_launch_authorized is False


def test_prearm_readiness_is_explicit_and_bounded_timeout_is_not_invented():
    profile = _profile()
    assert len(profile.prearm_readiness_rule) == 4
    assert profile.prearm_timeout_seconds is None
    assert ProfileState.SOURCE_CAPABILITY_UNKNOWN not in profile.validation_states
    assert ProfileState.PROSPECTIVE_OUTCOME_INGESTION_GAP not in profile.validation_states


def test_heavy_workload_concurrency_is_one():
    profile = _profile()
    assert profile.heavy_workload is True
    assert profile.max_heavy_concurrency == 1
    assert profile.max_concurrent_public_subscriptions == 1


def test_discovery_requires_open_active_metadata_and_exact_product_scope():
    closed = _option(100_000, "call", active=False)
    profile = _profile(
        options=tuple(
            item
            for item in _options()
            if not (item.option_type == "call" and item.strike_usdc_per_btc == D("100000"))
        )
        + (closed,)
    )
    assert D("100000") not in profile.candidate_strikes_usdc_per_btc
    assert closed.instrument_id not in profile.prearm_option_ids


def test_duplicate_same_side_metadata_fails_closed():
    options = _options(strikes=(100_000,))
    with pytest.raises(CaptureProfileError) as caught:
        _profile(options=options + (options[0],))
    assert caught.value.state is ProfileState.INVALID_DISCOVERY


def test_cutoff_book_source_session_is_consistent_across_entry_inputs():
    profile = _profile()
    books = {
        item.instrument_id: _book(item.instrument_id, session="other-session")
        for item in profile.candidate_options
    }
    with pytest.raises(CaptureProfileError) as caught:
        _selected(profile, option_books=books)
    assert caught.value.state is ProfileState.INSUFFICIENT_EXECUTION_EVIDENCE


def test_future_book_must_be_matching_expiry_and_fresh():
    profile = _profile()
    future_book = _book(FUTURE_ID, expiry=datetime(2026, 10, 9, 8, 0, tzinfo=UTC))
    with pytest.raises(CaptureProfileError) as caught:
        _selected(profile, future_book=future_book)
    assert caught.value.state is ProfileState.INSUFFICIENT_EXECUTION_EVIDENCE
