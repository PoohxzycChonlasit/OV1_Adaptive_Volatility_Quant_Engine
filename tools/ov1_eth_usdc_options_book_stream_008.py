"""One bounded public ETH_USDC option-book stream and normal paper decision."""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import math
import os
import sqlite3
import subprocess
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from decimal import ROUND_CEILING, Decimal
from pathlib import Path
from typing import Any
from uuid import uuid4

REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
if str(REPOSITORY_ROOT) not in sys.path:
    sys.path.insert(0, str(REPOSITORY_ROOT))
sys.path.insert(0, str(REPOSITORY_ROOT / "src"))

from ov1.accounting.paper_ledger import PaperJournal
from ov1.config.settings import Settings
from ov1.execution.eth_usdc_options_paper import (
    EthUsdcPaperSettings,
    standard_fee_policy,
    walk_marketable_depth,
)
from ov1.execution.paper import (
    CONTROLLED_SYNTHETIC_FIXTURE_LABEL,
    REAL_PUBLIC_MARKET_OBSERVATION_LABEL,
)
from ov1.market.deribit.eth_usdc_options import (
    ETH_USDC_EVENT_DRIVEN_PAPER_MISSION_IDS,
    ETH_USDC_OBSERVATION_ONLY_RUNTIME_MISSION_ID,
    ETH_USDC_STREAM_PAPER_MISSION_IDS,
    MAX_BOOK_AGE_MS,
    MAX_INVENTORY_BODY_BYTES,
    MAX_SUPPORTED_EPOCH_MS,
    MAX_TOTAL_BODY_BYTES,
    MIN_SUPPORTED_EPOCH_MS,
    BoundedDeribitPublicRpc,
    EthUsdcInstrument,
    EthUsdcOrderBook,
    EthUsdcPriceLevel,
    FrozenEthUsdcCandidate,
    PublicJsonRpcResponse,
    PublicRequestEvidence,
    freeze_candidate,
    parse_index_price,
    parse_inventory,
    parse_server_time,
    select_candidate,
)
from ov1.market.deribit.eth_usdc_options_stream import (
    ACTIONABILITY_BLOCKED,
    ACTIONABLE_VERIFIED,
    ETH_USDC_INDEX_CHANNEL,
    MAX_INDEX_QUOTE_SKEW_MS,
    MAX_RECEIVED_MESSAGES,
    MAX_SESSION_SECONDS,
    MAX_TOTAL_PAYLOAD_BYTES,
    MISSION_ID,
    OBSERVED_INVALID,
    OBSERVED_UNQUALIFIED,
    BookStreamTranscript,
    ValidatedBookEvent,
    _default_websocket_connect,
    collect_one_public_book_session,
    validate_index_quote_alignment,
)
from ov1.runtime.eth_usdc_options_paper import (
    EthUsdcPublicSnapshot,
    evaluate_validated_stream_event_once,
    evaluate_validated_stream_snapshot_once,
)
from ov1.runtime.store import RuntimeStore
from ov1.runtime.supervisor import (
    CONTROLLED_SYNTHETIC_BOOK_STREAM_RUNTIME,
    PUBLIC_BOOK_STREAM_RUNTIME,
    RuntimeOperationError,
    RuntimeSupervisor,
)

AUTHORIZATION_EXPIRES_AT_UTC = datetime(2026, 11, 6, 0, 0, tzinfo=UTC)
MAX_REST_REQUESTS = 8
REST_TIMEOUT_SECONDS = 10
MISSION_009_ID = "OV1_ETH_USDC_EVENT_DRIVEN_PAPER_GATE_009"
MISSION_010_ID = "OV1_ETH_USDC_EVENT_DRIVEN_PUBLIC_ACCEPTANCE_010"
MISSION_001_ID = "OV1_PROSPECTIVE_CAUSAL_CAPTURE_001"
MISSION_001_NOT_BEFORE_UTC = datetime(2026, 11, 23, 8, 0, tzinfo=UTC)
MISSION_001_AUTHORIZATION_EXPIRES_AT_UTC = datetime(2026, 12, 3, 0, 0, tzinfo=UTC)
MISSION_011_ID = "OV1_ETH_USDC_ACTIVE_CONTRACT_READONLY_PAPER_RUNTIME_SMOKE_001"
MISSION_011_TARGET_NO_TRADE_DECISIONS = 3
MISSION_012_ID = "OV1_ETH_USDC_PUBLIC_EVENT_AGE_AND_CLOCK_TELEMETRY_SMOKE_002"
MISSION_012_TARGET_NO_TRADE_DECISIONS = 1
ACTIVE_RUNTIME_SMOKE_MISSION_IDS = frozenset(
    {MISSION_011_ID, MISSION_012_ID, ETH_USDC_OBSERVATION_ONLY_RUNTIME_MISSION_ID}
)
PROTOCOL_SOURCES = (
    "https://docs.deribit.com/subscriptions/orderbook/bookinstrument_nameinterval",
    "https://docs.deribit.com/articles/notifications",
    "https://docs.deribit.com/articles/market-data-collection-best-practices",
)
MISSION_003_RESERVATION = (
    REPOSITORY_ROOT / "evidence/OV1-001/OV1_ETH_USDC_OPTIONS_PAPER_LIFECYCLE_003/MISSION_RECEIPT.json"
)
SOURCE_FILES = (
    REPOSITORY_ROOT / "src/ov1/market/deribit/eth_usdc_options.py",
    REPOSITORY_ROOT / "src/ov1/market/deribit/eth_usdc_options_stream.py",
    REPOSITORY_ROOT / "src/ov1/runtime/eth_usdc_options_paper.py",
    REPOSITORY_ROOT / "src/ov1/execution/eth_usdc_options_paper.py",
    REPOSITORY_ROOT / "src/ov1/accounting/paper_ledger.py",
    REPOSITORY_ROOT / "src/ov1/execution/paper.py",
    REPOSITORY_ROOT / "src/ov1/runtime/supervisor.py",
    REPOSITORY_ROOT / "src/ov1/runtime/store.py",
    Path(__file__).resolve(),
    REPOSITORY_ROOT / "tools/ov1_eth_usdc_event_driven_paper_gate_009.py",
    REPOSITORY_ROOT / "tools/ov1_eth_usdc_event_driven_public_acceptance_010.py",
)


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(64 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _utc_from_epoch_ms(value: int) -> datetime:
    if type(value) is not int:
        raise ValueError("venue timestamp must be an integer millisecond value")
    seconds, millis = divmod(value, 1_000)
    return datetime.fromtimestamp(seconds, UTC) + timedelta(milliseconds=millis)


def _sqlite_backup(source: Path, destination: Path) -> str:
    if destination.exists():
        raise FileExistsError(destination)
    source_connection = sqlite3.connect(source, timeout=5.0)
    destination_connection = sqlite3.connect(destination, timeout=5.0)
    try:
        source_connection.backup(destination_connection)
        result = destination_connection.execute("PRAGMA integrity_check").fetchone()
        if result != ("ok",):
            raise RuntimeError(f"SQLite backup integrity check failed: {result!r}")
    finally:
        destination_connection.close()
        source_connection.close()
    with destination.open("rb+") as stream:
        stream.flush()
        os.fsync(stream.fileno())
    return _sha256_file(destination)


@dataclass(frozen=True, slots=True)
class PublicRuntimeFrame:
    session_id: str
    instrument_name: str
    frame_kind: str
    change_id: int
    prev_change_id: int | None
    frame_sha256: str
    market_source_identity: str
    venue_timestamp_utc: datetime
    received_at_utc: datetime
    processed_at_utc: datetime
    record_sequence: int
    connection_id: str
    observation_epoch_id: str
    temporal_quality: str
    temporal_quality_reason_code: str | None
    quote_id: str
    decision_reason: str
    decision_source_identity: str
    observation_provenance: str = REAL_PUBLIC_MARKET_OBSERVATION_LABEL

    def project(self, supervisor: RuntimeSupervisor, journal: PaperJournal) -> str:
        return supervisor.observe_public_book_frame(
            journal=journal,
            session_id=self.session_id,
            instrument_name=self.instrument_name,
            frame_kind=self.frame_kind,
            change_id=self.change_id,
            prev_change_id=self.prev_change_id,
            frame_sha256=self.frame_sha256,
            market_source_identity=self.market_source_identity,
            venue_timestamp_utc=self.venue_timestamp_utc,
            received_at_utc=self.received_at_utc,
            processed_at_utc=self.processed_at_utc,
            quote_id=self.quote_id,
            decision_reason=self.decision_reason,
            decision_source_identity=self.decision_source_identity,
            observation_provenance=self.observation_provenance,
            actionability_classification=ACTIONABLE_VERIFIED,
            record_sequence=self.record_sequence,
            connection_id=self.connection_id,
            observation_epoch_id=self.observation_epoch_id,
            reconnect_gap_class=None,
            temporal_quality=self.temporal_quality,
            temporal_quality_reason_code=self.temporal_quality_reason_code,
        )


def _finalize_active_runtime_smoke(
    *,
    supervisor: RuntimeSupervisor,
    runtime_database: Path,
    metadata_identity: str,
    journal: PaperJournal,
    session_id: str,
    settings: EthUsdcPaperSettings,
    evidence_directory: Path,
    last_event_snapshot: EthUsdcPublicSnapshot | None,
    last_runtime_frame: PublicRuntimeFrame | None,
    last_unqualified_observation_args: dict[str, Any] | None = None,
    observation_provenance: str,
) -> dict[str, object]:
    """Stop, restart without reconnecting, deduplicate, latch halt, and snapshot."""
    if observation_provenance not in {
        REAL_PUBLIC_MARKET_OBSERVATION_LABEL,
        CONTROLLED_SYNTHETIC_FIXTURE_LABEL,
    }:
        raise ValueError("runtime smoke observation provenance is unsupported")
    runtime_mode = (
        PUBLIC_BOOK_STREAM_RUNTIME
        if observation_provenance == REAL_PUBLIC_MARKET_OBSERVATION_LABEL
        else CONTROLLED_SYNTHETIC_BOOK_STREAM_RUNTIME
    )
    supervisor.stop()
    stopped_status = supervisor.status()
    restarted = RuntimeSupervisor(
        RuntimeStore(runtime_database),
        settings=Settings.for_no_order_runtime(),
        market_data_source=runtime_mode,
        market_data_source_identity=metadata_identity,
    )
    restart_count = restarted.status().get("restart_count")
    restarted.start()
    restarted_running_status = restarted.status()
    journal_count_before = len(journal.events())
    journal_hash_before = journal.state().last_hash
    observation_duplicate_result: str | None = None
    observation_runtime_event_count_before: int | None = None
    observation_runtime_event_count_after: int | None = None
    if last_unqualified_observation_args is not None:
        runtime_db_uri = f"{runtime_database.resolve().as_uri()}?mode=ro"
        runtime_db = sqlite3.connect(runtime_db_uri, uri=True)
        try:
            runtime_db.execute("PRAGMA query_only = ON")
            count_row = runtime_db.execute("SELECT COUNT(*) FROM runtime_events").fetchone()
            observation_runtime_event_count_before = int(count_row[0]) if count_row else -1
        finally:
            runtime_db.close()
        observation_duplicate_result = restarted.record_unqualified_public_book_observation(
            journal=journal, **last_unqualified_observation_args
        )
        runtime_db = sqlite3.connect(runtime_db_uri, uri=True)
        try:
            runtime_db.execute("PRAGMA query_only = ON")
            count_row = runtime_db.execute("SELECT COUNT(*) FROM runtime_events").fetchone()
            observation_runtime_event_count_after = int(count_row[0]) if count_row else -1
        finally:
            runtime_db.close()
    if last_event_snapshot is not None:
        duplicate_evaluation = evaluate_validated_stream_event_once(
            last_event_snapshot,
            settings=settings,
            journal=journal,
            evidence_directory=evidence_directory / "adapter-evidence",
            mission_id=MISSION_011_ID,
            emergency_stop=settings.entry_emergency_stop,
        )
    else:
        duplicate_evaluation = None
    runtime_duplicate = (
        last_runtime_frame.project(restarted, journal)
        if last_runtime_frame is not None
        else "NOT_AVAILABLE_NO_DECISION_EVENT"
    )
    journal_count_after = len(journal.events())
    journal_hash_after = journal.state().last_hash
    restarted.emergency_stop()
    halted_status = restarted.status()
    restored = RuntimeSupervisor(
        RuntimeStore(runtime_database),
        settings=Settings.for_no_order_runtime(),
        market_data_source=runtime_mode,
        market_data_source_identity=metadata_identity,
    )
    restored_status = restored.status()
    try:
        restored.start()
    except RuntimeOperationError as exc:
        start_blocked = True
        start_block_reason = str(exc)
    else:
        start_blocked = False
        start_block_reason = None
        restored.stop()
    if last_runtime_frame is not None:
        try:
            restored_frame_result = last_runtime_frame.project(restored, journal)
            halt_blocks_frame = False
            halt_block_reason = None
        except RuntimeOperationError as exc:
            restored_frame_result = "REJECTED"
            halt_blocks_frame = True
            halt_block_reason = str(exc)
    elif last_unqualified_observation_args is not None:
        try:
            restored_frame_result = restored.record_unqualified_public_book_observation(
                journal=journal, **last_unqualified_observation_args
            )
            halt_blocks_frame = False
            halt_block_reason = None
        except RuntimeOperationError as exc:
            restored_frame_result = "REJECTED"
            halt_blocks_frame = True
            halt_block_reason = str(exc)
    else:
        restored_frame_result = "NOT_AVAILABLE_NO_VALIDATED_EVENT"
        halt_blocks_frame = False
        halt_block_reason = None

    journal_snapshot_path = evidence_directory / "paper-journal-snapshot.sqlite3"
    safety_snapshot_path = evidence_directory / "runtime-safety-snapshot.sqlite3"
    journal_snapshot_sha256 = _sqlite_backup(journal.path, journal_snapshot_path)
    safety_snapshot_sha256 = _sqlite_backup(runtime_database, safety_snapshot_path)
    journal_snapshot = PaperJournal.read_only_snapshot(journal_snapshot_path)
    paper_state = journal_snapshot.state
    if paper_state is None:
        raise RuntimeError("same-session paper journal snapshot is empty")
    fill_types = {"PAPER_BUY_OPEN", "PAPER_SELL_CLOSE"}
    fill_count = sum(event.event_type in fill_types for event in journal_snapshot.events)
    safety_connection = sqlite3.connect(f"{safety_snapshot_path.resolve().as_uri()}?mode=ro", uri=True)
    try:
        safety_connection.execute("PRAGMA query_only = ON")
        safety_integrity = safety_connection.execute("PRAGMA integrity_check").fetchone()
        safety_row = safety_connection.execute(
            "SELECT payload FROM runtime_snapshot WHERE singleton = 1"
        ).fetchone()
        if safety_row is None:
            raise RuntimeError("runtime safety snapshot has no persisted state")
        safety_payload = json.loads(safety_row[0])
        safety_event_count_row = safety_connection.execute("SELECT COUNT(*) FROM runtime_events").fetchone()
        safety_event_count = int(safety_event_count_row[0]) if safety_event_count_row else -1
    finally:
        safety_connection.close()
    account = {
        "initial_cash_usdc": str(paper_state.initial_cash),
        "final_cash_usdc": str(paper_state.cash_balance),
        "reserved_cash_usdc": str(paper_state.reserved_cash_usdc),
        "position_quantity_eth": str(paper_state.position_quantity),
        "position_cost_basis_usdc": str(paper_state.cost_basis),
        "position_risk_reservation_usdc": str(paper_state.position_risk_reservation_usdc),
        "open_positions_count": int(paper_state.position_quantity != 0),
        "open_orders_count": len(paper_state.open_paper_orders),
        "fees_paid_usdc": str(paper_state.fees_paid),
        "realized_pnl_usdc": str(paper_state.realized_pnl),
        "aggregate_risk_exposure_usdc": str(paper_state.aggregate_risk_exposure_usdc),
        "risk_cap_usdc": str(settings.max_risk_usdc),
        "fill_event_count": fill_count,
        "journal_event_count": len(journal_snapshot.events),
        "journal_last_hash": paper_state.last_hash,
    }
    result = {
        "session_id": session_id,
        "market_data_source": runtime_mode,
        "market_data_provenance": observation_provenance,
        "restart_before_duplicate": {
            "stopped_state": stopped_status.get("state"),
            "recovered_restart_count": restart_count,
            "restarted_state": restarted_running_status.get("state"),
            "new_websocket_session_opened": False,
        },
        "duplicate_protection": {
            "paper_evaluation_status": (
                duplicate_evaluation.status if duplicate_evaluation is not None else "NOT_AVAILABLE"
            ),
            "runtime_projection_status": runtime_duplicate,
            "runtime_observation_replay_status": observation_duplicate_result,
            "runtime_event_count_before_observation_replay": observation_runtime_event_count_before,
            "runtime_event_count_after_observation_replay": observation_runtime_event_count_after,
            "no_new_runtime_event": (
                observation_runtime_event_count_before == observation_runtime_event_count_after
                if observation_runtime_event_count_before is not None
                else None
            ),
            "journal_event_count_before": journal_count_before,
            "journal_event_count_after": journal_count_after,
            "journal_hash_before": journal_hash_before,
            "journal_hash_after": journal_hash_after,
            "no_new_journal_event": journal_count_before == journal_count_after,
        },
        "emergency_stop": {
            "latched_before_restart": halted_status.get("emergency_stop_latched"),
            "restored_latched": restored_status.get("emergency_stop_latched"),
            "restored_state": restored_status.get("state"),
            "start_blocked": start_blocked,
            "start_block_reason": start_block_reason,
            "new_book_frame_blocked": halt_blocks_frame,
            "new_unqualified_observation_blocked": (
                halt_blocks_frame if last_unqualified_observation_args is not None else None
            ),
            "book_frame_block_reason": halt_block_reason,
            "frame_result": restored_frame_result,
        },
        "accounting": account,
        "paper_journal_snapshot": {
            "path": journal_snapshot_path.name,
            "sha256": journal_snapshot_sha256,
            "status": journal_snapshot.status,
        },
        "runtime_safety_snapshot": {
            "path": safety_snapshot_path.name,
            "sha256": safety_snapshot_sha256,
            "integrity_check": safety_integrity[0] if safety_integrity else None,
            "state": safety_payload.get("state"),
            "market_data_source": safety_payload.get("market_data_source"),
            "market_data_status": safety_payload.get("market_data_status"),
            "last_observation_classification": safety_payload.get(
                "last_observation_classification"
            ),
            "last_actionability_classification": safety_payload.get(
                "last_actionability_classification"
            ),
            "last_actionability_reason_code": safety_payload.get(
                "last_actionability_reason_code"
            ),
            "last_book_instrument_name": safety_payload.get("last_book_instrument_name"),
            "last_book_change_id": safety_payload.get("last_book_change_id"),
            "market_data_sample_count": safety_payload.get("market_data_sample_count"),
            "last_model_evaluation_source": safety_payload.get("last_model_evaluation_source"),
            "emergency_stop_latched": safety_payload.get("emergency_stop_latched"),
            "runtime_event_count": safety_event_count,
        },
        "all_checks_pass": bool(
            stopped_status.get("state") == "STOPPED"
            and (
                (
                    last_unqualified_observation_args is not None
                    and observation_duplicate_result == "DUPLICATE_NOOP"
                    and observation_runtime_event_count_before == observation_runtime_event_count_after
                    and duplicate_evaluation is None
                    and runtime_duplicate == "NOT_AVAILABLE_NO_DECISION_EVENT"
                )
                or (
                    last_unqualified_observation_args is None
                    and duplicate_evaluation is not None
                    and duplicate_evaluation.status == "DUPLICATE_NOOP"
                    and runtime_duplicate == "DUPLICATE_NOOP"
                )
            )
            and journal_count_before == journal_count_after
            and journal_hash_before == journal_hash_after
            and halted_status.get("emergency_stop_latched") is True
            and restored_status.get("emergency_stop_latched") is True
            and restored_status.get("state") == "STOPPED"
            and start_blocked
            and halt_blocks_frame
            and safety_integrity == ("ok",)
            and safety_payload.get("state") == "STOPPED"
            and safety_payload.get("market_data_source") == runtime_mode
            and (
                (
                    last_unqualified_observation_args is not None
                    and safety_payload.get("last_observation_classification") == OBSERVED_UNQUALIFIED
                    and safety_payload.get("last_actionability_classification") == ACTIONABILITY_BLOCKED
                    and safety_payload.get("last_actionability_reason_code")
                    == last_unqualified_observation_args.get("reason_code")
                )
                or (
                    last_unqualified_observation_args is None
                    and safety_payload.get("last_model_evaluation_source") == observation_provenance
                )
            )
            and safety_payload.get("emergency_stop_latched") is True
            and account["initial_cash_usdc"] == "100"
            and account["final_cash_usdc"] == "100"
            and account["reserved_cash_usdc"] == "0"
            and account["position_quantity_eth"] == "0"
            and account["position_cost_basis_usdc"] == "0"
            and account["fees_paid_usdc"] == "0"
            and account["realized_pnl_usdc"] == "0"
            and account["aggregate_risk_exposure_usdc"] == "0"
            and account["fill_event_count"] == 0
            and account["open_orders_count"] == 0
        ),
    }
    _write_json(evidence_directory / "runtime-lifecycle-receipt.json", result, exclusive=True)
    return result


def _canonical_json(value: object) -> bytes:
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    ).encode("utf-8")


def _json_bytes(value: object) -> bytes:
    return (json.dumps(value, sort_keys=True, indent=2, ensure_ascii=False, allow_nan=False) + "\n").encode("utf-8")


def _write_json(path: Path, value: object, *, exclusive: bool = False) -> str:
    raw = _json_bytes(value)
    path.parent.mkdir(parents=True, exist_ok=True)
    mode = "xb" if exclusive else "wb"
    with path.open(mode) as stream:
        stream.write(raw)
        stream.flush()
        import os

        os.fsync(stream.fileno())
    return _sha256(raw)


def _write_text(path: Path, value: str, *, exclusive: bool = False) -> str:
    raw = value.encode("utf-8")
    path.parent.mkdir(parents=True, exist_ok=True)
    mode = "xb" if exclusive else "wb"
    with path.open(mode) as stream:
        stream.write(raw)
        stream.flush()
        import os

        os.fsync(stream.fileno())
    return _sha256(raw)


def _append_jsonl(path: Path, value: dict[str, object]) -> str:
    raw = (
        json.dumps(
            value,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
            allow_nan=False,
        )
        + "\n"
    ).encode("utf-8")
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("ab") as stream:
        stream.write(raw)
        stream.flush()
        import os

        os.fsync(stream.fileno())
    return _sha256(raw)


def _git_read(*args: str) -> str:
    result = subprocess.run(
        ["git", *args],
        cwd=REPOSITORY_ROOT,
        check=True,
        capture_output=True,
        text=True,
        timeout=15,
    )
    return result.stdout.strip()


def _parse_utc(value: str) -> datetime:
    if type(value) is not str or not value.endswith("Z"):
        raise ValueError("UTC timestamp must end in Z")
    return datetime.fromisoformat(value[:-1] + "+00:00")


def _epoch_ms(value: datetime) -> Decimal:
    if type(value) is not datetime or value.tzinfo is None or value.utcoffset() != timedelta(0):
        raise ValueError("clock sample timestamp must be aware UTC")
    delta = value - datetime(1970, 1, 1, tzinfo=UTC)
    return Decimal((delta.days * 86_400 + delta.seconds) * 1_000) + Decimal(delta.microseconds) / Decimal(1_000)


def _request_payload(item: PublicRequestEvidence) -> dict[str, object]:
    return {
        "sequence": item.sequence,
        "method": item.method,
        "params": item.params,
        "request_url": item.request_url,
        "http_method": item.http_method,
        "requested_at_utc": item.requested_at_utc,
        "received_at_utc": item.received_at_utc,
        "http_status": item.http_status,
        "body_bytes": item.body_bytes,
        "body_complete": item.complete,
        "body_sha256": item.body_sha256,
        "content_type": item.content_type,
        "content_encoding": item.content_encoding,
        "request_id": item.request_id,
        "request_id_type": item.request_id_type,
        "response_id_json": item.response_id_json,
        "response_id_type": item.response_id_type,
        "response_jsonrpc": item.response_jsonrpc,
        "request_body_bytes": item.request_body_bytes,
        "request_body_sha256": item.request_body_sha256,
        "params_sha256": item.params_sha256,
        "server_us_in": item.server_us_in,
        "server_us_out": item.server_us_out,
        "retry_count": item.retry_count,
        "redirect_followed": item.redirect_followed,
        "error_code": item.error_code,
        "rpc_error_code": item.rpc_error_code,
        "rpc_error_message": item.rpc_error_message,
        "rejection_reason": item.rejection_reason,
        "response_summary_json": item.response_summary_json,
    }


