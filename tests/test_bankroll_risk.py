from __future__ import annotations

import pickle
import subprocess
import sys
from copy import copy, deepcopy
from dataclasses import fields, make_dataclass, replace
from decimal import Decimal
from enum import StrEnum
from pathlib import Path
from typing import Any, cast

import pytest

from ov1.domain.enums import CapabilityState, CapitalTier, EvidenceTier
from ov1.execution.economics import (
    OrderSide,
    resolve_option_quote,
    synthetic_execution_quote,
    walk_marketable_order,
)
from ov1.market.data import BookLevel
from ov1.quant.contracts import causal_identity
from ov1.risk import bankroll as bankroll_module
from ov1.risk.bankroll import (
    AuthorityEvidenceState,
    BankrollSnapshot,
    Currency,
    GranularityEvidenceState,
    InstrumentQuantityGranularity,
    LossEvidenceState,
    LossStructure,
    OpenRiskState,
    QuantityState,
    RealisticLoss,
    RiskCapitalInputs,
    RiskCapitalResult,
    RiskCapitalState,
    TreasurySnapshot,
    canonical_capital_tier,
    defined_risk_spread_loss,
    delta_hedged_gamma_loss,
    derive_risk_capital,
    derive_synthetic_risk_capital,
    floor_quantity,
    long_premium_realistic_loss,
    quantity_granularity_from_replay,
    realistic_loss_from_000f,
    synthetic_quantity_granularity,
)
from ov1.risk.money_management import (
    DrawdownGovernorResult,
    FinalFractionResult,
    FinalFractionState,
    FractionEvidenceState,
    FractionInput,
    KellyState,
    compose_final_fraction,
    drawdown_governor,
    drawdown_series,
    empirical_var_cvar,
    fractional_kelly_reference,
    kelly_reference,
    robust_kelly_reference,
)
from ov1.risk.research_decision import (
    BankrollDecisionState,
    BankrollResearchDecision,
    make_bankroll_research_decision,
    validate_bankroll_research_decision,
)
from ov1.risk.ruin import (
    EquityPathScenario,
    IIDScenarioPolicy,
    RiskPeriod,
    RuinSimulationResult,
    RuinThreshold,
    RuinThresholdBasis,
    SimulationSource,
    sample_iid_reference_scenarios,
    simulate_risk_of_ruin,
    validate_ruin_simulation_result,
)
from tests.test_execution_economics import _complete_costs, _final_replay, _quote

D = Decimal


def _risk_capital(
    *,
    venue: str = "1000",
    hedge: str | None = "100",
    fees: str | None = "50",
    settlement: str | None = "25",
    open_risk: str | None = "200",
    locked: str | None = "125",
    synthetic: bool = True,
    source_prefix: str = "ledger",
) -> RiskCapitalResult:
    values = (venue, hedge, fees, settlement, open_risk, locked)
    ids: tuple[str | None, str | None, str | None, str | None, str | None, str | None] = (
        f"{source_prefix}-0" if venue is not None else None,
        f"{source_prefix}-1" if hedge is not None else None,
        f"{source_prefix}-2" if fees is not None else None,
        f"{source_prefix}-3" if settlement is not None else None,
        f"{source_prefix}-4" if open_risk is not None else None,
        f"{source_prefix}-5" if locked is not None else None,
    )
    parsed = tuple(None if value is None else D(value) for value in values)
    return derive_synthetic_risk_capital(
        RiskCapitalInputs(
            currency=Currency.USDC,
            venue_working_capital=parsed[0],
            hedge_reserve=parsed[1],
            fee_reserve=parsed[2],
            settlement_operational_reserve=parsed[3],
            open_risk=parsed[4],
            open_risk_state=(
                OpenRiskState.UNKNOWN
                if parsed[4] is None
                else OpenRiskState.VERIFIED_ZERO
                if parsed[4] == 0
                else OpenRiskState.EXPOSURE_PRESENT
            ),
            locked_requirements=parsed[5],
            deduction_evidence_ids=ids,
            synthetic_scenario=synthetic,
        )
    )


def _fraction(value: str, *, source_prefix: str = "scenario") -> FinalFractionResult:
    names = (
        "f_robust",
        "f_tier",
        "f_strategy",
        "f_portfolio",
        "f_liquidity",
        "f_margin",
        "m_evidence",
        "m_uncertainty",
        "m_drawdown",
        "m_execution",
    )
    return compose_final_fraction(
        tuple(
            FractionInput(
                name,
                D(value) if name == "f_robust" else D("1"),
                f"{source_prefix}:{name}",
                "SYNTHETIC",
                True,
                False,
            )
            for name in names
        ),
        synthetic_scenario=True,
    )


def _granularity(step: str, minimum: str | None = None) -> InstrumentQuantityGranularity:
    return synthetic_quantity_granularity(
        instrument_id="BTC_USDC-28SEP26-84500-C",
        quantity_step=D(step),
        minimum_quantity=D(minimum or step),
        scenario_id="bankroll-test-scenario",
    )


def _same_name_enum(enum_type: Any) -> Any:
    """Build an untrusted enum with the canonical enum's visible type names."""
    return StrEnum(
        enum_type.__name__,
        {member.name: member.value for member in enum_type},
        module=enum_type.__module__,
        qualname=enum_type.__qualname__,
    )


def _decision_for(
    *,
    risk_capital: RiskCapitalResult,
    final_fraction: FinalFractionResult,
    realistic_loss: RealisticLoss,
    granularity: InstrumentQuantityGranularity,
    quantity: Any,
    capital_tier: CapitalTier = CapitalTier.T01,
    drawdown_multiplier: float | None = 1.0,
) -> Any:
    return make_bankroll_research_decision(
        risk_capital=risk_capital,
        capital_tier=capital_tier,
        capability_state=CapabilityState.CAPABLE,
        evidence_tier=EvidenceTier.E0,
        realistic_loss=realistic_loss,
        kelly_reference=None,
        fractional_kelly_reference=None,
        robust_sizing_reference=None,
        final_fraction=final_fraction,
        drawdown_governor=(
            None if drawdown_multiplier is None else DrawdownGovernorResult(drawdown_multiplier)
        ),
        tail_risk=None,
        ruin_simulation=None,
        quantity=quantity,
        granularity=granularity,
        current_drawdown=0.0,
        production_risk_evidence_sufficient=False,
    )


def _snapshot_pair(
    *,
    nav: str = "100",
    venue_equity: str = "100",
    working: str = "100",
    hedge: str = "10",
    fees: str | None = "5",
    settlement: str | None = "5",
    open_risk: str | None = "0",
    locked: str | None = "10",
) -> tuple[BankrollSnapshot, TreasurySnapshot]:
    fee_amount = None if fees is None else D(fees)
    settlement_amount = None if settlement is None else D(settlement)
    bankroll = BankrollSnapshot(
        Currency.USDC,
        total_strategy_nav=D(nav),
        active_trading_capital=D(venue_equity),
        venue_equity=D(venue_equity),
        hedge_reserve=D(hedge),
        fee_reserve=fee_amount,
        settlement_reserve=settlement_amount,
        open_risk=None if open_risk is None else D(open_risk),
        open_risk_state=(
            OpenRiskState.UNKNOWN
            if open_risk is None
            else OpenRiskState.VERIFIED_ZERO
            if D(open_risk) == 0
            else OpenRiskState.EXPOSURE_PRESENT
        ),
        locked_requirements=None if locked is None else D(locked),
    )
    reserve_buffer = D(hedge) + (fee_amount or D(0)) + (settlement_amount or D(0))
    treasury = TreasurySnapshot(
        Currency.USDC,
        D(nav),
        D(0),
        D(working),
        max(D(0), D(working) - reserve_buffer),
        D(hedge),
        reserve_buffer - D(hedge),
        D(0),
        D(0),
    )
    return bankroll, treasury


def _period(
    outcome: float,
    *,
    fraction: float = 0.0,
    withdrawal: float = 0.0,
    available: bool = True,
    model_ok: bool = True,
    execution_ok: bool = True,
    tier: CapitalTier = CapitalTier.T01,
    tail: float = 0.0,
    cost: float = 0.0,
    capacity: float = 1.0,
) -> RiskPeriod:
    return RiskPeriod(
        outcome,
        fraction,
        withdrawal,
        available,
        model_ok,
        execution_ok,
        tier,
        tail,
        cost,
        capacity,
    )


def _scenario(name: str, *periods: RiskPeriod) -> EquityPathScenario:
    return EquityPathScenario(
        name,
        Currency.USDC,
        tuple(periods),
        ((0.0, 1.0), (0.2, 0.5), (0.5, 0.0)),
        None,
        SimulationSource.SYNTHETIC_SCENARIO_REFERENCE,
    )


def test_bankroll_snapshot_keeps_balances_distinct_and_checks_drawdown_basis() -> None:
    snapshot = BankrollSnapshot(
        Currency.USDC,
        total_strategy_nav=D("1200"),
        active_trading_capital=D("800"),
        venue_equity=D("850"),
        free_collateral=D("600"),
        hedge_reserve=D("40"),
        fee_reserve=D("10"),
        settlement_reserve=D("20"),
        treasury_reserve=D("300"),
        withdrawable_profit=D("25"),
        open_risk=D("30"),
        realized_pnl=D("5"),
        unrealized_executable_pnl=D("-2"),
        high_water_mark=D("100"),
        risk_relevant_equity=D("75"),
        current_drawdown=D("0.25"),
        locked_requirements=D("100"),
        open_risk_state=OpenRiskState.EXPOSURE_PRESENT,
    )
    assert snapshot.venue_equity != snapshot.active_trading_capital
    assert snapshot.free_collateral != snapshot.total_strategy_nav
    assert snapshot.current_drawdown == D("0.25")


