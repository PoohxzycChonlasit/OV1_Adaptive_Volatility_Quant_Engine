from __future__ import annotations

import unittest
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from ov1.market.data import NormalizedInstrument, NormalizedOptionTicker
from ov1.quant.surface import (
    CleanOptionQuote,
    QuoteRejectCode,
    QuoteRejection,
    QuoteValidity,
    _classify_option_quote,
)


class OptionQuoteCleaningTests(unittest.TestCase):
    def setUp(self) -> None:
        self.cutoff = datetime(2026, 9, 27, 18, 32, tzinfo=UTC)
        self.expiry = datetime(2026, 9, 28, 8, 0, tzinfo=UTC)
        self.instrument = NormalizedInstrument(
            record_type="instrument",
            instrument_id="BTC_USDC-28SEP26-84000-C",
            product_kind="option",
            option_type="call",
            strike=Decimal("84000"),
            expiration_time_utc=self.expiry,
            contract_size=Decimal("1"),
        )

    def _ticker(
        self,
        *,
        bid: str | None = "90",
        ask: str | None = "100",
        bid_size: str | None = "0.5",
        ask_size: str | None = "0.4",
        instrument_id: str = "BTC_USDC-28SEP26-84000-C",
    ) -> NormalizedOptionTicker:
        return NormalizedOptionTicker(
            record_type="option_ticker",
            instrument_id=instrument_id,
            best_bid_price=Decimal(bid) if bid is not None else None,
            best_bid_amount=Decimal(bid_size) if bid_size is not None else None,
            best_ask_price=Decimal(ask) if ask is not None else None,
            best_ask_amount=Decimal(ask_size) if ask_size is not None else None,
            mark_price=Decimal("77"),
            last_price=Decimal("78"),
            index_price=Decimal("84010"),
            underlying_price=Decimal("84020"),
        )

    def _classify(
        self,
        *,
        instrument: NormalizedInstrument | None = None,
        ticker: NormalizedOptionTicker | None = None,
        available_at_utc: datetime | None = None,
        expiry_utc: datetime | None = None,
    ) -> CleanOptionQuote | QuoteRejection:
        return _classify_option_quote(
            instrument or self.instrument,
            ticker or self._ticker(),
            available_at_utc=available_at_utc or self.cutoff,
            record_id="synthetic-record",
            cutoff_utc=self.cutoff,
            expiry_utc=expiry_utc or self.expiry,
        )

    def test_valid_quote_keeps_market_references_semantically_separate(self) -> None:
        result = self._classify()
        self.assertIsInstance(result, CleanOptionQuote)
        assert isinstance(result, CleanOptionQuote)
        self.assertEqual(result.validity, QuoteValidity.VALID)
        self.assertEqual(result.mid_analytics_only, 95.0)
        self.assertEqual(result.mark_price, 77.0)
        self.assertEqual(result.last_price, 78.0)
        self.assertEqual(result.index_price, 84010.0)
        self.assertEqual(result.underlying_price, 84020.0)

    def test_wide_but_bounded_quote_is_retained_at_low_weight(self) -> None:
        result = self._classify(ticker=self._ticker(bid="60", ask="100"))
        self.assertIsInstance(result, CleanOptionQuote)
        assert isinstance(result, CleanOptionQuote)
        self.assertEqual(result.validity, QuoteValidity.VALID_LOW_WEIGHT)
        self.assertLess(result.quote_weight, 1.0)

    def test_invalid_quote_matrix_fails_closed(self) -> None:
        cases = (
            (
                "missing side",
                self._ticker(ask=None),
                self.instrument,
                self.cutoff,
                self.expiry,
                QuoteRejectCode.MISSING_TWO_SIDED_QUOTE,
            ),
            (
                "crossed",
                self._ticker(bid="101", ask="100"),
                self.instrument,
                self.cutoff,
                self.expiry,
                QuoteRejectCode.CROSSED_MARKET,
            ),
            (
                "zero size",
                self._ticker(bid_size="0"),
                self.instrument,
                self.cutoff,
                self.expiry,
                QuoteRejectCode.INVALID_PRICE_OR_SIZE,
            ),
            (
                "negative strike",
                self._ticker(),
                self.instrument.model_copy(update={"strike": Decimal("-1")}),
                self.cutoff,
                self.expiry,
                QuoteRejectCode.INVALID_PRICE_OR_SIZE,
            ),
            (
                "stale",
                self._ticker(),
                self.instrument,
                self.cutoff - timedelta(seconds=61),
                self.expiry,
                QuoteRejectCode.STALE_QUOTE,
            ),
            (
                "too wide",
                self._ticker(bid="10", ask="40"),
                self.instrument,
                self.cutoff,
                self.expiry,
                QuoteRejectCode.WIDE_QUOTE,
            ),
            (
                "wrong expiry",
                self._ticker(),
                self.instrument,
                self.cutoff,
                self.expiry + timedelta(days=1),
                QuoteRejectCode.WRONG_EXPIRY,
            ),
            (
                "wrong option type",
                self._ticker(),
                self.instrument.model_copy(update={"option_type": "future"}),
                self.cutoff,
                self.expiry,
                QuoteRejectCode.WRONG_OPTION_TYPE,
            ),
            (
                "instrument mismatch",
                self._ticker(instrument_id="other"),
                self.instrument,
                self.cutoff,
                self.expiry,
                QuoteRejectCode.MISSING_INSTRUMENT,
            ),
        )
        for name, ticker, instrument, available, expiry, expected in cases:
            with self.subTest(name=name):
                result = self._classify(
                    ticker=ticker,
                    instrument=instrument,
                    available_at_utc=available,
                    expiry_utc=expiry,
                )
                self.assertIsInstance(result, QuoteRejection)
                assert isinstance(result, QuoteRejection)
                self.assertEqual(result.validity, "INVALID")
                self.assertEqual(result.code, expected)


if __name__ == "__main__":
    unittest.main()
