"""Causal, horizon-aligned empirical physical-return distribution (P*)."""

from __future__ import annotations

import hashlib
from bisect import bisect_right
from collections.abc import Callable
from dataclasses import dataclass, fields
from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal, localcontext
from enum import StrEnum
from math import ceil, exp, isfinite, log, sqrt
from threading import RLock
from typing import Literal, Protocol, cast
from weakref import WeakKeyDictionary

from ov1.market.data import NormalizedCaptureEvent, NormalizedIndexPrice
from ov1.market.deribit.delivery_prices import (
    OfficialDeliveryPriceOutcome,
    _require_outcome_identity_not_conflicted,
    btc_usdc_daily_expiry_utc,
    require_official_delivery_price_outcome,
)
from ov1.market.normalize import AuthoritativeCausalView, _VerifiedReplaySessionAPI
from ov1.quant.contracts import (
    QUANT_TOLERANCES,
    CausalDataIdentity,
    causal_identity,
    causal_identity_snapshot,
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
    start_record_id: str
    end_record_id: str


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
class _PhysicalDistributionSnapshot:
    """Detached, recursively immutable values captured from one issued P* object."""

    content: tuple[tuple[str, object], ...]

    def _value(self, name: str) -> object:
        for field_name, value in self.content:
            if field_name == name:
                return value
        raise AttributeError(name)

    @property
    def data_identity(self) -> CausalDataIdentity:
        values = self._value("data_identity")
        assert type(values) is tuple
        return CausalDataIdentity(
            capture_session_id=values[0],
            verified_source_identity=values[1],
            prefix_sha256=values[2],
            arrival_sequence=values[3],
            observed_cutoff_utc=values[4],
            cutoff_basis=values[5],
        )

    @property
    def return_pairs(self) -> tuple[PhysicalReturnPair, ...]:
        values = self._value("return_pairs")
        assert type(values) is tuple
        return tuple(PhysicalReturnPair(*pair) for pair in values)

    @property
    def sample_count(self) -> int:
        return cast(int, self._value("sample_count"))

    @property
    def training_cutoff_utc(self) -> datetime:
        return cast(datetime, self._value("training_cutoff_utc"))

    @property
    def horizon_seconds(self) -> int:
        return cast(int, self._value("horizon_seconds"))

    @property
    def terminal_prices(self) -> tuple[float, ...]:
        return cast(tuple[float, ...], self._value("terminal_prices"))

    @property
    def probabilities(self) -> tuple[float, ...]:
        return cast(tuple[float, ...], self._value("probabilities"))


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
                    start_record_id=start.record_id,
                    end_record_id=end.record_id,
                )
            )
            start_index = end_index
        else:
            start_index += 1
    return tuple(result)


