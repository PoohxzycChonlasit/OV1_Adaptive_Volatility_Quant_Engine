from __future__ import annotations

import asyncio
import hashlib
import json
import os
import threading
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

import pytest

from ov1.accounting.paper_ledger import PaperJournal
from ov1.config.settings import Settings
from ov1.domain.enums import OrderMode, OrderSide
from ov1.domain.models import OrderIntent
from ov1.execution.eth_usdc_options_paper import EthUsdcPaperSettings
from ov1.execution.paper import (
    CONTROLLED_SYNTHETIC_FIXTURE_LABEL,
    PAPER_PUBLIC_MARKET_LABEL,
    SYNTHETIC_LONG_CALL_INSTRUMENT,
    SYNTHETIC_STRATEGY_ID,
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
    freeze_candidate,
)
from ov1.market.deribit.eth_usdc_options_stream import (
    BookStreamCaps,
    BookStreamFrameReceipt,
    StreamBookState,
    TEMPORAL_QUALITY_EVENT_ORDERED,
    ValidatedBookEvent,
    collect_one_public_book_session,
)
from ov1.runtime.eth_usdc_options_paper import (
    NON_ALPHA_ENGINEERING_PROBE,
    EthUsdcPublicCycleError,
    EthUsdcPublicSnapshot,
    evaluate_validated_stream_event_once,
    persist_mandatory_receipt,
)
from ov1.runtime.store import RuntimeStore
from ov1.runtime.supervisor import (
    OFFLINE_PAPER_RUNTIME,
    OwnerRuntimeState,
    RuntimeOperationError,
    RuntimeSupervisor,
)
from tools.ov1_eth_usdc_options_book_stream_008 import _event_clock_validation

D = Decimal
INSTRUMENT_NAME = "ETH_USDC-5NOV26-2420-C"
CHANNEL = f"book.{INSTRUMENT_NAME}.100ms"
REQUEST_ID = 1700000000000000


def _authorization_expiry_utc() -> datetime:
    return datetime.now(UTC) + timedelta(minutes=5)


def _instrument() -> EthUsdcInstrument:
    expiry = datetime(2026, 11, 5, 8, 0, tzinfo=UTC)
    expiry_ms = int(expiry.timestamp() * 1000)
    return EthUsdcInstrument.from_api(
        {
            "instrument_name": INSTRUMENT_NAME,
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
            "expiration_timestamp": expiry_ms,
            "contract_size": D("1"),
            "min_trade_amount": D("0.1"),
            "tick_size": D("0.2"),
            "tick_size_steps": [],
            "taker_commission": D("0.0003"),
        }
    )


def _candidate(instrument: EthUsdcInstrument) -> FrozenEthUsdcCandidate:
    return FrozenEthUsdcCandidate(
        instrument=instrument,
        forward_index_usdc_per_eth=D("2286.46"),
        selection_cutoff_utc=datetime(2026, 11, 4, 7, 0, tzinfo=UTC),
        threshold_usdc_per_eth=D("2400.7830"),
        inventory_body_sha256="a" * 64,
        eligible_call_count=1,
        index_body_sha256="b" * 64,
        index_requested_at_utc=datetime(2026, 11, 4, 6, 59, 59, tzinfo=UTC),
        index_received_at_utc=datetime(2026, 11, 4, 6, 59, 59, 500_000, tzinfo=UTC),
    )


def _snapshot(
    *,
    change_id: int = 105,
    age_ms: int = 100,
    age_uncertainty_ms: int = 20,
    clock_validation: str = "PASS",
    ask: Decimal | None = None,
    ask_depth: Decimal | None = None,
) -> EthUsdcPublicSnapshot:
    ask = D("12") if ask is None else ask
    ask_depth = D("1") if ask_depth is None else ask_depth
    instrument = _instrument()
    event_time = datetime.now(UTC) - timedelta(milliseconds=25)
    venue_ms = int(event_time.timestamp() * 1000)
    local_received = event_time + timedelta(milliseconds=25)
    response_hash = f"{change_id:064x}"
    book = EthUsdcOrderBook(
        instrument_name=INSTRUMENT_NAME,
        state="open",
        venue_timestamp_utc=event_time,
        local_requested_at_utc=local_received - timedelta(milliseconds=100),
        local_received_at_utc=local_received,
        change_id=change_id,
        bids=(EthUsdcPriceLevel(D("10"), D("1")),),
        asks=(EthUsdcPriceLevel(ask, ask_depth),),
        source_response_sha256=response_hash,
        continuity_state="WS_CONTIGUOUS_CHANGE_ID",
        temporal_quality=TEMPORAL_QUALITY_EVENT_ORDERED,
        source_payload_sha256=response_hash,
    )
    return EthUsdcPublicSnapshot(
        candidate=_candidate(instrument),
        instrument=instrument,
        book=book,
        index_price_usdc_per_eth=D("2286.46"),
        selection_server_time_ms=venue_ms,
        book_server_time_ms=venue_ms + age_ms,
        source_identity="d" * 64,
        requests=(),
        response_body_bytes=0,
        freshness_diagnostic={
            "validation": "PASS" if clock_validation == "PASS" else "FAIL",
            "reason_code": None if clock_validation == "PASS" else "CLOCK_INVALID",
            "accepted_freshness_threshold_ms": 2_000,
            "observation_classification": "OBSERVED_UNQUALIFIED",
            "actionability_classification": "ACTIONABLE_VERIFIED",
            "actionability_reason_codes": [],
            "market_data_provenance": CONTROLLED_SYNTHETIC_FIXTURE_LABEL,
            "market_source_identity_sha256": "d" * 64,
            "temporal_quality": TEMPORAL_QUALITY_EVENT_ORDERED,
            "clock_bound_qualification": "CONTROLLED_SYNTHETIC_FIXTURE",
            "book_continuity": "WS_CONTIGUOUS_CHANGE_ID",
            "incremental_update_count": 1,
            "final_event_age_ms": age_ms,
            "final_change_id": change_id,
            "final_timestamp_ms": venue_ms,
            "clock_validation": {"validation": clock_validation},
            "event_clock_mode": "EVENT_PROCESSING",
            "event_age_uncertainty_ms": age_uncertainty_ms,
            "stream_event_sha256": "e" * 64,
            "event_idempotency_key": f"{change_id:032x}",
        },
    )