def _instrument_payload(item: EthUsdcInstrument) -> dict[str, object]:
    return {
        "instrument_name": item.instrument_name,
        "instrument_id": item.instrument_id,
        "option_type": item.option_type,
        "strike_usdc_per_eth": str(item.strike_usdc_per_eth),
        "expiry_utc": item.expiry_utc.isoformat(timespec="milliseconds").replace("+00:00", "Z"),
        "base_currency": item.base_currency,
        "quote_currency": item.quote_currency,
        "counter_currency": item.counter_currency,
        "settlement_currency": item.settlement_currency,
        "price_index": item.price_index,
        "instrument_type": item.instrument_type,
        "kind": item.kind,
        "state": item.state,
        "is_active": item.is_active,
        "contract_size_eth_per_contract": str(item.contract_size_eth_per_contract),
        "minimum_quantity_eth": str(item.minimum_quantity_eth),
        "quantity_increment_eth": str(item.quantity_increment_eth),
        "tick_size_usdc_per_eth": str(item.tick_size_usdc_per_eth),
        "tick_steps": [
            {"above_price": str(step.above_price), "tick_size": str(step.tick_size)}
            for step in item.tick_steps
        ],
        "taker_commission": str(item.taker_commission),
    }


def _clock_sample(response: PublicJsonRpcResponse) -> dict[str, object]:
    server_ms = parse_server_time(response.result)
    request = response.request
    requested = _parse_utc(request.requested_at_utc)
    received = _parse_utc(request.received_at_utc or "")
    if received < requested:
        raise ValueError("get_time local receive time precedes request time")
    requested_ms = _epoch_ms(requested)
    received_ms = _epoch_ms(received)
    rtt_ms = received_ms - requested_ms
    midpoint_ms = (requested_ms + received_ms) / Decimal(2)
    offset_ms = Decimal(server_ms) - midpoint_ms
    uncertainty_ms = rtt_ms / Decimal(2) + Decimal(1)
    return {
        "server_time_ms": server_ms,
        "requested_at_utc": request.requested_at_utc,
        "received_at_utc": request.received_at_utc,
        "round_trip_ms": str(rtt_ms),
        "server_minus_local_offset_ms": str(offset_ms),
        "offset_uncertainty_ms": str(uncertainty_ms),
        "response_sha256": request.body_sha256,
    }


def _event_clock_validation(
    before: PublicJsonRpcResponse,
    at_evaluation: PublicJsonRpcResponse,
    event: ValidatedBookEvent,
    *,
    evaluation_at_utc: datetime,
) -> dict[str, object]:
    """Estimate venue time at actual evaluation, with conservative uncertainty."""
    first = _clock_sample(before)
    last = _clock_sample(at_evaluation)
    before_ms = int(first["server_time_ms"])
    after_ms = int(last["server_time_ms"])
    before_offset = Decimal(str(first["server_minus_local_offset_ms"]))
    after_offset = Decimal(str(last["server_minus_local_offset_ms"]))
    first_uncertainty = Decimal(str(first["offset_uncertainty_ms"]))
    last_uncertainty = Decimal(str(last["offset_uncertainty_ms"]))
    drift = abs(after_offset - before_offset)
    drift_tolerance = first_uncertainty + last_uncertainty + Decimal("100")
    received_at = _parse_utc(event.receipt.received_at_utc)
    processed_at = _parse_utc(event.processed_at_utc)
    requested_at = _parse_utc(at_evaluation.request.requested_at_utc)
    response_received_at = _parse_utc(at_evaluation.request.received_at_utc or "")
    processing_utc_delta = processed_at - received_at
    processing_utc_elapsed_ms = (
        Decimal(processing_utc_delta.days * 86_400_000 + processing_utc_delta.seconds * 1_000)
        + Decimal(processing_utc_delta.microseconds) / Decimal(1_000)
    )
    monotonic_processing_clock_valid = (
        type(event.receipt.received_monotonic_ns) is int
        and type(event.processed_monotonic_ns) is int
        and event.receipt.received_monotonic_ns >= 0
        and event.processed_monotonic_ns >= event.receipt.received_monotonic_ns
    )
    processed_latency_ms = (
        Decimal(event.processed_monotonic_ns - event.receipt.received_monotonic_ns)
        / Decimal(1_000_000)
        if monotonic_processing_clock_valid
        else Decimal(0)
    )
    processing_clock_discrepancy_ms = abs(processed_latency_ms - processing_utc_elapsed_ms)
    if (
        evaluation_at_utc.tzinfo is None
        or evaluation_at_utc.utcoffset() != timedelta(0)
        or response_received_at < requested_at
    ):
        raise ValueError("event-time evaluation clock is not aware monotonic UTC")
    before_received_at = _parse_utc(before.request.received_at_utc or "")
    samples_valid = (
        type(before.result) is int
        and type(at_evaluation.result) is int
        and MIN_SUPPORTED_EPOCH_MS <= before_ms <= MAX_SUPPORTED_EPOCH_MS
        and MIN_SUPPORTED_EPOCH_MS <= after_ms <= MAX_SUPPORTED_EPOCH_MS
        and after_ms >= before_ms
        and before_received_at <= received_at <= requested_at <= response_received_at <= evaluation_at_utc
        and received_at <= processed_at <= evaluation_at_utc
        and monotonic_processing_clock_valid
    )
    before_midpoint = (
        _epoch_ms(_parse_utc(before.request.requested_at_utc))
        + _epoch_ms(before_received_at)
    ) / Decimal(2)
    after_midpoint = (_epoch_ms(requested_at) + _epoch_ms(response_received_at)) / Decimal(2)
    received_ms = _epoch_ms(received_at)
    fraction = (
        (received_ms - before_midpoint) / (after_midpoint - before_midpoint)
        if after_midpoint > before_midpoint
        else Decimal(1)
    )
    fraction = max(Decimal(0), min(Decimal(1), fraction))
    receive_offset = before_offset + (after_offset - before_offset) * fraction
    event_latency = received_ms + receive_offset - Decimal(event.receipt.timestamp_ms or 0)
    # Include the 100 ms drift allowance in the event-age uncertainty, so the
    # admission test errs on the stale side of the unchanged 2,000 ms limit.
    # Reconcile the local UTC and monotonic clocks conservatively. A disagreement
    # is treated as extra event-age uncertainty, so it can only make freshness
    # admission stricter under the unchanged 2,000 ms ceiling.
    age_uncertainty = (
        max(first_uncertainty, last_uncertainty)
        + drift
        + Decimal("100")
        + processing_clock_discrepancy_ms
    )
    evaluation_server_time = _epoch_ms(evaluation_at_utc) + after_offset
    server_time_ms = int(evaluation_server_time.to_integral_value(rounding=ROUND_CEILING))
    event_age_ms = server_time_ms - int(event.receipt.timestamp_ms or 0)
    transport_not_future = event_latency >= -age_uncertainty
    clock_valid = (
        samples_valid
        and drift <= drift_tolerance
        and transport_not_future
    )
    freshness_valid = (
        clock_valid
        and event_age_ms >= 0
        and Decimal(event_age_ms) + age_uncertainty <= Decimal(MAX_BOOK_AGE_MS)
    )
    evaluated_latency_ms = (
        _epoch_ms(evaluation_at_utc) - received_ms
    )
    reason = None
    if not samples_valid:
        reason = "CLOCK_SAMPLES_OR_LOCAL_ORDER_INVALID"
    elif drift > drift_tolerance:
        reason = "CLOCK_OFFSET_DRIFT"
    elif not transport_not_future:
        reason = "EVENT_TIMESTAMP_IN_FUTURE"
    elif event_age_ms < 0:
        reason = "EVENT_TIMESTAMP_IN_FUTURE_AT_EVALUATION"
    elif not freshness_valid:
        reason = "EVENT_AGE_EXCEEDS_2000_MS_WITH_UNCERTAINTY"
    return {
        "validation": "PASS" if clock_valid else "FAIL",
        "reason_code": reason,
        "event_instrument_name": event.book.instrument_name,
        "event_change_id": event.book.change_id,
        "event_timestamp_ms": event.receipt.timestamp_ms,
        "event_payload_sha256": event.receipt.payload_sha256,
        "event_received_at_utc": event.receipt.received_at_utc,
        "event_processed_at_utc": event.processed_at_utc,
        "event_channel": event.receipt.channel,
        "event_frame_kind": event.receipt.frame_kind,
        "event_temporal_quality": event.book.temporal_quality,
        "clock_samples": [first, last],
        "server_time_monotonic": after_ms >= before_ms,
        "local_wall_clock_nondecreasing": samples_valid,
        "estimated_offset_drift_ms": str(drift),
        "allowed_offset_drift_ms": str(drift_tolerance),
        "transport_latency_ms": str(event_latency),
        "latency_uncertainty_ms": str(age_uncertainty),
        "event_age_at_evaluation_ms": event_age_ms,
        "event_age_uncertainty_ms": str(age_uncertainty),
        "event_age_with_uncertainty_ms": str(Decimal(event_age_ms) + age_uncertainty),
        "event_processing_latency_ms": str(processed_latency_ms),
        "event_processing_utc_elapsed_ms": str(processing_utc_elapsed_ms),
        "event_processing_clock_discrepancy_ms": str(processing_clock_discrepancy_ms),
        "event_receive_to_evaluation_ms": str(evaluated_latency_ms),
        "evaluation_at_utc": evaluation_at_utc.astimezone(UTC)
        .isoformat(timespec="microseconds")
        .replace("+00:00", "Z"),
        "estimated_server_time_at_evaluation_ms": server_time_ms,
        "freshness_pass": freshness_valid,
    }


def _event_clock_telemetry_without_drift_bound(
    calibration: PublicJsonRpcResponse,
    event: ValidatedBookEvent,
    *,
    callback_dispatch_at_utc: datetime,
    callback_dispatch_monotonic_ns: int,
    gate_checked_at_utc: datetime,
    gate_checked_monotonic_ns: int,
    calibration_timing: dict[str, object] | None,
) -> dict[str, object]:
    """Record conditional event-age estimates while rejecting unknown clock drift."""
    sample = _clock_sample(calibration)
    timestamp_ms = event.receipt.timestamp_ms
    if type(timestamp_ms) is not int:
        raise ValueError("validated event does not contain an integer last-book-change timestamp")
    if (
        callback_dispatch_at_utc.tzinfo is None
        or callback_dispatch_at_utc.utcoffset() != timedelta(0)
        or gate_checked_at_utc.tzinfo is None
        or gate_checked_at_utc.utcoffset() != timedelta(0)
        or type(callback_dispatch_monotonic_ns) is not int
        or type(gate_checked_monotonic_ns) is not int
        or gate_checked_monotonic_ns < callback_dispatch_monotonic_ns
    ):
        raise ValueError("event callback timing is not ordered monotonic UTC")

    received_at = _parse_utc(event.receipt.received_at_utc)
    received_monotonic_ns = event.receipt.received_monotonic_ns
    processed_monotonic_ns = event.processed_monotonic_ns
    if (
        type(received_monotonic_ns) is not int
        or type(processed_monotonic_ns) is not int
        or type(callback_dispatch_monotonic_ns) is not int
        or processed_monotonic_ns < received_monotonic_ns
        or callback_dispatch_monotonic_ns < processed_monotonic_ns
    ):
        raise ValueError("event receive, processing, and callback monotonic timestamps are out of order")

    offset_ms = Decimal(str(sample["server_minus_local_offset_ms"]))
    sample_uncertainty_ms = Decimal(str(sample["offset_uncertainty_ms"]))
    event_age_at_receive = _epoch_ms(received_at) + offset_ms - Decimal(timestamp_ms)
    event_age_at_dispatch = _epoch_ms(callback_dispatch_at_utc) + offset_ms - Decimal(timestamp_ms)
    event_age_at_gate = _epoch_ms(gate_checked_at_utc) + offset_ms - Decimal(timestamp_ms)
    receive_to_processing_ms = Decimal(processed_monotonic_ns - received_monotonic_ns) / Decimal(1_000_000)
    processing_to_dispatch_ms = Decimal(callback_dispatch_monotonic_ns - processed_monotonic_ns) / Decimal(1_000_000)
    receive_to_dispatch_ms = Decimal(callback_dispatch_monotonic_ns - received_monotonic_ns) / Decimal(1_000_000)
    dispatch_to_gate_ms = Decimal(gate_checked_monotonic_ns - callback_dispatch_monotonic_ns) / Decimal(1_000_000)
    gate_utc_elapsed = _epoch_ms(gate_checked_at_utc) - _epoch_ms(callback_dispatch_at_utc)
    local_clock_discrepancy_ms = abs(dispatch_to_gate_ms - gate_utc_elapsed)
    calibration_completed_ns = (
        calibration_timing.get("local_call_completed_monotonic_ns")
        if isinstance(calibration_timing, dict)
        else None
    )
    calibration_age_at_receive_ms = (
        Decimal(received_monotonic_ns - calibration_completed_ns) / Decimal(1_000_000)
        if type(calibration_completed_ns) is int and received_monotonic_ns >= calibration_completed_ns
        else None
    )
    calibration_age_at_dispatch_ms = (
        Decimal(callback_dispatch_monotonic_ns - calibration_completed_ns) / Decimal(1_000_000)
        if type(calibration_completed_ns) is int and callback_dispatch_monotonic_ns >= calibration_completed_ns
        else None
    )
    known_uncertainty_components_ms = sample_uncertainty_ms + local_clock_discrepancy_ms
    return {
        "validation": "INSUFFICIENT",
        "clock_confidence": "INSUFFICIENT",
        "reason_code": "CLOCK_DRIFT_BOUND_UNKNOWN",
        "freshness_pass": False,
        "decision_authorized": False,
        "decision_rejection_reason_code": "CLOCK_DRIFT_BOUND_UNKNOWN",
        "last_book_change_timestamp_ms": timestamp_ms,
        "timestamp_semantics": "LAST_BOOK_CHANGE_NOT_VENUE_SEND_TIME",
        "event_payload_sha256": event.receipt.payload_sha256,
        "prior_calibration_sample": sample,
        "prior_calibration_response_sha256": calibration.request.body_sha256,
        "calibration_age_at_receive_ms": (
            str(calibration_age_at_receive_ms) if calibration_age_at_receive_ms is not None else None
        ),
        "calibration_age_at_callback_dispatch_ms": (
            str(calibration_age_at_dispatch_ms) if calibration_age_at_dispatch_ms is not None else None
        ),
        "estimated_last_book_change_age_at_receive_ms": str(event_age_at_receive),
        "estimated_last_book_change_age_at_callback_dispatch_ms": str(event_age_at_dispatch),
        "estimated_last_book_change_age_at_gate_check_ms": str(event_age_at_gate),
        "sample_measurement_uncertainty_ms": str(sample_uncertainty_ms),
        "local_clock_discrepancy_ms": str(local_clock_discrepancy_ms),
        "known_uncertainty_components_ms": str(known_uncertainty_components_ms),
        "clock_drift_bound_ms": None,
        "full_event_age_uncertainty_ms": None,
        "event_age_with_full_uncertainty_ms": None,
        "freshness_threshold_ms": MAX_BOOK_AGE_MS,
        "local_frame_receive_at_utc": event.receipt.received_at_utc,
        "local_frame_receive_monotonic_ns": received_monotonic_ns,
        "callback_processing_at_utc": event.processed_at_utc,
        "callback_processing_monotonic_ns": processed_monotonic_ns,
        "callback_dispatch_at_utc": callback_dispatch_at_utc.isoformat(timespec="microseconds").replace("+00:00", "Z"),
        "callback_dispatch_monotonic_ns": callback_dispatch_monotonic_ns,
        "gate_checked_at_utc": gate_checked_at_utc.isoformat(timespec="microseconds").replace("+00:00", "Z"),
        "gate_checked_monotonic_ns": gate_checked_monotonic_ns,
        "receive_to_processing_ms": str(receive_to_processing_ms),
        "processing_to_callback_dispatch_ms": str(processing_to_dispatch_ms),
        "receive_to_callback_dispatch_ms": str(receive_to_dispatch_ms),
        "callback_dispatch_to_gate_check_ms": str(dispatch_to_gate_ms),
        "strategy_evaluation_at_utc": None,
        "post_capture_calibration_used_for_admission": False,
    }


def _post_capture_clock_diagnostic(
    before: PublicJsonRpcResponse,
    after: PublicJsonRpcResponse,
    request_timing: list[dict[str, object]],
) -> dict[str, object]:
    """Compare this session's clock samples for diagnostics, never event admission."""
    first = _clock_sample(before)
    last = _clock_sample(after)
    before_offset = Decimal(str(first["server_minus_local_offset_ms"]))
    after_offset = Decimal(str(last["server_minus_local_offset_ms"]))
    before_timing = next(
        (item for item in request_timing if item.get("request_sequence") == before.request.sequence),
        None,
    )
    after_timing = next(
        (item for item in request_timing if item.get("request_sequence") == after.request.sequence),
        None,
    )
    before_completed_ns = (
        before_timing.get("local_call_completed_monotonic_ns") if before_timing else None
    )
    after_completed_ns = (
        after_timing.get("local_call_completed_monotonic_ns") if after_timing else None
    )
    elapsed_ms = (
        Decimal(after_completed_ns - before_completed_ns) / Decimal(1_000_000)
        if type(before_completed_ns) is int
        and type(after_completed_ns) is int
        and after_completed_ns >= before_completed_ns
        else None
    )
    return {
        "clock_confidence": "INSUFFICIENT",
        "reason_code": "CLOCK_DRIFT_BOUND_UNKNOWN",
        "pre_stream_sample": first,
        "post_stream_sample": last,
        "observed_offset_change_ms": str(after_offset - before_offset),
        "absolute_observed_offset_change_ms": str(abs(after_offset - before_offset)),
        "sample_completion_elapsed_ms": str(elapsed_ms) if elapsed_ms is not None else None,
        "clock_drift_bound_ms": None,
        "post_capture_sample_use": "DIAGNOSTIC_ONLY_NOT_USED_FOR_EVENT_ADMISSION",
        "event_admission_authorized_by_this_pair": False,
    }


def _clock_validation(
    before: PublicJsonRpcResponse,
    after: PublicJsonRpcResponse,
    transcript: BookStreamTranscript,
) -> dict[str, object]:
    first = _clock_sample(before)
    last = _clock_sample(after)
    before_ms = int(first["server_time_ms"])
    after_ms = int(last["server_time_ms"])
    before_offset = Decimal(str(first["server_minus_local_offset_ms"]))
    after_offset = Decimal(str(last["server_minus_local_offset_ms"]))
    first_uncertainty = Decimal(str(first["offset_uncertainty_ms"]))
    last_uncertainty = Decimal(str(last["offset_uncertainty_ms"]))
    offset_drift = abs(after_offset - before_offset)
    offset_tolerance = first_uncertainty + last_uncertainty + Decimal("100")
    samples_valid = (
        type(before.result) is int
        and type(after.result) is int
        and MIN_SUPPORTED_EPOCH_MS <= before_ms <= MAX_SUPPORTED_EPOCH_MS
        and MIN_SUPPORTED_EPOCH_MS <= after_ms <= MAX_SUPPORTED_EPOCH_MS
        and after_ms >= before_ms
        and _parse_utc(after.request.requested_at_utc) >= _parse_utc(before.request.received_at_utc or "")
    )
    receive_times = [_parse_utc(frame.received_at_utc) for frame in transcript.frame_receipts]
    local_wall_clock_nondecreasing = all(
        later >= earlier for earlier, later in zip(receive_times, receive_times[1:], strict=False)
    )
    clock_ok = samples_valid and offset_drift <= offset_tolerance and local_wall_clock_nondecreasing
    event_latencies: list[Decimal] = []
    event_time_checks: list[dict[str, object]] = []
    midpoint_before = (
        _epoch_ms(_parse_utc(before.request.requested_at_utc))
        + _epoch_ms(_parse_utc(before.request.received_at_utc or ""))
    ) / Decimal(2)
    midpoint_after = (
        _epoch_ms(_parse_utc(after.request.requested_at_utc))
        + _epoch_ms(_parse_utc(after.request.received_at_utc or ""))
    ) / Decimal(2)
    for frame in transcript.frame_receipts:
        if frame.frame_kind not in {"book_snapshot", "book_change"} or not frame.accepted:
            continue
        local_received_ms = _epoch_ms(_parse_utc(frame.received_at_utc))
        if midpoint_after > midpoint_before:
            fraction = (local_received_ms - midpoint_before) / (midpoint_after - midpoint_before)
            fraction = max(Decimal(0), min(Decimal(1), fraction))
        else:
            fraction = Decimal(0)
        estimated_offset = before_offset + (after_offset - before_offset) * fraction
        latency_ms = local_received_ms + estimated_offset - Decimal(frame.timestamp_ms or 0)
        uncertainty = max(first_uncertainty, last_uncertainty) + offset_drift
        event_latencies.append(latency_ms)
        event_time_checks.append(
            {
                "frame_sequence": frame.sequence,
                "change_id": frame.change_id,
                "event_timestamp_ms": frame.timestamp_ms,
                "estimated_event_to_local_receive_latency_ms": str(latency_ms),
                "latency_uncertainty_ms": str(uncertainty),
                "not_future_within_clock_uncertainty": latency_ms >= -uncertainty,
            }
        )
    all_event_times_valid = bool(event_time_checks) and all(
        item["not_future_within_clock_uncertainty"] is True for item in event_time_checks
    )
    age_ms = (
        after_ms - transcript.final_timestamp_ms
        if transcript.final_timestamp_ms is not None
        else None
    )
    freshness_ok = age_ms is not None and 0 <= age_ms <= MAX_BOOK_AGE_MS
    return {
        "validation": "PASS" if clock_ok and all_event_times_valid else "FAIL",
        "reason_code": None if clock_ok and all_event_times_valid else (
            "CLOCK_SAMPLES_INVALID" if not samples_valid else (
                "CLOCK_OFFSET_DRIFT" if offset_drift > offset_tolerance else (
                    "LOCAL_WALL_CLOCK_REGRESSION" if not local_wall_clock_nondecreasing else "EVENT_TIMESTAMP_FUTURE"
                )
            )
        ),
        "clock_samples": [first, last],
        "server_time_monotonic": after_ms >= before_ms,
        "local_wall_clock_nondecreasing": local_wall_clock_nondecreasing,
        "estimated_offset_drift_ms": str(offset_drift),
        "allowed_offset_drift_ms": str(offset_tolerance),
        "event_time_checks": event_time_checks,
        "event_latency_min_ms": str(min(event_latencies)) if event_latencies else None,
        "event_latency_max_ms": str(max(event_latencies)) if event_latencies else None,
        "event_latency_mean_ms": (
            str(sum(event_latencies, Decimal(0)) / Decimal(len(event_latencies)))
            if event_latencies else None
        ),
        "final_event_age_ms_at_after_get_time": age_ms,
        "freshness_threshold_ms": MAX_BOOK_AGE_MS,
        "freshness_pass": freshness_ok,
    }


def _book_from_transcript(
    transcript: BookStreamTranscript,
    *,
    subscription_requested_at_utc: datetime,
    continuity_state: str,
) -> EthUsdcOrderBook | None:
    state = transcript.final_book
    if state is None:
        return None
    book_frames = [
        item for item in transcript.frame_receipts
        if item.accepted and item.frame_kind in {"book_snapshot", "book_change"}
    ]
    if not book_frames:
        return None
    return EthUsdcOrderBook(
        instrument_name=state.instrument_name,
        state="open",
        venue_timestamp_utc=datetime(1970, 1, 1, tzinfo=UTC) + timedelta(milliseconds=state.timestamp_ms),
        local_requested_at_utc=subscription_requested_at_utc,
        local_received_at_utc=_parse_utc(book_frames[-1].received_at_utc),
        change_id=state.change_id,
        bids=state.bids,
        asks=state.asks,
        source_response_sha256=transcript.transcript_sha256,
        continuity_state=continuity_state,
    )


