from __future__ import annotations

import base64
import hashlib
import json
import math
import os
import re
import time
import zlib
from collections import defaultdict
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from threading import RLock
from typing import Any, Literal, Protocol, overload
from weakref import WeakKeyDictionary, WeakValueDictionary

from pydantic import ValidationError

from ov1.market.data import (
    CAUSAL_ORDERING_CONTRACT_VERSION,
    DERIVATIVE_PRODUCT_SCOPE,
    MANIFEST_SCHEMA_VERSION_V2,
    MAX_BOOK_LEVELS_PER_SIDE,
    NORMALIZED_SCHEMA_VERSION,
    NORMALIZED_SCHEMA_VERSION_V2,
    NORMALIZER_VERSION,
    NORMALIZER_VERSION_V2,
    BookLevel,
    CaptureManifest,
    NormalizedCaptureEvent,
    NormalizedFunding,
    NormalizedFutureBook,
    NormalizedFuturePerpState,
    NormalizedIndexPrice,
    NormalizedInstrument,
    NormalizedInstrumentState,
    NormalizedMarketRecord,
    NormalizedOptionBook,
    NormalizedOptionTicker,
    NormalizedTrade,
    NormalizedVenueStatus,
    PayloadUnion,
    RawCaptureRecord,
    canonical_json,
    is_allowlisted_future_id,
    is_allowlisted_instrument_id,
    is_allowlisted_option_id,
    normalized_record_id,
    require_utc,
    sha256_text,
    utc_from_epoch_ms,
    validate_causal_order,
)
from ov1.market.replay_spool import ReplaySpoolBuilder, _VerifiedReplaySource
from ov1.market.storage import (
    CaptureIntegrityError,
    VerifiedSession,
    _atomic_create,
    _iter_verified_raw_records,
    _reject_json_constant,
    _strict_object,
    iter_raw_capture_artifact_lines,
    load_session_manifest,
    verify_raw_session,
    verify_raw_session_stream,
)
from ov1.research.governance import make_materialized_dataset
from ov1.research.models import (
    MATERIALIZATION_VERSION_V2,
    CanonicalProductFamily,
    CanonicalVenue,
    DatasetSpec,
    MaterializedDataset,
    MaterializedDatasetSession,
    MaterializedDatasetTemporalGap,
    MaterializedRawArtifact,
    MaterializedSessionTimeBounds,
    TimeRange,
    canonical_product_family_id,
    canonical_venue_id,
)
from ov1.research.trust import ProjectRepositoryIdentity


class NormalizationError(ValueError):
    pass


_SHA256_HEX = re.compile(r"^[0-9a-f]{64}$")


def _strict_json(text: str) -> Any:
    def unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in pairs:
            if key in result:
                raise NormalizationError(f"duplicate key in raw JSON: {key}")
            result[key] = value
        return result

    def reject_constant(value: str) -> None:
        raise NormalizationError(f"invalid raw JSON numeric constant: {value}")

    try:
        return json.loads(
            text,
            parse_float=Decimal,
            parse_int=int,
            parse_constant=reject_constant,
            object_pairs_hook=unique,
        )
    except (json.JSONDecodeError, InvalidOperation) as exc:
        raise NormalizationError(f"raw payload is not strict JSON: {exc}") from exc


def _json_detail_values(value: Any) -> Any:
    """Restore JSON float scalars parsed as Decimal when serializing lifecycle details."""

    if isinstance(value, Decimal):
        try:
            converted = float(value)
        except (OverflowError, ValueError) as exc:
            raise NormalizationError("lifecycle detail number is outside JSON float range") from exc
        if not math.isfinite(converted) or Decimal(str(converted)) != value:
            raise NormalizationError("lifecycle detail number cannot round-trip through JSON")
        return converted
    if isinstance(value, list):
        return [_json_detail_values(item) for item in value]
    if isinstance(value, dict):
        return {key: _json_detail_values(item) for key, item in value.items()}
    return value


def _decimal(value: Any) -> Decimal | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (str, int, float, Decimal)):
        raise NormalizationError(f"venue numeric value has unsupported type {type(value).__name__}")
    try:
        result = value if isinstance(value, Decimal) else Decimal(str(value))
    except InvalidOperation as exc:
        raise NormalizationError("venue numeric value is not a decimal") from exc
    if not result.is_finite():
        raise NormalizationError("venue numeric value must be finite")
    return result


def _dict(value: Any) -> dict[str, Any] | None:
    return value if isinstance(value, dict) else None


def _data_from_message(payload: Any) -> Any:
    if not isinstance(payload, dict):
        return None
    params = _dict(payload.get("params"))
    if params is not None:
        return params.get("data")
    return payload.get("result")


def _instrument_is_in_scope(item: dict[str, Any]) -> bool:
    name = item.get("instrument_name")
    kind = item.get("kind")
    return (
        kind in {"option", "future"}
        and item.get("base_currency") == "BTC"
        and item.get("quote_currency") == "USDC"
        and item.get("settlement_currency") == "USDC"
        and isinstance(name, str)
        and is_allowlisted_instrument_id(name)
        and (
            (kind == "option" and is_allowlisted_option_id(name))
            or (kind == "future" and is_allowlisted_future_id(name))
        )
    )


def _instrument_payload(item: dict[str, Any]) -> NormalizedInstrument:
    try:
        expiry = (
            utc_from_epoch_ms(item["expiration_timestamp"])
            if item.get("expiration_timestamp") is not None
            else None
        )
        created = (
            utc_from_epoch_ms(item["creation_timestamp"])
            if item.get("creation_timestamp") is not None
            else None
        )
    except (ValueError, OverflowError, OSError) as exc:
        raise NormalizationError("instrument has an invalid venue timestamp") from exc
    return NormalizedInstrument(
        record_type="instrument",
        instrument_id=item["instrument_name"],
        product_kind=item["kind"],
        base_currency=item.get("base_currency"),
        quote_currency=item.get("quote_currency"),
        settlement_currency=item.get("settlement_currency"),
        option_type=item.get("option_type"),
        strike=_decimal(item.get("strike")),
        expiration_time_utc=expiry,
        creation_time_utc=created,
        contract_size=_decimal(item.get("contract_size")),
        min_trade_amount=_decimal(item.get("min_trade_amount")),
        tick_size=_decimal(item.get("tick_size")),
        state=item.get("state"),
    )


def _levels(value: Any, *, allow_action_rows: bool = True) -> tuple[BookLevel, ...]:
    if not isinstance(value, list):
        raise NormalizationError("book side must be a list")
    levels: list[BookLevel] = []
    for row in value:
        if not isinstance(row, list):
            raise NormalizationError("book level must be an array")
        if len(row) == 2:
            price_value, amount_value = row
        elif (
            allow_action_rows
            and len(row) == 3
            and isinstance(row[0], str)
            and row[0] in {"new", "change", "delete"}
        ):
            _, price_value, amount_value = row
        else:
            raise NormalizationError("book level does not match a supported Deribit format")
        price = _decimal(price_value)
        amount = _decimal(amount_value)
        if price is None or amount is None:
            raise NormalizationError("book price and amount cannot be null")
        levels.append(BookLevel(price=price, amount=amount))
    if len(levels) > MAX_BOOK_LEVELS_PER_SIDE:
        raise NormalizationError("book message exceeds configured per-side depth")
    return tuple(levels)


def _make_record(
    session: VerifiedSession,
    raw: Any,
    payload: PayloadUnion,
    *,
    item_index: int = 0,
    instrument_id: str | None = None,
    exchange_time: datetime | None = None,
) -> NormalizedMarketRecord:
    artifact_id, artifact_hash = session.artifact_hash_by_sequence[raw.record_sequence]
    raw_record_hash = sha256_text(canonical_json(raw))
    record_id = normalized_record_id(
        capture_session_id=raw.capture_session_id,
        raw_artifact_id=artifact_id,
        raw_artifact_sha256=artifact_hash,
        raw_record_sequence=raw.record_sequence,
        raw_record_sha256=raw_record_hash,
        item_index=item_index,
        normalizer_version=session.capture_manifest.normalizer_version,
        normalized_schema_version=(
            NORMALIZED_SCHEMA_VERSION_V2
            if session.capture_manifest.normalizer_version == NORMALIZER_VERSION_V2
            else NORMALIZED_SCHEMA_VERSION
        ),
    )
    schema_version = (
        NORMALIZED_SCHEMA_VERSION_V2
        if session.capture_manifest.normalizer_version == NORMALIZER_VERSION_V2
        else NORMALIZED_SCHEMA_VERSION
    )
    normalized = NormalizedMarketRecord(
        normalized_schema_version=schema_version,
        normalizer_version=session.capture_manifest.normalizer_version,
        record_id=record_id,
        capture_session_id=raw.capture_session_id,
        product_scope=session.capture_manifest.product_scope,
        source_channel_or_method=raw.channel_or_method,
        instrument_id=instrument_id,
        raw_artifact_id=artifact_id,
        raw_artifact_sha256=artifact_hash,
        raw_record_sequence=raw.record_sequence,
        raw_record_sha256=raw_record_hash,
        raw_payload_sha256=raw.raw_payload_sha256,
        item_index=item_index,
        event_time=raw.event_time,
        published_time=raw.published_time,
        exchange_time=exchange_time if exchange_time is not None else raw.exchange_time,
        received_time=raw.received_time or raw.event_time,
        ingested_time=raw.ingested_time or raw.event_time,
        available_to_strategy_time=raw.available_to_strategy_time or raw.event_time,
        payload=payload,
    )
    object.__setattr__(normalized, "_causal_raw_record", raw)
    return normalized


def _instrument_messages(
    session: VerifiedSession, raw: Any, payload: Any
) -> list[NormalizedMarketRecord]:
    if not isinstance(payload, dict) or not isinstance(payload.get("result"), list):
        return []
    selected_instruments = set(session.capture_manifest.instrument_ids)
    records: list[NormalizedMarketRecord] = []
    for item_index, item in enumerate(payload["result"]):
        if (
            isinstance(item, dict)
            and _instrument_is_in_scope(item)
            and item["instrument_name"] in selected_instruments
        ):
            normalized = _instrument_payload(item)
            records.append(
                _make_record(
                    session,
                    raw,
                    normalized,
                    item_index=item_index,
                    instrument_id=normalized.instrument_id,
                )
            )
    return records


def _index_payload(data: Any) -> NormalizedIndexPrice | None:
    if not isinstance(data, dict):
        return None
    name = data.get("index_name")
    price = _decimal(data.get("index_price", data.get("price")))
    if not isinstance(name, str) or name != "btc_usdc" or price is None:
        return None
    return NormalizedIndexPrice(record_type="index_price", index_name=name, price=price)


def _greeks(data: dict[str, Any]) -> dict[str, Decimal | None]:
    greeks = _dict(data.get("greeks")) or {}
    return {name: _decimal(greeks.get(name)) for name in ("delta", "gamma", "theta", "vega", "rho")}


