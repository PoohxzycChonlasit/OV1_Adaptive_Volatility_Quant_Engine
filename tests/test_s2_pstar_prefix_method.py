from __future__ import annotations

import ast
import hashlib
import inspect
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

import pytest

from ov1.quant.forecasting.physical import (
    DELIVERY_PRICE_PSTAR_MODEL_ID,
    SyntheticDeliveryPriceReturnPair,
    estimate_synthetic_delivery_price_pstar_for_test,
    synthetic_btc_usdc_decision_reference_for_test,
    synthetic_delivery_return_pair_for_test,
)
from ov1.quant.forecasting.pstar_prefix import (
    PSTAR_PREFIX_COMPARISON_RULE_ID,
    PSTAR_PREFIX_NONINFERIORITY_RHO,
    PrefixCRPSCell,
    PrefixEvaluationCandidate,
    PrefixExclusionReason,
    PStarPrefixError,
    PStarPrefixGridSpec,
    _snapshot_sha256,
    build_causal_pstar_training_prefix,
    build_common_prefix_evaluation_cohort,
    build_fixed_reference_prefix_comparisons,
    materialize_pstar_prefix_grid,
)

SNAPSHOT_FROZEN_AT = datetime(2026, 10, 8, 16, tzinfo=UTC)
STRICT_AVAILABILITY_CUTOFF = datetime(2026, 10, 5, 16, tzinfo=UTC)
HORIZON_MICROSECONDS = 23 * 60 * 60 * 1_000_000
ROOT = Path(__file__).resolve().parents[1]


def _expiry(day: int) -> datetime:
    return datetime(2026, 10, day, 8, tzinfo=UTC)


def _synthetic_pair(
    day: int,
    *,
    label: str = "primary",
) -> SyntheticDeliveryPriceReturnPair:
    expiry = _expiry(day)
    decision = expiry - timedelta(hours=23)
    return synthetic_delivery_return_pair_for_test(
        dataset_identity=f"SYNTHETIC_TEST_ONLY:prefix-{day:02d}-{label}",
        decision_time_utc=decision,
        decision_reference_price=Decimal("84000") + Decimal(day),
        decision_reference_source_record_id=f"synthetic-index-{day:02d}-{label}",
        target_expiry_utc=expiry,
        outcome_availability_utc=expiry + timedelta(hours=8),
        delivery_price=Decimal("84000") + Decimal(day * 3),
    )


@contextmanager
def _synthetic_attestation_adapters() -> Iterator[None]:
    with ExitStack() as stack:
        stack.enter_context(
            patch(
                "ov1.quant.forecasting.pstar_prefix.require_authoritative_delivery_return_pair",
                side_effect=lambda value: value,
            )
        )
        stack.enter_context(
            patch(
                "ov1.quant.forecasting.pstar_prefix.require_authoritative_btc_usdc_decision_reference",
                side_effect=lambda value: value,
            )
        )
        yield


def _evaluation_candidate(
    day: int,
    grid,
    *,
    score_values: tuple[Decimal, ...] | None = None,
) -> PrefixEvaluationCandidate:
    decision = datetime(2026, 10, day, 9, tzinfo=UTC)
    target_expiry = decision + timedelta(hours=23)
    evaluation_identity = f"decision-{day:02d}"
    outcome_identity = f"evaluation-outcome-{day:02d}"
    if score_values is None:
        score_values = tuple(
            Decimal(index + 1) / Decimal(10) for index in range(len(grid.prefix_sizes))
        )
    cells = tuple(
        PrefixCRPSCell(
            prefix_size=prefix_size,
            decision_identity=evaluation_identity,
            outcome_identity=outcome_identity,
            decision_time_utc=decision,
            target_expiry_utc=target_expiry,
            horizon_microseconds=HORIZON_MICROSECONDS,
            model_id=DELIVERY_PRICE_PSTAR_MODEL_ID,
            prefix_identity_sha256=hashlib.sha256(
                f"{grid.source_snapshot_sha256}:{evaluation_identity}:{prefix_size}".encode()
            ).hexdigest(),
            training_pair_identities=grid.ordered_training_pair_identities[:prefix_size],
            realized_log_return=Decimal("0.0125"),
            crps=score_values[index],
        )
        for index, prefix_size in enumerate(grid.prefix_sizes)
    )
    return PrefixEvaluationCandidate(
        decision_identity=evaluation_identity,
        decision_time_utc=decision,
        target_expiry_utc=target_expiry,
        horizon_microseconds=HORIZON_MICROSECONDS,
        outcome_identity=outcome_identity,
        outcome_availability_utc=target_expiry + timedelta(hours=8),
        outcome_valid=True,
        source_integrity_passed=True,
        realized_log_return=Decimal("0.0125"),
        prefix_scores=cells,
    )


