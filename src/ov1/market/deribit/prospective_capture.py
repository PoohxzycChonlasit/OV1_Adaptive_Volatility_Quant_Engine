"""One-shot preparation and manual capture for the first prospective P/Q diagnostic."""

from __future__ import annotations

import asyncio
import hashlib
import json
import math
import os
import re
import time
import uuid
from dataclasses import dataclass, fields
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path
from threading import Event
from typing import cast

from ov1.execution.prospective_pair_profile import (
    PROSPECTIVE_PAIR_CAPTURE_PROFILE_ID,
    ProspectivePairCaptureProfile,
    build_prospective_pair_capture_profile,
    create_prospective_pair_writer,
    validate_prospective_pair_capture_profile,
)
from ov1.execution.s2_capture_profile import (
    FutureInstrumentMetadata,
    OptionInstrumentMetadata,
    ProfileIndexObservation,
)
from ov1.market.data import (
    is_allowlisted_future_id,
    is_allowlisted_option_id,
    require_utc,
    utc_from_epoch_ms,
)
from ov1.market.deribit.current_market_capture import (
    BODY_PACK_MAGIC,
    CaptureLimits,
    CaptureResult,
    CaptureStore,
    TransportFactory,
    capture_once,
)
from ov1.market.deribit.public_capture import (
    _commit_id,
    _public_stream_result_is_complete,
    _session_id,
    receive_public_prospective_pair_stream,
)
from ov1.market.normalize import NormalizationError, normalize_session, verify_normalized_session

MISSION_ID = "OV1_FIRST_PROSPECTIVE_PQ_DIAGNOSTIC_OBSERVATION_001"
_REPOSITORY_ROOT = Path(__file__).resolve().parents[4]
MISSION_EVIDENCE_DIR = _REPOSITORY_ROOT / "evidence" / "OV1-001" / MISSION_ID
METADATA_PREFLIGHT_OUTPUT_DIR = MISSION_EVIDENCE_DIR / "metadata-preflight"
DIAGNOSTIC_SESSION_OUTPUT_DIR = MISSION_EVIDENCE_DIR / "capture-session"
DIAGNOSTIC_SESSION_CLAIM_PATH = MISSION_EVIDENCE_DIR / "capture-session-reserved.json"
METADATA_PROFILE_SCHEMA = "ov1.first_prospective_pq_metadata_profile.v1"
DECISION_CUTOFF_UTC = datetime(2026, 10, 16, 9, 0, tzinfo=UTC)
TARGET_EXPIRY_UTC = datetime(2026, 10, 17, 8, 0, tzinfo=UTC)
DIAGNOSTIC_CAPTURE_SECONDS = 120
MAX_METADATA_RESPONSE_BYTES = 8 * 1024 * 1024
MAX_METADATA_TOTAL_BYTES = 16 * 1024 * 1024
_SHA256 = re.compile(r"^[0-9a-f]{64}$")


class MetadataPreflightError(ValueError):
    """The exact authorized catalog evidence cannot produce a safe profile."""

    def __init__(self, classification: str, message: str) -> None:
        super().__init__(message)
        self.classification = classification


def _canonical_json_bytes(value: object) -> bytes:
    return (
        json.dumps(
            value,
            ensure_ascii=False,
            allow_nan=False,
            sort_keys=True,
            separators=(",", ":"),
        )
        + "\n"
    ).encode("utf-8")


def _strict_json_loads(value: bytes | str) -> object:
    def unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
        parsed: dict[str, object] = {}
        for key, item in pairs:
            if key in parsed:
                raise ValueError(f"duplicate JSON object key: {key}")
            parsed[key] = item
        return parsed

    def reject_constant(value: str) -> object:
        raise ValueError(f"unsupported JSON numeric constant: {value}")

    return json.loads(value, object_pairs_hook=unique_object, parse_constant=reject_constant)


def _write_create_only(path: Path, content: bytes) -> None:
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
    descriptor = os.open(path, flags, 0o600)
    try:
        remaining = memoryview(content)
        while remaining:
            written = os.write(descriptor, remaining)
            if written <= 0:
                raise OSError("short write while creating prospective evidence")
            remaining = remaining[written:]
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _parse_utc(value: object, *, field_name: str) -> datetime:
    if type(value) is not str:
        raise MetadataPreflightError("NO_GO_TECHNICAL_PREFLIGHT", f"{field_name} is missing")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return require_utc(parsed, field_name)
    except ValueError as exc:
        raise MetadataPreflightError(
            "NO_GO_TECHNICAL_PREFLIGHT", f"{field_name} is not a valid UTC timestamp"
        ) from exc


def _positive_decimal(value: object, *, field_name: str) -> Decimal:
    if isinstance(value, bool) or value is None:
        raise MetadataPreflightError("NO_GO_INSTRUMENTS", f"{field_name} is missing")
    try:
        parsed = Decimal(str(value))
    except (InvalidOperation, ValueError) as exc:
        raise MetadataPreflightError("NO_GO_INSTRUMENTS", f"{field_name} is invalid") from exc
    if not parsed.is_finite() or parsed <= 0:
        raise MetadataPreflightError("NO_GO_INSTRUMENTS", f"{field_name} must be positive")
    return parsed


def _require_result(result: CaptureResult, *, method: str) -> object:
    if result.method != method or not result.body_complete or result.failure_code is not None:
        raise MetadataPreflightError(
            "NO_GO_TECHNICAL_PREFLIGHT",
            f"{method} did not produce one complete, validated public response",
        )
    if result.jsonrpc_result is None:
        raise MetadataPreflightError(
            "NO_GO_TECHNICAL_PREFLIGHT", f"{method} returned no JSON-RPC result"
        )
    return result.jsonrpc_result


