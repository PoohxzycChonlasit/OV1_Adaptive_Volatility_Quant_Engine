"""Typed research-only bankroll, treasury, loss, and quantity contracts."""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import ROUND_CEILING, Decimal, localcontext
from enum import StrEnum
from fractions import Fraction
from pathlib import Path
from typing import Literal, cast

import yaml  # type: ignore[import-untyped]

from ov1.domain.enums import CapitalTier
from ov1.execution.economics import (
    CostBreakdown,
    CostEvidenceSource,
    CostState,
    LegEconomics,
    MarketableFill,
    OrderSide,
    aggregate_multi_leg_economics,
)


class Currency(StrEnum):
    USD = "USD"
    USDC = "USDC"


class LossStructure(StrEnum):
    LONG_PREMIUM = "LONG_PREMIUM"
    DEFINED_RISK_SPREAD = "DEFINED_RISK_SPREAD"
    DELTA_HEDGED_GAMMA = "DELTA_HEDGED_GAMMA"


class LossEvidenceState(StrEnum):
    SYNTHETIC_SCENARIO = "SYNTHETIC_SCENARIO"
    REPLAY_OBSERVED_REFERENCE = "REPLAY_OBSERVED_REFERENCE"
    REALISTIC_LOSS_INCOMPLETE = "REALISTIC_LOSS_INCOMPLETE"


class RiskCapitalState(StrEnum):
    COMPLETE_RESEARCH_INPUT = "COMPLETE_RESEARCH_INPUT"
    RISK_CAPITAL_INCOMPLETE = "RISK_CAPITAL_INCOMPLETE"
    NO_RISK_CAPITAL = "NO_RISK_CAPITAL"


class OpenRiskState(StrEnum):
    VERIFIED_ZERO = "VERIFIED_ZERO"
    EXPOSURE_PRESENT = "EXPOSURE_PRESENT"
    UNKNOWN = "UNKNOWN"


class QuantityState(StrEnum):
    ELIGIBLE_RESEARCH_QUANTITY = "ELIGIBLE_RESEARCH_QUANTITY"
    NO_TRADE_CAPITAL_INFEASIBLE = "NO_TRADE_CAPITAL_INFEASIBLE"
    RISK_CALIBRATION_INCOMPLETE = "RISK_CALIBRATION_INCOMPLETE"
    RISK_CAPITAL_INCOMPLETE = "RISK_CAPITAL_INCOMPLETE"
    REALISTIC_LOSS_INCOMPLETE = "REALISTIC_LOSS_INCOMPLETE"


def _finite_decimal(value: object, label: str, *, nonnegative: bool = True) -> Decimal:
    if type(value) is not Decimal or not value.is_finite():
        raise ValueError(f"{label} must be a finite Decimal")
    sign, digits, exponent = value.as_tuple()
    del sign
    if (
        not isinstance(exponent, int)
        or len(digits) > 256
        or abs(exponent) > 1_000
        or (not value.is_zero() and abs(value.adjusted()) > 307)
    ):
        raise ValueError(f"{label} exceeds the bounded numeric representation")
    if nonnegative and value < 0:
        raise ValueError(f"{label} must be nonnegative")
    return value


