from __future__ import annotations

from collections.abc import Sequence
from math import log, sqrt


def log_returns(prices: Sequence[float]) -> list[float]:
    if len(prices) < 2:
        return []
    out: list[float] = []
    for a, b in zip(prices, prices[1:], strict=False):
        if a <= 0 or b <= 0:
            raise ValueError("prices must be positive")
        out.append(log(b / a))
    return out


def realized_variance(returns: Sequence[float]) -> float:
    return sum(r * r for r in returns)


def annualized_realized_vol(returns: Sequence[float], periods_per_year: float) -> float:
    if periods_per_year <= 0:
        raise ValueError("periods_per_year must be positive")
    return sqrt(periods_per_year * realized_variance(returns))
