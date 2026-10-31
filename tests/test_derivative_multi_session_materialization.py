from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from ov1.market import normalize as normalize_module
from ov1.market.data import (
    DERIVATIVE_PRODUCT_SCOPE,
    MANIFEST_SCHEMA_VERSION_V2,
    NORMALIZER_VERSION_V2,
    CaptureIntegrityError,
    NormalizedMarketRecord,
    RawCaptureRecord,
    canonical_json,
)
from ov1.market.normalize import (
    NormalizationError,
    ReplayCursorValidationError,
    VerifiedReplaySession,
    materialize_derivative_dataset_identity,
    normalize_session,
)
from ov1.market.storage import CaptureSessionWriter
from ov1.research.governance import ResearchGovernance, make_split_plan
from ov1.research.models import (
    DatasetSpec,
    EvidenceProvenance,
    MaterializedDataset,
    TimeRange,
)
from ov1.research.trial_ledger import TrialLedger, split_contained_in_dataset

OPTION_ID = "BTC_USDC-02OCT26-60000-C"
FUTURE_ID = "BTC_USDC-02OCT26"
INDEX_CHANNEL = "deribit_price_index.btc_usdc"
OPTION_BOOK_CHANNEL = f"book.{OPTION_ID}.none.10.100ms"
FUTURE_BOOK_CHANNEL = f"book.{FUTURE_ID}.none.10.100ms"
SOURCE_CHANNELS = tuple(sorted((INDEX_CHANNEL, OPTION_BOOK_CHANNEL, FUTURE_BOOK_CHANNEL)))
SOURCE_METHODS = ("public/get_instruments",)


def _epoch_ms(value: datetime) -> int:
    return int(value.timestamp() * 1000)


def _instrument_catalog() -> list[dict[str, Any]]:
    expiration = _epoch_ms(datetime(2026, 10, 2, 8, tzinfo=UTC))
    shared = {
        "base_currency": "BTC",
        "quote_currency": "USDC",
        "settlement_currency": "USDC",
        "contract_size": 1,
        "min_trade_amount": 0.1,
        "tick_size": 0.0001,
        "state": "open",
    }
    return [
        {
            **shared,
            "instrument_name": OPTION_ID,
            "kind": "option",
            "option_type": "call",
            "strike": 60_000,
            "expiration_timestamp": expiration,
        },
        {
            **shared,
            "instrument_name": FUTURE_ID,
            "kind": "future",
            "expiration_timestamp": expiration,
        },
    ]


def _set_market_clocks(writer: CaptureSessionWriter, values: tuple[datetime, ...]) -> None:
    clock_values = iter(values)
    original_make_record = writer._make_record

    def make_record(**fields: Any) -> RawCaptureRecord:
        record = original_make_record(**fields)
        if record.record_type != "market_data":
            return record
        available = next(clock_values)
        return record.model_copy(
            update={
                "received_time": available,
                "ingested_time": available,
                "available_to_strategy_time": available,
            }
        )

    object.__setattr__(writer, "_make_record", make_record)


def _append_http(
    writer: CaptureSessionWriter,
    *,
    method: str,
    result: Any,
    at: datetime,
) -> None:
    writer.append_market_message(
        raw_payload_text=canonical_json({"jsonrpc": "2.0", "id": 1, "result": result}),
        channel_or_method=method,
        transport="https",
        received_time=at,
        continuity_id="continuity-000",
        connection_id="https-public",
    )


def _append_websocket(
    writer: CaptureSessionWriter,
    *,
    channel: str,
    data: dict[str, Any],
    at: datetime,
    instrument_id: str | None = None,
) -> None:
    writer.append_market_message(
        raw_payload_text=canonical_json(
            {
                "jsonrpc": "2.0",
                "method": "subscription",
                "params": {"channel": channel, "data": data},
            }
        ),
        channel_or_method=channel,
        transport="websocket",
        received_time=at,
        continuity_id="continuity-001",
        connection_id="ws-fixture-001",
        instrument_id=instrument_id,
    )


