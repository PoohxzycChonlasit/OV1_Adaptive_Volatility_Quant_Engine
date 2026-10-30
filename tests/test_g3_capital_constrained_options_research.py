from __future__ import annotations

import json
import math
from decimal import Decimal

import pytest
from scipy.integrate import quad
from scipy.stats import norm

from tools.research.ov1_g3_capital_constrained_options_research import (
    ANNUALIZED_IV_SCENARIOS,
    CONTRACT_MULTIPLIER_BTC,
    EXTRA_SLIPPAGE_TICKS_PER_LEG,
    FEE_CASE_CAP,
    FEE_CASE_FORWARD_PROXY,
    FORWARD_SCENARIOS_USDC_PER_BTC,
    ILLUSTRATIVE_RESERVE_USDC,
    MINIMUM_QUANTITY_CONTRACTS,
    NAV_USDC,
    OPTIONS_PREMIUM_FEE_CAP,
    RISK_BUDGET_USDC,
    RISK_FRACTION,
    add_adverse_ticks,
    black76_price,
    evaluate_candidate_cost,
    expiry_years,
    fee_for_leg,
    maximum_affordable_iv,
    price_candidate,
    report,
    risk_neutral_probability_itm,
    round_option_price_up_to_tick,
)

D = Decimal


def _quadrature_price(
    *, option_kind: str, forward: float, strike: float, iv: float, time_years: float
) -> float:
    """Independent risk-neutral payoff integration; does not use d1/d2 or a normal CDF."""

    sigma_root_t = iv * math.sqrt(time_years)

    def payoff_density(z: float) -> float:
        terminal_forward = forward * math.exp(-0.5 * sigma_root_t**2 + sigma_root_t * z)
        intrinsic = (
            max(terminal_forward - strike, 0.0)
            if option_kind == "call"
            else max(strike - terminal_forward, 0.0)
        )
        return intrinsic * norm.pdf(z)

    value, error = quad(payoff_density, -12.0, 12.0, epsabs=1e-9, epsrel=1e-11)
    assert error <= 1e-6
    return value


@pytest.mark.parametrize(
    ("kind", "forward", "strike", "iv", "hours"),
    [
        ("call", "50000", "50000", "0.05", 24),
        ("put", "80000", "80000", "0.20", 32),
        ("call", "100000", "105000", "0.30", 48),
        ("put", "120000", "114000", "0.40", 24),
        ("call", "120000", "126000", "0.60", 48),
    ],
)
def test_black76_closed_form_matches_independent_terminal_payoff_quadrature(
    kind: str, forward: str, strike: str, iv: str, hours: int
) -> None:
    model_value = black76_price(
        option_kind=kind,  # type: ignore[arg-type]
        forward=D(forward),
        strike=D(strike),
        annualized_iv=D(iv),
        time_years=expiry_years(hours),
    )
    quadrature_value = _quadrature_price(
        option_kind=kind,
        forward=float(forward),
        strike=float(strike),
        iv=float(iv),
        time_years=float(expiry_years(hours)),
    )

    assert float(model_value) == pytest.approx(quadrature_value, abs=0.01)


def test_black76_put_call_parity_and_atm_straddle_symmetry() -> None:
    forward, strike, iv, time_years = D("100000"), D("105000"), D("0.30"), expiry_years(32)
    call = black76_price(
        option_kind="call",
        forward=forward,
        strike=strike,
        annualized_iv=iv,
        time_years=time_years,
    )
    put = black76_price(
        option_kind="put",
        forward=forward,
        strike=strike,
        annualized_iv=iv,
        time_years=time_years,
    )
    assert call - put == pytest.approx(forward - strike, abs=D("0.000001"))

    atm_call = black76_price(
        option_kind="call",
        forward=forward,
        strike=forward,
        annualized_iv=iv,
        time_years=time_years,
    )
    atm_put = black76_price(
        option_kind="put",
        forward=forward,
        strike=forward,
        annualized_iv=iv,
        time_years=time_years,
    )
    assert atm_call == pytest.approx(atm_put, abs=D("0.000001"))
    assert atm_call + atm_put == 2 * atm_call