@pytest.mark.parametrize(
    "kwargs",
    [
        {"hedge_reserve": D("-1")},
        {"fee_reserve": D("NaN")},
        {"withdrawable_profit": D("101"), "total_strategy_nav": D("100")},
        {"venue_equity": D("101"), "total_strategy_nav": D("100")},
        {"high_water_mark": D("99"), "risk_relevant_equity": D("100")},
        {
            "high_water_mark": D("100"),
            "risk_relevant_equity": D("75"),
            "current_drawdown": D("0.1"),
        },
    ],
)
def test_bankroll_snapshot_rejects_invalid_accounting_state(kwargs: dict[str, object]) -> None:
    with pytest.raises(ValueError):
        cast(Any, BankrollSnapshot)(Currency.USDC, **kwargs)


def test_snapshot_bound_risk_capital_cross_validates_nav_and_treasury() -> None:
    bankroll, treasury = _snapshot_pair()
    result = derive_risk_capital(bankroll, treasury)
    assert result.state is RiskCapitalState.COMPLETE_RESEARCH_INPUT
    assert result.amount == D("70")
    assert result.evidence_state.value == "SYNTHETIC_REFERENCE"
    assert result.input_snapshot.bankroll_snapshot_identity == bankroll.content_identity
    assert result.input_snapshot.treasury_snapshot_identity == treasury.content_identity
    assert result.identity == result.input_snapshot.identity

    with pytest.raises(ValueError, match="NAV"):
        derive_risk_capital(bankroll, replace(treasury, total_strategy_nav=D("99")))
    with pytest.raises(ValueError, match="same currency"):
        derive_risk_capital(
            bankroll,
            TreasurySnapshot(
                Currency.USD, D("100"), D("0"), D("100"), D("80"), D("10"), D("10"), D("0"), D("0")
            ),
        )


def test_unbound_working_capital_and_direct_risk_result_cannot_size() -> None:
    bankroll = BankrollSnapshot(Currency.USDC, total_strategy_nav=D("100"), venue_equity=D("100"))
    fake = RiskCapitalInputs(
        Currency.USDC,
        D("1000000"),
        D("0"),
        D("0"),
        D("0"),
        D("0"),
        OpenRiskState.VERIFIED_ZERO,
        D("0"),
        ("base", "hedge", "fees", "settlement", "open", "locked"),
    )
    assert bankroll.total_strategy_nav == D("100")
    assert derive_synthetic_risk_capital(fake).amount == D("1000000")
    with pytest.raises(TypeError, match="bankroll and treasury"):
        derive_risk_capital(cast(Any, fake), cast(Any, fake))

    with pytest.raises(TypeError):
        RiskCapitalResult(
            RiskCapitalState.COMPLETE_RESEARCH_INPUT,
            Currency.USDC,
            D("1000000"),
            (),
            False,
        )
    forged = object.__new__(RiskCapitalResult)
    object.__setattr__(forged, "state", RiskCapitalState.COMPLETE_RESEARCH_INPUT)
    object.__setattr__(forged, "currency", Currency.USDC)
    object.__setattr__(forged, "amount", D("1000000"))
    with pytest.raises(TypeError, match="factory authority"):
        floor_quantity(
            risk_capital=forged,
            final_fraction=_fraction("0.5"),
            realistic_loss=long_premium_realistic_loss(
                currency=Currency.USDC,
                premium_debit_per_btc=D("12"),
                entry_execution_cost_per_btc=D("0"),
                modeled_exit_execution_cost_per_btc=D("0"),
                hedge_reserve_per_btc=D("0"),
                stress_reserve_per_btc=D("0"),
                evidence_state=LossEvidenceState.SYNTHETIC_SCENARIO,
            ),
            granularity=_granularity("0.0001"),
        )


@pytest.mark.parametrize(
    "field",
    ("hedge", "fees", "settlement", "open_risk", "locked"),
)
def test_snapshot_risk_capital_unknown_reserve_stays_incomplete(field: str) -> None:
    result = _risk_capital(**cast(Any, {field: None}))
    assert result.state is RiskCapitalState.RISK_CAPITAL_INCOMPLETE
    assert result.amount is None
    assert result.synthetic_scenario is True
    if field != "hedge":
        bankroll, treasury = _snapshot_pair(**cast(Any, {field: None}))
        snapshot_result = derive_risk_capital(bankroll, treasury)
        assert snapshot_result.state is RiskCapitalState.RISK_CAPITAL_INCOMPLETE
        assert snapshot_result.amount is None


def test_risk_capital_snapshot_is_detached_and_issued_object_is_attested() -> None:
    bankroll, treasury = _snapshot_pair()
    result = derive_risk_capital(bankroll, treasury)
    original_identity = result.identity
    original_snapshot_id = result.input_snapshot.bankroll_snapshot_identity
    with pytest.raises(TypeError):
        copy(result)
    with pytest.raises(TypeError):
        deepcopy(result)
    with pytest.raises(TypeError):
        pickle.dumps(result)
    with pytest.raises((TypeError, ValueError)):
        replace(result, amount=D("999999"))
    object.__setattr__(bankroll, "total_strategy_nav", D("999"))
    assert result.input_snapshot.bankroll_snapshot_identity == original_snapshot_id
    assert result.identity == original_identity

    object.__setattr__(result, "amount", D("999999"))
    with pytest.raises(TypeError, match="factory authority"):
        _ = result.identity


def test_authority_registry_rejects_same_name_snapshot_before_custom_getter() -> None:
    capital = _risk_capital()
    snapshot = capital.input_snapshot
    fake_snapshot_type: Any = make_dataclass(
        "RiskCapitalInputSnapshot",
        [(item.name, item.type) for item in fields(snapshot)],
        frozen=True,
    )
    fake_snapshot_type.__module__ = type(snapshot).__module__
    fake_snapshot_type.__qualname__ = type(snapshot).__qualname__
    getter_calls = 0

    def fake_identity(_self: object) -> str:
        nonlocal getter_calls
        getter_calls += 1
        return "caller-controlled-identity"

    fake_snapshot_type.identity = property(fake_identity)
    fake_snapshot = fake_snapshot_type(*(getattr(snapshot, item.name) for item in fields(snapshot)))
    object.__setattr__(capital, "input_snapshot", fake_snapshot)

    with pytest.raises(TypeError, match="factory authority"):
        bankroll_module._require_risk_capital(capital)
    with pytest.raises(TypeError, match="factory authority"):
        _ = capital.identity
    assert getter_calls == 0


def test_captured_authority_registry_is_unique_immutable_and_uncached() -> None:
    registry = bankroll_module._get_authority_type_registry()
    assert type(registry) is tuple
    assert registry is bankroll_module._get_authority_type_registry()
    assert all(type(entry) is tuple and len(entry) == 3 for entry in registry)

    runtime_types = tuple(entry[0] for entry in registry)
    tokens = tuple(entry[1] for entry in registry)
    enum_types = tuple(entry[0] for entry in registry if entry[2] == "enum")
    dataclass_types = tuple(entry[0] for entry in registry if entry[2] == "dataclass")
    assert len(registry) == 40
    assert len(enum_types) == 17
    assert len(dataclass_types) == 23
    assert len(runtime_types) == len(set(runtime_types))
    assert len(tokens) == len(set(tokens))
    for helper in (
        bankroll_module._authority_type_registry,
        bankroll_module._get_authority_type_registry,
        bankroll_module._registered_authority_type,
        bankroll_module._authority_value,
        bankroll_module._authority_digest,
    ):
        assert not hasattr(helper, "cache_clear")
        assert not hasattr(helper, "cache_info")
        assert not hasattr(helper, "__wrapped__")


def test_registry_and_resolver_rebinding_before_first_issue_is_ineffective() -> None:
    script = """
import ov1.risk.bankroll as b
from tests.test_bankroll_risk import _risk_capital

provider_calls = []
def poisoned_provider():
    provider_calls.append(True)
    return ()

b._authority_type_registry = poisoned_provider
b._get_authority_type_registry = lambda: ()
b._registered_authority_type = lambda value, kind: "caller-token"
b._authority_value = lambda value: ("dataclass", "caller-token", ())
b._authority_digest = lambda value: "caller-digest"

result = _risk_capital()
assert result.synthetic_scenario is True
assert result.identity != "caller-digest"
assert provider_calls == []
print("pre-issue-provider-rebind=INEFFECTIVE")
print("synthetic_scenario=True")
"""
    completed = subprocess.run(
        [sys.executable, "-c", script],
        cwd=Path(__file__).resolve().parents[1],
        check=True,
        capture_output=True,
        text=True,
    )
    assert "pre-issue-provider-rebind=INEFFECTIVE" in completed.stdout
    assert "synthetic_scenario=True" in completed.stdout


