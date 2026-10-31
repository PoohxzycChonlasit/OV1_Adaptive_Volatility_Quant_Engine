from __future__ import annotations

import hashlib
import json
import subprocess
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

from ov1.research.config import load_research_config, repository_root
from ov1.research.governance import (
    ResearchGovernance,
    make_materialized_dataset,
    make_split_plan,
)
from ov1.research.json_strict import strict_json_loads
from ov1.research.models import (
    AcceptanceCriterion,
    ActorType,
    BaselineComparison,
    BaselineRequirement,
    ComparisonOperator,
    CostModelPolicy,
    DatasetSpec,
    EvidenceArtifact,
    EvidenceArtifactType,
    ExperimentPlan,
    ExternalLedgerAnchor,
    Hypothesis,
    MaterializedDataset,
    MultiplicityControlState,
    OOSAccess,
    ResearchStage,
    SearchParameter,
    SearchValueType,
    SplitPlan,
    StageNotApplicable,
    TimeRange,
    TrialDecision,
    TrialResult,
    TrialRunStatus,
    TrialStarted,
    TrialTechnicalFailure,
)
from ov1.research.trial_ledger import TrialLedger
from ov1.research.trust import ExternalAnchorProvider


def when(day: int, hour: int = 0) -> datetime:
    return datetime(2026, 9, day, hour, 0, tzinfo=UTC)


class SyntheticTestWitness:
    """Explicit in-memory witness for synthetic governance tests only."""

    _provider_id = "SYNTHETIC_TEST_ONLY"

    @property
    def provider_id(self) -> str:
        return self._provider_id

    def __init__(self) -> None:
        self.issued: dict[str, ExternalLedgerAnchor] = {}
        self.latest: dict[str, tuple[int, str]] = {}

    def anchor(
        self,
        *,
        ledger_id: str,
        sequence: int,
        head_hash: str,
        anchored_at_utc: datetime,
    ) -> ExternalLedgerAnchor | None:
        latest = self.latest.get(ledger_id)
        if latest and (sequence < latest[0] or (sequence == latest[0] and head_hash != latest[1])):
            return None
        self.latest[ledger_id] = (sequence, head_hash)
        receipt = hashlib.sha256(f"{ledger_id}:{sequence}:{head_hash}".encode()).hexdigest()
        anchor = ExternalLedgerAnchor(
            ledger_id=ledger_id,
            sequence=sequence,
            head_hash=head_hash,
            anchored_at_utc=anchored_at_utc,
            provider_id=self.provider_id,
            witness_id="SYNTHETIC_TEST_ONLY_MEMORY_WITNESS",
            receipt_ref=f"synthetic-test-receipt:{receipt}",
        )
        self.issued[anchor.receipt_ref] = anchor
        return anchor

    def verify(
        self,
        anchor: ExternalLedgerAnchor,
        *,
        ledger_id: str,
        sequence: int,
        head_hash: str,
    ) -> bool:
        return self.issued.get(anchor.receipt_ref) == anchor and (
            anchor.ledger_id,
            anchor.sequence,
            anchor.head_hash,
        ) == (ledger_id, sequence, head_hash)

    def verify_current(
        self,
        anchor: ExternalLedgerAnchor,
        *,
        ledger_id: str,
        sequence: int,
        head_hash: str,
    ) -> bool:
        return self.verify(
            anchor, ledger_id=ledger_id, sequence=sequence, head_hash=head_hash
        ) and self.latest.get(ledger_id) == (sequence, head_hash)


SYNTHETIC_TEST_WITNESS = SyntheticTestWitness()


