"""Bounded, read-only adapter for retained offline paper evidence."""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import TypedDict, cast

from ov1.accounting.paper_ledger import (
    PaperJournal,
    PaperJournalIntegrityError,
    PaperJournalSnapshot,
    PaperPersistenceError,
)
from ov1.execution.paper import SYNTHETIC_FIXTURE_LABEL

_MAX_RUNS = 50
_MAX_JOURNAL_BYTES = 2 * 1024 * 1024
_MAX_EVIDENCE_BYTES = 2 * 1024 * 1024
_HASH_PATTERN = re.compile(r"^[0-9a-f]{64}$")


class DecisionRecord(TypedDict):
    occurred_at_utc: str
    quote_time_utc: str
    quote_id: str
    action: str
    reason_code: str
    provenance: str
    decision_id: str
    event_hash: str
    journal_sequence: str
    source_identity: str


class JournalEventRecord(TypedDict):
    sequence: int
    event_type: str
    occurred_at_utc: str
    command_id: str
    payload: dict[str, object]
    event_hash: str
    provenance: str


class PaperRunRecord(TypedDict):
    run_id: str
    session_id: str | None
    scenario: str | None
    journal_status: str
    provenance: str
    started_at_utc: str | None
    last_event_at_utc: str | None
    event_count: int | None
    fill_event_count: int | None
    reject_event_count: int | None
    decision_history_status: str
    decisions: list[DecisionRecord]
    risk_decisions_status: str
    accounting: dict[str, str | None]
    events: list[JournalEventRecord]
    error: str | None


class EvidenceRecord(TypedDict):
    artifact_id: str
    mission: str
    relative_path: str
    availability: str
    sha256: str | None
    size_bytes: int | None
    sidecar_status: str
    recorded_result: str
    evidence_meaning: str


class GateRecord(TypedDict):
    gate_id: str
    state: str
    basis: str


class RuntimeEventHistoryRecord(TypedDict):
    event_window_limit: int | None
    total_event_count: int | None
    history_truncated: bool | None
    availability: str
    counting_scope: str
    completeness: str


class ControlRoomReadModel(TypedDict):
    schema_version: str
    classification: str
    server_state: str
    current_run_id: str | None
    current_runtime: dict[str, object]
    current_run: PaperRunRecord | None
    runs: list[PaperRunRecord]
    runs_truncated: bool
    runtime_event_history: RuntimeEventHistoryRecord
    evidence: list[EvidenceRecord]
    gates: list[GateRecord]
    limitations: list[str]


