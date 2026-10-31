from __future__ import annotations

import asyncio
import json
from dataclasses import FrozenInstanceError, replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal as D
from types import SimpleNamespace
from typing import Any, Literal

import pytest

from ov1.execution.s2_capture_profile import (
    MAX_MANIFEST_AND_RECEIPT_BYTES,
    MAX_RAW_RECORDS,
    MAX_RAW_SESSION_BYTES,
    MAX_WS_FRAME_BYTES,
    S2_TERMINAL_BYTE_RESERVE,
    S2_TERMINAL_RECORD_RESERVE,
    FutureInstrumentMetadata,
    NarrowS2CaptureProfile,
    OptionInstrumentMetadata,
    ProfileState,
    S2ProfileCapLedger,
    build_narrow_s2_capture_profile,
)
from ov1.execution.s2_phase_capture import S2CapturePhase, S2PhaseCaptureRuntime
from ov1.execution.s2_prearm import PrearmState, S2PrearmGate
from ov1.market.data import (
    DERIVATIVE_PRODUCT_SCOPE,
    MANIFEST_SCHEMA_VERSION_V2,
    NORMALIZER_VERSION_V2,
    RawCaptureRecord,
    canonical_json,
    sha256_text,
    utc_from_epoch_ms,
)
from ov1.market.deribit import public_capture
from ov1.market.deribit.public_capture import PublicIntegrationBlocked
from ov1.market.storage import CaptureSessionWriter

CUTOFF = datetime(2030, 10, 7, 9, 0, tzinfo=UTC)
EXPIRY = datetime(2030, 10, 8, 8, 0, tzinfo=UTC)
SESSION_ID = "s2-prearm-fixture"
CONTINUITY_ID = "continuity-000"
CONNECTION_ID = "ws-000-fixture"
CONFIG_HASH = "b" * 64
SOFTWARE_COMMIT = "fixture-commit"


def _option(strike: int, side: str, sequence: int) -> OptionInstrumentMetadata:
    return OptionInstrumentMetadata(
        instrument_id=f"BTC_USDC-08OCT30-{strike}-{'C' if side == 'call' else 'P'}",
        expiration_utc=EXPIRY,
        strike_usdc_per_btc=D(strike),
        option_type=side,  # type: ignore[arg-type]
        is_active=True,
        base_currency="BTC",
        quote_currency="USDC",
        settlement_currency="USDC",
        min_trade_amount_btc=D("0.01"),
        contract_size_btc_per_contract=D("1"),
        available_at_utc=CUTOFF - timedelta(minutes=2),
        source_session_id="discovery-fixture",
        source_record_id=f"option-{strike}-{side}",
        source_sequence=sequence,
        source_record_sha256="a" * 64,
    )


def _future() -> FutureInstrumentMetadata:
    return FutureInstrumentMetadata(
        instrument_id="BTC_USDC-08OCT30",
        expiration_utc=EXPIRY,
        is_active=True,
        base_currency="BTC",
        quote_currency="USDC",
        settlement_currency="USDC",
        available_at_utc=CUTOFF - timedelta(minutes=2),
        source_session_id="discovery-fixture",
        source_record_id="future-1",
        source_sequence=20,
        source_record_sha256="c" * 64,
    )


def _profile(strikes: tuple[int, ...] = (90_000, 100_000, 110_000)) -> NarrowS2CaptureProfile:
    options = tuple(
        _option(strike, side, sequence)
        for sequence, (strike, side) in enumerate(
            (pair for strike in strikes for pair in ((strike, "call"), (strike, "put"))),
            start=1,
        )
    )
    return build_narrow_s2_capture_profile(
        decision_cutoff_utc=CUTOFF,
        option_metadata=options,
        future_metadata=(_future(),),
    )


def _gate(
    *,
    profile: NarrowS2CaptureProfile | None = None,
    timeout: int | float = 10,
    started_at: datetime = CUTOFF - timedelta(seconds=2),
    started_monotonic: float = 100.0,
) -> S2PrearmGate:
    return S2PrearmGate(
        profile=profile or _profile(),
        future=_future(),
        prearm_timeout_seconds=timeout,
        started_at_utc=started_at,
        started_monotonic=started_monotonic,
    )


def _raw_record(
    *,
    sequence: int,
    record_type: Literal["market_data", "lifecycle"],
    channel: str,
    payload: dict[str, Any],
    at: datetime,
    available: datetime | None = None,
    instrument_id: str | None = None,
    change_id: int | None = None,
    prev_change_id: int | None = None,
) -> RawCaptureRecord:
    raw = canonical_json(payload)
    if record_type == "lifecycle":
        return RawCaptureRecord(
            record_type="lifecycle",
            capture_session_id=SESSION_ID,
            connection_id=CONNECTION_ID,
            continuity_id=CONTINUITY_ID,
            record_sequence=sequence,
            source="OV1_LIFECYCLE",
            transport="websocket",
            channel_or_method=channel,
            raw_payload_text=raw,
            raw_payload_sha256=sha256_text(raw),
            event_time=at,
            lifecycle_kind="PUBLIC_REQUEST_SENT",
            capture_software_commit=SOFTWARE_COMMIT,
            capture_config_hash=CONFIG_HASH,
        )
    local_available = available or at
    return RawCaptureRecord(
        record_type="market_data",
        capture_session_id=SESSION_ID,
        connection_id=CONNECTION_ID,
        continuity_id=CONTINUITY_ID,
        record_sequence=sequence,
        source="DERIBIT_PUBLIC",
        transport="websocket",
        channel_or_method=channel,
        instrument_id=instrument_id,
        raw_payload_text=raw,
        raw_payload_sha256=sha256_text(raw),
        event_time=at,
        exchange_time=at,
        received_time=local_available,
        ingested_time=local_available,
        available_to_strategy_time=local_available,
        native_change_id=change_id,
        native_prev_change_id=prev_change_id,
        capture_software_commit=SOFTWARE_COMMIT,
        capture_config_hash=CONFIG_HASH,
    )


def _request(gate: S2PrearmGate) -> RawCaptureRecord:
    return _raw_record(
        sequence=1,
        record_type="lifecycle",
        channel="public/subscribe",
        payload={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "public/subscribe",
            "params": {"channels": list(gate.channels)},
        },
        at=CUTOFF - timedelta(seconds=2),
    )


def _ack(gate: S2PrearmGate, sequence: int = 2) -> RawCaptureRecord:
    return _raw_record(
        sequence=sequence,
        record_type="market_data",
        channel="public/subscribe",
        payload={"jsonrpc": "2.0", "id": 1, "result": list(reversed(gate.channels))},
        at=CUTOFF - timedelta(seconds=1),
    )


