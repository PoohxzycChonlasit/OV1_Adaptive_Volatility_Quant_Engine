from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum
from fractions import Fraction
from math import isfinite, nextafter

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
from ov1.domain.models import RiskDecision, has_identifier_content

# These are computational representation limits, not financial limits. They keep
# conversion and exact rational products bounded, and keep RiskDecision's public
# JSON-number fields finite and nonzero for positive inputs.
MAX_COEFFICIENT_DIGITS = 256
MAX_ABS_DECIMAL_EXPONENT = 1_000
MAX_ADJUSTED_DECIMAL_EXPONENT = 307
MAX_INTEGER_BITS = 852


class _NumericInputError(ValueError):
    def __init__(self, reason: NoTradeReason) -> None:
        self.reason = reason
        super().__init__(reason.value)


def _as_decimal(value: object) -> Decimal:
    """Parse one supported finite number without consulting Decimal context."""
    if type(value) is bool:
        raise _NumericInputError(NoTradeReason.INVALID_NUMERIC_INPUT)
    if type(value) is Decimal:
        number = value
    elif type(value) is int:
        if value.bit_length() > MAX_INTEGER_BITS:
            raise _NumericInputError(NoTradeReason.NUMERIC_RANGE_EXCEEDED)
        number = Decimal(value)
    elif type(value) is float:
        if not isfinite(value):
            raise _NumericInputError(NoTradeReason.NONFINITE_NUMERIC_INPUT)
        number = Decimal(str(value))
    else:
        raise _NumericInputError(NoTradeReason.INVALID_NUMERIC_INPUT)

    if not number.is_finite():
        raise _NumericInputError(NoTradeReason.NONFINITE_NUMERIC_INPUT)
    sign, digits, exponent = number.as_tuple()
    del sign
    if not isinstance(exponent, int):
        raise _NumericInputError(NoTradeReason.NONFINITE_NUMERIC_INPUT)
    if len(digits) > MAX_COEFFICIENT_DIGITS or abs(exponent) > MAX_ABS_DECIMAL_EXPONENT:
        raise _NumericInputError(NoTradeReason.NUMERIC_RANGE_EXCEEDED)
    if not number.is_zero():
        adjusted_exponent = len(digits) + exponent - 1
        if abs(adjusted_exponent) > MAX_ADJUSTED_DECIMAL_EXPONENT:
            raise _NumericInputError(NoTradeReason.NUMERIC_RANGE_EXCEEDED)
    return number


def _is_negative(number: Decimal) -> bool:
    return number.is_signed() and not number.is_zero()


def _decimal_product(left: Decimal, right: Decimal) -> Decimal:
    """Return the exact product by constructing its coefficient/exponent tuple."""
    left_sign, left_digits, left_exponent = left.as_tuple()
    right_sign, right_digits, right_exponent = right.as_tuple()
    if not isinstance(left_exponent, int) or not isinstance(right_exponent, int):
        raise _NumericInputError(NoTradeReason.NONFINITE_NUMERIC_INPUT)
    left_coefficient = int("".join(map(str, left_digits))) if left_digits else 0
    right_coefficient = int("".join(map(str, right_digits))) if right_digits else 0
    coefficient = left_coefficient * right_coefficient
    sign = left_sign ^ right_sign
    if coefficient == 0:
        return Decimal((sign, (0,), left_exponent + right_exponent))
    product_digits = tuple(int(digit) for digit in str(coefficient))
    return Decimal((sign, product_digits, left_exponent + right_exponent))


def _reporting_float(value: object) -> float:
    """Convert validated-range input for RiskDecision's existing JSON contract."""
    try:
        number = _as_decimal(value)
        result = float(number)
    except (_NumericInputError, OverflowError, ValueError):
        return 0.0
    return result if isfinite(result) and not _is_negative(number) else 0.0


def _approved_quantity_float(quantity: Decimal) -> float:
    """Encode a permitted quantity without rounding the serialized size upward."""
    result = float(quantity)
    if Decimal(str(result)) > quantity:
        result = nextafter(result, 0.0)
    return result