def _snapshot_for_stream_event(event: ValidatedBookEvent) -> EthUsdcPublicSnapshot:
    instrument = _instrument()
    timestamp_ms = event.receipt.timestamp_ms
    assert timestamp_ms is not None
    venue_time = datetime(1970, 1, 1, tzinfo=UTC) + timedelta(milliseconds=timestamp_ms)
    received_at = datetime.fromisoformat(event.receipt.received_at_utc.replace("Z", "+00:00"))
    book = EthUsdcOrderBook(
        instrument_name=instrument.instrument_name,
        state="open",
        venue_timestamp_utc=venue_time,
        local_requested_at_utc=received_at - timedelta(milliseconds=100),
        local_received_at_utc=received_at,
        change_id=event.book.change_id,
        bids=event.book.bids,
        asks=event.book.asks,
        source_response_sha256=event.receipt.payload_sha256,
        continuity_state="WS_CONTIGUOUS_CHANGE_ID",
        temporal_quality=event.book.temporal_quality,
        temporal_quality_reason_code=event.book.temporal_quality_reason_code,
        source_payload_sha256=event.book.source_payload_sha256,
        temporal_quality_trigger_payload_sha256=event.book.temporal_quality_trigger_payload_sha256,
    )
    return EthUsdcPublicSnapshot(
        candidate=_candidate(instrument),
        instrument=instrument,
        book=book,
        index_price_usdc_per_eth=D("2286.46"),
        selection_server_time_ms=timestamp_ms - 1_000,
        book_server_time_ms=timestamp_ms + 100,
        source_identity="d" * 64,
        requests=(),
        response_body_bytes=0,
        freshness_diagnostic={
            "validation": "PASS",
            "reason_code": None,
            "accepted_freshness_threshold_ms": 2_000,
            "temporal_quality": event.book.temporal_quality,
            "observation_classification": "OBSERVED_UNQUALIFIED",
            "actionability_classification": "ACTIONABLE_VERIFIED",
            "actionability_reason_codes": [],
            "market_data_provenance": CONTROLLED_SYNTHETIC_FIXTURE_LABEL,
            "market_source_identity_sha256": "d" * 64,
            "clock_bound_qualification": "CONTROLLED_SYNTHETIC_FIXTURE",
            "book_continuity": "WS_CONTIGUOUS_CHANGE_ID",
            "incremental_update_count": event.incremental_update_count,
            "final_event_age_ms": 100,
            "final_change_id": event.book.change_id,
            "final_timestamp_ms": timestamp_ms,
            "clock_validation": {"validation": "PASS"},
            "event_clock_mode": "EVENT_PROCESSING",
            "event_age_uncertainty_ms": 20,
            "stream_event_sha256": "e" * 64,
            "event_idempotency_key": f"{event.book.change_id:032x}",
        },
    )


def test_observation_only_snapshot_cannot_reach_strategy_evaluator(tmp_path: Path) -> None:
    snapshot = _snapshot()
    diagnostic = dict(snapshot.freshness_diagnostic)
    diagnostic.update(
        {
            "actionability_classification": "ACTIONABILITY_BLOCKED",
            "actionability_reason_codes": ["CLOCK_DRIFT_BOUND_UNKNOWN"],
        }
    )
    blocked = replace(snapshot, freshness_diagnostic=diagnostic)
    journal = _journal(tmp_path / "observation-only.sqlite3", "observation-only-gate")

    with pytest.raises(EthUsdcPublicCycleError, match="continuity and freshness admission"):
        evaluate_validated_stream_event_once(
            blocked,
            settings=EthUsdcPaperSettings(),
            journal=journal,
            evidence_directory=tmp_path / "observation-only-evidence",
            mission_id="OV1_ETH_USDC_EVENT_DRIVEN_PAPER_GATE_009",
        )

    assert journal.state().cash_balance == D("100")
    assert journal.state().aggregate_risk_exposure_usdc == 0
    assert not any(event.event_type == "PAPER_DECISION" for event in journal.events())
    assert not any(event.event_type == "PAPER_BUY_OPEN" for event in journal.events())


def test_public_snapshot_without_authoritative_clock_bound_is_non_actionable(
    tmp_path: Path,
) -> None:
    snapshot = _snapshot()
    diagnostic = dict(snapshot.freshness_diagnostic)
    diagnostic.update(
        {
            "market_data_provenance": "REAL_PUBLIC_MARKET_OBSERVATION",
            "clock_bound_qualification": None,
            "event_age_upper_bound_ms": None,
        }
    )
    unqualified_public = replace(snapshot, freshness_diagnostic=diagnostic)
    journal = _journal(tmp_path / "public-clock-unqualified.sqlite3", "public-clock-unqualified")

    with pytest.raises(EthUsdcPublicCycleError, match="continuity and freshness admission"):
        evaluate_validated_stream_event_once(
            unqualified_public,
            settings=EthUsdcPaperSettings(),
            journal=journal,
            evidence_directory=tmp_path / "public-clock-unqualified-evidence",
            mission_id="OV1_ETH_USDC_EVENT_DRIVEN_PAPER_GATE_009",
        )

    assert journal.state().cash_balance == D("100")
    assert journal.state().aggregate_risk_exposure_usdc == 0
    assert not any(event.event_type == "PAPER_DECISION" for event in journal.events())
    assert not any(event.event_type == "PAPER_BUY_OPEN" for event in journal.events())


def _journal(path: Path, name: str = "mission009-test") -> PaperJournal:
    return PaperJournal(
        path,
        session_id=name,
        fixture_id=f"{name}-fixture",
        starting_cash=D("100"),
    )


def _utc_text(value: datetime) -> str:
    return value.astimezone(UTC).isoformat(timespec="microseconds").replace("+00:00", "Z")


def _clock_response(
    *,
    sequence: int,
    requested: datetime,
    received: datetime,
    server_time_ms: int,
) -> PublicJsonRpcResponse:
    request = PublicRequestEvidence(
        sequence=sequence,
        method="public/get_time",
        params={},
        request_url="https://www.deribit.com/api/v2/public/get_time",
        requested_at_utc=_utc_text(requested),
        received_at_utc=_utc_text(received),
        http_status=200,
        body_bytes=64,
        complete=True,
        body_sha256=f"{sequence:064x}",
        content_encoding=None,
    )
    return PublicJsonRpcResponse(request=request, result=server_time_ms)


