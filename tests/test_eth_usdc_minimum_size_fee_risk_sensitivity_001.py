from __future__ import annotations

from decimal import Decimal
from pathlib import Path

from tools.ov1_eth_usdc_minimum_size_fee_risk_sensitivity_001 import build_report_data

ROOT = Path(__file__).resolve().parents[1]
RESULT = build_report_data(ROOT)


def _entry(scenario_id: str) -> dict[str, object]:
    return next(row for row in RESULT["entry_scenarios"] if row["scenario_id"] == scenario_id)


def _expiry(scenario_id: str, terminal: str) -> dict[str, object]:
    return next(
        row
        for row in RESULT["expiry_sensitivities"]
        if row["scenario_id"] == scenario_id and row["terminal_underlying_usdc_per_eth"] == terminal
    )


def _exit(scenario_id: str, impact_ticks: int) -> dict[str, object]:
    return next(
        row
        for row in RESULT["exit_cost_sensitivities"]
        if row["scenario_id"] == scenario_id
        and row["extra_market_impact_ticks_below_bid"] == impact_ticks
    )


def test_exact_call_units_ticks_and_minimum_quantity_are_bound_to_source() -> None:
    status = RESULT["contract_and_fee_status"]

    assert status["exact_call_contract_multiplier_eth_per_contract"] == "1.0"
    assert status["exact_call_minimum_quantity_eth"] == "0.1"
    assert status["minimum_quantity_contracts"] == "0.1"
    assert status["exact_call_tick_usdc_per_eth"] == "0.2"
    assert status["exact_call_tick_steps"] == [
        {"above_price_usdc_per_eth": "50.0", "tick_usdc_per_eth": "1.0"}
    ]
    assert status["quote_and_settlement_currency"] == "USDC"
    assert (
        RESULT["hashes"]["source_exact_call_raw_sha256"]
        == RESULT["hashes"]["source_manifest_expected_hash"]
    )


def test_fee_cap_and_existing_one_tick_risk_reserve_are_reproduced() -> None:
    single = _entry("CALL_40")
    assert single["displayed_ask_debit_usdc"] == "4.0"
    assert single["adverse_entry_execution_cost_usdc"] == "0.02"
    assert single["published_standard_taker_entry_fee_scenario_usdc"] == "0.072600"
    assert single["entry_cash_debit_and_otm_maximum_loss_usdc"] == "4.092600"
    assert single["separate_risk_reserve_usdc_not_cash_debit"] == "0.02"
    assert single["aggregate_risk_load_usdc"] == "4.112600"
    assert single["cash_after_entry_usdc"] == "95.907400"

    straddle = _entry("STRADDLE_C20_P20")
    assert straddle["entry_cash_debit_and_otm_maximum_loss_usdc"] == "4.185200"
    assert straddle["separate_risk_reserve_usdc_not_cash_debit"] == "0.04"
    assert straddle["aggregate_risk_load_usdc"] == "4.225200"
    assert straddle["scenario_feasible_under_modeled_costs"] is True
    assert _entry("STRADDLE_C20_P40")["scenario_feasible_under_modeled_costs"] is False


def test_frozen_grid_and_thresholds_do_not_claim_current_affordability() -> None:
    assert RESULT["scenario_screen"] == {
        "entry_cases": 15,
        "cases_within_5_usdc_risk_cap_under_modeled_costs": 12,
        "cases_exceeding_5_usdc_risk_cap_under_modeled_costs": 3,
        "all_results_are_synthetic_estimates": True,
        "no_market_or_profitability_inference": True,
    }
    thresholds = RESULT["thresholds"]
    assert thresholds["single_leg_max_ask_usdc_per_eth_under_reported_standard_costs"] == "48.8"
    assert thresholds["single_leg_next_valid_tick_that_fails_usdc_per_eth"] == "49.0"
    assert (
        thresholds["equal_premium_straddle_max_ask_per_leg_usdc_under_reported_standard_costs"]
        == "23.8"
    )
    assert thresholds["equal_premium_straddle_combined_ask_usdc_per_eth"] == "47.6"
    assert (
        thresholds["equal_premium_straddle_next_valid_tick_per_leg_that_fails_usdc_per_eth"]
        == "24.0"
    )


