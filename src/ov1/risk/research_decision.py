"""Non-authorizing envelope for bankroll research outputs."""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from decimal import Decimal
from enum import StrEnum
from fractions import Fraction
from typing import Literal

from ov1.domain.enums import CapabilityState, CapitalTier, EvidenceTier
from ov1.risk.bankroll import (
    InstrumentQuantityGranularity,
    QuantityResult,
    RealisticLoss,
    RiskCapitalResult,
    _IssuedResearchValue,
    _require_granularity,
    _require_quantity,
    _require_realistic_loss,
    _require_risk_capital,
    instrument_pair_identity,
)
from ov1.risk.contract_identity import canonical_snapshot_digest, make_explicit_contract_factory
from ov1.risk.money_management import (
    DrawdownGovernorResult,
    FinalFractionResult,
    FractionalKellyReference,
    KellyReference,
    RobustKellyReference,
    TailRiskResult,
    _require_final_fraction,
    drawdown_governor_identity,
    fractional_kelly_reference_identity,
    kelly_reference_identity,
    robust_kelly_reference_identity,
    tail_risk_identity,
)
from ov1.risk.ruin import RuinSimulationResult, validate_ruin_simulation_result


class BankrollDecisionState(StrEnum):
    SYNTHETIC_SIZING_REFERENCE = "SYNTHETIC_SIZING_REFERENCE"
    RISK_CALIBRATION_INCOMPLETE = "RISK_CALIBRATION_INCOMPLETE"
    NO_TRADE_CAPITAL_INFEASIBLE = "NO_TRADE_CAPITAL_INFEASIBLE"
    NO_TRADE_RISK_EVIDENCE_INSUFFICIENT = "NO_TRADE_RISK_EVIDENCE_INSUFFICIENT"
    NO_TRADE_DRAWDOWN_GOVERNOR = "NO_TRADE_DRAWDOWN_GOVERNOR"
    ELIGIBLE_RESEARCH_QUANTITY = "ELIGIBLE_RESEARCH_QUANTITY"


@dataclass(frozen=True, slots=True, init=False, eq=False, weakref_slot=True)
class BankrollResearchDecision(_IssuedResearchValue):
    state: BankrollDecisionState
    risk_capital: RiskCapitalResult
    capital_tier: CapitalTier | None
    capability_state: CapabilityState
    evidence_tier: EvidenceTier
    realistic_loss: RealisticLoss
    kelly_reference: KellyReference | None
    fractional_kelly_reference: FractionalKellyReference | None
    robust_sizing_reference: RobustKellyReference | None
    final_fraction: FinalFractionResult
    drawdown_governor: DrawdownGovernorResult | None
    tail_risk: TailRiskResult | None
    ruin_simulation: RuinSimulationResult | None
    quantity: QuantityResult
    granularity: InstrumentQuantityGranularity
    dollar_risk_budget: Decimal | None
    current_drawdown: float | None
    calibration_statuses: tuple[str, ...]
    reasons: tuple[str, ...]
    production_risk_evidence_sufficient: bool
    _factory_snapshot_digest: str = field(init=False, repr=False, compare=False)

    @property
    def production_eligible(self) -> Literal[False]:
        return False

    @property
    def identity(self) -> str:
        _require_bankroll_decision(self)
        return canonical_snapshot_digest(_decision_snapshot(self))


def _decision_snapshot(value: BankrollResearchDecision) -> tuple[object, ...]:
    if (
        type(value) is not BankrollResearchDecision
        or type(value.state) is not BankrollDecisionState
        or type(value.capability_state) is not CapabilityState
        or type(value.evidence_tier) is not EvidenceTier
        or (value.capital_tier is not None and type(value.capital_tier) is not CapitalTier)
        or type(value.production_risk_evidence_sufficient) is not bool
    ):
        raise TypeError("bankroll decision contains a noncanonical domain value")
    _require_risk_capital(value.risk_capital)
    _require_realistic_loss(value.realistic_loss)
    _require_final_fraction(value.final_fraction)
    _require_quantity(value.quantity)
    _require_granularity(value.granularity)
    expected_identities = (
        ("risk-capital", value.quantity.risk_capital_identity, value.risk_capital.identity),
        ("realistic-loss", value.quantity.realistic_loss_identity, value.realistic_loss.identity),
        ("final-fraction", value.quantity.final_fraction_identity, value.final_fraction.identity),
        (
            "instrument",
            value.quantity.instrument_identity,
            instrument_pair_identity(
                value.granularity.instrument_id, value.realistic_loss.instrument_id
            ),
        ),
        ("granularity", value.quantity.granularity_identity, value.granularity.identity),
    )
    if any(expected != actual for _, expected, actual in expected_identities):
        raise TypeError("bankroll decision children do not preserve the five-way identity contract")
    kelly_identity = (
        None if value.kelly_reference is None else kelly_reference_identity(value.kelly_reference)
    )
    fractional_kelly_identity = (
        None
        if value.fractional_kelly_reference is None
        else fractional_kelly_reference_identity(value.fractional_kelly_reference)
    )
    robust_identity = (
        None
        if value.robust_sizing_reference is None
        else robust_kelly_reference_identity(value.robust_sizing_reference)
    )
    drawdown_identity = (
        None
        if value.drawdown_governor is None
        else drawdown_governor_identity(value.drawdown_governor)
    )
    tail_identity = None if value.tail_risk is None else tail_risk_identity(value.tail_risk)
    ruin_identity = None
    if value.ruin_simulation is not None:
        validate_ruin_simulation_result(value.ruin_simulation)
        ruin_identity = value.ruin_simulation.simulation_identity
    return (
        "bankroll-research-decision/v1",
        value.state.value,
        value.risk_capital.identity,
        None if value.capital_tier is None else value.capital_tier.value,
        value.capability_state.value,
        value.evidence_tier.value,
        value.realistic_loss.identity,
        kelly_identity,
        fractional_kelly_identity,
        robust_identity,
        value.final_fraction.identity,
        drawdown_identity,
        tail_identity,
        ruin_identity,
        value.quantity.identity,
        value.granularity.identity,
        value.dollar_risk_budget,
        value.current_drawdown,
        value.calibration_statuses,
        value.reasons,
        value.production_risk_evidence_sufficient,
        False,
    )


