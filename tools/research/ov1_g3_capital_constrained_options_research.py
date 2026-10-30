"""Theoretical, research-only BTC_USDC option affordability scenarios.

This module does not call an exchange, market-data service, account, wallet, order API, or
paper runtime. Black-76 prices are hypothetical model values; all premium, fee, reserve,
breakeven, and risk-budget ledger arithmetic is performed with Decimal.
"""

from __future__ import annotations

import argparse
import json
import math
from dataclasses import asdict, dataclass
from decimal import Decimal, ROUND_CEILING
from pathlib import Path
from typing import Any, Literal

from scipy.special import log_ndtr

D = Decimal
OptionKind = Literal["call", "put"]

MISSION = "OV1_G3_CAPITAL_CONSTRAINED_OPTIONS_RESEARCH_001"
NAV_USDC = D("100")
RISK_FRACTION = D("0.05")
RISK_BUDGET_USDC = NAV_USDC * RISK_FRACTION
MINIMUM_QUANTITY_CONTRACTS = D("0.01")
CONTRACT_MULTIPLIER_BTC = D("1")
ILLUSTRATIVE_RESERVE_USDC = D("0.50")
STANDARD_OPTIONS_TAKER_FEE_RATE = D("0.0003")
OPTIONS_PREMIUM_FEE_CAP = D("0.125")
OTM_MONEYNESS = D("0.05")
FORWARD_SCENARIOS_USDC_PER_BTC = tuple(map(D, ("50000", "80000", "100000", "120000")))
ANNUALIZED_IV_SCENARIOS = tuple(map(D, ("0.05", "0.08", "0.10", "0.20", "0.30", "0.40", "0.60")))
EXPIRY_HOURS_SCENARIOS = (24, 32, 48)
EXTRA_SLIPPAGE_TICKS_PER_LEG = (0, 1, 5)
MANDATORY_ADVERSE_TICKS_PER_LEG = 1
TICK_BAND_LIMIT_USDC_PER_BTC = D("1000")
LOW_PRICE_TICK_USDC_PER_BTC = D("5")
HIGH_PRICE_TICK_USDC_PER_BTC = D("20")

FEE_CASE_CAP = "CAP_ONLY_CONSERVATIVE_UPPER_BOUND"
FEE_CASE_FORWARD_PROXY = "STANDARD_RATE_WITH_SCENARIO_FORWARD_PROXY"
FEE_CASES = (FEE_CASE_CAP, FEE_CASE_FORWARD_PROXY)

DERIBIT_LINEAR_OPTIONS_SOURCE = (
    "https://support.deribit.com/hc/en-us/articles/31424932728093-Linear-USDC-Options"
)
DERIBIT_FEES_SOURCE = "https://support.deribit.com/hc/en-us/articles/25944746248989-Fees"
CANONICAL_MATH_SOURCE = "docs/canonical/VOLUME_II_QUANTITATIVE_MATHEMATICS.md#6-black-76-benchmark"


@dataclass(frozen=True, slots=True)
class PricedLeg:
    name: str
    option_kind: OptionKind
    strike_usdc_per_btc: Decimal
    theoretical_price_usdc_per_btc: Decimal
    risk_neutral_probability_itm: Decimal


@dataclass(frozen=True, slots=True)
class ExecutedLeg:
    name: str
    option_kind: OptionKind
    strike_usdc_per_btc: Decimal
    theoretical_price_usdc_per_btc: Decimal
    theoretical_premium_debit_usdc: Decimal
    tick_rounded_reference_price_usdc_per_btc: Decimal
    execution_price_usdc_per_btc: Decimal
    adverse_ticks: int
    quantity_contracts: Decimal
    quantity_btc: Decimal
    premium_debit_usdc: Decimal
    entry_fee_usdc: Decimal
    entry_fee_basis: str
    total_paid_debit_usdc: Decimal
    risk_neutral_probability_itm: Decimal


@dataclass(frozen=True, slots=True)
class CandidateCost:
    candidate: str
    forward_usdc_per_btc: Decimal
    annualized_iv: Decimal
    expiry_hours: int
    fee_case: str
    extra_slippage_ticks_per_leg: int
    theoretical_premium_debit_usdc: Decimal
    combined_premium_debit_usdc: Decimal
    combined_entry_fee_usdc: Decimal
    maximum_paid_loss_usdc: Decimal
    illustrative_reserve_usdc: Decimal
    risk_load_usdc: Decimal
    risk_budget_usdc: Decimal
    cash_required_including_reserve_usdc: Decimal
    cash_after_entry_usdc: Decimal
    risk_feasible: bool
    cash_feasible: bool
    theoretical_price_feasible: bool
    conservative_cost_feasible: bool
    legs: tuple[ExecutedLeg, ...]
    expiry_breakeven_upper_usdc_per_btc: Decimal
    expiry_breakeven_lower_usdc_per_btc: Decimal
    required_terminal_move_usdc_per_btc: Decimal
    required_terminal_move_fraction_of_forward: Decimal
    risk_neutral_probability_net_positive_after_entry: Decimal
    payoff_breakeven_note: str


def _require_decimal(name: str, value: Decimal, *, positive: bool = False) -> None:
    if type(value) is not Decimal or not value.is_finite():
        raise TypeError(f"{name} must be a finite Decimal")
    if value < 0 or (positive and value == 0):
        qualifier = "positive" if positive else "nonnegative"
        raise ValueError(f"{name} must be {qualifier}")