class OfflineControlRoomAdapter:
    """Read only the offline app's session journals and fixed paper evidence receipts."""

    _EVIDENCE_FILES: tuple[tuple[str, str, str, str | None], ...] = (
        (
            "p1a-paper-loop",
            "OV1_P1A_AUTONOMOUS_OFFLINE_PAPER_LOOP",
            "OV1_P1A_AUTONOMOUS_OFFLINE_PAPER_LOOP/OV1_P1A_AUTONOMOUS_OFFLINE_PAPER_LOOP_EVIDENCE_RECEIPT.json",
            "OV1_P1A_AUTONOMOUS_OFFLINE_PAPER_LOOP/OV1_P1A_AUTONOMOUS_OFFLINE_PAPER_LOOP_EVIDENCE_RECEIPT.json.sha256",
        ),
        (
            "p1i-verification",
            "OV1_P1I_OFFLINE_PAPER_OPERATOR_UX_CLOSURE",
            "OV1_P1I_OFFLINE_PAPER_OPERATOR_UX_CLOSURE/verification.json",
            None,
        ),
        (
            "p1j-browser-acceptance",
            "OV1_P1J_OFFLINE_BROWSER_ACCEPTANCE",
            "OV1_P1K_OFFLINE_SYNTHETIC_SOAK_20261021/p1j-retained/edge-verified-run-03/p1j-final-evidence-receipt.json",
            "OV1_P1K_OFFLINE_SYNTHETIC_SOAK_20261021/p1j-retained/edge-verified-run-03/p1j-final-evidence-receipt.sha256",
        ),
        (
            "p1k-synthetic-soak",
            "OV1_P1K_OFFLINE_SYNTHETIC_SOAK_20261021",
            "OV1_P1K_OFFLINE_SYNTHETIC_SOAK_20261021/p1k-final-soak-receipt.json",
            "OV1_P1K_OFFLINE_SYNTHETIC_SOAK_20261021/p1k-final-soak-receipt.json.sha256",
        ),
    )

    def __init__(self, sessions_root: Path, evidence_root: Path) -> None:
        self.sessions_root = Path(sessions_root)
        self.evidence_root = Path(evidence_root)

    def read(
        self,
        runtime_status: Mapping[str, object],
        runtime_events: Sequence[Mapping[str, str]],
        *,
        event_history_metadata: Mapping[str, object] | None = None,
    ) -> ControlRoomReadModel:
        status = dict(runtime_status)
        supplied_history = event_history_metadata
        if supplied_history is None:
            embedded_history = status.get("runtime_event_history")
            if isinstance(embedded_history, Mapping):
                supplied_history = embedded_history
        event_history = self._event_history_record(runtime_events, supplied_history)
        current_session = _optional_string(status.get("session_id"))
        current_runtime = self._current_runtime(status)
        runs, truncated = self._read_runs(runtime_events, current_session, status, event_history)
        current_run = next((run for run in runs if run["session_id"] == current_session), None)
        return {
            "schema_version": "ov1.control_room.v1",
            "classification": "SYNTHETIC_FIXTURE / NO_TRADE",
            "server_state": "SERVER_ONLINE",
            "current_run_id": current_run["run_id"] if current_run else None,
            "current_runtime": current_runtime,
            "current_run": current_run,
            "runs": runs,
            "runs_truncated": truncated,
            "runtime_event_history": event_history,
            "evidence": self._read_evidence(),
            "gates": self._gates(status),
            "limitations": [
                (
                    "This view contains offline synthetic paper records only; it is not market "
                    "evidence or strategy acceptance."
                ),
                (
                    "Decision records are read from at most event_window_limit rows in the "
                    "runtime_events table. total_event_count counts all rows in that table, "
                    "not paper-journal events or rows for one run. When history_truncated is "
                    "true, a missing decision is UNKNOWN because older rows may contain it."
                ),
                (
                    "The runtime does not persist a separate quantitative risk-decision stream; "
                    "that gate is UNKNOWN unless a source record appears in a journal event."
                ),
                (
                    "Retained receipt hashes are local integrity observations; they do not "
                    "independently prove the truth of the receipt's claims."
                ),
            ],
        }

    @staticmethod
    def _current_runtime(status: Mapping[str, object]) -> dict[str, object]:
        replay = status.get("paper_replay")
        replay_record = dict(replay) if isinstance(replay, Mapping) else {}
        evaluation = status.get("model_evaluation")
        evaluation_record = dict(evaluation) if isinstance(evaluation, Mapping) else {}
        return {
            "mode": status.get("mode", "UNKNOWN"),
            "paper_state": status.get("paper_state", "UNKNOWN"),
            "runtime_state": status.get("state", "UNKNOWN"),
            "replay": replay_record,
            "scenario": status.get("scenario", "UNKNOWN"),
            "session_id": status.get("session_id", "UNKNOWN"),
            "market_data_source": status.get("market_data_source", "UNKNOWN"),
            "market_data_source_identity": status.get("market_data_source_identity", "UNKNOWN"),
            "paper_authority": status.get("paper_authority", "UNKNOWN"),
            "live_trading_enabled": status.get("live_trading_enabled", "UNKNOWN"),
            "owner_live_authorized": status.get("owner_live_authorized", "UNKNOWN"),
            "private_execution": status.get("private_execution", "UNKNOWN"),
            "emergency_stop_latched": status.get("emergency_stop_latched", "UNKNOWN"),
            "decision_history_status": status.get("decision_history_status", "UNKNOWN"),
            "latest_recorded_decision": evaluation_record,
        }

    @staticmethod
    def _event_history_record(
        runtime_events: Sequence[Mapping[str, str]],
        metadata: Mapping[str, object] | None,
    ) -> RuntimeEventHistoryRecord:
        unknown: RuntimeEventHistoryRecord = {
            "event_window_limit": None,
            "total_event_count": None,
            "history_truncated": None,
            "availability": "UNKNOWN",
            "counting_scope": (
                "All rows in the runtime-safety database's runtime_events table; "
                "not paper-journal events and not a per-run count."
            ),
            "completeness": "UNKNOWN",
        }
        if metadata is None:
            return unknown
        if metadata.get("availability") == "UNAVAILABLE":
            return {
                **unknown,
                "event_window_limit": 200,
                "availability": "UNAVAILABLE",
            }
        limit = metadata.get("event_window_limit")
        total = metadata.get("total_event_count")
        truncated = metadata.get("history_truncated")
        if (
            type(limit) is not int
            or not 1 <= limit <= 200
            or type(total) is not int
            or total < len(runtime_events)
            or len(runtime_events) > limit
            or type(truncated) is not bool
            or truncated != (total > len(runtime_events))
        ):
            return unknown
        return {
            "event_window_limit": limit,
            "total_event_count": total,
            "history_truncated": truncated,
            "availability": "AVAILABLE",
            "counting_scope": unknown["counting_scope"],
            "completeness": "TRUNCATED" if truncated else "COMPLETE",
        }

    def _read_runs(
        self,
        runtime_events: Sequence[Mapping[str, str]],
        current_session: str | None,
        runtime_status: Mapping[str, object],
        event_history: RuntimeEventHistoryRecord,
    ) -> tuple[list[PaperRunRecord], bool]:
        root = self._safe_root(self.sessions_root)
        if root is None:
            return [], False
        current_run_id = self._current_run_id(root, runtime_status.get("journal_path"))
        try:
            candidates = sorted(
                (path for path in root.iterdir() if _is_reparse_point(path) or path.is_dir()),
                key=lambda path: path.name,
                reverse=True,
            )
        except OSError:
            return [], False
        truncated = len(candidates) > _MAX_RUNS
        records: list[PaperRunRecord] = []
        for directory in candidates[:_MAX_RUNS]:
            records.append(
                self._read_run(
                    directory,
                    root,
                    runtime_events,
                    current_session,
                    current_run_id,
                    runtime_status,
                    event_history,
                )
            )
        records.sort(
            key=lambda record: (
                record["last_event_at_utc"] or "",
                record["run_id"],
            ),
            reverse=True,
        )
        return records, truncated

    def _read_run(
        self,
        directory: Path,
        root: Path,
        runtime_events: Sequence[Mapping[str, str]],
        current_session: str | None,
        current_run_id: str | None,
        runtime_status: Mapping[str, object],
        event_history: RuntimeEventHistoryRecord,
    ) -> PaperRunRecord:
        base: PaperRunRecord = {
            "run_id": directory.name,
            "session_id": None,
            "scenario": None,
            "journal_status": "UNAVAILABLE",
            "provenance": "UNKNOWN",
            "started_at_utc": None,
            "last_event_at_utc": None,
            "event_count": None,
            "fill_event_count": None,
            "reject_event_count": None,
            "decision_history_status": "UNKNOWN",
            "decisions": [],
            "risk_decisions_status": "UNKNOWN_NOT_PERSISTED_SEPARATELY",
            "accounting": {
                "initial_cash": None,
                "cash_balance": None,
                "position_quantity": None,
                "cost_basis": None,
                "realized_fixture_pnl": None,
                "net_pnl_if_flat": None,
                "synthetic_fees": None,
                "completed_round_trips": None,
                "canonical_capital_tier": "UNKNOWN",
                "canonical_capital_tier_reason": (
                    "Canonical tiers are USD-denominated; no USDC/USD conversion is configured. "
                    "No risk budget is inferred."
                ),
            },
            "events": [],
            "error": None,
        }
        if _is_reparse_point(directory):
            base["error"] = "run directory is a reparse point"
            return base
        is_current_run = directory.name == current_run_id
        if is_current_run:
            base["session_id"] = current_session
        resolved_directory = directory.resolve(strict=True)
        if not _contained(root, resolved_directory):
            base["error"] = "run directory is outside the configured sessions root"
            return base
        database = directory / "paper.sqlite3"
        if _is_reparse_point(database) or not database.is_file():
            base["error"] = "paper journal file is missing or unsafe"
            return base
        try:
            resolved_database = database.resolve(strict=True)
            if (
                not _contained(root, resolved_database)
                or resolved_database.stat().st_size > _MAX_JOURNAL_BYTES
            ):
                base["error"] = "paper journal is outside its root or exceeds the read limit"
                return base
            snapshot = PaperJournal.read_only_snapshot(resolved_database)
        except PaperJournalIntegrityError:
            base["journal_status"] = "CORRUPT"
            base["error"] = "paper journal integrity verification failed"
            return base
        except (PaperPersistenceError, OSError, ValueError):
            base["error"] = "paper journal is unavailable"
            return base
        return self._run_record(
            directory.name,
            snapshot,
            runtime_events,
            current_session,
            runtime_status,
            event_history,
        )

    @staticmethod
    def _current_run_id(root: Path, raw_journal_path: object) -> str | None:
        if not isinstance(raw_journal_path, str) or not raw_journal_path:
            return None
        path = Path(raw_journal_path)
        if path.name != "paper.sqlite3" or not _safe_path_chain(root, path):
            return None
        try:
            resolved = path.resolve(strict=False)
        except OSError:
            return None
        if not _contained(root, resolved):
            return None
        return resolved.parent.name

    @staticmethod
    def _run_record(
        run_id: str,
        snapshot: PaperJournalSnapshot,
        runtime_events: Sequence[Mapping[str, str]],
        current_session: str | None,
        runtime_status: Mapping[str, object],
        event_history: RuntimeEventHistoryRecord,
    ) -> PaperRunRecord:
        record: PaperRunRecord = {
            "run_id": run_id,
            "session_id": None,
            "scenario": None,
            "journal_status": snapshot.status,
            "provenance": "UNKNOWN",
            "started_at_utc": None,
            "last_event_at_utc": None,
            "event_count": len(snapshot.events),
            "fill_event_count": 0,
            "reject_event_count": 0,
            "decision_history_status": "UNKNOWN",
            "decisions": [],
            "risk_decisions_status": "UNKNOWN_NOT_PERSISTED_SEPARATELY",
            "accounting": {
                "initial_cash": None,
                "cash_balance": None,
                "position_quantity": None,
                "cost_basis": None,
                "realized_fixture_pnl": None,
                "net_pnl_if_flat": None,
                "synthetic_fees": None,
                "completed_round_trips": None,
                "canonical_capital_tier": "UNKNOWN",
                "canonical_capital_tier_reason": (
                    "Canonical tiers are USD-denominated; no USDC/USD conversion is configured. "
                    "No risk budget is inferred."
                ),
            },
            "events": [],
            "error": None,
        }
        state = snapshot.state
        if state is None:
            return record
        session_id = state.session_id
        fixture_id = state.fixture_id
        record["session_id"] = session_id
        record["scenario"] = _scenario_from_fixture(fixture_id)
        record["provenance"] = (
            SYNTHETIC_FIXTURE_LABEL
            if all(
                _event_provenance(event.payload_json) == SYNTHETIC_FIXTURE_LABEL
                for event in snapshot.events
            )
            else "UNKNOWN"
        )
        record["started_at_utc"] = snapshot.events[0].occurred_at_utc if snapshot.events else None
        record["last_event_at_utc"] = state.last_event_at_utc
        record["fill_event_count"] = sum(
            event.event_type in {"PAPER_BUY_OPEN", "PAPER_SELL_CLOSE"} for event in snapshot.events
        )
        record["reject_event_count"] = sum(
            "REJECT" in event.event_type.upper() for event in snapshot.events
        )
        record["accounting"] = {
            "initial_cash": format(state.initial_cash, "f"),
            "cash_balance": format(state.cash_balance, "f"),
            "position_quantity": format(state.position_quantity, "f"),
            "cost_basis": format(state.cost_basis, "f"),
            "realized_fixture_pnl": format(state.realized_pnl, "f"),
            "net_pnl_if_flat": (
                format(state.net_pnl_if_flat, "f") if state.net_pnl_if_flat is not None else None
            ),
            "synthetic_fees": format(state.fees_paid, "f"),
            "completed_round_trips": str(state.completed_round_trips),
            "canonical_capital_tier": "UNKNOWN",
            "canonical_capital_tier_reason": (
                "Canonical tiers are USD-denominated; no USDC/USD conversion is configured. "
                "No risk budget is inferred."
            ),
        }
        record["events"] = [
            {
                "sequence": event.sequence,
                "event_type": event.event_type,
                "occurred_at_utc": event.occurred_at_utc,
                "command_id": event.command_id,
                "payload": _json_object(event.payload_json),
                "event_hash": event.event_hash,
                "provenance": _event_provenance(event.payload_json),
            }
            for event in snapshot.events
        ]
        journal_trace = runtime_status.get("decision_trace")
        journal_trace_entries = cast(
            list[object], journal_trace if isinstance(journal_trace, list) else []
        )
        fixture_source_identity = runtime_status.get("paper_fixture_source_identity")
        journal_trace_authoritative = (
            session_id == current_session
            and runtime_status.get("mode") == "OFFLINE_PAPER"
            and isinstance(journal_trace, list)
            and isinstance(fixture_source_identity, str)
            and re.fullmatch(r"[0-9a-f]{64}", fixture_source_identity) is not None
        )
        decisions: list[DecisionRecord] = []
        if journal_trace_authoritative:
            for item in journal_trace_entries:
                if not isinstance(item, Mapping):
                    continue
                decisions.append(
                    {
                        "occurred_at_utc": _string_or_unknown(item.get("occurred_at_utc")),
                        "quote_time_utc": _string_or_unknown(item.get("quote_time_utc")),
                        "quote_id": _string_or_unknown(item.get("quote_id")),
                        "action": _string_or_unknown(item.get("action")),
                        "reason_code": _string_or_unknown(item.get("reason_code")),
                        "provenance": _string_or_unknown(item.get("provenance")),
                        "decision_id": _string_or_unknown(item.get("decision_id")),
                        "event_hash": _string_or_unknown(item.get("event_hash")),
                        "journal_sequence": _string_or_unknown(item.get("journal_sequence")),
                        "source_identity": _string_or_unknown(item.get("source_identity")),
                    }
                )
            decisions.sort(key=lambda item: item["occurred_at_utc"])
        else:
            decisions = _decisions_for_session(runtime_events, session_id)
        record["decisions"] = decisions
        if decisions:
            record["decision_history_status"] = (
                "AVAILABLE_HASH_LINKED_PAPER_JOURNAL"
                if journal_trace_authoritative
                else "AVAILABLE_BOUNDED_RUNTIME_EVENTS"
            )
        elif journal_trace_authoritative:
            record["decision_history_status"] = str(
                runtime_status.get("decision_history_status", "UNKNOWN")
            )
        elif event_history["completeness"] == "TRUNCATED":
            record["decision_history_status"] = "UNKNOWN_HISTORY_WINDOW_TRUNCATED"
        elif event_history["completeness"] == "COMPLETE":
            record["decision_history_status"] = (
                "NO_DECISIONS_RECORDED_YET"
                if journal_trace_authoritative
                or (
                    session_id == current_session
                    and isinstance(runtime_status.get("decision_trace"), list)
                )
                else "NO_DECISIONS_RECORDED"
            )
        else:
            record["decision_history_status"] = "UNKNOWN_HISTORY_COMPLETENESS"
        return record

    def _read_evidence(self) -> list[EvidenceRecord]:
        records: list[EvidenceRecord] = []
        for artifact_id, mission, relative, sidecar_relative in self._EVIDENCE_FILES:
            records.append(
                self._read_evidence_file(artifact_id, mission, relative, sidecar_relative)
            )
        return records

    def _read_evidence_file(
        self,
        artifact_id: str,
        mission: str,
        relative: str,
        sidecar_relative: str | None,
    ) -> EvidenceRecord:
        path = self.evidence_root / Path(relative)
        record: EvidenceRecord = {
            "artifact_id": artifact_id,
            "mission": mission,
            "relative_path": f"evidence/OV1-001/{relative.replace(chr(92), '/')}",
            "availability": "UNKNOWN",
            "sha256": None,
            "size_bytes": None,
            "sidecar_status": "NOT_CONFIGURED" if sidecar_relative is None else "UNKNOWN",
            "recorded_result": "UNKNOWN",
            "evidence_meaning": (
                "Receipt claims are historical records; hash agreement is not independent "
                "validation of those claims."
            ),
        }
        root = self._safe_root(self.evidence_root)
        if root is None or not _safe_path_chain(root, path):
            record["availability"] = "UNSAFE_OR_UNAVAILABLE"
            return record
        try:
            resolved = path.resolve(strict=True)
            if not _contained(root, resolved) or not resolved.is_file():
                record["availability"] = "UNSAFE_OR_UNAVAILABLE"
                return record
            size = resolved.stat().st_size
            if size > _MAX_EVIDENCE_BYTES:
                record["availability"] = "OVER_READ_LIMIT"
                return record
            raw = resolved.read_bytes()
        except OSError:
            record["availability"] = "MISSING_OR_UNAVAILABLE"
            return record
        digest = hashlib.sha256(raw).hexdigest()
        record["availability"] = "AVAILABLE"
        record["sha256"] = digest
        record["size_bytes"] = len(raw)
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, dict):
                result = parsed.get("result", parsed.get("status", "UNKNOWN"))
                if isinstance(result, str):
                    record["recorded_result"] = result
                else:
                    record["recorded_result"] = "UNKNOWN"
        except (json.JSONDecodeError, UnicodeDecodeError):
            record["recorded_result"] = "UNPARSEABLE_JSON"
            return record
        if sidecar_relative is None:
            return record
        sidecar = self.evidence_root / Path(sidecar_relative)
        if not _safe_path_chain(root, sidecar):
            record["sidecar_status"] = "UNSAFE_OR_UNAVAILABLE"
            return record
        try:
            sidecar_resolved = sidecar.resolve(strict=True)
            if not _contained(root, sidecar_resolved) or sidecar_resolved.stat().st_size > 512:
                record["sidecar_status"] = "UNSAFE_OR_UNAVAILABLE"
                return record
            expected = sidecar_resolved.read_text(encoding="ascii").strip().split()[0].lower()
        except (OSError, UnicodeError, IndexError):
            record["sidecar_status"] = "MISSING_OR_UNAVAILABLE"
            return record
        if not _HASH_PATTERN.fullmatch(expected):
            record["sidecar_status"] = "INVALID"
        else:
            record["sidecar_status"] = "MATCH" if expected == digest else "MISMATCH"
        return record

    @staticmethod
    def _gates(status: Mapping[str, object]) -> list[GateRecord]:
        source = status.get("market_data_source")
        authority = status.get("paper_authority")
        private_execution = status.get("private_execution")
        live = status.get("live_trading_enabled")
        owner_authorized = status.get("owner_live_authorized")
        e_stop = status.get("emergency_stop_latched")
        return [
            {
                "gate_id": "current_input_provenance",
                "state": str(source) if isinstance(source, str) else "UNKNOWN",
                "basis": (
                    "Current runtime status; this is a synthetic fixture when "
                    "SYNTHETIC_FIXTURE is reported."
                ),
            },
            {
                "gate_id": "paper_order_authority",
                "state": str(authority) if isinstance(authority, str) else "UNKNOWN",
                "basis": "Current runtime status; NO_TRADE is not exchange execution authority.",
            },
            {
                "gate_id": "private_execution",
                "state": (
                    str(private_execution) if isinstance(private_execution, str) else "UNKNOWN"
                ),
                "basis": "Current runtime capability declaration.",
            },
            {
                "gate_id": "live_trading_enabled",
                "state": "DISABLED" if live is False else "ENABLED" if live is True else "UNKNOWN",
                "basis": "Current runtime configuration status; no order capability is implied.",
            },
            {
                "gate_id": "owner_live_authorization",
                "state": (
                    "NOT_AUTHORIZED"
                    if owner_authorized is False
                    else "AUTHORIZED"
                    if owner_authorized is True
                    else "UNKNOWN"
                ),
                "basis": "Current runtime configuration status.",
            },
            {
                "gate_id": "emergency_stop",
                "state": (
                    "LATCHED" if e_stop is True else "NOT_LATCHED" if e_stop is False else "UNKNOWN"
                ),
                "basis": "Current persisted runtime status.",
            },
            {
                "gate_id": "market_source_rights_and_research_admission",
                "state": "UNKNOWN",
                "basis": (
                    "Not established by this local runtime snapshot; no permission is inferred "
                    "from technical accessibility."
                ),
            },
            {
                "gate_id": "frozen_s2_and_protected_oos",
                "state": "UNKNOWN",
                "basis": (
                    "Research governance is outside this runtime adapter and is not inspected "
                    "by this screen."
                ),
            },
        ]

    @staticmethod
    def _safe_root(path: Path) -> Path | None:
        try:
            if any(_is_reparse_point(ancestor) for ancestor in reversed((path, *path.parents))):
                return None
            resolved = path.resolve(strict=True)
            return resolved if resolved.is_dir() else None
        except OSError:
            return None


