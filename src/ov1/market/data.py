from __future__ import annotations

import hashlib
import json
import re
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, PrivateAttr, field_validator, model_validator

RAW_SCHEMA_VERSION: Literal["ov1.raw_capture.v1"] = "ov1.raw_capture.v1"
NORMALIZED_SCHEMA_VERSION: Literal["ov1.normalized_market.v1"] = "ov1.normalized_market.v1"
NORMALIZER_VERSION: Literal["ov1.deribit_btc_usdc_normalizer.v1"] = (
    "ov1.deribit_btc_usdc_normalizer.v1"
)
MANIFEST_SCHEMA_VERSION: Literal["ov1.capture_manifest.v1"] = "ov1.capture_manifest.v1"
MAX_BOOK_LEVELS_PER_SIDE = 10
SHA256_PATTERN = r"^[0-9a-f]{64}$"
_OPTION_INSTRUMENT = re.compile(r"^BTC_USDC-[0-9]{1,2}[A-Z]{3}[0-9]{2}-[0-9]+(?:\.[0-9]+)?-[CP]$")
PUBLIC_DERIBIT_METHOD_ALLOWLIST = frozenset(
    {
        "public/get_instruments",
        "public/get_index_price",
        "public/get_instrument",
        "public/subscribe",
        "public/test",
    }
)


def is_allowlisted_public_channel(channel: str) -> bool:
    if channel in {"deribit_price_index.btc_usdc", "platform_state"}:
        return True
    if "private" in channel.lower() or ".raw" in channel.lower():
        return False
    book_match = re.fullmatch(r"book\.(.+)\.none\.10\.100ms", channel)
    if book_match is not None:
        return _OPTION_INSTRUMENT.fullmatch(book_match.group(1)) is not None
    for prefix in ("ticker", "trades"):
        match = re.fullmatch(rf"{prefix}\.(.+)\.100ms", channel)
        if match is not None:
            instrument_id = match.group(1)
            if prefix == "ticker" and instrument_id == "BTC_USDC-PERPETUAL":
                return True
            return _OPTION_INSTRUMENT.fullmatch(instrument_id) is not None
    return channel == "perpetual.BTC_USDC-PERPETUAL.100ms"


def is_allowlisted_instrument_id(instrument_id: str) -> bool:
    return instrument_id == "BTC_USDC-PERPETUAL" or (
        _OPTION_INSTRUMENT.fullmatch(instrument_id) is not None
    )


def validate_capture_request_params(
    method: str, params: object, source_channels: tuple[str, ...]
) -> None:
    if method not in PUBLIC_DERIBIT_METHOD_ALLOWLIST or not isinstance(params, dict):
        raise ValueError("request is outside the public Deribit capture allowlist")
    expected_params_by_method: dict[str, dict[str, object]] = {
        "public/get_instruments": {"currency": "USDC", "kind": "option", "expired": False},
        "public/get_index_price": {"index_name": "btc_usdc"},
        "public/get_instrument": {"instrument_name": "BTC_USDC-PERPETUAL"},
        "public/test": {},
    }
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
        or not all(is_allowlisted_public_channel(item) for item in channels)
    ):
        raise ValueError("subscription is outside the bounded BTC public channel scope")


class StrictDataModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)


class CaptureIntegrityError(ValueError):
    """A capture artifact or its causal claims failed integrity validation."""


class CausalOrderViolation(CaptureIntegrityError):
    """Observed market-data clocks cannot establish an unambiguous causal order."""

    code = "CAUSAL_ORDER_VIOLATION"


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
            if self.ingested_time < self.received_time:
                raise ValueError("ingested_time cannot precede received_time")
            if self.available_to_strategy_time < self.ingested_time:
                raise ValueError("strategy availability cannot precede local ingestion")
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


def validate_causal_transition(
    previous: RawCaptureRecord | None, current: RawCaptureRecord
) -> None:
    """Check one market record against the prior record in the same continuity."""
    if current.record_type != "market_data" or previous is None:
        return
    if previous.record_type != "market_data":
        raise CausalOrderViolation("CAUSAL_ORDER_VIOLATION: prior record is not market data")
    if previous.capture_session_id != current.capture_session_id:
        raise CausalOrderViolation("CAUSAL_ORDER_VIOLATION: capture session changed")
    if previous.continuity_id != current.continuity_id:
        return
    if current.record_sequence <= previous.record_sequence:
        raise CausalOrderViolation(
            "CAUSAL_ORDER_VIOLATION: market record sequence did not increase"
        )
    assert previous.received_time is not None and current.received_time is not None
    assert previous.ingested_time is not None and current.ingested_time is not None
    assert (
        previous.available_to_strategy_time is not None
        and current.available_to_strategy_time is not None
    )
    if current.received_time < previous.received_time:
        raise CausalOrderViolation(
            "CAUSAL_ORDER_VIOLATION: received_time regressed within a continuity"
        )
    if current.ingested_time < previous.ingested_time:
        raise CausalOrderViolation(
            "CAUSAL_ORDER_VIOLATION: ingested_time regressed within a continuity"
        )
    if current.available_to_strategy_time <= previous.available_to_strategy_time:
        raise CausalOrderViolation(
            "CAUSAL_ORDER_VIOLATION: available_to_strategy_time is not strictly increasing"
        )


