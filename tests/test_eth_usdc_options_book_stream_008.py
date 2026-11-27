from __future__ import annotations

import asyncio
import hashlib
import json
import time
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from ov1.accounting.paper_ledger import PaperJournal
from ov1.execution.eth_usdc_options_paper import EthUsdcPaperSettings
from ov1.execution.paper import CONTROLLED_SYNTHETIC_FIXTURE_LABEL
from ov1.market.deribit.eth_usdc_options import (
    EthUsdcInstrument,
    EthUsdcOrderBook,
    EthUsdcPriceLevel,
    FrozenEthUsdcCandidate,
)
from ov1.market.deribit.eth_usdc_options_stream import (
    ETH_USDC_INDEX_CHANNEL,
    MAX_INDEX_QUOTE_SKEW_MS,
    BookTemporalQualityReceipt,
    BookStreamCaps,
    EthUsdcBookStreamError,
    EthUsdcOrderBookStreamReducer,
    StreamBookState,
    StreamIndexPrice,
    TEMPORAL_QUALITY_EVENT_ORDERED,
    TEMPORAL_QUALITY_SINGLE_POINT,
    TEMPORAL_QUALITY_UNQUALIFIED,
    TEMPORAL_QUALITY_UNKNOWN,
    ValidatedBookEvent,
    collect_one_public_book_session,
    validate_call_put_book_synchronization,
    validate_index_quote_alignment,
)
from ov1.runtime.eth_usdc_options_paper import (
    EthUsdcPublicCycleError,
    EthUsdcPublicSnapshot,
    evaluate_validated_stream_snapshot_once,
)

D = Decimal
INSTRUMENT_NAME = "ETH_USDC-5NOV26-2420-C"
CHANNEL = f"book.{INSTRUMENT_NAME}.100ms"
REQUEST_ID = 1700000000000000
BASE_TIME_MS = 1_793_788_800_000


def _instrument() -> EthUsdcInstrument:
    expiry = datetime(2026, 11, 5, 8, 0, tzinfo=UTC)
    expiry_ms = int((expiry - datetime(1970, 1, 1, tzinfo=UTC)).total_seconds() * 1000)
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


def _matching_put_instrument() -> EthUsdcInstrument:
    return replace(
        _instrument(),
        instrument_name="ETH_USDC-5NOV26-2420-P",
        instrument_id=725265,
        option_type="put",
    )


def _ack(request_id: int = REQUEST_ID, channel: str = CHANNEL) -> bytes:
    return json.dumps(
        {"jsonrpc": "2.0", "id": request_id, "result": [channel]}, separators=(",", ":")
    ).encode()


def _ack_channels(channels: list[str], request_id: int = REQUEST_ID) -> bytes:
    return json.dumps(
        {"jsonrpc": "2.0", "id": request_id, "result": channels}, separators=(",", ":")
    ).encode()


def _index_notification(
    *,
    timestamp_ms: int = BASE_TIME_MS,
    index_name: str = "eth_usdc",
    channel: str = ETH_USDC_INDEX_CHANNEL,
    price: object = 2286.46,
    index_price: object | None = None,
) -> bytes:
    data: dict[str, object] = {"index_name": index_name, "timestamp": timestamp_ms, "price": price}
    if index_price is not None:
        data["index_price"] = index_price
    return json.dumps(
        {"jsonrpc": "2.0", "method": "subscription", "params": {"channel": channel, "data": data}},
        separators=(",", ":"),
    ).encode()


def _notification(
    *,
    kind: str,
    change_id: int,
    prev_change_id: int | None = None,
    channel: str = CHANNEL,
    instrument_name: str = INSTRUMENT_NAME,
    timestamp_ms: int = BASE_TIME_MS,
    bids: list[list[object]] | None = None,
    asks: list[list[object]] | None = None,
) -> bytes:
    body: dict[str, object] = {
        "instrument_name": instrument_name,
        "type": kind,
        "timestamp": timestamp_ms,
        "change_id": change_id,
        "bids": bids if bids is not None else [["new", 10, 1]],
        "asks": asks if asks is not None else [["new", 12, 1]],
    }
    if prev_change_id is not None:
        body["prev_change_id"] = prev_change_id
    return json.dumps(
        {"jsonrpc": "2.0", "method": "subscription", "params": {"channel": channel, "data": body}},
        separators=(",", ":"),
    ).encode()


def _feed(reducer: EthUsdcOrderBookStreamReducer, raw: bytes, offset: int) -> None:
    reducer.feed(
        raw,
        received_at_utc=datetime(2026, 11, 4, 10, 0, 0, offset * 1000, tzinfo=UTC),
        received_monotonic_ns=10_000_000 + offset,
        expected_request_id=REQUEST_ID,
    )


def _healthy_reducer() -> EthUsdcOrderBookStreamReducer:
    reducer = EthUsdcOrderBookStreamReducer(_instrument())
    _feed(reducer, _ack(), 1)
    _feed(reducer, _notification(kind="snapshot", change_id=100, timestamp_ms=BASE_TIME_MS), 2)
    _feed(
        reducer,
        _notification(
            kind="change",
            change_id=105,
            prev_change_id=100,
            timestamp_ms=BASE_TIME_MS + 100,
            bids=[["change", 10, 1.2]],
            asks=[["new", 12.2, 0.5]],
        ),
        3,
    )
    return reducer


def test_full_snapshot_and_nonadjacent_linked_change_are_reduced_exactly() -> None:
    reducer = _healthy_reducer()
    book = reducer.book_state
    assert reducer.subscription_acknowledged is True
    assert reducer.snapshot_change_id == 100
    assert reducer.incremental_update_count == 1
    assert reducer.final_change_id == 105
    assert book is not None
    assert book.bids[0] == EthUsdcPriceLevel(D("10"), D("1.2"))
    assert book.asks[0] == EthUsdcPriceLevel(D("12"), D("1"))
    assert book.asks[1] == EthUsdcPriceLevel(D("12.2"), D("0.5"))


