from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Literal

import pytest

from ov1.execution.economics import (
    ExecutionEconomicsError,
    FeeSchedule,
    load_public_standard_option_fee_schedule,
    synthetic_execution_quote,
)
from ov1.execution.s2_cost_evaluator import (
    S2_STRESS_TRADE_TRIGGER_WINDOW_SECONDS,
    S2AccountingRole,
    S2BookSnapshot,
    S2ComponentStatus,
    S2CostEvidenceResult,
    S2DecisionIndexEvidence,
    S2DeliveryFeeBranch,
    S2DeliveryFeeBranchResult,
    S2DeliveryFeeSensitivity,
    S2EvidenceTier,
    S2LegOrder,
    S2MatchingExpiryFutureEvidence,
    S2OptionLegEvidence,
    S2OptionOpportunity,
    S2PublicTradeEvidence,
    S2ResultClassification,
    S2StressKind,
    S2StressWindow,
    S2SyntheticDeliveryOutcome,
    _delivery_fee_branches,
    compose_joint_stress,
    derive_common_quantity_btc,
    evaluate_s2_cost_opportunity,
)
from ov1.market.data import BookLevel
from ov1.quant.contracts import CausalDataIdentity
from ov1.quant.forecasting.physical import (
    estimate_synthetic_delivery_price_pstar_for_test,
    synthetic_delivery_return_pair_for_test,
)
from ov1.quant.valuation.payoff import (
    BtcUsdcOptionContractTerms,
    btc_usdc_option_terminal_payoff_usdc,
    load_btc_usdc_option_contract_terms,
)
from ov1.risk.bankroll import synthetic_quantity_granularity

ROOT = Path(__file__).resolve().parents[1]
TRUTH_PACK = ROOT / "configs/market_truth/deribit_btc_usdc.yaml"
T0 = datetime(2026, 10, 7, 9, tzinfo=UTC)
EXPIRY = datetime(2026, 10, 8, 8, tzinfo=UTC)
CALL_ID = "BTC_USDC-08OCT26-100000-C"
PUT_ID = "BTC_USDC-08OCT26-100000-P"
QTY = Decimal("0.03")
D = Decimal
FEE_SCENARIO_QTY_BTC = D("0.01")
MIN_CALL = D("0.02")
DEFAULT_TRADE_AMOUNT = D("0.05")


@pytest.fixture(scope="module")
def fee_schedule() -> FeeSchedule:
    return load_public_standard_option_fee_schedule(TRUTH_PACK)


@pytest.fixture(scope="module")
def contract_terms():
    return load_btc_usdc_option_contract_terms(TRUTH_PACK)


def _identity(cutoff: datetime = T0, sequence: int = 100) -> CausalDataIdentity:
    return CausalDataIdentity(
        capture_session_id="SYNTHETIC_TEST_ONLY:s2-session",
        verified_source_identity="SYNTHETIC_TEST_ONLY:s2-source",
        prefix_sha256=f"{sequence % 16:x}" * 64,
        arrival_sequence=sequence,
        observed_cutoff_utc=cutoff,
        cutoff_basis="SYNTHETIC_TEST_ONLY",
    )


def _book(
    instrument_id: str,
    source_id: str,
    *,
    identity: CausalDataIdentity,
    exchange_time: datetime,
    asks: tuple[tuple[str, str], ...],
    bids: tuple[tuple[str, str], ...] | None = None,
    minimum: Decimal = MIN_CALL,
    source_integrity_valid: bool = True,
    sequence_gap_free: bool = True,
) -> S2BookSnapshot:
    bid_rows = bids or ((str(D(asks[0][0]) - D("1")), "1"),)
    bid_levels = tuple(BookLevel(price=D(price), amount=D(amount)) for price, amount in bid_rows)
    ask_levels = tuple(BookLevel(price=D(price), amount=D(amount)) for price, amount in asks)
    quote = synthetic_execution_quote(
        instrument_id=instrument_id,
        data_identity=identity,
        source_record_id=source_id,
        best_bid=bid_levels[0].price,
        best_ask=ask_levels[0].price,
        bid_levels=bid_levels,
        ask_levels=ask_levels,
        min_trade_amount_btc=minimum,
        index_price=D("60000"),
    )
    return S2BookSnapshot(
        quote,
        exchange_time,
        source_integrity_valid,
        sequence_gap_free,
    )


def _leg(
    option_type: str,
    instrument_id: str,
    *,
    exchange_time: datetime | None = None,
    asks: tuple[tuple[str, str], ...] | None = None,
    bids: tuple[tuple[str, str], ...] | None = None,
    depth: str | None = None,
    minimum: Decimal | None = None,
    step: Decimal | None = None,
    expiry: datetime = EXPIRY,
    locked: bool = False,
) -> S2OptionLegEvidence:
    kind = "call" if option_type == "call" else "put"
    minimum = minimum or (D("0.02") if kind == "call" else D("0.015"))
    step = step or (D("0.01") if kind == "call" else D("0.015"))
    default_asks = (
        (("10", "0.015"), ("12", "0.015")) if kind == "call" else (("8", "0.015"), ("9", "0.015"))
    )
    if asks is None:
        asks = default_asks if depth is None else ((default_asks[0][0], depth),)
    if locked:
        bids = ((asks[0][0], "1"),)
    book = _book(
        instrument_id,
        f"SYNTHETIC_TEST_ONLY:decision-{kind}",
        identity=_identity(),
        exchange_time=exchange_time or T0 - timedelta(milliseconds=50),
        asks=asks,
        bids=bids,
        minimum=minimum,
    )
    granularity = synthetic_quantity_granularity(
        instrument_id=instrument_id,
        quantity_step=step,
        minimum_quantity=minimum,
        scenario_id=f"SYNTHETIC_TEST_ONLY:{kind}-granularity",
    )
    return S2OptionLegEvidence(
        option_type=kind,  # type: ignore[arg-type]
        expiry_utc=expiry,
        strike_usdc_per_btc=D("100000"),
        contract_size_btc_per_contract=D("1"),
        quantity_granularity=granularity,
        metadata_record_id=f"SYNTHETIC_TEST_ONLY:metadata-{kind}",
        metadata_available_at_utc=T0 - timedelta(milliseconds=75),
        metadata_source_sequence=1,
        metadata_source_sha256=None,
        decision_book=book,
    )


