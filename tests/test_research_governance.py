from __future__ import annotations

import hashlib
import io
import json
import os
import re
import subprocess
import tempfile
import unittest
from argparse import Namespace
from contextlib import redirect_stdout
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from unittest.mock import patch

from jsonschema import Draft202012Validator, FormatChecker  # type: ignore[import-untyped]
from pydantic import ValidationError

from ov1.domain.models import IDENTIFIER_WHITESPACE, has_identifier_content
from ov1.research.config import ResearchConfigError, load_research_config
from ov1.research.git_lineage import git_commit_exists
from ov1.research.governance import (
    ResearchActionRejected,
    ResearchGovernance,
    evaluate_promotion,
    make_materialized_dataset,
    make_split_plan,
)
from ov1.research.models import (
    ActorType,
    CostModelPolicy,
    EventType,
    EvidenceArtifact,
    EvidenceArtifactType,
    EvidenceProvenance,
    OOSAccess,
    PromotionDecision,
    ResearchStage,
    SearchParameter,
    SearchValueType,
    StageNotApplicable,
    TechnicalFailureCategory,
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
from ov1.research.trust import (
    AnchorTrustDomain,
    ExecutionTrustDomain,
    ProjectRepositoryIdentity,
    trusted_provider_for_config,
)
from tests.research_fixtures import (
    FileBackedSyntheticTestWitness,
    SyntheticTestWitness,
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
        ledger_path = kwargs.pop("ledger_path", self.ledger_path)
        return seed_governance(ledger_path, **kwargs)

    def _create_synthetic_git_repository(self, name: str) -> tuple[Path, str]:
        repository = self.temp_path / name
        repository.mkdir()
        repository_environment = os.environ.copy()
        for variable in (
            "GIT_DIR",
            "GIT_WORK_TREE",
            "GIT_INDEX_FILE",
            "GIT_COMMON_DIR",
            "GIT_OBJECT_DIRECTORY",
            "GIT_ALTERNATE_OBJECT_DIRECTORIES",
        ):
            repository_environment.pop(variable, None)
        repository_environment.update(
            {
                "GIT_AUTHOR_NAME": "OV1 Test",
                "GIT_AUTHOR_EMAIL": "test@example.invalid",
                "GIT_COMMITTER_NAME": "OV1 Test",
                "GIT_COMMITTER_EMAIL": "test@example.invalid",
                "GIT_AUTHOR_DATE": "2000-01-01T00:00:00+00:00",
                "GIT_COMMITTER_DATE": "2000-01-01T00:00:00+00:00",
            }
        )
        subprocess.run(
            ["git", "init", "-q"],
            cwd=repository,
            env=repository_environment,
            check=True,
        )
        (repository / "fixture.txt").write_text(
            f"deterministic OV1 test fixture: {name}\n", encoding="utf-8"
        )
        subprocess.run(
            ["git", "add", "fixture.txt"],
            cwd=repository,
            env=repository_environment,
            check=True,
        )
        subprocess.run(
            [
                "git",
                "-c",
                "commit.gpgsign=false",
                "commit",
                "-m",
                f"synthetic fixture: {name}",
            ],
            cwd=repository,
            env=repository_environment,
            capture_output=True,
            check=True,
        )
        commit = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=repository,
            env=repository_environment,
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
        return repository, commit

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

    def test_numeric_boolean_and_non_utc_offset_are_rejected_by_schema_and_python(self) -> None:
        schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
        numeric_schema = {
            "$schema": schema["$schema"],
            "$defs": schema["$defs"],
            "$ref": "#/$defs/SearchParameter",
        }
        numeric_payload = make_plan().search_space[0].model_dump(mode="json")
        numeric_payload["allowed_values"] = [True]
        numeric_payload["minimum"] = None
        numeric_payload["maximum"] = None
        self.assertTrue(
            list(
                Draft202012Validator(numeric_schema, format_checker=FormatChecker()).iter_errors(
                    numeric_payload
                )
            )
        )
        with self.assertRaises(ValidationError):
            SearchParameter(**numeric_payload)

        _, ledger, *_ = self._seed()
        event_payload = ledger.replay().events[0].model_dump(mode="json")
        event_payload["occurred_at_utc"] = "2026-09-01T00:00:00+07:00"
        self.assertTrue(
            list(
                Draft202012Validator(schema, format_checker=FormatChecker()).iter_errors(
                    event_payload
                )
            )
        )
        from ov1.research.models import EVENT_ADAPTER

        with self.assertRaises(ValidationError):
            EVENT_ADAPTER.validate_python(event_payload)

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
        self.assertEqual(ledger.verify()["event_count"], 6)
        self.assertEqual(ledger.replay().current_plan(plan.hypothesis_id), plan)
        with self.assertRaises(LedgerIntegrityError):
            governance.complete_trial(make_result("never-started", at=when(5)))
        self.assertEqual(ledger.verify()["event_count"], 6)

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
                failure_category=TechnicalFailureCategory.IO_INTERRUPTION,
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
                failure_category=TechnicalFailureCategory.MATERIAL_OUTCOME_PARTIAL,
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
                failure_category=TechnicalFailureCategory.OTHER_DETERMINISTIC,
                technical_evidence_refs=(),
                material_outcome_observed_or_used=False,
            )

    def test_opaque_technical_failure_evidence_cannot_exclude_a_started_attempt(self) -> None:
        governance, ledger, _, _, dataset, split, plan = self._seed()
        governance.start_trial(
            make_trial("opaque-tech", 1, plan=plan, dataset=dataset, split=split)
        )
        failure = TrialTechnicalFailure(
            trial_id="opaque-tech",
            failed_at_utc=when(6),
            failure_reason="SYNTHETIC_IO_FAILURE",
            failure_category=TechnicalFailureCategory.IO_INTERRUPTION,
            technical_evidence_refs=("no-such-registered-artifact",),
            material_outcome_observed_or_used=False,
        )
        with self.assertRaisesRegex(LedgerIntegrityError, "unregistered evidence"):
            ledger.append(EventType.TRIAL_TECHNICAL_FAILURE, failure, occurred_at_utc=when(6))
        state = ledger.replay()
        self.assertEqual(
            state.attempt_count_by_multiplicity_root[plan.multiplicity_root_hypothesis_id], 1
        )
        self.assertNotIn("opaque-tech", state.technical_failures)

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
        with self.assertRaises(LedgerIntegrityError):
            governance.start_trial(oos_trial)
        lock = governance.lock_oos(
            hypothesis_id=hypothesis.hypothesis_id,
            plan_id=plan.plan_id,
            plan_version=1,
            dataset_id=dataset.dataset_id,
            split_plan_id=split.split_plan_id,
            code_commit=oos_trial.code_commit,
            config_hash=plan.config_hash_expectation,
            locked_at_utc=when(4),
        )
        governance.start_trial(oos_trial)
        with self.assertRaises(LedgerIntegrityError):
            governance.complete_trial(make_result("oos-result-trial", at=when(6)))
        governance.record_oos_access(
            OOSAccess(
                access_id="oos-result-access",
                lock_id=lock.lock_id,
                accessed_at_utc=when(7),
                actor_type=ActorType.HUMAN,
                purpose="SYNTHETIC_OOS_FIXTURE",
                code_commit=oos_trial.code_commit,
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

    def test_oos_scope_relabel_and_new_dataset_identity_do_not_restore_revealed_period(
        self,
    ) -> None:
        governance, ledger, hypothesis, spec, dataset, split, plan = self._seed()
        first_lock = governance.lock_oos(
            hypothesis_id=hypothesis.hypothesis_id,
            plan_id=plan.plan_id,
            plan_version=1,
            dataset_id=dataset.dataset_id,
            split_plan_id=split.split_plan_id,
            code_commit=make_trial("scope-lock-source", 1, plan=plan).code_commit,
            config_hash=plan.config_hash_expectation,
            locked_at_utc=when(5),
        )
        governance.record_oos_access(
            OOSAccess(
                access_id="scope-revealed",
                lock_id=first_lock.lock_id,
                accessed_at_utc=when(6),
                actor_type=ActorType.HUMAN,
                purpose="SYNTHETIC_SCOPE_IDENTITY_TEST",
                code_commit=first_lock.code_commit,
                config_hash=first_lock.config_hash,
                result_evidence_ref="SYNTHETIC_SCOPE_REVEAL",
                metrics_revealed=True,
            )
        )
        renamed_spec = spec.model_copy(
            update={
                "dataset_spec_id": "synthetic-btc-options-spec-relabeled",
                "venue_product_scope": "arbitrary-display-label",
                "instrument_selection_rule": "DIFFERENT_SELECTION_LABEL",
                "created_at_utc": when(7),
            }
        )
        renamed_dataset = make_materialized_dataset(
            dataset_spec_id=renamed_spec.dataset_spec_id,
            schema_version="synthetic-schema-v2",
            source_artifact_ids=("new-independent-source-x", "new-independent-source-y"),
            artifact_hashes=("c" * 64, "d" * 64),
            time_range=dataset.time_range,
            partition_ids=("synthetic-partition-relabeled",),
            normalization_version=renamed_spec.normalization_version_intent,
            transformation_version="features-synthetic-v2",
            created_at_utc=when(7),
        )
        relabeled_split = make_split_plan(
            development=split.development,
            validation=split.validation,
            locked_oos=split.locked_oos,
            frozen_at_utc=when(7),
            purge_window_seconds=1,
        )
        governance.register_dataset_spec(renamed_spec)
        governance.materialize_dataset(renamed_dataset)
        governance.freeze_split(relabeled_split)
        relabeled_plan = make_plan(
            relabeled_split,
            plan_id="synthetic-plan-relabeled-scope",
            version=2,
            created_at=when(7),
            frozen_at=when(8),
        ).model_copy(update={"dataset_spec_id": renamed_spec.dataset_spec_id})
        governance.freeze_plan(relabeled_plan)
        self.assertEqual(
            spec.canonical_market_product_scope_id,
            renamed_spec.canonical_market_product_scope_id,
        )
        self.assertNotEqual(dataset.dataset_id, renamed_dataset.dataset_id)
        with self.assertRaisesRegex(LedgerIntegrityError, "revealed OOS segment"):
            governance.lock_oos(
                hypothesis_id=hypothesis.hypothesis_id,
                plan_id=relabeled_plan.plan_id,
                plan_version=2,
                dataset_id=renamed_dataset.dataset_id,
                split_plan_id=relabeled_split.split_plan_id,
                code_commit=first_lock.code_commit,
                config_hash=relabeled_plan.config_hash_expectation,
                locked_at_utc=when(9),
            )

        child = make_hypothesis(when(10)).model_copy(
            update={
                "hypothesis_id": "synthetic-oos-child",
                "parent_hypothesis_id": hypothesis.hypothesis_id,
                "multiplicity_root_hypothesis_id": hypothesis.multiplicity_root_hypothesis_id,
            }
        )
        child_spec = spec.model_copy(
            update={"dataset_spec_id": "synthetic-child-spec", "created_at_utc": when(10)}
        )
        child_dataset = make_materialized_dataset(
            dataset_spec_id=child_spec.dataset_spec_id,
            schema_version="synthetic-schema-child",
            source_artifact_ids=("child-source-a", "child-source-b"),
            artifact_hashes=("e" * 64, "f" * 64),
            time_range=dataset.time_range,
            partition_ids=("synthetic-child-partition",),
            normalization_version=child_spec.normalization_version_intent,
            transformation_version="features-synthetic-child",
            created_at_utc=when(10),
        )
        child_split = make_split_plan(
            development=split.development,
            validation=split.validation,
            locked_oos=split.locked_oos,
            frozen_at_utc=when(10),
            purge_window_seconds=2,
        )
        child_plan = make_plan(
            child_split,
            plan_id="synthetic-child-plan",
            created_at=when(10),
            frozen_at=when(11),
        ).model_copy(
            update={
                "hypothesis_id": child.hypothesis_id,
                "multiplicity_root_hypothesis_id": child.multiplicity_root_hypothesis_id,
                "trial_family_id": "synthetic-child-trial-family",
                "multiple_testing_family_id": "synthetic-child-multiplicity-family",
                "dataset_spec_id": child_spec.dataset_spec_id,
            }
        )
        governance.register_hypothesis(child)
        governance.register_dataset_spec(child_spec)
        governance.materialize_dataset(child_dataset)
        governance.freeze_split(child_split)
        governance.freeze_plan(child_plan)
        with self.assertRaisesRegex(LedgerIntegrityError, "revealed OOS segment"):
            governance.lock_oos(
                hypothesis_id=child.hypothesis_id,
                plan_id=child_plan.plan_id,
                plan_version=1,
                dataset_id=child_dataset.dataset_id,
                split_plan_id=child_split.split_plan_id,
                code_commit=first_lock.code_commit,
                config_hash=child_plan.config_hash_expectation,
                locked_at_utc=when(12),
            )

    def test_canonical_market_aliases_share_scope_and_unknown_values_reject(self) -> None:
        spec = make_spec()
        expected = spec.canonical_market_product_scope_id
        for venue in ("DERIBIT", "Deribit", "deribit"):
            for product in (
                "BTC Linear USDC Options",
                "BTC_LINEAR_USDC_OPTIONS",
                "BTC_USDC",
                "BTC-USDC-OPTIONS",
                "BTC Options Linear USDC",
            ):
                with self.subTest(venue=venue, product=product):
                    payload = spec.model_dump(mode="python")
                    payload.update(venue=venue, product_scope=product)
                    variant = type(spec)(**payload)
                    self.assertEqual(variant.canonical_market_product_scope_id, expected)
        for field, invalid in (
            ("venue", " Deribit "),
            ("product_scope", " BTC_USDC "),
            ("venue", "caller-invented-venue"),
            ("product_scope", "BTC quarterly futures"),
        ):
            with self.subTest(field=field, invalid=invalid):
                payload = spec.model_dump(mode="python")
                payload[field] = invalid
                with self.assertRaises(ValidationError):
                    type(spec)(**payload)

    def test_oos_aliases_and_partial_overlap_cannot_relock_revealed_interval(self) -> None:
        cases = (
            ("DERIBIT", "BTC_USDC", None, None, None),
            (
                "deribit",
                "BTC-USDC-OPTIONS",
                TimeRange(
                    start_utc=datetime(2020, 1, 5, 12, tzinfo=UTC),
                    end_utc=datetime(2020, 1, 6, 12, tzinfo=UTC),
                ),
                None,
                None,
            ),
            ("Deribit", "BTC Options Linear USDC", None, None, None),
            (
                "DERIBIT",
                "BTC_USDC",
                None,
                "expiry=7,strike=ATM",
                "strike=ATM,expiry=7",
            ),
        )
        for index, (venue, product, overlap, original_selector, changed_selector) in enumerate(
            cases
        ):
            with self.subTest(index=index, venue=venue, product=product):
                initial_spec = make_spec()
                if original_selector is not None:
                    initial_spec = type(initial_spec)(
                        **{
                            **initial_spec.model_dump(mode="python"),
                            "instrument_selection_rule": original_selector,
                        }
                    )
                governance, ledger, hypothesis, spec, dataset, split, plan = self._seed(
                    ledger_path=self.temp_path / f"canonical-oos-{index}.jsonl",
                    spec=initial_spec,
                )
                source = make_trial(f"canonical-oos-source-{index}", 1, plan=plan)
                lock = governance.lock_oos(
                    hypothesis_id=hypothesis.hypothesis_id,
                    plan_id=plan.plan_id,
                    plan_version=1,
                    dataset_id=dataset.dataset_id,
                    split_plan_id=split.split_plan_id,
                    code_commit=source.code_commit,
                    config_hash=plan.config_hash_expectation,
                    locked_at_utc=when(5),
                )
                governance.record_oos_access(
                    OOSAccess(
                        access_id=f"canonical-oos-reveal-{index}",
                        lock_id=lock.lock_id,
                        accessed_at_utc=when(6),
                        actor_type=ActorType.HUMAN,
                        purpose="SYNTHETIC_CANONICAL_SCOPE_TEST",
                        code_commit=source.code_commit,
                        config_hash=plan.config_hash_expectation,
                        result_evidence_ref=f"CANONICAL_SCOPE_REVEAL_{index}",
                        metrics_revealed=True,
                    )
                )
                renamed_spec_data = spec.model_dump(mode="python")
                renamed_spec_data.update(
                    dataset_spec_id=f"canonical-oos-spec-{index}",
                    venue=venue,
                    product_scope=product,
                    instrument_selection_rule=changed_selector
                    or f"new-selection-expression-{index}",
                    created_at_utc=when(7),
                )
                renamed_spec = type(spec)(**renamed_spec_data)
                renamed_dataset = make_materialized_dataset(
                    dataset_spec_id=renamed_spec.dataset_spec_id,
                    schema_version=f"canonical-oos-schema-{index}",
                    source_artifact_ids=(f"new-source-{index}-a", f"new-source-{index}-b"),
                    artifact_hashes=(f"{index + 1:x}" * 64, f"{index + 2:x}" * 64),
                    time_range=dataset.time_range,
                    partition_ids=(f"canonical-oos-partition-{index}",),
                    normalization_version=renamed_spec.normalization_version_intent,
                    transformation_version=f"canonical-oos-transform-{index}",
                    created_at_utc=when(7),
                )
                locked_range = overlap or split.locked_oos
                new_split = make_split_plan(
                    development=split.development,
                    validation=split.validation,
                    locked_oos=locked_range,
                    frozen_at_utc=when(7),
                    purge_window_seconds=index + 1,
                )
                governance.register_dataset_spec(renamed_spec)
                governance.materialize_dataset(renamed_dataset)
                governance.freeze_split(new_split)
                new_plan = make_plan(
                    new_split,
                    plan_id=f"canonical-oos-plan-{index}",
                    version=2,
                    created_at=when(7),
                    frozen_at=when(8),
                ).model_copy(update={"dataset_spec_id": renamed_spec.dataset_spec_id})
                governance.freeze_plan(new_plan)
                self.assertEqual(
                    renamed_spec.canonical_market_product_scope_id,
                    spec.canonical_market_product_scope_id,
                )
                with self.assertRaisesRegex(LedgerIntegrityError, "revealed OOS segment"):
                    governance.lock_oos(
                        hypothesis_id=hypothesis.hypothesis_id,
                        plan_id=new_plan.plan_id,
                        plan_version=2,
                        dataset_id=renamed_dataset.dataset_id,
                        split_plan_id=new_split.split_plan_id,
                        code_commit=source.code_commit,
                        config_hash=new_plan.config_hash_expectation,
                        locked_at_utc=when(9),
                    )

    def test_disjoint_later_oos_period_remains_usable_after_prior_reveal(self) -> None:
        governance, ledger, hypothesis, spec, dataset, split, plan = self._seed()
        source = make_trial("disjoint-oos-source", 1, plan=plan, split=split)
        revealed_lock = governance.lock_oos(
            hypothesis_id=hypothesis.hypothesis_id,
            plan_id=plan.plan_id,
            plan_version=1,
            dataset_id=dataset.dataset_id,
            split_plan_id=split.split_plan_id,
            code_commit=source.code_commit,
            config_hash=plan.config_hash_expectation,
            locked_at_utc=when(5),
        )
        governance.record_oos_access(
            OOSAccess(
                access_id="disjoint-oos-prior-reveal",
                lock_id=revealed_lock.lock_id,
                accessed_at_utc=when(6),
                actor_type=ActorType.HUMAN,
                purpose="SYNTHETIC_DISJOINT_OOS_TEST",
                code_commit=source.code_commit,
                config_hash=plan.config_hash_expectation,
                result_evidence_ref="SYNTHETIC_DISJOINT_OOS_REVEAL",
                metrics_revealed=True,
            )
        )

        extended_dataset = make_materialized_dataset(
            dataset_spec_id=spec.dataset_spec_id,
            schema_version="synthetic-disjoint-oos-schema",
            source_artifact_ids=("disjoint-source-a", "disjoint-source-b"),
            artifact_hashes=("c" * 64, "d" * 64),
            time_range=TimeRange(
                start_utc=datetime(2020, 1, 1, tzinfo=UTC),
                end_utc=datetime(2020, 1, 20, tzinfo=UTC),
            ),
            partition_ids=("synthetic-disjoint-oos-partition",),
            normalization_version=spec.normalization_version_intent,
            transformation_version="synthetic-disjoint-oos-transform",
            created_at_utc=when(7),
        )
        later_oos = TimeRange(
            start_utc=datetime(2020, 1, 15, tzinfo=UTC),
            end_utc=datetime(2020, 1, 16, tzinfo=UTC),
        )
        later_split = make_split_plan(
            development=split.development,
            validation=split.validation,
            locked_oos=later_oos,
            frozen_at_utc=when(8),
        )
        governance.materialize_dataset(extended_dataset)
        governance.freeze_split(later_split)
        later_plan = make_plan(
            later_split,
            plan_id="synthetic-disjoint-oos-plan-v2",
            version=2,
            created_at=when(8),
            frozen_at=when(9),
        )
        governance.freeze_plan(later_plan)
        later_lock = governance.lock_oos(
            hypothesis_id=hypothesis.hypothesis_id,
            plan_id=later_plan.plan_id,
            plan_version=2,
            dataset_id=extended_dataset.dataset_id,
            split_plan_id=later_split.split_plan_id,
            code_commit=source.code_commit,
            config_hash=later_plan.config_hash_expectation,
            locked_at_utc=when(10),
        )

        state = ledger.replay()
        self.assertTrue(state.is_lock_revealed(revealed_lock.lock_id))
        self.assertFalse(state.is_lock_revealed(later_lock.lock_id))
        self.assertFalse(state.has_oos_contamination(later_lock.lock_id))

    def test_source_lineage_fingerprint_uses_verified_content_hashes_not_ids(self) -> None:
        source_bytes = b"synthetic source bytes with stable content"
        source_hash = hashlib.sha256(source_bytes).hexdigest()
        dataset = make_materialized_dataset(
            dataset_spec_id="synthetic-btc-options-spec",
            schema_version="source-lineage-schema",
            source_artifact_ids=("caller-selected-source-id", "unverified-source-id"),
            artifact_hashes=(source_hash, "c" * 64),
            time_range=make_dataset().time_range,
            partition_ids=("source-lineage-partition",),
            normalization_version="normalizer-synthetic-v1",
            transformation_version="source-lineage-transform",
            created_at_utc=when(2),
        )
        governance, ledger, _, _, _, split, plan = self._seed(dataset=dataset)
        code_commit = make_trial("source-lineage-source", 1, plan=plan).code_commit
        for evidence_id, relative in (
            ("original-source-id", Path("sources/original.bin")),
            ("copied-renamed-source-id", Path("copies/renamed.bin")),
        ):
            target = ledger.artifact_root / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(source_bytes)
            governance.register_evidence_artifact(
                EvidenceArtifact(
                    evidence_id=evidence_id,
                    artifact_type=EvidenceArtifactType.SOURCE_RAW_DATA,
                    artifact_uri=relative.as_posix(),
                    content_hash=source_hash,
                    created_at_utc=when(5 if evidence_id == "original-source-id" else 6),
                    code_commit=code_commit,
                    config_hash=plan.config_hash_expectation,
                    dataset_id=dataset.dataset_id,
                    split_plan_id=split.split_plan_id,
                    plan_id=plan.plan_id,
                    synthetic=True,
                )
            )
        state = ledger.replay()
        self.assertEqual(state.verified_source_lineage(dataset), frozenset({source_hash}))
        self.assertNotIn("c" * 64, state.verified_source_artifact_hashes)
        reordered = make_materialized_dataset(
            dataset_spec_id=dataset.dataset_spec_id,
            schema_version="copied-source-lineage-schema",
            source_artifact_ids=("unrelated-new-id", "new-copy-id"),
            artifact_hashes=("c" * 64, source_hash),
            time_range=dataset.time_range,
            partition_ids=("copied-source-lineage-partition",),
            normalization_version=dataset.normalization_version,
            transformation_version="copied-source-lineage-transform",
            created_at_utc=when(7),
        )
        self.assertEqual(
            state.source_lineage_fingerprint(dataset),
            state.source_lineage_fingerprint(reordered),
        )

    def test_dataset_containment_blocks_outside_and_partial_ranges_at_trial_and_lock(self) -> None:
        cases = (
            make_split_plan(
                development=data_range(11, 12),
                validation=data_range(12, 13),
                locked_oos=data_range(13, 14),
                frozen_at_utc=when(3),
            ),
            make_split_plan(
                development=data_range(1, 4),
                validation=data_range(4, 5),
                locked_oos=data_range(9, 11),
                frozen_at_utc=when(3),
            ),
        )
        for index, split in enumerate(cases):
            with self.subTest(split=index):
                path = self.temp_path / f"containment-{index}" / "ledger.jsonl"
                plan = make_plan(split)
                governance, _, hypothesis, _, dataset, _, _ = self._seed(
                    ledger_path=path, split=split, plan=plan
                )
                trial = make_trial(
                    f"outside-range-{index}", 1, plan=plan, dataset=dataset, split=split
                )
                with self.assertRaisesRegex(LedgerIntegrityError, "contained"):
                    governance.start_trial(trial)
                with self.assertRaisesRegex(LedgerIntegrityError, "dataset/split"):
                    governance.lock_oos(
                        hypothesis_id=hypothesis.hypothesis_id,
                        plan_id=plan.plan_id,
                        plan_version=1,
                        dataset_id=dataset.dataset_id,
                        split_plan_id=split.split_plan_id,
                        code_commit=trial.code_commit,
                        config_hash=plan.config_hash_expectation,
                        locked_at_utc=when(5),
                    )

    def test_not_applicable_cannot_waive_cost_stress_or_tunable_parameter_stability(self) -> None:
        with self.assertRaisesRegex(ValidationError, "NOT_APPLICABLE is permitted only"):
            make_plan(
                stages=(
                    ResearchStage.DEVELOPMENT,
                    ResearchStage.PARAMETER_STABILITY,
                    ResearchStage.LOCKED_OOS,
                ),
                not_applicable_stage_policies=(
                    StageNotApplicable(
                        stage=ResearchStage.TRANSACTION_COST_STRESS,
                        policy_id="SYNTHETIC_COST_SKIP",
                        rationale="invalid economics waiver",
                    ),
                ),
            )
        split = make_split()
        plan = make_plan(
            split,
            stages=(
                ResearchStage.DEVELOPMENT,
                ResearchStage.TRANSACTION_COST_STRESS,
                ResearchStage.LOCKED_OOS,
            ),
            not_applicable_stage_policies=(
                StageNotApplicable(
                    stage=ResearchStage.WALK_FORWARD_VALIDATION,
                    policy_id="SYNTHETIC_NO_FOLDS",
                    rationale="no walk-forward folds registered",
                ),
                StageNotApplicable(
                    stage=ResearchStage.PARAMETER_STABILITY,
                    policy_id="SYNTHETIC_STABILITY_SKIP",
                    rationale="invalid while threshold is tunable",
                ),
            ),
        )
        with self.assertRaisesRegex(LedgerIntegrityError, "tunable parameter"):
            self._seed(plan=plan)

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

    def test_global_clean_tree_requirement_overrides_plan_false(self) -> None:
        weak_plan = make_plan().model_copy(update={"require_clean_tree_for_promotion": False})
        governance, ledger, _, _, dataset, split, plan = self._seed(plan=weak_plan)
        trial = make_trial(
            "global-clean-policy",
            1,
            plan=plan,
            dataset=dataset,
            split=split,
            dirty=True,
        )
        governance.start_trial(trial)
        governance.complete_trial(make_result(trial.trial_id, at=when(6)))
        decision = evaluate_promotion(
            ledger.replay(),
            trial_id=trial.trial_id,
            requested_stage=ResearchStage.DEVELOPMENT,
            evaluated_at_utc=when(7),
        )
        self.assertIn("DIRTY_OR_NONREPRODUCIBLE", {item.code.value for item in decision.blockers})
        self.assertFalse(decision.eligible_for_next_research_gate)

    def test_missing_baseline_registry_is_an_explicit_promotion_blocker(self) -> None:
        ledger = TrialLedger(self.ledger_path)
        governance = ResearchGovernance(ledger, baseline_registry=None)
        decision = governance.evaluate_promotion(
            trial_id="missing-trial",
            requested_stage=ResearchStage.DEVELOPMENT,
            evaluated_at_utc=when(2),
        )
        self.assertIn(
            "BASELINE_REGISTRY_UNAVAILABLE", {item.code.value for item in decision.blockers}
        )
        self.assertFalse(decision.eligible_for_next_research_gate)

    def test_unregistered_trial_result_evidence_is_rejected_at_append(self) -> None:
        governance, ledger, _, _, dataset, split, plan = self._seed()
        governance.start_trial(
            make_trial("opaque-result", 1, plan=plan, dataset=dataset, split=split)
        )
        with self.assertRaisesRegex(LedgerIntegrityError, "unregistered evidence"):
            ledger.append(
                EventType.TRIAL_COMPLETED,
                make_result("opaque-result", at=when(6)),
                occurred_at_utc=when(6),
            )
        self.assertNotIn("opaque-result", ledger.replay().trial_results)

    def test_evidence_artifact_hash_and_lineage_are_verified(self) -> None:
        governance, ledger, _, _, dataset, split, plan = self._seed()
        trial = make_trial("wrong-evidence-lineage", 1, plan=plan, dataset=dataset, split=split)
        governance.start_trial(trial)
        evidence_path = ledger.artifact_root / "wrong-lineage.txt"
        evidence_bytes = b"SYNTHETIC_TEST_ONLY wrong lineage evidence\n"
        evidence_path.write_bytes(evidence_bytes)
        evidence_id = f"wrong-evidence:{trial.trial_id}"
        governance.register_evidence_artifact(
            EvidenceArtifact(
                evidence_id=evidence_id,
                artifact_type=EvidenceArtifactType.TRIAL_RESULT,
                artifact_uri="wrong-lineage.txt",
                content_hash=hashlib.sha256(evidence_bytes).hexdigest(),
                created_at_utc=when(6),
                producer_trial_id=trial.trial_id,
                code_commit=trial.code_commit,
                config_hash="b" * 64,
                dataset_id=trial.dataset_id,
                split_plan_id=trial.split_plan_id,
                plan_id=trial.plan_id,
                synthetic=True,
                notes="SYNTHETIC_TEST_ONLY",
            )
        )
        result = make_result(trial.trial_id, at=when(7)).model_copy(
            update={"evidence_refs": ("wrong-evidence",)}
        )
        with self.assertRaisesRegex(LedgerIntegrityError, "lineage mismatch"):
            governance.complete_trial(result)
        evidence_path.write_bytes(b"changed after registration\n")
        with self.assertRaisesRegex(LedgerIntegrityError, "content hash mismatch"):
            ledger.verify()

    def test_nonexistent_commit_and_fabricated_config_cannot_reach_promotion(self) -> None:
        governance, ledger, _, _, dataset, split, plan = self._seed()
        trial = make_trial("fake-commit", 1, plan=plan, dataset=dataset, split=split).model_copy(
            update={"code_commit": "0" * 40}
        )
        governance.start_trial(trial)
        governance.complete_trial(make_result(trial.trial_id, at=when(6)))
        decision = evaluate_promotion(
            ledger.replay(),
            trial_id=trial.trial_id,
            requested_stage=ResearchStage.DEVELOPMENT,
            evaluated_at_utc=when(7),
        )
        self.assertIn("CODE_COMMIT_UNVERIFIED", {item.code.value for item in decision.blockers})
        invalid_config_trial = make_trial(
            "fake-config", 2, plan=plan, dataset=dataset, split=split, at=when(8)
        ).model_copy(update={"config_hash": "f" * 64})
        with self.assertRaisesRegex(LedgerIntegrityError, "config hash"):
            governance.start_trial(invalid_config_trial)
        self.assertNotIn("fake-config", ledger.replay().trial_starts)

    def test_child_hypothesis_cannot_choose_a_new_multiplicity_root(self) -> None:
        governance, ledger, parent, _, _, _, _ = self._seed()
        child = make_hypothesis(when(7)).model_copy(
            update={
                "hypothesis_id": "synthetic-child-reset-attempt",
                "parent_hypothesis_id": parent.hypothesis_id,
                "multiplicity_root_hypothesis_id": "synthetic-child-reset-attempt",
            }
        )
        with self.assertRaisesRegex(LedgerIntegrityError, "cannot reset its multiplicity root"):
            governance.register_hypothesis(child)
        self.assertNotIn(child.hypothesis_id, ledger.replay().hypotheses)

    def test_paper_only_plan_cannot_skip_mandatory_stage_predecessors(self) -> None:
        paper_plan = make_plan(
            stages=(ResearchStage.PAPER_ELIGIBILITY_REVIEW,),
            not_applicable_stage_policies=(),
        )
        governance, ledger, _, _, dataset, split, plan = self._seed(plan=paper_plan)
        trial = make_trial(
            "paper-only-attempt",
            1,
            plan=plan,
            dataset=dataset,
            split=split,
            stage=ResearchStage.PAPER_ELIGIBILITY_REVIEW,
        )
        governance.start_trial(trial)
        governance.complete_trial(make_result(trial.trial_id, at=when(6)))
        decision = evaluate_promotion(
            ledger.replay(),
            trial_id=trial.trial_id,
            requested_stage=ResearchStage.PAPER_ELIGIBILITY_REVIEW,
            evaluated_at_utc=when(7),
        )
        self.assertIn("MISSING_VALIDATION_STAGE", {item.code.value for item in decision.blockers})
        self.assertFalse(decision.eligible_for_next_research_gate)

    def test_direct_eligible_promotion_event_is_recomputed_and_rejected(self) -> None:
        _, ledger, _, _, _, _, _ = self._seed()
        forged = PromotionDecision(
            decision_id="forged-eligible-promotion",
            trial_id="nonexistent-trial",
            evaluated_at_utc=when(5),
            requested_stage=ResearchStage.DEVELOPMENT,
            eligible_for_next_research_gate=True,
            blockers=(),
        )
        with self.assertRaisesRegex(LedgerIntegrityError, "deterministic recomputation"):
            ledger.append(EventType.PROMOTION_EVALUATED, forged, occurred_at_utc=when(5))
        self.assertNotIn("forged-eligible-promotion", ledger.replay().promotions)

    def test_valid_synthetic_lifecycle_is_eligible_only_for_next_research_gate(self) -> None:
        governance, ledger, hypothesis, _, dataset, split, plan = self._seed()
        governance.start_trial(
            make_trial("dev-negative", 1, plan=plan, dataset=dataset, split=split)
        )
        governance.complete_trial(
            make_result("dev-negative", at=when(6), metric="-0.1", decision=TrialDecision.REJECT)
        )
        governance.start_trial(
            make_trial("dev-pass", 2, plan=plan, dataset=dataset, split=split, at=when(7))
        )
        governance.complete_trial(make_result("dev-pass", at=when(8)))
        governance.start_trial(
            make_trial(
                "cost-stress-pass",
                3,
                plan=plan,
                dataset=dataset,
                split=split,
                at=when(9),
                stage=ResearchStage.TRANSACTION_COST_STRESS,
            )
        )
        governance.complete_trial(make_result("cost-stress-pass", at=when(10)))
        governance.start_trial(
            make_trial(
                "parameter-stability-pass",
                4,
                plan=plan,
                dataset=dataset,
                split=split,
                at=when(11),
                stage=ResearchStage.PARAMETER_STABILITY,
            )
        )
        governance.complete_trial(make_result("parameter-stability-pass", at=when(12)))
        oos_trial = make_trial(
            "oos-pass",
            5,
            plan=plan,
            dataset=dataset,
            split=split,
            at=when(14),
            stage=ResearchStage.LOCKED_OOS,
            actor=ActorType.AI,
        )
        lock = governance.lock_oos(
            hypothesis_id=hypothesis.hypothesis_id,
            plan_id=plan.plan_id,
            plan_version=1,
            dataset_id=dataset.dataset_id,
            split_plan_id=split.split_plan_id,
            code_commit=oos_trial.code_commit,
            config_hash=plan.config_hash_expectation,
            locked_at_utc=when(13),
        )
        governance.start_trial(oos_trial)
        governance.record_oos_access(
            OOSAccess(
                access_id="synthetic-access",
                lock_id=lock.lock_id,
                accessed_at_utc=when(15),
                actor_type=ActorType.HUMAN_AI_COLLABORATIVE,
                purpose="SYNTHETIC_GOVERNANCE_DEMONSTRATION",
                code_commit=oos_trial.code_commit,
                config_hash=plan.config_hash_expectation,
                result_evidence_ref="SYNTHETIC_OOS_RESULT_FIXTURE",
                metrics_revealed=True,
            )
        )
        governance.complete_trial(make_result("oos-pass", at=when(16)))
        decision = governance.evaluate_promotion(
            trial_id="oos-pass",
            requested_stage=ResearchStage.LOCKED_OOS,
            evaluated_at_utc=when(17),
        )
        self.assertTrue(
            decision.eligible_for_next_research_gate,
            [item.detail for item in decision.blockers],
        )
        self.assertEqual(decision.evidence_tier_claimed, "E1")
        self.assertFalse(any(reason.code.value == "INVALID_LEDGER" for reason in decision.blockers))
        self.assertEqual(ledger.replay().promotions[decision.decision_id], decision)

    def test_synthetic_artifact_cannot_be_registered_with_real_label(self) -> None:
        witness_path = self.temp_path / "synthetic-witness-receipts.json"
        witness = FileBackedSyntheticTestWitness(witness_path)
        governance, ledger, _, _, dataset, split, plan = self._seed(anchor_provider=witness)
        trial = make_trial(
            "synthetic-witness-real-artifact", 1, plan=plan, dataset=dataset, split=split
        )
        governance.start_trial(trial)
        evidence_bytes = b"fixture marked real for policy rejection test\n"
        evidence_path = ledger.artifact_root / "misclassified-real.txt"
        evidence_path.write_bytes(evidence_bytes)
        evidence_id = f"real-marked-artifact:{trial.trial_id}"
        with self.assertRaisesRegex(LedgerIntegrityError, "derived synthetic-test provenance"):
            governance.register_evidence_artifact(
                EvidenceArtifact(
                    evidence_id=evidence_id,
                    artifact_type=EvidenceArtifactType.TRIAL_RESULT,
                    artifact_uri="misclassified-real.txt",
                    content_hash=hashlib.sha256(evidence_bytes).hexdigest(),
                    created_at_utc=when(6),
                    producer_trial_id=trial.trial_id,
                    code_commit=trial.code_commit,
                    config_hash=trial.config_hash,
                    dataset_id=trial.dataset_id,
                    split_plan_id=trial.split_plan_id,
                    plan_id=trial.plan_id,
                    synthetic=False,
                    notes="intentionally misclassified synthetic fixture",
                )
            )

    def test_synthetic_provenance_is_derived_and_real_context_stays_unverified(self) -> None:
        governance, ledger, _, _, dataset, split, plan = self._seed()
        trial = make_trial("derived-provenance-trial", 1, plan=plan, dataset=dataset, split=split)
        governance.start_trial(trial)
        content = b"same synthetic bytes copied and relabeled"
        digest = hashlib.sha256(content).hexdigest()
        for evidence_id, relative in (
            ("synthetic-evidence-original", "provenance/original.bin"),
            ("synthetic-evidence-copy", "copied/renamed.bin"),
        ):
            target = ledger.artifact_root / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(content)
            governance.register_evidence_artifact(
                EvidenceArtifact(
                    evidence_id=evidence_id,
                    artifact_type=EvidenceArtifactType.TRIAL_RESULT,
                    artifact_uri=relative,
                    content_hash=digest,
                    created_at_utc=when(6 if evidence_id.endswith("original") else 7),
                    producer_trial_id=trial.trial_id,
                    code_commit=trial.code_commit,
                    config_hash=trial.config_hash,
                    dataset_id=trial.dataset_id,
                    split_plan_id=trial.split_plan_id,
                    plan_id=trial.plan_id,
                    synthetic=True,
                )
            )
        state = ledger.replay()
        self.assertEqual(
            state.dataset_provenance[dataset.dataset_id], EvidenceProvenance.SYNTHETIC_TEST
        )
        self.assertEqual(state.trial_provenance[trial.trial_id], EvidenceProvenance.SYNTHETIC_TEST)
        self.assertEqual(
            state.evidence_provenance["synthetic-evidence-original"],
            EvidenceProvenance.SYNTHETIC_TEST,
        )
        self.assertEqual(
            state.provenance_by_content_hash[digest], EvidenceProvenance.SYNTHETIC_TEST
        )
        self.assertEqual(
            state.evidence_provenance["synthetic-evidence-copy"],
            EvidenceProvenance.SYNTHETIC_TEST,
        )

        production_path = self.temp_path / "production-ledger.jsonl"
        production_root = self.temp_path / "production-artifacts"
        production = TrialLedger(production_path, artifact_root=production_root)
        production_governance = ResearchGovernance(production)
        production_root.mkdir(parents=True, exist_ok=True)
        (production_root / "real-claim.bin").write_bytes(content)
        production_governance.register_evidence_artifact(
            EvidenceArtifact(
                evidence_id="unverified-real-claim",
                artifact_type=EvidenceArtifactType.SOURCE_RAW_DATA,
                artifact_uri="real-claim.bin",
                content_hash=digest,
                created_at_utc=when(5),
                code_commit=trial.code_commit,
                config_hash=plan.config_hash_expectation,
                dataset_id=dataset.dataset_id,
                split_plan_id=split.split_plan_id,
                plan_id=plan.plan_id,
                synthetic=False,
            )
        )
        production_state = production.replay()
        self.assertEqual(production.execution_trust_domain, ExecutionTrustDomain.PRODUCTION)
        self.assertEqual(production.anchor_trust_domain, AnchorTrustDomain.NONE)
        self.assertEqual(
            production_state.evidence_provenance["unverified-real-claim"],
            EvidenceProvenance.UNKNOWN_UNVERIFIED,
        )

    def test_ordinary_construction_cannot_inject_anchor_or_git_root(self) -> None:
        witness = SyntheticTestWitness()
        with self.assertRaises(TypeError):
            TrialLedger(self.ledger_path, anchor_provider=witness)  # type: ignore[call-arg]
        with self.assertRaises(TypeError):
            TrialLedger(self.ledger_path, repo_root=self.temp_path)  # type: ignore[call-arg]
        with self.assertRaises(TypeError):
            ResearchGovernance(TrialLedger(self.ledger_path), anchor_provider=witness)  # type: ignore[call-arg]
        self.assertIsNone(
            trusted_provider_for_config(load_research_config().external_anchor_provider)
        )
        with self.assertRaisesRegex(ValueError, "not in the trusted registry"):
            trusted_provider_for_config("OFFICIAL_LOOKING_PROVIDER")
        with self.assertRaises(TypeError):
            evaluate_promotion(
                TrialLedger(self.ledger_path).replay(),
                trial_id="injected-authority",
                requested_stage=ResearchStage.DEVELOPMENT,
                evaluated_at_utc=when(2),
                external_anchor_verified=True,  # type: ignore[call-arg]
            )

        identity = ProjectRepositoryIdentity.discover_ov1()
        inner = subprocess.run(
            ["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True, check=True
        ).stdout.strip()
        _, outer = self._create_synthetic_git_repository("outer-git")
        self.assertTrue(identity.is_canonical_ov1)
        self.assertTrue(git_commit_exists(inner, identity))
        self.assertFalse(git_commit_exists(outer, identity))
        self.assertFalse(git_commit_exists(inner[:12], identity))
        self.assertFalse(git_commit_exists("f" * 40, identity))

        unrelated, foreign = self._create_synthetic_git_repository("unrelated-git")
        test_identity = ProjectRepositoryIdentity.for_synthetic_test(unrelated)
        self.assertFalse(test_identity.is_canonical_ov1)
        self.assertTrue(git_commit_exists(foreign, test_identity))
        self.assertFalse(git_commit_exists(foreign, identity))

        provider = SyntheticTestWitness()
        provider._provider_id = "PRODUCTION_TRUSTED"
        synthetic_ledger = TrialLedger.for_synthetic_test(
            self.temp_path / "foreign-synthetic-ledger.jsonl",
            synthetic_repository_root=unrelated,
            anchor_provider=provider,
        )
        synthetic_state = synthetic_ledger.replay()
        synthetic_anchor = synthetic_ledger.request_external_anchor(synthetic_state, when(2))
        self.assertEqual(
            synthetic_ledger.execution_trust_domain, ExecutionTrustDomain.SYNTHETIC_TEST_ONLY
        )
        self.assertEqual(
            synthetic_ledger.anchor_trust_domain, AnchorTrustDomain.SYNTHETIC_TEST_ONLY
        )
        self.assertEqual(synthetic_ledger.repository_identity.project_id, "SYNTHETIC_TEST_ONLY")
        self.assertFalse(synthetic_ledger.repository_identity.is_canonical_ov1)
        self.assertTrue(git_commit_exists(foreign, synthetic_ledger.repository_identity))
        self.assertFalse(git_commit_exists(outer, synthetic_ledger.repository_identity))
        self.assertFalse(git_commit_exists(foreign, identity))
        self.assertIsNotNone(synthetic_anchor)
        assert synthetic_anchor is not None
        self.assertEqual(synthetic_anchor.provider_id, "PRODUCTION_TRUSTED")
        self.assertTrue(
            synthetic_ledger.verify_external_anchor(
                synthetic_anchor, synthetic_state, require_current=True
            )
        )
        with self.assertRaisesRegex(RuntimeError, "cannot be reinitialized"):
            TrialLedger.__init__(
                synthetic_ledger, self.temp_path / "replacement-production-ledger.jsonl"
            )

    def test_removed_initializer_rejects_audit_003_trust_injection(self) -> None:
        provider = SyntheticTestWitness()
        outer_root, outer_commit = self._create_synthetic_git_repository("outer-git")
        outer_identity = ProjectRepositoryIdentity.for_synthetic_test(outer_root)
        production = TrialLedger(self.temp_path / "production-no-injection.jsonl")

        with self.assertRaises(AttributeError):
            production._initialize(  # type: ignore[attr-defined]
                production.path,
                ledger_id="audit-003-direct-initializer-repro",
                artifact_root=outer_root,
                repository_identity=outer_identity,
                execution_trust_domain=ExecutionTrustDomain.PRODUCTION,
                anchor_provider=provider,
            )

        self.assertEqual(production.execution_trust_domain, ExecutionTrustDomain.PRODUCTION)
        self.assertEqual(production.anchor_trust_domain, AnchorTrustDomain.NONE)
        self.assertTrue(production.repository_identity.is_canonical_ov1)
        self.assertFalse(git_commit_exists(outer_commit, production.repository_identity))
        self.assertIsNone(production.request_external_anchor(production.replay(), when(2)))
        with self.assertRaisesRegex(RuntimeError, "cannot be reinitialized"):
            TrialLedger.__init__(production, self.ledger_path)

    def test_synthetic_anchor_currentness_and_strict_witness_json(self) -> None:
        witness_path = self.temp_path / "witness.json"
        witness = FileBackedSyntheticTestWitness(witness_path)
        governance, ledger, hypothesis, *_ = self._seed(anchor_provider=witness)
        first_state = ledger.replay()
        first = ledger.request_external_anchor(first_state, when(5))
        self.assertIsNotNone(first)
        assert first is not None
        child = make_hypothesis(when(6)).model_copy(
            update={
                "hypothesis_id": "anchor-currentness-child",
                "parent_hypothesis_id": hypothesis.hypothesis_id,
                "multiplicity_root_hypothesis_id": hypothesis.multiplicity_root_hypothesis_id,
            }
        )
        governance.register_hypothesis(child)
        next_state = ledger.replay()
        second = ledger.request_external_anchor(next_state, when(7))
        self.assertIsNotNone(second)
        self.assertTrue(ledger.verify_external_anchor(first, first_state))
        self.assertFalse(ledger.verify_external_anchor(first, first_state, require_current=True))
        self.assertIsNotNone(second)
        self.assertIsNone(
            witness.anchor(
                ledger_id=ledger.ledger_id,
                sequence=first.sequence,
                head_hash=first.head_hash,
                anchored_at_utc=when(8),
            )
        )
        self.assertIsNone(
            witness.anchor(
                ledger_id=ledger.ledger_id,
                sequence=second.sequence,
                head_hash="0" * 64,
                anchored_at_utc=when(8),
            )
        )
        wrong_provider = first.model_copy(update={"provider_id": "unknown-provider"})
        self.assertFalse(ledger.verify_external_anchor(wrong_provider, first_state))
        wrong_witness = first.model_copy(update={"witness_id": "different-witness"})
        self.assertFalse(ledger.verify_external_anchor(wrong_witness, first_state))
        wrong_ledger = first.model_copy(update={"ledger_id": "another-ledger"})
        self.assertFalse(ledger.verify_external_anchor(wrong_ledger, first_state))

        witness_path.write_text(
            '[{"ledger_id":"outer","payload":{"sequence":1,"sequence":2}}]\n',
            encoding="utf-8",
        )
        with self.assertRaisesRegex(ValueError, "duplicate JSON object key"):
            witness._read()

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
        governance, ledger, _, _, dataset, split, plan = self._seed()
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

    def test_duplicate_json_keys_are_rejected_at_top_payload_and_nested_levels(self) -> None:
        for target in ("top", "payload", "nested"):
            with self.subTest(target=target):
                path = self.temp_path / f"duplicate-{target}" / "ledger.jsonl"
                _, ledger, _, _, _, _, _ = self._seed(ledger_path=path)
                lines = path.read_text(encoding="utf-8").splitlines()
                if target == "top":
                    index = 0
                    lines[index] = lines[index].replace(
                        '"sequence":', '"sequence":1,"sequence":', 1
                    )
                elif target == "payload":
                    index = next(
                        i for i, line in enumerate(lines) if '"HYPOTHESIS_REGISTERED"' in line
                    )
                    lines[index] = lines[index].replace(
                        '"hypothesis_id":', '"hypothesis_id":"duplicate","hypothesis_id":', 1
                    )
                else:
                    index = next(i for i, line in enumerate(lines) if '"PLAN_FROZEN"' in line)
                    lines[index] = lines[index].replace('"name":', '"name":"duplicate","name":', 1)
                path.write_text("\n".join(lines) + "\n", encoding="utf-8")
                with self.assertRaisesRegex(LedgerIntegrityError, "duplicate JSON object key"):
                    ledger.verify()

    def test_empty_ledger_status_does_not_imply_research_or_promotion_trust(self) -> None:
        ledger = TrialLedger(self.ledger_path)
        verification = ledger.verify()
        self.assertEqual(verification["verification_status"], "NO_LEDGER_HISTORY_TO_VERIFY")
        self.assertEqual(verification["trust_level"], "ROLLBACK_PROTECTION_UNAVAILABLE")
        decision = ResearchGovernance(ledger).evaluate_promotion(
            trial_id="no-history-trial",
            requested_stage=ResearchStage.DEVELOPMENT,
            evaluated_at_utc=when(2),
        )
        self.assertFalse(decision.eligible_for_next_research_gate)

    def test_cli_marks_empty_ledger_as_unverified_history_without_trust(self) -> None:
        from ov1.research.cli import run_research_command

        config = replace(
            load_research_config(),
            ledger_path=self.temp_path / "empty-cli-ledger.jsonl",
        )
        for command in ("verify-ledger", "summary", "trial-counts", "oos-state"):
            with self.subTest(command=command):
                output = io.StringIO()
                with (
                    patch("ov1.research.cli.load_research_config", return_value=config),
                    redirect_stdout(output),
                ):
                    args = Namespace(
                        research_cmd=command,
                        config=None,
                        family=None,
                        anchor_provider=SyntheticTestWitness(),
                    )
                    self.assertEqual(run_research_command(args), 0)
                payload = json.loads(output.getvalue())
                if command != "summary":
                    self.assertEqual(payload["result"], "PASS_EMPTY")
                if command == "verify-ledger":
                    self.assertEqual(
                        payload["external_anchor_status"], "NO_EXTERNAL_ANCHOR_CONFIGURED"
                    )
                self.assertEqual(
                    payload.get("verification_status", payload.get("ledger_integrity")),
                    "NO_LEDGER_HISTORY_TO_VERIFY",
                )

    def test_rehashed_local_history_and_restored_prefix_fail_external_anchor(self) -> None:
        governance, ledger, _, _, _, _, _ = self._seed()
        state = ledger.replay()
        original_anchor = ledger.request_external_anchor(state, when(5))
        self.assertIsNotNone(original_anchor)
        original_history = self.ledger_path.read_bytes()
        original_head = ledger.head_path.read_bytes()

        records = [json.loads(line) for line in original_history.splitlines()]
        records[1]["payload"]["notes"] = "locally rewritten but semantically valid"
        previous_hash = "0" * 64
        for record in records:
            record["previous_hash"] = previous_hash
            record["event_hash"] = calculate_event_hash(record)
            previous_hash = record["event_hash"]
        self.ledger_path.write_text(
            "\n".join(canonical_json(record) for record in records) + "\n", encoding="utf-8"
        )
        ledger.head_path.write_text(
            canonical_json(
                {
                    "format": "ov1-jsonl-hash-chain-head-v1",
                    "sequence": len(records),
                    "last_hash": previous_hash,
                }
            )
            + "\n",
            encoding="utf-8",
        )
        self.assertEqual(ledger.verify()["verification_status"], "LOCAL_INTEGRITY_VERIFIED")
        rewritten_state = ledger.replay()
        self.assertIsNone(ledger.request_external_anchor(rewritten_state, when(6)))

        self.ledger_path.write_bytes(original_history)
        ledger.head_path.write_bytes(original_head)
        self.assertEqual(ledger.verify()["verification_status"], "LOCAL_INTEGRITY_VERIFIED")
        parent = make_hypothesis()
        later_hypothesis = make_hypothesis(when(7)).model_copy(
            update={
                "hypothesis_id": "rollback-later-child",
                "parent_hypothesis_id": parent.hypothesis_id,
                "multiplicity_root_hypothesis_id": parent.multiplicity_root_hypothesis_id,
            }
        )
        governance.register_hypothesis(later_hypothesis)
        newer_state = ledger.replay()
        newer_anchor = ledger.request_external_anchor(newer_state, when(8))
        self.assertIsNotNone(newer_anchor)
        self.assertGreater(newer_anchor.sequence, original_anchor.sequence)
        self.ledger_path.write_bytes(original_history)
        ledger.head_path.write_bytes(original_head)
        self.assertEqual(ledger.verify()["verification_status"], "LOCAL_INTEGRITY_VERIFIED")
        decision = governance.evaluate_promotion(
            trial_id="no-trial-in-restored-prefix",
            requested_stage=ResearchStage.DEVELOPMENT,
            evaluated_at_utc=when(7),
        )
        self.assertIn(
            "EXTERNAL_LEDGER_ANCHOR_REQUIRED", {item.code.value for item in decision.blockers}
        )

    def test_writer_lock_is_single_writer_and_fails_closed(self) -> None:
        ledger = TrialLedger(self.ledger_path)
        ledger.lock_path.parent.mkdir(parents=True, exist_ok=True)
        ledger.lock_path.write_text("pid=synthetic-active-writer\n", encoding="ascii")
        with self.assertRaises(LedgerWriterBusyError):
            ledger.replay()

    def test_nested_writer_and_failed_checkpoint_leave_no_partial_event(self) -> None:
        ledger = TrialLedger(self.ledger_path)
        with ledger._writer_lock(), self.assertRaises(LedgerWriterBusyError):
            ledger.replay()
        governance = ResearchGovernance(ledger)
        with (
            patch.object(TrialLedger, "_write_head_checkpoint", side_effect=OSError("synthetic")),
            self.assertRaisesRegex(OSError, "synthetic"),
        ):
            governance.register_hypothesis(make_hypothesis())
        self.assertFalse(self.ledger_path.exists())
        self.assertFalse(ledger.head_path.exists())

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
