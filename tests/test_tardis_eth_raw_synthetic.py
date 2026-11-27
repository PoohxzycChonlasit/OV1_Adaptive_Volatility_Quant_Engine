"""Synthetic-only tests; this module has no network or archive fixtures."""

from __future__ import annotations

import gzip
import io
import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from ov1.market.deribit.eth_usdc_options import EthUsdcInstrument
from ov1.market.deribit.eth_usdc_options_stream import StreamBookState
from ov1.market.tardis_eth_raw import (
    ETH_USDC_INDEX_CHANNEL,
    ETH_USDC_INDEX_SYMBOL,
    PROVIDER_FORMAT_VERIFIED,
    QuoteCostDiagnostic,
    RawReplayCaps,
    TardisEthRawError,
    TardisEthRawReplayAdapter,
    _latest_book,
    compute_quote_cost_diagnostic,
)


D = Decimal
BASE = datetime(2026, 11, 20, 8, 0, tzinfo=UTC)
LOCAL_BASE = datetime(2026, 11, 26, 5, 0, tzinfo=UTC)


class FakeByteTransport(io.BytesIO):
    """Injected byte stream used in place of any provider transport."""

    def __init__(self, value: bytes) -> None:
        super().__init__(value)
        self.readline_calls = 0

    def readline(self, size: int = -1) -> bytes:
        self.readline_calls += 1
        return super().readline(size)


def _instrument(option: str) -> EthUsdcInstrument:
    name = f"ETH_USDC-2DEC26-3000-{option}"
    expiry = datetime(2026, 12, 2, 8, 0, tzinfo=UTC)
    expiry_ms = int(expiry.timestamp() * 1000)
    return EthUsdcInstrument.from_api(
        {
            "instrument_name": name,
            "instrument_id": 9001 if option == "C" else 9002,
            "kind": "option",
            "instrument_type": "linear",
            "base_currency": "ETH",
            "quote_currency": "USDC",
            "counter_currency": "USDC",
            "settlement_currency": "USDC",
            "price_index": "eth_usdc",
            "state": "open",
            "is_active": True,
            "option_type": "call" if option == "C" else "put",
            "strike": D("3000"),
            "expiration_timestamp": expiry_ms,
            "contract_size": D("1"),
            "min_trade_amount": D("0.1"),
            "tick_size": D("0.2"),
            "tick_size_steps": [{"above_price": D("50"), "tick_size": D("1")}],
            "taker_commission": D("0.0003"),
        }
    )


CALL = _instrument("C")
PUT = _instrument("P")


def _message(
    *,
    instrument: EthUsdcInstrument | None = None,
    index: bool = False,
    kind: str = "snapshot",
    timestamp: int | None = None,
    change_id: int = 100,
    prev_change_id: int | None = None,
    bids: list[list[object]] | None = None,
    asks: list[list[object]] | None = None,
    index_price: object = 3000,
    exact_bytes: bytes | None = None,
) -> bytes:
    if exact_bytes is not None:
        return exact_bytes
    when = timestamp if timestamp is not None else int(BASE.timestamp() * 1000)
    if index:
        body: dict[str, object] = {
            "index_name": "eth_usdc",
            "timestamp": when,
            "price": index_price,
        }
        channel = ETH_USDC_INDEX_CHANNEL
    else:
        assert instrument is not None
        body = {
            "instrument_name": instrument.instrument_name,
            "type": kind,
            "timestamp": when,
            "change_id": change_id,
            "bids": bids if bids is not None else ([['new', 9.8, 0.1]] if kind == "snapshot" else []),
            "asks": asks if asks is not None else ([['new', 10, 0.1]] if kind == "snapshot" else []),
        }
        if prev_change_id is not None:
            body["prev_change_id"] = prev_change_id
        channel = f"book.{instrument.instrument_name}.raw"
    return json.dumps(
        {"jsonrpc": "2.0", "method": "subscription", "params": {"channel": channel, "data": body}},
        separators=(",", ":"),
    ).encode()


def _row(
    payload: bytes,
    *,
    symbol: str,
    index: int,
    provider_time: datetime | None = None,
    provider_timestamp_text: str | None = None,
) -> bytes:
    del symbol
    received = provider_time or (BASE + timedelta(milliseconds=index * 100))
    prefix = provider_timestamp_text or received.isoformat(timespec="microseconds").replace("+00:00", "Z")
    return prefix.encode("ascii") + b" " + payload + b"\n"


