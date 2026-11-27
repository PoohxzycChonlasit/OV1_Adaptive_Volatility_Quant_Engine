"""Bounded, explicitly invoked ETH_USDC options paper observation flow.

No background worker or broker is created here. Tests inject a fake client;
the mission's public-data phase is not run unless an owner authorizes it.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path

from ov1.accounting.paper_ledger import PaperJournal, PaperJournalState
from ov1.domain.enums import OrderSide
from ov1.execution.eth_usdc_options_paper import (
    EthUsdcCycleResult,
    EthUsdcOptionsPaperAdapter,
    EthUsdcPaperError,
    EthUsdcPaperSettings,
    standard_fee_policy,
)
from ov1.execution.paper import (
    CONTROLLED_SYNTHETIC_FIXTURE_LABEL,
    PAPER_PROVENANCE_LABELS,
    PAPER_PUBLIC_MARKET_LABEL,
    REAL_PUBLIC_MARKET_OBSERVATION_LABEL,
)
from ov1.market.deribit.eth_usdc_options import (
    ETH_USDC_EVENT_DRIVEN_PAPER_MISSION_IDS,
    ETH_USDC_PAPER_EVIDENCE_MISSION_IDS,
    ETH_USDC_STREAM_PAPER_MISSION_IDS,
    BoundedDeribitPublicRpc,
    EthUsdcInstrument,
    EthUsdcOrderBook,
    EthUsdcPriceLevel,
    FrozenEthUsdcCandidate,
    PublicRequestEvidence,
    STRATEGY_ADMISSIBLE_TEMPORAL_QUALITIES,
    diagnose_order_book_observation,
    freeze_candidate,
    parse_index_price,
    parse_inventory,
    parse_server_time,
    select_candidate,
)
from ov1.market.deribit.eth_usdc_options_stream import (
    ACTIONABLE_VERIFIED,
    OBSERVED_UNQUALIFIED,
    StreamIndexPrice,
    ValidatedBookEvent,
    validate_index_quote_alignment,
)


class EthUsdcPublicCycleError(ValueError):
    """A bounded public observation cannot continue safely."""


@dataclass(frozen=True, slots=True)
class EthUsdcStreamPaperEvaluation:
    status: str
    quote_id: str
    decision: str | None
    reason: str | None
    decision_event_sha256: str | None
    result: EthUsdcCycleResult | None


NON_ALPHA_ENGINEERING_PROBE = "NON_ALPHA_ENGINEERING_PROBE"


class PersistentPendingOrderBookCallback:
    """Thin callback bridge from validated stream events to the existing paper adapter.

    This bridge is deliberately limited to explicitly enabled controlled tests.
    It does not introduce a matcher, strategy signal, network client, or fill model;
    pending-order economics and durable transitions remain in the existing adapter
    and PaperJournal.
    """

    def __init__(
        self,
        *,
        adapter: EthUsdcOptionsPaperAdapter,
        candidate: FrozenEthUsdcCandidate,
        instrument: EthUsdcInstrument,
        order_id: str,
        source_identity: str,
        limit_price_usdc_per_eth: Decimal | None,
        requested_quantity_eth: Decimal,
        clock_diagnostic_for_event: Callable[
            [ValidatedBookEvent], Mapping[str, object]
        ],
        mission_id: str,
        explicit_probe_invocation: bool,
        controlled_test_execution: bool,
        execution_label: str,
        full_position_exit: bool = False,
        emergency_stop: bool = False,
    ) -> None:
        if type(adapter) is not EthUsdcOptionsPaperAdapter:
            raise TypeError("existing ETH_USDC paper adapter is required")
        if type(candidate) is not FrozenEthUsdcCandidate or type(instrument) is not EthUsdcInstrument:
            raise TypeError("frozen candidate and validated instrument are required")
        if candidate.instrument != instrument:
            raise EthUsdcPublicCycleError("callback instrument differs from frozen candidate")
        if mission_id not in ETH_USDC_EVENT_DRIVEN_PAPER_MISSION_IDS:
            raise EthUsdcPublicCycleError("persistent callback mission ID is not authorized")
        if adapter.mission_id != mission_id:
            raise EthUsdcPublicCycleError("callback and paper adapter mission identities differ")
        if adapter.settings.paper_live_enabled or not adapter.settings.probe_enabled:
            raise EthUsdcPublicCycleError(
                "persistent callback requires live mode off and the separate probe gate on"
            )
        if adapter.journal.state().fixture_id != "eth-usdc-paper-fixture-003":
            raise EthUsdcPublicCycleError(
                "persistent engineering probe requires the controlled ETH_USDC fixture journal"
            )
        if (
            explicit_probe_invocation is not True
            or controlled_test_execution is not True
            or execution_label != NON_ALPHA_ENGINEERING_PROBE
        ):
            raise EthUsdcPublicCycleError(
                "persistent callback is restricted to labeled controlled test execution"
            )
        if type(order_id) is not str or not order_id.strip():
            raise ValueError("persistent paper order ID is required")
        if not callable(clock_diagnostic_for_event):
            raise TypeError("event-bound clock diagnostic provider is required")
        if type(emergency_stop) is not bool:
            raise TypeError("emergency_stop must be a boolean")
        if type(full_position_exit) is not bool:
            raise TypeError("full_position_exit must be a boolean")
        self.adapter = adapter
        self.candidate = candidate
        self.instrument = instrument
        self.order_id = order_id
        self.source_identity = source_identity
        self.limit_price_usdc_per_eth = limit_price_usdc_per_eth
        self.requested_quantity_eth = requested_quantity_eth
        self.clock_diagnostic_for_event = clock_diagnostic_for_event
        self.mission_id = mission_id
        self.explicit_probe_invocation = explicit_probe_invocation
        self.execution_label = execution_label
        self.full_position_exit = full_position_exit
        self.emergency_stop = emergency_stop
        self.receipts: list[dict[str, object]] = []
        self.last_validated_event: ValidatedBookEvent | None = None

    def __call__(self, event: ValidatedBookEvent) -> str | None:
        self.last_validated_event = event
        before = _persistent_paper_accounting(self.adapter.journal.state(), self.order_id)
        diagnostic: Mapping[str, object] | None = None
        try:
            _validate_callback_event_identity(event, self.instrument)
            if event.receipt.frame_kind == "book_snapshot":
                self.receipts.append(
                    _persistent_callback_receipt(
                        event=event,
                        status="SNAPSHOT_NO_ORDER_ACTION",
                        outcome=None,
                        journal_event_sha256=None,
                        reason_code=None,
                        execution_label=self.execution_label,
                        mission_id=self.mission_id,
                        clock_diagnostic=None,
                        accounting_before=before,
                        accounting_after=before,
                    )
                )
                return None

            diagnostic = self.clock_diagnostic_for_event(event)
            book, index_reference, evaluated_at_utc, server_time_ms = (
                _normalized_persistent_event(event, self.instrument, diagnostic)
            )
            state = self.adapter.journal.state()
            order = next(
                (item for item in state.paper_orders if item.order_id == self.order_id),
                None,
            )
            if order is None:
                if self.full_position_exit:
                    opened_exit = self.adapter.open_pending_full_position_exit(
                        order_id=self.order_id,
                        candidate=self.candidate,
                        instrument=self.instrument,
                        book=book,
                        index_price_usdc_per_eth=index_reference.price_usdc_per_eth,
                        index_timestamp_utc=_epoch_ms_to_utc(index_reference.timestamp_ms),
                        index_source_identity=index_reference.payload_sha256,
                        server_time_ms=server_time_ms,
                        source_identity=self.source_identity,
                        requested_quantity_eth=self.requested_quantity_eth,
                        explicit_probe_invocation=self.explicit_probe_invocation,
                    )
                    after = _persistent_paper_accounting(
                        opened_exit.order.state, self.order_id
                    )
                    self.receipts.append(
                        _persistent_callback_receipt(
                            event=event,
                            status="EXIT_PENDING",
                            outcome="EXIT_PENDING_NO_FILL_ON_INTENT_EVENT",
                            journal_event_sha256=opened_exit.order.event.event_hash,
                            reason_code=None,
                            execution_label=self.execution_label,
                            mission_id=self.mission_id,
                            clock_diagnostic=diagnostic,
                            accounting_before=before,
                            accounting_after=after,
                        )
                    )
                    return None
                if state.opened_once or state.position_quantity > 0 or state.open_paper_orders:
                    raise EthUsdcPaperError(
                        "unresolved or completed paper exposure blocks a new pending order"
                    )
                if self.limit_price_usdc_per_eth is None:
                    raise EthUsdcPaperError("persistent BUY order requires a limit price")
                opened = self.adapter.open_pending_entry(
                    order_id=self.order_id,
                    candidate=self.candidate,
                    instrument=self.instrument,
                    book=book,
                    index_price_usdc_per_eth=index_reference.price_usdc_per_eth,
                    index_timestamp_utc=_epoch_ms_to_utc(index_reference.timestamp_ms),
                    index_source_identity=index_reference.payload_sha256,
                    server_time_ms=server_time_ms,
                    source_identity=self.source_identity,
                    limit_price_usdc_per_eth=self.limit_price_usdc_per_eth,
                    requested_quantity_eth=self.requested_quantity_eth,
                    explicit_probe_invocation=self.explicit_probe_invocation,
                    emergency_stop=self.emergency_stop,
                )
                after = _persistent_paper_accounting(opened.order.state, self.order_id)
                self.receipts.append(
                    _persistent_callback_receipt(
                        event=event,
                        status="PENDING_OPENED",
                        outcome="PENDING_NO_FILL_ON_OPEN_EVENT",
                        journal_event_sha256=opened.order.event.event_hash,
                        reason_code=None,
                        execution_label=self.execution_label,
                        mission_id=self.mission_id,
                        clock_diagnostic=diagnostic,
                        accounting_before=before,
                        accounting_after=after,
                    )
                )
                return None

            expected_side = OrderSide.SELL if self.full_position_exit else OrderSide.BUY
            if order.side is not expected_side:
                raise EthUsdcPaperError("callback direction differs from its durable paper order")

            if not order.is_open:
                self.receipts.append(
                    _persistent_callback_receipt(
                        event=event,
                        status="TERMINAL_ORDER_NOOP",
                        outcome=order.status.value,
                        journal_event_sha256=state.last_hash,
                        reason_code="ORDER_ALREADY_TERMINAL",
                        execution_label=self.execution_label,
                        mission_id=self.mission_id,
                        clock_diagnostic=diagnostic,
                        accounting_before=before,
                        accounting_after=before,
                    )
                )
                return "PAPER_ORDER_TERMINAL"

            if self.full_position_exit:
                evaluated = self.adapter.evaluate_pending_full_position_exit_event(
                    order_id=self.order_id,
                    candidate=self.candidate,
                    instrument=self.instrument,
                    book=book,
                    index_price_usdc_per_eth=index_reference.price_usdc_per_eth,
                    index_timestamp_utc=_epoch_ms_to_utc(index_reference.timestamp_ms),
                    index_source_identity=index_reference.payload_sha256,
                    server_time_ms=server_time_ms,
                    source_identity=self.source_identity,
                    evaluated_at_utc=evaluated_at_utc,
                    explicit_probe_invocation=self.explicit_probe_invocation,
                )
            else:
                evaluated = self.adapter.evaluate_pending_order_event(
                    order_id=self.order_id,
                    candidate=self.candidate,
                    instrument=self.instrument,
                    book=book,
                    index_price_usdc_per_eth=index_reference.price_usdc_per_eth,
                    index_timestamp_utc=_epoch_ms_to_utc(index_reference.timestamp_ms),
                    index_source_identity=index_reference.payload_sha256,
                    server_time_ms=server_time_ms,
                    source_identity=self.source_identity,
                    evaluated_at_utc=evaluated_at_utc,
                    explicit_probe_invocation=self.explicit_probe_invocation,
                    emergency_stop=self.emergency_stop,
                )
            after = _persistent_paper_accounting(evaluated.journal_result.state, self.order_id)
            status = "DUPLICATE_REPLAY_NOOP" if evaluated.journal_result.already_applied else "ORDER_EVALUATED"
            if (
                self.full_position_exit
                and not evaluated.journal_result.already_applied
                and evaluated.journal_result.state.position_quantity == 0
            ):
                status = "POSITION_CLOSED"
            elif self.full_position_exit and not evaluated.journal_result.already_applied:
                status = "EXIT_PENDING"
            self.receipts.append(
                _persistent_callback_receipt(
                    event=event,
                    status=status,
                    outcome=evaluated.outcome,
                    journal_event_sha256=evaluated.journal_result.evaluation_event.event_hash,
                    reason_code=None,
                    execution_label=self.execution_label,
                    mission_id=self.mission_id,
                    clock_diagnostic=diagnostic,
                    accounting_before=before,
                    accounting_after=after,
                )
            )
            if evaluated.journal_result.state.open_paper_orders == ():
                return "POSITION_CLOSED" if self.full_position_exit else "PAPER_ORDER_TERMINAL"
            return None
        except (EthUsdcPaperError, EthUsdcPublicCycleError, ValueError, TypeError) as exc:
            self.receipts.append(
                _persistent_callback_receipt(
                    event=event,
                    status="MARKET_EVENT_REJECTED",
                    outcome=None,
                    journal_event_sha256=None,
                    reason_code=f"{type(exc).__name__}:{str(exc)[:160]}",
                    execution_label=self.execution_label,
                    mission_id=self.mission_id,
                    clock_diagnostic=diagnostic,
                    accounting_before=before,
                    accounting_after=_persistent_paper_accounting(
                        self.adapter.journal.state(), self.order_id
                    ),
                )
            )
            return "MARKET_EVENT_REJECTED"


def _persistent_callback_receipt(
    *,
    event: ValidatedBookEvent,
    status: str,
    outcome: str | None,
    journal_event_sha256: str | None,
    reason_code: str | None,
    execution_label: str,
    mission_id: str,
    clock_diagnostic: Mapping[str, object] | None,
    accounting_before: dict[str, object],
    accounting_after: dict[str, object],
) -> dict[str, object]:
    return {
        "classification": "SYNTHETIC_FIXTURE_PAPER_ORDER_MECHANICS",
        "execution_label": execution_label,
        "mission_id": mission_id,
        "frame_kind": event.receipt.frame_kind,
        "instrument_id": event.book.instrument_name,
        "channel": event.receipt.channel,
        "change_id": event.book.change_id,
        "prev_change_id": event.receipt.prev_change_id,
        "venue_timestamp_ms": event.book.timestamp_ms,
        "best_bid_usdc_per_eth": str(event.book.bids[0].price_usdc_per_eth),
        "best_bid_depth_eth": str(event.book.bids[0].amount_eth),
        "best_ask_usdc_per_eth": str(event.book.asks[0].price_usdc_per_eth),
        "best_ask_depth_eth": str(event.book.asks[0].amount_eth),
        "index_reference": event.index_reference.to_dict() if event.index_reference is not None else None,
        "local_received_at_utc": event.receipt.received_at_utc,
        "processed_at_utc": event.processed_at_utc,
        "event_clock_diagnostic": dict(clock_diagnostic) if clock_diagnostic is not None else None,
        "book_frame_sha256": event.receipt.payload_sha256,
        "sequence_continuity_verified": event.sequence_continuity_verified,
        "status": status,
        "outcome": outcome,
        "journal_event_sha256": journal_event_sha256,
        "reason_code": reason_code,
        "accounting_before": accounting_before,
        "accounting_after": accounting_after,
        "real_exchange_order": False,
    }


def _persistent_paper_accounting(state: PaperJournalState, order_id: str) -> dict[str, object]:
    order = next(
        (item for item in state.paper_orders if item.order_id == order_id),
        None,
    )
    return {
        "journal_sequence": state.last_sequence,
        "journal_hash": state.last_hash,
        "order_status": order.status.value if order is not None else None,
        "requested_quantity_eth": str(order.requested_quantity) if order is not None else None,
        "filled_quantity_eth": str(order.filled_quantity) if order is not None else "0",
        "cash_usdc": str(state.cash_balance),
        "available_cash_usdc": str(state.available_cash_usdc),
        "reserved_cash_usdc": str(state.reserved_cash_usdc),
        "position_quantity_eth": str(state.position_quantity),
        "cost_basis_usdc": str(state.cost_basis),
        "fees_paid_usdc": str(state.fees_paid),
        "realized_pnl_usdc": str(state.realized_pnl),
        "unrealized_pnl_usdc": (
            "UNKNOWN_OPEN_OPTION_LIQUIDATION" if state.position_quantity > 0 else "0"
        ),
        "position_risk_reservation_usdc": str(state.position_risk_reservation_usdc),
        "outstanding_order_risk_usdc": str(
            sum((item.reserved_risk_usdc for item in state.open_paper_orders), Decimal(0))
        ),
        "aggregate_risk_exposure_usdc": str(state.aggregate_risk_exposure_usdc),
        "maximum_aggregate_risk_usdc": "5",
    }


def _validate_callback_event_identity(
    event: ValidatedBookEvent,
    instrument: EthUsdcInstrument,
) -> None:
    if type(event) is not ValidatedBookEvent:
        raise TypeError("validated book callback event is required")
    if (
        type(event.book.temporal_quality) is not str
        or event.book.temporal_quality not in STRATEGY_ADMISSIBLE_TEMPORAL_QUALITIES
    ):
        raise EthUsdcPublicCycleError(
            "TEMPORAL_QUALITY_BLOCKED: unknown or unqualified book state "
            "cannot enter strategy/order evaluation"
        )
    receipt = event.receipt
    expected_channel = f"book.{instrument.instrument_name}.100ms"
    if (
        receipt.accepted is not True
        or receipt.rejection_code is not None
        or receipt.instrument_name != instrument.instrument_name
        or receipt.channel != expected_channel
        or event.book.instrument_name != instrument.instrument_name
        or event.book.source_payload_sha256 != receipt.payload_sha256
        or receipt.change_id != event.book.change_id
        or receipt.timestamp_ms != event.book.timestamp_ms
        or type(receipt.payload_sha256) is not str
        or len(receipt.payload_sha256) != 64
        or any(character not in "0123456789abcdef" for character in receipt.payload_sha256)
    ):
        raise EthUsdcPublicCycleError("validated callback event identity is inconsistent")
    if receipt.frame_kind == "book_snapshot":
        if receipt.prev_change_id is not None:
            raise EthUsdcPublicCycleError("initial snapshot unexpectedly carries a predecessor")
        return
    if (
        receipt.frame_kind != "book_change"
        or type(receipt.prev_change_id) is not int
        or receipt.prev_change_id <= 0
        or receipt.change_id is None
        or receipt.change_id <= receipt.prev_change_id
        or event.sequence_continuity_verified is not True
        or event.incremental_update_count < 1
        or event.processed_monotonic_ns < receipt.received_monotonic_ns
    ):
        raise EthUsdcPublicCycleError("book callback lacks a verified linked update")


def _normalized_persistent_event(
    event: ValidatedBookEvent,
    instrument: EthUsdcInstrument,
    diagnostic: Mapping[str, object],
) -> tuple[EthUsdcOrderBook, StreamIndexPrice, datetime, int]:
    _validate_callback_event_identity(event, instrument)
    if event.receipt.frame_kind != "book_change":
        raise EthUsdcPublicCycleError("only linked book changes can open or evaluate a pending order")
    required_binding: dict[str, object] = {
        "event_instrument_name": event.book.instrument_name,
        "event_change_id": event.book.change_id,
        "event_timestamp_ms": event.book.timestamp_ms,
        "event_payload_sha256": event.receipt.payload_sha256,
        "event_received_at_utc": event.receipt.received_at_utc,
        "event_processed_at_utc": event.processed_at_utc,
        "event_channel": event.receipt.channel,
        "event_frame_kind": event.receipt.frame_kind,
        "event_temporal_quality": event.book.temporal_quality,
    }
    if not isinstance(diagnostic, Mapping):
        raise EthUsdcPublicCycleError("clock diagnostic must be a mapping")
    if any(diagnostic.get(key) != value for key, value in required_binding.items()):
        raise EthUsdcPublicCycleError("clock diagnostic is not bound to this exact book event")
    if (
        diagnostic.get("validation") != "PASS"
        or diagnostic.get("reason_code") is not None
        or diagnostic.get("freshness_pass") is not True
        or diagnostic.get("server_time_monotonic") is not True
    ):
        raise EthUsdcPublicCycleError("event clock and freshness validation did not pass")
    try:
        server_time_ms = diagnostic.get("estimated_server_time_at_evaluation_ms")
        event_age_ms = diagnostic.get("event_age_at_evaluation_ms")
        uncertainty_ms = Decimal(str(diagnostic.get("event_age_uncertainty_ms")))
        total_age_ms = Decimal(str(diagnostic.get("event_age_with_uncertainty_ms")))
        evaluated_at_utc = _parse_utc_timestamp(diagnostic.get("evaluation_at_utc"))
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise EthUsdcPublicCycleError("event clock diagnostic has invalid numeric or UTC fields") from exc
    if (
        type(server_time_ms) is not int
        or type(event_age_ms) is not int
        or event_age_ms != server_time_ms - event.book.timestamp_ms
        or event_age_ms < 0
        or not uncertainty_ms.is_finite()
        or uncertainty_ms < 0
        or total_age_ms != Decimal(event_age_ms) + uncertainty_ms
        or total_age_ms > Decimal(2_000)
        or evaluated_at_utc < _parse_utc_timestamp(event.processed_at_utc)
        or evaluated_at_utc < _parse_utc_timestamp(event.receipt.received_at_utc)
    ):
        raise EthUsdcPublicCycleError("event clock age, uncertainty, or processing order is invalid")
    index_reference = event.index_reference
    if (
        type(index_reference) is not StreamIndexPrice
        or index_reference.index_name != "eth_usdc"
        or index_reference.received_monotonic_ns > event.receipt.received_monotonic_ns
        or _parse_utc_timestamp(index_reference.received_at_utc)
        > _parse_utc_timestamp(event.receipt.received_at_utc)
        or len(index_reference.payload_sha256) != 64
        or any(character not in "0123456789abcdef" for character in index_reference.payload_sha256)
    ):
        raise EthUsdcPublicCycleError("event lacks a prior hash-bound ETH_USDC index reference")
    alignment = validate_index_quote_alignment(
        index_reference,
        quote_timestamp_ms=event.book.timestamp_ms,
        clock_uncertainty_ms=uncertainty_ms,
    )
    if not alignment.valid:
        raise EthUsdcPublicCycleError(
            f"event index-to-book alignment failed: {alignment.reason_code}"
        )
    received_at_utc = _parse_utc_timestamp(event.receipt.received_at_utc)
    requested_at_utc = _parse_utc_timestamp(event.subscription_sent_at_utc)
    venue_timestamp_utc = _epoch_ms_to_utc(event.book.timestamp_ms)
    if (
        requested_at_utc > received_at_utc
        or evaluated_at_utc < venue_timestamp_utc
        or evaluated_at_utc - venue_timestamp_utc > timedelta(milliseconds=2_000)
    ):
        raise EthUsdcPublicCycleError("event violates local chronology or 2000 ms freshness guard")
    book = EthUsdcOrderBook(
        instrument_name=event.book.instrument_name,
        state="open",
        venue_timestamp_utc=venue_timestamp_utc,
        local_requested_at_utc=requested_at_utc,
        local_received_at_utc=received_at_utc,
        change_id=event.book.change_id,
        bids=tuple(EthUsdcPriceLevel(level.price_usdc_per_eth, level.amount_eth) for level in event.book.bids),
        asks=tuple(EthUsdcPriceLevel(level.price_usdc_per_eth, level.amount_eth) for level in event.book.asks),
        source_response_sha256=event.receipt.payload_sha256,
        continuity_state="WS_CONTIGUOUS_CHANGE_ID",
        temporal_quality=event.book.temporal_quality,
        temporal_quality_reason_code=event.book.temporal_quality_reason_code,
        source_payload_sha256=event.book.source_payload_sha256,
        temporal_quality_trigger_payload_sha256=(
            event.book.temporal_quality_trigger_payload_sha256
        ),
    )
    return book, index_reference, evaluated_at_utc, server_time_ms


def _parse_utc_timestamp(value: object) -> datetime:
    if type(value) is not str or not value.endswith("Z"):
        raise ValueError("UTC timestamp must end in Z")
    parsed = datetime.fromisoformat(value[:-1] + "+00:00")
    if parsed.utcoffset() != timedelta(0):
        raise ValueError("timestamp must be UTC")
    return parsed


@dataclass(frozen=True, slots=True)
class EthUsdcPublicSnapshot:
    candidate: FrozenEthUsdcCandidate
    instrument: EthUsdcInstrument
    book: EthUsdcOrderBook
    index_price_usdc_per_eth: Decimal
    selection_server_time_ms: int
    book_server_time_ms: int
    source_identity: str
    requests: tuple[PublicRequestEvidence, ...]
    response_body_bytes: int
    freshness_diagnostic: dict[str, object]
    raw_responses: tuple[tuple[str, bytes], ...] = ()

    @property
    def quote_id(self) -> str:
        event_key = self.freshness_diagnostic.get("event_idempotency_key")
        if type(event_key) is str and len(event_key) == 32 and all(
            character in "0123456789abcdef" for character in event_key
        ):
            return event_key
        return self.book.source_response_sha256[:32]

    def to_evidence(
        self,
        *,
        mission_id: str = "OV1_ETH_USDC_OPTIONS_PAPER_LIFECYCLE_003",
    ) -> dict[str, object]:
        if mission_id not in ETH_USDC_PAPER_EVIDENCE_MISSION_IDS:
            raise ValueError("snapshot evidence mission ID is not authorized by this adapter")
        return {
            "mission_id": mission_id,
            "source_identity": self.source_identity,
            "selection_rule": self.candidate.selection_rule,
            "selection_cutoff_utc": _utc_text(self.candidate.selection_cutoff_utc),
            "selection_server_time_ms": self.selection_server_time_ms,
            "selection_index_usdc_per_eth": str(self.index_price_usdc_per_eth),
            "candidate_instrument_name": self.instrument.instrument_name,
            "candidate_instrument_id": self.instrument.instrument_id,
            "candidate_freeze_inventory_sha256": self.candidate.inventory_body_sha256,
            "option_price_inspected_before_freeze": False,
            "book_venue_timestamp_utc": _utc_text(self.book.venue_timestamp_utc),
            "book_local_requested_at_utc": _utc_text(self.book.local_requested_at_utc),
            "book_local_received_at_utc": _utc_text(self.book.local_received_at_utc),
            "book_server_time_ms": self.book_server_time_ms,
            "book_change_id": self.book.change_id,
            "book_continuity_state": self.book.continuity_state,
            "book_temporal_quality": self.book.temporal_quality,
            "book_temporal_quality_reason_code": self.book.temporal_quality_reason_code,
            "book_source_payload_sha256": self.book.source_payload_sha256,
            "book_temporal_quality_trigger_payload_sha256": (
                self.book.temporal_quality_trigger_payload_sha256
            ),
            "book_response_sha256": self.book.source_response_sha256,
            "book_freshness_diagnostic": self.freshness_diagnostic,
            "book_best_bid_usdc_per_eth": str(self.book.bids[0].price_usdc_per_eth),
            "book_best_bid_depth_eth": str(self.book.bids[0].amount_eth),
            "book_best_ask_usdc_per_eth": str(self.book.asks[0].price_usdc_per_eth),
            "book_best_ask_depth_eth": str(self.book.asks[0].amount_eth),
            "book_bids": [
                {"price_usdc_per_eth": str(level.price_usdc_per_eth), "amount_eth": str(level.amount_eth)}
                for level in self.book.bids
            ],
            "book_asks": [
                {"price_usdc_per_eth": str(level.price_usdc_per_eth), "amount_eth": str(level.amount_eth)}
                for level in self.book.asks
            ],
            "request_count": len(self.requests),
            "response_body_bytes": self.response_body_bytes,
            "request_receipts": [_request_payload(item) for item in self.requests],
            "orders_or_private_api_calls": 0,
            "raw_response_capture_enabled": bool(self.raw_responses),
        }


def acquire_initial_snapshot(
    client: BoundedDeribitPublicRpc,
    *,
    freeze_path: Path,
    repository_root: Path,
    separate_owner_grant_confirmed: bool = False,
    mission_id: str = "OV1_ETH_USDC_OPTIONS_PAPER_LIFECYCLE_003",
) -> EthUsdcPublicSnapshot:
    """Fetch and freeze one full-universe candidate before reading its option quote.

    The sequence is inventory, index, cutoff, freeze, selected detail, one book,
    then a server-time freshness bracket. It uses six public POSTs and cannot
    reduce the universe after seeing option prices.
    """
    if type(client) is not BoundedDeribitPublicRpc:
        raise TypeError("bounded Deribit public client is required")
    if separate_owner_grant_confirmed is not True:
        raise EthUsdcPublicCycleError("a separate owner grant is required before any public POST")
    if mission_id not in {
        "OV1_ETH_USDC_OPTIONS_PAPER_LIFECYCLE_003",
        "OV1_ETH_USDC_OPTIONS_PUBLIC_PAPER_CYCLE_004",
        "OV1_DERIBIT_RPC_CORRELATION_REPAIR_005",
        "OV1_ETH_USDC_OPTIONS_PUBLIC_CYCLE_006",
        "OV1_ETH_USDC_ORDER_BOOK_FRESHNESS_DIAGNOSTIC_007",
    }:
        raise EthUsdcPublicCycleError("snapshot mission ID is not authorized by this adapter")
    start = len(client.requests)
    if start != 0:
        raise EthUsdcPublicCycleError("initial snapshot requires an otherwise unused per-cycle client")

    inventory_response = client.post(
        "public/get_instruments",
        {"currency": "USDC", "kind": "option", "expired": False},
    )
    rows = parse_inventory(inventory_response.result)
    index_response = client.post("public/get_index_price", {"index_name": "eth_usdc"})
    index_price = parse_index_price(index_response.result)
    cutoff_response = client.post("public/get_time")
    selection_time_ms = parse_server_time(cutoff_response.result)
    candidate = select_candidate(
        rows,
        index_price_usdc_per_eth=index_price,
        cutoff_utc=_epoch_ms_to_utc(selection_time_ms),
        inventory_sha256=_require_hash(inventory_response.request.body_sha256),
        index_response=index_response.request,
    )

    # The durable freeze precedes any request that can expose the selected
    # option's ask. A pre-existing freeze is a hard stop.
    freeze_candidate(
        candidate,
        freeze_path,
        repository_root=repository_root,
        mission_id=mission_id,
    )
    detail_response = client.post(
        "public/get_instrument", {"instrument_name": candidate.instrument.instrument_name}
    )
    instrument = EthUsdcInstrument.from_api(detail_response.result)
    if instrument != candidate.instrument:
        raise EthUsdcPublicCycleError("selected instrument detail differs from frozen inventory")
    book_response = client.post(
        "public/get_order_book",
        {"instrument_name": instrument.instrument_name, "depth": 5},
    )
    book_time_response = client.post("public/get_time")
    book, freshness_diagnostic = diagnose_order_book_observation(
        book_response.result,
        instrument=instrument,
        book_request=book_response.request,
        get_time_before=cutoff_response,
        get_time_after=book_time_response,
    )
    book_time_ms = parse_server_time(book_time_response.result)

    if len(client.requests) - start > 12 or client.total_body_bytes > 20 * 1024 * 1024:
        raise EthUsdcPublicCycleError("public request or body budget was exceeded")
    freeze_identity = {
        "selection_rule": candidate.selection_rule,
        "cutoff_utc": _utc_text(candidate.selection_cutoff_utc),
        "inventory_sha256": candidate.inventory_body_sha256,
        "index_response_sha256": candidate.index_body_sha256,
        "index_price_usdc_per_eth": str(index_price),
        "instrument_name": instrument.instrument_name,
        "instrument_id": instrument.instrument_id,
        "strike_usdc_per_eth": str(instrument.strike_usdc_per_eth),
        "expiry_utc": _utc_text(instrument.expiry_utc),
    }
    source_identity = hashlib.sha256(
        json.dumps(freeze_identity, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    raw = tuple(
        (method, response.raw_body)
        for method, response in (
            ("inventory", inventory_response),
            ("index", index_response),
            ("selection_time", cutoff_response),
            ("instrument", detail_response),
            ("book", book_response),
            ("book_time", book_time_response),
        )
        if response.raw_body is not None
    )
    return EthUsdcPublicSnapshot(
        candidate=candidate,
        instrument=instrument,
        book=book,
        index_price_usdc_per_eth=index_price,
        selection_server_time_ms=selection_time_ms,
        book_server_time_ms=book_time_ms,
        source_identity=source_identity,
        requests=tuple(client.requests[start:]),
        response_body_bytes=client.total_body_bytes,
        freshness_diagnostic=freshness_diagnostic,
        raw_responses=raw,
    )


def acquire_exit_snapshot(
    client: BoundedDeribitPublicRpc,
    *,
    instrument: EthUsdcInstrument,
    separate_owner_grant_confirmed: bool = False,
) -> tuple[EthUsdcOrderBook, Decimal, int, tuple[PublicRequestEvidence, ...]]:
    """Fetch one exit index, one exit book, and its post-book freshness bracket."""
    if separate_owner_grant_confirmed is not True:
        raise EthUsdcPublicCycleError("a separate owner grant is required before any public POST")
    start = len(client.requests)
    index_response = client.post("public/get_index_price", {"index_name": "eth_usdc"})
    index_price = parse_index_price(index_response.result)
    response = client.post(
        "public/get_order_book",
        {"instrument_name": instrument.instrument_name, "depth": 5},
    )
    book = EthUsdcOrderBook.from_api(response.result, instrument=instrument, request=response.request)
    time_response = client.post("public/get_time")
    time_ms = parse_server_time(time_response.result)
    book.validate_freshness(time_ms)
    if len(client.requests) > 12 or client.total_body_bytes > 20 * 1024 * 1024:
        raise EthUsdcPublicCycleError("public request or body budget was exceeded")
    return book, index_price, time_ms, tuple(client.requests[start:])


def evaluate_validated_stream_snapshot_once(
    snapshot: EthUsdcPublicSnapshot,
    *,
    settings: EthUsdcPaperSettings,
    journal: PaperJournal,
    evidence_directory: Path,
    mission_id: str,
    market_provenance_label: str = PAPER_PUBLIC_MARKET_LABEL,
    emergency_stop: bool = False,
) -> EthUsdcCycleResult:
    """Run one normal-mode paper decision from a quality-gated WS snapshot.

    The network collector is deliberately separate. This runtime boundary only
    accepts an already frozen candidate and a stream book with a passing 2 s
    event-age diagnostic plus at least one contiguous incremental update.
    """
    if mission_id not in ETH_USDC_STREAM_PAPER_MISSION_IDS:
        raise EthUsdcPublicCycleError("stream snapshot evaluation mission ID is not authorized")
    if type(snapshot) is not EthUsdcPublicSnapshot:
        raise TypeError("existing public snapshot contract is required")
    if type(settings) is not EthUsdcPaperSettings or type(journal) is not PaperJournal:
        raise TypeError("existing paper settings and journal are required")
    if (
        type(market_provenance_label) is not str
        or market_provenance_label not in PAPER_PROVENANCE_LABELS
    ):
        raise EthUsdcPublicCycleError(
            "stream market provenance label is unsupported"
        )
    if settings.paper_live_enabled or settings.probe_enabled:
        raise EthUsdcPublicCycleError("Mission 008 requires paper live and engineering probe gates to remain false")
    diagnostic = snapshot.freshness_diagnostic
    if (
        type(diagnostic) is not dict
        or type(snapshot.book.temporal_quality) is not str
        or snapshot.book.temporal_quality not in STRATEGY_ADMISSIBLE_TEMPORAL_QUALITIES
        or diagnostic.get("temporal_quality") != snapshot.book.temporal_quality
    ):
        raise EthUsdcPublicCycleError(
            "book temporal quality is missing, mismatched, or unqualified"
        )
    try:
        snapshot.book.validate_temporal_quality()
    except ValueError as exc:
        raise EthUsdcPublicCycleError(
            "book temporal quality metadata or source binding is invalid"
        ) from exc
    final_age = diagnostic.get("final_event_age_ms") if type(diagnostic) is dict else None
    clock_validation = diagnostic.get("clock_validation") if type(diagnostic) is dict else None
    stream_evidence_hash = (
        diagnostic.get("stream_event_sha256", diagnostic.get("stream_transcript_sha256"))
        if type(diagnostic) is dict
        else None
    )
    final_change_id = diagnostic.get("final_change_id") if type(diagnostic) is dict else None
    final_timestamp_ms = diagnostic.get("final_timestamp_ms") if type(diagnostic) is dict else None
    event_clock_mode = diagnostic.get("event_clock_mode") if type(diagnostic) is dict else None
    event_age_uncertainty_ms = diagnostic.get("event_age_uncertainty_ms") if type(diagnostic) is dict else None
    observation_classification = (
        diagnostic.get("observation_classification") if type(diagnostic) is dict else None
    )
    actionability_classification = (
        diagnostic.get("actionability_classification") if type(diagnostic) is dict else None
    )
    actionability_reason_codes = (
        diagnostic.get("actionability_reason_codes") if type(diagnostic) is dict else None
    )
    market_data_provenance = (
        diagnostic.get("market_data_provenance") if type(diagnostic) is dict else None
    )
    market_source_identity = (
        diagnostic.get("market_source_identity_sha256") if type(diagnostic) is dict else None
    )
    clock_bound_qualification = (
        diagnostic.get("clock_bound_qualification") if type(diagnostic) is dict else None
    )
    event_age_upper_bound_ms = (
        diagnostic.get("event_age_upper_bound_ms") if type(diagnostic) is dict else None
    )
    incremental_update_count = (
        diagnostic.get("incremental_update_count") if type(diagnostic) is dict else None
    )
    try:
        event_age_uncertainty = Decimal(str(event_age_uncertainty_ms))
    except (InvalidOperation, TypeError, ValueError):
        event_age_uncertainty = None
    computed_age = (
        snapshot.book_server_time_ms - final_timestamp_ms
        if type(final_timestamp_ms) is int
        else None
    )
    if (
        type(diagnostic) is not dict
        or diagnostic.get("validation") != "PASS"
        or diagnostic.get("reason_code") is not None
        or diagnostic.get("accepted_freshness_threshold_ms") != 2_000
        or observation_classification != OBSERVED_UNQUALIFIED
        or actionability_classification != ACTIONABLE_VERIFIED
        or actionability_reason_codes != []
        or market_data_provenance
        not in {CONTROLLED_SYNTHETIC_FIXTURE_LABEL, REAL_PUBLIC_MARKET_OBSERVATION_LABEL}
        or market_source_identity != snapshot.source_identity
        or (
            market_data_provenance == REAL_PUBLIC_MARKET_OBSERVATION_LABEL
            and (
                clock_bound_qualification != "AUTHORITATIVE_HARD_BOUND"
                or type(event_age_upper_bound_ms) is not int
                or not 0 <= event_age_upper_bound_ms <= 2_000
            )
        )
        or (
            market_data_provenance == CONTROLLED_SYNTHETIC_FIXTURE_LABEL
            and clock_bound_qualification != "CONTROLLED_SYNTHETIC_FIXTURE"
        )
        or diagnostic.get("book_continuity") != "WS_CONTIGUOUS_CHANGE_ID"
        or type(incremental_update_count) is not int
        or incremental_update_count < 1
        or type(final_age) is not int
        or not 0 <= final_age <= 2_000
        or computed_age != final_age
        or final_change_id != snapshot.book.change_id
        or final_timestamp_ms is None
        or type(clock_validation) is not dict
        or clock_validation.get("validation") != "PASS"
        or type(stream_evidence_hash) is not str
        or len(stream_evidence_hash) != 64
        or any(character not in "0123456789abcdef" for character in stream_evidence_hash)
        or (
            event_clock_mode == "EVENT_PROCESSING"
            and (
                event_age_uncertainty is None
                or not event_age_uncertainty.is_finite()
                or event_age_uncertainty < 0
                or Decimal(final_age) + event_age_uncertainty > Decimal(2_000)
            )
        )
        or snapshot.book.continuity_state != "WS_CONTIGUOUS_CHANGE_ID"
    ):
        raise EthUsdcPublicCycleError("stream snapshot did not pass continuity and freshness admission")
    adapter = EthUsdcOptionsPaperAdapter(
        journal=journal,
        settings=settings,
        fee_policy=standard_fee_policy(snapshot.instrument),
        evidence_directory=evidence_directory,
        mission_id=mission_id,
        market_provenance_label=market_provenance_label,
    )
    result = adapter.evaluate_entry(
        candidate=snapshot.candidate,
        instrument=snapshot.instrument,
        book=snapshot.book,
        index_price_usdc_per_eth=snapshot.index_price_usdc_per_eth,
        server_time_ms=snapshot.book_server_time_ms,
        source_identity=snapshot.source_identity,
        quote_id=snapshot.quote_id,
        explicit_probe_invocation=False,
        emergency_stop=emergency_stop,
    )
    if result.decision != "NO_TRADE":
        raise EthUsdcPublicCycleError("normal Mission 008 evaluation must remain NO_TRADE without a signal")
    return result


def evaluate_validated_stream_event_once(
    snapshot: EthUsdcPublicSnapshot,
    *,
    settings: EthUsdcPaperSettings,
    journal: PaperJournal,
    evidence_directory: Path,
    mission_id: str = "OV1_ETH_USDC_EVENT_DRIVEN_PAPER_GATE_009",
    market_provenance_label: str = PAPER_PUBLIC_MARKET_LABEL,
    emergency_stop: bool = False,
) -> EthUsdcStreamPaperEvaluation:
    """Evaluate one event once; replay of its durable change ID is a no-op."""
    if type(snapshot) is not EthUsdcPublicSnapshot:
        raise TypeError("existing public snapshot contract is required")
    if type(journal) is not PaperJournal:
        raise TypeError("existing paper journal is required")
    if mission_id not in ETH_USDC_EVENT_DRIVEN_PAPER_MISSION_IDS:
        raise EthUsdcPublicCycleError("event-driven evaluation mission ID is not authorized")
    if (
        type(market_provenance_label) is not str
        or market_provenance_label not in PAPER_PROVENANCE_LABELS
    ):
        raise EthUsdcPublicCycleError("stream market provenance label is unsupported")
    if type(emergency_stop) is not bool:
        raise TypeError("emergency_stop must be a boolean")
    quote_id = snapshot.quote_id
    existing = next(
        (
            event
            for event in journal.events()
            if event.event_type == "PAPER_DECISION"
            and json.loads(event.payload_json).get("quote_id") == quote_id
        ),
        None,
    )
    if existing is not None:
        payload = json.loads(existing.payload_json)
        if payload.get("source_identity") != snapshot.source_identity:
            raise EthUsdcPublicCycleError(
                "duplicate event quote ID is already bound to different source evidence"
            )
        if payload.get("provenance") != market_provenance_label:
            raise EthUsdcPublicCycleError(
                "duplicate event quote ID is already bound to different market provenance"
            )
        return EthUsdcStreamPaperEvaluation(
            status="DUPLICATE_NOOP",
            quote_id=quote_id,
            decision=payload.get("action") if type(payload.get("action")) is str else None,
            reason=payload.get("reason_code") if type(payload.get("reason_code")) is str else None,
            decision_event_sha256=existing.event_hash,
            result=None,
        )
    result = evaluate_validated_stream_snapshot_once(
        snapshot,
        settings=settings,
        journal=journal,
        evidence_directory=evidence_directory,
        mission_id=mission_id,
        market_provenance_label=market_provenance_label,
        emergency_stop=emergency_stop,
    )
    if result.journal_result is None or result.journal_result.decision_event is None:
        raise EthUsdcPublicCycleError("event evaluation did not persist a durable paper decision")
    return EthUsdcStreamPaperEvaluation(
        status="DECISION_DURABLE",
        quote_id=quote_id,
        decision=result.decision,
        reason=result.reason,
        decision_event_sha256=result.journal_result.decision_event.event_hash,
        result=result,
    )


def persist_mandatory_receipt(path: Path, payload: dict[str, object], *, repository_root: Path) -> Path:
    """Persist required decision/accounting evidence outside the repository."""
    target = Path(path).expanduser().resolve()
    root = Path(repository_root).resolve()
    if target == root or root in target.parents:
        raise EthUsdcPublicCycleError("paper evidence receipt must be outside the Git repository")
    if target.exists():
        raise FileExistsError("paper evidence receipt already exists")
    target.parent.mkdir(parents=True, exist_ok=True)
    encoded = json.dumps(payload, sort_keys=True, indent=2, ensure_ascii=False) + "\n"
    with target.open("x", encoding="utf-8", newline="\n") as stream:
        stream.write(encoded)
        stream.flush()
        os_fsync = getattr(stream, "fileno", None)
        if callable(os_fsync):
            import os

            os.fsync(os_fsync())
    return target


def persist_optional_raw_capture(
    snapshot: EthUsdcPublicSnapshot,
    directory: Path,
    *,
    repository_root: Path,
    settings: EthUsdcPaperSettings,
) -> tuple[Path, ...]:
    """Write raw bodies only when capture is enabled; decision evidence is separate."""
    if not settings.data_capture_enabled:
        if snapshot.raw_responses:
            raise EthUsdcPublicCycleError("raw responses exist while optional capture is disabled")
        return ()
    target_dir = Path(directory).expanduser().resolve()
    root = Path(repository_root).resolve()
    if target_dir == root or root in target_dir.parents:
        raise EthUsdcPublicCycleError("raw capture directory must be outside the Git repository")
    if not snapshot.raw_responses:
        raise EthUsdcPublicCycleError("capture is enabled but raw responses were not retained")
    target_dir.mkdir(parents=True, exist_ok=True)
    paths: list[Path] = []
    for name, body in snapshot.raw_responses:
        digest = hashlib.sha256(body).hexdigest()
        target = target_dir / f"{name}-{digest}.json"
        with target.open("xb") as stream:
            stream.write(body)
            stream.flush()
        paths.append(target)
    return tuple(paths)


def _request_payload(value: PublicRequestEvidence) -> dict[str, object]:
    return {
        "sequence": value.sequence,
        "method": value.method,
        "http_method": value.http_method,
        "params": value.params,
        "params_sha256": value.params_sha256,
        "request_url": value.request_url,
        "requested_at_utc": value.requested_at_utc,
        "received_at_utc": value.received_at_utc,
        "request_id": value.request_id,
        "request_id_type": value.request_id_type,
        "request_body_bytes": value.request_body_bytes,
        "request_body_sha256": value.request_body_sha256,
        "response_id_json": value.response_id_json,
        "response_id_type": value.response_id_type,
        "server_us_in": value.server_us_in,
        "server_us_out": value.server_us_out,
        "http_status": value.http_status,
        "body_bytes": value.body_bytes,
        "body_complete": value.complete,
        "body_sha256": value.body_sha256,
        "content_encoding": value.content_encoding,
        "content_type": value.content_type,
        "redirect_followed": value.redirect_followed,
        "retry_count": value.retry_count,
        "error_code": value.error_code,
        "rpc_error_code": value.rpc_error_code,
        "rpc_error_message": value.rpc_error_message,
        "response_summary_json": value.response_summary_json,
        "rejection_reason": value.rejection_reason,
    }


def _require_hash(value: str | None) -> str:
    if type(value) is not str or len(value) != 64:
        raise EthUsdcPublicCycleError("complete source response SHA-256 is required")
    return value


def _epoch_ms_to_utc(value: int) -> datetime:
    return datetime(1970, 1, 1, tzinfo=UTC) + timedelta(milliseconds=value)


def _utc_text(value: datetime) -> str:
    offset = value.utcoffset()
    if value.tzinfo is None or offset is None or offset.total_seconds() != 0:
        raise EthUsdcPublicCycleError("timestamp must be aware UTC")
    return value.isoformat(timespec="microseconds").replace("+00:00", "Z")