class TestPStarPrefixGrid:
    @classmethod
    def setup_class(cls) -> None:
        cls.training_pairs = tuple(_synthetic_pair(day) for day in range(2, 7))
        with _synthetic_attestation_adapters():
            cls.grid = materialize_pstar_prefix_grid(
                cls.training_pairs,
                frozen_at_utc=SNAPSHOT_FROZEN_AT,
            )
        current_decision = datetime(2026, 10, 11, 9, tzinfo=UTC)
        current_expiry = current_decision + timedelta(hours=23)
        cls.current_reference = synthetic_btc_usdc_decision_reference_for_test(
            dataset_identity="SYNTHETIC_TEST_ONLY:prefix-current-reference",
            decision_time_utc=current_decision,
            target_expiry_utc=current_expiry,
            reference_price=Decimal("90000"),
            source_record_id="synthetic-current-reference",
        )

    def test_grid_is_finite_dyadic_and_ends_at_frozen_snapshot_maximum(self) -> None:
        assert self.grid.maximum_training_size == 5
        assert self.grid.prefix_sizes == (1, 2, 4, 5)
        assert all(
            left < right
            for left, right in zip(self.grid.prefix_sizes, self.grid.prefix_sizes[1:], strict=False)
        )
        assert self.grid.prefix_sizes[-1] == self.grid.maximum_training_size
        assert self.grid.comparison_count == len(self.grid.prefix_sizes) - 1 == 3

    def test_grid_snapshot_is_order_independent_and_bound_to_exact_pair_ids(self) -> None:
        with _synthetic_attestation_adapters():
            reordered = materialize_pstar_prefix_grid(
                tuple(reversed(self.training_pairs)),
                frozen_at_utc=SNAPSHOT_FROZEN_AT,
            )
        assert reordered == self.grid
        assert reordered.source_snapshot_sha256 == self.grid.source_snapshot_sha256
        assert reordered.ordered_training_pair_identities == tuple(
            pair.pair_identity for pair in self.training_pairs
        )

    def test_grid_requires_two_unique_attested_pairs(self) -> None:
        with (
            _synthetic_attestation_adapters(),
            pytest.raises(PStarPrefixError, match="at least two"),
        ):
            materialize_pstar_prefix_grid(
                (self.training_pairs[0],),
                frozen_at_utc=SNAPSHOT_FROZEN_AT,
            )

    def test_grid_rejects_duplicate_official_expiry(self) -> None:
        duplicate_expiry = _synthetic_pair(5, label="alternate")
        with (
            _synthetic_attestation_adapters(),
            pytest.raises(PStarPrefixError, match="reuses an official expiry"),
        ):
            materialize_pstar_prefix_grid(
                (self.training_pairs[0], self.training_pairs[3], duplicate_expiry),
                frozen_at_utc=SNAPSHOT_FROZEN_AT,
            )

    def test_grid_never_backdates_outcome_availability_to_expiry(self) -> None:
        with (
            _synthetic_attestation_adapters(),
            pytest.raises(PStarPrefixError, match="not-yet-available"),
        ):
            materialize_pstar_prefix_grid(
                self.training_pairs[:4],
                frozen_at_utc=STRICT_AVAILABILITY_CUTOFF,
            )

    def test_same_m_and_same_history_produce_same_prefix_and_pstar_identity(self) -> None:
        with _synthetic_attestation_adapters():
            first = build_causal_pstar_training_prefix(
                self.current_reference,
                self.training_pairs,
                self.grid,
                prefix_size=4,
            )
            second = build_causal_pstar_training_prefix(
                self.current_reference,
                tuple(reversed(self.training_pairs)),
                self.grid,
                prefix_size=4,
            )
        assert first.prefix_identity_sha256 == second.prefix_identity_sha256
        assert first.training_pair_identities == second.training_pair_identities
        first_distribution = estimate_synthetic_delivery_price_pstar_for_test(
            dataset_identity="SYNTHETIC_TEST_ONLY:prefix-current-reference",
            decision_cutoff_utc=self.current_reference.decision_time_utc,
            decision_reference_price=self.current_reference.reference_price,
            decision_reference_source_record_id=self.current_reference.source_record_id,
            target_expiry_utc=self.current_reference.target_expiry_utc,
            historical_pairs=first.training_pairs,
        )
        second_distribution = estimate_synthetic_delivery_price_pstar_for_test(
            dataset_identity="SYNTHETIC_TEST_ONLY:prefix-current-reference",
            decision_cutoff_utc=self.current_reference.decision_time_utc,
            decision_reference_price=self.current_reference.reference_price,
            decision_reference_source_record_id=self.current_reference.source_record_id,
            target_expiry_utc=self.current_reference.target_expiry_utc,
            historical_pairs=second.training_pairs,
        )
        assert (
            first_distribution.included_pair_identities
            == second_distribution.included_pair_identities
        )
        assert first_distribution.log_returns == second_distribution.log_returns
        assert (
            first_distribution.scenario_probabilities == second_distribution.scenario_probabilities
        )

    def test_prefix_uses_oldest_to_newest_unique_official_outcomes(self) -> None:
        with _synthetic_attestation_adapters():
            prefix = build_causal_pstar_training_prefix(
                self.current_reference,
                tuple(reversed(self.training_pairs)),
                self.grid,
                prefix_size=2,
            )
        assert prefix.training_pair_identities == self.grid.ordered_training_pair_identities[:2]
        assert tuple(pair.target_expiry_utc for pair in prefix.training_pairs) == (
            _expiry(2),
            _expiry(3),
        )

    @pytest.mark.parametrize("cutoff_offset", (timedelta(0), timedelta(minutes=1)))
    def test_outcome_at_or_after_forecast_cutoff_cannot_enter_frozen_prefix(
        self, cutoff_offset: timedelta
    ) -> None:
        post_snapshot_pair = replace(
            _synthetic_pair(11),
            outcome_availability_utc=self.current_reference.decision_time_utc + cutoff_offset,
        )
        with _synthetic_attestation_adapters():
            prefix = build_causal_pstar_training_prefix(
                self.current_reference,
                (*self.training_pairs, post_snapshot_pair),
                self.grid,
                prefix_size=self.grid.maximum_training_size,
            )
        assert post_snapshot_pair.pair_identity not in prefix.training_pair_identities
        assert all(
            pair.outcome_availability_utc < self.current_reference.decision_time_utc
            for pair in prefix.training_pairs
        )

    def test_manually_constructed_grid_cannot_bypass_snapshot_order(self) -> None:
        reversed_ids = tuple(reversed(self.grid.ordered_training_pair_identities))
        reversed_hash = _snapshot_sha256(
            frozen_at_utc=self.grid.frozen_at_utc,
            target_horizon_microseconds=self.grid.target_horizon_microseconds,
            ordered_pair_identities=reversed_ids,
        )
        noncanonical_grid = PStarPrefixGridSpec(
            maximum_training_size=self.grid.maximum_training_size,
            frozen_at_utc=self.grid.frozen_at_utc,
            target_horizon_microseconds=self.grid.target_horizon_microseconds,
            ordered_training_pair_identities=reversed_ids,
            source_snapshot_sha256=reversed_hash,
            prefix_sizes=self.grid.prefix_sizes,
        )
        with (
            _synthetic_attestation_adapters(),
            pytest.raises(PStarPrefixError, match="canonical oldest-to-newest order"),
        ):
            build_causal_pstar_training_prefix(
                self.current_reference,
                self.training_pairs,
                noncanonical_grid,
                prefix_size=1,
            )

    def test_prefix_size_must_be_a_frozen_grid_point(self) -> None:
        with (
            _synthetic_attestation_adapters(),
            pytest.raises(PStarPrefixError, match="frozen grid points"),
        ):
            build_causal_pstar_training_prefix(
                self.current_reference,
                self.training_pairs,
                self.grid,
                prefix_size=3,
            )

    def test_missing_frozen_training_identity_fails_closed(self) -> None:
        with (
            _synthetic_attestation_adapters(),
            pytest.raises(PStarPrefixError, match="missing a frozen"),
        ):
            build_causal_pstar_training_prefix(
                self.current_reference,
                self.training_pairs[:-1],
                self.grid,
                prefix_size=1,
            )

    def test_grid_must_be_frozen_before_evaluation_forecast(self) -> None:
        late_reference_time = datetime(2026, 10, 8, 9, tzinfo=UTC)
        expiry = late_reference_time + timedelta(hours=23)
        reference = synthetic_btc_usdc_decision_reference_for_test(
            dataset_identity="SYNTHETIC_TEST_ONLY:prefix-at-freeze-reference",
            decision_time_utc=late_reference_time,
            target_expiry_utc=expiry,
            reference_price=Decimal("90001"),
            source_record_id="synthetic-at-freeze-reference",
        )
        with (
            _synthetic_attestation_adapters(),
            pytest.raises(PStarPrefixError, match="frozen before evaluation"),
        ):
            build_causal_pstar_training_prefix(
                reference,
                self.training_pairs,
                self.grid,
                prefix_size=1,
            )