def _active_product_row(
    row: object,
    *,
    kind: str,
    source_session_id: str,
    source_record_id: str,
    source_sequence: int,
    source_record_sha256: str,
    available_at_utc: datetime,
) -> OptionInstrumentMetadata | FutureInstrumentMetadata | None:
    if type(row) is not dict:
        return None
    item = row
    if item.get("kind") != kind or item.get("base_currency") != "BTC":
        instrument_name = item.get("instrument_name")
        if isinstance(instrument_name, str) and instrument_name.startswith("BTC_USDC-"):
            raise MetadataPreflightError(
                "NO_GO_INSTRUMENTS",
                "BTC_USDC catalog row conflicts with its requested kind or base",
            )
        return None
    expiry_ms = item.get("expiration_timestamp")
    if type(expiry_ms) is not int:
        instrument_name = item.get("instrument_name")
        if isinstance(instrument_name, str) and instrument_name.startswith("BTC_USDC-"):
            raise MetadataPreflightError(
                "NO_GO_INSTRUMENTS", "BTC instrument has no exact expiry timestamp"
            )
        return None
    try:
        expiry = utc_from_epoch_ms(expiry_ms)
    except (ValueError, OverflowError, OSError) as exc:
        raise MetadataPreflightError("NO_GO_INSTRUMENTS", "instrument expiry is invalid") from exc
    if expiry != TARGET_EXPIRY_UTC:
        return None

    name = item.get("instrument_name")
    if not isinstance(name, str) or not (
        is_allowlisted_option_id(name) if kind == "option" else is_allowlisted_future_id(name)
    ):
        raise MetadataPreflightError(
            "NO_GO_INSTRUMENTS", f"target {kind} has an invalid BTC_USDC instrument identity"
        )
    if (
        item.get("quote_currency") != "USDC"
        or item.get("settlement_currency") != "USDC"
        or item.get("counter_currency") != "USDC"
        or item.get("price_index") != "btc_usdc"
        or item.get("instrument_type") != "linear"
        or item.get("settlement_period") != "day"
    ):
        raise MetadataPreflightError(
            "NO_GO_INSTRUMENTS",
            f"{name} is not verified as a daily BTC_USDC linear product on btc_usdc",
        )
    if item.get("is_active") is not True or item.get("state") != "open":
        return None
    if source_record_sha256 is None or not _SHA256.fullmatch(source_record_sha256):
        raise MetadataPreflightError(
            "NO_GO_TECHNICAL_PREFLIGHT", "catalog response hash is invalid"
        )

    _validate_tick_metadata(item, instrument_name=name)

    if kind == "future":
        _positive_decimal(item.get("min_trade_amount"), field_name=f"{name} minimum amount")
        _positive_decimal(item.get("contract_size"), field_name=f"{name} contract size")
        return FutureInstrumentMetadata(
            instrument_id=name,
            expiration_utc=expiry,
            is_active=True,
            base_currency="BTC",
            quote_currency="USDC",
            settlement_currency="USDC",
            available_at_utc=available_at_utc,
            source_session_id=source_session_id,
            source_record_id=source_record_id,
            source_sequence=source_sequence,
            source_record_sha256=source_record_sha256,
        )

    option_type = item.get("option_type")
    if option_type not in {"call", "put"}:
        raise MetadataPreflightError("NO_GO_INSTRUMENTS", f"{name} has an invalid option type")
    return OptionInstrumentMetadata(
        instrument_id=name,
        expiration_utc=expiry,
        is_active=True,
        base_currency="BTC",
        quote_currency="USDC",
        settlement_currency="USDC",
        available_at_utc=available_at_utc,
        source_session_id=source_session_id,
        source_record_id=source_record_id,
        source_sequence=source_sequence,
        source_record_sha256=source_record_sha256,
        strike_usdc_per_btc=_positive_decimal(item.get("strike"), field_name=f"{name} strike"),
        option_type=option_type,
        min_trade_amount_btc=_positive_decimal(
            item.get("min_trade_amount"), field_name=f"{name} minimum amount"
        ),
        contract_size_btc_per_contract=_positive_decimal(
            item.get("contract_size"), field_name=f"{name} contract size"
        ),
    )


def _validate_tick_metadata(item: dict[str, object], *, instrument_name: str) -> None:
    minimum_tick = _positive_decimal(
        item.get("tick_size"), field_name=f"{instrument_name} tick size"
    )
    steps = item.get("tick_size_steps")
    if type(steps) is not list:
        raise MetadataPreflightError(
            "NO_GO_INSTRUMENTS", f"{instrument_name} tick-size steps are missing or malformed"
        )
    previous_threshold = Decimal("0")
    for index, step in enumerate(steps):
        if type(step) is not dict:
            raise MetadataPreflightError(
                "NO_GO_INSTRUMENTS", f"{instrument_name} tick-size step {index} is malformed"
            )
        threshold = _positive_decimal(
            step.get("above_price"), field_name=f"{instrument_name} tick-size threshold"
        )
        tick = _positive_decimal(
            step.get("tick_size"), field_name=f"{instrument_name} stepped tick size"
        )
        if threshold <= previous_threshold or tick % minimum_tick != 0:
            raise MetadataPreflightError(
                "NO_GO_INSTRUMENTS",
                f"{instrument_name} tick-size steps are unordered or not multiples "
                "of the base tick",
            )
        previous_threshold = threshold


def _serialize_dataclass(
    value: OptionInstrumentMetadata | FutureInstrumentMetadata | ProfileIndexObservation,
) -> dict[str, object]:
    serialized: dict[str, object] = {}
    for field in fields(value):
        item = getattr(value, field.name)
        if isinstance(item, datetime):
            serialized[field.name] = item.astimezone(UTC).isoformat().replace("+00:00", "Z")
        elif isinstance(item, Decimal):
            serialized[field.name] = format(item, "f")
        else:
            serialized[field.name] = item
    return serialized


def profile_to_document(profile: ProspectivePairCaptureProfile) -> dict[str, object]:
    validate_prospective_pair_capture_profile(profile)
    return {
        "schema": METADATA_PROFILE_SCHEMA,
        "mission_id": MISSION_ID,
        "profile_id": profile.profile_id,
        "opportunity_id": profile.opportunity_id,
        "decision_cutoff_utc": profile.decision_cutoff_utc.isoformat().replace("+00:00", "Z"),
        "target_expiry_utc": profile.target_expiry_utc.isoformat().replace("+00:00", "Z"),
        "option_metadata": [_serialize_dataclass(item) for item in profile.option_metadata],
        "candidate_strikes_usdc_per_btc": [
            format(item, "f") for item in profile.candidate_strikes_usdc_per_btc
        ],
        "option_ids": list(profile.option_ids),
        "prearm_index_observation": _serialize_dataclass(profile.prearm_index_observation),
        "future_metadata": _serialize_dataclass(profile.future_metadata),
        "channels": list(profile.channels),
        "profile_sha256": profile.profile_sha256,
        "launch_authorized": False,
        "order_authority_enabled": False,
        "live_enabled": False,
    }


