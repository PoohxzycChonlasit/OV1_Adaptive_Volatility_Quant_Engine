"""Strictly offline, fixture-only USDT long-call paper runtime.

This module intentionally has no venue, HTTP, WebSocket, credential, or order
client imports. It orchestrates existing OV1 USDT risk/accounting components;
it is not a strategy or empirical-data admission path.
"""
from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
import re
import stat
import sys
import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Callable, Iterator

from ov1.accounting.usdt_paper_journal import (
    JournalIntegrityError,
    JournalState,
    UsdtPaperJournal,
)
from ov1.execution.usdt_options_paper_adapter import UsdtPaperLifecycleAdapter
from ov1.risk.usdt_paper_authority import (
    PAYOFF_V2_SHA256,
    FeeClassification,
    FixtureProvenance,
    MoneyCurrency,
    OptionContract,
    OptionQuoteFixture,
    OptionType,
    PaperPriceUnit,
    PaperQuantityUnit,
    PaperRiskPolicy,
    RiskDecision,
    RiskDecisionStatus,
    UsdtAccountRiskView,
    UsdtOptionCandidate,
    UsdtPaperRiskAuthority,
    candidate_fingerprint,
    candidate_fingerprint_material,
    risk_policy_fingerprint,
    risk_policy_fingerprint_material,
)

SCHEMA_VERSION = "ov1.options.paper.runtime.v1"
FIXTURE_SCHEMA_VERSION = "ov1.options.paper.fixture.v1"
INITIAL_CASH = Decimal("100.0000")
RISK_FRACTION = Decimal("0.05")
RISK_POLICY_ID = "USDT_PAPER_LONG_PREMIUM_5PCT_FIXTURE_V1"
ZERO = Decimal("0")
GENESIS_HASH = "0" * 64
PAYOFF_V2_PATH = Path(
    "F:/quant/research/ov1_bybit_1d_call_causal_pq_001/"
    "payoff_repair_v2/payoff_accounting_v2.py"
)
_CYCLE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
FaultHook = Callable[[str, dict[str, Any]], None]


class RuntimeIntegrityError(RuntimeError):
    """The runtime cannot prove a safe, deterministic account state."""


