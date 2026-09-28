"""Causal, horizon-aligned empirical physical-return distribution (P*)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from math import ceil, exp, isfinite, log, sqrt
from typing import Literal

from ov1.market.data import NormalizedIndexPrice
from ov1.market.normalize import AuthoritativeCausalView, _VerifiedReplaySessionAPI
from ov1.quant.contracts import (
    QUANT_TOLERANCES,
    CausalDataIdentity,
    causal_identity,
    require_causal_view,
)

PHYSICAL_MODEL_ID: Literal["ov1.physical.empirical_horizon_returns.v1"] = (
    "ov1.physical.empirical_horizon_returns.v1"
)


class PhysicalFailureCode(StrEnum):
    NO_INDEX_PRICE_HISTORY = "NO_INDEX_PRICE_HISTORY"
    NO_HORIZON_ALIGNED_RETURNS = "NO_HORIZON_ALIGNED_RETURNS"
    INSUFFICIENT_P_HISTORY = "INSUFFICIENT_P_HISTORY"
    DUPLICATE_TIMESTAMP_CONFLICT = "DUPLICATE_TIMESTAMP_CONFLICT"
    INVALID_PRICE_HISTORY = "INVALID_PRICE_HISTORY"
    INVALID_P_FORECAST = "INVALID_P_FORECAST"
    TRAINING_CUTOFF_VIOLATION = "TRAINING_CUTOFF_VIOLATION"
    DATASET_IDENTITY_MISMATCH = "DATASET_IDENTITY_MISMATCH"


class PhysicalProjectionError(ValueError):
    def __init__(self, code: PhysicalFailureCode, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True, slots=True)
class PhysicalDistribution:
    estimator: Literal["empirical_nonoverlapping_horizon_log_returns"]
    model_id: Literal["ov1.physical.empirical_horizon_returns.v1"]
    data_identity: CausalDataIdentity
    dataset_identity: str
    decision_cutoff_utc: datetime
    training_cutoff_utc: datetime
    horizon_seconds: int
    horizon_unit: Literal["SECONDS"]
    starting_reference_price: float
    terminal_price_unit: Literal["USDC_PER_BTC"]
    sample_count: int
    log_returns: tuple[float, ...]
    terminal_prices: tuple[float, ...]
    probabilities: tuple[float, ...]
    mean_log_return: float
    variance_log_return: float
    sample_std_log_return: float
    standard_error_mean_log_return: float
    sample_skewness_log_return: float
    sample_excess_kurtosis_log_return: float | None
    mean_terminal_price: float
    variance_terminal_price: float
    median_terminal_price: float
    expected_absolute_move: float
    probability_up: float
    probability_down: float
    q05_log_return: float
    q50_log_return: float
    q95_log_return: float
    q05_terminal_price: float
    q50_terminal_price: float
    q95_terminal_price: float
    expected_shortfall_05_log_return: float
    expected_shortfall_95_log_return: float
    expected_shortfall_05_terminal_price: float
    expected_shortfall_95_terminal_price: float
    uncertainty_method: str
    distribution_label: Literal["PHYSICAL_EMPIRICAL_FORECAST_P_STAR"] = (
        "PHYSICAL_EMPIRICAL_FORECAST_P_STAR"
    )
    validity: Literal["VALID"] = "VALID"


@dataclass(frozen=True, slots=True)
class PhysicalEstimationResult:
    distribution: PhysicalDistribution | None
    failure_codes: tuple[PhysicalFailureCode, ...]
    observed_index_points: int
    aligned_return_count: int
    data_identity: CausalDataIdentity
    training_cutoff_utc: datetime
    horizon_seconds: int
    model_id: Literal["ov1.physical.empirical_horizon_returns.v1"] = PHYSICAL_MODEL_ID
    validity: Literal["VALID", "INSUFFICIENT", "INVALID"] = "INVALID"


@dataclass(frozen=True, slots=True)
class _PricePoint:
    available_utc: datetime
    price: float
    record_id: str


def estimate_physical_distribution(
    replay: _VerifiedReplaySessionAPI,
    view: AuthoritativeCausalView,
    *,
    horizon_seconds: int,
    index_name: str = "btc_usdc",
) -> PhysicalEstimationResult:
    """Build empirical P* only from index observations inside a verified causal prefix."""

    validated, records = require_causal_view(replay, view)
    identity = causal_identity(validated)
    cutoff = identity.observed_cutoff_utc
    if type(horizon_seconds) is not int or horizon_seconds <= 0:
        return PhysicalEstimationResult(
            None,
            (PhysicalFailureCode.INVALID_PRICE_HISTORY,),
            0,
            0,
            identity,
            cutoff,
            horizon_seconds,
        )

    points: list[_PricePoint] = []
    for record in records:
        payload = record.payload
        if not isinstance(payload, NormalizedIndexPrice) or payload.index_name != index_name:
            continue
        value = float(payload.price)
        if not isfinite(value) or value <= 0.0:
            return PhysicalEstimationResult(
                None,
                (PhysicalFailureCode.INVALID_PRICE_HISTORY,),
                len(points),
                0,
                identity,
                cutoff,
                horizon_seconds,
            )
        points.append(_PricePoint(record.available_to_strategy_time, value, record.record_id))

    if not points:
        return PhysicalEstimationResult(
            None,
            (PhysicalFailureCode.NO_INDEX_PRICE_HISTORY,),
            0,
            0,
            identity,
            cutoff,
            horizon_seconds,
            validity="INSUFFICIENT",
        )

    points.sort(key=lambda point: (point.available_utc, point.record_id))
    deduplicated: list[_PricePoint] = []
    for point in points:
        if deduplicated and point.available_utc == deduplicated[-1].available_utc:
            if point.price != deduplicated[-1].price:
                return PhysicalEstimationResult(
                    None,
                    (PhysicalFailureCode.DUPLICATE_TIMESTAMP_CONFLICT,),
                    len(points),
                    0,
                    identity,
                    cutoff,
                    horizon_seconds,
                )
            continue
        deduplicated.append(point)

    returns = _nonoverlapping_horizon_returns(
        tuple(deduplicated),
        horizon_seconds=horizon_seconds,
        alignment_tolerance_seconds=QUANT_TOLERANCES.physical_alignment_tolerance_seconds,
    )
    if not returns:
        return PhysicalEstimationResult(
            None,
            (
                PhysicalFailureCode.NO_HORIZON_ALIGNED_RETURNS,
                PhysicalFailureCode.INSUFFICIENT_P_HISTORY,
            ),
            len(deduplicated),
            0,
            identity,
            cutoff,
            horizon_seconds,
            validity="INSUFFICIENT",
        )
    if len(returns) < QUANT_TOLERANCES.minimum_physical_returns:
        return PhysicalEstimationResult(
            None,
            (PhysicalFailureCode.INSUFFICIENT_P_HISTORY,),
            len(deduplicated),
            len(returns),
            identity,
            cutoff,
            horizon_seconds,
            validity="INSUFFICIENT",
        )

    try:
        distribution = _physical_distribution_from_returns(
            returns,
            starting_reference_price=deduplicated[-1].price,
            horizon_seconds=horizon_seconds,
            training_cutoff_utc=cutoff,
            data_identity=identity,
        )
    except PhysicalProjectionError as exc:
        return PhysicalEstimationResult(
            None,
            (exc.code,),
            len(deduplicated),
            len(returns),
            identity,
            cutoff,
            horizon_seconds,
        )
    except (OverflowError, ValueError):
        return PhysicalEstimationResult(
            None,
            (PhysicalFailureCode.INVALID_PRICE_HISTORY,),
            len(deduplicated),
            len(returns),
            identity,
            cutoff,
            horizon_seconds,
        )
    return PhysicalEstimationResult(
        distribution,
        (),
        len(deduplicated),
        len(returns),
        identity,
        cutoff,
        horizon_seconds,
        validity="VALID",
    )


def _nonoverlapping_horizon_returns(
    points: tuple[_PricePoint, ...], *, horizon_seconds: int, alignment_tolerance_seconds: float
) -> tuple[float, ...]:
    if horizon_seconds <= 0 or alignment_tolerance_seconds < 0.0:
        raise ValueError("horizon must be positive and alignment tolerance nonnegative")
    horizon = timedelta(seconds=horizon_seconds)
    result: list[float] = []
    start_index = 0
    while start_index < len(points) - 1:
        start = points[start_index]
        target = start.available_utc + horizon
        candidates: list[tuple[float, int]] = []
        for end_index in range(start_index + 1, len(points)):
            delta = (points[end_index].available_utc - target).total_seconds()
            if delta > alignment_tolerance_seconds:
                break
            if abs(delta) <= alignment_tolerance_seconds:
                candidates.append((abs(delta), end_index))
        if candidates:
            _, end_index = min(candidates)
            result.append(log(points[end_index].price / start.price))
            start_index = end_index
        else:
            start_index += 1
    return tuple(result)


def _physical_distribution_from_returns(
    returns: tuple[float, ...],
    *,
    starting_reference_price: float,
    horizon_seconds: int,
    training_cutoff_utc: datetime,
    data_identity: CausalDataIdentity,
) -> PhysicalDistribution:
    if type(data_identity) is not CausalDataIdentity:
        raise PhysicalProjectionError(
            PhysicalFailureCode.DATASET_IDENTITY_MISMATCH,
            "P* requires an OV1 causal dataset identity",
        )
    cutoff_offset = training_cutoff_utc.utcoffset()
    if (
        training_cutoff_utc.tzinfo is None
        or cutoff_offset is None
        or cutoff_offset.total_seconds() != 0
    ):
        raise PhysicalProjectionError(
            PhysicalFailureCode.TRAINING_CUTOFF_VIOLATION,
            "P* training cutoff must be UTC-aware",
        )
    if training_cutoff_utc != data_identity.observed_cutoff_utc:
        raise PhysicalProjectionError(
            PhysicalFailureCode.TRAINING_CUTOFF_VIOLATION,
            "P* training cutoff must equal its authorized causal-prefix cutoff",
        )
    if not returns or any(not isfinite(value) for value in returns):
        raise ValueError("physical return sample must be nonempty and finite")
    if not isfinite(starting_reference_price) or starting_reference_price <= 0.0:
        raise ValueError("starting reference price must be finite and positive")
    n = len(returns)
    mean = sum(returns) / n
    if not isfinite(mean):
        raise ValueError("physical mean exceeds finite arithmetic")
    if n > 1:
        variance = sum((value - mean) ** 2 for value in returns) / (n - 1)
        sample_std = sqrt(variance)
    else:
        sample_std = 0.0
    if not isfinite(sample_std):
        raise ValueError("physical sample dispersion exceeds finite arithmetic")
    if sample_std == 0.0:
        skewness = 0.0
        excess_kurtosis = 0.0 if n >= 4 else None
    else:
        standardized = tuple((value - mean) / sample_std for value in returns)
        skewness = n * sum(value**3 for value in standardized) / ((n - 1) * (n - 2))
        excess_kurtosis = (
            n * (n + 1) * sum(value**4 for value in standardized) / ((n - 1) * (n - 2) * (n - 3))
            - 3.0 * (n - 1) ** 2 / ((n - 2) * (n - 3))
            if n >= 4
            else None
        )
    if not isfinite(skewness) or (excess_kurtosis is not None and not isfinite(excess_kurtosis)):
        raise ValueError("physical distribution moments exceed finite arithmetic")
    ordered = tuple(sorted(returns))
    q05 = _nearest_rank_quantile(ordered, 0.05)
    q50 = _nearest_rank_quantile(ordered, 0.50)
    q95 = _nearest_rank_quantile(ordered, 0.95)
    lower_tail = tuple(value for value in returns if value <= q05)
    upper_tail = tuple(value for value in returns if value >= q95)
    terminal_prices = tuple(starting_reference_price * exp(value) for value in returns)
    if any(not isfinite(value) or value <= 0.0 for value in terminal_prices):
        raise ValueError("physical terminal-price projection is nonfinite")
    standard_error = sample_std / sqrt(n)
    if not isfinite(standard_error):
        raise ValueError("physical mean uncertainty exceeds finite arithmetic")
    probabilities = tuple(1.0 / n for _ in returns)
    mean_terminal_price = sum(
        price * probability
        for price, probability in zip(terminal_prices, probabilities, strict=True)
    )
    variance_terminal_price = sum(
        probability * (price - mean_terminal_price) ** 2
        for price, probability in zip(terminal_prices, probabilities, strict=True)
    )
    expected_absolute_move = sum(
        probability * abs(price - starting_reference_price)
        for price, probability in zip(terminal_prices, probabilities, strict=True)
    )
    ordered_terminal = tuple(sorted(terminal_prices))
    q05_terminal = _nearest_rank_quantile(ordered_terminal, 0.05)
    q50_terminal = _nearest_rank_quantile(ordered_terminal, 0.50)
    q95_terminal = _nearest_rank_quantile(ordered_terminal, 0.95)
    if not all(
        isfinite(value)
        for value in (mean_terminal_price, variance_terminal_price, expected_absolute_move)
    ):
        raise ValueError("physical terminal statistics exceed finite arithmetic")
    lower_terminal_tail = tuple(value for value in terminal_prices if value <= q05_terminal)
    upper_terminal_tail = tuple(value for value in terminal_prices if value >= q95_terminal)
    return PhysicalDistribution(
        estimator="empirical_nonoverlapping_horizon_log_returns",
        model_id=PHYSICAL_MODEL_ID,
        data_identity=data_identity,
        dataset_identity=(
            f"{data_identity.capture_session_id}:{data_identity.verified_source_identity}:"
            f"{data_identity.prefix_sha256}"
        ),
        decision_cutoff_utc=training_cutoff_utc,
        training_cutoff_utc=training_cutoff_utc,
        horizon_seconds=horizon_seconds,
        horizon_unit="SECONDS",
        starting_reference_price=starting_reference_price,
        terminal_price_unit="USDC_PER_BTC",
        sample_count=n,
        log_returns=returns,
        terminal_prices=terminal_prices,
        probabilities=probabilities,
        mean_log_return=mean,
        variance_log_return=sample_std * sample_std,
        sample_std_log_return=sample_std,
        standard_error_mean_log_return=standard_error,
        sample_skewness_log_return=skewness,
        sample_excess_kurtosis_log_return=excess_kurtosis,
        mean_terminal_price=mean_terminal_price,
        variance_terminal_price=variance_terminal_price,
        median_terminal_price=q50_terminal,
        expected_absolute_move=expected_absolute_move,
        probability_up=sum(
            probability
            for price, probability in zip(terminal_prices, probabilities, strict=True)
            if price > starting_reference_price
        ),
        probability_down=sum(
            probability
            for price, probability in zip(terminal_prices, probabilities, strict=True)
            if price < starting_reference_price
        ),
        q05_log_return=q05,
        q50_log_return=q50,
        q95_log_return=q95,
        q05_terminal_price=q05_terminal,
        q50_terminal_price=q50_terminal,
        q95_terminal_price=q95_terminal,
        expected_shortfall_05_log_return=sum(lower_tail) / len(lower_tail),
        expected_shortfall_95_log_return=sum(upper_tail) / len(upper_tail),
        expected_shortfall_05_terminal_price=sum(lower_terminal_tail) / len(lower_terminal_tail),
        expected_shortfall_95_terminal_price=sum(upper_terminal_tail) / len(upper_terminal_tail),
        uncertainty_method="SAMPLE_STANDARD_ERROR_OF_MEAN_LOG_RETURN",
    )


def _nearest_rank_quantile(sorted_values: tuple[float, ...], probability: float) -> float:
    index = max(0, min(len(sorted_values) - 1, ceil(len(sorted_values) * probability) - 1))
    return sorted_values[index]
