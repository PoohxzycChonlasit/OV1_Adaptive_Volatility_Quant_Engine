from __future__ import annotations

import unittest
from dataclasses import replace
from decimal import (
    ROUND_CEILING,
    ROUND_DOWN,
    ROUND_FLOOR,
    ROUND_HALF_EVEN,
    ROUND_UP,
    Decimal,
    Inexact,
    InvalidOperation,
    Overflow,
    Rounded,
    Underflow,
    localcontext,
)
from typing import Any, cast

from ov1.domain.enums import (
    CapabilityState,
    CapitalTier,
    DataValidity,
    EvidenceTier,
    LivePromotionState,
    ModelValidity,
    NoTradeReason,
    OrderMode,
    RuntimeState,
)
from ov1.risk.authority import RiskAssessment, evaluate_new_risk


class RiskNumericContractTests(unittest.TestCase):
    def assessment(self, **changes: object) -> RiskAssessment:
        base = RiskAssessment(
            candidate_id="numeric-audit",
            risk_capital=Decimal("100"),
            final_fraction=Decimal("0.01"),
            quantity=Decimal("1"),
            realistic_loss_per_unit=Decimal("1"),
            runtime_state=RuntimeState.NORMAL,
            data_validity=DataValidity.VALID,
            model_validity=ModelValidity.VALID,
            capital_tier=CapitalTier.T01,
            capability_state=CapabilityState.CAPABLE,
            evidence_tier=EvidenceTier.E0,
            live_promotion_state=LivePromotionState.BLOCKED,
            mode=OrderMode.PAPER,
        )
        return replace(base, **cast(Any, changes))

    def assert_rejected(self, assessment: RiskAssessment, reason: NoTradeReason) -> None:
        decision = evaluate_new_risk(assessment)
        self.assertFalse(decision.permitted)
        self.assertEqual(decision.quantity, 0)
        self.assertEqual(decision.reason, reason)

    def test_audit_002_precision_reproducer_rejects_at_every_context(self) -> None:
        assessment = self.assessment(
            risk_capital=Decimal("100"),
            final_fraction=Decimal("0.01"),
            quantity=Decimal("1"),
            realistic_loss_per_unit=Decimal("1.0000000000000000000000000001"),
        )
        for precision, rounding in (
            (6, ROUND_DOWN),
            (10, ROUND_UP),
            (28, ROUND_HALF_EVEN),
            (50, ROUND_FLOOR),
            (100, ROUND_CEILING),
        ):
            with self.subTest(precision=precision, rounding=rounding), localcontext() as context:
                context.prec = precision
                context.rounding = rounding
                for signal in (Inexact, InvalidOperation, Overflow, Rounded, Underflow):
                    context.traps[signal] = True
                self.assert_rejected(assessment, NoTradeReason.RISK_BUDGET_EXCEEDED)

    def test_public_products_are_exact_and_context_independent(self) -> None:
        assessment = self.assessment(
            risk_capital=Decimal("100.00"),
            final_fraction=Decimal("0.0100"),
            quantity=Decimal("1.000"),
            realistic_loss_per_unit=Decimal("1.0000000000000000000000000001"),
        )
        expected_budget = Decimal("1.000000")
        expected_required = Decimal("1.0000000000000000000000000001000")
        for precision in (6, 10, 28, 50, 100):
            with self.subTest(precision=precision), localcontext() as context:
                context.prec = precision
                self.assertEqual(assessment.authorized_risk_budget, expected_budget)
                self.assertEqual(assessment.required_risk, expected_required)

    def test_exact_equality_and_under_budget_remain_permitted_across_contexts(self) -> None:
        equal = self.assessment(realistic_loss_per_unit=Decimal("1.000000"))
        below = self.assessment(realistic_loss_per_unit=Decimal("0.9999999999999999999999999999"))
        for precision, rounding in (
            (6, ROUND_DOWN),
            (10, ROUND_UP),
            (28, ROUND_HALF_EVEN),
            (50, ROUND_FLOOR),
            (100, ROUND_CEILING),
        ):
            with self.subTest(precision=precision, rounding=rounding), localcontext() as context:
                context.prec = precision
                context.rounding = rounding
                self.assertTrue(evaluate_new_risk(equal).permitted)
                self.assertTrue(evaluate_new_risk(below).permitted)

    def test_exact_tiny_positive_product_is_not_underflowed(self) -> None:
        tiny = self.assessment(
            risk_capital=Decimal("1"),
            final_fraction=Decimal("1"),
            quantity=Decimal("1e-300"),
            realistic_loss_per_unit=Decimal("1e-300"),
        )
        self.assertEqual(tiny.required_risk, Decimal("1e-600"))
        self.assertGreater(tiny.required_risk, Decimal(0))  # type: ignore[arg-type]
        self.assertTrue(evaluate_new_risk(tiny).permitted)

    def test_reported_permitted_quantity_never_rounds_above_exact_request(self) -> None:
        requested = Decimal("0.100000000000000015")
        assessment = self.assessment(
            risk_capital=Decimal("10"),
            final_fraction=Decimal("1"),
            quantity=requested,
            realistic_loss_per_unit=Decimal("1"),
        )
        decision = evaluate_new_risk(assessment)
        self.assertTrue(decision.permitted)
        self.assertLessEqual(Decimal(str(decision.quantity)), requested)

    def test_supported_decimal_domain_limits_underflow_and_extreme_exponents(self) -> None:
        for field, value in (
            ("realistic_loss_per_unit", Decimal("1e-999999")),
            ("risk_capital", Decimal("1e999999")),
            ("quantity", Decimal("1e-999999")),
            ("final_fraction", Decimal("1e308")),
        ):
            with self.subTest(field=field, value=value):
                self.assert_rejected(
                    self.assessment(**{field: value}), NoTradeReason.NUMERIC_RANGE_EXCEEDED
                )

        oversized_coefficient = Decimal("1" + "0" * 255 + "1e-256")
        self.assert_rejected(
            self.assessment(realistic_loss_per_unit=oversized_coefficient),
            NoTradeReason.NUMERIC_RANGE_EXCEEDED,
        )
        self.assert_rejected(
            self.assessment(risk_capital=10**1000), NoTradeReason.NUMERIC_RANGE_EXCEEDED
        )

        largest_supported = self.assessment(
            risk_capital=Decimal("1e300"),
            final_fraction=Decimal("1"),
            quantity=Decimal("1"),
            realistic_loss_per_unit=Decimal("1e300"),
        )
        decision = evaluate_new_risk(largest_supported)
        self.assertTrue(decision.permitted)
        self.assertEqual(decision.risk_capital, 1e300)

    def test_nonfinite_malformed_and_negative_values_return_no_trade(self) -> None:
        nonfinite = (
            Decimal("NaN"),
            Decimal("sNaN"),
            Decimal("Infinity"),
            Decimal("-Infinity"),
            float("nan"),
            float("inf"),
            float("-inf"),
        )
        for value in nonfinite:
            for field in ("risk_capital", "final_fraction", "quantity", "realistic_loss_per_unit"):
                with self.subTest(value=repr(value), field=field):
                    self.assert_rejected(
                        self.assessment(**{field: value}), NoTradeReason.NONFINITE_NUMERIC_INPUT
                    )

        for field in ("risk_capital", "final_fraction", "quantity", "realistic_loss_per_unit"):
            with self.subTest(field=field):
                self.assert_rejected(
                    self.assessment(**{field: "not-a-number"}),
                    NoTradeReason.INVALID_NUMERIC_INPUT,
                )
                self.assert_rejected(
                    self.assessment(**{field: True}), NoTradeReason.INVALID_NUMERIC_INPUT
                )

        self.assert_rejected(
            self.assessment(risk_capital=Decimal("-1")), NoTradeReason.INVALID_NUMERIC_INPUT
        )
        self.assert_rejected(
            self.assessment(final_fraction=Decimal("-0.1")),
            NoTradeReason.INVALID_NUMERIC_INPUT,
        )
        self.assert_rejected(
            self.assessment(quantity=Decimal("-1")), NoTradeReason.FINAL_QUANTITY_NONPOSITIVE
        )
        self.assert_rejected(
            self.assessment(realistic_loss_per_unit=Decimal("-1")),
            NoTradeReason.INVALID_LOSS_PER_UNIT,
        )

    def test_zero_budget_and_zero_loss_are_distinct_rejections(self) -> None:
        self.assert_rejected(
            self.assessment(risk_capital=Decimal("0")), NoTradeReason.NO_RISK_BUDGET
        )
        self.assert_rejected(
            self.assessment(final_fraction=Decimal("-0")), NoTradeReason.NO_RISK_BUDGET
        )
        self.assert_rejected(
            self.assessment(realistic_loss_per_unit=Decimal("0")),
            NoTradeReason.INVALID_LOSS_PER_UNIT,
        )

    def test_scaled_boundary_matrix_rejects_every_exact_excess(self) -> None:
        one_ulp_above_one = "1.0000000000000000000000000001"
        for budget_scale in (-200, -100, -10, 0, 10, 100, 200):
            for quantity_scale in (-100, 0, 100):
                with self.subTest(budget_scale=budget_scale, quantity_scale=quantity_scale):
                    capital = Decimal(f"1e{budget_scale}")
                    quantity = Decimal(f"1e{quantity_scale}")
                    exact_loss = Decimal(f"1e{budget_scale - quantity_scale}")
                    over_loss = Decimal(f"{one_ulp_above_one}e{budget_scale - quantity_scale}")
                    below_loss = Decimal(f"0.9e{budget_scale - quantity_scale}")
                    common = {
                        "risk_capital": capital,
                        "final_fraction": Decimal("1"),
                        "quantity": quantity,
                    }
                    self.assertTrue(
                        evaluate_new_risk(
                            self.assessment(**common, realistic_loss_per_unit=exact_loss)
                        ).permitted
                    )
                    self.assertTrue(
                        evaluate_new_risk(
                            self.assessment(**common, realistic_loss_per_unit=below_loss)
                        ).permitted
                    )
                    self.assert_rejected(
                        self.assessment(**common, realistic_loss_per_unit=over_loss),
                        NoTradeReason.RISK_BUDGET_EXCEEDED,
                    )


if __name__ == "__main__":
    unittest.main()