class FileBackedSyntheticTestWitness:
    """Durable fake witness for replayable synthetic demonstrations only."""

    _provider_id = "SYNTHETIC_TEST_ONLY"

    @property
    def provider_id(self) -> str:
        return self._provider_id

    def __init__(self, receipt_path: str | Path) -> None:
        self.receipt_path = Path(receipt_path)

    def _read(self) -> list[ExternalLedgerAnchor]:
        if not self.receipt_path.exists():
            return []
        raw = strict_json_loads(self.receipt_path.read_text(encoding="utf-8"))
        if not isinstance(raw, list):
            raise ValueError("synthetic witness receipt store must be a JSON array")
        return [ExternalLedgerAnchor.model_validate(item) for item in raw]

    def anchor(
        self,
        *,
        ledger_id: str,
        sequence: int,
        head_hash: str,
        anchored_at_utc: datetime,
    ) -> ExternalLedgerAnchor | None:
        anchors = self._read()
        prior = [item for item in anchors if item.ledger_id == ledger_id]
        latest = max(prior, key=lambda item: item.sequence, default=None)
        if latest is not None:
            if sequence < latest.sequence or (
                sequence == latest.sequence and head_hash != latest.head_hash
            ):
                return None
            if sequence == latest.sequence:
                return latest
        receipt = hashlib.sha256(f"{ledger_id}:{sequence}:{head_hash}".encode()).hexdigest()
        result = ExternalLedgerAnchor(
            ledger_id=ledger_id,
            sequence=sequence,
            head_hash=head_hash,
            anchored_at_utc=anchored_at_utc,
            provider_id=self.provider_id,
            witness_id="SYNTHETIC_TEST_ONLY_FILE_WITNESS",
            receipt_ref=f"synthetic-test-receipt:{receipt}",
        )
        self.receipt_path.parent.mkdir(parents=True, exist_ok=True)
        anchors.append(result)
        temporary = self.receipt_path.with_name(self.receipt_path.name + ".tmp")
        temporary.write_text(
            json.dumps(
                [item.model_dump(mode="json") for item in anchors],
                ensure_ascii=False,
                indent=2,
                sort_keys=True,
            )
            + "\n",
            encoding="utf-8",
        )
        temporary.replace(self.receipt_path)
        return result

    def verify(
        self,
        anchor: ExternalLedgerAnchor,
        *,
        ledger_id: str,
        sequence: int,
        head_hash: str,
    ) -> bool:
        return anchor in self._read() and (anchor.ledger_id, anchor.sequence, anchor.head_hash) == (
            ledger_id,
            sequence,
            head_hash,
        )

    def verify_current(
        self,
        anchor: ExternalLedgerAnchor,
        *,
        ledger_id: str,
        sequence: int,
        head_hash: str,
    ) -> bool:
        anchors = [item for item in self._read() if item.ledger_id == ledger_id]
        latest = max(anchors, key=lambda item: item.sequence, default=None)
        return (
            latest == anchor
            and anchor.sequence == sequence
            and anchor.head_hash == head_hash
            and self.verify(anchor, ledger_id=ledger_id, sequence=sequence, head_hash=head_hash)
        )


def _register_fixture_artifact(
    governance: ResearchGovernance,
    *,
    evidence_id: str,
    artifact_type: EvidenceArtifactType,
    at: datetime,
    code_commit: str,
    config_hash: str,
    dataset_id: str,
    split_plan_id: str,
    plan_id: str,
    producer_trial_id: str | None = None,
    lock_id: str | None = None,
    baseline_id: str | None = None,
) -> str:
    if evidence_id in governance.ledger.replay().evidence_artifacts:
        return evidence_id
    root = governance.ledger.artifact_root
    relative = (
        Path(".synthetic-evidence") / f"{hashlib.sha256(evidence_id.encode()).hexdigest()}.txt"
    )
    artifact_path = root / relative
    artifact_path.parent.mkdir(parents=True, exist_ok=True)
    content = f"SYNTHETIC_TEST_ONLY\n{evidence_id}\n{producer_trial_id}\n{lock_id}\n".encode()
    artifact_path.write_bytes(content)
    bound_id = evidence_id
    governance.register_evidence_artifact(
        EvidenceArtifact(
            evidence_id=bound_id,
            artifact_type=artifact_type,
            artifact_uri=relative.as_posix(),
            content_hash=hashlib.sha256(content).hexdigest(),
            created_at_utc=at,
            producer_trial_id=producer_trial_id,
            lock_id=lock_id,
            baseline_id=baseline_id,
            code_commit=code_commit,
            config_hash=config_hash,
            dataset_id=dataset_id,
            split_plan_id=split_plan_id,
            plan_id=plan_id,
            synthetic=True,
            notes="SYNTHETIC_TEST_ONLY; no research result",
        )
    )
    return bound_id


