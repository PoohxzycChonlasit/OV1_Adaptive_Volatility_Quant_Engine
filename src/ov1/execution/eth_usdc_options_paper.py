"""Paper-only ETH_USDC call lifecycle using Decimal economics and PaperJournal.

This adapter has no venue client. It consumes already validated public book
snapshots and records simulated cashflows through the existing hash-chained
paper journal. The engineering probe is never a strategy signal.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from decimal import ROUND_DOWN, Decimal, localcontext
from pathlib import Path

from ov1.accounting.paper_ledger import (
    PaperDecisionResult,
    PaperJournal,
    PaperJournalState,
    PaperOrderMarketEventResult,
    PaperOrderOpenResult,
    PaperOrderStatus,
    PaperOrderStatusResult,
)
from ov1.domain.enums import (
    CapabilityState,
    DataValidity,
    DecisionAuthority,
    EvidenceTier,
    LivePromotionState,
    ModelValidity,
    OrderMode,
    OrderSide,
    PositionStructure,
    RiskBehavior,
    RuntimeState,
)
from ov1.domain.models import OrderIntent
from ov1.execution.economics import FeeSchedule
from ov1.execution.paper import (
    ETH_USDC_OPTIONS_PROBE_STRATEGY_ID,
    PAPER_PROVENANCE_LABELS,
    PAPER_PUBLIC_MARKET_LABEL,
    SYNTHETIC_ETH_USDC_LONG_CALL_INSTRUMENT,
    PaperCommand,
    PaperFill,
    PaperIntent,
)
from ov1.market.deribit.eth_usdc_options import (
    ETH_USDC_PAPER_EVIDENCE_MISSION_IDS,
    ETH_USDC_SELECTION_RULE,
    EthUsdcInstrument,
    EthUsdcOrderBook,
    EthUsdcPriceLevel,
    FrozenEthUsdcCandidate,
    STRATEGY_ADMISSIBLE_TEMPORAL_QUALITIES,
)
from ov1.risk.authority import RiskAssessment, evaluate_new_risk

ZERO = Decimal("0")
ONE = Decimal("1")
NAV_USDC = Decimal("100")
RISK_CAP_USDC = Decimal("5")
MAX_PAPER_CYCLES = 1
PROBE_MAX_HOLD_SECONDS = 60
_QUOTE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,80}$")


class EthUsdcPaperError(ValueError):
    """A fail-closed ETH_USDC paper decision or accounting error."""


@dataclass(frozen=True, slots=True)
class EthUsdcPaperSettings:
    paper_live_enabled: bool = False
    probe_enabled: bool = False
    data_capture_enabled: bool = False
    entry_emergency_stop: bool = False
    initial_cash_usdc: Decimal = NAV_USDC
    max_risk_usdc: Decimal = RISK_CAP_USDC
    max_cycles: int = MAX_PAPER_CYCLES
    probe_max_hold_seconds: int = PROBE_MAX_HOLD_SECONDS

    def __post_init__(self) -> None:
        if any(
            type(value) is not bool
            for value in (
                self.paper_live_enabled,
                self.probe_enabled,
                self.data_capture_enabled,
                self.entry_emergency_stop,
            )
        ):
            raise EthUsdcPaperError("paper lifecycle environment gates must be booleans")
        if (
            type(self.initial_cash_usdc) is not Decimal
            or type(self.max_risk_usdc) is not Decimal
            or type(self.max_cycles) is not int
            or type(self.probe_max_hold_seconds) is not int
            or not self.initial_cash_usdc.is_finite()
            or not self.max_risk_usdc.is_finite()
        ):
            raise EthUsdcPaperError("paper limits require exact bounded numeric types")
        if (
            self.initial_cash_usdc != NAV_USDC
            or self.max_risk_usdc != RISK_CAP_USDC
            or self.max_cycles != MAX_PAPER_CYCLES
            or self.probe_max_hold_seconds != PROBE_MAX_HOLD_SECONDS
        ):
            raise EthUsdcPaperError("mission NAV, risk cap, hold interval, and cycle limit are frozen")

    @classmethod
    def from_env(cls, values: Mapping[str, str] | None = None) -> EthUsdcPaperSettings:
        env = os.environ if values is None else values

        def boolean(name: str, default: bool) -> bool:
            value = env.get(name)
            if value is None:
                return default
            lowered = value.strip().lower()
            if lowered not in {"true", "false"}:
                raise EthUsdcPaperError(f"{name} must be true or false")
            return lowered == "true"

        def decimal(name: str, default: Decimal) -> Decimal:
            raw = env.get(name)
            if raw is None:
                return default
            try:
                value = Decimal(raw)
            except Exception as exc:
                raise EthUsdcPaperError(f"{name} must be a decimal string") from exc
            if not value.is_finite():
                raise EthUsdcPaperError(f"{name} must be finite")
            return value

        try:
            cycles = int(env.get("OV1_OPTIONS_PAPER_MAX_CYCLES", str(MAX_PAPER_CYCLES)))
        except ValueError as exc:
            raise EthUsdcPaperError("OV1_OPTIONS_PAPER_MAX_CYCLES must be an integer") from exc
        if boolean("OV1_LIVE_TRADING_ENABLED", False) or boolean("OV1_OWNER_LIVE_AUTHORIZED", False):
            raise EthUsdcPaperError("real trading flags must remain false")
        settings = cls(
            paper_live_enabled=boolean("OV1_OPTIONS_PAPER_LIVE_ENABLED", False),
            probe_enabled=boolean("OV1_OPTIONS_PAPER_PROBE_ENABLED", False),
            data_capture_enabled=boolean("OV1_OPTIONS_DATA_CAPTURE_ENABLED", False),
            entry_emergency_stop=boolean("OV1_OPTIONS_PAPER_ENTRY_EMERGENCY_STOP", False),
            initial_cash_usdc=decimal("OV1_OPTIONS_PAPER_INITIAL_CASH", NAV_USDC),
            max_risk_usdc=decimal("OV1_OPTIONS_PAPER_MAX_RISK_USDC", RISK_CAP_USDC),
            max_cycles=cycles,
        )
        if (
            settings.initial_cash_usdc != NAV_USDC
            or settings.max_risk_usdc != RISK_CAP_USDC
            or settings.max_cycles != MAX_PAPER_CYCLES
        ):
            raise EthUsdcPaperError("mission NAV, risk cap, and cycle limit are frozen")
        return settings

    @property
    def autonomous_worker_enabled(self) -> bool:
        """No autonomous worker is implemented or started by this module."""
        return False

    @property
    def autonomous_worker_requested(self) -> bool:
        """Expose the gate value without implying a worker exists."""
        return self.paper_live_enabled


@dataclass(frozen=True, slots=True)
class DepthWalk:
    quantity_eth: Decimal
    notional_usdc: Decimal
    average_price_usdc_per_eth: Decimal
    worst_price_usdc_per_eth: Decimal
    levels_consumed: int
    requested_quantity_eth: Decimal
    unfilled_quantity_eth: Decimal

    def __post_init__(self) -> None:
        if any(
            type(value) is not Decimal or not value.is_finite() or value < ZERO
            for value in (
                self.quantity_eth,
                self.notional_usdc,
                self.average_price_usdc_per_eth,
                self.worst_price_usdc_per_eth,
                self.requested_quantity_eth,
                self.unfilled_quantity_eth,
            )
        ):
            raise EthUsdcPaperError("depth walk contains an invalid Decimal")
        if (
            self.quantity_eth <= ZERO
            or self.requested_quantity_eth != self.quantity_eth + self.unfilled_quantity_eth
            or self.notional_usdc <= ZERO
            or self.average_price_usdc_per_eth <= ZERO
            or self.worst_price_usdc_per_eth <= ZERO
            or type(self.levels_consumed) is not int
            or self.levels_consumed < 1
        ):
            raise EthUsdcPaperError("depth walk quantity or level accounting is inconsistent")


@dataclass(frozen=True, slots=True)
class EthUsdcFeePolicy:
    taker_rate: Decimal
    option_premium_cap_fraction: Decimal
    delivery_rate: Decimal
    delivery_cap_fraction: Decimal
    schedule_id: str
    schedule_version: str
    schedule_effectivity: str
    daily_delivery_scope_resolved: bool
    daily_delivery_authority_from_utc: datetime | None
    effective_fee_status: str = "UNKNOWN"

    @classmethod
    def from_schedule(
        cls,
        schedule: FeeSchedule,
        *,
        instrument_taker_commission: Decimal,
    ) -> EthUsdcFeePolicy:
        if type(schedule) is not FeeSchedule:
            raise EthUsdcPaperError("fee policy requires the existing typed public fee schedule")
        if type(instrument_taker_commission) is not Decimal or instrument_taker_commission < ZERO:
            raise EthUsdcPaperError("instrument taker commission is invalid")
        return cls(
            taker_rate=max(schedule.taker_rate, instrument_taker_commission),
            option_premium_cap_fraction=schedule.option_premium_cap_fraction,
            delivery_rate=schedule.delivery_rate,
            delivery_cap_fraction=schedule.delivery_cap_fraction,
            schedule_id=schedule.schedule_id,
            schedule_version=schedule.version,
            schedule_effectivity=schedule.effectivity_state,
            daily_delivery_scope_resolved=schedule.daily_delivery_fee_resolved,
            daily_delivery_authority_from_utc=schedule.daily_delivery_research_authority_from_utc,
        )

    def fee(
        self,
        *,
        index_price: Decimal,
        quantity_contracts: Decimal,
        contract_size_eth_per_contract: Decimal,
        option_premium_usdc_per_eth: Decimal,
    ) -> Decimal:
        _positive(index_price, "index price")
        _positive(quantity_contracts, "quantity in contracts")
        _positive(contract_size_eth_per_contract, "ETH contract size")
        _positive(option_premium_usdc_per_eth, "option premium per ETH")
        with localcontext() as context:
            context.prec = 80
            fee_per_eth = min(
                self.taker_rate * index_price,
                self.option_premium_cap_fraction * option_premium_usdc_per_eth,
            )
            return fee_per_eth * quantity_contracts * contract_size_eth_per_contract

    def delivery_fee(
        self,
        *,
        index_price: Decimal,
        quantity_eth: Decimal,
        intrinsic_per_eth: Decimal,
        expiry_utc: datetime,
        as_of_utc: datetime,
        daily_expiry: bool,
    ) -> Decimal:
        if intrinsic_per_eth <= ZERO:
            return ZERO
        if daily_expiry and (
            not self.daily_delivery_scope_resolved
            or self.daily_delivery_authority_from_utc is None
            or as_of_utc < self.daily_delivery_authority_from_utc
            or expiry_utc <= self.daily_delivery_authority_from_utc
        ):
            raise EthUsdcPaperError("daily ETH_USDC delivery-fee scope is unresolved")
        intrinsic = intrinsic_per_eth * quantity_eth
        return min(
            index_price * quantity_eth * self.delivery_rate,
            intrinsic * self.delivery_cap_fraction,
        )


@dataclass(frozen=True, slots=True)
class EthUsdcRiskReceipt:
    quantity_eth: Decimal
    ask_notional_usdc: Decimal
    underlying_notional_usdc: Decimal
    adverse_tick_allowance_usdc: Decimal
    entry_fee_usdc: Decimal
    one_tick_risk_reserve_usdc: Decimal
    maximum_possible_loss_usdc: Decimal
    stressed_risk_load_usdc: Decimal
    risk_budget_usdc: Decimal
    risk_headroom_usdc: Decimal
    permitted: bool
    reason: str | None
    risk_authority_decision: str
    fee_policy_id: str
    fee_policy_version: str
    fee_effectivity: str
    effective_fee_status: str = "UNKNOWN"


@dataclass(frozen=True, slots=True)
class EthUsdcCycleResult:
    market_state: str
    risk_state: str
    strategy_state: str
    paper_fill_state: str
    decision: str
    reason: str
    risk: EthUsdcRiskReceipt | None = None
    journal_result: PaperDecisionResult | None = None
    evidence: dict[str, object] | None = None


@dataclass(frozen=True, slots=True)
class PendingPaperOrderOpenResult:
    order_id: str
    order: PaperOrderOpenResult
    risk: EthUsdcRiskReceipt
    evidence_path: Path
    evidence_sha256: str


@dataclass(frozen=True, slots=True)
class PendingPaperExitOpenResult:
    order_id: str
    order: PaperOrderOpenResult
    evidence_path: Path
    evidence_sha256: str


@dataclass(frozen=True, slots=True)
class PendingPaperOrderEvaluationResult:
    order_id: str
    market_event_id: str
    outcome: str
    journal_result: PaperOrderMarketEventResult
    evidence_path: Path
    evidence_sha256: str


def walk_marketable_depth(
    levels: tuple[EthUsdcPriceLevel, ...],
    quantity_eth: Decimal,
    *,
    side: str,
    allow_partial: bool = False,
) -> DepthWalk:
    _positive(quantity_eth, "requested ETH quantity")
    if side not in {"BUY", "SELL"}:
        raise EthUsdcPaperError("depth side must be BUY or SELL")
    if type(allow_partial) is not bool:
        raise EthUsdcPaperError("partial paper fill setting must be boolean")
    # ETH_USDC book levels are already validated in best-to-worst order for
    # both sides: ascending asks and descending bids.
    ordered = levels
    remaining = quantity_eth
    notional = ZERO
    worst: Decimal | None = None
    consumed = 0
    with localcontext() as context:
        context.prec = 80
        for level in ordered:
            available = min(remaining, level.amount_eth)
            if available <= ZERO:
                continue
            notional += level.price_usdc_per_eth * available
            remaining -= available
            worst = level.price_usdc_per_eth
            consumed += 1
            if remaining == ZERO:
                break
        if worst is None or (remaining > ZERO and not allow_partial):
            raise EthUsdcPaperError("INSUFFICIENT_DISPLAYED_DEPTH")
        filled_quantity = quantity_eth - remaining
        if filled_quantity <= ZERO:
            raise EthUsdcPaperError("INSUFFICIENT_DISPLAYED_DEPTH")
        return DepthWalk(
            quantity_eth=filled_quantity,
            notional_usdc=notional,
            average_price_usdc_per_eth=notional / filled_quantity,
            worst_price_usdc_per_eth=worst,
            levels_consumed=consumed,
            requested_quantity_eth=quantity_eth,
            unfilled_quantity_eth=remaining,
        )


def standard_fee_policy(instrument: EthUsdcInstrument) -> EthUsdcFeePolicy:
    if (
        type(instrument) is not EthUsdcInstrument
        or instrument.base_currency != "ETH"
        or instrument.quote_currency != "USDC"
        or instrument.settlement_currency != "USDC"
        or instrument.instrument_type != "linear"
    ):
        raise EthUsdcPaperError("published ETH_USDC linear-options fee scenario requires matching metadata")
    if (
        type(instrument.taker_commission) is not Decimal
        or not instrument.taker_commission.is_finite()
        or instrument.taker_commission < ZERO
    ):
        raise EthUsdcPaperError("instrument taker commission is invalid")
    return EthUsdcFeePolicy(
        taker_rate=max(Decimal("0.0003"), instrument.taker_commission),
        option_premium_cap_fraction=Decimal("0.125"),
        delivery_rate=Decimal("0.00015"),
        delivery_cap_fraction=Decimal("0.125"),
        schedule_id="DERIBIT_PUBLISHED_LINEAR_USDC_OPTIONS_STANDARD",
        schedule_version="2026-11-02",
        schedule_effectivity=(
            "PUBLISHED_STANDARD_TAKER_UPPER_BOUND;OWNER_EFFECTIVE_FEE_UNKNOWN;"
            "DAILY_DELIVERY_SCOPE_UNKNOWN"
        ),
        daily_delivery_scope_resolved=False,
        daily_delivery_authority_from_utc=None,
        effective_fee_status="UNKNOWN",
    )


class EthUsdcOptionsPaperAdapter:
    """One-position ETH_USDC paper lifecycle; no market or broker client."""

    def __init__(
        self,
        *,
        journal: PaperJournal,
        settings: EthUsdcPaperSettings,
        fee_policy: EthUsdcFeePolicy,
        evidence_directory: Path,
        mission_id: str = "OV1_ETH_USDC_OPTIONS_PAPER_LIFECYCLE_003",
        market_provenance_label: str = PAPER_PUBLIC_MARKET_LABEL,
    ) -> None:
        if type(journal) is not PaperJournal or type(settings) is not EthUsdcPaperSettings:
            raise TypeError("ETH_USDC paper adapter requires the existing journal and typed settings")
        if type(fee_policy) is not EthUsdcFeePolicy:
            raise TypeError("ETH_USDC paper adapter requires an explicit fee scenario")
        if mission_id not in ETH_USDC_PAPER_EVIDENCE_MISSION_IDS:
            raise EthUsdcPaperError("paper adapter mission ID is not authorized")
        if (
            type(market_provenance_label) is not str
            or market_provenance_label not in PAPER_PROVENANCE_LABELS
        ):
            raise EthUsdcPaperError("market observation provenance label is unsupported")
        evidence_dir = Path(evidence_directory).expanduser().resolve()
        repository_root = Path(__file__).resolve().parents[3]
        if evidence_dir == repository_root or repository_root in evidence_dir.parents:
            raise EthUsdcPaperError("mandatory paper evidence must be stored outside the repository")
        self.journal = journal
        self.settings = settings
        self.fee_policy = fee_policy
        self.mission_id = mission_id
        self.market_provenance_label = market_provenance_label
        self.evidence_directory = evidence_dir
        self.evidence_directory.mkdir(parents=True, exist_ok=True)

    def open_pending_entry(
        self,
        *,
        order_id: str,
        candidate: FrozenEthUsdcCandidate,
        instrument: EthUsdcInstrument,
        book: EthUsdcOrderBook,
        index_price_usdc_per_eth: Decimal,
        index_timestamp_utc: datetime,
        index_source_identity: str,
        server_time_ms: int,
        source_identity: str,
        limit_price_usdc_per_eth: Decimal,
        requested_quantity_eth: Decimal,
        explicit_probe_invocation: bool,
        emergency_stop: bool = False,
    ) -> PendingPaperOrderOpenResult:
        """Reserve paper cash/risk for a frozen BUY; this event is never fill-evaluated."""
        if not self.settings.probe_enabled or explicit_probe_invocation is not True:
            raise EthUsdcPaperError("persistent engineering order requires both probe gates")
        if emergency_stop or self.settings.entry_emergency_stop:
            raise EthUsdcPaperError("entry emergency stop blocks pending paper orders")
        if (
            type(requested_quantity_eth) is not Decimal
            or not requested_quantity_eth.is_finite()
            or requested_quantity_eth <= ZERO
            or type(limit_price_usdc_per_eth) is not Decimal
            or not limit_price_usdc_per_eth.is_finite()
            or limit_price_usdc_per_eth <= ZERO
        ):
            raise EthUsdcPaperError("pending order requires positive finite Decimal terms")
        event_id, market_source_identity = self._pending_market_identity(
            instrument=instrument,
            book=book,
            index_price=index_price_usdc_per_eth,
            index_timestamp=index_timestamp_utc,
            index_source_identity=index_source_identity,
        )
        self._validate_pending_market_event(
            candidate=candidate,
            instrument=instrument,
            book=book,
            index_price=index_price_usdc_per_eth,
            index_timestamp=index_timestamp_utc,
            server_time_ms=server_time_ms,
            source_identity=source_identity,
            quote_id=f"open-{event_id[:32]}",
        )
        if (
            not instrument.price_is_on_tick(limit_price_usdc_per_eth)
            or limit_price_usdc_per_eth >= book.asks[0].price_usdc_per_eth
        ):
            raise EthUsdcPaperError("pending BUY limit must be on tick and below current best ask")
        if (
            requested_quantity_eth < instrument.minimum_quantity_eth
            or requested_quantity_eth % instrument.quantity_increment_eth != ZERO
        ):
            raise EthUsdcPaperError("pending BUY quantity violates minimum or increment")
        state = self.journal.state()
        if state.initial_cash != NAV_USDC:
            raise EthUsdcPaperError(
                "paper journal NAV differs from the frozen 100 USDC mission NAV"
            )
        if state.open_paper_orders or state.position_quantity > ZERO or state.opened_once:
            raise EthUsdcPaperError(
                "paper journal already contains unresolved or completed exposure"
            )
        tick = instrument.effective_tick(limit_price_usdc_per_eth)
        cash_reserve = requested_quantity_eth * limit_price_usdc_per_eth
        fee_reserve = self.fee_policy.fee(
            index_price=index_price_usdc_per_eth,
            quantity_contracts=requested_quantity_eth / instrument.contract_size_eth_per_contract,
            contract_size_eth_per_contract=instrument.contract_size_eth_per_contract,
            option_premium_usdc_per_eth=limit_price_usdc_per_eth,
        )
        cash_reserve += fee_reserve
        risk_reserve = cash_reserve + requested_quantity_eth * tick
        assessment = RiskAssessment(
            candidate_id=f"eth-usdc-pending-{instrument.instrument_id}",
            risk_capital=NAV_USDC,
            final_fraction=self.settings.max_risk_usdc / NAV_USDC,
            quantity=requested_quantity_eth,
            runtime_state=RuntimeState.NORMAL,
            data_validity=DataValidity.VALID,
            model_validity=ModelValidity.VALID,
            capital_tier="UNKNOWN",
            capability_state=CapabilityState.CAPABLE,
            evidence_tier=EvidenceTier.E0,
            live_promotion_state=LivePromotionState.BLOCKED,
            mode=OrderMode.PAPER,
            realistic_loss_per_unit=risk_reserve / requested_quantity_eth,
            position_structure=PositionStructure.LONG_PREMIUM,
            behavior=RiskBehavior.STANDARD,
            decision_authority=DecisionAuthority.DETERMINISTIC,
            live_trading_enabled=False,
            owner_live_authorized=False,
        )
        risk_decision = evaluate_new_risk(assessment)
        if (
            not risk_decision.permitted
            or risk_reserve > self.settings.max_risk_usdc
            or cash_reserve > state.available_cash_usdc
        ):
            raise EthUsdcPaperError("pending paper order exceeds cash or shared risk authority")
        timestamp = book.local_received_at_utc
        evidence = {
            "classification": "SYNTHETIC_FIXTURE_PAPER_ORDER_MECHANICS",
            "mission_id": self.mission_id,
            "order_id": order_id,
            "event_type": "PAPER_ORDER_OPENED",
            "market_event_id": event_id,
            "market_source_identity": market_source_identity,
            "frozen_candidate_source_identity": source_identity,
            "instrument_id": instrument.instrument_name,
            "change_id": book.change_id,
            "market_timestamp_utc": _utc_text(book.venue_timestamp_utc),
            "local_requested_at_utc": _utc_text(book.local_requested_at_utc),
            "local_received_at_utc": _utc_text(book.local_received_at_utc),
            "best_bid_usdc_per_eth": str(book.bids[0].price_usdc_per_eth),
            "best_bid_depth_eth": str(book.bids[0].amount_eth),
            "best_ask_usdc_per_eth": str(book.asks[0].price_usdc_per_eth),
            "best_ask_depth_eth": str(book.asks[0].amount_eth),
            "index_timestamp_utc": _utc_text(index_timestamp_utc),
            "index_price_usdc_per_eth": str(index_price_usdc_per_eth),
            "index_source_identity": index_source_identity,
            "book_source_sha256": book.source_response_sha256,
            "continuity_state": book.continuity_state,
            "limit_price_usdc_per_eth": str(limit_price_usdc_per_eth),
            "requested_quantity_eth": str(requested_quantity_eth),
            "reserved_cash_usdc": str(cash_reserve),
            "reserved_risk_usdc": str(risk_reserve),
            "fee_policy_id": self.fee_policy.schedule_id,
            "fee_policy_version": self.fee_policy.schedule_version,
            "effective_fee_status": self.fee_policy.effective_fee_status,
            "paper_accounting_before": self._accounting_payload(state),
            "decision": "PENDING_NO_FILL_ON_OPEN_EVENT",
            "actual_exchange_order": False,
        }
        encoded = (json.dumps(evidence, sort_keys=True, indent=2) + "\n").encode("utf-8")
        order_key = hashlib.sha256(order_id.encode()).hexdigest()[:16]
        evidence_path = self.evidence_directory / f"pending-open-{order_key}.json"
        _write_evidence_idempotently(evidence_path, encoded)
        evidence_sha = hashlib.sha256(encoded).hexdigest()
        opened = self.journal.open_paper_order(
            order_id=order_id,
            instrument_id=instrument.instrument_name,
            requested_quantity=requested_quantity_eth,
            limit_price_usdc_per_eth=limit_price_usdc_per_eth,
            reserved_cash_usdc=cash_reserve,
            reserved_risk_usdc=risk_reserve,
            source_identity=source_identity,
            reason_code="PERSISTENT_EVENT_EVALUATION",
            fee_policy_id=self.fee_policy.schedule_id,
            fee_policy_version=self.fee_policy.schedule_version,
            created_market_event_id=event_id,
            created_market_change_id=book.change_id,
            created_market_timestamp_utc=_utc_text(book.venue_timestamp_utc),
            occurred_at_utc=timestamp,
        )
        journal_receipt = {
            "classification": "SYNTHETIC_FIXTURE_PAPER_ORDER_MECHANICS",
            "open_event_hash": opened.event.event_hash,
            "open_receipt_path": str(evidence_path),
            "open_receipt_sha256": evidence_sha,
            "already_applied": opened.already_applied,
            "paper_accounting_after": self._accounting_payload(opened.state),
            "reserved_cash_usdc": str(opened.state.reserved_cash_usdc),
            "available_cash_usdc": str(opened.state.available_cash_usdc),
            "aggregate_risk_exposure_usdc": str(opened.state.aggregate_risk_exposure_usdc),
            "journal_last_sequence": opened.state.last_sequence,
            "journal_last_hash": opened.state.last_hash,
        }
        _write_evidence_idempotently(
            self.evidence_directory
            / f"pending-open-{hashlib.sha256(order_id.encode()).hexdigest()[:16]}-journal.json",
            (json.dumps(journal_receipt, sort_keys=True, indent=2) + "\n").encode("utf-8"),
        )
        return PendingPaperOrderOpenResult(
            order_id=order_id,
            order=opened,
            risk=EthUsdcRiskReceipt(
                quantity_eth=requested_quantity_eth,
                ask_notional_usdc=ZERO,
                underlying_notional_usdc=index_price_usdc_per_eth * requested_quantity_eth,
                adverse_tick_allowance_usdc=ZERO,
                entry_fee_usdc=fee_reserve,
                one_tick_risk_reserve_usdc=requested_quantity_eth * tick,
                maximum_possible_loss_usdc=cash_reserve,
                stressed_risk_load_usdc=risk_reserve,
                risk_budget_usdc=self.settings.max_risk_usdc,
                risk_headroom_usdc=self.settings.max_risk_usdc - risk_reserve,
                permitted=True,
                reason=None,
                risk_authority_decision="APPROVED",
                fee_policy_id=self.fee_policy.schedule_id,
                fee_policy_version=self.fee_policy.schedule_version,
                fee_effectivity=self.fee_policy.schedule_effectivity,
                effective_fee_status=self.fee_policy.effective_fee_status,
            ),
            evidence_path=evidence_path,
            evidence_sha256=evidence_sha,
        )

    def open_pending_full_position_exit(
        self,
        *,
        order_id: str,
        candidate: FrozenEthUsdcCandidate,
        instrument: EthUsdcInstrument,
        book: EthUsdcOrderBook,
        index_price_usdc_per_eth: Decimal,
        index_timestamp_utc: datetime,
        index_source_identity: str,
        server_time_ms: int,
        source_identity: str,
        requested_quantity_eth: Decimal,
        explicit_probe_invocation: bool,
    ) -> PendingPaperExitOpenResult:
        """Persist a full-position SELL intent; the opening event cannot fill it."""
        if not self.settings.probe_enabled or explicit_probe_invocation is not True:
            raise EthUsdcPaperError("persistent exit requires both engineering-probe gates")
        if (
            type(order_id) is not str
            or re.fullmatch(r"[A-Za-z0-9_.:-]{1,160}", order_id) is None
            or type(requested_quantity_eth) is not Decimal
            or not requested_quantity_eth.is_finite()
            or requested_quantity_eth <= ZERO
        ):
            raise EthUsdcPaperError("full-position exit identity and quantity are invalid")
        event_id, _market_source_identity = self._pending_market_identity(
            instrument=instrument,
            book=book,
            index_price=index_price_usdc_per_eth,
            index_timestamp=index_timestamp_utc,
            index_source_identity=index_source_identity,
        )
        self._validate_pending_market_event(
            candidate=candidate,
            instrument=instrument,
            book=book,
            index_price=index_price_usdc_per_eth,
            index_timestamp=index_timestamp_utc,
            server_time_ms=server_time_ms,
            source_identity=source_identity,
            quote_id=f"exit-open-{event_id[:32]}",
        )
        if requested_quantity_eth % instrument.quantity_increment_eth != ZERO:
            raise EthUsdcPaperError("full-position exit quantity violates the ETH increment")
        state = self.journal.state()
        filled_entries = tuple(
            item
            for item in state.paper_orders
            if item.side is OrderSide.BUY and item.status is PaperOrderStatus.FILLED
        )
        if (
            state.initial_cash != NAV_USDC
            or not state.opened_once
            or state.position_quantity <= ZERO
            or requested_quantity_eth != state.position_quantity
            or state.open_paper_orders
            or len(filled_entries) != 1
            or filled_entries[0].instrument_id != instrument.instrument_name
            or filled_entries[0].filled_quantity != state.position_quantity
            or state.position_risk_reservation_usdc <= ZERO
            or state.aggregate_risk_exposure_usdc > self.settings.max_risk_usdc
        ):
            raise EthUsdcPaperError(
                "full-position exit requires one matching, fully filled open option position"
            )
        timestamp = book.local_received_at_utc
        evidence = {
            "classification": "SYNTHETIC_FIXTURE_ONLY_NON_ALPHA_ENGINEERING_PROBE",
            "mission_id": self.mission_id,
            "event_type": "PAPER_FULL_POSITION_EXIT_OPENED",
            "order_id": order_id,
            "market_event_id": event_id,
            "instrument_id": instrument.instrument_name,
            "side": OrderSide.SELL.value,
            "requested_quantity_eth": str(requested_quantity_eth),
            "contract_size_eth_per_contract": str(
                instrument.contract_size_eth_per_contract
            ),
            "requested_contract_quantity": str(
                requested_quantity_eth / instrument.contract_size_eth_per_contract
            ),
            "market_change_id": book.change_id,
            "market_timestamp_utc": _utc_text(book.venue_timestamp_utc),
            "local_received_at_utc": _utc_text(book.local_received_at_utc),
            "market_source_sha256": book.source_response_sha256,
            "bid_levels": [
                {
                    "price_usdc_per_eth": str(level.price_usdc_per_eth),
                    "amount_eth": str(level.amount_eth),
                }
                for level in book.bids
            ],
            "position_accounting_before": self._pending_exit_accounting(
                state, open_order=None
            ),
            "fee_policy": {
                "schedule_id": self.fee_policy.schedule_id,
                "schedule_version": self.fee_policy.schedule_version,
                "effective_fee_status": self.fee_policy.effective_fee_status,
                "modeled_taker_rate": str(self.fee_policy.taker_rate),
                "option_premium_cap_fraction": str(
                    self.fee_policy.option_premium_cap_fraction
                ),
            },
            "actual_exchange_order": False,
            "fill_on_exit_intent_event": False,
        }
        encoded = (json.dumps(evidence, sort_keys=True, indent=2) + "\n").encode("utf-8")
        order_key = hashlib.sha256(order_id.encode("utf-8")).hexdigest()[:16]
        evidence_path = self.evidence_directory / f"pending-exit-open-{order_key}.json"
        _write_evidence_idempotently(evidence_path, encoded)
        opened = self.journal.open_paper_order(
            order_id=order_id,
            instrument_id=instrument.instrument_name,
            requested_quantity=requested_quantity_eth,
            limit_price_usdc_per_eth=None,
            reserved_cash_usdc=ZERO,
            reserved_risk_usdc=ZERO,
            source_identity=source_identity,
            reason_code="PAPER_FULL_POSITION_EXIT",
            fee_policy_id=self.fee_policy.schedule_id,
            fee_policy_version=self.fee_policy.schedule_version,
            created_market_event_id=event_id,
            created_market_change_id=book.change_id,
            created_market_timestamp_utc=_utc_text(book.venue_timestamp_utc),
            occurred_at_utc=timestamp,
            side=OrderSide.SELL,
        )
        reference = {
            "classification": "SYNTHETIC_FIXTURE_ONLY_NON_ALPHA_ENGINEERING_PROBE",
            "exit_open_receipt_path": str(evidence_path),
            "exit_open_receipt_sha256": hashlib.sha256(encoded).hexdigest(),
            "order_open_event_hash": opened.event.event_hash,
            "already_applied": opened.already_applied,
            "order_status": opened.state.paper_orders[-1].status.value,
            "paper_accounting_after": self._pending_exit_accounting(
                opened.state, open_order=opened.state.paper_orders[-1]
            ),
            "journal_last_sequence": opened.state.last_sequence,
            "journal_last_hash": opened.state.last_hash,
        }
        reference_path = evidence_path.with_name(f"{evidence_path.stem}-journal.json")
        _write_evidence_idempotently(
            reference_path,
            (json.dumps(reference, sort_keys=True, indent=2) + "\n").encode("utf-8"),
        )
        return PendingPaperExitOpenResult(
            order_id=order_id,
            order=opened,
            evidence_path=evidence_path,
            evidence_sha256=hashlib.sha256(encoded).hexdigest(),
        )

    def evaluate_pending_order_event(
        self,
        *,
        order_id: str,
        candidate: FrozenEthUsdcCandidate,
        instrument: EthUsdcInstrument,
        book: EthUsdcOrderBook,
        index_price_usdc_per_eth: Decimal,
        index_timestamp_utc: datetime,
        index_source_identity: str,
        server_time_ms: int,
        source_identity: str,
        evaluated_at_utc: datetime,
        explicit_probe_invocation: bool,
        emergency_stop: bool = False,
    ) -> PendingPaperOrderEvaluationResult:
        """Evaluate one later linked book event; estimates fills only from displayed asks."""
        if not self.settings.probe_enabled or explicit_probe_invocation is not True:
            raise EthUsdcPaperError("persistent engineering evaluation requires both probe gates")
        if emergency_stop or self.settings.entry_emergency_stop:
            raise EthUsdcPaperError("entry emergency stop blocks pending-order evaluation")
        evaluated_text = _utc_text(evaluated_at_utc)
        event_id, market_source_identity = self._pending_market_identity(
            instrument=instrument,
            book=book,
            index_price=index_price_usdc_per_eth,
            index_timestamp=index_timestamp_utc,
            index_source_identity=index_source_identity,
        )
        quote_id = f"event-{event_id[:48]}"
        self._validate_pending_market_event(
            candidate=candidate,
            instrument=instrument,
            book=book,
            index_price=index_price_usdc_per_eth,
            index_timestamp=index_timestamp_utc,
            server_time_ms=server_time_ms,
            source_identity=source_identity,
            quote_id=quote_id,
        )
        if (
            evaluated_at_utc < book.local_received_at_utc
            or evaluated_at_utc < book.venue_timestamp_utc
            or evaluated_at_utc - book.venue_timestamp_utc > timedelta(milliseconds=2000)
        ):
            raise EthUsdcPaperError("market event exceeded the 2000 ms evaluation-age guard")
        state_before = self.journal.state()
        order = next(
            (item for item in state_before.paper_orders if item.order_id == order_id),
            None,
        )
        if order is None or order.source_identity != source_identity:
            raise EthUsdcPaperError("pending order is absent or its frozen source identity changed")
        if order.instrument_id != instrument.instrument_name:
            raise EthUsdcPaperError("pending order instrument differs from the frozen candidate")
        if (
            order.fee_policy_id != self.fee_policy.schedule_id
            or order.fee_policy_version != self.fee_policy.schedule_version
        ):
            raise EthUsdcPaperError("pending order fee policy changed after reservation")
        existing = self._existing_pending_market_result(order_id, event_id)
        if existing is not None:
            evidence_path = self._pending_event_evidence_path(order_id, event_id)
            if not evidence_path.is_file():
                raise EthUsdcPaperError("durable market event is missing its evidence receipt")
            raw = evidence_path.read_bytes()
            return PendingPaperOrderEvaluationResult(
                order_id=order_id,
                market_event_id=event_id,
                outcome=json.loads(existing.evaluation_event.payload_json)["outcome"],
                journal_result=existing,
                evidence_path=evidence_path,
                evidence_sha256=hashlib.sha256(raw).hexdigest(),
            )
        if not order.is_open:
            raise EthUsdcPaperError("pending order is terminal and cannot process a new event")
        if (
            book.continuity_state != "WS_CONTIGUOUS_CHANGE_ID"
            or book.change_id <= (order.last_market_change_id or 0)
            or book.venue_timestamp_utc <= datetime.fromisoformat(
                (order.last_market_timestamp_utc or "").replace("Z", "+00:00")
            )
            or book.local_received_at_utc < datetime.fromisoformat(
                (order.last_local_received_at_utc or "").replace("Z", "+00:00")
            )
            or evaluated_at_utc < book.local_received_at_utc
        ):
            raise EthUsdcPaperError(
                "pending-order market event is discontinuous or chronologically invalid"
            )

        remaining = order.remaining_quantity
        eligible_levels: list[EthUsdcPriceLevel] = []
        eligible_depth = ZERO
        for level in book.asks:
            adverse_tick = instrument.effective_tick(level.price_usdc_per_eth)
            if level.price_usdc_per_eth + adverse_tick > (order.limit_price_usdc_per_eth or ZERO):
                continue
            eligible_levels.append(level)
            eligible_depth += level.amount_eth
        raw_fill_qty = min(remaining, eligible_depth)
        stepped_qty = (
            raw_fill_qty / instrument.quantity_increment_eth
        ).to_integral_value(rounding=ROUND_DOWN) * instrument.quantity_increment_eth
        if stepped_qty < instrument.minimum_quantity_eth:
            fill_qty = ZERO
            outcome = "NO_MARKETABLE_DEPTH"
            fill_price = None
            fee = ZERO
            cash_after = order.reserved_cash_usdc
            risk_after = order.reserved_risk_usdc
            cash_allocation = ZERO
            risk_allocation = ZERO
            eligible_depth_for_event = eligible_depth
        else:
            fill_qty = stepped_qty
            walked = walk_marketable_depth(
                tuple(eligible_levels), fill_qty, side="BUY", allow_partial=False
            )
            adverse_tick = instrument.effective_tick(walked.worst_price_usdc_per_eth)
            fill_price = walked.worst_price_usdc_per_eth + adverse_tick
            if fill_price > (order.limit_price_usdc_per_eth or ZERO):
                raise EthUsdcPaperError("conservative displayed-depth fill exceeds frozen limit")
            fee = self.fee_policy.fee(
                index_price=index_price_usdc_per_eth,
                quantity_contracts=fill_qty / instrument.contract_size_eth_per_contract,
                contract_size_eth_per_contract=instrument.contract_size_eth_per_contract,
                option_premium_usdc_per_eth=fill_price,
            )
            cash_before = order.reserved_cash_usdc
            risk_before = order.reserved_risk_usdc
            with localcontext() as context:
                context.prec = 80
                fraction_after = (remaining - fill_qty) / remaining
                cash_after = (cash_before * fraction_after).normalize()
                risk_after = (risk_before * fraction_after).normalize()
            cash_allocation = (cash_before - cash_after).normalize()
            risk_allocation = (risk_before - risk_after).normalize()
            outcome = (
                "ESTIMATED_FULL_FILL"
                if fill_qty == remaining
                else "ESTIMATED_PARTIAL_FILL"
            )
            eligible_depth_for_event = eligible_depth

        evaluation_payload: dict[str, object] = {
            "best_ask_amount_eth": str(book.asks[0].amount_eth),
            "best_ask_usdc_per_eth": str(book.asks[0].price_usdc_per_eth),
            "continuity_state": book.continuity_state,
            "eligible_displayed_depth_eth": str(eligible_depth_for_event),
            "estimated_fee_usdc": str(fee),
            "estimated_fill_price_usdc_per_eth": None if fill_price is None else str(fill_price),
            "estimated_fill_quantity_eth": str(fill_qty),
            "evaluated_at_utc": evaluated_text,
            "evaluation_id": event_id,
            "index_price_usdc_per_eth": str(index_price_usdc_per_eth),
            "index_timestamp_utc": _utc_text(index_timestamp_utc),
            "instrument_id": instrument.instrument_name,
            "limit_price_usdc_per_eth": str(order.limit_price_usdc_per_eth),
            "local_received_at_utc": _utc_text(book.local_received_at_utc),
            "market_change_id": book.change_id,
            "market_event_id": event_id,
            "market_source_identity": market_source_identity,
            "market_timestamp_utc": _utc_text(book.venue_timestamp_utc),
            "order_id": order_id,
            "outcome": outcome,
            "reason_code": (
                "NO_EXECUTABLE_DEPTH"
                if fill_qty == ZERO
                else "DISPLAYED_DEPTH_WITH_ADVERSE_TICK"
            ),
            "remaining_quantity_before_eth": str(remaining),
            "requested_quantity_eth": str(order.requested_quantity),
            "reserved_cash_after_usdc": str(cash_after),
            "reserved_cash_allocation_usdc": str(cash_allocation),
            "reserved_cash_before_usdc": str(order.reserved_cash_usdc),
            "reserved_risk_after_usdc": str(risk_after),
            "reserved_risk_allocation_usdc": str(risk_allocation),
            "reserved_risk_before_usdc": str(order.reserved_risk_usdc),
        }
        command = None
        if fill_qty > ZERO:
            intent_id = f"pending-fill-{event_id[:48]}"
            intent = OrderIntent(
                intent_id=intent_id,
                strategy_id=ETH_USDC_OPTIONS_PROBE_STRATEGY_ID,
                instrument=SYNTHETIC_ETH_USDC_LONG_CALL_INSTRUMENT,
                side=OrderSide.BUY,
                quantity=float(fill_qty),
                mode=OrderMode.PAPER,
                created_at=evaluated_at_utc,
            )
            command = PaperCommand(
                intent=PaperIntent(
                    command_id=f"pending-fill:{event_id}",
                    fixture_id=state_before.fixture_id,
                    order=intent,
                    quantity=fill_qty,
                ),
                fill=PaperFill(
                    fill_id=f"fill-{event_id[:48]}",
                    intent_id=intent_id,
                    fixture_id=state_before.fixture_id,
                    instrument=SYNTHETIC_ETH_USDC_LONG_CALL_INSTRUMENT,
                    side=OrderSide.BUY,
                    quantity=fill_qty,
                    price=fill_price or ZERO,
                    fee=fee,
                    timestamp=evaluated_at_utc,
                    provenance_label=PAPER_PUBLIC_MARKET_LABEL,
                    evidence_sha256=market_source_identity,
                    risk_reservation_usdc=risk_allocation,
                    paper_order_id=order_id,
                ),
            )
        anticipated = self._pending_accounting_after_event(
            state_before=state_before,
            order=order,
            fill_quantity=fill_qty,
            fill_price=fill_price,
            fee=fee,
            risk_allocation=risk_allocation,
            cash_after=cash_after,
            risk_after=risk_after,
            mark_price=book.bids[0].price_usdc_per_eth,
        )
        evidence = {
            "classification": "SYNTHETIC_FIXTURE_PAPER_ORDER_MECHANICS",
            "mission_id": self.mission_id,
            "event_type": "PAPER_ORDER_EVALUATION",
            "order_id": order_id,
            "market_event_id": event_id,
            "evaluation": evaluation_payload,
            "market": self._market_evidence(candidate, instrument, book, index_price_usdc_per_eth),
            "index_timestamp_utc": _utc_text(index_timestamp_utc),
            "index_source_identity": index_source_identity,
            "paper_accounting_before": self._accounting_payload(
                state_before, mark_price=book.bids[0].price_usdc_per_eth
            ),
            "paper_accounting_after_estimate": anticipated,
            "decision": outcome,
            "actual_exchange_order": False,
            "fills_are_estimates_from_current_displayed_depth": True,
            "passive_price_touch_is_not_fill_evidence": True,
        }
        encoded = (json.dumps(evidence, sort_keys=True, indent=2) + "\n").encode("utf-8")
        evidence_path = self._pending_event_evidence_path(order_id, event_id)
        _write_evidence_idempotently(evidence_path, encoded)
        evidence_sha = hashlib.sha256(encoded).hexdigest()
        result = self.journal.apply_paper_order_market_event(
            order_id=order_id,
            evaluation_payload=evaluation_payload,
            quote_id=quote_id,
            reason_code=(
                "PERSISTENT_ORDER_ESTIMATED_FILL"
                if command is not None
                else "PERSISTENT_ORDER_REMAINS_PENDING"
            ),
            source_identity=source_identity,
            occurred_at_utc=evaluated_at_utc,
            command=command,
            decision_evidence_sha256=evidence_sha if command is not None else None,
        )
        reference = {
            "classification": "SYNTHETIC_FIXTURE_PAPER_ORDER_MECHANICS",
            "market_event_receipt_path": str(evidence_path),
            "market_event_receipt_sha256": evidence_sha,
            "evaluation_event_hash": result.evaluation_event.event_hash,
            "decision_event_hash": (
                None if result.decision_event is None else result.decision_event.event_hash
            ),
            "fill_event_hash": None if result.fill_event is None else result.fill_event.event_hash,
            "status_event_hash": (
                None if result.status_event is None else result.status_event.event_hash
            ),
            "already_applied": result.already_applied,
            "paper_accounting_after": self._accounting_payload(
                result.state, mark_price=book.bids[0].price_usdc_per_eth
            ),
            "reserved_cash_usdc": str(result.state.reserved_cash_usdc),
            "available_cash_usdc": str(result.state.available_cash_usdc),
            "position_risk_reservation_usdc": str(result.state.position_risk_reservation_usdc),
            "outstanding_order_risk_usdc": str(
                sum((item.reserved_risk_usdc for item in result.state.open_paper_orders), ZERO)
            ),
            "aggregate_risk_exposure_usdc": str(result.state.aggregate_risk_exposure_usdc),
            "journal_last_sequence": result.state.last_sequence,
            "journal_last_hash": result.state.last_hash,
        }
        reference_bytes = (json.dumps(reference, sort_keys=True, indent=2) + "\n").encode("utf-8")
        _write_evidence_idempotently(
            self.evidence_directory
            / f"pending-event-{hashlib.sha256(order_id.encode()).hexdigest()[:16]}-"
            f"{event_id[:16]}-journal.json",
            reference_bytes,
        )
        return PendingPaperOrderEvaluationResult(
            order_id=order_id,
            market_event_id=event_id,
            outcome=outcome,
            journal_result=result,
            evidence_path=evidence_path,
            evidence_sha256=evidence_sha,
        )

    def evaluate_pending_full_position_exit_event(
        self,
        *,
        order_id: str,
        candidate: FrozenEthUsdcCandidate,
        instrument: EthUsdcInstrument,
        book: EthUsdcOrderBook,
        index_price_usdc_per_eth: Decimal,
        index_timestamp_utc: datetime,
        index_source_identity: str,
        server_time_ms: int,
        source_identity: str,
        evaluated_at_utc: datetime,
        explicit_probe_invocation: bool,
    ) -> PendingPaperOrderEvaluationResult:
        """Estimate only a full close from later linked bid depth; partial exits stay open."""
        if not self.settings.probe_enabled or explicit_probe_invocation is not True:
            raise EthUsdcPaperError("persistent exit evaluation requires both probe gates")
        evaluated_text = _utc_text(evaluated_at_utc)
        event_id, market_source_identity = self._pending_market_identity(
            instrument=instrument,
            book=book,
            index_price=index_price_usdc_per_eth,
            index_timestamp=index_timestamp_utc,
            index_source_identity=index_source_identity,
        )
        quote_id = f"event-{event_id[:48]}"
        self._validate_pending_market_event(
            candidate=candidate,
            instrument=instrument,
            book=book,
            index_price=index_price_usdc_per_eth,
            index_timestamp=index_timestamp_utc,
            server_time_ms=server_time_ms,
            source_identity=source_identity,
            quote_id=quote_id,
        )
        if (
            evaluated_at_utc < book.local_received_at_utc
            or evaluated_at_utc < book.venue_timestamp_utc
            or evaluated_at_utc - book.venue_timestamp_utc > timedelta(milliseconds=2_000)
        ):
            raise EthUsdcPaperError("exit market event exceeded the 2000 ms evaluation-age guard")
        state_before = self.journal.state()
        order = next(
            (item for item in state_before.paper_orders if item.order_id == order_id),
            None,
        )
        if order is None or order.side is not OrderSide.SELL:
            raise EthUsdcPaperError("full-position exit order is absent or has the wrong side")
        if order.source_identity != source_identity or order.instrument_id != instrument.instrument_name:
            raise EthUsdcPaperError("exit order source identity or instrument changed")
        if (
            order.fee_policy_id != self.fee_policy.schedule_id
            or order.fee_policy_version != self.fee_policy.schedule_version
        ):
            raise EthUsdcPaperError("exit fee policy changed after the intent was recorded")
        existing = self._existing_pending_market_result(order_id, event_id)
        if existing is not None:
            evidence_path = self._pending_event_evidence_path(order_id, event_id)
            if not evidence_path.is_file():
                raise EthUsdcPaperError("durable exit event is missing its evidence receipt")
            raw = evidence_path.read_bytes()
            return PendingPaperOrderEvaluationResult(
                order_id=order_id,
                market_event_id=event_id,
                outcome=json.loads(existing.evaluation_event.payload_json)["outcome"],
                journal_result=existing,
                evidence_path=evidence_path,
                evidence_sha256=hashlib.sha256(raw).hexdigest(),
            )
        if not order.is_open:
            raise EthUsdcPaperError("full-position exit order is terminal")
        previous_market_time = datetime.fromisoformat(
            (order.last_market_timestamp_utc or "").replace("Z", "+00:00")
        )
        previous_received_time = datetime.fromisoformat(
            (order.last_local_received_at_utc or "").replace("Z", "+00:00")
        )
        if (
            book.continuity_state != "WS_CONTIGUOUS_CHANGE_ID"
            or book.change_id <= (order.last_market_change_id or 0)
            or book.venue_timestamp_utc <= previous_market_time
            or book.local_received_at_utc < previous_received_time
            or evaluated_at_utc < book.local_received_at_utc
            or state_before.position_quantity != order.requested_quantity
            or order.filled_quantity != ZERO
            or order.remaining_quantity != order.requested_quantity
        ):
            raise EthUsdcPaperError(
                "exit event regressed or no longer matches the full open position"
            )
        quantity = state_before.position_quantity
        if (
            quantity % instrument.quantity_increment_eth != ZERO
            or quantity < instrument.minimum_quantity_eth
            or instrument.contract_size_eth_per_contract <= ZERO
        ):
            raise EthUsdcPaperError("open position quantity is not executable for this instrument")
        eligible_bid_depth = sum((level.amount_eth for level in book.bids), ZERO)
        fill_quantity = ZERO
        fill_price: Decimal | None = None
        depth_average_bid: Decimal | None = None
        adverse_tick: Decimal | None = None
        fee = ZERO
        outcome = "NO_MARKETABLE_DEPTH"
        reason_code = "INSUFFICIENT_BID_DEPTH_FOR_FULL_POSITION"
        if eligible_bid_depth >= quantity:
            walked = walk_marketable_depth(book.bids, quantity, side="SELL")
            depth_average_bid = walked.average_price_usdc_per_eth
            adverse_tick = instrument.effective_tick(walked.worst_price_usdc_per_eth)
            conservative_price = depth_average_bid - adverse_tick
            if conservative_price > ZERO:
                fill_quantity = quantity
                fill_price = conservative_price
                fee = self.fee_policy.fee(
                    index_price=index_price_usdc_per_eth,
                    quantity_contracts=quantity / instrument.contract_size_eth_per_contract,
                    contract_size_eth_per_contract=instrument.contract_size_eth_per_contract,
                    option_premium_usdc_per_eth=conservative_price,
                )
                outcome = "ESTIMATED_FULL_FILL"
                reason_code = "FULL_POSITION_BID_DEPTH_AFTER_ADVERSE_TICK"
            else:
                outcome = "NO_FILL_ADVERSE_PRICE"
                reason_code = "ADVERSE_TICK_EXHAUSTS_BID"
        evaluation_payload: dict[str, object] = {
            "adverse_tick_usdc_per_eth": (
                None if adverse_tick is None else str(adverse_tick)
            ),
            "best_ask_amount_eth": str(book.asks[0].amount_eth),
            "best_ask_usdc_per_eth": str(book.asks[0].price_usdc_per_eth),
            "best_bid_amount_eth": str(book.bids[0].amount_eth),
            "best_bid_usdc_per_eth": str(book.bids[0].price_usdc_per_eth),
            "continuity_state": book.continuity_state,
            "contract_quantity": str(
                quantity / instrument.contract_size_eth_per_contract
            ),
            "contract_size_eth_per_contract": str(
                instrument.contract_size_eth_per_contract
            ),
            "depth_average_bid_usdc_per_eth": (
                None if depth_average_bid is None else str(depth_average_bid)
            ),
            "eligible_displayed_depth_eth": str(eligible_bid_depth),
            "estimated_fee_usdc": str(fee),
            "estimated_fill_price_usdc_per_eth": (
                None if fill_price is None else str(fill_price)
            ),
            "estimated_fill_quantity_eth": str(fill_quantity),
            "evaluated_at_utc": evaluated_text,
            "evaluation_id": event_id,
            "index_price_usdc_per_eth": str(index_price_usdc_per_eth),
            "index_timestamp_utc": _utc_text(index_timestamp_utc),
            "instrument_id": instrument.instrument_name,
            "limit_price_usdc_per_eth": None,
            "local_received_at_utc": _utc_text(book.local_received_at_utc),
            "market_change_id": book.change_id,
            "market_event_id": event_id,
            "market_source_identity": market_source_identity,
            "market_timestamp_utc": _utc_text(book.venue_timestamp_utc),
            "order_id": order_id,
            "outcome": outcome,
            "reason_code": reason_code,
            "remaining_quantity_before_eth": str(order.remaining_quantity),
            "requested_quantity_eth": str(order.requested_quantity),
            "reserved_cash_after_usdc": "0",
            "reserved_cash_allocation_usdc": "0",
            "reserved_cash_before_usdc": "0",
            "reserved_risk_after_usdc": "0",
            "reserved_risk_allocation_usdc": "0",
            "reserved_risk_before_usdc": "0",
            "side": OrderSide.SELL.value,
        }
        command: PaperCommand | None = None
        if fill_quantity > ZERO:
            intent = OrderIntent(
                intent_id=order_id,
                strategy_id=ETH_USDC_OPTIONS_PROBE_STRATEGY_ID,
                instrument=SYNTHETIC_ETH_USDC_LONG_CALL_INSTRUMENT,
                side=OrderSide.SELL,
                quantity=float(fill_quantity),
                mode=OrderMode.PAPER,
                created_at=evaluated_at_utc,
            )
            command = PaperCommand(
                intent=PaperIntent(
                    command_id=f"pending-exit:{event_id}",
                    fixture_id=state_before.fixture_id,
                    order=intent,
                    quantity=fill_quantity,
                ),
                fill=PaperFill(
                    fill_id=f"pending-exit-fill-{event_id[:48]}",
                    intent_id=order_id,
                    fixture_id=state_before.fixture_id,
                    instrument=SYNTHETIC_ETH_USDC_LONG_CALL_INSTRUMENT,
                    side=OrderSide.SELL,
                    quantity=fill_quantity,
                    price=fill_price or ZERO,
                    fee=fee,
                    timestamp=evaluated_at_utc,
                    provenance_label=PAPER_PUBLIC_MARKET_LABEL,
                    evidence_sha256=market_source_identity,
                    risk_reservation_usdc=ZERO,
                    paper_order_id=order_id,
                ),
            )
        anticipated = self._pending_exit_accounting(
            state_before,
            open_order=order,
            fill_quantity=fill_quantity,
            fill_price=fill_price,
            exit_fee=fee,
        )
        evidence = {
            "classification": "SYNTHETIC_FIXTURE_ONLY_NON_ALPHA_ENGINEERING_PROBE",
            "mission_id": self.mission_id,
            "event_type": "PAPER_FULL_POSITION_EXIT_EVALUATION",
            "order_id": order_id,
            "market_event_id": event_id,
            "market": self._market_evidence(
                candidate, instrument, book, index_price_usdc_per_eth
            ),
            "evaluation": evaluation_payload,
            "index_timestamp_utc": _utc_text(index_timestamp_utc),
            "index_source_identity": index_source_identity,
            "paper_accounting_before": self._pending_exit_accounting(
                state_before, open_order=order
            ),
            "paper_accounting_after_estimate": anticipated,
            "fee_policy": {
                "schedule_id": self.fee_policy.schedule_id,
                "schedule_version": self.fee_policy.schedule_version,
                "effective_fee_status": self.fee_policy.effective_fee_status,
                "modeled_taker_rate": str(self.fee_policy.taker_rate),
                "option_premium_cap_fraction": str(
                    self.fee_policy.option_premium_cap_fraction
                ),
                "modeled_exit_fee_usdc": str(fee),
            },
            "execution_model": {
                "fill_is_synthetic_estimate": True,
                "fill_requires_full_displayed_bid_depth": True,
                "partial_exit_supported": False,
                "passive_price_touch_is_fill_evidence": False,
                "adverse_price_movement": (
                    "ONE_EFFECTIVE_TICK_BELOW_WEIGHTED_DISPLAYED_BID"
                ),
                "contract_size_eth_per_contract": str(
                    instrument.contract_size_eth_per_contract
                ),
                "contract_quantity": str(
                    quantity / instrument.contract_size_eth_per_contract
                ),
            },
            "actual_exchange_order": False,
            "alpha_claim": False,
        }
        encoded = (json.dumps(evidence, sort_keys=True, indent=2) + "\n").encode("utf-8")
        evidence_path = self._pending_event_evidence_path(order_id, event_id)
        _write_evidence_idempotently(evidence_path, encoded)
        evidence_sha = hashlib.sha256(encoded).hexdigest()
        result = self.journal.apply_paper_order_market_event(
            order_id=order_id,
            evaluation_payload=evaluation_payload,
            quote_id=quote_id,
            reason_code=(
                "PERSISTENT_FULL_POSITION_EXIT_ESTIMATED"
                if command is not None
                else "PERSISTENT_FULL_POSITION_EXIT_REMAINS_PENDING"
            ),
            source_identity=source_identity,
            occurred_at_utc=evaluated_at_utc,
            command=command,
            decision_evidence_sha256=evidence_sha if command is not None else None,
        )
        reference = {
            "classification": "SYNTHETIC_FIXTURE_ONLY_NON_ALPHA_ENGINEERING_PROBE",
            "market_event_receipt_path": str(evidence_path),
            "market_event_receipt_sha256": evidence_sha,
            "evaluation_event_hash": result.evaluation_event.event_hash,
            "decision_event_hash": (
                None if result.decision_event is None else result.decision_event.event_hash
            ),
            "close_event_hash": None if result.fill_event is None else result.fill_event.event_hash,
            "status_event_hash": (
                None if result.status_event is None else result.status_event.event_hash
            ),
            "already_applied": result.already_applied,
            "paper_accounting_after": self._pending_exit_accounting(
                result.state,
                open_order=next(
                    (item for item in result.state.paper_orders if item.order_id == order_id),
                    None,
                ),
            ),
            "journal_last_sequence": result.state.last_sequence,
            "journal_last_hash": result.state.last_hash,
        }
        reference_path = evidence_path.with_name(f"{evidence_path.stem}-journal.json")
        _write_evidence_idempotently(
            reference_path,
            (json.dumps(reference, sort_keys=True, indent=2) + "\n").encode("utf-8"),
        )
        return PendingPaperOrderEvaluationResult(
            order_id=order_id,
            market_event_id=event_id,
            outcome=outcome,
            journal_result=result,
            evidence_path=evidence_path,
            evidence_sha256=evidence_sha,
        )

    def _pending_exit_accounting(
        self,
        state: PaperJournalState,
        *,
        open_order: object | None,
        fill_quantity: Decimal = ZERO,
        fill_price: Decimal | None = None,
        exit_fee: Decimal = ZERO,
    ) -> dict[str, str | None]:
        if fill_quantity > ZERO:
            if fill_price is None or fill_quantity != state.position_quantity:
                raise EthUsdcPaperError("exit accounting estimate must close the full position")
            proceeds = fill_quantity * fill_price
            cash_delta = proceeds - exit_fee
            realized_delta = cash_delta - state.cost_basis
            cash = state.cash_balance + cash_delta
            position = ZERO
            cost_basis = ZERO
            realized = state.realized_pnl + realized_delta
            fees = state.fees_paid + exit_fee
            position_risk = ZERO
            outstanding_risk = ZERO
            reserved_cash = ZERO
        else:
            cash = state.cash_balance
            position = state.position_quantity
            cost_basis = state.cost_basis
            realized = state.realized_pnl
            fees = state.fees_paid
            position_risk = state.position_risk_reservation_usdc
            outstanding_risk = sum(
                (item.reserved_risk_usdc for item in state.open_paper_orders), ZERO
            )
            reserved_cash = state.reserved_cash_usdc
        return {
            "cash_usdc": str(cash),
            "available_cash_usdc": str(cash - reserved_cash),
            "reserved_cash_usdc": str(reserved_cash),
            "position_quantity_eth": str(position),
            "cost_basis_usdc": str(cost_basis),
            "entry_fees_paid_usdc": str(
                sum(
                    (
                        Decimal(json.loads(event.payload_json)["fee"])
                        for event in self.journal.events()
                        if event.event_type == "PAPER_BUY_OPEN"
                    ),
                    ZERO,
                )
            ),
            "exit_fees_paid_usdc": str(
                sum(
                    (
                        Decimal(json.loads(event.payload_json)["fee"])
                        for event in self.journal.events()
                        if event.event_type == "PAPER_SELL_CLOSE"
                    ),
                    ZERO,
                )
                + exit_fee
            ),
            "fees_paid_usdc": str(fees),
            "realized_pnl_usdc": str(realized),
            "unrealized_pnl_usdc": (
                "UNKNOWN_OPEN_OPTION_LIQUIDATION" if position > ZERO else "0"
            ),
            "position_risk_reservation_usdc": str(position_risk),
            "outstanding_order_risk_usdc": str(outstanding_risk),
            "aggregate_risk_exposure_usdc": str(position_risk + outstanding_risk),
            "maximum_aggregate_risk_usdc": str(self.settings.max_risk_usdc),
        }

    def _validate_pending_market_event(
        self,
        *,
        candidate: FrozenEthUsdcCandidate,
        instrument: EthUsdcInstrument,
        book: EthUsdcOrderBook,
        index_price: Decimal,
        index_timestamp: datetime,
        server_time_ms: int,
        source_identity: str,
        quote_id: str,
    ) -> None:
        self._validate_common(
            candidate=candidate,
            instrument=instrument,
            book=book,
            index_price=index_price,
            server_time_ms=server_time_ms,
            source_identity=source_identity,
            quote_id=quote_id,
        )
        if book.continuity_state != "WS_CONTIGUOUS_CHANGE_ID":
            raise EthUsdcPaperError("pending-order evaluation requires verified WS book continuity")
        _utc_text(index_timestamp)
        if (
            instrument.expiry_utc <= book.venue_timestamp_utc
            or index_timestamp > book.venue_timestamp_utc
            or book.venue_timestamp_utc - index_timestamp > timedelta(milliseconds=2000)
        ):
            raise EthUsdcPaperError("instrument expiry or index-to-book skew is invalid")

    def cancel_pending_order(
        self,
        *,
        order_id: str,
        update_id: str,
        source_identity: str,
        occurred_at_utc: datetime,
        reason_code: str,
    ) -> PaperOrderStatusResult:
        """Release an open paper order's remaining cash/risk reserve without changing fills."""
        state_before = self.journal.state()
        order = next(
            (item for item in state_before.open_paper_orders if item.order_id == order_id),
            None,
        )
        if order is None or order.source_identity != source_identity:
            raise EthUsdcPaperError("cancellation does not match an open frozen paper order")
        evidence = {
            "classification": "SYNTHETIC_FIXTURE_PAPER_ORDER_MECHANICS",
            "event_type": "PAPER_ORDER_STATUS",
            "order_id": order_id,
            "update_id": update_id,
            "status": PaperOrderStatus.CANCELLED.value,
            "reason_code": reason_code,
            "occurred_at_utc": _utc_text(occurred_at_utc),
            "filled_quantity_eth": str(order.filled_quantity),
            "released_reserved_cash_usdc": str(order.reserved_cash_usdc),
            "released_reserved_risk_usdc": str(order.reserved_risk_usdc),
            "paper_accounting_before": self._accounting_payload(state_before),
            "actual_exchange_cancel": False,
        }
        encoded = (json.dumps(evidence, sort_keys=True, indent=2) + "\n").encode("utf-8")
        order_key = hashlib.sha256(order_id.encode("utf-8")).hexdigest()[:16]
        update_key = hashlib.sha256(update_id.encode("utf-8")).hexdigest()[:16]
        evidence_path = self.evidence_directory / f"pending-cancel-{order_key}-{update_key}.json"
        _write_evidence_idempotently(evidence_path, encoded)
        result = self.journal.record_paper_order_status(
            order_id=order_id,
            update_id=update_id,
            instrument_id=order.instrument_id,
            side=OrderSide.BUY,
            requested_quantity=order.requested_quantity,
            filled_quantity=order.filled_quantity,
            reserved_risk_usdc=ZERO,
            reserved_cash_usdc=ZERO,
            status=PaperOrderStatus.CANCELLED,
            source_identity=source_identity,
            reason_code=reason_code,
            occurred_at_utc=occurred_at_utc,
            fill_intent_id=order_id if order.filled_quantity > ZERO else None,
        )
        reference = {
            "classification": "SYNTHETIC_FIXTURE_PAPER_ORDER_MECHANICS",
            "cancellation_receipt_path": str(evidence_path),
            "cancellation_receipt_sha256": hashlib.sha256(encoded).hexdigest(),
            "status_event_hash": result.event.event_hash,
            "already_applied": result.already_applied,
            "paper_accounting_after": self._accounting_payload(result.state),
            "reserved_cash_usdc": str(result.state.reserved_cash_usdc),
            "available_cash_usdc": str(result.state.available_cash_usdc),
            "aggregate_risk_exposure_usdc": str(result.state.aggregate_risk_exposure_usdc),
            "journal_last_sequence": result.state.last_sequence,
            "journal_last_hash": result.state.last_hash,
        }
        reference_path = evidence_path.with_name(f"{evidence_path.stem}-journal.json")
        _write_evidence_idempotently(
            reference_path,
            (json.dumps(reference, sort_keys=True, indent=2) + "\n").encode("utf-8"),
        )
        return result

    @staticmethod
    def _pending_market_identity(
        *,
        instrument: EthUsdcInstrument,
        book: EthUsdcOrderBook,
        index_price: Decimal,
        index_timestamp: datetime,
        index_source_identity: str,
    ) -> tuple[str, str]:
        if (
            type(instrument) is not EthUsdcInstrument
            or type(book) is not EthUsdcOrderBook
            or type(index_price) is not Decimal
            or not index_price.is_finite()
            or index_price <= ZERO
            or type(index_source_identity) is not str
            or re.fullmatch(r"[0-9a-f]{64}", index_source_identity) is None
        ):
            raise EthUsdcPaperError("pending market event identity or index is invalid")
        index_time = _utc_text(index_timestamp)
        if (
            type(book.change_id) is not int
            or book.change_id <= 0
            or book.state != "open"
            or type(book.source_response_sha256) is not str
            or re.fullmatch(r"[0-9a-f]{64}", book.source_response_sha256) is None
        ):
            raise EthUsdcPaperError("pending market event lacks source or sequence identity")
        value = {
            "instrument_id": instrument.instrument_name,
            "change_id": book.change_id,
            "book_source_sha256": book.source_response_sha256,
            "book_timestamp_utc": _utc_text(book.venue_timestamp_utc),
            "local_received_at_utc": _utc_text(book.local_received_at_utc),
            "index_price_usdc_per_eth": str(index_price),
            "index_timestamp_utc": index_time,
            "index_source_identity": index_source_identity,
            "bids": [[str(item.price_usdc_per_eth), str(item.amount_eth)] for item in book.bids],
            "asks": [[str(item.price_usdc_per_eth), str(item.amount_eth)] for item in book.asks],
        }
        encoded = json.dumps(value, sort_keys=True, separators=(",", ":")).encode()
        market_source_identity = hashlib.sha256(encoded).hexdigest()
        return market_source_identity, market_source_identity

    def _pending_event_evidence_path(self, order_id: str, event_id: str) -> Path:
        order_key = hashlib.sha256(order_id.encode("utf-8")).hexdigest()[:16]
        return self.evidence_directory / f"pending-event-{order_key}-{event_id[:16]}.json"

    def _existing_pending_market_result(
        self, order_id: str, event_id: str
    ) -> PaperOrderMarketEventResult | None:
        events = self.journal.events()
        evaluation = next(
            (
                event
                for event in events
                if event.event_type == "PAPER_ORDER_EVALUATION"
                and json.loads(event.payload_json).get("order_id") == order_id
                and json.loads(event.payload_json).get("market_event_id") == event_id
            ),
            None,
        )
        if evaluation is None:
            return None
        quote_id = f"event-{event_id[:48]}"
        decision = next(
            (
                event
                for event in events
                if event.event_type == "PAPER_DECISION"
                and json.loads(event.payload_json).get("quote_id") == quote_id
            ),
            None,
        )
        fill = None
        status = None
        if decision is not None:
            decision_payload = json.loads(decision.payload_json)
            fill_command_id = decision_payload.get("fill_command_id")
            fill = next((event for event in events if event.command_id == fill_command_id), None)
            status_id = PaperJournal.paper_order_status_command_id(
                self.journal.state().session_id, order_id, f"evt-{event_id}"
            )
            status = next((event for event in events if event.command_id == status_id), None)
            if fill is None or status is None:
                raise EthUsdcPaperError(
                    "duplicate market event lacks complete durable fill linkage"
                )
        state = self.journal.state()
        return PaperOrderMarketEventResult(
            state=state,
            evaluation_event=evaluation,
            decision_event=decision,
            fill_event=fill,
            status_event=status,
            already_applied=True,
        )

    def _pending_accounting_after_event(
        self,
        *,
        state_before: PaperJournalState,
        order: object,
        fill_quantity: Decimal,
        fill_price: Decimal | None,
        fee: Decimal,
        risk_allocation: Decimal,
        cash_after: Decimal,
        risk_after: Decimal,
        mark_price: Decimal,
    ) -> dict[str, object]:
        fill_cost = ZERO if fill_price is None else fill_quantity * fill_price + fee
        cash = state_before.cash_balance - fill_cost
        position = state_before.position_quantity + fill_quantity
        cost_basis = state_before.cost_basis + fill_cost
        position_risk = state_before.position_risk_reservation_usdc + risk_allocation
        unrealized = position * mark_price - cost_basis if position > ZERO else ZERO
        equity = cash + position * mark_price
        return {
            "cash_usdc": str(cash),
            "reserved_cash_usdc": str(cash_after),
            "available_cash_usdc": str(cash - cash_after),
            "position_quantity_eth": str(position),
            "cost_basis_usdc": str(cost_basis),
            "fees_paid_usdc": str(state_before.fees_paid + fee),
            "realized_pnl_usdc": str(state_before.realized_pnl),
            "unrealized_pnl_usdc_at_best_bid": str(unrealized),
            "equity_usdc_at_best_bid": str(equity),
            "position_risk_reservation_usdc": str(position_risk),
            "outstanding_order_risk_usdc": str(risk_after),
            "aggregate_risk_exposure_usdc": str(position_risk + risk_after),
            "risk_cap_usdc": str(self.settings.max_risk_usdc),
            "actual_exchange_fill": False,
        }

    def evaluate_entry(
        self,
        *,
        candidate: FrozenEthUsdcCandidate,
        instrument: EthUsdcInstrument,
        book: EthUsdcOrderBook,
        index_price_usdc_per_eth: Decimal,
        server_time_ms: int,
        source_identity: str,
        quote_id: str,
        explicit_probe_invocation: bool = False,
        emergency_stop: bool = False,
    ) -> EthUsdcCycleResult:
        if type(explicit_probe_invocation) is not bool:
            raise EthUsdcPaperError("engineering-probe invocation must be an explicit boolean")
        if type(emergency_stop) is not bool:
            raise EthUsdcPaperError("entry emergency-stop state must be an explicit boolean")
        if type(quote_id) is str and _QUOTE_ID_RE.fullmatch(quote_id) and self._quote_already_recorded(quote_id):
            raise EthUsdcPaperError("DUPLICATE_DECISION_ID")
        try:
            self._validate_common(
                candidate=candidate,
                instrument=instrument,
                book=book,
                index_price=index_price_usdc_per_eth,
                server_time_ms=server_time_ms,
                source_identity=source_identity,
                quote_id=quote_id,
            )
            if index_price_usdc_per_eth != candidate.forward_index_usdc_per_eth:
                raise EthUsdcPaperError("entry index differs from the frozen selection reference")
        except (ValueError, TypeError) as exc:
            if (
                type(source_identity) is str
                and re.fullmatch(r"[0-9a-f]{64}", source_identity) is not None
                and type(quote_id) is str
                and _QUOTE_ID_RE.fullmatch(quote_id) is not None
            ):
                return self._no_trade(
                    quote_id=quote_id,
                    source_identity=source_identity,
                    timestamp=book.local_received_at_utc,
                    reason=f"MARKET_REJECTED_{type(exc).__name__}"[:160],
                    evidence={
                        "candidate_instrument": _candidate_instrument_name(candidate),
                        "book_source_response_sha256": getattr(book, "source_response_sha256", None),
                        "market_rejection": str(exc)[:240],
                        "market_rejection_code": getattr(exc, "reason_code", None),
                    },
                    market_state="MARKET_INVALID",
                    risk_state="NOT_EVALUATED",
                )
            raise
        if emergency_stop:
            evidence = self._market_evidence(
                candidate, instrument, book, index_price_usdc_per_eth
            )
            evidence["normal_strategy_signal"] = False
            evidence["entry_emergency_stop"] = True
            evidence["optional_probe"] = {
                "environment_enabled": self.settings.probe_enabled,
                "explicit_invocation": explicit_probe_invocation,
                "outcome": "BLOCKED_BY_ENTRY_EMERGENCY_STOP",
            }
            return self._no_trade(
                quote_id=quote_id,
                source_identity=source_identity,
                timestamp=book.local_received_at_utc,
                reason="EMERGENCY_STOP",
                evidence=evidence,
                risk_state="ENTRY_EMERGENCY_STOP",
            )
        state = self.journal.state()
        if state.initial_cash != self.settings.initial_cash_usdc:
            raise EthUsdcPaperError("paper journal NAV differs from the frozen 100 USDC mission NAV")
        if state.open_paper_orders:
            return self._no_trade(
                quote_id=quote_id,
                source_identity=source_identity,
                timestamp=book.local_received_at_utc,
                reason="ACTIVE_PAPER_ORDER_REQUIRES_RECONCILIATION",
                evidence=self._market_evidence(candidate, instrument, book, index_price_usdc_per_eth),
                risk_state="ORDER_STATE_UNRESOLVED",
            )
        if state.position_quantity > ZERO:
            return self._no_trade(
                quote_id=quote_id,
                source_identity=source_identity,
                timestamp=book.local_received_at_utc,
                reason="POSITION_ALREADY_OPEN",
                evidence=self._market_evidence(candidate, instrument, book, index_price_usdc_per_eth),
            )
        market_evidence = self._market_evidence(candidate, instrument, book, index_price_usdc_per_eth)
        quantity = instrument.minimum_quantity_eth
        if (
            quantity < instrument.minimum_quantity_eth
            or quantity % instrument.quantity_increment_eth != ZERO
        ):
            raise EthUsdcPaperError("minimum order quantity violates the verified amount increment")
        try:
            ask = walk_marketable_depth(book.asks, quantity, side="BUY")
        except EthUsdcPaperError as exc:
            return self._no_trade(
                quote_id=quote_id,
                source_identity=source_identity,
                timestamp=book.local_received_at_utc,
                reason=str(exc)[:160],
                evidence=market_evidence,
            )
        tick = instrument.effective_tick(ask.worst_price_usdc_per_eth)
        adverse_allowance = tick * quantity
        reserve = tick * quantity
        stressed_premium = ask.notional_usdc + adverse_allowance
        entry_fee = self.fee_policy.fee(
            index_price=index_price_usdc_per_eth,
            quantity_contracts=quantity / instrument.contract_size_eth_per_contract,
            contract_size_eth_per_contract=instrument.contract_size_eth_per_contract,
            option_premium_usdc_per_eth=stressed_premium / quantity,
        )
        maximum_loss = stressed_premium + entry_fee
        risk_load = stressed_premium + entry_fee + reserve
        risk_assessment = RiskAssessment(
            candidate_id=f"eth-usdc-paper-{instrument.instrument_id}",
            risk_capital=self.settings.initial_cash_usdc,
            final_fraction=self.settings.max_risk_usdc / self.settings.initial_cash_usdc,
            quantity=quantity,
            runtime_state=RuntimeState.NORMAL,
            data_validity=DataValidity.VALID,
            model_validity=ModelValidity.VALID,
            capital_tier="UNKNOWN",
            capability_state=CapabilityState.CAPABLE,
            evidence_tier=EvidenceTier.E0,
            live_promotion_state=LivePromotionState.BLOCKED,
            mode=OrderMode.PAPER,
            realistic_loss_per_unit=risk_load / quantity,
            position_structure=PositionStructure.LONG_PREMIUM,
            behavior=RiskBehavior.STANDARD,
            decision_authority=DecisionAuthority.DETERMINISTIC,
            live_trading_enabled=False,
            owner_live_authorized=False,
        )
        risk_decision = evaluate_new_risk(risk_assessment)
        reason = risk_decision.reason.value if risk_decision.reason is not None else None
        permitted = risk_decision.permitted and risk_load <= self.settings.max_risk_usdc
        if risk_decision.permitted and not permitted:
            reason = "RISK_BUDGET_EXCEEDED"
        if risk_load > state.cash_balance:
            permitted = False
            reason = "INSUFFICIENT_PAPER_CASH"
        risk = EthUsdcRiskReceipt(
            quantity_eth=quantity,
            ask_notional_usdc=ask.notional_usdc,
            underlying_notional_usdc=index_price_usdc_per_eth * quantity,
            adverse_tick_allowance_usdc=adverse_allowance,
            entry_fee_usdc=entry_fee,
            one_tick_risk_reserve_usdc=reserve,
            maximum_possible_loss_usdc=maximum_loss,
            stressed_risk_load_usdc=risk_load,
            risk_budget_usdc=self.settings.max_risk_usdc,
            risk_headroom_usdc=self.settings.max_risk_usdc - risk_load,
            permitted=permitted,
            reason=reason,
            risk_authority_decision="APPROVED" if risk_decision.permitted else "REJECTED",
            fee_policy_id=self.fee_policy.schedule_id,
            fee_policy_version=self.fee_policy.schedule_version,
            fee_effectivity=self.fee_policy.schedule_effectivity,
            effective_fee_status=self.fee_policy.effective_fee_status,
        )
        market_evidence["risk"] = _risk_payload(risk)
        market_evidence["normal_strategy_signal"] = False
        market_evidence["optional_probe"] = {
            "environment_enabled": self.settings.probe_enabled,
            "explicit_invocation": explicit_probe_invocation,
            "outcome": (
                "NOT_REQUESTED"
                if not explicit_probe_invocation
                else "GATE_CLOSED" if not self.settings.probe_enabled else "AUTHORIZED_FOR_ADAPTER"
            ),
        }
        if not permitted:
            result = self._no_trade(
                quote_id=quote_id,
                source_identity=source_identity,
                timestamp=book.local_received_at_utc,
                reason=reason or "RISK_REJECTED",
                evidence=market_evidence,
                risk=risk,
                risk_state="REJECTED",
            )
            return result

        if not (self.settings.probe_enabled and explicit_probe_invocation):
            reason = (
                "ENGINEERING_PROBE_GATE_CLOSED"
                if explicit_probe_invocation
                else "NO_INDEPENDENT_STRATEGY_SIGNAL"
            )
            return self._no_trade(
                quote_id=quote_id,
                source_identity=source_identity,
                timestamp=book.local_received_at_utc,
                reason=reason,
                evidence=market_evidence,
                risk=risk,
                risk_state="RISK_APPROVED_NO_SIGNAL",
            )

        market_evidence["probe_label"] = "ENGINEERING_PROBE_NOT_ALPHA"
        market_evidence["legacy_immediate_probe"] = "DISABLED"
        market_evidence["required_order_path"] = "PERSISTENT_EVENT_EVALUATION"
        return self._no_trade(
            quote_id=quote_id,
            source_identity=source_identity,
            timestamp=book.local_received_at_utc,
            reason="PERSISTENT_EVENT_EVALUATION_REQUIRED",
            evidence=market_evidence,
            risk=risk,
            risk_state="RISK_APPROVED_PERSISTENT_ORDER_REQUIRED",
        )

    def evaluate_exit(
        self,
        *,
        candidate: FrozenEthUsdcCandidate,
        instrument: EthUsdcInstrument,
        book: EthUsdcOrderBook,
        index_price_usdc_per_eth: Decimal,
        server_time_ms: int,
        source_identity: str,
        quote_id: str,
        emergency_stop: bool = False,
        expiry_settlement: bool = False,
        delivery_fee_scope_resolved: bool = False,
    ) -> EthUsdcCycleResult:
        if type(emergency_stop) is not bool or type(expiry_settlement) is not bool:
            raise EthUsdcPaperError("exit mode flags must be booleans")
        if type(quote_id) is str and _QUOTE_ID_RE.fullmatch(quote_id) and self._quote_already_recorded(quote_id):
            raise EthUsdcPaperError("DUPLICATE_DECISION_ID")
        try:
            self._validate_common(
                candidate=candidate,
                instrument=instrument,
                book=book,
                index_price=index_price_usdc_per_eth,
                server_time_ms=server_time_ms,
                source_identity=source_identity,
                quote_id=quote_id,
            )
        except (ValueError, TypeError) as exc:
            if (
                type(source_identity) is str
                and re.fullmatch(r"[0-9a-f]{64}", source_identity) is not None
                and type(quote_id) is str
                and _QUOTE_ID_RE.fullmatch(quote_id) is not None
            ):
                return self._no_trade(
                    quote_id=quote_id,
                    source_identity=source_identity,
                    timestamp=book.local_received_at_utc,
                    reason=f"MARKET_REJECTED_{type(exc).__name__}"[:160],
                    evidence={
                        "candidate_instrument": _candidate_instrument_name(candidate),
                        "book_source_response_sha256": getattr(book, "source_response_sha256", None),
                        "market_rejection": str(exc)[:240],
                        "market_rejection_code": getattr(exc, "reason_code", None),
                    },
                    market_state="MARKET_INVALID",
                    risk_state="EXISTING_RISK_RESERVED",
                )
            raise
        state = self.journal.state()
        if state.open_paper_orders:
            return self._no_trade(
                quote_id=quote_id,
                source_identity=source_identity,
                timestamp=book.local_received_at_utc,
                reason="ACTIVE_PAPER_ORDER_REQUIRES_RECONCILIATION",
                evidence=self._market_evidence(
                    candidate, instrument, book, index_price_usdc_per_eth
                ),
                risk_state="ORDER_STATE_UNRESOLVED",
            )
        if state.position_quantity <= ZERO:
            return self._no_trade(
                quote_id=quote_id,
                source_identity=source_identity,
                timestamp=book.local_received_at_utc,
                reason="NO_OPEN_POSITION",
                evidence=self._market_evidence(candidate, instrument, book, index_price_usdc_per_eth),
            )
        self._validate_open_source(source_identity)
        entry_time = self._entry_time()
        if not emergency_stop and not expiry_settlement and (
            book.local_received_at_utc < entry_time + timedelta(seconds=self.settings.probe_max_hold_seconds)
        ):
            return EthUsdcCycleResult(
                market_state="MARKET_VALID",
                risk_state="EXISTING_RISK_RESERVED",
                strategy_state="NOT_APPLICABLE_ENGINEERING_PROBE",
                paper_fill_state="NO_FILL",
                decision="WAIT",
                reason="PROBE_MAX_HOLD_NOT_REACHED",
                evidence=self._market_evidence(candidate, instrument, book, index_price_usdc_per_eth),
            )

        evidence = self._market_evidence(candidate, instrument, book, index_price_usdc_per_eth)
        quantity = state.position_quantity
        if expiry_settlement:
            intrinsic_per_eth = max(index_price_usdc_per_eth - instrument.strike_usdc_per_eth, ZERO)
            scope_resolved = (
                delivery_fee_scope_resolved
                and self.fee_policy.daily_delivery_scope_resolved
                and self.fee_policy.daily_delivery_authority_from_utc is not None
                and book.local_received_at_utc >= self.fee_policy.daily_delivery_authority_from_utc
                and instrument.expiry_utc > self.fee_policy.daily_delivery_authority_from_utc
            )
            if intrinsic_per_eth > ZERO and not scope_resolved:
                return self._no_trade(
                    quote_id=quote_id,
                    source_identity=source_identity,
                    timestamp=book.local_received_at_utc,
                    reason="DAILY_DELIVERY_FEE_SCOPE_UNRESOLVED",
                    evidence=evidence,
                    risk_state="EXISTING_RISK_RESERVED",
                )
            delivery_fee = self.fee_policy.delivery_fee(
                index_price=index_price_usdc_per_eth,
                quantity_eth=quantity,
                intrinsic_per_eth=intrinsic_per_eth,
                expiry_utc=instrument.expiry_utc,
                as_of_utc=book.local_received_at_utc,
                daily_expiry=True,
            )
            settle_price = intrinsic_per_eth
            evidence["settlement"] = {
                "cash_payout_usdc": str(intrinsic_per_eth * quantity),
                "delivery_fee_usdc": str(delivery_fee),
                "generated_future_delivery_fee_usdc": "0",
                "model": "COLLAPSED_OPTION_CONVERSION_AND_GENERATED_FUTURE_SETTLEMENT",
                "source_index_usdc_per_eth": str(index_price_usdc_per_eth),
                "expiry_utc": _utc_text(instrument.expiry_utc),
                "fee_policy_id": self.fee_policy.schedule_id,
                "fee_policy_version": self.fee_policy.schedule_version,
                "fee_scope_assertion": "RESOLVED_POLICY" if scope_resolved else "OTM_ZERO_FEE_OR_UNRESOLVED",
            }
            receipt_hash = _sha256_json(evidence)
            command = self._close_command(
                state=state,
                instrument=instrument,
                quantity=quantity,
                price=settle_price,
                fee=delivery_fee,
                timestamp=book.local_received_at_utc,
                quote_id=quote_id,
                evidence_sha256=receipt_hash,
                execution_kind="OPTION_EXPIRY_SETTLEMENT",
            )
            reason = (
                "OTM_WORTHLESS_EXPIRY"
                if intrinsic_per_eth == ZERO
                else "ITM_INTRINSIC_SETTLEMENT"
            )
        else:
            try:
                walked = walk_marketable_depth(book.bids, quantity, side="SELL")
            except EthUsdcPaperError as exc:
                return self._no_trade(
                    quote_id=quote_id,
                    source_identity=source_identity,
                    timestamp=book.local_received_at_utc,
                    reason=str(exc)[:160],
                    evidence=evidence,
                    risk_state="EXISTING_RISK_RESERVED",
                )
            tick = instrument.effective_tick(walked.worst_price_usdc_per_eth)
            paper_price = walked.average_price_usdc_per_eth - tick
            if paper_price <= ZERO:
                return self._no_trade(
                    quote_id=quote_id,
                    source_identity=source_identity,
                    timestamp=book.local_received_at_utc,
                    reason="ADVERSE_TICK_EXHAUSTS_BID",
                    evidence=evidence,
                    risk_state="EXISTING_RISK_RESERVED",
                )
            closing_premium = paper_price * quantity
            closing_fee = self.fee_policy.fee(
                index_price=index_price_usdc_per_eth,
                quantity_contracts=quantity / instrument.contract_size_eth_per_contract,
                contract_size_eth_per_contract=instrument.contract_size_eth_per_contract,
                option_premium_usdc_per_eth=closing_premium / quantity,
            )
            command = self._close_command(
                state=state,
                instrument=instrument,
                quantity=quantity,
                price=paper_price,
                fee=closing_fee,
                timestamp=book.local_received_at_utc,
                quote_id=quote_id,
                evidence_sha256=book.source_response_sha256,
                execution_kind="MARKET",
            )
            reason = "EMERGENCY_STOP" if emergency_stop else "PREDEFINED_MAX_HOLD_EXIT"
            evidence["exit"] = {
                "depth_average_bid_usdc_per_eth": str(walked.average_price_usdc_per_eth),
                "adverse_tick_usdc_per_eth": str(tick),
                "paper_exit_price_usdc_per_eth": str(paper_price),
                "closing_fee_usdc": str(closing_fee),
                "levels_consumed": walked.levels_consumed,
            }

        order_result = None
        if not expiry_settlement:
            close_order_id = command.intent.order.intent_id
            pending_order_result = self.journal.record_paper_order_status(
                order_id=close_order_id,
                update_id="intent",
                instrument_id=instrument.instrument_name,
                side=OrderSide.SELL,
                requested_quantity=quantity,
                filled_quantity=ZERO,
                reserved_risk_usdc=ZERO,
                status=PaperOrderStatus.PENDING,
                source_identity=source_identity,
                reason_code="PAPER_EXIT_INTENT",
                occurred_at_utc=book.local_received_at_utc,
            )
        receipt_path, receipt_hash = self._persist_decision_receipt(
            quote_id=quote_id,
            action="CLOSE",
            reason=reason,
            source_identity=source_identity,
            timestamp=book.local_received_at_utc,
            evidence=evidence,
        )
        command = PaperCommand(
            intent=command.intent,
            fill=replace(command.fill, evidence_sha256=receipt_hash),
        )
        journal_result = self.journal.apply_synthetic_decision(
            quote_id=quote_id,
            action="CLOSE",
            reason_code=reason,
            source_identity=source_identity,
            occurred_at_utc=book.local_received_at_utc,
            command=command,
            provenance_label=PAPER_PUBLIC_MARKET_LABEL,
            decision_evidence_sha256=receipt_hash,
        )
        if not expiry_settlement:
            order_result = self.journal.record_paper_order_status(
                order_id=close_order_id,
                update_id="fill",
                instrument_id=instrument.instrument_name,
                side=OrderSide.SELL,
                requested_quantity=quantity,
                filled_quantity=quantity,
                reserved_risk_usdc=ZERO,
                status=PaperOrderStatus.FILLED,
                source_identity=source_identity,
                reason_code="PAPER_VISIBLE_DEPTH_FILL",
                occurred_at_utc=book.local_received_at_utc,
                fill_intent_id=close_order_id,
            )
            journal_result = replace(journal_result, state=order_result.state)
            evidence["paper_order"] = {
                "order_id": close_order_id,
                "state": PaperOrderStatus.FILLED.value,
                "pending_event_hash": pending_order_result.event.event_hash,
                "terminal_event_hash": order_result.event.event_hash,
                "provenance": "PAPER_ONLY_NO_VENUE_ORDER",
            }
        evidence["paper_close_event_hash"] = journal_result.fill_event.event_hash if journal_result.fill_event else None
        paper_accounting = self._accounting_payload(journal_result.state)
        paper_accounting["risk_reservation_usdc"] = "0"
        evidence["paper_accounting"] = paper_accounting
        self._persist_journal_reference(
            receipt_path=receipt_path,
            receipt_hash=receipt_hash,
            result=journal_result,
            accounting_payload=paper_accounting,
        )
        return EthUsdcCycleResult(
            market_state="MARKET_VALID",
            risk_state="RISK_RELEASED",
            strategy_state="NOT_APPLICABLE_ENGINEERING_PROBE",
            paper_fill_state="PAPER_SETTLEMENT" if expiry_settlement else "PAPER_FILL",
            decision="PAPER_SETTLEMENT" if expiry_settlement else "PAPER_FILL",
            reason=reason,
            journal_result=journal_result,
            evidence=evidence,
        )

    def _close_command(
        self,
        *,
        state: PaperJournalState,
        instrument: EthUsdcInstrument,
        quantity: Decimal,
        price: Decimal,
        fee: Decimal,
        timestamp: datetime,
        quote_id: str,
        evidence_sha256: str,
        execution_kind: str,
    ) -> PaperCommand:
        intent_id = f"{instrument.instrument_id}-{quote_id}-close"
        order = OrderIntent(
            intent_id=intent_id,
            strategy_id=ETH_USDC_OPTIONS_PROBE_STRATEGY_ID,
            instrument=SYNTHETIC_ETH_USDC_LONG_CALL_INSTRUMENT,
            side=OrderSide.SELL,
            quantity=float(quantity),
            mode=OrderMode.PAPER,
            created_at=timestamp,
        )
        return PaperCommand(
            intent=PaperIntent(
                command_id=f"{intent_id}-command",
                fixture_id=state.fixture_id,
                order=order,
                quantity=quantity,
            ),
            fill=PaperFill(
                fill_id=f"{intent_id}-fill",
                intent_id=intent_id,
                fixture_id=state.fixture_id,
                instrument=SYNTHETIC_ETH_USDC_LONG_CALL_INSTRUMENT,
                side=OrderSide.SELL,
                quantity=quantity,
                price=price,
                fee=fee,
                timestamp=timestamp,
                provenance_label=PAPER_PUBLIC_MARKET_LABEL,
                execution_kind=execution_kind,  # type: ignore[arg-type]
                evidence_sha256=evidence_sha256,
                risk_reservation_usdc=ZERO,
            ),
        )

    def _no_trade(
        self,
        *,
        quote_id: str,
        source_identity: str,
        timestamp: datetime,
        reason: str,
        evidence: dict[str, object],
        risk: EthUsdcRiskReceipt | None = None,
        risk_state: str = "NOT_EVALUATED",
        market_state: str = "MARKET_VALID",
    ) -> EthUsdcCycleResult:
        receipt_path, receipt_hash = self._persist_decision_receipt(
            quote_id=quote_id,
            action="NO_TRADE",
            reason=reason,
            source_identity=source_identity,
            timestamp=timestamp,
            evidence={
                **evidence,
                "market_observation_provenance": self.market_provenance_label,
                "risk": None if risk is None else _risk_payload(risk),
            },
        )
        result = self.journal.apply_synthetic_decision(
            quote_id=quote_id,
            action="NO_TRADE",
            reason_code=reason,
            source_identity=source_identity,
            occurred_at_utc=timestamp,
            command=None,
            provenance_label=self.market_provenance_label,
            decision_evidence_sha256=receipt_hash,
        )
        self._persist_journal_reference(
            receipt_path=receipt_path,
            receipt_hash=receipt_hash,
            result=result,
            accounting_payload=self._accounting_payload(result.state),
        )
        return EthUsdcCycleResult(
            market_state=market_state,
            risk_state=risk_state,
            strategy_state="NO_SIGNAL",
            paper_fill_state="NO_FILL",
            decision="NO_TRADE",
            reason=reason,
            risk=risk,
            journal_result=result,
            evidence=evidence,
        )

    def _persist_decision_receipt(
        self,
        *,
        quote_id: str,
        action: str,
        reason: str,
        source_identity: str,
        timestamp: datetime,
        evidence: dict[str, object],
    ) -> tuple[Path, str]:
        session_id = self.journal.state().session_id
        session_key = hashlib.sha256(session_id.encode("utf-8")).hexdigest()[:16]
        payload = {
            "mission_id": self.mission_id,
            "receipt_state": "DECISION_PREPARED_BEFORE_JOURNAL_APPEND",
            "session_id": session_id,
            "quote_id": quote_id,
            "action": action,
            "reason": reason,
            "source_identity": source_identity,
            "occurred_at_utc": _utc_text(timestamp),
            "evidence": evidence,
        }
        encoded = (json.dumps(payload, sort_keys=True, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
        digest = hashlib.sha256(encoded).hexdigest()
        target = self.evidence_directory / f"{session_key}-{quote_id}-decision.json"
        _exclusive_write(target, encoded)
        return target, digest

    def _persist_journal_reference(
        self,
        *,
        receipt_path: Path,
        receipt_hash: str,
        result: PaperDecisionResult,
        accounting_payload: object | None = None,
    ) -> Path:
        payload = {
            "mission_id": self.mission_id,
            "receipt_state": "JOURNAL_APPEND_VERIFIED",
            "decision_receipt_path": str(receipt_path),
            "decision_receipt_sha256": receipt_hash,
            "decision_event_hash": result.decision_event.event_hash,
            "fill_event_hash": None if result.fill_event is None else result.fill_event.event_hash,
            "already_applied": result.already_applied,
            "paper_accounting": (
                self._accounting_payload(result.state)
                if accounting_payload is None
                else accounting_payload
            ),
            "journal_last_hash": result.state.last_hash,
            "journal_last_sequence": result.state.last_sequence,
        }
        encoded = (json.dumps(payload, sort_keys=True, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
        session_key = hashlib.sha256(result.state.session_id.encode("utf-8")).hexdigest()[:16]
        quote_id = receipt_path.name.split("-", 1)[1].removesuffix("-decision.json")
        target = self.evidence_directory / f"{session_key}-{quote_id}-journal.json"
        _exclusive_write(target, encoded)
        return target

    def _validate_common(
        self,
        *,
        candidate: FrozenEthUsdcCandidate,
        instrument: EthUsdcInstrument,
        book: EthUsdcOrderBook,
        index_price: Decimal,
        server_time_ms: int,
        source_identity: str,
        quote_id: str,
    ) -> None:
        if (
            type(book) is not EthUsdcOrderBook
            or type(book.temporal_quality) is not str
            or book.temporal_quality not in STRATEGY_ADMISSIBLE_TEMPORAL_QUALITIES
        ):
            raise EthUsdcPaperError(
                "book temporal quality is missing, unknown, or unqualified"
            )
        book.validate_temporal_quality()
        if type(candidate) is not FrozenEthUsdcCandidate or type(instrument) is not EthUsdcInstrument:
            raise EthUsdcPaperError("frozen ETH_USDC candidate and instrument metadata are required")
        if (
            candidate.selection_rule != ETH_USDC_SELECTION_RULE
            or type(candidate.inventory_body_sha256) is not str
            or re.fullmatch(r"[0-9a-f]{64}", candidate.inventory_body_sha256) is None
            or type(candidate.index_body_sha256) is not str
            or re.fullmatch(r"[0-9a-f]{64}", candidate.index_body_sha256) is None
            or type(candidate.eligible_call_count) is not int
            or candidate.eligible_call_count < 1
        ):
            raise EthUsdcPaperError("candidate lacks the frozen selection rule or complete source hashes")
        if (
            type(candidate.forward_index_usdc_per_eth) is not Decimal
            or not candidate.forward_index_usdc_per_eth.is_finite()
            or candidate.forward_index_usdc_per_eth <= ZERO
            or candidate.threshold_usdc_per_eth
            != candidate.forward_index_usdc_per_eth * Decimal("1.05")
            or instrument.strike_usdc_per_eth < candidate.threshold_usdc_per_eth
        ):
            raise EthUsdcPaperError("frozen candidate does not satisfy the 105%-OTM selection rule")
        if (
            type(candidate.index_requested_at_utc) is not datetime
            or type(candidate.index_received_at_utc) is not datetime
            or candidate.index_received_at_utc < candidate.index_requested_at_utc
        ):
            raise EthUsdcPaperError("candidate lacks ordered index request timestamps")
        _utc_text(candidate.selection_cutoff_utc)
        _utc_text(candidate.index_requested_at_utc)
        _utc_text(candidate.index_received_at_utc)
        time_to_expiry = instrument.expiry_utc - candidate.selection_cutoff_utc
        if not timedelta(hours=24) <= time_to_expiry <= timedelta(days=7):
            raise EthUsdcPaperError("frozen candidate expiry is outside the 24-hour to 7-day rule")
        if candidate.instrument != instrument or book.instrument_name != candidate.instrument.instrument_name:
            raise EthUsdcPaperError("book/instrument does not match the frozen candidate")
        if instrument.option_type != "call" or not instrument.is_active or instrument.state != "open":
            raise EthUsdcPaperError("paper path accepts only an active open ETH_USDC long call")
        if (
            instrument.base_currency != "ETH"
            or instrument.quote_currency != "USDC"
            or instrument.settlement_currency != "USDC"
            or instrument.contract_size_eth_per_contract != ONE
        ):
            raise EthUsdcPaperError("ETH_USDC contract identity or multiplier is invalid")
        if type(index_price) is not Decimal or not index_price.is_finite() or index_price <= ZERO:
            raise EthUsdcPaperError("causal eth_usdc index must be a positive Decimal")
        if type(source_identity) is not str or re.fullmatch(r"[0-9a-f]{64}", source_identity) is None:
            raise EthUsdcPaperError("candidate source identity must be a SHA-256 digest")
        if type(quote_id) is not str or not _QUOTE_ID_RE.fullmatch(quote_id):
            raise EthUsdcPaperError("quote ID is invalid")
        book.validate_freshness(server_time_ms)

    def _market_evidence(
        self,
        candidate: FrozenEthUsdcCandidate,
        instrument: EthUsdcInstrument,
        book: EthUsdcOrderBook,
        index_price: Decimal,
    ) -> dict[str, object]:
        index_requested_at = candidate.index_requested_at_utc
        index_received_at = candidate.index_received_at_utc
        if type(index_requested_at) is not datetime or type(index_received_at) is not datetime:
            raise EthUsdcPaperError("frozen candidate lacks index request/receive timestamps")
        return {
            "mission_id": self.mission_id,
            "instrument_name": instrument.instrument_name,
            "instrument_id": instrument.instrument_id,
            "underlying": "ETH",
            "quote_currency": "USDC",
            "settlement_currency": "USDC",
            "option_type": instrument.option_type,
            "strike_usdc_per_eth": str(instrument.strike_usdc_per_eth),
            "expiry_utc": _utc_text(instrument.expiry_utc),
            "contract_size_eth_per_contract": str(instrument.contract_size_eth_per_contract),
            "minimum_quantity_eth": str(instrument.minimum_quantity_eth),
            "quantity_increment_eth": str(instrument.quantity_increment_eth),
            "tick_size_usdc_per_eth": str(instrument.tick_size_usdc_per_eth),
            "tick_steps": [
                {"above_price": str(item.above_price), "tick_size": str(item.tick_size)}
                for item in instrument.tick_steps
            ],
            "selection_rule": candidate.selection_rule,
            "inventory_response_sha256": candidate.inventory_body_sha256,
            "index_response_sha256": candidate.index_body_sha256,
            "index_request_utc": _utc_text(index_requested_at),
            "index_received_utc": _utc_text(index_received_at),
            "selection_cutoff_utc": _utc_text(candidate.selection_cutoff_utc),
            "selection_index_usdc_per_eth": str(index_price),
            "threshold_usdc_per_eth": str(candidate.threshold_usdc_per_eth),
            "option_price_inspected_before_freeze": False,
            "book_venue_timestamp_utc": _utc_text(book.venue_timestamp_utc),
            "book_local_requested_at_utc": _utc_text(book.local_requested_at_utc),
            "book_local_received_at_utc": _utc_text(book.local_received_at_utc),
            "book_change_id": book.change_id,
            "book_continuity": book.continuity_state,
            "book_source_response_sha256": book.source_response_sha256,
            "best_bid_usdc_per_eth": str(book.bids[0].price_usdc_per_eth),
            "best_ask_usdc_per_eth": str(book.asks[0].price_usdc_per_eth),
            "best_bid_depth_eth": str(book.bids[0].amount_eth),
            "best_ask_depth_eth": str(book.asks[0].amount_eth),
            "normal_strategy_signal": False,
            "strategy_acceptance": "NONE_DEFINED_NO_TRADE_NORMAL_MODE",
            "fee_provenance": "PUBLISHED_STANDARD_UPPER_BOUND;OWNER_EFFECTIVE_FEE_UNKNOWN",
            "effective_fee_status": self.fee_policy.effective_fee_status,
            "taker_fee_rate_scenario": str(self.fee_policy.taker_rate),
            "source_fee_schedule_id": self.fee_policy.schedule_id,
            "source_fee_schedule_version": self.fee_policy.schedule_version,
            "source_fee_effectivity": self.fee_policy.schedule_effectivity,
        }

    def _validate_open_source(self, source_identity: str) -> None:
        events = self.journal.events()
        opening = next(
            (
                event
                for event in events
                if event.event_type == "PAPER_DECISION"
                and json.loads(event.payload_json).get("action") == "BUY"
            ),
            None,
        )
        if opening is None or json.loads(opening.payload_json).get("source_identity") != source_identity:
            raise EthUsdcPaperError("open position candidate identity differs from this exit")

    def _quote_already_recorded(self, quote_id: str) -> bool:
        return any(
            event.event_type == "PAPER_DECISION"
            and json.loads(event.payload_json).get("quote_id") == quote_id
            for event in self.journal.events()
        )

    def _entry_time(self) -> datetime:
        event = next((item for item in self.journal.events() if item.event_type == "PAPER_BUY_OPEN"), None)
        if event is None:
            raise EthUsdcPaperError("open paper position has no entry event")
        return datetime.fromisoformat(event.occurred_at_utc.replace("Z", "+00:00"))

    def _accounting_payload(
        self,
        state: PaperJournalState,
        *,
        mark_price: Decimal | None = None,
    ) -> dict[str, str | int | None]:
        unrealized: Decimal | None = None
        equity = state.equity_usdc
        if state.position_quantity > ZERO:
            if mark_price is None:
                equity = None
            else:
                unrealized = state.position_quantity * mark_price - state.cost_basis
                equity = state.cash_balance + state.position_quantity * mark_price
        drawdown = None if equity is None else max(self.settings.initial_cash_usdc - equity, ZERO)
        return {
            "cash_usdc": str(state.cash_balance),
            "position_quantity_eth": str(state.position_quantity),
            "cost_basis_usdc": str(state.cost_basis),
            "realized_pnl_usdc": str(state.realized_pnl),
            "unrealized_pnl_usdc": None if unrealized is None else str(unrealized),
            "fees_paid_usdc": str(state.fees_paid),
            "equity_usdc": None if equity is None else str(equity),
            "drawdown_from_initial_nav_usdc": None if drawdown is None else str(drawdown),
            "drawdown_from_initial_nav_fraction": (
                None
                if drawdown is None
                else str(drawdown / self.settings.initial_cash_usdc)
            ),
            "risk_reservation_usdc": str(self._risk_reservation_from_journal(state)),
            "completed_round_trips": state.completed_round_trips,
            "journal_sequence": state.last_sequence,
            "journal_hash": state.last_hash,
        }

    def _risk_reservation_from_journal(self, state: PaperJournalState) -> Decimal:
        return state.aggregate_risk_exposure_usdc


def _risk_payload(value: EthUsdcRiskReceipt) -> dict[str, str | bool | None]:
    return {
        "quantity_eth": str(value.quantity_eth),
        "ask_notional_usdc": str(value.ask_notional_usdc),
        "underlying_notional_usdc": str(value.underlying_notional_usdc),
        "adverse_tick_allowance_usdc": str(value.adverse_tick_allowance_usdc),
        "entry_fee_usdc": str(value.entry_fee_usdc),
        "one_tick_risk_reserve_usdc": str(value.one_tick_risk_reserve_usdc),
        "maximum_possible_loss_usdc": str(value.maximum_possible_loss_usdc),
        "stop_based_planned_loss_usdc": None,
        "risk_load_usdc": str(value.stressed_risk_load_usdc),
        "risk_budget_usdc": str(value.risk_budget_usdc),
        "risk_headroom_usdc": str(value.risk_headroom_usdc),
        "permitted": value.permitted,
        "reason": value.reason,
        "risk_authority_decision": value.risk_authority_decision,
        "fee_policy_id": value.fee_policy_id,
        "fee_policy_version": value.fee_policy_version,
        "fee_effectivity": value.fee_effectivity,
        "effective_fee_status": value.effective_fee_status,
    }


def _positive(value: Decimal, label: str) -> Decimal:
    if type(value) is not Decimal or not value.is_finite() or value <= ZERO:
        raise EthUsdcPaperError(f"{label} must be a finite positive Decimal")
    return value


def _nonnegative(value: Decimal, label: str) -> Decimal:
    if type(value) is not Decimal or not value.is_finite() or value < ZERO:
        raise EthUsdcPaperError(f"{label} must be a finite nonnegative Decimal")
    return value


def _utc_text(value: datetime) -> str:
    if type(value) is not datetime or value.tzinfo is None or value.utcoffset() != timedelta(0):
        raise EthUsdcPaperError("timestamp must be timezone-aware UTC")
    return value.isoformat(timespec="microseconds").replace("+00:00", "Z")


def _candidate_instrument_name(candidate: object) -> str | None:
    candidate_instrument = getattr(candidate, "instrument", None)
    if isinstance(candidate_instrument, EthUsdcInstrument):
        return candidate_instrument.instrument_name
    return None


def _sha256_json(value: object) -> str:
    raw = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _exclusive_write(path: Path, content: bytes) -> None:
    try:
        with path.open("xb") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
    except FileExistsError:
        raise EthUsdcPaperError(
            "paper decision evidence already exists; duplicate quote stopped"
        ) from None


def _write_evidence_idempotently(path: Path, content: bytes) -> None:
    try:
        _exclusive_write(path, content)
    except EthUsdcPaperError:
        if not path.is_file() or path.read_bytes() != content:
            raise
