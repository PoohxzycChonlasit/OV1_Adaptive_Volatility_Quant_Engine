from __future__ import annotations

import inspect
import re
from dataclasses import fields
from pathlib import Path

import pytest

from ov1.research import development_precision_contract as method


def _statistical_registry(count: int) -> tuple[method.NuisanceRegistryEntry, ...]:
    return tuple(
        method.NuisanceRegistryEntry(
            f"fixture.assertion.{index}",
            method.NuisanceLifecycle.PRE_CANDIDATE_STATISTICAL_ASSERTION,
        )
        for index in range(count)
    )


def _stop_evidence(**overrides: object) -> method.DevelopmentNuisanceStopEvidence:
    # Synthetic values exercise the interface only; none is an OV1 policy choice.
    values: dict[str, object] = {
        "look_vector": method.FrozenLookVector(12, (4, 8, 12)),
        "current_look": 8,
        "assertion_registry": _statistical_registry(5),
        "nuisance_family_coverage": 0.95,
        "nuisance_coverage_policy_confirmed": False,
        "precision_criteria_passed": True,
        "data_quality_criteria_passed": True,
        "source_integrity_passed": True,
        "cost_support_passed": True,
        "pstar_adequacy_passed": True,
        "finite_moment_assumptions_passed": True,
        "dependence_applicability_passed": True,
        "block_sensitivity_passed": True,
    }
    values.update(overrides)
    return method.DevelopmentNuisanceStopEvidence(**values)  # type: ignore[arg-type]


def test_look_vector_is_immutable_strict_and_ends_at_cap() -> None:
    assert method.FrozenLookVector(9, (3, 6, 9)).counts == (3, 6, 9)
    with pytest.raises(ValueError):
        method.FrozenLookVector(9, [3, 6, 9])  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        method.FrozenLookVector(9, (3, 3, 9))
    with pytest.raises(ValueError):
        method.FrozenLookVector(9, (3, 6, 8))


def test_bonferroni_allocation_covers_every_nuisance_at_every_look() -> None:
    # Synthetic fixture arithmetic only; these are not frozen OV1 K or L values.
    coverage = 0.95
    family_size = 4
    look_count = 5
    registry = _statistical_registry(family_size)
    one_tail = method.two_sided_tail_allocation(coverage, registry, look_count)

    assert one_tail == pytest.approx((1.0 - coverage) / (2 * family_size * look_count))
    assert 2 * family_size * look_count * one_tail == pytest.approx(1.0 - coverage)
    assert one_tail < (1.0 - coverage) / 2


def test_nuisance_coverage_is_explicit_and_not_defaulted_from_promotion_alpha() -> None:
    coverage_parameter = inspect.signature(method.two_sided_tail_allocation).parameters[
        "family_coverage"
    ]
    assert coverage_parameter.default is inspect.Parameter.empty
    assert "nuisance_count" not in inspect.signature(method.two_sided_tail_allocation).parameters
    with pytest.raises(ValueError, match="family_coverage"):
        method.two_sided_tail_allocation(None, _statistical_registry(1), 1)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="family_coverage"):
        method.two_sided_tail_allocation(0.0, _statistical_registry(1), 1)
    with pytest.raises(ValueError, match="statistical assertion"):
        method.two_sided_tail_allocation(0.95, (), 1)


