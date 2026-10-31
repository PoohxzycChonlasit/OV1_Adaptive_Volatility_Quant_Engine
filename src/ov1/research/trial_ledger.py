from __future__ import annotations

import hashlib
import json
import os
import re
import uuid
from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, cast

from pydantic import BaseModel, ValidationError

from ov1.research.config import load_research_config
from ov1.research.json_strict import strict_json_loads
from ov1.research.models import (
    _ZERO_HASH,
    EVENT_ADAPTER,
    MATERIALIZATION_VERSION_V2,
    CorrectionRecorded,
    DatasetSpec,
    EventType,
    EvidenceArtifact,
    EvidenceArtifactType,
    EvidenceProvenance,
    ExperimentPlan,
    GovernancePolicySnapshot,
    Hypothesis,
    HypothesisClosed,
    LedgerEvent,
    LedgerTrustLevel,
    MaterializedDataset,
    OOSAccess,
    OOSContamination,
    OOSLock,
    PlanSuperseded,
    PromotionAnchorReceipt,
    PromotionDecision,
    ResearchStage,
    SearchValueType,
    SplitPlan,
    TrialCancelled,
    TrialGovernanceRejected,
    TrialResult,
    TrialStarted,
    TrialTechnicalFailure,
    calculate_event_hash,
    canonical_decimal_string,
    canonical_json,
    canonical_product_family_id,
    canonical_venue_id,
    content_hash,
)
from ov1.research.trust import (
    AnchorTrustDomain,
    ExecutionTrustDomain,
    ExternalAnchorProvider,
    ProjectRepositoryIdentity,
    trusted_provider_for_config,
)


class LedgerIntegrityError(ValueError):
    """Raised when a ledger is malformed, reordered, duplicated, or tampered with."""


class LedgerWriterBusyError(RuntimeError):
    """Raised when another writer or an unreconciled stale writer lock exists."""


_SECRET_KEY = re.compile(
    r"(?i)(?:api[_-]?key|client[_-]?secret|password|authorization|access[_-]?token|private[_-]?key)"
)
_SECRET_TEXT = re.compile(
    r"(?i)(?:-----BEGIN [A-Z ]*PRIVATE KEY-----|\bbearer\s+[a-z0-9._~+/=-]{12,}|"
    r"(?:api[_-]?key|client[_-]?secret|password)\s*[:=]\s*\S+)"
)


@dataclass
class ReplayState:
    """State reconstructed only from verified ledger events."""

    events: list[LedgerEvent] = field(default_factory=list)
    governance_policy: GovernancePolicySnapshot | None = None
    hypotheses: dict[str, Hypothesis] = field(default_factory=dict)
    hypothesis_status: dict[str, str] = field(default_factory=dict)
    dataset_specs: dict[str, DatasetSpec] = field(default_factory=dict)
    datasets: dict[str, MaterializedDataset] = field(default_factory=dict)
    evidence_artifacts: dict[str, EvidenceArtifact] = field(default_factory=dict)
    dataset_provenance: dict[str, EvidenceProvenance] = field(default_factory=dict)
    trial_provenance: dict[str, EvidenceProvenance] = field(default_factory=dict)
    evidence_provenance: dict[str, EvidenceProvenance] = field(default_factory=dict)
    provenance_by_content_hash: dict[str, EvidenceProvenance] = field(default_factory=dict)
    verified_source_artifact_hashes: set[str] = field(default_factory=set)
    split_plans: dict[str, SplitPlan] = field(default_factory=dict)
    plans: dict[tuple[str, int], ExperimentPlan] = field(default_factory=dict)
    current_plan_version: dict[str, int] = field(default_factory=dict)
    trial_starts: dict[str, TrialStarted] = field(default_factory=dict)
    rejected_attempts: dict[str, TrialGovernanceRejected] = field(default_factory=dict)
    trial_results: dict[str, TrialResult] = field(default_factory=dict)
    technical_failures: dict[str, TrialTechnicalFailure] = field(default_factory=dict)
    cancelled_trials: dict[str, TrialCancelled] = field(default_factory=dict)
    oos_locks: dict[str, OOSLock] = field(default_factory=dict)
    oos_accesses: dict[str, OOSAccess] = field(default_factory=dict)
    contaminated_locks: set[str] = field(default_factory=set)
    correction_events: dict[str, list[CorrectionRecorded]] = field(default_factory=dict)
    promotions: dict[str, PromotionDecision] = field(default_factory=dict)
    pending_promotions: dict[str, PromotionDecision] = field(default_factory=dict)
    promotion_anchor_receipts: dict[str, PromotionAnchorReceipt] = field(default_factory=dict)
    attempt_count_by_family: Counter[str] = field(default_factory=Counter)
    statistical_count_by_family: Counter[str] = field(default_factory=Counter)
    technical_excluded_by_family: Counter[str] = field(default_factory=Counter)
    attempt_count_by_multiple_testing_family: Counter[str] = field(default_factory=Counter)
    statistical_count_by_multiple_testing_family: Counter[str] = field(default_factory=Counter)
    technical_excluded_by_multiple_testing_family: Counter[str] = field(default_factory=Counter)
    attempt_count_by_plan: Counter[tuple[str, int]] = field(default_factory=Counter)
    attempt_count_by_multiplicity_root: Counter[str] = field(default_factory=Counter)

    @property
    def last_hash(self) -> str:
        if not self.events:
            return _ZERO_HASH
        return self.events[-1].event_hash

    @property
    def next_sequence(self) -> int:
        return len(self.events) + 1

    def trial_count(self, trial_family_id: str) -> dict[str, int]:
        return {
            "attempt_count": self.attempt_count_by_family[trial_family_id],
            "statistical_count": self.statistical_count_by_family[trial_family_id],
            "technical_excluded_count": self.technical_excluded_by_family[trial_family_id],
        }

    def multiplicity_count(self, family_id: str) -> dict[str, int]:
        return {
            "attempt_count": self.attempt_count_by_multiple_testing_family[family_id],
            "statistical_count": self.statistical_count_by_multiple_testing_family[family_id],
            "technical_excluded_count": self.technical_excluded_by_multiple_testing_family[
                family_id
            ],
        }

    def current_plan(self, hypothesis_id: str) -> ExperimentPlan | None:
        version = self.current_plan_version.get(hypothesis_id)
        if version is None:
            return None
        return self.plans.get((hypothesis_id, version))

    def verified_source_lineage(self, dataset: MaterializedDataset) -> frozenset[str]:
        return frozenset(set(dataset.artifact_hashes) & self.verified_source_artifact_hashes)

    def source_lineage_fingerprint(self, dataset: MaterializedDataset) -> str | None:
        hashes = sorted(self.verified_source_lineage(dataset))
        return content_hash(hashes) if hashes else None

    def is_lock_revealed(self, lock_id: str) -> bool:
        return any(
            access.lock_id == lock_id and access.metrics_revealed
            for access in self.oos_accesses.values()
        )

    def is_segment_revealed(self, dataset_id: str, split_plan_id: str, oos_segment_id: str) -> bool:
        dataset = self.datasets.get(dataset_id)
        split = self.split_plans.get(split_plan_id)
        if dataset is None or split is None or split.oos_segment_id != oos_segment_id:
            return False
        spec = self.dataset_specs[dataset.dataset_spec_id]
        for lock_id, lock in self.oos_locks.items():
            if not self.is_lock_revealed(lock_id):
                continue
            old_dataset = self.datasets.get(lock.dataset_id)
            old_split = self.split_plans.get(lock.split_plan_id)
            if old_dataset is None or old_split is None:
                continue
            old_spec = self.dataset_specs[old_dataset.dataset_spec_id]
            same_research_scope = (
                old_spec.canonical_scope_id == spec.canonical_scope_id
                or old_spec.canonical_market_product_scope_id
                == spec.canonical_market_product_scope_id
            )
            shared_source_lineage = bool(
                set(dataset.artifact_hashes)
                & set(old_dataset.artifact_hashes)
                & self.verified_source_artifact_hashes
            )
            overlaps_revealed_range = (
                split.locked_oos.start_utc < old_split.locked_oos.end_utc
                and old_split.locked_oos.start_utc < split.locked_oos.end_utc
            )
            if (same_research_scope or shared_source_lineage) and overlaps_revealed_range:
                return True
        return False

    def has_oos_contamination(self, lock_id: str) -> bool:
        if lock_id in self.contaminated_locks:
            return True
        lock = self.oos_locks.get(lock_id)
        if lock is None or not self.is_lock_revealed(lock_id):
            return False
        return (
            self.current_plan_version.get(lock.hypothesis_id, lock.plan_version) > lock.plan_version
        )


