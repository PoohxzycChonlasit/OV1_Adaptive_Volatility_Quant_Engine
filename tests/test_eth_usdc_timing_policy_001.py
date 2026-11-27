from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from ov1.accounting.paper_ledger import PaperJournal
from ov1.config.settings import Settings
from ov1.execution.paper import (
    CONTROLLED_SYNTHETIC_FIXTURE_LABEL,
    REAL_PUBLIC_MARKET_OBSERVATION_LABEL,
)
from ov1.market.deribit.eth_usdc_options_stream import (
    ACTIONABLE_VERIFIED,
    ACTIONABILITY_BLOCKED,
    OBSERVED_UNQUALIFIED,
    TEMPORAL_QUALITY_EVENT_ORDERED,
    TEMPORAL_QUALITY_SINGLE_POINT,
    TEMPORAL_QUALITY_UNQUALIFIED,
    TEMPORAL_QUALITY_UNKNOWN,
)
from ov1.runtime.store import RuntimeStore, RuntimeStoreError
from ov1.runtime.supervisor import (
    PUBLIC_BOOK_STREAM_RUNTIME,
    RuntimeOperationError,
    RuntimeSupervisor,
)

INSTRUMENT_NAME = "ETH_USDC-11NOV26-2240-C"
SOURCE_IDENTITY = "a" * 64
SESSION_ID = "timing-policy-observation-only"


def _runtime(database: Path) -> RuntimeSupervisor:
    return RuntimeSupervisor(
        RuntimeStore(database),
        settings=Settings.for_no_order_runtime(),
        market_data_source=PUBLIC_BOOK_STREAM_RUNTIME,
        market_data_source_identity=SOURCE_IDENTITY,
    )


def _journal(database: Path) -> PaperJournal:
    return PaperJournal(
        database,
        session_id=SESSION_ID,
        fixture_id="timing-policy-fixture",
        starting_cash=Decimal("100"),
        session_provenance_label=REAL_PUBLIC_MARKET_OBSERVATION_LABEL,
    )


def _frame(
    *,
    kind: str,
    change_id: int,
    previous_change_id: int | None,
    frame_hash: str,
    offset_ms: int,
    reason: str,
    provenance: str = REAL_PUBLIC_MARKET_OBSERVATION_LABEL,
    temporal_quality: str | None = None,
    temporal_quality_reason_code: str | None = None,
    temporal_quality_trigger_payload_sha256: str | None = None,
    record_sequence: int | None = None,
    connection_id: str = "connection-001",
    observation_epoch_id: str = "epoch-001",
    reconnect_gap_class: str | None = None,
) -> dict[str, object]:
    base = datetime(2026, 11, 10, 8, 0, tzinfo=UTC) + timedelta(milliseconds=offset_ms)
    return {
        "session_id": SESSION_ID,
        "instrument_name": INSTRUMENT_NAME,
        "frame_kind": kind,
        "change_id": change_id,
        "prev_change_id": previous_change_id,
        "record_sequence": record_sequence if record_sequence is not None else change_id - 99,
        "connection_id": connection_id,
        "observation_epoch_id": observation_epoch_id,
        "reconnect_gap_class": reconnect_gap_class,
        "frame_sha256": frame_hash,
        "market_source_identity": SOURCE_IDENTITY,
        "venue_timestamp_utc": base,
        "received_at_utc": base + timedelta(milliseconds=5),
        "processed_at_utc": base + timedelta(milliseconds=7),
        "reason_code": reason,
        "temporal_quality": temporal_quality or (
            TEMPORAL_QUALITY_SINGLE_POINT if kind == "book_snapshot" else TEMPORAL_QUALITY_EVENT_ORDERED
        ),
        "temporal_quality_reason_code": temporal_quality_reason_code,
        "temporal_quality_trigger_payload_sha256": temporal_quality_trigger_payload_sha256,
        "observation_provenance": provenance,
        "experiment_purpose": "ENGINEERING_RUNTIME_ONLY",
    }