def test_registry_builds_k_from_unique_scalar_statistical_assertions_only() -> None:
    registry = (
        method.NuisanceRegistryEntry(
            "pstar.crps.mean",
            method.NuisanceLifecycle.PRE_CANDIDATE_STATISTICAL_ASSERTION,
        ),
        method.NuisanceRegistryEntry(
            "pstar.calibration.coverage.level-id",
            method.NuisanceLifecycle.PRE_CANDIDATE_STATISTICAL_ASSERTION,
        ),
        method.NuisanceRegistryEntry(
            "source.hash-integrity",
            method.NuisanceLifecycle.PRE_CANDIDATE_DETERMINISTIC_INTEGRITY_GATE,
        ),
        method.NuisanceRegistryEntry(
            "dependence.stationarity-diagnostic",
            method.NuisanceLifecycle.PRE_CANDIDATE_METHOD_APPLICABILITY_GATE,
        ),
        method.NuisanceRegistryEntry(
            "availability.reason.stale-book-count",
            method.NuisanceLifecycle.PRE_CANDIDATE_DESCRIPTIVE_ONLY,
        ),
        method.NuisanceRegistryEntry(
            "candidate.one-lot-variance",
            method.NuisanceLifecycle.POST_CANDIDATE_FREEZE_PLANNING,
        ),
        method.NuisanceRegistryEntry(
            "candidate.mean",
            method.NuisanceLifecycle.VALIDATION_ONLY,
        ),
        method.NuisanceRegistryEntry(
            "candidate.locked-oos-estimand",
            method.NuisanceLifecycle.LOCKED_OOS_ONLY,
        ),
        method.NuisanceRegistryEntry(
            "q.invalid-rate",
            method.NuisanceLifecycle.NOT_REQUIRED_FOR_S2,
        ),
    )

    assert method.pre_candidate_statistical_assertion_ids(registry) == (
        "pstar.calibration.coverage.level-id",
        "pstar.crps.mean",
    )
    assert method.pre_candidate_family_size(registry) == 2
    assert method.pre_candidate_family_size(tuple(reversed(registry))) == 2
    with pytest.raises(ValueError, match="exactly once"):
        method.pre_candidate_family_size((registry[0], registry[0]))
    with pytest.raises(ValueError, match="immutable tuple"):
        method.pre_candidate_family_size(list(registry))  # type: ignore[arg-type]


def test_candidate_planning_quantities_have_post_freeze_lifecycle() -> None:
    lifecycle = method.NuisanceLifecycle
    candidate_quantities = (
        "candidate.one-lot-variance",
        "d_cash.variance",
        "d_always.variance",
        "candidate-baseline.covariance",
        "candidate.paired-long-run-covariance",
    )
    registry = tuple(
        method.NuisanceRegistryEntry(
            quantity,
            lifecycle.POST_CANDIDATE_FREEZE_PLANNING,
        )
        for quantity in candidate_quantities
    )
    assert method.pre_candidate_family_size(registry) == 0
    assert lifecycle.POST_CANDIDATE_FREEZE_PLANNING.value == "POST_CANDIDATE_FREEZE_PLANNING"
    assert lifecycle.VALIDATION_ONLY.value == "VALIDATION_ONLY"
    assert lifecycle.LOCKED_OOS_ONLY.value == "LOCKED_OOS_ONLY"
    assert {item.value for item in lifecycle} == {
        "PRE_CANDIDATE_STATISTICAL_ASSERTION",
        "PRE_CANDIDATE_METHOD_APPLICABILITY_GATE",
        "PRE_CANDIDATE_DETERMINISTIC_INTEGRITY_GATE",
        "PRE_CANDIDATE_DESCRIPTIVE_ONLY",
        "POST_CANDIDATE_FREEZE_PLANNING",
        "VALIDATION_ONLY",
        "LOCKED_OOS_ONLY",
        "NOT_REQUIRED_FOR_S2",
    }


def test_cube_root_block_rule_and_sensitivity_lengths_are_deterministic() -> None:
    assert method.select_moving_block_length(8) == 2
    assert method.select_moving_block_length(26) == 2
    assert method.select_moving_block_length(27) == 3
    assert method.select_moving_block_length(64) == 4
    assert method.moving_block_sensitivity_lengths(27) == (2, 3, 4)
    with pytest.raises(ValueError, match="eight"):
        method.select_moving_block_length(7)


def test_moving_blocks_are_non_circular_and_keep_full_day_rows_paired() -> None:
    # Index 4 is an explicit calendar-gap row; it remains in the sampled timeline.
    timeline = tuple(
        (f"day-{index}", "CALENDAR_GAP" if index == 4 else "SCHEDULED") for index in range(10)
    )
    d_cash = tuple(index + 10 for index in range(10))
    d_always = tuple(index - 10 for index in range(10))
    indices = method.moving_block_indices(10, 3, (1, 3, 7, 7))

    assert indices == (1, 2, 3, 3, 4, 5, 7, 8, 9, 7)
    assert timeline[4] in tuple(timeline[index] for index in indices)
    sampled_pairs = tuple((d_cash[index], d_always[index]) for index in indices)
    assert all(cash - 10 == always + 10 for cash, always in sampled_pairs)
    assert all(
        indices[start + offset] == indices[start] + offset
        for start in (0, 3, 6, 9)
        for offset in range(min(3, len(indices) - start))
    )


