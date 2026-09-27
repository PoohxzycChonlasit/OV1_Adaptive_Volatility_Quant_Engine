from __future__ import annotations

import asyncio
import hashlib
import json
import time
from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from jsonschema import Draft202012Validator  # type: ignore[import-untyped]
from pydantic import ValidationError

from ov1.market.data import (
    CaptureManifest,
    NormalizedInstrument,
    NormalizedMarketRecord,
    RawCaptureRecord,
    canonical_json,
    records_available_at,
    require_utc,
    sha256_text,
)
from ov1.market.data_cli import _manifest_summary, _print
from ov1.market.deribit import public_capture
from ov1.market.normalize import (
    materialize_dataset_identity,
    normalize_session,
    normalized_bytes,
    replay_session,
    verify_normalized_session,
)
from ov1.market.storage import (
    CaptureIntegrityError,
    CaptureSessionWriter,
    load_session_manifest,
    verify_raw_session,
)
from ov1.research.models import DatasetSpec, TimeRange

OPTION_ID = "BTC_USDC-30JUN30-60000-C"
PERPETUAL_ID = "BTC_USDC-PERPETUAL"
CAPTURE_METHODS = (
    "public/get_instruments",
    "public/get_index_price",
    "public/get_instrument",
    "public/subscribe",
    "public/test",
)
CHANNELS = public_capture.build_public_channels((OPTION_ID,), include_perpetual=True)
CONFIG_HASH = "a" * 64


def _new_writer(
    root: Path, session_id: str, *, channels: tuple[str, ...] = ()
) -> CaptureSessionWriter:
    return CaptureSessionWriter(
        root,
        session_id=session_id,
        capture_config_hash=CONFIG_HASH,
        capture_software_commit="test-commit",
        source_methods=CAPTURE_METHODS,
        source_channels=channels,
    )


def _append_market(
    writer: CaptureSessionWriter,
    payload: dict[str, Any],
    channel: str,
    *,
    instrument_id: str | None = None,
    connection_id: str = "ws-test-001",
    continuity_id: str = "continuity-001",
) -> RawCaptureRecord:
    return writer.append_market_message(
        raw_payload_text=json.dumps(payload, separators=(",", ":")),
        channel_or_method=channel,
        transport="websocket" if channel not in CAPTURE_METHODS else "https",
        received_time=datetime.now(UTC),
        continuity_id=continuity_id,
        connection_id=connection_id,
        instrument_id=instrument_id,
    )


