from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

from ov1.research.governance import (
    ResearchGovernance,
    make_materialized_dataset,
    make_split_plan,
)
from ov1.research.models import (
    AcceptanceCriterion,
    ActorType,
    BaselineComparison,
    BaselineRequirement,
    ComparisonOperator,
    CostModelPolicy,
    DatasetSpec,
    ExperimentPlan,
    Hypothesis,
    MaterializedDataset,
    MultiplicityControlState,
    ResearchStage,
    SearchParameter,
    SearchValueType,
    SplitPlan,
    TimeRange,
    TrialDecision,
    TrialResult,
    TrialRunStatus,
    TrialStarted,
)
from ov1.research.trial_ledger import TrialLedger


def when(day: int, hour: int = 0) -> datetime:
    return datetime(2026, 9, day, hour, 0, tzinfo=UTC)


def data_time_range(start_day: int, end_day: int) -> TimeRange:
    return TimeRange(
        start_utc=datetime(2020, 1, start_day, tzinfo=UTC),
        end_utc=datetime(2020, 1, end_day, tzinfo=UTC),
    )


def make_spec() -> DatasetSpec:
    return DatasetSpec(
        dataset_spec_id="synthetic-btc-options-spec",
        venue_product_scope="synthetic-deribit-btc-options",
        instrument_selection_rule="SYNTHETIC_FIXTURE_SYMBOL_RULE",
        time_range=data_time_range(1, 20),
        causal_timestamp_requirements=("available_at_utc", "event_time_utc"),
        raw_source_classes=("SYNTHETIC_TEST_FIXTURE",),
        normalization_version_intent="normalizer-synthetic-v1",
        split_intent="split-synthetic-v1",
        created_at_utc=when(1),
        notes="SYNTHETIC TEST FIXTURE; no market data",
    )


def make_dataset(spec_id: str = "synthetic-btc-options-spec") -> MaterializedDataset:
    return make_materialized_dataset(
        dataset_spec_id=spec_id,
        schema_version="synthetic-schema-v1",
        source_artifact_ids=("synthetic-source-a", "synthetic-source-b"),
        artifact_hashes=("a" * 64, "b" * 64),
        time_range=data_time_range(1, 10),
        partition_ids=("synthetic-partition-1",),
        normalization_version="normalizer-synthetic-v1",
        transformation_version="features-synthetic-v1",
        created_at_utc=when(2),
    )


def make_split(frozen_at: datetime | None = None) -> SplitPlan:
    return make_split_plan(
        development=data_time_range(1, 4),
        validation=data_time_range(4, 5),
        locked_oos=data_time_range(5, 6),
        frozen_at_utc=frozen_at or when(3),
        purge_window_seconds=0,
        embargo_window_seconds=0,
    )


def make_hypothesis(created_at: datetime | None = None) -> Hypothesis:
    return Hypothesis(
        hypothesis_id="synthetic-hypothesis-1",
        title="Synthetic governance demonstration",
        statement="A synthetic threshold fixture changes a synthetic metric.",
        mechanism_rationale="Demonstrates deterministic governance only.",
        expected_observable_effect="Synthetic metric is at least the fixture threshold.",
        falsification_conditions=("synthetic metric is below zero",),
        known_failure_modes=("fixture corruption", "serialization failure"),
        strategy_model_family="synthetic-family-v1",
        created_at_utc=created_at or when(1),
        created_by_actor_type=ActorType.HUMAN,
        source_references=("SYNTHETIC_TEST_FIXTURE",),
        notes="No real research claim.",
    )


def make_plan(
    split: SplitPlan | None = None,
    *,
    plan_id: str = "synthetic-plan-1",
    version: int = 1,
    created_at: datetime | None = None,
    frozen_at: datetime | None = None,
    stages: tuple[ResearchStage, ...] = (
        ResearchStage.DEVELOPMENT,
        ResearchStage.LOCKED_OOS,
    ),
    maximum_trial_budget: int = 10,
    cost_model_policy: CostModelPolicy = CostModelPolicy.VERSIONED_REF,
    cost_model_ref: str | None = "synthetic-cost-model-v1",
    economic_claim: bool = True,
) -> ExperimentPlan:
    active_split = split or make_split()
    return ExperimentPlan(
        plan_id=plan_id,
        hypothesis_id="synthetic-hypothesis-1",
        plan_version=version,
        created_at_utc=created_at or when(3),
        frozen_at_utc=frozen_at or when(4),
        dataset_spec_id="synthetic-btc-options-spec",
        split_plan_id=active_split.split_plan_id,
        trial_family_id="synthetic-family-counts-1",
        search_space=(
            SearchParameter(
                name="threshold",
                value_type=SearchValueType.NUMBER,
                minimum="0.1",
                maximum="1.0",
            ),
        ),
        maximum_trial_budget=maximum_trial_budget,
        baseline_requirements=(BaselineRequirement(baseline_id="cash_no_trade", required=True),),
        cost_model_policy=cost_model_policy,
        cost_model_ref=cost_model_ref,
        economic_claim=economic_claim,
        metrics=("net_return",),
        acceptance_criteria=(
            AcceptanceCriterion(
                metric_name="net_return",
                operator=ComparisonOperator.GTE,
                threshold="0",
                unit="synthetic_units",
                evaluation_scope="synthetic_fixture",
            ),
        ),
        failure_modes=("synthetic negative result",),
        randomness_policy="fixed-synthetic-seed-v1",
        intended_stages=stages,
        locked_oos_intended=True,
        multiple_testing_family_id="synthetic-multiplicity-family",
        code_commit_expectation="ANY_CLEAN_COMMIT",
        config_hash_expectation="2" * 64,
        require_clean_tree_for_promotion=True,
        notes="SYNTHETIC GOVERNANCE DEMONSTRATION ONLY",
    )


