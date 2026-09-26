from __future__ import annotations

from typing import Literal


def option_payoff(option_type: Literal["call", "put"], spot: float, strike: float) -> float:
    if option_type == "call":
        return max(spot - strike, 0.0)
    if option_type == "put":
        return max(strike - spot, 0.0)
    raise ValueError("option_type must be 'call' or 'put'")


def straddle_payoff(spot: float, strike: float, debit: float = 0.0) -> float:
    return option_payoff("call", spot, strike) + option_payoff("put", spot, strike) - debit


def strangle_payoff(
    spot: float, put_strike: float, call_strike: float, debit: float = 0.0
) -> float:
    if put_strike >= call_strike:
        raise ValueError("put_strike must be below call_strike")
    return option_payoff("put", spot, put_strike) + option_payoff("call", spot, call_strike) - debit