def _make_physical_api() -> tuple[
    _PhysicalEstimator,
    Callable[[PhysicalDistribution], _PhysicalDistributionSnapshot],
]:
    """Keep distribution issuance and its registry inside this lexical authority boundary."""

    issued: WeakKeyDictionary[PhysicalDistribution, _PhysicalDistributionSnapshot] = (
        WeakKeyDictionary()
    )
    lock = RLock()

    distribution_fields = (
        "estimator",
        "model_id",
        "data_identity",
        "dataset_identity",
        "decision_cutoff_utc",
        "training_cutoff_utc",
        "horizon_seconds",
        "horizon_unit",
        "starting_reference_price",
        "return_pairs",
        "terminal_price_unit",
        "sample_count",
        "log_returns",
        "terminal_prices",
        "probabilities",
        "mean_log_return",
        "variance_log_return",
        "sample_std_log_return",
        "standard_error_mean_log_return",
        "sample_skewness_log_return",
        "sample_excess_kurtosis_log_return",
        "mean_terminal_price",
        "variance_terminal_price",
        "median_terminal_price",
        "expected_absolute_move",
        "probability_up",
        "probability_down",
        "q05_log_return",
        "q50_log_return",
        "q95_log_return",
        "q05_terminal_price",
        "q50_terminal_price",
        "q95_terminal_price",
        "expected_shortfall_05_log_return",
        "expected_shortfall_95_log_return",
        "expected_shortfall_05_terminal_price",
        "expected_shortfall_95_terminal_price",
        "uncertainty_method",
        "distribution_label",
        "validity",
    )
    if distribution_fields != tuple(field.name for field in fields(PhysicalDistribution)):
        raise RuntimeError("P* canonical snapshot schema must track PhysicalDistribution fields")
    identity_fields = (
        "capture_session_id",
        "verified_source_identity",
        "prefix_sha256",
        "arrival_sequence",
        "observed_cutoff_utc",
        "cutoff_basis",
    )
    pair_fields = (
        "capture_session_id",
        "continuity_id",
        "connection_id",
        "start_raw_record_sequence",
        "end_raw_record_sequence",
        "start_available_utc",
        "end_available_utc",
        "start_price",
        "end_price",
        "log_return",
        "start_record_id",
        "end_record_id",
    )
    float_tuple_fields = {"log_returns", "terminal_prices", "probabilities"}

    def canonical_utc(value: object, *, field_name: str) -> datetime:
        if type(value) is not datetime or type(value.tzinfo) is not timezone:
            raise TypeError(f"P* {field_name} must be an exact UTC datetime")
        offset = value.utcoffset()
        if offset != timedelta(0):
            raise TypeError(f"P* {field_name} must be UTC")
        return value.astimezone(UTC)

    def canonical_identity(value: object) -> tuple[object, ...]:
        if type(value) is not CausalDataIdentity:
            raise TypeError("P* data identity must use the exact canonical CausalDataIdentity type")
        raw = tuple(object.__getattribute__(value, name) for name in identity_fields)
        session, source, digest, sequence, cutoff, basis = raw
        if (
            type(session) is not str
            or not session.strip()
            or type(source) is not str
            or not source.strip()
            or type(digest) is not str
            or len(digest) != 64
            or any(character not in "0123456789abcdef" for character in digest)
            or type(sequence) is not int
            or sequence < 1
            or type(basis) is not str
            or basis not in ("VIEW_OBSERVED_TIME", "MAX_AVAILABLE_IN_AUTHORIZED_PREFIX")
        ):
            raise TypeError("P* data identity contains invalid canonical values")
        return (
            session,
            source,
            digest,
            sequence,
            canonical_utc(cutoff, field_name="identity cutoff"),
            basis,
        )

    def canonical_pair(value: object) -> tuple[object, ...]:
        if type(value) is not PhysicalReturnPair:
            raise TypeError("P* return pairs must use the exact canonical PhysicalReturnPair type")
        raw = tuple(object.__getattribute__(value, name) for name in pair_fields)
        (
            session,
            continuity,
            connection,
            start_sequence,
            end_sequence,
            start_time,
            end_time,
            start_price,
            end_price,
            log_return,
            start_record_id,
            end_record_id,
        ) = raw
        if any(
            type(item) is not str or not item.strip()
            for item in (session, continuity, connection, start_record_id, end_record_id)
        ):
            raise TypeError(
                "P* return pair identity and source record IDs must be nonempty strings"
            )
        if (
            type(start_sequence) is not int
            or type(end_sequence) is not int
            or start_sequence < 1
            or end_sequence <= start_sequence
        ):
            raise TypeError("P* return pair raw sequences must be strictly increasing")
        start_time = canonical_utc(start_time, field_name="pair start time")
        end_time = canonical_utc(end_time, field_name="pair end time")
        if end_time <= start_time:
            raise TypeError("P* return pair elapsed time must be positive")
        if any(
            type(item) is not float or not isfinite(item)
            for item in (start_price, end_price, log_return)
        ):
            raise TypeError("P* return pair prices and return must be finite exact floats")
        if start_price <= 0.0 or end_price <= 0.0:
            raise TypeError("P* return pair prices must be positive")
        if log_return != log(end_price) - log(start_price):
            raise TypeError("P* return pair log return does not match its captured prices")
        return (
            session,
            continuity,
            connection,
            start_sequence,
            end_sequence,
            start_time,
            end_time,
            start_price,
            end_price,
            log_return,
            start_record_id,
            end_record_id,
        )

    def canonical_value(name: str, value: object) -> object:
        if name == "data_identity":
            return canonical_identity(value)
        if name == "return_pairs":
            if type(value) is not tuple:
                raise TypeError("P* return pairs must be an exact tuple")
            return tuple(canonical_pair(pair) for pair in value)
        if name in ("decision_cutoff_utc", "training_cutoff_utc"):
            return canonical_utc(value, field_name=name)
        if name in float_tuple_fields:
            if type(value) is not tuple or any(
                type(item) is not float or not isfinite(item) for item in value
            ):
                raise TypeError(f"P* {name} must be an exact tuple of finite floats")
            return tuple(value)
        if value is None:
            if name != "sample_excess_kurtosis_log_return":
                raise TypeError(f"P* {name} cannot be null")
            return None
        if type(value) is float:
            if not isfinite(value):
                raise TypeError(f"P* {name} must be finite")
            return value
        if type(value) is int:
            if value < 0:
                raise TypeError(f"P* {name} cannot be negative")
            return value
        if type(value) is str:
            if not value:
                raise TypeError(f"P* {name} cannot be empty")
            return value
        raise TypeError(f"P* {name} has an unsupported canonical value type")

    def snapshot(distribution: PhysicalDistribution) -> _PhysicalDistributionSnapshot:
        # Read every top-level slot exactly once before inspecting any nested value.
        raw_content = tuple(
            (name, object.__getattribute__(distribution, name)) for name in distribution_fields
        )
        content = tuple((name, canonical_value(name, value)) for name, value in raw_content)
        result = _PhysicalDistributionSnapshot(content)
        values = dict(content)
        identity = cast(tuple[object, ...], values["data_identity"])
        pairs = cast(tuple[tuple[object, ...], ...], values["return_pairs"])
        sample_count = cast(int, values["sample_count"])
        horizon = cast(int, values["horizon_seconds"])
        returns = cast(tuple[float, ...], values["log_returns"])
        terminal_prices = cast(tuple[float, ...], values["terminal_prices"])
        probabilities = cast(tuple[float, ...], values["probabilities"])
        identity_session = cast(str, identity[0])
        identity_sequence = cast(int, identity[3])
        identity_cutoff = cast(datetime, identity[4])
        if (
            values["estimator"] != "empirical_nonoverlapping_horizon_log_returns"
            or values["model_id"] != PHYSICAL_MODEL_ID
            or values["horizon_unit"] != "SECONDS"
            or values["terminal_price_unit"] != "USDC_PER_BTC"
            or values["distribution_label"] != "PHYSICAL_EMPIRICAL_FORECAST_P_STAR"
            or values["validity"] != "VALID"
            or type(sample_count) is not int
            or sample_count < QUANT_TOLERANCES.minimum_physical_returns
            or type(horizon) is not int
            or horizon <= 0
            or len(pairs) != sample_count
            or len(returns) != sample_count
            or len(terminal_prices) != sample_count
            or len(probabilities) != sample_count
        ):
            raise TypeError("P* distribution snapshot has inconsistent canonical shape")
        if (
            values["dataset_identity"] != f"{identity[0]}:{identity[1]}:{identity[2]}"
            or values["decision_cutoff_utc"] != identity_cutoff
            or values["training_cutoff_utc"] != identity_cutoff
            or any(pair[0] != identity_session for pair in pairs)
            or any(
                cast(int, pair[3]) >= cast(int, pair[4]) or cast(int, pair[4]) > identity_sequence
                for pair in pairs
            )
            or any(
                cast(datetime, pair[5]) >= cast(datetime, pair[6])
                or cast(datetime, pair[6]) > identity_cutoff
                for pair in pairs
            )
            or tuple(pair[9] for pair in pairs) != returns
            or any(price <= 0.0 for price in terminal_prices)
            or any(weight < 0.0 for weight in probabilities)
            or abs(sum(probabilities) - 1.0) > QUANT_TOLERANCES.probability_absolute
        ):
            raise TypeError("P* distribution snapshot violates causal or pair invariants")
        return result

    def require_authoritative(
        distribution: PhysicalDistribution,
    ) -> _PhysicalDistributionSnapshot:
        """Return the attested detached snapshot; consumers must not re-read the source object."""
        if type(distribution) is not PhysicalDistribution:
            raise TypeError("P* consumers require an exact replay-issued PhysicalDistribution")
        with lock:
            attestation = issued.get(distribution)
        if attestation is None:
            raise TypeError("P* distribution lacks intact verified replay mint authority")
        observed = snapshot(distribution)
        if observed != attestation:
            raise TypeError("P* distribution lacks intact verified replay mint authority")
        return observed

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


