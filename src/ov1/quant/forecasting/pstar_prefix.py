"""Deterministic P* training-prefix and common-cohort primitives.

These primitives describe pre-candidate research identities. They do not
evaluate forecast adequacy, compute confidence intervals, or authorize data
acquisition or strategy activity.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from enum import StrEnum

from ov1.quant.forecasting.physical import (
    DELIVERY_PRICE_PSTAR_MODEL_ID,
    DELIVERY_PRICE_TARGET_SEMANTICS,
    BtcUsdcDecisionReference,
    OfficialDeliveryPriceReturnPair,
    require_authoritative_btc_usdc_decision_reference,
    require_authoritative_delivery_return_pair,
)

PSTAR_PREFIX_GRID_RULE_ID = "DYADIC_FROM_FROZEN_PREACCRUAL_HISTORY_V1"
PSTAR_PREFIX_COMPARISON_RULE_ID = (
    "SMALLER_VERSUS_FIXED_LARGEST_RELATIVE_10_PERCENT_NONINFERIORITY_V2"
)
PSTAR_PREFIX_NONINFERIORITY_RHO = Decimal("0.10")
_SHA256_PATTERN = re.compile(r"[0-9a-f]{64}\Z")


class PStarPrefixError(ValueError):
    """A frozen P* prefix or cohort invariant is not satisfied."""


class PrefixExclusionReason(StrEnum):
    EVALUATION_OUTCOME_UNAVAILABLE = "EVALUATION_OUTCOME_UNAVAILABLE"
    EVALUATION_OUTCOME_INVALID = "EVALUATION_OUTCOME_INVALID"
    EVALUATION_OUTCOME_NOT_LATER_THAN_DECISION = "EVALUATION_OUTCOME_NOT_LATER_THAN_DECISION"
    EVALUATION_OUTCOME_NOT_LATER_THAN_TARGET = "EVALUATION_OUTCOME_NOT_LATER_THAN_TARGET"
    HORIZON_MISMATCH = "HORIZON_MISMATCH"
    SOURCE_INTEGRITY_FAILED = "SOURCE_INTEGRITY_FAILED"
    PSTAR_PREFIX_UNAVAILABLE = "PSTAR_PREFIX_UNAVAILABLE"
    DUPLICATE_PREFIX_SCORE = "DUPLICATE_PREFIX_SCORE"
    UNEXPECTED_PREFIX_SIZE = "UNEXPECTED_PREFIX_SIZE"
    PREFIX_EVALUATION_IDENTITY_MISMATCH = "PREFIX_EVALUATION_IDENTITY_MISMATCH"
    PSTAR_MODEL_VERSION_MISMATCH = "PSTAR_MODEL_VERSION_MISMATCH"
    TRAINING_PREFIX_IDENTITY_MISMATCH = "TRAINING_PREFIX_IDENTITY_MISMATCH"


@dataclass(frozen=True, slots=True)
class PStarPrefixGridSpec:
    """A finite dyadic grid pinned to one immutable pre-accrual history."""

    maximum_training_size: int
    frozen_at_utc: datetime
    target_horizon_microseconds: int
    ordered_training_pair_identities: tuple[str, ...]
    source_snapshot_sha256: str
    prefix_sizes: tuple[int, ...]
    rule_id: str = PSTAR_PREFIX_GRID_RULE_ID

    def __post_init__(self) -> None:
        if type(self.maximum_training_size) is not int or self.maximum_training_size < 2:
            raise PStarPrefixError("the frozen training snapshot must contain at least two pairs")
        _require_utc(self.frozen_at_utc, "frozen_at_utc")
        if (
            type(self.target_horizon_microseconds) is not int
            or self.target_horizon_microseconds <= 0
        ):
            raise PStarPrefixError(
                "target horizon must be a positive integer number of microseconds"
            )
        if type(self.ordered_training_pair_identities) is not tuple:
            raise TypeError("training pair identities must be an exact tuple")
        if (
            len(self.ordered_training_pair_identities) != self.maximum_training_size
            or any(
                type(value) is not str or not value
                for value in self.ordered_training_pair_identities
            )
            or len(set(self.ordered_training_pair_identities))
            != len(self.ordered_training_pair_identities)
        ):
            raise PStarPrefixError("training identities must be unique and match the frozen size")
        if type(self.prefix_sizes) is not tuple:
            raise TypeError("prefix sizes must be an exact tuple")
        if any(type(value) is not int for value in self.prefix_sizes):
            raise PStarPrefixError("prefix sizes must be exact integers")
        if self.prefix_sizes != _dyadic_prefix_sizes(self.maximum_training_size):
            raise PStarPrefixError("prefix sizes do not match the frozen dyadic construction rule")
        if self.rule_id != PSTAR_PREFIX_GRID_RULE_ID:
            raise PStarPrefixError("unsupported P* prefix-grid construction rule")
        expected_snapshot_hash = _snapshot_sha256(
            frozen_at_utc=self.frozen_at_utc,
            target_horizon_microseconds=self.target_horizon_microseconds,
            ordered_pair_identities=self.ordered_training_pair_identities,
        )
        if self.source_snapshot_sha256 != expected_snapshot_hash:
            raise PStarPrefixError("source snapshot hash does not match its frozen identities")

    @property
    def comparison_count(self) -> int:
        """Number of smaller-prefix comparisons against the fixed largest reference."""
        return len(self.prefix_sizes) - 1


def materialize_pstar_prefix_grid(
    training_pairs: tuple[OfficialDeliveryPriceReturnPair, ...],
    *,
    frozen_at_utc: datetime,
) -> PStarPrefixGridSpec:
    """Freeze a finite dyadic grid from exact, pre-accrual official pair identities.

    ``training_pairs`` must be the complete training snapshot selected before
    any evaluation scores are inspected. New evaluation-period outcomes do not
    extend this grid.
    """
    frozen_at = _require_utc(frozen_at_utc, "frozen_at_utc")
    if type(training_pairs) is not tuple:
        raise TypeError("the frozen training snapshot must be an exact tuple")
    pairs = tuple(require_authoritative_delivery_return_pair(pair) for pair in training_pairs)
    if len(pairs) < 2:
        raise PStarPrefixError("at least two unique pairs are required to compare training sizes")
    if len({pair.pair_identity for pair in pairs}) != len(pairs):
        raise PStarPrefixError("the frozen training snapshot contains duplicate pair identities")
    if len({pair.target_expiry_utc for pair in pairs}) != len(pairs):
        raise PStarPrefixError("the frozen training snapshot reuses an official expiry")

    horizons = {pair.horizon_microseconds for pair in pairs}
    if len(horizons) != 1:
        raise PStarPrefixError("the frozen training snapshot mixes target horizons")
    target_horizon = next(iter(horizons))
    for pair in pairs:
        if (
            pair.index_name != "btc_usdc"
            or pair.target_semantics != DELIVERY_PRICE_TARGET_SEMANTICS
            or pair.outcome_availability_utc <= pair.target_expiry_utc
            or pair.outcome_availability_utc >= frozen_at
            or pair.decision_time_utc >= frozen_at
            or pair.target_expiry_utc >= frozen_at
        ):
            raise PStarPrefixError(
                "the frozen snapshot contains a non-btc_usdc or not-yet-available training pair"
            )

    ordered = tuple(
        sorted(
            pairs,
            key=lambda pair: (
                pair.target_expiry_utc,
                pair.outcome_availability_utc,
                pair.outcome_identity,
                pair.pair_identity,
            ),
        )
    )
    identities = tuple(pair.pair_identity for pair in ordered)
    maximum = len(ordered)
    snapshot_hash = _snapshot_sha256(
        frozen_at_utc=frozen_at,
        target_horizon_microseconds=target_horizon,
        ordered_pair_identities=identities,
    )
    return PStarPrefixGridSpec(
        maximum_training_size=maximum,
        frozen_at_utc=frozen_at,
        target_horizon_microseconds=target_horizon,
        ordered_training_pair_identities=identities,
        source_snapshot_sha256=snapshot_hash,
        prefix_sizes=_dyadic_prefix_sizes(maximum),
    )


@dataclass(frozen=True, slots=True)
class CausalPStarTrainingPrefix:
    """An oldest-to-newest prefix usable by the official delivery P* estimator."""

    prefix_size: int
    training_pair_identities: tuple[str, ...]
    training_pairs: tuple[OfficialDeliveryPriceReturnPair, ...]
    prefix_identity_sha256: str
    decision_time_utc: datetime
    target_expiry_utc: datetime


def build_causal_pstar_training_prefix(
    reference: BtcUsdcDecisionReference,
    available_history: tuple[OfficialDeliveryPriceReturnPair, ...],
    grid: PStarPrefixGridSpec,
    *,
    prefix_size: int,
) -> CausalPStarTrainingPrefix:
    """Select the oldest ``prefix_size`` rows from the frozen causal snapshot.

    The official availability predicate remains strict: outcome availability
    must be earlier than the forecast decision time.
    """
    current = require_authoritative_btc_usdc_decision_reference(reference)
    if type(grid) is not PStarPrefixGridSpec:
        raise TypeError("P* prefix construction requires a frozen grid specification")
    if type(prefix_size) is not int or prefix_size not in grid.prefix_sizes:
        raise PStarPrefixError("prefix size must be one of the frozen grid points")
    if grid.frozen_at_utc >= current.decision_time_utc:
        raise PStarPrefixError("the training grid must be frozen before evaluation forecasts")
    if type(available_history) is not tuple:
        raise TypeError("available history must be an exact tuple")
    pairs = tuple(require_authoritative_delivery_return_pair(pair) for pair in available_history)
    if len({pair.pair_identity for pair in pairs}) != len(pairs):
        raise PStarPrefixError("available history contains duplicate pair identities")
    pair_by_identity = {pair.pair_identity: pair for pair in pairs}
    if any(identity not in pair_by_identity for identity in grid.ordered_training_pair_identities):
        raise PStarPrefixError("available history is missing a frozen training-snapshot pair")

    snapshot_pairs = tuple(
        pair_by_identity[identity] for identity in grid.ordered_training_pair_identities
    )
    if len({pair.target_expiry_utc for pair in snapshot_pairs}) != len(snapshot_pairs):
        raise PStarPrefixError("frozen training snapshot reuses an official expiry")
    if any(
        pair.index_name != "btc_usdc"
        or pair.target_semantics != DELIVERY_PRICE_TARGET_SEMANTICS
        or pair.horizon_microseconds != grid.target_horizon_microseconds
        or pair.outcome_availability_utc >= grid.frozen_at_utc
        or pair.decision_time_utc >= grid.frozen_at_utc
        or pair.target_expiry_utc >= grid.frozen_at_utc
        for pair in snapshot_pairs
    ):
        raise PStarPrefixError("frozen training snapshot violates its pre-accrual identity")
    canonical_snapshot_ids = tuple(
        pair.pair_identity
        for pair in sorted(
            snapshot_pairs,
            key=lambda pair: (
                pair.target_expiry_utc,
                pair.outcome_availability_utc,
                pair.outcome_identity,
                pair.pair_identity,
            ),
        )
    )
    if canonical_snapshot_ids != grid.ordered_training_pair_identities:
        raise PStarPrefixError(
            "frozen training snapshot does not use canonical oldest-to-newest order"
        )

    reference_horizon = _timedelta_microseconds(
        current.target_expiry_utc - current.decision_time_utc
    )
    if reference_horizon != grid.target_horizon_microseconds:
        raise PStarPrefixError("forecast horizon differs from the frozen training snapshot")
    selected: list[OfficialDeliveryPriceReturnPair] = []
    for identity in grid.ordered_training_pair_identities:
        pair = pair_by_identity[identity]
        if (
            pair.outcome_availability_utc >= current.decision_time_utc
            or pair.outcome_availability_utc <= pair.target_expiry_utc
            or pair.decision_time_utc >= current.decision_time_utc
            or pair.target_expiry_utc >= current.decision_time_utc
            or pair.target_expiry_utc == current.target_expiry_utc
            or pair.horizon_microseconds != reference_horizon
            or pair.index_name != "btc_usdc"
            or pair.target_semantics != DELIVERY_PRICE_TARGET_SEMANTICS
        ):
            raise PStarPrefixError(
                "a frozen training outcome is not strictly causally eligible for this forecast"
            )
        selected.append(pair)

    prefix_pairs = tuple(selected[:prefix_size])
    prefix_ids = tuple(pair.pair_identity for pair in prefix_pairs)
    identity_hash = _prefix_identity_sha256(
        grid=grid,
        reference=current,
        prefix_size=prefix_size,
        pair_identities=prefix_ids,
    )
    return CausalPStarTrainingPrefix(
        prefix_size=prefix_size,
        training_pair_identities=prefix_ids,
        training_pairs=prefix_pairs,
        prefix_identity_sha256=identity_hash,
        decision_time_utc=current.decision_time_utc,
        target_expiry_utc=current.target_expiry_utc,
    )


@dataclass(frozen=True, slots=True)
class PrefixCRPSCell:
    """One prefix forecast's score and identity on a shared evaluation date."""

    prefix_size: int
    decision_identity: str
    outcome_identity: str
    decision_time_utc: datetime
    target_expiry_utc: datetime
    horizon_microseconds: int
    model_id: str
    prefix_identity_sha256: str
    training_pair_identities: tuple[str, ...]
    realized_log_return: Decimal
    crps: Decimal

    def __post_init__(self) -> None:
        if type(self.prefix_size) is not int or self.prefix_size <= 0:
            raise PStarPrefixError("prefix score size must be a positive integer")
        for field_name, value in (
            ("decision_identity", self.decision_identity),
            ("outcome_identity", self.outcome_identity),
            ("model_id", self.model_id),
        ):
            if type(value) is not str or not value:
                raise PStarPrefixError(f"{field_name} must be a nonempty identity")
        _require_utc(self.decision_time_utc, "decision_time_utc")
        _require_utc(self.target_expiry_utc, "target_expiry_utc")
        if type(self.horizon_microseconds) is not int or self.horizon_microseconds <= 0:
            raise PStarPrefixError("score horizon must be positive")
        if (
            type(self.prefix_identity_sha256) is not str
            or _SHA256_PATTERN.fullmatch(self.prefix_identity_sha256) is None
        ):
            raise PStarPrefixError("prefix identity must be a lowercase SHA-256 digest")
        if type(self.training_pair_identities) is not tuple:
            raise TypeError("training identities must be an exact tuple")
        if (
            len(self.training_pair_identities) != self.prefix_size
            or len(set(self.training_pair_identities)) != self.prefix_size
            or any(type(value) is not str or not value for value in self.training_pair_identities)
        ):
            raise PStarPrefixError("score training identities do not match the prefix size")
        if (
            type(self.realized_log_return) is not Decimal
            or not self.realized_log_return.is_finite()
            or type(self.crps) is not Decimal
            or not self.crps.is_finite()
            or self.crps < 0
        ):
            raise PStarPrefixError("realized return and CRPS must be finite Decimals")


