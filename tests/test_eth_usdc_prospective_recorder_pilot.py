from __future__ import annotations

import hashlib
import json
import time as system_time
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace

import pytest

import ov1.market.deribit.public_capture as public_capture
from ov1.market.data import ETH_OPTION_PRODUCT_SCOPE, ETH_RAW_PIPELINE_VERSION
from ov1.market.deribit.eth_usdc_options import (
    EthUsdcInstrument,
    PublicDataAuthorizationExpired,
    PublicRequestEvidence,
)
from ov1.market.deribit.eth_usdc_options_stream import (
    BookStreamCaps,
    EthUsdcBookStreamError,
    EthUsdcOrderBookStreamReducer,
)
from ov1.market.deribit.public_capture import (
    PublicIntegrationBlocked,
    _eth_recorder_nonoverlapping_hour_windows,
    build_eth_usdc_recorder_channels,
    build_public_ws_request,
    capture_public_eth_usdc_recorder_session_sync,
    select_eth_usdc_matching_expiry_future,
    select_eth_usdc_recorder_pair,
)
from ov1.market.normalize import _verified_artifact_records
from ov1.market.storage import (
    CaptureSessionWriter,
    iter_raw_capture_artifact_lines,
    verify_raw_session,
    verify_raw_session_stream,
)

PILOT002 = "OV1_ETH_USDC_PROSPECTIVE_DATA_RECORDER_PILOT_002"
PILOT003 = "OV1_ETH_USDC_PROSPECTIVE_DATA_RECORDER_PILOT_003"


def _row(
    option_type: str,
    strike: int,
    expiry: datetime,
    *,
    instrument_id: int,
    active: bool = True,
) -> dict[str, object]:
    expiry_ms = int(expiry.timestamp() * 1000)
    kind = "C" if option_type == "call" else "P"
    day = expiry.strftime("%d%b%y").upper()
    return {
        "instrument_name": f"ETH_USDC-{day}-{strike}-{kind}",
        "instrument_id": instrument_id,
        "kind": "option",
        "instrument_type": "linear",
        "base_currency": "ETH",
        "quote_currency": "USDC",
        "counter_currency": "USDC",
        "settlement_currency": "USDC",
        "price_index": "eth_usdc",
        "state": "open",
        "is_active": active,
        "option_type": option_type,
        "strike": Decimal(str(strike)),
        "expiration_timestamp": expiry_ms,
        "contract_size": Decimal("1"),
        "min_trade_amount": Decimal("0.1"),
        "tick_size": Decimal("0.2"),
        "tick_size_steps": [],
        "taker_commission": Decimal("0.0003"),
        "mark_price": Decimal("0.01"),
    }


def _selected_rows() -> tuple[list[dict[str, object]], datetime]:
    expiry = datetime(2027, 1, 5, 8, 0, tzinfo=UTC)
    rows = [
        _row("call", 2400, expiry, instrument_id=1),
        _row("put", 2400, expiry, instrument_id=2),
        _row("call", 2450, expiry, instrument_id=3),
        _row("put", 2450, expiry, instrument_id=4),
    ]
    return rows, expiry


def _reducer_instrument() -> EthUsdcInstrument:
    return EthUsdcInstrument.from_api(
        _row(
            "call",
            2400,
            datetime(2027, 1, 5, 8, 0, tzinfo=UTC),
            instrument_id=1,
        )
    )


def test_live_recorder_requires_approval_reference_before_network(tmp_path) -> None:
    approved_at = datetime.now(UTC)
    with pytest.raises(ValueError, match="requires an approval-message reference"):
        capture_public_eth_usdc_recorder_session_sync(
            mission_id=PILOT002,
            authorization_mission_id=PILOT002,
            output_root=tmp_path,
            duration_seconds=60,
            approved_at_utc=approved_at,
            authorization_expires_at_utc=approved_at + timedelta(hours=1),
        )
    assert not tuple(tmp_path.iterdir())


def test_recorder_rejects_authorization_mission_identity_mismatch_before_network(tmp_path) -> None:
    approved_at = datetime.now(UTC)
    with pytest.raises(ValueError, match="mission identity"):
        capture_public_eth_usdc_recorder_session_sync(
            mission_id=PILOT003,
            authorization_mission_id=PILOT002,
            output_root=tmp_path,
            duration_seconds=60,
            approved_at_utc=approved_at,
            authorization_expires_at_utc=approved_at + timedelta(hours=1),
            approval_reference="fixture:mismatched-mission",
        )
    assert not tuple(tmp_path.iterdir())


def test_expired_authorization_stops_before_any_public_acquisition(tmp_path) -> None:
    now = datetime.now(UTC)

    def forbidden_rpc_factory(**_: object) -> object:
        raise AssertionError("expired authorization must stop before constructing the RPC client")

    def forbidden_websocket(*_: object, **__: object) -> object:
        raise AssertionError("expired authorization must stop before opening a WebSocket")

    with pytest.raises(PublicDataAuthorizationExpired, match="expired before recorder start"):
        capture_public_eth_usdc_recorder_session_sync(
            mission_id=PILOT002,
            authorization_mission_id=PILOT002,
            output_root=tmp_path,
            duration_seconds=60,
            approved_at_utc=now - timedelta(hours=2),
            authorization_expires_at_utc=now - timedelta(seconds=1),
            approval_reference="fixture:expired-authorization",
            _rpc_client_factory=forbidden_rpc_factory,
            _websocket_connect=forbidden_websocket,
        )
    assert not tuple(tmp_path.iterdir())