def _book_record(
    gate: S2PrearmGate,
    instrument_id: str,
    sequence: int,
    *,
    change_id: int,
    prev_change_id: int | None = None,
    at: datetime = CUTOFF - timedelta(milliseconds=50),
    available: datetime = CUTOFF - timedelta(milliseconds=25),
    bid: str = "99999",
    ask: str = "100001",
    bids: list[list[Any]] | None = None,
    asks: list[list[Any]] | None = None,
    notification_type: str | None = None,
    channel_in_payload: str | None = None,
) -> RawCaptureRecord:
    channel = f"book.{instrument_id}.none.10.100ms"
    body: dict[str, Any] = {
        "instrument_name": instrument_id,
        "change_id": change_id,
        "bids": bids if bids is not None else [[bid, "1"]],
        "asks": asks if asks is not None else [[ask, "1"]],
    }
    if notification_type is not None:
        body["type"] = notification_type
    if prev_change_id is not None:
        body["prev_change_id"] = prev_change_id
    return _raw_record(
        sequence=sequence,
        record_type="market_data",
        channel=channel,
        payload={
            "jsonrpc": "2.0",
            "method": "subscription",
            "params": {
                "channel": channel_in_payload or channel,
                "data": body,
            },
        },
        at=at,
        available=available,
        instrument_id=instrument_id,
        change_id=change_id,
        prev_change_id=prev_change_id,
    )


def _index_record(sequence: int) -> RawCaptureRecord:
    at = CUTOFF - timedelta(milliseconds=20)
    return _raw_record(
        sequence=sequence,
        record_type="market_data",
        channel="deribit_price_index.btc_usdc",
        payload={
            "jsonrpc": "2.0",
            "method": "subscription",
            "params": {
                "channel": "deribit_price_index.btc_usdc",
                "data": {"index_name": "btc_usdc", "price": "100000"},
            },
        },
        at=at,
        available=CUTOFF - timedelta(milliseconds=10),
    )


def _begin_and_ack(gate: S2PrearmGate) -> None:
    gate.begin_subscription(_request(gate), gate.channels)
    gate.confirm_subscription(_ack(gate), gate.channels)


def _prime(
    gate: S2PrearmGate,
    *,
    omit: str | None = None,
    future_at: datetime = CUTOFF - timedelta(milliseconds=50),
    future_available: datetime = CUTOFF - timedelta(milliseconds=25),
) -> int:
    _begin_and_ack(gate)
    sequence = 2
    for instrument_id in gate.required_instrument_ids:
        if instrument_id == omit:
            continue
        sequence += 1
        if instrument_id == gate.future_id:
            record = _book_record(
                gate,
                instrument_id,
                sequence,
                change_id=100,
                at=future_at,
                available=future_available,
                bid="99999",
                ask="100001",
            )
        else:
            record = _book_record(
                gate,
                instrument_id,
                sequence,
                change_id=100,
                bid="9",
                ask="10",
            )
        gate.observe_market_record(record)
    sequence += 1
    gate.observe_market_record(_index_record(sequence))
    return sequence


def _ready_phase_runtime() -> tuple[S2PhaseCaptureRuntime, S2PrearmGate, int]:
    profile = _profile()
    gate = _gate(profile=profile)
    runtime = S2PhaseCaptureRuntime(
        profile=profile,
        prearm_gate=gate,
        cap_ledger=S2ProfileCapLedger(),
    )
    runtime.subscription_started(_request(gate), gate.channels)
    runtime.subscription_confirmed(_ack(gate), gate.channels)
    sequence = 2
    for instrument_id in gate.required_instrument_ids:
        sequence += 1
        runtime.observe_market_record(
            _book_record(
                gate,
                instrument_id,
                sequence,
                change_id=100,
                bid="99999" if instrument_id == gate.future_id else "9",
                ask="100001" if instrument_id == gate.future_id else "10",
            )
        )
    sequence += 1
    runtime.observe_market_record(_index_record(sequence))
    assert runtime.phase is S2CapturePhase.PREARM_READY
    return runtime, gate, sequence


def _phase_trade_record(
    gate: S2PrearmGate, instrument_id: str, sequence: int, at: datetime
) -> RawCaptureRecord:
    timestamp_ms = int(at.timestamp() * 1000)
    channel = f"trades.{instrument_id}.100ms"
    return _raw_record(
        sequence=sequence,
        record_type="market_data",
        channel=channel,
        payload={
            "jsonrpc": "2.0",
            "method": "subscription",
            "params": {
                "channel": channel,
                "data": [
                    {
                        "timestamp": timestamp_ms,
                        "instrument_name": instrument_id,
                        "trade_id": f"trade-{sequence}",
                        "trade_seq": sequence,
                        "price": "1",
                        "amount": "1",
                    }
                ],
            },
        },
        at=at,
        available=at,
        instrument_id=instrument_id,
    )


class _PhaseReceiverClock:
    def __init__(self, *, monotonic: float, utc: datetime) -> None:
        self.monotonic_value = monotonic
        self.utc_start = utc
        self.monotonic_start = monotonic

    def monotonic(self) -> float:
        return self.monotonic_value

    def utc(self) -> datetime:
        return self.utc_start + timedelta(seconds=self.monotonic_value - self.monotonic_start)


