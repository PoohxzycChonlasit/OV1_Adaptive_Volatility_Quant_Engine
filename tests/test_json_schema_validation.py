from __future__ import annotations

import json
import re
import unittest
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, cast

from jsonschema import Draft202012Validator, FormatChecker  # type: ignore[import-untyped]

from ov1.domain.enums import (
    FillEvidenceKind,
    FillPriceSourceKind,
    OrderMode,
    OrderSide,
)
from ov1.domain.models import (
    IDENTIFIER_WHITESPACE,
    Fill,
    FillPriceSource,
    OrderIntent,
    RiskDecision,
    has_identifier_content,
)

SCHEMA_DIR = Path(__file__).resolve().parents[1] / "schemas"
SCHEMA_PATH = SCHEMA_DIR / "domain_contracts.schema.json"
DRAFT_2020_12 = "https://json-schema.org/draft/2020-12/schema"


def _contracts() -> dict[str, Any]:
    return cast(dict[str, Any], json.loads(SCHEMA_PATH.read_text(encoding="utf-8")))


def _validator(definition: str) -> Draft202012Validator:
    contracts = _contracts()
    schema = {
        "$schema": DRAFT_2020_12,
        "$defs": contracts["$defs"],
        "$ref": f"#/$defs/{definition}",
    }
    return Draft202012Validator(schema, format_checker=FormatChecker())