def _canonical(value: object) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def _sha256_bytes(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _is_reparse_point(path: Path) -> bool:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    if path.is_symlink():
        return True
    reparse_attribute = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
    return bool(getattr(info, "st_file_attributes", 0) & reparse_attribute)


def _assert_no_reparse_ancestors(path: Path) -> None:
    current = Path(os.path.abspath(path))
    while True:
        if _is_reparse_point(current):
            raise RuntimeIntegrityError(f"state path contains a symlink or reparse point: {current}")
        if current.parent == current:
            break
        current = current.parent


def _assert_safe_state_path(state_dir: Path, target: Path) -> None:
    root = Path(os.path.abspath(state_dir))
    candidate = Path(os.path.abspath(target))
    try:
        relative = candidate.relative_to(root)
    except ValueError as exc:
        raise RuntimeIntegrityError("state path escapes its configured directory") from exc
    _assert_no_reparse_ancestors(root)
    current = root
    for part in relative.parts:
        current = current / part
        if _is_reparse_point(current):
            raise RuntimeIntegrityError(f"state child is a symlink or reparse point: {current}")
        try:
            info = current.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISREG(info.st_mode) and info.st_nlink > 1:
            raise RuntimeIntegrityError(f"state file has multiple hard links: {current}")


def _validate_state_layout(state_dir: Path) -> None:
    root = Path(os.path.abspath(state_dir))
    _assert_no_reparse_ancestors(root)
    for name in (".writer.lock", ".risk-admission.lock", "run_manifest.json", "runtime_events.jsonl", "cycles", "HALT.requested"):
        path = root / name
        _assert_safe_state_path(root, path)
        if path.exists():
            expected_directory = name == "cycles"
            if expected_directory != path.is_dir():
                raise RuntimeIntegrityError(f"state child has an invalid file type: {name}")
    cycles = root / "cycles"
    if cycles.is_dir():
        for child in cycles.iterdir():
            _assert_safe_state_path(root, child)
            if not child.is_file() or child.suffix != ".jsonl" or _CYCLE_ID.fullmatch(child.stem) is None:
                raise RuntimeIntegrityError(f"unexpected cycle state path: {child.name}")


def _decimal(value: object, label: str, *, positive: bool = False, nonnegative: bool = False) -> Decimal:
    if not isinstance(value, str):
        raise RuntimeIntegrityError(f"{label} must be an exact decimal string")
    try:
        result = Decimal(value)
    except InvalidOperation as exc:
        raise RuntimeIntegrityError(f"{label} is not a Decimal") from exc
    if not result.is_finite():
        raise RuntimeIntegrityError(f"{label} must be finite")
    if positive and result <= ZERO:
        raise RuntimeIntegrityError(f"{label} must be positive")
    if nonnegative and result < ZERO:
        raise RuntimeIntegrityError(f"{label} must be nonnegative")
    return result


def _utc(value: object, label: str) -> datetime:
    if not isinstance(value, str):
        raise RuntimeIntegrityError(f"{label} must be a UTC timestamp string")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise RuntimeIntegrityError(f"{label} is not an ISO timestamp") from exc
    if parsed.tzinfo is None or parsed.utcoffset() != timedelta(0):
        raise RuntimeIntegrityError(f"{label} must be UTC")
    return parsed.astimezone(UTC)


def _module_hashes() -> dict[str, str]:
    import ov1.accounting.usdt_paper_journal as journal_module
    import ov1.execution.usdt_options_paper_adapter as adapter_module
    import ov1.risk.usdt_paper_authority as risk_module

    paths = {
        "runtime": Path(__file__).resolve(),
        "risk_authority": Path(risk_module.__file__).resolve(),
        "paper_journal": Path(journal_module.__file__).resolve(),
        "paper_adapter": Path(adapter_module.__file__).resolve(),
        "payoff_v2": PAYOFF_V2_PATH,
    }
    result: dict[str, str] = {}
    for name, path in paths.items():
        if not path.is_file():
            raise RuntimeIntegrityError(f"required pinned module is missing: {name}")
        result[name] = _sha256_file(path)
    if result["payoff_v2"] != PAYOFF_V2_SHA256:
        raise RuntimeIntegrityError("pinned Payoff Accounting v2 hash mismatch")
    return result


def _load_payoff_v2() -> Any:
    module_hash = _sha256_file(PAYOFF_V2_PATH)
    if module_hash != PAYOFF_V2_SHA256:
        raise RuntimeIntegrityError("pinned Payoff Accounting v2 hash mismatch")
    module_name = "ov1_pinned_payoff_accounting_v2_runtime"
    loaded = sys.modules.get(module_name)
    if loaded is not None and Path(loaded.__file__).resolve() == PAYOFF_V2_PATH.resolve():
        return loaded
    spec = importlib.util.spec_from_file_location(module_name, PAYOFF_V2_PATH)
    if spec is None or spec.loader is None:
        raise RuntimeIntegrityError("Payoff Accounting v2 cannot be loaded")
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module


class StateDirectoryLock:
    """Nonblocking OS lock; the operating system releases it on process exit."""

    def __init__(self, state_dir: Path) -> None:
        self.state_dir = Path(state_dir)
        self.path = self.state_dir / ".writer.lock"
        self._stream: Any = None
        self._windows = os.name == "nt"

    def __enter__(self) -> "StateDirectoryLock":
        _assert_no_reparse_ancestors(self.state_dir)
        if self.state_dir.exists() and not self.state_dir.is_dir():
            raise RuntimeIntegrityError("state path is not a directory")
        self.state_dir.mkdir(parents=True, exist_ok=True)
        _assert_safe_state_path(self.state_dir, self.path)
        self._stream = self.path.open("a+b")
        self._stream.seek(0, os.SEEK_END)
        if self._stream.tell() == 0:
            self._stream.write(b"\0")
            self._stream.flush()
            os.fsync(self._stream.fileno())
        self._stream.seek(0)
        try:
            if self._windows:
                import msvcrt

                msvcrt.locking(self._stream.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(self._stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except (OSError, BlockingIOError) as exc:
            self._stream.close()
            self._stream = None
            raise RuntimeError("state directory writer lock is already held") from exc
        return self

    def __exit__(self, exc_type: object, exc: object, traceback: object) -> None:
        if self._stream is None:
            return
        try:
            self._stream.seek(0)
            if self._windows:
                import msvcrt

                msvcrt.locking(self._stream.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fcntl.flock(self._stream.fileno(), fcntl.LOCK_UN)
        finally:
            self._stream.close()
            self._stream = None


class RiskAdmissionLock:
    """Serializes stop requests with the tiny risk-approval/entry commit window."""

    def __init__(self, state_dir: Path) -> None:
        self.state_dir = Path(state_dir)
        self.path = self.state_dir / ".risk-admission.lock"
        self._stream: Any = None

    def __enter__(self) -> "RiskAdmissionLock":
        _assert_no_reparse_ancestors(self.state_dir)
        self.state_dir.mkdir(parents=True, exist_ok=True)
        _assert_safe_state_path(self.state_dir, self.path)
        self._stream = self.path.open("a+b")
        self._stream.seek(0, os.SEEK_END)
        if self._stream.tell() == 0:
            self._stream.write(b"\0")
            self._stream.flush()
            os.fsync(self._stream.fileno())
        self._stream.seek(0)
        deadline = time.monotonic() + 10.0
        while True:
            try:
                if os.name == "nt":
                    import msvcrt

                    msvcrt.locking(self._stream.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(self._stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                return self
            except (OSError, BlockingIOError) as exc:
                if time.monotonic() >= deadline:
                    self._stream.close()
                    self._stream = None
                    raise RuntimeError("risk admission lock timed out") from exc
                time.sleep(0.025)

    def __exit__(self, exc_type: object, exc: object, traceback: object) -> None:
        if self._stream is None:
            return
        try:
            self._stream.seek(0)
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(self._stream.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fcntl.flock(self._stream.fileno(), fcntl.LOCK_UN)
        finally:
            self._stream.close()
            self._stream = None


@dataclass(frozen=True, slots=True)
class FixtureHeader:
    fixture_id: str
    provenance: FixtureProvenance
    currency: MoneyCurrency
    initial_cash: Decimal
    risk_fraction: Decimal


@dataclass(frozen=True, slots=True)
class FixtureEvent:
    event_id: str
    event_type: str
    event_time: datetime
    available_at: datetime
    raw: dict[str, Any]
    input_hash: str


@dataclass(frozen=True, slots=True)
class AccountState:
    cash: Decimal
    known_nav: Decimal | None
    active_cycle_id: str | None
    position_quantity_btc: Decimal
    risk_reservation: Decimal
    basis_cycle_id: str | None = None
    basis_sequence: int | None = None
    basis_hash: str | None = None


class RuntimeEventLog:
    """Append-only hash chain for orchestration; account effects stay in OV1 journals."""

    _FIELDS = {"sequence", "event_id", "event_type", "payload", "previous_hash", "event_hash"}

    def __init__(self, path: Path) -> None:
        self.path = path
        _assert_no_reparse_ancestors(self.path.parent)
        _assert_safe_state_path(self.path.parent, self.path)
        self.events: list[dict[str, Any]] = []
        self.by_id: dict[str, dict[str, Any]] = {}
        self._load()

    def _load(self) -> None:
        if not self.path.exists():
            return
        raw = self.path.read_bytes()
        if not raw.endswith(b"\n"):
            raise RuntimeIntegrityError("runtime event log has a partial final line")
        previous = GENESIS_HASH
        for seq, line in enumerate(raw.splitlines()):
            if not line:
                raise RuntimeIntegrityError(f"runtime event log has a blank line at {seq}")
            try:
                row = json.loads(line.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise RuntimeIntegrityError(f"runtime event log is corrupt at sequence {seq}") from exc
            if not isinstance(row, dict) or set(row) != self._FIELDS:
                raise RuntimeIntegrityError(f"runtime event schema mismatch at sequence {seq}")
            if row["sequence"] != seq or row["previous_hash"] != previous:
                raise RuntimeIntegrityError(f"runtime event sequence/hash link mismatch at {seq}")
            unhashed = {k: v for k, v in row.items() if k != "event_hash"}
            expected = _sha256_bytes(_canonical(unhashed).encode("utf-8"))
            if row["event_hash"] != expected:
                raise RuntimeIntegrityError(f"runtime event hash mismatch at sequence {seq}")
            if not isinstance(row["event_id"], str) or row["event_id"] in self.by_id:
                raise RuntimeIntegrityError("duplicate runtime event id")
            self.events.append(row)
            self.by_id[row["event_id"]] = row
            previous = row["event_hash"]

    @property
    def last_hash(self) -> str:
        return self.events[-1]["event_hash"] if self.events else GENESIS_HASH

    def get(self, event_id: str) -> dict[str, Any] | None:
        return self.by_id.get(event_id)

    def append(self, event_id: str, event_type: str, payload: dict[str, Any]) -> dict[str, Any]:
        _assert_safe_state_path(self.path.parent, self.path)
        if event_id in self.by_id:
            raise RuntimeIntegrityError(f"runtime event id already exists: {event_id}")
        record = {
            "sequence": len(self.events),
            "event_id": event_id,
            "event_type": event_type,
            "payload": payload,
            "previous_hash": self.last_hash,
        }
        row = {**record, "event_hash": _sha256_bytes(_canonical(record).encode("utf-8"))}
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if self.path.exists() and self.path.stat().st_size and not self.path.read_bytes().endswith(b"\n"):
            raise RuntimeIntegrityError("runtime event log has a partial final line")
        with self.path.open("ab") as stream:
            stream.write((_canonical(row) + "\n").encode("utf-8"))
            stream.flush()
            os.fsync(stream.fileno())
        self.events.append(row)
        self.by_id[event_id] = row
        return row


def _payload_from_json_line(line: bytes, line_number: int) -> dict[str, Any]:
    if not line.endswith(b"\n"):
        raise RuntimeIntegrityError(f"fixture line {line_number} lacks a final newline")
    try:
        value = json.loads(line.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise RuntimeIntegrityError(f"fixture JSON is invalid at line {line_number}") from exc
    if not isinstance(value, dict):
        raise RuntimeIntegrityError(f"fixture row {line_number} must be an object")
    return value


def _read_header(stream: Any) -> FixtureHeader:
    line = stream.readline()
    if not line:
        raise RuntimeIntegrityError("fixture is empty")
    row = _payload_from_json_line(line, 1)
    expected = {
        "record_type", "schema_version", "fixture_id", "provenance", "currency",
        "initial_cash", "risk_fraction", "network_allowed", "orders_allowed",
    }
    if set(row) != expected or row.get("record_type") != "HEADER":
        raise RuntimeIntegrityError("fixture header schema mismatch")
    if row.get("schema_version") != FIXTURE_SCHEMA_VERSION:
        raise RuntimeIntegrityError("unsupported fixture schema")
    if row.get("provenance") != FixtureProvenance.CONTROLLED_OFFLINE_FIXTURE.value:
        raise RuntimeIntegrityError("fixture source admission is blocked; controlled fixtures only")
    if row.get("network_allowed") is not False or row.get("orders_allowed") is not False:
        raise RuntimeIntegrityError("fixture may not enable network or orders")
    if row.get("currency") != MoneyCurrency.USDT.value:
        raise RuntimeIntegrityError("fixture currency must be USDT")
    initial = _decimal(row.get("initial_cash"), "initial_cash", nonnegative=True)
    fraction = _decimal(row.get("risk_fraction"), "risk_fraction", positive=True)
    if initial != INITIAL_CASH or fraction != RISK_FRACTION:
        raise RuntimeIntegrityError("fixture must use exactly 100 USDT and a 5% risk cap")
    fixture_id = row.get("fixture_id")
    if not isinstance(fixture_id, str) or not fixture_id.strip():
        raise RuntimeIntegrityError("fixture_id is required")
    return FixtureHeader(
        fixture_id,
        FixtureProvenance.CONTROLLED_OFFLINE_FIXTURE,
        MoneyCurrency.USDT,
        initial,
        fraction,
    )


def _iter_fixture_events(path: Path) -> Iterator[tuple[FixtureHeader, FixtureEvent]]:
    previous_event_time: datetime | None = None
    previous_available_at: datetime | None = None
    event_ids: dict[str, str] = {}
    with path.open("rb") as stream:
        header = _read_header(stream)
        for number, line in enumerate(stream, start=2):
            if not line:
                continue
            row = _payload_from_json_line(line, number)
            if row.get("record_type") != "EVENT":
                raise RuntimeIntegrityError(f"fixture line {number} is not an EVENT")
            event_id = row.get("event_id")
            event_type = row.get("event_type")
            if not isinstance(event_id, str) or not event_id.strip():
                raise RuntimeIntegrityError(f"fixture event id missing at line {number}")
            if event_type not in {"DECISION", "SETTLEMENT"}:
                raise RuntimeIntegrityError(f"unsupported event type at line {number}")
            common_fields = {
                "record_type", "event_id", "event_type", "event_time_utc", "available_at_utc",
            }
            if event_type == "DECISION":
                action = row.get("action")
                expected_fields = common_fields | (
                    {"action", "candidate", "cycle_id"}
                    if action == "LONG_CALL" else {"action", "reason"}
                    if action == "NO_TRADE" else {"action"}
                )
            else:
                expected_fields = common_fields | {"cycle_id", "terminal_index_usdt_per_btc"}
            if set(row) != expected_fields:
                raise RuntimeIntegrityError(f"fixture event schema mismatch at line {number}")
            event_time = _utc(row.get("event_time_utc"), "event_time_utc")
            available_at = _utc(row.get("available_at_utc"), "available_at_utc")
            if available_at < event_time:
                raise RuntimeIntegrityError(f"event {event_id} is available before its event time")
            if previous_event_time is not None and event_time < previous_event_time:
                raise RuntimeIntegrityError("fixture events are out of event-time order")
            if previous_available_at is not None and available_at < previous_available_at:
                raise RuntimeIntegrityError("fixture availability clock regressed")
            if event_type == "DECISION" and available_at != event_time:
                raise RuntimeIntegrityError("decision input is not available at its decision time")
            event_hash = _sha256_bytes(_canonical(row).encode("utf-8"))
            if event_id in event_ids and event_ids[event_id] != event_hash:
                raise RuntimeIntegrityError(f"conflicting duplicate event id: {event_id}")
            event_ids[event_id] = event_hash
            previous_event_time = event_time
            previous_available_at = available_at
            yield header, FixtureEvent(event_id, event_type, event_time, available_at, row, event_hash)


def _parse_candidate(raw: object, expected_decision: datetime) -> UsdtOptionCandidate:
    if not isinstance(raw, dict) or set(raw) != {"cycle_id", "decision_at_utc", "contract", "quantity_btc", "quote"}:
        raise RuntimeIntegrityError("candidate schema mismatch")
    cycle_id = raw.get("cycle_id")
    if not isinstance(cycle_id, str) or _CYCLE_ID.fullmatch(cycle_id) is None:
        raise RuntimeIntegrityError("candidate cycle id is invalid")
    decision_at = _utc(raw.get("decision_at_utc"), "candidate.decision_at_utc")
    if decision_at != expected_decision:
        raise RuntimeIntegrityError("candidate decision timestamp mismatch")
    contract_raw = raw.get("contract")
    quote_raw = raw.get("quote")
    if not isinstance(contract_raw, dict) or not isinstance(quote_raw, dict):
        raise RuntimeIntegrityError("candidate contract and quote are required")
    contract_fields = {
        "instrument_id", "underlying", "option_type", "strike", "quantity_unit",
        "minimum_quantity", "quantity_increment", "price_tick", "quote_currency",
        "settlement_currency", "premium_unit", "fee_currency", "fee_classification",
        "expiry_at_utc", "expiry_is_test_assumption", "fixture_contract_available",
        "is_long", "uses_borrowing",
    }
    quote_fields = {
        "instrument_id", "recorded_ask", "fee_reference_index", "price_unit",
        "fixture_capacity_btc", "provenance", "source_observed_at_utc",
        "decision_at_utc", "max_quote_age_seconds", "source_timestamp_is_test_clock",
        "displayed_bid",
    }
    if set(contract_raw) != contract_fields:
        raise RuntimeIntegrityError("candidate contract metadata schema mismatch")
    if set(quote_raw) != quote_fields:
        raise RuntimeIntegrityError("candidate quote metadata schema mismatch")
    for field in ("expiry_is_test_assumption", "fixture_contract_available", "is_long", "uses_borrowing"):
        if type(contract_raw[field]) is not bool:
            raise RuntimeIntegrityError(f"contract.{field} must be an explicit boolean")
    if type(quote_raw["source_timestamp_is_test_clock"]) is not bool:
        raise RuntimeIntegrityError("quote.source_timestamp_is_test_clock must be an explicit boolean")
    try:
        expiry_raw = contract_raw.get("expiry_at_utc")
        expiry = None if expiry_raw is None else _utc(expiry_raw, "contract.expiry_at_utc")
        fee_raw = contract_raw.get("fee_classification")
        fee_classification = FeeClassification(fee_raw) if isinstance(fee_raw, str) else None
        contract = OptionContract(
            instrument_id=str(contract_raw.get("instrument_id", "")),
            underlying=str(contract_raw.get("underlying", "")),
            option_type=OptionType(str(contract_raw.get("option_type", ""))),
            strike=_decimal(contract_raw.get("strike"), "contract.strike", positive=True),
            quantity_unit=PaperQuantityUnit(str(contract_raw.get("quantity_unit", ""))),
            minimum_quantity=_decimal(contract_raw.get("minimum_quantity"), "contract.minimum_quantity", positive=True),
            quantity_increment=_decimal(contract_raw.get("quantity_increment"), "contract.quantity_increment", positive=True),
            price_tick=_decimal(contract_raw.get("price_tick"), "contract.price_tick", positive=True),
            quote_currency=MoneyCurrency(str(contract_raw.get("quote_currency", ""))),
            settlement_currency=MoneyCurrency(str(contract_raw.get("settlement_currency", ""))),
            premium_unit=PaperPriceUnit(str(contract_raw.get("premium_unit", ""))),
            fee_currency=MoneyCurrency(str(contract_raw.get("fee_currency", ""))),
            fee_classification=fee_classification,
            expiry_at_utc=expiry,
            expiry_is_test_assumption=contract_raw["expiry_is_test_assumption"],
            fixture_contract_available=contract_raw["fixture_contract_available"],
            is_long=contract_raw["is_long"],
            uses_borrowing=contract_raw["uses_borrowing"],
        )
        provenance = FixtureProvenance(str(quote_raw.get("provenance", "")))
        source_raw = quote_raw.get("source_observed_at_utc")
        source_time = None if source_raw is None else _utc(source_raw, "quote.source_observed_at_utc")
        max_age = quote_raw.get("max_quote_age_seconds")
        if type(max_age) is not int or max_age <= 0:
            raise RuntimeIntegrityError("quote.max_quote_age_seconds must be a positive integer")
        bid_raw = quote_raw.get("displayed_bid")
        quote = OptionQuoteFixture(
            instrument_id=str(quote_raw.get("instrument_id", "")),
            recorded_ask=_decimal(quote_raw.get("recorded_ask"), "quote.recorded_ask", positive=True),
            fee_reference_index=_decimal(quote_raw.get("fee_reference_index"), "quote.fee_reference_index", positive=True),
            price_unit=PaperPriceUnit(str(quote_raw.get("price_unit", ""))),
            fixture_capacity_btc=_decimal(quote_raw.get("fixture_capacity_btc"), "quote.fixture_capacity_btc", nonnegative=True),
            provenance=provenance,
            source_observed_at_utc=source_time,
            decision_at_utc=_utc(quote_raw.get("decision_at_utc"), "quote.decision_at_utc"),
            max_quote_age=timedelta(seconds=max_age),
            source_timestamp_is_test_clock=quote_raw["source_timestamp_is_test_clock"],
            displayed_bid=None if bid_raw is None else _decimal(bid_raw, "quote.displayed_bid", nonnegative=True),
        )
        return UsdtOptionCandidate(
            contract=contract,
            quote=quote,
            quantity_btc=_decimal(raw.get("quantity_btc"), "candidate.quantity_btc", positive=True),
        )
    except (KeyError, TypeError, ValueError) as exc:
        if isinstance(exc, RuntimeIntegrityError):
            raise
        raise RuntimeIntegrityError("candidate metadata is invalid") from exc


def _candidate_cycle_id(raw: dict[str, Any]) -> str:
    cycle_id = raw.get("cycle_id")
    if not isinstance(cycle_id, str) or _CYCLE_ID.fullmatch(cycle_id) is None:
        raise RuntimeIntegrityError("cycle id is missing or invalid")
    return cycle_id


def _policy() -> PaperRiskPolicy:
    return PaperRiskPolicy(
        currency=MoneyCurrency.USDT,
        risk_fraction=RISK_FRACTION,
        policy_id=RISK_POLICY_ID,
        allow_leverage=False,
        allow_borrowing=False,
        allow_short=False,
    )


def _atomic_json(path: Path, payload: dict[str, Any]) -> None:
    material = dict(payload)
    material_hash = _sha256_bytes(_canonical(payload).encode("utf-8"))
    material["payload_sha256"] = material_hash
    encoded = (_canonical(material) + "\n").encode("utf-8")
    temp = path.with_name(path.name + f".tmp.{os.getpid()}")
    if temp.exists():
        raise RuntimeIntegrityError("stale atomic-write temporary exists; inspect state manually")
    with temp.open("xb") as stream:
        stream.write(encoded)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temp, path)


def _read_manifest(path: Path) -> dict[str, Any]:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeIntegrityError("run manifest is missing or corrupt") from exc
    if not isinstance(raw, dict) or "payload_sha256" not in raw:
        raise RuntimeIntegrityError("run manifest schema is invalid")
    digest = raw.pop("payload_sha256")
    if digest != _sha256_bytes(_canonical(raw).encode("utf-8")):
        raise RuntimeIntegrityError("run manifest hash mismatch")
    return raw


def _account_json(account: AccountState) -> dict[str, Any]:
    return {
        "cash": str(account.cash),
        "known_nav": None if account.known_nav is None else str(account.known_nav),
        "active_cycle_id": account.active_cycle_id,
        "position_quantity_btc": str(account.position_quantity_btc),
        "risk_reservation": str(account.risk_reservation),
        "basis_cycle_id": account.basis_cycle_id,
        "basis_sequence": account.basis_sequence,
        "basis_hash": account.basis_hash,
    }


class OfflineOptionsPaperRuntime:
    def __init__(
        self,
        fixture_path: Path,
        state_dir: Path,
        *,
        resume: bool = False,
        max_events: int | None = None,
        fault_hook: FaultHook | None = None,
    ) -> None:
        self.fixture_path = Path(fixture_path).resolve()
        self.state_dir = Path(state_dir).resolve()
        self.resume = resume
        self.max_events = max_events
        self.fault_hook = fault_hook
        if max_events is not None and (type(max_events) is not int or max_events <= 0):
            raise RuntimeIntegrityError("max_events must be a positive integer")
        if not self.fixture_path.is_file():
            raise RuntimeIntegrityError("fixture must be an existing local file")
        self.fixture_hash = _sha256_file(self.fixture_path)
        self.module_hashes = _module_hashes()
        self.payoff_v2 = _load_payoff_v2()
        self.policy = _policy()
        self.policy_hash = risk_policy_fingerprint(self.policy)
        self.manifest_path = self.state_dir / "run_manifest.json"
        self.events_path = self.state_dir / "runtime_events.jsonl"
        self.cycles_dir = self.state_dir / "cycles"
        self.event_log: RuntimeEventLog | None = None
        self.account = AccountState(INITIAL_CASH, INITIAL_CASH, None, ZERO, ZERO)
        self.candidates: dict[str, UsdtOptionCandidate] = {}
        self.source_hashes: dict[str, str] = {}
        self.duplicate_events_ignored = 0
        self.events_processed = 0
        self.first_time: datetime | None = None
        self.last_time: datetime | None = None

    def _manifest_payload(self, fixture_id: str) -> dict[str, Any]:
        config = {
            "initial_cash": str(INITIAL_CASH),
            "currency": MoneyCurrency.USDT.value,
            "risk_fraction": str(RISK_FRACTION),
            "risk_policy_id": RISK_POLICY_ID,
            "allow_leverage": False,
            "allow_borrowing": False,
            "allow_short": False,
            "network_allowed": False,
            "orders_allowed": False,
        }
        config_hash = _sha256_bytes(_canonical(config).encode("utf-8"))
        run_seed = _sha256_bytes(_canonical({
            "fixture_sha256": self.fixture_hash,
            "config_sha256": config_hash,
            "module_hashes": self.module_hashes,
            "fixture_id": fixture_id,
        }).encode("utf-8"))
        return {
            "schema_version": SCHEMA_VERSION,
            "run_id": f"OV1-USDT-OFFLINE-{run_seed[:16]}",
            "fixture_id": fixture_id,
            "fixture_sha256": self.fixture_hash,
            "config": config,
            "config_sha256": config_hash,
            "module_sha256": self.module_hashes,
            "policy_sha256": self.policy_hash,
            "payoff_v2_sha256": PAYOFF_V2_SHA256,
            "mode": "OFFLINE_CONTROLLED_FIXTURE_ONLY",
        }

    def _initialize_or_validate(self, fixture_id: str) -> None:
        _validate_state_layout(self.state_dir)
        if self.resume:
            if not self.manifest_path.is_file():
                raise RuntimeIntegrityError("resume requires an existing run manifest")
            manifest = _read_manifest(self.manifest_path)
            expected = self._manifest_payload(fixture_id)
            if manifest != expected:
                if manifest.get("fixture_sha256") != self.fixture_hash:
                    raise RuntimeIntegrityError("fixture hash mismatch; immutable run cannot be resumed")
                raise RuntimeIntegrityError("runtime code, policy, or fixture identity changed; resume blocked")
        else:
            if self.manifest_path.exists():
                raise RuntimeIntegrityError("state already exists; use resume explicitly")
            allowed_preinitialization = {".writer.lock", ".risk-admission.lock", "HALT.requested"}
            unexpected = [p.name for p in self.state_dir.iterdir() if p.name not in allowed_preinitialization]
            if unexpected:
                raise RuntimeIntegrityError(f"state directory is not empty: {unexpected}")
            self.cycles_dir.mkdir(parents=True, exist_ok=True)
            _atomic_json(self.manifest_path, self._manifest_payload(fixture_id))
        self.cycles_dir.mkdir(parents=True, exist_ok=True)
        self.event_log = RuntimeEventLog(self.events_path)

    def _fault(self, point: str, **context: Any) -> None:
        if self.fault_hook is not None:
            self.fault_hook(point, context)

    def _persist_halt(self, reason: str) -> None:
        assert self.event_log is not None
        existing_halt = self.event_log.get("RUN_HALTED")
        if existing_halt is not None:
            self._restore_account(existing_halt["payload"].get("account"))
            return

        self._reconcile_durable_account()
        self.event_log.append("RUN_HALTED", "RUN_HALTED", {
            "reason": reason,
            "account": _account_json(self.account),
        })

    def _reconcile_durable_account(self) -> None:
        """Rebuild halt state from the last acknowledged account and any pending journal."""
        assert self.event_log is not None
        latest_complete = next(
            (row for row in reversed(self.event_log.events) if row["event_type"] == "EVENT_COMPLETE"),
            None,
        )
        if latest_complete is None:
            self.account = AccountState(INITIAL_CASH, INITIAL_CASH, None, ZERO, ZERO)
        else:
            self._restore_account(latest_complete["payload"].get("account"))

        completed_event_ids = {
            row["payload"].get("source_event_id")
            for row in self.event_log.events
            if row["event_type"] == "EVENT_COMPLETE"
        }
        pending = [
            row for row in self.event_log.events
            if row["event_type"] == "EVENT_INTENT"
            and row["payload"].get("source_event_id") not in completed_event_ids
        ]
        if len(pending) > 1:
            raise RuntimeIntegrityError("multiple uncompleted event intents prevent safe halt reconciliation")
        if not pending:
            return

        cycle_id = pending[0]["payload"].get("cycle_id")
        if cycle_id is None:
            return
        if not isinstance(cycle_id, str) or _CYCLE_ID.fullmatch(cycle_id) is None:
            raise RuntimeIntegrityError("pending event intent has an invalid cycle id")
        journal_path = self._journal_path(cycle_id)
        if not journal_path.is_file():
            # The intent is durable but no cycle event was; the previous
            # acknowledged account remains authoritative.
            return

        journal = self._open_journal(cycle_id)
        previous_nav = self.account.known_nav
        if previous_nav is not None and journal.snapshot.starting_cash != previous_nav:
            raise RuntimeIntegrityError("pending cycle starting cash disagrees with the last acknowledged NAV")
        if self.account.active_cycle_id not in (None, cycle_id):
            raise RuntimeIntegrityError("pending cycle conflicts with the acknowledged open position")
        self._write_account_checkpoint(cycle_id, journal)

    def _cycle_claimed_by_other_event(self, cycle_id: str, event_id: str) -> bool:
        assert self.event_log is not None
        return any(
            row["event_type"] == "EVENT_INTENT"
            and row["payload"].get("cycle_id") == cycle_id
            and row["payload"].get("source_event_id") != event_id
            for row in self.event_log.events
        )

    def _append_intent(self, event: FixtureEvent, cycle_id: str | None) -> None:
        assert self.event_log is not None
        intent_id = f"intent:{event.event_id}"
        existing = self.event_log.get(intent_id)
        payload = {
            "source_event_id": event.event_id,
            "input_sha256": event.input_hash,
            "event_type": event.event_type,
            "event_time_utc": event.event_time.isoformat(),
            "available_at_utc": event.available_at.isoformat(),
            "cycle_id": cycle_id,
        }
        if existing is not None:
            if existing["payload"] != payload:
                raise RuntimeIntegrityError(f"conflicting duplicate event intent: {event.event_id}")
            return
        self.event_log.append(intent_id, "EVENT_INTENT", payload)

    def _completed(self, event: FixtureEvent) -> dict[str, Any] | None:
        assert self.event_log is not None
        row = self.event_log.get(f"complete:{event.event_id}")
        if row is None:
            return None
        if row["payload"].get("input_sha256") != event.input_hash:
            raise RuntimeIntegrityError(f"conflicting duplicate event completion: {event.event_id}")
        self._restore_account(row["payload"].get("account"))
        return row

    def _journal_path(self, cycle_id: str) -> Path:
        if _CYCLE_ID.fullmatch(cycle_id) is None:
            raise RuntimeIntegrityError("unsafe cycle id")
        _assert_safe_state_path(self.state_dir, self.cycles_dir)
        candidate = self.cycles_dir / f"{cycle_id}.jsonl"
        _assert_safe_state_path(self.state_dir, candidate)
        path = candidate.resolve()
        if path.parent != self.cycles_dir.resolve():
            raise RuntimeIntegrityError("cycle path escapes state directory")
        return path

    def _open_journal(self, cycle_id: str) -> UsdtPaperJournal:
        path = self._journal_path(cycle_id)
        if not path.is_file():
            raise RuntimeIntegrityError(f"cycle journal is missing: {cycle_id}")
        raw = path.read_bytes()
        if not raw.endswith(b"\n"):
            raise RuntimeIntegrityError(f"cycle journal {cycle_id} has no terminal newline")
        try:
            journal = UsdtPaperJournal.from_jsonl(
                raw.decode("utf-8"), expected_currency=MoneyCurrency.USDT,
            )
            # from_jsonl deliberately creates a read-only in-memory journal.
            # Rebind only after the runtime has validated the durable file and
            # terminal newline, so the existing adapter can append safely.
            journal.path = path
            return journal
        except (UnicodeDecodeError, JournalIntegrityError) as exc:
            raise RuntimeIntegrityError(f"cycle journal failed replay: {cycle_id}") from exc

    def _new_or_open_journal(self, cycle_id: str) -> UsdtPaperJournal:
        path = self._journal_path(cycle_id)
        if path.exists():
            return self._open_journal(cycle_id)
        if self.account.active_cycle_id is not None or self.account.known_nav is None:
            raise RuntimeIntegrityError("cannot start a new lifecycle while NAV is unknown")
        if self.account.cash != self.account.known_nav:
            raise RuntimeIntegrityError("flat account cash does not reconcile to known NAV")
        return UsdtPaperJournal(
            path=path,
            session_id=cycle_id,
            starting_cash=self.account.known_nav,
            currency=MoneyCurrency.USDT,
        )

    def _adapter(
        self,
        journal: UsdtPaperJournal,
        candidate: UsdtOptionCandidate,
        decision_at: datetime,
    ) -> tuple[UsdtPaperLifecycleAdapter, UsdtPaperRiskAuthority]:
        authority = UsdtPaperRiskAuthority(payoff_v2=self.payoff_v2, policy=self.policy)
        adapter = UsdtPaperLifecycleAdapter(
            journal=journal,
            risk_authority=authority,
            candidate=candidate,
            decision_at_utc=decision_at,
        )
        return adapter, authority

    def _write_account_checkpoint(self, cycle_id: str, journal: UsdtPaperJournal) -> None:
        snapshot = journal.snapshot
        status = snapshot.status
        active = status in {
            JournalState.RISK_APPROVED,
            JournalState.SIMULATED_ENTRY,
            JournalState.POSITION_OPEN,
            JournalState.SIMULATED_SETTLEMENT,
        }
        if active:
            nav = None
            active_cycle = cycle_id
        elif status is JournalState.POSITION_CLOSED:
            nav = snapshot.final_nav
            active_cycle = None
        else:
            nav = snapshot.current_nav
            active_cycle = None
        if nav is None and not active:
            raise RuntimeIntegrityError("cycle journal has neither known NAV nor open exposure")
        self.account = AccountState(
            cash=snapshot.cash_balance,
            known_nav=nav,
            active_cycle_id=active_cycle,
            position_quantity_btc=snapshot.position_quantity_btc,
            risk_reservation=snapshot.risk_reservation,
            basis_cycle_id=cycle_id,
            basis_sequence=len(journal.events) - 1,
            basis_hash=journal.last_hash,
        )

    def _checkpoint_from_prefix(self, cycle_id: str, sequence: int, expected_hash: str) -> AccountState:
        path = self._journal_path(cycle_id)
        if not path.is_file():
            raise RuntimeIntegrityError("account checkpoint journal is missing")
        raw = path.read_bytes()
        if not raw.endswith(b"\n"):
            raise RuntimeIntegrityError("account checkpoint journal has no terminal newline")
        lines = raw.splitlines(keepends=True)
        if sequence < 0 or sequence >= len(lines):
            raise RuntimeIntegrityError("account checkpoint journal sequence is unavailable")
        try:
            prefix = UsdtPaperJournal.from_jsonl(
                b"".join(lines[: sequence + 1]).decode("utf-8"),
                expected_currency=MoneyCurrency.USDT,
            )
        except (UnicodeDecodeError, JournalIntegrityError) as exc:
            raise RuntimeIntegrityError("account checkpoint prefix does not replay") from exc
        if prefix.last_hash != expected_hash:
            raise RuntimeIntegrityError("account checkpoint hash does not match journal prefix")
        snapshot = prefix.snapshot
        active = snapshot.status in {
            JournalState.RISK_APPROVED,
            JournalState.SIMULATED_ENTRY,
            JournalState.POSITION_OPEN,
            JournalState.SIMULATED_SETTLEMENT,
        }
        nav = None if active else (snapshot.final_nav if snapshot.status is JournalState.POSITION_CLOSED else snapshot.current_nav)
        if not active and nav is None:
            raise RuntimeIntegrityError("account checkpoint has unknown NAV while flat")
        return AccountState(
            cash=snapshot.cash_balance,
            known_nav=nav,
            active_cycle_id=cycle_id if active else None,
            position_quantity_btc=snapshot.position_quantity_btc,
            risk_reservation=snapshot.risk_reservation,
            basis_cycle_id=cycle_id,
            basis_sequence=sequence,
            basis_hash=expected_hash,
        )

    def _restore_account(self, payload: object) -> None:
        if not isinstance(payload, dict):
            raise RuntimeIntegrityError("completed runtime event lacks account checkpoint")
        basis_cycle = payload.get("basis_cycle_id")
        sequence = payload.get("basis_sequence")
        basis_hash = payload.get("basis_hash")
        if basis_cycle is None:
            expected = AccountState(INITIAL_CASH, INITIAL_CASH, None, ZERO, ZERO)
        else:
            if not isinstance(basis_cycle, str) or type(sequence) is not int or not isinstance(basis_hash, str):
                raise RuntimeIntegrityError("runtime account checkpoint identity is invalid")
            expected = self._checkpoint_from_prefix(basis_cycle, sequence, basis_hash)
        if _account_json(expected) != payload:
            raise RuntimeIntegrityError("runtime account snapshot disagrees with its OV1 journal basis")
        self.account = expected

    def _precheck_payload(self, decision: RiskDecision, candidate: UsdtOptionCandidate, decision_at: datetime) -> dict[str, Any]:
        policy = self.policy
        return {
            "risk_decision_id": decision.identity,
            "reason_code": decision.reason_code,
            "instrument_id": decision.instrument_id,
            "quantity_btc": str(decision.quantity_btc),
            "account_currency": decision.account_currency.value,
            "current_nav": None if decision.current_nav is None else str(decision.current_nav),
            "risk_budget": None if decision.risk_budget is None else str(decision.risk_budget),
            "modeled_fill_price": None if decision.modeled_fill_price is None else str(decision.modeled_fill_price),
            "premium_debit": None if decision.premium_debit is None else str(decision.premium_debit),
            "entry_fee": None if decision.entry_fee is None else str(decision.entry_fee),
            "entry_debit": None if decision.entry_debit is None else str(decision.entry_debit),
            "one_tick_reserve": None if decision.one_tick_reserve is None else str(decision.one_tick_reserve),
            "risk_load": None if decision.risk_load is None else str(decision.risk_load),
            "worst_case_economic_loss": None if decision.worst_case_economic_loss is None else str(decision.worst_case_economic_loss),
            "journal_hash_before_precheck": decision.account_journal_hash,
            "policy_id": decision.policy_id,
            "fee_classification": None if decision.fee_classification is None else decision.fee_classification.value,
            "payoff_v2_sha256": decision.payoff_v2_sha256,
            "production_eligible": False,
            "risk_fraction": str(policy.risk_fraction),
            "candidate_fingerprint": decision.candidate_fingerprint,
            "decision_at_utc": decision_at.isoformat(),
            "risk_policy_material": risk_policy_fingerprint_material(policy),
            "policy_fingerprint": risk_policy_fingerprint(policy),
            "runtime_recovered_precheck": True,
            "candidate_binding_material": candidate_fingerprint_material(candidate),
        }

    def _resume_precheck(
        self,
        adapter: UsdtPaperLifecycleAdapter,
        authority: UsdtPaperRiskAuthority,
        candidate: UsdtOptionCandidate,
        decision_at: datetime,
    ) -> RiskDecision:
        journal = adapter.journal
        precheck = next((e.payload for e in journal.events if e.event_type == "PRECHECK"), None)
        if precheck is None:
            raise RuntimeIntegrityError("PRECHECK recovery has no durable precheck event")
        binding = candidate_fingerprint(candidate)
        if precheck.get("candidate_fingerprint") != binding:
            raise RuntimeIntegrityError("PRECHECK recovery candidate identity mismatch")
        if precheck.get("candidate_binding_material") != candidate_fingerprint_material(candidate):
            raise RuntimeIntegrityError("PRECHECK recovery candidate material mismatch")
        if precheck.get("decision_at_utc") != decision_at.isoformat():
            raise RuntimeIntegrityError("PRECHECK recovery decision time mismatch")
        if journal.snapshot.current_nav is None:
            raise RuntimeIntegrityError("PRECHECK recovery requires known current NAV")
        view = UsdtAccountRiskView(
            currency=journal.currency,
            available_cash=journal.snapshot.available_cash,
            current_nav=journal.snapshot.current_nav,
            position_quantity_btc=journal.snapshot.position_quantity_btc,
            risk_reservation=journal.snapshot.risk_reservation,
            journal_last_hash=journal.last_hash,
            account_state_known=True,
        )
        decision = authority.authorize(candidate, view, decision_at_utc=decision_at)
        decision_payload = self._precheck_payload(decision, candidate, decision_at)
        if decision.status is RiskDecisionStatus.APPROVED:
            journal.record_risk_approved(decision_payload)
        else:
            journal.record_precheck_rejected(decision_payload)
        adapter.recover()
        return decision

    def _account_view_while_open(self, candidate: UsdtOptionCandidate, decision_at: datetime) -> RiskDecision:
        cycle_id = self.account.active_cycle_id
        if cycle_id is None:
            raise RuntimeIntegrityError("open-position account view has no cycle identity")
        journal = self._open_journal(cycle_id)
        authority = UsdtPaperRiskAuthority(payoff_v2=self.payoff_v2, policy=self.policy)
        view = UsdtAccountRiskView(
            currency=MoneyCurrency.USDT,
            available_cash=journal.snapshot.available_cash,
            current_nav=None,
            position_quantity_btc=journal.snapshot.position_quantity_btc,
            risk_reservation=journal.snapshot.risk_reservation,
            journal_last_hash=journal.last_hash,
            account_state_known=True,
        )
        return authority.authorize(candidate, view, decision_at_utc=decision_at)

    def _finish_event(
        self,
        event: FixtureEvent,
        *,
        outcome: str,
        reason: str | None = None,
        decision: RiskDecision | None = None,
        journal: UsdtPaperJournal | None = None,
        cycle_id: str | None = None,
    ) -> None:
        assert self.event_log is not None
        if journal is not None and cycle_id is not None:
            self._write_account_checkpoint(cycle_id, journal)
        payload: dict[str, Any] = {
            "source_event_id": event.event_id,
            "source_event_type": event.event_type,
            "event_time_utc": event.event_time.isoformat(),
            "available_at_utc": event.available_at.isoformat(),
            "input_sha256": event.input_hash,
            "outcome": outcome,
            "reason": reason,
            "risk_decision_id": None if decision is None else decision.identity,
            "risk_decision_status": None if decision is None else decision.status.value,
            "cycle_id": cycle_id,
            "journal_sequence": None if journal is None else len(journal.events) - 1,
            "journal_hash": None if journal is None else journal.last_hash,
            "account": _account_json(self.account),
        }
        self.event_log.append(f"complete:{event.event_id}", "EVENT_COMPLETE", payload)

    def _complete_existing_candidate(
        self,
        event: FixtureEvent,
        candidate: UsdtOptionCandidate,
        cycle_id: str,
        journal: UsdtPaperJournal,
        adapter: UsdtPaperLifecycleAdapter,
        authority: UsdtPaperRiskAuthority,
    ) -> tuple[str, str | None, RiskDecision | None]:
        status = journal.snapshot.status
        decision: RiskDecision | None = None
        if status is JournalState.SESSION_STARTED:
            with RiskAdmissionLock(self.state_dir):
                if (self.state_dir / "HALT.requested").exists():
                    return "HALTED_NO_RISK", "OPERATOR_STOP", None
                self._fault("before_risk_decision", event_id=event.event_id, cycle_id=cycle_id)
                decision = adapter.precheck()
                if decision.status is RiskDecisionStatus.REJECTED:
                    return "RISK_REJECTED", decision.reason_code, decision
                self._fault("after_risk_approval_before_entry", event_id=event.event_id, cycle_id=cycle_id)
                adapter.record_entry_only()
                self._fault("after_entry_debit", event_id=event.event_id, cycle_id=cycle_id)
                journal.record_position_open({
                    "risk_decision_id": journal.snapshot.risk_decision_id,
                    "candidate_fingerprint": candidate_fingerprint(candidate),
                    "opened_at_utc": event.event_time.isoformat(),
                    "fixture_only": True,
                })
                self._fault("after_position_open_before_ack", event_id=event.event_id, cycle_id=cycle_id)
            return "RISK_APPROVED", None, decision
        if status in {JournalState.PRECHECK, JournalState.RISK_APPROVED}:
            self._fault("before_precheck_recovery_lock", event_id=event.event_id, cycle_id=cycle_id)
            with RiskAdmissionLock(self.state_dir):
                if (self.state_dir / "HALT.requested").exists():
                    if status is JournalState.RISK_APPROVED:
                        adapter.recover()
                        decision = adapter.decision
                    return "HALTED_NO_RISK", "OPERATOR_STOP", decision
                if status is JournalState.PRECHECK:
                    decision = self._resume_precheck(adapter, authority, candidate, event.event_time)
                    status = journal.snapshot.status
                if status is JournalState.RISK_APPROVED:
                    adapter.recover()
                    if decision is None:
                        decision = adapter.decision
                    if decision is None:
                        raise RuntimeIntegrityError("recovered risk approval has no decision identity")
                    adapter.record_entry_only()
                    self._fault("after_entry_debit", event_id=event.event_id, cycle_id=cycle_id)
                    journal.record_position_open({
                        "risk_decision_id": journal.snapshot.risk_decision_id,
                        "candidate_fingerprint": candidate_fingerprint(candidate),
                        "opened_at_utc": event.event_time.isoformat(),
                        "fixture_only": True,
                        "recovered": True,
                    })
                    self._fault("after_position_open_before_ack", event_id=event.event_id, cycle_id=cycle_id)
                    return "RISK_APPROVED", "RECOVERED_APPROVAL", decision
        if status is JournalState.SIMULATED_ENTRY:
            adapter.recover()
            decision = adapter.decision
            if decision is None:
                raise RuntimeIntegrityError("recovered entry has no persisted risk decision")
            return "RISK_APPROVED", "RECOVERED_ENTRY", decision
        if status is JournalState.PRECHECK_REJECTED:
            adapter.recover()
            reason = next((e.payload.get("reason_code") for e in journal.events if e.event_type == "PRECHECK_REJECTED"), "RISK_REJECTED")
            decision = adapter.decision
            if decision is None:
                raise RuntimeIntegrityError("recovered rejection has no persisted risk decision")
            return "RISK_REJECTED", str(reason), decision
        if status in {JournalState.POSITION_OPEN, JournalState.SIMULATED_SETTLEMENT, JournalState.POSITION_CLOSED}:
            adapter.recover()
            decision = adapter.decision
            if decision is None:
                raise RuntimeIntegrityError("recovered lifecycle has no persisted risk decision")
            return "RISK_APPROVED", "RECOVERED_LIFECYCLE", decision
        raise RuntimeIntegrityError(f"unsupported cycle recovery state: {status.value}")

    def _decision(self, event: FixtureEvent) -> None:
        row = event.raw
        action = row.get("action")
        if action == "NO_TRADE":
            reason = row.get("reason")
            if reason != "NO_OPPORTUNITY":
                raise RuntimeIntegrityError("NO_TRADE reason is not an approved fixture reason")
            self._finish_event(event, outcome="NO_TRADE", reason=str(reason))
            return
        if action != "LONG_CALL":
            raise RuntimeIntegrityError("unsupported candidate action")
        cycle_id = _candidate_cycle_id(row["candidate"])
        if row.get("cycle_id") != cycle_id:
            raise RuntimeIntegrityError("decision/candidate cycle identity mismatch")
        if self._cycle_claimed_by_other_event(cycle_id, event.event_id):
            self._finish_event(event, outcome="RISK_REJECTED", reason="CYCLE_ALREADY_CLAIMED")
            return
        candidate = self._remember_candidate(event)
        self.candidates[cycle_id] = candidate
        if self.account.active_cycle_id is not None:
            decision = self._account_view_while_open(candidate, event.event_time)
            outcome = "NO_TRADE" if decision.reason_code == "CURRENT_NAV_UNKNOWN" else "RISK_REJECTED"
            self._finish_event(event, outcome=outcome, reason=decision.reason_code, decision=decision)
            return
        if self.account.known_nav is None:
            raise RuntimeIntegrityError("flat account has unknown NAV")
        if any(path.stem == cycle_id for path in self.cycles_dir.glob("*.jsonl")):
            journal = self._open_journal(cycle_id)
        else:
            journal = self._new_or_open_journal(cycle_id)
        adapter, authority = self._adapter(journal, candidate, event.event_time)
        outcome, reason, decision = self._complete_existing_candidate(
            event, candidate, cycle_id, journal, adapter, authority,
        )
        if journal.snapshot.status is JournalState.PRECHECK_REJECTED:
            outcome = "RISK_REJECTED"
        elif journal.snapshot.status in {
            JournalState.RISK_APPROVED, JournalState.SIMULATED_ENTRY,
            JournalState.POSITION_OPEN, JournalState.SIMULATED_SETTLEMENT,
        }:
            outcome = "RISK_APPROVED"
        self._finish_event(
            event, outcome=outcome, reason=reason, decision=decision,
            journal=journal, cycle_id=cycle_id,
        )

    def _remember_candidate(self, event: FixtureEvent) -> UsdtOptionCandidate:
        """Rebuild causal candidate state from the immutable fixture on every process start."""
        row = event.raw
        if event.event_type != "DECISION" or row.get("action") != "LONG_CALL":
            raise RuntimeIntegrityError("candidate reconstruction requires a LONG_CALL decision")
        candidate = _parse_candidate(row.get("candidate"), event.event_time)
        cycle_id = _candidate_cycle_id(row["candidate"])
        prior = self.candidates.get(cycle_id)
        if prior is not None and candidate_fingerprint(prior) != candidate_fingerprint(candidate):
            raise RuntimeIntegrityError("conflicting candidate replay for cycle")
        self.candidates[cycle_id] = candidate
        return candidate

    def _settlement(self, event: FixtureEvent) -> None:
        row = event.raw
        cycle_id = row.get("cycle_id")
        if not isinstance(cycle_id, str) or _CYCLE_ID.fullmatch(cycle_id) is None:
            raise RuntimeIntegrityError("settlement cycle id is invalid")
        if self.account.active_cycle_id != cycle_id:
            raise RuntimeIntegrityError("settlement does not match the open position")
        candidate = self.candidates.get(cycle_id)
        if candidate is None:
            raise RuntimeIntegrityError("settlement has no prior causal candidate event")
        expiry = candidate.contract.expiry_at_utc
        if expiry is None or event.event_time != expiry:
            raise RuntimeIntegrityError("settlement arrived before expiry or at a mismatched timestamp")
        if event.available_at < expiry:
            raise RuntimeIntegrityError("settlement is available before expiry")
        terminal = _decimal(row.get("terminal_index_usdt_per_btc"), "terminal_index_usdt_per_btc", positive=True)
        path = self._journal_path(cycle_id)
        journal = self._open_journal(cycle_id)
        adapter, _authority = self._adapter(journal, candidate, candidate.quote.decision_at_utc)
        if journal.snapshot.status is JournalState.POSITION_OPEN:
            self._fault("before_settlement", cycle_id=cycle_id, event_id=event.event_id)
            adapter.record_settlement_only(terminal, settled_at_utc=expiry)
            self._fault("after_settlement_credit", cycle_id=cycle_id, event_id=event.event_id)
            adapter.close_settled_position()
        elif journal.snapshot.status is JournalState.SIMULATED_SETTLEMENT:
            self._verify_existing_settlement(journal, terminal, expiry)
            adapter.recover()
        elif journal.snapshot.status is JournalState.POSITION_CLOSED:
            self._verify_existing_settlement(journal, terminal, expiry)
        else:
            raise RuntimeIntegrityError(f"settlement unsupported in state {journal.snapshot.status.value}")
        self._fault("after_close_before_ack", cycle_id=cycle_id, event_id=event.event_id)
        self._finish_event(event, outcome="SETTLED", journal=journal, cycle_id=cycle_id)

    @staticmethod
    def _verify_existing_settlement(journal: UsdtPaperJournal, terminal: Decimal, expiry: datetime) -> None:
        event = next((e for e in journal.events if e.event_type == "SIMULATED_SETTLEMENT"), None)
        if event is None:
            raise RuntimeIntegrityError("settlement journal event is missing")
        if Decimal(str(event.payload.get("terminal_index_price"))) != terminal:
            raise RuntimeIntegrityError("conflicting settlement replay")
        if event.payload.get("settled_at_utc") != expiry.isoformat():
            raise RuntimeIntegrityError("settlement timestamp replay mismatch")

    def _process(self, event: FixtureEvent) -> None:
        assert self.event_log is not None
        cycle_id: str | None = None
        if event.event_type == "DECISION" and event.raw.get("action") == "LONG_CALL":
            raw_candidate = event.raw.get("candidate")
            if isinstance(raw_candidate, dict):
                cycle_id = raw_candidate.get("cycle_id") if isinstance(raw_candidate.get("cycle_id"), str) else None
        elif event.event_type == "SETTLEMENT":
            cycle_id = event.raw.get("cycle_id") if isinstance(event.raw.get("cycle_id"), str) else None
        self._append_intent(event, cycle_id)
        if event.event_type == "DECISION":
            self._decision(event)
        else:
            self._settlement(event)
        self.events_processed += 1

    def _input_complete(self, event: FixtureEvent) -> dict[str, Any] | None:
        assert self.event_log is not None
        row = self.event_log.get(f"complete:{event.event_id}")
        if row is not None and row["payload"].get("input_sha256") != event.input_hash:
            raise RuntimeIntegrityError(f"conflicting duplicate event completion: {event.event_id}")
        return row

    def _summary(self, fixture_id: str, *, status: str) -> dict[str, Any]:
        assert self.event_log is not None
        cycle_summaries: list[dict[str, Any]] = []
        total_fees = ZERO
        for path in sorted(self.cycles_dir.glob("*.jsonl")):
            journal = self._open_journal(path.stem)
            snapshot = journal.snapshot
            total_fees += snapshot.fees_paid
            approval = next((e.payload for e in journal.events if e.event_type == "RISK_APPROVED"), None)
            rejection = next((e.payload for e in journal.events if e.event_type == "PRECHECK_REJECTED"), None)
            cycle_summaries.append({
                "cycle_id": path.stem,
                "status": snapshot.status.value,
                "starting_cash": str(snapshot.starting_cash),
                "cash_balance": str(snapshot.cash_balance),
                "final_nav": None if snapshot.final_nav is None else str(snapshot.final_nav),
                "realized_pnl": None if snapshot.realized_pnl is None else str(snapshot.realized_pnl),
                "position_quantity_btc": str(snapshot.position_quantity_btc),
                "risk_reservation": str(snapshot.risk_reservation),
                "known_nav": None if snapshot.current_nav is None and snapshot.final_nav is None else str(
                    snapshot.final_nav if snapshot.final_nav is not None else snapshot.current_nav
                ),
                "risk_budget": None if approval is None and rejection is None else str(
                    (approval or rejection).get("risk_budget")
                ),
                "risk_load": None if approval is None and rejection is None else str(
                    (approval or rejection).get("risk_load")
                ),
                "reason": None if rejection is None else str(rejection.get("reason_code")),
                "journal_sha256": _sha256_file(path),
                "fees_paid": str(snapshot.fees_paid),
            })
        complete_rows = [row for row in self.event_log.events if row["event_type"] == "EVENT_COMPLETE"]
        settlements = sum(row["payload"].get("outcome") == "SETTLED" for row in complete_rows)
        approved = sum(row["payload"].get("outcome") == "RISK_APPROVED" for row in complete_rows)
        rejects = sum(row["payload"].get("risk_decision_status") == RiskDecisionStatus.REJECTED.value for row in complete_rows)
        no_trade = sum(row["payload"].get("outcome") == "NO_TRADE" for row in complete_rows)
        last_completion = next((row for row in reversed(complete_rows)), None)
        if status == "HALTED":
            halt_row = next(
                (row for row in reversed(self.event_log.events) if row["event_type"] == "RUN_HALTED"),
                None,
            )
            if halt_row is None:
                raise RuntimeIntegrityError("HALTED summary has no durable halt checkpoint")
            self._restore_account(halt_row["payload"].get("account"))
        elif last_completion is not None:
            self._restore_account(last_completion["payload"].get("account"))
        decisions = [
            {
                "event_id": row["payload"].get("source_event_id"),
                "event_time_utc": row["payload"].get("event_time_utc"),
                "available_at_utc": row["payload"].get("available_at_utc"),
                "outcome": row["payload"].get("outcome"),
                "reason": row["payload"].get("reason"),
                "risk_decision_status": row["payload"].get("risk_decision_status"),
                "risk_decision_id": row["payload"].get("risk_decision_id"),
                "cycle_id": row["payload"].get("cycle_id"),
            }
            for row in complete_rows if row["payload"].get("source_event_type") == "DECISION"
        ]
        active: dict[str, Any] | None = None
        if self.account.active_cycle_id is not None:
            active_journal = self._open_journal(self.account.active_cycle_id)
            active = {
                "cycle_id": self.account.active_cycle_id,
                "quantity_btc": str(active_journal.snapshot.position_quantity_btc),
                "cash_balance": str(active_journal.snapshot.cash_balance),
                "risk_reservation": str(active_journal.snapshot.risk_reservation),
                "nav": None,
                "state": active_journal.snapshot.status.value,
            }
        hours = Decimal("0")
        if self.first_time is not None and self.last_time is not None:
            hours = Decimal(str((self.last_time - self.first_time).total_seconds())) / Decimal("3600")
        return {
            "schema_version": SCHEMA_VERSION,
            "run_id": self._manifest_payload(fixture_id)["run_id"],
            "fixture_id": fixture_id,
            "status": status,
            "initial_cash": str(INITIAL_CASH),
            "ending_cash": str(self.account.cash),
            "current_nav": None if self.account.known_nav is None else str(self.account.known_nav),
            "active_position": active,
            "risk_fraction": str(RISK_FRACTION),
            "simulated_hours": format(hours, ".1f"),
            "events_processed_this_process": self.events_processed,
            "approved_entries": approved,
            "risk_rejections": rejects,
            "no_trade_decisions": no_trade,
            "settlements": settlements,
            "duplicate_events_ignored": self.duplicate_events_ignored,
            "decisions": decisions,
            "fees_paid": str(total_fees),
            "cycles": cycle_summaries,
            "network_attempts": 0,
            "order_attempts": 0,
            "external_data_accessed": False,
            "payoff_v2_sha256": PAYOFF_V2_SHA256,
            "runtime_event_log_sha256": _sha256_file(self.events_path) if self.events_path.exists() else None,
        }

    def run(self) -> dict[str, Any]:
        if self.state_dir == self.fixture_path or self.fixture_path.is_relative_to(self.state_dir):
            raise RuntimeIntegrityError("fixture must remain outside mutable runtime state")
        with self.fixture_path.open("rb") as stream:
            header = _read_header(stream)
        self.source_hashes["fixture"] = self.fixture_hash
        self._initialize_or_validate(header.fixture_id)
        assert self.event_log is not None
        if (self.state_dir / "HALT.requested").exists():
            self._persist_halt("OPERATOR_STOP")
            return self._summary(header.fixture_id, status="HALTED")
        consumed = 0
        seen: dict[str, str] = {}
        try:
            for _event_header, event in _iter_fixture_events(self.fixture_path):
                if self.first_time is None:
                    self.first_time = event.event_time
                self.last_time = event.available_at
                prior_hash = seen.get(event.event_id)
                if prior_hash is not None:
                    if prior_hash != event.input_hash:
                        raise RuntimeIntegrityError(f"conflicting duplicate event id: {event.event_id}")
                    if self._input_complete(event) is not None:
                        self.duplicate_events_ignored += 1
                        continue
                else:
                    seen[event.event_id] = event.input_hash
                complete = self._input_complete(event)
                if complete is not None:
                    if not (
                        event.event_type == "DECISION"
                        and event.raw.get("action") == "LONG_CALL"
                        and complete["payload"].get("reason") == "CYCLE_ALREADY_CLAIMED"
                    ) and event.event_type == "DECISION" and event.raw.get("action") == "LONG_CALL":
                        self._remember_candidate(event)
                    self._restore_account(complete["payload"].get("account"))
                    self._fault("during_replay", event_id=event.event_id)
                    continue
                if (self.state_dir / "HALT.requested").exists():
                    self._persist_halt("OPERATOR_STOP")
                    return self._summary(header.fixture_id, status="HALTED")
                self._fault("after_halt_check_before_event", event_id=event.event_id)
                self._process(event)
                consumed += 1
                if (self.state_dir / "HALT.requested").exists():
                    self._persist_halt("OPERATOR_STOP")
                    return self._summary(header.fixture_id, status="HALTED")
                if self.max_events is not None and consumed >= self.max_events:
                    return self._summary(header.fixture_id, status="PAUSED")
            self._fault("before_shutdown", fixture_id=header.fixture_id)
        except KeyboardInterrupt:
            self._persist_halt("OPERATOR_INTERRUPT")
            return self._summary(header.fixture_id, status="HALTED")
        if self.account.active_cycle_id is not None:
            return self._summary(header.fixture_id, status="PARTIAL_OPEN")
        result = self._summary(header.fixture_id, status="COMPLETED")
        existing = self.event_log.get("RUN_COMPLETED")
        completion = {k: result[k] for k in (
            "run_id", "fixture_id", "ending_cash", "current_nav", "settlements", "risk_rejections",
        )}
        if existing is None:
            self.event_log.append("RUN_COMPLETED", "RUN_COMPLETED", completion)
        elif existing["payload"] != completion:
            raise RuntimeIntegrityError("completed run result changed on replay")
        result["runtime_event_log_sha256"] = _sha256_file(self.events_path)
        return result


def run_fixture(
    fixture_path: Path,
    state_dir: Path,
    *,
    resume: bool = False,
    max_events: int | None = None,
    fault_hook: FaultHook | None = None,
) -> dict[str, Any]:
    """Run or resume one deterministic local fixture stream under a single-writer lock."""
    with StateDirectoryLock(Path(state_dir)):
        runtime = OfflineOptionsPaperRuntime(
            fixture_path,
            state_dir,
            resume=resume,
            max_events=max_events,
            fault_hook=fault_hook,
        )
        return runtime.run()


def inspect_state(state_dir: Path) -> dict[str, Any]:
    state = Path(os.path.abspath(state_dir))
    with StateDirectoryLock(state):
        _validate_state_layout(state)
        manifest = _read_manifest(state / "run_manifest.json")
        log = RuntimeEventLog(state / "runtime_events.jsonl")
        completed = [row for row in log.events if row["event_type"] == "EVENT_COMPLETE"]
        halted = [row for row in log.events if row["event_type"] == "RUN_HALTED"]
        if len(halted) > 1 or (halted and log.events[-1] is not halted[-1]):
            raise RuntimeIntegrityError("halted runtime event is duplicated or not terminal")
        # Rebuild the latest account from acknowledged completions plus any
        # durable pending cycle journal. This is read-only: reconciliation
        # updates only the temporary in-memory AccountState.
        validator = object.__new__(OfflineOptionsPaperRuntime)
        validator.state_dir = state
        validator.cycles_dir = state / "cycles"
        validator.event_log = log
        validator._reconcile_durable_account()
        latest_account = _account_json(validator.account)
        if halted:
            halt_account = halted[-1]["payload"].get("account")
            halt_validator = object.__new__(OfflineOptionsPaperRuntime)
            halt_validator.state_dir = state
            halt_validator.cycles_dir = state / "cycles"
            halt_validator._restore_account(halt_account)
            if _account_json(halt_validator.account) != latest_account:
                raise RuntimeIntegrityError("halt checkpoint disagrees with the durable journal account")
        return {
            "run_id": manifest["run_id"],
            "mode": manifest["mode"],
            "fixture_id": manifest["fixture_id"],
            "fixture_sha256": manifest["fixture_sha256"],
            "events": len(log.events),
            "decisions": [
                {
                    "event_id": row["payload"].get("source_event_id"),
                    "event_time_utc": row["payload"].get("event_time_utc"),
                    "outcome": row["payload"].get("outcome"),
                    "reason": row["payload"].get("reason"),
                    "risk_decision_status": row["payload"].get("risk_decision_status"),
                    "risk_decision_id": row["payload"].get("risk_decision_id"),
                    "cycle_id": row["payload"].get("cycle_id"),
                }
                for row in completed if row["payload"].get("source_event_type") == "DECISION"
            ],
            "latest_account": latest_account,
            "network_attempts": 0,
            "order_attempts": 0,
        }


def request_stop(state_dir: Path) -> None:
    state = Path(os.path.abspath(state_dir))
    if not state.is_dir():
        raise RuntimeIntegrityError("state directory does not exist")
    marker = state / "HALT.requested"
    payload = {"reason": "OPERATOR_STOP", "requested_at_utc": datetime.now(UTC).isoformat()}
    with RiskAdmissionLock(state):
        _validate_state_layout(state)
        _assert_safe_state_path(state, marker)
        try:
            with marker.open("x", encoding="utf-8", newline="\n") as stream:
                stream.write(_canonical(payload) + "\n")
                stream.flush()
                os.fsync(stream.fileno())
        except FileExistsError:
            return


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="OV1 offline USDT options paper runtime (controlled fixtures only)")
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("run", "resume"):
        command = sub.add_parser(name, help="run/resume one local JSONL fixture without network or orders")
        command.add_argument("--fixture", required=True, type=Path)
        command.add_argument("--state-dir", required=True, type=Path)
        command.add_argument("--no-network", action="store_true", required=True)
        command.add_argument("--no-orders", action="store_true", required=True)
        command.add_argument("--max-events", type=int, default=None, help="pause after this many newly processed events")
    for name in ("inspect", "stop"):
        command = sub.add_parser(name, help="inspect local state or request safe offline stop")
        command.add_argument("--state-dir", required=True, type=Path)
        command.add_argument("--no-network", action="store_true", required=True)
        command.add_argument("--no-orders", action="store_true", required=True)
    return parser


def main(argv: list[str] | None = None) -> int:
    try:
        args = _parser().parse_args(argv)
    except SystemExit as exc:
        return int(exc.code)
    try:
        if args.command in {"run", "resume"}:
            result = run_fixture(
                args.fixture,
                args.state_dir,
                resume=args.command == "resume",
                max_events=args.max_events,
            )
            print(json.dumps(result, sort_keys=True, indent=2))
            return 0 if result["status"] in {"COMPLETED", "PAUSED", "PARTIAL_OPEN"} else 3
        if args.command == "inspect":
            print(json.dumps(inspect_state(args.state_dir), sort_keys=True, indent=2))
            return 0
        if args.command == "stop":
            request_stop(args.state_dir)
            print(json.dumps({"status": "STOP_REQUESTED", "state_dir": str(args.state_dir.resolve())}, sort_keys=True))
            return 0
        raise RuntimeIntegrityError("unsupported CLI command")
    except (RuntimeIntegrityError, RuntimeError, OSError, ValueError) as exc:
        print(json.dumps({"status": "HALTED", "error": str(exc)}, sort_keys=True), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