DELIVERY_PRICE_PSTAR_MODEL_ID = "ov1.physical.official_delivery_price_log_return.v1"
DELIVERY_PRICE_TARGET_SEMANTICS = "OFFICIAL_DERIBIT_DELIVERY_PRICE_LOG_RETURN_V1"


class DeliveryPricePStarError(ValueError):
    """The official delivery-price physical forecast is missing a required invariant."""


@dataclass(frozen=True, slots=True, init=False, eq=False, weakref_slot=True)
class BtcUsdcDecisionReference:
    """A BTC-USDC index reference captured from one verified causal replay prefix."""

    dataset_identity: str
    data_identity: CausalDataIdentity
    decision_time_utc: datetime
    target_expiry_utc: datetime
    reference_available_utc: datetime
    reference_price: Decimal
    reference_type: str
    reference_price_unit: Literal["USDC_PER_BTC"]
    index_name: str
    source_record_id: str
    source_raw_record_sequence: int

    def __init__(self, *_args: object, **_kwargs: object) -> None:
        raise TypeError("decision references are issued from verified causal replay prefixes")


@dataclass(frozen=True, slots=True, init=False, eq=False, weakref_slot=True)
class OfficialDeliveryPriceReturnPair:
    """One causal index decision reference paired to its later official expiry outcome."""

    pair_identity: str
    dataset_identity: str
    decision_time_utc: datetime
    decision_reference_type: str
    decision_reference_price: Decimal
    decision_reference_price_unit: Literal["USDC_PER_BTC"]
    decision_reference_source_record_id: str
    decision_reference_available_utc: datetime
    target_expiry_utc: datetime
    outcome_identity: str
    outcome_availability_utc: datetime
    horizon_microseconds: int
    physical_log_return: Decimal
    physical_log_return_unit: Literal["DIMENSIONLESS_LOG_RETURN"]
    product_family: str
    index_name: str
    target_semantics: str

    def __init__(self, *_args: object, **_kwargs: object) -> None:
        raise TypeError("official delivery return pairs are built from attested source objects")


@dataclass(frozen=True, slots=True)
class SyntheticBtcUsdcDecisionReference:
    """Synthetic decision reference for tests; rejected by official pair minting."""

    dataset_identity: str
    decision_time_utc: datetime
    target_expiry_utc: datetime
    reference_price: Decimal
    source_record_id: str
    test_scope: Literal["SYNTHETIC_TEST_ONLY"] = "SYNTHETIC_TEST_ONLY"


@dataclass(frozen=True, slots=True)
class SyntheticDeliveryPriceReturnPair:
    """Explicitly synthetic test fixture; cannot enter the official P* estimator."""

    pair_identity: str
    outcome_identity: str
    dataset_identity: str
    decision_time_utc: datetime
    decision_reference_price: Decimal
    decision_reference_source_record_id: str
    target_expiry_utc: datetime
    outcome_availability_utc: datetime
    delivery_price: Decimal
    horizon_microseconds: int
    physical_log_return: Decimal
    index_name: str = "btc_usdc"
    target_semantics: str = DELIVERY_PRICE_TARGET_SEMANTICS
    test_scope: Literal["SYNTHETIC_TEST_ONLY"] = "SYNTHETIC_TEST_ONLY"