def _paper_state_is_flat(journal: PaperJournal) -> None:
    state = journal.state()
    assert state.initial_cash == state.cash_balance == Decimal("100")
    assert state.position_quantity == state.cost_basis == state.realized_pnl == Decimal(0)
    assert state.fees_paid == state.reserved_cash_usdc == Decimal(0)
    assert state.aggregate_risk_exposure_usdc == Decimal(0)
    assert state.open_paper_orders == ()
    assert [event.event_type for event in journal.events()] == ["SESSION_OPENED"]


def test_unqualified_public_frames_are_durable_observations_only_and_idempotent(
    tmp_path: Path,
) -> None:
    runtime_db = tmp_path / "runtime.sqlite3"
    journal = _journal(tmp_path / "paper.sqlite3")
    supervisor = _runtime(runtime_db)
    supervisor.start()

    snapshot = _frame(
        kind="book_snapshot",
        change_id=100,
        previous_change_id=None,
        frame_hash="b" * 64,
        offset_ms=0,
        reason="SNAPSHOT_PRIMING_ONLY",
    )
    assert supervisor.record_unqualified_public_book_observation(
        journal=journal, **snapshot
    ) == OBSERVED_UNQUALIFIED

    update = _frame(
        kind="book_change",
        change_id=101,
        previous_change_id=100,
        frame_hash="c" * 64,
        offset_ms=100,
        reason="CLOCK_DRIFT_BOUND_UNKNOWN",
    )
    assert supervisor.record_unqualified_public_book_observation(
        journal=journal, **update
    ) == OBSERVED_UNQUALIFIED
    count_before_duplicate = len(supervisor.store.recent_events(limit=200))
    assert supervisor.record_unqualified_public_book_observation(
        journal=journal, **update
    ) == "DUPLICATE_NOOP"
    assert len(supervisor.store.recent_events(limit=200)) == count_before_duplicate

    gap = _frame(
        kind="book_change",
        change_id=103,
        previous_change_id=102,
        frame_hash="d" * 64,
        offset_ms=200,
        reason="CLOCK_DRIFT_BOUND_UNKNOWN",
    )
    with pytest.raises(RuntimeOperationError, match="sequence gap"):
        supervisor.record_unqualified_public_book_observation(journal=journal, **gap)

    status = supervisor.status()
    assert status["market_data_status"] == OBSERVED_UNQUALIFIED
    assert status["last_observation_classification"] == OBSERVED_UNQUALIFIED
    assert status["last_actionability_classification"] == ACTIONABILITY_BLOCKED
    assert status["last_actionability_reason_code"] == "CLOCK_DRIFT_BOUND_UNKNOWN"
    assert status["last_decision"] == "NOT_EVALUATED"
    assert status["last_model_evaluation_utc"] is None
    observation_events = [
        event
        for event in supervisor.store.recent_events(limit=200)
        if event["kind"] == "PUBLIC_BOOK_OBSERVATION_UNQUALIFIED"
    ]
    assert len(observation_events) == 2
    persisted_payloads = [json.loads(event["message"]) for event in observation_events]
    assert all(
        item["actionability_classification"] == ACTIONABILITY_BLOCKED
        for item in persisted_payloads
    )
    assert all(
        item["observation_provenance"] == REAL_PUBLIC_MARKET_OBSERVATION_LABEL
        for item in persisted_payloads
    )
    assert all(
        item["experiment_purpose"] == "ENGINEERING_RUNTIME_ONLY"
        for item in persisted_payloads
    )
    _paper_state_is_flat(journal)

    supervisor.stop()
    recovered = _runtime(runtime_db)
    recovered.start()
    assert recovered.record_unqualified_public_book_observation(
        journal=journal, **update
    ) == "DUPLICATE_NOOP"
    assert recovered.status()["last_actionability_classification"] == ACTIONABILITY_BLOCKED
    _paper_state_is_flat(journal)
    recovered.stop()


