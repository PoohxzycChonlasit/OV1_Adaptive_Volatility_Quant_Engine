from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from ov1.market.data import DERIVATIVE_PRODUCT_SCOPE, canonical_json, sha256_text
from ov1.market.deribit import public_capture
from ov1.market.index_reference import (
    BTC_USDC_INDEX_CHANNEL,
    IndexReferenceClassification,
    assess_index_only_capture,
)
from ov1.market.normalize import replay_session
from ov1.market.storage import CaptureSessionWriter, verify_raw_session

CUTOFF = datetime(2026, 10, 13, 9, 0, tzinfo=UTC)
EVENT = CUTOFF - timedelta(milliseconds=100)


class _FixtureClock:
    def __init__(self, current: datetime) -> None:
        self.current = current
        self.finished = False

    def utc(self) -> datetime:
        self.current += timedelta(milliseconds=1)
        return self.current

    def monotonic(self) -> float:
        return 2.0 if self.finished else 0.0


class _FixtureSocket:
    def __init__(self, clock: _FixtureClock, messages: list[dict[str, Any]]) -> None:
        self.clock = clock
        self.messages = messages
        self.sent: list[dict[str, Any]] = []
        self.index = 0

    async def __aenter__(self) -> _FixtureSocket:
        return self

    async def __aexit__(self, *_args: object) -> None:
        return None

    async def send(self, raw: str) -> None:
        self.sent.append(json.loads(raw))

    async def recv(self) -> str:
        message = self.messages[self.index]
        self.index += 1
        if message.get("method") == "subscription":
            data = message.get("params", {}).get("data", {})
            timestamp = data.get("timestamp") if isinstance(data, dict) else None
            if isinstance(timestamp, int) and not isinstance(timestamp, bool):
                event_time = datetime.fromtimestamp(timestamp / 1000, UTC)
                self.clock.current = max(
                    self.clock.current,
                    event_time + timedelta(milliseconds=5),
                )
            self.clock.finished = self.index == len(self.messages)
        return json.dumps(message, separators=(",", ":"))


def _notification(
    event_time: datetime = EVENT,
    *,
    price: object = "84000.25",
    index_name: str = "btc_usdc",
    timestamp: object | None = None,
) -> dict[str, Any]:
    event_ms = int(event_time.timestamp() * 1000) if timestamp is None else timestamp
    return {
        "jsonrpc": "2.0",
        "method": "subscription",
        "params": {
            "channel": BTC_USDC_INDEX_CHANNEL,
            "data": {"index_name": index_name, "price": price, "timestamp": event_ms},
        },
    }


def _missing_timestamp_notification() -> dict[str, Any]:
    notification = _notification()
    del notification["params"]["data"]["timestamp"]
    return notification


async def _capture_fixture(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    notifications: list[dict[str, Any]] | None = None,
    *,
    clock_start: datetime = CUTOFF - timedelta(seconds=1),
) -> tuple[public_capture.CaptureOutcome, _FixtureSocket]:
    clock = _FixtureClock(clock_start)
    responses = [
        {"jsonrpc": "2.0", "id": 1, "result": [BTC_USDC_INDEX_CHANNEL]},
        *(notifications or [_notification()]),
    ]
    socket = _FixtureSocket(clock, responses)
    monkeypatch.setattr(public_capture.websockets, "connect", lambda *_args, **_kwargs: socket)
    monkeypatch.setattr(
        public_capture,
        "_commit_id",
        lambda: "f1b566aef7c2345f00f8aecc93a5ed45e5e86853",
    )
    monkeypatch.setattr(
        public_capture,
        "_http_call",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("HTTP must not be called")),
    )
    outcome = await public_capture.capture_btc_usdc_index_session(
        output_root=tmp_path / "captures",
        duration_seconds=1,
        clock_utc=clock.utc,
        clock_monotonic=clock.monotonic,
    )
    return outcome, socket