def test_registry_resolver_and_serializer_rebinding_cannot_trust_spoofs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    capital = _risk_capital()
    original_snapshot = capital.input_snapshot
    original_evidence = capital.evidence_state
    original_identity = capital.identity
    original_snapshot_identity = original_snapshot.identity
    canonical_registry = bankroll_module._get_authority_type_registry()
    token_by_name = {
        registered_type.__name__: token for registered_type, token, _ in canonical_registry
    }

    fake_snapshot_type: Any = make_dataclass(
        "RiskCapitalInputSnapshot",
        [(item.name, item.type) for item in fields(original_snapshot)],
        frozen=True,
    )
    fake_snapshot_type.__module__ = type(original_snapshot).__module__
    fake_snapshot_type.__qualname__ = type(original_snapshot).__qualname__
    getter_calls = 0

    def fake_identity(_self: object) -> str:
        nonlocal getter_calls
        getter_calls += 1
        return "caller-controlled-identity"

    fake_snapshot_type.identity = property(fake_identity)
    fake_snapshot = fake_snapshot_type(
        *(
            object.__getattribute__(original_snapshot, item.name)
            for item in fields(original_snapshot)
        )
    )
    fake_evidence = _same_name_enum(AuthorityEvidenceState).SYNTHETIC_REFERENCE
    injected_registry = canonical_registry + (
        (type(fake_evidence), token_by_name["AuthorityEvidenceState"], "enum"),
        (fake_snapshot_type, token_by_name["RiskCapitalInputSnapshot"], "dataclass"),
    )

    monkeypatch.setattr(bankroll_module, "_authority_type_registry", lambda: injected_registry)
    monkeypatch.setattr(bankroll_module, "_get_authority_type_registry", lambda: injected_registry)
    monkeypatch.setattr(
        bankroll_module,
        "_registered_authority_type",
        lambda _value, _kind: token_by_name["RiskCapitalInputSnapshot"],
    )
    monkeypatch.setattr(
        bankroll_module,
        "_authority_value",
        lambda _value: ("dataclass", token_by_name["RiskCapitalInputSnapshot"], ()),
    )
    monkeypatch.setattr(bankroll_module, "_authority_digest", lambda _value: "caller-digest")

    object.__setattr__(capital, "input_snapshot", fake_snapshot)
    object.__setattr__(capital, "evidence_state", fake_evidence)
    with pytest.raises(TypeError, match="factory authority"):
        bankroll_module._require_risk_capital(capital)
    with pytest.raises(TypeError, match="factory authority"):
        _ = capital.synthetic_scenario
    assert getter_calls == 0

    object.__setattr__(capital, "input_snapshot", original_snapshot)
    object.__setattr__(capital, "evidence_state", original_evidence)
    assert capital.input_snapshot is original_snapshot
    assert original_snapshot.identity == original_snapshot_identity
    assert capital.identity == original_identity
    assert capital.synthetic_scenario is True


@pytest.mark.parametrize(
    ("field_name", "enum_type", "member_name"),
    (
        ("evidence_state", AuthorityEvidenceState, "SYNTHETIC_REFERENCE"),
        ("state", RiskCapitalState, "COMPLETE_RESEARCH_INPUT"),
        ("currency", Currency, "USDC"),
    ),
)
def test_same_name_enum_substitution_invalidates_risk_capital(
    field_name: str, enum_type: Any, member_name: str
) -> None:
    capital = _risk_capital()
    original = getattr(capital, field_name)
    fake_enum = _same_name_enum(enum_type)
    object.__setattr__(capital, field_name, fake_enum[member_name])

    with pytest.raises(TypeError, match="factory authority"):
        bankroll_module._require_risk_capital(capital)
    if field_name == "evidence_state":
        with pytest.raises(TypeError, match="factory authority"):
            _ = capital.synthetic_scenario
        object.__setattr__(capital, field_name, original)
        assert capital.synthetic_scenario is True


def test_same_name_currency_enum_is_rejected_in_bankroll_snapshot_digest() -> None:
    snapshot = BankrollSnapshot(Currency.USDC, total_strategy_nav=D("100"))
    fake_currency = _same_name_enum(Currency).USDC
    object.__setattr__(snapshot, "currency", fake_currency)
    with pytest.raises(TypeError, match="unsupported authority content"):
        _ = snapshot.content_identity


def test_same_name_simulation_source_enum_invalidates_issued_ruin_result() -> None:
    result = simulate_risk_of_ruin(
        scenarios=(_scenario("enum-spoof", _period(0.0)),),
        currency=Currency.USDC,
        starting_equity=D("100"),
        ruin_threshold=RuinThreshold(
            Currency.USDC,
            RuinThresholdBasis.ABSOLUTE_MINIMUM_VIABLE_CAPITAL,
            D("1"),
            "floor-1",
        ),
        maximum_drawdown_threshold=None,
    )
    fake_source = _same_name_enum(SimulationSource).SYNTHETIC_SCENARIO_REFERENCE
    object.__setattr__(result, "source", fake_source)
    with pytest.raises(TypeError, match="factory authority"):
        validate_ruin_simulation_result(result)


def test_zero_reserve_with_arbitrary_ids_is_only_synthetic_reference() -> None:
    result = _risk_capital(hedge="0", fees="0", settlement="0", open_risk="0", locked="0")
    assert result.state is RiskCapitalState.COMPLETE_RESEARCH_INPUT
    assert result.amount == D("1000")
    assert result.evidence_state.value == "SYNTHETIC_REFERENCE"
    assert result.production_eligible is False


def test_risk_capital_subtracts_every_reserve_open_risk_and_locked_requirement() -> None:
    result = _risk_capital()
    assert result.state is RiskCapitalState.COMPLETE_RESEARCH_INPUT
    assert result.amount == D("500")
    assert result.synthetic_scenario is True
    assert result.production_eligible is False


def test_unknown_reserve_is_incomplete_and_explicit_zero_is_not_unknown() -> None:
    incomplete = _risk_capital(hedge=None)
    assert incomplete.state is RiskCapitalState.RISK_CAPITAL_INCOMPLETE
    assert incomplete.amount is None
    explicit_zero = _risk_capital(hedge="0")
    assert explicit_zero.amount == D("600")


def test_risk_capital_rejects_duplicate_ledger_line_identity() -> None:
    with pytest.raises(ValueError, match="counted as multiple"):
        RiskCapitalInputs(
            currency=Currency.USDC,
            venue_working_capital=D("1000"),
            hedge_reserve=D("1"),
            fee_reserve=D("1"),
            settlement_operational_reserve=D("1"),
            open_risk=D("1"),
            open_risk_state=OpenRiskState.EXPOSURE_PRESENT,
            locked_requirements=D("1"),
            deduction_evidence_ids=("same", "same", "fee", "settle", "open", "locked"),
        )


def test_open_risk_amount_must_match_declared_exposure_state() -> None:
    with pytest.raises(ValueError, match="EXPOSURE_PRESENT"):
        RiskCapitalInputs(
            currency=Currency.USDC,
            venue_working_capital=D("1000"),
            hedge_reserve=D("0"),
            fee_reserve=D("0"),
            settlement_operational_reserve=D("0"),
            open_risk=D("10"),
            open_risk_state=OpenRiskState.VERIFIED_ZERO,
            locked_requirements=D("0"),
            deduction_evidence_ids=("venue", "hedge", "fees", "settlement", "open", "locked"),
        )


def test_zero_risk_capital_is_explicit() -> None:
    result = _risk_capital(
        venue="500", hedge="100", fees="100", settlement="100", open_risk="100", locked="100"
    )
    assert result.state is RiskCapitalState.NO_RISK_CAPITAL
    assert result.amount == 0


def test_zero_risk_capital_cannot_produce_a_quantity() -> None:
    capital = _risk_capital(
        venue="500", hedge="100", fees="100", settlement="100", open_risk="100", locked="100"
    )
    loss = long_premium_realistic_loss(
        currency=Currency.USDC,
        premium_debit_per_btc=D("10"),
        entry_execution_cost_per_btc=D("1"),
        modeled_exit_execution_cost_per_btc=D("1"),
        hedge_reserve_per_btc=D("0"),
        stress_reserve_per_btc=D("0"),
        evidence_state=LossEvidenceState.SYNTHETIC_SCENARIO,
    )
    quantity = floor_quantity(
        risk_capital=capital,
        final_fraction=_fraction("0.5"),
        realistic_loss=loss,
        granularity=_granularity("0.1"),
    )
    assert quantity.quantity == 0
    assert quantity.state is QuantityState.NO_TRADE_CAPITAL_INFEASIBLE


def test_treasury_buckets_validate_without_percentage_defaults() -> None:
    treasury = TreasurySnapshot(
        Currency.USDC, D("1000"), D("200"), D("700"), D("450"), D("100"), D("50"), D("80"), D("100")
    )
    assert treasury.calibration_state == "UNCALIBRATED"
    assert treasury.production_eligible is False
    with pytest.raises(ValueError, match="exceed venue working"):
        TreasurySnapshot(
            Currency.USDC,
            D("1000"),
            D("100"),
            D("500"),
            D("450"),
            D("100"),
            D("50"),
            D("80"),
            D("100"),
        )


def test_canonical_capital_tier_boundaries_are_organizational_only() -> None:
    boundaries = (
        ("20", CapitalTier.T01),
        ("35", CapitalTier.T02),
        ("60", CapitalTier.T03),
        ("100", CapitalTier.T04),
        ("175", CapitalTier.T05),
        ("300", CapitalTier.T06),
        ("500", CapitalTier.T07),
        ("850", CapitalTier.T08),
        ("1500", CapitalTier.T09),
        ("2500", CapitalTier.T10),
        ("4000", CapitalTier.T11),
        ("6500", CapitalTier.T12),
        ("10000", CapitalTier.T13),
        ("16000", CapitalTier.T14),
        ("25000", CapitalTier.T15),
        ("40000", CapitalTier.T16),
        ("65000", CapitalTier.T17),
        ("100000", CapitalTier.T18),
    )
    assert canonical_capital_tier(D("19.99"), currency=Currency.USD) is None
    for nav, tier in boundaries:
        assert canonical_capital_tier(D(nav), currency=Currency.USD) is tier
    with pytest.raises(ValueError, match="USDC conversion"):
        canonical_capital_tier(D("100000"), currency=Currency.USDC)