def parameters_within_search_space(
    parameters: dict[str, str | int | bool], plan: ExperimentPlan
) -> bool:
    space = {parameter.name: parameter for parameter in plan.search_space}
    for name in parameters:
        if name not in space:
            return False
    for name, parameter in space.items():
        active = True
        if parameter.conditional_on:
            active = all(
                parameters.get(key) == expected
                for key, expected in parameter.conditional_on.items()
            )
        if not active:
            if name in parameters:
                return False
            continue
        if name not in parameters:
            return False
        value = parameters[name]
        if parameter.value_type == SearchValueType.NUMBER:
            if not isinstance(value, str) or canonical_decimal_string(value) != value:
                return False
            if parameter.fixed_value is not None and Decimal(value) != Decimal(
                str(parameter.fixed_value)
            ):
                return False
            if parameter.allowed_values and not any(
                Decimal(value) == Decimal(str(allowed)) for allowed in parameter.allowed_values
            ):
                return False
        else:
            if parameter.value_type == SearchValueType.INTEGER and (
                isinstance(value, bool) or not isinstance(value, int)
            ):
                return False
            if parameter.value_type == SearchValueType.STRING and not isinstance(value, str):
                return False
            if parameter.value_type == SearchValueType.BOOLEAN and not isinstance(value, bool):
                return False
            if parameter.fixed_value is not None and value != parameter.fixed_value:
                return False
            if parameter.allowed_values and value not in parameter.allowed_values:
                return False
        if parameter.minimum is not None and parameter.maximum is not None:
            if isinstance(value, bool):
                return False
            try:
                numeric = Decimal(str(value))
                if not numeric.is_finite() or not (
                    Decimal(parameter.minimum) <= numeric <= Decimal(parameter.maximum)
                ):
                    return False
                if (
                    parameter.value_type.value == "integer"
                    and numeric != numeric.to_integral_value()
                ):
                    return False
            except InvalidOperation:
                return False
    return True


def _payload_model(event: LedgerEvent) -> BaseModel:
    return cast(BaseModel, event.payload)


def split_contained_in_dataset(split: SplitPlan, dataset: MaterializedDataset) -> bool:
    ranges = [split.development, split.validation, split.locked_oos]
    for fold in split.walk_forward_folds:
        ranges.extend((fold.development, fold.validation))
    return all(
        dataset.time_range.start_utc <= interval.start_utc
        and interval.end_utc <= dataset.time_range.end_utc
        for interval in ranges
    )


def _check_artifact_lineage(
    state: ReplayState,
    evidence_id: str,
    *,
    artifact_type: EvidenceArtifactType,
    code_commit: str,
    config_hash: str,
    dataset_id: str,
    split_plan_id: str,
    plan_id: str,
    trial_id: str | None = None,
    lock_id: str | None = None,
    baseline_id: str | None = None,
) -> EvidenceArtifact:
    artifact = state.evidence_artifacts.get(evidence_id)
    if artifact is None:
        raise LedgerIntegrityError(f"unregistered evidence artifact: {evidence_id}")
    if artifact.artifact_type != artifact_type:
        raise LedgerIntegrityError(f"evidence artifact has the wrong type: {evidence_id}")
    if (
        artifact.code_commit != code_commit
        or artifact.config_hash != config_hash
        or artifact.dataset_id != dataset_id
        or artifact.split_plan_id != split_plan_id
        or artifact.plan_id != plan_id
        or (trial_id is not None and artifact.producer_trial_id != trial_id)
        or (lock_id is not None and artifact.lock_id != lock_id)
        or (baseline_id is not None and artifact.baseline_id != baseline_id)
    ):
        raise LedgerIntegrityError(f"evidence artifact lineage mismatch: {evidence_id}")
    return artifact


def _derived_provenance(
    ledger: Any,
    *,
    source_classes: tuple[str, ...] = (),
    upstream: tuple[EvidenceProvenance, ...] = (),
) -> EvidenceProvenance:
    if (
        ledger is not None
        and getattr(ledger, "execution_trust_domain", None)
        == ExecutionTrustDomain.SYNTHETIC_TEST_ONLY
    ):
        return EvidenceProvenance.SYNTHETIC_TEST
    if any(item.startswith("SYNTHETIC_TEST") for item in source_classes):
        return EvidenceProvenance.SYNTHETIC_TEST
    if EvidenceProvenance.SYNTHETIC_TEST in upstream:
        return EvidenceProvenance.SYNTHETIC_TEST
    if upstream and all(item == EvidenceProvenance.REAL_RESEARCH for item in upstream):
        return EvidenceProvenance.REAL_RESEARCH
    return EvidenceProvenance.UNKNOWN_UNVERIFIED