def _economic_diagnostic(
    *,
    instrument: EthUsdcInstrument,
    book: EthUsdcOrderBook | None,
    index_price: Decimal,
) -> dict[str, object]:
    if book is None:
        return {"status": "UNAVAILABLE_NO_VALID_BOOK"}
    quantity = instrument.minimum_quantity_eth
    result: dict[str, object] = {
        "status": "INDICATIVE_ONLY",
        "minimum_executable_quantity_eth": str(quantity),
        "contract_multiplier_eth_per_contract": str(instrument.contract_size_eth_per_contract),
        "quantity_contracts": str(quantity / instrument.contract_size_eth_per_contract),
        "best_bid_usdc_per_eth": str(book.bids[0].price_usdc_per_eth),
        "best_bid_displayed_depth_eth": str(book.bids[0].amount_eth),
        "best_ask_usdc_per_eth": str(book.asks[0].price_usdc_per_eth),
        "best_ask_displayed_depth_eth": str(book.asks[0].amount_eth),
        "spread_usdc_per_eth": str(book.asks[0].price_usdc_per_eth - book.bids[0].price_usdc_per_eth),
        "continuity_state": book.continuity_state,
    }
    try:
        ask_walk = walk_marketable_depth(book.asks, quantity, side="BUY")
        bid_walk = _walk_best_first(book.bids, quantity)
    except ValueError as exc:
        result.update({"status": "INSUFFICIENT_VISIBLE_DEPTH", "depth_error": str(exc)[:180]})
        return result
    fees = standard_fee_policy(instrument)
    contracts = quantity / instrument.contract_size_eth_per_contract
    entry_fee = fees.fee(
        index_price=index_price,
        quantity_contracts=contracts,
        contract_size_eth_per_contract=instrument.contract_size_eth_per_contract,
        option_premium_usdc_per_eth=ask_walk.average_price_usdc_per_eth,
    )
    exit_fee = fees.fee(
        index_price=index_price,
        quantity_contracts=contracts,
        contract_size_eth_per_contract=instrument.contract_size_eth_per_contract,
        option_premium_usdc_per_eth=bid_walk["average_price"],
    )
    spread_cost = ask_walk.notional_usdc - bid_walk["notional"]
    adverse_ticks = (
        instrument.effective_tick(ask_walk.worst_price_usdc_per_eth)
        + instrument.effective_tick(bid_walk["worst_price"])
    ) * quantity
    round_trip_cost = spread_cost + entry_fee + exit_fee + adverse_ticks
    result.update(
        {
            "entry_premium_usdc": str(ask_walk.notional_usdc),
            "entry_ask_cost_usdc": str(ask_walk.notional_usdc),
            "entry_average_ask_usdc_per_eth": str(ask_walk.average_price_usdc_per_eth),
            "entry_ask_levels_consumed": ask_walk.levels_consumed,
            "exit_bid_proceeds_usdc": str(bid_walk["notional"]),
            "exit_average_bid_usdc_per_eth": str(bid_walk["average_price"]),
            "exit_bid_levels_consumed": bid_walk["levels_consumed"],
            "entry_fee_scenario_usdc": str(entry_fee),
            "exit_fee_scenario_usdc": str(exit_fee),
            "published_fee_schedule_id": fees.schedule_id,
            "published_fee_schedule_version": fees.schedule_version,
            "effective_fee_status": fees.effective_fee_status,
            "indicative_round_trip_spread_cost_usdc": str(spread_cost),
            "one_adverse_tick_each_leg_usdc": str(adverse_ticks),
            "indicative_round_trip_cost_including_two_fees_and_one_tick_each_leg_usdc": str(
                round_trip_cost
            ),
            "round_trip_cost_as_fraction_of_entry_premium": str(
                round_trip_cost / ask_walk.notional_usdc
            ),
            "effective_fee_uncertainty": fees.schedule_effectivity,
        }
    )
    return result


def _walk_best_first(
    levels: tuple[EthUsdcPriceLevel, ...], quantity: Decimal
) -> dict[str, Decimal | int]:
    remaining = quantity
    notional = Decimal(0)
    worst: Decimal | None = None
    consumed = 0
    for level in levels:
        take = min(remaining, level.amount_eth)
        if take <= 0:
            continue
        notional += take * level.price_usdc_per_eth
        remaining -= take
        worst = level.price_usdc_per_eth
        consumed += 1
        if remaining == 0:
            break
    if remaining > 0 or worst is None:
        raise ValueError("INSUFFICIENT_DISPLAYED_DEPTH")
    return {
        "notional": notional,
        "average_price": notional / quantity,
        "worst_price": worst,
        "levels_consumed": consumed,
    }


def _paper_account_payload(journal: PaperJournal) -> dict[str, object]:
    state = journal.state()
    equity = state.cash_balance if state.position_quantity == 0 else None
    return {
        "initial_cash_usdc": str(state.initial_cash),
        "cash_usdc": str(state.cash_balance),
        "position_quantity_eth": str(state.position_quantity),
        "open_positions_count": int(state.position_quantity != 0),
        "entry_cost_basis_usdc": str(state.cost_basis),
        "realized_pnl_usdc": str(state.realized_pnl),
        "unrealized_pnl_usdc": "0" if state.position_quantity == 0 else None,
        "fees_paid_usdc": str(state.fees_paid),
        "reserved_cash_usdc": str(state.reserved_cash_usdc),
        "open_orders_count": len(state.open_paper_orders),
        "position_risk_reservation_usdc": str(state.position_risk_reservation_usdc),
        "aggregate_risk_exposure_usdc": str(state.aggregate_risk_exposure_usdc),
        "equity_usdc": str(equity) if equity is not None else None,
        "drawdown_from_initial_nav_usdc": str(max(state.initial_cash - equity, Decimal(0))) if equity is not None else None,
        "journal_event_count": state.last_sequence,
        "journal_hash": state.last_hash,
        "completed_round_trips": state.completed_round_trips,
    }


def _write_manifest(directory: Path) -> tuple[str, int]:
    entries: list[str] = []
    for path in sorted(item for item in directory.rglob("*") if item.is_file() and item.name != "SHA256SUMS.txt"):
        entries.append(f"{_sha256_file(path)}  {path.relative_to(directory).as_posix()}")
    raw = ("\n".join(entries) + "\n").encode("utf-8") if entries else b""
    path = directory / "SHA256SUMS.txt"
    with path.open("xb") as stream:
        stream.write(raw)
        stream.flush()
        import os

        os.fsync(stream.fileno())
    verified = all(
        _sha256_file(directory / line.split("  ", 1)[1]) == line.split("  ", 1)[0]
        for line in entries
    )
    return _sha256(raw), len(entries) if verified else -len(entries)


def _report(payload: dict[str, object], *, mission_id: str = MISSION_ID) -> str:
    gates = payload["gates"]
    market = payload["market_quality"]
    paper = payload["paper_evaluation"]
    econ = payload["economic_diagnostic"]
    assert isinstance(gates, dict) and isinstance(market, dict)
    assert isinstance(paper, dict) and isinstance(econ, dict)
    risk = paper.get("risk") if isinstance(paper.get("risk"), dict) else {}
    event_clock = market.get("clock_quality") if isinstance(market.get("clock_quality"), dict) else {}
    stressed_risk_load = econ.get("stressed_entry_risk_load_usdc")
    if stressed_risk_load is None:
        stressed_risk_load = risk.get("risk_load_usdc")
    risk_budget = econ.get("risk_budget_usdc")
    if risk_budget is None:
        risk_budget = risk.get("risk_budget_usdc", "5")
    risk_headroom = econ.get("risk_budget_headroom_usdc")
    if risk_headroom is None:
        risk_headroom = risk.get("risk_headroom_usdc")
    maximum_possible_loss = risk.get("maximum_possible_loss_usdc")
    event_latency = event_clock.get("transport_latency_ms")
    event_processing_latency = event_clock.get("event_processing_latency_ms")
    instrument = payload.get("selected_instrument")
    instrument_name = instrument.get("instrument_name") if isinstance(instrument, dict) else "not selected"
    return "\n".join(
        (
            f"# {mission_id}",
            "",
            f"**Disposition:** `{payload['disposition']}`",
            "**Use:** bounded public market-data and paper pipeline diagnostic only; no trading edge or Alpha claim.",
            "",
            "## Gates",
            "",
            f"- WS snapshot: `{gates['WS_SNAPSHOT_VERIFIED']}`",
            f"- WS continuity: `{gates['WS_CONTINUITY_VERIFIED']}`",
            f"- Event-driven gate: `{gates['EVENT_DRIVEN_GATE_VERIFIED']}`",
            f"- Options public cycle: `{gates['OPTIONS_PUBLIC_CYCLE_VERIFIED']}`",
            f"- Paper engine ready: `{gates['PAPER_ENGINE_READY']}`",
            f"- Strategy paper ready: `{gates['STRATEGY_PAPER_READY']}`",
            f"- Alpha validated: `{gates['ALPHA_VALIDATED']}`",
            "",
            "## Selection and stream",
            "",
            f"- Selection rule: `{payload['selection_rule']}`",
            f"- Instrument: `{instrument_name}`",
            f"- Subscription: `{market.get('channel')}`; ack `{market.get('subscription_acknowledged')}`.",
            f"- Snapshot change ID: `{market.get('snapshot_change_id')}`; incremental updates: `{market.get('incremental_update_count')}`; final change ID: `{market.get('final_change_id')}`.",
            f"- Sequence status: `{market.get('sequence_status')}`; stop reason: `{market.get('stop_reason')}`; event age at decision: `{market.get('event_age_at_evaluation_ms')}` ms.",
            f"- Stream payload: `{market.get('received_payload_bytes')}` / `{MAX_TOTAL_PAYLOAD_BYTES}` bytes; messages: `{market.get('received_message_count')}` / `{MAX_RECEIVED_MESSAGES}`; elapsed: `{market.get('elapsed_seconds')}` / `{MAX_SESSION_SECONDS}` seconds.",
            f"- Clock/event timing verdict: `{market.get('clock_validation')}`; transport latency `{event_latency}` ms; receive-to-evaluation `{event_clock.get('event_receive_to_evaluation_ms')}` ms; processing latency `{event_processing_latency}` ms; event-age uncertainty `{market.get('event_age_uncertainty_ms')}` ms.",
            f"- Liveness evidence: `{market.get('stream_liveness')}`; evaluation attempts `{market.get('event_evaluation_count')}`; clock checks `{market.get('event_clock_check_count')}`.",
            "",
            "## Market and paper result",
            "",
            f"- Market quality: `{market.get('verdict')}`; reasons: `{market.get('reason_codes')}`.",
            f"- Contract and depth: multiplier `{econ.get('contract_multiplier_eth_per_contract')}` ETH/contract; minimum size `{econ.get('minimum_executable_quantity_eth')}` ETH; ask `{econ.get('best_ask_usdc_per_eth')}` USDC/ETH with `{econ.get('best_ask_displayed_depth_eth')}` ETH displayed; bid `{econ.get('best_bid_usdc_per_eth')}` USDC/ETH with `{econ.get('best_bid_displayed_depth_eth')}` ETH displayed; minimum-size bid liquidation value `{econ.get('exit_bid_proceeds_usdc')}` USDC.",
            f"- Indicative economics: `{econ.get('status')}`; ask-side premium `{econ.get('entry_premium_usdc')}` USDC; spread cost `{econ.get('indicative_round_trip_spread_cost_usdc')}` USDC; fees `{econ.get('entry_fee_scenario_usdc')}` + `{econ.get('exit_fee_scenario_usdc')}` USDC; adverse execution allowance `{econ.get('one_adverse_tick_each_leg_usdc')}` USDC; immediate round-trip cost `{econ.get('indicative_round_trip_cost_including_two_fees_and_one_tick_each_leg_usdc')}` USDC ({econ.get('round_trip_cost_as_fraction_of_entry_premium')} of premium).",
            f"- Risk screen: maximum possible loss `{maximum_possible_loss}` USDC; stressed entry load `{stressed_risk_load}` USDC; budget `{risk_budget}` USDC; headroom `{risk_headroom}` USDC.",
            f"- Published fee status: `{econ.get('effective_fee_status')}`; effective account fee remains unknown.",
            f"- Paper decision: `{paper.get('decision')}`; reason `{paper.get('reason')}`; paper fill count `{paper.get('paper_fill_count')}`; exchange order attempts `0`.",
            f"- Paper cash/position: `{(payload.get('paper_account') or {}).get('cash_usdc')}` USDC / `{(payload.get('paper_account') or {}).get('position_quantity_eth')}` ETH.",
            "",
            "## Boundaries",
            "",
            "- Event-driven Missions 009 and 010 evaluate each linked update inside the active receive loop after the exact frozen ID, full snapshot, sequence, clock, 2,000 ms event-age, book-state, and displayed-depth checks.",
            "- A sequence pass covers only the frames received during this single connection; it does not prove future availability or venue-wide market completeness.",
            "- Normal strategy mode has no independent signal, so a passing paper evaluation must record NO_TRADE. There are no engineering-probe fills.",
            "- No real order, private API, account, wallet, capital, M033/OOS, Git delivery, or deployment action occurred.",
            f"- Event-timing root cause: `{(payload.get('root_cause_finding') or {}).get('result')}`; finding `{(payload.get('root_cause_finding') or {}).get('mechanism')}`.",
            f"- Mission identity boundary: `{(payload.get('mission_identity_finding') or {}).get('result')}`; finding `{(payload.get('mission_identity_finding') or {}).get('mechanism')}`.",
            f"- Event-to-closeout integration: `{(payload.get('event_pipeline_finding') or {}).get('result')}`; finding `{(payload.get('event_pipeline_finding') or {}).get('mechanism')}`.",
            "",
            f"Evidence directory: `{payload['evidence_directory']}`",
            "",
        )
    )


