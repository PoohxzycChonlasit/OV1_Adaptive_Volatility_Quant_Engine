from __future__ import annotations

import json
import subprocess
import tempfile
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

from ov1.research.config import repository_root
from ov1.research.governance import (
    ResearchGovernance,
    evaluate_promotion,
    make_materialized_dataset,
    make_split_plan,
)
from ov1.research.models import (
    ActorType,
    EventType,
    OOSAccess,
    PromotionDecision,
    ResearchStage,
    TechnicalFailureCategory,
    TimeRange,
    TrialTechnicalFailure,
)
from ov1.research.trial_ledger import LedgerIntegrityError, TrialLedger
from tests.research_fixtures import (
    SyntheticTestWitness,
    make_hypothesis,
    make_plan,
    make_result,
    make_trial,
    seed_governance,
    when,
)

ROOT = repository_root()
OUTPUT = ROOT / "evidence" / "OV1-000C" / "OV1-000C-R1_DIRECT_ADVERSARIAL_RESULTS.json"


def _expect_blocked(results: dict[str, str], name: str, action: Callable[[], object]) -> None:
    try:
        action()
    except (LedgerIntegrityError, ValueError):
        results[name] = "BLOCKED_AS_EXPECTED"
        return
    raise AssertionError(f"adversarial action unexpectedly succeeded: {name}")


def _codes(decision: PromotionDecision) -> set[str]:
    return {item.code.value for item in decision.blockers}