def _clock_event(
    base: datetime,
    *,
    event_timestamp_ms: int,
    utc_processing_ms: int = 10,
    monotonic_processing_ms: int = 10,
) -> ValidatedBookEvent:
    received = base + timedelta(milliseconds=200)
    receipt = BookStreamFrameReceipt(
        sequence=3,
        payload_bytes=64,
        payload_sha256="a" * 64,
        received_at_utc=_utc_text(received),
        received_monotonic_ns=2_000_000,
        frame_kind="book_change",
        channel=CHANNEL,
        instrument_name=INSTRUMENT_NAME,
        message_type="change",
        change_id=101,
        prev_change_id=100,
        timestamp_ms=event_timestamp_ms,
        accepted=True,
        rejection_code=None,
    )
    return ValidatedBookEvent(
        receipt=receipt,
        book=StreamBookState(
            instrument_name=INSTRUMENT_NAME,
            timestamp_ms=event_timestamp_ms,
            change_id=101,
            bids=(EthUsdcPriceLevel(D("10"), D("1")),),
            asks=(EthUsdcPriceLevel(D("12"), D("1")),),
            temporal_quality=TEMPORAL_QUALITY_EVENT_ORDERED,
            source_payload_sha256="a" * 64,
        ),
        incremental_update_count=1,
        sequence_continuity_verified=True,
        processed_at_utc=_utc_text(base + timedelta(milliseconds=200 + utc_processing_ms)),
        processed_monotonic_ns=2_000_000 + monotonic_processing_ms * 1_000_000,
        subscription_sent_at_utc=_utc_text(base - timedelta(milliseconds=500)),
        connection_liveness="WEBSOCKET_OPEN",
    )


class _FakeSocket:
    def __init__(self, frames: list[bytes]):
        self.frames = frames
        self.sent: list[str] = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        return None

    async def send(self, text: str) -> None:
        self.sent.append(text)

    async def recv(self) -> bytes:
        if not self.frames:
            raise TimeoutError
        return self.frames.pop(0)


def _ack() -> bytes:
    return json.dumps(
        {"jsonrpc": "2.0", "id": REQUEST_ID, "result": [CHANNEL]}, separators=(",", ":")
    ).encode()


def _notification(*, kind: str, change_id: int, prev_change_id: int | None = None) -> bytes:
    data = {
        "instrument_name": INSTRUMENT_NAME,
        "type": kind,
        "timestamp": int(datetime.now(UTC).timestamp() * 1000),
        "change_id": change_id,
        "bids": [["new", 10, 1]] if kind == "snapshot" else [["change", 10, 1.1]],
        "asks": [["new", 12, 1]] if kind == "snapshot" else [["change", 12, 1]],
    }
    if prev_change_id is not None:
        data["prev_change_id"] = prev_change_id
    return json.dumps(
        {"jsonrpc": "2.0", "method": "subscription", "params": {"channel": CHANNEL, "data": data}},
        separators=(",", ":"),
    ).encode()


def test_event_clock_bracket_keeps_transport_event_age_and_uncertainty_separate() -> None:
    base = datetime.now(UTC).replace(microsecond=0)
    before_requested = base
    before_received = base + timedelta(milliseconds=100)
    event_received = base + timedelta(milliseconds=200)
    after_requested = base + timedelta(milliseconds=250)
    after_received = base + timedelta(milliseconds=350)
    evaluation_at = base + timedelta(milliseconds=370)
    before_server_ms = int((base + timedelta(milliseconds=60)).timestamp() * 1000)
    after_server_ms = int((base + timedelta(milliseconds=310)).timestamp() * 1000)
    event_timestamp_ms = int(event_received.timestamp() * 1000)
    before = _clock_response(
        sequence=1,
        requested=before_requested,
        received=before_received,
        server_time_ms=before_server_ms,
    )
    after = _clock_response(
        sequence=2,
        requested=after_requested,
        received=after_received,
        server_time_ms=after_server_ms,
    )

    valid = _event_clock_validation(
        before,
        after,
        _clock_event(base, event_timestamp_ms=event_timestamp_ms),
        evaluation_at_utc=evaluation_at,
    )
    assert valid["validation"] == "PASS"
    assert valid["freshness_pass"] is True
    assert D(str(valid["transport_latency_ms"])) == D("10")
    assert D(str(valid["event_processing_latency_ms"])) == D("10")
    assert D(str(valid["event_processing_utc_elapsed_ms"])) == D("10")
    assert D(str(valid["event_processing_clock_discrepancy_ms"])) == D("0")
    assert int(valid["event_age_with_uncertainty_ms"].split(".")[0]) <= 2_000

    future_event = _event_clock_validation(
        before,
        after,
        _clock_event(
            base,
            event_timestamp_ms=int((base + timedelta(milliseconds=500)).timestamp() * 1000),
        ),
        evaluation_at_utc=evaluation_at,
    )
    assert future_event["validation"] == "FAIL"
    assert future_event["reason_code"] == "EVENT_TIMESTAMP_IN_FUTURE"
    assert future_event["freshness_pass"] is False


def test_event_clock_freshness_boundary_is_inclusive_at_age_plus_uncertainty_2000_ms() -> None:
    base = datetime.now(UTC).replace(microsecond=0)
    before = _clock_response(
        sequence=1,
        requested=base,
        received=base,
        server_time_ms=int(base.timestamp() * 1000),
    )
    after_at = base + timedelta(milliseconds=2_050)
    after = _clock_response(
        sequence=2,
        requested=after_at,
        received=after_at,
        server_time_ms=int(after_at.timestamp() * 1000),
    )
    evaluation_at = base + timedelta(milliseconds=2_100)

    exact_boundary = _event_clock_validation(
        before,
        after,
        _clock_event(
            base,
            event_timestamp_ms=int((base + timedelta(milliseconds=201)).timestamp() * 1000),
        ),
        evaluation_at_utc=evaluation_at,
    )
    one_ms_over = _event_clock_validation(
        before,
        after,
        _clock_event(
            base,
            event_timestamp_ms=int((base + timedelta(milliseconds=200)).timestamp() * 1000),
        ),
        evaluation_at_utc=evaluation_at,
    )

    assert exact_boundary["event_age_at_evaluation_ms"] == 1_899
    assert D(str(exact_boundary["event_age_uncertainty_ms"])) == D("101")
    assert D(str(exact_boundary["event_age_with_uncertainty_ms"])) == D("2000")
    assert exact_boundary["freshness_pass"] is True
    assert one_ms_over["event_age_at_evaluation_ms"] == 1_900
    assert D(str(one_ms_over["event_age_with_uncertainty_ms"])) == D("2001")
    assert one_ms_over["freshness_pass"] is False