def run_mission_008(
    output_dir: Path,
    *,
    owner_authorization_confirmed: bool,
    explicit_public_stream_invocation: bool,
    settings: EthUsdcPaperSettings | None = None,
    mission_id: str = MISSION_ID,
    event_driven: bool = False,
    public_rpc_opener_factory: Callable[..., Any] | None = None,
    websocket_connect: Callable[..., Any] | None = None,
) -> dict[str, object]:
    if owner_authorization_confirmed is not True or explicit_public_stream_invocation is not True:
        raise ValueError("exact mission authorization and one-shot invocation are required")
    observation_only_runtime = mission_id == ETH_USDC_OBSERVATION_ONLY_RUNTIME_MISSION_ID
    if (
        mission_id not in ETH_USDC_STREAM_PAPER_MISSION_IDS and not observation_only_runtime
    ) or type(event_driven) is not bool:
        raise ValueError("mission ID or event-driven mode is invalid")
    if observation_only_runtime and event_driven is not True:
        raise ValueError("observation-only runtime requires the existing event callback")
    if not observation_only_runtime and (mission_id in ETH_USDC_EVENT_DRIVEN_PAPER_MISSION_IDS) != event_driven:
        raise ValueError("authorized event-driven mission IDs must use the event-driven collector mode")
    active_runtime_smoke = mission_id in ACTIVE_RUNTIME_SMOKE_MISSION_IDS
    clock_telemetry_only = mission_id == MISSION_012_ID
    if active_runtime_smoke and (
        (public_rpc_opener_factory is None) != (websocket_connect is None)
    ):
        raise ValueError("isolated active-runtime smoke fixtures must inject both public transports")
    started = datetime.now(UTC)
    transport_provenance = (
        "DIRECT_PUBLIC"
        if public_rpc_opener_factory is None and websocket_connect is None
        else "INJECTED_FIXTURE_OR_MIXED"
    )
    observation_provenance = REAL_PUBLIC_MARKET_OBSERVATION_LABEL
    book_runtime_mode = PUBLIC_BOOK_STREAM_RUNTIME
    if transport_provenance != "DIRECT_PUBLIC":
        observation_provenance = CONTROLLED_SYNTHETIC_FIXTURE_LABEL
        if active_runtime_smoke:
            book_runtime_mode = CONTROLLED_SYNTHETIC_BOOK_STREAM_RUNTIME
    authorization_expiry = (
        MISSION_001_AUTHORIZATION_EXPIRES_AT_UTC
        if mission_id == MISSION_001_ID
        else started + timedelta(seconds=MAX_SESSION_SECONDS + MAX_REST_REQUESTS * REST_TIMEOUT_SECONDS)
        if observation_only_runtime
        else started + timedelta(seconds=MAX_SESSION_SECONDS + MAX_REST_REQUESTS * REST_TIMEOUT_SECONDS)
        if clock_telemetry_only
        else started + timedelta(seconds=MAX_SESSION_SECONDS)
        if mission_id == MISSION_011_ID
        else AUTHORIZATION_EXPIRES_AT_UTC
    )
    not_before = MISSION_001_NOT_BEFORE_UTC if mission_id == MISSION_001_ID else None
    if not_before is not None and started < not_before:
        return {
            "mission_id": mission_id,
            "authorization_expires_at_utc": authorization_expiry.isoformat().replace("+00:00", "Z"),
            "not_before_utc": not_before.isoformat().replace("+00:00", "Z"),
            "disposition": "WAITING_FOR_EVENT",
            "network_requests": 0,
            "websocket_sessions": 0,
            "output_directory_created": False,
            "scheduled_execution": False,
        }
    if started >= authorization_expiry:
        raise ValueError("mission authorization expired before execution")
    active_settings = settings or EthUsdcPaperSettings.from_env()
    if (
        active_settings.paper_live_enabled
        or active_settings.probe_enabled
        or active_settings.initial_cash_usdc != Decimal("100")
        or active_settings.max_risk_usdc != Decimal("5")
    ):
        raise ValueError("mission requires live/probe gates off, NAV 100 USDC, and risk cap 5 USDC")
    target = Path(output_dir).expanduser().resolve()
    if target == REPOSITORY_ROOT or REPOSITORY_ROOT in target.parents:
        raise ValueError("mission evidence must be written outside the repository")
    if target.exists():
        raise FileExistsError("mission output directory already exists")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.mkdir()
    session_id = f"runtime-smoke-{uuid4().hex}"
    raw_rest_directory = target / "raw-public-rpc"
    raw_ws_directory = target / "raw-public-frames"
    raw_rest_artifacts: list[dict[str, object]] = []
    request_timing_receipts: list[dict[str, object]] = []
    raw_ws_frame_count = 0

    status_short = (
        _git_read(
            "status",
            "--short",
            "--",
            "tools/ov1_eth_usdc_options_book_stream_008.py",
            "src/ov1/market/deribit/eth_usdc_options.py",
            "tests/test_eth_usdc_event_driven_public_acceptance_010.py",
        )
        if clock_telemetry_only
        else _git_read("status", "--short")
    )
    worktrees = _git_read("worktree", "list", "--porcelain")
    reservation_hash = _sha256_file(MISSION_003_RESERVATION) if MISSION_003_RESERVATION.is_file() else None
    preflight = {
        "mission_id": mission_id,
        "session_id": session_id,
        "market_data_provenance": (
            observation_provenance if active_runtime_smoke else None
        ),
        "experiment_purpose": "ENGINEERING_RUNTIME_ONLY" if active_runtime_smoke else None,
        "transport_provenance": transport_provenance,
        "authorization": (
            "STANDING_OWNER_AUTHORIZATION_CURRENT_MISSION_SCOPE"
            if observation_only_runtime
            else "OWNER_AUTHORIZED_EXACT_MISSION"
        ),
        "authorization_expires_at_utc": authorization_expiry.isoformat().replace("+00:00", "Z"),
        "execution_deadline_basis": (
            "8_PUBLIC_REST_TIMEOUTS_PLUS_120_SECOND_WEBSOCKET_CAP"
            if observation_only_runtime
            else None
        ),
        "execution_started_at_utc": started.isoformat(timespec="microseconds").replace("+00:00", "Z"),
        "repository_root": str(REPOSITORY_ROOT),
        "branch": _git_read("branch", "--show-current"),
        "head": _git_read("rev-parse", "HEAD"),
        "dirty_entry_count": len([line for line in status_short.splitlines() if line]),
        "dirty_status_short": status_short,
        "worktree_count": sum(line.startswith("worktree ") for line in worktrees.splitlines()),
        "worktrees_preserved": True,
        "mission_003_unresolved_reservation_sha256": reservation_hash,
        "settings": {
            "paper_live_enabled": active_settings.paper_live_enabled,
            "engineering_probe_enabled": active_settings.probe_enabled,
            "entry_emergency_stop": active_settings.entry_emergency_stop,
            "raw_market_capture_enabled": active_runtime_smoke,
            "paper_nav_usdc": str(active_settings.initial_cash_usdc),
            "risk_cap_usdc": str(active_settings.max_risk_usdc),
            "autonomous_worker": False,
            "explicit_one_shot_invocation": True,
            "event_driven_paper_gate": event_driven,
        },
        "limits": {
            "public_ws_sessions": 1,
            "ws_max_seconds": MAX_SESSION_SECONDS,
            "ws_max_messages": MAX_RECEIVED_MESSAGES,
            "ws_max_payload_bytes": MAX_TOTAL_PAYLOAD_BYTES,
            "ws_channels": [
                "book.<frozen-instrument>.100ms",
                *([ETH_USDC_INDEX_CHANNEL] if mission_id == MISSION_001_ID else []),
            ],
            "index_quote_max_skew_ms": MAX_INDEX_QUOTE_SKEW_MS if mission_id == MISSION_001_ID else None,
            "rest_max_requests": MAX_REST_REQUESTS,
            "inventory_max_response_bytes": MAX_INVENTORY_BODY_BYTES,
            "rest_max_aggregate_response_bytes": MAX_TOTAL_BODY_BYTES,
            "rest_timeout_seconds": REST_TIMEOUT_SECONDS,
            "redirects": False,
            "automatic_retries": False,
            "paid_spend_usd": "0",
        },
        "preregistration": (
            {
                "instrument_selection_rule": (
                    "ETH_USDC_LINEAR_CALL_NEAREST_105PCT_EARLIEST_1D_7D_V1; use the existing deterministic "
                    "select_candidate function, freeze before instrument detail, and make no manual substitution"
                ),
                "observation_contract": {
                    "purpose": "ENGINEERING_RUNTIME_ONLY",
                    "provenance": "REAL_PUBLIC_MARKET_OBSERVATION for direct public transport",
                    "snapshot": "persist as OBSERVED_UNQUALIFIED / ACTIONABILITY_BLOCKED / SNAPSHOT_PRIMING_ONLY",
                    "incremental_event": "persist as OBSERVED_UNQUALIFIED / ACTIONABILITY_BLOCKED / CLOCK_DRIFT_BOUND_UNKNOWN",
                    "sequence_or_provenance_failure": "OBSERVED_INVALID or fail closed; never promote to valid observation",
                },
                "clock_policy": {
                    "freshness_guard_ms": MAX_BOOK_AGE_MS,
                    "event_clock_calibration_requests": 0,
                    "actionability": "DISABLED",
                    "probabilistic_timing": "RESEARCH_ONLY",
                    "future_calibration_for_past_event": False,
                },
                "public_limits": {
                    "rest_request_cap": MAX_REST_REQUESTS,
                    "websocket_connections": 1,
                    "book_subscriptions": 1,
                    "websocket_max_seconds": MAX_SESSION_SECONDS,
                    "retries": 0,
                    "redirects": 0,
                },
                "paper_policy": {
                    "strategy_mode": "NO_TRADE",
                    "strategy_evaluations": 0,
                    "initial_cash_usdc": "100",
                    "aggregate_risk_cap_usdc": "5",
                    "orders_or_fills_permitted": False,
                },
                "acceptance": {
                    "pass_requires": [
                        "one direct public contiguous book update durably persisted under the observation-only contract",
                        "snapshot remains priming-only",
                        "zero strategy evaluations, paper orders, exchange orders, and fills",
                        "restart, duplicate protection, Emergency Stop, and flat accounting checks pass",
                        "raw frame hashes and same-session evidence manifest verify",
                    ],
                    "verdicts": [
                        "OBSERVATION_ONLY_RUNTIME_PASS",
                        "OBSERVABILITY_INSUFFICIENT",
                        "SOURCE_ACCESS_BLOCKED",
                        "AUTHORIZATION_GATE_BLOCKED",
                        "ENGINEERING_FAIL",
                    ],
                },
            }
            if observation_only_runtime
            else {
                "instrument_selection_rule": (
                    "ETH_USDC_LINEAR_CALL_NEAREST_105PCT_EARLIEST_1D_7D_V1; use the existing deterministic "
                    "select_candidate function, freeze before instrument detail, and make no manual substitution"
                ),
                "observation_duration": {
                    "maximum_websocket_seconds": MAX_SESSION_SECONDS,
                    "stop_condition": "first durable NO_TRADE decision or independent 120-second stream cap",
                },
                "timestamp_definitions": {
                    "venue_event_timestamp": "Deribit last_book_change timestamp; not a venue-send timestamp",
                    "frame_receive": "local UTC and monotonic values captured by the existing book-stream reader",
                    "callback_dispatch": "local UTC and monotonic values captured at callback entry",
                    "gate_check": "local UTC and monotonic values captured before event admission check",
                    "strategy_evaluation": "only set if every event and clock gate passes; otherwise null",
                    "clock_requests": "local UTC and monotonic start/response timing in request receipts",
                },
                "clock_rules": {
                    "freshness_limit_ms": MAX_BOOK_AGE_MS,
                    "event_calibration_requests": 0,
                    "pre_stream_calibration": "conditional age telemetry only; no drift bound is assumed",
                    "post_stream_calibration": "diagnostic only; never authorizes an earlier event",
                    "unknown_clock_drift": "fail closed with CLOCK_DRIFT_BOUND_UNKNOWN",
                    "future_calibration_for_earlier_decisions": False,
                },
                "public_limits": {
                    "rest_request_cap": MAX_REST_REQUESTS,
                    "websocket_connections": 1,
                    "book_subscriptions": 1,
                    "websocket_max_seconds": MAX_SESSION_SECONDS,
                    "retries": 0,
                    "redirects": 0,
                },
                "paper_policy": {
                    "strategy_mode": "NO_TRADE",
                    "initial_cash_usdc": "100",
                    "aggregate_risk_cap_usdc": "5",
                    "orders_or_fills_permitted": False,
                },
                "acceptance_and_verdicts": {
                    "smoke_pass_requires": [
                        "one direct public contiguous event with clock confidence and event age plus uncertainty at most 2000 ms",
                        "one durable NO_TRADE decision and zero fills",
                        "fresh isolated 100 USDC account, zero reserves/positions/orders/fees/realized P&L/risk",
                        "clean shutdown and existing restart/Emergency Stop checks",
                    ],
                    "primary_verdicts": [
                        "ACTIVE_MARKET_RUNTIME_SMOKE_PASS",
                        "MARKET_STATE_STALE",
                        "CLOCK_CONFIDENCE_INSUFFICIENT",
                        "OBSERVABILITY_INSUFFICIENT",
                        "SOURCE_ACCESS_BLOCKED",
                        "ENGINEERING_FAIL",
                    ],
                    "classification_rules": {
                        "source_http_or_websocket_denial": "SOURCE_ACCESS_BLOCKED",
                        "contiguous_event_without_defensible_clock_drift_bound": "CLOCK_CONFIDENCE_INSUFFICIENT",
                        "clock_confidence_passes_but_event_age_exceeds_limit": "MARKET_STATE_STALE",
                        "required_market_observation_missing": "OBSERVABILITY_INSUFFICIENT",
                        "runtime_or_event_handler_defect": "ENGINEERING_FAIL",
                    },
                },
                "evidence_class": observation_provenance,
                "purpose": "ENGINEERING_RUNTIME_ONLY",
                "alpha_cohort_admission": False,
            }
            if clock_telemetry_only
            else None
        ),
        "protocol_sources": list(PROTOCOL_SOURCES),
        "prohibited_actions": {
            "private_api_calls": 0,
            "exchange_order_attempts": 0,
            "wallet_operations": 0,
            "m033_oos_access": False,
            "git_delivery": False,
            "deployment": False,
        },
        "source_code_sha256": {str(path.relative_to(REPOSITORY_ROOT)): _sha256_file(path) for path in SOURCE_FILES},
    }
    _write_json(target / "preflight.json", preflight, exclusive=True)

    capture_raw = active_runtime_smoke
    if public_rpc_opener_factory is None:
        client = BoundedDeribitPublicRpc(
            timeout_seconds=REST_TIMEOUT_SECONDS,
            capture_raw=capture_raw,
            authorization_expires_at_utc=authorization_expiry,
        )
    else:
        client = BoundedDeribitPublicRpc(
            timeout_seconds=REST_TIMEOUT_SECONDS,
            capture_raw=capture_raw,
            authorization_expires_at_utc=authorization_expiry,
            opener_factory=public_rpc_opener_factory,
        )

    def persist_rest_receipts() -> None:
        payload = {
            "mission_id": mission_id,
            "session_id": session_id,
            "request_count": len(client.requests),
            "aggregate_response_body_bytes": client.total_body_bytes,
            "inventory_response_limit_bytes": MAX_INVENTORY_BODY_BYTES,
            "aggregate_response_body_limit_bytes": MAX_TOTAL_BODY_BYTES,
            "request_limit": MAX_REST_REQUESTS,
            "requests": [_request_payload(item) for item in client.requests],
            "local_request_timing": list(request_timing_receipts),
            "raw_response_artifacts": raw_rest_artifacts,
        }
        path = target / "rest-request-receipts.json"
        temp = path.with_suffix(".tmp")
        _write_json(temp, payload)
        temp.replace(path)

    def post(method: str, params: dict[str, object]) -> PublicJsonRpcResponse:
        if len(client.requests) >= MAX_REST_REQUESTS:
            raise RuntimeError("mission REST request cap reached")
        call_started_at_utc = datetime.now(UTC)
        call_started_monotonic_ns = time.perf_counter_ns()
        request_count_before = len(client.requests)
        response: PublicJsonRpcResponse | None = None
        try:
            response = client.post(method, params)
            if response.raw_body is not None:
                raw_rest_directory.mkdir(exist_ok=True)
                digest = _sha256(response.raw_body)
                relative_path = Path("raw-public-rpc") / (
                    f"response-{response.request.sequence:03d}-{digest}.bin"
                )
                raw_path = target / relative_path
                with raw_path.open("xb") as stream:
                    stream.write(response.raw_body)
                    stream.flush()
                    os.fsync(stream.fileno())
                raw_rest_artifacts.append(
                    {
                        "session_id": session_id,
                        "request_sequence": response.request.sequence,
                        "method": method,
                        "http_status": response.request.http_status,
                        "path": relative_path.as_posix(),
                        "sha256": digest,
                        "payload_bytes": len(response.raw_body),
                    }
                )
            return response
        finally:
            call_completed_at_utc = datetime.now(UTC)
            call_completed_monotonic_ns = time.perf_counter_ns()
            request_evidence = (
                response.request
                if response is not None
                else client.requests[-1]
                if len(client.requests) > request_count_before
                else None
            )
            request_timing_receipts.append(
                {
                    "request_sequence": request_evidence.sequence if request_evidence is not None else None,
                    "method": method,
                    "request_url": request_evidence.request_url if request_evidence is not None else None,
                    "http_status": request_evidence.http_status if request_evidence is not None else None,
                    "local_call_started_at_utc": call_started_at_utc.isoformat(timespec="microseconds").replace("+00:00", "Z"),
                    "local_call_started_monotonic_ns": call_started_monotonic_ns,
                    "local_call_completed_at_utc": call_completed_at_utc.isoformat(timespec="microseconds").replace("+00:00", "Z"),
                    "local_call_completed_monotonic_ns": call_completed_monotonic_ns,
                    "response_sha256": request_evidence.body_sha256 if request_evidence is not None else None,
                }
            )
            persist_rest_receipts()

    candidate: FrozenEthUsdcCandidate | None = None
    instrument: EthUsdcInstrument | None = None
    transcript: BookStreamTranscript | None = None
    quality: dict[str, object] = {"verdict": "NOT_RUN", "reason_codes": ["NOT_STARTED"]}
    paper_payload: dict[str, object] = {"decision": "NOT_RUN", "reason": "QUALITY_GATE_NOT_PASSED", "paper_fill_count": 0}
    account_payload: dict[str, object] | None = None
    economic: dict[str, object] = {"status": "UNAVAILABLE_NO_VALID_BOOK"}
    snapshot_evidence: dict[str, object] | None = None
    causal_observation_hash: str | None = None
    source_identity: str | None = None
    selection_cutoff_ms: int | None = None
    index_price: Decimal | None = None
    selection_time_response: PublicJsonRpcResponse | None = None
    clock_before: PublicJsonRpcResponse | None = None
    clock_after: PublicJsonRpcResponse | None = None
    clock_calibration_diagnostic: dict[str, object] | None = None
    subscription_requested_at: datetime | None = None
    paper_journal: PaperJournal | None = None
    event_evaluation_payload: dict[str, object] | None = None
    event_clock_quality: dict[str, object] | None = None
    event_snapshot: EthUsdcPublicSnapshot | None = None
    event_clock_response: PublicJsonRpcResponse | None = None
    event_receipts_path = target / "stream-event-evaluations.jsonl"
    event_attempt_count = 0
    event_clock_check_count = 0
    event_callback_count = 0
    clock_confidence_rejection_count = 0
    event_decision_count = 0
    event_last_record: dict[str, object] | None = None
    runtime_supervisor: RuntimeSupervisor | None = None
    runtime_database_path = target / "runtime-safety.sqlite3"
    metadata_identity_sha256: str | None = None
    last_public_runtime_frame: PublicRuntimeFrame | None = None
    last_unqualified_observation_args: dict[str, Any] | None = None
    runtime_observation_persisted_count = 0
    runtime_lifecycle_receipt: dict[str, object] | None = None
    observation_only_receipt: dict[str, object] | None = None
    websocket_session_attempts = 0
    error: dict[str, str] | None = None
    try:
        inventory_response = post(
            "public/get_instruments", {"currency": "USDC", "kind": "option", "expired": False}
        )
        if not inventory_response.request.complete or inventory_response.request.body_bytes > MAX_INVENTORY_BODY_BYTES:
            raise RuntimeError("complete ETH_USDC selection inventory is unavailable")
        rows = parse_inventory(inventory_response.result)
        index_response = post("public/get_index_price", {"index_name": "eth_usdc"})
        index_price = parse_index_price(index_response.result)
        selection_time_response = post("public/get_time", {})
        selection_cutoff_ms = parse_server_time(selection_time_response.result)
        if not_before is not None and selection_cutoff_ms < _epoch_ms(not_before):
            raise RuntimeError("Deribit server time is before the authorized prospective capture cutoff")
        cutoff_utc = datetime(1970, 1, 1, tzinfo=UTC) + timedelta(milliseconds=selection_cutoff_ms)
        candidate = select_candidate(
            rows,
            index_price_usdc_per_eth=index_price,
            cutoff_utc=cutoff_utc,
            inventory_sha256=inventory_response.request.body_sha256 or "",
            index_response=index_response.request,
        )
        freeze_candidate(
            candidate,
            target / "candidate-freeze.json",
            repository_root=REPOSITORY_ROOT,
            mission_id=mission_id,
        )
        detail_response = post(
            "public/get_instrument", {"instrument_name": candidate.instrument.instrument_name}
        )
        instrument = EthUsdcInstrument.from_api(detail_response.result)
        if instrument != candidate.instrument:
            raise RuntimeError("fresh selected-instrument detail differs from the frozen complete-inventory metadata")
        if active_runtime_smoke:
            if (
                instrument.is_active is not True
                or instrument.base_currency != "ETH"
                or instrument.quote_currency != "USDC"
                or instrument.settlement_currency != "USDC"
                or instrument.expiry_utc <= cutoff_utc
            ):
                raise RuntimeError("selected ETH_USDC option is not active, USDC-settled, and future-expiring")
            _write_json(
                target / "active-instrument-metadata.json",
                {
                    "session_id": session_id,
                    "market_data_provenance": observation_provenance,
                    "experiment_purpose": "ENGINEERING_RUNTIME_ONLY",
                    "instrument": _instrument_payload(instrument),
                    "instrument_detail_response_sha256": detail_response.request.body_sha256,
                    "complete_inventory_response_sha256": candidate.inventory_body_sha256,
                    "selection_index_response_sha256": candidate.index_body_sha256,
                    "verified_against_deribit_time_utc": cutoff_utc.isoformat().replace("+00:00", "Z"),
                    "is_active_verified": True,
                    "currency_verified": "ETH_BASE_USDC_QUOTE_USDC_SETTLEMENT",
                    "expiry_future_verified": True,
                },
                exclusive=True,
            )
        if not observation_only_runtime:
            clock_before = post("public/get_time", {})
            parse_server_time(clock_before.result)
        if event_driven:
            # Open the durable journal before receiving market events so a
            # decision timestamp cannot precede the journal's opening record.
            paper_session_id = (
                session_id
                if active_runtime_smoke
                else f"{mission_id.lower()}-{_sha256(str(target).encode('utf-8'))[:16]}"
            )
            paper_journal = PaperJournal(
                target / "paper-journal.sqlite3",
                session_id=paper_session_id,
                fixture_id=f"{mission_id.lower()}-public-{_sha256(paper_session_id.encode('utf-8'))[:16]}",
                starting_cash=active_settings.initial_cash_usdc,
                session_provenance_label=(
                    observation_provenance
                    if active_runtime_smoke
                    else "SYNTHETIC_FIXTURE"
                ),
            )
        if active_runtime_smoke:
            if candidate is None or instrument is None or detail_response is None:
                raise RuntimeError("active public instrument metadata is unavailable")
            metadata_identity_sha256 = _sha256(
                _canonical_json(
                    {
                        "mission_id": mission_id,
                        "instrument_name": instrument.instrument_name,
                        "instrument": _instrument_payload(instrument),
                        "instrument_detail_response_sha256": detail_response.request.body_sha256,
                        "inventory_response_sha256": candidate.inventory_body_sha256,
                        "selection_index_response_sha256": candidate.index_body_sha256,
                    }
                )
            )
            runtime_supervisor = RuntimeSupervisor(
                RuntimeStore(runtime_database_path),
                settings=Settings.for_no_order_runtime(),
                market_data_source=book_runtime_mode,
                market_data_source_identity=metadata_identity_sha256,
            )
            runtime_supervisor.start()

        def on_raw_frame(
            payload: bytes,
            sequence: int,
            received_at: datetime,
            received_monotonic_ns: int,
        ) -> None:
            nonlocal raw_ws_frame_count
            raw_ws_directory.mkdir(exist_ok=True)
            digest = _sha256(payload)
            relative_path = Path("raw-public-frames") / (
                f"frame-{sequence:04d}-{digest}.bin"
            )
            raw_path = target / relative_path
            with raw_path.open("xb") as stream:
                stream.write(payload)
                stream.flush()
                os.fsync(stream.fileno())
            raw_ws_frame_count += 1
            _append_jsonl(
                target / "raw-frame-index.jsonl",
                {
                    "session_id": session_id,
                    "sequence": sequence,
                    "received_at_utc": received_at.isoformat(timespec="microseconds").replace("+00:00", "Z"),
                    "received_monotonic_ns": received_monotonic_ns,
                    "payload_bytes": len(payload),
                    "payload_sha256": digest,
                    "path": relative_path.as_posix(),
                    "market_data_provenance": observation_provenance,
                    "experiment_purpose": "ENGINEERING_RUNTIME_ONLY",
                },
            )

        def persist_unqualified_observation(
            event: ValidatedBookEvent,
            *,
            reason_code: str,
        ) -> str | None:
            nonlocal last_unqualified_observation_args, runtime_observation_persisted_count
            if not active_runtime_smoke:
                return None
            if runtime_supervisor is None or paper_journal is None or metadata_identity_sha256 is None:
                raise RuntimeError("observation-only runtime or paper journal is unavailable")
            frame = event.receipt
            if frame.timestamp_ms is None:
                raise RuntimeError("unqualified public observation has no venue timestamp")
            received_at = _parse_utc(frame.received_at_utc)
            processed_at = _parse_utc(event.processed_at_utc)
            if received_at is None or processed_at is None:
                raise RuntimeError("public observation receive or processing timestamp is invalid")
            observation_args: dict[str, Any] = {
                "session_id": session_id,
                "record_sequence": frame.sequence,
                "connection_id": f"{session_id}:connection-001",
                "observation_epoch_id": f"{session_id}:epoch-001",
                "reconnect_gap_class": None,
                "instrument_name": event.book.instrument_name,
                "frame_kind": frame.frame_kind,
                "change_id": event.book.change_id,
                "prev_change_id": frame.prev_change_id,
                "frame_sha256": frame.payload_sha256,
                "market_source_identity": metadata_identity_sha256,
                "venue_timestamp_utc": _utc_from_epoch_ms(frame.timestamp_ms),
                "received_at_utc": received_at,
                "processed_at_utc": processed_at,
                "reason_code": reason_code,
                "temporal_quality": event.book.temporal_quality,
                "temporal_quality_reason_code": event.book.temporal_quality_reason_code,
                "temporal_quality_trigger_payload_sha256": (
                    event.book.temporal_quality_trigger_payload_sha256
                ),
                "observation_provenance": observation_provenance,
                "experiment_purpose": "ENGINEERING_RUNTIME_ONLY",
            }
            result = runtime_supervisor.record_unqualified_public_book_observation(
                journal=paper_journal, **observation_args
            )
            if result == OBSERVED_UNQUALIFIED:
                runtime_observation_persisted_count += 1
                last_unqualified_observation_args = observation_args
            return result

        async def on_validated_event(event: ValidatedBookEvent) -> str | None:
            nonlocal event_evaluation_payload, event_clock_quality, event_snapshot
            nonlocal event_clock_response, event_attempt_count, event_clock_check_count
            nonlocal event_callback_count, clock_confidence_rejection_count
            nonlocal event_last_record, paper_journal
            nonlocal paper_payload, account_payload, economic, snapshot_evidence
            nonlocal event_decision_count, last_public_runtime_frame

            frame = event.receipt
            current = event.book
            callback_dispatch_at_utc = datetime.now(UTC)
            callback_dispatch_monotonic_ns = time.perf_counter_ns()
            event_callback_count += 1
            base_record: dict[str, object] = {
                "mission_id": mission_id,
                "session_id": session_id,
                "market_data_provenance": observation_provenance,
                "experiment_purpose": "ENGINEERING_RUNTIME_ONLY" if active_runtime_smoke else None,
                "instrument_name": current.instrument_name,
                "frame_kind": frame.frame_kind,
                "change_id": frame.change_id,
                "prev_change_id": frame.prev_change_id,
                "record_sequence": frame.sequence,
                "connection_id": f"{session_id}:connection-001",
                "observation_epoch_id": f"{session_id}:epoch-001",
                "temporal_quality": current.temporal_quality,
                "temporal_quality_reason_code": current.temporal_quality_reason_code,
                "temporal_quality_trigger_payload_sha256": (
                    current.temporal_quality_trigger_payload_sha256
                ),
                "last_book_change_timestamp_ms": frame.timestamp_ms,
                "local_receive_timestamp_utc": frame.received_at_utc,
                "local_receive_monotonic_ns": frame.received_monotonic_ns,
                "processing_timestamp_utc": event.processed_at_utc,
                "processing_monotonic_ns": event.processed_monotonic_ns,
                "callback_dispatch_timestamp_utc": callback_dispatch_at_utc.isoformat(timespec="microseconds").replace("+00:00", "Z"),
                "callback_dispatch_monotonic_ns": callback_dispatch_monotonic_ns,
                "index_reference": event.index_reference.to_dict() if event.index_reference else None,
                "event_payload_sha256": frame.payload_sha256,
                "book_levels_hash_sha256": _sha256(
                    _canonical_json(
                        {
                            "bids": [
                                {"price": str(level.price_usdc_per_eth), "amount_eth": str(level.amount_eth)}
                                for level in current.bids
                            ],
                            "asks": [
                                {"price": str(level.price_usdc_per_eth), "amount_eth": str(level.amount_eth)}
                                for level in current.asks
                            ],
                        }
                    )
                ),
                "sequence_continuity_status": (
                    "CONTIGUOUS" if event.sequence_continuity_verified else "SNAPSHOT_ONLY_UNPROVEN"
                ),
                "incremental_update_count": event.incremental_update_count,
                "websocket_remaining_seconds_at_event": event.session_remaining_seconds,
                "stream_liveness": {
                    "connection_state_at_event": event.connection_liveness,
                    "application_frame_received": True,
                    "no_update_means_disconnected": False,
                },
                "evaluation_status": "NOT_EVALUATED",
                "observation_classification": OBSERVED_UNQUALIFIED,
                "actionability_classification": ACTIONABILITY_BLOCKED,
                "actionability_reason_codes": ["ACTIONABILITY_NOT_ESTABLISHED"],
                "observation_provenance": observation_provenance,
                "source_identity_sha256": metadata_identity_sha256 if active_runtime_smoke else None,
            }
            if frame.frame_kind == "book_snapshot":
                base_record["evaluation_status"] = "PRIMING_SNAPSHOT_WAITING_FOR_LINKED_UPDATE"
                base_record["actionability_reason_codes"] = ["SNAPSHOT_PRIMING_ONLY"]
                if active_runtime_smoke:
                    base_record["runtime_observation_status"] = persist_unqualified_observation(
                        event,
                        reason_code="SNAPSHOT_PRIMING_ONLY",
                    )
                _append_jsonl(event_receipts_path, base_record)
                event_last_record = base_record
                return None
            if not event.sequence_continuity_verified or candidate is None or instrument is None:
                base_record["evaluation_status"] = "SEQUENCE_OR_CANDIDATE_GATE_FAILED"
                base_record["observation_classification"] = OBSERVED_INVALID
                base_record["actionability_reason_codes"] = ["SEQUENCE_OR_CANDIDATE_GATE_FAILED"]
                _append_jsonl(event_receipts_path, base_record)
                event_last_record = base_record
                return None
            if observation_only_runtime:
                base_record.update(
                    {
                        "evaluation_status": "OBSERVATION_ONLY_PERSISTED_UNQUALIFIED",
                        "clock_validation": "NOT_PERFORMED",
                        "clock_confidence": "UNKNOWN",
                        "clock_reason_code": "CLOCK_DRIFT_BOUND_UNKNOWN",
                        "decision_rejection_reason_code": "CLOCK_DRIFT_BOUND_UNKNOWN",
                        "freshness_threshold_ms": MAX_BOOK_AGE_MS,
                        "freshness_pass": False,
                        "strategy_evaluation_timestamp_utc": None,
                        "paper_decision": None,
                        "observation_classification": OBSERVED_UNQUALIFIED,
                        "actionability_classification": ACTIONABILITY_BLOCKED,
                        "actionability_reason_codes": ["CLOCK_DRIFT_BOUND_UNKNOWN"],
                    }
                )
                base_record["runtime_observation_status"] = persist_unqualified_observation(
                    event,
                    reason_code="CLOCK_DRIFT_BOUND_UNKNOWN",
                )
                _append_jsonl(event_receipts_path, base_record)
                event_last_record = base_record
                return None
            if clock_telemetry_only:
                if clock_before is None:
                    base_record["evaluation_status"] = "CLOCK_CALIBRATION_UNAVAILABLE_FAIL_CLOSED"
                    base_record["decision_rejection_reason_code"] = "CLOCK_CALIBRATION_UNAVAILABLE"
                    base_record["actionability_reason_codes"] = ["CLOCK_VALIDATION_NOT_PERFORMED"]
                    base_record["runtime_observation_status"] = persist_unqualified_observation(
                        event,
                        reason_code="CLOCK_VALIDATION_NOT_PERFORMED",
                    )
                    clock_confidence_rejection_count += 1
                    _append_jsonl(event_receipts_path, base_record)
                    event_last_record = base_record
                    return None
                gate_checked_at_utc = datetime.now(UTC)
                gate_checked_monotonic_ns = time.perf_counter_ns()
                calibration_timing = next(
                    (
                        item
                        for item in request_timing_receipts
                        if item.get("request_sequence") == clock_before.request.sequence
                    ),
                    None,
                )
                event_clock_quality = _event_clock_telemetry_without_drift_bound(
                    clock_before,
                    event,
                    callback_dispatch_at_utc=callback_dispatch_at_utc,
                    callback_dispatch_monotonic_ns=callback_dispatch_monotonic_ns,
                    gate_checked_at_utc=gate_checked_at_utc,
                    gate_checked_monotonic_ns=gate_checked_monotonic_ns,
                    calibration_timing=calibration_timing,
                )
                event_clock_check_count += 1
                clock_confidence_rejection_count += 1
                base_record.update(
                    {
                        "gate_checked_at_utc": event_clock_quality["gate_checked_at_utc"],
                        "gate_checked_monotonic_ns": event_clock_quality["gate_checked_monotonic_ns"],
                        "estimated_last_book_change_age_at_receive_ms": (
                            event_clock_quality["estimated_last_book_change_age_at_receive_ms"]
                        ),
                        "estimated_last_book_change_age_at_callback_dispatch_ms": (
                            event_clock_quality["estimated_last_book_change_age_at_callback_dispatch_ms"]
                        ),
                        "estimated_last_book_change_age_at_gate_check_ms": (
                            event_clock_quality["estimated_last_book_change_age_at_gate_check_ms"]
                        ),
                        "calibration_age_at_receive_ms": event_clock_quality["calibration_age_at_receive_ms"],
                        "calibration_age_at_callback_dispatch_ms": (
                            event_clock_quality["calibration_age_at_callback_dispatch_ms"]
                        ),
                        "sample_measurement_uncertainty_ms": event_clock_quality["sample_measurement_uncertainty_ms"],
                        "known_uncertainty_components_ms": event_clock_quality["known_uncertainty_components_ms"],
                        "full_event_age_uncertainty_ms": None,
                        "event_age_with_full_uncertainty_ms": None,
                        "clock_validation": event_clock_quality["validation"],
                        "clock_confidence": event_clock_quality["clock_confidence"],
                        "clock_reason_code": event_clock_quality["reason_code"],
                        "decision_rejection_reason_code": event_clock_quality["decision_rejection_reason_code"],
                        "freshness_threshold_ms": MAX_BOOK_AGE_MS,
                        "freshness_pass": False,
                        "strategy_evaluation_timestamp_utc": None,
                        "paper_decision": None,
                        "evaluation_status": "CLOCK_CONFIDENCE_INSUFFICIENT_FAIL_CLOSED",
                        "observation_classification": OBSERVED_UNQUALIFIED,
                        "actionability_classification": ACTIONABILITY_BLOCKED,
                        "actionability_reason_codes": ["CLOCK_DRIFT_BOUND_UNKNOWN"],
                        "actionability_reason_code": "CLOCK_DRIFT_BOUND_UNKNOWN",
                    }
                )
                base_record["runtime_observation_status"] = persist_unqualified_observation(
                    event,
                    reason_code="CLOCK_DRIFT_BOUND_UNKNOWN",
                )
                _append_jsonl(event_receipts_path, base_record)
                event_last_record = base_record
                return None
            if (
                not clock_telemetry_only
                and (
                type(event.session_remaining_seconds) not in (int, float)
                or not math.isfinite(float(event.session_remaining_seconds))
                or event.session_remaining_seconds <= REST_TIMEOUT_SECONDS + 1.0
                )
            ):
                base_record["evaluation_status"] = "SESSION_BUDGET_INSUFFICIENT_FOR_BOUNDED_CLOCK_CHECK"
                base_record["actionability_reason_codes"] = ["CLOCK_VALIDATION_NOT_PERFORMED"]
                base_record["runtime_observation_status"] = persist_unqualified_observation(
                    event,
                    reason_code="CLOCK_VALIDATION_NOT_PERFORMED",
                )
                _append_jsonl(event_receipts_path, base_record)
                event_last_record = base_record
                return "SESSION_TIME_LIMIT"
            if len(client.requests) >= MAX_REST_REQUESTS:
                base_record["evaluation_status"] = "REST_REQUEST_LIMIT_REACHED_BEFORE_CLOCK_VALIDATION"
                base_record["actionability_reason_codes"] = ["CLOCK_VALIDATION_NOT_PERFORMED"]
                base_record["runtime_observation_status"] = persist_unqualified_observation(
                    event,
                    reason_code="CLOCK_VALIDATION_NOT_PERFORMED",
                )
                _append_jsonl(event_receipts_path, base_record)
                event_last_record = base_record
                # The REST budget governs clock sampling, not the independent
                # WebSocket session lifetime. Keep consuming bounded raw book
                # events, but do not make an unevaluated event actionable.
                return None
            try:
                event_clock_response = await asyncio.to_thread(post, "public/get_time", {})
                parse_server_time(event_clock_response.result)
                evaluation_at = datetime.now(UTC)
                event_clock_quality = _event_clock_validation(
                    clock_before,
                    event_clock_response,
                    event,
                    evaluation_at_utc=evaluation_at,
                )
                event_clock_check_count += 1
            except Exception as exc:
                base_record["evaluation_status"] = "CLOCK_SAMPLE_FAILED_CLOSED"
                base_record["clock_error_type"] = type(exc).__name__
                base_record["actionability_reason_codes"] = ["CLOCK_VALIDATION_NOT_PERFORMED"]
                base_record["runtime_observation_status"] = persist_unqualified_observation(
                    event,
                    reason_code="CLOCK_VALIDATION_NOT_PERFORMED",
                )
                _append_jsonl(event_receipts_path, base_record)
                event_last_record = base_record
                return "CLOCK_SAMPLE_FAILED"
            base_record.update(
                {
                    "evaluation_timestamp_utc": event_clock_quality["evaluation_at_utc"],
                    "event_age_at_evaluation_ms": event_clock_quality["event_age_at_evaluation_ms"],
                    "event_age_uncertainty_ms": event_clock_quality["event_age_uncertainty_ms"],
                    "event_age_with_uncertainty_ms": event_clock_quality["event_age_with_uncertainty_ms"],
                    "transport_latency_ms": event_clock_quality["transport_latency_ms"],
                    "event_processing_latency_ms": event_clock_quality["event_processing_latency_ms"],
                    "event_processing_utc_elapsed_ms": event_clock_quality["event_processing_utc_elapsed_ms"],
                    "event_processing_clock_discrepancy_ms": (
                        event_clock_quality["event_processing_clock_discrepancy_ms"]
                    ),
                    "event_receive_to_evaluation_ms": event_clock_quality["event_receive_to_evaluation_ms"],
                    "clock_validation": event_clock_quality["validation"],
                    "clock_reason_code": event_clock_quality["reason_code"],
                    "clock_request_response_sha256": event_clock_response.request.body_sha256,
                    "clock_uncertainty_ms": event_clock_quality["latency_uncertainty_ms"],
                    "freshness_threshold_ms": MAX_BOOK_AGE_MS,
                }
            )
            if event_clock_quality["validation"] != "PASS":
                base_record["evaluation_status"] = "CLOCK_VALIDATION_FAILED_CLOSED"
                base_record["actionability_reason_codes"] = ["CLOCK_VALIDATION_NOT_PERFORMED"]
                base_record["runtime_observation_status"] = persist_unqualified_observation(
                    event,
                    reason_code="CLOCK_VALIDATION_NOT_PERFORMED",
                )
                _append_jsonl(event_receipts_path, base_record)
                event_last_record = base_record
                return "CLOCK_INVALID"
            if event_clock_quality["freshness_pass"] is not True:
                base_record["evaluation_status"] = "STALE_EVENT_NOT_EVALUATED"
                base_record["actionability_reason_codes"] = ["FRESHNESS_NOT_ESTABLISHED"]
                base_record["runtime_observation_status"] = persist_unqualified_observation(
                    event,
                    reason_code="FRESHNESS_NOT_ESTABLISHED",
                )
                _append_jsonl(event_receipts_path, base_record)
                event_last_record = base_record
                return None

            if observation_provenance == REAL_PUBLIC_MARKET_OBSERVATION_LABEL:
                public_age_upper_bound_ms = event_clock_quality.get("event_age_upper_bound_ms")
                if (
                    event_clock_quality.get("clock_bound_qualification")
                    != "AUTHORITATIVE_HARD_BOUND"
                    or type(public_age_upper_bound_ms) is not int
                    or not 0 <= public_age_upper_bound_ms <= MAX_BOOK_AGE_MS
                ):
                    base_record["evaluation_status"] = (
                        "AUTHORITATIVE_CLOCK_ERROR_BOUND_UNAVAILABLE_FAIL_CLOSED"
                    )
                    base_record["actionability_reason_codes"] = [
                        "AUTHORITATIVE_CLOCK_ERROR_BOUND_UNAVAILABLE"
                    ]
                    base_record["runtime_observation_status"] = persist_unqualified_observation(
                        event,
                        reason_code="AUTHORITATIVE_CLOCK_ERROR_BOUND_UNAVAILABLE",
                    )
                    _append_jsonl(event_receipts_path, base_record)
                    event_last_record = base_record
                    return None

            decision_index_price = index_price
            index_alignment: dict[str, object] | None = None
            if mission_id == MISSION_001_ID:
                alignment = validate_index_quote_alignment(
                    event.index_reference,
                    quote_timestamp_ms=current.timestamp_ms,
                    clock_uncertainty_ms=event_clock_quality.get("event_age_uncertainty_ms"),
                )
                index_alignment = alignment.to_dict()
                base_record["index_quote_alignment"] = index_alignment
                if not alignment.valid or event.index_reference is None:
                    base_record["evaluation_status"] = (
                        alignment.reason_code or "INDEX_REFERENCE_MISSING"
                    )
                    _append_jsonl(event_receipts_path, base_record)
                    event_last_record = base_record
                    return None
                decision_index_price = event.index_reference.price_usdc_per_eth

            state_payload = {
                "instrument_name": current.instrument_name,
                "timestamp_ms": current.timestamp_ms,
                "change_id": current.change_id,
                "bids": [
                    {"price_usdc_per_eth": str(level.price_usdc_per_eth), "amount_eth": str(level.amount_eth)}
                    for level in current.bids
                ],
                "asks": [
                    {"price_usdc_per_eth": str(level.price_usdc_per_eth), "amount_eth": str(level.amount_eth)}
                    for level in current.asks
                ],
            }
            event_source_identity = _sha256(
                _canonical_json(
                    {
                        "mission_id": mission_id,
                        "candidate_instrument": instrument.instrument_name,
                        "instrument_detail_sha256": detail_response.request.body_sha256,
                        "inventory_sha256": candidate.inventory_body_sha256,
                        "index_sha256": candidate.index_body_sha256,
                        "decision_index_payload_sha256": (
                            event.index_reference.payload_sha256 if event.index_reference else None
                        ),
                        "index_quote_alignment": index_alignment,
                        "frame_sha256": frame.payload_sha256,
                        "change_id": frame.change_id,
                        "prev_change_id": frame.prev_change_id,
                        "book_state": state_payload,
                    }
                )
            )
            paper_decision_source_identity = event_source_identity
            if active_runtime_smoke:
                if metadata_identity_sha256 is None:
                    raise RuntimeError("public instrument source identity is unavailable")
                # The paper journal binds all decisions in a fresh session to
                # one stable source identity. Keep per-frame evidence in the
                # book hash and event receipt, while using the selected
                # instrument metadata identity for that journal-level binding.
                paper_decision_source_identity = metadata_identity_sha256
            idempotency_key = _sha256(
                _canonical_json(
                    {
                        "mission_id": mission_id,
                        "selection_rule": candidate.selection_rule,
                        "inventory_sha256": candidate.inventory_body_sha256,
                        "index_sha256": candidate.index_body_sha256,
                        "instrument_id": instrument.instrument_id,
                        "change_id": current.change_id,
                        "decision_index_payload_sha256": (
                            event.index_reference.payload_sha256 if event.index_reference else None
                        ),
                    }
                )
            )[:32]
            event_book = EthUsdcOrderBook(
                instrument_name=instrument.instrument_name,
                state="open",
                venue_timestamp_utc=datetime(1970, 1, 1, tzinfo=UTC)
                + timedelta(milliseconds=current.timestamp_ms),
                local_requested_at_utc=_parse_utc(event.subscription_sent_at_utc),
                local_received_at_utc=_parse_utc(frame.received_at_utc),
                change_id=current.change_id,
                bids=current.bids,
                asks=current.asks,
                source_response_sha256=event_source_identity,
                continuity_state="WS_CONTIGUOUS_CHANGE_ID",
                temporal_quality=current.temporal_quality,
                temporal_quality_reason_code=current.temporal_quality_reason_code,
                source_payload_sha256=current.source_payload_sha256,
                temporal_quality_trigger_payload_sha256=(
                    current.temporal_quality_trigger_payload_sha256
                ),
            )
            event_diagnostic: dict[str, object] = {
                "validation": "PASS",
                "reason_code": None,
                "accepted_freshness_threshold_ms": MAX_BOOK_AGE_MS,
                "observation_classification": OBSERVED_UNQUALIFIED,
                "actionability_classification": ACTIONABLE_VERIFIED,
                "actionability_reason_codes": [],
                "temporal_quality": current.temporal_quality,
                "market_data_provenance": observation_provenance,
                "market_source_identity_sha256": paper_decision_source_identity,
                "clock_bound_qualification": (
                    "CONTROLLED_SYNTHETIC_FIXTURE"
                    if observation_provenance == CONTROLLED_SYNTHETIC_FIXTURE_LABEL
                    else event_clock_quality.get("clock_bound_qualification")
                ),
                "event_age_upper_bound_ms": (
                    event_clock_quality.get("event_age_upper_bound_ms")
                    if observation_provenance == REAL_PUBLIC_MARKET_OBSERVATION_LABEL
                    else None
                ),
                "book_continuity": "WS_CONTIGUOUS_CHANGE_ID",
                "incremental_update_count": event.incremental_update_count,
                "final_event_age_ms": event_clock_quality["event_age_at_evaluation_ms"],
                "final_change_id": current.change_id,
                "final_timestamp_ms": current.timestamp_ms,
                "clock_validation": event_clock_quality,
                "event_clock_mode": "EVENT_PROCESSING",
                "event_age_uncertainty_ms": event_clock_quality["event_age_uncertainty_ms"],
                "stream_event_sha256": event_source_identity,
                "event_idempotency_key": idempotency_key,
                "last_book_change_timestamp_ms": current.timestamp_ms,
                "local_receive_timestamp_utc": frame.received_at_utc,
                "processing_timestamp_utc": event.processed_at_utc,
                "evaluation_timestamp_utc": event_clock_quality["evaluation_at_utc"],
                "transport_latency_ms": event_clock_quality["transport_latency_ms"],
                "event_processing_latency_ms": event_clock_quality["event_processing_latency_ms"],
                "event_processing_utc_elapsed_ms": event_clock_quality["event_processing_utc_elapsed_ms"],
                "event_processing_clock_discrepancy_ms": (
                    event_clock_quality["event_processing_clock_discrepancy_ms"]
                ),
                "stream_liveness": base_record["stream_liveness"],
                "sequence_continuity_status": "CONTIGUOUS",
                "index_reference": event.index_reference.to_dict() if event.index_reference else None,
                "index_quote_alignment": index_alignment,
            }
            event_snapshot = EthUsdcPublicSnapshot(
                candidate=candidate,
                instrument=instrument,
                book=event_book,
                index_price_usdc_per_eth=decision_index_price,
                selection_server_time_ms=selection_cutoff_ms or 0,
                book_server_time_ms=int(event_clock_quality["estimated_server_time_at_evaluation_ms"]),
                source_identity=paper_decision_source_identity,
                requests=tuple(client.requests),
                response_body_bytes=client.total_body_bytes,
                freshness_diagnostic=event_diagnostic,
                raw_responses=(),
            )
            # Recompute freshness immediately before invoking the paper runtime;
            # the REST clock response brackets the actual decision boundary.
            event_clock_quality = _event_clock_validation(
                clock_before,
                event_clock_response,
                event,
                evaluation_at_utc=datetime.now(UTC),
            )
            event_clock_check_count += 1
            base_record.update(
                {
                    "evaluation_timestamp_utc": event_clock_quality["evaluation_at_utc"],
                    "event_age_at_evaluation_ms": event_clock_quality["event_age_at_evaluation_ms"],
                    "event_age_uncertainty_ms": event_clock_quality["event_age_uncertainty_ms"],
                    "event_age_with_uncertainty_ms": event_clock_quality["event_age_with_uncertainty_ms"],
                    "transport_latency_ms": event_clock_quality["transport_latency_ms"],
                    "event_processing_latency_ms": event_clock_quality["event_processing_latency_ms"],
                    "event_processing_utc_elapsed_ms": event_clock_quality["event_processing_utc_elapsed_ms"],
                    "event_processing_clock_discrepancy_ms": (
                        event_clock_quality["event_processing_clock_discrepancy_ms"]
                    ),
                    "event_receive_to_evaluation_ms": event_clock_quality["event_receive_to_evaluation_ms"],
                    "clock_validation": event_clock_quality["validation"],
                    "clock_reason_code": event_clock_quality["reason_code"],
                    "clock_uncertainty_ms": event_clock_quality["latency_uncertainty_ms"],
                }
            )
            if event_clock_quality["validation"] != "PASS":
                base_record["evaluation_status"] = "CLOCK_VALIDATION_FAILED_AT_PAPER_INVOCATION"
                base_record["observation_classification"] = OBSERVED_UNQUALIFIED
                base_record["actionability_classification"] = ACTIONABILITY_BLOCKED
                base_record["actionability_reason_codes"] = ["CLOCK_VALIDATION_NOT_PERFORMED"]
                _append_jsonl(event_receipts_path, base_record)
                event_last_record = base_record
                event_snapshot = None
                return "CLOCK_INVALID"
            if event_clock_quality["freshness_pass"] is not True:
                base_record["evaluation_status"] = "STALE_BEFORE_PAPER_INVOCATION"
                base_record["observation_classification"] = OBSERVED_UNQUALIFIED
                base_record["actionability_classification"] = ACTIONABILITY_BLOCKED
                base_record["actionability_reason_codes"] = ["FRESHNESS_NOT_ESTABLISHED"]
                _append_jsonl(event_receipts_path, base_record)
                event_last_record = base_record
                event_snapshot = None
                return None
            event_diagnostic.update(
                {
                    "final_event_age_ms": event_clock_quality["event_age_at_evaluation_ms"],
                    "clock_validation": event_clock_quality,
                    "event_age_uncertainty_ms": event_clock_quality["event_age_uncertainty_ms"],
                    "evaluation_timestamp_utc": event_clock_quality["evaluation_at_utc"],
                    "transport_latency_ms": event_clock_quality["transport_latency_ms"],
                    "event_receive_to_evaluation_ms": event_clock_quality["event_receive_to_evaluation_ms"],
                }
            )
            event_snapshot = replace(
                event_snapshot,
                book_server_time_ms=int(event_clock_quality["estimated_server_time_at_evaluation_ms"]),
                freshness_diagnostic=event_diagnostic,
            )
            event_attempt_count += 1
            try:
                if paper_journal is None:
                    raise RuntimeError("event-driven journal was not opened before the stream")
                evaluation = evaluate_validated_stream_event_once(
                    event_snapshot,
                    settings=active_settings,
                    journal=paper_journal,
                    evidence_directory=target / "adapter-evidence",
                    mission_id=mission_id,
                    emergency_stop=active_settings.entry_emergency_stop,
                )
            except Exception as exc:
                base_record["evaluation_status"] = "PAPER_RUNTIME_FAILED_CLOSED"
                base_record["paper_error_type"] = type(exc).__name__
                _append_jsonl(event_receipts_path, base_record)
                event_last_record = base_record
                return "PAPER_RUNTIME_FAILED"
            decision_payload = {
                "status": evaluation.status,
                "quote_id": evaluation.quote_id,
                "decision": evaluation.decision,
                "reason": evaluation.reason,
                "decision_event_sha256": evaluation.decision_event_sha256,
                "market_change_id": current.change_id,
                "instrument_name": instrument.instrument_name,
                "source_identity_sha256": event_source_identity,
                "paper_journal_source_identity_sha256": paper_decision_source_identity,
                "event_age_at_evaluation_ms": event_clock_quality["event_age_at_evaluation_ms"],
                "event_age_uncertainty_ms": event_clock_quality["event_age_uncertainty_ms"],
            }
            if evaluation.status == "DECISION_DURABLE" and evaluation.result is not None:
                base_record["evaluation_status"] = "PAPER_DECISION_DURABLE"
                base_record["paper_decision"] = decision_payload
                base_record.update(
                    {
                        "observation_classification": OBSERVED_UNQUALIFIED,
                        "actionability_classification": ACTIONABLE_VERIFIED,
                        "actionability_reason_codes": [],
                        "source_identity_sha256": paper_decision_source_identity,
                    }
                )
                snapshot_evidence = event_snapshot.to_evidence(mission_id=mission_id)
                if active_runtime_smoke:
                    snapshot_directory = target / "event-snapshots"
                    snapshot_directory.mkdir(exist_ok=True)
                    snapshot_path = snapshot_directory / (
                        f"{session_id}-{_sha256(evaluation.quote_id.encode('utf-8'))}.json"
                    )
                    _write_json(snapshot_path, snapshot_evidence, exclusive=True)
                else:
                    _write_json(target / "first-eligible-event-snapshot.json", snapshot_evidence, exclusive=True)
                events = paper_journal.events()
                result = evaluation.result
                fill_event_types = {"PAPER_BUY_OPEN", "PAPER_SELL_CLOSE"}
                paper_payload = {
                    "decision": result.decision,
                    "reason": result.reason,
                    "market_state": result.market_state,
                    "risk_state": result.risk_state,
                    "strategy_state": result.strategy_state,
                    "paper_fill_state": result.paper_fill_state,
                    "paper_fill_count": sum(item.event_type in fill_event_types for item in events),
                    "normal_signal": False,
                    "engineering_probe": "DISABLED",
                    "private_api_attempts": 0,
                    "exchange_order_attempts": 0,
                    "decision_event_sha256": evaluation.decision_event_sha256,
                    "risk": result.evidence.get("risk") if result.evidence else None,
                    "event_change_id": current.change_id,
                    "event_evaluation_status": evaluation.status,
                }
                account_payload = _paper_account_payload(paper_journal)
                event_evaluation_payload = {
                    **decision_payload,
                    "paper_account": account_payload,
                    "paper_journal_event_count": len(events),
                    "paper_journal_hash": paper_journal.state().last_hash,
                    "clock_quality": event_clock_quality,
                }
                economic = _economic_diagnostic(
                    instrument=instrument,
                    book=event_book,
                    index_price=decision_index_price,
                )
                if result.evidence is not None and isinstance(result.evidence.get("risk"), dict):
                    risk_evidence = result.evidence["risk"]
                    economic.update(
                        {
                            "stressed_entry_risk_load_usdc": risk_evidence.get("risk_load_usdc"),
                            "risk_budget_usdc": risk_evidence.get("risk_budget_usdc"),
                            "risk_budget_headroom_usdc": risk_evidence.get("risk_headroom_usdc"),
                            "risk_authority_decision": risk_evidence.get("risk_authority_decision"),
                        }
                    )
                if active_runtime_smoke:
                    if (
                        runtime_supervisor is None
                        or metadata_identity_sha256 is None
                        or frame.timestamp_ms is None
                        or evaluation.reason is None
                    ):
                        raise RuntimeError("public runtime decision identity is incomplete")
                    received_at = _parse_utc(frame.received_at_utc)
                    processed_at = _parse_utc(event.processed_at_utc)
                    if received_at is None or processed_at is None:
                        raise RuntimeError("public book receive or processing timestamp is invalid")
                    last_public_runtime_frame = PublicRuntimeFrame(
                        session_id=session_id,
                        instrument_name=current.instrument_name,
                        frame_kind="book_change",
                        change_id=current.change_id,
                        prev_change_id=frame.prev_change_id,
                        frame_sha256=frame.payload_sha256,
                        market_source_identity=metadata_identity_sha256,
                        venue_timestamp_utc=_utc_from_epoch_ms(frame.timestamp_ms),
                        received_at_utc=received_at,
                        processed_at_utc=processed_at,
                        record_sequence=frame.sequence,
                        connection_id=f"{session_id}:connection-001",
                        observation_epoch_id=f"{session_id}:epoch-001",
                        temporal_quality=current.temporal_quality,
                        temporal_quality_reason_code=current.temporal_quality_reason_code,
                        quote_id=evaluation.quote_id,
                        decision_reason=evaluation.reason,
                        decision_source_identity=paper_decision_source_identity,
                        observation_provenance=observation_provenance,
                    )
                    base_record["runtime_projection_status"] = last_public_runtime_frame.project(
                        runtime_supervisor, paper_journal
                    )
                    base_record["market_data_provenance"] = observation_provenance
                    base_record["experiment_purpose"] = "ENGINEERING_RUNTIME_ONLY"
                    event_decision_count += 1
                _append_jsonl(event_receipts_path, base_record)
                event_last_record = base_record
                if active_runtime_smoke:
                    decision_target = (
                        MISSION_012_TARGET_NO_TRADE_DECISIONS
                        if clock_telemetry_only
                        else MISSION_011_TARGET_NO_TRADE_DECISIONS
                    )
                    if event_decision_count >= decision_target:
                        return (
                            "ONE_NO_TRADE_DECISION_CAPTURED"
                            if clock_telemetry_only
                            else "THREE_NO_TRADE_DECISIONS_CAPTURED"
                        )
                    return None
                return "PAPER_DECISION_DURABLE"
            base_record["evaluation_status"] = evaluation.status
            base_record["paper_decision"] = decision_payload
            _append_jsonl(event_receipts_path, base_record)
            event_last_record = base_record
            return "DUPLICATE_DECISION_ALREADY_DURABLE"

        active_websocket_connect = websocket_connect
        if active_runtime_smoke:
            underlying_connect = websocket_connect or _default_websocket_connect

            def connect_once(*args: Any, **kwargs: Any) -> Any:
                nonlocal websocket_session_attempts
                if websocket_session_attempts >= 1:
                    raise RuntimeError("public WebSocket session cap reached")
                websocket_session_attempts += 1
                return underlying_connect(*args, **kwargs)

            active_websocket_connect = connect_once
        transcript = asyncio.run(
            collect_one_public_book_session(
                instrument,
                authorization_expires_at_utc=authorization_expiry,
                on_validated_event=on_validated_event if event_driven else None,
                on_raw_frame=on_raw_frame if active_runtime_smoke else None,
                websocket_connect=active_websocket_connect,
                include_index_channel=mission_id == MISSION_001_ID,
            )
        )
        if transcript.subscription_sent_at_utc is not None:
            subscription_requested_at = _parse_utc(transcript.subscription_sent_at_utc)
        _write_json(target / "websocket-stream-transcript.json", transcript.to_dict(), exclusive=True)
        if clock_telemetry_only:
            post_capture_clock_error: dict[str, str] | None = None
            websocket_source_blocked = bool(
                transcript is not None
                and (transcript.failure_code or "").startswith("SOURCE_ACCESS_BLOCKED_HTTP_")
            )
            if websocket_source_blocked:
                post_capture_clock_error = {
                    "type": "SOURCE_ACCESS_BLOCKED",
                    "message": "post-stream calibration skipped after WebSocket access denial",
                }
            elif len(client.requests) < MAX_REST_REQUESTS:
                try:
                    clock_after = post("public/get_time", {})
                    parse_server_time(clock_after.result)
                    if clock_before is not None:
                        clock_calibration_diagnostic = _post_capture_clock_diagnostic(
                            clock_before,
                            clock_after,
                            request_timing_receipts,
                        )
                except Exception as exc:
                    post_capture_clock_error = {
                        "type": type(exc).__name__,
                        "message": str(exc)[:200],
                    }
            calibration_timeline = {
                "mission_id": mission_id,
                "session_id": session_id,
                "pre_stream_calibration": (
                    _clock_sample(clock_before)
                    if clock_before is not None
                    else None
                ),
                "selection_cutoff_time_sample": (
                    _clock_sample(selection_time_response)
                    if selection_time_response is not None
                    else None
                ),
                "public_get_time_request_timings": [
                    item for item in request_timing_receipts if item.get("method") == "public/get_time"
                ],
                "pre_stream_calibration_request_timing": next(
                    (
                        item
                        for item in request_timing_receipts
                        if clock_before is not None
                        and item.get("request_sequence") == clock_before.request.sequence
                    ),
                    None,
                ),
                "post_stream_calibration": (
                    _clock_sample(clock_after)
                    if clock_after is not None
                    else None
                ),
                "post_stream_calibration_request_timing": next(
                    (
                        item
                        for item in request_timing_receipts
                        if clock_after is not None
                        and item.get("request_sequence") == clock_after.request.sequence
                    ),
                    None,
                ),
                "post_capture_diagnostic": clock_calibration_diagnostic,
                "post_capture_request_error": post_capture_clock_error,
                "post_stream_sample_used_for_event_admission": False,
                "event_clock_drift_bound_ms": None,
                "clock_confidence": "INSUFFICIENT",
                "reason_code": "CLOCK_DRIFT_BOUND_UNKNOWN",
            }
            _write_json(target / "clock-calibration-timeline.json", calibration_timeline, exclusive=True)
        if (
            active_runtime_smoke
            and runtime_supervisor is not None
            and metadata_identity_sha256 is not None
            and paper_journal is not None
        ):
            runtime_lifecycle_receipt = _finalize_active_runtime_smoke(
                supervisor=runtime_supervisor,
                runtime_database=runtime_database_path,
                metadata_identity=metadata_identity_sha256,
                journal=paper_journal,
                session_id=session_id,
                settings=active_settings,
                evidence_directory=target,
                last_event_snapshot=event_snapshot,
                last_runtime_frame=last_public_runtime_frame,
                last_unqualified_observation_args=(
                    last_unqualified_observation_args if observation_only_runtime else None
                ),
                observation_provenance=observation_provenance,
            )
        event_decision_durable = (
            event_evaluation_payload is not None
            and event_evaluation_payload.get("status") == "DECISION_DURABLE"
        )
        if clock_telemetry_only and event_clock_quality is not None:
            clock_quality = dict(event_clock_quality)
            clock_quality["post_capture_calibration_diagnostic"] = clock_calibration_diagnostic
        elif clock_telemetry_only:
            clock_quality = {
                "validation": "INSUFFICIENT",
                "reason_code": "CLOCK_DRIFT_BOUND_UNKNOWN",
                "freshness_pass": False,
                "event_time_checks": [],
                "post_capture_calibration_diagnostic": clock_calibration_diagnostic,
            }
        elif event_driven and event_clock_quality is not None:
            clock_quality = event_clock_quality
        elif event_driven:
            clock_quality = {
                "validation": "NOT_VALIDATED",
                "reason_code": "NO_LINKED_UPDATE_CLOCK_SAMPLE",
                "freshness_pass": False,
                "event_time_checks": [],
            }
        elif len(client.requests) < MAX_REST_REQUESTS:
            clock_after = post("public/get_time", {})
            parse_server_time(clock_after.result)
            clock_quality = _clock_validation(clock_before, clock_after, transcript)
        else:
            clock_quality = {
                "validation": "NOT_VALIDATED",
                "reason_code": "NO_REST_REQUEST_BUDGET_FOR_POST_STREAM_CLOCK",
                "freshness_pass": False,
                "event_time_checks": [],
            }
        snapshot_verified = (
            transcript.subscription_acknowledged
            and any(frame.accepted and frame.frame_kind == "book_snapshot" for frame in transcript.frame_receipts)
            and transcript.final_book is not None
        )
        continuity_verified = transcript.sequence_continuity_verified
        clock_ok = clock_quality.get("validation") == "PASS"
        age_ok = clock_quality.get("freshness_pass") is True
        if event_driven and event_decision_durable:
            clock_ok = event_clock_quality is not None and event_clock_quality.get("validation") == "PASS"
            age_ok = event_clock_quality is not None and event_clock_quality.get("freshness_pass") is True
        resource_ok = (
            transcript.elapsed_seconds <= MAX_SESSION_SECONDS
            and transcript.received_message_count <= MAX_RECEIVED_MESSAGES
            and transcript.received_payload_bytes <= MAX_TOTAL_PAYLOAD_BYTES
            and len(client.requests) <= MAX_REST_REQUESTS
            and client.total_body_bytes <= MAX_TOTAL_BODY_BYTES
            and (client.requests[0].body_bytes if client.requests else 0) <= MAX_INVENTORY_BODY_BYTES
        )
        reason_codes: list[str] = []
        if not snapshot_verified:
            reason_codes.append(transcript.failure_code or "INITIAL_SNAPSHOT_NOT_VERIFIED")
        if not continuity_verified:
            reason_codes.append("NO_CONTIGUOUS_INCREMENTAL_UPDATE" if transcript.failure_code is None else transcript.failure_code)
        if not clock_ok:
            reason_codes.append(str(clock_quality.get("reason_code") or "CLOCK_INVALID"))
        if not age_ok:
            reason_codes.append(
                "CLOCK_CONFIDENCE_INSUFFICIENT_FRESHNESS_NOT_ADMITTED"
                if clock_telemetry_only and clock_quality.get("validation") != "PASS"
                else "LAST_CHANGE_AGE_EXCEEDS_2000_MS_OR_UNKNOWN"
            )
        if not resource_ok:
            reason_codes.append("RESOURCE_LIMIT_BREACH")
        book = event_snapshot.book if event_snapshot is not None else None
        if (
            not event_driven
            and book is None
            and transcript.final_book is not None
            and subscription_requested_at is not None
        ):
            continuity_label = "WS_CONTIGUOUS_CHANGE_ID" if continuity_verified else "WS_SNAPSHOT_ONLY_UNPROVEN"
            book = _book_from_transcript(
                transcript,
                subscription_requested_at_utc=subscription_requested_at,
                continuity_state=continuity_label,
            )
        if instrument is not None and index_price is not None and (not event_driven or event_snapshot is not None):
            economic_index = event_snapshot.index_price_usdc_per_eth if event_driven and event_snapshot else index_price
            economic = _economic_diagnostic(instrument=instrument, book=book, index_price=economic_index)
            if event_driven and isinstance(paper_payload.get("risk"), dict):
                risk_evidence = paper_payload["risk"]
                economic.update(
                    {
                        "stressed_entry_risk_load_usdc": risk_evidence.get("risk_load_usdc"),
                        "risk_budget_usdc": risk_evidence.get("risk_budget_usdc"),
                        "risk_budget_headroom_usdc": risk_evidence.get("risk_headroom_usdc"),
                        "risk_authority_decision": risk_evidence.get("risk_authority_decision"),
                    }
                )
        elif event_driven:
            economic = {"status": "UNAVAILABLE_NO_ACCEPTED_FRESH_EVENT"}
        quality_pass = snapshot_verified and continuity_verified and clock_ok and age_ok and resource_ok and book is not None
        if event_driven:
            quality_pass = quality_pass and event_decision_durable and paper_payload.get("decision") == "NO_TRADE"
        index_alignment_evidence = (
            event_last_record.get("index_quote_alignment")
            if isinstance(event_last_record, dict)
            else None
        )
        if mission_id == MISSION_001_ID:
            alignment_pass = (
                isinstance(index_alignment_evidence, dict)
                and index_alignment_evidence.get("validation") == "PASS"
            )
            quality_pass = quality_pass and alignment_pass
            if not alignment_pass:
                reason_codes.append(
                    str(
                        index_alignment_evidence.get("reason_code")
                        if isinstance(index_alignment_evidence, dict)
                        else "INDEX_ALIGNMENT_NOT_VERIFIED"
                    )
                )
        quality = {
            "verdict": "PASS" if quality_pass else ("REJECTED" if transcript.failure_code else "INCONCLUSIVE"),
            "reason_codes": reason_codes,
            "channel": transcript.channel,
            "channels": list(transcript.channels),
            "subscription_acknowledged": transcript.subscription_acknowledged,
            "snapshot_verified": snapshot_verified,
            "sequence_status": "CONTIGUOUS" if continuity_verified else "UNPROVEN_OR_FAILED",
            "incremental_update_count": transcript.incremental_update_count,
            "snapshot_change_id": transcript.snapshot_change_id,
            "final_change_id": transcript.final_change_id,
            "final_timestamp_ms": transcript.final_timestamp_ms,
            "received_message_count": transcript.received_message_count,
            "received_payload_bytes": transcript.received_payload_bytes,
            "elapsed_seconds": transcript.elapsed_seconds,
            "stop_reason": transcript.stop_reason,
            "stream_failure_code": transcript.failure_code,
            "index_channel": ETH_USDC_INDEX_CHANNEL if mission_id == MISSION_001_ID else None,
            "index_channel_update_count": sum(
                1 for frame in transcript.frame_receipts if frame.accepted and frame.frame_kind == "index_price"
            ),
            "final_index_price": transcript.final_index_price.to_dict() if transcript.final_index_price else None,
            "index_quote_alignment": index_alignment_evidence,
            "clock_validation": clock_quality.get("validation"),
            "clock_quality": clock_quality,
            "event_latency_min_ms": clock_quality.get("event_latency_min_ms"),
            "event_latency_max_ms": clock_quality.get("event_latency_max_ms"),
            "final_event_age_ms_at_after_get_time": clock_quality.get("final_event_age_ms_at_after_get_time"),
            "event_age_at_evaluation_ms": clock_quality.get("event_age_at_evaluation_ms"),
            "event_age_uncertainty_ms": clock_quality.get("event_age_uncertainty_ms"),
            "event_receive_to_evaluation_ms": clock_quality.get("event_receive_to_evaluation_ms"),
            "event_processing_latency_ms": clock_quality.get("event_processing_latency_ms"),
            "stream_liveness": (
                event_last_record.get("stream_liveness")
                if event_last_record is not None
                else {
                    "status": "NO_UPDATE_NOT_DECLARED_DISCONNECTED",
                    "transport_failure_observed": transcript.failure_code is not None,
                    "stop_reason": transcript.stop_reason,
                }
            ),
            "event_evaluation_count": event_attempt_count,
            "event_clock_check_count": event_clock_check_count,
            "event_callback_count": event_callback_count,
            "clock_confidence_rejection_count": clock_confidence_rejection_count,
            "event_evaluation": event_evaluation_payload,
            "clock_calibration_diagnostic": clock_calibration_diagnostic,
            "last_event_record": event_last_record,
            "accepted_freshness_threshold_ms": MAX_BOOK_AGE_MS,
            "continuity_evidence_scope": "OBSERVED_SINGLE_CONNECTION_TRANSCRIPT_ONLY",
            "resource_limits_pass": resource_ok,
        }
        if (
            mission_id == MISSION_001_ID
            and event_decision_durable
            and event_snapshot is not None
            and event_last_record is not None
            and isinstance(event_last_record.get("index_reference"), dict)
            and isinstance(event_last_record.get("index_quote_alignment"), dict)
            and paper_payload.get("paper_fill_count") == 0
            and economic.get("status") == "INDICATIVE_ONLY"
            and candidate is not None
            and instrument is not None
        ):
            freeze_receipt = json.loads((target / "candidate-freeze.json").read_text(encoding="utf-8"))
            capture_quantity = Decimal(str(economic["minimum_executable_quantity_eth"]))
            capture_average_ask = Decimal(str(economic["entry_average_ask_usdc_per_eth"]))
            entry_adverse_tick_scenario = instrument.effective_tick(capture_average_ask) * capture_quantity
            source_hashes = {
                "inventory_response_sha256": candidate.inventory_body_sha256,
                "selection_index_response_sha256": candidate.index_body_sha256,
                "instrument_metadata_response_sha256": detail_response.request.body_sha256 if detail_response else None,
                "decision_index_frame_sha256": event_last_record["index_reference"].get("payload_sha256"),
                "option_book_frame_sha256": event_last_record.get("event_payload_sha256"),
                "websocket_transcript_sha256": transcript.transcript_sha256,
            }
            causal_observation = {
                "schema_version": "OV1_ETH_USDC_PROSPECTIVE_CAUSAL_OBSERVATION_V1",
                "mission_id": mission_id,
                "transport_provenance": transport_provenance,
                "scientific_classification": "ENGINEERING_DIAGNOSTIC_ONLY",
                "p_forecast": None,
                "h1_evaluation_permitted": False,
                "selection_rule": candidate.selection_rule,
                "selection_cutoff_utc": candidate.selection_cutoff_utc.isoformat().replace("+00:00", "Z"),
                "candidate_frozen_at_utc": freeze_receipt.get("frozen_at_utc"),
                "candidate_instrument_name": instrument.instrument_name,
                "candidate_instrument_id": instrument.instrument_id,
                "instrument_terms": _instrument_payload(instrument),
                "decision_timestamp_utc": event_last_record.get("evaluation_timestamp_utc"),
                "index_reference": event_last_record["index_reference"],
                "index_quote_alignment": event_last_record["index_quote_alignment"],
                "quote": {
                    "venue_timestamp_ms": event_last_record.get("last_book_change_timestamp_ms"),
                    "local_received_at_utc": event_snapshot.book.local_received_at_utc.isoformat().replace("+00:00", "Z"),
                    "processing_timestamp_utc": event_last_record.get("processing_timestamp_utc"),
                    "best_bid_usdc_per_eth": economic.get("best_bid_usdc_per_eth"),
                    "best_bid_displayed_depth_eth": economic.get("best_bid_displayed_depth_eth"),
                    "best_ask_usdc_per_eth": economic.get("best_ask_usdc_per_eth"),
                    "best_ask_displayed_depth_eth": economic.get("best_ask_displayed_depth_eth"),
                    "minimum_executable_quantity_eth": economic.get("minimum_executable_quantity_eth"),
                    "entry_premium_scenario_usdc": economic.get("entry_premium_usdc"),
                    "book_change_id": event_snapshot.book.change_id,
                    "book_sequence_continuity": event_snapshot.book.continuity_state,
                    "book_age_ms": event_last_record.get("event_age_at_evaluation_ms"),
                    "book_age_uncertainty_ms": event_last_record.get("event_age_uncertainty_ms"),
                },
                "risk_and_cost": economic,
                "entry_adverse_tick_scenario_usdc": str(entry_adverse_tick_scenario),
                "fee_status": {
                    "published_scenario": economic.get("published_fee_schedule_id"),
                    "effective_account_fee": "UNKNOWN",
                },
                "paper_decision": paper_payload.get("decision"),
                "paper_fill_count": 0,
                "actual_fill": False,
                "synthetic_fill": False,
                "source_hashes": source_hashes,
                "source_hashes_complete": all(type(value) is str and len(value) == 64 for value in source_hashes.values()),
            }
            causal_observation_hash = _write_json(
                target / "causal-observation.json", causal_observation, exclusive=True
            )
        if (
            not event_driven
            and quality_pass
            and candidate is not None
            and instrument is not None
            and book is not None
            and index_price is not None
        ):
            identity_body = {
                "mission_id": mission_id,
                "selection_rule": candidate.selection_rule,
                "candidate_instrument": instrument.instrument_name,
                "inventory_sha256": candidate.inventory_body_sha256,
                "index_sha256": candidate.index_body_sha256,
                "instrument_detail_sha256": detail_response.request.body_sha256,
                "stream_transcript_sha256": transcript.transcript_sha256,
                "clock_before_sha256": clock_before.request.body_sha256 if clock_before else None,
                "clock_after_sha256": clock_after.request.body_sha256 if clock_after else None,
            }
            source_identity = _sha256(_canonical_json(identity_body))
            freshness_diagnostic = {
                "validation": "PASS",
                "reason_code": None,
                "accepted_freshness_threshold_ms": MAX_BOOK_AGE_MS,
                "book_continuity": "WS_CONTIGUOUS_CHANGE_ID",
                "incremental_update_count": transcript.incremental_update_count,
                "final_event_age_ms": clock_quality["final_event_age_ms_at_after_get_time"],
                "final_change_id": transcript.final_change_id,
                "final_timestamp_ms": transcript.final_timestamp_ms,
                "clock_validation": clock_quality,
                "stream_transcript_sha256": transcript.transcript_sha256,
            }
            snapshot = EthUsdcPublicSnapshot(
                candidate=candidate,
                instrument=instrument,
                book=book,
                index_price_usdc_per_eth=index_price,
                selection_server_time_ms=selection_cutoff_ms or 0,
                book_server_time_ms=int(clock_quality["clock_samples"][1]["server_time_ms"]),
                source_identity=source_identity,
                requests=tuple(client.requests),
                response_body_bytes=client.total_body_bytes,
                freshness_diagnostic=freshness_diagnostic,
                raw_responses=(),
            )
            snapshot_evidence = snapshot.to_evidence(mission_id=mission_id)
            snapshot_evidence["rest_transport"] = "PUBLIC_JSON_RPC_HTTP_POST"
            snapshot_evidence["websocket_transport"] = "ONE_PUBLIC_WEBSOCKET_CONNECTION"
            snapshot_evidence["websocket_transcript_sha256"] = transcript.transcript_sha256
            snapshot_evidence["websocket_incremental_update_count"] = transcript.incremental_update_count
            _write_json(target / "market-snapshot-evidence.json", snapshot_evidence, exclusive=True)
            session_hash = _sha256(str(target).encode("utf-8"))[:16]
            paper_journal = PaperJournal(
                target / "paper-journal.sqlite3",
                session_id=f"{mission_id.lower()}-{session_hash}",
                fixture_id=f"{mission_id.lower()}-public-{session_hash}",
                starting_cash=active_settings.initial_cash_usdc,
            )
            result = evaluate_validated_stream_snapshot_once(
                snapshot,
                settings=active_settings,
                journal=paper_journal,
                evidence_directory=target / "adapter-evidence",
                mission_id=mission_id,
            )
            events = paper_journal.events()
            paper_payload = {
                "decision": result.decision,
                "reason": result.reason,
                "market_state": result.market_state,
                "risk_state": result.risk_state,
                "strategy_state": result.strategy_state,
                "paper_fill_state": result.paper_fill_state,
                "paper_fill_count": sum(event.event_type == "PAPER_BUY_OPEN" for event in events),
                "normal_signal": False,
                "engineering_probe": "DISABLED" if event_driven else "NOT_REQUESTED",
                "private_api_attempts": 0,
                "exchange_order_attempts": 0,
                "decision_event_sha256": result.journal_result.decision_event.event_hash if result.journal_result else None,
                "risk": result.evidence.get("risk") if result.evidence else None,
                "adapter_evidence_directory": str(target / "adapter-evidence"),
            }
            account_payload = _paper_account_payload(paper_journal)
    except Exception as exc:
        error = {"type": type(exc).__name__, "message": str(exc)[:400]}
        if transcript is None:
            failure_code = "PRE_STREAM_OR_SELECTION_FAILED"
        else:
            failure_code = transcript.failure_code or "POST_STREAM_EVALUATION_FAILED"
        quality = {
            "verdict": "REJECTED" if transcript is not None and transcript.failure_code else "BLOCKED",
            "reason_codes": [failure_code, str(exc)[:200]],
            "channel": transcript.channel if transcript else None,
            "subscription_acknowledged": transcript.subscription_acknowledged if transcript else False,
            "snapshot_verified": bool(transcript and transcript.snapshot_change_id is not None),
            "sequence_status": "CONTIGUOUS" if transcript and transcript.sequence_continuity_verified else "UNPROVEN_OR_FAILED",
            "incremental_update_count": transcript.incremental_update_count if transcript else 0,
            "snapshot_change_id": transcript.snapshot_change_id if transcript else None,
            "final_change_id": transcript.final_change_id if transcript else None,
            "final_timestamp_ms": transcript.final_timestamp_ms if transcript else None,
            "received_message_count": transcript.received_message_count if transcript else 0,
            "received_payload_bytes": transcript.received_payload_bytes if transcript else 0,
            "elapsed_seconds": transcript.elapsed_seconds if transcript else 0,
            "stop_reason": transcript.stop_reason if transcript else "NOT_STARTED",
            "stream_failure_code": transcript.failure_code if transcript else None,
            "clock_validation": "NOT_VALIDATED",
            "accepted_freshness_threshold_ms": MAX_BOOK_AGE_MS,
            "continuity_evidence_scope": "OBSERVED_SINGLE_CONNECTION_TRANSCRIPT_ONLY",
        }
    if (
        mission_id in {MISSION_011_ID, ETH_USDC_OBSERVATION_ONLY_RUNTIME_MISSION_ID}
        and runtime_supervisor is not None
        and metadata_identity_sha256 is not None
        and paper_journal is not None
        and runtime_lifecycle_receipt is None
        and not (target / "runtime-lifecycle-receipt.json").exists()
    ):
        try:
            runtime_lifecycle_receipt = _finalize_active_runtime_smoke(
                supervisor=runtime_supervisor,
                runtime_database=runtime_database_path,
                metadata_identity=metadata_identity_sha256,
                journal=paper_journal,
                session_id=session_id,
                settings=active_settings,
                evidence_directory=target,
                last_event_snapshot=event_snapshot,
                last_runtime_frame=last_public_runtime_frame,
                last_unqualified_observation_args=(
                    last_unqualified_observation_args if observation_only_runtime else None
                ),
                observation_provenance=observation_provenance,
            )
        except Exception as exc:
            if error is None:
                error = {"type": type(exc).__name__, "message": str(exc)[:400]}
            else:
                error["runtime_finalization_error"] = str(exc)[:200]
    if client.requests:
        persist_rest_receipts()
    if paper_journal is not None and account_payload is None:
        account_payload = _paper_account_payload(paper_journal)
    if transcript is not None and not (target / "websocket-stream-transcript.json").exists():
        _write_json(target / "websocket-stream-transcript.json", transcript.to_dict(), exclusive=True)
    if candidate is not None:
        _write_json(target / "selected-instrument.json", _instrument_payload(candidate.instrument), exclusive=True)
    if error is not None:
        _write_json(
            target / "stop-receipt.json",
            {
                "mission_id": mission_id,
                "completed_at_utc": datetime.now(UTC).isoformat(timespec="microseconds").replace("+00:00", "Z"),
                "error": error,
                "public_request_count": len(client.requests),
                "public_response_body_bytes": client.total_body_bytes,
                "websocket_session_count": int(transcript is not None),
                "paper_decision": "NOT_RUN",
                "exchange_order_attempts": 0,
                "mission_003_reservation_sha256": reservation_hash,
            },
            exclusive=True,
        )
    snapshot_gate = quality.get("snapshot_verified") is True
    continuity_gate = quality.get("sequence_status") == "CONTIGUOUS"
    public_cycle_gate = (
        mission_id != MISSION_001_ID
        and quality.get("verdict") == "PASS"
        and paper_payload.get("decision") == "NO_TRADE"
    )
    gates = {
        "WS_SNAPSHOT_VERIFIED": snapshot_gate,
        "WS_CONTINUITY_VERIFIED": continuity_gate,
        "EVENT_DRIVEN_GATE_VERIFIED": bool(
            event_driven
            and quality.get("verdict") == "PASS"
            and event_evaluation_payload is not None
            and event_evaluation_payload.get("status") == "DECISION_DURABLE"
        ),
        "OPTIONS_PUBLIC_CYCLE_VERIFIED": public_cycle_gate,
        "CAUSAL_INDEX_OPTION_ALIGNMENT_VERIFIED": bool(
            mission_id == MISSION_001_ID
            and transport_provenance == "DIRECT_PUBLIC"
            and quality.get("verdict") == "PASS"
            and isinstance(quality.get("index_quote_alignment"), dict)
            and quality["index_quote_alignment"].get("validation") == "PASS"
            and causal_observation_hash is not None
        ),
        "OPTIONS_PAPER_ENGINE_READY": False,
        "PAPER_ENGINE_READY": False,
        "STRATEGY_PAPER_READY": False,
        "ALPHA_VALIDATED": False,
    }
    if mission_id == MISSION_001_ID:
        if gates["CAUSAL_INDEX_OPTION_ALIGNMENT_VERIFIED"]:
            disposition = "CAUSAL_OBSERVATION_CAPTURED"
        elif transport_provenance != "DIRECT_PUBLIC" and causal_observation_hash is not None:
            disposition = "SYNTHETIC_FIXTURE_CAPTURED"
        else:
            disposition = (
                "INVALID_OBSERVATION"
                if error is not None or quality.get("verdict") in {"BLOCKED", "REJECTED"}
                else "INCONCLUSIVE"
            )
    elif mission_id == MISSION_012_ID:
        expected_channel = f"book.{instrument.instrument_name}.100ms" if instrument is not None else None
        source_blocked = any(item.http_status in {401, 403, 407, 429, 451} for item in client.requests) or (
            transcript is not None
            and (transcript.failure_code or "").startswith("SOURCE_ACCESS_BLOCKED_HTTP_")
        )
        raw_files = list(raw_ws_directory.glob("*.bin")) if raw_ws_directory.exists() else []
        smoke_gaps: list[str] = []
        if transport_provenance != "DIRECT_PUBLIC":
            smoke_gaps.append("TRANSPORT_NOT_DIRECT_PUBLIC")
        if instrument is None or not (target / "active-instrument-metadata.json").is_file():
            smoke_gaps.append("ACTIVE_INSTRUMENT_METADATA_MISSING")
        if transcript is None or websocket_session_attempts != 1:
            smoke_gaps.append("EXACTLY_ONE_WEBSOCKET_SESSION_NOT_VERIFIED")
        if transcript is not None and (
            transcript.channels != ((expected_channel,) if expected_channel else ())
            or transcript.channel != expected_channel
        ):
            smoke_gaps.append("UNEXPECTED_WEBSOCKET_CHANNELS")
        if transcript is None or not transcript.subscription_acknowledged:
            smoke_gaps.append("BOOK_SUBSCRIPTION_NOT_ACKNOWLEDGED")
        if transcript is None or transcript.incremental_update_count < MISSION_012_TARGET_NO_TRADE_DECISIONS:
            smoke_gaps.append("NO_CONTIGUOUS_INCREMENTAL_BOOK_UPDATE")
        if event_decision_count < MISSION_012_TARGET_NO_TRADE_DECISIONS:
            smoke_gaps.append("NO_DURABLE_NO_TRADE_DECISION")
        if transcript is None or transcript.elapsed_seconds > MAX_SESSION_SECONDS:
            smoke_gaps.append("WEBSOCKET_HARD_TIME_CAP_BREACHED_OR_UNKNOWN")
        if raw_ws_frame_count == 0 or raw_ws_frame_count != (transcript.received_message_count if transcript else -1):
            smoke_gaps.append("RAW_WEBSOCKET_FRAME_CAPTURE_INCOMPLETE")
        if len(raw_files) != raw_ws_frame_count:
            smoke_gaps.append("RAW_WEBSOCKET_FRAME_FILES_INCOMPLETE")
        if len(client.requests) > MAX_REST_REQUESTS or any(
            item.method not in {"public/get_instruments", "public/get_index_price", "public/get_time", "public/get_instrument"}
            for item in client.requests
        ):
            smoke_gaps.append("PUBLIC_RPC_METHOD_OR_REQUEST_BUDGET_INVALID")
        lifecycle_accounting = (
            runtime_lifecycle_receipt.get("accounting")
            if isinstance(runtime_lifecycle_receipt, dict)
            and isinstance(runtime_lifecycle_receipt.get("accounting"), dict)
            else {}
        )
        emergency_receipt = (
            runtime_lifecycle_receipt.get("emergency_stop")
            if isinstance(runtime_lifecycle_receipt, dict)
            and isinstance(runtime_lifecycle_receipt.get("emergency_stop"), dict)
            else {}
        )
        restart_receipt = (
            runtime_lifecycle_receipt.get("restart_before_duplicate")
            if isinstance(runtime_lifecycle_receipt, dict)
            and isinstance(runtime_lifecycle_receipt.get("restart_before_duplicate"), dict)
            else {}
        )
        duplicate_receipt = (
            runtime_lifecycle_receipt.get("duplicate_protection")
            if isinstance(runtime_lifecycle_receipt, dict)
            and isinstance(runtime_lifecycle_receipt.get("duplicate_protection"), dict)
            else {}
        )
        lifecycle_safety_pass = bool(
            runtime_lifecycle_receipt is not None
            and restart_receipt.get("stopped_state") == "STOPPED"
            and restart_receipt.get("restarted_state") == "RUNNING"
            and restart_receipt.get("new_websocket_session_opened") is False
            and emergency_receipt.get("latched_before_restart") is True
            and emergency_receipt.get("restored_latched") is True
            and emergency_receipt.get("restored_state") == "STOPPED"
            and emergency_receipt.get("start_blocked") is True
            and duplicate_receipt.get("no_new_journal_event") is True
            and lifecycle_accounting.get("initial_cash_usdc") == "100"
            and lifecycle_accounting.get("final_cash_usdc") == "100"
            and lifecycle_accounting.get("reserved_cash_usdc") == "0"
            and lifecycle_accounting.get("position_quantity_eth") == "0"
            and lifecycle_accounting.get("open_orders_count") == 0
            and lifecycle_accounting.get("fees_paid_usdc") == "0"
            and lifecycle_accounting.get("realized_pnl_usdc") == "0"
            and lifecycle_accounting.get("aggregate_risk_exposure_usdc") == "0"
            and lifecycle_accounting.get("fill_event_count") == 0
        )
        if not lifecycle_safety_pass:
            smoke_gaps.append("RESTART_HALT_OR_ZERO_RISK_RECONCILIATION_NOT_VERIFIED")
        event_clock_is_fresh = bool(
            isinstance(event_clock_quality, dict)
            and event_clock_quality.get("validation") == "PASS"
            and event_clock_quality.get("freshness_pass") is True
        )
        if not event_clock_is_fresh:
            smoke_gaps.append("FRESH_EVENT_CLOCK_CONFIDENCE_NOT_ESTABLISHED")
        active_smoke_pass = bool(
            not smoke_gaps
            and error is None
            and not source_blocked
            and event_decision_count >= MISSION_012_TARGET_NO_TRADE_DECISIONS
            and paper_payload.get("decision") == "NO_TRADE"
            and paper_payload.get("paper_fill_count") == 0
        )
        gates["ACTIVE_MARKET_RUNTIME_SMOKE_PASS"] = active_smoke_pass
        gates["CLOCK_CONFIDENCE_SUFFICIENT"] = event_clock_is_fresh
        if source_blocked:
            disposition = "SOURCE_ACCESS_BLOCKED"
        elif active_smoke_pass:
            disposition = "ACTIVE_MARKET_RUNTIME_SMOKE_PASS"
        elif transcript is not None and (
            (transcript.failure_code or "").startswith(("EVENT_HANDLER_FAILURE:", "VALIDATED_EVENT_"))
            or (event_decision_count > 0 and not lifecycle_safety_pass)
        ):
            disposition = "ENGINEERING_FAIL"
        elif (
            event_clock_quality is not None
            and event_clock_quality.get("validation") == "PASS"
            and event_clock_quality.get("freshness_pass") is False
        ):
            disposition = "MARKET_STATE_STALE"
        elif (
            transport_provenance == "DIRECT_PUBLIC"
            and transcript is not None
            and transcript.sequence_continuity_verified
            and clock_confidence_rejection_count > 0
        ):
            disposition = "CLOCK_CONFIDENCE_INSUFFICIENT"
        else:
            disposition = "OBSERVABILITY_INSUFFICIENT"
        quality["smoke_gaps"] = smoke_gaps
        quality["lifecycle_safety_pass"] = lifecycle_safety_pass
    elif observation_only_runtime:
        expected_channel = f"book.{instrument.instrument_name}.100ms" if instrument is not None else None
        source_blocked = any(item.http_status in {401, 403, 407, 429, 451} for item in client.requests) or (
            transcript is not None
            and (transcript.failure_code or "").startswith("SOURCE_ACCESS_BLOCKED_HTTP_")
        )
        auth_blocked = (
            transcript is not None
            and transcript.failure_code in {"AUTHORIZATION_EXPIRED", "AUTHORIZATION_EXPIRY"}
        ) or (error is not None and "authorization expired" in error.get("message", "").lower())
        event_rows = (
            [
                json.loads(line)
                for line in event_receipts_path.read_text(encoding="utf-8").splitlines()
                if line.strip()
            ]
            if event_receipts_path.is_file()
            else []
        )
        update_rows = [row for row in event_rows if row.get("frame_kind") == "book_change"]
        snapshot_rows = [row for row in event_rows if row.get("frame_kind") == "book_snapshot"]
        admitted_update_rows = [
            row
            for row in update_rows
            if row.get("observation_classification") == OBSERVED_UNQUALIFIED
            and row.get("actionability_classification") == ACTIONABILITY_BLOCKED
            and row.get("actionability_reason_codes") == ["CLOCK_DRIFT_BOUND_UNKNOWN"]
            and row.get("runtime_observation_status") == OBSERVED_UNQUALIFIED
            and row.get("sequence_continuity_status") == "CONTIGUOUS"
        ]
        snapshot_priming_valid = bool(
            snapshot_rows
            and all(
                row.get("observation_classification") == OBSERVED_UNQUALIFIED
                and row.get("actionability_classification") == ACTIONABILITY_BLOCKED
                and row.get("actionability_reason_codes") == ["SNAPSHOT_PRIMING_ONLY"]
                and row.get("runtime_observation_status") == OBSERVED_UNQUALIFIED
                for row in snapshot_rows
            )
        )
        invalid_rows = [
            row for row in event_rows if row.get("observation_classification") == OBSERVED_INVALID
        ]
        invalid_not_promoted = all(
            row.get("runtime_observation_status") is None
            and row.get("actionability_classification") == ACTIONABILITY_BLOCKED
            for row in invalid_rows
        )
        raw_frame_index_path = target / "raw-frame-index.jsonl"
        raw_frame_rows = (
            [
                json.loads(line)
                for line in raw_frame_index_path.read_text(encoding="utf-8").splitlines()
                if line.strip()
            ]
            if raw_frame_index_path.is_file()
            else []
        )
        raw_frame_hashes_match = bool(raw_frame_rows) and all(
            (target / str(row.get("path", ""))).is_file()
            and _sha256_file(target / str(row["path"])) == row.get("payload_sha256")
            for row in raw_frame_rows
        )
        selection_time_count = sum(
            item.method == "public/get_time" for item in client.requests
        )
        allowed_methods = {
            "public/get_instruments",
            "public/get_index_price",
            "public/get_time",
            "public/get_instrument",
        }
        lifecycle_accounting = (
            runtime_lifecycle_receipt.get("accounting", {})
            if runtime_lifecycle_receipt is not None
            else {}
        )
        smoke_gaps: list[str] = []
        if transport_provenance != "DIRECT_PUBLIC" or observation_provenance != REAL_PUBLIC_MARKET_OBSERVATION_LABEL:
            smoke_gaps.append("DIRECT_PUBLIC_OBSERVATION_NOT_ESTABLISHED")
        if instrument is None or not (target / "active-instrument-metadata.json").is_file():
            smoke_gaps.append("ACTIVE_INSTRUMENT_METADATA_MISSING")
        if transcript is None or websocket_session_attempts != 1:
            smoke_gaps.append("EXACTLY_ONE_WEBSOCKET_SESSION_NOT_VERIFIED")
        if transcript is not None and (
            transcript.channels != ((expected_channel,) if expected_channel else ())
            or transcript.channel != expected_channel
        ):
            smoke_gaps.append("UNEXPECTED_WEBSOCKET_CHANNELS")
        if transcript is None or not transcript.subscription_acknowledged:
            smoke_gaps.append("BOOK_SUBSCRIPTION_NOT_ACKNOWLEDGED")
        if transcript is None or transcript.snapshot_change_id is None or not snapshot_priming_valid:
            smoke_gaps.append("INITIAL_SNAPSHOT_PRIMING_NOT_PERSISTED")
        if transcript is None or transcript.incremental_update_count < 1 or not admitted_update_rows:
            smoke_gaps.append("NO_PERSISTED_CONTIGUOUS_INCREMENTAL_OBSERVATION")
        if transcript is None or not transcript.sequence_continuity_verified:
            smoke_gaps.append("BOOK_SEQUENCE_CONTINUITY_NOT_VERIFIED")
        if not invalid_not_promoted:
            smoke_gaps.append("INVALID_FRAME_PROMOTED_TO_VALID_OBSERVATION")
        if raw_ws_frame_count == 0 or raw_ws_frame_count != (transcript.received_message_count if transcript else -1):
            smoke_gaps.append("RAW_WEBSOCKET_FRAME_CAPTURE_INCOMPLETE")
        if len(raw_frame_rows) != raw_ws_frame_count or not raw_frame_hashes_match:
            smoke_gaps.append("RAW_WEBSOCKET_FRAME_HASH_OR_INDEX_MISMATCH")
        if not transcript or transcript.elapsed_seconds > MAX_SESSION_SECONDS:
            smoke_gaps.append("WEBSOCKET_HARD_TIME_CAP_NOT_VERIFIED")
        if len(client.requests) > MAX_REST_REQUESTS or any(item.method not in allowed_methods for item in client.requests):
            smoke_gaps.append("PUBLIC_REST_METHOD_OR_REQUEST_BUDGET_INVALID")
        if selection_time_count != 1 or clock_before is not None or event_clock_check_count != 0:
            smoke_gaps.append("UNEXPECTED_EVENT_CLOCK_QUALIFICATION_REQUEST")
        if event_attempt_count != 0 or event_decision_count != 0 or paper_payload.get("decision") != "NOT_RUN":
            smoke_gaps.append("STRATEGY_OR_PAPER_EVALUATION_WAS_ATTEMPTED")
        expected_persisted_event_rows = sum(
            row.get("runtime_observation_status") == OBSERVED_UNQUALIFIED for row in event_rows
        )
        if runtime_observation_persisted_count != expected_persisted_event_rows:
            smoke_gaps.append("RUNTIME_OBSERVATION_PERSISTENCE_COUNT_MISMATCH")
        if runtime_lifecycle_receipt is None or runtime_lifecycle_receipt.get("all_checks_pass") is not True:
            smoke_gaps.append("RESTART_DUPLICATE_HALT_OR_ZERO_RISK_RECONCILIATION_FAILED")
        if (
            lifecycle_accounting.get("initial_cash_usdc") != "100"
            or lifecycle_accounting.get("final_cash_usdc") != "100"
            or lifecycle_accounting.get("reserved_cash_usdc") != "0"
            or lifecycle_accounting.get("position_quantity_eth") != "0"
            or lifecycle_accounting.get("position_cost_basis_usdc") != "0"
            or lifecycle_accounting.get("position_risk_reservation_usdc") != "0"
            or lifecycle_accounting.get("open_positions_count") != 0
            or lifecycle_accounting.get("fees_paid_usdc") != "0"
            or lifecycle_accounting.get("realized_pnl_usdc") != "0"
            or lifecycle_accounting.get("aggregate_risk_exposure_usdc") != "0"
            or lifecycle_accounting.get("fill_event_count") != 0
            or lifecycle_accounting.get("open_orders_count") != 0
        ):
            smoke_gaps.append("PAPER_CASH_OR_RISK_INVARIANT_FAILED")
        observation_only_pass = bool(
            not smoke_gaps
            and error is None
            and not source_blocked
            and not auth_blocked
            and transcript is not None
            and transcript.failure_code is None
        )
        observation_only_receipt = {
            "mission_id": mission_id,
            "session_id": session_id,
            "market_data_provenance": observation_provenance,
            "experiment_purpose": "ENGINEERING_RUNTIME_ONLY",
            "instrument_name": instrument.instrument_name if instrument is not None else None,
            "public_rest_requests": len(client.requests),
            "public_get_time_requests_for_selection_only": selection_time_count,
            "event_clock_calibration_requests": event_clock_check_count,
            "websocket_sessions": websocket_session_attempts,
            "book_subscriptions": len(transcript.channels) if transcript is not None else 0,
            "raw_frames": raw_ws_frame_count,
            "raw_frame_hashes_match": raw_frame_hashes_match,
            "market_observation_count": len(event_rows),
            "persisted_observation_count": runtime_observation_persisted_count,
            "snapshot_priming_count": sum(row.get("frame_kind") == "book_snapshot" for row in event_rows),
            "incremental_update_count": len(update_rows),
            "persisted_incremental_update_count": len(admitted_update_rows),
            "observation_classification_counts": {
                OBSERVED_UNQUALIFIED: sum(
                    row.get("observation_classification") == OBSERVED_UNQUALIFIED for row in event_rows
                ),
                OBSERVED_INVALID: len(invalid_rows),
            },
            "actionability_classification_counts": {
                ACTIONABILITY_BLOCKED: sum(
                    row.get("actionability_classification") == ACTIONABILITY_BLOCKED for row in event_rows
                ),
                ACTIONABLE_VERIFIED: sum(
                    row.get("actionability_classification") == ACTIONABLE_VERIFIED for row in event_rows
                ),
            },
            "reason_code_counts": {
                reason: sum(
                    reason in (row.get("actionability_reason_codes") or []) for row in event_rows
                )
                for reason in {reason for row in event_rows for reason in row.get("actionability_reason_codes", [])}
            },
            "all_incremental_observations_unqualified_and_blocked": bool(admitted_update_rows)
            and len(admitted_update_rows) == len(update_rows),
            "invalid_observations_not_promoted": invalid_not_promoted,
            "strategy_evaluations": event_attempt_count,
            "paper_orders": lifecycle_accounting.get("open_orders_count", 0),
            "exchange_orders": 0,
            "fills": lifecycle_accounting.get("fill_event_count", 0),
            "paper_accounting": lifecycle_accounting,
            "runtime_lifecycle_checks_pass": bool(
                runtime_lifecycle_receipt and runtime_lifecycle_receipt.get("all_checks_pass") is True
            ),
            "acceptance_gaps": smoke_gaps,
            "verdict": (
                "OBSERVATION_ONLY_RUNTIME_PASS"
                if observation_only_pass
                else "SOURCE_ACCESS_BLOCKED"
                if source_blocked
                else "AUTHORIZATION_GATE_BLOCKED"
                if auth_blocked
                else "OBSERVABILITY_INSUFFICIENT"
            ),
        }
        gates["OBSERVATION_ONLY_RUNTIME_PASS"] = observation_only_pass
        gates["OBSERVATION_ACTIONABILITY_SEPARATION_VERIFIED"] = bool(
            admitted_update_rows
            and all(
                row.get("observation_classification") == OBSERVED_UNQUALIFIED
                and row.get("actionability_classification") == ACTIONABILITY_BLOCKED
                and row.get("actionability_reason_codes") == ["CLOCK_DRIFT_BOUND_UNKNOWN"]
                for row in admitted_update_rows
            )
        )
        quality["observation_only_acceptance_gaps"] = smoke_gaps
        quality["runtime_lifecycle_pass"] = bool(
            runtime_lifecycle_receipt and runtime_lifecycle_receipt.get("all_checks_pass") is True
        )
        if source_blocked:
            disposition = "SOURCE_ACCESS_BLOCKED"
        elif auth_blocked:
            disposition = "AUTHORIZATION_GATE_BLOCKED"
        elif observation_only_pass:
            disposition = "OBSERVATION_ONLY_RUNTIME_PASS"
        elif error is not None or (
            transcript is not None
            and (transcript.failure_code or "").startswith(("EVENT_HANDLER_FAILURE:", "VALIDATED_EVENT_"))
        ):
            disposition = "ENGINEERING_FAIL"
        else:
            disposition = "OBSERVABILITY_INSUFFICIENT"
    elif mission_id == MISSION_011_ID:
        expected_channel = f"book.{instrument.instrument_name}.100ms" if instrument is not None else None
        source_blocked = any(item.http_status in {401, 403, 407, 429, 451} for item in client.requests) or (
            transcript is not None
            and (transcript.failure_code or "").startswith("SOURCE_ACCESS_BLOCKED_HTTP_")
        )
        raw_files = list(raw_ws_directory.glob("*.bin")) if raw_ws_directory.exists() else []
        smoke_gaps: list[str] = []
        if transport_provenance != "DIRECT_PUBLIC":
            smoke_gaps.append("TRANSPORT_NOT_DIRECT_PUBLIC")
        if instrument is None or not (target / "active-instrument-metadata.json").is_file():
            smoke_gaps.append("ACTIVE_INSTRUMENT_METADATA_MISSING")
        if transcript is None or websocket_session_attempts != 1:
            smoke_gaps.append("EXACTLY_ONE_WEBSOCKET_SESSION_NOT_VERIFIED")
        if transcript is not None and (
            transcript.channels != ((expected_channel,) if expected_channel else ())
            or transcript.channel != expected_channel
        ):
            smoke_gaps.append("UNEXPECTED_WEBSOCKET_CHANNELS")
        if transcript is None or not transcript.subscription_acknowledged:
            smoke_gaps.append("BOOK_SUBSCRIPTION_NOT_ACKNOWLEDGED")
        if transcript is None or transcript.incremental_update_count < MISSION_011_TARGET_NO_TRADE_DECISIONS:
            smoke_gaps.append("THREE_CONTIGUOUS_INCREMENTAL_UPDATES_NOT_CAPTURED")
        if event_decision_count < MISSION_011_TARGET_NO_TRADE_DECISIONS:
            smoke_gaps.append("THREE_DURABLE_NO_TRADE_DECISIONS_NOT_CAPTURED")
        if transcript is None or transcript.elapsed_seconds > MAX_SESSION_SECONDS:
            smoke_gaps.append("WEBSOCKET_HARD_TIME_CAP_NOT_VERIFIED")
        if raw_ws_frame_count == 0 or raw_ws_frame_count != (transcript.received_message_count if transcript else -1):
            smoke_gaps.append("RAW_WEBSOCKET_FRAME_CAPTURE_INCOMPLETE")
        if len(raw_files) != raw_ws_frame_count:
            smoke_gaps.append("RAW_WEBSOCKET_FRAME_FILES_INCOMPLETE")
        if len(client.requests) > MAX_REST_REQUESTS or any(
            item.method not in {"public/get_instruments", "public/get_index_price", "public/get_time", "public/get_instrument"}
            for item in client.requests
        ):
            smoke_gaps.append("PUBLIC_RPC_METHOD_OR_REQUEST_BUDGET_INVALID")
        if paper_payload.get("decision") != "NO_TRADE" or paper_payload.get("paper_fill_count") != 0:
            smoke_gaps.append("NORMAL_MODE_NO_TRADE_OR_ZERO_FILL_INVARIANT_FAILED")
        if runtime_lifecycle_receipt is None or runtime_lifecycle_receipt.get("all_checks_pass") is not True:
            smoke_gaps.append("RESTART_DUPLICATE_HALT_OR_ACCOUNTING_CHECK_FAILED")
        gates["ACTIVE_MARKET_RUNTIME_SMOKE_PASS"] = (
            not smoke_gaps and error is None and not source_blocked
        )
        gates["EVENT_DRIVEN_GATE_VERIFIED"] = (
            gates["ACTIVE_MARKET_RUNTIME_SMOKE_PASS"]
            and event_decision_count >= MISSION_011_TARGET_NO_TRADE_DECISIONS
        )
        if source_blocked:
            disposition = "SOURCE_ACCESS_BLOCKED"
        elif gates["ACTIVE_MARKET_RUNTIME_SMOKE_PASS"]:
            disposition = "ACTIVE_MARKET_RUNTIME_SMOKE_PASS"
        elif (
            (
                event_last_record is not None
                and event_last_record.get("evaluation_status") == "PAPER_RUNTIME_FAILED_CLOSED"
            )
            or (
                transcript is not None
                and (transcript.failure_code or "").startswith(
                    ("EVENT_HANDLER_FAILURE:", "VALIDATED_EVENT_")
                )
            )
            or (
                event_decision_count >= MISSION_011_TARGET_NO_TRADE_DECISIONS
                and runtime_lifecycle_receipt is not None
                and runtime_lifecycle_receipt.get("all_checks_pass") is not True
            )
            or (error is not None and "candidate" not in error.get("message", "").lower())
        ):
            disposition = "ENGINEERING_FAIL"
        else:
            disposition = "OBSERVABILITY_INSUFFICIENT"
    else:
        disposition = "OPTIONS_PUBLIC_CYCLE_VERIFIED" if public_cycle_gate else (
            "INCONCLUSIVE" if snapshot_gate and not continuity_gate else (
                "BLOCKED" if error is not None or quality.get("verdict") in {"BLOCKED", "REJECTED"} else "INCONCLUSIVE"
            )
        )
    payload: dict[str, object] = {
        "mission_id": mission_id,
        "session_id": session_id,
        "market_data_provenance": (
            observation_provenance if active_runtime_smoke else None
        ),
        "experiment_purpose": "ENGINEERING_RUNTIME_ONLY" if active_runtime_smoke else None,
        "transport_provenance": transport_provenance,
        "authorization_expires_at_utc": authorization_expiry.isoformat().replace("+00:00", "Z"),
        "execution_deadline_basis": (
            "8_PUBLIC_REST_TIMEOUTS_PLUS_120_SECOND_WEBSOCKET_CAP"
            if observation_only_runtime
            else None
        ),
        "completed_at_utc": datetime.now(UTC).isoformat(timespec="microseconds").replace("+00:00", "Z"),
        "disposition": disposition,
        "repository": {
            "root": str(REPOSITORY_ROOT),
            "branch": preflight["branch"],
            "head": preflight["head"],
            "dirty_entry_count": preflight["dirty_entry_count"],
            "worktree_count": preflight["worktree_count"],
            "git_writes": False,
        },
        "mission_003_unresolved_reservation_sha256": reservation_hash,
        "selection_rule": "ETH_USDC_LINEAR_CALL_NEAREST_105PCT_EARLIEST_1D_7D_V1",
        "selection_cutoff_utc": (
            (datetime(1970, 1, 1, tzinfo=UTC) + timedelta(milliseconds=selection_cutoff_ms)).isoformat().replace("+00:00", "Z")
            if selection_cutoff_ms is not None else None
        ),
        "selected_instrument": _instrument_payload(instrument) if instrument is not None else None,
        "candidate_freeze_path": str(target / "candidate-freeze.json") if candidate is not None else None,
        "candidate_frozen_before_option_quote": (target / "candidate-freeze.json").is_file(),
        "market_quality": quality,
        "gates": gates,
        "economic_diagnostic": economic,
        "paper_evaluation": paper_payload,
        "paper_account": account_payload,
        "rest_request_count": len(client.requests),
        "rest_response_body_bytes": client.total_body_bytes,
        "rest_inventory_body_bytes": client.requests[0].body_bytes if client.requests else 0,
        "rest_request_receipts_path": str(target / "rest-request-receipts.json") if client.requests else None,
        "websocket_transcript_path": str(target / "websocket-stream-transcript.json") if transcript else None,
        "websocket_transcript_sha256": transcript.transcript_sha256 if transcript else None,
        "causal_observation_path": str(target / "causal-observation.json") if causal_observation_hash else None,
        "causal_observation_sha256": causal_observation_hash,
        "source_identity_sha256": (
            event_snapshot.source_identity if event_driven and event_snapshot is not None else source_identity
        ),
        "root_cause_finding": (
            {
                "result": "PROVEN",
                "mechanism": "Mission 008 paper evaluation was reached only after the full WebSocket collector returned; the final-only age check rejected a previously fresh update.",
                "mission_008_evidence_directory": "F:/quant/reports/OV1_ETH_USDC_OPTIONS_BOOK_STREAM_008_20261104",
                "limitation": "Mission 008 retained per-frame timestamps and hashes but not full historical book depth for each update.",
            }
            if event_driven
            else None
        ),
        "mission_identity_finding": {
            "result": "PROVEN",
            "mission_009_stop": "candidate freeze rejected OV1_ETH_USDC_EVENT_DRIVEN_PAPER_GATE_009 before the freeze receipt, selected-instrument detail, and WebSocket subscription",
            "mechanism": "freeze, snapshot evidence, and paper adapter duplicated exact mission-ID allowlists; selection-rule equivalence did not imply authorization at each independent boundary",
            "repair": "shared explicit mission evidence allowlist now includes Mission 010; stream and event evaluation use separate exact allowlists; unknown IDs remain rejected",
            "mission_009_evidence_directory": "F:/quant/reports/OV1_ETH_USDC_EVENT_DRIVEN_PAPER_GATE_009_20261104",
        },
        "event_pipeline_finding": {
            "result": "PROVEN",
            "mechanism": "The receive-loop callback wrote the durable journal entry but its paper, account, and economics assignments remained local to the callback, leaving the outer closeout gate at NOT_RUN and INCONCLUSIVE.",
            "repair": "The callback now declares the persisted result fields nonlocal; the end-to-end fixture verifies a durable NO_TRADE reaches the closeout and account report.",
        },
        "event_evaluation_receipts_path": str(event_receipts_path) if event_receipts_path.is_file() else None,
        "paper_journal_path": str(target / "paper-journal.sqlite3") if (target / "paper-journal.sqlite3").is_file() else None,
        "runtime_safety_database_path": str(runtime_database_path) if runtime_database_path.is_file() else None,
        "runtime_lifecycle_receipt": runtime_lifecycle_receipt,
        "observation_only_runtime": observation_only_receipt,
        "websocket_session_attempts": websocket_session_attempts,
        "raw_websocket_frame_count": raw_ws_frame_count,
        "durable_no_trade_decision_count": event_decision_count,
        "error": error,
        "evidence_directory": str(target),
        "prohibitions_observed": {
            "private_api_calls": 0,
            "exchange_orders": 0,
            "wallet_operations": 0,
            "paid_spend_usd": "0",
            "m033_oos_access": False,
            "git_stage_commit_push_pr_merge": False,
            "deployment": False,
        },
    }
    if active_runtime_smoke:
        artifact_paths = [
            target / "preflight.json",
            target / "active-instrument-metadata.json",
            target / "candidate-freeze.json",
            target / "rest-request-receipts.json",
            target / "raw-frame-index.jsonl",
            target / "stream-event-evaluations.jsonl",
            target / "websocket-stream-transcript.json",
            target / "paper-journal-snapshot.sqlite3",
            target / "runtime-safety-snapshot.sqlite3",
            target / "runtime-lifecycle-receipt.json",
            target / "clock-calibration-timeline.json",
        ]
        if observation_only_runtime:
            artifact_paths.append(target / "observation-only-runtime-smoke-receipt.json")
        artifact_hashes = {
            path.name: _sha256_file(path)
            for path in artifact_paths
            if path.is_file()
        }
        clock_quality = quality.get("clock_quality")
        checked_event_age = (
            isinstance(clock_quality, dict)
            and clock_quality.get("event_age_at_evaluation_ms") is not None
        )
        freshness_validation = (
            "PASS"
            if isinstance(clock_quality, dict) and clock_quality.get("freshness_pass") is True
            else "FAIL"
            if checked_event_age
            else "NOT_VALIDATED"
        )
        smoke_receipt = {
            "schema_version": (
                "OV1_ETH_USDC_PUBLIC_OBSERVATION_ONLY_RUNTIME_SMOKE_V1"
                if observation_only_runtime
                else "OV1_ETH_USDC_PUBLIC_EVENT_AGE_CLOCK_TELEMETRY_SMOKE_V1"
                if clock_telemetry_only
                else "OV1_ETH_USDC_ACTIVE_CONTRACT_RUNTIME_SMOKE_V1"
            ),
            "mission_id": mission_id,
            "session_id": session_id,
            "verdict": disposition,
            "market_data_provenance": observation_provenance,
            "experiment_purpose": "ENGINEERING_RUNTIME_ONLY",
            "strategy_mode": "NO_TRADE",
            "paper_account_isolated": True,
            "selected_instrument": _instrument_payload(instrument) if instrument is not None else None,
            "selection_cutoff_utc": payload.get("selection_cutoff_utc"),
            "network": {
                "public_json_rpc_attempt_count": len(client.requests),
                "public_json_rpc_methods": [item.method for item in client.requests],
                "public_json_rpc_requests": [
                    {
                        "method": item.method,
                        "request_url": item.request_url,
                        "requested_at_utc": item.requested_at_utc,
                        "received_at_utc": item.received_at_utc,
                        "http_status": item.http_status,
                        "response_sha256": item.body_sha256,
                        "retry_count": item.retry_count,
                        "redirect_followed": item.redirect_followed,
                    }
                    for item in client.requests
                ],
                "websocket_session_attempt_count": websocket_session_attempts,
                "websocket_subscription_count": int(
                    transcript is not None and transcript.subscription_sent_at_utc is not None
                ),
                "websocket_channels": list(transcript.channels) if transcript is not None else [],
                "websocket_session_elapsed_seconds": transcript.elapsed_seconds if transcript is not None else None,
                "websocket_connection_opened_at_utc": transcript.connection_opened_at_utc if transcript else None,
                "websocket_subscription_sent_at_utc": transcript.subscription_sent_at_utc if transcript else None,
                "websocket_connection_closed_at_utc": transcript.connection_closed_at_utc if transcript else None,
                "websocket_stop_reason": transcript.stop_reason if transcript else None,
            },
            "market_events": {
                "received": transcript.received_message_count if transcript is not None else 0,
                "raw_payloads_preserved": raw_ws_frame_count,
                "validated_snapshot_change_id": transcript.snapshot_change_id if transcript else None,
                "accepted_incremental_updates": transcript.incremental_update_count if transcript else 0,
                "final_change_id": transcript.final_change_id if transcript else None,
                "durable_no_trade_decisions": event_decision_count,
                "clock_validation": quality.get("clock_validation"),
                "clock_confidence": (
                    quality.get("clock_quality", {}).get("clock_confidence")
                    if isinstance(quality.get("clock_quality"), dict)
                    else quality.get("clock_validation")
                ),
                "freshness_validation": freshness_validation,
                "sequence_validation": quality.get("sequence_status"),
                "event_timeline_path": "stream-event-evaluations.jsonl",
                "raw_frame_index_path": "raw-frame-index.jsonl",
                "event_clock_check_count": quality.get("event_clock_check_count"),
                "clock_confidence_rejection_count": quality.get("clock_confidence_rejection_count"),
                "clock_calibration_diagnostic": quality.get("clock_calibration_diagnostic"),
                "clock_calibration_timeline_path": (
                    "clock-calibration-timeline.json" if clock_telemetry_only else None
                ),
                "strategy_evaluations": event_attempt_count,
                "observation_only_contract": observation_only_receipt,
            },
            "paper_account": runtime_lifecycle_receipt.get("accounting") if runtime_lifecycle_receipt else account_payload,
            "restart_duplicate_and_halt": runtime_lifecycle_receipt,
            "source_access_blocked": disposition == "SOURCE_ACCESS_BLOCKED",
            "no_exchange_orders": True,
            "no_wallet_operations": True,
            "no_alpha_cohort_admission": True,
            "not_paper_engine_ready": True,
            "artifact_sha256": artifact_hashes,
            "unresolved_gaps": quality.get("reason_codes", []),
        }
        if observation_only_runtime:
            _write_json(target / "observation-only-runtime-smoke-receipt.json", smoke_receipt, exclusive=True)
            payload["observation_only_runtime_smoke"] = smoke_receipt
        else:
            _write_json(target / "active-market-runtime-smoke-receipt.json", smoke_receipt, exclusive=True)
            payload["active_market_runtime_smoke"] = smoke_receipt
    closeout_hash = _write_json(target / "mission-closeout.json", payload, exclusive=True)
    report = _report(payload, mission_id=mission_id)
    if observation_only_runtime and observation_only_receipt is not None:
        report = report.rstrip() + "\n\n## Observation-only runtime result\n\n" + "\n".join(
            (
                f"- Verdict: `{observation_only_receipt['verdict']}`.",
                f"- Persisted observations: `{observation_only_receipt['persisted_observation_count']}`; "
                f"incremental updates: `{observation_only_receipt['persisted_incremental_update_count']}`.",
                f"- Strategy evaluations: `{observation_only_receipt['strategy_evaluations']}`; "
                f"event clock calibration requests: `{observation_only_receipt['event_clock_calibration_requests']}`.",
                f"- Actionability: `{observation_only_receipt['actionability_classification_counts']}`; "
                f"reasons: `{observation_only_receipt['reason_code_counts']}`.",
                f"- Acceptance gaps: `{observation_only_receipt['acceptance_gaps']}`.",
                "- Evidence detail: `observation-only-runtime-smoke-receipt.json`.",
            )
        ) + "\n"
    report_hash = _write_text(target / "report.md", report, exclusive=True)
    manifest_hash, verified_count = _write_manifest(target)
    payload["evidence_integrity"] = {
        "closeout_sha256": closeout_hash,
        "report_sha256": report_hash,
        "manifest_sha256": manifest_hash,
        "manifest_verified_file_count": verified_count,
    }
    # The closeout is already immutable and hash-listed; the manifest is the final receipt.
    return payload


