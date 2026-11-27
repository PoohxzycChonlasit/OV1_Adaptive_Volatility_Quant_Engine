from __future__ import annotations

import json
import unittest
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal, localcontext
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from ov1.market.deribit import delivery_prices as delivery_module
from ov1.market.deribit.delivery_prices import (
    DeliveryPriceEvidenceConflict,
    DeliveryPriceEvidenceError,
    OfficialDeliveryPriceOutcome,
    _match_delivery_event_date,
    _parse_event_date,
    _validate_product_mapping,
    ensure_no_official_delivery_price_conflicts,
    load_official_delivery_price_outcome,
    raise_delivery_value_conflict,
    require_official_delivery_price_outcome,
)
from ov1.market.normalize import ReplayCursorValidationError
from ov1.quant.contracts import causal_identity
from ov1.quant.forecasting import physical as physical_module
from ov1.quant.forecasting.physical import (
    DeliveryPricePStarError,
    SyntheticDeliveryPriceReturnPair,
    capture_btc_usdc_decision_reference,
    estimate_official_delivery_price_pstar,
    estimate_synthetic_delivery_price_pstar_for_test,
    require_authoritative_btc_usdc_decision_reference,
    require_authoritative_delivery_price_pstar,
    synthetic_btc_usdc_decision_reference_for_test,
    synthetic_delivery_return_pair_for_test,
    synthetic_delivery_return_pair_from_official_outcome_for_test,
)
from tests.quant_fixtures import verified_index_replay

ROOT = Path(__file__).resolve().parents[1]
DELIVERY_EVIDENCE_DIR = ROOT / "evidence/OV1-000B/delivery_price_public_probe/20261006T145351Z"
AUTHORITY_PATH = DELIVERY_EVIDENCE_DIR / "delivery_price_authority_decision.json"
EXPIRY_2026_10_05_MS = int(datetime(2026, 10, 5, 8, tzinfo=UTC).timestamp() * 1000)
EXPIRY_2026_10_08_MS = int(datetime(2026, 10, 8, 8, tzinfo=UTC).timestamp() * 1000)
RETRIEVAL = datetime(2026, 10, 6, 14, 54, 47, 28_799, tzinfo=UTC)
DURABLE = datetime(2026, 10, 6, 15, 28, 3, tzinfo=UTC)


def _official_outcome(expiry_ms: int = EXPIRY_2026_10_05_MS) -> OfficialDeliveryPriceOutcome:
    return load_official_delivery_price_outcome(
        ROOT,
        expiration_timestamp_ms=expiry_ms,
    )