def _opportunity(
    fee_schedule: FeeSchedule,
    *,
    call: S2OptionLegEvidence | None = None,
    put: S2OptionLegEvidence | None = None,
    quantity: Decimal = QTY,
    stress_books: tuple[S2BookSnapshot, ...] = (),
    trades: tuple[S2PublicTradeEvidence, ...] = (),
    delivery_sensitivity: S2DeliveryFeeSensitivity | None = None,
    contract_terms=None,
    terminal_distribution=None,
    future_expiry: datetime = EXPIRY,
) -> S2OptionOpportunity:
    call = call or _leg("call", CALL_ID)
    put = put or _leg("put", PUT_ID)
    identity = _identity()
    index = S2DecisionIndexEvidence(
        price_usdc_per_btc=D("60000"),
        source_record_id="SYNTHETIC_TEST_ONLY:index",
        source_sequence=95,
        exchange_time_utc=T0 - timedelta(milliseconds=25),
        available_at_utc=T0 - timedelta(milliseconds=20),
        data_identity=identity,
        source_integrity_valid=True,
        sequence_gap_free=True,
        source_record_sha256=None,
        synthetic_test_only=True,
    )
    future = S2MatchingExpiryFutureEvidence(
        instrument_id="BTC_USDC-08OCT26",
        expiry_utc=future_expiry,
        best_bid_usdc_per_btc=D("99999"),
        best_ask_usdc_per_btc=D("100001"),
        selected_reference_usdc_per_btc=D("100000"),
        selection_method_id="SYNTHETIC_TEST_ONLY:ATM_FORWARD_REFERENCE",
        source_record_id="SYNTHETIC_TEST_ONLY:future",
        source_sequence=96,
        exchange_time_utc=T0 - timedelta(milliseconds=25),
        available_at_utc=T0 - timedelta(milliseconds=20),
        data_identity=identity,
        source_integrity_valid=True,
        sequence_gap_free=True,
        source_record_sha256=None,
        synthetic_test_only=True,
    )
    return S2OptionOpportunity(
        opportunity_id="SYNTHETIC_TEST_ONLY:opportunity-1",
        decision_time_utc=T0,
        call=call,
        put=put,
        quantity_btc=quantity,
        decision_index=index,
        matching_expiry_future=future,
        fee_schedule=fee_schedule,
        stress_books=stress_books,
        trades=trades,
        delivery_sensitivity=delivery_sensitivity,
        contract_terms=contract_terms,
        terminal_distribution=terminal_distribution,
    )


def _later_book(
    instrument_id: str,
    index: int,
    at: datetime,
    *,
    ask: str,
    amount: str = "0.1",
) -> S2BookSnapshot:
    identity = _identity(at, 200 + index)
    return _book(
        instrument_id,
        f"SYNTHETIC_TEST_ONLY:later-book-{instrument_id[-1]}-{index}",
        identity=identity,
        exchange_time=at,
        asks=((ask, amount),),
        minimum=D("0.02") if instrument_id == CALL_ID else D("0.015"),
    )


def _trade(
    trade_id: str,
    *,
    instrument_id: str = CALL_ID,
    at: datetime = T0,
    amount: Decimal = DEFAULT_TRADE_AMOUNT,
    side: str = "buy",
    sequence: int = 300,
) -> S2PublicTradeEvidence:
    available = at + timedelta(milliseconds=1)
    return S2PublicTradeEvidence(
        trade_id=trade_id,
        instrument_id=instrument_id,
        aggressor_side=side,  # type: ignore[arg-type]
        price_usdc_per_btc=D("11"),
        amount_btc=amount,
        source_record_id=f"SYNTHETIC_TEST_ONLY:trade-record-{trade_id}",
        source_sequence=sequence,
        exchange_time_utc=at,
        available_at_utc=available,
        data_identity=_identity(available, sequence),
        source_integrity_valid=True,
        sequence_gap_free=True,
        source_record_sha256=None,
        synthetic_test_only=True,
    )


def _all_horizon_books() -> tuple[S2BookSnapshot, ...]:
    horizons = (
        timedelta(milliseconds=100),
        timedelta(seconds=1),
        timedelta(seconds=5),
        timedelta(seconds=30),
    )
    call_asks = ("13", "11", "9", "10")
    put_asks = ("10", "9", "8", "9")
    values: list[S2BookSnapshot] = []
    index = 1
    for instrument_id, prices in ((CALL_ID, call_asks), (PUT_ID, put_asks)):
        for horizon, ask in zip(horizons, prices, strict=True):
            values.append(_later_book(instrument_id, index, T0 + horizon, ask=ask))
            index += 1
    return tuple(values)


def _delivery_sensitivity(
    price: str = "101000",
    fee_bearing_legs: tuple[Literal["call", "put"], ...] = ("put", "call"),
) -> S2DeliveryFeeSensitivity:
    return S2DeliveryFeeSensitivity(
        fee_bearing_legs=fee_bearing_legs,
        scenario_id="SYNTHETIC_TEST_ONLY:delivery-row-scenario",
        synthetic_outcome=S2SyntheticDeliveryOutcome(
            scenario_id="SYNTHETIC_TEST_ONLY:delivery-outcome",
            expiry_utc=EXPIRY,
            delivery_price_usdc_per_btc=D(price),
            available_at_utc=EXPIRY + timedelta(minutes=1),
        ),
    )


def _synthetic_delivery_fee_opportunity(
    fee_schedule: FeeSchedule,
    contract_terms: BtcUsdcOptionContractTerms,
    *,
    delivery_price: str,
    quantity: Decimal = FEE_SCENARIO_QTY_BTC,
) -> S2OptionOpportunity:
    call = replace(
        _leg("call", "BTC_USDC-08OCT26-83500-C"),
        strike_usdc_per_btc=D("83500"),
    )
    put = replace(
        _leg("put", "BTC_USDC-08OCT26-83500-P"),
        strike_usdc_per_btc=D("83500"),
    )
    return _opportunity(
        fee_schedule,
        call=call,
        put=put,
        quantity=quantity,
        delivery_sensitivity=_delivery_sensitivity(delivery_price, fee_bearing_legs=()),
        contract_terms=contract_terms,
    )


def _selected_authoritative_delivery_fee(
    result: S2CostEvidenceResult,
) -> S2DeliveryFeeBranchResult:
    return next(
        item
        for item in result.delivery_fee_branches
        if item.branch is S2DeliveryFeeBranch.AUTHORITATIVE_APPLIES
    )


def _synthetic_terminal_distribution():
    historical = tuple(
        synthetic_delivery_return_pair_for_test(
            dataset_identity=f"SYNTHETIC_TEST_ONLY:history-{index}",
            decision_time_utc=datetime(2026, 10, 4 + index, 9, tzinfo=UTC),
            decision_reference_price=D("60000"),
            decision_reference_source_record_id=f"SYNTHETIC_TEST_ONLY:history-index-{index}",
            target_expiry_utc=datetime(2026, 10, 5 + index, 8, tzinfo=UTC),
            outcome_availability_utc=datetime(2026, 10, 6, 15, tzinfo=UTC),
            delivery_price=D("60200") if index == 0 else D("59800"),
        )
        for index in range(2)
    )
    return estimate_synthetic_delivery_price_pstar_for_test(
        dataset_identity="SYNTHETIC_TEST_ONLY:current-index",
        decision_cutoff_utc=T0,
        decision_reference_price=D("60000"),
        decision_reference_source_record_id="SYNTHETIC_TEST_ONLY:current-index-record",
        target_expiry_utc=EXPIRY,
        historical_pairs=historical,
    )


def test_valid_two_leg_visible_depth_walk_has_exact_common_quantity(fee_schedule) -> None:
    result = evaluate_s2_cost_opportunity(_opportunity(fee_schedule))
    assert result.visible_book_execution_feasible is True
    assert result.quantity_btc == D("0.03")
    assert result.component("entry_debit").amount == D("0.585")
    assert result.classification is S2ResultClassification.INCOMPLETE_REPAIRABLE


def test_common_quantity_uses_smallest_shared_increment() -> None:
    assert derive_common_quantity_btc(D("0.01"), D("0.02"), D("0.015"), D("0.015")) == D("0.03")


