import unittest

from ov1.quant.valuation.payoff import straddle_payoff, strangle_payoff


class PayoffTests(unittest.TestCase):
    def test_straddle(self) -> None:
        self.assertEqual(straddle_payoff(120, 100, debit=10), 10)
        self.assertEqual(straddle_payoff(100, 100, debit=10), -10)

    def test_strangle_validates_strikes(self) -> None:
        with self.assertRaises(ValueError):
            strangle_payoff(100, 110, 90)
