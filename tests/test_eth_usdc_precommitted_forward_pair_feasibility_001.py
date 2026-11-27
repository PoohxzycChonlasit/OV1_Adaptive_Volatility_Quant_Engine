"""Synthetic causal tests for the separate precommitted v2 pair protocol."""

from __future__ import annotations

import inspect
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from ov1.market.deribit.eth_usdc_options import (
    TEMPORAL_QUALITY_UNKNOWN,
    TEMPORAL_QUALITY_UNQUALIFIED,
)
from ov1.market.deribit.eth_usdc_precommit import (
    EXPECTED_CHANNEL_COUNT,
    FORWARD_REFERENCE_BASIS,
    BookCheckpointEvidence,
    FutureTickerEvidence,
    IndexMinutePoint,
    IndexPreRollEvidence,
    PrecommitSchedule,
    PrecommitSelectionError,
    evaluate_fixed_horizon_endpoint,
    evaluate_precommit_at_t0,
    fixed_horizon_cutoff,
    select_precommitted_pair,
)
from ov1.market.deribit.public_capture import select_eth_usdc_recorder_pair

T0 = datetime(2026, 11, 12, 12, 0, tzinfo=UTC)
T0_MONOTONIC_NS = 50_000_000_000_000
BASE_EXPIRY = datetime(2027, 1, 5, 8, 0, tzinfo=UTC)
HASH_OPTIONS = "1" * 64
HASH_FUTURES = "2" * 64


def _schedule(t0: datetime = T0) -> PrecommitSchedule:
    return PrecommitSchedule(t0, T0_MONOTONIC_NS)


def _mono_at(schedule: PrecommitSchedule, at: datetime) -> int:
    return schedule.t0_monotonic_ns + int((at - schedule.t0_utc).total_seconds() * 1_000_000_000)


def _option_row(
    option_type: str,
    strike: int,
    instrument_id: int,
    expiry: datetime = BASE_EXPIRY,
) -> dict[str, object]:
    suffix = "C" if option_type == "call" else "P"
    return {
        "instrument_name": f"ETH_USDC-{expiry.strftime('%d%b%y').upper()}-{strike}-{suffix}",
        "instrument_id": instrument_id,
        "kind": "option",
        "instrument_type": "linear",
        "base_currency": "ETH",
        "quote_currency": "USDC",
        "counter_currency": "USDC",
        "settlement_currency": "USDC",
        "price_index": "eth_usdc",
        "state": "open",
        "is_active": True,
        "option_type": option_type,
        "strike": Decimal(str(strike)),
        "expiration_timestamp": int(expiry.timestamp() * 1_000),
        "contract_size": Decimal("1"),
        "min_trade_amount": Decimal("0.1"),
        "tick_size": Decimal("0.2"),
        "tick_size_steps": [],
        "taker_commission": Decimal("0.0003"),
    }


def _future_row(expiry: datetime) -> dict[str, object]:
    return {
        "instrument_name": f"ETH_USDC-{expiry.strftime('%d%b%y').upper()}",
        "kind": "future",
        "instrument_type": "linear",
        "base_currency": "ETH",
        "quote_currency": "USDC",
        "settlement_currency": "USDC",
        "price_index": "eth_usdc",
        "state": "open",
        "is_active": True,
        "expiration_timestamp": int(expiry.timestamp() * 1_000),
    }


def _pair_rows(
    strikes: tuple[int, ...] = (2400, 2800), expiry: datetime = BASE_EXPIRY
) -> list[dict[str, object]]:
    rows: list[dict[str, object]] = []
    instrument_id = 1
    for strike in strikes:
        rows.extend(
            (
                _option_row("call", strike, instrument_id, expiry),
                _option_row("put", strike, instrument_id + 1, expiry),
            )
        )
        instrument_id += 2
    return rows