def run_checks() -> dict[str, str]:
    results: dict[str, str] = {}
    with tempfile.TemporaryDirectory(prefix="ov1-r1-direct-") as temporary:
        base = Path(temporary)

        # 1. Reveal one period, then change display scope, selection text, data ID,
        # split ID and plan version while preserving the venue/product and interval.
        governance, _, hypothesis, spec, dataset, split, plan = seed_governance(
            base / "oos-laundering" / "ledger.jsonl"
        )
        commit = make_trial("oos-lock-source", 1, plan=plan).code_commit
        lock = governance.lock_oos(
            hypothesis_id=hypothesis.hypothesis_id,
            plan_id=plan.plan_id,
            plan_version=1,
            dataset_id=dataset.dataset_id,
            split_plan_id=split.split_plan_id,
            code_commit=commit,
            config_hash=plan.config_hash_expectation,
            locked_at_utc=when(5),
        )
        governance.record_oos_access(
            OOSAccess(
                access_id="direct-reveal",
                lock_id=lock.lock_id,
                accessed_at_utc=when(6),
                actor_type=ActorType.HUMAN,
                purpose="SYNTHETIC_DIRECT_AUDIT",
                code_commit=commit,
                config_hash=plan.config_hash_expectation,
                result_evidence_ref="DIRECT_REVEAL",
                metrics_revealed=True,
            )
        )
        relabeled_spec = spec.model_copy(
            update={
                "dataset_spec_id": "direct-relabeled-spec",
                "venue_product_scope": "renamed-display-only",
                "instrument_selection_rule": "changed-selection-description",
                "created_at_utc": when(7),
            }
        )
        relabeled_dataset = make_materialized_dataset(
            dataset_spec_id=relabeled_spec.dataset_spec_id,
            schema_version="direct-v2",
            source_artifact_ids=("independent-source-a", "independent-source-b"),
            artifact_hashes=("a" * 64, "b" * 64),
            time_range=dataset.time_range,
            partition_ids=("direct-partition-v2",),
            normalization_version=relabeled_spec.normalization_version_intent,
            transformation_version="direct-transform-v2",
            created_at_utc=when(7),
        )
        relabeled_split = make_split_plan(
            development=split.development,
            validation=split.validation,
            locked_oos=split.locked_oos,
            frozen_at_utc=when(7),
            purge_window_seconds=1,
        )
        governance.register_dataset_spec(relabeled_spec)
        governance.materialize_dataset(relabeled_dataset)
        governance.freeze_split(relabeled_split)
        relabeled_plan = make_plan(
            relabeled_split,
            plan_id="direct-relabeled-plan",
            version=2,
            created_at=when(7),
            frozen_at=when(8),
        ).model_copy(update={"dataset_spec_id": relabeled_spec.dataset_spec_id})
        governance.freeze_plan(relabeled_plan)
        _expect_blocked(
            results,
            "1_oos_scope_relabel_laundering",
            lambda: governance.lock_oos(
                hypothesis_id=hypothesis.hypothesis_id,
                plan_id=relabeled_plan.plan_id,
                plan_version=2,
                dataset_id=relabeled_dataset.dataset_id,
                split_plan_id=relabeled_split.split_plan_id,
                code_commit=commit,
                config_hash=relabeled_plan.config_hash_expectation,
                locked_at_utc=when(9),
            ),
        )

        # 2. Entirely outside materialized data is rejected at trial start.
        outside = make_split_plan(
            development=datetime_range(11, 12),
            validation=datetime_range(12, 13),
            locked_oos=datetime_range(13, 14),
            frozen_at_utc=when(3),
        )
        outside_plan = make_plan(outside)
        outside_governance, _, _, _, outside_dataset, _, _ = seed_governance(
            base / "outside-split" / "ledger.jsonl", split=outside, plan=outside_plan
        )
        _expect_blocked(
            results,
            "2_dataset_split_containment",
            lambda: outside_governance.start_trial(
                make_trial(
                    "outside-split", 1, plan=outside_plan, dataset=outside_dataset, split=outside
                )
            ),
        )

        # 3. A plan-level false value does not weaken the immutable global policy.
        clean_governance, clean_ledger, _, _, clean_dataset, clean_split, weak_plan = (
            seed_governance(
                base / "global-clean" / "ledger.jsonl",
                plan=make_plan().model_copy(update={"require_clean_tree_for_promotion": False}),
            )
        )
        dirty = make_trial(
            "global-clean-dirty",
            1,
            plan=weak_plan,
            dataset=clean_dataset,
            split=clean_split,
            dirty=True,
        )
        clean_governance.start_trial(dirty)
        clean_governance.complete_trial(make_result(dirty.trial_id, at=when(6)))
        decision = evaluate_promotion(
            clean_ledger.replay(),
            trial_id=dirty.trial_id,
            requested_stage=ResearchStage.DEVELOPMENT,
            evaluated_at_utc=when(7),
        )
        if "DIRTY_OR_NONREPRODUCIBLE" not in _codes(decision):
            raise AssertionError("global clean-tree policy was bypassed")
        results["3_global_clean_policy_precedence"] = "BLOCKED_AS_EXPECTED"

        # 4. Missing baseline configuration produces a typed blocker.
        absent_ledger = TrialLedger(base / "absent-baseline" / "ledger.jsonl")
        absent_decision = ResearchGovernance(
            absent_ledger, baseline_registry=None
        ).evaluate_promotion(
            trial_id="absent-baseline-trial",
            requested_stage=ResearchStage.DEVELOPMENT,
            evaluated_at_utc=when(2),
        )
        if "BASELINE_REGISTRY_UNAVAILABLE" not in _codes(absent_decision):
            raise AssertionError("promotion did not block on an absent baseline registry")
        results["4_baseline_registry_fail_closed"] = "BLOCKED_AS_EXPECTED"

        # 5. Opaque evidence, nonexistent commit and invalid config are all blocked.
        lineage_gov, lineage_ledger, _, _, lineage_dataset, lineage_split, lineage_plan = (
            seed_governance(base / "lineage" / "ledger.jsonl")
        )
        opaque = make_trial(
            "opaque-result", 1, plan=lineage_plan, dataset=lineage_dataset, split=lineage_split
        )
        lineage_gov.start_trial(opaque)
        _expect_blocked(
            results,
            "5a_unregistered_evidence",
            lambda: lineage_ledger.append(
                EventType.TRIAL_COMPLETED,
                make_result(opaque.trial_id, at=when(6)),
                occurred_at_utc=when(6),
            ),
        )
        fake_commit = make_trial(
            "fabricated-commit",
            2,
            plan=lineage_plan,
            dataset=lineage_dataset,
            split=lineage_split,
            at=when(7),
        ).model_copy(update={"code_commit": "0" * 40})
        lineage_gov.start_trial(fake_commit)
        lineage_gov.complete_trial(make_result(fake_commit.trial_id, at=when(8)))
        fake_commit_decision = evaluate_promotion(
            lineage_ledger.replay(),
            trial_id=fake_commit.trial_id,
            requested_stage=ResearchStage.DEVELOPMENT,
            evaluated_at_utc=when(9),
        )
        if "CODE_COMMIT_UNVERIFIED" not in _codes(fake_commit_decision):
            raise AssertionError("fabricated commit reached promotion")
        results["5_lineage_git_and_config"] = "BLOCKED_AS_EXPECTED"
        invalid_config = make_trial(
            "fabricated-config",
            3,
            plan=lineage_plan,
            dataset=lineage_dataset,
            split=lineage_split,
            at=when(10),
        ).model_copy(update={"config_hash": "f" * 64})
        _expect_blocked(
            results,
            "5b_fabricated_config",
            lambda: lineage_gov.start_trial(invalid_config),
        )
        results["5c_nonexistent_commit"] = "BLOCKED_AS_EXPECTED"

        # 6. A child cannot restart the root count with a caller-chosen lineage.
        root_gov, _, root, _, _, _, _ = seed_governance(base / "root-reset" / "ledger.jsonl")
        bad_child = make_hypothesis(when(7)).model_copy(
            update={
                "hypothesis_id": "direct-child-reset",
                "parent_hypothesis_id": root.hypothesis_id,
                "multiplicity_root_hypothesis_id": "direct-child-reset",
            }
        )
        _expect_blocked(
            results,
            "6_child_multiplicity_root_reset",
            lambda: root_gov.register_hypothesis(bad_child),
        )

        # 7. A late-only paper plan cannot claim missing canonical predecessors.
        paper_plan = make_plan(
            stages=(ResearchStage.PAPER_ELIGIBILITY_REVIEW,),
            not_applicable_stage_policies=(),
        )
        paper_gov, paper_ledger, _, _, paper_dataset, paper_split, paper_plan = seed_governance(
            base / "stage-skip" / "ledger.jsonl", plan=paper_plan
        )
        paper_trial = make_trial(
            "paper-only",
            1,
            plan=paper_plan,
            dataset=paper_dataset,
            split=paper_split,
            stage=ResearchStage.PAPER_ELIGIBILITY_REVIEW,
        )
        paper_gov.start_trial(paper_trial)
        paper_gov.complete_trial(make_result(paper_trial.trial_id, at=when(6)))
        paper_decision = evaluate_promotion(
            paper_ledger.replay(),
            trial_id=paper_trial.trial_id,
            requested_stage=ResearchStage.PAPER_ELIGIBILITY_REVIEW,
            evaluated_at_utc=when(7),
        )
        if "MISSING_VALIDATION_STAGE" not in _codes(paper_decision):
            raise AssertionError("paper-only plan skipped canonical predecessors")
        results["7_stage_skip_and_missing_predecessor"] = "BLOCKED_AS_EXPECTED"

        # 8. Caller-authored eligible events are semantically recomputed.
        forge_gov, forge_ledger, _, _, _, _, _ = seed_governance(
            base / "promotion-forge" / "ledger.jsonl"
        )
        forged = PromotionDecision(
            decision_id="direct-forged-promotion",
            trial_id="no-such-trial",
            evaluated_at_utc=when(5),
            requested_stage=ResearchStage.DEVELOPMENT,
            eligible_for_next_research_gate=True,
            blockers=(),
        )
        _expect_blocked(
            results,
            "8_forged_eligible_promotion_event",
            lambda: forge_ledger.append(
                EventType.PROMOTION_EVALUATED, forged, occurred_at_utc=when(5)
            ),
        )

        # 9. Matching local checkpoints cannot override the fake witness's newer head.
        rollback_provider = SyntheticTestWitness()
        rollback_gov, rollback_ledger, rollback_root, *_ = seed_governance(
            base / "rollback" / "ledger.jsonl", anchor_provider=rollback_provider
        )
        old_bytes = rollback_ledger.path.read_bytes()
        old_head = rollback_ledger.head_path.read_bytes()
        old_state = rollback_ledger.replay()
        old_anchor = rollback_ledger.request_external_anchor(old_state, when(5))
        if old_anchor is None:
            raise AssertionError("synthetic witness did not anchor starting head")
        rollback_gov.register_hypothesis(
            make_hypothesis(when(7)).model_copy(
                update={
                    "hypothesis_id": "rollback-later-child",
                    "parent_hypothesis_id": rollback_root.hypothesis_id,
                    "multiplicity_root_hypothesis_id": (
                        rollback_root.multiplicity_root_hypothesis_id
                    ),
                }
            )
        )
        newer_state = rollback_ledger.replay()
        if rollback_ledger.request_external_anchor(newer_state, when(8)) is None:
            raise AssertionError("synthetic witness did not advance its monotonic head")
        rollback_ledger.path.write_bytes(old_bytes)
        rollback_ledger.head_path.write_bytes(old_head)
        if rollback_ledger.verify()["verification_status"] != "LOCAL_INTEGRITY_VERIFIED":
            raise AssertionError("expected restored old prefix to pass local-only integrity")
        decision = rollback_gov.evaluate_promotion(
            trial_id="missing-after-rollback",
            requested_stage=ResearchStage.DEVELOPMENT,
            evaluated_at_utc=when(9),
        )
        if "EXTERNAL_LEDGER_ANCHOR_REQUIRED" not in _codes(decision):
            raise AssertionError("restored prefix obtained rollback-protected promotion")
        results["9_restored_local_prefix"] = "PROMOTION_BLOCKED_BY_NEWER_WITNESS_HEAD"

        # 10. A started attempt remains counted when unregistered technical evidence fails.
        tech_gov, tech_ledger, _, _, tech_dataset, tech_split, tech_plan = seed_governance(
            base / "technical-exclusion" / "ledger.jsonl"
        )
        tech_trial = make_trial(
            "self-attested-tech-failure",
            1,
            plan=tech_plan,
            dataset=tech_dataset,
            split=tech_split,
        )
        tech_gov.start_trial(tech_trial)
        failure = TrialTechnicalFailure(
            trial_id=tech_trial.trial_id,
            failed_at_utc=when(6),
            failure_reason="SYNTHETIC_UNVERIFIED_FAILURE",
            failure_category=TechnicalFailureCategory.IO_INTERRUPTION,
            technical_evidence_refs=("opaque-technical-ref",),
            material_outcome_observed_or_used=False,
        )
        _expect_blocked(
            results,
            "10_technical_failure_self_attestation",
            lambda: tech_ledger.append(
                EventType.TRIAL_TECHNICAL_FAILURE, failure, occurred_at_utc=when(6)
            ),
        )
        if (
            tech_ledger.replay().attempt_count_by_multiplicity_root[
                tech_plan.multiplicity_root_hypothesis_id
            ]
            != 1
        ):
            raise AssertionError("technical exclusion removed a started multiplicity attempt")

        # Bounded P2 checks: duplicate JSON object and OOS start before a lock.
        duplicate_gov, duplicate_ledger, *_ = seed_governance(
            base / "duplicate-json" / "ledger.jsonl"
        )
        del duplicate_gov
        first_line = duplicate_ledger.path.read_text(encoding="utf-8").splitlines()[0]
        duplicate_ledger.path.write_text(
            duplicate_ledger.path.read_text(encoding="utf-8").replace(
                first_line,
                first_line.replace('"sequence":', '"sequence":1,"sequence":', 1),
                1,
            ),
            encoding="utf-8",
        )
        _expect_blocked(results, "p2_duplicate_json_key", duplicate_ledger.verify)

        oos_gov, _, _, _, oos_dataset, oos_split, oos_plan = seed_governance(
            base / "oos-start-before-lock" / "ledger.jsonl"
        )
        oos_trial = make_trial(
            "oos-before-lock",
            1,
            plan=oos_plan,
            dataset=oos_dataset,
            split=oos_split,
            stage=ResearchStage.LOCKED_OOS,
        )
        _expect_blocked(
            results,
            "p2_oos_trial_start_before_lock",
            lambda: oos_gov.start_trial(oos_trial),
        )
    return results