def _to_model_float(name: str, value: Decimal, *, positive: bool = False) -> float:
    _require_decimal(name, value, positive=positive)
    as_float = float(value)
    if not math.isfinite(as_float):
        raise ValueError(f"{name} is outside the model's finite numerical range")
    return as_float


def expiry_years(expiry_hours: int) -> Decimal:
    if type(expiry_hours) is not int or expiry_hours <= 0:
        raise ValueError("expiry_hours must be a positive integer")
    return D(expiry_hours) / D(24 * 365)


def _d1_d2(
    *, forward: Decimal, strike: Decimal, annualized_iv: Decimal, time_years: Decimal
) -> tuple[float, float] | None:
    _require_decimal("forward", forward, positive=True)
    _require_decimal("strike", strike, positive=True)
    _require_decimal("annualized_iv", annualized_iv)
    _require_decimal("time_years", time_years, positive=True)
    if annualized_iv == 0:
        return None
    f = _to_model_float("forward", forward, positive=True)
    k = _to_model_float("strike", strike, positive=True)
    sigma = _to_model_float("annualized_iv", annualized_iv)
    t = _to_model_float("time_years", time_years, positive=True)
    sigma_sqrt_t = sigma * math.sqrt(t)
    d1 = (math.log(f / k) + 0.5 * sigma * sigma * t) / sigma_sqrt_t
    return d1, d1 - sigma_sqrt_t


def black76_price(
    *,
    option_kind: OptionKind,
    forward: Decimal,
    strike: Decimal,
    annualized_iv: Decimal,
    time_years: Decimal,
    discount_factor: Decimal = D("1"),
) -> Decimal:
    """Return the Deribit linear-option Black-76 benchmark price per BTC.

    The CDF evaluation uses SciPy's `log_ndtr`. The returned Decimal is a model value only;
    subsequent ledger calculations never multiply binary floats.
    """

    if option_kind not in ("call", "put"):
        raise ValueError("option_kind must be 'call' or 'put'")
    _require_decimal("discount_factor", discount_factor, positive=True)
    if discount_factor > 1:
        raise ValueError("discount_factor must not exceed one")
    pair = _d1_d2(
        forward=forward,
        strike=strike,
        annualized_iv=annualized_iv,
        time_years=time_years,
    )
    f = _to_model_float("forward", forward, positive=True)
    k = _to_model_float("strike", strike, positive=True)
    df = _to_model_float("discount_factor", discount_factor, positive=True)
    if pair is None:
        intrinsic = max(f - k, 0.0) if option_kind == "call" else max(k - f, 0.0)
        price = df * intrinsic
    else:
        d1, d2 = pair
        if option_kind == "call":
            log_first = math.log(f) + float(log_ndtr(d1))
            log_second = math.log(k) + float(log_ndtr(d2))
        else:
            log_first = math.log(k) + float(log_ndtr(-d2))
            log_second = math.log(f) + float(log_ndtr(-d1))
        # The OTM option value can be many orders smaller than F or K. Taking the difference
        # of two CDF-weighted prices directly loses all significant digits in that tail.
        price = df * math.exp(log_first) * (-math.expm1(log_second - log_first))
    if not math.isfinite(price) or price < 0:
        raise ArithmeticError("Black-76 produced an invalid option value")
    return D(str(price))


def risk_neutral_probability_itm(
    *,
    option_kind: OptionKind,
    forward: Decimal,
    strike: Decimal,
    annualized_iv: Decimal,
    time_years: Decimal,
) -> Decimal:
    """Return the Black-76 model probability of positive terminal intrinsic value.

    This is a Q/model probability, not a physical probability or observed hit rate.
    """

    if option_kind not in ("call", "put"):
        raise ValueError("option_kind must be 'call' or 'put'")
    pair = _d1_d2(
        forward=forward,
        strike=strike,
        annualized_iv=annualized_iv,
        time_years=time_years,
    )
    if pair is None:
        if option_kind == "call":
            return D("1") if forward > strike else D("0")
        return D("1") if forward < strike else D("0")
    _, d2 = pair
    log_probability = float(log_ndtr(d2 if option_kind == "call" else -d2))
    probability = math.exp(log_probability) if log_probability > -745 else 0.0
    if not 0 <= probability <= 1 or not math.isfinite(probability):
        raise ArithmeticError("Black-76 produced an invalid probability")
    return D(str(probability))


def option_tick_usdc_per_btc(price_usdc_per_btc: Decimal) -> Decimal:
    _require_decimal("price_usdc_per_btc", price_usdc_per_btc)
    return (
        LOW_PRICE_TICK_USDC_PER_BTC
        if price_usdc_per_btc <= TICK_BAND_LIMIT_USDC_PER_BTC
        else HIGH_PRICE_TICK_USDC_PER_BTC
    )


def round_option_price_up_to_tick(price_usdc_per_btc: Decimal) -> Decimal:
    """Round an analytical premium up to a valid tick in the documented BTC price bands."""

    _require_decimal("price_usdc_per_btc", price_usdc_per_btc)
    if price_usdc_per_btc <= TICK_BAND_LIMIT_USDC_PER_BTC:
        tick = LOW_PRICE_TICK_USDC_PER_BTC
        return (price_usdc_per_btc / tick).to_integral_value(rounding=ROUND_CEILING) * tick
    excess = price_usdc_per_btc - TICK_BAND_LIMIT_USDC_PER_BTC
    steps = (excess / HIGH_PRICE_TICK_USDC_PER_BTC).to_integral_value(
        rounding=ROUND_CEILING
    )
    return TICK_BAND_LIMIT_USDC_PER_BTC + steps * HIGH_PRICE_TICK_USDC_PER_BTC