@pytest.mark.parametrize("missing_leg", ("call", "put"))
def test_insufficient_initial_depth_is_not_a_trade(fee_schedule, missing_leg: str) -> None:
    call = _leg("call", CALL_ID, depth="0.02") if missing_leg == "call" else _leg("call", CALL_ID)
    put = _leg("put", PUT_ID, depth="0.02") if missing_leg == "put" else _leg("put", PUT_ID)
    result = evaluate_s2_cost_opportunity(_opportunity(fee_schedule, call=call, put=put))
    assert result.classification is S2ResultClassification.INSUFFICIENT_EXECUTION_EVIDENCE
    assert result.visible_book_execution_feasible is False
    assert result.component("entry_debit").amount is None


def test_locked_book_fails_closed(fee_schedule) -> None:
    call = _leg("call", CALL_ID, asks=(("10", "0.03"),), locked=True)
    result = evaluate_s2_cost_opportunity(_opportunity(fee_schedule, call=call))
    assert result.classification is S2ResultClassification.INCOMPLETE_REPAIRABLE
    assert result.component("entry_debit").amount is None


def test_crossed_quote_cannot_be_minted() -> None:
    with pytest.raises((ExecutionEconomicsError, ValueError)):
        synthetic_execution_quote(
            instrument_id=CALL_ID,
            data_identity=_identity(),
            source_record_id="SYNTHETIC_TEST_ONLY:crossed",
            best_bid=D("12"),
            best_ask=D("10"),
            bid_levels=(BookLevel(price=D("12"), amount=D("1")),),
            ask_levels=(BookLevel(price=D("10"), amount=D("1")),),
        )


def test_stale_decision_book_and_wrong_instrument_are_rejected(fee_schedule) -> None:
    stale = _leg("call", CALL_ID, exchange_time=T0 - timedelta(milliseconds=101))
    stale_result = evaluate_s2_cost_opportunity(_opportunity(fee_schedule, call=stale))
    assert stale_result.component("entry_debit").amount is None

    wrong_granularity = synthetic_quantity_granularity(
        instrument_id="BTC_USDC-08OCT26-99900-C",
        quantity_step=D("0.01"),
        minimum_quantity=D("0.02"),
        scenario_id="SYNTHETIC_TEST_ONLY:wrong-instrument",
    )
    wrong_call = replace(_leg("call", CALL_ID), quantity_granularity=wrong_granularity)
    wrong_result = evaluate_s2_cost_opportunity(_opportunity(fee_schedule, call=wrong_call))
    assert wrong_result.classification is S2ResultClassification.INCOMPLETE_REPAIRABLE
    assert wrong_result.component("entry_debit").amount is None


def test_wrong_expiry_is_rejected(fee_schedule) -> None:
    wrong_call = replace(_leg("call", CALL_ID), expiry_utc=EXPIRY + timedelta(days=1))
    result = evaluate_s2_cost_opportunity(_opportunity(fee_schedule, call=wrong_call))
    assert result.component("entry_debit").amount is None
    assert result.classification is S2ResultClassification.INCOMPLETE_REPAIRABLE


@pytest.mark.parametrize("quantity", (D("0"), D("-0.01")))
def test_zero_or_negative_quantity_is_not_a_trade(fee_schedule, quantity: Decimal) -> None:
    with pytest.raises(ValueError, match="S2 common quantity"):
        _opportunity(fee_schedule, quantity=quantity)


def test_non_btc_usdc_option_identity_is_rejected() -> None:
    with pytest.raises(ValueError, match="allowlisted BTC linear USDC option"):
        _leg("call", "BTC_USD-08OCT26-100000-C")


def test_matching_future_must_have_the_same_expiry(fee_schedule) -> None:
    result = evaluate_s2_cost_opportunity(
        _opportunity(fee_schedule, future_expiry=EXPIRY + timedelta(days=1))
    )
    assert result.component("entry_debit").amount is None
    assert result.classification is S2ResultClassification.INCOMPLETE_REPAIRABLE


def test_spread_and_visible_slippage_are_diagnostics_embedded_in_debit(fee_schedule) -> None:
    result = evaluate_s2_cost_opportunity(_opportunity(fee_schedule))
    assert result.component("entry_debit").amount == D("0.585")
    for name in ("spread", "visible_depth_slippage"):
        component = result.component(name)
        assert component.accounting_role is S2AccountingRole.EMBEDDED_IN_ENTRY_DEBIT
        assert component.amount is not None
    assert result.component("entry_debit").accounting_role is S2AccountingRole.ADDITIVE_SCENARIO


def test_public_trading_fee_bound_and_owner_fee_unknown(fee_schedule) -> None:
    result = evaluate_s2_cost_opportunity(_opportunity(fee_schedule))
    fee = result.component("trading_fee")
    assert fee.amount == D("0.073125")
    assert fee.evidence_tier is S2EvidenceTier.PUBLIC_CONSERVATIVE_BOUND
    assert fee.applicability_status.startswith("PUBLIC_SCENARIO_ONLY")
    owner_fee = result.component("owner_effective_fee")
    assert owner_fee.amount is None
    assert owner_fee.status is S2ComponentStatus.UNKNOWN


def test_public_fee_underlying_basis_branch_and_premium_cap_branch(fee_schedule) -> None:
    expensive_call = _leg("call", CALL_ID, asks=(("5000", "0.03"),))
    expensive_put = _leg("put", PUT_ID, asks=(("5000", "0.03"),))
    result = evaluate_s2_cost_opportunity(
        _opportunity(fee_schedule, call=expensive_call, put=expensive_put)
    )
    assert result.component("trading_fee").amount == D("1.08")
    capped = evaluate_s2_cost_opportunity(_opportunity(fee_schedule))
    assert capped.component("trading_fee").amount == D("0.073125")


def test_delivery_fee_has_explicit_daily_row_and_unresolved_branches(
    fee_schedule, contract_terms
) -> None:
    sensitivity = _delivery_sensitivity()
    result = evaluate_s2_cost_opportunity(
        _opportunity(
            fee_schedule,
            delivery_sensitivity=sensitivity,
            contract_terms=contract_terms,
        )
    )
    branches = {item.branch: item for item in result.delivery_fee_branches}
    assert branches[S2DeliveryFeeBranch.DAILY_EXEMPT].amount_usdc == D("0")
    assert branches[S2DeliveryFeeBranch.DAILY_EXEMPT].status is S2ComponentStatus.SCENARIO_ONLY
    assert branches[S2DeliveryFeeBranch.ROW_APPLIES].amount_usdc is not None
    assert (
        branches[S2DeliveryFeeBranch.ROW_APPLIES].evidence_tier is S2EvidenceTier.PUBLIC_STRESS_ONLY
    )
    assert branches[S2DeliveryFeeBranch.UNRESOLVED].amount_usdc is None
    assert branches[S2DeliveryFeeBranch.UNRESOLVED].status is S2ComponentStatus.UNKNOWN
    authoritative = branches[S2DeliveryFeeBranch.AUTHORITATIVE_APPLIES]
    assert authoritative.selected
    assert authoritative.amount_usdc == D("0.4545")
    assert not branches[S2DeliveryFeeBranch.DAILY_EXEMPT].selected
    assert not branches[S2DeliveryFeeBranch.ROW_APPLIES].selected
    assert not branches[S2DeliveryFeeBranch.UNRESOLVED].selected
    assert result.classification is not S2ResultClassification.COMPLETE_PUBLIC_DEVELOPMENT_ESTIMATE
    assert result.validated_executable_ev is False
    assert result.strategy_trial_registered is False
    assert result.capture_authorized is False
    assert result.live_authorized is False


