"""Portable regression tests for the pinned offline Bybit payoff module."""
from __future__ import annotations

import hashlib
from decimal import Decimal
from pathlib import Path

import pytest

from ov1.settlement import payoff_accounting_v2 as payoff

D = Decimal
PINNED_SHA256 = "60e3fa1e9cad8bb242c505bd2399ed34dc6dc601ddd306bad44eb10037f37d4b"


def _candidate(terminals: list[str], *, daily: bool = False):
    return payoff.candidate_payoff_from_terminal_prices(
        [D(value) for value in terminals],
        D("100"), D("100"), D("0.01"), D("2.00"), D("0.10"), D("100"), daily,
    )


def test_portable_module_matches_pinned_source_identity() -> None:
    path = Path(payoff.__file__).resolve()
    assert path.name == "payoff_accounting_v2.py"
    assert hashlib.sha256(path.read_bytes()).hexdigest() == PINNED_SHA256


def test_non_daily_delivery_fee_is_conditional_on_terminal_intrinsic() -> None:
    result = _candidate(["99", "100.01", "120"])
    assert [outcome.settlement_fee for outcome in result.outcomes] == [
        D("0"), D("0.000012500"), D("0.000180000"),
    ]
    assert [outcome.net_payoff for outcome in result.outcomes] == [
        D("-0.021300"), D("-0.021212500"), D("0.178520000"),
    ]
    assert result.expected_net_payoff == D("0.04533583333333333333333333333")


def test_daily_option_delivery_fee_is_exempt_for_every_outcome() -> None:
    result = _candidate(["99", "100.01", "120"], daily=True)
    assert [outcome.settlement_fee for outcome in result.outcomes] == [D("0"), D("0"), D("0")]
    assert result.expected_settlement_fee == D("0")


def test_entry_debit_reserve_and_worst_case_loss_are_distinct() -> None:
    result = _candidate(["99", "120"])
    assert result.modeled_execution_price == D("2.10")
    assert result.entry_premium_debit == D("0.02100")
    assert result.entry_fee == D("0.000300")
    assert result.entry_debit == D("0.021300")
    assert result.uncertainty_reserve == D("0.0010")
    assert result.worst_case_economic_loss == D("0.021300")
    assert result.risk_gate_required == D("0.022300")
    assert result.risk_budget == D("5.00")
    assert result.risk_approved


def test_otm_terminal_has_zero_delivery_fee_and_paid_premium_loss() -> None:
    outcome = _candidate(["100"]).outcomes[0]
    assert outcome.gross_settlement_payoff == D("0")
    assert outcome.settlement_fee == D("0")
    assert outcome.net_payoff == D("-0.021300")
    assert outcome.conservative_payoff_after_reserve == D("-0.022300")


def test_off_tick_ask_fails_closed() -> None:
    with pytest.raises(ValueError, match="tick"):
        payoff.candidate_payoff_from_terminal_prices(
            [D("99")], D("100"), D("100"), D("0.01"), D("2.01"), D("0.10"), D("100"), False,
        )


def test_daily_classification_must_be_explicit_boolean() -> None:
    with pytest.raises(TypeError, match="explicit"):
        payoff.candidate_payoff_from_terminal_prices(
            [D("99")], D("100"), D("100"), D("0.01"), D("2.00"), D("0.10"), D("100"), None,
        )


def test_bootstrap_uses_outcome_level_net_payoffs_and_is_deterministic() -> None:
    outcomes = _candidate(["99", "100.01", "120"]).bootstrap_inputs
    assert outcomes == (D("-0.0213"), D("-0.021212500"), D("0.178520000"))
    assert payoff.circular_block_bootstrap_means(outcomes, 500, 3401, 2) == (
        payoff.circular_block_bootstrap_means(outcomes, 500, 3401, 2)
    )
