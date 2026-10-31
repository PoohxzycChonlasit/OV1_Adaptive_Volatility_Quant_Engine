from __future__ import annotations

import asyncio
import hashlib
import inspect
import io
import json
import os
import pickle
import time
import types
from collections.abc import Iterable
from contextlib import redirect_stdout
from copy import copy, deepcopy
from dataclasses import replace
from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from threading import Event
from typing import Any, cast
from weakref import WeakKeyDictionary

import pytest
from jsonschema import Draft202012Validator  # type: ignore[import-untyped]
from pydantic import ValidationError

from ov1.execution.s2_capture_profile import (
    MAX_MANIFEST_AND_RECEIPT_BYTES,
    MAX_NORMALIZED_SESSION_BYTES,
    S2_TERMINAL_BYTE_RESERVE,
    S2_TERMINAL_RECORD_RESERVE,
    S2ProfileCapLedger,
)
from ov1.market import normalize as normalize_module
from ov1.market.data import (
    CaptureManifest,
    ContinuityLifecycleViolation,
    NormalizedInstrument,
    NormalizedMarketRecord,
    RawCaptureRecord,
    canonical_json,
    require_utc,
    sha256_text,
)
from ov1.market.data_cli import _manifest_summary, _print, run_data_command
from ov1.market.deribit import public_capture
from ov1.market.normalize import (
    AuthoritativeCausalView,
    NoMarketDataYet,
    NormalizationError,
    ReplayCursorValidationError,
    VerifiedReplaySession,
    materialize_dataset_identity,
    normalize_session,
    normalize_session_streaming,
    normalized_bytes,
    replay_session,
    verify_normalized_session,
    verify_normalized_session_streaming,
)
from ov1.market.replay_spool import ReplaySpoolBuilder, _VerifiedReplaySource
from ov1.market.storage import (
    CaptureIntegrityError,
    CaptureSessionWriter,
    load_session_manifest,
    verify_raw_session,
    verify_raw_session_stream,
)
from ov1.research.models import DatasetSpec, TimeRange
from tools.market_data.qualify_r4_replay import FROZEN_CUTOFFS
from tools.market_data.r4a_progress import DurableProgressJournal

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


def test_streaming_seal_normalization_and_two_replays_are_chunk_bounded(
    tmp_path: Path,
) -> None:
    writer = CaptureSessionWriter(
        tmp_path,
        session_id="streaming-chunks-0001",
        capture_config_hash=CONFIG_HASH,
        capture_software_commit="test-commit",
        source_methods=CAPTURE_METHODS,
        max_chunk_bytes=2048,
    )
    for index in range(12):
        writer.append_lifecycle(
            "BOUNDED_STREAM_TEST", details={"index": index, "padding": "x" * 80}
        )
    writer.stop()
    sealed = writer.seal()
    assert len(sealed.raw_artifacts) > 1

    raw_summary = verify_raw_session_stream(writer.directory)
    assert raw_summary.record_count == sealed.record_count
    normalized_summary = normalize_session_streaming(writer.directory)
    replay_summary = verify_normalized_session_streaming(writer.directory, replay_runs=2)
    materialized = verify_normalized_session(writer.directory)

    assert replay_summary == normalized_summary
    assert replay_summary.normalized_record_count == len(materialized)
    assert (
        replay_summary.normalized_sha256
        == hashlib.sha256(normalized_bytes(materialized)).hexdigest()
    )


def test_r4a_progress_journal_persists_only_coarse_checkpoints(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ticks = iter((10.0, 11.0, 12.0, 13.0, 14.0, 15.0))
    syncs: list[int] = []
    real_fsync = os.fsync

    def track_fsync(descriptor: int) -> None:
        syncs.append(descriptor)
        real_fsync(descriptor)

    monkeypatch.setattr(os, "fsync", track_fsync)
    path = tmp_path / "progress.jsonl"
    with DurableProgressJournal(
        path,
        every_steps=3,
        every_seconds=10.0,
        clock=lambda: next(ticks),
    ) as journal:
        assert journal.append({"stage": "TRAVERSAL", "raw_step_count": 0}, force=True)
        assert not journal.append({"stage": "TRAVERSAL", "raw_step_count": 1})
        assert not journal.append({"stage": "TRAVERSAL", "raw_step_count": 2})
        assert journal.append({"stage": "TRAVERSAL", "raw_step_count": 3})
        assert not journal.append({"stage": "TRAVERSAL", "raw_step_count": 4})

    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    assert [row["raw_step_count"] for row in rows] == [0, 3]
    assert [row["journal_sequence"] for row in rows] == [0, 1]
    assert len(syncs) == 3  # One fsync per row and one final close sync.


def test_streaming_normalization_enforces_and_cleans_up_hard_byte_limit(
    tmp_path: Path,
) -> None:
    writer = _new_writer(tmp_path, "streaming-byte-cap-0001")
    writer.append_lifecycle("BOUNDED_STREAM_TEST", details={"padding": "x" * 80})
    writer.stop()
    writer.seal()

    with pytest.raises(CaptureIntegrityError, match="hard byte limit"):
        normalize_session_streaming(writer.directory, max_output_bytes=1)

    assert not (writer.directory / "normalized.jsonl").exists()
    assert not (writer.directory / "normalized.jsonl.tmp").exists()


def test_s2_writer_rejects_before_sequence_mutation_and_seals_terminal_status(
    tmp_path: Path,
) -> None:
    ledger = S2ProfileCapLedger()
    writer = CaptureSessionWriter(
        tmp_path,
        session_id="s2-terminal-reserve-01",
        capture_config_hash=CONFIG_HASH,
        capture_software_commit="test-commit",
        source_methods=("public/subscribe",),
        s2_cap_ledger=ledger,
        max_records=4,
        max_session_bytes=1024 * 1024,
        terminal_record_reserve=S2_TERMINAL_RECORD_RESERVE,
        terminal_byte_reserve=S2_TERMINAL_BYTE_RESERVE,
        manifest_cap_bytes=16 * 1024 * 1024,
    )
    next_sequence_before = writer.next_sequence
    raw_bytes_before = ledger.usage("raw_market_bytes")
    with pytest.raises(CaptureIntegrityError, match="CAPTURE_PROFILE_CAP_EXCEEDED"):
        writer.append_lifecycle("ORDINARY_RECORD_AT_RESERVED_BOUNDARY")
    assert writer.next_sequence == next_sequence_before
    assert ledger.usage("raw_market_bytes") == raw_bytes_before

    writer.begin_terminalization()
    writer.append_lifecycle(
        "S2_PHASE_TERMINAL_STATUS",
        details={
            "failure_reason": "CAPTURE_PROFILE_CAP_EXCEEDED",
            "complete_valid_opportunity": False,
        },
    )
    stopped_at = writer.stop()
    manifest = writer.seal(ended_at_utc=stopped_at)
    assert manifest.record_count == 4
    assert manifest.capture_session_id == "s2-terminal-reserve-01"


def test_s2_writer_rejects_raw_byte_overflow_without_partial_admission(tmp_path: Path) -> None:
    ledger = S2ProfileCapLedger()
    writer = CaptureSessionWriter(
        tmp_path,
        session_id="s2-byte-reserve-0001",
        capture_config_hash=CONFIG_HASH,
        capture_software_commit="test-commit",
        source_methods=("public/subscribe",),
        s2_cap_ledger=ledger,
        max_records=8,
        max_session_bytes=128 * 1024,
        terminal_record_reserve=S2_TERMINAL_RECORD_RESERVE,
        terminal_byte_reserve=S2_TERMINAL_BYTE_RESERVE,
        manifest_cap_bytes=16 * 1024 * 1024,
    )
    next_sequence_before = writer.next_sequence
    raw_bytes_before = writer.total_bytes_written
    with pytest.raises(CaptureIntegrityError, match="CAPTURE_PROFILE_CAP_EXCEEDED"):
        writer.append_lifecycle("OVERSIZED_ORDINARY_RECORD", details={"padding": "x" * (64 * 1024)})
    assert writer.next_sequence == next_sequence_before
    assert writer.total_bytes_written == raw_bytes_before
    assert ledger.usage("raw_market_bytes") == raw_bytes_before

    writer.begin_terminalization()
    writer.append_lifecycle(
        "S2_PHASE_TERMINAL_STATUS",
        details={
            "failure_reason": "CAPTURE_PROFILE_CAP_EXCEEDED",
            "complete_valid_opportunity": False,
        },
    )
    stopped_at = writer.stop()
    manifest = writer.seal(ended_at_utc=stopped_at)
    assert manifest.record_count == 4


def test_s2_normalized_manifest_cap_failure_removes_partial_authoritative_output(
    tmp_path: Path,
) -> None:
    writer = _new_writer(tmp_path, "s2-normalized-manifest-cap-0001")
    writer.append_lifecycle("BOUNDED_STREAM_TEST", details={"padding": "x" * 80})
    writer.stop()
    writer.seal()

    ledger = S2ProfileCapLedger()
    ledger.admit(
        "manifests_and_receipts_bytes",
        MAX_MANIFEST_AND_RECEIPT_BYTES - S2_TERMINAL_BYTE_RESERVE,
    )
    with pytest.raises(CaptureIntegrityError, match="CAPTURE_PROFILE_CAP_EXCEEDED"):
        normalize_session_streaming(
            writer.directory,
            max_output_bytes=MAX_NORMALIZED_SESSION_BYTES,
            cap_ledger=ledger,
        )

    assert not (writer.directory / "normalized.jsonl").exists()
    assert not (writer.directory / "normalized.jsonl.tmp").exists()
    assert not (writer.directory / "session-manifest.json").exists()
    assert ledger.usage("normalized_market_bytes") == 0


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
    received_time: datetime | None = None,
) -> RawCaptureRecord:
    if received_time is None:
        time.sleep(0.001)
    is_https = channel in CAPTURE_METHODS
    if is_https:
        transport = "https"
        connection_id = "https-public"
        continuity_id = "continuity-000"
    else:
        transport = "websocket"
        if (
            continuity_id == "continuity-001"
            and connection_id == "ws-test-001"
            and writer._lifecycle_validator.active_connection is None
        ):
            writer.append_lifecycle(
                "CONNECTING", continuity_id=continuity_id, connection_id=connection_id
            )
            writer.append_lifecycle(
                "CONNECTED", continuity_id=continuity_id, connection_id=connection_id
            )
    return writer.append_market_message(
        raw_payload_text=json.dumps(payload, separators=(",", ":")),
        channel_or_method=channel,
        transport=transport,
        received_time=received_time or datetime.now(UTC),
        continuity_id=continuity_id,
        connection_id=connection_id,
        instrument_id=instrument_id,
    )