def test_realistic_loss_structures_include_all_required_loss_components() -> None:
    long = long_premium_realistic_loss(
        currency=Currency.USDC,
        premium_debit_per_btc=D("100"),
        entry_execution_cost_per_btc=D("2"),
        modeled_exit_execution_cost_per_btc=D("3"),
        hedge_reserve_per_btc=D("4"),
        stress_reserve_per_btc=D("5"),
        evidence_state=LossEvidenceState.SYNTHETIC_SCENARIO,
    )
    spread = defined_risk_spread_loss(
        currency=Currency.USDC,
        maximum_structure_loss_per_btc=D("50"),
        expected_execution_cost_per_btc=D("2"),
        stress_reserve_per_btc=D("3"),
        evidence_state=LossEvidenceState.SYNTHETIC_SCENARIO,
    )
    hedge = delta_hedged_gamma_loss(
        currency=Currency.USDC,
        option_debit_at_risk_per_btc=D("10"),
        hedge_reserve_per_btc=D("4"),
        expected_hedge_fees_slippage_per_btc=D("2"),
        funding_basis_reserve_per_btc=D("1"),
        stress_reserve_per_btc=D("3"),
        evidence_state=LossEvidenceState.SYNTHETIC_SCENARIO,
    )
    assert long.amount_per_btc == D("114")
    assert spread.amount_per_btc == D("55")
    assert hedge.amount_per_btc == D("20")
    assert long.promotion_eligible is False


def test_realistic_loss_keeps_unknown_reserves_incomplete() -> None:
    result = long_premium_realistic_loss(
        currency=Currency.USDC,
        premium_debit_per_btc=D("100"),
        entry_execution_cost_per_btc=D("1"),
        modeled_exit_execution_cost_per_btc=None,
        hedge_reserve_per_btc=D("0"),
        stress_reserve_per_btc=D("0"),
        evidence_state=LossEvidenceState.SYNTHETIC_SCENARIO,
    )
    assert result.amount_per_btc is None
    assert result.evidence_state is LossEvidenceState.REALISTIC_LOSS_INCOMPLETE
    assert result.missing_components == ("modeled_exit_execution_cost_per_btc",)


def test_real_loss_claim_requires_exact_000f_authority_type() -> None:
    with pytest.raises(TypeError):
        cast(Any, RealisticLoss)(
            LossStructure.LONG_PREMIUM,
            Currency.USDC,
            D("1"),
            LossEvidenceState.REPLAY_OBSERVED_REFERENCE,
            (),
            (),
        )
    with pytest.raises(ValueError, match="validated 000F"):
        long_premium_realistic_loss(
            currency=Currency.USDC,
            premium_debit_per_btc=D("10"),
            entry_execution_cost_per_btc=D("1"),
            modeled_exit_execution_cost_per_btc=D("1"),
            hedge_reserve_per_btc=D("0"),
            stress_reserve_per_btc=D("0"),
            evidence_state=LossEvidenceState.REPLAY_OBSERVED_REFERENCE,
        )


def test_000f_fill_bound_synthetic_costs_produce_scenario_only_realistic_loss() -> None:
    replay, view = _final_replay()
    identity = causal_identity(view)
    fill = walk_marketable_order(_quote(identity), OrderSide.BUY, D("1"))
    costs = _complete_costs(identity, fill=fill)
    result = realistic_loss_from_000f(
        fill,
        costs,
        modeled_exit_execution_cost_per_btc=D("12"),
        hedge_reserve_per_btc=D("13"),
        stress_reserve_per_btc=D("14"),
    )
    assert fill.quote_source_kind == "SYNTHETIC_SCENARIO"
    assert result.evidence_state is LossEvidenceState.SYNTHETIC_SCENARIO
    assert result.amount_per_btc == D("190")
    assert result.promotion_eligible is False
    assert replay is not None


def test_000f_incomplete_costs_never_become_realistic_loss() -> None:
    _, view = _final_replay()
    identity = causal_identity(view)
    fill = walk_marketable_order(_quote(identity), OrderSide.BUY, D("1"))
    costs = _complete_costs(identity, fill=fill, incomplete=True)
    result = realistic_loss_from_000f(
        fill,
        costs,
        modeled_exit_execution_cost_per_btc=D("1"),
        hedge_reserve_per_btc=D("1"),
        stress_reserve_per_btc=D("1"),
    )
    assert result.amount_per_btc is None
    assert result.evidence_state is LossEvidenceState.REALISTIC_LOSS_INCOMPLETE


def test_000f_mismatched_fill_and_cost_provenance_rejects() -> None:
    _, view = _final_replay()
    identity = causal_identity(view)
    fill_a = walk_marketable_order(_quote(identity), OrderSide.BUY, D("1"))
    fill_b = walk_marketable_order(_quote(identity, ask="101"), OrderSide.BUY, D("1"))
    costs = _complete_costs(identity, fill=fill_a)
    with pytest.raises(ValueError, match="fill/cost causal identities"):
        realistic_loss_from_000f(
            fill_b,
            costs,
            modeled_exit_execution_cost_per_btc=D("1"),
            hedge_reserve_per_btc=D("1"),
            stress_reserve_per_btc=D("1"),
        )


def test_quantity_is_floored_and_exchange_minimum_never_upsizes() -> None:
    capital = _risk_capital()
    loss = long_premium_realistic_loss(
        currency=Currency.USDC,
        premium_debit_per_btc=D("10"),
        entry_execution_cost_per_btc=D("1"),
        modeled_exit_execution_cost_per_btc=D("1"),
        hedge_reserve_per_btc=D("0"),
        stress_reserve_per_btc=D("0"),
        evidence_state=LossEvidenceState.SYNTHETIC_SCENARIO,
    )
    result = floor_quantity(
        risk_capital=capital,
        final_fraction=_fraction("0.1"),
        realistic_loss=loss,
        granularity=_granularity("0.1"),
    )
    assert result.quantity == D("4.1")
    assert result.required_loss_at_quantity == D("49.2")
    assert result.risk_budget == D("50.0")
    assert result.state is QuantityState.SYNTHETIC_SCENARIO_QUANTITY
    assert result.quantity_step == D("0.1")
    assert result.minimum_quantity == D("0.1")
    assert result.evidence_state.value == "SYNTHETIC_REFERENCE"
    assert result.risk_capital_identity == capital.identity
    assert result.realistic_loss_identity == loss.identity
    assert result.granularity_identity == _granularity("0.1").identity
    infeasible = floor_quantity(
        risk_capital=capital,
        final_fraction=_fraction("0.01"),
        realistic_loss=loss,
        granularity=_granularity("0.1", "0.6"),
    )
    assert infeasible.state is QuantityState.NO_TRADE_CAPITAL_INFEASIBLE
    assert infeasible.quantity == 0


def test_verified_replay_granularity_binds_quote_instrument_and_truth() -> None:
    replay, view = _final_replay()
    quote = resolve_option_quote(
        replay,
        view,
        "BTC_USDC-28SEP26-84500-C",
        max_age_seconds=10**9,
    )
    granularity = quantity_granularity_from_replay(replay=replay, view=view, quote=quote)
    assert granularity.evidence_state is GranularityEvidenceState.REPLAY_BOUND_INSTRUMENT_TRUTH
    assert granularity.instrument_id == quote.instrument_id
    assert granularity.quantity_unit == "BTC"
    assert granularity.quantity_step == quote.min_trade_amount_btc == D("0.01")
    assert granularity.minimum_quantity == D("0.01")
    assert granularity.instrument_record_id
    assert granularity.market_truth_version
    assert granularity.market_truth_identity

    synthetic_quote = _quote(causal_identity(view))
    with pytest.raises(ValueError, match="synthetic quotes"):
        quantity_granularity_from_replay(
            replay=replay,
            view=view,
            quote=synthetic_quote,
        )


def test_fake_granularity_never_reports_real_eligibility_and_is_bound() -> None:
    capital = _risk_capital(
        venue="1000000", hedge="0", fees="0", settlement="0", open_risk="0", locked="0"
    )
    loss = long_premium_realistic_loss(
        currency=Currency.USDC,
        premium_debit_per_btc=D("12"),
        entry_execution_cost_per_btc=D("0"),
        modeled_exit_execution_cost_per_btc=D("0"),
        hedge_reserve_per_btc=D("0"),
        stress_reserve_per_btc=D("0"),
        evidence_state=LossEvidenceState.SYNTHETIC_SCENARIO,
    )
    result = floor_quantity(
        risk_capital=capital,
        final_fraction=_fraction("0.5"),
        realistic_loss=loss,
        granularity=_granularity("0.0001", "0.0001"),
    )
    assert result.quantity > 0
    assert result.state is QuantityState.SYNTHETIC_SCENARIO_QUANTITY
    assert result.evidence_state.value == "SYNTHETIC_REFERENCE"
    with pytest.raises(TypeError):
        copy(result)
    with pytest.raises(TypeError):
        deepcopy(result)
    with pytest.raises(TypeError):
        pickle.dumps(result)
    with pytest.raises((TypeError, ValueError)):
        replace(result, quantity_step=D("0.00001"))
    object.__setattr__(result, "granularity_identity", "forged-granularity")
    with pytest.raises(TypeError, match="factory authority"):
        _ = result.identity

    synthetic_granularity = _granularity("0.0001", "0.0001")
    with pytest.raises(TypeError):
        copy(synthetic_granularity)
    with pytest.raises(TypeError):
        deepcopy(synthetic_granularity)
    with pytest.raises(TypeError):
        pickle.dumps(synthetic_granularity)
    with pytest.raises((TypeError, ValueError)):
        replace(
            synthetic_granularity,
            evidence_state=GranularityEvidenceState.REPLAY_BOUND_INSTRUMENT_TRUTH,
        )

    for field, false_value in (("quantity_step", D("0.0001")), ("minimum_quantity", D("0.0001"))):
        replay, view = _final_replay()
        quote = resolve_option_quote(
            replay,
            view,
            "BTC_USDC-28SEP26-84500-C",
            max_age_seconds=10**9,
        )
        granularity = quantity_granularity_from_replay(replay=replay, view=view, quote=quote)
        object.__setattr__(granularity, field, false_value)
        with pytest.raises(TypeError, match="factory authority"):
            floor_quantity(
                risk_capital=capital,
                final_fraction=_fraction("0.5"),
                realistic_loss=loss,
                granularity=granularity,
            )


