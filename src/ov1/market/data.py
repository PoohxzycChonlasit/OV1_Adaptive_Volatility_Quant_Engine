from __future__ import annotations

import hashlib
import json
import re
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Annotated, Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    PrivateAttr,
    field_validator,
    model_validator,
)

RAW_SCHEMA_VERSION: Literal["ov1.raw_capture.v1"] = "ov1.raw_capture.v1"
NORMALIZED_SCHEMA_VERSION: Literal["ov1.normalized_market.v1"] = "ov1.normalized_market.v1"
NORMALIZED_SCHEMA_VERSION_V2: Literal["ov1.normalized_market.v2"] = "ov1.normalized_market.v2"
NORMALIZER_VERSION: Literal["ov1.deribit_btc_usdc_normalizer.v1"] = (
    "ov1.deribit_btc_usdc_normalizer.v1"
)
NORMALIZER_VERSION_V2: Literal["ov1.deribit_btc_usdc_normalizer.v2"] = (
    "ov1.deribit_btc_usdc_normalizer.v2"
)
MANIFEST_SCHEMA_VERSION: Literal["ov1.capture_manifest.v1"] = "ov1.capture_manifest.v1"
MANIFEST_SCHEMA_VERSION_V2: Literal["ov1.capture_manifest.v2"] = "ov1.capture_manifest.v2"
OPTION_PRODUCT_SCOPE: Literal["BTC_LINEAR_USDC_OPTIONS"] = "BTC_LINEAR_USDC_OPTIONS"
DERIVATIVE_PRODUCT_SCOPE: Literal["BTC_LINEAR_USDC_DERIVATIVES"] = "BTC_LINEAR_USDC_DERIVATIVES"
ETH_OPTION_PRODUCT_SCOPE: Literal["ETH_LINEAR_USDC_OPTIONS"] = "ETH_LINEAR_USDC_OPTIONS"
ETH_RAW_PIPELINE_VERSION: Literal["ov1.deribit_eth_usdc_options_raw.v1"] = (
    "ov1.deribit_eth_usdc_options_raw.v1"
)
CAUSAL_ORDERING_CONTRACT_VERSION = "ov1.raw_record_sequence_causal_position.v1"
MAX_BOOK_LEVELS_PER_SIDE = 10
SHA256_PATTERN = r"^[0-9a-f]{64}$"
_OPTION_INSTRUMENT = re.compile(r"^BTC_USDC-[0-9]{1,2}[A-Z]{3}[0-9]{2}-[0-9]+(?:\.[0-9]+)?-[CP]$")
_FUTURE_INSTRUMENT = re.compile(r"^BTC_USDC-[0-9]{1,2}[A-Z]{3}[0-9]{2}$")
_ETH_OPTION_INSTRUMENT = re.compile(r"^ETH_USDC-[0-9]{1,2}[A-Z]{3}[0-9]{2}-[0-9]+(?:\.[0-9]+)?-[CP]$")
_ETH_FUTURE_INSTRUMENT = re.compile(r"^ETH_USDC-[0-9]{1,2}[A-Z]{3}[0-9]{2}$")
PUBLIC_DERIBIT_METHOD_ALLOWLIST = frozenset(
    {
        "public/get_instruments",
        "public/get_index_price",
        "public/get_instrument",
        "public/ticker",
        "public/subscribe",
        "public/test",
    }
)


def is_allowlisted_public_channel(channel: str) -> bool:
    if channel in {
        "deribit_price_index.btc_usdc",
        "deribit_price_index.eth_usdc",
        "platform_state",
    }:
        return True
    if "private" in channel.lower() or ".raw" in channel.lower():
        return False
    if channel in {"instrument.state.option.USDC", "instrument.state.future.USDC"}:
        return True
    eth_book_match = re.fullmatch(r"book\.(.+)\.100ms", channel)
    if eth_book_match is not None:
        return is_eth_usdc_instrument_id(eth_book_match.group(1))
    book_match = re.fullmatch(r"book\.(.+)\.none\.10\.100ms", channel)
    if book_match is not None:
        return book_match.group(1).startswith("BTC_USDC-") and is_allowlisted_instrument_id(
            book_match.group(1)
        )
    for prefix in ("ticker", "trades"):
        match = re.fullmatch(rf"{prefix}\.(.+)\.100ms", channel)
        if match is not None:
            return is_allowlisted_instrument_id(match.group(1))
    return channel == "perpetual.BTC_USDC-PERPETUAL.100ms"


def is_allowlisted_instrument_id(instrument_id: str) -> bool:
    return instrument_id == "BTC_USDC-PERPETUAL" or (
        _OPTION_INSTRUMENT.fullmatch(instrument_id) is not None
        or _FUTURE_INSTRUMENT.fullmatch(instrument_id) is not None
        or is_eth_usdc_instrument_id(instrument_id)
    )


def is_allowlisted_option_id(instrument_id: str) -> bool:
    return _OPTION_INSTRUMENT.fullmatch(instrument_id) is not None


def is_allowlisted_future_id(instrument_id: str) -> bool:
    return _FUTURE_INSTRUMENT.fullmatch(instrument_id) is not None


def is_allowlisted_eth_option_id(instrument_id: str) -> bool:
    return _ETH_OPTION_INSTRUMENT.fullmatch(instrument_id) is not None


def is_allowlisted_eth_future_id(instrument_id: str) -> bool:
    return _ETH_FUTURE_INSTRUMENT.fullmatch(instrument_id) is not None


def is_eth_usdc_instrument_id(instrument_id: str) -> bool:
    return is_allowlisted_eth_option_id(instrument_id) or is_allowlisted_eth_future_id(
        instrument_id
    )


def channel_matches_product_scope(channel: str, product_scope: str) -> bool:
    """Keep BTC and ETH public records inside explicitly labeled product scopes."""
    if product_scope == ETH_OPTION_PRODUCT_SCOPE:
        if channel == "deribit_price_index.eth_usdc":
            return True
        parts = channel.split(".")
        return (
            len(parts) == 3
            and parts[0] in {"book", "ticker"}
            and parts[2] == "100ms"
            and is_eth_usdc_instrument_id(parts[1])
        )
    if product_scope == DERIVATIVE_PRODUCT_SCOPE:
        return not channel.startswith(("book.ETH_USDC-", "ticker.ETH_USDC-", "trades.ETH_USDC-")) and channel != "deribit_price_index.eth_usdc"
    if product_scope == OPTION_PRODUCT_SCOPE:
        return not channel.startswith(("book.ETH_USDC-", "ticker.ETH_USDC-", "trades.ETH_USDC-")) and channel != "deribit_price_index.eth_usdc"
    return False