def _full_session(root: Path, session_id: str = "fixture-full-0001") -> Path:
    writer = _new_writer(root, session_id, channels=CHANNELS)
    writer.set_instrument_ids((OPTION_ID, PERPETUAL_ID))
    _append_market(
        writer,
        {
            "jsonrpc": "2.0",
            "id": 1,
            "result": {
                "index_name": "btc_usdc",
                "index_price": 60000.25,
                "timestamp": 1780000000000,
            },
        },
        "public/get_index_price",
    )
    _append_market(
        writer,
        {
            "jsonrpc": "2.0",
            "id": 2,
            "result": [
                {
                    "instrument_name": OPTION_ID,
                    "kind": "option",
                    "base_currency": "BTC",
                    "quote_currency": "USDC",
                    "settlement_currency": "USDC",
                    "option_type": "call",
                    "strike": 60000,
                    "expiration_timestamp": 1909000000000,
                    "contract_size": 1,
                    "min_trade_amount": 0.1,
                    "tick_size": 0.0001,
                    "state": "open",
                }
            ],
        },
        "public/get_instruments",
    )
    writer.append_lifecycle(
        "CONNECTED", continuity_id="continuity-001", connection_id="ws-test-001"
    )
    writer.append_lifecycle(
        "SUBSCRIPTION_REQUESTED",
        details={"channels": list(CHANNELS)},
        continuity_id="continuity-001",
        connection_id="ws-test-001",
    )
    writer.append_lifecycle(
        "SUBSCRIPTION_CONFIRMED",
        details={"channels": list(CHANNELS)},
        continuity_id="continuity-001",
        connection_id="ws-test-001",
    )
    _append_market(
        writer,
        {
            "jsonrpc": "2.0",
            "method": "subscription",
            "params": {
                "channel": CHANNELS[0],
                "data": {
                    "timestamp": 1780000000100,
                    "instrument_name": OPTION_ID,
                    "bids": [[1.2, 0.5]],
                    "asks": [[1.4, 0.6]],
                    "change_id": 100,
                },
            },
        },
        f"book.{OPTION_ID}.none.10.100ms",
        instrument_id=OPTION_ID,
    )
    time.sleep(0.002)
    _append_market(
        writer,
        {
            "jsonrpc": "2.0",
            "method": "subscription",
            "params": {
                "channel": f"ticker.{OPTION_ID}.100ms",
                "data": {
                    "timestamp": 1780000000200,
                    "instrument_name": OPTION_ID,
                    "best_bid_price": 1.2,
                    "best_bid_amount": 0.5,
                    "best_ask_price": 1.4,
                    "best_ask_amount": 0.6,
                    "mark_price": 1.3,
                    "last_price": 1.25,
                    "index_price": 60000.25,
                    "underlying_price": 60001,
                    "greeks": {"delta": 0.5},
                },
            },
        },
        f"ticker.{OPTION_ID}.100ms",
        instrument_id=OPTION_ID,
    )
    _append_market(
        writer,
        {
            "jsonrpc": "2.0",
            "method": "subscription",
            "params": {
                "channel": f"trades.{OPTION_ID}.100ms",
                "data": [
                    {
                        "timestamp": 1780000000300,
                        "instrument_name": OPTION_ID,
                        "trade_id": "trade-a",
                        "trade_seq": 7,
                        "direction": "buy",
                        "price": 1.25,
                        "amount": 0.1,
                    },
                    {
                        "timestamp": 1780000000400,
                        "instrument_name": OPTION_ID,
                        "trade_id": "trade-b",
                        "trade_seq": 8,
                        "direction": "sell",
                        "price": 1.3,
                        "amount": 0.2,
                    },
                ],
            },
        },
        f"trades.{OPTION_ID}.100ms",
        instrument_id=OPTION_ID,
    )
    _append_market(
        writer,
        {
            "jsonrpc": "2.0",
            "method": "subscription",
            "params": {
                "channel": "deribit_price_index.btc_usdc",
                "data": {
                    "timestamp": 1780000000500,
                    "index_name": "btc_usdc",
                    "price": 60002,
                },
            },
        },
        "deribit_price_index.btc_usdc",
    )
    _append_market(
        writer,
        {
            "jsonrpc": "2.0",
            "method": "subscription",
            "params": {
                "channel": f"ticker.{PERPETUAL_ID}.100ms",
                "data": {
                    "timestamp": 1780000000600,
                    "instrument_name": PERPETUAL_ID,
                    "best_bid_price": 59999,
                    "best_ask_price": 60001,
                    "mark_price": 60000,
                    "last_price": 60000,
                    "index_price": 60000,
                    "current_funding": 0.0001,
                    "funding_8h": 0.0002,
                    "interest_value": 0.00001,
                },
            },
        },
        f"ticker.{PERPETUAL_ID}.100ms",
        instrument_id=PERPETUAL_ID,
    )
    _append_market(
        writer,
        {
            "jsonrpc": "2.0",
            "method": "subscription",
            "params": {
                "channel": f"perpetual.{PERPETUAL_ID}.100ms",
                "data": {"timestamp": 1780000000700, "interest": 0.00001, "index_price": 60000},
            },
        },
        f"perpetual.{PERPETUAL_ID}.100ms",
        instrument_id=PERPETUAL_ID,
    )
    _append_market(
        writer,
        {
            "jsonrpc": "2.0",
            "method": "subscription",
            "params": {
                "channel": "platform_state",
                "data": {"timestamp": 1780000000800, "state": "ok", "locked": False},
            },
        },
        "platform_state",
    )
    writer.stop()
    writer.seal()
    normalize_session(writer.directory)
    return writer.directory


def _minimal_session(root: Path, session_id: str = "fixture-min-0001") -> Path:
    writer = _new_writer(root, session_id)
    writer.append_lifecycle("INTERRUPTED_WORKER_MARKER", details={"safe": True})
    writer.stop()
    writer.seal()
    return writer.directory


def _rewrite_capture_manifest(directory: Path, mutate: Any) -> None:
    path = directory / "capture-manifest.json"
    value = json.loads(path.read_text(encoding="utf-8"))
    mutate(value)
    value["manifest_sha256"] = sha256_text(
        canonical_json({key: item for key, item in value.items() if key != "manifest_sha256"})
    )
    path.write_text(canonical_json(value) + "\n", encoding="utf-8", newline="\n")


