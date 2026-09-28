from __future__ import annotations

import unittest

from ov1.quant.pricing.black76 import price
from ov1.quant.pricing.implied_vol import IVFailureCode, implied_vol_bisection


class ImpliedVolTests(unittest.TestCase):
    def test_round_trip_recovers_volatility_with_explicit_discount(self) -> None:
        target = 0.65
        discount = 0.992
        market_price = price("call", 100_000, 105_000, 5 / 365, target, discount)
        result = implied_vol_bisection("call", market_price, 100_000, 105_000, 5 / 365, discount)
        self.assertTrue(result.converged)
        self.assertIsNone(result.failure_code)
        self.assertIsNotNone(result.vol)
        self.assertAlmostEqual(result.vol or 0.0, target, places=7)

    def test_iv_reports_bounds_tenor_bracket_and_input_failures(self) -> None:
        below_intrinsic = implied_vol_bisection("call", 19.0, 120, 100, 1.0, 1.0)
        self.assertEqual(below_intrinsic.failure_code, IVFailureCode.PRICE_BELOW_INTRINSIC)
        above_upper = implied_vol_bisection("call", 101.0, 100, 100, 1.0, 1.0)
        self.assertEqual(above_upper.failure_code, IVFailureCode.PRICE_ABOVE_UPPER_BOUND)
        short_tenor = implied_vol_bisection("call", 10, 100, 100, 0.0, 1.0)
        self.assertEqual(short_tenor.failure_code, IVFailureCode.TENOR_TOO_SMALL)
        no_bracket = implied_vol_bisection("call", 9.0, 100, 100, 1.0, 1.0, low=0.1, high=0.2)
        self.assertEqual(no_bracket.failure_code, IVFailureCode.NO_BRACKET)
        invalid = implied_vol_bisection("call", float("nan"), 100, 100, 1.0, 1.0)
        self.assertEqual(invalid.failure_code, IVFailureCode.INVALID_INPUT)
        unbounded_limit = implied_vol_bisection("call", 100.0, 100, 100, 1.0, 1.0)
        self.assertEqual(unbounded_limit.failure_code, IVFailureCode.NO_FINITE_VOL_AT_UPPER_BOUND)
        exhausted = implied_vol_bisection(
            "call",
            price("call", 100, 100, 1.0, 0.7, 1.0),
            100,
            100,
            1.0,
            1.0,
            price_tolerance=1e-15,
            max_iterations=1,
        )
        self.assertEqual(exhausted.failure_code, IVFailureCode.NO_CONVERGENCE)

    def test_intrinsic_boundary_is_explicit_zero_vol_solution(self) -> None:
        result = implied_vol_bisection("put", 10.0, 100, 110, 0.5, 1.0)
        self.assertTrue(result.converged)
        self.assertEqual(result.vol, 0.0)
        self.assertEqual(result.boundary, "zero_vol_intrinsic")

    def test_solver_classifies_a_low_vega_price_solution(self) -> None:
        forward = 1.0
        strike = 10**-0.7
        tau_years = 10**-2.5
        market_price = price("call", forward, strike, tau_years, 5.0, 1.0)

        result = implied_vol_bisection(
            "call",
            market_price,
            forward,
            strike,
            tau_years,
            1.0,
            price_tolerance=1e-10,
        )

        self.assertFalse(result.converged)
        self.assertIsNone(result.vol)
        self.assertEqual(result.failure_code, IVFailureCode.LOW_VEGA)


if __name__ == "__main__":
    unittest.main()
