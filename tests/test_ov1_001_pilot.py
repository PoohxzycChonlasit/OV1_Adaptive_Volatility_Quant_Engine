from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import os
import shutil
import threading
import time
from argparse import Namespace
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import websockets
from jsonschema import Draft202012Validator  # type: ignore[import-untyped]
from websockets.exceptions import ConnectionClosedError
from websockets.frames import Close

from ov1.market import normalize as normalize_module
from ov1.market import process_lifetime
from ov1.market import storage as storage_module
from ov1.market.data import (
    DERIVATIVE_PRODUCT_SCOPE,
    MANIFEST_SCHEMA_VERSION_V2,
    NORMALIZER_VERSION_V2,
    CaptureIntegrityError,
    CausalOrderViolation,
    NormalizedFutureBook,
    NormalizedInstrumentState,
    RawCaptureRecord,
    canonical_json,
)
from ov1.market.data_cli import run_data_command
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
from ov1.market.storage import CaptureSessionWriter, verify_raw_session, verify_raw_session_stream

OPTION_METHODS = (
    "public/get_index_price",
    "public/get_instrument",
    "public/get_instruments",
    "public/subscribe",
    "public/test",
)


def _timestamp(day: int) -> int:
    return int(datetime(2026, 10, day, tzinfo=UTC).timestamp() * 1000)


def _websocket_envelope_writer(
    tmp_path: Path, session_id: str
) -> tuple[CaptureSessionWriter, tuple[str, ...], str]:
    option_id = "BTC_USDC-30JUN30-60000-C"
    channels = public_capture.build_public_channels((option_id,), include_perpetual=False)
    writer = CaptureSessionWriter(
        tmp_path,
        session_id=session_id,
        capture_config_hash="e" * 64,
        capture_software_commit="test-commit",
        source_methods=OPTION_METHODS,
        source_channels=channels,
        product_scope=DERIVATIVE_PRODUCT_SCOPE,
        manifest_schema_version=MANIFEST_SCHEMA_VERSION_V2,
        normalizer_version=NORMALIZER_VERSION_V2,
    )
    writer.set_instrument_ids((option_id,))
    return writer, channels, option_id


def _run_websocket_envelope_frames(
    writer: CaptureSessionWriter,
    channels: tuple[str, ...],
    option_id: str,
    frames: Sequence[str | bytes | BaseException],
    *,
    monkeypatch: pytest.MonkeyPatch,
    stop_after_last_frame: bool = False,
    persist_frame_envelopes: bool = True,
    parser_error: BaseException | None = None,
) -> tuple[tuple[bool, bool, str | None], list[str | bytes], list[int]]:
    stop_event = threading.Event()
    received_frames: list[str | bytes] = []
    record_counts_at_receive: list[int] = []
    parsed_frames: list[str | bytes] = []
    original_loads = json.loads
    frames_iter = iter(frames)

    class FakeWebSocket:
        async def send(self, _message: str) -> None:
            return None

        async def recv(self) -> str | bytes:
            frame = next(frames_iter)
            if isinstance(frame, BaseException):
                raise frame
            received_frames.append(frame)
            record_counts_at_receive.append(writer._written_record_count)
            if stop_after_last_frame and len(received_frames) == len(frames):
                stop_event.set()
            return frame

    class FakeConnection:
        async def __aenter__(self) -> FakeWebSocket:
            return FakeWebSocket()

        async def __aexit__(self, *_args: object) -> None:
            return None

    def fake_connect(*_args: Any, **_kwargs: Any) -> FakeConnection:
        assert _kwargs["max_size"] == (
            public_capture.MAX_WS_MESSAGE_BYTES + int(persist_frame_envelopes)
        )
        return FakeConnection()

    def check_envelope_precedes_parse(raw_text: str, *args: Any, **kwargs: Any) -> Any:
        if raw_text not in frames or raw_text in parsed_frames:
            return original_loads(raw_text, *args, **kwargs)
        frame_index = len(parsed_frames)
        assert frame_index < len(received_frames)
        assert raw_text == received_frames[frame_index]
        if persist_frame_envelopes:
            assert writer._written_record_count > record_counts_at_receive[frame_index]
        parsed_frames.append(raw_text)
        if parser_error is not None:
            raise parser_error
        return original_loads(raw_text, *args, **kwargs)

    monkeypatch.setattr(websockets, "connect", fake_connect)
    monkeypatch.setattr(json, "loads", check_envelope_precedes_parse)
    try:
        result = asyncio.run(
            public_capture._receive_public_stream(
                writer,
                channels=channels,
                option_ids=(option_id,),
                include_perpetual=False,
                deadline=time.monotonic() + 30,
                stop_event=stop_event,
                persist_frame_envelopes=persist_frame_envelopes,
            )
        )
    finally:
        monkeypatch.setattr(json, "loads", original_loads)
    return result, parsed_frames, record_counts_at_receive


def _valid_envelope_frames(channels: tuple[str, ...]) -> list[str]:
    return [
        json.dumps({"jsonrpc": "2.0", "id": 1, "result": list(channels)}),
        json.dumps(
            {
                "jsonrpc": "2.0",
                "method": "subscription",
                "params": {
                    "channel": "deribit_price_index.btc_usdc",
                    "data": {"index_name": "btc_usdc", "index_price": 100_000},
                },
            }
        ),
    ]


def _sealed_envelope_session(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    session_id: str,
) -> tuple[CaptureSessionWriter, storage_module.VerifiedSession]:
    writer, channels, option_id = _websocket_envelope_writer(tmp_path, session_id)
    frames = _valid_envelope_frames(channels)
    result, parsed_frames, _record_counts = _run_websocket_envelope_frames(
        writer,
        channels,
        option_id,
        frames,
        monkeypatch=monkeypatch,
        stop_after_last_frame=True,
    )
    assert result[0:2] == (True, True)
    assert parsed_frames == frames
    writer.stop()
    writer.seal()
    return writer, verify_raw_session(writer.directory)


def _session_with_mutated_envelope(
    session: storage_module.VerifiedSession,
    mutate: Any,
) -> storage_module.VerifiedSession:
    records = list(session.records)
    envelope_index = next(
        index
        for index, record in enumerate(records)
        if record.lifecycle_kind == "WEBSOCKET_FRAME_ENVELOPE"
    )
    envelope = records[envelope_index]
    payload = json.loads(envelope.raw_payload_text)
    mutate(payload["details"])
    raw_payload_text = canonical_json(payload)
    records[envelope_index] = envelope.model_copy(
        update={
            "raw_payload_text": raw_payload_text,
            "raw_payload_sha256": hashlib.sha256(raw_payload_text.encode("utf-8")).hexdigest(),
        }
    )
    return storage_module.VerifiedSession(
        directory=session.directory,
        capture_manifest=session.capture_manifest,
        records=tuple(records),
        artifact_hash_by_sequence=session.artifact_hash_by_sequence,
    )