def _future_ticker(
    schedule: PrecommitSchedule,
    expiry: datetime = BASE_EXPIRY,
    *,
    bid: Decimal = Decimal("2799"),
    ask: Decimal = Decimal("2801"),
    event_time: datetime | None = None,
    received_monotonic_ns: int | None = None,
    quality: str = TEMPORAL_QUALITY_UNQUALIFIED,
) -> FutureTickerEvidence:
    return FutureTickerEvidence(
        instrument_name=f"ETH_USDC-{expiry.strftime('%d%b%y').upper()}",
        best_bid=bid,
        best_ask=ask,
        venue_timestamp_ms=int(
            (event_time or (schedule.t_select_utc - timedelta(milliseconds=20))).timestamp() * 1_000
        ),
        received_monotonic_ns=(
            received_monotonic_ns
            if received_monotonic_ns is not None
            else schedule.t_select_monotonic_ns - 20_000_000
        ),
        source_payload_sha256="a" * 64,
        temporal_quality=quality,
    )


def _select(
    schedule: PrecommitSchedule | None = None,
    *,
    rows: list[dict[str, object]] | None = None,
    futures: list[dict[str, object]] | None = None,
    ticker: FutureTickerEvidence | None = None,
    option_complete: bool = True,
    future_complete: bool = True,
    option_available: int | None = None,
    future_available: int | None = None,
):
    active_schedule = schedule or _schedule()
    active_rows = rows if rows is not None else _pair_rows()
    expiry = BASE_EXPIRY
    active_futures = futures if futures is not None else [_future_row(expiry)]
    active_ticker = ticker if ticker is not None else _future_ticker(active_schedule, expiry)
    return select_precommitted_pair(
        active_rows,
        active_futures,
        active_ticker,
        active_schedule,
        option_catalog_sha256=HASH_OPTIONS,
        future_catalog_sha256=HASH_FUTURES,
        option_catalog_complete=option_complete,
        future_catalog_complete=future_complete,
        option_catalog_available_monotonic_ns=(
            option_available
            if option_available is not None
            else active_schedule.t_select_monotonic_ns - 1_000_000
        ),
        future_catalog_available_monotonic_ns=(
            future_available
            if future_available is not None
            else active_schedule.t_select_monotonic_ns - 1_000_000
        ),
        selection_asof_monotonic_ns=active_schedule.t_select_monotonic_ns,
        selection_started_at_utc=active_schedule.t_select_utc,
        selection_started_at_monotonic_ns=active_schedule.t_select_monotonic_ns,
    )


def _index_preroll(schedule: PrecommitSchedule) -> IndexPreRollEvidence:
    points = tuple(
        IndexMinutePoint(
            event_time_utc=schedule.t0_utc - timedelta(minutes=60 - index),
            received_monotonic_ns=_mono_at(
                schedule,
                schedule.t0_utc - timedelta(minutes=60 - index, milliseconds=50),
            ),
            value=Decimal("2800") + Decimal(index),
            source_payload_sha256=f"{index + 1:064x}",
            temporal_quality=TEMPORAL_QUALITY_UNQUALIFIED,
        )
        for index in range(61)
    )
    return IndexPreRollEvidence(
        started_monotonic_ns=schedule.t_select_monotonic_ns,
        minute_points=points,
    )