def test_archive_resource_preflight_stops_before_any_public_acquisition(
    tmp_path, monkeypatch
) -> None:
    import ov1.market.deribit.ov1_001_pilot as resource_module

    monkeypatch.setattr(
        public_capture,
        "shutil",
        SimpleNamespace(disk_usage=lambda _: SimpleNamespace(free=0)),
    )
    monkeypatch.setattr(resource_module, "available_memory_bytes", lambda: 8 * 1024**3)
    monkeypatch.setattr(
        resource_module,
        "process_tree_resource_snapshot",
        lambda: {
            "tree_rss_bytes": 64 * 1024**2,
            "tree_cpu_seconds": 0.0,
            "available_ram_bytes": 8 * 1024**3,
        },
    )

    now = datetime.now(UTC)
    def forbidden_rpc_factory(**_: object) -> object:
        raise AssertionError("resource preflight must stop before constructing the RPC client")

    def forbidden_websocket(*_: object, **__: object) -> object:
        raise AssertionError("resource preflight must stop before opening a WebSocket")

    with pytest.raises(PublicIntegrationBlocked, match="resource preflight failed"):
        capture_public_eth_usdc_recorder_session_sync(
            mission_id=PILOT002,
            authorization_mission_id=PILOT002,
            output_root=tmp_path,
            duration_seconds=60,
            approved_at_utc=now - timedelta(seconds=1),
            authorization_expires_at_utc=now + timedelta(hours=1),
            approval_reference="fixture:resource-cap",
            _rpc_client_factory=forbidden_rpc_factory,
            _websocket_connect=forbidden_websocket,
        )
    assert not tuple(tmp_path.iterdir())


def test_selection_is_fixed_expiry_then_index_distance_and_lower_strike_tiebreak() -> None:
    rows, expiry = _selected_rows()
    call, put = select_eth_usdc_recorder_pair(
        rows,
        {"index_price": Decimal("2425"), "estimated_delivery_price": Decimal("2425")},
        now_utc=datetime(2026, 11, 10, 9, 0, tzinfo=UTC),
        duration_seconds=14_400,
    )

    assert call.instrument_name == "ETH_USDC-05JAN27-2400-C"
    assert put.instrument_name == "ETH_USDC-05JAN27-2400-P"
    assert call.expiry_utc == put.expiry_utc == expiry
    assert call.contract_size_eth_per_contract == put.contract_size_eth_per_contract == Decimal("1")
    assert call.minimum_quantity_eth == put.minimum_quantity_eth == Decimal("0.1")


@pytest.mark.parametrize(
    ("receive_span_seconds", "expected"),
    ((0.0, 0), (3_599.9, 0), (3_600.0, 1), (7_200.0, 2), (14_400.0, 4)),
)
def test_nonoverlapping_window_diagnostic_uses_sixty_minute_units(
    receive_span_seconds: float, expected: int
) -> None:
    assert _eth_recorder_nonoverlapping_hour_windows(receive_span_seconds) == expected


def test_selection_rejects_expiry_that_cannot_cover_capture_horizon() -> None:
    near_expiry = datetime(2026, 11, 10, 14, 0, tzinfo=UTC)
    rows = [
        _row("call", 2400, near_expiry, instrument_id=1),
        _row("put", 2400, near_expiry, instrument_id=2),
    ]
    with pytest.raises(PublicIntegrationBlocked, match="no active same-expiry"):
        select_eth_usdc_recorder_pair(
            rows,
            {"index_price": Decimal("2400"), "estimated_delivery_price": Decimal("2400")},
            now_utc=datetime(2026, 11, 10, 9, 0, tzinfo=UTC),
            duration_seconds=14_400,
        )


def test_conflicting_duplicate_metadata_only_disqualifies_its_pair() -> None:
    rows, _ = _selected_rows()
    conflict = dict(rows[0])
    conflict["instrument_id"] = 99
    rows.extend([conflict])
    call, put = select_eth_usdc_recorder_pair(
        rows,
        {"index_price": Decimal("2425"), "estimated_delivery_price": Decimal("2425")},
        now_utc=datetime(2026, 11, 10, 9, 0, tzinfo=UTC),
        duration_seconds=14_400,
    )
    assert call.instrument_name == "ETH_USDC-05JAN27-2450-C"
    assert put.instrument_name == "ETH_USDC-05JAN27-2450-P"


def test_matching_future_must_have_exact_same_expiration_timestamp() -> None:
    expiry = datetime(2027, 1, 5, 8, 0, tzinfo=UTC)
    expiry_ms = int(expiry.timestamp() * 1000)
    exact = {
        "instrument_name": "ETH_USDC-5JAN27",
        "kind": "future",
        "instrument_type": "linear",
        "base_currency": "ETH",
        "quote_currency": "USDC",
        "settlement_currency": "USDC",
        "price_index": "eth_usdc",
        "state": "open",
        "is_active": True,
        "expiration_timestamp": expiry_ms,
    }
    other = {
        **exact,
        "instrument_name": "ETH_USDC-6JAN27",
        "expiration_timestamp": expiry_ms + 86_400_000,
    }
    assert select_eth_usdc_matching_expiry_future([other, exact], expiry_utc=expiry) == exact
    assert select_eth_usdc_matching_expiry_future([other], expiry_utc=expiry) is None


def test_eth_channel_set_is_scoped_and_subscription_builder_is_explicit() -> None:
    channels = build_eth_usdc_recorder_channels(
        "ETH_USDC-5JAN27-2400-C",
        "ETH_USDC-5JAN27-2400-P",
        "ETH_USDC-5JAN27",
    )
    assert len(channels) == 6
    request = json.loads(
        build_public_ws_request(
            "public/subscribe",
            {"channels": list(channels)},
            allowed_channels=channels,
            request_id=1,
            product_scope=ETH_OPTION_PRODUCT_SCOPE,
        )
    )
    assert set(request["params"]["channels"]) == set(channels)
    with pytest.raises(ValueError):
        build_public_ws_request(
            "public/subscribe",
            {"channels": list(channels)},
            allowed_channels=channels,
            request_id=1,
        )


