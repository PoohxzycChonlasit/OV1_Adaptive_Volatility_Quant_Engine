from __future__ import annotations

import asyncio
import hashlib
import json
from collections.abc import Sequence
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, cast, overload

import pytest
from pydantic import BaseModel

from ov1.market.data import (
    CAUSAL_ORDERING_CONTRACT_VERSION,
    NormalizedCaptureEvent,
    NormalizedIndexPrice,
    NormalizedInstrument,
    NormalizedMarketRecord,
    NormalizedOptionTicker,
    canonical_json,
    normalized_record_id,
)
from ov1.market.normalize import (
    AuthoritativeCausalView,
    ReplayCursorValidationError,
    VerifiedReplaySession,
)
from ov1.market.replay_spool import ReplaySpoolBuilder, _VerifiedReplaySource
from ov1.market.storage import CaptureIntegrityError, CaptureSessionWriter
from tools.market_data import qualify_r4_replay as qualification


class _Raw(BaseModel):
    record_sequence: int
    capture_session_id: str
    record_type: str
    payload_text: str


class _Normalized(BaseModel):
    capture_session_id: str
    raw_record_sequence: int
    item_index: int
    record_type: str
    payload_text: str


@dataclass(frozen=True)
class _Step:
    raw_record: _Raw
    normalized_records: tuple[_Normalized, ...]


class _RecordSequence(Sequence[_Normalized]):
    def __init__(
        self, records: tuple[_Normalized, ...], reads: list[tuple[str, Any]] | None = None
    ) -> None:
        self._records = records
        self.reads = reads if reads is not None else []

    def __len__(self) -> int:
        return len(self._records)

    @overload
    def __getitem__(self, index: int) -> _Normalized: ...

    @overload
    def __getitem__(self, index: slice) -> Sequence[_Normalized]: ...

    def __getitem__(self, index: int | slice) -> _Normalized | Sequence[_Normalized]:
        self.reads.append(("slice" if isinstance(index, slice) else "index", index))
        if isinstance(index, slice):
            return _RecordSequence(self._records[index], self.reads)
        actual = index + len(self._records) if index < 0 else index
        if actual < 0 or actual >= len(self._records):
            raise IndexError("fixture view index outside extent")
        return self._records[actual]


class _View:
    def __init__(
        self,
        owner: _Replay,
        cutoff: int,
        records: tuple[_Normalized, ...],
        session_id: str,
        source_identity: str,
    ) -> None:
        self.owner = owner
        self.capture_session_id = session_id
        self.verified_source_identity = source_identity
        self.arrival_sequence = cutoff
        self.causal_contract_version = CAUSAL_ORDERING_CONTRACT_VERSION
        self.observed_available_utc = None
        self.effective_cutoff_utc = None
        self.causal_prefix_valid = True
        self.records = _RecordSequence(records)
        identity, _ = qualification._view_content_identity(self)
        self.prefix_sha256 = hashlib.sha256(f"{cutoff}:{identity}".encode("ascii")).hexdigest()


class _Replay:
    def __init__(self, steps: tuple[_Step, ...], source_identity: str = "source-fixture") -> None:
        self.steps = steps
        self.verified_source_identity = source_identity
        self.capture_session_id = "session-fixture"
        self.current_arrival_sequence = 0
        self.final_arrival_sequence = len(steps)
        self._normalized: list[_Normalized] = []
        self.mints: dict[_View, dict[str, Any]] = {}

    def step(self) -> _Step | None:
        if self.current_arrival_sequence >= len(self.steps):
            return None
        step = self.steps[self.current_arrival_sequence]
        self.current_arrival_sequence += 1
        self._normalized.extend(step.normalized_records)
        return step

    def authoritative_view(self) -> _View:
        view = _View(
            self,
            self.current_arrival_sequence,
            tuple(self._normalized),
            self.capture_session_id,
            self.verified_source_identity,
        )
        self.mints[view] = qualification._view_metadata(view)
        return view

    def require_authoritative_view(self, view: _View) -> _View:
        if view.owner is not self:
            raise ReplayCursorValidationError("authoritative view belongs to another replay state")
        if view not in self.mints:
            raise ReplayCursorValidationError("view has no fixture mint")
        if qualification._view_metadata(view) != self.mints[view]:
            raise ReplayCursorValidationError("fixture view metadata differs from mint")
        if view.arrival_sequence > self.current_arrival_sequence:
            raise ReplayCursorValidationError("fixture view is ahead of replay cursor")
        return view