@pytest.mark.parametrize(
    ("raw", "code"),
    [
        (_notification(kind="change", change_id=101, prev_change_id=100), "NOTIFICATION_BEFORE_ACK"),
        (_ack(request_id=REQUEST_ID + 1), "SUBSCRIPTION_ACK_ID_MISMATCH"),
        (_ack(channel="book.ETH_USDC-5NOV26-2420-P.100ms"), "SUBSCRIPTION_CHANNEL_MISMATCH"),
        (_notification(kind="change", change_id=101, prev_change_id=100), "NOTIFICATION_BEFORE_ACK"),
    ],
)
def test_ack_or_notification_errors_fail_closed(raw: bytes, code: str) -> None:
    reducer = EthUsdcOrderBookStreamReducer(_instrument())
    with pytest.raises(EthUsdcBookStreamError) as raised:
        _feed(reducer, raw, 1)
    assert raised.value.code == code
    assert reducer.failure_code == code
    assert reducer.book_state is None


@pytest.mark.parametrize(
    ("update", "code"),
    [
        (_notification(kind="change", change_id=103, prev_change_id=99), "SEQUENCE_GAP"),
        (_notification(kind="snapshot", change_id=101), "UNEXPECTED_SNAPSHOT_OR_TYPE"),
        (
            _notification(
                kind="change", change_id=101, prev_change_id=100, bids=[], asks=[]
            ),
            "EMPTY_BOOK_CHANGE",
        ),
        (
            _notification(
                kind="change", change_id=101, prev_change_id=100, bids=[], asks=[["new", 99.1, 1]]
            ),
            "PRICE_OFF_TICK",
        ),
    ],
)
def test_gap_type_empty_update_and_off_tick_fail_closed(update: bytes, code: str) -> None:
    reducer = EthUsdcOrderBookStreamReducer(_instrument())
    _feed(reducer, _ack(), 1)
    _feed(reducer, _notification(kind="snapshot", change_id=100), 2)
    prior = reducer.book_state
    with pytest.raises(EthUsdcBookStreamError) as raised:
        _feed(reducer, update, 3)
    assert raised.value.code == code
    assert reducer.failure_code == code
    assert reducer.book_state == prior


def test_snapshot_rejects_malformed_crossed_duplicate_and_nonfinite_levels() -> None:
    invalid_cases = [
        (_notification(kind="snapshot", change_id=1, bids=[["new", 10, 1]], asks=[]), "SNAPSHOT_DEPTH_INVALID"),
        (
            _notification(kind="snapshot", change_id=1, bids=[["new", 13, 1]], asks=[["new", 12, 1]]),
            "CROSSED_BOOK",
        ),
        (
            _notification(kind="snapshot", change_id=1, bids=[["new", 10, 1], ["new", 10, 2]]),
            "DUPLICATE_SNAPSHOT_PRICE",
        ),
        (
            _notification(kind="snapshot", change_id=1, bids=[["new", "NaN", 1]]),
            "INVALID_BOOK_NUMBER",
        ),
        (
            json.dumps(
                {"jsonrpc": "2.0", "method": "subscription", "params": {"channel": CHANNEL, "data": {"type": "snapshot", "instrument_name": INSTRUMENT_NAME, "timestamp": BASE_TIME_MS, "change_id": 1, "bids": [["new", 10]], "asks": [["new", 12, 1]]}}},
                separators=(",", ":"),
            ).encode(),
            "MALFORMED_SNAPSHOT_LEVEL",
        ),
    ]
    for raw, expected in invalid_cases:
        reducer = EthUsdcOrderBookStreamReducer(_instrument())
        _feed(reducer, _ack(), 1)
        with pytest.raises(EthUsdcBookStreamError) as raised:
            _feed(reducer, raw, 2)
        assert raised.value.code == expected
        assert reducer.book_state is None


def test_json_duplicate_keys_timestamp_regression_and_local_clock_regression_reject() -> None:
    reducer = EthUsdcOrderBookStreamReducer(_instrument())
    duplicate = b'{"jsonrpc":"2.0","jsonrpc":"2.0","id":1700000000000000,"result":["' + CHANNEL.encode() + b'"]}'
    with pytest.raises(EthUsdcBookStreamError, match="DUPLICATE_JSON_KEY"):
        _feed(reducer, duplicate, 1)

    reducer = EthUsdcOrderBookStreamReducer(_instrument())
    _feed(reducer, _ack(), 1)
    _feed(reducer, _notification(kind="snapshot", change_id=100, timestamp_ms=BASE_TIME_MS + 100), 2)
    with pytest.raises(EthUsdcBookStreamError, match="EVENT_TIMESTAMP_REGRESSION"):
        _feed(reducer, _notification(kind="change", change_id=101, prev_change_id=100, timestamp_ms=BASE_TIME_MS), 3)

    reducer = EthUsdcOrderBookStreamReducer(_instrument())
    _feed(reducer, _ack(), 1)
    with pytest.raises(EthUsdcBookStreamError, match="LOCAL_MONOTONIC_CLOCK_REGRESSION"):
        reducer.feed(
            _notification(kind="snapshot", change_id=100),
            received_at_utc=datetime(2026, 11, 4, 10, 0, tzinfo=UTC),
            received_monotonic_ns=10_000_000,
            expected_request_id=REQUEST_ID,
        )