@dataclass(frozen=True, slots=True)
class BankrollSnapshot:
    """One-currency account view; amounts are separate and are not additive by default."""

    currency: Currency
    total_strategy_nav: Decimal | None = None
    active_trading_capital: Decimal | None = None
    venue_equity: Decimal | None = None
    free_collateral: Decimal | None = None
    locked_option_value: Decimal | None = None
    hedge_reserve: Decimal | None = None
    fee_reserve: Decimal | None = None
    settlement_reserve: Decimal | None = None
    treasury_reserve: Decimal | None = None
    withdrawable_profit: Decimal | None = None
    open_risk: Decimal | None = None
    realized_pnl: Decimal | None = None
    unrealized_executable_pnl: Decimal | None = None
    high_water_mark: Decimal | None = None
    current_drawdown: Decimal | None = None
    risk_relevant_equity: Decimal | None = None
    locked_requirements: Decimal | None = None
    open_risk_state: OpenRiskState | None = None

    def __post_init__(self) -> None:
        if type(self.currency) is not Currency:
            raise ValueError("bankroll snapshot requires an explicit exact currency")
        names = (
            "total_strategy_nav",
            "active_trading_capital",
            "venue_equity",
            "free_collateral",
            "locked_option_value",
            "hedge_reserve",
            "fee_reserve",
            "settlement_reserve",
            "treasury_reserve",
            "withdrawable_profit",
            "open_risk",
            "high_water_mark",
            "risk_relevant_equity",
            "locked_requirements",
        )
        for name in names:
            value = getattr(self, name)
            if value is not None:
                _finite_decimal(value, name)
        for name in ("realized_pnl", "unrealized_executable_pnl"):
            value = getattr(self, name)
            if value is not None:
                _finite_decimal(value, name, nonnegative=False)
        if self.current_drawdown is not None:
            _finite_decimal(self.current_drawdown, "current_drawdown")
            if self.current_drawdown > 1:
                raise ValueError("current_drawdown must be within [0, 1]")
        if self.open_risk_state is not None and type(self.open_risk_state) is not OpenRiskState:
            raise ValueError("open-risk state must use its exact enum")
        if self.open_risk is None:
            if self.open_risk_state not in {None, OpenRiskState.UNKNOWN}:
                raise ValueError("open-risk state declares a value that is not supplied")
        elif self.open_risk_state is OpenRiskState.VERIFIED_ZERO:
            if self.open_risk != 0:
                raise ValueError("verified-zero open-risk state must carry an exact zero amount")
        elif self.open_risk_state is OpenRiskState.EXPOSURE_PRESENT:
            if self.open_risk <= 0:
                raise ValueError("open-risk exposure state must carry a positive amount")
        else:
            raise ValueError("known open-risk amount requires a matching declared state")
        if (
            self.total_strategy_nav is not None
            and self.withdrawable_profit is not None
            and self.withdrawable_profit > self.total_strategy_nav
        ):
            raise ValueError("withdrawable profit cannot exceed total strategy NAV")
        if (
            self.active_trading_capital is not None
            and self.total_strategy_nav is not None
            and self.active_trading_capital > self.total_strategy_nav
        ):
            raise ValueError("active trading capital cannot exceed total strategy NAV")
        if (
            self.free_collateral is not None
            and self.venue_equity is not None
            and self.free_collateral > self.venue_equity
        ):
            raise ValueError("free collateral cannot exceed venue equity")
        if self.high_water_mark is not None and self.risk_relevant_equity is not None:
            if self.high_water_mark < self.risk_relevant_equity:
                raise ValueError("high-water mark cannot be below current risk-relevant equity")
            if self.current_drawdown is not None:
                expected = (
                    (Fraction(self.high_water_mark) - Fraction(self.risk_relevant_equity))
                    / Fraction(self.high_water_mark)
                    if self.high_water_mark
                    else Fraction(0)
                )
                exponent = self.current_drawdown.as_tuple().exponent
                assert isinstance(exponent, int)
                displayed_unit = Fraction(Decimal((0, (1,), exponent)))
                if abs(Fraction(self.current_drawdown) - expected) > displayed_unit / 2:
                    raise ValueError("current drawdown does not match the declared equity basis")