def _fixture_steps() -> tuple[_Step, ...]:
    session = "session-fixture"
    return (
        _Step(
            _Raw(
                record_sequence=1,
                capture_session_id=session,
                record_type="lifecycle",
                payload_text='zero-emission λ: quote=" newline=\n',
            ),
            (),
        ),
        _Step(
            _Raw(
                record_sequence=2,
                capture_session_id=session,
                record_type="market_data",
                payload_text='two-emission payload {"escaped":"\\n"}',
            ),
            (
                _Normalized(
                    capture_session_id=session,
                    raw_record_sequence=2,
                    item_index=0,
                    record_type="instrument",
                    payload_text="BTC Ω",
                ),
                _Normalized(
                    capture_session_id=session,
                    raw_record_sequence=2,
                    item_index=1,
                    record_type="book",
                    payload_text='bid="x"\nask',
                ),
            ),
        ),
        _Step(
            _Raw(
                record_sequence=3,
                capture_session_id=session,
                record_type="gap",
                payload_text="GAP_UNKNOWN",
            ),
            (
                _Normalized(
                    capture_session_id=session,
                    raw_record_sequence=3,
                    item_index=0,
                    record_type="gap_event",
                    payload_text="continuity unknown",
                ),
            ),
        ),
        _Step(
            _Raw(
                record_sequence=4,
                capture_session_id=session,
                record_type="lifecycle",
                payload_text="post-cutoff advancement",
            ),
            (),
        ),
    )


def _manual_transcript(steps: tuple[_Step, ...]) -> str:
    digest = hashlib.sha256()
    for step in steps:
        qualification._update_qualification_transcript(digest, step)
    return digest.hexdigest()


def _typed_record(
    raw_sequence: int,
    item_index: int,
    payload: Any,
    *,
    session_id: str = "session-fixture",
) -> NormalizedMarketRecord:
    artifact_id = "fixture-raw"
    artifact_hash = hashlib.sha256(artifact_id.encode()).hexdigest()
    raw_hash = hashlib.sha256(f"raw:{raw_sequence}".encode()).hexdigest()
    record_id = normalized_record_id(
        capture_session_id=session_id,
        raw_artifact_id=artifact_id,
        raw_artifact_sha256=artifact_hash,
        raw_record_sequence=raw_sequence,
        raw_record_sha256=raw_hash,
        item_index=item_index,
    )
    timestamp = datetime(2026, 1, 1, tzinfo=UTC)
    return NormalizedMarketRecord(
        record_id=record_id,
        capture_session_id=session_id,
        source_channel_or_method="fixture",
        instrument_id=getattr(payload, "instrument_id", None),
        raw_artifact_id=artifact_id,
        raw_artifact_sha256=artifact_hash,
        raw_record_sequence=raw_sequence,
        raw_record_sha256=raw_hash,
        raw_payload_sha256=hashlib.sha256(
            f"payload:{raw_sequence}:{item_index}".encode()
        ).hexdigest(),
        item_index=item_index,
        received_time=timestamp,
        ingested_time=timestamp,
        available_to_strategy_time=timestamp,
        payload=payload,
    )


def _typed_steps() -> tuple[_Step, ...]:
    session = "session-fixture"
    return (
        _Step(
            _Raw(
                record_sequence=1,
                capture_session_id=session,
                record_type="market_data",
                payload_text="btc index",
            ),
            (
                _typed_record(
                    1,
                    0,
                    NormalizedIndexPrice(
                        record_type="index_price", index_name="btc_usdc", price=Decimal("100")
                    ),
                ),
            ),
        ),
        _Step(
            _Raw(
                record_sequence=2,
                capture_session_id=session,
                record_type="lifecycle",
                payload_text="unknown gap",
            ),
            (
                _typed_record(
                    2,
                    0,
                    NormalizedCaptureEvent(
                        record_type="capture_event",
                        lifecycle_kind="GAP_DETECTED",
                        continuity_id="continuity-fixture",
                        gap_class="GAP_UNKNOWN",
                        details_json="{}",
                    ),
                ),
            ),
        ),
        _Step(
            _Raw(
                record_sequence=3,
                capture_session_id=session,
                record_type="market_data",
                payload_text="option metadata and ticker",
            ),
            (
                _typed_record(
                    3,
                    0,
                    NormalizedInstrument(
                        record_type="instrument",
                        instrument_id="BTC-01JAN27-100-C",
                        product_kind="option",
                        option_type="call",
                        strike=Decimal("100"),
                        expiration_time_utc=datetime(2027, 1, 1, tzinfo=UTC),
                        min_trade_amount=Decimal("0.01"),
                    ),
                ),
                _typed_record(
                    3,
                    1,
                    NormalizedOptionTicker(
                        record_type="option_ticker",
                        instrument_id="BTC-01JAN27-100-C",
                        best_bid_price=Decimal("1"),
                        best_ask_price=Decimal("2"),
                    ),
                ),
            ),
        ),
        _Step(
            _Raw(
                record_sequence=4,
                capture_session_id=session,
                record_type="market_data",
                payload_text="later btc index",
            ),
            (
                _typed_record(
                    4,
                    0,
                    NormalizedIndexPrice(
                        record_type="index_price", index_name="btc_usdc", price=Decimal("101")
                    ),
                ),
            ),
        ),
    )