def datetime_range(start_day: int, end_day: int) -> TimeRange:
    return TimeRange(
        start_utc=datetime(2020, 1, start_day, tzinfo=UTC),
        end_utc=datetime(2020, 1, end_day, tzinfo=UTC),
    )


def main() -> int:
    results = run_checks()
    if len([key for key in results if key.split("_")[0].isdigit()]) != 10:
        raise AssertionError("not all ten Audit-001 P1 reproductions ran")
    OUTPUT.write_text(
        json.dumps(
            {
                "task_id": "OV1-000C-R1_GOVERNANCE_INTEGRITY_AND_PROMOTION_CLOSURE",
                "classification": "SYNTHETIC_TEST_ONLY",
                "execution": "Standalone bounded adversarial script outside pytest.",
                "tested_head": subprocess.run(
                    ["git", "rev-parse", "HEAD"],
                    cwd=ROOT,
                    check=True,
                    capture_output=True,
                    text=True,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                ).stdout.strip(),
                "attack_results": results,
                "successful_safety_bypasses": 0,
                "production_external_anchor_configured": False,
                "live_or_trading_authority_created": False,
            },
            ensure_ascii=False,
            indent=2,
            sort_keys=True,
        )
        + "\n",
        encoding="utf-8",
    )
    print(
        json.dumps({"result": "PASS", "attack_count": len(results), "receipt": OUTPUT.as_posix()})
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
