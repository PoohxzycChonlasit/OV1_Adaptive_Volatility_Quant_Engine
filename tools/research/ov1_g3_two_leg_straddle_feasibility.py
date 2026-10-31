"""Independent symbolic Decimal arithmetic for a two-leg BTC_USDC long straddle.

This research-only model has no exchange, account, wallet, order, or paper-runtime integration.
Its ask inputs are scenario values unless separately admitted evidence is supplied by a future
authorized experiment. It never converts USDT to USDC.
"""

from __future__ import annotations

import argparse
import json
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal, ROUND_CEILING, ROUND_FLOOR
from pathlib import Path
from typing import Any, Literal, NoReturn

from ov1.execution.economics import (
    ExecutionEconomicsError,
    FillState,
    MarketableFill,
    OrderSide,
    resolve_option_quote,
    walk_marketable_order,
)
from ov1.market.data import (
    NormalizedCaptureEvent,
    NormalizedFuturePerpState,
    NormalizedIndexPrice,
    NormalizedInstrument,
    NormalizedInstrumentState,
    NormalizedMarketRecord,
    NormalizedOptionBook,
)
from ov1.market.normalize import (
    AuthoritativeCausalView,
    ReplayCursorValidationError,
    VerifiedReplaySession,
)
from ov1.quant.contracts import CausalDataIdentity, causal_identity, require_causal_view
from ov1.research.models import EvidenceProvenance
from ov1.research.trust import ExecutionTrustDomain

D = Decimal

SCENARIO_NAV_USDC = D("100")
RISK_FRACTION = D("0.05")
MINIMUM_LEG_QUANTITY_CONTRACTS = D("0.01")
BTC_CONTRACT_MULTIPLIER = D("1")
BTC_TICK_USDC_PER_BTC = D("5")
MANDATORY_ADVERSE_TICKS_PER_LEG = 1
SHARED_ILLUSTRATIVE_RESERVE_USDC = D("0.50")
STANDARD_OPTIONS_TAKER_FEE_RATE = D("0.0003")
OPTIONS_PREMIUM_FEE_CAP = D("0.125")
BTC_FIVE_USDC_TICK_PRICE_CEILING = D("1000")


@dataclass(frozen=True, slots=True)
class LegCost:
    hypothetical_ask_usdc_per_btc: Decimal
    execution_price_usdc_per_btc: Decimal
    quantity_contracts: Decimal
    premium_debit_usdc: Decimal
    entry_fee_upper_bound_usdc: Decimal
    total_paid_debit_usdc: Decimal
    fee_basis: str


@dataclass(frozen=True, slots=True)
class StraddleCost:
    scenario_nav_usdc: Decimal
    risk_fraction: Decimal
    risk_budget_usdc: Decimal
    account_currency: str
    actual_current_usdc_nav: Decimal | None
    call: LegCost
    put: LegCost
    shared_risk_reserve_usdc: Decimal
    combined_premium_debit_usdc: Decimal
    combined_entry_fee_upper_bound_usdc: Decimal
    combined_worst_case_paid_loss_usdc: Decimal
    combined_risk_load_usdc: Decimal
    cash_after_entry_usdc: Decimal
    call_individually_affordable: bool
    put_individually_affordable: bool
    combined_risk_feasible: bool
    combined_cash_feasible: bool
    symbolic_straddle_feasible: bool
    market_input_gate_reasons: tuple[str, ...]
    market_input_gates_passed: bool
    accepted_economic_evidence: bool = False


class G3ObservationAdmissionError(ValueError):
    """A synthetic observation failed one of the fail-closed G3 input contracts."""

    def __init__(self, reason_code: str, message: str) -> None:
        super().__init__(f"{reason_code}: {message}")
        self.reason_code = reason_code


@dataclass(frozen=True, slots=True)
class G3SourceTimestamps:
    """Preserved venue and local timing for one admitted synthetic input record."""

    record_id: str
    instrument_id: str | None
    venue_time_utc: datetime | None
    received_time_utc: datetime
    ingested_time_utc: datetime
    available_to_strategy_time_utc: datetime


@dataclass(frozen=True, slots=True)
class G3ObservationAssessment:
    """Synthetic-only structural assessment plus the existing Decimal risk result."""

    observation_technically_admitted: bool
    accepted_economic_evidence: bool
    evidence_provenance: EvidenceProvenance
    source_rights_status: Literal["NOT_APPLICABLE_SYNTHETIC_TEST_ONLY"]
    causal_identity: CausalDataIdentity
    decision_cutoff_utc: datetime
    source_timestamps: tuple[G3SourceTimestamps, ...]
    call_fill: MarketableFill
    put_fill: MarketableFill
    cost: StraddleCost


def _require_decimal(name: str, value: Decimal, *, positive: bool = False) -> None:
    if type(value) is not Decimal or not value.is_finite():
        raise TypeError(f"{name} must be a finite Decimal")
    if value < 0 or (positive and value == 0):
        qualifier = "positive" if positive else "nonnegative"
        raise ValueError(f"{name} must be {qualifier}")


def _require_flag(name: str, value: bool) -> None:
    if type(value) is not bool:
        raise TypeError(f"{name} must be a bool")


def _require_tick_aligned(name: str, price: Decimal, tick: Decimal) -> None:
    if price % tick != 0:
        raise ValueError(f"{name} must align to the configured price tick")


