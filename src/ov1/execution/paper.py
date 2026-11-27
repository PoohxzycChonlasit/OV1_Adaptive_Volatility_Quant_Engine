"""Fixture-only paper execution contracts.

These records are deliberately separate from venue execution reports. The
paper path accepts only the fixed synthetic instrument and labels every fill
as ``SYNTHETIC_FIXTURE``.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, localcontext
from typing import Literal

from ov1.domain.enums import OrderMode, OrderSide
from ov1.domain.models import OrderIntent

SYNTHETIC_FIXTURE_LABEL = "SYNTHETIC_FIXTURE"
CONTROLLED_SYNTHETIC_FIXTURE_LABEL = "CONTROLLED_SYNTHETIC_FIXTURE"
PAPER_PUBLIC_MARKET_LABEL = "PAPER_PUBLIC_MARKET_SIMULATION"
REAL_PUBLIC_MARKET_OBSERVATION_LABEL = "REAL_PUBLIC_MARKET_OBSERVATION"
SYNTHETIC_LONG_CALL_INSTRUMENT = "SYNTHETIC:BTC_USDC_LONG_CALL"
SYNTHETIC_LONG_PUT_INSTRUMENT = "SYNTHETIC:BTC_USDC_LONG_PUT"
SYNTHETIC_ETH_USDC_LONG_CALL_INSTRUMENT = "SYNTHETIC:ETH_USDC_LONG_CALL"
SYNTHETIC_STRATEGY_ID = "SYNTHETIC_FIXTURE"
ETH_USDC_OPTIONS_PROBE_STRATEGY_ID = "ETH_USDC_OPTIONS_ENGINEERING_PROBE"
PAPER_PROVENANCE_LABELS = frozenset(
    {SYNTHETIC_FIXTURE_LABEL, CONTROLLED_SYNTHETIC_FIXTURE_LABEL, PAPER_PUBLIC_MARKET_LABEL}
)
PAPER_SESSION_PROVENANCE_LABELS = PAPER_PROVENANCE_LABELS | {
    REAL_PUBLIC_MARKET_OBSERVATION_LABEL
}


class PaperExecutionError(RuntimeError):
    """Base error for the offline fixture-only paper path."""


class PaperIntentRejected(PaperExecutionError):
    """Raised when a paper command falls outside the synthetic fixture contract."""


class PaperDuplicateCommand(PaperExecutionError):
    """Raised when an accepted command ID is submitted more than once."""


class PaperInsufficientCash(PaperExecutionError):
    """Raised when an opening debit would make the paper cash balance negative."""


def _require_identifier(value: object, name: str) -> None:
    if type(value) is not str or not value.strip() or len(value) > 160:
        raise ValueError(f"{name} must be a nonempty string of at most 160 characters")


def _require_decimal(value: object, name: str, *, allow_zero: bool) -> None:
    if type(value) is not Decimal or not value.is_finite():
        raise ValueError(f"{name} must be a finite Decimal")
    if value < 0 or (not allow_zero and value == 0):
        qualifier = "nonnegative" if allow_zero else "positive"
        raise ValueError(f"{name} must be {qualifier}")
    decimal_tuple = value.as_tuple()
    exponent = decimal_tuple.exponent
    if len(decimal_tuple.digits) > 64 or type(exponent) is not int or not -18 <= exponent <= 18:
        raise ValueError(f"{name} exceeds the bounded paper numeric domain")


def _require_utc(value: object, name: str) -> None:
    if not isinstance(value, datetime):
        raise ValueError(f"{name} must be a datetime")
    offset = value.utcoffset()
    if value.tzinfo is None or offset is None or offset.total_seconds() != 0:
        raise ValueError(f"{name} must be timezone-aware UTC")


@dataclass(frozen=True, slots=True)
class SyntheticBtcUsdcOptionContract:
    """Explicit fixture-only contract terms required for a paper expiry event."""

    option_id: str
    option_type: Literal["call", "put"]
    strike_usdc_per_btc: Decimal
    expiry_utc: datetime
    is_daily_expiry: bool = True

    def __post_init__(self) -> None:
        _require_identifier(self.option_id, "option_id")
        if self.option_type not in ("call", "put"):
            raise PaperIntentRejected("synthetic BTC_USDC option type must be call or put")
        _require_decimal(self.strike_usdc_per_btc, "strike_usdc_per_btc", allow_zero=False)
        _require_utc(self.expiry_utc, "expiry_utc")
        if type(self.is_daily_expiry) is not bool:
            raise ValueError("is_daily_expiry must be a bool")
        if self.is_daily_expiry and (
            self.expiry_utc.hour != 8
            or self.expiry_utc.minute != 0
            or self.expiry_utc.second != 0
            or self.expiry_utc.microsecond != 0
        ):
            raise PaperIntentRejected("synthetic BTC_USDC daily option expiry must be 08:00 UTC")


@dataclass(frozen=True, slots=True)
class PaperIntent:
    """One paper-only option instruction paired with the existing domain intent."""

    command_id: str
    fixture_id: str
    order: OrderIntent
    quantity: Decimal
    option_contract: SyntheticBtcUsdcOptionContract | None = None

    def __post_init__(self) -> None:
        _require_identifier(self.command_id, "command_id")
        _require_identifier(self.fixture_id, "fixture_id")
        if type(self.order) is not OrderIntent:
            raise PaperIntentRejected("paper intent must wrap the existing OrderIntent contract")
        _require_decimal(self.quantity, "quantity", allow_zero=False)
        if self.order.mode is not OrderMode.PAPER:
            raise PaperIntentRejected("fixture paper intents require OrderMode.PAPER")
        allowed_instruments = {
            SYNTHETIC_LONG_CALL_INSTRUMENT,
            SYNTHETIC_LONG_PUT_INSTRUMENT,
            SYNTHETIC_ETH_USDC_LONG_CALL_INSTRUMENT,
        }
        if self.order.instrument not in allowed_instruments:
            raise PaperIntentRejected("paper intents cannot name a venue instrument")
        expected_strategy = (
            ETH_USDC_OPTIONS_PROBE_STRATEGY_ID
            if self.order.instrument == SYNTHETIC_ETH_USDC_LONG_CALL_INSTRUMENT
            else SYNTHETIC_STRATEGY_ID
        )
        if self.order.strategy_id != expected_strategy:
            raise PaperIntentRejected(
                "paper intent strategy ID does not match its isolated product"
            )
        if (
            self.option_contract is not None
            and type(self.option_contract) is not SyntheticBtcUsdcOptionContract
        ):
            raise PaperIntentRejected("paper option contract must use the typed synthetic terms")
        if self.option_contract is not None:
            expected_instrument = (
                SYNTHETIC_LONG_PUT_INSTRUMENT
                if self.option_contract.option_type == "put"
                else SYNTHETIC_LONG_CALL_INSTRUMENT
            )
            if self.order.instrument != expected_instrument:
                raise PaperIntentRejected("fixture paper intent instrument and option type differ")
        elif self.order.side is OrderSide.BUY and self.order.instrument not in {
            SYNTHETIC_LONG_CALL_INSTRUMENT,
            SYNTHETIC_ETH_USDC_LONG_CALL_INSTRUMENT,
        }:
            raise PaperIntentRejected("new put paper entries require explicit contract terms")
        if Decimal(str(self.order.quantity)) != self.quantity:
            raise PaperIntentRejected("domain intent quantity differs from exact paper quantity")


@dataclass(frozen=True, slots=True)
class PaperFill:
    """Exact simulated fill values; provenance distinguishes fixture and public paper data."""

    fill_id: str
    intent_id: str
    fixture_id: str
    instrument: str
    side: OrderSide
    quantity: Decimal
    price: Decimal
    fee: Decimal
    timestamp: datetime
    provenance_label: str = SYNTHETIC_FIXTURE_LABEL
    execution_kind: Literal["MARKET", "OPTION_EXPIRY_SETTLEMENT"] = "MARKET"
    evidence_sha256: str | None = None
    risk_reservation_usdc: Decimal | None = None
    paper_order_id: str | None = None

    def __post_init__(self) -> None:
        for name in ("fill_id", "intent_id", "fixture_id"):
            _require_identifier(getattr(self, name), name)
        if self.instrument not in {
            SYNTHETIC_LONG_CALL_INSTRUMENT,
            SYNTHETIC_LONG_PUT_INSTRUMENT,
            SYNTHETIC_ETH_USDC_LONG_CALL_INSTRUMENT,
        }:
            raise PaperIntentRejected("paper fills cannot name a venue instrument")
        if not isinstance(self.side, OrderSide):
            try:
                object.__setattr__(self, "side", OrderSide(self.side))
            except (TypeError, ValueError) as exc:
                raise ValueError("paper fill side must be BUY or SELL") from exc
        _require_decimal(self.quantity, "quantity", allow_zero=False)
        if self.provenance_label not in PAPER_PROVENANCE_LABELS:
            raise PaperIntentRejected("paper fill provenance is unsupported")
        if self.execution_kind not in {"MARKET", "OPTION_EXPIRY_SETTLEMENT"}:
            raise PaperIntentRejected("paper fill execution kind is unsupported")
        if self.execution_kind == "OPTION_EXPIRY_SETTLEMENT" and (
            self.instrument != SYNTHETIC_ETH_USDC_LONG_CALL_INSTRUMENT
            or self.side is not OrderSide.SELL
        ):
            raise PaperIntentRejected("expiry settlement is limited to closing an ETH_USDC call")
        _require_decimal(
            self.price,
            "price",
            allow_zero=self.execution_kind == "OPTION_EXPIRY_SETTLEMENT",
        )
        _require_decimal(self.fee, "fee", allow_zero=True)
        _require_utc(self.timestamp, "timestamp")
        if self.evidence_sha256 is not None and (
            type(self.evidence_sha256) is not str
            or len(self.evidence_sha256) != 64
            or any(character not in "0123456789abcdef" for character in self.evidence_sha256)
        ):
            raise ValueError("evidence_sha256 must be a lowercase SHA-256 digest")
        if self.risk_reservation_usdc is not None:
            _require_decimal(self.risk_reservation_usdc, "risk_reservation_usdc", allow_zero=True)
        if self.paper_order_id is not None:
            _require_identifier(self.paper_order_id, "paper_order_id")


@dataclass(frozen=True, slots=True)
class PaperCommand:
    """A fixture intent and its matching non-venue simulated fill."""

    intent: PaperIntent
    fill: PaperFill

    def __post_init__(self) -> None:
        if type(self.intent) is not PaperIntent or type(self.fill) is not PaperFill:
            raise TypeError("paper commands require exact PaperIntent and PaperFill records")
        if self.fill.intent_id != self.intent.order.intent_id:
            raise PaperIntentRejected("paper fill intent identity does not match")
        if self.fill.fixture_id != self.intent.fixture_id:
            raise PaperIntentRejected("paper fill fixture identity does not match")
        if self.fill.instrument != self.intent.order.instrument:
            raise PaperIntentRejected("paper fill instrument does not match the intent")
        if self.fill.provenance_label != self.intent_provenance_label:
            raise PaperIntentRejected("paper fill provenance does not match its intent")
        if self.intent.option_contract is not None:
            expected_instrument = (
                SYNTHETIC_LONG_PUT_INSTRUMENT
                if self.intent.option_contract.option_type == "put"
                else SYNTHETIC_LONG_CALL_INSTRUMENT
            )
        else:
            expected_instrument = self.intent.order.instrument
        if self.fill.instrument != expected_instrument:
            raise PaperIntentRejected("paper fill instrument does not match synthetic option type")
        if (
            self.intent.option_contract is not None
            and self.fill.timestamp >= self.intent.option_contract.expiry_utc
        ):
            raise PaperIntentRejected("synthetic option trade must occur before its expiry")
        if self.fill.side is not self.intent.order.side:
            raise PaperIntentRejected("paper fill side does not match the intent")
        if self.fill.quantity != self.intent.quantity:
            raise PaperIntentRejected("paper fill quantity does not match the intent")
        if self.fill.timestamp < self.intent.order.created_at:
            raise PaperIntentRejected("paper fill cannot precede its intent")

    @property
    def intent_provenance_label(self) -> str:
        """Select the product's required paper-only provenance label."""
        return (
            PAPER_PUBLIC_MARKET_LABEL
            if self.intent.order.instrument == SYNTHETIC_ETH_USDC_LONG_CALL_INSTRUMENT
            else SYNTHETIC_FIXTURE_LABEL
        )