def _profile_from_document(document: object) -> ProspectivePairCaptureProfile:
    if type(document) is not dict:
        raise ValueError("prospective profile document must be a JSON object")
    expected_keys = {
        "schema",
        "mission_id",
        "profile_id",
        "opportunity_id",
        "decision_cutoff_utc",
        "target_expiry_utc",
        "option_metadata",
        "candidate_strikes_usdc_per_btc",
        "option_ids",
        "prearm_index_observation",
        "future_metadata",
        "channels",
        "profile_sha256",
        "launch_authorized",
        "order_authority_enabled",
        "live_enabled",
    }
    if set(document) != expected_keys:
        raise ValueError("prospective profile document has missing or unexpected fields")
    if (
        document["schema"] != METADATA_PROFILE_SCHEMA
        or document["mission_id"] != MISSION_ID
        or document["profile_id"] != PROSPECTIVE_PAIR_CAPTURE_PROFILE_ID
        or document["decision_cutoff_utc"] != "2026-10-16T09:00:00Z"
        or document["target_expiry_utc"] != "2026-10-17T08:00:00Z"
        or document["launch_authorized"] is not False
        or document["order_authority_enabled"] is not False
        or document["live_enabled"] is not False
    ):
        raise ValueError("prospective profile is outside this diagnostic authorization")

    def option_from_document(value: object) -> OptionInstrumentMetadata:
        if type(value) is not dict:
            raise ValueError("option metadata entry must be an object")
        expected = {field.name for field in fields(OptionInstrumentMetadata)}
        if set(value) != expected:
            raise ValueError("option metadata entry has missing or unexpected fields")
        return OptionInstrumentMetadata(
            instrument_id=_required_string(value, "instrument_id"),
            expiration_utc=_parse_utc(value.get("expiration_utc"), field_name="option expiry"),
            strike_usdc_per_btc=_document_decimal(value, "strike_usdc_per_btc"),
            option_type=_required_string(value, "option_type"),  # type: ignore[arg-type]
            is_active=_required_bool(value, "is_active"),
            base_currency=_required_string(value, "base_currency"),
            quote_currency=_required_string(value, "quote_currency"),
            settlement_currency=_required_string(value, "settlement_currency"),
            min_trade_amount_btc=_document_decimal(value, "min_trade_amount_btc"),
            contract_size_btc_per_contract=_document_decimal(
                value, "contract_size_btc_per_contract"
            ),
            available_at_utc=_parse_utc(
                value.get("available_at_utc"), field_name="option metadata availability"
            ),
            source_session_id=_required_string(value, "source_session_id"),
            source_record_id=_required_string(value, "source_record_id"),
            source_sequence=_required_positive_int(value, "source_sequence"),
            source_record_sha256=_required_string(value, "source_record_sha256"),
        )

    def future_from_document(value: object) -> FutureInstrumentMetadata:
        if type(value) is not dict:
            raise ValueError("future metadata entry must be an object")
        expected = {field.name for field in fields(FutureInstrumentMetadata)}
        if set(value) != expected:
            raise ValueError("future metadata entry has missing or unexpected fields")
        return FutureInstrumentMetadata(
            instrument_id=_required_string(value, "instrument_id"),
            expiration_utc=_parse_utc(value.get("expiration_utc"), field_name="future expiry"),
            is_active=_required_bool(value, "is_active"),
            base_currency=_required_string(value, "base_currency"),
            quote_currency=_required_string(value, "quote_currency"),
            settlement_currency=_required_string(value, "settlement_currency"),
            available_at_utc=_parse_utc(
                value.get("available_at_utc"), field_name="future metadata availability"
            ),
            source_session_id=_required_string(value, "source_session_id"),
            source_record_id=_required_string(value, "source_record_id"),
            source_sequence=_required_positive_int(value, "source_sequence"),
            source_record_sha256=_required_string(value, "source_record_sha256"),
        )

    raw_index = document["prearm_index_observation"]
    if type(raw_index) is not dict:
        raise ValueError("prearm index observation must be an object")
    if set(raw_index) != {field.name for field in fields(ProfileIndexObservation)}:
        raise ValueError("prearm index observation has missing or unexpected fields")
    index = ProfileIndexObservation(
        index_name=_required_string(raw_index, "index_name"),
        price_usdc_per_btc=_document_decimal(raw_index, "price_usdc_per_btc"),
        exchange_time_utc=(
            _parse_utc(raw_index.get("exchange_time_utc"), field_name="index exchange time")
            if raw_index.get("exchange_time_utc") is not None
            else None
        ),
        available_at_utc=_parse_utc(
            raw_index.get("available_at_utc"), field_name="index availability"
        ),
        source_session_id=_required_string(raw_index, "source_session_id"),
        source_record_id=_required_string(raw_index, "source_record_id"),
        source_sequence=_required_positive_int(raw_index, "source_sequence"),
        source_record_sha256=_required_string(raw_index, "source_record_sha256"),
        source_integrity_valid=_required_bool(raw_index, "source_integrity_valid"),
        sequence_gap_free=_required_bool(raw_index, "sequence_gap_free"),
    )
    options = document["option_metadata"]
    if type(options) is not list:
        raise ValueError("option metadata must be an array")
    profile = build_prospective_pair_capture_profile(
        decision_cutoff_utc=_parse_utc(
            document.get("decision_cutoff_utc"), field_name="decision cutoff"
        ),
        prearm_index_observation=index,
        option_metadata=tuple(option_from_document(item) for item in options),
        future_metadata=(future_from_document(document["future_metadata"]),),
    )
    if (
        profile.profile_id != document["profile_id"]
        or profile.opportunity_id != document["opportunity_id"]
        or profile.target_expiry_utc.isoformat().replace("+00:00", "Z")
        != document["target_expiry_utc"]
        or list(profile.option_ids) != document["option_ids"]
        or list(profile.channels) != document["channels"]
        or [format(item, "f") for item in profile.candidate_strikes_usdc_per_btc]
        != document["candidate_strikes_usdc_per_btc"]
        or profile.profile_sha256 != document["profile_sha256"]
    ):
        raise ValueError("prospective profile fields do not reproduce the stored profile hash")
    return profile


def _required_string(document: dict[str, object], name: str) -> str:
    value = document.get(name)
    if type(value) is not str or not value:
        raise ValueError(f"{name} must be a non-empty string")
    return value


def _required_bool(document: dict[str, object], name: str) -> bool:
    value = document.get(name)
    if type(value) is not bool:
        raise ValueError(f"{name} must be a boolean")
    return value