def _leg_entry_fee_upper_bound(
    *,
    quantity_contracts: Decimal,
    execution_price_usdc_per_btc: Decimal,
    index_usdc_per_btc: Decimal | None,
) -> tuple[Decimal, str]:
    quantity_btc = quantity_contracts * BTC_CONTRACT_MULTIPLIER
    if index_usdc_per_btc is None:
        per_btc_fee = OPTIONS_PREMIUM_FEE_CAP * execution_price_usdc_per_btc
        basis = "CONSERVATIVE_PREMIUM_CAP_UPPER_BOUND_INDEX_UNKNOWN"
    else:
        _require_decimal("index_usdc_per_btc", index_usdc_per_btc, positive=True)
        per_btc_fee = min(
            STANDARD_OPTIONS_TAKER_FEE_RATE * index_usdc_per_btc,
            OPTIONS_PREMIUM_FEE_CAP * execution_price_usdc_per_btc,
        )
        basis = "STANDARD_TAKER_RATE_AND_PREMIUM_CAP"
    return quantity_btc * per_btc_fee, basis


def _market_input_gate_reasons(
    *,
    account_currency: str,
    actual_current_usdc_nav: Decimal | None,
    observed_quotes_available: bool,
    liquidity_inputs_available: bool,
    execution_inputs_available: bool,
) -> tuple[str, ...]:
    reasons: list[str] = []
    if account_currency != "USDC":
        reasons.append("ACCOUNT_CURRENCY_NOT_USDC")
    if actual_current_usdc_nav is None:
        reasons.append("ACTUAL_USDC_NAV_UNKNOWN")
    if not observed_quotes_available:
        reasons.append("OBSERVED_QUOTES_UNAVAILABLE")
    if not liquidity_inputs_available:
        reasons.append("LIQUIDITY_INPUTS_UNAVAILABLE")
    if not execution_inputs_available:
        reasons.append("EXECUTION_INPUTS_UNAVAILABLE")
    # The Decimal calculator has no source-rights authority and cannot admit observations.
    reasons.append("G3_OBSERVATION_ADMISSION_REQUIRED")
    return tuple(reasons)