def test_monotonic_utc_disagreement_adds_uncertainty_without_relaxing_freshness() -> None:
    base = datetime.now(UTC).replace(microsecond=0)
    before = _clock_response(
        sequence=1,
        requested=base,
        received=base + timedelta(milliseconds=100),
        server_time_ms=int((base + timedelta(milliseconds=60)).timestamp() * 1000),
    )
    after = _clock_response(
        sequence=2,
        requested=base + timedelta(milliseconds=250),
        received=base + timedelta(milliseconds=350),
        server_time_ms=int((base + timedelta(milliseconds=310)).timestamp() * 1000),
    )
    evaluation_at = base + timedelta(milliseconds=370)

    # This reproduces Mission 010: UTC logs zero receipt-to-processing elapsed
    # time while the monotonic clock measures 31 ms.
    observed_disagreement = _event_clock_validation(
        before,
        after,
        _clock_event(
            base,
            event_timestamp_ms=int((base + timedelta(milliseconds=200)).timestamp() * 1000),
            utc_processing_ms=0,
            monotonic_processing_ms=31,
        ),
        evaluation_at_utc=evaluation_at,
    )
    assert D(str(observed_disagreement["event_processing_utc_elapsed_ms"])) == D("0")
    assert D(str(observed_disagreement["event_processing_latency_ms"])) == D("31")
    assert D(str(observed_disagreement["event_processing_clock_discrepancy_ms"])) == D("31")
    assert observed_disagreement["freshness_pass"] is True

    # Without the extra 31 ms uncertainty this observation is inside the 2 s
    # threshold; with it, the unchanged threshold fails closed.
    near_limit = _event_clock_validation(
        before,
        after,
        _clock_event(
            base,
            event_timestamp_ms=int((base - timedelta(milliseconds=1_440)).timestamp() * 1000),
            utc_processing_ms=0,
            monotonic_processing_ms=31,
        ),
        evaluation_at_utc=evaluation_at,
    )
    assert near_limit["validation"] == "PASS"
    assert D(str(near_limit["event_age_with_uncertainty_ms"])) > D("2000")
    assert near_limit["freshness_pass"] is False


def test_mission_009_can_freeze_candidate_before_any_option_quote(tmp_path: Path) -> None:
    target = tmp_path / "candidate-freeze.json"
    freeze_candidate(
        _candidate(_instrument()),
        target,
        repository_root=tmp_path / "repository",
        mission_id="OV1_ETH_USDC_EVENT_DRIVEN_PAPER_GATE_009",
    )

    payload = json.loads(target.read_text(encoding="utf-8"))
    assert payload["mission_id"] == "OV1_ETH_USDC_EVENT_DRIVEN_PAPER_GATE_009"
    assert payload["instrument"]["instrument_name"] == INSTRUMENT_NAME
    assert payload["option_price_inspected_before_freeze"] is False


def test_validated_update_is_delivered_inside_receive_loop_and_can_stop_it() -> None:
    extra_update = _notification(kind="change", change_id=102, prev_change_id=101)
    socket = _FakeSocket(
        [
            _ack(),
            _notification(kind="snapshot", change_id=100),
            _notification(kind="change", change_id=101, prev_change_id=100),
            extra_update,
        ]
    )
    events: list[ValidatedBookEvent] = []

    async def evaluate(event: ValidatedBookEvent) -> str | None:
        events.append(event)
        if event.receipt.frame_kind == "book_change":
            return "PAPER_DECISION_DURABLE"
        return None

    class _Factory:
        def __call__(self, *_args, **_kwargs):
            return socket

    transcript = asyncio.run(
        collect_one_public_book_session(
            _instrument(),
            authorization_expires_at_utc=_authorization_expiry_utc(),
            request_id=REQUEST_ID,
            caps=BookStreamCaps(
                max_session_seconds=1, max_received_messages=10, max_total_payload_bytes=100_000
            ),
            websocket_connect=_Factory(),
            on_validated_event=evaluate,
        )
    )

    assert len(events) == 2, (
        transcript.failure_code,
        [item.to_dict() for item in transcript.frame_receipts],
    )
    assert events[-1].sequence_continuity_verified is True
    assert events[-1].book.change_id == 101
    assert events[-1].receipt.change_id == 101
    assert events[-1].receipt.received_monotonic_ns <= events[-1].processed_monotonic_ns
    assert events[-1].session_remaining_seconds > 0
    assert transcript.stop_reason == "EVENT_HANDLER_STOP:PAPER_DECISION_DURABLE"
    assert transcript.received_message_count == 3  # The queued update was never consumed.
    assert events[0].connection_liveness == "APPLICATION_FRAME_RECEIVED_ON_ACTIVE_SESSION"


def test_open_stream_without_updates_is_not_called_disconnected() -> None:
    socket = _FakeSocket([_ack(), _notification(kind="snapshot", change_id=130)])
    events: list[ValidatedBookEvent] = []

    class _Factory:
        def __call__(self, *_args, **_kwargs):
            return socket

    transcript = asyncio.run(
        collect_one_public_book_session(
            _instrument(),
            authorization_expires_at_utc=_authorization_expiry_utc(),
            request_id=REQUEST_ID,
            caps=BookStreamCaps(
                max_session_seconds=0.1,
                max_received_messages=10,
                max_total_payload_bytes=100_000,
            ),
            websocket_connect=_Factory(),
            on_validated_event=events.append,
        )
    )

    assert transcript.failure_code is None
    assert transcript.incremental_update_count == 0
    assert transcript.stop_reason == "SESSION_TIME_LIMIT"
    assert len(events) == 1
    assert events[0].receipt.frame_kind == "book_snapshot"
    assert events[0].sequence_continuity_verified is False
    assert events[0].connection_liveness == "APPLICATION_FRAME_RECEIVED_ON_ACTIVE_SESSION"


def test_fresh_stream_update_reaches_paper_runtime_before_session_end(tmp_path: Path) -> None:
    socket = _FakeSocket(
        [
            _ack(),
            _notification(kind="snapshot", change_id=120),
            _notification(kind="change", change_id=121, prev_change_id=120),
            _notification(kind="change", change_id=122, prev_change_id=121),
        ]
    )
    journal = _journal(tmp_path / "paper.sqlite3", "event-coupled")
    paper_results = []

    async def evaluate(event: ValidatedBookEvent) -> str | None:
        if event.receipt.frame_kind == "book_snapshot":
            return None
        evaluation = evaluate_validated_stream_event_once(
            _snapshot_for_stream_event(event),
            settings=EthUsdcPaperSettings(),
            journal=journal,
            evidence_directory=tmp_path / "evidence",
        )
        paper_results.append(evaluation)
        return (
            "PAPER_DECISION_DURABLE"
            if evaluation.status == "DECISION_DURABLE"
            else "DUPLICATE_DECISION_ALREADY_DURABLE"
        )

    class _Factory:
        def __call__(self, *_args, **_kwargs):
            return socket

    transcript = asyncio.run(
        collect_one_public_book_session(
            _instrument(),
            authorization_expires_at_utc=_authorization_expiry_utc(),
            request_id=REQUEST_ID,
            caps=BookStreamCaps(
                max_session_seconds=1, max_received_messages=10, max_total_payload_bytes=100_000
            ),
            websocket_connect=_Factory(),
            on_validated_event=evaluate,
        )
    )
    assert transcript.stop_reason == "EVENT_HANDLER_STOP:PAPER_DECISION_DURABLE"
    assert transcript.received_message_count == 3
    assert [result.status for result in paper_results] == ["DECISION_DURABLE"]
    assert paper_results[0].decision == "NO_TRADE"
    assert journal.state().cash_balance == D("100")
    assert journal.state().position_quantity == D("0")
    assert sum(event.event_type == "PAPER_DECISION" for event in journal.events()) == 1
    assert sum(event.event_type == "PAPER_BUY_OPEN" for event in journal.events()) == 0