def _required_positive_int(document: dict[str, object], name: str) -> int:
    value = document.get(name)
    if type(value) is not int or value < 1:
        raise ValueError(f"{name} must be a positive integer")
    return value


def _document_decimal(document: dict[str, object], name: str) -> Decimal:
    value = document.get(name)
    if type(value) is not str:
        raise ValueError(f"{name} must be stored as an exact decimal string")
    try:
        return Decimal(value)
    except InvalidOperation as exc:
        raise ValueError(f"{name} is not a decimal string") from exc


def _read_regular_file(path: Path) -> bytes:
    info = path.lstat()
    if not path.is_file() or path.is_symlink():
        raise ValueError(f"{path.name} must be a regular non-symlink file")
    if info.st_size > 20 * 1024 * 1024:
        raise ValueError(f"{path.name} exceeds the evidence verification size cap")
    return path.read_bytes()


def _verify_profile_bundle(profile_path: Path, profile: ProspectivePairCaptureProfile) -> None:
    directory = profile_path.parent
    if profile_path.name != "profile.json" or directory.is_symlink() or not directory.is_dir():
        raise ValueError("prospective profile must be in its regular metadata evidence directory")
    receipt_bytes = _read_regular_file(directory / "receipt.json")
    sidecar = _read_regular_file(directory / "receipt.sha256").decode("ascii").strip()
    receipt_hash = hashlib.sha256(receipt_bytes).hexdigest()
    if sidecar != f"{receipt_hash}  receipt.json":
        raise ValueError("metadata receipt sidecar does not match receipt.json")
    receipt = _strict_json_loads(receipt_bytes)
    if type(receipt) is not dict or receipt.get("mission_id") != MISSION_ID:
        raise ValueError("metadata receipt mission identity is invalid")
    if receipt.get("classification") != "PREPARED_WAITING_OWNER_TRIGGER":
        raise ValueError("metadata receipt is not a prepared diagnostic profile")
    files = receipt.get("file_hashes")
    if type(files) is not dict:
        raise ValueError("metadata receipt has no file hash map")
    required_files = {
        "preflight-claim.json",
        "profile.json",
        "request-ledger.jsonl",
        "response-bodies.pack",
    }
    if set(files) != required_files:
        raise ValueError("metadata receipt file hash map is incomplete or unexpected")
    for name in required_files:
        path = directory / name
        if files.get(name) != _sha256_file(path):
            raise ValueError(f"prepared metadata artifact hash mismatch: {name}")
    claim = _strict_json_loads(_read_regular_file(directory / "preflight-claim.json"))
    if (
        type(claim) is not dict
        or claim.get("mission_id") != MISSION_ID
        or claim.get("authorized_instrument_list_requests") != 2
        or claim.get("authorized_index_reference_requests") != 1
        or claim.get("attempt_claim_consumed") is not True
        or claim.get("retry_allowed") is not False
    ):
        raise ValueError("metadata preflight one-use claim is invalid")
    profile_bytes = _read_regular_file(profile_path)
    if files.get("profile.json") != hashlib.sha256(profile_bytes).hexdigest():
        raise ValueError("profile file hash differs from metadata receipt")
    if receipt.get("profile_sha256") != profile.profile_sha256:
        raise ValueError("profile hash differs from metadata receipt")
    attempts = receipt.get("attempts")
    if type(attempts) is not list or len(attempts) != 3:
        raise ValueError("prepared metadata receipt must contain exactly three public attempts")
    expected_requests = (
        (
            "public/get_instruments",
            {"currency": "USDC", "kind": "option", "expired": False},
        ),
        (
            "public/get_instruments",
            {"currency": "USDC", "kind": "future", "expired": False},
        ),
        ("public/get_index_price", {"index_name": "btc_usdc"}),
    )
    if (
        receipt.get("authorized_instrument_list_attempts") != 2
        or receipt.get("actual_instrument_list_attempts") != 2
        or receipt.get("actual_index_attempts") != 1
        or receipt.get("reserved_instrument_list_requests") != 2
        or receipt.get("reserved_index_reference_requests") != 1
        or receipt.get("request_attempt_counts_complete") is not True
        or receipt.get("decision_cutoff_utc") != "2026-10-16T09:00:00Z"
        or receipt.get("target_expiry_utc") != "2026-10-17T08:00:00Z"
        or type(receipt.get("metadata_session_id")) is not str
    ):
        raise ValueError("prepared metadata receipt request counts are inconsistent")
    ledger_bytes = _read_regular_file(directory / "request-ledger.jsonl")
    ledger_entries = tuple(
        _strict_json_loads(line) for line in ledger_bytes.splitlines() if line.strip()
    )
    if len(ledger_entries) != 6:
        raise ValueError("metadata request ledger must contain three reservations and results")
    ledger_attempt_ids: list[object] = []
    verified_attempts: list[dict[str, object]] = []
    response_results: list[object] = []
    for request_id, (reservation, result) in enumerate(
        zip(ledger_entries[::2], ledger_entries[1::2], strict=True), start=1
    ):
        expected_method, expected_params = expected_requests[request_id - 1]
        if (
            type(reservation) is not dict
            or reservation.get("event") != "RESERVED"
            or reservation.get("request_id") != request_id
            or reservation.get("method") != expected_method
            or reservation.get("params") != expected_params
            or reservation.get("retry_count") != 0
            or reservation.get("redirect_count") != 0
            or reservation.get("timeout_seconds") != 20.0
            or reservation.get("tls_verification") != "REQUIRED"
            or type(reservation.get("attempt_id")) is not str
            or type(result) is not dict
            or result.get("event") != "RESULT"
            or result.get("request_id") != request_id
            or result.get("method") != expected_method
            or result.get("params") != expected_params
            or result.get("attempt_id") != reservation.get("attempt_id")
            or result.get("failure_code") is not None
            or result.get("transport_error") is not None
            or type(result.get("attempt_id")) is not str
        ):
            raise ValueError(
                "metadata request ledger does not prove the exact bounded request plan"
            )
        ledger_attempt_ids.append(result["attempt_id"])
    with (directory / "response-bodies.pack").open("rb") as stream:
        if stream.read(len(BODY_PACK_MAGIC)) != BODY_PACK_MAGIC:
            raise ValueError("prepared response pack magic is invalid")
        for request_id, (
            attempt,
            (expected_method_for_attempt, expected_params_for_attempt),
        ) in enumerate(zip(attempts, expected_requests, strict=True), start=1):
            if (
                type(attempt) is not dict
                or attempt.get("method") != expected_method_for_attempt
                or attempt.get("params") != expected_params_for_attempt
                or attempt.get("request_id") != request_id
                or attempt.get("http_status") != 200
                or attempt.get("failure_code") is not None
                or attempt.get("jsonrpc_response_id") != request_id
                or attempt.get("attempt_id") != ledger_attempt_ids[request_id - 1]
            ):
                raise ValueError("prepared metadata receipt request order is invalid")
            attempt_document = cast(dict[str, object], attempt)
            verified_attempts.append(attempt_document)
            if attempt.get("body_complete") is not True:
                raise ValueError("prepared metadata response body is incomplete")
            request_body = attempt.get("request_body_utf8")
            if type(request_body) is not str:
                raise ValueError("prepared metadata request body is missing")
            request_document_value = _strict_json_loads(request_body)
            if type(request_document_value) is not dict:
                raise ValueError("prepared metadata request body is not a JSON object")
            request_document = cast(dict[str, object], request_document_value)
            if (
                request_document.get("jsonrpc") != "2.0"
                or request_document.get("id") != request_id
                or request_document.get("method") != expected_method_for_attempt
                or request_document.get("params") != expected_params_for_attempt
            ):
                raise ValueError("prepared metadata request body differs from its authorization")
            offset = attempt.get("body_pack_offset")
            length = attempt.get("retained_body_bytes")
            body_hash = attempt.get("retained_body_sha256")
            if type(offset) is not int or type(length) is not int or type(body_hash) is not str:
                raise ValueError("prepared metadata body identity is incomplete")
            if not _SHA256.fullmatch(body_hash):
                raise ValueError("prepared metadata body hash is malformed")
            stream.seek(offset - 4)
            frame_length = int.from_bytes(stream.read(4), "big")
            body = stream.read(frame_length)
            if (
                frame_length != length
                or hashlib.sha256(body).hexdigest() != body_hash
                or type(_strict_json_loads(body)) is not dict
            ):
                raise ValueError("prepared metadata response readback/hash verification failed")
            response = _strict_json_loads(body)
            if (
                type(response) is not dict
                or response.get("jsonrpc") != "2.0"
                or response.get("id") != request_id
                or "result" not in response
                or "error" in response
            ):
                raise ValueError("prepared metadata response JSON-RPC identity is invalid")
            response_document = cast(dict[str, object], response)
            response_results.append(response_document["result"])

    metadata_session_id = _required_string(receipt, "metadata_session_id")

    def response_provenance(request_index: int, *, label: str) -> tuple[str, int, str, datetime]:
        attempt = verified_attempts[request_index]
        attempt_id = _required_string(attempt, "attempt_id")
        request_sequence = _required_positive_int(attempt, "request_id")
        body_sha256 = _required_string(attempt, "retained_body_sha256")
        if not _SHA256.fullmatch(body_sha256):
            raise ValueError(f"{label} raw response hash is invalid")
        available_at = _parse_utc(
            attempt.get("evidence_available_at_utc"),
            field_name=f"{label} evidence availability",
        )
        return attempt_id, request_sequence, body_sha256, available_at

    option_attempt = response_provenance(0, label="options catalog")
    future_attempt = response_provenance(1, label="futures catalog")
    index_attempt = response_provenance(2, label="index reference")
    option_catalog = response_results[0]
    future_catalog = response_results[1]
    if type(option_catalog) is not list or type(future_catalog) is not list:
        raise ValueError("raw catalog response results are not arrays")
    raw_index = response_results[2]
    if type(raw_index) is not dict:
        raise ValueError("raw btc_usdc index response is not an object")

    options: list[OptionInstrumentMetadata] = []
    for row in option_catalog:
        parsed = _active_product_row(
            row,
            kind="option",
            source_session_id=metadata_session_id,
            source_record_id=option_attempt[0],
            source_sequence=option_attempt[1],
            source_record_sha256=option_attempt[2],
            available_at_utc=option_attempt[3],
        )
        if isinstance(parsed, OptionInstrumentMetadata):
            options.append(parsed)

    futures: list[FutureInstrumentMetadata] = []
    for row in future_catalog:
        parsed = _active_product_row(
            row,
            kind="future",
            source_session_id=metadata_session_id,
            source_record_id=future_attempt[0],
            source_sequence=future_attempt[1],
            source_record_sha256=future_attempt[2],
            available_at_utc=future_attempt[3],
        )
        if isinstance(parsed, FutureInstrumentMetadata):
            futures.append(parsed)

    target_options = {(item.strike_usdc_per_btc, item.option_type) for item in options}
    paired_strikes = {
        strike
        for strike, _side in target_options
        if (strike, "call") in target_options and (strike, "put") in target_options
    }
    if len(paired_strikes) < 3 or len(futures) != 1:
        raise ValueError("raw catalog responses do not contain the frozen three-strike profile")

    index_observation = _index_observation_from_response(
        raw_index,
        source_session_id=metadata_session_id,
        source_record_id=index_attempt[0],
        source_sequence=index_attempt[1],
        source_record_sha256=index_attempt[2],
        available_at_utc=index_attempt[3],
    )
    rebuilt_profile = build_prospective_pair_capture_profile(
        decision_cutoff_utc=profile.decision_cutoff_utc,
        prearm_index_observation=index_observation,
        option_metadata=tuple(options),
        future_metadata=(futures[0],),
    )
    if profile_to_document(rebuilt_profile) != profile_to_document(profile):
        raise ValueError("frozen profile values do not reproduce from hash-bound raw responses")
    by_id = {
        item["instrument_name"]: item
        for item in option_catalog + future_catalog
        if type(item) is dict and type(item.get("instrument_name")) is str
    }
    expected_summary = [
        _summary_metadata(by_id[item.instrument_id]) for item in rebuilt_profile.option_metadata
    ]
    expected_summary.append(_summary_metadata(by_id[rebuilt_profile.future_metadata.instrument_id]))
    if receipt.get("selected_instruments") != expected_summary or receipt.get("channels") != list(
        rebuilt_profile.channels
    ):
        raise ValueError("receipt selection summary differs from the raw-response-derived profile")


