"""Bounded synthetic equity-path and risk-of-ruin research simulation."""

from __future__ import annotations

import math
import random
from dataclasses import dataclass, field
from decimal import Decimal
from enum import StrEnum
from fractions import Fraction
from typing import Literal

from ov1.domain.enums import CapitalTier
from ov1.risk.bankroll import Currency, _finite_decimal
from ov1.risk.money_management import drawdown_governor

MAX_PATH_OBSERVATIONS = 1_000_000


class RuinThresholdBasis(StrEnum):
    ABSOLUTE_MINIMUM_VIABLE_CAPITAL = "ABSOLUTE_MINIMUM_VIABLE_CAPITAL"
    STRATEGY_CAPABILITY_FLOOR = "STRATEGY_CAPABILITY_FLOOR"
    STARTING_RISK_CAPITAL_FRACTION = "STARTING_RISK_CAPITAL_FRACTION"


class SimulationSource(StrEnum):
    SYNTHETIC_IID_REFERENCE = "SYNTHETIC_IID_REFERENCE"
    SYNTHETIC_SCENARIO_REFERENCE = "SYNTHETIC_SCENARIO_REFERENCE"
    REAL_EMPIRICAL_NOT_AVAILABLE = "REAL_EMPIRICAL_NOT_AVAILABLE"


@dataclass(frozen=True, slots=True)
class RuinThreshold:
    currency: Currency
    basis: RuinThresholdBasis
    value: Decimal
    scenario_evidence_id: str
    production_calibrated: Literal[False] = field(default=False, init=False)

    def __post_init__(self) -> None:
        if type(self.basis) is not RuinThresholdBasis:
            raise ValueError("ruin threshold requires an explicit exact basis")
        if type(self.currency) is not Currency:
            raise ValueError("ruin threshold requires explicit currency")
        _finite_decimal(self.value, "ruin threshold")
        if self.basis is RuinThresholdBasis.STARTING_RISK_CAPITAL_FRACTION and self.value > 1:
            raise ValueError("starting capital ruin fraction must be within [0, 1]")
        if type(self.scenario_evidence_id) is not str or not self.scenario_evidence_id.strip():
            raise ValueError("scenario ruin threshold requires an evidence identifier")

    def resolve(self, starting_equity: Decimal) -> Decimal:
        _finite_decimal(starting_equity, "starting equity")
        if starting_equity <= 0:
            raise ValueError("starting equity must be positive")
        if self.basis is RuinThresholdBasis.STARTING_RISK_CAPITAL_FRACTION:
            return _decimal_from_fraction(Fraction(starting_equity) * Fraction(self.value))
        return self.value


def _decimal_from_fraction(value: Fraction) -> Decimal:
    numerator, denominator = value.numerator, value.denominator
    twos = fives = 0
    while denominator % 2 == 0:
        denominator //= 2
        twos += 1
    while denominator % 5 == 0:
        denominator //= 5
        fives += 1
    if denominator != 1:
        raise ArithmeticError("fraction is not exactly representable as a finite Decimal")
    scale = max(twos, fives)
    coefficient = numerator * 2 ** (scale - twos) * 5 ** (scale - fives)
    sign = 1 if coefficient < 0 else 0
    digits = tuple(int(char) for char in str(abs(coefficient))) or (0,)
    return Decimal((sign, digits, -scale))


@dataclass(frozen=True, slots=True)
class RiskPeriod:
    """One explicit synthetic period; shocks are values, never assigned probabilities."""

    return_per_risk_unit: float
    requested_fraction: float
    withdrawal: float
    strategy_available: bool
    model_healthy: bool
    execution_healthy: bool
    capital_tier: CapitalTier
    tail_loss_shock: float
    execution_cost_shock: float
    liquidity_capacity_multiplier: float

    def __post_init__(self) -> None:
        for name in (
            "return_per_risk_unit",
            "requested_fraction",
            "withdrawal",
            "tail_loss_shock",
            "execution_cost_shock",
            "liquidity_capacity_multiplier",
        ):
            value = getattr(self, name)
            if type(value) not in {int, float} or not math.isfinite(value):
                raise ValueError(f"{name} must be a finite number")
        if not 0 <= self.requested_fraction <= 1 or self.withdrawal < 0 or self.tail_loss_shock > 0:
            raise ValueError("risk fraction and withdrawal must be nonnegative and bounded")
        if self.execution_cost_shock < 0:
            raise ValueError("execution-cost shock must be nonnegative")
        if not 0 <= self.liquidity_capacity_multiplier <= 1:
            raise ValueError("liquidity capacity multiplier must be within [0, 1]")
        if any(
            type(value) is not bool
            for value in (self.strategy_available, self.model_healthy, self.execution_healthy)
        ):
            raise ValueError("strategy and health states must be explicit booleans")
        if type(self.capital_tier) is not CapitalTier:
            raise ValueError("equity-path periods require a canonical capital tier")


