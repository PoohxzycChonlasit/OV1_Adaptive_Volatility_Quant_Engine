from __future__ import annotations

import unittest
from datetime import UTC, datetime, timedelta
from math import exp
from pathlib import Path
from tempfile import TemporaryDirectory

from ov1.quant.contracts import causal_identity
from ov1.quant.forecasting.physical import estimate_physical_distribution
from ov1.quant.valuation.payoff import (
    OptionLeg,
    TerminalPortfolio,
    option_payoff,
    straddle_payoff,
    strangle_payoff,
    summarize_terminal_payoff_under_physical,
    terminal_payoff,
)
from tests.quant_fixtures import verified_index_replay


class PayoffTests(unittest.TestCase):
    def test_single_leg_and_common_multi_leg_intrinsic_payoffs(self) -> None:
        self.assertEqual(option_payoff("call", 120, 100), 20)
        self.assertEqual(option_payoff("put", 80, 100), 20)
        self.assertEqual(straddle_payoff(120, 100), 20)
        self.assertEqual(straddle_payoff(80, 100), 20)
        self.assertEqual(straddle_payoff(100, 100), 0)
        with self.assertRaises(ValueError):
            strangle_payoff(100, 110, 90)

    def test_signed_quantity_multiplier_and_terminal_cash_are_explicit(self) -> None:
        expiry = datetime(2026, 1, 1, tzinfo=UTC)
        portfolio = TerminalPortfolio(
            legs=(
                OptionLeg("call", 100, 2, 0.1, expiry),
                OptionLeg("put", 90, -1, 0.1, expiry),
            ),
            expiry_utc=expiry,
            terminal_cash_adjustment_usdc=3.0,
        )
        self.assertAlmostEqual(terminal_payoff(portfolio, 120), 7.0)

    def test_p_physical_payoff_summary_is_theoretical_and_typed(self) -> None:
        start = datetime(2026, 9, 27, 13, 0, tzinfo=UTC)
        observations = (
            (start, 100.0, "continuity-001", "ws-payoff"),
            (start + timedelta(hours=1), 100.0 * exp(-0.1), "continuity-001", "ws-payoff"),
            (start + timedelta(hours=2), 100.0 * exp(-0.1), "continuity-001", "ws-payoff"),
            (start + timedelta(hours=3), 100.0, "continuity-001", "ws-payoff"),
        )
        with TemporaryDirectory(prefix="ov1-payoff-pstar-") as temporary:
            replay, view = verified_index_replay(
                Path(temporary), "fixture-payoff-pstar", observations
            )
            p_result = estimate_physical_distribution(replay, view, horizon_seconds=3600)
        self.assertIsNotNone(p_result.distribution)
        assert p_result.distribution is not None
        p_distribution = p_result.distribution
        cutoff = causal_identity(view).observed_cutoff_utc
        expiry = cutoff + timedelta(hours=1)
        portfolio = TerminalPortfolio(
            legs=(OptionLeg("call", 100, 1, 1.0, expiry),),
            expiry_utc=expiry,
            terminal_cash_adjustment_usdc=0.0,
        )
        summary = summarize_terminal_payoff_under_physical(portfolio, p_distribution)
        self.assertAlmostEqual(summary.expected_terminal_payoff_usdc, 100 * (exp(0.1) - 1) / 3)
        self.assertFalse(summary.execution_validated)
        self.assertEqual(summary.result_label, "THEORETICAL_TERMINAL_PAYOFF")
        self.assertEqual(summary.data_identity, p_distribution.data_identity)
        with self.assertRaises(ValueError):
            summarize_terminal_payoff_under_physical(
                TerminalPortfolio(
                    legs=(OptionLeg("call", 100, 1, 1.0, expiry + timedelta(seconds=10)),),
                    expiry_utc=expiry + timedelta(seconds=10),
                    terminal_cash_adjustment_usdc=0.0,
                ),
                p_distribution,
            )


if __name__ == "__main__":
    unittest.main()
