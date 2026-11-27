from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation, ROUND_CEILING, localcontext
from pathlib import Path
from typing import Any, Iterable

import httpx

ROOT = Path(__file__).resolve().parents[1]
EVIDENCE_DIR = ROOT / "evidence/OV1-001/OV1_ETH_USDC_OPTIONS_INVENTORY_RECOVERY_002"
PROTOCOL_PATH = EVIDENCE_DIR / "recovery-protocol.json"
START_PATH = EVIDENCE_DIR / "acquisition-started.json"
OBSERVATION_PATH = EVIDENCE_DIR / "recovery-observation.json"
FREEZE_PATH = EVIDENCE_DIR / "candidate-freeze.json"
REPORT_PATH = EVIDENCE_DIR / "recovery-report.md"
BASE_URL = "https://www.deribit.com/api/v2"
MAX_GET_REQUESTS = 6
MAX_INVENTORY_DECODED_BYTES = 16 * 1024 * 1024
MAX_TOTAL_RESPONSE_BYTES = 20 * 1024 * 1024
MAX_REQUEST_SECONDS = 30
MAX_BOOK_AGE_MS = 2_000
NAV_USDC = Decimal("100")
RISK_CAP_FRACTION = Decimal("0.05")
STANDARD_TAKER_RATE = Decimal("0.0003")
OPTION_FEE_CAP = Decimal("0.125")
ZERO = Decimal("0")


class DiagnosticError(ValueError):
    """Fail-closed input, integrity, or product validation error."""


class ResponseLimitError(DiagnosticError):
    def __init__(self, code: str, body: bytes, observed_chunk_bytes: int = 0) -> None:
        self.code = code
        self.body = body
        self.observed_chunk_bytes = observed_chunk_bytes
        super().__init__(code)


def _no_duplicate_json_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    value: dict[str, Any] = {}
    for key, item in pairs:
        if key in value:
            raise DiagnosticError("DUPLICATE_JSON_KEY")
        value[key] = item
    return value


def _reject_json_constant(value: str) -> None:
    raise DiagnosticError(f"NONSTANDARD_JSON_NUMBER:{value}")


def parse_complete_jsonrpc(body: bytes, *, complete: bool, status_code: int) -> dict[str, Any]:
    if status_code != 200:
        raise DiagnosticError(f"HTTP_STATUS_NOT_200:{status_code}")
    if complete is not True:
        raise DiagnosticError("INCOMPLETE_RESPONSE_BODY")
    if type(body) is not bytes:
        raise DiagnosticError("RESPONSE_BODY_NOT_BYTES")
    try:
        text = body.decode("utf-8", errors="strict")
    except UnicodeDecodeError as exc:
        raise DiagnosticError("RESPONSE_BODY_NOT_UTF8") from exc
    try:
        envelope = json.loads(
            text,
            parse_float=Decimal,
            parse_int=int,
            parse_constant=_reject_json_constant,
            object_pairs_hook=_no_duplicate_json_keys,
        )
    except (json.JSONDecodeError, InvalidOperation) as exc:
        raise DiagnosticError("INVALID_JSON_BODY") from exc
    if type(envelope) is not dict or envelope.get("jsonrpc") != "2.0":
        raise DiagnosticError("INVALID_JSONRPC_ENVELOPE")
    if "error" in envelope:
        raise DiagnosticError("JSONRPC_ERROR_PRESENT")
    if "result" not in envelope:
        raise DiagnosticError("JSONRPC_RESULT_MISSING")
    return envelope


def _decimal(value: object, label: str, *, positive: bool = False, nonnegative: bool = False) -> Decimal:
    if type(value) is Decimal:
        result = value
    elif type(value) is int:
        result = Decimal(value)
    else:
        raise DiagnosticError(f"{label}_NOT_EXACT_DECIMAL")
    if not result.is_finite():
        raise DiagnosticError(f"{label}_NONFINITE")
    if positive and result <= ZERO:
        raise DiagnosticError(f"{label}_NOT_POSITIVE")
    if nonnegative and result < ZERO:
        raise DiagnosticError(f"{label}_NEGATIVE")
    return result


def _positive_int(value: object, label: str) -> int:
    if type(value) is not int or value <= 0:
        raise DiagnosticError(f"{label}_NOT_POSITIVE_INTEGER")
    return value


@dataclass(frozen=True, slots=True)
class OptionSpec:
    instrument_name: str
    instrument_id: int
    option_type: str
    strike: Decimal
    expiration_timestamp: int
    contract_size: Decimal
    min_trade_amount: Decimal
    tick_size: Decimal
    tick_size_steps: tuple[tuple[Decimal, Decimal], ...]
    taker_commission: Decimal
    state: str
    is_active: bool
    base_currency: str
    quote_currency: str
    counter_currency: str
    settlement_currency: str
    price_index: str
    instrument_type: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "instrument_name": self.instrument_name,
            "instrument_id": self.instrument_id,
            "kind": "option",
            "instrument_type": self.instrument_type,
            "base_currency": self.base_currency,
            "quote_currency": self.quote_currency,
            "counter_currency": self.counter_currency,
            "settlement_currency": self.settlement_currency,
            "price_index": self.price_index,
            "option_type": self.option_type,
            "strike": str(self.strike),
            "expiration_timestamp": self.expiration_timestamp,
            "contract_size": str(self.contract_size),
            "min_trade_amount": str(self.min_trade_amount),
            "quantity_increment": str(self.min_trade_amount),
            "tick_size": str(self.tick_size),
            "tick_size_steps": [
                {"above_price": str(above), "tick_size": str(tick)}
                for above, tick in self.tick_size_steps
            ],
            "taker_commission": str(self.taker_commission),
            "state": self.state,
            "is_active": self.is_active,
        }