def _freeze_fixture_snapshot(
    replay: _Replay,
    observer: Any,
    cutoff: int,
) -> Any:
    digest = hashlib.sha256()
    normalized_count = 0
    while replay.current_arrival_sequence < cutoff:
        step = replay.step()
        assert step is not None
        qualification._update_qualification_transcript(digest, step)
        normalized_count += len(step.normalized_records)
        observer.observe_step(
            replay,
            step,
            expected_raw_sequence=replay.current_arrival_sequence,
        )
    view = replay.authoritative_view()
    checkpoint = qualification._checkpoint(
        digest,
        raw_count=cutoff,
        normalized_count=normalized_count,
        raw_cursor=cutoff,
        source_identity=replay.verified_source_identity,
        session_id=replay.capture_session_id,
        causal_contract=CAUSAL_ORDERING_CONTRACT_VERSION,
        canonical_prefix_sha256=view.prefix_sha256,
    )
    return observer.freeze(
        replay=replay,
        view=view,
        view_binding=qualification._view_metadata(view),
        checkpoint=checkpoint,
    )


def test_composed_transcript_and_bounded_views_match_short_fixture_enumeration() -> None:
    steps = _fixture_steps()
    diagnostics: list[int] = []

    def run_diagnostic(_replay: Any, view: _View) -> dict[str, Any]:
        diagnostics.append(view.arrival_sequence)
        return {"authority": "DIAGNOSTIC_ONLY", "promotion": False}

    first_replay = _Replay(steps)
    first = qualification._traverse(
        first_replay, traversal=1, cutoffs=(1, 2, 3), diagnostics=run_diagnostic
    )
    second_replay = _Replay(steps)
    second = qualification._traverse(
        second_replay, traversal=2, cutoffs=(1, 2, 3), foreign_views=first.views
    )
    for view in second.views.values():
        qualification._assert_rejects_foreign_view(first_replay, view)
    qualification._compare_traversals(first, second)

    assert diagnostics == [1, 2, 3]
    assert first.eof_observed is second.eof_observed is True
    assert set(first.diagnostics) == {"1", "2", "3"}
    assert second.diagnostics == {}
    assert first.checkpoints["EOF"].transcript_sha256 == _manual_transcript(steps)
    assert first.checkpoints["1"].normalized_extent == 0
    assert first.checkpoints["2"].normalized_extent == 2
    assert first.checkpoints["3"].normalized_extent == 3

    for key, view in first.views.items():
        exhaustive_hash, exhaustive_count = qualification._view_content_identity(view)
        assert exhaustive_count == first.view_bindings[key]["normalized_extent"]
        witness = first.access_witnesses[key]["at_mint"]
        if exhaustive_count == 0:
            assert witness["empty_extent"] is True
            assert exhaustive_hash == hashlib.sha256(b"").hexdigest()
            continue
        enumerated = tuple(view.records)
        assert witness["first"] == qualification._record_fingerprint(enumerated[0])
        assert witness["last"] == qualification._record_fingerprint(enumerated[-1])
        assert witness["negative_last"] == qualification._record_fingerprint(enumerated[-1])
        assert witness["bounded_slice"] == [
            qualification._record_fingerprint(item) for item in enumerated[:3]
        ]
        assert witness["bounded_reverse"] == [
            qualification._record_fingerprint(item) for item in enumerated[-3:][::-1]
        ]
        assert len(view.records.reads) <= 64
    assert (
        first.access_witnesses["1"]["after_advancement"] == first.access_witnesses["1"]["at_mint"]
    )
    assert (
        first.access_witnesses["2"]["after_advancement"] == first.access_witnesses["2"]["at_mint"]
    )