def run_mission_009(
    output_dir: Path,
    *,
    owner_authorization_confirmed: bool,
    explicit_public_stream_invocation: bool,
    settings: EthUsdcPaperSettings | None = None,
) -> dict[str, object]:
    """Run the exact Mission 009 one-shot with event-time paper evaluation."""
    return run_mission_008(
        output_dir,
        owner_authorization_confirmed=owner_authorization_confirmed,
        explicit_public_stream_invocation=explicit_public_stream_invocation,
        settings=settings,
        mission_id=MISSION_009_ID,
        event_driven=True,
    )


def run_mission_010(
    output_dir: Path,
    *,
    owner_authorization_confirmed: bool,
    explicit_public_stream_invocation: bool,
    settings: EthUsdcPaperSettings | None = None,
    public_rpc_opener_factory: Callable[..., Any] | None = None,
    websocket_connect: Callable[..., Any] | None = None,
) -> dict[str, object]:
    """Run Mission 010 with exact identity and event-time evaluation contracts."""
    return run_mission_008(
        output_dir,
        owner_authorization_confirmed=owner_authorization_confirmed,
        explicit_public_stream_invocation=explicit_public_stream_invocation,
        settings=settings,
        mission_id=MISSION_010_ID,
        event_driven=True,
        public_rpc_opener_factory=public_rpc_opener_factory,
        websocket_connect=websocket_connect,
    )


