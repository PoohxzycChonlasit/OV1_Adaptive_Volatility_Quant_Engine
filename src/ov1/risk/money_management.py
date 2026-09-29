"""Research references for Kelly, drawdown, CVaR, and composed fractions."""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from decimal import Decimal
from enum import StrEnum
from fractions import Fraction
from typing import Literal

from ov1.risk.bankroll import (
    Currency,
    _IssuedResearchValue,
)
from ov1.risk.contract_identity import canonical_snapshot_digest, make_explicit_contract_factory


class KellyState(StrEnum):
    POSITIVE_REFERENCE = "POSITIVE_REFERENCE"
    ZERO_OR_NEGATIVE_EDGE = "ZERO_OR_NEGATIVE_EDGE"
    RUIN_CAUSING_CANDIDATES = "RUIN_CAUSING_CANDIDATES"


class FinalFractionState(StrEnum):
    SYNTHETIC_SIZING_REFERENCE = "SYNTHETIC_SIZING_REFERENCE"
    CALIBRATED_RESEARCH_REFERENCE = "CALIBRATED_RESEARCH_REFERENCE"
    FINAL_RISK_FRACTION_INCOMPLETE = "FINAL_RISK_FRACTION_INCOMPLETE"


class FractionEvidenceState(StrEnum):
    SYNTHETIC_REFERENCE = "SYNTHETIC_REFERENCE"
    UNCALIBRATED_RESEARCH = "UNCALIBRATED_RESEARCH"
    VERIFIED_CALIBRATION_EVIDENCE = "VERIFIED_CALIBRATION_EVIDENCE"


MAX_STATISTICAL_OBSERVATIONS = 1_000_000
MAX_KELLY_EVALUATIONS = 1_000_000


@dataclass(frozen=True, slots=True)
class KellyReference:
    fraction: float
    expected_log_growth: float
    state: KellyState
    rejected_fractions: tuple[float, ...]
    advisory_only: Literal[True] = field(default=True, init=False)


def _finite_vector(values: tuple[float, ...], label: str) -> None:
    if type(values) is not tuple or not values:
        raise ValueError(f"{label} must be a nonempty immutable tuple")
    if len(values) > MAX_STATISTICAL_OBSERVATIONS:
        raise ValueError(f"{label} exceeds the bounded observation budget")
    if any(type(value) not in {int, float} or not math.isfinite(value) for value in values):
        raise ValueError(f"{label} must contain finite real numbers")


def _candidate_grid(candidates: tuple[float, ...]) -> None:
    _finite_vector(candidates, "candidate fractions")
    if candidates[0] != 0 or any(value < 0 for value in candidates):
        raise ValueError("candidate fractions must start at zero and remain nonnegative")
    if tuple(sorted(set(candidates))) != candidates:
        raise ValueError("candidate fractions must be strictly increasing")


def _expected_log(returns: tuple[float, ...], fraction: float) -> float | None:
    terms: list[float] = []
    for outcome in returns:
        factor = 1.0 + fraction * outcome
        if not math.isfinite(factor) or factor <= 0:
            return None
        value = math.log(factor)
        if not math.isfinite(value):
            return None
        terms.append(value)
    return math.fsum(terms) / len(terms)


def kelly_reference(returns: tuple[float, ...], candidates: tuple[float, ...]) -> KellyReference:
    """Maximize sample mean log(1 + fR) on an explicit, bounded candidate grid."""
    _finite_vector(returns, "returns")
    _candidate_grid(candidates)
    if len(returns) * len(candidates) > MAX_KELLY_EVALUATIONS:
        raise ValueError("Kelly candidate grid exceeds the bounded evaluation budget")
    valid: list[tuple[float, float]] = []
    rejected: list[float] = []
    for candidate in candidates:
        growth = _expected_log(returns, candidate)
        if growth is None:
            rejected.append(candidate)
        else:
            valid.append((candidate, growth))
    if not valid:
        raise ArithmeticError("the required zero-fraction candidate must remain valid")
    fraction, growth = max(valid, key=lambda pair: (pair[1], -pair[0]))
    state = (
        KellyState.POSITIVE_REFERENCE
        if fraction > 0 and growth > 0
        else KellyState.RUIN_CAUSING_CANDIDATES
        if rejected and len(rejected) == len(candidates) - 1
        else KellyState.ZERO_OR_NEGATIVE_EDGE
    )
    return KellyReference(fraction, growth, state, tuple(rejected))