def add_adverse_ticks(price_usdc_per_btc: Decimal, ticks: int) -> Decimal:
    """Advance a tick-aligned price through the instrument's piecewise tick ladder."""

    _require_decimal("price_usdc_per_btc", price_usdc_per_btc)
    if type(ticks) is not int or ticks < 0:
        raise ValueError("ticks must be a nonnegative integer")
    price = price_usdc_per_btc
    for _ in range(ticks):
        # 1,000 is the final price in the 5 USDC band; any next admissible price is 1,020.
        tick = (
            LOW_PRICE_TICK_USDC_PER_BTC
            if price < TICK_BAND_LIMIT_USDC_PER_BTC
            else HIGH_PRICE_TICK_USDC_PER_BTC
        )
        price += tick
    return price


def fee_for_leg(
    *,
    execution_price_usdc_per_btc: Decimal,
    quantity_contracts: Decimal,
    fee_case: str,
    scenario_forward_usdc_per_btc: Decimal,
) -> tuple[Decimal, str]:
    """Compute entry fee with exact Decimal arithmetic under a declared fee scenario."""

    _require_decimal("execution_price_usdc_per_btc", execution_price_usdc_per_btc)
    _require_decimal("quantity_contracts", quantity_contracts, positive=True)
    _require_decimal("scenario_forward_usdc_per_btc", scenario_forward_usdc_per_btc, positive=True)
    quantity_btc = quantity_contracts * CONTRACT_MULTIPLIER_BTC
    cap_per_btc = OPTIONS_PREMIUM_FEE_CAP * execution_price_usdc_per_btc
    if fee_case == FEE_CASE_CAP:
        return quantity_btc * cap_per_btc, "12.5%_PREMIUM_CAP_ONLY_INDEX_UNKNOWN"
    if fee_case == FEE_CASE_FORWARD_PROXY:
        rate_per_btc = STANDARD_OPTIONS_TAKER_FEE_RATE * scenario_forward_usdc_per_btc
        return (
            quantity_btc * min(rate_per_btc, cap_per_btc),
            "3BP_STANDARD_RATE_USING_SCENARIO_FORWARD_PROXY_NOT_ACTUAL_INDEX",
        )
    raise ValueError(f"unsupported fee case: {fee_case}")


def _candidate_leg_specs(
    *, candidate: str, forward: Decimal
) -> tuple[tuple[str, OptionKind, Decimal], ...]:
    if candidate == "ATM_LONG_STRADDLE":
        return (("call", "call", forward), ("put", "put", forward))
    if candidate == "ATM_LONG_CALL":
        return (("call", "call", forward),)
    if candidate == "ATM_LONG_PUT":
        return (("put", "put", forward),)
    if candidate == "OTM_LONG_CALL_5PCT":
        return (("call", "call", forward * (D("1") + OTM_MONEYNESS)),)
    if candidate == "OTM_LONG_PUT_5PCT":
        return (("put", "put", forward * (D("1") - OTM_MONEYNESS)),)
    raise ValueError(f"unsupported candidate: {candidate}")


def price_candidate(
    *, candidate: str, forward: Decimal, annualized_iv: Decimal, expiry_hours: int
) -> tuple[PricedLeg, ...]:
    _require_decimal("forward", forward, positive=True)
    _require_decimal("annualized_iv", annualized_iv)
    if expiry_hours not in EXPIRY_HOURS_SCENARIOS:
        raise ValueError("expiry_hours is outside the predeclared scenario set")
    years = expiry_years(expiry_hours)
    return tuple(
        PricedLeg(
            name=leg_name,
            option_kind=kind,
            strike_usdc_per_btc=strike,
            theoretical_price_usdc_per_btc=black76_price(
                option_kind=kind,
                forward=forward,
                strike=strike,
                annualized_iv=annualized_iv,
                time_years=years,
                discount_factor=D("1"),
            ),
            risk_neutral_probability_itm=risk_neutral_probability_itm(
                option_kind=kind,
                forward=forward,
                strike=strike,
                annualized_iv=annualized_iv,
                time_years=years,
            ),
        )
        for leg_name, kind, strike in _candidate_leg_specs(candidate=candidate, forward=forward)
    )


