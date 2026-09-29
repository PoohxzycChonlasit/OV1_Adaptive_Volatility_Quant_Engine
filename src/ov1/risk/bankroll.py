"""Typed research-only bankroll, treasury, loss, and quantity contracts."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from datetime import datetime
from decimal import ROUND_CEILING, Decimal, localcontext
from enum import StrEnum
from fractions import Fraction
from pathlib import Path
from typing import Any, Literal, cast

import yaml  # type: ignore[import-untyped]

from ov1.domain.enums import CapitalTier
from ov1.execution.economics import (
    CostBreakdown,
    CostEvidenceSource,
    CostState,
    ExecutionQuote,
    LegEconomics,
    MarketableFill,
    OrderSide,
    _detached_snapshot,
    aggregate_multi_leg_economics,
)
from ov1.market.data import NormalizedInstrument
from ov1.market.deribit.truth import fact_by_id, load_truth_pack
from ov1.market.normalize import AuthoritativeCausalView, _VerifiedReplaySessionAPI
from ov1.quant.contracts import causal_identity, causal_identity_snapshot, require_causal_view
from ov1.risk.contract_identity import canonical_snapshot_digest, make_explicit_contract_factory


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
    SYNTHETIC_SCENARIO_QUANTITY = "SYNTHETIC_SCENARIO_QUANTITY"
    NO_TRADE_CAPITAL_INFEASIBLE = "NO_TRADE_CAPITAL_INFEASIBLE"
    RISK_CALIBRATION_INCOMPLETE = "RISK_CALIBRATION_INCOMPLETE"
    RISK_CAPITAL_INCOMPLETE = "RISK_CAPITAL_INCOMPLETE"
    REALISTIC_LOSS_INCOMPLETE = "REALISTIC_LOSS_INCOMPLETE"


class AuthorityEvidenceState(StrEnum):
    SYNTHETIC_REFERENCE = "SYNTHETIC_REFERENCE"
    REPLAY_BOUND_RESEARCH_REFERENCE = "REPLAY_BOUND_RESEARCH_REFERENCE"


class _IssuedResearchValue:
    """Base for values produced by supported domain factories.

    Issuance tracking supports correctness and mutation detection; it does not
    secure the process against arbitrary code already executing in OV1.
    """

    __slots__ = ()

    def __init__(self, *_args: object, **_kwargs: object) -> None:
        raise TypeError("research authority values are issued by validated module factories")

    def __copy__(self) -> object:
        raise TypeError("issued research authority cannot be copied")

    def __deepcopy__(self, _memo: dict[int, object]) -> object:
        raise TypeError("issued research authority cannot be copied")

    def __reduce__(self) -> Any:
        raise TypeError("issued research authority cannot be serialized")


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
            self.total_strategy_nav is not None
            and self.venue_equity is not None
            and self.venue_equity > self.total_strategy_nav
        ):
            raise ValueError("venue equity cannot exceed total strategy NAV")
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

    @property
    def content_identity(self) -> str:
        return canonical_snapshot_digest(_bankroll_snapshot(self))


def _bankroll_snapshot(value: BankrollSnapshot) -> tuple[object, ...]:
    if type(value) is not BankrollSnapshot or type(value.currency) is not Currency:
        raise TypeError("bankroll identity requires the exact canonical snapshot type")
    if value.open_risk_state is not None and type(value.open_risk_state) is not OpenRiskState:
        raise TypeError("bankroll identity requires the exact open-risk state")
    return (
        "bankroll-snapshot/v1",
        value.currency.value,
        value.total_strategy_nav,
        value.active_trading_capital,
        value.venue_equity,
        value.free_collateral,
        value.locked_option_value,
        value.hedge_reserve,
        value.fee_reserve,
        value.settlement_reserve,
        value.treasury_reserve,
        value.withdrawable_profit,
        value.open_risk,
        value.realized_pnl,
        value.unrealized_executable_pnl,
        value.high_water_mark,
        value.current_drawdown,
        value.risk_relevant_equity,
        value.locked_requirements,
        None if value.open_risk_state is None else value.open_risk_state.value,
    )


@dataclass(frozen=True, slots=True)
class RiskCapitalInputs:
    """Explicit synthetic values used only for deterministic reference arithmetic."""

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
    synthetic_scenario: bool = True

    def __post_init__(self) -> None:
        if type(self.currency) is not Currency or self.synthetic_scenario is not True:
            raise ValueError("caller-created risk-capital inputs are synthetic references only")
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
class RiskCapitalInputSnapshot:
    """Detached input content captured when research risk capital is derived."""

    currency: Currency
    evidence_state: AuthorityEvidenceState
    bankroll_snapshot_identity: str | None
    treasury_snapshot_identity: str | None
    capital_base: Decimal | None
    deductions: tuple[tuple[str, Decimal | None, str | None], ...]
    open_risk_state: OpenRiskState | None
    state: RiskCapitalState
    amount: Decimal | None

    @property
    def identity(self) -> str:
        return canonical_snapshot_digest(_risk_capital_input_snapshot(self))


def _risk_capital_input_snapshot(value: RiskCapitalInputSnapshot) -> tuple[object, ...]:
    if (
        type(value) is not RiskCapitalInputSnapshot
        or type(value.currency) is not Currency
        or type(value.evidence_state) is not AuthorityEvidenceState
        or type(value.state) is not RiskCapitalState
        or (value.open_risk_state is not None and type(value.open_risk_state) is not OpenRiskState)
    ):
        raise TypeError("risk-capital snapshot contains a noncanonical domain value")
    return (
        "risk-capital-input/v1",
        value.currency.value,
        value.evidence_state.value,
        value.bankroll_snapshot_identity,
        value.treasury_snapshot_identity,
        value.capital_base,
        value.deductions,
        None if value.open_risk_state is None else value.open_risk_state.value,
        value.state.value,
        value.amount,
    )


@dataclass(frozen=True, slots=True, init=False, eq=False, weakref_slot=True)
class RiskCapitalResult(_IssuedResearchValue):
    state: RiskCapitalState
    currency: Currency
    amount: Decimal | None
    missing_inputs: tuple[str, ...]
    evidence_state: AuthorityEvidenceState
    input_snapshot: RiskCapitalInputSnapshot
    _factory_snapshot_digest: str = field(init=False, repr=False, compare=False)

    @property
    def synthetic_scenario(self) -> bool:
        _require_risk_capital(self)
        return self.evidence_state is AuthorityEvidenceState.SYNTHETIC_REFERENCE

    @property
    def production_eligible(self) -> Literal[False]:
        return False

    @property
    def identity(self) -> str:
        _require_risk_capital(self)
        return self.input_snapshot.identity


def _risk_capital_result_snapshot(value: RiskCapitalResult) -> tuple[object, ...]:
    if (
        type(value) is not RiskCapitalResult
        or type(value.state) is not RiskCapitalState
        or type(value.currency) is not Currency
        or type(value.evidence_state) is not AuthorityEvidenceState
        or type(value.input_snapshot) is not RiskCapitalInputSnapshot
    ):
        raise TypeError("risk-capital result contains a noncanonical domain value")
    return (
        "risk-capital-result/v1",
        value.state.value,
        value.currency.value,
        value.amount,
        value.missing_inputs,
        value.evidence_state.value,
        value.input_snapshot.identity,
    )


_mint_risk_capital, _require_risk_capital = make_explicit_contract_factory(
    RiskCapitalResult,
    "risk capital",
    ("state", "currency", "amount", "missing_inputs", "evidence_state", "input_snapshot"),
    "_factory_snapshot_digest",
    _risk_capital_result_snapshot,
)


def _calculate_risk_capital(
    *,
    currency: Currency,
    values_by_name: dict[str, Decimal | None],
    evidence_ids: tuple[str, str, str, str, str, str],
    bankroll_identity: str | None,
    treasury_identity: str | None,
    open_risk_state: OpenRiskState | None = None,
    additional_missing: tuple[str, ...] = (),
) -> RiskCapitalResult:
    required = (
        "venue_working_capital",
        "hedge_reserve",
        "fee_reserve",
        "settlement_operational_reserve",
        "open_risk",
        "locked_requirements",
    )
    missing = tuple(
        dict.fromkeys(
            tuple(name for name in required if values_by_name[name] is None) + additional_missing
        )
    )
    amount: Decimal | None = None
    state = RiskCapitalState.RISK_CAPITAL_INCOMPLETE
    if missing:
        pass
    else:
        capital, hedge, fees, settlement, open_risk, locked = (
            cast(Decimal, values_by_name[name]) for name in required
        )
        remainder = _decimal_from_fraction(
            Fraction(capital)
            - Fraction(hedge)
            - Fraction(fees)
            - Fraction(settlement)
            - Fraction(open_risk)
            - Fraction(locked)
        )
        if remainder <= 0:
            state = RiskCapitalState.NO_RISK_CAPITAL
            amount = Decimal(0)
        else:
            state = RiskCapitalState.COMPLETE_RESEARCH_INPUT
            amount = remainder
    evidence_state = AuthorityEvidenceState.SYNTHETIC_REFERENCE
    snapshot = RiskCapitalInputSnapshot(
        currency,
        evidence_state,
        bankroll_identity,
        treasury_identity,
        values_by_name["venue_working_capital"],
        tuple(
            (name, values_by_name[name], evidence_ids[index]) for index, name in enumerate(required)
        ),
        open_risk_state,
        state,
        amount,
    )
    return _mint_risk_capital(
        {
            "state": state,
            "currency": currency,
            "amount": amount,
            "missing_inputs": missing,
            "evidence_state": evidence_state,
            "input_snapshot": snapshot,
        }
    )


def derive_synthetic_risk_capital(inputs: RiskCapitalInputs) -> RiskCapitalResult:
    """Derive a visibly synthetic reference from caller-provided math fixtures."""
    if type(inputs) is not RiskCapitalInputs:
        raise TypeError("synthetic risk-capital derivation requires exact RiskCapitalInputs")
    names = (
        "venue_working_capital",
        "hedge_reserve",
        "fee_reserve",
        "settlement_operational_reserve",
        "open_risk",
        "locked_requirements",
    )
    values = {name: getattr(inputs, name) for name in names}
    ids = cast(tuple[str, str, str, str, str, str], inputs.deduction_evidence_ids)
    return _calculate_risk_capital(
        currency=inputs.currency,
        values_by_name=values,
        evidence_ids=ids,
        bankroll_identity=None,
        treasury_identity=None,
        open_risk_state=inputs.open_risk_state,
    )


def derive_risk_capital(
    bankroll: BankrollSnapshot, treasury: TreasurySnapshot
) -> RiskCapitalResult:
    """Derive a research reference from one cross-validated bankroll/treasury pair.

    The repository currently has no authenticated account-state issuer. Even a
    consistent caller-provided pair therefore remains explicitly synthetic.
    """
    if type(bankroll) is not BankrollSnapshot or type(treasury) is not TreasurySnapshot:
        raise TypeError("risk capital requires exact bankroll and treasury snapshots")
    if bankroll.currency is not treasury.currency:
        raise ValueError("bankroll and treasury snapshots must use the same currency")
    if (
        bankroll.total_strategy_nav is not None
        and treasury.total_strategy_nav != bankroll.total_strategy_nav
    ):
        raise ValueError("bankroll and treasury NAV must be present and match exactly")
    if bankroll.venue_equity is not None and treasury.venue_working_capital > bankroll.venue_equity:
        raise ValueError("treasury working capital exceeds bankroll venue equity")
    if (
        bankroll.active_trading_capital is not None
        and treasury.venue_working_capital > bankroll.active_trading_capital
    ):
        raise ValueError("treasury working capital exceeds active trading capital")
    if (
        bankroll.total_strategy_nav is not None
        and treasury.venue_working_capital > bankroll.total_strategy_nav
    ):
        raise ValueError("treasury working capital exceeds total strategy NAV")

    fees = bankroll.fee_reserve
    settlement = bankroll.settlement_reserve
    hedge = treasury.hedge_reserve
    open_risk = bankroll.open_risk
    locked = bankroll.locked_requirements
    if bankroll.hedge_reserve is not None and bankroll.hedge_reserve != treasury.hedge_reserve:
        raise ValueError("bankroll and treasury hedge reserve views conflict")
    if (
        fees is not None
        and settlement is not None
        and fees + settlement != treasury.fee_settlement_buffer
    ):
        raise ValueError("treasury fee/settlement buffer conflicts with its bankroll views")
    values_by_name: dict[str, Decimal | None] = {
        "venue_working_capital": treasury.venue_working_capital,
        "hedge_reserve": hedge,
        "fee_reserve": fees,
        "settlement_operational_reserve": settlement,
        "open_risk": open_risk,
        "locked_requirements": locked,
    }
    names = tuple(values_by_name)
    evidence_ids = cast(
        tuple[str, str, str, str, str, str],
        tuple(f"{bankroll.content_identity}:{treasury.content_identity}:{name}" for name in names),
    )
    return _calculate_risk_capital(
        currency=bankroll.currency,
        values_by_name=values_by_name,
        evidence_ids=evidence_ids,
        bankroll_identity=bankroll.content_identity,
        treasury_identity=treasury.content_identity,
        open_risk_state=bankroll.open_risk_state,
        additional_missing=tuple(
            name
            for name, absent in (
                ("bankroll.total_strategy_nav", bankroll.total_strategy_nav is None),
                ("bankroll.venue_equity", bankroll.venue_equity is None),
            )
            if absent
        ),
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

    @property
    def content_identity(self) -> str:
        return canonical_snapshot_digest(_treasury_snapshot(self))


def _treasury_snapshot(value: TreasurySnapshot) -> tuple[object, ...]:
    if type(value) is not TreasurySnapshot or type(value.currency) is not Currency:
        raise TypeError("treasury identity requires the exact canonical snapshot type")
    if value.calibration_state != "UNCALIBRATED" or value.production_eligible is not False:
        raise TypeError("treasury identity requires its fixed nonproduction state")
    return (
        "treasury-snapshot/v1",
        value.currency.value,
        value.total_strategy_nav,
        value.off_venue_reserve,
        value.venue_working_capital,
        value.strategy_allocation,
        value.hedge_reserve,
        value.fee_settlement_buffer,
        value.profit_lock,
        value.withdrawable_cash,
        value.calibration_state,
        value.production_eligible,
    )


@dataclass(frozen=True, slots=True, init=False, eq=False, weakref_slot=True)
class RealisticLoss(_IssuedResearchValue):
    structure: LossStructure
    currency: Currency
    amount_per_btc: Decimal | None
    evidence_state: LossEvidenceState
    components: tuple[tuple[str, Decimal | None], ...]
    missing_components: tuple[str, ...]
    instrument_id: str | None
    source_identity: str | None
    _factory_snapshot_digest: str = field(init=False, repr=False, compare=False)

    @property
    def promotion_eligible(self) -> Literal[False]:
        return False

    @property
    def identity(self) -> str:
        _require_realistic_loss(self)
        return canonical_snapshot_digest(_realistic_loss_snapshot(self))


def _realistic_loss_snapshot(value: RealisticLoss) -> tuple[object, ...]:
    if (
        type(value) is not RealisticLoss
        or type(value.structure) is not LossStructure
        or type(value.currency) is not Currency
        or type(value.evidence_state) is not LossEvidenceState
    ):
        raise TypeError("realistic-loss result contains a noncanonical domain value")
    return (
        "realistic-loss/v1",
        value.structure.value,
        value.currency.value,
        value.amount_per_btc,
        value.evidence_state.value,
        value.components,
        value.missing_components,
        value.instrument_id,
        value.source_identity,
    )


_mint_realistic_loss, _require_realistic_loss = make_explicit_contract_factory(
    RealisticLoss,
    "realistic loss",
    (
        "structure",
        "currency",
        "amount_per_btc",
        "evidence_state",
        "components",
        "missing_components",
        "instrument_id",
        "source_identity",
    ),
    "_factory_snapshot_digest",
    _realistic_loss_snapshot,
)


def _loss(
    structure: LossStructure,
    currency: Currency,
    components: tuple[tuple[str, Decimal | None], ...],
    evidence_state: LossEvidenceState,
    *,
    instrument_id: str | None = None,
    source_identity: str | None = None,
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
    if instrument_id is not None and (type(instrument_id) is not str or not instrument_id.strip()):
        raise ValueError("realistic-loss instrument identity must be nonempty when present")
    if source_identity is not None and (type(source_identity) is not str or not source_identity):
        raise ValueError("realistic-loss source identity must be nonempty when present")
    return _mint_realistic_loss(
        {
            "structure": structure,
            "currency": currency,
            "amount_per_btc": total,
            "evidence_state": (
                LossEvidenceState.REALISTIC_LOSS_INCOMPLETE if missing else evidence_state
            ),
            "components": components,
            "missing_components": missing,
            "instrument_id": instrument_id,
            "source_identity": source_identity,
        }
    )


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
            instrument_id=fill.instrument_id,
            source_identity=_detached_snapshot(fill, MarketableFill, "000F marketable fill").digest,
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
            instrument_id=fill.instrument_id,
            source_identity=_detached_snapshot(fill, MarketableFill, "000F marketable fill").digest,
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
        instrument_id=fill.instrument_id,
        source_identity=_detached_snapshot(fill, MarketableFill, "000F marketable fill").digest,
    )


class GranularityEvidenceState(StrEnum):
    REPLAY_BOUND_INSTRUMENT_TRUTH = "REPLAY_BOUND_INSTRUMENT_TRUTH"
    SYNTHETIC_SCENARIO = "SYNTHETIC_SCENARIO"


@dataclass(frozen=True, slots=True, init=False, eq=False, weakref_slot=True)
class InstrumentQuantityGranularity(_IssuedResearchValue):
    instrument_id: str
    quantity_unit: Literal["BTC"]
    quantity_step: Decimal
    minimum_quantity: Decimal
    evidence_state: GranularityEvidenceState
    scenario_id: str | None
    replay_identity: str | None
    instrument_record_id: str | None
    instrument_sequence: int | None
    observed_at_utc: object | None
    instrument_state: str
    contract_size_btc_per_contract: Decimal | None
    market_truth_version: str | None
    market_truth_identity: str | None
    _factory_snapshot_digest: str = field(init=False, repr=False, compare=False)

    @property
    def identity(self) -> str:
        _require_granularity(self)
        return canonical_snapshot_digest(_granularity_snapshot(self))


def _granularity_snapshot(value: InstrumentQuantityGranularity) -> tuple[object, ...]:
    if (
        type(value) is not InstrumentQuantityGranularity
        or type(value.evidence_state) is not GranularityEvidenceState
    ):
        raise TypeError("granularity result contains a noncanonical domain value")
    if value.observed_at_utc is not None and type(value.observed_at_utc) is not datetime:
        raise TypeError("granularity observation time must be an exact datetime or None")
    return (
        "instrument-granularity/v1",
        value.instrument_id,
        value.quantity_unit,
        value.quantity_step,
        value.minimum_quantity,
        value.evidence_state.value,
        value.scenario_id,
        value.replay_identity,
        value.instrument_record_id,
        value.instrument_sequence,
        value.observed_at_utc,
        value.instrument_state,
        value.contract_size_btc_per_contract,
        value.market_truth_version,
        value.market_truth_identity,
    )


_mint_granularity, _require_granularity = make_explicit_contract_factory(
    InstrumentQuantityGranularity,
    "instrument quantity granularity",
    (
        "instrument_id",
        "quantity_unit",
        "quantity_step",
        "minimum_quantity",
        "evidence_state",
        "scenario_id",
        "replay_identity",
        "instrument_record_id",
        "instrument_sequence",
        "observed_at_utc",
        "instrument_state",
        "contract_size_btc_per_contract",
        "market_truth_version",
        "market_truth_identity",
    ),
    "_factory_snapshot_digest",
    _granularity_snapshot,
)


def instrument_pair_identity(granularity_instrument_id: str, loss_instrument_id: str | None) -> str:
    """Identify the explicit instrument pairing used by quantity and decision contracts."""
    if type(granularity_instrument_id) is not str or not granularity_instrument_id:
        raise TypeError("granularity instrument identity must be a nonempty exact string")
    if loss_instrument_id is not None and type(loss_instrument_id) is not str:
        raise TypeError("realistic-loss instrument identity must be an exact string or None")
    return canonical_snapshot_digest(
        ("instrument-pair/v1", granularity_instrument_id, loss_instrument_id)
    )


def synthetic_quantity_granularity(
    *,
    instrument_id: str,
    quantity_step: Decimal,
    minimum_quantity: Decimal,
    scenario_id: str,
) -> InstrumentQuantityGranularity:
    """Create lot-size math input that can produce only synthetic reference quantity."""
    if type(instrument_id) is not str or not instrument_id.strip():
        raise ValueError("synthetic granularity requires an explicit instrument ID")
    if type(scenario_id) is not str or not scenario_id.strip():
        raise ValueError("synthetic granularity requires a scenario ID")
    _finite_decimal(quantity_step, "quantity_step")
    _finite_decimal(minimum_quantity, "minimum_quantity")
    if quantity_step <= 0 or minimum_quantity <= 0 or minimum_quantity < quantity_step:
        raise ValueError("synthetic step and minimum must be positive and minimum >= step")
    if (Fraction(minimum_quantity) / Fraction(quantity_step)).denominator != 1:
        raise ValueError("synthetic minimum must be a whole number of quantity steps")
    return _mint_granularity(
        {
            "instrument_id": instrument_id,
            "quantity_unit": "BTC",
            "quantity_step": quantity_step,
            "minimum_quantity": minimum_quantity,
            "evidence_state": GranularityEvidenceState.SYNTHETIC_SCENARIO,
            "scenario_id": scenario_id,
            "replay_identity": None,
            "instrument_record_id": None,
            "instrument_sequence": None,
            "observed_at_utc": None,
            "instrument_state": "SYNTHETIC_SCENARIO",
            "contract_size_btc_per_contract": None,
            "market_truth_version": None,
            "market_truth_identity": None,
        }
    )


def quantity_granularity_from_replay(
    *,
    replay: _VerifiedReplaySessionAPI,
    view: AuthoritativeCausalView,
    quote: ExecutionQuote,
) -> InstrumentQuantityGranularity:
    """Bind BTC min/step to a replay-issued quote and its causal instrument record."""
    if type(quote) is not ExecutionQuote:
        raise TypeError("instrument granularity requires an exact 000F execution quote")
    quote_snapshot = _detached_snapshot(quote, ExecutionQuote, "000F execution quote")
    if quote_snapshot.value("source_kind") == "SYNTHETIC_SCENARIO":
        raise ValueError("synthetic quotes cannot issue replay-bound instrument granularity")
    validated, records = require_causal_view(replay, view)
    identity = causal_identity(validated)
    if quote.data_identity != identity:
        raise ValueError("quote and authoritative replay view identities differ")
    instrument_id = cast(str, quote_snapshot.value("instrument_id"))
    source_sequence = cast(int, quote_snapshot.value("source_sequence"))
    quote_time = cast(Any, quote_snapshot.value("observed_at_utc"))
    instruments = tuple(
        record
        for record in records
        if type(record.payload) is NormalizedInstrument
        and record.payload.instrument_id == instrument_id
        and record.raw_record_sequence <= source_sequence
        and record.available_to_strategy_time <= quote_time
    )
    if not instruments:
        raise ValueError("quote prefix lacks a causally prior instrument truth record")
    record = max(instruments, key=lambda item: (item.raw_record_sequence, item.item_index))
    instrument = cast(NormalizedInstrument, record.payload)
    if (
        instrument.product_kind != "option"
        or instrument.base_currency != "BTC"
        or instrument.quote_currency != "USDC"
        or instrument.settlement_currency != "USDC"
        or instrument.min_trade_amount_unit != "BTC"
        or instrument.min_trade_amount is None
        or instrument.contract_size is None
        or instrument.contract_size_unit != "BTC_PER_CONTRACT"
        or instrument.state != "open"
    ):
        raise ValueError("instrument record lacks open BTC Linear USDC option quantity truth")
    amount = instrument.min_trade_amount
    _finite_decimal(amount, "replay min_trade_amount")
    if amount <= 0 or quote_snapshot.value("min_trade_amount_btc") != amount:
        raise ValueError("quote does not preserve its causally observed instrument amount")

    truth_path = (
        Path(__file__).resolve().parents[3] / "configs" / "market_truth" / "deribit_btc_usdc.yaml"
    )
    truth_pack = load_truth_pack(truth_path)
    contract_fact = fact_by_id(truth_pack, "option.contract_size")
    minimum_fact = fact_by_id(truth_pack, "option.minimum_order_size")
    if (
        contract_fact.value != instrument.contract_size
        or contract_fact.unit != "BTC per contract"
        or minimum_fact.unit != "contract"
        or contract_fact.product_scope != "BTC Linear USDC Options"
        or minimum_fact.product_scope != "BTC Linear USDC Options"
    ):
        raise ValueError("replay instrument conflicts with versioned 000B product truth")
    product_minimum_btc = Decimal(str(minimum_fact.value)) * instrument.contract_size
    if amount < product_minimum_btc:
        raise ValueError("replay instrument min_trade_amount is below the documented product min")
    truth_bytes = truth_path.read_bytes()
    truth_doc = truth_path.parents[2] / "docs" / "market_truth" / "deribit" / "BTC_USDC_OPTIONS.md"
    if not truth_doc.is_file():
        raise ValueError("canonical 000B quantity semantics document is unavailable")
    truth_identity = hashlib.sha256(truth_bytes + truth_doc.read_bytes()).hexdigest()
    return _mint_granularity(
        {
            "instrument_id": instrument_id,
            "quantity_unit": "BTC",
            "quantity_step": amount,
            "minimum_quantity": amount,
            "evidence_state": GranularityEvidenceState.REPLAY_BOUND_INSTRUMENT_TRUTH,
            "scenario_id": None,
            "replay_identity": canonical_snapshot_digest(causal_identity_snapshot(identity)),
            "instrument_record_id": record.record_id,
            "instrument_sequence": record.raw_record_sequence,
            "observed_at_utc": record.available_to_strategy_time,
            "instrument_state": instrument.state,
            "contract_size_btc_per_contract": instrument.contract_size,
            "market_truth_version": truth_pack.truth_pack_version,
            "market_truth_identity": truth_identity,
        }
    )


@dataclass(frozen=True, slots=True, init=False, eq=False, weakref_slot=True)
class QuantityResult(_IssuedResearchValue):
    state: QuantityState
    quantity: Decimal
    risk_budget: Decimal | None
    required_loss_at_quantity: Decimal | None
    currency: Currency
    reasons: tuple[str, ...]
    risk_capital_identity: str
    realistic_loss_identity: str
    final_fraction_identity: str | None
    instrument_identity: str
    granularity_identity: str
    quantity_step: Decimal
    minimum_quantity: Decimal
    quantity_unit: Literal["BTC"]
    evidence_state: AuthorityEvidenceState
    scenario_id: str | None
    _factory_snapshot_digest: str = field(init=False, repr=False, compare=False)

    @property
    def promotion_eligible(self) -> Literal[False]:
        return False

    @property
    def identity(self) -> str:
        _require_quantity(self)
        return canonical_snapshot_digest(_quantity_snapshot(self))


def _quantity_snapshot(value: QuantityResult) -> tuple[object, ...]:
    if (
        type(value) is not QuantityResult
        or type(value.state) is not QuantityState
        or type(value.currency) is not Currency
        or type(value.evidence_state) is not AuthorityEvidenceState
    ):
        raise TypeError("quantity result contains a noncanonical domain value")
    return (
        "quantity-result/v1",
        value.state.value,
        value.quantity,
        value.risk_budget,
        value.required_loss_at_quantity,
        value.currency.value,
        value.reasons,
        value.risk_capital_identity,
        value.realistic_loss_identity,
        value.final_fraction_identity,
        value.instrument_identity,
        value.granularity_identity,
        value.quantity_step,
        value.minimum_quantity,
        value.quantity_unit,
        value.evidence_state.value,
        value.scenario_id,
    )


_mint_quantity, _require_quantity = make_explicit_contract_factory(
    QuantityResult,
    "quantity result",
    (
        "state",
        "quantity",
        "risk_budget",
        "required_loss_at_quantity",
        "currency",
        "reasons",
        "risk_capital_identity",
        "realistic_loss_identity",
        "final_fraction_identity",
        "instrument_identity",
        "granularity_identity",
        "quantity_step",
        "minimum_quantity",
        "quantity_unit",
        "evidence_state",
        "scenario_id",
    ),
    "_factory_snapshot_digest",
    _quantity_snapshot,
)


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
    final_fraction: object | None,
    realistic_loss: RealisticLoss,
    granularity: InstrumentQuantityGranularity,
) -> QuantityResult:
    """Floor to issued instrument truth, retaining synthetic-only reference behavior."""
    _require_risk_capital(risk_capital)
    _require_realistic_loss(realistic_loss)
    _require_granularity(granularity)
    from ov1.risk.money_management import (
        FinalFractionResult,
        FinalFractionState,
        _require_final_fraction,
    )

    fraction_result = None
    fraction_value: Decimal | None = None
    if final_fraction is not None:
        if type(final_fraction) is not FinalFractionResult:
            raise TypeError("quantity sizing requires an issued final-fraction result")
        fraction_result = _require_final_fraction(final_fraction)
        fraction_value = fraction_result.value
    if (
        granularity.quantity_unit != "BTC"
        or granularity.quantity_step <= 0
        or granularity.minimum_quantity < granularity.quantity_step
        or (
            Fraction(granularity.minimum_quantity) / Fraction(granularity.quantity_step)
        ).denominator
        != 1
    ):
        raise ValueError("issued quantity granularity has inconsistent BTC step/minimum")
    if granularity.evidence_state is GranularityEvidenceState.REPLAY_BOUND_INSTRUMENT_TRUTH:
        if realistic_loss.instrument_id != granularity.instrument_id:
            raise ValueError(
                "realistic loss instrument differs from verified granularity instrument"
            )
        if (
            realistic_loss.evidence_state is not LossEvidenceState.REPLAY_OBSERVED_REFERENCE
            or realistic_loss.source_identity is None
        ):
            raise ValueError("replay quantity sizing requires replay-bound loss evidence")

    evidence_state = (
        AuthorityEvidenceState.SYNTHETIC_REFERENCE
        if risk_capital.evidence_state is AuthorityEvidenceState.SYNTHETIC_REFERENCE
        or realistic_loss.evidence_state is LossEvidenceState.SYNTHETIC_SCENARIO
        or granularity.evidence_state is GranularityEvidenceState.SYNTHETIC_SCENARIO
        or (fraction_result is not None and fraction_result.scenario_only)
        else AuthorityEvidenceState.REPLAY_BOUND_RESEARCH_REFERENCE
    )
    fraction_identity = fraction_result.identity if fraction_result is not None else None

    def result(
        state: QuantityState,
        quantity: Decimal,
        budget: Decimal | None,
        used: Decimal | None,
        reason: tuple[str, ...],
    ) -> QuantityResult:
        return _mint_quantity(
            {
                "state": state,
                "quantity": quantity,
                "risk_budget": budget,
                "required_loss_at_quantity": used,
                "currency": risk_capital.currency,
                "reasons": reason,
                "risk_capital_identity": risk_capital.identity,
                "realistic_loss_identity": realistic_loss.identity,
                "final_fraction_identity": fraction_identity,
                "instrument_identity": instrument_pair_identity(
                    granularity.instrument_id, realistic_loss.instrument_id
                ),
                "granularity_identity": granularity.identity,
                "quantity_step": granularity.quantity_step,
                "minimum_quantity": granularity.minimum_quantity,
                "quantity_unit": "BTC",
                "evidence_state": evidence_state,
                "scenario_id": granularity.scenario_id,
            }
        )

    if (
        fraction_result is None
        or fraction_result.state is FinalFractionState.FINAL_RISK_FRACTION_INCOMPLETE
    ):
        return result(
            QuantityState.RISK_CALIBRATION_INCOMPLETE,
            Decimal(0),
            None,
            None,
            ("FINAL_RISK_FRACTION_INCOMPLETE",),
        )
    if fraction_value is None:
        raise TypeError("issued complete final fraction is missing its numeric value")
    _finite_decimal(fraction_value, "final_fraction")
    if fraction_value > 1:
        raise ValueError("final_fraction must be within [0, 1]")
    if risk_capital.state is RiskCapitalState.NO_RISK_CAPITAL or risk_capital.amount == 0:
        return result(
            QuantityState.NO_TRADE_CAPITAL_INFEASIBLE,
            Decimal(0),
            Decimal(0),
            Decimal(0),
            ("risk capital is zero after explicit deductions",),
        )
    if (
        risk_capital.amount is None
        or risk_capital.state is not RiskCapitalState.COMPLETE_RESEARCH_INPUT
    ):
        return result(
            QuantityState.RISK_CAPITAL_INCOMPLETE,
            Decimal(0),
            None,
            None,
            (risk_capital.state.value,),
        )
    if realistic_loss.amount_per_btc is None:
        return result(
            QuantityState.REALISTIC_LOSS_INCOMPLETE,
            Decimal(0),
            None,
            None,
            realistic_loss.missing_components,
        )
    if risk_capital.currency is not realistic_loss.currency or realistic_loss.amount_per_btc <= 0:
        raise ValueError("risk capital and realistic loss currency/unit must match and be positive")
    budget = _decimal_product(risk_capital.amount, fraction_value)
    steps_fraction = Fraction(budget) / (
        Fraction(realistic_loss.amount_per_btc) * Fraction(granularity.quantity_step)
    )
    steps = steps_fraction.numerator // steps_fraction.denominator
    quantity = _decimal_product_int(granularity.quantity_step, steps)
    if quantity <= 0 or quantity < granularity.minimum_quantity:
        return result(
            QuantityState.NO_TRADE_CAPITAL_INFEASIBLE,
            Decimal(0),
            budget,
            Decimal(0),
            ("exchange minimum cannot be reached within the risk budget",),
        )
    used = _decimal_product(realistic_loss.amount_per_btc, quantity)
    if Fraction(used) > Fraction(budget):
        raise ArithmeticError("exact downward quantity floor exceeded its risk budget")
    quantity_state = (
        QuantityState.SYNTHETIC_SCENARIO_QUANTITY
        if evidence_state is AuthorityEvidenceState.SYNTHETIC_REFERENCE
        else QuantityState.ELIGIBLE_RESEARCH_QUANTITY
    )
    return result(
        quantity_state,
        quantity,
        budget,
        used,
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
