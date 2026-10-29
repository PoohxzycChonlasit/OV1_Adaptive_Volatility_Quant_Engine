"""Contract, accounting, restart, and safety tests for the USDT paper path."""

from __future__ import annotations

import ast
import copy
import hashlib
import http.client
import importlib.util
import json
import socket
import ov1.accounting.usdt_paper_journal as paper_journal_module
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from ov1.accounting.usdt_paper_journal import (
    JournalIntegrityError,
    JournalState,
    UsdtPaperJournal,
)
from ov1.execution.usdt_options_paper_adapter import (
    UsdtPaperLifecycleAdapter,
)
from ov1.risk.usdt_paper_authority import (
    FeeClassification,
    FixtureProvenance,
    MoneyCurrency,
    OptionContract,
    OptionQuoteFixture,
    OptionType,
    PaperPriceUnit,
    PaperQuantityUnit,
    PaperRiskPolicy,
    RiskDecisionStatus,
    UsdtAccountRiskView,
    UsdtOptionCandidate,
    UsdtPaperRiskAuthority,
)

D = Decimal
ROOT = Path(__file__).resolve().parents[1]
PAYOFF_V2 = Path(r"F:\quant\research\ov1_bybit_1d_call_causal_pq_001\payoff_repair_v2\payoff_accounting_v2.py")
PAYOFF_V2_SHA256 = "60e3fa1e9cad8bb242c505bd2399ed34dc6dc601ddd306bad44eb10037f37d4b"
T0 = datetime(2026, 10, 28, 0, 0, tzinfo=UTC)
EXPIRY = datetime(2026, 10, 29, 8, 0, tzinfo=UTC)  # controlled clock assumption only
TERMINALS = tuple(map(D, ("80000", "82500", "82751.45", "83000", "84000")))
DAILY_NAVS = tuple(map(D, ("97.4320", "97.4320", "99.9465", "102.4320", "112.4320")))
NONDAILY_NAVS = tuple(
    map(D, ("97.4320", "97.4320", "99.822372825", "102.3075000", "112.3060000"))
)
_DEFAULT_POLICY = object()


def _load_payoff_v2():
    raw = PAYOFF_V2.read_bytes()
    assert hashlib.sha256(raw).hexdigest() == PAYOFF_V2_SHA256
    spec = importlib.util.spec_from_file_location("test_pinned_payoff_v2", PAYOFF_V2)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    import sys

    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _contract(
    *,
    fee_classification: FeeClassification | None = FeeClassification.DAILY_FEE_EXEMPT,
    settlement_currency: MoneyCurrency = MoneyCurrency.USDT,
    quote_currency: MoneyCurrency = MoneyCurrency.USDT,
    fee_currency: MoneyCurrency = MoneyCurrency.USDT,
    quantity_unit: PaperQuantityUnit = PaperQuantityUnit.BTC,
    premium_unit: PaperPriceUnit = PaperPriceUnit.USDT_PER_BTC,
    expiry: datetime | None = EXPIRY,
    underlying: str = "BTC",
    fixture_contract_available: bool = True,
    is_long: bool = True,
    uses_borrowing: bool = False,
) -> OptionContract:
    return OptionContract(
        instrument_id="BTC-29OCT26-82500-C-USDT",
        underlying=underlying,
        option_type=OptionType.CALL,
        strike=D("82500"),
        quantity_unit=quantity_unit,
        minimum_quantity=D("0.01"),
        quantity_increment=D("0.01"),
        price_tick=D("5"),
        quote_currency=quote_currency,
        settlement_currency=settlement_currency,
        premium_unit=premium_unit,
        fee_currency=fee_currency,
        fee_classification=fee_classification,
        expiry_at_utc=expiry,
        expiry_is_test_assumption=True,
        fixture_contract_available=fixture_contract_available,
        is_long=is_long,
        uses_borrowing=uses_borrowing,
    )


def _quote(
    *,
    ask: Decimal = D("235"),
    fee_index: Decimal = D("56000"),
    capacity: Decimal = D("0.01"),
    provenance: FixtureProvenance = FixtureProvenance.CONTROLLED_OFFLINE_FIXTURE,
    price_unit: PaperPriceUnit = PaperPriceUnit.USDT_PER_BTC,
    observed_at: datetime | None = T0,
    decision_at: datetime = T0 + timedelta(seconds=30),
    max_age: timedelta = timedelta(minutes=2),
    bid: Decimal | None = None,
) -> OptionQuoteFixture:
    return OptionQuoteFixture(
        instrument_id="BTC-29OCT26-82500-C-USDT",
        recorded_ask=ask,
        fee_reference_index=fee_index,
        price_unit=price_unit,
        fixture_capacity_btc=capacity,
        provenance=provenance,
        source_observed_at_utc=observed_at,
        decision_at_utc=decision_at,
        max_quote_age=max_age,
        source_timestamp_is_test_clock=True,
        displayed_bid=bid,
    )


def _risk_policy(
    *,
    currency: MoneyCurrency = MoneyCurrency.USDT,
    risk_fraction: Decimal = D("0.05"),
) -> PaperRiskPolicy:
    return PaperRiskPolicy(
        currency=currency,
        risk_fraction=risk_fraction,
        policy_id="USDT_PAPER_LONG_PREMIUM_5PCT_FIXTURE_V1",
        allow_leverage=False,
        allow_borrowing=False,
        allow_short=False,
    )


def _make_adapter(
    tmp_path: Path,
    *,
    fee_classification: FeeClassification | None = FeeClassification.DAILY_FEE_EXEMPT,
    starting_cash: Decimal = D("100"),
    locked_cash: Decimal = D("0"),
    risk_policy: PaperRiskPolicy | None | object = _DEFAULT_POLICY,
    contract: OptionContract | None = None,
    quote: OptionQuoteFixture | None = None,
    quantity: Decimal = D("0.01"),
    session_id: str = "fixture-session",
):
    payoff = _load_payoff_v2()
    contract = contract or _contract(fee_classification=fee_classification)
    quote = quote or _quote()
    policy = _risk_policy() if risk_policy is _DEFAULT_POLICY else risk_policy
    journal = UsdtPaperJournal(
        path=tmp_path / f"{session_id}.jsonl",
        session_id=session_id,
        starting_cash=starting_cash,
        locked_cash_reserve=locked_cash,
        currency=MoneyCurrency.USDT,
    )
    authority = UsdtPaperRiskAuthority(payoff_v2=payoff, policy=policy)
    candidate = UsdtOptionCandidate(contract=contract, quote=quote, quantity_btc=quantity)
    adapter = UsdtPaperLifecycleAdapter(
        journal=journal,
        risk_authority=authority,
        candidate=candidate,
        decision_at_utc=quote.decision_at_utc,
    )
    return payoff, journal, authority, candidate, adapter