class _PhaseReceiverWriter:
    product_scope = DERIVATIVE_PRODUCT_SCOPE
    manifest_schema_version = MANIFEST_SCHEMA_VERSION_V2
    normalizer_version = NORMALIZER_VERSION_V2

    def __init__(self, *, channels: tuple[str, ...], clock: _PhaseReceiverClock) -> None:
        self.source_channels = channels
        self.source_methods = ("public/subscribe", "public/test")
        self.clock = clock
        self.session_id = "s2-phase-receiver-fixture"
        self.capture_config_hash = CONFIG_HASH
        self.capture_software_commit = SOFTWARE_COMMIT
        self.records: list[RawCaptureRecord] = []
        self.gap_count = 0
        self.sent_methods: list[str] = []
        self.market_receive_monotonic_seconds: list[float | None] = []

    def _record(
        self,
        *,
        record_type: str,
        channel: str,
        raw: str,
        continuity_id: str,
        connection_id: str | None,
        instrument_id: str | None = None,
        lifecycle_kind: str | None = None,
        event_time: datetime | None = None,
        native_change_id: int | None = None,
        native_prev_change_id: int | None = None,
        native_sequence_values: tuple[int, ...] = (),
    ) -> RawCaptureRecord:
        sequence = len(self.records) + 1
        if record_type == "lifecycle":
            record = RawCaptureRecord(
                record_type="lifecycle",
                capture_session_id=self.session_id,
                record_sequence=sequence,
                source="OV1_LIFECYCLE",
                transport="websocket" if connection_id else "internal",
                channel_or_method=channel,
                raw_payload_text=raw,
                raw_payload_sha256=sha256_text(raw),
                continuity_id=continuity_id,
                connection_id=connection_id,
                event_time=event_time or self.clock.utc(),
                lifecycle_kind=lifecycle_kind,
                capture_software_commit=self.capture_software_commit,
                capture_config_hash=self.capture_config_hash,
            )
        else:
            available = self.clock.utc()
            record = RawCaptureRecord(
                record_type="market_data",
                capture_session_id=self.session_id,
                record_sequence=sequence,
                source="DERIBIT_PUBLIC",
                transport="websocket",
                channel_or_method=channel,
                instrument_id=instrument_id,
                raw_payload_text=raw,
                raw_payload_sha256=sha256_text(raw),
                continuity_id=continuity_id,
                connection_id=connection_id,
                event_time=event_time or available,
                exchange_time=event_time or available,
                received_time=available,
                ingested_time=available,
                available_to_strategy_time=available,
                native_change_id=native_change_id,
                native_prev_change_id=native_prev_change_id,
                native_sequence_values=native_sequence_values,
                capture_software_commit=self.capture_software_commit,
                capture_config_hash=self.capture_config_hash,
            )
        self.records.append(record)
        return record

    def append_lifecycle(
        self,
        kind: str,
        *,
        details=None,
        continuity_id="continuity-000",
        connection_id=None,
        instrument_id=None,
        **_kwargs,
    ):
        raw = canonical_json({"lifecycle_kind": kind, "details": details or {}})
        return self._record(
            record_type="lifecycle",
            channel=f"lifecycle.{kind.lower()}",
            raw=raw,
            continuity_id=continuity_id,
            connection_id=connection_id,
            instrument_id=instrument_id,
            lifecycle_kind=kind,
        )

    def append_outbound_request(
        self,
        *,
        method: str,
        raw_request_text: str,
        transport: str,
        continuity_id: str,
        connection_id: str | None,
    ):
        self.sent_methods.append(method)
        return self._record(
            record_type="lifecycle",
            channel=method,
            raw=raw_request_text,
            continuity_id=continuity_id,
            connection_id=connection_id,
            lifecycle_kind="PUBLIC_REQUEST_SENT",
        )

    def append_market_message(
        self,
        *,
        raw_payload_text: str,
        channel_or_method: str,
        transport: str,
        received_time: datetime,
        received_monotonic_seconds: float | None = None,
        continuity_id: str,
        connection_id: str | None,
        instrument_id: str | None = None,
    ):
        self.market_receive_monotonic_seconds.append(received_monotonic_seconds)
        try:
            message = json.loads(raw_payload_text)
        except json.JSONDecodeError:
            message = {}
        params = message.get("params") if isinstance(message, dict) else None
        data = params.get("data") if isinstance(params, dict) else None
        data_items = data if isinstance(data, list) else [data]
        timestamp = next(
            (
                item.get("timestamp")
                for item in data_items
                if isinstance(item, dict) and isinstance(item.get("timestamp"), int)
            ),
            None,
        )
        event_time = utc_from_epoch_ms(timestamp) if timestamp is not None else self.clock.utc()
        change_id = data.get("change_id") if isinstance(data, dict) else None
        prev_change_id = data.get("prev_change_id") if isinstance(data, dict) else None
        trade_sequences = tuple(
            item["trade_seq"]
            for item in data_items
            if isinstance(item, dict)
            and isinstance(item.get("trade_seq"), int)
            and not isinstance(item.get("trade_seq"), bool)
        )
        return self._record(
            record_type="market_data",
            channel=channel_or_method,
            raw=raw_payload_text,
            continuity_id=continuity_id,
            connection_id=connection_id,
            instrument_id=instrument_id,
            event_time=event_time,
            native_change_id=change_id if isinstance(change_id, int) else None,
            native_prev_change_id=prev_change_id if isinstance(prev_change_id, int) else None,
            native_sequence_values=trade_sequences,
        )

    def close_data_admission_if_deadline_elapsed(self) -> bool:
        return False

    def note_late_market_data_rejection(self) -> None:
        return None


def _writer(tmp_path, gate: S2PrearmGate) -> CaptureSessionWriter:
    return CaptureSessionWriter(
        tmp_path,
        session_id="s2-prearm-writer-test",
        capture_config_hash=CONFIG_HASH,
        capture_software_commit=SOFTWARE_COMMIT,
        source_methods=("public/subscribe", "public/test"),
        source_channels=gate.channels,
        product_scope=DERIVATIVE_PRODUCT_SCOPE,
        manifest_schema_version=MANIFEST_SCHEMA_VERSION_V2,
        normalizer_version=NORMALIZER_VERSION_V2,
    )


def test_prearm_requires_the_exact_ack_and_every_candidate_initial_book():
    gate = _gate()
    missing_id = gate.option_ids[-1]
    _prime(gate, omit=missing_id)
    assert gate.state is PrearmState.PREARM_AWAITING_SNAPSHOTS
    with pytest.raises(ValueError, match="frozen"):
        gate.cutoff_book_states()


def test_prearm_becomes_ready_only_after_subscription_ack():
    gate = _gate()
    request = _request(gate)
    gate.begin_subscription(request, gate.channels)
    for sequence, instrument_id in enumerate(gate.required_instrument_ids, start=2):
        gate.observe_market_record(
            _book_record(
                gate,
                instrument_id,
                sequence,
                change_id=sequence,
                bid="99999" if instrument_id == gate.future_id else "9",
                ask="100001" if instrument_id == gate.future_id else "10",
            )
        )
    assert gate.state is PrearmState.PREARM_SUBSCRIBING
    gate.confirm_subscription(_ack(gate, sequence=20), gate.channels)
    assert gate.state is PrearmState.PREARM_READY
    assert gate.ready_at_utc is not None and gate.ready_at_utc < CUTOFF


def test_phase_runtime_freezes_cutoff_before_post_cutoff_books_can_change_atm():
    runtime, gate, sequence = _ready_phase_runtime()

    class DecisionWriter:
        events: list[tuple[str, dict[str, Any]]] = []

        def append_lifecycle(self, kind: str, *, details: dict[str, Any], **_kwargs) -> None:
            self.events.append((kind, details))

    writer = DecisionWriter()
    frozen = runtime.freeze_cutoff(
        now_utc=CUTOFF,
        now_monotonic=runtime.cutoff_monotonic_deadline,
        writer=writer,
    )
    assert runtime.phase is S2CapturePhase.POST_CUTOFF_STRESS
    assert S2CapturePhase.CUTOFF_FREEZE in runtime.phase_history
    assert writer.events[0][0] == "S2_ATM_CUTOFF_DECISION"

    selected_call = frozen.selected_pair.call.instrument_id
    post_cutoff = _book_record(
        gate,
        selected_call,
        sequence + 2,
        change_id=101,
        at=CUTOFF + timedelta(seconds=1),
        available=CUTOFF + timedelta(seconds=1),
        bid="9",
        ask="10",
    )
    runtime.observe_market_record(
        post_cutoff,
        received_monotonic=runtime.cutoff_monotonic_deadline + 1,
    )
    assert runtime.cutoff_decision is frozen
    assert runtime.cutoff_decision.decision_sha256 == frozen.decision_sha256
    assert (
        runtime.prearm_gate._books_by_id[selected_call].source_sequence
        != post_cutoff.record_sequence
    )


