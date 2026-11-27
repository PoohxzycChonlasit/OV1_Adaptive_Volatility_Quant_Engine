from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from tools.ov1_eth_usdc_fee_rule_qualification_002 import (
    PromotionDecision,
    PromotionStatus,
    build_original_fixture_reconciliation,
    classify_linear_daily_maker_promotion,
)

ROOT = Path(__file__).resolve().parents[1]
INSTRUMENT_RAW = (
    ROOT
    / "evidence/OV1-001"
    / "OV1_ETH_USDC_PRIMARY_CONTRACT_AND_FEE_SOURCE_CAPTURE_001"
    / "raw/004_exact_instrument.raw"
)
PROMOTION_START = datetime(2026, 11, 5, 12, 0, tzinfo=UTC)
ACTIVE_AS_OF = datetime(2026, 11, 9, 5, 52, 16, tzinfo=UTC)


@dataclass(frozen=True, slots=True)
class PromotionInputs:
    kind: str
    instrument_type: str
    settlement_period: str
    base_currency: str
    quote_currency: str
    settlement_currency: str
    expiry_utc: datetime
    liquidity_role: str
    as_of_utc: datetime


def _instrument_inputs() -> PromotionInputs:
    payload = json.loads(INSTRUMENT_RAW.read_text(encoding="utf-8"), parse_float=Decimal)
    row = payload["result"]
    expiry = datetime.fromtimestamp(int(row["expiration_timestamp"]) / 1000, tz=UTC)
    return PromotionInputs(
        kind=row["kind"],
        instrument_type=row["instrument_type"],
        settlement_period=row["settlement_period"],
        base_currency=row["base_currency"],
        quote_currency=row["quote_currency"],
        settlement_currency=row["settlement_currency"],
        expiry_utc=expiry,
        liquidity_role="maker",
        as_of_utc=ACTIVE_AS_OF,
    )


def _classify(
    *,
    kind: str | None = None,
    instrument_type: str | None = None,
    settlement_period: str | None = None,
    base_currency: str | None = None,
    quote_currency: str | None = None,
    settlement_currency: str | None = None,
    expiry_utc: datetime | None = None,
    liquidity_role: str | None = None,
    as_of_utc: datetime | None = None,
) -> PromotionDecision:
    fields = _instrument_inputs()
    return classify_linear_daily_maker_promotion(
        kind=fields.kind if kind is None else kind,
        instrument_type=(fields.instrument_type if instrument_type is None else instrument_type),
        settlement_period=(
            fields.settlement_period if settlement_period is None else settlement_period
        ),
        base_currency=fields.base_currency if base_currency is None else base_currency,
        quote_currency=fields.quote_currency if quote_currency is None else quote_currency,
        settlement_currency=(
            fields.settlement_currency if settlement_currency is None else settlement_currency
        ),
        expiry_utc=fields.expiry_utc if expiry_utc is None else expiry_utc,
        liquidity_role=fields.liquidity_role if liquidity_role is None else liquidity_role,
        as_of_utc=fields.as_of_utc if as_of_utc is None else as_of_utc,
    )


def test_exact_eth_daily_fixture_is_promotion_eligible_at_current_capture_time() -> None:
    decision = _classify()

    assert decision.status is PromotionStatus.ELIGIBLE_ZERO_BPS_MAKER
    assert decision.maker_fee_bps == Decimal("0")


def test_promotion_start_is_inclusive_and_one_microsecond_before_is_not_active() -> None:
    at_start = _classify(as_of_utc=PROMOTION_START)
    before_start = _classify(as_of_utc=PROMOTION_START - timedelta(microseconds=1))

    assert at_start.status is PromotionStatus.ELIGIBLE_ZERO_BPS_MAKER
    assert before_start.status is PromotionStatus.BEFORE_EFFECTIVE_TIME


def test_taker_is_unchanged_by_maker_promotion() -> None:
    decision = _classify(liquidity_role="taker")

    assert decision.status is PromotionStatus.TAKER_UNCHANGED
    assert decision.maker_fee_bps is None


