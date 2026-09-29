"""Bounded synthetic equity-path and risk-of-ruin research simulation."""

from __future__ import annotations

import math
import random
from dataclasses import dataclass, field
from decimal import Decimal
from enum import StrEnum
from fractions import Fraction
from typing import Literal, cast

from ov1.domain.enums import CapitalTier
from ov1.risk.bankroll import (
    Currency,
    _finite_decimal,
    _IssuedResearchValue,
)
from ov1.risk.contract_identity import canonical_snapshot_digest, make_explicit_contract_factory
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

    @property
    def identity(self) -> str:
        return canonical_snapshot_digest(_ruin_threshold_snapshot(self))


def _ruin_threshold_snapshot(value: RuinThreshold) -> tuple[object, ...]:
    if (
        type(value) is not RuinThreshold
        or type(value.currency) is not Currency
        or type(value.basis) is not RuinThresholdBasis
        or value.production_calibrated is not False
    ):
        raise TypeError("ruin threshold contains a noncanonical domain value")
    return (
        "ruin-threshold/v1",
        value.currency.value,
        value.basis.value,
        value.value,
        value.scenario_evidence_id,
        value.production_calibrated,
    )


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
class RuinSimulationSpecification:
    """Detached identity of every input that determines the reported path metrics."""

    currency: Currency
    starting_equity: Decimal
    scenario_inputs: tuple[tuple[object, ...], ...]
    ruin_threshold_basis: RuinThresholdBasis
    ruin_threshold_value: Decimal
    ruin_threshold_currency: Currency
    scenario_evidence_id: str
    resolved_ruin_threshold: Decimal
    maximum_drawdown_threshold: float | None
    simulation_source: SimulationSource

    @property
    def threshold_identity(self) -> str:
        if (
            type(self.ruin_threshold_basis) is not RuinThresholdBasis
            or type(self.ruin_threshold_currency) is not Currency
        ):
            raise TypeError("simulation specification contains a noncanonical threshold")
        return canonical_snapshot_digest(
            (
                "ruin-threshold-resolved/v1",
                self.ruin_threshold_basis.value,
                self.ruin_threshold_value,
                self.ruin_threshold_currency.value,
                self.scenario_evidence_id,
                self.resolved_ruin_threshold,
            )
        )

    @property
    def identity(self) -> str:
        if (
            type(self.currency) is not Currency
            or type(self.ruin_threshold_basis) is not RuinThresholdBasis
            or type(self.ruin_threshold_currency) is not Currency
            or type(self.simulation_source) is not SimulationSource
        ):
            raise TypeError("simulation specification contains a noncanonical domain value")
        return canonical_snapshot_digest(
            (
                "ruin-simulation-specification/v1",
                self.currency.value,
                self.starting_equity,
                self.scenario_inputs,
                self.ruin_threshold_basis.value,
                self.ruin_threshold_value,
                self.ruin_threshold_currency.value,
                self.scenario_evidence_id,
                self.resolved_ruin_threshold,
                self.maximum_drawdown_threshold,
                self.simulation_source.value,
            )
        )


@dataclass(frozen=True, slots=True, init=False, eq=False, weakref_slot=True)
class RuinSimulationResult(_IssuedResearchValue):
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
    simulation_specification: RuinSimulationSpecification
    real_data_availability: Literal["REAL_EMPIRICAL_NOT_AVAILABLE"] = field(
        default="REAL_EMPIRICAL_NOT_AVAILABLE", init=False
    )
    real_ruin_calibration_state: Literal["REAL_RUIN_CALIBRATION_INSUFFICIENT"] = field(
        default="REAL_RUIN_CALIBRATION_INSUFFICIENT", init=False
    )
    _factory_snapshot_digest: str = field(init=False, repr=False, compare=False)

    @property
    def resolved_ruin_threshold(self) -> Decimal:
        return self.simulation_specification.resolved_ruin_threshold

    @property
    def threshold_identity(self) -> str:
        return self.simulation_specification.threshold_identity

    @property
    def simulation_identity(self) -> str:
        return self.simulation_specification.identity

    @property
    def production_eligible(self) -> Literal[False]:
        return False


def _path_outcome_snapshot(value: PathOutcome) -> tuple[object, ...]:
    if type(value) is not PathOutcome:
        raise TypeError("ruin result contains a noncanonical path outcome")
    return (
        value.scenario_id,
        value.equity,
        value.maximum_drawdown,
        value.ruined,
        value.time_to_recovery_periods,
        value.geometric_growth,
        value.withdrawal_capital_constraint,
    )


