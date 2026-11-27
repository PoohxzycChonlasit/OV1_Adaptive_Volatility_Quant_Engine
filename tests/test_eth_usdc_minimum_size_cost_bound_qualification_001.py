from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path
from typing import Any

from tools.ov1_eth_usdc_minimum_size_cost_bound_qualification_001 import (
    RESULTS_PATH,
    build_qualification_data,
    build_source_matrix,
)
from tools.ov1_eth_usdc_minimum_size_fee_risk_sensitivity_001 import build_report_data

ROOT = Path(__file__).resolve().parents[1]
D = Decimal
DATA = build_qualification_data(ROOT)
GRID = build_report_data(ROOT)


def _entry(scenario_id: str) -> dict[str, Any]:
    return next(row for row in GRID["entry_scenarios"] if row["scenario_id"] == scenario_id)


def _expiry(scenario_id: str, terminal: str) -> dict[str, Any]:
    return next(
        row
        for row in GRID["expiry_sensitivities"]
        if row["scenario_id"] == scenario_id and row["terminal_underlying_usdc_per_eth"] == terminal
    )


def test_existing_frozen_grid_is_reproduced_and_all_15_entry_debits_reconcile() -> None:
    archived = json.loads((ROOT / RESULTS_PATH).read_text(encoding="utf-8"))
    assert build_report_data(ROOT) == archived
    assert DATA["input_grid_reproduced"] is True
    assert DATA["entry_case_count"] == 15
    assert DATA["risk_screen_counts_under_frozen_cost_scenario"] == {
        "within_cap": 12,
        "over_cap": 3,
        "decision_quantity_eth": "0",
        "decision_quantity_contracts": "0",
    }

    for result in DATA["cases"]:
        entry = _entry(result["scenario_id"])
        legs = entry["legs"]
        ask = sum((D(leg["ask_debit_usdc"]) for leg in legs), D("0"))
        adverse = sum((D(leg["adverse_execution_cost_usdc"]) for leg in legs), D("0"))
        fees = sum((D(leg["entry_fee_usdc"]) for leg in legs), D("0"))
        reserve = sum((D(leg["risk_reserve_usdc"]) for leg in legs), D("0"))
        debit = ask + adverse + fees
        decomposition = result["entry_decomposition_usdc"]

        assert D(decomposition["displayed_ask_debit"]) == ask
        assert D(decomposition["one_tick_adverse_entry_cost"]) == adverse
        assert D(decomposition["published_standard_taker_fee_scenario"]) == fees
        assert D(decomposition["cash_debit_and_conditional_worst_case_loss"]) == debit
        assert D(decomposition["separate_policy_risk_reserve_not_cash_or_pnl"]) == reserve
        assert D(decomposition["aggregate_risk_load_including_existing_risk"]) == debit + reserve
        assert D(decomposition["cash_after_entry"]) == D("100") - debit
        expected_feasible = debit + reserve <= D("5") and D("100") - debit >= 0
        assert entry["scenario_feasible_under_modeled_costs"] is expected_feasible


def test_early_exit_nonfill_keeps_position_and_does_not_create_additional_loss() -> None:
    assert len(DATA["cases"]) == 15
    for result in DATA["cases"]:
        entry = result["entry_decomposition_usdc"]
        nonfill = result["early_exit_nonfill"]
        max_loss = D(entry["cash_debit_and_conditional_worst_case_loss"])
        assert nonfill["exit_fill_quantity_eth"] == "0"
        assert nonfill["exit_proceeds_usdc"] == "0"
        assert nonfill["exit_fee_usdc"] == "0"
        assert D(nonfill["cash_after_nonfill"]) == D(entry["cash_after_entry"])
        assert nonfill["position_state"].startswith("REMAINS_OPEN")
        assert D(nonfill["risk_load_remains_usdc"]) == D(
            entry["aggregate_risk_load_including_existing_risk"]
        )
        assert D(nonfill["conditional_maximum_loss_after_nonfill_usdc"]) == max_loss
        assert D(nonfill["incremental_loss_created_by_nonfill_usdc"]) == 0