def _apply_event(state: ReplayState, event: LedgerEvent, ledger: Any = None) -> None:
    kind = event.event_type
    payload = _payload_model(event)
    value: Any

    if kind != EventType.GOVERNANCE_POLICY_REGISTERED and state.governance_policy is None:
        raise LedgerIntegrityError(
            "ledger must begin with its immutable governance policy snapshot"
        )

    if kind == EventType.GOVERNANCE_POLICY_REGISTERED:
        value = cast(GovernancePolicySnapshot, payload)
        if value.registered_at_utc != event.occurred_at_utc:
            raise LedgerIntegrityError("governance policy time must match its durable event time")
        if state.governance_policy is not None:
            raise LedgerIntegrityError("governance policy snapshot is immutable and unique")
        state.governance_policy = value
    elif kind == EventType.HYPOTHESIS_REGISTERED:
        value = cast(Hypothesis, payload)
        if value.status.value != "OPEN":
            raise LedgerIntegrityError("hypothesis registration must begin in OPEN status")
        if value.hypothesis_id in state.hypotheses:
            raise LedgerIntegrityError(f"duplicate hypothesis_id {value.hypothesis_id}")
        if value.parent_hypothesis_id is None:
            if value.multiplicity_root_hypothesis_id != value.hypothesis_id:
                raise LedgerIntegrityError(
                    "independent hypothesis must root multiplicity in itself"
                )
        else:
            parent = state.hypotheses.get(value.parent_hypothesis_id)
            if parent is None:
                raise LedgerIntegrityError("child hypothesis requires a prior registered parent")
            if value.multiplicity_root_hypothesis_id != parent.multiplicity_root_hypothesis_id:
                raise LedgerIntegrityError("child hypothesis cannot reset its multiplicity root")
        state.hypotheses[value.hypothesis_id] = value
        state.hypothesis_status[value.hypothesis_id] = value.status.value
    elif kind == EventType.HYPOTHESIS_CLOSED:
        value = cast(HypothesisClosed, payload)
        if value.hypothesis_id not in state.hypotheses:
            raise LedgerIntegrityError("hypothesis closed before registration")
        if state.hypothesis_status[value.hypothesis_id] != "OPEN":
            raise LedgerIntegrityError("hypothesis closed more than once")
        state.hypothesis_status[value.hypothesis_id] = value.status.value
    elif kind == EventType.CORRECTION_RECORDED:
        value = cast(CorrectionRecorded, payload)
        if not any(prior.event_id == value.original_event_id for prior in state.events):
            raise LedgerIntegrityError("correction references an unknown event")
        state.correction_events.setdefault(value.original_event_id, []).append(value)
    elif kind == EventType.DATASET_SPEC_REGISTERED:
        value = cast(DatasetSpec, payload)
        if value.created_at_utc != event.occurred_at_utc:
            raise LedgerIntegrityError("dataset spec registration time must match its event time")
        if value.dataset_spec_id in state.dataset_specs:
            raise LedgerIntegrityError(f"duplicate dataset spec {value.dataset_spec_id}")
        state.dataset_specs[value.dataset_spec_id] = value
    elif kind == EventType.DATASET_MATERIALIZED:
        value = cast(MaterializedDataset, payload)
        if value.created_at_utc != event.occurred_at_utc:
            raise LedgerIntegrityError("dataset materialization time must match its event time")
        if value.dataset_id in state.datasets:
            raise LedgerIntegrityError(f"dataset identity already registered: {value.dataset_id}")
        spec = state.dataset_specs.get(value.dataset_spec_id)
        if spec is None:
            raise LedgerIntegrityError("materialized dataset has no registered planned spec")
        if (
            value.time_range.start_utc < spec.time_range.start_utc
            or value.time_range.end_utc > spec.time_range.end_utc
        ):
            raise LedgerIntegrityError("materialized dataset time range exceeds its planned spec")
        if value.normalization_version != spec.normalization_version_intent:
            raise LedgerIntegrityError("materialized normalization differs from planned intent")
        if value.materialization_version == MATERIALIZATION_VERSION_V2 and (
            value.canonical_venue != canonical_venue_id(spec.venue)
            or value.canonical_product_family != canonical_product_family_id(spec.product_scope)
            or value.canonical_scope_id != spec.canonical_scope_id
            or value.canonical_market_product_scope_id != spec.canonical_market_product_scope_id
            or value.raw_source_classes != tuple(sorted(set(spec.raw_source_classes)))
            or value.causal_timestamp_requirements
            != tuple(sorted(set(spec.causal_timestamp_requirements)))
        ):
            raise LedgerIntegrityError(
                "composite materialized dataset differs from its registered spec scope"
            )
        state.datasets[value.dataset_id] = value
        state.dataset_provenance[value.dataset_id] = _derived_provenance(
            ledger, source_classes=spec.raw_source_classes
        )
    elif kind == EventType.SPLIT_PLAN_FROZEN:
        value = cast(SplitPlan, payload)
        if value.frozen_at_utc != event.occurred_at_utc:
            raise LedgerIntegrityError("split freeze time must match its durable event time")
        if value.split_plan_id in state.split_plans:
            raise LedgerIntegrityError(
                f"split plan is immutable and already registered: {value.split_plan_id}"
            )
        state.split_plans[value.split_plan_id] = value
    elif kind == EventType.PLAN_FROZEN:
        value = cast(ExperimentPlan, payload)
        if value.frozen_at_utc != event.occurred_at_utc:
            raise LedgerIntegrityError(
                "preregistration freeze time must match its durable event time"
            )
        if value.hypothesis_id not in state.hypotheses:
            raise LedgerIntegrityError("plan frozen before hypothesis registration")
        if state.hypothesis_status[value.hypothesis_id] != "OPEN":
            raise LedgerIntegrityError("cannot freeze a plan for a closed hypothesis")
        if value.dataset_spec_id not in state.dataset_specs:
            raise LedgerIntegrityError("plan references an unregistered dataset spec")
        if value.split_plan_id not in state.split_plans:
            raise LedgerIntegrityError("plan references an unregistered split plan")
        split_for_plan = state.split_plans[value.split_plan_id]
        not_applicable_stages = {item.stage: item for item in value.not_applicable_stage_policies}
        if (
            ResearchStage.WALK_FORWARD_VALIDATION in not_applicable_stages
            and split_for_plan.walk_forward_folds
        ):
            raise LedgerIntegrityError(
                "walk-forward validation cannot be NOT_APPLICABLE when folds are frozen"
            )
        if ResearchStage.PARAMETER_STABILITY in not_applicable_stages:
            for parameter in value.search_space:
                singleton = (
                    parameter.fixed_value is not None
                    or len(parameter.allowed_values) == 1
                    or (parameter.minimum is not None and parameter.minimum == parameter.maximum)
                )
                if not singleton:
                    raise LedgerIntegrityError(
                        "parameter stability cannot be NOT_APPLICABLE for a tunable parameter"
                    )
        hypothesis = state.hypotheses[value.hypothesis_id]
        if value.multiplicity_root_hypothesis_id != hypothesis.multiplicity_root_hypothesis_id:
            raise LedgerIntegrityError("plan multiplicity root differs from its hypothesis lineage")
        if state.governance_policy is None:
            raise LedgerIntegrityError("plan cannot freeze before the governance policy snapshot")
        if value.config_hash_expectation != state.governance_policy.config_hash:
            raise LedgerIntegrityError("plan config hash differs from canonical policy config")
        if (value.hypothesis_id, value.plan_version) in state.plans:
            raise LedgerIntegrityError("frozen plan versions are immutable")
        expected_version = state.current_plan_version.get(value.hypothesis_id, 0) + 1
        if value.plan_version != expected_version:
            raise LedgerIntegrityError("plan versions must increase by exactly one")
        prior_plan = state.current_plan(value.hypothesis_id)
        if prior_plan is not None and (
            value.trial_family_id != prior_plan.trial_family_id
            or value.multiple_testing_family_id != prior_plan.multiple_testing_family_id
        ):
            raise LedgerIntegrityError(
                "a plan version cannot reset its trial or multiple-testing family"
            )
        if any(plan.plan_id == value.plan_id for plan in state.plans.values()):
            raise LedgerIntegrityError("plan_id must be unique across immutable versions")
        for lock_id, prior_lock in state.oos_locks.items():
            if prior_lock.hypothesis_id == value.hypothesis_id and state.is_lock_revealed(lock_id):
                state.contaminated_locks.add(lock_id)
        state.plans[(value.hypothesis_id, value.plan_version)] = value
        state.current_plan_version[value.hypothesis_id] = value.plan_version
    elif kind == EventType.PLAN_SUPERSEDED:
        value = cast(PlanSuperseded, payload)
        old = state.plans.get((value.hypothesis_id, value.prior_plan_version))
        new = state.plans.get((value.hypothesis_id, value.replacement_plan_version))
        if (
            old is None
            or new is None
            or old.plan_id != value.prior_plan_id
            or new.plan_id != value.replacement_plan_id
        ):
            raise LedgerIntegrityError(
                "plan supersession must reference two registered immutable versions"
            )
        if value.replacement_plan_version <= value.prior_plan_version:
            raise LedgerIntegrityError("replacement plan version must be newer")
    elif kind == EventType.TRIAL_STARTED:
        value = cast(TrialStarted, payload)
        if value.started_at_utc != event.occurred_at_utc:
            raise LedgerIntegrityError("trial start time must match its durable event time")
        if value.trial_id in state.trial_starts or value.trial_id in state.rejected_attempts:
            raise LedgerIntegrityError(f"duplicate trial_id {value.trial_id}")
        plan = state.plans.get((value.hypothesis_id, value.plan_version))
        if plan is None or plan.plan_id != value.plan_id:
            raise LedgerIntegrityError("trial started without its exact frozen plan")
        if state.current_plan_version[value.hypothesis_id] != value.plan_version:
            raise LedgerIntegrityError("trial started under a superseded plan")
        if value.trial_family_id != plan.trial_family_id:
            raise LedgerIntegrityError("trial family does not match its preregistered plan")
        if value.multiple_testing_family_id != plan.multiple_testing_family_id:
            raise LedgerIntegrityError("multiple-testing family does not match the frozen plan")
        hypothesis = state.hypotheses[value.hypothesis_id]
        if (
            value.multiplicity_root_hypothesis_id != hypothesis.multiplicity_root_hypothesis_id
            or value.multiplicity_root_hypothesis_id != plan.multiplicity_root_hypothesis_id
        ):
            raise LedgerIntegrityError("trial multiplicity root differs from registered lineage")
        if value.plan_hash != plan.plan_hash:
            raise LedgerIntegrityError("trial plan hash differs from the frozen plan")
        if value.config_hash != plan.config_hash_expectation:
            raise LedgerIntegrityError("trial config hash differs from preregistration")
        if re.fullmatch(r"[0-9a-f]{40,64}", plan.code_commit_expectation) and (
            value.code_commit != plan.code_commit_expectation
        ):
            raise LedgerIntegrityError("trial commit differs from preregistration")
        dataset = state.datasets.get(value.dataset_id)
        if dataset is None:
            raise LedgerIntegrityError("trial requires a materialized dataset identity")
        if dataset.dataset_spec_id != plan.dataset_spec_id:
            raise LedgerIntegrityError("trial dataset identity differs from preregistered spec")
        split = state.split_plans.get(value.split_plan_id)
        if split is None or value.split_plan_id != plan.split_plan_id:
            raise LedgerIntegrityError("trial split differs from the frozen split plan")
        if not split_contained_in_dataset(split, dataset):
            raise LedgerIntegrityError("trial split ranges must be contained in its dataset")
        if value.validation_stage == ResearchStage.LOCKED_OOS:
            matching_locks = [
                lock
                for lock in state.oos_locks.values()
                if lock.hypothesis_id == value.hypothesis_id
                and lock.plan_id == value.plan_id
                and lock.plan_version == value.plan_version
                and lock.plan_hash == value.plan_hash
                and lock.dataset_id == value.dataset_id
                and lock.split_plan_id == value.split_plan_id
                and lock.code_commit == value.code_commit
                and lock.config_hash == value.config_hash
                and lock.locked_at_utc <= value.started_at_utc
            ]
            if not matching_locks:
                raise LedgerIntegrityError("LOCKED_OOS trial requires an exact prior OOS lock")
        if not parameters_within_search_space(value.parameters, plan):
            raise LedgerIntegrityError("trial parameters fall outside the frozen search space")
        family_attempts = state.attempt_count_by_family[value.trial_family_id]
        if value.trial_sequence_number != family_attempts + 1:
            raise LedgerIntegrityError(
                "trial sequence must continue the family count across plans and branches"
            )
        plan_key = (value.hypothesis_id, value.plan_version)
        if state.attempt_count_by_plan[plan_key] >= plan.maximum_trial_budget:
            raise LedgerIntegrityError("preregistered trial budget is exhausted")
        if value.cost_model_policy != plan.cost_model_policy:
            raise LedgerIntegrityError("trial cost-model policy differs from preregistration")
        if plan.cost_model_ref and value.cost_model_ref != plan.cost_model_ref:
            raise LedgerIntegrityError("trial cost-model reference differs from preregistration")
        state.trial_starts[value.trial_id] = value
        state.trial_provenance[value.trial_id] = _derived_provenance(
            ledger,
            upstream=(
                state.dataset_provenance.get(
                    value.dataset_id, EvidenceProvenance.UNKNOWN_UNVERIFIED
                ),
            ),
        )
        state.attempt_count_by_family[value.trial_family_id] += 1
        state.attempt_count_by_multiple_testing_family[value.multiple_testing_family_id] += 1
        state.attempt_count_by_plan[plan_key] += 1
        state.attempt_count_by_multiplicity_root[value.multiplicity_root_hypothesis_id] += 1
    elif kind == EventType.TRIAL_GOVERNANCE_REJECTED:
        value = cast(TrialGovernanceRejected, payload)
        if value.attempted_at_utc != event.occurred_at_utc:
            raise LedgerIntegrityError("rejected attempt time must match its durable event time")
        if value.trial_id in state.trial_starts or value.trial_id in state.rejected_attempts:
            raise LedgerIntegrityError(f"duplicate trial attempt {value.trial_id}")
        plan = state.plans.get((value.hypothesis_id, value.plan_version))
        if plan is None or plan.plan_id != value.plan_id or plan.plan_hash != value.plan_hash:
            raise LedgerIntegrityError("rejected attempt does not reference its frozen plan")
        if value.trial_family_id != plan.trial_family_id:
            raise LedgerIntegrityError("rejected attempt has the wrong trial family")
        if value.multiple_testing_family_id != plan.multiple_testing_family_id:
            raise LedgerIntegrityError("rejected attempt has the wrong multiple-testing family")
        rejected_hypothesis = state.hypotheses.get(value.hypothesis_id)
        if rejected_hypothesis is None or (
            value.multiplicity_root_hypothesis_id
            != rejected_hypothesis.multiplicity_root_hypothesis_id
        ):
            raise LedgerIntegrityError("rejected attempt has an invalid multiplicity root")
        if value.config_hash != plan.config_hash_expectation:
            raise LedgerIntegrityError("rejected attempt config differs from preregistration")
        if value.dataset_id not in state.datasets or value.split_plan_id != plan.split_plan_id:
            raise LedgerIntegrityError(
                "rejected attempt dataset or split identity differs from its plan"
            )
        if value.trial_sequence_number != state.attempt_count_by_family[value.trial_family_id] + 1:
            raise LedgerIntegrityError("rejected attempt must remain in continuous family sequence")
        plan_key = (value.hypothesis_id, value.plan_version)
        if (
            value.rejection_reason == "TRIAL_OUTSIDE_SEARCH_SPACE"
            and parameters_within_search_space(value.parameters, plan)
        ):
            raise LedgerIntegrityError(
                "candidate was recorded outside search space but is inside it"
            )
        if (
            value.rejection_reason == "TRIAL_BUDGET_EXCEEDED"
            and state.attempt_count_by_plan[plan_key] < plan.maximum_trial_budget
        ):
            raise LedgerIntegrityError(
                "candidate was recorded over budget before the budget was exhausted"
            )
        if (
            value.rejection_reason == "PLAN_SUPERSEDED"
            and state.current_plan_version.get(value.hypothesis_id) == value.plan_version
        ):
            raise LedgerIntegrityError("candidate was recorded under a plan that is still current")
        state.rejected_attempts[value.trial_id] = value
        state.trial_provenance[value.trial_id] = _derived_provenance(
            ledger,
            upstream=(
                state.dataset_provenance.get(
                    value.dataset_id, EvidenceProvenance.UNKNOWN_UNVERIFIED
                ),
            ),
        )
        state.attempt_count_by_family[value.trial_family_id] += 1
        state.attempt_count_by_multiple_testing_family[value.multiple_testing_family_id] += 1
        state.attempt_count_by_plan[plan_key] += 1
        state.attempt_count_by_multiplicity_root[value.multiplicity_root_hypothesis_id] += 1
        if value.material_result_inspected:
            state.statistical_count_by_family[value.trial_family_id] += 1
            state.statistical_count_by_multiple_testing_family[
                value.multiple_testing_family_id
            ] += 1
    elif kind == EventType.TRIAL_COMPLETED:
        value = cast(TrialResult, payload)
        if value.completed_at_utc != event.occurred_at_utc:
            raise LedgerIntegrityError("trial completion time must match its durable event time")
        start = state.trial_starts.get(value.trial_id)
        if start is None:
            raise LedgerIntegrityError("trial result recorded before trial start")
        if (
            value.trial_id in state.trial_results
            or value.trial_id in state.technical_failures
            or value.trial_id in state.cancelled_trials
        ):
            raise LedgerIntegrityError("trial attempt already has a terminal event")
        if value.completed_at_utc < start.started_at_utc:
            raise LedgerIntegrityError("trial completion precedes its start")
        if value.selected_from_trial_ids and any(
            source not in state.trial_starts for source in value.selected_from_trial_ids
        ):
            raise LedgerIntegrityError("selection lineage references an unknown trial")
        plan = state.plans[(start.hypothesis_id, start.plan_version)]
        if start.validation_stage.value == "LOCKED_OOS":
            matching_locks = [
                lock
                for lock in state.oos_locks.values()
                if lock.hypothesis_id == start.hypothesis_id
                and lock.plan_id == start.plan_id
                and lock.plan_version == start.plan_version
                and lock.plan_hash == start.plan_hash
                and lock.dataset_id == start.dataset_id
                and lock.split_plan_id == start.split_plan_id
                and lock.code_commit == start.code_commit
                and lock.config_hash == start.config_hash
            ]
            if not matching_locks:
                raise LedgerIntegrityError(
                    "locked-OOS result cannot be recorded without its exact prior lock"
                )
            if not any(state.is_lock_revealed(lock.lock_id) for lock in matching_locks):
                raise LedgerIntegrityError(
                    "locked-OOS metrics cannot be recorded before a durable reveal access"
                )
        missing_metrics = {
            criterion.metric_name for criterion in plan.acceptance_criteria if criterion.required
        } - set(value.metrics)
        if missing_metrics:
            raise LedgerIntegrityError(
                f"trial result missing required metrics: {sorted(missing_metrics)}"
            )
        if not set(value.metrics).issubset(plan.metrics):
            raise LedgerIntegrityError(
                "trial result contains metrics outside the frozen metric set"
            )
        expected_criteria: dict[str, bool] = {}
        for criterion in plan.acceptance_criteria:
            metric = value.metrics.get(criterion.metric_name)
            if metric is None:
                continue
            observed = Decimal(metric)
            threshold = Decimal(criterion.threshold)
            operator = criterion.operator.value
            expected_criteria[criterion.metric_name] = {
                ">": observed > threshold,
                ">=": observed >= threshold,
                "<": observed < threshold,
                "<=": observed <= threshold,
                "==": observed == threshold,
            }[operator]
        if value.criteria_results != expected_criteria:
            raise LedgerIntegrityError(
                "recorded acceptance-criteria results do not match deterministic evaluation"
            )
        for evidence_id in value.evidence_refs:
            _check_artifact_lineage(
                state,
                evidence_id,
                artifact_type=EvidenceArtifactType.TRIAL_RESULT,
                code_commit=start.code_commit,
                config_hash=start.config_hash,
                dataset_id=start.dataset_id,
                split_plan_id=start.split_plan_id,
                plan_id=start.plan_id,
                trial_id=start.trial_id,
            )
        for comparison in value.baseline_comparisons:
            policy = state.governance_policy
            if policy is None:
                raise LedgerIntegrityError("baseline comparison has no governance policy snapshot")
            registered_baselines = policy.baseline_registry
            if registered_baselines is None or comparison.baseline_id not in registered_baselines:
                raise LedgerIntegrityError(
                    "baseline comparison references an identity outside "
                    "the registered baseline registry"
                )
            if (
                comparison.dataset_id != start.dataset_id
                or comparison.split_plan_id != start.split_plan_id
                or comparison.plan_id != start.plan_id
                or comparison.trial_family_id != start.trial_family_id
                or comparison.cost_model_ref != start.cost_model_ref
            ):
                raise LedgerIntegrityError("baseline comparison lineage differs from its trial")
            evidence_artifact = _check_artifact_lineage(
                state,
                comparison.evidence_ref,
                artifact_type=EvidenceArtifactType.BASELINE_COMPARISON,
                code_commit=start.code_commit,
                config_hash=start.config_hash,
                dataset_id=start.dataset_id,
                split_plan_id=start.split_plan_id,
                plan_id=start.plan_id,
                trial_id=start.trial_id,
                baseline_id=comparison.baseline_id,
            )
            if comparison.metrics_hash != evidence_artifact.content_hash:
                raise LedgerIntegrityError(
                    "baseline metrics hash differs from its registered artifact"
                )
        state.trial_results[value.trial_id] = value
        if value.material_result_inspected:
            state.statistical_count_by_family[start.trial_family_id] += 1
            state.statistical_count_by_multiple_testing_family[
                start.multiple_testing_family_id
            ] += 1
    elif kind == EventType.TRIAL_TECHNICAL_FAILURE:
        value = cast(TrialTechnicalFailure, payload)
        if value.failed_at_utc != event.occurred_at_utc:
            raise LedgerIntegrityError("technical failure time must match its durable event time")
        start = state.trial_starts.get(value.trial_id)
        if start is None:
            raise LedgerIntegrityError("technical failure recorded before trial start")
        if (
            value.trial_id in state.trial_results
            or value.trial_id in state.technical_failures
            or value.trial_id in state.cancelled_trials
        ):
            raise LedgerIntegrityError("trial attempt already has a terminal event")
        if value.failed_at_utc < start.started_at_utc:
            raise LedgerIntegrityError("technical failure precedes trial start")
        for evidence_id in value.technical_evidence_refs:
            _check_artifact_lineage(
                state,
                evidence_id,
                artifact_type=EvidenceArtifactType.TECHNICAL_FAILURE,
                code_commit=start.code_commit,
                config_hash=start.config_hash,
                dataset_id=start.dataset_id,
                split_plan_id=start.split_plan_id,
                plan_id=start.plan_id,
                trial_id=start.trial_id,
            )
        state.technical_failures[value.trial_id] = value
        if value.material_outcome_observed_or_used:
            state.statistical_count_by_family[start.trial_family_id] += 1
            state.statistical_count_by_multiple_testing_family[
                start.multiple_testing_family_id
            ] += 1
        else:
            state.technical_excluded_by_family[start.trial_family_id] += 1
            state.technical_excluded_by_multiple_testing_family[
                start.multiple_testing_family_id
            ] += 1
    elif kind == EventType.TRIAL_CANCELLED:
        value = cast(TrialCancelled, payload)
        if value.cancelled_at_utc != event.occurred_at_utc:
            raise LedgerIntegrityError("cancellation time must match its durable event time")
        start = state.trial_starts.get(value.trial_id)
        if start is None:
            raise LedgerIntegrityError("cancellation recorded before trial start")
        if (
            value.trial_id in state.trial_results
            or value.trial_id in state.technical_failures
            or value.trial_id in state.cancelled_trials
        ):
            raise LedgerIntegrityError("trial attempt already has a terminal event")
        if value.cancelled_at_utc < start.started_at_utc:
            raise LedgerIntegrityError("cancellation precedes trial start")
        state.cancelled_trials[value.trial_id] = value
    elif kind == EventType.OOS_LOCKED:
        value = cast(OOSLock, payload)
        if value.locked_at_utc != event.occurred_at_utc:
            raise LedgerIntegrityError("OOS lock time must match its durable event time")
        if value.lock_id in state.oos_locks:
            raise LedgerIntegrityError("OOS lock identity already exists")
        plan = state.plans.get((value.hypothesis_id, value.plan_version))
        if plan is None or plan.plan_id != value.plan_id or plan.plan_hash != value.plan_hash:
            raise LedgerIntegrityError("OOS lock does not match an exact frozen plan")
        if state.current_plan_version.get(value.hypothesis_id) != value.plan_version:
            raise LedgerIntegrityError("cannot lock OOS against a superseded plan")
        if not plan.locked_oos_intended:
            raise LedgerIntegrityError("locked-OOS intent was not preregistered")
        if value.dataset_id not in state.datasets:
            raise LedgerIntegrityError("OOS lock dataset is not materialized")
        split = state.split_plans.get(value.split_plan_id)
        if split is None or plan.split_plan_id != value.split_plan_id:
            raise LedgerIntegrityError("OOS lock split differs from the frozen plan")
        dataset = state.datasets[value.dataset_id]
        if dataset.dataset_spec_id != plan.dataset_spec_id or not split_contained_in_dataset(
            split, dataset
        ):
            raise LedgerIntegrityError("OOS lock dataset/split lineage is incompatible")
        if value.oos_segment_id != split.oos_segment_id:
            raise LedgerIntegrityError("OOS lock segment differs from the unique split segment")
        if state.is_segment_revealed(value.dataset_id, value.split_plan_id, value.oos_segment_id):
            raise LedgerIntegrityError("revealed OOS segment cannot be relocked as untouched")
        if (
            re.fullmatch(r"[0-9a-f]{40,64}", plan.code_commit_expectation)
            and value.code_commit != plan.code_commit_expectation
        ):
            raise LedgerIntegrityError("OOS lock commit differs from preregistration")
        if value.config_hash != plan.config_hash_expectation:
            raise LedgerIntegrityError("OOS lock config hash differs from preregistration")
        state.oos_locks[value.lock_id] = value
    elif kind == EventType.OOS_ACCESSED:
        value = cast(OOSAccess, payload)
        if value.accessed_at_utc != event.occurred_at_utc:
            raise LedgerIntegrityError("OOS access time must match its durable event time")
        if value.access_id in state.oos_accesses:
            raise LedgerIntegrityError("duplicate OOS access ID")
        access_lock = state.oos_locks.get(value.lock_id)
        if access_lock is None:
            raise LedgerIntegrityError("OOS access requires a prior valid lock")
        if value.accessed_at_utc < access_lock.locked_at_utc:
            raise LedgerIntegrityError("OOS access predates its lock")
        if (
            value.code_commit != access_lock.code_commit
            or value.config_hash != access_lock.config_hash
        ):
            raise LedgerIntegrityError("OOS access lineage differs from its lock")
        if value.result_evidence_ref is not None:
            _check_artifact_lineage(
                state,
                value.result_evidence_ref,
                artifact_type=EvidenceArtifactType.OOS_ACCESS,
                code_commit=access_lock.code_commit,
                config_hash=access_lock.config_hash,
                dataset_id=access_lock.dataset_id,
                split_plan_id=access_lock.split_plan_id,
                plan_id=access_lock.plan_id,
                lock_id=access_lock.lock_id,
            )
        if state.is_lock_revealed(value.lock_id):
            raise LedgerIntegrityError(
                "OOS reveal state is irreversible; later access cannot reset or rewrite it"
            )
        state.oos_accesses[value.access_id] = value
    elif kind == EventType.OOS_CONTAMINATED:
        value = cast(OOSContamination, payload)
        contaminated_lock = state.oos_locks.get(value.lock_id)
        if contaminated_lock is None or contaminated_lock.hypothesis_id != value.hypothesis_id:
            raise LedgerIntegrityError(
                "OOS contamination must reference a known lock and hypothesis"
            )
        if contaminated_lock.oos_segment_id != value.oos_segment_id or not state.is_lock_revealed(
            value.lock_id
        ):
            raise LedgerIntegrityError(
                "OOS contamination requires a previously revealed matching segment"
            )
        state.contaminated_locks.add(value.lock_id)
    elif kind == EventType.EVIDENCE_ARTIFACT_REGISTERED:
        value = cast(EvidenceArtifact, payload)
        if value.created_at_utc != event.occurred_at_utc:
            raise LedgerIntegrityError("evidence registration time must match its event time")
        if value.evidence_id in state.evidence_artifacts:
            raise LedgerIntegrityError("evidence artifact identity is immutable and unique")
        if (
            value.producer_trial_id is not None
            and value.producer_trial_id not in state.trial_starts
        ):
            raise LedgerIntegrityError("evidence artifact references an unknown producer trial")
        if value.producer_event_id is not None and not any(
            prior.event_id == value.producer_event_id for prior in state.events
        ):
            raise LedgerIntegrityError("evidence artifact references an unknown producer event")
        if value.lock_id is not None and value.lock_id not in state.oos_locks:
            raise LedgerIntegrityError("evidence artifact references an unknown OOS lock")
        if (
            value.producer_trial_id is not None
            and value.created_at_utc < state.trial_starts[value.producer_trial_id].started_at_utc
        ):
            raise LedgerIntegrityError("evidence artifact predates its producer trial")
        if (
            value.lock_id is not None
            and value.created_at_utc < state.oos_locks[value.lock_id].locked_at_utc
        ):
            raise LedgerIntegrityError("evidence artifact predates its OOS lock")
        if value.producer_trial_id is not None and (
            state.trial_starts[value.producer_trial_id].dataset_id != value.dataset_id
        ):
            raise LedgerIntegrityError(
                "evidence producer trial uses a different materialized dataset"
            )
        observed_hash = None
        if ledger is not None:
            observed_hash = ledger._verify_artifact_file(value)
        upstream_provenance = [
            state.dataset_provenance.get(value.dataset_id, EvidenceProvenance.UNKNOWN_UNVERIFIED)
        ]
        if value.producer_trial_id is not None:
            upstream_provenance.append(
                state.trial_provenance.get(
                    value.producer_trial_id, EvidenceProvenance.UNKNOWN_UNVERIFIED
                )
            )
        provenance = _derived_provenance(
            ledger,
            upstream=tuple(upstream_provenance),
        )
        if provenance == EvidenceProvenance.SYNTHETIC_TEST and not value.synthetic:
            raise LedgerIntegrityError(
                "legacy synthetic metadata conflicts with derived synthetic-test provenance"
            )
        prior_provenance = state.provenance_by_content_hash.get(value.content_hash)
        if prior_provenance is not None and prior_provenance != provenance:
            raise LedgerIntegrityError(
                "verified evidence content hash cannot cross provenance trust classes"
            )
        state.evidence_provenance[value.evidence_id] = provenance
        state.provenance_by_content_hash[value.content_hash] = provenance
        if value.artifact_type == EvidenceArtifactType.SOURCE_RAW_DATA and observed_hash:
            state.verified_source_artifact_hashes.add(observed_hash)
        state.evidence_artifacts[value.evidence_id] = value
    elif kind == EventType.PROMOTION_EVALUATED:
        value = cast(PromotionDecision, payload)
        if ledger is None:
            raise LedgerIntegrityError("promotion replay requires deterministic verifier context")
        from ov1.research.governance import recompute_promotion_event

        expected = recompute_promotion_event(state, value, ledger)
        if canonical_json(expected.model_dump(mode="json")) != canonical_json(
            value.model_dump(mode="json")
        ):
            raise LedgerIntegrityError("promotion event differs from deterministic recomputation")
        if value.eligible_for_next_research_gate:
            if value.decision_id in state.pending_promotions:
                raise LedgerIntegrityError("promotion decision identity is duplicated")
            state.pending_promotions[value.decision_id] = value
        else:
            state.promotions[value.decision_id] = value
    elif kind == EventType.PROMOTION_ANCHORED:
        receipt = cast(PromotionAnchorReceipt, payload)
        decision = state.pending_promotions.get(receipt.decision_id)
        if decision is None or not decision.eligible_for_next_research_gate:
            raise LedgerIntegrityError("promotion anchor must follow an eligible decision")
        if ledger is None or not ledger.verify_external_anchor(receipt.anchor, state):
            raise LedgerIntegrityError("promotion anchor receipt is not externally verified")
        if receipt.anchor.anchored_at_utc > event.occurred_at_utc:
            raise LedgerIntegrityError("promotion anchor postdates its durable receipt event")
        state.pending_promotions.pop(receipt.decision_id)
        state.promotions[receipt.decision_id] = decision
        state.promotion_anchor_receipts[receipt.decision_id] = receipt
    state.events.append(event)