def _validate_websocket_frame_envelopes(session: VerifiedSession, *, required: bool) -> None:
    request_records = {
        record.record_sequence: record
        for record in session.records
        if record.lifecycle_kind == "PUBLIC_REQUEST_SENT"
    }
    frame_envelopes_present = any(
        record.lifecycle_kind == "WEBSOCKET_FRAME_ENVELOPE" for record in session.records
    )
    heartbeat_request_sequences = {
        record.record_sequence
        for record in request_records.values()
        if record.transport == "websocket" and record.channel_or_method == "public/test"
    }
    matched_heartbeat_request_sequences: set[int] = set()
    response_envelope_request_sequences: dict[int, int] = {}
    matched_response_envelope_sequences: set[int] = set()
    envelopes_by_payload: dict[
        tuple[str, str, str], list[tuple[RawCaptureRecord, datetime, bool, str | None]]
    ] = defaultdict(list)
    subscription_envelope_sequences: set[int] = set()

    def integer(details: dict[str, Any], name: str, *, minimum: int = 0) -> int:
        value = details.get(name)
        if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
            raise NormalizationError(f"WebSocket frame envelope has invalid {name}")
        return value

    def monotonic(details: dict[str, Any], name: str) -> float:
        value = details.get(name)
        if isinstance(value, bool) or not isinstance(value, (int, float, Decimal)):
            raise NormalizationError(f"WebSocket frame envelope is missing {name}")
        try:
            result = float(value)
        except (OverflowError, ValueError) as exc:
            raise NormalizationError(f"WebSocket frame envelope has invalid {name}") from exc
        if not math.isfinite(result) or result < 0:
            raise NormalizationError(f"WebSocket frame envelope has invalid {name}")
        return result

    for record in session.records:
        if record.lifecycle_kind != "WEBSOCKET_FRAME_ENVELOPE":
            continue
        try:
            payload = _strict_json(record.raw_payload_text)
            details = payload.get("details") if isinstance(payload, dict) else None
            if not isinstance(details, dict):
                raise NormalizationError("WebSocket frame envelope details are missing")
            if details.get("capture_stage") != "PRE_PARSE":
                raise NormalizationError("WebSocket frame envelope was not captured before parsing")
            if details.get("monotonic_clock_scope") != "capture_process_only":
                raise NormalizationError("WebSocket frame envelope clock scope is unverified")
            if details.get("frame_encoding") != "utf-8":
                raise NormalizationError("WebSocket frame envelope is not a UTF-8 text frame")

            received_bytes = integer(details, "frame_bytes_received")
            retained_bytes = integer(details, "frame_bytes_retained")
            prefix_limit = integer(details, "frame_prefix_limit_bytes", minimum=1)
            if retained_bytes > prefix_limit or retained_bytes != min(received_bytes, prefix_limit):
                raise NormalizationError("WebSocket frame envelope byte counts are inconsistent")
            encoded_prefix = details.get("frame_prefix_base64")
            if not isinstance(encoded_prefix, str):
                raise NormalizationError("WebSocket frame envelope prefix is missing")
            try:
                frame_bytes = base64.b64decode(encoded_prefix, validate=True)
            except (ValueError, TypeError) as exc:
                raise NormalizationError(
                    "WebSocket frame envelope prefix is not valid base64"
                ) from exc
            if len(frame_bytes) != retained_bytes:
                raise NormalizationError("WebSocket frame envelope retained-byte count is false")
            truncated = details.get("frame_truncated")
            if not isinstance(truncated, bool) or truncated != (retained_bytes < received_bytes):
                raise NormalizationError("WebSocket frame envelope truncation metadata is false")
            if truncated:
                raise NormalizationError("truncated WebSocket frame evidence cannot be normalized")
            frame_hash = details.get("frame_sha256")
            if not isinstance(frame_hash, str) or not _SHA256_HEX.fullmatch(frame_hash):
                raise NormalizationError("WebSocket frame envelope SHA-256 is missing or malformed")
            if hashlib.sha256(frame_bytes).hexdigest() != frame_hash:
                raise NormalizationError(
                    "WebSocket frame envelope SHA-256 does not match its bytes"
                )
            try:
                frame_text = frame_bytes.decode("utf-8", errors="strict")
            except UnicodeDecodeError as exc:
                raise NormalizationError("WebSocket frame envelope is not valid UTF-8") from exc
            try:
                message = _strict_json(frame_text)
            except (NormalizationError, RecursionError) as exc:
                raise NormalizationError(
                    "WebSocket frame envelope contains malformed JSON"
                ) from exc
            if not isinstance(message, dict):
                raise NormalizationError("WebSocket frame JSON must be an object")
            if message.get("jsonrpc") != "2.0":
                raise NormalizationError("WebSocket frame lacks the supported JSON-RPC version")

            request_id = integer(details, "subscription_request_id", minimum=1)
            request_sequence = integer(details, "subscription_request_record_sequence", minimum=1)
            request = request_records.get(request_sequence)
            if (
                request is None
                or request_sequence >= record.record_sequence
                or request.transport != "websocket"
                or request.channel_or_method != "public/subscribe"
                or request.continuity_id != record.continuity_id
                or request.connection_id != record.connection_id
            ):
                raise NormalizationError(
                    "WebSocket frame envelope subscription provenance is incomplete"
                )
            try:
                request_payload = _strict_json(request.raw_payload_text)
            except NormalizationError as exc:
                raise NormalizationError(
                    "WebSocket subscription request provenance is malformed"
                ) from exc
            if (
                not isinstance(request_payload, dict)
                or request_payload.get("id") != request_id
                or request_payload.get("method") != "public/subscribe"
            ):
                raise NormalizationError("WebSocket frame envelope request identity does not match")
            request_params = request_payload.get("params")
            request_channels = (
                request_params.get("channels") if isinstance(request_params, dict) else None
            )
            if not isinstance(request_channels, list) or not all(
                isinstance(channel, str) for channel in request_channels
            ):
                raise NormalizationError("WebSocket subscription request channels are incomplete")
            response_id = message.get("id")
            if response_id is not None and (
                isinstance(response_id, bool) or not isinstance(response_id, int)
            ):
                raise NormalizationError("WebSocket frame response id is malformed")

            received_at_text = details.get("received_at_utc")
            if not isinstance(received_at_text, str):
                raise NormalizationError("WebSocket frame envelope receipt time is missing")
            try:
                received_at = require_utc(
                    datetime.fromisoformat(received_at_text), "received_at_utc"
                )
            except (TypeError, ValueError) as exc:
                raise NormalizationError(
                    "WebSocket frame envelope receipt time is invalid"
                ) from exc
            send_started = monotonic(details, "subscription_send_started_monotonic_seconds")
            send_completed = monotonic(details, "subscription_send_completed_monotonic_seconds")
            received_monotonic = monotonic(details, "received_monotonic_seconds")
            if not send_started <= send_completed <= received_monotonic:
                raise NormalizationError("WebSocket frame envelope timing bracket is contradictory")

            response_contexts = details.get("response_request_contexts", [])
            if not isinstance(response_contexts, list):
                raise NormalizationError("WebSocket response request contexts are malformed")
            response_request_sequences: dict[int, int] = {}
            for context in response_contexts:
                if not isinstance(context, dict):
                    raise NormalizationError("WebSocket response request context is malformed")
                context_request_id = integer(context, "request_id", minimum=1)
                context_sequence = integer(context, "request_record_sequence", minimum=1)
                context_method = context.get("request_method")
                context_request = request_records.get(context_sequence)
                if (
                    context_method != "public/test"
                    or context_request is None
                    or context_sequence >= record.record_sequence
                    or context_request.transport != "websocket"
                    or context_request.channel_or_method != context_method
                    or context_request.continuity_id != record.continuity_id
                    or context_request.connection_id != record.connection_id
                    or context_request.record_sequence != context_sequence
                ):
                    raise NormalizationError("WebSocket response request provenance is incomplete")
                try:
                    context_payload = _strict_json(context_request.raw_payload_text)
                except NormalizationError as exc:
                    raise NormalizationError(
                        "WebSocket response request provenance is malformed"
                    ) from exc
                if (
                    not isinstance(context_payload, dict)
                    or context_payload.get("jsonrpc") != "2.0"
                    or context_payload.get("id") != context_request_id
                    or context_payload.get("method") != context_method
                ):
                    raise NormalizationError("WebSocket response request identity does not match")
                context_started = monotonic(context, "send_started_monotonic_seconds")
                context_completed = monotonic(context, "send_completed_monotonic_seconds")
                if not context_started <= context_completed <= received_monotonic:
                    raise NormalizationError(
                        "WebSocket response request timing bracket is contradictory"
                    )
                if context_request_id in response_request_sequences:
                    raise NormalizationError("WebSocket response request id is ambiguous")
                response_request_sequences[context_request_id] = context_sequence

            if response_id is not None and response_id != request_id:
                if response_id not in response_request_sequences:
                    raise NormalizationError(
                        "WebSocket frame response id does not match its request"
                    )
                response_request_sequence = response_request_sequences[response_id]
                matched_heartbeat_request_sequences.add(response_request_sequence)
                response_envelope_request_sequences[record.record_sequence] = (
                    response_request_sequence
                )

            payload_key = (record.continuity_id, record.connection_id or "", frame_text)
            is_subscription = message.get("method") == "subscription"
            subscription_channel: str | None = None
            if is_subscription:
                params = message.get("params")
                channel = params.get("channel") if isinstance(params, dict) else None
                if not isinstance(channel, str) or channel not in request_channels:
                    raise NormalizationError("WebSocket subscription frame is outside its request")
                subscription_channel = channel
                subscription_envelope_sequences.add(record.record_sequence)
            envelopes_by_payload[payload_key].append(
                (record, received_at, is_subscription, subscription_channel)
            )
        except NormalizationError:
            raise

    if required and not any(
        record.lifecycle_kind == "WEBSOCKET_FRAME_ENVELOPE" for record in session.records
    ):
        raise NormalizationError("mainline public capture is missing WebSocket frame envelopes")
    if required and any(
        record.lifecycle_kind
        in {"WEBSOCKET_FRAME_LIMIT_REJECTED", "PUBLIC_INTEGRATION_BLOCKED_EXTERNAL"}
        for record in session.records
    ):
        raise NormalizationError("incomplete public capture evidence cannot be normalized")
    has_subscription_envelope = bool(subscription_envelope_sequences)

    for market_record in session.records:
        if market_record.record_type != "market_data" or market_record.transport != "websocket":
            continue
        payload_key = (
            market_record.continuity_id,
            market_record.connection_id or "",
            market_record.raw_payload_text,
        )
        matching = envelopes_by_payload.get(payload_key)
        if not matching:
            if required or envelopes_by_payload:
                raise NormalizationError(
                    "WebSocket market record is missing its raw frame envelope"
                )
            continue
        envelope, received_at, is_subscription, subscription_channel = matching.pop(0)
        if envelope.record_sequence >= market_record.record_sequence:
            raise NormalizationError("WebSocket frame envelope followed its market record")
        if market_record.received_time != received_at:
            raise NormalizationError("WebSocket frame and market receipt times disagree")
        if is_subscription:
            if market_record.channel_or_method != subscription_channel:
                raise NormalizationError("WebSocket frame and market channel identities disagree")
            subscription_envelope_sequences.discard(envelope.record_sequence)
        if envelope.record_sequence in response_envelope_request_sequences:
            if market_record.channel_or_method != "public/test":
                raise NormalizationError(
                    "WebSocket heartbeat response frame and market method disagree"
                )
            matched_response_envelope_sequences.add(envelope.record_sequence)

    if subscription_envelope_sequences:
        raise NormalizationError("subscription response lacks its corresponding market record")
    if response_envelope_request_sequences.keys() - matched_response_envelope_sequences:
        raise NormalizationError("heartbeat response frame lacks its corresponding market record")
    if frame_envelopes_present and heartbeat_request_sequences != (
        matched_heartbeat_request_sequences
    ):
        raise NormalizationError("heartbeat test request lacks complete response evidence")
    if required and not has_subscription_envelope:
        raise NormalizationError("mainline public capture has no subscription response evidence")


