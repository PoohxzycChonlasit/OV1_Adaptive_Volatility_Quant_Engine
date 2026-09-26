from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from enum import StrEnum
from math import isfinite

from ov1.domain.enums import (
    CapabilityState,
    CapitalTier,
    DataValidity,
    DecisionAuthority,
    EvidenceTier,
    LivePromotionState,
    ModelValidity,
    NoTradeReason,
    OrderMode,
    PositionStructure,
    RiskBehavior,
    RuntimeState,
)
from ov1.domain.models import RiskDecision


def _valid_number(value: object, *, allow_zero: bool = True) -> bool:
    return (
        not isinstance(value, bool)
        and isinstance(value, (int, float))
        and isfinite(value)
        and (value >= 0 if allow_zero else value > 0)
    )


@dataclass(frozen=True)
class RiskAssessment:
    """All independent inputs required to evaluate one proposed risk increase."""

    candidate_id: str
    risk_capital: float
    final_fraction: float
    quantity: float
    runtime_state: RuntimeState | str
    data_validity: DataValidity | str
    model_validity: ModelValidity | str
    capital_tier: CapitalTier | str
    capability_state: CapabilityState | str
    evidence_tier: EvidenceTier | str
    live_promotion_state: LivePromotionState | str
    mode: OrderMode | str
    realistic_loss_per_unit: Decimal | float | int | None = None
    position_structure: PositionStructure | str = PositionStructure.LONG_PREMIUM
    behavior: RiskBehavior | str = RiskBehavior.STANDARD
    decision_authority: DecisionAuthority | str = DecisionAuthority.DETERMINISTIC
    live_trading_enabled: bool = False
    owner_live_authorized: bool = False

    def __post_init__(self) -> None:
        loss = self.realistic_loss_per_unit
        if loss is None:
            return
        if isinstance(loss, bool) or not isinstance(loss, (Decimal, int, float)):
            raise ValueError("realistic_loss_per_unit must be a finite nonnegative number")
        try:
            decimal_loss = loss if isinstance(loss, Decimal) else Decimal(str(loss))
        except (InvalidOperation, ValueError) as exc:
            raise ValueError("realistic_loss_per_unit must be a finite nonnegative number") from exc
        if not decimal_loss.is_finite() or decimal_loss < 0:
            raise ValueError("realistic_loss_per_unit must be a finite nonnegative number")
        object.__setattr__(self, "realistic_loss_per_unit", decimal_loss)

    @property
    def authorized_risk_budget(self) -> Decimal:
        """Exact decimal product risk_capital × final_fraction."""
        return Decimal(str(self.risk_capital)) * Decimal(str(self.final_fraction))

    @property
    def required_risk(self) -> Decimal | None:
        """Exact decimal product quantity × realistic loss per unit."""
        if self.realistic_loss_per_unit is None:
            return None
        return Decimal(str(self.quantity)) * Decimal(str(self.realistic_loss_per_unit))

    def to_dict(self) -> dict[str, object]:
        def value(item: object) -> object:
            return item.value if isinstance(item, StrEnum) else item

        return {
            "candidate_id": self.candidate_id,
            "risk_capital": self.risk_capital,
            "final_fraction": self.final_fraction,
            "quantity": self.quantity,
            "realistic_loss_per_unit": (
                float(self.realistic_loss_per_unit)
                if self.realistic_loss_per_unit is not None
                else None
            ),
            "runtime_state": value(self.runtime_state),
            "data_validity": value(self.data_validity),
            "model_validity": value(self.model_validity),
            "capital_tier": value(self.capital_tier),
            "capability_state": value(self.capability_state),
            "evidence_tier": value(self.evidence_tier),
            "live_promotion_state": value(self.live_promotion_state),
            "mode": value(self.mode),
            "position_structure": value(self.position_structure),
            "behavior": value(self.behavior),
            "decision_authority": value(self.decision_authority),
            "live_trading_enabled": self.live_trading_enabled,
            "owner_live_authorized": self.owner_live_authorized,
        }


def _reject(assessment: RiskAssessment, reason: NoTradeReason) -> RiskDecision:
    candidate_id = (
        assessment.candidate_id.strip()
        if isinstance(assessment.candidate_id, str)
        else "UNKNOWN_CANDIDATE"
    ) or "UNKNOWN_CANDIDATE"
    risk_capital = assessment.risk_capital
    if not _valid_number(risk_capital):
        risk_capital = 0.0
    final_fraction = assessment.final_fraction
    if not _valid_number(final_fraction):
        final_fraction = 0.0
    return RiskDecision(
        candidate_id=candidate_id,
        risk_capital=risk_capital,
        final_fraction=final_fraction,
        quantity=0.0,
        permitted=False,
        reason=reason,
    )


def _enum[EnumType: StrEnum](value: object, enum_type: type[EnumType]) -> EnumType | None:
    if not isinstance(value, str):
        return None
    try:
        return enum_type(value)
    except (TypeError, ValueError):
        return None