def _transport(rows: list[bytes], *, gzip_compressed: bool = False) -> FakeByteTransport:
    content = b"".join(rows)
    return FakeByteTransport(gzip.compress(content, mtime=0) if gzip_compressed else content)


def _run(
    rows: list[bytes],
    instruments: tuple[EthUsdcInstrument, ...] = (CALL,),
    *,
    gzip_compressed: bool = False,
):
    transport = _transport(rows, gzip_compressed=gzip_compressed)
    ticks = iter(LOCAL_BASE + timedelta(milliseconds=index) for index in range(1000))
    adapter = TardisEthRawReplayAdapter(instruments)
    return transport, tuple(adapter.read(transport, local_clock=lambda: next(ticks)))


def _epoch_ms(value: datetime) -> int:
    return int(value.timestamp() * 1000)


def test_snapshot_delta_preserve_raw_and_all_four_time_domains() -> None:
    snapshot = _message(instrument=CALL, timestamp=_epoch_ms(BASE), change_id=100)
    delta = _message(
        instrument=CALL,
        kind="change",
        timestamp=_epoch_ms(BASE + timedelta(milliseconds=100)),
        change_id=108,
        prev_change_id=100,
        asks=[["change", 10, 0.2]],
    )
    transport, points = _run(
        [
            _row(snapshot, symbol=CALL.instrument_name, index=1),
            _row(delta, symbol=CALL.instrument_name, index=2),
        ]
    )
    assert transport.readline_calls == 3
    assert points[0].receipt.raw_payload_sha256 != points[1].receipt.raw_payload_sha256
    assert points[1].receipt.raw_record_sha256
    assert points[1].receipt.raw_record_bytes.startswith(b"2026-11-20T08:00:00.200000Z ")
    assert points[1].receipt.raw_payload_bytes == delta
    assert points[1].receipt.batch_id is None
    assert points[1].receipt.connection_id is None
    assert points[1].receipt.batch_index is None
    assert points[1].receipt.record_index == 2
    assert points[1].receipt.native_sequence_id == 108
    assert points[1].receipt.previous_sequence_id == 100
    assert points[1].receipt.provider_received_at_utc == BASE + timedelta(milliseconds=200)
    assert points[1].receipt.provider_received_timestamp_text == "2026-11-20T08:00:00.200000Z"
    assert points[1].receipt.simulated_replay_available_at_utc == BASE + timedelta(milliseconds=200)
    assert points[1].receipt.simulated_replay_time_basis == "TARDIS_LOCAL_TIMESTAMP_ORDER_ONLY"
    assert points[1].receipt.actual_local_ingested_at_utc == LOCAL_BASE + timedelta(milliseconds=1)
    assert points[1].receipt.venue_timestamp_ms == _epoch_ms(BASE + timedelta(milliseconds=100))
    state = points[1].book_state
    assert isinstance(state, StreamBookState)
    assert state.change_id == 108
    assert state.temporal_quality == "EVENT_TIME_ORDERED_WITHIN_EPOCH"
    assert state.asks[0].amount_eth == D("0.2")
    assert PROVIDER_FORMAT_VERIFIED is False


def test_documented_raw_line_with_nine_digit_timestamp_and_gzip() -> None:
    message = _message(instrument=CALL, change_id=100)
    timestamp = "2026-11-20T08:00:00.123456789Z"
    _, points = _run(
        [_row(message, symbol=CALL.instrument_name, index=1, provider_timestamp_text=timestamp)],
        gzip_compressed=True,
    )
    receipt = points[0].receipt
    assert receipt.provider_received_timestamp_text == timestamp
    assert receipt.provider_received_epoch_ns % 1_000_000_000 == 123_456_789
    assert receipt.provider_received_at_utc.microsecond == 123_456
    assert receipt.simulated_replay_available_epoch_ns == receipt.provider_received_epoch_ns
    assert receipt.simulated_replay_time_basis == "TARDIS_LOCAL_TIMESTAMP_ORDER_ONLY"
    assert receipt.raw_payload_bytes == message
    assert receipt.raw_record_sha256
    assert receipt.raw_payload_sha256
    assert receipt.dataset_id is None
    assert receipt.connection_id is None
    assert receipt.batch_id is None
    assert PROVIDER_FORMAT_VERIFIED is False


