from __future__ import annotations

from typing import Any, Protocol


class Strategy(Protocol):
    strategy_id: str

    def generate_candidates(self, market_state: Any) -> list[Any]: ...