@dataclass(frozen=True, slots=True)
class RiskCapitalInputs:
    """Distinct, explicitly evidenced deductions from active venue capital."""

    currency: Currency
    venue_working_capital: Decimal | None
    hedge_reserve: Decimal | None
    fee_reserve: Decimal | None
    settlement_operational_reserve: Decimal | None
    open_risk: Decimal | None
    open_risk_state: OpenRiskState
    locked_requirements: Decimal | None
    deduction_evidence_ids: tuple[
        str | None, str | None, str | None, str | None, str | None, str | None
    ]
    synthetic_scenario: bool = False

    def __post_init__(self) -> None:
        if type(self.currency) is not Currency or type(self.synthetic_scenario) is not bool:
            raise ValueError("risk-capital inputs require exact currency and scenario flag")
        if type(self.open_risk_state) is not OpenRiskState:
            raise ValueError("risk-capital inputs require an explicit open-risk state")
        for name in (
            "venue_working_capital",
            "hedge_reserve",
            "fee_reserve",
            "settlement_operational_reserve",
            "open_risk",
            "locked_requirements",
        ):
            value = getattr(self, name)
            if value is not None:
                _finite_decimal(value, name)
        if type(self.deduction_evidence_ids) is not tuple or len(self.deduction_evidence_ids) != 6:
            raise ValueError("risk-capital amounts require six explicit provenance slots")
        present = [value for value in self.deduction_evidence_ids if value is not None]
        if any(type(value) is not str or not value.strip() for value in present):
            raise ValueError("deduction evidence IDs must be nonempty strings when present")
        if len(present) != len(set(present)):
            raise ValueError(
                "one ledger item cannot be counted as multiple risk-capital deductions"
            )
        for name, evidence_id in zip(
            (
                "venue_working_capital",
                "hedge_reserve",
                "fee_reserve",
                "settlement_operational_reserve",
                "open_risk",
                "locked_requirements",
            ),
            self.deduction_evidence_ids,
            strict=True,
        ):
            if getattr(self, name) is not None and evidence_id is None:
                raise ValueError(f"known {name} requires explicit evidence provenance")
            if getattr(self, name) is None and evidence_id is not None:
                raise ValueError(f"unknown {name} cannot carry fabricated evidence provenance")
        if self.open_risk is None and self.open_risk_state is not OpenRiskState.UNKNOWN:
            raise ValueError("unknown open risk must use the UNKNOWN declared state")
        if self.open_risk is not None and self.open_risk_state is OpenRiskState.UNKNOWN:
            raise ValueError("known open risk cannot use the UNKNOWN declared state")
        if self.open_risk == 0 and self.open_risk_state is not OpenRiskState.VERIFIED_ZERO:
            raise ValueError("zero open risk requires an explicit VERIFIED_ZERO state")
        if (
            self.open_risk is not None
            and self.open_risk > 0
            and self.open_risk_state is not OpenRiskState.EXPOSURE_PRESENT
        ):
            raise ValueError("positive open risk requires an EXPOSURE_PRESENT state")


@dataclass(frozen=True, slots=True)
class RiskCapitalResult:
    state: RiskCapitalState
    currency: Currency
    amount: Decimal | None
    missing_inputs: tuple[str, ...]
    synthetic_scenario: bool
    production_eligible: Literal[False] = field(default=False, init=False)


def derive_risk_capital(inputs: RiskCapitalInputs) -> RiskCapitalResult:
    required = (
        "venue_working_capital",
        "hedge_reserve",
        "fee_reserve",
        "settlement_operational_reserve",
        "open_risk",
        "locked_requirements",
    )
    missing = tuple(name for name in required if getattr(inputs, name) is None)
    if missing:
        return RiskCapitalResult(
            RiskCapitalState.RISK_CAPITAL_INCOMPLETE,
            inputs.currency,
            None,
            missing,
            inputs.synthetic_scenario,
        )
    values = [cast(Decimal, getattr(inputs, name)) for name in required]
    capital, hedge, fees, settlement, open_risk, locked = values
    remainder = _decimal_from_fraction(
        Fraction(capital)
        - Fraction(hedge)
        - Fraction(fees)
        - Fraction(settlement)
        - Fraction(open_risk)
        - Fraction(locked)
    )
    if remainder <= 0:
        return RiskCapitalResult(
            RiskCapitalState.NO_RISK_CAPITAL,
            inputs.currency,
            Decimal(0),
            (),
            inputs.synthetic_scenario,
        )
    return RiskCapitalResult(
        RiskCapitalState.COMPLETE_RESEARCH_INPUT,
        inputs.currency,
        remainder,
        (),
        inputs.synthetic_scenario,
    )