def _worst_path_snapshot(value: WorstPath) -> tuple[object, ...]:
    if type(value) is not WorstPath:
        raise TypeError("ruin result contains a noncanonical worst path")
    return (value.scenario_id, value.equity)


def _ruin_result_snapshot(value: RuinSimulationResult) -> tuple[object, ...]:
    if (
        type(value) is not RuinSimulationResult
        or type(value.currency) is not Currency
        or type(value.source) is not SimulationSource
        or type(value.simulation_specification) is not RuinSimulationSpecification
    ):
        raise TypeError("ruin result contains a noncanonical domain value")
    return (
        "ruin-simulation-result/v1",
        value.currency.value,
        value.source.value,
        value.risk_of_ruin_probability,
        value.ending_wealth_percentiles,
        value.maximum_drawdown_distribution,
        value.probability_maximum_drawdown_exceeds,
        value.maximum_drawdown_threshold,
        value.time_to_recovery_periods,
        _worst_path_snapshot(value.worst_path),
        value.median_geometric_growth,
        value.lower_tail_geometric_growth,
        tuple(_path_outcome_snapshot(item) for item in value.path_outcomes),
        value.withdrawal_capital_constraint_paths,
        value.simulation_specification.identity,
        value.real_data_availability,
        value.real_ruin_calibration_state,
    )


_mint_ruin_result, _require_ruin_result = make_explicit_contract_factory(
    RuinSimulationResult,
    "ruin simulation result",
    (
        "currency",
        "source",
        "risk_of_ruin_probability",
        "ending_wealth_percentiles",
        "maximum_drawdown_distribution",
        "probability_maximum_drawdown_exceeds",
        "maximum_drawdown_threshold",
        "time_to_recovery_periods",
        "worst_path",
        "median_geometric_growth",
        "lower_tail_geometric_growth",
        "path_outcomes",
        "withdrawal_capital_constraint_paths",
        "simulation_specification",
        "real_data_availability",
        "real_ruin_calibration_state",
    ),
    "_factory_snapshot_digest",
    _ruin_result_snapshot,
)


def validate_ruin_simulation_result(result: object) -> RuinSimulationResult:
    """Reject unissued, copied, altered, or cross-specification simulation outputs."""
    return _require_ruin_result(result)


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


def _scenario_snapshot(scenario: EquityPathScenario) -> tuple[object, ...]:
    if (
        type(scenario) is not EquityPathScenario
        or type(scenario.currency) is not Currency
        or type(scenario.source) is not SimulationSource
    ):
        raise TypeError("simulation requires exact EquityPathScenario values")
    periods: list[tuple[object, ...]] = []
    for period in scenario.periods:
        if type(period) is not RiskPeriod or type(period.capital_tier) is not CapitalTier:
            raise TypeError("scenario contains a noncanonical RiskPeriod")
        periods.append(
            (
                period.return_per_risk_unit,
                period.requested_fraction,
                period.withdrawal,
                period.strategy_available,
                period.model_healthy,
                period.execution_healthy,
                period.capital_tier.value,
                period.tail_loss_shock,
                period.execution_cost_shock,
                period.liquidity_capacity_multiplier,
            )
        )
    if scenario.tier_fraction_caps is not None and any(
        type(tier) is not CapitalTier for tier, _ in scenario.tier_fraction_caps
    ):
        raise TypeError("scenario contains a noncanonical capital tier cap")
    caps = (
        None
        if scenario.tier_fraction_caps is None
        else tuple((tier.value, cap) for tier, cap in scenario.tier_fraction_caps)
    )
    return (
        scenario.scenario_id,
        scenario.currency.value,
        tuple(periods),
        scenario.drawdown_schedule,
        caps,
        scenario.source.value,
    )