@dataclass(frozen=True, slots=True)
class PrefixEvaluationCandidate:
    """A scheduled evaluation decision before common-cohort eligibility is frozen."""

    decision_identity: str
    decision_time_utc: datetime
    target_expiry_utc: datetime
    horizon_microseconds: int
    outcome_identity: str | None
    outcome_availability_utc: datetime | None
    outcome_valid: bool
    source_integrity_passed: bool
    realized_log_return: Decimal | None
    prefix_scores: tuple[PrefixCRPSCell, ...]

    def __post_init__(self) -> None:
        if type(self.decision_identity) is not str or not self.decision_identity:
            raise PStarPrefixError("decision identity must be nonempty")
        _require_utc(self.decision_time_utc, "decision_time_utc")
        _require_utc(self.target_expiry_utc, "target_expiry_utc")
        if type(self.horizon_microseconds) is not int or self.horizon_microseconds <= 0:
            raise PStarPrefixError("evaluation horizon must be positive")
        if self.outcome_identity is not None and (
            type(self.outcome_identity) is not str or not self.outcome_identity
        ):
            raise PStarPrefixError("outcome identity must be nonempty when present")
        if self.outcome_availability_utc is not None:
            _require_utc(self.outcome_availability_utc, "outcome_availability_utc")
        if type(self.outcome_valid) is not bool or type(self.source_integrity_passed) is not bool:
            raise PStarPrefixError("eligibility fields must be exact booleans")
        if self.realized_log_return is not None and (
            type(self.realized_log_return) is not Decimal
            or not self.realized_log_return.is_finite()
        ):
            raise PStarPrefixError("realized log return must be a finite Decimal when present")
        if type(self.prefix_scores) is not tuple or any(
            type(cell) is not PrefixCRPSCell for cell in self.prefix_scores
        ):
            raise TypeError("prefix scores must be an exact tuple of PrefixCRPSCell values")