def test_delivery_row_formula_uses_official_payoff_arithmetic(fee_schedule, contract_terms) -> None:
    sensitivity = _delivery_sensitivity("101000")
    result = evaluate_s2_cost_opportunity(
        _opportunity(
            fee_schedule,
            delivery_sensitivity=sensitivity,
            contract_terms=contract_terms,
        )
    )
    contracts = QTY / contract_terms.contract_multiplier_btc_per_contract
    price = D("101000")
    expected = D("0")
    for role, strike in (("call", D("100000")), ("put", D("100000"))):
        option_value = btc_usdc_option_terminal_payoff_usdc(
            role, price, strike, contracts, contract_terms
        )
        expected += min(
            fee_schedule.delivery_rate * price * QTY,
            fee_schedule.delivery_cap_fraction * option_value,
        )
    assert result.delivery_fee_branches[1].amount_usdc == expected


def test_delivery_row_without_payoff_terms_stays_unknown(fee_schedule) -> None:
    result = evaluate_s2_cost_opportunity(
        _opportunity(fee_schedule, delivery_sensitivity=_delivery_sensitivity())
    )
    row = next(
        item
        for item in result.delivery_fee_branches
        if item.branch is S2DeliveryFeeBranch.ROW_APPLIES
    )
    assert row.amount_usdc is None
    assert row.status is S2ComponentStatus.UNAVAILABLE
    authoritative = next(
        item
        for item in result.delivery_fee_branches
        if item.branch is S2DeliveryFeeBranch.AUTHORITATIVE_APPLIES
    )
    assert authoritative.selected
    assert authoritative.amount_usdc is None
    assert authoritative.status is S2ComponentStatus.UNAVAILABLE


@pytest.mark.parametrize(
    ("delivery_price", "itm_leg"),
    (("100005", "call"), ("99995", "put")),
)
def test_authoritative_fee_is_derived_for_each_itm_leg_only(
    fee_schedule, contract_terms, delivery_price: str, itm_leg: str
) -> None:
    result = evaluate_s2_cost_opportunity(
        _opportunity(
            fee_schedule,
            delivery_sensitivity=_delivery_sensitivity(delivery_price, fee_bearing_legs=()),
            contract_terms=contract_terms,
        )
    )
    authoritative = next(
        item
        for item in result.delivery_fee_branches
        if item.branch is S2DeliveryFeeBranch.AUTHORITATIVE_APPLIES
    )
    assert authoritative.selected
    assert authoritative.origin.value == "SYNTHETIC_TEST_ONLY"
    assert any(
        assumption == f"ITM fee-bearing legs derived from the expiry payoff: {itm_leg}"
        for assumption in authoritative.scenario_assumptions
    )
    price = D(delivery_price)
    intrinsic = D("5") * QTY
    expected = min(
        fee_schedule.delivery_rate * price * QTY,
        fee_schedule.delivery_cap_fraction * intrinsic,
    )
    assert authoritative.amount_usdc == expected
    assert contract_terms.contract_multiplier_btc_per_contract == D("1")
    assert any(
        "no additional fee" in assumption for assumption in authoritative.scenario_assumptions
    )


@pytest.mark.parametrize(
    ("delivery_price", "itm_leg", "expected_base_fee"),
    (("83501.44", "call", "0.12525216"), ("83498.56", "put", "0.12524784")),
)
def test_near_strike_fee_uses_12_5_percent_of_intrinsic_cap_in_usdc(
    fee_schedule: FeeSchedule,
    contract_terms: BtcUsdcOptionContractTerms,
    delivery_price: str,
    itm_leg: Literal["call", "put"],
    expected_base_fee: str,
) -> None:
    opportunity = _synthetic_delivery_fee_opportunity(
        fee_schedule,
        contract_terms,
        delivery_price=delivery_price,
    )
    result = evaluate_s2_cost_opportunity(opportunity)
    authoritative = _selected_authoritative_delivery_fee(result)
    price = D(delivery_price)
    quantity_btc = D("0.01")
    contracts = quantity_btc / contract_terms.contract_multiplier_btc_per_contract
    intrinsic_usdc = btc_usdc_option_terminal_payoff_usdc(
        itm_leg,
        price,
        D("83500"),
        contracts,
        contract_terms,
    )
    base_fee_usdc = fee_schedule.delivery_rate * price * quantity_btc
    intrinsic_cap_usdc = fee_schedule.delivery_cap_fraction * intrinsic_usdc

    assert contract_terms.contract_multiplier_btc_per_contract == D("1")
    assert contract_terms.price_unit == "USDC_PER_BTC"
    assert contract_terms.payout_currency == "USDC"
    assert quantity_btc == D("0.01")
    assert contracts == D("0.01")
    assert intrinsic_usdc == D("0.0144")
    assert base_fee_usdc == D(expected_base_fee)
    assert intrinsic_cap_usdc == D("0.0018")
    assert authoritative.amount_usdc == min(base_fee_usdc, intrinsic_cap_usdc)
    assert authoritative.amount_usdc == D("0.0018")
    assert authoritative.evidence_tier is S2EvidenceTier.PUBLIC_STRESS_ONLY
    assert any(
        assumption == f"ITM fee-bearing legs derived from the expiry payoff: {itm_leg}"
        for assumption in authoritative.scenario_assumptions
    )
    assert any(
        "no additional fee is added for the matching future generated by option settlement"
        in assumption
        for assumption in authoritative.scenario_assumptions
    )


def test_atm_delivery_scenario_has_no_itm_legs_or_fee(
    fee_schedule: FeeSchedule,
    contract_terms: BtcUsdcOptionContractTerms,
) -> None:
    result = evaluate_s2_cost_opportunity(
        _synthetic_delivery_fee_opportunity(
            fee_schedule,
            contract_terms,
            delivery_price="83500",
        )
    )
    authoritative = _selected_authoritative_delivery_fee(result)

    assert authoritative.amount_usdc == D("0")
    assert any(
        "ITM fee-bearing legs derived from the expiry payoff: none" in assumption
        for assumption in authoritative.scenario_assumptions
    )


def test_intrinsic_cap_and_fee_scale_with_btc_quantity(
    fee_schedule: FeeSchedule,
    contract_terms: BtcUsdcOptionContractTerms,
) -> None:
    amounts = tuple(
        _selected_authoritative_delivery_fee(
            evaluate_s2_cost_opportunity(
                _synthetic_delivery_fee_opportunity(
                    fee_schedule,
                    contract_terms,
                    delivery_price="83501.44",
                    quantity=quantity,
                )
            )
        ).amount_usdc
        for quantity in (D("0.01"), D("0.03"))
    )

    assert amounts == (D("0.0018"), D("0.0054"))
    assert amounts[1] == amounts[0] * D("3")


