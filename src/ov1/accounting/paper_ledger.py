"""Append-only SQLite journal for isolated paper-only option lifecycles."""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import threading
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation, localcontext
from enum import StrEnum
from functools import lru_cache
from pathlib import Path

from ov1.domain.enums import OrderMode, OrderSide
from ov1.execution.economics import (
    FeeSchedule,
    estimate_option_delivery_fee,
    load_public_standard_option_fee_schedule,
)
from ov1.execution.paper import (
    ETH_USDC_OPTIONS_PROBE_STRATEGY_ID,
    PAPER_PROVENANCE_LABELS,
    PAPER_PUBLIC_MARKET_LABEL,
    PAPER_SESSION_PROVENANCE_LABELS,
    SYNTHETIC_ETH_USDC_LONG_CALL_INSTRUMENT,
    SYNTHETIC_FIXTURE_LABEL,
    SYNTHETIC_LONG_CALL_INSTRUMENT,
    SYNTHETIC_LONG_PUT_INSTRUMENT,
    SYNTHETIC_STRATEGY_ID,
    PaperCommand,
    PaperDuplicateCommand,
    PaperGuard,
    PaperInsufficientCash,
    PaperIntentRejected,
    SyntheticBtcUsdcOptionContract,
)
from ov1.quant.valuation.payoff import (
    BtcUsdcOptionContractTerms,
    btc_usdc_option_terminal_payoff_usdc,
    load_btc_usdc_option_contract_terms,
)
from ov1.settlement.linear_usdc import (
    CompletedSyntheticDeliveryTwap,
    LinearSettlementError,
    TwapSample,
)

_GENESIS_HASH = "0" * 64
_SCHEMA_VERSION = 1
_DECIMAL_PRECISION = 256
_PAPER_TABLE = "paper_events"
_SCHEMA_TABLE = "paper_schema"
_OPTION_CONTRACT_KEY = "option_contract"
_EXPIRY_CONVERSION = "PAPER_OPTION_CONVERTED_TO_FUTURE_AT_STRIKE"
_EXPIRY_WORTHLESS = "PAPER_OPTION_EXPIRED_WORTHLESS"
_EXPIRY_ATM = "PAPER_OPTION_EXPIRED_ATM"
_EXPIRY_FUTURE_SETTLED = "PAPER_EXPIRY_FUTURE_CASH_SETTLED"
_ETH_OPTION_EXPIRY_SETTLED = "PAPER_OPTION_EXPIRY_SETTLEMENT"
_PAPER_DECISION = "PAPER_DECISION"
_PAPER_ORDER_STATUS = "PAPER_ORDER_STATUS"
_PAPER_ORDER_OPENED = "PAPER_ORDER_OPENED"
_PAPER_ORDER_EVALUATION = "PAPER_ORDER_EVALUATION"
_EXPIRY_EVENT_TYPES = frozenset(
    {_EXPIRY_CONVERSION, _EXPIRY_WORTHLESS, _EXPIRY_ATM, _EXPIRY_FUTURE_SETTLED}
)
_PAPER_DECISION_ACTIONS = frozenset({"BUY", "HOLD", "CLOSE", "NO_TRADE"})


class PaperJournalError(RuntimeError):
    """Base error for journal reads, validation, and persistence."""


class PaperJournalIntegrityError(PaperJournalError):
    """Raised when a persisted event or the event chain is invalid."""


class PaperPersistenceError(PaperJournalError):
    """Raised when a local journal operation cannot be durably completed."""


class PaperOrderStatus(StrEnum):
    """Durable paper-only order lifecycle states; no venue order is implied."""

    PENDING = "PENDING"
    PARTIALLY_FILLED = "PARTIALLY_FILLED"
    FILLED = "FILLED"
    NO_FILL = "NO_FILL"
    CANCELLED = "CANCELLED"


@dataclass(frozen=True, slots=True)
class PaperOrderRecord:
    order_id: str
    instrument_id: str
    side: OrderSide
    requested_quantity: Decimal
    filled_quantity: Decimal
    reserved_risk_usdc: Decimal
    status: PaperOrderStatus
    source_identity: str
    reason_code: str
    updated_at_utc: str
    fill_intent_id: str | None = None
    limit_price_usdc_per_eth: Decimal | None = None
    reserved_cash_usdc: Decimal = Decimal(0)
    fee_policy_id: str | None = None
    fee_policy_version: str | None = None
    created_market_event_id: str | None = None
    created_market_change_id: int | None = None
    created_market_timestamp_utc: str | None = None
    last_market_event_id: str | None = None
    last_market_change_id: int | None = None
    last_market_timestamp_utc: str | None = None
    last_local_received_at_utc: str | None = None
    last_evaluated_at_utc: str | None = None
    last_evaluation_reserved_cash_allocation_usdc: Decimal = Decimal(0)
    last_evaluation_reserved_risk_allocation_usdc: Decimal = Decimal(0)

    @property
    def remaining_quantity(self) -> Decimal:
        return self.requested_quantity - self.filled_quantity

    @property
    def is_open(self) -> bool:
        return self.status in {PaperOrderStatus.PENDING, PaperOrderStatus.PARTIALLY_FILLED}


@dataclass(frozen=True, slots=True)
class PaperOrderStatusResult:
    state: PaperJournalState
    event: PaperJournalEvent
    already_applied: bool


@dataclass(frozen=True, slots=True)
class PaperOrderOpenResult:
    state: PaperJournalState
    event: PaperJournalEvent
    already_applied: bool


@dataclass(frozen=True, slots=True)
class PaperOptionExpiry:
    """Completed synthetic delivery input for one open PaperJournal option."""

    option_id: str
    twap: CompletedSyntheticDeliveryTwap
    occurred_at_utc: datetime

    def __post_init__(self) -> None:
        PaperJournal._require_identifier(self.option_id, "option_id")
        if type(self.twap) is not CompletedSyntheticDeliveryTwap:
            raise PaperIntentRejected("paper expiry requires a completed synthetic delivery TWAP")
        PaperJournal._require_timestamp(self.occurred_at_utc, "expiry timestamp")
        if self.occurred_at_utc != self.twap.expiry_utc:
            raise PaperIntentRejected("paper expiry timestamp must match the completed TWAP")


@dataclass(frozen=True, slots=True)
class PaperOptionExpiryResult:
    state: PaperJournalState
    events: tuple[PaperJournalEvent, ...]
    already_applied: bool


@dataclass(frozen=True, slots=True)
class PaperDecisionResult:
    state: PaperJournalState
    decision_event: PaperJournalEvent
    fill_event: PaperJournalEvent | None
    already_applied: bool


@dataclass(frozen=True, slots=True)
class PaperOrderMarketEventResult:
    state: PaperJournalState
    evaluation_event: PaperJournalEvent
    decision_event: PaperJournalEvent | None
    fill_event: PaperJournalEvent | None
    status_event: PaperJournalEvent | None
    already_applied: bool


@dataclass(frozen=True, slots=True)
class PaperJournalState:
    session_id: str
    fixture_id: str
    initial_cash: Decimal
    cash_balance: Decimal
    position_quantity: Decimal
    cost_basis: Decimal
    realized_pnl: Decimal
    fees_paid: Decimal
    opened_once: bool
    completed_round_trips: int
    last_sequence: int
    last_hash: str
    last_event_at_utc: str
    option_contract: SyntheticBtcUsdcOptionContract | None = None
    session_opened_at_utc: str = ""
    settlement_identity: str | None = None
    settlement_twap_sha256: str | None = None
    paper_orders: tuple[PaperOrderRecord, ...] = ()
    position_risk_reservation_usdc: Decimal = Decimal(0)

    @property
    def net_pnl_if_flat(self) -> Decimal | None:
        if self.position_quantity != 0:
            return None
        return _exact_subtract(self.cash_balance, self.initial_cash)

    @property
    def equity_usdc(self) -> Decimal | None:
        """Cash is equity only while flat; open-position liquidation is unknown."""
        return self.cash_balance if self.position_quantity == 0 else None

    @property
    def open_paper_orders(self) -> tuple[PaperOrderRecord, ...]:
        return tuple(order for order in self.paper_orders if order.is_open)

    @property
    def reserved_cash_usdc(self) -> Decimal:
        return sum(
            (order.reserved_cash_usdc for order in self.open_paper_orders), Decimal(0)
        )

    @property
    def available_cash_usdc(self) -> Decimal:
        return self.cash_balance - self.reserved_cash_usdc

    @property
    def aggregate_risk_exposure_usdc(self) -> Decimal:
        return self.position_risk_reservation_usdc + sum(
            (order.reserved_risk_usdc for order in self.open_paper_orders), Decimal(0)
        )


@dataclass(frozen=True, slots=True)
class PaperJournalSnapshot:
    """Validated read-only view of a paper journal, or an empty journal store."""

    status: str
    state: PaperJournalState | None
    events: tuple[PaperJournalEvent, ...]


@dataclass(frozen=True, slots=True)
class PaperJournalEvent:
    sequence: int
    session_id: str
    command_id: str
    event_type: str
    occurred_at_utc: str
    payload_json: str
    previous_hash: str
    event_hash: str


class PaperProjectionTransitionStatus(StrEnum):
    COMPLETE = "COMPLETE"
    PENDING = "PENDING"


class PaperJournalProjectionStatus(StrEnum):
    EMPTY = "EMPTY"
    AVAILABLE = "AVAILABLE"
    PENDING = "PENDING"


@dataclass(frozen=True, slots=True)
class PaperJournalEventProjection:
    """Immutable reducer state immediately after one hash-linked journal event."""

    sequence: int
    session_id: str
    command_id: str
    event_type: str
    occurred_at_utc: str
    payload_json: str
    previous_hash: str
    event_hash: str
    source_identity: str | None
    state: PaperJournalState
    transition_status: PaperProjectionTransitionStatus
    non_actionable_reason: str | None

    def __post_init__(self) -> None:
        if type(self.sequence) is not int or self.sequence < 1:
            raise ValueError("projection sequence must be a positive integer")
        if type(self.state) is not PaperJournalState:
            raise TypeError("projection requires an immutable PaperJournalState")
        if type(self.payload_json) is not str:
            raise TypeError("projection event payload must be canonical JSON text")
        if self.state.last_sequence != self.sequence or self.state.last_hash != self.event_hash:
            raise ValueError("projection state does not match its journal event identity")
        if type(self.transition_status) is not PaperProjectionTransitionStatus:
            raise TypeError("projection transition status must use its exact enum")
        if self.transition_status is PaperProjectionTransitionStatus.PENDING:
            if type(self.non_actionable_reason) is not str or not self.non_actionable_reason:
                raise ValueError("pending projection requires a non-actionable reason")
        elif self.non_actionable_reason is not None:
            raise ValueError("complete projection cannot carry a pending reason")

    @property
    def actionable(self) -> bool:
        """Whether this event boundary is complete enough to be an account-state input."""
        return self.transition_status is PaperProjectionTransitionStatus.COMPLETE


@dataclass(frozen=True, slots=True)
class PaperJournalProjectionSnapshot:
    """Read-only per-event projection from the authoritative PaperJournal reducer."""

    status: PaperJournalProjectionStatus
    final_state: PaperJournalState | None
    events: tuple[PaperJournalEventProjection, ...]

    def __post_init__(self) -> None:
        if type(self.status) is not PaperJournalProjectionStatus:
            raise TypeError("projection snapshot status must use its exact enum")
        if type(self.events) is not tuple or any(
            type(event) is not PaperJournalEventProjection for event in self.events
        ):
            raise TypeError("projection events must be an immutable tuple")
        if self.status is PaperJournalProjectionStatus.EMPTY:
            if self.final_state is not None or self.events:
                raise ValueError("empty projection cannot carry journal state or events")
        elif not self.events or self.final_state is None:
            raise ValueError("nonempty projection requires reducer state and events")
        elif self.final_state != self.events[-1].state:
            raise ValueError("final state must equal the last event projection")
        elif (self.status is PaperJournalProjectionStatus.PENDING) != (
            not self.events[-1].actionable
        ):
            raise ValueError("snapshot status must reflect the final event transition")

    @property
    def actionable(self) -> bool:
        return self.status is PaperJournalProjectionStatus.AVAILABLE


@dataclass(frozen=True, slots=True)
class PaperCommandResult:
    state: PaperJournalState
    event: PaperJournalEvent


@dataclass(slots=True)
class _ReplayState:
    session_id: str
    fixture_id: str
    initial_cash: Decimal
    cash_balance: Decimal
    position_quantity: Decimal
    cost_basis: Decimal
    realized_pnl: Decimal
    fees_paid: Decimal
    opened_once: bool
    completed_round_trips: int
    last_sequence: int
    last_hash: str
    last_event_at_utc: str
    option_contract: SyntheticBtcUsdcOptionContract | None
    session_opened_at_utc: str
    settlement_identity: str | None
    settlement_twap_sha256: str | None
    paper_decision_quote_ids: set[str]
    paper_decision_source_identity: str | None
    pending_expiry_identity: str | None = None
    pending_expiry_option_id: str | None = None
    pending_expiry_twap_sha256: str | None = None
    pending_expiry_delivery_price: Decimal | None = None
    pending_expiry_intrinsic: Decimal | None = None
    pending_expiry_fee: Decimal | None = None
    paper_orders: dict[str, PaperOrderRecord] = field(default_factory=dict)
    paper_fill_quantities: dict[str, Decimal] = field(default_factory=dict)
    position_risk_reservation_usdc: Decimal = Decimal(0)

    def freeze(self) -> PaperJournalState:
        return PaperJournalState(
            session_id=self.session_id,
            fixture_id=self.fixture_id,
            initial_cash=self.initial_cash,
            cash_balance=self.cash_balance,
            position_quantity=self.position_quantity,
            cost_basis=self.cost_basis,
            realized_pnl=self.realized_pnl,
            fees_paid=self.fees_paid,
            opened_once=self.opened_once,
            completed_round_trips=self.completed_round_trips,
            last_sequence=self.last_sequence,
            last_hash=self.last_hash,
            last_event_at_utc=self.last_event_at_utc,
            option_contract=self.option_contract,
            session_opened_at_utc=self.session_opened_at_utc,
            settlement_identity=self.settlement_identity,
            settlement_twap_sha256=self.settlement_twap_sha256,
            paper_orders=tuple(
                sorted(self.paper_orders.values(), key=lambda order: order.order_id)
            ),
            position_risk_reservation_usdc=self.position_risk_reservation_usdc,
        )


def _decimal_text(value: Decimal) -> str:
    return format(value, "f")


def _decimal_from_payload(payload: Mapping[str, object], key: str) -> Decimal:
    raw = payload.get(key)
    if type(raw) is not str:
        raise PaperJournalIntegrityError(f"journal field {key} is not decimal text")
    try:
        value = Decimal(raw)
    except InvalidOperation as exc:
        raise PaperJournalIntegrityError(f"journal field {key} is not a Decimal") from exc
    if not value.is_finite() or _decimal_text(value) != raw:
        raise PaperJournalIntegrityError(
            f"journal field {key} is not canonical finite decimal text"
        )
    decimal_tuple = value.as_tuple()
    exponent = decimal_tuple.exponent
    if len(decimal_tuple.digits) > 64 or type(exponent) is not int or not -18 <= exponent <= 18:
        raise PaperJournalIntegrityError(f"journal field {key} exceeds the numeric bound")
    return value


def _exact_product(left: Decimal, right: Decimal) -> Decimal:
    with localcontext() as context:
        context.prec = _DECIMAL_PRECISION
        return left * right


def _exact_add(left: Decimal, right: Decimal) -> Decimal:
    with localcontext() as context:
        context.prec = _DECIMAL_PRECISION
        return left + right


def _exact_subtract(left: Decimal, right: Decimal) -> Decimal:
    with localcontext() as context:
        context.prec = _DECIMAL_PRECISION
        return left - right


def _canonical_json(value: object) -> str:
    try:
        return json.dumps(
            value,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
            allow_nan=False,
        )
    except (TypeError, ValueError) as exc:
        raise PaperJournalIntegrityError("paper journal record is not canonical JSON data") from exc


def _parse_utc_text(value: object) -> datetime:
    if type(value) is not str:
        raise PaperJournalIntegrityError("journal event timestamp is invalid")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise PaperJournalIntegrityError("journal event timestamp is malformed") from exc
    offset = parsed.utcoffset()
    if parsed.tzinfo is None or offset is None or offset.total_seconds() != 0:
        raise PaperJournalIntegrityError("journal event timestamp must be UTC")
    return parsed


@lru_cache(maxsize=1)
def _linear_option_terms() -> BtcUsdcOptionContractTerms:
    truth_path = Path(__file__).resolve().parents[3] / "configs/market_truth/deribit_btc_usdc.yaml"
    return load_btc_usdc_option_contract_terms(truth_path)


@lru_cache(maxsize=1)
def _public_option_fee_schedule() -> FeeSchedule:
    truth_path = Path(__file__).resolve().parents[3] / "configs/market_truth/deribit_btc_usdc.yaml"
    return load_public_standard_option_fee_schedule(truth_path)


def _option_contract_payload(contract: SyntheticBtcUsdcOptionContract) -> dict[str, object]:
    return {
        "expiry_utc": contract.expiry_utc.isoformat(timespec="microseconds").replace(
            "+00:00", "Z"
        ),
        "is_daily_expiry": contract.is_daily_expiry,
        "option_id": contract.option_id,
        "option_type": contract.option_type,
        "strike_usdc_per_btc": _decimal_text(contract.strike_usdc_per_btc),
    }


def _option_contract_from_payload(value: object) -> SyntheticBtcUsdcOptionContract:
    expected = {
        "expiry_utc",
        "is_daily_expiry",
        "option_id",
        "option_type",
        "strike_usdc_per_btc",
    }
    if type(value) is not dict or set(value) != expected:
        raise PaperJournalIntegrityError("synthetic option contract payload shape is invalid")
    if type(value["is_daily_expiry"]) is not bool or type(value["option_type"]) is not str:
        raise PaperJournalIntegrityError("synthetic option contract metadata is invalid")
    try:
        contract = SyntheticBtcUsdcOptionContract(
            option_id=value["option_id"],
            option_type=value["option_type"],  # type: ignore[arg-type]
            strike_usdc_per_btc=_decimal_from_payload(
                {"strike_usdc_per_btc": value["strike_usdc_per_btc"]},
                "strike_usdc_per_btc",
            ),
            expiry_utc=_parse_utc_text(value["expiry_utc"]),
            is_daily_expiry=value["is_daily_expiry"],
        )
    except (TypeError, ValueError, PaperIntentRejected) as exc:
        raise PaperJournalIntegrityError("synthetic option contract terms are invalid") from exc
    return contract