def evaluate_new_risk(assessment: RiskAssessment) -> RiskDecision:
    """Evaluate a proposed increase; unknown inputs always reject with zero size."""

    if not isinstance(assessment.candidate_id, str) or not assessment.candidate_id.strip():
        return _reject(assessment, NoTradeReason.INCONSISTENT_STATE)
    if not isinstance(assessment.live_trading_enabled, bool) or not isinstance(
        assessment.owner_live_authorized, bool
    ):
        return _reject(assessment, NoTradeReason.INCONSISTENT_STATE)
    if not _valid_number(assessment.risk_capital) or not _valid_number(assessment.final_fraction):
        return _reject(assessment, NoTradeReason.INCONSISTENT_STATE)

    runtime = _enum(assessment.runtime_state, RuntimeState)
    data = _enum(assessment.data_validity, DataValidity)
    model = _enum(assessment.model_validity, ModelValidity)
    capital = _enum(assessment.capital_tier, CapitalTier)
    capability = _enum(assessment.capability_state, CapabilityState)
    evidence = _enum(assessment.evidence_tier, EvidenceTier)
    promotion = _enum(assessment.live_promotion_state, LivePromotionState)
    mode = _enum(assessment.mode, OrderMode)
    structure = _enum(assessment.position_structure, PositionStructure)
    behavior = _enum(assessment.behavior, RiskBehavior)
    authority = _enum(assessment.decision_authority, DecisionAuthority)
    if any(
        value is None
        for value in (
            runtime,
            data,
            model,
            capital,
            capability,
            evidence,
            promotion,
            mode,
            structure,
            behavior,
            authority,
        )
    ):
        return _reject(assessment, NoTradeReason.UNKNOWN_STATE)

    # Capital tier is validated and retained in the assessment, but cannot grant
    # capability, evidence maturity, or permission.
    assert isinstance(runtime, RuntimeState)
    assert isinstance(data, DataValidity)
    assert isinstance(model, ModelValidity)
    assert isinstance(capability, CapabilityState)
    assert isinstance(evidence, EvidenceTier)
    assert isinstance(promotion, LivePromotionState)
    assert isinstance(mode, OrderMode)
    assert isinstance(structure, PositionStructure)
    assert isinstance(behavior, RiskBehavior)
    assert isinstance(authority, DecisionAuthority)

    if runtime is not RuntimeState.NORMAL:
        return _reject(assessment, NoTradeReason.RUNTIME_DEGRADED)
    if data is DataValidity.INVALID:
        return _reject(assessment, NoTradeReason.DATA_INVALID)
    if data is DataValidity.UNCERTAIN:
        return _reject(assessment, NoTradeReason.DATA_INCOMPLETE)
    if model is ModelValidity.INVALID:
        return _reject(assessment, NoTradeReason.MODEL_INVALID)
    if model is ModelValidity.UNCERTAIN:
        return _reject(assessment, NoTradeReason.MODEL_UNCERTAIN)
    if not _valid_number(assessment.quantity, allow_zero=False):
        if (
            isinstance(assessment.quantity, bool)
            or not isinstance(assessment.quantity, (int, float))
            or not isfinite(assessment.quantity)
        ):
            return _reject(assessment, NoTradeReason.INCONSISTENT_STATE)
        return _reject(assessment, NoTradeReason.FINAL_QUANTITY_NONPOSITIVE)
    if assessment.risk_capital == 0 or assessment.final_fraction == 0:
        return _reject(assessment, NoTradeReason.NO_RISK_BUDGET)
    loss_per_unit = assessment.realistic_loss_per_unit
    if not isinstance(loss_per_unit, Decimal) or loss_per_unit <= 0:
        return _reject(assessment, NoTradeReason.INVALID_LOSS_PER_UNIT)
    authorized_budget = assessment.authorized_risk_budget
    required_risk = assessment.required_risk
    if authorized_budget <= 0:
        return _reject(assessment, NoTradeReason.NO_RISK_BUDGET)
    if required_risk is None:
        return _reject(assessment, NoTradeReason.INVALID_LOSS_PER_UNIT)
    if required_risk > authorized_budget:
        return _reject(assessment, NoTradeReason.RISK_BUDGET_EXCEEDED)
    if structure in {
        PositionStructure.NAKED_SHORT_CALL,
        PositionStructure.NAKED_SHORT_PUT,
        PositionStructure.NAKED_SHORT_STRANGLE,
    }:
        return _reject(assessment, NoTradeReason.NAKED_SHORT_PROHIBITED)
    if behavior is not RiskBehavior.STANDARD:
        return _reject(assessment, NoTradeReason.PROHIBITED_BEHAVIOR)
    if authority is not DecisionAuthority.DETERMINISTIC:
        return _reject(assessment, NoTradeReason.LLM_AUTHORITY_FORBIDDEN)
    if capability is not CapabilityState.CAPABLE:
        return _reject(assessment, NoTradeReason.CAPABILITY_INSUFFICIENT)

    if mode is OrderMode.LIVE:
        if not assessment.owner_live_authorized:
            return _reject(assessment, NoTradeReason.OWNER_AUTHORIZATION_ABSENT)
        if not assessment.live_trading_enabled:
            return _reject(assessment, NoTradeReason.LIVE_FORBIDDEN)
        if promotion is LivePromotionState.BLOCKED:
            return _reject(assessment, NoTradeReason.EVIDENCE_TIER_INSUFFICIENT)
        if promotion is LivePromotionState.TINY_LIVE_ELIGIBLE and evidence.rank < 6:
            return _reject(assessment, NoTradeReason.EVIDENCE_TIER_INSUFFICIENT)
        if promotion is LivePromotionState.SCALED_LIVE_ELIGIBLE and evidence.rank < 7:
            return _reject(assessment, NoTradeReason.EVIDENCE_TIER_INSUFFICIENT)
        # Even a fully eligible assessment cannot execute without a reviewed adapter.
        return _reject(assessment, NoTradeReason.LIVE_EXECUTION_NOT_IMPLEMENTED)

    return RiskDecision(
        candidate_id=assessment.candidate_id,
        risk_capital=assessment.risk_capital,
        final_fraction=assessment.final_fraction,
        quantity=assessment.quantity,
        permitted=True,
        reason=None,
    )