@dataclass(frozen=True, slots=True)
class TreasurySnapshot:
    """Treasury buckets with explicit overlap semantics and no percentage policy."""

    currency: Currency
    total_strategy_nav: Decimal
    off_venue_reserve: Decimal
    venue_working_capital: Decimal
    strategy_allocation: Decimal
    hedge_reserve: Decimal
    fee_settlement_buffer: Decimal
    profit_lock: Decimal
    withdrawable_cash: Decimal
    calibration_state: Literal["UNCALIBRATED"] = "UNCALIBRATED"
    production_eligible: Literal[False] = field(default=False, init=False)

    def __post_init__(self) -> None:
        if type(self.currency) is not Currency or self.calibration_state != "UNCALIBRATED":
            raise ValueError("treasury values require currency and remain uncalibrated")
        for name in (
            "total_strategy_nav",
            "off_venue_reserve",
            "venue_working_capital",
            "strategy_allocation",
            "hedge_reserve",
            "fee_settlement_buffer",
            "profit_lock",
            "withdrawable_cash",
        ):
            _finite_decimal(getattr(self, name), name)
        if Fraction(self.off_venue_reserve) + Fraction(self.venue_working_capital) + Fraction(
            self.withdrawable_cash
        ) > Fraction(self.total_strategy_nav):
            raise ValueError("treasury cash buckets cannot exceed total strategy NAV")
        if Fraction(self.strategy_allocation) + Fraction(self.hedge_reserve) + Fraction(
            self.fee_settlement_buffer
        ) > Fraction(self.venue_working_capital):
            raise ValueError("strategy allocation and venue reserves exceed venue working capital")
        if Fraction(self.withdrawable_cash) + Fraction(self.profit_lock) > Fraction(
            self.total_strategy_nav
        ):
            raise ValueError("withdrawable cash and locked profit exceed total strategy NAV")


@dataclass(frozen=True, slots=True, init=False)
class RealisticLoss:
    structure: LossStructure
    currency: Currency
    amount_per_btc: Decimal | None
    evidence_state: LossEvidenceState
    components: tuple[tuple[str, Decimal | None], ...]
    missing_components: tuple[str, ...]
    promotion_eligible: Literal[False] = field(default=False, init=False)


def _loss(
    structure: LossStructure,
    currency: Currency,
    components: tuple[tuple[str, Decimal | None], ...],
    evidence_state: LossEvidenceState,
) -> RealisticLoss:
    if type(structure) is not LossStructure or type(currency) is not Currency:
        raise ValueError("realistic loss requires exact structure and currency types")
    if type(evidence_state) is not LossEvidenceState:
        raise ValueError("realistic loss requires an exact evidence state")
    missing = tuple(name for name, amount in components if amount is None)
    for name, amount in components:
        if amount is not None:
            _finite_decimal(amount, name)
    total = (
        None
        if missing
        else _decimal_from_fraction(
            sum((Fraction(cast(Decimal, v)) for _, v in components), Fraction(0))
        )
    )
    result = object.__new__(RealisticLoss)
    object.__setattr__(result, "structure", structure)
    object.__setattr__(result, "currency", currency)
    object.__setattr__(result, "amount_per_btc", total)
    object.__setattr__(
        result,
        "evidence_state",
        LossEvidenceState.REALISTIC_LOSS_INCOMPLETE if missing else evidence_state,
    )
    object.__setattr__(result, "components", components)
    object.__setattr__(result, "missing_components", missing)
    object.__setattr__(result, "promotion_eligible", False)
    return result


def long_premium_realistic_loss(
    *,
    currency: Currency,
    premium_debit_per_btc: Decimal | None,
    entry_execution_cost_per_btc: Decimal | None,
    modeled_exit_execution_cost_per_btc: Decimal | None,
    hedge_reserve_per_btc: Decimal | None,
    stress_reserve_per_btc: Decimal | None,
    evidence_state: LossEvidenceState,
) -> RealisticLoss:
    if evidence_state is not LossEvidenceState.SYNTHETIC_SCENARIO:
        raise ValueError(
            "direct loss vectors are synthetic; replay status requires validated 000F input"
        )
    if type(currency) is not Currency:
        raise ValueError("realistic loss requires an explicit currency")
    return _loss(
        LossStructure.LONG_PREMIUM,
        currency,
        (
            ("premium_debit_per_btc", premium_debit_per_btc),
            ("entry_execution_cost_per_btc", entry_execution_cost_per_btc),
            ("modeled_exit_execution_cost_per_btc", modeled_exit_execution_cost_per_btc),
            ("hedge_reserve_per_btc", hedge_reserve_per_btc),
            ("stress_reserve_per_btc", stress_reserve_per_btc),
        ),
        evidence_state,
    )