def _twap_from_payload(value: object) -> CompletedSyntheticDeliveryTwap:
    expected = {
        "delivery_price_usdc_per_btc",
        "evidence_sha256",
        "expiry_utc",
        "provenance",
        "sample_count",
        "sample_interval_seconds",
        "samples",
    }
    if type(value) is not dict or set(value) != expected:
        raise PaperJournalIntegrityError("completed synthetic TWAP payload shape is invalid")
    if (
        value.get("provenance") != SYNTHETIC_FIXTURE_LABEL
        or value.get("sample_count") != 450
        or value.get("sample_interval_seconds") != 4
        or type(value.get("samples")) is not list
        or len(value["samples"]) != 450
    ):
        raise PaperJournalIntegrityError("completed synthetic TWAP metadata is invalid")
    samples: list[TwapSample] = []
    for item in value["samples"]:
        if type(item) is not dict or set(item) != {
            "index_price_usdc_per_btc",
            "timestamp_utc",
        }:
            raise PaperJournalIntegrityError("completed synthetic TWAP sample is invalid")
        samples.append(
            TwapSample(
                _parse_utc_text(item["timestamp_utc"]),
                _decimal_from_payload(
                    {"index_price_usdc_per_btc": item["index_price_usdc_per_btc"]},
                    "index_price_usdc_per_btc",
                ),
            )
        )
    try:
        twap = CompletedSyntheticDeliveryTwap(
            _parse_utc_text(value["expiry_utc"]), tuple(samples)
        )
    except (TypeError, ValueError, LinearSettlementError) as exc:
        raise PaperJournalIntegrityError("completed synthetic TWAP grid is invalid") from exc
    mean = _decimal_from_payload(
        {"delivery_price_usdc_per_btc": value["delivery_price_usdc_per_btc"]},
        "delivery_price_usdc_per_btc",
    )
    if mean != twap.delivery_price_usdc_per_btc or value["evidence_sha256"] != twap.evidence_sha256:
        raise PaperJournalIntegrityError("completed synthetic TWAP digest or mean is invalid")
    return twap


def _option_instrument(option_type: str) -> str:
    return SYNTHETIC_LONG_PUT_INSTRUMENT if option_type == "put" else SYNTHETIC_LONG_CALL_INSTRUMENT


def _settlement_identity(session_id: str, option_id: str, expiry_utc: datetime) -> str:
    value = f"{session_id}\0{option_id}\0{expiry_utc.isoformat(timespec='microseconds')}"
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _delivery_fee_for_option(
    state: _ReplayState,
    contract: SyntheticBtcUsdcOptionContract,
    twap: CompletedSyntheticDeliveryTwap,
    quantity_contracts: Decimal,
    intrinsic: Decimal,
) -> tuple[Decimal, str, str, str]:
    terms = _linear_option_terms()
    multiplier = terms.contract_multiplier_btc_per_contract
    quantity_btc = _exact_product(quantity_contracts, multiplier)
    delivery_price = twap.delivery_price_usdc_per_btc
    intrinsic_per_btc = (
        max(delivery_price - contract.strike_usdc_per_btc, Decimal(0))
        if contract.option_type == "call"
        else max(contract.strike_usdc_per_btc - delivery_price, Decimal(0))
    )
    schedule = _public_option_fee_schedule()
    assessment = estimate_option_delivery_fee(
        schedule,
        as_of_utc=_parse_utc_text(state.session_opened_at_utc),
        expiry_utc=contract.expiry_utc,
        quantity_btc=quantity_btc,
        option_price_at_delivery=intrinsic_per_btc,
        underlying_index_price=delivery_price,
        is_daily_expiry=contract.is_daily_expiry,
    )
    if intrinsic <= 0 or assessment.scenario_amount_usdc is None:
        raise PaperIntentRejected("published synthetic delivery-fee scenario is unavailable")
    if assessment.schedule_id is None or assessment.schedule_version is None:
        raise PaperIntentRejected("delivery-fee schedule identity is unavailable")
    return (
        assessment.scenario_amount_usdc,
        assessment.schedule_id,
        assessment.schedule_version,
        assessment.effectivity_state,
    )