def _tick_steps(value: object, base_tick: Decimal) -> tuple[tuple[Decimal, Decimal], ...]:
    if type(value) is not list:
        raise DiagnosticError("TICK_SIZE_STEPS_NOT_ARRAY")
    steps: list[tuple[Decimal, Decimal]] = []
    for item in value:
        if type(item) is not dict or "above_price" not in item or "tick_size" not in item:
            raise DiagnosticError("TICK_SIZE_STEP_MALFORMED")
        above = _decimal(item["above_price"], "TICK_BOUNDARY", positive=True)
        tick = _decimal(item["tick_size"], "STEP_TICK", positive=True)
        if tick % base_tick != ZERO:
            raise DiagnosticError("STEP_TICK_NOT_MULTIPLE_OF_BASE")
        steps.append((above, tick))
    if [step[0] for step in steps] != sorted({step[0] for step in steps}):
        raise DiagnosticError("TICK_SIZE_STEPS_NOT_STRICTLY_INCREASING")
    return tuple(steps)


def option_spec_from_row(row: object) -> OptionSpec:
    if type(row) is not dict:
        raise DiagnosticError("INSTRUMENT_ROW_NOT_OBJECT")
    required = {
        "instrument_name",
        "instrument_id",
        "kind",
        "instrument_type",
        "base_currency",
        "quote_currency",
        "counter_currency",
        "settlement_currency",
        "price_index",
        "state",
        "is_active",
        "option_type",
        "strike",
        "expiration_timestamp",
        "contract_size",
        "min_trade_amount",
        "tick_size",
        "tick_size_steps",
        "taker_commission",
    }
    missing = sorted(required - row.keys())
    if missing:
        raise DiagnosticError("CANDIDATE_FIELDS_MISSING:" + ",".join(missing))
    name = row["instrument_name"]
    if type(name) is not str or not name.startswith("ETH_USDC-"):
        raise DiagnosticError("INSTRUMENT_NAME_NOT_ETH_USDC_LINEAR")
    string_fields = (
        "kind",
        "instrument_type",
        "base_currency",
        "quote_currency",
        "counter_currency",
        "settlement_currency",
        "price_index",
        "state",
        "option_type",
    )
    if any(type(row[field]) is not str for field in string_fields):
        raise DiagnosticError("CANDIDATE_IDENTITY_FIELD_INVALID")
    if (
        row["kind"] != "option"
        or row["instrument_type"] != "linear"
        or row["base_currency"] != "ETH"
        or row["quote_currency"] != "USDC"
        or row["counter_currency"] != "USDC"
        or row["settlement_currency"] != "USDC"
        or row["price_index"] != "eth_usdc"
    ):
        raise DiagnosticError("CANDIDATE_PRODUCT_IDENTITY_MISMATCH")
    if row["option_type"] not in {"call", "put"}:
        raise DiagnosticError("OPTION_TYPE_INVALID")
    expected_side = "-C" if row["option_type"] == "call" else "-P"
    if not name.endswith(expected_side):
        raise DiagnosticError("OPTION_TYPE_NAME_MISMATCH")
    if row["state"] != "open" or row["is_active"] is not True:
        raise DiagnosticError("CANDIDATE_NOT_ACTIVE_OPEN")
    if type(row["is_active"]) is not bool:
        raise DiagnosticError("IS_ACTIVE_NOT_BOOLEAN")
    instrument_id = _positive_int(row["instrument_id"], "INSTRUMENT_ID")
    strike = _decimal(row["strike"], "STRIKE", positive=True)
    expiry = _positive_int(row["expiration_timestamp"], "EXPIRATION_TIMESTAMP")
    contract_size = _decimal(row["contract_size"], "CONTRACT_SIZE", positive=True)
    if contract_size != Decimal("1"):
        raise DiagnosticError("ETH_USDC_CONTRACT_MULTIPLIER_MISMATCH")
    min_amount = _decimal(row["min_trade_amount"], "MIN_TRADE_AMOUNT", positive=True)
    base_tick = _decimal(row["tick_size"], "TICK_SIZE", positive=True)
    steps = _tick_steps(row["tick_size_steps"], base_tick)
    taker = _decimal(row["taker_commission"], "TAKER_COMMISSION", nonnegative=True)
    return OptionSpec(
        instrument_name=name,
        instrument_id=instrument_id,
        option_type=row["option_type"],
        strike=strike,
        expiration_timestamp=expiry,
        contract_size=contract_size,
        min_trade_amount=min_amount,
        tick_size=base_tick,
        tick_size_steps=steps,
        taker_commission=taker,
        state=row["state"],
        is_active=row["is_active"],
        base_currency=row["base_currency"],
        quote_currency=row["quote_currency"],
        counter_currency=row["counter_currency"],
        settlement_currency=row["settlement_currency"],
        price_index=row["price_index"],
        instrument_type=row["instrument_type"],
    )


