"""Deterministic fixture-only lifecycle adapter for the USDT paper journal.

The adapter cannot reach a venue and exposes no order-submission operation.
Every fixture remains marked synthetic; Payoff Accounting v2 supplies the
entry fee and outcome-dependent settlement accounting.
"""
from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from ov1.accounting.usdt_paper_journal import JournalState, UsdtPaperJournal
from ov1.risk.usdt_paper_authority import (
    FeeClassification,
    MoneyCurrency,
    PaperRiskPolicy,
    RiskDecision,
    RiskDecisionStatus,
    UsdtAccountRiskView,
    UsdtOptionCandidate,
    UsdtPaperRiskAuthority,
    candidate_fingerprint,
    candidate_fingerprint_material,
    risk_policy_fingerprint,
    risk_policy_fingerprint_material,
)

ZERO = Decimal("0")


def _utc(value: datetime) -> bool:
    if type(value) is not datetime or value.tzinfo is None:
        return False
    offset = value.utcoffset()
    return offset is not None and offset.total_seconds() == 0


def _money(value: Decimal | None) -> str | None:
    return None if value is None else str(value)


def _enum_value(value: object) -> str:
    return str(getattr(value, "value", value))


def _timestamp_value(value: object) -> str:
    return value.isoformat() if isinstance(value, datetime) else repr(value)