def _derivative_session(
    root: Path,
    session_id: str,
    start: datetime,
    *,
    price_offset: int = 0,
) -> Path:
    times = (
        start,
        start,
        start + timedelta(seconds=1),
        start + timedelta(seconds=2),
        start + timedelta(minutes=15),
        start + timedelta(minutes=29),
    )
    writer = CaptureSessionWriter(
        root,
        session_id=session_id,
        capture_config_hash="a" * 64,
        capture_software_commit="synthetic-test-commit",
        source_methods=SOURCE_METHODS,
        source_channels=SOURCE_CHANNELS,
        product_scope=DERIVATIVE_PRODUCT_SCOPE,
        manifest_schema_version=MANIFEST_SCHEMA_VERSION_V2,
        normalizer_version=NORMALIZER_VERSION_V2,
    )
    writer.set_instrument_ids((OPTION_ID, FUTURE_ID))
    _set_market_clocks(writer, times)
    _append_http(writer, method="public/get_instruments", result=_instrument_catalog(), at=times[0])
    writer.append_lifecycle(
        "CONNECTING", continuity_id="continuity-001", connection_id="ws-fixture-001"
    )
    writer.append_lifecycle(
        "CONNECTED", continuity_id="continuity-001", connection_id="ws-fixture-001"
    )
    writer.append_lifecycle(
        "SUBSCRIPTION_REQUESTED",
        details={"channels": list(SOURCE_CHANNELS)},
        continuity_id="continuity-001",
        connection_id="ws-fixture-001",
    )
    writer.append_lifecycle(
        "SUBSCRIPTION_CONFIRMED",
        details={"channels": list(SOURCE_CHANNELS)},
        continuity_id="continuity-001",
        connection_id="ws-fixture-001",
    )
    _append_websocket(
        writer,
        channel=INDEX_CHANNEL,
        data={
            "timestamp": _epoch_ms(times[1]),
            "index_name": "btc_usdc",
            "price": 60_000 + price_offset,
        },
        at=times[1],
    )
    _append_websocket(
        writer,
        channel=OPTION_BOOK_CHANNEL,
        data={
            "timestamp": _epoch_ms(times[2]),
            "instrument_name": OPTION_ID,
            "bids": [[1.2, 0.5]],
            "asks": [[1.4, 0.5]],
            "change_id": 1,
        },
        at=times[2],
        instrument_id=OPTION_ID,
    )
    _append_websocket(
        writer,
        channel=FUTURE_BOOK_CHANNEL,
        data={
            "timestamp": _epoch_ms(times[3]),
            "instrument_name": FUTURE_ID,
            "bids": [[60_000, 1]],
            "asks": [[60_001, 1]],
            "change_id": 1,
        },
        at=times[3],
        instrument_id=FUTURE_ID,
    )
    for index, at in enumerate((times[4], times[5]), start=1):
        _append_websocket(
            writer,
            channel=INDEX_CHANNEL,
            data={
                "timestamp": _epoch_ms(at),
                "index_name": "btc_usdc",
                "price": 60_000 + price_offset + index,
            },
            at=at,
        )
    writer.stop(continuity_id="continuity-001")
    writer.seal()
    normalize_session(writer.directory)
    return writer.directory


def _spec(
    *,
    source_classes: tuple[str, ...] = ("SYNTHETIC_TEST_FIXTURE",),
    product_scope: str = DERIVATIVE_PRODUCT_SCOPE,
    created_at: datetime | None = None,
    instrument_rule: str = "S2_FIXTURE_MATCHING_EXPIRY",
) -> DatasetSpec:
    return DatasetSpec(
        dataset_spec_id="synthetic-derivative-composite-spec",
        venue="DERIBIT",
        product_scope=product_scope,
        venue_product_scope=f"DERIBIT_{product_scope}",
        instrument_selection_rule=instrument_rule,
        time_range=TimeRange(
            start_utc=datetime(2026, 10, 1, 8, 59, tzinfo=UTC),
            end_utc=datetime(2026, 10, 2, 8, 1, tzinfo=UTC),
        ),
        causal_timestamp_requirements=("available_to_strategy_time", "exchange_time"),
        raw_source_classes=source_classes,
        normalization_version_intent=(
            NORMALIZER_VERSION_V2
            if product_scope == DERIVATIVE_PRODUCT_SCOPE
            else "ov1.deribit_btc_usdc_normalizer.v1"
        ),
        split_intent="UNASSIGNED_PILOT_ONLY",
        created_at_utc=created_at or datetime(2026, 10, 6, tzinfo=UTC),
    )