def _decisions_for_session(
    runtime_events: Sequence[Mapping[str, str]], session_id: str
) -> list[DecisionRecord]:
    decisions: list[DecisionRecord] = []
    for event in runtime_events:
        if event.get("kind") != "PAPER_DECISION":
            continue
        message = event.get("message", "")
        try:
            parsed = json.loads(message)
        except (json.JSONDecodeError, TypeError):
            continue
        if not isinstance(parsed, dict) or parsed.get("session_id") != session_id:
            continue
        decisions.append(
            {
                "occurred_at_utc": event.get("occurred_at_utc", "UNKNOWN"),
                "quote_time_utc": _string_or_unknown(parsed.get("quote_time_utc")),
                "quote_id": _string_or_unknown(parsed.get("quote_id")),
                "action": _string_or_unknown(parsed.get("action")),
                "reason_code": _string_or_unknown(parsed.get("reason_code")),
                "provenance": _string_or_unknown(parsed.get("provenance")),
                "decision_id": "UNKNOWN",
                "event_hash": "UNKNOWN",
                "journal_sequence": "UNKNOWN",
                "source_identity": _string_or_unknown(parsed.get("source_identity")),
            }
        )
    decisions.sort(key=lambda item: item["occurred_at_utc"])
    return decisions


def _json_object(payload_json: str) -> dict[str, object]:
    parsed = json.loads(payload_json)
    return parsed if isinstance(parsed, dict) else {}


def _event_provenance(payload_json: str) -> str:
    return _string_or_unknown(_json_object(payload_json).get("provenance"))


def _scenario_from_fixture(fixture_id: str) -> str | None:
    prefix = "offline-paper-v1-"
    if fixture_id.startswith(prefix):
        return fixture_id[len(prefix) :].upper().replace("-", "_")
    return None


def _optional_string(value: object) -> str | None:
    return value if isinstance(value, str) and value else None


def _string_or_unknown(value: object) -> str:
    return value if isinstance(value, str) and value else "UNKNOWN"


def _is_reparse_point(path: Path) -> bool:
    return path.is_symlink() or (hasattr(path, "is_junction") and path.is_junction())


def _contained(root: Path, child: Path) -> bool:
    return child == root or root in child.parents


def _safe_path_chain(root: Path, path: Path) -> bool:
    try:
        relative = path.relative_to(root)
    except ValueError:
        return False
    current = root
    for part in relative.parts:
        current = current / part
        if current.exists() and _is_reparse_point(current):
            return False
    return True


__all__ = ["ControlRoomReadModel", "OfflineControlRoomAdapter"]