def _book(
    instrument_name: str,
    schedule: PrecommitSchedule,
    *,
    event_time: datetime | None = None,
    subscription_sent_monotonic_ns: int | None = None,
    snapshot_received_monotonic_ns: int | None = None,
    latest_received_monotonic_ns: int | None = None,
    epoch: str = "connection-001",
    sequence_contiguous: bool = True,
    gap_since_t_select: bool = False,
    quality: str = TEMPORAL_QUALITY_UNQUALIFIED,
) -> BookCheckpointEvidence:
    return BookCheckpointEvidence(
        instrument_name=instrument_name,
        connection_epoch_id=epoch,
        subscription_sent_monotonic_ns=(
            subscription_sent_monotonic_ns
            if subscription_sent_monotonic_ns is not None
            else schedule.t_select_monotonic_ns + 1
        ),
        snapshot_received_monotonic_ns=(
            snapshot_received_monotonic_ns
            if snapshot_received_monotonic_ns is not None
            else schedule.snapshot_deadline_monotonic_ns - 10
        ),
        latest_received_monotonic_ns=(
            latest_received_monotonic_ns
            if latest_received_monotonic_ns is not None
            else schedule.t0_monotonic_ns - 80_000_000
        ),
        snapshot_change_id=100,
        latest_change_id=105,
        sequence_contiguous=sequence_contiguous,
        gap_since_t_select=gap_since_t_select,
        venue_timestamp_ms=int(
            (event_time or (schedule.t0_utc - timedelta(milliseconds=30))).timestamp() * 1_000
        ),
        best_bid=Decimal("1.0"),
        best_ask=Decimal("1.2"),
        temporal_quality=quality,
        source_payload_sha256="b" * 64,
    )


def _assessment(schedule: PrecommitSchedule | None = None, **overrides: object):
    active_schedule = schedule or _schedule()
    selection = _select(active_schedule)
    call = _book(selection.call.instrument_name, active_schedule)
    put = _book(
        selection.put.instrument_name,
        active_schedule,
        event_time=active_schedule.t0_utc - timedelta(milliseconds=20),
    )
    preroll = _index_preroll(active_schedule)
    forward = _future_ticker(
        active_schedule,
        bid=Decimal("2999"),
        ask=Decimal("3001"),
        event_time=active_schedule.t0_utc - timedelta(milliseconds=10),
        received_monotonic_ns=active_schedule.t0_monotonic_ns - 50_000_000,
    )
    call = overrides.get("call_book", call)
    put = overrides.get("put_book", put)
    preroll = overrides.get("index_preroll", preroll)
    forward = overrides.get("t0_forward", forward)
    return selection, evaluate_precommit_at_t0(
        active_schedule,
        selection,
        call_book=call,  # type: ignore[arg-type]
        put_book=put,  # type: ignore[arg-type]
        index_preroll=preroll,  # type: ignore[arg-type]
        t0_forward=forward,  # type: ignore[arg-type]
    )


def test_forward_not_index_selects_frozen_pair_and_exact_six_channels() -> None:
    index_price = Decimal("2400")  # A deliberately disagreeing value is not a selector input.
    rows = _pair_rows()
    selection = _select(rows=rows)
    old_index_call, old_index_put = select_eth_usdc_recorder_pair(
        rows,
        {"index_price": index_price, "estimated_delivery_price": index_price},
        now_utc=_schedule().t_select_utc,
        duration_seconds=60 * 60,
    )

    assert index_price != selection.selection_forward_mid
    assert old_index_call.strike_usdc_per_eth == Decimal("2400")
    assert old_index_put.strike_usdc_per_eth == Decimal("2400")
    assert selection.call.strike_usdc_per_eth == Decimal("2800")
    assert selection.put.strike_usdc_per_eth == Decimal("2800")
    assert selection.selection_forward_basis == FORWARD_REFERENCE_BASIS
    assert selection.option_catalog_available_monotonic_ns <= selection.selection_asof_monotonic_ns
    assert selection.future_catalog_available_monotonic_ns <= selection.selection_asof_monotonic_ns
    assert selection.forward_received_monotonic_ns <= selection.selection_asof_monotonic_ns
    assert selection.forward_event_timestamp_ms <= int(
        selection.selection_asof_utc.timestamp() * 1_000
    )
    assert selection.selection_started_at_monotonic_ns == selection.selection_asof_monotonic_ns
    assert selection.selection_scheduling_lateness_ns == 0
    assert len(selection.channels) == EXPECTED_CHANNEL_COUNT == 6
    assert len(set(selection.channels)) == 6
    assert selection.temporal_quality == TEMPORAL_QUALITY_UNQUALIFIED
    assert selection.absolute_clock_bound == "UNKNOWN"
    assert selection.actionability == "ACTIONABILITY_BLOCKED"
    assert set(selection.channels) == {
        "deribit_price_index.eth_usdc",
        f"book.{selection.call.instrument_name}.100ms",
        f"book.{selection.put.instrument_name}.100ms",
        f"ticker.{selection.call.instrument_name}.100ms",
        f"ticker.{selection.put.instrument_name}.100ms",
        f"ticker.{selection.matching_future_name}.100ms",
    }
    assert "index" not in inspect.signature(select_precommitted_pair).parameters