@dataclass(frozen=True, slots=True)
class FractionalKellyReference:
    fraction: float
    multiplier_c: float
    calibration_state: Literal["NOT_YET_CALIBRATED"] = field(
        default="NOT_YET_CALIBRATED", init=False
    )
    scenario_only: Literal[True] = field(default=True, init=False)
    advisory_only: Literal[True] = field(default=True, init=False)


def fractional_kelly_reference(kelly: KellyReference, c: float) -> FractionalKellyReference:
    if type(kelly) is not KellyReference or type(c) not in {int, float} or not math.isfinite(c):
        raise ValueError("fractional Kelly requires a typed reference and finite explicit c")
    if not 0 <= c <= 1:
        raise ValueError("fractional Kelly c must lie within [0, 1]")
    return FractionalKellyReference(c * kelly.fraction, float(c))


@dataclass(frozen=True, slots=True)
class RobustKellyReference:
    fraction: float
    worst_case_expected_log_growth: float
    state: Literal["ROBUST_SIZING_UNCALIBRATED"] = field(
        default="ROBUST_SIZING_UNCALIBRATED", init=False
    )
    scenario_only: Literal[True] = field(default=True, init=False)
    advisory_only: Literal[True] = field(default=True, init=False)


def robust_kelly_reference(
    uncertainty_set: tuple[tuple[float, ...], ...], candidates: tuple[float, ...]
) -> RobustKellyReference:
    """Maximize worst expected log growth over an explicit small stress set."""
    _candidate_grid(candidates)
    if type(uncertainty_set) is not tuple or not uncertainty_set:
        raise ValueError("robust sizing requires an explicit nonempty uncertainty set")
    if any(type(distribution) is not tuple for distribution in uncertainty_set):
        raise ValueError("each uncertainty distribution must be an immutable tuple")
    for distribution in uncertainty_set:
        _finite_vector(distribution, "uncertainty distribution")
    if (
        len(candidates) * sum(len(distribution) for distribution in uncertainty_set)
        > MAX_KELLY_EVALUATIONS
    ):
        raise ValueError("robust candidate grid exceeds the bounded evaluation budget")
    scored: list[tuple[float, float]] = []
    for candidate in candidates:
        results = [_expected_log(distribution, candidate) for distribution in uncertainty_set]
        if any(result is None for result in results):
            continue
        scored.append((candidate, min(value for value in results if value is not None)))
    fraction, worst = max(scored, key=lambda pair: (pair[1], -pair[0]))
    return RobustKellyReference(fraction, worst)


@dataclass(frozen=True, slots=True)
class FractionInput:
    name: str
    value: Decimal | None
    source: str | None
    evidence_status: str
    applicable: bool | None
    calibrated: bool | None

    def __post_init__(self) -> None:
        if type(self.name) is not str or not self.name.strip():
            raise ValueError("fraction input requires a name")
        if self.value is not None and (
            type(self.value) is not Decimal
            or not self.value.is_finite()
            or not 0 <= self.value <= 1
        ):
            raise ValueError("fraction input values must be finite Decimals within [0, 1]")
        if self.source is not None and (type(self.source) is not str or not self.source.strip()):
            raise ValueError("fraction input source must be nonempty when present")
        if type(self.evidence_status) is not str or not self.evidence_status.strip():
            raise ValueError("fraction input requires an explicit evidence status")
        if self.applicable is not None and type(self.applicable) is not bool:
            raise ValueError("fraction input applicability must be explicitly boolean")
        if self.calibrated is not None and type(self.calibrated) is not bool:
            raise ValueError("fraction input calibration state must be explicitly boolean")


CEILING_INPUTS = (
    "f_robust",
    "f_tier",
    "f_strategy",
    "f_portfolio",
    "f_liquidity",
    "f_margin",
)
MULTIPLIER_INPUTS = (
    "m_evidence",
    "m_uncertainty",
    "m_drawdown",
    "m_execution",
)
REQUIRED_FRACTION_INPUTS = CEILING_INPUTS + MULTIPLIER_INPUTS


@dataclass(frozen=True, slots=True, init=False, eq=False, weakref_slot=True)
class FinalFractionResult(_IssuedResearchValue):
    state: FinalFractionState
    value: Decimal | None
    missing_inputs: tuple[str, ...]
    inputs: tuple[FractionInput, ...]
    scenario_only: bool
    evidence_state: FractionEvidenceState
    _factory_snapshot_digest: str = field(init=False, repr=False, compare=False)

    @property
    def production_eligible(self) -> Literal[False]:
        return False

    @property
    def identity(self) -> str:
        _require_final_fraction(self)
        return canonical_snapshot_digest(_final_fraction_snapshot(self))