@dataclass(frozen=True, slots=True)
class EquityPathScenario:
    scenario_id: str
    currency: Currency
    periods: tuple[RiskPeriod, ...]
    drawdown_schedule: tuple[tuple[float, float], ...]
    tier_fraction_caps: tuple[tuple[CapitalTier, float], ...] | None
    source: SimulationSource
    evidence_state: Literal["SYNTHETIC_SCENARIO"] = field(default="SYNTHETIC_SCENARIO", init=False)

    def __post_init__(self) -> None:
        if type(self.scenario_id) is not str or not self.scenario_id.strip():
            raise ValueError("scenario requires a nonempty ID")
        if type(self.currency) is not Currency:
            raise ValueError("equity-path scenario requires explicit currency")
        if (
            type(self.periods) is not tuple
            or not self.periods
            or any(type(period) is not RiskPeriod for period in self.periods)
        ):
            raise ValueError("scenario requires explicit nonempty RiskPeriod values")
        if type(self.drawdown_schedule) is not tuple:
            raise ValueError("scenario must carry an explicit drawdown schedule")
        if type(self.source) is not SimulationSource or self.source not in {
            SimulationSource.SYNTHETIC_IID_REFERENCE,
            SimulationSource.SYNTHETIC_SCENARIO_REFERENCE,
        }:
            raise ValueError("scenario source must remain explicitly synthetic")
        if self.tier_fraction_caps is not None:
            if type(self.tier_fraction_caps) is not tuple:
                raise ValueError("tier fraction caps must be immutable when supplied")
            tiers = [tier for tier, _ in self.tier_fraction_caps]
            if set(tiers) != set(CapitalTier) or len(tiers) != len(CapitalTier):
                raise ValueError("explicit tier caps must cover each canonical tier exactly once")
            if any(
                type(value) not in {int, float} or not math.isfinite(value) or not 0 <= value <= 1
                for _, value in self.tier_fraction_caps
            ):
                raise ValueError("tier fraction caps must be explicit finite values in [0, 1]")


@dataclass(frozen=True, slots=True)
class IIDScenarioPolicy:
    currency: Currency
    requested_fraction: float
    withdrawal: float
    strategy_available: bool
    model_healthy: bool
    execution_healthy: bool
    capital_tier: CapitalTier
    tail_loss_shock: float
    execution_cost_shock: float
    liquidity_capacity_multiplier: float

    def __post_init__(self) -> None:
        if type(self.currency) is not Currency:
            raise ValueError("IID scenario policy requires explicit currency")

    def period(self, outcome: float) -> RiskPeriod:
        return RiskPeriod(
            outcome,
            self.requested_fraction,
            self.withdrawal,
            self.strategy_available,
            self.model_healthy,
            self.execution_healthy,
            self.capital_tier,
            self.tail_loss_shock,
            self.execution_cost_shock,
            self.liquidity_capacity_multiplier,
        )


def sample_iid_reference_scenarios(
    *,
    outcomes: tuple[float, ...],
    path_count: int,
    periods_per_path: int,
    seed: int,
    policy: IIDScenarioPolicy,
    drawdown_schedule: tuple[tuple[float, float], ...],
    tier_fraction_caps: tuple[tuple[CapitalTier, float], ...] | None,
) -> tuple[EquityPathScenario, ...]:
    """Generate reproducible IID stress references from explicit synthetic outcomes."""
    if (
        type(outcomes) is not tuple
        or not outcomes
        or any(type(value) not in {int, float} or not math.isfinite(value) for value in outcomes)
    ):
        raise ValueError("IID reference outcomes must be a finite nonempty tuple")
    if (
        type(path_count) is not int
        or path_count < 1
        or type(periods_per_path) is not int
        or periods_per_path < 1
    ):
        raise ValueError("path count and periods per path must be explicit positive integers")
    if path_count * periods_per_path > MAX_PATH_OBSERVATIONS:
        raise ValueError("synthetic path generation exceeds the bounded observation budget")
    if type(seed) is not int or type(policy) is not IIDScenarioPolicy:
        raise ValueError("IID generation requires an exact seed and policy")
    generator = random.Random(seed)
    scenarios: list[EquityPathScenario] = []
    for path_index in range(path_count):
        periods = tuple(policy.period(generator.choice(outcomes)) for _ in range(periods_per_path))
        scenarios.append(
            EquityPathScenario(
                f"iid-{seed}-{path_index}",
                policy.currency,
                periods,
                drawdown_schedule,
                tier_fraction_caps,
                SimulationSource.SYNTHETIC_IID_REFERENCE,
            )
        )
    return tuple(scenarios)