def calculate_straddle_cost(
    *,
    call_ask_usdc_per_btc: Decimal,
    put_ask_usdc_per_btc: Decimal,
    extra_slippage_ticks_per_leg: int = 0,
    shared_risk_reserve_usdc: Decimal = SHARED_ILLUSTRATIVE_RESERVE_USDC,
    scenario_nav_usdc: Decimal = SCENARIO_NAV_USDC,
    risk_fraction: Decimal = RISK_FRACTION,
    call_quantity_contracts: Decimal = MINIMUM_LEG_QUANTITY_CONTRACTS,
    put_quantity_contracts: Decimal = MINIMUM_LEG_QUANTITY_CONTRACTS,
    price_tick_usdc_per_btc: Decimal = BTC_TICK_USDC_PER_BTC,
    index_usdc_per_btc: Decimal | None = None,
    account_currency: str = "USDC",
    actual_current_usdc_nav: Decimal | None = None,
    observed_quotes_available: bool = False,
    liquidity_inputs_available: bool = False,
    execution_inputs_available: bool = False,
) -> StraddleCost:
    """Evaluate two equal-size long legs against one shared NAV risk budget.

    Each ask receives one mandatory adverse tick plus the requested additional ticks. If no
    index is supplied, each leg's entry-fee upper bound is its own 12.5% premium cap. The
    illustrative reserve is added once to combined paid loss, not once per leg.
    """

    _require_decimal("call_ask_usdc_per_btc", call_ask_usdc_per_btc, positive=True)
    _require_decimal("put_ask_usdc_per_btc", put_ask_usdc_per_btc, positive=True)
    _require_decimal("shared_risk_reserve_usdc", shared_risk_reserve_usdc)
    _require_decimal("scenario_nav_usdc", scenario_nav_usdc, positive=True)
    _require_decimal("risk_fraction", risk_fraction, positive=True)
    _require_decimal("call_quantity_contracts", call_quantity_contracts, positive=True)
    _require_decimal("put_quantity_contracts", put_quantity_contracts, positive=True)
    _require_decimal("price_tick_usdc_per_btc", price_tick_usdc_per_btc, positive=True)
    if actual_current_usdc_nav is not None:
        _require_decimal("actual_current_usdc_nav", actual_current_usdc_nav, positive=True)
    if risk_fraction > 1:
        raise ValueError("risk_fraction must not exceed one")
    if type(extra_slippage_ticks_per_leg) is not int or extra_slippage_ticks_per_leg < 0:
        raise ValueError("extra_slippage_ticks_per_leg must be a nonnegative integer")
    if not isinstance(account_currency, str):
        raise TypeError("account_currency must be a string")
    for name, value in (
        ("observed_quotes_available", observed_quotes_available),
        ("liquidity_inputs_available", liquidity_inputs_available),
        ("execution_inputs_available", execution_inputs_available),
    ):
        _require_flag(name, value)

    if price_tick_usdc_per_btc != BTC_TICK_USDC_PER_BTC:
        raise ValueError("this M04 calculator is scoped to the BTC 5 USDC tick band")
    if max(call_ask_usdc_per_btc, put_ask_usdc_per_btc) > BTC_FIVE_USDC_TICK_PRICE_CEILING:
        raise ValueError("this M04 calculator is scoped to BTC premiums at or below 1,000 USDC")

    _require_tick_aligned("call_ask_usdc_per_btc", call_ask_usdc_per_btc, price_tick_usdc_per_btc)
    _require_tick_aligned("put_ask_usdc_per_btc", put_ask_usdc_per_btc, price_tick_usdc_per_btc)
    if call_quantity_contracts < MINIMUM_LEG_QUANTITY_CONTRACTS:
        raise ValueError("call quantity is below the minimum order size")
    if put_quantity_contracts < MINIMUM_LEG_QUANTITY_CONTRACTS:
        raise ValueError("put quantity is below the minimum order size")
    if call_quantity_contracts > MINIMUM_LEG_QUANTITY_CONTRACTS:
        raise ValueError("M04 call quantity is fixed at the documented minimum")
    if put_quantity_contracts > MINIMUM_LEG_QUANTITY_CONTRACTS:
        raise ValueError("M04 put quantity is fixed at the documented minimum")
    if call_quantity_contracts != put_quantity_contracts:
        raise ValueError("M04 long straddle requires equal call and put quantities")

    adverse_ticks_per_leg = MANDATORY_ADVERSE_TICKS_PER_LEG + extra_slippage_ticks_per_leg
    adverse_price_per_leg = D(adverse_ticks_per_leg) * price_tick_usdc_per_btc
    call_execution = call_ask_usdc_per_btc + adverse_price_per_leg
    put_execution = put_ask_usdc_per_btc + adverse_price_per_leg
    if max(call_execution, put_execution) > BTC_FIVE_USDC_TICK_PRICE_CEILING:
        raise ValueError("stressed execution price exceeds the BTC 5 USDC tick band")
    _require_tick_aligned("call execution price", call_execution, price_tick_usdc_per_btc)
    _require_tick_aligned("put execution price", put_execution, price_tick_usdc_per_btc)

    def make_leg(ask: Decimal, execution: Decimal, quantity: Decimal) -> LegCost:
        quantity_btc = quantity * BTC_CONTRACT_MULTIPLIER
        premium = quantity_btc * execution
        fee, fee_basis = _leg_entry_fee_upper_bound(
            quantity_contracts=quantity,
            execution_price_usdc_per_btc=execution,
            index_usdc_per_btc=index_usdc_per_btc,
        )
        return LegCost(
            hypothetical_ask_usdc_per_btc=ask,
            execution_price_usdc_per_btc=execution,
            quantity_contracts=quantity,
            premium_debit_usdc=premium,
            entry_fee_upper_bound_usdc=fee,
            total_paid_debit_usdc=premium + fee,
            fee_basis=fee_basis,
        )

    call = make_leg(call_ask_usdc_per_btc, call_execution, call_quantity_contracts)
    put = make_leg(put_ask_usdc_per_btc, put_execution, put_quantity_contracts)
    combined_premium = call.premium_debit_usdc + put.premium_debit_usdc
    combined_fee = call.entry_fee_upper_bound_usdc + put.entry_fee_upper_bound_usdc
    combined_paid_loss = combined_premium + combined_fee
    risk_budget = scenario_nav_usdc * risk_fraction
    risk_load = combined_paid_loss + shared_risk_reserve_usdc
    total_cash_required = combined_paid_loss + shared_risk_reserve_usdc
    cash_feasible = total_cash_required <= scenario_nav_usdc
    combined_risk_feasible = risk_load <= risk_budget
    call_individually_affordable = (
        call.total_paid_debit_usdc + shared_risk_reserve_usdc <= risk_budget
        and call.total_paid_debit_usdc + shared_risk_reserve_usdc <= scenario_nav_usdc
    )
    put_individually_affordable = (
        put.total_paid_debit_usdc + shared_risk_reserve_usdc <= risk_budget
        and put.total_paid_debit_usdc + shared_risk_reserve_usdc <= scenario_nav_usdc
    )
    gate_reasons = _market_input_gate_reasons(
        account_currency=account_currency,
        actual_current_usdc_nav=actual_current_usdc_nav,
        observed_quotes_available=observed_quotes_available,
        liquidity_inputs_available=liquidity_inputs_available,
        execution_inputs_available=execution_inputs_available,
    )
    return StraddleCost(
        scenario_nav_usdc=scenario_nav_usdc,
        risk_fraction=risk_fraction,
        risk_budget_usdc=risk_budget,
        account_currency=account_currency,
        actual_current_usdc_nav=actual_current_usdc_nav,
        call=call,
        put=put,
        shared_risk_reserve_usdc=shared_risk_reserve_usdc,
        combined_premium_debit_usdc=combined_premium,
        combined_entry_fee_upper_bound_usdc=combined_fee,
        combined_worst_case_paid_loss_usdc=combined_paid_loss,
        combined_risk_load_usdc=risk_load,
        cash_after_entry_usdc=scenario_nav_usdc - combined_paid_loss,
        call_individually_affordable=call_individually_affordable,
        put_individually_affordable=put_individually_affordable,
        combined_risk_feasible=combined_risk_feasible,
        combined_cash_feasible=cash_feasible,
        symbolic_straddle_feasible=combined_risk_feasible and cash_feasible,
        market_input_gate_reasons=gate_reasons,
        market_input_gates_passed=not gate_reasons,
        accepted_economic_evidence=False,
    )


def _reject_observation(reason_code: str, message: str) -> NoReturn:
    raise G3ObservationAdmissionError(reason_code, message)