def test_deterministic_earliest_expiry_then_lower_strike_log_tie() -> None:
    earlier = datetime(2026, 12, 1, 8, 0, tzinfo=UTC)
    later = datetime(2027, 1, 5, 8, 0, tzinfo=UTC)
    rows = [*_pair_rows((1000, 4000), earlier), *_pair_rows((2800,), later)]
    ticker = _future_ticker(_schedule(), earlier, bid=Decimal("1999"), ask=Decimal("2001"))
    selected = _select(rows=rows, futures=[_future_row(earlier), _future_row(later)], ticker=ticker)

    assert selected.call.expiry_utc == earlier
    assert selected.call.strike_usdc_per_eth == Decimal("1000")
    assert selected.put.instrument_name.endswith("-P")


def test_t0_expiry_eligibility_skips_under_61_minutes_and_friday() -> None:
    schedule = _schedule(datetime(2026, 11, 12, 7, 0, tzinfo=UTC))
    same_day_08 = datetime(2026, 11, 12, 8, 0, tzinfo=UTC)  # 60 minutes: ineligible.
    friday = datetime(2026, 11, 13, 8, 0, tzinfo=UTC)  # Excluded by frozen v1 rule.
    saturday = datetime(2026, 11, 14, 8, 0, tzinfo=UTC)
    rows = [
        *_pair_rows((2800,), same_day_08),
        *_pair_rows((2800,), friday),
        *_pair_rows((2600,), saturday),
    ]
    selected = _select(
        schedule,
        rows=rows,
        futures=[_future_row(same_day_08), _future_row(friday), _future_row(saturday)],
        ticker=_future_ticker(schedule, saturday, bid=Decimal("2599"), ask=Decimal("2601")),
    )

    assert selected.call.expiry_utc == saturday


def test_missing_exact_matching_future_abstains_without_later_expiry_fallback() -> None:
    later = datetime(2027, 2, 5, 8, 0, tzinfo=UTC)
    rows = [*_pair_rows((2800,), BASE_EXPIRY), *_pair_rows((2800,), later)]
    with pytest.raises(PrecommitSelectionError, match="MATCHING_EXPIRY_FUTURE_MISSING"):
        _select(rows=rows, futures=[_future_row(later)], ticker=_future_ticker(_schedule(), later))


def test_incomplete_candidate_catalog_abstains() -> None:
    with pytest.raises(PrecommitSelectionError, match="CATALOG_INCOMPLETE"):
        _select(option_complete=False)


def test_catalog_received_after_t_select_abstains() -> None:
    schedule = _schedule()
    with pytest.raises(PrecommitSelectionError, match="CATALOG_RECEIVED_AFTER_SELECTION"):
        _select(
            schedule,
            option_available=schedule.t_select_monotonic_ns + 1,
        )