@dataclass(frozen=True, slots=True, init=False, eq=False, weakref_slot=True)
class DeliveryPricePhysicalDistribution:
    """Versioned empirical P* scenarios for future official delivery-price log returns."""

    model_id: str
    target_semantics: str
    authority_scope: Literal["OFFICIAL_EVIDENCE_BACKED", "SYNTHETIC_TEST_ONLY"]
    decision_cutoff_utc: datetime
    decision_reference_type: str
    decision_reference_price: Decimal
    decision_reference_price_unit: Literal["USDC_PER_BTC"]
    decision_reference_source_record_id: str
    decision_reference_dataset_identity: str
    target_expiry_utc: datetime
    horizon_microseconds: int
    dataset_identities: tuple[str, ...]
    included_pair_identities: tuple[str, ...]
    log_returns: tuple[Decimal, ...]
    log_return_unit: Literal["DIMENSIONLESS_LOG_RETURN"]
    delivery_price_scenarios: tuple[Decimal, ...]
    delivery_price_scenario_unit: Literal["USDC_PER_BTC"]
    scenario_probabilities: tuple[Decimal, ...]
    decimal_precision: int
    sample_count: int
    sample_adequacy: Literal["NOT_ASSESSED"]
    availability_rule: str
    validity: Literal["VALID"]

    def __init__(self, *_args: object, **_kwargs: object) -> None:
        raise TypeError("delivery-price P* distributions are minted by the causal estimator")


_delivery_lock = RLock()
_issued_decision_references: WeakKeyDictionary[BtcUsdcDecisionReference, tuple[object, ...]] = (
    WeakKeyDictionary()
)
_issued_delivery_pairs: WeakKeyDictionary[OfficialDeliveryPriceReturnPair, tuple[object, ...]] = (
    WeakKeyDictionary()
)
_issued_delivery_distributions: WeakKeyDictionary[
    DeliveryPricePhysicalDistribution, tuple[object, ...]
] = WeakKeyDictionary()
_distribution_outcome_identities: WeakKeyDictionary[
    DeliveryPricePhysicalDistribution, tuple[str, ...]
] = WeakKeyDictionary()


def capture_btc_usdc_decision_reference(
    replay: _VerifiedReplaySessionAPI,
    view: AuthoritativeCausalView,
    *,
    decision_time_utc: datetime,
    target_expiry_timestamp_ms: int,
) -> BtcUsdcDecisionReference:
    """Bind the latest causally available btc_usdc index value in a replay prefix."""
    decision_time = _require_delivery_utc(decision_time_utc, "decision_time_utc")
    target_expiry = btc_usdc_daily_expiry_utc(target_expiry_timestamp_ms)
    if target_expiry <= decision_time:
        raise DeliveryPricePStarError("target expiry must be later than its decision time")
    validated, records = require_causal_view(replay, view)
    identity = causal_identity(validated)
    if identity.observed_cutoff_utc > decision_time:
        raise DeliveryPricePStarError(
            "decision reference view contains information after decision time"
        )
    candidates = [
        record
        for record in records
        if isinstance(record.payload, NormalizedIndexPrice)
        and record.payload.index_name == "btc_usdc"
        and record.available_to_strategy_time <= decision_time
    ]
    if not candidates:
        raise DeliveryPricePStarError("causal prefix contains no eligible btc_usdc index reference")
    latest_available = max(record.available_to_strategy_time for record in candidates)
    latest = [
        record for record in candidates if record.available_to_strategy_time == latest_available
    ]
    prices = {
        record.payload.price
        for record in latest
        if isinstance(record.payload, NormalizedIndexPrice)
    }
    if len(prices) != 1:
        raise DeliveryPricePStarError(
            "conflicting btc_usdc references share the latest availability time"
        )
    chosen = max(latest, key=lambda record: record.raw_record_sequence)
    payload = chosen.payload
    if not isinstance(payload, NormalizedIndexPrice):
        raise DeliveryPricePStarError("decision reference must be a positive btc_usdc index price")
    _require_positive_delivery_decimal(payload.price, "decision reference price")
    reference = object.__new__(BtcUsdcDecisionReference)
    values: dict[str, object] = {
        "dataset_identity": (
            f"{identity.capture_session_id}:{identity.verified_source_identity}:"
            f"{identity.prefix_sha256}"
        ),
        "data_identity": identity,
        "decision_time_utc": decision_time,
        "target_expiry_utc": target_expiry,
        "reference_available_utc": _require_delivery_utc(
            chosen.available_to_strategy_time, "reference_available_utc"
        ),
        "reference_price": payload.price,
        "reference_type": "DERIBIT_BTC_USDC_INDEX_PRICE",
        "reference_price_unit": "USDC_PER_BTC",
        "index_name": "btc_usdc",
        "source_record_id": chosen.record_id,
        "source_raw_record_sequence": chosen.raw_record_sequence,
    }
    for field in fields(BtcUsdcDecisionReference):
        object.__setattr__(reference, field.name, values[field.name])
    with _delivery_lock:
        _issued_decision_references[reference] = _decision_reference_snapshot(reference)
    return reference


