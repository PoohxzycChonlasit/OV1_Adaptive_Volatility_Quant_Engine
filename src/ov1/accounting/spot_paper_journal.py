"""Append-only, replay-verified USDT spot paper ledger.

This ledger is intentionally separate from the synthetic USDT options journal.
It records paper-only spot balances and never infers an executable mark or an
exchange fill from an account balance.
"""

from __future__ import annotations

import copy
import hashlib
import json
import os
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation, localcontext
from pathlib import Path
from typing import Any

from ov1.domain.enums import OrderSide
from ov1.execution.spot_paper import SpotPaperFill

ZERO = Decimal("0")
GENESIS_HASH = "0" * 64


class SpotPaperJournalIntegrityError(ValueError):
    """Raised for invalid, inconsistent, or tampered spot paper history."""


@dataclass(frozen=True, slots=True)
class SpotPaperEvent:
    sequence: int
    event_id: str
    session_id: str
    event_type: str
    occurred_at_utc: str
    payload: dict[str, Any]
    previous_hash: str
    event_hash: str


@dataclass(frozen=True, slots=True)
class SpotPaperSnapshot:
    session_id: str
    symbol: str
    quote_currency: str
    initial_cash: Decimal
    available_cash: Decimal
    base_quantity: Decimal
    cost_basis_quote: Decimal
    fees_paid_quote: Decimal
    realized_pnl_quote: Decimal
    unrealized_pnl_quote: Decimal | None
    equity_quote: Decimal | None
    peak_equity_quote: Decimal
    drawdown_fraction: Decimal | None
    mark_price_quote_per_base: Decimal | None
    emergency_stop_latched: bool
    cycle_count: int
    fill_count: int
    rejection_count: int
    last_decision: str
    last_decision_reason: str | None
    last_observation_id: str | None
    strategy_position: dict[str, object] | None


def _canonical(value: object) -> str:
    def default(item: object) -> str:
        if isinstance(item, Decimal):
            return str(item)
        raise TypeError(f"unsupported journal value: {type(item).__name__}")

    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True, default=default, allow_nan=False)


def _hash_event(record_without_hash: dict[str, Any]) -> str:
    return hashlib.sha256(_canonical(record_without_hash).encode("utf-8")).hexdigest()


def _decimal(value: object, name: str, *, positive: bool = False, nonnegative: bool = False) -> Decimal:
    if not isinstance(value, (str, int)) or isinstance(value, bool):
        raise SpotPaperJournalIntegrityError(f"{name} must be a decimal string or integer")
    try:
        result = Decimal(str(value))
    except (InvalidOperation, ValueError) as exc:
        raise SpotPaperJournalIntegrityError(f"{name} is not a Decimal") from exc
    if not result.is_finite():
        raise SpotPaperJournalIntegrityError(f"{name} must be finite")
    if positive and result <= ZERO:
        raise SpotPaperJournalIntegrityError(f"{name} must be positive")
    if nonnegative and result < ZERO:
        raise SpotPaperJournalIntegrityError(f"{name} must be nonnegative")
    return result