def _rewrite_chunk(directory: Path, mutate_rows: Any) -> None:
    chunk = next(directory.glob("chunk-*.jsonl"))
    rows = [json.loads(line) for line in chunk.read_text(encoding="utf-8").splitlines()]
    mutate_rows(rows)
    content = b"".join((canonical_json(row) + "\n").encode("utf-8") for row in rows)
    chunk.write_bytes(content)
    digest = hashlib.sha256(content).hexdigest()

    def update(value: dict[str, Any]) -> None:
        value["raw_artifacts"][0]["sha256"] = digest

    _rewrite_capture_manifest(directory, update)


def test_raw_payload_hash_is_bound_to_preserved_text() -> None:
    raw = {
        "record_type": "market_data",
        "capture_session_id": "invalid-unused-0001",
        "connection_id": None,
        "continuity_id": "continuity-000",
        "record_sequence": 1,
        "source": "DERIBIT_PUBLIC",
        "transport": "https",
        "channel_or_method": "public/get_index_price",
        "instrument_id": None,
        "raw_payload_text": "{}",
        "raw_payload_sha256": "0" * 64,
        "received_time": datetime.now(UTC).isoformat(),
        "ingested_time": datetime.now(UTC).isoformat(),
        "available_to_strategy_time": datetime.now(UTC).isoformat(),
        "capture_software_commit": "test-commit",
        "capture_config_hash": CONFIG_HASH,
    }
    with pytest.raises(ValidationError, match="SHA-256"):
        RawCaptureRecord.model_validate_json(json.dumps(raw))


def test_normalized_decimal_exponent_is_accepted_by_generated_schema() -> None:
    schema_path = Path(__file__).resolve().parents[1] / "schemas" / "normalized_market.schema.json"
    schema = json.loads(schema_path.read_text(encoding="utf-8"))
    instrument = NormalizedInstrument(
        record_type="instrument",
        instrument_id=OPTION_ID,
        product_kind="option",
        strike=Decimal("8.45E+4"),
    )
    Draft202012Validator(schema["$defs"]["NormalizedInstrument"]).validate(
        instrument.model_dump(mode="json")
    )


def test_raw_chunk_tampering_and_truncation_are_rejected(tmp_path: Path) -> None:
    tampered = _minimal_session(tmp_path, "fixture-tamper-0001")
    chunk = next(tampered.glob("chunk-*.jsonl"))
    chunk.write_bytes(chunk.read_bytes() + b" ")
    with pytest.raises(CaptureIntegrityError, match="hash mismatch"):
        verify_raw_session(tampered)

    truncated = _minimal_session(tmp_path, "fixture-truncate-0001")
    path = next(truncated.glob("chunk-*.jsonl"))
    path.write_bytes(path.read_bytes()[:-1])
    _rewrite_capture_manifest(
        truncated,
        lambda value: value["raw_artifacts"].__setitem__(
            0,
            {**value["raw_artifacts"][0], "sha256": hashlib.sha256(path.read_bytes()).hexdigest()},
        ),
    )
    with pytest.raises(CaptureIntegrityError, match="truncated"):
        verify_raw_session(truncated)


@pytest.mark.parametrize("mutation", ["duplicate", "out_of_order"])
def test_duplicate_or_out_of_order_raw_sequence_is_rejected(tmp_path: Path, mutation: str) -> None:
    directory = _minimal_session(tmp_path, f"fixture-seq-{mutation}")

    def mutate(rows: list[dict[str, Any]]) -> None:
        if mutation == "duplicate":
            rows[1]["record_sequence"] = rows[0]["record_sequence"]
        else:
            rows[1]["record_sequence"], rows[2]["record_sequence"] = (
                rows[2]["record_sequence"],
                rows[1]["record_sequence"],
            )

    _rewrite_chunk(directory, mutate)
    with pytest.raises(CaptureIntegrityError, match="sequence"):
        verify_raw_session(directory)


def test_partial_restart_is_rejected_and_new_session_is_independent(tmp_path: Path) -> None:
    interrupted = _new_writer(tmp_path, "fixture-interrupted-1")
    old_partial = next(interrupted.directory.glob("*.partial"))
    with pytest.raises(CaptureIntegrityError, match="unsealed or temporary"):
        verify_raw_session(interrupted.directory)
    recovered = _minimal_session(tmp_path, "fixture-restarted-1")
    assert old_partial.exists()
    assert recovered != interrupted.directory
    assert verify_raw_session(recovered).capture_manifest.sealed


