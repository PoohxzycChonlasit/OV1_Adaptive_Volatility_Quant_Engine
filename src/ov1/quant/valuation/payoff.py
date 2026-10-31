"""Pure terminal option payoffs and explicitly non-executable P* summaries."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, fields
from datetime import datetime, timedelta
from decimal import ROUND_HALF_EVEN, Decimal, localcontext
from enum import StrEnum
from math import isfinite, sqrt
from pathlib import Path
from threading import RLock
from typing import Literal
from weakref import WeakKeyDictionary

from ov1.quant.contracts import QUANT_TOLERANCES, CausalDataIdentity
from ov1.quant.forecasting.physical import (
    DeliveryPricePhysicalDistribution,
    PhysicalDistribution,
    require_authoritative_delivery_price_pstar,
    require_authoritative_physical_distribution,
    require_synthetic_delivery_price_pstar_for_test,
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
        if self.quantity_unit != "CONTRACTS":
            raise PayoffDomainError("quantity_unit must be 'CONTRACTS'")
        if self.contract_size_unit != "BTC_PER_CONTRACT":
            raise PayoffDomainError("contract_size_unit must be 'BTC_PER_CONTRACT'")
        if self.settlement_unit != "USDC":
            raise PayoffDomainError("settlement_unit must be 'USDC'")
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
        if self.cash_unit != "USDC":
            raise PayoffDomainError("cash_unit must be 'USDC'")
        if not self.legs:
            raise PayoffDomainError("terminal portfolio must contain at least one leg")
        if any(leg.expiry_utc != self.expiry_utc for leg in self.legs):
            raise PayoffDomainError("all option legs must share the portfolio expiry")
        if any(leg.settlement_unit != self.cash_unit for leg in self.legs):
            raise PayoffDomainError("option leg settlement currency must match portfolio cash_unit")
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
    validated = require_authoritative_physical_distribution(distribution)
    expected_expiry = validated.training_cutoff_utc + timedelta(seconds=validated.horizon_seconds)
    if (
        abs((portfolio.expiry_utc - expected_expiry).total_seconds())
        > QUANT_TOLERANCES.physical_alignment_tolerance_seconds
    ):
        raise PayoffDomainError("portfolio expiry must match the P* forecast horizon")
    scenarios = validated.terminal_prices
    weights = validated.probabilities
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
        data_identity=validated.data_identity,
        training_cutoff_utc=validated.training_cutoff_utc,
        horizon_seconds=validated.horizon_seconds,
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


BTC_USDC_OPTION_PAYOFF_MODEL_ID = "ov1.payoff.deribit_btc_usdc_linear_options.v1"
BTC_USDC_DECIMAL_PRECISION = 50


@dataclass(frozen=True, slots=True, init=False, eq=False, weakref_slot=True)
class BtcUsdcOptionContractTerms:
    """Versioned BTC linear USDC contract units loaded from the Deribit truth pack."""

    model_id: str
    truth_pack_version: str
    truth_pack_sha256: str
    contract_multiplier_btc_per_contract: Decimal
    price_unit: str
    quantity_unit: str
    payout_currency: str
    settlement_treatment: str
    decimal_precision: int
    decimal_rounding: str

    def __init__(self, *_args: object, **_kwargs: object) -> None:
        raise TypeError("BTC-USDC payoff terms are loaded from the validated Deribit truth pack")


@dataclass(frozen=True, slots=True)
class BtcUsdcOptionLeg:
    option_type: OptionType
    strike_usdc_per_btc: Decimal
    quantity_contracts: Decimal
    expiry_utc: datetime
    contract_terms: BtcUsdcOptionContractTerms

    def __post_init__(self) -> None:
        if self.option_type not in ("call", "put"):
            raise PayoffDomainError("option_type must be 'call' or 'put'")
        _require_decimal_positive(self.strike_usdc_per_btc, "strike_usdc_per_btc")
        _require_decimal_positive(self.quantity_contracts, "quantity_contracts")
        _require_utc(self.expiry_utc)
        _require_btc_usdc_option_terms(self.contract_terms)


@dataclass(frozen=True, slots=True)
class BtcUsdcTerminalPortfolio:
    legs: tuple[BtcUsdcOptionLeg, ...]
    expiry_utc: datetime
    contract_terms: BtcUsdcOptionContractTerms

    def __post_init__(self) -> None:
        _require_utc(self.expiry_utc)
        _require_btc_usdc_option_terms(self.contract_terms)
        if type(self.legs) is not tuple or not self.legs:
            raise PayoffDomainError(
                "BTC-USDC terminal portfolio requires an exact nonempty leg tuple"
            )
        for leg in self.legs:
            if type(leg) is not BtcUsdcOptionLeg:
                raise PayoffDomainError("BTC-USDC portfolio contains an unsupported leg type")
            if leg.expiry_utc != self.expiry_utc or leg.contract_terms is not self.contract_terms:
                raise PayoffDomainError("all legs must share exact expiry and contract terms")


@dataclass(frozen=True, slots=True)
class DeliveryPricePayoffSummary:
    expected_physical_terminal_payout_usdc: Decimal
    scenario_terminal_payouts_usdc: tuple[Decimal, ...]
    scenario_probabilities: tuple[Decimal, ...]
    scenario_count: int
    target_expiry_utc: datetime
    pstar_model_id: str
    payoff_model_id: str
    authority_scope: Literal["OFFICIAL_EVIDENCE_BACKED", "SYNTHETIC_TEST_ONLY"]
    result_label: Literal["EXPECTED_PHYSICAL_TERMINAL_PAYOUT"] = "EXPECTED_PHYSICAL_TERMINAL_PAYOUT"
    settlement_treatment: Literal["LEDGER_INTERMEDIATE_NOT_MODELED"] = (
        "LEDGER_INTERMEDIATE_NOT_MODELED"
    )
    entry_debit_subtracted: Literal[False] = False
    execution_costs_included: Literal[False] = False
    execution_validated: Literal[False] = False


_option_terms_lock = RLock()
_issued_option_terms: WeakKeyDictionary[BtcUsdcOptionContractTerms, tuple[object, ...]] = (
    WeakKeyDictionary()
)


def load_btc_usdc_option_contract_terms(truth_pack_path: Path) -> BtcUsdcOptionContractTerms:
    """Load the one-BTC-per-contract and two-stage economics from current canonical facts."""
    from ov1.market.deribit.truth import fact_by_id, load_truth_pack

    pack = load_truth_pack(truth_pack_path)
    contract = fact_by_id(pack, "option.contract_size")
    two_stage = fact_by_id(pack, "settlement.two_stage")
    final_delivery = fact_by_id(pack, "settlement.final_delivery")
    if not isinstance(two_stage.value, dict) or not isinstance(final_delivery.value, dict):
        raise PayoffDomainError("Deribit truth lacks typed BTC-USDC settlement terms")
    if (
        contract.product_scope != "BTC Linear USDC Options"
        or contract.value != 1
        or contract.unit != "BTC per contract"
        or two_stage.value.get("economic_result") != "cash equivalent intrinsic value"
        or two_stage.value.get("mechanics")
        != [
            "option settles into matching expiry future at strike",
            "future immediately cash settles in USDC",
        ]
        or final_delivery.value.get("economic_result") != "USDC cash equivalent"
    ):
        raise PayoffDomainError(
            "Deribit truth does not support the BTC-USDC intrinsic payout mapping"
        )
    truth_bytes = truth_pack_path.read_bytes()
    terms = object.__new__(BtcUsdcOptionContractTerms)
    values: dict[str, object] = {
        "model_id": BTC_USDC_OPTION_PAYOFF_MODEL_ID,
        "truth_pack_version": pack.truth_pack_version,
        "truth_pack_sha256": hashlib.sha256(truth_bytes).hexdigest(),
        "contract_multiplier_btc_per_contract": Decimal("1"),
        "price_unit": "USDC_PER_BTC",
        "quantity_unit": "CONTRACTS",
        "payout_currency": "USDC",
        "settlement_treatment": "LEDGER_INTERMEDIATE_NOT_MODELED",
        "decimal_precision": BTC_USDC_DECIMAL_PRECISION,
        "decimal_rounding": ROUND_HALF_EVEN,
    }
    for name, value in values.items():
        object.__setattr__(terms, name, value)
    with _option_terms_lock:
        _issued_option_terms[terms] = _option_terms_snapshot(terms)
    return terms


def btc_usdc_option_terminal_payoff_usdc(
    option_type: OptionType,
    delivery_price_usdc_per_btc: Decimal,
    strike_usdc_per_btc: Decimal,
    quantity_contracts: Decimal,
    contract_terms: BtcUsdcOptionContractTerms,
) -> Decimal:
    """Return exact linear USDC intrinsic payout before premium or execution costs."""
    _require_btc_usdc_option_terms(contract_terms)
    _require_decimal_positive(delivery_price_usdc_per_btc, "delivery_price_usdc_per_btc")
    _require_decimal_positive(strike_usdc_per_btc, "strike_usdc_per_btc")
    _require_decimal_positive(quantity_contracts, "quantity_contracts")
    if option_type not in ("call", "put"):
        raise PayoffDomainError("option_type must be 'call' or 'put'")
    with localcontext() as context:
        context.prec = contract_terms.decimal_precision
        context.rounding = contract_terms.decimal_rounding
        if option_type == "call":
            intrinsic = max(delivery_price_usdc_per_btc - strike_usdc_per_btc, Decimal(0))
        else:
            intrinsic = max(strike_usdc_per_btc - delivery_price_usdc_per_btc, Decimal(0))
        return intrinsic * quantity_contracts * contract_terms.contract_multiplier_btc_per_contract


def btc_usdc_portfolio_terminal_payoff_usdc(
    portfolio: BtcUsdcTerminalPortfolio,
    delivery_price_usdc_per_btc: Decimal,
) -> Decimal:
    portfolio = _require_btc_usdc_portfolio(portfolio)
    _require_decimal_positive(delivery_price_usdc_per_btc, "delivery_price_usdc_per_btc")
    with localcontext() as context:
        context.prec = portfolio.contract_terms.decimal_precision
        context.rounding = portfolio.contract_terms.decimal_rounding
        return sum(
            (
                btc_usdc_option_terminal_payoff_usdc(
                    leg.option_type,
                    delivery_price_usdc_per_btc,
                    leg.strike_usdc_per_btc,
                    leg.quantity_contracts,
                    leg.contract_terms,
                )
                for leg in portfolio.legs
            ),
            Decimal(0),
        )


def summarize_official_delivery_terminal_payout(
    portfolio: BtcUsdcTerminalPortfolio,
    distribution: DeliveryPricePhysicalDistribution,
) -> DeliveryPricePayoffSummary:
    pstar = require_authoritative_delivery_price_pstar(distribution)
    return _summarize_delivery_terminal_payout(
        portfolio,
        pstar,
        authority_scope="OFFICIAL_EVIDENCE_BACKED",
    )


def summarize_synthetic_delivery_terminal_payout_for_test(
    portfolio: BtcUsdcTerminalPortfolio,
    distribution: DeliveryPricePhysicalDistribution,
) -> DeliveryPricePayoffSummary:
    pstar = require_synthetic_delivery_price_pstar_for_test(distribution)
    return _summarize_delivery_terminal_payout(
        portfolio,
        pstar,
        authority_scope="SYNTHETIC_TEST_ONLY",
    )


def _summarize_delivery_terminal_payout(
    portfolio: BtcUsdcTerminalPortfolio,
    distribution: DeliveryPricePhysicalDistribution,
    *,
    authority_scope: Literal["OFFICIAL_EVIDENCE_BACKED", "SYNTHETIC_TEST_ONLY"],
) -> DeliveryPricePayoffSummary:
    portfolio = _require_btc_usdc_portfolio(portfolio)
    if portfolio.expiry_utc != distribution.target_expiry_utc:
        raise PayoffDomainError("portfolio expiry must equal the delivery P* target expiry exactly")
    if len(distribution.delivery_price_scenarios) != len(distribution.scenario_probabilities):
        raise PayoffDomainError("delivery P* scenarios and probabilities have different lengths")
    if (
        not distribution.delivery_price_scenarios
        or any(
            type(value) is not Decimal or not value.is_finite() or value <= 0
            for value in distribution.delivery_price_scenarios
        )
        or any(
            type(value) is not Decimal or not value.is_finite() or value < 0
            for value in distribution.scenario_probabilities
        )
    ):
        raise PayoffDomainError("delivery P* scenarios or probabilities are invalid")
    with localcontext() as context:
        context.prec = portfolio.contract_terms.decimal_precision
        context.rounding = portfolio.contract_terms.decimal_rounding
        if sum(distribution.scenario_probabilities, Decimal(0)) != Decimal(1):
            raise PayoffDomainError("delivery P* scenario probabilities must sum to one")
        payouts = tuple(
            btc_usdc_portfolio_terminal_payoff_usdc(portfolio, price)
            for price in distribution.delivery_price_scenarios
        )
        expected = sum(
            (
                payout * probability
                for payout, probability in zip(
                    payouts, distribution.scenario_probabilities, strict=True
                )
            ),
            Decimal(0),
        )
    if not expected.is_finite():
        raise PayoffDomainError("expected delivery payout exceeds Decimal arithmetic")
    return DeliveryPricePayoffSummary(
        expected_physical_terminal_payout_usdc=expected,
        scenario_terminal_payouts_usdc=payouts,
        scenario_probabilities=distribution.scenario_probabilities,
        scenario_count=len(payouts),
        target_expiry_utc=distribution.target_expiry_utc,
        pstar_model_id=distribution.model_id,
        payoff_model_id=BTC_USDC_OPTION_PAYOFF_MODEL_ID,
        authority_scope=authority_scope,
    )


def _require_btc_usdc_option_terms(value: object) -> BtcUsdcOptionContractTerms:
    if type(value) is not BtcUsdcOptionContractTerms:
        raise TypeError("payoff requires exact truth-pack-issued BTC-USDC contract terms")
    terms = value
    with _option_terms_lock:
        issued = _issued_option_terms.get(terms)
    if issued is None or _option_terms_snapshot(terms) != issued:
        raise TypeError("BTC-USDC option terms lack intact truth-pack authority")
    return terms


def _option_terms_snapshot(value: BtcUsdcOptionContractTerms) -> tuple[object, ...]:
    return tuple(object.__getattribute__(value, item.name) for item in fields(value))


def _require_btc_usdc_portfolio(value: object) -> BtcUsdcTerminalPortfolio:
    if type(value) is not BtcUsdcTerminalPortfolio:
        raise TypeError("terminal payout requires a BTC-USDC portfolio")
    portfolio = value
    _require_btc_usdc_option_terms(portfolio.contract_terms)
    _require_utc(portfolio.expiry_utc)
    if type(portfolio.legs) is not tuple or not portfolio.legs:
        raise PayoffDomainError("BTC-USDC terminal portfolio requires an exact nonempty leg tuple")
    for leg in portfolio.legs:
        if type(leg) is not BtcUsdcOptionLeg:
            raise PayoffDomainError("BTC-USDC portfolio contains an unsupported leg type")
        if leg.option_type not in ("call", "put"):
            raise PayoffDomainError("option_type must be 'call' or 'put'")
        _require_decimal_positive(leg.strike_usdc_per_btc, "strike_usdc_per_btc")
        _require_decimal_positive(leg.quantity_contracts, "quantity_contracts")
        _require_utc(leg.expiry_utc)
        _require_btc_usdc_option_terms(leg.contract_terms)
        if (
            leg.expiry_utc != portfolio.expiry_utc
            or leg.contract_terms is not portfolio.contract_terms
        ):
            raise PayoffDomainError("all legs must share exact expiry and contract terms")
    return portfolio


def _require_decimal_positive(value: Decimal, field_name: str) -> None:
    if type(value) is not Decimal or not value.is_finite() or value <= 0:
        raise PayoffDomainError(f"{field_name} must be an exact finite positive Decimal")