def test_reducer_continuation_preserves_snapshot_without_delta_and_accepts_linked_update() -> None:
    instrument = _reducer_instrument()
    call_channel = f"book.{instrument.instrument_name}.100ms"
    put_channel = "book.ETH_USDC-05JAN27-2400-P.100ms"
    channels = tuple(sorted((call_channel, put_channel, "deribit_price_index.eth_usdc")))
    ack = json.dumps({"jsonrpc": "2.0", "id": 1, "result": list(reversed(channels))}).encode()
    snapshot = json.dumps(
        {
            "jsonrpc": "2.0",
            "method": "subscription",
            "params": {
                "channel": call_channel,
                "data": {
                    "instrument_name": instrument.instrument_name,
                    "type": "snapshot",
                    "timestamp": 1_798_000_000_000,
                    "change_id": 100,
                    "bids": [["new", 2000, 1]],
                    "asks": [["new", 2000.4, 1]],
                },
            },
        }
    ).encode()
    received_at = datetime(2026, 11, 10, 9, 0, tzinfo=UTC)
    first = EthUsdcOrderBookStreamReducer(
        instrument, BookStreamCaps(), subscription_channels=channels
    )
    first.feed(ack, received_at_utc=received_at, received_monotonic_ns=1, expected_request_id=1)
    first.feed(
        snapshot, received_at_utc=received_at, received_monotonic_ns=2, expected_request_id=1
    )
    assert first.book_state is not None

    continuation = EthUsdcOrderBookStreamReducer(
        instrument, BookStreamCaps(), subscription_channels=channels
    )
    ack_hash = hashlib.sha256(ack).hexdigest()
    continuation.seed_continuation(
        first.book_state,
        original_snapshot_change_id=100,
        cumulative_incremental_update_count=0,
        first_update_change_id=None,
        verified_subscription_ack_sha256=ack_hash,
    )
    update = json.dumps(
        {
            "jsonrpc": "2.0",
            "method": "subscription",
            "params": {
                "channel": call_channel,
                "data": {
                    "instrument_name": instrument.instrument_name,
                    "type": "change",
                    "timestamp": 1_798_000_000_100,
                    "change_id": 104,
                    "prev_change_id": 100,
                    "bids": [["change", 2000, 1.5]],
                    "asks": [],
                },
            },
        }
    ).encode()
    receipt = continuation.feed(
        update,
        received_at_utc=received_at + timedelta(milliseconds=1),
        received_monotonic_ns=3,
        expected_request_id=1,
    )
    assert receipt.accepted
    assert continuation.snapshot_change_id == 100
    assert continuation.final_change_id == 104
    assert continuation.book_state is not None
    assert continuation.book_state.bids[0].amount_eth == Decimal("1.5")


def test_recorder_can_preserve_one_sided_book_while_default_reducer_fails_closed() -> None:
    instrument = _reducer_instrument()
    channel = f"book.{instrument.instrument_name}.100ms"
    channels = (channel,)
    ack = json.dumps({"jsonrpc": "2.0", "id": 1, "result": [channel]}).encode()
    snapshot = json.dumps(
        {
            "jsonrpc": "2.0",
            "method": "subscription",
            "params": {
                "channel": channel,
                "data": {
                    "instrument_name": instrument.instrument_name,
                    "type": "snapshot",
                    "timestamp": 1_798_000_000_000,
                    "change_id": 100,
                    "bids": [["new", 2000, 1]],
                    "asks": [["new", 2000.4, 1]],
                },
            },
        }
    ).encode()
    one_sided_change = json.dumps(
        {
            "jsonrpc": "2.0",
            "method": "subscription",
            "params": {
                "channel": channel,
                "data": {
                    "instrument_name": instrument.instrument_name,
                    "type": "change",
                    "timestamp": 1_798_000_000_100,
                    "change_id": 104,
                    "prev_change_id": 100,
                    "bids": [],
                    "asks": [["delete", 2000.4, 0]],
                },
            },
        }
    ).encode()
    received_at = datetime(2026, 11, 10, 9, 0, tzinfo=UTC)

    strict = EthUsdcOrderBookStreamReducer(instrument, subscription_channels=channels)
    observing = EthUsdcOrderBookStreamReducer(
        instrument,
        subscription_channels=channels,
        allow_empty_book_sides=True,
    )
    for reducer in (strict, observing):
        reducer.feed(
            ack,
            received_at_utc=received_at,
            received_monotonic_ns=1,
            expected_request_id=1,
        )
        reducer.feed(
            snapshot,
            received_at_utc=received_at,
            received_monotonic_ns=2,
            expected_request_id=1,
        )

    with pytest.raises(EthUsdcBookStreamError, match="TWO_SIDED_BOOK_REQUIRED"):
        strict.feed(
            one_sided_change,
            received_at_utc=received_at + timedelta(milliseconds=1),
            received_monotonic_ns=3,
            expected_request_id=1,
        )
    receipt = observing.feed(
        one_sided_change,
        received_at_utc=received_at + timedelta(milliseconds=1),
        received_monotonic_ns=3,
        expected_request_id=1,
    )

    assert receipt.accepted
    assert observing.final_change_id == 104
    assert observing.book_state is not None
    assert observing.book_state.bids
    assert observing.book_state.asks == ()


def test_recorder_one_sided_state_restores_without_relaxing_update_validation() -> None:
    instrument = _reducer_instrument()
    channel = f"book.{instrument.instrument_name}.100ms"
    received_at = datetime(2026, 11, 10, 9, 0, tzinfo=UTC)

    def frame(data: dict[str, object]) -> bytes:
        return json.dumps(
            {
                "jsonrpc": "2.0",
                "method": "subscription",
                "params": {"channel": channel, "data": data},
            }
        ).encode()

    reducer = EthUsdcOrderBookStreamReducer(
        instrument, subscription_channels=(channel,), allow_empty_book_sides=True
    )
    ack = json.dumps({"jsonrpc": "2.0", "id": 1, "result": [channel]}).encode()
    reducer.feed(ack, received_at_utc=received_at, received_monotonic_ns=1, expected_request_id=1)
    reducer.feed(
        frame(
            {
                "instrument_name": instrument.instrument_name,
                "type": "snapshot",
                "timestamp": 1_798_000_000_000,
                "change_id": 100,
                "bids": [["new", 2000, 1]],
                "asks": [["new", 2000.4, 1]],
            }
        ),
        received_at_utc=received_at,
        received_monotonic_ns=2,
        expected_request_id=1,
    )
    one_sided = frame(
        {
            "instrument_name": instrument.instrument_name,
            "type": "change",
            "timestamp": 1_798_000_000_100,
            "change_id": 104,
            "prev_change_id": 100,
            "bids": [],
            "asks": [["delete", 2000.4, 0]],
        }
    )
    reducer.feed(
        one_sided,
        received_at_utc=received_at + timedelta(milliseconds=1),
        received_monotonic_ns=3,
        expected_request_id=1,
    )
    assert reducer.book_state is not None and reducer.book_state.asks == ()

    restoration = frame(
        {
            "instrument_name": instrument.instrument_name,
            "type": "change",
            "timestamp": 1_798_000_000_200,
            "change_id": 108,
            "prev_change_id": 104,
            "bids": [],
            "asks": [["new", 2000.4, 1]],
        }
    )
    restored = reducer.feed(
        restoration,
        received_at_utc=received_at + timedelta(milliseconds=2),
        received_monotonic_ns=4,
        expected_request_id=1,
    )
    assert restored.accepted
    assert reducer.book_state is not None and reducer.book_state.asks
    assert reducer.snapshot_change_id == 100
    assert reducer.final_change_id == 108


