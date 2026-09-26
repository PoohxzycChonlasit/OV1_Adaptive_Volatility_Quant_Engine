from __future__ import annotations

from collections.abc import Sequence


def drawdown_series(equity: Sequence[float]) -> list[float]:
    if not equity:
        return []
    if any(x <= 0 for x in equity):
        raise ValueError("equity must remain positive for this drawdown definition")
    hwm = equity[0]
    out: list[float] = []
    for value in equity:
        hwm = max(hwm, value)
        out.append(1.0 - value / hwm)
    return out


def max_drawdown(equity: Sequence[float]) -> float:
    dd = drawdown_series(equity)
    return max(dd, default=0.0)
