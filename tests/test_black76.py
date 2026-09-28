from __future__ import annotations

import math
import unittest

from ov1.quant.pricing.black76 import (
    Black76Inputs,
    forward_delta,
    forward_gamma,
    parity_error,
    price,
    price_inputs,
)


class Black76Tests(unittest.TestCase):
    def test_put_call_parity_uses_explicit_discount_factor(self) -> None:
        forward, strike, tau, volatility, discount = 100.0, 105.0, 0.4, 0.7, 0.97
        call = price("call", forward, strike, tau, volatility, discount)
        put = price("put", forward, strike, tau, volatility, discount)
        self.assertAlmostEqual(parity_error(call, put, forward, strike, discount), 0.0, places=10)

    def test_known_analytic_black76_reference_vector(self) -> None:
        result = price_inputs(Black76Inputs(100.0, 100.0, 1.0, 0.2, 0.95, "call"))
        self.assertEqual(result.model_id, "ov1.black76.forward_option.v1")
        self.assertEqual(result.unit, "USDC_PER_BTC")
        self.assertAlmostEqual(result.value, 7.5672890826, places=9)

    def test_price_handles_expiry_and_zero_volatility_as_intrinsic(self) -> None:
        self.assertEqual(price("call", 120, 100, 0, 0.5, 0.9), 18.0)
        self.assertEqual(price("put", 80, 100, 0.5, 0, 0.9), 18.0)
        self.assertEqual(price("call", 100, 100, 0.5, 0, 0.9), 0.0)

    def test_price_increases_with_forward_and_gamma_is_positive(self) -> None:
        a = price("call", 100, 100, 0.5, 0.5, 1.0)
        b = price("call", 101, 100, 0.5, 0.5, 1.0)
        self.assertGreater(b, a)
        self.assertGreater(forward_gamma(100, 100, 0.5, 0.5, 0.98), 0.0)

    def test_typed_inputs_validate_finite_boundaries(self) -> None:
        inputs = Black76Inputs(100, 100, 0.5, 0.2, 0.98, "call")
        self.assertAlmostEqual(price_inputs(inputs).value, price("call", 100, 100, 0.5, 0.2, 0.98))
        with self.assertRaises(ValueError):
            price("call", math.nan, 100, 0.5, 0.2, 1.0)
        with self.assertRaises(ValueError):
            Black76Inputs(100, 100, math.inf, 0.2, 1.0, "call")
        with self.assertRaises(ValueError):
            Black76Inputs(100, 100, -1.0, 0.2, 1.0, "call")
        with self.assertRaises(ValueError):
            Black76Inputs(1e308, 100, 0.5, 0.2, 2.0, "call")
        with self.assertRaises(ValueError):
            price("call", 100, 100, 1e308, 1e308, 1.0)

    def test_deterministic_delta_respects_option_side(self) -> None:
        self.assertEqual(forward_delta("call", 110, 100, 0, 0, 0.9), 0.9)
        self.assertEqual(forward_delta("put", 110, 100, 0, 0, 0.9), 0.0)
        self.assertEqual(forward_delta("put", 90, 100, 0, 0, 0.9), -0.9)


if __name__ == "__main__":
    unittest.main()