@dataclass(frozen=True)
class RiskAssessment:
    """All independent inputs required to evaluate one proposed risk increase.

    Numeric values are intentionally validated by Risk Authority rather than in
    this constructor so malformed and unsupported external values receive a
    deterministic NO_TRADE decision.
    """

    candidate_id: str
    risk_capital: Decimal | float | int
    final_fraction: Decimal | float | int
    quantity: Decimal | float | int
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

    @property
    def authorized_risk_budget(self) -> Decimal:
        """Exact context-independent product risk_capital × final_fraction."""
        return _decimal_product(_as_decimal(self.risk_capital), _as_decimal(self.final_fraction))

    @property
    def required_risk(self) -> Decimal | None:
        """Exact context-independent product quantity × realistic loss per unit."""
        if self.realistic_loss_per_unit is None:
            return None
        return _decimal_product(
            _as_decimal(self.quantity), _as_decimal(self.realistic_loss_per_unit)
        )

    def to_dict(self) -> dict[str, object]:
        def value(item: object) -> object:
            return item.value if isinstance(item, StrEnum) else item

        return {
            "candidate_id": self.candidate_id,
            "risk_capital": _reporting_float(self.risk_capital),
            "final_fraction": _reporting_float(self.final_fraction),
            "quantity": _reporting_float(self.quantity),
            "realistic_loss_per_unit": (
                _reporting_float(self.realistic_loss_per_unit)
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
        assessment.candidate_id
        if has_identifier_content(assessment.candidate_id)
        else "UNKNOWN_CANDIDATE"
    )
    return RiskDecision(
        candidate_id=candidate_id,
        risk_capital=_reporting_float(assessment.risk_capital),
        final_fraction=_reporting_float(assessment.final_fraction),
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
    """Evaluate a proposed increase; numeric failures always reject with zero size."""

    if not has_identifier_content(assessment.candidate_id):
        return _reject(assessment, NoTradeReason.INCONSISTENT_STATE)
    if not isinstance(assessment.live_trading_enabled, bool) or not isinstance(
        assessment.owner_live_authorized, bool
    ):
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

    try:
        risk_capital = _as_decimal(assessment.risk_capital)
        final_fraction = _as_decimal(assessment.final_fraction)
        quantity = _as_decimal(assessment.quantity)
        if _is_negative(risk_capital) or _is_negative(final_fraction):
            return _reject(assessment, NoTradeReason.INVALID_NUMERIC_INPUT)
        if _is_negative(quantity) or quantity.is_zero():
            return _reject(assessment, NoTradeReason.FINAL_QUANTITY_NONPOSITIVE)
        if risk_capital.is_zero() or final_fraction.is_zero():
            return _reject(assessment, NoTradeReason.NO_RISK_BUDGET)

        if assessment.realistic_loss_per_unit is None:
            return _reject(assessment, NoTradeReason.INVALID_LOSS_PER_UNIT)
        loss_per_unit = _as_decimal(assessment.realistic_loss_per_unit)
        if _is_negative(loss_per_unit) or loss_per_unit.is_zero():
            return _reject(assessment, NoTradeReason.INVALID_LOSS_PER_UNIT)

        authorized_budget = Fraction(risk_capital) * Fraction(final_fraction)
        required_risk = Fraction(quantity) * Fraction(loss_per_unit)
    except _NumericInputError as exc:
        return _reject(assessment, exc.reason)
    except Exception:
        # Inputs are bounded before rational construction; any unexpected
        # arithmetic/conversion failure is still a deterministic fail-closed result.
        return _reject(assessment, NoTradeReason.INVALID_NUMERIC_INPUT)

    if authorized_budget <= 0:
        return _reject(assessment, NoTradeReason.NO_RISK_BUDGET)
    if required_risk <= 0:
        return _reject(assessment, NoTradeReason.INVALID_NUMERIC_INPUT)
    if required_risk > authorized_budget:
        return _reject(assessment, NoTradeReason.RISK_BUDGET_EXCEEDED)

    # Capital tier is validated and retained in the assessment, but cannot grant
    # capability, evidence maturity, or permission.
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
        return _reject(assessment, NoTradeReason.LIVE_EXECUTION_NOT_IMPLEMENTED)

    return RiskDecision(
        candidate_id=assessment.candidate_id,
        risk_capital=float(risk_capital),
        final_fraction=float(final_fraction),
        quantity=_approved_quantity_float(quantity),
        permitted=True,
        reason=None,
    )
