"""Causal, horizon-aligned empirical physical-return distribution (P*)."""

from __future__ import annotations

from bisect import bisect_right
from collections.abc import Callable
from dataclasses import dataclass, fields, is_dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from math import ceil, exp, isfinite, log, sqrt
from threading import RLock
from typing import Literal, Protocol
from weakref import WeakKeyDictionary

from ov1.market.data import NormalizedCaptureEvent, NormalizedIndexPrice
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
class PhysicalReturnPair:
    """One non-overlapping return pair derived from a verified causal prefix."""

    capture_session_id: str
    continuity_id: str
    connection_id: str
    start_raw_record_sequence: int
    end_raw_record_sequence: int
    start_available_utc: datetime
    end_available_utc: datetime
    start_price: float
    end_price: float
    log_return: float


@dataclass(frozen=True, slots=True)
class PhysicalReturnStatistics:
    """Pure return statistics with no causal identity or production authority."""

    result_scope: Literal["NON_AUTHORITATIVE_RETURN_STATISTICS"] = (
        "NON_AUTHORITATIVE_RETURN_STATISTICS"
    )
    horizon_seconds: int = 0
    starting_reference_price: float = 0.0
    sample_count: int = 0
    log_returns: tuple[float, ...] = ()
    terminal_prices: tuple[float, ...] = ()
    probabilities: tuple[float, ...] = ()
    mean_log_return: float = 0.0
    variance_log_return: float = 0.0
    sample_std_log_return: float = 0.0
    standard_error_mean_log_return: float = 0.0
    sample_skewness_log_return: float = 0.0
    sample_excess_kurtosis_log_return: float | None = None
    mean_terminal_price: float = 0.0
    variance_terminal_price: float = 0.0
    median_terminal_price: float = 0.0
    expected_absolute_move: float = 0.0
    probability_up: float = 0.0
    probability_down: float = 0.0
    q05_log_return: float = 0.0
    q50_log_return: float = 0.0
    q95_log_return: float = 0.0
    q05_terminal_price: float = 0.0
    q50_terminal_price: float = 0.0
    q95_terminal_price: float = 0.0
    expected_shortfall_05_log_return: float = 0.0
    expected_shortfall_95_log_return: float = 0.0
    expected_shortfall_05_terminal_price: float = 0.0
    expected_shortfall_95_terminal_price: float = 0.0
    uncertainty_method: str = "SAMPLE_STANDARD_ERROR_OF_MEAN_LOG_RETURN"


@dataclass(frozen=True, slots=True, init=False, eq=False, weakref_slot=True)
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
    return_pairs: tuple[PhysicalReturnPair, ...]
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

    def __init__(self, *_args: object, **_kwargs: object) -> None:
        raise TypeError("production P* distributions are minted by verified replay estimation")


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
    return_pairs: tuple[PhysicalReturnPair, ...] = ()


class _PhysicalEstimator(Protocol):
    def __call__(
        self,
        replay: _VerifiedReplaySessionAPI,
        view: AuthoritativeCausalView,
        *,
        horizon_seconds: int,
        index_name: str = "btc_usdc",
    ) -> PhysicalEstimationResult: ...


@dataclass(frozen=True, slots=True)
class _PricePoint:
    capture_session_id: str
    continuity_id: str
    connection_id: str
    raw_record_sequence: int
    available_utc: datetime
    price: float
    record_id: str


def _summarize_physical_returns(
    returns: tuple[float, ...], *, starting_reference_price: float, horizon_seconds: int
) -> PhysicalReturnStatistics:
    """Compute return statistics only; this result carries no P* authority."""

    if type(horizon_seconds) is not int or horizon_seconds <= 0:
        raise ValueError("physical forecast horizon must be a positive integer")
    if len(returns) < QUANT_TOLERANCES.minimum_physical_returns:
        raise ValueError("physical return statistics require the configured minimum sample")
    if not all(isfinite(value) for value in returns):
        raise ValueError("physical return sample must be finite")
    if not isfinite(starting_reference_price) or starting_reference_price <= 0.0:
        raise ValueError("starting reference price must be finite and positive")

    n = len(returns)
    mean = sum(returns) / n
    if not isfinite(mean):
        raise ValueError("physical mean exceeds finite arithmetic")
    variance = sum((value - mean) ** 2 for value in returns) / (n - 1)
    sample_std = sqrt(variance)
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
    return PhysicalReturnStatistics(
        horizon_seconds=horizon_seconds,
        starting_reference_price=starting_reference_price,
        sample_count=n,
        log_returns=returns,
        terminal_prices=terminal_prices,
        probabilities=probabilities,
        mean_log_return=mean,
        variance_log_return=variance,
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
    )