def data_time_range(start_day: int, end_day: int) -> TimeRange:
    return TimeRange(
        start_utc=datetime(2020, 1, start_day, tzinfo=UTC),
        end_utc=datetime(2020, 1, end_day, tzinfo=UTC),
    )


def make_spec() -> DatasetSpec:
    return DatasetSpec(
        dataset_spec_id="synthetic-btc-options-spec",
        venue="synthetic-deribit",
        product_scope="synthetic-btc-options",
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
        multiplicity_root_hypothesis_id="synthetic-hypothesis-1",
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
        ResearchStage.TRANSACTION_COST_STRESS,
        ResearchStage.PARAMETER_STABILITY,
        ResearchStage.LOCKED_OOS,
    ),
    maximum_trial_budget: int = 10,
    cost_model_policy: CostModelPolicy = CostModelPolicy.VERSIONED_REF,
    cost_model_ref: str | None = "synthetic-cost-model-v1",
    economic_claim: bool = True,
    not_applicable_stage_policies: tuple[StageNotApplicable, ...] | None = None,
) -> ExperimentPlan:
    active_split = split or make_split()
    if not_applicable_stage_policies is None:
        not_applicable_stage_policies = (
            (
                StageNotApplicable(
                    stage=ResearchStage.WALK_FORWARD_VALIDATION,
                    policy_id="SYNTHETIC_NO_WALK_FORWARD_FOLDS_V1",
                    rationale="synthetic fixture split contains no walk-forward folds",
                ),
            )
            if ResearchStage.WALK_FORWARD_VALIDATION not in stages
            and not active_split.walk_forward_folds
            else ()
        )
    return ExperimentPlan(
        plan_id=plan_id,
        hypothesis_id="synthetic-hypothesis-1",
        plan_version=version,
        created_at_utc=created_at or when(3),
        frozen_at_utc=frozen_at or when(4),
        dataset_spec_id="synthetic-btc-options-spec",
        split_plan_id=active_split.split_plan_id,
        trial_family_id="synthetic-family-counts-1",
        multiplicity_root_hypothesis_id="synthetic-hypothesis-1",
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
        not_applicable_stage_policies=not_applicable_stage_policies,
        locked_oos_intended=True,
        multiple_testing_family_id="synthetic-multiplicity-family",
        code_commit_expectation="ANY_CLEAN_COMMIT",
        config_hash_expectation=load_research_config().config_hash,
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
    head = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=repository_root(),
        check=True,
        capture_output=True,
        text=True,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    ).stdout.strip()
    return TrialStarted(
        trial_id=trial_id,
        trial_family_id=active_plan.trial_family_id,
        multiple_testing_family_id=active_plan.multiple_testing_family_id,
        trial_sequence_number=sequence,
        hypothesis_id=active_plan.hypothesis_id,
        multiplicity_root_hypothesis_id=active_plan.multiplicity_root_hypothesis_id,
        plan_id=active_plan.plan_id,
        plan_version=active_plan.plan_version,
        plan_hash=active_plan.plan_hash,
        dataset_id=active_dataset.dataset_id,
        split_plan_id=active_split.split_plan_id,
        code_commit=head,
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


class FixtureResearchGovernance(ResearchGovernance):
    """Adds real temporary-file artifacts to synthetic fixture operations."""

    def complete_trial(self, result: TrialResult) -> None:
        state = self.ledger.replay()
        start = state.trial_starts.get(result.trial_id)
        if start is None:
            return super().complete_trial(result)
        evidence_refs = tuple(f"{ref}:{result.trial_id}" for ref in result.evidence_refs)
        comparisons = []
        for comparison in result.baseline_comparisons:
            evidence_id = f"{comparison.evidence_ref}:{result.trial_id}:{comparison.baseline_id}"
            _register_fixture_artifact(
                self,
                evidence_id=evidence_id,
                artifact_type=EvidenceArtifactType.BASELINE_COMPARISON,
                at=result.completed_at_utc,
                code_commit=start.code_commit,
                config_hash=start.config_hash,
                dataset_id=start.dataset_id,
                split_plan_id=start.split_plan_id,
                plan_id=start.plan_id,
                producer_trial_id=start.trial_id,
                baseline_id=comparison.baseline_id,
            )
            registered = self.ledger.replay().evidence_artifacts[evidence_id]
            comparisons.append(
                comparison.model_copy(
                    update={
                        "evidence_ref": evidence_id,
                        "metrics_hash": registered.content_hash,
                        "dataset_id": start.dataset_id,
                        "split_plan_id": start.split_plan_id,
                        "plan_id": start.plan_id,
                        "trial_family_id": start.trial_family_id,
                        "cost_model_ref": start.cost_model_ref,
                    }
                )
            )
        for evidence_id in evidence_refs:
            _register_fixture_artifact(
                self,
                evidence_id=evidence_id,
                artifact_type=EvidenceArtifactType.TRIAL_RESULT,
                at=result.completed_at_utc,
                code_commit=start.code_commit,
                config_hash=start.config_hash,
                dataset_id=start.dataset_id,
                split_plan_id=start.split_plan_id,
                plan_id=start.plan_id,
                producer_trial_id=start.trial_id,
            )
        bound = result.model_copy(
            update={"evidence_refs": evidence_refs, "baseline_comparisons": tuple(comparisons)}
        )
        super().complete_trial(bound)

    def record_oos_access(self, access: OOSAccess) -> None:
        if access.result_evidence_ref is None:
            return super().record_oos_access(access)
        state = self.ledger.replay()
        lock = state.oos_locks[access.lock_id]
        evidence_id = f"{access.result_evidence_ref}:{access.access_id}"
        _register_fixture_artifact(
            self,
            evidence_id=evidence_id,
            artifact_type=EvidenceArtifactType.OOS_ACCESS,
            at=access.accessed_at_utc,
            code_commit=lock.code_commit,
            config_hash=lock.config_hash,
            dataset_id=lock.dataset_id,
            split_plan_id=lock.split_plan_id,
            plan_id=lock.plan_id,
            lock_id=lock.lock_id,
        )
        super().record_oos_access(access.model_copy(update={"result_evidence_ref": evidence_id}))

    def record_technical_failure(self, failure: TrialTechnicalFailure) -> None:
        state = self.ledger.replay()
        start = state.trial_starts.get(failure.trial_id)
        if start is None:
            return super().record_technical_failure(failure)
        refs = []
        for ref in failure.technical_evidence_refs:
            evidence_id = f"{ref}:{failure.trial_id}:{failure.failed_at_utc.isoformat()}"
            _register_fixture_artifact(
                self,
                evidence_id=evidence_id,
                artifact_type=EvidenceArtifactType.TECHNICAL_FAILURE,
                at=failure.failed_at_utc,
                code_commit=start.code_commit,
                config_hash=start.config_hash,
                dataset_id=start.dataset_id,
                split_plan_id=start.split_plan_id,
                plan_id=start.plan_id,
                producer_trial_id=start.trial_id,
            )
            refs.append(evidence_id)
        super().record_technical_failure(
            failure.model_copy(update={"technical_evidence_refs": tuple(refs)})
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
    anchor_provider: ExternalAnchorProvider | None = None,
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
    ledger_path = Path(path)
    ledger = TrialLedger.for_synthetic_test(
        ledger_path,
        artifact_root=ledger_path.parent,
        anchor_provider=anchor_provider or SYNTHETIC_TEST_WITNESS,
    )
    governance = FixtureResearchGovernance(
        ledger,
        load_research_config().baseline_registry,
        require_clean_tree_for_promotion=True,
        config_hash=load_research_config().config_hash,
    )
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