@pytest.mark.parametrize(
    ("second", "code"),
    [
        (lambda: _message(instrument=CALL, kind="change", change_id=101, prev_change_id=99), "SEQUENCE_GAP"),
        (lambda: _message(instrument=CALL, kind="change", change_id=100, prev_change_id=100), "DUPLICATE_NATIVE_SEQUENCE"),
    ],
)
def test_gap_and_duplicate_native_sequences_fail_closed(second, code: str) -> None:
    rows = [
        _row(_message(instrument=CALL, change_id=100), symbol=CALL.instrument_name, index=1),
        _row(second(), symbol=CALL.instrument_name, index=2),
    ]
    with pytest.raises(TardisEthRawError) as exc:
        _run(rows)
    assert exc.value.code == code


def test_reconnect_requires_new_snapshot_and_starts_new_continuity_epoch() -> None:
    first = _row(_message(instrument=CALL, change_id=100), symbol=CALL.instrument_name, index=1)
    delta_after_reconnect = _row(
        _message(instrument=CALL, kind="change", change_id=101, prev_change_id=100),
        symbol=CALL.instrument_name,
        index=2,
    )
    with pytest.raises(TardisEthRawError) as exc:
        _run([first, b"\n", delta_after_reconnect])
    assert exc.value.code == "INITIAL_SNAPSHOT_REQUIRED"

    reconnect_snapshot = _row(
        _message(instrument=CALL, change_id=100),
        symbol=CALL.instrument_name,
        index=3,
    )
    _, points = _run([first, b"\n", reconnect_snapshot])
    assert points[0].connection_epoch == 0
    assert points[1].connection_epoch == 1
    assert points[1].receipt.record_index == 3
    assert points[1].book_state is not None and points[1].book_state.change_id == 100


def test_venue_timestamp_regression_is_sticky_and_never_strictly_admitted() -> None:
    first = _message(
        instrument=CALL,
        timestamp=_epoch_ms(BASE + timedelta(milliseconds=100)),
        change_id=100,
    )
    regressed = _message(
        instrument=CALL,
        kind="change",
        timestamp=_epoch_ms(BASE),
        change_id=101,
        prev_change_id=100,
        bids=[["change", 9.8, 0.2]],
    )
    recovered_time = _message(
        instrument=CALL,
        kind="change",
        timestamp=_epoch_ms(BASE + timedelta(milliseconds=200)),
        change_id=102,
        prev_change_id=101,
        bids=[["change", 9.8, 0.3]],
    )
    _, points = _run(
        [
            _row(first, symbol=CALL.instrument_name, index=1),
            _row(regressed, symbol=CALL.instrument_name, index=2),
            _row(recovered_time, symbol=CALL.instrument_name, index=3),
        ]
    )
    assert points[1].book_state is not None
    assert points[1].book_state.temporal_quality == "TEMPORALLY_UNQUALIFIED"
    assert points[1].book_state.temporal_quality_trigger_payload_sha256 == points[1].receipt.raw_payload_sha256
    assert points[2].book_state is not None
    assert points[2].book_state.temporal_quality == "TEMPORALLY_UNQUALIFIED"


def test_rejected_stream_cannot_resume_from_a_later_row() -> None:
    rows = [
        _row(_message(instrument=CALL), symbol=CALL.instrument_name, index=1),
        _row(
            _message(instrument=CALL, kind="change", change_id=102, prev_change_id=99),
            symbol=CALL.instrument_name,
            index=2,
        ),
    ]
    transport = _transport(rows)
    adapter = TardisEthRawReplayAdapter((CALL,))
    ticks = iter(LOCAL_BASE + timedelta(milliseconds=index) for index in range(10))
    with pytest.raises(TardisEthRawError) as first_error:
        tuple(adapter.read(transport, local_clock=lambda: next(ticks)))
    assert first_error.value.code == "SEQUENCE_GAP"
    with pytest.raises(TardisEthRawError) as resume_error:
        tuple(adapter.read(io.BytesIO(), local_clock=lambda: LOCAL_BASE))
    assert resume_error.value.code == "FAILED_STREAM_TERMINAL"


