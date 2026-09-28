from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

from ov1.execution.economics import ExecutionFailureCode, FillState, OrderSide
from ov1.hedge.baseline import (
    HedgeAction,
    HedgeAvailability,
    HedgeInstrumentKind,
    HedgeScenario,
    evaluate_fixed_delta_band,
    resolve_hedge_market,
)
from ov1.market.data import BookLevel, NormalizedInstrument
from ov1.market.normalize import (
    AuthoritativeCausalView,
    VerifiedReplaySession,
    _VerifiedReplaySessionAPI,
)
from ov1.quant.contracts import CausalDataIdentity, causal_identity

ROOT = Path(__file__).resolve().parents[1]
PILOT_R2 = ROOT / "evidence/OV1-000D/public_pilot_r2/20260927T183157Z-17c143071b"
D = Decimal
DEFAULT_FUNDING = D("0.0002")
DEFAULT_BASIS = D("0.5")


def _final_replay() -> tuple[_VerifiedReplaySessionAPI, AuthoritativeCausalView]:
    replay = VerifiedReplaySession.from_directory(PILOT_R2)
    while replay.step() is not None:
        pass
    return replay, replay.authoritative_view()


def _scenario(
    identity: CausalDataIdentity,
    *,
    depth: str = "1",
    funding: Decimal | None = DEFAULT_FUNDING,
    basis: Decimal | None = DEFAULT_BASIS,
    instrument_kind: HedgeInstrumentKind = HedgeInstrumentKind.PERPETUAL,
) -> HedgeScenario:
    return HedgeScenario(
        instrument_kind=instrument_kind,
        instrument_id=(
            "BTC_USDC-PERPETUAL"
            if instrument_kind is HedgeInstrumentKind.PERPETUAL
            else "BTC_USDC-28SEP26"
        ),
        data_identity=identity,
        source_id="explicit-hedge-scenario",
        best_bid=D("99"),
        best_ask=D("101"),
        bid_levels=(BookLevel(price=D("99"), amount=D(depth)),),
        ask_levels=(BookLevel(price=D("101"), amount=D(depth)),),
        fee_rate_on_notional=D("0.001"),
        funding_rate_per_8h=(funding if instrument_kind is HedgeInstrumentKind.PERPETUAL else None),
        funding_intervals=(
            3 if funding is not None and instrument_kind is HedgeInstrumentKind.PERPETUAL else None
        ),
        basis_per_btc=basis,
        tracking_error_usdc=D("0.2"),
        impact_usdc=D("0.3"),
        matching_expiry_utc=(
            datetime(2026, 9, 28, tzinfo=UTC)
            if instrument_kind is HedgeInstrumentKind.MATCHING_EXPIRY_FUTURE
            else None
        ),
    )


def test_real_pilot_hedge_adapter_reports_top_only_and_missing_matching_future() -> None:
    replay, view = _final_replay()
    identity = causal_identity(view)
    perp = resolve_hedge_market(replay, view, instrument_kind=HedgeInstrumentKind.PERPETUAL)
    assert perp.data_identity == identity
    assert perp.instrument_id == "BTC_USDC-PERPETUAL"
    assert perp.availability is HedgeAvailability.AVAILABLE_TOP_ONLY
    assert perp.best_bid is not None and perp.best_ask is not None
    assert perp.bid_size_btc is None and perp.ask_size_btc is None
    assert perp.projected_funding_cost_usdc is None
    assert perp.projected_basis_cost_usdc is None
    assert perp.observed_basis_usdc_per_btc is not None

    option = next(
        record.payload
        for record in view.records
        if isinstance(record.payload, NormalizedInstrument)
        and record.payload.product_kind == "option"
    )
    assert option.expiration_time_utc is not None
    future = resolve_hedge_market(
        replay,
        view,
        instrument_kind=HedgeInstrumentKind.MATCHING_EXPIRY_FUTURE,
        expiry_utc=option.expiration_time_utc,
    )
    assert future.availability is HedgeAvailability.MATCHING_EXPIRY_FUTURE_UNAVAILABLE
    assert future.instrument_id is None