def _mutate_envelope_response_id(details: dict[str, Any]) -> None:
    frame_bytes = base64.b64decode(details["frame_prefix_base64"])
    message = json.loads(frame_bytes)
    message["id"] = 2
    changed_frame = json.dumps(message).encode("utf-8")
    details.update(
        frame_bytes_received=len(changed_frame),
        frame_bytes_retained=len(changed_frame),
        frame_sha256=hashlib.sha256(changed_frame).hexdigest(),
        frame_prefix_base64=base64.b64encode(changed_frame).decode("ascii"),
        frame_truncated=False,
    )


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
    stale_args: dict[str, Any] = {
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
    started = time.monotonic()
    started_at_utc = datetime.now(UTC)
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
        data_admission_start_monotonic=started,
        data_admission_duration_seconds=60,
        data_admission_start_utc=started_at_utc,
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
        "ov1.market.deribit.public_capture.websockets.connect",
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
    assert confirmed is True, reason
    assert reason == "OWNER_STOP_REQUESTED"
    writer.stop()
    writer.seal()
    session = verify_raw_session(writer.directory)
    assert any(record.lifecycle_kind == "OWNER_STOP_REQUESTED" for record in session.records)
    assert session.records[-2].lifecycle_kind == "CAPTURE_STOPPED"
    assert session.records[-1].lifecycle_kind == "SESSION_SEAL_REQUESTED"


def test_mainline_public_stream_persists_frame_envelopes_before_parse_and_replays(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    writer, channels, option_id = _websocket_envelope_writer(
        tmp_path, "public-frame-envelope-normal-0001"
    )
    frames = [
        json.dumps({"jsonrpc": "2.0", "id": 1, "result": list(channels)}),
        json.dumps(
            {
                "jsonrpc": "2.0",
                "method": "subscription",
                "params": {
                    "channel": "deribit_price_index.btc_usdc",
                    "data": {"index_name": "btc_usdc", "index_price": 100_000},
                },
            }
        ),
    ]

    result, parsed_frames, _record_counts = _run_websocket_envelope_frames(
        writer,
        channels,
        option_id,
        frames,
        monkeypatch=monkeypatch,
        stop_after_last_frame=True,
    )

    assert result == (True, True, "OWNER_STOP_REQUESTED")
    assert parsed_frames == frames
    writer.stop()
    writer.seal()
    session = verify_raw_session(writer.directory)
    envelopes = [
        record for record in session.records if record.lifecycle_kind == "WEBSOCKET_FRAME_ENVELOPE"
    ]
    assert len(envelopes) == len(frames)
    market_records = [record for record in session.records if record.record_type == "market_data"]
    for frame, envelope in zip(frames, envelopes, strict=True):
        details = json.loads(envelope.raw_payload_text)["details"]
        frame_bytes = frame.encode("utf-8")
        assert details["capture_stage"] == "PRE_PARSE"
        assert base64.b64decode(details["frame_prefix_base64"]) == frame_bytes
        assert details["frame_bytes_received"] == len(frame_bytes)
        assert details["frame_sha256"] == hashlib.sha256(frame_bytes).hexdigest()
        assert details["frame_truncated"] is False
        assert datetime.fromisoformat(details["received_at_utc"]).tzinfo is not None
        assert isinstance(details["received_monotonic_seconds"], float)
        assert isinstance(details["subscription_send_started_monotonic_seconds"], float)
        assert isinstance(details["subscription_send_completed_monotonic_seconds"], float)
        assert (
            details["subscription_send_started_monotonic_seconds"]
            <= details["subscription_send_completed_monotonic_seconds"]
            <= details["received_monotonic_seconds"]
        )
        matching_market_record = next(
            record for record in market_records if record.raw_payload_text == frame
        )
        assert envelope.record_sequence < matching_market_record.record_sequence
        assert matching_market_record.available_to_strategy_time is not None

    normalized = normalize_session(writer.directory)
    assert any(record.payload.record_type == "index_price" for record in normalized)
    assert not any(
        record.payload.record_type == "capture_event"
        and record.payload.lifecycle_kind == "WEBSOCKET_FRAME_ENVELOPE"
        for record in normalized
    )


def test_mainline_capture_integrates_envelopes_and_blocks_late_parser_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    option_id = "BTC_USDC-30JUN30-60000-C"
    session_ids = iter(
        (
            "mainline-capture-envelope-pass-0001",
            "mainline-capture-envelope-fail-0001",
            "mainline-capture-envelope-heartbeat-missing-0001",
        )
    )
    next_http_request_id = 1
    include_heartbeat_response = True

    def fake_http_call(
        writer: CaptureSessionWriter,
        *,
        method: str,
        params: dict[str, Any],
        timeout: float,
        continuity_id: str,
    ) -> tuple[str, dict[str, Any]]:
        nonlocal next_http_request_id
        assert timeout > 0
        request_text = canonical_json(
            {
                "jsonrpc": "2.0",
                "id": next_http_request_id,
                "method": method,
                "params": params,
            }
        )
        request_id = next_http_request_id
        writer.append_outbound_request(
            method=method,
            raw_request_text=request_text,
            transport="https",
            continuity_id=continuity_id,
            connection_id="https-public",
        )
        next_http_request_id += 1
        if method == "public/get_index_price":
            result: Any = {"index_name": "btc_usdc", "index_price": 100_000}
        elif method == "public/get_instruments":
            result = []
        else:
            result = None
        response = {"jsonrpc": "2.0", "id": request_id, "result": result}
        response_text = canonical_json(response)
        writer.append_market_message(
            raw_payload_text=response_text,
            channel_or_method=method,
            transport="https",
            received_time=datetime.now(UTC),
            continuity_id=continuity_id,
            connection_id="https-public",
        )
        return response_text, response

    class FakeWebSocket:
        def __init__(self, include_late_malformed_frame: bool) -> None:
            self.include_late_malformed_frame = include_late_malformed_frame
            self.frames: list[str] = []

        async def send(self, request_text: str) -> None:
            request = json.loads(request_text)
            if request["method"] == "public/test":
                if include_heartbeat_response:
                    self.frames.append(
                        json.dumps({"jsonrpc": "2.0", "id": request["id"], "result": "ok"})
                    )
                return
            assert request["method"] == "public/subscribe"
            channels = request["params"]["channels"]
            self.frames = [json.dumps({"jsonrpc": "2.0", "id": request["id"], "result": channels})]
            for channel in channels:
                if channel == "deribit_price_index.btc_usdc":
                    data = {"index_name": "btc_usdc", "index_price": 100_000}
                elif channel.startswith("book."):
                    data = {
                        "instrument_name": option_id,
                        "change_id": 1,
                        "bids": [[100, 1]],
                        "asks": [[101, 1]],
                    }
                elif channel.startswith("ticker."):
                    data = {"instrument_name": option_id}
                else:
                    continue
                self.frames.append(
                    json.dumps(
                        {
                            "jsonrpc": "2.0",
                            "method": "subscription",
                            "params": {"channel": channel, "data": data},
                        }
                    )
                )
            if self.include_late_malformed_frame:
                self.frames.append('{"jsonrpc":"2.0","method":"subscription"')
            self.frames.append(
                json.dumps(
                    {
                        "jsonrpc": "2.0",
                        "method": "heartbeat",
                        "params": {"type": "test_request"},
                    }
                )
            )

        async def recv(self) -> str:
            if self.frames:
                return self.frames.pop(0)
            raise TimeoutError

    class FakeConnection:
        def __init__(self, include_late_malformed_frame: bool) -> None:
            self.websocket = FakeWebSocket(include_late_malformed_frame)

        async def __aenter__(self) -> FakeWebSocket:
            return self.websocket

        async def __aexit__(self, *_args: object) -> None:
            return None

    include_late_malformed_frame = False

    def fake_connect(*_args: Any, **kwargs: Any) -> FakeConnection:
        assert kwargs["max_size"] == public_capture.MAX_WS_MESSAGE_BYTES + 1
        return FakeConnection(include_late_malformed_frame)

    monkeypatch.setattr(public_capture, "_session_id", lambda: next(session_ids))
    monkeypatch.setattr(public_capture, "_http_call", fake_http_call)
    monkeypatch.setattr(
        public_capture, "_select_option_ids", lambda *_args, **_kwargs: (option_id,)
    )
    monkeypatch.setattr(websockets, "connect", fake_connect)

    complete = asyncio.run(
        public_capture.capture_public_session(output_root=tmp_path, duration_seconds=1)
    )
    assert complete.status == "PASS"
    complete_session = verify_raw_session(complete.session_directory)
    complete_envelopes = [
        record
        for record in complete_session.records
        if record.lifecycle_kind == "WEBSOCKET_FRAME_ENVELOPE"
    ]
    assert len(complete_envelopes) == 6
    heartbeat_request = next(
        record
        for record in complete_session.records
        if record.lifecycle_kind == "PUBLIC_REQUEST_SENT"
        and record.channel_or_method == "public/test"
    )
    heartbeat_response = next(
        record
        for record in complete_session.records
        if record.record_type == "market_data" and record.channel_or_method == "public/test"
    )
    response_frame = next(
        record
        for record in complete_envelopes
        if json.loads(
            base64.b64decode(json.loads(record.raw_payload_text)["details"]["frame_prefix_base64"])
        ).get("id")
        == 2
    )
    response_details = json.loads(response_frame.raw_payload_text)["details"]
    assert response_frame.record_sequence < heartbeat_response.record_sequence
    assert heartbeat_request.record_sequence < response_frame.record_sequence
    assert len(response_details["response_request_contexts"]) == 1
    response_request_context = response_details["response_request_contexts"][0]
    assert response_request_context["request_id"] == 2
    assert response_request_context["request_record_sequence"] == heartbeat_request.record_sequence
    assert response_request_context["request_method"] == "public/test"
    assert (
        response_request_context["send_started_monotonic_seconds"]
        <= response_request_context["send_completed_monotonic_seconds"]
        <= response_details["received_monotonic_seconds"]
    )

    include_late_malformed_frame = True
    incomplete = asyncio.run(
        public_capture.capture_public_session(output_root=tmp_path, duration_seconds=1)
    )
    assert incomplete.status == "PUBLIC_INTEGRATION_BLOCKED_EXTERNAL"
    assert "malformed JSON" in (incomplete.error or "")
    incomplete_session = verify_raw_session(incomplete.session_directory)
    malformed_envelope = next(
        record
        for record in reversed(incomplete_session.records)
        if record.lifecycle_kind == "WEBSOCKET_FRAME_ENVELOPE"
    )
    malformed_details = json.loads(malformed_envelope.raw_payload_text)["details"]
    malformed_bytes = base64.b64decode(malformed_details["frame_prefix_base64"])
    assert malformed_bytes == b'{"jsonrpc":"2.0","method":"subscription"'
    assert malformed_details["frame_sha256"] == hashlib.sha256(malformed_bytes).hexdigest()

    include_late_malformed_frame = False
    include_heartbeat_response = False
    missing_heartbeat_response = asyncio.run(
        public_capture.capture_public_session(output_root=tmp_path, duration_seconds=1)
    )
    assert missing_heartbeat_response.status == "PUBLIC_INTEGRATION_BLOCKED_EXTERNAL"
    missing_response_session = verify_raw_session(missing_heartbeat_response.session_directory)
    blocked_record = next(
        record
        for record in missing_response_session.records
        if record.lifecycle_kind == "PUBLIC_INTEGRATION_BLOCKED_EXTERNAL"
    )
    assert "heartbeat test response was not observed" in blocked_record.raw_payload_text
    assert any(
        record.lifecycle_kind == "PUBLIC_REQUEST_SENT" and record.channel_or_method == "public/test"
        for record in missing_response_session.records
    )
    assert not any(
        record.record_type == "market_data" and record.channel_or_method == "public/test"
        for record in missing_response_session.records
    )


@pytest.mark.parametrize(
    ("mutation", "expected_error"),
    [
        (
            lambda details: details.pop("received_monotonic_seconds"),
            "missing received_monotonic_seconds",
        ),
        (
            lambda details: details.update(
                subscription_send_started_monotonic_seconds=(
                    details["subscription_send_completed_monotonic_seconds"] + 1
                )
            ),
            "timing bracket is contradictory",
        ),
        (
            lambda details: details.update(frame_sha256="0" * 64),
            "SHA-256 does not match",
        ),
        (
            lambda details: details.update(subscription_request_record_sequence=0),
            "invalid subscription_request_record_sequence",
        ),
        (
            _mutate_envelope_response_id,
            "response id does not match its request",
        ),
    ],
    ids=(
        "metadata-loss",
        "timing-bracket-loss",
        "hash-mismatch",
        "source-provenance-loss",
        "response-request-id-mismatch",
    ),
)
def test_mainline_replay_rejects_incomplete_or_contradictory_envelopes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    mutation: Any,
    expected_error: str,
) -> None:
    _writer, session = _sealed_envelope_session(
        tmp_path,
        monkeypatch,
        f"public-frame-invalid-{hashlib.sha256(expected_error.encode()).hexdigest()[:8]}-0001",
    )
    tampered = _session_with_mutated_envelope(session, mutation)

    with pytest.raises(normalize_module.NormalizationError, match=expected_error):
        normalize_module.normalize_verified_session(tampered)


def test_mainline_replay_requires_frame_evidence_for_scientific_use(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _writer, session = _sealed_envelope_session(
        tmp_path, monkeypatch, "public-frame-required-evidence-0001"
    )
    records_without_envelopes = tuple(
        record for record in session.records if record.lifecycle_kind != "WEBSOCKET_FRAME_ENVELOPE"
    )
    incomplete = storage_module.VerifiedSession(
        directory=session.directory,
        capture_manifest=session.capture_manifest,
        records=records_without_envelopes,
        artifact_hash_by_sequence=session.artifact_hash_by_sequence,
    )

    with pytest.raises(
        normalize_module.NormalizationError, match="missing WebSocket frame envelopes"
    ):
        normalize_module.normalize_verified_session(
            incomplete,
            validate_raw_order=False,
            require_websocket_frame_envelopes=True,
        )


def test_mainline_timeout_without_subscription_data_is_not_complete(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    writer, channels, option_id = _websocket_envelope_writer(
        tmp_path, "public-frame-envelope-timeout-0001"
    )
    result, parsed_frames, _record_counts = _run_websocket_envelope_frames(
        writer,
        channels,
        option_id,
        [json.dumps({"jsonrpc": "2.0", "id": 1, "result": list(channels)}), TimeoutError()],
        monkeypatch=monkeypatch,
    )

    assert result == (True, False, None)
    assert parsed_frames == [json.dumps({"jsonrpc": "2.0", "id": 1, "result": list(channels)})]
    assert public_capture._public_stream_result_is_complete(*result) is False
    writer.stop()
    writer.seal()
    with pytest.raises(normalize_module.NormalizationError):
        normalize_session(writer.directory, require_websocket_frame_envelopes=True)


def test_mainline_stream_does_not_parse_when_envelope_fsync_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    writer, channels, option_id = _websocket_envelope_writer(
        tmp_path, "public-frame-envelope-fsync-failure-0001"
    )
    frame = json.dumps({"jsonrpc": "2.0", "id": 1, "result": list(channels)})
    original_fsync = os.fsync
    fail_envelope_fsync = False
    failed = False

    original_append = writer._append

    def arm_envelope_fsync(record: RawCaptureRecord) -> RawCaptureRecord:
        nonlocal fail_envelope_fsync
        if record.lifecycle_kind == "WEBSOCKET_FRAME_ENVELOPE":
            fail_envelope_fsync = True
        return original_append(record)

    def fail_first_fsync(descriptor: int) -> None:
        nonlocal failed, fail_envelope_fsync
        if fail_envelope_fsync:
            failed = True
            fail_envelope_fsync = False
            raise OSError("injected envelope fsync failure")
        original_fsync(descriptor)

    monkeypatch.setattr(writer, "_append", arm_envelope_fsync)
    monkeypatch.setattr(os, "fsync", fail_first_fsync)
    with pytest.raises(CausalOrderViolation):
        _run_websocket_envelope_frames(
            writer,
            channels,
            option_id,
            [frame],
            monkeypatch=monkeypatch,
        )
    assert failed is True


@pytest.mark.parametrize("failure_stage", ["write", "flush"])
def test_mainline_stream_does_not_parse_when_envelope_write_or_flush_fails(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    failure_stage: str,
) -> None:
    writer, channels, option_id = _websocket_envelope_writer(
        tmp_path, f"public-frame-envelope-{failure_stage}-failure-0001"
    )
    frame = json.dumps({"jsonrpc": "2.0", "id": 1, "result": list(channels)})
    parsed_frame_count = 0
    original_loads = json.loads

    def track_parse(raw_text: Any, *args: Any, **kwargs: Any) -> Any:
        nonlocal parsed_frame_count
        if raw_text == frame:
            parsed_frame_count += 1
        return original_loads(raw_text, *args, **kwargs)

    class FaultingStream:
        def __init__(self, wrapped: Any) -> None:
            self.wrapped = wrapped
            self.fail_on_flush = False
            self.failed = False

        def write(self, data: bytes) -> int:
            if b"WEBSOCKET_FRAME_ENVELOPE" in data:
                if failure_stage == "write":
                    self.failed = True
                    raise OSError("injected frame-envelope write failure")
                self.fail_on_flush = True
            return self.wrapped.write(data)

        def flush(self) -> None:
            if self.fail_on_flush:
                self.fail_on_flush = False
                self.failed = True
                raise OSError("injected frame-envelope flush failure")
            self.wrapped.flush()

        def fileno(self) -> int:
            return self.wrapped.fileno()

        def close(self) -> None:
            self.wrapped.close()

    assert writer._current_stream is not None
    faulting_stream = FaultingStream(writer._current_stream)
    writer._current_stream = faulting_stream
    monkeypatch.setattr(json, "loads", track_parse)
    try:
        with pytest.raises(CausalOrderViolation):
            _run_websocket_envelope_frames(
                writer,
                channels,
                option_id,
                [frame],
                monkeypatch=monkeypatch,
            )
    finally:
        faulting_stream.close()

    assert faulting_stream.failed is True
    assert parsed_frame_count == 0


def test_parser_exception_behavior_is_unchanged_without_envelopes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    writer, channels, option_id = _websocket_envelope_writer(
        tmp_path, "public-frame-envelope-disabled-parser-error-0001"
    )
    frame = json.dumps({"jsonrpc": "2.0", "id": 1, "result": list(channels)})

    with pytest.raises(RecursionError, match="injected parser failure"):
        _run_websocket_envelope_frames(
            writer,
            channels,
            option_id,
            [frame],
            monkeypatch=monkeypatch,
            persist_frame_envelopes=False,
            parser_error=RecursionError("injected parser failure"),
        )
    writer.stop()
    writer.seal()


def test_mainline_public_stream_retains_truncated_json_and_blocks_complete_status(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    writer, channels, option_id = _websocket_envelope_writer(
        tmp_path, "public-frame-envelope-truncated-0001"
    )
    frames = [
        json.dumps({"jsonrpc": "2.0", "id": 1, "result": list(channels)}),
        json.dumps(
            {
                "jsonrpc": "2.0",
                "method": "subscription",
                "params": {
                    "channel": "deribit_price_index.btc_usdc",
                    "data": {"index_name": "btc_usdc", "index_price": 100_000},
                },
            }
        ),
        '{"jsonrpc":"2.0","method":"subscription"',
    ]

    result, parsed_frames, _record_counts = _run_websocket_envelope_frames(
        writer, channels, option_id, frames, monkeypatch=monkeypatch
    )

    assert result[0:2] == (True, True)
    assert result[2] == "PublicIntegrationBlocked: Deribit WebSocket frame is not valid JSON"
    assert parsed_frames == frames
    assert public_capture._public_stream_error_is_protocol_failure(result[2]) is True
    assert public_capture._public_stream_error_is_protocol_failure("OSError: transient") is False
    assert public_capture._public_stream_result_is_complete(*result) is False
    assert (
        public_capture._public_stream_result_is_complete(True, True, "OSError: transient") is False
    )
    writer.stop()
    writer.seal()
    session = verify_raw_session(writer.directory)
    envelopes = [
        record for record in session.records if record.lifecycle_kind == "WEBSOCKET_FRAME_ENVELOPE"
    ]
    assert len(envelopes) == len(frames)
    malformed_details = json.loads(envelopes[-1].raw_payload_text)["details"]
    malformed_bytes = frames[-1].encode("utf-8")
    assert base64.b64decode(malformed_details["frame_prefix_base64"]) == malformed_bytes
    assert malformed_details["frame_sha256"] == hashlib.sha256(malformed_bytes).hexdigest()
    assert not any(record.raw_payload_text == frames[-1] for record in session.records)
    with pytest.raises(normalize_module.NormalizationError, match="malformed JSON"):
        normalize_session(writer.directory)


def test_mainline_public_stream_records_bounded_oversize_frame_and_hash(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    writer, channels, option_id = _websocket_envelope_writer(
        tmp_path, "public-frame-envelope-oversize-0001"
    )
    oversized_frame = "x" * (public_capture.MAX_WS_MESSAGE_BYTES + 1)
    frames = [
        json.dumps({"jsonrpc": "2.0", "id": 1, "result": list(channels)}),
        json.dumps(
            {
                "jsonrpc": "2.0",
                "method": "subscription",
                "params": {
                    "channel": "deribit_price_index.btc_usdc",
                    "data": {"index_name": "btc_usdc", "index_price": 100_000},
                },
            }
        ),
        oversized_frame,
    ]

    result, parsed_frames, _record_counts = _run_websocket_envelope_frames(
        writer, channels, option_id, frames, monkeypatch=monkeypatch
    )

    assert result[0:2] == (True, True)
    assert result[2] == (
        "PublicIntegrationBlocked: CAPTURE_PROFILE_CAP_EXCEEDED: WebSocket frame exceeds 4 MiB"
    )
    assert parsed_frames == frames[:2]
    writer.stop()
    writer.seal()
    session = verify_raw_session(writer.directory)
    envelope = next(
        record
        for record in reversed(session.records)
        if record.lifecycle_kind == "WEBSOCKET_FRAME_ENVELOPE"
    )
    details = json.loads(envelope.raw_payload_text)["details"]
    oversized_bytes = oversized_frame.encode("utf-8")
    prefix = base64.b64decode(details["frame_prefix_base64"])
    assert details["frame_bytes_received"] == len(oversized_bytes)
    assert details["frame_bytes_retained"] == public_capture.MAX_WS_MESSAGE_BYTES
    assert details["frame_truncated"] is True
    assert prefix == oversized_bytes[: public_capture.MAX_WS_MESSAGE_BYTES]
    assert details["frame_sha256"] == hashlib.sha256(oversized_bytes).hexdigest()
    assert public_capture._public_stream_error_is_protocol_failure(result[2]) is True


def test_mainline_public_stream_records_transport_size_rejection_without_fabricating_bytes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    writer, channels, option_id = _websocket_envelope_writer(
        tmp_path, "public-frame-envelope-transport-limit-0001"
    )
    frames: list[str | bytes | BaseException] = [
        json.dumps({"jsonrpc": "2.0", "id": 1, "result": list(channels)}),
        json.dumps(
            {
                "jsonrpc": "2.0",
                "method": "subscription",
                "params": {
                    "channel": "deribit_price_index.btc_usdc",
                    "data": {"index_name": "btc_usdc", "index_price": 100_000},
                },
            }
        ),
        ConnectionClosedError(Close(1009, "message too big"), None),
    ]

    result, parsed_frames, _record_counts = _run_websocket_envelope_frames(
        writer, channels, option_id, frames, monkeypatch=monkeypatch
    )

    assert result[0:2] == (True, True)
    assert result[2] == (
        "PublicIntegrationBlocked: WebSocket message-size close (1009) "
        "before application frame delivery"
    )
    assert len(parsed_frames) == 2
    writer.stop()
    writer.seal()
    session = verify_raw_session(writer.directory)
    rejected = next(
        record
        for record in session.records
        if record.lifecycle_kind == "WEBSOCKET_FRAME_LIMIT_REJECTED"
    )
    details = json.loads(rejected.raw_payload_text)["details"]
    assert details["capture_stage"] == "TRANSPORT_REJECTED_BEFORE_APP_RECEIPT"
    assert details["raw_frame_available"] is False
    assert details["frame_bytes_received"] is None
    assert details["frame_sha256"] is None
    assert isinstance(details["observed_monotonic_seconds"], float)
    assert public_capture._public_stream_result_is_complete(*result) is False


def test_deadline_during_receive_rejects_frame_before_delayed_socket_close(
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
    started = time.monotonic()
    writer = CaptureSessionWriter(
        tmp_path,
        session_id="pilot-deadline-receive-0001",
        capture_config_hash="f" * 64,
        capture_software_commit="synthetic-running-commit",
        source_methods=OPTION_METHODS,
        source_channels=channels,
        product_scope=DERIVATIVE_PRODUCT_SCOPE,
        manifest_schema_version=MANIFEST_SCHEMA_VERSION_V2,
        normalizer_version=NORMALIZER_VERSION_V2,
        data_admission_start_monotonic=started,
        data_admission_duration_seconds=1,
        data_admission_start_utc=datetime.now(UTC),
    )
    writer.set_instrument_ids(selection.instrument_ids)
    late_frame = json.dumps(
        {
            "jsonrpc": "2.0",
            "method": "subscription",
            "params": {
                "channel": "deribit_price_index.btc_usdc",
                "data": {"price": 100_000},
            },
        }
    )
    close_completed: float | None = None

    class FakeWebSocket:
        receives = 0

        async def send(self, _message: str) -> None:
            return None

        async def recv(self) -> str:
            self.receives += 1
            if self.receives == 1:
                return json.dumps({"jsonrpc": "2.0", "id": 1, "result": list(channels)})
            try:
                await asyncio.sleep(1.05)
            except asyncio.CancelledError:
                await asyncio.sleep(0.05)
            return late_frame

    class FakeConnection:
        async def __aenter__(self) -> FakeWebSocket:
            return FakeWebSocket()

        async def __aexit__(self, *_args: object) -> None:
            nonlocal close_completed
            await asyncio.sleep(0.1)
            close_completed = time.monotonic()

    monkeypatch.setattr(
        "ov1.market.deribit.public_capture.websockets.connect",
        lambda *_args, **_kwargs: FakeConnection(),
    )
    confirmed, got_data, error = asyncio.run(
        public_capture._receive_public_stream(
            writer,
            channels=channels,
            option_ids=selection.option_ids,
            future_ids=selection.future_ids,
            include_perpetual=True,
            deadline=started + 1,
            pilot_mode=True,
            selected_instrument_ids=selection.instrument_ids,
        )
    )
    timing = writer.data_admission_timing
    assert confirmed is True
    assert got_data is False
    assert error is None
    assert timing is not None
    assert timing["data_admission_end_elapsed_seconds"] == 1.0
    assert timing["data_admission_closed_elapsed_seconds"] > 1.0
    assert timing["late_market_data_rejections"] == 1
    assert writer.market_channel_counts == {"public/subscribe": 1}
    assert close_completed is not None and close_completed > started + 1


def test_deadline_during_message_handling_rejects_without_backdating(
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
    started = time.monotonic()
    writer = CaptureSessionWriter(
        tmp_path,
        session_id="pilot-deadline-handler-0001",
        capture_config_hash="a" * 64,
        capture_software_commit="synthetic-running-commit",
        source_methods=OPTION_METHODS,
        source_channels=channels,
        product_scope=DERIVATIVE_PRODUCT_SCOPE,
        manifest_schema_version=MANIFEST_SCHEMA_VERSION_V2,
        normalizer_version=NORMALIZER_VERSION_V2,
        data_admission_start_monotonic=started,
        data_admission_duration_seconds=1,
        data_admission_start_utc=datetime.now(UTC),
    )
    writer.set_instrument_ids(selection.instrument_ids)
    late_frame = json.dumps(
        {
            "jsonrpc": "2.0",
            "method": "subscription",
            "params": {
                "channel": "deribit_price_index.btc_usdc",
                "data": {"price": 100_000},
            },
        }
    )

    class FakeWebSocket:
        receives = 0

        async def send(self, _message: str) -> None:
            return None

        async def recv(self) -> str:
            self.receives += 1
            if self.receives == 1:
                return json.dumps({"jsonrpc": "2.0", "id": 1, "result": list(channels)})
            return late_frame

    class FakeConnection:
        async def __aenter__(self) -> FakeWebSocket:
            return FakeWebSocket()

        async def __aexit__(self, *_args: object) -> None:
            return None

    original_loads = json.loads

    def slow_loads(raw_text: str, *args: Any, **kwargs: Any) -> Any:
        if raw_text == late_frame:
            time.sleep(1.05)
        return original_loads(raw_text, *args, **kwargs)

    monkeypatch.setattr(
        "ov1.market.deribit.public_capture.websockets.connect", lambda *_a, **_k: FakeConnection()
    )
    monkeypatch.setattr(json, "loads", slow_loads)
    confirmed, got_data, error = asyncio.run(
        public_capture._receive_public_stream(
            writer,
            channels=channels,
            option_ids=selection.option_ids,
            future_ids=selection.future_ids,
            include_perpetual=True,
            deadline=started + 1,
            pilot_mode=True,
            selected_instrument_ids=selection.instrument_ids,
        )
    )
    timing = writer.data_admission_timing
    assert confirmed is True
    assert got_data is False
    assert error is None
    assert timing is not None
    assert timing["data_admission_end_elapsed_seconds"] == 1.0
    assert timing["late_market_data_rejections"] == 1
    assert writer.market_channel_counts == {"public/subscribe": 1}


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

    monkeypatch.setattr("ov1.market.deribit.public_capture.websockets.connect", fake_connect)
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
    assert confirmed is True, reason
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
    started = time.monotonic()
    started_at_utc = datetime.now(UTC)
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
        data_admission_start_monotonic=started,
        data_admission_duration_seconds=60,
        data_admission_start_utc=started_at_utc,
    )
    writer.set_instrument_ids(selection.instrument_ids)
    connection_attempts = 0

    class FakeWebSocket:
        async def send(self, _message: str) -> None:
            return None

        async def recv(self) -> str:
            raise OSError(9, "Bad file descriptor")

    class FakeConnection:
        async def __aenter__(self) -> FakeWebSocket:
            return FakeWebSocket()

        async def __aexit__(self, *_args: object) -> None:
            return None

    def fake_connect(*_args: Any, **_kwargs: Any) -> FakeConnection:
        nonlocal connection_attempts
        connection_attempts += 1
        return FakeConnection()

    monkeypatch.setattr("ov1.market.deribit.public_capture.websockets.connect", fake_connect)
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
    assert reason == "OSError: [Errno 9] Bad file descriptor"
    config, config_sha256 = load_pilot_config()
    outcome = ov1_001_pilot._finalize_pilot_capture(
        writer,
        config=config,
        config_file_sha256=config_sha256,
        duration_seconds=60,
        started_monotonic=started,
        capture_status="PUBLIC_INTEGRATION_BLOCKED_EXTERNAL",
        capture_error=reason,
        selection=selection,
        channel_count=len(channels),
        resource_callback=lambda: None,
    )
    assert outcome.status == "VALID_INTERRUPTED_PREFIX"
    assert outcome.completion_state == "INTERRUPTED"
    assert outcome.stop_reason == "NETWORK"
    assert outcome.finalization_state == "REPLAY_VALIDATED"
    session = verify_raw_session(writer.directory)
    assert session.capture_manifest.disconnect_count == public_capture.MAX_CONSECUTIVE_WS_FAILURES
    assert (
        session.capture_manifest.reconnect_count == public_capture.MAX_CONSECUTIVE_WS_FAILURES - 1
    )
    report = ov1_001_pilot.PilotFinalizationReport.model_validate_json(
        outcome.finalization_report_path.read_bytes()
    )
    assert report.capture_error_type == "OSError"
    assert report.capture_error_message == "[Errno 9] Bad file descriptor"
    assert report.gap_sequence_list_complete is True
    assert len(report.unknown_gap_record_sequences) == public_capture.MAX_CONSECUTIVE_WS_FAILURES


def _reconnect_pilot_writer(tmp_path: Path, session_id: str) -> tuple[Any, tuple[str, ...], Any]:
    options, futures, index, perpetual = _catalogs()
    selection = select_pilot_instruments(
        options,
        futures,
        index,
        perpetual,
        now_utc=datetime(2026, 9, 29, tzinfo=UTC),
        minimum_expiry_remaining_seconds=100_800,
    )
    channels = public_capture.build_public_channels(
        (selection.option_ids[0],), include_perpetual=True
    )
    writer = CaptureSessionWriter(
        tmp_path,
        session_id=session_id,
        capture_config_hash="e" * 64,
        capture_software_commit="test-commit",
        source_methods=OPTION_METHODS,
        source_channels=channels,
        product_scope=DERIVATIVE_PRODUCT_SCOPE,
        manifest_schema_version=MANIFEST_SCHEMA_VERSION_V2,
        normalizer_version=NORMALIZER_VERSION_V2,
    )
    writer.set_instrument_ids(selection.instrument_ids)
    return writer, channels, selection


def test_public_pilot_stable_connection_resets_consecutive_failure_count(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    writer, channels, selection = _reconnect_pilot_writer(tmp_path, "pilot-stable-reset-test-0001")
    stop_event = threading.Event()
    connection_attempts = 0
    assert public_capture.WS_RECONNECT_STABLE_RESET_SECONDS == 60.0

    class FakeWebSocket:
        def __init__(self, attempt: int) -> None:
            self.attempt = attempt
            self.first_message = True

        async def send(self, _message: str) -> None:
            return None

        async def recv(self) -> str:
            if self.first_message:
                self.first_message = False
                if self.attempt == 3:
                    stop_event.set()
                    return json.dumps({"jsonrpc": "2.0", "id": 1, "result": list(channels)})
                if self.attempt == 2:
                    await asyncio.sleep(0.02)
                raise OSError("synthetic disconnect")
            raise AssertionError("owner stop should end the third connection")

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

    monkeypatch.setattr("ov1.market.deribit.public_capture.websockets.connect", fake_connect)
    monkeypatch.setattr(public_capture, "MAX_CONSECUTIVE_WS_FAILURES", 2)
    monkeypatch.setattr(public_capture, "WS_RECONNECT_STABLE_RESET_SECONDS", 0.01)
    confirmed, _received_data, reason = asyncio.run(
        public_capture._receive_public_stream(
            writer,
            channels=channels,
            option_ids=(selection.option_ids[0],),
            future_ids=(),
            include_perpetual=True,
            deadline=time.monotonic() + 1_000,
            pilot_mode=False,
            stop_event=stop_event,
        )
    )

    assert connection_attempts == 3
    assert confirmed is True, reason
    assert reason == "OWNER_STOP_REQUESTED"


def test_public_pilot_owner_stop_during_retry_backoff_does_not_reconnect(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    writer, channels, selection = _reconnect_pilot_writer(tmp_path, "pilot-backoff-stop-test-0001")
    stop_event = threading.Event()
    connection_attempts = 0

    class FakeWebSocket:
        async def send(self, _message: str) -> None:
            return None

        async def recv(self) -> str:
            raise OSError("synthetic disconnect")

    class FakeConnection:
        async def __aenter__(self) -> FakeWebSocket:
            return FakeWebSocket()

        async def __aexit__(self, *_args: object) -> None:
            return None

    def fake_connect(*_args: Any, **_kwargs: Any) -> FakeConnection:
        nonlocal connection_attempts
        connection_attempts += 1
        return FakeConnection()

    async def stop_during_backoff(_delay: float) -> None:
        stop_event.set()

    monkeypatch.setattr("ov1.market.deribit.public_capture.websockets.connect", fake_connect)
    monkeypatch.setattr(asyncio, "sleep", stop_during_backoff)
    monkeypatch.setattr(public_capture, "WS_RECONNECT_INITIAL_BACKOFF_SECONDS", 30.0)
    confirmed, received_data, reason = asyncio.run(
        public_capture._receive_public_stream(
            writer,
            channels=channels,
            option_ids=(selection.option_ids[0],),
            future_ids=(),
            include_perpetual=True,
            deadline=time.monotonic() + 1_000,
            pilot_mode=False,
            stop_event=stop_event,
        )
    )

    assert connection_attempts == 1
    assert confirmed is False
    assert received_data is False
    assert reason == "OWNER_STOP_REQUESTED"


def test_public_pilot_public_contract_error_is_not_retried(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    writer, channels, selection = _reconnect_pilot_writer(
        tmp_path, "pilot-contract-error-test-0001"
    )
    connection_attempts = 0

    class FakeWebSocket:
        async def send(self, _message: str) -> None:
            return None

        async def recv(self) -> str:
            return json.dumps(
                {"jsonrpc": "2.0", "id": 1, "error": {"code": 10000, "message": "rejected"}}
            )

    class FakeConnection:
        async def __aenter__(self) -> FakeWebSocket:
            return FakeWebSocket()

        async def __aexit__(self, *_args: object) -> None:
            return None

    def fake_connect(*_args: Any, **_kwargs: Any) -> FakeConnection:
        nonlocal connection_attempts
        connection_attempts += 1
        return FakeConnection()

    monkeypatch.setattr("ov1.market.deribit.public_capture.websockets.connect", fake_connect)
    confirmed, received_data, reason = asyncio.run(
        public_capture._receive_public_stream(
            writer,
            channels=channels,
            option_ids=(selection.option_ids[0],),
            future_ids=(),
            include_perpetual=True,
            deadline=time.monotonic() + 10,
            pilot_mode=False,
        )
    )

    assert connection_attempts == 1
    assert confirmed is False
    assert received_data is False
    assert reason == "PublicIntegrationBlocked: public/subscribe was rejected by Deribit"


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


def _synthetic_pilot_writer(
    tmp_path: Path, session_id: str, *, start_elapsed_seconds: float = 0.0
) -> CaptureSessionWriter:
    started_monotonic = time.monotonic() - start_elapsed_seconds
    started_at_utc = datetime.now(UTC) - timedelta(seconds=start_elapsed_seconds)
    return CaptureSessionWriter(
        tmp_path,
        session_id=session_id,
        capture_config_hash="e" * 64,
        capture_software_commit="synthetic-running-commit",
        source_methods=OPTION_METHODS,
        product_scope=DERIVATIVE_PRODUCT_SCOPE,
        manifest_schema_version=MANIFEST_SCHEMA_VERSION_V2,
        normalizer_version=NORMALIZER_VERSION_V2,
        data_admission_start_monotonic=started_monotonic,
        data_admission_duration_seconds=60,
        data_admission_start_utc=started_at_utc,
    )


def _run_synthetic_finalizer(
    writer: CaptureSessionWriter,
    *,
    status: str,
    error: str | None = None,
    started_monotonic: float | None = None,
) -> ov1_001_pilot.PilotCaptureOutcome:
    config, config_sha256 = load_pilot_config()
    if started_monotonic is None:
        started_monotonic = writer._data_admission_start_monotonic
    assert started_monotonic is not None
    return ov1_001_pilot._finalize_pilot_capture(
        writer,
        config=config,
        config_file_sha256=config_sha256,
        duration_seconds=60,
        started_monotonic=started_monotonic,
        capture_status=status,
        capture_error=error,
        selection=None,
        channel_count=0,
        resource_callback=lambda: None,
    )


def test_writer_enforces_half_open_monotonic_admission_boundary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = 100.0
    monkeypatch.setattr("ov1.market.storage.time.monotonic", lambda: clock)
    writer = CaptureSessionWriter(
        tmp_path,
        session_id="pilot-deadline-writer-0001",
        capture_config_hash="d" * 64,
        capture_software_commit="synthetic-running-commit",
        source_methods=OPTION_METHODS,
        product_scope=DERIVATIVE_PRODUCT_SCOPE,
        manifest_schema_version=MANIFEST_SCHEMA_VERSION_V2,
        normalizer_version=NORMALIZER_VERSION_V2,
        data_admission_start_monotonic=100.0,
        data_admission_duration_seconds=60,
        data_admission_start_utc=datetime(2026, 10, 1, tzinfo=UTC),
    )

    def append_at(value: float) -> Any:
        nonlocal clock
        clock = value
        return writer.append_market_message(
            raw_payload_text='{"jsonrpc":"2.0","id":1,"result":{"index_price":100000}}',
            channel_or_method="public/get_index_price",
            transport="https",
            received_time=datetime(2026, 10, 1, tzinfo=UTC),
            continuity_id="continuity-000",
            connection_id="https-public",
        )

    before = append_at(159.999)
    assert before.market_data_admission_elapsed_seconds == pytest.approx(59.999)
    with pytest.raises(storage_module.CaptureAdmissionClosed):
        append_at(160.0)
    assert writer.data_admission_timing is not None
    assert writer.data_admission_timing["data_admission_end_elapsed_seconds"] == 60.0
    assert writer.data_admission_timing["data_admission_closed_elapsed_seconds"] == 60.0
    with pytest.raises(storage_module.CaptureAdmissionClosed):
        append_at(160.001)
    assert writer.data_admission_timing["late_market_data_rejections"] == 2
    assert writer.market_channel_counts == {"public/get_index_price": 1}


def test_writer_rechecks_deadline_at_raw_admission_after_record_build(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = 100.0
    monkeypatch.setattr("ov1.market.storage.time.monotonic", lambda: clock)
    writer = CaptureSessionWriter(
        tmp_path,
        session_id="pilot-deadline-final-admission-0001",
        capture_config_hash="d" * 64,
        capture_software_commit="synthetic-running-commit",
        source_methods=OPTION_METHODS,
        product_scope=DERIVATIVE_PRODUCT_SCOPE,
        manifest_schema_version=MANIFEST_SCHEMA_VERSION_V2,
        normalizer_version=NORMALIZER_VERSION_V2,
        data_admission_start_monotonic=100.0,
        data_admission_duration_seconds=60,
        data_admission_start_utc=datetime(2026, 10, 1, tzinfo=UTC),
    )
    original_make_record = writer._make_record

    def cross_deadline_after_build(**values: Any) -> RawCaptureRecord:
        nonlocal clock
        record = original_make_record(**values)
        clock = 160.0
        return record

    monkeypatch.setattr(writer, "_make_record", cross_deadline_after_build)
    clock = 159.999
    with pytest.raises(storage_module.CaptureAdmissionClosed):
        writer.append_market_message(
            raw_payload_text='{"jsonrpc":"2.0","id":1,"result":{"index_price":100000}}',
            channel_or_method="public/get_index_price",
            transport="https",
            received_time=datetime(2026, 10, 1, tzinfo=UTC),
            continuity_id="continuity-000",
            connection_id="https-public",
        )
    assert writer.raw_record_count == 1
    assert writer.next_sequence == 2
    assert writer.market_channel_counts == {}
    assert writer.data_admission_timing is not None
    assert writer.data_admission_timing["late_market_data_rejections"] == 1


def test_normal_duration_completion_writes_manifest_and_replay_receipt(tmp_path: Path) -> None:
    started = time.monotonic() - 60.25
    writer = CaptureSessionWriter(
        tmp_path,
        session_id="pilot-finalize-complete-0001",
        capture_config_hash="e" * 64,
        capture_software_commit="synthetic-running-commit",
        source_methods=OPTION_METHODS,
        product_scope=DERIVATIVE_PRODUCT_SCOPE,
        manifest_schema_version=MANIFEST_SCHEMA_VERSION_V2,
        normalizer_version=NORMALIZER_VERSION_V2,
        data_admission_start_monotonic=started,
        data_admission_duration_seconds=60,
        data_admission_start_utc=datetime.now(UTC) - timedelta(seconds=60.25),
    )
    writer.append_lifecycle(
        "GAP_DETECTED",
        details={"reason": "synthetic gap identity parser coverage"},
        gap_class="GAP_UNKNOWN",
    )
    outcome = _run_synthetic_finalizer(
        writer,
        status="PASS",
        started_monotonic=started,
    )

    assert outcome.status == "PASS"
    assert outcome.completion_state == "DURATION_COMPLETE"
    assert outcome.stop_reason == "DURATION_ELAPSED"
    assert outcome.finalization_state == "REPLAY_VALIDATED"
    assert (writer.directory / "capture-manifest.json").is_file()
    assert (writer.directory / "session-manifest.json").is_file()
    raw_manifest = verify_raw_session(writer.directory).capture_manifest
    assert raw_manifest.finalization_metadata is not None
    assert raw_manifest.finalization_metadata.completion_state == "DURATION_COMPLETE"
    assert raw_manifest.finalization_metadata.last_sequence == raw_manifest.record_count
    schema_root = Path(__file__).resolve().parents[1] / "schemas"
    Draft202012Validator(
        json.loads((schema_root / "capture_manifest.schema.json").read_text(encoding="utf-8"))
    ).validate(raw_manifest.model_dump(mode="json"))
    report = ov1_001_pilot.PilotFinalizationReport.model_validate_json(
        outcome.finalization_report_path.read_bytes()
    )
    Draft202012Validator(
        json.loads((schema_root / "ov1_001_finalization.schema.json").read_text(encoding="utf-8"))
    ).validate(report.model_dump(mode="json"))
    assert report.replay_runs_completed == 2
    assert report.actual_duration_seconds > report.target_duration_seconds
    assert report.data_admission_end_elapsed_seconds is not None
    assert report.data_admission_closed_elapsed_seconds is not None
    assert report.process_capture_stop_elapsed_seconds is not None
    assert report.data_admission_end_elapsed_seconds == report.target_duration_seconds
    assert report.data_admission_closed_elapsed_seconds > report.target_duration_seconds
    assert report.process_capture_stop_elapsed_seconds == report.actual_duration_seconds
    assert report.finalization_ended_elapsed_seconds is not None
    assert report.finalization_ended_elapsed_seconds > report.target_duration_seconds
    assert report.gap_record_sequences == (2,)
    assert report.unknown_gap_record_sequences == (2,)
    assert report.raw_validation_state == "PASS"
    assert report.normalization_state == "PASS"
    assert (
        report.capture_manifest_sha256
        == verify_raw_session(writer.directory).capture_manifest.manifest_sha256
    )
    _, config_sha256 = load_pilot_config()
    launch = {
        "capture_output_root": str(tmp_path),
        "session_id": writer.session_id,
        "source_commit": writer.capture_software_commit,
        "config_sha256": config_sha256,
        "requested_duration_seconds": 60,
    }
    wrapper_finalization = process_lifetime._pilot_finalization(launch, tmp_path)
    assert wrapper_finalization["integrity"] == "PASS"
    assert wrapper_finalization["state"] == "REPLAY_VALIDATED"
    assert wrapper_finalization["data_admission_within_bound"] is True

    original_report_bytes = outcome.finalization_report_path.read_bytes()
    tampered = json.loads(original_report_bytes)
    tampered["gap_record_sequences"] = [999]
    outcome.finalization_report_path.write_text(json.dumps(tampered), encoding="utf-8")
    rejected = process_lifetime._pilot_finalization(launch, tmp_path)
    assert rejected["integrity"] == "FAIL"
    outcome.finalization_report_path.write_bytes(original_report_bytes)

    altered_report = report.model_dump(mode="python", exclude={"report_sha256"})
    altered_report["capture_manifest_sha256"] = "0" * 64
    mismatched_report = ov1_001_pilot._build_finalization_report(altered_report)
    ov1_001_pilot._replace_finalization_report(outcome.finalization_report_path, mismatched_report)
    mismatch = process_lifetime._pilot_finalization(launch, tmp_path)
    assert mismatch["state"] == "INVALID"


def test_complete_capture_finalizer_wrapper_and_validator_agree_locally(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = 100.0
    base_utc = datetime(2026, 9, 29, tzinfo=UTC)

    class SyntheticDatetime(datetime):
        @classmethod
        def now(cls, tz: Any = None) -> Any:
            current = base_utc + timedelta(seconds=clock - 100.0)
            return current if tz is None else current.astimezone(tz)

    monkeypatch.setattr("ov1.market.storage.time.monotonic", lambda: clock)
    monkeypatch.setattr(storage_module, "datetime", SyntheticDatetime)
    monkeypatch.setattr(ov1_001_pilot, "datetime", SyntheticDatetime)
    config, config_sha256 = load_pilot_config()
    options, futures, index, perpetual = _catalogs()
    responses: dict[str, Any] = {
        "public/get_index_price": index,
        "public/get_instrument": perpetual,
    }
    request_count = 0

    async def no_wait(_seconds: float) -> None:
        return None

    monkeypatch.setattr(asyncio, "sleep", no_wait)
    monkeypatch.setattr(
        shutil,
        "disk_usage",
        lambda _path: SimpleNamespace(free=config.minimum_startup_free_disk_bytes),
    )
    monkeypatch.setattr(
        ov1_001_pilot, "available_memory_bytes", lambda: config.minimum_available_ram_bytes
    )
    monkeypatch.setattr(
        ov1_001_pilot, "process_tree_resource_snapshot", lambda: {"tree_rss_bytes": 0}
    )
    monkeypatch.setattr(ov1_001_pilot, "validate_pilot_startup_resources", lambda *_a, **_k: None)
    monkeypatch.setattr(PilotResourceObserver, "sample", lambda *_a, **_k: None)

    def fake_http(
        writer: CaptureSessionWriter,
        *,
        method: str,
        params: dict[str, Any],
        timeout: float,
        continuity_id: str,
    ) -> tuple[str, Any]:
        nonlocal request_count
        del timeout
        request_count += 1
        request = {
            "jsonrpc": "2.0",
            "id": request_count,
            "method": method,
            "params": params,
        }
        writer.append_outbound_request(
            method=method,
            raw_request_text=canonical_json(request),
            transport="https",
            continuity_id=continuity_id,
            connection_id="https-public",
        )
        if method == "public/get_instruments":
            result: Any = options if params.get("kind") == "option" else futures
        else:
            result = responses[method]
        response = {"jsonrpc": "2.0", "id": request_count, "result": result}
        raw_text = canonical_json(response)
        writer.append_market_message(
            raw_payload_text=raw_text,
            channel_or_method=method,
            transport="https",
            received_time=SyntheticDatetime.now(UTC),
            continuity_id=continuity_id,
            connection_id="https-public",
        )
        return raw_text, response

    monkeypatch.setattr(ov1_001_pilot, "_http_call", fake_http)

    async def fake_receive(
        writer: CaptureSessionWriter, **kwargs: Any
    ) -> tuple[bool, bool, str | None]:
        nonlocal clock
        channels = tuple(kwargs["channels"])
        option_ids = tuple(kwargs["option_ids"])
        future_ids = tuple(kwargs["future_ids"])
        continuity_id = "continuity-001"
        connection_id = "ws-synthetic-complete"
        writer.append_lifecycle(
            "CONNECTING", continuity_id=continuity_id, connection_id=connection_id
        )
        writer.append_lifecycle(
            "CONNECTED", continuity_id=continuity_id, connection_id=connection_id
        )
        for lifecycle_kind in ("SUBSCRIPTION_REQUESTED", "SUBSCRIPTION_CONFIRMED"):
            writer.append_lifecycle(
                lifecycle_kind,
                details={"channels": list(channels)},
                continuity_id=continuity_id,
                connection_id=connection_id,
            )

        def append_frame(channel: str, data: dict[str, Any], instrument_id: str | None) -> None:
            payload = {
                "jsonrpc": "2.0",
                "method": "subscription",
                "params": {"channel": channel, "data": data},
            }
            writer.append_market_message(
                raw_payload_text=canonical_json(payload),
                channel_or_method=channel,
                transport="websocket",
                received_time=SyntheticDatetime.now(UTC),
                continuity_id=continuity_id,
                connection_id=connection_id,
                instrument_id=instrument_id,
            )

        append_frame(
            "deribit_price_index.btc_usdc",
            {"index_name": "btc_usdc", "price": 100_000, "timestamp": _timestamp(1)},
            None,
        )
        for instrument_id in (*option_ids, *future_ids, "BTC_USDC-PERPETUAL"):
            append_frame(
                f"book.{instrument_id}.none.10.100ms",
                {
                    "instrument_name": instrument_id,
                    "bids": [[1.2, 0.5]],
                    "asks": [[1.4, 0.4]],
                    "change_id": 1,
                },
                instrument_id,
            )
            append_frame(
                f"ticker.{instrument_id}.100ms",
                {
                    "instrument_name": instrument_id,
                    "best_bid_price": 1.2,
                    "best_ask_price": 1.4,
                },
                instrument_id,
            )
        clock = 160.25
        return True, True, None

    monkeypatch.setattr(ov1_001_pilot, "_receive_public_stream", fake_receive)
    outcome = asyncio.run(
        ov1_001_pilot.capture_public_pilot_session(
            output_root=tmp_path,
            duration_seconds=60,
            session_id="pilot-full-validator-v2-0001",
        )
    )

    assert request_count == 4
    assert outcome.status == "PASS"
    report = ov1_001_pilot.PilotFinalizationReport.model_validate_json(
        outcome.finalization_report_path.read_bytes()
    )
    assert report.completion_state == "DURATION_COMPLETE"
    assert report.data_admission_within_bound is True
    assert report.actual_duration_seconds > report.target_duration_seconds
    launch = {
        "capture_output_root": str(tmp_path),
        "session_id": outcome.session_id,
        "source_commit": report.running_commit,
        "config_sha256": config_sha256,
        "requested_duration_seconds": 60,
    }
    wrapper_result = process_lifetime._pilot_finalization(launch, tmp_path)
    assert wrapper_result["integrity"] == "PASS"
    assert wrapper_result["completion_state"] == "DURATION_COMPLETE"
    assert wrapper_result["data_admission_within_bound"] is True
    validator_result = ov1_001_pilot.validate_pilot_session(
        outcome.session_directory, smoke_only=True
    )
    assert validator_result["result"] == "PASS"
    assert validator_result["capture_complete"] is True
    assert validator_result["data_admission_within_bound"] is True


def test_owner_interruption_is_an_honest_valid_prefix(tmp_path: Path) -> None:
    writer = _synthetic_pilot_writer(tmp_path, "pilot-finalize-owner-stop-0001")
    writer.append_lifecycle(
        "OWNER_STOP_REQUESTED",
        details={"source": "synthetic-test"},
        continuity_id="continuity-000",
    )
    outcome = _run_synthetic_finalizer(
        writer,
        status="STOPPED_BY_OWNER",
        error="owner requested graceful stop",
    )

    assert outcome.status == "VALID_INTERRUPTED_PREFIX"
    assert outcome.completion_state == "INTERRUPTED"
    assert outcome.stop_reason == "OWNER_STOP"
    raw_summary = verify_raw_session_stream(writer.directory)
    assert raw_summary.capture_stop_details["completion_state"] == "INTERRUPTED"
    assert raw_summary.capture_manifest.finalization_metadata is not None
    assert raw_summary.capture_manifest.finalization_metadata.stop_reason == "OWNER_STOP"


def test_manifest_write_failure_is_typed_and_durable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    writer = _synthetic_pilot_writer(tmp_path, "pilot-finalize-manifest-fail-0001")
    original_atomic_create = storage_module._atomic_create

    def fail_capture_manifest(path: Path, content: bytes) -> None:
        if path.name == "capture-manifest.json":
            raise OSError("synthetic manifest fsync failure")
        original_atomic_create(path, content)

    monkeypatch.setattr(storage_module, "_atomic_create", fail_capture_manifest)
    outcome = _run_synthetic_finalizer(
        writer,
        status="PUBLIC_INTEGRATION_BLOCKED_EXTERNAL",
        error="OSError: [Errno 9] Bad file descriptor",
    )

    assert outcome.status == "FINALIZATION_FAILED"
    assert not (writer.directory / "capture-manifest.json").exists()
    report = ov1_001_pilot.PilotFinalizationReport.model_validate_json(
        outcome.finalization_report_path.read_bytes()
    )
    assert report.finalization_state == "FINALIZATION_FAILED"
    assert report.failure is not None
    assert report.failure.stage == "MANIFEST_ATOMIC_WRITE"
    assert report.failure.exception_type == "OSError"
    assert report.failure.traceback_sha256
    assert report.raw_writer_closed is True
    assert report.chunks_hashed is True
    assert report.raw_validation_state == "PASS"
    assert report.manifest_written is False


def test_corrupt_raw_prefix_is_never_published_as_sealed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    writer = _synthetic_pilot_writer(tmp_path, "pilot-finalize-corrupt-0001")
    original_finish_chunk = CaptureSessionWriter._finish_chunk

    def finish_then_corrupt(self: CaptureSessionWriter) -> None:
        original_finish_chunk(self)
        if self._artifacts:
            chunk = self.directory / self._artifacts[-1]["file_name"]
            content = chunk.read_bytes()
            chunk.write_bytes(content[:-2] + b"X\n")

    monkeypatch.setattr(CaptureSessionWriter, "_finish_chunk", finish_then_corrupt)
    outcome = _run_synthetic_finalizer(writer, status="STOPPED_BY_OWNER")

    assert outcome.status == "UNSEALABLE"
    assert not (writer.directory / "capture-manifest.json").exists()
    report = ov1_001_pilot.PilotFinalizationReport.model_validate_json(
        outcome.finalization_report_path.read_bytes()
    )
    assert report.finalization_state == "UNSEALABLE"
    assert report.raw_validation_state == "FAIL"
    assert report.manifest_written is False


def test_normalization_failure_preserves_sealed_raw_prefix(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    writer = _synthetic_pilot_writer(tmp_path, "pilot-finalize-normalize-fail-0001")

    def fail_normalization(*_args: Any, **_kwargs: Any) -> Any:
        raise OSError("synthetic normalization I/O failure")

    monkeypatch.setattr(ov1_001_pilot, "normalize_session_streaming", fail_normalization)
    outcome = _run_synthetic_finalizer(writer, status="STOPPED_BY_OWNER")

    assert outcome.status == "FINALIZATION_FAILED"
    assert (writer.directory / "capture-manifest.json").is_file()
    assert verify_raw_session(writer.directory).capture_manifest.sealed is True
    report = ov1_001_pilot.PilotFinalizationReport.model_validate_json(
        outcome.finalization_report_path.read_bytes()
    )
    assert report.raw_validation_state == "PASS"
    assert report.normalization_state == "FAIL"
    assert report.manifest_written is True


def test_replay_failure_preserves_raw_and_normalized_evidence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    writer = _synthetic_pilot_writer(tmp_path, "pilot-finalize-replay-fail-0001")

    def fail_replay(*_args: Any, **_kwargs: Any) -> Any:
        raise CaptureIntegrityError("synthetic deterministic replay mismatch")

    monkeypatch.setattr(ov1_001_pilot, "verify_normalized_session_streaming", fail_replay)
    outcome = _run_synthetic_finalizer(writer, status="STOPPED_BY_OWNER")

    assert outcome.status == "FINALIZATION_FAILED"
    assert (writer.directory / "capture-manifest.json").is_file()
    assert (writer.directory / "normalized.jsonl").is_file()
    assert (writer.directory / "session-manifest.json").is_file()
    assert verify_raw_session(writer.directory).capture_manifest.sealed is True
    report = ov1_001_pilot.PilotFinalizationReport.model_validate_json(
        outcome.finalization_report_path.read_bytes()
    )
    assert report.raw_validation_state == "PASS"
    assert report.normalization_state == "PASS"
    assert report.replay_runs_completed == 0
    assert report.finalization_state == "FINALIZATION_FAILED"


def test_cli_returns_typed_nonzero_for_finalization_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    outcome = ov1_001_pilot.PilotCaptureOutcome(
        status="FINALIZATION_FAILED",
        session_directory=tmp_path,
        session_id="pilot-cli-finalization-0001",
        manifest_sha256=None,
        normalized_record_count=0,
        error="MANIFEST_ATOMIC_WRITE: OSError: injected write failure",
        elapsed_seconds=1.0,
        selection=None,
        channel_count=0,
        completion_state="INTERRUPTED",
        stop_reason="NETWORK",
        finalization_state="FINALIZATION_FAILED",
        finalization_report_path=tmp_path / "pilot-finalization.json",
        normalized_counts_by_type={},
        instrument_ids_by_type={},
    )
    monkeypatch.setattr(
        ov1_001_pilot,
        "capture_public_pilot_session_sync",
        lambda **_kwargs: outcome,
    )
    monkeypatch.setattr(process_lifetime, "validate_owner_pilot_child", lambda *_a, **_k: None)

    result = run_data_command(
        Namespace(
            data_cmd="pilot",
            duration_seconds=60,
            output_dir=str(tmp_path),
            config="unused-test-config.yaml",
            owner_run_dir=str(tmp_path / "owner-run"),
        )
    )

    output = capsys.readouterr().out
    payload = json.loads(output)
    assert result == 4
    assert payload["result"] == "FINALIZATION_FAILED"
    assert payload["finalization_state"] == "FINALIZATION_FAILED"
    assert "Traceback" not in output


def test_cli_blocks_direct_pilot_without_owner_wrapper(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    result = run_data_command(
        Namespace(
            data_cmd="pilot",
            duration_seconds=14_400,
            output_dir=str(tmp_path),
            config="configs/research/ov1_001_minimum_data_pilot.yaml",
        )
    )
    payload = json.loads(capsys.readouterr().out)
    assert result == 3
    assert payload["result"] == "OWNER_WRAPPER_REQUIRED"
    assert payload["four_hour_run_started"] is False


def test_local_pilot_capture_network_injection_preserves_unknown_gaps(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config, _ = load_pilot_config()
    options, futures, index, perpetual = _catalogs()
    original_select = ov1_001_pilot.select_pilot_instruments

    def select_at_fixture_time(*args: Any, **kwargs: Any) -> Any:
        kwargs["now_utc"] = datetime(2026, 9, 29, tzinfo=UTC)
        return original_select(*args, **kwargs)

    monkeypatch.setattr(ov1_001_pilot, "select_pilot_instruments", select_at_fixture_time)
    responses = {
        "public/get_index_price": {"index_price": 100_000},
        "public/get_instruments": None,
        "public/get_instrument": perpetual,
    }
    request_count = 0

    async def no_wait(_seconds: float) -> None:
        return None

    monkeypatch.setattr(asyncio, "sleep", no_wait)
    monkeypatch.setattr(
        shutil,
        "disk_usage",
        lambda _path: SimpleNamespace(free=config.minimum_startup_free_disk_bytes),
    )
    monkeypatch.setattr(
        ov1_001_pilot, "available_memory_bytes", lambda: config.minimum_available_ram_bytes
    )
    monkeypatch.setattr(
        ov1_001_pilot,
        "process_tree_resource_snapshot",
        lambda: {"tree_rss_bytes": 0},
    )
    monkeypatch.setattr(ov1_001_pilot, "validate_pilot_startup_resources", lambda *_a, **_k: None)
    monkeypatch.setattr(PilotResourceObserver, "sample", lambda *_a, **_k: None)

    def fake_http(
        writer: CaptureSessionWriter,
        *,
        method: str,
        params: dict[str, Any],
        timeout: float,
        continuity_id: str,
    ) -> tuple[str, Any]:
        nonlocal request_count
        del timeout
        request_count += 1
        request = {
            "jsonrpc": "2.0",
            "id": request_count,
            "method": method,
            "params": params,
        }
        writer.append_outbound_request(
            method=method,
            raw_request_text=canonical_json(request),
            transport="https",
            continuity_id=continuity_id,
            connection_id="https-public",
        )
        if method == "public/get_index_price":
            http_result: Any = index
        elif method == "public/get_instruments":
            http_result = options if params.get("kind") == "option" else futures
        else:
            http_result = responses[method]
        response = {"jsonrpc": "2.0", "id": request_count, "result": http_result}
        raw_text = canonical_json(response)
        writer.append_market_message(
            raw_payload_text=raw_text,
            channel_or_method=method,
            transport="https",
            received_time=datetime.now(UTC),
            continuity_id=continuity_id,
            connection_id="https-public",
        )
        return raw_text, response

    monkeypatch.setattr(ov1_001_pilot, "_http_call", fake_http)

    async def fake_receive(writer: CaptureSessionWriter, **_kwargs: Any) -> tuple[bool, bool, str]:
        writer.append_lifecycle(
            "CONNECTING", continuity_id="continuity-001", connection_id="ws-bad-fd"
        )
        writer.append_lifecycle(
            "CONNECTED", continuity_id="continuity-001", connection_id="ws-bad-fd"
        )
        writer.append_lifecycle(
            "DISCONNECTED",
            details={"error": "OSError: [Errno 9] Bad file descriptor"},
            continuity_id="continuity-001",
            connection_id="ws-bad-fd",
        )
        writer.append_lifecycle(
            "GAP_DETECTED",
            details={"reason": "terminal transport failure"},
            continuity_id="continuity-001",
            connection_id="ws-bad-fd",
            gap_class="GAP_UNKNOWN",
        )
        for index_number in range(2):
            writer.append_lifecycle(
                "GAP_DETECTED",
                details={"reason": f"synthetic unknown gap {index_number + 1}"},
                gap_class="GAP_UNKNOWN",
            )
        # Keep the owner-stop cutoff strictly after the last admitted market
        # record; the R1 contract rejects records exactly on that boundary.
        time.sleep(0.002)
        return True, True, "OSError: [Errno 9] Bad file descriptor"

    monkeypatch.setattr(ov1_001_pilot, "_receive_public_stream", fake_receive)
    outcome = asyncio.run(
        ov1_001_pilot.capture_public_pilot_session(
            output_root=tmp_path,
            duration_seconds=60,
        )
    )

    assert request_count == 4
    assert outcome.status == "VALID_INTERRUPTED_PREFIX"
    assert outcome.completion_state == "INTERRUPTED"
    assert outcome.stop_reason == "NETWORK"
    assert outcome.finalization_state == "REPLAY_VALIDATED"
    summary = ov1_001_pilot.validate_pilot_session(outcome.session_directory, smoke_only=True)
    assert summary["result"] == "VALID_INTERRUPTED_PREFIX"
    assert summary["capture_complete"] is False
    assert summary["stop_reason"] == "NETWORK"
    assert summary["unknown_gap_count"] == 3
    assert len(summary["unknown_gap_record_sequences"]) == 3
