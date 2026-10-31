"""Append-only, replay-verified journal for explicitly USDT paper accounts.

No venue connectivity is implemented. Open positions have unknown NAV because
the journal never invents a mark-to-market price.
"""
from __future__ import annotations

import hashlib
import json
import os
import copy
from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum
from pathlib import Path
from typing import Any

from ov1.risk.usdt_paper_authority import MoneyCurrency, PAYOFF_V2_SHA256

ZERO = Decimal("0")
GENESIS_HASH = "0" * 64


class JournalIntegrityError(ValueError):
    """Raised when journal bytes, hash links, or accounting semantics disagree."""


class JournalState(StrEnum):
    SESSION_STARTED = "SESSION_STARTED"
    PRECHECK = "PRECHECK"
    RISK_APPROVED = "RISK_APPROVED"
    PRECHECK_REJECTED = "PRECHECK_REJECTED"
    SIMULATED_ENTRY = "SIMULATED_ENTRY"
    POSITION_OPEN = "POSITION_OPEN"
    SIMULATED_SETTLEMENT = "SIMULATED_SETTLEMENT"
    POSITION_CLOSED = "POSITION_CLOSED"


@dataclass(frozen=True, slots=True)
class JournalEvent:
    sequence: int
    event_id: str
    session_id: str
    event_type: str
    payload: dict[str, Any]
    previous_hash: str
    event_hash: str


@dataclass(frozen=True, slots=True)
class JournalSnapshot:
    session_id: str
    status: JournalState
    cash_currency: MoneyCurrency
    starting_cash: Decimal
    locked_cash_reserve: Decimal
    cash_balance: Decimal
    available_cash: Decimal
    current_nav: Decimal | None
    final_nav: Decimal | None
    position_nav: Decimal | None
    position_quantity_btc: Decimal
    risk_reservation: Decimal
    fees_paid: Decimal
    realized_pnl: Decimal | None
    risk_decision_id: str | None
    entry_debit: Decimal | None
    entry_fee: Decimal | None
    strike: Decimal | None
    expiry_at_utc: str | None
    fee_classification: str | None
    payoff_v2_sha256: str | None


def _json_default(value: object) -> str:
    if isinstance(value, Decimal):
        return str(value)
    raise TypeError(f"unsupported journal value: {type(value).__name__}")


def _canonical(value: object) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True, default=_json_default)


def _dec(value: object, name: str) -> Decimal:
    try:
        result = Decimal(str(value))
    except Exception as exc:  # noqa: BLE001 - malformed persisted values become integrity failures
        raise JournalIntegrityError(f"invalid Decimal field {name}") from exc
    if not result.is_finite():
        raise JournalIntegrityError(f"non-finite Decimal field {name}")
    return result


def _hash_event(record_without_hash: dict[str, Any]) -> str:
    return hashlib.sha256(_canonical(record_without_hash).encode("utf-8")).hexdigest()