def test_missing_forward_at_selection_abstains() -> None:
    schedule = _schedule()
    with pytest.raises(PrecommitSelectionError, match="FORWARD_UNAVAILABLE_AT_SELECTION"):
        select_precommitted_pair(
            _pair_rows(),
            [_future_row(BASE_EXPIRY)],
            None,
            schedule,
            option_catalog_sha256=HASH_OPTIONS,
            future_catalog_sha256=HASH_FUTURES,
            option_catalog_complete=True,
            future_catalog_complete=True,
            option_catalog_available_monotonic_ns=schedule.t_select_monotonic_ns - 1_000_000,
            future_catalog_available_monotonic_ns=schedule.t_select_monotonic_ns - 1_000_000,
            selection_asof_monotonic_ns=schedule.t_select_monotonic_ns,
            selection_started_at_utc=schedule.t_select_utc,
            selection_started_at_monotonic_ns=schedule.t_select_monotonic_ns,
        )


@pytest.mark.parametrize(
    ("ticker", "reason"),
    [
        (
            _future_ticker(
                _schedule(), received_monotonic_ns=_schedule().t_select_monotonic_ns + 1
            ),
            "FORWARD_RECEIVED_AFTER_SELECTION",
        ),
        (
            _future_ticker(
                _schedule(), event_time=_schedule().t_select_utc + timedelta(milliseconds=1)
            ),
            "FORWARD_EVENT_AFTER_SELECTION",
        ),
    ],
)
def test_future_after_t_select_is_rejected(ticker: FutureTickerEvidence, reason: str) -> None:
    with pytest.raises(PrecommitSelectionError, match=reason):
        _select(ticker=ticker)


def test_selection_must_use_exact_frozen_t_select_not_slid_cutoff() -> None:
    schedule = _schedule()
    with pytest.raises(PrecommitSelectionError, match="SELECTION_CUTOFF_MISMATCH"):
        select_precommitted_pair(
            _pair_rows(),
            [_future_row(BASE_EXPIRY)],
            _future_ticker(schedule),
            schedule,
            option_catalog_sha256=HASH_OPTIONS,
            future_catalog_sha256=HASH_FUTURES,
            option_catalog_complete=True,
            future_catalog_complete=True,
            option_catalog_available_monotonic_ns=schedule.t_select_monotonic_ns - 1_000_000,
            future_catalog_available_monotonic_ns=schedule.t_select_monotonic_ns - 1_000_000,
            selection_asof_monotonic_ns=schedule.t_select_monotonic_ns + 1,
            selection_started_at_utc=schedule.t_select_utc,
            selection_started_at_monotonic_ns=schedule.t_select_monotonic_ns,
        )


def test_future_quality_unknown_fails_closed_but_absolute_bound_stays_unknown() -> None:
    schedule = _schedule()
    with pytest.raises(PrecommitSelectionError, match="FORWARD_QUALITY_UNKNOWN"):
        _select(ticker=_future_ticker(schedule, quality=TEMPORAL_QUALITY_UNKNOWN))


def test_complete_t0_inputs_are_diagnostic_only_and_never_strict_or_actionable() -> None:
    selection, assessment = _assessment()

    assert assessment.status == "UNQUALIFIED_DIAGNOSTIC_ONLY"
    assert assessment.research_diagnostic_usable is True
    assert assessment.strict_research_admitted is False
    assert assessment.trading_actionable is False
    assert assessment.actionability == "ACTIONABILITY_BLOCKED"
    assert len(assessment.source_payload_sha256s) == 64
    assert all(len(source_hash) == 64 for source_hash in assessment.source_payload_sha256s)
    assert assessment.absolute_clock_bound == "UNKNOWN"
    assert assessment.raw_preservation_verified_by_component is False
    assert assessment.strategy_evaluations == 0
    assert assessment.paper_orders == 0
    assert assessment.exchange_orders == 0
    assert assessment.fills == 0
    assert "CLOCK_DRIFT_BOUND_UNKNOWN" in assessment.reasons
    assert assessment.call_instrument_name == selection.call.instrument_name
    assert assessment.put_instrument_name == selection.put.instrument_name