def _materialize(paths: tuple[Path, ...], spec: DatasetSpec | None = None) -> MaterializedDataset:
    active_spec = spec or _spec()
    return materialize_derivative_dataset_identity(
        paths,
        active_spec,
        created_at_utc=active_spec.created_at_utc,
    )


def _visible_view(replay: VerifiedReplaySession) -> Any:
    while replay.step() is not None:
        pass
    return replay.authoritative_view()


def test_one_and_two_session_derivative_materialization_preserves_session_authority(
    tmp_path: Path,
) -> None:
    entry_start = datetime(2026, 10, 1, 9, tzinfo=UTC)
    outcome_start = datetime(2026, 10, 2, 7, 30, tzinfo=UTC)
    entry = _derivative_session(tmp_path, "entry-session-20261001", entry_start)
    outcome = _derivative_session(tmp_path, "outcome-session-20261002", outcome_start)

    one = _materialize((entry,))
    composite = _materialize((entry, outcome))

    assert one.materialization_version == "ov1.research_dataset_materialization.v2"
    assert len(one.constituent_sessions) == 1
    assert [item.capture_session_id for item in composite.constituent_sessions] == [
        "entry-session-20261001",
        "outcome-session-20261002",
    ]
    assert composite.canonical_product_family is not None
    assert composite.canonical_product_family.value == DERIVATIVE_PRODUCT_SCOPE
    assert composite.partition_ids == (
        "session:entry-session-20261001",
        "session:outcome-session-20261002",
    )
    assert len(composite.temporal_gaps) == 1
    gap = composite.temporal_gaps[0]
    assert gap.after_session_id == "entry-session-20261001"
    assert gap.before_session_id == "outcome-session-20261002"
    assert gap.start_utc == composite.constituent_sessions[0].time_bounds.end_utc
    assert gap.end_utc == composite.constituent_sessions[1].time_bounds.start_utc
    assert gap.start_utc < gap.end_utc
    assert composite.time_range.start_utc == entry_start
    assert composite.time_range.end_utc == outcome_start + timedelta(minutes=29)
    assert not hasattr(composite, "records")
    assert not hasattr(composite, "authoritative_view")
    assert all(
        member.raw_artifacts[0].first_record_sequence == 1
        for member in composite.constituent_sessions
    )
    assert all(
        member.raw_artifacts[-1].last_record_sequence == member.raw_record_count
        for member in composite.constituent_sessions
    )
    assert len(composite.source_artifact_ids) == len(set(composite.source_artifact_ids))


def test_composite_identity_is_order_independent_and_tracks_scope_and_constituents(
    tmp_path: Path,
) -> None:
    entry = _derivative_session(
        tmp_path, "entry-session-20261001", datetime(2026, 10, 1, 9, tzinfo=UTC)
    )
    outcome = _derivative_session(
        tmp_path, "outcome-session-20261002", datetime(2026, 10, 2, 7, 30, tzinfo=UTC)
    )
    base = _materialize((entry, outcome))
    permuted = _materialize(
        (outcome, entry),
        _spec(created_at=datetime(2026, 10, 6, 1, tzinfo=UTC)),
    )
    without_outcome = _materialize((entry,))
    replaced_outcome = _derivative_session(
        tmp_path,
        "outcome-replacement-20261002",
        datetime(2026, 10, 2, 7, 30, tzinfo=UTC),
        price_offset=20,
    )
    replaced = _materialize((entry, replaced_outcome))
    changed_scope = _materialize((entry, outcome), _spec(instrument_rule="S2_DIFFERENT_SCOPE_RULE"))

    assert base.dataset_id == permuted.dataset_id
    assert base.dataset_id != without_outcome.dataset_id
    assert base.dataset_id != replaced.dataset_id
    assert base.dataset_id != changed_scope.dataset_id
    assert base.constituent_sessions == permuted.constituent_sessions


