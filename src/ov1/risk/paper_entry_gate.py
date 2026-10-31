"""Fail-closed, paper-only sizing boundary for projected PaperJournal state.

This module does not derive risk policy, capital tiers, FX conversions, reserves,
or collateral. It binds caller-supplied scenario inputs to one immutable journal
tail and delegates all arithmetic to the existing risk primitives.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
from enum import StrEnum
from typing import Literal

from ov1.accounting.paper_ledger import (
    PaperJournalProjectionSnapshot,
    PaperJournalProjectionStatus,
)
from ov1.risk.bankroll import (
    BankrollSnapshot,
    Currency,
    InstrumentQuantityGranularity,
    LossEvidenceState,
    OpenRiskState,
    RealisticLoss,
    RiskCapitalInputs,
    RiskCapitalResult,
    TreasurySnapshot,
    derive_risk_capital,
    derive_synthetic_risk_capital,
    floor_quantity,
    long_premium_realistic_loss,
)
from ov1.risk.money_management import (
    FinalFractionResult,
    FractionInput,
    compose_final_fraction,
)


class PaperGateStatus(StrEnum):
    PAPER_ACTION_ALLOWED = "PAPER_ACTION_ALLOWED"
    NO_TRADE = "NO_TRADE"


@dataclass(frozen=True, slots=True)
class PaperEntryRiskInputs:
    """Optional, explicitly bound inputs; omission means risk authority is incomplete."""

    journal_last_hash: str | None = None
    journal_cash_balance_usdc: Decimal | None = None
    bankroll_snapshot: BankrollSnapshot | None = None
    treasury_snapshot: TreasurySnapshot | None = None
    fraction_inputs: tuple[FractionInput, ...] | None = None
    realistic_loss: RealisticLoss | None = None
    granularity: InstrumentQuantityGranularity | None = None

    def __post_init__(self) -> None:
        if self.journal_last_hash is not None and (
            type(self.journal_last_hash) is not str
            or len(self.journal_last_hash) != 64
            or any(char not in "0123456789abcdef" for char in self.journal_last_hash)
        ):
            raise ValueError("risk inputs require an exact journal hash or None")
        if self.journal_cash_balance_usdc is not None and (
            type(self.journal_cash_balance_usdc) is not Decimal
            or not self.journal_cash_balance_usdc.is_finite()
        ):
            raise ValueError("journal cash binding must be a finite Decimal USDC amount")
        exact_types = (
            ("bankroll_snapshot", self.bankroll_snapshot, BankrollSnapshot),
            ("treasury_snapshot", self.treasury_snapshot, TreasurySnapshot),
            ("realistic_loss", self.realistic_loss, RealisticLoss),
            ("granularity", self.granularity, InstrumentQuantityGranularity),
        )
        for name, value, expected in exact_types:
            if value is not None and type(value) is not expected:
                raise TypeError(f"{name} must use its exact validated domain type")
        if self.fraction_inputs is not None and (
            type(self.fraction_inputs) is not tuple
            or any(type(item) is not FractionInput for item in self.fraction_inputs)
        ):
            raise TypeError("fraction_inputs must be an immutable tuple of FractionInput")


@dataclass(frozen=True, slots=True)
class PaperActionGateResult:
    status: PaperGateStatus
    action: Literal["BUY", "CLOSE", "NO_TRADE"]
    quantity_btc: Decimal
    reason_code: str
    cash_currency: Currency
    cash_balance: Decimal | None
    journal_state_hash: str | None
    source_identity: str | None
    risk_capital_state: str | None = None
    risk_capital_missing_inputs: tuple[str, ...] = ()
    final_fraction_state: str | None = None
    final_fraction_missing_inputs: tuple[str, ...] = ()
    quantity_state: str | None = None
    quantity_reasons: tuple[str, ...] = ()
    quantity_result_identity: str | None = None
    production_eligible: Literal[False] = field(default=False, init=False)

    def __post_init__(self) -> None:
        if type(self.status) is not PaperGateStatus:
            raise TypeError("paper gate status must use its exact enum")
        if type(self.cash_currency) is not Currency or self.cash_currency is not Currency.USDC:
            raise ValueError("PaperJournal cash projection is denominated in USDC")
        if type(self.quantity_btc) is not Decimal or not self.quantity_btc.is_finite():
            raise ValueError("paper gate quantity must be a finite Decimal")
        if self.quantity_btc < 0:
            raise ValueError("paper gate quantity cannot be negative")
        if self.status is PaperGateStatus.NO_TRADE and (
            self.action != "NO_TRADE" or self.quantity_btc != 0
        ):
            raise ValueError("NO_TRADE gate must have zero quantity")
        if self.status is PaperGateStatus.PAPER_ACTION_ALLOWED and (
            self.action not in {"BUY", "CLOSE"} or self.quantity_btc <= 0
        ):
            raise ValueError("allowed paper action must have a positive exact quantity")
        if self.cash_balance is not None and (
            type(self.cash_balance) is not Decimal or not self.cash_balance.is_finite()
        ):
            raise ValueError("projected USDC cash must be a finite Decimal or UNKNOWN")


def _unknown_risk_capital() -> RiskCapitalResult:
    return derive_synthetic_risk_capital(
        RiskCapitalInputs(
            currency=Currency.USDC,
            venue_working_capital=None,
            hedge_reserve=None,
            fee_reserve=None,
            settlement_operational_reserve=None,
            open_risk=None,
            open_risk_state=OpenRiskState.UNKNOWN,
            locked_requirements=None,
            deduction_evidence_ids=(None, None, None, None, None, None),
        )
    )


def _unknown_loss() -> RealisticLoss:
    return long_premium_realistic_loss(
        currency=Currency.USDC,
        premium_debit_per_btc=None,
        entry_execution_cost_per_btc=None,
        modeled_exit_execution_cost_per_btc=None,
        hedge_reserve_per_btc=None,
        stress_reserve_per_btc=None,
        evidence_state=LossEvidenceState.SYNTHETIC_SCENARIO,
    )


def evaluate_paper_action_gate(
    projection: PaperJournalProjectionSnapshot,
    action: Literal["BUY", "CLOSE", "NO_TRADE"],
    *,
    risk_inputs: PaperEntryRiskInputs | None = None,
    requested_instrument_id: str | None = None,
) -> PaperActionGateResult:
    """Gate new exposure on a complete journal plus explicit quantitative inputs.

    BUY quantity is produced only by the existing research sizing primitives and
    remains synthetic-paper-only. A valid full CLOSE is risk reducing and does not
    require entry sizing policy. Pending, empty, or corrupt journal state never
    authorizes either operation.
    """
    if type(projection) is not PaperJournalProjectionSnapshot:
        raise TypeError("paper action gate requires the exact immutable journal projection")
    if action not in {"BUY", "CLOSE", "NO_TRADE"}:
        raise ValueError("unsupported paper action")

    state = projection.final_state
    source_identity = projection.events[-1].source_identity if projection.events else None
    cash = None if state is None else state.cash_balance
    state_hash = None if state is None else state.last_hash

    def no_trade(reason: str, **details: object) -> PaperActionGateResult:
        return PaperActionGateResult(
            PaperGateStatus.NO_TRADE,
            "NO_TRADE",
            Decimal(0),
            reason,
            Currency.USDC,
            cash,
            state_hash,
            source_identity,
            **details,
        )

    if projection.status is PaperJournalProjectionStatus.EMPTY or state is None:
        return no_trade("JOURNAL_STATE_UNAVAILABLE")
    if projection.status is PaperJournalProjectionStatus.PENDING or not projection.actionable:
        return no_trade("JOURNAL_TRANSITION_PENDING")
    if action == "NO_TRADE":
        return no_trade("NO_TRADE_REQUESTED")

    if action == "CLOSE":
        if state.position_quantity <= 0 or state.option_contract is None:
            return no_trade("NO_OPEN_POSITION_TO_CLOSE")
        if requested_instrument_id is not None and (
            requested_instrument_id != state.option_contract.option_id
        ):
            return no_trade("CLOSE_INSTRUMENT_MISMATCH")
        return PaperActionGateResult(
            PaperGateStatus.PAPER_ACTION_ALLOWED,
            "CLOSE",
            state.position_quantity,
            "RISK_REDUCING_CLOSE_ALLOWED",
            Currency.USDC,
            cash,
            state_hash,
            source_identity,
        )

    if state.position_quantity != 0:
        return no_trade("EXPOSURE_ALREADY_OPEN")
    if risk_inputs is None:
        return no_trade("RISK_POLICY_INPUTS_INCOMPLETE")
    if (
        risk_inputs.journal_last_hash != state.last_hash
        or risk_inputs.journal_cash_balance_usdc != state.cash_balance
    ):
        return no_trade("RISK_INPUTS_NOT_BOUND_TO_CURRENT_JOURNAL_STATE")

    bankroll = risk_inputs.bankroll_snapshot
    treasury = risk_inputs.treasury_snapshot
    if any(
        item is not None and item.currency is not Currency.USDC
        for item in (bankroll, treasury)
    ):
        return no_trade("CURRENCY_CONVERSION_NOT_AUTHORIZED")

    try:
        risk_capital = (
            derive_risk_capital(bankroll, treasury)
            if bankroll is not None and treasury is not None
            else _unknown_risk_capital()
        )
        final_fraction: FinalFractionResult = compose_final_fraction(
            risk_inputs.fraction_inputs or (), synthetic_scenario=True
        )
        realistic_loss = risk_inputs.realistic_loss or _unknown_loss()
        granularity = risk_inputs.granularity
        if realistic_loss.currency is not Currency.USDC:
            return no_trade("RISK_LOSS_CURRENCY_MISMATCH")
        if granularity is None:
            return no_trade(
                "QUANTITY_GRANULARITY_UNKNOWN",
                risk_capital_state=risk_capital.state.value,
                risk_capital_missing_inputs=risk_capital.missing_inputs,
                final_fraction_state=final_fraction.state.value,
                final_fraction_missing_inputs=final_fraction.missing_inputs,
            )
        if requested_instrument_id is None or granularity.instrument_id != requested_instrument_id:
            return no_trade("QUANTITY_INSTRUMENT_MISMATCH")
        if realistic_loss.instrument_id not in {None, requested_instrument_id}:
            return no_trade("RISK_LOSS_INSTRUMENT_MISMATCH")

        quantity_result = floor_quantity(
            risk_capital=risk_capital,
            final_fraction=final_fraction,
            realistic_loss=realistic_loss,
            granularity=granularity,
        )
    except (ArithmeticError, TypeError, ValueError):
        return no_trade("RISK_INPUT_VALIDATION_FAILED")

    if quantity_result.quantity <= 0:
        reason = (
            quantity_result.reasons[0]
            if quantity_result.reasons
            else "RISK_QUANTITY_INFEASIBLE"
        )
        return no_trade(
            reason,
            risk_capital_state=risk_capital.state.value,
            risk_capital_missing_inputs=risk_capital.missing_inputs,
            final_fraction_state=final_fraction.state.value,
            final_fraction_missing_inputs=final_fraction.missing_inputs,
            quantity_state=quantity_result.state.value,
            quantity_reasons=quantity_result.reasons,
            quantity_result_identity=quantity_result.identity,
        )

    return PaperActionGateResult(
        PaperGateStatus.PAPER_ACTION_ALLOWED,
        "BUY",
        quantity_result.quantity,
        "SYNTHETIC_RISK_QUANTITY_ONLY",
        Currency.USDC,
        cash,
        state_hash,
        source_identity,
        risk_capital_state=risk_capital.state.value,
        risk_capital_missing_inputs=risk_capital.missing_inputs,
        final_fraction_state=final_fraction.state.value,
        final_fraction_missing_inputs=final_fraction.missing_inputs,
        quantity_state=quantity_result.state.value,
        quantity_reasons=quantity_result.reasons,
        quantity_result_identity=quantity_result.identity,
    )