def _authoritative_view_through(directory: Path, sequence: int) -> Any:
    replay = VerifiedReplaySession.from_directory(directory)
    while replay.current_arrival_sequence < sequence:
        assert replay.step() is not None
    return replay.authoritative_view()


def _view_market_records(view: Any) -> tuple[Any, ...]:
    return tuple(record for record in view.records if record.payload.record_type != "capture_event")


def _install_market_clock_override(
    writer: CaptureSessionWriter,
    clocks: list[tuple[datetime, datetime, datetime]],
) -> None:
    clock_values = iter(clocks)
    original_make_record = writer._make_record

    def make_record(**values: Any) -> RawCaptureRecord:
        record = original_make_record(**values)
        if record.record_type != "market_data":
            return record
        received, ingested, available = next(clock_values)
        return record.model_copy(
            update={
                "received_time": received,
                "ingested_time": ingested,
                "available_to_strategy_time": available,
            }
        )

    object.__setattr__(writer, "_make_record", make_record)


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
        "CONNECTING", continuity_id="continuity-001", connection_id="ws-test-001"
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


def _long_index_session(root: Path, session_id: str = "fixture-long-0001") -> Path:
    writer = _new_writer(root, session_id)
    base = datetime(2026, 9, 27, 13, 0, 0, tzinfo=UTC)
    for message_id in range(1, 301):
        _append_market(
            writer,
            {
                "jsonrpc": "2.0",
                "id": message_id,
                "result": {
                    "index_name": "btc_usdc",
                    "index_price": 60000 + message_id,
                    "timestamp": 1780000000000 + message_id,
                },
            },
            "public/get_index_price",
            received_time=base,
        )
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


def test_native_change_id_gaps_are_unknown_and_replayed(tmp_path: Path) -> None:
    channel = f"book.{OPTION_ID}.none.10.100ms"
    writer = _new_writer(tmp_path, "fixture-gaps-0001", channels=(channel,))
    writer.set_instrument_ids((OPTION_ID,))
    # A numeric jump alone is not evidence of a dropped notification. A
    # predecessor mismatch is fail-closed, but does not prove exact missing
    # IDs because the venue contract does not establish contiguous numbering.
    for change_id, prev_id in ((10, None), (15, None), (21, 20), (21, 21)):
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
    ] == [("GAP_UNKNOWN", None, None), ("GAP_UNKNOWN", None, None)]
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
    writer.append_lifecycle("CONNECTING", continuity_id="continuity-001", connection_id="ws-first")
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
    writer.append_lifecycle("CONNECTING", continuity_id="continuity-002", connection_id="ws-second")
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
    assert (
        boundary
        in _authoritative_view_through(writer.directory, boundary.raw_record_sequence).records
    )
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
    later = market[1]
    before_later = _view_market_records(
        _authoritative_view_through(directory, first.raw_record_sequence)
    )
    after_later = _view_market_records(
        _authoritative_view_through(directory, later.raw_record_sequence)
    )
    assert before_later == (first,)
    assert after_later == (first, later)


@pytest.mark.parametrize(
    ("label", "clock_values"),
    [
        ("equal", [(0, 0, 0), (0, 0, 0)]),
        ("backward", [(10, 10, 10), (5, 5, 5)]),
        ("within-record-regression", [(5, 5, 5), (5, 2, 1)]),
    ],
)
def test_duplicate_and_backward_wall_clocks_preserve_sequence_authority(
    tmp_path: Path,
    label: str,
    clock_values: list[tuple[int, int, int]],
) -> None:
    writer = _new_writer(
        tmp_path, f"clock-{label}-0001", channels=("deribit_price_index.btc_usdc",)
    )
    base = datetime(2026, 9, 27, 13, 0, 0, tzinfo=UTC)
    clocks: list[tuple[datetime, datetime, datetime]] = [
        (
            base + timedelta(seconds=values[0]),
            base + timedelta(seconds=values[1]),
            base + timedelta(seconds=values[2]),
        )
        for values in clock_values
    ]
    _install_market_clock_override(writer, clocks)
    for message_id in (1, 2):
        _append_market(
            writer,
            {
                "method": "subscription",
                "params": {
                    "channel": "deribit_price_index.btc_usdc",
                    "data": {
                        "timestamp": 1780000000000 + message_id,
                        "index_name": "btc_usdc",
                        "price": 60000 + message_id,
                    },
                },
            },
            "deribit_price_index.btc_usdc",
            received_time=base,
        )
    writer.seal()
    verified = verify_raw_session(writer.directory)
    raw_market = tuple(record for record in verified.records if record.record_type == "market_data")
    assert tuple(record.available_to_strategy_time for record in raw_market) == tuple(
        values[2] for values in clocks
    )
    normalized = normalize_session(writer.directory)
    normalized_market = tuple(
        record for record in normalized if record.payload.record_type != "capture_event"
    )
    first, second = normalized_market
    before_second = _view_market_records(
        _authoritative_view_through(writer.directory, first.raw_record_sequence)
    )
    after_second = _view_market_records(
        _authoritative_view_through(writer.directory, second.raw_record_sequence)
    )
    assert tuple(item.raw_record_sequence for item in before_second) == (first.raw_record_sequence,)
    assert tuple(item.raw_record_sequence for item in after_second) == (
        first.raw_record_sequence,
        second.raw_record_sequence,
    )


def test_reconnect_establishes_new_continuity_with_backward_wall_clock(tmp_path: Path) -> None:
    writer = _new_writer(tmp_path, "clock-reconnect-01", channels=("deribit_price_index.btc_usdc",))
    base = datetime(2026, 9, 27, 13, 0, 0, tzinfo=UTC)
    _install_market_clock_override(
        writer,
        [
            (base + timedelta(seconds=10),) * 3,
            (base + timedelta(seconds=5),) * 3,
            (base + timedelta(seconds=6),) * 3,
        ],
    )
    writer.append_lifecycle("CONNECTING", continuity_id="continuity-001", connection_id="ws-first")
    writer.append_lifecycle("CONNECTED", continuity_id="continuity-001", connection_id="ws-first")
    _append_market(
        writer,
        {
            "method": "subscription",
            "params": {
                "channel": "deribit_price_index.btc_usdc",
                "data": {
                    "timestamp": 1780000000000,
                    "index_name": "btc_usdc",
                    "price": 1,
                },
            },
        },
        "deribit_price_index.btc_usdc",
        continuity_id="continuity-001",
        connection_id="ws-first",
        received_time=base - timedelta(days=1),
    )
    writer.append_lifecycle(
        "DISCONNECTED", continuity_id="continuity-001", connection_id="ws-first"
    )
    writer.append_lifecycle(
        "GAP_DETECTED",
        continuity_id="continuity-001",
        connection_id="ws-first",
        gap_class="GAP_UNKNOWN",
    )
    gap_sequence = writer.next_sequence - 1
    writer.append_lifecycle(
        "RECONNECTING", continuity_id="continuity-002", connection_id="ws-second"
    )
    writer.append_lifecycle("CONNECTING", continuity_id="continuity-002", connection_id="ws-second")
    writer.append_lifecycle("CONNECTED", continuity_id="continuity-002", connection_id="ws-second")
    writer.append_lifecycle(
        "RECONNECTED", continuity_id="continuity-002", connection_id="ws-second"
    )
    writer.append_lifecycle(
        "GAP_CLOSED",
        details={
            "gap_record_sequence": gap_sequence,
            "gap_connection_id": "ws-first",
            "resumed_connection_id": "ws-second",
        },
        continuity_id="continuity-002",
        connection_id="ws-second",
    )
    for message_id in (2, 3):
        _append_market(
            writer,
            {
                "method": "subscription",
                "params": {
                    "channel": "deribit_price_index.btc_usdc",
                    "data": {
                        "timestamp": 1780000000000 + message_id,
                        "index_name": "btc_usdc",
                        "price": 60000 + message_id,
                    },
                },
            },
            "deribit_price_index.btc_usdc",
            continuity_id="continuity-002",
            connection_id="ws-second",
            received_time=base - timedelta(days=1),
        )
    writer.seal()
    assert verify_raw_session(writer.directory).capture_manifest.reconnect_count == 1
    normalized = normalize_session(writer.directory)
    market = tuple(record for record in normalized if record.payload.record_type != "capture_event")
    before_sequences = [
        record.raw_record_sequence
        for record in _view_market_records(
            _authoritative_view_through(writer.directory, market[-2].raw_record_sequence)
        )
    ]
    after_sequences = [
        record.raw_record_sequence
        for record in _view_market_records(
            _authoritative_view_through(writer.directory, market[-1].raw_record_sequence)
        )
    ]
    assert before_sequences == [
        market[0].raw_record_sequence,
        market[-2].raw_record_sequence,
    ]
    assert after_sequences == [record.raw_record_sequence for record in market]
    assert all(sequence > gap_sequence for sequence in after_sequences[1:])


def test_rehashed_arrival_sequence_manipulation_is_rejected(tmp_path: Path) -> None:
    directory = _minimal_session(tmp_path, "fixture-seq-rehash-01")

    def mutate(rows: list[dict[str, Any]]) -> None:
        rows[2]["record_sequence"] = rows[1]["record_sequence"]

    _rewrite_chunk(directory, mutate)
    with pytest.raises(CaptureIntegrityError, match="sequence"):
        verify_raw_session(directory)


def _valid_websocket_session(root: Path, session_id: str) -> Path:
    channel = "deribit_price_index.btc_usdc"
    writer = _new_writer(root, session_id, channels=(channel,))
    writer.append_lifecycle("CONNECTING", continuity_id="continuity-001", connection_id="ws-001")
    writer.append_lifecycle("CONNECTED", continuity_id="continuity-001", connection_id="ws-001")
    for message_id in (1, 2):
        _append_market(
            writer,
            {
                "jsonrpc": "2.0",
                "id": message_id,
                "result": {"index_name": "btc_usdc", "index_price": 60000 + message_id},
            },
            channel,
            continuity_id="continuity-001",
            connection_id="ws-001",
        )
    writer.stop()
    writer.seal()
    return writer.directory


