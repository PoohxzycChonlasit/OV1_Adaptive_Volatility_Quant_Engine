from __future__ import annotations

import json
import re
import tempfile
import unittest
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator, FormatChecker  # type: ignore[import-untyped]
from pydantic import ValidationError

from ov1.domain.models import IDENTIFIER_WHITESPACE, has_identifier_content
from ov1.research.config import ResearchConfigError, load_research_config
from ov1.research.governance import (
    ResearchActionRejected,
    ResearchGovernance,
    evaluate_promotion,
    make_split_plan,
)
from ov1.research.models import (
    ActorType,
    CostModelPolicy,
    EventType,
    OOSAccess,
    ResearchStage,
    SearchParameter,
    SearchValueType,
    TimeRange,
    TrialCancelled,
    TrialDecision,
    TrialTechnicalFailure,
    calculate_event_hash,
    canonical_json,
    make_oos_lock,
)
from ov1.research.trial_ledger import (
    LedgerIntegrityError,
    LedgerWriterBusyError,
    TrialLedger,
)
from tests.research_fixtures import (
    make_dataset,
    make_hypothesis,
    make_plan,
    make_result,
    make_spec,
    make_split,
    make_trial,
    seed_governance,
    when,
)

ROOT = Path(__file__).resolve().parents[1]
SCHEMA_PATH = ROOT / "schemas" / "research_governance.schema.json"


