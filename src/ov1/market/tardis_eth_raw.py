"""Bounded offline parser for documented Tardis Deribit HTTP replay lines.

All I/O is injected by the caller. The parser preserves exact source lines and
timestamp text, while absolute-clock, activity, provider interoperability, and
Alpha admission remain unqualified until separately evidenced.
"""

from __future__ import annotations

import gzip
import hashlib
import json
import re
import zlib
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation, localcontext
from typing import BinaryIO, Callable, Iterator

from ov1.execution.eth_usdc_options_paper import (
    EthUsdcFeePolicy,
    standard_fee_policy,
    walk_marketable_depth,
)
from ov1.market.deribit.eth_usdc_options import (
    EthUsdcInstrument,
    EthUsdcPriceLevel,
    TEMPORAL_QUALITY_EVENT_ORDERED,
    TEMPORAL_QUALITY_SINGLE_POINT,
    TEMPORAL_QUALITY_UNKNOWN,
    TEMPORAL_QUALITY_UNQUALIFIED,
)
from ov1.market.deribit.eth_usdc_options_stream import StreamBookState


PROVIDER_FORMAT_VERIFIED = False
STRICT_TEMPORAL_ADMISSION = False
ALPHA_ADMISSION = False
ETH_USDC_INDEX_SYMBOL = "ETH_USDC_INDEX"
ETH_USDC_INDEX_CHANNEL = "deribit_price_index.eth_usdc"
MAX_RECORD_BYTES = 1 * 1024 * 1024
MAX_TOTAL_BYTES = 256 * 1024 * 1024
MAX_COMPRESSED_BYTES = 256 * 1024 * 1024
MAX_RECORDS = 64_000
MAX_LEVELS_PER_SIDE = 4_096
MAX_MATERIALIZED_BOOK_LEVELS = 200_000
MAX_JSON_NUMBER_DIGITS = 64
MAX_ABS_JSON_EXPONENT = 100