def test_moving_block_sampler_repeats_for_same_frozen_seed() -> None:
    first = method.draw_moving_block_indices(32, 3, 20261007)
    second = method.draw_moving_block_indices(32, 3, 20261007)
    assert first == second
    assert len(first) == 32
    assert all(0 <= index < 32 for index in first)


def test_calibration_randomizer_is_frozen_by_forecast_identity_not_outcome() -> None:
    first = method.calibration_randomizer("forecast-001", 20261007)
    repeated = method.calibration_randomizer("forecast-001", 20261007)
    next_forecast = method.calibration_randomizer("forecast-002", 20261007)

    assert first == repeated
    assert first != next_forecast
    assert 0.0 <= first < 1.0
    assert "outcome" not in inspect.signature(method.calibration_randomizer).parameters
    with pytest.raises(TypeError):
        method.calibration_randomizer("forecast-001", 20261007, outcome=0.5)  # type: ignore[call-arg]


def test_discrete_randomized_pit_lands_inside_its_cdf_jump() -> None:
    value = method.randomized_pit_value(cdf_below=0.2, atom_mass=0.3, randomizer=0.5)
    assert value == pytest.approx(0.35)
    with pytest.raises(ValueError, match="CDF jump"):
        method.randomized_pit_value(cdf_below=0.8, atom_mass=0.3, randomizer=0.5)


@pytest.mark.parametrize(
    ("series_length", "block_length"),
    [(8, 1), (8, 5), (0, 2), (True, 2)],
)
def test_unsupported_block_support_fails_closed(series_length: int, block_length: int) -> None:
    with pytest.raises(ValueError):
        method.require_moving_block_support(series_length, block_length)


def test_stop_evidence_requires_frozen_family_and_whitelisted_nonprofit_fields() -> None:
    evidence = _stop_evidence()
    names = {field.name for field in fields(evidence)}
    assert evidence.current_look in evidence.look_vector.counts
    assert "nuisance_family_coverage" in names
    assert not names.intersection(
        {
            "candidate_cumulative_pnl",
            "candidate_mean_edge",
            "lcb_cash",
            "lcb_always",
            "hit_rate",
            "sharpe",
            "baseline_win_count",
            "profitability_flag",
            "candidate_one_lot_variance",
            "d_cash_mean",
            "d_always_mean",
            "d_cash_variance",
            "d_always_variance",
            "candidate_baseline_covariance",
            "paired_long_run_covariance",
            "nuisance_count",
        }
    )
    with pytest.raises(TypeError):
        _stop_evidence(candidate_mean_edge=1.0)
    with pytest.raises(ValueError, match="family_coverage"):
        _stop_evidence(nuisance_family_coverage=None)
    with pytest.raises(ValueError, match="statistical assertion"):
        _stop_evidence(assertion_registry=())
    assert not method.development_stop_eligible(evidence)
    assert method.development_stop_eligible(_stop_evidence(nuisance_coverage_policy_confirmed=True))
    assert not method.development_stop_eligible(
        _stop_evidence(dependence_applicability_passed=False)
    )
    assert not method.development_stop_eligible(
        _stop_evidence(finite_moment_assumptions_passed=False)
    )
    assert not method.development_stop_eligible(_stop_evidence(cost_support_passed=False))
    assert not method.development_stop_eligible(_stop_evidence(pstar_adequacy_passed=False))
    assert not method.development_stop_eligible(_stop_evidence(block_sensitivity_passed=False))