def _record_order(record: NormalizedMarketRecord) -> tuple[int, int]:
    return record.raw_record_sequence, record.item_index


def _latest_record(
    records: tuple[NormalizedMarketRecord, ...] | list[NormalizedMarketRecord],
    predicate: Any,
    *,
    reason_code: str,
    label: str,
) -> NormalizedMarketRecord:
    matches = [record for record in records if predicate(record)]
    if not matches:
        _reject_observation(reason_code, f"missing {label}")
    return max(matches, key=_record_order)


def _validate_record_timing(
    record: NormalizedMarketRecord,
    *,
    decision_cutoff_utc: datetime,
    require_exchange_time: bool,
    enforce_freshness: bool,
) -> None:
    received = record.received_time
    ingested = record.ingested_time
    available = record.available_to_strategy_time
    if not received <= ingested <= available:
        _reject_observation(
            "INVALID_LOCAL_RECEIVE_ORDER",
            f"record {record.record_id} violates receive/ingest/availability order",
        )
    if available > decision_cutoff_utc:
        _reject_observation(
            "LATE_ARRIVING_OBSERVATION",
            f"record {record.record_id} became available after the preregistered cutoff",
        )
    for name, timestamp in (
        ("exchange", record.exchange_time),
        ("event", record.event_time),
        ("published", record.published_time),
    ):
        if timestamp is not None and timestamp > received:
            _reject_observation(
                "FUTURE_DATED_OBSERVATION",
                f"record {record.record_id} has {name} time after local receipt",
            )
    if require_exchange_time and record.exchange_time is None and record.event_time is None:
        _reject_observation(
            "VENUE_TIME_MISSING", f"record {record.record_id} has no exchange/event timestamp"
        )
    if enforce_freshness and (
        decision_cutoff_utc - available > timedelta(seconds=60)
    ):
        _reject_observation(
            "STALE_OBSERVATION",
            f"record {record.record_id} is more than 60 seconds old at the decision cutoff",
        )


def _option_metadata(
    records: tuple[NormalizedMarketRecord, ...],
    instrument_id: str,
    expected_option_type: Literal["call", "put"],
    decision_cutoff_utc: datetime,
) -> NormalizedMarketRecord:
    record = _latest_record(
        records,
        lambda item: isinstance(item.payload, NormalizedInstrument)
        and item.payload.instrument_id == instrument_id,
        reason_code="INSTRUMENT_METADATA_MISSING",
        label=f"instrument metadata for {instrument_id}",
    )
    payload = record.payload
    assert isinstance(payload, NormalizedInstrument)
    if (
        not instrument_id.startswith("BTC_USDC-")
        or not instrument_id.endswith("-C" if expected_option_type == "call" else "-P")
        or payload.product_kind != "option"
        or payload.base_currency != "BTC"
        or payload.quote_currency != "USDC"
        or payload.settlement_currency != "USDC"
        or payload.option_type != expected_option_type
        or payload.strike is None
        or payload.expiration_time_utc is None
        or payload.expiration_time_utc <= decision_cutoff_utc
        or payload.contract_size != BTC_CONTRACT_MULTIPLIER
        or payload.min_trade_amount is None
        or payload.min_trade_amount > MINIMUM_LEG_QUANTITY_CONTRACTS
        or payload.tick_size != BTC_TICK_USDC_PER_BTC
        or payload.state != "open"
    ):
        _reject_observation(
            "INACTIVE_OR_MISMATCHED_INSTRUMENT",
            f"instrument metadata for {instrument_id} is inactive or outside G3 assumptions",
        )
    _validate_record_timing(
        record,
        decision_cutoff_utc=decision_cutoff_utc,
        require_exchange_time=False,
        enforce_freshness=False,
    )
    return record


def _validate_book_sequence(
    records: tuple[NormalizedMarketRecord, ...], instrument_id: str
) -> None:
    books = sorted(
        (
            record
            for record in records
            if isinstance(record.payload, NormalizedOptionBook)
            and record.payload.instrument_id == instrument_id
        ),
        key=_record_order,
    )
    if not books:
        _reject_observation("OPTION_BOOK_MISSING", f"no option book for {instrument_id}")
    previous_change_id: int | None = None
    for position, record in enumerate(books):
        payload = record.payload
        assert isinstance(payload, NormalizedOptionBook)
        if payload.change_id is None:
            _reject_observation(
                "BOOK_SEQUENCE_UNVERIFIABLE", f"book {instrument_id} has no change ID"
            )
        if position > 0 and payload.prev_change_id != previous_change_id:
            _reject_observation(
                "ORDER_BOOK_SEQUENCE_GAP",
                f"book {instrument_id} prev_change_id does not continue the captured sequence",
            )
        previous_change_id = payload.change_id