def test_phase_runtime_uses_source_time_windows_independent_of_monotonic_deadline():
    runtime, gate, sequence = _ready_phase_runtime()

    class DecisionWriter:
        def append_lifecycle(self, *_args, **_kwargs) -> None:
            return None

    runtime.freeze_cutoff(
        now_utc=CUTOFF,
        now_monotonic=runtime.cutoff_monotonic_deadline,
        writer=DecisionWriter(),
    )
    selected_call = runtime.cutoff_decision.selected_pair.call.instrument_id
    end_mono = runtime.stress_end_monotonic_deadline
    trade_times = (
        CUTOFF,
        CUTOFF + timedelta(seconds=29, milliseconds=999),
        CUTOFF + timedelta(seconds=30),
    )
    for offset, at in enumerate(trade_times, start=1):
        runtime.observe_market_record(
            _phase_trade_record(gate, selected_call, sequence + offset + 1, at),
            received_monotonic=runtime.cutoff_monotonic_deadline + 1,
        )
    trade_rows = runtime.stress_record_eligibility[-3:]
    assert [row.eligible_for_s2_stress for row in trade_rows] == [True, True, False]
    assert [row.eligible_item_indexes for row in trade_rows] == [(0,), (0,), ()]

    endpoint_book = _book_record(
        gate,
        selected_call,
        sequence + 10,
        change_id=101,
        at=CUTOFF + timedelta(seconds=60),
        available=CUTOFF + timedelta(seconds=60),
        bid="9",
        ask="10",
    )
    runtime.observe_market_record(endpoint_book, received_monotonic=end_mono)
    assert runtime.stress_record_eligibility[-1].eligible_for_s2_stress is True

    late_local_book = _book_record(
        gate,
        selected_call,
        sequence + 11,
        change_id=102,
        at=CUTOFF + timedelta(seconds=60),
        available=CUTOFF + timedelta(seconds=60),
        bid="9",
        ask="10",
    )
    runtime.observe_market_record(late_local_book, received_monotonic=end_mono + 0.001)
    assert runtime.stress_record_eligibility[-1].eligible_for_s2_stress is True
    assert runtime.stress_record_eligibility[-1].reason == "ELIGIBLE_SELECTED_STRESS_BOOK"
    assert runtime.stress_end_monotonic_deadline - runtime.cutoff_monotonic_deadline == 60


def test_phase_runtime_fails_when_stress_record_was_available_after_source_bound():
    runtime, gate, sequence = _ready_phase_runtime()

    class DecisionWriter:
        def append_lifecycle(self, *_args, **_kwargs) -> None:
            return None

    runtime.freeze_cutoff(
        now_utc=CUTOFF,
        now_monotonic=runtime.cutoff_monotonic_deadline,
        writer=DecisionWriter(),
    )
    selected_call = runtime.cutoff_decision.selected_pair.call.instrument_id
    late_available_book = _book_record(
        gate,
        selected_call,
        sequence + 1,
        change_id=101,
        at=CUTOFF + timedelta(seconds=60),
        available=CUTOFF + timedelta(seconds=60, milliseconds=1),
        bid="9",
        ask="10",
    )
    runtime.observe_market_record(
        late_available_book,
        received_monotonic=runtime.stress_end_monotonic_deadline,
    )
    assert runtime.phase is S2CapturePhase.FAILED
    assert runtime.failure_reason == "SOURCE_EVENT_AVAILABLE_AFTER_STRESS_END"