def build_official_delivery_price_return_pair(
    reference: BtcUsdcDecisionReference,
    outcome: OfficialDeliveryPriceOutcome,
) -> OfficialDeliveryPriceReturnPair:
    """Build a physical log-return pair without using the matching future midpoint."""
    ref = require_authoritative_btc_usdc_decision_reference(reference)
    delivered = require_official_delivery_price_outcome(outcome)
    if (
        ref.target_expiry_utc != delivered.expiry_utc
        or ref.target_expiry_utc.date() != delivered.event_date
        or delivered.index_name != ref.index_name
    ):
        raise DeliveryPricePStarError("decision reference and official outcome expiry/index differ")
    if delivered.availability_time_utc <= ref.decision_time_utc:
        raise DeliveryPricePStarError("outcome was already available at its own decision time")
    _require_positive_delivery_decimal(ref.reference_price, "decision reference price")
    _require_positive_delivery_decimal(delivered.delivery_price, "official delivery price")
    with localcontext() as context:
        context.prec = 50
        physical_return = (delivered.delivery_price / ref.reference_price).ln()
    horizon_microseconds = _timedelta_microseconds(ref.target_expiry_utc - ref.decision_time_utc)
    fields_for_identity = (
        ref.dataset_identity,
        ref.decision_time_utc.isoformat(),
        ref.reference_type,
        str(ref.reference_price),
        ref.reference_price_unit,
        ref.source_record_id,
        ref.target_expiry_utc.isoformat(),
        delivered.outcome_identity,
        delivered.availability_time_utc.isoformat(),
        str(physical_return),
        delivered.product_family,
        delivered.index_name,
        DELIVERY_PRICE_TARGET_SEMANTICS,
    )
    pair_id = hashlib.sha256("\n".join(fields_for_identity).encode("utf-8")).hexdigest()
    pair = object.__new__(OfficialDeliveryPriceReturnPair)
    values: dict[str, object] = {
        "pair_identity": pair_id,
        "dataset_identity": ref.dataset_identity,
        "decision_time_utc": ref.decision_time_utc,
        "decision_reference_type": ref.reference_type,
        "decision_reference_price": ref.reference_price,
        "decision_reference_price_unit": ref.reference_price_unit,
        "decision_reference_source_record_id": ref.source_record_id,
        "decision_reference_available_utc": ref.reference_available_utc,
        "target_expiry_utc": ref.target_expiry_utc,
        "outcome_identity": delivered.outcome_identity,
        "outcome_availability_utc": delivered.availability_time_utc,
        "horizon_microseconds": horizon_microseconds,
        "physical_log_return": physical_return,
        "physical_log_return_unit": "DIMENSIONLESS_LOG_RETURN",
        "product_family": delivered.product_family,
        "index_name": delivered.index_name,
        "target_semantics": DELIVERY_PRICE_TARGET_SEMANTICS,
    }
    for field in fields(OfficialDeliveryPriceReturnPair):
        object.__setattr__(pair, field.name, values[field.name])
    with _delivery_lock:
        _issued_delivery_pairs[pair] = _delivery_pair_snapshot(pair)
    return pair


def estimate_official_delivery_price_pstar(
    current_reference: BtcUsdcDecisionReference,
    historical_pairs: tuple[OfficialDeliveryPriceReturnPair, ...],
) -> DeliveryPricePhysicalDistribution:
    """Estimate equal-weight P* from prior hash-bound outcomes available before cutoff."""
    reference = require_authoritative_btc_usdc_decision_reference(current_reference)
    if type(historical_pairs) is not tuple:
        raise TypeError("official delivery P* requires an exact tuple of attested pairs")
    pairs = tuple(require_authoritative_delivery_return_pair(pair) for pair in historical_pairs)
    if len({pair.pair_identity for pair in pairs}) != len(pairs):
        raise DeliveryPricePStarError("duplicate historical delivery pair identities")
    target_horizon = _timedelta_microseconds(
        reference.target_expiry_utc - reference.decision_time_utc
    )
    eligible = tuple(
        pair
        for pair in pairs
        if pair.index_name == reference.index_name
        and pair.target_semantics == DELIVERY_PRICE_TARGET_SEMANTICS
        and pair.horizon_microseconds == target_horizon
        and pair.outcome_availability_utc < reference.decision_time_utc
        and pair.decision_time_utc < reference.decision_time_utc
        and pair.target_expiry_utc < reference.decision_time_utc
        and pair.target_expiry_utc != reference.target_expiry_utc
    )
    if not eligible:
        raise DeliveryPricePStarError("no causally available matching-horizon delivery outcomes")
    if len({pair.target_expiry_utc for pair in eligible}) != len(eligible):
        raise DeliveryPricePStarError("multiple historical pairs reuse one official expiry outcome")
    distribution = _mint_delivery_price_distribution(
        decision_cutoff=reference.decision_time_utc,
        decision_reference_type=reference.reference_type,
        reference_price=reference.reference_price,
        reference_source_record_id=reference.source_record_id,
        reference_dataset_identity=reference.dataset_identity,
        target_expiry=reference.target_expiry_utc,
        pairs=tuple(
            (pair.pair_identity, pair.dataset_identity, pair.physical_log_return)
            for pair in eligible
        ),
        authority_scope="OFFICIAL_EVIDENCE_BACKED",
    )
    with _delivery_lock:
        _distribution_outcome_identities[distribution] = tuple(
            pair.outcome_identity for pair in eligible
        )
    return distribution


