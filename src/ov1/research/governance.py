from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any

from ov1.research.git_lineage import git_commit_exists
from ov1.research.models import (
    CANONICAL_STAGE_ORDER,
    MATERIALIZATION_VERSION_V1,
    AcceptanceCriterion,
    ActorType,
    CanonicalProductFamily,
    CanonicalVenue,
    CostModelPolicy,
    DatasetSpec,
    EventType,
    EvidenceArtifact,
    EvidenceArtifactType,
    EvidenceProvenance,
    ExperimentPlan,
    ExternalLedgerAnchor,
    GovernancePolicySnapshot,
    Hypothesis,
    HypothesisClosed,
    HypothesisStatus,
    LedgerTrustLevel,
    MaterializedDataset,
    MaterializedDatasetSession,
    MaterializedDatasetTemporalGap,
    OOSAccess,
    OOSContamination,
    OOSLock,
    PlanSuperseded,
    PromotionDecision,
    PromotionReason,
    PromotionReasonCode,
    ResearchStage,
    SplitFold,
    SplitPlan,
    TimeRange,
    TrialCancelled,
    TrialDecision,
    TrialGovernanceRejected,
    TrialRejectionReason,
    TrialResult,
    TrialRunStatus,
    TrialStarted,
    TrialTechnicalFailure,
    content_hash,
    make_oos_lock,
)
from ov1.research.s2_quarantine import (
    S2_QUARANTINE_ID,
    S2_QUARANTINE_RECORD_SHA256,
)
from ov1.research.trial_ledger import (
    LedgerIntegrityError,
    ReplayState,
    TrialLedger,
    parameters_within_search_space,
    split_contained_in_dataset,
)
from ov1.research.trust import ExecutionTrustDomain, ProjectRepositoryIdentity


class ResearchActionRejected(ValueError):
    """A requested research action was rejected after preserving its attempt."""


def make_split_plan(
    *,
    development: TimeRange,
    validation: TimeRange,
    locked_oos: TimeRange,
    frozen_at_utc: datetime,
    purge_window_seconds: int,
    embargo_window_seconds: int,
    walk_forward_folds: tuple[SplitFold, ...] = (),
    oos_segment_id: str | None = None,
) -> SplitPlan:
    segment_id = oos_segment_id or f"sha256:{content_hash(locked_oos)}"
    identity = {
        "development": development,
        "validation": validation,
        "locked_oos": locked_oos,
        "s2_quarantine_id": S2_QUARANTINE_ID,
        "s2_quarantine_record_sha256": S2_QUARANTINE_RECORD_SHA256,
        "purge_window_seconds": purge_window_seconds,
        "embargo_window_seconds": embargo_window_seconds,
        "walk_forward_folds": walk_forward_folds,
        "causal_ordering": True,
        "timezone": "UTC",
        "oos_segment_id": segment_id,
    }
    split_plan_id = f"sha256:{content_hash(identity)}"
    return SplitPlan(
        split_plan_id=split_plan_id,
        frozen_at_utc=frozen_at_utc,
        s2_quarantine_id=S2_QUARANTINE_ID,
        s2_quarantine_record_sha256=S2_QUARANTINE_RECORD_SHA256,
        development=development,
        validation=validation,
        locked_oos=locked_oos,
        purge_window_seconds=purge_window_seconds,
        embargo_window_seconds=embargo_window_seconds,
        walk_forward_folds=walk_forward_folds,
        causal_ordering=True,
        timezone="UTC",
        oos_segment_id=segment_id,
    )


def make_materialized_dataset(
    *,
    dataset_spec_id: str,
    schema_version: str,
    source_artifact_ids: tuple[str, ...],
    artifact_hashes: tuple[str, ...],
    time_range: TimeRange,
    partition_ids: tuple[str, ...],
    normalization_version: str,
    transformation_version: str,
    created_at_utc: datetime,
    materialization_version: str = MATERIALIZATION_VERSION_V1,
    canonical_venue: CanonicalVenue | None = None,
    canonical_product_family: CanonicalProductFamily | None = None,
    canonical_scope_id: str | None = None,
    canonical_market_product_scope_id: str | None = None,
    raw_source_classes: tuple[str, ...] = (),
    causal_timestamp_requirements: tuple[str, ...] = (),
    constituent_sessions: tuple[MaterializedDatasetSession, ...] = (),
    temporal_gaps: tuple[MaterializedDatasetTemporalGap, ...] = (),
) -> MaterializedDataset:
    fields: dict[str, Any] = {
        "dataset_spec_id": dataset_spec_id,
        "schema_version": schema_version,
        "source_artifact_ids": source_artifact_ids,
        "artifact_hashes": artifact_hashes,
        "time_range": time_range,
        "partition_ids": partition_ids,
        "normalization_version": normalization_version,
        "transformation_version": transformation_version,
        "materialization_version": materialization_version,
        "canonical_venue": canonical_venue,
        "canonical_product_family": canonical_product_family,
        "canonical_scope_id": canonical_scope_id,
        "canonical_market_product_scope_id": canonical_market_product_scope_id,
        "raw_source_classes": raw_source_classes,
        "causal_timestamp_requirements": causal_timestamp_requirements,
        "constituent_sessions": constituent_sessions,
        "temporal_gaps": temporal_gaps,
        "created_at_utc": created_at_utc,
    }
    dataset_id = f"sha256:{MaterializedDataset.identity_for(fields)}"
    return MaterializedDataset(dataset_id=dataset_id, **fields)