def test_manual_rehash_cannot_forge_market_continuity(tmp_path: Path) -> None:
    directory = _valid_websocket_session(tmp_path, "continuity-forge-01")

    def mutate(rows: list[dict[str, Any]]) -> None:
        market_rows = [row for row in rows if row["record_type"] == "market_data"]
        market_rows[-1]["continuity_id"] = "continuity-invented"
        market_rows[-1]["connection_id"] = "ws-invented"

    _rewrite_chunk(directory, mutate)
    with pytest.raises(ContinuityLifecycleViolation, match="CONTINUITY_LIFECYCLE_VIOLATION"):
        verify_raw_session(directory)
    with pytest.raises(ContinuityLifecycleViolation, match="CONTINUITY_LIFECYCLE_VIOLATION"):
        normalize_session(directory)
    now = datetime.now(UTC)
    spec = DatasetSpec(
        dataset_spec_id="forged-continuity-spec",
        venue="DERIBIT",
        product_scope="BTC_LINEAR_USDC_OPTIONS",
        venue_product_scope="DERIBIT_BTC_LINEAR_USDC_OPTIONS",
        instrument_selection_rule="NEAREST_EXPIRY_NEAR_ATM_CALL_PUT_MAX_TWO",
        time_range=TimeRange(start_utc=now - timedelta(days=1), end_utc=now + timedelta(days=1)),
        causal_timestamp_requirements=("available_to_strategy_time",),
        raw_source_classes=("PUBLIC_READ_ONLY_MARKET_DATA",),
        normalization_version_intent="ov1.deribit_btc_usdc_normalizer.v1",
        split_intent="UNASSIGNED_PILOT_ONLY",
        created_at_utc=now,
    )
    with pytest.raises(ContinuityLifecycleViolation, match="CONTINUITY_LIFECYCLE_VIOLATION"):
        materialize_dataset_identity(directory, spec, created_at_utc=now)


def test_writer_rejects_market_before_connection_establishment(tmp_path: Path) -> None:
    writer = _new_writer(tmp_path, "continuity-before-01")
    with pytest.raises(ContinuityLifecycleViolation, match="active connection"):
        writer.append_market_message(
            raw_payload_text='{"method":"subscription","params":{"data":{}}}',
            channel_or_method="deribit_price_index.btc_usdc",
            transport="websocket",
            received_time=datetime.now(UTC),
            continuity_id="continuity-invented",
            connection_id="ws-invented",
        )


def test_writer_rejects_connection_continuity_mismatch_and_reuse(tmp_path: Path) -> None:
    mismatch = _new_writer(tmp_path, "continuity-mismatch-01")
    mismatch.append_lifecycle("CONNECTING", continuity_id="continuity-001", connection_id="ws-001")
    mismatch.append_lifecycle("CONNECTED", continuity_id="continuity-001", connection_id="ws-001")
    with pytest.raises(ContinuityLifecycleViolation, match="active connection"):
        mismatch.append_market_message(
            raw_payload_text='{"method":"subscription","params":{"data":{}}}',
            channel_or_method="deribit_price_index.btc_usdc",
            transport="websocket",
            received_time=datetime.now(UTC),
            continuity_id="continuity-other",
            connection_id="ws-001",
        )

    reuse = _new_writer(tmp_path, "continuity-reuse-0001")
    reuse.append_lifecycle("CONNECTING", continuity_id="continuity-001", connection_id="ws-001")
    reuse.append_lifecycle("CONNECTED", continuity_id="continuity-001", connection_id="ws-001")
    reuse.append_lifecycle("DISCONNECTED", continuity_id="continuity-001", connection_id="ws-001")
    reuse.append_lifecycle(
        "GAP_DETECTED",
        continuity_id="continuity-001",
        connection_id="ws-001",
        gap_class="GAP_UNKNOWN",
    )
    reuse.append_lifecycle("RECONNECTING", continuity_id="continuity-002", connection_id="ws-002")
    reuse.append_lifecycle("CONNECTING", continuity_id="continuity-002", connection_id="ws-002")
    reuse.append_lifecycle("CONNECTED", continuity_id="continuity-002", connection_id="ws-002")
    reuse.append_lifecycle("RECONNECTED", continuity_id="continuity-002", connection_id="ws-002")
    reuse.append_lifecycle("DISCONNECTED", continuity_id="continuity-002", connection_id="ws-002")
    reuse.append_lifecycle(
        "GAP_DETECTED",
        continuity_id="continuity-002",
        connection_id="ws-002",
        gap_class="GAP_UNKNOWN",
    )
    reuse.append_lifecycle("RECONNECTING", continuity_id="continuity-001", connection_id="ws-001")
    with pytest.raises(ContinuityLifecycleViolation, match="reuse"):
        reuse.append_lifecycle("CONNECTING", continuity_id="continuity-001", connection_id="ws-001")


def test_verified_replay_starts_without_a_normal_sequence_zero_cursor(tmp_path: Path) -> None:
    replay = VerifiedReplaySession.from_directory(_full_session(tmp_path))
    assert replay.current_arrival_sequence == 0
    with pytest.raises(NoMarketDataYet, match="NO_MARKET_DATA_YET"):
        replay.authoritative_view()
    first = replay.step()
    assert first is not None and first.raw_record.record_sequence == 1
    view1 = replay.authoritative_view()
    assert view1.arrival_sequence == 1
    assert replay.require_authoritative_view(view1) is view1
    assert view1.prefix_sha256 == sha256_text(
        canonical_json(
            {
                "capture_session_id": view1.capture_session_id,
                "verified_source_identity": view1.verified_source_identity,
                "arrival_sequence": view1.arrival_sequence,
                "causal_contract_version": view1.causal_contract_version,
                "records": [
                    row.model_dump(mode="json", exclude_none=False) for row in view1.records
                ],
            }
        )
    )
    second = replay.step()
    assert second is not None and second.raw_record.record_sequence == 2
    view2 = replay.authoritative_view()
    assert view2.arrival_sequence == 2
    assert view2.records[: len(view1.records)] == view1.records


def test_future_sequence_cutoff_attack_is_inspection_only_and_blocked(tmp_path: Path) -> None:
    directory = _long_index_session(tmp_path)
    replay = VerifiedReplaySession.from_directory(directory)
    assert replay.final_arrival_sequence >= 300
    while replay.current_arrival_sequence < 100:
        assert replay.step() is not None

    view100 = replay.authoritative_view()
    assert view100.arrival_sequence == 100
    assert all(record.raw_record_sequence <= 100 for record in view100.records)
    view100_records = view100.records
    view100_prefix_sha256 = view100.prefix_sha256
    assert not hasattr(replay, "__dict__")
    with pytest.raises(AttributeError):
        replay._position = 300
    with pytest.raises(TypeError):
        replay.authoritative_view(300)  # type: ignore[call-arg]
    assert replay.current_arrival_sequence == 100

    inspection300 = replay.inspect_through(300)
    assert inspection300.authority == "INSPECTION_ONLY"
    assert max(record.raw_record_sequence for record in inspection300.records) <= 300
    with pytest.raises(ReplayCursorValidationError, match="not a minted"):
        replay.require_authoritative_view(cast(AuthoritativeCausalView, inspection300))

    fake_cutoff = type(
        "DecisionCausalCutoffLike",
        (),
        {
            "capture_session_id": replay.capture_session_id,
            "decision_time_utc": datetime(2000, 1, 1, tzinfo=UTC),
            "maximum_arrival_sequence": 300,
        },
    )()
    with pytest.raises(ReplayCursorValidationError, match="not a minted"):
        replay.require_authoritative_view(fake_cutoff)

    from ov1.market import data as market_data

    assert not hasattr(market_data, "DecisionCausalCutoff")
    assert not hasattr(market_data, "records_available_at")
    with pytest.raises(TypeError):
        AuthoritativeCausalView(capture_session_id=replay.capture_session_id)

    while replay.current_arrival_sequence < 300:
        assert replay.step() is not None
    assert replay.require_authoritative_view(view100) is view100
    assert view100.arrival_sequence == 100
    assert view100.prefix_sha256 == view100_prefix_sha256
    assert view100.records == view100_records
    assert all(record.raw_record_sequence <= 100 for record in view100.records)


def test_replay_accumulator_mutation_cannot_expand_authoritative_prefix(tmp_path: Path) -> None:
    replay = VerifiedReplaySession.from_directory(_long_index_session(tmp_path))
    while replay.current_arrival_sequence < 100:
        assert replay.step() is not None

    inspection300 = replay.inspect_through(300)
    future_records = tuple(row for row in inspection300.records if row.raw_record_sequence > 100)
    assert future_records
    assert not hasattr(replay, "_visible_records")
    assert not hasattr(replay, "_normalized_records")
    with pytest.raises(AttributeError):
        replay._visible_records.extend(future_records)  # type: ignore[attr-defined]
    with pytest.raises(AttributeError):
        object.__setattr__(replay, "_visible_records", list(future_records))

    view = replay.authoritative_view()
    accepted = replay.require_authoritative_view(view)
    assert accepted is view
    assert replay.current_arrival_sequence == 100
    assert max(row.raw_record_sequence for row in view.records) <= 100
    assert sum(row.raw_record_sequence > 100 for row in view.records) == 0
    with pytest.raises(ReplayCursorValidationError, match="not a minted"):
        replay.require_authoritative_view(inspection300)  # type: ignore[arg-type]


def test_replay_position_object_mutation_cannot_advance_authority(tmp_path: Path) -> None:
    replay = VerifiedReplaySession.from_directory(_long_index_session(tmp_path))
    while replay.current_arrival_sequence < 100:
        assert replay.step() is not None

    with pytest.raises(AttributeError):
        object.__setattr__(replay, "_position", 300)
    view = replay.authoritative_view()
    assert replay.current_arrival_sequence == 100
    assert view.arrival_sequence == 100
    assert max(row.raw_record_sequence for row in view.records) <= 100
    assert replay.require_authoritative_view(view) is view


def test_combined_replay_instance_mutations_cannot_expose_future_rows(tmp_path: Path) -> None:
    replay = VerifiedReplaySession.from_directory(_long_index_session(tmp_path))
    while replay.current_arrival_sequence < 100:
        assert replay.step() is not None
    future_records = tuple(
        row for row in replay.inspect_through(300).records if row.raw_record_sequence > 100
    )

    with pytest.raises(AttributeError):
        object.__setattr__(replay, "_position", 300)
    with pytest.raises(AttributeError):
        object.__setattr__(replay, "_visible_records", list(future_records))

    view = replay.authoritative_view()
    assert replay.require_authoritative_view(view) is view
    assert replay.current_arrival_sequence == 100
    assert sum(row.raw_record_sequence > 100 for row in view.records) == 0


