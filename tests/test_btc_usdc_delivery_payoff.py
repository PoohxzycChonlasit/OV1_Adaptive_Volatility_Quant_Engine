from __future__ import annotations

import unittest
from datetime import UTC, datetime
from decimal import Decimal, localcontext
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import cast

from ov1.quant.forecasting.physical import (
    DeliveryPricePhysicalDistribution,
    PhysicalDistribution,
    estimate_physical_distribution,
    estimate_synthetic_delivery_price_pstar_for_test,
    synthetic_delivery_return_pair_for_test,
)
from ov1.quant.valuation.payoff import (
    BtcUsdcOptionLeg,
    BtcUsdcTerminalPortfolio,
    OptionLeg,
    OptionType,
    TerminalPortfolio,
    btc_usdc_option_terminal_payoff_usdc,
    btc_usdc_portfolio_terminal_payoff_usdc,
    load_btc_usdc_option_contract_terms,
    summarize_official_delivery_terminal_payout,
    summarize_synthetic_delivery_terminal_payout_for_test,
    summarize_terminal_payoff_under_physical,
)
from tests.quant_fixtures import verified_index_replay

ROOT = Path(__file__).resolve().parents[1]
TRUTH_PACK = ROOT / "configs/market_truth/deribit_btc_usdc.yaml"
TARGET_CUTOFF = datetime(2026, 10, 7, 9, tzinfo=UTC)
TARGET_EXPIRY = datetime(2026, 10, 8, 8, tzinfo=UTC)


class BtcUsdcDeliveryPayoffTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.terms = load_btc_usdc_option_contract_terms(TRUTH_PACK)

    def _leg(self, option_type: str, strike: str = "100", quantity: str = "1") -> BtcUsdcOptionLeg:
        return BtcUsdcOptionLeg(
            option_type=cast(OptionType, option_type),
            strike_usdc_per_btc=Decimal(strike),
            quantity_contracts=Decimal(quantity),
            expiry_utc=TARGET_EXPIRY,
            contract_terms=self.terms,
        )

    def _portfolio(self, *legs: BtcUsdcOptionLeg) -> BtcUsdcTerminalPortfolio:
        return BtcUsdcTerminalPortfolio(
            legs=tuple(legs),
            expiry_utc=TARGET_EXPIRY,
            contract_terms=self.terms,
        )

    def _distribution(self, deliveries: tuple[str, ...]) -> DeliveryPricePhysicalDistribution:
        historical_pairs = tuple(
            synthetic_delivery_return_pair_for_test(
                dataset_identity=f"SYNTHETIC_TEST_ONLY:delivery-{index}",
                decision_time_utc=datetime(2026, 10, 4 + index, 9, tzinfo=UTC),
                decision_reference_price=Decimal("100"),
                decision_reference_source_record_id=f"synthetic-index-{index}",
                target_expiry_utc=datetime(2026, 10, 5 + index, 8, tzinfo=UTC),
                outcome_availability_utc=datetime(2026, 10, 6, 15, 28, 3, tzinfo=UTC),
                delivery_price=Decimal(value),
            )
            for index, value in enumerate(deliveries)
        )
        return estimate_synthetic_delivery_price_pstar_for_test(
            dataset_identity="SYNTHETIC_TEST_ONLY:current-btc-usdc-index",
            decision_cutoff_utc=TARGET_CUTOFF,
            decision_reference_price=Decimal("100"),
            decision_reference_source_record_id="synthetic-current-index",
            target_expiry_utc=TARGET_EXPIRY,
            historical_pairs=historical_pairs,
        )

    def test_truth_pack_binds_btc_usdc_multiplier_units_and_cash_currency(self) -> None:
        self.assertEqual(self.terms.contract_multiplier_btc_per_contract, Decimal("1"))
        self.assertEqual(self.terms.price_unit, "USDC_PER_BTC")
        self.assertEqual(self.terms.quantity_unit, "CONTRACTS")
        self.assertEqual(self.terms.payout_currency, "USDC")
        self.assertEqual(self.terms.settlement_treatment, "LEDGER_INTERMEDIATE_NOT_MODELED")
        self.assertEqual(self.terms.decimal_precision, 50)
        self.assertEqual(self.terms.decimal_rounding, "ROUND_HALF_EVEN")
        self.assertEqual(self.terms.truth_pack_version, "OV1-DERIBIT-2026-10-07.1")

    def test_single_call_terminal_payout(self) -> None:
        self.assertEqual(
            btc_usdc_option_terminal_payoff_usdc(
                "call", Decimal("120"), Decimal("100"), Decimal("1"), self.terms
            ),
            Decimal("20"),
        )

    def test_single_put_terminal_payout(self) -> None:
        self.assertEqual(
            btc_usdc_option_terminal_payoff_usdc(
                "put", Decimal("80"), Decimal("100"), Decimal("1"), self.terms
            ),
            Decimal("20"),
        )

    def test_atm_straddle_terminal_payout_is_zero_before_costs(self) -> None:
        summary = summarize_synthetic_delivery_terminal_payout_for_test(
            self._portfolio(self._leg("call"), self._leg("put")),
            self._distribution(("100",)),
        )
        self.assertEqual(summary.expected_physical_terminal_payout_usdc, Decimal("0"))

    def test_below_strike_straddle_payout(self) -> None:
        summary = summarize_synthetic_delivery_terminal_payout_for_test(
            self._portfolio(self._leg("call"), self._leg("put")),
            self._distribution(("80",)),
        )
        self.assertEqual(summary.scenario_terminal_payouts_usdc, (Decimal("20"),))

    def test_above_strike_straddle_payout(self) -> None:
        summary = summarize_synthetic_delivery_terminal_payout_for_test(
            self._portfolio(self._leg("call"), self._leg("put")),
            self._distribution(("120",)),
        )
        self.assertEqual(summary.scenario_terminal_payouts_usdc, (Decimal("20"),))

    def test_equal_quantity_straddle_matches_quantity_times_absolute_intrinsic(self) -> None:
        strike = Decimal("100")
        quantity = Decimal("0.25")
        portfolio = self._portfolio(
            self._leg("call", strike="100", quantity="0.25"),
            self._leg("put", strike="100", quantity="0.25"),
        )
        cases = (
            (Decimal("80"), Decimal("5")),
            (Decimal("99.99"), Decimal("0.0025")),
            (Decimal("100"), Decimal("0")),
            (Decimal("100.01"), Decimal("0.0025")),
            (Decimal("120"), Decimal("5")),
        )

        for terminal_price, expected in cases:
            with self.subTest(terminal_price=terminal_price):
                payout = btc_usdc_portfolio_terminal_payoff_usdc(portfolio, terminal_price)
                self.assertEqual(payout, expected)
                self.assertEqual(payout, quantity * abs(terminal_price - strike))
                self.assertGreaterEqual(payout, Decimal("0"))

    def test_btc_usdc_long_leg_rejects_zero_or_negative_quantity(self) -> None:
        for quantity in ("0", "-0.01"):
            with (
                self.subTest(quantity=quantity),
                self.assertRaisesRegex(ValueError, "quantity_contracts"),
            ):
                self._leg("call", quantity=quantity)

    def test_quantity_and_contract_multiplier_scale_payout(self) -> None:
        self.assertEqual(
            btc_usdc_option_terminal_payoff_usdc(
                "call", Decimal("120"), Decimal("100"), Decimal("2.5"), self.terms
            ),
            Decimal("50.0"),
        )

    def test_payoff_precision_is_bound_and_independent_of_ambient_decimal_context(self) -> None:
        with localcontext() as context:
            context.prec = 6
            payout = btc_usdc_option_terminal_payoff_usdc(
                "call", Decimal("120.123456789"), Decimal("100"), Decimal("1"), self.terms
            )
        self.assertEqual(payout, Decimal("20.123456789"))

    def test_expected_straddle_payout_matches_manual_probability_calculation(self) -> None:
        portfolio = self._portfolio(self._leg("call"), self._leg("put"))
        summary = summarize_synthetic_delivery_terminal_payout_for_test(
            portfolio,
            self._distribution(("80", "110")),
        )
        self.assertEqual(summary.scenario_terminal_payouts_usdc, (Decimal("20"), Decimal("10")))
        self.assertEqual(summary.scenario_probabilities, (Decimal("0.5"), Decimal("0.5")))
        self.assertEqual(summary.expected_physical_terminal_payout_usdc, Decimal("15.0"))

    def test_summary_is_expected_terminal_payout_not_profit_or_ev(self) -> None:
        summary = summarize_synthetic_delivery_terminal_payout_for_test(
            self._portfolio(self._leg("call"), self._leg("put")),
            self._distribution(("120",)),
        )
        self.assertEqual(summary.result_label, "EXPECTED_PHYSICAL_TERMINAL_PAYOUT")
        self.assertFalse(summary.entry_debit_subtracted)
        self.assertFalse(summary.execution_costs_included)
        self.assertFalse(summary.execution_validated)
        self.assertEqual(summary.authority_scope, "SYNTHETIC_TEST_ONLY")

    def test_two_stage_delivery_is_marked_intermediate_not_modeled(self) -> None:
        summary = summarize_synthetic_delivery_terminal_payout_for_test(
            self._portfolio(self._leg("call"), self._leg("put")),
            self._distribution(("80", "120")),
        )
        self.assertEqual(summary.settlement_treatment, "LEDGER_INTERMEDIATE_NOT_MODELED")
        self.assertEqual(summary.scenario_terminal_payouts_usdc, (Decimal("20"), Decimal("20")))

    def test_mismatched_portfolio_expiry_fails_closed(self) -> None:
        portfolio = self._portfolio(self._leg("call"))
        distribution = self._distribution(("120",))
        wrong_expiry = datetime(2026, 10, 9, 8, tzinfo=UTC)
        with self.assertRaisesRegex(ValueError, "expiry"):
            summarize_synthetic_delivery_terminal_payout_for_test(
                BtcUsdcTerminalPortfolio(
                    legs=(
                        BtcUsdcOptionLeg(
                            option_type="call",
                            strike_usdc_per_btc=Decimal("100"),
                            quantity_contracts=Decimal("1"),
                            expiry_utc=wrong_expiry,
                            contract_terms=self.terms,
                        ),
                    ),
                    expiry_utc=wrong_expiry,
                    contract_terms=self.terms,
                ),
                distribution,
            )
        self.assertEqual(portfolio.expiry_utc, TARGET_EXPIRY)

    def test_btc_usdc_portfolio_rejects_legs_with_mismatched_expiry(self) -> None:
        with self.assertRaisesRegex(
            ValueError, "all legs must share exact expiry and contract terms"
        ):
            BtcUsdcTerminalPortfolio(
                legs=(
                    self._leg("call"),
                    BtcUsdcOptionLeg(
                        option_type="put",
                        strike_usdc_per_btc=Decimal("100"),
                        quantity_contracts=Decimal("1"),
                        expiry_utc=TARGET_EXPIRY.replace(day=9),
                        contract_terms=self.terms,
                    ),
                ),
                expiry_utc=TARGET_EXPIRY,
                contract_terms=self.terms,
            )

    def test_point_index_pstar_cannot_enter_delivery_payoff(self) -> None:
        start = datetime(2026, 9, 27, 13, tzinfo=UTC)
        observations = (
            (start, 100.0, "continuity-001", "ws-delivery-point-p"),
            (start.replace(hour=14), 101.0, "continuity-001", "ws-delivery-point-p"),
            (start.replace(hour=15), 99.0, "continuity-001", "ws-delivery-point-p"),
            (start.replace(hour=16), 100.0, "continuity-001", "ws-delivery-point-p"),
        )
        with TemporaryDirectory(prefix="ov1-delivery-point-pstar-") as temporary:
            replay, view = verified_index_replay(
                Path(temporary), "fixture-delivery-point-pstar", observations
            )
            result = estimate_physical_distribution(replay, view, horizon_seconds=3600)
        assert result.distribution is not None
        portfolio = self._portfolio(self._leg("call"))
        with self.assertRaises(TypeError):
            summarize_official_delivery_terminal_payout(
                portfolio,
                cast(DeliveryPricePhysicalDistribution, result.distribution),
            )

    def test_delivery_pstar_cannot_enter_legacy_point_index_payoff(self) -> None:
        distribution = self._distribution(("120",))
        legacy_portfolio = TerminalPortfolio(
            legs=(OptionLeg("call", 100.0, 1.0, 1.0, TARGET_EXPIRY),),
            expiry_utc=TARGET_EXPIRY,
            terminal_cash_adjustment_usdc=0.0,
        )
        with self.assertRaises(TypeError):
            summarize_terminal_payoff_under_physical(
                legacy_portfolio,
                cast(PhysicalDistribution, distribution),
            )

    def test_official_payout_summary_rejects_synthetic_distribution(self) -> None:
        distribution = self._distribution(("120",))
        portfolio = self._portfolio(self._leg("call"))
        with self.assertRaisesRegex(TypeError, "rejects synthetic"):
            summarize_official_delivery_terminal_payout(
                portfolio,
                distribution,
            )

    def test_float_or_mixed_unit_inputs_are_rejected(self) -> None:
        with self.assertRaises(ValueError):
            btc_usdc_option_terminal_payoff_usdc(
                "call",
                120.0,
                Decimal("100"),
                Decimal("1"),
                self.terms,  # type: ignore[arg-type]
            )


if __name__ == "__main__":
    unittest.main()