def iter_normalized_records(
    session: VerifiedSession,
    *,
    validate_raw_order: bool = True,
    require_websocket_frame_envelopes: bool = False,
) -> Any:
    if validate_raw_order:
        validate_causal_order(session.records)
    if len(session.records) > 1 or require_websocket_frame_envelopes:
        _validate_websocket_frame_envelopes(
            session,
            required=require_websocket_frame_envelopes,
        )
    for raw in session.records:
        if raw.record_type != "market_data":
            if raw.lifecycle_kind == "WEBSOCKET_FRAME_ENVELOPE":
                continue
            lifecycle_payload = _strict_json(raw.raw_payload_text)
            details = (
                lifecycle_payload.get("details", {}) if isinstance(lifecycle_payload, dict) else {}
            )
            if isinstance(lifecycle_payload, dict) and "details" not in lifecycle_payload:
                details = lifecycle_payload
            yield (
                _make_record(
                    session,
                    raw,
                    NormalizedCaptureEvent(
                        record_type="capture_event",
                        lifecycle_kind=raw.lifecycle_kind or "UNKNOWN",
                        continuity_id=raw.continuity_id,
                        connection_id=raw.connection_id,
                        instrument_id=raw.instrument_id,
                        gap_class=raw.gap_class,
                        gap_first_missing_id=raw.gap_first_missing_id,
                        gap_last_missing_id=raw.gap_last_missing_id,
                        details_json=canonical_json(_json_detail_values(details)),
                    ),
                    instrument_id=raw.instrument_id,
                )
            )
            continue
        payload = _strict_json(raw.raw_payload_text)
        data = _data_from_message(payload)
        if raw.channel_or_method == "public/get_instruments":
            yield from _instrument_messages(session, raw, payload)
            continue
        if raw.channel_or_method == "public/get_index_price":
            result_payload = _index_payload(data)
            if result_payload is not None:
                yield (_make_record(session, raw, result_payload))
            continue
        if raw.channel_or_method.startswith("deribit_price_index."):
            result_payload = _index_payload(data)
            if result_payload is not None:
                yield (_make_record(session, raw, result_payload))
            continue
        if raw.channel_or_method.startswith("book."):
            if raw.instrument_id is None or not raw.instrument_id.startswith("BTC_USDC-"):
                continue
            channel_parts = raw.channel_or_method.split(".")
            grouped_channel = len(channel_parts) == 5
            body = _dict(data)
            if body is None:
                raise NormalizationError("grouped order-book payload must be an object")
            if "bids" not in body or "asks" not in body:
                raise NormalizationError("grouped order-book payload requires bids and asks")
            if not isinstance(body["bids"], list) or not isinstance(body["asks"], list):
                raise NormalizationError("grouped order-book bids and asks must be lists")
            body_name = body.get("instrument_name")
            if grouped_channel and body_name != raw.instrument_id:
                raise NormalizationError(
                    "grouped order-book payload requires matching instrument_name"
                )
            if (
                not grouped_channel
                and isinstance(body_name, str)
                and body_name != raw.instrument_id
            ):
                raise NormalizationError("book payload instrument does not match its channel")
            change_id = body.get("change_id")
            previous_change_id = body.get("prev_change_id")
            if grouped_channel:
                if isinstance(change_id, bool) or not isinstance(change_id, int) or change_id < 0:
                    raise NormalizationError(
                        "grouped order-book payload requires integer change_id"
                    )
                if "timestamp" in body and (
                    isinstance(body["timestamp"], bool)
                    or not isinstance(body["timestamp"], int)
                    or body["timestamp"] < 0
                ):
                    raise NormalizationError(
                        "grouped order-book timestamp must be a nonnegative integer when present"
                    )
                if "prev_change_id" in body and (
                    isinstance(previous_change_id, bool)
                    or not isinstance(previous_change_id, int)
                    or previous_change_id < 0
                ):
                    raise NormalizationError(
                        "grouped order-book prev_change_id must be a nonnegative integer"
                    )
            change_id = (
                change_id
                if isinstance(change_id, int) and not isinstance(change_id, bool)
                else None
            )
            previous_change_id = (
                previous_change_id
                if isinstance(previous_change_id, int) and not isinstance(previous_change_id, bool)
                else None
            )
            bids = _levels(body["bids"], allow_action_rows=not grouped_channel)
            asks = _levels(body["asks"], allow_action_rows=not grouped_channel)
            if grouped_channel:
                try:
                    requested_depth = int(channel_parts[3])
                except ValueError as exc:
                    raise NormalizationError(
                        "grouped order-book channel has invalid depth"
                    ) from exc
                for label, side in (("bids", bids), ("asks", asks)):
                    if len(side) > requested_depth:
                        raise NormalizationError(
                            f"grouped order-book {label} exceeds its channel depth"
                        )
                    if len({level.price for level in side}) != len(side):
                        raise NormalizationError(
                            f"grouped order-book {label} contains duplicate price levels"
                        )
            if is_allowlisted_option_id(raw.instrument_id):
                book: NormalizedOptionBook | NormalizedFutureBook = NormalizedOptionBook(
                    record_type="option_book",
                    instrument_id=raw.instrument_id,
                    bids=bids,
                    asks=asks,
                    change_id=change_id,
                    prev_change_id=previous_change_id,
                )
            elif session.capture_manifest.product_scope == DERIVATIVE_PRODUCT_SCOPE:
                book = NormalizedFutureBook(
                    record_type="future_book",
                    instrument_id=raw.instrument_id,
                    bids=bids,
                    asks=asks,
                    change_id=change_id,
                    prev_change_id=previous_change_id,
                )
            else:
                continue
            yield (_make_record(session, raw, book, instrument_id=raw.instrument_id))
            continue
        if raw.channel_or_method.startswith("instrument.state."):
            body = _dict(data)
            if body is None:
                continue
            name = body.get("instrument_name")
            state = body.get("state")
            if (
                not isinstance(name, str)
                or name != raw.instrument_id
                or not isinstance(state, str)
                or not state
            ):
                continue
            timestamp = body.get("timestamp")
            state_record = NormalizedInstrumentState(
                record_type="instrument_state",
                instrument_id=name,
                state=state,
                venue_timestamp_utc=(
                    utc_from_epoch_ms(timestamp)
                    if isinstance(timestamp, int) and not isinstance(timestamp, bool)
                    else None
                ),
            )
            yield (_make_record(session, raw, state_record, instrument_id=name))
            continue
        if raw.channel_or_method.startswith("ticker."):
            body = _dict(data)
            if body is None:
                continue
            name = body.get("instrument_name") or raw.instrument_id
            if not isinstance(name, str) or name != raw.instrument_id:
                continue
            if name == "BTC_USDC-PERPETUAL":
                state = NormalizedFuturePerpState(
                    record_type="future_perp_state",
                    instrument_id=name,
                    best_bid_price=_decimal(body.get("best_bid_price")),
                    best_ask_price=_decimal(body.get("best_ask_price")),
                    mark_price=_decimal(body.get("mark_price")),
                    last_price=_decimal(body.get("last_price")),
                    index_price=_decimal(body.get("index_price")),
                    current_funding=_decimal(body.get("current_funding")),
                    funding_8h=_decimal(body.get("funding_8h")),
                    funding_interest=_decimal(body.get("interest_value")),
                )
                yield (_make_record(session, raw, state, instrument_id=name))
                continue
            if not is_allowlisted_instrument_id(name):
                continue
            if is_allowlisted_future_id(name):
                state = NormalizedFuturePerpState(
                    record_type="future_perp_state",
                    instrument_id=name,
                    best_bid_price=_decimal(body.get("best_bid_price")),
                    best_ask_price=_decimal(body.get("best_ask_price")),
                    mark_price=_decimal(body.get("mark_price")),
                    last_price=_decimal(body.get("last_price")),
                    index_price=_decimal(body.get("index_price")),
                )
                yield (_make_record(session, raw, state, instrument_id=name))
                continue
            if not is_allowlisted_option_id(name):
                continue
            ticker_values = _greeks(body)
            ticker = NormalizedOptionTicker(
                record_type="option_ticker",
                instrument_id=name,
                best_bid_price=_decimal(body.get("best_bid_price")),
                best_bid_amount=_decimal(body.get("best_bid_amount")),
                best_ask_price=_decimal(body.get("best_ask_price")),
                best_ask_amount=_decimal(body.get("best_ask_amount")),
                mark_price=_decimal(body.get("mark_price")),
                last_price=_decimal(body.get("last_price")),
                index_price=_decimal(body.get("index_price")),
                underlying_price=_decimal(body.get("underlying_price")),
                bid_iv=_decimal(body.get("bid_iv")),
                ask_iv=_decimal(body.get("ask_iv")),
                mark_iv=_decimal(body.get("mark_iv")),
                delta=ticker_values["delta"],
                gamma=ticker_values["gamma"],
                theta=ticker_values["theta"],
                vega=ticker_values["vega"],
                rho=ticker_values["rho"],
            )
            yield (_make_record(session, raw, ticker, instrument_id=name))
            continue
        if raw.channel_or_method.startswith("perpetual."):
            body = _dict(data)
            if body is None or raw.instrument_id != "BTC_USDC-PERPETUAL":
                continue
            body_name = body.get("instrument_name")
            if isinstance(body_name, str) and body_name != raw.instrument_id:
                raise NormalizationError("perpetual payload instrument does not match its channel")
            yield (
                _make_record(
                    session,
                    raw,
                    NormalizedFunding(
                        record_type="funding",
                        instrument_id=raw.instrument_id,
                        interest=_decimal(body.get("interest")),
                        index_price=_decimal(body.get("index_price")),
                    ),
                    instrument_id=raw.instrument_id,
                )
            )
            continue
        if raw.channel_or_method.startswith("trades."):
            trades = data if isinstance(data, list) else [data]
            for item_index, trade_data in enumerate(trades):
                trade = _dict(trade_data)
                if trade is None:
                    continue
                name = trade.get("instrument_name")
                if not isinstance(name, str) or not is_allowlisted_instrument_id(name):
                    continue
                if name != raw.instrument_id:
                    raise NormalizationError("trade payload instrument does not match its channel")
                price = _decimal(trade.get("price"))
                amount = _decimal(trade.get("amount"))
                if price is None or amount is None:
                    raise NormalizationError("trade price and amount are required")
                normalized_trade = NormalizedTrade(
                    record_type="trade",
                    instrument_id=name,
                    trade_id=trade.get("trade_id")
                    if isinstance(trade.get("trade_id"), str)
                    else None,
                    trade_sequence=trade.get("trade_seq")
                    if isinstance(trade.get("trade_seq"), int)
                    and not isinstance(trade.get("trade_seq"), bool)
                    else None,
                    direction=trade.get("direction")
                    if isinstance(trade.get("direction"), str)
                    else None,
                    price=price,
                    amount=amount,
                    contracts=_decimal(trade.get("contracts")),
                    index_price=_decimal(trade.get("index_price")),
                    mark_price=_decimal(trade.get("mark_price")),
                    implied_volatility=_decimal(trade.get("iv")),
                    item_index=item_index,
                )
                yield (
                    _make_record(
                        session,
                        raw,
                        normalized_trade,
                        item_index=item_index,
                        instrument_id=name,
                        exchange_time=(
                            utc_from_epoch_ms(trade["timestamp"])
                            if isinstance(trade.get("timestamp"), int)
                            and not isinstance(trade.get("timestamp"), bool)
                            else None
                        ),
                    )
                )
            continue
        if raw.channel_or_method == "platform_state":
            body = _dict(data)
            if body is not None:
                details = {
                    key: value
                    for key, value in body.items()
                    if isinstance(value, (str, int, bool)) or value is None
                }
                yield (
                    _make_record(
                        session,
                        raw,
                        NormalizedVenueStatus(
                            record_type="venue_status",
                            status=body.get("state")
                            if isinstance(body.get("state"), str)
                            else None,
                            locked=body.get("locked")
                            if isinstance(body.get("locked"), bool)
                            else None,
                            details=details,
                        ),
                    )
                )


def normalize_verified_session(
    session: VerifiedSession,
    *,
    validate_raw_order: bool = True,
    require_websocket_frame_envelopes: bool = False,
) -> tuple[NormalizedMarketRecord, ...]:
    """Materialize normalized records for callers that explicitly require a tuple."""
    return tuple(
        iter_normalized_records(
            session,
            validate_raw_order=validate_raw_order,
            require_websocket_frame_envelopes=require_websocket_frame_envelopes,
        )
    )


def normalized_bytes(records: tuple[NormalizedMarketRecord, ...]) -> bytes:
    return b"".join((canonical_json(record) + "\n").encode("utf-8") for record in records)


@dataclass(frozen=True, slots=True)
class ReplaySourceBuildProgress:
    """Monotonic in-process checkpoints while a verified replay source is built."""

    checkpoint_sequence: int
    phase: Literal[
        "SOURCE_METADATA",
        "SOURCE_VERIFY",
        "SPOOL_BUILD",
        "SOURCE_CACHE_HIT",
        "SOURCE_BUILD_COMPLETE",
    ]
    artifact_name: str | None
    source_bytes_read: int
    source_record_visits: int
    normalized_records_emitted: int
    spool_bytes_written: int


def _final_manifest(
    directory: Path,
    base: CaptureManifest,
    records: tuple[NormalizedMarketRecord, ...],
    normalized_sha256: str,
) -> CaptureManifest:
    raw_manifest_bytes = (directory / "capture-manifest.json").read_bytes()
    counts: dict[str, int] = {}
    for record in records:
        kind = record.payload.record_type
        counts[kind] = counts.get(kind, 0) + 1
    values = base.model_dump(mode="python")
    values.pop("manifest_sha256")
    values["raw_artifacts"] = base.raw_artifacts
    values["finalization_metadata"] = base.finalization_metadata
    values.update(
        normalized_record_count=len(records),
        normalized_counts_by_type=dict(sorted(counts.items())),
        normalized_artifact_id="normalized-records",
        normalized_artifact_sha256=normalized_sha256,
        raw_capture_manifest_sha256=hashlib.sha256(raw_manifest_bytes).hexdigest(),
    )
    draft = CaptureManifest.model_construct(**values, manifest_sha256="0" * 64)
    digest = sha256_text(canonical_json(draft.canonical_payload(include_hash=False)))
    return CaptureManifest(**values, manifest_sha256=digest)


@dataclass(frozen=True, slots=True)
class StreamingNormalizationSummary:
    normalized_record_count: int
    normalized_counts_by_type: dict[str, int]
    instrument_ids_by_type: dict[str, tuple[str, ...]]
    normalized_sha256: str


def _verified_artifact_records(
    directory: Path, manifest: CaptureManifest, artifact: Any
) -> tuple[RawCaptureRecord, ...]:
    path = directory / artifact.file_name
    try:
        stored_content = path.read_bytes()
    except OSError as exc:
        raise CaptureIntegrityError(f"cannot read raw chunk {artifact.file_name}: {exc}") from exc
    if hashlib.sha256(stored_content).hexdigest() != artifact.sha256:
        raise CaptureIntegrityError(f"raw artifact hash mismatch: {artifact.file_name}")
    records: list[RawCaptureRecord] = []
    try:
        for line_number, line in enumerate(iter_raw_capture_artifact_lines(path), start=1):
            if not line.endswith(b"\n"):
                raise CaptureIntegrityError(
                    f"sealed raw chunk {artifact.file_name} is truncated"
                )
            body = line[:-1]
            try:
                json.loads(
                    body.decode("utf-8"),
                    object_pairs_hook=_strict_object,
                    parse_constant=_reject_json_constant,
                )
                record = RawCaptureRecord.model_validate_json(body)
            except (
                UnicodeError,
                json.JSONDecodeError,
                ValidationError,
                CaptureIntegrityError,
            ) as exc:
                raise CaptureIntegrityError(
                    f"invalid raw record in {artifact.file_name} line {line_number}: {exc}"
                ) from exc
            expected_sequence = artifact.first_record_sequence + line_number - 1
            if (
                canonical_json(record).encode("utf-8") + b"\n" != line
                or record.capture_session_id != manifest.capture_session_id
                or record.record_sequence != expected_sequence
            ):
                raise CaptureIntegrityError(
                    "raw record identity or canonical form mismatch in "
                    f"{artifact.file_name}:{line_number}"
                )
            records.append(record)
    except (OSError, EOFError, zlib.error) as exc:
        raise CaptureIntegrityError(
            f"cannot decode raw chunk {artifact.file_name}: {exc}"
        ) from exc
    if (
        len(records) != artifact.record_count
        or not records
        or records[0].record_sequence != artifact.first_record_sequence
        or records[-1].record_sequence != artifact.last_record_sequence
    ):
        raise CaptureIntegrityError(
            f"record count or sequence bounds mismatch in {artifact.file_name}"
        )
    return tuple(records)


def _chunk_normalized_records(
    directory: Path,
    manifest: CaptureManifest,
    resource_callback: Callable[[], str | None] | None = None,
) -> Any:
    for artifact in manifest.raw_artifacts:
        if resource_callback is not None:
            resource_failure = resource_callback()
            if resource_failure is not None:
                raise CaptureIntegrityError(
                    f"resource guard stopped chunk normalization: {resource_failure}"
                )
        raw_records = _verified_artifact_records(directory, manifest, artifact)
        session = VerifiedSession(
            directory=directory,
            capture_manifest=manifest,
            records=raw_records,
            artifact_hash_by_sequence={
                record.record_sequence: (artifact.artifact_id, artifact.sha256)
                for record in raw_records
            },
        )
        yield from iter_normalized_records(session, validate_raw_order=False)


def _final_manifest_from_counts(
    directory: Path,
    base: CaptureManifest,
    *,
    record_count: int,
    counts_by_type: dict[str, int],
    normalized_sha256: str,
) -> CaptureManifest:
    raw_manifest_bytes = (directory / "capture-manifest.json").read_bytes()
    values = base.model_dump(mode="python")
    values.pop("manifest_sha256")
    values["raw_artifacts"] = base.raw_artifacts
    values["finalization_metadata"] = base.finalization_metadata
    values.update(
        normalized_record_count=record_count,
        normalized_counts_by_type=dict(sorted(counts_by_type.items())),
        normalized_artifact_id="normalized-records",
        normalized_artifact_sha256=normalized_sha256,
        raw_capture_manifest_sha256=hashlib.sha256(raw_manifest_bytes).hexdigest(),
    )
    draft = CaptureManifest.model_construct(**values, manifest_sha256="0" * 64)
    digest = sha256_text(canonical_json(draft.canonical_payload(include_hash=False)))
    return CaptureManifest(**values, manifest_sha256=digest)