class TestPStarCommonCohort:
    @classmethod
    def setup_class(cls) -> None:
        cls.grid = TestPStarPrefixGrid.grid

    def test_common_cohort_uses_all_prefixes_on_same_dates_and_preserves_gaps(self) -> None:
        candidates = (
            _evaluation_candidate(9, self.grid),
            _evaluation_candidate(11, self.grid),
        )
        cohort = build_common_prefix_evaluation_cohort(candidates, self.grid)
        assert len(cohort.rows) == 2
        assert cohort.model_id == DELIVERY_PRICE_PSTAR_MODEL_ID
        assert tuple(row.decision_time_utc.day for row in cohort.rows) == (9, 11)
        assert all(
            tuple(cell.prefix_size for cell in row.prefix_scores) == self.grid.prefix_sizes
            for row in cohort.rows
        )
        assert cohort.exclusions == ()

    def test_missing_prefix_excludes_date_without_imputation(self) -> None:
        complete = _evaluation_candidate(9, self.grid)
        incomplete = replace(complete, prefix_scores=complete.prefix_scores[:-1])
        cohort = build_common_prefix_evaluation_cohort((incomplete,), self.grid)
        assert cohort.rows == ()
        assert cohort.exclusions[0].reason_codes == (
            PrefixExclusionReason.PSTAR_PREFIX_UNAVAILABLE,
        )

    @pytest.mark.parametrize(
        ("field", "value", "reason"),
        (
            (
                "outcome_availability_utc",
                None,
                PrefixExclusionReason.EVALUATION_OUTCOME_UNAVAILABLE,
            ),
            ("outcome_valid", False, PrefixExclusionReason.EVALUATION_OUTCOME_INVALID),
            ("source_integrity_passed", False, PrefixExclusionReason.SOURCE_INTEGRITY_FAILED),
        ),
    )
    def test_invalid_or_unavailable_outcomes_are_excluded_with_reasons(
        self, field: str, value: object, reason: PrefixExclusionReason
    ) -> None:
        candidate = replace(_evaluation_candidate(9, self.grid), **{field: value})
        cohort = build_common_prefix_evaluation_cohort((candidate,), self.grid)
        assert cohort.rows == ()
        assert reason in cohort.exclusions[0].reason_codes

    def test_outcome_must_be_available_after_forecast_and_target(self) -> None:
        candidate = _evaluation_candidate(9, self.grid)
        before_target = replace(
            candidate,
            outcome_availability_utc=candidate.target_expiry_utc,
        )
        cohort = build_common_prefix_evaluation_cohort((before_target,), self.grid)
        assert PrefixExclusionReason.EVALUATION_OUTCOME_NOT_LATER_THAN_TARGET in (
            cohort.exclusions[0].reason_codes
        )

    def test_horizon_mismatch_excludes_whole_paired_date(self) -> None:
        candidate = _evaluation_candidate(9, self.grid)
        cohort = build_common_prefix_evaluation_cohort(
            (replace(candidate, horizon_microseconds=HORIZON_MICROSECONDS + 1),),
            self.grid,
        )
        assert cohort.rows == ()
        assert PrefixExclusionReason.HORIZON_MISMATCH in cohort.exclusions[0].reason_codes

    def test_prefixes_must_share_forecast_outcome_and_realized_return_identity(self) -> None:
        candidate = _evaluation_candidate(9, self.grid)
        changed_cell = replace(candidate.prefix_scores[1], outcome_identity="different-outcome")
        scores = (candidate.prefix_scores[0], changed_cell, *candidate.prefix_scores[2:])
        cohort = build_common_prefix_evaluation_cohort(
            (replace(candidate, prefix_scores=scores),),
            self.grid,
        )
        assert cohort.rows == ()
        assert PrefixExclusionReason.PREFIX_EVALUATION_IDENTITY_MISMATCH in (
            cohort.exclusions[0].reason_codes
        )

    def test_wrong_training_history_prefix_identity_is_excluded(self) -> None:
        candidate = _evaluation_candidate(9, self.grid)
        changed = replace(candidate.prefix_scores[1], training_pair_identities=("wrong", "ids"))
        cohort = build_common_prefix_evaluation_cohort(
            (
                replace(
                    candidate,
                    prefix_scores=(
                        candidate.prefix_scores[0],
                        changed,
                        *candidate.prefix_scores[2:],
                    ),
                ),
            ),
            self.grid,
        )
        assert cohort.rows == ()
        assert PrefixExclusionReason.TRAINING_PREFIX_IDENTITY_MISMATCH in (
            cohort.exclusions[0].reason_codes
        )

    def test_model_version_mismatch_is_excluded(self) -> None:
        candidate = _evaluation_candidate(9, self.grid)
        changed = replace(candidate.prefix_scores[0], model_id="different-pstar-version")
        cohort = build_common_prefix_evaluation_cohort(
            (replace(candidate, prefix_scores=(changed, *candidate.prefix_scores[1:])),),
            self.grid,
        )
        assert cohort.rows == ()
        assert PrefixExclusionReason.PSTAR_MODEL_VERSION_MISMATCH in (
            cohort.exclusions[0].reason_codes
        )

    def test_score_magnitude_never_changes_cohort_membership(self) -> None:
        candidate = _evaluation_candidate(
            9,
            self.grid,
            score_values=(Decimal("0"), Decimal("1000000"), Decimal("0.1"), Decimal("2")),
        )
        cohort = build_common_prefix_evaluation_cohort((candidate,), self.grid)
        assert len(cohort.rows) == 1
        assert cohort.exclusions == ()

    def test_comparisons_are_j_minus_one_against_frozen_largest_reference(self) -> None:
        candidate = _evaluation_candidate(
            9,
            self.grid,
            score_values=(Decimal("1.2"), Decimal("1.1"), Decimal("1.05"), Decimal("1.0")),
        )
        cohort = build_common_prefix_evaluation_cohort((candidate,), self.grid)
        comparison_rows = build_fixed_reference_prefix_comparisons(cohort)
        comparisons = comparison_rows[0].comparisons
        assert len(comparisons) == self.grid.comparison_count == 3
        assert tuple(
            (item.smaller_prefix_size, item.reference_prefix_size) for item in comparisons
        ) == (
            (1, 5),
            (2, 5),
            (4, 5),
        )
        assert tuple(item.z_value for item in comparisons) == (
            Decimal("0.10"),
            Decimal("0.00"),
            Decimal("-0.05"),
        )
        assert (
            len(comparisons) < len(self.grid.prefix_sizes) * (len(self.grid.prefix_sizes) - 1) // 2
        )

    def test_relative_noninferiority_is_defined_at_zero_and_scales_with_reference(self) -> None:
        assert Decimal("0.10") == PSTAR_PREFIX_NONINFERIORITY_RHO
        assert "RELATIVE_10_PERCENT" in PSTAR_PREFIX_COMPARISON_RULE_ID

        zero_reference = _evaluation_candidate(
            9,
            self.grid,
            score_values=(Decimal("0.25"), Decimal("0.00011"), Decimal("0.00010"), Decimal("0")),
        )
        zero_cohort = build_common_prefix_evaluation_cohort((zero_reference,), self.grid)
        zero_comparisons = build_fixed_reference_prefix_comparisons(zero_cohort)[0].comparisons
        assert tuple(item.z_value for item in zero_comparisons) == (
            Decimal("0.25"),
            Decimal("0.00011"),
            Decimal("0.00010"),
        )

        near_zero_reference = _evaluation_candidate(
            11,
            self.grid,
            score_values=(
                Decimal("0.00012"),
                Decimal("0.00011"),
                Decimal("0.000105"),
                Decimal("0.00010"),
            ),
        )
        near_zero_cohort = build_common_prefix_evaluation_cohort((near_zero_reference,), self.grid)
        near_zero_comparisons = build_fixed_reference_prefix_comparisons(near_zero_cohort)[
            0
        ].comparisons
        assert tuple(item.z_value for item in near_zero_comparisons) == (
            Decimal("0.000010"),
            Decimal("0.000000"),
            Decimal("-0.000005"),
        )

    def test_noninferiority_statistic_uses_no_division_or_epsilon(self) -> None:
        source = inspect.getsource(build_fixed_reference_prefix_comparisons)
        syntax = ast.parse(source)
        assert not any(isinstance(node, ast.Div) for node in ast.walk(syntax))
        assert "epsilon" not in source.lower()

    def test_mbb_row_keeps_all_prefix_differences_together(self) -> None:
        cohort = build_common_prefix_evaluation_cohort(
            (_evaluation_candidate(9, self.grid), _evaluation_candidate(11, self.grid)),
            self.grid,
        )
        paired_rows = build_fixed_reference_prefix_comparisons(cohort)
        assert len(paired_rows) == len(cohort.rows) == 2
        assert all(len(row.comparisons) == self.grid.comparison_count for row in paired_rows)
        assert tuple(row.calendar_day_utc.day for row in paired_rows) == (9, 11)

    def test_evaluation_count_is_not_multiplied_by_prefix_count(self) -> None:
        cohort = build_common_prefix_evaluation_cohort(
            (_evaluation_candidate(9, self.grid), _evaluation_candidate(11, self.grid)),
            self.grid,
        )
        paired_rows = build_fixed_reference_prefix_comparisons(cohort)
        assert len(cohort.rows) == 2
        assert len(paired_rows) == 2
        assert sum(len(row.comparisons) for row in paired_rows) == 2 * (
            len(self.grid.prefix_sizes) - 1
        )

    def test_duplicate_evaluation_outcome_is_rejected(self) -> None:
        first = _evaluation_candidate(9, self.grid)
        first = replace(first, prefix_scores=first.prefix_scores[:-1])
        second = _evaluation_candidate(11, self.grid)
        second = replace(second, outcome_identity=first.outcome_identity)
        second_cells = tuple(
            replace(cell, outcome_identity=first.outcome_identity) for cell in second.prefix_scores
        )
        second = replace(second, prefix_scores=second_cells)
        with pytest.raises(PStarPrefixError, match="reuses an official outcome"):
            build_common_prefix_evaluation_cohort((first, second), self.grid)