def test_snapshot_priming_deadline_is_t0_minus_61_minutes() -> None:
    schedule = _schedule()
    selection = _select(schedule)
    late_call = _book(
        selection.call.instrument_name,
        schedule,
        subscription_sent_monotonic_ns=schedule.snapshot_deadline_monotonic_ns + 1,
        snapshot_received_monotonic_ns=schedule.snapshot_deadline_monotonic_ns + 1,
    )
    _, assessment = _assessment(schedule, call_book=late_call)

    assert assessment.status == "ABSTAIN"
    assert "BOOK_SNAPSHOT_AFTER_PRIMING_DEADLINE" in assessment.reasons
    assert assessment.call_instrument_name == selection.call.instrument_name


def test_pair_subscription_must_start_after_precommit_and_before_priming_deadline() -> None:
    schedule = _schedule()
    selection = _select(schedule)
    late_subscription = _book(
        selection.call.instrument_name,
        schedule,
        subscription_sent_monotonic_ns=schedule.snapshot_deadline_monotonic_ns + 1,
        snapshot_received_monotonic_ns=schedule.snapshot_deadline_monotonic_ns + 2,
    )
    _, assessment = _assessment(schedule, call_book=late_subscription)

    assert "BOOK_SUBSCRIPTION_AFTER_PRIMING_DEADLINE" in assessment.reasons
    assert "BOOK_SNAPSHOT_AFTER_PRIMING_DEADLINE" in assessment.reasons
    assert assessment.research_diagnostic_usable is False


def test_missing_or_incomplete_index_preroll_abstains() -> None:
    schedule = _schedule()
    selection = _select(schedule)
    short_preroll = IndexPreRollEvidence(
        started_monotonic_ns=schedule.t_select_monotonic_ns,
        minute_points=_index_preroll(schedule).minute_points[:-1],
    )
    _, assessment = _assessment(schedule, index_preroll=short_preroll)

    assert assessment.status == "ABSTAIN"
    assert "INDEX_PREROLL_REQUIRES_61_MINUTE_POINTS" in assessment.reasons
    assert assessment.call_instrument_name == selection.call.instrument_name


def test_late_index_preroll_start_abstains() -> None:
    schedule = _schedule()
    late_preroll = IndexPreRollEvidence(
        started_monotonic_ns=schedule.snapshot_deadline_monotonic_ns + 1,
        minute_points=_index_preroll(schedule).minute_points,
    )
    _, assessment = _assessment(schedule, index_preroll=late_preroll)

    assert "INDEX_PREROLL_STARTED_LATE" in assessment.reasons
    assert assessment.research_diagnostic_usable is False


def test_index_event_after_t0_is_not_backfilled_into_preroll() -> None:
    schedule = _schedule()
    points = list(_index_preroll(schedule).minute_points)
    points[-1] = IndexMinutePoint(
        event_time_utc=schedule.t0_utc + timedelta(milliseconds=1),
        received_monotonic_ns=schedule.t0_monotonic_ns - 1,
        value=Decimal("3000"),
        source_payload_sha256="d" * 64,
        temporal_quality=TEMPORAL_QUALITY_UNQUALIFIED,
    )
    lookahead_preroll = IndexPreRollEvidence(
        started_monotonic_ns=schedule.t_select_monotonic_ns,
        minute_points=tuple(points),
    )
    _, assessment = _assessment(schedule, index_preroll=lookahead_preroll)

    assert "INDEX_PREROLL_EVENT_AFTER_T0" in assessment.reasons
    assert assessment.research_diagnostic_usable is False


def test_reconnect_or_sequence_gap_invalidates_t0_observation() -> None:
    schedule = _schedule()
    selection = _select(schedule)
    call_with_gap = _book(
        selection.call.instrument_name,
        schedule,
        gap_since_t_select=True,
    )
    put_with_gap = _book(
        selection.put.instrument_name,
        schedule,
        sequence_contiguous=False,
    )
    _, assessment = _assessment(schedule, call_book=call_with_gap, put_book=put_with_gap)

    assert "CONNECTION_GAP_SINCE_SELECTION" in assessment.reasons
    assert "BOOK_SEQUENCE_GAP" in assessment.reasons
    assert assessment.research_diagnostic_usable is False