def validate_causal_order(records: tuple[RawCaptureRecord, ...] | list[RawCaptureRecord]) -> None:
    """Validate the full raw sequence, resetting clock comparisons by continuity."""
    last_sequence = 0
    session_id: str | None = None
    previous_by_continuity: dict[str, RawCaptureRecord] = {}
    for expected_sequence, record in enumerate(records, start=1):
        if record.record_sequence != expected_sequence or record.record_sequence <= last_sequence:
            raise CausalOrderViolation(
                "CAUSAL_ORDER_VIOLATION: raw records are not in complete sequence order"
            )
        if session_id is None:
            session_id = record.capture_session_id
        elif record.capture_session_id != session_id:
            raise CausalOrderViolation(
                "CAUSAL_ORDER_VIOLATION: raw stream contains multiple capture sessions"
            )
        last_sequence = record.record_sequence
        if record.record_type != "market_data":
            continue
        previous = previous_by_continuity.get(record.continuity_id)
        validate_causal_transition(previous, record)
        previous_by_continuity[record.continuity_id] = record


class ArtifactRef(StrictDataModel):
    artifact_id: str = Field(min_length=1)
    file_name: str = Field(min_length=1)
    sha256: str = Field(pattern=SHA256_PATTERN)
    record_count: int = Field(ge=1)
    first_record_sequence: int = Field(ge=1)
    last_record_sequence: int = Field(ge=1)


class CaptureManifest(StrictDataModel):
    manifest_schema_version: Literal["ov1.capture_manifest.v1"] = MANIFEST_SCHEMA_VERSION
    capture_session_id: str = Field(min_length=1)
    venue: Literal["DERIBIT"] = "DERIBIT"
    product_scope: Literal["BTC_LINEAR_USDC_OPTIONS"] = "BTC_LINEAR_USDC_OPTIONS"
    endpoint_class: Literal["PRODUCTION_PUBLIC_READ_ONLY"]
    source_methods: tuple[str, ...]
    source_channels: tuple[str, ...]
    capture_config_hash: str = Field(pattern=SHA256_PATTERN)
    capture_software_commit: str = Field(min_length=1)
    raw_schema_version: Literal["ov1.raw_capture.v1"] = RAW_SCHEMA_VERSION
    normalizer_version: Literal["ov1.deribit_btc_usdc_normalizer.v1"] = NORMALIZER_VERSION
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
    manifest_sha256: str = Field(pattern=SHA256_PATTERN)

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
        if len(self.source_channels) > 10:
            raise ValueError("manifest exceeds the bounded public channel universe")
        if (
            tuple(sorted(set(self.instrument_ids))) != self.instrument_ids
            or len(self.instrument_ids) > 3
            or any(not is_allowlisted_instrument_id(item) for item in self.instrument_ids)
        ):
            raise ValueError("manifest instrument scope is not bounded to BTC Linear USDC")
        option_ids = {
            channel.split(".")[1]
            for channel in self.source_channels
            if channel.startswith(("book.", "ticker.", "trades."))
            and len(channel.split(".")) > 2
            and channel.split(".")[1] != "BTC_USDC-PERPETUAL"
        }
        if len(option_ids) > 2:
            raise ValueError("manifest exceeds the two-option instrument cap")
        artifact_ids = tuple(item.artifact_id for item in self.raw_artifacts)
        artifact_names = tuple(item.file_name for item in self.raw_artifacts)
        if len(set(artifact_ids)) != len(artifact_ids) or len(set(artifact_names)) != len(
            artifact_names
        ):
            raise ValueError("raw artifact IDs and names must be unique")
        if any(
            not re.fullmatch(r"chunk-[0-9]{5}", item.artifact_id)
            or item.file_name != f"{item.artifact_id}.jsonl"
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
        expected = sha256_text(
            canonical_json(self.model_dump(mode="json", exclude={"manifest_sha256"}))
        )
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
    | NormalizedOptionTicker
    | NormalizedTrade
    | NormalizedIndexPrice
    | NormalizedFuturePerpState
    | NormalizedFunding
    | NormalizedVenueStatus
    | NormalizedCaptureEvent,
    Field(discriminator="record_type"),
]