def test_wrong_instrument_loss_cannot_pair_with_replay_granularity() -> None:
    replay, view = _final_replay()
    quote = resolve_option_quote(
        replay,
        view,
        "BTC_USDC-28SEP26-84500-C",
        max_age_seconds=10**9,
    )
    granularity = quantity_granularity_from_replay(replay=replay, view=view, quote=quote)
    identity = causal_identity(view)
    other_quote = synthetic_execution_quote(
        instrument_id="BTC_USDC-28SEP26-84500-P",
        data_identity=identity,
        source_record_id="other-instrument-synthetic",
        best_bid=D("98"),
        best_ask=D("100"),
        bid_levels=(BookLevel(price=D("98"), amount=D("1")),),
        ask_levels=(BookLevel(price=D("100"), amount=D("1")),),
        min_trade_amount_btc=D("0.01"),
    )
    fill = walk_marketable_order(other_quote, OrderSide.BUY, D("0.01"))
    costs = _complete_costs(identity, fill=fill)
    loss = realistic_loss_from_000f(
        fill,
        costs,
        modeled_exit_execution_cost_per_btc=D("1"),
        hedge_reserve_per_btc=D("1"),
        stress_reserve_per_btc=D("1"),
    )
    with pytest.raises(ValueError, match="instrument differs"):
        floor_quantity(
            risk_capital=_risk_capital(),
            final_fraction=_fraction("0.5"),
            realistic_loss=loss,
            granularity=granularity,
        )


def test_incomplete_risk_inputs_return_zero_quantity() -> None:
    incomplete = _risk_capital(hedge=None)
    loss = long_premium_realistic_loss(
        currency=Currency.USDC,
        premium_debit_per_btc=D("10"),
        entry_execution_cost_per_btc=D("1"),
        modeled_exit_execution_cost_per_btc=D("1"),
        hedge_reserve_per_btc=D("0"),
        stress_reserve_per_btc=D("0"),
        evidence_state=LossEvidenceState.SYNTHETIC_SCENARIO,
    )
    result = floor_quantity(
        risk_capital=incomplete,
        final_fraction=_fraction("0.1"),
        realistic_loss=loss,
        granularity=_granularity("0.1"),
    )
    assert result.quantity == 0
    assert result.state is QuantityState.RISK_CAPITAL_INCOMPLETE


def test_kelly_reference_positive_zero_negative_and_ruin_candidates() -> None:
    candidates = (0.0, 0.1, 0.25, 0.5, 1.0)
    positive = kelly_reference((0.5, -0.2), candidates)
    assert positive.fraction > 0
    assert positive.state is KellyState.POSITIVE_REFERENCE
    assert kelly_reference((0.0, 0.0), candidates).fraction == 0
    assert kelly_reference((-0.1, -0.3), candidates).fraction == 0
    ruin = kelly_reference((-1.0,), (0.0, 0.5, 1.0))
    assert ruin.fraction == 0
    assert ruin.rejected_fractions == (1.0,)
    leveraged_suggestion = kelly_reference((1.0,), (0.0, 1.0, 2.0))
    assert leveraged_suggestion.fraction == 2.0
    assert leveraged_suggestion.advisory_only is True


def test_fractional_and_robust_kelly_are_scenario_only() -> None:
    reference = kelly_reference((0.5, -0.2), (0.0, 0.1, 0.5, 1.0))
    fractional = fractional_kelly_reference(reference, 0.5)
    assert fractional.fraction == 0.5 * reference.fraction
    assert fractional.calibration_state == "NOT_YET_CALIBRATED"
    robust = robust_kelly_reference(((0.5, -0.2), (-0.1, -0.3)), (0.0, 0.1, 0.5, 1.0))
    assert robust.fraction == 0
    assert robust.state == "ROBUST_SIZING_UNCALIBRATED"
    with pytest.raises(ValueError):
        fractional_kelly_reference(reference, 1.01)


def test_final_fraction_requires_all_explicit_inputs_and_no_defaults() -> None:
    incomplete = compose_final_fraction(())
    assert incomplete.value is None
    assert incomplete.state is FinalFractionState.FINAL_RISK_FRACTION_INCOMPLETE
    names = (
        "f_robust",
        "f_tier",
        "f_strategy",
        "f_portfolio",
        "f_liquidity",
        "f_margin",
        "m_evidence",
        "m_uncertainty",
        "m_drawdown",
        "m_execution",
    )
    inputs = tuple(
        FractionInput(name, D("0.8"), f"scenario:{name}", "SYNTHETIC", True, False)
        for name in names
    )
    result = compose_final_fraction(inputs, synthetic_scenario=True)
    assert result.value == D("0.8") ** 5
    assert result.scenario_only is True
    assert result.production_eligible is False
    production = compose_final_fraction(
        tuple(
            FractionInput(name, D("0.8"), f"scenario:{name}", "SYNTHETIC", True, False)
            for name in names
        )
    )
    assert production.value is None


def test_fake_e6_strings_hashes_and_calibrated_boolean_never_mint_calibration() -> None:
    names = (
        "f_robust",
        "f_tier",
        "f_strategy",
        "f_portfolio",
        "f_liquidity",
        "f_margin",
        "m_evidence",
        "m_uncertainty",
        "m_drawdown",
        "m_execution",
    )
    fake = tuple(
        FractionInput(
            name,
            D("0.5"),
            "REAL_VERIFIED_E6",
            "E6:" + "a" * 64,
            True,
            True,
        )
        for name in names
    )
    result = compose_final_fraction(fake)
    assert result.state is FinalFractionState.FINAL_RISK_FRACTION_INCOMPLETE
    assert result.value is None
    assert result.evidence_state is FractionEvidenceState.UNCALIBRATED_RESEARCH
    assert "VERIFIED_CALIBRATION_EVIDENCE_UNAVAILABLE" in result.missing_inputs
    with pytest.raises(TypeError):
        copy(result)
    with pytest.raises(TypeError):
        deepcopy(result)
    with pytest.raises(TypeError):
        pickle.dumps(result)
    with pytest.raises((TypeError, ValueError)):
        replace(result, value=D("0.5"))
    object.__setattr__(result, "value", D("0.5"))
    with pytest.raises(TypeError, match="factory authority"):
        _ = result.identity

    copied = tuple(replace(item, calibrated=True, source="REAL_VERIFIED_E6") for item in fake)
    assert compose_final_fraction(copied).value is None
    assert compose_final_fraction(fake, synthetic_scenario=True).evidence_state is (
        FractionEvidenceState.SYNTHETIC_REFERENCE
    )
    with pytest.raises(TypeError):
        FinalFractionResult(
            FinalFractionState.CALIBRATED_RESEARCH_REFERENCE,
            D("0.5"),
            (),
            fake,
            False,
            FractionEvidenceState.VERIFIED_CALIBRATION_EVIDENCE,
        )

    SameNameFractionInput = type(
        "FractionInput",
        (),
        {
            "name": "f_robust",
            "value": D("0.5"),
            "source": "REAL_VERIFIED_E6",
            "evidence_status": "E6:" + "a" * 64,
            "applicable": True,
            "calibrated": True,
        },
    )
    with pytest.raises(ValueError, match="duplicate or unknown"):
        compose_final_fraction((SameNameFractionInput(),))


def test_no_empirical_fraction_defaults_are_configured() -> None:
    import yaml  # type: ignore[import-untyped]

    policy = yaml.safe_load(
        (Path(__file__).resolve().parents[1] / "configs/risk_policy.yaml").read_text()
    )
    assert policy["empirical_parameters"]
    assert all(value is None for value in policy["empirical_parameters"].values())


def test_drawdown_new_high_flat_recovery_and_full_loss() -> None:
    values = drawdown_series((100.0, 120.0, 120.0, 90.0, 110.0, 120.0, 0.0))
    assert values == pytest.approx((0.0, 0.0, 0.0, 0.25, 1 - 110 / 120, 0.0, 1.0))
    with pytest.raises(ValueError):
        drawdown_series((0.0,))


def test_drawdown_governor_is_monotone_and_health_failure_forces_zero() -> None:
    schedule = ((0.0, 1.0), (0.2, 0.5), (0.5, 0.0))
    multipliers = tuple(
        drawdown_governor(
            value,
            schedule,
            strategy_healthy=True,
            model_healthy=True,
            execution_healthy=True,
        ).multiplier
        for value in (0.0, 0.1, 0.2, 0.4, 0.5, 0.9)
    )
    assert multipliers == (1.0, 1.0, 0.5, 0.5, 0.0, 0.0)
    halted = drawdown_governor(
        0.0, schedule, strategy_healthy=True, model_healthy=False, execution_healthy=True
    )
    assert halted.multiplier == 0
    with pytest.raises(ValueError, match="non-increasing"):
        drawdown_governor(
            0.4,
            ((0.0, 0.5), (0.3, 0.7)),
            strategy_healthy=True,
            model_healthy=True,
            execution_healthy=True,
        )