def parse_inventory(result: object) -> tuple[list[OptionSpec], dict[str, int]]:
    if type(result) is not list:
        raise DiagnosticError("INVENTORY_RESULT_NOT_ARRAY")
    counts = {
        "returned_instrument_rows": len(result),
        "eth_usdc_named_rows": 0,
        "active_open_eth_usdc_rows": 0,
        "active_open_eth_usdc_calls": 0,
        "active_open_eth_usdc_puts": 0,
        "rejected_inverse_eth_rows": 0,
        "excluded_inactive_or_nonopen_eth_usdc_rows": 0,
        "excluded_unrelated_rows": 0,
    }
    candidates: list[OptionSpec] = []
    for row in result:
        if type(row) is not dict:
            raise DiagnosticError("INVENTORY_ROW_NOT_OBJECT")
        name = row.get("instrument_name")
        if type(name) is not str:
            raise DiagnosticError("INVENTORY_ROW_NAME_MISSING")
        if not name.startswith("ETH_USDC-"):
            base = row.get("base_currency")
            settlement = row.get("settlement_currency")
            instrument_type = row.get("instrument_type")
            if base == "ETH" and (settlement == "ETH" or instrument_type == "reversed"):
                counts["rejected_inverse_eth_rows"] += 1
            else:
                counts["excluded_unrelated_rows"] += 1
            continue
        counts["eth_usdc_named_rows"] += 1
        identity_fields = (
            "kind",
            "instrument_type",
            "base_currency",
            "quote_currency",
            "counter_currency",
            "settlement_currency",
            "price_index",
            "state",
            "is_active",
        )
        if any(field not in row for field in identity_fields):
            raise DiagnosticError("ETH_USDC_IDENTITY_FIELDS_MISSING")
        if (
            row["kind"] != "option"
            or row["instrument_type"] != "linear"
            or row["base_currency"] != "ETH"
            or row["quote_currency"] != "USDC"
            or row["counter_currency"] != "USDC"
            or row["settlement_currency"] != "USDC"
            or row["price_index"] != "eth_usdc"
        ):
            raise DiagnosticError("ETH_USDC_NAME_PRODUCT_IDENTITY_CONFLICT")
        if type(row["is_active"]) is not bool or type(row["state"]) is not str:
            raise DiagnosticError("ETH_USDC_LIFECYCLE_FIELDS_INVALID")
        if row["state"] != "open" or row["is_active"] is not True:
            counts["excluded_inactive_or_nonopen_eth_usdc_rows"] += 1
            continue
        spec = option_spec_from_row(row)
        counts["active_open_eth_usdc_rows"] += 1
        if spec.option_type == "call":
            counts["active_open_eth_usdc_calls"] += 1
        else:
            counts["active_open_eth_usdc_puts"] += 1
        candidates.append(spec)
    return candidates, counts


def select_call(
    options: Iterable[OptionSpec], *, index_price: Decimal, server_time_ms: int
) -> OptionSpec | None:
    index = _decimal(index_price, "INDEX_PRICE", positive=True)
    now_ms = _positive_int(server_time_ms, "SERVER_TIME_MS")
    lower = now_ms + 24 * 60 * 60 * 1000
    upper = now_ms + 7 * 24 * 60 * 60 * 1000
    threshold = index * Decimal("1.05")
    eligible = [
        item
        for item in options
        if item.option_type == "call"
        and lower <= item.expiration_timestamp <= upper
        and item.strike >= threshold
    ]
    if not eligible:
        return None
    earliest_expiry = min(item.expiration_timestamp for item in eligible)
    same_expiry = [item for item in eligible if item.expiration_timestamp == earliest_expiry]
    return min(same_expiry, key=lambda item: (item.strike, item.instrument_name, item.instrument_id))


def round_quantity_up(
    requested: Decimal, *, minimum: Decimal, increment: Decimal
) -> Decimal:
    requested = _decimal(requested, "REQUESTED_QUANTITY", nonnegative=True)
    minimum = _decimal(minimum, "MINIMUM_QUANTITY", positive=True)
    increment = _decimal(increment, "QUANTITY_INCREMENT", positive=True)
    target = max(requested, minimum)
    with localcontext() as context:
        context.prec = 64
        steps = (target / increment).to_integral_value(rounding=ROUND_CEILING)
        result = steps * increment
    if result < minimum or result % increment != ZERO:
        raise DiagnosticError("ROUNDED_QUANTITY_INVALID")
    return result


def effective_tick(spec: OptionSpec, price: Decimal) -> Decimal:
    value = _decimal(price, "PRICE", positive=True)
    tick = spec.tick_size
    for above_price, step_tick in spec.tick_size_steps:
        if value > above_price:
            tick = step_tick
        else:
            break
    return tick


def _level_list(value: object, label: str, *, descending: bool) -> list[tuple[Decimal, Decimal]]:
    if type(value) is not list:
        raise DiagnosticError(f"{label}_NOT_ARRAY")
    output: list[tuple[Decimal, Decimal]] = []
    previous: Decimal | None = None
    for item in value:
        if type(item) is not list or len(item) != 2:
            raise DiagnosticError(f"{label}_LEVEL_MALFORMED")
        price = _decimal(item[0], f"{label}_PRICE", positive=True)
        amount = _decimal(item[1], f"{label}_AMOUNT", positive=True)
        if previous is not None and ((price > previous) if descending else (price < previous)):
            raise DiagnosticError(f"{label}_NOT_PRICE_SORTED")
        previous = price
        output.append((price, amount))
    return output