def defined_risk_spread_loss(
    *,
    currency: Currency,
    maximum_structure_loss_per_btc: Decimal | None,
    expected_execution_cost_per_btc: Decimal | None,
    stress_reserve_per_btc: Decimal | None,
    evidence_state: LossEvidenceState,
) -> RealisticLoss:
    if evidence_state is not LossEvidenceState.SYNTHETIC_SCENARIO:
        raise ValueError(
            "direct loss vectors are synthetic; replay status requires validated 000F input"
        )
    if type(currency) is not Currency:
        raise ValueError("realistic loss requires an explicit currency")
    return _loss(
        LossStructure.DEFINED_RISK_SPREAD,
        currency,
        (
            ("maximum_structure_loss_per_btc", maximum_structure_loss_per_btc),
            ("expected_execution_cost_per_btc", expected_execution_cost_per_btc),
            ("stress_reserve_per_btc", stress_reserve_per_btc),
        ),
        evidence_state,
    )


def delta_hedged_gamma_loss(
    *,
    currency: Currency,
    option_debit_at_risk_per_btc: Decimal | None,
    hedge_reserve_per_btc: Decimal | None,
    expected_hedge_fees_slippage_per_btc: Decimal | None,
    funding_basis_reserve_per_btc: Decimal | None,
    stress_reserve_per_btc: Decimal | None,
    evidence_state: LossEvidenceState,
) -> RealisticLoss:
    if evidence_state is not LossEvidenceState.SYNTHETIC_SCENARIO:
        raise ValueError(
            "direct loss vectors are synthetic; replay status requires validated 000F input"
        )
    if type(currency) is not Currency:
        raise ValueError("realistic loss requires an explicit currency")
    return _loss(
        LossStructure.DELTA_HEDGED_GAMMA,
        currency,
        (
            ("option_debit_at_risk_per_btc", option_debit_at_risk_per_btc),
            ("hedge_reserve_per_btc", hedge_reserve_per_btc),
            ("expected_hedge_fees_slippage_per_btc", expected_hedge_fees_slippage_per_btc),
            ("funding_basis_reserve_per_btc", funding_basis_reserve_per_btc),
            ("stress_reserve_per_btc", stress_reserve_per_btc),
        ),
        evidence_state,
    )