def _independent_reference(
    terminal: Decimal,
    *,
    daily: bool,
    fee_index: Decimal = D("56000"),
) -> dict[str, Decimal]:
    """Independent Decimal oracle; intentionally does not import Payoff v2."""
    quantity = D("0.01")
    ask = D("235")
    tick = D("5")
    strike = D("82500")
    initial_nav = D("100")
    modeled_fill = ask + tick
    premium = quantity * modeled_fill
    entry_fee = min(fee_index * D("0.0003"), modeled_fill * D("0.07")) * quantity
    entry_debit = premium + entry_fee
    reserve = quantity * tick
    intrinsic = max(terminal - strike, D("0"))
    gross = intrinsic * quantity
    if daily or intrinsic == 0:
        delivery_fee = D("0")
    else:
        delivery_fee = min(terminal * D("0.00015"), intrinsic * D("0.125")) * quantity
    final_nav = initial_nav - entry_debit + gross - delivery_fee
    return {
        "modeled_fill": modeled_fill,
        "premium": premium,
        "entry_fee": entry_fee,
        "entry_debit": entry_debit,
        "reserve": reserve,
        "risk_load": entry_debit + reserve,
        "risk_budget": initial_nav * D("0.05"),
        "gross": gross,
        "delivery_fee": delivery_fee,
        "final_nav": final_nav,
    }


@pytest.mark.parametrize("terminal,expected_nav", list(zip(TERMINALS, DAILY_NAVS, strict=True)))
def test_daily_five_stage_lifecycle_and_decimal_oracle(
    tmp_path: Path, terminal: Decimal, expected_nav: Decimal
) -> None:
    payoff, journal, authority, candidate, adapter = _make_adapter(
        tmp_path, session_id=f"daily-{terminal}"
    )

    decision = adapter.precheck()
    assert decision.status is RiskDecisionStatus.APPROVED
    assert decision.modeled_fill_price == D("240")
    assert decision.premium_debit == D("2.4000")
    assert decision.entry_fee == D("0.1680")
    assert decision.entry_debit == D("2.5680")
    assert decision.one_tick_reserve == D("0.050")
    assert decision.risk_load == D("2.6180")
    assert decision.risk_budget == D("5.0000")
    assert decision.risk_load <= decision.risk_budget
    assert decision.production_eligible is False
    assert journal.snapshot.status is JournalState.RISK_APPROVED

    adapter.simulate_entry()
    opened = journal.snapshot
    assert opened.status is JournalState.POSITION_OPEN
    assert opened.cash_balance == D("97.4320")
    assert opened.position_quantity_btc == D("0.01")
    assert opened.position_nav is None
    assert opened.risk_reservation == D("2.6180")
    assert opened.fees_paid == D("0.1680")

    # The terminal outcome is supplied only after risk approval and entry.
    adapter.simulate_settlement(terminal, settled_at_utc=EXPIRY)
    closed = journal.snapshot
    assert closed.status is JournalState.POSITION_CLOSED
    assert closed.cash_balance == expected_nav
    assert closed.final_nav == expected_nav
    assert closed.position_quantity_btc == 0
    assert closed.risk_reservation == 0
    assert closed.realized_pnl == expected_nav - D("100")
    assert [event.event_type for event in journal.events] == [
        "SESSION_STARTED",
        "PRECHECK",
        "RISK_APPROVED",
        "SIMULATED_ENTRY",
        "POSITION_OPEN",
        "SIMULATED_SETTLEMENT",
        "POSITION_CLOSED",
    ]

    ref = _independent_reference(terminal, daily=True)
    assert closed.final_nav == ref["final_nav"]
    assert decision.entry_debit == ref["entry_debit"]
    assert decision.risk_load == ref["risk_load"]
    assert closed.fees_paid == ref["entry_fee"] + ref["delivery_fee"]
    assert journal.snapshot.risk_decision_id == decision.identity
    assert journal.last_event.payload["risk_decision_id"] == decision.identity

    # The injected module is the actual pinned v2 file, not a local copy.
    assert authority.payoff_v2 is payoff
    assert payoff.__file__ == str(PAYOFF_V2)


@pytest.mark.parametrize("terminal,expected_nav", list(zip(TERMINALS, NONDAILY_NAVS, strict=True)))
def test_non_daily_fees_are_conditional_and_match_independent_reference(
    tmp_path: Path, terminal: Decimal, expected_nav: Decimal
) -> None:
    _, journal, _, _, adapter = _make_adapter(
        tmp_path,
        fee_classification=FeeClassification.NON_DAILY_CONDITIONAL,
        session_id=f"nondaily-{terminal}",
    )
    decision = adapter.precheck()
    assert decision.status is RiskDecisionStatus.APPROVED
    adapter.simulate_entry()
    adapter.simulate_settlement(terminal, settled_at_utc=EXPIRY)

    ref = _independent_reference(terminal, daily=False)
    settlement_event = next(e for e in journal.events if e.event_type == "SIMULATED_SETTLEMENT")
    assert Decimal(str(settlement_event.payload["conditional_delivery_fee"])) == ref["delivery_fee"]
    assert journal.snapshot.final_nav == expected_nav == ref["final_nav"]
    assert journal.snapshot.fees_paid == ref["entry_fee"] + ref["delivery_fee"]


def test_current_nav_risk_gate_rejects_above_five_percent(tmp_path: Path) -> None:
    _, journal, _, _, adapter = _make_adapter(
        tmp_path,
        quote=_quote(ask=D("500")),
        session_id="risk-cap-reject",
    )
    decision = adapter.precheck()
    assert decision.status is RiskDecisionStatus.REJECTED
    assert decision.reason_code == "RISK_CAP_EXCEEDED"
    assert decision.current_nav == D("100")
    assert decision.risk_budget == D("5.00")
    assert decision.risk_load > D("5")
    assert journal.snapshot.status is JournalState.PRECHECK_REJECTED
    assert not any(e.event_type == "SIMULATED_ENTRY" for e in journal.events)


