from __future__ import annotations

from copy import copy
from dataclasses import fields
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from ov1.execution.economics import (
    CostBreakdown,
    CostComponent,
    CostState,
    ExecutionEconomicsError,
    ExecutionFailureCode,
    ExecutionQuote,
    FeeAssessment,
    FillState,
    LegEconomics,
    LiquidityRole,
    MakerFillObservation,
    OrderSide,
    PostFillDriftObservation,
    adverse_selection_component,
    aggregate_multi_leg_economics,
    assemble_cost_breakdown,
    estimate_executable_edge,
    estimate_maker_fill_bucket,
    estimate_option_delivery_fee,
    estimate_option_trading_fee,
    load_public_standard_option_fee_schedule,
    marketable_cost_breakdown,
    nonfill_penalty_component,
    resolve_option_quote,
    slippage_cost_component,
    spread_cost_component,
    synthetic_execution_quote,
    unknown_cost,
    walk_marketable_order,
)
from ov1.market.data import BookLevel, NormalizedOptionBook, NormalizedOptionTicker
from ov1.market.normalize import (
    AuthoritativeCausalView,
    ReplayCursorValidationError,
    VerifiedReplaySession,
    _VerifiedReplaySessionAPI,
)
from ov1.quant.contracts import CausalDataIdentity, causal_identity
from ov1.quant.forecasting.physical import estimate_physical_distribution
from ov1.quant.valuation.payoff import OptionLeg, TerminalPortfolio
from tests.quant_fixtures import verified_index_replay

ROOT = Path(__file__).resolve().parents[1]
PILOT_R2 = ROOT / "evidence/OV1-000D/public_pilot_r2/20260927T183157Z-17c143071b"
INSTRUMENT = "BTC_USDC-28SEP26-84500-C"
D = Decimal
FEE_AS_OF = datetime(2026, 9, 28, tzinfo=UTC)


def _final_replay(
    directory: Path = PILOT_R2,
) -> tuple[_VerifiedReplaySessionAPI, AuthoritativeCausalView]:
    replay = VerifiedReplaySession.from_directory(directory)
    while replay.step() is not None:
        pass
    return replay, replay.authoritative_view()


def _quote(
    identity: CausalDataIdentity,
    *,
    bid: str = "98",
    ask: str = "100",
    bids: tuple[tuple[str, str], ...] | None = None,
    asks: tuple[tuple[str, str], ...] | None = None,
    minimum: str | None = None,
) -> ExecutionQuote:
    return synthetic_execution_quote(
        instrument_id=INSTRUMENT,
        data_identity=identity,
        source_record_id="synthetic-quote",
        best_bid=D(bid),
        best_ask=D(ask),
        bid_levels=tuple(
            BookLevel(price=D(price), amount=D(amount))
            for price, amount in (bids if bids is not None else ((bid, "2"),))
        ),
        ask_levels=tuple(
            BookLevel(price=D(price), amount=D(amount))
            for price, amount in (asks if asks is not None else ((ask, "2"),))
        ),
        min_trade_amount_btc=D(minimum) if minimum is not None else None,
        index_price=D("60000"),
    )


def _component(amount: str, *, state: CostState = CostState.SYNTHETIC_SCENARIO) -> CostComponent:
    return CostComponent(D(amount), "EXPLICIT_REFERENCE", "synthetic-vector", state)


def _complete_costs(identity: CausalDataIdentity, *, incomplete: bool = False) -> CostBreakdown:
    missing = unknown_cost("IMPACT_UNKNOWN", ExecutionFailureCode.INSUFFICIENT_SLIPPAGE_CALIBRATION)
    return assemble_cost_breakdown(
        identity,
        fees=_component("1"),
        delivery_fee=_component("2"),
        spread=_component("3"),
        slippage=_component("4"),
        impact=missing if incomplete else _component("5"),
        funding=_component("6"),
        basis=_component("7"),
        nonfill=_component("8"),
        adverse_selection=_component("9"),
        hedge=_component("10"),
        model_risk_reserve=_component("11"),
        execution_mode="MARKETABLE_TAKER",
    )