def test_research_diagnostic_retains_sequence_valid_timestamp_regression_stickily() -> None:
    reducer = EthUsdcOrderBookStreamReducer(
        _instrument(), temporal_quality_mode="RESEARCH_DIAGNOSTIC"
    )
    _feed(reducer, _ack(), 1)
    _feed(
        reducer,
        _notification(kind="snapshot", change_id=100, timestamp_ms=BASE_TIME_MS + 100),
        2,
    )
    regressing_payload = _notification(
        kind="change",
        change_id=101,
        prev_change_id=100,
        timestamp_ms=BASE_TIME_MS,
        bids=[["change", 10, 1.1]],
        asks=[["change", 12, 1.1]],
    )
    _feed(reducer, regressing_payload, 3)
    regressing_receipt = reducer.frame_receipts[-1]
    regressed = reducer.book_state
    assert regressed is not None
    assert regressed.timestamp_ms == BASE_TIME_MS
    assert regressed.change_id == 101
    assert regressed.temporal_quality == TEMPORAL_QUALITY_UNQUALIFIED
    assert regressed.temporal_quality_reason_code == "EVENT_TIMESTAMP_REGRESSION"
    assert regressed.temporal_quality_trigger_payload_sha256 == regressing_receipt.payload_sha256
    assert regressed.source_payload_sha256 == regressing_receipt.payload_sha256

    _feed(
        reducer,
        _notification(
            kind="change",
            change_id=102,
            prev_change_id=101,
            timestamp_ms=BASE_TIME_MS + 200,
            bids=[["change", 10, 1.2]],
            asks=[["change", 12, 1.2]],
        ),
        4,
    )
    descendant = reducer.book_state
    assert descendant is not None
    assert descendant.temporal_quality == TEMPORAL_QUALITY_UNQUALIFIED
    assert descendant.temporal_quality_reason_code == "EVENT_TIMESTAMP_REGRESSION"
    assert descendant.temporal_quality_trigger_payload_sha256 == regressing_receipt.payload_sha256
    assert descendant.source_payload_sha256 != regressing_receipt.payload_sha256

    before_gap = descendant
    with pytest.raises(EthUsdcBookStreamError, match="SEQUENCE_GAP"):
        _feed(
            reducer,
            _notification(
                kind="change",
                change_id=104,
                prev_change_id=103,
                timestamp_ms=BASE_TIME_MS + 300,
                bids=[["change", 10, 1.3]],
                asks=[["change", 12, 1.3]],
            ),
            5,
        )
    assert reducer.book_state == before_gap


def test_temporal_quality_serialization_defaults_and_immutable_receipt_binding() -> None:
    state = StreamBookState(
        instrument_name=INSTRUMENT_NAME,
        timestamp_ms=BASE_TIME_MS,
        change_id=101,
        bids=(EthUsdcPriceLevel(D("10"), D("1")),),
        asks=(EthUsdcPriceLevel(D("12"), D("1")),),
        temporal_quality=TEMPORAL_QUALITY_UNQUALIFIED,
        temporal_quality_reason_code="EVENT_TIMESTAMP_REGRESSION",
        source_payload_sha256="b" * 64,
        temporal_quality_trigger_payload_sha256="a" * 64,
    )
    restored = StreamBookState.from_dict(json.loads(json.dumps(state.to_dict())))
    assert restored == state

    missing_quality = state.to_dict()
    for field in (
        "temporal_quality",
        "temporal_quality_reason_code",
        "temporal_quality_trigger_payload_sha256",
    ):
        missing_quality.pop(field)
    unknown = StreamBookState.from_dict(missing_quality)
    assert unknown.temporal_quality == TEMPORAL_QUALITY_UNKNOWN

    unknown_enum = state.to_dict()
    unknown_enum["temporal_quality"] = "FUTURE_QUALIFIED"
    with pytest.raises(EthUsdcBookStreamError, match="TEMPORAL_QUALITY_INVALID"):
        StreamBookState.from_dict(unknown_enum)

    corrupt_metadata = state.to_dict()
    corrupt_metadata["temporal_quality_trigger_payload_sha256"] = "bad"
    with pytest.raises(EthUsdcBookStreamError, match="TEMPORAL_QUALITY_INVALID"):
        StreamBookState.from_dict(corrupt_metadata)

    receipt = BookTemporalQualityReceipt.bind(
        restored,
        capture_session_id="pilot003-session",
        connection_id="connection-001",
        observation_epoch_id="epoch-001",
        record_sequence=11,
        prev_change_id=100,
        source_payload_sha256="b" * 64,
        source_record_sha256="c" * 64,
        source_manifest_sha256="d" * 64,
    )
    restored_receipt = BookTemporalQualityReceipt.from_dict(
        json.loads(json.dumps(receipt.to_dict()))
    )
    restored_receipt.verify_book_state(restored)
    tampered = restored.to_dict()
    tampered["temporal_quality"] = TEMPORAL_QUALITY_EVENT_ORDERED
    tampered["temporal_quality_reason_code"] = None
    tampered["temporal_quality_trigger_payload_sha256"] = None
    tampered_state = StreamBookState.from_dict(tampered)
    with pytest.raises(EthUsdcBookStreamError, match="TEMPORAL_QUALITY_BINDING_MISMATCH"):
        restored_receipt.verify_book_state(tampered_state)


def test_no_incremental_update_is_not_continuity_evidence() -> None:
    reducer = EthUsdcOrderBookStreamReducer(_instrument())
    _feed(reducer, _ack(), 1)
    _feed(reducer, _notification(kind="snapshot", change_id=100), 2)
    assert reducer.book_state is not None
    assert reducer.incremental_update_count == 0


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
            raise asyncio.TimeoutError
        return self.frames.pop(0)