def test_wrong_instrument_malformed_payload_and_duplicate_json_are_rejected() -> None:
    wrong_symbol = _row(
        _message(instrument=PUT), symbol=PUT.instrument_name, index=1
    )
    with pytest.raises(TardisEthRawError, match="INSTRUMENT_SCOPE_INVALID"):
        _run([wrong_symbol])

    malformed = _row(b"{not-json", symbol=CALL.instrument_name, index=1)
    with pytest.raises(TardisEthRawError) as bad_json:
        _run([malformed])
    assert bad_json.value.code == "MALFORMED_JSON"

    duplicate_json = b'{"jsonrpc":"2.0","jsonrpc":"2.0"}'
    duplicate = _row(duplicate_json, symbol=CALL.instrument_name, index=1)
    with pytest.raises(TardisEthRawError) as duplicate_field:
        _run([duplicate])
    assert duplicate_field.value.code == "DUPLICATE_JSON_FIELD"


def test_replay_cutoff_is_inclusive_but_future_provider_row_is_not_selected() -> None:
    start = BASE
    entry_cut = BASE + timedelta(milliseconds=300)
    entry_replay_cut = BASE + timedelta(milliseconds=350)
    call_entry = _message(
        instrument=CALL,
        timestamp=_epoch_ms(start),
        change_id=100,
        bids=[["new", 9.8, 0.1], ["new", 9.6, 0.1]],
        asks=[["new", 10, 0.1], ["new", 10.2, 0.1]],
    )
    put_entry = _message(
        instrument=PUT,
        timestamp=_epoch_ms(start),
        change_id=200,
        bids=[["new", 8, 0.1], ["new", 7.8, 0.1]],
        asks=[["new", 8.2, 0.1], ["new", 8.4, 0.1]],
    )
    index_entry = _message(index=True, timestamp=_epoch_ms(start), index_price=3000)
    call_exit = _message(
        instrument=CALL,
        kind="change",
        timestamp=_epoch_ms(start + timedelta(hours=1, seconds=-1)),
        change_id=101,
        prev_change_id=100,
        bids=[["change", 9.8, 0.1], ["change", 9.6, 0.1]],
        asks=[["change", 10, 0.1], ["change", 10.2, 0.1]],
    )
    put_exit = _message(
        instrument=PUT,
        kind="change",
        timestamp=_epoch_ms(start + timedelta(hours=1, seconds=-1)),
        change_id=201,
        prev_change_id=200,
        bids=[["change", 8, 0.1], ["change", 7.8, 0.1]],
        asks=[["change", 8.2, 0.1], ["change", 8.4, 0.1]],
    )
    index_exit = _message(index=True, timestamp=_epoch_ms(start + timedelta(hours=1, seconds=-1)), index_price=3000)
    rows = [
        _row(call_entry, symbol=CALL.instrument_name, index=1, provider_time=start + timedelta(milliseconds=200)),
        _row(put_entry, symbol=PUT.instrument_name, index=2, provider_time=start + timedelta(milliseconds=300)),
        _row(index_entry, symbol=ETH_USDC_INDEX_SYMBOL, index=3, provider_time=start + timedelta(milliseconds=300)),
        _row(call_exit, symbol=CALL.instrument_name, index=4, provider_time=start + timedelta(hours=1, milliseconds=-900)),
        _row(put_exit, symbol=PUT.instrument_name, index=5, provider_time=start + timedelta(hours=1, milliseconds=-800)),
        _row(index_exit, symbol=ETH_USDC_INDEX_SYMBOL, index=6, provider_time=start + timedelta(hours=1, milliseconds=-700)),
        _row(
            _message(
                instrument=CALL,
                kind="change",
                timestamp=_epoch_ms(start + timedelta(hours=1, seconds=3)),
                change_id=102,
                prev_change_id=101,
                asks=[["delete", 10, 0], ["new", 20, 0.1]],
            ),
            symbol=CALL.instrument_name,
            index=7,
            provider_time=start + timedelta(hours=1, seconds=3),
        ),
    ]
    transport, points = _run(rows, (CALL, PUT))
    assert transport.readline_calls == 8
    result = compute_quote_cost_diagnostic(
        points,
        CALL,
        PUT,
        quantity_eth=D("0.2"),
        entry_provider_cutoff_utc=entry_cut,
        entry_replay_cutoff_utc=entry_replay_cut,
        exit_provider_cutoff_utc=start + timedelta(hours=1),
        exit_replay_cutoff_utc=start + timedelta(hours=1),
    )
    assert isinstance(result, QuoteCostDiagnostic)
    assert result.entry_premium_debit_usdc == D("3.68")
    assert result.entry_fee_scenario_usdc == D("0.36")
    assert result.exit_fee_scenario_usdc == D("0.36")
    assert result.entry_ask_crossing_cost_vs_mid_usdc == D("0.08")
    assert result.exit_bid_crossing_cost_vs_mid_usdc == D("0.08")
    assert result.displayed_quote_friction_scenario_usdc == D("0.88")
    assert result.shared_entry_cost_pass is True
    assert result.risk_scope_status == "ENTRY_DEBIT_PLUS_STANDARD_TAKER_SCENARIO;EFFECTIVE_ACCOUNT_FEES_UNKNOWN"
    assert result.entry_debit_plus_fee_usdc == D("4.04")
    assert result.entry_debit_plus_fee_usdc <= D("5")
    assert result.fee_schedule_id == "DERIBIT_PUBLISHED_LINEAR_USDC_OPTIONS_STANDARD"
    assert result.fee_schedule_version == "2026-11-02"
    assert result.fee_taker_rate == D("0.0003")
    assert result.fee_premium_cap_fraction == D("0.125")
    assert result.fee_delivery_rate == D("0.00015")
    assert result.fee_daily_delivery_scope_resolved is False
    assert result.fee_effective_status == "UNKNOWN"
    assert result.contract_units_status == "SYNTHETIC_MODEL_1_ETH_PER_CONTRACT"
    assert result.pair_activity_evidence_status == "BLOCKED_NO_TIMESTAMPED_SELECTION_ACTIVITY_EVIDENCE"
    assert result.displayed_depth_complete is True
    assert result.continuity_complete is True
    assert result.provider_time_diagnostic_only is True
    assert result.strict_temporal_admission is False
    assert result.alpha_admission is False
    assert result.zero_no_trade_baseline_usdc == D("0")
    assert result.displayed_quote_friction_scenario_usdc > result.zero_no_trade_baseline_usdc
    assert result.simulated_fill_state == "NO_FILL_QUOTE_ONLY"


