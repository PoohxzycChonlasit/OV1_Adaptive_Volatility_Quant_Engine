from __future__ import annotations

import asyncio
import json
import threading
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from ov1.market.data import (
    DERIVATIVE_PRODUCT_SCOPE,
    MANIFEST_SCHEMA_VERSION_V2,
    NORMALIZER_VERSION_V2,
    NormalizedFutureBook,
    NormalizedInstrumentState,
    canonical_json,
)
from ov1.market.deribit import ov1_001_pilot, public_capture
from ov1.market.deribit.ov1_001_pilot import (
    PilotResourceObserver,
    load_pilot_config,
    select_pilot_instruments,
    validate_pilot_startup_resources,
)
from ov1.market.deribit.public_capture import (
    PublicIntegrationBlocked,
    build_public_pilot_channels,
    validate_public_pilot_channels,
)
from ov1.market.normalize import normalize_session
from ov1.market.storage import CaptureSessionWriter, verify_raw_session

OPTION_METHODS = (
    "public/get_index_price",
    "public/get_instrument",
    "public/get_instruments",
    "public/subscribe",
    "public/test",
)


def _timestamp(day: int) -> int:
    return int(datetime(2026, 10, day, tzinfo=UTC).timestamp() * 1000)


def _instrument(
    name: str,
    *,
    kind: str,
    expiration: int | None,
    option_type: str | None = None,
    strike: int | None = None,
) -> dict[str, Any]:
    value: dict[str, Any] = {
        "instrument_name": name,
        "kind": kind,
        "base_currency": "BTC",
        "quote_currency": "USDC",
        "settlement_currency": "USDC",
        "contract_size": 1,
        "min_trade_amount": 0.1,
        "tick_size": 0.0001,
        "state": "open",
        "is_active": True,
    }
    if expiration is not None:
        value["expiration_timestamp"] = expiration
    if option_type is not None:
        value["option_type"] = option_type
    if strike is not None:
        value["strike"] = strike
    return value


def _catalogs() -> tuple[
    list[dict[str, Any]], list[dict[str, Any]], dict[str, Any], dict[str, Any]
]:
    options: list[dict[str, Any]] = []
    futures: list[dict[str, Any]] = []
    for day in (2, 9):
        expiry = _timestamp(day)
        date_code = datetime(2026, 10, day, tzinfo=UTC).strftime("%d%b%y").upper()
        for strike in (95_000, 100_000, 105_000, 110_000):
            for side, suffix in (("call", "C"), ("put", "P")):
                name = f"BTC_USDC-{date_code}-{strike}-{suffix}"
                options.append(
                    _instrument(
                        name,
                        kind="option",
                        expiration=expiry,
                        option_type=side,
                        strike=strike,
                    )
                )
        futures.append(_instrument(f"BTC_USDC-{date_code}", kind="future", expiration=expiry))
    index = {"index_name": "btc_usdc", "index_price": 100_000}
    perpetual = _instrument("BTC_USDC-PERPETUAL", kind="future", expiration=None)
    return options, futures, index, perpetual


def test_pilot_selector_chooses_nearest_safe_expiries_and_moneyness_pairs() -> None:
    options, futures, index, perpetual = _catalogs()
    as_of = datetime(2026, 9, 29, tzinfo=UTC)
    selected = select_pilot_instruments(
        options,
        futures,
        index,
        perpetual,
        now_utc=as_of,
        minimum_expiry_remaining_seconds=100_800,
    )
    reversed_selection = select_pilot_instruments(
        list(reversed(options)),
        list(reversed(futures)),
        index,
        perpetual,
        now_utc=as_of,
        minimum_expiry_remaining_seconds=100_800,
    )

    assert selected == reversed_selection
    assert len(selected.expiries) == 2
    assert len(selected.option_ids) == 12
    assert selected.future_ids == ("BTC_USDC-02OCT26", "BTC_USDC-09OCT26")
    assert all(len(expiry.paired_strikes) == 3 for expiry in selected.expiries)
    assert all(
        [pair["strike_usdc_per_btc"] for pair in expiry.paired_strikes][:3]
        == ["100000", "105000", "95000"]
        for expiry in selected.expiries
    )
    assert selected.perpetual_metadata["expiration_timestamp_ms"] is None


