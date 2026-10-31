from __future__ import annotations

import json
from collections.abc import Sequence
from decimal import Decimal

import pytest

from ov1.market.data import is_allowlisted_public_channel
from ov1.market.ungrouped_options_book import (
    OfflineOptionsProfile,
    PipelineTimes,
    ReducerCaps,
    UngroupedBookError,
    UngroupedOptionsBookReducer,
)

INSTRUMENT = "BTC_USDC-30OCT26-100000-C"


def _profile() -> OfflineOptionsProfile:
    return OfflineOptionsProfile(INSTRUMENT)


def _times(source_ms: int, *, received_offset: int = 1, durable_offset: int = 3) -> PipelineTimes:
    return PipelineTimes(
        received_at_ms=source_ms + received_offset,
        ingested_at_ms=source_ms + received_offset + 1,
        durable_write_at_ms=source_ms + durable_offset,
        available_at_ms=source_ms + received_offset + 2,
    )


def _envelope(
    *,
    profile: OfflineOptionsProfile,
    message_type: str | None,
    change_id: int,
    timestamp: int,
    bids: Sequence[object],
    asks: Sequence[object],
    prev_change_id: int | None = None,
) -> bytes:
    data: dict[str, object] = {
        "instrument_name": profile.instrument_id,
        "change_id": change_id,
        "timestamp": timestamp,
        "bids": bids,
        "asks": asks,
    }
    if message_type is not None:
        data["type"] = message_type
    if prev_change_id is not None:
        data["prev_change_id"] = prev_change_id
    return json.dumps(
        {
            "jsonrpc": "2.0",
            "method": "subscription",
            "params": {"channel": profile.channel, "data": data},
        },
        separators=(",", ":"),
    ).encode("utf-8")


def _snapshot(
    profile: OfflineOptionsProfile, *, change_id: int = 200, timestamp: int = 1_000
) -> bytes:
    bids = [[price, 1] for price in range(120, 108, -1)]
    asks = [[price, 1] for price in range(130, 142)]
    return _envelope(
        profile=profile,
        message_type="snapshot",
        change_id=change_id,
        timestamp=timestamp,
        bids=bids,
        asks=asks,
    )


def _delta(
    profile: OfflineOptionsProfile,
    *,
    change_id: int = 250,
    prev_change_id: int = 200,
    timestamp: int = 1_010,
    bids: list[object] | None = None,
    asks: list[object] | None = None,
) -> bytes:
    return _envelope(
        profile=profile,
        message_type="change",
        change_id=change_id,
        prev_change_id=prev_change_id,
        timestamp=timestamp,
        bids=bids or [],
        asks=asks or [],
    )


def _reducer(
    profile: OfflineOptionsProfile | None = None, caps: ReducerCaps | None = None
) -> UngroupedOptionsBookReducer:
    result = UngroupedOptionsBookReducer(profile or _profile(), caps)
    result.begin_epoch("epoch-1")
    return result


def test_offline_profile_isolated_and_not_added_to_public_allowlist() -> None:
    profile = _profile()

    assert profile.channel == f"book.{INSTRUMENT}.100ms"
    assert profile.fixture_only is True
    assert profile.network_enabled is False
    assert profile.capture_enabled is False
    assert profile.production_allowlist_enabled is False
    assert profile.includes_future is False
    assert profile.complete_s2_profile is False
    assert not is_allowlisted_public_channel(profile.channel)
    with pytest.raises(ValueError, match="BTC_USDC option"):
        OfflineOptionsProfile("BTC_USDC-30OCT26")