def realistic_loss_from_000f(
    fill: MarketableFill,
    costs: CostBreakdown,
    *,
    modeled_exit_execution_cost_per_btc: Decimal | None,
    hedge_reserve_per_btc: Decimal | None,
    stress_reserve_per_btc: Decimal | None,
) -> RealisticLoss:
    """Consume exact 000F fill/cost contracts; synthetic results stay scenario-only."""
    if type(fill) is not MarketableFill or type(costs) is not CostBreakdown:
        raise TypeError("000F loss integration requires exact minted fill and cost types")
    aggregate = aggregate_multi_leg_economics(
        (LegEconomics("bankroll-input", fill.side, fill, costs),)
    )
    if not aggregate.all_legs_full or aggregate.aggregate_total_usdc is None:
        return _loss(
            LossStructure.LONG_PREMIUM,
            Currency.USDC,
            (
                ("premium_debit_per_btc", None),
                ("entry_execution_cost_per_btc", None),
                ("modeled_exit_execution_cost_per_btc", modeled_exit_execution_cost_per_btc),
                ("hedge_reserve_per_btc", hedge_reserve_per_btc),
                ("stress_reserve_per_btc", stress_reserve_per_btc),
            ),
            LossEvidenceState.REALISTIC_LOSS_INCOMPLETE,
        )
    if (
        fill.side is not OrderSide.BUY
        or fill.filled_quantity_btc <= 0
        or fill.vwap_usdc_per_btc is None
    ):
        raise ValueError("long-premium risk requires a positive full buy fill")
    if costs.missing_components:
        return _loss(
            LossStructure.LONG_PREMIUM,
            Currency.USDC,
            (
                ("premium_debit_per_btc", None),
                ("entry_execution_cost_per_btc", None),
                ("modeled_exit_execution_cost_per_btc", modeled_exit_execution_cost_per_btc),
                ("hedge_reserve_per_btc", hedge_reserve_per_btc),
                ("stress_reserve_per_btc", stress_reserve_per_btc),
            ),
            LossEvidenceState.REALISTIC_LOSS_INCOMPLETE,
        )
    quantity = fill.filled_quantity_btc
    debit_per_btc = fill.vwap_usdc_per_btc
    with localcontext() as context:
        context.prec = 256
        context.rounding = ROUND_CEILING
        costs_per_btc = max(Decimal(0), aggregate.aggregate_total_usdc) / quantity
    source = (
        LossEvidenceState.SYNTHETIC_SCENARIO
        if fill.quote_source_kind == "SYNTHETIC_SCENARIO"
        or costs.evidence_source is not CostEvidenceSource.REPLAY_OBSERVED_BOOK
        or aggregate.evidence_state is CostState.SYNTHETIC_SCENARIO
        else LossEvidenceState.REPLAY_OBSERVED_REFERENCE
    )
    return _loss(
        LossStructure.LONG_PREMIUM,
        Currency.USDC,
        (
            ("premium_debit_per_btc", debit_per_btc),
            ("entry_execution_cost_per_btc", costs_per_btc),
            ("modeled_exit_execution_cost_per_btc", modeled_exit_execution_cost_per_btc),
            ("hedge_reserve_per_btc", hedge_reserve_per_btc),
            ("stress_reserve_per_btc", stress_reserve_per_btc),
        ),
        source,
    )


@dataclass(frozen=True, slots=True)
class QuantityResult:
    state: QuantityState
    quantity: Decimal
    risk_budget: Decimal | None
    required_loss_at_quantity: Decimal | None
    currency: Currency
    reasons: tuple[str, ...]
    quantity_unit: Literal["BTC"] = field(default="BTC", init=False)
    promotion_eligible: Literal[False] = field(default=False, init=False)


def _decimal_product_int(value: Decimal, multiplier: int) -> Decimal:
    digits = len(value.as_tuple().digits) + len(str(abs(multiplier))) + 2
    with localcontext() as context:
        context.prec = max(28, digits)
        return value * multiplier


def _decimal_from_fraction(value: Fraction) -> Decimal:
    numerator, denominator = value.numerator, value.denominator
    twos = fives = 0
    while denominator % 2 == 0:
        denominator //= 2
        twos += 1
    while denominator % 5 == 0:
        denominator //= 5
        fives += 1
    if denominator != 1:
        raise ArithmeticError("fraction is not exactly representable as a finite Decimal")
    scale = max(twos, fives)
    coefficient = numerator * (2 ** (scale - twos)) * (5 ** (scale - fives))
    sign = 1 if coefficient < 0 else 0
    digits = tuple(int(char) for char in str(abs(coefficient))) or (0,)
    return Decimal((sign, digits, -scale))


def _decimal_product(left: Decimal, right: Decimal) -> Decimal:
    return _decimal_from_fraction(Fraction(left) * Fraction(right))


