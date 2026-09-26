from __future__ import annotations

from collections.abc import Sequence


def ewma_variance(
    returns: Sequence[float], decay: float = 0.94, initial: float | None = None
) -> float:
    if not 0.0 < decay < 1.0:
        raise ValueError("decay must be between 0 and 1")
    if not returns and initial is None:
        raise ValueError("returns or initial variance required")
    variance = initial if initial is not None else returns[0] * returns[0]
    for r in returns:
        variance = decay * variance + (1.0 - decay) * r * r
    return variance