def _scenario_from_snapshot(snapshot: tuple[object, ...]) -> EquityPathScenario:
    scenario_id, currency, periods, schedule, caps, source = snapshot
    detached_periods = tuple(
        RiskPeriod(
            cast(float, row[0]),
            cast(float, row[1]),
            cast(float, row[2]),
            cast(bool, row[3]),
            cast(bool, row[4]),
            cast(bool, row[5]),
            CapitalTier(cast(str, row[6])),
            cast(float, row[7]),
            cast(float, row[8]),
            cast(float, row[9]),
        )
        for row in cast(tuple[tuple[object, ...], ...], periods)
    )
    detached_caps = (
        None
        if caps is None
        else tuple(
            (CapitalTier(tier), value) for tier, value in cast(tuple[tuple[str, float], ...], caps)
        )
    )
    return EquityPathScenario(
        cast(str, scenario_id),
        Currency(cast(str, currency)),
        detached_periods,
        cast(tuple[tuple[float, float], ...], schedule),
        detached_caps,
        SimulationSource(cast(str, source)),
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
    scenario_snapshots = tuple(_scenario_snapshot(scenario) for scenario in scenarios)
    detached_scenarios = tuple(_scenario_from_snapshot(item) for item in scenario_snapshots)
    observations = sum(len(scenario.periods) for scenario in detached_scenarios)
    if observations > MAX_PATH_OBSERVATIONS:
        raise ValueError("equity simulation exceeds the bounded observation budget")
    _finite_decimal(starting_equity, "starting equity")
    if starting_equity <= 0:
        raise ValueError("starting equity must be positive")
    if type(ruin_threshold) is not RuinThreshold:
        raise ValueError("ruin threshold must be explicit and typed")
    threshold_spec = RuinThreshold(
        ruin_threshold.currency,
        ruin_threshold.basis,
        ruin_threshold.value,
        ruin_threshold.scenario_evidence_id,
    )
    if type(currency) is not Currency or threshold_spec.currency is not currency:
        raise ValueError("starting equity and ruin threshold require the same explicit currency")
    if any(scenario.currency is not currency for scenario in detached_scenarios):
        raise ValueError("all equity paths must use the starting-equity currency")
    if maximum_drawdown_threshold is not None and (
        type(maximum_drawdown_threshold) not in {int, float}
        or not math.isfinite(maximum_drawdown_threshold)
        or not 0 <= maximum_drawdown_threshold <= 1
    ):
        raise ValueError("maximum drawdown threshold must be explicit within [0, 1]")
    threshold = threshold_spec.resolve(starting_equity)
    start_float = float(starting_equity)
    threshold_float = float(threshold)
    if not math.isfinite(start_float) or not math.isfinite(threshold_float):
        raise ValueError("currency values are outside the finite simulation domain")
    outcomes = tuple(
        _simulate_one(scenario, start_float, threshold_float) for scenario in detached_scenarios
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
    source = (
        SimulationSource.SYNTHETIC_IID_REFERENCE
        if all(
            scenario.source is SimulationSource.SYNTHETIC_IID_REFERENCE
            for scenario in detached_scenarios
        )
        else SimulationSource.SYNTHETIC_SCENARIO_REFERENCE
    )
    specification = RuinSimulationSpecification(
        currency=currency,
        starting_equity=starting_equity,
        scenario_inputs=scenario_snapshots,
        ruin_threshold_basis=threshold_spec.basis,
        ruin_threshold_value=threshold_spec.value,
        ruin_threshold_currency=threshold_spec.currency,
        scenario_evidence_id=threshold_spec.scenario_evidence_id,
        resolved_ruin_threshold=threshold,
        maximum_drawdown_threshold=(
            None if maximum_drawdown_threshold is None else float(maximum_drawdown_threshold)
        ),
        simulation_source=source,
    )
    return _mint_ruin_result(
        {
            "currency": currency,
            "source": source,
            "risk_of_ruin_probability": ruin_probability,
            "ending_wealth_percentiles": tuple(
                (quantile, _percentile(endings, quantile))
                for quantile in (0.05, 0.25, 0.5, 0.75, 0.95)
            ),
            "maximum_drawdown_distribution": drawdowns,
            "probability_maximum_drawdown_exceeds": probability_mdd,
            "maximum_drawdown_threshold": maximum_drawdown_threshold,
            "time_to_recovery_periods": tuple(
                (outcome.scenario_id, outcome.time_to_recovery_periods) for outcome in outcomes
            ),
            "worst_path": WorstPath(worst.scenario_id, worst.equity),
            "median_geometric_growth": _percentile(growths, 0.5),
            "lower_tail_geometric_growth": _percentile(growths, 0.05),
            "path_outcomes": outcomes,
            "withdrawal_capital_constraint_paths": tuple(
                outcome.scenario_id for outcome in outcomes if outcome.withdrawal_capital_constraint
            ),
            "simulation_specification": specification,
            "real_data_availability": "REAL_EMPIRICAL_NOT_AVAILABLE",
            "real_ruin_calibration_state": "REAL_RUIN_CALIBRATION_INSUFFICIENT",
        }
    )
