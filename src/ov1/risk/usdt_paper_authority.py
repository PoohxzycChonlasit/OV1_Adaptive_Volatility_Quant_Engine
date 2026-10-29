"""Currency-safe, fixture-only risk authority for the USDT options paper path.

This is a paper-only authority, separate from the canonical USDC Risk Gate.
It does not grant exchange, demo, empirical-data, or production authority.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, fields
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from enum import StrEnum
from pathlib import Path
from typing import Any, Protocol

PAYOFF_V2_SHA256 = "60e3fa1e9cad8bb242c505bd2399ed34dc6dc601ddd306bad44eb10037f37d4b"
MAX_PAPER_RISK_FRACTION = Decimal("0.05")
ZERO = Decimal("0")


class MoneyCurrency(StrEnum):
    USDT = "USDT"
    USDC = "USDC"


class PaperQuantityUnit(StrEnum):
    BTC = "BTC"
    CONTRACTS = "CONTRACTS"


class PaperPriceUnit(StrEnum):
    USDT_PER_BTC = "USDT_PER_BTC"
    USDC_PER_BTC = "USDC_PER_BTC"


class OptionType(StrEnum):
    CALL = "CALL"
    PUT = "PUT"


class FeeClassification(StrEnum):
    DAILY_FEE_EXEMPT = "DAILY_FEE_EXEMPT"
    NON_DAILY_CONDITIONAL = "NON_DAILY_CONDITIONAL"


class FixtureProvenance(StrEnum):
    CONTROLLED_OFFLINE_FIXTURE = "CONTROLLED_OFFLINE_FIXTURE"
    UNADMITTED_EMPIRICAL = "UNADMITTED_EMPIRICAL"


class RiskDecisionStatus(StrEnum):
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"


class PayoffV2Protocol(Protocol):
    """Narrow dependency on the already-pinned payoff implementation."""

    __file__: str

    def candidate_payoff_from_terminal_prices(
        self,
        terminal_index_prices: tuple[Decimal, ...] | list[Decimal],
        initial_index_price: Decimal,
        strike: Decimal,
        quantity_btc: Decimal,
        displayed_ask: Decimal,
        tick_size: Decimal,
        current_nav: Decimal,
        is_daily_option: bool,
        risk_fraction: Decimal,
    ) -> Any: ...


@dataclass(frozen=True, slots=True)
class OptionContract:
    instrument_id: str
    underlying: str
    option_type: OptionType
    strike: Decimal
    quantity_unit: PaperQuantityUnit
    minimum_quantity: Decimal
    quantity_increment: Decimal
    price_tick: Decimal
    quote_currency: MoneyCurrency
    settlement_currency: MoneyCurrency
    premium_unit: PaperPriceUnit
    fee_currency: MoneyCurrency
    fee_classification: FeeClassification | None
    expiry_at_utc: datetime | None
    expiry_is_test_assumption: bool = False
    fixture_contract_available: bool = False
    is_long: bool = True
    uses_borrowing: bool = False


@dataclass(frozen=True, slots=True)
class OptionQuoteFixture:
    instrument_id: str
    recorded_ask: Decimal
    fee_reference_index: Decimal
    price_unit: PaperPriceUnit
    fixture_capacity_btc: Decimal
    provenance: FixtureProvenance
    source_observed_at_utc: datetime | None
    decision_at_utc: datetime
    max_quote_age: timedelta
    source_timestamp_is_test_clock: bool
    displayed_bid: Decimal | None = None


@dataclass(frozen=True, slots=True)
class UsdtOptionCandidate:
    contract: OptionContract
    quote: OptionQuoteFixture
    quantity_btc: Decimal


@dataclass(frozen=True, slots=True)
class PaperRiskPolicy:
    currency: MoneyCurrency
    risk_fraction: Decimal
    policy_id: str
    allow_leverage: bool = False
    allow_borrowing: bool = False
    allow_short: bool = False


@dataclass(frozen=True, slots=True)
class UsdtAccountRiskView:
    currency: MoneyCurrency
    available_cash: Decimal
    current_nav: Decimal | None
    position_quantity_btc: Decimal
    risk_reservation: Decimal
    journal_last_hash: str
    account_state_known: bool = True


@dataclass(frozen=True, slots=True)
class RiskDecision:
    status: RiskDecisionStatus
    reason_code: str
    identity: str
    instrument_id: str
    quantity_btc: Decimal
    account_currency: MoneyCurrency
    current_nav: Decimal | None
    risk_budget: Decimal | None
    modeled_fill_price: Decimal | None
    premium_debit: Decimal | None
    entry_fee: Decimal | None
    entry_debit: Decimal | None
    one_tick_reserve: Decimal | None
    risk_load: Decimal | None
    worst_case_economic_loss: Decimal | None
    account_journal_hash: str
    policy_id: str | None
    fee_classification: FeeClassification | None
    payoff_v2_sha256: str = PAYOFF_V2_SHA256
    production_eligible: bool = False
    candidate_fingerprint: str = ""
    policy_fingerprint: str = ""


def _finite_decimal(value: object, label: str, *, positive: bool = False, nonnegative: bool = False) -> bool:
    if type(value) is not Decimal or not value.is_finite():
        return False
    if positive and value <= ZERO:
        return False
    if nonnegative and value < ZERO:
        return False
    return True


def _is_utc(value: object) -> bool:
    return (
        type(value) is datetime
        and value.tzinfo is not None
        and value.utcoffset() == timedelta(0)
    )


def _canonical_json(value: object) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def _stable_value(value: object) -> object:
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, timedelta):
        return value.total_seconds()
    if isinstance(value, StrEnum):
        return value.value
    if value is None or type(value) in {str, bool, int, float}:
        return value
    return repr(value)


def candidate_fingerprint_material(candidate: UsdtOptionCandidate) -> dict[str, object]:
    """Return the canonical, JSON-safe material used to bind an approval."""
    return {
        "contract": {
            field.name: _stable_value(getattr(candidate.contract, field.name))
            for field in fields(candidate.contract)
        },
        "quote": {
            field.name: _stable_value(getattr(candidate.quote, field.name))
            for field in fields(candidate.quote)
        },
        "quantity_btc": _stable_value(candidate.quantity_btc),
    }


def candidate_fingerprint(candidate: UsdtOptionCandidate) -> str:
    """Bind approval to complete contract, quote, units, size, and timing inputs."""
    return hashlib.sha256(_canonical_json(candidate_fingerprint_material(candidate)).encode("utf-8")).hexdigest()


def risk_policy_fingerprint_material(policy: PaperRiskPolicy) -> dict[str, object]:
    return {field.name: _stable_value(getattr(policy, field.name)) for field in fields(policy)}


def risk_policy_fingerprint(policy: PaperRiskPolicy) -> str:
    return hashlib.sha256(_canonical_json(risk_policy_fingerprint_material(policy)).encode("utf-8")).hexdigest()


class UsdtPaperRiskAuthority:
    """One deterministic gate for new USDT synthetic paper exposure."""

    def __init__(self, *, payoff_v2: PayoffV2Protocol, policy: PaperRiskPolicy | None) -> None:
        self.payoff_v2 = payoff_v2
        self.policy = policy
        module_path = Path(getattr(payoff_v2, "__file__", ""))
        try:
            actual_hash = hashlib.sha256(module_path.read_bytes()).hexdigest()
        except OSError as exc:
            raise RuntimeError("Payoff v2 module file is unavailable") from exc
        if actual_hash != PAYOFF_V2_SHA256:
            raise RuntimeError(f"Payoff v2 hash mismatch: {actual_hash}")
        if not callable(getattr(payoff_v2, "candidate_payoff_from_terminal_prices", None)):
            raise TypeError("Payoff v2 candidate payoff function is required")

    def _reject(
        self,
        candidate: UsdtOptionCandidate,
        account: UsdtAccountRiskView,
        decision_at_utc: datetime,
        reason: str,
    ) -> RiskDecision:
        c = candidate.contract
        payload = {
            "reason": reason,
            "instrument_id": c.instrument_id,
            "quantity_btc": str(candidate.quantity_btc),
            "account_currency": str(account.currency),
            "current_nav": None if account.current_nav is None else str(account.current_nav),
            "available_cash": str(account.available_cash),
            "journal_last_hash": account.journal_last_hash,
            "policy_id": self.policy.policy_id if isinstance(self.policy, PaperRiskPolicy) else None,
            "decision_at_utc": decision_at_utc.isoformat() if isinstance(decision_at_utc, datetime) else repr(decision_at_utc),
            "payoff_v2_sha256": PAYOFF_V2_SHA256,
            "candidate_fingerprint": candidate_fingerprint(candidate),
            "policy_fingerprint": risk_policy_fingerprint(self.policy) if isinstance(self.policy, PaperRiskPolicy) else "",
        }
        identity = hashlib.sha256(_canonical_json(payload).encode("utf-8")).hexdigest()
        return RiskDecision(
            status=RiskDecisionStatus.REJECTED,
            reason_code=reason,
            identity=identity,
            instrument_id=c.instrument_id,
            quantity_btc=candidate.quantity_btc,
            account_currency=account.currency,
            current_nav=account.current_nav,
            risk_budget=None,
            modeled_fill_price=None,
            premium_debit=None,
            entry_fee=None,
            entry_debit=None,
            one_tick_reserve=None,
            risk_load=None,
            worst_case_economic_loss=None,
            account_journal_hash=account.journal_last_hash,
            policy_id=self.policy.policy_id if isinstance(self.policy, PaperRiskPolicy) else None,
            fee_classification=c.fee_classification,
            candidate_fingerprint=candidate_fingerprint(candidate),
            policy_fingerprint=risk_policy_fingerprint(self.policy) if isinstance(self.policy, PaperRiskPolicy) else "",
        )

    def _reject_summary(
        self,
        candidate: UsdtOptionCandidate,
        account: UsdtAccountRiskView,
        decision_at_utc: datetime,
        reason: str,
        summary: Any,
    ) -> RiskDecision:
        """Retain deterministic sizing evidence on a rejected precheck."""
        binding = candidate_fingerprint(candidate)
        details = {
            "reason": reason,
            "instrument_id": candidate.contract.instrument_id,
            "quantity_btc": str(candidate.quantity_btc),
            "currency": account.currency.value,
            "current_nav": str(account.current_nav),
            "available_cash": str(account.available_cash),
            "risk_budget": str(summary.risk_budget),
            "modeled_fill_price": str(summary.modeled_execution_price),
            "entry_debit": str(summary.entry_debit),
            "risk_load": str(summary.risk_gate_required),
            "journal_hash": account.journal_last_hash,
            "policy_id": self.policy.policy_id if isinstance(self.policy, PaperRiskPolicy) else None,
            "decision_at_utc": decision_at_utc.isoformat(),
            "payoff_v2_sha256": PAYOFF_V2_SHA256,
            "candidate_fingerprint": binding,
            "policy_fingerprint": risk_policy_fingerprint(self.policy) if isinstance(self.policy, PaperRiskPolicy) else "",
        }
        identity = hashlib.sha256(_canonical_json(details).encode("utf-8")).hexdigest()
        return RiskDecision(
            status=RiskDecisionStatus.REJECTED,
            reason_code=reason,
            identity=identity,
            instrument_id=candidate.contract.instrument_id,
            quantity_btc=candidate.quantity_btc,
            account_currency=account.currency,
            current_nav=account.current_nav,
            risk_budget=summary.risk_budget,
            modeled_fill_price=summary.modeled_execution_price,
            premium_debit=summary.entry_premium_debit,
            entry_fee=summary.entry_fee,
            entry_debit=summary.entry_debit,
            one_tick_reserve=summary.uncertainty_reserve,
            risk_load=summary.risk_gate_required,
            worst_case_economic_loss=summary.worst_case_economic_loss,
            account_journal_hash=account.journal_last_hash,
            policy_id=None if self.policy is None else self.policy.policy_id,
            fee_classification=candidate.contract.fee_classification,
            candidate_fingerprint=binding,
            policy_fingerprint=risk_policy_fingerprint(self.policy) if isinstance(self.policy, PaperRiskPolicy) else "",
        )

    def authorize(
        self,
        candidate: UsdtOptionCandidate,
        account: UsdtAccountRiskView,
        *,
        decision_at_utc: datetime,
    ) -> RiskDecision:
        """Evaluate explicit fixture, units, current NAV, cash, and v2 loss.

        This method never receives a terminal price or settlement result.
        """
        c, q = candidate.contract, candidate.quote
        if type(decision_at_utc) is not datetime or not _is_utc(decision_at_utc):
            return self._reject(candidate, account, decision_at_utc, "DECISION_TIME_INVALID")
        if type(candidate.quantity_btc) is not Decimal or not candidate.quantity_btc.is_finite():
            return self._reject(candidate, account, decision_at_utc, "QUANTITY_INVALID")
        if type(account.currency) is not MoneyCurrency or account.currency is not MoneyCurrency.USDT:
            return self._reject(candidate, account, decision_at_utc, "ACCOUNT_CURRENCY_MISMATCH")
        if c.quote_currency is not MoneyCurrency.USDT:
            return self._reject(candidate, account, decision_at_utc, "QUOTE_CURRENCY_MISMATCH")
        if c.settlement_currency is not MoneyCurrency.USDT:
            return self._reject(candidate, account, decision_at_utc, "SETTLEMENT_CURRENCY_MISMATCH")
        if c.fee_currency is not MoneyCurrency.USDT:
            return self._reject(candidate, account, decision_at_utc, "FEE_CURRENCY_MISMATCH")
        if c.premium_unit is not PaperPriceUnit.USDT_PER_BTC or q.price_unit is not PaperPriceUnit.USDT_PER_BTC:
            return self._reject(candidate, account, decision_at_utc, "PREMIUM_UNIT_MISMATCH")
        if c.quantity_unit is not PaperQuantityUnit.BTC:
            return self._reject(candidate, account, decision_at_utc, "QUANTITY_UNIT_MISMATCH")
        if c.option_type is not OptionType.CALL or c.is_long is not True:
            return self._reject(candidate, account, decision_at_utc, "ONLY_LONG_CALL_SUPPORTED")
        if not isinstance(c.underlying, str) or c.underlying != "BTC":
            return self._reject(candidate, account, decision_at_utc, "UNDERLYING_MISMATCH")
        if type(c.uses_borrowing) is not bool:
            return self._reject(candidate, account, decision_at_utc, "BORROWING_FLAG_INVALID")
        if c.uses_borrowing is not False:
            return self._reject(candidate, account, decision_at_utc, "BORROWING_FORBIDDEN")
        if not isinstance(c.instrument_id, str) or not c.instrument_id.strip():
            return self._reject(candidate, account, decision_at_utc, "INSTRUMENT_ID_MISSING")
        if not c.instrument_id.startswith("BTC-") or not c.instrument_id.endswith("-USDT"):
            return self._reject(candidate, account, decision_at_utc, "INSTRUMENT_ID_UNITS_MISMATCH")
        if c.fixture_contract_available is not True:
            return self._reject(candidate, account, decision_at_utc, "CONTRACT_UNAVAILABLE_FIXTURE")
        if c.instrument_id != q.instrument_id:
            return self._reject(candidate, account, decision_at_utc, "INSTRUMENT_MISMATCH")
        if type(q.provenance) is not FixtureProvenance or q.provenance is not FixtureProvenance.CONTROLLED_OFFLINE_FIXTURE:
            return self._reject(candidate, account, decision_at_utc, "SOURCE_ADMISSION_REQUIRED")
        if q.source_timestamp_is_test_clock is not True:
            return self._reject(candidate, account, decision_at_utc, "SOURCE_TIME_NOT_FIXTURE_CLOCK")
        if q.source_observed_at_utc is None:
            return self._reject(candidate, account, decision_at_utc, "SOURCE_TIME_UNKNOWN")
        if not _is_utc(q.source_observed_at_utc) or not _is_utc(q.decision_at_utc):
            return self._reject(candidate, account, decision_at_utc, "QUOTE_TIME_INVALID")
        if q.decision_at_utc != decision_at_utc:
            return self._reject(candidate, account, decision_at_utc, "DECISION_TIME_MISMATCH")
        if q.source_observed_at_utc > decision_at_utc:
            return self._reject(candidate, account, decision_at_utc, "QUOTE_FROM_FUTURE")
        age = decision_at_utc - q.source_observed_at_utc
        if type(q.max_quote_age) is not timedelta or q.max_quote_age <= timedelta(0) or age > q.max_quote_age:
            return self._reject(candidate, account, decision_at_utc, "STALE_QUOTE_FIXTURE")
        if c.expiry_at_utc is None or not _is_utc(c.expiry_at_utc) or c.expiry_at_utc <= decision_at_utc:
            return self._reject(candidate, account, decision_at_utc, "EXPIRY_UNKNOWN")
        if c.expiry_is_test_assumption is not True:
            return self._reject(candidate, account, decision_at_utc, "FIXTURE_EXPIRY_PROVENANCE_REQUIRED")
        if not _finite_decimal(c.strike, "strike", positive=True):
            return self._reject(candidate, account, decision_at_utc, "STRIKE_INVALID")
        expected_instrument_id = (
            f"BTC-{c.expiry_at_utc.strftime('%d%b%y').upper()}-"
            f"{format(c.strike.normalize(), 'f')}-C-USDT"
        )
        if c.instrument_id != expected_instrument_id:
            return self._reject(candidate, account, decision_at_utc, "INSTRUMENT_METADATA_MISMATCH")
        if type(c.fee_classification) is not FeeClassification or c.fee_classification not in {
            FeeClassification.DAILY_FEE_EXEMPT,
            FeeClassification.NON_DAILY_CONDITIONAL,
        }:
            return self._reject(candidate, account, decision_at_utc, "UNKNOWN_FEE_CLASSIFICATION")
        if account.account_state_known is not True:
            return self._reject(candidate, account, decision_at_utc, "ACCOUNT_STATE_UNKNOWN")
        if account.current_nav is None or not _finite_decimal(account.current_nav, "current_nav", positive=True):
            return self._reject(candidate, account, decision_at_utc, "CURRENT_NAV_UNKNOWN")
        if not _finite_decimal(account.available_cash, "available_cash", nonnegative=True):
            return self._reject(candidate, account, decision_at_utc, "AVAILABLE_CASH_INVALID")
        if account.available_cash > account.current_nav:
            return self._reject(candidate, account, decision_at_utc, "AVAILABLE_CASH_EXCEEDS_NAV")
        if account.position_quantity_btc != ZERO or account.risk_reservation != ZERO:
            return self._reject(candidate, account, decision_at_utc, "EXISTING_OPEN_RISK")
        if self.policy is None:
            return self._reject(candidate, account, decision_at_utc, "MISSING_RISK_POLICY")
        if not isinstance(self.policy, PaperRiskPolicy):
            return self._reject(candidate, account, decision_at_utc, "RISK_POLICY_INVALID")
        if type(self.policy.currency) is not MoneyCurrency or self.policy.currency is not MoneyCurrency.USDT:
            return self._reject(candidate, account, decision_at_utc, "RISK_POLICY_CURRENCY_MISMATCH")
        if (
            not _finite_decimal(self.policy.risk_fraction, "risk_fraction", positive=True)
            or self.policy.risk_fraction > MAX_PAPER_RISK_FRACTION
        ):
            return self._reject(candidate, account, decision_at_utc, "RISK_POLICY_EXCEEDS_HARD_CAP")
        if not self.policy.policy_id:
            return self._reject(candidate, account, decision_at_utc, "RISK_POLICY_ID_MISSING")
        exposure_flags = (
            self.policy.allow_leverage,
            self.policy.allow_borrowing,
            self.policy.allow_short,
        )
        if any(type(flag) is not bool for flag in exposure_flags):
            return self._reject(candidate, account, decision_at_utc, "EXPOSURE_POLICY_FLAGS_INVALID")
        if any(flag is not False for flag in exposure_flags):
            return self._reject(candidate, account, decision_at_utc, "FORBIDDEN_EXPOSURE_POLICY")
        if not _finite_decimal(c.strike, "strike", positive=True):
            return self._reject(candidate, account, decision_at_utc, "STRIKE_INVALID")
        if not _finite_decimal(c.minimum_quantity, "minimum_quantity", positive=True):
            return self._reject(candidate, account, decision_at_utc, "MINIMUM_QUANTITY_INVALID")
        if not _finite_decimal(c.quantity_increment, "quantity_increment", positive=True):
            return self._reject(candidate, account, decision_at_utc, "QUANTITY_INCREMENT_INVALID")
        if candidate.quantity_btc < c.minimum_quantity:
            return self._reject(candidate, account, decision_at_utc, "BELOW_MINIMUM_QUANTITY")
        try:
            if candidate.quantity_btc % c.quantity_increment != ZERO:
                return self._reject(candidate, account, decision_at_utc, "INVALID_QUANTITY_INCREMENT")
        except ArithmeticError:
            return self._reject(candidate, account, decision_at_utc, "QUANTITY_STEP_CHECK_FAILED")
        if not _finite_decimal(q.fixture_capacity_btc, "fixture_capacity_btc", nonnegative=True):
            return self._reject(candidate, account, decision_at_utc, "FIXTURE_CAPACITY_INVALID")
        if q.fixture_capacity_btc < candidate.quantity_btc:
            return self._reject(candidate, account, decision_at_utc, "INSUFFICIENT_DISPLAYED_SIZE")
        if not _finite_decimal(c.price_tick, "price_tick", positive=True):
            return self._reject(candidate, account, decision_at_utc, "PRICE_TICK_INVALID")
        if not _finite_decimal(q.recorded_ask, "recorded_ask", positive=True):
            return self._reject(candidate, account, decision_at_utc, "ASK_INVALID")
        if q.displayed_bid is not None:
            if not _finite_decimal(q.displayed_bid, "displayed_bid", nonnegative=True):
                return self._reject(candidate, account, decision_at_utc, "BID_INVALID")
            if q.displayed_bid > q.recorded_ask:
                return self._reject(candidate, account, decision_at_utc, "CROSSED_FIXTURE_BOOK")
        try:
            if q.recorded_ask % c.price_tick != ZERO:
                return self._reject(candidate, account, decision_at_utc, "INVALID_PRICE_TICK")
        except ArithmeticError:
            return self._reject(candidate, account, decision_at_utc, "PRICE_TICK_CHECK_FAILED")
        if not _finite_decimal(q.fee_reference_index, "fee_reference_index", positive=True):
            return self._reject(candidate, account, decision_at_utc, "FEE_REFERENCE_INVALID")
        if not isinstance(account.journal_last_hash, str) or len(account.journal_last_hash) != 64:
            return self._reject(candidate, account, decision_at_utc, "JOURNAL_IDENTITY_INVALID")

        try:
            summary = self.payoff_v2.candidate_payoff_from_terminal_prices(
                [c.strike],
                q.fee_reference_index,
                c.strike,
                candidate.quantity_btc,
                q.recorded_ask,
                c.price_tick,
                account.current_nav,
                c.fee_classification is FeeClassification.DAILY_FEE_EXEMPT,
                self.policy.risk_fraction,
            )
        except (ArithmeticError, TypeError, ValueError) as exc:
            return self._reject(candidate, account, decision_at_utc, f"PAYOFF_V2_REJECTED:{type(exc).__name__}")
        if account.available_cash < summary.entry_debit:
            return self._reject_summary(candidate, account, decision_at_utc, "INSUFFICIENT_AVAILABLE_CASH", summary)
        if not summary.risk_approved:
            return self._reject_summary(candidate, account, decision_at_utc, "RISK_CAP_EXCEEDED", summary)

        details = {
            "policy_id": self.policy.policy_id,
            "instrument_id": c.instrument_id,
            "quantity_btc": str(candidate.quantity_btc),
            "currency": "USDT",
            "journal_hash": account.journal_last_hash,
            "current_nav": str(account.current_nav),
            "risk_fraction": str(self.policy.risk_fraction),
            "risk_budget": str(summary.risk_budget),
            "modeled_fill_price": str(summary.modeled_execution_price),
            "premium_debit": str(summary.entry_premium_debit),
            "entry_fee": str(summary.entry_fee),
            "entry_debit": str(summary.entry_debit),
            "one_tick_reserve": str(summary.uncertainty_reserve),
            "risk_load": str(summary.risk_gate_required),
            "worst_case_economic_loss": str(summary.worst_case_economic_loss),
            "fee_classification": c.fee_classification.value,
            "payoff_v2_sha256": PAYOFF_V2_SHA256,
            "decision_at_utc": decision_at_utc.isoformat(),
            "candidate_fingerprint": candidate_fingerprint(candidate),
            "policy_fingerprint": risk_policy_fingerprint(self.policy),
        }
        identity = hashlib.sha256(_canonical_json(details).encode("utf-8")).hexdigest()
        return RiskDecision(
            status=RiskDecisionStatus.APPROVED,
            reason_code="SYNTHETIC_RISK_APPROVED",
            identity=identity,
            instrument_id=c.instrument_id,
            quantity_btc=candidate.quantity_btc,
            account_currency=MoneyCurrency.USDT,
            current_nav=account.current_nav,
            risk_budget=summary.risk_budget,
            modeled_fill_price=summary.modeled_execution_price,
            premium_debit=summary.entry_premium_debit,
            entry_fee=summary.entry_fee,
            entry_debit=summary.entry_debit,
            one_tick_reserve=summary.uncertainty_reserve,
            risk_load=summary.risk_gate_required,
            worst_case_economic_loss=summary.worst_case_economic_loss,
            account_journal_hash=account.journal_last_hash,
            policy_id=self.policy.policy_id,
            fee_classification=c.fee_classification,
            candidate_fingerprint=candidate_fingerprint(candidate),
            policy_fingerprint=risk_policy_fingerprint(self.policy),
        )