@pytest.mark.parametrize(
    ("bad_update", "error_code"),
    (
        ({"change_id": 109, "prev_change_id": 107, "bids": [], "asks": []}, "SEQUENCE_GAP"),
        (
            {
                "change_id": 109,
                "prev_change_id": 100,
                "bids": [],
                "asks": [["delete", 2000.4, 0], ["new", 2000.4, 1]],
            },
            "DUPLICATE_BOOK_ACTION",
        ),
        (
            {
                "change_id": 109,
                "prev_change_id": 100,
                "bids": [],
                "asks": [["invalid", 2000.4, 1]],
            },
            "MALFORMED_BOOK_ACTION",
        ),
    ),
)
def test_empty_side_observation_mode_still_rejects_bad_updates(
    bad_update: dict[str, object], error_code: str
) -> None:
    instrument = _reducer_instrument()
    channel = f"book.{instrument.instrument_name}.100ms"
    received_at = datetime(2026, 11, 10, 9, 0, tzinfo=UTC)
    reducer = EthUsdcOrderBookStreamReducer(
        instrument, subscription_channels=(channel,), allow_empty_book_sides=True
    )
    ack = json.dumps({"jsonrpc": "2.0", "id": 1, "result": [channel]}).encode()
    snapshot = json.dumps(
        {
            "jsonrpc": "2.0",
            "method": "subscription",
            "params": {
                "channel": channel,
                "data": {
                    "instrument_name": instrument.instrument_name,
                    "type": "snapshot",
                    "timestamp": 1_798_000_000_000,
                    "change_id": 100,
                    "bids": [["new", 2000, 1]],
                    "asks": [["new", 2000.4, 1]],
                },
            },
        }
    ).encode()
    reducer.feed(ack, received_at_utc=received_at, received_monotonic_ns=1, expected_request_id=1)
    reducer.feed(
        snapshot,
        received_at_utc=received_at,
        received_monotonic_ns=2,
        expected_request_id=1,
    )
    update = json.dumps(
        {
            "jsonrpc": "2.0",
            "method": "subscription",
            "params": {
                "channel": channel,
                "data": {
                    "instrument_name": instrument.instrument_name,
                    "type": "change",
                    "timestamp": 1_798_000_000_100,
                    **bad_update,
                },
            },
        }
    ).encode()
    with pytest.raises(EthUsdcBookStreamError, match=error_code):
        reducer.feed(
            update,
            received_at_utc=received_at + timedelta(milliseconds=1),
            received_monotonic_ns=3,
            expected_request_id=1,
        )


def test_observation_reducer_can_preserve_empty_side_in_initial_snapshot() -> None:
    instrument = _reducer_instrument()
    channel = f"book.{instrument.instrument_name}.100ms"
    ack = json.dumps({"jsonrpc": "2.0", "id": 1, "result": [channel]}).encode()
    snapshot = json.dumps(
        {
            "jsonrpc": "2.0",
            "method": "subscription",
            "params": {
                "channel": channel,
                "data": {
                    "instrument_name": instrument.instrument_name,
                    "type": "snapshot",
                    "timestamp": 1_798_000_000_000,
                    "change_id": 100,
                    "bids": [["new", 2000, 1]],
                    "asks": [],
                },
            },
        }
    ).encode()
    received_at = datetime(2026, 11, 10, 9, 0, tzinfo=UTC)
    strict = EthUsdcOrderBookStreamReducer(instrument, subscription_channels=(channel,))
    observing = EthUsdcOrderBookStreamReducer(
        instrument, subscription_channels=(channel,), allow_empty_book_sides=True
    )
    for reducer in (strict, observing):
        reducer.feed(
            ack,
            received_at_utc=received_at,
            received_monotonic_ns=1,
            expected_request_id=1,
        )

    with pytest.raises(EthUsdcBookStreamError, match="SNAPSHOT_DEPTH_INVALID"):
        strict.feed(
            snapshot,
            received_at_utc=received_at,
            received_monotonic_ns=2,
            expected_request_id=1,
        )
    receipt = observing.feed(
        snapshot,
        received_at_utc=received_at,
        received_monotonic_ns=2,
        expected_request_id=1,
    )

    assert receipt.accepted
    assert observing.book_state is not None
    assert observing.book_state.bids
    assert observing.book_state.asks == ()


def test_eth_capture_writer_records_clean_connection_close_without_inventing_gap(tmp_path) -> None:
    session_id = "eth-recorder-test"
    call_id = "ETH_USDC-5JAN27-2400-C"
    put_id = "ETH_USDC-5JAN27-2400-P"
    channels = build_eth_usdc_recorder_channels(call_id, put_id, None)
    writer = CaptureSessionWriter(
        tmp_path,
        session_id=session_id,
        capture_config_hash="a" * 64,
        capture_software_commit="test",
        source_methods=("public/subscribe",),
        source_channels=(),
        product_scope=ETH_OPTION_PRODUCT_SCOPE,
        normalizer_version=ETH_RAW_PIPELINE_VERSION,
    )
    writer.set_source_channels(channels)
    writer.set_instrument_ids((call_id, put_id))
    writer.append_lifecycle(
        "CONNECTING", continuity_id="continuity-001", connection_id="eth-ws-000"
    )
    writer.append_lifecycle("CONNECTED", continuity_id="continuity-001", connection_id="eth-ws-000")
    writer.append_lifecycle(
        "CONNECTION_CLOSED", continuity_id="continuity-001", connection_id="eth-ws-000"
    )
    writer.stop()
    manifest = writer.seal()
    summary = verify_raw_session_stream(writer.directory)
    assert manifest.product_scope == ETH_OPTION_PRODUCT_SCOPE
    assert summary.disconnect_count == 0
    assert summary.gap_count == 0
    assert manifest.raw_artifacts[0].file_name.endswith(".jsonl")


