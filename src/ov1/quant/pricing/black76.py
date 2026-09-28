"""Black-76 pricing with explicit forward and discount-factor inputs."""

from __future__ import annotations

from dataclasses import dataclass
from math import erf, exp, isfinite, log, pi, sqrt
from typing import Literal

from ov1.quant.contracts import QUANT_TOLERANCES

OptionType = Literal["call", "put"]
BLACK76_MODEL_ID: Literal["ov1.black76.forward_option.v1"] = "ov1.black76.forward_option.v1"


def _validate_option_type(option_type: str) -> None:
    if option_type not in ("call", "put"):
        raise ValueError("option_type must be 'call' or 'put'")


@dataclass(frozen=True, slots=True)
class Black76Inputs:
    forward: float
    strike: float
    tau_years: float
    volatility: float
    discount_factor: float
    option_type: OptionType
    forward_unit: Literal["USDC_PER_BTC"] = "USDC_PER_BTC"
    strike_unit: Literal["USDC_PER_BTC"] = "USDC_PER_BTC"
    tenor_unit: Literal["365_DAY_YEARS"] = "365_DAY_YEARS"
    volatility_unit: Literal["DECIMAL_ANNUALIZED"] = "DECIMAL_ANNUALIZED"
    discount_factor_unit: Literal["DIMENSIONLESS"] = "DIMENSIONLESS"
    model_id: Literal["ov1.black76.forward_option.v1"] = BLACK76_MODEL_ID

    def __post_init__(self) -> None:
        _validate_option_type(self.option_type)
        if (
            self.forward_unit != "USDC_PER_BTC"
            or self.strike_unit != "USDC_PER_BTC"
            or self.tenor_unit != "365_DAY_YEARS"
            or self.volatility_unit != "DECIMAL_ANNUALIZED"
            or self.discount_factor_unit != "DIMENSIONLESS"
            or self.model_id != BLACK76_MODEL_ID
        ):
            raise ValueError("Black-76 units and model version must match the OV1 contract")
        values = (
            self.forward,
            self.strike,
            self.tau_years,
            self.volatility,
            self.discount_factor,
        )
        if not all(isfinite(value) for value in values):
            raise ValueError("Black-76 inputs must be finite")
        if self.forward <= 0.0:
            raise ValueError("forward must be > 0")
        if self.strike <= 0.0:
            raise ValueError("strike must be > 0")
        if self.tau_years < 0.0:
            raise ValueError("tau_years must be >= 0")
        if self.volatility < 0.0:
            raise ValueError("volatility must be >= 0")
        if self.discount_factor <= 0.0:
            raise ValueError("discount_factor must be > 0")
        if not isfinite(self.discount_factor * self.forward) or not isfinite(
            self.discount_factor * self.strike
        ):
            raise ValueError("discounted forward and strike must be finite")


def _cdf(value: float) -> float:
    return 0.5 * (1.0 + erf(value / sqrt(2.0)))


def _pdf(value: float) -> float:
    return exp(-0.5 * value * value) / sqrt(2.0 * pi)


def d1_d2(
    forward: float, strike: float, tau_years: float, volatility: float
) -> tuple[float, float]:
    _validate_diffusion_inputs(forward, strike, tau_years, volatility)
    if tau_years <= 0.0 or volatility <= 0.0:
        raise ValueError("d1 and d2 require positive tenor and volatility")
    root_t = sqrt(tau_years)
    diffusion = volatility * root_t
    variance = volatility * volatility * tau_years
    if not isfinite(diffusion) or not isfinite(variance):
        raise ValueError("volatility and tenor exceed finite Black-76 arithmetic")
    d1 = (log(forward) - log(strike) + 0.5 * variance) / diffusion
    d2 = d1 - diffusion
    if not isfinite(d1) or not isfinite(d2):
        raise ValueError("Black-76 d1/d2 exceed finite arithmetic")
    return d1, d2


def _validate_diffusion_inputs(
    forward: float, strike: float, tau_years: float, volatility: float
) -> None:
    values = (forward, strike, tau_years, volatility)
    if not all(isfinite(value) for value in values):
        raise ValueError("Black-76 inputs must be finite")
    if forward <= 0.0:
        raise ValueError("forward must be > 0")
    if strike <= 0.0:
        raise ValueError("strike must be > 0")
    if tau_years < 0.0:
        raise ValueError("tau_years must be >= 0")
    if volatility < 0.0:
        raise ValueError("volatility must be >= 0")


def price_inputs(inputs: Black76Inputs) -> Black76PriceResult:
    value = _price_scalar(inputs)
    return Black76PriceResult(
        value=value,
        unit="USDC_PER_BTC",
        model_id=BLACK76_MODEL_ID,
        numerical_tolerance=QUANT_TOLERANCES.price_absolute,
        validity="VALID",
    )


@dataclass(frozen=True, slots=True)
class Black76PriceResult:
    value: float
    unit: Literal["USDC_PER_BTC"]
    model_id: Literal["ov1.black76.forward_option.v1"]
    numerical_tolerance: float
    validity: Literal["VALID"]