def test_stricter_current_nav_fraction_remains_valid_through_journal(tmp_path: Path) -> None:
    _, journal, _, _, adapter = _make_adapter(
        tmp_path,
        risk_policy=_risk_policy(risk_fraction=D("0.03")),
        session_id="stricter-risk-policy",
    )
    decision = adapter.precheck()
    assert decision.status is RiskDecisionStatus.APPROVED
    assert decision.risk_budget == D("3.00")
    assert decision.risk_load == D("2.6180")
    adapter.simulate_entry()
    adapter.simulate_settlement(D("83000"), settled_at_utc=EXPIRY)
    assert journal.snapshot.final_nav == D("102.4320")


def test_missing_policy_fails_closed_and_is_journaled(tmp_path: Path) -> None:
    _, journal, _, _, adapter = _make_adapter(
        tmp_path, risk_policy=None, session_id="missing-policy"
    )
    # _make_adapter treats None as its default; replace with an explicitly absent policy.
    adapter.risk_authority.policy = None
    decision = adapter.precheck()
    assert decision.status is RiskDecisionStatus.REJECTED
    assert decision.reason_code == "MISSING_RISK_POLICY"
    assert journal.snapshot.status is JournalState.PRECHECK_REJECTED
    assert not any(e.event_type == "SIMULATED_ENTRY" for e in journal.events)


def test_invalid_policy_object_fails_closed_without_exception_or_entry(tmp_path: Path) -> None:
    _, journal, _, _, adapter = _make_adapter(
        tmp_path, risk_policy=object(), session_id="invalid-policy-object"
    )
    decision = adapter.precheck()
    assert decision.status is RiskDecisionStatus.REJECTED
    assert decision.reason_code == "RISK_POLICY_INVALID"
    assert journal.snapshot.status is JournalState.PRECHECK_REJECTED
    assert not any(event.event_type == "SIMULATED_ENTRY" for event in journal.events)


@pytest.mark.parametrize(
    "available_cash",
    (None, "100", D("NaN"), D("Infinity"), D("-0.01")),
)
def test_invalid_available_cash_is_rejected_before_comparison(
    tmp_path: Path, available_cash: object
) -> None:
    _, _, authority, candidate, _ = _make_adapter(
        tmp_path, session_id=f"invalid-available-cash-{type(available_cash).__name__}-{available_cash}"
    )
    account = UsdtAccountRiskView(
        currency=MoneyCurrency.USDT,
        available_cash=available_cash,  # type: ignore[arg-type] — adversarial runtime fixture
        current_nav=D("100"),
        position_quantity_btc=D("0"),
        risk_reservation=D("0"),
        journal_last_hash="0" * 64,
    )
    decision = authority.authorize(candidate, account, decision_at_utc=_quote().decision_at_utc)
    assert decision.status is RiskDecisionStatus.REJECTED
    assert decision.reason_code == "AVAILABLE_CASH_INVALID"


def test_available_cash_above_nav_is_rejected_after_type_validation(tmp_path: Path) -> None:
    _, _, authority, candidate, _ = _make_adapter(tmp_path, session_id="available-cash-above-nav")
    account = UsdtAccountRiskView(
        currency=MoneyCurrency.USDT,
        available_cash=D("100.01"),
        current_nav=D("100"),
        position_quantity_btc=D("0"),
        risk_reservation=D("0"),
        journal_last_hash="0" * 64,
    )
    decision = authority.authorize(candidate, account, decision_at_utc=_quote().decision_at_utc)
    assert decision.status is RiskDecisionStatus.REJECTED
    assert decision.reason_code == "AVAILABLE_CASH_EXCEEDS_NAV"


def test_usdc_usdt_mismatch_never_converts_or_relabels(tmp_path: Path) -> None:
    _, journal, _, _, adapter = _make_adapter(
        tmp_path,
        contract=_contract(settlement_currency=MoneyCurrency.USDC),
        session_id="currency-mismatch",
    )
    decision = adapter.precheck()
    assert decision.status is RiskDecisionStatus.REJECTED
    assert decision.reason_code == "SETTLEMENT_CURRENCY_MISMATCH"
    assert journal.snapshot.cash_currency is MoneyCurrency.USDT
    assert not any(e.event_type == "SIMULATED_ENTRY" for e in journal.events)


def test_contract_underlying_availability_and_exposure_type_are_enforced(tmp_path: Path) -> None:
    _, _, _, _, wrong_underlying = _make_adapter(
        tmp_path,
        contract=_contract(underlying="ETH"),
        session_id="wrong-underlying",
    )
    assert wrong_underlying.precheck().reason_code == "UNDERLYING_MISMATCH"

    _, _, _, _, unavailable = _make_adapter(
        tmp_path,
        contract=_contract(fixture_contract_available=False),
        session_id="fixture-contract-unavailable",
    )
    assert unavailable.precheck().reason_code == "CONTRACT_UNAVAILABLE_FIXTURE"

    _, _, _, _, short = _make_adapter(
        tmp_path,
        contract=_contract(is_long=False),
        session_id="short-call",
    )
    assert short.precheck().reason_code == "ONLY_LONG_CALL_SUPPORTED"

    _, _, _, _, borrowing = _make_adapter(
        tmp_path,
        contract=_contract(uses_borrowing=True),
        session_id="borrowed-option",
    )
    assert borrowing.precheck().reason_code == "BORROWING_FORBIDDEN"

    put_named_contract = replace(_contract(), instrument_id="BTC-29OCT26-82500-P-USDT")
    put_named_quote = replace(_quote(), instrument_id="BTC-29OCT26-82500-P-USDT")
    _, _, _, _, mismatched_option_type = _make_adapter(
        tmp_path,
        contract=put_named_contract,
        quote=put_named_quote,
        session_id="put-ticker-with-call-metadata",
    )
    assert mismatched_option_type.precheck().reason_code == "INSTRUMENT_METADATA_MISMATCH"


