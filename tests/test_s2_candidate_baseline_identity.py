"""Contract-only fixtures for S2 candidate/baseline identity.

These fixtures do not implement or select a production candidate rule. The
current candidate is explicitly unfrozen; the fixture checks only the required
identity, fairness, and invalidity boundaries for a future frozen rule.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from decimal import Decimal
from enum import StrEnum
from pathlib import Path

import pytest


class EvidenceState(StrEnum):
    VALID_ECONOMIC = "VALID_ECONOMIC"
    INVALID_OR_MISSING = "INVALID_OR_MISSING"
    PSTAR_WARMUP = "PSTAR_WARMUP"
    EXECUTION_EVIDENCE_INSUFFICIENT = "EXECUTION_EVIDENCE_INSUFFICIENT"


class CandidateAction(StrEnum):
    ENTER = "ENTER"
    ECONOMIC_ABSTAIN = "ECONOMIC_ABSTAIN"


@dataclass(frozen=True, slots=True)
class SharedTradeTerms:
    """One synthetic immutable set of terms shared by C and A."""

    scheduled_date: str
    cutoff_utc: str
    expiry_utc: str
    strike: Decimal
    quantity: Decimal
    call_id: str
    put_id: str
    execution_mode: str
    cost_model: str
    cost_components_usdc: tuple[tuple[str, Decimal], ...]
    fee_truth_id: str
    settlement_id: str
    source_identity: str


@dataclass(frozen=True, slots=True)
class SyntheticContrast:
    d_cash: Decimal
    d_always: Decimal


def _synthetic_contrast(
    *,
    evidence: EvidenceState,
    action: CandidateAction,
    candidate_terms: SharedTradeTerms,
    baseline_terms: SharedTradeTerms,
    always_enter_value: Decimal,
) -> SyntheticContrast | None:
    """Apply identity invariants to an abstract, already-issued decision.

    The helper intentionally accepts a decision enum and contains no edge
    formula, estimate, numeric hurdle, or candidate-selection procedure.
    """
    if evidence is not EvidenceState.VALID_ECONOMIC:
        return None
    if candidate_terms != baseline_terms:
        raise ValueError("candidate and always-enter terms must be identical")
    if type(always_enter_value) is not Decimal or not always_enter_value.is_finite():
        raise ValueError("synthetic baseline value must be finite Decimal")

    candidate_value = (
        Decimal(0) if action is CandidateAction.ECONOMIC_ABSTAIN else always_enter_value
    )
    return SyntheticContrast(
        d_cash=candidate_value,
        d_always=candidate_value - always_enter_value,
    )


def _terms() -> SharedTradeTerms:
    return SharedTradeTerms(
        scheduled_date="SYNTHETIC_TEST_ONLY:2026-01-01",
        cutoff_utc="SYNTHETIC_TEST_ONLY:09:00:00Z",
        expiry_utc="SYNTHETIC_TEST_ONLY:next-day-08:00:00Z",
        strike=Decimal("100"),
        quantity=Decimal("0.01"),
        call_id="SYNTHETIC_TEST_ONLY:call",
        put_id="SYNTHETIC_TEST_ONLY:put",
        execution_mode="MARKETABLE_VISIBLE_DEPTH",
        cost_model="SYNTHETIC_TEST_ONLY:shared-cost-model",
        cost_components_usdc=(("entry_and_fees", Decimal("1")),),
        fee_truth_id="SYNTHETIC_TEST_ONLY:fee-truth",
        settlement_id="SYNTHETIC_TEST_ONLY:official-delivery",
        source_identity="SYNTHETIC_TEST_ONLY:identical-market-evidence",
    )


def _repo_text(path: str) -> str:
    return (Path(__file__).resolve().parents[1] / path).read_text(encoding="utf-8")


def test_current_candidate_rule_fails_closed_as_unfrozen() -> None:
    status = _repo_text("PROJECT_STATUS.md")
    contract = _repo_text("docs/research/OV1_S2_DEVELOPMENT_NUISANCE_ACCRUAL_CONTRACT.md")
    assert "S2_CANDIDATE_POLICY=NOT FROZEN" in status
    assert "There is no authoritative causal rule" in contract
    assert "No candidate policy is frozen" in contract
    assert "The cost evaluator computes cost evidence" in contract


def test_always_enter_baseline_is_structurally_bound() -> None:
    contract = _repo_text("docs/research/OV1_S2_DEVELOPMENT_NUISANCE_ACCRUAL_CONTRACT.md")
    baseline = contract.split("The always-enter reference `A`", maxsplit=1)[1].split(
        "This defines baseline structure", maxsplit=1
    )[0]
    for required in (
        "09:00:00 UTC",
        "next scheduled 08:00:00 UTC expiry",
        "abs(log(K/F))",
        "exact-distance ties select the lower strike",
        "minimum accepted quantity `q`",
        "same-strike put",
        "marketable visible-depth",
        "same public fee and delivery-fee branches",
        "exact official delivery outcome",
        "no hedge or rebalance",
    ):
        assert required in baseline


def test_always_enter_candidate_is_a_structural_baseline_collision() -> None:
    terms = _terms()
    contrast = _synthetic_contrast(
        evidence=EvidenceState.VALID_ECONOMIC,
        action=CandidateAction.ENTER,
        candidate_terms=terms,
        baseline_terms=terms,
        always_enter_value=Decimal("5"),
    )
    assert contrast == SyntheticContrast(d_cash=Decimal("5"), d_always=Decimal("0"))


@pytest.mark.parametrize(
    "evidence",
    (
        EvidenceState.INVALID_OR_MISSING,
        EvidenceState.PSTAR_WARMUP,
        EvidenceState.EXECUTION_EVIDENCE_INSUFFICIENT,
    ),
)
def test_technical_unavailability_cannot_create_zero_or_d_always(
    evidence: EvidenceState,
) -> None:
    terms = _terms()
    assert (
        _synthetic_contrast(
            evidence=evidence,
            action=CandidateAction.ECONOMIC_ABSTAIN,
            candidate_terms=terms,
            baseline_terms=terms,
            always_enter_value=Decimal("5"),
        )
        is None
    )


def test_valid_economic_abstention_is_a_behavioral_difference() -> None:
    terms = _terms()
    contrast = _synthetic_contrast(
        evidence=EvidenceState.VALID_ECONOMIC,
        action=CandidateAction.ECONOMIC_ABSTAIN,
        candidate_terms=terms,
        baseline_terms=terms,
        always_enter_value=Decimal("5"),
    )
    assert contrast == SyntheticContrast(d_cash=Decimal("0"), d_always=Decimal("-5"))


@pytest.mark.parametrize(
    "candidate_terms",
    (
        replace(_terms(), scheduled_date="SYNTHETIC_TEST_ONLY:other-date"),
        replace(_terms(), cutoff_utc="SYNTHETIC_TEST_ONLY:other-cutoff"),
        replace(_terms(), expiry_utc="SYNTHETIC_TEST_ONLY:other-expiry"),
        replace(_terms(), strike=Decimal("101")),
        replace(_terms(), quantity=Decimal("0.02")),
        replace(_terms(), call_id="SYNTHETIC_TEST_ONLY:other-call"),
        replace(_terms(), put_id="SYNTHETIC_TEST_ONLY:other-put"),
        replace(_terms(), execution_mode="SYNTHETIC_TEST_ONLY:cheaper-mode"),
        replace(_terms(), cost_components_usdc=(("entry_and_fees", Decimal("0")),)),
        replace(_terms(), cost_model="SYNTHETIC_TEST_ONLY:cheaper-cost-model"),
        replace(_terms(), fee_truth_id="SYNTHETIC_TEST_ONLY:lower-fee"),
        replace(_terms(), settlement_id="SYNTHETIC_TEST_ONLY:different-settlement"),
        replace(_terms(), source_identity="SYNTHETIC_TEST_ONLY:different-source"),
    ),
)
def test_candidate_cannot_change_trade_or_cost_terms(candidate_terms: SharedTradeTerms) -> None:
    with pytest.raises(ValueError, match="terms must be identical"):
        _synthetic_contrast(
            evidence=EvidenceState.VALID_ECONOMIC,
            action=CandidateAction.ENTER,
            candidate_terms=candidate_terms,
            baseline_terms=_terms(),
            always_enter_value=Decimal("5"),
        )


def test_policy_numbers_and_development_profitability_remain_unfrozen() -> None:
    contract = _repo_text("docs/research/OV1_S2_DEVELOPMENT_NUISANCE_ACCRUAL_CONTRACT.md")
    status = _repo_text("PROJECT_STATUS.md")
    assert "`delta_cash`, `delta_always`" in contract
    assert "nonnumeric" in contract
    assert "Numeric edge thresholds remain unfrozen;" in contract
    assert "Development profitability, candidate means" in contract
    assert "Candidate-specific net-value variance" in contract
    assert "S2_CANDIDATE_POLICY=NOT FROZEN" in status


def test_insufficient_depth_is_unavailable_not_a_valid_abstention() -> None:
    cost_contract = _repo_text("docs/research/OV1_S2_EXECUTION_COST_EVIDENCE_CONTRACT.md")
    sample_contract = _repo_text(
        "docs/research/OV1_S2_SAMPLE_ADEQUACY_CHRONOLOGICAL_SPLIT_CONTRACT.md"
    )
    assert "not a candidate abstention, no-fill, or zero-position outcome" in cost_contract
    assert "The current cost contract does not define this status" in _repo_text(
        "docs/research/OV1_S2_DEVELOPMENT_NUISANCE_ACCRUAL_CONTRACT.md"
    )
    assert "1 valid P*-history abstention" not in sample_contract
    assert (
        "missing/insufficient depth are unavailable, never economic abstentions or no-fills"
        in sample_contract
    )


def test_candidate_specific_nuisance_values_are_post_freeze_planning_only() -> None:
    contract = _repo_text("docs/research/OV1_S2_DEVELOPMENT_NUISANCE_ACCRUAL_CONTRACT.md")
    sample = _repo_text("docs/research/OV1_S2_SAMPLE_ADEQUACY_CHRONOLOGICAL_SPLIT_CONTRACT.md")
    assert (
        "No candidate-specific statistic is in the current adaptive nuisance stop family."
        in contract
    )
    assert "POST_DEVELOPMENT_CANDIDATE_FREEZE / PLANNING ONLY" in sample
    assert (
        "candidate-specific variance/covariance/dependence once from development "
        "history for planning only" in sample
    )


def test_stress_policy_is_resolved_but_profile_is_not_launch_ready() -> None:
    status = _repo_text("PROJECT_STATUS.md")
    profile = _repo_text("docs/research/OV1_S2_NARROW_DEVELOPMENT_CAPTURE_PROFILE.md")
    assert "STRESS_TRADE_WINDOW_POLICY=RESOLVED" in status
    assert "[cutoff, cutoff + 30s)" in profile
    assert "PROSPECTIVE_OUTCOME_INGESTION=IMPLEMENTED / DETERMINISTICALLY VERIFIED" in profile
    assert "S2_PHASE_CAPTURE_RUNTIME=IMPLEMENTED /" in profile
    assert "REAL_VENUE_READINESS=NOT_VERIFIED" in profile
    assert "14 option instruments" in profile
    assert "uses 30 channels" in profile


def test_governance_and_operational_boundaries_are_preserved() -> None:
    status = _repo_text("PROJECT_STATUS.md")
    assert "DATA_ACCRUAL=NOT STARTED" in status
    assert "FIRST_FORMAL_S2_TRIAL=NONE" in status
    assert "TRIAL_LEDGER=PASS_EMPTY" in status
    assert "LOCKED_OOS=UNTOUCHED" in status
    assert "VALIDATED_ALPHA=NO" in status
    assert "VALIDATED_EXECUTABLE_EV=NO" in status
    assert "LIVE=BLOCKED" in status