def test_fresh_event_records_normal_no_trade_and_journal_survives_restart(tmp_path: Path) -> None:
    path = tmp_path / "paper.sqlite3"
    journal = _journal(path)
    first = _snapshot()
    result = evaluate_validated_stream_event_once(
        first,
        settings=EthUsdcPaperSettings(),
        journal=journal,
        evidence_directory=tmp_path / "evidence",
    )

    assert result.status == "DECISION_DURABLE"
    assert result.decision == "NO_TRADE"
    assert result.reason == "NO_INDEPENDENT_STRATEGY_SIGNAL"
    assert journal.state().cash_balance == D("100")
    assert journal.state().position_quantity == D("0")
    public_decision = next(
        event for event in journal.events() if event.event_type == "PAPER_DECISION"
    )
    assert json.loads(public_decision.payload_json)["provenance"] == PAPER_PUBLIC_MARKET_LABEL
    assert not any(event.event_type == "PAPER_BUY_OPEN" for event in journal.events())
    recovered = _journal(path)
    durable_hash = recovered.state().last_hash
    duplicate = evaluate_validated_stream_event_once(
        first,
        settings=EthUsdcPaperSettings(),
        journal=recovered,
        evidence_directory=tmp_path / "evidence-restart",
    )
    assert duplicate.status == "DUPLICATE_NOOP"
    assert recovered.state().last_hash == durable_hash
    assert sum(event.event_type == "PAPER_DECISION" for event in recovered.events()) == 1
    assert sum(event.event_type == "PAPER_BUY_OPEN" for event in recovered.events()) == 0
    conflicting_source = replace(first, source_identity="f" * 64)
    with pytest.raises(ValueError, match="different source evidence"):
        evaluate_validated_stream_event_once(
            conflicting_source,
            settings=EthUsdcPaperSettings(),
            journal=recovered,
            evidence_directory=tmp_path / "evidence-conflict",
        )
    assert recovered.state().last_hash == durable_hash


def test_controlled_synthetic_event_keeps_provenance_distinct_from_probe_purpose(
    tmp_path: Path,
) -> None:
    journal = _journal(tmp_path / "paper.sqlite3", "controlled-synthetic")
    snapshot = _snapshot()
    result = evaluate_validated_stream_event_once(
        snapshot,
        settings=EthUsdcPaperSettings(),
        journal=journal,
        evidence_directory=tmp_path / "decision-evidence",
        market_provenance_label=CONTROLLED_SYNTHETIC_FIXTURE_LABEL,
    )

    assert result.status == "DECISION_DURABLE"
    decision = next(event for event in journal.events() if event.event_type == "PAPER_DECISION")
    payload = json.loads(decision.payload_json)
    assert payload["provenance"] == CONTROLLED_SYNTHETIC_FIXTURE_LABEL
    assert "experiment_purpose" not in payload
    receipt = next((tmp_path / "decision-evidence").glob("*-decision.json"))
    receipt_payload = json.loads(receipt.read_text(encoding="utf-8"))
    assert (
        receipt_payload["evidence"]["market_observation_provenance"]
        == CONTROLLED_SYNTHETIC_FIXTURE_LABEL
    )

    with pytest.raises(ValueError, match="different market provenance"):
        evaluate_validated_stream_event_once(
            snapshot,
            settings=EthUsdcPaperSettings(),
            journal=journal,
            evidence_directory=tmp_path / "decision-evidence-replay",
        )
    assert len(journal.events()) == 2  # SESSION_OPENED plus the original NO_TRADE.