def test_falsey_non_boolean_borrowing_flags_fail_before_journal_write(tmp_path: Path) -> None:
    values = (None, 0, "", "false", 1)
    for index, value in enumerate(values):
        _, journal, authority, candidate, _adapter = _make_adapter(
            tmp_path,
            session_id=f"falsey-borrowing-{index}",
            contract=replace(_contract(), uses_borrowing=value),  # type: ignore[arg-type]
        )
        snapshot = journal.snapshot
        account = UsdtAccountRiskView(
            currency=MoneyCurrency.USDT,
            available_cash=snapshot.available_cash,
            current_nav=snapshot.current_nav,
            position_quantity_btc=snapshot.position_quantity_btc,
            risk_reservation=snapshot.risk_reservation,
            journal_last_hash=journal.last_hash,
            account_state_known=True,
        )

        decision = authority.authorize(
            candidate, account, decision_at_utc=candidate.quote.decision_at_utc,
        )

        assert decision.status is RiskDecisionStatus.REJECTED
        assert decision.reason_code == "BORROWING_FLAG_INVALID"
        assert [event.event_type for event in journal.events] == ["SESSION_STARTED"]


@pytest.mark.parametrize("flag_name", ["allow_leverage", "allow_borrowing", "allow_short"])
@pytest.mark.parametrize("value", [None, 0, "", "false", 1])
def test_falsey_or_non_boolean_exposure_policy_flags_fail_before_journal_write(
    tmp_path: Path, flag_name: str, value: object,
) -> None:
    _, journal, _old_authority, candidate, _adapter = _make_adapter(
        tmp_path, session_id=f"invalid-policy-{flag_name}-{str(value)}",
    )
    policy = replace(_risk_policy(), **{flag_name: value})
    authority = UsdtPaperRiskAuthority(payoff_v2=_load_payoff_v2(), policy=policy)
    snapshot = journal.snapshot
    account = UsdtAccountRiskView(
        currency=MoneyCurrency.USDT,
        available_cash=snapshot.available_cash,
        current_nav=snapshot.current_nav,
        position_quantity_btc=snapshot.position_quantity_btc,
        risk_reservation=snapshot.risk_reservation,
        journal_last_hash=journal.last_hash,
        account_state_known=True,
    )

    decision = authority.authorize(
        candidate, account, decision_at_utc=candidate.quote.decision_at_utc,
    )

    assert decision.status is RiskDecisionStatus.REJECTED
    assert decision.reason_code == "EXPOSURE_POLICY_FLAGS_INVALID"
    assert [event.event_type for event in journal.events] == ["SESSION_STARTED"]


@pytest.mark.parametrize("flag_name", ["allow_leverage", "allow_borrowing", "allow_short"])
def test_explicitly_enabled_exposure_policy_is_rejected(tmp_path: Path, flag_name: str) -> None:
    _, journal, _old_authority, candidate, _adapter = _make_adapter(
        tmp_path, session_id=f"enabled-policy-{flag_name}",
    )
    policy = replace(_risk_policy(), **{flag_name: True})
    authority = UsdtPaperRiskAuthority(payoff_v2=_load_payoff_v2(), policy=policy)
    snapshot = journal.snapshot
    account = UsdtAccountRiskView(
        currency=MoneyCurrency.USDT,
        available_cash=snapshot.available_cash,
        current_nav=snapshot.current_nav,
        position_quantity_btc=snapshot.position_quantity_btc,
        risk_reservation=snapshot.risk_reservation,
        journal_last_hash=journal.last_hash,
        account_state_known=True,
    )

    decision = authority.authorize(
        candidate, account, decision_at_utc=candidate.quote.decision_at_utc,
    )

    assert decision.status is RiskDecisionStatus.REJECTED
    assert decision.reason_code == "FORBIDDEN_EXPOSURE_POLICY"
    assert [event.event_type for event in journal.events] == ["SESSION_STARTED"]


def test_valid_false_exposure_flags_remain_approved_without_journal_side_effects(
    tmp_path: Path,
) -> None:
    _, journal, authority, candidate, _adapter = _make_adapter(tmp_path, session_id="valid-false-flags")
    snapshot = journal.snapshot
    account = UsdtAccountRiskView(
        currency=MoneyCurrency.USDT,
        available_cash=snapshot.available_cash,
        current_nav=snapshot.current_nav,
        position_quantity_btc=snapshot.position_quantity_btc,
        risk_reservation=snapshot.risk_reservation,
        journal_last_hash=journal.last_hash,
        account_state_known=True,
    )

    decision = authority.authorize(
        candidate, account, decision_at_utc=candidate.quote.decision_at_utc,
    )

    assert decision.status is RiskDecisionStatus.APPROVED
    assert [event.event_type for event in journal.events] == ["SESSION_STARTED"]


def test_risk_package_retains_lazy_legacy_authority_exports() -> None:
    import ov1.risk as risk_package

    assert "RiskAssessment" in risk_package.__all__
    assert "floor_quantity" in risk_package.__all__
    assert risk_package.RiskAssessment.__name__ == "RiskAssessment"
    assert callable(risk_package.evaluate_new_risk)
    assert "ov1.risk.bankroll" not in __import__("sys").modules


def test_wrong_price_and_quantity_units_reject(tmp_path: Path) -> None:
    _, _, _, _, price_adapter = _make_adapter(
        tmp_path,
        contract=_contract(premium_unit=PaperPriceUnit.USDC_PER_BTC),
        session_id="wrong-price-unit",
    )
    assert price_adapter.precheck().reason_code == "PREMIUM_UNIT_MISMATCH"

    _, _, _, _, qty_adapter = _make_adapter(
        tmp_path,
        contract=_contract(quantity_unit=PaperQuantityUnit.CONTRACTS),
        session_id="wrong-qty-unit",
    )
    assert qty_adapter.precheck().reason_code == "QUANTITY_UNIT_MISMATCH"