def test_all_synthetic_exit_rows_reconcile_proceeds_fees_and_cash_once() -> None:
    rows = GRID["exit_cost_sensitivities"]
    assert len(rows) == 45
    for row in rows:
        entry_debit = D(_entry(row["scenario_id"])["entry_cash_debit_and_otm_maximum_loss_usdc"])
        legs = row["legs"]
        gross = sum((D(leg["gross_exit_proceeds_usdc"]) for leg in legs), D("0"))
        fees = sum(
            (D(leg["exit_taker_fee_deducted_from_proceeds_usdc"]) for leg in legs),
            D("0"),
        )
        net = gross - fees
        assert D(row["net_exit_proceeds_usdc"]) == net
        assert D(row["synthetic_round_trip_pnl_usdc"]) == net - entry_debit
        assert D(row["cash_after_synthetic_round_trip_usdc"]) == D("100") - entry_debit + net
        assert "no separate spread deduction" in row["spread_treatment"]
        for leg in legs:
            leg_gross = D(leg["gross_exit_proceeds_usdc"])
            leg_fee = D(leg["exit_taker_fee_deducted_from_proceeds_usdc"])
            assert D("0") <= leg_fee <= leg_gross
            assert D(leg["net_exit_proceeds_usdc"]) == leg_gross - leg_fee
            exit_price = D(leg["synthetic_exit_price_estimate_usdc_per_eth"])
            expected_fee = (
                min(D("0.0003") * D("2420"), D("0.125") * exit_price) * D("0.1")
                if exit_price > 0
                else D("0")
            )
            assert leg_fee == expected_fee
            assert "no quote touch or fill inferred" in row["fill_status"]


def test_decimal_fee_scenarios_reproduce_formula_without_rounding_claim() -> None:
    for entry in GRID["entry_scenarios"]:
        for leg in entry["legs"]:
            premium = D(leg["stressed_entry_fill_usdc_per_eth"])
            quantity_contracts = D(leg["quantity_contracts"])
            expected_fee = min(D("0.0003") * D("2420"), D("0.125") * premium)
            expected_fee *= quantity_contracts * D("1")
            assert D(leg["entry_fee_usdc"]) == expected_fee
    assert DATA["classification"]["minimum_fee_rounding_and_lot_counting"] == "UNKNOWN"


def test_hold_to_expiry_worthless_path_loses_entry_debit_and_releases_policy_reserve() -> None:
    for result in DATA["cases"]:
        entry = result["entry_decomposition_usdc"]
        expiry = result["worthless_expiry"]
        debit = D(entry["cash_debit_and_conditional_worst_case_loss"])
        reserve = D(entry["separate_policy_risk_reserve_not_cash_or_pnl"])
        row = _expiry(result["scenario_id"], "2420")
        assert D(row["gross_intrinsic_settlement_sensitivity_usdc"]) == 0
        assert D(row["delivery_fee_if_reported_row_applies_usdc"]) == 0
        assert D(expiry["cash_after_expiry_usdc"]) == D("100") - debit
        assert D(expiry["net_pnl_usdc"]) == -debit
        assert D(expiry["conditional_maximum_loss_usdc"]) == debit
        assert D(expiry["policy_risk_reserve_released_on_close_usdc"]) == reserve
        assert expiry["post_close_open_risk_usdc"] == "0"
        assert expiry["additional_standalone_liabilities"].startswith("UNKNOWN")