def _nonoverlapping_horizon_pairs(
    points: tuple[_PricePoint, ...],
    *,
    horizon_seconds: int,
    alignment_tolerance_seconds: float,
    unknown_gap_sequences: tuple[int, ...] = (),
) -> tuple[PhysicalReturnPair, ...]:
    """Pair points in arrival order, only within one verified continuity/connection."""

    if horizon_seconds <= 0 or alignment_tolerance_seconds < 0.0:
        raise ValueError("horizon must be positive and alignment tolerance nonnegative")
    if not isfinite(alignment_tolerance_seconds):
        raise ValueError("alignment tolerance must be finite")
    for point in points:
        offset = point.available_utc.utcoffset()
        if (
            not point.capture_session_id.strip()
            or not point.continuity_id.strip()
            or not point.connection_id.strip()
            or point.raw_record_sequence < 1
            or offset is None
            or offset.total_seconds() != 0
            or not isfinite(point.price)
            or point.price <= 0.0
        ):
            raise ValueError(
                "physical points require verified identity, UTC time, and positive price"
            )
    if any(
        points[index].raw_record_sequence >= points[index + 1].raw_record_sequence
        for index in range(len(points) - 1)
    ):
        raise ValueError("physical index points must be in strictly increasing raw sequence")
    if any(
        sequence <= 0 or (index > 0 and sequence <= unknown_gap_sequences[index - 1])
        for index, sequence in enumerate(unknown_gap_sequences)
    ):
        raise ValueError("unknown-gap positions must be strictly increasing raw sequences")

    result: list[PhysicalReturnPair] = []
    start_index = 0
    while start_index < len(points) - 1:
        start = points[start_index]
        target = start.available_utc + timedelta(seconds=horizon_seconds)
        candidates: list[tuple[float, int]] = []
        next_gap_index = bisect_right(unknown_gap_sequences, start.raw_record_sequence)
        for end_index in range(start_index + 1, len(points)):
            end = points[end_index]
            if (
                end.capture_session_id != start.capture_session_id
                or end.continuity_id != start.continuity_id
                or end.connection_id != start.connection_id
            ):
                break
            if end.raw_record_sequence <= start.raw_record_sequence:
                continue
            if (
                next_gap_index < len(unknown_gap_sequences)
                and unknown_gap_sequences[next_gap_index] <= end.raw_record_sequence
            ):
                continue
            elapsed = (end.available_utc - start.available_utc).total_seconds()
            if elapsed <= 0.0:
                continue
            delta = (end.available_utc - target).total_seconds()
            if abs(delta) <= alignment_tolerance_seconds:
                candidates.append((abs(delta), end_index))
        if candidates:
            _, end_index = min(
                candidates,
                key=lambda candidate: (candidate[0], points[candidate[1]].raw_record_sequence),
            )
            end = points[end_index]
            result.append(
                PhysicalReturnPair(
                    capture_session_id=start.capture_session_id,
                    continuity_id=start.continuity_id,
                    connection_id=start.connection_id,
                    start_raw_record_sequence=start.raw_record_sequence,
                    end_raw_record_sequence=end.raw_record_sequence,
                    start_available_utc=start.available_utc,
                    end_available_utc=end.available_utc,
                    start_price=start.price,
                    end_price=end.price,
                    log_return=log(end.price) - log(start.price),
                )
            )
            start_index = end_index
        else:
            start_index += 1
    return tuple(result)