def validate_order_book(
    result: object,
    *,
    spec: OptionSpec,
    post_book_server_time_ms: int | None,
    max_age_ms: int = MAX_BOOK_AGE_MS,
) -> dict[str, Any]:
    if type(result) is not dict:
        raise DiagnosticError("ORDER_BOOK_RESULT_NOT_OBJECT")
    if result.get("instrument_name") != spec.instrument_name:
        raise DiagnosticError("ORDER_BOOK_INSTRUMENT_MISMATCH")
    if result.get("state") != "open":
        raise DiagnosticError("ORDER_BOOK_NOT_OPEN")
    timestamp = _positive_int(result.get("timestamp"), "BOOK_TIMESTAMP")
    server_time: int | None = None
    age_ms: int | None = None
    if post_book_server_time_ms is not None:
        server_time = _positive_int(post_book_server_time_ms, "POST_BOOK_SERVER_TIME")
        if timestamp > server_time:
            raise DiagnosticError("BOOK_TIMESTAMP_AFTER_SERVER_TIME")
        age_ms = server_time - timestamp
        if age_ms > max_age_ms:
            raise DiagnosticError("BOOK_STALE")
    change_id = _positive_int(result.get("change_id"), "BOOK_CHANGE_ID")
    bids = _level_list(result.get("bids"), "BIDS", descending=True)
    asks = _level_list(result.get("asks"), "ASKS", descending=False)
    if not asks:
        raise DiagnosticError("ASK_SIDE_EMPTY")
    for price, _ in (*bids, *asks):
        if price % effective_tick(spec, price) != ZERO:
            raise DiagnosticError("BOOK_PRICE_OFF_TICK")
    best_ask = _decimal(result.get("best_ask_price"), "BEST_ASK", positive=True)
    best_ask_amount = _decimal(result.get("best_ask_amount"), "BEST_ASK_AMOUNT", positive=True)
    if best_ask != asks[0][0] or best_ask_amount != asks[0][1]:
        raise DiagnosticError("BEST_ASK_FIELDS_DISAGREE")
    if bids:
        best_bid = _decimal(result.get("best_bid_price"), "BEST_BID", positive=True)
        best_bid_amount = _decimal(result.get("best_bid_amount"), "BEST_BID_AMOUNT", positive=True)
        if best_bid != bids[0][0] or best_bid_amount != bids[0][1]:
            raise DiagnosticError("BEST_BID_FIELDS_DISAGREE")
        if best_bid > best_ask:
            raise DiagnosticError("BOOK_CROSSED")
    else:
        best_bid = ZERO
        best_bid_amount = ZERO
        reported_bid = _decimal(result.get("best_bid_price"), "BEST_BID", nonnegative=True)
        reported_bid_amount = _decimal(result.get("best_bid_amount"), "BEST_BID_AMOUNT", nonnegative=True)
        if reported_bid != ZERO or reported_bid_amount != ZERO:
            raise DiagnosticError("EMPTY_BID_FIELDS_DISAGREE")
    return {
        "instrument_name": spec.instrument_name,
        "timestamp": timestamp,
        "post_book_server_time_ms": server_time,
        "age_ms": age_ms,
        "state": "open",
        "change_id": change_id,
        "best_bid_price": str(best_bid),
        "best_bid_amount": str(best_bid_amount),
        "best_ask_price": str(best_ask),
        "best_ask_amount": str(best_ask_amount),
        "bids": [[str(price), str(amount)] for price, amount in bids],
        "asks": [[str(price), str(amount)] for price, amount in asks],
        "continuity_proven": False,
    }


def depth_walk_asks(
    asks: Iterable[tuple[Decimal, Decimal]], quantity: Decimal
) -> tuple[Decimal, Decimal]:
    remaining = _decimal(quantity, "ORDER_QUANTITY", positive=True)
    notional = ZERO
    worst_price: Decimal | None = None
    for price, amount in asks:
        price = _decimal(price, "ASK_PRICE", positive=True)
        amount = _decimal(amount, "ASK_AMOUNT", positive=True)
        taken = min(remaining, amount)
        notional += price * taken
        remaining -= taken
        worst_price = price
        if remaining == ZERO:
            break
    if remaining > ZERO or worst_price is None:
        raise DiagnosticError("INSUFFICIENT_VISIBLE_ASK_DEPTH")
    return notional, worst_price


def calculate_risk_load(
    *,
    spec: OptionSpec,
    asks: list[tuple[Decimal, Decimal]],
    quantity: Decimal,
    index_price: Decimal,
    nav_usdc: Decimal = NAV_USDC,
    cap_fraction: Decimal = RISK_CAP_FRACTION,
) -> dict[str, Decimal | str]:
    q = _decimal(quantity, "ORDER_QUANTITY", positive=True)
    index = _decimal(index_price, "INDEX_PRICE", positive=True)
    nav = _decimal(nav_usdc, "NAV", positive=True)
    fraction = _decimal(cap_fraction, "CAP_FRACTION", positive=True)
    if fraction > RISK_CAP_FRACTION:
        raise DiagnosticError("RISK_CAP_EXCEEDS_EXISTING_FIVE_PERCENT_LIMIT")
    if q < spec.min_trade_amount or q % spec.min_trade_amount != ZERO:
        raise DiagnosticError("ORDER_QUANTITY_OFF_INCREMENT")
    raw_premium, worst_ask = depth_walk_asks(asks, q)
    tick = effective_tick(spec, worst_ask)
    with localcontext() as context:
        context.prec = 64
        adverse_allowance = q * tick
        stressed_premium = raw_premium + adverse_allowance
        fee_rate = max(spec.taker_commission, STANDARD_TAKER_RATE)
        fee_before_cap = index * q * fee_rate
        entry_fee_cap = stressed_premium * OPTION_FEE_CAP
        entry_fee = min(fee_before_cap, entry_fee_cap)
        entry_debit = stressed_premium + entry_fee
        existing_reserve = q * tick
        risk_load = entry_debit + existing_reserve
        budget = nav * fraction
        headroom = budget - risk_load
    return {
        "quantity_eth": q,
        "raw_ask_premium_usdc": raw_premium,
        "depth_walk_vwap_usdc_per_eth": raw_premium / q,
        "worst_consumed_ask_usdc_per_eth": worst_ask,
        "effective_tick_usdc_per_eth": tick,
        "adverse_price_allowance_usdc": adverse_allowance,
        "stressed_premium_usdc": stressed_premium,
        "fee_rate_used": fee_rate,
        "entry_fee_before_cap_usdc": fee_before_cap,
        "entry_fee_cap_usdc": entry_fee_cap,
        "entry_fee_usdc": entry_fee,
        "entry_debit_usdc": entry_debit,
        "existing_one_tick_reserve_usdc": existing_reserve,
        "total_risk_load_usdc": risk_load,
        "nav_usdc": nav,
        "risk_cap_fraction": fraction,
        "risk_budget_usdc": budget,
        "risk_budget_headroom_usdc": headroom,
        "verdict": "INDICATIVE_AFFORDABLE" if risk_load <= budget else "INDICATIVE_OVER_CAP",
    }


