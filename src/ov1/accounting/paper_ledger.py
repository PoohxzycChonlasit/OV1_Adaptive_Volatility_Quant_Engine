"""Append-only SQLite journal for the synthetic fixture-only paper path."""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import threading
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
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
_PAPER_DECISION = "PAPER_DECISION"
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

    @property
    def net_pnl_if_flat(self) -> Decimal | None:
        if self.position_quantity != 0:
            return None
        return _exact_subtract(self.cash_balance, self.initial_cash)

    @property
    def equity_usdc(self) -> Decimal | None:
        """Cash is equity only while flat; open-position liquidation is unknown."""
        return self.cash_balance if self.position_quantity == 0 else None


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
        session_opened_at_utc: datetime | None = None,
    ) -> None:
        self.path = self._validate_database_path(database_path)
        self._lock = threading.RLock()
        supplied = (session_id, fixture_id, starting_cash)
        if any(value is not None for value in supplied) and any(
            value is None for value in supplied
        ):
            raise ValueError("new paper journals require session, fixture, and starting cash")
        if session_opened_at_utc is not None:
            self._require_timestamp(session_opened_at_utc, "session_opened_at_utc")
            if session_id is None:
                raise ValueError("session_opened_at_utc requires an explicit new session")
        if session_id is not None:
            self._require_identifier(session_id, "session_id")
            self._require_identifier(fixture_id, "fixture_id")
            self._require_amount(starting_cash, "starting_cash", allow_zero=False)
        self._initialize(
            session_id=session_id,
            fixture_id=fixture_id,
            starting_cash=starting_cash,
            session_opened_at_utc=session_opened_at_utc,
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
        session_opened_at_utc: datetime | None,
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
                        session_opened_at_utc=session_opened_at_utc,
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
                if session_opened_at_utc is not None and (
                    _parse_utc_text(state.session_opened_at_utc) != session_opened_at_utc
                ):
                    raise PaperJournalIntegrityError(
                        "paper database has a different session opening timestamp"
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
        session_opened_at_utc: datetime | None,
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
                "provenance": SYNTHETIC_FIXTURE_LABEL,
            }
            self._append_record(
                connection,
                session_id=session_id,
                command_id=f"{session_id}:SESSION_OPENED",
                event_type="SESSION_OPENED",
                occurred_at_utc=session_opened_at_utc or datetime.now(UTC),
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
                    expected_type = "PAPER_BUY_OPEN" if action == "BUY" else "PAPER_SELL_CLOSE"
                    pending_decision_fill = (
                        expected_type,
                        str(record["payload"].get("fill_command_id")),
                        str(record["occurred_at_utc"]),
                    )
            event_payload = record["payload"]
            projection_source_identity = event_payload.get("source_identity")
            if event_type in {"PAPER_BUY_OPEN", "PAPER_SELL_CLOSE"} and replay is not None:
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
            if payload.get("provenance") != SYNTHETIC_FIXTURE_LABEL:
                raise PaperJournalIntegrityError("paper session provenance is not synthetic")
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
            payload_keys_with_risk = payload_keys | {
                "risk_decision",
                "risk_decision_identity",
            }
            if frozenset(payload) not in {frozenset(payload_keys), frozenset(payload_keys_with_risk)}:
                raise PaperJournalIntegrityError("paper decision payload shape is invalid")
            action = payload.get("action")
            quote_id = payload.get("quote_id")
            reason_code = payload.get("reason_code")
            source_identity = payload.get("source_identity")
            fill_command_id = payload.get("fill_command_id")
            risk_decision_identity = payload.get("risk_decision_identity")
            risk_decision = payload.get("risk_decision")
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
                or payload.get("provenance") != SYNTHETIC_FIXTURE_LABEL
                or (
                    risk_decision_identity is not None
                    and (
                        type(risk_decision_identity) is not str
                        or re.fullmatch(r"[0-9a-f]{64}", risk_decision_identity) is None
                    )
                )
                or (
                    risk_decision_identity is not None
                    and (
                        type(risk_decision) is not dict
                        or hashlib.sha256(_canonical_json(risk_decision).encode("utf-8")).hexdigest()
                        != risk_decision_identity
                    )
                )
                or (risk_decision_identity is None and risk_decision is not None)
                or command_id != self.paper_decision_command_id(session_id, quote_id)
                or quote_id in state.paper_decision_quote_ids
            ):
                raise PaperJournalIntegrityError("paper decision identity or provenance is invalid")
            requires_fill = action in {"BUY", "CLOSE"}
            if requires_fill:
                if type(fill_command_id) is not str or not fill_command_id:
                    raise PaperJournalIntegrityError("exposure decision must reference its fill")
            elif fill_command_id is not None:
                raise PaperJournalIntegrityError("non-exposure decision cannot reference a fill")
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
        if payload_keys not in (required, required | {_OPTION_CONTRACT_KEY}):
            raise PaperJournalIntegrityError("paper command payload shape is invalid")
        if payload.get("fixture_id") != state.fixture_id:
            raise PaperJournalIntegrityError("paper command fixture identity changed")
        if (
            payload.get("instrument") not in {
                SYNTHETIC_LONG_CALL_INSTRUMENT,
                SYNTHETIC_LONG_PUT_INSTRUMENT,
            }
            or payload.get("mode") != OrderMode.PAPER.value
            or payload.get("strategy_id") != SYNTHETIC_STRATEGY_ID
            or payload.get("provenance") != SYNTHETIC_FIXTURE_LABEL
        ):
            raise PaperJournalIntegrityError("paper command escaped the fixture-only contract")
        contract = (
            _option_contract_from_payload(payload[_OPTION_CONTRACT_KEY])
            if _OPTION_CONTRACT_KEY in payload
            else None
        )
        instrument = payload.get("instrument")
        if contract is not None:
            if instrument != _option_instrument(contract.option_type):
                raise PaperJournalIntegrityError("paper instrument and option type do not match")
        elif instrument != SYNTHETIC_LONG_CALL_INSTRUMENT:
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
        if quantity <= 0 or price <= 0 or fee < 0:
            raise PaperJournalIntegrityError("paper fill amounts are outside their valid domain")

        with localcontext() as context:
            context.prec = _DECIMAL_PRECISION
            notional = quantity * price
            if event_type == "PAPER_BUY_OPEN":
                if (
                    payload.get("side") != OrderSide.BUY.value
                    or state.opened_once
                    or state.position_quantity != 0
                    or state.pending_expiry_identity is not None
                ):
                    raise PaperJournalIntegrityError(
                        "paper journal contains an invalid opening buy"
                    )
                expected_cash_delta = -(notional + fee)
                if cash_delta != expected_cash_delta or position_delta != quantity:
                    raise PaperJournalIntegrityError("paper buy ledger arithmetic is inconsistent")
                if realized_delta != 0 or state.cash_balance + cash_delta < 0:
                    raise PaperJournalIntegrityError("paper buy cash or P&L invariant failed")
                state.cash_balance += cash_delta
                state.position_quantity = quantity
                state.cost_basis = notional + fee
                state.fees_paid += fee
                state.opened_once = True
                if contract is not None:
                    if contract.expiry_utc <= _parse_utc_text(occurred_at_utc):
                        raise PaperJournalIntegrityError("paper option entry is not before expiry")
                    state.option_contract = contract
            elif event_type == "PAPER_SELL_CLOSE":
                if (
                    payload.get("side") != OrderSide.SELL.value
                    or not state.opened_once
                    or state.position_quantity <= 0
                    or quantity != state.position_quantity
                    or state.pending_expiry_identity is not None
                ):
                    raise PaperJournalIntegrityError("paper journal contains an invalid close")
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
        return state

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

    def apply_synthetic_decision(
        self,
        *,
        quote_id: str,
        action: str,
        reason_code: str,
        source_identity: str,
        risk_decision_identity: str | None = None,
        risk_decision: Mapping[str, object] | None = None,
        occurred_at_utc: datetime,
        command: PaperCommand | None,
    ) -> PaperDecisionResult:
        """Atomically hash-link one fixture decision and any resulting paper fill."""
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
            or (
                risk_decision_identity is not None
                and (
                    type(risk_decision_identity) is not str
                    or re.fullmatch(r"[0-9a-f]{64}", risk_decision_identity) is None
                )
            )
            or ((risk_decision_identity is None) != (risk_decision is None))
        ):
            raise PaperIntentRejected("synthetic paper decision identity is invalid")
        risk_decision_payload: dict[str, object] | None = None
        if risk_decision is not None:
            if not isinstance(risk_decision, Mapping):
                raise PaperIntentRejected("synthetic risk decision must be a mapping")
            risk_decision_payload = dict(risk_decision)
            actual_identity = hashlib.sha256(
                _canonical_json(risk_decision_payload).encode("utf-8")
            ).hexdigest()
            if actual_identity != risk_decision_identity:
                raise PaperIntentRejected("synthetic risk decision identity does not match its record")
        self._require_timestamp(occurred_at_utc, "paper decision timestamp")
        expected_side = {"BUY": OrderSide.BUY, "CLOSE": OrderSide.SELL}.get(action)
        if (expected_side is None) != (command is None):
            raise PaperIntentRejected("paper decision action and fill command do not match")
        if command is not None and (
            command.fill.side is not expected_side
            or command.fill.timestamp != occurred_at_utc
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
                        "provenance": SYNTHETIC_FIXTURE_LABEL,
                        "quote_id": quote_id,
                        "reason_code": reason_code,
                        "source_identity": source_identity,
                    }
                    if risk_decision_identity is not None:
                        expected_decision_payload["risk_decision_identity"] = risk_decision_identity
                        expected_decision_payload["risk_decision"] = risk_decision_payload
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
            "provenance": SYNTHETIC_FIXTURE_LABEL,
            "side": fill.side.value,
            "strategy_id": order.strategy_id,
            "fee": _decimal_text(fill.fee),
            "price": _decimal_text(fill.price),
            "quantity": _decimal_text(fill.quantity),
        }
        expected_type = "PAPER_BUY_OPEN" if fill.side is OrderSide.BUY else "PAPER_SELL_CLOSE"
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