def test_index_only_capture_subscribes_exact_channel_and_records_post_fsync_marker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    outcome, socket = asyncio.run(_capture_fixture(tmp_path, monkeypatch))

    assert outcome.status == "RAW_INDEX_OBSERVED"
    assert len(socket.sent) == 1
    assert socket.sent[0]["method"] == "public/subscribe"
    assert socket.sent[0]["params"] == {"channels": [BTC_USDC_INDEX_CHANNEL]}
    session = verify_raw_session(outcome.session_directory)
    assert session.capture_manifest.source_channels == (BTC_USDC_INDEX_CHANNEL,)
    assert session.capture_manifest.instrument_ids == ()
    assert session.capture_manifest.product_scope == DERIVATIVE_PRODUCT_SCOPE

    index_row = next(
        row
        for row in session.records
        if row.record_type == "market_data" and row.channel_or_method == BTC_USDC_INDEX_CHANNEL
    )
    marker = next(
        row for row in session.records if row.lifecycle_kind == "INDEX_ROW_POST_FSYNC_OBSERVED"
    )
    marker_details = json.loads(marker.raw_payload_text)["details"]
    assert index_row.raw_payload_text == json.dumps(_notification(), separators=(",", ":"))
    assert index_row.event_time == EVENT
    assert index_row.received_time <= index_row.available_to_strategy_time
    assert marker.record_sequence == index_row.record_sequence + 1
    assert marker_details["market_record_sequence"] == index_row.record_sequence
    assert marker_details["market_record_sha256"] == sha256_text(canonical_json(index_row))
    assert marker_details["durability_semantics"] == "OBSERVED_AFTER_RAW_RECORD_FILE_FSYNC_RETURNED"
    assert (
        datetime.fromisoformat(marker_details["durability_observed_at_utc"])
        >= index_row.available_to_strategy_time
    )

    replayed = replay_session(outcome.session_directory)
    replayed_index = next(item for item in replayed if item.payload.record_type == "index_price")
    assert replayed_index.event_time == EVENT
    assert replayed_index.payload.index_name == "btc_usdc"
    assert replayed_index.payload.price_unit == "USDC_PER_BTC"
    assert replayed_index.raw_payload_sha256 == index_row.raw_payload_sha256


@pytest.mark.parametrize(
    ("failure_stage", "failure_lifecycle"),
    (("connect", "CONNECTION_FAILED"), ("receive", "DISCONNECTED")),
)
def test_index_only_transport_failure_does_not_retry_or_reconnect(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    failure_stage: str,
    failure_lifecycle: str,
) -> None:
    clock = _FixtureClock(CUTOFF - timedelta(seconds=1))
    connect_attempts = 0

    class _DisconnectingSocket:
        async def __aenter__(self) -> _DisconnectingSocket:
            return self

        async def __aexit__(self, *_args: object) -> None:
            return None

        async def send(self, _raw: str) -> None:
            return None

        async def recv(self) -> str:
            raise OSError("fixture socket disconnect")

    def fail_or_connect(*_args: object, **_kwargs: object) -> Any:
        nonlocal connect_attempts
        connect_attempts += 1
        if failure_stage == "connect":
            raise OSError("fixture connection failure")
        return _DisconnectingSocket()

    monkeypatch.setattr(public_capture.websockets, "connect", fail_or_connect)
    monkeypatch.setattr(
        public_capture,
        "_commit_id",
        lambda: "f1b566aef7c2345f00f8aecc93a5ed45e5e86853",
    )
    outcome = asyncio.run(
        public_capture.capture_btc_usdc_index_session(
            output_root=tmp_path / "captures",
            duration_seconds=1,
            clock_utc=clock.utc,
            clock_monotonic=clock.monotonic,
        )
    )

    assert connect_attempts == 1
    assert outcome.status == "PUBLIC_INTEGRATION_BLOCKED_EXTERNAL"
    session = verify_raw_session(outcome.session_directory)
    lifecycle_kinds = [row.lifecycle_kind for row in session.records]
    assert lifecycle_kinds.count(failure_lifecycle) == 1
    assert lifecycle_kinds.count("GAP_DETECTED") == 1
    assert "CONNECT_RETRYING" not in lifecycle_kinds
    assert "RECONNECTING" not in lifecycle_kinds
    incomplete = next(
        row for row in session.records if row.lifecycle_kind == "INDEX_ONLY_CAPTURE_INCOMPLETE"
    )
    stop = next(row for row in session.records if row.lifecycle_kind == "CAPTURE_STOPPED")
    assert json.loads(incomplete.raw_payload_text)["details"]["duration_elapsed"] is False
    assert json.loads(stop.raw_payload_text)["details"]["stop_reason"] == "PARTIAL_OR_FAILED"