def test_eth_contract_minimum_tick_boundaries_and_shared_risk_fail_closed() -> None:
    assert CALL.contract_size_eth_per_contract == D("1")
    assert PUT.contract_size_eth_per_contract == D("1")
    assert CALL.minimum_quantity_eth == D("0.1")
    assert CALL.quantity_increment_eth == D("0.1")
    assert CALL.effective_tick(D("50")) == D("0.2")
    assert CALL.price_is_on_tick(D("50")) is True
    assert CALL.effective_tick(D("50.2")) == D("1")
    assert CALL.price_is_on_tick(D("50.2")) is False
    assert CALL.price_is_on_tick(D("51")) is True

    points = _e2e_points()
    base = BASE
    with pytest.raises(TardisEthRawError) as too_small:
        compute_quote_cost_diagnostic(
            points, CALL, PUT,
            quantity_eth=D("0.05"),
            entry_provider_cutoff_utc=base + timedelta(seconds=1),
            entry_replay_cutoff_utc=base + timedelta(seconds=1),
            exit_provider_cutoff_utc=base + timedelta(hours=1),
            exit_replay_cutoff_utc=base + timedelta(hours=1),
        )
    assert too_small.value.code == "CONTRACT_UNIT_ASSUMPTION_INVALID"

    with pytest.raises(TardisEthRawError) as over_risk:
        compute_quote_cost_diagnostic(
            points, CALL, PUT,
            quantity_eth=D("0.2"),
            entry_provider_cutoff_utc=base + timedelta(seconds=1),
            entry_replay_cutoff_utc=base + timedelta(seconds=1),
            exit_provider_cutoff_utc=base + timedelta(hours=1),
            exit_replay_cutoff_utc=base + timedelta(hours=1),
            shared_risk_ceiling_usdc=D("4.03"),
        )
    assert over_risk.value.code == "SHARED_ENTRY_COST_LIMIT_EXCEEDED"