@pytest.mark.parametrize("pending_at_deadline", [False, True])
def test_phase_receiver_fails_closed_or_finalizes_at_finite_boundary(
    monkeypatch, tmp_path, pending_at_deadline: bool
):
    profile = _profile()
    gate = _gate(profile=profile)
    runtime = S2PhaseCaptureRuntime(
        profile=profile,
        prearm_gate=gate,
        cap_ledger=S2ProfileCapLedger(),
    )
    clock = _PhaseReceiverClock(monotonic=100.0, utc=CUTOFF - timedelta(seconds=2))
    utc_clock = clock.utc
    monotonic_clock = clock.monotonic
    writer = CaptureSessionWriter(
        tmp_path,
        session_id="s2-phase-boundary-fixture",
        capture_config_hash=CONFIG_HASH,
        capture_software_commit=SOFTWARE_COMMIT,
        source_methods=profile.source_methods,
        source_channels=profile.subscription_channels,
        product_scope=DERIVATIVE_PRODUCT_SCOPE,
        manifest_schema_version=MANIFEST_SCHEMA_VERSION_V2,
        normalizer_version=NORMALIZER_VERSION_V2,
        s2_cap_ledger=runtime.cap_ledger,
        max_records=MAX_RAW_RECORDS,
        max_session_bytes=MAX_RAW_SESSION_BYTES,
        terminal_record_reserve=S2_TERMINAL_RECORD_RESERVE,
        terminal_byte_reserve=S2_TERMINAL_BYTE_RESERVE,
        manifest_cap_bytes=MAX_MANIFEST_AND_RECEIPT_BYTES // 2,
        utc_clock=utc_clock,
        monotonic_clock=monotonic_clock,
    )
    source_time_ms = int((CUTOFF - timedelta(milliseconds=50)).timestamp() * 1000)

    def subscription(channel: str, data: dict[str, Any]) -> str:
        return json.dumps(
            {
                "jsonrpc": "2.0",
                "method": "subscription",
                "params": {"channel": channel, "data": data},
            }
        )

    events: list[tuple[float, str]] = [
        (
            101.95,
            json.dumps({"jsonrpc": "2.0", "id": 1, "result": list(profile.subscription_channels)}),
        ),
        (
            101.95,
            subscription(
                "deribit_price_index.btc_usdc",
                {
                    "index_name": "btc_usdc",
                    "price": "100000",
                    "timestamp": source_time_ms,
                },
            ),
        ),
    ]
    for instrument_id in gate.required_instrument_ids:
        channel = f"book.{instrument_id}.none.10.100ms"
        if instrument_id == gate.future_id:
            bids, asks = [["99999", "1"]], [["100001", "1"]]
        else:
            bids, asks = [["9", "1"]], [["10", "1"]]
        events.append(
            (
                101.95,
                subscription(
                    channel,
                    {
                        "instrument_name": instrument_id,
                        "timestamp": source_time_ms,
                        "change_id": 100,
                        "bids": bids,
                        "asks": asks,
                    },
                ),
            )
        )
    selected_call = next(
        option.instrument_id
        for option in profile.candidate_options
        if option.strike_usdc_per_btc == D("100000") and option.option_type == "call"
    )
    selected_put = next(
        option.instrument_id
        for option in profile.candidate_options
        if option.strike_usdc_per_btc == D("100000") and option.option_type == "put"
    )

    def trade_message(instrument_id: str, at: datetime, trade_seq: int) -> str:
        channel = f"trades.{instrument_id}.100ms"
        return subscription(
            channel,
            [
                {
                    "timestamp": int(at.timestamp() * 1000),
                    "instrument_name": instrument_id,
                    "trade_id": f"phase-trade-{trade_seq}",
                    "trade_seq": trade_seq,
                    "price": "1",
                    "amount": "1",
                }
            ],
        )

    events.append((102.0, trade_message(selected_call, CUTOFF, 1)))
    change_ids = {selected_call: 100, selected_put: 100}
    for seconds in (0.1, 1, 5, 30):
        at = CUTOFF + timedelta(seconds=seconds)
        for instrument_id in (selected_call, selected_put):
            change_ids[instrument_id] += 1
            events.append(
                (
                    102.0 + seconds,
                    subscription(
                        f"book.{instrument_id}.none.10.100ms",
                        {
                            "instrument_name": instrument_id,
                            "timestamp": int(at.timestamp() * 1000),
                            "change_id": change_ids[instrument_id],
                            "bids": [["9", "1"]],
                            "asks": [["10", "1"]],
                        },
                    ),
                )
            )
    events.append(
        (
            132.0,
            trade_message(selected_put, CUTOFF + timedelta(seconds=30), 1),
        )
    )
    endpoint_time = CUTOFF + timedelta(seconds=60)
    events.append(
        (
            162.0,
            subscription(
                f"book.{selected_call}.none.10.100ms",
                {
                    "instrument_name": selected_call,
                    "timestamp": int(endpoint_time.timestamp() * 1000),
                    "change_id": change_ids[selected_call] + 1,
                    "bids": [["9", "1"]],
                    "asks": [["10", "1"]],
                },
            ),
        )
    )
    if pending_at_deadline:
        events.append(
            (
                162.001,
                subscription(
                    f"book.{selected_call}.none.10.100ms",
                    {
                        "instrument_name": selected_call,
                        "timestamp": int(endpoint_time.timestamp() * 1000),
                        "change_id": change_ids[selected_call] + 2,
                        "bids": [["9", "1"]],
                        "asks": [["10", "1"]],
                    },
                ),
            )
        )
    events.sort(key=lambda item: item[0])

    class FakeSocket:
        def __init__(self) -> None:
            self.sent: list[str] = []
            self.recv_messages = SimpleNamespace(frames=self)

        def qsize(self) -> int:
            return len(events)

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def send(self, message: str) -> None:
            self.sent.append(message)

        async def recv(self) -> str:
            if not events:
                raise AssertionError("receiver requested an unqueued post-deadline message")
            clock.monotonic_value, text = events.pop(0)
            return text

    socket = FakeSocket()
    connect_calls = 0

    def fake_connect(*_args, **_kwargs):
        nonlocal connect_calls
        connect_calls += 1
        return socket

    monkeypatch.setattr(public_capture.websockets, "connect", fake_connect)
    result = asyncio.run(
        public_capture.receive_public_s2_market_phase_stream(
            writer,
            runtime,
            clock_utc=utc_clock,
            clock_monotonic=monotonic_clock,
        )
    )
    if pending_at_deadline:
        assert result.phase is S2CapturePhase.FAILED
        assert result.failure_reason == "SUBSCRIBED_FRAMES_PENDING_AT_STRESS_END:1"
        assert result.outcome_handoff is None
        assert result.terminal_receipt_path is not None
        assert result.terminal_receipt_path.exists()
        assert not (writer.directory / "normalized.jsonl").exists()
        assert connect_calls == 1
        assert len(socket.sent) == 1
        return

    assert result.phase is S2CapturePhase.MARKET_SESSION_FINALIZED
    assert result.failure_reason is None
    assert result.outcome_handoff is not None
    assert result.complete_valid_opportunity is False
    assert result.market_manifest is not None
    assert result.normalized_record_count > 0
    assert result.terminal_receipt_path is None
    assert (writer.directory / "capture-manifest.json").exists()
    assert (writer.directory / "session-manifest.json").exists()
    assert (writer.directory / "normalized.jsonl").exists()
    assert runtime.cap_ledger.usage("channel_count") == len(profile.subscription_channels)
    assert runtime.cap_ledger.usage("instrument_count") == len(gate.required_instrument_ids)
    binding = result.outcome_handoff.to_outcome_binding()
    assert binding.opportunity_id == profile.opportunity_id
    assert binding.market_session_identity == writer.session_id
    assert connect_calls == 1
    assert [json.loads(message)["method"] for message in socket.sent] == ["public/subscribe"]
    assert json.loads(socket.sent[0])["params"]["channels"] == list(profile.subscription_channels)
    assert runtime.phase is S2CapturePhase.MARKET_SESSION_FINALIZED
    assert runtime.cutoff_decision.selected_pair.call.instrument_id == selected_call
    selected_rows = [row for row in runtime.stress_record_eligibility if row.raw_retained]
    assert any(
        row.eligible_for_s2_stress and row.reason == "ELIGIBLE_SELECTED_STRESS_TRADE"
        for row in selected_rows
    )
    assert any(
        row.eligible_for_s2_stress and row.reason == "ELIGIBLE_SELECTED_STRESS_BOOK"
        for row in selected_rows
    )
    assert any(
        row.reason == "ELIGIBLE_SELECTED_STRESS_BOOK"
        and row.source_times_utc == (CUTOFF + timedelta(seconds=60),)
        for row in selected_rows
    )
    assert any(
        row.channel == f"trades.{selected_put}.100ms"
        and row.raw_retained
        and not row.eligible_for_s2_stress
        for row in selected_rows
    )


def test_phase_receiver_disconnect_fails_without_reconnect(monkeypatch):
    profile = _profile()
    gate = _gate(profile=profile)
    runtime = S2PhaseCaptureRuntime(
        profile=profile,
        prearm_gate=gate,
        cap_ledger=S2ProfileCapLedger(),
    )
    clock = _PhaseReceiverClock(monotonic=100.0, utc=CUTOFF - timedelta(seconds=2))
    writer = _PhaseReceiverWriter(channels=profile.subscription_channels, clock=clock)

    class DisconnectingSocket:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def send(self, _message: str) -> None:
            return None

        async def recv(self) -> str:
            raise OSError("synthetic source disconnect")

    calls = 0

    def fake_connect(*_args, **_kwargs):
        nonlocal calls
        calls += 1
        return DisconnectingSocket()

    monkeypatch.setattr(public_capture.websockets, "connect", fake_connect)
    result = asyncio.run(
        public_capture._receive_public_stream(
            writer,
            channels=profile.subscription_channels,
            option_ids=gate.option_ids,
            include_perpetual=False,
            deadline=runtime.stress_end_monotonic_deadline,
            future_ids=(gate.future_id,),
            s2_prearm_gate=gate,
            s2_phase_runtime=runtime,
            clock_utc=clock.utc,
            clock_monotonic=clock.monotonic,
        )
    )
    assert result[2] is not None and "TRANSPORT_OR_PROTOCOL_FAILURE:OSError" in result[2]
    assert calls == 1
    assert runtime.phase is S2CapturePhase.FAILED
    assert not any(record.lifecycle_kind == "RECONNECTED" for record in writer.records)