def test_invalid_quantity_step_and_price_tick_reject(tmp_path: Path) -> None:
    _, _, _, _, qty_adapter = _make_adapter(
        tmp_path, quantity=D("0.015"), session_id="wrong-quantity-increment"
    )
    assert qty_adapter.precheck().reason_code == "INVALID_QUANTITY_INCREMENT"

    _, _, _, _, price_adapter = _make_adapter(
        tmp_path, quote=_quote(ask=D("236")), session_id="wrong-price-tick"
    )
    assert price_adapter.precheck().reason_code == "INVALID_PRICE_TICK"

    _, _, _, _, below_minimum = _make_adapter(
        tmp_path, quantity=D("0.005"), session_id="below-minimum"
    )
    assert below_minimum.precheck().reason_code == "BELOW_MINIMUM_QUANTITY"

    _, _, _, _, negative_ask = _make_adapter(
        tmp_path, quote=_quote(ask=D("-5")), session_id="negative-ask"
    )
    assert negative_ask.precheck().reason_code == "ASK_INVALID"

    _, _, _, _, crossed = _make_adapter(
        tmp_path, quote=_quote(ask=D("235"), bid=D("240")), session_id="crossed-book"
    )
    assert crossed.precheck().reason_code == "CROSSED_FIXTURE_BOOK"


def test_unknown_fee_classification_rejects_without_dte_inference(tmp_path: Path) -> None:
    _, journal, _, _, adapter = _make_adapter(
        tmp_path, fee_classification=None, session_id="unknown-fee-class"
    )
    decision = adapter.precheck()
    assert decision.status is RiskDecisionStatus.REJECTED
    assert decision.reason_code == "UNKNOWN_FEE_CLASSIFICATION"
    assert journal.snapshot.status is JournalState.PRECHECK_REJECTED


def test_insufficient_available_cash_rejects_even_when_nav_risk_budget_passes(
    tmp_path: Path,
) -> None:
    _, journal, _, _, adapter = _make_adapter(
        tmp_path,
        starting_cash=D("2.50"),
        locked_cash=D("97.50"),
        session_id="insufficient-available-cash",
    )
    decision = adapter.precheck()
    assert decision.current_nav == D("100")
    assert decision.risk_budget == D("5.00")
    assert decision.risk_load == D("2.6180")
    assert decision.status is RiskDecisionStatus.REJECTED
    assert decision.reason_code == "INSUFFICIENT_AVAILABLE_CASH"
    assert journal.snapshot.cash_balance == D("2.50")
    assert journal.snapshot.position_quantity_btc == 0


def test_insufficient_controlled_depth_and_unadmitted_empirical_data_reject(
    tmp_path: Path,
) -> None:
    _, _, _, _, size_adapter = _make_adapter(
        tmp_path, quote=_quote(capacity=D("0.005")), session_id="fixture-depth-short"
    )
    assert size_adapter.precheck().reason_code == "INSUFFICIENT_DISPLAYED_SIZE"

    _, journal, _, _, empirical_adapter = _make_adapter(
        tmp_path,
        quote=_quote(provenance=FixtureProvenance.UNADMITTED_EMPIRICAL),
        session_id="empirical-blocked",
    )
    decision = empirical_adapter.precheck()
    assert decision.status is RiskDecisionStatus.REJECTED
    assert decision.reason_code == "SOURCE_ADMISSION_REQUIRED"
    assert journal.snapshot.status is JournalState.PRECHECK_REJECTED


def test_missing_invalid_or_stale_times_are_never_mistaken_for_quote_permission(
    tmp_path: Path,
) -> None:
    _, _, _, _, missing_time = _make_adapter(
        tmp_path,
        quote=_quote(observed_at=None),
        session_id="missing-fixture-clock",
    )
    assert missing_time.precheck().reason_code == "SOURCE_TIME_UNKNOWN"

    _, _, _, _, stale = _make_adapter(
        tmp_path,
        quote=_quote(
            observed_at=T0,
            decision_at=T0 + timedelta(minutes=10),
            max_age=timedelta(minutes=5),
        ),
        session_id="stale-fixture",
    )
    assert stale.precheck().reason_code == "STALE_QUOTE_FIXTURE"


def test_expiry_must_be_explicit_future_utc_and_settlement_must_not_precede_it(
    tmp_path: Path,
) -> None:
    _, _, _, _, missing = _make_adapter(
        tmp_path,
        contract=_contract(expiry=None),
        session_id="missing-expiry",
    )
    assert missing.precheck().reason_code == "EXPIRY_UNKNOWN"

    _, _, _, _, adapter = _make_adapter(tmp_path, session_id="wrong-settle-time")
    assert adapter.precheck().status is RiskDecisionStatus.APPROVED
    adapter.simulate_entry()
    with pytest.raises(ValueError, match="SETTLEMENT_TIME_MISMATCH"):
        adapter.simulate_settlement(terminal=D("83000"), settled_at_utc=EXPIRY + timedelta(seconds=1))


def test_duplicate_entry_and_settlement_cannot_double_count(tmp_path: Path) -> None:
    _, journal, _, _, adapter = _make_adapter(tmp_path, session_id="duplicate-guards")
    assert adapter.precheck().status is RiskDecisionStatus.APPROVED
    adapter.simulate_entry()
    cash_after_entry = journal.snapshot.cash_balance
    with pytest.raises(ValueError):
        adapter.simulate_entry()
    assert journal.snapshot.cash_balance == cash_after_entry == D("97.4320")
    adapter.simulate_settlement(D("83000"), settled_at_utc=EXPIRY)
    final_nav = journal.snapshot.final_nav
    with pytest.raises(ValueError):
        adapter.simulate_settlement(D("83000"), settled_at_utc=EXPIRY)
    assert journal.snapshot.final_nav == final_nav == D("102.4320")


def test_candidate_cannot_change_after_risk_approval(tmp_path: Path) -> None:
    _, journal, _, candidate, adapter = _make_adapter(tmp_path, session_id="candidate-binding")
    decision = adapter.precheck()
    assert decision.status is RiskDecisionStatus.APPROVED
    changed_candidates = (
        replace(candidate, quantity_btc=D("0.02")),
        replace(candidate, contract=replace(candidate.contract, strike=D("80000"))),
        replace(candidate, contract=replace(candidate.contract, underlying="ETH")),
        replace(candidate, quote=replace(candidate.quote, recorded_ask=D("240"))),
    )
    for changed in changed_candidates:
        adapter.candidate = changed
        with pytest.raises(ValueError, match="APPROVED_CANDIDATE_CHANGED"):
            adapter.simulate_entry()
    assert journal.snapshot.cash_balance == D("100")
    assert journal.snapshot.position_quantity_btc == 0
    assert not any(event.event_type == "SIMULATED_ENTRY" for event in journal.events)