def test_deep_otm_tail_price_remains_positive_and_small() -> None:
    call = black76_price(
        option_kind="call",
        forward=D("50000"),
        strike=D("52500"),
        annualized_iv=D("0.05"),
        time_years=expiry_years(24),
    )
    probability = risk_neutral_probability_itm(
        option_kind="call",
        forward=D("50000"),
        strike=D("52500"),
        annualized_iv=D("0.05"),
        time_years=expiry_years(24),
    )
    assert call > 0
    assert call < D("1")
    assert probability >= 0
    assert probability < D("0.000001")


def test_black76_zero_volatility_is_discounted_intrinsic_value() -> None:
    assert black76_price(
        option_kind="call",
        forward=D("110"),
        strike=D("100"),
        annualized_iv=D("0"),
        time_years=expiry_years(24),
    ) == D("10.0")
    assert black76_price(
        option_kind="put",
        forward=D("110"),
        strike=D("100"),
        annualized_iv=D("0"),
        time_years=expiry_years(24),
    ) == D("0.0")


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("999.99", "1000"),
        ("1000", "1000"),
        ("1000.01", "1020"),
        ("1019.99", "1020"),
        ("1020.01", "1040"),
    ],
)
def test_tick_rounding_uses_the_two_published_bands(value: str, expected: str) -> None:
    assert round_option_price_up_to_tick(D(value)) == D(expected)


def test_adverse_ticks_cross_the_1000_boundary_on_the_valid_tick_ladder() -> None:
    assert add_adverse_ticks(D("995"), 1) == D("1000")
    assert add_adverse_ticks(D("995"), 2) == D("1020")


def test_fee_cases_use_standard_rate_and_cap_with_decimal_arithmetic() -> None:
    cap_fee, cap_basis = fee_for_leg(
        execution_price_usdc_per_btc=D("200"),
        quantity_contracts=D("0.01"),
        fee_case=FEE_CASE_CAP,
        scenario_forward_usdc_per_btc=D("50000"),
    )
    proxy_fee, proxy_basis = fee_for_leg(
        execution_price_usdc_per_btc=D("200"),
        quantity_contracts=D("0.01"),
        fee_case=FEE_CASE_FORWARD_PROXY,
        scenario_forward_usdc_per_btc=D("50000"),
    )
    assert cap_fee == D("0.25000")
    assert proxy_fee == D("0.1500")
    assert cap_fee == D("0.01") * D("0.125") * D("200")
    assert OPTIONS_PREMIUM_FEE_CAP == D("0.125")
    assert "CAP_ONLY" in cap_basis
    assert "FORWARD_PROXY" in proxy_basis


def test_minimum_quantity_multiplier_shared_reserve_and_total_risk_ledger() -> None:
    priced = price_candidate(
        candidate="ATM_LONG_STRADDLE",
        forward=D("50000"),
        annualized_iv=D("0.05"),
        expiry_hours=24,
    )
    result = evaluate_candidate_cost(
        candidate="ATM_LONG_STRADDLE",
        priced_legs=priced,
        forward=D("50000"),
        annualized_iv=D("0.05"),
        expiry_hours=24,
    )
    assert len(result.legs) == 2
    assert MINIMUM_QUANTITY_CONTRACTS == D("0.01")
    assert CONTRACT_MULTIPLIER_BTC == D("1")
    assert all(leg.quantity_btc == D("0.01") for leg in result.legs)
    assert result.combined_entry_fee_usdc == sum(
        (leg.entry_fee_usdc for leg in result.legs), D("0")
    )
    assert result.maximum_paid_loss_usdc == (
        result.combined_premium_debit_usdc + result.combined_entry_fee_usdc
    )
    assert result.risk_load_usdc == result.maximum_paid_loss_usdc + D("0.50")
    assert result.risk_budget_usdc == D("5.00")
    assert result.cash_required_including_reserve_usdc == result.risk_load_usdc
    assert result.cash_after_entry_usdc == D("100") - result.maximum_paid_loss_usdc


def test_scenario_quantity_is_fixed_to_minimum_and_rejects_upsize_or_fractional_underflow() -> None:
    priced = price_candidate(
        candidate="ATM_LONG_CALL",
        forward=D("50000"),
        annualized_iv=D("0.10"),
        expiry_hours=24,
    )
    for bad_quantity in (D("0.005"), D("0.02")):
        with pytest.raises(ValueError, match="fixed at the documented 0.01"):
            evaluate_candidate_cost(
                candidate="ATM_LONG_CALL",
                priced_legs=priced,
                forward=D("50000"),
                annualized_iv=D("0.10"),
                expiry_hours=24,
                quantity_contracts=bad_quantity,
            )