def _criterion_passes(criterion: AcceptanceCriterion, metric: str) -> bool:
    observed = Decimal(metric)
    threshold = Decimal(criterion.threshold)
    operator = criterion.operator.value
    if operator == ">":
        return observed > threshold
    if operator == ">=":
        return observed >= threshold
    if operator == "<":
        return observed < threshold
    if operator == "<=":
        return observed <= threshold
    return observed == threshold


def _result_criteria_pass(
    plan: ExperimentPlan, result: TrialResult
) -> tuple[bool, tuple[str, ...]]:
    failures: list[str] = []
    for criterion in plan.acceptance_criteria:
        if not criterion.required:
            continue
        metric = result.metrics.get(criterion.metric_name)
        if metric is None or not _criterion_passes(criterion, metric):
            failures.append(criterion.metric_name)
    return not failures, tuple(failures)


def _evidence_matches_trial(state: ReplayState, trial: TrialStarted, result: TrialResult) -> bool:
    for evidence_id in result.evidence_refs:
        artifact = state.evidence_artifacts.get(evidence_id)
        if artifact is None or (
            artifact.artifact_type != EvidenceArtifactType.TRIAL_RESULT
            or artifact.producer_trial_id != trial.trial_id
            or artifact.code_commit != trial.code_commit
            or artifact.config_hash != trial.config_hash
            or artifact.dataset_id != trial.dataset_id
            or artifact.split_plan_id != trial.split_plan_id
            or artifact.plan_id != trial.plan_id
        ):
            return False
    for comparison in result.baseline_comparisons:
        artifact = state.evidence_artifacts.get(comparison.evidence_ref)
        if artifact is None or (
            artifact.artifact_type != EvidenceArtifactType.BASELINE_COMPARISON
            or artifact.producer_trial_id != trial.trial_id
            or artifact.baseline_id != comparison.baseline_id
            or artifact.code_commit != trial.code_commit
            or artifact.config_hash != trial.config_hash
            or artifact.dataset_id != trial.dataset_id
            or artifact.split_plan_id != trial.split_plan_id
            or artifact.plan_id != trial.plan_id
            or comparison.dataset_id != trial.dataset_id
            or comparison.split_plan_id != trial.split_plan_id
            or comparison.plan_id != trial.plan_id
            or comparison.trial_family_id != trial.trial_family_id
            or comparison.cost_model_ref != trial.cost_model_ref
        ):
            return False
    return True


def _baseline_evidence_matches(state: ReplayState, trial: TrialStarted, comparison: Any) -> bool:
    artifact = state.evidence_artifacts.get(comparison.evidence_ref)
    return bool(
        artifact is not None
        and artifact.artifact_type == EvidenceArtifactType.BASELINE_COMPARISON
        and artifact.producer_trial_id == trial.trial_id
        and artifact.baseline_id == comparison.baseline_id
        and artifact.code_commit == trial.code_commit
        and artifact.config_hash == trial.config_hash
        and artifact.dataset_id == trial.dataset_id
        and artifact.split_plan_id == trial.split_plan_id
        and artifact.plan_id == trial.plan_id
        and comparison.dataset_id == trial.dataset_id
        and comparison.split_plan_id == trial.split_plan_id
        and comparison.plan_id == trial.plan_id
        and comparison.trial_family_id == trial.trial_family_id
        and comparison.cost_model_ref == trial.cost_model_ref
    )


def _stage_result_passes(
    state: ReplayState,
    plan: ExperimentPlan,
    stage: ResearchStage,
    hypothesis_id: str,
    repository_identity: ProjectRepositoryIdentity,
) -> bool:
    if stage == ResearchStage.HYPOTHESIS:
        return hypothesis_id in state.hypotheses
    if stage == ResearchStage.SANITY:
        return (hypothesis_id, plan.plan_version) in state.plans
    registered_baselines = (
        set(state.governance_policy.baseline_registry)
        if state.governance_policy is not None
        and state.governance_policy.baseline_registry is not None
        else set()
    )
    policy = state.governance_policy
    if policy is None:
        return False
    for trial_id, start in state.trial_starts.items():
        result = state.trial_results.get(trial_id)
        if (
            start.hypothesis_id == hypothesis_id
            and start.plan_version == plan.plan_version
            and start.validation_stage == stage
            and result is not None
            and result.run_status == TrialRunStatus.COMPLETED
            and result.material_result_inspected
            and result.decision == TrialDecision.ELIGIBLE_FOR_NEXT_RESEARCH_GATE
            and _result_criteria_pass(plan, result)[0]
            and _evidence_matches_trial(state, start, result)
            and start.config_hash == policy.config_hash == plan.config_hash_expectation
            and not (
                (policy.require_clean_tree_for_promotion or plan.require_clean_tree_for_promotion)
                and start.repository_dirty
            )
            and git_commit_exists(start.code_commit, repository_identity)
            and start.cost_model_ref == plan.cost_model_ref
        ):
            comparisons = {item.baseline_id: item for item in result.baseline_comparisons}
            if all(
                not requirement.required
                or (
                    requirement.baseline_id in registered_baselines
                    and requirement.baseline_id in comparisons
                    and _baseline_evidence_matches(
                        state, start, comparisons[requirement.baseline_id]
                    )
                )
                for requirement in plan.baseline_requirements
            ):
                if stage == ResearchStage.LOCKED_OOS:
                    exact_locks = [
                        lock
                        for lock in state.oos_locks.values()
                        if lock.hypothesis_id == start.hypothesis_id
                        and lock.plan_id == start.plan_id
                        and lock.plan_version == start.plan_version
                        and lock.dataset_id == start.dataset_id
                        and lock.split_plan_id == start.split_plan_id
                        and lock.code_commit == start.code_commit
                        and lock.config_hash == start.config_hash
                        and state.is_lock_revealed(lock.lock_id)
                        and not state.has_oos_contamination(lock.lock_id)
                    ]
                    if not exact_locks:
                        continue
                return True
    return False