def test_one_shot_collector_subscribes_once_and_enforces_count_without_reconnect() -> None:
    fake_socket = _FakeSocket(
        [
            _ack(),
            _notification(kind="snapshot", change_id=100),
            _notification(
                kind="change",
                change_id=105,
                prev_change_id=100,
                timestamp_ms=BASE_TIME_MS + 100,
                bids=[["change", 10, 0.9]],
                asks=[["change", 12, 1.1]],
            ),
        ]
    )
    calls: list[tuple[tuple[object, ...], dict[str, object]]] = []

    class _Factory:
        def __call__(self, *args, **kwargs):
            calls.append((args, kwargs))
            return fake_socket

    timing_window_start_ns = time.perf_counter_ns()
    transcript = asyncio.run(
        collect_one_public_book_session(
            _instrument(),
                authorization_expires_at_utc=datetime(2026, 12, 2, 0, 0, tzinfo=UTC),
            request_id=REQUEST_ID,
            caps=BookStreamCaps(max_session_seconds=1, max_received_messages=3, max_total_payload_bytes=20_000),
            websocket_connect=_Factory(),
        )
    )
    timing_window_end_ns = time.perf_counter_ns()
    assert len(calls) == 1
    assert len(fake_socket.sent) == 1
    request = json.loads(fake_socket.sent[0])
    assert request["jsonrpc"] == "2.0"
    assert request["id"] == REQUEST_ID
    assert request["method"] == "public/subscribe"
    assert request["params"] == {"channels": [CHANNEL]}
    assert calls[0][1]["ping_interval"] is None
    assert calls[0][1]["compression"] is None
    assert transcript.received_message_count == 3, (
        transcript.failure_code,
        [item.to_dict() for item in transcript.frame_receipts],
    )
    if time.get_clock_info("monotonic").implementation != time.get_clock_info("perf_counter").implementation:
        assert all(
            timing_window_start_ns <= item.received_monotonic_ns <= timing_window_end_ns
            for item in transcript.frame_receipts
        )
    assert transcript.elapsed_seconds <= (timing_window_end_ns - timing_window_start_ns) / 1_000_000_000
    assert transcript.incremental_update_count == 1
    assert transcript.sequence_continuity_verified is True
    assert transcript.transcript_sha256 == hashlib.sha256(
        json.dumps(
            {
                "instrument_name": transcript.instrument_name,
                "channel": transcript.channel,
                "channels": list(transcript.channels),
                "request_id": transcript.request_id,
                "request_sha256": transcript.request_sha256,
                "subscription_acknowledged": transcript.subscription_acknowledged,
                "connection_opened_at_utc": transcript.connection_opened_at_utc,
                "subscription_sent_at_utc": transcript.subscription_sent_at_utc,
                "connection_closed_at_utc": transcript.connection_closed_at_utc,
                "elapsed_seconds": transcript.elapsed_seconds,
                "stop_reason": transcript.stop_reason,
                "failure_code": transcript.failure_code,
                "received_message_count": transcript.received_message_count,
                "received_payload_bytes": transcript.received_payload_bytes,
                "snapshot_change_id": transcript.snapshot_change_id,
                "incremental_update_count": transcript.incremental_update_count,
                "first_update_change_id": transcript.first_update_change_id,
                "final_change_id": transcript.final_change_id,
                "final_timestamp_ms": transcript.final_timestamp_ms,
                "frame_receipts": [item.to_dict() for item in transcript.frame_receipts],
                "final_book": {
                    "instrument_name": transcript.final_book.instrument_name,
                    "timestamp_ms": transcript.final_book.timestamp_ms,
                    "change_id": transcript.final_book.change_id,
                    "temporal_quality": transcript.final_book.temporal_quality,
                    "temporal_quality_reason_code": transcript.final_book.temporal_quality_reason_code,
                    "source_payload_sha256": transcript.frame_receipts[-1].payload_sha256,
                    "temporal_quality_trigger_payload_sha256": transcript.final_book.temporal_quality_trigger_payload_sha256,
                    "bids": [{"price_usdc_per_eth": str(x.price_usdc_per_eth), "amount_eth": str(x.amount_eth)} for x in transcript.final_book.bids],
                    "asks": [{"price_usdc_per_eth": str(x.price_usdc_per_eth), "amount_eth": str(x.amount_eth)} for x in transcript.final_book.asks],
                },
                "final_index_price": None,
            },
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
            allow_nan=False,
        ).encode()
    ).hexdigest()