def test_full_depth_snapshot_and_exact_predecessor_delta_reconstruct_book() -> None:
    profile = _profile()
    reducer = _reducer(profile)
    snapshot = _snapshot(profile)
    first = reducer.apply_raw(snapshot, _times(1_000))

    assert len(first.bids) == 12
    assert len(first.asks) == 12
    assert first.bids[0].price == Decimal("120")
    assert first.asks[0].price == Decimal("130")

    delta = _delta(
        profile,
        change_id=250,
        prev_change_id=200,
        bids=[["change", 120, 0.125], ["new", 108, 0.25], ["delete", 109, 0]],
        asks=[["new", 142, 0.5]],
    )
    final = reducer.apply_raw(delta, _times(1_010))

    assert final.change_id == 250  # Numeric adjacency is not inferred.
    assert len(final.bids) == 12
    assert len(final.asks) == 13
    assert final.bids[0] == type(final.bids[0])(Decimal("120"), Decimal("0.125"))
    assert all(level.price != Decimal("109") for level in final.bids)
    assert final.bids[-1].price == Decimal("108")
    assert final.asks[-1].price == Decimal("142")
    assert reducer.current_events[0].raw_payload == snapshot
    assert reducer.current_events[1].raw_payload == delta
    assert reducer.current_events[0].raw_sha256 is not None
    identity = reducer.replay_identity()
    assert identity.channel == profile.channel
    assert identity.event_change_ids == (200, 250)
    assert identity.event_prev_change_ids == (None, 200)
    assert identity.event_message_types == ("snapshot", "change")
    assert dict(identity.cap_configuration)["max_levels_per_side"] == 4_096


def test_delta_requires_exact_predecessor_and_failed_epoch_cannot_be_repaired() -> None:
    profile = _profile()
    reducer = _reducer(profile)
    committed = reducer.apply_raw(_snapshot(profile), _times(1_000))

    with pytest.raises(UngroupedBookError, match="PREDECESSOR_MISMATCH"):
        reducer.apply_raw(_delta(profile, change_id=251, prev_change_id=199), _times(1_010))

    assert reducer.status == "FAILED"
    assert reducer.failure_code == "PREDECESSOR_MISMATCH"
    assert reducer.book is None
    assert reducer.diagnostic_last_committed_book == committed
    with pytest.raises(UngroupedBookError, match="FAILED_EPOCH_TERMINAL"):
        reducer.apply_raw(_delta(profile, change_id=252, prev_change_id=200), _times(1_020))

    reducer.begin_epoch("epoch-2")
    recovered = reducer.apply_raw(_snapshot(profile, change_id=3, timestamp=1_030), _times(1_030))
    assert recovered.epoch_id == "epoch-2"
    assert recovered.change_id == 3
    assert [record.status for record in reducer.epoch_history] == ["FAILED", "HEALTHY"]
    assert reducer.epoch_history[0].failure_code == "PREDECESSOR_MISMATCH"


def test_snapshot_cannot_reseed_a_failed_epoch_and_reset_gets_a_new_identity() -> None:
    profile = _profile()
    reducer = _reducer(profile)
    reducer.apply_raw(_snapshot(profile), _times(1_000))
    with pytest.raises(UngroupedBookError, match="PREDECESSOR_MISMATCH"):
        reducer.apply_raw(_delta(profile, prev_change_id=199), _times(1_010))
    with pytest.raises(UngroupedBookError, match="FAILED_EPOCH_TERMINAL"):
        reducer.apply_raw(_snapshot(profile, change_id=300, timestamp=1_020), _times(1_020))

    reducer.begin_epoch("epoch-2")
    new_state = reducer.apply_raw(_snapshot(profile, change_id=1, timestamp=1_030), _times(1_030))
    assert new_state.epoch_id == "epoch-2"
    assert reducer.epoch_history[0].status == "FAILED"

    reducer.begin_epoch("epoch-3")
    assert reducer.epoch_history[1].status == "RESET"
    assert reducer.status == "AWAITING_SNAPSHOT"


def test_recovery_epoch_count_is_bounded() -> None:
    profile = _profile()
    caps = ReducerCaps(max_epochs=1)
    reducer = _reducer(profile, caps)

    with pytest.raises(UngroupedBookError, match="EPOCH_CAP"):
        reducer.begin_epoch("epoch-2")
    assert reducer.status == "FAILED"
    assert reducer.failure_code == "EPOCH_CAP"