@pytest.mark.parametrize("bad_value", [D("NaN"), D("Infinity"), 50000.0])
def test_invalid_and_nonfinite_pricing_inputs_fail_closed(bad_value: object) -> None:
    with pytest.raises((TypeError, ValueError)):
        black76_price(
            option_kind="call",
            forward=bad_value,  # type: ignore[arg-type]
            strike=D("50000"),
            annualized_iv=D("0.2"),
            time_years=expiry_years(24),
        )


def test_negative_volatility_and_invalid_option_side_are_rejected() -> None:
    with pytest.raises(ValueError, match="nonnegative"):
        black76_price(
            option_kind="call",
            forward=D("100"),
            strike=D("100"),
            annualized_iv=D("-0.1"),
            time_years=expiry_years(24),
        )
    with pytest.raises(ValueError, match="option_kind"):
        black76_price(
            option_kind="straddle",  # type: ignore[arg-type]
            forward=D("100"),
            strike=D("100"),
            annualized_iv=D("0.1"),
            time_years=expiry_years(24),
        )


def test_fixed_otm_moneyness_and_q_probability_are_not_strategy_signals() -> None:
    forward, iv, hours = D("100000"), D("0.10"), 24
    call = price_candidate(
        candidate="OTM_LONG_CALL_5PCT",
        forward=forward,
        annualized_iv=iv,
        expiry_hours=hours,
    )[0]
    put = price_candidate(
        candidate="OTM_LONG_PUT_5PCT",
        forward=forward,
        annualized_iv=iv,
        expiry_hours=hours,
    )[0]
    assert call.strike_usdc_per_btc == D("105000.00")
    assert put.strike_usdc_per_btc == D("95000.00")
    assert call.risk_neutral_probability_itm < D("0.01")
    assert put.risk_neutral_probability_itm < D("0.01")
    call_cost = evaluate_candidate_cost(
        candidate="OTM_LONG_CALL_5PCT",
        priced_legs=(call,),
        forward=forward,
        annualized_iv=iv,
        expiry_hours=hours,
    )
    assert call_cost.conservative_cost_feasible
    assert call_cost.risk_neutral_probability_net_positive_after_entry < D("0.01")


def test_maximum_affordable_iv_obeys_forward_expiry_slippage_and_cap_sensitivity() -> None:
    short_low_forward = maximum_affordable_iv(
        candidate="ATM_LONG_STRADDLE",
        forward=D("50000"),
        expiry_hours=24,
    )
    long_high_forward = maximum_affordable_iv(
        candidate="ATM_LONG_STRADDLE",
        forward=D("120000"),
        expiry_hours=48,
    )
    low_slippage = maximum_affordable_iv(
        candidate="ATM_LONG_STRADDLE",
        forward=D("80000"),
        expiry_hours=32,
        extra_slippage_ticks_per_leg=0,
    )
    high_slippage = maximum_affordable_iv(
        candidate="ATM_LONG_STRADDLE",
        forward=D("80000"),
        expiry_hours=32,
        extra_slippage_ticks_per_leg=5,
    )
    assert short_low_forward is not None and long_high_forward is not None
    assert short_low_forward > long_high_forward
    assert low_slippage is not None and high_slippage is not None
    assert low_slippage > high_slippage


def test_maximum_affordable_iv_threshold_is_a_tick_rounded_risk_boundary() -> None:
    threshold = maximum_affordable_iv(
        candidate="ATM_LONG_STRADDLE",
        forward=D("80000"),
        expiry_hours=32,
    )
    assert threshold is not None
    at_boundary = price_candidate(
        candidate="ATM_LONG_STRADDLE",
        forward=D("80000"),
        annualized_iv=threshold,
        expiry_hours=32,
    )
    boundary_result = evaluate_candidate_cost(
        candidate="ATM_LONG_STRADDLE",
        priced_legs=at_boundary,
        forward=D("80000"),
        annualized_iv=threshold,
        expiry_hours=32,
    )
    just_above = threshold + D("0.00001")
    above_boundary = evaluate_candidate_cost(
        candidate="ATM_LONG_STRADDLE",
        priced_legs=price_candidate(
            candidate="ATM_LONG_STRADDLE",
            forward=D("80000"),
            annualized_iv=just_above,
            expiry_hours=32,
        ),
        forward=D("80000"),
        annualized_iv=just_above,
        expiry_hours=32,
    )
    assert boundary_result.conservative_cost_feasible
    assert boundary_result.risk_load_usdc == D("5.00000")
    assert not above_boundary.conservative_cost_feasible


