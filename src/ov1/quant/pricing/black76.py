from __future__ import annotations

from dataclasses import dataclass
from math import erf, exp, log, pi, sqrt
from typing import Literal

OptionType = Literal["call", "put"]


def _cdf(x: float) -> float:
    return 0.5 * (1.0 + erf(x / sqrt(2.0)))


def _pdf(x: float) -> float:
    return exp(-0.5 * x * x) / sqrt(2.0 * pi)


def _validate(forward: float, strike: float, tau: float, vol: float) -> None:
    if forward <= 0.0:
        raise ValueError("forward must be > 0")
    if strike <= 0.0:
        raise ValueError("strike must be > 0")
    if tau <= 0.0:
        raise ValueError("tau must be > 0")
    if vol <= 0.0:
        raise ValueError("vol must be > 0")


def d1_d2(forward: float, strike: float, tau: float, vol: float) -> tuple[float, float]:
    _validate(forward, strike, tau, vol)
    root_t = sqrt(tau)
    d1 = (log(forward / strike) + 0.5 * vol * vol * tau) / (vol * root_t)
    return d1, d1 - vol * root_t


def price(
    option_type: OptionType,
    forward: float,
    strike: float,
    tau: float,
    vol: float,
    rate: float = 0.0,
) -> float:
    d1, d2 = d1_d2(forward, strike, tau, vol)
    disc = exp(-rate * tau)
    if option_type == "call":
        return disc * (forward * _cdf(d1) - strike * _cdf(d2))
    if option_type == "put":
        return disc * (strike * _cdf(-d2) - forward * _cdf(-d1))
    raise ValueError("option_type must be 'call' or 'put'")


def forward_delta(
    option_type: OptionType,
    forward: float,
    strike: float,
    tau: float,
    vol: float,
    rate: float = 0.0,
) -> float:
    d1, _ = d1_d2(forward, strike, tau, vol)
    disc = exp(-rate * tau)
    if option_type == "call":
        return disc * _cdf(d1)
    if option_type == "put":
        return -disc * _cdf(-d1)
    raise ValueError("option_type must be 'call' or 'put'")


def forward_gamma(
    forward: float, strike: float, tau: float, vol: float, rate: float = 0.0
) -> float:
    d1, _ = d1_d2(forward, strike, tau, vol)
    return exp(-rate * tau) * _pdf(d1) / (forward * vol * sqrt(tau))


def vega(forward: float, strike: float, tau: float, vol: float, rate: float = 0.0) -> float:
    d1, _ = d1_d2(forward, strike, tau, vol)
    return exp(-rate * tau) * forward * _pdf(d1) * sqrt(tau)


def parity_error(
    call: float, put: float, forward: float, strike: float, tau: float, rate: float = 0.0
) -> float:
    return call - put - exp(-rate * tau) * (forward - strike)


@dataclass(frozen=True)
class Greeks:
    delta: float
    gamma: float
    vega: float


def greeks(
    option_type: OptionType,
    forward: float,
    strike: float,
    tau: float,
    vol: float,
    rate: float = 0.0,
) -> Greeks:
    return Greeks(
        delta=forward_delta(option_type, forward, strike, tau, vol, rate),
        gamma=forward_gamma(forward, strike, tau, vol, rate),
        vega=vega(forward, strike, tau, vol, rate),
    )