def test_replay_authority_backend_is_not_exposed_through_module_apis(tmp_path: Path) -> None:
    replay = VerifiedReplaySession.from_directory(_long_index_session(tmp_path))
    while replay.current_arrival_sequence < 100:
        assert replay.step() is not None

    module_attributes = vars(normalize_module)
    forbidden_attributes = {
        "_trusted_replay_states",
        "_authoritative_view_mints",
        "_TrustedReplayState",
        "_AuthoritativeViewMint",
        "_replay_state_lock",
        "_trusted_state_for",
        "_minted_view_for",
        "_build_verified_replay_session_type",
    }
    assert forbidden_attributes.isdisjoint(module_attributes)
    assert all(not isinstance(value, WeakKeyDictionary) for value in module_attributes.values())

    module_callables = {
        name
        for name, value in module_attributes.items()
        if callable(value) and getattr(value, "__module__", None) == normalize_module.__name__
    }
    assert "VerifiedReplaySession" in module_callables
    assert not {
        name
        for name in module_callables
        if any(term in name.lower() for term in ("set_state", "register_state", "replace_state"))
    }
    assert not hasattr(replay, "__dict__")
    for attribute in (
        "_position",
        "current_sequence",
        "consumed_sequence",
        "_visible_records",
        "_normalized_records",
        "state",
        "trusted_state",
    ):
        with pytest.raises(AttributeError):
            object.__getattribute__(replay, attribute)

    assert tuple(inspect.signature(VerifiedReplaySession.step).parameters) == ("self",)
    assert tuple(inspect.signature(VerifiedReplaySession.authoritative_view).parameters) == (
        "self",
    )
    assert tuple(inspect.signature(VerifiedReplaySession.from_directory).parameters) == (
        "directory",
    )

    for registry_name in ("_trusted_replay_states", "_authoritative_view_mints"):
        with pytest.raises(AttributeError):
            registry = getattr(normalize_module, registry_name)
            del registry[replay]
            registry[replay] = object()


def test_replay_authority_cannot_be_replaced_deleted_or_swapped_through_module_api(
    tmp_path: Path,
) -> None:
    directory = _long_index_session(tmp_path)
    replay_a = VerifiedReplaySession.from_directory(directory)
    replay_b = VerifiedReplaySession.from_directory(directory)
    while replay_a.current_arrival_sequence < 100:
        assert replay_a.step() is not None
    while replay_b.current_arrival_sequence < 300:
        assert replay_b.step() is not None

    # The old replacement, delete/reinsert, and state-swap attacks all require
    # a module-visible state registry. No ordinary module API exposes one.
    for name in ("_trusted_replay_states", "_authoritative_view_mints"):
        assert not hasattr(normalize_module, name)
    view_a = replay_a.authoritative_view()
    view_b = replay_b.authoritative_view()
    assert replay_a.require_authoritative_view(view_a) is view_a
    assert replay_b.require_authoritative_view(view_b) is view_b
    with pytest.raises(ReplayCursorValidationError, match="another replay state"):
        replay_a.require_authoritative_view(view_b)
    assert replay_a.current_arrival_sequence == 100
    assert replay_b.current_arrival_sequence == 300
    assert max(row.raw_record_sequence for row in view_a.records) == 100
    assert max(row.raw_record_sequence for row in view_b.records) == 300


def test_direct_trusted_state_mutation_is_unavailable_through_ordinary_api(
    tmp_path: Path,
) -> None:
    replay = VerifiedReplaySession.from_directory(_long_index_session(tmp_path))
    while replay.current_arrival_sequence < 100:
        assert replay.step() is not None

    assert not any(
        name in vars(normalize_module)
        for name in ("_TrustedReplayState", "TrustedReplayState", "trusted_state")
    )
    assert not hasattr(replay, "__dict__")
    for attribute in (
        "_position",
        "current_sequence",
        "consumed_sequence",
        "_visible_records",
        "_normalized_records",
        "state",
        "trusted_state",
    ):
        with pytest.raises(AttributeError):
            object.__setattr__(replay, attribute, 300)

    view = replay.authoritative_view()
    assert view.arrival_sequence == 100
    assert max(row.raw_record_sequence for row in view.records) == 100
    assert replay.require_authoritative_view(view) is view


def test_verified_replay_rejects_subclasses_and_nonexact_backend_receivers(
    tmp_path: Path,
) -> None:
    with pytest.raises(TypeError, match="cannot be subclassed"):

        class EqualHashReplay(VerifiedReplaySession):
            def __eq__(self, other: object) -> bool:
                return isinstance(other, VerifiedReplaySession)

            def __hash__(self) -> int:
                return 1

    with pytest.raises(TypeError, match="cannot be subclassed"):
        types.new_class("DynamicReplay", (VerifiedReplaySession,))

    unrelated_type = type("UnrelatedReplay", (), {})
    missing_session = tmp_path / "must-not-be-read"
    function_attribute = "__func__"
    with pytest.raises(TypeError, match="exact VerifiedReplaySession type"):
        getattr(VerifiedReplaySession.from_directory, function_attribute)(
            unrelated_type, missing_session
        )
    with pytest.raises(TypeError, match="exact VerifiedReplaySession type"):
        getattr(VerifiedReplaySession.from_directory_with_progress, function_attribute)(
            unrelated_type, missing_session, lambda _progress: None
        )

    unregistered: object = object.__new__(unrelated_type)
    for property_name in (
        "capture_session_id",
        "verified_source_identity",
        "current_arrival_sequence",
        "final_arrival_sequence",
    ):
        with pytest.raises(ReplayCursorValidationError, match="exact VerifiedReplaySession"):
            getattr(VerifiedReplaySession, property_name).__get__(unregistered, unrelated_type)

    for method_name in ("step", "authoritative_view", "inspect_through"):
        with pytest.raises(ReplayCursorValidationError, match="exact VerifiedReplaySession"):
            getattr(VerifiedReplaySession, method_name)(unregistered)

    legitimate = VerifiedReplaySession.from_directory(_long_index_session(tmp_path))
    assert legitimate.step() is not None
    view = legitimate.authoritative_view()
    require_view_name = "require_authoritative_view"
    with pytest.raises(ReplayCursorValidationError, match="exact VerifiedReplaySession"):
        getattr(VerifiedReplaySession, require_view_name)(unregistered, view)


def test_exact_replay_type_keeps_identity_hash_and_isolates_base_instances() -> None:
    assert VerifiedReplaySession.__eq__ is object.__eq__
    assert VerifiedReplaySession.__hash__ is object.__hash__

    pilot = (
        Path(__file__).resolve().parents[1]
        / "evidence"
        / "OV1-000D"
        / "public_pilot_r2"
        / "20260927T183157Z-17c143071b"
    )
    replay_a = VerifiedReplaySession.from_directory(pilot)
    replay_b = VerifiedReplaySession.from_directory(pilot)
    assert type(replay_a) is VerifiedReplaySession
    assert type(replay_b) is VerifiedReplaySession

    while replay_a.current_arrival_sequence < 100:
        assert replay_a.step() is not None
    while replay_b.current_arrival_sequence < 300:
        assert replay_b.step() is not None

    view_a = replay_a.authoritative_view()
    view_b = replay_b.authoritative_view()
    assert replay_a.current_arrival_sequence == view_a.arrival_sequence == 100
    assert replay_b.current_arrival_sequence == view_b.arrival_sequence == 300
    assert max(record.raw_record_sequence for record in view_a.records) == 100
    assert max(record.raw_record_sequence for record in view_b.records) == 300
    with pytest.raises(ReplayCursorValidationError, match="another replay state"):
        replay_a.require_authoritative_view(view_b)
    with pytest.raises(ReplayCursorValidationError, match="another replay state"):
        replay_b.require_authoritative_view(view_a)


def test_replay_copy_and_deserialization_do_not_inherit_authority(tmp_path: Path) -> None:
    replay = VerifiedReplaySession.from_directory(_long_index_session(tmp_path))
    while replay.current_arrival_sequence < 100:
        assert replay.step() is not None

    for clone in (copy(replay), deepcopy(replay)):
        with pytest.raises(ReplayCursorValidationError, match="no verified trusted state"):
            _ = clone.current_arrival_sequence

    try:
        restored = pickle.loads(pickle.dumps(replay))
    except (AttributeError, TypeError):
        return
    with pytest.raises(ReplayCursorValidationError, match="no verified trusted state"):
        _ = restored.current_arrival_sequence


def test_replay_outputs_are_detached_from_trusted_records(tmp_path: Path) -> None:
    replay = VerifiedReplaySession.from_directory(_full_session(tmp_path))
    emitted_step = None
    while emitted_step is None or not emitted_step.normalized_records:
        emitted_step = replay.step()
        assert emitted_step is not None
    trusted_position = replay.current_arrival_sequence
    emitted_record = emitted_step.normalized_records[0]
    object.__setattr__(emitted_step.raw_record, "record_sequence", 300)
    object.__setattr__(
        emitted_step.raw_record, "available_to_strategy_time", datetime(2000, 1, 1, tzinfo=UTC)
    )
    object.__setattr__(emitted_record, "raw_record_sequence", 300)

    view = replay.authoritative_view()
    inspection = replay.inspect_through(trusted_position)
    assert view.arrival_sequence == trusted_position
    assert view.records == inspection.records
    assert all(row.raw_record_sequence <= trusted_position for row in view.records)
    assert replay.require_authoritative_view(view) is view

    if view.records:
        causal_raw = view.records[0]._causal_raw_record
        assert causal_raw is not None
        object.__setattr__(causal_raw, "record_sequence", 300)
        reread = view.records[0]
        assert reread._causal_raw_record is not causal_raw
        assert reread._causal_raw_record is not None
        assert reread._causal_raw_record.record_sequence == reread.raw_record_sequence
        assert replay.require_authoritative_view(view) is view

    fresh_view = replay.authoritative_view()
    assert fresh_view.arrival_sequence == trusted_position
    assert replay.require_authoritative_view(fresh_view) is fresh_view


def test_authoritative_prefixes_match_exact_sequential_emissions(tmp_path: Path) -> None:
    directory = _long_index_session(tmp_path)
    replay = VerifiedReplaySession.from_directory(directory)
    assert replay.current_arrival_sequence == 0
    with pytest.raises(NoMarketDataYet, match="NO_MARKET_DATA_YET"):
        replay.authoritative_view()

    expected_sequences = (1, 2, 100, 300)
    views: dict[int, Any] = {}
    for expected_sequence in expected_sequences:
        while replay.current_arrival_sequence < expected_sequence:
            assert replay.step() is not None
        view = replay.authoritative_view()
        inspection = replay.inspect_through(expected_sequence)
        assert view.arrival_sequence == expected_sequence
        assert view.records == inspection.records
        assert replay.require_authoritative_view(view) is view
        views[expected_sequence] = view

    replay_again = VerifiedReplaySession.from_directory(directory)
    for _ in range(300):
        assert replay_again.step() is not None
    assert replay_again.authoritative_view().prefix_sha256 == views[300].prefix_sha256