def load_prepared_profile(profile_path: Path) -> ProspectivePairCaptureProfile:
    raw = _read_regular_file(profile_path)
    try:
        document = _strict_json_loads(raw)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError("prospective profile is not valid JSON") from exc
    profile = _profile_from_document(document)
    _verify_profile_bundle(profile_path, profile)
    return profile


def _summary_metadata(item: dict[str, object]) -> dict[str, object]:
    names = (
        "instrument_name",
        "kind",
        "state",
        "is_active",
        "base_currency",
        "quote_currency",
        "settlement_currency",
        "counter_currency",
        "price_index",
        "instrument_type",
        "settlement_period",
        "option_type",
        "expiration_timestamp",
        "strike",
        "contract_size",
        "min_trade_amount",
        "tick_size",
        "tick_size_steps",
    )
    return {name: item[name] for name in names if name in item}


def _request_ledger_counts(path: Path) -> tuple[dict[str, int], dict[str, int], bool]:
    reserved: dict[str, int] = {}
    completed: dict[str, int] = {}
    reserved_ids: set[str] = set()
    completed_ids: set[str] = set()
    for line in _read_regular_file(path).splitlines():
        if not line.strip():
            continue
        entry = _strict_json_loads(line)
        if type(entry) is not dict:
            raise ValueError("metadata request ledger entry is not an object")
        event = entry.get("event")
        method = entry.get("method")
        attempt_id = entry.get("attempt_id")
        if type(method) is not str or type(attempt_id) is not str:
            raise ValueError("metadata request ledger entry lacks method or attempt identity")
        if event == "RESERVED":
            reserved[method] = reserved.get(method, 0) + 1
            reserved_ids.add(attempt_id)
        elif event == "RESULT":
            completed[method] = completed.get(method, 0) + 1
            completed_ids.add(attempt_id)
        else:
            raise ValueError("metadata request ledger contains an unsupported event")
    return reserved, completed, reserved_ids == completed_ids


