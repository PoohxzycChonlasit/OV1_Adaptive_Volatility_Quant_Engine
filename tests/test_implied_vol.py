import unittest

from ov1.quant.pricing.black76 import price
from ov1.quant.pricing.implied_vol import implied_vol_bisection


class ImpliedVolTests(unittest.TestCase):
    def test_recovers_known_vol(self) -> None:
        target = 0.73
        p = price("call", 100_000, 105_000, 5 / 365, target)
        result = implied_vol_bisection("call", p, 100_000, 105_000, 5 / 365)
        self.assertTrue(result.converged)
        self.assertAlmostEqual(result.vol, target, places=7)
