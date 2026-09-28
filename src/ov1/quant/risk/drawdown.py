from __future__ import annotations

from collections.abc import Sequence

from ov1.risk.money_management import drawdown_series as _typed_drawdown_series


def drawdown_series(equity: Sequence[float]) -> list[float]:
    if not equity:
        return []
    return list(_typed_drawdown_series(tuple(equity)))


def max_drawdown(equity: Sequence[float]) -> float:
    return max(drawdown_series(equity), default=0.0)