def normalize_session_streaming(
    directory: Path,
    *,
    resource_callback: Callable[[], str | None] | None = None,
    max_output_bytes: int | None = None,
    cap_ledger: Any | None = None,
) -> StreamingNormalizationSummary:
    """Normalize a sealed session in raw-chunk-sized batches with incremental output hashing."""
    if max_output_bytes is not None and (
        isinstance(max_output_bytes, bool)
        or not isinstance(max_output_bytes, int)
        or max_output_bytes < 1
    ):
        raise ValueError("normalized output byte limit must be a positive integer")
    raw_summary = verify_raw_session_stream(directory, resource_callback=resource_callback)
    manifest = raw_summary.capture_manifest
    normalized_path = raw_summary.directory / "normalized.jsonl"
    final_manifest_path = raw_summary.directory / "session-manifest.json"
    temporary_path = raw_summary.directory / "normalized.jsonl.tmp"
    if normalized_path.exists() or final_manifest_path.exists() or temporary_path.exists():
        raise CaptureIntegrityError("refusing to replace an existing normalized session artifact")
    digest = hashlib.sha256()
    counts: dict[str, int] = {}
    instruments: dict[str, set[str]] = {}
    count = 0
    bytes_written = 0
    published_normalized = False
    normalized_cap_decision = None
    manifest_cap_decision = None
    market_manifest_cap_decision = None
    try:
        with temporary_path.open("xb") as stream:
            for record in _chunk_normalized_records(
                raw_summary.directory, manifest, resource_callback
            ):
                line = (canonical_json(record) + "\n").encode("utf-8")
                if max_output_bytes is not None and bytes_written + len(line) > max_output_bytes:
                    raise CaptureIntegrityError("normalized output exceeded its hard byte limit")
                if cap_ledger is not None:
                    normalized_cap_decision = cap_ledger.propose(
                        "normalized_market_bytes", bytes_written + len(line)
                    )
                    if normalized_cap_decision.decision != "ALLOW":
                        raise CaptureIntegrityError(
                            "CAPTURE_PROFILE_CAP_EXCEEDED: "
                            + (
                                normalized_cap_decision.failure_reason
                                or "normalized output exceeds its S2 profile cap"
                            )
                        )
                stream.write(line)
                digest.update(line)
                kind = record.payload.record_type
                counts[kind] = counts.get(kind, 0) + 1
                instrument_id = getattr(record.payload, "instrument_id", None)
                if isinstance(instrument_id, str):
                    instruments.setdefault(kind, set()).add(instrument_id)
                count += 1
                bytes_written += len(line)
            stream.flush()
            os.fsync(stream.fileno())
        normalized_hash = digest.hexdigest()
        final_manifest = _final_manifest_from_counts(
            raw_summary.directory,
            manifest,
            record_count=count,
            counts_by_type=counts,
            normalized_sha256=normalized_hash,
        )
        final_manifest_bytes = (canonical_json(final_manifest) + "\n").encode("utf-8")
        if cap_ledger is not None:
            manifest_cap_decision = cap_ledger.propose(
                "manifests_and_receipts_bytes", len(final_manifest_bytes)
            )
            market_manifest_cap_decision = cap_ledger.propose(
                "market_manifest_receipts_bytes", len(final_manifest_bytes)
            )
            if any(
                decision.decision != "ALLOW"
                for decision in (manifest_cap_decision, market_manifest_cap_decision)
            ):
                raise CaptureIntegrityError(
                    "CAPTURE_PROFILE_CAP_EXCEEDED: "
                    + (
                        manifest_cap_decision.failure_reason
                        if manifest_cap_decision.decision != "ALLOW"
                        else market_manifest_cap_decision.failure_reason or "manifest cap exceeded"
                    )
                )
        os.rename(temporary_path, normalized_path)
        published_normalized = True
        _atomic_create(final_manifest_path, final_manifest_bytes)
        if cap_ledger is not None:
            if normalized_cap_decision is not None:
                cap_ledger.commit(normalized_cap_decision)
            if manifest_cap_decision is not None:
                cap_ledger.commit(manifest_cap_decision)
            if market_manifest_cap_decision is not None:
                cap_ledger.commit(market_manifest_cap_decision)
    except Exception:
        temporary_path.unlink(missing_ok=True)
        if published_normalized:
            normalized_path.unlink(missing_ok=True)
            final_manifest_path.unlink(missing_ok=True)
        raise
    return StreamingNormalizationSummary(
        normalized_record_count=count,
        normalized_counts_by_type=dict(sorted(counts.items())),
        instrument_ids_by_type={
            kind: tuple(sorted(values)) for kind, values in sorted(instruments.items())
        },
        normalized_sha256=normalized_hash,
    )


def verify_normalized_session_streaming(
    directory: Path,
    *,
    replay_runs: int = 2,
    resource_callback: Callable[[], str | None] | None = None,
    max_output_bytes: int | None = None,
) -> StreamingNormalizationSummary:
    """Verify normalized lineage and reproduce exact bytes in bounded independent replays."""
    if isinstance(replay_runs, bool) or replay_runs < 1 or replay_runs > 2:
        raise ValueError("streaming replay count must be one or two")
    if max_output_bytes is not None and (
        isinstance(max_output_bytes, bool)
        or not isinstance(max_output_bytes, int)
        or max_output_bytes < 1
    ):
        raise ValueError("normalized output byte limit must be a positive integer")
    raw_summary = verify_raw_session_stream(directory, resource_callback=resource_callback)
    raw_manifest_path = raw_summary.directory / "capture-manifest.json"
    raw_manifest_sha = hashlib.sha256(raw_manifest_path.read_bytes()).hexdigest()
    final_manifest_path = raw_summary.directory / "session-manifest.json"
    if not final_manifest_path.exists():
        raise CaptureIntegrityError("session has no finalized normalized manifest")
    try:
        final_manifest = CaptureManifest.model_validate_json(final_manifest_path.read_bytes())
    except (OSError, ValidationError) as exc:
        raise CaptureIntegrityError(f"session manifest failed validation: {exc}") from exc
    if (
        final_manifest.capture_session_id != raw_summary.capture_manifest.capture_session_id
        or final_manifest.raw_capture_manifest_sha256 != raw_manifest_sha
        or final_manifest.raw_artifacts != raw_summary.capture_manifest.raw_artifacts
        or final_manifest.capture_config_hash != raw_summary.capture_manifest.capture_config_hash
        or final_manifest.normalized_artifact_id != "normalized-records"
        or final_manifest.normalized_artifact_sha256 is None
    ):
        raise CaptureIntegrityError("final manifest changes or omits sealed session identity")

    normalized_path = raw_summary.directory / "normalized.jsonl"
    if max_output_bytes is not None and normalized_path.stat().st_size > max_output_bytes:
        raise CaptureIntegrityError("normalized artifact exceeds its hard byte limit")
    first_summary: StreamingNormalizationSummary | None = None
    previous_digest: str | None = None
    for _ in range(replay_runs):
        digest = hashlib.sha256()
        counts: dict[str, int] = {}
        instruments: dict[str, set[str]] = {}
        count = 0
        replay_bytes = 0
        try:
            with normalized_path.open("rb") as stored:
                for record in _chunk_normalized_records(
                    raw_summary.directory, raw_summary.capture_manifest, resource_callback
                ):
                    expected = (canonical_json(record) + "\n").encode("utf-8")
                    if (
                        max_output_bytes is not None
                        and replay_bytes + len(expected) > max_output_bytes
                    ):
                        raise CaptureIntegrityError("streaming replay exceeded its hard byte limit")
                    observed = stored.readline()
                    if observed != expected:
                        raise CaptureIntegrityError(
                            "stored normalized data differs from deterministic streaming replay"
                        )
                    digest.update(observed)
                    kind = record.payload.record_type
                    counts[kind] = counts.get(kind, 0) + 1
                    instrument_id = getattr(record.payload, "instrument_id", None)
                    if isinstance(instrument_id, str):
                        instruments.setdefault(kind, set()).add(instrument_id)
                    count += 1
                    replay_bytes += len(expected)
                if stored.readline():
                    raise CaptureIntegrityError("normalized artifact has extra trailing records")
        except OSError as exc:
            raise CaptureIntegrityError(f"cannot read normalized artifact: {exc}") from exc
        replay_digest = digest.hexdigest()
        if (
            replay_digest != final_manifest.normalized_artifact_sha256
            or count != final_manifest.normalized_record_count
            or dict(sorted(counts.items())) != final_manifest.normalized_counts_by_type
        ):
            raise CaptureIntegrityError("normalized manifest count, type summary, or hash mismatch")
        if previous_digest is not None and replay_digest != previous_digest:
            raise CaptureIntegrityError("independent streaming replays are not deterministic")
        previous_digest = replay_digest
        if first_summary is None:
            first_summary = StreamingNormalizationSummary(
                normalized_record_count=count,
                normalized_counts_by_type=dict(sorted(counts.items())),
                instrument_ids_by_type={
                    kind: tuple(sorted(values)) for kind, values in sorted(instruments.items())
                },
                normalized_sha256=replay_digest,
            )
    if first_summary is None:
        raise CaptureIntegrityError("no normalized replay was executed")
    return first_summary


def normalize_session(
    directory: Path, *, require_websocket_frame_envelopes: bool = False
) -> tuple[NormalizedMarketRecord, ...]:
    session = verify_raw_session(directory)
    records = normalize_verified_session(
        session,
        require_websocket_frame_envelopes=require_websocket_frame_envelopes,
    )
    content = normalized_bytes(records)
    if not records:
        return records
    normalized_path = session.directory / "normalized.jsonl"
    if normalized_path.exists():
        if normalized_path.read_bytes() != content:
            raise CaptureIntegrityError("refusing to replace different normalized output")
    else:
        _atomic_create(normalized_path, content)
    final_manifest = _final_manifest(
        session.directory,
        session.capture_manifest,
        records,
        hashlib.sha256(content).hexdigest(),
    )
    manifest_bytes = (canonical_json(final_manifest) + "\n").encode("utf-8")
    final_manifest_path = session.directory / "session-manifest.json"
    if final_manifest_path.exists():
        if final_manifest_path.read_bytes() != manifest_bytes:
            raise CaptureIntegrityError("refusing to replace a different session manifest")
    else:
        _atomic_create(final_manifest_path, manifest_bytes)
    return records


def verify_normalized_session(directory: Path) -> tuple[NormalizedMarketRecord, ...]:
    session = verify_raw_session(directory)
    manifest = load_session_manifest(directory)
    if manifest.normalized_artifact_id is None:
        raise CaptureIntegrityError("session has no finalized normalized artifact")
    path = session.directory / "normalized.jsonl"
    data = path.read_bytes()
    if data and not data.endswith(b"\n"):
        raise CaptureIntegrityError("normalized artifact is truncated")
    records: list[NormalizedMarketRecord] = []
    for line_no, line in enumerate(data.splitlines(), start=1):
        try:
            _read_json_line(line)
            records.append(NormalizedMarketRecord.model_validate_json(line))
        except (ValidationError, CaptureIntegrityError) as exc:
            raise CaptureIntegrityError(
                f"invalid normalized record at line {line_no}: {exc}"
            ) from exc
    if len(records) != manifest.normalized_record_count:
        raise CaptureIntegrityError("normalized record count does not match session manifest")
    if hashlib.sha256(data).hexdigest() != manifest.normalized_artifact_sha256:
        raise CaptureIntegrityError("normalized artifact hash does not match session manifest")
    counts: dict[str, int] = {}
    for record in records:
        counts[record.payload.record_type] = counts.get(record.payload.record_type, 0) + 1
        raw = session.records[record.raw_record_sequence - 1]
        if record.raw_record_sha256 != sha256_text(canonical_json(raw)):
            raise CaptureIntegrityError("normalized record references the wrong raw record")
        artifact = session.artifact_hash_by_sequence.get(record.raw_record_sequence)
        if artifact != (record.raw_artifact_id, record.raw_artifact_sha256):
            raise CaptureIntegrityError("normalized record references the wrong raw artifact")
    if dict(sorted(counts.items())) != manifest.normalized_counts_by_type:
        raise CaptureIntegrityError("normalized type counts do not match session manifest")
    replayed = normalize_verified_session(session)
    deterministic = normalized_bytes(replayed)
    if deterministic != data:
        raise CaptureIntegrityError("normalization replay is not deterministic")
    return replayed


def _read_json_line(line: bytes) -> Any:
    def unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in pairs:
            if key in result:
                raise CaptureIntegrityError(f"duplicate normalized JSON key: {key}")
            result[key] = value
        return result

    try:
        return json.loads(line.decode("utf-8"), object_pairs_hook=unique)
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise CaptureIntegrityError(f"normalized output is not valid JSON: {exc}") from exc


class NoMarketDataYet(RuntimeError):
    """Raised when a replay has not consumed any verified raw record."""


class ReplayCursorValidationError(ValueError):
    """Raised when a view was not issued by this verified replay instance."""


@dataclass(frozen=True, slots=True)
class ReplayStep:
    raw_record: RawCaptureRecord
    normalized_records: tuple[NormalizedMarketRecord, ...]


@dataclass(frozen=True, slots=True)
class ReplayInspection:
    """Caller-bounded data inspection; this value carries no replay authority."""

    capture_session_id: str
    verified_source_identity: str
    arrival_sequence: int
    records: Sequence[NormalizedMarketRecord]
    authority: Literal["INSPECTION_ONLY"] = "INSPECTION_ONLY"