_mint_bankroll_decision, _require_bankroll_decision = make_explicit_contract_factory(
    BankrollResearchDecision,
    "bankroll research decision",
    (
        "state",
        "risk_capital",
        "capital_tier",
        "capability_state",
        "evidence_tier",
        "realistic_loss",
        "kelly_reference",
        "fractional_kelly_reference",
        "robust_sizing_reference",
        "final_fraction",
        "drawdown_governor",
        "tail_risk",
        "ruin_simulation",
        "quantity",
        "granularity",
        "dollar_risk_budget",
        "current_drawdown",
        "calibration_statuses",
        "reasons",
        "production_risk_evidence_sufficient",
    ),
    "_factory_snapshot_digest",
    _decision_snapshot,
)


def validate_bankroll_research_decision(decision: object) -> BankrollResearchDecision:
    """Require an intact exact decision issued by the research envelope factory."""
    return _require_bankroll_decision(decision)


def make_bankroll_research_decision(
    *,
    risk_capital: RiskCapitalResult,
    capital_tier: CapitalTier | None,
    capability_state: CapabilityState,
    evidence_tier: EvidenceTier,
    realistic_loss: RealisticLoss,
    kelly_reference: KellyReference | None,
    fractional_kelly_reference: FractionalKellyReference | None,
    robust_sizing_reference: RobustKellyReference | None,
    final_fraction: FinalFractionResult,
    drawdown_governor: DrawdownGovernorResult | None,
    tail_risk: TailRiskResult | None,
    ruin_simulation: RuinSimulationResult | None,
    quantity: QuantityResult,
    granularity: InstrumentQuantityGranularity,
    current_drawdown: float | None,
    production_risk_evidence_sufficient: bool,
) -> BankrollResearchDecision:
    """Package distinct authority dimensions without granting production eligibility."""
    if (
        type(risk_capital) is not RiskCapitalResult
        or type(realistic_loss) is not RealisticLoss
        or type(final_fraction) is not FinalFractionResult
        or type(quantity) is not QuantityResult
        or type(granularity) is not InstrumentQuantityGranularity
        or type(capability_state) is not CapabilityState
        or type(evidence_tier) is not EvidenceTier
        or (capital_tier is not None and type(capital_tier) is not CapitalTier)
        or type(production_risk_evidence_sufficient) is not bool
    ):
        raise ValueError(
            "bankroll decision requires exact typed risk, capability, and evidence inputs"
        )
    _require_risk_capital(risk_capital)
    _require_realistic_loss(realistic_loss)
    _require_final_fraction(final_fraction)
    _require_quantity(quantity)
    _require_granularity(granularity)
    expected_instrument_identity = instrument_pair_identity(
        granularity.instrument_id, realistic_loss.instrument_id
    )
    expected_identities = (
        ("risk-capital", quantity.risk_capital_identity, risk_capital.identity),
        ("realistic-loss", quantity.realistic_loss_identity, realistic_loss.identity),
        ("final-fraction", quantity.final_fraction_identity, final_fraction.identity),
        ("instrument", quantity.instrument_identity, expected_instrument_identity),
        ("granularity", quantity.granularity_identity, granularity.identity),
    )
    for label, quantity_identity, supplied_identity in expected_identities:
        if quantity_identity != supplied_identity:
            raise ValueError(
                f"quantity {label} identity does not match the supplied decision input"
            )
    if current_drawdown is not None and (
        type(current_drawdown) not in {float, int}
        or not math.isfinite(current_drawdown)
        or not 0 <= current_drawdown <= 1
    ):
        raise ValueError("decision drawdown must be explicit and within [0, 1]")
    if kelly_reference is not None and type(kelly_reference) is not KellyReference:
        raise ValueError("Kelly input must remain an advisory reference")
    if (
        fractional_kelly_reference is not None
        and type(fractional_kelly_reference) is not FractionalKellyReference
    ):
        raise ValueError("fractional Kelly input must remain a scenario reference")
    if (
        robust_sizing_reference is not None
        and type(robust_sizing_reference) is not RobustKellyReference
    ):
        raise ValueError("robust sizing input must remain a scenario reference")
    if drawdown_governor is not None and type(drawdown_governor) is not DrawdownGovernorResult:
        raise ValueError("drawdown input must be a typed governor result")
    if tail_risk is not None and type(tail_risk) is not TailRiskResult:
        raise ValueError("tail-risk input must be a typed estimator result")
    if ruin_simulation is not None and type(ruin_simulation) is not RuinSimulationResult:
        raise ValueError("ruin input must be a typed simulation result")
    if ruin_simulation is not None:
        validate_ruin_simulation_result(ruin_simulation)
    if (
        quantity.currency is not risk_capital.currency
        or quantity.currency is not realistic_loss.currency
    ):
        raise ValueError("bankroll decision monetary inputs must use one explicit currency")
    if quantity.quantity > 0:
        if (
            risk_capital.amount is None
            or realistic_loss.amount_per_btc is None
            or final_fraction.value is None
            or quantity.risk_budget is None
            or quantity.required_loss_at_quantity is None
        ):
            raise ValueError("positive research quantity lacks complete supporting risk inputs")
        expected_budget = Fraction(risk_capital.amount) * Fraction(final_fraction.value)
        actual_budget = Fraction(quantity.risk_budget)
        exact_required = Fraction(quantity.quantity) * Fraction(realistic_loss.amount_per_btc)
        if (
            actual_budget != expected_budget
            or Fraction(quantity.required_loss_at_quantity) != exact_required
            or exact_required > expected_budget
        ):
            raise ValueError("research quantity is inconsistent with its budget or loss per unit")
        if drawdown_governor is None:
            raise ValueError("positive research quantity requires its explicit drawdown governor")
        drawdown_input = next(
            (item for item in final_fraction.inputs if item.name == "m_drawdown"), None
        )
        if (
            drawdown_input is None
            or drawdown_input.applicable is not True
            or drawdown_input.value != Decimal(str(drawdown_governor.multiplier))
        ):
            raise ValueError("final fraction does not preserve the supplied drawdown multiplier")
        if drawdown_governor.multiplier == 0:
            raise ValueError("zero drawdown authority cannot accompany positive research quantity")

    incomplete = (
        risk_capital.amount is None
        or realistic_loss.amount_per_btc is None
        or final_fraction.value is None
        or quantity.risk_budget is None
    )
    synthetic = (
        risk_capital.synthetic_scenario
        or realistic_loss.evidence_state.value == "SYNTHETIC_SCENARIO"
        or final_fraction.scenario_only
    )
    if incomplete:
        state = BankrollDecisionState.RISK_CALIBRATION_INCOMPLETE
    elif drawdown_governor is not None and drawdown_governor.multiplier == 0:
        state = BankrollDecisionState.NO_TRADE_DRAWDOWN_GOVERNOR
    elif quantity.quantity == 0:
        state = BankrollDecisionState.NO_TRADE_CAPITAL_INFEASIBLE
    elif synthetic:
        state = BankrollDecisionState.SYNTHETIC_SIZING_REFERENCE
    elif not production_risk_evidence_sufficient:
        state = BankrollDecisionState.NO_TRADE_RISK_EVIDENCE_INSUFFICIENT
    else:
        state = BankrollDecisionState.ELIGIBLE_RESEARCH_QUANTITY
    reasons: tuple[str, ...] = (
        f"capital_tier={capital_tier.value if capital_tier is not None else 'UNKNOWN'}",
        f"capability_state={capability_state.value}",
        f"evidence_tier={evidence_tier.value}",
        "production_eligibility=false; this result cannot authorize live or paper orders",
    )
    if not production_risk_evidence_sufficient:
        reasons += ("production risk evidence is explicitly insufficient",)
    calibration_statuses = (
        risk_capital.state.value,
        realistic_loss.evidence_state.value,
        final_fraction.state.value,
        drawdown_governor.state if drawdown_governor is not None else "DRAWDOWN_NOT_SUPPLIED",
        ruin_simulation.real_ruin_calibration_state
        if ruin_simulation is not None
        else "REAL_RUIN_CALIBRATION_INSUFFICIENT",
    )
    return _mint_bankroll_decision(
        {
            "state": state,
            "risk_capital": risk_capital,
            "capital_tier": capital_tier,
            "capability_state": capability_state,
            "evidence_tier": evidence_tier,
            "realistic_loss": realistic_loss,
            "kelly_reference": kelly_reference,
            "fractional_kelly_reference": fractional_kelly_reference,
            "robust_sizing_reference": robust_sizing_reference,
            "final_fraction": final_fraction,
            "drawdown_governor": drawdown_governor,
            "tail_risk": tail_risk,
            "ruin_simulation": ruin_simulation,
            "quantity": quantity,
            "granularity": granularity,
            "dollar_risk_budget": quantity.risk_budget,
            "current_drawdown": current_drawdown,
            "calibration_statuses": calibration_statuses,
            "reasons": reasons,
            "production_risk_evidence_sufficient": production_risk_evidence_sufficient,
        }
    )