def test_source_backed_view_sequence_bounds_and_repeatable_reads(tmp_path: Path) -> None:
    replay = VerifiedReplaySession.from_directory(_long_index_session(tmp_path))
    while replay.current_arrival_sequence < 100:
        assert replay.step() is not None
    view = replay.authoritative_view()
    records = view.records
    first = records[0]
    last = records[-1]

    assert len(records) == 100
    assert list(records) == list(records)
    assert records[:10] == records[0:10]
    assert records[:10][-1] == records[9]
    assert records[10:][0] == records[10]
    assert records[::2][0] == records[0]
    assert records[::2][-1] == records[-2]
    assert records[::-1][0] == last
    assert records[::-1][-1] == first
    assert records[10**9 :] == ()
    assert max(row.raw_record_sequence for row in records[: 10**9]) <= 100
    with pytest.raises(IndexError):
        _ = records[100]
    with pytest.raises(IndexError):
        _ = records[-101]
    with pytest.raises(AttributeError):
        object.__setattr__(records, "item_count", 300)

    while replay.current_arrival_sequence < 300:
        assert replay.step() is not None
    assert len(records) == 100
    assert records[-1] == last
    assert replay.require_authoritative_view(view) is view


def test_streaming_prefix_bytes_match_legacy_canonical_oracle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    trade_channel = f"trades.{OPTION_ID}.100ms"
    writer = _new_writer(
        tmp_path,
        "fixture-prefix-bytes-01",
        channels=(trade_channel,),
    )
    _append_market(
        writer,
        {
            "jsonrpc": "2.0",
            "method": "subscription",
            "params": {
                "channel": trade_channel,
                "data": [
                    {
                        "timestamp": 1780000000300,
                        "instrument_name": OPTION_ID,
                        "trade_id": "trade-α",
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
        trade_channel,
        instrument_id=OPTION_ID,
    )
    _append_market(
        writer,
        {"jsonrpc": "2.0", "id": 3, "result": {"ignored": True}},
        "public/test",
    )
    writer.append_lifecycle(
        "PREFIX_SERIALIZATION_TEST",
        details={"nested": {"values": [None, "Δ", 'quote "']}, "escaped": "\\line\n"},
    )
    writer.stop()
    writer.seal()
    normalize_session(writer.directory)
    directory = writer.directory
    replay = VerifiedReplaySession.from_directory(directory)
    steps = []
    while True:
        step = replay.step()
        if step is None:
            break
        steps.append(step)
    assert any(len(step.normalized_records) > 1 for step in steps)
    assert any(not step.normalized_records for step in steps)

    captured: list[bytes] = []
    normalize_namespace = cast(Any, normalize_module)
    real_hashlib = normalize_namespace.hashlib

    class RecordingHash:
        def __init__(self) -> None:
            self._digest = hashlib.sha256()

        def update(self, chunk: bytes) -> None:
            captured.append(chunk)
            self._digest.update(chunk)

        def hexdigest(self) -> str:
            return self._digest.hexdigest()

    class RecordingHashModule:
        @staticmethod
        def sha256() -> RecordingHash:
            return RecordingHash()

    monkeypatch.setattr(normalize_namespace, "hashlib", RecordingHashModule)
    view = replay.authoritative_view()
    streaming_bytes = b"".join(captured)
    oracle_bytes = canonical_json(
        {
            "capture_session_id": view.capture_session_id,
            "verified_source_identity": view.verified_source_identity,
            "arrival_sequence": view.arrival_sequence,
            "causal_contract_version": view.causal_contract_version,
            "records": [row.model_dump(mode="json", exclude_none=False) for row in view.records],
        }
    ).encode("utf-8")
    assert streaming_bytes == oracle_bytes
    assert hashlib.sha256(streaming_bytes).hexdigest() == view.prefix_sha256
    assert normalize_namespace.hashlib is RecordingHashModule
    assert real_hashlib.sha256(streaming_bytes).hexdigest() == view.prefix_sha256


def test_repeated_prefix_digest_cache_is_single_cursor_and_source_bound(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    replay = VerifiedReplaySession.from_directory(_long_index_session(tmp_path))
    while replay.current_arrival_sequence < 100:
        assert replay.step() is not None

    normalize_namespace = cast(Any, normalize_module)
    real_hashlib = normalize_namespace.hashlib
    calls: list[None] = []

    class CountingHashModule:
        @staticmethod
        def sha256() -> Any:
            calls.append(None)
            return real_hashlib.sha256()

    monkeypatch.setattr(normalize_namespace, "hashlib", CountingHashModule)
    first = replay.authoritative_view()
    assert len(calls) == 1
    repeated = replay.authoritative_view()
    assert repeated.prefix_sha256 == first.prefix_sha256
    assert len(calls) == 1

    assert replay.step() is not None
    distinct = replay.authoritative_view()
    assert distinct.arrival_sequence == 101
    assert distinct.prefix_sha256 != first.prefix_sha256
    assert len(calls) == 2


def _legacy_authoritative_prefix_payload(
    *,
    arrival_sequence: int,
    capture_session_id: str,
    source_identity: str,
    records: Iterable[object],
) -> bytes:
    """Keep the pre-optimization prefix byte layout as an independent oracle."""
    return (
        b'{"arrival_sequence":'
        + canonical_json(arrival_sequence).encode("utf-8")
        + b',"capture_session_id":'
        + canonical_json(capture_session_id).encode("utf-8")
        + b',"causal_contract_version":'
        + canonical_json(cast(Any, normalize_module).CAUSAL_ORDERING_CONTRACT_VERSION).encode(
            "utf-8"
        )
        + b',"records":['
        + b",".join(canonical_json(record).encode("utf-8") for record in records)
        + b'],"verified_source_identity":'
        + canonical_json(source_identity).encode("utf-8")
        + b"}"
    )


def test_prepared_prefix_digests_match_canonical_oracle_and_avoid_raw_rescans(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    replay = VerifiedReplaySession.from_directory(_long_index_session(tmp_path))
    cutoffs = (1, 2, 5, 17, 100)
    replay.prepare_authoritative_prefix_digests(cutoffs)

    raw_reads: list[int] = []
    original_read_raw_line = _VerifiedReplaySource.read_raw_line

    def counted_read_raw_line(source: _VerifiedReplaySource, sequence: int) -> bytes:
        raw_reads.append(sequence)
        return original_read_raw_line(source, sequence)

    monkeypatch.setattr(_VerifiedReplaySource, "read_raw_line", counted_read_raw_line)
    observed: dict[int, str] = {}
    normalized_records: list[NormalizedMarketRecord] = []
    while replay.current_arrival_sequence < cutoffs[-1]:
        step = replay.step()
        assert step is not None
        normalized_records.extend(step.normalized_records)
        if replay.current_arrival_sequence in cutoffs:
            view = replay.authoritative_view()
            oracle = _legacy_authoritative_prefix_payload(
                arrival_sequence=view.arrival_sequence,
                capture_session_id=view.capture_session_id,
                source_identity=view.verified_source_identity,
                records=normalized_records,
            )
            observed[view.arrival_sequence] = hashlib.sha256(oracle).hexdigest()
            assert view.prefix_sha256 == observed[view.arrival_sequence]

    assert tuple(observed) == cutoffs
    assert len(raw_reads) == cutoffs[-1]
    assert raw_reads == list(range(1, cutoffs[-1] + 1))


def test_incremental_prefix_serialization_matches_every_frozen_cutoff() -> None:
    session_id = "frozen-cutoff-digest-fixture"
    source_identity = "f" * 64
    record = {"x": 1}
    record_bytes = canonical_json(record).encode("utf-8")
    states = {
        cutoff: hashlib.sha256(
            normalize_module._authoritative_prefix_digest_header(
                arrival_sequence=cutoff,
                capture_session_id=session_id,
            )
        )
        for cutoff in FROZEN_CUTOFFS
    }
    incremental: dict[int, str] = {}
    for position in range(FROZEN_CUTOFFS[-1]):
        for cutoff, digest in states.items():
            if position >= cutoff:
                continue
            if position:
                digest.update(b",")
            digest.update(record_bytes)
            if position + 1 == cutoff:
                digest.update(normalize_module._authoritative_prefix_digest_footer(source_identity))
                incremental[cutoff] = digest.hexdigest()

    rows = [record] * FROZEN_CUTOFFS[-1]
    for cutoff in FROZEN_CUTOFFS:
        canonical = _legacy_authoritative_prefix_payload(
            arrival_sequence=cutoff,
            capture_session_id=session_id,
            source_identity=source_identity,
            records=rows[:cutoff],
        )
        assert incremental[cutoff] == hashlib.sha256(canonical).hexdigest()


def test_prepared_prefix_digests_reject_reconfiguration_after_consumption(
    tmp_path: Path,
) -> None:
    replay = VerifiedReplaySession.from_directory(_long_index_session(tmp_path))
    replay.prepare_authoritative_prefix_digests((1, 2, 5))
    assert replay.step() is not None
    with pytest.raises(ReplayCursorValidationError, match="before replay consumption"):
        replay.prepare_authoritative_prefix_digests((1, 2, 6))


def test_failed_step_does_not_advance_prepared_prefix_digest_state(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    replay = VerifiedReplaySession.from_directory(_long_index_session(tmp_path))
    replay.prepare_authoritative_prefix_digests((1, 2))
    assert replay.step() is not None
    original = _VerifiedReplaySource._read_normalized_step
    failed_once = False

    def invalid_step(
        source: _VerifiedReplaySource,
        raw: RawCaptureRecord,
        *,
        raw_sequence: int,
        normalized_start: int,
        normalized_count: int,
    ) -> tuple[tuple[Any, bytes], ...]:
        nonlocal failed_once
        rows = original(
            source,
            raw,
            raw_sequence=raw_sequence,
            normalized_start=normalized_start,
            normalized_count=normalized_count,
        )
        if raw_sequence == 2 and not failed_once:
            failed_once = True
            invalid: Any = type(
                "InvalidReplayRecord", (), {"available_to_strategy_time": object()}
            )()
            return ((invalid, rows[0][1]),)
        return rows

    monkeypatch.setattr(_VerifiedReplaySource, "_read_normalized_step", invalid_step)
    with pytest.raises(TypeError):
        replay.step()
    monkeypatch.setattr(_VerifiedReplaySource, "_read_normalized_step", original)
    assert replay.step() is not None
    view = replay.authoritative_view()
    expected = _legacy_authoritative_prefix_payload(
        arrival_sequence=view.arrival_sequence,
        capture_session_id=view.capture_session_id,
        source_identity=view.verified_source_identity,
        records=list(view.records),
    )
    assert view.prefix_sha256 == hashlib.sha256(expected).hexdigest()


def test_emitted_record_cannot_mutate_cached_cutoff_raw_record(tmp_path: Path) -> None:
    replay = VerifiedReplaySession.from_directory(_long_index_session(tmp_path))
    step = replay.step()
    assert step is not None and step.normalized_records
    emitted_raw = step.normalized_records[0]._causal_raw_record
    assert emitted_raw is not None
    expected_available_utc = emitted_raw.available_to_strategy_time
    original_view = replay.authoritative_view()
    assert original_view.observed_available_utc == expected_available_utc

    object.__setattr__(emitted_raw, "record_sequence", 500)
    object.__setattr__(emitted_raw, "available_to_strategy_time", datetime(2000, 1, 1, tzinfo=UTC))

    fresh_view = replay.authoritative_view()
    assert fresh_view.arrival_sequence == 1
    assert fresh_view.observed_available_utc == expected_available_utc
    assert fresh_view.prefix_sha256 == original_view.prefix_sha256


@pytest.mark.parametrize("mutation", ["alter", "truncate", "missing"])
def test_authenticated_raw_spool_block_tampering_fails_before_exposure(
    tmp_path: Path, mutation: str
) -> None:
    directory = _full_session(tmp_path, f"fixture-spool-block-{mutation}")
    replay = VerifiedReplaySession.from_directory(directory)
    spool = next((tmp_path / ".ov1-replay-spools").glob("spool-*"))
    block = spool / "raw-block-000000.bin"
    data = block.read_bytes()
    if mutation == "alter":
        block.write_bytes(data[:-1] + bytes([data[-1] ^ 1]))
    elif mutation == "truncate":
        block.write_bytes(data[:-1])
    else:
        block.unlink()
    with pytest.raises(CaptureIntegrityError, match="authentication|cannot read"):
        replay.step()


@pytest.mark.parametrize("mutation", ["alter", "missing"])
def test_authenticated_spool_index_tampering_fails_closed(tmp_path: Path, mutation: str) -> None:
    directory = _full_session(tmp_path, f"fixture-spool-index-{mutation}")
    replay = VerifiedReplaySession.from_directory(directory)
    spool = next((tmp_path / ".ov1-replay-spools").glob("spool-*"))
    page = spool / "raw-index-000000.bin"
    data = page.read_bytes()
    if mutation == "alter":
        page.write_bytes(data[:-1] + bytes([data[-1] ^ 1]))
    else:
        page.unlink()
    with pytest.raises(CaptureIntegrityError, match="authentication|cannot read"):
        replay.step()


def test_swapped_spool_blocks_fail_authentication(tmp_path: Path) -> None:
    builder = ReplaySpoolBuilder(tmp_path / "spool-root", "a" * 64)
    for value in range(4):
        builder.add_raw(bytes([65 + value]) * (3 * 1024 * 1024) + b"\n", 0, 0)
    source = builder.publish(
        capture_session_id="fixture-swapped-blocks",
        source_identity="a" * 64,
        capture_manifest_sha256="b" * 64,
        session_manifest_sha256=None,
        normalized_sha256="c" * 64,
        raw_artifacts=(),
    )
    assert len(source.raw_blocks) >= 2
    first = source.root / source.raw_blocks[0].name
    second = source.root / source.raw_blocks[1].name
    first_data = first.read_bytes()
    second_data = second.read_bytes()
    first.write_bytes(second_data)
    second.write_bytes(first_data)
    with pytest.raises(CaptureIntegrityError, match="failed authentication"):
        source.read_raw_line(1)


def test_swapped_spool_index_pages_fail_authentication(tmp_path: Path) -> None:
    builder = ReplaySpoolBuilder(tmp_path / "spool-root", "e" * 64)
    for sequence in range(4097):
        builder.add_raw(f"{sequence:04d}\n".encode(), 0, 0)
    source = builder.publish(
        capture_session_id="fixture-swapped-index-pages",
        source_identity="e" * 64,
        capture_manifest_sha256="f" * 64,
        session_manifest_sha256=None,
        normalized_sha256="1" * 64,
        raw_artifacts=(),
    )
    assert len(source.raw_pages) == 2
    first = source.root / source.raw_pages[0].name
    second = source.root / source.raw_pages[1].name
    first_data = first.read_bytes()
    second_data = second.read_bytes()
    first.write_bytes(second_data)
    second.write_bytes(first_data)
    with pytest.raises(CaptureIntegrityError, match="failed authentication"):
        source.raw_location(1)


@pytest.mark.parametrize("mutation", ["alter", "truncate", "missing"])
def test_authenticated_normalized_spool_tampering_isolated_by_cache_and_rejected_after_eviction(
    tmp_path: Path, mutation: str
) -> None:
    builder = ReplaySpoolBuilder(tmp_path / "spool-root", "a" * 64)
    builder.add_raw(b"raw\n", 0, 1)
    builder.add_normalized(b'{"value":1}\n', 1, 0)
    source = builder.publish(
        capture_session_id=f"fixture-normalized-tamper-{mutation}",
        source_identity="a" * 64,
        capture_manifest_sha256="b" * 64,
        session_manifest_sha256=None,
        normalized_sha256="c" * 64,
        raw_artifacts=((1, 1, "raw", "d" * 64),),
    )
    original, _, _ = source.read_normalized_line(0, extent=1)
    spool = source.root
    block = spool / "normalized-block-000000.bin"
    data = block.read_bytes()
    if mutation == "alter":
        block.write_bytes(data[:-1] + bytes([data[-1] ^ 1]))
    elif mutation == "truncate":
        block.write_bytes(data[:-1])
    else:
        block.unlink()
    assert source.read_normalized_line(0, extent=1)[0] == original
    source._block_cache.clear()
    with pytest.raises(CaptureIntegrityError, match="authentication|cannot read"):
        source.read_normalized_line(0, extent=1)


def test_interrupted_spool_build_has_no_published_directory(tmp_path: Path) -> None:
    builder = ReplaySpoolBuilder(tmp_path / "spool-root", "d" * 64)
    builder.add_raw(b"incomplete\n", 0, 0)
    builder.leave_incomplete()
    entries = tuple((tmp_path / "spool-root").iterdir())
    assert len(entries) == 1
    assert entries[0].name.startswith(".building-")


@pytest.mark.parametrize("mutation", ["missing", "trailing", "altered-lineage"])
def test_normalized_source_integrity_failures_block_spool_publication(
    tmp_path: Path, mutation: str
) -> None:
    directory = _full_session(tmp_path, f"fixture-normalized-spool-{mutation}")
    normalized = directory / "normalized.jsonl"
    data = normalized.read_bytes()
    if mutation == "missing":
        normalized.unlink()
    elif mutation == "trailing":
        normalized.write_bytes(data + b"{}\n")
    else:
        value = json.loads(data.splitlines()[0])
        value["raw_record_sequence"] += 1
        normalized.write_bytes(
            (canonical_json(value) + "\n").encode("utf-8")
            + b"".join(data.splitlines(keepends=True)[1:])
        )
    with pytest.raises(CaptureIntegrityError):
        VerifiedReplaySession.from_directory(directory)


@pytest.mark.parametrize(
    ("attribute", "replacement"),
    [
        ("_arrival_sequence", 300),
        ("_capture_session_id", "forged-session"),
        ("_verified_source_identity", "forged-source"),
        ("_causal_contract_version", "forged-contract"),
        ("_observed_available_utc", datetime(2000, 1, 1, tzinfo=UTC)),
        ("_effective_cutoff_utc", datetime(2000, 1, 1, tzinfo=UTC)),
        ("_records", ()),
        ("_records", None),
        ("_prefix_sha256", "0" * 64),
    ],
)
def test_authoritative_view_validator_rejects_mutated_mint_fields(
    tmp_path: Path, attribute: str, replacement: Any
) -> None:
    replay = VerifiedReplaySession.from_directory(_full_session(tmp_path))
    assert replay.step() is not None
    view = replay.authoritative_view()
    object.__setattr__(view, attribute, replacement)
    with pytest.raises(ReplayCursorValidationError, match="content or prefix digest"):
        replay.require_authoritative_view(view)


def test_authoritative_view_validator_rejects_mutated_record_content(tmp_path: Path) -> None:
    replay = VerifiedReplaySession.from_directory(_full_session(tmp_path))
    assert replay.step() is not None
    view = replay.authoritative_view()
    assert view.records
    returned = view.records[0]
    object.__setattr__(returned, "raw_record_sequence", 999)
    assert view.records[0].raw_record_sequence != 999
    assert replay.require_authoritative_view(view) is view


def test_authoritative_view_validator_rejects_mutated_causal_gate(tmp_path: Path) -> None:
    replay = VerifiedReplaySession.from_directory(_full_session(tmp_path))
    assert replay.step() is not None
    view = replay.authoritative_view()
    object.__setattr__(view, "_causal_prefix_valid", not view.causal_prefix_valid)
    with pytest.raises(ReplayCursorValidationError, match="content or prefix digest"):
        replay.require_authoritative_view(view)


def test_authoritative_views_are_bound_to_issuing_replay_and_immutable(tmp_path: Path) -> None:
    directory = _full_session(tmp_path, "fixture-view-binding-01")
    replay = VerifiedReplaySession.from_directory(directory)
    assert replay.step() is not None
    view = replay.authoritative_view()

    same_session_replay = VerifiedReplaySession.from_directory(directory)
    with pytest.raises(ReplayCursorValidationError, match="another replay state"):
        same_session_replay.require_authoritative_view(view)

    different_session = VerifiedReplaySession.from_directory(
        _full_session(tmp_path, "fixture-view-binding-02")
    )
    with pytest.raises(ReplayCursorValidationError, match="another replay state"):
        different_session.require_authoritative_view(view)

    with pytest.raises(AttributeError, match="immutable"):
        view._arrival_sequence = 300
    with pytest.raises(TypeError, match="cannot be copied"):
        copy(view)
    with pytest.raises(TypeError, match="cannot be copied"):
        deepcopy(view)
    with pytest.raises(TypeError, match="cannot be serialized"):
        pickle.dumps(view)

    fabricated = object.__new__(AuthoritativeCausalView)
    with pytest.raises(ReplayCursorValidationError, match="not a minted"):
        replay.require_authoritative_view(fabricated)


def test_early_time_future_sequence_has_no_authoritative_query_path(tmp_path: Path) -> None:
    replay = VerifiedReplaySession.from_directory(_long_index_session(tmp_path))
    while replay.current_arrival_sequence < 100:
        assert replay.step() is not None
    early_time = datetime(2000, 1, 1, tzinfo=UTC)
    with pytest.raises(TypeError):
        replay.authoritative_view(decision_time_utc=early_time, maximum_arrival_sequence=300)  # type: ignore[call-arg]
    view = replay.authoritative_view()
    assert view.arrival_sequence == 100
    assert view.observed_available_utc != early_time
    assert all(record.raw_record_sequence <= 100 for record in view.records)


def test_data_replay_cli_reports_only_inspection(tmp_path: Path) -> None:
    directory = _full_session(tmp_path, "fixture-cli-inspection-01")
    output = io.StringIO()
    args = type(
        "ReplayArgs",
        (),
        {
            "data_cmd": "replay",
            "session_dir": str(directory),
            "decision_time": "2000-01-01T00:00:00Z",
            "max_arrival_sequence": 3,
        },
    )()
    with redirect_stdout(output):
        assert run_data_command(args) == 0
    result = json.loads(output.getvalue())
    assert result["result"] == "INSPECTION_ONLY"
    assert result["authority"] == "INSPECTION_ONLY"
    assert result["strategy_evidence"] is False
    assert result["promotion_evidence"] is False
    assert result["decision_time_used_as_filter"] is False
    assert result["arrival_sequence_is_authoritative"] is False
    assert result["inspection_arrival_sequence"] == 3


@pytest.mark.parametrize(
    ("fault", "side"),
    [
        ("missing-bids", "bids"),
        ("missing-asks", "asks"),
        ("null-bids", "bids"),
        ("null-asks", "asks"),
        ("wrong-type-bids", "bids"),
        ("wrong-type-asks", "asks"),
    ],
)
def test_grouped_book_requires_both_explicit_list_sides_and_preserves_raw(
    tmp_path: Path,
    fault: str,
    side: str,
) -> None:
    channel = f"book.{OPTION_ID}.none.10.100ms"
    writer = _new_writer(tmp_path, f"book-fault-{fault}", channels=(channel,))
    data: dict[str, Any] = {
        "timestamp": 1780000000000,
        "instrument_name": OPTION_ID,
        "bids": [[1.2, 0.5]],
        "asks": [[1.4, 0.6]],
        "change_id": 1,
    }
    if fault.startswith("missing-"):
        data.pop(side)
    elif fault.startswith("null-"):
        data[side] = None
    else:
        data[side] = {"unexpected": "object"}
    raw_text = json.dumps(
        {"jsonrpc": "2.0", "method": "subscription", "params": {"channel": channel, "data": data}},
        separators=(",", ":"),
    )
    _append_market(
        writer,
        json.loads(raw_text),
        channel,
        instrument_id=OPTION_ID,
    )
    writer.seal()
    chunk = next(writer.directory.glob("chunk-*.jsonl"))
    raw_chunk_before = chunk.read_bytes()
    raw_record = next(
        item
        for item in verify_raw_session(writer.directory).records
        if item.record_type == "market_data"
    )
    assert raw_record.raw_payload_text == raw_text
    with pytest.raises(NormalizationError, match="grouped order-book"):
        normalize_session(writer.directory)
    assert chunk.read_bytes() == raw_chunk_before
    assert raw_record.raw_payload_text == raw_text
    assert not (writer.directory / "normalized.jsonl").exists()


def test_explicit_empty_book_sides_remain_valid(tmp_path: Path) -> None:
    channel = f"book.{OPTION_ID}.none.10.100ms"
    writer = _new_writer(tmp_path, "book-explicit-empty-01", channels=(channel,))
    _append_market(
        writer,
        {
            "jsonrpc": "2.0",
            "method": "subscription",
            "params": {
                "channel": channel,
                "data": {
                    "timestamp": 1780000000000,
                    "instrument_name": OPTION_ID,
                    "bids": [],
                    "asks": [],
                    "change_id": 1,
                },
            },
        },
        channel,
        instrument_id=OPTION_ID,
    )
    writer.seal()
    normalized = normalize_session(writer.directory)
    book_record = next(
        record for record in normalized if record.payload.record_type == "option_book"
    )
    book = book_record.payload
    assert book.bids == ()
    assert book.asks == ()
    assert book.change_id == 1
    assert book.prev_change_id is None
    assert book_record.event_time == datetime.fromtimestamp(1780000000, UTC)


@pytest.mark.parametrize(
    ("fault", "error_fragment"),
    [
        ("missing-instrument", "matching instrument_name"),
        ("missing-change-id", "integer change_id"),
        ("invalid-timestamp", "timestamp must be a nonnegative integer"),
        ("action-row", "supported Deribit format"),
        ("over-depth", "exceeds configured per-side depth"),
        ("duplicate-price", "duplicate price levels"),
    ],
)
def test_grouped_normalizer_enforces_documented_channel_shape(
    tmp_path: Path,
    fault: str,
    error_fragment: str,
) -> None:
    # These fixtures test the exact grouped payload schema only; they do not
    # assert whether subsequent grouped messages replace or patch book state.
    channel = f"book.{OPTION_ID}.none.10.100ms"
    writer = _new_writer(tmp_path, f"grouped-schema-{fault}", channels=(channel,))
    writer.set_instrument_ids((OPTION_ID,))
    bids: list[list[Any]] = [[1.2, 0.5]]
    data: dict[str, Any] = {
        "timestamp": 1780000000000,
        "instrument_name": OPTION_ID,
        "bids": bids,
        "asks": [[1.4, 0.6]],
        "change_id": 1,
    }
    if fault == "missing-instrument":
        data.pop("instrument_name")
    elif fault == "missing-change-id":
        data.pop("change_id")
    elif fault == "invalid-timestamp":
        data["timestamp"] = "not-an-integer"
    elif fault == "action-row":
        data["bids"] = [["new", 1.2, 0.5]]
    elif fault == "over-depth":
        data["bids"] = [[20 - index, 0.5] for index in range(11)]
    elif fault == "duplicate-price":
        data["bids"] = [[1.2, 0.5], [1.2, 0.25]]
    _append_market(
        writer,
        {"method": "subscription", "params": {"channel": channel, "data": data}},
        channel,
        instrument_id=OPTION_ID,
    )
    writer.seal()

    with pytest.raises(NormalizationError, match=error_fragment):
        normalize_session(writer.directory)


def test_grouped_normalizer_preserves_absent_optional_source_timestamp_as_unknown(
    tmp_path: Path,
) -> None:
    channel = f"book.{OPTION_ID}.none.10.100ms"
    writer = _new_writer(tmp_path, "grouped-timestamp-absent", channels=(channel,))
    writer.set_instrument_ids((OPTION_ID,))
    data: dict[str, Any] = {
        "instrument_name": OPTION_ID,
        "bids": [[1.2, 0.5]],
        "asks": [[1.4, 0.6]],
        "change_id": 1,
    }
    _append_market(
        writer,
        {"method": "subscription", "params": {"channel": channel, "data": data}},
        channel,
        instrument_id=OPTION_ID,
    )
    writer.seal()

    normalized = normalize_session(writer.directory)
    record = next(item for item in normalized if item.payload.record_type == "option_book")
    assert record.event_time is None
    assert record.payload.change_id == 1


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


def test_verified_replay_states_traverse_identically_offline(tmp_path: Path) -> None:
    directory = _full_session(tmp_path, "fixture-replay-state-determinism-01")
    first = VerifiedReplaySession.from_directory(directory)
    second = VerifiedReplaySession.from_directory(directory)
    assert first.verified_source_identity == second.verified_source_identity
    first_steps = []
    second_steps = []
    while True:
        left = first.step()
        right = second.step()
        assert (left is None) == (right is None)
        if left is None or right is None:
            break
        first_steps.append(left)
        second_steps.append(right)
    assert [step.raw_record.record_sequence for step in first_steps] == [
        step.raw_record.record_sequence for step in second_steps
    ]
    assert [step.raw_record for step in first_steps] == [step.raw_record for step in second_steps]
    assert normalized_bytes(
        tuple(record for step in first_steps for record in step.normalized_records)
    ) == normalized_bytes(
        tuple(record for step in second_steps for record in step.normalized_records)
    )
    assert first.current_arrival_sequence == second.current_arrival_sequence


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


def test_legacy_v2_capture_manifest_hash_omits_r1_timing_fields() -> None:
    from ov1.market.data import ArtifactRef, CaptureFinalizationMetadata

    metadata = CaptureFinalizationMetadata(
        target_duration_seconds=60,
        actual_duration_seconds=60.0,
        completion_state="DURATION_COMPLETE",
        stop_reason="DURATION_ELAPSED",
        last_sequence=1,
        gap_record_sequences=(),
        unknown_gap_record_sequences=(),
        gap_sequence_list_complete=True,
    )
    draft = CaptureManifest.model_construct(
        manifest_schema_version="ov1.capture_manifest.v2",
        capture_session_id="legacy-v2-finalization-0001",
        venue="DERIBIT",
        product_scope="BTC_LINEAR_USDC_DERIVATIVES",
        endpoint_class="PRODUCTION_PUBLIC_READ_ONLY",
        source_methods=tuple(sorted(CAPTURE_METHODS)),
        source_channels=(),
        capture_config_hash="a" * 64,
        capture_software_commit="legacy-source-commit",
        raw_schema_version="ov1.raw_capture.v1",
        normalizer_version="ov1.deribit_btc_usdc_normalizer.v2",
        started_at_utc=datetime(2026, 9, 30, tzinfo=UTC),
        ended_at_utc=datetime(2026, 9, 30, 0, 1, tzinfo=UTC),
        sealed_at_utc=datetime(2026, 9, 30, 0, 1, 1, tzinfo=UTC),
        sealed=True,
        raw_artifacts=(
            ArtifactRef(
                artifact_id="chunk-00001",
                file_name="chunk-00001.jsonl",
                sha256="b" * 64,
                record_count=1,
                first_record_sequence=1,
                last_record_sequence=1,
            ),
        ),
        record_count=1,
        market_message_count=0,
        lifecycle_event_count=1,
        normalized_record_count=0,
        normalized_counts_by_type={},
        normalized_artifact_id=None,
        normalized_artifact_sha256=None,
        raw_capture_manifest_sha256=None,
        instrument_ids=(),
        gap_count=0,
        unknown_gap_count=0,
        disconnect_count=0,
        reconnect_count=0,
        time_bounds=None,
        finalization_metadata=metadata,
        manifest_sha256="0" * 64,
    )
    legacy_payload = draft.canonical_payload(include_hash=False)
    finalization_payload = legacy_payload["finalization_metadata"]
    assert isinstance(finalization_payload, dict)
    for field_name in (
        "data_admission_end_at_utc",
        "data_admission_end_elapsed_seconds",
        "data_admission_closed_at_utc",
        "data_admission_closed_elapsed_seconds",
        "process_capture_stop_at_utc",
        "process_capture_stop_elapsed_seconds",
        "data_admission_close_reason",
        "late_market_data_rejections",
    ):
        finalization_payload.pop(field_name, None)
    manifest_hash = sha256_text(canonical_json(legacy_payload))
    legacy_json = canonical_json({**legacy_payload, "manifest_sha256": manifest_hash})

    parsed = CaptureManifest.model_validate_json(legacy_json)

    assert parsed.manifest_sha256 == manifest_hash
    parsed_payload = parsed.canonical_payload(include_hash=False)["finalization_metadata"]
    assert isinstance(parsed_payload, dict)
    assert "late_market_data_rejections" not in parsed_payload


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
    writer.append_lifecycle(
        "CONNECTING", continuity_id="continuity-001", connection_id="ws-test-001"
    )
    writer.append_lifecycle(
        "CONNECTED", continuity_id="continuity-001", connection_id="ws-test-001"
    )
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


def test_route_c_index_only_profile_is_exact_and_resource_bounded() -> None:
    profile = public_capture.build_route_c_index_only_diagnostic_profile(
        duration_seconds=30
    )
    assert profile.channels == ("deribit_price_index.btc_usdc",)
    assert profile.utc_qualification_state == "UNKNOWN_UNVERIFIED_PROVENANCE"
    assert profile.profile_sha256 == profile.profile_sha256
    assert "same-session binding to the sealed manifest digest" in (
        public_capture.route_c_external_utc_evidence_requirements()
    )

    with pytest.raises(ValueError, match="exactly btc_usdc index"):
        public_capture.validate_route_c_index_only_diagnostic_profile(
            replace(profile, channels=(*profile.channels, "platform_state"))
        )
    with pytest.raises(ValueError, match="exactly btc_usdc index"):
        public_capture.validate_route_c_index_only_diagnostic_profile(
            replace(profile, channels=("ticker.BTC_USDC-PERPETUAL.100ms",))
        )
    with pytest.raises(ValueError, match="duration"):
        public_capture.build_route_c_index_only_diagnostic_profile(duration_seconds=121)
    with pytest.raises(ValueError, match="duration"):
        public_capture.build_route_c_index_only_diagnostic_profile(duration_seconds=True)
    with pytest.raises(ValueError, match="byte cap"):
        public_capture.build_route_c_index_only_diagnostic_profile(
            duration_seconds=1,
            max_session_bytes=public_capture.ROUTE_C_INDEX_ONLY_MAX_SESSION_BYTES + 1,
        )
    with pytest.raises(ValueError, match="record cap"):
        public_capture.build_route_c_index_only_diagnostic_profile(
            duration_seconds=1,
            max_records=public_capture.ROUTE_C_INDEX_ONLY_MAX_RECORDS + 1,
        )


def _install_route_c_fake_websocket(
    monkeypatch: pytest.MonkeyPatch,
    *,
    extra_channel: bool = False,
    heartbeat_response: bool = True,
    stop_after_heartbeat: Event | None = None,
    index_notifications: int = 1,
    index_padding_bytes: int = 0,
) -> None:
    index_channel = public_capture.ROUTE_C_INDEX_ONLY_CHANNEL

    class FakeWebSocket:
        def __init__(self) -> None:
            self.frames: list[str] = []

        async def send(self, request_text: str) -> None:
            request = json.loads(request_text)
            if request.get("method") == "public/subscribe":
                self.frames.append(
                    json.dumps(
                        {"jsonrpc": "2.0", "id": 1, "result": request["params"]["channels"]}
                    )
                )
                for _ in range(index_notifications):
                    index_data = {
                        "index_name": "btc_usdc",
                        "price": 65_432.125,
                        "timestamp": 1_792_000_000_000,
                    }
                    if index_padding_bytes:
                        index_data["padding"] = "x" * index_padding_bytes
                    self.frames.append(
                        json.dumps(
                            {
                                "jsonrpc": "2.0",
                                "method": "subscription",
                                "params": {"channel": index_channel, "data": index_data},
                            }
                        )
                    )
                if extra_channel:
                    self.frames.append(
                        json.dumps(
                            {
                                "jsonrpc": "2.0",
                                "method": "subscription",
                                "params": {
                                    "channel": "platform_state",
                                    "data": {"state": "ok"},
                                },
                            }
                        )
                    )
                else:
                    self.frames.append(
                        json.dumps(
                            {
                                "jsonrpc": "2.0",
                                "method": "heartbeat",
                                "params": {"type": "test_request"},
                            }
                        )
                    )
            elif request.get("method") == "public/test" and heartbeat_response:
                self.frames.append(
                    json.dumps({"jsonrpc": "2.0", "id": 2, "result": True})
                )

        async def recv(self) -> str:
            if self.frames:
                frame = self.frames.pop(0)
                if stop_after_heartbeat is not None:
                    response = json.loads(frame)
                    if isinstance(response, dict) and response.get("id") == 2:
                        stop_after_heartbeat.set()
                return frame
            await asyncio.sleep(30)
            raise TimeoutError

    class FakeConnection:
        async def __aenter__(self) -> FakeWebSocket:
            return FakeWebSocket()

        async def __aexit__(self, *_args: object) -> None:
            return None

    monkeypatch.setattr(public_capture, "_commit_id", lambda: "offline-test-commit")
    monkeypatch.setattr(
        public_capture.websockets,
        "connect",
        lambda *_args, **_kwargs: FakeConnection(),
    )


def test_route_c_index_only_diagnostic_seals_hashes_and_replays_offline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install_route_c_fake_websocket(monkeypatch)
    sync_calls: list[int] = []
    real_fsync = os.fsync

    def track_fsync(descriptor: int) -> None:
        sync_calls.append(descriptor)
        real_fsync(descriptor)

    monkeypatch.setattr(os, "fsync", track_fsync)
    profile = public_capture.build_route_c_index_only_diagnostic_profile(duration_seconds=1)
    outcome = asyncio.run(
        public_capture.capture_route_c_index_only_diagnostic_session(
            output_root=tmp_path,
            profile=profile,
        )
    )

    assert outcome.status == "PASS_DIAGNOSTIC"
    assert outcome.session_directory.exists()
    assert outcome.manifest_sha256
    assert sync_calls
    manifest = load_session_manifest(outcome.session_directory)
    verified = verify_raw_session(outcome.session_directory)
    assert verified.records
    assert manifest.manifest_sha256 == outcome.manifest_sha256
    assert manifest.source_channels == (public_capture.ROUTE_C_INDEX_ONLY_CHANNEL,)
    assert manifest.source_methods == ("public/subscribe", "public/test")
    assert len(verified.records) <= profile.max_records
    raw_bytes = sum(path.stat().st_size for path in outcome.session_directory.glob("*.jsonl"))
    assert raw_bytes <= profile.max_session_bytes
    assert all(
        record.channel_or_method == public_capture.ROUTE_C_INDEX_ONLY_CHANNEL
        or record.channel_or_method == "public/subscribe"
        or record.channel_or_method == "public/test"
        or record.channel_or_method.startswith("heartbeat.")
        for record in verified.records
        if record.record_type == "market_data"
    )
    first_replay = normalize_session(
        outcome.session_directory, require_websocket_frame_envelopes=True
    )
    second_replay = normalize_session(
        outcome.session_directory, require_websocket_frame_envelopes=True
    )
    assert normalized_bytes(first_replay) == normalized_bytes(second_replay)
    profile_event = next(
        record
        for record in first_replay
        if getattr(record.payload, "lifecycle_kind", None)
        == "ROUTE_C_INDEX_ONLY_DIAGNOSTIC_PROFILE_SELECTED"
    )
    profile_details = json.loads(profile_event.payload.details_json)
    assert profile_details["utc_qualification_state"] == "UNKNOWN_UNVERIFIED_PROVENANCE"
    assert profile_details["scientific_qualification_claim"] is False


@pytest.mark.parametrize(
    ("extra_channel", "heartbeat_response", "expected_status", "error_fragment"),
    [
        (True, True, "FAIL_DIAGNOSTIC", "unrequested public channel"),
        (False, False, "FAIL_DIAGNOSTIC", "heartbeat test response was not observed"),
    ],
)
def test_route_c_index_only_fails_closed_on_extra_channel_or_heartbeat_gap(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    extra_channel: bool,
    heartbeat_response: bool,
    expected_status: str,
    error_fragment: str,
) -> None:
    _install_route_c_fake_websocket(
        monkeypatch,
        extra_channel=extra_channel,
        heartbeat_response=heartbeat_response,
    )
    profile = public_capture.build_route_c_index_only_diagnostic_profile(duration_seconds=1)
    outcome = asyncio.run(
        public_capture.capture_route_c_index_only_diagnostic_session(
            output_root=tmp_path,
            profile=profile,
        )
    )
    assert outcome.status == expected_status
    assert outcome.error is not None and error_fragment in outcome.error
    assert outcome.manifest_sha256
    assert verify_raw_session(outcome.session_directory).records
    assert (
        load_session_manifest(outcome.session_directory).manifest_sha256
        == outcome.manifest_sha256
    )


def test_route_c_index_only_owner_stop_is_safely_sealed_as_inconclusive(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stop_event = Event()
    _install_route_c_fake_websocket(monkeypatch, stop_after_heartbeat=stop_event)
    profile = public_capture.build_route_c_index_only_diagnostic_profile(duration_seconds=10)
    outcome = asyncio.run(
        public_capture.capture_route_c_index_only_diagnostic_session(
            output_root=tmp_path,
            profile=profile,
            stop_event=stop_event,
        )
    )
    assert outcome.status == "INCONCLUSIVE_DIAGNOSTIC"
    assert outcome.error == "OWNER_STOP_REQUESTED"
    assert outcome.manifest_sha256
    normalize_session(outcome.session_directory, require_websocket_frame_envelopes=True)


@pytest.mark.parametrize(
    ("max_session_bytes", "max_records", "index_notifications", "index_padding_bytes"),
    [
        (public_capture.ROUTE_C_INDEX_ONLY_MIN_SESSION_BYTES, 2_048, 1, 90_000),
        (public_capture.ROUTE_C_INDEX_ONLY_MAX_SESSION_BYTES, 32, 40, 0),
    ],
)
def test_route_c_index_only_resource_caps_fail_closed_and_seal_within_bounds(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    max_session_bytes: int,
    max_records: int,
    index_notifications: int,
    index_padding_bytes: int,
) -> None:
    _install_route_c_fake_websocket(
        monkeypatch,
        index_notifications=index_notifications,
        index_padding_bytes=index_padding_bytes,
    )
    profile = public_capture.build_route_c_index_only_diagnostic_profile(
        duration_seconds=1,
        max_session_bytes=max_session_bytes,
        max_records=max_records,
    )
    outcome = asyncio.run(
        public_capture.capture_route_c_index_only_diagnostic_session(
            output_root=tmp_path,
            profile=profile,
        )
    )

    assert outcome.status != "PASS_DIAGNOSTIC"
    assert outcome.manifest_sha256
    verified = verify_raw_session(outcome.session_directory)
    assert len(verified.records) <= max_records
    raw_bytes = sum(path.stat().st_size for path in outcome.session_directory.glob("*.jsonl"))
    assert raw_bytes <= max_session_bytes