def evaluate_candidate_cost(
    *,
    candidate: str,
    priced_legs: tuple[PricedLeg, ...],
    forward: Decimal,
    annualized_iv: Decimal,
    expiry_hours: int,
    fee_case: str = FEE_CASE_CAP,
    extra_slippage_ticks_per_leg: int = 0,
    nav_usdc: Decimal = NAV_USDC,
    risk_fraction: Decimal = RISK_FRACTION,
    quantity_contracts: Decimal = MINIMUM_QUANTITY_CONTRACTS,
    reserve_usdc: Decimal = ILLUSTRATIVE_RESERVE_USDC,
) -> CandidateCost:
    """Convert theoretical model values into a Decimal affordability ledger.

    Every call and put is long and fixed at the documented 0.01 contract minimum. The
    reserve is charged once for a structure. The hypothetical theoretical premium is rounded
    up, then one mandatory and the selected additional adverse ticks are applied per leg.
    """

    _require_decimal("forward", forward, positive=True)
    _require_decimal("annualized_iv", annualized_iv)
    _require_decimal("nav_usdc", nav_usdc, positive=True)
    _require_decimal("risk_fraction", risk_fraction, positive=True)
    _require_decimal("quantity_contracts", quantity_contracts, positive=True)
    _require_decimal("reserve_usdc", reserve_usdc)
    if risk_fraction > 1:
        raise ValueError("risk_fraction must not exceed one")
    if quantity_contracts != MINIMUM_QUANTITY_CONTRACTS:
        raise ValueError("scenario quantity is fixed at the documented 0.01 contract minimum")
    if not isinstance(priced_legs, tuple) or not priced_legs:
        raise TypeError("priced_legs must be a nonempty tuple")
    expected_count = 2 if candidate == "ATM_LONG_STRADDLE" else 1
    if len(priced_legs) != expected_count:
        raise ValueError("candidate leg count does not match its declared structure")
    if type(extra_slippage_ticks_per_leg) is not int or extra_slippage_ticks_per_leg < 0:
        raise ValueError("extra_slippage_ticks_per_leg must be a nonnegative integer")

    adverse_ticks = MANDATORY_ADVERSE_TICKS_PER_LEG + extra_slippage_ticks_per_leg
    quantity_btc = quantity_contracts * CONTRACT_MULTIPLIER_BTC
    executed: list[ExecutedLeg] = []
    for leg in priced_legs:
        _require_decimal("theoretical_price_usdc_per_btc", leg.theoretical_price_usdc_per_btc)
        if leg.theoretical_price_usdc_per_btc < 0:
            raise ValueError("theoretical option price cannot be negative")
        rounded = round_option_price_up_to_tick(leg.theoretical_price_usdc_per_btc)
        execution_price = add_adverse_ticks(rounded, adverse_ticks)
        fee, fee_basis = fee_for_leg(
            execution_price_usdc_per_btc=execution_price,
            quantity_contracts=quantity_contracts,
            fee_case=fee_case,
            scenario_forward_usdc_per_btc=forward,
        )
        premium = quantity_btc * execution_price
        executed.append(
            ExecutedLeg(
                name=leg.name,
                option_kind=leg.option_kind,
                strike_usdc_per_btc=leg.strike_usdc_per_btc,
                theoretical_price_usdc_per_btc=leg.theoretical_price_usdc_per_btc,
                theoretical_premium_debit_usdc=(
                    quantity_btc * leg.theoretical_price_usdc_per_btc
                ),
                tick_rounded_reference_price_usdc_per_btc=rounded,
                execution_price_usdc_per_btc=execution_price,
                adverse_ticks=adverse_ticks,
                quantity_contracts=quantity_contracts,
                quantity_btc=quantity_btc,
                premium_debit_usdc=premium,
                entry_fee_usdc=fee,
                entry_fee_basis=fee_basis,
                total_paid_debit_usdc=premium + fee,
                risk_neutral_probability_itm=leg.risk_neutral_probability_itm,
            )
        )

    theoretical_debit = sum(
        (leg.theoretical_premium_debit_usdc for leg in executed), D("0")
    )
    premium_debit = sum((leg.premium_debit_usdc for leg in executed), D("0"))
    entry_fees = sum((leg.entry_fee_usdc for leg in executed), D("0"))
    paid_debit = premium_debit + entry_fees
    risk_budget = nav_usdc * risk_fraction
    risk_load = paid_debit + reserve_usdc
    cash_required = paid_debit + reserve_usdc
    units_btc = quantity_btc
    if candidate == "ATM_LONG_STRADDLE":
        strike = forward
        displacement = paid_debit / units_btc
        breakeven_upper = strike + displacement
        breakeven_lower = max(D("0"), strike - displacement)
        required_move = displacement
        upper_tail = risk_neutral_probability_itm(
            option_kind="call",
            forward=forward,
            strike=breakeven_upper,
            annualized_iv=annualized_iv,
            time_years=expiry_years(expiry_hours),
        )
        lower_tail = (
            risk_neutral_probability_itm(
                option_kind="put",
                forward=forward,
                strike=breakeven_lower,
                annualized_iv=annualized_iv,
                time_years=expiry_years(expiry_hours),
            )
            if breakeven_lower > 0
            else D("0")
        )
        net_positive_probability = upper_tail + lower_tail
        breakeven_note = "Gross intrinsic payoff; excludes expiry delivery fee and exit costs."
    else:
        leg = executed[0]
        per_btc_paid = paid_debit / units_btc
        if leg.option_kind == "call":
            breakeven_upper = leg.strike_usdc_per_btc + per_btc_paid
            breakeven_lower = D("0")
            net_positive_probability = risk_neutral_probability_itm(
                option_kind="call",
                forward=forward,
                strike=breakeven_upper,
                annualized_iv=annualized_iv,
                time_years=expiry_years(expiry_hours),
            )
        else:
            breakeven_upper = D("0")
            breakeven_lower = max(D("0"), leg.strike_usdc_per_btc - per_btc_paid)
            net_positive_probability = (
                risk_neutral_probability_itm(
                    option_kind="put",
                    forward=forward,
                    strike=breakeven_lower,
                    annualized_iv=annualized_iv,
                    time_years=expiry_years(expiry_hours),
                )
                if breakeven_lower > 0
                else D("0")
            )
        required_move = abs(
            (breakeven_upper if leg.option_kind == "call" else breakeven_lower) - forward
        )
        breakeven_note = "Gross intrinsic payoff; excludes expiry delivery fee and exit costs."

    return CandidateCost(
        candidate=candidate,
        forward_usdc_per_btc=forward,
        annualized_iv=annualized_iv,
        expiry_hours=expiry_hours,
        fee_case=fee_case,
        extra_slippage_ticks_per_leg=extra_slippage_ticks_per_leg,
        theoretical_premium_debit_usdc=theoretical_debit,
        combined_premium_debit_usdc=premium_debit,
        combined_entry_fee_usdc=entry_fees,
        maximum_paid_loss_usdc=paid_debit,
        illustrative_reserve_usdc=reserve_usdc,
        risk_load_usdc=risk_load,
        risk_budget_usdc=risk_budget,
        cash_required_including_reserve_usdc=cash_required,
        cash_after_entry_usdc=nav_usdc - paid_debit,
        risk_feasible=risk_load <= risk_budget,
        cash_feasible=cash_required <= nav_usdc,
        theoretical_price_feasible=theoretical_debit <= risk_budget,
        conservative_cost_feasible=risk_load <= risk_budget and cash_required <= nav_usdc,
        legs=tuple(executed),
        expiry_breakeven_upper_usdc_per_btc=breakeven_upper,
        expiry_breakeven_lower_usdc_per_btc=breakeven_lower,
        required_terminal_move_usdc_per_btc=required_move,
        required_terminal_move_fraction_of_forward=required_move / forward,
        risk_neutral_probability_net_positive_after_entry=net_positive_probability,
        payoff_breakeven_note=breakeven_note,
    )