@dataclass(frozen=True, slots=True)
class PrefixCohortExclusion:
    decision_identity: str
    reason_codes: tuple[PrefixExclusionReason, ...]


@dataclass(frozen=True, slots=True)
class CommonPrefixCohortRow:
    decision_identity: str
    outcome_identity: str
    decision_time_utc: datetime
    target_expiry_utc: datetime
    horizon_microseconds: int
    realized_log_return: Decimal
    prefix_scores: tuple[PrefixCRPSCell, ...]


@dataclass(frozen=True, slots=True)
class CommonPrefixEvaluationCohort:
    grid: PStarPrefixGridSpec
    model_id: str
    rows: tuple[CommonPrefixCohortRow, ...]
    exclusions: tuple[PrefixCohortExclusion, ...]


def build_common_prefix_evaluation_cohort(
    candidates: tuple[PrefixEvaluationCandidate, ...],
    grid: PStarPrefixGridSpec,
) -> CommonPrefixEvaluationCohort:
    """Freeze one shared evaluation-date set using only identity/integrity rules.

    Score magnitudes never determine membership. A date missing any grid prefix
    is excluded with its reason codes; no forecast or score is imputed.
    """
    if type(candidates) is not tuple or any(
        type(candidate) is not PrefixEvaluationCandidate for candidate in candidates
    ):
        raise TypeError("evaluation candidates must be an exact tuple of typed rows")
    if type(grid) is not PStarPrefixGridSpec:
        raise TypeError("common cohort requires the exact frozen prefix grid")
    if len({candidate.decision_identity for candidate in candidates}) != len(candidates):
        raise PStarPrefixError("evaluation schedule repeats a decision identity")
    if len({candidate.decision_time_utc.date() for candidate in candidates}) != len(candidates):
        raise PStarPrefixError("daily evaluation schedule repeats a UTC calendar day")
    candidate_outcome_ids = tuple(
        candidate.outcome_identity
        for candidate in candidates
        if candidate.outcome_identity is not None
    )
    if len(set(candidate_outcome_ids)) != len(candidate_outcome_ids):
        raise PStarPrefixError("evaluation schedule reuses an official outcome")
    candidate_expiries = tuple(candidate.target_expiry_utc for candidate in candidates)
    if len(set(candidate_expiries)) != len(candidate_expiries):
        raise PStarPrefixError("evaluation schedule reuses a target expiry")

    ordered_candidates = tuple(
        sorted(candidates, key=lambda row: (row.decision_time_utc, row.decision_identity))
    )
    expected_model_id = DELIVERY_PRICE_PSTAR_MODEL_ID
    rows: list[CommonPrefixCohortRow] = []
    exclusions: list[PrefixCohortExclusion] = []
    reason_order = tuple(PrefixExclusionReason)

    for candidate in ordered_candidates:
        reasons: set[PrefixExclusionReason] = set()
        if candidate.outcome_identity is None or candidate.outcome_availability_utc is None:
            reasons.add(PrefixExclusionReason.EVALUATION_OUTCOME_UNAVAILABLE)
        elif candidate.outcome_availability_utc <= candidate.decision_time_utc:
            reasons.add(PrefixExclusionReason.EVALUATION_OUTCOME_NOT_LATER_THAN_DECISION)
        if (
            candidate.outcome_availability_utc is not None
            and candidate.outcome_availability_utc <= candidate.target_expiry_utc
        ):
            reasons.add(PrefixExclusionReason.EVALUATION_OUTCOME_NOT_LATER_THAN_TARGET)
        if not candidate.outcome_valid:
            reasons.add(PrefixExclusionReason.EVALUATION_OUTCOME_INVALID)
        if not candidate.source_integrity_passed:
            reasons.add(PrefixExclusionReason.SOURCE_INTEGRITY_FAILED)

        actual_horizon = _timedelta_microseconds(
            candidate.target_expiry_utc - candidate.decision_time_utc
        )
        if (
            candidate.target_expiry_utc <= candidate.decision_time_utc
            or candidate.horizon_microseconds != actual_horizon
            or candidate.horizon_microseconds != grid.target_horizon_microseconds
        ):
            reasons.add(PrefixExclusionReason.HORIZON_MISMATCH)

        by_size: dict[int, PrefixCRPSCell] = {}
        for cell in candidate.prefix_scores:
            if cell.prefix_size in by_size:
                reasons.add(PrefixExclusionReason.DUPLICATE_PREFIX_SCORE)
                continue
            by_size[cell.prefix_size] = cell
            if cell.prefix_size not in grid.prefix_sizes:
                reasons.add(PrefixExclusionReason.UNEXPECTED_PREFIX_SIZE)
            if cell.model_id != expected_model_id:
                reasons.add(PrefixExclusionReason.PSTAR_MODEL_VERSION_MISMATCH)
            if (
                cell.decision_identity != candidate.decision_identity
                or cell.outcome_identity != candidate.outcome_identity
                or cell.decision_time_utc != candidate.decision_time_utc
                or cell.target_expiry_utc != candidate.target_expiry_utc
                or cell.horizon_microseconds != candidate.horizon_microseconds
                or cell.realized_log_return != candidate.realized_log_return
            ):
                reasons.add(PrefixExclusionReason.PREFIX_EVALUATION_IDENTITY_MISMATCH)
            if (
                cell.prefix_size in grid.prefix_sizes
                and cell.training_pair_identities
                != (grid.ordered_training_pair_identities[: cell.prefix_size])
            ):
                reasons.add(PrefixExclusionReason.TRAINING_PREFIX_IDENTITY_MISMATCH)

        if any(size not in by_size for size in grid.prefix_sizes):
            reasons.add(PrefixExclusionReason.PSTAR_PREFIX_UNAVAILABLE)
        if candidate.realized_log_return is None:
            reasons.add(PrefixExclusionReason.EVALUATION_OUTCOME_INVALID)

        if reasons:
            exclusions.append(
                PrefixCohortExclusion(
                    decision_identity=candidate.decision_identity,
                    reason_codes=tuple(reason for reason in reason_order if reason in reasons),
                )
            )
            continue

        assert candidate.outcome_identity is not None
        assert candidate.realized_log_return is not None
        cells = tuple(by_size[size] for size in grid.prefix_sizes)
        rows.append(
            CommonPrefixCohortRow(
                decision_identity=candidate.decision_identity,
                outcome_identity=candidate.outcome_identity,
                decision_time_utc=candidate.decision_time_utc,
                target_expiry_utc=candidate.target_expiry_utc,
                horizon_microseconds=candidate.horizon_microseconds,
                realized_log_return=candidate.realized_log_return,
                prefix_scores=cells,
            )
        )
    return CommonPrefixEvaluationCohort(
        grid=grid,
        model_id=expected_model_id,
        rows=tuple(rows),
        exclusions=tuple(exclusions),
    )