class NormalizedMarketRecord(StrictDataModel):
    _causal_raw_records: tuple[RawCaptureRecord, ...] | None = PrivateAttr(default=None)

    normalized_schema_version: Literal["ov1.normalized_market.v1"] = NORMALIZED_SCHEMA_VERSION
    normalizer_version: Literal["ov1.deribit_btc_usdc_normalizer.v1"] = NORMALIZER_VERSION
    record_id: str = Field(pattern=SHA256_PATTERN)
    capture_session_id: str = Field(min_length=1)
    venue: Literal["DERIBIT"] = "DERIBIT"
    product_scope: Literal["BTC_LINEAR_USDC_OPTIONS"] = "BTC_LINEAR_USDC_OPTIONS"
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
        if self.ingested_time < self.received_time:
            raise ValueError("normalized ingestion cannot precede receipt")
        if self.available_to_strategy_time < self.ingested_time:
            raise ValueError("normalized record cannot be available before ingestion")
        expected = normalized_record_id(
            capture_session_id=self.capture_session_id,
            raw_artifact_id=self.raw_artifact_id,
            raw_artifact_sha256=self.raw_artifact_sha256,
            raw_record_sequence=self.raw_record_sequence,
            raw_record_sha256=self.raw_record_sha256,
            item_index=self.item_index,
            normalizer_version=self.normalizer_version,
        )
        if expected != self.record_id:
            raise ValueError("normalized record ID does not match raw lineage")
        if self.payload.record_type != "instrument" and isinstance(self.payload, NormalizedPayload):
            payload_instrument = getattr(self.payload, "instrument_id", None)
            if self.instrument_id != payload_instrument:
                raise ValueError("normalized instrument identity does not match payload")
        return self


def normalized_record_id(
    *,
    capture_session_id: str,
    raw_artifact_id: str,
    raw_artifact_sha256: str,
    raw_record_sequence: int,
    raw_record_sha256: str,
    item_index: int,
    normalizer_version: str = NORMALIZER_VERSION,
) -> str:
    identity = {
        "capture_session_id": capture_session_id,
        "raw_artifact_id": raw_artifact_id,
        "raw_artifact_sha256": raw_artifact_sha256,
        "raw_record_sequence": raw_record_sequence,
        "raw_record_sha256": raw_record_sha256,
        "item_index": item_index,
        "normalizer_version": normalizer_version,
        "normalized_schema_version": NORMALIZED_SCHEMA_VERSION,
    }
    return sha256_text(canonical_json(identity))


def records_available_at(
    records: tuple[NormalizedMarketRecord, ...] | list[NormalizedMarketRecord],
    decision_time: datetime,
) -> tuple[NormalizedMarketRecord, ...]:
    decision_time = require_utc(decision_time, "decision_time")
    if not records:
        return ()

    causal_streams: dict[str, tuple[RawCaptureRecord, ...]] = {}
    for record in records:
        raw_records = record._causal_raw_records
        if raw_records is None:
            raise CausalOrderViolation(
                "CAUSAL_ORDER_VIOLATION: decision view lacks verified raw continuity context"
            )
        existing = causal_streams.get(record.capture_session_id)
        if existing is not None and existing != raw_records:
            raise CausalOrderViolation(
                "CAUSAL_ORDER_VIOLATION: decision view mixes conflicting session contexts"
            )
        causal_streams[record.capture_session_id] = raw_records

    raw_by_session_and_sequence: dict[tuple[str, int], RawCaptureRecord] = {}
    for session_id, raw_records in causal_streams.items():
        validate_causal_order(raw_records)
        raw_by_session_and_sequence.update(
            {(session_id, raw.record_sequence): raw for raw in raw_records}
        )

    last_input_key_by_session: dict[str, tuple[int, int]] = {}
    for record in records:
        key = (record.raw_record_sequence, record.item_index)
        previous_key = last_input_key_by_session.get(record.capture_session_id)
        if previous_key is not None and key <= previous_key:
            raise CausalOrderViolation(
                "CAUSAL_ORDER_VIOLATION: normalized records are not in raw arrival order"
            )
        last_input_key_by_session[record.capture_session_id] = key
        raw = raw_by_session_and_sequence.get(
            (record.capture_session_id, record.raw_record_sequence)
        )
        if (
            raw is None
            or raw.capture_session_id != record.capture_session_id
            or record.raw_record_sha256 != sha256_text(canonical_json(raw))
        ):
            raise CausalOrderViolation(
                "CAUSAL_ORDER_VIOLATION: normalized record does not match its verified raw record"
            )
        if record.raw_payload_sha256 != raw.raw_payload_sha256:
            raise CausalOrderViolation(
                "CAUSAL_ORDER_VIOLATION: normalized payload hash does not match raw evidence"
            )
        if (
            record.received_time != (raw.received_time or raw.event_time)
            or record.ingested_time != (raw.ingested_time or raw.event_time)
            or record.available_to_strategy_time
            != (raw.available_to_strategy_time or raw.event_time)
        ):
            raise CausalOrderViolation(
                "CAUSAL_ORDER_VIOLATION: normalized clock fields differ from raw evidence"
            )
        if record.payload.record_type == "capture_event":
            if raw.record_type != "lifecycle" or record.payload.continuity_id != raw.continuity_id:
                raise CausalOrderViolation(
                    "CAUSAL_ORDER_VIOLATION: normalized capture event lost raw continuity"
                )
        elif raw.record_type != "market_data":
            raise CausalOrderViolation(
                "CAUSAL_ORDER_VIOLATION: normalized market record references a lifecycle event"
            )

    return tuple(record for record in records if record.available_to_strategy_time <= decision_time)