def test_transcript_binds_content_and_step_emission_order() -> None:
    steps = _fixture_steps()
    original = _manual_transcript(steps)
    changed = list(steps)
    changed[1] = _Step(
        changed[1].raw_record.model_copy(update={"payload_text": "altered"}),
        changed[1].normalized_records,
    )
    assert _manual_transcript(tuple(changed)) != original

    digest = hashlib.sha256()
    for step in reversed(steps):
        qualification._update_qualification_transcript(digest, step)
    assert digest.hexdigest() != original

    reordered_emissions = _Step(
        steps[1].raw_record,
        tuple(reversed(steps[1].normalized_records)),
    )
    reordered_digest = hashlib.sha256()
    qualification._update_qualification_transcript(reordered_digest, reordered_emissions)
    expected_digest = hashlib.sha256()
    qualification._update_qualification_transcript(expected_digest, steps[1])
    assert reordered_digest.hexdigest() != expected_digest.hexdigest()

    baseline = qualification._traverse(_Replay(steps), traversal=1, cutoffs=(1, 2, 3))
    altered_replay = _Replay(tuple(changed))
    altered_proof = qualification._traverse(altered_replay, traversal=2, cutoffs=(1, 2, 3))
    with pytest.raises(RuntimeError, match="transcript checkpoints differ"):
        qualification._compare_traversals(baseline, altered_proof)


def test_traversal_rejects_missing_cutoff_and_missing_eof_witness() -> None:
    with pytest.raises(RuntimeError, match="before every required cutoff"):
        qualification._traverse(_Replay(_fixture_steps()[:2]), traversal=1, cutoffs=(2, 9))

    replay = _Replay(_fixture_steps())
    replay.final_arrival_sequence += 1
    with pytest.raises(RuntimeError, match="EOF witness cursor"):
        qualification._traverse(replay, traversal=1, cutoffs=(1, 2, 3))


def test_metadata_tampering_and_cross_issuer_acceptance_fail_closed() -> None:
    steps = _fixture_steps()
    first_replay = _Replay(steps)
    first = qualification._traverse(first_replay, traversal=1, cutoffs=(1, 2, 3))
    view = first.views["2"]
    view.prefix_sha256 = "0" * 64
    with pytest.raises(ReplayCursorValidationError, match="metadata differs"):
        qualification._bounded_view_witnesses(first_replay, view)

    second_replay = _Replay(steps)
    second = qualification._traverse(
        second_replay, traversal=2, cutoffs=(1, 2, 3), foreign_views=first.views
    )
    altered_bindings = {key: dict(value) for key, value in first.view_bindings.items()}
    altered_bindings["2"]["prefix_sha256"] = "0" * 64
    tampered_proof = replace(first, view_bindings=altered_bindings)
    with pytest.raises(RuntimeError, match="canonical frozen-view binding"):
        qualification._compare_traversals(tampered_proof, second)

    class PermissiveIssuer:
        def require_authoritative_view(self, candidate: _View) -> _View:
            return candidate

    with pytest.raises(RuntimeError, match="accepted a view"):
        qualification._assert_rejects_foreign_view(PermissiveIssuer(), view)


def test_diagnostic_authority_or_order_leakage_fails_closed() -> None:
    qualification._assert_nonpromotional_diagnostics(
        {"promotion": False, "production_eligible": None, "orders_sent": False}
    )
    with pytest.raises(RuntimeError, match="promotion authority"):
        qualification._assert_nonpromotional_diagnostics({"execution": {"promotion": True}})
    with pytest.raises(RuntimeError, match="order activity"):
        qualification._assert_nonpromotional_diagnostics({"orders_sent": True})