def test_continuous_offline_runtime_recovers_idempotently_and_halts(tmp_path: Path) -> None:
    base_timestamp_ms = int(
        (datetime.now(UTC) - timedelta(milliseconds=500)).timestamp() * 1_000
    )

    def timed_notification(
        kind: str,
        change_id: int,
        *,
        prev_change_id: int | None = None,
        offset_ms: int,
    ) -> bytes:
        payload = json.loads(
            _notification(kind=kind, change_id=change_id, prev_change_id=prev_change_id)
        )
        payload["params"]["data"]["timestamp"] = base_timestamp_ms + offset_ms
        return json.dumps(payload, separators=(",", ":")).encode()

    fixture_frames = [
        _ack(),
        timed_notification(kind="snapshot", change_id=120, offset_ms=0),
        timed_notification(kind="change", change_id=121, prev_change_id=120, offset_ms=100),
        timed_notification(kind="change", change_id=122, prev_change_id=121, offset_ms=200),
        timed_notification(kind="change", change_id=123, prev_change_id=122, offset_ms=300),
        timed_notification(kind="change", change_id=124, prev_change_id=123, offset_ms=400),
    ]
    fixture_identity = hashlib.sha256(b"".join(fixture_frames)).hexdigest()
    socket = _FakeSocket(list(fixture_frames))
    runtime_root = tmp_path / "offline-runs"
    runtime_root.mkdir()
    run_directory = runtime_root / "run-001"
    run_directory.mkdir()
    paper_path = run_directory / "paper.sqlite3"
    session_id = f"runtime-{uuid4().hex}"
    journal = _journal(paper_path, session_id)
    runtime_store_path = tmp_path / "runtime-safety.sqlite3"
    reached_halt_point = threading.Event()
    worker_done = threading.Event()
    worker_failures: list[str] = []
    callback_failures: list[str] = []
    transcript_result = []
    timeline: list[dict[str, object]] = []
    final_snapshots: list[EthUsdcPublicSnapshot] = []
    supervisor: RuntimeSupervisor | None = None

    class _Factory:
        def __call__(self, *_args, **_kwargs):
            return socket

    def offline_worker() -> None:
        try:
            async def evaluate(event: ValidatedBookEvent) -> str | None:
                if event.incremental_update_count == 0:
                    return None
                event_snapshot = _snapshot_for_stream_event(event)
                snapshot = replace(
                    event_snapshot,
                    source_identity=fixture_identity,
                    freshness_diagnostic={
                        **event_snapshot.freshness_diagnostic,
                        "market_source_identity_sha256": fixture_identity,
                    },
                )
                paper_evaluation = evaluate_validated_stream_event_once(
                    snapshot,
                    settings=EthUsdcPaperSettings(),
                    journal=journal,
                    evidence_directory=run_directory / "decision-evidence",
                    market_provenance_label=CONTROLLED_SYNTHETIC_FIXTURE_LABEL,
                )
                if (
                    paper_evaluation.status != "DECISION_DURABLE"
                    or paper_evaluation.decision != "NO_TRADE"
                    or paper_evaluation.reason != "NO_INDEPENDENT_STRATEGY_SIGNAL"
                ):
                    raise AssertionError("normal runtime must persist NO_TRADE for this fixture")
                if supervisor is None or event.receipt.timestamp_ms is None:
                    raise AssertionError("runtime or venue event time is unavailable")
                decision_record = next(
                    (
                        item
                        for item in journal.events()
                        if item.event_type == "PAPER_DECISION"
                        and json.loads(item.payload_json).get("quote_id") == snapshot.quote_id
                    ),
                    None,
                )
                if decision_record is None:
                    raise AssertionError("the durable paper decision record is unavailable")
                decision_payload = json.loads(decision_record.payload_json)
                try:
                    runtime_projection = supervisor.process_offline_paper_decision(
                        journal=journal,
                        command=None,
                        session_id=journal.state().session_id,
                        quote_id=snapshot.quote_id,
                        action=paper_evaluation.decision,
                        reason_code=paper_evaluation.reason,
                        fixture_source_identity=fixture_identity,
                        quote_time_utc=datetime.fromisoformat(
                            decision_record.occurred_at_utc.replace("Z", "+00:00")
                        ),
                        provenance_label=decision_payload["provenance"],
                        decision_evidence_sha256=decision_payload.get(
                            "decision_evidence_sha256"
                        ),
                    )
                except Exception as exc:
                    callback_failures.append(f"{type(exc).__name__}: {exc}")
                    raise
                if not runtime_projection.already_applied:
                    raise AssertionError(
                        "runtime projection must reuse the durable journal decision"
                    )
                final_snapshots.append(snapshot)
                timeline.append(
                    {
                        "stream_sequence": event.receipt.sequence,
                        "frame_kind": event.receipt.frame_kind,
                        "instrument_name": event.receipt.instrument_name,
                        "change_id": event.receipt.change_id,
                        "previous_change_id": event.receipt.prev_change_id,
                        "venue_timestamp_ms": event.receipt.timestamp_ms,
                        "local_received_at_utc": event.receipt.received_at_utc,
                        "processed_at_utc": event.processed_at_utc,
                        "source_payload_sha256": event.receipt.payload_sha256,
                        "paper_status": paper_evaluation.status,
                        "paper_decision": paper_evaluation.decision,
                        "paper_reason": paper_evaluation.reason,
                        "paper_decision_event_sha256": paper_evaluation.decision_event_sha256,
                        "paper_decision_occurred_at_utc": decision_record.occurred_at_utc,
                        "paper_decision_provenance": decision_payload["provenance"],
                        "runtime_projection_already_applied": runtime_projection.already_applied,
                    }
                )
                if event.book.change_id == 123:
                    reached_halt_point.set()
                    while not supervisor.status()["emergency_stop_latched"]:
                        await asyncio.sleep(0.005)
                    return "EMERGENCY_STOP_LATCHED"
                return None

            transcript = asyncio.run(
                collect_one_public_book_session(
                    _instrument(),
                    authorization_expires_at_utc=_authorization_expiry_utc(),
                    request_id=REQUEST_ID,
                    caps=BookStreamCaps(
                        max_session_seconds=2,
                        max_received_messages=20,
                        max_total_payload_bytes=100_000,
                    ),
                    websocket_connect=_Factory(),
                    on_validated_event=evaluate,
                )
            )
            transcript_result.append(transcript)
        except Exception as exc:
            worker_failures.append(f"{type(exc).__name__}: {exc}")
        finally:
            worker_done.set()

    supervisor = RuntimeSupervisor(
        RuntimeStore(runtime_store_path),
        settings=Settings.for_no_order_runtime(),
        market_data_source=OFFLINE_PAPER_RUNTIME,
        market_data_source_identity=fixture_identity,
        offline_paper_worker=offline_worker,
        offline_paper_database_root=runtime_root,
        offline_paper_new_run=lambda: None,
    )
    supervisor.start()
    assert reached_halt_point.wait(timeout=5), (
        "bounded replay did not reach the halt checkpoint; "
        f"worker_done={worker_done.is_set()}, worker_failures={worker_failures}, "
        f"callback_failures={callback_failures}, "
        f"transcript={transcript_result[0].to_dict() if transcript_result else None}"
    )
    supervisor.emergency_stop()
    assert worker_done.wait(timeout=5), "runtime worker did not finish after Emergency Stop"
    assert not worker_failures
    assert len(transcript_result) == 1
    transcript = transcript_result[0]

    assert transcript.failure_code is None
    assert transcript.stop_reason == "EVENT_HANDLER_STOP:EMERGENCY_STOP_LATCHED"
    assert transcript.sequence_continuity_verified is True
    assert transcript.incremental_update_count == 3
    assert transcript.final_change_id == 123
    assert len(timeline) == 3
    assert [item["change_id"] for item in timeline] == [121, 122, 123]
    assert [item["previous_change_id"] for item in timeline] == [120, 121, 122]
    assert [item["stream_sequence"] for item in timeline] == sorted(
        item["stream_sequence"] for item in timeline
    )
    venue_times = [item["venue_timestamp_ms"] for item in timeline]
    assert all(
        left < right for left, right in zip(venue_times, venue_times[1:], strict=False)
    )
    assert [item["local_received_at_utc"] for item in timeline] == sorted(
        item["local_received_at_utc"] for item in timeline
    )
    assert all(item["paper_decision"] == "NO_TRADE" for item in timeline)
    assert all(
        item["paper_decision_provenance"] == CONTROLLED_SYNTHETIC_FIXTURE_LABEL
        for item in timeline
    )
    assert all(item["runtime_projection_already_applied"] is True for item in timeline)
    assert len(socket.frames) == 1  # Change 124 remained unconsumed after the halt.

    runtime_status = supervisor.status()
    assert runtime_status["state"] == OwnerRuntimeState.STOPPED.value
    assert runtime_status["emergency_stop_latched"] is True
    assert runtime_status["last_decision"] == "NO_TRADE"
    assert runtime_status["no_trade_reason"] == "NO_INDEPENDENT_STRATEGY_SIGNAL"
    assert runtime_status["execution_validated"] is False
    assert runtime_status["live_trading_enabled"] is False
    assert any(item["kind"] == "EMERGENCY_STOP" for item in supervisor.recent_events())
    assert any(item["kind"] == "STOP" for item in supervisor.recent_events())
    assert sum(
        item["kind"] == "PAPER_DECISION" for item in supervisor.recent_events()
    ) == 3

    state = journal.state()
    event_count_before_recovery = len(journal.events())
    assert state.initial_cash == D("100")
    assert state.cash_balance == D("100")
    assert state.available_cash_usdc == D("100")
    assert state.reserved_cash_usdc == D("0")
    assert state.position_quantity == D("0")
    assert state.cost_basis == D("0")
    assert state.realized_pnl == D("0")
    assert state.fees_paid == D("0")
    assert state.aggregate_risk_exposure_usdc == D("0")
    assert not any(event.event_type == "PAPER_BUY_OPEN" for event in journal.events())
    assert not any(event.event_type == "PAPER_ORDER_OPENED" for event in journal.events())

    recovered_journal = PaperJournal(paper_path)
    duplicate = evaluate_validated_stream_event_once(
        final_snapshots[-1],
        settings=EthUsdcPaperSettings(),
        journal=recovered_journal,
        evidence_directory=run_directory / "decision-evidence",
        market_provenance_label=CONTROLLED_SYNTHETIC_FIXTURE_LABEL,
    )
    assert duplicate.status == "DUPLICATE_NOOP"
    assert len(recovered_journal.events()) == event_count_before_recovery
    assert recovered_journal.state() == state

    restored_supervisor = RuntimeSupervisor(
        RuntimeStore(runtime_store_path),
        settings=Settings.for_no_order_runtime(),
        market_data_source=OFFLINE_PAPER_RUNTIME,
        market_data_source_identity=fixture_identity,
        offline_paper_worker=offline_worker,
        offline_paper_database_root=runtime_root,
        offline_paper_new_run=lambda: None,
    )
    assert restored_supervisor.status()["state"] == OwnerRuntimeState.STOPPED.value
    assert restored_supervisor.status()["emergency_stop_latched"] is True
    with pytest.raises(RuntimeOperationError, match="emergency stop is latched"):
        restored_supervisor.start()
    risk_attempt_at = datetime.now(UTC)
    risk_attempt_order = OrderIntent(
        intent_id=f"halt-check-{session_id}",
        strategy_id=SYNTHETIC_STRATEGY_ID,
        instrument=SYNTHETIC_LONG_CALL_INSTRUMENT,
        side=OrderSide.BUY,
        quantity=1.0,
        mode=OrderMode.PAPER,
        created_at=risk_attempt_at,
    )
    blocked_risk_attempt = PaperCommand(
        intent=PaperIntent(
            command_id=f"halt-check-command-{session_id}",
            fixture_id=state.fixture_id,
            order=risk_attempt_order,
            quantity=D("1"),
        ),
        fill=PaperFill(
            fill_id=f"halt-check-fill-{session_id}",
            intent_id=risk_attempt_order.intent_id,
            fixture_id=state.fixture_id,
            instrument=SYNTHETIC_LONG_CALL_INSTRUMENT,
            side=OrderSide.BUY,
            quantity=D("1"),
            price=D("10"),
            fee=D("0.10"),
            timestamp=risk_attempt_at,
        ),
    )
    with pytest.raises(
        RuntimeOperationError,
        match="emergency stop is latched; paper exposure is blocked",
    ):
        restored_supervisor.apply_synthetic_paper_command(
            recovered_journal, blocked_risk_attempt
        )
    assert len(recovered_journal.events()) == event_count_before_recovery
    assert recovered_journal.state() == state

    receipt = {
        "mission_id": "OV1_ETH_USDC_AUTONOMOUS_PAPER_RUNTIME_CANONICAL_EVIDENCE_REPLAY_001",
        "predecessor_mission_id": "OV1_ETH_USDC_AUTONOMOUS_PAPER_RUNTIME_NO_TRADE_001",
        "session_id": session_id,
        "classification": CONTROLLED_SYNTHETIC_FIXTURE_LABEL,
        "market_observation_provenance": CONTROLLED_SYNTHETIC_FIXTURE_LABEL,
        "experiment_purpose": NON_ALPHA_ENGINEERING_PROBE,
        "runtime_mode": "OFFLINE_PAPER_RUNTIME",
        "strategy_mode": "NO_TRADE",
        "product": "Deribit ETH_USDC Options",
        "network_requests": 0,
        "fixture_source": "synthetic local WebSocket messages; no market observations",
        "fixture_sha256": fixture_identity,
        "input_frames": [
            {
                "frame_sequence": index + 1,
                "sha256": hashlib.sha256(frame).hexdigest(),
                "payload_hex": frame.hex(),
                "consumed_by_runtime": index < transcript.received_message_count,
            }
            for index, frame in enumerate(fixture_frames)
        ],
        "stream_transcript_sha256": transcript.transcript_sha256,
        "session_started_at_utc": transcript.connection_opened_at_utc,
        "subscription_sent_at_utc": transcript.subscription_sent_at_utc,
        "session_closed_at_utc": transcript.connection_closed_at_utc,
        "session_elapsed_seconds": transcript.elapsed_seconds,
        "session_stop_reason": transcript.stop_reason,
        "sequence_continuity_verified": transcript.sequence_continuity_verified,
        "received_message_count": transcript.received_message_count,
        "incremental_update_count": transcript.incremental_update_count,
        "final_change_id_before_halt": transcript.final_change_id,
        "events": timeline,
        "cash_and_risk": {
            "initial_cash_usdc": str(state.initial_cash),
            "final_cash_usdc": str(state.cash_balance),
            "available_cash_usdc": str(state.available_cash_usdc),
            "reserved_cash_usdc": str(state.reserved_cash_usdc),
            "position_quantity": str(state.position_quantity),
            "cost_basis_usdc": str(state.cost_basis),
            "realized_pnl_usdc": str(state.realized_pnl),
            "fees_paid_usdc": str(state.fees_paid),
            "aggregate_risk_usdc": str(state.aggregate_risk_exposure_usdc),
            "maximum_aggregate_risk_usdc": "5",
            "open_paper_orders": len(state.open_paper_orders),
        },
        "recovery": {
            "journal_event_count_before": event_count_before_recovery,
            "duplicate_callback_status": duplicate.status,
            "journal_event_count_after": len(recovered_journal.events()),
            "runtime_state_after_restart": restored_supervisor.status()["state"],
            "emergency_stop_latched_after_restart": restored_supervisor.status()[
                "emergency_stop_latched"
            ],
            "restart_rejected_while_latched": True,
            "new_risk_attempt": "REJECTED_BY_EMERGENCY_STOP",
            "journal_unchanged_after_risk_attempt": (
                len(recovered_journal.events()) == event_count_before_recovery
            ),
        },
        "runtime_events": supervisor.recent_events(),
        "runtime_events_after_restart": restored_supervisor.recent_events(),
        "runtime_status_after_halt": runtime_status,
        "runtime_status_after_restart": restored_supervisor.status(),
        "journal": {
            "event_count": len(recovered_journal.events()),
            "event_types": [event.event_type for event in recovered_journal.events()],
            "event_hashes": [event.event_hash for event in recovered_journal.events()],
            "last_hash": recovered_journal.state().last_hash,
        },
        "decision_receipts": [
            {
                "filename": path.name,
                "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
            }
            for path in sorted((run_directory / "decision-evidence").iterdir())
            if path.is_file()
        ],
        "source_artifacts": {
            "paper_journal_path": str(paper_path),
            "runtime_safety_database_path": str(runtime_store_path),
            "decision_receipts_directory": str(run_directory / "decision-evidence"),
        },
        "claims": {
            "synthetic_only": True,
            "experiment_purpose": NON_ALPHA_ENGINEERING_PROBE,
            "market_observation_provenance": CONTROLLED_SYNTHETIC_FIXTURE_LABEL,
            "exchange_orders": 0,
            "fills": 0,
            "alpha_validated": False,
            "real_market_execution": False,
            "paper_engine_ready": False,
        },
    }
    receipt_path = os.environ.get("OV1_ETH_USDC_RUNTIME_RECEIPT_PATH")
    if receipt_path:
        persist_mandatory_receipt(
            Path(receipt_path),
            receipt,
            repository_root=Path(__file__).resolve().parents[1],
        )