def test_marketable_buy_and_sell_use_touch_and_visible_book_walk() -> None:
    _, view = _final_replay()
    identity = causal_identity(view)
    buy_quote = _quote(
        identity,
        bids=(("98", "1"),),
        asks=(("100", "0.5"), ("102", "1")),
    )
    buy = walk_marketable_order(buy_quote, OrderSide.BUY, D("1"))
    assert buy.state is FillState.FULL_FILL
    assert buy.touch_price_usdc_per_btc == D("100")
    assert buy.vwap_usdc_per_btc == D("101")
    assert spread_cost_component(buy_quote, buy).amount_usdc == D("1")
    assert slippage_cost_component(buy).amount_usdc == D("1")

    sell_quote = _quote(
        identity,
        bid="99",
        ask="101",
        bids=(("99", "0.5"), ("97", "1")),
        asks=(("101", "1"),),
    )
    sell = walk_marketable_order(sell_quote, OrderSide.SELL, D("1"))
    assert sell.state is FillState.FULL_FILL
    assert sell.touch_price_usdc_per_btc == D("99")
    assert sell.vwap_usdc_per_btc == D("98")
    assert spread_cost_component(sell_quote, sell).amount_usdc == D("1")
    assert slippage_cost_component(sell).amount_usdc == D("1")


def test_partial_fill_and_minimum_order_are_explicit() -> None:
    _, view = _final_replay()
    identity = causal_identity(view)
    quote = _quote(identity, asks=(("100", "0.2"),), minimum="0.1")
    partial = walk_marketable_order(quote, OrderSide.BUY, D("0.5"))
    assert partial.state is FillState.PARTIAL_FILL
    no_depth_quote = _quote(identity, asks=())
    no_depth = walk_marketable_order(no_depth_quote, OrderSide.BUY, D("0.5"))
    assert no_depth.state is FillState.INSUFFICIENT_DEPTH
    assert no_depth.failure_code is ExecutionFailureCode.INSUFFICIENT_EXECUTION_DEPTH
    assert partial.filled_quantity_btc == D("0.2")
    assert partial.unfilled_quantity_btc == D("0.3")
    assert partial.vwap_usdc_per_btc == D("100")

    too_small = walk_marketable_order(quote, OrderSide.BUY, D("0.05"))
    assert too_small.state is FillState.NO_FILL
    assert too_small.failure_code is ExecutionFailureCode.BELOW_MINIMUM_ORDER
    assert too_small.filled_quantity_btc == 0


def test_truth_pack_fee_scenario_is_versioned_and_owner_tier_stays_unknown() -> None:
    schedule = load_public_standard_option_fee_schedule(
        ROOT / "configs/market_truth/deribit_btc_usdc.yaml"
    )
    assert schedule.version == "OV1-DERIBIT-2026-09-26.3"
    assert schedule.maker_rate == D("0.0003")
    assert schedule.taker_rate == D("0.0003")
    fee = estimate_option_trading_fee(
        schedule,
        as_of_utc=FEE_AS_OF,
        side=OrderSide.BUY,
        role=LiquidityRole.TAKER,
        quantity_btc=D("1"),
        execution_price=D("10"),
        underlying_index_price=D("60000"),
    )
    assert fee.scenario_component.amount_usdc == D("1.250")
    assert fee.scenario_component.state is CostState.PUBLIC_SCENARIO
    assert fee.account_effective_component.amount_usdc is None
    assert (
        fee.account_effective_component.failure_code
        is ExecutionFailureCode.ACCOUNT_FEE_TIER_UNVERIFIED
    )

    no_schedule = estimate_option_trading_fee(
        None,
        as_of_utc=FEE_AS_OF,
        side=OrderSide.SELL,
        role=LiquidityRole.MAKER,
        quantity_btc=D("1"),
        execution_price=D("100"),
        underlying_index_price=D("60000"),
    )
    assert no_schedule.scenario_component.amount_usdc is None
    combo = estimate_option_trading_fee(
        schedule,
        as_of_utc=FEE_AS_OF,
        side=OrderSide.BUY,
        role=LiquidityRole.TAKER,
        quantity_btc=D("1"),
        execution_price=D("100"),
        underlying_index_price=D("60000"),
        combo_context=True,
    )
    assert combo.scenario_component.failure_code is ExecutionFailureCode.COMBO_DATA_UNAVAILABLE