def _price_scalar(inputs: Black76Inputs) -> float:
    intrinsic = (
        max(inputs.forward - inputs.strike, 0.0)
        if inputs.option_type == "call"
        else max(inputs.strike - inputs.forward, 0.0)
    )
    if inputs.tau_years == 0.0 or inputs.volatility == 0.0:
        return inputs.discount_factor * intrinsic
    d1, d2 = d1_d2(inputs.forward, inputs.strike, inputs.tau_years, inputs.volatility)
    if inputs.option_type == "call":
        undiscounted = inputs.forward * _cdf(d1) - inputs.strike * _cdf(d2)
    else:
        undiscounted = inputs.strike * _cdf(-d2) - inputs.forward * _cdf(-d1)
    result = inputs.discount_factor * undiscounted
    if not isfinite(result):
        raise ValueError("Black-76 price exceeds finite arithmetic")
    return result


def price(
    option_type: OptionType,
    forward: float,
    strike: float,
    tau_years: float,
    volatility: float,
    discount_factor: float,
) -> float:
    """Price one option; discounting is always explicit."""

    return price_inputs(
        Black76Inputs(
            forward=forward,
            strike=strike,
            tau_years=tau_years,
            volatility=volatility,
            discount_factor=discount_factor,
            option_type=option_type,
        )
    ).value


def forward_delta(
    option_type: OptionType,
    forward: float,
    strike: float,
    tau_years: float,
    volatility: float,
    discount_factor: float,
) -> float:
    _validate_option_type(option_type)
    _validate_diffusion_inputs(forward, strike, tau_years, volatility)
    if not isfinite(discount_factor) or discount_factor <= 0.0:
        raise ValueError("discount_factor must be finite and > 0")
    if tau_years == 0.0 or volatility == 0.0:
        if forward == strike:
            intrinsic_delta = 0.5 if option_type == "call" else -0.5
        elif option_type == "call":
            intrinsic_delta = 1.0 if forward > strike else 0.0
        else:
            intrinsic_delta = -1.0 if forward < strike else 0.0
        return discount_factor * intrinsic_delta
    d1, _ = d1_d2(forward, strike, tau_years, volatility)
    result = discount_factor * (_cdf(d1) if option_type == "call" else -_cdf(-d1))
    if not isfinite(result):
        raise ValueError("Black-76 delta exceeds finite arithmetic")
    return result


def forward_gamma(
    forward: float,
    strike: float,
    tau_years: float,
    volatility: float,
    discount_factor: float,
) -> float:
    _validate_diffusion_inputs(forward, strike, tau_years, volatility)
    if not isfinite(discount_factor) or discount_factor <= 0.0:
        raise ValueError("discount_factor must be finite and > 0")
    if tau_years == 0.0 or volatility == 0.0:
        return 0.0
    d1, _ = d1_d2(forward, strike, tau_years, volatility)
    result = discount_factor * _pdf(d1) / (forward * volatility * sqrt(tau_years))
    if not isfinite(result):
        raise ValueError("Black-76 gamma exceeds finite arithmetic")
    return result


def vega(
    forward: float,
    strike: float,
    tau_years: float,
    volatility: float,
    discount_factor: float,
) -> float:
    _validate_diffusion_inputs(forward, strike, tau_years, volatility)
    if not isfinite(discount_factor) or discount_factor <= 0.0:
        raise ValueError("discount_factor must be finite and > 0")
    if tau_years == 0.0 or volatility == 0.0:
        return 0.0
    d1, _ = d1_d2(forward, strike, tau_years, volatility)
    result = discount_factor * forward * _pdf(d1) * sqrt(tau_years)
    if not isfinite(result):
        raise ValueError("Black-76 vega exceeds finite arithmetic")
    return result


def parity_error(
    call: float,
    put: float,
    forward: float,
    strike: float,
    discount_factor: float,
) -> float:
    values = (call, put, forward, strike, discount_factor)
    if not all(isfinite(value) for value in values):
        raise ValueError("parity inputs must be finite")
    if forward <= 0.0 or strike <= 0.0 or discount_factor <= 0.0:
        raise ValueError("forward, strike, and discount factor must be positive")
    return call - put - discount_factor * (forward - strike)


@dataclass(frozen=True, slots=True)
class Greeks:
    delta: float
    gamma: float
    vega: float
    delta_unit: Literal["DIMENSIONLESS"] = "DIMENSIONLESS"
    gamma_unit: Literal["BTC_PER_USDC"] = "BTC_PER_USDC"
    vega_unit: Literal["USDC_PER_BTC_PER_VOL_DECIMAL"] = "USDC_PER_BTC_PER_VOL_DECIMAL"
    model_id: Literal["ov1.black76.forward_option.v1"] = BLACK76_MODEL_ID


def greeks(inputs: Black76Inputs) -> Greeks:
    return Greeks(
        delta=forward_delta(
            inputs.option_type,
            inputs.forward,
            inputs.strike,
            inputs.tau_years,
            inputs.volatility,
            inputs.discount_factor,
        ),
        gamma=forward_gamma(
            inputs.forward,
            inputs.strike,
            inputs.tau_years,
            inputs.volatility,
            inputs.discount_factor,
        ),
        vega=vega(
            inputs.forward,
            inputs.strike,
            inputs.tau_years,
            inputs.volatility,
            inputs.discount_factor,
        ),
    )