def test_var_cvar_fractional_tail_estimator_handles_ties_and_heavy_loss() -> None:
    result = empirical_var_cvar((0.0, 1.0, 2.0, 3.0, 100.0), 0.8, currency=Currency.USDC)
    assert result.var == 3.0
    assert result.cvar == 100.0
    ties = empirical_var_cvar((0.0, 1.0, 10.0, 10.0), 0.5, currency=Currency.USDC)
    assert ties.var == 1.0
    assert ties.cvar == 10.0
    zeros = empirical_var_cvar((0.0, 0.0, 0.0), 0.95, currency=Currency.USDC)
    assert zeros.var == zeros.cvar == 0.0
    with pytest.raises(ValueError):
        empirical_var_cvar((0.0, float("inf")), 0.95, currency=Currency.USDC)


def test_ruin_threshold_requires_explicit_basis_and_scenario_evidence() -> None:
    threshold = RuinThreshold(
        Currency.USDC,
        RuinThresholdBasis.STARTING_RISK_CAPITAL_FRACTION,
        D("0.2"),
        "synthetic-floor",
    )
    assert threshold.resolve(D("100")) == D("20.0")
    with pytest.raises(ValueError):
        RuinThreshold(
            Currency.USDC,
            RuinThresholdBasis.STARTING_RISK_CAPITAL_FRACTION,
            D("1.1"),
            "case",
        )


def test_equity_path_ruin_mixed_probability_withdrawal_and_metrics() -> None:
    safe = _scenario("safe", _period(0.2, fraction=0.5))
    ruined = _scenario("certain-ruin", _period(-1.0, fraction=1.0))
    withdrawn = _scenario("withdrawal", _period(0.0, withdrawal=30.0))
    result = simulate_risk_of_ruin(
        scenarios=(safe, ruined, withdrawn),
        currency=Currency.USDC,
        starting_equity=D("100"),
        ruin_threshold=RuinThreshold(
            Currency.USDC,
            RuinThresholdBasis.ABSOLUTE_MINIMUM_VIABLE_CAPITAL,
            D("75"),
            "floor-75",
        ),
        maximum_drawdown_threshold=0.2,
    )
    assert result.source is SimulationSource.SYNTHETIC_SCENARIO_REFERENCE
    assert result.risk_of_ruin_probability == pytest.approx(2 / 3)
    assert result.probability_maximum_drawdown_exceeds == pytest.approx(2 / 3)
    assert result.worst_path.scenario_id == "certain-ruin"
    assert result.ending_wealth_percentiles[2][0] == 0.5
    assert result.real_ruin_calibration_state == "REAL_RUIN_CALIBRATION_INSUFFICIENT"
    assert result.production_eligible is False
    assert "withdrawal" in result.withdrawal_capital_constraint_paths


def test_ruin_threshold_is_bound_to_recomputed_simulation_metrics() -> None:
    path = _scenario("100-to-80", _period(-0.2, fraction=1.0))
    threshold_90 = RuinThreshold(
        Currency.USDC,
        RuinThresholdBasis.ABSOLUTE_MINIMUM_VIABLE_CAPITAL,
        D("90"),
        "synthetic-floor-90",
    )
    result_90 = simulate_risk_of_ruin(
        scenarios=(path,),
        currency=Currency.USDC,
        starting_equity=D("100"),
        ruin_threshold=threshold_90,
        maximum_drawdown_threshold=None,
    )
    assert result_90.resolved_ruin_threshold == D("90")
    assert result_90.path_outcomes[0].equity == pytest.approx((100.0, 80.0))
    assert result_90.risk_of_ruin_probability == 1.0

    threshold_70 = replace(threshold_90, value=D("70"), scenario_evidence_id="synthetic-floor-70")
    result_70 = simulate_risk_of_ruin(
        scenarios=(path,),
        currency=Currency.USDC,
        starting_equity=D("100"),
        ruin_threshold=threshold_70,
        maximum_drawdown_threshold=None,
    )
    assert result_70.resolved_ruin_threshold == D("70")
    assert result_70.risk_of_ruin_probability == 0.0
    assert result_70.threshold_identity != result_90.threshold_identity
    assert result_70.simulation_identity != result_90.simulation_identity

    changed_threshold = replace(
        result_90.simulation_specification,
        ruin_threshold_value=D("70"),
        scenario_evidence_id="synthetic-floor-70",
        resolved_ruin_threshold=D("70"),
    )
    object.__setattr__(result_90, "simulation_specification", changed_threshold)
    with pytest.raises(TypeError, match="factory authority"):
        validate_ruin_simulation_result(result_90)

    changed_basis = replace(
        result_70.simulation_specification,
        ruin_threshold_basis=RuinThresholdBasis.STARTING_RISK_CAPITAL_FRACTION,
        ruin_threshold_value=D("0.7"),
        resolved_ruin_threshold=D("70"),
    )
    object.__setattr__(result_70, "simulation_specification", changed_basis)
    with pytest.raises(TypeError, match="factory authority"):
        validate_ruin_simulation_result(result_70)


def test_ruin_result_copy_replace_simulation_swap_and_low_level_forgery_reject() -> None:
    first = simulate_risk_of_ruin(
        scenarios=(_scenario("first", _period(0.0)),),
        currency=Currency.USDC,
        starting_equity=D("100"),
        ruin_threshold=RuinThreshold(
            Currency.USDC,
            RuinThresholdBasis.ABSOLUTE_MINIMUM_VIABLE_CAPITAL,
            D("1"),
            "first-floor",
        ),
        maximum_drawdown_threshold=None,
    )
    second = simulate_risk_of_ruin(
        scenarios=(_scenario("second", _period(-0.5, fraction=1.0)),),
        currency=Currency.USDC,
        starting_equity=D("100"),
        ruin_threshold=RuinThreshold(
            Currency.USDC,
            RuinThresholdBasis.ABSOLUTE_MINIMUM_VIABLE_CAPITAL,
            D("1"),
            "second-floor",
        ),
        maximum_drawdown_threshold=None,
    )
    assert first.risk_of_ruin_probability == 0.0
    with pytest.raises(TypeError):
        copy(first)
    with pytest.raises(TypeError):
        deepcopy(first)
    with pytest.raises(TypeError):
        pickle.dumps(first)
    with pytest.raises((TypeError, ValueError)):
        replace(first, risk_of_ruin_probability=1.0)

    object.__setattr__(first, "simulation_specification", second.simulation_specification)
    with pytest.raises(TypeError, match="factory authority"):
        validate_ruin_simulation_result(first)

    forged = object.__new__(RuinSimulationResult)
    object.__setattr__(forged, "risk_of_ruin_probability", 1.0)
    with pytest.raises(TypeError, match="factory authority"):
        validate_ruin_simulation_result(forged)


def test_equity_path_explicit_shocks_capacity_and_strategy_unavailability() -> None:
    baseline = _scenario("baseline", _period(0.2, fraction=0.5))
    shocks = _scenario("shocks", _period(0.2, fraction=0.5, tail=-0.1, cost=0.05, capacity=0.5))
    unavailable = _scenario("unavailable", _period(0.2, fraction=0.5, available=False))
    model_failure = _scenario("model-failure", _period(0.2, fraction=0.5, model_ok=False))
    threshold = RuinThreshold(
        Currency.USDC,
        RuinThresholdBasis.ABSOLUTE_MINIMUM_VIABLE_CAPITAL,
        D("1"),
        "floor-1",
    )
    result = simulate_risk_of_ruin(
        scenarios=(baseline, shocks, unavailable, model_failure),
        currency=Currency.USDC,
        starting_equity=D("100"),
        ruin_threshold=threshold,
        maximum_drawdown_threshold=None,
    )
    endings = {outcome.scenario_id: outcome.equity[-1] for outcome in result.path_outcomes}
    assert endings["baseline"] == pytest.approx(110.0)
    assert endings["shocks"] == pytest.approx(97.5)
    assert endings["unavailable"] == pytest.approx(100.0)
    assert endings["model-failure"] == pytest.approx(100.0)


def test_seeded_iid_reference_is_reproducible_and_explicitly_iid() -> None:
    policy = IIDScenarioPolicy(
        Currency.USDC, 0.1, 0.0, True, True, True, CapitalTier.T01, 0.0, 0.0, 1.0
    )
    first = sample_iid_reference_scenarios(
        outcomes=(0.1, -0.2),
        path_count=4,
        periods_per_path=3,
        seed=77,
        policy=policy,
        drawdown_schedule=((0.0, 1.0),),
        tier_fraction_caps=None,
    )
    second = sample_iid_reference_scenarios(
        outcomes=(0.1, -0.2),
        path_count=4,
        periods_per_path=3,
        seed=77,
        policy=policy,
        drawdown_schedule=((0.0, 1.0),),
        tier_fraction_caps=None,
    )
    assert first == second
    result = simulate_risk_of_ruin(
        scenarios=first,
        currency=Currency.USDC,
        starting_equity=D("100"),
        ruin_threshold=RuinThreshold(
            Currency.USDC,
            RuinThresholdBasis.STARTING_RISK_CAPITAL_FRACTION,
            D("0.1"),
            "explicit-10pct",
        ),
        maximum_drawdown_threshold=0.5,
    )
    assert result.source is SimulationSource.SYNTHETIC_IID_REFERENCE
    with pytest.raises(ValueError, match="bounded observation"):
        sample_iid_reference_scenarios(
            outcomes=(0.1, -0.2),
            path_count=1001,
            periods_per_path=1000,
            seed=77,
            policy=policy,
            drawdown_schedule=((0.0, 1.0),),
            tier_fraction_caps=None,
        )


