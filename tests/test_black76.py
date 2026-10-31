import unittest

from ov1.quant.pricing.black76 import forward_gamma, parity_error, price


class Black76Tests(unittest.TestCase):
    def test_put_call_parity(self) -> None:
        f, k, tau, vol, r = 100.0, 95.0, 0.5, 0.4, 0.03
        c = price("call", f, k, tau, vol, r)
        p = price("put", f, k, tau, vol, r)
        self.assertAlmostEqual(parity_error(c, p, f, k, tau, r), 0.0, places=10)

    def test_gamma_positive(self) -> None:
        self.assertGreater(forward_gamma(100, 100, 0.5, 0.5), 0.0)

    def test_call_increases_with_forward(self) -> None:
        a = price("call", 100, 100, 0.5, 0.5)
        b = price("call", 101, 100, 0.5, 0.5)
        self.assertGreater(b, a)