class TardisEthRawError(ValueError):
    """Stable fail-closed error raised by the bounded raw replay adapter."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code


@dataclass(frozen=True, slots=True)
class RawReplayCaps:
    max_record_bytes: int = MAX_RECORD_BYTES
    max_total_bytes: int = MAX_TOTAL_BYTES
    max_compressed_bytes: int = MAX_COMPRESSED_BYTES
    max_records: int = MAX_RECORDS
    max_levels_per_side: int = MAX_LEVELS_PER_SIDE
    max_materialized_book_levels: int = MAX_MATERIALIZED_BOOK_LEVELS

    def __post_init__(self) -> None:
        if (
            type(self.max_record_bytes) is not int
            or not 1 <= self.max_record_bytes <= MAX_RECORD_BYTES
            or type(self.max_total_bytes) is not int
            or not 1 <= self.max_total_bytes <= MAX_TOTAL_BYTES
            or type(self.max_compressed_bytes) is not int
            or not 1 <= self.max_compressed_bytes <= MAX_COMPRESSED_BYTES
            or type(self.max_records) is not int
            or not 1 <= self.max_records <= MAX_RECORDS
            or type(self.max_levels_per_side) is not int
            or not 1 <= self.max_levels_per_side <= MAX_LEVELS_PER_SIDE
            or type(self.max_materialized_book_levels) is not int
            or not 1 <= self.max_materialized_book_levels <= MAX_MATERIALIZED_BOOK_LEVELS
        ):
            raise ValueError("raw replay caps must be positive and cannot exceed mission ceilings")


@dataclass(frozen=True, slots=True)
class RawReplayReceipt:
    record_index: int
    dataset_id: str | None
    provider: str
    exchange: str
    symbol: str
    connection_id: str | None
    batch_id: str | None
    batch_index: int | None
    connection_epoch: int
    provider_received_at_utc: datetime
    provider_received_timestamp_text: str
    provider_received_epoch_ns: int
    simulated_replay_available_at_utc: datetime
    simulated_replay_available_epoch_ns: int
    simulated_replay_time_basis: str
    actual_local_ingested_at_utc: datetime
    raw_record_bytes: bytes
    raw_record_sha256: str
    raw_payload_sha256: str
    native_sequence_id: int | None
    previous_sequence_id: int | None
    venue_timestamp_ms: int

    @property
    def raw_payload_bytes(self) -> bytes:
        prefix = self.provider_received_timestamp_text.encode("ascii") + b" "
        payload = self.raw_record_bytes[len(prefix):]
        if payload.endswith(b"\r\n"):
            return payload[:-2]
        if payload.endswith(b"\n"):
            return payload[:-1]
        return payload


@dataclass(frozen=True, slots=True)
class IndexQuote:
    index_name: str
    price_usdc_per_eth: Decimal
    venue_timestamp_ms: int
    connection_id: str | None
    connection_epoch: int
    provider_received_at_utc: datetime
    provider_received_epoch_ns: int
    simulated_replay_available_at_utc: datetime
    simulated_replay_available_epoch_ns: int
    actual_local_ingested_at_utc: datetime
    raw_payload_sha256: str


@dataclass(frozen=True, slots=True)
class ReplayPoint:
    receipt: RawReplayReceipt
    book_state: StreamBookState | None
    index_quote: IndexQuote | None
    connection_epoch: int


@dataclass(frozen=True, slots=True)
class QuoteCostDiagnostic:
    call_instrument: str
    put_instrument: str
    quantity_eth: Decimal
    entry_provider_cutoff_utc: datetime
    entry_replay_cutoff_utc: datetime
    exit_provider_cutoff_utc: datetime
    exit_replay_cutoff_utc: datetime
    entry_premium_debit_usdc: Decimal
    entry_fee_scenario_usdc: Decimal
    entry_ask_crossing_cost_vs_mid_usdc: Decimal
    exit_bid_crossing_cost_vs_mid_usdc: Decimal
    exit_fee_scenario_usdc: Decimal
    displayed_quote_friction_scenario_usdc: Decimal
    shared_risk_ceiling_usdc: Decimal
    entry_debit_plus_fee_usdc: Decimal
    shared_entry_cost_pass: bool
    risk_scope_status: str
    zero_no_trade_baseline_usdc: Decimal
    fee_schedule_id: str
    fee_schedule_version: str
    fee_taker_rate: Decimal
    fee_premium_cap_fraction: Decimal
    fee_delivery_rate: Decimal
    fee_daily_delivery_scope_resolved: bool
    fee_effective_status: str
    contract_units_status: str
    pair_activity_evidence_status: str
    displayed_depth_complete: bool
    continuity_complete: bool
    provider_time_diagnostic_only: bool
    strict_temporal_admission: bool
    alpha_admission: bool
    simulated_fill_state: str


@dataclass(slots=True)
class _BookReducerState:
    instrument: EthUsdcInstrument
    connection_epoch: int = -1
    last_change_id: int | None = None
    last_timestamp_ms: int | None = None
    seen_change_ids: set[int] | None = None
    bids: dict[Decimal, Decimal] | None = None
    asks: dict[Decimal, Decimal] | None = None
    temporal_quality: str = TEMPORAL_QUALITY_UNKNOWN
    temporal_reason: str | None = None
    temporal_trigger_hash: str | None = None

    def reset_connection(self, connection_epoch: int) -> None:
        self.connection_epoch = connection_epoch
        self.last_change_id = None
        self.last_timestamp_ms = None
        self.seen_change_ids = set()
        self.bids = {}
        self.asks = {}
        self.temporal_quality = TEMPORAL_QUALITY_UNKNOWN
        self.temporal_reason = None
        self.temporal_trigger_hash = None


@dataclass(slots=True)
class _IndexReducerState:
    connection_epoch: int = -1
    last_timestamp_ms: int | None = None


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise TardisEthRawError("DUPLICATE_JSON_FIELD", f"duplicate JSON key {key!r}")
        result[key] = value
    return result


def _reject_json_constant(value: str) -> None:
    raise TardisEthRawError("INVALID_JSON_NUMBER", f"non-finite JSON constant {value}")


def _strict_json(payload: bytes) -> object:
    try:
        return json.loads(
            payload.decode("utf-8"),
            parse_float=Decimal,
            parse_int=int,
            parse_constant=_reject_json_constant,
            object_pairs_hook=_unique_object,
        )
    except TardisEthRawError:
        raise
    except (UnicodeDecodeError, json.JSONDecodeError, InvalidOperation, RecursionError) as exc:
        raise TardisEthRawError("MALFORMED_JSON", "record or message is not strict UTF-8 JSON") from exc


_PROVIDER_TIMESTAMP_RE = re.compile(
    r"^(?P<whole>\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})"
    r"(?:\.(?P<fraction>\d{1,9}))?(?P<zone>Z|[+-]\d{2}:\d{2})$"
)


def _epoch_ns(value: datetime) -> int:
    normalized = value.astimezone(UTC)
    delta = normalized - datetime(1970, 1, 1, tzinfo=UTC)
    seconds = delta.days * 86_400 + delta.seconds
    return seconds * 1_000_000_000 + normalized.microsecond * 1_000


def _datetime_from_epoch_ns(value: int) -> datetime:
    seconds, nanos = divmod(value, 1_000_000_000)
    return datetime(1970, 1, 1, tzinfo=UTC) + timedelta(
        seconds=seconds, microseconds=nanos // 1_000
    )


def _timedelta_ns(value: timedelta) -> int:
    return (
        value.days * 86_400_000_000_000
        + value.seconds * 1_000_000_000
        + value.microseconds * 1_000
    )


def _provider_timestamp(value: bytes) -> tuple[str, datetime, int]:
    try:
        text = value.decode("ascii")
    except UnicodeDecodeError as exc:
        raise TardisEthRawError("INVALID_PROVIDER_TIMESTAMP", "timestamp prefix must be ASCII ISO-8601") from exc
    match = _PROVIDER_TIMESTAMP_RE.fullmatch(text)
    if match is None:
        raise TardisEthRawError("INVALID_PROVIDER_TIMESTAMP", "timestamp prefix is not supported ISO-8601 UTC chronology")
    fraction = match.group("fraction") or ""
    zone = match.group("zone")
    normalized_zone = "+00:00" if zone == "Z" else zone
    fractional_microseconds = fraction[:6].ljust(6, "0")
    iso_value = match.group("whole")
    if fraction:
        iso_value += "." + fractional_microseconds
    iso_value += normalized_zone
    try:
        parsed = datetime.fromisoformat(iso_value).astimezone(UTC)
    except ValueError as exc:
        raise TardisEthRawError("INVALID_PROVIDER_TIMESTAMP", "timestamp prefix is malformed") from exc
    delta = parsed - datetime(1970, 1, 1, tzinfo=UTC)
    whole_seconds = delta.days * 86_400 + delta.seconds
    fractional_ns = int(fraction.ljust(9, "0")) if fraction else 0
    timestamp_ns = whole_seconds * 1_000_000_000 + fractional_ns
    if timestamp_ns < 0:
        raise TardisEthRawError("INVALID_PROVIDER_TIMESTAMP", "timestamp prefix predates the supported UTC epoch")
    return text, _datetime_from_epoch_ns(timestamp_ns), timestamp_ns


def _clock_utc(clock: Callable[[], datetime]) -> datetime:
    if not callable(clock):
        raise TardisEthRawError("LOCAL_CLOCK_REQUIRED", "actual local ingestion clock must be injected")
    value = clock()
    if (
        type(value) is not datetime
        or value.tzinfo is None
        or value.utcoffset() != timedelta(0)
    ):
        raise TardisEthRawError("LOCAL_CLOCK_INVALID", "injected local clock must return aware UTC")
    return value.astimezone(UTC)


def _text(value: object, label: str, *, maximum: int = 256) -> str:
    if (
        type(value) is not str
        or not value
        or len(value) > maximum
        or any(ord(character) < 32 for character in value)
    ):
        raise TardisEthRawError("INVALID_PROVENANCE", f"{label} must be a bounded nonempty string")
    return value


def _positive_uint(value: object, label: str) -> int:
    if type(value) is not int or not 0 < value <= (2**64 - 1):
        raise TardisEthRawError("INVALID_SEQUENCE", f"{label} must be a positive uint64")
    return value


def _number(value: object, label: str, *, allow_zero: bool = False) -> Decimal:
    if type(value) is Decimal:
        result = value
    elif type(value) is int:
        result = Decimal(value)
    else:
        raise TardisEthRawError("INVALID_BOOK_NUMBER", f"{label} must be a JSON number")
    parts = result.as_tuple()
    if (
        not result.is_finite()
        or len(parts.digits) > MAX_JSON_NUMBER_DIGITS
        or abs(parts.exponent) > MAX_ABS_JSON_EXPONENT
        or result.adjusted() < -MAX_ABS_JSON_EXPONENT
        or result.adjusted() > MAX_ABS_JSON_EXPONENT
        or (result < 0 if allow_zero else result <= 0)
    ):
        raise TardisEthRawError("INVALID_BOOK_NUMBER", f"{label} is outside the finite numeric domain")
    return result


def _venue_datetime(timestamp_ms: object) -> datetime:
    if type(timestamp_ms) is not int or timestamp_ms < 0:
        raise TardisEthRawError("INVALID_EVENT_TIMESTAMP", "venue timestamp must be integer epoch milliseconds")
    try:
        return datetime(1970, 1, 1, tzinfo=UTC) + timedelta(milliseconds=timestamp_ms)
    except OverflowError as exc:
        raise TardisEthRawError("INVALID_EVENT_TIMESTAMP", "venue timestamp is out of range") from exc


def _validate_instruments(instruments: tuple[EthUsdcInstrument, ...]) -> dict[str, EthUsdcInstrument]:
    if type(instruments) is not tuple or not 1 <= len(instruments) <= 2:
        raise TardisEthRawError("INSTRUMENT_SCOPE_INVALID", "select one option or one matched call/put pair")
    names: set[str] = set()
    for instrument in instruments:
        expected_suffix = "-C" if getattr(instrument, "option_type", None) == "call" else "-P"
        if (
            type(instrument) is not EthUsdcInstrument
            or instrument.base_currency != "ETH"
            or instrument.quote_currency != "USDC"
            or instrument.counter_currency != "USDC"
            or instrument.settlement_currency != "USDC"
            or instrument.price_index != "eth_usdc"
            or instrument.instrument_type != "linear"
            or instrument.kind != "option"
            or instrument.state != "open"
            or instrument.is_active is not True
            or instrument.option_type not in {"call", "put"}
            or type(instrument.instrument_name) is not str
            or not instrument.instrument_name.startswith("ETH_USDC-")
            or not instrument.instrument_name.endswith(expected_suffix)
            or instrument.instrument_name in names
        ):
            raise TardisEthRawError("INSTRUMENT_SCOPE_INVALID", "only distinct active ETH_USDC linear options are accepted")
        names.add(instrument.instrument_name)
    if len(instruments) == 2:
        call = next((item for item in instruments if item.option_type == "call"), None)
        put = next((item for item in instruments if item.option_type == "put"), None)
        if (
            call is None
            or put is None
            or call.strike_usdc_per_eth != put.strike_usdc_per_eth
            or call.expiry_utc != put.expiry_utc
            or call.contract_size_eth_per_contract != put.contract_size_eth_per_contract
            or call.minimum_quantity_eth != put.minimum_quantity_eth
            or call.quantity_increment_eth != put.quantity_increment_eth
        ):
            raise TardisEthRawError("INSTRUMENT_PAIR_MISMATCH", "call and put must share strike, expiry, and ETH units")
    return {item.instrument_name: item for item in instruments}


class _PrefixCountingReader:
    """Read a bounded compressed response while retaining its first two bytes."""

    def __init__(self, stream: BinaryIO, prefix: bytes, maximum_bytes: int) -> None:
        self.stream = stream
        self.prefix = bytearray(prefix)
        self.maximum_bytes = maximum_bytes
        self.bytes_read = len(prefix)
        if self.bytes_read > maximum_bytes:
            raise TardisEthRawError("COMPRESSED_BYTE_LIMIT", "compressed response exceeds its byte ceiling")

    def _count(self, value: bytes) -> bytes:
        if type(value) is not bytes:
            raise TardisEthRawError("BYTE_STREAM_REQUIRED", "injected replay transport must return bytes")
        self.bytes_read += len(value)
        if self.bytes_read > self.maximum_bytes:
            raise TardisEthRawError("COMPRESSED_BYTE_LIMIT", "compressed response exceeds its byte ceiling")
        return value

    def read(self, size: int = -1) -> bytes:
        if size is None or size < 0:
            size = 64 * 1024
        prefix = bytes(self.prefix[:size])
        del self.prefix[:len(prefix)]
        remaining = size - len(prefix)
        if remaining <= 0:
            return prefix
        return prefix + self._count(self.stream.read(remaining))

    def readline(self, size: int = -1) -> bytes:
        if size is None or size < 0:
            size = self.maximum_bytes - self.bytes_read + 1
        prefix = bytes(self.prefix)
        newline = prefix.find(b"\n")
        if newline >= 0:
            result = prefix[:newline + 1]
            del self.prefix[:len(result)]
            return result[:size]
        if len(prefix) >= size:
            result = prefix[:size]
            del self.prefix[:len(result)]
            return result
        self.prefix.clear()
        return prefix + self._count(self.stream.readline(size - len(prefix)))


@dataclass(frozen=True, slots=True)
class _TardisRawLine:
    record_index: int
    connection_epoch: int
    raw_record_bytes: bytes
    payload_bytes: bytes
    provider_timestamp_text: str
    provider_timestamp_utc: datetime
    provider_timestamp_epoch_ns: int


def _iter_tardis_lines(
    stream: BinaryIO,
    *,
    caps: RawReplayCaps,
) -> Iterator[_TardisRawLine | None]:
    if not callable(getattr(stream, "read", None)) or not callable(getattr(stream, "readline", None)):
        raise TardisEthRawError("BYTE_STREAM_REQUIRED", "Tardis replay requires a binary read/readline stream")
    prefix = bytearray()
    while len(prefix) < 2:
        chunk = stream.read(2 - len(prefix))
        if type(chunk) is not bytes:
            raise TardisEthRawError("BYTE_STREAM_REQUIRED", "injected replay transport must return bytes")
        if not chunk:
            break
        prefix.extend(chunk)
    reader = _PrefixCountingReader(stream, bytes(prefix), caps.max_compressed_bytes)
    compressed = bytes(prefix).startswith(b"\x1f\x8b")
    decoded: BinaryIO = gzip.GzipFile(fileobj=reader, mode="rb") if compressed else reader  # type: ignore[assignment]
    total_bytes = 0
    record_index = 0
    connection_epoch = 0
    previous_provider_ns: int | None = None
    try:
        while True:
            raw_line = decoded.readline(caps.max_record_bytes + 2)
            if raw_line == b"":
                return
            if type(raw_line) is not bytes:
                raise TardisEthRawError("BYTE_STREAM_REQUIRED", "decoded Tardis stream must return bytes")
            content = raw_line[:-2] if raw_line.endswith(b"\r\n") else raw_line[:-1] if raw_line.endswith(b"\n") else raw_line
            if len(content) > caps.max_record_bytes:
                raise TardisEthRawError("RECORD_BYTE_LIMIT", "one Tardis record exceeds its decompressed byte ceiling")
            total_bytes += len(raw_line)
            if total_bytes > caps.max_total_bytes:
                raise TardisEthRawError("TOTAL_BYTE_LIMIT", "decompressed Tardis response exceeds its byte ceiling")
            record_index += 1
            if record_index > caps.max_records:
                raise TardisEthRawError("RECORD_COUNT_LIMIT", "Tardis response exceeds its line ceiling")
            if content == b"":
                connection_epoch += 1
                yield None
                continue
            separator = content.find(b" ")
            if separator <= 0 or separator == len(content) - 1:
                raise TardisEthRawError("TIMESTAMP_PREFIX_INVALID", "record must be timestamp, one space, and exchange-native JSON")
            timestamp_text, provider_time, provider_ns = _provider_timestamp(content[:separator])
            payload = content[separator + 1:]
            if previous_provider_ns is not None and provider_ns < previous_provider_ns:
                raise TardisEthRawError("PROVIDER_CHRONOLOGY_REGRESSION", "Tardis localTimestamp regressed in line order")
            previous_provider_ns = provider_ns
            yield _TardisRawLine(
                record_index=record_index,
                connection_epoch=connection_epoch,
                raw_record_bytes=raw_line,
                payload_bytes=payload,
                provider_timestamp_text=timestamp_text,
                provider_timestamp_utc=provider_time,
                provider_timestamp_epoch_ns=provider_ns,
            )
    except TardisEthRawError:
        raise
    except (EOFError, OSError, zlib.error) as exc:
        if compressed:
            raise TardisEthRawError("GZIP_STREAM_INVALID", "gzip response is corrupt or truncated") from exc
        raise TardisEthRawError("BYTE_STREAM_INVALID", "raw Tardis response could not be read") from exc
    finally:
        if compressed:
            decoded.close()


def _snapshot_side(rows: object, side: str, instrument: EthUsdcInstrument, cap: int) -> dict[Decimal, Decimal]:
    if type(rows) is not list or not rows or len(rows) > cap:
        raise TardisEthRawError("SNAPSHOT_DEPTH_INVALID", f"{side} snapshot must be nonempty and within the cap")
    result: dict[Decimal, Decimal] = {}
    prices: list[Decimal] = []
    for row in rows:
        if type(row) is not list or len(row) != 3 or row[0] != "new":
            raise TardisEthRawError("MALFORMED_SNAPSHOT_LEVEL", "snapshot levels must be ['new', price, amount]")
        price = _number(row[1], f"{side} price")
        amount = _number(row[2], f"{side} amount")
        if price in result:
            raise TardisEthRawError("DUPLICATE_SNAPSHOT_PRICE", f"{side} has a duplicate price")
        if not instrument.price_is_on_tick(price):
            raise TardisEthRawError("PRICE_OFF_TICK", f"{side} price violates the instrument tick")
        result[price] = amount
        prices.append(price)
    if prices != sorted(prices, reverse=side == "bids"):
        raise TardisEthRawError("SNAPSHOT_ORDER_INVALID", f"{side} snapshot is not best-to-worst")
    return result


def _apply_actions(
    current: dict[Decimal, Decimal], rows: object, side: str, instrument: EthUsdcInstrument, cap: int
) -> dict[Decimal, Decimal]:
    if type(rows) is not list or len(rows) > cap:
        raise TardisEthRawError("ACTION_COUNT_LIMIT", f"{side} delta exceeds its bounded action count")
    staged = dict(current)
    touched: set[Decimal] = set()
    for row in rows:
        if (
            type(row) is not list
            or len(row) != 3
            or type(row[0]) is not str
            or row[0] not in {"new", "change", "delete"}
        ):
            raise TardisEthRawError("MALFORMED_BOOK_ACTION", "delta action must be [new|change|delete, price, amount]")
        action = row[0]
        price = _number(row[1], f"{side} action price")
        amount = _number(row[2], f"{side} action amount", allow_zero=action == "delete")
        if price in touched:
            raise TardisEthRawError("DUPLICATE_BOOK_ACTION", "one delta cannot touch a price twice")
        touched.add(price)
        if not instrument.price_is_on_tick(price):
            raise TardisEthRawError("PRICE_OFF_TICK", f"{side} delta violates the instrument tick")
        exists = price in staged
        if action == "new":
            if exists:
                raise TardisEthRawError("NEW_LEVEL_EXISTS", "new action requires an absent price")
            staged[price] = amount
        elif action == "change":
            if not exists:
                raise TardisEthRawError("CHANGE_LEVEL_ABSENT", "change action requires an existing price")
            staged[price] = amount
        else:
            if not exists or amount != 0:
                raise TardisEthRawError("DELETE_LEVEL_INVALID", "delete requires an existing price and zero amount")
            del staged[price]
    if len(staged) > cap:
        raise TardisEthRawError("SIDE_LEVEL_LIMIT", f"{side} exceeds the bounded level count")
    return staged


def _levels(book: dict[Decimal, Decimal], *, side: str) -> tuple[EthUsdcPriceLevel, ...]:
    return tuple(
        EthUsdcPriceLevel(price, amount)
        for price, amount in sorted(book.items(), reverse=side == "bids")
    )


class TardisEthRawReplayAdapter:
    """Consume bounded Tardis HTTP lines from an injected byte stream only."""

    def __init__(
        self,
        instruments: tuple[EthUsdcInstrument, ...],
        *,
        caps: RawReplayCaps | None = None,
    ) -> None:
        self.instruments = _validate_instruments(instruments)
        self.caps = caps or RawReplayCaps()
        self._books = {name: _BookReducerState(item) for name, item in self.instruments.items()}
        self._index = _IndexReducerState()
        self._previous_local_time: datetime | None = None
        self._materialized_book_levels = 0
        self._read_started = False
        self._failure_code: str | None = None

    def read(
        self,
        stream: BinaryIO,
        *,
        local_clock: Callable[[], datetime],
    ) -> Iterator[ReplayPoint]:
        if self._failure_code is not None:
            raise TardisEthRawError("FAILED_STREAM_TERMINAL", "a rejected stream cannot be resumed")
        if self._read_started:
            raise TardisEthRawError("ADAPTER_ALREADY_USED", "one adapter instance consumes one byte stream exactly once")
        self._read_started = True
        try:
            for line in _iter_tardis_lines(stream, caps=self.caps):
                if line is None:
                    continue
                payload = line.payload_bytes
                channel, body = self._message(payload)
                if channel == ETH_USDC_INDEX_CHANNEL:
                    if body.get("index_name") != "eth_usdc":
                        raise TardisEthRawError("INDEX_IDENTITY_INVALID", "only the exact ETH_USDC index notification is accepted")
                    symbol = ETH_USDC_INDEX_SYMBOL
                else:
                    symbol = body.get("instrument_name")
                    if (
                        type(symbol) is not str
                        or symbol not in self.instruments
                        or channel != f"book.{symbol}.raw"
                    ):
                        raise TardisEthRawError("INSTRUMENT_SCOPE_INVALID", "channel and payload must match one exact selected ETH_USDC option raw book")
                self._sync_connection_epoch(line.connection_epoch)
                timestamp_ms = body.get("timestamp")
                _venue_datetime(timestamp_ms)
                sequence_id = body.get("change_id")
                previous_sequence_id = body.get("prev_change_id")
                if sequence_id is not None:
                    sequence_id = _positive_uint(sequence_id, "change_id")
                if previous_sequence_id is not None:
                    previous_sequence_id = _positive_uint(previous_sequence_id, "prev_change_id")
                local_time = _clock_utc(local_clock)
                if self._previous_local_time is not None and local_time < self._previous_local_time:
                    raise TardisEthRawError("LOCAL_INGESTION_CLOCK_REGRESSION", "actual local ingestion clock regressed")
                self._previous_local_time = local_time
                receipt = RawReplayReceipt(
                    record_index=line.record_index,
                    dataset_id=None,
                    provider="TARDIS",
                    exchange="deribit",
                    symbol=symbol,
                    connection_id=None,
                    batch_id=None,
                    batch_index=None,
                    connection_epoch=line.connection_epoch,
                    provider_received_at_utc=line.provider_timestamp_utc,
                    provider_received_timestamp_text=line.provider_timestamp_text,
                    provider_received_epoch_ns=line.provider_timestamp_epoch_ns,
                    simulated_replay_available_at_utc=line.provider_timestamp_utc,
                    simulated_replay_available_epoch_ns=line.provider_timestamp_epoch_ns,
                    simulated_replay_time_basis="TARDIS_LOCAL_TIMESTAMP_ORDER_ONLY",
                    actual_local_ingested_at_utc=local_time,
                    raw_record_bytes=line.raw_record_bytes,
                    raw_record_sha256=hashlib.sha256(line.raw_record_bytes).hexdigest(),
                    raw_payload_sha256=hashlib.sha256(payload).hexdigest(),
                    native_sequence_id=sequence_id,
                    previous_sequence_id=previous_sequence_id,
                    venue_timestamp_ms=timestamp_ms,
                )
                if receipt.symbol == ETH_USDC_INDEX_SYMBOL:
                    point = self._reduce_index(receipt, payload)
                else:
                    point = self._reduce_book(receipt, payload)
                    if point.book_state is not None:
                        self._materialized_book_levels += len(point.book_state.bids) + len(point.book_state.asks)
                        if self._materialized_book_levels > self.caps.max_materialized_book_levels:
                            raise TardisEthRawError(
                                "MATERIALIZED_BOOK_LEVEL_LIMIT",
                                "retained replay book levels exceed the bounded memory ceiling",
                            )
                yield point
        except TardisEthRawError as exc:
            self._failure_code = exc.code
            raise

    def _sync_connection_epoch(self, epoch: int) -> None:
        for state in self._books.values():
            if state.connection_epoch != epoch:
                state.reset_connection(epoch)
        if self._index.connection_epoch != epoch:
            self._index.connection_epoch = epoch
            self._index.last_timestamp_ms = None

    def _message(self, payload: bytes) -> tuple[str, dict[str, object]]:
        message = _strict_json(payload)
        if (
            type(message) is not dict
            or set(message) != {"jsonrpc", "method", "params"}
            or message.get("jsonrpc") != "2.0"
            or message.get("method") != "subscription"
            or type(message.get("params")) is not dict
        ):
            raise TardisEthRawError("RAW_MESSAGE_SHAPE_INVALID", "expected one Deribit subscription notification")
        params = message["params"]
        channel = params.get("channel")
        body = params.get("data")
        if type(channel) is not str or type(body) is not dict:
            raise TardisEthRawError("RAW_MESSAGE_SHAPE_INVALID", "subscription message requires channel and data")
        return channel, body

    def _reduce_book(self, receipt: RawReplayReceipt, payload: bytes) -> ReplayPoint:
        instrument = self.instruments[receipt.symbol]
        channel, body = self._message(payload)
        expected_channel = f"book.{instrument.instrument_name}.raw"
        if channel != expected_channel or body.get("instrument_name") != instrument.instrument_name:
            raise TardisEthRawError("INSTRUMENT_SCOPE_INVALID", "channel and payload must match the exact ETH_USDC option")
        state = self._books[instrument.instrument_name]
        if state.connection_epoch != receipt.connection_epoch:
            state.reset_connection(receipt.connection_epoch)
        message_type = body.get("type")
        if state.last_change_id is None:
            if message_type != "snapshot":
                raise TardisEthRawError("INITIAL_SNAPSHOT_REQUIRED", "every connection epoch must begin with a full snapshot")
        elif message_type != "change":
            raise TardisEthRawError("UNEXPECTED_SNAPSHOT_OR_TYPE", "only linked deltas may follow the initial snapshot")
        change_id = _positive_uint(body.get("change_id"), "change_id")
        previous_id = body.get("prev_change_id")
        timestamp_ms = body.get("timestamp")
        _venue_datetime(timestamp_ms)
        next_quality = state.temporal_quality
        next_reason = state.temporal_reason
        next_trigger_hash = state.temporal_trigger_hash
        next_seen_ids = set(state.seen_change_ids or ())
        if state.last_change_id is None:
            if "prev_change_id" in body:
                raise TardisEthRawError("SNAPSHOT_HAS_PREDECESSOR", "initial snapshot must not declare a predecessor")
            bids = _snapshot_side(body.get("bids"), "bids", instrument, self.caps.max_levels_per_side)
            asks = _snapshot_side(body.get("asks"), "asks", instrument, self.caps.max_levels_per_side)
            next_seen_ids = {change_id}
            next_quality = TEMPORAL_QUALITY_SINGLE_POINT
            next_reason = None
            next_trigger_hash = None
        else:
            previous_id = _positive_uint(previous_id, "prev_change_id")
            if change_id in (state.seen_change_ids or set()):
                raise TardisEthRawError("DUPLICATE_NATIVE_SEQUENCE", "native change_id was already accepted in this connection")
            if previous_id != state.last_change_id:
                raise TardisEthRawError("SEQUENCE_GAP", "prev_change_id does not equal the last accepted change_id")
            if change_id <= previous_id:
                raise TardisEthRawError("NONINCREASING_CHANGE_ID", "change_id must increase after its predecessor")
            bids = _apply_actions(state.bids or {}, body.get("bids"), "bids", instrument, self.caps.max_levels_per_side)
            asks = _apply_actions(state.asks or {}, body.get("asks"), "asks", instrument, self.caps.max_levels_per_side)
            if not body.get("bids") and not body.get("asks"):
                raise TardisEthRawError("EMPTY_BOOK_CHANGE", "delta must contain at least one book action")
            if state.last_timestamp_ms is not None and timestamp_ms < state.last_timestamp_ms:
                next_quality = TEMPORAL_QUALITY_UNQUALIFIED
                next_reason = "EVENT_TIMESTAMP_REGRESSION"
                next_trigger_hash = receipt.raw_payload_sha256
            elif next_quality == TEMPORAL_QUALITY_SINGLE_POINT:
                next_quality = TEMPORAL_QUALITY_EVENT_ORDERED
            next_seen_ids.add(change_id)
        if not bids or not asks:
            raise TardisEthRawError("TWO_SIDED_BOOK_REQUIRED", "a quote-cost diagnostic needs positive bid and ask depth")
        if len(bids) + len(asks) > self.caps.max_levels_per_side * 2:
            raise TardisEthRawError("TOTAL_LEVEL_LIMIT", "book exceeds the combined level ceiling")
        if max(bids) >= min(asks):
            raise TardisEthRawError("CROSSED_BOOK", "best bid must remain below best ask")
        state.bids = bids
        state.asks = asks
        state.seen_change_ids = next_seen_ids
        state.temporal_quality = next_quality
        state.temporal_reason = next_reason
        state.temporal_trigger_hash = next_trigger_hash
        state.last_change_id = change_id
        state.last_timestamp_ms = timestamp_ms
        state_hash = receipt.raw_payload_sha256
        book_state = StreamBookState(
            instrument_name=instrument.instrument_name,
            timestamp_ms=timestamp_ms,
            change_id=change_id,
            bids=_levels(bids, side="bids"),
            asks=_levels(asks, side="asks"),
            temporal_quality=next_quality,
            temporal_quality_reason_code=next_reason,
            source_payload_sha256=state_hash,
            temporal_quality_trigger_payload_sha256=next_trigger_hash,
        )
        return ReplayPoint(receipt, book_state, None, state.connection_epoch)

    def _reduce_index(self, receipt: RawReplayReceipt, payload: bytes) -> ReplayPoint:
        channel, body = self._message(payload)
        if (
            channel != ETH_USDC_INDEX_CHANNEL
            or set(body) != {"index_name", "timestamp", "price"}
            or body.get("index_name") != "eth_usdc"
        ):
            raise TardisEthRawError("INDEX_IDENTITY_INVALID", "only the exact ETH_USDC index notification is accepted")
        price = _number(body.get("price"), "index price")
        timestamp_ms = body.get("timestamp")
        venue_time = _venue_datetime(timestamp_ms)
        if receipt.venue_timestamp_ms != timestamp_ms:
            raise TardisEthRawError("VENUE_TIMESTAMP_MISMATCH", "index envelope and payload timestamps disagree")
        if self._index.connection_epoch != receipt.connection_epoch:
            self._index.connection_epoch = receipt.connection_epoch
            self._index.last_timestamp_ms = None
        if self._index.last_timestamp_ms is not None and timestamp_ms < self._index.last_timestamp_ms:
            raise TardisEthRawError("INDEX_TIMESTAMP_REGRESSION", "ETH_USDC index event timestamp regressed")
        self._index.last_timestamp_ms = timestamp_ms
        quote = IndexQuote(
            index_name="eth_usdc",
            price_usdc_per_eth=price,
            venue_timestamp_ms=timestamp_ms,
            connection_id=receipt.connection_id,
            connection_epoch=self._index.connection_epoch,
            provider_received_at_utc=receipt.provider_received_at_utc,
            provider_received_epoch_ns=receipt.provider_received_epoch_ns,
            simulated_replay_available_at_utc=receipt.simulated_replay_available_at_utc,
            simulated_replay_available_epoch_ns=receipt.simulated_replay_available_epoch_ns,
            actual_local_ingested_at_utc=receipt.actual_local_ingested_at_utc,
            raw_payload_sha256=receipt.raw_payload_sha256,
        )
        if venue_time.tzinfo is None:
            raise TardisEthRawError("INVALID_EVENT_TIMESTAMP", "index venue timestamp is not UTC")
        return ReplayPoint(receipt, None, quote, self._index.connection_epoch)


def _utc_cutoff(value: datetime, label: str) -> datetime:
    if type(value) is not datetime or value.tzinfo is None or value.utcoffset() != timedelta(0):
        raise TardisEthRawError("CUTOFF_INVALID", f"{label} must be aware UTC")
    return value.astimezone(UTC)


def _latest_book(
    points: tuple[ReplayPoint, ...],
    instrument_name: str,
    provider_cutoff: datetime,
    replay_cutoff: datetime,
    max_age: timedelta,
) -> ReplayPoint:
    candidates = [
        point
        for point in points
        if point.book_state is not None
        and point.book_state.instrument_name == instrument_name
        and point.receipt.provider_received_epoch_ns <= _epoch_ns(provider_cutoff)
        and point.receipt.simulated_replay_available_epoch_ns <= _epoch_ns(replay_cutoff)
    ]
    if not candidates:
        raise TardisEthRawError("QUOTE_CUTOFF_MISSING", f"no {instrument_name} state existed by both cutoffs")
    selected = max(
        candidates,
        key=lambda point: (
            point.receipt.provider_received_epoch_ns,
            point.receipt.simulated_replay_available_epoch_ns,
            point.receipt.record_index,
        ),
    )
    if (
        _epoch_ns(provider_cutoff) - selected.receipt.provider_received_epoch_ns > _timedelta_ns(max_age)
        or _epoch_ns(replay_cutoff) - selected.receipt.simulated_replay_available_epoch_ns > _timedelta_ns(max_age)
    ):
        raise TardisEthRawError("QUOTE_STALE", f"{instrument_name} state is stale in provider or replay time")
    return selected


def _latest_index(
    points: tuple[ReplayPoint, ...],
    provider_cutoff: datetime,
    replay_cutoff: datetime,
    max_age: timedelta,
) -> IndexQuote:
    candidates = [
        point.index_quote
        for point in points
        if point.index_quote is not None
        and point.index_quote.provider_received_epoch_ns <= _epoch_ns(provider_cutoff)
        and point.index_quote.simulated_replay_available_epoch_ns <= _epoch_ns(replay_cutoff)
    ]
    if not candidates:
        raise TardisEthRawError("INDEX_CUTOFF_MISSING", "no ETH_USDC index quote existed by both cutoffs")
    selected = max(
        candidates,
        key=lambda quote: (quote.provider_received_epoch_ns, quote.simulated_replay_available_epoch_ns),
    )
    if (
        _epoch_ns(provider_cutoff) - selected.provider_received_epoch_ns > _timedelta_ns(max_age)
        or _epoch_ns(replay_cutoff) - selected.simulated_replay_available_epoch_ns > _timedelta_ns(max_age)
    ):
        raise TardisEthRawError("INDEX_STALE", "ETH_USDC index quote is stale in provider or replay time")
    return selected


def _pair_time_skew(
    left: ReplayPoint,
    right: ReplayPoint,
    max_skew: timedelta,
) -> None:
    if (
        abs(left.receipt.provider_received_epoch_ns - right.receipt.provider_received_epoch_ns) > _timedelta_ns(max_skew)
        or abs(left.receipt.simulated_replay_available_epoch_ns - right.receipt.simulated_replay_available_epoch_ns) > _timedelta_ns(max_skew)
        or abs(left.receipt.venue_timestamp_ms - right.receipt.venue_timestamp_ms) * 1_000_000 > _timedelta_ns(max_skew)
    ):
        raise TardisEthRawError("PAIR_TIME_SKEW", "call/put quote times exceed the bounded pair skew")


def _index_time_skew(
    book: ReplayPoint,
    index: IndexQuote,
    max_skew: timedelta,
) -> None:
    if (
        abs(book.receipt.provider_received_epoch_ns - index.provider_received_epoch_ns) > _timedelta_ns(max_skew)
        or abs(book.receipt.simulated_replay_available_epoch_ns - index.simulated_replay_available_epoch_ns) > _timedelta_ns(max_skew)
        or abs(book.receipt.venue_timestamp_ms - index.venue_timestamp_ms) * 1_000_000 > _timedelta_ns(max_skew)
    ):
        raise TardisEthRawError("INDEX_TIME_SKEW", "index and paired option quote exceed the bounded time skew")


def _fees_for_depth(
    levels: tuple[EthUsdcPriceLevel, ...],
    quantity_eth: Decimal,
    policy: EthUsdcFeePolicy,
    index_price: Decimal,
    contract_size: Decimal,
) -> Decimal:
    remaining = quantity_eth
    total = Decimal(0)
    with localcontext() as context:
        context.prec = 80
        for level in levels:
            amount = min(remaining, level.amount_eth)
            if amount <= 0:
                continue
            total += policy.fee(
                index_price=index_price,
                quantity_contracts=amount / contract_size,
                contract_size_eth_per_contract=contract_size,
                option_premium_usdc_per_eth=level.price_usdc_per_eth,
            )
            remaining -= amount
            if remaining == 0:
                return total
    raise TardisEthRawError("INSUFFICIENT_DISPLAYED_DEPTH", "fee walk did not cover requested ETH quantity")


def compute_quote_cost_diagnostic(
    points: tuple[ReplayPoint, ...],
    call: EthUsdcInstrument,
    put: EthUsdcInstrument,
    *,
    quantity_eth: Decimal,
    entry_provider_cutoff_utc: datetime,
    entry_replay_cutoff_utc: datetime,
    exit_provider_cutoff_utc: datetime,
    exit_replay_cutoff_utc: datetime,
    shared_risk_ceiling_usdc: Decimal = Decimal("5"),
    hypothetical_nav_usdc: Decimal = Decimal("100"),
    max_event_age: timedelta = timedelta(seconds=2),
    max_pair_skew: timedelta = timedelta(seconds=2),
) -> QuoteCostDiagnostic:
    """Return displayed-depth quote friction; never simulates a fill or Alpha."""
    if type(points) is not tuple or not points:
        raise TardisEthRawError("REPLAY_POINTS_REQUIRED", "diagnostic requires a bounded tuple of replay points")
    selected_instruments = _validate_instruments((call, put))
    if set(selected_instruments) != {call.instrument_name, put.instrument_name}:
        raise TardisEthRawError("INSTRUMENT_PAIR_MISMATCH", "diagnostic pair is invalid")
    if call.option_type != "call" or put.option_type != "put":
        raise TardisEthRawError("INSTRUMENT_PAIR_MISMATCH", "diagnostic requires one call and one put")
    if (
        type(quantity_eth) is not Decimal
        or not quantity_eth.is_finite()
        or quantity_eth <= 0
        or quantity_eth < max(call.minimum_quantity_eth, put.minimum_quantity_eth)
        or quantity_eth % call.quantity_increment_eth != 0
        or quantity_eth % put.quantity_increment_eth != 0
        or call.contract_size_eth_per_contract != Decimal("1")
        or put.contract_size_eth_per_contract != Decimal("1")
    ):
        raise TardisEthRawError("CONTRACT_UNIT_ASSUMPTION_INVALID", "quantity must fit both ETH increments and the scenario 1 ETH unit")
    if (
        type(shared_risk_ceiling_usdc) is not Decimal
        or not shared_risk_ceiling_usdc.is_finite()
        or shared_risk_ceiling_usdc <= 0
        or type(hypothetical_nav_usdc) is not Decimal
        or not hypothetical_nav_usdc.is_finite()
        or hypothetical_nav_usdc <= 0
        or shared_risk_ceiling_usdc > hypothetical_nav_usdc
    ):
        raise TardisEthRawError("RISK_LIMIT_INVALID", "shared risk ceiling and hypothetical NAV are inconsistent")
    entry_provider = _utc_cutoff(entry_provider_cutoff_utc, "entry provider cutoff")
    entry_replay = _utc_cutoff(entry_replay_cutoff_utc, "entry replay cutoff")
    exit_provider = _utc_cutoff(exit_provider_cutoff_utc, "exit provider cutoff")
    exit_replay = _utc_cutoff(exit_replay_cutoff_utc, "exit replay cutoff")
    if exit_provider <= entry_provider or exit_replay <= entry_replay:
        raise TardisEthRawError("CUTOFF_ORDER_INVALID", "exit cutoffs must follow entry cutoffs in both time domains")
    if (
        type(max_event_age) is not timedelta
        or type(max_pair_skew) is not timedelta
        or max_event_age <= timedelta(0)
        or max_pair_skew < timedelta(0)
    ):
        raise TardisEthRawError("TIME_LIMIT_INVALID", "event age and pair skew bounds must be nonnegative")

    entry_call = _latest_book(points, call.instrument_name, entry_provider, entry_replay, max_event_age)
    entry_put = _latest_book(points, put.instrument_name, entry_provider, entry_replay, max_event_age)
    exit_call = _latest_book(points, call.instrument_name, exit_provider, exit_replay, max_event_age)
    exit_put = _latest_book(points, put.instrument_name, exit_provider, exit_replay, max_event_age)
    entry_index = _latest_index(points, entry_provider, entry_replay, max_event_age)
    exit_index = _latest_index(points, exit_provider, exit_replay, max_event_age)
    _pair_time_skew(entry_call, entry_put, max_pair_skew)
    _pair_time_skew(exit_call, exit_put, max_pair_skew)
    for point in (entry_call, entry_put, exit_call, exit_put):
        if point.book_state is None or point.book_state.temporal_quality not in {
            TEMPORAL_QUALITY_SINGLE_POINT,
            TEMPORAL_QUALITY_EVENT_ORDERED,
        }:
            raise TardisEthRawError("TEMPORAL_QUALITY_UNQUALIFIED", "event-time regression blocks the quote diagnostic")
    _index_time_skew(entry_call, entry_index, max_pair_skew)
    _index_time_skew(entry_put, entry_index, max_pair_skew)
    _index_time_skew(exit_call, exit_index, max_pair_skew)
    _index_time_skew(exit_put, exit_index, max_pair_skew)
    if (
        entry_call.connection_epoch != exit_call.connection_epoch
        or entry_put.connection_epoch != exit_put.connection_epoch
    ):
        raise TardisEthRawError("CONTINUITY_GAP", "a reconnect between entry and exit prevents a continuous quote diagnostic")
    books = (entry_call.book_state, entry_put.book_state, exit_call.book_state, exit_put.book_state)
    if any(book is None for book in books):
        raise TardisEthRawError("BOOK_STATE_MISSING", "paired option state is incomplete")
    call_policy = standard_fee_policy(call)
    put_policy = standard_fee_policy(put)
    entry_debit = Decimal(0)
    entry_fees = Decimal(0)
    entry_crossing = Decimal(0)
    exit_crossing = Decimal(0)
    exit_fees = Decimal(0)
    for instrument, entry_point, exit_point, policy in (
        (call, entry_call, exit_call, call_policy),
        (put, entry_put, exit_put, put_policy),
    ):
        entry_book = entry_point.book_state
        exit_book = exit_point.book_state
        if entry_book is None or exit_book is None:
            raise TardisEthRawError("BOOK_STATE_MISSING", "paired option state is incomplete")
        entry_walk = walk_marketable_depth(entry_book.asks, quantity_eth, side="BUY", allow_partial=False)
        exit_walk = walk_marketable_depth(exit_book.bids, quantity_eth, side="SELL", allow_partial=False)
        entry_mid = (entry_book.bids[0].price_usdc_per_eth + entry_book.asks[0].price_usdc_per_eth) / Decimal(2)
        exit_mid = (exit_book.bids[0].price_usdc_per_eth + exit_book.asks[0].price_usdc_per_eth) / Decimal(2)
        entry_debit += entry_walk.notional_usdc
        entry_crossing += entry_walk.notional_usdc - entry_mid * quantity_eth
        exit_crossing += exit_mid * quantity_eth - exit_walk.notional_usdc
        entry_fees += _fees_for_depth(
            entry_book.asks,
            quantity_eth,
            policy,
            entry_index.price_usdc_per_eth,
            instrument.contract_size_eth_per_contract,
        )
        exit_fees += _fees_for_depth(
            exit_book.bids,
            quantity_eth,
            policy,
            exit_index.price_usdc_per_eth,
            instrument.contract_size_eth_per_contract,
        )
    risk_debit = entry_debit + entry_fees
    entry_cost_pass = risk_debit <= shared_risk_ceiling_usdc
    if not entry_cost_pass:
        raise TardisEthRawError("SHARED_ENTRY_COST_LIMIT_EXCEEDED", "paired entry debit plus scenario fees exceeds the shared 5 USDC ceiling")
    fee_id = call_policy.schedule_id
    fee_version = call_policy.schedule_version
    if (
        fee_id != put_policy.schedule_id
        or fee_version != put_policy.schedule_version
        or call_policy.effective_fee_status != put_policy.effective_fee_status
    ):
        raise TardisEthRawError("FEE_POLICY_MISMATCH", "call/put standard fee scenario metadata differ")
    fee_status = call_policy.effective_fee_status
    return QuoteCostDiagnostic(
        call_instrument=call.instrument_name,
        put_instrument=put.instrument_name,
        quantity_eth=quantity_eth,
        entry_provider_cutoff_utc=entry_provider,
        entry_replay_cutoff_utc=entry_replay,
        exit_provider_cutoff_utc=exit_provider,
        exit_replay_cutoff_utc=exit_replay,
        entry_premium_debit_usdc=entry_debit,
        entry_fee_scenario_usdc=entry_fees,
        entry_ask_crossing_cost_vs_mid_usdc=entry_crossing,
        exit_bid_crossing_cost_vs_mid_usdc=exit_crossing,
        exit_fee_scenario_usdc=exit_fees,
        displayed_quote_friction_scenario_usdc=(entry_crossing + exit_crossing + entry_fees + exit_fees),
        shared_risk_ceiling_usdc=shared_risk_ceiling_usdc,
        entry_debit_plus_fee_usdc=risk_debit,
        shared_entry_cost_pass=entry_cost_pass,
        risk_scope_status="ENTRY_DEBIT_PLUS_STANDARD_TAKER_SCENARIO;EFFECTIVE_ACCOUNT_FEES_UNKNOWN",
        zero_no_trade_baseline_usdc=Decimal(0),
        fee_schedule_id=fee_id,
        fee_schedule_version=fee_version,
        fee_taker_rate=call_policy.taker_rate,
        fee_premium_cap_fraction=call_policy.option_premium_cap_fraction,
        fee_delivery_rate=call_policy.delivery_rate,
        fee_daily_delivery_scope_resolved=call_policy.daily_delivery_scope_resolved,
        fee_effective_status=fee_status,
        contract_units_status="SYNTHETIC_MODEL_1_ETH_PER_CONTRACT",
        pair_activity_evidence_status="BLOCKED_NO_TIMESTAMPED_SELECTION_ACTIVITY_EVIDENCE",
        displayed_depth_complete=True,
        continuity_complete=True,
        provider_time_diagnostic_only=True,
        strict_temporal_admission=STRICT_TEMPORAL_ADMISSION,
        alpha_admission=ALPHA_ADMISSION,
        simulated_fill_state="NO_FILL_QUOTE_ONLY",
    )