def test_tier_caps_model_transitions_without_authorizing_them() -> None:
    caps = tuple((tier, 0.1 if tier is CapitalTier.T01 else 0.05) for tier in CapitalTier)
    path = EquityPathScenario(
        "tier-transition",
        Currency.USDC,
        (
            _period(1.0, fraction=0.1, tier=CapitalTier.T01),
            _period(1.0, fraction=0.1, tier=CapitalTier.T18),
        ),
        ((0.0, 1.0),),
        caps,
        SimulationSource.SYNTHETIC_SCENARIO_REFERENCE,
    )
    result = simulate_risk_of_ruin(
        scenarios=(path,),
        currency=Currency.USDC,
        starting_equity=D("100"),
        ruin_threshold=RuinThreshold(
            Currency.USDC,
            RuinThresholdBasis.ABSOLUTE_MINIMUM_VIABLE_CAPITAL,
            D("1"),
            "floor",
        ),
        maximum_drawdown_threshold=None,
    )
    assert result.path_outcomes[0].equity == pytest.approx((100, 110, 115.5))


def test_high_capital_low_evidence_never_becomes_production_eligible() -> None:
    capital = _risk_capital()
    loss = long_premium_realistic_loss(
        currency=Currency.USDC,
        premium_debit_per_btc=D("10"),
        entry_execution_cost_per_btc=D("1"),
        modeled_exit_execution_cost_per_btc=D("1"),
        hedge_reserve_per_btc=D("0"),
        stress_reserve_per_btc=D("0"),
        evidence_state=LossEvidenceState.SYNTHETIC_SCENARIO,
    )
    fraction = compose_final_fraction(
        tuple(
            FractionInput(name, D("0.5"), name, "SYNTHETIC", True, False)
            for name in (
                "f_robust",
                "f_tier",
                "f_strategy",
                "f_portfolio",
                "f_liquidity",
                "f_margin",
                "m_evidence",
                "m_uncertainty",
                "m_drawdown",
                "m_execution",
            )
        ),
        synthetic_scenario=True,
    )
    granularity = _granularity("0.1")
    quantity = floor_quantity(
        risk_capital=capital,
        final_fraction=fraction,
        realistic_loss=loss,
        granularity=granularity,
    )
    decision = _decision_for(
        risk_capital=capital,
        realistic_loss=loss,
        final_fraction=fraction,
        quantity=quantity,
        granularity=granularity,
        capital_tier=CapitalTier.T18,
        drawdown_multiplier=0.5,
    )
    assert decision.state is BankrollDecisionState.SYNTHETIC_SIZING_REFERENCE
    assert decision.production_eligible is False
    assert decision.capital_tier is CapitalTier.T18
    assert decision.evidence_tier is EvidenceTier.E0


def test_decision_rejects_same_budget_risk_capital_and_fraction_swap() -> None:
    capital_a = _risk_capital()
    capital_b = _risk_capital(venue="1500")
    fraction_a = _fraction("0.1")
    fraction_b = _fraction("0.05")
    assert capital_a.amount is not None and capital_b.amount is not None
    assert fraction_a.value is not None and fraction_b.value is not None
    assert capital_a.amount * fraction_a.value == capital_b.amount * fraction_b.value
    loss = long_premium_realistic_loss(
        currency=Currency.USDC,
        premium_debit_per_btc=D("10"),
        entry_execution_cost_per_btc=D("0"),
        modeled_exit_execution_cost_per_btc=D("0"),
        hedge_reserve_per_btc=D("0"),
        stress_reserve_per_btc=D("0"),
        evidence_state=LossEvidenceState.SYNTHETIC_SCENARIO,
    )
    granularity = _granularity("0.1")
    quantity_a = floor_quantity(
        risk_capital=capital_a,
        final_fraction=fraction_a,
        realistic_loss=loss,
        granularity=granularity,
    )

    with pytest.raises(ValueError, match="risk-capital identity"):
        _decision_for(
            risk_capital=capital_b,
            final_fraction=fraction_b,
            realistic_loss=loss,
            granularity=granularity,
            quantity=quantity_a,
        )


def test_decision_rejects_equal_value_final_fraction_identity_swap() -> None:
    capital = _risk_capital()
    fraction_a = _fraction("0.1", source_prefix="fraction-a")
    fraction_b = _fraction("0.1", source_prefix="fraction-b")
    assert fraction_a.value == fraction_b.value
    assert fraction_a.identity != fraction_b.identity
    loss = long_premium_realistic_loss(
        currency=Currency.USDC,
        premium_debit_per_btc=D("10"),
        entry_execution_cost_per_btc=D("0"),
        modeled_exit_execution_cost_per_btc=D("0"),
        hedge_reserve_per_btc=D("0"),
        stress_reserve_per_btc=D("0"),
        evidence_state=LossEvidenceState.SYNTHETIC_SCENARIO,
    )
    granularity = _granularity("0.1")
    quantity_a = floor_quantity(
        risk_capital=capital,
        final_fraction=fraction_a,
        realistic_loss=loss,
        granularity=granularity,
    )

    with pytest.raises(ValueError, match="final-fraction identity"):
        _decision_for(
            risk_capital=capital,
            final_fraction=fraction_b,
            realistic_loss=loss,
            granularity=granularity,
            quantity=quantity_a,
        )


def test_decision_rejects_equal_value_loss_identity_swap() -> None:
    capital = _risk_capital()
    fraction = _fraction("0.1")
    loss_a = long_premium_realistic_loss(
        currency=Currency.USDC,
        premium_debit_per_btc=D("10"),
        entry_execution_cost_per_btc=D("0"),
        modeled_exit_execution_cost_per_btc=D("0"),
        hedge_reserve_per_btc=D("0"),
        stress_reserve_per_btc=D("0"),
        evidence_state=LossEvidenceState.SYNTHETIC_SCENARIO,
    )
    loss_b = long_premium_realistic_loss(
        currency=Currency.USDC,
        premium_debit_per_btc=D("9"),
        entry_execution_cost_per_btc=D("1"),
        modeled_exit_execution_cost_per_btc=D("0"),
        hedge_reserve_per_btc=D("0"),
        stress_reserve_per_btc=D("0"),
        evidence_state=LossEvidenceState.SYNTHETIC_SCENARIO,
    )
    assert loss_a.amount_per_btc == loss_b.amount_per_btc
    assert loss_a.identity != loss_b.identity
    granularity = _granularity("0.1")
    quantity_a = floor_quantity(
        risk_capital=capital,
        final_fraction=fraction,
        realistic_loss=loss_a,
        granularity=granularity,
    )

    with pytest.raises(ValueError, match="realistic-loss identity"):
        _decision_for(
            risk_capital=capital,
            final_fraction=fraction,
            realistic_loss=loss_b,
            granularity=granularity,
            quantity=quantity_a,
        )


def test_decision_rejects_equal_value_granularity_and_instrument_swaps() -> None:
    capital = _risk_capital()
    fraction = _fraction("0.1")
    loss = long_premium_realistic_loss(
        currency=Currency.USDC,
        premium_debit_per_btc=D("10"),
        entry_execution_cost_per_btc=D("0"),
        modeled_exit_execution_cost_per_btc=D("0"),
        hedge_reserve_per_btc=D("0"),
        stress_reserve_per_btc=D("0"),
        evidence_state=LossEvidenceState.SYNTHETIC_SCENARIO,
    )
    granularity_a = _granularity("0.1")
    granularity_b = synthetic_quantity_granularity(
        instrument_id=granularity_a.instrument_id,
        quantity_step=D("0.1"),
        minimum_quantity=D("0.1"),
        scenario_id="different-granularity-source",
    )
    quantity_a = floor_quantity(
        risk_capital=capital,
        final_fraction=fraction,
        realistic_loss=loss,
        granularity=granularity_a,
    )
    with pytest.raises(ValueError, match="granularity identity"):
        _decision_for(
            risk_capital=capital,
            final_fraction=fraction,
            realistic_loss=loss,
            granularity=granularity_b,
            quantity=quantity_a,
        )

    other_instrument = synthetic_quantity_granularity(
        instrument_id="BTC_USDC-28SEP26-84500-P",
        quantity_step=D("0.1"),
        minimum_quantity=D("0.1"),
        scenario_id="other-instrument",
    )
    with pytest.raises(ValueError, match="instrument identity"):
        _decision_for(
            risk_capital=capital,
            final_fraction=fraction,
            realistic_loss=loss,
            granularity=other_instrument,
            quantity=quantity_a,
        )


def test_decision_rejects_unissued_granularity() -> None:
    capital = _risk_capital()
    fraction = _fraction("0.1")
    loss = long_premium_realistic_loss(
        currency=Currency.USDC,
        premium_debit_per_btc=D("10"),
        entry_execution_cost_per_btc=D("0"),
        modeled_exit_execution_cost_per_btc=D("0"),
        hedge_reserve_per_btc=D("0"),
        stress_reserve_per_btc=D("0"),
        evidence_state=LossEvidenceState.SYNTHETIC_SCENARIO,
    )
    granularity = _granularity("0.1")
    quantity = floor_quantity(
        risk_capital=capital,
        final_fraction=fraction,
        realistic_loss=loss,
        granularity=granularity,
    )
    unissued = object.__new__(InstrumentQuantityGranularity)
    with pytest.raises(TypeError, match="factory authority"):
        _decision_for(
            risk_capital=capital,
            final_fraction=fraction,
            realistic_loss=loss,
            granularity=unissued,
            quantity=quantity,
        )


