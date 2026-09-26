from __future__ import annotations

from collections.abc import Sequence
from math import ceil


def empirical_cvar(losses: Sequence[float], alpha: float = 0.95) -> float:
    if not losses:
        raise ValueError("losses must not be empty")
    if not 0.0 < alpha < 1.0:
        raise ValueError("alpha must be between 0 and 1")
    ordered = sorted(losses)
    start = min(len(ordered) - 1, max(0, ceil(alpha * len(ordered)) - 1))
    tail = ordered[start:]
    return sum(tail) / len(tail)
