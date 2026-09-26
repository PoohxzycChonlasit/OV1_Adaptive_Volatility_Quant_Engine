from __future__ import annotations
from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal


@dataclass(frozen=True)
class OptionQuote:
    timestamp: datetime
    instrument_id: str
    expiry: datetime
    strike: float
    option_type: Literal["call", "put"]
    bid: float | None
    ask: float | None
    bid_size: float | None = None
    ask_size: float | None = None
    mark: float | None = None
    index_price: float | None = None
    quality_flags: tuple[str, ...] = field(default_factory=tuple)


@dataclass(frozen=True)
class RiskDecision:
    candidate_id: str
    risk_capital: float
    final_fraction: float
    quantity: float
    permitted: bool
    reason: str