def test_terminal_payoffs_and_delivery_fee_sensitivities_are_separate() -> None:
    call_otm = _expiry("CALL_5", "1920")
    call_itm = _expiry("CALL_5", "2920")
    put_itm = _expiry("PUT_5", "1920")
    straddle_atm = _expiry("STRADDLE_C20_P20", "2420")
    assert call_otm["gross_intrinsic_settlement_sensitivity_usdc"] == "0.0"
    assert call_itm["gross_intrinsic_settlement_sensitivity_usdc"] == "50.0"
    assert call_itm["delivery_fee_zero_if_daily_exemption_usdc"] == "0"
    assert call_itm["delivery_fee_if_reported_row_applies_usdc"] == "0.043800"
    assert put_itm["gross_intrinsic_settlement_sensitivity_usdc"] == "50.0"
    assert put_itm["delivery_fee_if_reported_row_applies_usdc"] == "0.028800"
    assert straddle_atm["gross_intrinsic_settlement_sensitivity_usdc"] == "0.0"
    assert straddle_atm["cash_after_expiry_if_exemption_applies_usdc"] == "95.814800"


def test_exit_spread_is_not_charged_twice_and_fee_is_deducted_from_proceeds() -> None:
    no_extra_impact = _exit("CALL_5", 0)
    two_extra_ticks = _exit("CALL_5", 2)
    first_leg = no_extra_impact["legs"][0]
    assert first_leg["synthetic_exit_displayed_bid_usdc_per_eth"] == "4.8"
    assert first_leg["gross_exit_proceeds_usdc"] == "0.48"
    assert first_leg["exit_taker_fee_deducted_from_proceeds_usdc"] == "0.060000"
    assert no_extra_impact["net_exit_proceeds_usdc"] == "0.420000"
    assert no_extra_impact["synthetic_round_trip_pnl_usdc"] == "-0.165000"
    assert two_extra_ticks["net_exit_proceeds_usdc"] == "0.385000"
    assert two_extra_ticks["synthetic_round_trip_pnl_usdc"] == "-0.200000"
    assert "no separate spread deduction" in no_extra_impact["spread_treatment"]


def test_unknown_cost_bounds_force_zero_final_quantity() -> None:
    assert RESULT["final_decision"] == "COST_BOUND_INSUFFICIENT"
    assert RESULT["final_decision_quantity_eth"] == "0"
    assert RESULT["final_decision_quantity_contracts"] == "0"
    status = RESULT["contract_and_fee_status"]
    assert status["account_effective_fees"] == "UNKNOWN"
    assert status["daily_eth_delivery_fee_applicability"] == "UNKNOWN"
    assert status["matching_put_instrument_metadata"].startswith("UNKNOWN")
    assert RESULT["invariants"]["network_http_requests"] == 0
    assert RESULT["invariants"]["websocket_sessions"] == 0


def test_cash_reconciliation_is_exact_for_each_expiry_scenario() -> None:
    initial = Decimal(RESULT["invariants"]["initial_cash_usdc"])
    for row in RESULT["expiry_sensitivities"]:
        gross = Decimal(row["gross_intrinsic_settlement_sensitivity_usdc"])
        delivery = Decimal(row["delivery_fee_if_reported_row_applies_usdc"])
        cash = Decimal(row["cash_after_expiry_if_reported_delivery_row_applies_usdc"])
        assert (
            cash
            == initial
            - Decimal(_entry(row["scenario_id"])["entry_cash_debit_and_otm_maximum_loss_usdc"])
            + gross
            - delivery
        )
        assert Decimal(row["net_pnl_if_reported_delivery_row_applies_usdc"]) == cash - initial