def test_fixed_band_candidates_compare_no_partial_and_full_hedge_costs() -> None:
    _, view = _final_replay()
    identity = causal_identity(view)
    candidates = evaluate_fixed_delta_band(D("0.5"), D("0.1"), _scenario(identity))
    assert tuple(item.action for item in candidates) == (
        HedgeAction.NO_HEDGE,
        HedgeAction.PARTIAL_HEDGE,
        HedgeAction.FULL_TARGET_HEDGE,
    )
    no_hedge, partial, full = candidates
    assert no_hedge.delta_after_btc == D("0.5")
    assert no_hedge.known_cost_usdc == 0
    assert not no_hedge.missing_components
    assert partial.side is OrderSide.SELL
    assert partial.requested_quantity_btc == D("0.4")
    assert partial.filled_quantity_btc == D("0.4")
    assert partial.delta_before_btc == D("0.5")
    assert partial.delta_after_btc == D("0.1")
    assert partial.execution_cost.amount_usdc == D("0.43960")
    assert partial.funding_cost.amount_usdc == D("-0.023760")
    assert partial.basis_cost.amount_usdc == D("0.20")
    assert partial.tracking_error.amount_usdc == D("0.2")
    assert partial.impact_cost.amount_usdc == D("0.3")
    assert partial.known_cost_usdc == D("1.115840")
    assert not partial.missing_components
    assert partial.evidence_scope == "SYNTHETIC_SCENARIO"
    assert full.requested_quantity_btc == D("0.5")
    assert full.delta_after_btc == 0
    negative_funding = evaluate_fixed_delta_band(
        D("0.5"), D("0.1"), _scenario(identity, funding=D("-0.0002"))
    )[1]
    assert negative_funding.funding_cost.amount_usdc == D("0.023760")


def test_hedge_depth_funding_and_basis_unknowns_remain_explicit() -> None:
    _, view = _final_replay()
    identity = causal_identity(view)
    shallow = evaluate_fixed_delta_band(D("0.5"), D("0.1"), _scenario(identity, depth="0.1"))[1]
    assert shallow.fill_state is FillState.PARTIAL_FILL
    assert shallow.filled_quantity_btc == D("0.1")
    assert shallow.delta_after_btc == D("0.4")
    assert shallow.execution_cost.amount_usdc is None
    assert shallow.execution_cost.failure_code is ExecutionFailureCode.INSUFFICIENT_EXECUTION_DEPTH

    unprojected = evaluate_fixed_delta_band(
        D("0.5"), D("0.1"), _scenario(identity, funding=None, basis=None)
    )[1]
    assert unprojected.funding_cost.amount_usdc is None
    assert unprojected.funding_cost.failure_code is ExecutionFailureCode.INSUFFICIENT_FUNDING_DATA
    assert unprojected.basis_cost.amount_usdc is None
    assert unprojected.basis_cost.failure_code is ExecutionFailureCode.INSUFFICIENT_BASIS_DATA
    assert unprojected.missing_components == ("funding_cost", "basis_cost")


def test_missing_market_cannot_be_ranked_as_zero_cost_hedge() -> None:
    candidates = evaluate_fixed_delta_band(D("0.5"), D("0.1"), None)
    assert candidates[0].action is HedgeAction.NO_HEDGE
    assert candidates[0].known_cost_usdc == 0
    for candidate in candidates[1:]:
        assert candidate.known_cost_usdc is None
        assert candidate.missing_components
        assert candidate.evidence_scope == "UNAVAILABLE"


def test_matching_expiry_future_records_expiry_and_models_basis_not_funding() -> None:
    _, view = _final_replay()
    identity = causal_identity(view)
    candidate = evaluate_fixed_delta_band(
        D("0.5"),
        D("0.1"),
        _scenario(
            identity,
            instrument_kind=HedgeInstrumentKind.MATCHING_EXPIRY_FUTURE,
            basis=D("-2"),
        ),
    )[1]
    assert candidate.instrument_kind is HedgeInstrumentKind.MATCHING_EXPIRY_FUTURE
    assert candidate.matching_expiry_utc == datetime(2026, 9, 28, tzinfo=UTC)
    assert candidate.funding_cost.amount_usdc == 0
    assert candidate.funding_cost.state.value == "NOT_APPLICABLE"
    assert candidate.basis_cost.amount_usdc == D("0.8")
