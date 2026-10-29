from __future__ import annotations

from decimal import Decimal

import pytest

from tools.research.ov1_g3_100_account_feasibility import (
    ILLUSTRATIVE_RESERVE,
    linear_usdc_delivery_fee_bound,
    option_entry_fee_usdc,
    position_cost,
    report,
    slippage_scenario,
)

D = Decimal


@pytest.mark.parametrize(
    ("extra_ticks", "expected_ask"),
    [(0, "395"), (1, "390"), (5, "370")],
)
def test_cap_only_scenarios_apply_one_tick_plus_extra_slippage(
    extra_ticks: int, expected_ask: str
) -> None:
    result = slippage_scenario(additional_slippage_ticks=extra_ticks)

    assert result.feasible_at_minimum_quantity
    assert result.total_adverse_ticks == extra_ticks + 1
    assert result.maximum_hypothetical_ask_usdc_per_btc == D(expected_ask)
    assert result.execution_price_at_limit_usdc_per_btc == D("400")
    assert result.total_entry_debit_usdc == D("4.50000000")
    assert result.entry_fee_usdc == D("0.50000000")
    assert result.worst_case_fully_paid_loss_usdc == D("4.50000000")
    assert result.risk_reserve_usdc == ILLUSTRATIVE_RESERVE
    assert result.total_risk_load_usdc == D("5.00000000")
    assert result.cash_after_entry_usdc == D("95.50000000")


@pytest.mark.parametrize(
    ("extra_ticks", "expected_ask"),
    [(0, "435"), (1, "430"), (5, "410")],
)
def test_zero_reserve_cap_bound_is_tick_floored_and_risk_capped(
    extra_ticks: int, expected_ask: str
) -> None:
    result = slippage_scenario(
        additional_slippage_ticks=extra_ticks, risk_reserve_usdc=D("0")
    )

    assert result.maximum_hypothetical_ask_usdc_per_btc == D(expected_ask)
    assert result.execution_price_at_limit_usdc_per_btc == D("440")
    assert result.total_entry_debit_usdc == D("4.95000000")
    assert result.total_risk_load_usdc == D("4.95000000")


def test_exact_index_fee_is_rate_limited_before_premium_cap() -> None:
    fee, basis = option_entry_fee_usdc(
        quantity_contracts=D("0.01"),
        premium_usdc_per_btc=D("400"),
        index_usdc_per_btc=D("100000"),
    )

    assert fee == D("0.30000000")
    assert basis == "STANDARD_RATE_AND_PREMIUM_CAP"


def test_otm_worst_case_is_paid_debit_and_excludes_delivery_fee() -> None:
    costs = position_cost(
        hypothetical_ask_usdc_per_btc=D("395"),
        adverse_ticks=1,
        risk_reserve_usdc=ILLUSTRATIVE_RESERVE,
    )

    assert costs.worst_case_fully_paid_loss_usdc == D("4.50000000")
    assert costs.total_risk_load_usdc == D("5.00000000")
    assert costs.risk_feasible
    assert costs.cash_feasible
    assert costs.fee_basis == "CONSERVATIVE_PREMIUM_CAP_UPPER_BOUND_INDEX_UNKNOWN"


def test_delivery_fee_formula_is_capped_and_zero_for_otm() -> None:
    assert linear_usdc_delivery_fee_bound(
        quantity_contracts=D("0.01"),
        index_usdc_per_btc=D("100000"),
        intrinsic_value_usdc_per_btc=D("0"),
    ) == D("0E-8")
    assert linear_usdc_delivery_fee_bound(
        quantity_contracts=D("0.01"),
        index_usdc_per_btc=D("100000"),
        intrinsic_value_usdc_per_btc=D("100"),
    ) == D("0.12500")
    assert linear_usdc_delivery_fee_bound(
        quantity_contracts=D("0.01"),
        index_usdc_per_btc=D("100000"),
        intrinsic_value_usdc_per_btc=D("1000"),
    ) == D("0.15000")


def test_fee_model_rejects_float_inputs() -> None:
    with pytest.raises(TypeError, match="finite Decimal"):
        option_entry_fee_usdc(
            quantity_contracts=D("0.01"),
            premium_usdc_per_btc=400.0,  # type: ignore[arg-type]
        )


def test_nonpositive_and_nonfinite_inputs_fail_closed() -> None:
    with pytest.raises(ValueError, match="positive"):
        slippage_scenario(additional_slippage_ticks=0, quantity_contracts=D("0"))
    with pytest.raises(TypeError, match="finite Decimal"):
        position_cost(
            hypothetical_ask_usdc_per_btc=D("NaN"),
            adverse_ticks=1,
            risk_reserve_usdc=D("0.50"),
        )


def test_report_never_converts_usdt_to_usdc() -> None:
    result = report()

    assert result["currency_gate"]["conversion"] == "NONE"
    assert "NO_TRADE_CURRENCY_MISMATCH" in result["currency_gate"][
        "100_USDT_for_USDC_instrument"
    ]
    assert result["conclusions"]["observed_market_feasible"] == (
        "UNKNOWN_NOT_ASSESSED_NO_QUOTES_OR_DEPTH"
    )