def assess_g3_synthetic_observation(
    *,
    replay: VerifiedReplaySession,
    view: AuthoritativeCausalView,
    call_instrument_id: str,
    put_instrument_id: str,
    decision_cutoff_utc: datetime,
    evidence_provenance: EvidenceProvenance,
    execution_trust_domain: ExecutionTrustDomain,
) -> G3ObservationAssessment:
    """Validate a replay-bound synthetic observation, then run the existing Decimal model.

    This gate deliberately has no real-research admission path. The repository has no verified
    source-rights receipt contract for this G3 observation, so REAL_RESEARCH and unknown
    provenance fail closed. A valid synthetic fixture reaches the risk calculator as a test,
    while never becoming accepted economic evidence or real market-feasibility evidence.
    """

    if type(evidence_provenance) is not EvidenceProvenance:
        _reject_observation("SOURCE_PROVENANCE_UNVERIFIED", "provenance must use the shared enum")
    if evidence_provenance is not EvidenceProvenance.SYNTHETIC_TEST:
        _reject_observation(
            "SOURCE_RIGHTS_ADMISSION_UNVERIFIED",
            "G3 has no verified real-source-rights admission path",
        )
    if (
        type(execution_trust_domain) is not ExecutionTrustDomain
        or execution_trust_domain is not ExecutionTrustDomain.SYNTHETIC_TEST_ONLY
    ):
        _reject_observation(
            "EXECUTION_TRUST_DOMAIN_MISMATCH",
            "synthetic G3 fixtures require the shared synthetic-only trust domain",
        )
    if (
        type(decision_cutoff_utc) is not datetime
        or decision_cutoff_utc.utcoffset() != UTC.utcoffset(decision_cutoff_utc)
    ):
        _reject_observation("DECISION_CUTOFF_INVALID", "cutoff must be timezone-aware UTC")
    if (
        not isinstance(call_instrument_id, str)
        or not isinstance(put_instrument_id, str)
        or call_instrument_id == put_instrument_id
        or call_instrument_id.rsplit("-", 1)[0] != put_instrument_id.rsplit("-", 1)[0]
    ):
        _reject_observation(
            "INSTRUMENT_PAIR_MISMATCH", "call and put must name one strike and expiry"
        )

    try:
        if type(replay) is not VerifiedReplaySession:
            _reject_observation("CAUSAL_VIEW_INVALID", "replay issuer is not verified")
        if replay.current_arrival_sequence != replay.final_arrival_sequence:
            _reject_observation(
                "CAUSAL_PREFIX_INCOMPLETE", "replay has not consumed the complete capture"
            )
        validated_view, causal_records = require_causal_view(replay, view)
        identity = causal_identity(validated_view)
    except G3ObservationAdmissionError:
        raise
    except (ReplayCursorValidationError, ValueError) as exc:
        _reject_observation("CAUSAL_VIEW_INVALID", str(exc))
    if validated_view.arrival_sequence != replay.current_arrival_sequence:
        _reject_observation(
            "CAUSAL_PREFIX_INCOMPLETE", "view does not cover the complete replay prefix"
        )
    records = tuple(causal_records)
    if not records:
        _reject_observation("CAUSAL_PREFIX_EMPTY", "authorized replay prefix has no records")
    if identity.observed_cutoff_utc > decision_cutoff_utc or any(
        record.available_to_strategy_time > decision_cutoff_utc
        for record in records
        if not isinstance(record.payload, NormalizedCaptureEvent)
    ):
        _reject_observation(
            "LATE_ARRIVING_OBSERVATION",
            "complete replay prefix contains market data available after the fixed cutoff",
        )
    if any(
        isinstance(record.payload, NormalizedCaptureEvent)
        and record.payload.lifecycle_kind in {"GAP_DETECTED", "GAP_CLOSED"}
        for record in records
    ):
        _reject_observation(
            "UNRESOLVED_CAPTURE_GAP", "capture prefix contains an order/continuity gap event"
        )

    call_metadata = _option_metadata(
        records, call_instrument_id, "call", decision_cutoff_utc
    )
    put_metadata = _option_metadata(records, put_instrument_id, "put", decision_cutoff_utc)
    call_payload = call_metadata.payload
    put_payload = put_metadata.payload
    assert isinstance(call_payload, NormalizedInstrument)
    assert isinstance(put_payload, NormalizedInstrument)
    if (
        call_payload.strike != put_payload.strike
        or call_payload.expiration_time_utc != put_payload.expiration_time_utc
    ):
        _reject_observation(
            "INSTRUMENT_PAIR_MISMATCH", "call and put metadata do not share strike and expiry"
        )

    call_state = _latest_record(
        records,
        lambda item: isinstance(item.payload, NormalizedInstrumentState)
        and item.payload.instrument_id == call_instrument_id,
        reason_code="INSTRUMENT_STATE_MISSING",
        label=f"active state for {call_instrument_id}",
    )
    put_state = _latest_record(
        records,
        lambda item: isinstance(item.payload, NormalizedInstrumentState)
        and item.payload.instrument_id == put_instrument_id,
        reason_code="INSTRUMENT_STATE_MISSING",
        label=f"active state for {put_instrument_id}",
    )
    for instrument_id, state_record in (
        (call_instrument_id, call_state),
        (put_instrument_id, put_state),
    ):
        state_payload = state_record.payload
        assert isinstance(state_payload, NormalizedInstrumentState)
        _validate_record_timing(
            state_record,
            decision_cutoff_utc=decision_cutoff_utc,
            require_exchange_time=True,
            enforce_freshness=True,
        )
        if state_payload.state != "open":
            _reject_observation(
                "INACTIVE_OR_MISMATCHED_INSTRUMENT",
                f"instrument state for {instrument_id} is {state_payload.state!r}",
            )

    future_state = _latest_record(
        records,
        lambda item: isinstance(item.payload, NormalizedInstrumentState)
        and item.payload.instrument_id == "BTC_USDC-PERPETUAL",
        reason_code="FUTURE_STATE_MISSING",
        label="open BTC_USDC perpetual instrument state",
    )
    future_state_payload = future_state.payload
    assert isinstance(future_state_payload, NormalizedInstrumentState)
    _validate_record_timing(
        future_state,
        decision_cutoff_utc=decision_cutoff_utc,
        require_exchange_time=True,
        enforce_freshness=True,
    )
    if future_state_payload.state != "open":
        _reject_observation("FUTURE_STATE_INACTIVE", "BTC_USDC perpetual is not open")
    future_market_state = _latest_record(
        records,
        lambda item: isinstance(item.payload, NormalizedFuturePerpState)
        and item.payload.instrument_id == "BTC_USDC-PERPETUAL",
        reason_code="FUTURE_STATE_MISSING",
        label="BTC_USDC perpetual quote/index state",
    )
    future_payload = future_market_state.payload
    assert isinstance(future_payload, NormalizedFuturePerpState)
    _validate_record_timing(
        future_market_state,
        decision_cutoff_utc=decision_cutoff_utc,
        require_exchange_time=True,
        enforce_freshness=True,
    )
    if (
        future_payload.best_bid_price is None
        or future_payload.best_ask_price is None
        or future_payload.index_price is None
        or future_payload.best_bid_price <= 0
        or future_payload.best_ask_price <= 0
        or future_payload.index_price <= 0
        or future_payload.best_bid_price > future_payload.best_ask_price
    ):
        _reject_observation(
            "FUTURE_STATE_INVALID", "future state lacks a positive, two-sided price and index"
        )

    index_record = _latest_record(
        records,
        lambda item: isinstance(item.payload, NormalizedIndexPrice)
        and item.payload.index_name == "btc_usdc",
        reason_code="INDEX_PRICE_MISSING",
        label="BTC_USDC index price",
    )
    index_payload = index_record.payload
    assert isinstance(index_payload, NormalizedIndexPrice)
    _validate_record_timing(
        index_record,
        decision_cutoff_utc=decision_cutoff_utc,
        require_exchange_time=True,
        enforce_freshness=True,
    )
    if index_payload.price <= 0:
        _reject_observation("INDEX_PRICE_INVALID", "BTC_USDC index price must be positive")

    for instrument_id in (call_instrument_id, put_instrument_id):
        _validate_book_sequence(records, instrument_id)
    try:
        call_quote = resolve_option_quote(replay, validated_view, call_instrument_id)
        put_quote = resolve_option_quote(replay, validated_view, put_instrument_id)
    except (ExecutionEconomicsError, ReplayCursorValidationError, ValueError) as exc:
        reason_code = (
            "STALE_OPTION_QUOTE"
            if isinstance(exc, ExecutionEconomicsError)
            and "stale" in str(exc).lower()
            else "OPTION_QUOTE_INVALID"
        )
        _reject_observation(reason_code, str(exc))
    for instrument_id, quote in (
        (call_instrument_id, call_quote),
        (put_instrument_id, put_quote),
    ):
        if quote.source_kind != "OPTION_BOOK":
            _reject_observation(
                "OPTION_BOOK_MISSING", f"{instrument_id} must be priced from a sequenced book"
            )
        source_record = _latest_record(
            records,
            lambda item: item.record_id == quote.source_record_id,
            reason_code="OPTION_QUOTE_LINEAGE_MISSING",
            label=f"source record for quote {instrument_id}",
        )
        _validate_record_timing(
            source_record,
            decision_cutoff_utc=decision_cutoff_utc,
            require_exchange_time=True,
            enforce_freshness=True,
        )

    call_fill = walk_marketable_order(
        call_quote, OrderSide.BUY, MINIMUM_LEG_QUANTITY_CONTRACTS * BTC_CONTRACT_MULTIPLIER
    )
    put_fill = walk_marketable_order(
        put_quote, OrderSide.BUY, MINIMUM_LEG_QUANTITY_CONTRACTS * BTC_CONTRACT_MULTIPLIER
    )
    if (
        call_fill.state is not FillState.FULL_FILL
        or put_fill.state is not FillState.FULL_FILL
        or call_fill.vwap_usdc_per_btc is None
        or put_fill.vwap_usdc_per_btc is None
    ):
        _reject_observation(
            "INSUFFICIENT_EXECUTION_DEPTH", "visible asks cannot fill both minimum G3 legs"
        )
    call_model_ask = (
        call_fill.vwap_usdc_per_btc / BTC_TICK_USDC_PER_BTC
    ).to_integral_value(rounding=ROUND_CEILING) * BTC_TICK_USDC_PER_BTC
    put_model_ask = (
        put_fill.vwap_usdc_per_btc / BTC_TICK_USDC_PER_BTC
    ).to_integral_value(rounding=ROUND_CEILING) * BTC_TICK_USDC_PER_BTC
    cost = calculate_straddle_cost(
        call_ask_usdc_per_btc=call_model_ask,
        put_ask_usdc_per_btc=put_model_ask,
        index_usdc_per_btc=index_payload.price,
        account_currency="USDC",
        actual_current_usdc_nav=None,
        observed_quotes_available=True,
        liquidity_inputs_available=True,
        execution_inputs_available=True,
    )

    relevant_records = {
        record.record_id: record
        for record in (
            call_metadata,
            put_metadata,
            call_state,
            put_state,
            future_state,
            future_market_state,
            index_record,
            _latest_record(
                records,
                lambda item: item.record_id == call_quote.source_record_id,
                reason_code="OPTION_QUOTE_LINEAGE_MISSING",
                label="call quote source record",
            ),
            _latest_record(
                records,
                lambda item: item.record_id == put_quote.source_record_id,
                reason_code="OPTION_QUOTE_LINEAGE_MISSING",
                label="put quote source record",
            ),
        )
    }
    source_timestamps = tuple(
        G3SourceTimestamps(
            record_id=record.record_id,
            instrument_id=record.instrument_id,
            # Deribit's existing capture writer stores its payload timestamp in event_time;
            # preserve exchange_time too when a source provides that separate field.
            venue_time_utc=record.exchange_time or record.event_time,
            received_time_utc=record.received_time,
            ingested_time_utc=record.ingested_time,
            available_to_strategy_time_utc=record.available_to_strategy_time,
        )
        for record in sorted(relevant_records.values(), key=_record_order)
    )
    return G3ObservationAssessment(
        observation_technically_admitted=True,
        accepted_economic_evidence=False,
        evidence_provenance=EvidenceProvenance.SYNTHETIC_TEST,
        source_rights_status="NOT_APPLICABLE_SYNTHETIC_TEST_ONLY",
        causal_identity=identity,
        decision_cutoff_utc=decision_cutoff_utc,
        source_timestamps=source_timestamps,
        call_fill=call_fill,
        put_fill=put_fill,
        cost=cost,
    )