def _e2e_points():
    start = BASE
    call_snapshot = _message(
        instrument=CALL,
        change_id=100,
        bids=[["new", 9.8, 0.1], ["new", 9.6, 0.1]],
        asks=[["new", 10, 0.1], ["new", 10.2, 0.1]],
    )
    put_snapshot = _message(
        instrument=PUT,
        change_id=200,
        bids=[["new", 8, 0.1], ["new", 7.8, 0.1]],
        asks=[["new", 8.2, 0.1], ["new", 8.4, 0.1]],
    )
    call_exit = _message(
        instrument=CALL,
        kind="change",
        timestamp=_epoch_ms(start + timedelta(hours=1, seconds=-1)),
        change_id=101,
        prev_change_id=100,
        bids=[["change", 9.8, 0.1], ["change", 9.6, 0.1]],
        asks=[["change", 10, 0.1], ["change", 10.2, 0.1]],
    )
    put_exit = _message(
        instrument=PUT,
        kind="change",
        timestamp=_epoch_ms(start + timedelta(hours=1, seconds=-1)),
        change_id=201,
        prev_change_id=200,
        bids=[["change", 8, 0.1], ["change", 7.8, 0.1]],
        asks=[["change", 8.2, 0.1], ["change", 8.4, 0.1]],
    )
    messages = [
        (CALL.instrument_name, call_snapshot, 1, start + timedelta(milliseconds=100)),
        (PUT.instrument_name, put_snapshot, 2, start + timedelta(milliseconds=200)),
        (ETH_USDC_INDEX_SYMBOL, _message(index=True), 3, start + timedelta(milliseconds=300)),
        (CALL.instrument_name, call_exit, 4, start + timedelta(hours=1, milliseconds=-900)),
        (PUT.instrument_name, put_exit, 5, start + timedelta(hours=1, milliseconds=-800)),
        (ETH_USDC_INDEX_SYMBOL, _message(index=True, timestamp=_epoch_ms(start + timedelta(hours=1, seconds=-1))), 6, start + timedelta(hours=1, milliseconds=-700)),
    ]
    rows = [
        _row(message, symbol=symbol, index=index, provider_time=provider_time)
        for symbol, message, index, provider_time in messages
    ]
    return _run(rows, (CALL, PUT))[1]


def test_exclusive_cutoff_honors_provider_submicrosecond_precision() -> None:
    provider_time = "2026-12-01T09:00:00.000000001Z"
    _, points = _run(
        [_row(_message(instrument=CALL), symbol=CALL.instrument_name, index=1, provider_timestamp_text=provider_time)]
    )
    cutoff = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)
    assert points[0].receipt.provider_received_at_utc == cutoff
    assert points[0].receipt.provider_received_epoch_ns > int(cutoff.timestamp()) * 1_000_000_000
    with pytest.raises(TardisEthRawError) as exc:
        _latest_book(points, CALL.instrument_name, cutoff, cutoff, timedelta(seconds=2))
    assert exc.value.code == "QUOTE_CUTOFF_MISSING"


def test_diagnostic_rejects_cutoff_without_fresh_index_and_pair() -> None:
    now = BASE
    rows = [
        _row(_message(instrument=CALL), symbol=CALL.instrument_name, index=1, provider_time=now),
        _row(_message(instrument=PUT), symbol=PUT.instrument_name, index=2, provider_time=now + timedelta(milliseconds=100)),
        _row(_message(index=True), symbol=ETH_USDC_INDEX_SYMBOL, index=3, provider_time=now + timedelta(milliseconds=200)),
    ]
    _, points = _run(rows, (CALL, PUT))
    with pytest.raises(TardisEthRawError) as exc:
        compute_quote_cost_diagnostic(
            points,
            CALL,
            PUT,
            quantity_eth=D("0.1"),
            entry_provider_cutoff_utc=now + timedelta(seconds=3),
            entry_replay_cutoff_utc=now + timedelta(seconds=3, milliseconds=50),
            exit_provider_cutoff_utc=now + timedelta(hours=1),
            exit_replay_cutoff_utc=now + timedelta(hours=1, milliseconds=50),
        )
    assert exc.value.code in {"QUOTE_STALE", "INDEX_STALE"}