class AuthoritativeCausalView:
    """Immutable prefix snapshot issued and registered by one replay instance."""

    _capture_session_id: str
    _verified_source_identity: str
    _arrival_sequence: int
    _causal_contract_version: str
    _observed_available_utc: datetime | None
    _effective_cutoff_utc: datetime | None
    _causal_prefix_valid: bool
    _records: Sequence[NormalizedMarketRecord]
    _prefix_sha256: str

    __slots__ = (
        "_capture_session_id",
        "_verified_source_identity",
        "_arrival_sequence",
        "_causal_contract_version",
        "_observed_available_utc",
        "_effective_cutoff_utc",
        "_causal_prefix_valid",
        "_records",
        "_prefix_sha256",
        "__weakref__",
    )

    def __init__(self, *_args: Any, **_kwargs: Any) -> None:
        raise TypeError("authoritative views are issued by VerifiedReplaySession")

    def __setattr__(self, _name: str, _value: Any) -> None:
        raise AttributeError("authoritative views are immutable")

    @property
    def capture_session_id(self) -> str:
        return self._capture_session_id

    @property
    def verified_source_identity(self) -> str:
        return self._verified_source_identity

    @property
    def arrival_sequence(self) -> int:
        return self._arrival_sequence

    @property
    def causal_contract_version(self) -> str:
        return self._causal_contract_version

    @property
    def observed_available_utc(self) -> datetime | None:
        return self._observed_available_utc

    @property
    def effective_cutoff_utc(self) -> datetime | None:
        return self._effective_cutoff_utc

    @property
    def causal_prefix_valid(self) -> bool:
        return self._causal_prefix_valid

    @property
    def records(self) -> Sequence[NormalizedMarketRecord]:
        return self._records

    @property
    def prefix_sha256(self) -> str:
        return self._prefix_sha256

    def __copy__(self) -> AuthoritativeCausalView:
        raise TypeError("authoritative views cannot be copied")

    def __deepcopy__(self, _memo: dict[int, Any]) -> AuthoritativeCausalView:
        raise TypeError("authoritative views cannot be copied")

    def __reduce__(self) -> Any:
        raise TypeError("authoritative views cannot be serialized")


class _VerifiedReplaySessionAPI(Protocol):
    @classmethod
    def from_directory(cls, directory: Path) -> _VerifiedReplaySessionAPI: ...

    @classmethod
    def from_directory_with_progress(
        cls,
        directory: Path,
        progress_callback: Callable[[ReplaySourceBuildProgress], None],
    ) -> _VerifiedReplaySessionAPI: ...

    @property
    def capture_session_id(self) -> str: ...

    @property
    def capture_manifest(self) -> CaptureManifest | None: ...

    @property
    def session_manifest_sha256(self) -> str | None: ...

    @property
    def verified_source_identity(self) -> str: ...

    @property
    def current_arrival_sequence(self) -> int: ...

    @property
    def final_arrival_sequence(self) -> int: ...

    def step(self) -> ReplayStep | None: ...

    def authoritative_view(self) -> AuthoritativeCausalView: ...

    def require_authoritative_view(
        self, view: AuthoritativeCausalView
    ) -> AuthoritativeCausalView: ...

    def inspect_through(self, maximum_arrival_sequence: int | None = None) -> ReplayInspection: ...

    def prepare_authoritative_prefix_digests(self, cutoffs: tuple[int, ...]) -> None: ...


def _authoritative_prefix_digest_header(*, arrival_sequence: int, capture_session_id: str) -> bytes:
    return (
        b'{"arrival_sequence":'
        + canonical_json(arrival_sequence).encode("utf-8")
        + b',"capture_session_id":'
        + canonical_json(capture_session_id).encode("utf-8")
        + b',"causal_contract_version":'
        + canonical_json(CAUSAL_ORDERING_CONTRACT_VERSION).encode("utf-8")
        + b',"records":['
    )


def _authoritative_prefix_digest_footer(source_identity: str) -> bytes:
    return b'],"verified_source_identity":' + canonical_json(source_identity).encode("utf-8") + b"}"