@pytest.mark.parametrize("oversized", [False, True])
def test_phase_receiver_enforces_websocket_frame_cap_before_raw_admission(
    monkeypatch, oversized: bool
):
    profile = _profile()
    gate = _gate(profile=profile)
    runtime = S2PhaseCaptureRuntime(
        profile=profile,
        prearm_gate=gate,
        cap_ledger=S2ProfileCapLedger(),
    )
    clock = _PhaseReceiverClock(monotonic=100.0, utc=CUTOFF - timedelta(seconds=2))
    writer = _PhaseReceiverWriter(channels=profile.subscription_channels, clock=clock)
    acknowledgement: dict[str, Any] = {
        "jsonrpc": "2.0",
        "id": 1,
        "result": list(profile.subscription_channels),
    }
    target_bytes = MAX_WS_FRAME_BYTES + int(oversized)
    base = json.dumps({**acknowledgement, "padding": ""}, separators=(",", ":"))
    acknowledgement["padding"] = "x" * (target_bytes - len(base))
    ack_text = json.dumps(acknowledgement, separators=(",", ":"))
    assert len(ack_text.encode("utf-8")) == target_bytes
    events = [ack_text, json.dumps({"jsonrpc": "2.0", "id": 99})]

    class FakeSocket:
        def __init__(self) -> None:
            self.sent: list[str] = []

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def send(self, message: str) -> None:
            self.sent.append(message)

        async def recv(self) -> str:
            return events.pop(0)

    socket = FakeSocket()
    monkeypatch.setattr(public_capture.websockets, "connect", lambda *_args, **_kwargs: socket)
    result = asyncio.run(
        public_capture._receive_public_stream(
            writer,
            channels=profile.subscription_channels,
            option_ids=gate.option_ids,
            include_perpetual=False,
            deadline=runtime.stress_end_monotonic_deadline,
            future_ids=(gate.future_id,),
            s2_prearm_gate=gate,
            s2_phase_runtime=runtime,
            clock_utc=clock.utc,
            clock_monotonic=clock.monotonic,
        )
    )
    assert len(socket.sent) == 1
    if oversized:
        assert result[2] is not None and "CAPTURE_PROFILE_CAP_EXCEEDED" in result[2]
        assert not any(
            record.record_type == "market_data" and record.channel_or_method == "public/subscribe"
            for record in writer.records
        )
    else:
        assert result[2] is not None and "unrecognized Deribit" in result[2]
        ack_record = next(
            record
            for record in writer.records
            if record.record_type == "market_data"
            and record.channel_or_method == "public/subscribe"
        )
        assert ack_record.raw_payload_text == ack_text
        assert writer.market_receive_monotonic_seconds == [None]
    assert runtime.phase is S2CapturePhase.FAILED


def test_delta_without_a_complete_grouped_state_fails_closed():
    gate = _gate()
    _begin_and_ack(gate)
    gate.observe_market_record(
        _book_record(
            gate,
            gate.option_ids[0],
            3,
            change_id=100,
            notification_type="change",
        )
    )
    assert gate.is_failed
    assert gate.failure_reason == "INVALID_GROUPED_BOOK:ValueError"


def test_invalid_initial_candidate_book_fails_before_readiness():
    gate = _gate()
    _begin_and_ack(gate)
    gate.observe_market_record(
        _book_record(
            gate,
            gate.option_ids[0],
            3,
            change_id=100,
            bid="10",
            ask="10",
        )
    )
    assert gate.is_failed
    assert gate.failure_reason == "INVALID_GROUPED_BOOK:ValueError"


def test_grouped_native_sequence_gap_fails_readiness():
    gate = _gate()
    sequence = _prime(gate)
    target = gate.option_ids[0]
    gate.observe_market_record(
        _book_record(
            gate,
            target,
            sequence + 1,
            change_id=105,
            prev_change_id=104,
            bid="9",
            ask="10",
        )
    )
    assert gate.is_failed
    assert gate.failure_reason == "BOOK_PREVIOUS_CHANGE_ID_MISMATCH"


def test_synthetic_grouped_change_id_jump_without_predecessor_is_not_a_gap_proof():
    # This checks only OV1's numeric-ID policy. It does not establish that a
    # Deribit grouped notification is a full replacement snapshot or prove
    # source-message continuity; D-04 remains a separate source gate.
    gate = _gate()
    sequence = _prime(gate)
    instrument_id = gate.option_ids[0]
    gate.observe_market_record(
        _book_record(
            gate,
            instrument_id,
            sequence + 1,
            change_id=107,
            bid="9",
            ask="10",
        )
    )

    assert not gate.is_failed
    assert gate._books_by_id[instrument_id].native_change_id == 107


def test_prearm_replaces_books_under_an_explicit_synthetic_snapshot_assumption():
    # This test exercises the current implementation assumption only. The
    # Deribit source contract does not yet establish replacement semantics;
    # D-04 therefore remains blocked.
    gate = _gate()
    sequence = _prime(gate)
    instrument_id = gate.option_ids[0]
    gate.observe_market_record(
        _book_record(
            gate,
            instrument_id,
            sequence + 1,
            change_id=101,
            bid="8",
            ask="11",
        )
    )

    latest = gate._books_by_id[instrument_id]
    assert [(level.price, level.amount) for level in latest.bids] == [(D("8"), D("1"))]
    assert [(level.price, level.amount) for level in latest.asks] == [(D("11"), D("1"))]


def test_prearm_rejects_grouped_book_without_source_timestamp():
    gate = _gate()
    sequence = _prime(gate)
    instrument_id = gate.option_ids[0]
    record = _book_record(gate, instrument_id, sequence + 1, change_id=101).model_copy(
        update={"event_time": None, "exchange_time": None}
    )

    gate.observe_market_record(record)

    assert gate.is_failed
    assert gate.failure_reason == "MARKET_RECORD_MISSING_CAUSAL_TIME"


@pytest.mark.parametrize(
    ("bids", "asks"),
    [
        ([["9", "1"], ["9", "2"]], [["10", "1"]]),
        ([["NaN", "1"]], [["10", "1"]]),
        ([["9", "Infinity"]], [["10", "1"]]),
        ([[str(12 - index), "1"] for index in range(11)], [["20", "1"]]),
    ],
)
def test_prearm_rejects_duplicate_nonfinite_or_overdepth_grouped_levels(bids, asks):
    gate = _gate()
    sequence = _prime(gate)
    instrument_id = gate.option_ids[0]
    gate.observe_market_record(
        _book_record(
            gate,
            instrument_id,
            sequence + 1,
            change_id=101,
            bids=bids,
            asks=asks,
        )
    )
    assert gate.is_failed
    assert gate.failure_reason == "INVALID_GROUPED_BOOK:ValueError"


@pytest.mark.parametrize("change_id", [100, 99])
def test_duplicate_or_regressed_change_id_fails_readiness(change_id):
    gate = _gate()
    sequence = _prime(gate)
    gate.observe_market_record(
        _book_record(
            gate,
            gate.option_ids[0],
            sequence + 1,
            change_id=change_id,
            bid="9",
            ask="10",
        )
    )
    assert gate.is_failed
    assert gate.failure_reason == "BOOK_CHANGE_ID_NOT_STRICTLY_INCREASING"