def _fraction_input_snapshot(value: FractionInput) -> tuple[object, ...]:
    if type(value) is not FractionInput:
        raise TypeError("final fraction contains a noncanonical FractionInput")
    return (
        "fraction-input/v1",
        value.name,
        value.value,
        value.source,
        value.evidence_status,
        value.applicable,
        value.calibrated,
    )


def _final_fraction_snapshot(value: FinalFractionResult) -> tuple[object, ...]:
    if (
        type(value) is not FinalFractionResult
        or type(value.state) is not FinalFractionState
        or type(value.evidence_state) is not FractionEvidenceState
        or type(value.inputs) is not tuple
    ):
        raise TypeError("final fraction contains a noncanonical domain value")
    return (
        "final-fraction/v1",
        value.state.value,
        value.value,
        value.missing_inputs,
        tuple(_fraction_input_snapshot(item) for item in value.inputs),
        value.scenario_only,
        value.evidence_state.value,
    )


_mint_final_fraction, _require_final_fraction = make_explicit_contract_factory(
    FinalFractionResult,
    "final fraction",
    ("state", "value", "missing_inputs", "inputs", "scenario_only", "evidence_state"),
    "_factory_snapshot_digest",
    _final_fraction_snapshot,
)


def compose_final_fraction(
    inputs: tuple[FractionInput, ...], *, synthetic_scenario: bool = False
) -> FinalFractionResult:
    if type(inputs) is not tuple or type(synthetic_scenario) is not bool:
        raise ValueError("final fraction inputs and scenario flag must be exact immutable values")
    by_name = {item.name: item for item in inputs if type(item) is FractionInput}
    if len(by_name) != len(inputs) or set(by_name) - set(REQUIRED_FRACTION_INPUTS):
        raise ValueError("final fraction contract rejects duplicate or unknown inputs")
    missing = tuple(
        name
        for name in REQUIRED_FRACTION_INPUTS
        if name not in by_name
        or (
            by_name[name].value is None
            or by_name[name].source is None
            or not by_name[name].evidence_status.strip()
            or by_name[name].applicable is None
        )
    )
    if not synthetic_scenario:
        untrusted = tuple(name for name in REQUIRED_FRACTION_INPUTS if name in by_name)
        return _mint_final_fraction(
            {
                "state": FinalFractionState.FINAL_RISK_FRACTION_INCOMPLETE,
                "value": None,
                "missing_inputs": tuple(
                    dict.fromkeys(
                        missing + untrusted + ("VERIFIED_CALIBRATION_EVIDENCE_UNAVAILABLE",)
                    )
                ),
                "inputs": inputs,
                "scenario_only": False,
                "evidence_state": FractionEvidenceState.UNCALIBRATED_RESEARCH,
            }
        )
    if missing:
        return _mint_final_fraction(
            {
                "state": FinalFractionState.FINAL_RISK_FRACTION_INCOMPLETE,
                "value": None,
                "missing_inputs": missing,
                "inputs": inputs,
                "scenario_only": True,
                "evidence_state": FractionEvidenceState.SYNTHETIC_REFERENCE,
            }
        )
    ceilings = [by_name[name].value for name in CEILING_INPUTS if by_name[name].applicable is True]
    multipliers = [
        by_name[name].value for name in MULTIPLIER_INPUTS if by_name[name].applicable is True
    ]
    if not ceilings:
        return _mint_final_fraction(
            {
                "state": FinalFractionState.FINAL_RISK_FRACTION_INCOMPLETE,
                "value": None,
                "missing_inputs": ("at_least_one_applicable_ceiling_required",),
                "inputs": inputs,
                "scenario_only": True,
                "evidence_state": FractionEvidenceState.SYNTHETIC_REFERENCE,
            }
        )
    if any(value is None for value in ceilings + multipliers):
        raise ArithmeticError("complete fraction inputs must carry every value")
    value = _decimal_from_fraction(
        Fraction(min(value for value in ceilings if value is not None))
        * math.prod(Fraction(multiplier) for multiplier in multipliers if multiplier is not None)
    )
    return _mint_final_fraction(
        {
            "state": FinalFractionState.SYNTHETIC_SIZING_REFERENCE,
            "value": value,
            "missing_inputs": (),
            "inputs": inputs,
            "scenario_only": True,
            "evidence_state": FractionEvidenceState.SYNTHETIC_REFERENCE,
        }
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


def drawdown_series(equity: tuple[float, ...]) -> tuple[float, ...]:
    """Compute high-water drawdown on one explicitly selected equity series."""
    _finite_vector(equity, "equity path")
    if equity[0] <= 0 or any(value < 0 for value in equity):
        raise ValueError("equity must start positive and remain nonnegative")
    high_water = equity[0]
    result: list[float] = []
    for value in equity:
        high_water = max(high_water, value)
        result.append(1.0 - value / high_water)
    return tuple(result)


@dataclass(frozen=True, slots=True)
class DrawdownGovernorResult:
    multiplier: float
    state: Literal["UNCALIBRATED_DRAWDOWN_POLICY"] = field(
        default="UNCALIBRATED_DRAWDOWN_POLICY", init=False
    )
    scenario_only: Literal[True] = field(default=True, init=False)
    production_eligible: Literal[False] = field(default=False, init=False)

    def __post_init__(self) -> None:
        if type(self.multiplier) not in {float, int} or not math.isfinite(self.multiplier):
            raise ValueError("drawdown multiplier must be finite")
        if not 0 <= self.multiplier <= 1:
            raise ValueError("drawdown multiplier must be within [0, 1]")


def drawdown_governor(
    drawdown: float,
    schedule: tuple[tuple[float, float], ...],
    *,
    strategy_healthy: bool,
    model_healthy: bool,
    execution_healthy: bool,
) -> DrawdownGovernorResult:
    if type(drawdown) not in {float, int} or not math.isfinite(drawdown) or not 0 <= drawdown <= 1:
        raise ValueError("drawdown must be finite and within [0, 1]")
    if any(
        type(value) is not bool for value in (strategy_healthy, model_healthy, execution_healthy)
    ):
        raise ValueError("governor health inputs must be explicit booleans")
    if type(schedule) is not tuple or not schedule:
        raise ValueError("synthetic drawdown schedule must explicitly begin at drawdown zero")
    if len(schedule) > 1_000:
        raise ValueError("drawdown schedule exceeds the bounded policy size")
    if (
        any(
            type(item) is not tuple
            or len(item) != 2
            or any(type(value) not in {float, int} for value in item)
            for item in schedule
        )
        or schedule[0][0] != 0
    ):
        raise ValueError("drawdown schedule entries must be numeric threshold/multiplier pairs")
    previous_threshold = -1.0
    previous_multiplier = 1.0
    for threshold, multiplier in schedule:
        if (
            type(threshold) not in {float, int}
            or type(multiplier) not in {float, int}
            or not math.isfinite(threshold)
            or not math.isfinite(multiplier)
            or not 0 <= threshold <= 1
            or not 0 <= multiplier <= 1
            or threshold <= previous_threshold
            or multiplier > previous_multiplier
        ):
            raise ValueError("drawdown multipliers must be bounded and non-increasing by threshold")
        previous_threshold, previous_multiplier = float(threshold), float(multiplier)
    if not strategy_healthy or not model_healthy or not execution_healthy:
        return DrawdownGovernorResult(0.0)
    eligible = [float(multiplier) for threshold, multiplier in schedule if drawdown >= threshold]
    return DrawdownGovernorResult(eligible[-1])


@dataclass(frozen=True, slots=True)
class TailRiskResult:
    currency: Currency
    alpha: float
    var: float
    cvar: float
    tail_observation_mass: float
    estimator: Literal["EMPIRICAL_INVERSE_CDF_VAR_FRACTIONAL_TAIL_MEAN"] = field(
        default="EMPIRICAL_INVERSE_CDF_VAR_FRACTIONAL_TAIL_MEAN", init=False
    )


def empirical_var_cvar(
    losses: tuple[float, ...], alpha: float, *, currency: Currency
) -> TailRiskResult:
    """Inverse-empirical-CDF VaR and fractional upper-tail mean for loss-positive data."""
    _finite_vector(losses, "loss samples")
    if type(alpha) not in {int, float} or not math.isfinite(alpha) or not 0 < alpha < 1:
        raise ValueError("alpha must be explicit and within (0, 1)")
    if type(currency) is not Currency:
        raise ValueError("VaR and CVaR samples require an explicit currency")
    ordered = sorted(float(value) for value in losses)
    index = math.ceil(float(alpha) * len(ordered)) - 1
    var = ordered[index]
    tail_mass = (1.0 - float(alpha)) * len(ordered)
    remaining = tail_mass
    weighted_tail: list[tuple[float, float]] = []
    for loss in reversed(ordered):
        weight = min(1.0, remaining)
        if weight <= 0:
            break
        weighted_tail.append((loss, weight))
        remaining -= weight
    if tail_mass <= 0:
        raise ArithmeticError("explicit alpha produced an empty empirical tail")
    scale = max(abs(loss) for loss, _ in weighted_tail)
    tail_mean = (
        0.0
        if scale == 0
        else math.fsum((loss / scale) * weight for loss, weight in weighted_tail)
        / tail_mass
        * scale
    )
    return TailRiskResult(currency, float(alpha), var, tail_mean, tail_mass)


def kelly_reference_identity(value: object) -> str:
    if (
        type(value) is not KellyReference
        or type(value.state) is not KellyState
        or type(value.rejected_fractions) is not tuple
    ):
        raise TypeError("Kelly reference must use its exact domain contract")
    numbers = (value.fraction, value.expected_log_growth, *value.rejected_fractions)
    if any(type(item) not in {int, float} or not math.isfinite(item) for item in numbers):
        raise TypeError("Kelly reference contains nonfinite numeric content")
    return canonical_snapshot_digest(
        (
            "kelly-reference/v1",
            value.fraction,
            value.expected_log_growth,
            value.state.value,
            value.rejected_fractions,
            value.advisory_only,
        )
    )


def fractional_kelly_reference_identity(value: object) -> str:
    if type(value) is not FractionalKellyReference:
        raise TypeError("fractional Kelly reference must use its exact domain contract")
    if (
        type(value.fraction) not in {int, float}
        or type(value.multiplier_c) not in {int, float}
        or not math.isfinite(value.fraction)
        or not math.isfinite(value.multiplier_c)
        or value.calibration_state != "NOT_YET_CALIBRATED"
        or value.scenario_only is not True
        or value.advisory_only is not True
    ):
        raise TypeError("fractional Kelly reference contains invalid scenario content")
    return canonical_snapshot_digest(
        (
            "fractional-kelly-reference/v1",
            value.fraction,
            value.multiplier_c,
            value.calibration_state,
            value.scenario_only,
            value.advisory_only,
        )
    )


def robust_kelly_reference_identity(value: object) -> str:
    if type(value) is not RobustKellyReference:
        raise TypeError("robust sizing reference must use its exact domain contract")
    if (
        type(value.fraction) not in {int, float}
        or type(value.worst_case_expected_log_growth) not in {int, float}
        or not math.isfinite(value.fraction)
        or not math.isfinite(value.worst_case_expected_log_growth)
        or value.state != "ROBUST_SIZING_UNCALIBRATED"
        or value.scenario_only is not True
        or value.advisory_only is not True
    ):
        raise TypeError("robust sizing reference contains invalid scenario content")
    return canonical_snapshot_digest(
        (
            "robust-kelly-reference/v1",
            value.fraction,
            value.worst_case_expected_log_growth,
            value.state,
            value.scenario_only,
            value.advisory_only,
        )
    )


def drawdown_governor_identity(value: object) -> str:
    if type(value) is not DrawdownGovernorResult:
        raise TypeError("drawdown governor result must use its exact domain contract")
    if (
        type(value.multiplier) not in {int, float}
        or not math.isfinite(value.multiplier)
        or not 0 <= value.multiplier <= 1
        or value.state != "UNCALIBRATED_DRAWDOWN_POLICY"
        or value.scenario_only is not True
        or value.production_eligible is not False
    ):
        raise TypeError("drawdown governor result contains invalid scenario content")
    return canonical_snapshot_digest(
        (
            "drawdown-governor/v1",
            value.multiplier,
            value.state,
            value.scenario_only,
            value.production_eligible,
        )
    )


def tail_risk_identity(value: object) -> str:
    if type(value) is not TailRiskResult or type(value.currency) is not Currency:
        raise TypeError("tail-risk result must use its exact domain contract")
    numbers = (value.alpha, value.var, value.cvar, value.tail_observation_mass)
    if (
        any(type(item) not in {int, float} or not math.isfinite(item) for item in numbers)
        or not 0 < value.alpha < 1
        or value.tail_observation_mass <= 0
        or value.estimator != "EMPIRICAL_INVERSE_CDF_VAR_FRACTIONAL_TAIL_MEAN"
    ):
        raise TypeError("tail-risk result contains invalid estimator content")
    return canonical_snapshot_digest(
        (
            "tail-risk-result/v1",
            value.currency.value,
            value.alpha,
            value.var,
            value.cvar,
            value.tail_observation_mass,
            value.estimator,
        )
    )