def test_friday_linear_option_expiry_is_excluded() -> None:
    decision = _classify(expiry_utc=datetime(2026, 11, 13, 8, 0, tzinfo=UTC))

    assert decision.status is PromotionStatus.FRIDAY_EXPIRY_INELIGIBLE


def test_expired_instrument_is_not_classified_under_current_promotion() -> None:
    decision = _classify(expiry_utc=datetime(2026, 11, 8, 8, 0, tzinfo=UTC))

    assert decision.status is PromotionStatus.INSTRUMENT_EXPIRED


def test_inverse_or_non_usdc_options_are_excluded() -> None:
    inverse = _classify(instrument_type="reversed")
    wrong_settlement = _classify(settlement_currency="ETH")

    assert inverse.status is PromotionStatus.INSTRUMENT_CLASS_INELIGIBLE
    assert wrong_settlement.status is PromotionStatus.INSTRUMENT_CLASS_INELIGIBLE


def test_non_daily_linear_options_are_excluded() -> None:
    decision = _classify(settlement_period="week")

    assert decision.status is PromotionStatus.INSTRUMENT_CLASS_INELIGIBLE


def test_unlisted_underlying_is_excluded() -> None:
    decision = _classify(base_currency="LTC")

    assert decision.status is PromotionStatus.UNDERLYING_INELIGIBLE


def test_last_published_date_is_unresolved_and_day_after_is_outside_window() -> None:
    future_expiry = datetime(2027, 2, 2, 8, 0, tzinfo=UTC)
    end_date = _classify(
        expiry_utc=future_expiry,
        as_of_utc=datetime(2027, 1, 31, 12, 0, tzinfo=UTC),
    )
    after_end = _classify(
        expiry_utc=future_expiry,
        as_of_utc=datetime(2027, 2, 1, 0, 0, tzinfo=UTC),
    )

    assert end_date.status is PromotionStatus.END_TIME_UNSPECIFIED
    assert after_end.status is PromotionStatus.AFTER_STATED_WINDOW


def test_promotion_scenarios_leave_original_taker_fixture_accounting_unchanged() -> None:
    result = build_original_fixture_reconciliation(ROOT)
    current = result["current_model_scenario"]

    assert current["entry_fee_usdc"] == "0.050000"
    assert current["exit_fee_usdc"] == "0.027500"
    assert current["total_fees_usdc"] == "0.077500"
    assert current["final_cash_usdc"] == "99.742500"
    assert current["realized_net_pnl_usdc"] == "-0.257500"
    assert current["account_effective_fee_status"] == "UNKNOWN"
    assert result["published_maker_promotion_scenario"]["applies_to_existing_fixture"] is False

    states = result["accounting_state_changes"]
    pending = states["entry_filled_and_exit_pending"]
    closed = states["position_closed"]
    assert pending["cash_usdc"] == "99.550000"
    assert pending["position_quantity_eth"] == "0.1"
    assert pending["cost_basis_usdc"] == "0.450000"
    assert pending["position_risk_reserve_usdc"] == "0.47000"
    assert pending["risk_cap_headroom_usdc"] == "4.53000"
    assert closed["reserved_cash_usdc"] == "0"
    assert closed["open_order_risk_usdc"] == "0"
    assert closed["aggregate_risk_usdc"] == "0"


@pytest.mark.parametrize(
    "expiry_utc,as_of_utc",
    [
        (datetime(2026, 11, 11, 8, 0), ACTIVE_AS_OF),
        (datetime(2026, 11, 11, 8, 0, tzinfo=UTC), datetime(2026, 11, 9, 5, 52, 16)),
    ],
)
def test_rule_requires_aware_timestamps(expiry_utc: datetime, as_of_utc: datetime) -> None:
    with pytest.raises(ValueError):
        _classify(expiry_utc=expiry_utc, as_of_utc=as_of_utc)