def floor_quantity(
    *,
    risk_capital: RiskCapitalResult,
    final_fraction: Decimal | None,
    realistic_loss: RealisticLoss,
    quantity_step: Decimal,
    minimum_quantity: Decimal,
) -> QuantityResult:
    """Floor exact quantity to lot increments; minimum infeasibility remains zero."""
    _finite_decimal(quantity_step, "quantity_step")
    _finite_decimal(minimum_quantity, "minimum_quantity")
    if quantity_step <= 0:
        raise ValueError("quantity_step must be positive")
    if final_fraction is None:
        return QuantityResult(
            QuantityState.RISK_CALIBRATION_INCOMPLETE,
            Decimal(0),
            None,
            None,
            risk_capital.currency,
            ("FINAL_RISK_FRACTION_INCOMPLETE",),
        )
    _finite_decimal(final_fraction, "final_fraction")
    if final_fraction > 1:
        raise ValueError("final_fraction must be within [0, 1]")
    if risk_capital.state is RiskCapitalState.NO_RISK_CAPITAL or risk_capital.amount == 0:
        return QuantityResult(
            QuantityState.NO_TRADE_CAPITAL_INFEASIBLE,
            Decimal(0),
            Decimal(0),
            Decimal(0),
            risk_capital.currency,
            ("risk capital is zero after explicit deductions",),
        )
    if (
        risk_capital.amount is None
        or risk_capital.state is not RiskCapitalState.COMPLETE_RESEARCH_INPUT
    ):
        return QuantityResult(
            QuantityState.RISK_CAPITAL_INCOMPLETE,
            Decimal(0),
            None,
            None,
            risk_capital.currency,
            (risk_capital.state.value,),
        )
    if realistic_loss.amount_per_btc is None:
        return QuantityResult(
            QuantityState.REALISTIC_LOSS_INCOMPLETE,
            Decimal(0),
            None,
            None,
            risk_capital.currency,
            realistic_loss.missing_components,
        )
    if risk_capital.currency is not realistic_loss.currency or realistic_loss.amount_per_btc <= 0:
        raise ValueError("risk capital and realistic loss currency/unit must match and be positive")
    budget = _decimal_product(risk_capital.amount, final_fraction)
    steps_fraction = Fraction(budget) / (
        Fraction(realistic_loss.amount_per_btc) * Fraction(quantity_step)
    )
    steps = steps_fraction.numerator // steps_fraction.denominator
    quantity = _decimal_product_int(quantity_step, steps)
    if quantity <= 0 or quantity < minimum_quantity:
        return QuantityResult(
            QuantityState.NO_TRADE_CAPITAL_INFEASIBLE,
            Decimal(0),
            budget,
            Decimal(0),
            risk_capital.currency,
            ("exchange minimum cannot be reached within the risk budget",),
        )
    used = _decimal_product(realistic_loss.amount_per_btc, quantity)
    if Fraction(used) > Fraction(budget):
        raise ArithmeticError("exact downward quantity floor exceeded its risk budget")
    return QuantityResult(
        QuantityState.ELIGIBLE_RESEARCH_QUANTITY,
        quantity,
        budget,
        used,
        risk_capital.currency,
        ("research quantity only; never a live authorization",),
    )


def canonical_capital_tier(
    nav: Decimal,
    *,
    currency: Currency,
    tiers_path: Path | None = None,
) -> CapitalTier | None:
    """Map NAV to the repository's organizational tier table; never to a risk fraction."""
    _finite_decimal(nav, "nav")
    if type(currency) is not Currency:
        raise ValueError("capital-tier lookup requires explicit currency")
    if currency is not Currency.USD:
        raise ValueError("canonical tier thresholds are USD; USDC conversion is not configured")
    config = tiers_path or Path(__file__).resolve().parents[3] / "configs" / "bankroll_tiers.yaml"
    loaded = yaml.safe_load(config.read_text(encoding="utf-8"))
    rows = loaded.get("tiers") if isinstance(loaded, dict) else None
    if not isinstance(rows, dict):
        raise ValueError("canonical bankroll tier configuration is malformed")
    for tier in CapitalTier:
        row = rows.get(tier.value)
        if not isinstance(row, dict):
            raise ValueError(f"canonical tier {tier.value} is missing")
        lower = Decimal(str(row["min_usd"]))
        upper = None if row["max_usd_exclusive"] is None else Decimal(str(row["max_usd_exclusive"]))
        if nav >= lower and (upper is None or nav < upper):
            return tier
    return None
