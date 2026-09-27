from __future__ import annotations

import json
from pathlib import Path

from ov1.research.models import (
    ActorType,
    EvidenceProvenance,
    OOSAccess,
    PromotionDecision,
    ResearchStage,
    TrialDecision,
)
from ov1.research.trial_ledger import TrialLedger
from ov1.research.trust import AnchorTrustDomain, ExecutionTrustDomain
from tests.research_fixtures import (
    FileBackedSyntheticTestWitness,
    make_result,
    make_trial,
    seed_governance,
    when,
)

ROOT = Path(__file__).resolve().parents[2]
OUTPUT = ROOT / "evidence" / "OV1-000C" / "R2_SYNTHETIC_ARTIFACTS"


def main() -> int:
    OUTPUT.mkdir(parents=True, exist_ok=True)
    ledger_path = OUTPUT / "R2_FINAL_SYNTHETIC_GOVERNANCE.jsonl"
    if ledger_path.exists() or ledger_path.with_name(ledger_path.name + ".head.json").exists():
        raise FileExistsError(f"refusing to replace existing R2 synthetic ledger: {ledger_path}")
    witness_path = OUTPUT / "R2_FINAL_SYNTHETIC_TEST_ONLY_ANCHOR_RECEIPTS.json"
    witness = FileBackedSyntheticTestWitness(witness_path)
    governance, ledger, hypothesis, _, dataset, split, plan = seed_governance(
        ledger_path, anchor_provider=witness
    )
    trials: dict[str, str] = {}
    promotions: list[dict[str, object]] = []

    negative = make_trial("r2-synthetic-dev-negative", 1, plan=plan, dataset=dataset, split=split)
    governance.start_trial(negative)
    governance.complete_trial(
        make_result(
            negative.trial_id,
            at=when(6),
            metric="-0.1",
            decision=TrialDecision.REJECT,
        )
    )
    trials[negative.trial_id] = "REJECTED_NEGATIVE_RESULT_COUNTS_AS_ATTEMPT"

    development = make_trial(
        "r2-synthetic-dev-pass", 2, plan=plan, dataset=dataset, split=split, at=when(7)
    )
    governance.start_trial(development)
    governance.complete_trial(make_result(development.trial_id, at=when(8)))
    trials[development.trial_id] = "ACCEPTED"
    decision = governance.evaluate_promotion(
        trial_id=development.trial_id,
        requested_stage=ResearchStage.DEVELOPMENT,
        evaluated_at_utc=when(8),
    )
    promotions.append(_promotion_record(decision))

    cost_stress = make_trial(
        "r2-synthetic-cost-stress-pass",
        3,
        plan=plan,
        dataset=dataset,
        split=split,
        at=when(9),
        stage=ResearchStage.TRANSACTION_COST_STRESS,
    )
    governance.start_trial(cost_stress)
    governance.complete_trial(make_result(cost_stress.trial_id, at=when(10)))
    trials[cost_stress.trial_id] = "ACCEPTED"
    decision = governance.evaluate_promotion(
        trial_id=cost_stress.trial_id,
        requested_stage=ResearchStage.TRANSACTION_COST_STRESS,
        evaluated_at_utc=when(10),
    )
    promotions.append(_promotion_record(decision))

    stability = make_trial(
        "r2-synthetic-parameter-stability-pass",
        4,
        plan=plan,
        dataset=dataset,
        split=split,
        at=when(11),
        stage=ResearchStage.PARAMETER_STABILITY,
    )
    governance.start_trial(stability)
    governance.complete_trial(make_result(stability.trial_id, at=when(12)))
    trials[stability.trial_id] = "ACCEPTED"
    decision = governance.evaluate_promotion(
        trial_id=stability.trial_id,
        requested_stage=ResearchStage.PARAMETER_STABILITY,
        evaluated_at_utc=when(12),
    )
    promotions.append(_promotion_record(decision))

    locked_oos = make_trial(
        "r2-synthetic-locked-oos-pass",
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
        plan_version=plan.plan_version,
        dataset_id=dataset.dataset_id,
        split_plan_id=split.split_plan_id,
        code_commit=locked_oos.code_commit,
        config_hash=plan.config_hash_expectation,
        locked_at_utc=when(13),
    )
    governance.start_trial(locked_oos)
    governance.record_oos_access(
        OOSAccess(
            access_id="r2-synthetic-oos-reveal",
            lock_id=lock.lock_id,
            accessed_at_utc=when(15),
            actor_type=ActorType.HUMAN_AI_COLLABORATIVE,
            purpose="SYNTHETIC_TEST_ONLY_GOVERNANCE_DEMONSTRATION",
            code_commit=locked_oos.code_commit,
            config_hash=plan.config_hash_expectation,
            result_evidence_ref="R2_SYNTHETIC_OOS_RESULT",
            metrics_revealed=True,
        )
    )
    governance.complete_trial(make_result(locked_oos.trial_id, at=when(16)))
    trials[locked_oos.trial_id] = "ACCEPTED_SYNTHETIC_ONLY"
    decision = governance.evaluate_promotion(
        trial_id=locked_oos.trial_id,
        requested_stage=ResearchStage.LOCKED_OOS,
        evaluated_at_utc=when(17),
    )
    promotions.append(_promotion_record(decision))

    state = ledger.replay()
    if ledger.execution_trust_domain != ExecutionTrustDomain.SYNTHETIC_TEST_ONLY:
        raise RuntimeError("synthetic fixture did not retain its immutable test context")
    if ledger.anchor_trust_domain != AnchorTrustDomain.SYNTHETIC_TEST_ONLY:
        raise RuntimeError("synthetic witness trust domain changed unexpectedly")
    if set(state.evidence_provenance.values()) != {EvidenceProvenance.SYNTHETIC_TEST}:
        raise RuntimeError("synthetic artifact provenance was not derived consistently")
    if set(state.dataset_provenance.values()) != {EvidenceProvenance.SYNTHETIC_TEST}:
        raise RuntimeError("synthetic dataset provenance was not derived consistently")
    if set(state.trial_provenance.values()) != {EvidenceProvenance.SYNTHETIC_TEST}:
        raise RuntimeError("synthetic trial provenance was not derived consistently")
    verification = TrialLedger.for_synthetic_test(
        ledger_path,
        ledger_id=ledger.ledger_id,
        artifact_root=OUTPUT,
        anchor_provider=FileBackedSyntheticTestWitness(witness_path),
    ).verify()
    if verification["verification_status"] != "LOCAL_INTEGRITY_VERIFIED":
        raise RuntimeError("synthetic ledger did not pass local integrity replay")
    if verification["anchored_promotion_count"] != len(promotions):
        raise RuntimeError("synthetic external test-witness receipts did not replay")
    if any(not item["eligible"] for item in promotions):
        raise RuntimeError("a synthetic demonstration research gate was unexpectedly blocked")

    receipt = {
        "task_id": "OV1-000C-R2_TRUST_BOUNDARY_CANONICAL_SCOPE_AND_PROVENANCE_CLOSURE",
        "classification": "SYNTHETIC_TEST_ONLY",
        "purpose": "Replayable governance demonstration; no market data or research claim.",
        "ledger_id": ledger.ledger_id,
        "ledger_path": ledger_path.relative_to(ROOT).as_posix(),
        "head_path": ledger.head_path.relative_to(ROOT).as_posix(),
        "synthetic_witness_receipts": witness_path.relative_to(ROOT).as_posix(),
        "hypothesis_id": hypothesis.hypothesis_id,
        "multiplicity_root_hypothesis_id": hypothesis.multiplicity_root_hypothesis_id,
        "dataset_id": dataset.dataset_id,
        "split_plan_id": split.split_plan_id,
        "canonical_market_product_scope_id": state.dataset_specs[
            dataset.dataset_spec_id
        ].canonical_market_product_scope_id,
        "trial_ids_and_outcomes": trials,
        "research_attempt_count_by_root": dict(
            sorted(state.attempt_count_by_multiplicity_root.items())
        ),
        "oos_lock_id": lock.lock_id,
        "oos_revealed": state.is_lock_revealed(lock.lock_id),
        "oos_contaminated": state.has_oos_contamination(lock.lock_id),
        "promotion_decisions": promotions,
        "verification": verification,
        "execution_trust_domain": ledger.execution_trust_domain.value,
        "anchor_trust_domain": ledger.anchor_trust_domain.value,
        "derived_evidence_provenance": {
            item.value: sum(value == item for value in state.evidence_provenance.values())
            for item in EvidenceProvenance
        },
        "derived_dataset_provenance": {
            item.value: sum(value == item for value in state.dataset_provenance.values())
            for item in EvidenceProvenance
        },
        "derived_trial_provenance": {
            item.value: sum(value == item for value in state.trial_provenance.values())
            for item in EvidenceProvenance
        },
        "live_or_paper_authority_created": False,
        "production_external_anchor_configured": False,
    }
    receipt_path = OUTPUT / "OV1-000C-R2_FINAL_SYNTHETIC_LIFECYCLE.json"
    receipt_path.write_text(
        json.dumps(receipt, ensure_ascii=False, indent=2, sort_keys=True, allow_nan=False) + "\n",
        encoding="utf-8",
    )
    print(json.dumps({"result": "PASS", "receipt": receipt_path.relative_to(ROOT).as_posix()}))
    return 0


def _promotion_record(decision: PromotionDecision) -> dict[str, object]:
    if not decision.eligible_for_next_research_gate:
        raise RuntimeError(f"synthetic promotion gate blocked: {decision.blockers}")
    return {
        "decision_id": decision.decision_id,
        "trial_id": decision.trial_id,
        "stage": decision.requested_stage.value,
        "eligible": decision.eligible_for_next_research_gate,
        "evidence_tier_claimed": decision.evidence_tier_claimed,
        "ledger_trust_level": decision.ledger_trust_level.value,
        "provider_id": decision.external_anchor.provider_id
        if decision.external_anchor is not None
        else "NONE",
    }


if __name__ == "__main__":
    raise SystemExit(main())