def run_active_contract_readonly_paper_runtime_smoke_001(
    output_dir: Path,
    *,
    owner_authorization_confirmed: bool,
    explicit_public_stream_invocation: bool,
    settings: EthUsdcPaperSettings | None = None,
    public_rpc_opener_factory: Callable[..., Any] | None = None,
    websocket_connect: Callable[..., Any] | None = None,
) -> dict[str, object]:
    """Run one active-contract public-book runtime smoke under Mission 011."""
    return run_mission_008(
        output_dir,
        owner_authorization_confirmed=owner_authorization_confirmed,
        explicit_public_stream_invocation=explicit_public_stream_invocation,
        settings=settings,
        mission_id=MISSION_011_ID,
        event_driven=True,
        public_rpc_opener_factory=public_rpc_opener_factory,
        websocket_connect=websocket_connect,
    )


def run_public_event_age_clock_telemetry_smoke_002(
    output_dir: Path,
    *,
    owner_authorization_confirmed: bool,
    explicit_public_stream_invocation: bool,
    settings: EthUsdcPaperSettings | None = None,
    public_rpc_opener_factory: Callable[..., Any] | None = None,
    websocket_connect: Callable[..., Any] | None = None,
) -> dict[str, object]:
    """Run the bounded Mission 002 public event-age and clock telemetry smoke."""
    return run_mission_008(
        output_dir,
        owner_authorization_confirmed=owner_authorization_confirmed,
        explicit_public_stream_invocation=explicit_public_stream_invocation,
        settings=settings,
        mission_id=MISSION_012_ID,
        event_driven=True,
        public_rpc_opener_factory=public_rpc_opener_factory,
        websocket_connect=websocket_connect,
    )