def test_pilot_selector_rejects_incomplete_or_unsafe_expiry_universe() -> None:
    options, futures, index, perpetual = _catalogs()
    only_one_expiry = [item for item in options if "02OCT26" in item["instrument_name"]]
    with pytest.raises(PublicIntegrationBlocked, match="two safe active expiries"):
        select_pilot_instruments(
            only_one_expiry,
            futures,
            index,
            perpetual,
            now_utc=datetime(2026, 9, 29, tzinfo=UTC),
            minimum_expiry_remaining_seconds=100_800,
        )


def test_pilot_channel_set_is_bounded_and_public() -> None:
    options, futures, index, perpetual = _catalogs()
    selected = select_pilot_instruments(
        options,
        futures,
        index,
        perpetual,
        now_utc=datetime(2026, 9, 29, tzinfo=UTC),
        minimum_expiry_remaining_seconds=100_800,
    )
    channels = build_public_pilot_channels(selected.option_ids, selected.future_ids)
    validate_public_pilot_channels(channels, selected.option_ids, selected.future_ids)
    assert len(channels) == 50
    assert any(channel.startswith("instrument.state.option.") for channel in channels)
    assert any(channel.startswith("instrument.state.future.") for channel in channels)
    assert all("private" not in channel for channel in channels)


def test_pilot_configuration_loads_and_binds_four_hour_expiry_cutoff() -> None:
    config, digest = load_pilot_config()
    assert len(digest) == 64
    assert config.max_duration_seconds == 14_400
    assert config.minimum_expiry_remaining_seconds == 100_800
    assert config.max_records == 1_100_000
    assert config.max_chunk_bytes == 25_165_824
    assert config.session_soft_limit_bytes == 2_415_919_104
    assert config.session_hard_limit_bytes == 2_684_354_560
    assert config.normalized_hard_limit_bytes == 1_610_612_736
    assert config.minimum_free_disk_bytes == 1_073_741_824
    assert config.minimum_startup_free_disk_bytes == 5_905_580_032
    assert config.minimum_available_ram_bytes == 1_140_850_688
    assert config.max_process_tree_rss_bytes == 603_979_776
    assert config.private_api_allowed is False
    assert config.live_trading_enabled is False


def test_four_hour_launch_fails_closed_below_measured_ram_reserve() -> None:
    config, _ = load_pilot_config()
    validate_pilot_startup_resources(
        config,
        duration_seconds=90,
        free_disk_bytes=config.minimum_startup_free_disk_bytes,
        available_ram=6 * 1024**3,
    )
    with pytest.raises(RuntimeError, match="startup budget"):
        validate_pilot_startup_resources(
            config,
            duration_seconds=config.max_duration_seconds,
            free_disk_bytes=config.minimum_startup_free_disk_bytes - 1,
            available_ram=config.minimum_available_ram_bytes,
            process_tree_rss_bytes=config.max_process_tree_rss_bytes,
        )
    with pytest.raises(RuntimeError, match="requires at least"):
        validate_pilot_startup_resources(
            config,
            duration_seconds=config.max_duration_seconds,
            free_disk_bytes=config.minimum_startup_free_disk_bytes,
            available_ram=1 * 1024**3,
            process_tree_rss_bytes=config.max_process_tree_rss_bytes,
        )
    validate_pilot_startup_resources(
        config,
        duration_seconds=config.max_duration_seconds,
        free_disk_bytes=config.minimum_startup_free_disk_bytes,
        available_ram=config.minimum_available_ram_bytes,
        process_tree_rss_bytes=config.max_process_tree_rss_bytes,
    )
    with pytest.raises(RuntimeError, match="process-tree RSS"):
        validate_pilot_startup_resources(
            config,
            duration_seconds=config.max_duration_seconds,
            free_disk_bytes=config.minimum_startup_free_disk_bytes,
            available_ram=config.minimum_available_ram_bytes,
            process_tree_rss_bytes=config.max_process_tree_rss_bytes + 1,
        )