def test_eth_gzip_raw_capture_roundtrips_and_verifies_physical_hash(tmp_path) -> None:
    writer = CaptureSessionWriter(
        tmp_path,
        session_id="eth-gzip-test",
        capture_config_hash="c" * 64,
        capture_software_commit="test",
        source_methods=("public/subscribe",),
        source_channels=(),
        max_chunk_bytes=4096,
        max_session_bytes=4096,
        product_scope=ETH_OPTION_PRODUCT_SCOPE,
        normalizer_version=ETH_RAW_PIPELINE_VERSION,
        compress_raw_chunks=True,
    )
    writer.append_lifecycle(
        "CONNECTING", continuity_id="continuity-001", connection_id="eth-ws-000"
    )
    writer.append_lifecycle(
        "CONNECTED", continuity_id="continuity-001", connection_id="eth-ws-000"
    )
    writer.append_lifecycle(
        "CONNECTION_CLOSED", continuity_id="continuity-001", connection_id="eth-ws-000"
    )
    writer.stop()
    manifest = writer.seal()

    raw_paths = [writer.directory / item.file_name for item in manifest.raw_artifacts]
    logical_artifacts = [b"".join(iter_raw_capture_artifact_lines(path)) for path in raw_paths]
    assert all(item.file_name.endswith(".jsonl.gz") for item in manifest.raw_artifacts)
    assert all(
        hashlib.sha256(path.read_bytes()).hexdigest() == item.sha256
        for path, item in zip(raw_paths, manifest.raw_artifacts, strict=True)
    )
    assert writer.total_bytes_written == sum(path.stat().st_size for path in raw_paths)
    assert writer.uncompressed_bytes_written == sum(len(item) for item in logical_artifacts)
    assert all(item.endswith(b"\n") for item in logical_artifacts)
    assert verify_raw_session_stream(writer.directory).record_count == manifest.record_count
    verified = verify_raw_session(writer.directory)
    assert len(verified.records) == manifest.record_count
    assert sum(
        len(_verified_artifact_records(writer.directory, manifest, artifact))
        for artifact in manifest.raw_artifacts
    ) == manifest.record_count


def test_raw_chunk_compression_is_rejected_outside_eth_recorder_profile(tmp_path) -> None:
    with pytest.raises(ValueError, match="ETH options recorder profile"):
        CaptureSessionWriter(
            tmp_path,
            session_id="btc-compress-guard",
            capture_config_hash="d" * 64,
            capture_software_commit="test",
            source_methods=("public/subscribe",),
            source_channels=(),
            compress_raw_chunks=True,
        )
    assert not tuple(tmp_path.iterdir())


def test_eth_writer_rejects_cross_product_channel(tmp_path) -> None:
    writer = CaptureSessionWriter(
        tmp_path,
        session_id="eth-scope-test",
        capture_config_hash="b" * 64,
        capture_software_commit="test",
        source_methods=("public/subscribe",),
        source_channels=(),
        product_scope=ETH_OPTION_PRODUCT_SCOPE,
        normalizer_version=ETH_RAW_PIPELINE_VERSION,
    )
    with pytest.raises(ValueError, match="public Deribit allowlist"):
        writer.set_source_channels(("book.BTC_USDC-10NOV26-100000-C.100ms",))