def test_prefix_method_contract_does_not_freeze_actual_grid_or_adequacy() -> None:
    module_source = (ROOT / "src/ov1/quant/forecasting/pstar_prefix.py").read_text(encoding="utf-8")
    assert "PROMOTION_ALPHA" not in module_source
    assert "D_cash" not in module_source
    assert "D_always" not in module_source
    assert "profitability" not in module_source.lower()


def _contract_text() -> str:
    return (ROOT / "docs/research/OV1_S2_DEVELOPMENT_NUISANCE_ACCRUAL_CONTRACT.md").read_text(
        encoding="utf-8"
    )


def _status_text() -> str:
    return (ROOT / "PROJECT_STATUS.md").read_text(encoding="utf-8")


def test_contract_records_existing_official_pstar_training_semantics() -> None:
    contract = _contract_text()
    assert "ov1.physical.official_delivery_price_log_return.v1" in contract
    assert (
        "outcome availability, decision time, and prior expiry are all strictly before" in contract
    )
    assert "equal scenario probability to every included pair" in contract
    assert "It uses every eligible pair supplied" in contract
    assert "exact training sample identity is `included_pair_identities`" in contract
    assert "`sample_adequacy` remains `NOT_ASSESSED`" in contract
    assert "The grid exists only to assess what causal history depth is sufficient" in contract