def _candidate_result(
    *,
    candidate: str,
    forward: Decimal,
    annualized_iv: Decimal,
    expiry_hours: int,
    fee_case: str = FEE_CASE_CAP,
    extra_slippage_ticks_per_leg: int = 0,
) -> CandidateCost:
    priced = price_candidate(
        candidate=candidate,
        forward=forward,
        annualized_iv=annualized_iv,
        expiry_hours=expiry_hours,
    )
    return evaluate_candidate_cost(
        candidate=candidate,
        priced_legs=priced,
        forward=forward,
        annualized_iv=annualized_iv,
        expiry_hours=expiry_hours,
        fee_case=fee_case,
        extra_slippage_ticks_per_leg=extra_slippage_ticks_per_leg,
    )


def maximum_affordable_iv(
    *,
    candidate: str,
    forward: Decimal,
    expiry_hours: int,
    fee_case: str = FEE_CASE_CAP,
    extra_slippage_ticks_per_leg: int = 0,
) -> Decimal | None:
    """Find the largest IV that passes the declared tick/fee/reserve risk bound.

    A bounded bisection is used over annualized IV [0, 10]. `None` means no feasible IV in the
    searched range; a return at the upper bound is marked in the report as right-censored.
    """

    _require_decimal("forward", forward, positive=True)
    high = 10.0
    if not _candidate_result(
        candidate=candidate,
        forward=forward,
        annualized_iv=D("0"),
        expiry_hours=expiry_hours,
        fee_case=fee_case,
        extra_slippage_ticks_per_leg=extra_slippage_ticks_per_leg,
    ).conservative_cost_feasible:
        return None
    high_result = _candidate_result(
        candidate=candidate,
        forward=forward,
        annualized_iv=D(str(high)),
        expiry_hours=expiry_hours,
        fee_case=fee_case,
        extra_slippage_ticks_per_leg=extra_slippage_ticks_per_leg,
    )
    if high_result.conservative_cost_feasible:
        return D(str(high))

    low = 0.0
    for _ in range(80):
        mid = (low + high) / 2
        result = _candidate_result(
            candidate=candidate,
            forward=forward,
            annualized_iv=D(str(mid)),
            expiry_hours=expiry_hours,
            fee_case=fee_case,
            extra_slippage_ticks_per_leg=extra_slippage_ticks_per_leg,
        )
        if result.conservative_cost_feasible:
            low = mid
        else:
            high = mid
    return D(str(low))