def _floor_to_tick(value: Decimal, tick: Decimal) -> Decimal:
    return (value / tick).to_integral_value(rounding=ROUND_FLOOR) * tick


def analytical_max_combined_ask_usdc_per_btc(
    *,
    scenario_nav_usdc: Decimal = SCENARIO_NAV_USDC,
    risk_fraction: Decimal = RISK_FRACTION,
    shared_risk_reserve_usdc: Decimal = SHARED_ILLUSTRATIVE_RESERVE_USDC,
    quantity_per_leg_contracts: Decimal = MINIMUM_LEG_QUANTITY_CONTRACTS,
    price_tick_usdc_per_btc: Decimal = BTC_TICK_USDC_PER_BTC,
    adverse_ticks_per_leg: int = MANDATORY_ADVERSE_TICKS_PER_LEG,
) -> Decimal | None:
    """Return the tick-floored maximum sum of both hypothetical asks under the fee cap.

    For equal quantity q, risk headroom R and fee cap c, the paid-risk bound is
    q*(1+c)*(ask_call + ask_put + 2*adverse_ticks*tick) + reserve <= R.
    """

    _require_decimal("scenario_nav_usdc", scenario_nav_usdc, positive=True)
    _require_decimal("risk_fraction", risk_fraction, positive=True)
    _require_decimal("shared_risk_reserve_usdc", shared_risk_reserve_usdc)
    _require_decimal("quantity_per_leg_contracts", quantity_per_leg_contracts, positive=True)
    _require_decimal("price_tick_usdc_per_btc", price_tick_usdc_per_btc, positive=True)
    if risk_fraction > 1:
        raise ValueError("risk_fraction must not exceed one")
    if type(adverse_ticks_per_leg) is not int or adverse_ticks_per_leg < 1:
        raise ValueError("adverse_ticks_per_leg must be a positive integer")
    risk_budget = scenario_nav_usdc * risk_fraction
    if shared_risk_reserve_usdc >= risk_budget:
        return None
    max_execution_price_sum = (risk_budget - shared_risk_reserve_usdc) / (
        quantity_per_leg_contracts * (D("1") + OPTIONS_PREMIUM_FEE_CAP)
    )
    max_ask_sum = max_execution_price_sum - (
        D("2") * D(adverse_ticks_per_leg) * price_tick_usdc_per_btc
    )
    tick_floored = _floor_to_tick(max_ask_sum, price_tick_usdc_per_btc)
    if tick_floored < D("2") * price_tick_usdc_per_btc:
        return None
    return tick_floored


