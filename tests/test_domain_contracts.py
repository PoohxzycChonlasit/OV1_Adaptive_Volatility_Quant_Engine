from __future__ import annotations

import json
import re
import unittest
from dataclasses import replace
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

from ov1.config.settings import Settings
from ov1.domain.enums import (
    CapabilityState,
    CapitalTier,
    DataValidity,
    Decision,
    DecisionAuthority,
    EvidenceTier,
    FillEvidenceKind,
    FillPriceSourceKind,
    LivePromotionState,
    ModelValidity,
    NoTradeReason,
    OrderMode,
    OrderSide,
    PositionStructure,
    RiskBehavior,
    RuntimeState,
    StrategyFamily,
)
from ov1.domain.models import Fill, FillPriceSource, OrderIntent, RiskDecision
from ov1.risk.authority import RiskAssessment, evaluate_new_risk
from ov1.runtime.guards import evaluate_live_gate


class DomainContractTests(unittest.TestCase):
    def setUp(self) -> None:
        self.valid = RiskAssessment(
            candidate_id="candidate-1",
            risk_capital=100.0,
            final_fraction=0.01,
            quantity=1.0,
            realistic_loss_per_unit=1.0,
            runtime_state=RuntimeState.NORMAL,
            data_validity=DataValidity.VALID,
            model_validity=ModelValidity.VALID,
            capital_tier=CapitalTier.T01,
            capability_state=CapabilityState.CAPABLE,
            evidence_tier=EvidenceTier.E0,
            live_promotion_state=LivePromotionState.BLOCKED,
            mode=OrderMode.PAPER,
        )

    def test_enum_contracts_match_central_json_schema(self) -> None:
        schema_path = (
            Path(__file__).resolve().parents[1] / "schemas" / "domain_contracts.schema.json"
        )
        schema = json.loads(schema_path.read_text(encoding="utf-8"))
        expected = {
            "RuntimeState": RuntimeState,
            "EvidenceTier": EvidenceTier,
            "CapitalTier": CapitalTier,
            "CapabilityState": CapabilityState,
            "StrategyFamily": StrategyFamily,
            "NoTradeReason": NoTradeReason,
            "ModelValidity": ModelValidity,
            "DataValidity": DataValidity,
            "LivePromotionState": LivePromotionState,
            "Decision": Decision,
            "OrderSide": OrderSide,
            "OrderMode": OrderMode,
            "PositionStructure": PositionStructure,
            "RiskBehavior": RiskBehavior,
            "DecisionAuthority": DecisionAuthority,
            "FillEvidenceKind": FillEvidenceKind,
            "FillPriceSourceKind": FillPriceSourceKind,
        }
        for name, enum_type in expected.items():
            with self.subTest(name=name):
                self.assertEqual(
                    schema["$defs"][name]["enum"],
                    [member.value for member in enum_type],
                )
        for filename, definition in (
            ("order_intent.schema.json", "OrderIntent"),
            ("risk_decision.schema.json", "RiskDecision"),
            ("fill.schema.json", "Fill"),
        ):
            wrapper = json.loads((schema_path.parent / filename).read_text(encoding="utf-8"))
            self.assertEqual(wrapper["$ref"], f"domain_contracts.schema.json#/$defs/{definition}")
        self.assertEqual(
            schema["$defs"]["Fill"]["properties"]["evidence_kind"]["$ref"],
            "#/$defs/FillEvidenceKind",
        )
        self.assertNotIn("MARK_PRICE", schema["$defs"]["FillEvidenceKind"]["enum"])
        self.assertNotIn("MID_PRICE", schema["$defs"]["FillEvidenceKind"]["enum"])
        self.assertNotIn("MARK_PRICE", schema["$defs"]["FillPriceSourceKind"]["enum"])
        self.assertNotIn("MID_PRICE", schema["$defs"]["FillPriceSourceKind"]["enum"])
        self.assertEqual(
            schema["$defs"]["Fill"]["properties"]["price_source"]["$ref"],
            "#/$defs/FillPriceSource",
        )
        self.assertIn("price_source", schema["$defs"]["Fill"]["required"])

    def test_schema_identifiers_reject_whitespace_only_values(self) -> None:
        schema_path = (
            Path(__file__).resolve().parents[1] / "schemas" / "domain_contracts.schema.json"
        )
        schema = json.loads(schema_path.read_text(encoding="utf-8"))
        for contract, fields in (
            ("OrderIntent", ("intent_id", "strategy_id", "instrument")),
            ("Fill", ("fill_id", "intent_id")),
            ("RiskDecision", ("candidate_id",)),
            ("RiskAssessment", ("candidate_id",)),
            ("FillPriceSource", ("reference",)),
        ):
            for field_name in fields:
                with self.subTest(contract=contract, field=field_name):
                    rule = schema["$defs"][contract]["properties"][field_name]
                    self.assertEqual(rule["minLength"], 1)
                    self.assertNotEqual(rule["pattern"], r"\S")
                    for value in (
                        "",
                        " ",
                        "\t",
                        "\n",
                        "   ",
                        " \t ",
                        "\u001c",
                        "\u001d",
                        "\u001e",
                        "\u001f",
                        "\u0085",
                    ):
                        self.assertIsNone(re.search(rule["pattern"], value))
                    self.assertIsNotNone(re.search(rule["pattern"], "valid-identifier"))

    def test_order_intent_is_immutable_typed_and_requires_positive_quantity(self) -> None:
        intent = OrderIntent(
            intent_id="intent-1",
            strategy_id=StrategyFamily.S1_SELECTIVE_LONG_GAMMA.value,
            instrument="BTC-27DEC30-100000-C",
            side=OrderSide.BUY,
            quantity=0.1,
            mode=OrderMode.SHADOW,
            created_at=datetime(2026, 9, 26, tzinfo=UTC),
        )
        self.assertEqual(intent.to_dict()["created_at"], "2026-09-26T00:00:00+00:00")
        with self.assertRaises(ValueError):
            replace(intent, quantity=0)
        with self.assertRaises(ValueError):
            replace(intent, created_at=datetime(2026, 9, 26))
        for whitespace in (
            "",
            " ",
            "\t",
            "\n",
            " \t ",
            "\u001c",
            "\u001d",
            "\u001e",
            "\u001f",
            "\u0085",
        ):
            with (
                self.subTest(field="intent_id", value=repr(whitespace)),
                self.assertRaises(ValueError),
            ):
                replace(intent, intent_id=whitespace)
            with (
                self.subTest(field="strategy_id", value=repr(whitespace)),
                self.assertRaises(ValueError),
            ):
                replace(intent, strategy_id=whitespace)
            with (
                self.subTest(field="instrument", value=repr(whitespace)),
                self.assertRaises(ValueError),
            ):
                replace(intent, instrument=whitespace)

    def test_risk_decision_requires_zero_quantity_and_reason_when_rejected(self) -> None:
        allowed = evaluate_new_risk(self.valid)
        self.assertTrue(allowed.permitted)
        self.assertEqual(allowed.decision.value, "TRADE")
        self.assertIsNone(allowed.reason)
        denied = evaluate_new_risk(replace(self.valid, quantity=0))
        self.assertFalse(denied.permitted)
        self.assertEqual(denied.decision.value, "NO_TRADE")
        self.assertEqual(denied.reason, NoTradeReason.FINAL_QUANTITY_NONPOSITIVE)
        with self.assertRaises(ValueError):
            RiskDecision("candidate", 100, 0, Decimal(0), True)
        with self.assertRaises(ValueError):
            RiskDecision("candidate", 100, 0, Decimal(1), False, NoTradeReason.NO_EDGE)
        for whitespace in (
            "",
            " ",
            "\t",
            "\n",
            " \t ",
            "\u001c",
            "\u001d",
            "\u001e",
            "\u001f",
            "\u0085",
        ):
            with self.subTest(candidate_id=repr(whitespace)), self.assertRaises(ValueError):
                RiskDecision(whitespace, 100, 0.01, Decimal(1), True)

    def test_risk_decision_keeps_exact_decimal_quantity_for_json_serialization(self) -> None:
        exact_quantity = Decimal("0.100000000000000003")
        decision = RiskDecision("candidate", 100, 0.01, exact_quantity, True)
        self.assertIs(decision.quantity, exact_quantity)
        self.assertEqual(decision.to_dict()["quantity"], "0.100000000000000003")
        decoded = json.loads(json.dumps(decision.to_dict()))
        self.assertEqual(Decimal(decoded["quantity"]), exact_quantity)

        for invalid in (Decimal("-1"), Decimal("NaN"), Decimal("sNaN"), Decimal("Infinity")):
            with self.subTest(quantity=invalid), self.assertRaises(ValueError):
                RiskDecision("candidate", 100, 0.01, invalid, True)

    def test_risk_budget_uses_decimal_products_and_accepts_exact_boundary(self) -> None:
        assessment = replace(
            self.valid,
            risk_capital=100.0,
            final_fraction=0.01,
            quantity=1.0,
            realistic_loss_per_unit=Decimal("1.00"),
        )
        self.assertEqual(assessment.authorized_risk_budget, Decimal("1.000"))
        self.assertEqual(assessment.required_risk, Decimal("1.00"))
        decision = evaluate_new_risk(assessment)
        self.assertTrue(decision.permitted)
        self.assertIsNone(decision.reason)

    def test_positive_quantity_requires_positive_budget_and_valid_unit_loss(self) -> None:
        cases = (
            (replace(self.valid, risk_capital=0), NoTradeReason.NO_RISK_BUDGET),
            (replace(self.valid, final_fraction=0), NoTradeReason.NO_RISK_BUDGET),
            (
                replace(self.valid, realistic_loss_per_unit=None),
                NoTradeReason.INVALID_LOSS_PER_UNIT,
            ),
            (
                replace(self.valid, realistic_loss_per_unit=0),
                NoTradeReason.INVALID_LOSS_PER_UNIT,
            ),
            (
                replace(self.valid, risk_capital=99.0, realistic_loss_per_unit=1.0),
                NoTradeReason.RISK_BUDGET_EXCEEDED,
            ),
        )
        for assessment, reason in cases:
            with self.subTest(reason=reason):
                decision = evaluate_new_risk(assessment)
                self.assertFalse(decision.permitted)
                self.assertEqual(decision.quantity, 0)
                self.assertEqual(decision.reason, reason)

    def test_invalid_realistic_loss_returns_centralized_no_trade_decision(self) -> None:
        cases = (
            (-0.01, NoTradeReason.INVALID_LOSS_PER_UNIT),
            (Decimal("-0"), NoTradeReason.INVALID_LOSS_PER_UNIT),
            (float("nan"), NoTradeReason.NONFINITE_NUMERIC_INPUT),
            (float("inf"), NoTradeReason.NONFINITE_NUMERIC_INPUT),
            (Decimal("sNaN"), NoTradeReason.NONFINITE_NUMERIC_INPUT),
            (Decimal("Infinity"), NoTradeReason.NONFINITE_NUMERIC_INPUT),
            (True, NoTradeReason.INVALID_NUMERIC_INPUT),
            ("1.0", NoTradeReason.INVALID_NUMERIC_INPUT),
            ("malformed", NoTradeReason.INVALID_NUMERIC_INPUT),
        )
        for invalid, reason in cases:
            with self.subTest(value=repr(invalid)):
                decision = evaluate_new_risk(
                    replace(self.valid, realistic_loss_per_unit=invalid)  # type: ignore[arg-type]
                )
                self.assertFalse(decision.permitted)
                self.assertEqual(decision.quantity, 0)
                self.assertEqual(decision.reason, reason)

    def test_unknown_or_inconsistent_state_fails_closed(self) -> None:
        for altered in (
            replace(self.valid, runtime_state="UNKNOWN_RUNTIME"),
            replace(self.valid, capability_state="UNKNOWN_CAPABILITY"),
            replace(self.valid, quantity=float("nan")),
            replace(self.valid, quantity=True),
            replace(self.valid, risk_capital=-1),
        ):
            with self.subTest(altered=altered):
                result = evaluate_new_risk(altered)
                self.assertFalse(result.permitted)
                self.assertEqual(result.decision.value, "NO_TRADE")
                self.assertEqual(result.quantity, 0)
                self.assertIn(
                    result.reason,
                    {
                        NoTradeReason.UNKNOWN_STATE,
                        NoTradeReason.INCONSISTENT_STATE,
                        NoTradeReason.INVALID_NUMERIC_INPUT,
                        NoTradeReason.NONFINITE_NUMERIC_INPUT,
                    },
                )

    def test_risk_assessment_identifier_rejects_whitespace_only_values(self) -> None:
        for value in (
            "",
            " ",
            "\t",
            "\n",
            "   ",
            " \t ",
            "\u001c",
            "\u001d",
            "\u001e",
            "\u001f",
            "\u0085",
        ):
            with self.subTest(candidate_id=repr(value)):
                result = evaluate_new_risk(replace(self.valid, candidate_id=value))
                self.assertFalse(result.permitted)
                self.assertEqual(result.quantity, 0)
                self.assertEqual(result.reason, NoTradeReason.INCONSISTENT_STATE)

    def test_invalid_data_model_nonpositive_size_and_unsafe_runtime_reject(self) -> None:
        cases = (
            (replace(self.valid, data_validity=DataValidity.INVALID), NoTradeReason.DATA_INVALID),
            (
                replace(self.valid, model_validity=ModelValidity.INVALID),
                NoTradeReason.MODEL_INVALID,
            ),
            (
                replace(self.valid, runtime_state=RuntimeState.DEGRADED),
                NoTradeReason.RUNTIME_DEGRADED,
            ),
            (
                replace(self.valid, quantity=0),
                NoTradeReason.FINAL_QUANTITY_NONPOSITIVE,
            ),
        )
        for assessment, reason in cases:
            with self.subTest(reason=reason):
                result = evaluate_new_risk(assessment)
                self.assertFalse(result.permitted)
                self.assertEqual(result.decision.value, "NO_TRADE")
                self.assertEqual(result.quantity, 0)
                self.assertEqual(result.reason, reason)

    def test_capital_capability_and_evidence_are_separate_gates(self) -> None:
        not_capable = evaluate_new_risk(
            replace(
                self.valid, capital_tier=CapitalTier.T18, capability_state=CapabilityState.MAYBE
            )
        )
        self.assertEqual(not_capable.reason, NoTradeReason.CAPABILITY_INSUFFICIENT)
        low_capital_tier = evaluate_new_risk(
            replace(
                self.valid, capital_tier=CapitalTier.T01, capability_state=CapabilityState.CAPABLE
            )
        )
        self.assertTrue(low_capital_tier.permitted)
        low_evidence_live = evaluate_new_risk(
            replace(
                self.valid,
                mode=OrderMode.LIVE,
                evidence_tier=EvidenceTier.E5,
                live_promotion_state=LivePromotionState.TINY_LIVE_ELIGIBLE,
                live_trading_enabled=True,
                owner_live_authorized=True,
            )
        )
        self.assertEqual(low_evidence_live.reason, NoTradeReason.EVIDENCE_TIER_INSUFFICIENT)

    def test_owner_authorization_is_explicit_and_live_remains_unimplemented(self) -> None:
        owner_absent = evaluate_new_risk(
            replace(
                self.valid,
                mode=OrderMode.LIVE,
                live_trading_enabled=True,
                owner_live_authorized=False,
            )
        )
        self.assertEqual(owner_absent.reason, NoTradeReason.OWNER_AUTHORIZATION_ABSENT)
        eligible_but_no_adapter = evaluate_new_risk(
            replace(
                self.valid,
                mode=OrderMode.LIVE,
                evidence_tier=EvidenceTier.E6,
                live_promotion_state=LivePromotionState.TINY_LIVE_ELIGIBLE,
                live_trading_enabled=True,
                owner_live_authorized=True,
            )
        )
        self.assertEqual(
            eligible_but_no_adapter.reason,
            NoTradeReason.LIVE_EXECUTION_NOT_IMPLEMENTED,
        )
        settings = Settings(
            env="test",
            deribit_env="test",
            live_trading_enabled=True,
            owner_live_authorized=True,
            live_promotion_receipt="receipt-present-for-gate-test",
            deribit_client_id="",
            deribit_client_secret="",
            test_http_url="https://test.deribit.com/api/v2",
            prod_http_url="https://www.deribit.com/api/v2",
        )
        gate = evaluate_live_gate(settings)
        self.assertFalse(gate.permitted)
        self.assertTrue(any("adapter is not implemented" in reason for reason in gate.reasons))

    def test_naked_short_structures_and_prohibited_behaviors_reject(self) -> None:
        for structure in (
            PositionStructure.NAKED_SHORT_CALL,
            PositionStructure.NAKED_SHORT_PUT,
            PositionStructure.NAKED_SHORT_STRANGLE,
        ):
            with self.subTest(structure=structure):
                self.assertEqual(
                    evaluate_new_risk(replace(self.valid, position_structure=structure)).reason,
                    NoTradeReason.NAKED_SHORT_PROHIBITED,
                )
        for behavior in (
            RiskBehavior.MARTINGALE,
            RiskBehavior.LOSS_CHASING,
            RiskBehavior.MINIMUM_SIZE_RISK_OVERRIDE,
        ):
            with self.subTest(behavior=behavior):
                self.assertEqual(
                    evaluate_new_risk(replace(self.valid, behavior=behavior)).reason,
                    NoTradeReason.PROHIBITED_BEHAVIOR,
                )

    def test_llm_cannot_bypass_deterministic_risk_authority(self) -> None:
        result = evaluate_new_risk(
            replace(self.valid, decision_authority=DecisionAuthority.LLM_OUTPUT)
        )
        self.assertEqual(result.reason, NoTradeReason.LLM_AUTHORITY_FORBIDDEN)
        self.assertFalse(result.permitted)

    def test_fill_requires_executable_price_source_provenance(self) -> None:
        timestamp = datetime(2026, 9, 26, tzinfo=UTC)
        source = FillPriceSource(
            FillPriceSourceKind.SIMULATED_EXECUTABLE_BOOK,
            timestamp,
            "book-snapshot:2026-09-26T00:00:00Z:BTC-27DEC30-100000-C",
        )
        fill = Fill(
            fill_id="fill-1",
            intent_id="intent-1",
            quantity=0.1,
            price=100.0,
            timestamp=timestamp,
            evidence_kind=FillEvidenceKind.SIMULATED_EXECUTION,
            price_source=source,
        )
        self.assertEqual(fill.to_dict()["evidence_kind"], "SIMULATED_EXECUTION")
        self.assertEqual(
            fill.to_dict()["price_source"],
            {
                "source_kind": "SIMULATED_EXECUTABLE_BOOK",
                "observed_at": "2026-09-26T00:00:00+00:00",
                "reference": source.reference,
            },
        )
        with self.assertRaises(TypeError):
            Fill("fill", "intent", 1, 100, timestamp, FillEvidenceKind.SIMULATED_EXECUTION)  # type: ignore[call-arg]
        for whitespace in (
            "",
            " ",
            "\t",
            "\n",
            " \t ",
            "\u001c",
            "\u001d",
            "\u001e",
            "\u001f",
            "\u0085",
        ):
            with (
                self.subTest(field="fill_id", value=repr(whitespace)),
                self.assertRaises(ValueError),
            ):
                replace(fill, fill_id=whitespace)
            with (
                self.subTest(field="intent_id", value=repr(whitespace)),
                self.assertRaises(ValueError),
            ):
                replace(fill, intent_id=whitespace)
        for forbidden in ("MARK_PRICE", "MID_PRICE"):
            with self.subTest(forbidden=forbidden), self.assertRaises(ValueError):
                FillPriceSource(
                    forbidden,  # type: ignore[arg-type]
                    timestamp,
                    "analytic-price-reference",
                )
        with self.assertRaises(ValueError):
            Fill(
                "fill",
                "intent",
                1,
                100,
                timestamp,
                FillEvidenceKind.SIMULATED_EXECUTION,
                FillPriceSource(
                    FillPriceSourceKind.EXCHANGE_EXECUTION_REPORT,
                    timestamp,
                    "execution-report:1",
                ),
            )
        for blank_reference in (
            " \t ",
            "\u001c",
            "\u001d",
            "\u001e",
            "\u001f",
            "\u0085",
        ):
            with self.subTest(reference=repr(blank_reference)), self.assertRaises(ValueError):
                FillPriceSource(
                    FillPriceSourceKind.SIMULATED_EXECUTABLE_BOOK,
                    timestamp,
                    blank_reference,
                )
        with self.assertRaises(ValueError):
            Fill(
                "fill",
                "intent",
                1,
                100,
                timestamp,
                FillEvidenceKind.SIMULATED_EXECUTION,
                FillPriceSource(
                    FillPriceSourceKind.SIMULATED_EXECUTABLE_BOOK,
                    datetime(2026, 9, 27, tzinfo=UTC),
                    "future-book-snapshot",
                ),
            )

    def test_exchange_fill_requires_execution_report_provenance(self) -> None:
        timestamp = datetime(2026, 9, 26, tzinfo=UTC)
        fill = Fill(
            "fill-2",
            "intent-2",
            0.1,
            100.0,
            timestamp,
            FillEvidenceKind.EXCHANGE_EXECUTION_REPORT,
            FillPriceSource(
                FillPriceSourceKind.EXCHANGE_EXECUTION_REPORT,
                timestamp,
                "private-report-id:redacted-reference",
            ),
        )
        self.assertEqual(
            fill.to_dict()["price_source"],
            {
                "source_kind": "EXCHANGE_EXECUTION_REPORT",
                "observed_at": "2026-09-26T00:00:00+00:00",
                "reference": "private-report-id:redacted-reference",
            },
        )


if __name__ == "__main__":
    unittest.main()