@pytest.mark.parametrize(
    (
        "duration_seconds",
        "reconnect_budget",
        "expected_status",
        "expected_stop_reason",
        "expected_connections",
        "expected_reconnects",
        "expected_raw_only_frames",
        "stop_injection",
        "mission_id",
    ),
    (
        (60, 2, "DATA_RECORDER_PILOT_PASS", "DURATION_ELAPSED", 2, 1, 0, None, PILOT002),
        (14_400, 2, "DATA_RECORDER_PILOT_PASS", "DURATION_ELAPSED", 2, 1, 0, None, PILOT002),
        (60, 0, "DATA_RECORDER_PILOT_PARTIAL", "NETWORK", 1, 0, 1, None, PILOT002),
        (
            60,
            2,
            "DATA_RECORDER_PILOT_PARTIAL",
            "RESOURCE_SAFETY",
            2,
            1,
            0,
            "RESOURCE_CAP",
            PILOT002,
        ),
        (
            60,
            2,
            "DATA_RECORDER_PILOT_PARTIAL",
            "AUTHORIZATION_EXPIRED",
            1,
            0,
            0,
            "AUTHORIZATION_EXPIRY",
            PILOT002,
        ),
        (60, 2, "DATA_RECORDER_PILOT_PASS", "DURATION_ELAPSED", 2, 1, 0, None, PILOT003),
    ),
)
def test_recorder_entrypoint_with_fixture_transports_stays_synthetic_and_flat(
    tmp_path,
    monkeypatch,
    duration_seconds: int,
    reconnect_budget: int,
    expected_status: str,
    expected_stop_reason: str,
    expected_connections: int,
    expected_reconnects: int,
    expected_raw_only_frames: int,
    stop_injection: str | None,
    mission_id: str,
) -> None:
    class ControlledDateTime(datetime):
        instant: datetime | None = None

        @classmethod
        def now(cls, tz=None):
            if cls.instant is None:
                return super().now(tz)
            return cls.fromtimestamp(cls.instant.timestamp(), tz or UTC)

    class FakeClock:
        def __init__(self) -> None:
            self.value = system_time.monotonic()
            self._monotonic_origin = self.value
            self._perf_counter_origin = system_time.perf_counter_ns()

        def monotonic(self) -> float:
            return self.value

        def perf_counter_ns(self) -> int:
            return self._perf_counter_origin + int(
                (self.value - self._monotonic_origin) * 1_000_000_000
            )

    fake_clock = FakeClock()
    monkeypatch.setattr(public_capture, "ETH_RECORDER_MAX_RECONNECTS", reconnect_budget)
    monkeypatch.setattr(
        public_capture,
        "time",
        SimpleNamespace(monotonic=fake_clock.monotonic, perf_counter_ns=fake_clock.perf_counter_ns),
    )
    monkeypatch.setattr(
        public_capture,
        "shutil",
        SimpleNamespace(disk_usage=lambda _: SimpleNamespace(free=20 * 1024**3)),
    )
    import ov1.market.deribit.ov1_001_pilot as resource_module

    def resource_snapshot() -> dict[str, int | float]:
        resource_exhausted = (
            stop_injection == "RESOURCE_CAP"
            and fake_clock.value - fake_clock._monotonic_origin >= 5.0
        )
        return {
            "tree_rss_bytes": (600 if resource_exhausted else 64) * 1024**2,
            "tree_cpu_seconds": 1.0 + fake_clock.value / 10,
            "available_ram_bytes": 8 * 1024**3,
        }

    monkeypatch.setattr(resource_module, "available_memory_bytes", lambda: 8 * 1024**3)
    monkeypatch.setattr(
        resource_module,
        "process_tree_resource_snapshot",
        resource_snapshot,
    )
    if stop_injection == "AUTHORIZATION_EXPIRY":
        import ov1.market.deribit.eth_usdc_options_stream as book_stream

        ControlledDateTime.instant = datetime.now(UTC)
        monkeypatch.setattr(public_capture, "datetime", ControlledDateTime)
        monkeypatch.setattr(book_stream, "datetime", ControlledDateTime)

    rows, expiry = _selected_rows()
    expiry_ms = int(expiry.timestamp() * 1000)
    future = {
        "instrument_name": "ETH_USDC-5JAN27",
        "instrument_id": 10,
        "kind": "future",
        "instrument_type": "linear",
        "base_currency": "ETH",
        "quote_currency": "USDC",
        "settlement_currency": "USDC",
        "price_index": "eth_usdc",
        "state": "open",
        "is_active": True,
        "expiration_timestamp": expiry_ms,
    }
    index = {
        "index_name": "eth_usdc",
        "index_price": "2425",
        "estimated_delivery_price": "2425",
    }

    class FakeRpc:
        prior_request_count = 0

        def __init__(self, **_: object) -> None:
            self.requests: list[SimpleNamespace] = []

        def post(self, method, params, *, on_request_attempt):
            assert len(self.requests) < 8
            sequence = len(self.requests) + 1
            requested = datetime.now(UTC).isoformat().replace("+00:00", "Z")
            url = f"https://www.deribit.com/api/v2/{method}"
            on_request_attempt(sequence, url, requested)
            if method == "public/get_index_price":
                result = index
            elif method == "public/get_instruments" and params["kind"] == "option":
                result = rows
            elif method == "public/get_instruments" and params["kind"] == "future":
                result = [future]
            elif method == "public/get_instrument":
                result = next(
                    row for row in rows if row["instrument_name"] == params["instrument_name"]
                )
            else:
                raise AssertionError(f"unexpected fake public method {method}")
            body = json.dumps(
                {"jsonrpc": "2.0", "id": sequence, "result": result},
                default=str,
                separators=(",", ":"),
            ).encode("utf-8")
            evidence = PublicRequestEvidence(
                sequence=sequence,
                method=method,
                params=params,
                request_url=url,
                requested_at_utc=requested,
                received_at_utc=datetime.now(UTC).isoformat().replace("+00:00", "Z"),
                http_status=200,
                body_bytes=len(body),
                complete=True,
                body_sha256=hashlib.sha256(body).hexdigest(),
                content_encoding="identity",
                content_type="application/json",
                request_id=sequence,
                response_id_json=str(sequence),
                response_jsonrpc="2.0",
            )
            self.requests.append(evidence)
            return SimpleNamespace(request=evidence, raw_body=body, result=result)

    class FakeWebSocket:
        def __init__(
            self,
            *,
            disconnect_after_frames: bool,
            index_prices: tuple[float, ...],
            snapshot_change_ids: tuple[int, int],
            capture_duration_seconds: int,
            timestamp_regression: bool = False,
        ) -> None:
            self.sent: list[str] = []
            self.frames: list[str] = []
            self.disconnect_after_frames = disconnect_after_frames
            self.index_prices = index_prices
            self.snapshot_change_ids = snapshot_change_ids
            self.capture_duration_seconds = capture_duration_seconds
            self.timestamp_regression = timestamp_regression

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_: object) -> None:
            return None

        async def send(self, payload: str) -> None:
            self.sent.append(payload)
            request = json.loads(payload)
            channels = tuple(request["params"]["channels"])
            self.frames.append(
                json.dumps(
                    {"jsonrpc": "2.0", "id": request["id"], "result": list(reversed(channels))}
                )
            )
            stamp = int(datetime.now(UTC).timestamp() * 1000)
            for instrument_name, change_id in zip(
                ("ETH_USDC-05JAN27-2400-C", "ETH_USDC-05JAN27-2400-P"),
                self.snapshot_change_ids,
                strict=True,
            ):
                channel = f"book.{instrument_name}.100ms"
                self.frames.append(
                    json.dumps(
                        {
                            "jsonrpc": "2.0",
                            "method": "subscription",
                            "params": {
                                "channel": channel,
                                "data": {
                                    "instrument_name": instrument_name,
                                    "type": "snapshot",
                                    "timestamp": stamp,
                                    "change_id": change_id,
                                    "bids": [["new", 1.0, 1.0]],
                                    "asks": [["new", 1.2, 1.0]],
                                },
                            },
                        }
                    )
                )
            put_channel = "book.ETH_USDC-05JAN27-2400-P.100ms"
            put_snapshot_id = self.snapshot_change_ids[1]

            def put_change(
                change_id: int,
                prev_change_id: int,
                timestamp: int,
                *,
                bids: list[list[object]],
                asks: list[list[object]],
            ) -> None:
                self.frames.append(
                    json.dumps(
                        {
                            "jsonrpc": "2.0",
                            "method": "subscription",
                            "params": {
                                "channel": put_channel,
                                "data": {
                                    "instrument_name": "ETH_USDC-05JAN27-2400-P",
                                    "type": "change",
                                    "timestamp": timestamp,
                                    "change_id": change_id,
                                    "prev_change_id": prev_change_id,
                                    "bids": bids,
                                    "asks": asks,
                                },
                            },
                        }
                    )
                )

            if self.timestamp_regression:
                put_change(
                    put_snapshot_id + 1,
                    put_snapshot_id,
                    stamp + 1,
                    bids=[],
                    asks=[["delete", 1.2, 0]],
                )
                put_change(
                    put_snapshot_id + 2,
                    put_snapshot_id + 1,
                    stamp,
                    bids=[["new", 1.1, 1.0]],
                    asks=[],
                )
                put_change(
                    put_snapshot_id + 3,
                    put_snapshot_id + 2,
                    stamp + 2,
                    bids=[["new", 1.1, 1.0]],
                    asks=[],
                )
            else:
                put_change(
                    put_snapshot_id + 1,
                    put_snapshot_id,
                    stamp + 1,
                    bids=[["new", 0.8, 1.0]],
                    asks=[],
                )
            for price in self.index_prices:
                self.frames.append(
                    json.dumps(
                        {
                            "jsonrpc": "2.0",
                            "method": "subscription",
                            "params": {
                                "channel": "deribit_price_index.eth_usdc",
                                "data": {
                                    "index_name": "eth_usdc",
                                    "price": price,
                                    "timestamp": stamp,
                                },
                            },
                        }
                    )
                )

        async def recv(self) -> str:
            if self.frames:
                fake_clock.value += 0.01
                frame = self.frames.pop(0)
                if (
                    stop_injection == "RESOURCE_CAP"
                    and len(fake_sockets) > 1
                    and not self.frames
                ):
                    fake_clock.value += 5.1
                return frame
            if self.disconnect_after_frames:
                self.disconnect_after_frames = False
                if stop_injection == "AUTHORIZATION_EXPIRY":
                    assert ControlledDateTime.instant is not None
                    ControlledDateTime.instant += timedelta(seconds=601)
                raise OSError("controlled fixture reconnect")
            fake_clock.value = fake_clock._monotonic_origin + self.capture_duration_seconds
            raise TimeoutError

    ws_connections: list[str] = []
    fake_sockets: list[FakeWebSocket] = []

    def fake_websocket_connect(url: str, **_: object) -> FakeWebSocket:
        ws_connections.append(url)
        socket = (
            FakeWebSocket(
                disconnect_after_frames=True,
                index_prices=(2400.0,),
                snapshot_change_ids=(100, 200),
                capture_duration_seconds=duration_seconds,
                timestamp_regression=stop_injection != "AUTHORIZATION_EXPIRY",
            )
            if len(fake_sockets) == 0
            else FakeWebSocket(
                disconnect_after_frames=False,
                index_prices=(2425.0, 2430.0),
                snapshot_change_ids=(300, 400),
                capture_duration_seconds=duration_seconds,
            )
        )
        fake_sockets.append(socket)
        return socket

    started = (
        ControlledDateTime.now(UTC)
        if stop_injection == "AUTHORIZATION_EXPIRY"
        else datetime.now(UTC)
    )
    original_integrity_check = public_capture._sqlite_integrity_snapshot

    def delayed_integrity_check(*args: object, **kwargs: object) -> str:
        fake_clock.value += 7.0
        return original_integrity_check(*args, **kwargs)

    monkeypatch.setattr(
        public_capture, "_sqlite_integrity_snapshot", delayed_integrity_check
    )
    stop_details: list[dict[str, object]] = []
    original_writer_stop = CaptureSessionWriter.stop

    def record_stop_details(writer, *args, **kwargs):
        details = kwargs.get("details")
        if isinstance(details, dict):
            stop_details.append(dict(details))
        return original_writer_stop(writer, *args, **kwargs)

    monkeypatch.setattr(CaptureSessionWriter, "stop", record_stop_details)
    outcome = capture_public_eth_usdc_recorder_session_sync(
        mission_id=mission_id,
        authorization_mission_id=mission_id,
        output_root=tmp_path,
        duration_seconds=duration_seconds,
        approved_at_utc=started - timedelta(seconds=1),
        authorization_expires_at_utc=started
        + (
                timedelta(seconds=600)
            if stop_injection == "AUTHORIZATION_EXPIRY"
            else timedelta(days=1)
        ),
        approval_reference="fixture:recorder-test-message",
        _rpc_client_factory=FakeRpc,
        _websocket_connect=fake_websocket_connect,
    )

    assert outcome.status == expected_status
    assert stop_details
    assert all(item.get("mission_id") == mission_id for item in stop_details)
    assert outcome.stop_reason == expected_stop_reason
    assert outcome.public_request_attempts == 5
    assert outcome.websocket_connections == expected_connections
    assert outcome.reconnect_attempts == expected_reconnects
    assert len(ws_connections) == expected_connections
    assert [len(socket.sent) for socket in fake_sockets] == [1] * expected_connections
    if duration_seconds == 14_400:
        assert outcome.elapsed_seconds == 14_400
    assert outcome.selected_instruments == (
        "ETH_USDC-05JAN27-2400-C",
        "ETH_USDC-05JAN27-2400-P",
    )
    directory = outcome.session_directory
    report = json.loads((directory / "diagnostics-report.json").read_text(encoding="utf-8"))
    assert report["mission_id"] == mission_id
    assert directory.parent == tmp_path
    assert report["classification"] == "CONTROLLED_SYNTHETIC_FIXTURE"
    assert report["purpose"] == "NON_ALPHA_ENGINEERING_PROBE"
    assert report["dataset_classification"] == "CONTROLLED_SYNTHETIC_FIXTURE"
    assert report["strategy_actionability"] == "PARKED"
    assert report["strategy_evaluations"] == report["paper_orders"] == report["fills"] == 0
    assert report["accounting"]["starting_cash_usdc"] == "100"
    assert report["accounting"]["final_cash_usdc"] == "100"
    assert report["accounting"]["aggregate_risk_usdc"] == "0"
    assert report["integrity"]["runtime_snapshot_reopen"] == "PASS"
    assert report["integrity"]["paper_journal_replay"] == "AVAILABLE"
    assert report["diagnostics"]["reconnect_count_from_capture_manifest"] == expected_reconnects
    assert report["diagnostics"]["sequence_gap_count_from_capture_manifest"] == 1
    assert report["diagnostics"]["unknown_sequence_gap_count_from_capture_manifest"] == 1
    expected_index_count = 2 if expected_reconnects else 1
    assert report["diagnostics"]["index_observation_count"] == expected_index_count
    assert report["diagnostics"]["index_return_count"] == expected_index_count - 1
    assert report["elapsed_seconds"] == outcome.elapsed_seconds
    if expected_stop_reason == "DURATION_ELAPSED":
        assert report["elapsed_seconds"] == duration_seconds
    assert report["post_capture_verification_seconds"] == 14.0
    assert (
        report["diagnostics"]["potential_nonoverlapping_60_minute_windows_by_market_receive_span"]
        == 0
    )
    reconstruction = report["diagnostics"]["book_reconstruction"]
    if stop_injection != "AUTHORIZATION_EXPIRY":
        assert len(reconstruction["timestamp_anomalies"]) == 1
        anomaly = reconstruction["timestamp_anomalies"][0]
        assert anomaly["reason_code"] == "EVENT_TIMESTAMP_REGRESSION"
        assert anomaly["sequence_link_matches_last_accepted_change_id"] is True
        assert anomaly["trading_actionability"] == "BLOCKED"
        assert anomaly["recovery_action"] == (
            "FORCE_FRESH_SNAPSHOT_RECONNECT"
            if expected_reconnects
            else "RAW_ONLY_RECONNECT_BUDGET_EXHAUSTED"
        )
    else:
        assert reconstruction["timestamp_anomalies"] == []
        assert report["authorization"]["stopped_before_or_at_expiry"] is True
    if stop_injection == "RESOURCE_CAP":
        assert (
            report["resources"]["peak_process_tree_rss_bytes"]
            > report["resources"]["process_rss_limit_bytes"]
        )
    assert reconstruction["raw_only_book_frames_after_anomaly_by_instrument"] == (
        {"ETH_USDC-05JAN27-2400-P": 1}
        if expected_raw_only_frames
        else {}
    )
    assert report["network"]["websocket_frames_received"] > 0
    put_depth = report["diagnostics"]["latest_book_depth_at_minimum_quantity"]["put"]
    if expected_reconnects:
        assert put_depth["ask"]["sufficient_displayed_depth"] is True
        assert put_depth["change_id"] == 401
    else:
        assert put_depth is None
    assert report["resources"]["raw_capture_compression"] == "gzip"
    assert (
        report["resources"]["raw_capture_bytes"]
        < report["resources"]["raw_capture_uncompressed_bytes"]
    )
    authorization = json.loads(
        (directory / "owner-authorization.json").read_text(encoding="utf-8")
    )
    assert authorization["approval_reference"] == "fixture:recorder-test-message"
    assert authorization["mission_id"] == mission_id
    preregistration = json.loads(
        (directory / "pilot-preregistration.json").read_text(encoding="utf-8")
    )
    assert preregistration["mission_id"] == mission_id
    final_receipt = json.loads((directory / "final-receipt.json").read_text(encoding="utf-8"))
    assert final_receipt["mission_id"] == mission_id
    manifest = json.loads((directory / "sha256-manifest.json").read_text(encoding="utf-8"))
    assert manifest["session_id"] == outcome.session_id
    assert all(
        hashlib.sha256((directory / item["file"]).read_bytes()).hexdigest() == item["sha256"]
        for item in manifest["files"]
    )
    capture_manifest = json.loads(
        (directory / "capture-manifest.json").read_text(encoding="utf-8")
    )
    if "mission_id" in capture_manifest:
        assert capture_manifest["mission_id"] == mission_id
    assert all(
        item["file_name"].endswith(".jsonl.gz")
        for item in capture_manifest["raw_artifacts"]
    )
    raw_records = [
        json.loads(line)
        for artifact in capture_manifest["raw_artifacts"]
        for line in iter_raw_capture_artifact_lines(directory / artifact["file_name"])
    ]
    put_raw = [
        record
        for record in raw_records
        if record.get("channel_or_method") == "book.ETH_USDC-05JAN27-2400-P.100ms"
    ]
    put_changes_by_epoch = [
        (record["continuity_id"], json.loads(record["raw_payload_text"])["params"]["data"])
        for record in put_raw
        if record["record_type"] == "market_data"
    ]
    if expected_reconnects:
        assert anomaly["recovery_target_continuity_id"] == "continuity-002"
        recovered_epochs = [
            epoch
            for epoch in reconstruction["observation_epochs"]
            if epoch["instrument_id"] == "ETH_USDC-05JAN27-2400-P"
            and epoch["continuity_id"] == anomaly["recovery_target_continuity_id"]
        ]
        assert len(recovered_epochs) == 1
        assert recovered_epochs[0]["reason"] == "FRESH_RECONNECT_SNAPSHOT"
        assert recovered_epochs[0]["snapshot_change_id"] == 400
        assert recovered_epochs[0]["prior_book_state_reused"] is False
        recovered_put_events = [
            data
            for continuity, data in put_changes_by_epoch
            if continuity == "continuity-002"
        ]
        assert recovered_put_events[0]["type"] == "snapshot"
        assert recovered_put_events[0]["change_id"] == 400
        assert recovered_put_events[1]["prev_change_id"] == 400
        assert recovered_put_events[1]["change_id"] == 401
        assert all(data.get("change_id") != 203 for _, data in put_changes_by_epoch)
    elif expected_raw_only_frames:
        assert any(data.get("change_id") == 203 for _, data in put_changes_by_epoch)
    else:
        assert all(data.get("change_id") != 203 for _, data in put_changes_by_epoch)