class PaperGuard:
    """Fail-closed checks for one cash-funded long-call round trip."""

    @staticmethod
    def validate(
        command: PaperCommand,
        *,
        cash_balance: Decimal,
        position_quantity: Decimal,
        opened_once: bool,
    ) -> None:
        if type(command) is not PaperCommand:
            raise PaperIntentRejected("paper guard accepts only a typed PaperCommand")
        _require_decimal(cash_balance, "cash_balance", allow_zero=True)
        _require_decimal(position_quantity, "position_quantity", allow_zero=True)
        if command.fill.provenance_label not in PAPER_PROVENANCE_LABELS:
            raise PaperIntentRejected("paper fill provenance is unsupported")
        if type(opened_once) is not bool:
            raise PaperIntentRejected("paper round-trip state is invalid")

        side = command.intent.order.side
        if side is OrderSide.BUY:
            if (opened_once or position_quantity != 0) and command.fill.paper_order_id is None:
                raise PaperIntentRejected("the fixture session permits one opening buy")
            with localcontext() as context:
                context.prec = 256
                required_cash = command.fill.quantity * command.fill.price + command.fill.fee
            if required_cash > cash_balance:
                raise PaperInsufficientCash("synthetic buy would exceed available paper cash")
            return

        if side is OrderSide.SELL:
            if not opened_once or position_quantity <= 0:
                raise PaperIntentRejected("a synthetic sell requires an open call position")
            if command.fill.quantity != position_quantity:
                raise PaperIntentRejected("synthetic close must flatten the full fixture position")
            with localcontext() as context:
                context.prec = 256
                closing_cash = (
                    cash_balance + command.fill.quantity * command.fill.price - command.fill.fee
                )
                if closing_cash < 0:
                    raise PaperInsufficientCash("synthetic close would make paper cash negative")
            return

        raise PaperIntentRejected("fixture paper path supports only BUY then SELL")