def test_policy_cannot_change_after_risk_approval(tmp_path: Path) -> None:
    _, journal, authority, _, adapter = _make_adapter(
        tmp_path, session_id="policy-binding"
    )
    decision = adapter.precheck()
    assert decision.status is RiskDecisionStatus.APPROVED
    authority.policy = replace(
        authority.policy,
        currency=MoneyCurrency.USDC,
        allow_leverage=True,
    )
    with pytest.raises(ValueError, match="APPROVED_RISK_POLICY_OR_IDENTITY_CHANGED"):
        adapter.simulate_entry()
    assert journal.snapshot.cash_balance == D("100")
    assert journal.snapshot.position_quantity_btc == 0
    assert not any(event.event_type == "SIMULATED_ENTRY" for event in journal.events)


def test_approved_risk_cannot_be_reused_at_another_decision_time(tmp_path: Path) -> None:
    _, journal, _, _, adapter = _make_adapter(tmp_path, session_id="decision-time-binding")
    decision = adapter.precheck()
    assert decision.status is RiskDecisionStatus.APPROVED
    adapter.decision_at_utc = T0 + timedelta(minutes=5)
    with pytest.raises(ValueError, match="APPROVED_RISK_POLICY_OR_IDENTITY_CHANGED"):
        adapter.simulate_entry()
    assert journal.snapshot.cash_balance == D("100")
    assert journal.snapshot.position_quantity_btc == 0


def test_restart_after_entry_rejects_changed_clock_before_open_transition(tmp_path: Path) -> None:
    _, journal, authority, candidate, adapter = _make_adapter(
        tmp_path, session_id="restart-decision-time-binding"
    )
    adapter.precheck()
    adapter.record_entry_only()
    before = journal.to_jsonl()
    resumed = UsdtPaperLifecycleAdapter(
        journal=UsdtPaperJournal.open_existing(
            path=tmp_path / "restart-decision-time-binding.jsonl",
            expected_currency=MoneyCurrency.USDT,
        ),
        risk_authority=authority,
        candidate=candidate,
        decision_at_utc=T0 + timedelta(minutes=5),
    )
    with pytest.raises(ValueError, match="RECOVERY_DECISION_TIME_MISMATCH"):
        resumed.recover()
    assert resumed.journal.to_jsonl() == before
    correct_time_resume = UsdtPaperLifecycleAdapter(
        journal=resumed.journal,
        risk_authority=authority,
        candidate=candidate,
        decision_at_utc=_quote().decision_at_utc,
    )
    correct_time_resume.recover()
    assert resumed.journal.snapshot.status is JournalState.POSITION_OPEN


def test_restart_replay_after_entry_preserves_unknown_open_nav_and_reservation(
    tmp_path: Path,
) -> None:
    _, journal, authority, candidate, adapter = _make_adapter(
        tmp_path, session_id="restart-after-entry"
    )
    assert adapter.precheck().status is RiskDecisionStatus.APPROVED
    adapter.record_entry_only()
    assert journal.snapshot.status is JournalState.SIMULATED_ENTRY

    restored = UsdtPaperJournal.open_existing(
        path=tmp_path / "restart-after-entry.jsonl",
        expected_currency=MoneyCurrency.USDT,
    )
    assert restored.snapshot.status is JournalState.SIMULATED_ENTRY
    assert restored.snapshot.cash_balance == D("97.4320")
    assert restored.snapshot.position_quantity_btc == D("0.01")
    assert restored.snapshot.position_nav is None
    assert restored.snapshot.risk_reservation == D("2.6180")
    recovered = UsdtPaperLifecycleAdapter(
        journal=restored,
        risk_authority=authority,
        candidate=candidate,
        decision_at_utc=_quote().decision_at_utc,
    )
    recovered.recover()
    assert restored.snapshot.status is JournalState.POSITION_OPEN
    recovered.simulate_settlement(D("83000"), settled_at_utc=EXPIRY)
    assert restored.snapshot.final_nav == D("102.4320")


def test_restart_after_risk_approval_reuses_same_candidate_and_policy(tmp_path: Path) -> None:
    _, journal, authority, candidate, adapter = _make_adapter(
        tmp_path, session_id="restart-after-risk-approval"
    )
    decision = adapter.precheck()
    assert decision.status is RiskDecisionStatus.APPROVED
    restored = UsdtPaperJournal.open_existing(
        path=tmp_path / "restart-after-risk-approval.jsonl",
        expected_currency=MoneyCurrency.USDT,
    )
    resumed = UsdtPaperLifecycleAdapter(
        journal=restored,
        risk_authority=authority,
        candidate=candidate,
        decision_at_utc=_quote().decision_at_utc,
    )
    resumed.recover()
    assert restored.snapshot.status is JournalState.RISK_APPROVED
    assert restored.snapshot.cash_balance == D("100")
    assert restored.snapshot.risk_decision_id == decision.identity
    resumed.simulate_entry()
    resumed.simulate_settlement(D("83000"), settled_at_utc=EXPIRY)
    assert restored.snapshot.final_nav == D("102.4320")


def test_restart_after_settlement_credit_completes_close_without_recredit(
    tmp_path: Path,
) -> None:
    payoff, journal, authority, candidate, adapter = _make_adapter(
        tmp_path, session_id="restart-after-settlement"
    )
    assert adapter.precheck().status is RiskDecisionStatus.APPROVED
    adapter.simulate_entry()
    adapter.record_settlement_only(D("83000"), settled_at_utc=EXPIRY)
    cash_after_credit = journal.snapshot.cash_balance
    assert journal.snapshot.status is JournalState.SIMULATED_SETTLEMENT

    restored = UsdtPaperJournal.open_existing(
        path=tmp_path / "restart-after-settlement.jsonl",
        expected_currency=MoneyCurrency.USDT,
    )
    resumed = UsdtPaperLifecycleAdapter(
        journal=restored,
        risk_authority=authority,
        candidate=candidate,
        decision_at_utc=_quote().decision_at_utc,
    )
    resumed.recover()
    assert restored.snapshot.status is JournalState.POSITION_CLOSED
    assert restored.snapshot.cash_balance == cash_after_credit == D("102.4320")
    assert restored.snapshot.final_nav == D("102.4320")
    assert restored.snapshot.risk_reservation == 0
    assert sum(e.event_type == "SIMULATED_SETTLEMENT" for e in restored.events) == 1
    assert sum(e.event_type == "POSITION_CLOSED" for e in restored.events) == 1
    assert payoff.__file__ == str(PAYOFF_V2)