def validate_capture_request_params(
    method: str,
    params: object,
    source_channels: tuple[str, ...],
    *,
    product_scope: str | None = None,
) -> None:
    if method not in PUBLIC_DERIBIT_METHOD_ALLOWLIST or not isinstance(params, dict):
        raise ValueError("request is outside the public Deribit capture allowlist")
    effective_scope = product_scope or OPTION_PRODUCT_SCOPE
    expected_params_by_method: dict[str, dict[str, object]] = {
        "public/get_index_price": {
            "index_name": "eth_usdc"
            if effective_scope == ETH_OPTION_PRODUCT_SCOPE
            else "btc_usdc"
        },
        "public/test": {},
    }
    if method == "public/ticker":
        instrument_id = params.get("instrument_name")
        if (
            effective_scope != ETH_OPTION_PRODUCT_SCOPE
            or set(params) != {"instrument_name"}
            or not isinstance(instrument_id, str)
            or not is_allowlisted_eth_future_id(instrument_id)
        ):
            raise ValueError("ticker request is outside exact ETH_USDC dated-future scope")
        return
    if method == "public/get_instrument":
        instrument_id = params.get("instrument_name")
        if effective_scope == ETH_OPTION_PRODUCT_SCOPE:
            if (
                set(params) != {"instrument_name"}
                or not isinstance(instrument_id, str)
                or not is_eth_usdc_instrument_id(instrument_id)
            ):
                raise ValueError("instrument metadata request is outside ETH_USDC scope")
        elif (
            set(params) != {"instrument_name"}
            or instrument_id != "BTC_USDC-PERPETUAL"
        ):
            raise ValueError("instrument metadata request is outside BTC USDC scope")
        return
    if method == "public/get_instruments":
        allowed_catalog_queries = (
            {"currency": "USDC", "kind": "option", "expired": False},
            {"currency": "USDC", "kind": "future", "expired": False},
        )
        if params not in allowed_catalog_queries:
            raise ValueError("instrument discovery is outside the bounded USDC catalog")
        return
    expected = expected_params_by_method.get(method)
    if expected is not None:
        if params != expected:
            raise ValueError(f"request parameters exceed the bounded {method} capture scope")
        return
    channels = params.get("channels")
    if (
        method != "public/subscribe"
        or not isinstance(channels, list)
        or not channels
        or not all(isinstance(item, str) for item in channels)
        or len(channels) != len(set(channels))
        or tuple(sorted(channels)) != source_channels
        or not all(
            is_allowlisted_public_channel(item)
            and channel_matches_product_scope(item, effective_scope)
            for item in channels
        )
    ):
        raise ValueError("subscription is outside the bounded product public channel scope")


class StrictDataModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)


class CaptureIntegrityError(ValueError):
    """A capture artifact or its causal claims failed integrity validation."""


class CausalOrderViolation(CaptureIntegrityError):
    """The trusted raw arrival ordering contract is invalid."""

    code = "CAUSAL_ORDER_VIOLATION"


class ContinuityLifecycleViolation(CaptureIntegrityError):
    """A market record is not bound to a valid connection lifecycle."""

    code = "CONTINUITY_LIFECYCLE_VIOLATION"


def require_utc(value: datetime, field_name: str) -> datetime:
    if value.tzinfo is None or value.utcoffset() != UTC.utcoffset(value):
        raise ValueError(f"{field_name} must be timezone-aware UTC")
    return value.astimezone(UTC)


def utc_from_epoch_ms(value: object) -> datetime:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError("venue timestamp must be an integer Unix millisecond value")
    return datetime(1970, 1, 1, tzinfo=UTC) + timedelta(milliseconds=value)


def canonical_json(value: object) -> str:
    if isinstance(value, BaseModel):
        if "CaptureManifest" in globals() and isinstance(value, CaptureManifest):
            value = value.canonical_payload()
        elif "RawCaptureRecord" in globals() and isinstance(value, RawCaptureRecord):
            value = value.model_dump(mode="json", exclude_none=False)
            if value["market_data_admission_elapsed_seconds"] is None:
                value.pop("market_data_admission_elapsed_seconds")
        else:
            value = value.model_dump(mode="json", exclude_none=False)
    return json.dumps(
        value, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":")
    )


