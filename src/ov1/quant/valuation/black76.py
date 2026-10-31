"""Black-76 benchmark pricing for synthetic BTC call research.

Prices and Greeks are analytical scenario values, not exchange marks or fills.
The returned Decimal values are rounded representations of float-based normal
CDF calculations; paper cash and journal arithmetic remain exact Decimal.
"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation, ROUND_HALF_EVEN, localcontext
from math import erf, exp, isfinite, log, pi, sqrt


_RESULT_QUANTUM = Decimal("0.00000001")


@dataclass(frozen=True, slots=True)
class Black76CallMetrics:
    call_price_usdc_per_btc: Decimal
    forward_delta: Decimal
    gamma_per_forward: Decimal
    vega_per_absolute_volatility: Decimal


def _finite_decimal(value: Decimal, name: str, *, positive: bool = False) -> float:
    if type(value) is not Decimal or not value.is_finite():
        raise ValueError(f"{name} must be an exact finite Decimal")
    if positive and value <= 0:
        raise ValueError(f"{name} must be positive")
    converted = float(value)
    if not isfinite(converted):
        raise ValueError(f"{name} is outside the pricing model numeric range")
    return converted


def _result_decimal(value: float) -> Decimal:
    if not isfinite(value):
        raise ValueError("Black-76 produced a non-finite result")
    try:
        with localcontext() as context:
            context.prec = 50
            context.rounding = ROUND_HALF_EVEN
            return Decimal(str(value)).quantize(_RESULT_QUANTUM)
    except (InvalidOperation, ValueError) as exc:
        raise ValueError("Black-76 result is outside the supported Decimal range") from exc


def _raw_call(
    forward: float, strike: float, volatility: float, tau: float, rate: float
) -> tuple[float, float, float, float]:
    sigma_root_tau = volatility * sqrt(tau)
    d1 = (log(forward / strike) + (rate + 0.5 * volatility**2) * tau) / sigma_root_tau
    d2 = d1 - sigma_root_tau
    discount = exp(-rate * tau)
    cdf_d1 = 0.5 * (1.0 + erf(d1 / sqrt(2.0)))
    cdf_d2 = 0.5 * (1.0 + erf(d2 / sqrt(2.0)))
    density_d1 = exp(-0.5 * d1 * d1) / sqrt(2.0 * pi)
    price = max(0.0, discount * (forward * cdf_d1 - strike * cdf_d2))
    delta = discount * cdf_d1
    gamma = discount * density_d1 / (forward * sigma_root_tau)
    vega = discount * forward * density_d1 * sqrt(tau)
    return price, delta, gamma, vega


def black76_call_metrics(
    *,
    forward_usdc_per_btc: Decimal,
    strike_usdc_per_btc: Decimal,
    annualized_volatility: Decimal,
    time_to_expiry_years: Decimal,
    continuously_compounded_rate: Decimal = Decimal("0"),
) -> Black76CallMetrics:
    """Return a synthetic Black-76 call benchmark and forward Greeks.

    Vega is price change per 1.00 absolute volatility change. Time is measured
    in years; crypto examples use an explicit 365-day year.
    """
    forward = _finite_decimal(forward_usdc_per_btc, "forward_usdc_per_btc", positive=True)
    strike = _finite_decimal(strike_usdc_per_btc, "strike_usdc_per_btc", positive=True)
    volatility = _finite_decimal(annualized_volatility, "annualized_volatility", positive=True)
    tau = _finite_decimal(time_to_expiry_years, "time_to_expiry_years", positive=True)
    rate = _finite_decimal(continuously_compounded_rate, "continuously_compounded_rate")
    price, delta, gamma, vega = _raw_call(forward, strike, volatility, tau, rate)
    return Black76CallMetrics(
        call_price_usdc_per_btc=_result_decimal(price),
        forward_delta=_result_decimal(delta),
        gamma_per_forward=_result_decimal(gamma),
        vega_per_absolute_volatility=_result_decimal(vega),
    )


def black76_call_strike_for_delta(
    *,
    forward_usdc_per_btc: Decimal,
    target_forward_delta: Decimal,
    annualized_volatility: Decimal,
    time_to_expiry_years: Decimal,
    continuously_compounded_rate: Decimal = Decimal("0"),
) -> Decimal:
    """Choose a synthetic strike by target Black-76 forward delta using bisection."""
    forward = _finite_decimal(forward_usdc_per_btc, "forward_usdc_per_btc", positive=True)
    target_delta = _finite_decimal(target_forward_delta, "target_forward_delta", positive=True)
    volatility = _finite_decimal(annualized_volatility, "annualized_volatility", positive=True)
    tau = _finite_decimal(time_to_expiry_years, "time_to_expiry_years", positive=True)
    rate = _finite_decimal(continuously_compounded_rate, "continuously_compounded_rate")
    discount = exp(-rate * tau)
    if target_delta >= discount:
        raise ValueError("target call delta must be below the discounted maximum delta")

    low = forward * 1e-8
    high = forward * 1e8
    for _ in range(100):
        strike = (low + high) / 2.0
        _, delta, _, _ = _raw_call(forward, strike, volatility, tau, rate)
        if delta > target_delta:
            low = strike
        else:
            high = strike
    return _result_decimal((low + high) / 2.0)