def test_native_exact_and_unknown_gaps_are_durable_and_replayed(tmp_path: Path) -> None:
    channel = f"book.{OPTION_ID}.none.10.100ms"
    writer = _new_writer(tmp_path, "fixture-gaps-0001", channels=(channel,))
    writer.set_instrument_ids((OPTION_ID,))
    for change_id, prev_id in ((10, None), (15, 14), (15, 15)):
        data: dict[str, Any] = {
            "timestamp": 1780000000000 + writer.next_sequence,
            "instrument_name": OPTION_ID,
            "bids": [],
            "asks": [],
            "change_id": change_id,
        }
        if prev_id is not None:
            data["prev_change_id"] = prev_id
        _append_market(
            writer,
            {"method": "subscription", "params": {"channel": channel, "data": data}},
            channel,
            instrument_id=OPTION_ID,
        )
    writer.stop()
    writer.seal()
    records = verify_raw_session(writer.directory).records
    gaps = [item for item in records if item.lifecycle_kind == "GAP_DETECTED"]
    assert [
        (item.gap_class, item.gap_first_missing_id, item.gap_last_missing_id) for item in gaps
    ] == [
        ("GAP_EXACT", 11, 14),
        ("GAP_UNKNOWN", None, None),
    ]
    replayed = normalize_session(writer.directory)
    assert [
        item.payload.lifecycle_kind
        for item in replayed
        if item.payload.record_type == "capture_event"
    ].count("GAP_DETECTED") == 2


def test_trade_seq_gaps_use_venue_sequences_without_inventing_predecessors(
    tmp_path: Path,
) -> None:
    channel = f"trades.{OPTION_ID}.100ms"
    writer = _new_writer(tmp_path, "fixture-tradeseq-001", channels=(channel,))
    writer.set_instrument_ids((OPTION_ID,))

    def trade(sequence: int) -> dict[str, Any]:
        return {
            "trade_seq": sequence,
            "instrument_name": OPTION_ID,
            "timestamp": 1780000000000 + sequence,
            "price": 1.25,
            "amount": 0.1,
        }

    first = _append_market(
        writer,
        {"method": "subscription", "params": {"channel": channel, "data": [trade(10), trade(12)]}},
        channel,
        instrument_id=OPTION_ID,
    )
    _append_market(
        writer,
        {"method": "subscription", "params": {"channel": channel, "data": [trade(15)]}},
        channel,
        instrument_id=OPTION_ID,
    )
    _append_market(
        writer,
        {"method": "subscription", "params": {"channel": channel, "data": [trade(15)]}},
        channel,
        instrument_id=OPTION_ID,
    )
    writer.stop()
    writer.seal()
    verified = verify_raw_session(writer.directory)
    assert first.native_sequence_values == (10, 12)
    gaps = [record for record in verified.records if record.lifecycle_kind == "GAP_DETECTED"]
    assert [(gap.gap_class, gap.gap_first_missing_id, gap.gap_last_missing_id) for gap in gaps] == [
        ("GAP_EXACT", 11, 11),
        ("GAP_EXACT", 13, 14),
        ("GAP_UNKNOWN", None, None),
    ]