def test_inactivity_staleness_fails_closed_without_erasing_prior_decision(tmp_path: Path) -> None:
    journal = _journal(tmp_path / "paper.sqlite3")
    fresh = _snapshot(change_id=105)
    evaluate_validated_stream_event_once(
        fresh,
        settings=EthUsdcPaperSettings(),
        journal=journal,
        evidence_directory=tmp_path / "evidence",
    )
    prior_hash = journal.state().last_hash
    stale = _snapshot(change_id=106, age_ms=2_001, age_uncertainty_ms=0)

    with pytest.raises(ValueError, match="continuity and freshness"):
        evaluate_validated_stream_event_once(
            stale,
            settings=EthUsdcPaperSettings(),
            journal=journal,
            evidence_directory=tmp_path / "evidence-stale",
        )
    assert journal.state().last_hash == prior_hash
    assert sum(event.event_type == "PAPER_DECISION" for event in journal.events()) == 1


def test_clock_uncertainty_invalid_clock_and_sequence_fail_closed(tmp_path: Path) -> None:
    journal = _journal(tmp_path / "paper.sqlite3")
    over_uncertain = _snapshot(change_id=110, age_ms=1_990, age_uncertainty_ms=20)
    with pytest.raises(ValueError, match="continuity and freshness"):
        evaluate_validated_stream_event_once(
            over_uncertain,
            settings=EthUsdcPaperSettings(),
            journal=journal,
            evidence_directory=tmp_path / "uncertain",
        )
    invalid_clock = _snapshot(change_id=111, clock_validation="FAIL")
    with pytest.raises(ValueError, match="continuity and freshness"):
        evaluate_validated_stream_event_once(
            invalid_clock,
            settings=EthUsdcPaperSettings(),
            journal=journal,
            evidence_directory=tmp_path / "invalid-clock",
        )
    snapshot_frame = _notification(kind="snapshot", change_id=100)
    gap = _notification(kind="change", change_id=102, prev_change_id=99)
    socket = _FakeSocket([_ack(), snapshot_frame, gap])
    callback_events: list[ValidatedBookEvent] = []

    class _Factory:
        def __call__(self, *_args, **_kwargs):
            return socket

    transcript = asyncio.run(
        collect_one_public_book_session(
            _instrument(),
            authorization_expires_at_utc=_authorization_expiry_utc(),
            request_id=REQUEST_ID,
            caps=BookStreamCaps(
                max_session_seconds=1, max_received_messages=10, max_total_payload_bytes=100_000
            ),
            websocket_connect=_Factory(),
            on_validated_event=callback_events.append,
        )
    )
    assert transcript.failure_code == "SEQUENCE_GAP"
    assert callback_events[-1].receipt.frame_kind == "book_snapshot"
    assert not any(event.event_type == "PAPER_DECISION" for event in journal.events())