@pytest.mark.parametrize("change_id", [200, 199])
def test_local_guard_rejects_duplicate_or_regressed_change_ids(change_id: int) -> None:
    profile = _profile()
    reducer = _reducer(profile)
    reducer.apply_raw(_snapshot(profile), _times(1_000))

    with pytest.raises(UngroupedBookError, match="NONINCREASING_CHANGE_ID"):
        reducer.apply_raw(
            _delta(profile, change_id=change_id, prev_change_id=200),
            _times(1_010),
        )

    assert reducer.status == "FAILED"


def test_delta_actions_are_atomic_and_repeated_targets_follow_staged_preconditions() -> None:
    profile = _profile()
    reducer = _reducer(profile)
    committed = reducer.apply_raw(_snapshot(profile), _times(1_000))

    with pytest.raises(UngroupedBookError, match="CHANGE_LEVEL_ABSENT"):
        reducer.apply_raw(
            _delta(
                profile,
                bids=[["change", 120, 2], ["change", 999, 3]],
            ),
            _times(1_010),
        )
    assert reducer.diagnostic_last_committed_book == committed
    assert reducer.book is None

    repeated = _reducer(profile)
    repeated.apply_raw(_snapshot(profile), _times(1_000))
    valid = repeated.apply_raw(
        _delta(
            profile,
            bids=[["new", 108, 1], ["change", 108, 2], ["delete", 108, 0]],
        ),
        _times(1_010),
    )
    assert all(level.price != Decimal("108") for level in valid.bids)


@pytest.mark.parametrize(
    ("bids", "asks", "code"),
    [
        ([[120, 1], [120, 2]], [[130, 1]], "DUPLICATE_SNAPSHOT_PRICE"),
        ([[119, 1], [120, 1]], [[130, 1]], "SNAPSHOT_ORDER_INVALID"),
        ([[131, 1]], [[130, 1]], "CROSSED_BOOK"),
        ([[0, 1]], [[130, 1]], "NONPOSITIVE_LEVEL"),
        ([[120, 0]], [[130, 1]], "NONPOSITIVE_LEVEL"),
    ],
)
def test_malformed_or_locally_invalid_snapshots_fail_closed(
    bids: list[object], asks: list[object], code: str
) -> None:
    profile = _profile()
    reducer = _reducer(profile)
    raw = _envelope(
        profile=profile,
        message_type="snapshot",
        change_id=1,
        timestamp=1_000,
        bids=bids,
        asks=asks,
    )

    with pytest.raises(UngroupedBookError, match=code):
        reducer.apply_raw(raw, _times(1_000))
    assert reducer.status == "FAILED"
    assert reducer.book is None
    assert reducer.current_events[0].raw_payload == raw


def test_action_preconditions_unknown_action_and_crossed_result_fail() -> None:
    profile = _profile()
    for action, price, amount, code in [
        ("new", 120, 1, "NEW_LEVEL_EXISTS"),
        ("change", 999, 1, "CHANGE_LEVEL_ABSENT"),
        ("delete", 999, 0, "DELETE_LEVEL_ABSENT"),
        ("replace", 111, 1, "UNKNOWN_ACTION"),
    ]:
        reducer = _reducer(profile)
        reducer.apply_raw(_snapshot(profile), _times(1_000))
        with pytest.raises(UngroupedBookError, match=code):
            reducer.apply_raw(
                _delta(profile, bids=[[action, price, amount]]),
                _times(1_010),
            )

    crossed = _reducer(profile)
    crossed.apply_raw(_snapshot(profile), _times(1_000))
    with pytest.raises(UngroupedBookError, match="CROSSED_BOOK"):
        crossed.apply_raw(
            _delta(profile, bids=[["new", 131, 1]]),
            _times(1_010),
        )

    malformed = _reducer(profile)
    malformed.apply_raw(_snapshot(profile), _times(1_000))
    with pytest.raises(UngroupedBookError, match="UNKNOWN_ACTION"):
        malformed.apply_raw(
            _delta(profile, bids=[[[], 111, 1]]),
            _times(1_010),
        )