def test_delivery_fee_increases_with_settlement_price_in_base_fee_region(
    fee_schedule: FeeSchedule,
    contract_terms: BtcUsdcOptionContractTerms,
) -> None:
    results = tuple(
        evaluate_s2_cost_opportunity(
            _synthetic_delivery_fee_opportunity(
                fee_schedule,
                contract_terms,
                delivery_price=price,
            )
        )
        for price in ("85000", "90000")
    )
    fees = tuple(_selected_authoritative_delivery_fee(result).amount_usdc for result in results)
    deep_call_intrinsic = btc_usdc_option_terminal_payoff_usdc(
        "call",
        D("90000"),
        D("83500"),
        D("0.01"),
        contract_terms,
    )

    assert fees == (D("0.1275"), D("0.135"))
    assert fees[0] == fee_schedule.delivery_rate * D("85000") * D("0.01")
    assert fees[1] == fee_schedule.delivery_rate * D("90000") * D("0.01")
    assert deep_call_intrinsic == D("65")
    assert fee_schedule.delivery_cap_fraction * deep_call_intrinsic == D("8.125")
    assert fees[1] < fee_schedule.delivery_cap_fraction * deep_call_intrinsic


def test_exact_matching_expiry_future_is_accepted_for_delivery_fee_scenario(
    fee_schedule: FeeSchedule,
    contract_terms: BtcUsdcOptionContractTerms,
) -> None:
    opportunity = _synthetic_delivery_fee_opportunity(
        fee_schedule,
        contract_terms,
        delivery_price="83501.44",
    )
    assert opportunity.matching_expiry_future.expiry_utc == opportunity.call.expiry_utc
    assert opportunity.matching_expiry_future.expiry_utc == opportunity.put.expiry_utc

    result = evaluate_s2_cost_opportunity(opportunity)

    assert _selected_authoritative_delivery_fee(result).amount_usdc == D("0.0018")


def test_public_future_mark_is_not_substituted_for_existing_position_netting(
    fee_schedule: FeeSchedule,
    contract_terms: BtcUsdcOptionContractTerms,
) -> None:
    opportunity = _synthetic_delivery_fee_opportunity(
        fee_schedule,
        contract_terms,
        delivery_price="83501.44",
    )
    changed_public_future = replace(
        opportunity.matching_expiry_future,
        best_bid_usdc_per_btc=D("70000"),
        best_ask_usdc_per_btc=D("70002"),
        selected_reference_usdc_per_btc=D("70001"),
    )
    changed_opportunity = replace(
        opportunity,
        matching_expiry_future=changed_public_future,
    )

    original_fee = _selected_authoritative_delivery_fee(
        evaluate_s2_cost_opportunity(opportunity)
    ).amount_usdc
    changed_fee = _selected_authoritative_delivery_fee(
        evaluate_s2_cost_opportunity(changed_opportunity)
    ).amount_usdc

    assert original_fee == changed_fee == D("0.0018")


@pytest.mark.parametrize("invalid_price", (D("0"), D("-1"), D("NaN"), D("Infinity")))
def test_invalid_delivery_prices_are_rejected(invalid_price: Decimal) -> None:
    with pytest.raises(ValueError, match="synthetic delivery price"):
        S2SyntheticDeliveryOutcome(
            scenario_id="SYNTHETIC_TEST_ONLY:invalid-delivery-price",
            expiry_utc=EXPIRY,
            delivery_price_usdc_per_btc=invalid_price,
            available_at_utc=EXPIRY + timedelta(minutes=1),
        )


def test_duplicate_delivery_fee_leg_is_rejected() -> None:
    with pytest.raises(ValueError, match="cannot repeat a fee-bearing leg"):
        S2DeliveryFeeSensitivity(
            fee_bearing_legs=("call", "call"),
            scenario_id="SYNTHETIC_TEST_ONLY:duplicate-delivery-fee-leg",
            synthetic_outcome=S2SyntheticDeliveryOutcome(
                scenario_id="SYNTHETIC_TEST_ONLY:duplicate-delivery-outcome",
                expiry_utc=EXPIRY,
                delivery_price_usdc_per_btc=D("83501.44"),
                available_at_utc=EXPIRY + timedelta(minutes=1),
            ),
        )


def test_zero_intrinsic_straddle_has_no_itm_delivery_fee_legs(fee_schedule, contract_terms) -> None:
    result = evaluate_s2_cost_opportunity(
        _opportunity(
            fee_schedule,
            delivery_sensitivity=_delivery_sensitivity("100000", fee_bearing_legs=()),
            contract_terms=contract_terms,
        )
    )
    authoritative = next(
        item
        for item in result.delivery_fee_branches
        if item.branch is S2DeliveryFeeBranch.AUTHORITATIVE_APPLIES
    )
    assert authoritative.selected
    assert authoritative.amount_usdc == D("0")
    assert any(
        "ITM fee-bearing legs derived from the expiry payoff: none" in assumption
        for assumption in authoritative.scenario_assumptions
    )


def test_unsupported_historical_delivery_dates_select_unresolved(fee_schedule) -> None:
    boundary = fee_schedule.daily_delivery_research_authority_from_utc
    assert boundary is not None
    opportunity = _opportunity(fee_schedule)
    pre_evidence_decision = replace(
        opportunity,
        decision_time_utc=boundary - timedelta(seconds=1),
    )
    pre_decision_branches = _delivery_fee_branches(pre_evidence_decision)
    selected_pre_decision = [item for item in pre_decision_branches if item.selected]
    assert len(selected_pre_decision) == 1
    assert selected_pre_decision[0].branch is S2DeliveryFeeBranch.UNRESOLVED

    historical_expiry = boundary - timedelta(days=1)
    historical_opportunity = replace(
        opportunity,
        decision_time_utc=boundary,
        call=replace(opportunity.call, expiry_utc=historical_expiry),
        put=replace(opportunity.put, expiry_utc=historical_expiry),
        matching_expiry_future=replace(
            opportunity.matching_expiry_future,
            expiry_utc=historical_expiry,
        ),
    )
    historical_branches = _delivery_fee_branches(historical_opportunity)
    selected_historical = [item for item in historical_branches if item.selected]
    assert len(selected_historical) == 1
    assert selected_historical[0].branch is S2DeliveryFeeBranch.UNRESOLVED


def test_residual_impact_is_public_market_response_stress(fee_schedule) -> None:
    post = _later_book(CALL_ID, 1, T0 + timedelta(milliseconds=100), ask="13")
    opportunity = _opportunity(
        fee_schedule,
        stress_books=(post,),
        trades=(_trade("impact-trade"),),
    )
    result = evaluate_s2_cost_opportunity(opportunity)
    observation = result.impact_observations[0]
    assert observation.amount_usdc == D("0.06")
    assert observation.result_label == "PUBLIC_MARKET_RESPONSE_STRESS"
    assert observation.window.evidence_tier is S2EvidenceTier.PUBLIC_STRESS_ONLY