@dataclass(frozen=True, slots=True)
class PairedPrefixCRPSDifference:
    smaller_prefix_size: int
    reference_prefix_size: int
    smaller_crps: Decimal
    reference_crps: Decimal
    z_value: Decimal


@dataclass(frozen=True, slots=True)
class PairedPrefixComparisonDay:
    decision_identity: str
    outcome_identity: str
    calendar_day_utc: date
    comparisons: tuple[PairedPrefixCRPSDifference, ...]


def build_fixed_reference_prefix_comparisons(
    cohort: CommonPrefixEvaluationCohort,
) -> tuple[PairedPrefixComparisonDay, ...]:
    """Return same-date relative noninferiority contrasts for each smaller prefix.

    Each statistic is ``CRPS(smaller) - (1 + rho) * CRPS(reference)`` with the
    frozen ``rho=0.10``. The rows keep all prefix contrasts together for later
    calendar-day MBB. No interval or adequacy decision is made here.
    """
    if type(cohort) is not CommonPrefixEvaluationCohort:
        raise TypeError("paired comparisons require a validated common cohort")
    grid = cohort.grid
    if grid.comparison_count < 1:
        raise PStarPrefixError("at least two frozen prefix sizes are required for comparison")
    output: list[PairedPrefixComparisonDay] = []
    for row in cohort.rows:
        scores = {cell.prefix_size: cell.crps for cell in row.prefix_scores}
        largest = grid.prefix_sizes[-1]
        reference_score = scores[largest]
        comparisons = tuple(
            PairedPrefixCRPSDifference(
                smaller_prefix_size=size,
                reference_prefix_size=largest,
                smaller_crps=scores[size],
                reference_crps=reference_score,
                z_value=(
                    scores[size]
                    - (Decimal("1") + PSTAR_PREFIX_NONINFERIORITY_RHO) * reference_score
                ),
            )
            for size in grid.prefix_sizes[:-1]
        )
        output.append(
            PairedPrefixComparisonDay(
                decision_identity=row.decision_identity,
                outcome_identity=row.outcome_identity,
                calendar_day_utc=row.decision_time_utc.date(),
                comparisons=comparisons,
            )
        )
    return tuple(output)