def test_unknown_quality_is_not_promoted_during_cutoff_evaluation() -> None:
    schedule = _schedule()
    selection = _select(schedule)
    unknown_call = _book(
        selection.call.instrument_name,
        schedule,
        quality=TEMPORAL_QUALITY_UNKNOWN,
    )
    _, assessment = _assessment(schedule, call_book=unknown_call)

    assert "BOOK_QUALITY_UNKNOWN" in assessment.reasons
    assert assessment.strict_research_admitted is False
    assert assessment.trading_actionable is False


def test_call_put_epoch_mismatch_abstains() -> None:
    schedule = _schedule()
    selection = _select(schedule)
    other_epoch_put = _book(selection.put.instrument_name, schedule, epoch="connection-002")
    _, assessment = _assessment(schedule, put_book=other_epoch_put)

    assert "CALL_PUT_EPOCH_MISMATCH" in assessment.reasons
    assert assessment.research_diagnostic_usable is False


def test_timestamp_skew_above_frozen_100ms_gate_abstains() -> None:
    schedule = _schedule()
    selection = _select(schedule)
    skewed_put = _book(
        selection.put.instrument_name,
        schedule,
        event_time=schedule.t0_utc - timedelta(milliseconds=101),
    )
    _, assessment = _assessment(schedule, put_book=skewed_put)

    assert "EVENT_SKEW_GT_100MS" in assessment.reasons
    assert assessment.research_diagnostic_usable is False
    assert assessment.strict_research_admitted is False


def test_local_receive_skew_above_frozen_2000ms_gate_abstains() -> None:
    schedule = _schedule()
    selection = _select(schedule)
    late_call = _book(
        selection.call.instrument_name,
        schedule,
        latest_received_monotonic_ns=schedule.t0_monotonic_ns - 3_000_000_000,
    )
    _, assessment = _assessment(schedule, call_book=late_call)

    assert "LOCAL_RECEIVE_SKEW_GT_2000MS" in assessment.reasons
    assert assessment.research_diagnostic_usable is False


def test_future_venue_event_after_t0_is_never_used_for_t0() -> None:
    schedule = _schedule()
    after_cutoff = _future_ticker(
        schedule,
        event_time=schedule.t0_utc + timedelta(milliseconds=1),
        received_monotonic_ns=schedule.t0_monotonic_ns - 50_000_000,
    )
    _, assessment = _assessment(schedule, t0_forward=after_cutoff)

    assert "T0_FORWARD_EVENT_AFTER_CUTOFF" in assessment.reasons
    assert assessment.research_diagnostic_usable is False


def test_quality_levels_and_trading_counters_remain_separate() -> None:
    _, assessment = _assessment()

    assert assessment.raw_preservation_verified_by_component is False
    assert assessment.research_diagnostic_usable is True
    assert assessment.strict_research_admitted is False
    assert assessment.trading_actionable is False
    assert assessment.strategy_evaluations == 0
    assert assessment.paper_orders == 0
    assert assessment.exchange_orders == 0
    assert assessment.fills == 0


def test_t0_moneyness_drift_is_reported_without_pair_replacement() -> None:
    selection, assessment = _assessment()

    assert selection.selection_forward_mid == Decimal("2800")
    assert assessment.t0_log_moneyness is not None
    assert assessment.log_moneyness_change is not None
    assert assessment.log_moneyness_change != 0
    assert assessment.call_instrument_name == selection.call.instrument_name
    assert assessment.put_instrument_name == selection.put.instrument_name