def test_runtime_resource_observer_enforces_tree_rss_and_available_ram(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config, _ = load_pilot_config()
    current = {
        "root_pid": 123,
        "parent_pid": 1,
        "processes": [{"pid": 123, "parent_pid": 1, "name": "python.exe", "rss_bytes": 0}],
        "tree_rss_bytes": config.max_process_tree_rss_bytes + 1,
        "tree_cpu_seconds": 1.0,
        "available_ram_bytes": config.minimum_available_ram_bytes,
    }
    monkeypatch.setattr(ov1_001_pilot, "process_tree_resource_snapshot", lambda: current)
    observer = PilotResourceObserver(tmp_path / "resource-observation.jsonl", config)
    assert (
        observer.sample(record_count=0, raw_bytes=0, queue_depth=0, force=True)
        == "PROCESS_TREE_RSS_LIMIT"
    )

    current["tree_rss_bytes"] = config.max_process_tree_rss_bytes
    current["available_ram_bytes"] = config.minimum_available_ram_bytes - 1
    observer = PilotResourceObserver(tmp_path / "resource-observation.jsonl", config)
    assert (
        observer.sample(record_count=0, raw_bytes=0, queue_depth=0, force=True)
        == "SYSTEM_AVAILABLE_RAM_FLOOR"
    )
    rows = [
        json.loads(line)
        for line in (tmp_path / "resource-observation.jsonl")
        .read_text(encoding="utf-8")
        .splitlines()
    ]
    assert len(rows) == 2
    assert rows[0]["total_process_tree_rss_bytes"] == config.max_process_tree_rss_bytes + 1
    assert rows[1]["system_available_ram_bytes"] == config.minimum_available_ram_bytes - 1


def test_selected_market_staleness_is_recorded_and_recovers_without_stopping(
    tmp_path: Path,
) -> None:
    options, futures, index, perpetual = _catalogs()
    selection = select_pilot_instruments(
        options,
        futures,
        index,
        perpetual,
        now_utc=datetime(2026, 9, 29, tzinfo=UTC),
        minimum_expiry_remaining_seconds=100_800,
    )
    channels = build_public_pilot_channels(selection.option_ids, selection.future_ids)
    instrument_id = selection.option_ids[0]
    writer = CaptureSessionWriter(
        tmp_path,
        session_id="pilot-staleness-test-0001",
        capture_config_hash="c" * 64,
        capture_software_commit="test-commit",
        source_methods=OPTION_METHODS,
        source_channels=channels,
        product_scope=DERIVATIVE_PRODUCT_SCOPE,
        manifest_schema_version=MANIFEST_SCHEMA_VERSION_V2,
        normalizer_version=NORMALIZER_VERSION_V2,
    )
    writer.set_instrument_ids(selection.instrument_ids)
    writer.append_lifecycle("CONNECTING", continuity_id="continuity-001", connection_id="ws-test")
    writer.append_lifecycle("CONNECTED", continuity_id="continuity-001", connection_id="ws-test")
    last_seen = {"book": {instrument_id: 879.0}}
    stale_alerted: dict[tuple[str, str], float] = {}
    stale_args = {
        "writer": writer,
        "last_seen_by_kind": last_seen,
        "stale_alerted": stale_alerted,
        "stale_after_seconds": 120.0,
        "continuity_id": "continuity-001",
        "connection_id": "ws-test",
    }

    public_capture._record_selected_market_staleness(now_monotonic=1000.0, **stale_args)
    stale_record_count = writer.raw_record_count
    public_capture._record_selected_market_staleness(now_monotonic=1001.0, **stale_args)
    assert writer.raw_record_count == stale_record_count
    last_seen["book"][instrument_id] = 1002.0
    public_capture._record_selected_market_staleness(now_monotonic=1002.25, **stale_args)

    writer.stop(continuity_id="continuity-001")
    writer.seal()
    session = verify_raw_session(writer.directory)
    freshness_events = [
        record
        for record in session.records
        if record.lifecycle_kind in {"PILOT_MARKET_DATA_STALE", "PILOT_MARKET_DATA_RECOVERED"}
    ]
    assert [record.lifecycle_kind for record in freshness_events] == [
        "PILOT_MARKET_DATA_STALE",
        "PILOT_MARKET_DATA_RECOVERED",
    ]


def test_public_pilot_owner_stop_seals_a_causal_prefix(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    options, futures, index, perpetual = _catalogs()
    selection = select_pilot_instruments(
        options,
        futures,
        index,
        perpetual,
        now_utc=datetime(2026, 9, 29, tzinfo=UTC),
        minimum_expiry_remaining_seconds=100_800,
    )
    channels = build_public_pilot_channels(selection.option_ids, selection.future_ids)
    writer = CaptureSessionWriter(
        tmp_path,
        session_id="pilot-stop-test-0001",
        capture_config_hash="b" * 64,
        capture_software_commit="test-commit",
        source_methods=OPTION_METHODS,
        source_channels=channels,
        product_scope=DERIVATIVE_PRODUCT_SCOPE,
        manifest_schema_version=MANIFEST_SCHEMA_VERSION_V2,
        normalizer_version=NORMALIZER_VERSION_V2,
    )
    writer.set_instrument_ids(selection.instrument_ids)
    stop_event = threading.Event()

    class FakeWebSocket:
        async def send(self, _message: str) -> None:
            return None

        async def recv(self) -> str:
            stop_event.set()
            return json.dumps({"jsonrpc": "2.0", "id": 1, "result": list(channels)})

    class FakeConnection:
        async def __aenter__(self) -> FakeWebSocket:
            return FakeWebSocket()

        async def __aexit__(self, *_args: object) -> None:
            return None

    monkeypatch.setattr(
        public_capture.websockets,
        "connect",
        lambda *_args, **_kwargs: FakeConnection(),
    )
    confirmed, _got_data, reason = asyncio.run(
        public_capture._receive_public_stream(
            writer,
            channels=channels,
            option_ids=selection.option_ids,
            future_ids=selection.future_ids,
            include_perpetual=True,
            deadline=time.monotonic() + 10,
            pilot_mode=True,
            selected_instrument_ids=selection.instrument_ids,
            stop_event=stop_event,
        )
    )
    assert confirmed is True
    assert reason == "OWNER_STOP_REQUESTED"
    writer.stop()
    writer.seal()
    session = verify_raw_session(writer.directory)
    assert any(record.lifecycle_kind == "OWNER_STOP_REQUESTED" for record in session.records)
    assert session.records[-2].lifecycle_kind == "CAPTURE_STOPPED"
    assert session.records[-1].lifecycle_kind == "SESSION_SEAL_REQUESTED"


def test_public_pilot_recovers_after_repeated_transient_disconnects(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    options, futures, index, perpetual = _catalogs()
    selection = select_pilot_instruments(
        options,
        futures,
        index,
        perpetual,
        now_utc=datetime(2026, 9, 29, tzinfo=UTC),
        minimum_expiry_remaining_seconds=100_800,
    )
    channels = build_public_pilot_channels(selection.option_ids, selection.future_ids)
    writer = CaptureSessionWriter(
        tmp_path,
        session_id="pilot-reconnect-test-0001",
        capture_config_hash="c" * 64,
        capture_software_commit="test-commit",
        source_methods=OPTION_METHODS,
        source_channels=channels,
        product_scope=DERIVATIVE_PRODUCT_SCOPE,
        manifest_schema_version=MANIFEST_SCHEMA_VERSION_V2,
        normalizer_version=NORMALIZER_VERSION_V2,
    )
    writer.set_instrument_ids(selection.instrument_ids)
    stop_event = threading.Event()
    connection_attempts = 0

    class FakeWebSocket:
        def __init__(self, attempt: int) -> None:
            self.attempt = attempt
            self.receive_count = 0

        async def send(self, _message: str) -> None:
            return None

        async def recv(self) -> str:
            self.receive_count += 1
            if self.receive_count == 1:
                if self.attempt == 3:
                    stop_event.set()
                return json.dumps({"jsonrpc": "2.0", "id": 1, "result": list(channels)})
            raise OSError("synthetic transient disconnect")

    class FakeConnection:
        def __init__(self, attempt: int) -> None:
            self.websocket = FakeWebSocket(attempt)

        async def __aenter__(self) -> FakeWebSocket:
            return self.websocket

        async def __aexit__(self, *_args: object) -> None:
            return None

    def fake_connect(*_args: Any, **_kwargs: Any) -> FakeConnection:
        nonlocal connection_attempts
        connection_attempts += 1
        return FakeConnection(connection_attempts)

    monkeypatch.setattr(public_capture.websockets, "connect", fake_connect)
    monkeypatch.setattr(public_capture, "WS_RECONNECT_INITIAL_BACKOFF_SECONDS", 0.0)
    confirmed, _got_data, reason = asyncio.run(
        public_capture._receive_public_stream(
            writer,
            channels=channels,
            option_ids=selection.option_ids,
            future_ids=selection.future_ids,
            include_perpetual=True,
            deadline=time.monotonic() + 10,
            pilot_mode=True,
            selected_instrument_ids=selection.instrument_ids,
            stop_event=stop_event,
        )
    )

    assert connection_attempts == 3
    assert confirmed is True
    assert reason == "OWNER_STOP_REQUESTED"
    writer.stop()
    writer.seal()
    session = verify_raw_session(writer.directory)
    assert session.capture_manifest.disconnect_count == 2
    assert session.capture_manifest.reconnect_count == 2
    assert session.capture_manifest.gap_count == 2


def test_public_pilot_bounds_consecutive_transport_failures(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    options, futures, index, perpetual = _catalogs()
    selection = select_pilot_instruments(
        options,
        futures,
        index,
        perpetual,
        now_utc=datetime(2026, 9, 29, tzinfo=UTC),
        minimum_expiry_remaining_seconds=100_800,
    )
    channels = build_public_pilot_channels(selection.option_ids, selection.future_ids)
    writer = CaptureSessionWriter(
        tmp_path,
        session_id="pilot-reconnect-cap-0001",
        capture_config_hash="d" * 64,
        capture_software_commit="test-commit",
        source_methods=OPTION_METHODS,
        source_channels=channels,
        product_scope=DERIVATIVE_PRODUCT_SCOPE,
        manifest_schema_version=MANIFEST_SCHEMA_VERSION_V2,
        normalizer_version=NORMALIZER_VERSION_V2,
    )
    writer.set_instrument_ids(selection.instrument_ids)
    connection_attempts = 0

    class FakeWebSocket:
        async def send(self, _message: str) -> None:
            return None

        async def recv(self) -> str:
            raise OSError("synthetic persistent network failure")

    class FakeConnection:
        async def __aenter__(self) -> FakeWebSocket:
            return FakeWebSocket()

        async def __aexit__(self, *_args: object) -> None:
            return None

    def fake_connect(*_args: Any, **_kwargs: Any) -> FakeConnection:
        nonlocal connection_attempts
        connection_attempts += 1
        return FakeConnection()

    monkeypatch.setattr(public_capture.websockets, "connect", fake_connect)
    monkeypatch.setattr(public_capture, "WS_RECONNECT_INITIAL_BACKOFF_SECONDS", 0.0)
    confirmed, received_data, reason = asyncio.run(
        public_capture._receive_public_stream(
            writer,
            channels=channels,
            option_ids=selection.option_ids,
            future_ids=selection.future_ids,
            include_perpetual=True,
            deadline=time.monotonic() + 10,
            pilot_mode=True,
            selected_instrument_ids=selection.instrument_ids,
        )
    )

    assert connection_attempts == public_capture.MAX_CONSECUTIVE_WS_FAILURES
    assert confirmed is False
    assert received_data is False
    assert reason == "OSError: synthetic persistent network failure"
    writer.stop()
    writer.seal()
    session = verify_raw_session(writer.directory)
    assert session.capture_manifest.disconnect_count == public_capture.MAX_CONSECUTIVE_WS_FAILURES
    assert (
        session.capture_manifest.reconnect_count == public_capture.MAX_CONSECUTIVE_WS_FAILURES - 1
    )


def test_derivative_v2_future_book_and_instrument_state_normalize(tmp_path: Path) -> None:
    option_id = "BTC_USDC-30JUN30-60000-C"
    perp_id = "BTC_USDC-PERPETUAL"
    channels = tuple(
        sorted(
            (
                "deribit_price_index.btc_usdc",
                "instrument.state.future.USDC",
                f"book.{option_id}.none.10.100ms",
                f"book.{perp_id}.none.10.100ms",
                f"ticker.{option_id}.100ms",
                f"ticker.{perp_id}.100ms",
            )
        )
    )
    writer = CaptureSessionWriter(
        tmp_path,
        session_id="pilot-v2-test-0001",
        capture_config_hash="a" * 64,
        capture_software_commit="test-commit",
        source_methods=OPTION_METHODS,
        source_channels=channels,
        product_scope=DERIVATIVE_PRODUCT_SCOPE,
        manifest_schema_version=MANIFEST_SCHEMA_VERSION_V2,
        normalizer_version=NORMALIZER_VERSION_V2,
    )
    writer.set_instrument_ids((option_id, perp_id))
    writer.append_lifecycle("CONNECTING", continuity_id="continuity-001", connection_id="ws-test")
    writer.append_lifecycle("CONNECTED", continuity_id="continuity-001", connection_id="ws-test")
    writer.append_lifecycle(
        "SUBSCRIPTION_REQUESTED",
        details={"channels": list(channels)},
        continuity_id="continuity-001",
        connection_id="ws-test",
    )
    writer.append_lifecycle(
        "SUBSCRIPTION_CONFIRMED",
        details={"channels": list(channels)},
        continuity_id="continuity-001",
        connection_id="ws-test",
    )
    for instrument in (option_id, perp_id):
        for channel, body in (
            (
                f"book.{instrument}.none.10.100ms",
                {
                    "instrument_name": instrument,
                    "bids": [[1.2, 0.5]],
                    "asks": [[1.4, 0.4]],
                    "change_id": 4,
                },
            ),
            (
                f"ticker.{instrument}.100ms",
                {"instrument_name": instrument, "best_bid_price": 1.2, "best_ask_price": 1.4},
            ),
        ):
            writer.append_market_message(
                raw_payload_text=canonical_json(
                    {
                        "jsonrpc": "2.0",
                        "method": "subscription",
                        "params": {"channel": channel, "data": body},
                    }
                ),
                channel_or_method=channel,
                transport="websocket",
                received_time=datetime.now(UTC),
                continuity_id="continuity-001",
                connection_id="ws-test",
                instrument_id=instrument,
            )
    state_channel = "instrument.state.future.USDC"
    writer.append_market_message(
        raw_payload_text=canonical_json(
            {
                "jsonrpc": "2.0",
                "method": "subscription",
                "params": {
                    "channel": state_channel,
                    "data": {
                        "instrument_name": perp_id,
                        "state": "open",
                        "timestamp": 1_800_000_000_000,
                    },
                },
            }
        ),
        channel_or_method=state_channel,
        transport="websocket",
        received_time=datetime.now(UTC),
        continuity_id="continuity-001",
        connection_id="ws-test",
        instrument_id=perp_id,
    )
    writer.stop(continuity_id="continuity-001")
    writer.seal()

    normalized = normalize_session(writer.directory)
    assert any(isinstance(item.payload, NormalizedFutureBook) for item in normalized)
    assert any(isinstance(item.payload, NormalizedInstrumentState) for item in normalized)
    verified = verify_raw_session(writer.directory)
    assert verified.capture_manifest.normalizer_version == NORMALIZER_VERSION_V2
    assert all(item.normalizer_version == NORMALIZER_VERSION_V2 for item in normalized)