def synthetic_delivery_return_pair_for_test(
    *,
    dataset_identity: str,
    decision_time_utc: datetime,
    decision_reference_price: Decimal,
    decision_reference_source_record_id: str = "synthetic-reference",
    target_expiry_utc: datetime,
    outcome_availability_utc: datetime,
    delivery_price: Decimal,
) -> SyntheticDeliveryPriceReturnPair:
    """Create explicit synthetic test data; this never mints an official outcome or P* type."""
    decision_time = _require_delivery_utc(decision_time_utc, "decision_time_utc")
    expiry = _require_delivery_utc(target_expiry_utc, "target_expiry_utc")
    availability = _require_delivery_utc(outcome_availability_utc, "outcome_availability_utc")
    btc_usdc_daily_expiry_utc(_datetime_to_epoch_milliseconds(expiry))
    if (
        not dataset_identity.strip()
        or not decision_reference_source_record_id.strip()
        or decision_reference_price <= 0
        or delivery_price <= 0
        or expiry <= decision_time
        or availability <= decision_time
    ):
        raise DeliveryPricePStarError("synthetic delivery pair violates its explicit test contract")
    with localcontext() as context:
        context.prec = 50
        physical_return = (delivery_price / decision_reference_price).ln()
    horizon = _timedelta_microseconds(expiry - decision_time)
    outcome_identity = hashlib.sha256(
        "\n".join(
            (
                "SYNTHETIC_TEST_ONLY",
                expiry.isoformat(),
                str(delivery_price),
                availability.isoformat(),
            )
        ).encode("utf-8")
    ).hexdigest()
    pair_identity = hashlib.sha256(
        "\n".join(
            (
                "SYNTHETIC_TEST_ONLY",
                dataset_identity,
                decision_time.isoformat(),
                str(decision_reference_price),
                decision_reference_source_record_id,
                outcome_identity,
                str(physical_return),
            )
        ).encode("utf-8")
    ).hexdigest()
    return SyntheticDeliveryPriceReturnPair(
        pair_identity=pair_identity,
        outcome_identity=outcome_identity,
        dataset_identity=dataset_identity,
        decision_time_utc=decision_time,
        decision_reference_price=decision_reference_price,
        decision_reference_source_record_id=decision_reference_source_record_id,
        target_expiry_utc=expiry,
        outcome_availability_utc=availability,
        delivery_price=delivery_price,
        horizon_microseconds=horizon,
        physical_log_return=physical_return,
    )


def synthetic_delivery_return_pair_from_official_outcome_for_test(
    reference: SyntheticBtcUsdcDecisionReference,
    outcome: OfficialDeliveryPriceOutcome,
) -> SyntheticDeliveryPriceReturnPair:
    """Exercise official outcome pairing while preserving synthetic reference scope."""
    if (
        type(reference) is not SyntheticBtcUsdcDecisionReference
        or reference.test_scope != "SYNTHETIC_TEST_ONLY"
    ):
        raise TypeError("synthetic pair fixture requires an explicit synthetic decision reference")
    delivered = require_official_delivery_price_outcome(outcome)
    if reference.target_expiry_utc != delivered.expiry_utc:
        raise DeliveryPricePStarError("synthetic reference and official outcome expiry differ")
    return _synthetic_delivery_pair(
        dataset_identity=reference.dataset_identity,
        decision_time_utc=reference.decision_time_utc,
        decision_reference_price=reference.reference_price,
        decision_reference_source_record_id=reference.source_record_id,
        target_expiry_utc=reference.target_expiry_utc,
        outcome_availability_utc=delivered.availability_time_utc,
        delivery_price=delivered.delivery_price,
        outcome_identity=delivered.outcome_identity,
    )


def synthetic_btc_usdc_decision_reference_for_test(
    *,
    dataset_identity: str,
    decision_time_utc: datetime,
    target_expiry_utc: datetime,
    reference_price: Decimal,
    source_record_id: str,
) -> SyntheticBtcUsdcDecisionReference:
    decision_time = _require_delivery_utc(decision_time_utc, "decision_time_utc")
    expiry = _require_delivery_utc(target_expiry_utc, "target_expiry_utc")
    btc_usdc_daily_expiry_utc(_datetime_to_epoch_milliseconds(expiry))
    if not dataset_identity.strip() or not source_record_id.strip() or expiry <= decision_time:
        raise DeliveryPricePStarError("synthetic decision reference violates its test contract")
    _require_positive_delivery_decimal(reference_price, "synthetic decision reference price")
    return SyntheticBtcUsdcDecisionReference(
        dataset_identity=dataset_identity,
        decision_time_utc=decision_time,
        target_expiry_utc=expiry,
        reference_price=reference_price,
        source_record_id=source_record_id,
    )


def _synthetic_delivery_pair(
    *,
    dataset_identity: str,
    decision_time_utc: datetime,
    decision_reference_price: Decimal,
    decision_reference_source_record_id: str,
    target_expiry_utc: datetime,
    outcome_availability_utc: datetime,
    delivery_price: Decimal,
    outcome_identity: str | None = None,
) -> SyntheticDeliveryPriceReturnPair:
    decision_time = _require_delivery_utc(decision_time_utc, "decision_time_utc")
    expiry = _require_delivery_utc(target_expiry_utc, "target_expiry_utc")
    availability = _require_delivery_utc(outcome_availability_utc, "outcome_availability_utc")
    if expiry <= decision_time or availability <= decision_time:
        raise DeliveryPricePStarError("synthetic delivery pair must represent a later outcome")
    _require_positive_delivery_decimal(
        decision_reference_price, "synthetic decision reference price"
    )
    _require_positive_delivery_decimal(delivery_price, "synthetic delivery price")
    with localcontext() as context:
        context.prec = 50
        physical_return = (delivery_price / decision_reference_price).ln()
    resolved_outcome_id = (
        outcome_identity
        or hashlib.sha256(
            "\n".join(
                (
                    "SYNTHETIC_TEST_ONLY",
                    expiry.isoformat(),
                    str(delivery_price),
                    availability.isoformat(),
                )
            ).encode("utf-8")
        ).hexdigest()
    )
    pair_id = hashlib.sha256(
        "\n".join(
            (
                "SYNTHETIC_TEST_ONLY",
                dataset_identity,
                decision_time.isoformat(),
                str(decision_reference_price),
                decision_reference_source_record_id,
                resolved_outcome_id,
                str(physical_return),
            )
        ).encode("utf-8")
    ).hexdigest()
    return SyntheticDeliveryPriceReturnPair(
        pair_identity=pair_id,
        outcome_identity=resolved_outcome_id,
        dataset_identity=dataset_identity,
        decision_time_utc=decision_time,
        decision_reference_price=decision_reference_price,
        decision_reference_source_record_id=decision_reference_source_record_id,
        target_expiry_utc=expiry,
        outcome_availability_utc=availability,
        delivery_price=delivery_price,
        horizon_microseconds=_timedelta_microseconds(expiry - decision_time),
        physical_log_return=physical_return,
    )