def make_trial(
    trial_id: str,
    sequence: int,
    *,
    plan: ExperimentPlan | None = None,
    dataset: MaterializedDataset | None = None,
    split: SplitPlan | None = None,
    at: datetime | None = None,
    actor: ActorType = ActorType.HUMAN,
    stage: ResearchStage = ResearchStage.DEVELOPMENT,
    dirty: bool = False,
    parameters: dict[str, str | int | bool] | None = None,
    cost_model_ref: str | None = "synthetic-cost-model-v1",
) -> TrialStarted:
    active_plan = plan or make_plan(split)
    active_split = split or make_split()
    active_dataset = dataset or make_dataset()
    return TrialStarted(
        trial_id=trial_id,
        trial_family_id=active_plan.trial_family_id,
        multiple_testing_family_id=active_plan.multiple_testing_family_id,
        trial_sequence_number=sequence,
        hypothesis_id=active_plan.hypothesis_id,
        plan_id=active_plan.plan_id,
        plan_version=active_plan.plan_version,
        plan_hash=active_plan.plan_hash,
        dataset_id=active_dataset.dataset_id,
        split_plan_id=active_split.split_plan_id,
        code_commit="1" * 40,
        branch_ref="task/synthetic-governance-fixture",
        repository_dirty=dirty,
        config_hash=active_plan.config_hash_expectation,
        cost_model_policy=active_plan.cost_model_policy,
        cost_model_ref=cost_model_ref,
        parameters=parameters or {"threshold": "0.5"},
        random_seed="synthetic-seed-1",
        started_at_utc=at or when(5),
        actor_type=actor,
        validation_stage=stage,
        runtime_versions={"python": "3.12.x", "ov1": "synthetic-fixture"},
    )


def make_result(
    trial_id: str,
    *,
    at: datetime | None = None,
    metric: str = "0.1",
    inspected: bool = True,
    decision: TrialDecision | None = None,
    include_baseline: bool = True,
) -> TrialResult:
    comparisons: tuple[BaselineComparison, ...] = ()
    if include_baseline:
        comparisons = (
            BaselineComparison(
                baseline_id="cash_no_trade",
                evidence_ref="SYNTHETIC_BASELINE_COMPARISON_FIXTURE",
                metrics_hash="3" * 64,
            ),
        )
    return TrialResult(
        trial_id=trial_id,
        completed_at_utc=at or when(6),
        run_status=TrialRunStatus.COMPLETED,
        metrics={"net_return": metric} if inspected else {},
        criteria_results={"net_return": Decimal(metric) >= 0} if inspected else {},
        baseline_comparisons=comparisons,
        evidence_refs=("SYNTHETIC_TRIAL_RESULT_FIXTURE",) if inspected else (),
        material_result_inspected=inspected,
        failure_reason=None if metric != "-0.1" else "synthetic negative result",
        decision=decision
        or (
            TrialDecision.ELIGIBLE_FOR_NEXT_RESEARCH_GATE
            if Decimal(metric) >= 0
            else TrialDecision.REJECT
        ),
        multiple_testing_controls={
            "DSR": MultiplicityControlState.REQUIRED_LATER,
            "PBO": MultiplicityControlState.REQUIRED_LATER,
        },
    )


def seed_governance(
    path: str | Path,
    *,
    hypothesis: Hypothesis | None = None,
    spec: DatasetSpec | None = None,
    dataset: MaterializedDataset | None = None,
    split: SplitPlan | None = None,
    plan: ExperimentPlan | None = None,
    materialize: bool = True,
) -> tuple[
    ResearchGovernance,
    TrialLedger,
    Hypothesis,
    DatasetSpec,
    MaterializedDataset,
    SplitPlan,
    ExperimentPlan,
]:
    active_hypothesis = hypothesis or make_hypothesis()
    active_spec = spec or make_spec()
    active_dataset = dataset or make_dataset(active_spec.dataset_spec_id)
    active_split = split or make_split()
    active_plan = plan or make_plan(active_split)
    ledger = TrialLedger(path)
    governance = ResearchGovernance(ledger, ("cash_no_trade", "always_atm_straddle"))
    governance.register_hypothesis(active_hypothesis)
    governance.register_dataset_spec(active_spec)
    if materialize:
        governance.materialize_dataset(active_dataset)
    governance.freeze_split(active_split)
    governance.freeze_plan(active_plan)
    return (
        governance,
        ledger,
        active_hypothesis,
        active_spec,
        active_dataset,
        active_split,
        active_plan,
    )
