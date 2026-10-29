from __future__ import annotations

import json
from decimal import Decimal, ROUND_FLOOR

import pytest

from tools.research.ov1_g3_two_leg_straddle_feasibility import (
    MINIMUM_LEG_QUANTITY_CONTRACTS,
    OPTIONS_PREMIUM_FEE_CAP,
    RISK_FRACTION,
    SCENARIO_NAV_USDC,
    SHARED_ILLUSTRATIVE_RESERVE_USDC,
    analytical_max_combined_ask_usdc_per_btc,
    calculate_straddle_cost,
    report,
)

D = Decimal


def test_395_395_m01_asks_pass_individually_but_fail_shared_straddle_budget() -> None:
    result = calculate_straddle_cost(
        call_ask_usdc_per_btc=D("395"),
        put_ask_usdc_per_btc=D("395"),
        extra_slippage_ticks_per_leg=0,
    )

    assert result.call.execution_price_usdc_per_btc == D("400")
    assert result.put.execution_price_usdc_per_btc == D("400")
    assert result.call.premium_debit_usdc == D("4.00")
    assert result.put.premium_debit_usdc == D("4.00")
    assert result.call.entry_fee_upper_bound_usdc == D("0.50000000")
    assert result.put.entry_fee_upper_bound_usdc == D("0.50000000")
    assert result.combined_premium_debit_usdc == D("8.00")
    assert result.combined_entry_fee_upper_bound_usdc == D("1.00000000")
    assert result.combined_worst_case_paid_loss_usdc == D("9.00000000")
    assert result.shared_risk_reserve_usdc == D("0.50")
    assert result.combined_risk_load_usdc == D("9.50000000")
    assert result.risk_budget_usdc == D("5.00")
    assert result.call_individually_affordable
    assert result.put_individually_affordable
    assert not result.combined_risk_feasible
    assert result.combined_cash_feasible
    assert not result.symbolic_straddle_feasible


@pytest.mark.parametrize(
    ("extra_ticks", "expected_with_reserve", "expected_zero_reserve"),
    [(0, "390", "430"), (1, "380", "420"), (5, "340", "380")],
)
def test_analytical_pair_ask_ceiling_matches_independent_risk_equation(
    extra_ticks: int,
    expected_with_reserve: str,
    expected_zero_reserve: str,
) -> None:
    adverse_ticks = 1 + extra_ticks
    risk_budget = SCENARIO_NAV_USDC * RISK_FRACTION
    raw_primary_ceiling = (
        (risk_budget - SHARED_ILLUSTRATIVE_RESERVE_USDC)
        / (MINIMUM_LEG_QUANTITY_CONTRACTS * (D("1") + OPTIONS_PREMIUM_FEE_CAP))
        - D("2") * D(adverse_ticks) * D("5")
    )
    expected_primary = (
        (raw_primary_ceiling / D("5")).to_integral_value(rounding=ROUND_FLOOR) * D("5")
    )

    actual_primary = analytical_max_combined_ask_usdc_per_btc(
        adverse_ticks_per_leg=adverse_ticks,
    )
    actual_zero_reserve = analytical_max_combined_ask_usdc_per_btc(
        shared_risk_reserve_usdc=D("0"),
        adverse_ticks_per_leg=adverse_ticks,
    )

    assert expected_primary == D(expected_with_reserve)
    assert actual_primary == D(expected_with_reserve)
    assert actual_zero_reserve == D(expected_zero_reserve)


@pytest.mark.parametrize(
    ("extra_ticks", "ask_each"),
    [(0, "195"), (1, "190"), (5, "170")],
)
def test_primary_ceiling_fits_once_only_shared_reserve_is_applied(
    extra_ticks: int, ask_each: str
) -> None:
    result = calculate_straddle_cost(
        call_ask_usdc_per_btc=D(ask_each),
        put_ask_usdc_per_btc=D(ask_each),
        extra_slippage_ticks_per_leg=extra_ticks,
    )

    assert result.call.execution_price_usdc_per_btc == D("200")
    assert result.put.execution_price_usdc_per_btc == D("200")
    assert result.combined_premium_debit_usdc == D("4.00")
    assert result.combined_entry_fee_upper_bound_usdc == D("0.50000000")
    assert result.combined_worst_case_paid_loss_usdc == D("4.50000000")
    assert result.combined_risk_load_usdc == D("5.00000000")
    assert result.cash_after_entry_usdc == D("95.50000000")
    assert result.symbolic_straddle_feasible
    assert not result.market_input_gates_passed


def test_one_tick_above_analytical_pair_ceiling_exceeds_shared_risk_budget() -> None:
    result = calculate_straddle_cost(
        call_ask_usdc_per_btc=D("200"),
        put_ask_usdc_per_btc=D("195"),
        extra_slippage_ticks_per_leg=0,
    )

    assert result.combined_risk_load_usdc == D("5.05625000")
    assert not result.combined_risk_feasible
    assert not result.symbolic_straddle_feasible


