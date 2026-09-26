from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from math import isfinite
from typing import Literal

from ov1.domain.enums import (
    Decision,
    FillEvidenceKind,
    FillPriceSourceKind,
    NoTradeReason,
    OrderMode,
    OrderSide,
)

# Frozen project identifier whitespace set. This matches the whitespace
# characters recognized by Python 3.12 str.strip(), expressed explicitly so the
# JSON Schema pattern can enforce the same rule independent of regex dialect.
IDENTIFIER_WHITESPACE = (
    "\u0009\u000a\u000b\u000c\u000d"
    "\u001c\u001d\u001e\u001f"
    "\u0020\u0085\u00a0\u1680"
    "\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u2007\u2008\u2009\u200a"
    "\u2028\u2029\u202f\u205f\u3000"
)


def has_identifier_content(value: object) -> bool:
    """Return whether an identifier contains a character outside project whitespace."""
    return isinstance(value, str) and bool(value.strip(IDENTIFIER_WHITESPACE))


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
    quantity: Decimal
    permitted: bool
    reason: NoTradeReason | None = None

    def __post_init__(self) -> None:
        if not has_identifier_content(self.candidate_id):
            raise ValueError("candidate_id must not be empty")
        for name, value in (
            ("risk_capital", self.risk_capital),
            ("final_fraction", self.final_fraction),
        ):
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise ValueError(f"{name} must be a numeric value")
            if not isfinite(value) or value < 0:
                raise ValueError(f"{name} must be finite and nonnegative")
        quantity = self.quantity
        if isinstance(quantity, bool):
            raise ValueError("quantity must be a finite nonnegative decimal")
        if isinstance(quantity, Decimal):
            exact_quantity = quantity
        elif isinstance(quantity, int):
            exact_quantity = Decimal(quantity)
        elif isinstance(quantity, float) and isfinite(quantity):
            # Preserve the historical constructor convention for direct float
            # inputs. Risk Authority passes its exact Decimal without conversion.
            exact_quantity = Decimal(str(quantity))
        else:
            raise ValueError("quantity must be a finite nonnegative decimal")
        if not exact_quantity.is_finite() or exact_quantity < 0:
            raise ValueError("quantity must be a finite nonnegative decimal")
        if exact_quantity.is_zero():
            exact_quantity = Decimal(0)
        object.__setattr__(self, "quantity", exact_quantity)
        if not isinstance(self.permitted, bool):
            raise ValueError("permitted must be a bool")
        if self.reason is not None and not isinstance(self.reason, NoTradeReason):
            try:
                object.__setattr__(self, "reason", NoTradeReason(self.reason))
            except (TypeError, ValueError) as exc:
                raise ValueError("reason must be a known NoTradeReason or None") from exc
        if self.permitted:
            if self.quantity <= 0:
                raise ValueError("a permitted risk decision requires positive quantity")
            if self.reason is not None:
                raise ValueError("a permitted risk decision cannot have a no-trade reason")
        elif self.quantity != 0 or self.reason is None:
            raise ValueError("a rejected risk decision requires zero quantity and a reason")

    def to_dict(self) -> dict[str, object]:
        return {
            "candidate_id": self.candidate_id,
            "decision": self.decision.value,
            "risk_capital": self.risk_capital,
            "final_fraction": self.final_fraction,
            # JSON has no exact Decimal number type. Preserve the authorized
            # value as decimal text rather than introducing binary float error.
            "quantity": str(self.quantity),
            "permitted": self.permitted,
            "reason": self.reason.value if self.reason is not None else None,
        }

    @property
    def decision(self) -> Decision:
        return Decision.TRADE if self.permitted else Decision.NO_TRADE


@dataclass(frozen=True)
class OrderIntent:
    intent_id: str
    strategy_id: str
    instrument: str
    side: OrderSide
    quantity: float
    mode: OrderMode
    created_at: datetime

    def __post_init__(self) -> None:
        for name in ("intent_id", "strategy_id", "instrument"):
            if not has_identifier_content(getattr(self, name)):
                raise ValueError(f"{name} must not be empty")
        if not isinstance(self.side, OrderSide):
            try:
                object.__setattr__(self, "side", OrderSide(self.side))
            except (TypeError, ValueError) as exc:
                raise ValueError("side must be a known OrderSide") from exc
        if not isinstance(self.mode, OrderMode):
            try:
                object.__setattr__(self, "mode", OrderMode(self.mode))
            except (TypeError, ValueError) as exc:
                raise ValueError("mode must be a known OrderMode") from exc
        if (
            isinstance(self.quantity, bool)
            or not isinstance(self.quantity, (int, float))
            or not isfinite(self.quantity)
            or self.quantity <= 0
        ):
            raise ValueError("quantity must be finite and positive")
        if not isinstance(self.created_at, datetime):
            raise ValueError("created_at must be a datetime")
        offset = self.created_at.utcoffset()
        if self.created_at.tzinfo is None or offset is None:
            raise ValueError("created_at must be timezone-aware UTC")
        if offset.total_seconds() != 0:
            raise ValueError("created_at must be UTC")

    def to_dict(self) -> dict[str, object]:
        return {
            "intent_id": self.intent_id,
            "strategy_id": self.strategy_id,
            "instrument": self.instrument,
            "side": self.side.value,
            "quantity": self.quantity,
            "mode": self.mode.value,
            "created_at": self.created_at.astimezone(UTC).isoformat(),
        }