def test_delivery_fee_daily_conflict_fails_closed_and_non_daily_is_scenario() -> None:
    schedule = load_public_standard_option_fee_schedule(
        ROOT / "configs/market_truth/deribit_btc_usdc.yaml"
    )
    daily = estimate_option_delivery_fee(
        schedule,
        as_of_utc=FEE_AS_OF,
        quantity_btc=D("1"),
        option_price_at_delivery=D("100"),
        underlying_index_price=D("60000"),
        is_daily_expiry=True,
    )
    assert daily.scenario_component.amount_usdc is None
    assert (
        daily.scenario_component.failure_code is ExecutionFailureCode.DAILY_DELIVERY_FEE_UNRESOLVED
    )
    non_daily = estimate_option_delivery_fee(
        schedule,
        as_of_utc=FEE_AS_OF,
        quantity_btc=D("1"),
        option_price_at_delivery=D("100"),
        underlying_index_price=D("60000"),
        is_daily_expiry=False,
    )
    assert non_daily.scenario_component.amount_usdc == D("9.00000")
    assert non_daily.account_effective_component.amount_usdc is None
    expires_worthless = estimate_option_delivery_fee(
        schedule,
        as_of_utc=FEE_AS_OF,
        quantity_btc=D("1"),
        option_price_at_delivery=D("0"),
        underlying_index_price=D("60000"),
        is_daily_expiry=False,
    )
    assert expires_worthless.scenario_component.amount_usdc == 0


def test_maker_bucket_nonfill_and_adverse_selection_contracts() -> None:
    key = ("BUY", 1, 2)
    no_data = estimate_maker_fill_bucket((), key)
    assert no_data.probability_fill is None
    assert no_data.failure_code is ExecutionFailureCode.INSUFFICIENT_FILL_CALIBRATION_DATA
    scenario = estimate_maker_fill_bucket(
        (
            MakerFillObservation(key, True, "scenario-a", None, synthetic=True),
            MakerFillObservation(key, False, "scenario-b", None, synthetic=True),
        ),
        key,
    )
    assert scenario.probability_fill == D("0.5")
    assert scenario.state is CostState.SYNTHETIC_SCENARIO
    nonfill = nonfill_penalty_component(scenario, expected_lost_edge_usdc=D("80"))
    assert nonfill.amount_usdc == D("40")
    assert nonfill.state is CostState.SYNTHETIC_SCENARIO
    blocked = nonfill_penalty_component(no_data, expected_lost_edge_usdc=D("80"))
    assert blocked.amount_usdc is None

    adverse = adverse_selection_component(
        (
            PostFillDriftObservation(OrderSide.BUY, D("100"), D("98"), D("1"), "buy", True),
            PostFillDriftObservation(OrderSide.SELL, D("100"), D("102"), D("1"), "sell", True),
        )
    )
    assert adverse.amount_usdc == D("2")
    assert adverse.state is CostState.SYNTHETIC_SCENARIO
    assert adverse_selection_component(()).failure_code is (
        ExecutionFailureCode.INSUFFICIENT_ADVERSE_SELECTION_DATA
    )


def test_entry_exit_quotes_are_separate_and_partial_costs_remain_incomplete() -> None:
    _, view = _final_replay()
    identity = causal_identity(view)
    entry = _quote(identity, bid="98", ask="100")
    exit_quote = _quote(identity, bid="95", ask="103")
    entry_fill = walk_marketable_order(entry, OrderSide.BUY, D("1"))
    exit_fill = walk_marketable_order(exit_quote, OrderSide.SELL, D("1"))
    assert spread_cost_component(entry, entry_fill).amount_usdc == D("1")
    assert spread_cost_component(exit_quote, exit_fill).amount_usdc == D("4")

    quote = _quote(identity, asks=(("100", "0.25"),))
    partial = walk_marketable_order(quote, OrderSide.BUY, D("1"))
    fee = estimate_option_trading_fee(
        None,
        as_of_utc=causal_identity(view).observed_cutoff_utc,
        side=OrderSide.BUY,
        role=LiquidityRole.TAKER,
        quantity_btc=partial.filled_quantity_btc,
        execution_price=partial.vwap_usdc_per_btc or D("1"),
        underlying_index_price=D("60000"),
    )
    costs = marketable_cost_breakdown(
        quote,
        partial,
        fee,
        delivery_fee=unknown_cost(
            "DELIVERY_FEE_UNKNOWN", ExecutionFailureCode.ACCOUNT_FEE_TIER_UNVERIFIED
        ),
        hedge_selected=False,
    )
    assert "nonfill" in costs.missing_components
    assert costs.total_usdc is None
    wrong_time_fee = FeeAssessment(
        fee.scenario_component,
        fee.account_effective_component,
        fee.schedule_version,
        quote.cutoff_utc + timedelta(seconds=1),
    )
    with pytest.raises(ValueError, match="timestamp"):
        marketable_cost_breakdown(
            quote,
            partial,
            wrong_time_fee,
            delivery_fee=unknown_cost(
                "DELIVERY_FEE_UNKNOWN", ExecutionFailureCode.ACCOUNT_FEE_TIER_UNVERIFIED
            ),
            hedge_selected=False,
        )