def test_memory_retains_only_latest_full_book_per_instrument():
    # Linked predecessor IDs here are synthetic fixture data, not evidence
    # that the grouped venue channel requires or guarantees such linkage.
    gate = _gate()
    sequence = _prime(gate)
    instrument_id = gate.option_ids[0]
    for index in range(100):
        sequence += 1
        change_id = 101 + index
        available = CUTOFF - timedelta(milliseconds=100 - index)
        gate.observe_market_record(
            _book_record(
                gate,
                instrument_id,
                sequence,
                change_id=change_id,
                prev_change_id=change_id - 1,
                at=available - timedelta(milliseconds=1),
                available=available,
                bid="9",
                ask="10",
            )
        )
    assert gate.retained_book_state_count == len(gate.required_instrument_ids)
    assert gate.retained_index_observation_count == 1
    gate.complete(now_utc=CUTOFF, now_monotonic=102.0)
    cutoff_books = {item.instrument_id: item for item in gate.cutoff_book_states()}
    assert cutoff_books[instrument_id].native_change_id == 200


def test_cutoff_freeze_binds_exact_future_and_selected_pair_lineage():
    gate = _gate()
    sequence = _prime(gate)
    future = gate.future_id
    gate.observe_market_record(
        _book_record(
            gate,
            future,
            sequence + 1,
            change_id=101,
            prev_change_id=100,
            at=CUTOFF - timedelta(milliseconds=5),
            available=CUTOFF,
            bid="99999",
            ask="100001",
        )
    )
    gate.complete(now_utc=CUTOFF, now_monotonic=102.0)
    decision = gate.freeze_decision()
    details = decision.lifecycle_details()
    assert decision.selected_pair.future_midpoint_usdc_per_btc == D("100000")
    assert decision.selected_pair.call.strike_usdc_per_btc == D("100000")
    assert decision.selected_pair.put.strike_usdc_per_btc == D("100000")
    assert details["selected_call_cutoff_book"]["source_record_id"] == (
        decision.selected_pair.call_book.source_record_id
    )
    assert details["selected_put_cutoff_book"]["source_record_id"] == (
        decision.selected_pair.put_book.source_record_id
    )
    assert details["future_cutoff_book"]["source_record_id"] == (
        decision.selected_pair.future_book.source_record_id
    )
    assert len(details["all_candidate_cutoff_books"]) == len(gate.required_instrument_ids)
    assert decision.decision_sha256 == gate.freeze_decision().decision_sha256
    with pytest.raises(FrozenInstanceError):
        decision.source_session_id = "changed"  # type: ignore[misc]


def test_post_cutoff_book_cannot_replace_frozen_cutoff_evidence():
    gate = _gate()
    sequence = _prime(gate)
    gate.complete(now_utc=CUTOFF, now_monotonic=102.0)
    before = gate.freeze_decision()
    selected_call = before.selected_pair.call.instrument_id
    gate.observe_market_record(
        _book_record(
            gate,
            selected_call,
            sequence + 1,
            change_id=900,
            at=CUTOFF + timedelta(milliseconds=1),
            available=CUTOFF + timedelta(milliseconds=2),
            bid="1",
            ask="2",
        )
    )
    after = gate.freeze_decision()
    assert after.decision_sha256 == before.decision_sha256
    assert after.selected_pair.call_book == before.selected_pair.call_book


def test_cutoff_rejects_stale_future_book():
    stale_gate = _gate()
    _prime(
        stale_gate,
        future_at=CUTOFF - timedelta(milliseconds=200),
        future_available=CUTOFF - timedelta(milliseconds=150),
    )
    stale_gate.complete(now_utc=CUTOFF, now_monotonic=102.0)
    with pytest.raises(ValueError, match="stale"):
        stale_gate.freeze_decision()


def test_every_candidate_cutoff_book_must_meet_freshness():
    gate = _gate()
    _begin_and_ack(gate)
    stale_candidate = gate.option_ids[0]
    sequence = 2
    for instrument_id in gate.required_instrument_ids:
        sequence += 1
        is_future = instrument_id == gate.future_id
        gate.observe_market_record(
            _book_record(
                gate,
                instrument_id,
                sequence,
                change_id=100,
                at=(
                    CUTOFF - timedelta(milliseconds=250)
                    if instrument_id == stale_candidate
                    else CUTOFF - timedelta(milliseconds=50)
                ),
                available=(
                    CUTOFF - timedelta(milliseconds=150)
                    if instrument_id == stale_candidate
                    else CUTOFF - timedelta(milliseconds=25)
                ),
                bid="99999" if is_future else "9",
                ask="100001" if is_future else "10",
            )
        )
    gate.observe_market_record(_index_record(sequence + 1))
    gate.complete(now_utc=CUTOFF, now_monotonic=102.0)
    with pytest.raises(ValueError, match="stale"):
        gate.cutoff_book_states()


def test_readiness_exactly_at_cutoff_fails():
    gate = _gate()
    missing_id = gate.option_ids[-1]
    sequence = _prime(gate, omit=missing_id)
    gate.observe_market_record(
        _book_record(
            gate,
            missing_id,
            sequence + 1,
            change_id=100,
            at=CUTOFF - timedelta(milliseconds=1),
            available=CUTOFF,
            bid="9",
            ask="10",
        )
    )
    assert gate.is_failed
    assert gate.failure_reason == "PREARM_READY_NOT_STRICTLY_BEFORE_CUTOFF"


@pytest.mark.parametrize("timeout", [0, -1, float("inf"), float("nan"), True])
def test_prearm_timeout_must_be_finite_and_positive(timeout):
    with pytest.raises(ValueError, match="finite and positive"):
        _gate(timeout=timeout)


def test_timeout_expiry_is_terminal_without_extension():
    gate = _gate(timeout=1)
    assert gate.prearm_monotonic_deadline == 101.0
    gate.check_clock(now_utc=CUTOFF - timedelta(seconds=1), now_monotonic=101.0)
    assert gate.state is PrearmState.PREARM_FAILED
    assert gate.failure_reason == "PREARM_TIMEOUT_EXPIRED"
    gate.check_clock(now_utc=CUTOFF - timedelta(milliseconds=1), now_monotonic=101.5)
    assert gate.failure_reason == "PREARM_TIMEOUT_EXPIRED"


def test_subscription_mismatch_fails_closed():
    gate = _gate()
    gate.begin_subscription(_request(gate), gate.channels[:-1])
    assert gate.is_failed
    assert gate.failure_reason == "SUBSCRIPTION_REQUEST_IDENTITY_INVALID"


def test_second_subscription_attempt_fails_closed():
    gate = _gate()
    gate.begin_subscription(_request(gate), gate.channels)
    gate.begin_subscription(_request(gate), gate.channels)
    assert gate.is_failed
    assert gate.failure_reason == "SUBSCRIPTION_STARTED_OUT_OF_ORDER"


def test_profile_fixture_is_structural_only_and_never_launch_authorized():
    profile = _profile()
    assert profile.status is ProfileState.PROFILE_READY
    assert ProfileState.PROSPECTIVE_OUTCOME_INGESTION_GAP not in profile.validation_states
    assert ProfileState.ATM_CAPTURE_CAUSALITY_BLOCKED not in profile.validation_states
    assert profile.prearm_timeout_seconds is None
    assert profile.live_enabled is False
    assert profile.capture_launch_authorized is False


def test_derivative_manifest_accepts_full_s2_candidate_bound(tmp_path):
    profile = _profile(tuple(range(80_000, 150_000, 10_000)))
    gate = _gate(profile=profile)
    writer = _writer(tmp_path, gate)
    writer.set_instrument_ids(gate.required_instrument_ids)
    manifest = writer.seal()
    assert len(manifest.instrument_ids) == 15
    assert len(manifest.source_channels) == 30


