"""Small deterministic primitives for the S2 development-precision contract.

This module does not compute confidence intervals or evaluate raw evidence. It
contains only deterministic contract primitives and a narrow all-gates
predicate; the statistical method is specified in the S2 accrual contract.
"""

from __future__ import annotations

import hashlib
import math
from dataclasses import dataclass
from enum import StrEnum

import numpy as np


class NuisanceLifecycle(StrEnum):
    """Lifecycle classes used to keep the S2 stopping family candidate-blind."""

    PRE_CANDIDATE_STATISTICAL_ASSERTION = "PRE_CANDIDATE_STATISTICAL_ASSERTION"
    PRE_CANDIDATE_METHOD_APPLICABILITY_GATE = "PRE_CANDIDATE_METHOD_APPLICABILITY_GATE"
    PRE_CANDIDATE_DETERMINISTIC_INTEGRITY_GATE = "PRE_CANDIDATE_DETERMINISTIC_INTEGRITY_GATE"
    PRE_CANDIDATE_DESCRIPTIVE_ONLY = "PRE_CANDIDATE_DESCRIPTIVE_ONLY"
    POST_CANDIDATE_FREEZE_PLANNING = "POST_CANDIDATE_FREEZE_PLANNING"
    VALIDATION_ONLY = "VALIDATION_ONLY"
    LOCKED_OOS_ONLY = "LOCKED_OOS_ONLY"
    NOT_REQUIRED_FOR_S2 = "NOT_REQUIRED_FOR_S2"


@dataclass(frozen=True, slots=True)
class NuisanceRegistryEntry:
    """One uniquely named scalar quantity and its sole lifecycle class."""

    scalar_id: str
    lifecycle: NuisanceLifecycle

    def __post_init__(self) -> None:
        if type(self.scalar_id) is not str or not self.scalar_id.strip():
            raise ValueError("scalar_id must be a non-empty string")
        if self.scalar_id != self.scalar_id.strip():
            raise ValueError("scalar_id must not have surrounding whitespace")
        if type(self.lifecycle) is not NuisanceLifecycle:
            raise ValueError("lifecycle must be an exact NuisanceLifecycle value")


def pre_candidate_statistical_assertion_ids(
    registry: tuple[NuisanceRegistryEntry, ...],
) -> tuple[str, ...]:
    """Return the canonical unique scalar family entering pre-candidate K."""
    if type(registry) is not tuple:
        raise ValueError("registry must be an immutable tuple")
    if any(type(entry) is not NuisanceRegistryEntry for entry in registry):
        raise ValueError("registry entries must use the exact NuisanceRegistryEntry type")
    scalar_ids = tuple(entry.scalar_id for entry in registry)
    if len(set(scalar_ids)) != len(scalar_ids):
        raise ValueError("each scalar_id must occur exactly once in the frozen registry")
    return tuple(
        sorted(
            entry.scalar_id
            for entry in registry
            if entry.lifecycle is NuisanceLifecycle.PRE_CANDIDATE_STATISTICAL_ASSERTION
        )
    )


def pre_candidate_family_size(registry: tuple[NuisanceRegistryEntry, ...]) -> int:
    """Compute K solely from the unique scalar statistical assertion IDs."""
    return len(pre_candidate_statistical_assertion_ids(registry))


@dataclass(frozen=True, slots=True)
class FrozenLookVector:
    """Immutable future schedule of finalized scheduled-opportunity counts."""

    hard_cap: int
    counts: tuple[int, ...]

    def __post_init__(self) -> None:
        if type(self.hard_cap) is not int or self.hard_cap <= 0:
            raise ValueError("hard_cap must be a positive integer")
        if type(self.counts) is not tuple or not self.counts:
            raise ValueError("counts must be a non-empty immutable tuple")
        if any(type(count) is not int or count <= 0 for count in self.counts):
            raise ValueError("look counts must be positive integers")
        if any(
            self.counts[index] >= self.counts[index + 1] for index in range(len(self.counts) - 1)
        ):
            raise ValueError("look counts must be strictly increasing")
        if self.counts[-1] != self.hard_cap:
            raise ValueError("the final look count must equal hard_cap")