def test_scenario_cost_factory_rejects_unsubstantiated_observed_claims() -> None:
    _, view = _final_replay()
    identity = causal_identity(view)
    with pytest.raises(ValueError, match="explicit scenarios"):
        assemble_cost_breakdown(
            identity,
            fees=CostComponent(D("1"), "CLAIMED", "caller", CostState.OBSERVED),
            delivery_fee=_component("0"),
            spread=_component("0"),
            slippage=_component("0"),
            impact=_component("0"),
            funding=_component("0"),
            basis=_component("0"),
            nonfill=_component("0"),
            adverse_selection=_component("0"),
            hedge=_component("0"),
            model_risk_reserve=_component("0"),
            execution_mode="MARKETABLE_TAKER",
        )


def test_multi_leg_costs_sum_components_without_assuming_atomic_fills() -> None:
    _, view = _final_replay()
    identity = causal_identity(view)
    quote = _quote(identity)
    full = walk_marketable_order(quote, OrderSide.BUY, D("1"))
    partial_quote = _quote(identity, bids=(("98", "0.2"),))
    partial = walk_marketable_order(partial_quote, OrderSide.SELL, D("0.5"))
    full_costs = _complete_costs(identity)
    partial_costs = _complete_costs(identity, incomplete=True)
    aggregate = aggregate_multi_leg_economics(
        (
            LegEconomics("call", OrderSide.BUY, full, full_costs),
            LegEconomics("put", OrderSide.SELL, partial, partial_costs),
        )
    )
    assert not aggregate.all_legs_full
    assert aggregate.native_combo_state is ExecutionFailureCode.COMBO_DATA_UNAVAILABLE
    assert dict(aggregate.aggregate_components_usdc)["fees"] == D("2")
    assert dict(aggregate.aggregate_components_usdc)["impact"] is None
    assert "no atomic" in aggregate.leg_risk_note


def test_quote_adapter_uses_one_causal_source_and_rejects_wrong_replay() -> None:
    replay = VerifiedReplaySession.from_directory(PILOT_R2)
    early_view: AuthoritativeCausalView | None = None
    while (step := replay.step()) is not None:
        if any(
            record.instrument_id == INSTRUMENT
            and isinstance(record.payload, (NormalizedOptionBook, NormalizedOptionTicker))
            for record in step.normalized_records
        ):
            early_view = replay.authoritative_view()
            break
    assert early_view is not None
    early = resolve_option_quote(replay, early_view, INSTRUMENT, max_age_seconds=3600)
    assert early.source_sequence <= early_view.arrival_sequence
    assert early.source_kind in {"OPTION_BOOK", "OPTION_TICKER"}
    assert early.best_bid <= early.best_ask

    other_replay, other_view = _final_replay()
    with pytest.raises(ReplayCursorValidationError):
        resolve_option_quote(other_replay, early_view, INSTRUMENT)
    with pytest.raises(ReplayCursorValidationError):
        resolve_option_quote(replay, replay.inspect_through(), INSTRUMENT)  # type: ignore[arg-type]

    while replay.step() is not None:
        pass
    final = resolve_option_quote(
        replay, replay.authoritative_view(), INSTRUMENT, max_age_seconds=3600
    )
    assert final.source_sequence >= early.source_sequence
    assert final.data_identity.prefix_sha256 != early.data_identity.prefix_sha256
    with pytest.raises(ExecutionEconomicsError) as stale:
        resolve_option_quote(replay, replay.authoritative_view(), INSTRUMENT, max_age_seconds=0)
    assert stale.value.code is ExecutionFailureCode.STALE_QUOTE

    synthetic = _quote(causal_identity(replay.authoritative_view()))
    with pytest.raises(TypeError):
        ExecutionQuote()
    with pytest.raises(TypeError):
        copy(synthetic)
    detached = object.__new__(ExecutionQuote)
    for field in fields(synthetic):
        object.__setattr__(detached, field.name, getattr(synthetic, field.name))
    with pytest.raises(TypeError, match="factory authority"):
        walk_marketable_order(detached, OrderSide.BUY, D("1"))