def test_stress_trigger_window_is_half_open_and_independent_of_markout(fee_schedule) -> None:
    trades = (
        _trade("at-cutoff", at=T0, sequence=301),
        _trade("inside-window", at=T0 + timedelta(seconds=29, milliseconds=999), sequence=302),
        _trade("at-window-end", at=T0 + timedelta(seconds=30), sequence=303),
        _trade("after-window", at=T0 + timedelta(seconds=30, milliseconds=1), sequence=304),
    )
    without_markout_books = evaluate_s2_cost_opportunity(_opportunity(fee_schedule, trades=trades))
    markout_books = (
        _later_book(CALL_ID, 1, T0 + timedelta(seconds=30, milliseconds=100), ask="1000"),
        _later_book(CALL_ID, 2, T0 + timedelta(seconds=31), ask="10"),
        _later_book(CALL_ID, 3, T0 + timedelta(seconds=35), ask="1000"),
        _later_book(CALL_ID, 4, T0 + timedelta(seconds=60), ask="10"),
    )
    with_markout_books = evaluate_s2_cost_opportunity(
        _opportunity(fee_schedule, stress_books=markout_books, trades=trades)
    )

    assert S2_STRESS_TRADE_TRIGGER_WINDOW_SECONDS == 30
    expected_eligible = {
        "at-cutoff",
        "inside-window",
    }
    assert {
        item.trade_id for item in without_markout_books.impact_observations
    } == expected_eligible
    assert {item.trade_id for item in with_markout_books.impact_observations} == expected_eligible
    assert {
        item.trade_id for item in without_markout_books.markout_observations
    } == expected_eligible
    assert {item.trade_id for item in with_markout_books.markout_observations} == expected_eligible
    assert with_markout_books.classification is S2ResultClassification.INCOMPLETE_REPAIRABLE
    assert all(item.trade_id != "at-window-end" for item in with_markout_books.markout_observations)


def test_all_eligible_trades_are_retained_in_canonical_event_order(fee_schedule) -> None:
    later = _trade("later", at=T0 + timedelta(seconds=2), sequence=302)
    earlier = _trade("earlier", at=T0 + timedelta(seconds=1), sequence=301)
    first = evaluate_s2_cost_opportunity(_opportunity(fee_schedule, trades=(later, earlier)))
    permuted = evaluate_s2_cost_opportunity(_opportunity(fee_schedule, trades=(earlier, later)))

    assert tuple(item.trade_id for item in first.impact_observations) == ("earlier", "later")
    assert tuple(item.trade_id for item in permuted.impact_observations) == ("earlier", "later")
    assert {item.trade_id for item in first.markout_observations} == {"earlier", "later"}


def test_call_and_put_stress_streams_remain_instrument_specific(fee_schedule) -> None:
    trade_time = T0 + timedelta(seconds=2)
    trade = _trade("put-only-trigger", instrument_id=PUT_ID, at=trade_time)
    books = (
        _later_book(PUT_ID, 1, trade_time - timedelta(milliseconds=1), ask="10"),
        _later_book(PUT_ID, 2, trade_time + timedelta(milliseconds=100), ask="11"),
        _later_book(PUT_ID, 3, trade_time + timedelta(seconds=1), ask="12"),
        _later_book(PUT_ID, 4, trade_time + timedelta(seconds=5), ask="13"),
        _later_book(PUT_ID, 5, trade_time + timedelta(seconds=30), ask="14"),
    )
    result = evaluate_s2_cost_opportunity(
        _opportunity(fee_schedule, stress_books=books, trades=(trade,))
    )

    assert result.impact_observations[0].window is not None
    assert result.impact_observations[0].window.instrument_id == PUT_ID
    assert {
        item.window.instrument_id for item in result.markout_observations if item.window is not None
    } == {PUT_ID}
    assert {item.trade_id for item in result.markout_observations} == {"put-only-trigger"}


def test_impact_keeps_sell_trades_when_size_is_at_least_q_and_does_not_zero_missing_data(
    fee_schedule,
) -> None:
    seller = _trade("seller", side="sell", amount=QTY)
    small_buyer = _trade("small-buyer", side="buy", amount=D("0.01"), sequence=301)
    result = evaluate_s2_cost_opportunity(_opportunity(fee_schedule, trades=(seller, small_buyer)))

    assert tuple(item.trade_id for item in result.impact_observations) == ("seller",)
    assert result.impact_observations[0].status is S2ComponentStatus.UNAVAILABLE
    assert result.impact_observations[0].amount_usdc is None
    assert result.impact_observations[0].failure_reason == (
        "IMPACT_REQUIRES_MATCHED_PRE_BOOK_AND_POST_100MS_BOOK"
    )
    assert {item.trade_id for item in result.markout_observations} == {"small-buyer"}
    assert all(item.amount_usdc is None for item in result.markout_observations)


def test_unknown_aggressor_side_is_rejected_not_treated_as_buyer() -> None:
    with pytest.raises(ValueError, match="aggressor side must be buy or sell"):
        _trade("unknown-side", side="unknown")


def test_trade_from_an_unselected_expiry_invalidates_opportunity(fee_schedule) -> None:
    wrong_expiry = _trade(
        "wrong-expiry",
        instrument_id="BTC_USDC-09OCT26-100000-C",
    )
    result = evaluate_s2_cost_opportunity(_opportunity(fee_schedule, trades=(wrong_expiry,)))

    assert result.classification is S2ResultClassification.INCOMPLETE_REPAIRABLE
    assert result.component("entry_debit").failure_reason == (
        "TRADE_INSTRUMENT_OUT_OF_SCOPE:BTC_USDC-09OCT26-100000-C"
    )


def test_missing_size_matched_trade_does_not_become_zero_impact(fee_schedule) -> None:
    result = evaluate_s2_cost_opportunity(
        _opportunity(fee_schedule, trades=(_trade("small-trade", amount=D("0.01")),))
    )
    assert result.impact_observations[0].status is S2ComponentStatus.UNAVAILABLE
    assert result.impact_observations[0].amount_usdc is None


def test_first_valid_post_horizon_book_is_used_without_interpolation(fee_schedule) -> None:
    later = _later_book(CALL_ID, 1, T0 + timedelta(milliseconds=250), ask="13")
    result = evaluate_s2_cost_opportunity(
        _opportunity(fee_schedule, stress_books=(later,), trades=(_trade("late-book-trade"),))
    )
    assert result.impact_observations[0].amount_usdc == D("0.06")
    assert result.impact_observations[0].window.end_time_utc == T0 + timedelta(milliseconds=250)


def test_book_after_finite_stress_terminal_cannot_satisfy_a_horizon(fee_schedule) -> None:
    late = _later_book(CALL_ID, 50, T0 + timedelta(seconds=61), ask="13")
    late_trade = _trade("late-in-window-trade", at=T0 + timedelta(seconds=29))
    result = evaluate_s2_cost_opportunity(
        _opportunity(fee_schedule, stress_books=(late,), trades=(late_trade,))
    )

    assert result.impact_observations[0].status is S2ComponentStatus.UNAVAILABLE
    assert result.impact_observations[0].amount_usdc is None
    assert all(item.status is S2ComponentStatus.UNAVAILABLE for item in result.markout_observations)
    assert all(item.amount_usdc is None for item in result.markout_observations)


def test_integrity_gap_prevents_decision_book_entry(fee_schedule) -> None:
    call = _leg("call", CALL_ID)
    invalid_book = replace(call.decision_book, sequence_gap_free=False)
    result = evaluate_s2_cost_opportunity(
        _opportunity(fee_schedule, call=replace(call, decision_book=invalid_book))
    )
    assert result.component("entry_debit").amount is None
    assert result.visible_book_execution_feasible is None


