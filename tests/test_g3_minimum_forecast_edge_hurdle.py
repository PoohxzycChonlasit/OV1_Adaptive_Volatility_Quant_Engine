from __future__ import annotations

import json
import math
from decimal import Decimal
from pathlib import Path

import pytest
from scipy.integrate import quad
from scipy.stats import norm

from tools.research.ov1_g3_minimum_forecast_edge_hurdle import (
    FEE_CASE_CAP,
    FEE_CASE_FORWARD_PROXY,
    derive_hurdle_row,
    summarize_matrix,
)

D = Decimal
ROOT = Path(__file__).resolve().parents[1]
MATRIX_PATH = (
    ROOT
    / "evidence/OV1-001/OV1_G3_CAPITAL_CONSTRAINED_OPTIONS_RESEARCH_001/"
    "CAPITAL_CONSTRAINED_OPTIONS_SCENARIO_MATRIX.json"
)
CANDIDATES = (
    "ATM_LONG_STRADDLE",
    "ATM_LONG_CALL",
    "ATM_LONG_PUT",
    "OTM_LONG_CALL_5PCT",
    "OTM_LONG_PUT_5PCT",
)


def _matrix() -> dict:
    return json.loads(MATRIX_PATH.read_text(encoding="utf-8"))


def _integrated_q_intrinsic(*, kind: str, forward: float, strike: float, iv: float, years: float) -> float:
    """Direct lognormal payoff integration, independent of Black-76 closed form."""

    sigma_root_t = iv * math.sqrt(years)
    if sigma_root_t == 0:
        return max(forward - strike, 0.0) if kind == "call" else max(strike - forward, 0.0)
    cutoff = (math.log(strike / forward) + 0.5 * sigma_root_t**2) / sigma_root_t
    lower, upper = (-12.0, cutoff) if kind == "put" else (cutoff, 12.0)
    lower = max(lower, -12.0)
    upper = min(upper, 12.0)

    def integrand(z: float) -> float:
        terminal_forward = forward * math.exp(-0.5 * sigma_root_t**2 + sigma_root_t * z)
        intrinsic = (
            max(terminal_forward - strike, 0.0)
            if kind == "call"
            else max(strike - terminal_forward, 0.0)
        )
        return intrinsic * norm.pdf(z)

    result, error = quad(integrand, lower, upper, epsabs=1e-11, epsrel=1e-12)
    assert error <= 1e-6
    return result


def _representative_base_rows(matrix: dict) -> tuple[dict, dict]:
    raw = next(
        row
        for row in matrix["scenario_matrix"]
        if row["forward_usdc_per_btc"] == "50000"
        and row["annualized_iv"] == "0.10"
        and row["expiry_hours"] == 24
    )
    costs = [
        row
        for row in matrix["cost_sensitivity_matrix"]
        if row["forward_usdc_per_btc"] == "50000"
        and row["annualized_iv"] == "0.10"
        and row["expiry_hours"] == 24
        and row["fee_case"] == FEE_CASE_CAP
        and row["extra_slippage_ticks_per_leg"] == 0
    ]
    return raw, {row["candidate"]: row for row in costs}


@pytest.mark.parametrize("candidate", CANDIDATES)
def test_matrix_q_gross_payoff_matches_independent_lognormal_integration(candidate: str) -> None:
    matrix = _matrix()
    raw, _ = _representative_base_rows(matrix)
    candidate_row = raw["candidates"][candidate]
    forward = float(raw["forward_usdc_per_btc"])
    iv = float(raw["annualized_iv"])
    years = 24 / (365 * 24)
    integrated = sum(
        _integrated_q_intrinsic(
            kind=leg["option_kind"],
            forward=forward,
            strike=float(leg["strike_usdc_per_btc"]),
            iv=iv,
            years=years,
        )
        * float(leg["quantity_btc"])
        for leg in candidate_row["legs"]
    )
    matrix_q = D(candidate_row["theoretical_premium_debit_usdc"])
    assert abs(matrix_q - D(str(integrated))) <= D("0.000001")