class ResearchGovernanceTests(unittest.TestCase):
    def setUp(self) -> None:
        self._temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self._temporary.cleanup)
        self.temp_path = Path(self._temporary.name)
        self.ledger_path = self.temp_path / "trial_ledger.jsonl"

    def _seed(self, **kwargs: Any) -> tuple[Any, ...]:
        return seed_governance(self.ledger_path, **kwargs)

    def test_schema_is_draft_2020_12_and_matches_typed_event_contracts(self) -> None:
        from ov1.research.models import EVENT_ADAPTER

        schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
        generated = EVENT_ADAPTER.json_schema()
        self.assertEqual(schema["$schema"], "https://json-schema.org/draft/2020-12/schema")
        Draft202012Validator.check_schema(schema)
        self.assertEqual(schema["$defs"], generated["$defs"])
        self.assertEqual(schema["oneOf"], generated["oneOf"])
        validator = Draft202012Validator(schema, format_checker=FormatChecker())
        self.assertTrue(list(validator.iter_errors({"not": "an event"})))
        self.assertTrue(list(validator.iter_errors({"event_type": "TRIAL_COMPLETED"})))

    def test_identifier_unicode_and_whitespace_contract_matches_schema(self) -> None:
        schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
        pattern = schema["$defs"]["Hypothesis"]["properties"]["hypothesis_id"]["pattern"]
        for whitespace in IDENTIFIER_WHITESPACE:
            self.assertFalse(has_identifier_content(whitespace))
            self.assertIsNone(re.search(pattern, whitespace))
            with self.assertRaises(ValidationError):
                type(make_hypothesis())(
                    **{**make_hypothesis().model_dump(mode="python"), "hypothesis_id": whitespace}
                )
        for identifier in ("normal-id", "Δ-識別子", "﻿"):
            self.assertTrue(has_identifier_content(identifier))
            self.assertIsNotNone(re.search(pattern, identifier))

    def test_config_is_strict_and_keeps_execution_disabled(self) -> None:
        config = load_research_config()
        self.assertEqual(config.mode, "research")
        self.assertFalse(config.orders_enabled)
        self.assertFalse(config.private_execution_enabled)
        self.assertTrue(config.locked_oos_required)
        invalid = self.temp_path / "research.yaml"
        invalid.write_text(
            "mode: research\norders_enabled: true\nprivate_execution_enabled: false\n"
            "locked_oos_required: true\ntrial_ledger_required: true\n",
            encoding="utf-8",
        )
        with self.assertRaises(ResearchConfigError):
            load_research_config(invalid)

    def test_hypothesis_plan_dataset_and_split_are_registered_before_trial(self) -> None:
        governance, ledger, _, _, _, _, plan = self._seed()
        self.assertEqual(ledger.verify()["event_count"], 5)
        self.assertEqual(ledger.replay().current_plan(plan.hypothesis_id), plan)
        with self.assertRaises(LedgerIntegrityError):
            governance.complete_trial(make_result("never-started", at=when(5)))
        self.assertEqual(ledger.verify()["event_count"], 5)

    def test_plan_versions_are_immutable_and_do_not_reset_family_count(self) -> None:
        governance, ledger, _, _, dataset, split, plan = self._seed()
        governance.start_trial(make_trial("trial-one", 1, plan=plan, dataset=dataset, split=split))
        governance.complete_trial(make_result("trial-one", at=when(6), metric="-0.1"))
        plan2 = make_plan(
            split,
            plan_id="synthetic-plan-2",
            version=2,
            created_at=when(6),
            frozen_at=when(7),
        )
        family_reset = type(plan2)(
            **{**plan2.model_dump(mode="python"), "trial_family_id": "renamed-family"}
        )
        with self.assertRaises(LedgerIntegrityError):
            governance.freeze_plan(family_reset)
        governance.freeze_plan(plan2)
        state = ledger.replay()
        self.assertEqual(len(state.plans), 2)
        self.assertEqual(state.plans[(plan.hypothesis_id, 1)].plan_hash, plan.plan_hash)
        trial_two = make_trial(
            "trial-two",
            2,
            plan=plan2,
            dataset=dataset,
            split=split,
            at=when(8),
            actor=ActorType.AI,
        )
        governance.start_trial(trial_two)
        self.assertEqual(state.trial_count(plan.trial_family_id)["statistical_count"], 1)
        self.assertEqual(ledger.replay().trial_count(plan.trial_family_id)["attempt_count"], 2)

    def test_backdated_preregistration_is_rejected_after_current_history(self) -> None:
        ledger = TrialLedger(self.ledger_path)
        governance = ResearchGovernance(ledger)
        hypothesis = make_hypothesis(when(1))
        spec = make_spec()
        dataset = make_dataset()
        split = make_split(when(4))
        governance.register_hypothesis(hypothesis)
        governance.register_dataset_spec(spec)
        governance.materialize_dataset(dataset)
        governance.freeze_split(split)
        backdated = make_plan(split, created_at=when(1), frozen_at=when(2))
        with self.assertRaises(LedgerIntegrityError):
            governance.freeze_plan(backdated)
        self.assertEqual(len(ledger.replay().plans), 0)

    def test_duplicate_plan_version_cannot_mutate_frozen_criteria(self) -> None:
        governance, ledger, _, _, _, split, plan = self._seed()
        changed = plan.model_dump(mode="python")
        changed["acceptance_criteria"] = ()
        # The typed plan itself rejects an empty criterion set.
        with self.assertRaises(ValidationError):
            type(plan)(**changed)
        with self.assertRaises(LedgerIntegrityError):
            governance.freeze_plan(plan)
        self.assertEqual(len(ledger.replay().plans), 1)

    def test_trial_budget_rejects_and_records_inspected_extra_candidate(self) -> None:
        governance, ledger, _, _, dataset, split, plan = self._seed(
            plan=make_plan(make_split(), maximum_trial_budget=1)
        )
        governance.start_trial(make_trial("budget-one", 1, plan=plan, dataset=dataset, split=split))
        governance.complete_trial(make_result("budget-one", at=when(6)))
        extra = make_trial("budget-extra", 2, plan=plan, dataset=dataset, split=split, at=when(7))
        with self.assertRaises(ResearchActionRejected):
            governance.start_trial(extra, inspected_metrics={"net_return": "-0.2"})
        state = ledger.replay()
        self.assertEqual(
            state.trial_count(plan.trial_family_id),
            {
                "attempt_count": 2,
                "statistical_count": 2,
                "technical_excluded_count": 0,
            },
        )
        self.assertEqual(
            state.rejected_attempts["budget-extra"].rejection_reason, "TRIAL_BUDGET_EXCEEDED"
        )

    def test_trial_before_preregistration_is_rejected(self) -> None:
        ledger = TrialLedger(self.ledger_path)
        governance = ResearchGovernance(ledger)
        trial = make_trial("premature-trial", 1)
        with self.assertRaises(ResearchActionRejected):
            governance.start_trial(trial)
        self.assertEqual(ledger.verify()["event_count"], 0)

    def test_search_space_escape_is_rejected_and_inspected_metrics_count(self) -> None:
        governance, ledger, _, _, dataset, split, plan = self._seed()
        candidate = make_trial(
            "outside-space",
            1,
            plan=plan,
            dataset=dataset,
            split=split,
            parameters={"threshold": "3.0"},
        )
        with self.assertRaises(ResearchActionRejected):
            governance.start_trial(candidate, inspected_metrics={"net_return": "-1"})
        state = ledger.replay()
        self.assertEqual(state.trial_count(plan.trial_family_id)["statistical_count"], 1)
        self.assertIn("outside-space", state.rejected_attempts)

    def test_human_ai_negative_and_abandoned_results_count_equally(self) -> None:
        governance, ledger, _, _, dataset, split, plan = self._seed()
        first = make_trial("negative-human", 1, plan=plan, dataset=dataset, split=split)
        governance.start_trial(first)
        governance.complete_trial(make_result("negative-human", at=when(6), metric="-0.1"))
        second = make_trial(
            "abandoned-ai",
            2,
            plan=plan,
            dataset=dataset,
            split=split,
            at=when(7),
            actor=ActorType.AI,
        )
        governance.start_trial(second)
        governance.complete_trial(
            make_result(
                "abandoned-ai",
                at=when(8),
                metric="0.2",
                decision=TrialDecision.REJECT,
            ).model_copy(update={"selected_from_trial_ids": ("negative-human",)})
        )
        count = TrialLedger(self.ledger_path).replay().trial_count(plan.trial_family_id)
        self.assertEqual(count["attempt_count"], 2)
        self.assertEqual(count["statistical_count"], 2)
        self.assertIn("negative-human", ledger.replay().trial_results)
        self.assertEqual(TrialLedger(self.ledger_path).verify()["statistical_trial_count"], 2)

    def test_technical_failure_exclusion_requires_reason_and_evidence_but_stays_recorded(
        self,
    ) -> None:
        governance, ledger, _, _, dataset, split, plan = self._seed()
        governance.start_trial(
            make_trial("tech-excluded", 1, plan=plan, dataset=dataset, split=split)
        )
        governance.record_technical_failure(
            TrialTechnicalFailure(
                trial_id="tech-excluded",
                failed_at_utc=when(6),
                failure_reason="SYNTHETIC_IO_INTERRUPTION",
                technical_evidence_refs=("SYNTHETIC_ERROR_LOG_FIXTURE",),
                material_outcome_observed_or_used=False,
            )
        )
        governance.start_trial(
            make_trial("tech-counted", 2, plan=plan, dataset=dataset, split=split, at=when(7))
        )
        governance.record_technical_failure(
            TrialTechnicalFailure(
                trial_id="tech-counted",
                failed_at_utc=when(8),
                failure_reason="SYNTHETIC_PARTIAL_METRIC_OBSERVED",
                technical_evidence_refs=("SYNTHETIC_ERROR_LOG_FIXTURE_2",),
                material_outcome_observed_or_used=True,
            )
        )
        state = ledger.replay()
        self.assertIn("tech-excluded", state.technical_failures)
        self.assertEqual(
            state.trial_count(plan.trial_family_id),
            {
                "attempt_count": 2,
                "statistical_count": 1,
                "technical_excluded_count": 1,
            },
        )
        with self.assertRaises(ValidationError):
            TrialTechnicalFailure(
                trial_id="bad-tech",
                failed_at_utc=when(8),
                failure_reason="SYNTHETIC_FAILURE",
                technical_evidence_refs=(),
                material_outcome_observed_or_used=False,
            )

    def test_cancellation_is_retained_but_not_statistically_counted(self) -> None:
        governance, ledger, _, _, dataset, split, plan = self._seed()
        governance.start_trial(make_trial("cancelled", 1, plan=plan, dataset=dataset, split=split))
        governance.cancel_trial(
            TrialCancelled(
                trial_id="cancelled",
                cancelled_at_utc=when(6),
                reason="SYNTHETIC_CANCEL_BEFORE_RESULT",
            )
        )
        state = ledger.replay()
        self.assertIn("cancelled", state.cancelled_trials)
        self.assertEqual(state.trial_count(plan.trial_family_id)["statistical_count"], 0)
        self.assertEqual(state.trial_count(plan.trial_family_id)["attempt_count"], 1)

    def test_planned_dataset_cannot_substitute_for_materialized_identity(self) -> None:
        spec = make_spec()
        split = make_split()
        plan = make_plan(split)
        governance, ledger, *_ = self._seed(
            dataset=None, spec=spec, split=split, plan=plan, materialize=False
        )
        start = make_trial("planned-only", 1, plan=plan, dataset=make_dataset(), split=split)
        # The fixture dataset is intentionally not registered in this ledger.
        with self.assertRaises(LedgerIntegrityError):
            governance.start_trial(start)
        self.assertNotIn("planned-only", ledger.replay().trial_starts)

    def test_materialized_identity_is_content_addressed_and_immutable(self) -> None:
        dataset = make_dataset()
        self.assertEqual(dataset, make_dataset())
        changed = dataset.model_dump(mode="python")
        changed["partition_ids"] = ("different-partition",)
        with self.assertRaises(ValidationError):
            type(dataset)(**changed)
        changed_range = make_dataset().model_dump(mode="python")
        changed_range["time_range"] = TimeRange(
            start_utc=datetime(2020, 1, 2, tzinfo=UTC),
            end_utc=datetime(2020, 1, 10, tzinfo=UTC),
        )
        with self.assertRaises(ValidationError):
            type(dataset)(**changed_range)

    def test_split_rejects_overlap_naive_time_and_noncanonical_identity(self) -> None:
        with self.assertRaises(ValidationError):
            TimeRange(start_utc=datetime(2020, 1, 1), end_utc=datetime(2020, 1, 2))
        with self.assertRaises(ValidationError):
            make_split_plan(
                development=TimeRange(
                    start_utc=datetime(2020, 1, 1, tzinfo=UTC),
                    end_utc=datetime(2020, 1, 5, tzinfo=UTC),
                ),
                validation=TimeRange(
                    start_utc=datetime(2020, 1, 4, tzinfo=UTC),
                    end_utc=datetime(2020, 1, 6, tzinfo=UTC),
                ),
                locked_oos=TimeRange(
                    start_utc=datetime(2020, 1, 6, tzinfo=UTC),
                    end_utc=datetime(2020, 1, 7, tzinfo=UTC),
                ),
                frozen_at_utc=when(3),
            )
        with self.assertRaises(ValidationError):
            SearchParameter(
                name="text-range",
                value_type=SearchValueType.STRING,
                minimum="1",
                maximum="2",
            )

    def test_numeric_results_are_finite_canonical_and_criteria_are_recomputed(self) -> None:
        result = make_result("numeric", at=when(6))
        payload = result.model_dump(mode="python")
        payload["metrics"] = {"net_return": "1.00"}
        canonical_result = type(result)(**payload)
        self.assertEqual(canonical_result.metrics["net_return"], "1")
        payload["metrics"] = {"net_return": "NaN"}
        with self.assertRaises(ValidationError):
            type(result)(**payload)

        governance, ledger, _, _, dataset, split, plan = self._seed()
        governance.start_trial(
            make_trial("criteria-forged", 1, plan=plan, dataset=dataset, split=split)
        )
        forged = make_result("criteria-forged", at=when(6)).model_copy(
            update={"criteria_results": {"net_return": False}}
        )
        with self.assertRaises(LedgerIntegrityError):
            governance.complete_trial(forged)
        self.assertNotIn("criteria-forged", ledger.replay().trial_results)

    def test_oos_requires_exact_lock_and_access_and_reveal_cannot_reset(self) -> None:
        governance, ledger, hypothesis, _, dataset, split, plan = self._seed()
        with self.assertRaises(LedgerIntegrityError):
            governance.record_oos_access(
                OOSAccess(
                    access_id="access-without-lock",
                    lock_id="f" * 64,
                    accessed_at_utc=when(5),
                    actor_type=ActorType.HUMAN,
                    purpose="SYNTHETIC_INVALID_ACCESS_TEST",
                    code_commit="1" * 40,
                    config_hash=plan.config_hash_expectation,
                    metrics_revealed=False,
                )
            )
        with self.assertRaises(LedgerIntegrityError):
            governance.lock_oos(
                hypothesis_id=hypothesis.hypothesis_id,
                plan_id=plan.plan_id,
                plan_version=1,
                dataset_id="sha256:" + "f" * 64,
                split_plan_id=split.split_plan_id,
                code_commit="1" * 40,
                config_hash=plan.config_hash_expectation,
                locked_at_utc=when(5),
            )
        lock = governance.lock_oos(
            hypothesis_id=hypothesis.hypothesis_id,
            plan_id=plan.plan_id,
            plan_version=1,
            dataset_id=dataset.dataset_id,
            split_plan_id=split.split_plan_id,
            code_commit="1" * 40,
            config_hash=plan.config_hash_expectation,
            locked_at_utc=when(5),
        )
        access = OOSAccess(
            access_id="revealed-access",
            lock_id=lock.lock_id,
            accessed_at_utc=when(6),
            actor_type=ActorType.AI,
            purpose="SYNTHETIC_GOVERNANCE_DEMONSTRATION",
            code_commit="1" * 40,
            config_hash=plan.config_hash_expectation,
            result_evidence_ref="SYNTHETIC_OOS_RESULT_FIXTURE",
            metrics_revealed=True,
            design_influenced=True,
        )
        governance.record_oos_access(access)
        with self.assertRaises(LedgerIntegrityError):
            governance.record_oos_access(
                access.model_copy(
                    update={
                        "access_id": "attempt-to-reset-reveal",
                        "accessed_at_utc": when(7),
                        "metrics_revealed": False,
                        "design_influenced": False,
                        "result_evidence_ref": None,
                    }
                )
            )
        self.assertTrue(ledger.replay().is_lock_revealed(lock.lock_id))

    def test_oos_lock_with_wrong_plan_hash_is_rejected(self) -> None:
        governance, ledger, hypothesis, _, dataset, split, plan = self._seed()
        wrong = make_oos_lock(
            hypothesis_id=hypothesis.hypothesis_id,
            plan_id=plan.plan_id,
            plan_version=1,
            plan_hash="f" * 64,
            dataset_id=dataset.dataset_id,
            split_plan_id=split.split_plan_id,
            oos_segment_id=split.oos_segment_id,
            code_commit="1" * 40,
            config_hash=plan.config_hash_expectation,
            locked_at_utc=when(5),
        )
        with self.assertRaises(LedgerIntegrityError):
            ledger.append(EventType.OOS_LOCKED, wrong, occurred_at_utc=when(5))

    def test_locked_oos_result_requires_prior_lock_and_reveal(self) -> None:
        governance, ledger, hypothesis, _, dataset, split, plan = self._seed()
        oos_trial = make_trial(
            "oos-result-trial",
            1,
            plan=plan,
            dataset=dataset,
            split=split,
            at=when(5),
            stage=ResearchStage.LOCKED_OOS,
        )
        governance.start_trial(oos_trial)
        with self.assertRaises(LedgerIntegrityError):
            governance.complete_trial(make_result("oos-result-trial", at=when(6)))
        lock = governance.lock_oos(
            hypothesis_id=hypothesis.hypothesis_id,
            plan_id=plan.plan_id,
            plan_version=1,
            dataset_id=dataset.dataset_id,
            split_plan_id=split.split_plan_id,
            code_commit="1" * 40,
            config_hash=plan.config_hash_expectation,
            locked_at_utc=when(6),
        )
        with self.assertRaises(LedgerIntegrityError):
            governance.complete_trial(make_result("oos-result-trial", at=when(7)))
        governance.record_oos_access(
            OOSAccess(
                access_id="oos-result-access",
                lock_id=lock.lock_id,
                accessed_at_utc=when(7),
                actor_type=ActorType.HUMAN,
                purpose="SYNTHETIC_OOS_FIXTURE",
                code_commit="1" * 40,
                config_hash=plan.config_hash_expectation,
                result_evidence_ref="SYNTHETIC_OOS_METRICS",
                metrics_revealed=True,
            )
        )
        governance.complete_trial(make_result("oos-result-trial", at=when(8)))
        self.assertIn("oos-result-trial", ledger.replay().trial_results)

    def test_oos_reuse_after_reveal_and_design_change_rejected_new_segment_allowed(self) -> None:
        governance, ledger, hypothesis, _, dataset, split, plan = self._seed()
        lock = governance.lock_oos(
            hypothesis_id=hypothesis.hypothesis_id,
            plan_id=plan.plan_id,
            plan_version=1,
            dataset_id=dataset.dataset_id,
            split_plan_id=split.split_plan_id,
            code_commit="1" * 40,
            config_hash=plan.config_hash_expectation,
            locked_at_utc=when(5),
        )
        governance.record_oos_access(
            OOSAccess(
                access_id="reveal-old-period",
                lock_id=lock.lock_id,
                accessed_at_utc=when(6),
                actor_type=ActorType.HUMAN,
                purpose="SYNTHETIC_OOS_FIXTURE",
                code_commit="1" * 40,
                config_hash=plan.config_hash_expectation,
                result_evidence_ref="SYNTHETIC_OOS_METRICS",
                metrics_revealed=True,
            )
        )
        same_period_split = make_split_plan(
            development=split.development,
            validation=split.validation,
            locked_oos=split.locked_oos,
            frozen_at_utc=when(7),
            purge_window_seconds=1,
        )
        governance.freeze_split(same_period_split)
        plan2 = make_plan(
            same_period_split,
            plan_id="synthetic-plan-2",
            version=2,
            created_at=when(7),
            frozen_at=when(8),
        )
        governance.freeze_plan(plan2)
        state = ledger.replay()
        self.assertTrue(state.has_oos_contamination(lock.lock_id))
        with self.assertRaises(LedgerIntegrityError):
            governance.lock_oos(
                hypothesis_id=hypothesis.hypothesis_id,
                plan_id=plan2.plan_id,
                plan_version=2,
                dataset_id=dataset.dataset_id,
                split_plan_id=same_period_split.split_plan_id,
                code_commit="1" * 40,
                config_hash=plan2.config_hash_expectation,
                locked_at_utc=when(9),
            )

        new_split = make_split_plan(
            development=data_range(1, 4),
            validation=data_range(4, 6),
            locked_oos=data_range(6, 7),
            frozen_at_utc=when(9),
        )
        governance.freeze_split(new_split)
        plan3 = make_plan(
            new_split,
            plan_id="synthetic-plan-3",
            version=3,
            created_at=when(9),
            frozen_at=when(10),
        )
        governance.freeze_plan(plan3)
        new_lock = governance.lock_oos(
            hypothesis_id=hypothesis.hypothesis_id,
            plan_id=plan3.plan_id,
            plan_version=3,
            dataset_id=dataset.dataset_id,
            split_plan_id=new_split.split_plan_id,
            code_commit="1" * 40,
            config_hash=plan3.config_hash_expectation,
            locked_at_utc=when(11),
        )
        self.assertIn(new_lock.lock_id, ledger.replay().oos_locks)

    def test_pre_reveal_plan_change_may_relock_untouched_segment(self) -> None:
        governance, ledger, hypothesis, _, dataset, split, plan = self._seed()
        first_lock = governance.lock_oos(
            hypothesis_id=hypothesis.hypothesis_id,
            plan_id=plan.plan_id,
            plan_version=1,
            dataset_id=dataset.dataset_id,
            split_plan_id=split.split_plan_id,
            code_commit="1" * 40,
            config_hash=plan.config_hash_expectation,
            locked_at_utc=when(5),
        )
        changed_split = make_split_plan(
            development=split.development,
            validation=split.validation,
            locked_oos=split.locked_oos,
            frozen_at_utc=when(6),
            purge_window_seconds=1,
        )
        governance.freeze_split(changed_split)
        plan2 = make_plan(
            changed_split,
            plan_id="pre-reveal-plan-2",
            version=2,
            created_at=when(6),
            frozen_at=when(7),
        )
        governance.freeze_plan(plan2)
        self.assertFalse(ledger.replay().has_oos_contamination(first_lock.lock_id))
        second_lock = governance.lock_oos(
            hypothesis_id=hypothesis.hypothesis_id,
            plan_id=plan2.plan_id,
            plan_version=2,
            dataset_id=dataset.dataset_id,
            split_plan_id=changed_split.split_plan_id,
            code_commit="1" * 40,
            config_hash=plan2.config_hash_expectation,
            locked_at_utc=when(8),
        )
        self.assertNotEqual(first_lock.lock_id, second_lock.lock_id)

    def test_baseline_cost_acceptance_dirty_tree_and_recommendations_fail_closed(self) -> None:
        governance, ledger, _, _, dataset, split, plan = self._seed()
        dirty_trial = make_trial(
            "dirty-trial", 1, plan=plan, dataset=dataset, split=split, dirty=True
        )
        governance.start_trial(dirty_trial)
        governance.complete_trial(
            make_result("dirty-trial", at=when(6), metric="-0.1", include_baseline=False)
        )
        decision = evaluate_promotion(
            ledger.replay(),
            trial_id="dirty-trial",
            requested_stage=ResearchStage.DEVELOPMENT,
            evaluated_at_utc=when(7),
            ai_recommendation="promote",
            owner_recommendation="promote",
        )
        codes = {reason.code.value for reason in decision.blockers}
        self.assertFalse(decision.eligible_for_next_research_gate)
        self.assertTrue(
            {
                "DIRTY_OR_NONREPRODUCIBLE",
                "ACCEPTANCE_CRITERIA_FAILED",
                "MISSING_BASELINE",
                "AI_RECOMMENDATION_ONLY",
                "OWNER_RECOMMENDATION_ONLY",
            }.issubset(codes)
        )

    def test_valid_synthetic_lifecycle_is_eligible_only_for_next_research_gate(self) -> None:
        governance, ledger, hypothesis, _, dataset, split, plan = self._seed()
        governance.start_trial(make_trial("dev-pass", 1, plan=plan, dataset=dataset, split=split))
        governance.complete_trial(make_result("dev-pass", at=when(6)))
        lock = governance.lock_oos(
            hypothesis_id=hypothesis.hypothesis_id,
            plan_id=plan.plan_id,
            plan_version=1,
            dataset_id=dataset.dataset_id,
            split_plan_id=split.split_plan_id,
            code_commit="1" * 40,
            config_hash=plan.config_hash_expectation,
            locked_at_utc=when(7),
        )
        governance.start_trial(
            make_trial(
                "oos-pass",
                2,
                plan=plan,
                dataset=dataset,
                split=split,
                at=when(8),
                stage=ResearchStage.LOCKED_OOS,
                actor=ActorType.AI,
            )
        )
        governance.record_oos_access(
            OOSAccess(
                access_id="synthetic-access",
                lock_id=lock.lock_id,
                accessed_at_utc=when(9),
                actor_type=ActorType.HUMAN_AI_COLLABORATIVE,
                purpose="SYNTHETIC_GOVERNANCE_DEMONSTRATION",
                code_commit="1" * 40,
                config_hash=plan.config_hash_expectation,
                result_evidence_ref="SYNTHETIC_OOS_RESULT_FIXTURE",
                metrics_revealed=True,
            )
        )
        governance.complete_trial(make_result("oos-pass", at=when(10)))
        decision = governance.evaluate_promotion(
            trial_id="oos-pass",
            requested_stage=ResearchStage.LOCKED_OOS,
            evaluated_at_utc=when(11),
        )
        self.assertTrue(decision.eligible_for_next_research_gate)
        self.assertEqual(decision.evidence_tier_claimed, "E1")
        self.assertFalse(any(reason.code.value == "INVALID_LEDGER" for reason in decision.blockers))
        self.assertEqual(ledger.replay().promotions[decision.decision_id], decision)

    def test_invalid_ledger_returns_typed_blocking_promotion_reason(self) -> None:
        governance, ledger, _, _, dataset, split, plan = self._seed()
        governance.start_trial(
            make_trial("tampered-before-promote", 1, plan=plan, dataset=dataset, split=split)
        )
        raw = self.ledger_path.read_bytes().replace(b"SYNTHETIC", b"ALTERED__", 1)
        self.ledger_path.write_bytes(raw)
        decision = governance.evaluate_promotion(
            trial_id="tampered-before-promote",
            requested_stage=ResearchStage.DEVELOPMENT,
            evaluated_at_utc=when(6),
        )
        self.assertFalse(decision.eligible_for_next_research_gate)
        self.assertEqual([reason.code.value for reason in decision.blockers], ["INVALID_LEDGER"])

    def test_missing_cost_reference_blocks_economic_promotion(self) -> None:
        plan = make_plan(cost_model_policy=CostModelPolicy.REQUIRED, cost_model_ref=None)
        governance, ledger, _, _, dataset, split, _ = self._seed(plan=plan)
        start = make_trial(
            "no-cost-trial", 1, plan=plan, dataset=dataset, split=split, cost_model_ref=None
        )
        governance.start_trial(start)
        governance.complete_trial(make_result("no-cost-trial", at=when(6)))
        decision = evaluate_promotion(
            ledger.replay(),
            trial_id="no-cost-trial",
            requested_stage=ResearchStage.DEVELOPMENT,
            evaluated_at_utc=when(7),
        )
        self.assertIn("MISSING_COST_MODEL", {reason.code.value for reason in decision.blockers})

    def test_new_ledger_instance_replays_counts_and_branch_does_not_reset(self) -> None:
        governance, _, _, _, dataset, split, plan = self._seed()
        governance.start_trial(make_trial("branch-one", 1, plan=plan, dataset=dataset, split=split))
        governance.complete_trial(make_result("branch-one", at=when(6)))
        branch_two = make_trial(
            "branch-two",
            2,
            plan=plan,
            dataset=dataset,
            split=split,
            at=when(7),
            actor=ActorType.AI,
        ).model_copy(update={"branch_ref": "task/another-branch"})
        governance.start_trial(branch_two)
        state = TrialLedger(self.ledger_path).replay()
        self.assertEqual(state.trial_count(plan.trial_family_id)["attempt_count"], 2)

    def test_multiple_testing_family_aggregates_across_related_trial_families(self) -> None:
        governance, ledger, _, _, dataset, split, plan = self._seed()
        governance.start_trial(
            make_trial("family-one-trial", 1, plan=plan, dataset=dataset, split=split)
        )
        governance.complete_trial(make_result("family-one-trial", at=when(6)))
        hypothesis2 = make_hypothesis(when(7)).model_copy(
            update={
                "hypothesis_id": "synthetic-hypothesis-2",
                "parent_hypothesis_id": plan.hypothesis_id,
                "created_by_actor_type": ActorType.AI,
            }
        )
        governance.register_hypothesis(hypothesis2)
        plan_data = make_plan(
            split,
            plan_id="synthetic-plan-hypothesis-2",
            created_at=when(7),
            frozen_at=when(8),
        ).model_dump(mode="python")
        plan_data.update(
            {
                "hypothesis_id": hypothesis2.hypothesis_id,
                "trial_family_id": "synthetic-family-counts-2",
                "multiple_testing_family_id": plan.multiple_testing_family_id,
            }
        )
        plan2 = type(plan)(**plan_data)
        governance.freeze_plan(plan2)
        governance.start_trial(
            make_trial(
                "family-two-trial",
                1,
                plan=plan2,
                dataset=dataset,
                split=split,
                at=when(9),
                actor=ActorType.AI,
            )
        )
        state = ledger.replay()
        self.assertEqual(
            state.multiplicity_count(plan.multiple_testing_family_id),
            {"attempt_count": 2, "statistical_count": 1, "technical_excluded_count": 0},
        )

    def test_ledger_detects_edited_deleted_and_reordered_history(self) -> None:
        _, ledger, _, _, dataset, split, plan = self._seed()
        governance = ResearchGovernance(ledger, ("cash_no_trade",))
        governance.start_trial(
            make_trial("tamper-trial", 1, plan=plan, dataset=dataset, split=split)
        )
        governance.complete_trial(make_result("tamper-trial", at=when(6), metric="-0.1"))
        original = self.ledger_path.read_bytes()
        lines = original.splitlines()

        edited = json.loads(lines[0])
        edited["payload"]["notes"] = "rewritten negative history"
        self.ledger_path.write_bytes(
            (canonical_json(edited) + "\n").encode() + b"\n".join(lines[1:]) + b"\n"
        )
        with self.assertRaises(LedgerIntegrityError):
            ledger.verify()

        self.ledger_path.write_bytes(original)
        self.ledger_path.write_bytes(b"\n".join(lines[:-1]) + b"\n")
        with self.assertRaises(LedgerIntegrityError):
            ledger.verify()

        self.ledger_path.write_bytes(b"\n".join(reversed(lines)) + b"\n")
        with self.assertRaises(LedgerIntegrityError):
            ledger.verify()

    def test_deleted_ledger_file_detected_by_durable_head_checkpoint(self) -> None:
        _, ledger, _, _, _, _, _ = self._seed()
        self.ledger_path.unlink()
        with self.assertRaises(LedgerIntegrityError):
            ledger.verify()

    def test_deleted_oos_access_event_is_detected(self) -> None:
        governance, ledger, hypothesis, _, dataset, split, plan = self._seed()
        lock = governance.lock_oos(
            hypothesis_id=hypothesis.hypothesis_id,
            plan_id=plan.plan_id,
            plan_version=1,
            dataset_id=dataset.dataset_id,
            split_plan_id=split.split_plan_id,
            code_commit="1" * 40,
            config_hash=plan.config_hash_expectation,
            locked_at_utc=when(5),
        )
        governance.record_oos_access(
            OOSAccess(
                access_id="access-to-delete",
                lock_id=lock.lock_id,
                accessed_at_utc=when(6),
                actor_type=ActorType.HUMAN,
                purpose="SYNTHETIC_OOS_DELETION_TEST",
                code_commit="1" * 40,
                config_hash=plan.config_hash_expectation,
                result_evidence_ref="SYNTHETIC_OOS_METRICS",
                metrics_revealed=True,
            )
        )
        lines = self.ledger_path.read_bytes().splitlines()
        self.ledger_path.write_bytes(b"\n".join(lines[:-1]) + b"\n")
        with self.assertRaises(LedgerIntegrityError):
            ledger.verify()

    def test_duplicate_event_id_is_detected_even_with_recomputed_chain_hash(self) -> None:
        _, ledger, _, _, _, _, _ = self._seed()
        original_lines = [
            json.loads(line) for line in self.ledger_path.read_text(encoding="utf-8").splitlines()
        ]
        duplicate = dict(original_lines[-1])
        duplicate["sequence"] = len(original_lines) + 1
        duplicate["previous_hash"] = original_lines[-1]["event_hash"]
        duplicate["event_hash"] = calculate_event_hash(duplicate)
        self.ledger_path.write_text(
            "\n".join(canonical_json(item) for item in [*original_lines, duplicate]) + "\n",
            encoding="utf-8",
        )
        with self.assertRaises(LedgerIntegrityError):
            ledger.verify()

    def test_writer_lock_is_single_writer_and_fails_closed(self) -> None:
        ledger = TrialLedger(self.ledger_path)
        ledger.lock_path.parent.mkdir(parents=True, exist_ok=True)
        ledger.lock_path.write_text("pid=synthetic-active-writer\n", encoding="ascii")
        with self.assertRaises(LedgerWriterBusyError):
            ledger.replay()

    def test_secret_like_payload_is_rejected_without_logging_value(self) -> None:
        ledger = TrialLedger(self.ledger_path)
        governance = ResearchGovernance(ledger)
        hypothesis = make_hypothesis()
        unsafe = type(hypothesis)(
            **{
                **hypothesis.model_dump(mode="python"),
                "notes": "api_key=synthetic-secret-value",
            }
        )
        with self.assertRaisesRegex(ValueError, "secret-like content"):
            governance.register_hypothesis(unsafe)


def data_range(start_day: int, end_day: int) -> TimeRange:
    return TimeRange(
        start_utc=datetime(2020, 1, start_day, tzinfo=UTC),
        end_utc=datetime(2020, 1, end_day, tzinfo=UTC),
    )


if __name__ == "__main__":
    unittest.main()