@dataclass(frozen=True, slots=True)
class PathOutcome:
    scenario_id: str
    equity: tuple[float, ...]
    maximum_drawdown: float
    ruined: bool
    time_to_recovery_periods: int | None
    geometric_growth: float
    withdrawal_capital_constraint: bool


@dataclass(frozen=True, slots=True)
class WorstPath:
    scenario_id: str
    equity: tuple[float, ...]


@dataclass(frozen=True, slots=True)
class RuinSimulationResult:
    currency: Currency
    source: SimulationSource
    risk_of_ruin_probability: float
    ending_wealth_percentiles: tuple[tuple[float, float], ...]
    maximum_drawdown_distribution: tuple[float, ...]
    probability_maximum_drawdown_exceeds: float | None
    maximum_drawdown_threshold: float | None
    time_to_recovery_periods: tuple[tuple[str, int | None], ...]
    worst_path: WorstPath
    median_geometric_growth: float
    lower_tail_geometric_growth: float
    path_outcomes: tuple[PathOutcome, ...]
    withdrawal_capital_constraint_paths: tuple[str, ...]
    resolved_ruin_threshold: Decimal
    real_data_availability: Literal["REAL_EMPIRICAL_NOT_AVAILABLE"] = field(
        default="REAL_EMPIRICAL_NOT_AVAILABLE", init=False
    )
    real_ruin_calibration_state: Literal["REAL_RUIN_CALIBRATION_INSUFFICIENT"] = field(
        default="REAL_RUIN_CALIBRATION_INSUFFICIENT", init=False
    )
    production_eligible: Literal[False] = field(default=False, init=False)


def _percentile(values: tuple[float, ...], quantile: float) -> float:
    ordered = sorted(values)
    position = (len(ordered) - 1) * quantile
    lower = math.floor(position)
    upper = math.ceil(position)
    if lower == upper:
        return ordered[lower]
    weight = position - lower
    return ordered[lower] * (1 - weight) + ordered[upper] * weight


def _simulate_one(
    scenario: EquityPathScenario,
    starting_equity: float,
    ruin_threshold: float,
) -> PathOutcome:
    equity = [starting_equity]
    high_water = starting_equity
    max_drawdown = 0.0
    first_underwater_peak: float | None = None
    recovery: int | None = None
    log_growths: list[float] = []
    withdrawal_constraint = False
    tier_caps = dict(scenario.tier_fraction_caps or ())

    for index, period in enumerate(scenario.periods, start=1):
        current = equity[-1]
        if current <= ruin_threshold:
            equity.append(current)
            log_growths.append(float("-inf"))
            continue
        current_drawdown = 1.0 - current / high_water
        governor = drawdown_governor(
            current_drawdown,
            scenario.drawdown_schedule,
            strategy_healthy=period.strategy_available,
            model_healthy=period.model_healthy,
            execution_healthy=period.execution_healthy,
        )
        risk_fraction = period.requested_fraction * governor.multiplier
        risk_fraction *= period.liquidity_capacity_multiplier
        if tier_caps:
            risk_fraction = min(risk_fraction, tier_caps[period.capital_tier])
        effective_return = period.return_per_risk_unit + period.tail_loss_shock
        execution_cost_shock = period.execution_cost_shock
        if not period.strategy_available:
            risk_fraction = 0.0
            effective_return = 0.0
            execution_cost_shock = 0.0
        gross_factor = 1.0 + risk_fraction * effective_return
        if not math.isfinite(gross_factor) or gross_factor < 0:
            raise ValueError("scenario loss exceeds the modeled equity limit")
        after_execution = max(0.0, gross_factor - execution_cost_shock)
        after_withdrawal = current * after_execution - period.withdrawal
        if period.withdrawal > current * after_execution:
            withdrawal_constraint = True
        next_equity = max(0.0, after_withdrawal)
        if not math.isfinite(next_equity):
            raise ValueError("scenario equity exceeds the finite simulation domain")
        if (
            period.withdrawal > 0
            and current * after_execution > ruin_threshold
            and next_equity <= ruin_threshold
        ):
            withdrawal_constraint = True
        growth_factor = after_execution if period.strategy_available else 1.0
        log_growths.append(math.log(growth_factor) if growth_factor > 0 else float("-inf"))
        equity.append(next_equity)
        if next_equity < high_water and first_underwater_peak is None:
            first_underwater_peak = high_water
        high_water = max(high_water, next_equity)
        drawdown = 1.0 - next_equity / high_water if high_water > 0 else 1.0
        max_drawdown = max(max_drawdown, drawdown)
        if (
            first_underwater_peak is not None
            and recovery is None
            and next_equity >= first_underwater_peak
        ):
            recovery = index

    geometric_growth = (
        -1.0
        if any(value == float("-inf") for value in log_growths)
        else math.expm1(math.fsum(log_growths) / len(log_growths))
        if log_growths
        else 0.0
    )
    return PathOutcome(
        scenario.scenario_id,
        tuple(equity),
        max_drawdown,
        min(equity) <= ruin_threshold,
        recovery if first_underwater_peak is not None else 0,
        geometric_growth,
        withdrawal_constraint,
    )