def _json_ready(value: Any) -> Any:
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, dict):
        return {key: _json_ready(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_ready(item) for item in value]
    return value


def _cost_dict(cost: CandidateCost) -> dict[str, Any]:
    return _json_ready(asdict(cost))


def _compact_sensitivity(cost: CandidateCost) -> dict[str, Any]:
    """Keep stress rows reproducible without repeating all leg metadata per sensitivity."""

    return _json_ready(
        {
            "candidate": cost.candidate,
            "forward_usdc_per_btc": cost.forward_usdc_per_btc,
            "annualized_iv": cost.annualized_iv,
            "expiry_hours": cost.expiry_hours,
            "fee_case": cost.fee_case,
            "extra_slippage_ticks_per_leg": cost.extra_slippage_ticks_per_leg,
            "execution_prices_usdc_per_btc": tuple(
                leg.execution_price_usdc_per_btc for leg in cost.legs
            ),
            "entry_fees_by_leg_usdc": tuple(leg.entry_fee_usdc for leg in cost.legs),
            "theoretical_premium_debit_usdc": cost.theoretical_premium_debit_usdc,
            "combined_premium_debit_usdc": cost.combined_premium_debit_usdc,
            "combined_entry_fee_usdc": cost.combined_entry_fee_usdc,
            "maximum_paid_loss_usdc": cost.maximum_paid_loss_usdc,
            "illustrative_reserve_usdc": cost.illustrative_reserve_usdc,
            "risk_load_usdc": cost.risk_load_usdc,
            "risk_budget_usdc": cost.risk_budget_usdc,
            "cash_required_including_reserve_usdc": cost.cash_required_including_reserve_usdc,
            "risk_neutral_probability_net_positive_after_entry": (
                cost.risk_neutral_probability_net_positive_after_entry
            ),
            "risk_feasible": cost.risk_feasible,
            "cash_feasible": cost.cash_feasible,
            "conservative_cost_feasible": cost.conservative_cost_feasible,
        }
    )


def report() -> dict[str, Any]:
    """Build the full predeclared scenario matrix and sensitivity receipts."""

    candidate_names = (
        "ATM_LONG_STRADDLE",
        "ATM_LONG_CALL",
        "ATM_LONG_PUT",
        "OTM_LONG_CALL_5PCT",
        "OTM_LONG_PUT_5PCT",
    )
    matrix: list[dict[str, Any]] = []
    sensitivities: list[dict[str, Any]] = []
    for forward in FORWARD_SCENARIOS_USDC_PER_BTC:
        for iv in ANNUALIZED_IV_SCENARIOS:
            for hours in EXPIRY_HOURS_SCENARIOS:
                candidate_costs: dict[str, dict[str, Any]] = {}
                for candidate in candidate_names:
                    base = _candidate_result(
                        candidate=candidate,
                        forward=forward,
                        annualized_iv=iv,
                        expiry_hours=hours,
                    )
                    candidate_costs[candidate] = _cost_dict(base)
                    for fee_case in FEE_CASES:
                        for extra_ticks in EXTRA_SLIPPAGE_TICKS_PER_LEG:
                            stressed = _candidate_result(
                                candidate=candidate,
                                forward=forward,
                                annualized_iv=iv,
                                expiry_hours=hours,
                                fee_case=fee_case,
                                extra_slippage_ticks_per_leg=extra_ticks,
                            )
                            sensitivities.append(_compact_sensitivity(stressed))
                matrix.append(
                    {
                        "forward_usdc_per_btc": str(forward),
                        "strike_rule": "ATM_STRIKE_EQUALS_FORWARD; OTM_CALL=F*1.05; OTM_PUT=F*0.95",
                        "annualized_iv": str(iv),
                        "expiry_hours": hours,
                        "discount_factor": "1",
                        "primary_cost_case": FEE_CASE_CAP,
                        "mandatory_adverse_ticks_per_leg": MANDATORY_ADVERSE_TICKS_PER_LEG,
                        "extra_slippage_ticks_per_leg": 0,
                        "shared_reserve_usdc": str(ILLUSTRATIVE_RESERVE_USDC),
                        "candidates": candidate_costs,
                    }
                )

    threshold_rows: list[dict[str, Any]] = []
    for forward in FORWARD_SCENARIOS_USDC_PER_BTC:
        for hours in EXPIRY_HOURS_SCENARIOS:
            for candidate in candidate_names:
                for fee_case in FEE_CASES:
                    for extra_ticks in EXTRA_SLIPPAGE_TICKS_PER_LEG:
                        threshold = maximum_affordable_iv(
                            candidate=candidate,
                            forward=forward,
                            expiry_hours=hours,
                            fee_case=fee_case,
                            extra_slippage_ticks_per_leg=extra_ticks,
                        )
                        threshold_rows.append(
                            {
                                "candidate": candidate,
                                "forward_usdc_per_btc": str(forward),
                                "expiry_hours": hours,
                                "fee_case": fee_case,
                                "extra_slippage_ticks_per_leg": extra_ticks,
                                "mandatory_adverse_ticks_per_leg": MANDATORY_ADVERSE_TICKS_PER_LEG,
                                "shared_reserve_usdc": str(ILLUSTRATIVE_RESERVE_USDC),
                                "maximum_annualized_iv": None if threshold is None else str(threshold),
                                "right_censored_at_iv_10": threshold == D("10.0"),
                            }
                        )

    summaries: dict[str, dict[str, Any]] = {}
    for candidate in candidate_names:
        rows = [row["candidates"][candidate] for row in matrix]
        sensitivities_for_candidate = [
            row for row in sensitivities if row["candidate"] == candidate
        ]
        q_itm_probabilities = [
            D(leg["risk_neutral_probability_itm"])
            for row in rows
            for leg in row["legs"]
        ]
        q_net_positive_probabilities = [
            D(row["risk_neutral_probability_net_positive_after_entry"]) for row in rows
        ]
        summaries[candidate] = {
            "scenario_count": len(rows),
            "theoretical_screen_classification": (
                "CONDITIONALLY_FEASIBLE"
                if any(row["conservative_cost_feasible"] for row in rows)
                else "STRUCTURALLY_INFEASIBLE_UNDER_DECLARED_SCENARIOS"
            ),
            "observed_economic_classification": "INSUFFICIENT_EVIDENCE",
            "theoretical_price_feasible_count": sum(
                row["theoretical_price_feasible"] for row in rows
            ),
            "primary_conservative_cost_feasible_count": sum(
                row["conservative_cost_feasible"] for row in rows
            ),
            "minimum_theoretical_premium_debit_usdc": min(
                D(row["theoretical_premium_debit_usdc"]) for row in rows
            ),
            "maximum_theoretical_premium_debit_usdc": max(
                D(row["theoretical_premium_debit_usdc"]) for row in rows
            ),
            "minimum_primary_paid_debit_usdc": min(
                D(row["maximum_paid_loss_usdc"]) for row in rows
            ),
            "maximum_primary_risk_load_usdc": max(D(row["risk_load_usdc"]) for row in rows),
            "minimum_model_q_itm_probability": min(q_itm_probabilities),
            "maximum_model_q_itm_probability": max(q_itm_probabilities),
            "minimum_model_q_net_positive_after_entry_probability": min(
                q_net_positive_probabilities
            ),
            "maximum_model_q_net_positive_after_entry_probability": max(
                q_net_positive_probabilities
            ),
            "conservative_sensitivity_feasible_count": sum(
                row["conservative_cost_feasible"]
                for row in sensitivities_for_candidate
                if row["fee_case"] == FEE_CASE_CAP
            ),
            "sensitivity_feasible_counts_by_fee_case": {
                fee_case: sum(
                    row["conservative_cost_feasible"]
                    for row in sensitivities_for_candidate
                    if row["fee_case"] == fee_case
                )
                for fee_case in FEE_CASES
            },
            "cap_only_sensitivity_feasible_counts_by_extra_ticks": {
                str(extra_ticks): sum(
                    row["conservative_cost_feasible"]
                    for row in sensitivities_for_candidate
                    if row["fee_case"] == FEE_CASE_CAP
                    and row["extra_slippage_ticks_per_leg"] == extra_ticks
                )
                for extra_ticks in EXTRA_SLIPPAGE_TICKS_PER_LEG
            },
            "sensitivity_case_count": len(sensitivities_for_candidate),
            "observed_market_feasible": "UNKNOWN_NOT_ASSESSED_NO_MARKET_QUOTES_OR_DEPTH",
            "positive_expectancy": "NOT_ASSESSED_NO_ADMITTED_P_OR_Q_EVIDENCE",
        }

    return _json_ready(
        {
            "mission": MISSION,
            "research_status": "THEORETICAL_SCENARIO_SCREEN_ONLY",
            "source_state_preserved": {
                "M04_v1": "CLOSED_ORIGIN_MISSED_DATA_BLOCKED_UNCHANGED",
                "M01_single_leg_model": "REUSED_AS_ACCEPTED_ASSUMPTION_REFERENCE_NOT_MODIFIED",
                "two_leg_shared_risk_model": "REUSED_AS_ACCEPTED_ASSUMPTION_REFERENCE_NOT_MODIFIED",
                "G1": "CLOSED_FOR_CONTROLLED_FIXTURES",
                "G2": "CLOSED_FOR_CONTROLLED_FIXTURES_USDT_RUNTIME_ONLY",
                "G3": "DATA_BLOCKED",
                "G4": "NOT_AUTHORIZED",
            },
            "assumptions": {
                "hypothetical_nav_usdc": NAV_USDC,
                "actual_usdc_nav": None,
                "actual_usdc_nav_status": "UNKNOWN_NOT_ACCESSED",
                "current_nav_risk_fraction": RISK_FRACTION,
                "current_nav_risk_budget_usdc": RISK_BUDGET_USDC,
                "currency": "USDC_SCENARIO_ONLY_NO_USDT_CONVERSION",
                "long_option_contract_multiplier_btc": CONTRACT_MULTIPLIER_BTC,
                "quantity_contracts_per_long_leg": MINIMUM_QUANTITY_CONTRACTS,
                "quantity_btc_per_long_leg": (
                    MINIMUM_QUANTITY_CONTRACTS * CONTRACT_MULTIPLIER_BTC
                ),
                "leverage": False,
                "borrowing": False,
                "short_positions": False,
                "forward_scenarios_usdc_per_btc": FORWARD_SCENARIOS_USDC_PER_BTC,
                "annualized_iv_scenarios": ANNUALIZED_IV_SCENARIOS,
                "expiry_hours_scenarios": EXPIRY_HOURS_SCENARIOS,
                "year_basis_days": 365,
                "discount_factor": D("1"),
                "ATM_strike": "F",
                "fixed_OTM_call_strike": "1.05*F",
                "fixed_OTM_put_strike": "0.95*F",
                "illustrative_reserve_usdc_per_structure": ILLUSTRATIVE_RESERVE_USDC,
                "reserve_is_policy": False,
                "mandatory_adverse_execution_penalty": "ONE_VALID_PRICE_TICK_PER_LEG",
                "additional_slippage_ticks_per_leg": EXTRA_SLIPPAGE_TICKS_PER_LEG,
                "price_tick_schedule_usdc_per_btc": [
                    {"through_price": TICK_BAND_LIMIT_USDC_PER_BTC, "tick": LOW_PRICE_TICK_USDC_PER_BTC},
                    {"above_price": TICK_BAND_LIMIT_USDC_PER_BTC, "tick": HIGH_PRICE_TICK_USDC_PER_BTC},
                ],
                "standard_option_taker_rate": STANDARD_OPTIONS_TAKER_FEE_RATE,
                "option_premium_fee_cap_per_leg": OPTIONS_PREMIUM_FEE_CAP,
                "primary_fee_case": FEE_CASE_CAP,
                "fee_sensitivity_cases": {
                    FEE_CASE_CAP: "Conservative 12.5% premium cap per leg because actual index is absent.",
                    FEE_CASE_FORWARD_PROXY: (
                        "min(3bp * hypothetical forward scenario, 12.5% * stressed premium); "
                        "scenario proxy only, not an actual index input or account fee."
                    ),
                },
                "same_direction_combo_discount": "NONE; two long buys receive no combo discount",
                "fees_included": "ENTRY_TRADING_FEES_ONLY; per-leg option premium cap",
                "fees_not_included": "EXPIRY_DELIVERY_FEE_AND_EXIT_COSTS_NOT_IN_THIS_AFFORDABILITY_SCREEN",
                "settlement_fee_status": "PUBLISHED_USDC_RULE_HAS_DAILY_APPLICABILITY_CONTRADICTION_IN_REPO_TRUTH_PACK",
                "theoretical_price_input": "NO_MARKET_QUOTES_OR_OBSERVED_PRICES",
            },
            "pricing_method": {
                "model": "Deribit BTC Linear USDC forward-based Black-Scholes / Black-76 benchmark",
                "formula": "d1=(ln(F/K)+0.5*sigma^2*T)/(sigma*sqrt(T)); d2=d1-sigma*sqrt(T); C=F*N(d1)-K*N(d2); P=K*N(-d2)-F*N(-d1)",
                "source_formula_has_discount_factor": False,
                "scenario_discount_factor": D("1"),
                "cdf_implementation": "scipy.special.log_ndtr_with_stable_log_difference",
                "independent_validation": "Direct risk-neutral terminal-payoff integration by numerical quadrature in focused tests",
                "model_prices_are_quotes": False,
            },
            "classifications": {
                "THEORETICAL_PRICE_FEASIBLE": "Unrounded theoretical premium debit alone is <= 5 USDC; no fees, tick stress, or reserve.",
                "CONSERVATIVE_COST_FEASIBLE": "Tick-rounded theoretical price plus mandatory adverse tick, fee case and one-time 0.50 reserve fits both the 5 USDC risk cap and hypothetical cash.",
                "OBSERVED_MARKET_FEASIBLE": "UNKNOWN; no quotes, depth, liquidity, execution, rights, or actual USDC NAV were accessed.",
                "POSITIVE_EXPECTANCY": "NOT_ASSESSED; no admitted physical or risk-neutral market evidence.",
            },
            "scenario_matrix": matrix,
            "cost_sensitivity_matrix": sensitivities,
            "maximum_affordable_iv_thresholds": threshold_rows,
            "candidate_summary": summaries,
            "decision": {
                "classification_scope": "THEORETICAL_SCENARIO_ONLY",
                "primary_recommendation": "PARK_BOTH_PENDING_MARKET_EVIDENCE",
                "reason": (
                    "The minimum structures fit only for subsets of the declared theoretical "
                    "scenarios under the fixed cost assumptions; no observed executable market "
                    "prices, P/Q expectancy, actual USDC NAV, or source-rights/acquisition gate "
                    "was established. OTM premiums are frequently lower, but their Q probability "
                    "of beating entry cost can be very small; neither affordability nor cheaper "
                    "premium selects a strategy."
                ),
                "candidate_classifications": summaries,
                "alpha": "NOT_ESTABLISHED",
                "product_gate": "G3_DATA_BLOCKED; G4_NOT_AUTHORIZED",
            },
            "next_product_experiment": {
                "name": "NEW_RIGHTS_CLEARED_FIXED_ORIGIN_EXECUTABLE_COST_SCREEN",
                "status": "NOT_STARTED; CURRENTLY_BLOCKED_ON_WRITTEN_RIGHTS_AND_SEPARATE_ACQUISITION_GRANT",
                "design": (
                    "Before any acquisition, preregister one new future UTC cutoff and compare "
                    "the minimum-size ATM straddle, ATM call, ATM put, 5%-OTM call and 5%-OTM put "
                    "using actual displayed asks/depth, matching forward, time-valid fee rules and "
                    "the same one-time reserve and 5% cap. Record no-trade for any minimum-size or "
                    "liquidity/execution failure; do not optimize moneyness or move the cutoff."
                ),
                "entry_conditions": [
                    "Written provider and upstream rights clearance for exact BTC_USDC Linear data and private research use.",
                    "Separate owner acquisition authorization naming source, channels, range, destination and retention.",
                    "Actual current USDC NAV independently known before applying the current-NAV risk cap.",
                    "A new predeclared future cutoff; M04 v1 remains closed and is not backfilled.",
                ],
                "success_measure": "Observed minimum-size execution costs fit the fixed shared risk limit; this alone does not establish positive expectancy or Alpha.",
            },
            "sources": {
                "deribit_linear_usdc_options": DERIBIT_LINEAR_OPTIONS_SOURCE,
                "deribit_fees": DERIBIT_FEES_SOURCE,
                "canonical_black76": CANONICAL_MATH_SOURCE,
                "retrieval_note": "Official Deribit product and fee pages checked 2026-10-30; no market-data endpoints queried.",
            },
            "safety": {
                "market_data_acquired": False,
                "account_or_wallet_accessed": False,
                "orders_or_trading": False,
                "protected_m033_oos_accessed": False,
                "trading_runtime_modified": False,
                "M04_v1_reopened_or_modified": False,
            },
        }
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, help="write the JSON scenario report to this path")
    args = parser.parse_args()
    rendered = json.dumps(report(), indent=2, sort_keys=True) + "\n"
    if args.output is None:
        print(rendered, end="")
    else:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(rendered, encoding="utf-8")