def test_snapshot_over_local_depth_cap_fails_without_truncation() -> None:
    profile = _profile()
    caps = ReducerCaps(
        max_levels_per_side=10,
        max_aggregate_levels=20,
        max_staged_levels=40,
    )
    reducer = _reducer(profile, caps)
    over_side = _envelope(
        profile=profile,
        message_type="snapshot",
        change_id=200,
        timestamp=1_000,
        bids=[[price, 1] for price in range(120, 108, -1)],
        asks=[],
    )

    with pytest.raises(UngroupedBookError, match="SIDE_LEVEL_CAP"):
        reducer.apply_raw(over_side, _times(1_000))

    assert reducer.book is None
    assert reducer.current_events[0].retained is True
    assert len(reducer.current_events[0].raw_payload or b"") > 0


def test_action_and_numeric_caps_are_fail_closed() -> None:
    profile = _profile()
    caps = ReducerCaps(max_actions_per_message=1)
    reducer = _reducer(profile, caps)
    reducer.apply_raw(_snapshot(profile), _times(1_000))
    with pytest.raises(UngroupedBookError, match="ACTION_CAP"):
        reducer.apply_raw(
            _delta(profile, bids=[["change", 120, 1], ["change", 119, 1]]),
            _times(1_010),
        )

    numeric = _reducer(profile)
    too_large_exponent = (
        _snapshot(profile).decode("utf-8").replace("[120,1]", "[120,1e101]", 1).encode()
    )
    with pytest.raises(UngroupedBookError, match="NUMERIC_EXPONENT_CAP"):
        numeric.apply_raw(too_large_exponent, _times(1_000))


def test_duplicate_json_keys_nonfinite_values_and_invalid_utf8_are_rejected() -> None:
    profile = _profile()
    raw = (
        _snapshot(profile)
        .decode("utf-8")
        .replace('"change_id":200', '"change_id":200,"change_id":201')
    )
    reducer = _reducer(profile)
    with pytest.raises(UngroupedBookError, match="DUPLICATE_JSON_KEY"):
        reducer.apply_raw(raw.encode(), _times(1_000))

    nonfinite = _snapshot(profile).decode("utf-8").replace("[120,1]", "[120,NaN]", 1).encode()
    rejected = _reducer(profile)
    with pytest.raises(UngroupedBookError, match="NONFINITE_NUMBER"):
        rejected.apply_raw(nonfinite, _times(1_000))

    invalid_utf8 = _reducer(profile)
    with pytest.raises(UngroupedBookError, match="INVALID_UTF8"):
        invalid_utf8.apply_raw(b"\xff", _times(1_000))


def test_missing_or_noncausal_timestamps_are_unavailable() -> None:
    profile = _profile()
    missing = _snapshot(profile).decode("utf-8").replace('"timestamp":1000,', "")
    reducer = _reducer(profile)
    with pytest.raises(UngroupedBookError, match="MISSING_SOURCE_TIME"):
        reducer.apply_raw(missing.encode(), _times(1_000))

    noncausal = _reducer(profile)
    with pytest.raises(UngroupedBookError, match="NONCAUSAL_TIMESTAMP"):
        noncausal.apply_raw(
            _snapshot(profile),
            PipelineTimes(999, 1_002, 1_003, 1_004),
        )

    missing_local = _reducer(profile)
    with pytest.raises(UngroupedBookError, match="MISSING_LOCAL_TIME"):
        missing_local.apply_raw(
            _snapshot(profile),
            PipelineTimes(1_001, 1_002, None, 1_004),
        )


def test_cutoff_freshness_is_strict_and_terminal_completeness_stays_unknown() -> None:
    profile = _profile()
    fresh = _reducer(profile)
    fresh.apply_raw(_snapshot(profile), _times(1_000))
    assessment = fresh.finalize_cutoff(1_100)
    assert assessment.local_checks_passed is True
    assert assessment.terminal_completeness == "UNKNOWN"
    assert assessment.strategy_eligible is False
    assert assessment.reason == "TERMINAL_COMPLETENESS_UNKNOWN"

    stale = _reducer(profile)
    stale.apply_raw(_snapshot(profile), _times(1_000))
    stale_assessment = stale.finalize_cutoff(1_101)
    assert stale_assessment.local_checks_passed is False
    assert stale_assessment.terminal_completeness == "UNKNOWN"
    assert stale_assessment.strategy_eligible is False
    assert stale.status == "FAILED"
    assert stale.failure_code == "STALE_AT_CUTOFF"


