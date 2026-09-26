import unittest

from ov1.quant.risk.drawdown import max_drawdown


class DrawdownTests(unittest.TestCase):
    def test_max_drawdown(self) -> None:
        self.assertAlmostEqual(max_drawdown([100, 120, 90, 110]), 0.25)