def test_journal_detects_tampering_and_semantically_wrong_terminal_nav(
    tmp_path: Path,
) -> None:
    _, journal, _, _, adapter = _make_adapter(tmp_path, session_id="journal-tamper")
    assert adapter.precheck().status is RiskDecisionStatus.APPROVED
    adapter.simulate_entry()
    adapter.simulate_settlement(D("83000"), settled_at_utc=EXPIRY)
    lines = journal.to_jsonl().splitlines()

    tampered = json.loads(lines[-1])
    tampered["payload"]["final_nav"] = "999"
    lines[-1] = json.dumps(tampered, sort_keys=True, separators=(",", ":"))
    with pytest.raises(JournalIntegrityError):
        UsdtPaperJournal.from_jsonl(
            "\n".join(lines) + "\n",
            expected_currency=MoneyCurrency.USDT,
        )

    # Recompute the affected hash chain so this exercises semantic replay,
    # rather than only the byte-integrity guard.
    semantic_rows = [json.loads(line) for line in journal.to_jsonl().splitlines()]
    semantic_rows[-1]["payload"]["final_nav"] = "999"
    previous = semantic_rows[-1]["previous_hash"]
    for index in range(len(semantic_rows) - 1, len(semantic_rows)):
        row = semantic_rows[index]
        unhashed = {key: value for key, value in row.items() if key != "event_hash"}
        row["event_hash"] = hashlib.sha256(
            json.dumps(unhashed, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode()
        ).hexdigest()
        previous = row["event_hash"]
    with pytest.raises(JournalIntegrityError, match="final NAV/accounting mismatch"):
        UsdtPaperJournal.from_jsonl(
            "\n".join(json.dumps(row, sort_keys=True, separators=(",", ":")) for row in semantic_rows) + "\n",
            expected_currency=MoneyCurrency.USDT,
        )


def test_malformed_journal_entry_is_rejected_without_partial_cash_change(tmp_path: Path) -> None:
    _, journal, _, _, adapter = _make_adapter(tmp_path, session_id="transition-rollback")
    adapter.precheck()
    approved = next(event.payload for event in journal.events if event.event_type == "RISK_APPROVED")
    before = journal.to_jsonl()
    with pytest.raises(JournalIntegrityError, match="entry fields differ from bound candidate"):
        journal.record_entry({
            "currency": "USDT",
            "risk_decision_id": approved["risk_decision_id"],
            "quantity_btc": "0.01",
            "entry_debit": approved["entry_debit"],
            "premium_debit": approved["premium_debit"],
            "entry_fee": approved["entry_fee"],
            "risk_reservation": approved["risk_load"],
            "one_tick_reserve": approved["one_tick_reserve"],
            "risk_budget": approved["risk_budget"],
            "risk_fraction": approved["risk_fraction"],
            "current_nav_at_approval": approved["current_nav"],
            "candidate_fingerprint": approved["candidate_fingerprint"],
            "payoff_v2_sha256": approved["payoff_v2_sha256"],
            "strike": "invalid",
            "expiry_at_utc": EXPIRY.isoformat(),
            "fee_classification": FeeClassification.DAILY_FEE_EXEMPT.value,
        })
    assert journal.snapshot.cash_balance == D("100")
    assert journal.to_jsonl() == before


def test_failure_after_reducer_before_event_persist_rolls_back(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _, journal, _, _, adapter = _make_adapter(tmp_path, session_id="append-fault-rollback")
    adapter.precheck()
    before = journal.to_jsonl()
    real_open = Path.open

    def fail_target_append(path: Path, *args, **kwargs):
        if path == journal.path and args and args[0] == "a":
            raise OSError("injected append failure after reducer")
        return real_open(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", fail_target_append)
    with pytest.raises(OSError, match="injected append failure"):
        adapter.record_entry_only()
    assert journal.snapshot.cash_balance == D("100")
    assert journal.snapshot.position_quantity_btc == 0
    assert journal.to_jsonl() == before
    assert journal.path.read_text(encoding="utf-8") == before
    with pytest.raises(JournalIntegrityError, match="persistence outcome is uncertain"):
        adapter.record_entry_only()


def test_fsync_failure_after_complete_entry_write_recovers_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, journal, authority, candidate, adapter = _make_adapter(
        tmp_path, session_id="fsync-failure-after-entry-write"
    )
    assert adapter.precheck().status is RiskDecisionStatus.APPROVED
    real_fsync = paper_journal_module.os.fsync

    def sync_then_fail(fd: int) -> None:
        real_fsync(fd)
        raise OSError("injected acknowledgement failure after durable write")

    monkeypatch.setattr(paper_journal_module.os, "fsync", sync_then_fail)
    with pytest.raises(OSError, match="after durable write"):
        adapter.record_entry_only()

    assert journal.snapshot.cash_balance == D("100")
    assert journal.snapshot.position_quantity_btc == 0
    with pytest.raises(JournalIntegrityError, match="persistence outcome is uncertain"):
        adapter.record_entry_only()

    monkeypatch.undo()
    recovered_journal = UsdtPaperJournal.open_existing(
        path=tmp_path / "fsync-failure-after-entry-write.jsonl",
        expected_currency=MoneyCurrency.USDT,
    )
    assert recovered_journal.snapshot.status is JournalState.SIMULATED_ENTRY
    assert recovered_journal.snapshot.cash_balance == D("97.4320")
    assert sum(event.event_type == "SIMULATED_ENTRY" for event in recovered_journal.events) == 1
    recovered = UsdtPaperLifecycleAdapter(
        journal=recovered_journal,
        risk_authority=authority,
        candidate=candidate,
        decision_at_utc=_quote().decision_at_utc,
    )
    recovered.recover()
    assert recovered_journal.snapshot.status is JournalState.POSITION_OPEN
    assert recovered_journal.snapshot.cash_balance == D("97.4320")
    assert sum(event.event_type == "SIMULATED_ENTRY" for event in recovered_journal.events) == 1


def test_returned_journal_event_payloads_cannot_mutate_hash_bound_history(tmp_path: Path) -> None:
    _, journal, _, _, _ = _make_adapter(tmp_path, session_id="immutable-event-copy")
    before = journal.to_jsonl()
    exported = journal.events[0]
    exported.payload["currency"] = "USDC"
    returned = journal.last_event
    returned.payload["starting_cash"] = "999"
    assert journal.to_jsonl() == before
    assert UsdtPaperJournal.from_jsonl(before, expected_currency=MoneyCurrency.USDT).snapshot.cash_balance == D("100")


@pytest.mark.parametrize(
    "field,value",
    (
        ("settled_at_utc", (EXPIRY + timedelta(seconds=1)).isoformat()),
        ("risk_decision_id", "f" * 64),
        ("currency", "USDC"),
        ("payoff_v2_sha256", "0" * 64),
        ("candidate_fingerprint", "1" * 64),
    ),
)
def test_replay_rejects_rehashed_settlement_identity_tampering(
    tmp_path: Path, field: str, value: str
) -> None:
    _, journal, _, _, adapter = _make_adapter(tmp_path, session_id=f"settlement-binding-{field}")
    adapter.precheck()
    adapter.simulate_entry()
    adapter.simulate_settlement(D("83000"), settled_at_utc=EXPIRY)
    rows = [json.loads(line) for line in journal.to_jsonl().splitlines()]
    settlement_index = next(i for i, row in enumerate(rows) if row["event_type"] == "SIMULATED_SETTLEMENT")
    rows[settlement_index]["payload"][field] = value
    previous = rows[settlement_index - 1]["event_hash"]
    for index in range(settlement_index, len(rows)):
        row = rows[index]
        row["previous_hash"] = previous
        unhashed = {key: value for key, value in row.items() if key != "event_hash"}
        row["event_hash"] = hashlib.sha256(
            json.dumps(unhashed, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode()
        ).hexdigest()
        previous = row["event_hash"]
    changed = "\n".join(json.dumps(row, sort_keys=True, separators=(",", ":")) for row in rows) + "\n"
    with pytest.raises(JournalIntegrityError, match="settlement identity, provenance, or expiry mismatch"):
        UsdtPaperJournal.from_jsonl(changed, expected_currency=MoneyCurrency.USDT)


def test_journal_approval_must_match_actual_nav_even_with_valid_rehashed_event(tmp_path: Path) -> None:
    _, journal, _, _, adapter = _make_adapter(tmp_path, session_id="approval-nav-binding")
    adapter.precheck()
    rows = [json.loads(line) for line in journal.to_jsonl().splitlines()]
    approval_index = next(i for i, row in enumerate(rows) if row["event_type"] == "RISK_APPROVED")
    approval = rows[approval_index]["payload"]
    approval["current_nav"] = "200"
    approval["risk_budget"] = "10.00"
    previous = rows[approval_index - 1]["event_hash"]
    for index in range(approval_index, len(rows)):
        row = rows[index]
        row["previous_hash"] = previous
        unhashed = {key: value for key, value in row.items() if key != "event_hash"}
        row["event_hash"] = hashlib.sha256(
            json.dumps(unhashed, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode()
        ).hexdigest()
        previous = row["event_hash"]
    changed = "\n".join(json.dumps(row, sort_keys=True, separators=(",", ":")) for row in rows) + "\n"
    with pytest.raises(JournalIntegrityError, match="approved NAV does not reconcile"):
        UsdtPaperJournal.from_jsonl(changed, expected_currency=MoneyCurrency.USDT)


def test_negative_balances_and_currency_mismatch_fail_at_account_boundary(
    tmp_path: Path,
) -> None:
    with pytest.raises(ValueError):
        UsdtPaperJournal(
            path=tmp_path / "negative-cash.jsonl",
            session_id="negative-cash",
            starting_cash=D("-1"),
            currency=MoneyCurrency.USDT,
        )
    with pytest.raises(ValueError, match="CURRENCY"):
        UsdtPaperJournal(
            path=tmp_path / "wrong-currency.jsonl",
            session_id="wrong-currency",
            starting_cash=D("100"),
            currency=MoneyCurrency.USDC,
        )


def test_precheck_does_not_receive_or_persist_terminal_outcomes(tmp_path: Path) -> None:
    _, journal, _, _, adapter = _make_adapter(tmp_path, session_id="causal-precheck")
    decision = adapter.precheck()
    assert decision.status is RiskDecisionStatus.APPROVED
    precheck = next(e for e in journal.events if e.event_type == "PRECHECK")
    assert "terminal_index_price" not in precheck.payload
    assert "settlement_payoff" not in precheck.payload
    assert not any(e.event_type == "SIMULATED_SETTLEMENT" for e in journal.events)


def test_no_network_or_order_capability_in_new_paper_modules(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    paths = (
        ROOT / "src/ov1/risk/usdt_paper_authority.py",
        ROOT / "src/ov1/accounting/usdt_paper_journal.py",
        ROOT / "src/ov1/execution/usdt_options_paper_adapter.py",
    )
    forbidden_imports = {"requests", "httpx", "urllib", "socket", "websockets"}
    for path in paths:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                assert not any(alias.name.split(".")[0] in forbidden_imports for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                assert (node.module or "").split(".")[0] not in forbidden_imports
    attempts: list[str] = []

    def blocked(name: str):
        def _blocked(*args, **kwargs):
            attempts.append(name)
            raise AssertionError(f"unexpected external attempt: {name}")
        return _blocked

    monkeypatch.setattr(socket, "socket", blocked("socket"))
    monkeypatch.setattr(socket, "create_connection", blocked("socket.create_connection"))
    monkeypatch.setattr(http.client, "HTTPConnection", blocked("HTTPConnection"))
    monkeypatch.setattr(http.client, "HTTPSConnection", blocked("HTTPSConnection"))
    _, journal, _, _, adapter = _make_adapter(tmp_path=tmp_path, session_id="api-absence-static")
    adapter.precheck()
    adapter.simulate_entry()
    adapter.simulate_settlement(D("83000"), settled_at_utc=EXPIRY)
    assert not hasattr(adapter, "place_order")
    assert not hasattr(adapter, "submit_order")
    assert attempts == []
    assert journal.snapshot.final_nav == D("102.4320")