def test_derivative_identity_round_trip_and_split_ranges_do_not_mutate_it(
    tmp_path: Path,
) -> None:
    entry = _derivative_session(
        tmp_path, "entry-session-20261001", datetime(2026, 10, 1, 9, tzinfo=UTC)
    )
    outcome = _derivative_session(
        tmp_path, "outcome-session-20261002", datetime(2026, 10, 2, 7, 30, tzinfo=UTC)
    )
    dataset = _materialize((entry, outcome))
    original_id = dataset.dataset_id
    encoded = dataset.model_dump_json()
    restored = MaterializedDataset.model_validate_json(encoded)
    assert restored.model_dump_json() == encoded
    assert restored.dataset_id == original_id

    subrange = TimeRange(
        start_utc=datetime(2026, 10, 2, 7, 30, tzinfo=UTC),
        end_utc=datetime(2026, 10, 2, 7, 59, tzinfo=UTC),
    )
    split = make_split_plan(
        development=TimeRange(
            start_utc=datetime(2026, 10, 1, 9, tzinfo=UTC),
            end_utc=datetime(2026, 10, 1, 9, 10, tzinfo=UTC),
        ),
        validation=TimeRange(
            start_utc=datetime(2026, 10, 1, 9, 10, tzinfo=UTC),
            end_utc=datetime(2026, 10, 1, 9, 20, tzinfo=UTC),
        ),
        locked_oos=subrange,
        frozen_at_utc=datetime(2026, 10, 6, tzinfo=UTC),
        purge_window_seconds=0,
        embargo_window_seconds=0,
    )
    assert dataset.time_range.start_utc <= subrange.start_utc < subrange.end_utc
    assert subrange.end_utc <= dataset.time_range.end_utc
    assert split_contained_in_dataset(split, dataset)
    assert dataset.dataset_id == original_id


def test_session_replay_authority_cannot_cross_entry_and_outcome_sessions(
    tmp_path: Path,
) -> None:
    entry = _derivative_session(
        tmp_path, "entry-session-20261001", datetime(2026, 10, 1, 9, tzinfo=UTC)
    )
    outcome = _derivative_session(
        tmp_path, "outcome-session-20261002", datetime(2026, 10, 2, 7, 30, tzinfo=UTC)
    )
    composite = _materialize((entry, outcome))
    entry_replay = VerifiedReplaySession.from_directory(entry)
    outcome_replay = VerifiedReplaySession.from_directory(outcome)
    entry_view = _visible_view(entry_replay)
    outcome_view = _visible_view(outcome_replay)

    assert entry_view.capture_session_id == "entry-session-20261001"
    assert outcome_view.capture_session_id == "outcome-session-20261002"
    assert entry_replay.require_authoritative_view(entry_view) is entry_view
    assert outcome_replay.require_authoritative_view(outcome_view) is outcome_view
    with pytest.raises(ReplayCursorValidationError, match="another replay state"):
        entry_replay.require_authoritative_view(outcome_view)
    with pytest.raises(ReplayCursorValidationError, match="another replay state"):
        outcome_replay.require_authoritative_view(entry_view)
    assert not hasattr(composite, "authoritative_view")


def test_index_times_and_matching_expiry_instrument_identity_are_retained(
    tmp_path: Path,
) -> None:
    start = datetime(2026, 10, 2, 7, 30, tzinfo=UTC)
    directory = _derivative_session(tmp_path, "outcome-session-20261002", start)
    dataset = _materialize((directory,))
    rows = tuple(
        NormalizedMarketRecord.model_validate_json(line)
        for line in (directory / "normalized.jsonl").read_text(encoding="utf-8").splitlines()
    )
    indexes = [row for row in rows if row.payload.record_type == "index_price"]
    option_books = [row for row in rows if row.payload.record_type == "option_book"]
    future_books = [row for row in rows if row.payload.record_type == "future_book"]

    assert [row.event_time for row in indexes] == [
        start,
        start + timedelta(minutes=15),
        start + timedelta(minutes=29),
    ]
    assert len(option_books) == len(future_books) == 1
    assert option_books[0].instrument_id == OPTION_ID
    assert future_books[0].instrument_id == FUTURE_ID
    assert OPTION_ID in dataset.constituent_sessions[0].instrument_ids
    assert FUTURE_ID in dataset.constituent_sessions[0].instrument_ids
    assert INDEX_CHANNEL in dataset.constituent_sessions[0].source_channels
    assert option_books[0].capture_session_id == future_books[0].capture_session_id