def two_sided_tail_allocation(
    family_coverage: float,
    assertion_registry: tuple[NuisanceRegistryEntry, ...],
    look_count: int,
) -> float:
    """Return equal Bonferroni tail error for a frozen nuisance-by-look family."""
    if (
        isinstance(family_coverage, bool)
        or not isinstance(family_coverage, (int, float))
        or not math.isfinite(family_coverage)
        or not 0.0 < family_coverage < 1.0
    ):
        raise ValueError("family_coverage must be finite and strictly between zero and one")
    family_size = pre_candidate_family_size(assertion_registry)
    if family_size <= 0:
        raise ValueError("the frozen registry must contain a statistical assertion")
    if type(look_count) is not int or look_count <= 0:
        raise ValueError("look_count must be a positive integer")
    return (1.0 - family_coverage) / (2 * family_size * look_count)


def _floor_cube_root(value: int) -> int:
    """Return the exact integer floor of the cube root without float rounding."""
    low = 0
    high = value + 1
    while high - low > 1:
        middle = (low + high) // 2
        if middle**3 <= value:
            low = middle
        else:
            high = middle
    return low


def select_moving_block_length(calendar_day_count: int) -> int:
    """Select floor(n**(1/3)); n counts positions on the full UTC day grid."""
    if type(calendar_day_count) is not int or calendar_day_count <= 0:
        raise ValueError("calendar_day_count must be a positive integer")
    block_length = _floor_cube_root(calendar_day_count)
    if block_length < 2:
        raise ValueError("at least eight calendar-day positions are required for block support")
    require_moving_block_support(calendar_day_count, block_length)
    return block_length


def moving_block_sensitivity_lengths(calendar_day_count: int) -> tuple[int, ...]:
    """Return the selected block length and its supported immediate neighbors."""
    selected = select_moving_block_length(calendar_day_count)
    maximum_supported = calendar_day_count // 2
    return tuple(
        length
        for length in (selected - 1, selected, selected + 1)
        if 2 <= length <= maximum_supported
    )


def require_moving_block_support(series_length: int, block_length: int) -> None:
    """Reject singleton/IID blocks and lengths that cannot form two full blocks."""
    if type(series_length) is not int or series_length <= 0:
        raise ValueError("series_length must be a positive integer")
    if type(block_length) is not int or block_length < 2:
        raise ValueError("block_length must be an integer of at least two")
    if 2 * block_length > series_length:
        raise ValueError("series must contain at least two complete selected blocks")


def moving_block_indices(
    series_length: int,
    block_length: int,
    start_indices: tuple[int, ...],
) -> tuple[int, ...]:
    """Assemble one non-circular MBB index sample from explicit block starts."""
    require_moving_block_support(series_length, block_length)
    required_blocks = math.ceil(series_length / block_length)
    if type(start_indices) is not tuple or len(start_indices) != required_blocks:
        raise ValueError("start_indices must be an immutable tuple with enough blocks")
    max_start = series_length - block_length
    if any(type(start) is not int or not 0 <= start <= max_start for start in start_indices):
        raise ValueError("each block start must identify a complete in-range block")
    indices = tuple(start + offset for start in start_indices for offset in range(block_length))
    return indices[:series_length]


def draw_moving_block_indices(
    series_length: int,
    block_length: int,
    seed: int,
) -> tuple[int, ...]:
    """Draw reproducible non-circular MBB indices using NumPy PCG64DXSM."""
    require_moving_block_support(series_length, block_length)
    if type(seed) is not int or seed < 0:
        raise ValueError("seed must be a non-negative integer")
    block_count = math.ceil(series_length / block_length)
    rng = np.random.Generator(np.random.PCG64DXSM(seed))
    starts = tuple(
        int(start)
        for start in rng.integers(
            0,
            series_length - block_length + 1,
            size=block_count,
        )
    )
    return moving_block_indices(series_length, block_length, starts)


