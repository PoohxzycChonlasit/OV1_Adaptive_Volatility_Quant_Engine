from __future__ import annotations

import json
import re
import unittest
from datetime import UTC, datetime
from pathlib import Path
from typing import ClassVar

from jsonschema import Draft202012Validator, FormatChecker  # type: ignore[import-untyped]
from pydantic import ValidationError

from ov1.market.deribit.truth import (
    Fact,
    ObservationSnapshot,
    TruthPack,
    current_facts,
    fact_by_id,
    fact_is_current_verified,
    load_truth_pack,
    validate_observation_capture,
    validate_snapshot_endpoint,
)

ROOT = Path(__file__).resolve().parents[1]
PACK_PATH = ROOT / "configs" / "market_truth" / "deribit_btc_usdc.yaml"
SCHEMA_PATH = ROOT / "schemas" / "deribit_market_truth.schema.json"


class DeribitTruthPackTests(unittest.TestCase):
    pack: ClassVar[TruthPack]

    @classmethod
    def setUpClass(cls) -> None:
        cls.pack = load_truth_pack(PACK_PATH)

    def test_typed_pack_and_production_observation_files_load(self) -> None:
        self.assertIsInstance(self.pack, TruthPack)
        self.assertEqual(len(self.pack.observation_files), 8)
        self.assertEqual({item.environment for item in self.pack.observation_files}, {"production"})
        self.assertLessEqual(
            max(item.request_count_in_capture for item in self._load_snapshots()), 20
        )

    def _load_snapshots(self) -> list[ObservationSnapshot]:
        snapshots = []
        for ref in self.pack.observation_files:
            raw = json.loads((ROOT / Path(*Path(ref.file_path).parts)).read_text(encoding="utf-8"))
            raw["observed_at_utc"] = datetime.fromisoformat(
                raw["observed_at_utc"].replace("Z", "+00:00")
            )
            snapshots.append(ObservationSnapshot.model_validate(raw))
        return snapshots

    def test_draft_2020_12_schema_validates_truth_and_schema(self) -> None:
        schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
        self.assertEqual(schema["$schema"], "https://json-schema.org/draft/2020-12/schema")
        Draft202012Validator.check_schema(schema)
        Draft202012Validator(schema, format_checker=FormatChecker()).validate(
            json.loads(self.pack.model_dump_json())
        )

    def test_source_registry_and_fact_references_are_integral(self) -> None:
        source_ids = {source.source_id for source in self.pack.sources}
        self.assertEqual(len(source_ids), len(self.pack.sources))
        for source in self.pack.sources:
            self.assertTrue(source.canonical_url.startswith("https://"))
            if source.content_sha256 is not None:
                self.assertRegex(source.content_sha256, re.compile(r"^[0-9a-f]{64}$"))
        for fact in self.pack.facts:
            self.assertTrue(fact.source_ids)
            self.assertLessEqual(set(fact.source_ids), source_ids)

    def test_source_content_hashes_are_sha256_and_missing_hash_is_explicit(self) -> None:
        missing = {
            source.source_id for source in self.pack.sources if source.content_sha256 is None
        }
        self.assertEqual(
            missing,
            {
                "rate_limits",
                "contract_introduction",
                "account_order_limits",
                "public_set_heartbeat",
            },
        )

    def test_approximate_effective_date_preserves_source_precision(self) -> None:
        fact = fact_by_id(self.pack, "settlement.two_stage")
        self.assertIsNone(fact.effective_from_utc)
        self.assertEqual(fact.effective_from_text, "early April 2026")
        self.assertEqual(fact.effective_precision, "approximate_period")
        self.assertFalse(fact_is_current_verified(fact, as_of_utc=datetime.now(UTC)))

    def test_unresolved_facts_and_account_unknowns_are_not_current_verified(self) -> None:
        current_ids = {fact.fact_id for fact in current_facts(self.pack)}
        for fact in self.pack.facts:
            unavailable_states = {
                "CONFLICT_REQUIRES_REVIEW",
                "ACCOUNT_SPECIFIC_UNVERIFIED",
                "UNKNOWN",
                "DYNAMIC_RUNTIME_REQUIRED",
            }
            if fact.verification_state in unavailable_states:
                self.assertNotIn(fact.fact_id, current_ids)
        self.assertIn("fee.daily_option_delivery", {f.fact_id for f in self.pack.facts})

    def test_all_conflicted_facts_reference_real_unresolved_ledger_entries(self) -> None:
        unresolved = {
            item.contradiction_id
            for item in self.pack.contradictions
            if item.resolution_status == "UNRESOLVED"
        }
        for fact in self.pack.facts:
            if fact.verification_state == "CONFLICT_REQUIRES_REVIEW":
                self.assertTrue(fact.contradiction_ids)
                self.assertTrue(set(fact.contradiction_ids) <= unresolved)

    def test_private_methods_and_credentials_are_rejected_for_snapshots(self) -> None:
        snapshot = self._load_snapshots()[0].model_dump(mode="python")
        snapshot["method"] = "private/get_positions"
        with self.assertRaises(ValidationError):
            ObservationSnapshot.model_validate(snapshot)
        snapshot = self._load_snapshots()[0].model_dump(mode="python")
        snapshot["request_parameters"] = {"nested": {"access_token": "should-not-be-here"}}
        with self.assertRaises(ValidationError):
            ObservationSnapshot.model_validate(snapshot)

    def test_snapshot_endpoint_must_match_versioned_environment_fact(self) -> None:
        snapshot = self._load_snapshots()[0]
        wrong_endpoint = snapshot.model_copy(
            update={"endpoint": "https://not-deribit.invalid/api/v2"}
        )
        with self.assertRaises(ValueError):
            validate_snapshot_endpoint(wrong_endpoint, self.pack)

    def test_price_types_and_book_sample_are_not_equated(self) -> None:
        book = fact_by_id(self.pack, "option.orderbook_sample").value
        assert isinstance(book, dict)
        self.assertNotEqual(book["mark"], (book["bid"] + book["ask"]) / 2)
        self.assertNotEqual(book["mark"], book["last"])
        self.assertNotIn("fill_price", book)

    def test_expiry_future_and_option_units_are_distinct(self) -> None:
        option = fact_by_id(self.pack, "option.contract_size")
        future = fact_by_id(self.pack, "option.expiry_future").value
        assert isinstance(future, dict)
        self.assertEqual(option.value, 1)
        self.assertEqual(future["future_contract_size_btc"], 0.0001)
        self.assertEqual(future["same_expiration_timestamp_ms"], 1790496000000)

    def test_current_facts_as_of_respects_exact_effective_windows(self) -> None:
        as_of = datetime(2026, 9, 26, tzinfo=UTC)
        ids = {fact.fact_id for fact in current_facts(self.pack, as_of_utc=as_of)}
        self.assertIn("rulebook.scope", ids)
        self.assertNotIn("settlement.two_stage", ids)

    def test_invalid_account_verification_state_is_rejected(self) -> None:
        raw = fact_by_id(self.pack, "account.fee_tier").model_dump(mode="python")
        raw["verification_state"] = "DOCUMENTED_CURRENT"
        with self.assertRaises(ValidationError):
            Fact.model_validate(raw)

    def test_observation_method_allowlist_and_request_budget(self) -> None:
        snapshots = self._load_snapshots()
        self.assertEqual(
            {item.method for item in snapshots},
            {
                "public/get_time",
                "public/status",
                "public/get_index_price",
                "public/get_instruments",
                "public/get_instrument",
                "public/get_order_book",
            },
        )
        self.assertEqual({item.request_count_in_capture for item in snapshots}, {8})
        self.assertEqual(
            sorted(item.request_sequence_in_capture for item in snapshots),
            list(range(1, 9)),
        )
        broken = [
            *snapshots[:-1],
            snapshots[-1].model_copy(update={"request_sequence_in_capture": 7}),
        ]
        with self.assertRaises(ValueError):
            validate_observation_capture(broken)

    def test_unresolved_account_fields_are_explicit(self) -> None:
        ids = {
            fact.fact_id
            for fact in self.pack.facts
            if fact.verification_state == "ACCOUNT_SPECIFIC_UNVERIFIED"
        }
        self.assertTrue(
            {
                "account.actual_margin_mode",
                "account.fee_tier",
                "account.api_limits",
                "account.api_permissions",
                "account.balance_equity",
                "account.positions",
                "account.subaccount_configuration",
            }
            <= ids
        )

    def test_pack_rejects_duplicate_fact_ids(self) -> None:
        raw = self.pack.model_dump(mode="python")
        raw["facts"] = [*raw["facts"], raw["facts"][0]]
        with self.assertRaises(ValidationError):
            TruthPack.model_validate(raw)

    def test_fact_values_reject_nonfinite_numbers_recursively(self) -> None:
        raw = fact_by_id(self.pack, "option.orderbook_sample").model_dump(mode="python")
        raw["value"] = {"book": [float("nan")]}
        with self.assertRaises(ValidationError):
            Fact.model_validate(raw)


if __name__ == "__main__":
    unittest.main()
