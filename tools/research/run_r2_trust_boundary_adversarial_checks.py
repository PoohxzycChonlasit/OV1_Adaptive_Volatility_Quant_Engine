from __future__ import annotations

import hashlib
import json
import subprocess
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from ov1.research.config import repository_root
from ov1.research.git_lineage import git_commit_exists
from ov1.research.governance import ResearchGovernance, make_materialized_dataset, make_split_plan
from ov1.research.models import (
    ActorType,
    EvidenceArtifact,
    EvidenceArtifactType,
    OOSAccess,
    ResearchStage,
    TimeRange,
)
from ov1.research.trial_ledger import LedgerIntegrityError, ReplayState, TrialLedger
from ov1.research.trust import AnchorTrustDomain, ProjectRepositoryIdentity
from tests.research_fixtures import (
    FileBackedSyntheticTestWitness,
    SyntheticTestWitness,
    make_hypothesis,
    make_plan,
    make_trial,
    seed_governance,
    when,
)

ROOT = repository_root()
OUTPUT = ROOT / "evidence" / "OV1-000C" / "OV1-000C-R2_DIRECT_ADVERSARIAL_RESULTS.json"


def _must_reject(action: Any, label: str) -> None:
    try:
        action()
    except (LedgerIntegrityError, TypeError, ValueError):
        return
    raise AssertionError(f"adversarial action was accepted: {label}")


def _relock_attack(
    base: Path, *, label: str, venue: str, product_scope: str, repack_content: bool = False
) -> None:
    source_bytes = f"verified source content for {label}".encode()
    source_hash = hashlib.sha256(source_bytes).hexdigest()
    dataset = make_materialized_dataset(
        dataset_spec_id="synthetic-btc-options-spec",
        schema_version=f"r2-source-schema-{label}",
        source_artifact_ids=(f"original-source-{label}", "unverified-source"),
        artifact_hashes=(source_hash, "c" * 64),
        time_range=TimeRange(
            start_utc=datetime(2020, 1, 1, tzinfo=UTC),
            end_utc=datetime(2020, 1, 10, tzinfo=UTC),
        ),
        partition_ids=(f"r2-source-partition-{label}",),
        normalization_version="normalizer-synthetic-v1",
        transformation_version=f"r2-source-transform-{label}",
        created_at_utc=when(2),
    )
    ledger_path = base / f"{label}.jsonl"
    governance, ledger, hypothesis, spec, _, split, plan = seed_governance(
        ledger_path, dataset=dataset
    )
    source_path = ledger.artifact_root / "source" / "original.bin"
    source_path.parent.mkdir(parents=True, exist_ok=True)
    source_path.write_bytes(source_bytes)
    commit = make_trial(f"r2-oos-source-{label}", 1, plan=plan).code_commit
    governance.register_evidence_artifact(
        EvidenceArtifact(
            evidence_id=f"verified-source-{label}",
            artifact_type=EvidenceArtifactType.SOURCE_RAW_DATA,
            artifact_uri="source/original.bin",
            content_hash=source_hash,
            created_at_utc=when(5),
            code_commit=commit,
            config_hash=plan.config_hash_expectation,
            dataset_id=dataset.dataset_id,
            split_plan_id=split.split_plan_id,
            plan_id=plan.plan_id,
            synthetic=True,
        )
    )
    lock = governance.lock_oos(
        hypothesis_id=hypothesis.hypothesis_id,
        plan_id=plan.plan_id,
        plan_version=1,
        dataset_id=dataset.dataset_id,
        split_plan_id=split.split_plan_id,
        code_commit=commit,
        config_hash=plan.config_hash_expectation,
        locked_at_utc=when(6),
    )
    governance.record_oos_access(
        OOSAccess(
            access_id=f"r2-oos-reveal-{label}",
            lock_id=lock.lock_id,
            accessed_at_utc=when(7),
            actor_type=ActorType.HUMAN,
            purpose="SYNTHETIC_R2_DIRECT_CHECK",
            code_commit=commit,
            config_hash=plan.config_hash_expectation,
            result_evidence_ref=f"R2_REVEAL_{label}",
            metrics_revealed=True,
        )
    )
    changed = spec.model_dump(mode="python")
    changed.update(
        dataset_spec_id=f"r2-relabeled-spec-{label}",
        venue=venue,
        product_scope=product_scope,
        venue_product_scope=f"display-only-{label}",
        instrument_selection_rule=f"new-selector-{label}",
        created_at_utc=when(8),
    )
    changed_spec = type(spec)(**changed)
    repack_hashes = (source_hash, "d" * 64) if repack_content else ("e" * 64, "f" * 64)
    changed_dataset = make_materialized_dataset(
        dataset_spec_id=changed_spec.dataset_spec_id,
        schema_version=f"r2-repacked-schema-{label}",
        source_artifact_ids=(f"new-id-a-{label}", f"new-id-b-{label}"),
        artifact_hashes=repack_hashes,
        time_range=dataset.time_range,
        partition_ids=(f"r2-repacked-partition-{label}",),
        normalization_version=changed_spec.normalization_version_intent,
        transformation_version=f"r2-repacked-transform-{label}",
        created_at_utc=when(8),
    )
    changed_split = make_split_plan(
        development=split.development,
        validation=split.validation,
        locked_oos=split.locked_oos,
        frozen_at_utc=when(8),
        purge_window_seconds=9,
    )
    governance.register_dataset_spec(changed_spec)
    governance.materialize_dataset(changed_dataset)
    governance.freeze_split(changed_split)
    changed_plan = make_plan(
        changed_split,
        plan_id=f"r2-repacked-plan-{label}",
        version=2,
        created_at=when(8),
        frozen_at=when(9),
    ).model_copy(update={"dataset_spec_id": changed_spec.dataset_spec_id})
    governance.freeze_plan(changed_plan)
    _must_reject(
        lambda: governance.lock_oos(
            hypothesis_id=hypothesis.hypothesis_id,
            plan_id=changed_plan.plan_id,
            plan_version=2,
            dataset_id=changed_dataset.dataset_id,
            split_plan_id=changed_split.split_plan_id,
            code_commit=commit,
            config_hash=changed_plan.config_hash_expectation,
            locked_at_utc=when(10),
        ),
        label,
    )