def test_disconnect_and_reconnect_create_a_replay_boundary(tmp_path: Path) -> None:
    writer = _new_writer(tmp_path, "fixture-reconnect-01")
    writer.append_lifecycle("CONNECTED", continuity_id="continuity-001", connection_id="ws-first")
    writer.append_lifecycle(
        "DISCONNECTED", continuity_id="continuity-001", connection_id="ws-first"
    )
    writer.append_lifecycle(
        "GAP_DETECTED",
        continuity_id="continuity-001",
        connection_id="ws-first",
        gap_class="GAP_UNKNOWN",
    )
    gap_record_sequence = writer.next_sequence - 1
    writer.append_lifecycle(
        "RECONNECTING", continuity_id="continuity-002", connection_id="ws-second"
    )
    writer.append_lifecycle("CONNECTED", continuity_id="continuity-002", connection_id="ws-second")
    writer.append_lifecycle(
        "RECONNECTED", continuity_id="continuity-002", connection_id="ws-second"
    )
    writer.append_lifecycle(
        "GAP_CLOSED",
        details={
            "gap_record_sequence": gap_record_sequence,
            "gap_connection_id": "ws-first",
            "resumed_connection_id": "ws-second",
        },
        continuity_id="continuity-002",
        connection_id="ws-second",
    )
    writer.stop()
    writer.seal()
    replayed = normalize_session(writer.directory)
    kinds = [
        item.payload.lifecycle_kind
        for item in replayed
        if item.payload.record_type == "capture_event"
    ]
    assert "DISCONNECTED" in kinds
    assert "GAP_DETECTED" in kinds
    assert "GAP_CLOSED" in kinds
    assert "RECONNECTED" in kinds
    boundary = next(
        item
        for item in replayed
        if item.payload.record_type == "capture_event"
        and item.payload.lifecycle_kind == "GAP_DETECTED"
    )
    assert boundary in records_available_at((boundary,), boundary.available_to_strategy_time)
    assert load_session_manifest(writer.directory).reconnect_count == 1


def test_missing_source_time_stays_unknown_and_utc_is_strict(tmp_path: Path) -> None:
    writer = _new_writer(tmp_path, "fixture-time-0001")
    record = _append_market(
        writer,
        {"jsonrpc": "2.0", "id": 1, "result": {"index_name": "btc_usdc", "index_price": 1}},
        "public/get_index_price",
    )
    assert record.event_time is None
    assert record.exchange_time is None
    with pytest.raises(ValueError, match="timezone-aware UTC"):
        require_utc(datetime.now(timezone(timedelta(hours=7))), "test_time")
    writer.stop()
    writer.seal()
    assert verify_raw_session(writer.directory).records[1].exchange_time is None


def test_causal_boundary_and_later_ingestion_do_not_leak(tmp_path: Path) -> None:
    directory = _full_session(tmp_path)
    market = tuple(
        record
        for record in verify_normalized_session(directory)
        if record.payload.record_type != "capture_event"
    )
    first = market[0]
    assert records_available_at((first,), first.available_to_strategy_time) == (first,)
    assert (
        records_available_at((first,), first.available_to_strategy_time - timedelta(microseconds=1))
        == ()
    )

    later_time = first.available_to_strategy_time + timedelta(seconds=1)
    value = market[1].model_dump(mode="python")
    value["received_time"] = later_time - timedelta(milliseconds=1)
    value["ingested_time"] = later_time
    value["available_to_strategy_time"] = later_time
    later = NormalizedMarketRecord.model_validate(value)
    earlier_view = records_available_at((first, later), first.available_to_strategy_time)
    assert first in earlier_view
    assert later not in earlier_view


def test_normalization_replay_lineage_and_dataset_identity_are_deterministic(
    tmp_path: Path,
) -> None:
    directory = _full_session(tmp_path)
    stored = verify_normalized_session(directory)
    replayed = replay_session(directory)
    assert normalized_bytes(stored) == normalized_bytes(replayed)
    assert len(stored) == load_session_manifest(directory).normalized_record_count
    types = {record.payload.record_type for record in stored}
    assert {
        "option_book",
        "option_ticker",
        "trade",
        "index_price",
        "future_perp_state",
        "funding",
        "venue_status",
        "capture_event",
    } <= types
    two_trades = [record for record in stored if record.payload.record_type == "trade"]
    assert len(two_trades) == 2
    assert two_trades[0].exchange_time != two_trades[1].exchange_time
    assert all(record.raw_record_sha256 and record.raw_artifact_sha256 for record in stored)
    instrument = next(
        record.payload for record in stored if record.payload.record_type == "instrument"
    )
    book = next(record.payload for record in stored if record.payload.record_type == "option_book")
    assert instrument.min_trade_amount_unit == "BTC"
    assert book.bids[0].price_unit == "USDC_PER_BTC"
    assert book.bids[0].amount_unit == "BTC"

    manifest = load_session_manifest(directory)
    assert manifest.time_bounds is not None
    start, end = manifest.time_bounds
    spec = DatasetSpec(
        dataset_spec_id="deribit-public-pilot-spec",
        venue="DERIBIT",
        product_scope="BTC_LINEAR_USDC_OPTIONS",
        venue_product_scope="DERIBIT_BTC_LINEAR_USDC_OPTIONS",
        instrument_selection_rule="NEAREST_EXPIRY_NEAR_ATM_CALL_PUT_MAX_TWO",
        time_range=TimeRange(start_utc=start - timedelta(days=1), end_utc=end + timedelta(days=1)),
        causal_timestamp_requirements=("available_to_strategy_time", "exchange_time"),
        raw_source_classes=("PUBLIC_READ_ONLY_MARKET_DATA",),
        normalization_version_intent="ov1.deribit_btc_usdc_normalizer.v1",
        split_intent="UNASSIGNED_PILOT_ONLY",
        created_at_utc=datetime.now(UTC),
    )
    dataset = materialize_dataset_identity(directory, spec, created_at_utc=datetime.now(UTC))
    assert dataset.dataset_id.startswith("sha256:")
    assert dataset.source_artifact_ids
    assert len(dataset.source_artifact_ids) == len(dataset.artifact_hashes)


