"""Pure terminal option payoffs and explicitly non-executable P* summaries."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from math import isfinite, sqrt
from typing import Literal

from ov1.quant.contracts import QUANT_TOLERANCES, CausalDataIdentity
from ov1.quant.forecasting.physical import (
    PhysicalDistribution,
    require_authoritative_physical_distribution,
)

OptionType = Literal["call", "put"]
PAYOFF_MODEL_ID: Literal["ov1.payoff.terminal_options.v1"] = "ov1.payoff.terminal_options.v1"


class PayoffFailureCode(StrEnum):
    PAYOFF_DOMAIN_ERROR = "PAYOFF_DOMAIN_ERROR"


class PayoffDomainError(ValueError):
    code = PayoffFailureCode.PAYOFF_DOMAIN_ERROR


@dataclass(frozen=True, slots=True)
class OptionLeg:
    option_type: OptionType
    strike: float
    signed_contracts: float
    contract_size_btc: float
    expiry_utc: datetime
    quantity_unit: Literal["CONTRACTS"] = "CONTRACTS"
    contract_size_unit: Literal["BTC_PER_CONTRACT"] = "BTC_PER_CONTRACT"
    settlement_unit: Literal["USDC"] = "USDC"

    def __post_init__(self) -> None:
        if self.option_type not in ("call", "put"):
            raise PayoffDomainError("option_type must be 'call' or 'put'")
        if not isfinite(self.strike) or self.strike <= 0.0:
            raise PayoffDomainError("strike must be finite and positive")
        if not isfinite(self.signed_contracts) or self.signed_contracts == 0.0:
            raise PayoffDomainError("signed_contracts must be finite and nonzero")
        if not isfinite(self.contract_size_btc) or self.contract_size_btc <= 0.0:
            raise PayoffDomainError("contract_size_btc must be finite and positive")
        _require_utc(self.expiry_utc)


@dataclass(frozen=True, slots=True)
class TerminalPortfolio:
    legs: tuple[OptionLeg, ...]
    expiry_utc: datetime
    terminal_cash_adjustment_usdc: float
    cash_unit: Literal["USDC"] = "USDC"
    model_id: Literal["ov1.payoff.terminal_options.v1"] = PAYOFF_MODEL_ID

    def __post_init__(self) -> None:
        _require_utc(self.expiry_utc)
        if not self.legs:
            raise PayoffDomainError("terminal portfolio must contain at least one leg")
        if any(leg.expiry_utc != self.expiry_utc for leg in self.legs):
            raise PayoffDomainError("all option legs must share the portfolio expiry")
        if not isfinite(self.terminal_cash_adjustment_usdc):
            raise PayoffDomainError("terminal cash adjustment must be finite")


def _require_utc(value: datetime) -> None:
    offset = value.utcoffset()
    if value.tzinfo is None or offset is None or offset.total_seconds() != 0:
        raise PayoffDomainError("expiry must be UTC-aware")


def option_payoff(option_type: OptionType, terminal_index: float, strike: float) -> float:
    if option_type not in ("call", "put"):
        raise PayoffDomainError("option_type must be 'call' or 'put'")
    if not isfinite(terminal_index) or terminal_index < 0.0:
        raise PayoffDomainError("terminal index must be finite and nonnegative")
    if not isfinite(strike) or strike <= 0.0:
        raise PayoffDomainError("strike must be finite and positive")
    if option_type == "call":
        return max(terminal_index - strike, 0.0)
    return max(strike - terminal_index, 0.0)


def straddle_payoff(terminal_index: float, strike: float) -> float:
    return option_payoff("call", terminal_index, strike) + option_payoff(
        "put", terminal_index, strike
    )


def strangle_payoff(terminal_index: float, put_strike: float, call_strike: float) -> float:
    if put_strike >= call_strike:
        raise PayoffDomainError("put_strike must be below call_strike")
    return option_payoff("put", terminal_index, put_strike) + option_payoff(
        "call", terminal_index, call_strike
    )


def terminal_payoff(portfolio: TerminalPortfolio, terminal_index: float) -> float:
    if not isfinite(terminal_index) or terminal_index < 0.0:
        raise PayoffDomainError("terminal index must be finite and nonnegative")
    leg_value = sum(
        leg.signed_contracts
        * leg.contract_size_btc
        * option_payoff(leg.option_type, terminal_index, leg.strike)
        for leg in portfolio.legs
    )
    result = leg_value + portfolio.terminal_cash_adjustment_usdc
    if not isfinite(result):
        raise PayoffDomainError("terminal payoff exceeds finite arithmetic")
    return result


@dataclass(frozen=True, slots=True)
class PhysicalPayoffSummary:
    expected_terminal_payoff_usdc: float
    variance_terminal_payoff_usdc_squared: float
    weighted_std_terminal_payoff_usdc: float
    standard_error_expected_payoff_usdc: float
    probability_of_negative_terminal_payoff: float
    q05_terminal_payoff_usdc: float
    q50_terminal_payoff_usdc: float
    q95_terminal_payoff_usdc: float
    expected_shortfall_05_terminal_payoff_usdc: float
    expected_shortfall_95_terminal_payoff_usdc: float
    data_identity: CausalDataIdentity
    training_cutoff_utc: datetime
    horizon_seconds: int
    scenario_count: int
    valuation_method: str = "DETERMINISTIC_EMPIRICAL_SCENARIO_ENUMERATION"
    model_id: Literal["ov1.payoff.terminal_options.v1"] = PAYOFF_MODEL_ID
    result_label: Literal["THEORETICAL_TERMINAL_PAYOFF"] = "THEORETICAL_TERMINAL_PAYOFF"
    execution_validated: Literal[False] = False


def summarize_terminal_payoff_under_physical(
    portfolio: TerminalPortfolio, distribution: PhysicalDistribution
) -> PhysicalPayoffSummary:
    if type(distribution) is not PhysicalDistribution:
        raise TypeError("payoff summaries require a PhysicalDistribution P* object")
    require_authoritative_physical_distribution(distribution)
    expected_expiry = distribution.training_cutoff_utc + timedelta(
        seconds=distribution.horizon_seconds
    )
    if (
        abs((portfolio.expiry_utc - expected_expiry).total_seconds())
        > QUANT_TOLERANCES.physical_alignment_tolerance_seconds
    ):
        raise PayoffDomainError("portfolio expiry must match the P* forecast horizon")
    scenarios = distribution.terminal_prices
    weights = distribution.probabilities
    if len(scenarios) != len(weights) or not scenarios:
        raise PayoffDomainError("physical scenario prices and probabilities are inconsistent")
    if (
        any(not isfinite(weight) or weight < 0.0 for weight in weights)
        or abs(sum(weights) - 1.0) > QUANT_TOLERANCES.probability_absolute
        or any(not isfinite(price) or price <= 0.0 for price in scenarios)
    ):
        raise PayoffDomainError(
            "physical scenario probabilities must be nonnegative and normalized"
        )
    payoffs = tuple(terminal_payoff(portfolio, price) for price in scenarios)
    expected = sum(value * weight for value, weight in zip(payoffs, weights, strict=True))
    variance = sum(
        weight * (value - expected) ** 2 for value, weight in zip(payoffs, weights, strict=True)
    )
    if not isfinite(expected) or not isfinite(variance):
        raise PayoffDomainError("physical payoff summary exceeds finite arithmetic")
    effective_sample_size = 1.0 / sum(weight * weight for weight in weights)
    standard_error = sqrt(variance) / sqrt(effective_sample_size)
    ordered = sorted(zip(payoffs, weights, strict=True), key=lambda item: item[0])
    q05 = _weighted_quantile(ordered, 0.05)
    q50 = _weighted_quantile(ordered, 0.50)
    q95 = _weighted_quantile(ordered, 0.95)
    lower = [(value, weight) for value, weight in ordered if value <= q05]
    upper = [(value, weight) for value, weight in ordered if value >= q95]
    return PhysicalPayoffSummary(
        expected_terminal_payoff_usdc=expected,
        variance_terminal_payoff_usdc_squared=variance,
        weighted_std_terminal_payoff_usdc=sqrt(variance),
        standard_error_expected_payoff_usdc=standard_error,
        probability_of_negative_terminal_payoff=sum(
            weight for value, weight in zip(payoffs, weights, strict=True) if value < 0.0
        ),
        q05_terminal_payoff_usdc=q05,
        q50_terminal_payoff_usdc=q50,
        q95_terminal_payoff_usdc=q95,
        expected_shortfall_05_terminal_payoff_usdc=_weighted_mean(lower),
        expected_shortfall_95_terminal_payoff_usdc=_weighted_mean(upper),
        data_identity=distribution.data_identity,
        training_cutoff_utc=distribution.training_cutoff_utc,
        horizon_seconds=distribution.horizon_seconds,
        scenario_count=len(scenarios),
    )


def _weighted_quantile(values: list[tuple[float, float]], probability: float) -> float:
    cumulative = 0.0
    for value, weight in values:
        cumulative += weight
        if cumulative + QUANT_TOLERANCES.probability_absolute >= probability:
            return value
    return values[-1][0]


def _weighted_mean(values: list[tuple[float, float]]) -> float:
    total_weight = sum(weight for _, weight in values)
    if total_weight <= 0.0:
        raise PayoffDomainError("tail probability must have positive mass")
    return sum(value * weight for value, weight in values) / total_weight