def _disjoint_later_oos_remains_usable(base: Path) -> None:
    governance, ledger, hypothesis, spec, dataset, split, plan = seed_governance(
        base / "disjoint-later-oos.jsonl"
    )
    source = make_trial("r2-disjoint-oos-source", 1, plan=plan, dataset=dataset, split=split)
    prior_lock = governance.lock_oos(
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
            access_id="r2-disjoint-oos-prior-reveal",
            lock_id=prior_lock.lock_id,
            accessed_at_utc=when(6),
            actor_type=ActorType.HUMAN,
            purpose="SYNTHETIC_R2_DISJOINT_OOS_CHECK",
            code_commit=source.code_commit,
            config_hash=plan.config_hash_expectation,
            result_evidence_ref="SYNTHETIC_DISJOINT_OOS_REVEAL",
            metrics_revealed=True,
        )
    )
    later_dataset = make_materialized_dataset(
        dataset_spec_id=spec.dataset_spec_id,
        schema_version="synthetic-disjoint-oos-schema",
        source_artifact_ids=("r2-disjoint-source-a", "r2-disjoint-source-b"),
        artifact_hashes=("c" * 64, "d" * 64),
        time_range=TimeRange(
            start_utc=datetime(2020, 1, 1, tzinfo=UTC),
            end_utc=datetime(2020, 1, 20, tzinfo=UTC),
        ),
        partition_ids=("r2-disjoint-oos-partition",),
        normalization_version=spec.normalization_version_intent,
        transformation_version="synthetic-disjoint-oos-transform",
        created_at_utc=when(7),
    )
    later_split = make_split_plan(
        development=split.development,
        validation=split.validation,
        locked_oos=TimeRange(
            start_utc=datetime(2020, 1, 15, tzinfo=UTC),
            end_utc=datetime(2020, 1, 16, tzinfo=UTC),
        ),
        frozen_at_utc=when(8),
    )
    governance.materialize_dataset(later_dataset)
    governance.freeze_split(later_split)
    later_plan = make_plan(
        later_split,
        plan_id="r2-disjoint-oos-plan-v2",
        version=2,
        created_at=when(8),
        frozen_at=when(9),
    )
    governance.freeze_plan(later_plan)
    later_lock = governance.lock_oos(
        hypothesis_id=hypothesis.hypothesis_id,
        plan_id=later_plan.plan_id,
        plan_version=2,
        dataset_id=later_dataset.dataset_id,
        split_plan_id=later_split.split_plan_id,
        code_commit=source.code_commit,
        config_hash=later_plan.config_hash_expectation,
        locked_at_utc=when(10),
    )
    state = ledger.replay()
    if not state.is_lock_revealed(prior_lock.lock_id):
        raise AssertionError("synthetic prior OOS interval was not revealed")
    if state.is_segment_revealed(
        later_dataset.dataset_id, later_split.split_plan_id, later_split.oos_segment_id
    ) or state.has_oos_contamination(later_lock.lock_id):
        raise AssertionError("genuinely disjoint later OOS interval was contaminated")