def test_caps_cannot_be_relaxed_and_record_limit_fails_closed() -> None:
    with pytest.raises(ValueError):
        RawReplayCaps(max_record_bytes=2 * 1024 * 1024)
    with pytest.raises(ValueError):
        RawReplayCaps(max_compressed_bytes=512 * 1024 * 1024)
    with pytest.raises(ValueError):
        RawReplayCaps(max_materialized_book_levels=400_000)
    rows = [
        _row(_message(instrument=CALL), symbol=CALL.instrument_name, index=1),
        _row(
            _message(instrument=CALL, kind="change", change_id=101, prev_change_id=100),
            symbol=CALL.instrument_name,
            index=2,
        ),
    ]
    transport = _transport(rows)
    adapter = TardisEthRawReplayAdapter((CALL,), caps=RawReplayCaps(max_records=1))
    ticks = iter(LOCAL_BASE + timedelta(milliseconds=index) for index in range(10))
    with pytest.raises(TardisEthRawError) as exc:
        tuple(adapter.read(transport, local_clock=lambda: next(ticks)))
    assert exc.value.code == "RECORD_COUNT_LIMIT"

    adapter = TardisEthRawReplayAdapter(
        (CALL,), caps=RawReplayCaps(max_materialized_book_levels=1)
    )
    with pytest.raises(TardisEthRawError) as materialized:
        tuple(adapter.read(_transport([rows[0]]), local_clock=lambda: LOCAL_BASE))
    assert materialized.value.code == "MATERIALIZED_BOOK_LEVEL_LIMIT"


@pytest.mark.parametrize(
    ("record", "code"),
    [
        (b"not-a-timestamp {\"jsonrpc\":\"2.0\"}\n", "INVALID_PROVIDER_TIMESTAMP"),
        (b"2026-12-01T08:00:00.1234567890Z {}\n", "INVALID_PROVIDER_TIMESTAMP"),
        (b"2026-12-01T08:00:00Z\t{}\n", "TIMESTAMP_PREFIX_INVALID"),
    ],
)
def test_malformed_timestamp_framing_fails_closed(record: bytes, code: str) -> None:
    with pytest.raises(TardisEthRawError) as exc:
        _run([record])
    assert exc.value.code == code


def test_gzip_corruption_truncation_and_expansion_caps_fail_closed() -> None:
    valid = _row(_message(instrument=CALL), symbol=CALL.instrument_name, index=1)
    compressed = gzip.compress(valid, mtime=0)
    for malformed in (b"\x1f\x8bnot-gzip", compressed[:-4]):
        adapter = TardisEthRawReplayAdapter((CALL,))
        with pytest.raises(TardisEthRawError) as exc:
            tuple(adapter.read(io.BytesIO(malformed), local_clock=lambda: LOCAL_BASE))
        assert exc.value.code == "GZIP_STREAM_INVALID"

    adapter = TardisEthRawReplayAdapter((CALL,), caps=RawReplayCaps(max_total_bytes=64))
    with pytest.raises(TardisEthRawError) as expanded:
        tuple(adapter.read(io.BytesIO(compressed), local_clock=lambda: LOCAL_BASE))
    assert expanded.value.code == "TOTAL_BYTE_LIMIT"

    adapter = TardisEthRawReplayAdapter((CALL,), caps=RawReplayCaps(max_compressed_bytes=10))
    with pytest.raises(TardisEthRawError) as compressed_limit:
        tuple(adapter.read(io.BytesIO(compressed), local_clock=lambda: LOCAL_BASE))
    assert compressed_limit.value.code == "COMPRESSED_BYTE_LIMIT"

    adapter = TardisEthRawReplayAdapter((CALL,), caps=RawReplayCaps(max_record_bytes=64))
    with pytest.raises(TardisEthRawError) as line_limit:
        tuple(adapter.read(io.BytesIO(valid), local_clock=lambda: LOCAL_BASE))
    assert line_limit.value.code == "RECORD_BYTE_LIMIT"


def test_standard_fee_premium_cap_uses_decimal_minimum() -> None:
    from ov1.execution.eth_usdc_options_paper import standard_fee_policy

    fee = standard_fee_policy(CALL).fee(
        index_price=D("10000"),
        quantity_contracts=D("0.1"),
        contract_size_eth_per_contract=D("1"),
        option_premium_usdc_per_eth=D("10"),
    )
    assert fee == D("0.125")