def estimate_synthetic_delivery_price_pstar_for_test(
    *,
    dataset_identity: str,
    decision_cutoff_utc: datetime,
    decision_reference_price: Decimal,
    decision_reference_source_record_id: str,
    target_expiry_utc: datetime,
    historical_pairs: tuple[SyntheticDeliveryPriceReturnPair, ...],
) -> DeliveryPricePhysicalDistribution:
    """Build a labeled synthetic P* fixture for deterministic tests only."""
    cutoff = _require_delivery_utc(decision_cutoff_utc, "decision_cutoff_utc")
    expiry = _require_delivery_utc(target_expiry_utc, "target_expiry_utc")
    btc_usdc_daily_expiry_utc(_datetime_to_epoch_milliseconds(expiry))
    if (
        not dataset_identity.strip()
        or not decision_reference_source_record_id.strip()
        or expiry <= cutoff
        or type(historical_pairs) is not tuple
    ):
        raise DeliveryPricePStarError("synthetic P* inputs violate the explicit test contract")
    _require_positive_delivery_decimal(decision_reference_price, "synthetic P* reference price")
    target_horizon = _timedelta_microseconds(expiry - cutoff)
    included: list[tuple[str, str, Decimal]] = []
    included_expiries: set[datetime] = set()
    for pair in historical_pairs:
        if (
            type(pair) is not SyntheticDeliveryPriceReturnPair
            or pair.test_scope != "SYNTHETIC_TEST_ONLY"
        ):
            raise TypeError("synthetic P* accepts only explicit synthetic test pairs")
        pair_horizon = _timedelta_microseconds(pair.target_expiry_utc - pair.decision_time_utc)
        if (
            pair.outcome_availability_utc < cutoff
            and pair.decision_time_utc < cutoff
            and pair.target_expiry_utc < cutoff
            and pair.target_expiry_utc != expiry
            and pair_horizon == target_horizon
        ):
            if pair.target_expiry_utc in included_expiries:
                raise DeliveryPricePStarError(
                    "synthetic P* pairs reuse one official expiry outcome"
                )
            included_expiries.add(pair.target_expiry_utc)
            included.append((pair.pair_identity, pair.dataset_identity, pair.physical_log_return))
    if not included:
        raise DeliveryPricePStarError("no causally available matching-horizon synthetic test pairs")
    return _mint_delivery_price_distribution(
        decision_cutoff=cutoff,
        decision_reference_type="SYNTHETIC_TEST_BTC_USDC_INDEX_REFERENCE",
        reference_price=decision_reference_price,
        reference_source_record_id=decision_reference_source_record_id,
        reference_dataset_identity=dataset_identity,
        target_expiry=expiry,
        pairs=tuple(included),
        authority_scope="SYNTHETIC_TEST_ONLY",
    )


def require_authoritative_btc_usdc_decision_reference(
    value: object,
) -> BtcUsdcDecisionReference:
    if type(value) is not BtcUsdcDecisionReference:
        raise TypeError("delivery P* requires a verified BTC-USDC decision reference")
    reference = value
    with _delivery_lock:
        issued = _issued_decision_references.get(reference)
    if issued is None or _decision_reference_snapshot(reference) != issued:
        raise TypeError("BTC-USDC decision reference lacks verified replay mint authority")
    return reference


def require_authoritative_delivery_return_pair(
    value: object,
) -> OfficialDeliveryPriceReturnPair:
    if type(value) is not OfficialDeliveryPriceReturnPair:
        raise TypeError("official delivery P* rejects point-index or synthetic return pairs")
    pair = value
    with _delivery_lock:
        issued = _issued_delivery_pairs.get(pair)
    if issued is None or _delivery_pair_snapshot(pair) != issued:
        raise TypeError("official delivery return pair lacks intact outcome mint authority")
    _require_outcome_identity_not_conflicted(pair.outcome_identity)
    return pair


def require_authoritative_delivery_price_pstar(
    value: object,
) -> DeliveryPricePhysicalDistribution:
    if type(value) is not DeliveryPricePhysicalDistribution:
        raise TypeError("delivery payoff requires the exact versioned delivery-price P* type")
    distribution = value
    with _delivery_lock:
        issued = _issued_delivery_distributions.get(distribution)
    if issued is None or _delivery_distribution_snapshot(distribution) != issued:
        raise TypeError("delivery-price P* lacks intact estimator mint authority")
    if distribution.authority_scope != "OFFICIAL_EVIDENCE_BACKED":
        raise TypeError("official delivery payoff rejects synthetic test P* distributions")
    with _delivery_lock:
        outcome_identities = _distribution_outcome_identities.get(distribution)
    if outcome_identities is None:
        raise TypeError("official delivery P* lacks retained outcome-source identities")
    for identity in outcome_identities:
        _require_outcome_identity_not_conflicted(identity)
    return distribution


def require_synthetic_delivery_price_pstar_for_test(
    value: object,
) -> DeliveryPricePhysicalDistribution:
    if type(value) is not DeliveryPricePhysicalDistribution:
        raise TypeError("synthetic payoff tests require the exact delivery-price P* type")
    distribution = value
    with _delivery_lock:
        issued = _issued_delivery_distributions.get(distribution)
    if (
        issued is None
        or _delivery_distribution_snapshot(distribution) != issued
        or distribution.authority_scope != "SYNTHETIC_TEST_ONLY"
    ):
        raise TypeError("value is not an intact synthetic delivery-price P* fixture")
    return distribution