def run_prospective_causal_capture_001(
    output_dir: Path,
    *,
    owner_authorization_confirmed: bool,
    explicit_public_stream_invocation: bool,
    settings: EthUsdcPaperSettings | None = None,
    public_rpc_opener_factory: Callable[..., Any] | None = None,
    websocket_connect: Callable[..., Any] | None = None,
) -> dict[str, object]:
    """Run the distinct, not-before-gated ETH_USDC causal capture package."""
    return run_mission_008(
        output_dir,
        owner_authorization_confirmed=owner_authorization_confirmed,
        explicit_public_stream_invocation=explicit_public_stream_invocation,
        settings=settings,
        mission_id=MISSION_001_ID,
        event_driven=True,
        public_rpc_opener_factory=public_rpc_opener_factory,
        websocket_connect=websocket_connect,
    )


def run_public_observation_only_runtime_smoke_001(
    output_dir: Path,
    *,
    owner_authorization_confirmed: bool,
    explicit_public_stream_invocation: bool,
    settings: EthUsdcPaperSettings | None = None,
    public_rpc_opener_factory: Callable[..., Any] | None = None,
    websocket_connect: Callable[..., Any] | None = None,
) -> dict[str, object]:
    """Run one bounded public observation-only session through the existing collector."""
    return run_mission_008(
        output_dir,
        owner_authorization_confirmed=owner_authorization_confirmed,
        explicit_public_stream_invocation=explicit_public_stream_invocation,
        settings=settings,
        mission_id=ETH_USDC_OBSERVATION_ONLY_RUNTIME_MISSION_ID,
        event_driven=True,
        public_rpc_opener_factory=public_rpc_opener_factory,
        websocket_connect=websocket_connect,
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path, required=True, help="new evidence directory outside the repository")
    parser.add_argument(
        "--confirm-owner-authorized-book-stream-008",
        action="store_true",
        help="confirm the exact Mission 008 owner grant",
    )
    parser.add_argument(
        "--run-one-public-websocket-session",
        action="store_true",
        help="explicitly invoke the single bounded public WebSocket observation",
    )
    parser.add_argument(
        "--prospective-causal-capture-001",
        action="store_true",
        help="invoke the separately authorized prospective capture (returns WAITING before its cutoff)",
    )
    parser.add_argument(
        "--confirm-owner-authorized-prospective-causal-capture-001",
        action="store_true",
        help="confirm the exact Mission 001 owner authorization",
    )
    parser.add_argument(
        "--active-contract-readonly-paper-runtime-smoke-001",
        action="store_true",
        help="run the one bounded active-contract public book runtime smoke",
    )
    parser.add_argument(
        "--confirm-owner-authorized-active-contract-smoke-001",
        action="store_true",
        help="confirm the current exact Mission 011 grant",
    )
    parser.add_argument(
        "--public-event-age-clock-telemetry-smoke-002",
        action="store_true",
        help="run one bounded public event-age and clock telemetry smoke",
    )
    parser.add_argument(
        "--confirm-owner-authorized-public-event-age-clock-telemetry-smoke-002",
        action="store_true",
        help="confirm the exact Mission 002 owner grant",
    )
    parser.add_argument(
        "--public-observation-only-runtime-smoke-001",
        action="store_true",
        help="run one bounded observation-only public Options runtime smoke",
    )
    parser.add_argument(
        "--confirm-owner-authorized-public-observation-only-runtime-smoke-001",
        action="store_true",
        help="confirm the current mission's public read-only observation scope",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.public_observation_only_runtime_smoke_001:
        if not args.confirm_owner_authorized_public_observation_only_runtime_smoke_001:
            raise ValueError("the current public observation-only mission scope must be explicitly confirmed")
        result = run_public_observation_only_runtime_smoke_001(
            args.output_dir,
            owner_authorization_confirmed=True,
            explicit_public_stream_invocation=args.run_one_public_websocket_session,
        )
    elif args.public_event_age_clock_telemetry_smoke_002:
        if not args.confirm_owner_authorized_public_event_age_clock_telemetry_smoke_002:
            raise ValueError("the exact Mission 002 owner grant must be explicitly confirmed")
        result = run_public_event_age_clock_telemetry_smoke_002(
            args.output_dir,
            owner_authorization_confirmed=True,
            explicit_public_stream_invocation=args.run_one_public_websocket_session,
        )
    elif args.active_contract_readonly_paper_runtime_smoke_001:
        if not args.confirm_owner_authorized_active_contract_smoke_001:
            raise ValueError("the exact Mission 011 owner grant must be explicitly confirmed")
        result = run_active_contract_readonly_paper_runtime_smoke_001(
            args.output_dir,
            owner_authorization_confirmed=True,
            explicit_public_stream_invocation=args.run_one_public_websocket_session,
        )
    elif args.prospective_causal_capture_001:
        if not args.confirm_owner_authorized_prospective_causal_capture_001:
            raise ValueError("the distinct Mission 001 owner authorization must be explicitly confirmed")
        result = run_prospective_causal_capture_001(
            args.output_dir,
            owner_authorization_confirmed=True,
            explicit_public_stream_invocation=args.run_one_public_websocket_session,
        )
    else:
        if not args.confirm_owner_authorized_book_stream_008:
            raise ValueError("the exact Mission 008 owner grant must be explicitly confirmed")
        result = run_mission_008(
            args.output_dir,
            owner_authorization_confirmed=True,
            explicit_public_stream_invocation=args.run_one_public_websocket_session,
        )
    quality = result.get("market_quality", {})
    quality = quality if isinstance(quality, dict) else {}
    print(
        json.dumps(
            {
                "mission_id": result.get("mission_id"),
                "disposition": result.get("disposition"),
                "gates": result.get("gates", {}),
                "rest_request_count": result.get("rest_request_count", result.get("network_requests", 0)),
                "rest_response_body_bytes": result.get("rest_response_body_bytes", 0),
                "ws_messages": quality.get("received_message_count"),
                "ws_bytes": quality.get("received_payload_bytes"),
                "evidence_directory": result.get("evidence_directory"),
            },
            sort_keys=True,
        )
    )
    return 0 if result["disposition"] in {
        "OPTIONS_PUBLIC_CYCLE_VERIFIED",
        "CAUSAL_OBSERVATION_CAPTURED",
        "ACTIVE_MARKET_RUNTIME_SMOKE_PASS",
        "OBSERVATION_ONLY_RUNTIME_PASS",
        "WAITING_FOR_EVENT",
    } else 2


if __name__ == "__main__":
    raise SystemExit(main())