def _strict_body_from_chunks(
    chunks: Iterable[bytes],
    *,
    max_bytes: int,
    remaining_total_bytes: int,
    deadline_monotonic: float | None = None,
    declared_length: int | None = None,
) -> bytes:
    bound = min(max_bytes, remaining_total_bytes)
    body = bytearray()
    for chunk in chunks:
        if deadline_monotonic is not None and time.monotonic() > deadline_monotonic:
            raise ResponseLimitError("REQUEST_DEADLINE_EXCEEDED", bytes(body))
        if type(chunk) is not bytes:
            raise DiagnosticError("HTTP_BODY_CHUNK_NOT_BYTES")
        if len(body) + len(chunk) > bound:
            body.extend(chunk[: max(0, bound - len(body))])
            code = "INVENTORY_DECODED_BODY_LIMIT" if max_bytes == MAX_INVENTORY_DECODED_BYTES else "TOTAL_RESPONSE_BODY_LIMIT"
            raise ResponseLimitError(code, bytes(body), len(chunk))
        body.extend(chunk)
        if len(body) == bound:
            if declared_length == bound:
                return bytes(body)
            if declared_length is None:
                code = "INVENTORY_DECODED_BODY_COMPLETION_UNVERIFIED" if max_bytes == MAX_INVENTORY_DECODED_BYTES else "TOTAL_RESPONSE_BODY_COMPLETION_UNVERIFIED"
                raise ResponseLimitError(code, bytes(body))
    return bytes(body)


def _utc_now() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def _json_default(value: object) -> str:
    if isinstance(value, Decimal):
        return str(value)
    raise TypeError(f"cannot JSON encode {type(value).__name__}")


def _write_json_atomic(path: Path, value: object) -> None:
    temporary = path.with_suffix(path.suffix + ".tmp")
    encoded = json.dumps(value, sort_keys=True, indent=2, default=_json_default).encode("utf-8")
    temporary.write_bytes(encoded + b"\n")
    temporary.replace(path)


def _safe_fields_for_instrument(result: dict[str, Any], spec: OptionSpec) -> dict[str, Any]:
    detail = option_spec_from_row(result)
    if detail.to_dict() != spec.to_dict():
        raise DiagnosticError("FROZEN_INSTRUMENT_METADATA_CHANGED")
    return detail.to_dict()