def _build_verified_replay_session_type() -> Any:
    """Build replay operations with authority stores confined to this lexical scope."""

    @dataclass(slots=True)
    class IncrementalPrefixDigest:
        raw_cutoff: int
        normalized_extent: int
        digest: Any
        normalized_records_seen: int = 0
        sha256: str | None = None

    @dataclass(frozen=True, slots=True)
    class TrustedReplayState:
        source: _VerifiedReplaySource
        issuer_capability: object
        consumed_sequence: int
        final_sequence: int
        normalized_extent: int
        normalized_available_utc: datetime | None
        current_raw_record: RawCaptureRecord | None = None
        digest_cache_key: tuple[Any, ...] | None = None
        digest_cache_sha256: str | None = None
        prefix_digest_states: dict[int, IncrementalPrefixDigest] = field(default_factory=dict)

    @dataclass(frozen=True, slots=True)
    class SequenceDescriptor:
        source: _VerifiedReplaySource
        issuer_capability: object
        source_capability: object
        capture_session_id: str
        verified_source_identity: str
        raw_cutoff: int
        normalized_extent: int
        effective_cutoff_utc: datetime | None
        prefix_sha256: str | None
        ordinal_start: int
        item_count: int
        ordinal_step: int

    @dataclass(frozen=True, slots=True)
    class AuthoritativeViewMint:
        issuer_capability: object
        source: _VerifiedReplaySource
        source_capability: object
        capture_session_id: str
        verified_source_identity: str
        arrival_sequence: int
        normalized_extent: int
        effective_cutoff_utc: datetime | None
        causal_prefix_valid: bool
        causal_contract_version: str
        observed_available_utc: datetime | None
        records: Sequence[NormalizedMarketRecord]
        prefix_sha256: str

    replay_states: WeakKeyDictionary[Any, TrustedReplayState] = WeakKeyDictionary()
    view_mints: WeakKeyDictionary[AuthoritativeCausalView, AuthoritativeViewMint] = (
        WeakKeyDictionary()
    )
    sequence_descriptors: WeakKeyDictionary[Any, SequenceDescriptor] = WeakKeyDictionary()
    verified_sources: WeakValueDictionary[str, _VerifiedReplaySource] = WeakValueDictionary()
    replay_lock = RLock()

    def build_verified_source(
        directory: Path,
        progress_callback: Callable[[ReplaySourceBuildProgress], None] | None = None,
    ) -> _VerifiedReplaySource:
        source_directory = Path(directory).resolve(strict=True)
        cache_key = str(source_directory)
        cached = verified_sources.get(cache_key)
        if cached is not None:
            if progress_callback is not None:
                progress_callback(
                    ReplaySourceBuildProgress(
                        checkpoint_sequence=1,
                        phase="SOURCE_CACHE_HIT",
                        artifact_name=None,
                        source_bytes_read=0,
                        source_record_visits=0,
                        normalized_records_emitted=0,
                        spool_bytes_written=0,
                    )
                )
            return cached

        progress_totals = {
            "source_bytes_read": 0,
            "source_record_visits": 0,
            "normalized_records_emitted": 0,
            "spool_bytes_written": 0,
        }
        progress_sequence = 0
        last_progress_at = 0.0

        def report_progress(
            phase: Literal[
                "SOURCE_METADATA",
                "SOURCE_VERIFY",
                "SPOOL_BUILD",
                "SOURCE_BUILD_COMPLETE",
            ],
            *,
            artifact_name: str | None = None,
            source_bytes_delta: int = 0,
            source_record_delta: int = 0,
            normalized_record_delta: int = 0,
            spool_bytes_delta: int = 0,
            force: bool = False,
        ) -> None:
            nonlocal last_progress_at, progress_sequence
            if progress_callback is None:
                return
            progress_totals["source_bytes_read"] += source_bytes_delta
            progress_totals["source_record_visits"] += source_record_delta
            progress_totals["normalized_records_emitted"] += normalized_record_delta
            progress_totals["spool_bytes_written"] += spool_bytes_delta
            now = time.monotonic()
            if force or last_progress_at == 0.0 or now - last_progress_at >= 1.0:
                progress_sequence += 1
                progress_callback(
                    ReplaySourceBuildProgress(
                        checkpoint_sequence=progress_sequence,
                        phase=phase,
                        artifact_name=artifact_name,
                        source_bytes_read=progress_totals["source_bytes_read"],
                        source_record_visits=progress_totals["source_record_visits"],
                        normalized_records_emitted=progress_totals["normalized_records_emitted"],
                        spool_bytes_written=progress_totals["spool_bytes_written"],
                    )
                )
                last_progress_at = now

        def verification_progress(artifact_name: str, bytes_delta: int, records_delta: int) -> None:
            report_progress(
                "SOURCE_VERIFY",
                artifact_name=artifact_name,
                source_bytes_delta=bytes_delta,
                source_record_delta=records_delta,
            )

        report_progress("SOURCE_METADATA", force=True)
        raw_summary = verify_raw_session_stream(
            source_directory,
            progress_callback=verification_progress,
        )
        capture_manifest = raw_summary.capture_manifest
        capture_manifest_path = source_directory / "capture-manifest.json"
        session_manifest_path = source_directory / "session-manifest.json"
        normalized_path = source_directory / "normalized.jsonl"
        has_session_manifest = session_manifest_path.exists()
        has_normalized_artifact = normalized_path.exists()
        if has_session_manifest != has_normalized_artifact:
            raise CaptureIntegrityError(
                "normalized artifact and its final session manifest must appear together"
            )
        try:
            capture_manifest_bytes = capture_manifest_path.read_bytes()
            session_manifest_bytes = (
                session_manifest_path.read_bytes() if has_session_manifest else None
            )
            final_manifest = (
                CaptureManifest.model_validate_json(session_manifest_bytes)
                if session_manifest_bytes is not None
                else None
            )
        except (OSError, ValidationError) as exc:
            raise CaptureIntegrityError(
                f"sealed normalized session metadata is invalid: {exc}"
            ) from exc
        if capture_manifest.capture_session_id != source_directory.name:
            raise CaptureIntegrityError("capture manifest session identity is inconsistent")
        if final_manifest is not None and (
            final_manifest.capture_session_id != capture_manifest.capture_session_id
            or final_manifest.raw_artifacts != capture_manifest.raw_artifacts
            or final_manifest.capture_config_hash != capture_manifest.capture_config_hash
            or final_manifest.normalized_artifact_id != "normalized-records"
            or final_manifest.normalized_artifact_sha256 is None
            or final_manifest.raw_capture_manifest_sha256
            != hashlib.sha256(capture_manifest_bytes).hexdigest()
        ):
            raise CaptureIntegrityError("session manifest changes or omits sealed source identity")

        artifact_ranges = tuple(
            (
                artifact.first_record_sequence,
                artifact.last_record_sequence,
                artifact.artifact_id,
                artifact.sha256,
            )
            for artifact in capture_manifest.raw_artifacts
        )
        source_identity_hint = None
        if final_manifest is not None:
            source_identity_hint = sha256_text(
                canonical_json(
                    {
                        "capture_session_id": capture_manifest.capture_session_id,
                        "capture_manifest_sha256": capture_manifest.manifest_sha256,
                        "raw_artifacts": [
                            {
                                "artifact_id": item.artifact_id,
                                "sha256": item.sha256,
                                "record_count": item.record_count,
                            }
                            for item in capture_manifest.raw_artifacts
                        ],
                        "causal_contract_version": CAUSAL_ORDERING_CONTRACT_VERSION,
                        "normalized_sha256": final_manifest.normalized_artifact_sha256,
                    }
                )
            )
        builder = ReplaySpoolBuilder(
            source_directory.parent / ".ov1-replay-spools",
            source_identity_hint,
        )
        normalized_hasher = hashlib.sha256()
        normalized_count = 0
        normalized_bytes = 0
        counts_by_type: dict[str, int] = {}
        stored = normalized_path.open("rb") if has_normalized_artifact else None
        try:

            def spool_source_progress(
                artifact_name: str, bytes_delta: int, records_delta: int
            ) -> None:
                report_progress(
                    "SPOOL_BUILD",
                    artifact_name=artifact_name,
                    source_bytes_delta=bytes_delta,
                    source_record_delta=records_delta,
                )

            for artifact, raw in _iter_verified_raw_records(
                source_directory,
                capture_manifest,
                progress_callback=spool_source_progress,
            ):
                normalized_start = builder.normalized_count
                one_record_session = VerifiedSession(
                    directory=source_directory,
                    capture_manifest=capture_manifest,
                    records=(raw,),
                    artifact_hash_by_sequence={
                        raw.record_sequence: (artifact.artifact_id, artifact.sha256)
                    },
                )
                for record in iter_normalized_records(one_record_session, validate_raw_order=False):
                    if record.raw_record_sequence != raw.record_sequence:
                        raise CaptureIntegrityError(
                            "deterministic normalization changed raw causal order"
                        )
                    line = (canonical_json(record) + "\n").encode("utf-8")
                    if stored is not None and stored.readline() != line:
                        raise CaptureIntegrityError(
                            "stored normalized data differs from deterministic streaming replay"
                        )
                    normalized_hasher.update(line)
                    builder.add_normalized(line, record.raw_record_sequence, record.item_index)
                    report_progress(
                        "SPOOL_BUILD",
                        artifact_name=artifact.file_name,
                        normalized_record_delta=1,
                        spool_bytes_delta=len(line),
                    )
                    kind = record.payload.record_type
                    counts_by_type[kind] = counts_by_type.get(kind, 0) + 1
                    normalized_count += 1
                    normalized_bytes += len(line)
                raw_line = (canonical_json(raw) + "\n").encode("utf-8")
                builder.add_raw(
                    raw_line,
                    normalized_start,
                    builder.normalized_count - normalized_start,
                )
                report_progress(
                    "SPOOL_BUILD",
                    artifact_name=artifact.file_name,
                    spool_bytes_delta=len(raw_line),
                )
            if stored is not None and stored.readline():
                raise CaptureIntegrityError("normalized artifact has extra trailing records")
        except OSError as exc:
            raise CaptureIntegrityError(f"cannot stream verified replay source: {exc}") from exc
        finally:
            if stored is not None:
                stored.close()

        normalized_sha256 = normalized_hasher.hexdigest()
        if final_manifest is not None and (
            normalized_sha256 != final_manifest.normalized_artifact_sha256
            or normalized_count != final_manifest.normalized_record_count
            or dict(sorted(counts_by_type.items())) != final_manifest.normalized_counts_by_type
            or normalized_bytes != normalized_path.stat().st_size
        ):
            raise CaptureIntegrityError(
                "normalized source hash, count, type summary, or byte extent is inconsistent"
            )
        expected_manifest = _final_manifest_from_counts(
            source_directory,
            capture_manifest,
            record_count=normalized_count,
            counts_by_type=counts_by_type,
            normalized_sha256=normalized_sha256,
        )
        expected_manifest_bytes = (canonical_json(expected_manifest) + "\n").encode("utf-8")
        if session_manifest_bytes is not None and session_manifest_bytes != expected_manifest_bytes:
            raise CaptureIntegrityError(
                "session manifest differs from the deterministic normalized source"
            )
        if capture_manifest_path.read_bytes() != capture_manifest_bytes or (
            session_manifest_bytes is not None
            and session_manifest_path.read_bytes() != session_manifest_bytes
        ):
            raise CaptureIntegrityError("sealed source manifests changed during verification")

        source_identity = _verified_session_source_identity(capture_manifest, normalized_sha256)
        if source_identity_hint is not None and source_identity != source_identity_hint:
            raise CaptureIntegrityError("deterministic normalized source identity changed")

        source = builder.publish(
            capture_session_id=capture_manifest.capture_session_id,
            source_identity=source_identity,
            capture_manifest=capture_manifest,
            capture_manifest_sha256=capture_manifest.manifest_sha256,
            session_manifest_sha256=(
                hashlib.sha256(session_manifest_bytes).hexdigest()
                if session_manifest_bytes is not None
                else None
            ),
            normalized_sha256=normalized_sha256,
            raw_artifacts=artifact_ranges,
        )
        verified_sources[cache_key] = source
        report_progress("SOURCE_BUILD_COMPLETE", force=True)
        return source

    def sequence_descriptor(records: Any) -> SequenceDescriptor:
        if type(records) is not SourceBackedRecordSequence:
            raise ReplayCursorValidationError("records are not a registered source-backed sequence")
        descriptor = sequence_descriptors.get(records)
        if descriptor is None:
            raise ReplayCursorValidationError("source-backed sequence has no private descriptor")
        if (
            descriptor.source.capability is not descriptor.source_capability
            or descriptor.source.session_id != descriptor.capture_session_id
            or descriptor.source.source_identity != descriptor.verified_source_identity
            or not 0 <= descriptor.raw_cutoff <= descriptor.source.raw_count
            or not 0 <= descriptor.normalized_extent <= descriptor.source.normalized_count
            or (
                descriptor.effective_cutoff_utc is not None
                and descriptor.effective_cutoff_utc.tzinfo is None
            )
            or descriptor.item_count < 0
            or (
                descriptor.item_count > 0
                and (
                    descriptor.ordinal_start < 0
                    or descriptor.ordinal_start >= descriptor.normalized_extent
                    or descriptor.ordinal_start
                    + (descriptor.item_count - 1) * descriptor.ordinal_step
                    < 0
                    or descriptor.ordinal_start
                    + (descriptor.item_count - 1) * descriptor.ordinal_step
                    >= descriptor.normalized_extent
                )
            )
        ):
            raise ReplayCursorValidationError("source-backed sequence binding is invalid")
        return descriptor

    def make_sequence(
        *,
        source: _VerifiedReplaySource,
        issuer_capability: object,
        raw_cutoff: int,
        normalized_extent: int,
        effective_cutoff_utc: datetime | None,
        prefix_sha256: str | None,
        ordinal_start: int = 0,
        item_count: int | None = None,
        ordinal_step: int = 1,
    ) -> Sequence[NormalizedMarketRecord]:
        count = normalized_extent if item_count is None else item_count
        records = object.__new__(SourceBackedRecordSequence)
        sequence_descriptors[records] = SequenceDescriptor(
            source=source,
            issuer_capability=issuer_capability,
            source_capability=source.capability,
            capture_session_id=source.session_id,
            verified_source_identity=source.source_identity,
            raw_cutoff=raw_cutoff,
            normalized_extent=normalized_extent,
            effective_cutoff_utc=effective_cutoff_utc,
            prefix_sha256=prefix_sha256,
            ordinal_start=ordinal_start,
            item_count=count,
            ordinal_step=ordinal_step,
        )
        return records

    def read_sequence_record(records: Any, item_position: int) -> NormalizedMarketRecord:
        descriptor = sequence_descriptor(records)
        if (
            type(item_position) is not int
            or item_position < 0
            or item_position >= descriptor.item_count
        ):
            raise IndexError("source-backed record index is outside its immutable view")
        ordinal = descriptor.ordinal_start + item_position * descriptor.ordinal_step
        record = descriptor.source.read_normalized_record(
            ordinal,
            extent=descriptor.normalized_extent,
            raw_cutoff=descriptor.raw_cutoff,
        )
        return record

    def prefix_chunks(
        source: _VerifiedReplaySource,
        *,
        capture_session_id: str,
        source_identity: str,
        arrival_sequence: int,
        normalized_extent: int,
    ) -> Iterator[bytes]:
        started = time.monotonic()
        yield _authoritative_prefix_digest_header(
            arrival_sequence=arrival_sequence,
            capture_session_id=capture_session_id,
        )
        for ordinal in range(normalized_extent):
            if ordinal:
                yield b","
            line, raw_sequence, _item_index = source.read_normalized_line(
                ordinal, extent=normalized_extent
            )
            if raw_sequence > arrival_sequence:
                raise CaptureIntegrityError("prefix digest encountered future normalized data")
            yield line[:-1]
            if ordinal % 1024 == 0:
                if time.monotonic() - started > 300:
                    raise CaptureIntegrityError("prefix digest exceeded its 300 second guard")
                if source.logical_read_bytes > 64 * 1024**3:
                    raise CaptureIntegrityError("replay spool reads exceeded the 64 GiB guard")
        yield _authoritative_prefix_digest_footer(source_identity)
        if time.monotonic() - started > 300:
            raise CaptureIntegrityError("prefix digest exceeded its 300 second guard")

    def prefix_sha256(
        source: _VerifiedReplaySource,
        *,
        arrival_sequence: int,
        normalized_extent: int,
    ) -> str:
        digest = hashlib.sha256()
        for chunk in prefix_chunks(
            source,
            capture_session_id=source.session_id,
            source_identity=source.source_identity,
            arrival_sequence=arrival_sequence,
            normalized_extent=normalized_extent,
        ):
            digest.update(chunk)
        return digest.hexdigest()

    class SourceBackedRecordSequence(Sequence[NormalizedMarketRecord]):
        """Immutable lazy record sequence bounded by a private source descriptor."""

        __slots__ = ("__weakref__",)

        def __init__(self, *_args: Any, **_kwargs: Any) -> None:
            raise TypeError("source-backed sequences are issued by verified replay")

        def __init_subclass__(cls, **_kwargs: Any) -> None:
            raise TypeError("source-backed sequences cannot be subclassed")

        def __len__(self) -> int:
            return sequence_descriptor(self).item_count

        def __iter__(self) -> Iterator[NormalizedMarketRecord]:
            for index in range(len(self)):
                yield read_sequence_record(self, index)

        def __reversed__(self) -> Iterator[NormalizedMarketRecord]:
            for index in range(len(self) - 1, -1, -1):
                yield read_sequence_record(self, index)

        @overload
        def __getitem__(self, index: int) -> NormalizedMarketRecord: ...

        @overload
        def __getitem__(self, index: slice) -> Sequence[NormalizedMarketRecord]: ...

        def __getitem__(
            self, index: int | slice
        ) -> NormalizedMarketRecord | Sequence[NormalizedMarketRecord]:
            descriptor = sequence_descriptor(self)
            if isinstance(index, slice):
                start, stop, step = index.indices(descriptor.item_count)
                count = len(range(start, stop, step))
                return make_sequence(
                    source=descriptor.source,
                    issuer_capability=descriptor.issuer_capability,
                    raw_cutoff=descriptor.raw_cutoff,
                    normalized_extent=descriptor.normalized_extent,
                    effective_cutoff_utc=descriptor.effective_cutoff_utc,
                    prefix_sha256=descriptor.prefix_sha256,
                    ordinal_start=descriptor.ordinal_start + start * descriptor.ordinal_step,
                    item_count=count,
                    ordinal_step=descriptor.ordinal_step * step,
                )
            if isinstance(index, bool) or not isinstance(index, int):
                raise TypeError("record indices must be integers or slices")
            actual = index + descriptor.item_count if index < 0 else index
            return read_sequence_record(self, actual)

        def __eq__(self, other: object) -> bool:
            if self is other:
                return True
            if not isinstance(other, Sequence):
                return False
            if len(self) != len(other):
                return False
            return all(left == right for left, right in zip(self, other, strict=True))

        __hash__ = object.__hash__

        def __repr__(self) -> str:
            return f"SourceBackedRecordSequence(length={len(self)})"

    def trusted_state_for(replay: Any) -> TrustedReplayState:
        if type(replay) is not VerifiedReplaySession:
            raise ReplayCursorValidationError(
                "replay instance must have the exact VerifiedReplaySession type"
            )
        state = replay_states.get(replay)
        if state is None:
            raise ReplayCursorValidationError("replay instance has no verified trusted state")
        return state

    class VerifiedReplaySession:
        """Offline deterministic replay with authority tied to sequential progress."""

        __slots__ = ("__weakref__",)

        def __init__(self, *_args: Any, **_kwargs: Any) -> None:
            raise TypeError("use VerifiedReplaySession.from_directory")

        def __init_subclass__(cls, **_kwargs: Any) -> None:
            raise TypeError("VerifiedReplaySession cannot be subclassed")

        def __setattr__(self, _name: str, _value: Any) -> None:
            raise AttributeError("verified replay state can only advance with step()")

        @classmethod
        def _from_directory(
            cls,
            directory: Path,
            progress_callback: Callable[[ReplaySourceBuildProgress], None] | None,
        ) -> VerifiedReplaySession:
            if cls is not VerifiedReplaySession:
                raise TypeError("from_directory requires the exact VerifiedReplaySession type")
            with replay_lock:
                source = build_verified_source(directory, progress_callback)

            replay = object.__new__(cls)
            state = TrustedReplayState(
                source=source,
                issuer_capability=object(),
                consumed_sequence=0,
                final_sequence=source.raw_count,
                normalized_extent=0,
                normalized_available_utc=None,
            )
            with replay_lock:
                replay_states[replay] = state
            return replay

        @classmethod
        def from_directory(cls, directory: Path) -> VerifiedReplaySession:
            if cls is not VerifiedReplaySession:
                raise TypeError("from_directory requires the exact VerifiedReplaySession type")
            return cls._from_directory(directory, None)

        @classmethod
        def from_directory_with_progress(
            cls,
            directory: Path,
            progress_callback: Callable[[ReplaySourceBuildProgress], None],
        ) -> VerifiedReplaySession:
            if cls is not VerifiedReplaySession:
                raise TypeError("from_directory requires the exact VerifiedReplaySession type")
            if not callable(progress_callback):
                raise TypeError("progress_callback must be callable")
            return cls._from_directory(directory, progress_callback)

        def prepare_authoritative_prefix_digests(self, cutoffs: tuple[int, ...]) -> None:
            """Prime exact canonical prefix hashes before a single sequential traversal."""
            if type(cutoffs) is not tuple or any(type(value) is not int for value in cutoffs):
                raise TypeError("prefix digest cutoffs must be a tuple of exact integers")
            if tuple(sorted(set(cutoffs))) != cutoffs:
                raise ValueError("prefix digest cutoffs must be strictly increasing")
            with replay_lock:
                state = trusted_state_for(self)
                if state.consumed_sequence != 0 or state.normalized_extent != 0:
                    raise ReplayCursorValidationError(
                        "prefix digests must be prepared before replay consumption"
                    )
                existing_cutoffs = tuple(state.prefix_digest_states)
                if existing_cutoffs:
                    if existing_cutoffs == cutoffs:
                        return
                    raise ReplayCursorValidationError(
                        "replay prefix digests were already prepared for different cutoffs"
                    )
                if any(value <= 0 or value > state.final_sequence for value in cutoffs):
                    raise ValueError("prefix digest cutoff is outside the verified source")
                prepared: dict[int, IncrementalPrefixDigest] = {}
                for cutoff in cutoffs:
                    location = state.source.raw_location(cutoff)
                    normalized_extent = location[3] + location[4]
                    digest = hashlib.sha256()
                    digest.update(
                        _authoritative_prefix_digest_header(
                            arrival_sequence=cutoff,
                            capture_session_id=state.source.session_id,
                        )
                    )
                    prepared[cutoff] = IncrementalPrefixDigest(
                        raw_cutoff=cutoff,
                        normalized_extent=normalized_extent,
                        digest=digest,
                    )
                replay_states[self] = replace(
                    state,
                    digest_cache_key=None,
                    digest_cache_sha256=None,
                    prefix_digest_states=prepared,
                )

        @property
        def capture_session_id(self) -> str:
            with replay_lock:
                return trusted_state_for(self).source.session_id

        @property
        def capture_manifest(self) -> CaptureManifest | None:
            with replay_lock:
                return trusted_state_for(self).source.capture_manifest

        @property
        def session_manifest_sha256(self) -> str | None:
            with replay_lock:
                return trusted_state_for(self).source.session_manifest_sha256

        @property
        def verified_source_identity(self) -> str:
            with replay_lock:
                return trusted_state_for(self).source.source_identity

        @property
        def current_arrival_sequence(self) -> int:
            with replay_lock:
                return trusted_state_for(self).consumed_sequence

        @property
        def final_arrival_sequence(self) -> int:
            with replay_lock:
                return trusted_state_for(self).final_sequence

        def step(self) -> ReplayStep | None:
            """Consume exactly the next verified raw record, or return None at EOF."""
            with replay_lock:
                state = trusted_state_for(self)
                position = state.consumed_sequence
                if position >= state.final_sequence:
                    return None
                expected_sequence = position + 1
                raw = state.source.read_raw_record(expected_sequence)
                raw_location = state.source.raw_location(expected_sequence)
                normalized_start = raw_location[3]
                normalized_end = normalized_start + raw_location[4]
                if (
                    raw.record_sequence != expected_sequence
                    or raw.capture_session_id != state.source.session_id
                    or normalized_start != state.normalized_extent
                ):
                    raise CaptureIntegrityError(
                        "verified replay progression lost raw sequence integrity"
                    )
                emitted_with_lines = state.source._read_normalized_step(
                    raw,
                    raw_sequence=expected_sequence,
                    normalized_start=normalized_start,
                    normalized_count=raw_location[4],
                )
                emitted = tuple(record for record, _line in emitted_with_lines)
                normalized_available_utc = state.normalized_available_utc
                for record in emitted:
                    if (
                        normalized_available_utc is None
                        or record.available_to_strategy_time > normalized_available_utc
                    ):
                        normalized_available_utc = record.available_to_strategy_time

                # Stage hash contexts so a validation error cannot advance the
                # digest state without advancing the trusted replay cursor.
                prefix_digest_states = {
                    cutoff: (
                        prefix
                        if prefix.sha256 is not None
                        else IncrementalPrefixDigest(
                            raw_cutoff=prefix.raw_cutoff,
                            normalized_extent=prefix.normalized_extent,
                            digest=prefix.digest.copy(),
                            normalized_records_seen=prefix.normalized_records_seen,
                            sha256=None,
                        )
                    )
                    for cutoff, prefix in state.prefix_digest_states.items()
                }
                for _record, line in emitted_with_lines:
                    for prefix in prefix_digest_states.values():
                        if prefix.sha256 is not None:
                            continue
                        if expected_sequence > prefix.raw_cutoff:
                            raise CaptureIntegrityError(
                                "incremental prefix digest missed its raw cutoff"
                            )
                        if prefix.normalized_records_seen:
                            prefix.digest.update(b",")
                        prefix.digest.update(line[:-1])
                        prefix.normalized_records_seen += 1
                for prefix in prefix_digest_states.values():
                    if expected_sequence == prefix.raw_cutoff:
                        if prefix.normalized_records_seen != prefix.normalized_extent:
                            raise CaptureIntegrityError(
                                "incremental prefix digest extent differs from verified index"
                            )
                        prefix.digest.update(
                            _authoritative_prefix_digest_footer(state.source.source_identity)
                        )
                        prefix.sha256 = prefix.digest.hexdigest()
                replay_states[self] = replace(
                    state,
                    consumed_sequence=expected_sequence,
                    normalized_extent=normalized_end,
                    normalized_available_utc=normalized_available_utc,
                    current_raw_record=raw.model_copy(deep=True),
                    digest_cache_key=None,
                    digest_cache_sha256=None,
                    prefix_digest_states=prefix_digest_states,
                )
                return ReplayStep(raw_record=raw.model_copy(), normalized_records=emitted)

        def authoritative_view(self) -> AuthoritativeCausalView:
            """Snapshot only the raw prefix actually consumed by this replay state."""
            with replay_lock:
                state = trusted_state_for(self)
                sequence = state.consumed_sequence
                if sequence == 0:
                    raise NoMarketDataYet(
                        "NO_MARKET_DATA_YET: replay has not consumed a raw record"
                    )
                raw = state.current_raw_record
                if raw is None or raw.record_sequence != sequence:
                    raw = state.source.read_raw_record(sequence)
                location = state.source.raw_location(sequence)
                extent = location[3] + location[4]
                if extent != state.normalized_extent:
                    raise CaptureIntegrityError("trusted replay normalized extent is inconsistent")
                effective_cutoff = (
                    raw.available_to_strategy_time
                    if raw.available_to_strategy_time is not None
                    else state.normalized_available_utc
                )
                causal_prefix_valid = (
                    raw.available_to_strategy_time is None
                    or state.normalized_available_utc is None
                    or state.normalized_available_utc <= raw.available_to_strategy_time
                )
                digest_key = (
                    state.source.capability,
                    sequence,
                    extent,
                    CAUSAL_ORDERING_CONTRACT_VERSION,
                    effective_cutoff,
                )
                digest = state.digest_cache_sha256 if state.digest_cache_key == digest_key else None
                if digest is None:
                    incremental = state.prefix_digest_states.get(sequence)
                    if incremental is not None:
                        if incremental.normalized_extent != extent or incremental.sha256 is None:
                            raise CaptureIntegrityError(
                                "incremental prefix digest is incomplete or misbound"
                            )
                        digest = incremental.sha256
                    else:
                        digest = prefix_sha256(
                            state.source,
                            arrival_sequence=sequence,
                            normalized_extent=extent,
                        )
                    state = replace(
                        state,
                        digest_cache_key=digest_key,
                        digest_cache_sha256=digest,
                    )
                    replay_states[self] = state
                records = make_sequence(
                    source=state.source,
                    issuer_capability=state.issuer_capability,
                    raw_cutoff=sequence,
                    normalized_extent=extent,
                    effective_cutoff_utc=effective_cutoff,
                    prefix_sha256=digest,
                )
                view = object.__new__(AuthoritativeCausalView)
                object.__setattr__(view, "_capture_session_id", state.source.session_id)
                object.__setattr__(view, "_verified_source_identity", state.source.source_identity)
                object.__setattr__(view, "_arrival_sequence", sequence)
                object.__setattr__(
                    view, "_causal_contract_version", CAUSAL_ORDERING_CONTRACT_VERSION
                )
                object.__setattr__(view, "_observed_available_utc", raw.available_to_strategy_time)
                object.__setattr__(view, "_effective_cutoff_utc", effective_cutoff)
                object.__setattr__(view, "_causal_prefix_valid", causal_prefix_valid)
                object.__setattr__(view, "_records", records)
                object.__setattr__(view, "_prefix_sha256", digest)
                view_mints[view] = AuthoritativeViewMint(
                    issuer_capability=state.issuer_capability,
                    source=state.source,
                    source_capability=state.source.capability,
                    capture_session_id=state.source.session_id,
                    verified_source_identity=state.source.source_identity,
                    arrival_sequence=sequence,
                    normalized_extent=extent,
                    effective_cutoff_utc=effective_cutoff,
                    causal_prefix_valid=causal_prefix_valid,
                    causal_contract_version=CAUSAL_ORDERING_CONTRACT_VERSION,
                    observed_available_utc=raw.available_to_strategy_time,
                    records=records,
                    prefix_sha256=digest,
                )
                return view

        def require_authoritative_view(
            self, view: AuthoritativeCausalView
        ) -> AuthoritativeCausalView:
            """Validate the private mint binding without rescanning the verified prefix."""
            if type(view) is not AuthoritativeCausalView:
                raise ReplayCursorValidationError("view is not a minted AuthoritativeCausalView")
            with replay_lock:
                state = trusted_state_for(self)
                mint = view_mints.get(view)
                if mint is None:
                    raise ReplayCursorValidationError(
                        "view is not a minted AuthoritativeCausalView"
                    )
                if mint.issuer_capability is not state.issuer_capability:
                    raise ReplayCursorValidationError(
                        "authoritative view belongs to another replay state"
                    )
                if (
                    mint.source is not state.source
                    or mint.source_capability is not state.source.capability
                    or mint.capture_session_id != state.source.session_id
                    or mint.verified_source_identity != state.source.source_identity
                    or mint.causal_contract_version != CAUSAL_ORDERING_CONTRACT_VERSION
                    or type(mint.arrival_sequence) is not int
                    or mint.arrival_sequence < 1
                    or mint.arrival_sequence > state.consumed_sequence
                    or mint.arrival_sequence > state.final_sequence
                ):
                    raise ReplayCursorValidationError(
                        "authoritative view mint binding does not match trusted replay state"
                    )
                raw = state.source.read_raw_record(mint.arrival_sequence)
                view_records = view.records
                if view_records is not mint.records:
                    raise ReplayCursorValidationError(
                        "authoritative view content or prefix digest does not match its mint record"
                    )
                descriptor = sequence_descriptor(view_records)
                if (
                    descriptor.source is not mint.source
                    or descriptor.source_capability is not mint.source_capability
                    or descriptor.issuer_capability is not mint.issuer_capability
                    or descriptor.raw_cutoff != mint.arrival_sequence
                    or descriptor.normalized_extent != mint.normalized_extent
                    or descriptor.effective_cutoff_utc != mint.effective_cutoff_utc
                    or descriptor.prefix_sha256 != mint.prefix_sha256
                    or descriptor.ordinal_start != 0
                    or descriptor.ordinal_step != 1
                    or descriptor.item_count != mint.normalized_extent
                ):
                    raise ReplayCursorValidationError(
                        "authoritative records sequence no longer matches its mint binding"
                    )
                view_values_match = (
                    view.capture_session_id == mint.capture_session_id
                    and view.verified_source_identity == mint.verified_source_identity
                    and view.arrival_sequence == mint.arrival_sequence
                    and view.causal_contract_version == mint.causal_contract_version
                    and view.observed_available_utc == mint.observed_available_utc
                    and view.effective_cutoff_utc == mint.effective_cutoff_utc
                    and view.causal_prefix_valid == mint.causal_prefix_valid
                    and view.prefix_sha256 == mint.prefix_sha256
                )
                mint_metadata_matches = (
                    mint.observed_available_utc == raw.available_to_strategy_time
                    and mint.arrival_sequence <= state.consumed_sequence
                    and mint.normalized_extent <= state.normalized_extent
                )
                if not view_values_match or not mint_metadata_matches:
                    raise ReplayCursorValidationError(
                        "authoritative view content or prefix digest does not match its mint record"
                    )
                return view

        def inspect_through(self, maximum_arrival_sequence: int | None = None) -> ReplayInspection:
            """Return operator-selected data clearly labeled as non-authoritative inspection."""
            with replay_lock:
                state = trusted_state_for(self)
                sequence = (
                    state.final_sequence
                    if maximum_arrival_sequence is None
                    else maximum_arrival_sequence
                )
                if isinstance(sequence, bool) or not isinstance(sequence, int):
                    raise TypeError("inspection sequence must be an integer")
                if sequence < 0 or sequence > state.final_sequence:
                    raise ValueError("inspection sequence is outside the verified session")
                extent = (
                    0
                    if sequence == 0
                    else state.source.raw_location(sequence)[3]
                    + state.source.raw_location(sequence)[4]
                )
                return ReplayInspection(
                    capture_session_id=state.source.session_id,
                    verified_source_identity=state.source.source_identity,
                    arrival_sequence=sequence,
                    records=make_sequence(
                        source=state.source,
                        issuer_capability=state.issuer_capability,
                        raw_cutoff=sequence,
                        normalized_extent=extent,
                        effective_cutoff_utc=None,
                        prefix_sha256=None,
                    ),
                )

    return VerifiedReplaySession