def test_verified_artifacts_preserve_local_sequences_without_global_sequence(
    tmp_path: Path,
) -> None:
    first = _derivative_session(
        tmp_path, "entry-session-20261001", datetime(2026, 10, 1, 9, tzinfo=UTC)
    )
    second = _derivative_session(
        tmp_path, "outcome-session-20261002", datetime(2026, 10, 2, 7, 30, tzinfo=UTC)
    )
    dataset = _materialize((first, second))
    for directory, member in zip((first, second), dataset.constituent_sessions, strict=True):
        raw_rows = [
            json.loads(line)
            for chunk in sorted(directory.glob("chunk-*.jsonl"))
            for line in chunk.read_text(encoding="utf-8").splitlines()
        ]
        assert [row["record_sequence"] for row in raw_rows] == list(
            range(1, member.raw_record_count + 1)
        )
        assert {row["capture_session_id"] for row in raw_rows} == {member.capture_session_id}
    assert not hasattr(dataset, "record_sequence")
    assert not hasattr(dataset, "global_record_sequence")


def test_legacy_r2_dataset_keeps_its_original_content_addressed_identity() -> None:
    receipt = (
        Path(__file__).resolve().parents[1]
        / "evidence"
        / "OV1-000D"
        / "public_pilot_r2"
        / "20260927T183157Z-17c143071b"
        / "dataset-materialization.json"
    )
    payload = json.loads(receipt.read_text(encoding="utf-8"))
    dataset = MaterializedDataset.model_validate(payload["materialized_dataset"])
    assert dataset.materialization_version == "ov1.research_dataset_materialization.v1"
    assert dataset.dataset_id == (
        "sha256:27e9a367a1faed3bec0f101f0f713ff6c31c779e2d54adc923a8ff016ef226e6"
    )
    assert dataset.constituent_sessions == ()
    assert dataset.temporal_gaps == ()


def test_duplicate_constituents_and_duplicate_constituent_identity_fail_closed(
    tmp_path: Path,
) -> None:
    directory = _derivative_session(
        tmp_path, "entry-session-20261001", datetime(2026, 10, 1, 9, tzinfo=UTC)
    )
    with pytest.raises(NormalizationError, match="duplicate derivative constituent session path"):
        _materialize((directory, directory))

    copied_root = tmp_path / "copy-root"
    copied_path = _derivative_session(
        copied_root,
        directory.name,
        datetime(2026, 10, 3, 9, tzinfo=UTC),
    )
    expanded_spec = _spec().model_copy(
        update={
            "time_range": TimeRange(
                start_utc=datetime(2026, 10, 1, 8, 59, tzinfo=UTC),
                end_utc=datetime(2026, 10, 4, 8, 1, tzinfo=UTC),
            )
        }
    )
    with pytest.raises(
        NormalizationError,
        match="duplicate derivative constituent session identity",
    ):
        _materialize((directory, copied_path), expanded_spec)


def test_unsealed_unverified_and_tampered_normalized_sessions_are_rejected(
    tmp_path: Path,
) -> None:
    unsealed_root = tmp_path / "unsealed"
    unsealed = CaptureSessionWriter(
        unsealed_root,
        session_id="unsealed-session-20261001",
        capture_config_hash="a" * 64,
        capture_software_commit="synthetic-test-commit",
        source_methods=SOURCE_METHODS,
        source_channels=SOURCE_CHANNELS,
        product_scope=DERIVATIVE_PRODUCT_SCOPE,
        manifest_schema_version=MANIFEST_SCHEMA_VERSION_V2,
        normalizer_version=NORMALIZER_VERSION_V2,
    )
    unsealed.stop()
    unsealed._finish_chunk()
    with pytest.raises(CaptureIntegrityError, match="lacks sealed normalized artifacts"):
        _materialize((unsealed.directory,))

    corrupted_raw = _derivative_session(
        tmp_path, "corrupt-raw-session-20261001", datetime(2026, 10, 1, 9, tzinfo=UTC)
    )
    chunk = next(corrupted_raw.glob("chunk-*.jsonl"))
    chunk.write_bytes(
        chunk.read_bytes().replace(b"synthetic-test-commit", b"synthetic-test-commiX", 1)
    )
    with pytest.raises(CaptureIntegrityError, match="hash mismatch"):
        _materialize((corrupted_raw,))

    corrupted_normalized = _derivative_session(
        tmp_path, "corrupt-normalized-session-20261001", datetime(2026, 10, 1, 9, tzinfo=UTC)
    )
    normalized = corrupted_normalized / "normalized.jsonl"
    normalized_data = normalized.read_bytes()
    normalized.write_bytes(normalized_data[:-1] + b" " + normalized_data[-1:])
    with pytest.raises(CaptureIntegrityError, match="stored normalized data differs"):
        _materialize((corrupted_normalized,))