class Draft2020SchemaTests(unittest.TestCase):
    def test_all_schema_documents_use_valid_draft_2020_12_schemas(self) -> None:
        for path in sorted(SCHEMA_DIR.glob("*.json")):
            with self.subTest(path=path.name):
                schema = json.loads(path.read_text(encoding="utf-8"))
                self.assertEqual(schema["$schema"], DRAFT_2020_12)
                Draft202012Validator.check_schema(schema)

    def test_identifier_regex_matches_the_explicit_python_whitespace_set(self) -> None:
        contracts = _contracts()
        for contract, field in (
            ("OrderIntent", "intent_id"),
            ("OrderIntent", "strategy_id"),
            ("OrderIntent", "instrument"),
            ("RiskDecision", "candidate_id"),
            ("Fill", "fill_id"),
            ("Fill", "intent_id"),
            ("FillPriceSource", "reference"),
            ("RiskAssessment", "candidate_id"),
        ):
            pattern = contracts["$defs"][contract]["properties"][field]["pattern"]
            for whitespace in IDENTIFIER_WHITESPACE:
                with self.subTest(contract=contract, field=field, codepoint=ord(whitespace)):
                    self.assertFalse(has_identifier_content(whitespace))
                    self.assertIsNone(re.search(pattern, whitespace))
            for valid in ("normal-id", "Δ-識別子", "\ufeff"):
                with self.subTest(contract=contract, field=field, valid=valid):
                    self.assertTrue(has_identifier_content(valid))
                    self.assertIsNotNone(re.search(pattern, valid))

    def test_valid_and_invalid_order_intent_instances(self) -> None:
        validator = _validator("OrderIntent")
        valid: dict[str, Any] = {
            "intent_id": "intent-1",
            "strategy_id": "strategy-1",
            "instrument": "BTC-27DEC30-100000-C",
            "side": "buy",
            "quantity": 0.1,
            "mode": "paper",
            "created_at": "2026-09-26T00:00:00Z",
        }
        validator.validate(valid)
        self.assertTrue(list(validator.iter_errors({**valid, "instrument": "\u001c"})))
        self.assertTrue(list(validator.iter_errors({"intent_id": "intent-1"})))
        unicode_identifier = {**valid, "intent_id": "BTC-識別子-Δ"}
        validator.validate(unicode_identifier)
        OrderIntent(
            intent_id=unicode_identifier["intent_id"],
            strategy_id="strategy-1",
            instrument="BTC-X",
            side=OrderSide.BUY,
            quantity=1,
            mode=OrderMode.PAPER,
            created_at=datetime(2026, 9, 26, tzinfo=UTC),
        )

    def test_valid_and_invalid_risk_decision_instances(self) -> None:
        validator = _validator("RiskDecision")
        valid: dict[str, Any] = {
            "candidate_id": "candidate-1",
            "decision": "TRADE",
            "risk_capital": 100,
            "final_fraction": 0.01,
            "quantity": "1",
            "permitted": True,
            "reason": None,
        }
        validator.validate(valid)
        self.assertTrue(list(validator.iter_errors({**valid, "candidate_id": "\u0085"})))
        self.assertTrue(list(validator.iter_errors({"candidate_id": "candidate-1"})))
        for invalid_quantity in (1, "-1", "0", "not-a-number"):
            self.assertTrue(
                list(validator.iter_errors({**valid, "quantity": invalid_quantity})),
                msg=f"permitted quantity should reject {invalid_quantity!r}",
            )
        rejected = {
            **valid,
            "decision": "NO_TRADE",
            "quantity": "0",
            "permitted": False,
            "reason": "NO_EDGE",
        }
        validator.validate(rejected)

        for exact_quantity in (
            Decimal("0.1"),
            Decimal("0.100000000000000003"),
            Decimal("1e-10"),
            Decimal("1e100"),
        ):
            decision = RiskDecision("candidate-1", 100.0, 0.01, exact_quantity, True)
            validator.validate(decision.to_dict())

    def test_fill_schema_validates_provenance_shape_and_rejects_mark_mid(self) -> None:
        validator = _validator("Fill")
        valid = {
            "fill_id": "fill-1",
            "intent_id": "intent-1",
            "quantity": 0.1,
            "price": 100,
            "timestamp": "2026-09-26T00:00:00Z",
            "evidence_kind": "SIMULATED_EXECUTION",
            "price_source": {
                "source_kind": "SIMULATED_EXECUTABLE_BOOK",
                "observed_at": "2026-09-26T00:00:00Z",
                "reference": "book-snapshot-1",
            },
        }
        validator.validate(valid)
        self.assertTrue(list(validator.iter_errors({**valid, "evidence_kind": "MARK_PRICE"})))
        price_source = cast(dict[str, Any], valid["price_source"])
        mid_source = {
            **valid,
            "price_source": {**price_source, "source_kind": "MID_PRICE"},
        }
        self.assertTrue(list(validator.iter_errors(mid_source)))
        self.assertTrue(
            list(
                validator.iter_errors(
                    {key: value for key, value in valid.items() if key != "price_source"}
                )
            )
        )

    def test_schema_is_structural_and_python_rejects_future_source_time(self) -> None:
        validator = _validator("Fill")
        future: dict[str, Any] = {
            "fill_id": "fill-1",
            "intent_id": "intent-1",
            "quantity": 0.1,
            "price": 100,
            "timestamp": "2026-09-26T00:00:00Z",
            "evidence_kind": "SIMULATED_EXECUTION",
            "price_source": {
                "source_kind": "SIMULATED_EXECUTABLE_BOOK",
                "observed_at": "2026-09-27T00:00:00Z",
                "reference": "future-book-snapshot",
            },
        }
        validator.validate(future)
        with self.assertRaises(ValueError):
            Fill(
                fill_id=future["fill_id"],
                intent_id=future["intent_id"],
                quantity=future["quantity"],
                price=future["price"],
                timestamp=datetime(2026, 9, 26, tzinfo=UTC),
                evidence_kind=FillEvidenceKind.SIMULATED_EXECUTION,
                price_source=FillPriceSource(
                    source_kind=FillPriceSourceKind.SIMULATED_EXECUTABLE_BOOK,
                    observed_at=datetime(2026, 9, 27, tzinfo=UTC),
                    reference="future-book-snapshot",
                ),
            )


if __name__ == "__main__":
    unittest.main()