def test_unsupported_numeric_grid_and_j_remain_unresolved() -> None:
    status = _status_text()
    contract = _contract_text()
    assert "PREFIX_GRID_NUMERIC=UNRESOLVED" in status
    assert "J=UNRESOLVED" in status
    assert "resulting grid are pinned before evaluation begins" in contract
    assert "existing probe and fixture outcomes do not establish adequacy" in status
    assert (
        "OUTCOME_INGESTION_DEPENDENCY=PREFIX_GRID_MATERIALIZATION_REQUIRES_OUTCOME_INGESTION"
        in contract
    )
    assert "PSTAR_PREFIX_RULES_AND_POLICY=FROZEN" in status


def test_relative_noninferiority_policy_is_frozen_and_alpha_is_not_reused() -> None:
    contract = _contract_text()
    status = _status_text()
    assert "OV1_S2_PRE_CANDIDATE_PSTAR_POLICY_V1 / OWNER_APPROVED / PERSISTED" in contract
    assert "PSTAR_TRAINING_EQUIVALENCE_CLAIM=ONE_SIDED_RELATIVE_NONINFERIORITY" in contract
    assert "PREFIX_NONINFERIORITY_RHO=0.10" in contract
    assert "Z_i,j = CRPS_i(m_j) - 1.10 * CRPS_i(m_J)" in contract
    assert "UCB(E[Z_j]) <= 0" in contract
    assert "no separate `delta_NI` is used" in contract
    assert "`NUISANCE_FAMILY_COVERAGE=0.95`" in status
    assert "promotion `alpha=0.025` is separate and never reused" in status
    assert "PSTAR_ADEQUACY=NOT_ASSESSED" in status