def test_current_s2_contract_and_continuity_record_resolved_owner_policy() -> None:
    root = Path(__file__).resolve().parents[1]
    accrual = (root / "docs/research/OV1_S2_DEVELOPMENT_NUISANCE_ACCRUAL_CONTRACT.md").read_text(
        encoding="utf-8"
    )
    cost_contract = (root / "docs/research/OV1_S2_EXECUTION_COST_EVIDENCE_CONTRACT.md").read_text(
        encoding="utf-8"
    )
    status = (root / "PROJECT_STATUS.md").read_text(encoding="utf-8")
    handoff = (root / "HANDOFF.md").read_text(encoding="utf-8")
    sample_adequacy = (
        root / "docs/research/OV1_S2_SAMPLE_ADEQUACY_CHRONOLOGICAL_SPLIT_CONTRACT.md"
    ).read_text(encoding="utf-8")

    assert "DEPENDENT_NUISANCE_METHOD_RESOLVED`" in accrual
    assert "OV1_S2_NUISANCE_POLICY_V1" in accrual
    assert "NUISANCE_FAMILY_COVERAGE` | `0.95`" in accrual
    assert "PROMOTION_ALPHA` | `0.025` — separate and not reused" in accrual
    assert "REPEATED_LOOK_METHOD` | `FINITE_PREDECLARED_LOOKS`" in accrual
    assert "DEPENDENCE_METHOD` | `MOVING_BLOCK_BOOTSTRAP`" in accrual
    assert "FAMILY_CONTROL` | `BONFERRONI / UNION-BOUND`" in accrual
    assert "MBB_STATUS` | `CONDITIONAL_ASYMPTOTIC`" in accrual
    assert "ASSUMPTION_FAILURE` | `DEVELOPMENT_INSUFFICIENT_EVIDENCE`" in accrual
    assert "IID_FALLBACK` | `FORBIDDEN`" in accrual
    assert "FINITE_REPEATED_LOOK_METHOD_RESOLVED" in accrual
    assert "alpha_nuisance_tail = (1-C)/(2*K*L)" in accrual
    assert "LOOK_VECTOR = (n_1, n_2, ..., H)" in accrual
    assert "OWNER_POLICY_FROZEN / SYMBOLIC_FAMILY_ONLY" in accrual
    assert "OV1_S2_PRE_CANDIDATE_PSTAR_POLICY_V1" in accrual
    assert "The inventory contains 51 reviewed quantity entries" in accrual
    assert "K_prefix_NI = J - 1" in accrual
    assert "K_calibration = 2 * J" in accrual
    assert "K_unavailability = 1" in accrual
    assert "K = (J - 1) + 2J + 1 + K_cost = 3J + K_cost" in accrual
    assert "K_cost=UNRESOLVED" in accrual
    assert "K=3J+K_cost / NUMERICALLY_UNRESOLVED" in accrual
    assert "POLICY_ID=OV1_S2_PRE_CANDIDATE_PSTAR_POLICY_V1" in accrual
    assert "PREFIX_NONINFERIORITY_RHO=0.10" in accrual
    assert "MAX_ABSOLUTE_CALIBRATION_ERROR=0.10" in accrual
    assert "TAIL_95_CALIBRATION=DESCRIPTIVE_ONLY_NOT_LAUNCH_CRITICAL" in accrual
    assert "MAX_TECHNICAL_UNAVAILABILITY=0.05" in accrual
    assert "COST_PRECISION_FRACTION=0.25" in accrual
    assert "NUISANCE_FAMILY_COVERAGE=0.95" in accrual
    assert "PROMOTION_ALPHA=0.025 / SEPARATE / NEVER_REUSED_FOR_NUISANCE_COVERAGE" in accrual
    assert (
        "compute candidate-specific planning moments once from preserved development history"
        in accrual
    )
    assert "ABSOLUTE_CRPS_QUALITY_THRESHOLD=NOT_REQUIRED_PRE_CANDIDATE" in accrual
    assert "ABSOLUTE_CRPS_MEAN=DESCRIPTIVE_MODEL_RISK_INPUT" in accrual
    assert "ABSOLUTE_CRPS_MEAN_IN_K=NO" in accrual
    assert "CALIBRATION_LEVELS=(0.50,0.80)" in accrual
    assert "for every frozen prefix" in accrual
    assert "`[0.40,0.60]` for `q=0.50`" in accrual
    assert "`[0.70,0.90]` for `q=0.80`" in accrual
    assert "inside `[q-0.10,q+0.10]`" in accrual
    assert "95% tail calibration remains descriptive only" in accrual
    assert "tau_unavailable=NOT_REQUIRED" in accrual
    assert "UCB(p_unavailable) <= 0.05" in accrual
    assert "COST_BOUND_UNAVAILABLE` and return `INSUFFICIENT_EVIDENCE`" in accrual
    assert (
        "finite, positive, component-specific, evidence-backed, "
        "same-unit, and frozen before accrual" in accrual
    )
    assert "supported by the execution-cost evidence/method contract" in accrual
    assert (
        "do not substitute zero, an observed maximum, arbitrary stress amount, "
        "or convenience constant" in accrual
    )
    assert "The owner does not choose `B_c`" in accrual
    assert (
        "A deterministic/source-backed fee rule remains an integrity/economic input"
        in cost_contract
    )
    assert "Spread and visible-depth slippage remain embedded in walked debit" in cost_contract
    assert "they are not separate statistical cost assertions" in cost_contract
    assert "The absolute CRPS mean, 95% tail calibration, deterministic fee/source rules" in accrual
    assert "structurally inapplicable no-hedge/funding components do not enter `K`" in accrual
    assert "Residual impact, legging, and adverse-selection remain stress-only" in accrual
    assert "model-risk reserve is evidence-derived after development closes" in cost_contract
    assert re.search(r"(?m)^H\s*=\s*\d", accrual) is None
    assert re.search(r"LOOK_VECTOR\s*=\s*\(\s*\d", accrual) is None
    assert re.search(r"alpha_nuisance_tail\s*=\s*0\.", accrual) is None
    assert "N_Pstar_train" in accrual and "N_Pstar_eval" in accrual
    assert "not candidate validation, profitability, alpha validation" in accrual
    assert "Development remains permanently non-OOS" in accrual
    assert "LOCKED_OOS=UNTOUCHED" in accrual
    assert "PSTAR_ADEQUACY=NOT_ASSESSED" in accrual
    assert (
        "OUTCOME_INGESTION_DEPENDENCY=PREFIX_GRID_MATERIALIZATION_REQUIRES_OUTCOME_INGESTION"
        in accrual
    )
    assert "DEVELOPMENT_REPEATED_LOOK_METHOD_NOT_JUSTIFIED" not in accrual
    assert "Daily BTC-USDC delivery-fee truth remains insufficient" not in accrual
    assert "cost-evidence evaluator still require implementation" not in accrual
    assert "OV1_S2_PRE_CANDIDATE_PSTAR_POLICY_V1=OWNER_APPROVED / PERSISTED" in status
    assert "K=(J-1)+2J+1+K_cost=3J+K_cost" in status
    assert "CANDIDATE_RULE=NOT_FROZEN" in status
    assert "NUMERIC_H=UNRESOLVED" in status
    assert "LOOK_VECTOR=UNRESOLVED" in status
    assert "FIRST_FORMAL_S2_TRIAL=NONE" in status
    assert "TRIAL_LEDGER=PASS_EMPTY" in status
    assert "LOCKED_OOS=UNTOUCHED" in status
    assert "VALIDATED_ALPHA=NO" in status
    assert "VALIDATED_EXECUTABLE_EV=NO" in status
    assert "LIVE=BLOCKED" in status
    assert "Candidate means/profitability remain forbidden pre-candidate inputs" in status
    assert (
        "IMPLEMENT ONLY THE MINIMUM S2 PHASE-SPECIFIC MARKET CAPTURE TRANSITION AND "
        "PROFILE-CAP ENFORCEMENT WITH DETERMINISTIC FIXTURES" in status
    )
    assert "NUISANCE_COVERAGE_POLICY=OV1_S2_NUISANCE_POLICY_V1 / OWNER_APPROVED / 0.95" in status
    assert (
        "NUISANCE_COVERAGE_POLICY=OV1_S2_NUISANCE_POLICY_V1 / OWNER_APPROVED / 0.95"
        in sample_adequacy
    )
    assert "LIVE=BLOCKED" in status
    assert "CANDIDATE_RULE=NOT_FROZEN" in status
    assert "FIRST_FORMAL_S2_TRIAL=NONE" in status
    assert "TRIAL_LEDGER=PASS_EMPTY" in status
    assert "LOCKED_OOS=UNTOUCHED" in status
    assert "R4B2_READY=NO" in status
    assert "No real capture, network outcome request/acquisition" in status
    assert "OV1_S2_PRE_CANDIDATE_PSTAR_POLICY_V1" in handoff
    assert (
        "IMPLEMENT ONLY THE MINIMUM S2 PHASE-SPECIFIC MARKET CAPTURE TRANSITION AND "
        "PROFILE-CAP ENFORCEMENT WITH DETERMINISTIC FIXTURES" in handoff
    )