@pytest.mark.parametrize("candidate", CANDIDATES)
@pytest.mark.parametrize("fee_case", [FEE_CASE_CAP, FEE_CASE_FORWARD_PROXY])
def test_entry_debit_and_hurdle_are_independently_reconciled(candidate: str, fee_case: str) -> None:
    matrix = _matrix()
    row = next(
        item
        for item in matrix["cost_sensitivity_matrix"]
        if item["candidate"] == candidate
        and item["forward_usdc_per_btc"] == "50000"
        and item["annualized_iv"] == "0.10"
        and item["expiry_hours"] == 24
        and item["fee_case"] == fee_case
        and item["extra_slippage_ticks_per_leg"] == 1
    )
    prices = [D(value) for value in row["execution_prices_usdc_per_btc"]]
    quantity_btc = D("0.01")
    premium = sum((price * quantity_btc for price in prices), D("0"))
    if fee_case == FEE_CASE_CAP:
        fee = sum((price * quantity_btc * D("0.125") for price in prices), D("0"))
    else:
        forward = D("50000")
        fee = sum(
            (quantity_btc * min(forward * D("0.0003"), price * D("0.125")) for price in prices),
            D("0"),
        )

    assert D(row["combined_premium_debit_usdc"]) == premium
    assert D(row["combined_entry_fee_usdc"]) == fee
    assert D(row["maximum_paid_loss_usdc"]) == premium + fee
    derived = derive_hurdle_row(row)
    assert derived["stressed_entry_debit_usdc"] == premium + fee
    assert derived["q_expected_net_pnl_usdc"] == (
        derived["q_expected_gross_payoff_usdc"] - premium - fee
    )
    assert derived["minimum_p_gross_payoff_break_even_usdc"] == premium + fee
    assert derived["p_over_q_hurdle_usdc"] == premium + fee - derived[
        "q_expected_gross_payoff_usdc"
    ]
    assert derived["p_over_q_hurdle_pct_of_q_gross"] == (
        derived["p_over_q_hurdle_usdc"]
        / derived["q_expected_gross_payoff_usdc"]
        * D("100")
    )
    assert derived["shared_risk_load_usdc"] == premium + fee + D("0.50")


def test_full_matrix_hurdles_preserve_prior_affordability_and_are_negative_under_q() -> None:
    matrix = _matrix()
    summary = summarize_matrix(matrix)
    assert summary["scenario_count"] == 84
    assert summary["candidate_count"] == 5
    assert summary["sensitivity_row_count"] == 2520
    assert summary["all_candidate_primary_q_net_negative"] is True
    assert summary["all_cost_sensitivity_q_net_negative"] is True
    assert {
        row["candidate"]: row["existing_affordable_scenarios"]
        for row in summary["primary_summaries"]
    } == {
        "ATM_LONG_STRADDLE": 25,
        "ATM_LONG_CALL": 43,
        "ATM_LONG_PUT": 43,
        "OTM_LONG_CALL_5PCT": 84,
        "OTM_LONG_PUT_5PCT": 84,
    }
    for summary_row in summary["primary_summaries"]:
        assert summary_row["q_net_negative_scenarios"] == 84
        assert summary_row["p_over_q_hurdle_usdc"]["min"] > 0
        assert summary_row["p_over_q_hurdle_pct"]["min"] > 0
    assert len(summary["fee_slippage_sensitivities"]) == 30
    for candidate in CANDIDATES:
        cap_hurdles = [
            row["median_p_over_q_hurdle_usdc"]
            for row in summary["fee_slippage_sensitivities"]
            if row["candidate"] == candidate and row["fee_case"] == FEE_CASE_CAP
        ]
        assert cap_hurdles[0] < cap_hurdles[1] < cap_hurdles[2]


def test_zero_q_gross_payoff_has_undefined_percentage_without_division_error() -> None:
    matrix = _matrix()
    _, rows = _representative_base_rows(matrix)
    synthetic = dict(rows["ATM_LONG_CALL"])
    synthetic["theoretical_premium_debit_usdc"] = "0"
    derived = derive_hurdle_row(synthetic)
    assert derived["p_over_q_hurdle_usdc"] == derived["stressed_entry_debit_usdc"]
    assert derived["p_over_q_hurdle_pct_of_q_gross"] is None