def calibration_randomizer(forecast_identity: str, committed_seed: int) -> float:
    """Return an outcome-free, reproducible PIT randomizer for one forecast ID."""
    if not isinstance(forecast_identity, str) or not forecast_identity.strip():
        raise ValueError("forecast_identity must be a non-empty string")
    if type(committed_seed) is not int or committed_seed < 0:
        raise ValueError("committed_seed must be a non-negative integer")
    seed_bytes = str(committed_seed).encode("ascii")
    identity_bytes = forecast_identity.encode("utf-8")
    digest = hashlib.sha256(b"OV1-S2-RPIT-v1\0" + seed_bytes + b"\0" + identity_bytes).digest()
    seed_words = tuple(
        int.from_bytes(digest[offset : offset + 4], "little") for offset in range(0, len(digest), 4)
    )
    rng = np.random.Generator(np.random.PCG64DXSM(np.random.SeedSequence(seed_words)))
    return float(rng.random())


def randomized_pit_value(cdf_below: float, atom_mass: float, randomizer: float) -> float:
    """Evaluate F(x-) + U*P(X=x) for a discrete forecast's randomized PIT."""
    values = (cdf_below, atom_mass, randomizer)
    if any(
        isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value)
        for value in values
    ):
        raise ValueError("PIT inputs must be finite real numbers")
    if not 0.0 <= cdf_below <= 1.0:
        raise ValueError("cdf_below must be in [0, 1]")
    if not 0.0 <= atom_mass <= 1.0 or cdf_below + atom_mass > 1.0:
        raise ValueError("atom_mass must be a valid CDF jump")
    if not 0.0 <= randomizer < 1.0:
        raise ValueError("randomizer must be in [0, 1)")
    return cdf_below + randomizer * atom_mass


@dataclass(frozen=True, slots=True)
class DevelopmentNuisanceStopEvidence:
    """Whitelisted future inputs; no raw-evidence evaluator or profit fields exist."""

    look_vector: FrozenLookVector
    current_look: int
    assertion_registry: tuple[NuisanceRegistryEntry, ...]
    nuisance_family_coverage: float
    nuisance_coverage_policy_confirmed: bool
    precision_criteria_passed: bool
    data_quality_criteria_passed: bool
    source_integrity_passed: bool
    cost_support_passed: bool
    pstar_adequacy_passed: bool
    finite_moment_assumptions_passed: bool
    dependence_applicability_passed: bool
    block_sensitivity_passed: bool

    def __post_init__(self) -> None:
        if not isinstance(self.look_vector, FrozenLookVector):
            raise ValueError("look_vector must be a frozen FrozenLookVector")
        if type(self.current_look) is not int or self.current_look not in self.look_vector.counts:
            raise ValueError("current_look must be a scheduled look")
        two_sided_tail_allocation(
            self.nuisance_family_coverage,
            self.assertion_registry,
            len(self.look_vector.counts),
        )
        flags = (
            self.nuisance_coverage_policy_confirmed,
            self.precision_criteria_passed,
            self.data_quality_criteria_passed,
            self.source_integrity_passed,
            self.cost_support_passed,
            self.pstar_adequacy_passed,
            self.finite_moment_assumptions_passed,
            self.dependence_applicability_passed,
            self.block_sensitivity_passed,
        )
        if any(type(flag) is not bool for flag in flags):
            raise ValueError("stop evidence fields must be explicit booleans")


def development_stop_eligible(evidence: DevelopmentNuisanceStopEvidence) -> bool:
    """Apply only the typed all-gates rule; this does not evaluate raw evidence."""
    if not isinstance(evidence, DevelopmentNuisanceStopEvidence):
        return False
    return all(
        (
            evidence.nuisance_coverage_policy_confirmed,
            evidence.precision_criteria_passed,
            evidence.data_quality_criteria_passed,
            evidence.source_integrity_passed,
            evidence.cost_support_passed,
            evidence.pstar_adequacy_passed,
            evidence.finite_moment_assumptions_passed,
            evidence.dependence_applicability_passed,
            evidence.block_sensitivity_passed,
        )
    )
