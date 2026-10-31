"""Fixture-injected, append-only ingestion for prospective BTC_USDC outcomes.

This module deliberately contains no HTTP client. A caller supplies one transport
result, and every accepted outcome is minted only after the request, exact response
bytes, receipt, and local durability marker have been re-read and hash-verified.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from enum import StrEnum
from pathlib import Path
from typing import cast

from ov1.execution.s2_capture_profile import (
    MAX_HTTP_RESPONSE_BYTES,
    MAX_OUTCOME_NORMALIZED_BYTES,
    MAX_OUTCOME_RAW_BYTES,
    S2_CAPTURE_PROFILE_ID,
)
from ov1.market.storage import CaptureIntegrityError, _atomic_create

from .delivery_prices import (
    BTC_USDC_DAILY_EXPIRY_FAMILY,
    BTC_USDC_DELIVERY_SERIES,
    DELIVERY_PRICE_ENDPOINT,
    OFFICIAL_DELIVERY_OUTCOME_VERSION,
    DeliveryPriceEvidenceConflict,
    DeliveryPriceEvidenceError,
    OfficialDeliveryPriceOutcome,
    _issue_official_delivery_price_outcome,
    _mark_conflicted_official_delivery_outcomes,
    _parse_event_date,
    _validate_truth_pack,
    btc_usdc_daily_expiry_utc,
    require_official_delivery_price_outcome,
)

PROSPECTIVE_DELIVERY_OUTCOME_VERSION = "ov1.deribit.prospective_delivery_price_outcome.v1"
PROSPECTIVE_EVIDENCE_PACKAGE_VERSION = "ov1.deribit.prospective_delivery_evidence.v1"
PROSPECTIVE_DURABILITY_AUTHORITY_VERSION = "ov1.local.atomic_create_only_evidence.v1"
PRODUCT_MAPPING_FACT_ID = "settlement.btc_usdc_delivery_index_mapping"
MAX_PROSPECTIVE_RESPONSE_BYTES = min(MAX_HTTP_RESPONSE_BYTES, MAX_OUTCOME_RAW_BYTES)
PUBLIC_DELIVERY_PRICE_PAGE_COUNT = 5
_SHA256_RE = re.compile(r"[0-9a-f]{64}\Z")
_ATTEMPT_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}\Z")


class ProspectiveOutcomeState(StrEnum):
    OUTCOME_AVAILABLE = "OUTCOME_AVAILABLE"
    OUTCOME_NOT_YET_AVAILABLE = "OUTCOME_NOT_YET_AVAILABLE"
    OUTCOME_RESPONSE_TOO_LARGE = "OUTCOME_RESPONSE_TOO_LARGE"
    OUTCOME_TRANSPORT_ERROR = "OUTCOME_TRANSPORT_ERROR"
    OUTCOME_PROTOCOL_ERROR = "OUTCOME_PROTOCOL_ERROR"
    OUTCOME_MALFORMED_RESPONSE = "OUTCOME_MALFORMED_RESPONSE"
    OUTCOME_INDEX_MISMATCH = "OUTCOME_INDEX_MISMATCH"
    OUTCOME_EVENT_DATE_MISSING = "OUTCOME_EVENT_DATE_MISSING"
    OUTCOME_EVENT_DATE_AMBIGUOUS = "OUTCOME_EVENT_DATE_AMBIGUOUS"
    OUTCOME_EVIDENCE_HASH_MISMATCH = "OUTCOME_EVIDENCE_HASH_MISMATCH"
    OUTCOME_DURABILITY_FAILURE = "OUTCOME_DURABILITY_FAILURE"
    DELIVERY_OUTCOME_CONFLICT = "DELIVERY_OUTCOME_CONFLICT"


class ProspectiveDeliveryPriceError(DeliveryPriceEvidenceError):
    """Typed fail-closed state for one prospective public-outcome attempt."""

    def __init__(
        self,
        state: ProspectiveOutcomeState,
        message: str,
        *,
        evidence_identities: tuple[str, ...] = (),
    ) -> None:
        super().__init__(message)
        self.state = state
        self.evidence_identities = evidence_identities


class ProspectiveDeliveryOutcomeConflict(DeliveryPriceEvidenceConflict):
    """Retained public response versions disagree for one exact expiry."""

    def __init__(self, event_date: date, evidence_identities: tuple[str, ...]) -> None:
        super().__init__(
            "retained prospective delivery-price responses disagree for "
            f"btc_usdc {event_date.isoformat()}: {', '.join(evidence_identities)}"
        )
        self.state = ProspectiveOutcomeState.DELIVERY_OUTCOME_CONFLICT
        self.evidence_identities = evidence_identities


@dataclass(frozen=True, slots=True)
class OutcomeOpportunityBinding:
    """Minimum sealed market-phase linkage handed to the separate outcome phase."""

    opportunity_id: str
    expiration_timestamp_ms: int
    expected_product_family: str
    expected_index_name: str
    profile_id: str
    market_session_identity: str
    market_session_manifest_sha256: str

    def __post_init__(self) -> None:
        if not self.opportunity_id.strip() or not self.market_session_identity.strip():
            raise ProspectiveDeliveryPriceError(
                ProspectiveOutcomeState.OUTCOME_PROTOCOL_ERROR,
                "scheduled opportunity and sealed market-session identities are required",
            )
        if self.expected_index_name != BTC_USDC_DELIVERY_SERIES:
            raise ProspectiveDeliveryPriceError(
                ProspectiveOutcomeState.OUTCOME_INDEX_MISMATCH,
                "BTC linear USDC outcomes require exact index_name=btc_usdc",
            )
        if self.expected_product_family != "BTC_LINEAR_USDC_OPTIONS":
            raise ProspectiveDeliveryPriceError(
                ProspectiveOutcomeState.OUTCOME_PROTOCOL_ERROR,
                "prospective delivery outcomes require BTC linear USDC options",
            )
        if self.profile_id != S2_CAPTURE_PROFILE_ID:
            raise ProspectiveDeliveryPriceError(
                ProspectiveOutcomeState.OUTCOME_PROTOCOL_ERROR,
                "outcome opportunity profile identity does not match the frozen S2 profile",
            )
        if _SHA256_RE.fullmatch(self.market_session_manifest_sha256) is None:
            raise ProspectiveDeliveryPriceError(
                ProspectiveOutcomeState.OUTCOME_PROTOCOL_ERROR,
                "sealed market-session manifest identity must be a lowercase SHA-256",
            )
        btc_usdc_daily_expiry_utc(self.expiration_timestamp_ms)


@dataclass(frozen=True, slots=True)
class ProspectiveDeliveryPriceRequest:
    """Hashable public query identity; logical and per-attempt hashes are distinct."""

    request_identity: dict[str, object]
    canonical_request_sha256: str
    request_identity_sha256: str
    authority_decision_sha256: str

    @property
    def attempt_id(self) -> str:
        return cast(str, self.request_identity["attempt_id"])


@dataclass(frozen=True, slots=True)
class ProspectiveDeliveryTransportResult:
    """One response from an injected transport. No network adapter is provided here."""

    http_status: int | None
    response_bytes: bytes | None
    retrieval_started_utc: datetime
    retrieval_completed_utc: datetime
    transport_error: str | None = None


@dataclass(frozen=True, slots=True)
class OutcomeIngestionResult:
    state: ProspectiveOutcomeState
    attempt_evidence_identity: str
    outcome: OfficialDeliveryPriceOutcome | None
    source_evidence_identities: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class _VerifiedAttempt:
    attempt_evidence_identity: str
    request: dict[str, object]
    request_sha256: str
    canonical_request_sha256: str
    response_bytes: bytes | None
    response_sha256: str | None
    response_length: int | None
    receipt: dict[str, object]
    receipt_sha256: str
    durable_available_utc: datetime
    durability_receipt_sha256: str


@dataclass(frozen=True, slots=True)
class _NormalizedAttempt:
    attempt: _VerifiedAttempt
    event_date: date
    delivery_price: Decimal | None
    state: ProspectiveOutcomeState


def build_prospective_delivery_price_request(
    repository_root: Path,
    opportunity: OutcomeOpportunityBinding,
    *,
    attempt_id: str,
    request_created_utc: datetime,
) -> ProspectiveDeliveryPriceRequest:
    """Build the exact public query evidenced by the committed probe and truth pack."""
    if _ATTEMPT_RE.fullmatch(attempt_id) is None:
        raise ProspectiveDeliveryPriceError(
            ProspectiveOutcomeState.OUTCOME_PROTOCOL_ERROR,
            "attempt_id must be a short stable identifier using letters, digits, dot, dash, "
            "or underscore",
        )
    created = _require_utc(request_created_utc, "request_created_utc")
    expiry = btc_usdc_daily_expiry_utc(opportunity.expiration_timestamp_ms)
    truth_version, truth_hash = _validate_truth_pack(repository_root.resolve())
    authority_hash = _sha256(
        _canonical_json(
            {
                "decision": "OFFICIAL_DELIVERY_PRICE_IS_AUTHORITATIVE_OUTCOME",
                "official_outcome_version": OFFICIAL_DELIVERY_OUTCOME_VERSION,
                "truth_pack_version": truth_version,
                "truth_pack_sha256": truth_hash,
                "product_mapping_fact_id": PRODUCT_MAPPING_FACT_ID,
                "index_name": BTC_USDC_DELIVERY_SERIES,
            }
        )
    )
    logical_identity: dict[str, object] = {
        "source": {
            "venue": "DERIBIT",
            "environment": "production",
            "authentication": "none",
            "method": "GET",
            "endpoint": DELIVERY_PRICE_ENDPOINT,
        },
        "parameters": [
            ["index_name", BTC_USDC_DELIVERY_SERIES],
            ["offset", 0],
            ["count", PUBLIC_DELIVERY_PRICE_PAGE_COUNT],
        ],
        "target": {
            "opportunity_id": opportunity.opportunity_id,
            "product_family": opportunity.expected_product_family,
            "index_name": opportunity.expected_index_name,
            "expiration_timestamp_ms": opportunity.expiration_timestamp_ms,
            "expiry_utc": expiry.isoformat(),
            "event_date": expiry.date().isoformat(),
            "market_session_identity": opportunity.market_session_identity,
            "market_session_manifest_sha256": opportunity.market_session_manifest_sha256,
        },
        "authority": {
            "official_outcome_version": OFFICIAL_DELIVERY_OUTCOME_VERSION,
            "prospective_outcome_version": PROSPECTIVE_DELIVERY_OUTCOME_VERSION,
            "durability_authority_version": PROSPECTIVE_DURABILITY_AUTHORITY_VERSION,
            "product_mapping_fact_id": PRODUCT_MAPPING_FACT_ID,
            "truth_pack_version": truth_version,
            "truth_pack_sha256": truth_hash,
            "profile_id": opportunity.profile_id,
        },
        "authority_decision_sha256": authority_hash,
    }
    identity: dict[str, object] = {
        **logical_identity,
        "attempt_id": attempt_id,
        "request_created_utc": _format_utc(created),
    }
    logical_hash = _sha256(_canonical_json(logical_identity))
    identity_hash = _sha256(_canonical_json(identity))
    return ProspectiveDeliveryPriceRequest(
        request_identity=identity,
        canonical_request_sha256=logical_hash,
        request_identity_sha256=identity_hash,
        authority_decision_sha256=authority_hash,
    )


def ingest_prospective_official_delivery_price(
    repository_root: Path,
    evidence_root: Path,
    opportunity: OutcomeOpportunityBinding,
    *,
    attempt_id: str,
    request_created_utc: datetime,
    transport: Callable[[ProspectiveDeliveryPriceRequest], ProspectiveDeliveryTransportResult],
    durability_clock: Callable[[], datetime],
) -> OutcomeIngestionResult:
    """Persist and normalize exactly one injected public response, without retries."""
    request = build_prospective_delivery_price_request(
        repository_root,
        opportunity,
        attempt_id=attempt_id,
        request_created_utc=request_created_utc,
    )
    store_root = evidence_root.resolve()
    attempts_root = store_root / "attempts"
    durability_root = store_root / "durability"
    attempts_root.mkdir(parents=True, exist_ok=True)
    durability_root.mkdir(parents=True, exist_ok=True)
    attempt_path = attempts_root / request.request_identity_sha256
    partial_path = attempts_root / f".{request.request_identity_sha256}.partial"
    _assert_no_partial_attempts(attempts_root)

    if attempt_path.exists():
        attempt = _verify_attempt(store_root, request)
        return _process_verified_attempt(
            repository_root,
            store_root,
            attempt,
        )
    _reject_reused_attempt_id(attempts_root, request)
    if partial_path.exists():
        raise ProspectiveDeliveryPriceError(
            ProspectiveOutcomeState.OUTCOME_DURABILITY_FAILURE,
            "an incomplete attempt package already exists; refusing to overwrite or repair it",
        )

    try:
        result = transport(request)
    except Exception as exc:
        raise ProspectiveDeliveryPriceError(
            ProspectiveOutcomeState.OUTCOME_TRANSPORT_ERROR,
            f"injected transport did not return a timestamped result ({type(exc).__name__})",
        ) from exc
    _validate_transport_result(request, result)
    response_bytes = result.response_bytes
    response_sha = _sha256(response_bytes) if response_bytes is not None else None
    response_length = len(response_bytes) if response_bytes is not None else None
    response_retained = (
        response_bytes is not None
        and response_length is not None
        and response_length <= MAX_PROSPECTIVE_RESPONSE_BYTES
    )
    receipt: dict[str, object] = {
        "schema_version": PROSPECTIVE_EVIDENCE_PACKAGE_VERSION,
        "attempt_evidence_identity": request.request_identity_sha256,
        "request_identity_sha256": request.request_identity_sha256,
        "canonical_request_sha256": request.canonical_request_sha256,
        "response_sha256": response_sha,
        "response_bytes": response_length,
        "response_retained": response_retained,
        "response_cap_bytes": MAX_PROSPECTIVE_RESPONSE_BYTES,
        "http_status": result.http_status,
        "transport_error": _bounded_error(result.transport_error),
        "public_source": DELIVERY_PRICE_ENDPOINT,
        "retrieval_started_utc": _format_utc(result.retrieval_started_utc),
        "retrieval_completed_utc": _format_utc(result.retrieval_completed_utc),
    }
    package_files = {
        "request_identity.json": _canonical_json(request.request_identity),
        "attempt_receipt.json": _canonical_json(receipt),
    }
    if response_retained:
        assert response_bytes is not None
        package_files["response.bin"] = response_bytes
    manifest = {
        "schema_version": PROSPECTIVE_EVIDENCE_PACKAGE_VERSION,
        "attempt_evidence_identity": request.request_identity_sha256,
        "request_identity_sha256": request.request_identity_sha256,
        "canonical_request_sha256": request.canonical_request_sha256,
        "files": {
            name: {"bytes": len(content), "sha256": _sha256(content)}
            for name, content in sorted(package_files.items())
        },
    }
    package_files["package_manifest.json"] = _canonical_json(manifest)
    _publish_attempt_package(attempts_root, attempt_path, partial_path, package_files)

    durable_available = _require_utc(durability_clock(), "durable_evidence_available_utc")
    if durable_available < result.retrieval_completed_utc:
        raise ProspectiveDeliveryPriceError(
            ProspectiveOutcomeState.OUTCOME_DURABILITY_FAILURE,
            "durable evidence timestamp precedes retrieval completion",
        )
    durability_record = {
        "schema_version": PROSPECTIVE_DURABILITY_AUTHORITY_VERSION,
        "attempt_evidence_identity": request.request_identity_sha256,
        "package_manifest_sha256": _sha256(package_files["package_manifest.json"]),
        "durable_evidence_available_utc": _format_utc(durable_available),
    }
    try:
        _atomic_create(
            durability_root / f"{request.request_identity_sha256}.json",
            _canonical_json(durability_record),
        )
    except (OSError, CaptureIntegrityError) as exc:
        raise ProspectiveDeliveryPriceError(
            ProspectiveOutcomeState.OUTCOME_DURABILITY_FAILURE,
            "cannot persist the append-only durability record",
        ) from exc

    attempt = _verify_attempt(store_root, request)
    return _process_verified_attempt(repository_root, store_root, attempt)


def verify_prospective_attempt(
    evidence_root: Path,
    request_identity_sha256: str,
) -> tuple[str, str | None]:
    """Verify retained request/response bytes and return their hashes."""
    if _SHA256_RE.fullmatch(request_identity_sha256) is None:
        raise ProspectiveDeliveryPriceError(
            ProspectiveOutcomeState.OUTCOME_EVIDENCE_HASH_MISMATCH,
            "request identity hash must be a lowercase SHA-256",
        )
    store_root = evidence_root.resolve()
    attempt_path = store_root / "attempts" / request_identity_sha256
    attempt = _verify_attempt(store_root, None, expected_path=attempt_path)
    return attempt.request_sha256, attempt.response_sha256


def _validate_transport_result(
    request: ProspectiveDeliveryPriceRequest,
    result: ProspectiveDeliveryTransportResult,
) -> None:
    if type(result) is not ProspectiveDeliveryTransportResult:
        raise ProspectiveDeliveryPriceError(
            ProspectiveOutcomeState.OUTCOME_TRANSPORT_ERROR,
            "transport must return an exact timestamped ProspectiveDeliveryTransportResult",
        )
    started = _require_utc(result.retrieval_started_utc, "retrieval_started_utc")
    completed = _require_utc(result.retrieval_completed_utc, "retrieval_completed_utc")
    created = _parse_utc(cast(str, request.request_identity["request_created_utc"]))
    if started < created or completed < started:
        raise ProspectiveDeliveryPriceError(
            ProspectiveOutcomeState.OUTCOME_DURABILITY_FAILURE,
            "request/retrieval timestamps are not monotonic",
        )
    if result.http_status is not None and (
        type(result.http_status) is not int or not 100 <= result.http_status <= 599
    ):
        raise ProspectiveDeliveryPriceError(
            ProspectiveOutcomeState.OUTCOME_PROTOCOL_ERROR,
            "HTTP status must be an exact valid status code or None",
        )
    if result.response_bytes is not None and type(result.response_bytes) is not bytes:
        raise ProspectiveDeliveryPriceError(
            ProspectiveOutcomeState.OUTCOME_PROTOCOL_ERROR,
            "transport response body must be exact bytes or None",
        )
    if result.transport_error is not None and not result.transport_error.strip():
        raise ProspectiveDeliveryPriceError(
            ProspectiveOutcomeState.OUTCOME_TRANSPORT_ERROR,
            "transport error description must be nonempty when present",
        )


def _publish_attempt_package(
    attempts_root: Path,
    attempt_path: Path,
    partial_path: Path,
    files: dict[str, bytes],
) -> None:
    if attempt_path.exists() or partial_path.exists():
        raise ProspectiveDeliveryPriceError(
            ProspectiveOutcomeState.OUTCOME_DURABILITY_FAILURE,
            "refusing to replace an existing or partial attempt package",
        )
    try:
        partial_path.mkdir()
        for name, content in files.items():
            _atomic_create(partial_path / name, content)
        _publish_directory(partial_path, attempt_path)
    except ProspectiveDeliveryPriceError:
        raise
    except (OSError, CaptureIntegrityError) as exc:
        raise ProspectiveDeliveryPriceError(
            ProspectiveOutcomeState.OUTCOME_DURABILITY_FAILURE,
            "atomic create-only attempt package publication failed",
        ) from exc


def _publish_directory(source: Path, destination: Path) -> None:
    """Publish a complete same-volume directory without replacing an existing package."""
    if os.name == "nt":
        import ctypes

        move_file_ex = ctypes.windll.kernel32.MoveFileExW
        move_file_ex.argtypes = [ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.c_uint]
        move_file_ex.restype = ctypes.c_int
        # MOVEFILE_WRITE_THROUGH; omitting REPLACE_EXISTING preserves create-only behavior.
        if not move_file_ex(str(source), str(destination), 0x00000008):
            raise ctypes.WinError()
        return
    os.rename(source, destination)
    descriptor = os.open(destination.parent, os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _verify_attempt(
    store_root: Path,
    expected_request: ProspectiveDeliveryPriceRequest | None,
    *,
    expected_path: Path | None = None,
) -> _VerifiedAttempt:
    if expected_path is None:
        if expected_request is None:
            raise ValueError("expected request or package path is required")
        attempt_path = store_root / "attempts" / expected_request.request_identity_sha256
    else:
        attempt_path = expected_path
    if not attempt_path.is_dir() or attempt_path.is_symlink():
        raise ProspectiveDeliveryPriceError(
            ProspectiveOutcomeState.OUTCOME_DURABILITY_FAILURE,
            "complete prospective evidence package is missing",
        )
    try:
        request_bytes = (attempt_path / "request_identity.json").read_bytes()
        receipt_bytes = (attempt_path / "attempt_receipt.json").read_bytes()
        manifest_bytes = (attempt_path / "package_manifest.json").read_bytes()
        response_path = attempt_path / "response.bin"
        response_bytes = response_path.read_bytes() if response_path.is_file() else None
        durability_bytes = (store_root / "durability" / f"{attempt_path.name}.json").read_bytes()
    except OSError as exc:
        raise ProspectiveDeliveryPriceError(
            ProspectiveOutcomeState.OUTCOME_DURABILITY_FAILURE,
            "prospective evidence package is incomplete or unreadable",
        ) from exc
    request = _strict_json_object(request_bytes, "request identity")
    receipt = _strict_json_object(receipt_bytes, "attempt receipt")
    manifest = _strict_json_object(manifest_bytes, "package manifest")
    durability = _strict_json_object(durability_bytes, "durability record")
    request_hash = _sha256(request_bytes)
    logical = _logical_request_from_identity(request)
    canonical_hash = _sha256(_canonical_json(logical))
    if (
        request_hash != attempt_path.name
        or _sha256(_canonical_json(request)) != request_hash
        or canonical_hash != receipt.get("canonical_request_sha256")
        or request_hash != receipt.get("request_identity_sha256")
        or request_hash != manifest.get("request_identity_sha256")
        or manifest.get("attempt_evidence_identity") != request_hash
        or receipt.get("attempt_evidence_identity") != request_hash
        or durability.get("attempt_evidence_identity") != request_hash
    ):
        raise ProspectiveDeliveryPriceError(
            ProspectiveOutcomeState.OUTCOME_EVIDENCE_HASH_MISMATCH,
            "request identity or package linkage hash does not verify",
        )
    if expected_request is not None and (
        request != expected_request.request_identity
        or canonical_hash != expected_request.canonical_request_sha256
    ):
        raise ProspectiveDeliveryPriceError(
            ProspectiveOutcomeState.OUTCOME_EVIDENCE_HASH_MISMATCH,
            "stored request identity differs from the requested attempt identity",
        )
    response_sha = receipt.get("response_sha256")
    response_length = receipt.get("response_bytes")
    retained = receipt.get("response_retained")
    if retained is True:
        if response_bytes is None or type(response_length) is not int:
            raise ProspectiveDeliveryPriceError(
                ProspectiveOutcomeState.OUTCOME_EVIDENCE_HASH_MISMATCH,
                "retained response body is missing",
            )
        if (
            len(response_bytes) != response_length
            or _sha256(response_bytes) != response_sha
            or len(response_bytes) > MAX_PROSPECTIVE_RESPONSE_BYTES
        ):
            raise ProspectiveDeliveryPriceError(
                ProspectiveOutcomeState.OUTCOME_EVIDENCE_HASH_MISMATCH,
                "retained raw response bytes or size do not verify",
            )
    elif response_bytes is not None or retained is not False:
        raise ProspectiveDeliveryPriceError(
            ProspectiveOutcomeState.OUTCOME_EVIDENCE_HASH_MISMATCH,
            "response retention state is inconsistent",
        )
    _validate_stored_request_identity(request)
    expected_files = {
        "request_identity.json": request_bytes,
        "attempt_receipt.json": receipt_bytes,
    }
    if response_bytes is not None:
        expected_files["response.bin"] = response_bytes
    manifest_files = manifest.get("files")
    if type(manifest_files) is not dict or set(manifest_files) != set(expected_files):
        raise ProspectiveDeliveryPriceError(
            ProspectiveOutcomeState.OUTCOME_EVIDENCE_HASH_MISMATCH,
            "package manifest file set is invalid",
        )
    for name, content in expected_files.items():
        entry = manifest_files.get(name)
        if (
            type(entry) is not dict
            or type(entry.get("bytes")) is not int
            or entry.get("bytes") != len(content)
            or entry.get("sha256") != _sha256(content)
        ):
            raise ProspectiveDeliveryPriceError(
                ProspectiveOutcomeState.OUTCOME_EVIDENCE_HASH_MISMATCH,
                f"package manifest hash mismatch for {name}",
            )
    manifest_hash = _sha256(manifest_bytes)
    if (
        durability.get("schema_version") != PROSPECTIVE_DURABILITY_AUTHORITY_VERSION
        or durability.get("package_manifest_sha256") != manifest_hash
    ):
        raise ProspectiveDeliveryPriceError(
            ProspectiveOutcomeState.OUTCOME_EVIDENCE_HASH_MISMATCH,
            "durability record does not bind the published package manifest",
        )
    try:
        started = _parse_utc(cast(str, receipt["retrieval_started_utc"]))
        completed = _parse_utc(cast(str, receipt["retrieval_completed_utc"]))
        durable = _parse_utc(cast(str, durability["durable_evidence_available_utc"]))
        created = _parse_utc(cast(str, request["request_created_utc"]))
    except (KeyError, TypeError, ValueError) as exc:
        raise ProspectiveDeliveryPriceError(
            ProspectiveOutcomeState.OUTCOME_EVIDENCE_HASH_MISMATCH,
            "request, retrieval, or durable timestamps are malformed",
        ) from exc
    if not created <= started <= completed <= durable:
        raise ProspectiveDeliveryPriceError(
            ProspectiveOutcomeState.OUTCOME_DURABILITY_FAILURE,
            "request, retrieval, and durable evidence times are not monotonic",
        )
    if expected_request is not None and (
        receipt.get("request_identity_sha256") != expected_request.request_identity_sha256
    ):
        raise ProspectiveDeliveryPriceError(
            ProspectiveOutcomeState.OUTCOME_EVIDENCE_HASH_MISMATCH,
            "attempt receipt is not linked to the expected request identity",
        )
    if response_sha is not None and _SHA256_RE.fullmatch(cast(str, response_sha)) is None:
        raise ProspectiveDeliveryPriceError(
            ProspectiveOutcomeState.OUTCOME_EVIDENCE_HASH_MISMATCH,
            "response hash is malformed",
        )
    return _VerifiedAttempt(
        attempt_evidence_identity=request_hash,
        request=request,
        request_sha256=request_hash,
        canonical_request_sha256=canonical_hash,
        response_bytes=response_bytes,
        response_sha256=cast(str | None, response_sha),
        response_length=cast(int | None, response_length),
        receipt=receipt,
        receipt_sha256=_sha256(receipt_bytes),
        durable_available_utc=durable,
        durability_receipt_sha256=_sha256(durability_bytes),
    )


def _validate_stored_request_identity(identity: dict[str, object]) -> None:
    if set(identity) != {
        "source",
        "parameters",
        "target",
        "authority",
        "authority_decision_sha256",
        "attempt_id",
        "request_created_utc",
    }:
        raise ProspectiveDeliveryPriceError(
            ProspectiveOutcomeState.OUTCOME_EVIDENCE_HASH_MISMATCH,
            "stored request identity has an unsupported field set",
        )
    source = identity.get("source")
    if source != {
        "venue": "DERIBIT",
        "environment": "production",
        "authentication": "none",
        "method": "GET",
        "endpoint": DELIVERY_PRICE_ENDPOINT,
    }:
        raise ProspectiveDeliveryPriceError(
            ProspectiveOutcomeState.OUTCOME_PROTOCOL_ERROR,
            "stored request is not the verified public unauthenticated GET endpoint",
        )
    if identity.get("parameters") != [
        ["index_name", BTC_USDC_DELIVERY_SERIES],
        ["offset", 0],
        ["count", PUBLIC_DELIVERY_PRICE_PAGE_COUNT],
    ]:
        raise ProspectiveDeliveryPriceError(
            ProspectiveOutcomeState.OUTCOME_INDEX_MISMATCH,
            "stored public request parameters do not match the verified btc_usdc probe",
        )
    target = identity.get("target")
    if type(target) is not dict or set(target) != {
        "opportunity_id",
        "product_family",
        "index_name",
        "expiration_timestamp_ms",
        "expiry_utc",
        "event_date",
        "market_session_identity",
        "market_session_manifest_sha256",
    }:
        raise ProspectiveDeliveryPriceError(
            ProspectiveOutcomeState.OUTCOME_EVIDENCE_HASH_MISMATCH,
            "stored scheduled-opportunity linkage is incomplete",
        )
    target_value = cast(dict[str, object], target)
    expiry_ms = target_value.get("expiration_timestamp_ms")
    if (
        type(target_value.get("opportunity_id")) is not str
        or not cast(str, target_value.get("opportunity_id")).strip()
        or target_value.get("product_family") != "BTC_LINEAR_USDC_OPTIONS"
        or target_value.get("index_name") != BTC_USDC_DELIVERY_SERIES
        or type(expiry_ms) is not int
        or type(target_value.get("market_session_identity")) is not str
        or not cast(str, target_value.get("market_session_identity")).strip()
        or type(target_value.get("market_session_manifest_sha256")) is not str
        or _SHA256_RE.fullmatch(cast(str, target_value["market_session_manifest_sha256"])) is None
    ):
        raise ProspectiveDeliveryPriceError(
            ProspectiveOutcomeState.OUTCOME_INDEX_MISMATCH,
            "stored target does not bind an exact BTC_USDC option expiry and sealed source",
        )
    expiry = btc_usdc_daily_expiry_utc(expiry_ms)
    if (
        target_value.get("expiry_utc") != expiry.isoformat()
        or target_value.get("event_date") != expiry.date().isoformat()
    ):
        raise ProspectiveDeliveryPriceError(
            ProspectiveOutcomeState.OUTCOME_EVIDENCE_HASH_MISMATCH,
            "stored expiry timestamp, UTC expiry, and event-date binding disagree",
        )
    authority = identity.get("authority")
    if type(authority) is not dict or set(authority) != {
        "official_outcome_version",
        "prospective_outcome_version",
        "durability_authority_version",
        "product_mapping_fact_id",
        "truth_pack_version",
        "truth_pack_sha256",
        "profile_id",
    }:
        raise ProspectiveDeliveryPriceError(
            ProspectiveOutcomeState.OUTCOME_EVIDENCE_HASH_MISMATCH,
            "stored request authority binding is incomplete",
        )
    authority_value = cast(dict[str, object], authority)
    if (
        authority_value.get("official_outcome_version") != OFFICIAL_DELIVERY_OUTCOME_VERSION
        or authority_value.get("prospective_outcome_version")
        != PROSPECTIVE_DELIVERY_OUTCOME_VERSION
        or authority_value.get("durability_authority_version")
        != PROSPECTIVE_DURABILITY_AUTHORITY_VERSION
        or authority_value.get("product_mapping_fact_id") != PRODUCT_MAPPING_FACT_ID
        or authority_value.get("profile_id") != S2_CAPTURE_PROFILE_ID
        or type(authority_value.get("truth_pack_version")) is not str
        or type(authority_value.get("truth_pack_sha256")) is not str
        or _SHA256_RE.fullmatch(cast(str, authority_value["truth_pack_sha256"])) is None
    ):
        raise ProspectiveDeliveryPriceError(
            ProspectiveOutcomeState.OUTCOME_PROTOCOL_ERROR,
            "stored request uses unsupported outcome or mapping authority versions",
        )
    expected_authority_hash = _sha256(
        _canonical_json(
            {
                "decision": "OFFICIAL_DELIVERY_PRICE_IS_AUTHORITATIVE_OUTCOME",
                "official_outcome_version": OFFICIAL_DELIVERY_OUTCOME_VERSION,
                "truth_pack_version": authority_value["truth_pack_version"],
                "truth_pack_sha256": authority_value["truth_pack_sha256"],
                "product_mapping_fact_id": PRODUCT_MAPPING_FACT_ID,
                "index_name": BTC_USDC_DELIVERY_SERIES,
            }
        )
    )
    if identity.get("authority_decision_sha256") != expected_authority_hash:
        raise ProspectiveDeliveryPriceError(
            ProspectiveOutcomeState.OUTCOME_EVIDENCE_HASH_MISMATCH,
            "stored authority-decision hash does not verify",
        )
    if (
        type(identity.get("attempt_id")) is not str
        or _ATTEMPT_RE.fullmatch(cast(str, identity["attempt_id"])) is None
    ):
        raise ProspectiveDeliveryPriceError(
            ProspectiveOutcomeState.OUTCOME_EVIDENCE_HASH_MISMATCH,
            "stored attempt identity is invalid",
        )
    try:
        _parse_utc(cast(str, identity["request_created_utc"]))
    except (TypeError, ValueError) as exc:
        raise ProspectiveDeliveryPriceError(
            ProspectiveOutcomeState.OUTCOME_EVIDENCE_HASH_MISMATCH,
            "stored request-created timestamp is invalid",
        ) from exc


def _assert_no_partial_attempts(attempts_root: Path) -> None:
    for path in attempts_root.iterdir():
        if path.name.startswith("."):
            raise ProspectiveDeliveryPriceError(
                ProspectiveOutcomeState.OUTCOME_DURABILITY_FAILURE,
                "an incomplete attempt package exists; refusing to continue or repair it",
            )


def _reject_reused_attempt_id(
    attempts_root: Path,
    request: ProspectiveDeliveryPriceRequest,
) -> None:
    requested_id = cast(str, request.request_identity["attempt_id"])
    for path in attempts_root.iterdir():
        if not path.is_dir():
            continue
        retained = _verify_attempt(attempts_root.parent, None, expected_path=path)
        if retained.request.get("attempt_id") == requested_id:
            raise ProspectiveDeliveryPriceError(
                ProspectiveOutcomeState.OUTCOME_PROTOCOL_ERROR,
                "attempt_id was already bound to a different immutable request identity",
                evidence_identities=(retained.attempt_evidence_identity,),
            )


def _process_verified_attempt(
    repository_root: Path,
    store_root: Path,
    attempt: _VerifiedAttempt,
) -> OutcomeIngestionResult:
    receipt = attempt.receipt
    response_length = attempt.response_length
    if response_length is not None and response_length > MAX_PROSPECTIVE_RESPONSE_BYTES:
        raise ProspectiveDeliveryPriceError(
            ProspectiveOutcomeState.OUTCOME_RESPONSE_TOO_LARGE,
            "public response exceeds the frozen 16 MiB outcome/HTTP cap; bytes were not truncated",
            evidence_identities=(attempt.attempt_evidence_identity,),
        )
    if receipt.get("transport_error") is not None:
        raise ProspectiveDeliveryPriceError(
            ProspectiveOutcomeState.OUTCOME_TRANSPORT_ERROR,
            "public outcome transport reported an error",
            evidence_identities=(attempt.attempt_evidence_identity,),
        )
    if receipt.get("http_status") != 200 or attempt.response_bytes is None:
        raise ProspectiveDeliveryPriceError(
            ProspectiveOutcomeState.OUTCOME_PROTOCOL_ERROR,
            "public outcome response did not provide HTTP 200 with a response body",
            evidence_identities=(attempt.attempt_evidence_identity,),
        )
    rows = _parse_response_rows(attempt.response_bytes)
    target = cast(dict[str, object], attempt.request["target"])
    expiry_ms = cast(int, target["expiration_timestamp_ms"])
    expiry = btc_usdc_daily_expiry_utc(expiry_ms)
    target_date = expiry.date()
    matches = [(row_date, price) for row_date, price in rows if row_date == target_date]
    if not matches:
        normalized = _normalized_record(
            attempt,
            state=ProspectiveOutcomeState.OUTCOME_NOT_YET_AVAILABLE,
            event_date=target_date,
            delivery_price=None,
            outcome_identity=None,
        )
        _persist_normalized(store_root, attempt.attempt_evidence_identity, normalized)
        prior = _collect_valid_outcomes(repository_root, store_root, target_date, expiry_ms)
        _raise_if_conflicted(target_date, prior)
        if prior:
            representative = min(
                prior,
                key=lambda item: (
                    max(
                        _parse_utc(cast(str, item.attempt.receipt["retrieval_completed_utc"])),
                        item.attempt.durable_available_utc,
                    ),
                    item.attempt.attempt_evidence_identity,
                ),
            )
            outcome = _mint_prospective_outcome(
                repository_root,
                representative,
                source_evidence_identities=tuple(
                    sorted({item.attempt.attempt_evidence_identity for item in prior})
                ),
            )
            return OutcomeIngestionResult(
                state=ProspectiveOutcomeState.OUTCOME_AVAILABLE,
                attempt_evidence_identity=attempt.attempt_evidence_identity,
                outcome=outcome,
                source_evidence_identities=tuple(
                    sorted({item.attempt.attempt_evidence_identity for item in prior})
                ),
            )
        return OutcomeIngestionResult(
            state=ProspectiveOutcomeState.OUTCOME_NOT_YET_AVAILABLE,
            attempt_evidence_identity=attempt.attempt_evidence_identity,
            outcome=None,
            source_evidence_identities=tuple(
                sorted({item.attempt.attempt_evidence_identity for item in prior})
            ),
        )
    if len(matches) != 1:
        raise ProspectiveDeliveryPriceError(
            ProspectiveOutcomeState.OUTCOME_EVENT_DATE_AMBIGUOUS,
            "response contains duplicate rows for exact target event date "
            f"{target_date.isoformat()}",
            evidence_identities=(attempt.attempt_evidence_identity,),
        )
    delivery_price = matches[0][1]
    outcome_identity = _prospective_outcome_identity(
        attempt.request,
        expiry_ms,
        target_date,
        delivery_price,
    )
    normalized = _normalized_record(
        attempt,
        state=ProspectiveOutcomeState.OUTCOME_AVAILABLE,
        event_date=target_date,
        delivery_price=delivery_price,
        outcome_identity=outcome_identity,
    )
    _persist_normalized(store_root, attempt.attempt_evidence_identity, normalized)
    prior = _collect_valid_outcomes(repository_root, store_root, target_date, expiry_ms)
    _raise_if_conflicted(target_date, prior)
    if any(
        item.attempt.request.get("authority") != attempt.request.get("authority") for item in prior
    ):
        raise ProspectiveDeliveryPriceError(
            ProspectiveOutcomeState.OUTCOME_PROTOCOL_ERROR,
            "same expiry evidence uses different source-authority versions",
            evidence_identities=tuple(
                sorted(
                    {item.attempt.attempt_evidence_identity for item in prior}
                    | {attempt.attempt_evidence_identity}
                )
            ),
        )
    same_value = tuple(item for item in prior if item.delivery_price == delivery_price)
    current = _NormalizedAttempt(
        attempt=attempt,
        event_date=target_date,
        delivery_price=delivery_price,
        state=ProspectiveOutcomeState.OUTCOME_AVAILABLE,
    )
    retained = same_value + (current,)
    representative = min(
        retained,
        key=lambda item: (
            max(
                _parse_utc(cast(str, item.attempt.receipt["retrieval_completed_utc"])),
                item.attempt.durable_available_utc,
            ),
            item.attempt.attempt_evidence_identity,
        ),
    )
    outcome = _mint_prospective_outcome(
        repository_root,
        representative,
        source_evidence_identities=tuple(
            sorted({item.attempt.attempt_evidence_identity for item in retained})
        ),
    )
    require_official_delivery_price_outcome(outcome)
    return OutcomeIngestionResult(
        state=ProspectiveOutcomeState.OUTCOME_AVAILABLE,
        attempt_evidence_identity=attempt.attempt_evidence_identity,
        outcome=outcome,
        source_evidence_identities=tuple(
            sorted({item.attempt.attempt_evidence_identity for item in retained})
        ),
    )


def _collect_valid_outcomes(
    repository_root: Path,
    store_root: Path,
    target_date: date,
    expiration_timestamp_ms: int,
) -> tuple[_NormalizedAttempt, ...]:
    attempts_root = store_root / "attempts"
    found: list[_NormalizedAttempt] = []
    if not attempts_root.exists():
        return ()
    for path in sorted(attempts_root.iterdir()):
        if path.name.startswith("."):
            raise ProspectiveDeliveryPriceError(
                ProspectiveOutcomeState.OUTCOME_DURABILITY_FAILURE,
                "an incomplete attempt package exists in the evidence store",
            )
        if not path.is_dir():
            continue
        attempt = _verify_attempt(store_root, None, expected_path=path)
        target = cast(dict[str, object], attempt.request.get("target"))
        if target.get("expiration_timestamp_ms") != expiration_timestamp_ms:
            continue
        if target.get("index_name") != BTC_USDC_DELIVERY_SERIES:
            raise ProspectiveDeliveryPriceError(
                ProspectiveOutcomeState.OUTCOME_INDEX_MISMATCH,
                "retained attempt for this expiry does not bind btc_usdc",
                evidence_identities=(attempt.attempt_evidence_identity,),
            )
        if attempt.response_bytes is None:
            continue
        try:
            rows = _parse_response_rows(attempt.response_bytes)
        except ProspectiveDeliveryPriceError:
            continue
        matching = [(event, price) for event, price in rows if event == target_date]
        if len(matching) != 1:
            continue
        found.append(
            _NormalizedAttempt(
                attempt=attempt,
                event_date=target_date,
                delivery_price=matching[0][1],
                state=ProspectiveOutcomeState.OUTCOME_AVAILABLE,
            )
        )
    return tuple(found)


def _raise_if_conflicted(event_date: date, attempts: tuple[_NormalizedAttempt, ...]) -> None:
    prices = {item.delivery_price for item in attempts if item.delivery_price is not None}
    if len(prices) > 1:
        outcome_identities = tuple(
            _prospective_outcome_identity(
                item.attempt.request,
                cast(
                    int,
                    cast(dict[str, object], item.attempt.request["target"])[
                        "expiration_timestamp_ms"
                    ],
                ),
                event_date,
                item.delivery_price,
            )
            for item in attempts
            if item.delivery_price is not None
        )
        _mark_conflicted_official_delivery_outcomes(outcome_identities)
        raise ProspectiveDeliveryOutcomeConflict(
            event_date,
            tuple(sorted({item.attempt.attempt_evidence_identity for item in attempts})),
        )


def _mint_prospective_outcome(
    repository_root: Path,
    normalized: _NormalizedAttempt,
    *,
    source_evidence_identities: tuple[str, ...],
) -> OfficialDeliveryPriceOutcome:
    attempt = normalized.attempt
    price = normalized.delivery_price
    if price is None or attempt.response_sha256 is None:
        raise ProspectiveDeliveryPriceError(
            ProspectiveOutcomeState.OUTCOME_MALFORMED_RESPONSE,
            "cannot mint an official outcome without one exact positive target row",
        )
    truth_version, truth_hash = _validate_truth_pack(repository_root.resolve())
    authority = cast(dict[str, object], attempt.request["authority"])
    if (
        authority.get("truth_pack_version") != truth_version
        or authority.get("truth_pack_sha256") != truth_hash
    ):
        raise ProspectiveDeliveryPriceError(
            ProspectiveOutcomeState.OUTCOME_EVIDENCE_HASH_MISMATCH,
            "current truth-pack identity differs from the retained request identity",
        )
    target = cast(dict[str, object], attempt.request["target"])
    expiry_ms = cast(int, target["expiration_timestamp_ms"])
    expiry = btc_usdc_daily_expiry_utc(expiry_ms)
    completed = _parse_utc(cast(str, attempt.receipt["retrieval_completed_utc"]))
    available = max(completed, attempt.durable_available_utc)
    if available < completed:
        raise ProspectiveDeliveryPriceError(
            ProspectiveOutcomeState.OUTCOME_DURABILITY_FAILURE,
            "outcome availability precedes retrieval completion",
        )
    values: dict[str, object] = {
        "venue": "DERIBIT",
        "product_family": "BTC_LINEAR_USDC_OPTIONS",
        "expiry_family": BTC_USDC_DAILY_EXPIRY_FAMILY,
        "index_name": BTC_USDC_DELIVERY_SERIES,
        "expiration_timestamp_ms": expiry_ms,
        "expiry_utc": expiry,
        "event_date": normalized.event_date,
        "event_date_match_policy": "PRODUCT_EXPIRY_BOUND_EVENT_DATE_MATCH",
        "delivery_price": price,
        "price_unit": "USDC_PER_BTC",
        "payout_currency": "USDC",
        "endpoint": DELIVERY_PRICE_ENDPOINT,
        "request_identity": attempt.attempt_evidence_identity,
        "request_identity_sha256": attempt.request_sha256,
        "canonical_request_sha256": attempt.canonical_request_sha256,
        "response_sha256": attempt.response_sha256,
        "receipt_sha256": attempt.receipt_sha256,
        "authority_decision_sha256": attempt.request["authority_decision_sha256"],
        "retrieval_completed_utc": completed,
        "durable_evidence_commit": None,
        "durable_evidence_identity": attempt.attempt_evidence_identity,
        "durable_evidence_available_utc": attempt.durable_available_utc,
        "availability_time_utc": available,
        "truth_pack_version": truth_version,
        "truth_pack_sha256": truth_hash,
        "product_mapping_fact_id": PRODUCT_MAPPING_FACT_ID,
        "product_mapping_observation_sha256s": (),
        "source_evidence_version": PROSPECTIVE_DELIVERY_OUTCOME_VERSION,
        "source_evidence_identities": source_evidence_identities,
        "scheduled_opportunity_id": target["opportunity_id"],
        "market_session_identity": target["market_session_identity"],
        "market_session_manifest_sha256": target["market_session_manifest_sha256"],
        "outcome_identity": _prospective_outcome_identity(
            attempt.request,
            expiry_ms,
            normalized.event_date,
            price,
        ),
    }
    return _issue_official_delivery_price_outcome(values)


def _prospective_outcome_identity(
    request: dict[str, object],
    expiration_timestamp_ms: int,
    event_date: date,
    delivery_price: Decimal,
) -> str:
    authority = cast(dict[str, object], request["authority"])
    identity = {
        "source_evidence_version": PROSPECTIVE_DELIVERY_OUTCOME_VERSION,
        "official_outcome_version": OFFICIAL_DELIVERY_OUTCOME_VERSION,
        "authority_decision_sha256": request["authority_decision_sha256"],
        "truth_pack_sha256": authority["truth_pack_sha256"],
        "product_mapping_fact_id": PRODUCT_MAPPING_FACT_ID,
        "index_name": BTC_USDC_DELIVERY_SERIES,
        "expiration_timestamp_ms": expiration_timestamp_ms,
        "event_date": event_date.isoformat(),
        "price_unit": "USDC_PER_BTC",
        "delivery_price": _canonical_decimal(delivery_price),
    }
    return _sha256(_canonical_json(identity))


def _normalized_record(
    attempt: _VerifiedAttempt,
    *,
    state: ProspectiveOutcomeState,
    event_date: date,
    delivery_price: Decimal | None,
    outcome_identity: str | None,
) -> bytes:
    target = cast(dict[str, object], attempt.request["target"])
    return _canonical_json(
        {
            "schema_version": PROSPECTIVE_DELIVERY_OUTCOME_VERSION,
            "attempt_evidence_identity": attempt.attempt_evidence_identity,
            "request_identity_sha256": attempt.request_sha256,
            "canonical_request_sha256": attempt.canonical_request_sha256,
            "response_sha256": attempt.response_sha256,
            "durability_receipt_sha256": attempt.durability_receipt_sha256,
            "state": state.value,
            "index_name": BTC_USDC_DELIVERY_SERIES,
            "expiration_timestamp_ms": target["expiration_timestamp_ms"],
            "event_date": event_date.isoformat(),
            "delivery_price": (
                _canonical_decimal(delivery_price) if delivery_price is not None else None
            ),
            "price_unit": "USDC_PER_BTC",
            "outcome_identity": outcome_identity,
            "availability_time_utc": (
                _format_utc(
                    max(
                        _parse_utc(cast(str, attempt.receipt["retrieval_completed_utc"])),
                        attempt.durable_available_utc,
                    )
                )
                if delivery_price is not None
                else None
            ),
        }
    )


def _persist_normalized(store_root: Path, attempt_id: str, normalized_bytes: bytes) -> None:
    if len(normalized_bytes) > MAX_OUTCOME_NORMALIZED_BYTES:
        raise ProspectiveDeliveryPriceError(
            ProspectiveOutcomeState.OUTCOME_DURABILITY_FAILURE,
            "normalized outcome exceeds the frozen 16 MiB cap",
            evidence_identities=(attempt_id,),
        )
    normalized_root = store_root / "normalized"
    receipt_root = store_root / "normalized_receipts"
    normalized_root.mkdir(parents=True, exist_ok=True)
    receipt_root.mkdir(parents=True, exist_ok=True)
    normalized_path = normalized_root / f"{attempt_id}.json"
    normalized_receipt_path = receipt_root / f"{attempt_id}.json"
    digest = _sha256(normalized_bytes)
    receipt_bytes = _canonical_json(
        {
            "schema_version": PROSPECTIVE_DELIVERY_OUTCOME_VERSION,
            "attempt_evidence_identity": attempt_id,
            "normalized_bytes": len(normalized_bytes),
            "normalized_sha256": digest,
        }
    )
    _create_or_verify(normalized_path, normalized_bytes)
    _create_or_verify(normalized_receipt_path, receipt_bytes)
    try:
        retained = normalized_path.read_bytes()
        retained_receipt = _strict_json_object(
            normalized_receipt_path.read_bytes(), "normalized-outcome receipt"
        )
    except OSError as exc:
        raise ProspectiveDeliveryPriceError(
            ProspectiveOutcomeState.OUTCOME_DURABILITY_FAILURE,
            "normalized outcome or its receipt cannot be read back",
            evidence_identities=(attempt_id,),
        ) from exc
    if (
        retained != normalized_bytes
        or retained_receipt.get("attempt_evidence_identity") != attempt_id
        or retained_receipt.get("normalized_bytes") != len(retained)
        or retained_receipt.get("normalized_sha256") != _sha256(retained)
    ):
        raise ProspectiveDeliveryPriceError(
            ProspectiveOutcomeState.OUTCOME_EVIDENCE_HASH_MISMATCH,
            "normalized outcome or its receipt failed read-back verification",
            evidence_identities=(attempt_id,),
        )


def _create_or_verify(path: Path, content: bytes) -> None:
    if path.exists():
        try:
            existing = path.read_bytes()
        except OSError as exc:
            raise ProspectiveDeliveryPriceError(
                ProspectiveOutcomeState.OUTCOME_DURABILITY_FAILURE,
                f"cannot read existing append-only artifact {path.name}",
            ) from exc
        if existing != content:
            raise ProspectiveDeliveryPriceError(
                ProspectiveOutcomeState.OUTCOME_EVIDENCE_HASH_MISMATCH,
                f"refusing to overwrite conflicting immutable artifact {path.name}",
            )
        return
    try:
        _atomic_create(path, content)
    except (OSError, CaptureIntegrityError) as exc:
        if path.exists():
            _create_or_verify(path, content)
            return
        raise ProspectiveDeliveryPriceError(
            ProspectiveOutcomeState.OUTCOME_DURABILITY_FAILURE,
            f"cannot persist append-only artifact {path.name}",
        ) from exc


def _parse_response_rows(response_bytes: bytes) -> tuple[tuple[date, Decimal], ...]:
    try:
        text = response_bytes.decode("utf-8", errors="strict")
        body = json.loads(
            text,
            parse_float=Decimal,
            parse_int=int,
            parse_constant=_reject_json_constant,
            object_pairs_hook=_strict_object_pairs,
        )
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError, TypeError) as exc:
        raise ProspectiveDeliveryPriceError(
            ProspectiveOutcomeState.OUTCOME_MALFORMED_RESPONSE,
            "public delivery-price response is not strict UTF-8 JSON",
        ) from exc
    if type(body) is not dict:
        raise ProspectiveDeliveryPriceError(
            ProspectiveOutcomeState.OUTCOME_PROTOCOL_ERROR,
            "public delivery-price response envelope must be an object",
        )
    if "error" in body:
        raise ProspectiveDeliveryPriceError(
            ProspectiveOutcomeState.OUTCOME_PROTOCOL_ERROR,
            "public delivery-price API returned an error envelope",
        )
    if body.get("jsonrpc") != "2.0" or body.get("testnet") is not False:
        raise ProspectiveDeliveryPriceError(
            ProspectiveOutcomeState.OUTCOME_PROTOCOL_ERROR,
            "response is not a production Deribit JSON-RPC result",
        )
    result = body.get("result")
    if (
        type(result) is not dict
        or type(result.get("data")) is not list
        or type(result.get("records_total")) is not int
        or result["records_total"] < 0
    ):
        raise ProspectiveDeliveryPriceError(
            ProspectiveOutcomeState.OUTCOME_PROTOCOL_ERROR,
            "public response lacks the verified result.data/records_total structure",
        )
    if (
        result["records_total"] < len(result["data"])
        or len(result["data"]) > PUBLIC_DELIVERY_PRICE_PAGE_COUNT
    ):
        raise ProspectiveDeliveryPriceError(
            ProspectiveOutcomeState.OUTCOME_PROTOCOL_ERROR,
            "public response row count is inconsistent with its total or requested page",
        )
    rows: list[tuple[date, Decimal]] = []
    seen_dates: set[date] = set()
    for row in result["data"]:
        if type(row) is not dict:
            raise ProspectiveDeliveryPriceError(
                ProspectiveOutcomeState.OUTCOME_MALFORMED_RESPONSE,
                "delivery-price row must be an object",
            )
        if "date" not in row:
            raise ProspectiveDeliveryPriceError(
                ProspectiveOutcomeState.OUTCOME_EVENT_DATE_MISSING,
                "delivery-price row lacks its required event date",
            )
        if set(row) != {"date", "delivery_price"}:
            raise ProspectiveDeliveryPriceError(
                ProspectiveOutcomeState.OUTCOME_MALFORMED_RESPONSE,
                "delivery-price row has an unsupported field set",
            )
        try:
            event_date = _parse_event_date(row["date"])
        except DeliveryPriceEvidenceError as exc:
            raise ProspectiveDeliveryPriceError(
                ProspectiveOutcomeState.OUTCOME_MALFORMED_RESPONSE,
                "delivery-price event date is malformed",
            ) from exc
        if event_date in seen_dates:
            raise ProspectiveDeliveryPriceError(
                ProspectiveOutcomeState.OUTCOME_EVENT_DATE_AMBIGUOUS,
                f"response contains duplicate event date {event_date.isoformat()}",
            )
        seen_dates.add(event_date)
        raw_price = row["delivery_price"]
        if type(raw_price) not in (int, Decimal):
            raise ProspectiveDeliveryPriceError(
                ProspectiveOutcomeState.OUTCOME_MALFORMED_RESPONSE,
                "delivery_price must be an exact JSON number",
            )
        price = Decimal(raw_price)
        if not price.is_finite() or price <= 0:
            raise ProspectiveDeliveryPriceError(
                ProspectiveOutcomeState.OUTCOME_MALFORMED_RESPONSE,
                "delivery_price must be finite and strictly positive",
            )
        rows.append((event_date, price))
    return tuple(rows)


def _strict_object_pairs(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON object key: {key}")
        result[key] = value
    return result


def _reject_json_constant(value: str) -> object:
    raise ValueError(f"nonstandard JSON number: {value}")


def _strict_json_object(raw: bytes, label: str) -> dict[str, object]:
    try:
        parsed = json.loads(
            raw.decode("utf-8", errors="strict"),
            object_pairs_hook=_strict_object_pairs,
            parse_constant=_reject_json_constant,
        )
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError, TypeError) as exc:
        raise ProspectiveDeliveryPriceError(
            ProspectiveOutcomeState.OUTCOME_EVIDENCE_HASH_MISMATCH,
            f"stored {label} is not strict UTF-8 JSON",
        ) from exc
    if type(parsed) is not dict:
        raise ProspectiveDeliveryPriceError(
            ProspectiveOutcomeState.OUTCOME_EVIDENCE_HASH_MISMATCH,
            f"stored {label} must be a JSON object",
        )
    return cast(dict[str, object], parsed)


def _logical_request_from_identity(identity: dict[str, object]) -> dict[str, object]:
    result = dict(identity)
    result.pop("attempt_id", None)
    result.pop("request_created_utc", None)
    return result


def _canonical_json(value: object) -> bytes:
    return json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    ).encode("utf-8")


def _sha256(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def _canonical_decimal(value: Decimal) -> str:
    sign, digits, exponent = value.as_tuple()
    if not isinstance(exponent, int):
        raise ValueError("canonical decimal requires a finite value")
    significant_digits = list(digits)
    if not any(significant_digits):
        return "0"
    while significant_digits[-1] == 0:
        significant_digits.pop()
        exponent += 1
    return str(Decimal((sign, tuple(significant_digits), exponent)))


def _format_utc(value: datetime) -> str:
    normalized = _require_utc(value, "timestamp")
    return normalized.isoformat(timespec="microseconds").replace("+00:00", "Z")


def _parse_utc(value: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (AttributeError, TypeError, ValueError) as exc:
        raise ValueError("timestamp must be ISO-8601 UTC") from exc
    return _require_utc(parsed, "timestamp")


def _require_utc(value: datetime, label: str) -> datetime:
    if (
        type(value) is not datetime
        or value.tzinfo is None
        or value.utcoffset() != UTC.utcoffset(value)
    ):
        raise ProspectiveDeliveryPriceError(
            ProspectiveOutcomeState.OUTCOME_PROTOCOL_ERROR,
            f"{label} must be timezone-aware UTC",
        )
    return value.astimezone(UTC)


def _bounded_error(value: str | None) -> str | None:
    if value is None:
        return None
    return " ".join(value.strip().split())[:256] or "unspecified transport error"