def _index_observation_from_response(
    raw_index: object,
    *,
    source_session_id: str,
    source_record_id: str,
    source_sequence: int,
    source_record_sha256: str,
    available_at_utc: datetime,
) -> ProfileIndexObservation:
    if type(raw_index) is not dict or raw_index.get("index_name", "btc_usdc") != "btc_usdc":
        raise MetadataPreflightError("NO_GO_INSTRUMENTS", "btc_usdc index identity is invalid")
    timestamp = raw_index.get("timestamp")
    if timestamp is not None and (type(timestamp) is not int or timestamp <= 0):
        raise MetadataPreflightError("NO_GO_INSTRUMENTS", "btc_usdc index timestamp is invalid")
    if not _SHA256.fullmatch(source_record_sha256):
        raise MetadataPreflightError("NO_GO_TECHNICAL_PREFLIGHT", "index response hash is invalid")
    return ProfileIndexObservation(
        index_name="btc_usdc",
        price_usdc_per_btc=_positive_decimal(
            raw_index.get("index_price"), field_name="btc_usdc index price"
        ),
        exchange_time_utc=utc_from_epoch_ms(timestamp) if timestamp is not None else None,
        available_at_utc=available_at_utc,
        source_session_id=source_session_id,
        source_record_id=source_record_id,
        source_sequence=source_sequence,
        source_record_sha256=source_record_sha256,
        source_integrity_valid=True,
        sequence_gap_free=True,
    )