class OfficialDeliveryOutcomeTests(unittest.TestCase):
    def test_valid_btc_usdc_row_mints_hash_bound_official_outcome(self) -> None:
        outcome = _official_outcome()
        self.assertEqual(outcome.index_name, "btc_usdc")
        self.assertEqual(outcome.delivery_price, Decimal("86249.1"))
        self.assertEqual(outcome.expiry_utc, datetime(2026, 10, 5, 8, tzinfo=UTC))
        self.assertEqual(outcome.event_date, date(2026, 10, 5))
        self.assertEqual(outcome.event_date_match_policy, "PRODUCT_EXPIRY_BOUND_EVENT_DATE_MATCH")
        self.assertEqual(outcome.price_unit, "USDC_PER_BTC")
        self.assertEqual(outcome.payout_currency, "USDC")
        self.assertEqual(
            outcome.outcome_identity,
            require_official_delivery_price_outcome(outcome).outcome_identity,
        )

    def test_btc_usd_is_not_an_accepted_substitute(self) -> None:
        with self.assertRaisesRegex(DeliveryPriceEvidenceError, "index_name=btc_usdc"):
            load_official_delivery_price_outcome(
                ROOT,
                expiration_timestamp_ms=EXPIRY_2026_10_05_MS,
                index_name="btc_usd",
            )

    def test_missing_exact_event_date_fails_without_interpolation(self) -> None:
        missing_expiry = (
            1_790_496_000_000  # captured product sample: 27SEP26, absent from the five-row response
        )
        with self.assertRaisesRegex(DeliveryPriceEvidenceError, "no btc_usdc delivery-price row"):
            _official_outcome(missing_expiry)

    def test_malformed_delivery_event_date_fails_closed(self) -> None:
        with self.assertRaisesRegex(DeliveryPriceEvidenceError, "malformed"):
            _parse_event_date("2026-10-5")

    def test_duplicate_date_fails_closed(self) -> None:
        rows = (
            (date(2026, 10, 5), Decimal("86249.10")),
            (date(2026, 10, 5), Decimal("86249.11")),
        )
        with self.assertRaisesRegex(DeliveryPriceEvidenceError, "duplicate"):
            _match_delivery_event_date(rows, date(2026, 10, 5))

    def test_response_order_does_not_affect_explicit_date_join(self) -> None:
        rows = (
            (date(2026, 10, 4), Decimal("84977.42")),
            (date(2026, 10, 5), Decimal("86249.10")),
            (date(2026, 10, 6), Decimal("85481.74")),
        )
        self.assertEqual(_match_delivery_event_date(rows, date(2026, 10, 5)), Decimal("86249.10"))
        self.assertEqual(
            _match_delivery_event_date(tuple(reversed(rows)), date(2026, 10, 5)),
            Decimal("86249.10"),
        )

    def test_non_daily_or_wrong_expiry_time_is_unsupported(self) -> None:
        non_daily = 1_791_158_400_000 + 60_000
        with self.assertRaisesRegex(DeliveryPriceEvidenceError, "08:00:00 UTC"):
            _official_outcome(non_daily)

    def test_raw_response_hash_mismatch_fails(self) -> None:
        original = delivery_module._read_bytes

        def altered(path: Path, root: Path) -> bytes:
            body = original(path, root)
            return (
                body + b" " if path.name == "btc_usdc.query.offset0.count5.response.bin" else body
            )

        with (
            patch.object(delivery_module, "_read_bytes", side_effect=altered),
            self.assertRaisesRegex(DeliveryPriceEvidenceError, "hash linkage"),
        ):
            _official_outcome()

    def test_linked_evidence_receipt_mismatch_fails(self) -> None:
        original = delivery_module._read_bytes

        def altered(path: Path, root: Path) -> bytes:
            body = original(path, root)
            return body + b" " if path.name == "query_parameter_probe_receipt.json" else body

        with (
            patch.object(delivery_module, "_read_bytes", side_effect=altered),
            self.assertRaises(DeliveryPriceEvidenceError),
        ):
            _official_outcome()

    def test_product_index_mapping_mismatch_fails(self) -> None:
        authority = json.loads(AUTHORITY_PATH.read_text(encoding="utf-8"))
        authority["product_to_series"]["series"] = "btc_usd"
        with self.assertRaisesRegex(DeliveryPriceEvidenceError, "not btc_usdc"):
            _validate_product_mapping(ROOT, authority)

    def test_product_expiry_observations_must_match_authority_mapping(self) -> None:
        authority = json.loads(AUTHORITY_PATH.read_text(encoding="utf-8"))
        for key in ("sample_option", "matching_future"):
            authority["product_to_series"][key]["expiration_timestamp_ms"] += 86_400_000
        with self.assertRaisesRegex(DeliveryPriceEvidenceError, "authority receipt"):
            _validate_product_mapping(ROOT, authority)

    def test_outcome_availability_uses_later_retrieval_or_durable_time(self) -> None:
        outcome = _official_outcome()
        self.assertEqual(outcome.retrieval_completed_utc, RETRIEVAL)
        self.assertEqual(outcome.durable_evidence_available_utc, DURABLE)
        self.assertEqual(outcome.availability_time_utc, DURABLE)
        self.assertGreater(outcome.availability_time_utc, outcome.expiry_utc)

    def test_availability_is_not_backdated_to_expiry(self) -> None:
        outcome = _official_outcome()
        self.assertNotEqual(outcome.availability_time_utc, outcome.expiry_utc)
        self.assertEqual(outcome.truth_pack_version, "OV1-DERIBIT-2026-10-07.1")

    def test_conflicting_later_value_raises_typed_evidence_conflict(self) -> None:
        with self.assertRaises(DeliveryPriceEvidenceConflict):
            raise_delivery_value_conflict(
                index_name="btc_usdc",
                event_date=date(2026, 10, 5),
                prior_price=Decimal("86249.10"),
                later_price=Decimal("86249.11"),
                prior_identity="response-a",
                later_identity="response-b",
            )

    def test_identical_retained_values_are_not_reported_as_value_conflicts(self) -> None:
        raise_delivery_value_conflict(
            index_name="btc_usdc",
            event_date=date(2026, 10, 5),
            prior_price=Decimal("86249.10"),
            later_price=Decimal("86249.10"),
        )

    def test_same_attested_outcome_can_be_reconciled_without_conflict(self) -> None:
        outcome = _official_outcome()
        ensure_no_official_delivery_price_conflicts((outcome, outcome))

    def test_public_constructor_cannot_mint_outcome_from_caller_numbers(self) -> None:
        with self.assertRaisesRegex(TypeError, "minted from verified source evidence"):
            OfficialDeliveryPriceOutcome(delivery_price=Decimal("1"))  # type: ignore[call-arg]

    def test_mutated_outcome_loses_its_attestation(self) -> None:
        outcome = _official_outcome()
        object.__setattr__(outcome, "delivery_price", Decimal("1"))
        with self.assertRaisesRegex(TypeError, "mint authority"):
            require_official_delivery_price_outcome(outcome)


class DeliveryPricePStarTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.outcome = _official_outcome()

    def _valid_prior_pair(self) -> SyntheticDeliveryPriceReturnPair:
        decision = datetime(2026, 10, 4, 9, tzinfo=UTC)
        expiry = datetime(2026, 10, 5, 8, tzinfo=UTC)
        return synthetic_delivery_return_pair_from_official_outcome_for_test(
            synthetic_btc_usdc_decision_reference_for_test(
                dataset_identity="SYNTHETIC_TEST_ONLY:decision-fixture-a",
                decision_time_utc=decision,
                target_expiry_utc=expiry,
                reference_price=Decimal("80000"),
                source_record_id="synthetic-index-record-a",
            ),
            self.outcome,
        )

    @staticmethod
    def _next_daily_expiry_timestamp_ms(decision_time_utc: datetime) -> int:
        expiry = decision_time_utc.replace(hour=8, minute=0, second=0, microsecond=0)
        if expiry <= decision_time_utc:
            expiry += timedelta(days=1)
        return int(expiry.timestamp() * 1000)

    def test_decision_reference_uses_replay_index_and_snapshots_nested_identity(self) -> None:
        decision = datetime.now(UTC) + timedelta(days=1)
        expiry_ms = self._next_daily_expiry_timestamp_ms(decision)
        with TemporaryDirectory(prefix="ov1-delivery-reference-") as temporary:
            replay, view = verified_index_replay(
                Path(temporary),
                "fixture-delivery-reference",
                ((decision, 85_000.0, "continuity-reference", "ws-reference"),),
                view_at_last_observation=True,
            )
            identity = causal_identity(view)
            self.assertEqual(replay.current_arrival_sequence, view.arrival_sequence)
            self.assertLess(view.arrival_sequence, replay.final_arrival_sequence)
            self.assertEqual(
                max(record.raw_record_sequence for record in view.records),
                view.arrival_sequence,
            )
            self.assertEqual(identity.observed_cutoff_utc, decision)
            self.assertTrue(
                all(record.available_to_strategy_time <= decision for record in view.records)
            )
            reference = capture_btc_usdc_decision_reference(
                replay,
                view,
                decision_time_utc=decision,
                target_expiry_timestamp_ms=expiry_ms,
            )
        self.assertEqual(reference.reference_type, "DERIBIT_BTC_USDC_INDEX_PRICE")
        self.assertEqual(reference.reference_price_unit, "USDC_PER_BTC")
        self.assertEqual(reference.index_name, "btc_usdc")
        self.assertEqual(reference.reference_price, Decimal("85000.0"))
        self.assertEqual(reference.reference_available_utc, decision)
        self.assertEqual(reference.data_identity, identity)
        self.assertTrue(reference.source_record_id)
        object.__setattr__(reference.data_identity, "prefix_sha256", "0" * 64)
        with self.assertRaisesRegex(TypeError, "mint authority"):
            require_authoritative_btc_usdc_decision_reference(reference)

    def test_future_index_in_authoritative_view_cannot_hide_behind_older_eligible_index(
        self,
    ) -> None:
        decision = datetime.now(UTC) + timedelta(days=1)
        later_observation = decision + timedelta(seconds=1)
        expiry_ms = self._next_daily_expiry_timestamp_ms(decision)
        with TemporaryDirectory(prefix="ov1-delivery-future-reference-") as temporary:
            replay, view = verified_index_replay(
                Path(temporary),
                "fixture-delivery-future-reference",
                (
                    (decision, 85_000.0, "continuity-reference", "ws-reference"),
                    (later_observation, 86_000.0, "continuity-reference", "ws-reference"),
                ),
                view_at_last_observation=True,
            )
            index_records = [
                record
                for record in view.records
                if getattr(record.payload, "index_name", None) == "btc_usdc"
            ]
            self.assertTrue(
                any(record.available_to_strategy_time == decision for record in index_records)
            )
            self.assertTrue(
                any(record.available_to_strategy_time > decision for record in index_records)
            )
            self.assertEqual(causal_identity(view).observed_cutoff_utc, later_observation)
            with self.assertRaisesRegex(
                DeliveryPricePStarError,
                "decision reference view contains information after decision time",
            ):
                capture_btc_usdc_decision_reference(
                    replay,
                    view,
                    decision_time_utc=decision,
                    target_expiry_timestamp_ms=expiry_ms,
                )

    def test_inspection_only_view_cannot_mint_decision_reference(self) -> None:
        decision = datetime.now(UTC) + timedelta(days=1)
        expiry_ms = self._next_daily_expiry_timestamp_ms(decision)
        with TemporaryDirectory(prefix="ov1-delivery-inspection-reference-") as temporary:
            replay, view = verified_index_replay(
                Path(temporary),
                "fixture-delivery-inspection-reference",
                ((decision, 85_000.0, "continuity-reference", "ws-reference"),),
                view_at_last_observation=True,
            )
            inspection = replay.inspect_through(view.arrival_sequence)
            with self.assertRaises(ReplayCursorValidationError):
                capture_btc_usdc_decision_reference(
                    replay,
                    inspection,  # type: ignore[arg-type]
                    decision_time_utc=decision,
                    target_expiry_timestamp_ms=expiry_ms,
                )

    def test_synthetic_reference_cannot_mint_official_return_pair(self) -> None:
        synthetic_reference = synthetic_btc_usdc_decision_reference_for_test(
            dataset_identity="SYNTHETIC_TEST_ONLY:decision-fixture-a",
            decision_time_utc=datetime(2026, 10, 4, 9, tzinfo=UTC),
            target_expiry_utc=datetime(2026, 10, 5, 8, tzinfo=UTC),
            reference_price=Decimal("80000"),
            source_record_id="synthetic-index-record-a",
        )
        with self.assertRaises(TypeError):
            physical_module.build_official_delivery_price_return_pair(  # type: ignore[arg-type]
                synthetic_reference,
                self.outcome,
            )

    def test_official_pstar_rejects_synthetic_reference(self) -> None:
        reference = synthetic_btc_usdc_decision_reference_for_test(
            dataset_identity="SYNTHETIC_TEST_ONLY:current-reference",
            decision_time_utc=datetime(2026, 10, 7, 9, tzinfo=UTC),
            target_expiry_utc=datetime(2026, 10, 8, 8, tzinfo=UTC),
            reference_price=Decimal("100000"),
            source_record_id="synthetic-current-index",
        )
        with self.assertRaises(TypeError):
            estimate_official_delivery_price_pstar(
                reference,  # type: ignore[arg-type]
                (self._valid_prior_pair(),),  # type: ignore[arg-type]
            )

    def test_synthetic_pair_binds_exact_official_outcome_identity(self) -> None:
        pair = self._valid_prior_pair()
        self.assertEqual(pair.outcome_identity, self.outcome.outcome_identity)
        self.assertEqual(pair.decision_reference_source_record_id, "synthetic-index-record-a")
        self.assertEqual(pair.index_name, "btc_usdc")
        self.assertEqual(pair.test_scope, "SYNTHETIC_TEST_ONLY")
        self.assertEqual(pair.target_semantics, physical_module.DELIVERY_PRICE_TARGET_SEMANTICS)

    def test_physical_log_return_uses_index_decision_reference(self) -> None:
        pair = self._valid_prior_pair()
        with localcontext() as context:
            context.prec = 50
            expected = (self.outcome.delivery_price / Decimal("80000")).ln()
        self.assertEqual(pair.physical_log_return, expected)

    def test_prior_available_outcome_enters_later_pstar(self) -> None:
        pair = self._valid_prior_pair()
        distribution = estimate_synthetic_delivery_price_pstar_for_test(
            dataset_identity="SYNTHETIC_TEST_ONLY:current-reference",
            decision_cutoff_utc=datetime(2026, 10, 7, 9, tzinfo=UTC),
            decision_reference_price=Decimal("100000"),
            decision_reference_source_record_id="synthetic-current-index-record",
            target_expiry_utc=datetime(2026, 10, 8, 8, tzinfo=UTC),
            historical_pairs=(pair,),
        )
        self.assertEqual(distribution.authority_scope, "SYNTHETIC_TEST_ONLY")
        self.assertEqual(distribution.sample_count, 1)
        self.assertEqual(distribution.decision_reference_price_unit, "USDC_PER_BTC")
        self.assertEqual(distribution.log_return_unit, "DIMENSIONLESS_LOG_RETURN")
        self.assertEqual(distribution.delivery_price_scenario_unit, "USDC_PER_BTC")
        self.assertEqual(distribution.decimal_precision, 50)
        self.assertEqual(distribution.sample_adequacy, "NOT_ASSESSED")
        self.assertEqual(distribution.included_pair_identities, (pair.pair_identity,))
        self.assertEqual(distribution.horizon_microseconds, 23 * 60 * 60 * 1_000_000)
        expected = Decimal("100000") * self.outcome.delivery_price / Decimal("80000")
        self.assertLess(abs(distribution.delivery_price_scenarios[0] - expected), Decimal("1e-42"))

    def test_outcome_unavailable_at_cutoff_is_excluded(self) -> None:
        pair = synthetic_delivery_return_pair_for_test(
            dataset_identity="SYNTHETIC_TEST_ONLY:late-outcome",
            decision_time_utc=datetime(2026, 10, 4, 9, tzinfo=UTC),
            decision_reference_price=Decimal("80000"),
            target_expiry_utc=datetime(2026, 10, 5, 8, tzinfo=UTC),
            outcome_availability_utc=datetime(2026, 10, 7, 10, tzinfo=UTC),
            delivery_price=Decimal("86249.10"),
        )
        with self.assertRaisesRegex(DeliveryPricePStarError, "no causally available"):
            estimate_synthetic_delivery_price_pstar_for_test(
                dataset_identity="SYNTHETIC_TEST_ONLY:current-reference",
                decision_cutoff_utc=datetime(2026, 10, 7, 9, tzinfo=UTC),
                decision_reference_price=Decimal("100000"),
                decision_reference_source_record_id="current-index",
                target_expiry_utc=datetime(2026, 10, 8, 8, tzinfo=UTC),
                historical_pairs=(pair,),
            )

    def test_own_expiry_outcome_cannot_enter_its_decision_distribution(self) -> None:
        pair = self._valid_prior_pair()
        with self.assertRaisesRegex(DeliveryPricePStarError, "no causally available"):
            estimate_synthetic_delivery_price_pstar_for_test(
                dataset_identity="SYNTHETIC_TEST_ONLY:same-trade",
                decision_cutoff_utc=datetime(2026, 10, 4, 9, tzinfo=UTC),
                decision_reference_price=Decimal("80000"),
                decision_reference_source_record_id="same-trade-reference",
                target_expiry_utc=datetime(2026, 10, 5, 8, tzinfo=UTC),
                historical_pairs=(pair,),
            )

    def test_target_horizon_is_derived_and_not_fixed_at_82800_seconds(self) -> None:
        pair = synthetic_delivery_return_pair_for_test(
            dataset_identity="SYNTHETIC_TEST_ONLY:one-hour-horizon",
            decision_time_utc=datetime(2026, 10, 5, 7, tzinfo=UTC),
            decision_reference_price=Decimal("85000"),
            target_expiry_utc=datetime(2026, 10, 5, 8, tzinfo=UTC),
            outcome_availability_utc=datetime(2026, 10, 6, 15, 28, 3, tzinfo=UTC),
            delivery_price=Decimal("86249.10"),
        )
        distribution = estimate_synthetic_delivery_price_pstar_for_test(
            dataset_identity="SYNTHETIC_TEST_ONLY:later-one-hour-target",
            decision_cutoff_utc=datetime(2026, 10, 7, 7, tzinfo=UTC),
            decision_reference_price=Decimal("90000"),
            decision_reference_source_record_id="current-index",
            target_expiry_utc=datetime(2026, 10, 7, 8, tzinfo=UTC),
            historical_pairs=(pair,),
        )
        self.assertEqual(distribution.horizon_microseconds, 60 * 60 * 1_000_000)

    def test_duplicate_expiry_outcomes_cannot_be_double_weighted(self) -> None:
        original = self._valid_prior_pair()
        conflicting = synthetic_delivery_return_pair_for_test(
            dataset_identity="SYNTHETIC_TEST_ONLY:second-version",
            decision_time_utc=datetime(2026, 10, 4, 9, tzinfo=UTC),
            decision_reference_price=Decimal("80000"),
            target_expiry_utc=datetime(2026, 10, 5, 8, tzinfo=UTC),
            outcome_availability_utc=datetime(2026, 10, 6, 15, 28, 3, tzinfo=UTC),
            delivery_price=Decimal("86249.11"),
        )
        with self.assertRaisesRegex(DeliveryPricePStarError, "reuse one"):
            estimate_synthetic_delivery_price_pstar_for_test(
                dataset_identity="SYNTHETIC_TEST_ONLY:current-reference",
                decision_cutoff_utc=datetime(2026, 10, 7, 9, tzinfo=UTC),
                decision_reference_price=Decimal("100000"),
                decision_reference_source_record_id="current-index",
                target_expiry_utc=datetime(2026, 10, 8, 8, tzinfo=UTC),
                historical_pairs=(original, conflicting),
            )

    def test_point_index_distribution_cannot_be_passed_as_delivery_pstar(self) -> None:
        point_distribution = object()
        with self.assertRaises(TypeError):
            require_authoritative_delivery_price_pstar(point_distribution)

    def test_target_semantics_and_sample_count_do_not_assert_adequacy(self) -> None:
        distribution = estimate_synthetic_delivery_price_pstar_for_test(
            dataset_identity="SYNTHETIC_TEST_ONLY:adequacy",
            decision_cutoff_utc=datetime(2026, 10, 7, 9, tzinfo=UTC),
            decision_reference_price=Decimal("100000"),
            decision_reference_source_record_id="current-index",
            target_expiry_utc=datetime(2026, 10, 8, 8, tzinfo=UTC),
            historical_pairs=(self._valid_prior_pair(),),
        )
        self.assertEqual(
            distribution.model_id, "ov1.physical.official_delivery_price_log_return.v1"
        )
        self.assertEqual(
            distribution.target_semantics, "OFFICIAL_DERIBIT_DELIVERY_PRICE_LOG_RETURN_V1"
        )
        self.assertEqual(distribution.sample_count, 1)
        self.assertEqual(distribution.sample_adequacy, "NOT_ASSESSED")

    def test_mutated_or_directly_constructed_distribution_is_not_attested(self) -> None:
        distribution = estimate_synthetic_delivery_price_pstar_for_test(
            dataset_identity="SYNTHETIC_TEST_ONLY:issuance",
            decision_cutoff_utc=datetime(2026, 10, 7, 9, tzinfo=UTC),
            decision_reference_price=Decimal("100000"),
            decision_reference_source_record_id="current-index",
            target_expiry_utc=datetime(2026, 10, 8, 8, tzinfo=UTC),
            historical_pairs=(self._valid_prior_pair(),),
        )
        with self.assertRaises(TypeError):
            require_authoritative_delivery_price_pstar(distribution)


if __name__ == "__main__":
    unittest.main()