def test_executable_edge_requires_attested_pstar_matching_cost_identity(
    tmp_path: Path,
) -> None:
    origin = datetime(2026, 1, 1, tzinfo=UTC)
    observations = tuple(
        (origin + timedelta(seconds=10 * index), price, "continuity", "connection")
        for index, price in enumerate((100.0, 101.0, 99.0, 102.0, 100.0, 103.0, 101.0))
    )
    replay, view = verified_index_replay(
        tmp_path / "edge-reference", "execution-edge-reference", observations
    )
    result = estimate_physical_distribution(replay, view, horizon_seconds=10)
    assert result.distribution is not None
    identity = causal_identity(view)
    expiry = identity.observed_cutoff_utc + timedelta(seconds=10)
    portfolio = TerminalPortfolio(
        legs=(
            OptionLeg(
                option_type="call",
                strike=100,
                signed_contracts=1,
                contract_size_btc=1,
                expiry_utc=expiry,
            ),
        ),
        expiry_utc=expiry,
        terminal_cash_adjustment_usdc=0,
    )
    complete = estimate_executable_edge(
        replay,
        view,
        distribution=result.distribution,
        portfolio=portfolio,
        entry_legs=(
            LegEconomics(
                "call",
                OrderSide.BUY,
                walk_marketable_order(_quote(identity, bid="98", ask="100"), OrderSide.BUY, D("1")),
                _complete_costs(identity),
            ),
        ),
        costs=_complete_costs(identity),
    )
    assert complete.status == "EXECUTABLE_EDGE_ESTIMATE"
    assert complete.total_cost_usdc == D("66")
    assert complete.entry_debit_usdc == D("100")
    assert complete.edge_usdc == complete.expected_gross_payoff_usdc - D("166")
    assert complete.evidence_scope == "EXPLICIT_SCENARIO"
    assert complete.promotion_eligible is False

    incomplete = estimate_executable_edge(
        replay,
        view,
        distribution=result.distribution,
        portfolio=portfolio,
        entry_legs=(
            LegEconomics(
                "call",
                OrderSide.BUY,
                walk_marketable_order(_quote(identity, bid="98", ask="100"), OrderSide.BUY, D("1")),
                _complete_costs(identity),
            ),
        ),
        costs=_complete_costs(identity, incomplete=True),
    )
    assert incomplete.status == "EXECUTION_ECONOMICS_INCOMPLETE"
    assert incomplete.edge_usdc is None
    assert incomplete.total_cost_usdc is None
    assert incomplete.missing_components == ("impact",)

    partial = estimate_executable_edge(
        replay,
        view,
        distribution=result.distribution,
        portfolio=portfolio,
        entry_legs=(
            LegEconomics(
                "call",
                OrderSide.BUY,
                walk_marketable_order(
                    _quote(identity, asks=(("100", "0.2"),)), OrderSide.BUY, D("1")
                ),
                _complete_costs(identity),
            ),
        ),
        costs=_complete_costs(identity),
    )
    assert partial.status == "EXECUTION_ECONOMICS_INCOMPLETE"
    assert partial.edge_usdc is None
    assert "entry_fill" in partial.missing_components


def test_future_option_rows_cannot_be_selected_through_an_earlier_view() -> None:
    replay, early_view = _final_replay()
    first_record = next(
        record
        for record in early_view.records
        if record.instrument_id == INSTRUMENT
        and isinstance(record.payload, (NormalizedOptionBook, NormalizedOptionTicker))
    )
    early_replay = VerifiedReplaySession.from_directory(PILOT_R2)
    while early_replay.current_arrival_sequence < first_record.raw_record_sequence:
        assert early_replay.step() is not None
    bounded_view = early_replay.authoritative_view()
    bounded_quote = resolve_option_quote(
        early_replay, bounded_view, INSTRUMENT, max_age_seconds=3600
    )
    assert bounded_quote.source_sequence <= bounded_view.arrival_sequence
    assert bounded_view.arrival_sequence < replay.final_arrival_sequence