def _json_ready(value: Any) -> Any:
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, dict):
        return {key: _json_ready(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_ready(item) for item in value]
    return value


def report() -> dict[str, Any]:
    """Create symbolic scenario outputs without observed quotes or account state."""

    primary_stresses: list[dict[str, Any]] = []
    zero_reserve_stresses: list[dict[str, Any]] = []
    for extra_ticks in (0, 1, 5):
        adverse_ticks = MANDATORY_ADVERSE_TICKS_PER_LEG + extra_ticks
        for reserve, target in (
            (SHARED_ILLUSTRATIVE_RESERVE_USDC, primary_stresses),
            (D("0"), zero_reserve_stresses),
        ):
            max_ask_sum = analytical_max_combined_ask_usdc_per_btc(
                shared_risk_reserve_usdc=reserve,
                adverse_ticks_per_leg=adverse_ticks,
            )
            if max_ask_sum is None:
                raise ArithmeticError("expected a positive symbolic ask ceiling")
            symmetric_ask = max_ask_sum / D("2")
            costs = calculate_straddle_cost(
                call_ask_usdc_per_btc=symmetric_ask,
                put_ask_usdc_per_btc=symmetric_ask,
                extra_slippage_ticks_per_leg=extra_ticks,
                shared_risk_reserve_usdc=reserve,
            )
            target.append(
                {
                    "extra_slippage_ticks_per_leg": extra_ticks,
                    "adverse_ticks_per_leg_including_mandatory": adverse_ticks,
                    "maximum_combined_hypothetical_ask_usdc_per_btc": max_ask_sum,
                    "symmetric_hypothetical_ask_each_leg_usdc_per_btc": symmetric_ask,
                    "combined_premium_debit_usdc": costs.combined_premium_debit_usdc,
                    "combined_entry_fee_upper_bound_usdc": (
                        costs.combined_entry_fee_upper_bound_usdc
                    ),
                    "combined_worst_case_paid_loss_usdc": (
                        costs.combined_worst_case_paid_loss_usdc
                    ),
                    "shared_reserve_usdc": costs.shared_risk_reserve_usdc,
                    "combined_risk_load_usdc": costs.combined_risk_load_usdc,
                    "risk_budget_usdc": costs.risk_budget_usdc,
                    "symbolic_straddle_feasible_at_ceiling": costs.symbolic_straddle_feasible,
                }
            )

    m01_ask_case = calculate_straddle_cost(
        call_ask_usdc_per_btc=D("395"),
        put_ask_usdc_per_btc=D("395"),
        extra_slippage_ticks_per_leg=0,
    )
    current_market_gates = calculate_straddle_cost(
        call_ask_usdc_per_btc=D("195"),
        put_ask_usdc_per_btc=D("195"),
        extra_slippage_ticks_per_leg=0,
        account_currency="USDC",
        actual_current_usdc_nav=None,
        observed_quotes_available=False,
        liquidity_inputs_available=False,
        execution_inputs_available=False,
    )
    return _json_ready({
        "mission": "OV1_G3_TWO_LEG_RISK_FEASIBILITY_RECONCILIATION_001",
        "experiment": "M01_M04_SHARED_RISK_STRADDLE_FEASIBILITY",
        "model_scope": "INDEPENDENT_SYMBOLIC_DECIMAL_ARITHMETIC_NOT_RUNTIME_OR_MARKET_ADMISSION",
        "instrument_assumptions": {
            "instrument": "Deribit BTC_USDC Linear Options",
            "premium_and_settlement_currency": "USDC",
            "contract_multiplier_btc_per_contract": str(BTC_CONTRACT_MULTIPLIER),
            "minimum_call_quantity_contracts": str(MINIMUM_LEG_QUANTITY_CONTRACTS),
            "minimum_put_quantity_contracts": str(MINIMUM_LEG_QUANTITY_CONTRACTS),
            "btc_premium_tick_usdc_per_btc": str(BTC_TICK_USDC_PER_BTC),
            "entry_fee_standard_taker_rate": str(STANDARD_OPTIONS_TAKER_FEE_RATE),
            "entry_fee_cap_of_each_leg_premium": str(OPTIONS_PREMIUM_FEE_CAP),
            "entry_fee_formula_status": "DERIVED_RATE_AND_CAP; CAP_USED_WHEN_INDEX_UNKNOWN",
            "same_direction_straddle_combo_fee_discount": "NOT_APPLIED",
            "leverage_borrowing_short_legs": "PROHIBITED",
        },
        "scenario_inputs": {
            "hypothetical_nav_usdc": str(SCENARIO_NAV_USDC),
            "risk_fraction_of_scenario_nav": str(RISK_FRACTION),
            "shared_risk_budget_usdc": str(SCENARIO_NAV_USDC * RISK_FRACTION),
            "shared_illustrative_reserve_usdc": str(SHARED_ILLUSTRATIVE_RESERVE_USDC),
            "reserve_status": "ILLUSTRATIVE_NOT_POLICY_OR_CALIBRATED_COST",
            "index_price": None,
            "observed_market_quote": None,
            "actual_current_usdc_nav": None,
        },
        "primary_shared_reserve_price_ceilings": primary_stresses,
        "zero_reserve_sensitivity_price_ceilings": zero_reserve_stresses,
        "m01_395_395_hypothetical_ask_case": _json_ready(asdict(m01_ask_case)),
        "market_input_gate": {
            "passed": current_market_gates.market_input_gates_passed,
            "reasons": list(current_market_gates.market_input_gate_reasons),
            "note": (
                "This limited input gate is not sufficient to authorize M05 or admit a strategy."
            ),
        },
        "m04": {
            "frozen_origin_utc": "2026-10-30T00:00:00Z",
            "specification_version": 1,
            "observation_status": "NOT_RUN_NO_MARKET_DATA_ACQUIRED",
        },
        "conclusion": {
            "symbolic_100_usdc_support": (
                "CONDITIONAL_IF_COMBINED_ASKS_FIT_SHARED_CAP; primary one-tick stress ceiling "
                "is 390 USDC_PER_BTC_SUM"
            ),
            "395_395_pair_fits_shared_cap": m01_ask_case.symbolic_straddle_feasible,
            "observed_market_feasibility": "UNKNOWN_NOT_ASSESSED_NO_QUOTES_OR_DEPTH",
            "positive_expectancy_or_alpha": "NOT_ASSESSED",
            "accepted_usdt_runtime_compatibility": "NOT_ESTABLISHED_AND_NOT_CHANGED",
        },
    })


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, help="write the JSON report to this path")
    args = parser.parse_args()
    rendered = json.dumps(report(), indent=2, sort_keys=True) + "\n"
    if args.output is None:
        print(rendered, end="")
    else:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(rendered, encoding="utf-8")