def test_itm_delivery_fee_sensitivity_is_deducted_from_proceeds_once() -> None:
    positive_rows = [
        row
        for row in GRID["expiry_sensitivities"]
        if D(row["gross_intrinsic_settlement_sensitivity_usdc"]) > 0
    ]
    assert DATA["settlement_fee_sensitivity"]["positive_intrinsic_expiry_rows"] == len(
        positive_rows
    )
    assert DATA["settlement_fee_sensitivity"][
        "rows_reconciled_as_fee_deducted_from_proceeds"
    ] == len(positive_rows)
    assert DATA["settlement_fee_sensitivity"]["double_charged_rows"] == 0
    for row in positive_rows:
        gross = D(row["gross_intrinsic_settlement_sensitivity_usdc"])
        delivery_fee = D(row["delivery_fee_if_reported_row_applies_usdc"])
        entry_debit = D(_entry(row["scenario_id"])["entry_cash_debit_and_otm_maximum_loss_usdc"])
        cash = D(row["cash_after_expiry_if_reported_delivery_row_applies_usdc"])
        assert D("0") <= delivery_fee <= gross
        assert cash == D("100") - entry_debit + gross - delivery_fee
        assert row["additional_standalone_liabilities"].startswith("UNKNOWN")
        terminal = D(row["terminal_underlying_usdc_per_eth"])
        per_leg_fees = []
        for leg in row["legs"]:
            intrinsic = D(leg["gross_intrinsic_proceeds_usdc"])
            fee = D(leg["delivery_fee_if_reported_row_applies_usdc"])
            expected_fee = min(D("0.00015") * terminal * D("0.1"), D("0.125") * intrinsic)
            assert fee == (expected_fee if intrinsic > 0 else D("0"))
            per_leg_fees.append(fee)
        assert sum(per_leg_fees, D("0")) == delivery_fee


def test_unknown_product_and_account_costs_stay_unknown_and_quantity_stays_zero() -> None:
    status = DATA["classification"]
    assert DATA["conditional_loss_proof"]["mathematical_result"] == (
        "VERIFIED_CONDITIONAL_ON_ASSUMPTIONS"
    )
    assert status["published_eth_usdc_long_loss_bound_qualified"] == "NOT_ESTABLISHED"
    assert status["account_cost_bound_unknown"] is True
    assert status["early_exit_economics_unknown"] is True
    assert status["market_affordability_unknown"] is True
    assert status["risk_accounting_defect"] == "NOT_FOUND"
    assert status["account_effective_fees"] == "UNKNOWN"
    assert status["minimum_fee_rounding_and_lot_counting"] == "UNKNOWN"
    assert status["eth_daily_delivery_fee_applicability"] == "UNKNOWN"
    assert status["standalone_settlement_liabilities"] == "UNKNOWN"
    assert status["maximum_exit_impact_and_executable_depth"] == "UNKNOWN"
    assert DATA["safety"]["network_http_requests"] == 0
    assert DATA["safety"]["websocket_sessions"] == 0
    assert DATA["safety"]["protected_data_access"] is False
    assert DATA["safety"]["alpha_evaluation"] is False


def test_existing_source_matrix_preserves_403_as_blockers_and_hashes_raw_evidence() -> None:
    matrix = build_source_matrix(ROOT)
    assert matrix["source_acquisition_this_mission"] == {
        "http_gets": 0,
        "websocket_sessions": 0,
    }
    assert matrix["prior_capture"]["attempted_public_gets"] == 4
    assert matrix["prior_capture"]["redirects"] == 0
    assert matrix["prior_capture"]["retries"] == 0
    assert matrix["prior_capture"]["fallback_used"] is False
    sources = {source["source_id"]: source for source in matrix["sources"]}
    assert sources["exact_instrument_metadata"]["evidence_level"] == (
        "VERIFIED_RAW_PUBLIC_RESPONSE"
    )
    for source_id in (
        "linear_usdc_options_page",
        "published_fees_page",
        "api_guidance_page",
    ):
        source = sources[source_id]
        assert source["evidence_level"].startswith("BLOCKED_HTTP_403")
        assert source["claims"] == []
        assert source["sha256"] == source["expected_sha256"]
    assert any(
        liability["item"] == "One-tick policy risk reserve" for liability in matrix["liabilities"]
    )
    assert any(
        liability["item"] == "Liquidation, collateral and other standalone account charges"
        and liability["state"] == "UNKNOWN_FOR_OWNER_ACCOUNT"
        for liability in matrix["liabilities"]
    )
