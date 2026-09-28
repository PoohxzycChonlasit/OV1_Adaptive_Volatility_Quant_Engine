"""Bounded Black-76 implied-volatility inversion with typed failure results."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from math import isfinite
from typing import Literal

from ov1.quant.contracts import QUANT_TOLERANCES
from ov1.quant.pricing.black76 import BLACK76_MODEL_ID, Black76Inputs, price


class IVFailureCode(StrEnum):
    INVALID_INPUT = "INVALID_INPUT"
    TENOR_TOO_SMALL = "TENOR_TOO_SMALL"
    PRICE_BELOW_INTRINSIC = "PRICE_BELOW_INTRINSIC"
    PRICE_ABOVE_UPPER_BOUND = "PRICE_ABOVE_UPPER_BOUND"
    NO_FINITE_VOL_AT_UPPER_BOUND = "NO_FINITE_VOL_AT_UPPER_BOUND"
    LOW_VEGA = "LOW_VEGA"
    NO_BRACKET = "NO_BRACKET"
    NO_CONVERGENCE = "NO_CONVERGENCE"


@dataclass(frozen=True, slots=True)
class IVSolverConfiguration:
    lower_vol_bound: float
    upper_vol_bound: float
    price_tolerance: float
    max_iterations: int
    solver_id: str = "ov1.iv.bisection.v1"


@dataclass(frozen=True, slots=True)
class IVResult:
    vol: float | None
    iterations: int
    converged: bool
    failure_code: IVFailureCode | None = None
    price_residual: float | None = None
    boundary: str | None = None
    solver_configuration: IVSolverConfiguration | None = None
    model_id: str = BLACK76_MODEL_ID
    volatility_unit: str = "DECIMAL_ANNUALIZED"
    price_unit: str = "USDC_PER_BTC"


def implied_vol_bisection(
    option_type: Literal["call", "put"],
    market_price: float,
    forward: float,
    strike: float,
    tau_years: float,
    discount_factor: float,
    *,
    low: float = QUANT_TOLERANCES.minimum_iv,
    high: float = QUANT_TOLERANCES.maximum_iv,
    price_tolerance: float = QUANT_TOLERANCES.price_absolute,
    max_iterations: int = QUANT_TOLERANCES.iv_max_iterations,
) -> IVResult:
    """Invert a finite two-sided model price; failures are returned, never hidden."""

    configuration = IVSolverConfiguration(low, high, price_tolerance, max_iterations)
    try:
        if not isfinite(market_price) or market_price < 0.0:
            raise ValueError("market_price must be finite and >= 0")
        Black76Inputs(
            forward=forward,
            strike=strike,
            tau_years=tau_years,
            volatility=0.0,
            discount_factor=discount_factor,
            option_type=option_type,
        )
        if not all(isfinite(value) for value in (low, high, price_tolerance)):
            raise ValueError("solver bounds and tolerance must be finite")
        if low < 0.0 or high <= low or price_tolerance <= 0.0 or max_iterations < 1:
            raise ValueError("solver bounds, tolerance, or iteration limit are invalid")
    except (TypeError, ValueError):
        return _result(configuration, None, 0, False, IVFailureCode.INVALID_INPUT)

    if tau_years <= QUANT_TOLERANCES.minimum_tenor_years:
        return _result(configuration, None, 0, False, IVFailureCode.TENOR_TOO_SMALL)

    intrinsic = discount_factor * (
        max(forward - strike, 0.0) if option_type == "call" else max(strike - forward, 0.0)
    )
    upper_bound = discount_factor * (forward if option_type == "call" else strike)
    if market_price < intrinsic - price_tolerance:
        return _result(configuration, None, 0, False, IVFailureCode.PRICE_BELOW_INTRINSIC)
    if market_price > upper_bound + price_tolerance:
        return _result(configuration, None, 0, False, IVFailureCode.PRICE_ABOVE_UPPER_BOUND)
    if abs(market_price - intrinsic) <= price_tolerance:
        return _result(configuration, 0.0, 0, True, boundary="zero_vol_intrinsic")
    if upper_bound - market_price <= price_tolerance:
        return _result(configuration, None, 0, False, IVFailureCode.NO_FINITE_VOL_AT_UPPER_BOUND)

    try:
        low_price = price(option_type, forward, strike, tau_years, low, discount_factor)
        high_price = price(option_type, forward, strike, tau_years, high, discount_factor)
    except (TypeError, ValueError, OverflowError):
        return _result(configuration, None, 0, False, IVFailureCode.INVALID_INPUT)
    if market_price < low_price - price_tolerance or market_price > high_price + price_tolerance:
        return _result(configuration, None, 0, False, IVFailureCode.NO_BRACKET)

    lo, hi = low, high
    for iteration in range(1, max_iterations + 1):
        midpoint = lo + (hi - lo) / 2.0
        midpoint_price = price(option_type, forward, strike, tau_years, midpoint, discount_factor)
        residual = midpoint_price - market_price
        midpoint_vega = _vega_or_zero(forward, strike, tau_years, midpoint, discount_factor)
        if abs(residual) <= price_tolerance:
            if midpoint_vega <= QUANT_TOLERANCES.minimum_vega:
                return _result(
                    configuration,
                    None,
                    iteration,
                    False,
                    IVFailureCode.LOW_VEGA,
                    price_residual=residual,
                )
            return _result(configuration, midpoint, iteration, True, price_residual=residual)
        if residual > 0.0:
            hi = midpoint
        else:
            lo = midpoint
    final_vol = lo + (hi - lo) / 2.0
    final_residual = (
        price(option_type, forward, strike, tau_years, final_vol, discount_factor) - market_price
    )
    return _result(
        configuration,
        final_vol,
        max_iterations,
        False,
        IVFailureCode.NO_CONVERGENCE,
        price_residual=final_residual,
    )


def _result(
    configuration: IVSolverConfiguration,
    vol: float | None,
    iterations: int,
    converged: bool,
    failure_code: IVFailureCode | None = None,
    *,
    price_residual: float | None = None,
    boundary: str | None = None,
) -> IVResult:
    return IVResult(
        vol=vol,
        iterations=iterations,
        converged=converged,
        failure_code=failure_code,
        price_residual=price_residual,
        boundary=boundary,
        solver_configuration=configuration,
    )


def _vega_or_zero(
    forward: float, strike: float, tau_years: float, volatility: float, discount_factor: float
) -> float:
    from ov1.quant.pricing.black76 import vega

    try:
        return vega(forward, strike, tau_years, volatility, discount_factor)
    except (TypeError, ValueError, OverflowError):
        return 0.0
