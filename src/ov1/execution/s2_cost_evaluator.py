"""Deterministic, research-only evaluator for the frozen S2 public cost contract.

The evaluator reuses OV1's replay-minted quotes, displayed-book walk, public fee
assessment, quantity-granularity contract, and BTC-USDC payoff implementation.
Its outputs are cost scenarios with explicit evidence authority; they are never
venue fills, expected realized costs, or executable-EV decisions.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from decimal import Decimal, localcontext
from enum import StrEnum
from fractions import Fraction
from math import gcd, lcm
from typing import Literal

from ov1.execution.economics import (
    CostState,
    ExecutionEconomicsError,
    ExecutionQuote,
    FeeSchedule,
    FillState,
    LiquidityRole,
    MarketableFill,
    OrderSide,
    estimate_option_trading_fee,
    slippage_cost_component,
    spread_cost_component,
    walk_marketable_order,
)
from ov1.market.data import is_allowlisted_future_id, is_allowlisted_option_id
from ov1.market.deribit.delivery_prices import (
    OfficialDeliveryPriceOutcome,
    require_official_delivery_price_outcome,
)
from ov1.quant.contracts import CausalDataIdentity
from ov1.quant.forecasting.physical import DeliveryPricePhysicalDistribution
from ov1.quant.valuation.payoff import (
    BtcUsdcOptionContractTerms,
    BtcUsdcOptionLeg,
    BtcUsdcTerminalPortfolio,
    DeliveryPricePayoffSummary,
    btc_usdc_option_terminal_payoff_usdc,
    summarize_official_delivery_terminal_payout,
    summarize_synthetic_delivery_terminal_payout_for_test,
)
from ov1.risk.bankroll import (
    GranularityEvidenceState,
    InstrumentQuantityGranularity,
)

S2_COST_EVALUATOR_VERSION = "OV1_S2_PUBLIC_COST_EVALUATOR_V3"
S2_COST_CONTRACT_VERSION = "OV1_S2_PUBLIC_EXECUTION_COST_EVIDENCE_V2"
S2_MAX_BOOK_AGE = timedelta(milliseconds=100)
S2_STRESS_TRADE_TRIGGER_WINDOW_SECONDS = 30
S2_LEGGING_HORIZONS = (
    ("100MS", timedelta(milliseconds=100)),
    ("1S", timedelta(seconds=1)),
    ("5S", timedelta(seconds=5)),
    ("30S", timedelta(seconds=30)),
)
S2_ADVERSE_HORIZONS = S2_LEGGING_HORIZONS
_ZERO = Decimal("0")
_ONE = Decimal("1")
_SHA256_CHARS = frozenset("0123456789abcdef")


class S2EvidenceTier(StrEnum):
    DETERMINISTIC_VERSIONED = "DETERMINISTIC_VERSIONED"
    PUBLIC_EMPIRICAL_DEVELOPMENT_ESTIMATE = "PUBLIC_EMPIRICAL_DEVELOPMENT_ESTIMATE"
    PUBLIC_CONSERVATIVE_BOUND = "PUBLIC_CONSERVATIVE_BOUND"
    PUBLIC_STRESS_ONLY = "PUBLIC_STRESS_ONLY"
    REQUIRES_PAPER_SHADOW = "REQUIRES_PAPER_SHADOW"
    UNKNOWN_BLOCKING = "UNKNOWN_BLOCKING"


class S2EvidenceOrigin(StrEnum):
    VERIFIED_PUBLIC_REPLAY = "VERIFIED_PUBLIC_REPLAY"
    SYNTHETIC_TEST_ONLY = "SYNTHETIC_TEST_ONLY"


class S2ResultClassification(StrEnum):
    COMPLETE_PUBLIC_DEVELOPMENT_ESTIMATE = "COMPLETE_PUBLIC_DEVELOPMENT_ESTIMATE"
    COMPLETE_WITH_STRESS_ONLY_TERMS = "COMPLETE_WITH_STRESS_ONLY_TERMS"
    INCOMPLETE_REPAIRABLE = "INCOMPLETE_REPAIRABLE"
    INSUFFICIENT_EXECUTION_EVIDENCE = "INSUFFICIENT_EXECUTION_EVIDENCE"


class S2ComponentStatus(StrEnum):
    AVAILABLE = "AVAILABLE"
    SCENARIO_ONLY = "SCENARIO_ONLY"
    UNAVAILABLE = "UNAVAILABLE"
    UNKNOWN = "UNKNOWN"
    NOT_ESTIMATED = "NOT_ESTIMATED"


class S2AccountingRole(StrEnum):
    ADDITIVE_SCENARIO = "ADDITIVE_SCENARIO"
    EMBEDDED_IN_ENTRY_DEBIT = "EMBEDDED_IN_ENTRY_DEBIT"
    DIAGNOSTIC_ONLY = "DIAGNOSTIC_ONLY"
    STRESS_ONLY = "STRESS_ONLY"


class S2DeliveryFeeBranch(StrEnum):
    DAILY_EXEMPT = "DAILY_EXEMPT"
    ROW_APPLIES = "ROW_APPLIES"
    UNRESOLVED = "UNRESOLVED"
    AUTHORITATIVE_APPLIES = "AUTHORITATIVE_APPLIES"


class S2LegOrder(StrEnum):
    CALL_THEN_PUT = "CALL_THEN_PUT"
    PUT_THEN_CALL = "PUT_THEN_CALL"


class S2StressKind(StrEnum):
    RESIDUAL_IMPACT = "RESIDUAL_IMPACT"
    LEGGING = "LEGGING"
    ADVERSE_SELECTION = "ADVERSE_SELECTION"


@dataclass(frozen=True, slots=True)
class S2BookSnapshot:
    """One source-bound option book snapshot; synthetic snapshots stay explicit."""

    quote: ExecutionQuote
    exchange_time_utc: datetime
    source_integrity_valid: bool
    sequence_gap_free: bool
    source_record_sha256: str | None = None

    def __post_init__(self) -> None:
        _require_utc(self.exchange_time_utc, "book exchange time")
        if type(self.quote) is not ExecutionQuote:
            raise TypeError("S2 book snapshot requires an exact minted ExecutionQuote")
        if self.quote.source_kind not in {"OPTION_BOOK", "SYNTHETIC_SCENARIO"}:
            raise ValueError("S2 book snapshot requires full public or explicit synthetic depth")
        if (
            type(self.source_integrity_valid) is not bool
            or type(self.sequence_gap_free) is not bool
        ):
            raise ValueError("book integrity and gap state must be exact booleans")
        _validate_optional_sha256(self.source_record_sha256, "book source hash")
        if self.quote.source_kind == "SYNTHETIC_SCENARIO":
            if self.source_record_sha256 is not None:
                raise ValueError("synthetic book snapshots cannot claim a public source hash")
        elif self.source_record_sha256 is None:
            raise ValueError("public book snapshots require a source-record SHA-256")

    @property
    def available_at_utc(self) -> datetime:
        return self.quote.observed_at_utc

    @property
    def source_record_id(self) -> str:
        return self.quote.source_record_id

    @property
    def source_sequence(self) -> int:
        return self.quote.source_sequence

    @property
    def origin(self) -> S2EvidenceOrigin:
        return _quote_origin(self.quote)


@dataclass(frozen=True, slots=True)
class S2OptionLegEvidence:
    """Instrument metadata, issued lot granularity, and its decision-time book."""

    option_type: Literal["call", "put"]
    expiry_utc: datetime
    strike_usdc_per_btc: Decimal
    contract_size_btc_per_contract: Decimal
    quantity_granularity: InstrumentQuantityGranularity
    metadata_record_id: str
    metadata_available_at_utc: datetime
    metadata_source_sequence: int
    metadata_source_sha256: str | None
    decision_book: S2BookSnapshot

    def __post_init__(self) -> None:
        if type(self.decision_book) is not S2BookSnapshot:
            raise TypeError("S2 leg requires an exact decision book snapshot")
        if self.option_type not in ("call", "put"):
            raise ValueError("S2 leg must be a call or put")
        if not is_allowlisted_option_id(self.decision_book.quote.instrument_id):
            raise ValueError("S2 leg must use an allowlisted BTC linear USDC option")
        _require_utc(self.expiry_utc, "option expiry")
        _require_utc(self.metadata_available_at_utc, "metadata availability")
        _require_positive_decimal(self.strike_usdc_per_btc, "option strike")
        _require_positive_decimal(
            self.contract_size_btc_per_contract, "contract size in BTC per contract"
        )
        if type(self.quantity_granularity) is not InstrumentQuantityGranularity:
            raise TypeError("S2 leg requires an issued InstrumentQuantityGranularity")
        _ = self.quantity_granularity.identity
        if type(self.metadata_record_id) is not str or not self.metadata_record_id.strip():
            raise ValueError("instrument metadata requires a source record identity")
        if type(self.metadata_source_sequence) is not int or self.metadata_source_sequence < 0:
            raise ValueError("instrument metadata source sequence must be nonnegative")
        _validate_optional_sha256(self.metadata_source_sha256, "metadata source hash")
        is_synthetic = self.decision_book.origin is S2EvidenceOrigin.SYNTHETIC_TEST_ONLY
        if is_synthetic:
            if (
                self.quantity_granularity.evidence_state
                is not GranularityEvidenceState.SYNTHETIC_SCENARIO
            ):
                raise ValueError("synthetic books require synthetic quantity granularity")
            if self.metadata_source_sha256 is not None:
                raise ValueError("synthetic metadata cannot claim a public source hash")
        else:
            if (
                self.quantity_granularity.evidence_state
                is not GranularityEvidenceState.REPLAY_BOUND_INSTRUMENT_TRUTH
            ):
                raise ValueError("public books require replay-bound quantity granularity")
            if (
                self.quantity_granularity.instrument_record_id != self.metadata_record_id
                or self.quantity_granularity.instrument_sequence != self.metadata_source_sequence
                or self.quantity_granularity.observed_at_utc != self.metadata_available_at_utc
                or self.quantity_granularity.contract_size_btc_per_contract
                != self.contract_size_btc_per_contract
            ):
                raise ValueError("instrument metadata differs from issued replay granularity")
            if self.metadata_source_sha256 is None:
                raise ValueError("public instrument metadata requires a source-record SHA-256")

    @property
    def instrument_id(self) -> str:
        return self.decision_book.quote.instrument_id

    @property
    def granularity(self) -> InstrumentQuantityGranularity:
        return self.quantity_granularity


@dataclass(frozen=True, slots=True)
class S2DecisionIndexEvidence:
    price_usdc_per_btc: Decimal
    source_record_id: str
    source_sequence: int
    exchange_time_utc: datetime
    available_at_utc: datetime
    data_identity: CausalDataIdentity
    source_integrity_valid: bool
    sequence_gap_free: bool
    source_record_sha256: str | None = None
    synthetic_test_only: bool = False

    def __post_init__(self) -> None:
        _require_positive_decimal(self.price_usdc_per_btc, "BTC-USDC decision index")
        _require_utc(self.exchange_time_utc, "index exchange time")
        _require_utc(self.available_at_utc, "index availability")
        _require_identity(self.data_identity)
        _require_source_record(self.source_record_id, self.source_sequence)
        if (
            type(self.source_integrity_valid) is not bool
            or type(self.sequence_gap_free) is not bool
        ):
            raise ValueError("index integrity and gap state must be exact booleans")
        if type(self.synthetic_test_only) is not bool:
            raise ValueError("index synthetic marker must be an exact boolean")
        _validate_optional_sha256(self.source_record_sha256, "index source hash")
        _validate_evidence_source_hash(self.synthetic_test_only, self.source_record_sha256, "index")


@dataclass(frozen=True, slots=True)
class S2MatchingExpiryFutureEvidence:
    instrument_id: str
    expiry_utc: datetime
    best_bid_usdc_per_btc: Decimal
    best_ask_usdc_per_btc: Decimal
    selected_reference_usdc_per_btc: Decimal
    selection_method_id: str
    source_record_id: str
    source_sequence: int
    exchange_time_utc: datetime
    available_at_utc: datetime
    data_identity: CausalDataIdentity
    source_integrity_valid: bool
    sequence_gap_free: bool
    source_record_sha256: str | None = None
    synthetic_test_only: bool = False

    def __post_init__(self) -> None:
        if not is_allowlisted_future_id(self.instrument_id):
            raise ValueError("matching-expiry future must use the BTC-USDC instrument scope")
        _require_utc(self.expiry_utc, "matching future expiry")
        for name, value in (
            ("future best bid", self.best_bid_usdc_per_btc),
            ("future best ask", self.best_ask_usdc_per_btc),
            ("forward selection reference", self.selected_reference_usdc_per_btc),
        ):
            _require_positive_decimal(value, name)
        if self.best_bid_usdc_per_btc >= self.best_ask_usdc_per_btc:
            raise ValueError("matching-expiry future book must be strictly uncrossed")
        if (
            not self.best_bid_usdc_per_btc
            <= self.selected_reference_usdc_per_btc
            <= self.best_ask_usdc_per_btc
        ):
            raise ValueError("forward reference must be inside the recorded future spread")
        if type(self.selection_method_id) is not str or not self.selection_method_id.strip():
            raise ValueError("forward strike reference requires its frozen selection method")
        _require_utc(self.exchange_time_utc, "future exchange time")
        _require_utc(self.available_at_utc, "future availability")
        _require_identity(self.data_identity)
        _require_source_record(self.source_record_id, self.source_sequence)
        if (
            type(self.source_integrity_valid) is not bool
            or type(self.sequence_gap_free) is not bool
        ):
            raise ValueError("future integrity and gap state must be exact booleans")
        if type(self.synthetic_test_only) is not bool:
            raise ValueError("future synthetic marker must be an exact boolean")
        _validate_optional_sha256(self.source_record_sha256, "future source hash")
        _validate_evidence_source_hash(
            self.synthetic_test_only, self.source_record_sha256, "future"
        )


@dataclass(frozen=True, slots=True)
class S2PublicTradeEvidence:
    trade_id: str
    instrument_id: str
    aggressor_side: Literal["buy", "sell"]
    price_usdc_per_btc: Decimal
    amount_btc: Decimal
    source_record_id: str
    source_sequence: int
    exchange_time_utc: datetime
    available_at_utc: datetime
    data_identity: CausalDataIdentity
    source_integrity_valid: bool
    sequence_gap_free: bool
    source_record_sha256: str | None = None
    synthetic_test_only: bool = False

    def __post_init__(self) -> None:
        if type(self.trade_id) is not str or not self.trade_id.strip():
            raise ValueError("public trade requires a stable trade identity")
        if type(self.instrument_id) is not str or not self.instrument_id.startswith("BTC_USDC-"):
            raise ValueError("trade must use the BTC-USDC instrument scope")
        if self.aggressor_side not in ("buy", "sell"):
            raise ValueError("trade aggressor side must be buy or sell")
        _require_positive_decimal(self.price_usdc_per_btc, "trade price")
        _require_positive_decimal(self.amount_btc, "trade amount")
        _require_source_record(self.source_record_id, self.source_sequence)
        _require_utc(self.exchange_time_utc, "trade exchange time")
        _require_utc(self.available_at_utc, "trade availability")
        _require_identity(self.data_identity)
        if (
            type(self.source_integrity_valid) is not bool
            or type(self.sequence_gap_free) is not bool
        ):
            raise ValueError("trade integrity and gap state must be exact booleans")
        if type(self.synthetic_test_only) is not bool:
            raise ValueError("synthetic trade marker must be an exact boolean")
        _validate_optional_sha256(self.source_record_sha256, "trade source hash")
        if self.synthetic_test_only and self.source_record_sha256 is not None:
            raise ValueError("synthetic trade cannot claim a public source hash")
        if not self.synthetic_test_only and self.source_record_sha256 is None:
            raise ValueError("public trade requires a source-record SHA-256")


@dataclass(frozen=True, slots=True)
class S2SyntheticDeliveryOutcome:
    scenario_id: str
    expiry_utc: datetime
    delivery_price_usdc_per_btc: Decimal
    available_at_utc: datetime

    def __post_init__(self) -> None:
        if type(self.scenario_id) is not str or not self.scenario_id.startswith(
            "SYNTHETIC_TEST_ONLY:"
        ):
            raise ValueError("synthetic delivery outcome requires an explicit synthetic ID")
        _require_utc(self.expiry_utc, "synthetic delivery expiry")
        _require_positive_decimal(self.delivery_price_usdc_per_btc, "synthetic delivery price")
        _require_utc(self.available_at_utc, "synthetic delivery availability")


@dataclass(frozen=True, slots=True)
class S2DeliveryFeeSensitivity:
    fee_bearing_legs: tuple[Literal["call", "put"], ...]
    scenario_id: str
    official_outcome: OfficialDeliveryPriceOutcome | None = None
    synthetic_outcome: S2SyntheticDeliveryOutcome | None = None

    def __post_init__(self) -> None:
        if (self.official_outcome is None) == (self.synthetic_outcome is None):
            raise ValueError(
                "delivery sensitivity requires exactly one official or synthetic outcome"
            )
        if (
            self.official_outcome is not None
            and type(self.official_outcome) is not OfficialDeliveryPriceOutcome
        ):
            raise TypeError("official delivery sensitivity requires an issued official outcome")
        if (
            self.synthetic_outcome is not None
            and type(self.synthetic_outcome) is not S2SyntheticDeliveryOutcome
        ):
            raise TypeError("synthetic delivery sensitivity requires its exact test-only outcome")
        if type(self.fee_bearing_legs) is not tuple or any(
            item not in ("call", "put") for item in self.fee_bearing_legs
        ):
            raise ValueError("fee-bearing legs must be an immutable call/put tuple")
        if len(set(self.fee_bearing_legs)) != len(self.fee_bearing_legs):
            raise ValueError("delivery sensitivity cannot repeat a fee-bearing leg")
        if type(self.scenario_id) is not str or not self.scenario_id.strip():
            raise ValueError("delivery sensitivity requires a scenario identity")
        object.__setattr__(self, "fee_bearing_legs", tuple(sorted(self.fee_bearing_legs)))

    @property
    def origin(self) -> S2EvidenceOrigin:
        return (
            S2EvidenceOrigin.SYNTHETIC_TEST_ONLY
            if self.synthetic_outcome is not None
            else S2EvidenceOrigin.VERIFIED_PUBLIC_REPLAY
        )

    @property
    def expiry_utc(self) -> datetime:
        if self.official_outcome is not None:
            return self.official_outcome.expiry_utc
        assert self.synthetic_outcome is not None
        return self.synthetic_outcome.expiry_utc

    @property
    def delivery_price(self) -> Decimal:
        if self.official_outcome is not None:
            return self.official_outcome.delivery_price
        assert self.synthetic_outcome is not None
        return self.synthetic_outcome.delivery_price_usdc_per_btc

    @property
    def outcome_identity(self) -> str:
        if self.official_outcome is not None:
            return self.official_outcome.outcome_identity
        assert self.synthetic_outcome is not None
        return self.synthetic_outcome.scenario_id


@dataclass(frozen=True, slots=True)
class S2OptionOpportunity:
    opportunity_id: str
    decision_time_utc: datetime
    call: S2OptionLegEvidence
    put: S2OptionLegEvidence
    quantity_btc: Decimal
    decision_index: S2DecisionIndexEvidence
    matching_expiry_future: S2MatchingExpiryFutureEvidence
    fee_schedule: FeeSchedule
    stress_books: tuple[S2BookSnapshot, ...] = ()
    trades: tuple[S2PublicTradeEvidence, ...] = ()
    delivery_sensitivity: S2DeliveryFeeSensitivity | None = None
    contract_terms: BtcUsdcOptionContractTerms | None = None
    terminal_distribution: DeliveryPricePhysicalDistribution | None = None
    cost_contract_version: str = S2_COST_CONTRACT_VERSION

    def __post_init__(self) -> None:
        if type(self.opportunity_id) is not str or not self.opportunity_id.strip():
            raise ValueError("S2 opportunity requires a stable identity")
        _require_utc(self.decision_time_utc, "S2 decision time")
        _require_positive_decimal(self.quantity_btc, "S2 common quantity")
        if type(self.call) is not S2OptionLegEvidence or type(self.put) is not S2OptionLegEvidence:
            raise TypeError("S2 opportunity requires exact call and put evidence types")
        if self.call.option_type != "call" or self.put.option_type != "put":
            raise ValueError("S2 opportunity leg roles must be call then put")
        if type(self.decision_index) is not S2DecisionIndexEvidence:
            raise TypeError("S2 opportunity requires exact BTC-USDC decision-index evidence")
        if type(self.matching_expiry_future) is not S2MatchingExpiryFutureEvidence:
            raise TypeError("S2 opportunity requires exact matching-expiry future evidence")
        if type(self.fee_schedule) is not FeeSchedule:
            raise TypeError("S2 opportunity requires an issued public fee schedule")
        if type(self.stress_books) is not tuple or any(
            type(item) is not S2BookSnapshot for item in self.stress_books
        ):
            raise TypeError("stress books must be an immutable tuple of exact snapshots")
        if type(self.trades) is not tuple or any(
            type(item) is not S2PublicTradeEvidence for item in self.trades
        ):
            raise TypeError("trades must be an immutable tuple of exact evidence values")
        stress_ids = tuple(item.source_record_id for item in self.stress_books)
        trade_ids = tuple(item.trade_id for item in self.trades)
        trade_source_ids = tuple(item.source_record_id for item in self.trades)
        book_ids = (
            self.call.decision_book.source_record_id,
            self.put.decision_book.source_record_id,
            *stress_ids,
        )
        if len(set(book_ids)) != len(book_ids):
            raise ValueError("book evidence cannot repeat a source record identity")
        if (
            len(set(trade_ids)) != len(trade_ids)
            or len(set(trade_source_ids)) != len(trade_source_ids)
            or set(book_ids).intersection(trade_source_ids)
        ):
            raise ValueError("trade evidence cannot repeat trade or book source identities")
        if (
            self.delivery_sensitivity is not None
            and type(self.delivery_sensitivity) is not S2DeliveryFeeSensitivity
        ):
            raise TypeError("delivery sensitivity must use its exact typed contract")
        if self.terminal_distribution is not None and self.contract_terms is None:
            raise ValueError("terminal payout requires canonical BTC-USDC contract terms")
        if (
            self.contract_terms is not None
            and type(self.contract_terms) is not BtcUsdcOptionContractTerms
        ):
            raise TypeError("S2 opportunity requires exact truth-pack-issued option terms")
        if (
            self.terminal_distribution is not None
            and type(self.terminal_distribution) is not DeliveryPricePhysicalDistribution
        ):
            raise TypeError("S2 terminal payout requires an issued delivery-price distribution")
        if self.cost_contract_version != S2_COST_CONTRACT_VERSION:
            raise ValueError("S2 opportunity uses an unsupported cost-contract version")


@dataclass(frozen=True, slots=True)
class S2CostEvidenceComponent:
    name: str
    amount: Decimal | None
    unit: Literal["USDC"]
    status: S2ComponentStatus
    evidence_tier: S2EvidenceTier
    accounting_role: S2AccountingRole
    source_ids: tuple[str, ...]
    method_version: str
    applicability_status: str
    origin: S2EvidenceOrigin
    failure_reason: str | None = None

    def __post_init__(self) -> None:
        if type(self.name) is not str or not self.name.strip():
            raise ValueError("cost component requires a name")
        if self.unit != "USDC":
            raise ValueError("S2 monetary components use USDC")
        if type(self.status) is not S2ComponentStatus:
            raise ValueError("cost component requires an exact status")
        if type(self.evidence_tier) is not S2EvidenceTier:
            raise ValueError("cost component requires exactly one evidence tier")
        if type(self.accounting_role) is not S2AccountingRole:
            raise ValueError("cost component requires an exact accounting role")
        if self.amount is not None and (
            type(self.amount) is not Decimal or not self.amount.is_finite() or self.amount < 0
        ):
            raise ValueError("cost component amount must be a finite nonnegative Decimal")
        if self.amount is None and self.status in {
            S2ComponentStatus.AVAILABLE,
            S2ComponentStatus.SCENARIO_ONLY,
        }:
            raise ValueError("available cost component requires a numeric amount")
        if self.amount is not None and self.status in {
            S2ComponentStatus.UNAVAILABLE,
            S2ComponentStatus.UNKNOWN,
            S2ComponentStatus.NOT_ESTIMATED,
        }:
            raise ValueError("unavailable cost component cannot carry a numeric amount")
        if type(self.source_ids) is not tuple or any(
            type(item) is not str or not item for item in self.source_ids
        ):
            raise ValueError("cost component source identities must be immutable strings")
        if type(self.method_version) is not str or not self.method_version:
            raise ValueError("cost component requires a versioned method")
        if type(self.applicability_status) is not str or not self.applicability_status:
            raise ValueError("cost component requires applicability status")
        if type(self.origin) is not S2EvidenceOrigin:
            raise ValueError("cost component origin must remain explicit")
        if self.name in {"spread", "visible_depth_slippage"} and (
            self.accounting_role is not S2AccountingRole.EMBEDDED_IN_ENTRY_DEBIT
        ):
            raise ValueError("spread and visible-depth slippage cannot be additive to walked debit")


@dataclass(frozen=True, slots=True)
class S2DeliveryFeeBranchResult:
    branch: S2DeliveryFeeBranch
    amount_usdc: Decimal | None
    status: S2ComponentStatus
    evidence_tier: S2EvidenceTier
    source_ids: tuple[str, ...]
    scenario_assumptions: tuple[str, ...]
    method_version: str
    origin: S2EvidenceOrigin
    selected: bool = False

    def __post_init__(self) -> None:
        if type(self.branch) is not S2DeliveryFeeBranch:
            raise ValueError("delivery fee result requires one exact branch")
        if self.amount_usdc is not None and (
            type(self.amount_usdc) is not Decimal
            or not self.amount_usdc.is_finite()
            or self.amount_usdc < 0
        ):
            raise ValueError("delivery fee branch amount must be finite nonnegative USDC")
        if (self.amount_usdc is None) != (
            self.status in {S2ComponentStatus.UNAVAILABLE, S2ComponentStatus.UNKNOWN}
        ):
            raise ValueError("delivery fee branch amount and status disagree")
        if self.evidence_tier not in {
            S2EvidenceTier.PUBLIC_STRESS_ONLY,
            S2EvidenceTier.UNKNOWN_BLOCKING,
        }:
            raise ValueError("daily delivery fee remains a stress-only or unknown branch")
        if type(self.source_ids) is not tuple or type(self.scenario_assumptions) is not tuple:
            raise ValueError("delivery branch evidence must be immutable tuples")
        if type(self.method_version) is not str or not self.method_version:
            raise ValueError("delivery branch requires a method version")
        if type(self.origin) is not S2EvidenceOrigin:
            raise ValueError("delivery branch origin must remain explicit")
        if type(self.selected) is not bool:
            raise ValueError("delivery branch selection must be an exact bool")
        if self.selected and self.branch not in {
            S2DeliveryFeeBranch.AUTHORITATIVE_APPLIES,
            S2DeliveryFeeBranch.UNRESOLVED,
        }:
            raise ValueError("only an authoritative or unresolved branch can be selected")


@dataclass(frozen=True, slots=True)
class S2StressWindow:
    kind: S2StressKind
    scenario_id: str
    instrument_id: str
    start_time_utc: datetime
    end_time_utc: datetime
    start_source_id: str
    end_source_id: str
    amount_usdc: Decimal
    evidence_tier: S2EvidenceTier = S2EvidenceTier.PUBLIC_STRESS_ONLY

    def __post_init__(self) -> None:
        if type(self.kind) is not S2StressKind:
            raise ValueError("stress window requires one exact stress kind")
        if any(
            type(item) is not str or not item
            for item in (
                self.scenario_id,
                self.instrument_id,
                self.start_source_id,
                self.end_source_id,
            )
        ):
            raise ValueError("stress window requires scenario, instrument, and source identities")
        _require_utc(self.start_time_utc, "stress start")
        _require_utc(self.end_time_utc, "stress end")
        if self.end_time_utc < self.start_time_utc:
            raise ValueError("stress window end precedes start")
        if (
            type(self.amount_usdc) is not Decimal
            or not self.amount_usdc.is_finite()
            or self.amount_usdc < 0
        ):
            raise ValueError("stress amount must be finite nonnegative USDC")
        if self.evidence_tier is not S2EvidenceTier.PUBLIC_STRESS_ONLY:
            raise ValueError("stress arithmetic cannot be relabeled as empirical expected cost")


@dataclass(frozen=True, slots=True)
class S2JointStressResult:
    amount_usdc: Decimal | None
    status: Literal["AVAILABLE", "NO_STRESS_EVIDENCE", "OVERLAPPING_INTERVALS_UNRESOLVED"]
    result_label: Literal["STRESS_RESULT"] = "STRESS_RESULT"
    charged_window_ids: tuple[str, ...] = ()
    deduplicated_window_ids: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if self.result_label != "STRESS_RESULT":
            raise ValueError("joint stress result cannot be labeled expected realized cost")
        if self.amount_usdc is not None and (
            type(self.amount_usdc) is not Decimal
            or not self.amount_usdc.is_finite()
            or self.amount_usdc < 0
        ):
            raise ValueError("joint stress amount must be finite nonnegative USDC")
        if (self.amount_usdc is None) != (self.status != "AVAILABLE"):
            raise ValueError("joint stress amount and availability status disagree")


@dataclass(frozen=True, slots=True)
class S2ImpactObservation:
    trade_id: str | None
    status: S2ComponentStatus
    window: S2StressWindow | None
    failure_reason: str | None = None
    result_label: Literal["PUBLIC_MARKET_RESPONSE_STRESS"] = "PUBLIC_MARKET_RESPONSE_STRESS"

    def __post_init__(self) -> None:
        if type(self.status) is not S2ComponentStatus:
            raise ValueError("impact observation requires an exact component status")
        if self.result_label != "PUBLIC_MARKET_RESPONSE_STRESS":
            raise ValueError("impact observation cannot claim OV1-caused impact")
        if self.window is not None and (
            self.window.kind is not S2StressKind.RESIDUAL_IMPACT
            or self.status is not S2ComponentStatus.SCENARIO_ONLY
        ):
            raise ValueError("impact window and stress-only status disagree")
        if self.window is None and self.status is S2ComponentStatus.SCENARIO_ONLY:
            raise ValueError("available impact stress requires its observed window")

    @property
    def amount_usdc(self) -> Decimal | None:
        return None if self.window is None else self.window.amount_usdc


@dataclass(frozen=True, slots=True)
class S2LeggingScenario:
    order: S2LegOrder
    horizon_id: str
    horizon: timedelta
    status: S2ComponentStatus
    second_leg_instrument_id: str
    second_leg_source_id: str | None
    second_leg_debit_usdc: Decimal | None
    incremental_stress_usdc: Decimal | None
    window: S2StressWindow | None
    failure_reason: str | None = None
    result_label: Literal["STRESS_RESULT"] = "STRESS_RESULT"

    def __post_init__(self) -> None:
        if type(self.order) is not S2LegOrder or type(self.status) is not S2ComponentStatus:
            raise ValueError("legging scenario requires exact order and status types")
        if self.result_label != "STRESS_RESULT":
            raise ValueError("legging scenario cannot be labeled expected realized cost")
        if self.status is S2ComponentStatus.SCENARIO_ONLY:
            if (
                self.window is None
                or self.window.kind is not S2StressKind.LEGGING
                or self.incremental_stress_usdc is None
            ):
                raise ValueError("available legging stress requires its observed window and amount")
        elif self.incremental_stress_usdc is not None or self.window is not None:
            raise ValueError("unavailable legging scenario cannot carry a numeric stress")


@dataclass(frozen=True, slots=True)
class S2MarkoutObservation:
    trade_id: str
    horizon_id: str
    status: S2ComponentStatus
    amount_usdc: Decimal | None
    baseline_book_id: str | None
    horizon_book_id: str | None
    window: S2StressWindow | None
    failure_reason: str | None = None
    evidence_tier: S2EvidenceTier = S2EvidenceTier.PUBLIC_STRESS_ONLY
    result_label: Literal["PUBLIC_STRESS_ONLY"] = "PUBLIC_STRESS_ONLY"

    def __post_init__(self) -> None:
        if type(self.status) is not S2ComponentStatus:
            raise ValueError("markout observation requires an exact component status")
        if self.evidence_tier is not S2EvidenceTier.PUBLIC_STRESS_ONLY:
            raise ValueError("public markout cannot be relabeled as an expected cost")
        if self.result_label != "PUBLIC_STRESS_ONLY":
            raise ValueError("markout proxy cannot claim actual-fill adverse selection")
        if self.amount_usdc is not None and (
            type(self.amount_usdc) is not Decimal
            or not self.amount_usdc.is_finite()
            or self.amount_usdc < 0
        ):
            raise ValueError("markout amount must be finite nonnegative USDC")
        if (self.amount_usdc is None) == (self.status is S2ComponentStatus.SCENARIO_ONLY):
            raise ValueError("markout amount and status disagree")


@dataclass(frozen=True, slots=True)
class S2CostEvidenceResult:
    evaluator_version: str
    cost_contract_version: str
    opportunity_id: str
    decision_time_utc: datetime
    market_truth_version: str
    fee_version: str
    source_session_id: str
    verified_source_identity: str
    decision_prefix_sha256: str
    evidence_origin: S2EvidenceOrigin
    quantity_btc: Decimal
    classification: S2ResultClassification
    components: tuple[S2CostEvidenceComponent, ...]
    delivery_fee_branches: tuple[S2DeliveryFeeBranchResult, ...]
    impact_observations: tuple[S2ImpactObservation, ...]
    legging_scenarios: tuple[S2LeggingScenario, ...]
    markout_observations: tuple[S2MarkoutObservation, ...]
    joint_stress: S2JointStressResult
    terminal_payout: DeliveryPricePayoffSummary | None
    identity_sha256: str
    input_source_record_ids: tuple[str, ...]
    input_evidence_sha256: str
    visible_book_execution_feasible: bool | None = None
    actual_fill_probability_validated: Literal[False] = False
    validated_executable_ev: Literal[False] = False
    strategy_trial_registered: Literal[False] = False
    private_account_access_authorized: Literal[False] = False
    capture_authorized: Literal[False] = False
    live_authorized: Literal[False] = False

    def __post_init__(self) -> None:
        if self.evaluator_version != S2_COST_EVALUATOR_VERSION:
            raise ValueError("S2 evaluator version identity is unsupported")
        if self.cost_contract_version != S2_COST_CONTRACT_VERSION:
            raise ValueError("S2 cost contract version identity is unsupported")
        if type(self.classification) is not S2ResultClassification:
            raise ValueError("S2 result requires a typed top-level classification")
        if any(
            value is not False
            for value in (
                self.actual_fill_probability_validated,
                self.validated_executable_ev,
                self.strategy_trial_registered,
                self.private_account_access_authorized,
                self.capture_authorized,
                self.live_authorized,
            )
        ):
            raise ValueError(
                "S2 cost evaluator cannot issue fill, EV, trial, capture, or live authority"
            )
        if not _is_sha256(self.identity_sha256):
            raise ValueError("S2 evaluation identity must be a lowercase SHA-256")
        if not _is_sha256(self.input_evidence_sha256):
            raise ValueError("S2 input evidence identity must be a lowercase SHA-256")
        if type(self.input_source_record_ids) is not tuple or self.input_source_record_ids != tuple(
            sorted(set(self.input_source_record_ids))
        ):
            raise ValueError("S2 input source record IDs must be unique and canonicalized")
        if (
            self.visible_book_execution_feasible is not None
            and type(self.visible_book_execution_feasible) is not bool
        ):
            raise ValueError("visible-book feasibility must be explicitly true, false, or unknown")
        if type(self.components) is not tuple or type(self.delivery_fee_branches) is not tuple:
            raise ValueError("S2 result components and fee branches must be immutable")
        if sum(branch.selected for branch in self.delivery_fee_branches) != 1:
            raise ValueError("S2 result must select exactly one delivery-fee rule branch")

    def component(self, name: str) -> S2CostEvidenceComponent:
        matches = tuple(item for item in self.components if item.name == name)
        if len(matches) != 1:
            raise KeyError(name)
        return matches[0]


def derive_common_quantity_btc(
    call_step_btc: Decimal,
    call_minimum_btc: Decimal,
    put_step_btc: Decimal,
    put_minimum_btc: Decimal,
) -> Decimal:
    """Return the exact smallest common amount allowed by both issued lot grids."""

    values = (
        (call_step_btc, "call step"),
        (call_minimum_btc, "call minimum"),
        (put_step_btc, "put step"),
        (put_minimum_btc, "put minimum"),
    )
    for value, name in values:
        _require_positive_decimal(value, name)
    call_step = Fraction(call_step_btc)
    put_step = Fraction(put_step_btc)
    common_step = Fraction(
        lcm(call_step.numerator, put_step.numerator),
        gcd(call_step.denominator, put_step.denominator),
    )
    minimum = max(Fraction(call_minimum_btc), Fraction(put_minimum_btc))
    units = (
        minimum.numerator * common_step.denominator
        + minimum.denominator * common_step.numerator
        - 1
    ) // (minimum.denominator * common_step.numerator)
    if units < 1:
        units = 1
    return _fraction_to_decimal(common_step * units)


def evaluate_s2_cost_opportunity(opportunity: S2OptionOpportunity) -> S2CostEvidenceResult:
    """Evaluate one S2 opportunity without issuing any trading or research authority."""

    if type(opportunity) is not S2OptionOpportunity:
        raise TypeError("S2 evaluator requires an exact frozen opportunity input")
    identity, origin, input_errors = _validate_opportunity(opportunity)
    common_quantity = derive_common_quantity_btc(
        opportunity.call.granularity.quantity_step,
        opportunity.call.granularity.minimum_quantity,
        opportunity.put.granularity.quantity_step,
        opportunity.put.granularity.minimum_quantity,
    )
    if opportunity.quantity_btc != common_quantity:
        input_errors.append("FROZEN_QUANTITY_DIFFERS_FROM_COMMON_VALID_MINIMUM")
    if input_errors:
        return _incomplete_result(opportunity, identity, origin, tuple(sorted(set(input_errors))))

    try:
        call_fill = _full_buy_walk(opportunity.call.decision_book, opportunity.quantity_btc)
        put_fill = _full_buy_walk(opportunity.put.decision_book, opportunity.quantity_btc)
    except _InsufficientS2Evidence as exc:
        return _insufficient_result(opportunity, identity, origin, exc.reason)

    call_debit = _notional(call_fill)
    put_debit = _notional(put_fill)
    entry_debit = call_debit + put_debit
    call_spread = spread_cost_component(opportunity.call.decision_book.quote, call_fill)
    put_spread = spread_cost_component(opportunity.put.decision_book.quote, put_fill)
    call_slippage = slippage_cost_component(call_fill)
    put_slippage = slippage_cost_component(put_fill)
    schedule = opportunity.fee_schedule
    fee_assessments = tuple(
        estimate_option_trading_fee(
            schedule,
            as_of_utc=opportunity.decision_time_utc,
            side=OrderSide.BUY,
            role=LiquidityRole.TAKER,
            quantity_btc=opportunity.quantity_btc,
            execution_price=fill.vwap_usdc_per_btc or _ZERO,
            underlying_index_price=opportunity.decision_index.price_usdc_per_btc,
            fill=fill,
            instrument_id=fill.instrument_id,
            index_record_id=fill.index_record_id,
        )
        for fill in (call_fill, put_fill)
    )
    fee_amounts = tuple(item.scenario_amount_usdc for item in fee_assessments)
    fee_amount = (
        sum((item for item in fee_amounts if item is not None), _ZERO)
        if all(item is not None for item in fee_amounts)
        else None
    )
    fee_status = (
        S2ComponentStatus.SCENARIO_ONLY if fee_amount is not None else S2ComponentStatus.UNKNOWN
    )
    fee_sources = tuple(
        sorted(
            {
                f"{schedule.schedule_id}@{schedule.version}",
                *schedule.fact_ids,
                opportunity.decision_index.source_record_id,
            }
        )
    )

    components = (
        _component(
            "entry_debit",
            entry_debit,
            S2ComponentStatus.AVAILABLE,
            S2EvidenceTier.PUBLIC_EMPIRICAL_DEVELOPMENT_ESTIMATE
            if origin is S2EvidenceOrigin.VERIFIED_PUBLIC_REPLAY
            else S2EvidenceTier.DETERMINISTIC_VERSIONED,
            S2AccountingRole.ADDITIVE_SCENARIO,
            (
                opportunity.call.decision_book.source_record_id,
                opportunity.put.decision_book.source_record_id,
            ),
            "OV1_MARKETABLE_VISIBLE_DEPTH_WALK_V1",
            "PUBLIC_BOOK_WALK_SIMULATION_NOT_A_VENUE_FILL",
            origin,
        ),
        _component(
            "spread",
            _sum_required((call_spread.amount_usdc, put_spread.amount_usdc)),
            S2ComponentStatus.AVAILABLE,
            S2EvidenceTier.DETERMINISTIC_VERSIONED,
            S2AccountingRole.EMBEDDED_IN_ENTRY_DEBIT,
            (
                opportunity.call.decision_book.source_record_id,
                opportunity.put.decision_book.source_record_id,
            ),
            "OV1_SPREAD_DIAGNOSTIC_V1",
            "EMBEDDED_IN_WALKED_ASK_DEBIT_NOT_DEDUCTED_AGAIN",
            origin,
        ),
        _component(
            "visible_depth_slippage",
            _sum_required((call_slippage.amount_usdc, put_slippage.amount_usdc)),
            S2ComponentStatus.AVAILABLE,
            S2EvidenceTier.DETERMINISTIC_VERSIONED,
            S2AccountingRole.EMBEDDED_IN_ENTRY_DEBIT,
            (
                opportunity.call.decision_book.source_record_id,
                opportunity.put.decision_book.source_record_id,
            ),
            "OV1_VISIBLE_DEPTH_SQUEEZE_DIAGNOSTIC_V1",
            "EMBEDDED_IN_WALKED_ASK_DEBIT_NOT_DEDUCTED_AGAIN",
            origin,
        ),
        _component(
            "trading_fee",
            fee_amount,
            fee_status,
            S2EvidenceTier.PUBLIC_CONSERVATIVE_BOUND
            if fee_amount is not None
            else S2EvidenceTier.UNKNOWN_BLOCKING,
            S2AccountingRole.ADDITIVE_SCENARIO,
            fee_sources,
            "OV1_PUBLIC_STANDARD_TAKER_FEE_SCENARIO_V1",
            "PUBLIC_SCENARIO_ONLY; EFFECTIVITY="
            + schedule.effectivity_state
            + "; OWNER_FEE_UNKNOWN",
            origin,
            None if fee_amount is not None else "PUBLIC_FEE_SCENARIO_UNAVAILABLE",
        ),
        _component(
            "visible_book_nonfill",
            None,
            S2ComponentStatus.NOT_ESTIMATED,
            S2EvidenceTier.PUBLIC_EMPIRICAL_DEVELOPMENT_ESTIMATE,
            S2AccountingRole.DIAGNOSTIC_ONLY,
            (
                opportunity.call.decision_book.source_record_id,
                opportunity.put.decision_book.source_record_id,
            ),
            "OV1_VISIBLE_BOOK_FEASIBILITY_ONLY_V1",
            "BOTH_DEPTH_WALKS_COMPLETE; NOT_ACTUAL_FILL_PROBABILITY_OR_MISSED_PROFIT",
            origin,
        ),
        _component(
            "owner_effective_fee",
            None,
            S2ComponentStatus.UNKNOWN,
            S2EvidenceTier.UNKNOWN_BLOCKING,
            S2AccountingRole.DIAGNOSTIC_ONLY,
            fee_sources,
            "OWNER_EFFECTIVE_FEE_NOT_OBSERVED_V1",
            "OWNER_TIER_UNKNOWN; NOT_REQUIRED_FOR_PUBLIC_SCENARIO",
            origin,
            "OWNER_EFFECTIVE_FEE_UNKNOWN",
        ),
        _component(
            "model_risk_reserve",
            None,
            S2ComponentStatus.NOT_ESTIMATED,
            S2EvidenceTier.UNKNOWN_BLOCKING,
            S2AccountingRole.ADDITIVE_SCENARIO,
            (opportunity.opportunity_id,),
            "OV1_MODEL_RISK_RESERVE_EVIDENCE_DERIVED_NOT_NUMERIC_V1",
            "REQUIRED_FOR_ECONOMIC_PROMOTION; NOT_NUMERICALLY_FROZEN",
            origin,
            "MODEL_RISK_RESERVE_NOT_ESTIMATED",
        ),
    )

    delivery_branches = _delivery_fee_branches(opportunity)
    impact_observations = _residual_impact_observations(opportunity)
    legging_scenarios = _legging_scenarios(opportunity)
    markout_observations = _adverse_selection_observations(opportunity)
    stress_windows = (
        tuple(item.window for item in impact_observations if item.window is not None)
        + tuple(item.window for item in legging_scenarios if item.window is not None)
        + tuple(item.window for item in markout_observations if item.window is not None)
    )
    joint_stress = compose_joint_stress(stress_windows)

    terminal_summary: DeliveryPricePayoffSummary | None = None
    if opportunity.terminal_distribution is not None:
        assert opportunity.contract_terms is not None
        terminal_portfolio = _terminal_portfolio(opportunity, opportunity.contract_terms)
        if opportunity.terminal_distribution.authority_scope == "OFFICIAL_EVIDENCE_BACKED":
            terminal_summary = summarize_official_delivery_terminal_payout(
                terminal_portfolio, opportunity.terminal_distribution
            )
        else:
            terminal_summary = summarize_synthetic_delivery_terminal_payout_for_test(
                terminal_portfolio, opportunity.terminal_distribution
            )
        if terminal_summary.authority_scope == "SYNTHETIC_TEST_ONLY":
            origin = S2EvidenceOrigin.SYNTHETIC_TEST_ONLY

    classification = S2ResultClassification.INCOMPLETE_REPAIRABLE
    result_without_identity = S2CostEvidenceResult(
        evaluator_version=S2_COST_EVALUATOR_VERSION,
        cost_contract_version=opportunity.cost_contract_version,
        opportunity_id=opportunity.opportunity_id,
        decision_time_utc=opportunity.decision_time_utc,
        market_truth_version=schedule.version,
        fee_version=schedule.version,
        source_session_id=identity.capture_session_id,
        verified_source_identity=identity.verified_source_identity,
        decision_prefix_sha256=identity.prefix_sha256,
        evidence_origin=origin,
        quantity_btc=opportunity.quantity_btc,
        classification=classification,
        components=components,
        delivery_fee_branches=delivery_branches,
        impact_observations=impact_observations,
        legging_scenarios=legging_scenarios,
        markout_observations=markout_observations,
        joint_stress=joint_stress,
        terminal_payout=terminal_summary,
        identity_sha256="0" * 64,
        input_source_record_ids=_input_source_record_ids(opportunity),
        input_evidence_sha256=_input_evidence_identity(opportunity),
        visible_book_execution_feasible=True,
    )
    digest = _result_identity(result_without_identity)
    return S2CostEvidenceResult(
        **{
            field: getattr(result_without_identity, field)
            for field in result_without_identity.__dataclass_fields__
            if field != "identity_sha256"
        },
        identity_sha256=digest,
    )


def compose_joint_stress(windows: tuple[S2StressWindow, ...]) -> S2JointStressResult:
    """Charge each overlapping instrument-time interval once.

    Exact duplicate source transitions are first collapsed to their largest
    component interpretation. Then each connected group of overlapping
    intervals contributes only its largest observed stress; disjoint groups
    add. This labeled stress envelope prevents nested horizons and markouts from
    charging the same move repeatedly without inventing an allocation across
    their shared path.
    """

    if type(windows) is not tuple or any(type(item) is not S2StressWindow for item in windows):
        raise TypeError("joint stress requires an immutable tuple of exact stress windows")
    if not windows:
        return S2JointStressResult(None, "NO_STRESS_EVIDENCE")
    grouped: dict[tuple[object, ...], list[S2StressWindow]] = {}
    for item in windows:
        key = (
            item.instrument_id,
            item.start_time_utc,
            item.end_time_utc,
            item.start_source_id,
            item.end_source_id,
        )
        grouped.setdefault(key, []).append(item)
    unique = tuple(
        (
            key,
            max(items, key=lambda item: (item.amount_usdc, item.scenario_id, item.kind.value)),
            tuple(sorted(item.scenario_id for item in items)),
        )
        for key, items in sorted(grouped.items(), key=lambda item: tuple(str(x) for x in item[0]))
    )
    by_instrument: dict[str, list[tuple[tuple[object, ...], S2StressWindow, tuple[str, ...]]]] = {}
    for row in unique:
        by_instrument.setdefault(row[1].instrument_id, []).append(row)
    charged_ids: list[str] = []
    deduplicated_ids: list[str] = []
    amount = _ZERO
    for rows in by_instrument.values():
        rows.sort(
            key=lambda row: (
                row[1].start_time_utc,
                row[1].end_time_utc,
                row[1].start_source_id,
                row[1].end_source_id,
                row[1].scenario_id,
            )
        )
        clusters: list[list[tuple[tuple[object, ...], S2StressWindow, tuple[str, ...]]]] = []
        cluster_end: datetime | None = None
        for row in rows:
            if cluster_end is None or row[1].start_time_utc >= cluster_end:
                clusters.append([row])
                cluster_end = row[1].end_time_utc
            else:
                clusters[-1].append(row)
                cluster_end = max(cluster_end, row[1].end_time_utc)
        for cluster in clusters:
            _key, selected, _duplicates = max(
                cluster,
                key=lambda row: (row[1].amount_usdc, row[1].scenario_id, row[1].kind.value),
            )
            amount += selected.amount_usdc
            charged_ids.append(selected.scenario_id)
            all_ids = {
                scenario_id for _key, _item, scenario_ids in cluster for scenario_id in scenario_ids
            }
            deduplicated_ids.extend(all_ids - {selected.scenario_id})
    return S2JointStressResult(
        amount,
        "AVAILABLE",
        charged_window_ids=tuple(sorted(charged_ids)),
        deduplicated_window_ids=tuple(sorted(set(deduplicated_ids))),
    )


def _validate_opportunity(
    opportunity: S2OptionOpportunity,
) -> tuple[CausalDataIdentity, S2EvidenceOrigin, list[str]]:
    errors: list[str] = []
    call_quote = opportunity.call.decision_book.quote
    put_quote = opportunity.put.decision_book.quote
    identity = call_quote.data_identity
    origin = _quote_origin(call_quote)
    try:
        _ = walk_marketable_order(call_quote, OrderSide.BUY, opportunity.quantity_btc)
        _ = walk_marketable_order(put_quote, OrderSide.BUY, opportunity.quantity_btc)
    except (ExecutionEconomicsError, TypeError, ValueError) as exc:
        errors.append(f"INVALID_MINTED_QUOTE:{type(exc).__name__}")
    if _quote_origin(put_quote) is not origin:
        errors.append("MIXED_PUBLIC_AND_SYNTHETIC_DECISION_QUOTES")
    if call_quote.data_identity != put_quote.data_identity:
        errors.append("CALL_PUT_CAUSAL_IDENTITIES_DIFFER")
    if call_quote.data_identity.observed_cutoff_utc != opportunity.decision_time_utc:
        errors.append("DECISION_PREFIX_CUTOFF_MISMATCH")
    if (
        call_quote.cutoff_utc != opportunity.decision_time_utc
        or put_quote.cutoff_utc != opportunity.decision_time_utc
    ):
        errors.append("DECISION_BOOK_CUTOFF_MISMATCH")
    if opportunity.call.expiry_utc != opportunity.put.expiry_utc:
        errors.append("CALL_PUT_EXPIRIES_DIFFER")
    if opportunity.call.strike_usdc_per_btc != opportunity.put.strike_usdc_per_btc:
        errors.append("CALL_PUT_STRIKES_DIFFER")
    if opportunity.matching_expiry_future.expiry_utc != opportunity.call.expiry_utc:
        errors.append("MATCHING_FUTURE_EXPIRY_MISMATCH")
    if opportunity.call.granularity.instrument_id != call_quote.instrument_id:
        errors.append("CALL_GRANULARITY_INSTRUMENT_MISMATCH")
    if opportunity.put.granularity.instrument_id != put_quote.instrument_id:
        errors.append("PUT_GRANULARITY_INSTRUMENT_MISMATCH")
    if call_quote.min_trade_amount_btc != opportunity.call.granularity.minimum_quantity:
        errors.append("CALL_QUOTE_MINIMUM_MISMATCH")
    if put_quote.min_trade_amount_btc != opportunity.put.granularity.minimum_quantity:
        errors.append("PUT_QUOTE_MINIMUM_MISMATCH")
    if opportunity.call.quantity_granularity == opportunity.put.quantity_granularity:
        # Different instruments require separately bound metadata even when lot sizes match.
        errors.append("CALL_PUT_GRANULARITY_BINDING_REUSED")
    if (
        opportunity.call.metadata_available_at_utc > opportunity.decision_time_utc
        or opportunity.put.metadata_available_at_utc > opportunity.decision_time_utc
    ):
        errors.append("INSTRUMENT_METADATA_NOT_CAUSALLY_AVAILABLE")
    for leg in (opportunity.call, opportunity.put):
        if leg.metadata_source_sequence > identity.arrival_sequence:
            errors.append(f"INSTRUMENT_METADATA_OUTSIDE_CAUSAL_PREFIX:{leg.instrument_id}")
    for leg in (opportunity.call, opportunity.put):
        book = leg.decision_book
        quote = book.quote
        if not book.source_integrity_valid or not book.sequence_gap_free:
            errors.append(f"BOOK_INTEGRITY_OR_GAP_FAILURE:{quote.instrument_id}")
        if quote.best_bid >= quote.best_ask:
            errors.append(f"BOOK_CROSSED_OR_LOCKED:{quote.instrument_id}")
        if not _fresh_at_decision(book, opportunity.decision_time_utc):
            errors.append(f"BOOK_STALE_OR_UNAVAILABLE:{quote.instrument_id}")
        if quote.source_kind not in {"OPTION_BOOK", "SYNTHETIC_SCENARIO"}:
            errors.append(f"BOOK_SOURCE_NOT_FULL_DEPTH:{quote.instrument_id}")
        if (
            quote.data_identity.capture_session_id != identity.capture_session_id
            or quote.data_identity.verified_source_identity != identity.verified_source_identity
        ):
            errors.append(f"BOOK_SOURCE_IDENTITY_MISMATCH:{quote.instrument_id}")
        if not _metadata_binds_quote(leg):
            errors.append(f"METADATA_IDENTITY_MISMATCH:{quote.instrument_id}")
    if (
        origin is S2EvidenceOrigin.VERIFIED_PUBLIC_REPLAY
        and opportunity.call.granularity.market_truth_version != opportunity.fee_schedule.version
    ):
        errors.append("CALL_MARKET_TRUTH_VERSION_MISMATCH")
    if (
        origin is S2EvidenceOrigin.VERIFIED_PUBLIC_REPLAY
        and opportunity.put.granularity.market_truth_version != opportunity.fee_schedule.version
    ):
        errors.append("PUT_MARKET_TRUTH_VERSION_MISMATCH")
    index = opportunity.decision_index
    if (
        index.data_identity != identity
        or index.available_at_utc > opportunity.decision_time_utc
        or index.exchange_time_utc > opportunity.decision_time_utc
        or index.source_sequence > identity.arrival_sequence
        or index.data_identity.observed_cutoff_utc < index.available_at_utc
        or opportunity.decision_time_utc - index.available_at_utc > S2_MAX_BOOK_AGE
        or opportunity.decision_time_utc - index.exchange_time_utc > S2_MAX_BOOK_AGE
        or not index.source_integrity_valid
        or not index.sequence_gap_free
        or index.synthetic_test_only != (origin is S2EvidenceOrigin.SYNTHETIC_TEST_ONLY)
    ):
        errors.append("DECISION_INDEX_INVALID_STALE_OR_UNAVAILABLE")
    for quote in (call_quote, put_quote):
        if quote.index_price != index.price_usdc_per_btc:
            errors.append("QUOTE_INDEX_VALUE_MISMATCH")
        if quote.index_record_id is not None and quote.index_record_id != index.source_record_id:
            errors.append("QUOTE_INDEX_RECORD_MISMATCH")
    future = opportunity.matching_expiry_future
    if (
        future.data_identity != identity
        or future.available_at_utc > opportunity.decision_time_utc
        or future.exchange_time_utc > opportunity.decision_time_utc
        or future.source_sequence > identity.arrival_sequence
        or future.data_identity.observed_cutoff_utc < future.available_at_utc
        or opportunity.decision_time_utc - future.available_at_utc > S2_MAX_BOOK_AGE
        or opportunity.decision_time_utc - future.exchange_time_utc > S2_MAX_BOOK_AGE
        or not future.source_integrity_valid
        or not future.sequence_gap_free
        or future.synthetic_test_only != (origin is S2EvidenceOrigin.SYNTHETIC_TEST_ONLY)
    ):
        errors.append("MATCHING_FUTURE_INVALID_STALE_OR_UNAVAILABLE")
    if opportunity.fee_schedule.version == "" or opportunity.fee_schedule.state not in {
        CostState.PUBLIC_SCENARIO,
        CostState.SYNTHETIC_SCENARIO,
    }:
        errors.append("FEE_SCHEDULE_NOT_A_VERSIONED_PUBLIC_SCENARIO")
    if (
        origin is S2EvidenceOrigin.VERIFIED_PUBLIC_REPLAY
        and opportunity.fee_schedule.state is not CostState.PUBLIC_SCENARIO
    ):
        errors.append("PUBLIC_EVIDENCE_REQUIRES_PUBLIC_FEE_SCENARIO")
    for snapshot in opportunity.stress_books:
        if snapshot.origin is not origin:
            errors.append("MIXED_STRESS_BOOK_EVIDENCE_ORIGIN")
        if (
            snapshot.quote.data_identity.capture_session_id != identity.capture_session_id
            or snapshot.quote.data_identity.verified_source_identity
            != identity.verified_source_identity
        ):
            errors.append("STRESS_BOOK_SOURCE_IDENTITY_MISMATCH")
        if snapshot.quote.instrument_id not in {
            opportunity.call.instrument_id,
            opportunity.put.instrument_id,
        }:
            errors.append(f"STRESS_BOOK_INSTRUMENT_OUT_OF_SCOPE:{snapshot.quote.instrument_id}")
        if (
            snapshot.exchange_time_utc < opportunity.decision_time_utc
            or snapshot.available_at_utc < opportunity.decision_time_utc
            or snapshot.exchange_time_utc > snapshot.available_at_utc
            or snapshot.available_at_utc > snapshot.quote.cutoff_utc
            or snapshot.available_at_utc - snapshot.exchange_time_utc > S2_MAX_BOOK_AGE
            or not snapshot.source_integrity_valid
            or not snapshot.sequence_gap_free
            or snapshot.quote.best_bid >= snapshot.quote.best_ask
        ):
            errors.append(f"STRESS_BOOK_INVALID_OR_NONCAUSAL:{snapshot.source_record_id}")
    for trade in opportunity.trades:
        trade_origin = (
            S2EvidenceOrigin.SYNTHETIC_TEST_ONLY
            if trade.synthetic_test_only
            else S2EvidenceOrigin.VERIFIED_PUBLIC_REPLAY
        )
        if trade_origin is not origin:
            errors.append("MIXED_TRADE_EVIDENCE_ORIGIN")
        if (
            trade.data_identity.capture_session_id != identity.capture_session_id
            or trade.data_identity.verified_source_identity != identity.verified_source_identity
        ):
            errors.append("TRADE_SOURCE_IDENTITY_MISMATCH")
        if trade.instrument_id not in {
            opportunity.call.instrument_id,
            opportunity.put.instrument_id,
        }:
            errors.append(f"TRADE_INSTRUMENT_OUT_OF_SCOPE:{trade.instrument_id}")
        if (
            trade.source_sequence > trade.data_identity.arrival_sequence
            or trade.available_at_utc < trade.exchange_time_utc
            or trade.available_at_utc > trade.data_identity.observed_cutoff_utc
            or trade.exchange_time_utc < opportunity.decision_time_utc
            or trade.synthetic_test_only != (origin is S2EvidenceOrigin.SYNTHETIC_TEST_ONLY)
        ):
            errors.append(f"TRADE_CAUSALITY_OR_ORIGIN_INVALID:{trade.trade_id}")
        if not trade.source_integrity_valid or not trade.sequence_gap_free:
            errors.append(f"TRADE_INTEGRITY_OR_GAP_FAILURE:{trade.trade_id}")
    if opportunity.delivery_sensitivity is not None:
        if opportunity.delivery_sensitivity.origin is not origin:
            errors.append("DELIVERY_OUTCOME_EVIDENCE_ORIGIN_MISMATCH")
        if opportunity.delivery_sensitivity.expiry_utc != opportunity.call.expiry_utc:
            errors.append("DELIVERY_OUTCOME_EXPIRY_MISMATCH")
        if opportunity.delivery_sensitivity.official_outcome is not None:
            try:
                require_official_delivery_price_outcome(
                    opportunity.delivery_sensitivity.official_outcome
                )
            except (TypeError, ValueError) as exc:
                errors.append(f"OFFICIAL_DELIVERY_OUTCOME_INVALID:{type(exc).__name__}")
    if opportunity.terminal_distribution is not None and (
        (opportunity.terminal_distribution.authority_scope == "SYNTHETIC_TEST_ONLY")
        != (origin is S2EvidenceOrigin.SYNTHETIC_TEST_ONLY)
    ):
        errors.append("TERMINAL_DISTRIBUTION_EVIDENCE_ORIGIN_MISMATCH")
    if (
        opportunity.contract_terms is not None
        and opportunity.contract_terms.truth_pack_version != opportunity.fee_schedule.version
    ):
        errors.append("TERMINAL_PAYOFF_TRUTH_VERSION_MISMATCH")
    return identity, origin, errors


def _metadata_binds_quote(leg: S2OptionLegEvidence) -> bool:
    quote = leg.decision_book.quote
    granularity = leg.granularity
    if granularity.instrument_id != quote.instrument_id:
        return False
    if granularity.minimum_quantity <= 0 or granularity.quantity_step <= 0:
        return False
    if granularity.minimum_quantity % granularity.quantity_step != 0:
        return False
    if leg.decision_book.origin is S2EvidenceOrigin.SYNTHETIC_TEST_ONLY:
        return granularity.evidence_state is GranularityEvidenceState.SYNTHETIC_SCENARIO
    return (
        granularity.evidence_state is GranularityEvidenceState.REPLAY_BOUND_INSTRUMENT_TRUTH
        and granularity.instrument_record_id == leg.metadata_record_id
        and granularity.instrument_sequence == leg.metadata_source_sequence
        and granularity.contract_size_btc_per_contract == leg.contract_size_btc_per_contract
        and granularity.observed_at_utc == leg.metadata_available_at_utc
        and quote.source_sequence >= leg.metadata_source_sequence
        and leg.metadata_source_sequence <= quote.data_identity.arrival_sequence
        and leg.metadata_available_at_utc <= quote.observed_at_utc
    )


def _fresh_at_decision(book: S2BookSnapshot, decision_time: datetime) -> bool:
    quote = book.quote
    return (
        book.exchange_time_utc <= book.available_at_utc <= decision_time
        and quote.observed_at_utc <= decision_time
        and decision_time - book.exchange_time_utc <= S2_MAX_BOOK_AGE
        and decision_time - book.available_at_utc <= S2_MAX_BOOK_AGE
    )


def _full_buy_walk(book: S2BookSnapshot, quantity: Decimal) -> MarketableFill:
    quote = book.quote
    if quote.best_bid >= quote.best_ask:
        raise _InsufficientS2Evidence(f"BOOK_CROSSED_OR_LOCKED:{quote.instrument_id}")
    if not book.source_integrity_valid or not book.sequence_gap_free:
        raise _InsufficientS2Evidence(f"BOOK_INTEGRITY_OR_GAP_FAILURE:{quote.instrument_id}")
    fill = walk_marketable_order(quote, OrderSide.BUY, quantity)
    if fill.state is not FillState.FULL_FILL:
        raise _InsufficientS2Evidence(f"INSUFFICIENT_EXECUTION_EVIDENCE:{quote.instrument_id}")
    return fill


def _delivery_fee_branches(
    opportunity: S2OptionOpportunity,
) -> tuple[S2DeliveryFeeBranchResult, ...]:
    schedule = opportunity.fee_schedule
    origin = (
        opportunity.delivery_sensitivity.origin
        if opportunity.delivery_sensitivity is not None
        else _quote_origin(opportunity.call.decision_book.quote)
    )
    daily = S2DeliveryFeeBranchResult(
        S2DeliveryFeeBranch.DAILY_EXEMPT,
        _ZERO,
        S2ComponentStatus.SCENARIO_ONLY,
        S2EvidenceTier.PUBLIC_STRESS_ONLY,
        ("fee.daily_option_delivery", f"{schedule.schedule_id}@{schedule.version}"),
        ("assumes the generic daily-options exemption controls", "not venue truth"),
        "OV1_DAILY_DELIVERY_FEE_BRANCH_V1",
        origin,
    )
    row_amount: Decimal | None = None
    row_status = S2ComponentStatus.UNAVAILABLE
    row_sources: tuple[str, ...] = (
        "fee.usdc_linear_delivery",
        f"{schedule.schedule_id}@{schedule.version}",
    )
    assumptions: tuple[str, ...] = ("USDC Linear Options row applies to the daily option",)
    if opportunity.delivery_sensitivity is not None:
        evidence = opportunity.delivery_sensitivity
        if evidence.fee_bearing_legs:
            try:
                row_amount = _row_applies_delivery_fee(opportunity, evidence)
                row_status = S2ComponentStatus.SCENARIO_ONLY
                row_sources = tuple(sorted((*row_sources, evidence.outcome_identity)))
                assumptions = (
                    *assumptions,
                    f"fee-bearing legs={','.join(evidence.fee_bearing_legs)}",
                    f"delivery scenario={evidence.scenario_id}",
                    "option value at delivery computed by the canonical BTC-USDC payoff function",
                )
            except (ValueError, ArithmeticError):
                row_amount = None
        else:
            row_sources = tuple(sorted((*row_sources, evidence.outcome_identity)))
            assumptions = (*assumptions, "fee-bearing leg set is empty; row branch unavailable")
    row = S2DeliveryFeeBranchResult(
        S2DeliveryFeeBranch.ROW_APPLIES,
        row_amount,
        row_status,
        S2EvidenceTier.PUBLIC_STRESS_ONLY
        if row_amount is not None
        else S2EvidenceTier.UNKNOWN_BLOCKING,
        row_sources,
        assumptions,
        "OV1_DAILY_DELIVERY_FEE_BRANCH_V1",
        origin,
    )
    unresolved = S2DeliveryFeeBranchResult(
        S2DeliveryFeeBranch.UNRESOLVED,
        None,
        S2ComponentStatus.UNKNOWN,
        S2EvidenceTier.UNKNOWN_BLOCKING,
        (
            "fee.daily_option_delivery",
            "fee.usdc_linear_delivery",
            f"{schedule.schedule_id}@{schedule.version}",
        ),
        (
            "historical date predates the durable research-authority boundary, "
            "or required outcome evidence is absent",
            "do not backdate current applicability to unsupported historical dates",
        ),
        "OV1_DAILY_DELIVERY_FEE_BRANCH_V1",
        origin,
    )
    authority_from = schedule.daily_delivery_research_authority_from_utc
    expiry_utc = (
        opportunity.delivery_sensitivity.expiry_utc
        if opportunity.delivery_sensitivity is not None
        else opportunity.call.expiry_utc
    )
    rule_is_supported = (
        schedule.daily_delivery_fee_resolved
        and authority_from is not None
        and opportunity.decision_time_utc >= authority_from
        and expiry_utc > authority_from
    )
    if not rule_is_supported:
        return daily, row, replace(unresolved, selected=True)

    authoritative_amount: Decimal | None = None
    authoritative_status = S2ComponentStatus.UNAVAILABLE
    authoritative_tier = S2EvidenceTier.UNKNOWN_BLOCKING
    authoritative_sources: tuple[str, ...] = (
        "fee.daily_option_delivery_current",
        "fee.usdc_linear_delivery",
        f"{schedule.schedule_id}@{schedule.version}",
    )
    authoritative_assumptions: tuple[str, ...] = (
        "the current product-specific rule applies to ITM BTC_USDC daily option legs",
        "no owner-specific delivery-fee tier or waiver is asserted",
        "no additional fee is added for the matching future generated by option settlement",
        "this research authority is date-bound and does not prove "
        "the fee's true exchange effective date",
    )
    if opportunity.delivery_sensitivity is not None and opportunity.contract_terms is not None:
        evidence = opportunity.delivery_sensitivity
        try:
            itm_legs = _delivery_itm_legs(opportunity, evidence.delivery_price)
            authoritative_amount = _delivery_fee_amount_for_legs(
                opportunity,
                evidence.delivery_price,
                itm_legs,
            )
            authoritative_status = S2ComponentStatus.SCENARIO_ONLY
            authoritative_tier = S2EvidenceTier.PUBLIC_STRESS_ONLY
            authoritative_sources = tuple(
                sorted((*authoritative_sources, evidence.outcome_identity))
            )
            authoritative_assumptions = (
                *authoritative_assumptions,
                f"ITM fee-bearing legs derived from the expiry payoff: "
                f"{','.join(itm_legs) or 'none'}",
                "published fee amount is a public schedule scenario, "
                "not an owner-effective realized fee",
                "option-value cap uses per-leg intrinsic USDC settlement value "
                "from the product expiry definition",
            )
        except (ValueError, ArithmeticError):
            authoritative_amount = None
    else:
        authoritative_assumptions = (
            *authoritative_assumptions,
            "settlement outcome or truth-pack contract terms are absent, "
            "so the amount and ITM legs are unavailable",
        )
    authoritative = S2DeliveryFeeBranchResult(
        S2DeliveryFeeBranch.AUTHORITATIVE_APPLIES,
        authoritative_amount,
        authoritative_status,
        authoritative_tier,
        authoritative_sources,
        authoritative_assumptions,
        "OV1_DAILY_DELIVERY_FEE_BRANCH_V2",
        origin,
        selected=True,
    )
    return daily, row, unresolved, authoritative


def _row_applies_delivery_fee(
    opportunity: S2OptionOpportunity,
    evidence: S2DeliveryFeeSensitivity,
) -> Decimal:
    return _delivery_fee_amount_for_legs(
        opportunity,
        evidence.delivery_price,
        evidence.fee_bearing_legs,
    )


def _delivery_itm_legs(
    opportunity: S2OptionOpportunity,
    delivery_price: Decimal,
) -> tuple[Literal["call", "put"], ...]:
    if opportunity.contract_terms is None:
        raise ValueError("authoritative delivery fee requires truth-pack payoff terms")
    terms = opportunity.contract_terms
    multiplier = terms.contract_multiplier_btc_per_contract
    if multiplier != opportunity.call.contract_size_btc_per_contract:
        raise ValueError("call contract size differs from payoff terms")
    if multiplier != opportunity.put.contract_size_btc_per_contract:
        raise ValueError("put contract size differs from payoff terms")
    contract_quantity = _decimal_divide(
        opportunity.quantity_btc,
        multiplier,
        precision=terms.decimal_precision,
    )
    itm_legs: list[Literal["call", "put"]] = []
    legs: tuple[tuple[Literal["call", "put"], S2OptionLegEvidence], ...] = (
        ("call", opportunity.call),
        ("put", opportunity.put),
    )
    for role, leg in legs:
        intrinsic = btc_usdc_option_terminal_payoff_usdc(
            role,
            delivery_price,
            leg.strike_usdc_per_btc,
            contract_quantity,
            terms,
        )
        if intrinsic > _ZERO:
            itm_legs.append(role)
    return tuple(itm_legs)


def _delivery_fee_amount_for_legs(
    opportunity: S2OptionOpportunity,
    delivery_price: Decimal,
    fee_bearing_legs: tuple[Literal["call", "put"], ...],
) -> Decimal:
    if opportunity.contract_terms is None:
        raise ValueError("delivery fee requires truth-pack payoff terms")
    terms = opportunity.contract_terms
    multiplier = terms.contract_multiplier_btc_per_contract
    if multiplier != opportunity.call.contract_size_btc_per_contract:
        raise ValueError("call contract size differs from payoff terms")
    if multiplier != opportunity.put.contract_size_btc_per_contract:
        raise ValueError("put contract size differs from payoff terms")
    contract_quantity = _decimal_divide(
        opportunity.quantity_btc,
        multiplier,
        precision=terms.decimal_precision,
    )
    with localcontext() as context:
        context.prec = terms.decimal_precision
        base_fee_per_leg = (
            opportunity.fee_schedule.delivery_rate * delivery_price * opportunity.quantity_btc
        )
        total = _ZERO
        for role in fee_bearing_legs:
            leg = opportunity.call if role == "call" else opportunity.put
            intrinsic_value = btc_usdc_option_terminal_payoff_usdc(
                role,
                delivery_price,
                leg.strike_usdc_per_btc,
                contract_quantity,
                terms,
            )
            cap = opportunity.fee_schedule.delivery_cap_fraction * intrinsic_value
            total += min(base_fee_per_leg, cap)
        return total


def _residual_impact_observations(
    opportunity: S2OptionOpportunity,
) -> tuple[S2ImpactObservation, ...]:
    trigger_trades = _eligible_stress_trigger_trades(opportunity)
    qualifying = tuple(
        sorted(
            (trade for trade in trigger_trades if trade.amount_btc >= opportunity.quantity_btc),
            key=_stress_trade_order_key,
        )
    )
    if not qualifying:
        return (
            S2ImpactObservation(
                None, S2ComponentStatus.UNAVAILABLE, None, "NO_ELIGIBLE_SIZE_MATCHED_PUBLIC_TRADE"
            ),
        )
    books = _all_books(opportunity)
    latest_book_time = _latest_stress_book_time(opportunity)
    observations: list[S2ImpactObservation] = []
    for trade in qualifying:
        pre = _latest_valid_book_before(books, trade.instrument_id, trade.exchange_time_utc)
        post = _first_valid_book_at_or_after(
            books,
            trade.instrument_id,
            trade.exchange_time_utc + S2_MAX_BOOK_AGE,
            latest_time_utc=latest_book_time,
        )
        if pre is None or post is None:
            observations.append(
                S2ImpactObservation(
                    trade.trade_id,
                    S2ComponentStatus.UNAVAILABLE,
                    None,
                    "IMPACT_REQUIRES_MATCHED_PRE_BOOK_AND_POST_100MS_BOOK",
                )
            )
            continue
        pre_fill = _walk_optional(pre, opportunity.quantity_btc)
        post_fill = _walk_optional(post, opportunity.quantity_btc)
        if pre_fill is None or post_fill is None:
            observations.append(
                S2ImpactObservation(
                    trade.trade_id,
                    S2ComponentStatus.UNAVAILABLE,
                    None,
                    "IMPACT_BOOK_DEPTH_OR_INTEGRITY_INSUFFICIENT",
                )
            )
            continue
        amount = max(_ZERO, (_vwap(post_fill) - _vwap(pre_fill)) * opportunity.quantity_btc)
        window = S2StressWindow(
            S2StressKind.RESIDUAL_IMPACT,
            f"IMPACT:{trade.trade_id}",
            trade.instrument_id,
            pre.exchange_time_utc,
            post.exchange_time_utc,
            pre.source_record_id,
            post.source_record_id,
            amount,
        )
        observations.append(
            S2ImpactObservation(trade.trade_id, S2ComponentStatus.SCENARIO_ONLY, window)
        )
    return tuple(observations)


def _legging_scenarios(opportunity: S2OptionOpportunity) -> tuple[S2LeggingScenario, ...]:
    scenarios: list[S2LeggingScenario] = []
    books = _all_books(opportunity)
    latest_legging_book_time = opportunity.decision_time_utc + max(
        delay for _horizon_id, delay in S2_LEGGING_HORIZONS
    )
    base = {"call": opportunity.call.decision_book, "put": opportunity.put.decision_book}
    base_fills = {
        "call": _walk_optional(base["call"], opportunity.quantity_btc),
        "put": _walk_optional(base["put"], opportunity.quantity_btc),
    }
    for order in (S2LegOrder.CALL_THEN_PUT, S2LegOrder.PUT_THEN_CALL):
        first, second = ("call", "put") if order is S2LegOrder.CALL_THEN_PUT else ("put", "call")
        for horizon_id, delay in S2_LEGGING_HORIZONS:
            target = opportunity.decision_time_utc + delay
            delayed = _first_valid_book_at_or_after(
                books,
                base[second].quote.instrument_id,
                target,
                latest_time_utc=latest_legging_book_time,
            )
            initial_fill = base_fills[second]
            if delayed is None or initial_fill is None or base_fills[first] is None:
                scenarios.append(
                    S2LeggingScenario(
                        order,
                        horizon_id,
                        delay,
                        S2ComponentStatus.UNAVAILABLE,
                        base[second].quote.instrument_id,
                        None if delayed is None else delayed.source_record_id,
                        None,
                        None,
                        None,
                        "SECOND_LEG_BOOK_OR_FULL_DEPTH_UNAVAILABLE",
                    )
                )
                continue
            delayed_fill = _walk_optional(delayed, opportunity.quantity_btc)
            if delayed_fill is None:
                scenarios.append(
                    S2LeggingScenario(
                        order,
                        horizon_id,
                        delay,
                        S2ComponentStatus.UNAVAILABLE,
                        base[second].quote.instrument_id,
                        delayed.source_record_id,
                        None,
                        None,
                        None,
                        "SECOND_LEG_DELAYED_DEPTH_INSUFFICIENT",
                    )
                )
                continue
            delayed_debit = _notional(delayed_fill)
            increment = max(_ZERO, delayed_debit - _notional(initial_fill))
            window = S2StressWindow(
                S2StressKind.LEGGING,
                f"LEGGING:{order.value}:{horizon_id}",
                base[second].quote.instrument_id,
                base[second].exchange_time_utc,
                delayed.exchange_time_utc,
                base[second].source_record_id,
                delayed.source_record_id,
                increment,
            )
            scenarios.append(
                S2LeggingScenario(
                    order,
                    horizon_id,
                    delay,
                    S2ComponentStatus.SCENARIO_ONLY,
                    base[second].quote.instrument_id,
                    delayed.source_record_id,
                    delayed_debit,
                    increment,
                    window,
                )
            )
    return tuple(sorted(scenarios, key=lambda item: (item.order.value, item.horizon)))


def _adverse_selection_observations(
    opportunity: S2OptionOpportunity,
) -> tuple[S2MarkoutObservation, ...]:
    trigger_trades = _eligible_stress_trigger_trades(opportunity)
    qualifying = tuple(
        sorted(
            (trade for trade in trigger_trades if trade.aggressor_side == "buy"),
            key=_stress_trade_order_key,
        )
    )
    if not qualifying:
        return tuple(
            S2MarkoutObservation(
                "NO_QUALIFYING_BUY_TRADE",
                horizon_id,
                S2ComponentStatus.UNAVAILABLE,
                None,
                None,
                None,
                None,
                "NO_BUYER_INITIATED_OPTION_TRADE",
            )
            for horizon_id, _delay in S2_ADVERSE_HORIZONS
        )
    books = _all_books(opportunity)
    latest_book_time = _latest_stress_book_time(opportunity)
    observations: list[S2MarkoutObservation] = []
    for trade in qualifying:
        baseline = _first_valid_book_at_or_after(
            books,
            trade.instrument_id,
            trade.exchange_time_utc + S2_MAX_BOOK_AGE,
            latest_time_utc=latest_book_time,
        )
        for horizon_id, delay in S2_ADVERSE_HORIZONS:
            horizon_book = _first_valid_book_at_or_after(
                books,
                trade.instrument_id,
                trade.exchange_time_utc + delay,
                latest_time_utc=latest_book_time,
            )
            if baseline is None or horizon_book is None:
                observations.append(
                    S2MarkoutObservation(
                        trade.trade_id,
                        horizon_id,
                        S2ComponentStatus.UNAVAILABLE,
                        None,
                        None if baseline is None else baseline.source_record_id,
                        None if horizon_book is None else horizon_book.source_record_id,
                        None,
                        "MARKOUT_HORIZON_BOOK_UNAVAILABLE",
                    )
                )
                continue
            if delay == S2_MAX_BOOK_AGE:
                observations.append(
                    S2MarkoutObservation(
                        trade.trade_id,
                        horizon_id,
                        S2ComponentStatus.NOT_ESTIMATED,
                        None,
                        baseline.source_record_id,
                        baseline.source_record_id,
                        None,
                        "100MS_BOOK_IS_MARKOUT_BASELINE_NOT_A_COST",
                    )
                )
                continue
            start_mid = _mid(baseline.quote)
            end_mid = _mid(horizon_book.quote)
            amount = max(_ZERO, (start_mid - end_mid) * opportunity.quantity_btc)
            window = S2StressWindow(
                S2StressKind.ADVERSE_SELECTION,
                f"MARKOUT:{trade.trade_id}:{horizon_id}",
                trade.instrument_id,
                baseline.exchange_time_utc,
                horizon_book.exchange_time_utc,
                baseline.source_record_id,
                horizon_book.source_record_id,
                amount,
            )
            observations.append(
                S2MarkoutObservation(
                    trade.trade_id,
                    horizon_id,
                    S2ComponentStatus.SCENARIO_ONLY,
                    amount,
                    baseline.source_record_id,
                    horizon_book.source_record_id,
                    window,
                )
            )
    return tuple(sorted(observations, key=lambda item: (item.trade_id, item.horizon_id)))


def _all_books(opportunity: S2OptionOpportunity) -> tuple[S2BookSnapshot, ...]:
    values = (
        opportunity.call.decision_book,
        opportunity.put.decision_book,
        *opportunity.stress_books,
    )
    by_id = {item.source_record_id: item for item in values}
    return tuple(
        sorted(
            by_id.values(),
            key=lambda item: (
                item.exchange_time_utc,
                item.quote.instrument_id,
                item.source_sequence,
                item.source_record_id,
            ),
        )
    )


def _latest_valid_book_before(
    books: tuple[S2BookSnapshot, ...], instrument_id: str, target: datetime
) -> S2BookSnapshot | None:
    candidates = tuple(
        item
        for item in books
        if item.quote.instrument_id == instrument_id
        and item.exchange_time_utc <= target
        and item.available_at_utc <= target
        and target - item.exchange_time_utc <= S2_MAX_BOOK_AGE
        and item.source_integrity_valid
        and item.sequence_gap_free
        and item.quote.best_bid < item.quote.best_ask
    )
    return max(
        candidates,
        key=lambda item: (item.exchange_time_utc, item.source_sequence, item.source_record_id),
        default=None,
    )


def _stress_trade_order_key(
    trade: S2PublicTradeEvidence,
) -> tuple[datetime, int, str, str]:
    return (
        trade.exchange_time_utc,
        trade.source_sequence,
        trade.trade_id,
        trade.source_record_id,
    )


def _eligible_stress_trigger_trades(
    opportunity: S2OptionOpportunity,
) -> tuple[S2PublicTradeEvidence, ...]:
    start = opportunity.decision_time_utc
    end = start + timedelta(seconds=S2_STRESS_TRADE_TRIGGER_WINDOW_SECONDS)
    return tuple(
        sorted(
            (trade for trade in opportunity.trades if start <= trade.exchange_time_utc < end),
            key=_stress_trade_order_key,
        )
    )


def _latest_stress_book_time(opportunity: S2OptionOpportunity) -> datetime:
    return (
        opportunity.decision_time_utc
        + timedelta(seconds=S2_STRESS_TRADE_TRIGGER_WINDOW_SECONDS)
        + max(delay for _horizon_id, delay in S2_ADVERSE_HORIZONS)
    )


def _first_valid_book_at_or_after(
    books: tuple[S2BookSnapshot, ...],
    instrument_id: str,
    target: datetime,
    *,
    latest_time_utc: datetime,
) -> S2BookSnapshot | None:
    candidates = tuple(
        item
        for item in books
        if item.quote.instrument_id == instrument_id
        and target <= item.exchange_time_utc
        and item.exchange_time_utc <= latest_time_utc
        and item.available_at_utc <= latest_time_utc
        and item.available_at_utc >= item.exchange_time_utc
        and item.available_at_utc - item.exchange_time_utc <= S2_MAX_BOOK_AGE
        and item.quote.cutoff_utc >= item.available_at_utc
        and item.source_integrity_valid
        and item.sequence_gap_free
        and item.quote.best_bid < item.quote.best_ask
    )
    return min(
        candidates,
        key=lambda item: (item.exchange_time_utc, item.source_sequence, item.source_record_id),
        default=None,
    )


def _walk_optional(book: S2BookSnapshot, quantity: Decimal) -> MarketableFill | None:
    if (
        not book.source_integrity_valid
        or not book.sequence_gap_free
        or book.quote.best_bid >= book.quote.best_ask
    ):
        return None
    try:
        fill = walk_marketable_order(book.quote, OrderSide.BUY, quantity)
    except (ExecutionEconomicsError, TypeError, ValueError):
        return None
    return fill if fill.state is FillState.FULL_FILL else None


def _terminal_portfolio(
    opportunity: S2OptionOpportunity,
    terms: BtcUsdcOptionContractTerms,
) -> BtcUsdcTerminalPortfolio:
    if type(terms) is not BtcUsdcOptionContractTerms:
        raise TypeError("S2 terminal payout requires exact truth-pack-issued BTC-USDC terms")
    with localcontext() as context:
        context.prec = terms.decimal_precision
        quantity_contracts = opportunity.quantity_btc / terms.contract_multiplier_btc_per_contract
    legs = (
        BtcUsdcOptionLeg(
            "call",
            opportunity.call.strike_usdc_per_btc,
            quantity_contracts,
            opportunity.call.expiry_utc,
            terms,
        ),
        BtcUsdcOptionLeg(
            "put",
            opportunity.put.strike_usdc_per_btc,
            quantity_contracts,
            opportunity.put.expiry_utc,
            terms,
        ),
    )
    return BtcUsdcTerminalPortfolio(legs, opportunity.call.expiry_utc, terms)


def _incomplete_result(
    opportunity: S2OptionOpportunity,
    identity: CausalDataIdentity,
    origin: S2EvidenceOrigin,
    reasons: tuple[str, ...],
) -> S2CostEvidenceResult:
    source = (
        opportunity.call.decision_book.source_record_id,
        opportunity.put.decision_book.source_record_id,
    )
    component = _component(
        "entry_debit",
        None,
        S2ComponentStatus.UNAVAILABLE,
        S2EvidenceTier.UNKNOWN_BLOCKING,
        S2AccountingRole.ADDITIVE_SCENARIO,
        source,
        "OV1_MARKETABLE_VISIBLE_DEPTH_WALK_V1",
        ";".join(reasons),
        origin,
        reasons[0] if reasons else "INPUT_VALIDATION_FAILED",
    )
    return _empty_result(
        opportunity, identity, origin, component, S2ResultClassification.INCOMPLETE_REPAIRABLE
    )


def _insufficient_result(
    opportunity: S2OptionOpportunity,
    identity: CausalDataIdentity,
    origin: S2EvidenceOrigin,
    reason: str,
) -> S2CostEvidenceResult:
    component = _component(
        "entry_debit",
        None,
        S2ComponentStatus.UNAVAILABLE,
        S2EvidenceTier.UNKNOWN_BLOCKING,
        S2AccountingRole.ADDITIVE_SCENARIO,
        (
            opportunity.call.decision_book.source_record_id,
            opportunity.put.decision_book.source_record_id,
        ),
        "OV1_MARKETABLE_VISIBLE_DEPTH_WALK_V1",
        "INSUFFICIENT_EXECUTION_EVIDENCE",
        origin,
        reason,
    )
    return _empty_result(
        opportunity,
        identity,
        origin,
        component,
        S2ResultClassification.INSUFFICIENT_EXECUTION_EVIDENCE,
    )


def _empty_result(
    opportunity: S2OptionOpportunity,
    identity: CausalDataIdentity,
    origin: S2EvidenceOrigin,
    entry_component: S2CostEvidenceComponent,
    classification: S2ResultClassification,
) -> S2CostEvidenceResult:
    schedule = opportunity.fee_schedule
    fallback_identity = identity
    components = (
        entry_component,
        _component(
            "trading_fee",
            None,
            S2ComponentStatus.UNKNOWN,
            S2EvidenceTier.UNKNOWN_BLOCKING,
            S2AccountingRole.ADDITIVE_SCENARIO,
            (schedule.schedule_id, schedule.version),
            "OV1_PUBLIC_STANDARD_TAKER_FEE_SCENARIO_V1",
            "NOT_EVALUATED",
            origin,
            "ENTRY_EVIDENCE_INCOMPLETE",
        ),
    )
    result = S2CostEvidenceResult(
        evaluator_version=S2_COST_EVALUATOR_VERSION,
        cost_contract_version=opportunity.cost_contract_version,
        opportunity_id=opportunity.opportunity_id,
        decision_time_utc=opportunity.decision_time_utc,
        market_truth_version=schedule.version,
        fee_version=schedule.version,
        source_session_id=fallback_identity.capture_session_id,
        verified_source_identity=fallback_identity.verified_source_identity,
        decision_prefix_sha256=fallback_identity.prefix_sha256,
        evidence_origin=origin,
        quantity_btc=opportunity.quantity_btc,
        classification=classification,
        components=components,
        delivery_fee_branches=_delivery_fee_branches(opportunity),
        impact_observations=(),
        legging_scenarios=(),
        markout_observations=(),
        joint_stress=S2JointStressResult(None, "NO_STRESS_EVIDENCE"),
        terminal_payout=None,
        identity_sha256="0" * 64,
        input_source_record_ids=_input_source_record_ids(opportunity),
        input_evidence_sha256=_input_evidence_identity(opportunity),
        visible_book_execution_feasible=(
            False
            if classification is S2ResultClassification.INSUFFICIENT_EXECUTION_EVIDENCE
            else None
        ),
    )
    return S2CostEvidenceResult(
        **{
            field: getattr(result, field)
            for field in result.__dataclass_fields__
            if field != "identity_sha256"
        },
        identity_sha256=_result_identity(result),
    )


def _component(
    name: str,
    amount: Decimal | None,
    status: S2ComponentStatus,
    tier: S2EvidenceTier,
    role: S2AccountingRole,
    source_ids: tuple[str, ...],
    method: str,
    applicability: str,
    origin: S2EvidenceOrigin,
    reason: str | None = None,
) -> S2CostEvidenceComponent:
    return S2CostEvidenceComponent(
        name,
        amount,
        "USDC",
        status,
        tier,
        role,
        tuple(sorted(set(source_ids))),
        method,
        applicability,
        origin,
        reason,
    )


def _quote_origin(quote: ExecutionQuote) -> S2EvidenceOrigin:
    if type(quote) is not ExecutionQuote:
        raise TypeError("S2 evidence requires an exact minted execution quote")
    if quote.source_kind == "SYNTHETIC_SCENARIO":
        return S2EvidenceOrigin.SYNTHETIC_TEST_ONLY
    if quote.source_kind == "OPTION_BOOK":
        return S2EvidenceOrigin.VERIFIED_PUBLIC_REPLAY
    raise ValueError("S2 marketable visible-depth mode requires a full public book")


def _is_synthetic_granularity(granularity: InstrumentQuantityGranularity) -> bool:
    return granularity.evidence_state is GranularityEvidenceState.SYNTHETIC_SCENARIO


def _notional(fill: MarketableFill) -> Decimal:
    if fill.state is not FillState.FULL_FILL or fill.vwap_usdc_per_btc is None:
        raise _InsufficientS2Evidence("FULL_FILL_REQUIRED_FOR_ENTRY_DEBIT")
    return fill.vwap_usdc_per_btc * fill.filled_quantity_btc


def _vwap(fill: MarketableFill) -> Decimal:
    if fill.vwap_usdc_per_btc is None or fill.state is not FillState.FULL_FILL:
        raise _InsufficientS2Evidence("FULL_FILL_REQUIRED_FOR_STRESS_WALK")
    return fill.vwap_usdc_per_btc


def _mid(quote: ExecutionQuote) -> Decimal:
    return (quote.best_bid + quote.best_ask) / Decimal(2)


def _sum_required(values: tuple[Decimal | None, ...]) -> Decimal:
    if any(value is None for value in values):
        raise ValueError("required deterministic diagnostic amount is missing")
    return sum((value for value in values if value is not None), _ZERO)


def _result_identity(result: S2CostEvidenceResult) -> str:
    payload = {
        "evaluator_version": result.evaluator_version,
        "contract_version": result.cost_contract_version,
        "opportunity_id": result.opportunity_id,
        "decision_time": result.decision_time_utc.isoformat(),
        "market_truth_version": result.market_truth_version,
        "fee_version": result.fee_version,
        "source_session": result.source_session_id,
        "verified_source_identity": result.verified_source_identity,
        "decision_prefix_sha256": result.decision_prefix_sha256,
        "origin": result.evidence_origin.value,
        "quantity_btc": str(result.quantity_btc),
        "classification": result.classification.value,
        "input_source_record_ids": result.input_source_record_ids,
        "input_evidence_sha256": result.input_evidence_sha256,
        "visible_book_execution_feasible": result.visible_book_execution_feasible,
        "components": [
            {
                "name": item.name,
                "amount": None if item.amount is None else str(item.amount),
                "status": item.status.value,
                "tier": item.evidence_tier.value,
                "role": item.accounting_role.value,
                "sources": item.source_ids,
                "method": item.method_version,
                "applicability": item.applicability_status,
                "origin": item.origin.value,
                "failure": item.failure_reason,
            }
            for item in result.components
        ],
        "delivery_fee_branches": [
            {
                "branch": item.branch.value,
                "amount": None if item.amount_usdc is None else str(item.amount_usdc),
                "status": item.status.value,
                "tier": item.evidence_tier.value,
                "sources": item.source_ids,
                "assumptions": item.scenario_assumptions,
                "method": item.method_version,
                "selected": item.selected,
            }
            for item in result.delivery_fee_branches
        ],
        "impact": [
            (item.trade_id, item.status.value, _window_identity(item.window), item.failure_reason)
            for item in result.impact_observations
        ],
        "legging": [
            (
                item.order.value,
                item.horizon_id,
                item.status.value,
                None if item.incremental_stress_usdc is None else str(item.incremental_stress_usdc),
                _window_identity(item.window),
                item.failure_reason,
            )
            for item in result.legging_scenarios
        ],
        "markout": [
            (
                item.trade_id,
                item.horizon_id,
                item.status.value,
                None if item.amount_usdc is None else str(item.amount_usdc),
                _window_identity(item.window),
                item.failure_reason,
                item.baseline_book_id,
                item.horizon_book_id,
            )
            for item in result.markout_observations
        ],
        "joint_stress": {
            "amount": None
            if result.joint_stress.amount_usdc is None
            else str(result.joint_stress.amount_usdc),
            "status": result.joint_stress.status,
            "charged": result.joint_stress.charged_window_ids,
            "deduplicated": result.joint_stress.deduplicated_window_ids,
            "label": result.joint_stress.result_label,
        },
        "terminal_payout": None
        if result.terminal_payout is None
        else {
            "expected": str(result.terminal_payout.expected_physical_terminal_payout_usdc),
            "scenario_payouts": tuple(
                str(item) for item in result.terminal_payout.scenario_terminal_payouts_usdc
            ),
            "probabilities": tuple(
                str(item) for item in result.terminal_payout.scenario_probabilities
            ),
            "expiry": result.terminal_payout.target_expiry_utc.isoformat(),
            "pstar_model": result.terminal_payout.pstar_model_id,
            "payoff_model": result.terminal_payout.payoff_model_id,
            "authority_scope": result.terminal_payout.authority_scope,
        },
    }
    body = json.dumps(
        payload, ensure_ascii=True, allow_nan=False, sort_keys=True, separators=(",", ":")
    )
    return hashlib.sha256(body.encode("utf-8")).hexdigest()


def _window_identity(window: S2StressWindow | None) -> tuple[str, ...] | None:
    if window is None:
        return None
    return (
        window.kind.value,
        window.scenario_id,
        window.instrument_id,
        window.start_time_utc.isoformat(),
        window.end_time_utc.isoformat(),
        window.start_source_id,
        window.end_source_id,
        str(window.amount_usdc),
        window.evidence_tier.value,
    )


def _input_source_record_ids(opportunity: S2OptionOpportunity) -> tuple[str, ...]:
    identifiers = {
        opportunity.call.metadata_record_id,
        opportunity.put.metadata_record_id,
        opportunity.call.decision_book.source_record_id,
        opportunity.put.decision_book.source_record_id,
        opportunity.decision_index.source_record_id,
        opportunity.matching_expiry_future.source_record_id,
        *(book.source_record_id for book in opportunity.stress_books),
        *(trade.source_record_id for trade in opportunity.trades),
    }
    if opportunity.terminal_distribution is not None:
        identifiers.add(opportunity.terminal_distribution.decision_reference_source_record_id)
    return tuple(sorted(identifiers))


def _input_evidence_identity(opportunity: S2OptionOpportunity) -> str:
    def identity_payload(identity: CausalDataIdentity) -> tuple[object, ...]:
        return (
            identity.capture_session_id,
            identity.verified_source_identity,
            identity.prefix_sha256,
            identity.arrival_sequence,
            identity.observed_cutoff_utc.isoformat(),
            identity.cutoff_basis,
        )

    def book_payload(book: S2BookSnapshot) -> tuple[object, ...]:
        quote = book.quote
        return (
            quote.instrument_id,
            quote.source_record_id,
            quote.source_sequence,
            quote.source_kind,
            quote.observed_at_utc.isoformat(),
            quote.cutoff_utc.isoformat(),
            book.exchange_time_utc.isoformat(),
            str(quote.best_bid),
            str(quote.best_ask),
            tuple((str(level.price), str(level.amount)) for level in quote.bid_levels),
            tuple((str(level.price), str(level.amount)) for level in quote.ask_levels),
            None if quote.min_trade_amount_btc is None else str(quote.min_trade_amount_btc),
            None if quote.index_price is None else str(quote.index_price),
            quote.index_record_id,
            identity_payload(quote.data_identity),
            book.source_integrity_valid,
            book.sequence_gap_free,
            book.source_record_sha256,
        )

    def leg_payload(leg: S2OptionLegEvidence) -> tuple[object, ...]:
        return (
            leg.option_type,
            leg.expiry_utc.isoformat(),
            str(leg.strike_usdc_per_btc),
            str(leg.contract_size_btc_per_contract),
            leg.quantity_granularity.identity,
            leg.metadata_record_id,
            leg.metadata_available_at_utc.isoformat(),
            leg.metadata_source_sequence,
            leg.metadata_source_sha256,
            book_payload(leg.decision_book),
        )

    index = opportunity.decision_index
    future = opportunity.matching_expiry_future
    schedule = opportunity.fee_schedule
    payload: dict[str, object] = {
        "opportunity_id": opportunity.opportunity_id,
        "decision_time": opportunity.decision_time_utc.isoformat(),
        "quantity_btc": str(opportunity.quantity_btc),
        "call": leg_payload(opportunity.call),
        "put": leg_payload(opportunity.put),
        "decision_index": (
            str(index.price_usdc_per_btc),
            index.source_record_id,
            index.source_sequence,
            index.exchange_time_utc.isoformat(),
            index.available_at_utc.isoformat(),
            identity_payload(index.data_identity),
            index.source_integrity_valid,
            index.sequence_gap_free,
            index.source_record_sha256,
            index.synthetic_test_only,
        ),
        "matching_future": (
            future.instrument_id,
            future.expiry_utc.isoformat(),
            str(future.best_bid_usdc_per_btc),
            str(future.best_ask_usdc_per_btc),
            str(future.selected_reference_usdc_per_btc),
            future.selection_method_id,
            future.source_record_id,
            future.source_sequence,
            future.exchange_time_utc.isoformat(),
            future.available_at_utc.isoformat(),
            identity_payload(future.data_identity),
            future.source_integrity_valid,
            future.sequence_gap_free,
            future.source_record_sha256,
            future.synthetic_test_only,
        ),
        "fee_schedule": (
            schedule.schedule_id,
            schedule.version,
            str(schedule.maker_rate),
            str(schedule.taker_rate),
            str(schedule.option_premium_cap_fraction),
            str(schedule.delivery_rate),
            str(schedule.delivery_cap_fraction),
            schedule.state.value,
            schedule.fact_ids,
            schedule.daily_delivery_fee_resolved,
            None
            if schedule.daily_delivery_research_authority_from_utc is None
            else schedule.daily_delivery_research_authority_from_utc.isoformat(),
            None
            if schedule.effective_from_utc is None
            else schedule.effective_from_utc.isoformat(),
            None if schedule.effective_to_utc is None else schedule.effective_to_utc.isoformat(),
            schedule.retrieved_at_utc.isoformat(),
            schedule.effectivity_state,
        ),
        "stress_books": tuple(sorted(book_payload(book) for book in opportunity.stress_books)),
        "trades": tuple(
            sorted(
                (
                    trade.trade_id,
                    trade.instrument_id,
                    trade.aggressor_side,
                    str(trade.price_usdc_per_btc),
                    str(trade.amount_btc),
                    trade.source_record_id,
                    trade.source_sequence,
                    trade.exchange_time_utc.isoformat(),
                    trade.available_at_utc.isoformat(),
                    identity_payload(trade.data_identity),
                    trade.source_integrity_valid,
                    trade.sequence_gap_free,
                    trade.source_record_sha256,
                    trade.synthetic_test_only,
                )
                for trade in opportunity.trades
            )
        ),
        "cost_contract_version": opportunity.cost_contract_version,
    }
    if opportunity.delivery_sensitivity is not None:
        evidence = opportunity.delivery_sensitivity
        if evidence.official_outcome is not None:
            official = evidence.official_outcome
            outcome: tuple[object, ...] = (
                "OFFICIAL",
                official.outcome_identity,
                official.response_sha256,
                official.receipt_sha256,
                official.authority_decision_sha256,
                official.expiry_utc.isoformat(),
                str(official.delivery_price),
                official.availability_time_utc.isoformat(),
            )
        else:
            assert evidence.synthetic_outcome is not None
            outcome = (
                "SYNTHETIC_TEST_ONLY",
                evidence.synthetic_outcome.scenario_id,
                evidence.synthetic_outcome.expiry_utc.isoformat(),
                str(evidence.synthetic_outcome.delivery_price_usdc_per_btc),
                evidence.synthetic_outcome.available_at_utc.isoformat(),
            )
        payload["delivery_sensitivity"] = (
            evidence.scenario_id,
            evidence.fee_bearing_legs,
            outcome,
        )
    if opportunity.contract_terms is not None:
        terms = opportunity.contract_terms
        payload["contract_terms"] = (
            terms.model_id,
            terms.truth_pack_version,
            terms.truth_pack_sha256,
            str(terms.contract_multiplier_btc_per_contract),
            terms.price_unit,
            terms.quantity_unit,
            terms.payout_currency,
            terms.settlement_treatment,
            terms.decimal_precision,
            terms.decimal_rounding,
        )
    if opportunity.terminal_distribution is not None:
        distribution = opportunity.terminal_distribution
        payload["terminal_distribution"] = tuple(
            (name, _canonical_identity_value(getattr(distribution, name)))
            for name in distribution.__dataclass_fields__
        )
    body = json.dumps(
        payload, ensure_ascii=True, allow_nan=False, sort_keys=True, separators=(",", ":")
    )
    return hashlib.sha256(body.encode("utf-8")).hexdigest()


def _canonical_identity_value(value: object) -> object:
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, StrEnum):
        return value.value
    if type(value) is tuple:
        return tuple(_canonical_identity_value(item) for item in value)
    if type(value) in {str, int, bool} or value is None:
        return value
    if hasattr(value, "isoformat"):
        return value.isoformat()
    raise TypeError(f"input identity cannot encode {type(value).__name__}")


def _fraction_to_decimal(value: Fraction) -> Decimal:
    if value < 0:
        raise ValueError("common quantity must be positive")
    denominator = value.denominator
    twos = 0
    fives = 0
    while denominator % 2 == 0:
        denominator //= 2
        twos += 1
    while denominator % 5 == 0:
        denominator //= 5
        fives += 1
    if denominator != 1:
        raise ValueError("quantity increments do not have a finite common Decimal representation")
    scale = max(twos, fives)
    coefficient = value.numerator * (2 ** (scale - twos)) * (5 ** (scale - fives))
    digits = tuple(int(item) for item in str(coefficient))
    return Decimal((0, digits, -scale))


def _decimal_divide(numerator: Decimal, denominator: Decimal, *, precision: int) -> Decimal:
    with localcontext() as context:
        context.prec = precision
        return numerator / denominator


def _require_identity(value: object) -> None:
    if type(value) is not CausalDataIdentity:
        raise TypeError("S2 evidence requires an exact CausalDataIdentity")
    if (
        not value.capture_session_id
        or not value.verified_source_identity
        or not _is_sha256(value.prefix_sha256)
        or type(value.arrival_sequence) is not int
        or value.arrival_sequence < 1
    ):
        raise ValueError("S2 causal source identity is malformed")
    _require_utc(value.observed_cutoff_utc, "causal source cutoff")


def _require_source_record(record_id: str, sequence: int) -> None:
    if type(record_id) is not str or not record_id:
        raise ValueError("source record identity is required")
    if type(sequence) is not int or sequence < 1:
        raise ValueError("source record sequence must be positive")


def _require_utc(value: datetime, label: str) -> None:
    if type(value) is not datetime or value.tzinfo is None or value.utcoffset() != timedelta(0):
        raise ValueError(f"{label} must be UTC-aware")


def _require_positive_decimal(value: Decimal, label: str) -> None:
    if type(value) is not Decimal or not value.is_finite() or value <= 0:
        raise ValueError(f"{label} must be a finite positive Decimal")


def _validate_optional_sha256(value: str | None, label: str) -> None:
    if value is not None and not _is_sha256(value):
        raise ValueError(f"{label} must be a lowercase SHA-256")


def _validate_evidence_source_hash(
    synthetic_test_only: bool, source_hash: str | None, label: str
) -> None:
    if type(synthetic_test_only) is not bool:
        raise ValueError(f"{label} synthetic marker must be an exact boolean")
    if synthetic_test_only and source_hash is not None:
        raise ValueError(f"synthetic {label} cannot claim a public source hash")
    if not synthetic_test_only and source_hash is None:
        raise ValueError(f"public {label} requires a source-record SHA-256")


def _is_sha256(value: object) -> bool:
    return type(value) is str and len(value) == 64 and all(char in _SHA256_CHARS for char in value)


class _InsufficientS2Evidence(ValueError):
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason
