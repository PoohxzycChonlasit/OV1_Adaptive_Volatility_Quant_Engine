"""Causal option-quote cleaning and bounded risk-neutral surface projection."""

from __future__ import annotations

import re
from dataclasses import dataclass, replace
from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from math import exp, isfinite, log
from typing import Literal, cast

from ov1.market.data import (
    NormalizedFuturePerpState,
    NormalizedIndexPrice,
    NormalizedInstrument,
    NormalizedOptionTicker,
)
from ov1.market.normalize import AuthoritativeCausalView, _VerifiedReplaySessionAPI
from ov1.quant.contracts import (
    QUANT_TOLERANCES,
    CausalDataIdentity,
    causal_identity,
    require_causal_view,
    require_matching_identity,
)
from ov1.quant.pricing.black76 import vega as black76_vega
from ov1.quant.pricing.implied_vol import implied_vol_bisection

YEAR_SECONDS = 365.0 * 24.0 * 60.0 * 60.0
SURFACE_MODEL_ID: Literal["ov1.minimum_call_slice.v1"] = "ov1.minimum_call_slice.v1"
FORWARD_DISCOUNT_CONTRACT_ID: Literal["ov1.forward_discount_state.v1"] = (
    "ov1.forward_discount_state.v1"
)
QUOTE_CLEANER_ID: Literal["ov1.causal_option_quote_cleaner.v1"] = (
    "ov1.causal_option_quote_cleaner.v1"
)


class ForwardSource(StrEnum):
    MATURITY_MATCHED_FUTURE = "MATURITY_MATCHED_FUTURE"
    EXTERNAL_MARKET_INPUT = "EXTERNAL_MARKET_INPUT"
    INDEX_SPOT_PROXY_ASSUMPTION = "INDEX_SPOT_PROXY_ASSUMPTION"


class DiscountSource(StrEnum):
    EXTERNAL_ZERO_RATE = "EXTERNAL_ZERO_RATE"
    EXTERNAL_DISCOUNT_FACTOR = "EXTERNAL_DISCOUNT_FACTOR"
    FLAT_DISCOUNT_ASSUMPTION = "FLAT_DISCOUNT_ASSUMPTION"


@dataclass(frozen=True, slots=True)
class ForwardDiscountState:
    forward: float
    discount_factor: float
    expiry_utc: datetime
    observed_cutoff_utc: datetime
    forward_source: ForwardSource
    forward_evidence: tuple[str, ...]
    forward_observed_at_utc: datetime | None
    discount_source: DiscountSource
    discount_evidence: tuple[str, ...]
    discount_rate: float | None
    discount_observed_at_utc: datetime | None
    data_identity: CausalDataIdentity
    model_id: Literal["ov1.forward_discount_state.v1"] = FORWARD_DISCOUNT_CONTRACT_ID
    forward_unit: Literal["USDC_PER_BTC"] = "USDC_PER_BTC"
    discount_factor_unit: Literal["DIMENSIONLESS"] = "DIMENSIONLESS"
    numerical_tolerance: float = QUANT_TOLERANCES.price_absolute
    validity: Literal["VALID"] = "VALID"

    @property
    def tau_years(self) -> float:
        return (self.expiry_utc - self.observed_cutoff_utc).total_seconds() / YEAR_SECONDS


def discount_from_continuous_rate(rate: float, tau_years: float) -> float:
    if not isfinite(rate) or not isfinite(tau_years) or tau_years < 0.0:
        raise ValueError("rate and tenor must be finite and tenor must be nonnegative")
    exponent = -rate * tau_years
    if not isfinite(exponent):
        raise ValueError("rate and tenor exceed finite discount arithmetic")
    try:
        result = exp(exponent)
    except OverflowError as exc:
        raise ValueError("rate produced an overflowing discount factor") from exc
    if not isfinite(result) or result <= 0.0:
        raise ValueError("rate produced an invalid discount factor")
    return result


def make_forward_discount_state(
    replay: _VerifiedReplaySessionAPI,
    view: AuthoritativeCausalView,
    *,
    forward: float,
    discount_factor: float,
    expiry_utc: datetime,
    forward_source: ForwardSource,
    forward_evidence: tuple[str, ...],
    discount_source: DiscountSource,
    discount_evidence: tuple[str, ...],
    forward_observed_at_utc: datetime | None = None,
    discount_rate: float | None = None,
    discount_observed_at_utc: datetime | None = None,
) -> ForwardDiscountState:
    validated, records = require_causal_view(replay, view)
    identity = causal_identity(validated)
    cutoff = identity.observed_cutoff_utc
    if not isinstance(forward_source, ForwardSource) or not isinstance(
        discount_source, DiscountSource
    ):
        raise ValueError("forward and discount provenance enums are invalid")
    _require_utc(expiry_utc, "expiry_utc")
    if not isfinite(forward) or forward <= 0.0:
        raise ValueError("forward must be finite and positive")
    if not isfinite(discount_factor) or discount_factor <= 0.0:
        raise ValueError("discount_factor must be finite and positive")
    if not isfinite(discount_factor * forward):
        raise ValueError("discounted forward must be finite")
    if expiry_utc <= cutoff:
        raise ValueError("option expiry must be after the authoritative cutoff")
    if not forward_evidence or not discount_evidence:
        raise ValueError("forward and discount inputs require explicit provenance")

    evidence_ids = set(forward_evidence)
    by_id = {record.record_id: record for record in records if record.record_id in evidence_ids}
    resolved_forward_time: datetime | None
    if forward_source is ForwardSource.INDEX_SPOT_PROXY_ASSUMPTION:
        references = [by_id.get(item) for item in forward_evidence]
        source_pairs = [
            (record, float(record.payload.price))
            for record in references
            if record is not None and isinstance(record.payload, NormalizedIndexPrice)
        ]
        if not source_pairs:
            raise ValueError("spot-proxy forward must cite an observed index-price record")
        matching_spot_records = [
            record
            for record, value in source_pairs
            if abs(value - forward) <= QUANT_TOLERANCES.price_absolute
        ]
        if not matching_spot_records:
            raise ValueError("spot-proxy forward does not match its cited index record")
        resolved_forward_time = max(
            record.available_to_strategy_time for record in matching_spot_records
        )
        if forward_observed_at_utc is not None:
            raise ValueError("observed-record forward must not provide a separate timestamp")
    elif forward_source is ForwardSource.MATURITY_MATCHED_FUTURE:
        references = [by_id.get(item) for item in forward_evidence]
        matching = [
            (record, record.payload)
            for record in references
            if record is not None and isinstance(record.payload, NormalizedFuturePerpState)
        ]
        future_instrument_ids = {future.instrument_id for _, future in matching}
        instrument_map: dict[str, NormalizedInstrument] = {}
        for record in records:
            if (
                isinstance(record.payload, NormalizedInstrument)
                and record.payload.instrument_id in future_instrument_ids
            ):
                instrument_map[record.payload.instrument_id] = record.payload
        valid_futures = [
            (record, future)
            for record, future in matching
            if (instrument := instrument_map.get(future.instrument_id)) is not None
            and instrument.product_kind == "future"
            and instrument.expiration_time_utc == expiry_utc
        ]
        if not valid_futures:
            raise ValueError("forward evidence lacks a maturity-matched future quote")
        observed_forward_values: list[float] = []
        for _, future in valid_futures:
            if future.best_bid_price is not None and future.best_ask_price is not None:
                observed_forward_values.append(
                    (float(future.best_bid_price) + float(future.best_ask_price)) / 2.0
                )
            for value in (future.mark_price, future.last_price):
                if value is not None:
                    observed_forward_values.append(float(value))
        if not any(
            abs(value - forward) <= QUANT_TOLERANCES.price_absolute
            for value in observed_forward_values
        ):
            raise ValueError("forward does not match the cited future quote field or midpoint")
        resolved_forward_time = max(
            record.available_to_strategy_time for record, _ in valid_futures
        )
        if forward_observed_at_utc is not None:
            raise ValueError("observed-record forward must not provide a separate timestamp")
    else:
        if not all(_valid_external_reference(item) for item in forward_evidence):
            raise ValueError("external forward evidence must include a source and SHA-256")
        if forward_observed_at_utc is None:
            raise ValueError("external forward input requires its observed UTC timestamp")
        _require_utc(forward_observed_at_utc, "forward_observed_at_utc")
        if forward_observed_at_utc > cutoff:
            raise ValueError("external forward input is later than the authorized cutoff")
        if (
            cutoff - forward_observed_at_utc
        ).total_seconds() > QUANT_TOLERANCES.quote_max_age_seconds:
            raise ValueError("external forward input is stale at the authorized cutoff")
        resolved_forward_time = forward_observed_at_utc

    assert resolved_forward_time is not None
    if (cutoff - resolved_forward_time).total_seconds() > QUANT_TOLERANCES.quote_max_age_seconds:
        raise ValueError("forward input is stale at the authorized cutoff")

    resolved_discount_time: datetime | None
    if discount_source is DiscountSource.FLAT_DISCOUNT_ASSUMPTION:
        if not any(item.startswith("assumption:") for item in discount_evidence):
            raise ValueError("flat discount must be labeled as an assumption")
        if (
            abs(discount_factor - 1.0) > QUANT_TOLERANCES.price_absolute
            or discount_rate is not None
        ):
            raise ValueError("flat discount assumption must be D=1 with no claimed rate")
        if discount_observed_at_utc is not None:
            raise ValueError("flat discount assumption must not claim an observed timestamp")
        resolved_discount_time = None
    else:
        if not all(_valid_external_reference(item) for item in discount_evidence):
            raise ValueError("external discount evidence must include a source and SHA-256")
        if discount_source is DiscountSource.EXTERNAL_ZERO_RATE:
            if discount_rate is None or not isfinite(discount_rate):
                raise ValueError("external zero-rate discount requires an explicit finite rate")
            expected_discount = discount_from_continuous_rate(
                discount_rate, (expiry_utc - cutoff).total_seconds() / YEAR_SECONDS
            )
            if abs(discount_factor - expected_discount) > max(
                QUANT_TOLERANCES.price_absolute,
                expected_discount * QUANT_TOLERANCES.probability_absolute,
            ):
                raise ValueError("discount factor does not match the cited zero-rate input")
        elif discount_rate is not None:
            raise ValueError("explicit discount-factor source must not claim a zero rate")
        if discount_observed_at_utc is None:
            raise ValueError("external discount input requires its observed UTC timestamp")
        _require_utc(discount_observed_at_utc, "discount_observed_at_utc")
        if discount_observed_at_utc > cutoff:
            raise ValueError("external discount input is later than the authorized cutoff")
        resolved_discount_time = discount_observed_at_utc

    assert resolved_forward_time is not None
    return ForwardDiscountState(
        forward=forward,
        discount_factor=discount_factor,
        expiry_utc=expiry_utc,
        observed_cutoff_utc=cutoff,
        forward_source=forward_source,
        forward_evidence=forward_evidence,
        forward_observed_at_utc=resolved_forward_time,
        discount_source=discount_source,
        discount_evidence=discount_evidence,
        discount_rate=discount_rate,
        discount_observed_at_utc=resolved_discount_time,
        data_identity=identity,
    )


def _revalidate_forward_discount(
    replay: _VerifiedReplaySessionAPI,
    view: AuthoritativeCausalView,
    state: ForwardDiscountState,
    identity: CausalDataIdentity,
) -> ForwardDiscountState:
    if type(state) is not ForwardDiscountState:
        raise ValueError("forward-discount input is not an OV1 typed state")
    require_matching_identity(state.data_identity, identity)
    canonical = make_forward_discount_state(
        replay,
        view,
        forward=state.forward,
        discount_factor=state.discount_factor,
        expiry_utc=state.expiry_utc,
        forward_source=state.forward_source,
        forward_evidence=state.forward_evidence,
        discount_source=state.discount_source,
        discount_evidence=state.discount_evidence,
        forward_observed_at_utc=(
            state.forward_observed_at_utc
            if state.forward_source is ForwardSource.EXTERNAL_MARKET_INPUT
            else None
        ),
        discount_rate=state.discount_rate,
        discount_observed_at_utc=state.discount_observed_at_utc,
    )
    if canonical != state:
        raise ValueError("forward-discount state differs from replay-verified inputs")
    return canonical


def _require_utc(value: datetime, name: str) -> None:
    offset = value.utcoffset()
    if value.tzinfo is None or offset is None or offset.total_seconds() != 0:
        raise ValueError(f"{name} must be UTC-aware")


def _valid_external_reference(value: str) -> bool:
    return re.fullmatch(r"external:[A-Za-z0-9._-]+:[0-9a-f]{64}", value) is not None


class QuoteRejectCode(StrEnum):
    MISSING_INSTRUMENT = "MISSING_INSTRUMENT"
    WRONG_EXPIRY = "WRONG_EXPIRY"
    WRONG_OPTION_TYPE = "WRONG_OPTION_TYPE"
    MISSING_TWO_SIDED_QUOTE = "MISSING_TWO_SIDED_QUOTE"
    INVALID_PRICE_OR_SIZE = "INVALID_PRICE_OR_SIZE"
    CROSSED_MARKET = "CROSSED_MARKET"
    STALE_QUOTE = "STALE_QUOTE"
    WIDE_QUOTE = "WIDE_QUOTE"


class QuoteValidity(StrEnum):
    VALID = "VALID"
    VALID_LOW_WEIGHT = "VALID_LOW_WEIGHT"
    INVALID = "INVALID"


@dataclass(frozen=True, slots=True)
class CleanOptionQuote:
    instrument_id: str
    option_type: Literal["call", "put"]
    strike: float
    expiry_utc: datetime
    bid_price: float
    bid_size: float
    ask_price: float
    ask_size: float
    mid_analytics_only: float
    mark_price: float | None
    last_price: float | None
    index_price: float | None
    underlying_price: float | None
    bid_iv: float | None
    ask_iv: float | None
    mark_iv: float | None
    delta: float | None
    gamma: float | None
    theta: float | None
    vega: float | None
    rho: float | None
    available_to_strategy_utc: datetime
    record_id: str
    relative_spread: float
    quote_weight: float
    validity: QuoteValidity
    price_unit: Literal["USDC_PER_BTC"] = "USDC_PER_BTC"
    amount_unit: Literal["BTC"] = "BTC"
    implied_volatility_unit: Literal["VENUE_REPORTED"] = "VENUE_REPORTED"
    cleaner_id: Literal["ov1.causal_option_quote_cleaner.v1"] = QUOTE_CLEANER_ID


@dataclass(frozen=True, slots=True)
class QuoteRejection:
    instrument_id: str | None
    code: QuoteRejectCode
    record_id: str | None
    validity: Literal["INVALID"] = "INVALID"


@dataclass(frozen=True, slots=True)
class QuoteCleaningResult:
    quotes: tuple[CleanOptionQuote, ...]
    rejections: tuple[QuoteRejection, ...]
    data_identity: CausalDataIdentity
    observed_cutoff_utc: datetime
    input_quote_count: int
    invalid_quote_count: int
    low_weight_quote_count: int
    cleaner_id: Literal["ov1.causal_option_quote_cleaner.v1"] = QUOTE_CLEANER_ID


def _classify_option_quote(
    instrument: NormalizedInstrument,
    ticker: NormalizedOptionTicker,
    *,
    available_at_utc: datetime,
    record_id: str,
    cutoff_utc: datetime,
    expiry_utc: datetime,
) -> CleanOptionQuote | QuoteRejection:
    instrument_id = ticker.instrument_id
    if instrument.instrument_id != instrument_id:
        return QuoteRejection(instrument_id, QuoteRejectCode.MISSING_INSTRUMENT, record_id)
    if instrument.expiration_time_utc != expiry_utc:
        return QuoteRejection(instrument_id, QuoteRejectCode.WRONG_EXPIRY, record_id)
    if instrument.option_type not in ("call", "put") or instrument.strike is None:
        return QuoteRejection(instrument_id, QuoteRejectCode.WRONG_OPTION_TYPE, record_id)
    age_seconds = (cutoff_utc - available_at_utc).total_seconds()
    if age_seconds < 0.0 or age_seconds > QUANT_TOLERANCES.quote_max_age_seconds:
        return QuoteRejection(instrument_id, QuoteRejectCode.STALE_QUOTE, record_id)
    if any(
        value is None
        for value in (
            ticker.best_bid_price,
            ticker.best_bid_amount,
            ticker.best_ask_price,
            ticker.best_ask_amount,
        )
    ):
        return QuoteRejection(instrument_id, QuoteRejectCode.MISSING_TWO_SIDED_QUOTE, record_id)
    bid = _finite_number(ticker.best_bid_price)
    bid_size = _finite_number(ticker.best_bid_amount)
    ask = _finite_number(ticker.best_ask_price)
    ask_size = _finite_number(ticker.best_ask_amount)
    strike = _finite_number(instrument.strike)
    if (
        bid is None
        or bid_size is None
        or ask is None
        or ask_size is None
        or strike is None
        or bid < 0.0
        or ask <= 0.0
        or bid_size <= 0.0
        or ask_size <= 0.0
        or strike <= 0.0
    ):
        return QuoteRejection(instrument_id, QuoteRejectCode.INVALID_PRICE_OR_SIZE, record_id)
    if bid > ask:
        return QuoteRejection(instrument_id, QuoteRejectCode.CROSSED_MARKET, record_id)
    mid = (bid + ask) / 2.0
    if not isfinite(mid) or mid <= 0.0:
        return QuoteRejection(instrument_id, QuoteRejectCode.INVALID_PRICE_OR_SIZE, record_id)
    relative_spread = (ask - bid) / mid
    if not isfinite(relative_spread):
        return QuoteRejection(instrument_id, QuoteRejectCode.INVALID_PRICE_OR_SIZE, record_id)
    if relative_spread > QUANT_TOLERANCES.quote_max_relative_spread:
        return QuoteRejection(instrument_id, QuoteRejectCode.WIDE_QUOTE, record_id)
    low_weight = relative_spread > QUANT_TOLERANCES.quote_low_weight_relative_spread
    return CleanOptionQuote(
        instrument_id=instrument_id,
        option_type=cast(Literal["call", "put"], instrument.option_type),
        strike=strike,
        expiry_utc=expiry_utc,
        bid_price=bid,
        bid_size=bid_size,
        ask_price=ask,
        ask_size=ask_size,
        mid_analytics_only=mid,
        mark_price=_finite_number(ticker.mark_price),
        last_price=_finite_number(ticker.last_price),
        index_price=_finite_number(ticker.index_price),
        underlying_price=_finite_number(ticker.underlying_price),
        bid_iv=_finite_number(ticker.bid_iv),
        ask_iv=_finite_number(ticker.ask_iv),
        mark_iv=_finite_number(ticker.mark_iv),
        delta=_finite_number(ticker.delta),
        gamma=_finite_number(ticker.gamma),
        theta=_finite_number(ticker.theta),
        vega=_finite_number(ticker.vega),
        rho=_finite_number(ticker.rho),
        available_to_strategy_utc=available_at_utc,
        record_id=record_id,
        relative_spread=relative_spread,
        quote_weight=(QUANT_TOLERANCES.low_spread_quote_weight if low_weight else 1.0),
        validity=(QuoteValidity.VALID_LOW_WEIGHT if low_weight else QuoteValidity.VALID),
    )


def clean_option_quotes(
    replay: _VerifiedReplaySessionAPI,
    view: AuthoritativeCausalView,
    *,
    expiry_utc: datetime,
) -> QuoteCleaningResult:
    """Keep only the latest fresh, positive-size, two-sided option quote per instrument."""

    _require_utc(expiry_utc, "expiry_utc")
    validated, records = require_causal_view(replay, view)
    identity = causal_identity(validated)
    cutoff = identity.observed_cutoff_utc
    instruments: dict[str, NormalizedInstrument] = {}
    latest_tickers: dict[str, tuple[NormalizedOptionTicker, datetime, str]] = {}
    for record in records:
        payload = record.payload
        if isinstance(payload, NormalizedInstrument) and payload.product_kind == "option":
            instruments[payload.instrument_id] = payload
        elif isinstance(payload, NormalizedOptionTicker):
            latest_tickers[payload.instrument_id] = (
                payload,
                record.available_to_strategy_time,
                record.record_id,
            )

    accepted: list[CleanOptionQuote] = []
    rejected: list[QuoteRejection] = []
    for instrument_id, (ticker, available, record_id) in latest_tickers.items():
        instrument = instruments.get(instrument_id)
        if instrument is None:
            rejected.append(
                QuoteRejection(instrument_id, QuoteRejectCode.MISSING_INSTRUMENT, record_id)
            )
            continue
        classification = _classify_option_quote(
            instrument,
            ticker,
            available_at_utc=available,
            record_id=record_id,
            cutoff_utc=cutoff,
            expiry_utc=expiry_utc,
        )
        if isinstance(classification, CleanOptionQuote):
            accepted.append(classification)
        else:
            rejected.append(classification)
    accepted.sort(key=lambda item: (item.strike, item.option_type, item.instrument_id))
    return QuoteCleaningResult(
        quotes=tuple(accepted),
        rejections=tuple(rejected),
        data_identity=identity,
        observed_cutoff_utc=cutoff,
        input_quote_count=len(latest_tickers),
        invalid_quote_count=len(rejected),
        low_weight_quote_count=sum(
            quote.validity is QuoteValidity.VALID_LOW_WEIGHT for quote in accepted
        ),
    )


def _finite_number(value: Decimal | None) -> float | None:
    if value is None:
        return None
    converted = float(value)
    return converted if isfinite(converted) else None


@dataclass(frozen=True, slots=True)
class TotalVariancePoint:
    expiry_utc: datetime
    log_moneyness: float
    total_variance: float


@dataclass(frozen=True, slots=True)
class CalendarArbitrageCheck:
    valid: bool
    violations: tuple[tuple[datetime, datetime, float], ...]


class SurfaceFailureCode(StrEnum):
    INVALID_OPTION_QUOTE = "INVALID_OPTION_QUOTE"
    IV_SOLVER_FAILURE = "IV_SOLVER_FAILURE"
    LOW_VEGA = "LOW_VEGA"
    SURFACE_ARBITRAGE_VIOLATION = "SURFACE_ARBITRAGE_VIOLATION"
    INSUFFICIENT_SURFACE_SUPPORT = "INSUFFICIENT_SURFACE_SUPPORT"
    DATASET_IDENTITY_MISMATCH = "DATASET_IDENTITY_MISMATCH"


@dataclass(frozen=True, slots=True)
class MinimumSurfacePoint:
    expiry_utc: datetime
    forward: float
    strike: float
    log_moneyness: float
    implied_volatility: float
    total_variance: float
    call_price_analytics_only: float
    relative_spread: float
    quote_weight: float
    quote_validity: QuoteValidity
    source_instrument_ids: tuple[str, ...]
    price_unit: Literal["USDC_PER_BTC"] = "USDC_PER_BTC"
    volatility_unit: Literal["DECIMAL_ANNUALIZED"] = "DECIMAL_ANNUALIZED"
    total_variance_unit: Literal["DIMENSIONLESS"] = "DIMENSIONLESS"


@dataclass(frozen=True, slots=True)
class MinimumSurfaceSlice:
    model_id: Literal["ov1.minimum_call_slice.v1"]
    expiry_utc: datetime
    forward: float
    discount_factor: float
    tau_years: float
    points: tuple[MinimumSurfacePoint, ...]
    call_nodes: tuple[CallPriceNode, ...]
    input_quote_count: int
    invalid_quote_count: int
    low_weight_quote_count: int
    minimum_strike: float | None
    maximum_strike: float | None
    static_arbitrage_status: Literal["PASS", "FAIL", "UNTESTABLE"]
    support_status: Literal["ADEQUATE", "INSUFFICIENT"]
    validity: Literal["VALID", "DEGRADED", "INSUFFICIENT", "INVALID"]
    failure_codes: tuple[SurfaceFailureCode, ...]
    data_identity: CausalDataIdentity
    cutoff_utc: datetime
    uncertainty_method: str = "BID_ASK_RETAINED_MIDPOINT_NOT_PROPAGATED"


def _validate_call_nodes(
    call_nodes: tuple[CallPriceNode, ...], forward: float, discount_factor: float
) -> tuple[bool, tuple[str, ...]]:
    if not isfinite(forward) or forward <= 0.0:
        return False, ("INVALID_FORWARD",)
    if not isfinite(discount_factor) or discount_factor <= 0.0:
        return False, ("INVALID_DISCOUNT_FACTOR",)
    if len(call_nodes) < 3:
        return False, ("INSUFFICIENT_SURFACE_SUPPORT",)
    nodes = tuple(sorted(call_nodes, key=lambda item: item.strike))
    if any(
        not isfinite(node.strike)
        or node.strike <= 0.0
        or not isfinite(node.call_price_analytics_only)
        or node.call_price_analytics_only < 0.0
        for node in nodes
    ):
        return False, ("INVALID_CALL_NODE",)
    if len({node.strike for node in nodes}) != len(nodes):
        return False, ("DUPLICATE_STRIKES",)
    violations: list[str] = []
    for node in nodes:
        lower = discount_factor * max(forward - node.strike, 0.0)
        upper = discount_factor * forward
        if node.call_price_analytics_only < lower - QUANT_TOLERANCES.price_absolute:
            violations.append("CALL_BELOW_INTRINSIC")
        if node.call_price_analytics_only > upper + QUANT_TOLERANCES.price_absolute:
            violations.append("CALL_ABOVE_FORWARD_BOUND")
    slopes = tuple(
        (right.call_price_analytics_only - left.call_price_analytics_only)
        / (right.strike - left.strike)
        for left, right in zip(nodes[:-1], nodes[1:], strict=True)
    )
    for slope in slopes:
        if slope > QUANT_TOLERANCES.probability_absolute:
            violations.append("CALL_PRICE_NOT_MONOTONE")
        if slope < -discount_factor - QUANT_TOLERANCES.probability_absolute:
            violations.append("CALL_VERTICAL_SPREAD_LOWER_BOUND")
    if any(
        right < left - QUANT_TOLERANCES.probability_absolute
        for left, right in zip(slopes[:-1], slopes[1:], strict=True)
    ):
        violations.append("CALL_SLICE_NOT_CONVEX")
    return not violations, tuple(dict.fromkeys(violations))


def check_calendar_total_variance(
    points: tuple[TotalVariancePoint, ...],
    *,
    tolerance: float = QUANT_TOLERANCES.probability_absolute,
) -> CalendarArbitrageCheck:
    """Require total variance to be nondecreasing at each matched log-moneyness."""

    if not isfinite(tolerance) or tolerance < 0.0:
        raise ValueError("calendar tolerance must be finite and nonnegative")
    by_moneyness: dict[float, list[TotalVariancePoint]] = {}
    for point in points:
        _require_utc(point.expiry_utc, "expiry_utc")
        if not isfinite(point.log_moneyness) or not isfinite(point.total_variance):
            raise ValueError("calendar surface points must be finite")
        if point.total_variance < 0.0:
            raise ValueError("total variance must be nonnegative")
        by_moneyness.setdefault(point.log_moneyness, []).append(point)
    violations: list[tuple[datetime, datetime, float]] = []
    for row in by_moneyness.values():
        ordered = sorted(row, key=lambda point: point.expiry_utc)
        for left, right in zip(ordered[:-1], ordered[1:], strict=True):
            decrease = left.total_variance - right.total_variance
            if decrease > tolerance:
                violations.append((left.expiry_utc, right.expiry_utc, decrease))
    return CalendarArbitrageCheck(not violations, tuple(violations))


class QFailureCode(StrEnum):
    INSUFFICIENT_Q_CROSS_SECTION = "INSUFFICIENT_Q_CROSS_SECTION"
    FORWARD_DISCOUNT_IDENTITY_MISMATCH = "FORWARD_DISCOUNT_IDENTITY_MISMATCH"
    DATASET_IDENTITY_MISMATCH = "DATASET_IDENTITY_MISMATCH"
    INVALID_FORWARD_DISCOUNT_PROVENANCE = "INVALID_FORWARD_DISCOUNT_PROVENANCE"
    INVALID_CALL_SURFACE = "INVALID_CALL_SURFACE"
    SURFACE_ARBITRAGE_VIOLATION = "SURFACE_ARBITRAGE_VIOLATION"
    UNSUPPORTED_TAIL_BOUNDARY = "UNSUPPORTED_TAIL_BOUNDARY"
    INVALID_Q_PROJECTION = "INVALID_Q_PROJECTION"
    Q_NORMALIZATION_FAILURE = "Q_NORMALIZATION_FAILURE"
    Q_MEAN_FORWARD_MISMATCH = "Q_MEAN_FORWARD_MISMATCH"
    INVALID_OPTION_QUOTE = "INVALID_OPTION_QUOTE"
    IV_SOLVER_FAILURE = "IV_SOLVER_FAILURE"


class QProjectionError(ValueError):
    def __init__(self, code: QFailureCode, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True, slots=True)
class CallPriceNode:
    strike: float
    call_price_analytics_only: float
    source_instrument_ids: tuple[str, ...]


def build_minimum_surface_slice(
    replay: _VerifiedReplaySessionAPI,
    view: AuthoritativeCausalView,
    *,
    forward_discount: ForwardDiscountState,
) -> MinimumSurfaceSlice:
    """Build one causal expiry slice with IV, total variance, weights and arbitrage status."""

    validated, _ = require_causal_view(replay, view)
    identity = causal_identity(validated)
    canonical = _revalidate_forward_discount(replay, validated, forward_discount, identity)
    cleaned = clean_option_quotes(replay, validated, expiry_utc=canonical.expiry_utc)
    tau_years = canonical.tau_years
    failures: list[SurfaceFailureCode] = []
    invalid_count = sum(
        rejection.code is not QuoteRejectCode.WRONG_EXPIRY for rejection in cleaned.rejections
    )
    if invalid_count:
        failures.append(SurfaceFailureCode.INVALID_OPTION_QUOTE)

    iv_by_instrument: dict[str, tuple[CleanOptionQuote, float]] = {}
    for quote in cleaned.quotes:
        iv_result = implied_vol_bisection(
            quote.option_type,
            quote.mid_analytics_only,
            canonical.forward,
            quote.strike,
            tau_years,
            canonical.discount_factor,
        )
        if not iv_result.converged or iv_result.vol is None:
            failures.append(SurfaceFailureCode.IV_SOLVER_FAILURE)
            invalid_count += 1
            continue
        quote_vega = black76_vega(
            canonical.forward,
            quote.strike,
            tau_years,
            iv_result.vol,
            canonical.discount_factor,
        )
        if quote_vega <= QUANT_TOLERANCES.minimum_vega:
            failures.append(SurfaceFailureCode.LOW_VEGA)
            invalid_count += 1
            continue
        iv_by_instrument[quote.instrument_id] = (quote, iv_result.vol)

    grouped: dict[float, dict[str, tuple[CleanOptionQuote, float]]] = {}
    for quote, volatility in iv_by_instrument.values():
        grouped.setdefault(quote.strike, {})[quote.option_type] = (quote, volatility)

    points: list[MinimumSurfacePoint] = []
    call_nodes: list[CallPriceNode] = []
    for strike, sides in sorted(grouped.items()):
        call_row = sides.get("call")
        put_row = sides.get("put")
        if call_row is not None:
            chosen, volatility = call_row
            call_price = chosen.mid_analytics_only
            source_ids = [chosen.instrument_id]
            if put_row is not None:
                put, _ = put_row
                parity_difference = (
                    call_price
                    - put.mid_analytics_only
                    - canonical.discount_factor * (canonical.forward - strike)
                )
                parity_band = (
                    (chosen.ask_price - chosen.bid_price) / 2.0
                    + (put.ask_price - put.bid_price) / 2.0
                    + QUANT_TOLERANCES.price_absolute
                )
                if abs(parity_difference) > parity_band:
                    failures.append(SurfaceFailureCode.SURFACE_ARBITRAGE_VIOLATION)
                    invalid_count += 2
                    continue
                source_ids.append(put.instrument_id)
        elif put_row is not None:
            chosen, volatility = put_row
            call_price = chosen.mid_analytics_only + canonical.discount_factor * (
                canonical.forward - strike
            )
            source_ids = [chosen.instrument_id]
        else:
            continue

        point = MinimumSurfacePoint(
            expiry_utc=canonical.expiry_utc,
            forward=canonical.forward,
            strike=strike,
            log_moneyness=log(strike / canonical.forward),
            implied_volatility=volatility,
            total_variance=volatility * volatility * tau_years,
            call_price_analytics_only=call_price,
            relative_spread=chosen.relative_spread,
            quote_weight=chosen.quote_weight,
            quote_validity=chosen.validity,
            source_instrument_ids=tuple(source_ids),
        )
        points.append(point)
        call_nodes.append(CallPriceNode(strike, call_price, tuple(source_ids)))

    ordered_calls = tuple(sorted(call_nodes, key=lambda item: item.strike))
    if len(ordered_calls) < QUANT_TOLERANCES.minimum_q_strikes:
        failures.append(SurfaceFailureCode.INSUFFICIENT_SURFACE_SUPPORT)
    if len(ordered_calls) < 3:
        arb_status: Literal["PASS", "FAIL", "UNTESTABLE"] = "UNTESTABLE"
    else:
        arbitrage_valid, _ = _validate_call_nodes(
            ordered_calls, canonical.forward, canonical.discount_factor
        )
        arb_status = "PASS" if arbitrage_valid else "FAIL"
        if not arbitrage_valid:
            failures.append(SurfaceFailureCode.SURFACE_ARBITRAGE_VIOLATION)

    support_status: Literal["ADEQUATE", "INSUFFICIENT"] = (
        "ADEQUATE" if len(ordered_calls) >= QUANT_TOLERANCES.minimum_q_strikes else "INSUFFICIENT"
    )
    deduplicated_failures = tuple(dict.fromkeys(failures))
    if (
        arb_status == "FAIL"
        or SurfaceFailureCode.SURFACE_ARBITRAGE_VIOLATION in deduplicated_failures
    ):
        validity: Literal["VALID", "DEGRADED", "INSUFFICIENT", "INVALID"] = "INVALID"
    elif support_status == "INSUFFICIENT":
        validity = "INSUFFICIENT"
    elif invalid_count or deduplicated_failures:
        validity = "DEGRADED"
    else:
        validity = "VALID"
    return MinimumSurfaceSlice(
        model_id=SURFACE_MODEL_ID,
        expiry_utc=canonical.expiry_utc,
        forward=canonical.forward,
        discount_factor=canonical.discount_factor,
        tau_years=tau_years,
        points=tuple(points),
        call_nodes=ordered_calls,
        input_quote_count=cleaned.input_quote_count,
        invalid_quote_count=invalid_count,
        low_weight_quote_count=cleaned.low_weight_quote_count,
        minimum_strike=ordered_calls[0].strike if ordered_calls else None,
        maximum_strike=ordered_calls[-1].strike if ordered_calls else None,
        static_arbitrage_status=arb_status,
        support_status=support_status,
        validity=validity,
        failure_codes=deduplicated_failures,
        data_identity=identity,
        cutoff_utc=identity.observed_cutoff_utc,
    )


@dataclass(frozen=True, slots=True)
class QDistribution:
    support_terminal_prices: tuple[float, ...]
    probabilities: tuple[float, ...]
    mean_terminal_price: float
    lower_boundary_mass: float
    mass_above_last_observed_strike: float
    maximum_observed_strike: float
    terminal_upper_support: float
    bounded_support_assumption: bool
    data_identity: CausalDataIdentity | None = None
    expiry_utc: datetime | None = None
    cutoff_utc: datetime | None = None
    forward_source: ForwardSource | None = None
    discount_source: DiscountSource | None = None
    source_surface_model_id: str | None = None
    source_surface_validity: Literal["VALID", "DEGRADED", "INSUFFICIENT", "INVALID"] | None = None
    distribution_label: Literal["RISK_NEUTRAL_MARKET_PRICING_DISTRIBUTION"] = (
        "RISK_NEUTRAL_MARKET_PRICING_DISTRIBUTION"
    )
    model_id: Literal["ov1.discrete_risk_neutral_q.v1"] = "ov1.discrete_risk_neutral_q.v1"
    variance_terminal_price: float = 0.0
    expected_absolute_move: float = 0.0
    q05_terminal_price: float = 0.0
    q50_terminal_price: float = 0.0
    q95_terminal_price: float = 0.0
    probability_below_forward: float = 0.0
    probability_above_forward: float = 0.0
    skewness_terminal_price: float = 0.0
    mean_consistency_tolerance: float = QUANT_TOLERANCES.price_absolute
    uncertainty_method: str = "DETERMINISTIC_MIDPOINT_NO_SAMPLING_INTERVAL"
    execution_validated: Literal[False] = False


@dataclass(frozen=True, slots=True)
class QEstimationResult:
    distribution: QDistribution | None
    failure_codes: tuple[QFailureCode, ...]
    usable_unique_strikes: int
    rejected_quote_count: int
    input_quote_count: int
    invalid_quote_count: int
    low_weight_quote_count: int
    data_identity: CausalDataIdentity
    forward_source: ForwardSource
    discount_source: DiscountSource
    surface: MinimumSurfaceSlice | None
    status: Literal["VALID", "DEGRADED", "INSUFFICIENT", "INVALID"]
    model_id: Literal["ov1.discrete_risk_neutral_q.v1"] = "ov1.discrete_risk_neutral_q.v1"


def _project_q_from_calls(
    call_nodes: tuple[CallPriceNode, ...],
    *,
    forward: float,
    discount_factor: float,
    terminal_upper_support: float,
) -> QDistribution:
    """Pure synthetic fixture projector; production Q must enter through the replay gate."""

    if not all(isfinite(value) for value in (forward, discount_factor, terminal_upper_support)):
        raise QProjectionError(QFailureCode.INVALID_Q_PROJECTION, "Q inputs must be finite")
    if forward <= 0.0 or discount_factor <= 0.0:
        raise QProjectionError(
            QFailureCode.INVALID_Q_PROJECTION, "forward and discount factor must be positive"
        )
    if not isfinite(discount_factor * forward) or not isfinite(
        discount_factor * terminal_upper_support
    ):
        raise QProjectionError(
            QFailureCode.INVALID_Q_PROJECTION, "discounted forward and support must be finite"
        )
    nodes = tuple(sorted(call_nodes, key=lambda item: item.strike))
    if len(nodes) < QUANT_TOLERANCES.minimum_q_strikes:
        raise QProjectionError(
            QFailureCode.INSUFFICIENT_Q_CROSS_SECTION,
            QFailureCode.INSUFFICIENT_Q_CROSS_SECTION.value,
        )
    if any(
        not isfinite(node.strike)
        or not isfinite(node.call_price_analytics_only)
        or node.strike <= 0.0
        or node.call_price_analytics_only < 0.0
        or not isfinite(discount_factor * node.strike)
        for node in nodes
    ):
        raise QProjectionError(
            QFailureCode.INVALID_Q_PROJECTION,
            "call strikes and analytics prices must be finite and nonnegative",
        )
    strikes = tuple(node.strike for node in nodes)
    if len(set(strikes)) != len(strikes):
        raise QProjectionError(
            QFailureCode.SURFACE_ARBITRAGE_VIOLATION, "Q call slice contains duplicate strikes"
        )
    if terminal_upper_support <= strikes[-1]:
        raise QProjectionError(
            QFailureCode.UNSUPPORTED_TAIL_BOUNDARY,
            QFailureCode.UNSUPPORTED_TAIL_BOUNDARY.value,
        )

    support = (0.0, *strikes, terminal_upper_support)
    prices = (
        discount_factor * forward,
        *(node.call_price_analytics_only for node in nodes),
        0.0,
    )
    price_tolerance = QUANT_TOLERANCES.price_absolute
    slope_tolerance = QUANT_TOLERANCES.probability_absolute
    for strike, call_value in zip(
        strikes, (node.call_price_analytics_only for node in nodes), strict=True
    ):
        lower = discount_factor * max(forward - strike, 0.0)
        upper = discount_factor * forward
        if call_value < lower - price_tolerance or call_value > upper + price_tolerance:
            raise QProjectionError(
                QFailureCode.SURFACE_ARBITRAGE_VIOLATION,
                "call slice violates Black-76 no-arbitrage bounds",
            )

    slopes = tuple(
        (right_price - left_price) / (right_strike - left_strike)
        for left_strike, right_strike, left_price, right_price in zip(
            support[:-1], support[1:], prices[:-1], prices[1:], strict=True
        )
    )
    if any(
        slope < -discount_factor - slope_tolerance or slope > slope_tolerance for slope in slopes
    ):
        raise QProjectionError(
            QFailureCode.SURFACE_ARBITRAGE_VIOLATION,
            "call slice violates monotonicity or bounded slope",
        )
    if any(
        right < left - slope_tolerance for left, right in zip(slopes[:-1], slopes[1:], strict=True)
    ):
        raise QProjectionError(
            QFailureCode.SURFACE_ARBITRAGE_VIOLATION, "call slice violates convexity"
        )

    raw_masses = [1.0 + slopes[0] / discount_factor]
    raw_masses.extend(
        (right - left) / discount_factor
        for left, right in zip(slopes[:-1], slopes[1:], strict=True)
    )
    raw_masses.append(-slopes[-1] / discount_factor)
    probability_tolerance = QUANT_TOLERANCES.probability_absolute
    if any(mass < -probability_tolerance for mass in raw_masses):
        raise QProjectionError(
            QFailureCode.Q_NORMALIZATION_FAILURE,
            "call slope changes imply negative Q probability mass",
        )
    masses = [max(0.0, mass) for mass in raw_masses]
    total = sum(masses)
    if not isfinite(total) or abs(total - 1.0) > probability_tolerance:
        raise QProjectionError(
            QFailureCode.Q_NORMALIZATION_FAILURE,
            "risk-neutral probability mass does not normalize",
        )
    masses = [mass / total for mass in masses]
    mean = sum(price_value * mass for price_value, mass in zip(support, masses, strict=True))
    if abs(mean - forward) > max(price_tolerance, forward * probability_tolerance):
        raise QProjectionError(
            QFailureCode.Q_MEAN_FORWARD_MISMATCH,
            "risk-neutral distribution mean does not match the forward",
        )
    max_observed = strikes[-1]
    variance = sum(
        mass * (price_value - mean) ** 2 for price_value, mass in zip(support, masses, strict=True)
    )
    expected_absolute_move = sum(
        mass * abs(price_value - forward) for price_value, mass in zip(support, masses, strict=True)
    )
    q05 = _discrete_quantile(support, masses, 0.05)
    q50 = _discrete_quantile(support, masses, 0.50)
    q95 = _discrete_quantile(support, masses, 0.95)
    skewness = (
        sum(
            mass * (price_value - mean) ** 3
            for price_value, mass in zip(support, masses, strict=True)
        )
        / (variance**1.5)
        if variance > 0.0
        else 0.0
    )
    if not all(isfinite(value) for value in (variance, expected_absolute_move, skewness)):
        raise QProjectionError(
            QFailureCode.INVALID_Q_PROJECTION, "Q statistics exceed finite arithmetic"
        )
    return QDistribution(
        support_terminal_prices=support,
        probabilities=tuple(masses),
        mean_terminal_price=mean,
        lower_boundary_mass=masses[0],
        mass_above_last_observed_strike=sum(
            mass
            for price_value, mass in zip(support, masses, strict=True)
            if price_value > max_observed
        ),
        maximum_observed_strike=max_observed,
        terminal_upper_support=terminal_upper_support,
        bounded_support_assumption=True,
        variance_terminal_price=variance,
        expected_absolute_move=expected_absolute_move,
        q05_terminal_price=q05,
        q50_terminal_price=q50,
        q95_terminal_price=q95,
        probability_below_forward=sum(
            mass for price_value, mass in zip(support, masses, strict=True) if price_value < forward
        ),
        probability_above_forward=sum(
            mass for price_value, mass in zip(support, masses, strict=True) if price_value > forward
        ),
        skewness_terminal_price=skewness,
    )


def _discrete_quantile(
    support: tuple[float, ...], probabilities: list[float], quantile: float
) -> float:
    cumulative = 0.0
    for value, probability in zip(support, probabilities, strict=True):
        cumulative += probability
        if cumulative + QUANT_TOLERANCES.probability_absolute >= quantile:
            return value
    return support[-1]


def estimate_q_distribution(
    replay: _VerifiedReplaySessionAPI,
    view: AuthoritativeCausalView,
    *,
    forward_discount: ForwardDiscountState,
    terminal_upper_support: float,
) -> QEstimationResult:
    validated, _ = require_causal_view(replay, view)
    identity = causal_identity(validated)
    try:
        verified_forward_discount = _revalidate_forward_discount(
            replay, validated, forward_discount, identity
        )
    except (AttributeError, TypeError, ValueError):
        if (
            type(forward_discount) is ForwardDiscountState
            and forward_discount.data_identity != identity
        ):
            failure = QFailureCode.FORWARD_DISCOUNT_IDENTITY_MISMATCH
        else:
            failure = QFailureCode.INVALID_FORWARD_DISCOUNT_PROVENANCE
        return QEstimationResult(
            distribution=None,
            failure_codes=(failure,),
            usable_unique_strikes=0,
            rejected_quote_count=0,
            input_quote_count=0,
            invalid_quote_count=0,
            low_weight_quote_count=0,
            data_identity=identity,
            forward_source=getattr(
                forward_discount, "forward_source", ForwardSource.EXTERNAL_MARKET_INPUT
            ),
            discount_source=getattr(
                forward_discount, "discount_source", DiscountSource.EXTERNAL_DISCOUNT_FACTOR
            ),
            surface=None,
            status="INVALID",
        )

    surface = build_minimum_surface_slice(
        replay, validated, forward_discount=verified_forward_discount
    )
    failures: list[QFailureCode] = []
    if SurfaceFailureCode.INVALID_OPTION_QUOTE in surface.failure_codes:
        failures.append(QFailureCode.INVALID_OPTION_QUOTE)
    if SurfaceFailureCode.IV_SOLVER_FAILURE in surface.failure_codes:
        failures.append(QFailureCode.IV_SOLVER_FAILURE)
    if SurfaceFailureCode.SURFACE_ARBITRAGE_VIOLATION in surface.failure_codes:
        failures.append(QFailureCode.SURFACE_ARBITRAGE_VIOLATION)
    if surface.support_status == "INSUFFICIENT":
        failures.append(QFailureCode.INSUFFICIENT_Q_CROSS_SECTION)

    distribution: QDistribution | None = None
    if (
        surface.support_status == "ADEQUATE"
        and surface.static_arbitrage_status == "PASS"
        and surface.validity != "INVALID"
    ):
        try:
            distribution = _project_q_from_calls(
                surface.call_nodes,
                forward=verified_forward_discount.forward,
                discount_factor=verified_forward_discount.discount_factor,
                terminal_upper_support=terminal_upper_support,
            )
            distribution = replace(
                distribution,
                data_identity=identity,
                expiry_utc=verified_forward_discount.expiry_utc,
                cutoff_utc=identity.observed_cutoff_utc,
                forward_source=verified_forward_discount.forward_source,
                discount_source=verified_forward_discount.discount_source,
                source_surface_model_id=surface.model_id,
                source_surface_validity=surface.validity,
            )
        except QProjectionError as exc:
            failures.append(exc.code)
    elif QFailureCode.INSUFFICIENT_Q_CROSS_SECTION not in failures:
        failures.append(QFailureCode.SURFACE_ARBITRAGE_VIOLATION)

    failures = list(dict.fromkeys(failures))
    if distribution is not None and surface.validity == "VALID":
        status: Literal["VALID", "DEGRADED", "INSUFFICIENT", "INVALID"] = "VALID"
    elif distribution is not None:
        status = "DEGRADED"
    elif QFailureCode.INSUFFICIENT_Q_CROSS_SECTION in failures:
        status = "INSUFFICIENT"
    else:
        status = "INVALID"
    return QEstimationResult(
        distribution=distribution,
        failure_codes=tuple(failures),
        usable_unique_strikes=len(surface.call_nodes),
        rejected_quote_count=surface.invalid_quote_count,
        input_quote_count=surface.input_quote_count,
        invalid_quote_count=surface.invalid_quote_count,
        low_weight_quote_count=surface.low_weight_quote_count,
        data_identity=identity,
        forward_source=verified_forward_discount.forward_source,
        discount_source=verified_forward_discount.discount_source,
        surface=surface,
        status=status,
    )
