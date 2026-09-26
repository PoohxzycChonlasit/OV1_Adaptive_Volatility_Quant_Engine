import unittest

from ov1.market.deribit.public_http import DeribitPublicHTTP


class PublicClientSafetyTests(unittest.TestCase):
    def test_private_method_rejected_before_network(self) -> None:
        client = DeribitPublicHTTP("https://example.invalid")
        with self.assertRaises(ValueError):
            client.call("private/buy", {})