def test_predeclared_scenario_matrix_is_complete_and_never_claims_market_feasibility() -> None:
    result = report()
    assert len(result["scenario_matrix"]) == 4 * 7 * 3
    assert len(result["cost_sensitivity_matrix"]) == 5 * 4 * 7 * 3 * 2 * 3
    assert len(result["maximum_affordable_iv_thresholds"]) == 5 * 4 * 3 * 2 * 3
    assert set(result["assumptions"]["forward_scenarios_usdc_per_btc"]) == {
        "50000",
        "80000",
        "100000",
        "120000",
    }
    assert set(result["assumptions"]["annualized_iv_scenarios"]) == {
        "0.05",
        "0.08",
        "0.10",
        "0.20",
        "0.30",
        "0.40",
        "0.60",
    }
    assert set(result["assumptions"]["expiry_hours_scenarios"]) == {24, 32, 48}
    assert set(result["assumptions"]["additional_slippage_ticks_per_leg"]) == {0, 1, 5}
    assert result["assumptions"]["actual_usdc_nav"] is None
    assert result["safety"]["market_data_acquired"] is False
    assert result["safety"]["protected_m033_oos_accessed"] is False
    assert result["source_state_preserved"]["M04_v1"] == (
        "CLOSED_ORIGIN_MISSED_DATA_BLOCKED_UNCHANGED"
    )
    assert result["decision"]["primary_recommendation"] == "PARK_BOTH_PENDING_MARKET_EVIDENCE"
    assert result["candidate_summary"]["OTM_LONG_CALL_5PCT"][
        "theoretical_screen_classification"
    ] == "CONDITIONALLY_FEASIBLE"
    assert result["candidate_summary"]["ATM_LONG_STRADDLE"][
        "observed_economic_classification"
    ] == "INSUFFICIENT_EVIDENCE"
    assert result["next_product_experiment"]["status"].startswith("NOT_STARTED")
    assert json.loads(json.dumps(result)) == result
    assert NAV_USDC == D("100")
    assert RISK_BUDGET_USDC == D("5.00")
    assert RISK_FRACTION == D("0.05")
    assert ILLUSTRATIVE_RESERVE_USDC == D("0.50")
    assert ANNUALIZED_IV_SCENARIOS[-1] == D("0.60")
    assert FORWARD_SCENARIOS_USDC_PER_BTC[0] == D("50000")
    assert EXTRA_SLIPPAGE_TICKS_PER_LEG == (0, 1, 5)


def test_high_cost_straddle_scenario_is_rejected_but_single_leg_comparison_is_present() -> None:
    report_value = report()
    row = next(
        item
        for item in report_value["scenario_matrix"]
        if item["forward_usdc_per_btc"] == "120000"
        and item["annualized_iv"] == "0.60"
        and item["expiry_hours"] == 48
    )
    assert not row["candidates"]["ATM_LONG_STRADDLE"]["conservative_cost_feasible"]
    for candidate in (
        "ATM_LONG_CALL",
        "ATM_LONG_PUT",
        "OTM_LONG_CALL_5PCT",
        "OTM_LONG_PUT_5PCT",
    ):
        assert candidate in row["candidates"]
        assert row["candidates"][candidate]["payoff_breakeven_note"].startswith("Gross intrinsic")


def test_report_matrix_contains_no_quotes_and_keeps_usdc_scenario_distinct_from_usdt() -> None:
    result = report()
    assert result["assumptions"]["currency"] == "USDC_SCENARIO_ONLY_NO_USDT_CONVERSION"
    assert result["assumptions"]["actual_usdc_nav_status"] == "UNKNOWN_NOT_ACCESSED"
    assert result["assumptions"]["theoretical_price_input"] == "NO_MARKET_QUOTES_OR_OBSERVED_PRICES"
    assert result["decision"]["product_gate"] == "G3_DATA_BLOCKED; G4_NOT_AUTHORIZED"
    assert result["decision"]["alpha"] == "NOT_ESTABLISHED"