def test_index_only_capture_early_stop_is_not_mislabeled_duration_complete(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def stop_before_deadline(
        writer: CaptureSessionWriter,
        **_kwargs: Any,
    ) -> tuple[bool, bool, str | None]:
        writer.append_lifecycle(
            "SUBSCRIPTION_REQUESTED",
            details={"channels": [BTC_USDC_INDEX_CHANNEL]},
            continuity_id="continuity-000",
        )
        writer.append_lifecycle(
            "SUBSCRIPTION_CONFIRMED",
            details={"channels": [BTC_USDC_INDEX_CHANNEL]},
            continuity_id="continuity-000",
        )
        return True, True, None

    clock = _FixtureClock(CUTOFF - timedelta(seconds=1))
    monkeypatch.setattr(public_capture, "_receive_public_stream", stop_before_deadline)
    monkeypatch.setattr(
        public_capture,
        "_commit_id",
        lambda: "f1b566aef7c2345f00f8aecc93a5ed45e5e86853",
    )
    outcome = asyncio.run(
        public_capture.capture_btc_usdc_index_session(
            output_root=tmp_path / "early-stop",
            duration_seconds=5,
            clock_utc=clock.utc,
            clock_monotonic=lambda: 0.0,
        )
    )

    session = verify_raw_session(outcome.session_directory)
    stop = next(row for row in session.records if row.lifecycle_kind == "CAPTURE_STOPPED")
    stop_details = json.loads(stop.raw_payload_text)["details"]
    incomplete = next(
        row for row in session.records if row.lifecycle_kind == "INDEX_ONLY_CAPTURE_INCOMPLETE"
    )
    assert stop_details["stop_reason"] == "PARTIAL_OR_FAILED"
    assert json.loads(incomplete.raw_payload_text)["details"]["duration_elapsed"] is False
    assert outcome.status == "PUBLIC_INTEGRATION_BLOCKED_EXTERNAL"


def test_index_reference_reports_unknown_completeness_without_false_qualification(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    outcome, _ = asyncio.run(_capture_fixture(tmp_path, monkeypatch))
    assessment = assess_index_only_capture(
        outcome.session_directory,
        decision_cutoff_utc=CUTOFF,
    )

    assert IndexReferenceClassification.RAW_INDEX_OBSERVED in assessment.classifications
    assert IndexReferenceClassification.COMPLETENESS_UNKNOWN in assessment.classifications
    assert IndexReferenceClassification.REFERENCE_REJECTED in assessment.classifications
    assert IndexReferenceClassification.CAUSAL_REFERENCE_QUALIFIED not in assessment.classifications
    assert assessment.venue_completeness.startswith("UNKNOWN_")
    assert assessment.clock_synchronization == "UNKNOWN"
    assert assessment.event_to_local_latency == "UNKNOWN"
    assert assessment.candidate is not None
    assert assessment.candidate.venue_event_time_utc == EVENT
    assert (
        assessment.candidate.first_durable_observation_utc
        > assessment.candidate.available_to_strategy_time_utc
    )
    assert (
        "VENUE_COMPLETENESS_UNKNOWN_NO_SEQUENCE_OR_CADENCE_GUARANTEE"
        in assessment.rejection_reasons
    )
    assert "PHYSICAL_REFERENCE_FRESHNESS_POLICY_UNKNOWN" in assessment.rejection_reasons


def test_post_cutoff_index_row_is_excluded_from_causal_prefix(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = _notification(EVENT)
    after_cutoff = _notification(CUTOFF + timedelta(milliseconds=500), price="84001")
    outcome, _ = asyncio.run(
        _capture_fixture(
            tmp_path,
            monkeypatch,
            [first, after_cutoff],
            clock_start=CUTOFF - timedelta(seconds=1),
        )
    )
    session = verify_raw_session(outcome.session_directory)
    index_rows = [row for row in session.records if row.channel_or_method == BTC_USDC_INDEX_CHANNEL]
    assert len(index_rows) == 2
    assessment = assess_index_only_capture(
        outcome.session_directory,
        decision_cutoff_utc=CUTOFF,
    )
    assert assessment.cutoff_prefix_raw_record_sequences == (index_rows[0].record_sequence,)
    assert index_rows[1].record_sequence not in assessment.cutoff_prefix_raw_record_sequences


@pytest.mark.parametrize(
    ("notifications", "expected_reason"),
    [
        ([_notification(EVENT), _notification(EVENT)], "DUPLICATE_EVENT_IDENTITY"),
        (
            [_notification(EVENT), _notification(EVENT, price="84001")],
            "CONFLICTING_SAME_TIMESTAMP_PRICES",
        ),
    ],
)
def test_duplicate_and_conflicting_index_event_identities_are_rejected(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    notifications: list[dict[str, Any]],
    expected_reason: str,
) -> None:
    outcome, _ = asyncio.run(_capture_fixture(tmp_path, monkeypatch, notifications))
    assessment = assess_index_only_capture(outcome.session_directory, decision_cutoff_utc=CUTOFF)
    assert IndexReferenceClassification.REFERENCE_REJECTED in assessment.classifications
    assert any(expected_reason in reason for reason in assessment.rejection_reasons)


def test_out_of_order_index_event_timestamps_are_rejected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    notifications = [
        _notification(CUTOFF - timedelta(milliseconds=500)),
        _notification(CUTOFF - timedelta(milliseconds=600)),
    ]
    outcome, _ = asyncio.run(_capture_fixture(tmp_path, monkeypatch, notifications))
    assessment = assess_index_only_capture(outcome.session_directory, decision_cutoff_utc=CUTOFF)
    assert IndexReferenceClassification.REFERENCE_REJECTED in assessment.classifications
    assert any(
        "NONMONOTONIC_VENUE_EVENT_TIME" in reason or "RAW_SESSION_OR_REPLAY_REJECTED" in reason
        for reason in assessment.rejection_reasons
    )


def test_venue_event_after_local_availability_is_rejected(tmp_path: Path) -> None:
    future_event = _notification(CUTOFF + timedelta(milliseconds=10))
    session = _writer_session(
        tmp_path / "event-after-availability",
        notification=future_event,
    )
    assessment = assess_index_only_capture(session, decision_cutoff_utc=CUTOFF)
    assert IndexReferenceClassification.REFERENCE_REJECTED in assessment.classifications
    assert IndexReferenceClassification.RAW_INDEX_OBSERVED in assessment.classifications
    assert any(
        "RAW_SESSION_OR_REPLAY_REJECTED" in reason or "INVALID_INDEX_OBSERVATION" in reason
        for reason in assessment.rejection_reasons
    )


@pytest.mark.parametrize(
    "notification",
    [
        _missing_timestamp_notification(),
        _notification(timestamp=True),
        _notification(timestamp="not-an-integer"),
        _notification(price="NaN"),
        _notification(price="0"),
        _notification(index_name="btc_usd"),
    ],
)
def test_missing_invalid_or_mismatched_index_fields_fail_closed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    notification: dict[str, Any],
) -> None:
    outcome, _ = asyncio.run(_capture_fixture(tmp_path, monkeypatch, [notification]))
    assessment = assess_index_only_capture(outcome.session_directory, decision_cutoff_utc=CUTOFF)
    assert IndexReferenceClassification.REFERENCE_REJECTED in assessment.classifications
    assert IndexReferenceClassification.CAUSAL_REFERENCE_QUALIFIED not in assessment.classifications


def test_explicit_s2_style_100ms_freshness_limit_rejects_stale_reference(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stale_event = CUTOFF - timedelta(milliseconds=101)
    outcome, _ = asyncio.run(
        _capture_fixture(
            tmp_path,
            monkeypatch,
            [_notification(stale_event)],
            clock_start=CUTOFF - timedelta(seconds=1),
        )
    )
    assessment = assess_index_only_capture(
        outcome.session_directory,
        decision_cutoff_utc=CUTOFF,
        max_age=timedelta(milliseconds=100),
    )
    assert "EXPLICIT_CUTOFF_FRESHNESS_LIMIT_EXCEEDED" in assessment.rejection_reasons
    assert "PHYSICAL_REFERENCE_FRESHNESS_POLICY_UNKNOWN" not in assessment.rejection_reasons


def test_large_timestamp_spacing_does_not_claim_exact_missing_updates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    notifications = [
        _notification(EVENT - timedelta(seconds=10)),
        _notification(EVENT),
    ]
    outcome, _ = asyncio.run(_capture_fixture(tmp_path, monkeypatch, notifications))
    assessment = assess_index_only_capture(outcome.session_directory, decision_cutoff_utc=CUTOFF)
    assert (
        assessment.venue_completeness == "UNKNOWN_NO_VENUE_SEQUENCE_OR_VERIFIED_CADENCE_GUARANTEE"
    )
    assert assessment.observed_timestamp_deltas_ms == (10_000,)
    assert IndexReferenceClassification.CAUSAL_REFERENCE_QUALIFIED not in assessment.classifications
    assert not any("missing_count" in reason for reason in assessment.rejection_reasons)


def _writer_session(
    directory: Path,
    *,
    notification: dict[str, Any] | None = None,
    raw_payload_text: str | None = None,
    complete: bool = True,
    with_durability_marker: bool = True,
    disconnected: bool = False,
    durability_after_cutoff: bool = False,
) -> Path:
    now = CUTOFF - timedelta(milliseconds=50)

    def utc_clock() -> datetime:
        nonlocal now
        now += timedelta(milliseconds=1)
        return now

    writer = CaptureSessionWriter(
        directory,
        session_id="index-fixture-session",
        capture_config_hash="0" * 64,
        capture_software_commit="f1b566aef7c2345f00f8aecc93a5ed45e5e86853",
        source_methods=("public/subscribe", "public/test"),
        source_channels=(BTC_USDC_INDEX_CHANNEL,),
        product_scope=DERIVATIVE_PRODUCT_SCOPE,
        manifest_schema_version="ov1.capture_manifest.v2",
        normalizer_version="ov1.deribit_btc_usdc_normalizer.v2",
        utc_clock=utc_clock,
    )
    continuity = "continuity-000"
    connection = "ws-index-fixture"
    writer.append_lifecycle(
        "CONNECTING", details={}, continuity_id=continuity, connection_id=connection
    )
    writer.append_lifecycle(
        "CONNECTED", details={}, continuity_id=continuity, connection_id=connection
    )
    request = public_capture.build_public_ws_request(
        "public/subscribe",
        {"channels": [BTC_USDC_INDEX_CHANNEL]},
        allowed_channels=(BTC_USDC_INDEX_CHANNEL,),
        request_id=1,
    )
    writer.append_outbound_request(
        method="public/subscribe",
        raw_request_text=request,
        transport="websocket",
        continuity_id=continuity,
        connection_id=connection,
    )
    writer.append_lifecycle(
        "SUBSCRIPTION_REQUESTED",
        details={"channels": [BTC_USDC_INDEX_CHANNEL]},
        continuity_id=continuity,
        connection_id=connection,
    )
    ack = json.dumps({"jsonrpc": "2.0", "id": 1, "result": [BTC_USDC_INDEX_CHANNEL]})
    writer.append_market_message(
        raw_payload_text=ack,
        channel_or_method="public/subscribe",
        transport="websocket",
        received_time=utc_clock(),
        continuity_id=continuity,
        connection_id=connection,
    )
    writer.append_lifecycle(
        "SUBSCRIPTION_CONFIRMED",
        details={"channels": [BTC_USDC_INDEX_CHANNEL]},
        continuity_id=continuity,
        connection_id=connection,
    )
    raw = writer.append_market_message(
        raw_payload_text=(
            raw_payload_text
            if raw_payload_text is not None
            else json.dumps(notification or _notification(), separators=(",", ":"))
        ),
        channel_or_method=BTC_USDC_INDEX_CHANNEL,
        transport="websocket",
        received_time=utc_clock(),
        continuity_id=continuity,
        connection_id=connection,
    )
    if with_durability_marker:
        if durability_after_cutoff:
            now = CUTOFF + timedelta(milliseconds=1)
        writer.append_index_durability_observation(raw)
    if disconnected:
        writer.append_lifecycle(
            "DISCONNECTED", details={}, continuity_id=continuity, connection_id=connection
        )
        writer.append_lifecycle(
            "GAP_DETECTED",
            details={"affected_channels": [BTC_USDC_INDEX_CHANNEL], "reason": "FIXTURE_DISCONNECT"},
            continuity_id=continuity,
            connection_id=connection,
            gap_class="GAP_UNKNOWN",
        )
    ended = writer.stop(
        continuity_id=continuity,
        details={
            "capture_mode": "BTC_USDC_INDEX_ONLY",
            "stop_reason": "DURATION_ELAPSED" if complete else "OWNER_STOP",
            "subscription_confirmed": True,
            "index_data_received": True,
        },
    )
    writer.seal(ended_at_utc=ended)
    return writer.directory


def test_missing_durability_marker_and_partial_session_are_rejected(tmp_path: Path) -> None:
    missing_marker = _writer_session(
        tmp_path / "missing-marker",
        with_durability_marker=False,
    )
    partial = _writer_session(tmp_path / "partial", complete=False)
    missing_assessment = assess_index_only_capture(missing_marker, decision_cutoff_utc=CUTOFF)
    partial_assessment = assess_index_only_capture(partial, decision_cutoff_utc=CUTOFF)
    assert any(
        "DURABILITY_OBSERVATION_MISSING" in reason
        for reason in missing_assessment.rejection_reasons
    ), missing_assessment.rejection_reasons
    assert (
        "CAPTURE_SESSION_PARTIAL_OR_NOT_DURATION_COMPLETE" in partial_assessment.rejection_reasons
    ), partial_assessment.rejection_reasons


def test_disconnect_is_preserved_and_rejects_reference(tmp_path: Path) -> None:
    session = _writer_session(tmp_path / "disconnected", disconnected=True)
    assessment = assess_index_only_capture(session, decision_cutoff_utc=CUTOFF)
    assert "OBSERVED_DISCONNECT_OR_CONTINUITY_GAP" in assessment.rejection_reasons
    assert IndexReferenceClassification.COMPLETENESS_UNKNOWN in assessment.classifications


def test_late_durability_observation_is_rejected_at_decision_cutoff(tmp_path: Path) -> None:
    session = _writer_session(
        tmp_path / "late-durability",
        durability_after_cutoff=True,
    )
    assessment = assess_index_only_capture(session, decision_cutoff_utc=CUTOFF)

    assert assessment.candidate is None
    assert assessment.cutoff_prefix_raw_record_sequences == ()
    assert any(
        "DURABILITY_OBSERVATION_AFTER_DECISION_CUTOFF" in reason
        for reason in assessment.rejection_reasons
    )
    assert IndexReferenceClassification.REFERENCE_REJECTED in assessment.classifications


def test_duplicate_json_timestamp_key_is_rejected_as_ambiguous(tmp_path: Path) -> None:
    timestamp_ms = int(EVENT.timestamp() * 1000)
    valid = json.dumps(_notification(), separators=(",", ":"))
    ambiguous = valid.replace(
        f'"timestamp":{timestamp_ms}',
        f'"timestamp":{timestamp_ms},"timestamp":{timestamp_ms + 1}',
        1,
    )
    assert ambiguous != valid
    session = _writer_session(
        tmp_path / "ambiguous-timestamp",
        raw_payload_text=ambiguous,
    )
    assessment = assess_index_only_capture(session, decision_cutoff_utc=CUTOFF)

    assert IndexReferenceClassification.REFERENCE_REJECTED in assessment.classifications
    assert IndexReferenceClassification.CAUSAL_REFERENCE_QUALIFIED not in assessment.classifications
    assert any(
        "RAW_SESSION_OR_REPLAY_REJECTED:NormalizationError" in reason
        for reason in assessment.rejection_reasons
    )


def test_raw_artifact_corruption_is_rejected_by_existing_replay(tmp_path: Path) -> None:
    session = _writer_session(tmp_path / "corrupt")
    chunk = next(session.glob("chunk-*.jsonl"))
    data = chunk.read_bytes()
    chunk.write_bytes(data[:-2] + b"xx")
    assessment = assess_index_only_capture(session, decision_cutoff_utc=CUTOFF)
    assert IndexReferenceClassification.REFERENCE_REJECTED in assessment.classifications
    assert any(
        "RAW_SESSION_OR_REPLAY_REJECTED" in reason for reason in assessment.rejection_reasons
    )