class BoundedAcquisition:
    def __init__(self, protocol_sha256: str, reader_sha256: str) -> None:
        self.protocol_sha256 = protocol_sha256
        self.reader_sha256 = reader_sha256
        self.receipts: list[dict[str, Any]] = []
        self.total_response_body_bytes = 0
        self.failure: str | None = None
        self.request_started = _utc_now()
        self.inventory_summary: dict[str, int] = {}
        self.index_price: Decimal | None = None
        self.selection_server_time_ms: int | None = None
        self.selection_server_time_utc: str | None = None
        self.frozen: OptionSpec | None = None
        self.detail: dict[str, Any] | None = None
        self.book: dict[str, Any] | None = None
        self.risk: dict[str, Decimal | str] | None = None
        self.decision = "INSUFFICIENT_INPUTS"
        self.stop_reason: str | None = None

    def observation(self) -> dict[str, Any]:
        risk = None
        if self.risk is not None:
            risk = {key: str(value) if isinstance(value, Decimal) else value for key, value in self.risk.items()}
        return {
            "mission_id": "OV1_ETH_USDC_OPTIONS_INVENTORY_RECOVERY_002",
            "protocol_version": "OV1_ETH_USDC_NEAREST_105PCT_OTM_LONG_CALL_V1",
            "protocol_sha256": self.protocol_sha256,
            "reader_sha256": self.reader_sha256,
            "captured_at_utc": _utc_now(),
            "source": "https://www.deribit.com/api/v2 (unauthenticated public GET only)",
            "request_count": len(self.receipts),
            "request_limits": {
                "max_get_requests": MAX_GET_REQUESTS,
                "max_inventory_decoded_body_bytes": MAX_INVENTORY_DECODED_BYTES,
                "max_total_response_body_bytes": MAX_TOTAL_RESPONSE_BYTES,
                "redirects_followed": 0,
                "automatic_retries": 0,
                "credentials_used": False,
                "raw_bodies_retained": False,
            },
            "aggregate_response_body_bytes": self.total_response_body_bytes,
            "inventory": self.inventory_summary,
            "index_price_eth_usdc": None if self.index_price is None else str(self.index_price),
            "selection_server_time_ms": self.selection_server_time_ms,
            "selection_server_time_utc": self.selection_server_time_utc,
            "candidate_freeze_path": str(FREEZE_PATH) if self.frozen is not None else None,
            "candidate": None if self.frozen is None else self.frozen.to_dict(),
            "verified_instrument_detail": self.detail,
            "option_book": self.book,
            "risk": risk,
            "decision": self.decision,
            "stop_reason": self.stop_reason,
            "requests": self.receipts,
        }

    def save(self) -> None:
        _write_json_atomic(OBSERVATION_PATH, self.observation())

    def get(
        self,
        client: httpx.Client,
        *,
        method: str,
        params: dict[str, str],
        inventory: bool = False,
    ) -> dict[str, Any]:
        if len(self.receipts) >= MAX_GET_REQUESTS:
            raise DiagnosticError("GET_REQUEST_LIMIT_REACHED")
        if self.total_response_body_bytes >= MAX_TOTAL_RESPONSE_BYTES:
            raise DiagnosticError("TOTAL_RESPONSE_BODY_LIMIT_REACHED")
        allowed = {
            "public/get_instruments",
            "public/get_index_price",
            "public/get_time",
            "public/get_instrument",
            "public/get_order_book",
        }
        if method not in allowed:
            raise DiagnosticError("METHOD_NOT_ALLOWLISTED")
        remaining_total = MAX_TOTAL_RESPONSE_BYTES - self.total_response_body_bytes
        response_limit = MAX_INVENTORY_DECODED_BYTES if inventory else remaining_total
        expected_order = ["public/get_instruments", "public/get_index_price", "public/get_time", "public/get_instrument", "public/get_order_book", "public/get_time"]
        if method != expected_order[len(self.receipts)]:
            raise DiagnosticError("REQUEST_SEQUENCE_MISMATCH")
        request_started = _utc_now()
        monotonic_deadline = time.monotonic() + MAX_REQUEST_SECONDS
        endpoint = f"{BASE_URL}/{method}"
        receipt: dict[str, Any] = {
            "sequence": len(self.receipts) + 1,
            "http_method": "GET",
            "api_method": method,
            "url": None,
            "params": dict(params),
            "requested_at_utc": request_started,
            "received_at_utc": None,
            "status_code": None,
            "response_content_type": None,
            "content_encoding": None,
            "content_length_header": None,
            "response_body_bytes_wire": 0,
            "response_body_bytes_decoded": 0,
            "response_body_sha256": None,
            "response_body_hash_scope": None,
            "body_complete": False,
            "redirect_location_present": False,
            "error_kind": None,
            "jsonrpc_id": None,
        }
        self.receipts.append(receipt)
        try:
            with client.stream("GET", endpoint, params=params) as response:
                receipt["url"] = str(response.request.url)
                receipt["status_code"] = response.status_code
                receipt["response_content_type"] = response.headers.get("content-type")
                receipt["content_encoding"] = response.headers.get("content-encoding", "identity").lower()
                receipt["content_length_header"] = response.headers.get("content-length")
                receipt["redirect_location_present"] = "location" in response.headers
                if response.status_code != 200:
                    raise DiagnosticError(f"HTTP_STATUS_NOT_200:{response.status_code}")
                if receipt["redirect_location_present"]:
                    raise DiagnosticError("REDIRECT_RESPONSE_REJECTED")
                if receipt["content_encoding"] not in {"", "identity"}:
                    raise DiagnosticError("UNEXPECTED_CONTENT_ENCODING")
                content_type = (receipt["response_content_type"] or "").split(";", 1)[0].strip().lower()
                if content_type != "application/json":
                    raise DiagnosticError("UNEXPECTED_CONTENT_TYPE")
                declared_length: int | None = None
                if receipt["content_length_header"] is not None:
                    try:
                        declared_length = int(receipt["content_length_header"])
                    except (TypeError, ValueError) as exc:
                        raise DiagnosticError("CONTENT_LENGTH_INVALID") from exc
                    if declared_length < 0:
                        raise DiagnosticError("CONTENT_LENGTH_INVALID")
                    if declared_length > response_limit or declared_length > remaining_total:
                        raise ResponseLimitError("DECLARED_RESPONSE_BODY_LIMIT", b"")
                body = _strict_body_from_chunks(
                    response.iter_raw(chunk_size=16 * 1024),
                    max_bytes=response_limit,
                    remaining_total_bytes=remaining_total,
                    deadline_monotonic=monotonic_deadline,
                    declared_length=declared_length,
                )
                receipt["response_body_bytes_wire"] = len(body)
                receipt["response_body_bytes_decoded"] = len(body)
                receipt["response_body_sha256"] = hashlib.sha256(body).hexdigest()
                receipt["response_body_hash_scope"] = "RECEIVED_BODY_BYTES"
                self.total_response_body_bytes += len(body)
                if declared_length is not None and len(body) != declared_length:
                    raise DiagnosticError("CONTENT_LENGTH_BODY_MISMATCH")
                receipt["body_complete"] = True
                receipt["response_body_hash_scope"] = "FULL_RESPONSE_BODY"
                envelope = parse_complete_jsonrpc(body, complete=True, status_code=response.status_code)
                receipt["jsonrpc_id"] = envelope.get("id")
                self.save()
                return envelope
        except ResponseLimitError as exc:
            partial = exc.body
            receipt["response_body_bytes_wire"] = len(partial)
            receipt["response_body_bytes_decoded"] = len(partial)
            receipt["response_body_sha256"] = hashlib.sha256(partial).hexdigest() if partial else None
            receipt["response_body_hash_scope"] = "PARTIAL_RESPONSE_BODY"
            receipt["error_kind"] = exc.code
            self.total_response_body_bytes += len(partial)
            raise
        except (httpx.TimeoutException, httpx.TransportError) as exc:
            receipt["error_kind"] = f"HTTP_TRANSPORT:{type(exc).__name__}"
            raise DiagnosticError(receipt["error_kind"]) from exc
        except DiagnosticError as exc:
            receipt["error_kind"] = str(exc)
            raise
        finally:
            receipt["received_at_utc"] = _utc_now()
            if receipt["body_complete"] and receipt["response_body_bytes_wire"]:
                self.total_response_body_bytes = max(
                    self.total_response_body_bytes,
                    sum(int(item["response_body_bytes_wire"]) for item in self.receipts),
                )
            self.save()
            if time.monotonic() > monotonic_deadline and receipt["error_kind"] is None:
                receipt["error_kind"] = "REQUEST_DEADLINE_EXCEEDED"
                self.failure = "REQUEST_DEADLINE_EXCEEDED"
                self.save()
                raise DiagnosticError("REQUEST_DEADLINE_EXCEEDED")