def test_diagnostic_projection_preserves_record_identity_and_revalidates_exact_view(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    first_record = cast(NormalizedMarketRecord, object())
    second_record = cast(NormalizedMarketRecord, object())
    projection = qualification._DiagnosticRecordProjection((first_record, second_record))
    assert len(projection) == 2
    assert projection[0] is first_record
    assert tuple(projection) == (first_record, second_record)

    coordinator = object.__new__(qualification._DiagnosticAccessCoordinator)
    replay = cast(VerifiedReplaySession, object())
    view = cast(AuthoritativeCausalView, object())
    validated_view = cast(AuthoritativeCausalView, object())
    coordinator.replay = replay
    coordinator.view = view
    coordinator.validated = validated_view
    coordinator._projections = {"q": projection}
    validation_calls = 0

    def validate(
        candidate_replay: VerifiedReplaySession, candidate_view: AuthoritativeCausalView
    ) -> tuple[AuthoritativeCausalView, Sequence[NormalizedMarketRecord]]:
        nonlocal validation_calls
        validation_calls += 1
        if candidate_replay is not replay or candidate_view is not view:
            raise ReplayCursorValidationError("foreign issuer or view")
        return validated_view, ()

    monkeypatch.setattr(qualification, "require_causal_view", validate)
    returned_view, returned_records = coordinator._validated_projection("q", replay, view)
    assert returned_view is validated_view
    assert returned_records is projection
    with pytest.raises(ReplayCursorValidationError, match="foreign issuer or view"):
        coordinator._validated_projection("q", cast(VerifiedReplaySession, object()), view)
    with pytest.raises(ReplayCursorValidationError, match="foreign issuer or view"):
        coordinator._validated_projection("q", replay, cast(AuthoritativeCausalView, object()))
    assert validation_calls == 3


def test_incremental_observer_freezes_bound_nested_snapshots_and_keeps_prior_view_fixed() -> None:
    replay = _Replay(_typed_steps())
    observer = qualification._IncrementalDiagnosticObserver(replay)
    captured: list[Any] = []

    def consume(_replay: Any, _view: Any, snapshot: Any) -> dict[str, Any]:
        captured.append(snapshot)
        return {"diagnostic_disposition": "QUALIFICATION_ONLY", "orders_sent": False}

    proof = qualification._traverse(
        replay,
        traversal=1,
        cutoffs=(2, 4),
        diagnostics=consume,
        diagnostic_observer=observer,
    )
    first, second = captured
    first_history = tuple(first.prepared.projections["p_star"])
    assert len(first_history) == 2
    assert len(second.prepared.projections["p_star"]) == 3
    assert tuple(first.prepared.projections["p_star"]) == first_history
    assert first.binding["raw_cutoff"] == 2
    assert first.binding["normalized_extent"] == 2
    assert first.binding["prefix_sha256"] == first.checkpoint.canonical_prefix_sha256
    assert first.binding["transcript_sha256"] == first.checkpoint.transcript_sha256
    assert first.disposition == "QUALIFICATION_ONLY"
    assert set(proof.diagnostic_snapshot_bindings) == {"2", "4"}
    assert proof.diagnostic_snapshot_bindings["2"]["transcript_checkpoint"] == asdict(
        first.checkpoint
    )
    owner = first.owner()
    assert owner is observer
    owner.validate_snapshot(first, replay, first.view)
    with pytest.raises(ReplayCursorValidationError, match="another issuer or view"):
        owner.validate_snapshot(first, _Replay(_typed_steps()), first.view)
    with pytest.raises(ReplayCursorValidationError, match="another issuer or view"):
        owner.validate_snapshot(first, replay, second.view)
    forged = replace(first, binding=dict(first.binding) | {"raw_cutoff": 4})
    with pytest.raises(ReplayCursorValidationError, match="no observer mint binding"):
        owner.validate_snapshot(forged, replay, first.view)
    with pytest.raises(TypeError, match="cannot be copied"):
        import copy

        copy.copy(first)
    with pytest.raises(TypeError, match="cannot be copied"):
        import copy

        copy.deepcopy(first)
    with pytest.raises(TypeError, match="cannot be serialized"):
        import pickle

        pickle.dumps(first)


def test_incremental_observer_rejects_future_reordered_and_wrong_lineage_emissions() -> None:
    replay = _Replay(_typed_steps())
    observer = qualification._IncrementalDiagnosticObserver(replay)
    first = replay.step()
    assert first is not None
    with pytest.raises(ReplayCursorValidationError, match="reordered raw step"):
        observer.observe_step(replay, first, expected_raw_sequence=2)

    wrong_replay = _Replay(_typed_steps())
    wrong_observer = qualification._IncrementalDiagnosticObserver(wrong_replay)
    step = wrong_replay.step()
    assert step is not None
    future = _typed_record(
        2,
        0,
        NormalizedIndexPrice(record_type="index_price", index_name="btc_usdc", price=Decimal("99")),
    )
    with pytest.raises(ReplayCursorValidationError, match="future, foreign, or reordered"):
        wrong_observer.observe_step(
            wrong_replay,
            _Step(step.raw_record, (future,)),
            expected_raw_sequence=1,
        )

    ordered_replay = _Replay(_typed_steps())
    ordered_observer = qualification._IncrementalDiagnosticObserver(ordered_replay)
    for expected in (1, 2):
        prior = ordered_replay.step()
        assert prior is not None
        ordered_observer.observe_step(ordered_replay, prior, expected_raw_sequence=expected)
    reordered = ordered_replay.step()
    assert reordered is not None
    with pytest.raises(ReplayCursorValidationError, match="future, foreign, or reordered"):
        ordered_observer.observe_step(
            ordered_replay,
            _Step(reordered.raw_record, tuple(reversed(reordered.normalized_records))),
            expected_raw_sequence=3,
        )


def test_step_emission_order_allows_filtered_original_item_index_gaps() -> None:
    raw = _Raw(
        record_sequence=1,
        capture_session_id="session-fixture",
        record_type="market_data",
        payload_text="filtered source-array items",
    )
    records = (
        _typed_record(
            1,
            0,
            NormalizedInstrument(
                record_type="instrument",
                instrument_id="BTC-01JAN27-100-C",
                product_kind="option",
            ),
        ),
        _typed_record(
            1,
            2,
            NormalizedInstrument(
                record_type="instrument",
                instrument_id="BTC-01JAN27-110-C",
                product_kind="option",
            ),
        ),
    )
    replay = _Replay((_Step(raw, records),))
    observer = qualification._IncrementalDiagnosticObserver(replay)
    proof = qualification._traverse(
        replay,
        traversal=1,
        cutoffs=(1,),
        diagnostics=lambda *_args: {
            "diagnostic_disposition": "QUALIFICATION_ONLY",
            "orders_sent": False,
        },
        diagnostic_observer=observer,
    )
    assert proof.normalized_emissions == 2
    assert tuple(
        record.item_index for record in observer.accumulator.freeze().projections["execution_000f"]
    ) == (0, 2)


def test_observation_reduction_preserves_gap_history_order_and_omission_changes_state() -> None:
    records = tuple(record for step in _typed_steps() for record in step.normalized_records)
    full = qualification._DiagnosticObservationAccumulator()
    for record in records:
        full.add(record)
    omitted = qualification._DiagnosticObservationAccumulator()
    for record in records:
        if not isinstance(record.payload, NormalizedCaptureEvent):
            omitted.add(record)
    complete_state = full.freeze()
    omitted_state = omitted.freeze()
    assert tuple(item.record_id for item in complete_state.projections["p_star"]) == tuple(
        record.record_id
        for record in records
        if isinstance(record.payload, (NormalizedIndexPrice, NormalizedCaptureEvent))
    )
    assert len(complete_state.projections["p_star"]) == 3
    assert len(omitted_state.projections["p_star"]) == 2
    assert complete_state.option_metadata["BTC-01JAN27-100-C"].min_trade_amount == Decimal("0.01")
    assert complete_state.projections["q"][0] is records[2]
    assert complete_state.projections["execution_000f"][-1] is records[-1]


def test_timeout_cancellation_and_incomplete_results_are_never_pass(tmp_path: Path) -> None:
    with pytest.raises(TimeoutError, match="time budget"):
        qualification._check_interruption(deadline=0.0)
    with pytest.raises(InterruptedError, match="cancelled"):
        qualification._check_interruption(cancellation_requested=lambda: True)
    with pytest.raises(TimeoutError, match="time budget"):
        qualification._traverse(_Replay(_fixture_steps()), traversal=1, deadline=0.0)
    with pytest.raises(InterruptedError, match="cancelled"):
        qualification._traverse(
            _Replay(_fixture_steps()),
            traversal=1,
            cancellation_requested=lambda: True,
        )

    timeout = qualification._failure_receipt(
        task_id="fixture", stage="TRAVERSAL_A", exc=TimeoutError("expired"), elapsed_seconds=1
    )
    cancelled = qualification._failure_receipt(
        task_id="fixture",
        stage="TRAVERSAL_A",
        exc=KeyboardInterrupt(),
        elapsed_seconds=1,
    )
    async_cancelled = qualification._failure_receipt(
        task_id="fixture",
        stage="TRAVERSAL_A",
        exc=asyncio.CancelledError(),
        elapsed_seconds=1,
    )
    failed = qualification._failure_receipt(
        task_id="fixture",
        stage="TRAVERSAL_A",
        exc=RuntimeError("missing witness"),
        elapsed_seconds=1,
    )
    assert timeout["result"] == cancelled["result"] == "INCOMPLETE"
    assert async_cancelled["result"] == "INCOMPLETE"
    assert failed["result"] == "FAIL"
    receipt_path = tmp_path / "test-failure-receipt.json"
    qualification._atomic_json(receipt_path, cancelled)
    assert json.loads(receipt_path.read_text(encoding="utf-8"))["result"] == "INCOMPLETE"


def test_external_deadline_and_elapsed_use_shared_performance_clock_origin(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now_ns = {"value": 10_000_000_000}
    monkeypatch.setattr(qualification, "_deadline_clock_ns", lambda: now_ns["value"])
    monkeypatch.setattr(qualification.time, "monotonic", lambda: 1_000_000_000.0)

    qualification._check_interruption(deadline=11.0)
    assert qualification._elapsed_ns_since(9_000_000_000) == 1_000_000_000

    now_ns["value"] = 12_000_000_000
    with pytest.raises(TimeoutError, match="time budget"):
        qualification._check_interruption(deadline=11.0)


def test_source_file_hash_corruption_is_detected(tmp_path: Path) -> None:
    root = tmp_path.resolve() / "source-fixture"
    root.mkdir()
    (root / "chunk-1.jsonl").write_bytes(b"valid\n")
    expected = {"chunk-1.jsonl": hashlib.sha256(b"valid\n").hexdigest()}
    hashes, sizes = qualification._verify_file_tree(root, expected)
    assert hashes["chunk-1.jsonl"] == expected["chunk-1.jsonl"]
    assert sizes["chunk-1.jsonl"] == 6

    (root / "chunk-1.jsonl").write_bytes(b"tamper\n")
    with pytest.raises(CaptureIntegrityError, match="hash mismatch"):
        qualification._verify_file_tree(root, expected)


def test_spool_file_corruption_is_detected_before_or_after_qualification(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    writer = CaptureSessionWriter(
        tmp_path,
        session_id="r4b1-spool-fixture",
        capture_config_hash="a" * 64,
        capture_software_commit="fixture",
        source_methods=(),
    )
    writer.append_lifecycle("FIXTURE", details={"text": 'Unicode Ω and escaped "JSON"'})
    writer.stop()
    writer.seal()

    published: list[_VerifiedReplaySource] = []
    original_publish = ReplaySpoolBuilder.publish

    def capture_publish(builder: ReplaySpoolBuilder, **kwargs: Any) -> _VerifiedReplaySource:
        source = original_publish(builder, **kwargs)
        published.append(source)
        return source

    monkeypatch.setattr(ReplaySpoolBuilder, "publish", capture_publish)
    VerifiedReplaySession.from_directory(writer.directory)
    assert len(published) == 1
    source = published[0]
    before = qualification._spool_snapshot(writer.directory.resolve(), source)
    assert before["raw_record_count"] > 0
    assert qualification._spool_snapshot(writer.directory.resolve(), source) == before

    manifest_path = source.root / "spool-manifest.json"
    original_manifest_bytes = manifest_path.read_bytes()
    changed_manifest = json.loads(original_manifest_bytes)
    changed_manifest["source_methods"] = ["untrusted.method"]
    manifest_path.write_bytes((canonical_json(changed_manifest) + "\n").encode("utf-8"))
    with pytest.raises(CaptureIntegrityError, match="identity, count, or layout mismatch"):
        qualification._spool_snapshot(writer.directory.resolve(), source)
    manifest_path.write_bytes(original_manifest_bytes)

    artifact_name = next(name for name in before["files"] if name != "spool-manifest.json")
    artifact_path = source.root / artifact_name
    original = artifact_path.read_bytes()
    artifact_path.write_bytes(bytes([original[0] ^ 1]) + original[1:])
    with pytest.raises(CaptureIntegrityError, match="authentication failed"):
        qualification._spool_snapshot(writer.directory.resolve(), source)