def test_timestamp_quality_is_sticky_across_restart_and_new_epochs_stay_blocked(
    tmp_path: Path,
) -> None:
    runtime_db = tmp_path / "runtime.sqlite3"
    journal = _journal(tmp_path / "paper.sqlite3")
    supervisor = _runtime(runtime_db)
    supervisor.start()

    snapshot = _frame(
        kind="book_snapshot",
        change_id=300,
        previous_change_id=None,
        frame_hash="a" * 64,
        offset_ms=0,
        reason="SNAPSHOT_PRIMING_ONLY",
        record_sequence=10,
    )
    assert supervisor.record_unqualified_public_book_observation(
        journal=journal, **snapshot
    ) == OBSERVED_UNQUALIFIED

    regression = _frame(
        kind="book_change",
        change_id=301,
        previous_change_id=300,
        frame_hash="b" * 64,
        offset_ms=-10,
        reason="CLOCK_DRIFT_BOUND_UNKNOWN",
        temporal_quality=TEMPORAL_QUALITY_UNQUALIFIED,
        temporal_quality_reason_code="EVENT_TIMESTAMP_REGRESSION",
        temporal_quality_trigger_payload_sha256="b" * 64,
        record_sequence=11,
    )
    regression["received_at_utc"] = datetime(2026, 11, 10, 8, 0, 0, 20_000, tzinfo=UTC)
    regression["processed_at_utc"] = datetime(2026, 11, 10, 8, 0, 0, 22_000, tzinfo=UTC)
    assert supervisor.record_unqualified_public_book_observation(
        journal=journal, **regression
    ) == OBSERVED_UNQUALIFIED

    event = next(
        item
        for item in supervisor.store.recent_events(limit=200)
        if item["kind"] == "PUBLIC_BOOK_OBSERVATION_UNQUALIFIED"
        and json.loads(item["message"]).get("change_id") == 301
    )
    event_payload = json.loads(event["message"])
    assert event_payload["temporal_quality"] == TEMPORAL_QUALITY_UNQUALIFIED
    assert event_payload["temporal_quality_reason_code"] == "EVENT_TIMESTAMP_REGRESSION"
    assert event_payload["temporal_quality_trigger_payload_sha256"] == "b" * 64
    assert event_payload["frame_sha256"] == "b" * 64
    persisted_snapshot = RuntimeStore(runtime_db).load_snapshot()
    assert persisted_snapshot is not None
    assert persisted_snapshot["last_book_temporal_quality"] == TEMPORAL_QUALITY_UNQUALIFIED
    assert (
        persisted_snapshot["last_book_temporal_quality_reason_code"]
        == "EVENT_TIMESTAMP_REGRESSION"
    )
    assert persisted_snapshot["last_book_temporal_quality_trigger_payload_sha256"] == "b" * 64

    supervisor.stop()
    recovered = _runtime(runtime_db)
    recovered.start()
    assert recovered.status()["last_book_temporal_quality"] == TEMPORAL_QUALITY_UNQUALIFIED
    assert (
        recovered.status()["last_book_temporal_quality_reason_code"]
        == "EVENT_TIMESTAMP_REGRESSION"
    )
    assert recovered.status()["last_book_temporal_quality_trigger_payload_sha256"] == "b" * 64
    event_count_before_replay = len(recovered.store.recent_events(limit=200))
    assert recovered.record_unqualified_public_book_observation(
        journal=journal, **regression
    ) == "DUPLICATE_NOOP"
    assert len(recovered.store.recent_events(limit=200)) == event_count_before_replay

    sticky_descendant = _frame(
        kind="book_change",
        change_id=302,
        previous_change_id=301,
        frame_hash="c" * 64,
        offset_ms=50,
        reason="CLOCK_DRIFT_BOUND_UNKNOWN",
        temporal_quality=TEMPORAL_QUALITY_UNQUALIFIED,
        temporal_quality_reason_code="EVENT_TIMESTAMP_REGRESSION",
        temporal_quality_trigger_payload_sha256="b" * 64,
        record_sequence=12,
    )
    assert recovered.record_unqualified_public_book_observation(
        journal=journal, **sticky_descendant
    ) == OBSERVED_UNQUALIFIED

    promoted = _frame(
        kind="book_change",
        change_id=303,
        previous_change_id=302,
        frame_hash="d" * 64,
        offset_ms=60,
        reason="CLOCK_DRIFT_BOUND_UNKNOWN",
        temporal_quality=TEMPORAL_QUALITY_EVENT_ORDERED,
        record_sequence=13,
    )
    stored_event_count = len(recovered.store.recent_events(limit=200))
    with pytest.raises(RuntimeOperationError, match="cannot be promoted"):
        recovered.record_unqualified_public_book_observation(
            journal=journal, **promoted
        )
    assert len(recovered.store.recent_events(limit=200)) == stored_event_count

    new_epoch_snapshot = _frame(
        kind="book_snapshot",
        change_id=400,
        previous_change_id=None,
        frame_hash="e" * 64,
        offset_ms=500,
        reason="SNAPSHOT_PRIMING_ONLY",
        record_sequence=1,
        connection_id="connection-002",
        observation_epoch_id="epoch-002",
        reconnect_gap_class="GAP_UNKNOWN",
    )
    assert recovered.record_unqualified_public_book_observation(
        journal=journal, **new_epoch_snapshot
    ) == OBSERVED_UNQUALIFIED
    status = recovered.status()
    assert status["last_book_temporal_quality"] == TEMPORAL_QUALITY_SINGLE_POINT
    assert status["last_actionability_classification"] == ACTIONABILITY_BLOCKED
    assert status["last_actionability_reason_code"] == "SNAPSHOT_PRIMING_ONLY"
    assert status["last_decision"] == "NOT_EVALUATED"
    assert status["last_model_evaluation_utc"] is None
    persisted_observations = list(reversed([
        json.loads(item["message"])
        for item in recovered.store.recent_events(limit=200)
        if item["kind"] == "PUBLIC_BOOK_OBSERVATION_UNQUALIFIED"
    ]))
    assert [item["change_id"] for item in persisted_observations] == [300, 301, 302, 400]
    assert [item["temporal_quality"] for item in persisted_observations] == [
        TEMPORAL_QUALITY_SINGLE_POINT,
        TEMPORAL_QUALITY_UNQUALIFIED,
        TEMPORAL_QUALITY_UNQUALIFIED,
        TEMPORAL_QUALITY_SINGLE_POINT,
    ]
    assert persisted_observations[3]["reconnect_gap_class"] == "GAP_UNKNOWN"
    _paper_state_is_flat(journal)
    recovered.stop()