@dataclass(frozen=True)
class Fill:
    """A recorded execution, distinguished from marks and analytical mids."""

    fill_id: str
    intent_id: str
    quantity: float
    price: float
    timestamp: datetime
    evidence_kind: FillEvidenceKind
    price_source: FillPriceSource

    def __post_init__(self) -> None:
        if not has_identifier_content(self.fill_id) or not has_identifier_content(self.intent_id):
            raise ValueError("fill_id and intent_id must not be empty")
        if (
            isinstance(self.quantity, bool)
            or not isinstance(self.quantity, (int, float))
            or not isfinite(self.quantity)
            or self.quantity <= 0
        ):
            raise ValueError("fill quantity must be finite and positive")
        if (
            isinstance(self.price, bool)
            or not isinstance(self.price, (int, float))
            or not isfinite(self.price)
            or self.price <= 0
        ):
            raise ValueError("fill price must be finite and positive")
        if not isinstance(self.timestamp, datetime):
            raise ValueError("fill timestamp must be a datetime")
        offset = self.timestamp.utcoffset()
        if self.timestamp.tzinfo is None or offset is None:
            raise ValueError("fill timestamp must be timezone-aware UTC")
        if offset.total_seconds() != 0:
            raise ValueError("fill timestamp must be UTC")
        if not isinstance(self.evidence_kind, FillEvidenceKind):
            try:
                object.__setattr__(self, "evidence_kind", FillEvidenceKind(self.evidence_kind))
            except (TypeError, ValueError) as exc:
                raise ValueError("fills require exchange or simulated execution evidence") from exc
        if not isinstance(self.price_source, FillPriceSource):
            raise ValueError("fills require typed price-source provenance")
        expected_source = {
            FillEvidenceKind.EXCHANGE_EXECUTION_REPORT: (
                FillPriceSourceKind.EXCHANGE_EXECUTION_REPORT
            ),
            FillEvidenceKind.SIMULATED_EXECUTION: FillPriceSourceKind.SIMULATED_EXECUTABLE_BOOK,
        }[self.evidence_kind]
        if self.price_source.source_kind is not expected_source:
            raise ValueError("fill price-source kind must match executable evidence")
        if self.price_source.observed_at > self.timestamp:
            raise ValueError("fill price-source timestamp cannot be later than the fill")

    def to_dict(self) -> dict[str, object]:
        return {
            "fill_id": self.fill_id,
            "intent_id": self.intent_id,
            "quantity": self.quantity,
            "price": self.price,
            "timestamp": self.timestamp.astimezone(UTC).isoformat(),
            "evidence_kind": self.evidence_kind.value,
            "price_source": self.price_source.to_dict(),
        }


@dataclass(frozen=True)
class FillPriceSource:
    """Typed reference to the executable observation supporting a fill price."""

    source_kind: FillPriceSourceKind
    observed_at: datetime
    reference: str

    def __post_init__(self) -> None:
        if not isinstance(self.source_kind, FillPriceSourceKind):
            try:
                object.__setattr__(self, "source_kind", FillPriceSourceKind(self.source_kind))
            except (TypeError, ValueError) as exc:
                raise ValueError("price source must identify an executable source kind") from exc
        if not isinstance(self.observed_at, datetime):
            raise ValueError("price-source observed_at must be a datetime")
        offset = self.observed_at.utcoffset()
        if self.observed_at.tzinfo is None or offset is None or offset.total_seconds() != 0:
            raise ValueError("price-source observed_at must be timezone-aware UTC")
        if not has_identifier_content(self.reference):
            raise ValueError("price-source reference must not be empty")

    def to_dict(self) -> dict[str, str]:
        return {
            "source_kind": self.source_kind.value,
            "observed_at": self.observed_at.astimezone(UTC).isoformat(),
            "reference": self.reference,
        }