@pytest.mark.parametrize(
    ("order", "instrument_id"),
    ((S2LegOrder.CALL_THEN_PUT, PUT_ID), (S2LegOrder.PUT_THEN_CALL, CALL_ID)),
)
@pytest.mark.parametrize("horizon", ("100MS", "1S", "5S", "30S"))
def test_both_leg_orders_at_all_frozen_horizons(
    fee_schedule, order, instrument_id, horizon
) -> None:
    result = evaluate_s2_cost_opportunity(
        _opportunity(fee_schedule, stress_books=_all_horizon_books())
    )
    item = next(
        scenario
        for scenario in result.legging_scenarios
        if scenario.order is order and scenario.horizon_id == horizon
    )
    assert item.second_leg_instrument_id == instrument_id
    assert item.status is S2ComponentStatus.SCENARIO_ONLY
    assert item.incremental_stress_usdc is not None
    assert item.result_label == "STRESS_RESULT"


def test_legging_books_do_not_extend_past_the_frozen_thirty_second_stop(fee_schedule) -> None:
    after_legging_stop = _later_book(
        PUT_ID,
        90,
        T0 + timedelta(seconds=31),
        ask="12",
    )
    result = evaluate_s2_cost_opportunity(
        _opportunity(fee_schedule, stress_books=(after_legging_stop,))
    )
    thirty_second_call_then_put = next(
        item
        for item in result.legging_scenarios
        if item.order is S2LegOrder.CALL_THEN_PUT and item.horizon_id == "30S"
    )

    assert thirty_second_call_then_put.status is S2ComponentStatus.UNAVAILABLE
    assert thirty_second_call_then_put.incremental_stress_usdc is None


def test_missing_second_leg_book_and_insufficient_delayed_depth_are_unavailable(
    fee_schedule,
) -> None:
    no_later = evaluate_s2_cost_opportunity(_opportunity(fee_schedule))
    scenario = next(
        item
        for item in no_later.legging_scenarios
        if item.order is S2LegOrder.CALL_THEN_PUT and item.horizon_id == "100MS"
    )
    assert scenario.status is S2ComponentStatus.UNAVAILABLE
    assert scenario.incremental_stress_usdc is None

    short = _later_book(PUT_ID, 1, T0 + timedelta(milliseconds=100), ask="10", amount="0.02")
    short_result = evaluate_s2_cost_opportunity(_opportunity(fee_schedule, stress_books=(short,)))
    short_scenario = next(
        item
        for item in short_result.legging_scenarios
        if item.order is S2LegOrder.CALL_THEN_PUT and item.horizon_id == "100MS"
    )
    assert short_scenario.status is S2ComponentStatus.UNAVAILABLE
    assert short_scenario.incremental_stress_usdc is None


def test_buyer_markout_sign_and_100ms_is_baseline_only(fee_schedule) -> None:
    books = _all_horizon_books()
    result = evaluate_s2_cost_opportunity(
        _opportunity(fee_schedule, stress_books=books, trades=(_trade("markout"),))
    )
    marks = {item.horizon_id: item for item in result.markout_observations}
    assert marks["100MS"].status is S2ComponentStatus.NOT_ESTIMATED
    assert marks["100MS"].amount_usdc is None
    assert marks["1S"].amount_usdc == D("0.06")
    assert marks["5S"].amount_usdc == D("0.12")
    assert marks["30S"].amount_usdc == D("0.09")
    assert all(item.evidence_tier is S2EvidenceTier.PUBLIC_STRESS_ONLY for item in marks.values())


def test_missing_markout_horizons_stay_unavailable_not_zero(fee_schedule) -> None:
    result = evaluate_s2_cost_opportunity(
        _opportunity(
            fee_schedule,
            stress_books=(_later_book(CALL_ID, 1, T0 + timedelta(milliseconds=100), ask="13"),),
            trades=(_trade("markout-incomplete"),),
        )
    )
    marks = {item.horizon_id: item for item in result.markout_observations}
    assert marks["100MS"].status is S2ComponentStatus.NOT_ESTIMATED
    assert marks["1S"].status is S2ComponentStatus.UNAVAILABLE
    assert marks["1S"].amount_usdc is None


def test_joint_stress_charges_overlapping_interval_once_and_adds_disjoint(fee_schedule) -> None:
    start = T0
    middle = T0 + timedelta(seconds=1)
    end = T0 + timedelta(seconds=2)
    late = T0 + timedelta(seconds=4)
    windows = (
        S2StressWindow(
            S2StressKind.RESIDUAL_IMPACT, "impact", CALL_ID, start, end, "a", "c", D("6")
        ),
        S2StressWindow(S2StressKind.LEGGING, "legging", CALL_ID, start, middle, "a", "b", D("4")),
        S2StressWindow(
            S2StressKind.ADVERSE_SELECTION, "markout", CALL_ID, middle, end, "b", "c", D("3")
        ),
        S2StressWindow(S2StressKind.LEGGING, "disjoint", CALL_ID, end, late, "c", "d", D("2")),
    )
    joint = compose_joint_stress(windows)
    assert joint.amount_usdc == D("8")
    assert joint.result_label == "STRESS_RESULT"
    assert set(joint.charged_window_ids) == {"impact", "disjoint"}
    assert set(joint.deduplicated_window_ids) == {"legging", "markout"}


def test_identical_impact_and_legging_window_is_deduplicated(fee_schedule) -> None:
    start = T0
    end = T0 + timedelta(milliseconds=100)
    windows = (
        S2StressWindow(
            S2StressKind.RESIDUAL_IMPACT, "impact", CALL_ID, start, end, "a", "b", D("5")
        ),
        S2StressWindow(S2StressKind.LEGGING, "legging", CALL_ID, start, end, "a", "b", D("7")),
    )
    joint = compose_joint_stress(windows)
    assert joint.amount_usdc == D("7")
    assert joint.charged_window_ids == ("legging",)
    assert joint.deduplicated_window_ids == ("impact",)


def test_visible_depth_feasibility_does_not_validate_actual_fill(fee_schedule) -> None:
    result = evaluate_s2_cost_opportunity(_opportunity(fee_schedule))
    assert result.visible_book_execution_feasible is True
    assert result.actual_fill_probability_validated is False
    assert result.component("visible_book_nonfill").status is S2ComponentStatus.NOT_ESTIMATED


def test_component_tiers_and_stress_cannot_be_relabelled_as_expected_cost(fee_schedule) -> None:
    result = evaluate_s2_cost_opportunity(
        _opportunity(
            fee_schedule,
            stress_books=(_later_book(CALL_ID, 1, T0 + timedelta(milliseconds=100), ask="13"),),
            trades=(_trade("tier-trade"),),
        )
    )
    assert result.component("entry_debit").evidence_tier is S2EvidenceTier.DETERMINISTIC_VERSIONED
    assert result.component("trading_fee").evidence_tier is S2EvidenceTier.PUBLIC_CONSERVATIVE_BOUND
    assert result.markout_observations[1].evidence_tier is S2EvidenceTier.PUBLIC_STRESS_ONLY
    with pytest.raises(ValueError, match="cannot be relabeled"):
        S2StressWindow(
            S2StressKind.LEGGING,
            "forged",
            CALL_ID,
            T0,
            T0 + timedelta(seconds=1),
            "a",
            "b",
            D("1"),
            S2EvidenceTier.PUBLIC_EMPIRICAL_DEVELOPMENT_ESTIMATE,
        )