def test_s2_receiver_never_reconnects_after_disconnect(monkeypatch, tmp_path):
    now = datetime.now(UTC)
    cutoff = now.replace(hour=9, minute=0, second=0, microsecond=0)
    if cutoff <= now:
        cutoff += timedelta(days=1)
    expiry = cutoff.replace(hour=8) + timedelta(days=1)
    expiry_name = expiry.strftime("%d%b%y").upper()
    options = tuple(
        OptionInstrumentMetadata(
            instrument_id=f"BTC_USDC-{expiry_name}-{strike}-{'C' if side == 'call' else 'P'}",
            expiration_utc=expiry,
            strike_usdc_per_btc=D(strike),
            option_type=side,  # type: ignore[arg-type]
            is_active=True,
            base_currency="BTC",
            quote_currency="USDC",
            settlement_currency="USDC",
            min_trade_amount_btc=D("0.01"),
            contract_size_btc_per_contract=D("1"),
            available_at_utc=now,
            source_session_id="discovery-fixture",
            source_record_id=f"option-{strike}-{side}",
            source_sequence=sequence,
            source_record_sha256="a" * 64,
        )
        for sequence, (strike, side) in enumerate(
            (
                pair
                for strike in (90_000, 100_000, 110_000)
                for pair in ((strike, "call"), (strike, "put"))
            ),
            start=1,
        )
    )
    future = FutureInstrumentMetadata(
        instrument_id=f"BTC_USDC-{expiry_name}",
        expiration_utc=expiry,
        is_active=True,
        base_currency="BTC",
        quote_currency="USDC",
        settlement_currency="USDC",
        available_at_utc=now,
        source_session_id="discovery-fixture",
        source_record_id="future-1",
        source_sequence=20,
        source_record_sha256="c" * 64,
    )
    profile = build_narrow_s2_capture_profile(
        decision_cutoff_utc=cutoff,
        option_metadata=options,
        future_metadata=(future,),
    )
    gate = S2PrearmGate(
        profile=profile,
        future=future,
        prearm_timeout_seconds=60,
        started_at_utc=now,
        started_monotonic=public_capture.time.monotonic(),
    )
    writer = CaptureSessionWriter(
        tmp_path,
        session_id="s2-prearm-disconnect-test",
        capture_config_hash=CONFIG_HASH,
        capture_software_commit=SOFTWARE_COMMIT,
        source_methods=("public/subscribe", "public/test"),
        source_channels=gate.channels,
        product_scope=DERIVATIVE_PRODUCT_SCOPE,
        manifest_schema_version=MANIFEST_SCHEMA_VERSION_V2,
        normalizer_version=NORMALIZER_VERSION_V2,
    )
    connect_calls = 0
    sent_messages: list[dict[str, Any]] = []

    class DisconnectingSocket:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def send(self, message: str) -> None:
            sent_messages.append(json.loads(message))
            return None

        async def recv(self) -> str:
            raise OSError("synthetic disconnect")

    def fake_connect(*_args, **_kwargs):
        nonlocal connect_calls
        connect_calls += 1
        return DisconnectingSocket()

    monkeypatch.setattr(public_capture.websockets, "connect", fake_connect)
    with pytest.raises(PublicIntegrationBlocked, match="S2_PREARM_FAILED"):
        asyncio.run(public_capture.receive_public_s2_prearm_stream(writer, gate))
    assert connect_calls == 1
    assert sent_messages[0]["method"] == "public/subscribe"
    assert sent_messages[0]["params"]["channels"] == list(gate.channels)
    assert gate.is_failed
    assert gate.failure_reason.startswith("TRANSPORT_DISCONNECT_OR_GAP:")


def test_s2_receiver_rejects_final_snapshot_arriving_after_prearm_timeout(monkeypatch, tmp_path):
    now = datetime.now(UTC)
    cutoff = now.replace(hour=9, minute=0, second=0, microsecond=0)
    if cutoff <= now:
        cutoff += timedelta(days=1)
    expiry = cutoff + timedelta(hours=23)
    expiry_name = f"{expiry.day}{expiry.strftime('%b').upper()}{expiry.year % 100:02d}"
    options = tuple(
        replace(
            _option(strike, side, sequence),
            instrument_id=f"BTC_USDC-{expiry_name}-{strike}-{'C' if side == 'call' else 'P'}",
            expiration_utc=expiry,
            available_at_utc=now,
        )
        for sequence, (strike, side) in enumerate(
            (
                pair
                for strike in (90_000, 100_000, 110_000)
                for pair in ((strike, "call"), (strike, "put"))
            ),
            start=1,
        )
    )
    future = replace(
        _future(),
        instrument_id=f"BTC_USDC-{expiry_name}",
        expiration_utc=expiry,
        available_at_utc=now,
    )
    profile = build_narrow_s2_capture_profile(
        decision_cutoff_utc=cutoff,
        option_metadata=options,
        future_metadata=(future,),
    )
    gate = S2PrearmGate(
        profile=profile,
        future=future,
        prearm_timeout_seconds=0.1,
        started_at_utc=now,
        started_monotonic=100.0,
    )
    writer = _writer(tmp_path, gate)
    source_timestamp_ms = int((now - timedelta(milliseconds=10)).timestamp() * 1000)
    messages = [json.dumps({"jsonrpc": "2.0", "id": 1, "result": list(gate.channels)})]
    for index, instrument_id in enumerate(gate.required_instrument_ids):
        channel = f"book.{instrument_id}.none.10.100ms"
        bid, ask = ("99999", "100001") if instrument_id == gate.future_id else ("9", "10")
        messages.append(
            json.dumps(
                {
                    "jsonrpc": "2.0",
                    "method": "subscription",
                    "params": {
                        "channel": channel,
                        "data": {
                            "instrument_name": instrument_id,
                            "timestamp": source_timestamp_ms,
                            "change_id": index + 1,
                            "bids": [[bid, "1"]],
                            "asks": [[ask, "1"]],
                        },
                    },
                }
            )
        )

    class FakeTime:
        current = 100.0

        def monotonic(self) -> float:
            return self.current

    fake_time = FakeTime()
    monkeypatch.setattr(public_capture, "time", fake_time)

    class LateFinalSnapshotSocket:
        def __init__(self):
            self.index = 0

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def send(self, _message: str) -> None:
            return None

        async def recv(self) -> str:
            message = messages[self.index]
            if self.index == len(messages) - 1:
                fake_time.current = 100.2
            self.index += 1
            return message

    monkeypatch.setattr(
        public_capture.websockets, "connect", lambda *_args, **_kwargs: LateFinalSnapshotSocket()
    )
    with pytest.raises(PublicIntegrationBlocked, match="PREARM_TIMEOUT_EXPIRED"):
        asyncio.run(public_capture.receive_public_s2_prearm_stream(writer, gate))
    assert gate.is_failed
    assert gate.failure_reason == "PREARM_TIMEOUT_EXPIRED"
