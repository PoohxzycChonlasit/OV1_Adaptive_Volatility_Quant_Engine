from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class PaperFill:
    instrument: str
    side: str
    quantity: float
    price: float
    note: str = "template-only fill; replace with calibrated executable simulator"