def sha256_text(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


class RawCaptureRecord(StrictDataModel):
    record_type: Literal["market_data", "lifecycle"]
    capture_session_id: str = Field(min_length=1)
    connection_id: str | None = None
    continuity_id: str = Field(min_length=1)
    record_sequence: int = Field(ge=1)
    source: Literal["DERIBIT_PUBLIC", "OV1_LIFECYCLE"]
    transport: Literal["https", "websocket", "internal"]
    channel_or_method: str = Field(min_length=1)
    instrument_id: str | None = None
    raw_payload_text: str
    raw_payload_sha256: str = Field(pattern=SHA256_PATTERN)
    event_time: datetime | None = None
    published_time: datetime | None = None
    exchange_time: datetime | None = None
    received_time: datetime | None = None
    ingested_time: datetime | None = None
    available_to_strategy_time: datetime | None = None
    market_data_admission_elapsed_seconds: float | None = Field(
        default=None, ge=0, allow_inf_nan=False
    )
    native_change_id: int | None = Field(default=None, ge=0)
    native_prev_change_id: int | None = Field(default=None, ge=0)
    native_sequence_values: tuple[Annotated[int, Field(ge=0)], ...] = ()
    gap_class: Literal["GAP_EXACT", "GAP_UNKNOWN"] | None = None
    gap_first_missing_id: int | None = Field(default=None, ge=0)
    gap_last_missing_id: int | None = Field(default=None, ge=0)
    lifecycle_kind: str | None = None
    raw_schema_version: Literal["ov1.raw_capture.v1"] = RAW_SCHEMA_VERSION
    capture_software_commit: str = Field(min_length=1)
    capture_config_hash: str = Field(pattern=SHA256_PATTERN)

    @field_validator(
        "event_time",
        "published_time",
        "exchange_time",
        "received_time",
        "ingested_time",
        "available_to_strategy_time",
    )
    @classmethod
    def timestamps_are_utc(cls, value: datetime | None, info: object) -> datetime | None:
        if value is None:
            return None
        field_name = getattr(info, "field_name", "timestamp")
        return require_utc(value, field_name)

    @field_validator("raw_payload_sha256")
    @classmethod
    def payload_hash_matches(cls, value: str, info: object) -> str:
        data = getattr(info, "data", {})
        raw = data.get("raw_payload_text")
        if isinstance(raw, str) and sha256_text(raw) != value:
            raise ValueError("raw payload SHA-256 does not match the preserved payload text")
        return value

    @model_validator(mode="after")
    def time_and_gap_contract(self) -> RawCaptureRecord:
        if self.record_type == "market_data":
            if self.source != "DERIBIT_PUBLIC" or self.received_time is None:
                raise ValueError(
                    "market data records require a public source and local receipt time"
                )
            if self.ingested_time is None or self.available_to_strategy_time is None:
                raise ValueError(
                    "market data records require ingestion and availability timestamps"
                )
            if self.lifecycle_kind is not None or self.gap_class is not None:
                raise ValueError("market data records cannot masquerade as lifecycle/gap events")
            if self.native_sequence_values and not self.channel_or_method.startswith("trades."):
                raise ValueError("native trade sequence values require a trades channel")
            if (
                self.channel_or_method not in PUBLIC_DERIBIT_METHOD_ALLOWLIST
                and self.channel_or_method not in {"heartbeat.heartbeat", "heartbeat.test_request"}
                and not is_allowlisted_public_channel(self.channel_or_method)
            ):
                raise ValueError("market data record is outside the public Deribit allowlist")
        else:
            if (
                self.source != "OV1_LIFECYCLE"
                or self.lifecycle_kind is None
                or not self.lifecycle_kind
                or self.event_time is None
            ):
                raise ValueError(
                    "lifecycle records require an OV1 lifecycle kind and local event time"
                )
            if (
                any(
                    value is not None
                    for value in (
                        self.published_time,
                        self.exchange_time,
                        self.received_time,
                        self.ingested_time,
                        self.available_to_strategy_time,
                        self.market_data_admission_elapsed_seconds,
                        self.native_change_id,
                        self.native_prev_change_id,
                    )
                )
                or self.native_sequence_values
            ):
                raise ValueError("lifecycle records cannot claim venue or market-data timestamps")
        if self.gap_class == "GAP_EXACT":
            if self.gap_first_missing_id is None or self.gap_last_missing_id is None:
                raise ValueError("an exact gap requires both missing sequence bounds")
            if self.gap_first_missing_id > self.gap_last_missing_id:
                raise ValueError("exact gap bounds are reversed")
        elif self.gap_first_missing_id is not None or self.gap_last_missing_id is not None:
            raise ValueError("unknown gaps cannot claim exact missing sequence bounds")
        if self.instrument_id is not None and not is_allowlisted_instrument_id(self.instrument_id):
            raise ValueError("raw record instrument is outside the BTC Linear USDC scope")
        return self


class ContinuityLifecycleValidator:
    """Bind WebSocket market records to an established connection lifecycle."""

    def __init__(self) -> None:
        self._session_id: str | None = None
        self._started = False
        self._stopped = False
        self._pending_connection: tuple[str, str] | None = None
        self._announced_connection: tuple[str, str] | None = None
        self._active_connection: tuple[str, str] | None = None
        self._closed_connections: set[tuple[str, str]] = set()
        self._seen_connection_ids: set[str] = set()
        self._seen_ws_continuities: set[str] = set()
        self._ever_connected = False
        self._awaiting_reconnected = False

    @property
    def active_connection(self) -> tuple[str, str] | None:
        return self._active_connection

    def accept(self, record: RawCaptureRecord) -> None:
        if self._session_id is None:
            self._session_id = record.capture_session_id
        elif record.capture_session_id != self._session_id:
            raise ContinuityLifecycleViolation(
                "CONTINUITY_LIFECYCLE_VIOLATION: lifecycle validator crossed sessions"
            )

        if record.record_type == "market_data":
            self._accept_market(record)
            return

        kind = record.lifecycle_kind
        pair = self._connection_pair(record)
        if kind == "SESSION_STARTED":
            if (
                self._started
                or record.record_sequence != 1
                or record.continuity_id != "continuity-000"
                or record.connection_id is not None
            ):
                self._reject("SESSION_STARTED is not the unique first session event")
            self._started = True
            return
        if not self._started:
            self._reject("lifecycle event precedes SESSION_STARTED")
        if (
            record.connection_id is None
            and record.continuity_id != "continuity-000"
            and record.continuity_id not in self._seen_ws_continuities
        ):
            self._reject("lifecycle event references an unestablished continuity")
        if self._stopped:
            if kind == "SESSION_SEAL_REQUESTED":
                return
            self._reject("record follows CAPTURE_STOPPED")

        if kind in {"CONNECT_RETRYING", "RECONNECTING"}:
            if pair is None or self._pending_connection is not None:
                self._reject("connection retry has missing identity or overlaps an attempt")
            if self._active_connection is not None:
                self._reject("connection retry starts while another connection is active")
            if kind == "RECONNECTING" and not self._awaiting_reconnected:
                self._reject("RECONNECTING lacks a preceding disconnected connection")
            self._announced_connection = pair
            return

        if kind == "CONNECTING":
            if pair is None or self._pending_connection is not None:
                self._reject("CONNECTING has missing identity or overlaps an attempt")
            if self._active_connection is not None:
                self._reject("CONNECTING starts while another connection is active")
            if self._announced_connection is not None and pair != self._announced_connection:
                self._reject("CONNECTING identity differs from the announced retry")
            assert pair is not None
            if pair[1] in self._seen_connection_ids or pair[0] in self._seen_ws_continuities:
                self._reject("connection or continuity identity was reused")
            self._seen_connection_ids.add(pair[1])
            self._seen_ws_continuities.add(pair[0])
            self._pending_connection = pair
            self._announced_connection = None
            return

        if kind == "CONNECTED":
            if pair is None or pair != self._pending_connection:
                self._reject("CONNECTED lacks a matching preceding CONNECTING event")
            if self._active_connection is not None:
                self._reject("CONNECTED overlaps an active connection")
            self._active_connection = pair
            self._pending_connection = None
            self._ever_connected = True
            return

        if kind == "RECONNECTED":
            if pair is None or pair != self._active_connection or not self._awaiting_reconnected:
                self._reject("RECONNECTED lacks a new established continuity after disconnect")
            self._awaiting_reconnected = False
            return

        if kind == "DISCONNECTED":
            if pair is None or pair != self._active_connection:
                self._reject("DISCONNECTED does not match the active connection")
            assert pair is not None
            self._active_connection = None
            self._closed_connections.add(pair)
            self._awaiting_reconnected = self._ever_connected
            return

        if kind == "CONNECTION_CLOSED":
            if pair is None or pair != self._active_connection:
                self._reject("CONNECTION_CLOSED does not match the active connection")
            assert pair is not None
            self._active_connection = None
            self._closed_connections.add(pair)
            self._awaiting_reconnected = False
            return

        if kind == "CONNECTION_FAILED":
            if pair is None or pair != self._pending_connection:
                self._reject("CONNECTION_FAILED does not match a pending connection attempt")
            assert pair is not None
            self._pending_connection = None
            self._closed_connections.add(pair)
            return

        if kind == "CAPTURE_STOPPED":
            if self._pending_connection is not None or self._announced_connection is not None:
                self._reject("capture stopped during an unclosed connection attempt")
            self._stopped = True
            return

        if kind == "SESSION_SEAL_REQUESTED":
            if not self._stopped:
                self._reject("session seal requested before capture stop")
            return

        if kind in {
            "PUBLIC_REQUEST_FAILED",
            "HTTP_ERROR_BODY_NOT_UTF8",
            "HTTP_RESPONSE_LIMIT_EXCEEDED",
            "HTTP_RESPONSE_NOT_UTF8",
        }:
            if pair != ("continuity-000", "https-public"):
                self._reject("HTTP response event is outside the fixed discovery continuity")
            return

        if record.transport == "https":
            if pair != ("continuity-000", "https-public"):
                self._reject("HTTPS request is outside the fixed discovery continuity")
            if kind != "PUBLIC_REQUEST_SENT":
                self._reject("HTTPS lifecycle event is outside the public request/error contract")
            return

        if kind == "GAP_DETECTED":
            if record.connection_id is not None and pair not in {
                self._active_connection,
                *self._closed_connections,
            }:
                self._reject("gap references an unknown connection continuity")
            return

        if kind == "GAP_CLOSED":
            if pair is None or pair != self._active_connection or self._awaiting_reconnected:
                self._reject("gap closure is not on the active reconnected continuity")
            return

        if record.connection_id is not None and (
            pair != self._active_connection or self._awaiting_reconnected
        ):
            self._reject("connection lifecycle event is outside the active continuity")

    def finish(self) -> None:
        if not self._started:
            self._reject("session lacks SESSION_STARTED")
        if self._pending_connection is not None or self._announced_connection is not None:
            self._reject("session ended with an unclosed connection attempt")

    def _accept_market(self, record: RawCaptureRecord) -> None:
        if not self._started or self._stopped:
            self._reject("market record is outside the active capture session")
        pair = self._connection_pair(record)
        if record.transport == "https":
            if pair != ("continuity-000", "https-public"):
                self._reject("HTTPS market record is outside the fixed discovery continuity")
            return
        if record.transport != "websocket" or pair != self._active_connection:
            self._reject("market record does not match an established active connection")
        if self._awaiting_reconnected:
            self._reject("market record precedes RECONNECTED on a new continuity")

    @staticmethod
    def _connection_pair(record: RawCaptureRecord) -> tuple[str, str] | None:
        if record.connection_id is None:
            return None
        return record.continuity_id, record.connection_id

    @staticmethod
    def _reject(message: str) -> None:
        raise ContinuityLifecycleViolation(f"CONTINUITY_LIFECYCLE_VIOLATION: {message}")


def validate_causal_order(records: tuple[RawCaptureRecord, ...] | list[RawCaptureRecord]) -> None:
    """Validate session-bound arrival order and its connection lifecycle authority."""
    lifecycle = ContinuityLifecycleValidator()
    session_id: str | None = None
    for expected_sequence, record in enumerate(records, start=1):
        if record.record_sequence != expected_sequence:
            raise CausalOrderViolation(
                "CAUSAL_ORDER_VIOLATION: raw records are not in complete arrival order"
            )
        if session_id is None:
            session_id = record.capture_session_id
        elif record.capture_session_id != session_id:
            raise CausalOrderViolation(
                "CAUSAL_ORDER_VIOLATION: raw stream contains multiple capture sessions"
            )
        lifecycle.accept(record)
    lifecycle.finish()


class ArtifactRef(StrictDataModel):
    artifact_id: str = Field(min_length=1)
    file_name: str = Field(min_length=1)
    sha256: str = Field(pattern=SHA256_PATTERN)
    record_count: int = Field(ge=1)
    first_record_sequence: int = Field(ge=1)
    last_record_sequence: int = Field(ge=1)


class CaptureFinalizationMetadata(StrictDataModel):
    target_duration_seconds: int = Field(ge=1)
    actual_duration_seconds: float = Field(ge=0, allow_inf_nan=False)
    completion_state: Literal["DURATION_COMPLETE", "INTERRUPTED"]
    stop_reason: Literal[
        "DURATION_ELAPSED",
        "NETWORK",
        "OWNER_STOP",
        "RESOURCE_SAFETY",
        "PUBLIC_CONTRACT",
        "CAPTURE_ERROR",
        "DEADLINE",
    ]
    last_sequence: int = Field(ge=1)
    gap_record_sequences: tuple[int, ...] = Field(max_length=8192)
    unknown_gap_record_sequences: tuple[int, ...] = Field(max_length=8192)
    gap_sequence_list_complete: bool
    data_admission_end_at_utc: datetime | None = None
    data_admission_end_elapsed_seconds: float | None = Field(
        default=None, ge=0, allow_inf_nan=False
    )
    data_admission_closed_at_utc: datetime | None = None
    data_admission_closed_elapsed_seconds: float | None = Field(
        default=None, ge=0, allow_inf_nan=False
    )
    process_capture_stop_at_utc: datetime | None = None
    process_capture_stop_elapsed_seconds: float | None = Field(
        default=None, ge=0, allow_inf_nan=False
    )
    data_admission_close_reason: (
        Literal["DURATION_ELAPSED", "OWNER_STOP", "CAPTURE_STOP", "ADMISSION_FAILURE"] | None
    ) = None
    late_market_data_rejections: int = Field(default=0, ge=0)

    @field_validator(
        "data_admission_end_at_utc",
        "data_admission_closed_at_utc",
        "process_capture_stop_at_utc",
    )
    @classmethod
    def phase_times_are_utc(cls, value: datetime | None, info: object) -> datetime | None:
        if value is None:
            return None
        return require_utc(value, getattr(info, "field_name", "timestamp"))

    @model_validator(mode="after")
    def finalization_is_consistent(self) -> CaptureFinalizationMetadata:
        phase_values = (
            self.data_admission_end_at_utc,
            self.data_admission_end_elapsed_seconds,
            self.data_admission_closed_at_utc,
            self.data_admission_closed_elapsed_seconds,
            self.process_capture_stop_at_utc,
            self.process_capture_stop_elapsed_seconds,
            self.data_admission_close_reason,
        )
        if any(value is not None for value in phase_values) and any(
            value is None for value in phase_values
        ):
            raise ValueError("capture phase timing must be complete when present")
        if self.completion_state == "DURATION_COMPLETE":
            if self.stop_reason != "DURATION_ELAPSED":
                raise ValueError("duration-complete metadata requires an elapsed deadline")
            if self.data_admission_end_elapsed_seconds is None:
                if self.actual_duration_seconds < self.target_duration_seconds:
                    raise ValueError(
                        "legacy duration-complete metadata requires measured target duration"
                    )
            elif (
                self.data_admission_end_elapsed_seconds != self.target_duration_seconds
                or self.data_admission_close_reason != "DURATION_ELAPSED"
                or self.process_capture_stop_elapsed_seconds is None
                or self.process_capture_stop_elapsed_seconds < self.target_duration_seconds
                or self.actual_duration_seconds != self.process_capture_stop_elapsed_seconds
            ):
                raise ValueError("duration completion conflicts with measured capture phases")
        if self.completion_state == "INTERRUPTED" and self.stop_reason == "DURATION_ELAPSED":
            raise ValueError("interrupted metadata cannot claim duration completion")
        if self.data_admission_end_elapsed_seconds is not None:
            assert self.data_admission_closed_elapsed_seconds is not None
            assert self.process_capture_stop_elapsed_seconds is not None
            if self.data_admission_end_elapsed_seconds > self.target_duration_seconds:
                raise ValueError("data admission end exceeds its configured duration bound")
            if self.data_admission_closed_elapsed_seconds < self.data_admission_end_elapsed_seconds:
                raise ValueError("data admission enforcement closed before its authority end")
            if (
                self.process_capture_stop_elapsed_seconds
                < self.data_admission_closed_elapsed_seconds
            ):
                raise ValueError("process capture stopped before data admission enforcement closed")
        if tuple(sorted(set(self.gap_record_sequences))) != self.gap_record_sequences:
            raise ValueError("finalization gap identities must be unique and sorted")
        if tuple(sorted(set(self.unknown_gap_record_sequences))) != (
            self.unknown_gap_record_sequences
        ):
            raise ValueError("unknown finalization gap identities must be unique and sorted")
        if not set(self.unknown_gap_record_sequences) <= set(self.gap_record_sequences):
            raise ValueError("unknown finalization gaps must belong to the complete gap list")
        return self


class CaptureManifest(StrictDataModel):
    manifest_schema_version: Literal["ov1.capture_manifest.v1", "ov1.capture_manifest.v2"] = (
        MANIFEST_SCHEMA_VERSION
    )
    capture_session_id: str = Field(min_length=1)
    venue: Literal["DERIBIT"] = "DERIBIT"
    product_scope: Literal[
        "BTC_LINEAR_USDC_OPTIONS",
        "BTC_LINEAR_USDC_DERIVATIVES",
        "ETH_LINEAR_USDC_OPTIONS",
    ] = (
        OPTION_PRODUCT_SCOPE
    )
    endpoint_class: Literal["PRODUCTION_PUBLIC_READ_ONLY"]
    source_methods: tuple[str, ...]
    source_channels: tuple[str, ...]
    capture_config_hash: str = Field(pattern=SHA256_PATTERN)
    capture_software_commit: str = Field(min_length=1)
    raw_schema_version: Literal["ov1.raw_capture.v1"] = RAW_SCHEMA_VERSION
    normalizer_version: Literal[
        "ov1.deribit_btc_usdc_normalizer.v1",
        "ov1.deribit_btc_usdc_normalizer.v2",
        "ov1.deribit_eth_usdc_options_raw.v1",
    ] = NORMALIZER_VERSION
    started_at_utc: datetime
    ended_at_utc: datetime
    sealed_at_utc: datetime
    sealed: Literal[True] = True
    raw_artifacts: tuple[ArtifactRef, ...] = Field(min_length=1)
    record_count: int = Field(ge=1)
    market_message_count: int = Field(ge=0)
    lifecycle_event_count: int = Field(ge=1)
    normalized_record_count: int = Field(default=0, ge=0)
    normalized_counts_by_type: dict[str, int] = Field(default_factory=dict)
    normalized_artifact_id: str | None = None
    normalized_artifact_sha256: str | None = Field(default=None, pattern=SHA256_PATTERN)
    raw_capture_manifest_sha256: str | None = Field(default=None, pattern=SHA256_PATTERN)
    instrument_ids: tuple[str, ...] = ()
    gap_count: int = Field(ge=0)
    unknown_gap_count: int = Field(ge=0)
    disconnect_count: int = Field(ge=0)
    reconnect_count: int = Field(ge=0)
    time_bounds: tuple[datetime, datetime] | None = None
    finalization_metadata: CaptureFinalizationMetadata | None = None
    manifest_sha256: str = Field(pattern=SHA256_PATTERN)

    def canonical_payload(self, *, include_hash: bool = True) -> dict[str, Any]:
        excluded = set[str]()
        if not include_hash:
            excluded.add("manifest_sha256")
        if self.finalization_metadata is None:
            excluded.add("finalization_metadata")
        payload = self.model_dump(mode="json", exclude=excluded)
        if self.finalization_metadata is not None:
            # R1 added optional timing fields to v2 finalization metadata. Preserve
            # the hash of manifests written before those fields existed by omitting
            # fields that were absent from the source document. Explicitly supplied
            # values, including explicit nulls, remain part of the canonical hash.
            added_timing_fields = (
                "data_admission_end_at_utc",
                "data_admission_end_elapsed_seconds",
                "data_admission_closed_at_utc",
                "data_admission_closed_elapsed_seconds",
                "process_capture_stop_at_utc",
                "process_capture_stop_elapsed_seconds",
                "data_admission_close_reason",
                "late_market_data_rejections",
            )
            metadata_payload = payload.get("finalization_metadata")
            if isinstance(metadata_payload, dict):
                for field_name in added_timing_fields:
                    if field_name not in self.finalization_metadata.model_fields_set:
                        metadata_payload.pop(field_name, None)
        return payload

    @field_validator("started_at_utc", "ended_at_utc", "sealed_at_utc")
    @classmethod
    def manifest_times_are_utc(cls, value: datetime, info: object) -> datetime:
        return require_utc(value, getattr(info, "field_name", "timestamp"))

    @field_validator("time_bounds")
    @classmethod
    def bounds_are_utc(
        cls, value: tuple[datetime, datetime] | None
    ) -> tuple[datetime, datetime] | None:
        if value is None:
            return None
        return (require_utc(value[0], "time_bounds[0]"), require_utc(value[1], "time_bounds[1]"))

    @model_validator(mode="after")
    def manifest_hash_and_counts(self) -> CaptureManifest:
        if self.ended_at_utc < self.started_at_utc or self.sealed_at_utc < self.ended_at_utc:
            raise ValueError("manifest time bounds are not ordered")
        if self.record_count != sum(item.record_count for item in self.raw_artifacts):
            raise ValueError("manifest record count does not match its raw artifacts")
        if self.finalization_metadata is not None:
            if (
                self.product_scope != DERIVATIVE_PRODUCT_SCOPE
                or self.finalization_metadata.last_sequence != self.record_count
            ):
                raise ValueError("finalization metadata is outside the pilot manifest scope")
            timing = self.finalization_metadata
            if timing.data_admission_end_elapsed_seconds is not None:
                if (
                    timing.process_capture_stop_at_utc != self.ended_at_utc
                    or timing.process_capture_stop_elapsed_seconds != timing.actual_duration_seconds
                ):
                    raise ValueError("manifest end does not match measured process capture stop")
                if timing.data_admission_end_elapsed_seconds == timing.target_duration_seconds:
                    expected_data_end = self.started_at_utc + timedelta(
                        seconds=timing.target_duration_seconds
                    )
                    if timing.data_admission_end_at_utc != expected_data_end:
                        raise ValueError("data admission deadline differs from start plus duration")
            if self.finalization_metadata.gap_sequence_list_complete and (
                len(self.finalization_metadata.gap_record_sequences) != self.gap_count
                or len(self.finalization_metadata.unknown_gap_record_sequences)
                != self.unknown_gap_count
            ):
                raise ValueError("complete finalization gap IDs disagree with manifest counts")
        if self.gap_count < self.unknown_gap_count:
            raise ValueError("unknown gap count cannot exceed total gaps")
        if self.disconnect_count < self.reconnect_count:
            raise ValueError("reconnect count cannot exceed disconnect count")
        if (
            tuple(sorted(set(self.source_methods))) != self.source_methods
            or not set(self.source_methods) <= PUBLIC_DERIBIT_METHOD_ALLOWLIST
        ):
            raise ValueError("manifest methods are duplicate, unsorted, or not public-allowlisted")
        if tuple(sorted(set(self.source_channels))) != self.source_channels or not all(
            is_allowlisted_public_channel(item) for item in self.source_channels
        ):
            raise ValueError("manifest channels are duplicate, unsorted, or not public-allowlisted")
        pilot_profile = self.product_scope == DERIVATIVE_PRODUCT_SCOPE
        eth_profile = self.product_scope == ETH_OPTION_PRODUCT_SCOPE
        if pilot_profile:
            if (
                self.manifest_schema_version != MANIFEST_SCHEMA_VERSION_V2
                or self.normalizer_version != NORMALIZER_VERSION_V2
            ):
                raise ValueError("derivative pilot manifests require schema and normalizer v2")
        elif eth_profile:
            if (
                self.manifest_schema_version != MANIFEST_SCHEMA_VERSION
                or self.normalizer_version != ETH_RAW_PIPELINE_VERSION
            ):
                raise ValueError("ETH options raw manifests require the explicit raw pipeline profile")
        elif (
            self.manifest_schema_version != MANIFEST_SCHEMA_VERSION
            or self.normalizer_version != NORMALIZER_VERSION
        ):
            raise ValueError("the original options profile requires schema and normalizer v1")
        channel_limit = 64 if pilot_profile else (8 if eth_profile else 10)
        instrument_limit = 15 if pilot_profile else (3 if eth_profile else 3)
        if len(self.source_channels) > channel_limit:
            raise ValueError("manifest exceeds its bounded public channel universe")
        if (
            tuple(sorted(set(self.instrument_ids))) != self.instrument_ids
            or len(self.instrument_ids) > instrument_limit
            or any(not is_allowlisted_instrument_id(item) for item in self.instrument_ids)
            or any(
                eth_profile != is_eth_usdc_instrument_id(item)
                for item in self.instrument_ids
            )
        ):
            raise ValueError("manifest instrument scope does not match its product label")
        if not all(
            channel_matches_product_scope(item, self.product_scope)
            for item in self.source_channels
        ):
            raise ValueError("manifest channel scope does not match its product label")
        option_ids = {
            channel.split(".")[1]
            for channel in self.source_channels
            if channel.startswith(("book.", "ticker.", "trades."))
            and len(channel.split(".")) > 2
            and (
                is_allowlisted_option_id(channel.split(".")[1])
                or is_allowlisted_eth_option_id(channel.split(".")[1])
            )
        }
        future_ids = {
            channel.split(".")[1]
            for channel in self.source_channels
            if channel.startswith(("book.", "ticker.", "trades."))
            and len(channel.split(".")) > 2
            and (
                is_allowlisted_future_id(channel.split(".")[1])
                or is_allowlisted_eth_future_id(channel.split(".")[1])
            )
        }
        if (not pilot_profile and not eth_profile and (len(option_ids) > 2 or future_ids)) or (
            eth_profile and (len(option_ids) > 2 or len(future_ids) > 1)
        ) or (
            pilot_profile and (len(option_ids) > 14 or len(future_ids) > 2)
        ):
            raise ValueError("manifest exceeds its selected derivative instrument caps")
        artifact_ids = tuple(item.artifact_id for item in self.raw_artifacts)
        artifact_names = tuple(item.file_name for item in self.raw_artifacts)
        if len(set(artifact_ids)) != len(artifact_ids) or len(set(artifact_names)) != len(
            artifact_names
        ):
            raise ValueError("raw artifact IDs and names must be unique")
        if any(
            not re.fullmatch(r"chunk-[0-9]{5}", item.artifact_id)
            or item.file_name
            not in (
                {f"{item.artifact_id}.jsonl", f"{item.artifact_id}.jsonl.gz"}
                if self.product_scope == ETH_OPTION_PRODUCT_SCOPE
                else {f"{item.artifact_id}.jsonl"}
            )
            for item in self.raw_artifacts
        ):
            raise ValueError("raw artifact reference has an invalid chunk name")
        if tuple(sorted(artifact_ids)) != artifact_ids:
            raise ValueError("raw chunk artifacts must be in sequence order")
        expected_first = 1
        for artifact in self.raw_artifacts:
            if artifact.first_record_sequence != expected_first:
                raise ValueError("raw artifact sequence bounds are not contiguous")
            if artifact.last_record_sequence < artifact.first_record_sequence:
                raise ValueError("raw artifact sequence bounds are reversed")
            if artifact.record_count != (
                artifact.last_record_sequence - artifact.first_record_sequence + 1
            ):
                raise ValueError("raw artifact sequence bounds do not match its record count")
            expected_first = artifact.last_record_sequence + 1
        if (self.normalized_artifact_id is None) != (self.normalized_artifact_sha256 is None):
            raise ValueError("normalized artifact ID and hash must be supplied together")
        if self.normalized_record_count > 0 and self.normalized_artifact_id is None:
            raise ValueError("normalized records require a hashed normalized artifact")
        if self.raw_capture_manifest_sha256 is not None and self.normalized_artifact_id is None:
            raise ValueError(
                "a finalized session manifest must include normalized artifact lineage"
            )
        if self.time_bounds is not None and self.time_bounds[0] > self.time_bounds[1]:
            raise ValueError("manifest time bounds are reversed")
        expected = sha256_text(canonical_json(self.canonical_payload(include_hash=False)))
        if expected != self.manifest_sha256:
            raise ValueError("capture manifest SHA-256 does not match its fields")
        return self


class NormalizedPayload(StrictDataModel):
    record_type: str


class NormalizedInstrument(NormalizedPayload):
    record_type: Literal["instrument"]
    instrument_id: str
    product_kind: str
    base_currency: str | None = None
    quote_currency: str | None = None
    settlement_currency: str | None = None
    option_type: str | None = None
    strike: Decimal | None = None
    strike_unit: Literal["USDC_PER_BTC"] = "USDC_PER_BTC"
    expiration_time_utc: datetime | None = None
    creation_time_utc: datetime | None = None
    contract_size: Decimal | None = None
    contract_size_unit: Literal["BTC_PER_CONTRACT"] = "BTC_PER_CONTRACT"
    min_trade_amount: Decimal | None = None
    min_trade_amount_unit: Literal["BTC"] = "BTC"
    tick_size: Decimal | None = None
    tick_size_unit: Literal["USDC_PER_BTC"] = "USDC_PER_BTC"
    state: str | None = None

    @field_validator("expiration_time_utc", "creation_time_utc")
    @classmethod
    def instrument_times_are_utc(cls, value: datetime | None, info: object) -> datetime | None:
        if value is None:
            return None
        return require_utc(value, getattr(info, "field_name", "timestamp"))


class BookLevel(StrictDataModel):
    price: Decimal
    price_unit: Literal["USDC_PER_BTC"] = "USDC_PER_BTC"
    amount: Decimal
    amount_unit: Literal["BTC"] = "BTC"

    @field_validator("price", "amount")
    @classmethod
    def finite_book_values(cls, value: Decimal) -> Decimal:
        if not value.is_finite():
            raise ValueError("book price and amount must be finite")
        return value


class NormalizedOptionBook(NormalizedPayload):
    record_type: Literal["option_book"]
    instrument_id: str
    bids: tuple[BookLevel, ...]
    asks: tuple[BookLevel, ...]
    change_id: int | None = None
    prev_change_id: int | None = None
    update_semantics: Literal["VENUE_REPORTED_LEVELS"] = "VENUE_REPORTED_LEVELS"

    @model_validator(mode="after")
    def bounded_depth(self) -> NormalizedOptionBook:
        if len(self.bids) > MAX_BOOK_LEVELS_PER_SIDE or len(self.asks) > MAX_BOOK_LEVELS_PER_SIDE:
            raise ValueError("normalized book exceeds the configured per-side depth")
        return self


class NormalizedFutureBook(NormalizedPayload):
    record_type: Literal["future_book"]
    instrument_id: str
    bids: tuple[BookLevel, ...]
    asks: tuple[BookLevel, ...]
    change_id: int | None = None
    prev_change_id: int | None = None
    update_semantics: Literal["VENUE_REPORTED_LEVELS"] = "VENUE_REPORTED_LEVELS"

    @model_validator(mode="after")
    def bounded_depth(self) -> NormalizedFutureBook:
        if len(self.bids) > MAX_BOOK_LEVELS_PER_SIDE or len(self.asks) > MAX_BOOK_LEVELS_PER_SIDE:
            raise ValueError("normalized future book exceeds the configured per-side depth")
        return self


class NormalizedInstrumentState(NormalizedPayload):
    record_type: Literal["instrument_state"]
    instrument_id: str
    state: str = Field(min_length=1)
    venue_timestamp_utc: datetime | None = None

    @field_validator("venue_timestamp_utc")
    @classmethod
    def state_time_is_utc(cls, value: datetime | None) -> datetime | None:
        return None if value is None else require_utc(value, "venue_timestamp_utc")


class NormalizedOptionTicker(NormalizedPayload):
    record_type: Literal["option_ticker"]
    instrument_id: str
    price_unit: Literal["USDC_PER_BTC"] = "USDC_PER_BTC"
    amount_unit: Literal["BTC"] = "BTC"
    implied_volatility_unit: Literal["VENUE_REPORTED"] = "VENUE_REPORTED"
    best_bid_price: Decimal | None = None
    best_bid_amount: Decimal | None = None
    best_ask_price: Decimal | None = None
    best_ask_amount: Decimal | None = None
    mark_price: Decimal | None = None
    last_price: Decimal | None = None
    index_price: Decimal | None = None
    underlying_price: Decimal | None = None
    bid_iv: Decimal | None = None
    ask_iv: Decimal | None = None
    mark_iv: Decimal | None = None
    delta: Decimal | None = None
    gamma: Decimal | None = None
    theta: Decimal | None = None
    vega: Decimal | None = None
    rho: Decimal | None = None


class NormalizedTrade(NormalizedPayload):
    record_type: Literal["trade"]
    instrument_id: str
    price_unit: Literal["USDC_PER_BTC"] = "USDC_PER_BTC"
    amount_unit: Literal["BTC"] = "BTC"
    contracts_unit: Literal["CONTRACTS"] = "CONTRACTS"
    implied_volatility_unit: Literal["VENUE_REPORTED"] = "VENUE_REPORTED"
    trade_id: str | None = None
    trade_sequence: int | None = None
    direction: str | None = None
    price: Decimal
    amount: Decimal
    contracts: Decimal | None = None
    index_price: Decimal | None = None
    mark_price: Decimal | None = None
    implied_volatility: Decimal | None = None
    item_index: int = Field(ge=0)


class NormalizedIndexPrice(NormalizedPayload):
    record_type: Literal["index_price"]
    index_name: str
    price: Decimal
    price_unit: Literal["USDC_PER_BTC"] = "USDC_PER_BTC"


class NormalizedFuturePerpState(NormalizedPayload):
    record_type: Literal["future_perp_state"]
    instrument_id: str
    price_unit: Literal["USDC_PER_BTC"] = "USDC_PER_BTC"
    funding_value_unit: Literal["VENUE_REPORTED"] = "VENUE_REPORTED"
    best_bid_price: Decimal | None = None
    best_ask_price: Decimal | None = None
    mark_price: Decimal | None = None
    last_price: Decimal | None = None
    index_price: Decimal | None = None
    current_funding: Decimal | None = None
    funding_8h: Decimal | None = None
    funding_interest: Decimal | None = None


class NormalizedFunding(NormalizedPayload):
    record_type: Literal["funding"]
    instrument_id: str
    funding_value_unit: Literal["VENUE_REPORTED"] = "VENUE_REPORTED"
    rate: Decimal | None = None
    interest: Decimal | None = None
    index_price: Decimal | None = None


class NormalizedVenueStatus(NormalizedPayload):
    record_type: Literal["venue_status"]
    status: str | None = None
    locked: bool | None = None
    details: dict[str, str | int | bool | None] = Field(default_factory=dict)


class NormalizedCaptureEvent(NormalizedPayload):
    record_type: Literal["capture_event"]
    lifecycle_kind: str
    continuity_id: str
    connection_id: str | None = None
    instrument_id: str | None = None
    gap_class: Literal["GAP_EXACT", "GAP_UNKNOWN"] | None = None
    gap_first_missing_id: int | None = None
    gap_last_missing_id: int | None = None
    details_json: str


type PayloadUnion = Annotated[
    NormalizedInstrument
    | NormalizedOptionBook
    | NormalizedFutureBook
    | NormalizedInstrumentState
    | NormalizedOptionTicker
    | NormalizedTrade
    | NormalizedIndexPrice
    | NormalizedFuturePerpState
    | NormalizedFunding
    | NormalizedVenueStatus
    | NormalizedCaptureEvent,
    Field(discriminator="record_type"),
]


class CausalPosition(StrictDataModel):
    capture_session_id: str = Field(min_length=1)
    continuity_id: str = Field(min_length=1)
    connection_id: str | None = None
    arrival_sequence: int = Field(ge=1)
    observed_available_utc: datetime | None = None

    @field_validator("observed_available_utc")
    @classmethod
    def observed_time_is_utc(cls, value: datetime | None) -> datetime | None:
        return None if value is None else require_utc(value, "observed_available_utc")


class NormalizedMarketRecord(StrictDataModel):
    _causal_raw_records: tuple[RawCaptureRecord, ...] | None = PrivateAttr(default=None)
    _causal_raw_record: RawCaptureRecord | None = PrivateAttr(default=None)

    normalized_schema_version: Literal["ov1.normalized_market.v1", "ov1.normalized_market.v2"] = (
        NORMALIZED_SCHEMA_VERSION
    )
    normalizer_version: Literal[
        "ov1.deribit_btc_usdc_normalizer.v1", "ov1.deribit_btc_usdc_normalizer.v2"
    ] = NORMALIZER_VERSION
    record_id: str = Field(pattern=SHA256_PATTERN)
    capture_session_id: str = Field(min_length=1)
    venue: Literal["DERIBIT"] = "DERIBIT"
    product_scope: Literal["BTC_LINEAR_USDC_OPTIONS", "BTC_LINEAR_USDC_DERIVATIVES"] = (
        OPTION_PRODUCT_SCOPE
    )
    source_channel_or_method: str = Field(min_length=1)
    instrument_id: str | None = None
    raw_artifact_id: str = Field(min_length=1)
    raw_artifact_sha256: str = Field(pattern=SHA256_PATTERN)
    raw_record_sequence: int = Field(ge=1)
    raw_record_sha256: str = Field(pattern=SHA256_PATTERN)
    raw_payload_sha256: str = Field(pattern=SHA256_PATTERN)
    item_index: int = Field(default=0, ge=0)
    event_time: datetime | None = None
    published_time: datetime | None = None
    exchange_time: datetime | None = None
    received_time: datetime
    ingested_time: datetime
    available_to_strategy_time: datetime
    payload: PayloadUnion

    @field_validator(
        "event_time",
        "published_time",
        "exchange_time",
        "received_time",
        "ingested_time",
        "available_to_strategy_time",
    )
    @classmethod
    def normalized_times_are_utc(cls, value: datetime | None, info: object) -> datetime | None:
        if value is None:
            return None
        return require_utc(value, getattr(info, "field_name", "timestamp"))

    @model_validator(mode="after")
    def identity_matches_lineage(self) -> NormalizedMarketRecord:
        if self.product_scope == DERIVATIVE_PRODUCT_SCOPE:
            if (
                self.normalized_schema_version != NORMALIZED_SCHEMA_VERSION_V2
                or self.normalizer_version != NORMALIZER_VERSION_V2
            ):
                raise ValueError("derivative normalized records require schema and normalizer v2")
        elif (
            self.normalized_schema_version != NORMALIZED_SCHEMA_VERSION
            or self.normalizer_version != NORMALIZER_VERSION
        ):
            raise ValueError("the original options records require schema and normalizer v1")
        expected = normalized_record_id(
            capture_session_id=self.capture_session_id,
            raw_artifact_id=self.raw_artifact_id,
            raw_artifact_sha256=self.raw_artifact_sha256,
            raw_record_sequence=self.raw_record_sequence,
            raw_record_sha256=self.raw_record_sha256,
            item_index=self.item_index,
            normalizer_version=self.normalizer_version,
            normalized_schema_version=self.normalized_schema_version,
        )
        if expected != self.record_id:
            raise ValueError("normalized record ID does not match raw lineage")
        if self.payload.record_type != "instrument" and isinstance(self.payload, NormalizedPayload):
            payload_instrument = getattr(self.payload, "instrument_id", None)
            if self.instrument_id != payload_instrument:
                raise ValueError("normalized instrument identity does not match payload")
        return self

    @property
    def causal_position(self) -> CausalPosition:
        raw = self._causal_raw_record
        if raw is None:
            raw_records = self._causal_raw_records
            if raw_records is None:
                raise CausalOrderViolation(
                    "CAUSAL_ORDER_VIOLATION: normalized record lacks verified raw position context"
                )
            if self.raw_record_sequence > len(raw_records):
                raise CausalOrderViolation(
                    "CAUSAL_ORDER_VIOLATION: normalized sequence exceeds its raw session"
                )
            raw = raw_records[self.raw_record_sequence - 1]
        if (
            raw.record_sequence != self.raw_record_sequence
            or raw.capture_session_id != self.capture_session_id
        ):
            raise CausalOrderViolation(
                "CAUSAL_ORDER_VIOLATION: normalized position does not match raw session order"
            )
        return CausalPosition(
            capture_session_id=raw.capture_session_id,
            continuity_id=raw.continuity_id,
            connection_id=raw.connection_id,
            arrival_sequence=raw.record_sequence,
            observed_available_utc=raw.available_to_strategy_time,
        )


def normalized_record_id(
    *,
    capture_session_id: str,
    raw_artifact_id: str,
    raw_artifact_sha256: str,
    raw_record_sequence: int,
    raw_record_sha256: str,
    item_index: int,
    normalizer_version: str = NORMALIZER_VERSION,
    normalized_schema_version: str = NORMALIZED_SCHEMA_VERSION,
) -> str:
    identity = {
        "capture_session_id": capture_session_id,
        "raw_artifact_id": raw_artifact_id,
        "raw_artifact_sha256": raw_artifact_sha256,
        "raw_record_sequence": raw_record_sequence,
        "raw_record_sha256": raw_record_sha256,
        "item_index": item_index,
        "normalizer_version": normalizer_version,
        "normalized_schema_version": normalized_schema_version,
    }
    return sha256_text(canonical_json(identity))