def replay_events(events: list[LedgerEvent], *, ledger: Any = None) -> ReplayState:
    state = ReplayState()
    event_ids: set[str] = set()
    previous_hash = _ZERO_HASH
    for expected_sequence, event in enumerate(events, 1):
        if event.sequence != expected_sequence:
            raise LedgerIntegrityError("ledger event sequence is missing, duplicated, or reordered")
        if event.event_id in event_ids:
            raise LedgerIntegrityError(f"duplicate event_id {event.event_id}")
        if state.events and event.occurred_at_utc < state.events[-1].occurred_at_utc:
            raise LedgerIntegrityError("ledger event timestamps must be chronological UTC")
        if event.previous_hash != previous_hash:
            raise LedgerIntegrityError(
                f"broken previous_hash at ledger sequence {expected_sequence}"
            )
        data = event.model_dump(mode="json")
        if calculate_event_hash(data) != event.event_hash:
            raise LedgerIntegrityError(
                f"event hash mismatch at ledger sequence {expected_sequence}"
            )
        _apply_event(state, event, ledger)
        event_ids.add(event.event_id)
        previous_hash = event.event_hash
    if state.pending_promotions:
        raise LedgerIntegrityError("eligible promotion lacks its external monotonic anchor receipt")
    return state


def _contains_secret_key(value: Any) -> bool:
    if isinstance(value, dict):
        for key, item in value.items():
            if _SECRET_KEY.search(str(key)) or _contains_secret_key(item):
                return True
        return False
    if isinstance(value, (tuple, list)):
        return any(_contains_secret_key(item) for item in value)
    if isinstance(value, str):
        return _SECRET_TEXT.search(value) is not None
    return False


