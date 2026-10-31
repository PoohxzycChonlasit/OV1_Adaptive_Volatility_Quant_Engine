from __future__ import annotations

import hashlib
import json
import re
import unittest
from datetime import UTC, datetime, timedelta
from decimal import Decimal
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
from tools.market_truth.deribit_truth_report import validate_pack as build_truth_reports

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
        self.assertEqual(self.pack.schema_version, "2.0.0")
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
                "fees_r1_recheck",
                "linear_usdc_options_r2_recheck",
                "api_guidance_r2_recheck",
                "public_get_instrument_r2_recheck",
                "fees_20261007",
                "linear_usdc_options_20261007",
                "linear_futures_20261007",
                "contract_introduction_20261007",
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
        self.assertIn("fee.daily_option_delivery_current", current_ids)

    def test_every_runtime_fact_has_a_temporal_class(self) -> None:
        runtime_facts = [fact for fact in self.pack.facts if fact.runtime_observation_ids]
        self.assertEqual(len(runtime_facts), 15)
        self.assertTrue(all(fact.temporal_class != "STATIC_VERSIONED" for fact in runtime_facts))
        self.assertEqual(
            {fact.temporal_class for fact in runtime_facts},
            {"POINT_IN_TIME", "STRUCTURAL_RUNTIME_CONFIRMATION"},
        )

    def test_superseded_fact_is_never_current(self) -> None:
        raw = fact_by_id(self.pack, "option.product_contract").model_dump(mode="python")
        raw["fact_id"] = "test.superseded"
        raw["verification_state"] = "HISTORICAL_SUPERSEDED"
        raw["runtime_observation_ids"] = []
        raw["temporal_class"] = "STATIC_VERSIONED"
        raw["freshness_ttl_seconds"] = None
        fact = Fact.model_validate(raw)
        self.assertFalse(fact_is_current_verified(fact, as_of_utc=datetime.now(UTC)))

    def test_point_observation_is_current_only_at_capture_and_remains_historical(self) -> None:
        fact = fact_by_id(self.pack, "option.orderbook_sample")
        observation = next(
            item
            for item in self.pack.observation_files
            if item.observation_id == fact.runtime_observation_ids[0]
        )
        observed_at = observation.observed_at_utc
        observation_times = {observation.observation_id: observed_at}

        self.assertTrue(
            fact_is_current_verified(
                fact, as_of_utc=observed_at, observation_times=observation_times
            )
        )
        self.assertFalse(
            fact_is_current_verified(
                fact,
                as_of_utc=observed_at + timedelta(microseconds=1),
                observation_times=observation_times,
            )
        )
        self.assertFalse(
            fact_is_current_verified(
                fact,
                as_of_utc=observed_at - timedelta(microseconds=1),
                observation_times=observation_times,
            )
        )
        self.assertFalse(fact_is_current_verified(fact, as_of_utc=observed_at))

        historical = fact_by_id(self.pack, "option.orderbook_sample")
        self.assertEqual(historical.value, fact.value)
        self.assertEqual(historical.runtime_observation_ids, [observation.observation_id])

    def test_ttl_bounded_fact_requires_and_obeys_explicit_window(self) -> None:
        source = fact_by_id(self.pack, "option.index_runtime")
        observed_at = next(
            item.observed_at_utc
            for item in self.pack.observation_files
            if item.observation_id == source.runtime_observation_ids[0]
        )
        raw = source.model_dump(mode="python")
        raw["fact_id"] = "test.ttl_bounded"
        raw["temporal_class"] = "TTL_BOUNDED"
        raw["freshness_ttl_seconds"] = 10
        fact = Fact.model_validate(raw)
        observation_times = {source.runtime_observation_ids[0]: observed_at}

        self.assertTrue(
            fact_is_current_verified(
                fact, as_of_utc=observed_at, observation_times=observation_times
            )
        )
        self.assertTrue(
            fact_is_current_verified(
                fact,
                as_of_utc=observed_at + timedelta(seconds=10),
                observation_times=observation_times,
            )
        )
        self.assertFalse(
            fact_is_current_verified(
                fact,
                as_of_utc=observed_at + timedelta(seconds=10, microseconds=1),
                observation_times=observation_times,
            )
        )

    def test_historical_only_fact_never_resolves_as_current(self) -> None:
        source = fact_by_id(self.pack, "option.index_runtime")
        observed_at = next(
            item.observed_at_utc
            for item in self.pack.observation_files
            if item.observation_id == source.runtime_observation_ids[0]
        )
        raw = source.model_dump(mode="python")
        raw["fact_id"] = "test.historical_only"
        raw["temporal_class"] = "HISTORICAL_ONLY"
        fact = Fact.model_validate(raw)

        self.assertFalse(
            fact_is_current_verified(
                fact,
                as_of_utc=observed_at,
                observation_times={source.runtime_observation_ids[0]: observed_at},
            )
        )

    def test_old_structural_runtime_confirmation_does_not_expire_documented_fact(self) -> None:
        fact = fact_by_id(self.pack, "option.product_contract")
        observation_times = {
            item.observation_id: item.observed_at_utc for item in self.pack.observation_files
        }
        later = max(observation_times.values()) + timedelta(days=365)

        self.assertTrue(
            fact_is_current_verified(fact, as_of_utc=later, observation_times=observation_times)
        )
        self.assertIn(
            fact.fact_id, {item.fact_id for item in current_facts(self.pack, as_of_utc=later)}
        )

    def test_documented_minimum_order_size_stays_current_after_sample_expires(self) -> None:
        minimum = fact_by_id(self.pack, "option.minimum_order_size")
        sample = fact_by_id(self.pack, "option.minimum_trade_amount_observation")
        observation = next(
            item
            for item in self.pack.observation_files
            if item.observation_id == "prod_primary_option_metadata"
        )
        later = observation.observed_at_utc + timedelta(days=365)
        current_ids = {item.fact_id for item in current_facts(self.pack, as_of_utc=later)}

        self.assertEqual(minimum.temporal_class, "STATIC_VERSIONED")
        self.assertEqual(minimum.verification_state, "DOCUMENTED_CURRENT")
        self.assertTrue(fact_is_current_verified(minimum, as_of_utc=later))
        self.assertFalse(fact_is_current_verified(sample, as_of_utc=later))
        self.assertIn(minimum.fact_id, current_ids)
        self.assertNotIn(sample.fact_id, current_ids)

    def test_minimum_trade_amount_sample_expires_but_remains_historical(self) -> None:
        sample = fact_by_id(self.pack, "option.minimum_trade_amount_observation")
        observation = next(
            item
            for item in self.pack.observation_files
            if item.observation_id == sample.runtime_observation_ids[0]
        )
        observation_times = {observation.observation_id: observation.observed_at_utc}

        self.assertTrue(
            fact_is_current_verified(
                sample,
                as_of_utc=observation.observed_at_utc,
                observation_times=observation_times,
            )
        )
        self.assertFalse(
            fact_is_current_verified(
                sample,
                as_of_utc=observation.observed_at_utc + timedelta(microseconds=1),
                observation_times=observation_times,
            )
        )
        historical = fact_by_id(self.pack, "option.minimum_trade_amount_observation")
        self.assertEqual(historical.value, 0.01)
        self.assertEqual(historical.unit, "BTC underlying quantity")
        self.assertEqual(historical.runtime_observation_ids, [observation.observation_id])

    def test_minimum_order_native_unit_and_contract_size_are_separate(self) -> None:
        minimum = fact_by_id(self.pack, "option.minimum_order_size")
        contract_size = fact_by_id(self.pack, "option.contract_size")

        self.assertEqual(minimum.value, 0.01)
        self.assertEqual(minimum.unit, "contract")
        self.assertEqual(contract_size.value, 1)
        self.assertEqual(contract_size.unit, "BTC per contract")
        self.assertEqual(contract_size.temporal_class, "STRUCTURAL_RUNTIME_CONFIRMATION")
        self.assertNotIn("prod_primary_option_metadata", minimum.runtime_observation_ids)
        self.assertEqual(
            Decimal(str(minimum.value)) * Decimal(str(contract_size.value)),
            Decimal("0.01"),
        )

    def test_minimum_size_rule_does_not_supply_increment_semantics(self) -> None:
        minimum = fact_by_id(self.pack, "option.minimum_order_size")
        sample = fact_by_id(self.pack, "option.minimum_trade_amount_observation")

        self.assertEqual(minimum.source_ids, ["linear_usdc_options_r2_recheck"])
        self.assertNotIn("increment", minimum.basis.casefold())
        self.assertNotIn("step size", minimum.basis.casefold())
        self.assertIn("public_get_instrument_r2_recheck", sample.source_ids)
        self.assertIn("quantity increment", sample.basis)
        self.assertEqual(sample.temporal_class, "POINT_IN_TIME")

    def test_bounded_same_class_samples_remain_point_in_time(self) -> None:
        for fact_id in (
            "option.expiration_timestamp",
            "option.tick_sample_other_strike",
            "option.sample_other_expiry",
            "option.expiry_future",
        ):
            with self.subTest(fact_id=fact_id):
                self.assertEqual(fact_by_id(self.pack, fact_id).temporal_class, "POINT_IN_TIME")

    def test_runtime_fact_without_freshness_class_or_ttl_is_rejected(self) -> None:
        raw = fact_by_id(self.pack, "option.index_runtime").model_dump(mode="python")
        raw.pop("temporal_class")
        raw.pop("freshness_ttl_seconds")
        with self.assertRaises(ValidationError):
            Fact.model_validate(raw)

        raw["temporal_class"] = "TTL_BOUNDED"
        with self.assertRaises(ValidationError):
            Fact.model_validate(raw)

    def test_stale_runtime_fact_does_not_inflate_current_count(self) -> None:
        fact = fact_by_id(self.pack, "option.orderbook_sample")
        observation = next(
            item
            for item in self.pack.observation_files
            if item.observation_id == fact.runtime_observation_ids[0]
        )
        at_capture = len(current_facts(self.pack, as_of_utc=observation.observed_at_utc))
        after_capture = len(
            current_facts(
                self.pack,
                as_of_utc=observation.observed_at_utc + timedelta(microseconds=1),
            )
        )
        self.assertIn(
            fact.fact_id,
            {
                item.fact_id
                for item in current_facts(self.pack, as_of_utc=observation.observed_at_utc)
            },
        )
        self.assertNotIn(
            fact.fact_id,
            {
                item.fact_id
                for item in current_facts(
                    self.pack,
                    as_of_utc=observation.observed_at_utc + timedelta(microseconds=1),
                )
            },
        )
        self.assertGreater(at_capture, after_capture)

    def test_derived_report_count_matches_current_fact_resolver(self) -> None:
        _, report = build_truth_reports()
        self.assertEqual(report["current_verified_fact_count"], len(current_facts(self.pack)))

    def test_vip7_scope_exception_and_fee_facts_do_not_leak_into_owner_fees(self) -> None:
        facts = {fact.fact_id: fact_by_id(self.pack, fact.fact_id) for fact in self.pack.facts}
        standard = facts["fee.standard_option"]
        cap = facts["fee.option_cap"]
        non_daily_delivery = facts["fee.usdc_linear_delivery"]
        daily_delivery = facts["fee.daily_option_delivery"]
        current_daily_delivery = facts["fee.daily_option_delivery_current"]
        vip7 = facts["fee.vip7_options_settlement_waiver"]
        owner_tier = facts["account.fee_tier"]
        owner_trade = facts["fee.account_effective_trading"]
        owner_delivery = facts["fee.account_effective_delivery"]
        assert isinstance(non_daily_delivery.value, dict)
        assert isinstance(vip7.value, dict)
        discount_rules = facts["fee.discounts"].value
        assert isinstance(discount_rules, dict)
        assert isinstance(owner_trade.value, dict)
        assert isinstance(owner_delivery.value, dict)

        self.assertEqual(standard.value, {"maker": 3, "taker": 3})
        self.assertEqual(cap.value, 0.125)
        self.assertEqual(non_daily_delivery.value["rate"], 0.00015)
        self.assertEqual(non_daily_delivery.value["cap"], 0.125)
        self.assertIn("non-daily", non_daily_delivery.product_scope)
        self.assertEqual(daily_delivery.verification_state, "HISTORICAL_SUPERSEDED")
        self.assertEqual(current_daily_delivery.verification_state, "DOCUMENTED_CURRENT")
        self.assertEqual(
            current_daily_delivery.product_scope,
            "Daily BTC Linear USDC Options expiry",
        )
        assert isinstance(current_daily_delivery.value, dict)
        self.assertEqual(
            current_daily_delivery.value["status"],
            "CURRENT_BTC_USDC_DAILY_DELIVERY_FEE_APPLIES",
        )
        self.assertEqual(current_daily_delivery.value["base_rate"], 0.00015)
        self.assertEqual(current_daily_delivery.value["cap_fraction"], 0.125)
        self.assertEqual(
            current_daily_delivery.value["btc_contract_multiplier_btc_per_contract"], 1
        )
        self.assertEqual(vip7.value["tier"], "VIP7")
        self.assertEqual(vip7.value["options_settlement_fee_waiver"], "full")
        self.assertEqual(vip7.account_scope, "venue_general")
        rechecked_source = next(
            source for source in self.pack.sources if source.source_id == "fees_r1_recheck"
        )
        self.assertEqual(
            rechecked_source.retrieved_at_utc,
            datetime(2026, 9, 26, 18, 57, 46, tzinfo=UTC),
        )
        self.assertIsNone(rechecked_source.content_sha256)
        self.assertTrue(discount_rules["volume_discount_precedence_when_both_eligible"])
        self.assertIn(vip7.fact_id, {fact.fact_id for fact in current_facts(self.pack)})
        self.assertEqual(owner_tier.verification_state, "ACCOUNT_SPECIFIC_UNVERIFIED")
        self.assertEqual(owner_trade.verification_state, "ACCOUNT_SPECIFIC_UNVERIFIED")
        self.assertEqual(owner_delivery.verification_state, "ACCOUNT_SPECIFIC_UNVERIFIED")
        current_ids = {fact.fact_id for fact in current_facts(self.pack)}
        self.assertTrue(
            {
                standard.fact_id,
                cap.fact_id,
                non_daily_delivery.fact_id,
                current_daily_delivery.fact_id,
                vip7.fact_id,
            }
            <= current_ids
        )
        self.assertTrue(
            {
                owner_tier.fact_id,
                owner_trade.fact_id,
                owner_delivery.fact_id,
                daily_delivery.fact_id,
            }.isdisjoint(current_ids)
        )
        self.assertEqual(
            discount_rules["general_discount_applies_to"],
            "regular_trading_fees",
        )
        self.assertEqual(
            owner_trade.value["status"],
            "unverified; no effective trade-fee schedule resolved",
        )
        self.assertIn("owner tier unknown", owner_delivery.value["status"])

        relation = self.pack.scope_exceptions[0]
        self.assertEqual(relation.relationship_type, "SCOPE_EXCEPTION")
        self.assertEqual(relation.general_rule_fact_id, "fee.discounts")
        self.assertEqual(relation.exception_fact_id, vip7.fact_id)
        self.assertEqual(relation.tier, "VIP7")
        self.assertIn("fees_r1_recheck", relation.source_ids)
        tier_coverage = next(
            item
            for item in self.pack.coverage_matrix
            if item.category == "published_fee_tier_rules"
        )
        base_coverage = next(
            item for item in self.pack.coverage_matrix if item.category == "published_base_fees"
        )
        delivery_coverage = next(
            item
            for item in self.pack.coverage_matrix
            if item.category == "non_daily_delivery_settlement_fees"
        )
        self.assertTrue(tier_coverage.current_consumer_ready)
        self.assertTrue(base_coverage.current_consumer_ready)
        self.assertTrue(delivery_coverage.current_consumer_ready)
        daily_coverage = next(
            item
            for item in self.pack.coverage_matrix
            if item.category == "daily_option_fee_ambiguity"
        )
        owner_coverage = next(
            item for item in self.pack.coverage_matrix if item.category == "owner_effective_fees"
        )
        self.assertTrue(daily_coverage.current_consumer_ready)
        self.assertFalse(daily_coverage.blocker)
        self.assertFalse(owner_coverage.current_consumer_ready)

    def test_daily_delivery_source_time_is_separate_from_exchange_effectivity(self) -> None:
        daily = fact_by_id(self.pack, "fee.daily_option_delivery_current")
        assert isinstance(daily.value, dict)
        self.assertIsNone(daily.effective_from_utc)
        self.assertIsNone(daily.effective_from_text)
        self.assertEqual(daily.effective_precision, "not_stated")
        self.assertIsNone(daily.value["true_exchange_effective_from_utc"])
        self.assertIsNone(daily.value["true_exchange_effective_from_text"])
        self.assertEqual(
            daily.value["valid_for_research_decisions_on_or_after_utc"],
            "2026-10-07T03:13:52Z",
        )
        self.assertEqual(
            daily.value["valid_for_option_expiries_after_utc"],
            "2026-10-07T03:13:52Z",
        )
        self.assertEqual(
            daily.value["durable_evidence_commit_sha"],
            "0f74498bd82376038f32f5acad3f2ab3d712fceb",
        )
        fees_source = next(
            source for source in self.pack.sources if source.source_id == "fees_20261007"
        )
        product_source = next(
            source
            for source in self.pack.sources
            if source.source_id == "linear_usdc_options_20261007"
        )
        self.assertEqual(fees_source.published_at_or_updated_at, "2026-09-25 10:24 UTC")
        self.assertEqual(product_source.published_at_or_updated_at, "2026-09-15 10:24 UTC")
        self.assertEqual(
            daily.retrieved_at_utc,
            datetime(2026, 10, 7, 3, 12, 43, tzinfo=UTC),
        )
        self.assertIsNone(fees_source.content_sha256)
        self.assertIsNone(product_source.content_sha256)
        self.assertEqual(daily.supersedes, ["fee.daily_option_delivery"])
        contradiction = next(
            item
            for item in self.pack.contradictions
            if item.contradiction_id == "fee_daily_usdc_option_delivery"
        )
        self.assertEqual(contradiction.resolution_status, "RESOLVED_WITH_REMAINDER")
        self.assertTrue(contradiction.blocking)
        self.assertEqual(
            contradiction.blocking_for,
            ["historical_daily_expiry_fee_research_before_evidence_boundary"],
        )

    def test_snapshot_file_normalized_hash_and_response_hash_scope_are_truthful(self) -> None:
        snapshots = self._load_snapshots()
        refs = {item.observation_id: item for item in self.pack.observation_files}
        for snapshot in snapshots:
            ref = refs[snapshot.observation_id]
            path = ROOT / Path(*Path(ref.file_path).parts)
            self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), ref.file_sha256)
            self.assertEqual(snapshot.file_hash_type, "SNAPSHOT_FILE_HASH")
            self.assertEqual(snapshot.normalized_payload_hash_type, "NORMALIZED_PAYLOAD_HASH")
            self.assertEqual(snapshot.normalized_payload_sha256, ref.normalized_payload_sha256)
            self.assertEqual(snapshot.response_hash_type, "CAPTURE_RECORDED_RESPONSE_HASH")
            self.assertEqual(
                snapshot.response_hash_reproducibility,
                "NOT_INDEPENDENTLY_RECOMPUTABLE_FROM_STORED_ARTIFACTS",
            )
            self.assertNotIn("FULL_RESPONSE_HASH_VERIFIED", snapshot.model_dump_json())
            self.assertNotIn("raw_response", snapshot.model_dump(mode="python"))

        unsafe = snapshots[0].model_dump(mode="python")
        unsafe["response_hash_scope"] = "FULL_RESPONSE_HASH_VERIFIED"
        with self.assertRaises(ValidationError):
            ObservationSnapshot.model_validate(unsafe)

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
