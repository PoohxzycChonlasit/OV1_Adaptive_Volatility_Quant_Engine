"""Small fixed-delta-band hedge candidates; no optimizer or order authority."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from enum import StrEnum
from typing import Literal

from ov1.execution.economics import (
    CostComponent,
    CostState,
    ExecutionFailureCode,
    FillState,
    MarketableFill,
    OrderSide,
    not_applicable_cost,
    synthetic_execution_quote,
    unknown_cost,
    walk_marketable_order,
)
from ov1.market.data import (
    BookLevel,
    NormalizedFuturePerpState,
    NormalizedInstrument,
    NormalizedMarketRecord,
)
from ov1.market.normalize import (
    AuthoritativeCausalView,
    ReplayCursorValidationError,
    _VerifiedReplaySessionAPI,
)
from ov1.quant.contracts import CausalDataIdentity, causal_identity, require_causal_view

_ZERO = Decimal("0")


class HedgeInstrumentKind(StrEnum):
    PERPETUAL = "PERPETUAL"
    MATCHING_EXPIRY_FUTURE = "MATCHING_EXPIRY_FUTURE"


class HedgeAction(StrEnum):
    NO_HEDGE = "NO_HEDGE"
    PARTIAL_HEDGE = "PARTIAL_HEDGE"
    FULL_TARGET_HEDGE = "FULL_TARGET_HEDGE"


class HedgeAvailability(StrEnum):
    AVAILABLE_TOP_ONLY = "AVAILABLE_TOP_ONLY"
    MATCHING_EXPIRY_FUTURE_UNAVAILABLE = "MATCHING_EXPIRY_FUTURE_UNAVAILABLE"
    HEDGE_QUOTE_UNAVAILABLE = "HEDGE_QUOTE_UNAVAILABLE"


@dataclass(frozen=True, slots=True)
class HedgeMarketObservation:
    instrument_kind: HedgeInstrumentKind
    availability: HedgeAvailability
    instrument_id: str | None
    data_identity: CausalDataIdentity
    source_record_id: str | None
    source_sequence: int | None
    observed_at_utc: datetime | None
    best_bid: Decimal | None
    best_ask: Decimal | None
    bid_size_btc: Decimal | None
    ask_size_btc: Decimal | None
    reference_index_price: Decimal | None
    current_funding_8h: Decimal | None
    observed_basis_usdc_per_btc: Decimal | None
    matching_expiry_utc: datetime | None
    projected_funding_cost_usdc: None = None
    projected_basis_cost_usdc: None = None
    note: str = ""


def resolve_hedge_market(
    replay: _VerifiedReplaySessionAPI,
    view: AuthoritativeCausalView,
    *,
    instrument_kind: HedgeInstrumentKind,
    expiry_utc: datetime | None = None,
    max_age_seconds: int = 60,
) -> HedgeMarketObservation:
    """Read the latest causal hedge reference; observed marks are not fill prices."""

    if not isinstance(instrument_kind, HedgeInstrumentKind):
        raise ValueError("instrument_kind must be explicit")
    if instrument_kind is HedgeInstrumentKind.MATCHING_EXPIRY_FUTURE and (
        expiry_utc is None
        or expiry_utc.tzinfo is None
        or expiry_utc.utcoffset() is None
        or expiry_utc.utcoffset() != UTC.utcoffset(expiry_utc)
    ):
        raise ValueError("matching-expiry future lookup requires an aware expiry")
    if type(max_age_seconds) is not int or max_age_seconds < 0:
        raise ValueError("max_age_seconds must be a nonnegative integer")
    validated, records = require_causal_view(replay, view)
    identity = causal_identity(validated)
    instrument_by_id = {
        record.payload.instrument_id: record.payload
        for record in records
        if isinstance(record.payload, NormalizedInstrument)
    }
    instrument_id: str | None
    if instrument_kind is HedgeInstrumentKind.PERPETUAL:
        instrument_id = "BTC_USDC-PERPETUAL"
        metadata_matches = True
    else:
        instrument_id = next(
            (
                payload.instrument_id
                for payload in instrument_by_id.values()
                if payload.product_kind == "future" and payload.expiration_time_utc == expiry_utc
            ),
            None,
        )
        metadata_matches = instrument_id is not None

    if not metadata_matches:
        return HedgeMarketObservation(
            instrument_kind=instrument_kind,
            availability=HedgeAvailability.MATCHING_EXPIRY_FUTURE_UNAVAILABLE,
            instrument_id=None,
            data_identity=identity,
            source_record_id=None,
            source_sequence=None,
            observed_at_utc=None,
            best_bid=None,
            best_ask=None,
            bid_size_btc=None,
            ask_size_btc=None,
            reference_index_price=None,
            current_funding_8h=None,
            observed_basis_usdc_per_btc=None,
            matching_expiry_utc=expiry_utc,
            note="No matching-expiry future instrument metadata exists in the authorized prefix.",
        )
    latest_state: NormalizedMarketRecord | None = None
    for record in records:
        if (
            isinstance(record.payload, NormalizedFuturePerpState)
            and record.payload.instrument_id == instrument_id
            and (
                latest_state is None
                or record.raw_record_sequence > latest_state.raw_record_sequence
            )
        ):
            latest_state = record
    if latest_state is None:
        return HedgeMarketObservation(
            instrument_kind=instrument_kind,
            availability=HedgeAvailability.HEDGE_QUOTE_UNAVAILABLE,
            instrument_id=instrument_id,
            data_identity=identity,
            source_record_id=None,
            source_sequence=None,
            observed_at_utc=None,
            best_bid=None,
            best_ask=None,
            bid_size_btc=None,
            ask_size_btc=None,
            reference_index_price=None,
            current_funding_8h=None,
            observed_basis_usdc_per_btc=None,
            matching_expiry_utc=expiry_utc,
            note="No future/perpetual quote exists in the authorized prefix.",
        )
    record = latest_state
    payload = record.payload
    assert isinstance(payload, NormalizedFuturePerpState)
    age = identity.observed_cutoff_utc - record.available_to_strategy_time
    if age.total_seconds() < 0:
        raise ReplayCursorValidationError("hedge record is later than the authorized cutoff")
    if age.total_seconds() > max_age_seconds:
        raise ValueError("hedge quote is stale at the authorized cutoff")
    if payload.best_bid_price is None or payload.best_ask_price is None:
        return HedgeMarketObservation(
            instrument_kind=instrument_kind,
            availability=HedgeAvailability.HEDGE_QUOTE_UNAVAILABLE,
            instrument_id=instrument_id,
            data_identity=identity,
            source_record_id=record.record_id,
            source_sequence=record.raw_record_sequence,
            observed_at_utc=record.available_to_strategy_time,
            best_bid=payload.best_bid_price,
            best_ask=payload.best_ask_price,
            bid_size_btc=None,
            ask_size_btc=None,
            reference_index_price=payload.index_price,
            current_funding_8h=(
                payload.funding_8h if instrument_kind is HedgeInstrumentKind.PERPETUAL else None
            ),
            observed_basis_usdc_per_btc=None,
            matching_expiry_utc=expiry_utc,
            note="Perpetual/future state contains no executable two-sided quote or displayed size.",
        )
    bid = payload.best_bid_price
    ask = payload.best_ask_price
    if bid <= 0 or ask <= 0 or bid > ask:
        raise ValueError("hedge quote is invalid or crossed")
    index = payload.index_price
    observed_basis = (bid + ask) / Decimal("2") - index if index is not None else None
    return HedgeMarketObservation(
        instrument_kind=instrument_kind,
        availability=HedgeAvailability.AVAILABLE_TOP_ONLY,
        instrument_id=instrument_id,
        data_identity=identity,
        source_record_id=record.record_id,
        source_sequence=record.raw_record_sequence,
        observed_at_utc=record.available_to_strategy_time,
        best_bid=bid,
        best_ask=ask,
        bid_size_btc=None,
        ask_size_btc=None,
        reference_index_price=index,
        current_funding_8h=(
            payload.funding_8h if instrument_kind is HedgeInstrumentKind.PERPETUAL else None
        ),
        observed_basis_usdc_per_btc=observed_basis,
        matching_expiry_utc=expiry_utc,
        note=(
            "Displayed top prices are observations only; sizes, projected funding, "
            "and future basis cost are unavailable."
        ),
    )


@dataclass(frozen=True, slots=True)
class HedgeScenario:
    """Explicit synthetic market and cost inputs used for deterministic references."""

    instrument_kind: HedgeInstrumentKind
    instrument_id: str
    data_identity: CausalDataIdentity
    source_id: str
    best_bid: Decimal
    best_ask: Decimal
    bid_levels: tuple[BookLevel, ...]
    ask_levels: tuple[BookLevel, ...]
    fee_rate_on_notional: Decimal | None
    funding_rate_per_8h: Decimal | None
    funding_intervals: int | None
    basis_per_btc: Decimal | None
    tracking_error_usdc: Decimal | None
    impact_usdc: Decimal | None
    evidence_scope: Literal["SYNTHETIC_SCENARIO"] = "SYNTHETIC_SCENARIO"
    matching_expiry_utc: datetime | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.instrument_kind, HedgeInstrumentKind):
            raise ValueError("hedge scenario requires an explicit instrument kind")
        if type(self.data_identity) is not CausalDataIdentity:
            raise ValueError("hedge scenario requires an exact causal identity")
        if not self.instrument_id or not self.source_id:
            raise ValueError("hedge scenario requires explicit instrument and source")
        if self.evidence_scope != "SYNTHETIC_SCENARIO":
            raise ValueError("hedge scenario evidence must remain explicitly synthetic")
        if self.instrument_kind is HedgeInstrumentKind.MATCHING_EXPIRY_FUTURE and (
            self.matching_expiry_utc is None
            or self.matching_expiry_utc.tzinfo is None
            or self.matching_expiry_utc.utcoffset() is None
            or self.matching_expiry_utc.utcoffset() != UTC.utcoffset(self.matching_expiry_utc)
        ):
            raise ValueError("matching-expiry futures require a UTC expiry")
        if self.instrument_kind is HedgeInstrumentKind.MATCHING_EXPIRY_FUTURE and (
            self.funding_rate_per_8h is not None or self.funding_intervals is not None
        ):
            raise ValueError("futures do not use perpetual funding inputs; model their basis")
        if (
            not isinstance(self.best_bid, Decimal)
            or not isinstance(self.best_ask, Decimal)
            or not self.best_bid.is_finite()
            or not self.best_ask.is_finite()
            or self.best_bid <= 0
            or self.best_ask <= 0
            or self.best_bid > self.best_ask
        ):
            raise ValueError("synthetic hedge quote is invalid or crossed")
        if any(
            value is not None
            and (
                not isinstance(value, Decimal)
                or not value.is_finite()
                or (name != "basis_per_btc" and value < 0)
            )
            for name, value in (
                ("basis_per_btc", self.basis_per_btc),
                ("tracking_error_usdc", self.tracking_error_usdc),
                ("impact_usdc", self.impact_usdc),
            )
        ):
            raise ValueError("hedge basis/stress inputs must be finite Decimals")
        if self.fee_rate_on_notional is not None and (
            not isinstance(self.fee_rate_on_notional, Decimal)
            or not self.fee_rate_on_notional.is_finite()
            or self.fee_rate_on_notional < 0
        ):
            raise ValueError("hedge fee rate must be finite and nonnegative")
        if self.funding_rate_per_8h is not None and (
            not isinstance(self.funding_rate_per_8h, Decimal)
            or not self.funding_rate_per_8h.is_finite()
        ):
            raise ValueError("funding rate must be a finite signed Decimal")
        if self.funding_intervals is not None and (
            type(self.funding_intervals) is not int or self.funding_intervals < 0
        ):
            raise ValueError("funding_intervals must be nonnegative")


@dataclass(frozen=True, slots=True)
class HedgeCandidate:
    action: HedgeAction
    instrument_kind: HedgeInstrumentKind | None
    instrument_id: str | None
    side: OrderSide | None
    requested_quantity_btc: Decimal
    filled_quantity_btc: Decimal
    delta_before_btc: Decimal
    delta_after_btc: Decimal
    fill_state: FillState | None
    execution_cost: CostComponent
    funding_cost: CostComponent
    basis_cost: CostComponent
    tracking_error: CostComponent
    impact_cost: CostComponent
    known_cost_usdc: Decimal | None
    missing_components: tuple[str, ...]
    evidence_scope: Literal["SYNTHETIC_SCENARIO", "NO_HEDGE_SCENARIO", "UNAVAILABLE"]
    matching_expiry_utc: datetime | None = None


def _unknown_candidate(
    action: HedgeAction,
    delta: Decimal,
    requested: Decimal,
    side: OrderSide,
    scenario: HedgeScenario | None,
    failure: ExecutionFailureCode,
    fill: MarketableFill | None = None,
) -> HedgeCandidate:
    unknown = unknown_cost("HEDGE_COST_UNSUPPORTED", failure)
    filled_quantity = fill.filled_quantity_btc if fill is not None else _ZERO
    fill_state = fill.state if fill is not None else FillState.INSUFFICIENT_DEPTH
    return HedgeCandidate(
        action,
        scenario.instrument_kind if scenario else None,
        scenario.instrument_id if scenario else None,
        side,
        requested,
        filled_quantity,
        delta,
        delta + (filled_quantity if side is OrderSide.BUY else -filled_quantity),
        fill_state,
        unknown,
        unknown_cost(
            "FUNDING_PROJECTION_UNAVAILABLE", ExecutionFailureCode.INSUFFICIENT_FUNDING_DATA
        ),
        unknown_cost("BASIS_PROJECTION_UNAVAILABLE", ExecutionFailureCode.INSUFFICIENT_BASIS_DATA),
        unknown_cost("TRACKING_ERROR_UNAVAILABLE", ExecutionFailureCode.INSUFFICIENT_BASIS_DATA),
        unknown_cost("IMPACT_UNCALIBRATED", ExecutionFailureCode.INSUFFICIENT_SLIPPAGE_CALIBRATION),
        None,
        ("execution_cost", "funding_cost", "basis_cost", "tracking_error", "impact_cost"),
        "UNAVAILABLE",
        scenario.matching_expiry_utc if scenario else None,
    )


def evaluate_fixed_delta_band(
    option_delta_btc: Decimal,
    delta_band_btc: Decimal,
    scenario: HedgeScenario | None,
) -> tuple[HedgeCandidate, ...]:
    """Compare no hedge, residual-band hedge, and full delta hedge by explicit costs."""

    if (
        not isinstance(option_delta_btc, Decimal)
        or not isinstance(delta_band_btc, Decimal)
        or not option_delta_btc.is_finite()
        or not delta_band_btc.is_finite()
        or delta_band_btc <= 0
    ):
        raise ValueError("delta and positive fixed band must be finite Decimal values")
    candidates: list[HedgeCandidate] = [
        HedgeCandidate(
            HedgeAction.NO_HEDGE,
            scenario.instrument_kind if scenario else None,
            scenario.instrument_id if scenario else None,
            None,
            _ZERO,
            _ZERO,
            option_delta_btc,
            option_delta_btc,
            None,
            not_applicable_cost("NO_HEDGE_EXECUTION", provenance="EXPLICIT_NO_HEDGE_CANDIDATE"),
            not_applicable_cost("NO_HEDGE_FUNDING", provenance="EXPLICIT_NO_HEDGE_CANDIDATE"),
            not_applicable_cost("NO_HEDGE_BASIS", provenance="EXPLICIT_NO_HEDGE_CANDIDATE"),
            not_applicable_cost(
                "NO_HEDGE_TRACKING_ERROR", provenance="EXPLICIT_NO_HEDGE_CANDIDATE"
            ),
            not_applicable_cost("NO_HEDGE_IMPACT", provenance="EXPLICIT_NO_HEDGE_CANDIDATE"),
            _ZERO,
            (),
            "NO_HEDGE_SCENARIO",
            scenario.matching_expiry_utc if scenario else None,
        )
    ]
    absolute_delta = abs(option_delta_btc)
    partial_quantity = max(_ZERO, absolute_delta - delta_band_btc)
    target_quantities = (
        (HedgeAction.PARTIAL_HEDGE, partial_quantity),
        (HedgeAction.FULL_TARGET_HEDGE, absolute_delta),
    )
    hedge_side = OrderSide.SELL if option_delta_btc > 0 else OrderSide.BUY
    for action, quantity in target_quantities:
        if quantity == 0:
            candidates.append(
                HedgeCandidate(
                    action,
                    scenario.instrument_kind if scenario else None,
                    scenario.instrument_id if scenario else None,
                    hedge_side,
                    _ZERO,
                    _ZERO,
                    option_delta_btc,
                    option_delta_btc,
                    FillState.NO_FILL,
                    not_applicable_cost("ZERO_TARGET_QUANTITY", provenance="FIXED_DELTA_BAND"),
                    not_applicable_cost("ZERO_TARGET_FUNDING", provenance="FIXED_DELTA_BAND"),
                    not_applicable_cost("ZERO_TARGET_BASIS", provenance="FIXED_DELTA_BAND"),
                    not_applicable_cost(
                        "ZERO_TARGET_TRACKING_ERROR", provenance="FIXED_DELTA_BAND"
                    ),
                    not_applicable_cost("ZERO_TARGET_IMPACT", provenance="FIXED_DELTA_BAND"),
                    _ZERO,
                    (),
                    "NO_HEDGE_SCENARIO",
                    scenario.matching_expiry_utc if scenario else None,
                )
            )
            continue
        if scenario is None:
            candidates.append(
                _unknown_candidate(
                    action,
                    option_delta_btc,
                    quantity,
                    hedge_side,
                    None,
                    ExecutionFailureCode.INSUFFICIENT_EXECUTION_DEPTH,
                )
            )
            continue
        quote = synthetic_execution_quote(
            instrument_id=scenario.instrument_id,
            data_identity=scenario.data_identity,
            source_record_id=scenario.source_id,
            best_bid=scenario.best_bid,
            best_ask=scenario.best_ask,
            bid_levels=scenario.bid_levels,
            ask_levels=scenario.ask_levels,
        )
        fill = walk_marketable_order(quote, hedge_side, quantity)
        if fill.state is not FillState.FULL_FILL:
            candidates.append(
                _unknown_candidate(
                    action,
                    option_delta_btc,
                    quantity,
                    hedge_side,
                    scenario,
                    ExecutionFailureCode.INSUFFICIENT_EXECUTION_DEPTH,
                    fill,
                )
            )
            continue
        filled = fill.filled_quantity_btc
        spread_amount = ((scenario.best_ask - scenario.best_bid) / Decimal("2")) * filled
        assert fill.vwap_usdc_per_btc is not None
        slippage_amount = (
            (fill.vwap_usdc_per_btc - fill.touch_price_usdc_per_btc) * filled
            if hedge_side is OrderSide.BUY
            else (fill.touch_price_usdc_per_btc - fill.vwap_usdc_per_btc) * filled
        )
        notional = fill.notional_usdc
        if scenario.fee_rate_on_notional is None:
            execution = unknown_cost(
                "HEDGE_FEE_SCHEDULE_UNAVAILABLE", ExecutionFailureCode.ACCOUNT_FEE_TIER_UNVERIFIED
            )
        else:
            fee_amount = notional * scenario.fee_rate_on_notional
            execution_amount = fee_amount + spread_amount + slippage_amount
            execution = CostComponent(
                execution_amount,
                "EXPLICIT_SCENARIO_FEE_PLUS_TOUCH_SPREAD_PLUS_VISIBLE_BOOK_WALK",
                scenario.source_id,
                CostState.SYNTHETIC_SCENARIO,
                ("market impact is reported separately",),
            )
        funding: CostComponent
        if scenario.instrument_kind is HedgeInstrumentKind.MATCHING_EXPIRY_FUTURE:
            funding = not_applicable_cost(
                "FUTURE_FUNDING_NOT_APPLICABLE_BASIS_IS_MODELED_SEPARATELY",
                provenance=scenario.source_id,
            )
        elif scenario.funding_rate_per_8h is None or scenario.funding_intervals is None:
            funding = unknown_cost(
                "HOLDING_PERIOD_FUNDING_UNSPECIFIED", ExecutionFailureCode.INSUFFICIENT_FUNDING_DATA
            )
        else:
            sign = Decimal("1") if hedge_side is OrderSide.BUY else Decimal("-1")
            funding_amount = (
                sign * scenario.funding_rate_per_8h * notional * scenario.funding_intervals
            )
            funding = CostComponent(
                funding_amount,
                "SIGNED_NOTIONAL*FUNDING_RATE_PER_8H*EXPLICIT_INTERVAL_COUNT",
                scenario.source_id,
                CostState.SYNTHETIC_SCENARIO,
                ("positive funding is paid by longs and received by shorts",),
            )
        basis = (
            CostComponent(
                abs(scenario.basis_per_btc) * filled,
                "ABS(EXPLICIT_BASIS_PER_BTC)*FILLED_HEDGE_QTY",
                scenario.source_id,
                CostState.SYNTHETIC_SCENARIO,
                ("stress exposure, not a forecast of basis convergence",),
            )
            if scenario.basis_per_btc is not None
            else unknown_cost(
                "HOLDING_PERIOD_BASIS_UNSPECIFIED", ExecutionFailureCode.INSUFFICIENT_BASIS_DATA
            )
        )
        tracking = (
            CostComponent(
                scenario.tracking_error_usdc,
                "EXPLICIT_TRACKING_ERROR_STRESS",
                scenario.source_id,
                CostState.SYNTHETIC_SCENARIO,
            )
            if scenario.tracking_error_usdc is not None
            else unknown_cost(
                "TRACKING_ERROR_NOT_SPECIFIED", ExecutionFailureCode.INSUFFICIENT_BASIS_DATA
            )
        )
        impact = (
            CostComponent(
                scenario.impact_usdc,
                "EXPLICIT_SYNTHETIC_IMPACT_STRESS",
                scenario.source_id,
                CostState.SYNTHETIC_SCENARIO,
            )
            if scenario.impact_usdc is not None
            else unknown_cost(
                "IMPACT_NOT_CALIBRATED",
                ExecutionFailureCode.INSUFFICIENT_SLIPPAGE_CALIBRATION,
                state=CostState.UNCALIBRATED,
            )
        )
        components = (execution, funding, basis, tracking, impact)
        missing = tuple(
            name
            for name, item in zip(
                ("execution_cost", "funding_cost", "basis_cost", "tracking_error", "impact_cost"),
                components,
                strict=True,
            )
            if item.amount_usdc is None
        )
        known = sum(
            (item.amount_usdc for item in components if item.amount_usdc is not None), _ZERO
        )
        candidates.append(
            HedgeCandidate(
                action,
                scenario.instrument_kind,
                scenario.instrument_id,
                hedge_side,
                quantity,
                filled,
                option_delta_btc,
                option_delta_btc + (filled if hedge_side is OrderSide.BUY else -filled),
                fill.state,
                execution,
                funding,
                basis,
                tracking,
                impact,
                known,
                missing,
                "SYNTHETIC_SCENARIO",
                scenario.matching_expiry_utc,
            )
        )
    return tuple(candidates)