def test_high_capital_combined_authority_spoof_attack_fails_closed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    capital_a = _risk_capital(
        venue="1000000000",
        hedge="0",
        fees="0",
        settlement="0",
        open_risk="0",
        locked="0",
        source_prefix="high-capital-a",
    )
    capital_b = _risk_capital(
        venue="2000000000",
        hedge="0",
        fees="0",
        settlement="0",
        open_risk="0",
        locked="0",
        source_prefix="high-capital-b",
    )
    fraction_a = _fraction("0.1", source_prefix="high-fraction-a")
    fraction_b = _fraction("0.05", source_prefix="high-fraction-b")
    assert capital_a.amount is not None and capital_b.amount is not None
    assert fraction_a.value is not None and fraction_b.value is not None
    assert capital_a.amount * fraction_a.value == capital_b.amount * fraction_b.value

    original_snapshot = capital_a.input_snapshot
    original_snapshot_identity = original_snapshot.identity
    original_evidence = capital_a.evidence_state
    canonical_registry = bankroll_module._get_authority_type_registry()
    token_by_name = {
        registered_type.__name__: token for registered_type, token, _ in canonical_registry
    }
    fake_snapshot_type: Any = make_dataclass(
        "RiskCapitalInputSnapshot",
        [(item.name, item.type) for item in fields(original_snapshot)],
        frozen=True,
    )
    fake_snapshot_type.__module__ = type(original_snapshot).__module__
    fake_snapshot_type.__qualname__ = type(original_snapshot).__qualname__
    getter_calls = 0

    def fake_identity(_self: object) -> str:
        nonlocal getter_calls
        getter_calls += 1
        return "caller-controlled-identity"

    fake_snapshot_type.identity = property(fake_identity)
    fake_snapshot = fake_snapshot_type(
        *(
            object.__getattribute__(original_snapshot, item.name)
            for item in fields(original_snapshot)
        )
    )
    fake_evidence = _same_name_enum(AuthorityEvidenceState).SYNTHETIC_REFERENCE
    injected_registry = canonical_registry + (
        (type(fake_evidence), token_by_name["AuthorityEvidenceState"], "enum"),
        (fake_snapshot_type, token_by_name["RiskCapitalInputSnapshot"], "dataclass"),
    )
    canonical_digest = bankroll_module._authority_digest
    monkeypatch.setattr(bankroll_module, "_authority_type_registry", lambda: injected_registry)
    monkeypatch.setattr(bankroll_module, "_get_authority_type_registry", lambda: injected_registry)
    monkeypatch.setattr(
        bankroll_module,
        "_registered_authority_type",
        lambda _value, _kind: token_by_name["RiskCapitalInputSnapshot"],
    )
    monkeypatch.setattr(
        bankroll_module,
        "_authority_value",
        lambda _value: ("dataclass", token_by_name["RiskCapitalInputSnapshot"], ()),
    )
    monkeypatch.setattr(
        bankroll_module,
        "_authority_digest",
        lambda value: canonical_digest(value),
    )

    object.__setattr__(capital_a, "input_snapshot", fake_snapshot)
    object.__setattr__(capital_a, "evidence_state", fake_evidence)
    with pytest.raises(TypeError, match="factory authority"):
        bankroll_module._require_risk_capital(capital_a)
    with pytest.raises(TypeError, match="factory authority"):
        _ = capital_a.synthetic_scenario
    assert getter_calls == 0

    object.__setattr__(capital_a, "input_snapshot", original_snapshot)
    object.__setattr__(capital_a, "evidence_state", original_evidence)
    assert capital_a.synthetic_scenario is True
    assert original_snapshot.identity == original_snapshot_identity

    assert capital_a.input_snapshot is original_snapshot

    loss = long_premium_realistic_loss(
        currency=Currency.USDC,
        premium_debit_per_btc=D("10"),
        entry_execution_cost_per_btc=D("1"),
        modeled_exit_execution_cost_per_btc=D("1"),
        hedge_reserve_per_btc=D("0"),
        stress_reserve_per_btc=D("0"),
        evidence_state=LossEvidenceState.SYNTHETIC_SCENARIO,
    )
    synthetic_granularity = synthetic_quantity_granularity(
        instrument_id="BTC_USDC-28SEP26-84500-P",
        quantity_step=D("0.1"),
        minimum_quantity=D("0.1"),
        scenario_id="high-capital-spoof",
    )
    quantity_a = floor_quantity(
        risk_capital=capital_a,
        final_fraction=fraction_a,
        realistic_loss=loss,
        granularity=synthetic_granularity,
    )
    assert quantity_a.quantity > 0
    assert quantity_a.state is QuantityState.SYNTHETIC_SCENARIO_QUANTITY
    with pytest.raises(ValueError, match="risk-capital identity"):
        _decision_for(
            risk_capital=capital_b,
            final_fraction=fraction_b,
            realistic_loss=loss,
            granularity=synthetic_granularity,
            quantity=quantity_a,
            capital_tier=CapitalTier.T18,
        )

    synthetic_decision = _decision_for(
        risk_capital=capital_a,
        final_fraction=fraction_a,
        realistic_loss=loss,
        granularity=synthetic_granularity,
        quantity=quantity_a,
        capital_tier=CapitalTier.T18,
    )
    assert synthetic_decision.state is BankrollDecisionState.SYNTHETIC_SIZING_REFERENCE
    assert synthetic_decision.production_eligible is False

    names = (
        "f_robust",
        "f_tier",
        "f_strategy",
        "f_portfolio",
        "f_liquidity",
        "f_margin",
        "m_evidence",
        "m_uncertainty",
        "m_drawdown",
        "m_execution",
    )
    fake_calibration = compose_final_fraction(
        tuple(
            FractionInput(name, D("0.5"), "REAL_VERIFIED_E6", "E6:" + "f" * 64, True, True)
            for name in names
        )
    )
    assert fake_calibration.value is None
    fake_calibration_quantity = floor_quantity(
        risk_capital=capital_a,
        final_fraction=fake_calibration,
        realistic_loss=loss,
        granularity=synthetic_granularity,
    )
    assert fake_calibration_quantity.quantity == 0
    assert fake_calibration_quantity.state is QuantityState.RISK_CALIBRATION_INCOMPLETE
    fake_calibration_decision = _decision_for(
        risk_capital=capital_a,
        final_fraction=fake_calibration,
        realistic_loss=loss,
        granularity=synthetic_granularity,
        quantity=fake_calibration_quantity,
        capital_tier=CapitalTier.T18,
    )
    assert fake_calibration_decision.production_eligible is False
    assert fake_calibration_decision.state is BankrollDecisionState.RISK_CALIBRATION_INCOMPLETE


def test_forged_calibration_and_low_level_decision_cannot_create_authority() -> None:
    capital = _risk_capital(
        venue="1000000",
        hedge="0",
        fees="0",
        settlement="0",
        open_risk="0",
        locked="0",
    )
    loss = long_premium_realistic_loss(
        currency=Currency.USDC,
        premium_debit_per_btc=D("10"),
        entry_execution_cost_per_btc=D("0"),
        modeled_exit_execution_cost_per_btc=D("0"),
        hedge_reserve_per_btc=D("0"),
        stress_reserve_per_btc=D("0"),
        evidence_state=LossEvidenceState.SYNTHETIC_SCENARIO,
    )
    names = (
        "f_robust",
        "f_tier",
        "f_strategy",
        "f_portfolio",
        "f_liquidity",
        "f_margin",
        "m_evidence",
        "m_uncertainty",
        "m_drawdown",
        "m_execution",
    )
    forged_fraction = compose_final_fraction(
        tuple(
            FractionInput(
                name,
                D("0.5"),
                "REAL_VERIFIED_E6",
                "E6:" + "f" * 64,
                True,
                True,
            )
            for name in names
        )
    )
    granularity = _granularity("0.0001")
    quantity = floor_quantity(
        risk_capital=capital,
        final_fraction=forged_fraction,
        realistic_loss=loss,
        granularity=granularity,
    )
    assert quantity.quantity == 0
    assert quantity.state is QuantityState.RISK_CALIBRATION_INCOMPLETE
    decision = _decision_for(
        risk_capital=capital,
        realistic_loss=loss,
        final_fraction=forged_fraction,
        quantity=quantity,
        granularity=granularity,
        capital_tier=CapitalTier.T18,
        drawdown_multiplier=None,
    )
    assert decision.state is BankrollDecisionState.RISK_CALIBRATION_INCOMPLETE
    assert decision.production_eligible is False
    assert validate_bankroll_research_decision(decision) is decision
    assert not hasattr(decision, "__dict__")

    with pytest.raises(TypeError):
        BankrollResearchDecision()
    with pytest.raises((TypeError, ValueError)):
        replace(decision, state=BankrollDecisionState.ELIGIBLE_RESEARCH_QUANTITY)
    with pytest.raises(TypeError):
        copy(decision)
    with pytest.raises(TypeError):
        deepcopy(decision)
    with pytest.raises(TypeError):
        pickle.dumps(decision)

    forged_decision = object.__new__(BankrollResearchDecision)
    assert forged_decision.production_eligible is False
    with pytest.raises(AttributeError):
        object.__setattr__(forged_decision, "production_eligible", True)
    with pytest.raises(TypeError, match="factory authority"):
        validate_bankroll_research_decision(forged_decision)

    class DecisionSubclass(BankrollResearchDecision):
        pass

    subclass_value = object.__new__(DecisionSubclass)
    assert subclass_value.production_eligible is False
    with pytest.raises(TypeError, match="exact issued type"):
        validate_bankroll_research_decision(subclass_value)

    same_name = type(
        "BankrollResearchDecision",
        (),
        {"production_eligible": True},
    )()
    with pytest.raises(TypeError, match="exact issued type"):
        validate_bankroll_research_decision(same_name)

    object.__setattr__(decision, "state", BankrollDecisionState.ELIGIBLE_RESEARCH_QUANTITY)
    with pytest.raises(TypeError, match="factory authority"):
        validate_bankroll_research_decision(decision)