def test_common_cohort_calibration_counts_and_mbb_keep_shared_rows() -> None:
    contract = _contract_text()
    assert "Calibration uses the same common evaluation cohort for every prefix" in contract
    assert "`N_Pstar_train=M`" in contract and "`N_Pstar_eval`" in contract
    assert "prefix count never multiplies evaluation `N`" in contract
    assert (
        "All prefix CRPS values for a decision remain together in one UTC calendar-day MBB row"
        in contract
    )
    assert "gaps stay visible and are not filled" in contract


def test_warmup_and_missing_prefixes_are_data_quality_exclusions() -> None:
    contract = _contract_text()
    assert "report `PSTAR_TRAINING_UNAVAILABLE`" in contract
    assert "neither an economic abstention nor a zero-return observation" in contract
    assert "exclude that decision from the common comparison cohort" in contract
    assert "Do not impute forecasts or outcomes" in contract


def test_candidate_trial_capture_oos_and_live_boundaries_remain_closed() -> None:
    status = _status_text()
    assert "CANDIDATE_RULE=NOT_FROZEN" in status
    assert "NUMERIC_H=UNRESOLVED" in status
    assert "LOOK_VECTOR=UNRESOLVED" in status
    assert "FIRST_FORMAL_S2_TRIAL=NONE" in status
    assert "TRIAL_LEDGER=PASS_EMPTY" in status
    assert "LOCKED_OOS=UNTOUCHED" in status
    assert "No real capture, network outcome request/acquisition" in status
    assert "LIVE=BLOCKED" in status