def evaluate_promotion(
    state: ReplayState,
    *,
    trial_id: str,
    requested_stage: ResearchStage,
    evaluated_at_utc: datetime,
    decision_id: str | None = None,
    ai_recommendation: str | None = None,
    owner_recommendation: str | None = None,
    known_baselines: set[str] | None = None,
    ledger: TrialLedger | None = None,
    historical_anchor: ExternalLedgerAnchor | None = None,
) -> PromotionDecision:
    # Only an ordinary bootstrap ledger or the explicit synthetic-test factory
    # can contribute trust context; callers cannot supply trust labels or receipts.
    if ledger is not None and type(ledger) is not TrialLedger:
        ledger = None
    repository_identity = (
        ledger.repository_identity
        if ledger is not None
        else ProjectRepositoryIdentity.discover_ov1()
    )
    execution_trust_domain = (
        ledger.execution_trust_domain if ledger is not None else ExecutionTrustDomain.PRODUCTION
    )
    external_anchor: ExternalLedgerAnchor | None = None
    external_anchor_verified = False
    if ledger is not None and historical_anchor is not None:
        if historical_anchor.anchored_at_utc <= evaluated_at_utc and ledger.verify_external_anchor(
            historical_anchor, state
        ):
            external_anchor = historical_anchor
            external_anchor_verified = True
    elif ledger is not None:
        external_anchor = ledger.request_external_anchor(state, evaluated_at_utc)
        external_anchor_verified = bool(
            external_anchor is not None
            and ledger.verify_external_anchor(external_anchor, state, require_current=True)
        )
    reasons: list[PromotionReason] = []

    def block(code: PromotionReasonCode, detail: str) -> None:
        reason = PromotionReason(code=code, detail=detail)
        if reason not in reasons:
            reasons.append(reason)

    start = state.trial_starts.get(trial_id)
    result = state.trial_results.get(trial_id)
    rejected_attempt = state.rejected_attempts.get(trial_id)
    evidence_refs: list[str] = []
    policy = state.governance_policy
    if policy is None:
        block(
            PromotionReasonCode.CONFIG_HASH_UNVERIFIED,
            "immutable governance policy snapshot is unavailable",
        )
        configured_baselines: set[str] = set()
    else:
        from ov1.research.config import load_research_config

        canonical_config = load_research_config()
        if (
            policy.config_hash != canonical_config.config_hash
            or policy.baseline_registry != canonical_config.baseline_registry
            or policy.require_clean_tree_for_promotion
            != canonical_config.require_clean_tree_for_promotion
        ):
            block(
                PromotionReasonCode.CONFIG_HASH_UNVERIFIED,
                "ledger policy snapshot does not match the repository governance config",
            )
        if policy.baseline_registry is None:
            block(
                PromotionReasonCode.BASELINE_REGISTRY_UNAVAILABLE,
                "promotion requires a registered baseline identity registry",
            )
            configured_baselines = set()
        else:
            configured_baselines = set(policy.baseline_registry)
    if not external_anchor_verified or external_anchor is None:
        block(
            PromotionReasonCode.EXTERNAL_LEDGER_ANCHOR_REQUIRED,
            "promotion requires a verified external monotonic ledger anchor",
        )
    if rejected_attempt is not None:
        block(
            PromotionReasonCode.INVALID_TRIAL_STATE,
            "governance-rejected attempt cannot be promoted",
        )
        if rejected_attempt.rejection_reason == "TRIAL_OUTSIDE_SEARCH_SPACE":
            block(
                PromotionReasonCode.TRIAL_OUTSIDE_SEARCH_SPACE,
                "attempted parameters were outside the frozen search space",
            )
        elif rejected_attempt.rejection_reason == "TRIAL_BUDGET_EXCEEDED":
            block(
                PromotionReasonCode.TRIAL_BUDGET_EXCEEDED,
                "attempt exceeded the preregistered trial budget",
            )
        elif rejected_attempt.rejection_reason == "PLAN_SUPERSEDED":
            block(PromotionReasonCode.PLAN_NOT_FROZEN, "attempt used a superseded plan version")
    if start is None:
        block(
            PromotionReasonCode.INVALID_TRIAL_STATE,
            "trial start is absent from verified ledger replay",
        )
    if result is None:
        block(PromotionReasonCode.INVALID_TRIAL_STATE, "material trial result is absent")

    plan: ExperimentPlan | None = None
    if start is not None:
        if start.hypothesis_id not in state.hypotheses:
            block(PromotionReasonCode.MISSING_HYPOTHESIS, "hypothesis registration is absent")
        plan = state.plans.get((start.hypothesis_id, start.plan_version))
        if plan is None:
            block(
                PromotionReasonCode.MISSING_PREREGISTRATION, "exact frozen plan version is absent"
            )
        elif state.current_plan_version.get(start.hypothesis_id) != start.plan_version:
            block(PromotionReasonCode.PLAN_NOT_FROZEN, "trial plan has been superseded")
        else:
            if (
                requested_stage not in plan.intended_stages
                or start.validation_stage != requested_stage
            ):
                block(
                    PromotionReasonCode.MISSING_VALIDATION_STAGE,
                    "requested stage was not preregistered for this trial",
                )
            else:
                not_applicable = {item.stage: item for item in plan.not_applicable_stage_policies}
                for stage in CANONICAL_STAGE_ORDER[: CANONICAL_STAGE_ORDER.index(requested_stage)]:
                    if stage in {ResearchStage.HYPOTHESIS, ResearchStage.SANITY}:
                        if not _stage_result_passes(
                            state, plan, stage, start.hypothesis_id, repository_identity
                        ):
                            block(
                                PromotionReasonCode.MISSING_VALIDATION_STAGE,
                                f"canonical governance predecessor {stage.value} is missing",
                            )
                        continue
                    if stage in plan.intended_stages:
                        if not _stage_result_passes(
                            state, plan, stage, start.hypothesis_id, repository_identity
                        ):
                            block(
                                PromotionReasonCode.MISSING_VALIDATION_STAGE,
                                f"canonical predecessor {stage.value} lacks an accepted result",
                            )
                    elif stage not in not_applicable:
                        block(
                            PromotionReasonCode.MISSING_VALIDATION_STAGE,
                            "canonical predecessor "
                            f"{stage.value} is neither completed nor explicitly NOT_APPLICABLE",
                        )

            if plan.dataset_spec_id not in state.dataset_specs:
                block(
                    PromotionReasonCode.DATASET_IDENTITY_MISMATCH,
                    "planned dataset specification is missing",
                )
            dataset = state.datasets.get(start.dataset_id)
            if dataset is None:
                block(
                    PromotionReasonCode.DATASET_NOT_MATERIALIZED,
                    "trial dataset has no materialized identity",
                )
            elif dataset.dataset_spec_id != plan.dataset_spec_id:
                block(
                    PromotionReasonCode.DATASET_IDENTITY_MISMATCH,
                    "materialized dataset does not match the frozen spec",
                )
            split_for_range = state.split_plans.get(start.split_plan_id)
            if (
                dataset is not None
                and split_for_range is not None
                and not split_contained_in_dataset(split_for_range, dataset)
            ):
                block(
                    PromotionReasonCode.SPLIT_MISMATCH,
                    "split ranges are not contained in the materialized dataset time range",
                )
            if (
                start.split_plan_id != plan.split_plan_id
                or start.split_plan_id not in state.split_plans
            ):
                block(
                    PromotionReasonCode.SPLIT_MISMATCH,
                    "trial split identity differs from its frozen plan",
                )
            if not parameters_within_search_space(start.parameters, plan):
                block(
                    PromotionReasonCode.TRIAL_OUTSIDE_SEARCH_SPACE,
                    "trial parameterization is outside the frozen space",
                )
            if (
                state.attempt_count_by_plan[(start.hypothesis_id, start.plan_version)]
                > plan.maximum_trial_budget
            ):
                block(
                    PromotionReasonCode.TRIAL_BUDGET_EXCEEDED,
                    "attempt count exceeds the preregistered plan budget",
                )
            if state.attempt_count_by_family[start.trial_family_id] < 1:
                block(
                    PromotionReasonCode.MISSING_TRIAL_COUNT_LINEAGE,
                    "family trial count cannot be reconstructed",
                )
            if state.attempt_count_by_multiple_testing_family[start.multiple_testing_family_id] < 1:
                block(
                    PromotionReasonCode.MISSING_TRIAL_COUNT_LINEAGE,
                    "multiple-testing family count cannot be reconstructed",
                )
            require_clean = bool(
                (policy.require_clean_tree_for_promotion if policy is not None else True)
                or plan.require_clean_tree_for_promotion
            )
            if require_clean and start.repository_dirty:
                block(PromotionReasonCode.DIRTY_OR_NONREPRODUCIBLE, "trial code state was dirty")
            expected_config_hash = policy.config_hash if policy is not None else None
            if (
                start.config_hash != plan.config_hash_expectation
                or start.config_hash != expected_config_hash
            ):
                block(
                    PromotionReasonCode.CONFIG_HASH_UNVERIFIED,
                    "trial config hash does not resolve to the registered canonical config",
                )
            if not git_commit_exists(start.code_commit, repository_identity):
                block(
                    PromotionReasonCode.CODE_COMMIT_UNVERIFIED,
                    "trial code commit does not exist in the verified local repository",
                )
            if (
                plan.economic_claim
                or plan.cost_model_policy
                in {
                    CostModelPolicy.REQUIRED,
                    CostModelPolicy.VERSIONED_REF,
                    CostModelPolicy.NOT_AVAILABLE_BLOCKING,
                }
            ) and (
                plan.cost_model_policy == CostModelPolicy.NOT_AVAILABLE_BLOCKING
                or not plan.cost_model_ref
                or start.cost_model_ref != plan.cost_model_ref
            ):
                block(
                    PromotionReasonCode.MISSING_COST_MODEL,
                    "economic promotion lacks the preregistered cost-model reference",
                )
            if plan.cost_model_policy == CostModelPolicy.NOT_APPLICABLE and plan.economic_claim:
                block(
                    PromotionReasonCode.MISSING_COST_MODEL,
                    "economic claim cannot waive cost-model evidence",
                )
            if result is not None:
                if (
                    result.run_status != TrialRunStatus.COMPLETED
                    or not result.material_result_inspected
                ):
                    block(
                        PromotionReasonCode.INVALID_TRIAL_STATE,
                        "trial has no inspected completed result",
                    )
                if result.decision != TrialDecision.ELIGIBLE_FOR_NEXT_RESEARCH_GATE:
                    block(
                        PromotionReasonCode.INVALID_TRIAL_STATE,
                        "trial decision does not request the next research gate",
                    )
                passed, failed = _result_criteria_pass(plan, result)
                if not passed:
                    block(
                        PromotionReasonCode.ACCEPTANCE_CRITERIA_FAILED,
                        "required criteria failed or lack metrics: " + ",".join(failed),
                    )
                if not result.evidence_refs:
                    block(
                        PromotionReasonCode.MISSING_MANDATORY_EVIDENCE,
                        "trial has no durable result evidence reference",
                    )
                elif not _evidence_matches_trial(state, start, result):
                    block(
                        PromotionReasonCode.EVIDENCE_LINEAGE_INVALID,
                        "trial evidence is missing, unregistered, or bound to different lineage",
                    )
                evidence_refs.extend(result.evidence_refs)
                comparisons = {
                    comparison.baseline_id: comparison for comparison in result.baseline_comparisons
                }
                effective_baselines = configured_baselines
                if known_baselines is not None:
                    effective_baselines &= known_baselines
                for baseline in plan.baseline_requirements:
                    if baseline.baseline_id not in effective_baselines:
                        block(
                            PromotionReasonCode.MISSING_BASELINE,
                            f"baseline is not in the governance registry: {baseline.baseline_id}",
                        )
                    if baseline.required and baseline.baseline_id not in comparisons:
                        block(
                            PromotionReasonCode.MISSING_BASELINE,
                            f"required baseline missing: {baseline.baseline_id}",
                        )
                    elif baseline.required:
                        comparison = comparisons[baseline.baseline_id]
                        if not _baseline_evidence_matches(state, start, comparison):
                            block(
                                PromotionReasonCode.BASELINE_LINEAGE_MISMATCH,
                                "baseline lineage/evidence does not match the trial: "
                                f"{baseline.baseline_id}",
                            )
                        evidence_refs.append(comparison.evidence_ref)

            if requested_stage.value in {
                ResearchStage.LOCKED_OOS.value,
                ResearchStage.BENCHMARK_COMPARISON.value,
                ResearchStage.PAPER_ELIGIBILITY_REVIEW.value,
            }:
                matching_locks = [
                    lock
                    for lock in state.oos_locks.values()
                    if lock.hypothesis_id == start.hypothesis_id
                    and lock.plan_id == start.plan_id
                    and lock.plan_version == start.plan_version
                    and lock.plan_hash == plan.plan_hash
                    and lock.dataset_id == start.dataset_id
                    and lock.split_plan_id == start.split_plan_id
                    and lock.code_commit == start.code_commit
                    and lock.config_hash == start.config_hash
                ]
                if not matching_locks:
                    block(
                        PromotionReasonCode.MISSING_OOS_LOCK,
                        "no OOS lock binds the exact trial design",
                    )
                else:
                    lock = matching_locks[-1]
                    accesses = [
                        access
                        for access in state.oos_accesses.values()
                        if access.lock_id == lock.lock_id and access.metrics_revealed
                    ]
                    if not accesses:
                        block(
                            PromotionReasonCode.MISSING_OOS_LOCK,
                            "locked OOS metrics have not been durably accessed",
                        )
                    if state.has_oos_contamination(lock.lock_id):
                        block(
                            PromotionReasonCode.OOS_CONTAMINATED,
                            "OOS was revealed before a later design version",
                        )
                    evidence_refs.extend(
                        access.result_evidence_ref
                        for access in accesses
                        if access.result_evidence_ref is not None
                    )

    provenance = [state.evidence_provenance.get(item) for item in evidence_refs]
    if execution_trust_domain == ExecutionTrustDomain.SYNTHETIC_TEST_ONLY and any(
        value != EvidenceProvenance.SYNTHETIC_TEST for value in provenance
    ):
        block(
            PromotionReasonCode.SYNTHETIC_WITNESS_CANNOT_ANCHOR_REAL_EVIDENCE,
            "synthetic test context may advance only synthetic registered evidence",
        )
    if execution_trust_domain == ExecutionTrustDomain.PRODUCTION and any(
        value != EvidenceProvenance.REAL_RESEARCH for value in provenance
    ):
        block(
            PromotionReasonCode.EVIDENCE_LINEAGE_INVALID,
            "promotion evidence lacks registered real-research producer provenance",
        )

    if ai_recommendation and reasons:
        block(
            PromotionReasonCode.AI_RECOMMENDATION_ONLY,
            "AI recommendation cannot replace missing deterministic evidence",
        )
    if owner_recommendation and reasons:
        block(
            PromotionReasonCode.OWNER_RECOMMENDATION_ONLY,
            "owner recommendation cannot replace missing deterministic evidence",
        )
    return PromotionDecision(
        decision_id=decision_id or uuid.uuid4().hex,
        trial_id=trial_id,
        evaluated_at_utc=evaluated_at_utc,
        requested_stage=requested_stage,
        eligible_for_next_research_gate=not reasons,
        blockers=tuple(reasons),
        evidence_refs=tuple(dict.fromkeys(evidence_refs)),
        ledger_trust_level=(
            LedgerTrustLevel.EXTERNAL_MONOTONIC_ANCHOR_VERIFIED
            if external_anchor_verified and external_anchor is not None
            else LedgerTrustLevel.ROLLBACK_PROTECTION_UNAVAILABLE
        ),
        external_anchor=(external_anchor if external_anchor_verified else None),
        ai_recommendation=ai_recommendation,
        owner_recommendation=owner_recommendation,
    )