def _server_time_result(result: object) -> tuple[int, str]:
    if type(result) is not int or result <= 0:
        raise DiagnosticError("SERVER_TIME_RESULT_INVALID")
    timestamp = datetime.fromtimestamp(result // 1000, UTC).replace(
        microsecond=(result % 1000) * 1000
    )
    return result, timestamp.isoformat().replace("+00:00", "Z")


def _instrument_matches(candidate: OptionSpec, detail: object) -> dict[str, Any]:
    if type(detail) is not dict:
        raise DiagnosticError("GET_INSTRUMENT_RESULT_NOT_OBJECT")
    normalized = option_spec_from_row(detail)
    if normalized.to_dict() != candidate.to_dict():
        raise DiagnosticError("FROZEN_INSTRUMENT_METADATA_CHANGED")
    return normalized.to_dict()


def _candidate_freeze(
    spec: OptionSpec,
    *,
    index_price: Decimal,
    index_receipt: dict[str, Any],
    server_time_ms: int,
    server_time_utc: str,
    inventory_receipt: dict[str, Any],
    protocol_sha256: str,
) -> dict[str, Any]:
    value = {
        "mission_id": "OV1_ETH_USDC_OPTIONS_INVENTORY_RECOVERY_002",
        "protocol_version": "OV1_ETH_USDC_NEAREST_105PCT_OTM_LONG_CALL_V1",
        "protocol_sha256": protocol_sha256,
        "frozen_at_utc": _utc_now(),
        "selection_rule": "earliest qualifying expiry 24h-7d; lowest call strike >= 1.05 * eth_usdc index; ties instrument_name then instrument_id",
        "selection_server_time_ms": server_time_ms,
        "selection_server_time_utc": server_time_utc,
        "index_price_eth_usdc": str(index_price),
        "index_request_sequence": index_receipt["sequence"],
        "index_requested_at_utc": index_receipt["requested_at_utc"],
        "index_received_at_utc": index_receipt["received_at_utc"],
        "inventory_request_sequence": inventory_receipt["sequence"],
        "inventory_response_sha256": inventory_receipt["response_body_sha256"],
        "instrument": spec.to_dict(),
        "ask_inspection_started": False,
    }
    _write_json_atomic(FREEZE_PATH, value)
    return value


def _risk_json(risk: dict[str, Decimal | str]) -> dict[str, str | Decimal]:
    return {key: value if isinstance(value, Decimal) else value for key, value in risk.items()}