def test_source_changes_after_request_are_detected(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    directory = _derivative_session(
        tmp_path, "changes-during-request-20261001", datetime(2026, 10, 1, 9, tzinfo=UTC)
    )
    real_verify = normalize_module.verify_normalized_session_streaming

    def verify_then_mutate(path: Path, **kwargs: Any) -> Any:
        result = real_verify(path, **kwargs)
        if path == directory:
            normalized = directory / "normalized.jsonl"
            normalized.write_bytes(normalized.read_bytes() + b" ")
        return result

    monkeypatch.setattr(normalize_module, "verify_normalized_session_streaming", verify_then_mutate)
    with pytest.raises(CaptureIntegrityError, match="changed after materialization was requested"):
        _materialize((directory,))


def test_unsupported_scope_and_untrusted_caller_paths_do_not_materialize(
    tmp_path: Path,
) -> None:
    directory = _derivative_session(
        tmp_path, "scope-session-20261001", datetime(2026, 10, 1, 9, tzinfo=UTC)
    )
    with pytest.raises(NormalizationError, match="requires derivative dataset scope"):
        _materialize((directory,), _spec(product_scope="BTC_LINEAR_USDC_OPTIONS"))
    with pytest.raises(NormalizationError, match="causal availability time"):
        _materialize(
            (directory,),
            _spec().model_copy(update={"causal_timestamp_requirements": ("exchange_time",)}),
        )
    with pytest.raises(NormalizationError, match="canonical OV1 repository"):
        _materialize(
            (directory,),
            _spec(source_classes=("PUBLIC_READ_ONLY_MARKET_DATA",)),
        )
    with pytest.raises(NormalizationError, match="only synthetic source classes"):
        _materialize(
            (directory,),
            _spec(source_classes=("PUBLIC_READ_ONLY_MARKET_DATA", "SYNTHETIC_TEST_FIXTURE")),
        )


def test_synthetic_ledger_stays_synthetic_and_creates_no_trial_authority(
    tmp_path: Path,
) -> None:
    directory = _derivative_session(
        tmp_path, "synthetic-ledger-session", datetime(2026, 10, 1, 9, tzinfo=UTC)
    )
    spec = _spec()
    dataset = _materialize((directory,), spec)
    ledger = TrialLedger.for_synthetic_test(tmp_path / "synthetic-ledger.jsonl")
    governance = ResearchGovernance(ledger, config_hash="b" * 64)
    governance.register_dataset_spec(spec)
    governance.materialize_dataset(dataset)
    state = ledger.replay()

    assert dataset.raw_source_classes == ("SYNTHETIC_TEST_FIXTURE",)
    assert state.dataset_provenance[dataset.dataset_id] == EvidenceProvenance.SYNTHETIC_TEST
    assert state.hypotheses == {}
    assert state.trial_starts == {}
    assert state.trial_results == {}


def test_source_identity_binds_verified_raw_and_normalized_constituents(
    tmp_path: Path,
) -> None:
    directory = _derivative_session(
        tmp_path, "identity-session-20261001", datetime(2026, 10, 1, 9, tzinfo=UTC)
    )
    dataset = _materialize((directory,))
    member = dataset.constituent_sessions[0]
    raw_hash = hashlib.sha256((directory / "capture-manifest.json").read_bytes()).hexdigest()
    assert member.capture_manifest_file_sha256 == raw_hash
    assert (
        member.session_manifest_file_sha256
        == hashlib.sha256((directory / "session-manifest.json").read_bytes()).hexdigest()
    )
    assert (
        member.normalized_artifact_sha256
        == hashlib.sha256((directory / "normalized.jsonl").read_bytes()).hexdigest()
    )
    assert member.source_identity
    assert dataset.source_artifact_ids