def _make_physical_api() -> tuple[
    _PhysicalEstimator,
    Callable[[PhysicalDistribution], PhysicalDistribution],
]:
    """Keep distribution issuance and its registry inside this lexical authority boundary."""

    issued: WeakKeyDictionary[PhysicalDistribution, tuple[object, ...]] = WeakKeyDictionary()
    lock = RLock()

    def freeze(value: object) -> object:
        if isinstance(value, datetime):
            return ("datetime", value.isoformat())
        if isinstance(value, tuple):
            return ("tuple", tuple(freeze(item) for item in value))
        if is_dataclass(value) and not isinstance(value, type):
            return (
                type(value).__qualname__,
                tuple((field.name, freeze(getattr(value, field.name))) for field in fields(value)),
            )
        if value is None or type(value) in (bool, float, int, str):
            return value
        raise TypeError("P* authority snapshot contains an unsupported value")

    def snapshot(distribution: PhysicalDistribution) -> tuple[object, ...]:
        return tuple(
            (field.name, freeze(getattr(distribution, field.name)))
            for field in fields(distribution)
        )

    def require_authoritative(
        distribution: PhysicalDistribution,
    ) -> PhysicalDistribution:
        if type(distribution) is not PhysicalDistribution:
            raise TypeError("P* consumers require an exact replay-issued PhysicalDistribution")
        with lock:
            attestation = issued.get(distribution)
        if attestation is None or snapshot(distribution) != attestation:
            raise TypeError("P* distribution lacks intact verified replay mint authority")
        return distribution

    def mint(
        statistics: PhysicalReturnStatistics,
        *,
        data_identity: CausalDataIdentity,
        return_pairs: tuple[PhysicalReturnPair, ...],
    ) -> PhysicalDistribution:
        values: dict[str, object] = {
            field.name: getattr(statistics, field.name)
            for field in fields(statistics)
            if field.name != "result_scope"
        }
        values.update(
            {
                "estimator": "empirical_nonoverlapping_horizon_log_returns",
                "model_id": PHYSICAL_MODEL_ID,
                "data_identity": data_identity,
                "dataset_identity": (
                    f"{data_identity.capture_session_id}:{data_identity.verified_source_identity}:"
                    f"{data_identity.prefix_sha256}"
                ),
                "decision_cutoff_utc": data_identity.observed_cutoff_utc,
                "training_cutoff_utc": data_identity.observed_cutoff_utc,
                "horizon_unit": "SECONDS",
                "return_pairs": return_pairs,
                "terminal_price_unit": "USDC_PER_BTC",
                "distribution_label": "PHYSICAL_EMPIRICAL_FORECAST_P_STAR",
                "validity": "VALID",
            }
        )
        distribution = object.__new__(PhysicalDistribution)
        for field in fields(PhysicalDistribution):
            if field.name not in values:
                raise RuntimeError(f"P* mint is missing required field {field.name}")
            object.__setattr__(distribution, field.name, values[field.name])
        with lock:
            issued[distribution] = snapshot(distribution)
        return distribution

    def estimate(
        replay: _VerifiedReplaySessionAPI,
        view: AuthoritativeCausalView,
        *,
        horizon_seconds: int,
        index_name: str = "btc_usdc",
    ) -> PhysicalEstimationResult:
        """Build P* from a replay-issued prefix; callers cannot provide returns or identity."""

        validated, records = require_causal_view(replay, view)
        identity = causal_identity(validated)
        cutoff = identity.observed_cutoff_utc

        def result(
            *,
            failure_codes: tuple[PhysicalFailureCode, ...],
            observed_index_points: int,
            pairs: tuple[PhysicalReturnPair, ...] = (),
            validity: Literal["VALID", "INSUFFICIENT", "INVALID"] = "INVALID",
            distribution: PhysicalDistribution | None = None,
        ) -> PhysicalEstimationResult:
            return PhysicalEstimationResult(
                distribution=distribution,
                failure_codes=failure_codes,
                observed_index_points=observed_index_points,
                aligned_return_count=len(pairs),
                data_identity=identity,
                training_cutoff_utc=cutoff,
                horizon_seconds=horizon_seconds,
                validity=validity,
                return_pairs=pairs,
            )

        if type(horizon_seconds) is not int or horizon_seconds <= 0:
            return result(
                failure_codes=(PhysicalFailureCode.INVALID_PRICE_HISTORY,),
                observed_index_points=0,
            )

        points: list[_PricePoint] = []
        unknown_gap_sequences = tuple(
            record.raw_record_sequence
            for record in records
            if isinstance(record.payload, NormalizedCaptureEvent)
            and record.payload.lifecycle_kind == "GAP_DETECTED"
            and record.payload.gap_class == "GAP_UNKNOWN"
        )
        previous_sequence = 0
        for record in records:
            payload = record.payload
            if not isinstance(payload, NormalizedIndexPrice) or payload.index_name != index_name:
                continue
            position = record.causal_position
            if (
                position.capture_session_id != identity.capture_session_id
                or position.arrival_sequence != record.raw_record_sequence
                or position.arrival_sequence <= previous_sequence
                or not position.continuity_id.strip()
                or not isinstance(position.connection_id, str)
                or not position.connection_id.strip()
            ):
                return result(
                    failure_codes=(PhysicalFailureCode.DATASET_IDENTITY_MISMATCH,),
                    observed_index_points=len(points),
                )
            stamp = record.available_to_strategy_time
            offset = stamp.utcoffset()
            if stamp.tzinfo is None or offset is None or offset.total_seconds() != 0:
                return result(
                    failure_codes=(PhysicalFailureCode.INVALID_PRICE_HISTORY,),
                    observed_index_points=len(points),
                )
            value = float(payload.price)
            if not isfinite(value) or value <= 0.0:
                return result(
                    failure_codes=(PhysicalFailureCode.INVALID_PRICE_HISTORY,),
                    observed_index_points=len(points),
                )
            points.append(
                _PricePoint(
                    capture_session_id=position.capture_session_id,
                    continuity_id=position.continuity_id,
                    connection_id=position.connection_id,
                    raw_record_sequence=position.arrival_sequence,
                    available_utc=stamp,
                    price=value,
                    record_id=record.record_id,
                )
            )
            previous_sequence = position.arrival_sequence

        if not points:
            return result(
                failure_codes=(PhysicalFailureCode.NO_INDEX_PRICE_HISTORY,),
                observed_index_points=0,
                validity="INSUFFICIENT",
            )

        try:
            pairs = _nonoverlapping_horizon_pairs(
                tuple(points),
                horizon_seconds=horizon_seconds,
                alignment_tolerance_seconds=QUANT_TOLERANCES.physical_alignment_tolerance_seconds,
                unknown_gap_sequences=unknown_gap_sequences,
            )
            if not pairs:
                return result(
                    failure_codes=(
                        PhysicalFailureCode.NO_HORIZON_ALIGNED_RETURNS,
                        PhysicalFailureCode.INSUFFICIENT_P_HISTORY,
                    ),
                    observed_index_points=len(points),
                    validity="INSUFFICIENT",
                )
            if len(pairs) < QUANT_TOLERANCES.minimum_physical_returns:
                return result(
                    failure_codes=(PhysicalFailureCode.INSUFFICIENT_P_HISTORY,),
                    observed_index_points=len(points),
                    pairs=pairs,
                    validity="INSUFFICIENT",
                )
            statistics = _summarize_physical_returns(
                tuple(pair.log_return for pair in pairs),
                starting_reference_price=points[-1].price,
                horizon_seconds=horizon_seconds,
            )
            distribution = mint(statistics, data_identity=identity, return_pairs=pairs)
        except (OverflowError, ValueError):
            return result(
                failure_codes=(PhysicalFailureCode.INVALID_PRICE_HISTORY,),
                observed_index_points=len(points),
            )
        return result(
            failure_codes=(),
            observed_index_points=len(points),
            pairs=pairs,
            validity="VALID",
            distribution=distribution,
        )

    return estimate, require_authoritative


estimate_physical_distribution, require_authoritative_physical_distribution = _make_physical_api()
del _make_physical_api


def _nearest_rank_quantile(sorted_values: tuple[float, ...], probability: float) -> float:
    index = max(0, min(len(sorted_values) - 1, ceil(len(sorted_values) * probability) - 1))
    return sorted_values[index]
