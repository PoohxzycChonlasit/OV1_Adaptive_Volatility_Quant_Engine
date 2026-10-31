"""Finite one-session S2 market capture phases and detached outcome handoff."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from pathlib import Path
from typing import Any

from ov1.execution.s2_capture_profile import (
    MAX_METADATA_COPY_BYTES,
    S2_STRESS_HORIZONS,
    NarrowS2CaptureProfile,
    S2ProfileCapLedger,
)
from ov1.execution.s2_prearm import AtmCutoffDecision, PrearmState, S2PrearmGate
from ov1.market.data import RawCaptureRecord, canonical_json, utc_from_epoch_ms

S2_PHASE_TRANSITION_MODE = "SAME_SESSION_FULL_SUBSCRIPTION_TO_STRESS_END"


class S2CapturePhase(StrEnum):
    PREARM_DISCOVERY = "PREARM_DISCOVERY"
    PREARM_AWAITING_SNAPSHOTS = "PREARM_AWAITING_SNAPSHOTS"
    PREARM_READY = "PREARM_READY"
    CUTOFF_FREEZE = "CUTOFF_FREEZE"
    POST_CUTOFF_STRESS = "POST_CUTOFF_STRESS"
    MARKET_SESSION_FINALIZING = "MARKET_SESSION_FINALIZING"
    MARKET_SESSION_FINALIZED = "MARKET_SESSION_FINALIZED"
    FAILED = "FAILED"


@dataclass(frozen=True, slots=True)
class S2StressRecordEligibility:
    source_session_id: str
    source_connection_id: str
    source_continuity_id: str
    source_record_sequence: int
    source_record_sha256: str
    channel: str
    raw_retained: bool
    eligible_for_s2_stress: bool
    source_times_utc: tuple[datetime, ...]
    eligible_item_indexes: tuple[int, ...]
    reason: str


@dataclass(frozen=True, slots=True)
class S2OutcomeHandoff:
    scheduled_opportunity_id: str
    expiration_timestamp_ms: int
    expected_product_family: str
    expected_index_name: str
    selected_call_id: str
    selected_put_id: str
    cutoff_decision_identity: str
    cutoff_decision_sha256: str
    market_session_identity: str
    market_source_identity: str
    market_manifest_identity: str
    market_session_manifest_sha256: str
    market_manifest_file_sha256: str
    profile_version: str

    def to_outcome_binding(self) -> Any:
        """Adapt the detached immutable handoff to the existing outcome path."""
        from ov1.market.deribit.prospective_delivery_prices import OutcomeOpportunityBinding

        return OutcomeOpportunityBinding(
            opportunity_id=self.scheduled_opportunity_id,
            expiration_timestamp_ms=self.expiration_timestamp_ms,
            expected_product_family=self.expected_product_family,
            expected_index_name=self.expected_index_name,
            profile_id=self.profile_version,
            market_session_identity=self.market_session_identity,
            market_session_manifest_sha256=self.market_session_manifest_sha256,
        )


@dataclass(frozen=True, slots=True)
class S2MarketPhaseResult:
    phase: S2CapturePhase
    phase_history: tuple[S2CapturePhase, ...]
    failure_reason: str | None
    market_manifest: Any | None
    normalized_record_count: int
    outcome_handoff: S2OutcomeHandoff | None
    stress_record_eligibility: tuple[S2StressRecordEligibility, ...]
    terminal_receipt_path: Path | None = None
    complete_valid_opportunity: bool = False


def _payload_data(record: RawCaptureRecord) -> Any:
    try:
        message = json.loads(record.raw_payload_text)
    except (TypeError, json.JSONDecodeError):
        return None
    params = message.get("params") if isinstance(message, dict) else None
    return params.get("data") if isinstance(params, dict) else None


def _instrument_id_from_channel(channel: str) -> str:
    if channel.startswith("book."):
        return channel[len("book.") :].split(".none.", 1)[0]
    if channel.startswith("trades."):
        return channel[len("trades.") :].rsplit(".100ms", 1)[0]
    return ""


def _trade_item_times(
    record: RawCaptureRecord, *, expected_instrument_id: str
) -> tuple[tuple[int, datetime], ...]:
    data = _payload_data(record)
    items = data if isinstance(data, list) else [data]
    available = record.available_to_strategy_time
    if available is None:
        raise ValueError("trade batch has no local availability time")
    values: list[tuple[int, datetime]] = []
    for index, item in enumerate(items):
        if not isinstance(item, dict) or item.get("instrument_name") != expected_instrument_id:
            raise ValueError("trade batch contains an invalid or mismatched instrument")
        timestamp = item.get("timestamp")
        if isinstance(timestamp, bool) or not isinstance(timestamp, int):
            raise ValueError("trade batch contains a missing or invalid source timestamp")
        try:
            source_time = utc_from_epoch_ms(timestamp)
        except ValueError as exc:
            raise ValueError("trade batch contains an invalid source timestamp") from exc
        if source_time > available:
            raise ValueError("trade source time is after local availability")
        values.append((index, source_time))
    return tuple(values)


class S2PhaseCaptureRuntime:
    """Fail-closed phase authority over the existing raw writer and pre-arm gate."""

    _ALLOWED_PHASE_TRANSITIONS = {
        S2CapturePhase.PREARM_DISCOVERY: {
            S2CapturePhase.PREARM_AWAITING_SNAPSHOTS,
            S2CapturePhase.FAILED,
        },
        S2CapturePhase.PREARM_AWAITING_SNAPSHOTS: {
            S2CapturePhase.PREARM_READY,
            S2CapturePhase.FAILED,
        },
        S2CapturePhase.PREARM_READY: {
            S2CapturePhase.CUTOFF_FREEZE,
            S2CapturePhase.FAILED,
        },
        S2CapturePhase.CUTOFF_FREEZE: {
            S2CapturePhase.POST_CUTOFF_STRESS,
            S2CapturePhase.FAILED,
        },
        S2CapturePhase.POST_CUTOFF_STRESS: {
            S2CapturePhase.MARKET_SESSION_FINALIZING,
            S2CapturePhase.FAILED,
        },
        S2CapturePhase.MARKET_SESSION_FINALIZING: {
            S2CapturePhase.MARKET_SESSION_FINALIZED,
            S2CapturePhase.FAILED,
        },
        S2CapturePhase.MARKET_SESSION_FINALIZED: {S2CapturePhase.FAILED},
        S2CapturePhase.FAILED: set(),
    }

    def __init__(
        self,
        *,
        profile: NarrowS2CaptureProfile,
        prearm_gate: S2PrearmGate,
        cap_ledger: S2ProfileCapLedger,
    ) -> None:
        if prearm_gate.profile is not profile:
            raise ValueError("phase runtime and pre-arm gate must share the exact frozen profile")
        if (
            not profile.subscription_channels
            or prearm_gate.channels != profile.subscription_channels
        ):
            raise ValueError("phase runtime requires the exact frozen single-session channels")
        if (
            profile.target_expiry_utc is None
            or profile.matching_future_id is None
            or profile.latest_stress_end_utc is None
            or profile.stress_trade_trigger_window_seconds is None
        ):
            raise ValueError("phase runtime requires complete finite profile timing and identity")
        self.profile = profile
        self.prearm_gate = prearm_gate
        self.cap_ledger = cap_ledger
        self._phase = S2CapturePhase.PREARM_DISCOVERY
        self._phase_history = [self._phase]
        self.failure_reason: str | None = None
        self.cutoff_decision: AtmCutoffDecision | None = None
        self._last_record_sequence = 0
        self._source_session_id: str | None = None
        self._stress_records: list[S2StressRecordEligibility] = []
        self._retained_market_record_count = 0
        self._cutoff_frozen = False
        self._stress_end_monotonic = (
            prearm_gate.cutoff_monotonic_deadline
            + (profile.latest_stress_end_utc - profile.decision_cutoff_utc).total_seconds()
        )

    @property
    def phase(self) -> S2CapturePhase:
        return self._phase

    def _transition_to(self, value: S2CapturePhase) -> None:
        if value is not self._phase:
            if value not in self._ALLOWED_PHASE_TRANSITIONS[self._phase]:
                raise RuntimeError(
                    f"invalid S2 phase transition: {self._phase.value} -> {value.value}"
                )
            self._phase = value
            self._phase_history.append(value)

    @property
    def phase_history(self) -> tuple[S2CapturePhase, ...]:
        return tuple(self._phase_history)

    @property
    def cutoff_monotonic_deadline(self) -> float:
        return self.prearm_gate.cutoff_monotonic_deadline

    @property
    def stress_end_monotonic_deadline(self) -> float:
        return self._stress_end_monotonic

    @property
    def stress_record_eligibility(self) -> tuple[S2StressRecordEligibility, ...]:
        return tuple(self._stress_records)

    @property
    def retained_market_record_count(self) -> int:
        return self._retained_market_record_count

    def subscription_started(self, record: RawCaptureRecord, channels: tuple[str, ...]) -> None:
        self._source_session_id = record.capture_session_id
        self.prearm_gate.begin_subscription(record, channels)
        if self.prearm_gate.is_failed:
            self.fail(self.prearm_gate.failure_reason or "PREARM_SUBSCRIPTION_FAILED")
        else:
            self._transition_to(S2CapturePhase.PREARM_AWAITING_SNAPSHOTS)

    def subscription_confirmed(self, record: RawCaptureRecord, channels: tuple[str, ...]) -> None:
        self.prearm_gate.confirm_subscription(record, channels)
        if self.prearm_gate.is_failed:
            self.fail(self.prearm_gate.failure_reason or "PREARM_ACKNOWLEDGMENT_FAILED")

    def observe_market_record(
        self, record: RawCaptureRecord, *, received_monotonic: float | None = None
    ) -> None:
        if self.phase is S2CapturePhase.FAILED:
            return
        if (
            record.record_type != "market_data"
            or record.capture_session_id != self._source_session_id
            or record.continuity_id != self.prearm_gate.continuity_id
            or record.connection_id != self.prearm_gate.connection_id
        ):
            self.fail("SOURCE_SESSION_OR_CONNECTION_IDENTITY_CHANGED")
            return
        if record.record_sequence <= self._last_record_sequence:
            self.fail("RAW_ARRIVAL_SEQUENCE_NOT_STRICTLY_INCREASING")
            return
        self._last_record_sequence = record.record_sequence
        self._retained_market_record_count += 1

        if not self._cutoff_frozen:
            if (
                record.channel_or_method == "deribit_price_index.btc_usdc"
                or record.channel_or_method.startswith("book.")
            ):
                self.prearm_gate.observe_market_record(record)
                if self.prearm_gate.is_failed:
                    self.fail(self.prearm_gate.failure_reason or "PREARM_FAILED")
                elif self.prearm_gate.state is PrearmState.PREARM_READY:
                    self._transition_to(S2CapturePhase.PREARM_READY)
            return

        eligibility = self._classify_stress_record(record)
        self._stress_records.append(eligibility)
        if eligibility.reason in {
            "STRESS_SOURCE_TIME_INVALID",
            "STRESS_BOOK_INVALID",
            "SOURCE_EVENT_AVAILABLE_AFTER_STRESS_END",
        }:
            self.fail(eligibility.reason)

    def check_prearm_clock(self, *, now_utc: datetime, now_monotonic: float) -> None:
        if self.phase is S2CapturePhase.FAILED:
            return
        if not self._cutoff_frozen:
            self.prearm_gate.check_clock(now_utc=now_utc, now_monotonic=now_monotonic)
            if self.prearm_gate.is_failed:
                self.fail(self.prearm_gate.failure_reason or "PREARM_FAILED")

    def freeze_cutoff(
        self, *, now_utc: datetime, now_monotonic: float, writer: Any
    ) -> AtmCutoffDecision:
        if self._cutoff_frozen:
            assert self.cutoff_decision is not None
            return self.cutoff_decision
        if self.phase is S2CapturePhase.FAILED or not self.prearm_gate.is_ready:
            self.fail(self.failure_reason or "CUTOFF_DECISION_FAILED_PREARM_NOT_READY")
            raise ValueError(self.failure_reason)
        self.prearm_gate.complete(now_utc=now_utc, now_monotonic=now_monotonic)
        if self.prearm_gate.is_failed:
            self.fail(self.prearm_gate.failure_reason or "CUTOFF_DECISION_FAILED")
            raise ValueError(self.failure_reason)
        try:
            decision = self.prearm_gate.freeze_decision()
        except Exception as exc:
            self.fail(f"CUTOFF_DECISION_FAILED:{type(exc).__name__}")
            raise
        details = decision.lifecycle_details()
        metadata_bytes = len((canonical_json(details) + "\n").encode("utf-8"))
        cap_decision = self.cap_ledger.propose("metadata_copy_bytes", metadata_bytes)
        if cap_decision.decision != "ALLOW" or metadata_bytes > MAX_METADATA_COPY_BYTES:
            self.fail("CAPTURE_PROFILE_CAP_EXCEEDED:cutoff decision metadata")
            raise ValueError(self.failure_reason)
        writer.append_lifecycle(
            "S2_ATM_CUTOFF_DECISION",
            details=details,
            continuity_id=decision.source_continuity_id,
            connection_id=decision.source_connection_id,
        )
        self.cap_ledger.commit(cap_decision)
        self.cutoff_decision = decision
        self._cutoff_frozen = True
        self._transition_to(S2CapturePhase.CUTOFF_FREEZE)
        self._transition_to(S2CapturePhase.POST_CUTOFF_STRESS)
        return decision

    def fail(self, reason: str) -> None:
        if self.phase is not S2CapturePhase.FAILED:
            self.failure_reason = reason
            self._transition_to(S2CapturePhase.FAILED)

    def begin_finalization(self, *, now_monotonic: float) -> None:
        if self.phase is S2CapturePhase.FAILED:
            return
        if not self._cutoff_frozen or now_monotonic < self._stress_end_monotonic:
            self.fail("STRESS_EVIDENCE_INCOMPLETE_OR_WINDOW_NOT_FINISHED")
            return
        evidence_failure = self._stress_evidence_failure_reason()
        if evidence_failure is not None:
            self.fail(evidence_failure)
            return
        self._transition_to(S2CapturePhase.MARKET_SESSION_FINALIZING)

    def _stress_evidence_failure_reason(self) -> str | None:
        if self.cutoff_decision is None:
            return "STRESS_EVIDENCE_INCOMPLETE:CUTOFF_DECISION_MISSING"
        cutoff = self.profile.decision_cutoff_utc
        terminal = self.profile.latest_stress_end_utc
        assert terminal is not None
        selected_ids = (
            self.cutoff_decision.selected_pair.call.instrument_id,
            self.cutoff_decision.selected_pair.put.instrument_id,
        )
        valid_book_times: dict[str, list[datetime]] = {item: [] for item in selected_ids}
        eligible_trades: list[tuple[str, datetime]] = []
        for row in self._stress_records:
            if row.reason == "ELIGIBLE_SELECTED_STRESS_BOOK" and row.source_times_utc:
                instrument_id = _instrument_id_from_channel(row.channel)
                if instrument_id in valid_book_times:
                    valid_book_times[instrument_id].append(row.source_times_utc[0])
            if row.eligible_for_s2_stress and row.channel.startswith("trades."):
                instrument_id = _instrument_id_from_channel(row.channel)
                for index in row.eligible_item_indexes:
                    if index >= len(row.source_times_utc):
                        return "STRESS_EVIDENCE_INCOMPLETE:TRADE_ITEM_LINEAGE_MISSING"
                    eligible_trades.append((instrument_id, row.source_times_utc[index]))

        if not eligible_trades:
            return "STRESS_EVIDENCE_INCOMPLETE:NO_ELIGIBLE_SELECTED_TRADE"
        for instrument_id in selected_ids:
            times = valid_book_times[instrument_id]
            for horizon in S2_STRESS_HORIZONS:
                target = cutoff + horizon
                if not any(target <= at <= terminal for at in times):
                    horizon_ms = int(horizon.total_seconds() * 1000)
                    return (
                        "STRESS_EVIDENCE_INCOMPLETE:"
                        f"MISSING_LEGGING_BOOK:{instrument_id}:{horizon_ms}MS"
                    )
        for instrument_id, trade_time in eligible_trades:
            for horizon in S2_STRESS_HORIZONS:
                target = trade_time + horizon
                if target > terminal or not any(
                    target <= at <= terminal for at in valid_book_times[instrument_id]
                ):
                    return (
                        "STRESS_EVIDENCE_INCOMPLETE:"
                        f"MISSING_TRADE_MARKOUT_BOOK:{instrument_id}:"
                        f"{int(horizon.total_seconds() * 1000)}MS"
                    )
        return None

    def mark_finalized(self) -> None:
        if self.phase is S2CapturePhase.MARKET_SESSION_FINALIZING:
            self._transition_to(S2CapturePhase.MARKET_SESSION_FINALIZED)

    def build_outcome_handoff(self, manifest: Any, manifest_file_sha256: str) -> S2OutcomeHandoff:
        if (
            self.phase is not S2CapturePhase.MARKET_SESSION_FINALIZED
            or self.failure_reason is not None
            or self.cutoff_decision is None
        ):
            raise ValueError("outcome handoff requires a sealed successful market phase")
        decision = self.cutoff_decision
        profile = self.profile
        assert profile.target_expiry_utc is not None
        selected = decision.selected_pair
        handoff_values = {
            "scheduled_opportunity_id": profile.opportunity_id,
            "expiration_timestamp_ms": int(profile.target_expiry_utc.timestamp() * 1000),
            "expected_product_family": "BTC_LINEAR_USDC_OPTIONS",
            "expected_index_name": "btc_usdc",
            "selected_call_id": selected.call.instrument_id,
            "selected_put_id": selected.put.instrument_id,
            "cutoff_decision_identity": decision.decision_sha256,
            "cutoff_decision_sha256": decision.decision_sha256,
            "market_session_identity": manifest.capture_session_id,
            "market_source_identity": (
                f"{decision.source_session_id}:"
                f"{decision.source_continuity_id}:"
                f"{decision.source_connection_id}"
            ),
            "market_manifest_identity": manifest.capture_session_id,
            "market_session_manifest_sha256": manifest.manifest_sha256,
            "market_manifest_file_sha256": manifest_file_sha256,
            "profile_version": profile.profile_id,
        }
        metadata_bytes = len((canonical_json(handoff_values) + "\n").encode("utf-8"))
        decision_cap = self.cap_ledger.propose("metadata_copy_bytes", metadata_bytes)
        if decision_cap.decision != "ALLOW" or metadata_bytes > MAX_METADATA_COPY_BYTES:
            raise ValueError("CAPTURE_PROFILE_CAP_EXCEEDED: outcome handoff metadata")
        self.cap_ledger.commit(decision_cap)
        return S2OutcomeHandoff(**handoff_values)

    def _classify_stress_record(self, record: RawCaptureRecord) -> S2StressRecordEligibility:
        decision = self.cutoff_decision
        assert decision is not None
        cutoff = self.profile.decision_cutoff_utc
        trade_end = cutoff + timedelta(
            seconds=self.profile.stress_trade_trigger_window_seconds or 0
        )
        book_end = self.profile.latest_stress_end_utc
        if book_end is None:
            raise ValueError("latest stress-book time is missing from the frozen profile")
        selected_ids = {
            decision.selected_pair.call.instrument_id,
            decision.selected_pair.put.instrument_id,
        }
        channel = record.channel_or_method
        instrument_id = None
        if channel.startswith("book."):
            instrument_id = channel[len("book.") :].split(".none.", 1)[0]
        elif channel.startswith("trades."):
            instrument_id = channel[len("trades.") :].rsplit(".100ms", 1)[0]
        times: tuple[datetime, ...] = ()
        eligible_indexes: tuple[int, ...] = ()
        reason = "RAW_RETAINED_OUTSIDE_SELECTED_STRESS_SCOPE"
        eligible = False
        if instrument_id in selected_ids and channel.startswith("book."):
            source_time = record.exchange_time or record.event_time
            times = (source_time,) if source_time is not None else ()
            available = record.available_to_strategy_time
            try:
                if source_time is None or available is None or source_time > available:
                    raise ValueError("stress book source time is missing or after availability")
                self.prearm_gate._parse_grouped_book(record, instrument_id, source_time, available)
            except (ValueError, TypeError, KeyError):
                return S2StressRecordEligibility(
                    source_session_id=record.capture_session_id,
                    source_connection_id=record.connection_id or "",
                    source_continuity_id=record.continuity_id,
                    source_record_sequence=record.record_sequence,
                    source_record_sha256=record.raw_payload_sha256,
                    channel=channel,
                    raw_retained=True,
                    eligible_for_s2_stress=False,
                    source_times_utc=times,
                    eligible_item_indexes=(),
                    reason="STRESS_BOOK_INVALID",
                )
            if available is not None and available > book_end and source_time is not None:
                return S2StressRecordEligibility(
                    source_session_id=record.capture_session_id,
                    source_connection_id=record.connection_id or "",
                    source_continuity_id=record.continuity_id,
                    source_record_sequence=record.record_sequence,
                    source_record_sha256=record.raw_payload_sha256,
                    channel=channel,
                    raw_retained=True,
                    eligible_for_s2_stress=False,
                    source_times_utc=times,
                    eligible_item_indexes=(),
                    reason="SOURCE_EVENT_AVAILABLE_AFTER_STRESS_END",
                )
            eligible = len(times) == 1 and cutoff <= times[0] <= book_end
            reason = (
                "ELIGIBLE_SELECTED_STRESS_BOOK" if eligible else "BOOK_OUTSIDE_STRESS_TIME_WINDOW"
            )
        elif instrument_id in selected_ids and channel.startswith("trades."):
            try:
                indexed_times = _trade_item_times(record, expected_instrument_id=instrument_id)
            except ValueError:
                indexed_times = ()
            times = tuple(at for _, at in indexed_times)
            if not indexed_times:
                reason = "STRESS_SOURCE_TIME_INVALID"
            elif (
                record.available_to_strategy_time is not None
                and record.available_to_strategy_time > book_end
            ):
                reason = "SOURCE_EVENT_AVAILABLE_AFTER_STRESS_END"
            else:
                eligible_indexes = tuple(
                    index for index, at in indexed_times if cutoff <= at < trade_end
                )
                eligible = bool(eligible_indexes)
                reason = (
                    "ELIGIBLE_SELECTED_STRESS_TRADE" if eligible else "TRADE_OUTSIDE_TRIGGER_WINDOW"
                )
        return S2StressRecordEligibility(
            source_session_id=record.capture_session_id,
            source_connection_id=record.connection_id or "",
            source_continuity_id=record.continuity_id,
            source_record_sequence=record.record_sequence,
            source_record_sha256=record.raw_payload_sha256,
            channel=channel,
            raw_retained=True,
            eligible_for_s2_stress=eligible,
            source_times_utc=times,
            eligible_item_indexes=eligible_indexes,
            reason=reason,
        )


def finalize_s2_market_session(
    *,
    writer: Any,
    runtime: S2PhaseCaptureRuntime,
    ended_at_utc: datetime,
) -> S2MarketPhaseResult:
    """Seal raw evidence, then capped-normalize it; return no economic judgment."""
    from ov1.execution.s2_capture_profile import MAX_NORMALIZED_SESSION_BYTES
    from ov1.market.normalize import normalize_session_streaming
    from ov1.market.storage import _atomic_create

    def write_terminal_receipt() -> Path:
        values = {
            "schema_version": "ov1.s2_phase_terminal_receipt.v1",
            "capture_session_id": writer.session_id,
            "phase": runtime.phase.value,
            "failure_reason": (runtime.failure_reason or "S2_PHASE_FAILED")[:256],
            "raw_record_count": writer.raw_record_count,
            "raw_bytes": writer.total_bytes_written,
            "complete_valid_opportunity": False,
            "network_or_capture_started_by_verification": False,
        }
        receipt_bytes = (canonical_json(values) + "\n").encode("utf-8")
        if len(receipt_bytes) > 64 * 1024:
            raise ValueError("S2 terminal receipt exceeds its bounded byte reserve")
        total_cap = runtime.cap_ledger.propose(
            "manifests_and_receipts_bytes", len(receipt_bytes), terminal=True
        )
        market_cap = runtime.cap_ledger.propose(
            "market_manifest_receipts_bytes", len(receipt_bytes), terminal=True
        )
        if total_cap.decision != "ALLOW" or market_cap.decision != "ALLOW":
            raise ValueError("CAPTURE_PROFILE_CAP_EXCEEDED: terminal receipt allocation")
        path = Path(writer.directory).parent / f"{writer.session_id}.s2-terminal.json"
        _atomic_create(path, receipt_bytes)
        runtime.cap_ledger.commit(total_cap)
        runtime.cap_ledger.commit(market_cap)
        return path

    if runtime.phase not in {S2CapturePhase.MARKET_SESSION_FINALIZING, S2CapturePhase.FAILED}:
        runtime.fail("MARKET_SESSION_FINALIZED_BEFORE_STRESS_WINDOW_END")
    continuity_id = runtime.prearm_gate.continuity_id or "continuity-000"
    try:
        writer.close_data_admission(
            reason=(
                "S2_PHASE_FAILURE"
                if runtime.phase is S2CapturePhase.FAILED
                else "S2_STRESS_WINDOW_COMPLETE"
            )
        )
        writer.begin_terminalization()
        if runtime.phase is S2CapturePhase.FAILED:
            writer.append_lifecycle(
                "S2_PHASE_TERMINAL_STATUS",
                details={
                    "phase": runtime.phase.value,
                    "failure_reason": (runtime.failure_reason or "S2_PHASE_FAILED")[:256],
                    "complete_valid_opportunity": False,
                },
                continuity_id=continuity_id,
            )
        stopped_at = writer.stop(
            continuity_id=continuity_id,
            details={
                "phase": runtime.phase.value,
                "failure_reason": runtime.failure_reason,
                "complete_valid_opportunity": False,
            },
            stopped_at_utc=ended_at_utc,
        )
        manifest = writer.seal(ended_at_utc=stopped_at)
    except Exception as exc:
        if runtime.phase is not S2CapturePhase.FAILED:
            runtime.fail(f"MARKET_SESSION_TERMINALIZATION_FAILED:{type(exc).__name__}")
        receipt_path = write_terminal_receipt()
        return S2MarketPhaseResult(
            phase=runtime.phase,
            phase_history=runtime.phase_history,
            failure_reason=runtime.failure_reason,
            market_manifest=None,
            normalized_record_count=0,
            outcome_handoff=None,
            stress_record_eligibility=runtime.stress_record_eligibility,
            terminal_receipt_path=receipt_path,
        )
    if runtime.phase is S2CapturePhase.FAILED:
        receipt_path = write_terminal_receipt()
        return S2MarketPhaseResult(
            phase=runtime.phase,
            phase_history=runtime.phase_history,
            failure_reason=runtime.failure_reason,
            market_manifest=manifest,
            normalized_record_count=0,
            outcome_handoff=None,
            stress_record_eligibility=runtime.stress_record_eligibility,
            terminal_receipt_path=receipt_path,
        )
    try:
        normalized = normalize_session_streaming(
            writer.directory,
            max_output_bytes=MAX_NORMALIZED_SESSION_BYTES,
            cap_ledger=runtime.cap_ledger,
        )
    except Exception as exc:
        runtime.fail(f"NORMALIZED_SESSION_FINALIZATION_FAILED:{type(exc).__name__}")
        receipt_path = write_terminal_receipt()
        return S2MarketPhaseResult(
            phase=runtime.phase,
            phase_history=runtime.phase_history,
            failure_reason=runtime.failure_reason,
            market_manifest=manifest,
            normalized_record_count=0,
            outcome_handoff=None,
            stress_record_eligibility=runtime.stress_record_eligibility,
            terminal_receipt_path=receipt_path,
        )
    runtime.mark_finalized()
    try:
        handoff = runtime.build_outcome_handoff(
            manifest, market_manifest_file_sha256(writer.directory)
        )
    except Exception as exc:
        runtime.fail(f"OUTCOME_HANDOFF_METADATA_FAILED:{type(exc).__name__}")
        receipt_path = write_terminal_receipt()
        return S2MarketPhaseResult(
            phase=runtime.phase,
            phase_history=runtime.phase_history,
            failure_reason=runtime.failure_reason,
            market_manifest=manifest,
            normalized_record_count=normalized.normalized_record_count,
            outcome_handoff=None,
            stress_record_eligibility=runtime.stress_record_eligibility,
            terminal_receipt_path=receipt_path,
        )
    return S2MarketPhaseResult(
        phase=runtime.phase,
        phase_history=runtime.phase_history,
        failure_reason=None,
        market_manifest=manifest,
        normalized_record_count=normalized.normalized_record_count,
        outcome_handoff=handoff,
        stress_record_eligibility=runtime.stress_record_eligibility,
    )


def market_manifest_file_sha256(directory: Any) -> str:
    path = directory / "capture-manifest.json"
    return hashlib.sha256(path.read_bytes()).hexdigest()