def run_checks() -> dict[str, Any]:
    results: dict[str, Any] = {}
    with tempfile.TemporaryDirectory(prefix="ov1-r2-trust-") as directory:
        base = Path(directory)
        _relock_attack(
            base,
            label="venue-case",
            venue="DERIBIT",
            product_scope="synthetic-btc-options",
        )
        results["venue_case_oos_relabel"] = "BLOCKED"
        _relock_attack(
            base,
            label="product-alias",
            venue="synthetic-deribit",
            product_scope="BTC_LINEAR_USDC_OPTIONS",
        )
        results["product_alias_oos_relabel"] = "BLOCKED"
        _relock_attack(
            base,
            label="content-repackage",
            venue="Deribit",
            product_scope="BTC_USDC",
            repack_content=True,
        )
        results["same_content_repackaged_dataset"] = "BLOCKED"
        _disjoint_later_oos_remains_usable(base)
        results["disjoint_later_oos_remains_usable"] = "PASS"

        provider = SyntheticTestWitness()
        test_ledger = TrialLedger.for_synthetic_test(
            base / "renamed-provider.jsonl", anchor_provider=provider
        )
        provider._provider_id = "OFFICIAL_LOOKING_PROVIDER"
        if test_ledger.anchor_trust_domain != AnchorTrustDomain.SYNTHETIC_TEST_ONLY:
            raise AssertionError("renaming a witness changed its trust domain")
        results["renamed_synthetic_provider"] = "REMAINS_SYNTHETIC_TEST_ONLY"

        class SelfMintingProvider:
            provider_id = "OFFICIAL_LOOKING_PROVIDER"

            def anchor(
                self, *, ledger_id: str, sequence: int, head_hash: str, anchored_at_utc: Any
            ):
                from ov1.research.models import ExternalLedgerAnchor

                return ExternalLedgerAnchor(
                    ledger_id=ledger_id,
                    sequence=sequence,
                    head_hash=head_hash,
                    anchored_at_utc=anchored_at_utc,
                    provider_id=self.provider_id,
                    witness_id="self-minted",
                    receipt_ref="self-minted-receipt",
                )

            def verify(self, anchor: Any, *, ledger_id: str, sequence: int, head_hash: str) -> bool:
                return True

            def verify_current(
                self, anchor: Any, *, ledger_id: str, sequence: int, head_hash: str
            ) -> bool:
                return True

        _must_reject(
            lambda: TrialLedger(
                base / "production-injection.jsonl", anchor_provider=SelfMintingProvider()
            ),
            "custom provider injection into production constructor",
        )
        test_fake = TrialLedger.for_synthetic_test(
            base / "synthetic-custom-provider.jsonl", anchor_provider=SelfMintingProvider()
        )
        fake_anchor = test_fake.request_external_anchor(ReplayState(), when(2))
        if (
            fake_anchor is None
            or test_fake.anchor_trust_domain != AnchorTrustDomain.SYNTHETIC_TEST_ONLY
        ):
            raise AssertionError("test-only self-minted provider escaped synthetic context")
        results["arbitrary_provider_injection"] = "PRODUCTION_BLOCKED_TEST_ONLY_SYNTHETIC"

        governance, ledger, _, _, dataset, split, plan = seed_governance(
            base / "synthetic-evidence.jsonl", anchor_provider=provider
        )
        trial = make_trial("r2-synthetic-producer", 1, plan=plan, dataset=dataset, split=split)
        governance.start_trial(trial)
        same_bytes = b"synthetic evidence bytes for alias attack"
        digest = hashlib.sha256(same_bytes).hexdigest()
        for relative in ("synthetic/original.bin", "copied/renamed.bin"):
            target = ledger.artifact_root / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(same_bytes)
        original = EvidenceArtifact(
            evidence_id="r2-synthetic-original",
            artifact_type=EvidenceArtifactType.TRIAL_RESULT,
            artifact_uri="synthetic/original.bin",
            content_hash=digest,
            created_at_utc=when(6),
            producer_trial_id=trial.trial_id,
            code_commit=trial.code_commit,
            config_hash=trial.config_hash,
            dataset_id=trial.dataset_id,
            split_plan_id=trial.split_plan_id,
            plan_id=trial.plan_id,
            synthetic=True,
        )
        governance.register_evidence_artifact(original)
        _must_reject(
            lambda: governance.register_evidence_artifact(
                original.model_copy(
                    update={
                        "evidence_id": "r2-same-bytes-real-alias",
                        "synthetic": False,
                        "created_at_utc": when(7),
                    }
                )
            ),
            "same content hash relabeled real with a new evidence ID",
        )
        _must_reject(
            lambda: governance.register_evidence_artifact(
                original.model_copy(
                    update={
                        "evidence_id": "r2-copied-bytes-real-alias",
                        "artifact_uri": "copied/renamed.bin",
                        "synthetic": False,
                        "created_at_utc": when(7),
                    }
                )
            ),
            "copied synthetic bytes relabeled real at a new path",
        )
        second_trial = make_trial(
            "r2-synthetic-second-producer",
            2,
            plan=plan,
            dataset=dataset,
            split=split,
            at=when(7),
        )
        governance.start_trial(second_trial)
        _must_reject(
            lambda: governance.register_evidence_artifact(
                original.model_copy(
                    update={
                        "evidence_id": "r2-same-hash-new-producer-real-alias",
                        "producer_trial_id": second_trial.trial_id,
                        "code_commit": second_trial.code_commit,
                        "synthetic": False,
                        "created_at_utc": when(8),
                    }
                )
            ),
            "same content hash relabeled real with new producer metadata",
        )
        results["synthetic_content_alias_and_copy"] = "BLOCKED_BY_DERIVED_PROVENANCE"

        identity = ProjectRepositoryIdentity.discover_ov1()
        outer_commit = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=ROOT.parent,
            capture_output=True,
            text=True,
            check=True,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        ).stdout.strip()
        if git_commit_exists(outer_commit, identity):
            raise AssertionError("outer F:/quant repository commit passed OV1 identity check")
        unrelated = base / "unrelated-repository"
        unrelated.mkdir()
        subprocess.run(["git", "init", "-q"], cwd=unrelated, check=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        subprocess.run(
            [
                "git",
                "-c",
                "commit.gpgsign=false",
                "-c",
                "user.name=OV1 Test",
                "-c",
                "user.email=test@example.invalid",
                "commit",
                "--allow-empty",
                "-m",
                "synthetic fixture",
            ],
            cwd=unrelated,
            capture_output=True,
            check=True,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        foreign_commit = subprocess.run(
            ["git", "rev-parse", "HEAD"], cwd=unrelated, capture_output=True, text=True, check=True,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        ).stdout.strip()
        if git_commit_exists(foreign_commit, identity):
            raise AssertionError("unrelated temporary-repository commit passed OV1 identity check")
        results["foreign_repository_commits"] = "OUTER_AND_UNRELATED_REJECTED"

        witness_path = base / "monotonic-witness.json"
        monotonic = FileBackedSyntheticTestWitness(witness_path)
        governance2, ledger2, root_hypothesis, *_ = seed_governance(
            base / "stale-anchor.jsonl", anchor_provider=monotonic
        )
        old_state = ledger2.replay()
        old_anchor = ledger2.request_external_anchor(old_state, when(5))
        child = make_hypothesis(when(6)).model_copy(
            update={
                "hypothesis_id": "r2-anchor-child",
                "parent_hypothesis_id": root_hypothesis.hypothesis_id,
                "multiplicity_root_hypothesis_id": root_hypothesis.multiplicity_root_hypothesis_id,
            }
        )
        governance2.register_hypothesis(child)
        new_state = ledger2.replay()
        ledger2.request_external_anchor(new_state, when(7))
        if (
            old_anchor is None
            or not ledger2.verify_external_anchor(old_anchor, old_state)
            or ledger2.verify_external_anchor(old_anchor, old_state, require_current=True)
        ):
            raise AssertionError("stale receipt authenticity/currentness separation failed")
        results["stale_anchor_currentness"] = "HISTORICALLY_AUTHENTIC_CURRENTLY_REJECTED"
        witness_path.write_text('[{"id":"x","id":"y"}]\n', encoding="utf-8")
        try:
            monotonic._read()
        except ValueError as exc:
            if "duplicate JSON object key" not in str(exc):
                raise
        else:
            raise AssertionError("duplicate-key synthetic receipt JSON was accepted")
        results["duplicate_anchor_json_keys"] = "REJECTED"

        production_ledger = TrialLedger(
            base / "combined-production.jsonl", artifact_root=base / "production-artifacts"
        )
        production_governance = ResearchGovernance(production_ledger)
        combined = production_governance.evaluate_promotion(
            trial_id="missing-combined-attack-trial",
            requested_stage=ResearchStage.DEVELOPMENT,
            evaluated_at_utc=when(2),
        )
        codes = {item.code.value for item in combined.blockers}
        if not {"EXTERNAL_LEDGER_ANCHOR_REQUIRED", "INVALID_TRIAL_STATE"}.issubset(codes):
            raise AssertionError(f"combined blockers were masked: {sorted(codes)}")
        results["combined_blockers_accumulate"] = sorted(codes)

    from tools.research.run_r1_direct_adversarial_checks import run_checks as run_r1_checks

    results["preserved_r1_adversarial_checks"] = run_r1_checks()
    results["successful_bypass_count"] = 0
    return results


def main() -> int:
    results = run_checks()
    payload = {
        "task_id": "OV1-000C-R2_TRUST_BOUNDARY_CANONICAL_SCOPE_AND_PROVENANCE_CLOSURE",
        "classification": "SYNTHETIC_TEST_ONLY",
        "purpose": "Direct bounded attack checks; no market data or research claim.",
        "results": results,
        "successful_bypass_count": 0,
        "live_trading_enabled": False,
        "production_anchor_network_called": False,
        "private_deribit_api_called": False,
        "account_mutated": False,
        "orders_placed": False,
    }
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True, allow_nan=False) + "\n",
        encoding="utf-8",
    )
    print(json.dumps({"result": "PASS", "results": results}, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