def prepare_diagnostic_profile(
    output_dir: Path,
    *,
    transport_factory: TransportFactory | None = None,
) -> dict[str, object]:
    """Make one options catalog, one futures catalog, and one btc_usdc index request."""

    if output_dir.resolve(strict=False) != METADATA_PREFLIGHT_OUTPUT_DIR.resolve(strict=False):
        raise ValueError("metadata preflight must use its mission-fixed one-use output directory")
    if output_dir.exists() or output_dir.is_symlink():
        raise FileExistsError("metadata preflight output already exists; refusing reuse")
    output_dir.mkdir(parents=True, exist_ok=False)
    _write_create_only(
        output_dir / "preflight-claim.json",
        _canonical_json_bytes(
            {
                "mission_id": MISSION_ID,
                "authorized_instrument_list_requests": 2,
                "authorized_index_reference_requests": 1,
                "attempt_claim_consumed": True,
                "retry_allowed": False,
            }
        ),
    )
    store = CaptureStore(output_dir)
    store.create()
    limits = CaptureLimits(
        timeout_seconds=20.0,
        max_body_bytes=MAX_METADATA_RESPONSE_BYTES,
        max_retained_body_bytes=MAX_METADATA_TOTAL_BYTES,
        max_attempts=3,
    )
    attempts: list[CaptureResult] = []
    options: list[OptionInstrumentMetadata] = []
    futures: list[FutureInstrumentMetadata] = []
    index_observation: ProfileIndexObservation | None = None
    profile: ProspectivePairCaptureProfile | None = None
    classification = "NO_GO_TECHNICAL_PREFLIGHT"
    failure: str | None = None
    selected_summary: list[dict[str, object]] = []
    metadata_session_id = f"ov1md-{uuid.uuid4().hex}"
    request_plan = (
        ("public/get_instruments", {"currency": "USDC", "kind": "option", "expired": False}),
        ("public/get_instruments", {"currency": "USDC", "kind": "future", "expired": False}),
    )
    try:
        for request_id, (method, params) in enumerate(request_plan, start=1):
            attempt = capture_once(
                store,
                mission_id=MISSION_ID,
                method=method,
                params=params,
                request_id=request_id,
                limits=limits,
                transport_factory=transport_factory,
            )
            attempts.append(attempt)
        option_catalog = _require_result(attempts[0], method="public/get_instruments")
        future_catalog = _require_result(attempts[1], method="public/get_instruments")
        if type(option_catalog) is not list or type(future_catalog) is not list:
            raise MetadataPreflightError("NO_GO_INSTRUMENTS", "catalog response shape is invalid")

        option_result = attempts[0]
        future_result = attempts[1]
        option_available = _parse_utc(
            option_result.evidence_available_at_utc, field_name="options evidence availability"
        )
        future_available = _parse_utc(
            future_result.evidence_available_at_utc, field_name="futures evidence availability"
        )
        for row in option_catalog:
            parsed = _active_product_row(
                row,
                kind="option",
                source_session_id=metadata_session_id,
                source_record_id=option_result.attempt_id,
                source_sequence=option_result.request_id,
                source_record_sha256=option_result.retained_body_sha256 or "",
                available_at_utc=option_available,
            )
            if isinstance(parsed, OptionInstrumentMetadata):
                options.append(parsed)
        for row in future_catalog:
            parsed = _active_product_row(
                row,
                kind="future",
                source_session_id=metadata_session_id,
                source_record_id=future_result.attempt_id,
                source_sequence=future_result.request_id,
                source_record_sha256=future_result.retained_body_sha256 or "",
                available_at_utc=future_available,
            )
            if isinstance(parsed, FutureInstrumentMetadata):
                futures.append(parsed)

        target_options = {(item.strike_usdc_per_btc, item.option_type) for item in options}
        paired_strikes = {
            strike
            for strike, side in target_options
            if (strike, "call") in target_options and (strike, "put") in target_options
        }
        if len(paired_strikes) < 3 or len(futures) != 1:
            raise MetadataPreflightError(
                "NO_GO_INSTRUMENTS",
                "the exact active expiry lacks three paired strikes or one "
                "unambiguous matching future",
            )

        index_result = capture_once(
            store,
            mission_id=MISSION_ID,
            method="public/get_index_price",
            params={"index_name": "btc_usdc"},
            request_id=3,
            limits=limits,
            transport_factory=transport_factory,
        )
        attempts.append(index_result)
        raw_index = _require_result(index_result, method="public/get_index_price")
        index_available = _parse_utc(
            index_result.evidence_available_at_utc, field_name="index evidence availability"
        )
        index_observation = _index_observation_from_response(
            raw_index,
            source_session_id=metadata_session_id,
            source_record_id=index_result.attempt_id,
            source_sequence=index_result.request_id,
            source_record_sha256=index_result.retained_body_sha256 or "",
            available_at_utc=index_available,
        )
        profile = build_prospective_pair_capture_profile(
            decision_cutoff_utc=DECISION_CUTOFF_UTC,
            prearm_index_observation=index_observation,
            option_metadata=tuple(options),
            future_metadata=tuple(futures),
        )
        by_id = {item["instrument_name"]: item for item in option_catalog + future_catalog}
        selected_summary = [
            _summary_metadata(by_id[option.instrument_id]) for option in profile.option_metadata
        ]
        selected_summary.append(_summary_metadata(by_id[profile.future_metadata.instrument_id]))
        profile_bytes = _canonical_json_bytes(profile_to_document(profile))
        _write_create_only(output_dir / "profile.json", profile_bytes)
        classification = "PREPARED_WAITING_OWNER_TRIGGER"
    except MetadataPreflightError as exc:
        classification = exc.classification
        failure = str(exc)
    except Exception as exc:
        classification = "NO_GO_TECHNICAL_PREFLIGHT"
        failure = f"{type(exc).__name__}: {str(exc)[:256]}"

    artifacts: dict[str, str] = {}
    for name in (
        "preflight-claim.json",
        "request-ledger.jsonl",
        "response-bodies.pack",
        "profile.json",
    ):
        path = output_dir / name
        if path.exists() and path.is_file() and not path.is_symlink():
            artifacts[name] = _sha256_file(path)
    try:
        reserved_counts, completed_counts, request_counts_complete = _request_ledger_counts(
            output_dir / "request-ledger.jsonl"
        )
    except (OSError, ValueError, TypeError) as exc:
        classification = "NO_GO_TECHNICAL_PREFLIGHT"
        failure = f"request ledger could not be reconciled: {type(exc).__name__}"
        reserved_counts, completed_counts, request_counts_complete = {}, {}, False
    receipt: dict[str, object] = {
        "mission_id": MISSION_ID,
        "classification": classification,
        "retry_allowed": False,
        "metadata_session_id": metadata_session_id,
        "decision_cutoff_utc": DECISION_CUTOFF_UTC.isoformat().replace("+00:00", "Z"),
        "target_expiry_utc": TARGET_EXPIRY_UTC.isoformat().replace("+00:00", "Z"),
        "authorized_instrument_list_attempts": 2,
        "actual_instrument_list_attempts": (
            completed_counts.get("public/get_instruments", 0) if request_counts_complete else None
        ),
        "actual_index_attempts": (
            completed_counts.get("public/get_index_price", 0) if request_counts_complete else None
        ),
        "reserved_instrument_list_requests": reserved_counts.get("public/get_instruments", 0),
        "reserved_index_reference_requests": reserved_counts.get("public/get_index_price", 0),
        "request_attempt_counts_complete": request_counts_complete,
        "attempts": [attempt.to_json_value() for attempt in attempts],
        "profile_sha256": profile.profile_sha256 if profile is not None else None,
        "selected_instruments": selected_summary,
        "channels": list(profile.channels) if profile is not None else [],
        "source_time_limitations": [
            "request, response, and evidence-availability timestamps use the local host clock",
            (
                "public/get_index_price omits an exchange timestamp; any explicitly returned "
                "timestamp is venue-provided and is not independent UTC proof"
            ),
            "no absolute UTC uncertainty bound is established by this preflight",
        ],
        "metadata_units": {
            "price_and_option_strike": "USDC quote currency; option strike is USDC per BTC",
            "option_min_trade_amount": "BTC underlying amount",
            "option_contract_size": "BTC per contract",
            "future_min_trade_amount_and_contract_size": (
                "BTC underlying quantity units for linear instruments"
            ),
            "tick_size_and_tick_size_steps": "venue-reported quote-price increments",
            "prearm_index_price": (
                "USDC per BTC; exchange timestamp absent unless explicitly returned"
            ),
        },
        "failure": failure,
        "file_hashes": artifacts,
    }
    receipt_bytes = _canonical_json_bytes(receipt)
    _write_create_only(output_dir / "receipt.json", receipt_bytes)
    receipt_hash = hashlib.sha256(receipt_bytes).hexdigest()
    _write_create_only(
        output_dir / "receipt.sha256", f"{receipt_hash}  receipt.json\n".encode("ascii")
    )
    return receipt