def test_same_socket_pair_streams_keep_independent_sequences_and_causal_as_of_states() -> None:
    call = _instrument()
    put = _matching_put_instrument()
    call_channel = f"book.{call.instrument_name}.100ms"
    put_channel = f"book.{put.instrument_name}.100ms"
    channels = [call_channel, put_channel]
    fake_socket = _FakeSocket(
        [
            _ack_channels(list(reversed(channels))),
            _notification(kind="snapshot", change_id=100, channel=call_channel, instrument_name=call.instrument_name),
            _notification(kind="snapshot", change_id=900, timestamp_ms=BASE_TIME_MS + 100, channel=put_channel, instrument_name=put.instrument_name),
            _notification(
                kind="change",
                change_id=105,
                prev_change_id=100,
                timestamp_ms=BASE_TIME_MS + 200,
                channel=call_channel,
                instrument_name=call.instrument_name,
                bids=[["change", 10, 1.2]],
                asks=[],
            ),
            _notification(
                kind="change",
                change_id=907,
                prev_change_id=900,
                timestamp_ms=BASE_TIME_MS + 250,
                channel=put_channel,
                instrument_name=put.instrument_name,
                bids=[],
                asks=[["change", 12, 0.8]],
            ),
        ]
    )
    latest: dict[str, ValidatedBookEvent] = {}
    as_of_checkpoints: list[dict[str, int]] = []

    def on_event(event: ValidatedBookEvent) -> None:
        latest[event.receipt.instrument_name or ""] = event
        if call.instrument_name in latest and put.instrument_name in latest:
            as_of_checkpoints.append(
                {
                    "call_change_id": latest[call.instrument_name].book.change_id,
                    "put_change_id": latest[put.instrument_name].book.change_id,
                    "evaluation_monotonic_ns": event.processed_monotonic_ns,
                }
            )

    class _Factory:
        def __call__(self, *args, **kwargs):
            return fake_socket

    transcript = asyncio.run(
        collect_one_public_book_session(
            call,
            additional_instruments=(put,),
            authorization_expires_at_utc=datetime.now(UTC) + timedelta(seconds=5),
            request_id=REQUEST_ID,
            caps=BookStreamCaps(max_session_seconds=1, max_received_messages=5, max_total_payload_bytes=20_000),
            websocket_connect=_Factory(),
            on_validated_event=on_event,
        )
    )

    assert len(fake_socket.sent) == 1
    request = json.loads(fake_socket.sent[0])
    assert request["params"] == {"channels": channels}
    assert transcript.channels == tuple(channels)
    assert transcript.received_message_count == 5
    assert transcript.subscription_acknowledged is True
    assert transcript.failure_code is None
    assert len(transcript.instrument_streams) == 2
    call_stream, put_stream = transcript.instrument_streams
    assert (call_stream["instrument_name"], call_stream["snapshot_change_id"], call_stream["final_change_id"]) == (
        call.instrument_name,
        100,
        105,
    )
    assert (put_stream["instrument_name"], put_stream["snapshot_change_id"], put_stream["final_change_id"]) == (
        put.instrument_name,
        900,
        907,
    )
    assert call_stream["sequence_continuity_verified"] is True
    assert put_stream["sequence_continuity_verified"] is True
    assert len(as_of_checkpoints) == 3
    assert as_of_checkpoints[0]["call_change_id"] == 100
    assert as_of_checkpoints[0]["put_change_id"] == 900
    assert as_of_checkpoints[1]["call_change_id"] == 105
    assert as_of_checkpoints[1]["put_change_id"] == 900
    assert as_of_checkpoints[2]["call_change_id"] == 105
    assert as_of_checkpoints[2]["put_change_id"] == 907


def test_pair_subscription_ack_accepts_reordering_but_rejects_duplicate_channels() -> None:
    call = _instrument()
    put = _matching_put_instrument()
    call_channel = f"book.{call.instrument_name}.100ms"
    put_channel = f"book.{put.instrument_name}.100ms"
    requested = (call_channel, put_channel)
    reducer = EthUsdcOrderBookStreamReducer(call, subscription_channels=requested)
    reducer.feed(
        _ack_channels([put_channel, call_channel]),
        received_at_utc=datetime(2026, 11, 4, 10, 0, tzinfo=UTC),
        received_monotonic_ns=10_000_001,
        expected_request_id=REQUEST_ID,
    )
    assert reducer.subscription_acknowledged is True

    for invalid_channels in (
        [call_channel, call_channel],
        [call_channel],
        [call_channel, put_channel, "book.ETH_USDC-10NOV26-2120-C.10ms"],
    ):
        invalid_ack_reducer = EthUsdcOrderBookStreamReducer(
            call, subscription_channels=requested
        )
        with pytest.raises(EthUsdcBookStreamError) as raised:
            invalid_ack_reducer.feed(
                _ack_channels(invalid_channels),
                received_at_utc=datetime(2026, 11, 4, 10, 0, tzinfo=UTC),
                received_monotonic_ns=10_000_001,
                expected_request_id=REQUEST_ID,
            )
        assert raised.value.code == "SUBSCRIPTION_CHANNEL_MISMATCH"
        assert invalid_ack_reducer.failure_code == "SUBSCRIPTION_CHANNEL_MISMATCH"


def test_original_call_put_sync_gates_keep_100ms_and_2s_boundaries() -> None:
    call = _instrument()
    put = _matching_put_instrument()
    call_book = StreamBookState(
        call.instrument_name,
        BASE_TIME_MS,
        100,
        (EthUsdcPriceLevel(D("10"), D("1")),),
        (EthUsdcPriceLevel(D("12"), D("1")),),
        temporal_quality=TEMPORAL_QUALITY_EVENT_ORDERED,
        source_payload_sha256="a" * 64,
    )
    put_book = StreamBookState(
        put.instrument_name,
        BASE_TIME_MS + 100,
        900,
        (EthUsdcPriceLevel(D("10"), D("1")),),
        (EthUsdcPriceLevel(D("12"), D("1")),),
        temporal_quality=TEMPORAL_QUALITY_EVENT_ORDERED,
        source_payload_sha256="b" * 64,
    )
    aligned = validate_call_put_book_synchronization(
        call,
        put,
        call_book,
        put_book,
        call_received_monotonic_ns=1_000_000,
        put_received_monotonic_ns=2_001_000_000,
    )
    assert aligned.valid is True
    assert aligned.event_time_skew_ms == 100
    assert aligned.local_receive_skew_ms == D("2000")
    assert aligned.trading_freshness_qualification == "UNKNOWN_CLOCK_BOUND_UNKNOWN"

    unqualified_put = replace(
        put_book,
        temporal_quality=TEMPORAL_QUALITY_UNQUALIFIED,
        temporal_quality_reason_code="EVENT_TIMESTAMP_REGRESSION",
        source_payload_sha256="c" * 64,
        temporal_quality_trigger_payload_sha256="d" * 64,
    )
    mixed_quality = validate_call_put_book_synchronization(
        call,
        put,
        call_book,
        unqualified_put,
        call_received_monotonic_ns=1_000_000,
        put_received_monotonic_ns=2_001_000_000,
    )
    assert mixed_quality.valid is False
    assert mixed_quality.reason_code == "PAIR_TEMPORAL_QUALITY_UNKNOWN_OR_UNQUALIFIED"

    stale_pair = replace(put_book, timestamp_ms=BASE_TIME_MS + 101)
    event_skew_rejected = validate_call_put_book_synchronization(
        call,
        put,
        call_book,
        stale_pair,
        call_received_monotonic_ns=1_000_000,
        put_received_monotonic_ns=2_001_000_000,
    )
    assert event_skew_rejected.valid is False
    assert event_skew_rejected.reason_code == "EVENT_TIME_SKEW_EXCEEDS_100_MS"

    receive_skew_rejected = validate_call_put_book_synchronization(
        call,
        put,
        call_book,
        put_book,
        call_received_monotonic_ns=1_000_000,
        put_received_monotonic_ns=2_001_000_001,
    )
    assert receive_skew_rejected.valid is False
    assert receive_skew_rejected.reason_code == "LOCAL_RECEIVE_SKEW_EXCEEDS_2000_MS"