VerifiedReplaySession: type[_VerifiedReplaySessionAPI] = _build_verified_replay_session_type()
del _build_verified_replay_session_type


def replay_session(directory: Path) -> tuple[NormalizedMarketRecord, ...]:
    """Return whole-session deterministic replay data; this does not mint authority."""
    session = verify_raw_session(directory)
    replayed = normalize_verified_session(session)
    if (session.directory / "normalized.jsonl").exists():
        stored = verify_normalized_session(directory)
        if normalized_bytes(stored) != normalized_bytes(replayed):
            raise CaptureIntegrityError("stored normalized data differs from deterministic replay")
    return replayed


def _verified_session_source_identity(
    capture_manifest: CaptureManifest, normalized_sha256: str
) -> str:
    return sha256_text(
        canonical_json(
            {
                "capture_session_id": capture_manifest.capture_session_id,
                "capture_manifest_sha256": capture_manifest.manifest_sha256,
                "raw_artifacts": [
                    {
                        "artifact_id": item.artifact_id,
                        "sha256": item.sha256,
                        "record_count": item.record_count,
                    }
                    for item in capture_manifest.raw_artifacts
                ],
                "causal_contract_version": CAUSAL_ORDERING_CONTRACT_VERSION,
                "normalized_sha256": normalized_sha256,
            }
        )
    )


