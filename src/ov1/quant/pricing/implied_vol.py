from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from ov1.quant.pricing.black76 import price


@dataclass(frozen=True)
class IVResult:
    vol: float
    iterations: int
    converged: bool


def implied_vol_bisection(
    option_type: Literal["call", "put"],
    market_price: float,
    forward: float,
    strike: float,
    tau: float,
    rate: float = 0.0,
    low: float = 1e-6,
    high: float = 8.0,
    tol: float = 1e-10,
    max_iter: int = 200,
) -> IVResult:
    if market_price < 0.0:
        raise ValueError("market_price must be >= 0")
    p_low = price(option_type, forward, strike, tau, low, rate)
    p_high = price(option_type, forward, strike, tau, high, rate)
    if not (p_low - tol <= market_price <= p_high + tol):
        raise ValueError("market price is outside the solver bracket/model bounds")

    lo, hi = low, high
    for i in range(1, max_iter + 1):
        mid = 0.5 * (lo + hi)
        p_mid = price(option_type, forward, strike, tau, mid, rate)
        err = p_mid - market_price
        if abs(err) <= tol:
            return IVResult(mid, i, True)
        if err > 0:
            hi = mid
        else:
            lo = mid
    return IVResult(0.5 * (lo + hi), max_iter, False)