class PaperJournal:
    """Replayable single-position journal; no venue adapter or order route exists here."""

    @staticmethod
    def paper_decision_command_id(session_id: str, quote_id: str) -> str:
        return f"{session_id}:decision:{quote_id}"

    def __init__(
        self,
        database_path: Path,
        *,
        session_id: str | None = None,
        fixture_id: str | None = None,
        starting_cash: Decimal | None = None,
        session_provenance_label: str = SYNTHETIC_FIXTURE_LABEL,
    ) -> None:
        self.path = self._validate_database_path(database_path)
        self._lock = threading.RLock()
        supplied = (session_id, fixture_id, starting_cash)
        if any(value is not None for value in supplied) and any(
            value is None for value in supplied
        ):
            raise ValueError("new paper journals require session, fixture, and starting cash")
        if session_id is not None:
            self._require_identifier(session_id, "session_id")
            self._require_identifier(fixture_id, "fixture_id")
            self._require_amount(starting_cash, "starting_cash", allow_zero=False)
        if session_provenance_label not in PAPER_SESSION_PROVENANCE_LABELS:
            raise ValueError("new paper session provenance is unsupported")
        self._initialize(
            session_id=session_id,
            fixture_id=fixture_id,
            starting_cash=starting_cash,
            session_provenance_label=session_provenance_label,
        )

    @classmethod
    def _open_read_only_connection(cls, database_path: Path) -> sqlite3.Connection:
        path = Path(database_path).expanduser()
        try:
            resolved = path.resolve(strict=True)
            if not resolved.is_file():
                raise PaperPersistenceError("paper database is unavailable")
            with resolved.open("rb") as database_file:
                header = database_file.read(20)
            query = "mode=ro"
            if len(header) >= 20 and header[18:20] == b"\x02\x02":
                wal_path = Path(f"{resolved}-wal")
                shm_path = Path(f"{resolved}-shm")
                if wal_path.exists():
                    if not shm_path.exists():
                        raise PaperPersistenceError("paper database is unavailable")
                else:
                    # A checkpointed WAL database can be opened immutable without
                    # creating SQLite sidecars during an otherwise read-only view.
                    query += "&immutable=1"
            return sqlite3.connect(
                f"{resolved.as_uri()}?{query}",
                uri=True,
                timeout=2.0,
                isolation_level=None,
            )
        except PaperJournalError:
            raise
        except (OSError, sqlite3.Error, ValueError) as exc:
            raise PaperPersistenceError("paper database is unavailable") from exc

    @classmethod
    def read_only_snapshot(cls, database_path: Path) -> PaperJournalSnapshot:
        """Read and validate an existing journal without creating or mutating files."""
        connection = cls._open_read_only_connection(database_path)
        try:
            connection.execute("PRAGMA busy_timeout = 2000")
            connection.execute("PRAGMA query_only = ON")
            connection.execute("BEGIN")
            tables = cls._table_names(connection)
            has_schema = _SCHEMA_TABLE in tables
            has_events = _PAPER_TABLE in tables
            if not has_schema and not has_events:
                connection.execute("ROLLBACK")
                return PaperJournalSnapshot(status="EMPTY", state=None, events=())
            if has_schema != has_events:
                raise PaperJournalIntegrityError("paper journal schema is incomplete")

            journal = object.__new__(cls)
            journal._verify_schema(connection)
            replay = journal._replay(connection)
            if replay is None:
                raise PaperJournalIntegrityError("paper journal has no opening event")
            rows = connection.execute(
                "SELECT sequence, command_id, event_type, record_json, "
                "previous_hash, event_hash FROM paper_events ORDER BY sequence"
            ).fetchall()
            events: list[PaperJournalEvent] = []
            for sequence, command_id, event_type, record_json, previous_hash, event_hash in rows:
                record = json.loads(record_json)
                events.append(
                    PaperJournalEvent(
                        sequence=int(sequence),
                        session_id=str(record["session_id"]),
                        command_id=str(command_id),
                        event_type=str(event_type),
                        occurred_at_utc=str(record["occurred_at_utc"]),
                        payload_json=_canonical_json(record["payload"]),
                        previous_hash=str(previous_hash),
                        event_hash=str(event_hash),
                    )
                )
            connection.execute("COMMIT")
            return PaperJournalSnapshot(
                status="AVAILABLE",
                state=replay.freeze(),
                events=tuple(events),
            )
        except PaperJournalError:
            if connection.in_transaction:
                connection.execute("ROLLBACK")
            raise
        except (sqlite3.Error, json.JSONDecodeError, TypeError, ValueError) as exc:
            if connection.in_transaction:
                connection.execute("ROLLBACK")
            raise PaperPersistenceError("paper database could not be read") from exc
        finally:
            connection.close()

    @classmethod
    def read_only_projection(cls, database_path: Path) -> PaperJournalProjectionSnapshot:
        """Replay every event through the canonical reducer and expose pending tails safely.

        Hash, sequence, schema, and reducer violations still raise an integrity error.
        Only a well-formed final decision/fill or ITM settlement transition may be
        returned as PENDING; ordinary state and snapshot reads remain strict.
        """
        connection = cls._open_read_only_connection(database_path)
        try:
            connection.execute("PRAGMA busy_timeout = 2000")
            connection.execute("PRAGMA query_only = ON")
            connection.execute("BEGIN")
            tables = cls._table_names(connection)
            has_schema = _SCHEMA_TABLE in tables
            has_events = _PAPER_TABLE in tables
            if not has_schema and not has_events:
                connection.execute("ROLLBACK")
                return PaperJournalProjectionSnapshot(
                    PaperJournalProjectionStatus.EMPTY, None, ()
                )
            if has_schema != has_events:
                raise PaperJournalIntegrityError("paper journal schema is incomplete")

            journal = object.__new__(cls)
            journal._verify_schema(connection)
            projections: list[PaperJournalEventProjection] = []
            replay = journal._replay(
                connection,
                event_projections=projections,
                allow_pending_tail=True,
            )
            if replay is None:
                raise PaperJournalIntegrityError("paper journal has no opening event")
            projection_tuple = tuple(projections)
            if not projection_tuple:
                raise PaperJournalIntegrityError("paper journal replay produced no event projections")
            status = (
                PaperJournalProjectionStatus.PENDING
                if not projection_tuple[-1].actionable
                else PaperJournalProjectionStatus.AVAILABLE
            )
            final_state = replay.freeze()
            connection.execute("COMMIT")
            return PaperJournalProjectionSnapshot(status, final_state, projection_tuple)
        except PaperJournalError:
            if connection.in_transaction:
                connection.execute("ROLLBACK")
            raise
        except (sqlite3.Error, json.JSONDecodeError, TypeError, ValueError) as exc:
            if connection.in_transaction:
                connection.execute("ROLLBACK")
            raise PaperPersistenceError("paper journal projection could not be read") from exc
        finally:
            connection.close()

    @staticmethod
    def _validate_database_path(database_path: Path) -> Path:
        path = Path(database_path).expanduser()
        if not path.is_absolute():
            raise ValueError("paper database path must be absolute")
        if not path.parent.exists() or not path.parent.is_dir():
            raise ValueError("paper database parent directory must already exist")
        resolved = path.resolve()
        repository_root = Path(__file__).resolve().parents[3]
        if resolved == repository_root or repository_root in resolved.parents:
            raise ValueError("paper database must be outside the repository")
        if resolved.exists() and resolved.is_dir():
            raise ValueError("paper database path must be a file")
        return resolved

    @staticmethod
    def _require_identifier(value: object, name: str) -> None:
        if type(value) is not str or not value.strip() or len(value) > 160:
            raise ValueError(f"{name} must be a nonempty string of at most 160 characters")

    @staticmethod
    def _require_timestamp(value: object, name: str) -> None:
        if type(value) is not datetime:
            raise ValueError(f"{name} must be a datetime")
        offset = value.utcoffset()
        if value.tzinfo is None or offset is None or offset.total_seconds() != 0:
            raise ValueError(f"{name} must be timezone-aware UTC")

    @staticmethod
    def _require_amount(value: object, name: str, *, allow_zero: bool) -> None:
        if type(value) is not Decimal or not value.is_finite():
            raise ValueError(f"{name} must be a finite Decimal")
        if value < 0 or (not allow_zero and value == 0):
            qualifier = "nonnegative" if allow_zero else "positive"
            raise ValueError(f"{name} must be {qualifier}")
        decimal_tuple = value.as_tuple()
        exponent = decimal_tuple.exponent
        if len(decimal_tuple.digits) > 64 or type(exponent) is not int or not -18 <= exponent <= 18:
            raise ValueError(f"{name} exceeds the bounded paper numeric domain")

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        connection = sqlite3.connect(self.path, timeout=2.0, isolation_level=None)
        try:
            connection.execute("PRAGMA busy_timeout = 2000")
            connection.execute("PRAGMA foreign_keys = ON")
            connection.execute("PRAGMA synchronous = FULL")
            yield connection
        finally:
            connection.close()

    @staticmethod
    def _integrity_check(connection: sqlite3.Connection) -> None:
        try:
            row = connection.execute("PRAGMA integrity_check").fetchone()
        except sqlite3.Error as exc:
            raise PaperPersistenceError("paper database integrity could not be checked") from exc
        if row is None or row[0] != "ok":
            raise PaperJournalIntegrityError("paper database failed SQLite integrity_check")

    @staticmethod
    def _table_names(connection: sqlite3.Connection) -> set[str]:
        return {
            str(row[0])
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            ).fetchall()
        }

    def _initialize(
        self,
        *,
        session_id: str | None,
        fixture_id: str | None,
        starting_cash: Decimal | None,
        session_provenance_label: str,
    ) -> None:
        try:
            with self._lock, self._connect() as connection:
                self._integrity_check(connection)
                tables = self._table_names(connection)
                has_schema = _SCHEMA_TABLE in tables
                has_events = _PAPER_TABLE in tables
                if has_schema != has_events:
                    raise PaperJournalIntegrityError("paper journal schema is incomplete")
                if not has_schema:
                    if session_id is None or fixture_id is None or starting_cash is None:
                        raise PaperJournalError(
                            "a new paper journal requires explicit fixture config"
                        )
                    self._create_and_open(
                        connection,
                        session_id=session_id,
                        fixture_id=fixture_id,
                        starting_cash=starting_cash,
                        session_provenance_label=session_provenance_label,
                    )
                    return

                self._verify_schema(connection)
                state = self._replay(connection)
                if state is None:
                    raise PaperJournalIntegrityError("paper journal has no opening event")
                if session_id is not None and (
                    state.session_id != session_id
                    or state.fixture_id != fixture_id
                    or state.initial_cash != starting_cash
                ):
                    raise PaperJournalIntegrityError(
                        "paper database belongs to another fixture session"
                    )
        except PaperJournalError:
            raise
        except sqlite3.Error as exc:
            raise PaperPersistenceError("paper journal could not be initialized") from exc

    def _create_and_open(
        self,
        connection: sqlite3.Connection,
        *,
        session_id: str,
        fixture_id: str,
        starting_cash: Decimal,
        session_provenance_label: str,
    ) -> None:
        connection.execute("BEGIN IMMEDIATE")
        try:
            connection.execute(
                "CREATE TABLE paper_schema (singleton INTEGER PRIMARY KEY CHECK (singleton = 1), "
                "schema_version INTEGER NOT NULL)"
            )
            connection.execute(
                "CREATE TABLE paper_events ("
                "sequence INTEGER PRIMARY KEY, command_id TEXT NOT NULL UNIQUE, "
                "event_type TEXT NOT NULL, record_json TEXT NOT NULL, "
                "previous_hash TEXT NOT NULL, event_hash TEXT NOT NULL)"
            )
            connection.execute(
                "CREATE TRIGGER paper_events_no_update BEFORE UPDATE ON paper_events "
                "BEGIN SELECT RAISE(ABORT, 'paper journal is append only'); END"
            )
            connection.execute(
                "CREATE TRIGGER paper_events_no_delete BEFORE DELETE ON paper_events "
                "BEGIN SELECT RAISE(ABORT, 'paper journal is append only'); END"
            )
            connection.execute(
                "CREATE TRIGGER paper_schema_no_update BEFORE UPDATE ON paper_schema "
                "BEGIN SELECT RAISE(ABORT, 'paper schema is immutable'); END"
            )
            connection.execute(
                "CREATE TRIGGER paper_schema_no_delete BEFORE DELETE ON paper_schema "
                "BEGIN SELECT RAISE(ABORT, 'paper schema is immutable'); END"
            )
            connection.execute(
                "INSERT INTO paper_schema(singleton, schema_version) VALUES (1, ?)",
                (_SCHEMA_VERSION,),
            )
            payload: dict[str, object] = {
                "fixture_id": fixture_id,
                "initial_cash": _decimal_text(starting_cash),
                "provenance": session_provenance_label,
            }
            self._append_record(
                connection,
                session_id=session_id,
                command_id=f"{session_id}:SESSION_OPENED",
                event_type="SESSION_OPENED",
                occurred_at_utc=datetime.now(UTC),
                payload=payload,
                previous_hash=_GENESIS_HASH,
                sequence=1,
            )
            connection.execute("COMMIT")
        except Exception:
            if connection.in_transaction:
                connection.execute("ROLLBACK")
            raise

    def _verify_schema(self, connection: sqlite3.Connection) -> None:
        expected = {
            _SCHEMA_TABLE: ("singleton", "schema_version"),
            _PAPER_TABLE: (
                "sequence",
                "command_id",
                "event_type",
                "record_json",
                "previous_hash",
                "event_hash",
            ),
        }
        for table, columns in expected.items():
            actual = tuple(str(row[1]) for row in connection.execute(f"PRAGMA table_info({table})"))
            if actual != columns:
                raise PaperJournalIntegrityError(f"paper table {table} has an unexpected schema")
        schema_rows = connection.execute(
            "SELECT singleton, schema_version FROM paper_schema"
        ).fetchall()
        if schema_rows != [(1, _SCHEMA_VERSION)]:
            raise PaperJournalIntegrityError("paper schema version marker is invalid")
        trigger_names = {
            str(row[0])
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'trigger'"
            ).fetchall()
        }
        required_triggers = {
            "paper_events_no_update",
            "paper_events_no_delete",
            "paper_schema_no_update",
            "paper_schema_no_delete",
        }
        if not required_triggers.issubset(trigger_names):
            raise PaperJournalIntegrityError("paper journal append-only triggers are missing")

    def _append_record(
        self,
        connection: sqlite3.Connection,
        *,
        session_id: str,
        command_id: str,
        event_type: str,
        occurred_at_utc: datetime,
        payload: dict[str, object],
        previous_hash: str,
        sequence: int,
    ) -> PaperJournalEvent:
        _parse_utc_text(occurred_at_utc.isoformat())
        occurred_text = occurred_at_utc.isoformat(timespec="microseconds").replace("+00:00", "Z")
        record = {
            "command_id": command_id,
            "event_type": event_type,
            "occurred_at_utc": occurred_text,
            "payload": payload,
            "sequence": sequence,
            "session_id": session_id,
        }
        record_json = _canonical_json(record)
        event_hash = hashlib.sha256(
            bytes.fromhex(previous_hash) + record_json.encode("utf-8")
        ).hexdigest()
        connection.execute(
            "INSERT INTO paper_events(sequence, command_id, event_type, record_json, "
            "previous_hash, event_hash) VALUES (?, ?, ?, ?, ?, ?)",
            (sequence, command_id, event_type, record_json, previous_hash, event_hash),
        )
        return PaperJournalEvent(
            sequence=sequence,
            session_id=session_id,
            command_id=command_id,
            event_type=event_type,
            occurred_at_utc=occurred_text,
            payload_json=_canonical_json(payload),
            previous_hash=previous_hash,
            event_hash=event_hash,
        )

    def _replay(
        self,
        connection: sqlite3.Connection,
        *,
        event_projections: list[PaperJournalEventProjection] | None = None,
        allow_pending_tail: bool = False,
    ) -> _ReplayState | None:
        if allow_pending_tail and event_projections is None:
            raise ValueError("pending journal tails may be exposed only with event projections")
        self._integrity_check(connection)
        rows = connection.execute(
            "SELECT sequence, command_id, event_type, record_json, previous_hash, event_hash "
            "FROM paper_events ORDER BY sequence"
        ).fetchall()
        replay: _ReplayState | None = None
        expected_hash = _GENESIS_HASH
        previous_time: datetime | None = None
        seen_commands: set[str] = set()
        pending_decision_fill: tuple[str, str, str] | None = None
        for expected_sequence, row in enumerate(rows, start=1):
            sequence, command_id, event_type, record_json, previous_hash, event_hash = row
            if sequence != expected_sequence:
                raise PaperJournalIntegrityError("paper journal sequence is not contiguous")
            if type(command_id) is not str or not command_id or type(event_type) is not str:
                raise PaperJournalIntegrityError("paper journal command identity is invalid")
            if command_id in seen_commands:
                raise PaperJournalIntegrityError("paper journal contains duplicate command IDs")
            seen_commands.add(str(command_id))
            for value in (previous_hash, event_hash):
                if (
                    type(value) is not str
                    or len(value) != 64
                    or any(character not in "0123456789abcdef" for character in value)
                ):
                    raise PaperJournalIntegrityError("paper journal hash encoding is invalid")
            if previous_hash != expected_hash:
                raise PaperJournalIntegrityError("paper journal hash chain is broken")
            if type(record_json) is not str:
                raise PaperJournalIntegrityError("paper journal record is not text")
            try:
                record = json.loads(record_json)
            except (json.JSONDecodeError, TypeError) as exc:
                raise PaperJournalIntegrityError("paper journal record JSON is malformed") from exc
            if type(record) is not dict or _canonical_json(record) != record_json:
                raise PaperJournalIntegrityError("paper journal record is not canonical JSON")
            if set(record) != {
                "command_id",
                "event_type",
                "occurred_at_utc",
                "payload",
                "sequence",
                "session_id",
            }:
                raise PaperJournalIntegrityError("paper journal record shape is invalid")
            if (
                record["sequence"] != expected_sequence
                or record["command_id"] != command_id
                or record["event_type"] != event_type
            ):
                raise PaperJournalIntegrityError("paper journal columns do not match record")
            if type(record["session_id"]) is not str or type(record["payload"]) is not dict:
                raise PaperJournalIntegrityError("paper journal session or payload is invalid")
            calculated_hash = hashlib.sha256(
                bytes.fromhex(expected_hash) + record_json.encode("utf-8")
            ).hexdigest()
            if event_hash != calculated_hash:
                raise PaperJournalIntegrityError("paper journal event hash does not match")
            event_time = _parse_utc_text(record["occurred_at_utc"])
            if previous_time is not None and event_time < previous_time:
                raise PaperJournalIntegrityError("paper journal event time regressed")
            previous_time = event_time
            if pending_decision_fill is not None:
                expected_type, expected_command_id, expected_time = pending_decision_fill
                if (
                    event_type != expected_type
                    or command_id != expected_command_id
                    or record["occurred_at_utc"] != expected_time
                ):
                    raise PaperJournalIntegrityError(
                        "paper decision is not followed by its exact fill event"
                    )
                pending_decision_fill = None
            if event_type == _PAPER_DECISION:
                action = record["payload"].get("action")
                if action in {"BUY", "CLOSE"}:
                    execution_kind = record["payload"].get("execution_kind")
                    expected_type = (
                        "PAPER_BUY_OPEN"
                        if action == "BUY"
                        else _ETH_OPTION_EXPIRY_SETTLED
                        if execution_kind == "OPTION_EXPIRY_SETTLEMENT"
                        else "PAPER_SELL_CLOSE"
                    )
                    pending_decision_fill = (
                        expected_type,
                        str(record["payload"].get("fill_command_id")),
                        str(record["occurred_at_utc"]),
                    )
            event_payload = record["payload"]
            projection_source_identity = event_payload.get("source_identity")
            if event_type in {
                "PAPER_BUY_OPEN",
                "PAPER_SELL_CLOSE",
                _ETH_OPTION_EXPIRY_SETTLED,
            } and replay is not None:
                projection_source_identity = replay.paper_decision_source_identity
            if event_type in _EXPIRY_EVENT_TYPES:
                projection_source_identity = event_payload.get("settlement_identity")
            replay = self._apply_record(
                replay,
                sequence=expected_sequence,
                command_id=str(command_id),
                session_id=record["session_id"],
                event_type=event_type,
                occurred_at_utc=str(record["occurred_at_utc"]),
                payload=record["payload"],
                event_hash=str(event_hash),
            )
            if event_projections is not None:
                pending_reason = (
                    "DECISION_REQUIRES_EXACT_FILL"
                    if pending_decision_fill is not None
                    else "ITM_EXPIRY_REQUIRES_FUTURE_CASH_SETTLEMENT"
                    if replay.pending_expiry_identity is not None
                    else None
                )
                event_projections.append(
                    PaperJournalEventProjection(
                        sequence=expected_sequence,
                        session_id=str(record["session_id"]),
                        command_id=str(command_id),
                        event_type=str(event_type),
                        occurred_at_utc=str(record["occurred_at_utc"]),
                        payload_json=_canonical_json(event_payload),
                        previous_hash=str(previous_hash),
                        event_hash=str(event_hash),
                        source_identity=(
                            projection_source_identity
                            if type(projection_source_identity) is str
                            else None
                        ),
                        state=replay.freeze(),
                        transition_status=(
                            PaperProjectionTransitionStatus.PENDING
                            if pending_reason is not None
                            else PaperProjectionTransitionStatus.COMPLETE
                        ),
                        non_actionable_reason=pending_reason,
                    )
                )
            expected_hash = str(event_hash)
        if pending_decision_fill is not None and not allow_pending_tail:
            raise PaperJournalIntegrityError("paper decision journal is missing its fill event")
        if (
            replay is not None
            and replay.pending_expiry_identity is not None
            and not allow_pending_tail
        ):
            raise PaperJournalIntegrityError("paper journal ends with an incomplete expiry sequence")
        return replay

    def _apply_record(
        self,
        state: _ReplayState | None,
        *,
        sequence: int,
        command_id: str,
        session_id: str,
        event_type: str,
        occurred_at_utc: str,
        payload: dict[str, object],
        event_hash: str,
    ) -> _ReplayState:
        if state is None:
            if sequence != 1 or event_type != "SESSION_OPENED":
                raise PaperJournalIntegrityError("paper journal must begin with SESSION_OPENED")
            if set(payload) != {"fixture_id", "initial_cash", "provenance"}:
                raise PaperJournalIntegrityError("paper opening payload shape is invalid")
            fixture_id = payload.get("fixture_id")
            if type(fixture_id) is not str or not fixture_id:
                raise PaperJournalIntegrityError("paper fixture identity is invalid")
            if payload.get("provenance") not in PAPER_SESSION_PROVENANCE_LABELS:
                raise PaperJournalIntegrityError("paper session provenance is unsupported")
            initial_cash = _decimal_from_payload(payload, "initial_cash")
            if initial_cash <= 0:
                raise PaperJournalIntegrityError("paper opening cash must be positive")
            return _ReplayState(
                session_id=session_id,
                fixture_id=fixture_id,
                initial_cash=initial_cash,
                cash_balance=initial_cash,
                position_quantity=Decimal(0),
                cost_basis=Decimal(0),
                realized_pnl=Decimal(0),
                fees_paid=Decimal(0),
                opened_once=False,
                completed_round_trips=0,
                last_sequence=sequence,
                last_hash=event_hash,
                last_event_at_utc=occurred_at_utc,
                option_contract=None,
                session_opened_at_utc=occurred_at_utc,
                settlement_identity=None,
                settlement_twap_sha256=None,
                paper_decision_quote_ids=set(),
                paper_decision_source_identity=None,
            )

        if session_id != state.session_id:
            raise PaperJournalIntegrityError("paper journal mixes session identities")
        if event_type in _EXPIRY_EVENT_TYPES:
            self._apply_expiry_record(
                state,
                event_type=event_type,
                occurred_at_utc=occurred_at_utc,
                payload=payload,
            )
            state.last_sequence = sequence
            state.last_hash = event_hash
            state.last_event_at_utc = occurred_at_utc
            return state
        if event_type == _PAPER_ORDER_STATUS:
            self._apply_paper_order_status(
                state,
                session_id=session_id,
                command_id=command_id,
                occurred_at_utc=occurred_at_utc,
                payload=payload,
            )
            state.last_sequence = sequence
            state.last_hash = event_hash
            state.last_event_at_utc = occurred_at_utc
            return state
        if event_type == _PAPER_ORDER_OPENED:
            self._apply_paper_order_opened(
                state,
                occurred_at_utc=occurred_at_utc,
                payload=payload,
            )
            state.last_sequence = sequence
            state.last_hash = event_hash
            state.last_event_at_utc = occurred_at_utc
            return state
        if event_type == _PAPER_ORDER_EVALUATION:
            self._apply_paper_order_evaluation(
                state,
                session_id=session_id,
                command_id=command_id,
                occurred_at_utc=occurred_at_utc,
                payload=payload,
            )
            state.last_sequence = sequence
            state.last_hash = event_hash
            state.last_event_at_utc = occurred_at_utc
            return state
        if event_type == _PAPER_DECISION:
            payload_keys = {
                "action",
                "fill_command_id",
                "fixture_id",
                "provenance",
                "quote_id",
                "reason_code",
                "source_identity",
            }
            optional_decision_keys = {"execution_kind", "decision_evidence_sha256"}
            if not payload_keys <= set(payload) or not set(payload) - payload_keys <= optional_decision_keys:
                raise PaperJournalIntegrityError("paper decision payload shape is invalid")
            action = payload.get("action")
            quote_id = payload.get("quote_id")
            reason_code = payload.get("reason_code")
            source_identity = payload.get("source_identity")
            fill_command_id = payload.get("fill_command_id")
            decision_evidence_sha = payload.get("decision_evidence_sha256")
            if (
                type(action) is not str
                or action not in _PAPER_DECISION_ACTIONS
                or type(quote_id) is not str
                or re.fullmatch(r"[A-Za-z0-9_-]{1,80}", quote_id) is None
                or type(reason_code) is not str
                or not reason_code
                or len(reason_code) > 160
                or type(source_identity) is not str
                or re.fullmatch(r"[0-9a-f]{64}", source_identity) is None
                or payload.get("fixture_id") != state.fixture_id
                or payload.get("provenance") not in PAPER_PROVENANCE_LABELS
                or (
                    "execution_kind" in payload
                    and payload.get("execution_kind") != "OPTION_EXPIRY_SETTLEMENT"
                )
                or (
                    "decision_evidence_sha256" in payload
                    and (
                        type(decision_evidence_sha) is not str
                        or re.fullmatch(r"[0-9a-f]{64}", decision_evidence_sha) is None
                    )
                )
                or command_id != self.paper_decision_command_id(session_id, quote_id)
                or quote_id in state.paper_decision_quote_ids
            ):
                raise PaperJournalIntegrityError("paper decision identity or provenance is invalid")
            requires_fill = action in {"BUY", "CLOSE"}
            if requires_fill:
                if type(fill_command_id) is not str or not fill_command_id:
                    raise PaperJournalIntegrityError("exposure decision must reference its fill")
                if "execution_kind" in payload and action != "CLOSE":
                    raise PaperJournalIntegrityError("expiry settlement decision must close a position")
            elif fill_command_id is not None:
                raise PaperJournalIntegrityError("non-exposure decision cannot reference a fill")
            elif "execution_kind" in payload:
                raise PaperJournalIntegrityError("non-fill decision cannot name an execution kind")
            if (
                state.paper_decision_source_identity is not None
                and state.paper_decision_source_identity != source_identity
            ):
                raise PaperJournalIntegrityError("paper decision source identity changed")
            state.paper_decision_quote_ids.add(quote_id)
            state.paper_decision_source_identity = source_identity
            state.last_sequence = sequence
            state.last_hash = event_hash
            state.last_event_at_utc = occurred_at_utc
            return state
        required = {
            "cash_delta",
            "fee",
            "fill_id",
            "fixture_id",
            "instrument",
            "intent_id",
            "mode",
            "position_delta",
            "price",
            "provenance",
            "quantity",
            "realized_pnl_delta",
            "side",
            "strategy_id",
        }
        payload_keys = set(payload)
        optional_keys = {
            _OPTION_CONTRACT_KEY,
            "execution_kind",
            "evidence_sha256",
            "paper_order_id",
            "risk_reservation_usdc",
        }
        if not required <= payload_keys or not payload_keys - required <= optional_keys:
            raise PaperJournalIntegrityError("paper command payload shape is invalid")
        if payload.get("fixture_id") != state.fixture_id:
            raise PaperJournalIntegrityError("paper command fixture identity changed")
        if (
            payload.get("instrument") not in {
                SYNTHETIC_LONG_CALL_INSTRUMENT,
                SYNTHETIC_LONG_PUT_INSTRUMENT,
                SYNTHETIC_ETH_USDC_LONG_CALL_INSTRUMENT,
            }
            or payload.get("mode") != OrderMode.PAPER.value
            or payload.get("provenance") not in PAPER_PROVENANCE_LABELS
        ):
            raise PaperJournalIntegrityError("paper command escaped the paper-only contract")
        instrument = payload.get("instrument")
        expected_public = instrument == SYNTHETIC_ETH_USDC_LONG_CALL_INSTRUMENT
        if (
            payload.get("strategy_id")
            != (ETH_USDC_OPTIONS_PROBE_STRATEGY_ID if expected_public else SYNTHETIC_STRATEGY_ID)
            or payload.get("provenance")
            != (PAPER_PUBLIC_MARKET_LABEL if expected_public else SYNTHETIC_FIXTURE_LABEL)
        ):
            raise PaperJournalIntegrityError("paper command product provenance or strategy differs")
        execution_kind = payload.get("execution_kind", "MARKET")
        if execution_kind not in {"MARKET", "OPTION_EXPIRY_SETTLEMENT"}:
            raise PaperJournalIntegrityError("paper command execution kind is invalid")
        if (event_type == _ETH_OPTION_EXPIRY_SETTLED) != (
            execution_kind == "OPTION_EXPIRY_SETTLEMENT"
        ):
            raise PaperJournalIntegrityError("expiry event and execution kind do not match")
        evidence_sha256 = payload.get("evidence_sha256")
        if evidence_sha256 is not None and (
            type(evidence_sha256) is not str
            or re.fullmatch(r"[0-9a-f]{64}", evidence_sha256) is None
        ):
            raise PaperJournalIntegrityError("paper fill evidence hash is invalid")
        if expected_public and evidence_sha256 is None:
            raise PaperJournalIntegrityError("ETH paper cashflows require a hash-bound market receipt")
        if event_type == _ETH_OPTION_EXPIRY_SETTLED and evidence_sha256 is None:
            raise PaperJournalIntegrityError("expiry settlement requires a hash-bound receipt")
        risk_reservation = payload.get("risk_reservation_usdc")
        if expected_public and risk_reservation is None:
            raise PaperJournalIntegrityError("ETH paper cashflows require a risk reservation record")
        if risk_reservation is not None:
            reserved = _decimal_from_payload(payload, "risk_reservation_usdc")
            if reserved < 0 or (event_type != "PAPER_BUY_OPEN" and reserved != 0) or reserved > Decimal("5"):
                raise PaperJournalIntegrityError("paper risk reservation does not reconcile")
        contract = (
            _option_contract_from_payload(payload[_OPTION_CONTRACT_KEY])
            if _OPTION_CONTRACT_KEY in payload
            else None
        )
        if contract is not None:
            if instrument != _option_instrument(contract.option_type):
                raise PaperJournalIntegrityError("paper instrument and option type do not match")
        elif instrument not in {
            SYNTHETIC_LONG_CALL_INSTRUMENT,
            SYNTHETIC_ETH_USDC_LONG_CALL_INSTRUMENT,
        }:
            raise PaperJournalIntegrityError("put paper events require explicit contract terms")
        for key in ("fill_id", "intent_id"):
            if type(payload.get(key)) is not str or not payload[key]:
                raise PaperJournalIntegrityError(f"paper command {key} is invalid")
        quantity = _decimal_from_payload(payload, "quantity")
        price = _decimal_from_payload(payload, "price")
        fee = _decimal_from_payload(payload, "fee")
        cash_delta = _decimal_from_payload(payload, "cash_delta")
        position_delta = _decimal_from_payload(payload, "position_delta")
        realized_delta = _decimal_from_payload(payload, "realized_pnl_delta")
        if (
            quantity <= 0
            or (price < 0 or (price == 0 and event_type != _ETH_OPTION_EXPIRY_SETTLED))
            or fee < 0
        ):
            raise PaperJournalIntegrityError("paper fill amounts are outside their valid domain")

        with localcontext() as context:
            context.prec = _DECIMAL_PRECISION
            notional = quantity * price
            if event_type == "PAPER_BUY_OPEN":
                paper_order_id = payload.get("paper_order_id")
                linked_order = (
                    state.paper_orders.get(paper_order_id)
                    if type(paper_order_id) is str
                    else None
                )
                linked_fill = linked_order is not None and linked_order.is_open
                if (
                    payload.get("side") != OrderSide.BUY.value
                    or state.pending_expiry_identity is not None
                ):
                    raise PaperJournalIntegrityError(
                        "paper journal contains an invalid opening buy"
                    )
                if linked_fill:
                    if (
                        linked_order is None
                        or linked_order.side is not OrderSide.BUY
                        or state.position_quantity + quantity > linked_order.requested_quantity
                        or notional + fee
                        > linked_order.last_evaluation_reserved_cash_allocation_usdc
                        or "risk_reservation_usdc" not in payload
                        or _decimal_from_payload(payload, "risk_reservation_usdc")
                        != linked_order.last_evaluation_reserved_risk_allocation_usdc
                        or state.position_quantity > 0
                        and contract != state.option_contract
                    ):
                        raise PaperJournalIntegrityError(
                            "linked paper fill exceeds or changes its open order"
                        )
                elif state.opened_once or state.position_quantity != 0:
                    raise PaperJournalIntegrityError(
                        "paper journal contains an invalid additional opening buy"
                    )
                expected_cash_delta = -(notional + fee)
                if cash_delta != expected_cash_delta or position_delta != quantity:
                    raise PaperJournalIntegrityError("paper buy ledger arithmetic is inconsistent")
                if realized_delta != 0 or state.cash_balance + cash_delta < 0:
                    raise PaperJournalIntegrityError("paper buy cash or P&L invariant failed")
                state.cash_balance += cash_delta
                state.position_quantity += quantity
                state.cost_basis += notional + fee
                state.fees_paid += fee
                state.opened_once = True
                if contract is not None:
                    if contract.expiry_utc <= _parse_utc_text(occurred_at_utc):
                        raise PaperJournalIntegrityError("paper option entry is not before expiry")
                    state.option_contract = contract
            elif event_type in {"PAPER_SELL_CLOSE", _ETH_OPTION_EXPIRY_SETTLED}:
                if (
                    payload.get("side") != OrderSide.SELL.value
                    or not state.opened_once
                    or state.position_quantity <= 0
                    or quantity != state.position_quantity
                    or state.pending_expiry_identity is not None
                ):
                    raise PaperJournalIntegrityError("paper journal contains an invalid close")
                if event_type == _ETH_OPTION_EXPIRY_SETTLED and (
                    instrument != SYNTHETIC_ETH_USDC_LONG_CALL_INSTRUMENT
                    or payload.get("side") != OrderSide.SELL.value
                ):
                    raise PaperJournalIntegrityError("expiry settlement is not a long ETH call close")
                if contract != state.option_contract:
                    raise PaperJournalIntegrityError("paper close contract differs from open position")
                if state.option_contract is not None and instrument != _option_instrument(
                    state.option_contract.option_type
                ):
                    raise PaperJournalIntegrityError("paper close instrument differs from open option")
                expected_cash_delta = notional - fee
                expected_realized = expected_cash_delta - state.cost_basis
                if cash_delta != expected_cash_delta or position_delta != -quantity:
                    raise PaperJournalIntegrityError("paper sell ledger arithmetic is inconsistent")
                if realized_delta != expected_realized or state.cash_balance + cash_delta < 0:
                    raise PaperJournalIntegrityError("paper close cash or P&L invariant failed")
                state.cash_balance += cash_delta
                state.position_quantity = Decimal(0)
                state.cost_basis = Decimal(0)
                state.realized_pnl += realized_delta
                state.fees_paid += fee
                state.completed_round_trips += 1
                state.option_contract = None
            else:
                raise PaperJournalIntegrityError("paper journal contains an unknown event type")
        state.last_sequence = sequence
        state.last_hash = event_hash
        state.last_event_at_utc = occurred_at_utc
        fill_intent_id = payload.get("intent_id")
        if type(fill_intent_id) is str:
            linked_order_id = payload.get("paper_order_id")
            fill_key = linked_order_id if type(linked_order_id) is str else fill_intent_id
            state.paper_fill_quantities[fill_key] = state.paper_fill_quantities.get(
                fill_key, Decimal(0)
            ) + quantity
        if event_type == "PAPER_BUY_OPEN":
            fill_risk = (
                _decimal_from_payload(payload, "risk_reservation_usdc")
                if "risk_reservation_usdc" in payload
                else Decimal(0)
            )
            state.position_risk_reservation_usdc = (
                state.position_risk_reservation_usdc + fill_risk
                if type(payload.get("paper_order_id")) is str
                else fill_risk
            )
            open_order_risk = sum(
                (item.reserved_risk_usdc for item in state.paper_orders.values() if item.is_open),
                Decimal(0),
            )
            if state.position_risk_reservation_usdc + open_order_risk > Decimal("5"):
                raise PaperJournalIntegrityError("aggregate paper risk reservation exceeds 5 USDC")
        elif event_type in {"PAPER_SELL_CLOSE", _ETH_OPTION_EXPIRY_SETTLED}:
            state.position_risk_reservation_usdc = Decimal(0)
        return state

    def _apply_paper_order_opened(
        self,
        state: _ReplayState,
        *,
        occurred_at_utc: str,
        payload: dict[str, object],
    ) -> None:
        required = {
            "created_market_change_id",
            "created_market_event_id",
            "created_market_timestamp_utc",
            "fee_policy_id",
            "fee_policy_version",
            "instrument_id",
            "limit_price_usdc_per_eth",
            "order_id",
            "reason_code",
            "requested_quantity",
            "reserved_cash_usdc",
            "reserved_risk_usdc",
            "side",
            "source_identity",
        }
        if set(payload) != required:
            raise PaperJournalIntegrityError("paper order opening payload shape is invalid")
        order_id = payload["order_id"]
        event_id = payload["created_market_event_id"]
        instrument_id = payload["instrument_id"]
        reason_code = payload["reason_code"]
        source_identity = payload["source_identity"]
        fee_policy_id = payload["fee_policy_id"]
        fee_policy_version = payload["fee_policy_version"]
        change_id = payload["created_market_change_id"]
        if (
            type(order_id) is not str
            or re.fullmatch(r"[A-Za-z0-9_.:-]{1,160}", order_id) is None
            or type(event_id) is not str
            or re.fullmatch(r"[0-9a-f]{64}", event_id) is None
            or type(instrument_id) is not str
            or not instrument_id.startswith("ETH_USDC-")
            or type(reason_code) is not str
            or not reason_code
            or len(reason_code) > 160
            or type(source_identity) is not str
            or re.fullmatch(r"[0-9a-f]{64}", source_identity) is None
            or type(fee_policy_id) is not str
            or not fee_policy_id
            or len(fee_policy_id) > 160
            or type(fee_policy_version) is not str
            or not fee_policy_version
            or len(fee_policy_version) > 80
            or type(change_id) is not int
            or change_id <= 0
        ):
            raise PaperJournalIntegrityError("paper order opening identity is invalid")
        side_value = payload["side"]
        if not isinstance(side_value, str):
            raise PaperJournalIntegrityError("paper order opening side is invalid")
        try:
            side = OrderSide(side_value)
        except (TypeError, ValueError) as exc:
            raise PaperJournalIntegrityError("paper order opening side is invalid") from exc
        requested = _decimal_from_payload(payload, "requested_quantity")
        limit_price_raw = payload["limit_price_usdc_per_eth"]
        if limit_price_raw is not None and type(limit_price_raw) is not str:
            raise PaperJournalIntegrityError("paper order price must be canonical decimal text or null")
        limit_price = (
            _decimal_from_payload(payload, "limit_price_usdc_per_eth")
            if type(limit_price_raw) is str
            else None
        )
        reserved_cash = _decimal_from_payload(payload, "reserved_cash_usdc")
        reserved_risk = _decimal_from_payload(payload, "reserved_risk_usdc")
        market_timestamp = payload["created_market_timestamp_utc"]
        if not isinstance(market_timestamp, str):
            raise PaperJournalIntegrityError(
                "paper order market timestamp must be canonical UTC text"
            )
        common_invalid = (
            requested <= 0
            or reserved_cash < 0
            or reserved_risk < 0
            or reserved_risk > Decimal("5")
            or _parse_utc_text(market_timestamp).isoformat(timespec="microseconds").replace(
                "+00:00", "Z"
            )
            != market_timestamp
            or order_id in state.paper_orders
            or any(order.is_open for order in state.paper_orders.values())
        )
        buy_invalid = side is OrderSide.BUY and (
            limit_price is None
            or limit_price <= 0
            or reserved_cash <= 0
            or reserved_risk <= 0
            or state.position_quantity != 0
            or state.opened_once
        )
        sell_invalid = side is OrderSide.SELL and (
            limit_price is not None
            or reserved_cash != 0
            or reserved_risk != 0
            or not state.opened_once
            or state.position_quantity != requested
            or state.position_risk_reservation_usdc <= 0
            or sum(
                1
                for existing in state.paper_orders.values()
                if existing.side is OrderSide.BUY
                and existing.status is PaperOrderStatus.FILLED
                and existing.instrument_id == instrument_id
                and existing.filled_quantity == state.position_quantity
            )
            != 1
        )
        if common_invalid or buy_invalid or sell_invalid:
            raise PaperJournalIntegrityError(
                "paper order opening terms are outside lifecycle bounds"
            )
        available_cash = state.cash_balance - sum(
            (order.reserved_cash_usdc for order in state.paper_orders.values() if order.is_open),
            Decimal(0),
        )
        if (
            (side is OrderSide.BUY and reserved_cash > available_cash)
            or state.position_risk_reservation_usdc + reserved_risk > Decimal("5")
            or state.last_sequence < 1
        ):
            raise PaperJournalIntegrityError("paper order opening exceeds cash or aggregate risk")
        if _parse_utc_text(occurred_at_utc) < _parse_utc_text(market_timestamp):
            raise PaperJournalIntegrityError("paper order cannot precede its source market event")
        state.paper_orders[order_id] = PaperOrderRecord(
            order_id=order_id,
            instrument_id=instrument_id,
            side=side,
            requested_quantity=requested,
            filled_quantity=Decimal(0),
            reserved_risk_usdc=reserved_risk,
            status=PaperOrderStatus.PENDING,
            source_identity=source_identity,
            reason_code=reason_code,
            updated_at_utc=occurred_at_utc,
            limit_price_usdc_per_eth=limit_price,
            reserved_cash_usdc=reserved_cash,
            fee_policy_id=fee_policy_id,
            fee_policy_version=fee_policy_version,
            created_market_event_id=event_id,
            created_market_change_id=change_id,
            created_market_timestamp_utc=market_timestamp,
            last_market_event_id=event_id,
            last_market_change_id=change_id,
            last_market_timestamp_utc=market_timestamp,
            last_local_received_at_utc=occurred_at_utc,
            last_evaluated_at_utc=occurred_at_utc,
        )

    def _apply_paper_order_evaluation(
        self,
        state: _ReplayState,
        *,
        session_id: str,
        command_id: str,
        occurred_at_utc: str,
        payload: dict[str, object],
    ) -> None:
        required = {
            "best_ask_amount_eth",
            "best_ask_usdc_per_eth",
            "continuity_state",
            "eligible_displayed_depth_eth",
            "estimated_fee_usdc",
            "estimated_fill_price_usdc_per_eth",
            "estimated_fill_quantity_eth",
            "evaluated_at_utc",
            "evaluation_id",
            "index_price_usdc_per_eth",
            "index_timestamp_utc",
            "instrument_id",
            "limit_price_usdc_per_eth",
            "local_received_at_utc",
            "market_change_id",
            "market_event_id",
            "market_source_identity",
            "market_timestamp_utc",
            "order_id",
            "outcome",
            "reason_code",
            "remaining_quantity_before_eth",
            "requested_quantity_eth",
            "reserved_cash_after_usdc",
            "reserved_cash_allocation_usdc",
            "reserved_cash_before_usdc",
            "reserved_risk_after_usdc",
            "reserved_risk_allocation_usdc",
            "reserved_risk_before_usdc",
        }
        sell_fields = {
            "adverse_tick_usdc_per_eth",
            "best_bid_amount_eth",
            "best_bid_usdc_per_eth",
            "contract_quantity",
            "contract_size_eth_per_contract",
            "depth_average_bid_usdc_per_eth",
            "side",
        }
        is_sell_payload = set(payload) == required | sell_fields
        if set(payload) != required and not is_sell_payload:
            raise PaperJournalIntegrityError("paper order evaluation payload shape is invalid")
        side_value = payload.get("side", OrderSide.BUY.value)
        if not isinstance(side_value, str):
            raise PaperJournalIntegrityError("paper order evaluation side is invalid")
        try:
            side = OrderSide(side_value)
        except (TypeError, ValueError) as exc:
            raise PaperJournalIntegrityError("paper order evaluation side is invalid") from exc
        if is_sell_payload and side is not OrderSide.SELL:
            raise PaperJournalIntegrityError("extended market-event payload must be a paper SELL")
        order_id = payload["order_id"]
        event_id = payload["market_event_id"]
        instrument_id = payload["instrument_id"]
        change_id = payload["market_change_id"]
        continuity = payload["continuity_state"]
        outcome = payload["outcome"]
        reason_code = payload["reason_code"]
        market_source_identity = payload["market_source_identity"]
        if (
            type(order_id) is not str
            or type(event_id) is not str
            or re.fullmatch(r"[0-9a-f]{64}", event_id) is None
            or type(instrument_id) is not str
            or type(change_id) is not int
            or change_id <= 0
            or continuity != "WS_CONTIGUOUS_CHANGE_ID"
            or outcome
            not in (
                {
                    "NO_MARKETABLE_DEPTH",
                    "NO_FILL_ADVERSE_PRICE",
                    "ESTIMATED_FULL_FILL",
                }
                if side is OrderSide.SELL
                else {"NO_MARKETABLE_DEPTH", "ESTIMATED_PARTIAL_FILL", "ESTIMATED_FULL_FILL"}
            )
            or type(reason_code) is not str
            or not reason_code
            or type(market_source_identity) is not str
            or re.fullmatch(r"[0-9a-f]{64}", market_source_identity) is None
            or market_source_identity != event_id
            or payload.get("evaluation_id") != event_id
            or command_id != self.paper_order_evaluation_command_id(session_id, order_id, event_id)
        ):
            raise PaperJournalIntegrityError("paper order market-event identity is invalid")
        order = state.paper_orders.get(order_id)
        if (
            order is None
            or not order.is_open
            or order.instrument_id != instrument_id
            or order.side is not side
        ):
            raise PaperJournalIntegrityError("market event does not match an open paper order")
        requested = _decimal_from_payload(payload, "requested_quantity_eth")
        remaining_before = _decimal_from_payload(payload, "remaining_quantity_before_eth")
        limit_price_raw = payload["limit_price_usdc_per_eth"]
        limit_price = (
            _decimal_from_payload(payload, "limit_price_usdc_per_eth")
            if type(limit_price_raw) is str
            else None
        )
        best_ask = _decimal_from_payload(payload, "best_ask_usdc_per_eth")
        best_ask_amount = _decimal_from_payload(payload, "best_ask_amount_eth")
        eligible_depth = _decimal_from_payload(payload, "eligible_displayed_depth_eth")
        fill_quantity = _decimal_from_payload(payload, "estimated_fill_quantity_eth")
        fee = _decimal_from_payload(payload, "estimated_fee_usdc")
        cash_before = _decimal_from_payload(payload, "reserved_cash_before_usdc")
        cash_after = _decimal_from_payload(payload, "reserved_cash_after_usdc")
        cash_allocation = _decimal_from_payload(payload, "reserved_cash_allocation_usdc")
        risk_before = _decimal_from_payload(payload, "reserved_risk_before_usdc")
        risk_after = _decimal_from_payload(payload, "reserved_risk_after_usdc")
        risk_allocation = _decimal_from_payload(payload, "reserved_risk_allocation_usdc")
        index_price = _decimal_from_payload(payload, "index_price_usdc_per_eth")
        best_bid: Decimal | None = None
        best_bid_amount: Decimal | None = None
        depth_average_bid: Decimal | None = None
        adverse_tick: Decimal | None = None
        contract_quantity: Decimal | None = None
        contract_size: Decimal | None = None
        if side is OrderSide.SELL:
            best_bid = _decimal_from_payload(payload, "best_bid_usdc_per_eth")
            best_bid_amount = _decimal_from_payload(payload, "best_bid_amount_eth")
            contract_quantity = _decimal_from_payload(payload, "contract_quantity")
            contract_size = _decimal_from_payload(
                payload, "contract_size_eth_per_contract"
            )
            depth_average_raw = payload["depth_average_bid_usdc_per_eth"]
            depth_average_bid = (
                _decimal_from_payload(payload, "depth_average_bid_usdc_per_eth")
                if type(depth_average_raw) is str
                else None
            )
            adverse_tick_raw = payload["adverse_tick_usdc_per_eth"]
            adverse_tick = (
                _decimal_from_payload(payload, "adverse_tick_usdc_per_eth")
                if type(adverse_tick_raw) is str
                else None
            )
        fill_price_raw = payload["estimated_fill_price_usdc_per_eth"]
        fill_price = (
            _decimal_from_payload(payload, "estimated_fill_price_usdc_per_eth")
            if type(fill_price_raw) is str
            else None
        )
        market_timestamp = payload["market_timestamp_utc"]
        local_received = payload["local_received_at_utc"]
        evaluated = payload["evaluated_at_utc"]
        index_timestamp = payload["index_timestamp_utc"]
        if any(
            type(value) is not str
            for value in (market_timestamp, local_received, evaluated, index_timestamp)
        ):
            raise PaperJournalIntegrityError("paper market event timestamps are invalid")
        market_timestamp = str(market_timestamp)
        local_received = str(local_received)
        evaluated = str(evaluated)
        index_timestamp = str(index_timestamp)
        market_time = _parse_utc_text(market_timestamp)
        local_time = _parse_utc_text(local_received)
        evaluated_time = _parse_utc_text(evaluated)
        index_time = _parse_utc_text(index_timestamp)
        previous_market_time = _parse_utc_text(order.last_market_timestamp_utc or "")
        previous_receive_time = _parse_utc_text(order.last_local_received_at_utc or "")
        previous_evaluation_time = _parse_utc_text(order.last_evaluated_at_utc or "")
        side_terms_invalid = (
            limit_price != order.limit_price_usdc_per_eth
            or best_ask_amount <= 0
            if side is OrderSide.BUY
            else limit_price is not None
            or order.limit_price_usdc_per_eth is not None
            or best_bid is None
            or best_bid <= 0
            or best_bid_amount is None
            or best_bid_amount <= 0
            or cash_before != 0
            or cash_after != 0
            or cash_allocation != 0
            or risk_before != 0
            or risk_after != 0
            or risk_allocation != 0
            or order.filled_quantity != 0
            or order.requested_quantity != state.position_quantity
            or contract_size is None
            or contract_size <= 0
            or contract_quantity != requested / contract_size
            or (
                fill_quantity == 0
                and outcome == "NO_MARKETABLE_DEPTH"
                and (depth_average_bid is not None or adverse_tick is not None)
            )
            or (
                fill_quantity == 0
                and outcome == "NO_FILL_ADVERSE_PRICE"
                and (
                    eligible_depth < remaining_before
                    or depth_average_bid is None
                    or adverse_tick is None
                    or depth_average_bid <= 0
                    or depth_average_bid > best_bid
                    or adverse_tick <= 0
                    or depth_average_bid - adverse_tick > 0
                )
            )
            or (
                fill_quantity > 0
                and (
                    depth_average_bid is None
                    or adverse_tick is None
                    or depth_average_bid <= 0
                    or depth_average_bid > best_bid
                    or adverse_tick <= 0
                    or fill_price is None
                    or fill_price != depth_average_bid - adverse_tick
                )
            )
            or (
                outcome == "NO_MARKETABLE_DEPTH"
                and eligible_depth >= remaining_before
            )
            or (
                outcome == "ESTIMATED_FULL_FILL"
                and (fill_quantity != remaining_before or eligible_depth < remaining_before)
            )
        )
        if (
            requested != order.requested_quantity
            or remaining_before != order.remaining_quantity
            or side_terms_invalid
            or cash_before != order.reserved_cash_usdc
            or risk_before != order.reserved_risk_usdc
            or cash_after < 0
            or cash_after > cash_before
            or cash_allocation < 0
            or risk_after < 0
            or risk_after > risk_before
            or risk_allocation < 0
            or best_ask_amount <= 0
            or eligible_depth < 0
            or fill_quantity < 0
            or fill_quantity > remaining_before
            or fill_quantity > eligible_depth
            or fee < 0
            or index_price <= 0
            or market_time <= previous_market_time
            or local_time < previous_receive_time
            or evaluated_time < previous_evaluation_time
            or evaluated_time < local_time
            or index_time > market_time
            or market_time - index_time > timedelta(milliseconds=2000)
            or change_id <= (order.last_market_change_id or 0)
            or occurred_at_utc
            != evaluated_time.isoformat(timespec="microseconds").replace("+00:00", "Z")
            or (fill_quantity == 0 and (fill_price is not None or fee != 0))
            or (
                fill_quantity > 0
                and (
                    fill_price is None
                    or fill_price <= 0
                    or (
                        side is OrderSide.BUY
                        and (
                            fill_price < best_ask
                            or limit_price is None
                            or fill_price > limit_price
                        )
                    )
                    or (side is OrderSide.SELL and (best_bid is None or fill_price > best_bid))
                )
            )
            or (outcome == "NO_MARKETABLE_DEPTH" and fill_quantity != 0)
            or (
                outcome == "ESTIMATED_PARTIAL_FILL"
                and not (0 < fill_quantity < remaining_before)
            )
            or (outcome == "ESTIMATED_FULL_FILL" and fill_quantity != remaining_before)
            or (
                fill_quantity == 0
                and (
                    cash_after != cash_before
                    or risk_after != risk_before
                    or cash_allocation != 0
                    or risk_allocation != 0
                )
            )
            or (fill_quantity == remaining_before and (cash_after != 0 or risk_after != 0))
            or (
                0 < fill_quantity < remaining_before
                and (cash_after >= cash_before or risk_after >= risk_before)
            )
        ):
            raise PaperJournalIntegrityError(
                "paper market event is stale, regressed, or economically inconsistent"
            )
        if side is OrderSide.SELL:
            if fill_quantity not in {Decimal(0), remaining_before}:
                raise PaperJournalIntegrityError(
                    "partial paper exits are unsupported by full-position accounting"
                )
        elif fill_quantity > 0:
            with localcontext() as context:
                context.prec = _DECIMAL_PRECISION
                expected_remaining_fraction = (remaining_before - fill_quantity) / remaining_before
                expected_cash_after = cash_before * expected_remaining_fraction
                expected_risk_after = risk_before * expected_remaining_fraction
            if cash_after != expected_cash_after or risk_after != expected_risk_after:
                raise PaperJournalIntegrityError(
                    "paper order reserves do not reconcile to the evaluated fill quantity"
                )
            if (
                cash_allocation != cash_before - cash_after
                or risk_allocation != risk_before - risk_after
            ):
                raise PaperJournalIntegrityError(
                    "paper order reserve allocation does not reconcile to its fill"
                )
        state.paper_orders[order_id] = replace(
            order,
            updated_at_utc=occurred_at_utc,
            reserved_cash_usdc=cash_after,
            reserved_risk_usdc=risk_after,
            last_market_event_id=event_id,
            last_market_change_id=change_id,
            last_market_timestamp_utc=market_timestamp,
            last_local_received_at_utc=local_received,
            last_evaluated_at_utc=evaluated,
            last_evaluation_reserved_cash_allocation_usdc=cash_allocation,
            last_evaluation_reserved_risk_allocation_usdc=risk_allocation,
        )

    def _apply_paper_order_status(
        self,
        state: _ReplayState,
        *,
        session_id: str,
        command_id: str,
        occurred_at_utc: str,
        payload: dict[str, object],
    ) -> None:
        required = {
            "fill_intent_id",
            "filled_quantity",
            "instrument_id",
            "order_id",
            "reason_code",
            "requested_quantity",
            "reserved_risk_usdc",
            "side",
            "source_identity",
            "status",
            "update_id",
        }
        payload_keys = set(payload)
        if payload_keys != required and payload_keys != required | {"reserved_cash_usdc"}:
            raise PaperJournalIntegrityError("paper order status payload shape is invalid")
        order_id = payload["order_id"]
        update_id = payload["update_id"]
        instrument_id = payload["instrument_id"]
        reason_code = payload["reason_code"]
        source_identity = payload["source_identity"]
        if (
            type(order_id) is not str
            or re.fullmatch(r"[A-Za-z0-9_.:-]{1,160}", order_id) is None
            or type(update_id) is not str
            or re.fullmatch(r"[A-Za-z0-9_-]{1,80}", update_id) is None
            or type(instrument_id) is not str
            or not instrument_id.startswith("ETH_USDC-")
            or len(instrument_id) > 160
            or type(reason_code) is not str
            or not reason_code
            or len(reason_code) > 160
            or type(source_identity) is not str
            or re.fullmatch(r"[0-9a-f]{64}", source_identity) is None
            or command_id != self.paper_order_status_command_id(session_id, order_id, update_id)
        ):
            raise PaperJournalIntegrityError("paper order status identity is invalid")
        side_value = payload["side"]
        status_value = payload["status"]
        if type(side_value) is not str or type(status_value) is not str:
            raise PaperJournalIntegrityError("paper order side or status is invalid")
        try:
            side = OrderSide(side_value)
            status = PaperOrderStatus(status_value)
        except (TypeError, ValueError) as exc:
            raise PaperJournalIntegrityError("paper order side or status is invalid") from exc
        requested = _decimal_from_payload(payload, "requested_quantity")
        filled = _decimal_from_payload(payload, "filled_quantity")
        reserved = _decimal_from_payload(payload, "reserved_risk_usdc")
        reserved_cash = (
            _decimal_from_payload(payload, "reserved_cash_usdc")
            if "reserved_cash_usdc" in payload
            else Decimal(0)
        )
        fill_intent_id = payload["fill_intent_id"]
        previous = state.paper_orders.get(order_id)
        if "reserved_cash_usdc" not in payload and previous is not None:
            reserved_cash = previous.reserved_cash_usdc
        if (
            requested <= 0
            or filled < 0
            or filled > requested
            or reserved < 0
            or reserved > Decimal("5")
            or reserved_cash < 0
            or (fill_intent_id is not None and type(fill_intent_id) is not str)
        ):
            raise PaperJournalIntegrityError("paper order amounts are outside their valid domain")
        if status is PaperOrderStatus.PENDING and (filled != 0 or fill_intent_id is not None):
            raise PaperJournalIntegrityError("pending paper order cannot contain a fill")
        if status is PaperOrderStatus.PARTIALLY_FILLED and not (0 < filled < requested):
            raise PaperJournalIntegrityError("partial paper order must have a strict partial fill")
        if side is OrderSide.SELL and status is PaperOrderStatus.PARTIALLY_FILLED:
            raise PaperJournalIntegrityError(
                "partial paper exits are unsupported by full-position accounting"
            )
        if status is PaperOrderStatus.FILLED and filled != requested:
            raise PaperJournalIntegrityError("filled paper order quantity differs from request")
        if status is PaperOrderStatus.NO_FILL and filled != 0:
            raise PaperJournalIntegrityError("non-fill order cannot contain a fill")
        terminal_statuses = {
            PaperOrderStatus.NO_FILL,
            PaperOrderStatus.FILLED,
            PaperOrderStatus.CANCELLED,
        }
        if status in terminal_statuses and (reserved != 0 or reserved_cash != 0):
            raise PaperJournalIntegrityError(
                "terminal paper order must release its open-order reserves"
            )
        if side is OrderSide.BUY and status in {
            PaperOrderStatus.PENDING,
            PaperOrderStatus.PARTIALLY_FILLED,
        } and reserved <= 0:
            raise PaperJournalIntegrityError(
                "open paper buy order requires a positive risk reserve"
            )
        if filled > 0:
            if (
                fill_intent_id != order_id
                or state.paper_fill_quantities.get(order_id) != filled
            ):
                raise PaperJournalIntegrityError(
                    "paper order fill does not match its journal cashflow"
                )
        elif fill_intent_id is not None:
            raise PaperJournalIntegrityError("unfilled paper order cannot reference a fill")
        if previous is None:
            if status is not PaperOrderStatus.PENDING:
                raise PaperJournalIntegrityError("paper order must begin in PENDING")
            if any(order.is_open for order in state.paper_orders.values()):
                raise PaperJournalIntegrityError("only one paper order may be active at a time")
            if side is OrderSide.BUY and state.position_quantity != 0:
                raise PaperJournalIntegrityError(
                    "paper buy order cannot add risk to an open position"
                )
            if side is OrderSide.SELL and (
                state.position_quantity <= 0
                or requested != state.position_quantity
                or not any(
                    item.side is OrderSide.BUY
                    and item.status is PaperOrderStatus.FILLED
                    and item.instrument_id == instrument_id
                    and item.filled_quantity == state.position_quantity
                    for item in state.paper_orders.values()
                )
            ):
                raise PaperJournalIntegrityError(
                    "paper sell order must match the full open position and instrument"
                )
        else:
            if (
                not previous.is_open
                or previous.instrument_id != instrument_id
                or previous.side is not side
                or previous.requested_quantity != requested
                or previous.source_identity != source_identity
                or occurred_at_utc < previous.updated_at_utc
                or filled < previous.filled_quantity
                or reserved > previous.reserved_risk_usdc
                or reserved_cash > previous.reserved_cash_usdc
            ):
                raise PaperJournalIntegrityError(
                    "paper order update regressed or changed identity"
                )
            allowed = {
                PaperOrderStatus.PENDING: {
                    PaperOrderStatus.PARTIALLY_FILLED,
                    PaperOrderStatus.FILLED,
                    PaperOrderStatus.NO_FILL,
                    PaperOrderStatus.CANCELLED,
                },
                PaperOrderStatus.PARTIALLY_FILLED: {
                    PaperOrderStatus.PARTIALLY_FILLED,
                    PaperOrderStatus.FILLED,
                    PaperOrderStatus.CANCELLED,
                },
            }
            if status not in allowed.get(previous.status, set()):
                raise PaperJournalIntegrityError("paper order transition is not allowed")
            if status is PaperOrderStatus.PARTIALLY_FILLED and filled <= previous.filled_quantity:
                raise PaperJournalIntegrityError(
                    "partial paper order update must increase filled quantity"
                )
            if status is PaperOrderStatus.CANCELLED and filled != previous.filled_quantity:
                raise PaperJournalIntegrityError(
                    "cancelled order fill differs from prior durable fills"
                )
        if side is OrderSide.BUY and state.position_risk_reservation_usdc + reserved > Decimal("5"):
            raise PaperJournalIntegrityError("aggregate paper risk reservation exceeds 5 USDC")
        if side is OrderSide.SELL and reserved != 0:
            raise PaperJournalIntegrityError("closing paper order cannot reserve new risk")
        other_open_cash = sum(
            (
                order.reserved_cash_usdc
                for existing_id, order in state.paper_orders.items()
                if existing_id != order_id and order.is_open
            ),
            Decimal(0),
        )
        if state.cash_balance - other_open_cash - reserved_cash < 0:
            raise PaperJournalIntegrityError("paper order cash reserve exceeds available cash")
        state.paper_orders[order_id] = PaperOrderRecord(
            order_id=order_id,
            instrument_id=instrument_id,
            side=side,
            requested_quantity=requested,
            filled_quantity=filled,
            reserved_risk_usdc=reserved,
            status=status,
            source_identity=source_identity,
            reason_code=reason_code,
            updated_at_utc=occurred_at_utc,
            fill_intent_id=fill_intent_id,
            limit_price_usdc_per_eth=(
                previous.limit_price_usdc_per_eth if previous is not None else None
            ),
            reserved_cash_usdc=reserved_cash,
            fee_policy_id=previous.fee_policy_id if previous is not None else None,
            fee_policy_version=previous.fee_policy_version if previous is not None else None,
            created_market_event_id=(
                previous.created_market_event_id if previous is not None else None
            ),
            created_market_change_id=(
                previous.created_market_change_id if previous is not None else None
            ),
            created_market_timestamp_utc=(
                previous.created_market_timestamp_utc if previous is not None else None
            ),
            last_market_event_id=previous.last_market_event_id if previous is not None else None,
            last_market_change_id=previous.last_market_change_id if previous is not None else None,
            last_market_timestamp_utc=(
                previous.last_market_timestamp_utc if previous is not None else None
            ),
            last_local_received_at_utc=(
                previous.last_local_received_at_utc if previous is not None else None
            ),
            last_evaluated_at_utc=(
                previous.last_evaluated_at_utc if previous is not None else None
            ),
            last_evaluation_reserved_cash_allocation_usdc=(
                previous.last_evaluation_reserved_cash_allocation_usdc
                if previous is not None
                else Decimal(0)
            ),
            last_evaluation_reserved_risk_allocation_usdc=(
                previous.last_evaluation_reserved_risk_allocation_usdc
                if previous is not None
                else Decimal(0)
            ),
        )

    def _apply_expiry_record(
        self,
        state: _ReplayState,
        *,
        event_type: str,
        occurred_at_utc: str,
        payload: dict[str, object],
    ) -> None:
        common = {
            "cash_delta",
            "contract_multiplier_btc_per_contract",
            "delivery_fee_usdc",
            "delivery_price_usdc_per_btc",
            "expiry_utc",
            "fee",
            "fixture_id",
            "intrinsic_usdc",
            "option_id",
            "provenance",
            "option_payoff_model_id",
            "realized_pnl_delta",
            "settlement_identity",
            "twap",
            "twap_evidence_sha256",
            "truth_pack_sha256",
            "truth_pack_version",
            "venue_record_type",
        }
        extra = {
            _EXPIRY_CONVERSION: {
                "delivery_fee_assessment_state",
                "delivery_fee_formula",
                "delivery_fee_schedule_id",
                "delivery_fee_schedule_version",
                "fee_assumption_scope",
                "generated_future_entry_price_usdc_per_btc",
                "generated_future_signed_quantity_btc",
                "strike_usdc_per_btc",
            },
            _EXPIRY_FUTURE_SETTLED: {
                "future_delivery_fee_assumption",
                "future_delivery_fee_usdc",
                "future_pnl_usdc",
                "generated_future_signed_quantity_btc",
                "position_delta",
            },
            _EXPIRY_WORTHLESS: {"position_delta"},
            _EXPIRY_ATM: {"position_delta"},
        }[event_type]
        if set(payload) != common | extra:
            raise PaperJournalIntegrityError("paper expiry event payload shape is invalid")
        contract = state.option_contract
        if (
            contract is None
            or not state.opened_once
            or state.position_quantity <= 0
            or state.settlement_identity is not None
        ):
            raise PaperJournalIntegrityError("paper expiry does not follow an open option")
        expected_expiry = contract.expiry_utc.isoformat().replace("+00:00", "Z")
        if (
            payload.get("fixture_id") != state.fixture_id
            or payload.get("option_id") != contract.option_id
            or payload.get("expiry_utc") != expected_expiry
            or payload.get("provenance") != SYNTHETIC_FIXTURE_LABEL
            or payload.get("venue_record_type") is not None
        ):
            raise PaperJournalIntegrityError("paper expiry identity or provenance is invalid")
        twap = _twap_from_payload(payload.get("twap"))
        delivery_price = twap.delivery_price_usdc_per_btc
        if (
            twap.expiry_utc != contract.expiry_utc
            or _parse_utc_text(occurred_at_utc) != contract.expiry_utc
            or payload.get("twap_evidence_sha256") != twap.evidence_sha256
            or _decimal_from_payload(payload, "delivery_price_usdc_per_btc")
            != delivery_price
        ):
            raise PaperJournalIntegrityError("paper expiry TWAP identity does not reconcile")
        terms = _linear_option_terms()
        if (
            payload.get("option_payoff_model_id") != terms.model_id
            or payload.get("truth_pack_version") != terms.truth_pack_version
            or payload.get("truth_pack_sha256") != terms.truth_pack_sha256
            or _decimal_from_payload(payload, "contract_multiplier_btc_per_contract")
            != terms.contract_multiplier_btc_per_contract
        ):
            raise PaperJournalIntegrityError("paper expiry contract truth identity changed")
        intrinsic = btc_usdc_option_terminal_payoff_usdc(
            contract.option_type,
            delivery_price,
            contract.strike_usdc_per_btc,
            state.position_quantity,
            terms,
        )
        identity = _settlement_identity(state.session_id, contract.option_id, contract.expiry_utc)
        if (
            _decimal_from_payload(payload, "intrinsic_usdc") != intrinsic
            or payload.get("settlement_identity") != identity
        ):
            raise PaperJournalIntegrityError("paper expiry payoff or stable identity is invalid")
        cash_delta = _decimal_from_payload(payload, "cash_delta")
        fee = _decimal_from_payload(payload, "fee")
        delivery_fee = _decimal_from_payload(payload, "delivery_fee_usdc")
        realized_delta = _decimal_from_payload(payload, "realized_pnl_delta")
        if fee < 0 or delivery_fee < 0:
            raise PaperJournalIntegrityError("paper expiry fee cannot be negative")

        if event_type == _EXPIRY_CONVERSION:
            if intrinsic <= 0 or state.pending_expiry_identity is not None:
                raise PaperJournalIntegrityError("only an ITM option can convert to a future")
            expected_fee, schedule_id, schedule_version, fee_state = _delivery_fee_for_option(
                state, contract, twap, state.position_quantity, intrinsic
            )
            quantity_btc = _exact_product(
                state.position_quantity,
                terms.contract_multiplier_btc_per_contract,
            )
            signed_quantity = quantity_btc if contract.option_type == "call" else -quantity_btc
            if (
                fee != expected_fee
                or delivery_fee != expected_fee
                or cash_delta != -expected_fee
                or realized_delta != 0
                or _decimal_from_payload(payload, "strike_usdc_per_btc")
                != contract.strike_usdc_per_btc
                or _decimal_from_payload(payload, "generated_future_entry_price_usdc_per_btc")
                != contract.strike_usdc_per_btc
                or _decimal_from_payload(payload, "generated_future_signed_quantity_btc")
                != signed_quantity
                or payload.get("delivery_fee_schedule_id") != schedule_id
                or payload.get("delivery_fee_schedule_version") != schedule_version
                or payload.get("delivery_fee_formula")
                != "MIN(DELIVERY_INDEX*QTY*RATE, SETTLEMENT_INTRINSIC*CAP)"
                or payload.get("delivery_fee_assessment_state") != fee_state
                or payload.get("fee_assumption_scope")
                != "PUBLIC_STANDARD_SCENARIO_ONLY; OWNER_ACCOUNT_TIER_UNVERIFIED"
                or state.cash_balance + cash_delta < 0
            ):
                raise PaperJournalIntegrityError("paper option-to-future conversion does not reconcile")
            state.cash_balance += cash_delta
            state.fees_paid += fee
            state.pending_expiry_identity = identity
            state.pending_expiry_option_id = contract.option_id
            state.pending_expiry_twap_sha256 = twap.evidence_sha256
            state.pending_expiry_delivery_price = delivery_price
            state.pending_expiry_intrinsic = intrinsic
            state.pending_expiry_fee = fee
            return

        if event_type == _EXPIRY_FUTURE_SETTLED:
            if (
                state.pending_expiry_identity != identity
                or state.pending_expiry_option_id != contract.option_id
                or state.pending_expiry_twap_sha256 != twap.evidence_sha256
                or state.pending_expiry_delivery_price != delivery_price
                or state.pending_expiry_intrinsic != intrinsic
                or state.pending_expiry_fee is None
            ):
                raise PaperJournalIntegrityError("expiry cash settlement lacks its conversion event")
            if (
                fee != 0
                or delivery_fee != 0
                or payload.get("future_delivery_fee_assumption")
                != "NO_ADDITIONAL_FEE_FOR_OPTION_GENERATED_FUTURE"
            ):
                raise PaperJournalIntegrityError("generated future cannot incur a second delivery fee")
            quantity_btc = _exact_product(
                state.position_quantity,
                terms.contract_multiplier_btc_per_contract,
            )
            signed_quantity = quantity_btc if contract.option_type == "call" else -quantity_btc
            future_pnl = _exact_product(
                signed_quantity, delivery_price - contract.strike_usdc_per_btc
            )
            final_cash = state.cash_balance + future_pnl
            expected_realized = final_cash - state.initial_cash
            if (
                cash_delta != future_pnl
                or _decimal_from_payload(payload, "future_pnl_usdc") != future_pnl
                or _decimal_from_payload(payload, "generated_future_signed_quantity_btc")
                != signed_quantity
                or _decimal_from_payload(payload, "position_delta") != -state.position_quantity
                or realized_delta != expected_realized
                or final_cash < 0
            ):
                raise PaperJournalIntegrityError("expiry future cash settlement does not reconcile")
            state.cash_balance = final_cash
            state.realized_pnl += realized_delta
            state.position_quantity = Decimal(0)
            state.cost_basis = Decimal(0)
            state.completed_round_trips += 1
            state.pending_expiry_identity = None
            state.pending_expiry_option_id = None
            state.pending_expiry_twap_sha256 = None
            state.pending_expiry_delivery_price = None
            state.pending_expiry_intrinsic = None
            state.pending_expiry_fee = None
            state.settlement_identity = identity
            state.settlement_twap_sha256 = twap.evidence_sha256
            return

        expected_type = _EXPIRY_ATM if delivery_price == contract.strike_usdc_per_btc else _EXPIRY_WORTHLESS
        if (
            event_type != expected_type
            or intrinsic != 0
            or fee != 0
            or delivery_fee != 0
            or cash_delta != 0
            or state.pending_expiry_identity is not None
            or _decimal_from_payload(payload, "position_delta") != -state.position_quantity
        ):
            raise PaperJournalIntegrityError("OTM/ATM option expiry does not reconcile")
        expected_realized = state.cash_balance - state.initial_cash
        if realized_delta != expected_realized:
            raise PaperJournalIntegrityError("OTM/ATM realized P&L does not reconcile")
        state.realized_pnl += realized_delta
        state.position_quantity = Decimal(0)
        state.cost_basis = Decimal(0)
        state.completed_round_trips += 1
        state.settlement_identity = identity
        state.settlement_twap_sha256 = twap.evidence_sha256

    def settle_option_expiry(self, command: PaperOptionExpiry) -> PaperOptionExpiryResult:
        """Settle one option within the authoritative PaperJournal transaction."""
        if type(command) is not PaperOptionExpiry:
            raise TypeError("settle_option_expiry requires PaperOptionExpiry")
        try:
            with self._lock, self._connect() as connection:
                self._verify_schema(connection)
                connection.execute("BEGIN IMMEDIATE")
                try:
                    state = self._replay(connection)
                    if state is None:
                        raise PaperJournalIntegrityError("paper journal has no opening event")
                    contract = state.option_contract
                    if contract is None or contract.option_id != command.option_id:
                        raise PaperIntentRejected("expiry requires the matching typed paper option")
                    if command.twap.expiry_utc != contract.expiry_utc:
                        raise PaperIntentRejected("completed TWAP expiry differs from the option")
                    identity = _settlement_identity(
                        state.session_id, command.option_id, command.twap.expiry_utc
                    )
                    base_id = f"PAPER_EXPIRY:{identity}"
                    expected_ids = tuple(
                        f"{base_id}:{suffix}"
                        for suffix in ("CONVERTED", "CASH_SETTLED", "CLOSED")
                    )
                    placeholders = ",".join("?" for _ in expected_ids)
                    existing_rows = connection.execute(
                        "SELECT sequence, command_id, event_type, record_json, previous_hash, "
                        "event_hash FROM paper_events WHERE command_id IN (" + placeholders + ") "
                        "ORDER BY sequence",
                        expected_ids,
                    ).fetchall()
                    if existing_rows:
                        events: list[PaperJournalEvent] = []
                        for row in existing_rows:
                            sequence, command_id, event_type, record_json, previous_hash, event_hash = row
                            record = json.loads(record_json)
                            payload = record["payload"]
                            if (
                                payload.get("settlement_identity") != identity
                                or payload.get("twap_evidence_sha256")
                                != command.twap.evidence_sha256
                            ):
                                raise PaperIntentRejected(
                                    "settlement identity was reused with different TWAP evidence"
                                )
                            events.append(
                                PaperJournalEvent(
                                    sequence=int(sequence),
                                    session_id=str(record["session_id"]),
                                    command_id=str(command_id),
                                    event_type=str(event_type),
                                    occurred_at_utc=str(record["occurred_at_utc"]),
                                    payload_json=_canonical_json(payload),
                                    previous_hash=str(previous_hash),
                                    event_hash=str(event_hash),
                                )
                            )
                        if (
                            state.position_quantity != 0
                            or state.settlement_identity != identity
                            or state.settlement_twap_sha256 != command.twap.evidence_sha256
                            or state.pending_expiry_identity is not None
                            or not events
                            or events[-1].event_type
                            not in {_EXPIRY_FUTURE_SETTLED, _EXPIRY_WORTHLESS, _EXPIRY_ATM}
                        ):
                            raise PaperJournalIntegrityError("paper expiry has incomplete events")
                        connection.execute("COMMIT")
                        return PaperOptionExpiryResult(state.freeze(), tuple(events), True)

                    if (
                        state.position_quantity <= 0
                        or state.pending_expiry_identity is not None
                        or state.settlement_identity is not None
                    ):
                        raise PaperIntentRejected("paper option is not open for expiry settlement")
                    if command.occurred_at_utc != contract.expiry_utc:
                        raise PaperIntentRejected("paper expiry must occur at the exact contract expiry")
                    if command.occurred_at_utc < _parse_utc_text(state.last_event_at_utc):
                        raise PaperIntentRejected("paper expiry timestamp regressed")
                    terms = _linear_option_terms()
                    delivery_price = command.twap.delivery_price_usdc_per_btc
                    intrinsic = btc_usdc_option_terminal_payoff_usdc(
                        contract.option_type,
                        delivery_price,
                        contract.strike_usdc_per_btc,
                        state.position_quantity,
                        terms,
                    )
                    common: dict[str, object] = {
                        "delivery_price_usdc_per_btc": _decimal_text(delivery_price),
                        "expiry_utc": contract.expiry_utc.isoformat().replace("+00:00", "Z"),
                        "contract_multiplier_btc_per_contract": _decimal_text(
                            terms.contract_multiplier_btc_per_contract
                        ),
                        "fixture_id": state.fixture_id,
                        "intrinsic_usdc": _decimal_text(intrinsic),
                        "option_payoff_model_id": terms.model_id,
                        "option_id": contract.option_id,
                        "provenance": SYNTHETIC_FIXTURE_LABEL,
                        "settlement_identity": identity,
                        "twap": command.twap.to_payload(),
                        "twap_evidence_sha256": command.twap.evidence_sha256,
                        "truth_pack_sha256": terms.truth_pack_sha256,
                        "truth_pack_version": terms.truth_pack_version,
                        "venue_record_type": None,
                    }
                    pending: list[tuple[str, str, dict[str, object]]] = []
                    if intrinsic > 0:
                        fee, schedule_id, schedule_version, fee_state = _delivery_fee_for_option(
                            state, contract, command.twap, state.position_quantity, intrinsic
                        )
                        quantity_btc = _exact_product(
                            state.position_quantity,
                            terms.contract_multiplier_btc_per_contract,
                        )
                        signed_quantity = (
                            quantity_btc if contract.option_type == "call" else -quantity_btc
                        )
                        conversion_payload = {
                            **common,
                            "cash_delta": _decimal_text(-fee),
                            "delivery_fee_assessment_state": fee_state,
                            "delivery_fee_formula": "MIN(DELIVERY_INDEX*QTY*RATE, SETTLEMENT_INTRINSIC*CAP)",
                            "delivery_fee_schedule_id": schedule_id,
                            "delivery_fee_schedule_version": schedule_version,
                            "delivery_fee_usdc": _decimal_text(fee),
                            "fee": _decimal_text(fee),
                            "fee_assumption_scope": "PUBLIC_STANDARD_SCENARIO_ONLY; OWNER_ACCOUNT_TIER_UNVERIFIED",
                            "generated_future_entry_price_usdc_per_btc": _decimal_text(
                                contract.strike_usdc_per_btc
                            ),
                            "generated_future_signed_quantity_btc": _decimal_text(signed_quantity),
                            "realized_pnl_delta": _decimal_text(Decimal(0)),
                            "strike_usdc_per_btc": _decimal_text(contract.strike_usdc_per_btc),
                        }
                        future_pnl = _exact_product(
                            signed_quantity, delivery_price - contract.strike_usdc_per_btc
                        )
                        final_cash = state.cash_balance - fee + future_pnl
                        if final_cash < 0:
                            raise PaperInsufficientCash(
                                "paper expiry settlement would make cash negative"
                            )
                        settlement_payload = {
                            **common,
                            "cash_delta": _decimal_text(future_pnl),
                            "delivery_fee_usdc": _decimal_text(Decimal(0)),
                            "fee": _decimal_text(Decimal(0)),
                            "future_delivery_fee_assumption": "NO_ADDITIONAL_FEE_FOR_OPTION_GENERATED_FUTURE",
                            "future_delivery_fee_usdc": _decimal_text(Decimal(0)),
                            "future_pnl_usdc": _decimal_text(future_pnl),
                            "generated_future_signed_quantity_btc": _decimal_text(signed_quantity),
                            "position_delta": _decimal_text(-state.position_quantity),
                            "realized_pnl_delta": _decimal_text(final_cash - state.initial_cash),
                        }
                        pending.extend(
                            (
                                (_EXPIRY_CONVERSION, f"{base_id}:CONVERTED", conversion_payload),
                                (
                                    _EXPIRY_FUTURE_SETTLED,
                                    f"{base_id}:CASH_SETTLED",
                                    settlement_payload,
                                ),
                            )
                        )
                    else:
                        event_type = (
                            _EXPIRY_ATM
                            if delivery_price == contract.strike_usdc_per_btc
                            else _EXPIRY_WORTHLESS
                        )
                        closure_payload = {
                            **common,
                            "cash_delta": _decimal_text(Decimal(0)),
                            "delivery_fee_usdc": _decimal_text(Decimal(0)),
                            "fee": _decimal_text(Decimal(0)),
                            "position_delta": _decimal_text(-state.position_quantity),
                            "realized_pnl_delta": _decimal_text(
                                state.cash_balance - state.initial_cash
                            ),
                        }
                        pending.append((event_type, f"{base_id}:CLOSED", closure_payload))

                    events = []
                    previous_hash = state.last_hash
                    sequence = state.last_sequence + 1
                    for event_type, event_command_id, payload in pending:
                        event = self._append_record(
                            connection,
                            session_id=state.session_id,
                            command_id=event_command_id,
                            event_type=event_type,
                            occurred_at_utc=command.occurred_at_utc,
                            payload=payload,
                            previous_hash=previous_hash,
                            sequence=sequence,
                        )
                        events.append(event)
                        previous_hash = event.event_hash
                        sequence += 1
                    final_state = self._replay(connection)
                    if final_state is None:
                        raise PaperJournalIntegrityError("paper expiry did not produce replayable state")
                    connection.execute("COMMIT")
                    return PaperOptionExpiryResult(final_state.freeze(), tuple(events), False)
                except Exception:
                    if connection.in_transaction:
                        connection.execute("ROLLBACK")
                    raise
        except (PaperInsufficientCash, PaperIntentRejected, PaperJournalError):
            raise
        except sqlite3.Error as exc:
            raise PaperPersistenceError("paper expiry was not confirmed durable") from exc

    @staticmethod
    def paper_order_status_command_id(session_id: str, order_id: str, update_id: str) -> str:
        identity = f"{session_id}\0{order_id}\0{update_id}".encode()
        return f"paper-order-status:{hashlib.sha256(identity).hexdigest()}"

    @staticmethod
    def paper_order_open_command_id(session_id: str, order_id: str) -> str:
        identity = f"{session_id}\0{order_id}\0open".encode()
        return f"paper-order-open:{hashlib.sha256(identity).hexdigest()}"

    @staticmethod
    def paper_order_evaluation_command_id(
        session_id: str, order_id: str, market_event_id: str
    ) -> str:
        identity = f"{session_id}\0{order_id}\0{market_event_id}".encode()
        return f"paper-order-evaluation:{hashlib.sha256(identity).hexdigest()}"

    def open_paper_order(
        self,
        *,
        order_id: str,
        instrument_id: str,
        requested_quantity: Decimal,
        limit_price_usdc_per_eth: Decimal | None,
        reserved_cash_usdc: Decimal,
        reserved_risk_usdc: Decimal,
        source_identity: str,
        reason_code: str,
        fee_policy_id: str,
        fee_policy_version: str,
        created_market_event_id: str,
        created_market_change_id: int,
        created_market_timestamp_utc: str,
        occurred_at_utc: datetime,
        side: OrderSide = OrderSide.BUY,
    ) -> PaperOrderOpenResult:
        """Persist an existing entry or full-position exit intent before later book events."""
        if type(side) is not OrderSide:
            raise PaperIntentRejected("paper order side must be typed")
        for value, name in (
            (requested_quantity, "requested quantity"),
            (reserved_cash_usdc, "reserved cash"),
            (reserved_risk_usdc, "reserved risk"),
        ):
            if type(value) is not Decimal or not value.is_finite() or value < 0:
                raise PaperIntentRejected(f"paper order {name} must be a nonnegative Decimal")
        if requested_quantity <= 0:
            raise PaperIntentRejected("paper order requested quantity must be positive")
        if side is OrderSide.BUY:
            if (
                type(limit_price_usdc_per_eth) is not Decimal
                or not limit_price_usdc_per_eth.is_finite()
                or limit_price_usdc_per_eth <= 0
                or reserved_cash_usdc <= 0
                or reserved_risk_usdc <= 0
            ):
                raise PaperIntentRejected("paper BUY requires positive price and reserves")
        elif (
            limit_price_usdc_per_eth is not None
            or reserved_cash_usdc != 0
            or reserved_risk_usdc != 0
        ):
            raise PaperIntentRejected("paper SELL exit intent cannot add price or risk reserves")
        self._require_timestamp(occurred_at_utc, "paper order opening timestamp")
        payload: dict[str, object] = {
            "created_market_change_id": created_market_change_id,
            "created_market_event_id": created_market_event_id,
            "created_market_timestamp_utc": created_market_timestamp_utc,
            "fee_policy_id": fee_policy_id,
            "fee_policy_version": fee_policy_version,
            "instrument_id": instrument_id,
            "limit_price_usdc_per_eth": (
                None
                if limit_price_usdc_per_eth is None
                else _decimal_text(limit_price_usdc_per_eth)
            ),
            "order_id": order_id,
            "reason_code": reason_code,
            "requested_quantity": _decimal_text(requested_quantity),
            "reserved_cash_usdc": _decimal_text(reserved_cash_usdc),
            "reserved_risk_usdc": _decimal_text(reserved_risk_usdc),
            "side": side.value,
            "source_identity": source_identity,
        }
        try:
            with self._lock, self._connect() as connection:
                self._verify_schema(connection)
                self._integrity_check(connection)
                connection.execute("BEGIN IMMEDIATE")
                try:
                    state = self._replay(connection)
                    if state is None:
                        raise PaperJournalIntegrityError("paper journal has no opening event")
                    command_id = self.paper_order_open_command_id(state.session_id, order_id)
                    occurred_text = occurred_at_utc.isoformat(timespec="microseconds").replace(
                        "+00:00", "Z"
                    )
                    row = connection.execute(
                        "SELECT sequence, command_id, event_type, record_json, "
                        "previous_hash, event_hash FROM paper_events WHERE command_id = ?",
                        (command_id,),
                    ).fetchone()
                    if row is not None:
                        event = self._event_from_row(row)
                        if (
                            event.event_type != _PAPER_ORDER_OPENED
                            or event.occurred_at_utc != occurred_text
                            or json.loads(event.payload_json) != payload
                        ):
                            raise PaperJournalIntegrityError(
                                "duplicate paper order opening differs from its accepted identity"
                            )
                        connection.execute("COMMIT")
                        return PaperOrderOpenResult(state.freeze(), event, True)
                    if occurred_at_utc < _parse_utc_text(state.last_event_at_utc):
                        raise PaperIntentRejected("paper order opening timestamp regressed")
                    event = self._append_record(
                        connection,
                        session_id=state.session_id,
                        command_id=command_id,
                        event_type=_PAPER_ORDER_OPENED,
                        occurred_at_utc=occurred_at_utc,
                        payload=payload,
                        previous_hash=state.last_hash,
                        sequence=state.last_sequence + 1,
                    )
                    final_state = self._replay(connection)
                    if final_state is None:
                        raise PaperJournalIntegrityError("paper order opening did not replay")
                    connection.execute("COMMIT")
                    return PaperOrderOpenResult(final_state.freeze(), event, False)
                except Exception:
                    if connection.in_transaction:
                        connection.execute("ROLLBACK")
                    raise
        except (PaperIntentRejected, PaperJournalError):
            raise
        except sqlite3.Error as exc:
            raise PaperPersistenceError("paper order opening was not confirmed durable") from exc

    def apply_paper_order_market_event(
        self,
        *,
        order_id: str,
        evaluation_payload: dict[str, object],
        quote_id: str,
        reason_code: str,
        source_identity: str,
        occurred_at_utc: datetime,
        command: PaperCommand | None,
        decision_evidence_sha256: str | None,
    ) -> PaperOrderMarketEventResult:
        """Atomically persist one event evaluation and any linked paper fill/status."""
        if (
            type(order_id) is not str
            or re.fullmatch(r"[A-Za-z0-9_.:-]{1,160}", order_id) is None
            or type(evaluation_payload) is not dict
            or type(quote_id) is not str
            or re.fullmatch(r"[A-Za-z0-9_-]{1,80}", quote_id) is None
            or type(reason_code) is not str
            or not reason_code
            or len(reason_code) > 160
            or type(source_identity) is not str
            or re.fullmatch(r"[0-9a-f]{64}", source_identity) is None
            or (
                decision_evidence_sha256 is not None
                and (
                    type(decision_evidence_sha256) is not str
                    or re.fullmatch(r"[0-9a-f]{64}", decision_evidence_sha256) is None
                )
            )
        ):
            raise PaperIntentRejected("paper market-event journal identity is invalid")
        self._require_timestamp(occurred_at_utc, "paper market-event evaluation timestamp")
        event_id = evaluation_payload.get("market_event_id")
        if type(event_id) is not str or re.fullmatch(r"[0-9a-f]{64}", event_id) is None:
            raise PaperIntentRejected("paper market event requires a SHA-256 identity")
        event_side_raw = evaluation_payload.get("side", OrderSide.BUY.value)
        if not isinstance(event_side_raw, str):
            raise PaperIntentRejected("market-event evaluation side is invalid")
        try:
            event_side = OrderSide(event_side_raw)
        except (TypeError, ValueError) as exc:
            raise PaperIntentRejected("market-event evaluation side is invalid") from exc
        if command is not None:
            estimated_quantity = _decimal_from_payload(
                evaluation_payload, "estimated_fill_quantity_eth"
            )
            estimated_price_raw = evaluation_payload.get(
                "estimated_fill_price_usdc_per_eth"
            )
            estimated_price = (
                Decimal(estimated_price_raw)
                if type(estimated_price_raw) is str
                else None
            )
            estimated_fee = _decimal_from_payload(
                evaluation_payload, "estimated_fee_usdc"
            )
            if (
                command.fill.side is not event_side
                or command.intent.order.side is not event_side
                or command.fill.paper_order_id != order_id
                or command.fill.timestamp != occurred_at_utc
                or command.intent.order.created_at != occurred_at_utc
                or command.fill.provenance_label != PAPER_PUBLIC_MARKET_LABEL
                or command.fill.quantity != estimated_quantity
                or command.fill.price != estimated_price
                or command.fill.fee != estimated_fee
            ):
                raise PaperIntentRejected(
                    "market-event fill differs from its evaluated price, size, fee, or side"
                )

        try:
            with self._lock, self._connect() as connection:
                self._verify_schema(connection)
                self._integrity_check(connection)
                connection.execute("BEGIN IMMEDIATE")
                try:
                    state = self._replay(connection)
                    if state is None:
                        raise PaperJournalIntegrityError("paper journal has no opening event")
                    order = state.paper_orders.get(order_id)
                    if order is None or not order.is_open:
                        raise PaperIntentRejected("paper order is not open for event evaluation")
                    if order.side is not event_side:
                        raise PaperIntentRejected("market event side differs from its pending order")
                    if source_identity != order.source_identity:
                        raise PaperIntentRejected("market event changed the frozen order identity")
                    evaluation_id = self.paper_order_evaluation_command_id(
                        state.session_id, order_id, event_id
                    )
                    evaluation_occurred = occurred_at_utc.isoformat(
                        timespec="microseconds"
                    ).replace("+00:00", "Z")
                    evaluation_row = connection.execute(
                        "SELECT sequence, command_id, event_type, record_json, "
                        "previous_hash, event_hash "
                        "FROM paper_events WHERE command_id = ?",
                        (evaluation_id,),
                    ).fetchone()
                    if evaluation_row is not None:
                        evaluation_event = self._event_from_row(evaluation_row)
                        if (
                            evaluation_event.event_type != _PAPER_ORDER_EVALUATION
                            or evaluation_event.occurred_at_utc != evaluation_occurred
                            or json.loads(evaluation_event.payload_json) != evaluation_payload
                        ):
                            raise PaperJournalIntegrityError(
                                "duplicate market event differs from its accepted evaluation"
                            )
                        decision_event = fill_event = status_event = None
                        if command is not None:
                            decision_id = self.paper_decision_command_id(
                                state.session_id, quote_id
                            )
                            status_update_id = f"evt-{event_id}"
                            status_id = self.paper_order_status_command_id(
                                state.session_id, order_id, status_update_id
                            )
                            decision_event = self._event_by_command(connection, decision_id)
                            fill_event = self._event_by_command(
                                connection, command.intent.command_id
                            )
                            status_event = self._event_by_command(connection, status_id)
                            if any(
                                item is None
                                for item in (decision_event, fill_event, status_event)
                            ):
                                raise PaperJournalIntegrityError(
                                    "accepted market fill is missing an atomic journal record"
                                )
                        connection.execute("COMMIT")
                        return PaperOrderMarketEventResult(
                            state=state.freeze(),
                            evaluation_event=evaluation_event,
                            decision_event=decision_event,
                            fill_event=fill_event,
                            status_event=status_event,
                            already_applied=True,
                        )

                    if occurred_at_utc < _parse_utc_text(state.last_event_at_utc):
                        raise PaperIntentRejected("paper market-event timestamp regressed")
                    evaluation_event = self._append_record(
                        connection,
                        session_id=state.session_id,
                        command_id=evaluation_id,
                        event_type=_PAPER_ORDER_EVALUATION,
                        occurred_at_utc=occurred_at_utc,
                        payload=evaluation_payload,
                        previous_hash=state.last_hash,
                        sequence=state.last_sequence + 1,
                    )
                    state = self._replay(connection)
                    if state is None:
                        raise PaperJournalIntegrityError("market-event evaluation did not replay")
                    if command is None:
                        connection.execute("COMMIT")
                        return PaperOrderMarketEventResult(
                            state=state.freeze(),
                            evaluation_event=evaluation_event,
                            decision_event=None,
                            fill_event=None,
                            status_event=None,
                            already_applied=False,
                        )
                    if (
                        command.intent.fixture_id != state.fixture_id
                        or command.fill.paper_order_id != order_id
                        or command.fill.quantity > order.remaining_quantity
                        or command.fill.quantity <= 0
                        or (
                            order.side is OrderSide.SELL
                            and (
                                command.fill.quantity != order.requested_quantity
                                or command.fill.quantity != state.position_quantity
                            )
                        )
                    ):
                        raise PaperIntentRejected(
                            "market-event fill exceeds its frozen paper order"
                        )
                    decision_id = self.paper_decision_command_id(state.session_id, quote_id)
                    if state.paper_decision_source_identity not in {None, source_identity}:
                        raise PaperIntentRejected("paper decision source identity changed")
                    decision_payload: dict[str, object] = {
                        "action": "BUY" if order.side is OrderSide.BUY else "CLOSE",
                        "fill_command_id": command.intent.command_id,
                        "fixture_id": state.fixture_id,
                        "provenance": PAPER_PUBLIC_MARKET_LABEL,
                        "quote_id": quote_id,
                        "reason_code": reason_code,
                        "source_identity": source_identity,
                    }
                    if decision_evidence_sha256 is not None:
                        decision_payload["decision_evidence_sha256"] = decision_evidence_sha256
                    decision_event = self._append_record(
                        connection,
                        session_id=state.session_id,
                        command_id=decision_id,
                        event_type=_PAPER_DECISION,
                        occurred_at_utc=occurred_at_utc,
                        payload=decision_payload,
                        previous_hash=state.last_hash,
                        sequence=state.last_sequence + 1,
                    )
                    PaperGuard.validate(
                        command,
                        cash_balance=state.cash_balance,
                        position_quantity=state.position_quantity,
                        opened_once=state.opened_once,
                    )
                    fill_event = self._append_record(
                        connection,
                        session_id=state.session_id,
                        command_id=command.intent.command_id,
                        event_type=(
                            "PAPER_BUY_OPEN"
                            if order.side is OrderSide.BUY
                            else "PAPER_SELL_CLOSE"
                        ),
                        occurred_at_utc=occurred_at_utc,
                        payload=self._command_payload(command, state=state),
                        previous_hash=decision_event.event_hash,
                        sequence=state.last_sequence + 2,
                    )
                    state = self._replay(connection)
                    if state is None:
                        raise PaperJournalIntegrityError("linked paper fill did not replay")
                    updated_order = state.paper_orders[order_id]
                    filled_quantity = order.filled_quantity + command.fill.quantity
                    terminal = filled_quantity == order.requested_quantity
                    status_update_id = f"evt-{event_id}"
                    status_payload: dict[str, object] = {
                        "fill_intent_id": order_id,
                        "filled_quantity": _decimal_text(filled_quantity),
                        "instrument_id": order.instrument_id,
                        "order_id": order_id,
                        "reason_code": (
                            "ESTIMATED_DISPLAYED_ASK_DEPTH_FILL"
                            if order.side is OrderSide.BUY
                            else "ESTIMATED_FULL_POSITION_BID_DEPTH_EXIT"
                        ),
                        "requested_quantity": _decimal_text(order.requested_quantity),
                        "reserved_cash_usdc": _decimal_text(updated_order.reserved_cash_usdc),
                        "reserved_risk_usdc": _decimal_text(updated_order.reserved_risk_usdc),
                        "side": order.side.value,
                        "source_identity": order.source_identity,
                        "status": (
                            PaperOrderStatus.FILLED.value
                            if terminal
                            else PaperOrderStatus.PARTIALLY_FILLED.value
                        ),
                        "update_id": status_update_id,
                    }
                    status_event = self._append_record(
                        connection,
                        session_id=state.session_id,
                        command_id=self.paper_order_status_command_id(
                            state.session_id, order_id, status_update_id
                        ),
                        event_type=_PAPER_ORDER_STATUS,
                        occurred_at_utc=occurred_at_utc,
                        payload=status_payload,
                        previous_hash=state.last_hash,
                        sequence=state.last_sequence + 1,
                    )
                    final_state = self._replay(connection)
                    if final_state is None:
                        raise PaperJournalIntegrityError("paper market event did not fully replay")
                    connection.execute("COMMIT")
                    return PaperOrderMarketEventResult(
                        state=final_state.freeze(),
                        evaluation_event=evaluation_event,
                        decision_event=decision_event,
                        fill_event=fill_event,
                        status_event=status_event,
                        already_applied=False,
                    )
                except Exception:
                    if connection.in_transaction:
                        connection.execute("ROLLBACK")
                    raise
        except (PaperIntentRejected, PaperInsufficientCash, PaperJournalError):
            raise
        except sqlite3.Error as exc:
            raise PaperPersistenceError("paper market event was not confirmed durable") from exc

    @staticmethod
    def _event_by_command(
        connection: sqlite3.Connection, command_id: str
    ) -> PaperJournalEvent | None:
        row = connection.execute(
            "SELECT sequence, command_id, event_type, record_json, previous_hash, event_hash "
            "FROM paper_events WHERE command_id = ?",
            (command_id,),
        ).fetchone()
        return None if row is None else PaperJournal._event_from_row(row)

    def record_paper_order_status(
        self,
        *,
        order_id: str,
        update_id: str,
        instrument_id: str,
        side: OrderSide,
        requested_quantity: Decimal,
        filled_quantity: Decimal,
        reserved_risk_usdc: Decimal,
        status: PaperOrderStatus,
        source_identity: str,
        reason_code: str,
        occurred_at_utc: datetime,
        fill_intent_id: str | None = None,
        reserved_cash_usdc: Decimal | None = None,
    ) -> PaperOrderStatusResult:
        """Append one idempotent paper order transition to the accounting hash chain."""
        if (
            type(order_id) is not str
            or re.fullmatch(r"[A-Za-z0-9_.:-]{1,160}", order_id) is None
            or type(update_id) is not str
            or re.fullmatch(r"[A-Za-z0-9_-]{1,80}", update_id) is None
            or type(instrument_id) is not str
            or not instrument_id.startswith("ETH_USDC-")
            or len(instrument_id) > 160
            or type(side) is not OrderSide
            or type(status) is not PaperOrderStatus
            or type(source_identity) is not str
            or re.fullmatch(r"[0-9a-f]{64}", source_identity) is None
            or type(reason_code) is not str
            or not reason_code
            or len(reason_code) > 160
            or (fill_intent_id is not None and type(fill_intent_id) is not str)
        ):
            raise PaperIntentRejected("paper order status identity is invalid")
        for value, name in (
            (requested_quantity, "requested quantity"),
            (filled_quantity, "filled quantity"),
            (reserved_risk_usdc, "reserved risk"),
        ):
            if type(value) is not Decimal or not value.is_finite() or value < 0:
                raise PaperIntentRejected(f"paper order {name} must be a nonnegative Decimal")
        if reserved_cash_usdc is not None and (
            type(reserved_cash_usdc) is not Decimal
            or not reserved_cash_usdc.is_finite()
            or reserved_cash_usdc < 0
        ):
            raise PaperIntentRejected("paper order reserved cash must be a nonnegative Decimal")
        if (
            requested_quantity == 0
            or filled_quantity > requested_quantity
            or reserved_risk_usdc > Decimal("5")
        ):
            raise PaperIntentRejected("paper order amounts exceed the lifecycle bounds")
        self._require_timestamp(occurred_at_utc, "paper order update timestamp")
        payload: dict[str, object] = {
            "fill_intent_id": fill_intent_id,
            "filled_quantity": _decimal_text(filled_quantity),
            "instrument_id": instrument_id,
            "order_id": order_id,
            "reason_code": reason_code,
            "requested_quantity": _decimal_text(requested_quantity),
            "reserved_risk_usdc": _decimal_text(reserved_risk_usdc),
            "side": side.value,
            "source_identity": source_identity,
            "status": status.value,
            "update_id": update_id,
        }
        if reserved_cash_usdc is not None:
            payload["reserved_cash_usdc"] = _decimal_text(reserved_cash_usdc)
        try:
            with self._lock, self._connect() as connection:
                self._verify_schema(connection)
                self._integrity_check(connection)
                connection.execute("BEGIN IMMEDIATE")
                try:
                    state = self._replay(connection)
                    if state is None:
                        raise PaperJournalIntegrityError("paper journal has no opening event")
                    command_id = self.paper_order_status_command_id(
                        state.session_id, order_id, update_id
                    )
                    occurred_text = occurred_at_utc.isoformat(timespec="microseconds").replace(
                        "+00:00", "Z"
                    )
                    row = connection.execute(
                        "SELECT sequence, command_id, event_type, record_json, "
                        "previous_hash, event_hash "
                        "FROM paper_events WHERE command_id = ?",
                        (command_id,),
                    ).fetchone()
                    if row is not None:
                        event = self._event_from_row(row)
                        if (
                            event.event_type != _PAPER_ORDER_STATUS
                            or event.occurred_at_utc != occurred_text
                            or json.loads(event.payload_json) != payload
                        ):
                            raise PaperJournalIntegrityError(
                                "duplicate paper order update differs from its accepted identity"
                            )
                        connection.execute("COMMIT")
                        return PaperOrderStatusResult(state.freeze(), event, True)
                    if occurred_at_utc < _parse_utc_text(state.last_event_at_utc):
                        raise PaperIntentRejected("paper order timestamp regressed")
                    event = self._append_record(
                        connection,
                        session_id=state.session_id,
                        command_id=command_id,
                        event_type=_PAPER_ORDER_STATUS,
                        occurred_at_utc=occurred_at_utc,
                        payload=payload,
                        previous_hash=state.last_hash,
                        sequence=state.last_sequence + 1,
                    )
                    final_state = self._replay(connection)
                    if final_state is None:
                        raise PaperJournalIntegrityError("paper order update did not replay")
                    connection.execute("COMMIT")
                    return PaperOrderStatusResult(final_state.freeze(), event, False)
                except Exception:
                    if connection.in_transaction:
                        connection.execute("ROLLBACK")
                    raise
        except (PaperIntentRejected, PaperJournalError):
            raise
        except sqlite3.Error as exc:
            raise PaperPersistenceError("paper order update was not confirmed durable") from exc

    def apply_synthetic_decision(
        self,
        *,
        quote_id: str,
        action: str,
        reason_code: str,
        source_identity: str,
        occurred_at_utc: datetime,
        command: PaperCommand | None,
        provenance_label: str = SYNTHETIC_FIXTURE_LABEL,
        decision_evidence_sha256: str | None = None,
    ) -> PaperDecisionResult:
        """Atomically hash-link one paper decision and any resulting simulated fill."""
        if (
            type(quote_id) is not str
            or re.fullmatch(r"[A-Za-z0-9_-]{1,80}", quote_id) is None
            or type(action) is not str
            or action not in _PAPER_DECISION_ACTIONS
            or type(reason_code) is not str
            or not reason_code
            or len(reason_code) > 160
            or type(source_identity) is not str
            or re.fullmatch(r"[0-9a-f]{64}", source_identity) is None
            or provenance_label not in PAPER_PROVENANCE_LABELS
            or (
                decision_evidence_sha256 is not None
                and (
                    type(decision_evidence_sha256) is not str
                    or re.fullmatch(r"[0-9a-f]{64}", decision_evidence_sha256) is None
                )
            )
        ):
            raise PaperIntentRejected("synthetic paper decision identity is invalid")
        self._require_timestamp(occurred_at_utc, "paper decision timestamp")
        expected_side = {"BUY": OrderSide.BUY, "CLOSE": OrderSide.SELL}.get(action)
        if (expected_side is None) != (command is None):
            raise PaperIntentRejected("paper decision action and fill command do not match")
        if command is not None and (
            command.fill.side is not expected_side
            or command.fill.timestamp != occurred_at_utc
            or command.fill.provenance_label != provenance_label
        ):
            raise PaperIntentRejected("paper decision fill side or timestamp does not match")

        try:
            with self._lock, self._connect() as connection:
                self._verify_schema(connection)
                self._integrity_check(connection)
                connection.execute("BEGIN IMMEDIATE")
                try:
                    state = self._replay(connection)
                    if state is None:
                        raise PaperJournalIntegrityError("paper journal has no opening event")
                    decision_id = self.paper_decision_command_id(state.session_id, quote_id)
                    fill_command_id = command.intent.command_id if command is not None else None
                    expected_decision_payload: dict[str, object] = {
                        "action": action,
                        "fill_command_id": fill_command_id,
                        "fixture_id": state.fixture_id,
                        "provenance": provenance_label,
                        "quote_id": quote_id,
                        "reason_code": reason_code,
                        "source_identity": source_identity,
                    }
                    if (
                        command is not None
                        and command.fill.execution_kind == "OPTION_EXPIRY_SETTLEMENT"
                    ):
                        expected_decision_payload["execution_kind"] = command.fill.execution_kind
                    if decision_evidence_sha256 is not None:
                        expected_decision_payload["decision_evidence_sha256"] = decision_evidence_sha256
                    decision_row = connection.execute(
                        "SELECT sequence, command_id, event_type, record_json, previous_hash, event_hash "
                        "FROM paper_events WHERE command_id = ?",
                        (decision_id,),
                    ).fetchone()
                    if decision_row is not None:
                        decision_event = self._event_from_row(decision_row)
                        if (
                            decision_event.event_type != _PAPER_DECISION
                            or decision_event.session_id != state.session_id
                            or decision_event.occurred_at_utc
                            != occurred_at_utc.isoformat(timespec="microseconds").replace("+00:00", "Z")
                            or json.loads(decision_event.payload_json) != expected_decision_payload
                        ):
                            raise PaperJournalIntegrityError(
                                "duplicate paper decision differs from the accepted identity"
                            )
                        fill_event: PaperJournalEvent | None = None
                        if command is not None:
                            row = connection.execute(
                                "SELECT sequence, command_id, event_type, record_json, previous_hash, event_hash "
                                "FROM paper_events WHERE command_id = ?",
                                (command.intent.command_id,),
                            ).fetchone()
                            if row is None:
                                raise PaperJournalIntegrityError(
                                    "accepted paper decision is missing its fill event"
                                )
                            fill_event = self._event_from_row(row)
                            self._verify_decision_fill_matches(fill_event, command)
                        connection.execute("COMMIT")
                        return PaperDecisionResult(
                            state=state.freeze(),
                            decision_event=decision_event,
                            fill_event=fill_event,
                            already_applied=True,
                        )

                    if command is not None:
                        existing_fill = connection.execute(
                            "SELECT 1 FROM paper_events WHERE command_id = ?",
                            (command.intent.command_id,),
                        ).fetchone()
                        if existing_fill is not None:
                            raise PaperJournalIntegrityError(
                                "paper fill exists without its hash-linked decision"
                            )
                    if occurred_at_utc < _parse_utc_text(state.last_event_at_utc):
                        raise PaperIntentRejected("paper decision timestamp regressed")

                    decision_event = self._append_record(
                        connection,
                        session_id=state.session_id,
                        command_id=decision_id,
                        event_type=_PAPER_DECISION,
                        occurred_at_utc=occurred_at_utc,
                        payload=expected_decision_payload,
                        previous_hash=state.last_hash,
                        sequence=state.last_sequence + 1,
                    )
                    fill_event = None
                    if command is not None:
                        if command.intent.fixture_id != state.fixture_id:
                            raise PaperIntentRejected("paper decision fill fixture identity changed")
                        PaperGuard.validate(
                            command,
                            cash_balance=state.cash_balance,
                            position_quantity=state.position_quantity,
                            opened_once=state.opened_once,
                        )
                        event_type = (
                            "PAPER_BUY_OPEN"
                            if command.fill.side is OrderSide.BUY
                            else _ETH_OPTION_EXPIRY_SETTLED
                            if command.fill.execution_kind == "OPTION_EXPIRY_SETTLEMENT"
                            else "PAPER_SELL_CLOSE"
                        )
                        fill_event = self._append_record(
                            connection,
                            session_id=state.session_id,
                            command_id=command.intent.command_id,
                            event_type=event_type,
                            occurred_at_utc=command.fill.timestamp,
                            payload=self._command_payload(command, state=state),
                            previous_hash=decision_event.event_hash,
                            sequence=state.last_sequence + 2,
                        )
                    final_state = self._replay(connection)
                    if final_state is None:
                        raise PaperJournalIntegrityError(
                            "paper decision did not produce replayable state"
                        )
                    connection.execute("COMMIT")
                    return PaperDecisionResult(
                        state=final_state.freeze(),
                        decision_event=decision_event,
                        fill_event=fill_event,
                        already_applied=False,
                    )
                except Exception:
                    if connection.in_transaction:
                        connection.execute("ROLLBACK")
                    raise
        except (PaperIntentRejected, PaperInsufficientCash, PaperJournalError):
            raise
        except sqlite3.Error as exc:
            raise PaperPersistenceError("paper decision was not confirmed durable") from exc

    @staticmethod
    def _event_from_row(row: tuple[object, ...]) -> PaperJournalEvent:
        try:
            if len(row) != 6 or type(row[0]) is not int or row[0] < 1:
                raise PaperJournalIntegrityError("paper event row sequence is invalid")
            record = json.loads(str(row[3]))
            return PaperJournalEvent(
                sequence=row[0],
                session_id=str(record["session_id"]),
                command_id=str(row[1]),
                event_type=str(row[2]),
                occurred_at_utc=str(record["occurred_at_utc"]),
                payload_json=_canonical_json(record["payload"]),
                previous_hash=str(row[4]),
                event_hash=str(row[5]),
            )
        except (json.JSONDecodeError, KeyError, TypeError, ValueError) as exc:
            raise PaperJournalIntegrityError("paper event row is malformed") from exc

    @staticmethod
    def _verify_decision_fill_matches(event: PaperJournalEvent, command: PaperCommand) -> None:
        try:
            payload = json.loads(event.payload_json)
        except (json.JSONDecodeError, TypeError) as exc:
            raise PaperJournalIntegrityError("paper decision fill payload is malformed") from exc
        fill = command.fill
        order = command.intent.order
        expected = {
            "fill_id": fill.fill_id,
            "fixture_id": fill.fixture_id,
            "instrument": fill.instrument,
            "intent_id": order.intent_id,
            "mode": order.mode.value,
            "provenance": fill.provenance_label,
            "side": fill.side.value,
            "strategy_id": order.strategy_id,
            "fee": _decimal_text(fill.fee),
            "price": _decimal_text(fill.price),
            "quantity": _decimal_text(fill.quantity),
        }
        if fill.execution_kind == "OPTION_EXPIRY_SETTLEMENT":
            expected["execution_kind"] = fill.execution_kind
        if fill.evidence_sha256 is not None:
            expected["evidence_sha256"] = fill.evidence_sha256
        if fill.risk_reservation_usdc is not None:
            expected["risk_reservation_usdc"] = _decimal_text(fill.risk_reservation_usdc)
        expected_type = (
            "PAPER_BUY_OPEN"
            if fill.side is OrderSide.BUY
            else _ETH_OPTION_EXPIRY_SETTLED
            if fill.execution_kind == "OPTION_EXPIRY_SETTLEMENT"
            else "PAPER_SELL_CLOSE"
        )
        if (
            event.event_type != expected_type
            or event.command_id != command.intent.command_id
            or event.session_id == ""
            or any(payload.get(key) != value for key, value in expected.items())
            or event.occurred_at_utc
            != fill.timestamp.isoformat(timespec="microseconds").replace("+00:00", "Z")
        ):
            raise PaperJournalIntegrityError("paper decision fill differs from the accepted command")

    def apply(self, command: PaperCommand) -> PaperCommandResult:
        if type(command) is not PaperCommand:
            raise TypeError("paper journal accepts only a typed PaperCommand")
        try:
            with self._lock, self._connect() as connection:
                self._verify_schema(connection)
                self._integrity_check(connection)
                connection.execute("BEGIN IMMEDIATE")
                try:
                    state = self._replay(connection)
                    if state is None:
                        raise PaperJournalIntegrityError("paper journal has no opening event")
                    if command.fill.timestamp < _parse_utc_text(state.last_event_at_utc):
                        raise PaperIntentRejected("paper command timestamp regressed")
                    if command.fill.side is OrderSide.SELL and (
                        command.intent.option_contract != state.option_contract
                    ):
                        raise PaperIntentRejected(
                            "paper close must match the open synthetic option contract"
                        )
                    duplicate = connection.execute(
                        "SELECT 1 FROM paper_events WHERE command_id = ?",
                        (command.intent.command_id,),
                    ).fetchone()
                    if duplicate is not None:
                        raise PaperDuplicateCommand("paper command ID was already accepted")
                    PaperGuard.validate(
                        command,
                        cash_balance=state.cash_balance,
                        position_quantity=state.position_quantity,
                        opened_once=state.opened_once,
                    )
                    event_type = (
                        "PAPER_BUY_OPEN"
                        if command.intent.order.side is OrderSide.BUY
                        else _ETH_OPTION_EXPIRY_SETTLED
                        if command.fill.execution_kind == "OPTION_EXPIRY_SETTLEMENT"
                        else "PAPER_SELL_CLOSE"
                    )
                    payload = self._command_payload(command, state=state)
                    event = self._append_record(
                        connection,
                        session_id=state.session_id,
                        command_id=command.intent.command_id,
                        event_type=event_type,
                        occurred_at_utc=command.fill.timestamp,
                        payload=payload,
                        previous_hash=state.last_hash,
                        sequence=state.last_sequence + 1,
                    )
                    connection.execute("COMMIT")
                    final_state = self._replay(connection)
                    if final_state is None:
                        raise PaperJournalIntegrityError(
                            "paper command did not produce replayable state"
                        )
                    return PaperCommandResult(final_state.freeze(), event)
                except Exception:
                    if connection.in_transaction:
                        connection.execute("ROLLBACK")
                    raise
        except (
            PaperDuplicateCommand,
            PaperInsufficientCash,
            PaperIntentRejected,
            PaperJournalError,
        ):
            raise
        except sqlite3.Error as exc:
            raise PaperPersistenceError("paper command was not confirmed durable") from exc

    @staticmethod
    def _command_payload(command: PaperCommand, *, state: _ReplayState) -> dict[str, object]:
        quantity = command.fill.quantity
        price = command.fill.price
        fee = command.fill.fee
        with localcontext() as context:
            context.prec = _DECIMAL_PRECISION
            notional = quantity * price
            if command.fill.side is OrderSide.BUY:
                cash_delta = -(notional + fee)
                position_delta = quantity
                realized_delta = Decimal(0)
            else:
                cash_delta = notional - fee
                position_delta = -quantity
                realized_delta = cash_delta - state.cost_basis
        payload: dict[str, object] = {
            "cash_delta": _decimal_text(cash_delta),
            "fee": _decimal_text(fee),
            "fill_id": command.fill.fill_id,
            "fixture_id": command.intent.fixture_id,
            "instrument": command.fill.instrument,
            "intent_id": command.intent.order.intent_id,
            "mode": command.intent.order.mode.value,
            "position_delta": _decimal_text(position_delta),
            "price": _decimal_text(price),
            "provenance": command.fill.provenance_label,
            "quantity": _decimal_text(quantity),
            "realized_pnl_delta": _decimal_text(realized_delta),
            "side": command.fill.side.value,
            "strategy_id": command.intent.order.strategy_id,
        }
        if command.fill.execution_kind == "OPTION_EXPIRY_SETTLEMENT":
            payload["execution_kind"] = command.fill.execution_kind
        if command.fill.evidence_sha256 is not None:
            payload["evidence_sha256"] = command.fill.evidence_sha256
        if command.fill.risk_reservation_usdc is not None:
            payload["risk_reservation_usdc"] = _decimal_text(command.fill.risk_reservation_usdc)
        if command.fill.paper_order_id is not None:
            payload["paper_order_id"] = command.fill.paper_order_id
        if command.intent.option_contract is not None:
            payload[_OPTION_CONTRACT_KEY] = _option_contract_payload(
                command.intent.option_contract
            )
        return payload

    def state(self) -> PaperJournalState:
        try:
            with self._lock, self._connect() as connection:
                self._verify_schema(connection)
                state = self._replay(connection)
                if state is None:
                    raise PaperJournalIntegrityError("paper journal has no opening event")
                return state.freeze()
        except PaperJournalError:
            raise
        except sqlite3.Error as exc:
            raise PaperPersistenceError("paper journal state could not be read") from exc

    def events(self) -> tuple[PaperJournalEvent, ...]:
        try:
            with self._lock, self._connect() as connection:
                self._verify_schema(connection)
                self._replay(connection)
                rows = connection.execute(
                    "SELECT sequence, command_id, event_type, record_json, "
                    "previous_hash, event_hash "
                    "FROM paper_events ORDER BY sequence"
                ).fetchall()
        except PaperJournalError:
            raise
        except sqlite3.Error as exc:
            raise PaperPersistenceError("paper journal events could not be read") from exc
        events: list[PaperJournalEvent] = []
        for sequence, command_id, event_type, record_json, previous_hash, event_hash in rows:
            record = json.loads(record_json)
            events.append(
                PaperJournalEvent(
                    sequence=int(sequence),
                    session_id=str(record["session_id"]),
                    command_id=str(command_id),
                    event_type=str(event_type),
                    occurred_at_utc=str(record["occurred_at_utc"]),
                    payload_json=_canonical_json(record["payload"]),
                    previous_hash=str(previous_hash),
                    event_hash=str(event_hash),
                )
            )
        return tuple(events)