@pytest.mark.parametrize(
    ("quality", "reason", "trigger"),
    [
        (None, None, None),
        ("FUTURE_QUALIFIED", None, None),
        (TEMPORAL_QUALITY_EVENT_ORDERED, None, None),
        (TEMPORAL_QUALITY_UNQUALIFIED, "EVENT_TIMESTAMP_REGRESSION", None),
        (TEMPORAL_QUALITY_UNQUALIFIED, "BAD_REASON", "f" * 64),
        (TEMPORAL_QUALITY_UNQUALIFIED, "EVENT_TIMESTAMP_REGRESSION", ["malformed"]),
    ],
)
def test_missing_unknown_corrupt_or_snapshot_inconsistent_quality_fails_before_persistence(
    tmp_path: Path,
    quality: str | None,
    reason: str | None,
    trigger: object,
) -> None:
    runtime_db = tmp_path / "runtime.sqlite3"
    journal = _journal(tmp_path / "paper.sqlite3")
    supervisor = _runtime(runtime_db)
    supervisor.start()
    frame = _frame(
        kind="book_snapshot",
        change_id=500,
        previous_change_id=None,
        frame_hash="f" * 64,
        offset_ms=0,
        reason="SNAPSHOT_PRIMING_ONLY",
    )
    frame["temporal_quality"] = quality
    frame["temporal_quality_reason_code"] = reason
    frame["temporal_quality_trigger_payload_sha256"] = trigger
    before = len(supervisor.store.recent_events(limit=200))
    with pytest.raises(RuntimeOperationError, match="temporal quality"):
        supervisor.record_unqualified_public_book_observation(journal=journal, **frame)
    assert len(supervisor.store.recent_events(limit=200)) == before
    assert supervisor.status()["market_data_sample_count"] == 0
    _paper_state_is_flat(journal)
    supervisor.stop()