@pytest.mark.parametrize(
    ("change_id", "prev_change_id"),
    [(907, 900), (908, 899)],
    ids=("duplicate-update", "sequence-gap"),
)
def test_pair_stream_duplicate_or_gap_fails_closed_without_cross_leg_mutation(
    change_id: int, prev_change_id: int
) -> None:
    call = _instrument()
    put = _matching_put_instrument()
    call_channel = f"book.{call.instrument_name}.100ms"
    put_channel = f"book.{put.instrument_name}.100ms"
    fake_socket = _FakeSocket(
        [
            _ack_channels([call_channel, put_channel]),
            _notification(kind="snapshot", change_id=100, channel=call_channel, instrument_name=call.instrument_name),
            _notification(kind="snapshot", change_id=900, channel=put_channel, instrument_name=put.instrument_name),
            _notification(kind="change", change_id=105, prev_change_id=100, channel=call_channel, instrument_name=call.instrument_name, bids=[["change", 10, 1.1]], asks=[]),
            _notification(kind="change", change_id=907, prev_change_id=900, channel=put_channel, instrument_name=put.instrument_name, bids=[], asks=[["change", 12, 0.8]]),
            _notification(
                kind="change",
                change_id=change_id,
                prev_change_id=prev_change_id,
                channel=put_channel,
                instrument_name=put.instrument_name,
                bids=[],
                asks=[["change", 12, 0.7]],
            ),
        ]
    )

    class _Factory:
        def __call__(self, *args, **kwargs):
            return fake_socket

    transcript = asyncio.run(
        collect_one_public_book_session(
            call,
            additional_instruments=(put,),
            authorization_expires_at_utc=datetime.now(UTC) + timedelta(seconds=5),
            request_id=REQUEST_ID,
            caps=BookStreamCaps(max_session_seconds=1, max_received_messages=6, max_total_payload_bytes=20_000),
            websocket_connect=_Factory(),
        )
    )
    assert transcript.failure_code == "SEQUENCE_GAP"
    assert transcript.received_message_count == 6
    call_stream, put_stream = transcript.instrument_streams
    assert call_stream["final_change_id"] == 105
    assert put_stream["final_change_id"] == 907
    assert put_stream["failure_code"] == "SEQUENCE_GAP"


