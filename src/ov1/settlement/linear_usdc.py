"""Synthetic-only, hash-chained ledger for Deribit BTC_USDC expiry mechanics.

The event names in this module are OV1 internal normalized events. They are not
claims about Deribit's private transaction-log event names. This module models
only a long linear USDC option premium debit, ITM option-to-future conversion,
and expiry-future cash settlement. It does not model margin, liquidation,
funding, future trading fees, fees on independently held futures, partial
fills, or venue reconciliation. Fee amounts use the versioned published
standard assumptions; the owner's effective fee tier and historical fee
effectivity remain unverified.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
from collections.abc import Iterable, Mapping
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation, localcontext
from itertools import islice
from pathlib import Path
from typing import Literal

from ov1.execution.economics import (
    LiquidityRole,
    OrderSide,
    estimate_option_delivery_fee,
    estimate_option_trading_fee,
    load_public_standard_option_fee_schedule,
)
from ov1.execution.paper import SYNTHETIC_FIXTURE_LABEL
from ov1.quant.valuation.payoff import (
    btc_usdc_option_terminal_payoff_usdc,
    load_btc_usdc_option_contract_terms,
)

_ZERO = Decimal("0")
_ONE = Decimal("1")
_PRECISION = 50
_HASH_SEED = "0" * 64
_EVENT_SCHEMA_VERSION = 1
_TWAP_INTERVAL_SECONDS = 4
_TWAP_SAMPLE_COUNT = 450
_DAILY_EXPIRY_HOUR_UTC = 8
_INTERNAL_PROVENANCE = SYNTHETIC_FIXTURE_LABEL
_OPTION_OPENED = "OV1_SYNTHETIC_LONG_OPTION_OPENED"
_FUTURE_OPENED = "OV1_SYNTHETIC_PREEXISTING_FUTURE_OPENED"
_OPTION_CONVERTED = "OV1_SYNTHETIC_OPTION_CONVERTED_TO_FUTURE_AT_STRIKE"
_OPTION_EXPIRED_WORTHLESS = "OV1_SYNTHETIC_OPTION_EXPIRED_WORTHLESS"
_OPTION_EXPIRED_ATM = "OV1_SYNTHETIC_OPTION_EXPIRED_ATM"
_FUTURES_CASH_SETTLED = "OV1_SYNTHETIC_EXPIRY_FUTURES_CASH_SETTLED"


class LinearSettlementError(ValueError):
    """Base class for rejected synthetic settlement inputs or state."""


class LinearSettlementIntegrityError(LinearSettlementError):
    """Persisted records, hashes, or derived accounting do not reconcile."""


class LinearSettlementSequenceError(LinearSettlementError):
    """An event is out of sequence or conflicts with an existing position."""


class LinearSettlementDuplicateCommand(LinearSettlementError):
    """A command ID was reused with different content."""


class LinearSettlementInsufficientCash(LinearSettlementError):
    """An option debit would make the synthetic account cash negative."""


@dataclass(frozen=True, slots=True)
class TwapSample:
    timestamp_utc: datetime
    index_price_usdc_per_btc: Decimal

    def __post_init__(self) -> None:
        _require_utc(self.timestamp_utc, "TWAP sample timestamp")
        _require_positive_decimal(self.index_price_usdc_per_btc, "TWAP sample price")


@dataclass(frozen=True, slots=True)
class CompletedSyntheticDeliveryTwap:
    """A complete synthetic 07:30-08:00 UTC, four-second expiry TWAP input."""

    expiry_utc: datetime
    samples: tuple[TwapSample, ...]

    def __post_init__(self) -> None:
        _require_daily_expiry(self.expiry_utc)
        if type(self.samples) is not tuple or len(self.samples) != _TWAP_SAMPLE_COUNT:
            raise LinearSettlementError(
                f"completed expiry TWAP requires exactly {_TWAP_SAMPLE_COUNT} samples"
            )
        if any(type(sample) is not TwapSample for sample in self.samples):
            raise LinearSettlementError("expiry TWAP contains an unsupported sample type")
        start = self.expiry_utc - timedelta(minutes=30)
        expected = tuple(
            start + timedelta(seconds=_TWAP_INTERVAL_SECONDS * index)
            for index in range(_TWAP_SAMPLE_COUNT)
        )
        observed = tuple(sample.timestamp_utc for sample in self.samples)
        if observed != expected:
            raise LinearSettlementError(
                "expiry TWAP samples must form the complete ordered four-second grid"
            )

    @property
    def delivery_price_usdc_per_btc(self) -> Decimal:
        with localcontext() as context:
            context.prec = _PRECISION
            return sum(
                (sample.index_price_usdc_per_btc for sample in self.samples), _ZERO
            ) / Decimal(_TWAP_SAMPLE_COUNT)

    @property
    def evidence_sha256(self) -> str:
        return self.evidence_sha256_without_hash

    def to_payload(self) -> dict[str, object]:
        return {
            "expiry_utc": _utc_text(self.expiry_utc),
            "sample_interval_seconds": _TWAP_INTERVAL_SECONDS,
            "samples": [
                {
                    "timestamp_utc": _utc_text(sample.timestamp_utc),
                    "index_price_usdc_per_btc": _decimal_text(
                        sample.index_price_usdc_per_btc
                    ),
                }
                for sample in self.samples
            ],
            "sample_count": len(self.samples),
            "delivery_price_usdc_per_btc": _decimal_text(
                self.delivery_price_usdc_per_btc
            ),
            "evidence_sha256": self.evidence_sha256_without_hash,
            "provenance": _INTERNAL_PROVENANCE,
        }

    @property
    def evidence_sha256_without_hash(self) -> str:
        payload = self.to_payload_without_hash()
        return _sha256(_canonical_json(payload).encode("utf-8"))

    def to_payload_without_hash(self) -> dict[str, object]:
        return {
            "expiry_utc": _utc_text(self.expiry_utc),
            "sample_interval_seconds": _TWAP_INTERVAL_SECONDS,
            "samples": [
                {
                    "timestamp_utc": _utc_text(sample.timestamp_utc),
                    "index_price_usdc_per_btc": _decimal_text(
                        sample.index_price_usdc_per_btc
                    ),
                }
                for sample in self.samples
            ],
            "sample_count": len(self.samples),
            "delivery_price_usdc_per_btc": _decimal_text(
                self.delivery_price_usdc_per_btc
            ),
            "provenance": _INTERNAL_PROVENANCE,
        }


@dataclass(frozen=True, slots=True)
class OpenLongOption:
    command_id: str
    option_id: str
    option_type: Literal["call", "put"]
    strike_usdc_per_btc: Decimal
    quantity_contracts: Decimal
    premium_usdc_per_btc: Decimal
    entry_index_usdc_per_btc: Decimal
    expiry_utc: datetime
    occurred_at_utc: datetime
    liquidity_role: LiquidityRole = LiquidityRole.TAKER
    is_daily_expiry: bool = True

    def __post_init__(self) -> None:
        _require_identifier(self.command_id, "command_id")
        _require_identifier(self.option_id, "option_id")
        if self.option_type not in ("call", "put"):
            raise LinearSettlementError("option_type must be call or put")
        for name in ("strike_usdc_per_btc", "quantity_contracts", "premium_usdc_per_btc"):
            _require_positive_decimal(getattr(self, name), name)
        _require_positive_decimal(self.entry_index_usdc_per_btc, "entry index price")
        _require_daily_expiry(self.expiry_utc)
        _require_utc(self.occurred_at_utc, "option open timestamp")
        if self.occurred_at_utc >= self.expiry_utc:
            raise LinearSettlementError("option must be opened before expiry")
        if type(self.liquidity_role) is not LiquidityRole:
            raise LinearSettlementError("liquidity_role must be an exact LiquidityRole")
        if type(self.is_daily_expiry) is not bool:
            raise LinearSettlementError("is_daily_expiry must be an exact bool")


@dataclass(frozen=True, slots=True)
class OpenExistingFuture:
    command_id: str
    future_id: str
    signed_quantity_btc: Decimal
    entry_price_usdc_per_btc: Decimal
    expiry_utc: datetime
    occurred_at_utc: datetime

    def __post_init__(self) -> None:
        _require_identifier(self.command_id, "command_id")
        _require_identifier(self.future_id, "future_id")
        _require_nonzero_decimal(self.signed_quantity_btc, "signed future quantity")
        _require_positive_decimal(self.entry_price_usdc_per_btc, "future entry price")
        _require_daily_expiry(self.expiry_utc)
        _require_utc(self.occurred_at_utc, "future open timestamp")
        if self.occurred_at_utc >= self.expiry_utc:
            raise LinearSettlementError("existing future must be opened before expiry")


@dataclass(frozen=True, slots=True)
class ExpireOption:
    command_id: str
    option_id: str
    twap: CompletedSyntheticDeliveryTwap
    occurred_at_utc: datetime

    def __post_init__(self) -> None:
        _require_identifier(self.command_id, "command_id")
        _require_identifier(self.option_id, "option_id")
        _require_utc(self.occurred_at_utc, "option expiry timestamp")
        if type(self.twap) is not CompletedSyntheticDeliveryTwap:
            raise LinearSettlementError("expiry requires completed synthetic TWAP evidence")
        if self.occurred_at_utc != self.twap.expiry_utc:
            raise LinearSettlementError("option expiry event must occur at the TWAP expiry")


@dataclass(frozen=True, slots=True)
class SettleExpiryFutures:
    command_id: str
    expiry_utc: datetime
    twap: CompletedSyntheticDeliveryTwap
    occurred_at_utc: datetime

    def __post_init__(self) -> None:
        _require_identifier(self.command_id, "command_id")
        _require_daily_expiry(self.expiry_utc)
        _require_utc(self.occurred_at_utc, "future cash settlement timestamp")
        if type(self.twap) is not CompletedSyntheticDeliveryTwap:
            raise LinearSettlementError("future settlement requires completed synthetic TWAP")
        if self.expiry_utc != self.twap.expiry_utc or self.occurred_at_utc != self.expiry_utc:
            raise LinearSettlementError("future settlement expiry and TWAP must match exactly")


@dataclass(frozen=True, slots=True)
class SettlementOptionView:
    option_id: str
    option_type: Literal["call", "put"]
    strike_usdc_per_btc: Decimal
    quantity_contracts: Decimal
    expiry_utc: datetime
    is_daily_expiry: bool
    premium_debit_usdc: Decimal
    entry_fee_usdc: Decimal
    closed: bool
    expiry_event: str | None


@dataclass(frozen=True, slots=True)
class SettlementFutureView:
    future_id: str
    signed_quantity_btc: Decimal
    entry_price_usdc_per_btc: Decimal
    expiry_utc: datetime
    origin: Literal["PREEXISTING_SYNTHETIC", "OPTION_GENERATED_SYNTHETIC"]
    closed: bool


@dataclass(frozen=True, slots=True)
class LinearSettlementState:
    session_id: str
    fixture_id: str
    provenance: str
    initial_cash_usdc: Decimal
    cash_balance_usdc: Decimal
    option_premium_paid_usdc: Decimal
    fees_paid_usdc: Decimal
    realized_future_pnl_usdc: Decimal
    options: tuple[SettlementOptionView, ...]
    futures: tuple[SettlementFutureView, ...]
    settlement_pending_expiries: tuple[datetime, ...]
    settled_expiries: tuple[datetime, ...]
    last_sequence: int
    last_hash: str
    net_pnl_if_flat_usdc: Decimal | None

    @property
    def open_options(self) -> tuple[SettlementOptionView, ...]:
        return tuple(item for item in self.options if not item.closed)

    @property
    def open_futures(self) -> tuple[SettlementFutureView, ...]:
        return tuple(item for item in self.futures if not item.closed)

    @property
    def open_future_net_quantity_btc(self) -> Decimal:
        return sum((item.signed_quantity_btc for item in self.open_futures), _ZERO)

    @property
    def is_flat(self) -> bool:
        return not self.open_options and not self.open_futures

    @property
    def equity_usdc(self) -> Decimal | None:
        # Open option/future marks are intentionally not invented by this ledger.
        return self.cash_balance_usdc if self.is_flat else None


@dataclass(frozen=True, slots=True)
class SettlementEvent:
    sequence: int
    command_id: str
    event_type: str
    occurred_at_utc: str
    payload_json: str
    previous_hash: str
    event_hash: str


@dataclass(frozen=True, slots=True)
class SettlementCommandResult:
    state: LinearSettlementState
    event: SettlementEvent
    already_applied: bool


@dataclass(slots=True)
class _Option:
    option_id: str
    option_type: Literal["call", "put"]
    strike: Decimal
    quantity_contracts: Decimal
    expiry: datetime
    premium_debit: Decimal
    entry_fee: Decimal
    is_daily_expiry: bool
    closed: bool = False
    expiry_event: str | None = None


@dataclass(slots=True)
class _Future:
    future_id: str
    signed_quantity_btc: Decimal
    entry_price: Decimal
    expiry: datetime
    origin: Literal["PREEXISTING_SYNTHETIC", "OPTION_GENERATED_SYNTHETIC"]
    closed: bool = False


@dataclass(slots=True)
class _State:
    session_id: str
    fixture_id: str
    initial_cash: Decimal
    cash: Decimal
    option_premium: Decimal
    fees: Decimal
    realized_future_pnl: Decimal
    options: dict[str, _Option]
    futures: list[_Future]
    evidence_by_expiry: dict[datetime, tuple[str, Decimal]]
    settled_expiries: set[datetime]
    last_sequence: int
    last_hash: str

    def freeze(self) -> LinearSettlementState:
        options = tuple(
            SettlementOptionView(
                option_id=item.option_id,
                option_type=item.option_type,
                strike_usdc_per_btc=item.strike,
                quantity_contracts=item.quantity_contracts,
                expiry_utc=item.expiry,
                is_daily_expiry=item.is_daily_expiry,
                premium_debit_usdc=item.premium_debit,
                entry_fee_usdc=item.entry_fee,
                closed=item.closed,
                expiry_event=item.expiry_event,
            )
            for item in sorted(self.options.values(), key=lambda value: value.option_id)
        )
        futures = tuple(
            SettlementFutureView(
                future_id=item.future_id,
                signed_quantity_btc=item.signed_quantity_btc,
                entry_price_usdc_per_btc=item.entry_price,
                expiry_utc=item.expiry,
                origin=item.origin,
                closed=item.closed,
            )
            for item in sorted(self.futures, key=lambda value: value.future_id)
        )
        pending = tuple(sorted({item.expiry for item in self.futures if not item.closed}))
        flat = not any(not item.closed for item in self.options.values()) and not pending
        return LinearSettlementState(
            session_id=self.session_id,
            fixture_id=self.fixture_id,
            provenance=_INTERNAL_PROVENANCE,
            initial_cash_usdc=self.initial_cash,
            cash_balance_usdc=self.cash,
            option_premium_paid_usdc=self.option_premium,
            fees_paid_usdc=self.fees,
            realized_future_pnl_usdc=self.realized_future_pnl,
            options=options,
            futures=futures,
            settlement_pending_expiries=pending,
            settled_expiries=tuple(sorted(self.settled_expiries)),
            last_sequence=self.last_sequence,
            last_hash=self.last_hash,
            net_pnl_if_flat_usdc=_subtract(self.cash, self.initial_cash) if flat else None,
        )


def _truth_pack_path() -> Path:
    return Path(__file__).resolve().parents[3] / "configs/market_truth/deribit_btc_usdc.yaml"


class LinearUsdcSettlementLedger:
    """Append-only synthetic settlement journal; no venue or order adapter exists."""

    def __init__(
        self,
        database_path: Path,
        *,
        session_id: str | None = None,
        fixture_id: str | None = None,
        starting_cash_usdc: Decimal | None = None,
        fee_assumption_as_of_utc: datetime | None = None,
    ) -> None:
        self.path = Path(database_path).expanduser().resolve()
        self._lock = threading.RLock()
        self._fee_schedule = load_public_standard_option_fee_schedule(_truth_pack_path())
        self._terms = load_btc_usdc_option_contract_terms(_truth_pack_path())
        supplied = (session_id, fixture_id, starting_cash_usdc, fee_assumption_as_of_utc)
        if any(value is not None for value in supplied) and any(
            value is None for value in supplied
        ):
            raise LinearSettlementError(
                "new settlement ledgers require session, fixture, starting cash, and fee as-of"
            )
        self._new_session = all(value is not None for value in supplied)
        if self._new_session:
            _require_identifier(session_id, "session_id")
            _require_identifier(fixture_id, "fixture_id")
            _require_positive_decimal(starting_cash_usdc, "starting cash")
            _require_utc(fee_assumption_as_of_utc, "fee assumption as-of")
            self._new_values = (
                session_id,
                fixture_id,
                starting_cash_usdc,
                fee_assumption_as_of_utc,
            )
        else:
            self._new_values = None
        if not self.path.exists() and not self._new_session:
            raise LinearSettlementIntegrityError(
                "cannot reopen a settlement database that does not exist"
            )
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._initialize_and_validate()

    def state(self) -> LinearSettlementState:
        with self._lock, closing(self._connect()) as connection:
            events = self._read_events(connection)
            return self._replay(events).freeze()

    def events(self) -> tuple[SettlementEvent, ...]:
        with self._lock, closing(self._connect()) as connection:
            return self._read_events(connection)

    def open_option(self, command: OpenLongOption) -> SettlementCommandResult:
        if type(command) is not OpenLongOption:
            raise TypeError("open_option requires OpenLongOption")
        quantity_btc = self._quantity_btc(command.quantity_contracts)
        assessment = estimate_option_trading_fee(
            self._fee_schedule,
            as_of_utc=command.occurred_at_utc,
            side=OrderSide.BUY,
            role=command.liquidity_role,
            quantity_btc=quantity_btc,
            execution_price=command.premium_usdc_per_btc,
            underlying_index_price=command.entry_index_usdc_per_btc,
            instrument_id=f"SYNTHETIC_BTC_USDC_{command.option_type.upper()}_{command.option_id}",
        )
        fee = assessment.scenario_amount_usdc
        if fee is None:
            raise LinearSettlementError("published option-entry fee scenario is unavailable")
        premium_debit = _multiply(command.premium_usdc_per_btc, quantity_btc)
        payload = {
            "provenance": _INTERNAL_PROVENANCE,
            "option_id": command.option_id,
            "option_type": command.option_type,
            "strike_usdc_per_btc": _decimal_text(command.strike_usdc_per_btc),
            "quantity_contracts": _decimal_text(command.quantity_contracts),
            "quantity_btc": _decimal_text(quantity_btc),
            "expiry_utc": _utc_text(command.expiry_utc),
            "is_daily_expiry": command.is_daily_expiry,
            "premium_usdc_per_btc": _decimal_text(command.premium_usdc_per_btc),
            "premium_debit_usdc": _decimal_text(premium_debit),
            "entry_index_usdc_per_btc": _decimal_text(command.entry_index_usdc_per_btc),
            "entry_fee_usdc": _decimal_text(fee),
            "fee_role": command.liquidity_role.value,
            "fee_schedule_id": self._fee_schedule.schedule_id,
            "fee_schedule_version": self._fee_schedule.version,
            "fee_assumption_scope": (
                "PUBLIC_STANDARD_SCENARIO_ONLY; OWNER_ACCOUNT_TIER_UNVERIFIED"
            ),
            "entry_fee_formula": "MIN(INDEX*QTY*RATE, PREMIUM*CAP)",
            "fee_assessment_state": assessment.effectivity_state,
            "venue_record_type": None,
        }
        return self._append_command(
            command_id=command.command_id,
            event_type=_OPTION_OPENED,
            occurred_at_utc=command.occurred_at_utc,
            payload=payload,
        )

    def open_existing_future(self, command: OpenExistingFuture) -> SettlementCommandResult:
        if type(command) is not OpenExistingFuture:
            raise TypeError("open_existing_future requires OpenExistingFuture")
        payload = {
            "provenance": _INTERNAL_PROVENANCE,
            "future_id": command.future_id,
            "signed_quantity_btc": _decimal_text(command.signed_quantity_btc),
            "entry_price_usdc_per_btc": _decimal_text(command.entry_price_usdc_per_btc),
            "expiry_utc": _utc_text(command.expiry_utc),
            "origin": "PREEXISTING_SYNTHETIC",
            "venue_record_type": None,
        }
        return self._append_command(
            command_id=command.command_id,
            event_type=_FUTURE_OPENED,
            occurred_at_utc=command.occurred_at_utc,
            payload=payload,
        )

    def expire_option(self, command: ExpireOption) -> SettlementCommandResult:
        if type(command) is not ExpireOption:
            raise TypeError("expire_option requires ExpireOption")
        state = self.state()
        option = next((item for item in state.options if item.option_id == command.option_id), None)
        if option is None:
            raise LinearSettlementSequenceError("cannot expire an unknown option")
        delivery_price = command.twap.delivery_price_usdc_per_btc
        intrinsic = btc_usdc_option_terminal_payoff_usdc(
            option.option_type,
            delivery_price,
            option.strike_usdc_per_btc,
            option.quantity_contracts,
            self._terms,
        )
        if intrinsic > 0:
            event_type = _OPTION_CONVERTED
            is_itm = True
            delivery_fee_assessment = estimate_option_delivery_fee(
                self._fee_schedule,
                as_of_utc=self._fee_assumption_time(),
                expiry_utc=option.expiry_utc,
                quantity_btc=self._quantity_btc(option.quantity_contracts),
                option_price_at_delivery=self._intrinsic_per_btc(
                    option.option_type, delivery_price, option.strike_usdc_per_btc
                ),
                underlying_index_price=delivery_price,
                is_daily_expiry=option.is_daily_expiry,
            )
            delivery_fee = delivery_fee_assessment.scenario_amount_usdc
            if delivery_fee is None:
                raise LinearSettlementError("published option delivery-fee scenario is unavailable")
        elif delivery_price == option.strike_usdc_per_btc:
            event_type = _OPTION_EXPIRED_ATM
            is_itm = False
            delivery_fee = _ZERO
            delivery_fee_assessment = None
        else:
            event_type = _OPTION_EXPIRED_WORTHLESS
            is_itm = False
            delivery_fee = _ZERO
            delivery_fee_assessment = None
        payload = {
            "provenance": _INTERNAL_PROVENANCE,
            "option_id": command.option_id,
            "expiry_utc": _utc_text(option.expiry_utc),
            "delivery_price_usdc_per_btc": _decimal_text(delivery_price),
            "intrinsic_usdc": _decimal_text(intrinsic),
            "is_itm": is_itm,
            "delivery_fee_usdc": _decimal_text(delivery_fee),
            "delivery_fee_schedule_id": self._fee_schedule.schedule_id
            if delivery_fee_assessment is not None
            else None,
            "delivery_fee_schedule_version": self._fee_schedule.version
            if delivery_fee_assessment is not None
            else None,
            "delivery_fee_formula": (
                "MIN(DELIVERY_INDEX*QTY*RATE, INTRINSIC*CAP)"
                if delivery_fee_assessment is not None
                else "NOT_APPLICABLE"
            ),
            "delivery_fee_assessment_state": delivery_fee_assessment.effectivity_state
            if delivery_fee_assessment is not None
            else "NOT_APPLICABLE",
            "fee_assumption_scope": (
                "PUBLIC_STANDARD_SCENARIO_ONLY; OWNER_ACCOUNT_TIER_UNVERIFIED"
            ),
            "generated_future_signed_quantity_btc": _decimal_text(
                _multiply(
                    self._quantity_btc(option.quantity_contracts),
                    _ONE if option.option_type == "call" else Decimal("-1"),
                )
            )
            if is_itm
            else None,
            "future_delivery_fee_usdc": _decimal_text(_ZERO),
            "future_delivery_fee_assumption": (
                "NO_ADDITIONAL_FEE_FOR_OPTION_GENERATED_FUTURE"
            ),
            "preexisting_future_fee_status": "NOT_MODELED",
            "twap": command.twap.to_payload(),
            "twap_evidence_sha256": command.twap.evidence_sha256,
            "venue_record_type": None,
        }
        return self._append_command(
            command_id=command.command_id,
            event_type=event_type,
            occurred_at_utc=command.occurred_at_utc,
            payload=payload,
        )

    def settle_expiry_futures(self, command: SettleExpiryFutures) -> SettlementCommandResult:
        if type(command) is not SettleExpiryFutures:
            raise TypeError("settle_expiry_futures requires SettleExpiryFutures")
        existing = self._existing_twap_command(
            command.command_id,
            _FUTURES_CASH_SETTLED,
            command.occurred_at_utc,
            command.twap.evidence_sha256,
        )
        if existing is not None:
            return existing
        payload = {
            "provenance": _INTERNAL_PROVENANCE,
            "expiry_utc": _utc_text(command.expiry_utc),
            "delivery_price_usdc_per_btc": _decimal_text(
                command.twap.delivery_price_usdc_per_btc
            ),
            "settlement_cash_pnl_usdc": _decimal_text(
                _settlement_pnl_for_expiry(self.state(), command.expiry_utc, command.twap)
            ),
            "twap": command.twap.to_payload(),
            "twap_evidence_sha256": command.twap.evidence_sha256,
            "future_delivery_fee_usdc": _decimal_text(_ZERO),
            "future_delivery_fee_assumption": (
                "NO_ADDITIONAL_FEE_FOR_OPTION_GENERATED_FUTURE"
            ),
            "preexisting_future_fee_status": "NOT_MODELED",
            "venue_record_type": None,
        }
        return self._append_command(
            command_id=command.command_id,
            event_type=_FUTURES_CASH_SETTLED,
            occurred_at_utc=command.occurred_at_utc,
            payload=payload,
        )

    def _existing_twap_command(
        self,
        command_id: str,
        event_type: str,
        occurred_at_utc: datetime,
        evidence_sha256: str,
    ) -> SettlementCommandResult | None:
        for event in self.events():
            if event.command_id != command_id:
                continue
            payload = json.loads(event.payload_json)
            if (
                event.event_type != event_type
                or event.occurred_at_utc != _utc_text(occurred_at_utc)
                or payload.get("twap_evidence_sha256") != evidence_sha256
            ):
                raise LinearSettlementDuplicateCommand(
                    "command ID was reused with different settlement content"
                )
            events = self.events()
            state = self._replay(events).freeze()
            return SettlementCommandResult(state, event, True)
        return None

    def _fee_assumption_time(self) -> datetime:
        events = self.events()
        session = json.loads(events[0].payload_json)
        return _parse_utc(session["fee_assumption_as_of_utc"])

    def _quantity_btc(self, quantity_contracts: Decimal) -> Decimal:
        with localcontext() as context:
            context.prec = _PRECISION
            return quantity_contracts * self._terms.contract_multiplier_btc_per_contract

    def _intrinsic_per_btc(
        self, option_type: str, delivery_price: Decimal, strike: Decimal
    ) -> Decimal:
        if option_type == "call":
            return max(delivery_price - strike, _ZERO)
        return max(strike - delivery_price, _ZERO)

    def _initialize_and_validate(self) -> None:
        existed = self.path.exists()
        try:
            with closing(self._connect()) as connection:
                connection.execute("PRAGMA journal_mode = WAL")
                connection.execute("PRAGMA synchronous = FULL")
                connection.execute(
                    "CREATE TABLE IF NOT EXISTS settlement_schema "
                    "(singleton INTEGER PRIMARY KEY CHECK(singleton=1), version INTEGER NOT NULL)"
                )
                connection.execute(
                    "CREATE TABLE IF NOT EXISTS settlement_events ("
                    "sequence INTEGER PRIMARY KEY, command_id TEXT NOT NULL UNIQUE, "
                    "event_type TEXT NOT NULL, occurred_at_utc TEXT NOT NULL, "
                    "payload_json TEXT NOT NULL, previous_hash TEXT NOT NULL, event_hash TEXT NOT NULL)"
                )
                connection.execute(
                    "CREATE TRIGGER IF NOT EXISTS settlement_events_no_update "
                    "BEFORE UPDATE ON settlement_events BEGIN "
                    "SELECT RAISE(ABORT, 'settlement journal is append only'); END"
                )
                connection.execute(
                    "CREATE TRIGGER IF NOT EXISTS settlement_events_no_delete "
                    "BEFORE DELETE ON settlement_events BEGIN "
                    "SELECT RAISE(ABORT, 'settlement journal is append only'); END"
                )
                connection.execute(
                    "CREATE TRIGGER IF NOT EXISTS settlement_schema_no_update "
                    "BEFORE UPDATE ON settlement_schema BEGIN "
                    "SELECT RAISE(ABORT, 'settlement schema is immutable'); END"
                )
                connection.execute(
                    "CREATE TRIGGER IF NOT EXISTS settlement_schema_no_delete "
                    "BEFORE DELETE ON settlement_schema BEGIN "
                    "SELECT RAISE(ABORT, 'settlement schema is immutable'); END"
                )
                schema = connection.execute(
                    "SELECT version FROM settlement_schema WHERE singleton=1"
                ).fetchone()
                event_count_row = connection.execute(
                    "SELECT COUNT(*) FROM settlement_events"
                ).fetchone()
                event_count = 0 if event_count_row is None else int(event_count_row[0])
                if schema is None:
                    if existed or event_count or not self._new_session or self._new_values is None:
                        raise LinearSettlementIntegrityError(
                            "existing or incomplete database lacks the settlement schema record"
                        )
                    connection.execute(
                        "INSERT INTO settlement_schema(singleton, version) VALUES (1, ?)",
                        (_EVENT_SCHEMA_VERSION,),
                    )
                    session_id, fixture_id, starting_cash, fee_as_of = self._new_values
                    initial_payload = {
                        "provenance": _INTERNAL_PROVENANCE,
                        "session_id": session_id,
                        "fixture_id": fixture_id,
                        "initial_cash_usdc": _decimal_text(starting_cash),
                        "currency": "USDC",
                        "fee_assumption_as_of_utc": _utc_text(fee_as_of),
                        "fee_schedule_id": self._fee_schedule.schedule_id,
                        "fee_schedule_version": self._fee_schedule.version,
                        "fee_assumption_scope": (
                            "PUBLIC_STANDARD_SCENARIO_ONLY; OWNER_ACCOUNT_TIER_UNVERIFIED"
                        ),
                        "contract_model_id": self._terms.model_id,
                        "contract_truth_pack_sha256": self._terms.truth_pack_sha256,
                        "event_schema_version": _EVENT_SCHEMA_VERSION,
                        "venue_record_type": None,
                    }
                    self._insert_record(
                        connection,
                        sequence=1,
                        command_id="session-open",
                        event_type="OV1_SYNTHETIC_SETTLEMENT_SESSION_OPENED",
                        occurred_at_utc=_utc_text(fee_as_of),
                        payload_json=_canonical_json(initial_payload),
                        previous_hash=_HASH_SEED,
                    )
                elif schema[0] != _EVENT_SCHEMA_VERSION:
                    raise LinearSettlementIntegrityError("unsupported settlement schema version")
                events = self._read_events(connection)
                self._replay(events)
                first = json.loads(events[0].payload_json)
                if (
                    first.get("fee_schedule_id") != self._fee_schedule.schedule_id
                    or first.get("fee_schedule_version") != self._fee_schedule.version
                    or first.get("fee_assumption_scope")
                    != "PUBLIC_STANDARD_SCENARIO_ONLY; OWNER_ACCOUNT_TIER_UNVERIFIED"
                    or first.get("contract_truth_pack_sha256") != self._terms.truth_pack_sha256
                ):
                    raise LinearSettlementIntegrityError(
                        "persisted journal requires its original fee and contract evidence version"
                    )
                if self._new_session and self._new_values is not None:
                    supplied_session, supplied_fixture, supplied_cash, supplied_as_of = self._new_values
                    if (
                        first.get("session_id") != supplied_session
                        or first.get("fixture_id") != supplied_fixture
                        or first.get("initial_cash_usdc") != _decimal_text(supplied_cash)
                        or first.get("fee_assumption_as_of_utc") != _utc_text(supplied_as_of)
                    ):
                        raise LinearSettlementIntegrityError(
                            "new-session parameters do not match existing settlement journal"
                        )
        except LinearSettlementError:
            raise
        except (OSError, sqlite3.Error, TypeError, ValueError) as exc:
            raise LinearSettlementIntegrityError("settlement database initialization failed") from exc

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path, timeout=5.0, isolation_level=None)
        connection.execute("PRAGMA busy_timeout = 5000")
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA synchronous = FULL")
        return connection

    def _read_events(self, connection: sqlite3.Connection) -> tuple[SettlementEvent, ...]:
        try:
            rows = connection.execute(
                "SELECT sequence, command_id, event_type, occurred_at_utc, payload_json, "
                "previous_hash, event_hash FROM settlement_events ORDER BY sequence"
            ).fetchall()
        except sqlite3.Error as exc:
            raise LinearSettlementIntegrityError("settlement event table is unavailable") from exc
        events: list[SettlementEvent] = []
        expected_prev = _HASH_SEED
        for expected_sequence, row in enumerate(rows, start=1):
            sequence, command_id, event_type, occurred_at, payload_json, previous_hash, event_hash = row
            if sequence != expected_sequence or previous_hash != expected_prev:
                raise LinearSettlementIntegrityError("settlement sequence or hash chain is broken")
            _parse_utc(occurred_at)
            try:
                payload = json.loads(payload_json)
            except (json.JSONDecodeError, TypeError) as exc:
                raise LinearSettlementIntegrityError("settlement payload JSON is malformed") from exc
            if _canonical_json(payload) != payload_json or type(payload) is not dict:
                raise LinearSettlementIntegrityError("settlement payload is not canonical JSON")
            calculated = self._event_hash(
                sequence, command_id, event_type, occurred_at, payload_json, previous_hash
            )
            if calculated != event_hash:
                raise LinearSettlementIntegrityError("settlement event hash does not match")
            event = SettlementEvent(
                sequence=sequence,
                command_id=command_id,
                event_type=event_type,
                occurred_at_utc=occurred_at,
                payload_json=payload_json,
                previous_hash=previous_hash,
                event_hash=event_hash,
            )
            events.append(event)
            expected_prev = event_hash
        if not events:
            raise LinearSettlementIntegrityError("settlement journal has no session event")
        return tuple(events)

    @staticmethod
    def _event_hash(
        sequence: int,
        command_id: str,
        event_type: str,
        occurred_at_utc: str,
        payload_json: str,
        previous_hash: str,
    ) -> str:
        content = "\n".join(
            (str(sequence), command_id, event_type, occurred_at_utc, payload_json, previous_hash)
        )
        return _sha256(content.encode("utf-8"))

    def _insert_record(
        self,
        connection: sqlite3.Connection,
        *,
        sequence: int,
        command_id: str,
        event_type: str,
        occurred_at_utc: str,
        payload_json: str,
        previous_hash: str,
    ) -> SettlementEvent:
        event_hash = self._event_hash(
            sequence, command_id, event_type, occurred_at_utc, payload_json, previous_hash
        )
        connection.execute(
            "INSERT INTO settlement_events(sequence, command_id, event_type, occurred_at_utc, "
            "payload_json, previous_hash, event_hash) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                sequence,
                command_id,
                event_type,
                occurred_at_utc,
                payload_json,
                previous_hash,
                event_hash,
            ),
        )
        return SettlementEvent(
            sequence,
            command_id,
            event_type,
            occurred_at_utc,
            payload_json,
            previous_hash,
            event_hash,
        )

    def _append_command(
        self,
        *,
        command_id: str,
        event_type: str,
        occurred_at_utc: datetime,
        payload: Mapping[str, object],
    ) -> SettlementCommandResult:
        _require_identifier(command_id, "command_id")
        _require_utc(occurred_at_utc, "event timestamp")
        payload_json = _canonical_json(dict(payload))
        occurred = _utc_text(occurred_at_utc)
        with self._lock, closing(self._connect()) as connection:
            try:
                connection.execute("BEGIN IMMEDIATE")
                events = self._read_events(connection)
                duplicate = next((event for event in events if event.command_id == command_id), None)
                if duplicate is not None:
                    if (
                        duplicate.event_type != event_type
                        or duplicate.occurred_at_utc != occurred
                        or duplicate.payload_json != payload_json
                    ):
                        raise LinearSettlementDuplicateCommand(
                            "command ID was reused with different settlement content"
                        )
                    connection.execute("COMMIT")
                    return SettlementCommandResult(
                        self._replay(events).freeze(), duplicate, True
                    )
                event = self._create_and_validate_event(
                    connection,
                    events=events,
                    command_id=command_id,
                    event_type=event_type,
                    occurred_at=occurred,
                    payload_json=payload_json,
                )
                connection.execute("COMMIT")
                updated = (*events, event)
                return SettlementCommandResult(
                    self._replay(updated).freeze(), event, False
                )
            except LinearSettlementError:
                if connection.in_transaction:
                    connection.execute("ROLLBACK")
                raise
            except (sqlite3.Error, OSError, TypeError, ValueError) as exc:
                if connection.in_transaction:
                    connection.execute("ROLLBACK")
                raise LinearSettlementIntegrityError(
                    "settlement command was not confirmed durable"
                ) from exc

    def _create_and_validate_event(
        self,
        connection: sqlite3.Connection,
        *,
        events: tuple[SettlementEvent, ...],
        command_id: str,
        event_type: str,
        occurred_at: str,
        payload_json: str,
    ) -> SettlementEvent:
        timestamp = _parse_utc(occurred_at)
        previous_time = _parse_utc(events[-1].occurred_at_utc)
        if timestamp < previous_time:
            raise LinearSettlementSequenceError("settlement event timestamp regressed")
        proposed = SettlementEvent(
            len(events) + 1,
            command_id,
            event_type,
            occurred_at,
            payload_json,
            events[-1].event_hash,
            self._event_hash(
                len(events) + 1,
                command_id,
                event_type,
                occurred_at,
                payload_json,
                events[-1].event_hash,
            ),
        )
        # Validate the complete proposed stream before the insert. Transaction rollback
        # ensures an invalid sequence never becomes visible or durable.
        self._replay((*events, proposed))
        self._insert_record(
            connection,
            sequence=proposed.sequence,
            command_id=command_id,
            event_type=event_type,
            occurred_at_utc=occurred_at,
            payload_json=payload_json,
            previous_hash=events[-1].event_hash,
        )
        return proposed

    def _replay(self, events: tuple[SettlementEvent, ...]) -> _State:
        if not events or events[0].event_type != "OV1_SYNTHETIC_SETTLEMENT_SESSION_OPENED":
            raise LinearSettlementIntegrityError("first record must open the synthetic session")
        first = json.loads(events[0].payload_json)
        _require_payload_provenance(first)
        if (
            first.get("currency") != "USDC"
            or first.get("fee_schedule_id") != self._fee_schedule.schedule_id
            or first.get("fee_schedule_version") != self._fee_schedule.version
            or first.get("fee_assumption_scope")
            != "PUBLIC_STANDARD_SCENARIO_ONLY; OWNER_ACCOUNT_TIER_UNVERIFIED"
            or first.get("contract_model_id") != self._terms.model_id
            or first.get("contract_truth_pack_sha256") != self._terms.truth_pack_sha256
            or first.get("event_schema_version") != _EVENT_SCHEMA_VERSION
        ):
            raise LinearSettlementIntegrityError("session policy or contract identity changed")
        session_id = _require_identifier(first.get("session_id"), "session_id")
        fixture_id = _require_identifier(first.get("fixture_id"), "fixture_id")
        initial_cash = _parse_decimal(first.get("initial_cash_usdc"), "initial_cash_usdc")
        if initial_cash <= 0:
            raise LinearSettlementIntegrityError("initial cash must be positive")
        fee_as_of = _parse_utc(first.get("fee_assumption_as_of_utc"))
        state = _State(
            session_id=session_id,
            fixture_id=fixture_id,
            initial_cash=initial_cash,
            cash=initial_cash,
            option_premium=_ZERO,
            fees=_ZERO,
            realized_future_pnl=_ZERO,
            options={},
            futures=[],
            evidence_by_expiry={},
            settled_expiries=set(),
            last_sequence=1,
            last_hash=events[0].event_hash,
        )
        if events[0].sequence != 1 or events[0].command_id != "session-open":
            raise LinearSettlementIntegrityError("session-open record identity is invalid")
        for event in events[1:]:
            if event.sequence != state.last_sequence + 1:
                raise LinearSettlementIntegrityError("settlement event sequence is not contiguous")
            payload = json.loads(event.payload_json)
            _require_payload_provenance(payload)
            event_time = _parse_utc(event.occurred_at_utc)
            if event_time < _parse_utc(events[event.sequence - 2].occurred_at_utc):
                raise LinearSettlementIntegrityError("settlement event time regressed")
            if event.event_type == _OPTION_OPENED:
                self._replay_option_open(state, payload, event_time)
            elif event.event_type == _FUTURE_OPENED:
                self._replay_future_open(state, payload, event_time)
            elif event.event_type in {_OPTION_CONVERTED, _OPTION_EXPIRED_WORTHLESS, _OPTION_EXPIRED_ATM}:
                self._replay_option_expiry(state, payload, event, fee_as_of)
            elif event.event_type == _FUTURES_CASH_SETTLED:
                self._replay_future_settlement(state, payload, event_time)
            else:
                raise LinearSettlementIntegrityError(
                    f"unsupported normalized settlement event {event.event_type}"
                )
            state.last_sequence = event.sequence
            state.last_hash = event.event_hash
        self._verify_cash_reconciliation(state)
        return state

    def _replay_option_open(
        self, state: _State, payload: Mapping[str, object], occurred_at: datetime
    ) -> None:
        option_id = _require_identifier(payload.get("option_id"), "option_id")
        if option_id in state.options:
            raise LinearSettlementSequenceError("option position was opened more than once")
        option_type = payload.get("option_type")
        if option_type not in ("call", "put"):
            raise LinearSettlementIntegrityError("option type is invalid")
        strike = _parse_positive(payload.get("strike_usdc_per_btc"), "strike")
        quantity = _parse_positive(payload.get("quantity_contracts"), "quantity_contracts")
        quantity_btc = self._quantity_btc(quantity)
        if _parse_decimal(payload.get("quantity_btc"), "quantity_btc") != quantity_btc:
            raise LinearSettlementIntegrityError("contract multiplier reconciliation failed")
        expiry = _parse_utc(payload.get("expiry_utc"))
        _require_daily_expiry(expiry)
        is_daily_expiry = payload.get("is_daily_expiry")
        if type(is_daily_expiry) is not bool:
            raise LinearSettlementIntegrityError("option daily-expiry classification is invalid")
        if occurred_at >= expiry:
            raise LinearSettlementSequenceError("option was opened at or after expiry")
        premium_price = _parse_positive(payload.get("premium_usdc_per_btc"), "premium")
        entry_index = _parse_positive(payload.get("entry_index_usdc_per_btc"), "entry index")
        premium = _multiply(premium_price, quantity_btc)
        if _parse_decimal(payload.get("premium_debit_usdc"), "premium debit") != premium:
            raise LinearSettlementIntegrityError("option premium debit does not reconcile")
        role_text = payload.get("fee_role")
        try:
            role = LiquidityRole(role_text)
        except (TypeError, ValueError) as exc:
            raise LinearSettlementIntegrityError("option fee role is invalid") from exc
        assessment = estimate_option_trading_fee(
            self._fee_schedule,
            as_of_utc=occurred_at,
            side=OrderSide.BUY,
            role=role,
            quantity_btc=quantity_btc,
            execution_price=premium_price,
            underlying_index_price=entry_index,
            instrument_id=f"SYNTHETIC_BTC_USDC_{str(option_type).upper()}_{option_id}",
        )
        fee = assessment.scenario_amount_usdc
        if fee is None or _parse_decimal(payload.get("entry_fee_usdc"), "entry fee") != fee:
            raise LinearSettlementIntegrityError("option entry fee assumption does not reconcile")
        self._require_fee_version(payload, "fee_schedule_id", "fee_schedule_version")
        if payload.get("fee_assumption_scope") != (
            "PUBLIC_STANDARD_SCENARIO_ONLY; OWNER_ACCOUNT_TIER_UNVERIFIED"
        ):
            raise LinearSettlementIntegrityError("option fee scope was not retained")
        if payload.get("fee_assessment_state") != assessment.effectivity_state:
            raise LinearSettlementIntegrityError("option fee effectivity state changed")
        if payload.get("entry_fee_formula") != "MIN(INDEX*QTY*RATE, PREMIUM*CAP)":
            raise LinearSettlementIntegrityError("option entry fee formula is not recognized")
        debit = _add(premium, fee)
        if state.cash < debit:
            raise LinearSettlementInsufficientCash("option premium and fee exceed cash")
        state.cash = _subtract(state.cash, debit)
        state.option_premium = _add(state.option_premium, premium)
        state.fees = _add(state.fees, fee)
        state.options[option_id] = _Option(
            option_id,
            str(option_type),
            strike,
            quantity,
            expiry,
            premium,
            fee,
            is_daily_expiry,
        )

    def _replay_future_open(
        self, state: _State, payload: Mapping[str, object], occurred_at: datetime
    ) -> None:
        future_id = _require_identifier(payload.get("future_id"), "future_id")
        if any(item.future_id == future_id for item in state.futures):
            raise LinearSettlementSequenceError("future position ID was opened more than once")
        quantity = _parse_nonzero(payload.get("signed_quantity_btc"), "signed future quantity")
        entry = _parse_positive(payload.get("entry_price_usdc_per_btc"), "future entry price")
        expiry = _parse_utc(payload.get("expiry_utc"))
        _require_daily_expiry(expiry)
        if occurred_at >= expiry:
            raise LinearSettlementSequenceError("existing future was opened at or after expiry")
        if payload.get("origin") != "PREEXISTING_SYNTHETIC":
            raise LinearSettlementIntegrityError("existing future origin is invalid")
        state.futures.append(
            _Future(future_id, quantity, entry, expiry, "PREEXISTING_SYNTHETIC")
        )

    def _replay_option_expiry(
        self,
        state: _State,
        payload: Mapping[str, object],
        event: SettlementEvent,
        fee_as_of: datetime,
    ) -> None:
        option_id = _require_identifier(payload.get("option_id"), "option_id")
        option = state.options.get(option_id)
        if option is None or option.closed:
            raise LinearSettlementSequenceError("option expiry requires one open option position")
        expiry = _parse_utc(payload.get("expiry_utc"))
        if expiry != option.expiry or _parse_utc(event.occurred_at_utc) != expiry:
            raise LinearSettlementSequenceError("option expiry does not match its contract")
        twap = _twap_from_payload(payload.get("twap"))
        if twap.expiry_utc != expiry or payload.get("twap_evidence_sha256") != twap.evidence_sha256:
            raise LinearSettlementIntegrityError("option expiry TWAP identity does not reconcile")
        prior = state.evidence_by_expiry.get(expiry)
        observed = (twap.evidence_sha256, twap.delivery_price_usdc_per_btc)
        if prior is not None and prior != observed:
            raise LinearSettlementSequenceError("expiry events use inconsistent TWAP evidence")
        state.evidence_by_expiry[expiry] = observed
        delivery_price = twap.delivery_price_usdc_per_btc
        intrinsic = btc_usdc_option_terminal_payoff_usdc(
            option.option_type, delivery_price, option.strike, option.quantity_contracts, self._terms
        )
        if _parse_decimal(payload.get("delivery_price_usdc_per_btc"), "delivery price") != delivery_price:
            raise LinearSettlementIntegrityError("option delivery price does not match TWAP")
        if _parse_decimal(payload.get("intrinsic_usdc"), "intrinsic") != intrinsic:
            raise LinearSettlementIntegrityError("option intrinsic payout does not reconcile")
        if event.event_type == _OPTION_CONVERTED:
            if intrinsic <= 0 or payload.get("is_itm") is not True:
                raise LinearSettlementSequenceError("only an ITM option converts to a future")
            fee_assessment = estimate_option_delivery_fee(
                self._fee_schedule,
                as_of_utc=fee_as_of,
                expiry_utc=expiry,
                quantity_btc=self._quantity_btc(option.quantity_contracts),
                option_price_at_delivery=self._intrinsic_per_btc(
                    option.option_type, delivery_price, option.strike
                ),
                underlying_index_price=delivery_price,
                is_daily_expiry=option.is_daily_expiry,
            )
            fee = fee_assessment.scenario_amount_usdc
            if fee is None or _parse_decimal(payload.get("delivery_fee_usdc"), "delivery fee") != fee:
                raise LinearSettlementIntegrityError("option delivery fee does not reconcile")
            self._require_fee_version(
                payload, "delivery_fee_schedule_id", "delivery_fee_schedule_version"
            )
            if payload.get("fee_assumption_scope") != (
                "PUBLIC_STANDARD_SCENARIO_ONLY; OWNER_ACCOUNT_TIER_UNVERIFIED"
            ):
                raise LinearSettlementIntegrityError("delivery fee scope was not retained")
            if payload.get("delivery_fee_assessment_state") != fee_assessment.effectivity_state:
                raise LinearSettlementIntegrityError("delivery fee effectivity state changed")
            if payload.get("delivery_fee_formula") != (
                "MIN(DELIVERY_INDEX*QTY*RATE, INTRINSIC*CAP)"
            ):
                raise LinearSettlementIntegrityError("option delivery fee formula is not recognized")
            state.cash = _subtract(state.cash, fee)
            state.fees = _add(state.fees, fee)
            sign = _ONE if option.option_type == "call" else Decimal("-1")
            signed_quantity = _multiply(self._quantity_btc(option.quantity_contracts), sign)
            if _parse_decimal(
                payload.get("generated_future_signed_quantity_btc"), "generated future quantity"
            ) != signed_quantity:
                raise LinearSettlementIntegrityError("generated future quantity is inconsistent")
            generated_id = f"option-generated:{option_id}"
            if any(item.future_id == generated_id for item in state.futures):
                raise LinearSettlementSequenceError("option-generated future already exists")
            state.futures.append(
                _Future(
                    generated_id,
                    signed_quantity,
                    option.strike,
                    expiry,
                    "OPTION_GENERATED_SYNTHETIC",
                )
            )
            if _parse_decimal(
                payload.get("future_delivery_fee_usdc"), "generated future delivery fee"
            ) != _ZERO:
                raise LinearSettlementIntegrityError("generated future cannot incur a second fee")
            if payload.get("future_delivery_fee_assumption") != (
                "NO_ADDITIONAL_FEE_FOR_OPTION_GENERATED_FUTURE"
            ):
                raise LinearSettlementIntegrityError("generated future fee exemption was not retained")
            option.closed = True
            option.expiry_event = event.event_type
        else:
            expected_type = (
                _OPTION_EXPIRED_ATM
                if delivery_price == option.strike
                else _OPTION_EXPIRED_WORTHLESS
            )
            if event.event_type != expected_type or intrinsic != 0 or payload.get("is_itm") is not False:
                raise LinearSettlementSequenceError("OTM/ATM expiry event classification is invalid")
            if _parse_decimal(payload.get("delivery_fee_usdc"), "delivery fee") != _ZERO:
                raise LinearSettlementIntegrityError("OTM/ATM option expiry must not charge delivery fee")
            if payload.get("delivery_fee_schedule_id") is not None:
                raise LinearSettlementIntegrityError("OTM/ATM expiry has an inapplicable fee schedule")
            if (
                payload.get("delivery_fee_schedule_version") is not None
                or payload.get("delivery_fee_assessment_state") != "NOT_APPLICABLE"
                or payload.get("delivery_fee_formula") != "NOT_APPLICABLE"
                or payload.get("generated_future_signed_quantity_btc") is not None
                or _parse_decimal(
                    payload.get("future_delivery_fee_usdc"), "generated future delivery fee"
                )
                != _ZERO
            ):
                raise LinearSettlementIntegrityError("OTM/ATM exemption event is inconsistent")
            option.closed = True
            option.expiry_event = event.event_type

    def _replay_future_settlement(
        self, state: _State, payload: Mapping[str, object], occurred_at: datetime
    ) -> None:
        expiry = _parse_utc(payload.get("expiry_utc"))
        _require_daily_expiry(expiry)
        if occurred_at != expiry:
            raise LinearSettlementSequenceError("future settlement must occur at the matching expiry")
        if expiry in state.settled_expiries:
            raise LinearSettlementSequenceError("expiry futures were already cash settled")
        if any(item.expiry == expiry and not item.closed for item in state.options.values()):
            raise LinearSettlementSequenceError("all matching options must expire before futures settle")
        open_futures = [item for item in state.futures if item.expiry == expiry and not item.closed]
        if not open_futures:
            raise LinearSettlementSequenceError("no open matching-expiry future exists")
        twap = _twap_from_payload(payload.get("twap"))
        if twap.expiry_utc != expiry or payload.get("twap_evidence_sha256") != twap.evidence_sha256:
            raise LinearSettlementIntegrityError("future settlement TWAP identity does not reconcile")
        price = twap.delivery_price_usdc_per_btc
        prior = state.evidence_by_expiry.get(expiry)
        if prior is not None and prior != (twap.evidence_sha256, price):
            raise LinearSettlementSequenceError("option and future settlements use different TWAPs")
        if _parse_decimal(payload.get("delivery_price_usdc_per_btc"), "delivery price") != price:
            raise LinearSettlementIntegrityError("future settlement price does not match TWAP")
        if _parse_decimal(payload.get("future_delivery_fee_usdc"), "future delivery fee") != _ZERO:
            raise LinearSettlementIntegrityError("generated future must not incur another delivery fee")
        pnl = _ZERO
        for future in open_futures:
            pnl = _add(
                pnl,
                _multiply(
                    future.signed_quantity_btc,
                    _subtract(price, future.entry_price),
                ),
            )
        if _parse_decimal(payload.get("settlement_cash_pnl_usdc"), "settlement cash PnL") != pnl:
            raise LinearSettlementIntegrityError("expiry future cash PnL does not reconcile")
        if payload.get("future_delivery_fee_assumption") != (
            "NO_ADDITIONAL_FEE_FOR_OPTION_GENERATED_FUTURE"
        ):
            raise LinearSettlementIntegrityError("future fee treatment is not the documented exemption")
        if payload.get("preexisting_future_fee_status") != "NOT_MODELED":
            raise LinearSettlementIntegrityError("preexisting future fee status was not disclosed")
        state.cash = _add(state.cash, pnl)
        state.realized_future_pnl = _add(state.realized_future_pnl, pnl)
        for future in open_futures:
            future.closed = True
        state.evidence_by_expiry[expiry] = (twap.evidence_sha256, price)
        state.settled_expiries.add(expiry)

    def _require_fee_version(
        self, payload: Mapping[str, object], id_key: str, version_key: str
    ) -> None:
        if (
            payload.get(id_key) != self._fee_schedule.schedule_id
            or payload.get(version_key) != self._fee_schedule.version
        ):
            raise LinearSettlementIntegrityError("event fee schedule identity changed")

    def _verify_cash_reconciliation(self, state: _State) -> None:
        expected = _subtract(
            _add(state.initial_cash, state.realized_future_pnl),
            _add(state.option_premium, state.fees),
        )
        if expected != state.cash:
            raise LinearSettlementIntegrityError("USDC cash does not reconcile to journal components")

def make_completed_synthetic_twap(
    expiry_utc: datetime,
    prices_usdc_per_btc: Iterable[Decimal],
) -> CompletedSyntheticDeliveryTwap:
    """Build a complete regular-grid expiry TWAP from synthetic test prices."""

    _require_daily_expiry(expiry_utc)
    values = tuple(islice(iter(prices_usdc_per_btc), _TWAP_SAMPLE_COUNT + 1))
    if len(values) != _TWAP_SAMPLE_COUNT:
        raise LinearSettlementError(
            f"completed expiry TWAP requires exactly {_TWAP_SAMPLE_COUNT} prices"
        )
    start = expiry_utc - timedelta(minutes=30)
    samples = tuple(
        TwapSample(
            start + timedelta(seconds=_TWAP_INTERVAL_SECONDS * index),
            value,
        )
        for index, value in enumerate(values)
    )
    return CompletedSyntheticDeliveryTwap(expiry_utc, samples)


def _twap_from_payload(value: object) -> CompletedSyntheticDeliveryTwap:
    if type(value) is not dict:
        raise LinearSettlementIntegrityError("TWAP evidence payload is missing")
    if (
        value.get("provenance") != _INTERNAL_PROVENANCE
        or value.get("sample_interval_seconds") != _TWAP_INTERVAL_SECONDS
        or value.get("sample_count") != _TWAP_SAMPLE_COUNT
        or type(value.get("samples")) is not list
    ):
        raise LinearSettlementIntegrityError("TWAP evidence metadata is invalid")
    expiry = _parse_utc(value.get("expiry_utc"))
    samples: list[TwapSample] = []
    for item in value["samples"]:
        if type(item) is not dict:
            raise LinearSettlementIntegrityError("TWAP sample is malformed")
        samples.append(
            TwapSample(
                _parse_utc(item.get("timestamp_utc")),
                _parse_positive(item.get("index_price_usdc_per_btc"), "TWAP price"),
            )
        )
    twap = CompletedSyntheticDeliveryTwap(expiry, tuple(samples))
    if (
        _parse_decimal(value.get("delivery_price_usdc_per_btc"), "TWAP mean")
        != twap.delivery_price_usdc_per_btc
        or value.get("evidence_sha256") != twap.evidence_sha256_without_hash
    ):
        raise LinearSettlementIntegrityError("TWAP aggregate or digest does not reconcile")
    return twap


def _settlement_pnl_for_expiry(
    state: LinearSettlementState,
    expiry: datetime,
    twap: CompletedSyntheticDeliveryTwap,
) -> Decimal:
    if twap.expiry_utc != expiry:
        raise LinearSettlementSequenceError("future PnL calculation requires matching expiry TWAP")
    price = twap.delivery_price_usdc_per_btc
    pnl = _ZERO
    for future in state.open_futures:
        if future.expiry_utc == expiry:
            pnl = _add(
                pnl,
                _multiply(
                    future.signed_quantity_btc,
                    _subtract(price, future.entry_price_usdc_per_btc),
                ),
            )
    return pnl


def _require_payload_provenance(payload: Mapping[str, object]) -> None:
    if payload.get("provenance") != _INTERNAL_PROVENANCE or payload.get("venue_record_type") is not None:
        raise LinearSettlementIntegrityError("settlement events must remain synthetic OV1 records")


def _require_daily_expiry(value: datetime) -> None:
    _require_utc(value, "daily expiry")
    if (
        value.hour != _DAILY_EXPIRY_HOUR_UTC
        or value.minute != 0
        or value.second != 0
        or value.microsecond != 0
    ):
        raise LinearSettlementError("synthetic BTC_USDC daily expiry must be 08:00:00 UTC")


def _require_utc(value: object, field_name: str) -> None:
    if type(value) is not datetime:
        raise LinearSettlementError(f"{field_name} must be a datetime")
    offset = value.utcoffset()
    if value.tzinfo is None or offset is None or offset.total_seconds() != 0:
        raise LinearSettlementError(f"{field_name} must be UTC-aware")


def _utc_text(value: datetime) -> str:
    _require_utc(value, "timestamp")
    return value.isoformat().replace("+00:00", "Z")


def _parse_utc(value: object) -> datetime:
    if type(value) is not str:
        raise LinearSettlementIntegrityError("UTC timestamp must be canonical text")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise LinearSettlementIntegrityError("UTC timestamp is malformed") from exc
    _require_utc(parsed, "timestamp")
    if _utc_text(parsed) != value:
        raise LinearSettlementIntegrityError("UTC timestamp is not canonical")
    return parsed


def _require_identifier(value: object, name: str) -> str:
    if type(value) is not str or not value.strip() or len(value) > 200:
        raise LinearSettlementError(f"{name} must be a nonempty string up to 200 characters")
    return value


def _require_positive_decimal(value: object, name: str) -> Decimal:
    if type(value) is not Decimal or not value.is_finite() or value <= 0:
        raise LinearSettlementError(f"{name} must be a positive finite Decimal")
    _decimal_text(value)
    return value


def _require_nonzero_decimal(value: object, name: str) -> Decimal:
    if type(value) is not Decimal or not value.is_finite() or value == 0:
        raise LinearSettlementError(f"{name} must be a nonzero finite Decimal")
    _decimal_text(value)
    return value


def _parse_decimal(value: object, name: str) -> Decimal:
    if type(value) is not str:
        raise LinearSettlementIntegrityError(f"{name} must be Decimal text")
    try:
        parsed = Decimal(value)
    except InvalidOperation as exc:
        raise LinearSettlementIntegrityError(f"{name} is not Decimal text") from exc
    if not parsed.is_finite() or _decimal_text(parsed) != value:
        raise LinearSettlementIntegrityError(f"{name} is not canonical finite Decimal text")
    if len(parsed.as_tuple().digits) > 64 or not -18 <= parsed.as_tuple().exponent <= 18:
        raise LinearSettlementIntegrityError(f"{name} exceeds the bounded Decimal format")
    return parsed


def _parse_positive(value: object, name: str) -> Decimal:
    parsed = _parse_decimal(value, name)
    if parsed <= 0:
        raise LinearSettlementIntegrityError(f"{name} must be positive")
    return parsed


def _parse_nonzero(value: object, name: str) -> Decimal:
    parsed = _parse_decimal(value, name)
    if parsed == 0:
        raise LinearSettlementIntegrityError(f"{name} must be nonzero")
    return parsed


def _decimal_text(value: Decimal) -> str:
    if type(value) is not Decimal or not value.is_finite():
        raise LinearSettlementError("accounting amounts must be finite Decimal values")
    text = format(value, "f")
    if len(value.as_tuple().digits) > 64 or not -18 <= value.as_tuple().exponent <= 18:
        raise LinearSettlementError("accounting Decimal exceeds the bounded numeric format")
    return text


def _add(left: Decimal, right: Decimal) -> Decimal:
    with localcontext() as context:
        context.prec = _PRECISION
        return left + right


def _subtract(left: Decimal, right: Decimal) -> Decimal:
    with localcontext() as context:
        context.prec = _PRECISION
        return left - right


def _multiply(left: Decimal, right: Decimal) -> Decimal:
    with localcontext() as context:
        context.prec = _PRECISION
        return left * right


def _canonical_json(value: object) -> str:
    try:
        return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise LinearSettlementError("settlement record is not canonical JSON") from exc


def _sha256(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()