def test_cutoff_is_immutable_and_later_arrival_cannot_repair_it() -> None:
    profile = _profile()
    reducer = _reducer(profile)
    state = reducer.apply_raw(_snapshot(profile), _times(1_000))
    result = reducer.finalize_cutoff(1_100)
    assert result.local_checks_passed is True

    with pytest.raises(UngroupedBookError, match="POST_CUTOFF_REPAIR"):
        reducer.apply_raw(_delta(profile, timestamp=1_050), _times(1_010))
    assert reducer.status == "FAILED"
    assert reducer.book is None
    assert reducer.diagnostic_last_committed_book == state
    assert len(reducer.current_events) == 2
    assert reducer.current_events[-1].raw_payload is not None
    assert reducer.failure_code == "POST_CUTOFF_REPAIR"


def test_post_cutoff_data_already_present_at_finalization_is_ineligible() -> None:
    profile = _profile()
    reducer = _reducer(profile)
    reducer.apply_raw(_snapshot(profile, timestamp=1_100), _times(1_100))

    assessment = reducer.finalize_cutoff(1_099)
    assert assessment.local_checks_passed is False
    assert assessment.reason == "POST_CUTOFF_INPUT"
    assert assessment.terminal_completeness == "UNKNOWN"
    assert assessment.strategy_eligible is False
    assert reducer.status == "FAILED"


def test_same_fixture_chain_has_identical_replay_identity_and_state() -> None:
    profile = _profile()
    reducer = _reducer(profile)
    reducer.apply_raw(_snapshot(profile), _times(1_000))
    reducer.apply_raw(_delta(profile, bids=[["change", 120, 0.125]]), _times(1_010))
    replayed = UngroupedOptionsBookReducer.replay_epoch(
        profile,
        "epoch-1",
        reducer.current_events,
    )

    assert replayed.book == reducer.book
    assert replayed.replay_identity() == reducer.replay_identity()
    assert replayed.replay_identity().event_count == 2
    assert replayed.replay_identity().event_hashes == tuple(
        event.raw_sha256 for event in reducer.current_events
    )
    different_caps = UngroupedOptionsBookReducer.replay_epoch(
        profile,
        "epoch-1",
        reducer.current_events,
        ReducerCaps(max_actions_per_message=9_999),
    )
    assert different_caps.book == reducer.book
    assert different_caps.replay_identity().replay_sha256 != reducer.replay_identity().replay_sha256


def test_nonimmutable_input_and_message_bytes_cap_fail_closed() -> None:
    profile = _profile()
    mutable = _reducer(profile)
    with pytest.raises(UngroupedBookError, match="RAW_INPUT_NOT_IMMUTABLE"):
        mutable.apply_raw(bytearray(_snapshot(profile)), _times(1_000))  # type: ignore[arg-type]

    caps = ReducerCaps(max_message_bytes=32)
    too_large = _reducer(profile, caps)
    with pytest.raises(UngroupedBookError, match="MESSAGE_BYTES_CAP"):
        too_large.apply_raw(_snapshot(profile), _times(1_000))
    evidence = too_large.current_events[0]
    assert evidence.retained is False
    assert evidence.raw_payload is None
    assert evidence.retention_failure == "MESSAGE_BYTES_CAP"
    assert too_large.failure_code == "MESSAGE_BYTES_CAP"


def test_cap_configuration_cannot_exceed_existing_or_prototype_ceilings() -> None:
    with pytest.raises(ValueError, match="cannot exceed"):
        ReducerCaps(max_message_bytes=4 * 1024 * 1024 + 1)
    with pytest.raises(ValueError, match="cannot exceed"):
        ReducerCaps(max_total_raw_bytes=512 * 1024 * 1024 + 1)
    with pytest.raises(ValueError, match="cannot exceed"):
        ReducerCaps(max_replay_records=50_001)