def test_stream_only_paper_runtime_requires_pass_and_records_no_trade(tmp_path: Path) -> None:
    instrument = _instrument()
    candidate = FrozenEthUsdcCandidate(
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
    venue_time = datetime.now(UTC) + timedelta(seconds=1)
    venue_time_ms = int(venue_time.timestamp() * 1000)
    book = EthUsdcOrderBook(
        instrument_name=INSTRUMENT_NAME,
        state="open",
        venue_timestamp_utc=venue_time,
        local_requested_at_utc=venue_time - timedelta(milliseconds=50),
        local_received_at_utc=venue_time + timedelta(milliseconds=100),
        change_id=105,
        bids=(EthUsdcPriceLevel(D("10"), D("1")),),
        asks=(EthUsdcPriceLevel(D("12"), D("1")),),
        source_response_sha256="c" * 64,
        continuity_state="WS_CONTIGUOUS_CHANGE_ID",
        temporal_quality=TEMPORAL_QUALITY_EVENT_ORDERED,
        source_payload_sha256="e" * 64,
    )
    snapshot = EthUsdcPublicSnapshot(
        candidate=candidate,
        instrument=instrument,
        book=book,
        index_price_usdc_per_eth=D("2286.46"),
        selection_server_time_ms=int(venue_time.timestamp() * 1000),
        book_server_time_ms=venue_time_ms + 100,
        source_identity="d" * 64,
        requests=(),
        response_body_bytes=0,
        freshness_diagnostic={
            "validation": "PASS",
            "reason_code": None,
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
            "final_event_age_ms": 100,
            "final_change_id": 105,
            "final_timestamp_ms": venue_time_ms,
            "clock_validation": {"validation": "PASS"},
            "stream_transcript_sha256": "c" * 64,
        },
    )
    journal = PaperJournal(
        tmp_path / "paper.sqlite3",
        session_id="eth-usdc-stream-008-test",
        fixture_id="eth-usdc-stream-008-fixture",
        starting_cash=D("100"),
    )
    result = evaluate_validated_stream_snapshot_once(
        snapshot,
        settings=EthUsdcPaperSettings(),
        journal=journal,
        evidence_directory=tmp_path / "paper-evidence",
        mission_id="OV1_ETH_USDC_OPTIONS_BOOK_STREAM_008",
    )
    assert result.decision == "NO_TRADE"
    assert result.risk is not None
    assert result.risk.risk_budget_usdc == D("5")
    assert journal.state().cash_balance == D("100")
    assert journal.state().position_quantity == D("0")
    assert sum(event.event_type == "PAPER_BUY_OPEN" for event in journal.events()) == 0


def test_stream_runtime_rejects_snapshot_without_incremental_update(tmp_path: Path) -> None:
    instrument = _instrument()
    candidate = FrozenEthUsdcCandidate(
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
    book = EthUsdcOrderBook(
        instrument_name=INSTRUMENT_NAME,
        state="open",
        venue_timestamp_utc=datetime.now(UTC),
        local_requested_at_utc=datetime.now(UTC) - timedelta(milliseconds=50),
        local_received_at_utc=datetime.now(UTC),
        change_id=100,
        bids=(EthUsdcPriceLevel(D("10"), D("1")),),
        asks=(EthUsdcPriceLevel(D("12"), D("1")),),
        source_response_sha256="c" * 64,
        continuity_state="WS_SNAPSHOT_ONLY_UNPROVEN",
        temporal_quality=TEMPORAL_QUALITY_SINGLE_POINT,
        source_payload_sha256="e" * 64,
    )
    snapshot = EthUsdcPublicSnapshot(
        candidate=candidate,
        instrument=instrument,
        book=book,
        index_price_usdc_per_eth=D("2286.46"),
        selection_server_time_ms=int(book.venue_timestamp_utc.timestamp() * 1000),
        book_server_time_ms=int(book.venue_timestamp_utc.timestamp() * 1000),
        source_identity="d" * 64,
        requests=(),
        response_body_bytes=0,
        freshness_diagnostic={
            "validation": "PASS",
            "reason_code": None,
            "accepted_freshness_threshold_ms": 2_000,
            "temporal_quality": TEMPORAL_QUALITY_SINGLE_POINT,
            "book_continuity": "WS_SNAPSHOT_ONLY_UNPROVEN",
            "incremental_update_count": 0,
        },
    )
    journal = PaperJournal(
        tmp_path / "paper.sqlite3",
        session_id="eth-usdc-stream-008-test",
        fixture_id="eth-usdc-stream-008-fixture",
        starting_cash=D("100"),
    )
    with pytest.raises(ValueError, match="did not pass continuity and freshness"):
        evaluate_validated_stream_snapshot_once(
            snapshot,
            settings=EthUsdcPaperSettings(),
            journal=journal,
            evidence_directory=tmp_path / "paper-evidence",
            mission_id="OV1_ETH_USDC_OPTIONS_BOOK_STREAM_008",
        )
    assert not any(event.event_type == "PAPER_DECISION" for event in journal.events())
    assert not any(event.event_type == "PAPER_BUY_OPEN" for event in journal.events())


def test_snapshot_strategy_entry_rejects_unqualified_book_without_journal_decision(
    tmp_path: Path,
) -> None:
    instrument = _instrument()
    candidate = FrozenEthUsdcCandidate(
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
    venue_time = datetime.now(UTC) + timedelta(seconds=1)
    venue_time_ms = int(venue_time.timestamp() * 1000)
    book = EthUsdcOrderBook(
        instrument_name=INSTRUMENT_NAME,
        state="open",
        venue_timestamp_utc=venue_time,
        local_requested_at_utc=venue_time - timedelta(milliseconds=50),
        local_received_at_utc=venue_time + timedelta(milliseconds=100),
        change_id=105,
        bids=(EthUsdcPriceLevel(D("10"), D("1")),),
        asks=(EthUsdcPriceLevel(D("12"), D("1")),),
        source_response_sha256="c" * 64,
        continuity_state="WS_CONTIGUOUS_CHANGE_ID",
        temporal_quality=TEMPORAL_QUALITY_UNQUALIFIED,
        temporal_quality_reason_code="EVENT_TIMESTAMP_REGRESSION",
        source_payload_sha256="d" * 64,
        temporal_quality_trigger_payload_sha256="e" * 64,
    )
    snapshot = EthUsdcPublicSnapshot(
        candidate=candidate,
        instrument=instrument,
        book=book,
        index_price_usdc_per_eth=D("2286.46"),
        selection_server_time_ms=venue_time_ms,
        book_server_time_ms=venue_time_ms + 100,
        source_identity="d" * 64,
        requests=(),
        response_body_bytes=0,
        freshness_diagnostic={
            "validation": "PASS",
            "accepted_freshness_threshold_ms": 2_000,
            "temporal_quality": TEMPORAL_QUALITY_UNQUALIFIED,
        },
    )
    journal = PaperJournal(
        tmp_path / "unqualified-paper.sqlite3",
        session_id="temporal-quality-blocked-test",
        fixture_id="temporal-quality-blocked-fixture",
        starting_cash=D("100"),
    )
    with pytest.raises(EthUsdcPublicCycleError, match="unqualified"):
        evaluate_validated_stream_snapshot_once(
            snapshot,
            settings=EthUsdcPaperSettings(),
            journal=journal,
            evidence_directory=tmp_path / "blocked-evidence",
            mission_id="OV1_ETH_USDC_OPTIONS_BOOK_STREAM_008",
        )
    assert [event.event_type for event in journal.events()] == ["SESSION_OPENED"]
    assert journal.state().cash_balance == D("100")
    assert journal.state().aggregate_risk_exposure_usdc == D("0")
    assert journal.state().paper_orders == ()


def test_index_quote_alignment_enforces_prior_timestamp_and_uncertainty_budget() -> None:
    index = StreamIndexPrice(
        index_name="eth_usdc",
        price_usdc_per_eth=D("2286.46"),
        timestamp_ms=BASE_TIME_MS,
        received_at_utc="2026-11-04T10:00:00.000000Z",
        received_monotonic_ns=10,
        payload_sha256="a" * 64,
    )
    boundary = validate_index_quote_alignment(
        index,
        quote_timestamp_ms=BASE_TIME_MS + 1500,
        clock_uncertainty_ms="500",
    )
    assert boundary.valid is True
    assert boundary.conservative_skew_ms == "2000"
    assert boundary.maximum_skew_ms == MAX_INDEX_QUOTE_SKEW_MS

    over = validate_index_quote_alignment(
        index,
        quote_timestamp_ms=BASE_TIME_MS + 1501,
        clock_uncertainty_ms="500",
    )
    assert over.valid is False
    assert over.reason_code == "INDEX_QUOTE_SKEW_EXCEEDS_2000_MS_WITH_UNCERTAINTY"

    future_index = validate_index_quote_alignment(
        index,
        quote_timestamp_ms=BASE_TIME_MS - 1,
        clock_uncertainty_ms="0",
    )
    assert future_index.valid is False
    assert future_index.reason_code == "INDEX_TIMESTAMP_AFTER_QUOTE"

    missing_clock = validate_index_quote_alignment(
        index,
        quote_timestamp_ms=BASE_TIME_MS + 1,
        clock_uncertainty_ms="NaN",
    )
    assert missing_clock.valid is False
    assert missing_clock.reason_code == "CLOCK_UNCERTAINTY_INVALID"

    missing_index = validate_index_quote_alignment(
        None,
        quote_timestamp_ms=BASE_TIME_MS + 1,
        clock_uncertainty_ms="0",
    )
    assert missing_index.valid is False
    assert missing_index.reason_code == "INDEX_REFERENCE_MISSING"


def test_index_channel_rejects_wrong_identity_conflicts_and_timestamp_regression() -> None:
    reducer = EthUsdcOrderBookStreamReducer(_instrument(), include_index_channel=True)
    _feed(reducer, _ack_channels([CHANNEL, ETH_USDC_INDEX_CHANNEL]), 1)

    with pytest.raises(EthUsdcBookStreamError, match="INDEX_IDENTITY_MISMATCH"):
        _feed(reducer, _index_notification(index_name="btc_usdc"), 2)
    assert reducer.failure_code == "INDEX_IDENTITY_MISMATCH"

    reducer = EthUsdcOrderBookStreamReducer(_instrument(), include_index_channel=True)
    _feed(reducer, _ack_channels([CHANNEL, ETH_USDC_INDEX_CHANNEL]), 1)
    _feed(reducer, _index_notification(timestamp_ms=BASE_TIME_MS + 100), 2)
    assert reducer.index_price is not None
    with pytest.raises(EthUsdcBookStreamError, match="INDEX_TIMESTAMP_REGRESSION"):
        _feed(reducer, _index_notification(timestamp_ms=BASE_TIME_MS + 99), 3)

    reducer = EthUsdcOrderBookStreamReducer(_instrument(), include_index_channel=True)
    _feed(reducer, _ack_channels([CHANNEL, ETH_USDC_INDEX_CHANNEL]), 1)
    with pytest.raises(EthUsdcBookStreamError, match="CONFLICTING_INDEX_PRICE_FIELDS"):
        _feed(
            reducer,
            _index_notification(price=2286.46, index_price=2286.47),
            2,
        )


def test_one_socket_subscribes_to_frozen_book_and_eth_usdc_index() -> None:
    index_channel = ETH_USDC_INDEX_CHANNEL
    channels = [CHANNEL, index_channel]
    fake_socket = _FakeSocket(
        [
            _ack_channels(channels),
            _index_notification(timestamp_ms=BASE_TIME_MS - 100),
            _notification(kind="snapshot", change_id=100, timestamp_ms=BASE_TIME_MS),
            _notification(
                kind="change",
                change_id=105,
                prev_change_id=100,
                timestamp_ms=BASE_TIME_MS + 100,
                bids=[["change", 10, 1.1]],
                asks=[["change", 12, 1.1]],
            ),
        ]
    )
    callbacks = []

    class _Factory:
        def __call__(self, *args, **kwargs):
            return fake_socket

    transcript = asyncio.run(
        collect_one_public_book_session(
            _instrument(),
            authorization_expires_at_utc=datetime(2026, 12, 2, 0, 0, tzinfo=UTC),
            request_id=REQUEST_ID,
            caps=BookStreamCaps(
                max_session_seconds=1,
                max_received_messages=4,
                max_total_payload_bytes=20_000,
            ),
            websocket_connect=_Factory(),
            on_validated_event=callbacks.append,
            include_index_channel=True,
        )
    )
    request = json.loads(fake_socket.sent[0])
    assert request["method"] == "public/subscribe"
    assert request["params"] == {"channels": channels}
    assert transcript.channels == tuple(channels)
    assert transcript.sequence_continuity_verified is True
    assert transcript.incremental_update_count == 1
    assert transcript.received_message_count == 4
    assert transcript.final_index_price is not None
    assert transcript.final_index_price.index_name == "eth_usdc"
    assert transcript.final_index_price.timestamp_ms == BASE_TIME_MS - 100
    assert [event.receipt.frame_kind for event in callbacks] == ["book_snapshot", "book_change"]
    assert all(event.index_reference is not None for event in callbacks)