class UsdtPaperLifecycleAdapter:
    """Connect risk authority, payoff v2, and replayable USDT accounting."""

    def __init__(
        self,
        *,
        journal: UsdtPaperJournal,
        risk_authority: UsdtPaperRiskAuthority,
        candidate: UsdtOptionCandidate,
        decision_at_utc: datetime,
    ) -> None:
        self.journal = journal
        self.risk_authority = risk_authority
        self.candidate = candidate
        self.decision_at_utc = decision_at_utc
        self._decision: RiskDecision | None = None

    @property
    def decision(self) -> RiskDecision | None:
        """Expose the immutable decision restored from the durable journal, if any."""
        return self._decision

    def precheck(self) -> RiskDecision:
        if self.journal.snapshot.status is not JournalState.SESSION_STARTED:
            raise ValueError("precheck is allowed once at session start")
        snapshot = self.journal.snapshot
        account = UsdtAccountRiskView(
            currency=snapshot.cash_currency,
            available_cash=snapshot.available_cash,
            current_nav=snapshot.current_nav,
            position_quantity_btc=snapshot.position_quantity_btc,
            risk_reservation=snapshot.risk_reservation,
            journal_last_hash=self.journal.last_hash,
            account_state_known=True,
        )
        # The authority receives no expiry outcome or terminal price.
        decision = self.risk_authority.authorize(
            self.candidate, account, decision_at_utc=self.decision_at_utc,
        )
        self._decision = decision
        quote, contract = self.candidate.quote, self.candidate.contract
        policy = self.risk_authority.policy
        policy_is_valid = isinstance(policy, PaperRiskPolicy)
        self.journal.record_precheck({
            "decision_at_utc": self.decision_at_utc.isoformat() if _utc(self.decision_at_utc) else repr(self.decision_at_utc),
            "instrument_id": contract.instrument_id,
            "quantity_btc": str(self.candidate.quantity_btc),
            "quote_currency": _enum_value(contract.quote_currency),
            "settlement_currency": _enum_value(contract.settlement_currency),
            "premium_unit": _enum_value(contract.premium_unit),
            "quantity_unit": _enum_value(contract.quantity_unit),
            "fee_classification": None if contract.fee_classification is None else _enum_value(contract.fee_classification),
            "recorded_ask": str(quote.recorded_ask),
            "fixture_provenance": _enum_value(quote.provenance),
            "source_observed_at_utc": None if quote.source_observed_at_utc is None else _timestamp_value(quote.source_observed_at_utc),
            "payoff_v2_sha256": decision.payoff_v2_sha256,
            "candidate_fingerprint": decision.candidate_fingerprint,
            "candidate_binding_material": candidate_fingerprint_material(self.candidate),
        })
        payload = {
            "risk_decision_id": decision.identity,
            "reason_code": decision.reason_code,
            "instrument_id": decision.instrument_id,
            "quantity_btc": str(decision.quantity_btc),
            "account_currency": _enum_value(decision.account_currency),
            "current_nav": _money(decision.current_nav),
            "risk_budget": _money(decision.risk_budget),
            "modeled_fill_price": _money(decision.modeled_fill_price),
            "premium_debit": _money(decision.premium_debit),
            "entry_fee": _money(decision.entry_fee),
            "entry_debit": _money(decision.entry_debit),
            "one_tick_reserve": _money(decision.one_tick_reserve),
            "risk_load": _money(decision.risk_load),
            "worst_case_economic_loss": _money(decision.worst_case_economic_loss),
            "journal_hash_before_precheck": decision.account_journal_hash,
            "policy_id": decision.policy_id,
            "fee_classification": None if decision.fee_classification is None else _enum_value(decision.fee_classification),
            "payoff_v2_sha256": decision.payoff_v2_sha256,
            "production_eligible": decision.production_eligible,
            "risk_fraction": str(policy.risk_fraction) if policy_is_valid else None,
            "candidate_fingerprint": decision.candidate_fingerprint,
            "decision_at_utc": self.decision_at_utc.isoformat() if _utc(self.decision_at_utc) else repr(self.decision_at_utc),
            "risk_policy_material": risk_policy_fingerprint_material(policy) if policy_is_valid else None,
            "policy_fingerprint": decision.policy_fingerprint,
        }
        if decision.status is RiskDecisionStatus.APPROVED:
            self.journal.record_risk_approved(payload)
        else:
            payload["reason_code"] = decision.reason_code
            self.journal.record_precheck_rejected(payload)
        return decision

    def _approved_decision(self) -> RiskDecision:
        if self._decision is None or self._decision.status is not RiskDecisionStatus.APPROVED:
            raise ValueError("risk approval is required before simulated entry")
        if self.journal.snapshot.status is not JournalState.RISK_APPROVED:
            raise ValueError("journal is not in risk-approved state")
        if self._decision.candidate_fingerprint != candidate_fingerprint(self.candidate):
            raise ValueError("APPROVED_CANDIDATE_CHANGED")
        approval = next((event.payload for event in self.journal.events if event.event_type == "RISK_APPROVED"), None)
        policy = self.risk_authority.policy
        if (
            approval is None
            or not isinstance(policy, PaperRiskPolicy)
            or approval.get("risk_decision_id") != self._decision.identity
            or approval.get("policy_id") != policy.policy_id
            or approval.get("risk_fraction") != str(policy.risk_fraction)
            or approval.get("policy_fingerprint") != risk_policy_fingerprint(policy)
            or self._decision.policy_fingerprint != risk_policy_fingerprint(policy)
            or approval.get("journal_hash_before_precheck") != self._decision.account_journal_hash
            or approval.get("decision_at_utc") != (_timestamp_value(self.decision_at_utc) if _utc(self.decision_at_utc) else repr(self.decision_at_utc))
        ):
            raise ValueError("APPROVED_RISK_POLICY_OR_IDENTITY_CHANGED")
        return self._decision

    def _restore_approved_decision(self) -> None:
        payload = next((event.payload for event in self.journal.events if event.event_type == "RISK_APPROVED"), None)
        if payload is None:
            raise ValueError("PERSISTED_RISK_APPROVAL_MISSING")
        self._decision = RiskDecision(
            status=RiskDecisionStatus.APPROVED,
            reason_code=str(payload["reason_code"]),
            identity=str(payload["risk_decision_id"]),
            instrument_id=str(payload["instrument_id"]),
            quantity_btc=Decimal(payload["quantity_btc"]),
            account_currency=MoneyCurrency(payload["account_currency"]),
            current_nav=Decimal(payload["current_nav"]),
            risk_budget=Decimal(payload["risk_budget"]),
            modeled_fill_price=Decimal(payload["modeled_fill_price"]),
            premium_debit=Decimal(payload["premium_debit"]),
            entry_fee=Decimal(payload["entry_fee"]),
            entry_debit=Decimal(payload["entry_debit"]),
            one_tick_reserve=Decimal(payload["one_tick_reserve"]),
            risk_load=Decimal(payload["risk_load"]),
            worst_case_economic_loss=Decimal(payload["worst_case_economic_loss"]),
            account_journal_hash=str(payload["journal_hash_before_precheck"]),
            policy_id=str(payload["policy_id"]),
            fee_classification=FeeClassification(payload["fee_classification"]),
            payoff_v2_sha256=str(payload["payoff_v2_sha256"]),
            production_eligible=False,
            candidate_fingerprint=str(payload["candidate_fingerprint"]),
            policy_fingerprint=str(payload["policy_fingerprint"]),
        )

    def _restore_rejected_decision(self) -> None:
        payload = next(
            (event.payload for event in self.journal.events if event.event_type == "PRECHECK_REJECTED"),
            None,
        )
        if payload is None:
            raise ValueError("PERSISTED_RISK_REJECTION_MISSING")

        def optional_decimal(name: str) -> Decimal | None:
            value = payload.get(name)
            return None if value is None else Decimal(str(value))

        raw_fee_classification = payload.get("fee_classification")
        self._decision = RiskDecision(
            status=RiskDecisionStatus.REJECTED,
            reason_code=str(payload["reason_code"]),
            identity=str(payload["risk_decision_id"]),
            instrument_id=str(payload["instrument_id"]),
            quantity_btc=Decimal(str(payload["quantity_btc"])),
            account_currency=MoneyCurrency(str(payload["account_currency"])),
            current_nav=optional_decimal("current_nav"),
            risk_budget=optional_decimal("risk_budget"),
            modeled_fill_price=optional_decimal("modeled_fill_price"),
            premium_debit=optional_decimal("premium_debit"),
            entry_fee=optional_decimal("entry_fee"),
            entry_debit=optional_decimal("entry_debit"),
            one_tick_reserve=optional_decimal("one_tick_reserve"),
            risk_load=optional_decimal("risk_load"),
            worst_case_economic_loss=optional_decimal("worst_case_economic_loss"),
            account_journal_hash=str(payload["journal_hash_before_precheck"]),
            policy_id=payload.get("policy_id"),
            fee_classification=(
                None if raw_fee_classification is None
                else FeeClassification(str(raw_fee_classification))
            ),
            payoff_v2_sha256=str(payload["payoff_v2_sha256"]),
            production_eligible=False,
            candidate_fingerprint=str(payload["candidate_fingerprint"]),
            policy_fingerprint=str(payload["policy_fingerprint"]),
        )

    def record_entry_only(self) -> None:
        decision = self._approved_decision()
        contract = self.candidate.contract
        if decision.entry_debit is None or decision.entry_fee is None or decision.premium_debit is None:
            raise ValueError("approved decision is missing entry accounting")
        self.journal.record_entry({
            "currency": "USDT",
            "instrument_id": contract.instrument_id,
            "quantity_btc": str(self.candidate.quantity_btc),
            "risk_decision_id": decision.identity,
            "modeled_fill_price": str(decision.modeled_fill_price),
            "premium_debit": str(decision.premium_debit),
            "entry_fee": str(decision.entry_fee),
            "entry_debit": str(decision.entry_debit),
            "one_tick_reserve": str(decision.one_tick_reserve),
            "risk_reservation": str(decision.risk_load),
            "risk_budget": str(decision.risk_budget),
            "risk_fraction": str(self.risk_authority.policy.risk_fraction),
            "current_nav_at_approval": str(decision.current_nav),
            "strike": str(contract.strike),
            "expiry_at_utc": contract.expiry_at_utc.isoformat(),
            "fee_classification": contract.fee_classification.value,
            "payoff_v2_sha256": decision.payoff_v2_sha256,
            "candidate_fingerprint": decision.candidate_fingerprint,
            "fixture_only": True,
        })

    def simulate_entry(self) -> None:
        self.record_entry_only()
        self.journal.record_position_open({
            "risk_decision_id": self.journal.snapshot.risk_decision_id,
            "candidate_fingerprint": candidate_fingerprint(self.candidate),
            "opened_at_utc": self.decision_at_utc.isoformat(),
            "fixture_only": True,
        })

    def record_settlement_only(self, terminal: Decimal, *, settled_at_utc: datetime) -> None:
        if self.journal.snapshot.status is not JournalState.POSITION_OPEN:
            raise ValueError("SETTLEMENT_REQUIRES_OPEN_POSITION")
        if type(terminal) is not Decimal or not terminal.is_finite() or terminal <= ZERO:
            raise ValueError("terminal index must be a positive finite Decimal")
        contract, quote = self.candidate.contract, self.candidate.quote
        self._ensure_persisted_candidate_binding()
        if not _utc(settled_at_utc) or contract.expiry_at_utc is None or settled_at_utc != contract.expiry_at_utc:
            raise ValueError("SETTLEMENT_TIME_MISMATCH")
        decision = self.journal.snapshot.risk_decision_id
        if decision is None:
            raise ValueError("risk decision identity missing from journal")
        if self._decision is None:
            # On restart, recover the approved entry values from the persisted journal.
            entry_event = next((event for event in self.journal.events if event.event_type == "SIMULATED_ENTRY"), None)
            if entry_event is None:
                raise ValueError("entry receipt missing")
            payload = entry_event.payload
            entry_debit = Decimal(payload["entry_debit"])
            entry_fee = Decimal(payload["entry_fee"])
            premium = Decimal(payload["premium_debit"])
            fill = Decimal(payload["modeled_fill_price"])
            nav = Decimal(payload["current_nav_at_approval"])
            risk_budget = Decimal(payload["risk_budget"])
            reserve = Decimal(payload["one_tick_reserve"])
            risk_load = Decimal(payload["risk_reservation"])
            # Reconstruct only a closed synthetic decision record from persisted entry evidence.
            self._decision = RiskDecision(
                status=RiskDecisionStatus.APPROVED,
                reason_code="RECOVERED_SYNTHETIC_APPROVAL",
                identity=decision,
                instrument_id=contract.instrument_id,
                quantity_btc=self.candidate.quantity_btc,
                account_currency=self.journal.currency,
                current_nav=nav,
                risk_budget=risk_budget,
                modeled_fill_price=fill,
                premium_debit=premium,
                entry_fee=entry_fee,
                entry_debit=entry_debit,
                one_tick_reserve=reserve,
                risk_load=risk_load,
                worst_case_economic_loss=entry_debit,
                account_journal_hash="0" * 64,
                policy_id="RECOVERED_FROM_JOURNAL",
                fee_classification=contract.fee_classification,
            )
        if self._decision.entry_debit is None or self._decision.current_nav is None:
            raise ValueError("entry accounting missing")
        risk_event = next(
            (event for event in self.journal.events if event.event_type == "RISK_APPROVED"),
            None,
        )
        if risk_event is None or risk_event.payload.get("risk_fraction") is None:
            raise ValueError("PERSISTED_RISK_POLICY_MISSING")
        risk_fraction = Decimal(str(risk_event.payload["risk_fraction"]))
        summary = self.risk_authority.payoff_v2.candidate_payoff_from_terminal_prices(
            [terminal],
            quote.fee_reference_index,
            contract.strike,
            self.candidate.quantity_btc,
            quote.recorded_ask,
            contract.price_tick,
            self._decision.current_nav,
            contract.fee_classification is FeeClassification.DAILY_FEE_EXEMPT,
            risk_fraction,
        )
        if summary.entry_debit != self._decision.entry_debit:
            raise ValueError("PAYOFF_V2_ENTRY_RECONCILIATION_FAILED")
        outcome = summary.outcomes[0]
        self.journal.record_settlement({
            "risk_decision_id": decision,
            "terminal_index_price": str(terminal),
            "settled_at_utc": settled_at_utc.isoformat(),
            "intrinsic_per_btc": str(outcome.intrinsic_per_btc),
            "gross_settlement_payoff": str(outcome.gross_settlement_payoff),
            "conditional_delivery_fee": str(outcome.settlement_fee),
            "settlement_cash_credit": str(outcome.gross_settlement_payoff - outcome.settlement_fee),
            "currency": "USDT",
            "fixture_only": True,
            "payoff_v2_sha256": self._decision.payoff_v2_sha256,
            "candidate_fingerprint": candidate_fingerprint(self.candidate),
        })

    def _ensure_persisted_candidate_binding(self) -> None:
        binding = next(
            (event.payload.get("candidate_fingerprint") for event in self.journal.events
             if event.event_type == "RISK_APPROVED"),
            None,
        )
        if binding is None:
            binding = next(
                (event.payload.get("candidate_fingerprint") for event in self.journal.events
                 if event.event_type == "SIMULATED_ENTRY"),
                None,
            )
        if binding != candidate_fingerprint(self.candidate):
            raise ValueError("PERSISTED_CANDIDATE_BINDING_MISMATCH")

    def close_settled_position(self) -> None:
        if self.journal.snapshot.status is not JournalState.SIMULATED_SETTLEMENT:
            raise ValueError("POSITION_CLOSE_REQUIRES_SETTLEMENT")
        snapshot = self.journal.snapshot
        assert snapshot.risk_decision_id is not None
        final_nav = snapshot.cash_balance + snapshot.locked_cash_reserve
        starting_nav = snapshot.starting_cash + snapshot.locked_cash_reserve
        settled = next(event for event in reversed(self.journal.events) if event.event_type == "SIMULATED_SETTLEMENT")
        self.journal.record_position_closed({
            "risk_decision_id": snapshot.risk_decision_id,
            "candidate_fingerprint": next(
                event.payload["candidate_fingerprint"] for event in self.journal.events
                if event.event_type == "RISK_APPROVED"
            ),
            "closed_at_utc": settled.payload["settled_at_utc"],
            "final_nav": str(final_nav),
            "realized_pnl": str(final_nav - starting_nav),
            "currency": "USDT",
            "fixture_only": True,
        })

    def simulate_settlement(self, terminal: Decimal, *, settled_at_utc: datetime) -> None:
        self.record_settlement_only(terminal, settled_at_utc=settled_at_utc)
        self.close_settled_position()

    def recover(self) -> None:
        state = self.journal.snapshot.status
        if state not in {JournalState.SESSION_STARTED, JournalState.PRECHECK, JournalState.PRECHECK_REJECTED}:
            self._ensure_persisted_candidate_binding()
        if state is JournalState.PRECHECK_REJECTED:
            self._restore_rejected_decision()
            return
        if state is JournalState.RISK_APPROVED:
            self._restore_approved_decision()
            self._approved_decision()
        elif state is JournalState.SIMULATED_ENTRY:
            self._restore_approved_decision()
            approval = next((event.payload for event in self.journal.events if event.event_type == "RISK_APPROVED"), None)
            expected_time = None if approval is None else approval.get("decision_at_utc")
            actual_time = self.decision_at_utc.isoformat() if _utc(self.decision_at_utc) else repr(self.decision_at_utc)
            if actual_time != expected_time:
                raise ValueError("RECOVERY_DECISION_TIME_MISMATCH")
            self.journal.record_position_open({
                "risk_decision_id": self.journal.snapshot.risk_decision_id,
                "candidate_fingerprint": candidate_fingerprint(self.candidate),
                "opened_at_utc": self.decision_at_utc.isoformat(),
                "fixture_only": True,
                "recovered": True,
            })
        elif state is JournalState.SIMULATED_SETTLEMENT:
            self._restore_approved_decision()
            self.close_settled_position()
        elif state in {JournalState.POSITION_OPEN, JournalState.POSITION_CLOSED}:
            self._restore_approved_decision()
            return
        else:
            raise ValueError(f"cannot recover state {state}")