def _mint_delivery_price_distribution(
    *,
    decision_cutoff: datetime,
    decision_reference_type: str,
    reference_price: Decimal,
    reference_source_record_id: str,
    reference_dataset_identity: str,
    target_expiry: datetime,
    pairs: tuple[tuple[str, str, Decimal], ...],
    authority_scope: Literal["OFFICIAL_EVIDENCE_BACKED", "SYNTHETIC_TEST_ONLY"],
) -> DeliveryPricePhysicalDistribution:
    if not pairs or any(
        type(physical_return) is not Decimal or not physical_return.is_finite()
        for _, _, physical_return in pairs
    ):
        raise DeliveryPricePStarError("delivery P* requires finite nonempty log-return scenarios")
    _require_positive_delivery_decimal(reference_price, "delivery P* reference price")
    if target_expiry <= decision_cutoff:
        raise DeliveryPricePStarError("delivery P* reference and target expiry are invalid")
    returns = tuple(item[2] for item in pairs)
    count = len(returns)
    with localcontext() as context:
        context.prec = 50
        base_probability = Decimal(1) / Decimal(count)
        probabilities = (base_probability,) * (count - 1) + (
            Decimal(1) - base_probability * Decimal(count - 1),
        )
        scenarios = tuple(reference_price * physical_return.exp() for physical_return in returns)
    if any(not value.is_finite() or value <= 0 for value in scenarios):
        raise DeliveryPricePStarError(
            "delivery-price scenario reconstruction is not finite and positive"
        )
    values: dict[str, object] = {
        "model_id": DELIVERY_PRICE_PSTAR_MODEL_ID,
        "target_semantics": DELIVERY_PRICE_TARGET_SEMANTICS,
        "authority_scope": authority_scope,
        "decision_cutoff_utc": decision_cutoff,
        "decision_reference_type": decision_reference_type,
        "decision_reference_price": reference_price,
        "decision_reference_price_unit": "USDC_PER_BTC",
        "decision_reference_source_record_id": reference_source_record_id,
        "decision_reference_dataset_identity": reference_dataset_identity,
        "target_expiry_utc": target_expiry,
        "horizon_microseconds": _timedelta_microseconds(target_expiry - decision_cutoff),
        "dataset_identities": tuple(item[1] for item in pairs),
        "included_pair_identities": tuple(item[0] for item in pairs),
        "log_returns": returns,
        "log_return_unit": "DIMENSIONLESS_LOG_RETURN",
        "delivery_price_scenarios": scenarios,
        "delivery_price_scenario_unit": "USDC_PER_BTC",
        "scenario_probabilities": probabilities,
        "decimal_precision": 50,
        "sample_count": count,
        "sample_adequacy": "NOT_ASSESSED",
        "availability_rule": "OUTCOME_AVAILABILITY_STRICTLY_BEFORE_DECISION_CUTOFF",
        "validity": "VALID",
    }
    distribution = object.__new__(DeliveryPricePhysicalDistribution)
    for field in fields(DeliveryPricePhysicalDistribution):
        object.__setattr__(distribution, field.name, values[field.name])
    with _delivery_lock:
        _issued_delivery_distributions[distribution] = _delivery_distribution_snapshot(distribution)
    return distribution


def _decision_reference_snapshot(value: BtcUsdcDecisionReference) -> tuple[object, ...]:
    return tuple(
        (
            item.name,
            causal_identity_snapshot(object.__getattribute__(value, item.name))
            if item.name == "data_identity"
            else object.__getattribute__(value, item.name),
        )
        for item in fields(value)
    )


def _delivery_pair_snapshot(value: OfficialDeliveryPriceReturnPair) -> tuple[object, ...]:
    return tuple(object.__getattribute__(value, item.name) for item in fields(value))


def _delivery_distribution_snapshot(value: DeliveryPricePhysicalDistribution) -> tuple[object, ...]:
    return tuple(object.__getattribute__(value, item.name) for item in fields(value))


def _require_delivery_utc(value: datetime, field_name: str) -> datetime:
    if type(value) is not datetime or value.tzinfo is None or value.utcoffset() != timedelta(0):
        raise DeliveryPricePStarError(f"{field_name} must be a UTC-aware datetime")
    return value.astimezone(UTC)


def _require_positive_delivery_decimal(value: object, field_name: str) -> Decimal:
    if type(value) is not Decimal or not value.is_finite() or value <= 0:
        raise DeliveryPricePStarError(f"{field_name} must be an exact finite positive Decimal")
    return value


def _timedelta_microseconds(value: timedelta) -> int:
    return ((value.days * 24 * 60 * 60 + value.seconds) * 1_000_000) + value.microseconds


def _datetime_to_epoch_milliseconds(value: datetime) -> int:
    epoch = datetime(1970, 1, 1, tzinfo=UTC)
    delta = _require_delivery_utc(value, "expiry_utc") - epoch
    micros = _timedelta_microseconds(delta)
    if micros % 1000 != 0:
        raise DeliveryPricePStarError("daily expiry must have millisecond timestamp precision")
    return micros // 1000


def _nearest_rank_quantile(sorted_values: tuple[float, ...], probability: float) -> float:
    index = max(0, min(len(sorted_values) - 1, ceil(len(sorted_values) * probability) - 1))
    return sorted_values[index]