def _dyadic_prefix_sizes(maximum_training_size: int) -> tuple[int, ...]:
    if type(maximum_training_size) is not int or maximum_training_size < 2:
        raise PStarPrefixError("maximum training size must be an integer of at least two")
    sizes = [1]
    while sizes[-1] * 2 < maximum_training_size:
        sizes.append(sizes[-1] * 2)
    if sizes[-1] != maximum_training_size:
        sizes.append(maximum_training_size)
    return tuple(sizes)


def _snapshot_sha256(
    *,
    frozen_at_utc: datetime,
    target_horizon_microseconds: int,
    ordered_pair_identities: tuple[str, ...],
) -> str:
    payload = {
        "rule_id": PSTAR_PREFIX_GRID_RULE_ID,
        "model_id": DELIVERY_PRICE_PSTAR_MODEL_ID,
        "target_semantics": DELIVERY_PRICE_TARGET_SEMANTICS,
        "frozen_at_utc": frozen_at_utc.isoformat(),
        "target_horizon_microseconds": target_horizon_microseconds,
        "ordered_training_pair_identities": ordered_pair_identities,
    }
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _prefix_identity_sha256(
    *,
    grid: PStarPrefixGridSpec,
    reference: BtcUsdcDecisionReference,
    prefix_size: int,
    pair_identities: tuple[str, ...],
) -> str:
    payload = {
        "rule_id": PSTAR_PREFIX_GRID_RULE_ID,
        "model_id": DELIVERY_PRICE_PSTAR_MODEL_ID,
        "source_snapshot_sha256": grid.source_snapshot_sha256,
        "decision_reference_dataset_identity": reference.dataset_identity,
        "decision_time_utc": reference.decision_time_utc.isoformat(),
        "decision_reference_source_record_id": reference.source_record_id,
        "target_expiry_utc": reference.target_expiry_utc.isoformat(),
        "prefix_size": prefix_size,
        "ordered_pair_identities": pair_identities,
    }
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _require_utc(value: datetime, field_name: str) -> datetime:
    if type(value) is not datetime or value.tzinfo is None or value.utcoffset() != timedelta(0):
        raise PStarPrefixError(f"{field_name} must be a UTC-aware datetime")
    return value.astimezone(UTC)


def _timedelta_microseconds(value: timedelta) -> int:
    return ((value.days * 24 * 60 * 60 + value.seconds) * 1_000_000) + value.microseconds