def test_one_affordable_leg_does_not_make_the_pair_affordable() -> None:
    result = calculate_straddle_cost(
        call_ask_usdc_per_btc=D("100"),
        put_ask_usdc_per_btc=D("400"),
    )

    assert result.call_individually_affordable
    assert not result.put_individually_affordable
    assert not result.combined_risk_feasible
    assert not result.symbolic_straddle_feasible


def test_one_leg_below_minimum_order_size_is_rejected() -> None:
    with pytest.raises(ValueError, match="put quantity is below the minimum"):
        calculate_straddle_cost(
            call_ask_usdc_per_btc=D("195"),
            put_ask_usdc_per_btc=D("195"),
            put_quantity_contracts=D("0.005"),
        )


def test_m04_quantity_cannot_exceed_fixed_minimum() -> None:
    with pytest.raises(ValueError, match="put quantity is fixed at the documented minimum"):
        calculate_straddle_cost(
            call_ask_usdc_per_btc=D("195"),
            put_ask_usdc_per_btc=D("195"),
            put_quantity_contracts=D("0.02"),
        )


@pytest.mark.parametrize("invalid_ask", [D("0"), D("397")])
def test_invalid_leg_quote_is_rejected(invalid_ask: Decimal) -> None:
    with pytest.raises(ValueError):
        calculate_straddle_cost(
            call_ask_usdc_per_btc=D("195"),
            put_ask_usdc_per_btc=invalid_ask,
        )


@pytest.mark.parametrize(
    ("index", "expected_fee"),
    [("50000", "0.15000000"), ("100000", "0.25000000")],
)
def test_fee_uses_lower_of_standard_rate_and_premium_cap_when_index_is_known(
    index: str, expected_fee: str
) -> None:
    result = calculate_straddle_cost(
        call_ask_usdc_per_btc=D("195"),
        put_ask_usdc_per_btc=D("195"),
        index_usdc_per_btc=D(index),
    )

    assert result.call.entry_fee_upper_bound_usdc == D(expected_fee)
    assert result.put.entry_fee_upper_bound_usdc == D(expected_fee)
    assert result.combined_entry_fee_upper_bound_usdc == D(expected_fee) * D("2")
    assert result.call.fee_basis == "STANDARD_TAKER_RATE_AND_PREMIUM_CAP"


def test_usdt_account_fails_currency_gate_without_conversion() -> None:
    result = calculate_straddle_cost(
        call_ask_usdc_per_btc=D("195"),
        put_ask_usdc_per_btc=D("195"),
        account_currency="USDT",
        actual_current_usdc_nav=None,
    )

    assert not result.market_input_gates_passed
    assert "ACCOUNT_CURRENCY_NOT_USDC" in result.market_input_gate_reasons
    assert "ACTUAL_USDC_NAV_UNKNOWN" in result.market_input_gate_reasons


def test_unknown_actual_usdc_nav_fails_market_input_gate() -> None:
    result = calculate_straddle_cost(
        call_ask_usdc_per_btc=D("195"),
        put_ask_usdc_per_btc=D("195"),
        actual_current_usdc_nav=None,
    )

    assert "ACTUAL_USDC_NAV_UNKNOWN" in result.market_input_gate_reasons
    assert not result.market_input_gates_passed


@pytest.mark.parametrize(
    ("flag_name", "expected_reason"),
    [
        ("liquidity_inputs_available", "LIQUIDITY_INPUTS_UNAVAILABLE"),
        ("execution_inputs_available", "EXECUTION_INPUTS_UNAVAILABLE"),
    ],
)
def test_missing_liquidity_or_execution_inputs_fails_market_gate(
    flag_name: str, expected_reason: str
) -> None:
    flags = {
        "observed_quotes_available": True,
        "liquidity_inputs_available": True,
        "execution_inputs_available": True,
    }
    flags[flag_name] = False
    result = calculate_straddle_cost(
        call_ask_usdc_per_btc=D("195"),
        put_ask_usdc_per_btc=D("195"),
        actual_current_usdc_nav=D("100"),
        **flags,
    )

    assert expected_reason in result.market_input_gate_reasons
    assert not result.market_input_gates_passed


def test_market_gate_fails_when_hypothetical_quotes_are_not_observed() -> None:
    result = calculate_straddle_cost(
        call_ask_usdc_per_btc=D("195"),
        put_ask_usdc_per_btc=D("195"),
    )

    assert "OBSERVED_QUOTES_UNAVAILABLE" in result.market_input_gate_reasons
    assert not result.market_input_gates_passed


def test_symbolic_report_keeps_m04_blocked_and_does_not_claim_market_feasibility() -> None:
    result = report()

    assert json.loads(json.dumps(result)) == result
    assert result["m04"]["frozen_origin_utc"] == "2026-10-30T00:00:00Z"
    assert result["m04"]["observation_status"] == "NOT_RUN_NO_MARKET_DATA_ACQUIRED"
    assert result["m01_395_395_hypothetical_ask_case"]["symbolic_straddle_feasible"] is False
    assert result["conclusion"]["observed_market_feasibility"] == (
        "UNKNOWN_NOT_ASSESSED_NO_QUOTES_OR_DEPTH"
    )