class UsdtPaperJournal:
    """USDT-only local ledger with append-only events and deterministic replay."""

    def __init__(
        self, *, path: Path, session_id: str, starting_cash: Decimal,
        locked_cash_reserve: Decimal = ZERO, currency: MoneyCurrency,
    ) -> None:
        if currency is not MoneyCurrency.USDT:
            raise ValueError("CURRENCY: this journal is USDT-only")
        if not session_id or not isinstance(session_id, str):
            raise ValueError("session_id is required")
        if type(starting_cash) is not Decimal or not starting_cash.is_finite() or starting_cash < ZERO:
            raise ValueError("starting_cash must be a finite nonnegative Decimal")
        if type(locked_cash_reserve) is not Decimal or not locked_cash_reserve.is_finite() or locked_cash_reserve < ZERO:
            raise ValueError("locked_cash_reserve must be a finite nonnegative Decimal")
        self.path = Path(path)
        if self.path.exists() and self.path.stat().st_size:
            raise FileExistsError("journal already exists; use open_existing")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.session_id = session_id
        self.currency = currency
        self._events: list[JournalEvent] = []
        self._seen_event_ids: set[str] = set()
        self._faulted = False
        self._status: JournalState | None = None
        self._starting_cash = ZERO
        self._locked_cash = ZERO
        self._cash = ZERO
        self._position_quantity = ZERO
        self._risk_reservation = ZERO
        self._fees_paid = ZERO
        self._realized_pnl: Decimal | None = None
        self._final_nav: Decimal | None = None
        self._risk_decision_id: str | None = None
        self._precheck_fingerprint: str | None = None
        self._candidate_material: dict[str, Any] | None = None
        self._approved_risk: dict[str, Any] | None = None
        self._entry_debit: Decimal | None = None
        self._entry_fee: Decimal | None = None
        self._strike: Decimal | None = None
        self._expiry: str | None = None
        self._fee_classification: str | None = None
        self._payoff_v2_sha256: str | None = None
        self._append("SESSION_STARTED", {
            "session_id": session_id, "currency": currency.value,
            "starting_cash": str(starting_cash),
            "locked_cash_reserve": str(locked_cash_reserve),
        })

    @classmethod
    def from_jsonl(cls, content: str, *, expected_currency: MoneyCurrency) -> "UsdtPaperJournal":
        if expected_currency is not MoneyCurrency.USDT:
            raise ValueError("CURRENCY: USDT journal cannot be opened as another currency")
        rows: list[dict[str, Any]] = []
        for number, line in enumerate(content.splitlines(), start=1):
            if not line.strip():
                raise JournalIntegrityError(f"blank JSONL row at line {number}")
            try:
                row = json.loads(line)
            except json.JSONDecodeError as exc:
                raise JournalIntegrityError(f"invalid JSON at line {number}") from exc
            if not isinstance(row, dict):
                raise JournalIntegrityError(f"journal row {number} is not an object")
            rows.append(row)
        if not rows:
            raise JournalIntegrityError("journal is empty")
        first = rows[0]
        try:
            currency = MoneyCurrency(first["payload"]["currency"])
            session_id = str(first["session_id"])
            if currency is not MoneyCurrency.USDT or currency is not expected_currency:
                raise JournalIntegrityError("journal currency mismatch")
            instance = cls.__new__(cls)
            instance.path = Path("<memory>")
            instance.session_id = session_id
            instance.currency = currency
            instance._events = []
            instance._seen_event_ids = set()
            instance._faulted = False
            instance._status = None
            instance._starting_cash = ZERO
            instance._locked_cash = ZERO
            instance._cash = ZERO
            instance._position_quantity = ZERO
            instance._risk_reservation = ZERO
            instance._fees_paid = ZERO
            instance._realized_pnl = None
            instance._final_nav = None
            instance._risk_decision_id = None
            instance._precheck_fingerprint = None
            instance._candidate_material = None
            instance._approved_risk = None
            instance._entry_debit = None
            instance._entry_fee = None
            instance._strike = None
            instance._expiry = None
            instance._fee_classification = None
            instance._payoff_v2_sha256 = None
        except JournalIntegrityError:
            raise
        except (KeyError, TypeError, ValueError) as exc:
            raise JournalIntegrityError("invalid SESSION_STARTED record") from exc

        previous_hash = GENESIS_HASH
        for sequence, row in enumerate(rows):
            required = {"sequence", "event_id", "session_id", "event_type", "payload", "previous_hash", "event_hash"}
            if set(row) != required:
                raise JournalIntegrityError(f"unexpected journal fields at sequence {sequence}")
            if row["sequence"] != sequence or row["session_id"] != instance.session_id:
                raise JournalIntegrityError(f"sequence/session mismatch at sequence {sequence}")
            if row["previous_hash"] != previous_hash:
                raise JournalIntegrityError(f"hash-chain link mismatch at sequence {sequence}")
            unhashed = {key: value for key, value in row.items() if key != "event_hash"}
            if row["event_hash"] != _hash_event(unhashed):
                raise JournalIntegrityError(f"event hash mismatch at sequence {sequence}")
            if row["event_id"] in instance._seen_event_ids:
                raise JournalIntegrityError("duplicate event_id")
            event = JournalEvent(
                sequence, str(row["event_id"]), str(row["session_id"]),
                str(row["event_type"]), row["payload"], str(row["previous_hash"]),
                str(row["event_hash"]),
            )
            instance._apply(event.event_type, event.payload, replay=True)
            instance._events.append(event)
            instance._seen_event_ids.add(event.event_id)
            previous_hash = event.event_hash
        return instance

    @classmethod
    def open_existing(cls, *, path: Path, expected_currency: MoneyCurrency) -> "UsdtPaperJournal":
        instance = cls.from_jsonl(Path(path).read_text(encoding="utf-8"), expected_currency=expected_currency)
        instance.path = Path(path)
        return instance

    @property
    def events(self) -> tuple[JournalEvent, ...]:
        return tuple(copy.deepcopy(event) for event in self._events)

    @property
    def last_event(self) -> JournalEvent:
        return copy.deepcopy(self._events[-1])

    @property
    def last_hash(self) -> str:
        return self._events[-1].event_hash if self._events else GENESIS_HASH

    @property
    def snapshot(self) -> JournalSnapshot:
        if self._status is None:
            raise JournalIntegrityError("journal has no state")
        current_nav: Decimal | None = None
        if self._status in {JournalState.SESSION_STARTED, JournalState.PRECHECK, JournalState.RISK_APPROVED, JournalState.PRECHECK_REJECTED}:
            current_nav = self._cash + self._locked_cash
        elif self._status is JournalState.POSITION_CLOSED:
            current_nav = self._final_nav
        return JournalSnapshot(
            session_id=self.session_id, status=self._status, cash_currency=self.currency,
            starting_cash=self._starting_cash, locked_cash_reserve=self._locked_cash,
            cash_balance=self._cash, available_cash=self._cash, current_nav=current_nav,
            final_nav=self._final_nav, position_nav=None,
            position_quantity_btc=self._position_quantity, risk_reservation=self._risk_reservation,
            fees_paid=self._fees_paid, realized_pnl=self._realized_pnl,
            risk_decision_id=self._risk_decision_id, entry_debit=self._entry_debit,
            entry_fee=self._entry_fee, strike=self._strike, expiry_at_utc=self._expiry,
            fee_classification=self._fee_classification, payoff_v2_sha256=self._payoff_v2_sha256,
        )

    def to_jsonl(self) -> str:
        return "".join(_canonical(self._record(event)) + "\n" for event in self._events)

    def record_precheck(self, payload: dict[str, Any]) -> JournalEvent:
        return self._append("PRECHECK", payload)

    def record_risk_approved(self, payload: dict[str, Any]) -> JournalEvent:
        return self._append("RISK_APPROVED", payload)

    def record_precheck_rejected(self, payload: dict[str, Any]) -> JournalEvent:
        return self._append("PRECHECK_REJECTED", payload)

    def record_entry(self, payload: dict[str, Any]) -> JournalEvent:
        return self._append("SIMULATED_ENTRY", payload)

    def record_position_open(self, payload: dict[str, Any]) -> JournalEvent:
        return self._append("POSITION_OPEN", payload)

    def record_settlement(self, payload: dict[str, Any]) -> JournalEvent:
        return self._append("SIMULATED_SETTLEMENT", payload)

    def record_position_closed(self, payload: dict[str, Any]) -> JournalEvent:
        return self._append("POSITION_CLOSED", payload)

    def _record(self, event: JournalEvent) -> dict[str, Any]:
        return {"sequence": event.sequence, "event_id": event.event_id,
                "session_id": event.session_id, "event_type": event.event_type,
                "payload": event.payload, "previous_hash": event.previous_hash,
                "event_hash": event.event_hash}

    def _append(self, event_type: str, payload: dict[str, Any]) -> JournalEvent:
        if self._faulted:
            raise JournalIntegrityError("journal persistence outcome is uncertain; reopen and verify before continuing")
        if not isinstance(payload, dict):
            raise TypeError("journal payload must be a dictionary")
        sequence = len(self._events)
        event_id = f"{self.session_id}:{sequence}:{event_type}"
        if event_id in self._seen_event_ids:
            raise JournalIntegrityError("duplicate event id")
        payload_copy = copy.deepcopy(payload)
        record = {"sequence": sequence, "event_id": event_id,
                  "session_id": self.session_id, "event_type": event_type,
                  "payload": payload_copy, "previous_hash": self.last_hash}
        event_hash = _hash_event(record)
        event = JournalEvent(sequence, event_id, self.session_id, event_type,
                             payload_copy, self.last_hash, event_hash)
        # Roll back state if durable append fails.
        before = (self._status, self._starting_cash, self._locked_cash, self._cash,
                  self._position_quantity, self._risk_reservation, self._fees_paid,
                  self._realized_pnl, self._final_nav, self._risk_decision_id,
                  self._precheck_fingerprint, self._candidate_material, self._approved_risk,
                  self._entry_debit, self._entry_fee, self._strike, self._expiry,
                  self._fee_classification, self._payoff_v2_sha256)
        try:
            self._apply(event_type, payload_copy, replay=False)
        except Exception:
            (self._status, self._starting_cash, self._locked_cash, self._cash,
             self._position_quantity, self._risk_reservation, self._fees_paid,
             self._realized_pnl, self._final_nav, self._risk_decision_id,
             self._precheck_fingerprint, self._candidate_material, self._approved_risk,
             self._entry_debit, self._entry_fee, self._strike, self._expiry,
             self._fee_classification, self._payoff_v2_sha256) = before
            raise
        try:
            with self.path.open("a", encoding="utf-8", newline="\n") as stream:
                stream.write(_canonical(self._record(event)) + "\n")
                stream.flush()
                os.fsync(stream.fileno())
        except Exception:
            (self._status, self._starting_cash, self._locked_cash, self._cash,
             self._position_quantity, self._risk_reservation, self._fees_paid,
             self._realized_pnl, self._final_nav, self._risk_decision_id,
             self._precheck_fingerprint, self._candidate_material, self._approved_risk,
             self._entry_debit, self._entry_fee, self._strike, self._expiry,
             self._fee_classification, self._payoff_v2_sha256) = before
            self._faulted = True
            raise
        self._events.append(event)
        self._seen_event_ids.add(event_id)
        return copy.deepcopy(event)

    def _apply(self, event_type: str, p: dict[str, Any], *, replay: bool) -> None:
        prefix = "invalid replay" if replay else "invalid transition"
        if not isinstance(p, dict):
            raise JournalIntegrityError(f"{prefix}: event payload must be an object")
        if event_type == "SESSION_STARTED":
            if self._status is not None:
                raise JournalIntegrityError(f"{prefix}: duplicate session start")
            try:
                currency = MoneyCurrency(p["currency"])
                starting = _dec(p["starting_cash"], "starting_cash")
                locked = _dec(p["locked_cash_reserve"], "locked_cash_reserve")
            except (KeyError, ValueError) as exc:
                raise JournalIntegrityError(f"{prefix}: invalid session start") from exc
            if currency is not MoneyCurrency.USDT or currency is not self.currency:
                raise JournalIntegrityError("CURRENCY: journal session must be USDT")
            if starting < ZERO or locked < ZERO or p.get("session_id") != self.session_id:
                raise JournalIntegrityError(f"{prefix}: invalid starting balances")
            self._starting_cash, self._locked_cash, self._cash = starting, locked, starting
            self._status = JournalState.SESSION_STARTED
            return
        if self._status is None:
            raise JournalIntegrityError(f"{prefix}: event before session start")
        if event_type == "PRECHECK":
            if self._status is not JournalState.SESSION_STARTED:
                raise JournalIntegrityError(f"{prefix}: precheck from {self._status}")
            binding = p.get("candidate_fingerprint")
            if not isinstance(binding, str) or len(binding) != 64:
                raise JournalIntegrityError(f"{prefix}: precheck candidate identity missing")
            material = p.get("candidate_binding_material")
            if not isinstance(material, dict):
                raise JournalIntegrityError(f"{prefix}: candidate binding material missing")
            material_hash = hashlib.sha256(_canonical(material).encode("utf-8")).hexdigest()
            if material_hash != binding:
                raise JournalIntegrityError(f"{prefix}: candidate binding material does not match fingerprint")
            self._precheck_fingerprint = binding
            self._candidate_material = copy.deepcopy(material)
            self._status = JournalState.PRECHECK
            return
        if event_type in {"RISK_APPROVED", "PRECHECK_REJECTED"}:
            if self._status is not JournalState.PRECHECK:
                raise JournalIntegrityError(f"{prefix}: risk decision without precheck")
            identity = p.get("risk_decision_id")
            if not isinstance(identity, str) or len(identity) != 64:
                raise JournalIntegrityError(f"{prefix}: invalid risk decision identity")
            self._risk_decision_id = identity
            if event_type == "RISK_APPROVED":
                if p.get("account_currency") != MoneyCurrency.USDT.value or p.get("production_eligible") is not False:
                    raise JournalIntegrityError("CURRENCY/SAFETY: approval must be synthetic USDT paper only")
                budget = _dec(p.get("risk_budget"), "risk_budget")
                current_nav = _dec(p.get("current_nav"), "current_nav")
                fraction = _dec(p.get("risk_fraction"), "risk_fraction")
                entry_debit = _dec(p.get("entry_debit"), "entry_debit")
                reserve = _dec(p.get("one_tick_reserve"), "one_tick_reserve")
                risk_load = _dec(p.get("risk_load"), "risk_load")
                if current_nav <= ZERO or current_nav != self._cash + self._locked_cash:
                    raise JournalIntegrityError(f"{prefix}: approved NAV does not reconcile to journal balances")
                if fraction <= ZERO or fraction > Decimal("0.05") or budget != current_nav * fraction:
                    raise JournalIntegrityError(f"{prefix}: risk budget must match a <=5% current-NAV policy")
                if entry_debit < ZERO or reserve < ZERO or risk_load != entry_debit + reserve or risk_load > budget:
                    raise JournalIntegrityError(f"{prefix}: approved risk load is inconsistent or above cap")
                if entry_debit > self._cash or p.get("payoff_v2_sha256") != PAYOFF_V2_SHA256:
                    raise JournalIntegrityError(f"{prefix}: approved debit unavailable or payoff dependency missing")
                binding = p.get("candidate_fingerprint")
                if not isinstance(binding, str) or len(binding) != 64 or not p.get("policy_id"):
                    raise JournalIntegrityError(f"{prefix}: approved candidate/policy identity missing")
                policy_material = p.get("risk_policy_material")
                if not isinstance(policy_material, dict):
                    raise JournalIntegrityError(f"{prefix}: complete risk-policy material missing")
                policy_hash = hashlib.sha256(_canonical(policy_material).encode("utf-8")).hexdigest()
                if policy_hash != p.get("policy_fingerprint"):
                    raise JournalIntegrityError(f"{prefix}: risk-policy fingerprint mismatch")
                if (
                    policy_material.get("currency") != MoneyCurrency.USDT.value
                    or policy_material.get("policy_id") != p.get("policy_id")
                    or policy_material.get("risk_fraction") != p.get("risk_fraction")
                    or policy_material.get("allow_leverage") is not False
                    or policy_material.get("allow_borrowing") is not False
                    or policy_material.get("allow_short") is not False
                ):
                    raise JournalIntegrityError(f"{prefix}: risk policy does not match the approved no-leverage USDT policy")
                if binding != self._precheck_fingerprint:
                    raise JournalIntegrityError(f"{prefix}: approval candidate differs from precheck")
                identity_material = {
                    "policy_id": p["policy_id"],
                    "instrument_id": p["instrument_id"],
                    "quantity_btc": p["quantity_btc"],
                    "currency": MoneyCurrency.USDT.value,
                    "journal_hash": p["journal_hash_before_precheck"],
                    "current_nav": p["current_nav"],
                    "risk_fraction": p["risk_fraction"],
                    "risk_budget": p["risk_budget"],
                    "modeled_fill_price": p["modeled_fill_price"],
                    "premium_debit": p["premium_debit"],
                    "entry_fee": p["entry_fee"],
                    "entry_debit": p["entry_debit"],
                    "one_tick_reserve": p["one_tick_reserve"],
                    "risk_load": p["risk_load"],
                    "worst_case_economic_loss": p["worst_case_economic_loss"],
                    "fee_classification": p["fee_classification"],
                    "payoff_v2_sha256": p["payoff_v2_sha256"],
                    "decision_at_utc": p["decision_at_utc"],
                    "candidate_fingerprint": binding,
                    "policy_fingerprint": p["policy_fingerprint"],
                }
                expected_identity = hashlib.sha256(_canonical(identity_material).encode("utf-8")).hexdigest()
                if expected_identity != identity:
                    raise JournalIntegrityError(f"{prefix}: risk decision identity does not bind its contents")
                self._approved_risk = dict(p)
                self._status = JournalState.RISK_APPROVED
            else:
                self._status = JournalState.PRECHECK_REJECTED
            return
        if event_type == "SIMULATED_ENTRY":
            if self._status is not JournalState.RISK_APPROVED:
                raise JournalIntegrityError(f"{prefix}: entry without risk approval")
            debit = _dec(p.get("entry_debit"), "entry_debit")
            premium = _dec(p.get("premium_debit"), "premium_debit")
            fee = _dec(p.get("entry_fee"), "entry_fee")
            quantity = _dec(p.get("quantity_btc"), "quantity_btc")
            reservation = _dec(p.get("risk_reservation"), "risk_reservation")
            if debit != premium + fee or debit < ZERO or fee < ZERO or quantity <= ZERO or reservation < debit:
                raise JournalIntegrityError(f"{prefix}: inconsistent entry amounts")
            if p.get("risk_decision_id") != self._risk_decision_id:
                raise JournalIntegrityError(f"{prefix}: entry risk decision mismatch")
            if self._approved_risk is None:
                raise JournalIntegrityError(f"{prefix}: approved risk evidence missing")
            approved = self._approved_risk
            if self._candidate_material is None:
                raise JournalIntegrityError(f"{prefix}: candidate material is missing")
            contract = self._candidate_material.get("contract", {})
            quote = self._candidate_material.get("quote", {})
            fixture_qty = _dec(self._candidate_material.get("quantity_btc"), "candidate.quantity_btc")
            ask = _dec(quote.get("recorded_ask"), "candidate.recorded_ask")
            tick = _dec(contract.get("price_tick"), "candidate.price_tick")
            fee_index = _dec(quote.get("fee_reference_index"), "candidate.fee_reference_index")
            modeled_fill = ask + tick
            expected_premium = fixture_qty * modeled_fill
            expected_entry_fee = min(fee_index * Decimal("0.0003"), modeled_fill * Decimal("0.07")) * fixture_qty
            expected_reserve = fixture_qty * tick
            if (
                p.get("instrument_id") != contract.get("instrument_id")
                or quantity != fixture_qty
                or _dec(p.get("strike"), "strike") != _dec(contract.get("strike"), "candidate.strike")
                or p.get("expiry_at_utc") != contract.get("expiry_at_utc")
                or p.get("fee_classification") != contract.get("fee_classification")
                or p.get("payoff_v2_sha256") != PAYOFF_V2_SHA256
                or _dec(p.get("modeled_fill_price"), "modeled_fill_price") != modeled_fill
                or premium != expected_premium
                or fee != expected_entry_fee
                or debit != expected_premium + expected_entry_fee
                or _dec(p.get("one_tick_reserve"), "one_tick_reserve") != expected_reserve
            ):
                raise JournalIntegrityError(f"{prefix}: entry fields differ from bound candidate or fee arithmetic")
            if (
                debit != _dec(approved.get("entry_debit"), "approved.entry_debit")
                or fee != _dec(approved.get("entry_fee"), "approved.entry_fee")
                or premium != _dec(approved.get("premium_debit"), "approved.premium_debit")
                or reservation != _dec(approved.get("risk_load"), "approved.risk_load")
                or _dec(p.get("one_tick_reserve"), "one_tick_reserve") != _dec(approved.get("one_tick_reserve"), "approved.one_tick_reserve")
                or _dec(p.get("risk_budget"), "risk_budget") != _dec(approved.get("risk_budget"), "approved.risk_budget")
                or _dec(p.get("current_nav_at_approval"), "current_nav_at_approval") != _dec(approved.get("current_nav"), "approved.current_nav")
                or _dec(p.get("risk_fraction"), "risk_fraction") != _dec(approved.get("risk_fraction"), "approved.risk_fraction")
                or p.get("candidate_fingerprint") != approved.get("candidate_fingerprint")
                or p.get("payoff_v2_sha256") != PAYOFF_V2_SHA256
            ):
                raise JournalIntegrityError(f"{prefix}: entry does not match approved risk amounts")
            if p.get("currency") != MoneyCurrency.USDT.value or self.currency is not MoneyCurrency.USDT:
                raise JournalIntegrityError("CURRENCY: entry must be USDT")
            if self._cash < debit:
                raise JournalIntegrityError(f"{prefix}: entry exceeds cash")
            if p.get("terminal_index_price") is not None or p.get("settlement_payoff") is not None:
                raise JournalIntegrityError(f"{prefix}: terminal information leaked into entry")
            self._cash -= debit
            self._fees_paid += fee
            self._position_quantity = quantity
            self._risk_reservation = reservation
            self._entry_debit = debit
            self._entry_fee = fee
            self._strike = _dec(p.get("strike"), "strike")
            self._expiry = str(p.get("expiry_at_utc"))
            self._fee_classification = str(p.get("fee_classification"))
            self._payoff_v2_sha256 = str(p.get("payoff_v2_sha256"))
            self._status = JournalState.SIMULATED_ENTRY
            return
        if event_type == "POSITION_OPEN":
            if self._status is not JournalState.SIMULATED_ENTRY:
                raise JournalIntegrityError(f"{prefix}: position open without entry")
            if p.get("risk_decision_id") != self._risk_decision_id:
                raise JournalIntegrityError(f"{prefix}: position risk decision mismatch")
            if self._approved_risk is None or p.get("candidate_fingerprint") != self._approved_risk.get("candidate_fingerprint"):
                raise JournalIntegrityError(f"{prefix}: open-position candidate binding mismatch")
            if p.get("opened_at_utc") != self._approved_risk.get("decision_at_utc"):
                raise JournalIntegrityError(f"{prefix}: open timestamp differs from approved decision time")
            self._status = JournalState.POSITION_OPEN
            return
        if event_type == "SIMULATED_SETTLEMENT":
            if self._status is not JournalState.POSITION_OPEN:
                raise JournalIntegrityError(f"{prefix}: settlement without open position")
            terminal = _dec(p.get("terminal_index_price"), "terminal_index_price")
            gross = _dec(p.get("gross_settlement_payoff"), "gross_settlement_payoff")
            fee = _dec(p.get("conditional_delivery_fee"), "conditional_delivery_fee")
            credit = _dec(p.get("settlement_cash_credit"), "settlement_cash_credit")
            if terminal <= ZERO or gross < ZERO or fee < ZERO or fee > gross or credit != gross - fee:
                raise JournalIntegrityError(f"{prefix}: invalid settlement amounts")
            if (
                self._strike is None
                or self._approved_risk is None
                or p.get("risk_decision_id") != self._risk_decision_id
                or p.get("currency") != MoneyCurrency.USDT.value
                or p.get("fixture_only") is not True
                or p.get("payoff_v2_sha256") != PAYOFF_V2_SHA256
                or p.get("candidate_fingerprint") != self._approved_risk.get("candidate_fingerprint")
                or p.get("settled_at_utc") != self._expiry
            ):
                raise JournalIntegrityError(f"{prefix}: settlement identity, provenance, or expiry mismatch")
            intrinsic = max(terminal - self._strike, ZERO)
            if _dec(p.get("intrinsic_per_btc"), "intrinsic_per_btc") != intrinsic:
                raise JournalIntegrityError(f"{prefix}: settlement intrinsic field mismatch")
            if gross != intrinsic * self._position_quantity:
                raise JournalIntegrityError(f"{prefix}: settlement intrinsic mismatch")
            if self._fee_classification == "DAILY_FEE_EXEMPT":
                expected_fee = ZERO
            elif self._fee_classification == "NON_DAILY_CONDITIONAL":
                expected_fee = min(terminal * Decimal("0.00015"), intrinsic * Decimal("0.125")) * self._position_quantity
            else:
                raise JournalIntegrityError(f"{prefix}: invalid fee classification")
            if fee != expected_fee:
                raise JournalIntegrityError(f"{prefix}: conditional delivery fee mismatch")
            self._cash += credit
            self._fees_paid += fee
            self._status = JournalState.SIMULATED_SETTLEMENT
            return
        if event_type == "POSITION_CLOSED":
            if self._status is not JournalState.SIMULATED_SETTLEMENT:
                raise JournalIntegrityError(f"{prefix}: close without settlement")
            if p.get("risk_decision_id") != self._risk_decision_id:
                raise JournalIntegrityError(f"{prefix}: close risk decision mismatch")
            if (
                p.get("currency") != MoneyCurrency.USDT.value
                or p.get("fixture_only") is not True
                or self._approved_risk is None
                or p.get("candidate_fingerprint") != self._approved_risk.get("candidate_fingerprint")
            ):
                raise JournalIntegrityError(f"{prefix}: close identity/provenance mismatch")
            final_nav = _dec(p.get("final_nav"), "final_nav")
            pnl = _dec(p.get("realized_pnl"), "realized_pnl")
            expected_nav = self._cash + self._locked_cash
            if final_nav != expected_nav or pnl != final_nav - self._starting_cash - self._locked_cash:
                raise JournalIntegrityError(f"{prefix}: final NAV/accounting mismatch")
            self._final_nav, self._realized_pnl = final_nav, pnl
            self._position_quantity = ZERO
            self._risk_reservation = ZERO
            self._status = JournalState.POSITION_CLOSED
            return
        raise JournalIntegrityError(f"{prefix}: unknown event type {event_type}")