def test_manifest_mutation_and_final_dataset_manifest_hash_mismatch_fail(
    tmp_path: Path,
) -> None:
    directory = _full_session(tmp_path)
    manifest_path = directory / "capture-manifest.json"
    value = json.loads(manifest_path.read_text(encoding="utf-8"))
    value["gap_count"] += 1
    manifest_path.write_text(json.dumps(value), encoding="utf-8")
    with pytest.raises(CaptureIntegrityError, match="manifest failed validation"):
        verify_raw_session(directory)

    valid_directory = _full_session(tmp_path, "fixture-manifest-0002")
    final_path = valid_directory / "session-manifest.json"
    final = json.loads(final_path.read_text(encoding="utf-8"))
    final["normalized_record_count"] += 1
    final_path.write_text(json.dumps(final), encoding="utf-8")
    with pytest.raises(CaptureIntegrityError, match="session manifest failed validation"):
        load_session_manifest(valid_directory)


def test_operator_inspect_summary_is_valid_json(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    directory = _full_session(tmp_path)
    _print(_manifest_summary(directory))
    output = json.loads(capsys.readouterr().out)
    assert output["sealed"] is True
    assert output["normalized_records_verified"] == output["normalized_record_count"]


def test_private_method_and_channel_fail_before_network_execution(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    writer = _new_writer(tmp_path, "fixture-private-0001")
    network_calls = 0

    def forbidden_network(*args: Any, **kwargs: Any) -> None:
        nonlocal network_calls
        network_calls += 1
        raise AssertionError("network must not be reached")

    monkeypatch.setattr(public_capture, "urlopen", forbidden_network)
    monkeypatch.setattr("ov1.market.deribit.public_capture.websockets.connect", forbidden_network)
    with pytest.raises(ValueError, match="before network execution"):
        public_capture._http_call(
            writer,
            method="private/buy",
            params={},
            timeout=1,
            continuity_id="continuity-000",
        )
    with pytest.raises(ValueError, match="bounded BTC public feed"):
        asyncio.run(
            public_capture._receive_public_stream(
                writer,
                channels=("trades.BTC_USDC-30JUN30-60000-C.raw",),
                option_ids=(OPTION_ID,),
                include_perpetual=False,
                deadline=time.monotonic() + 1,
            )
        )
    assert network_calls == 0


def test_public_subscription_request_is_preserved_with_transport(tmp_path: Path) -> None:
    writer = _new_writer(tmp_path, "fixture-request-0001", channels=CHANNELS)
    request_text = public_capture.build_public_ws_request(
        "public/subscribe",
        {"channels": list(CHANNELS)},
        allowed_channels=CHANNELS,
        request_id=1,
    )
    record = writer.append_outbound_request(
        method="public/subscribe",
        raw_request_text=request_text,
        transport="websocket",
        continuity_id="continuity-001",
        connection_id="ws-test-001",
    )
    assert record.transport == "websocket"
    assert record.raw_payload_text == request_text
    assert record.raw_payload_sha256 == sha256_text(request_text)


def test_manifest_schema_model_rejects_private_sources(tmp_path: Path) -> None:
    directory = _minimal_session(tmp_path, "fixture-allowlist-0001")
    value = load_session_manifest(directory).model_dump(mode="python")
    value["source_methods"] = ("private/buy",)
    value["source_channels"] = ("trades.BTC_USDC-30JUN30-60000-C.raw",)
    with pytest.raises(ValidationError, match="not public-allowlisted"):
        CaptureManifest.model_validate(value)