def test_t0_forward_late_or_from_different_expiry_abstains() -> None:
    schedule = _schedule()
    wrong_expiry = datetime(2027, 2, 5, 8, 0, tzinfo=UTC)
    late = _future_ticker(
        schedule,
        received_monotonic_ns=schedule.t0_monotonic_ns + 1,
    )
    _, late_assessment = _assessment(schedule, t0_forward=late)
    assert "T0_FORWARD_RECEIVED_AFTER_CUTOFF" in late_assessment.reasons

    mismatched = _future_ticker(schedule, wrong_expiry)
    _, mismatch_assessment = _assessment(schedule, t0_forward=mismatched)
    assert "T0_FUTURE_IDENTITY_MISMATCH" in mismatch_assessment.reasons


def test_missing_t0_forward_abstains_without_reselection() -> None:
    schedule = _schedule()
    selection, assessment = _assessment(schedule, t0_forward=None)

    assert assessment.status == "ABSTAIN"
    assert "T0_FORWARD_MISSING" in assessment.reasons
    assert assessment.call_instrument_name == selection.call.instrument_name
    assert assessment.put_instrument_name == selection.put.instrument_name
    assert assessment.trading_actionable is False


def test_fixed_horizon_is_exactly_60_minutes_and_cannot_slide() -> None:
    schedule = _schedule()
    cutoff_utc, cutoff_monotonic_ns = fixed_horizon_cutoff(schedule)

    assert cutoff_utc == T0 + timedelta(minutes=60)
    assert cutoff_monotonic_ns == T0_MONOTONIC_NS + 60 * 60 * 1_000_000_000


def test_fixed_horizon_endpoint_uses_same_pair_and_epoch_without_actionability() -> None:
    schedule = _schedule()
    selection, t0_assessment = _assessment(schedule)
    endpoint_utc, endpoint_monotonic_ns = fixed_horizon_cutoff(schedule)
    call = _book(
        selection.call.instrument_name,
        schedule,
        event_time=endpoint_utc - timedelta(milliseconds=30),
        latest_received_monotonic_ns=endpoint_monotonic_ns - 50_000_000,
    )
    put = _book(
        selection.put.instrument_name,
        schedule,
        event_time=endpoint_utc - timedelta(milliseconds=20),
        latest_received_monotonic_ns=endpoint_monotonic_ns - 40_000_000,
    )
    endpoint = evaluate_fixed_horizon_endpoint(
        schedule,
        selection,
        t0_assessment=t0_assessment,
        call_book=call,
        put_book=put,
    )

    assert endpoint.cutoff_utc == T0 + timedelta(minutes=60)
    assert endpoint.status == "UNQUALIFIED_DIAGNOSTIC_ONLY"
    assert endpoint.call_instrument_name == selection.call.instrument_name
    assert endpoint.put_instrument_name == selection.put.instrument_name
    assert endpoint.strict_research_admitted is False
    assert endpoint.trading_actionable is False
    assert endpoint.actionability == "ACTIONABILITY_BLOCKED"


def test_fixed_horizon_endpoint_rejects_late_state_and_never_extends_cutoff() -> None:
    schedule = _schedule()
    selection, t0_assessment = _assessment(schedule)
    endpoint_utc, endpoint_monotonic_ns = fixed_horizon_cutoff(schedule)
    late_call = _book(
        selection.call.instrument_name,
        schedule,
        event_time=endpoint_utc + timedelta(milliseconds=1),
        latest_received_monotonic_ns=endpoint_monotonic_ns + 1,
    )
    put = _book(
        selection.put.instrument_name,
        schedule,
        event_time=endpoint_utc - timedelta(milliseconds=20),
        latest_received_monotonic_ns=endpoint_monotonic_ns - 40_000_000,
    )
    endpoint = evaluate_fixed_horizon_endpoint(
        schedule,
        selection,
        t0_assessment=t0_assessment,
        call_book=late_call,
        put_book=put,
    )

    assert endpoint.status == "ABSTAIN"
    assert "EXIT_STATE_RECEIVED_AFTER_FIXED_CUTOFF" in endpoint.reasons
    assert "EXIT_EVENT_AFTER_FIXED_CUTOFF" in endpoint.reasons