@dataclass(frozen=True)
class TrialLedger:
    path: Path
    ledger_id: str
    artifact_root: Path
    repository_identity: ProjectRepositoryIdentity
    execution_trust_domain: ExecutionTrustDomain
    anchor_trust_domain: AnchorTrustDomain
    _anchor_provider: ExternalAnchorProvider | None

    def __init__(
        self,
        path: str | Path,
        *,
        ledger_id: str | None = None,
        artifact_root: str | Path | None = None,
    ) -> None:
        if hasattr(self, "execution_trust_domain"):
            raise RuntimeError("a TrialLedger trust context cannot be reinitialized")
        config = load_research_config()
        provider = trusted_provider_for_config(config.external_anchor_provider)
        identity = ProjectRepositoryIdentity.discover_ov1()
        self._initialize_storage(path, ledger_id=ledger_id, artifact_root=artifact_root)
        object.__setattr__(self, "repository_identity", identity)
        object.__setattr__(self, "execution_trust_domain", ExecutionTrustDomain.PRODUCTION)
        object.__setattr__(
            self,
            "anchor_trust_domain",
            AnchorTrustDomain.NONE if provider is None else AnchorTrustDomain.PRODUCTION_TRUSTED,
        )
        object.__setattr__(self, "_anchor_provider", provider)

    def _initialize_storage(
        self,
        path: str | Path,
        *,
        ledger_id: str | None,
        artifact_root: str | Path | None,
    ) -> None:
        if hasattr(self, "execution_trust_domain"):
            raise RuntimeError("a TrialLedger trust context cannot be reinitialized")
        object.__setattr__(self, "path", Path(path))
        absolute_path = Path(path).resolve()
        object.__setattr__(
            self,
            "ledger_id",
            ledger_id
            or "ov1-local-" + hashlib.sha256(str(absolute_path).encode()).hexdigest()[:24],
        )
        object.__setattr__(
            self,
            "artifact_root",
            Path(artifact_root).resolve() if artifact_root else absolute_path.parent,
        )

    @classmethod
    def for_synthetic_test(
        cls,
        path: str | Path,
        *,
        artifact_root: str | Path | None = None,
        ledger_id: str | None = None,
        synthetic_repository_root: str | Path | None = None,
        anchor_provider: ExternalAnchorProvider | None = None,
    ) -> TrialLedger:
        """Explicitly synthetic-only injection path; can never confer production trust."""
        ledger = object.__new__(cls)
        root = (
            Path(synthetic_repository_root).resolve()
            if synthetic_repository_root is not None
            else ProjectRepositoryIdentity.discover_ov1().root
        )
        identity = ProjectRepositoryIdentity.for_synthetic_test(root)
        ledger._initialize_storage(path, ledger_id=ledger_id, artifact_root=artifact_root)
        object.__setattr__(ledger, "repository_identity", identity)
        object.__setattr__(
            ledger, "execution_trust_domain", ExecutionTrustDomain.SYNTHETIC_TEST_ONLY
        )
        object.__setattr__(
            ledger,
            "anchor_trust_domain",
            AnchorTrustDomain.SYNTHETIC_TEST_ONLY
            if anchor_provider is not None
            else AnchorTrustDomain.NONE,
        )
        object.__setattr__(ledger, "_anchor_provider", anchor_provider)
        return ledger

    @property
    def anchor_provider(self) -> ExternalAnchorProvider | None:
        return self._anchor_provider

    def request_external_anchor(self, state: ReplayState, anchored_at_utc: datetime) -> Any:
        if self._anchor_provider is None or self.anchor_trust_domain == AnchorTrustDomain.NONE:
            return None
        anchor = self._anchor_provider.anchor(
            ledger_id=self.ledger_id,
            sequence=len(state.events),
            head_hash=state.last_hash,
            anchored_at_utc=anchored_at_utc,
        )
        if anchor is None or not self.verify_external_anchor(anchor, state, require_current=True):
            return None
        return anchor

    def verify_external_anchor(
        self, anchor: Any, state: ReplayState, *, require_current: bool = False
    ) -> bool:
        if self._anchor_provider is None or self.anchor_trust_domain == AnchorTrustDomain.NONE:
            return False
        authentic = bool(
            anchor.ledger_id == self.ledger_id
            and anchor.sequence == len(state.events)
            and anchor.head_hash == state.last_hash
            and anchor.provider_id == self._anchor_provider.provider_id
            and self._anchor_provider.verify(
                anchor,
                ledger_id=self.ledger_id,
                sequence=len(state.events),
                head_hash=state.last_hash,
            )
        )
        if not authentic or not require_current:
            return authentic
        verify_current = getattr(self._anchor_provider, "verify_current", None)
        return bool(
            callable(verify_current)
            and verify_current(
                anchor,
                ledger_id=self.ledger_id,
                sequence=len(state.events),
                head_hash=state.last_hash,
            )
        )

    def _verify_artifact_file(self, artifact: EvidenceArtifact) -> str:
        root = self.artifact_root.resolve()
        candidate = (root / artifact.artifact_uri).resolve()
        try:
            candidate.relative_to(root)
        except ValueError as exc:
            raise LedgerIntegrityError(
                "evidence artifact path escapes its configured root"
            ) from exc
        try:
            observed = hashlib.sha256(candidate.read_bytes()).hexdigest()
        except OSError as exc:
            raise LedgerIntegrityError(
                f"registered evidence artifact is unavailable: {artifact.evidence_id}"
            ) from exc
        if observed != artifact.content_hash:
            raise LedgerIntegrityError(
                f"registered evidence artifact content hash mismatch: {artifact.evidence_id}"
            )
        return observed

    def _verify_artifact_files(self, state: ReplayState) -> None:
        source_hashes: set[str] = set()
        for artifact in state.evidence_artifacts.values():
            observed = self._verify_artifact_file(artifact)
            if artifact.artifact_type == EvidenceArtifactType.SOURCE_RAW_DATA:
                source_hashes.add(observed)
        state.verified_source_artifact_hashes = source_hashes

    @property
    def lock_path(self) -> Path:
        return self.path.with_name(self.path.name + ".writer-lock")

    @property
    def head_path(self) -> Path:
        return self.path.with_name(self.path.name + ".head.json")

    @contextmanager
    def _writer_lock(self) -> Iterator[None]:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        try:
            lock_fd = os.open(self.lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError as exc:
            raise LedgerWriterBusyError(
                f"ledger writer lock exists at {self.lock_path}; "
                "verify no writer remains before recovery"
            ) from exc
        try:
            lock_bytes = f"pid={os.getpid()}\n".encode("ascii")
            os.write(lock_fd, lock_bytes)
            os.fsync(lock_fd)
            os.close(lock_fd)
            yield
        finally:
            with suppress(OSError):
                os.close(lock_fd)
            with suppress(FileNotFoundError):
                self.lock_path.unlink()

    def _read_events_unlocked(self) -> list[LedgerEvent]:
        if not self.path.exists():
            if self.head_path.exists():
                raise LedgerIntegrityError(
                    "ledger file is missing while its durable head checkpoint remains"
                )
            return []
        raw_bytes = self.path.read_bytes()
        if raw_bytes and not raw_bytes.endswith(b"\n"):
            raise LedgerIntegrityError("ledger ends with an incomplete event line")
        events: list[LedgerEvent] = []
        for line_number, line in enumerate(raw_bytes.splitlines(), 1):
            try:
                decoded = line.decode("utf-8")
                raw = strict_json_loads(decoded)
                if not isinstance(raw, dict):
                    raise ValueError("event must be a JSON object")
                if _contains_secret_key(raw):
                    raise ValueError("secret-like content is forbidden in the research ledger")
                if calculate_event_hash(raw) != raw.get("event_hash"):
                    raise LedgerIntegrityError(f"event hash mismatch at line {line_number}")
                event = EVENT_ADAPTER.validate_python(raw)
                events.append(event)
            except (
                UnicodeDecodeError,
                json.JSONDecodeError,
                ValidationError,
                TypeError,
                ValueError,
            ) as exc:
                if isinstance(exc, LedgerIntegrityError):
                    raise
                raise LedgerIntegrityError(
                    f"invalid ledger event at line {line_number}: {exc}"
                ) from exc
        state = replay_events(events, ledger=self)
        self._verify_artifact_files(state)
        if not self.head_path.exists():
            raise LedgerIntegrityError("ledger head checkpoint is missing")
        try:
            checkpoint = strict_json_loads(self.head_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError, ValueError) as exc:
            raise LedgerIntegrityError("ledger head checkpoint is unreadable") from exc
        expected_head = {
            "format": "ov1-jsonl-hash-chain-head-v1",
            "sequence": len(events),
            "last_hash": state.last_hash,
        }
        if checkpoint != expected_head:
            raise LedgerIntegrityError("ledger head checkpoint does not match the event history")
        return events

    def _write_head_checkpoint(self, state: ReplayState) -> None:
        checkpoint = {
            "format": "ov1-jsonl-hash-chain-head-v1",
            "sequence": len(state.events),
            "last_hash": state.last_hash,
        }
        temporary = self.head_path.with_name(self.head_path.name + ".tmp." + uuid.uuid4().hex)
        descriptor = os.open(temporary, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        try:
            with os.fdopen(descriptor, "wb") as checkpoint_file:
                checkpoint_file.write((canonical_json(checkpoint) + "\n").encode("utf-8"))
                checkpoint_file.flush()
                os.fsync(checkpoint_file.fileno())
            os.replace(temporary, self.head_path)
        except BaseException:
            with suppress(FileNotFoundError):
                temporary.unlink()
            raise

    def replay(self) -> ReplayState:
        if self.lock_path.exists():
            raise LedgerWriterBusyError(
                f"ledger writer lock exists at {self.lock_path}; "
                "read refused while state may be changing"
            )
        return replay_events(self._read_events_unlocked(), ledger=self)

    def verify(self) -> dict[str, Any]:
        state = self.replay()
        return {
            "result": "PASS",
            "verification_status": (
                "NO_LEDGER_HISTORY_TO_VERIFY" if not state.events else "LOCAL_INTEGRITY_VERIFIED"
            ),
            "trust_level": (
                LedgerTrustLevel.LOCAL_INTEGRITY_VERIFIED.value
                if state.events
                else LedgerTrustLevel.ROLLBACK_PROTECTION_UNAVAILABLE.value
            ),
            "external_anchor_status": (
                "RECORDED_WITNESS_RECEIPTS_VERIFIED"
                if self.anchor_provider is not None and state.promotion_anchor_receipts
                else "PROVIDER_CONFIGURED_NO_ANCHORED_PROMOTION"
                if self.anchor_provider is not None
                else "NO_EXTERNAL_ANCHOR_CONFIGURED"
            ),
            "event_count": len(state.events),
            "last_hash": state.last_hash,
            "hypothesis_count": len(state.hypotheses),
            "plan_count": len(state.plans),
            "dataset_count": len(state.datasets),
            "trial_attempt_count": sum(state.attempt_count_by_family.values()),
            "research_attempt_count_by_multiplicity_root": dict(
                sorted(state.attempt_count_by_multiplicity_root.items())
            ),
            "statistical_trial_count": sum(state.statistical_count_by_family.values()),
            "global_statistical_trial_count": sum(
                state.statistical_count_by_multiple_testing_family.values()
            ),
            "oos_lock_count": len(state.oos_locks),
            "oos_access_count": len(state.oos_accesses),
            "anchored_promotion_count": len(state.promotion_anchor_receipts),
        }

    def _append_payload_and_checkpoint(self, payload: bytes, state: ReplayState) -> None:
        prior_exists = self.path.exists()
        prior_size = self.path.stat().st_size if prior_exists else 0
        try:
            descriptor = os.open(self.path, os.O_CREAT | os.O_APPEND | os.O_WRONLY, 0o600)
            try:
                with os.fdopen(descriptor, "ab", closefd=False) as ledger_file:
                    ledger_file.write(payload)
                    ledger_file.flush()
                    os.fsync(descriptor)
            finally:
                os.close(descriptor)
            self._write_head_checkpoint(state)
        except BaseException:
            if prior_exists:
                with self.path.open("r+b") as ledger_file:
                    ledger_file.truncate(prior_size)
                    ledger_file.flush()
                    os.fsync(ledger_file.fileno())
            else:
                with suppress(FileNotFoundError):
                    self.path.unlink()
            raise

    def append_promotion(
        self, decision: PromotionDecision
    ) -> tuple[LedgerEvent, LedgerEvent | None]:
        if not decision.eligible_for_next_research_gate:
            return (
                self.append(
                    EventType.PROMOTION_EVALUATED,
                    decision,
                    occurred_at_utc=decision.evaluated_at_utc,
                ),
                None,
            )
        provider = self._anchor_provider
        if provider is None or decision.external_anchor is None:
            raise LedgerIntegrityError("eligible promotion requires an external anchor provider")
        if _contains_secret_key(decision.model_dump(mode="json")):
            raise ValueError("secret-like content is forbidden in the research ledger")
        with self._writer_lock():
            existing = self._read_events_unlocked()
            state = replay_events(existing, ledger=self)
            if not self.verify_external_anchor(
                decision.external_anchor, state, require_current=True
            ):
                raise LedgerIntegrityError("pre-promotion external anchor no longer matches ledger")

            def make_event(
                current: ReplayState, event_type: EventType, payload: BaseModel, at: datetime
            ) -> LedgerEvent:
                offset = at.utcoffset()
                if at.tzinfo is None or offset is None or offset != timedelta(0):
                    raise ValueError("event time must be timezone-aware UTC")
                payload_data = payload.model_dump(mode="json")
                base: dict[str, Any] = {
                    "event_id": uuid.uuid4().hex,
                    "sequence": current.next_sequence,
                    "occurred_at_utc": at.astimezone(UTC).isoformat().replace("+00:00", "Z"),
                    "previous_hash": current.last_hash,
                    "event_type": event_type.value,
                    "payload": payload_data,
                }
                complete = {**base, "event_hash": calculate_event_hash(base)}
                return EVENT_ADAPTER.validate_python(complete)

            promotion_event = make_event(
                state,
                EventType.PROMOTION_EVALUATED,
                decision,
                decision.evaluated_at_utc,
            )
            post_anchor = provider.anchor(
                ledger_id=self.ledger_id,
                sequence=promotion_event.sequence,
                head_hash=promotion_event.event_hash,
                anchored_at_utc=decision.evaluated_at_utc,
            )
            after_promotion = ReplayState(events=[*state.events, promotion_event])
            if post_anchor is None or not self.verify_external_anchor(
                post_anchor, after_promotion, require_current=True
            ):
                raise LedgerIntegrityError("external witness refused the promotion event head")
            anchor_receipt = PromotionAnchorReceipt(
                decision_id=decision.decision_id,
                anchor=post_anchor,
            )
            anchor_event = make_event(
                after_promotion,
                EventType.PROMOTION_ANCHORED,
                anchor_receipt,
                decision.evaluated_at_utc,
            )
            new_events = [*existing, promotion_event, anchor_event]
            next_state = replay_events(new_events, ledger=self)
            self._verify_artifact_files(next_state)
            payload = b"".join(
                (canonical_json(event.model_dump(mode="json")) + "\n").encode("utf-8")
                for event in (promotion_event, anchor_event)
            )
            self._append_payload_and_checkpoint(payload, next_state)
            return promotion_event, anchor_event

    def append(
        self,
        event_type: EventType,
        payload: BaseModel,
        *,
        occurred_at_utc: datetime | None = None,
    ) -> LedgerEvent:
        if _contains_secret_key(payload.model_dump(mode="json")):
            raise ValueError("secret-like content is forbidden in the research ledger")
        with self._writer_lock():
            existing = self._read_events_unlocked()
            state = replay_events(existing, ledger=self)
            when = occurred_at_utc or datetime.now(UTC)
            offset = when.utcoffset()
            if when.tzinfo is None or offset is None or offset != timedelta(0):
                raise ValueError("event time must be timezone-aware UTC")
            payload_data = payload.model_dump(mode="json")
            base: dict[str, Any] = {
                "event_id": uuid.uuid4().hex,
                "sequence": state.next_sequence,
                "occurred_at_utc": when.astimezone(UTC).isoformat().replace("+00:00", "Z"),
                "previous_hash": state.last_hash,
                "event_type": event_type.value,
                "payload": payload_data,
            }
            complete = {**base, "event_hash": calculate_event_hash(base)}
            event = EVENT_ADAPTER.validate_python(complete)
            next_state = replay_events([*existing, event], ledger=self)
            self._verify_artifact_files(next_state)
            line = (canonical_json(event.model_dump(mode="json")) + "\n").encode("utf-8")
            self._append_payload_and_checkpoint(line, next_state)
            return event


def count_trial_family(state: ReplayState, trial_family_id: str) -> dict[str, int]:
    return state.trial_count(trial_family_id)