def recompute_promotion_event(
    state: ReplayState, recorded: PromotionDecision, ledger: TrialLedger
) -> PromotionDecision:
    return evaluate_promotion(
        state,
        trial_id=recorded.trial_id,
        requested_stage=recorded.requested_stage,
        evaluated_at_utc=recorded.evaluated_at_utc,
        decision_id=recorded.decision_id,
        ai_recommendation=recorded.ai_recommendation,
        owner_recommendation=recorded.owner_recommendation,
        ledger=ledger,
        historical_anchor=recorded.external_anchor,
    )


class ResearchGovernance:
    """Typed operations over the one append-only OV1 research ledger."""

    def __init__(
        self,
        ledger: TrialLedger,
        baseline_registry: tuple[str, ...] | None = None,
        *,
        require_clean_tree_for_promotion: bool = True,
        config_hash: str | None = None,
    ) -> None:
        if type(ledger) is not TrialLedger:
            raise TypeError("ResearchGovernance accepts only the trusted TrialLedger type")
        self.ledger = ledger
        if baseline_registry is not None and len(set(baseline_registry)) != len(baseline_registry):
            raise ValueError("baseline registry entries must be unique")
        self.baseline_registry = tuple(baseline_registry) if baseline_registry is not None else None
        self.require_clean_tree_for_promotion = require_clean_tree_for_promotion
        if config_hash is None:
            from ov1.research.config import load_research_config

            config_hash = load_research_config().config_hash
        self.config_hash = config_hash

    def _ensure_policy_snapshot(self, at_utc: datetime) -> None:
        state = self.ledger.replay()
        expected = GovernancePolicySnapshot(
            registered_at_utc=at_utc,
            baseline_registry=self.baseline_registry,
            config_hash=self.config_hash,
            require_clean_tree_for_promotion=self.require_clean_tree_for_promotion,
        )
        if state.governance_policy is None:
            self.ledger.append(
                EventType.GOVERNANCE_POLICY_REGISTERED,
                expected,
                occurred_at_utc=at_utc,
            )
        elif (
            state.governance_policy.baseline_registry != expected.baseline_registry
            or state.governance_policy.config_hash != expected.config_hash
            or state.governance_policy.require_clean_tree_for_promotion
            != expected.require_clean_tree_for_promotion
        ):
            raise ResearchActionRejected("immutable ledger governance policy differs from config")

    def register_hypothesis(self, hypothesis: Hypothesis) -> None:
        self._ensure_policy_snapshot(hypothesis.created_at_utc)
        self.ledger.append(
            EventType.HYPOTHESIS_REGISTERED,
            hypothesis,
            occurred_at_utc=hypothesis.created_at_utc,
        )

    def close_hypothesis(
        self,
        *,
        hypothesis_id: str,
        status: HypothesisStatus,
        reason: str,
        actor_type: ActorType,
        occurred_at_utc: datetime,
    ) -> None:
        if status == HypothesisStatus.OPEN:
            raise ValueError("close status must be REJECTED or CLOSED")
        self._ensure_policy_snapshot(occurred_at_utc)
        self.ledger.append(
            EventType.HYPOTHESIS_CLOSED,
            HypothesisClosed(
                hypothesis_id=hypothesis_id,
                status=status,
                reason=reason,
                actor_type=actor_type,
                occurred_at_utc=occurred_at_utc,
            ),
            occurred_at_utc=occurred_at_utc,
        )

    def record_correction(
        self,
        *,
        original_event_id: str,
        reason: str,
        actor_type: ActorType,
        corrected_fields: dict[str, str],
        occurred_at_utc: datetime,
    ) -> None:
        from ov1.research.models import CorrectionRecorded

        self._ensure_policy_snapshot(occurred_at_utc)
        self.ledger.append(
            EventType.CORRECTION_RECORDED,
            CorrectionRecorded(
                original_event_id=original_event_id,
                reason=reason,
                actor_type=actor_type,
                occurred_at_utc=occurred_at_utc,
                corrected_fields=corrected_fields,
            ),
            occurred_at_utc=occurred_at_utc,
        )

    def register_dataset_spec(self, spec: DatasetSpec) -> None:
        self._ensure_policy_snapshot(spec.created_at_utc)
        self.ledger.append(
            EventType.DATASET_SPEC_REGISTERED,
            spec,
            occurred_at_utc=spec.created_at_utc,
        )

    def materialize_dataset(self, dataset: MaterializedDataset) -> None:
        self._ensure_policy_snapshot(dataset.created_at_utc)
        self.ledger.append(
            EventType.DATASET_MATERIALIZED,
            dataset,
            occurred_at_utc=dataset.created_at_utc,
        )

    def freeze_split(self, split: SplitPlan) -> None:
        self._ensure_policy_snapshot(split.frozen_at_utc)
        self.ledger.append(
            EventType.SPLIT_PLAN_FROZEN,
            split,
            occurred_at_utc=split.frozen_at_utc,
        )

    def freeze_plan(self, plan: ExperimentPlan) -> None:
        self._ensure_policy_snapshot(plan.frozen_at_utc)
        before = self.ledger.replay()
        prior = before.current_plan(plan.hypothesis_id)
        self.ledger.append(
            EventType.PLAN_FROZEN,
            plan,
            occurred_at_utc=plan.frozen_at_utc,
        )
        if prior is not None:
            self.ledger.append(
                EventType.PLAN_SUPERSEDED,
                PlanSuperseded(
                    hypothesis_id=plan.hypothesis_id,
                    prior_plan_id=prior.plan_id,
                    prior_plan_version=prior.plan_version,
                    replacement_plan_id=plan.plan_id,
                    replacement_plan_version=plan.plan_version,
                    reason="VERSIONED_DESIGN_CHANGE",
                    actor_type=ActorType.HUMAN,
                    occurred_at_utc=plan.frozen_at_utc,
                ),
                occurred_at_utc=plan.frozen_at_utc,
            )
        after = self.ledger.replay()
        for lock_id, lock in before.oos_locks.items():
            if (
                lock.hypothesis_id == plan.hypothesis_id
                and before.is_lock_revealed(lock_id)
                and lock_id not in after.contaminated_locks
            ):
                continue
            if (
                lock.hypothesis_id == plan.hypothesis_id
                and before.is_lock_revealed(lock_id)
                and not any(
                    event.event_type == EventType.OOS_CONTAMINATED
                    and event.payload.lock_id == lock_id
                    for event in after.events
                )
            ):
                self.ledger.append(
                    EventType.OOS_CONTAMINATED,
                    OOSContamination(
                        lock_id=lock_id,
                        hypothesis_id=plan.hypothesis_id,
                        oos_segment_id=lock.oos_segment_id,
                        contaminated_at_utc=plan.frozen_at_utc,
                        reason="DESIGN_CHANGED_AFTER_REVEAL",
                        replacement_plan_id=plan.plan_id,
                        replacement_plan_version=plan.plan_version,
                    ),
                    occurred_at_utc=plan.frozen_at_utc,
                )

    def start_trial(
        self,
        trial: TrialStarted,
        *,
        inspected_metrics: dict[str, str] | None = None,
    ) -> None:
        state = self.ledger.replay()
        plan = state.plans.get((trial.hypothesis_id, trial.plan_version))
        if plan is None or plan.plan_id != trial.plan_id:
            raise ResearchActionRejected("trial requires an existing frozen plan")
        reason: TrialRejectionReason | None = None
        if state.current_plan_version.get(trial.hypothesis_id) != trial.plan_version:
            reason = "PLAN_SUPERSEDED"
        elif not parameters_within_search_space(trial.parameters, plan):
            reason = "TRIAL_OUTSIDE_SEARCH_SPACE"
        elif (
            state.attempt_count_by_plan[(trial.hypothesis_id, trial.plan_version)]
            >= plan.maximum_trial_budget
        ):
            reason = "TRIAL_BUDGET_EXCEEDED"
        if reason is not None:
            rejected = TrialGovernanceRejected(
                trial_id=trial.trial_id,
                trial_family_id=trial.trial_family_id,
                multiple_testing_family_id=trial.multiple_testing_family_id,
                trial_sequence_number=state.attempt_count_by_family[trial.trial_family_id] + 1,
                hypothesis_id=trial.hypothesis_id,
                multiplicity_root_hypothesis_id=trial.multiplicity_root_hypothesis_id,
                plan_id=trial.plan_id,
                plan_version=trial.plan_version,
                plan_hash=trial.plan_hash,
                dataset_id=trial.dataset_id,
                split_plan_id=trial.split_plan_id,
                code_commit=trial.code_commit,
                branch_ref=trial.branch_ref,
                repository_dirty=trial.repository_dirty,
                config_hash=trial.config_hash,
                cost_model_ref=trial.cost_model_ref,
                random_seed=trial.random_seed,
                validation_stage=trial.validation_stage,
                parameters=trial.parameters,
                actor_type=trial.actor_type,
                attempted_at_utc=trial.started_at_utc,
                rejection_reason=reason,
                material_result_inspected=bool(inspected_metrics),
                metrics=inspected_metrics or {},
            )
            self.ledger.append(
                EventType.TRIAL_GOVERNANCE_REJECTED,
                rejected,
                occurred_at_utc=trial.started_at_utc,
            )
            raise ResearchActionRejected(reason)
        self.ledger.append(EventType.TRIAL_STARTED, trial, occurred_at_utc=trial.started_at_utc)

    def complete_trial(self, result: TrialResult) -> None:
        self.ledger.append(
            EventType.TRIAL_COMPLETED,
            result,
            occurred_at_utc=result.completed_at_utc,
        )

    def record_technical_failure(self, failure: TrialTechnicalFailure) -> None:
        self.ledger.append(
            EventType.TRIAL_TECHNICAL_FAILURE,
            failure,
            occurred_at_utc=failure.failed_at_utc,
        )

    def cancel_trial(self, cancellation: TrialCancelled) -> None:
        self.ledger.append(
            EventType.TRIAL_CANCELLED,
            cancellation,
            occurred_at_utc=cancellation.cancelled_at_utc,
        )

    def lock_oos(
        self,
        *,
        hypothesis_id: str,
        plan_id: str,
        plan_version: int,
        dataset_id: str,
        split_plan_id: str,
        code_commit: str,
        config_hash: str,
        locked_at_utc: datetime,
    ) -> OOSLock:
        self._ensure_policy_snapshot(locked_at_utc)
        state = self.ledger.replay()
        plan = state.plans.get((hypothesis_id, plan_version))
        split = state.split_plans.get(split_plan_id)
        if plan is None or split is None:
            raise ResearchActionRejected("OOS lock requires a frozen plan and split")
        lock = make_oos_lock(
            hypothesis_id=hypothesis_id,
            plan_id=plan_id,
            plan_version=plan_version,
            plan_hash=plan.plan_hash,
            dataset_id=dataset_id,
            split_plan_id=split_plan_id,
            oos_segment_id=split.oos_segment_id,
            code_commit=code_commit,
            config_hash=config_hash,
            locked_at_utc=locked_at_utc,
        )
        self.ledger.append(EventType.OOS_LOCKED, lock, occurred_at_utc=locked_at_utc)
        return lock

    def record_oos_access(self, access: OOSAccess) -> None:
        self._ensure_policy_snapshot(access.accessed_at_utc)
        self.ledger.append(EventType.OOS_ACCESSED, access, occurred_at_utc=access.accessed_at_utc)

    def register_evidence_artifact(self, artifact: EvidenceArtifact) -> None:
        self._ensure_policy_snapshot(artifact.created_at_utc)
        self.ledger.append(
            EventType.EVIDENCE_ARTIFACT_REGISTERED,
            artifact,
            occurred_at_utc=artifact.created_at_utc,
        )

    def evaluate_promotion(
        self,
        *,
        trial_id: str,
        requested_stage: ResearchStage,
        evaluated_at_utc: datetime,
        ai_recommendation: str | None = None,
        owner_recommendation: str | None = None,
    ) -> PromotionDecision:
        try:
            state = self.ledger.replay()
        except LedgerIntegrityError:
            return PromotionDecision(
                decision_id=uuid.uuid4().hex,
                trial_id=trial_id,
                evaluated_at_utc=evaluated_at_utc,
                requested_stage=requested_stage,
                eligible_for_next_research_gate=False,
                blockers=(
                    PromotionReason(
                        code=PromotionReasonCode.INVALID_LEDGER,
                        detail="ledger integrity verification failed",
                    ),
                ),
                ai_recommendation=ai_recommendation,
                owner_recommendation=owner_recommendation,
            )
        if state.governance_policy is None:
            self._ensure_policy_snapshot(evaluated_at_utc)
            state = self.ledger.replay()
        decision = evaluate_promotion(
            state,
            trial_id=trial_id,
            requested_stage=requested_stage,
            evaluated_at_utc=evaluated_at_utc,
            ai_recommendation=ai_recommendation,
            owner_recommendation=owner_recommendation,
            ledger=self.ledger,
        )
        self.ledger.append_promotion(decision)
        return decision