def simulate_risk_of_ruin(
    *,
    scenarios: tuple[EquityPathScenario, ...],
    currency: Currency,
    starting_equity: Decimal,
    ruin_threshold: RuinThreshold,
    maximum_drawdown_threshold: float | None,
) -> RuinSimulationResult:
    """Run deterministic, synthetic scenarios; no empirical calibration is inferred."""
    if (
        type(scenarios) is not tuple
        or not scenarios
        or any(type(scenario) is not EquityPathScenario for scenario in scenarios)
    ):
        raise ValueError("ruin simulation requires explicit nonempty scenario paths")
    if len({scenario.scenario_id for scenario in scenarios}) != len(scenarios):
        raise ValueError("scenario IDs must be unique")
    observations = sum(len(scenario.periods) for scenario in scenarios)
    if observations > MAX_PATH_OBSERVATIONS:
        raise ValueError("equity simulation exceeds the bounded observation budget")
    _finite_decimal(starting_equity, "starting equity")
    if starting_equity <= 0:
        raise ValueError("starting equity must be positive")
    if type(ruin_threshold) is not RuinThreshold:
        raise ValueError("ruin threshold must be explicit and typed")
    if type(currency) is not Currency or ruin_threshold.currency is not currency:
        raise ValueError("starting equity and ruin threshold require the same explicit currency")
    if any(scenario.currency is not currency for scenario in scenarios):
        raise ValueError("all equity paths must use the starting-equity currency")
    if maximum_drawdown_threshold is not None and (
        type(maximum_drawdown_threshold) not in {int, float}
        or not math.isfinite(maximum_drawdown_threshold)
        or not 0 <= maximum_drawdown_threshold <= 1
    ):
        raise ValueError("maximum drawdown threshold must be explicit within [0, 1]")
    threshold = ruin_threshold.resolve(starting_equity)
    start_float = float(starting_equity)
    threshold_float = float(threshold)
    if not math.isfinite(start_float) or not math.isfinite(threshold_float):
        raise ValueError("currency values are outside the finite simulation domain")
    outcomes = tuple(
        _simulate_one(scenario, start_float, threshold_float) for scenario in scenarios
    )
    endings = tuple(outcome.equity[-1] for outcome in outcomes)
    growths = tuple(outcome.geometric_growth for outcome in outcomes)
    drawdowns = tuple(sorted(outcome.maximum_drawdown for outcome in outcomes))
    ruin_probability = sum(outcome.ruined for outcome in outcomes) / len(outcomes)
    probability_mdd = (
        sum(outcome.maximum_drawdown > maximum_drawdown_threshold for outcome in outcomes)
        / len(outcomes)
        if maximum_drawdown_threshold is not None
        else None
    )
    worst = min(outcomes, key=lambda outcome: (outcome.equity[-1], outcome.scenario_id))
    return RuinSimulationResult(
        currency,
        (
            SimulationSource.SYNTHETIC_IID_REFERENCE
            if all(
                scenario.source is SimulationSource.SYNTHETIC_IID_REFERENCE
                for scenario in scenarios
            )
            else SimulationSource.SYNTHETIC_SCENARIO_REFERENCE
        ),
        ruin_probability,
        tuple(
            (quantile, _percentile(endings, quantile)) for quantile in (0.05, 0.25, 0.5, 0.75, 0.95)
        ),
        drawdowns,
        probability_mdd,
        maximum_drawdown_threshold,
        tuple((outcome.scenario_id, outcome.time_to_recovery_periods) for outcome in outcomes),
        WorstPath(worst.scenario_id, worst.equity),
        _percentile(growths, 0.5),
        _percentile(growths, 0.05),
        outcomes,
        tuple(outcome.scenario_id for outcome in outcomes if outcome.withdrawal_capital_constraint),
        threshold,
    )