def run_one_shot() -> dict[str, Any]:
    EVIDENCE_DIR.mkdir(parents=True, exist_ok=True)
    if START_PATH.exists() or OBSERVATION_PATH.exists() or FREEZE_PATH.exists():
        raise DiagnosticError("ONE_SHOT_OUTPUT_ALREADY_EXISTS")
    protocol_bytes = PROTOCOL_PATH.read_bytes()
    protocol = json.loads(protocol_bytes.decode("utf-8"))
    if protocol.get("mission_id") != "OV1_ETH_USDC_OPTIONS_INVENTORY_RECOVERY_002":
        raise DiagnosticError("PROTOCOL_MISSION_ID_MISMATCH")
    protocol_sha = hashlib.sha256(protocol_bytes).hexdigest()
    reader_sha = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
    start_record = {
        "mission_id": "OV1_ETH_USDC_OPTIONS_INVENTORY_RECOVERY_002",
        "protocol_sha256": protocol_sha,
        "reader_sha256": reader_sha,
        "started_at_utc": _utc_now(),
        "one_shot_guard": "EXCLUSIVE_CREATE_BEFORE_FIRST_HTTP_GET",
    }
    with START_PATH.open("x", encoding="utf-8") as marker:
        marker.write(json.dumps(start_record, sort_keys=True, indent=2) + "\n")
    acquisition = BoundedAcquisition(protocol_sha, reader_sha)
    acquisition.save()
    transport = httpx.HTTPTransport(retries=0)
    timeout = httpx.Timeout(10.0, connect=5.0, read=10.0, write=5.0, pool=5.0)
    decision = "INSUFFICIENT_INPUTS"
    stop_reason: str | None = None
    try:
        with httpx.Client(
            transport=transport,
            follow_redirects=False,
            trust_env=False,
            timeout=timeout,
            headers={"Accept": "application/json", "Accept-Encoding": "identity"},
        ) as client:
            inventory_envelope = acquisition.get(
                client,
                method="public/get_instruments",
                params={"currency": "USDC", "kind": "option", "expired": "false"},
                inventory=True,
            )
            inventory_result = inventory_envelope["result"]
            options, counts = parse_inventory(inventory_result)
            acquisition.inventory_summary = counts
            acquisition.save()

            index_envelope = acquisition.get(
                client,
                method="public/get_index_price",
                params={"index_name": "eth_usdc"},
            )
            index_result = index_envelope["result"]
            if type(index_result) is not dict or "index_price" not in index_result:
                raise DiagnosticError("INDEX_RESULT_MISSING")
            index_price = _decimal(index_result["index_price"], "INDEX_PRICE", positive=True)
            acquisition.index_price = index_price
            acquisition.save()

            time_envelope = acquisition.get(client, method="public/get_time", params={})
            server_time_ms, server_time_utc = _server_time_result(time_envelope["result"])
            acquisition.selection_server_time_ms = server_time_ms
            acquisition.selection_server_time_utc = server_time_utc
            acquisition.save()
            selected = select_call(options, index_price=index_price, server_time_ms=server_time_ms)
            if selected is None:
                decision = "NO_ELIGIBLE_INSTRUMENT"
                stop_reason = "NO_ACTIVE_OPEN_CALL_IN_24H_TO_7D_WINDOW_AT_OR_ABOVE_105PCT_INDEX"
                acquisition.decision = decision
                acquisition.stop_reason = stop_reason
                acquisition.save()
                return acquisition.observation()

            inventory_receipt = acquisition.receipts[0]
            index_receipt = acquisition.receipts[1]
            _candidate_freeze(
                selected,
                index_price=index_price,
                index_receipt=index_receipt,
                server_time_ms=server_time_ms,
                server_time_utc=server_time_utc,
                inventory_receipt=inventory_receipt,
                protocol_sha256=protocol_sha,
            )
            acquisition.frozen = selected
            acquisition.save()

            detail_envelope = acquisition.get(
                client,
                method="public/get_instrument",
                params={"instrument_name": selected.instrument_name},
            )
            acquisition.detail = _instrument_matches(selected, detail_envelope["result"])
            acquisition.save()

            book_envelope = acquisition.get(
                client,
                method="public/get_order_book",
                params={"instrument_name": selected.instrument_name, "depth": "5"},
            )
            # Reject malformed/stale-internal structures before spending the final GET.
            structural_book = validate_order_book(
                book_envelope["result"], spec=selected, post_book_server_time_ms=None
            )
            # The final permitted request supplies the venue clock for quote age validation.
            final_time_envelope = acquisition.get(client, method="public/get_time", params={})
            final_server_time_ms, final_server_time_utc = _server_time_result(final_time_envelope["result"])
            book = validate_order_book(
                book_envelope["result"], spec=selected, post_book_server_time_ms=final_server_time_ms
            )
            if book["bids"] != structural_book["bids"] or book["asks"] != structural_book["asks"]:
                raise DiagnosticError("ORDER_BOOK_CHANGED_DURING_LOCAL_VALIDATION")
            book["post_book_server_time_utc"] = final_server_time_utc
            acquisition.book = book
            quantity = round_quantity_up(
                selected.min_trade_amount,
                minimum=selected.min_trade_amount,
                increment=selected.min_trade_amount,
            )
            asks = [(Decimal(price), Decimal(amount)) for price, amount in book["asks"]]
            risk = calculate_risk_load(
                spec=selected,
                asks=asks,
                quantity=quantity,
                index_price=index_price,
            )
            acquisition.risk = risk
            decision = str(risk["verdict"])
            stop_reason = None
    except DiagnosticError as exc:
        stop_reason = str(exc)
        decision = "INSUFFICIENT_INPUTS"
    except (OSError, ValueError, httpx.HTTPError) as exc:
        stop_reason = f"LOCAL_OR_HTTP_ERROR:{type(exc).__name__}:{exc}"
        decision = "INSUFFICIENT_INPUTS"
    finally:
        acquisition.decision = decision
        acquisition.stop_reason = stop_reason
        acquisition.save()
    return acquisition.observation()


def main() -> int:
    parser = argparse.ArgumentParser(description="One-shot bounded Deribit ETH_USDC option affordability diagnostic")
    parser.add_argument("--execute", action="store_true", help="perform the explicitly authorized one-shot public GET sequence")
    args = parser.parse_args()
    if not args.execute:
        parser.error("--execute is required; running is limited by the evidence one-shot guard")
    try:
        result = run_one_shot()
    except DiagnosticError as exc:
        print(json.dumps({"decision": "INSUFFICIENT_INPUTS", "stop_reason": str(exc)}))
        return 2
    print(json.dumps({"decision": result["decision"], "request_count": result["request_count"], "stop_reason": result["stop_reason"]}, sort_keys=True))
    return 0 if result["decision"] != "INSUFFICIENT_INPUTS" else 2


if __name__ == "__main__":
    raise SystemExit(main())