def _required_text(value: object, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise SpotPaperJournalIntegrityError(f"{name} must be nonempty text")
    return value


class SpotPaperJournal:
    """Hash-chained JSONL account journal with deterministic replay and idempotency."""

    def __init__(
        self,
        *,
        path: Path,
        session_id: str,
        symbol: str = "ETHUSDT",
        quote_currency: str = "USDT",
        starting_cash: Decimal = Decimal("100"),
    ) -> None:
        if not isinstance(path, Path):
            raise ValueError("journal path must be a Path")
        _required_text(session_id, "session_id")
        if symbol != "ETHUSDT" or quote_currency != "USDT":
            raise ValueError("spot paper journal only supports ETHUSDT / USDT")
        if type(starting_cash) is not Decimal or not starting_cash.is_finite() or starting_cash <= ZERO:
            raise ValueError("starting_cash must be a positive finite Decimal")
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if self.path.exists() and self.path.stat().st_size > 0:
            raise FileExistsError("spot paper journal already exists; use open_existing")
        self.session_id = session_id
        self.symbol = symbol
        self.quote_currency = quote_currency
        self._events: list[SpotPaperEvent] = []
        self._event_by_id: dict[str, SpotPaperEvent] = {}
        self._cycle_ids: set[str] = set()
        self._faulted = False
        self._projection: dict[str, Any] = self._empty_projection()
        self._append(
            "SESSION_STARTED",
            {
                "session_id": session_id,
                "symbol": symbol,
                "quote_currency": quote_currency,
                "starting_cash": str(starting_cash),
            },
            event_id=f"session:{session_id}:started",
        )

    def _empty_projection(self) -> dict[str, Any]:
        return {
            "initialized": False,
            "initial_cash": ZERO,
            "cash": ZERO,
            "base_quantity": ZERO,
            "cost_basis": ZERO,
            "fees_paid": ZERO,
            "realized_pnl": ZERO,
            "peak_equity": ZERO,
            "mark_price": None,
            "emergency_stop_latched": False,
            "cycle_count": 0,
            "fill_count": 0,
            "rejection_count": 0,
            "last_decision": "NOT_EVALUATED",
            "last_decision_reason": None,
            "last_observation_id": None,
            "strategy_position": None,
        }

    @classmethod
    def from_jsonl(cls, content: str, *, expected_symbol: str = "ETHUSDT") -> "SpotPaperJournal":
        rows: list[dict[str, Any]] = []
        for line_number, line in enumerate(content.splitlines(), start=1):
            if not line.strip():
                raise SpotPaperJournalIntegrityError(f"blank journal row at line {line_number}")
            try:
                row = json.loads(line)
            except json.JSONDecodeError as exc:
                raise SpotPaperJournalIntegrityError(f"invalid JSON at line {line_number}") from exc
            if not isinstance(row, dict):
                raise SpotPaperJournalIntegrityError(f"journal row {line_number} is not an object")
            rows.append(row)
        if not rows:
            raise SpotPaperJournalIntegrityError("journal is empty")
        first = rows[0]
        try:
            payload = first["payload"]
            session_id = str(first["session_id"])
            symbol = str(payload["symbol"])
            quote = str(payload["quote_currency"])
            starting_cash = _decimal(payload["starting_cash"], "starting_cash", positive=True)
            if symbol != expected_symbol or quote != "USDT":
                raise SpotPaperJournalIntegrityError("journal market identity differs")
        except SpotPaperJournalIntegrityError:
            raise
        except (KeyError, TypeError, ValueError) as exc:
            raise SpotPaperJournalIntegrityError("invalid SESSION_STARTED record") from exc
        instance = cls.__new__(cls)
        instance.path = Path("<memory>")
        instance.session_id = session_id
        instance.symbol = symbol
        instance.quote_currency = quote
        instance._events = []
        instance._event_by_id = {}
        instance._cycle_ids = set()
        instance._faulted = False
        instance._projection = instance._empty_projection()
        previous_hash = GENESIS_HASH
        for sequence, row in enumerate(rows):
            required = {
                "sequence",
                "event_id",
                "session_id",
                "event_type",
                "occurred_at_utc",
                "payload",
                "previous_hash",
                "event_hash",
            }
            if set(row) != required:
                raise SpotPaperJournalIntegrityError(f"unexpected journal fields at sequence {sequence}")
            if type(row["sequence"]) is not int or row["sequence"] != sequence:
                raise SpotPaperJournalIntegrityError(f"sequence mismatch at sequence {sequence}")
            if row["session_id"] != session_id or row["previous_hash"] != previous_hash:
                raise SpotPaperJournalIntegrityError(f"session/hash-chain mismatch at sequence {sequence}")
            if not isinstance(row["payload"], dict):
                raise SpotPaperJournalIntegrityError(f"payload is not an object at sequence {sequence}")
            unhashed = {key: value for key, value in row.items() if key != "event_hash"}
            if row["event_hash"] != _hash_event(unhashed):
                raise SpotPaperJournalIntegrityError(f"event hash mismatch at sequence {sequence}")
            event_id = _required_text(row["event_id"], "event_id")
            if event_id in instance._event_by_id:
                raise SpotPaperJournalIntegrityError("duplicate event_id")
            event = SpotPaperEvent(
                sequence=sequence,
                event_id=event_id,
                session_id=session_id,
                event_type=_required_text(row["event_type"], "event_type"),
                occurred_at_utc=_required_text(row["occurred_at_utc"], "occurred_at_utc"),
                payload=row["payload"],
                previous_hash=previous_hash,
                event_hash=str(row["event_hash"]),
            )
            instance._apply(instance._projection, event.event_type, event.payload)
            instance._events.append(event)
            instance._event_by_id[event.event_id] = event
            if event.event_type == "CYCLE_DECISION":
                instance._cycle_ids.add(str(event.payload["cycle_id"]))
            previous_hash = event.event_hash
        return instance

    @classmethod
    def open_existing(cls, *, path: Path, expected_symbol: str = "ETHUSDT") -> "SpotPaperJournal":
        instance = cls.from_jsonl(path.read_text(encoding="utf-8"), expected_symbol=expected_symbol)
        instance.path = path
        return instance

    @property
    def events(self) -> tuple[SpotPaperEvent, ...]:
        return tuple(copy.deepcopy(self._events))

    @property
    def last_hash(self) -> str:
        return self._events[-1].event_hash if self._events else GENESIS_HASH

    def has_cycle(self, cycle_id: str) -> bool:
        return f"cycle:{cycle_id}" in self._event_by_id

    def _append(self, event_type: str, payload: dict[str, Any], *, event_id: str, occurred_at_utc: str | None = None) -> bool:
        if self._faulted:
            raise SpotPaperJournalIntegrityError("journal is faulted; further writes are blocked")
        event_id = _required_text(event_id, "event_id")
        if event_id in self._event_by_id:
            previous = self._event_by_id[event_id]
            if previous.event_type == event_type and _canonical(previous.payload) == _canonical(payload):
                return False
            raise SpotPaperJournalIntegrityError("event id was reused with different content")
        event_time = occurred_at_utc or datetime_now_utc()
        _required_text(event_time, "occurred_at_utc")
        record: dict[str, Any] = {
            "sequence": len(self._events),
            "event_id": event_id,
            "session_id": self.session_id,
            "event_type": event_type,
            "occurred_at_utc": event_time,
            "payload": payload,
            "previous_hash": self.last_hash,
        }
        event_hash = _hash_event(record)
        event = SpotPaperEvent(
            sequence=record["sequence"],
            event_id=event_id,
            session_id=self.session_id,
            event_type=event_type,
            occurred_at_utc=event_time,
            payload=copy.deepcopy(payload),
            previous_hash=self.last_hash,
            event_hash=event_hash,
        )
        projected = copy.deepcopy(self._projection)
        self._apply(projected, event_type, payload)
        try:
            with self.path.open("a", encoding="utf-8", newline="\n") as stream:
                stream.write(_canonical({**record, "event_hash": event_hash}) + "\n")
                stream.flush()
                os.fsync(stream.fileno())
        except OSError as exc:
            self._faulted = True
            raise SpotPaperJournalIntegrityError("journal append failed; writes are blocked") from exc
        self._projection = projected
        self._events.append(event)
        self._event_by_id[event_id] = event
        if event_type == "CYCLE_DECISION":
            self._cycle_ids.add(str(payload["cycle_id"]))
        return True

    def _apply(self, projection: dict[str, Any], event_type: str, payload: dict[str, Any]) -> None:
        if event_type == "SESSION_STARTED":
            if projection["initialized"] or self._events:
                raise SpotPaperJournalIntegrityError("SESSION_STARTED must be the first event")
            if payload.get("session_id") != self.session_id or payload.get("symbol") != self.symbol:
                raise SpotPaperJournalIntegrityError("session identity mismatch")
            if payload.get("quote_currency") != self.quote_currency:
                raise SpotPaperJournalIntegrityError("quote currency mismatch")
            cash = _decimal(payload.get("starting_cash"), "starting_cash", positive=True)
            projection.update(
                initialized=True,
                initial_cash=cash,
                cash=cash,
                peak_equity=cash,
            )
            return
        if not projection["initialized"]:
            raise SpotPaperJournalIntegrityError("journal event precedes SESSION_STARTED")
        if event_type == "CYCLE_DECISION":
            cycle_id = _required_text(payload.get("cycle_id"), "cycle_id")
            if cycle_id in self._cycle_ids:
                raise SpotPaperJournalIntegrityError("duplicate cycle id")
            decision = payload.get("decision")
            if decision not in {"NO_TRADE", "ENTER_LONG", "EXIT_LONG", "HOLD", "RISK_REJECTED", "EXECUTION_REJECTED"}:
                raise SpotPaperJournalIntegrityError("cycle decision is not in the spot paper allowlist")
            reason = _required_text(payload.get("reason"), "decision reason")
            observation_id = payload.get("observation_id")
            if observation_id is not None:
                _required_text(observation_id, "observation_id")
            mark_raw = payload.get("mark_price_quote_per_base")
            if mark_raw is not None:
                mark = _decimal(mark_raw, "mark_price_quote_per_base", positive=True)
                projection["mark_price"] = mark
                with localcontext() as context:
                    context.prec = 50
                    equity = projection["cash"] + projection["base_quantity"] * mark
                projection["peak_equity"] = max(projection["peak_equity"], equity)
            projection["cycle_count"] += 1
            projection["last_decision"] = decision
            projection["last_decision_reason"] = reason
            projection["last_observation_id"] = observation_id
            return
        if event_type == "ORDER_REJECTED":
            _required_text(payload.get("intent_id"), "intent_id")
            _required_text(payload.get("reason"), "rejection reason")
            projection["rejection_count"] += 1
            return
        if event_type == "PAPER_FILL":
            if projection["emergency_stop_latched"]:
                raise SpotPaperJournalIntegrityError("paper fill after emergency stop is forbidden")
            if payload.get("symbol") != self.symbol or payload.get("quote_currency") != self.quote_currency:
                raise SpotPaperJournalIntegrityError("paper fill market identity mismatch")
            side = payload.get("side")
            if side not in {OrderSide.BUY.value, OrderSide.SELL.value}:
                raise SpotPaperJournalIntegrityError("paper fill side is invalid")
            _required_text(payload.get("intent_id"), "intent_id")
            quantity = _decimal(payload.get("quantity_base"), "quantity_base", positive=True)
            notional = _decimal(payload.get("raw_book_notional_quote"), "raw_book_notional_quote", positive=True)
            slippage = _decimal(payload.get("modeled_slippage_quote"), "modeled_slippage_quote", nonnegative=True)
            fee = _decimal(payload.get("modeled_fee_quote"), "modeled_fee_quote", nonnegative=True)
            fill_price = _decimal(payload.get("modeled_fill_price_quote_per_base"), "modeled_fill_price", positive=True)
            debit = _decimal(payload.get("cash_debit_quote"), "cash_debit_quote", nonnegative=True)
            credit = _decimal(payload.get("cash_credit_quote"), "cash_credit_quote", nonnegative=True)
            with localcontext() as context:
                context.prec = 50
                if side == OrderSide.BUY.value:
                    if projection["base_quantity"] != ZERO:
                        raise SpotPaperJournalIntegrityError("spot paper account cannot add to an open position")
                    expected_debit = notional + slippage + fee
                    expected_price = (notional + slippage) / quantity
                    if debit != expected_debit or credit != ZERO or fill_price != expected_price:
                        raise SpotPaperJournalIntegrityError("buy fill arithmetic mismatch")
                    if debit > projection["cash"]:
                        raise SpotPaperJournalIntegrityError("buy fill exceeds available cash")
                    projection["cash"] -= debit
                    projection["cost_basis"] += debit
                    projection["base_quantity"] += quantity
                    position = payload.get("strategy_position")
                    if position is not None:
                        if not isinstance(position, dict):
                            raise SpotPaperJournalIntegrityError("strategy position metadata must be an object")
                        if position.get("strategy_id") != "ETHUSDT_SPOT_EMA9_21_ENGINE_BASELINE_V1":
                            raise SpotPaperJournalIntegrityError("unsupported strategy position metadata")
                        if type(position.get("entry_candle_open_time_ms")) is not int:
                            raise SpotPaperJournalIntegrityError("strategy entry candle timestamp is invalid")
                        if type(position.get("max_holding_candles")) is not int or position["max_holding_candles"] < 1:
                            raise SpotPaperJournalIntegrityError("strategy maximum holding period is invalid")
                        _decimal(position.get("entry_fill_price_quote"), "strategy entry fill price", positive=True)
                        _decimal(position.get("stop_price_quote"), "strategy stop price", positive=True)
                        _decimal(position.get("take_profit_price_quote"), "strategy take-profit price", positive=True)
                        projection["strategy_position"] = copy.deepcopy(position)
                else:
                    expected_credit = notional - slippage - fee
                    expected_price = (notional - slippage) / quantity
                    if expected_credit < ZERO or credit != expected_credit or debit != ZERO or fill_price != expected_price:
                        raise SpotPaperJournalIntegrityError("sell fill arithmetic mismatch")
                    if quantity != projection["base_quantity"]:
                        raise SpotPaperJournalIntegrityError("spot paper exit must close the full long position")
                    allocated_cost = projection["cost_basis"] * quantity / projection["base_quantity"]
                    projection["realized_pnl"] += credit - allocated_cost
                    projection["cash"] += credit
                    projection["base_quantity"] -= quantity
                    projection["cost_basis"] -= allocated_cost
                    if projection["base_quantity"] == ZERO:
                        projection["cost_basis"] = ZERO
                        projection["strategy_position"] = None
            projection["fees_paid"] += fee
            projection["fill_count"] += 1
            if projection["mark_price"] is not None:
                with localcontext() as context:
                    context.prec = 50
                    equity = projection["cash"] + projection["base_quantity"] * projection["mark_price"]
                projection["peak_equity"] = max(projection["peak_equity"], equity)
            return
        if event_type == "EMERGENCY_STOP":
            _required_text(payload.get("reason"), "emergency stop reason")
            projection["emergency_stop_latched"] = True
            return
        raise SpotPaperJournalIntegrityError(f"unknown event type {event_type}")

    def record_cycle(
        self,
        *,
        cycle_id: str,
        reason: str,
        observation: dict[str, object] | None,
        mark_price_quote_per_base: Decimal | None,
        decision: str = "NO_TRADE",
        occurred_at_utc: str | None = None,
    ) -> bool:
        observation_id = None
        observation_payload: dict[str, object] | None = None
        if observation is not None:
            observation_id = observation.get("observation_id")
            if not isinstance(observation_id, str) or not observation_id:
                raise ValueError("observation requires an observation_id")
            observation_payload = copy.deepcopy(observation)
        payload: dict[str, Any] = {
            "cycle_id": cycle_id,
            "decision": decision,
            "reason": reason,
            "observation_id": observation_id,
            "observation": observation_payload,
            "mark_price_quote_per_base": (
                str(mark_price_quote_per_base) if mark_price_quote_per_base is not None else None
            ),
        }
        existing_id = f"cycle:{cycle_id}"
        if existing_id in self._event_by_id:
            previous = self._event_by_id[existing_id].payload
            stable_fields = ("cycle_id", "decision", "reason")
            if all(previous.get(key) == payload.get(key) for key in stable_fields):
                return False
            raise SpotPaperJournalIntegrityError("cycle id was reused for different observation evidence")
        if self._projection["emergency_stop_latched"]:
            if reason != "EMERGENCY_STOP_LATCHED":
                raise SpotPaperJournalIntegrityError("emergency stop is latched; new cycles are blocked")
        return self._append(
            "CYCLE_DECISION",
            payload,
            event_id=f"cycle:{cycle_id}",
            occurred_at_utc=occurred_at_utc,
        )

    def record_rejection(self, *, intent_id: str, reason: str, occurred_at_utc: str | None = None) -> bool:
        return self._append(
            "ORDER_REJECTED",
            {"intent_id": intent_id, "reason": reason},
            event_id=f"reject:{intent_id}",
            occurred_at_utc=occurred_at_utc,
        )

    def record_fill(
        self,
        *,
        intent_id: str,
        fill: SpotPaperFill,
        strategy_position: dict[str, object] | None = None,
        occurred_at_utc: str | None = None,
    ) -> bool:
        if self._projection["emergency_stop_latched"]:
            raise SpotPaperJournalIntegrityError("emergency stop is latched; paper fills are blocked")
        payload = {
            "intent_id": intent_id,
            "symbol": fill.symbol,
            "quote_currency": fill.quote_currency,
            "side": fill.side.value,
            "quantity_base": str(fill.filled_quantity_base),
            "raw_book_notional_quote": str(fill.raw_book_notional_quote),
            "modeled_slippage_quote": str(fill.modeled_slippage_quote),
            "modeled_fee_quote": str(fill.modeled_fee_quote),
            "modeled_fill_price_quote_per_base": str(fill.modeled_fill_price_quote_per_base),
            "cash_debit_quote": str(fill.cash_debit_quote),
            "cash_credit_quote": str(fill.cash_credit_quote),
            "execution_source": fill.execution_source,
            "fee_currency_assumption": fill.fee_currency_assumption,
            "is_exchange_fill": False,
            "strategy_position": copy.deepcopy(strategy_position),
        }
        return self._append(
            "PAPER_FILL",
            payload,
            event_id=f"fill:{intent_id}",
            occurred_at_utc=occurred_at_utc,
        )

    def emergency_stop(self, *, reason: str = "OPERATOR_REQUESTED") -> bool:
        if self._projection["emergency_stop_latched"]:
            return False
        return self._append(
            "EMERGENCY_STOP",
            {"reason": reason},
            event_id="emergency-stop:latched",
        )

    @property
    def snapshot(self) -> SpotPaperSnapshot:
        p = self._projection
        mark = p["mark_price"]
        with localcontext() as context:
            context.prec = 50
            equity = p["cash"] + p["base_quantity"] * mark if mark is not None else (
                p["cash"] if p["base_quantity"] == ZERO else None
            )
            unrealized = (
                p["base_quantity"] * mark - p["cost_basis"]
                if mark is not None
                else (ZERO if p["base_quantity"] == ZERO else None)
            )
            drawdown = (
                (p["peak_equity"] - equity) / p["peak_equity"]
                if equity is not None and p["peak_equity"] > ZERO
                else None
            )
        return SpotPaperSnapshot(
            session_id=self.session_id,
            symbol=self.symbol,
            quote_currency=self.quote_currency,
            initial_cash=p["initial_cash"],
            available_cash=p["cash"],
            base_quantity=p["base_quantity"],
            cost_basis_quote=p["cost_basis"],
            fees_paid_quote=p["fees_paid"],
            realized_pnl_quote=p["realized_pnl"],
            unrealized_pnl_quote=unrealized,
            equity_quote=equity,
            peak_equity_quote=p["peak_equity"],
            drawdown_fraction=drawdown,
            mark_price_quote_per_base=mark,
            emergency_stop_latched=p["emergency_stop_latched"],
            cycle_count=p["cycle_count"],
            fill_count=p["fill_count"],
            rejection_count=p["rejection_count"],
            last_decision=p["last_decision"],
            last_decision_reason=p["last_decision_reason"],
            last_observation_id=p["last_observation_id"],
            strategy_position=copy.deepcopy(p["strategy_position"]),
        )


def datetime_now_utc() -> str:
    from datetime import UTC, datetime

    return datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")