def materialize_dataset_identity(
    directory: Path,
    dataset_spec: DatasetSpec,
    *,
    created_at_utc: datetime,
) -> MaterializedDataset:
    product_family = canonical_product_family_id(dataset_spec.product_scope)
    if product_family == CanonicalProductFamily.BTC_LINEAR_USDC_DERIVATIVES:
        return materialize_derivative_dataset_identity(
            (directory,), dataset_spec, created_at_utc=created_at_utc
        )
    verify_normalized_session(directory)
    manifest = load_session_manifest(directory)
    if manifest.normalized_artifact_id is None or manifest.normalized_artifact_sha256 is None:
        raise CaptureIntegrityError("dataset identity requires a finalized normalized session")
    if manifest.time_bounds is None:
        raise CaptureIntegrityError("dataset identity requires observed market-data time bounds")
    if canonical_venue_id(dataset_spec.venue).value != "DERIBIT":
        raise NormalizationError("dataset spec venue does not match capture session")
    if product_family != CanonicalProductFamily.BTC_LINEAR_USDC_OPTIONS:
        raise NormalizationError("dataset spec product scope does not match capture session")
    start, end = manifest.time_bounds
    dataset_range = TimeRange(start_utc=start, end_utc=end)
    if start < dataset_spec.time_range.start_utc or end > dataset_spec.time_range.end_utc:
        raise NormalizationError("observed capture time bounds exceed dataset spec bounds")
    ids = [artifact.artifact_id for artifact in manifest.raw_artifacts]
    hashes = [artifact.sha256 for artifact in manifest.raw_artifacts]
    ids.extend((manifest.normalized_artifact_id, f"session-manifest:{manifest.capture_session_id}"))
    hashes.extend((manifest.normalized_artifact_sha256, manifest.manifest_sha256))
    return make_materialized_dataset(
        dataset_spec_id=dataset_spec.dataset_spec_id,
        schema_version=NORMALIZED_SCHEMA_VERSION,
        source_artifact_ids=tuple(ids),
        artifact_hashes=tuple(hashes),
        time_range=dataset_range,
        partition_ids=tuple(artifact.artifact_id for artifact in manifest.raw_artifacts),
        normalization_version=NORMALIZER_VERSION,
        transformation_version=CAUSAL_ORDERING_CONTRACT_VERSION,
        created_at_utc=require_utc(created_at_utc, "created_at_utc"),
    )


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    try:
        with path.open("rb") as stream:
            while chunk := stream.read(1024 * 1024):
                digest.update(chunk)
    except OSError as exc:
        raise CaptureIntegrityError(f"cannot snapshot sealed source file {path.name}") from exc
    return digest.hexdigest()


def _sealed_source_snapshot(directory: Path) -> tuple[tuple[str, int, str], ...]:
    if not directory.is_dir():
        raise CaptureIntegrityError("derivative materialization source is not a directory")
    partials = tuple(directory.glob("*.partial")) + tuple(directory.glob("*.tmp"))
    if partials:
        raise CaptureIntegrityError("derivative source contains unsealed or temporary artifacts")
    required_names = {"capture-manifest.json", "session-manifest.json", "normalized.jsonl"}
    if any(not (directory / name).is_file() for name in required_names):
        raise CaptureIntegrityError("derivative source lacks sealed normalized artifacts")
    raw_chunks = {
        path.name
        for pattern in ("chunk-*.jsonl", "chunk-*.jsonl.gz")
        for path in directory.glob(pattern)
    }
    names = required_names | raw_chunks
    snapshot: list[tuple[str, int, str]] = []
    for name in sorted(names):
        path = directory / name
        try:
            if path.resolve(strict=True).parent != directory or not path.is_file():
                raise CaptureIntegrityError(
                    "derivative source artifact escapes its session directory"
                )
            size = path.stat().st_size
        except OSError as exc:
            raise CaptureIntegrityError(
                f"derivative source artifact is unavailable: {name}"
            ) from exc
        snapshot.append((name, size, _sha256_file(path)))
    return tuple(snapshot)


def _require_materialization_source_identity(directory: Path, dataset_spec: DatasetSpec) -> None:
    synthetic_classes = tuple(
        source_class
        for source_class in dataset_spec.raw_source_classes
        if source_class.startswith("SYNTHETIC_TEST")
    )
    if synthetic_classes:
        if len(synthetic_classes) != len(dataset_spec.raw_source_classes):
            raise NormalizationError(
                "synthetic fixtures must declare only synthetic source classes"
            )
        return

    repository = ProjectRepositoryIdentity.discover_ov1().root
    try:
        directory.relative_to(repository)
    except ValueError as exc:
        raise NormalizationError(
            "production derivative sources must belong to the canonical OV1 repository"
        ) from exc
    for parent in directory.parents:
        if parent == repository:
            break
        if (parent / ".git").exists():
            raise NormalizationError("derivative source belongs to a nested foreign repository")


def _verified_derivative_session(
    directory: Path,
    initial_snapshot: tuple[tuple[str, int, str], ...],
) -> MaterializedDatasetSession:
    summary = verify_normalized_session_streaming(directory, replay_runs=2)
    capture_path = directory / "capture-manifest.json"
    session_path = directory / "session-manifest.json"
    try:
        capture_bytes = capture_path.read_bytes()
        session_bytes = session_path.read_bytes()
        capture_manifest = CaptureManifest.model_validate_json(capture_bytes)
        session_manifest = CaptureManifest.model_validate_json(session_bytes)
    except (OSError, ValidationError) as exc:
        raise CaptureIntegrityError(
            "derivative source manifests changed or failed validation"
        ) from exc

    capture_file_hashes = {name: digest for name, _size, digest in initial_snapshot}
    if (
        capture_manifest.capture_session_id != directory.name
        or session_manifest.capture_session_id != capture_manifest.capture_session_id
        or capture_manifest.venue != "DERIBIT"
        or session_manifest.venue != capture_manifest.venue
        or capture_manifest.product_scope != DERIVATIVE_PRODUCT_SCOPE
        or session_manifest.product_scope != DERIVATIVE_PRODUCT_SCOPE
        or session_manifest.raw_capture_manifest_sha256
        != capture_file_hashes["capture-manifest.json"]
        or session_manifest.raw_artifacts != capture_manifest.raw_artifacts
        or session_manifest.capture_config_hash != capture_manifest.capture_config_hash
        or session_manifest.normalized_artifact_id is None
        or session_manifest.normalized_artifact_sha256 != summary.normalized_sha256
        or session_manifest.time_bounds is None
        or capture_manifest.time_bounds != session_manifest.time_bounds
        or capture_manifest.manifest_schema_version != MANIFEST_SCHEMA_VERSION_V2
        or session_manifest.manifest_schema_version != MANIFEST_SCHEMA_VERSION_V2
        or capture_manifest.normalizer_version != NORMALIZER_VERSION_V2
        or session_manifest.normalizer_version != NORMALIZER_VERSION_V2
    ):
        raise CaptureIntegrityError("verified derivative session metadata is inconsistent")

    start_utc, end_utc = session_manifest.time_bounds
    source_identity = _verified_session_source_identity(
        capture_manifest, session_manifest.normalized_artifact_sha256
    )
    return MaterializedDatasetSession(
        capture_session_id=capture_manifest.capture_session_id,
        source_identity=source_identity,
        venue=CanonicalVenue.DERIBIT,
        product_family=CanonicalProductFamily.BTC_LINEAR_USDC_DERIVATIVES,
        capture_config_hash=capture_manifest.capture_config_hash,
        capture_manifest_sha256=capture_manifest.manifest_sha256,
        capture_manifest_file_sha256=capture_file_hashes["capture-manifest.json"],
        session_manifest_sha256=session_manifest.manifest_sha256,
        session_manifest_file_sha256=capture_file_hashes["session-manifest.json"],
        raw_artifacts=tuple(
            MaterializedRawArtifact(
                artifact_id=artifact.artifact_id,
                sha256=artifact.sha256,
                first_record_sequence=artifact.first_record_sequence,
                last_record_sequence=artifact.last_record_sequence,
                record_count=artifact.record_count,
            )
            for artifact in capture_manifest.raw_artifacts
        ),
        raw_record_count=capture_manifest.record_count,
        normalized_artifact_id=session_manifest.normalized_artifact_id,
        normalized_artifact_sha256=session_manifest.normalized_artifact_sha256,
        normalized_record_count=session_manifest.normalized_record_count,
        time_bounds=MaterializedSessionTimeBounds(start_utc=start_utc, end_utc=end_utc),
        normalized_schema_version=NORMALIZED_SCHEMA_VERSION_V2,
        normalization_version=NORMALIZER_VERSION_V2,
        transformation_version=CAUSAL_ORDERING_CONTRACT_VERSION,
        instrument_ids=capture_manifest.instrument_ids,
        source_methods=capture_manifest.source_methods,
        source_channels=capture_manifest.source_channels,
        gap_count=capture_manifest.gap_count,
        unknown_gap_count=capture_manifest.unknown_gap_count,
        disconnect_count=capture_manifest.disconnect_count,
        reconnect_count=capture_manifest.reconnect_count,
    )


def materialize_derivative_dataset_identity(
    session_directories: Sequence[Path],
    dataset_spec: DatasetSpec,
    *,
    created_at_utc: datetime,
) -> MaterializedDataset:
    """Bind verified derivative sessions without combining their causal streams."""
    if type(dataset_spec) is not DatasetSpec:
        raise TypeError("derivative materialization requires an exact DatasetSpec")
    if isinstance(session_directories, (str, bytes, Path)) or not isinstance(
        session_directories, Sequence
    ):
        raise TypeError("session_directories must be a nonempty sequence of Path objects")
    if not session_directories or any(not isinstance(item, Path) for item in session_directories):
        raise TypeError("session_directories must contain one or more Path objects")

    venue = canonical_venue_id(dataset_spec.venue)
    product_family = canonical_product_family_id(dataset_spec.product_scope)
    if venue != CanonicalVenue.DERIBIT:
        raise NormalizationError("derivative materialization supports DERIBIT only")
    if product_family != CanonicalProductFamily.BTC_LINEAR_USDC_DERIVATIVES:
        raise NormalizationError("derivative materialization requires derivative dataset scope")
    if dataset_spec.normalization_version_intent != NORMALIZER_VERSION_V2:
        raise NormalizationError("derivative dataset spec requires normalizer v2")
    if "available_to_strategy_time" not in dataset_spec.causal_timestamp_requirements:
        raise NormalizationError("derivative dataset spec must require causal availability time")
    if len(set(dataset_spec.raw_source_classes)) != len(dataset_spec.raw_source_classes):
        raise NormalizationError("derivative dataset source classes must be unique")
    if len(set(dataset_spec.causal_timestamp_requirements)) != len(
        dataset_spec.causal_timestamp_requirements
    ):
        raise NormalizationError("derivative causal timestamp requirements must be unique")

    directories: list[Path] = []
    snapshots: dict[Path, tuple[tuple[str, int, str], ...]] = {}
    for supplied in session_directories:
        try:
            directory = supplied.resolve(strict=True)
        except OSError as exc:
            raise CaptureIntegrityError("derivative source directory is unavailable") from exc
        if directory in snapshots:
            raise NormalizationError("duplicate derivative constituent session path")
        _require_materialization_source_identity(directory, dataset_spec)
        directories.append(directory)
        snapshots[directory] = _sealed_source_snapshot(directory)

    members = tuple(
        _verified_derivative_session(directory, snapshots[directory]) for directory in directories
    )
    members = tuple(
        sorted(members, key=lambda item: (item.time_bounds.start_utc, item.capture_session_id))
    )
    session_ids = tuple(member.capture_session_id for member in members)
    source_identities = tuple(member.source_identity for member in members)
    if len(set(session_ids)) != len(session_ids) or len(set(source_identities)) != len(
        source_identities
    ):
        raise NormalizationError("duplicate derivative constituent session identity")
    if any(
        member.time_bounds.start_utc < dataset_spec.time_range.start_utc
        or member.time_bounds.end_utc > dataset_spec.time_range.end_utc
        for member in members
    ):
        raise NormalizationError("observed derivative coverage exceeds dataset spec bounds")

    temporal_gaps = tuple(
        MaterializedDatasetTemporalGap(
            after_session_id=previous.capture_session_id,
            before_session_id=following.capture_session_id,
            start_utc=previous.time_bounds.end_utc,
            end_utc=following.time_bounds.start_utc,
        )
        for previous, following in zip(members, members[1:], strict=False)
        if previous.time_bounds.end_utc < following.time_bounds.start_utc
    )
    if any(
        previous.time_bounds.end_utc > following.time_bounds.start_utc
        for previous, following in zip(members, members[1:], strict=False)
    ):
        raise NormalizationError("derivative constituent coverage overlaps")

    try:
        dataset_range = TimeRange(
            start_utc=members[0].time_bounds.start_utc,
            end_utc=members[-1].time_bounds.end_utc,
        )
    except ValidationError as exc:
        raise NormalizationError("derivative dataset requires positive temporal coverage") from exc

    source_artifact_pairs: list[tuple[str, str]] = []
    partition_ids: list[str] = []
    for member in members:
        prefix = f"session:{member.capture_session_id}"
        partition_ids.append(prefix)
        source_artifact_pairs.extend(
            (f"{prefix}:raw:{artifact.artifact_id}", artifact.sha256)
            for artifact in member.raw_artifacts
        )
        source_artifact_pairs.extend(
            (
                (
                    f"{prefix}:normalized:{member.normalized_artifact_id}",
                    member.normalized_artifact_sha256,
                ),
                (f"{prefix}:capture-manifest", member.capture_manifest_file_sha256),
                (f"{prefix}:session-manifest", member.session_manifest_file_sha256),
            )
        )

    dataset = make_materialized_dataset(
        dataset_spec_id=dataset_spec.dataset_spec_id,
        schema_version=NORMALIZED_SCHEMA_VERSION_V2,
        source_artifact_ids=tuple(item[0] for item in source_artifact_pairs),
        artifact_hashes=tuple(item[1] for item in source_artifact_pairs),
        time_range=dataset_range,
        partition_ids=tuple(partition_ids),
        normalization_version=NORMALIZER_VERSION_V2,
        transformation_version=CAUSAL_ORDERING_CONTRACT_VERSION,
        created_at_utc=require_utc(created_at_utc, "created_at_utc"),
        materialization_version=MATERIALIZATION_VERSION_V2,
        canonical_venue=venue,
        canonical_product_family=product_family,
        canonical_scope_id=dataset_spec.canonical_scope_id,
        canonical_market_product_scope_id=dataset_spec.canonical_market_product_scope_id,
        raw_source_classes=tuple(sorted(dataset_spec.raw_source_classes)),
        causal_timestamp_requirements=tuple(sorted(dataset_spec.causal_timestamp_requirements)),
        constituent_sessions=members,
        temporal_gaps=temporal_gaps,
    )

    for directory, initial_snapshot in snapshots.items():
        if _sealed_source_snapshot(directory) != initial_snapshot:
            raise CaptureIntegrityError(
                "derivative constituent changed after materialization was requested"
            )
    return dataset