def test_legacy_missing_quality_restores_blocked_and_unknown_enum_fails_closed(
    tmp_path: Path,
) -> None:
    runtime_db = tmp_path / "runtime.sqlite3"
    journal = _journal(tmp_path / "paper.sqlite3")
    supervisor = _runtime(runtime_db)
    supervisor.start()
    snapshot = _frame(
        kind="book_snapshot",
        change_id=700,
        previous_change_id=None,
        frame_hash="7" * 64,
        offset_ms=0,
        reason="SNAPSHOT_PRIMING_ONLY",
    )
    supervisor.record_unqualified_public_book_observation(journal=journal, **snapshot)
    supervisor.stop()

    store = RuntimeStore(runtime_db)
    legacy_snapshot = store.load_snapshot()
    assert legacy_snapshot is not None
    legacy_snapshot.pop("last_book_temporal_quality", None)
    legacy_snapshot.pop("last_book_temporal_quality_reason_code", None)
    legacy_snapshot.pop("last_book_temporal_quality_trigger_payload_sha256", None)
    legacy_snapshot["last_actionability_classification"] = ACTIONABLE_VERIFIED
    legacy_snapshot["last_actionability_reason_code"] = None
    store.save_snapshot(legacy_snapshot)

    recovered = _runtime(runtime_db)
    status = recovered.status()
    assert status["last_book_temporal_quality"] == TEMPORAL_QUALITY_UNKNOWN
    assert status["last_actionability_classification"] == ACTIONABILITY_BLOCKED
    assert status["last_actionability_reason_code"] == "TEMPORAL_QUALITY_UNKNOWN"

    corrupted_snapshot = store.load_snapshot()
    assert corrupted_snapshot is not None
    corrupted_snapshot["last_book_temporal_quality"] = "FUTURE_QUALIFIED"
    with pytest.raises(RuntimeStoreError, match="temporal quality is invalid"):
        store.save_snapshot(corrupted_snapshot)
        _runtime(runtime_db)
    _paper_state_is_flat(journal)


def test_invalid_observation_provenance_is_rejected_without_runtime_or_ledger_mutation(
    tmp_path: Path,
) -> None:
    runtime_db = tmp_path / "runtime.sqlite3"
    journal = _journal(tmp_path / "paper.sqlite3")
    supervisor = _runtime(runtime_db)
    supervisor.start()
    invalid = _frame(
        kind="book_snapshot",
        change_id=100,
        previous_change_id=None,
        frame_hash="e" * 64,
        offset_ms=0,
        reason="SNAPSHOT_PRIMING_ONLY",
        provenance=CONTROLLED_SYNTHETIC_FIXTURE_LABEL,
    )
    event_count = len(supervisor.store.recent_events(limit=200))
    with pytest.raises(RuntimeOperationError, match="provenance or purpose is invalid"):
        supervisor.record_unqualified_public_book_observation(
            journal=journal, **invalid
        )
    assert len(supervisor.store.recent_events(limit=200)) == event_count
    assert supervisor.status()["market_data_sample_count"] == 0
    _paper_state_is_flat(journal)
    supervisor.stop()


def test_emergency_stop_blocks_observation_runtime_after_restart(tmp_path: Path) -> None:
    runtime_db = tmp_path / "runtime.sqlite3"
    journal = _journal(tmp_path / "paper.sqlite3")
    supervisor = _runtime(runtime_db)
    supervisor.start()
    supervisor.emergency_stop()
    assert supervisor.status()["emergency_stop_latched"] is True

    recovered = _runtime(runtime_db)
    assert recovered.status()["emergency_stop_latched"] is True
    with pytest.raises(RuntimeOperationError, match="emergency stop is latched"):
        recovered.start()
    observation = _frame(
        kind="book_snapshot",
        change_id=100,
        previous_change_id=None,
        frame_hash="f" * 64,
        offset_ms=0,
        reason="SNAPSHOT_PRIMING_ONLY",
    )
    with pytest.raises(RuntimeOperationError, match="Emergency Stop"):
        recovered.record_unqualified_public_book_observation(
            journal=journal, **observation
        )
    assert recovered.status()["market_data_sample_count"] == 0
    _paper_state_is_flat(journal)