def yaml_safe_summary(state: ReplayState) -> dict[str, Any]:
    """Small JSON-safe summary used by the operator CLI."""
    return {
        "verification_status": (
            "LOCAL_INTEGRITY_VERIFIED" if state.events else "NO_LEDGER_HISTORY_TO_VERIFY"
        ),
        "ledger_integrity": (
            LedgerTrustLevel.LOCAL_INTEGRITY_VERIFIED.value
            if state.events
            else "NO_LEDGER_HISTORY_TO_VERIFY"
        ),
        "rollback_protection": LedgerTrustLevel.ROLLBACK_PROTECTION_UNAVAILABLE.value,
        "external_anchor_provider": "NOT_CONFIGURED_IN_PRODUCTION",
        "hypotheses": sorted(state.hypotheses),
        "plans": [
            {
                "hypothesis_id": hypothesis_id,
                "plan_id": plan.plan_id,
                "plan_version": version,
                "trial_family_id": plan.trial_family_id,
                "budget": plan.maximum_trial_budget,
            }
            for (hypothesis_id, version), plan in sorted(state.plans.items())
        ],
        "trial_counts": {
            family_id: state.trial_count(family_id)
            for family_id in sorted(state.attempt_count_by_family)
        },
        "multiple_testing_counts": {
            family_id: state.multiplicity_count(family_id)
            for family_id in sorted(state.attempt_count_by_multiple_testing_family)
        },
        "multiplicity_root_attempt_counts": dict(
            sorted(state.attempt_count_by_multiplicity_root.items())
        ),
        "evidence_artifact_count": len(state.evidence_artifacts),
        "trials": [
            {
                "trial_id": trial_id,
                "hypothesis_id": start.hypothesis_id,
                "plan_id": start.plan_id,
                "plan_version": start.plan_version,
                "trial_family_id": start.trial_family_id,
                "multiple_testing_family_id": start.multiple_testing_family_id,
                "trial_sequence_number": start.trial_sequence_number,
                "dataset_id": start.dataset_id,
                "split_plan_id": start.split_plan_id,
                "stage": start.validation_stage.value,
                "result_status": (
                    state.trial_results[trial_id].run_status.value
                    if trial_id in state.trial_results
                    else "TECHNICAL_FAILURE"
                    if trial_id in state.technical_failures
                    else "CANCELLED"
                    if trial_id in state.cancelled_trials
                    else "STARTED"
                ),
                "decision": (
                    state.trial_results[trial_id].decision.value
                    if trial_id in state.trial_results
                    else None
                ),
                "metrics": (
                    state.trial_results[trial_id].metrics if trial_id in state.trial_results else {}
                ),
            }
            for trial_id, start in sorted(state.trial_starts.items())
        ]
        + [
            {
                "trial_id": trial_id,
                "hypothesis_id": rejected.hypothesis_id,
                "plan_id": rejected.plan_id,
                "plan_version": rejected.plan_version,
                "trial_family_id": rejected.trial_family_id,
                "multiple_testing_family_id": rejected.multiple_testing_family_id,
                "trial_sequence_number": rejected.trial_sequence_number,
                "stage": rejected.validation_stage.value,
                "result_status": "GOVERNANCE_REJECTED",
                "decision": rejected.rejection_reason,
                "metrics": rejected.metrics,
            }
            for trial_id, rejected in sorted(state.rejected_attempts.items())
        ],
        "oos": {
            lock_id: {
                "revealed": state.is_lock_revealed(lock_id),
                "contaminated": state.has_oos_contamination(lock_id),
                "dataset_id": state.oos_locks[lock_id].dataset_id,
                "split_plan_id": state.oos_locks[lock_id].split_plan_id,
                "oos_segment_id": state.oos_locks[lock_id].oos_segment_id,
                "locked_at_utc": state.oos_locks[lock_id].locked_at_utc.isoformat(),
                "locked_oos_range": {
                    "start_utc": state.split_plans[
                        state.oos_locks[lock_id].split_plan_id
                    ].locked_oos.start_utc.isoformat(),
                    "end_utc": state.split_plans[
                        state.oos_locks[lock_id].split_plan_id
                    ].locked_oos.end_utc.isoformat(),
                },
                "canonical_market_product_scope_id": state.dataset_specs[
                    state.datasets[state.oos_locks[lock_id].dataset_id].dataset_spec_id
                ].canonical_market_product_scope_id,
            }
            for lock_id in sorted(state.oos_locks)
        },
    }