def test_incomplete_required_evidence_never_emits_executable_ev(fee_schedule) -> None:
    result = evaluate_s2_cost_opportunity(_opportunity(fee_schedule))
    assert result.classification is S2ResultClassification.INCOMPLETE_REPAIRABLE
    assert result.component("model_risk_reserve").amount is None
    assert result.validated_executable_ev is False


def test_terminal_payout_reuses_official_payoff_path_with_synthetic_authority(
    fee_schedule, contract_terms
) -> None:
    result = evaluate_s2_cost_opportunity(
        _opportunity(
            fee_schedule,
            contract_terms=contract_terms,
            terminal_distribution=_synthetic_terminal_distribution(),
        )
    )
    assert result.terminal_payout is not None
    assert result.terminal_payout.authority_scope == "SYNTHETIC_TEST_ONLY"
    assert result.terminal_payout.payoff_model_id == contract_terms.model_id
    assert result.terminal_payout.execution_validated is False


def test_synthetic_straddle_scenario_keeps_payoff_costs_and_unknowns_separate(
    fee_schedule: FeeSchedule,
    contract_terms: BtcUsdcOptionContractTerms,
) -> None:
    delivery_price = D("83501.44")
    opportunity = _synthetic_delivery_fee_opportunity(
        fee_schedule,
        contract_terms,
        delivery_price=str(delivery_price),
        quantity=QTY,
    )
    historical_pair = synthetic_delivery_return_pair_for_test(
        dataset_identity="SYNTHETIC_TEST_ONLY:cost-guardrail-history",
        decision_time_utc=datetime(2026, 10, 4, 9, tzinfo=UTC),
        decision_reference_price=D("83500"),
        decision_reference_source_record_id="SYNTHETIC_TEST_ONLY:history-reference",
        target_expiry_utc=datetime(2026, 10, 5, 8, tzinfo=UTC),
        outcome_availability_utc=datetime(2026, 10, 6, 15, tzinfo=UTC),
        delivery_price=delivery_price,
    )
    distribution = estimate_synthetic_delivery_price_pstar_for_test(
        dataset_identity="SYNTHETIC_TEST_ONLY:cost-guardrail-current",
        decision_cutoff_utc=T0,
        decision_reference_price=D("83500"),
        decision_reference_source_record_id="SYNTHETIC_TEST_ONLY:current-reference",
        target_expiry_utc=EXPIRY,
        historical_pairs=(historical_pair,),
    )
    result = evaluate_s2_cost_opportunity(replace(opportunity, terminal_distribution=distribution))

    assert result.terminal_payout is not None
    payout = result.terminal_payout
    assert payout.authority_scope == "SYNTHETIC_TEST_ONLY"
    assert payout.execution_costs_included is False
    assert payout.entry_debit_subtracted is False
    entry_debit_amount = result.component("entry_debit").amount
    assert entry_debit_amount == D("0.585")
    assert entry_debit_amount is not None
    for name in ("spread", "visible_depth_slippage"):
        assert result.component(name).accounting_role is S2AccountingRole.EMBEDDED_IN_ENTRY_DEBIT
    trading_fee = result.component("trading_fee")
    assert trading_fee.amount == D("0.073125")
    trading_fee_amount = trading_fee.amount
    assert trading_fee_amount is not None
    assert trading_fee.status is S2ComponentStatus.SCENARIO_ONLY
    assert trading_fee.applicability_status == (
        f"PUBLIC_SCENARIO_ONLY; EFFECTIVITY={fee_schedule.effectivity_state}; OWNER_FEE_UNKNOWN"
    )
    delivery_fee = _selected_authoritative_delivery_fee(result)
    assert delivery_fee.amount_usdc == D("0.0054")
    delivery_fee_amount = delivery_fee.amount_usdc
    assert delivery_fee_amount is not None
    assert delivery_fee.status is S2ComponentStatus.SCENARIO_ONLY
    assert "ITM fee-bearing legs derived from the expiry payoff: call" in (
        delivery_fee.scenario_assumptions
    )
    assert any(
        "public schedule scenario" in assumption
        and "not an owner-effective realized fee" in assumption
        for assumption in delivery_fee.scenario_assumptions
    )

    # Conditional synthetic full-fill arithmetic; the extra impact amount is a declared
    # fixture assumption, not an estimate from OV1 or market evidence.
    explicit_synthetic_impact_assumption = D("0.001")
    modeled_net = (
        payout.expected_physical_terminal_payout_usdc
        - entry_debit_amount
        - trading_fee_amount
        - delivery_fee_amount
        - explicit_synthetic_impact_assumption
    )
    assert modeled_net < D("0")
    assert result.component("visible_book_nonfill").status is S2ComponentStatus.NOT_ESTIMATED
    assert result.component("visible_book_nonfill").amount is None
    assert result.component("owner_effective_fee").status is S2ComponentStatus.UNKNOWN
    assert result.component("owner_effective_fee").amount is None
    assert result.component("model_risk_reserve").amount is None
    assert result.joint_stress.status == "NO_STRESS_EVIDENCE"
    assert result.validated_executable_ev is False


def test_input_order_permutation_has_identical_identity(fee_schedule) -> None:
    books = _all_horizon_books()
    trades = (_trade("trade-a", sequence=301), _trade("trade-b", sequence=302))
    left = evaluate_s2_cost_opportunity(
        _opportunity(fee_schedule, stress_books=books, trades=trades)
    )
    right = evaluate_s2_cost_opportunity(
        _opportunity(
            fee_schedule, stress_books=tuple(reversed(books)), trades=tuple(reversed(trades))
        )
    )
    assert left.identity_sha256 == right.identity_sha256
    assert left.input_evidence_sha256 == right.input_evidence_sha256
    assert left.input_source_record_ids == right.input_source_record_ids


def test_identical_input_reproduces_result_identity(fee_schedule) -> None:
    opportunity = _opportunity(fee_schedule)
    assert (
        evaluate_s2_cost_opportunity(opportunity).identity_sha256
        == evaluate_s2_cost_opportunity(opportunity).identity_sha256
    )


def test_result_has_no_trial_capture_private_or_live_authority(fee_schedule) -> None:
    result = evaluate_s2_cost_opportunity(_opportunity(fee_schedule))
    assert result.strategy_trial_registered is False
    assert result.private_account_access_authorized is False
    assert result.capture_authorized is False
    assert result.live_authorized is False
    assert result.input_source_record_ids == tuple(sorted(result.input_source_record_ids))
    assert len(result.input_evidence_sha256) == 64


def test_source_record_identity_changes_when_decision_index_source_changes(fee_schedule) -> None:
    original = _opportunity(fee_schedule)
    changed_index = replace(
        original.decision_index, source_record_id="SYNTHETIC_TEST_ONLY:index-v2"
    )
    changed = replace(original, decision_index=changed_index)
    left = evaluate_s2_cost_opportunity(original)
    right = evaluate_s2_cost_opportunity(changed)
    assert left.identity_sha256 != right.identity_sha256
    assert changed_index.source_record_id in right.input_source_record_ids


def test_no_stress_evidence_is_unknown_not_zero(fee_schedule) -> None:
    result = evaluate_s2_cost_opportunity(_opportunity(fee_schedule))
    assert result.joint_stress.status == "NO_STRESS_EVIDENCE"
    assert result.joint_stress.amount_usdc is None