def test_depth_risk_rejection_and_emergency_stop_are_durable_no_trade(tmp_path: Path) -> None:
    settings = EthUsdcPaperSettings()

    shallow_journal = _journal(tmp_path / "shallow.sqlite3", "shallow")
    shallow = evaluate_validated_stream_event_once(
        _snapshot(ask_depth=D("0.05")),
        settings=settings,
        journal=shallow_journal,
        evidence_directory=tmp_path / "shallow-evidence",
    )
    assert shallow.decision == "NO_TRADE"
    assert "DEPTH" in str(shallow.reason)
    assert not any(event.event_type == "PAPER_BUY_OPEN" for event in shallow_journal.events())

    risk_journal = _journal(tmp_path / "risk.sqlite3", "risk")
    risk = evaluate_validated_stream_event_once(
        _snapshot(ask=D("100")),
        settings=settings,
        journal=risk_journal,
        evidence_directory=tmp_path / "risk-evidence",
    )
    assert risk.decision == "NO_TRADE"
    assert risk.reason in {"RISK_CAP_EXCEEDED", "RISK_BUDGET_EXCEEDED"}
    assert not any(event.event_type == "PAPER_BUY_OPEN" for event in risk_journal.events())

    stop_journal = _journal(tmp_path / "stop.sqlite3", "stop")
    stopped = evaluate_validated_stream_event_once(
        _snapshot(),
        settings=settings,
        journal=stop_journal,
        evidence_directory=tmp_path / "stop-evidence",
        emergency_stop=True,
    )
    assert stopped.status == "DECISION_DURABLE"
    assert stopped.decision == "NO_TRADE"
    assert stopped.reason == "EMERGENCY_STOP"
    assert not any(event.event_type == "PAPER_BUY_OPEN" for event in stop_journal.events())


def test_event_idempotency_does_not_reuse_prior_decision_for_another_change(tmp_path: Path) -> None:
    journal = _journal(tmp_path / "paper.sqlite3")
    first = evaluate_validated_stream_event_once(
        _snapshot(change_id=200),
        settings=EthUsdcPaperSettings(),
        journal=journal,
        evidence_directory=tmp_path / "evidence",
    )
    second = evaluate_validated_stream_event_once(
        _snapshot(change_id=201),
        settings=EthUsdcPaperSettings(),
        journal=journal,
        evidence_directory=tmp_path / "evidence-2",
    )
    assert first.status == "DECISION_DURABLE"
    assert second.status == "DECISION_DURABLE"
    assert sum(event.event_type == "PAPER_DECISION" for event in journal.events()) == 2
    assert sum(event.event_type == "PAPER_BUY_OPEN" for event in journal.events()) == 0
    assert journal.state().cash_balance == D("100")