def reserve_one_session_output(
    output_root: Path,
    *,
    owner_confirmation: str,
    start_observed_at_utc: datetime,
) -> Path:
    """Consume the one authorized owner start before any WebSocket connection."""

    if owner_confirmation != "START OV1 DIAGNOSTIC SESSION 001":
        raise ValueError("exact owner confirmation phrase is required")
    start_observed = require_utc(start_observed_at_utc, "owner start observation")
    if owner_start_window_state(start_observed) != "START_WINDOW_OPEN":
        raise ValueError("manual start is outside the authorized 60-second pre-cutoff window")
    if output_root.resolve(strict=False) != DIAGNOSTIC_SESSION_OUTPUT_DIR.resolve(strict=False):
        raise ValueError("diagnostic session must use its mission-fixed one-use output directory")
    if (
        output_root.exists()
        or output_root.is_symlink()
        or DIAGNOSTIC_SESSION_CLAIM_PATH.exists()
        or DIAGNOSTIC_SESSION_CLAIM_PATH.is_symlink()
    ):
        raise FileExistsError("diagnostic output path already exists; second sessions are blocked")
    output_root.parent.mkdir(parents=True, exist_ok=True)
    _write_create_only(
        DIAGNOSTIC_SESSION_CLAIM_PATH,
        _canonical_json_bytes(
            {
                "mission_id": MISSION_ID,
                "manual_session_claim_consumed": True,
                "owner_confirmation_phrase": owner_confirmation,
                "owner_identity_cryptographically_verified": False,
                "automatic_launch": False,
                "retry_allowed": False,
            }
        ),
    )
    output_root.mkdir(parents=False, exist_ok=False)
    marker = output_root / "manual-session-consumed.json"
    marker_value = {
        "mission_id": MISSION_ID,
        "session_attempt_reserved_at_utc": start_observed.isoformat().replace("+00:00", "Z"),
        "owner_confirmation_phrase": owner_confirmation,
        "owner_identity_cryptographically_verified": False,
        "automatic_launch": False,
        "retry_allowed": False,
    }
    _write_create_only(marker, _canonical_json_bytes(marker_value))
    return marker


def owner_start_window_state(now_utc: datetime) -> str:
    now = require_utc(now_utc, "owner manual start time")
    if now >= DECISION_CUTOFF_UTC:
        return "MISSED_AUTHORIZED_CUTOFF"
    if now < DECISION_CUTOFF_UTC - timedelta(seconds=60):
        return "WAITING_FOR_AUTHORIZED_START_WINDOW"
    return "START_WINDOW_OPEN"


@dataclass(frozen=True, slots=True)
class ProspectiveCaptureResult:
    status: str
    session_directory: Path
    session_id: str
    manifest_sha256: str | None
    normalized_record_count: int
    elapsed_seconds: float
    error: str | None
    finalization_state: str


async def capture_prepared_profile_once(
    *,
    output_root: Path,
    profile: ProspectivePairCaptureProfile,
    stop_event: Event | None = None,
    duration_seconds: int = DIAGNOSTIC_CAPTURE_SECONDS,
) -> ProspectiveCaptureResult:
    validate_prospective_pair_capture_profile(profile)
    if type(duration_seconds) is not int or not 1 <= duration_seconds <= DIAGNOSTIC_CAPTURE_SECONDS:
        raise ValueError("prospective diagnostic duration must be between 1 and 120 seconds")
    start_monotonic = time.monotonic()
    deadline = start_monotonic + duration_seconds
    session_id = _session_id()
    writer = create_prospective_pair_writer(
        output_root,
        session_id=session_id,
        capture_software_commit=_commit_id(),
        profile=profile,
    )
    status = "DIAGNOSTIC_CAPTURE_FAILED"
    error: str | None = None
    normalized_count = 0
    manifest_hash: str | None = None
    finalization_state = "RAW_SESSION_OPEN"
    continuity_id = "continuity-000"
    try:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            error = "capture deadline elapsed before WebSocket startup"
        else:
            confirmed, got_data, stream_error = await receive_public_prospective_pair_stream(
                writer,
                profile,
                deadline=deadline,
                stop_event=stop_event,
            )
            if _public_stream_result_is_complete(confirmed, got_data, stream_error):
                status = "RAW_CAPTURE_COMPLETE"
            else:
                status = "DIAGNOSTIC_CAPTURE_PARTIAL"
                error = stream_error or "subscription or market-data evidence is incomplete"
    except Exception as exc:
        status = "DIAGNOSTIC_CAPTURE_PARTIAL"
        error = f"{type(exc).__name__}: {str(exc)[:256]}"
        try:
            writer.append_lifecycle(
                "CAPTURE_ERROR",
                details={"exception_type": type(exc).__name__, "reason": error},
                continuity_id=continuity_id,
            )
        except Exception:
            finalization_state = "UNSEALABLE_AFTER_CAPTURE_ERROR"
    try:
        ended_at = writer.stop(
            continuity_id=continuity_id,
            details={
                "target_duration_seconds": duration_seconds,
                "actual_duration_seconds": round(time.monotonic() - start_monotonic, 6),
                "completion_state": "DURATION_COMPLETE"
                if error is None
                else "INTERRUPTED_OR_INCOMPLETE",
                "stop_reason": "DURATION_ELAPSED" if error is None else status,
                "capture_error": error,
            },
        )
        manifest = writer.seal(ended_at_utc=ended_at)
        manifest_hash = manifest.manifest_sha256
        finalization_state = "RAW_SEALED"
    except Exception as exc:
        finalization_state = "UNSEALABLE"
        error = f"finalization {type(exc).__name__}: {str(exc)[:256]}"
        status = "DIAGNOSTIC_CAPTURE_FAILED"

    if manifest_hash is not None:
        try:
            normalized = normalize_session(
                writer.directory,
                require_websocket_frame_envelopes=True,
            )
            replayed = verify_normalized_session(writer.directory)
            if normalized != replayed:
                raise NormalizationError("normalized readback differs from deterministic replay")
            normalized_count = len(replayed)
            if status == "RAW_CAPTURE_COMPLETE":
                status = "RAW_CAPTURE_SEALED_NORMALIZED"
            finalization_state = "SEALED_NORMALIZED"
        except (NormalizationError, OSError, ValueError) as exc:
            status = "DIAGNOSTIC_CAPTURE_PARTIAL"
            error = f"normalization {type(exc).__name__}: {str(exc)[:256]}"
            finalization_state = "RAW_SEALED_NORMALIZATION_FAILED"
    elapsed = time.monotonic() - start_monotonic
    if not math.isfinite(elapsed):
        elapsed = float(duration_seconds)
    return ProspectiveCaptureResult(
        status=status,
        session_directory=writer.directory,
        session_id=session_id,
        manifest_sha256=manifest_hash,
        normalized_record_count=normalized_count,
        elapsed_seconds=elapsed,
        error=error,
        finalization_state=finalization_state,
    )


def capture_prepared_profile_once_sync(
    *, output_root: Path, profile: ProspectivePairCaptureProfile, stop_event: Event | None = None
) -> ProspectiveCaptureResult:
    return asyncio.run(
        capture_prepared_profile_once(
            output_root=output_root,
            profile=profile,
            stop_event=stop_event,
        )
    )
