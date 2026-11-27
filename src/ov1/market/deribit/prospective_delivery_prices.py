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

from ov1.execution.prospective_pair_profile import PROSPECTIVE_PAIR_CAPTURE_PROFILE_ID
from ov1.execution.s2_capture_profile import (
    MAX_HTTP_RESPONSE_BYTES,
    MAX_MANIFEST_AND_RECEIPT_BYTES,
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

PROSPECTIVE_DELIVERY_OUTCOME_VERSION = "ov1.deribit.prospective_delivery_price_outcome.v2"
PROSPECTIVE_EVIDENCE_PACKAGE_VERSION = "ov1.deribit.prospective_delivery_evidence.v2"
PROSPECTIVE_SERIES_PACKAGE_VERSION = "ov1.deribit.prospective_delivery_series.v2"
_LEGACY_PROSPECTIVE_SERIES_PACKAGE_VERSION = "ov1.deribit.prospective_delivery_series.v1"
PROSPECTIVE_DURABILITY_AUTHORITY_VERSION = "ov1.local.atomic_create_only_evidence.v1"
PRODUCT_MAPPING_FACT_ID = "settlement.btc_usdc_delivery_index_mapping"
MAX_PROSPECTIVE_RESPONSE_BYTES = min(MAX_HTTP_RESPONSE_BYTES, MAX_OUTCOME_RAW_BYTES)
MAX_OUTCOME_SERIES_RAW_BYTES = MAX_OUTCOME_RAW_BYTES
MAX_OUTCOME_SERIES_PAGE_COUNT = 1000
MAX_OUTCOME_SERIES_METADATA_BYTES = MAX_MANIFEST_AND_RECEIPT_BYTES // 2
PUBLIC_DELIVERY_PRICE_PAGE_COUNT = 1000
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
    OUTCOME_PAGESET_CHANGED_DURING_ACQUISITION = "OUTCOME_PAGESET_CHANGED_DURING_ACQUISITION"
    OUTCOME_PAGESET_INCONSISTENT = "OUTCOME_PAGESET_INCONSISTENT"
    OUTCOME_PAGESET_ATOMICITY_UNPROVEN = "OUTCOME_PAGESET_ATOMICITY_UNPROVEN"
    OUTCOME_STORAGE_ENVELOPE_REQUIRES_REVIEW = "OUTCOME_STORAGE_ENVELOPE_REQUIRES_REVIEW"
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
        if self.profile_id not in {
            S2_CAPTURE_PROFILE_ID,
            PROSPECTIVE_PAIR_CAPTURE_PROFILE_ID,
        }:
            raise ProspectiveDeliveryPriceError(
                ProspectiveOutcomeState.OUTCOME_PROTOCOL_ERROR,
                "outcome opportunity profile identity is not a supported versioned capture profile",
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
    offset: int
    count: int
    series_attempt_identity_sha256: str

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
    series_evidence_identity: str
    page_evidence_identities: tuple[str, ...]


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
    package_manifest_sha256: str
    durable_available_utc: datetime
    durability_receipt_sha256: str


@dataclass(frozen=True, slots=True)
class _VerifiedSeries:
    series_attempt_identity_sha256: str
    series_evidence_identity: str
    series_manifest: dict[str, object]
    series_manifest_sha256: str
    durable_available_utc: datetime
    durability_receipt_sha256: str
    pages: tuple[_VerifiedAttempt, ...]
    rows: tuple[tuple[date, Decimal], ...]
    records_total: int
    pagination_range_complete: bool
    pageset_consistency_checked: bool
    source_snapshot_atomicity_established: bool
    terminal_state: ProspectiveOutcomeState | None


@dataclass(frozen=True, slots=True)
class _NormalizedAttempt:
    attempt: _VerifiedAttempt
    series: _VerifiedSeries
    event_date: date
    delivery_price: Decimal | None
    state: ProspectiveOutcomeState


def build_prospective_delivery_price_request(
    repository_root: Path,
    opportunity: OutcomeOpportunityBinding,
    *,
    attempt_id: str,
    request_created_utc: datetime,
    offset: int = 0,
) -> ProspectiveDeliveryPriceRequest:
    """Build one maximum-size page request in a prospective acquisition series."""
    if _ATTEMPT_RE.fullmatch(attempt_id) is None:
        raise ProspectiveDeliveryPriceError(
            ProspectiveOutcomeState.OUTCOME_PROTOCOL_ERROR,
            "attempt_id must be a short stable identifier using letters, digits, dot, dash, "
            "or underscore",
        )
    if type(offset) is not int or offset < 0 or offset % PUBLIC_DELIVERY_PRICE_PAGE_COUNT != 0:
        raise ProspectiveDeliveryPriceError(
            ProspectiveOutcomeState.OUTCOME_PROTOCOL_ERROR,
            "page offset must be a nonnegative multiple of the source maximum page size",
        )
    if offset // PUBLIC_DELIVERY_PRICE_PAGE_COUNT >= MAX_OUTCOME_SERIES_PAGE_COUNT:
        raise ProspectiveDeliveryPriceError(
            ProspectiveOutcomeState.OUTCOME_STORAGE_ENVELOPE_REQUIRES_REVIEW,
            "requested page position exceeds the frozen series page-count bound",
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
            ["offset", offset],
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
    series_attempt_identity = _series_attempt_identity(
        logical_identity,
        attempt_id=attempt_id,
        request_created_utc=created,
    )
    identity: dict[str, object] = {
        **logical_identity,
        "attempt_id": attempt_id,
        "request_created_utc": _format_utc(created),
        "series_attempt_identity_sha256": series_attempt_identity,
    }
    logical_hash = _sha256(_canonical_json(logical_identity))
    identity_hash = _sha256(_canonical_json(identity))
    return ProspectiveDeliveryPriceRequest(
        request_identity=identity,
        canonical_request_sha256=logical_hash,
        request_identity_sha256=identity_hash,
        authority_decision_sha256=authority_hash,
        offset=offset,
        count=PUBLIC_DELIVERY_PRICE_PAGE_COUNT,
        series_attempt_identity_sha256=series_attempt_identity,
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
    """Acquire one bounded, immutable set of pages; never retry or poll."""
    first_request = build_prospective_delivery_price_request(
        repository_root,
        opportunity,
        attempt_id=attempt_id,
        request_created_utc=request_created_utc,
        offset=0,
    )
    store_root = evidence_root.resolve()
    attempts_root = store_root / "attempts"
    durability_root = store_root / "durability"
    series_root = store_root / "series"
    series_durability_root = store_root / "series_durability"
    attempts_root.mkdir(parents=True, exist_ok=True)
    durability_root.mkdir(parents=True, exist_ok=True)
    series_root.mkdir(parents=True, exist_ok=True)
    series_durability_root.mkdir(parents=True, exist_ok=True)
    series_path = series_root / first_request.series_attempt_identity_sha256
    _assert_no_partial_attempts(attempts_root)

    if series_path.exists():
        series = _verify_series(store_root, first_request.series_attempt_identity_sha256)
        _raise_if_series_terminal(series)
        return _process_verified_series(
            repository_root,
            store_root,
            series,
        )
    _reject_reused_attempt_id(attempts_root, first_request)
    _assert_no_unclaimed_page_packages(store_root)
    first_page_path = attempts_root / first_request.request_identity_sha256
    first_partial_path = attempts_root / f".{first_request.request_identity_sha256}.partial"
    if first_page_path.exists() or first_partial_path.exists():
        raise ProspectiveDeliveryPriceError(
            ProspectiveOutcomeState.OUTCOME_DURABILITY_FAILURE,
            "page evidence exists without its immutable series manifest; refusing to resume",
        )

    pages: list[_VerifiedAttempt] = []
    parsed_pages: list[tuple[int, tuple[tuple[date, Decimal], ...]]] = []
    expected_total: int | None = None
    retained_raw_bytes = 0
    previous_durable: datetime | None = None
    offset = 0
    while True:
        request = build_prospective_delivery_price_request(
            repository_root,
            opportunity,
            attempt_id=attempt_id,
            request_created_utc=request_created_utc,
            offset=offset,
        )
        try:
            result = transport(request)
        except Exception as exc:
            raise ProspectiveDeliveryPriceError(
                ProspectiveOutcomeState.OUTCOME_TRANSPORT_ERROR,
                f"injected transport did not return a timestamped result ({type(exc).__name__})",
            ) from exc
        _validate_transport_result(request, result)
        if previous_durable is not None and result.retrieval_started_utc < previous_durable:
            raise ProspectiveDeliveryPriceError(
                ProspectiveOutcomeState.OUTCOME_DURABILITY_FAILURE,
                "next page retrieval began before the prior page was durable",
                evidence_identities=tuple(page.attempt_evidence_identity for page in pages),
            )
        response_length = len(result.response_bytes) if result.response_bytes is not None else None
        page_cap_ok = (
            response_length is not None and response_length <= MAX_PROSPECTIVE_RESPONSE_BYTES
        )
        series_cap_ok = (
            response_length is not None
            and retained_raw_bytes + response_length <= MAX_OUTCOME_SERIES_RAW_BYTES
        )
        attempt = _persist_page(
            store_root,
            request,
            result,
            retain_response=page_cap_ok and series_cap_ok,
            retained_raw_bytes_before_page=retained_raw_bytes,
            durability_clock=durability_clock,
        )
        pages.append(attempt)
        previous_durable = attempt.durable_available_utc
        if result.transport_error is not None:
            raise ProspectiveDeliveryPriceError(
                ProspectiveOutcomeState.OUTCOME_TRANSPORT_ERROR,
                "public outcome transport reported an error",
                evidence_identities=(attempt.attempt_evidence_identity,),
            )
        if result.http_status != 200 or result.response_bytes is None:
            raise ProspectiveDeliveryPriceError(
                ProspectiveOutcomeState.OUTCOME_PROTOCOL_ERROR,
                "public outcome response did not provide HTTP 200 with a response body",
                evidence_identities=(attempt.attempt_evidence_identity,),
            )
        if not page_cap_ok:
            series = _publish_series(
                store_root,
                first_request,
                pages,
                expected_records_total=expected_total,
                completion_state="STORAGE_LIMIT",
                terminal_state=ProspectiveOutcomeState.OUTCOME_RESPONSE_TOO_LARGE,
                durability_clock=durability_clock,
            )
            _raise_if_series_terminal(series)
        if not series_cap_ok:
            series = _publish_series(
                store_root,
                first_request,
                pages,
                expected_records_total=expected_total,
                completion_state="STORAGE_LIMIT",
                terminal_state=ProspectiveOutcomeState.OUTCOME_STORAGE_ENVELOPE_REQUIRES_REVIEW,
                durability_clock=durability_clock,
            )
            _raise_if_series_terminal(series)
        assert result.response_bytes is not None and response_length is not None
        retained_raw_bytes += response_length
        try:
            page_total, page_rows = _parse_response_page(result.response_bytes)
        except ProspectiveDeliveryPriceError:
            raise
        parsed_pages.append((page_total, page_rows))
        if expected_total is None:
            expected_total = page_total
        elif page_total != expected_total:
            series = _publish_series(
                store_root,
                first_request,
                pages,
                expected_records_total=expected_total,
                completion_state="INCONSISTENT",
                terminal_state=ProspectiveOutcomeState.OUTCOME_PAGESET_CHANGED_DURING_ACQUISITION,
                durability_clock=durability_clock,
            )
            _raise_if_series_terminal(series)
        expected_page_rows = min(
            PUBLIC_DELIVERY_PRICE_PAGE_COUNT,
            max(expected_total - offset, 0),
        )
        if len(page_rows) != expected_page_rows:
            series = _publish_series(
                store_root,
                first_request,
                pages,
                expected_records_total=expected_total,
                completion_state="INCONSISTENT",
                terminal_state=ProspectiveOutcomeState.OUTCOME_PAGESET_INCONSISTENT,
                durability_clock=durability_clock,
            )
            _raise_if_series_terminal(series)
        required_pages = max(
            1,
            (expected_total + PUBLIC_DELIVERY_PRICE_PAGE_COUNT - 1)
            // PUBLIC_DELIVERY_PRICE_PAGE_COUNT,
        )
        if required_pages > MAX_OUTCOME_SERIES_PAGE_COUNT:
            series = _publish_series(
                store_root,
                first_request,
                pages,
                expected_records_total=expected_total,
                completion_state="STORAGE_LIMIT",
                terminal_state=ProspectiveOutcomeState.OUTCOME_STORAGE_ENVELOPE_REQUIRES_REVIEW,
                durability_clock=durability_clock,
            )
            _raise_if_series_terminal(series)
        if offset + PUBLIC_DELIVERY_PRICE_PAGE_COUNT >= expected_total:
            break
        offset += PUBLIC_DELIVERY_PRICE_PAGE_COUNT

    assert expected_total is not None
    terminal_state = _complete_pageset_terminal_state(
        first_request,
        pages,
        parsed_pages,
        expected_total,
    )
    pagination_range_complete = True
    pageset_consistency_checked = terminal_state is None
    source_snapshot_atomicity_established = len(pages) == 1
    if terminal_state is None and not source_snapshot_atomicity_established:
        terminal_state = ProspectiveOutcomeState.OUTCOME_PAGESET_ATOMICITY_UNPROVEN
    series = _publish_series(
        store_root,
        first_request,
        pages,
        expected_records_total=expected_total,
        completion_state="COMPLETE" if pageset_consistency_checked else "INCONSISTENT",
        terminal_state=terminal_state,
        pagination_range_complete=pagination_range_complete,
        pageset_consistency_checked=pageset_consistency_checked,
        source_snapshot_atomicity_established=source_snapshot_atomicity_established,
        durability_clock=durability_clock,
    )
    _raise_if_series_terminal(series)
    return _process_verified_series(repository_root, store_root, series)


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


def verify_prospective_series(
    evidence_root: Path,
    series_identity_sha256: str,
) -> str:
    """Verify retained series integrity and return identity if it has authority."""
    if _SHA256_RE.fullmatch(series_identity_sha256) is None:
        raise ProspectiveDeliveryPriceError(
            ProspectiveOutcomeState.OUTCOME_EVIDENCE_HASH_MISMATCH,
            "series identity must be a lowercase SHA-256",
        )
    store_root = evidence_root.resolve()
    series_root = store_root / "series"
    if not series_root.exists():
        raise ProspectiveDeliveryPriceError(
            ProspectiveOutcomeState.OUTCOME_DURABILITY_FAILURE,
            "prospective acquisition series is missing",
        )
    for path in sorted(series_root.iterdir()):
        if path.is_dir() and not path.is_symlink() and not path.name.startswith("."):
            series = _verify_series(store_root, path.name)
            if series.series_evidence_identity == series_identity_sha256:
                _raise_if_series_terminal(series)
                return series.series_evidence_identity
    raise ProspectiveDeliveryPriceError(
        ProspectiveOutcomeState.OUTCOME_EVIDENCE_HASH_MISMATCH,
        "no retained complete series matches the requested series identity",
        evidence_identities=(series_identity_sha256,),
    )


def _verify_series(store_root: Path, series_attempt_identity_sha256: str) -> _VerifiedSeries:
    series_path = store_root / "series" / series_attempt_identity_sha256
    if not series_path.is_dir() or series_path.is_symlink():
        raise ProspectiveDeliveryPriceError(
            ProspectiveOutcomeState.OUTCOME_DURABILITY_FAILURE,
            "complete prospective acquisition series is missing",
        )
    try:
        manifest_bytes = (series_path / "series_manifest.json").read_bytes()
        durability_bytes = (
            store_root / "series_durability" / f"{series_attempt_identity_sha256}.json"
        ).read_bytes()
    except OSError as exc:
        raise ProspectiveDeliveryPriceError(
            ProspectiveOutcomeState.OUTCOME_DURABILITY_FAILURE,
            "prospective series manifest or durability record is incomplete",
        ) from exc
    manifest = _strict_json_object(manifest_bytes, "series manifest")
    durability = _strict_json_object(durability_bytes, "series durability record")
    legacy_manifest_fields = {
        "schema_version",
        "series_attempt_identity_sha256",
        "series_identity_sha256",
        "target",
        "index_name",
        "page_size",
        "records_total",
        "ordered_pages",
        "page_count",
        "raw_response_bytes_retained",
        "raw_response_bytes_observed",
        "raw_response_series_cap_bytes",
        "metadata_series_cap_bytes",
        "completion_state",
        "terminal_state",
        "ordering_assumption",
        "consistency_rule",
    }
    current_manifest_fields = legacy_manifest_fields | {
        "pagination_range_complete",
        "pageset_consistency_checked",
        "source_snapshot_atomicity_established",
        "authority_rule",
    }
    manifest_version = manifest.get("schema_version")
    is_legacy_manifest = manifest_version == _LEGACY_PROSPECTIVE_SERIES_PACKAGE_VERSION
    expected_manifest_fields = (
        legacy_manifest_fields if is_legacy_manifest else current_manifest_fields
    )
    if (
        set(manifest) != expected_manifest_fields
        or type(manifest_version) is not str
        or manifest_version
        not in {
            PROSPECTIVE_SERIES_PACKAGE_VERSION,
            _LEGACY_PROSPECTIVE_SERIES_PACKAGE_VERSION,
        }
        or manifest.get("series_attempt_identity_sha256") != series_attempt_identity_sha256
        or manifest.get("index_name") != BTC_USDC_DELIVERY_SERIES
        or manifest.get("page_size") != PUBLIC_DELIVERY_PRICE_PAGE_COUNT
        or manifest.get("raw_response_series_cap_bytes") != MAX_OUTCOME_SERIES_RAW_BYTES
        or manifest.get("metadata_series_cap_bytes") != MAX_OUTCOME_SERIES_METADATA_BYTES
        or manifest.get("ordering_assumption") != "NONE"
        or manifest.get("consistency_rule")
        != (
            "STABLE_RECORDS_TOTAL_EXACT_OFFSET_CARDINALITY_COMPLETE_RANGE_"
            "UNIQUE_EVENT_DATES_NO_REPEATED_PAGE_RESPONSES"
        )
        or (
            not is_legacy_manifest
            and manifest.get("authority_rule")
            != ("ONE_COMPLETE_RESPONSE_COVERS_CURRENT_RESULT_SET_NO_CROSS_REQUEST_SNAPSHOT_CLAIM")
        )
    ):
        raise ProspectiveDeliveryPriceError(
            ProspectiveOutcomeState.OUTCOME_EVIDENCE_HASH_MISMATCH,
            "series manifest schema or frozen source bounds do not verify",
        )
    manifest_core = {
        key: value for key, value in manifest.items() if key != "series_identity_sha256"
    }
    series_identity = _series_identity(manifest_core)
    if manifest.get("series_identity_sha256") != series_identity:
        raise ProspectiveDeliveryPriceError(
            ProspectiveOutcomeState.OUTCOME_EVIDENCE_HASH_MISMATCH,
            "series identity does not bind its manifest contents",
        )
    if set(durability) != {
        "schema_version",
        "series_attempt_identity_sha256",
        "series_identity_sha256",
        "series_manifest_sha256",
        "durable_evidence_available_utc",
    } or (
        durability.get("schema_version") != PROSPECTIVE_DURABILITY_AUTHORITY_VERSION
        or durability.get("series_attempt_identity_sha256") != series_attempt_identity_sha256
        or durability.get("series_identity_sha256") != series_identity
        or durability.get("series_manifest_sha256") != _sha256(manifest_bytes)
    ):
        raise ProspectiveDeliveryPriceError(
            ProspectiveOutcomeState.OUTCOME_EVIDENCE_HASH_MISMATCH,
            "series durability record does not bind the immutable manifest",
        )
    raw_pages = manifest.get("ordered_pages")
    if (
        type(raw_pages) is not list
        or not raw_pages
        or len(raw_pages) > MAX_OUTCOME_SERIES_PAGE_COUNT
        or type(manifest.get("page_count")) is not int
        or manifest.get("page_count") != len(raw_pages)
    ):
        raise ProspectiveDeliveryPriceError(
            ProspectiveOutcomeState.OUTCOME_EVIDENCE_HASH_MISMATCH,
            "series page list is empty, oversized, or inconsistently counted",
        )
    pages: list[_VerifiedAttempt] = []
    rows: list[tuple[date, Decimal]] = []
    totals: list[int] = []
    row_counts: list[int] = []
    for index, raw_entry in enumerate(raw_pages):
        if type(raw_entry) is not dict:
            raise ProspectiveDeliveryPriceError(
                ProspectiveOutcomeState.OUTCOME_EVIDENCE_HASH_MISMATCH,
                "series page entry is not an object",
            )
        request_hash = raw_entry.get("request_identity_sha256")
        if type(request_hash) is not str or _SHA256_RE.fullmatch(request_hash) is None:
            raise ProspectiveDeliveryPriceError(
                ProspectiveOutcomeState.OUTCOME_EVIDENCE_HASH_MISMATCH,
                "series page request identity is malformed",
            )
        page_path = store_root / "attempts" / request_hash
        attempt = _verify_attempt(store_root, None, expected_path=page_path)
        params = cast(list[list[object]], attempt.request["parameters"])
        expected_offset = index * PUBLIC_DELIVERY_PRICE_PAGE_COUNT
        if (
            attempt.request.get("series_attempt_identity_sha256") != series_attempt_identity_sha256
            or attempt.request.get("target") != manifest.get("target")
            or params[0][1] != BTC_USDC_DELIVERY_SERIES
            or params[1][1] != expected_offset
            or params[2][1] != PUBLIC_DELIVERY_PRICE_PAGE_COUNT
            or _series_page_entry(attempt) != raw_entry
        ):
            raise ProspectiveDeliveryPriceError(
                ProspectiveOutcomeState.OUTCOME_EVIDENCE_HASH_MISMATCH,
                "series page order or page-level hash bindings do not verify",
                evidence_identities=(request_hash,),
            )
        pages.append(attempt)
        if attempt.response_bytes is not None:
            page_total, page_rows = _parse_response_page(attempt.response_bytes)
            totals.append(page_total)
            row_counts.append(len(page_rows))
            rows.extend(page_rows)
    try:
        durable_available = _parse_utc(cast(str, durability["durable_evidence_available_utc"]))
    except (TypeError, ValueError) as exc:
        raise ProspectiveDeliveryPriceError(
            ProspectiveOutcomeState.OUTCOME_EVIDENCE_HASH_MISMATCH,
            "series durable timestamp is malformed",
        ) from exc
    required_available = max(
        [page.durable_available_utc for page in pages]
        + [_parse_utc(cast(str, page.receipt["retrieval_completed_utc"])) for page in pages]
    )
    if durable_available < required_available:
        raise ProspectiveDeliveryPriceError(
            ProspectiveOutcomeState.OUTCOME_DURABILITY_FAILURE,
            "series durability precedes required page retrieval or durability",
            evidence_identities=tuple(page.attempt_evidence_identity for page in pages),
        )
    retained, observed = _response_byte_counts(pages)
    if (
        retained != manifest.get("raw_response_bytes_retained")
        or observed != manifest.get("raw_response_bytes_observed")
        or retained > MAX_OUTCOME_SERIES_RAW_BYTES
        or _page_metadata_bytes(store_root, pages) + len(manifest_bytes) + len(durability_bytes)
        > MAX_OUTCOME_SERIES_METADATA_BYTES
    ):
        raise ProspectiveDeliveryPriceError(
            ProspectiveOutcomeState.OUTCOME_EVIDENCE_HASH_MISMATCH,
            "series raw or metadata accounting does not verify against frozen caps",
            evidence_identities=tuple(page.attempt_evidence_identity for page in pages),
        )
    completion_state = manifest.get("completion_state")
    terminal_raw = manifest.get("terminal_state")
    if type(completion_state) is not str or completion_state not in {
        "COMPLETE",
        "INCONSISTENT",
        "STORAGE_LIMIT",
    }:
        raise ProspectiveDeliveryPriceError(
            ProspectiveOutcomeState.OUTCOME_EVIDENCE_HASH_MISMATCH,
            "series completion state is unsupported",
        )
    if terminal_raw is not None:
        try:
            ProspectiveOutcomeState(cast(str, terminal_raw))
        except (TypeError, ValueError) as exc:
            raise ProspectiveDeliveryPriceError(
                ProspectiveOutcomeState.OUTCOME_EVIDENCE_HASH_MISMATCH,
                "series terminal state is unsupported",
            ) from exc
    records_total = manifest.get("records_total")
    if records_total is not None and (type(records_total) is not int or records_total < 0):
        raise ProspectiveDeliveryPriceError(
            ProspectiveOutcomeState.OUTCOME_EVIDENCE_HASH_MISMATCH,
            "series expected records_total is invalid",
        )
    target_raw = manifest.get("target")
    if type(target_raw) is not dict or type(target_raw.get("event_date")) is not str:
        raise ProspectiveDeliveryPriceError(
            ProspectiveOutcomeState.OUTCOME_EVIDENCE_HASH_MISMATCH,
            "series target event date is malformed",
        )
    try:
        target_date = date.fromisoformat(cast(str, target_raw["event_date"]))
    except ValueError as exc:
        raise ProspectiveDeliveryPriceError(
            ProspectiveOutcomeState.OUTCOME_EVIDENCE_HASH_MISMATCH,
            "series target event date is malformed",
        ) from exc
    (
        pagination_range_complete,
        pageset_consistency_checked,
        source_snapshot_atomicity_established,
        duplicate_target,
    ) = _page_set_authority_flags(
        records_total if type(records_total) is int else None,
        pages,
        totals,
        row_counts,
        rows,
        target_date,
    )
    if not is_legacy_manifest:
        stored_flags = (
            manifest.get("pagination_range_complete"),
            manifest.get("pageset_consistency_checked"),
            manifest.get("source_snapshot_atomicity_established"),
        )
        if any(type(flag) is not bool for flag in stored_flags) or stored_flags != (
            pagination_range_complete,
            pageset_consistency_checked,
            source_snapshot_atomicity_established,
        ):
            raise ProspectiveDeliveryPriceError(
                ProspectiveOutcomeState.OUTCOME_EVIDENCE_HASH_MISMATCH,
                "series authority dimensions do not match verified page evidence",
            )
    if completion_state == "COMPLETE" and not pagination_range_complete:
        raise ProspectiveDeliveryPriceError(
            ProspectiveOutcomeState.OUTCOME_EVIDENCE_HASH_MISMATCH,
            "complete series does not cover the exact records_total range",
            evidence_identities=tuple(page.attempt_evidence_identity for page in pages),
        )
    if completion_state == "COMPLETE" and not pageset_consistency_checked:
        legacy_ambiguous = (
            is_legacy_manifest
            and terminal_raw == ProspectiveOutcomeState.OUTCOME_EVENT_DATE_AMBIGUOUS.value
            and duplicate_target
        )
        if not legacy_ambiguous:
            raise ProspectiveDeliveryPriceError(
                ProspectiveOutcomeState.OUTCOME_EVIDENCE_HASH_MISMATCH,
                "complete series does not pass its source-set consistency checks",
                evidence_identities=tuple(page.attempt_evidence_identity for page in pages),
            )
    if completion_state == "INCONSISTENT" and (terminal_raw is None or pageset_consistency_checked):
        raise ProspectiveDeliveryPriceError(
            ProspectiveOutcomeState.OUTCOME_EVIDENCE_HASH_MISMATCH,
            "inconsistent series has no corresponding failed consistency check",
        )
    if completion_state == "STORAGE_LIMIT" and terminal_raw is None:
        raise ProspectiveDeliveryPriceError(
            ProspectiveOutcomeState.OUTCOME_EVIDENCE_HASH_MISMATCH,
            "storage-limited series has no terminal state",
        )
    if terminal_raw == ProspectiveOutcomeState.OUTCOME_EVENT_DATE_AMBIGUOUS.value and (
        not pagination_range_complete or not duplicate_target
    ):
        raise ProspectiveDeliveryPriceError(
            ProspectiveOutcomeState.OUTCOME_EVIDENCE_HASH_MISMATCH,
            "ambiguous terminal state lacks a complete range and repeated target date",
        )
    if terminal_raw == ProspectiveOutcomeState.OUTCOME_PAGESET_ATOMICITY_UNPROVEN.value and (
        completion_state != "COMPLETE"
        or len(pages) <= 1
        or not pagination_range_complete
        or not pageset_consistency_checked
        or source_snapshot_atomicity_established
    ):
        raise ProspectiveDeliveryPriceError(
            ProspectiveOutcomeState.OUTCOME_EVIDENCE_HASH_MISMATCH,
            "atomicity-unproven state does not match a consistent multi-page series",
        )
    terminal_state = (
        ProspectiveOutcomeState(cast(str, terminal_raw)) if terminal_raw is not None else None
    )
    if terminal_state is None:
        if not pageset_consistency_checked:
            raise ProspectiveDeliveryPriceError(
                ProspectiveOutcomeState.OUTCOME_EVIDENCE_HASH_MISMATCH,
                "nonterminal series does not pass source-set consistency checks",
            )
        if not source_snapshot_atomicity_established:
            if is_legacy_manifest and pagination_range_complete:
                terminal_state = ProspectiveOutcomeState.OUTCOME_PAGESET_ATOMICITY_UNPROVEN
            else:
                raise ProspectiveDeliveryPriceError(
                    ProspectiveOutcomeState.OUTCOME_EVIDENCE_HASH_MISMATCH,
                    "multi-page source authority is not explicitly blocked in its manifest",
                )
    return _VerifiedSeries(
        series_attempt_identity_sha256=series_attempt_identity_sha256,
        series_evidence_identity=series_identity,
        series_manifest=manifest,
        series_manifest_sha256=_sha256(manifest_bytes),
        durable_available_utc=durable_available,
        durability_receipt_sha256=_sha256(durability_bytes),
        pages=tuple(pages),
        rows=tuple(rows),
        records_total=records_total if type(records_total) is int else (totals[0] if totals else 0),
        pagination_range_complete=pagination_range_complete,
        pageset_consistency_checked=pageset_consistency_checked,
        source_snapshot_atomicity_established=source_snapshot_atomicity_established,
        terminal_state=terminal_state,
    )


def _raise_if_series_terminal(series: _VerifiedSeries) -> None:
    terminal_state = series.terminal_state
    if terminal_state is None and not series.source_snapshot_atomicity_established:
        terminal_state = ProspectiveOutcomeState.OUTCOME_PAGESET_ATOMICITY_UNPROVEN
    if terminal_state is None:
        return
    raise ProspectiveDeliveryPriceError(
        terminal_state,
        f"retained acquisition series ended in {terminal_state.value}",
        evidence_identities=tuple(
            [page.attempt_evidence_identity for page in series.pages]
            + [series.series_evidence_identity]
        ),
    )


def _assert_no_unclaimed_page_packages(store_root: Path) -> None:
    attempts_root = store_root / "attempts"
    series_root = store_root / "series"
    if not attempts_root.exists():
        return
    referenced: set[str] = set()
    if series_root.exists():
        for path in series_root.iterdir():
            if not path.is_dir() or path.is_symlink():
                continue
            try:
                manifest = _strict_json_object(
                    (path / "series_manifest.json").read_bytes(), "series manifest"
                )
            except OSError as exc:
                raise ProspectiveDeliveryPriceError(
                    ProspectiveOutcomeState.OUTCOME_DURABILITY_FAILURE,
                    "an existing series package is incomplete; refusing a new acquisition",
                ) from exc
            pages = manifest.get("ordered_pages")
            if type(pages) is not list:
                raise ProspectiveDeliveryPriceError(
                    ProspectiveOutcomeState.OUTCOME_EVIDENCE_HASH_MISMATCH,
                    "an existing series has no valid ordered page list",
                )
            for entry in pages:
                if type(entry) is dict and type(entry.get("request_identity_sha256")) is str:
                    referenced.add(cast(str, entry["request_identity_sha256"]))
    for path in attempts_root.iterdir():
        if path.is_dir() and not path.name.startswith(".") and path.name not in referenced:
            raise ProspectiveDeliveryPriceError(
                ProspectiveOutcomeState.OUTCOME_DURABILITY_FAILURE,
                "an unclaimed page package exists without a terminal series manifest",
                evidence_identities=(path.name,),
            )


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


def _persist_page(
    store_root: Path,
    request: ProspectiveDeliveryPriceRequest,
    result: ProspectiveDeliveryTransportResult,
    *,
    retain_response: bool,
    retained_raw_bytes_before_page: int,
    durability_clock: Callable[[], datetime],
) -> _VerifiedAttempt:
    attempts_root = store_root / "attempts"
    durability_root = store_root / "durability"
    attempt_path = attempts_root / request.request_identity_sha256
    partial_path = attempts_root / f".{request.request_identity_sha256}.partial"
    if attempt_path.exists() or partial_path.exists():
        raise ProspectiveDeliveryPriceError(
            ProspectiveOutcomeState.OUTCOME_DURABILITY_FAILURE,
            "refusing to replace or resume an existing page package",
            evidence_identities=(request.request_identity_sha256,),
        )
    response_bytes = result.response_bytes
    response_sha = _sha256(response_bytes) if response_bytes is not None else None
    response_length = len(response_bytes) if response_bytes is not None else None
    if response_bytes is None:
        retention_reason = "NO_RESPONSE_BODY"
        retain_response = False
    elif response_length is not None and response_length > MAX_PROSPECTIVE_RESPONSE_BYTES:
        retention_reason = "PER_PAGE_RESPONSE_CAP"
        retain_response = False
    elif not retain_response:
        retention_reason = "SERIES_RAW_CAP"
    else:
        retention_reason = None
    receipt: dict[str, object] = {
        "schema_version": PROSPECTIVE_EVIDENCE_PACKAGE_VERSION,
        "attempt_evidence_identity": request.request_identity_sha256,
        "request_identity_sha256": request.request_identity_sha256,
        "canonical_request_sha256": request.canonical_request_sha256,
        "series_attempt_identity_sha256": request.series_attempt_identity_sha256,
        "offset": request.offset,
        "count": request.count,
        "response_sha256": response_sha,
        "response_bytes": response_length,
        "response_retained": retain_response,
        "retention_reason": retention_reason,
        "response_cap_bytes": MAX_PROSPECTIVE_RESPONSE_BYTES,
        "series_raw_cap_bytes": MAX_OUTCOME_SERIES_RAW_BYTES,
        "series_raw_bytes_before_page": retained_raw_bytes_before_page,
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
    if retain_response:
        assert response_bytes is not None
        package_files["response.bin"] = response_bytes
    package_manifest = {
        "schema_version": PROSPECTIVE_EVIDENCE_PACKAGE_VERSION,
        "attempt_evidence_identity": request.request_identity_sha256,
        "request_identity_sha256": request.request_identity_sha256,
        "canonical_request_sha256": request.canonical_request_sha256,
        "series_attempt_identity_sha256": request.series_attempt_identity_sha256,
        "files": {
            name: {"bytes": len(content), "sha256": _sha256(content)}
            for name, content in sorted(package_files.items())
        },
    }
    package_files["package_manifest.json"] = _canonical_json(package_manifest)
    _publish_attempt_package(attempts_root, attempt_path, partial_path, package_files)

    durable_available = _require_utc(durability_clock(), "durable_evidence_available_utc")
    if durable_available < result.retrieval_completed_utc:
        raise ProspectiveDeliveryPriceError(
            ProspectiveOutcomeState.OUTCOME_DURABILITY_FAILURE,
            "page durability timestamp precedes retrieval completion",
            evidence_identities=(request.request_identity_sha256,),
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
            "cannot persist append-only page durability evidence",
            evidence_identities=(request.request_identity_sha256,),
        ) from exc
    return _verify_attempt(store_root, request)


def _publish_series(
    store_root: Path,
    first_request: ProspectiveDeliveryPriceRequest,
    pages: list[_VerifiedAttempt],
    *,
    expected_records_total: int | None,
    completion_state: str,
    terminal_state: ProspectiveOutcomeState | None,
    durability_clock: Callable[[], datetime],
    pagination_range_complete: bool = False,
    pageset_consistency_checked: bool = False,
    source_snapshot_atomicity_established: bool = False,
) -> _VerifiedSeries:
    series_root = store_root / "series"
    durability_root = store_root / "series_durability"
    series_attempt_id = first_request.series_attempt_identity_sha256
    series_path = series_root / series_attempt_id
    partial_path = series_root / f".{series_attempt_id}.partial"
    if series_path.exists() or partial_path.exists():
        raise ProspectiveDeliveryPriceError(
            ProspectiveOutcomeState.OUTCOME_DURABILITY_FAILURE,
            "refusing to replace or resume an existing acquisition series",
            evidence_identities=tuple(page.attempt_evidence_identity for page in pages),
        )
    page_entries = [_series_page_entry(page) for page in pages]
    retained_bytes, observed_bytes = _response_byte_counts(pages)
    core: dict[str, object] = {
        "schema_version": PROSPECTIVE_SERIES_PACKAGE_VERSION,
        "series_attempt_identity_sha256": series_attempt_id,
        "target": first_request.request_identity["target"],
        "index_name": BTC_USDC_DELIVERY_SERIES,
        "page_size": PUBLIC_DELIVERY_PRICE_PAGE_COUNT,
        "records_total": expected_records_total,
        "ordered_pages": page_entries,
        "page_count": len(page_entries),
        "raw_response_bytes_retained": retained_bytes,
        "raw_response_bytes_observed": observed_bytes,
        "raw_response_series_cap_bytes": MAX_OUTCOME_SERIES_RAW_BYTES,
        "metadata_series_cap_bytes": MAX_OUTCOME_SERIES_METADATA_BYTES,
        "completion_state": completion_state,
        "terminal_state": terminal_state.value if terminal_state is not None else None,
        "pagination_range_complete": pagination_range_complete,
        "pageset_consistency_checked": pageset_consistency_checked,
        "source_snapshot_atomicity_established": source_snapshot_atomicity_established,
        "ordering_assumption": "NONE",
        "consistency_rule": (
            "STABLE_RECORDS_TOTAL_EXACT_OFFSET_CARDINALITY_COMPLETE_RANGE_"
            "UNIQUE_EVENT_DATES_NO_REPEATED_PAGE_RESPONSES"
        ),
        "authority_rule": (
            "ONE_COMPLETE_RESPONSE_COVERS_CURRENT_RESULT_SET_NO_CROSS_REQUEST_SNAPSHOT_CLAIM"
        ),
    }
    series_identity = _series_identity(core)
    manifest = {**core, "series_identity_sha256": series_identity}
    manifest_bytes = _canonical_json(manifest)
    page_metadata_bytes = _page_metadata_bytes(store_root, pages)
    durable_placeholder = {
        "schema_version": PROSPECTIVE_DURABILITY_AUTHORITY_VERSION,
        "series_attempt_identity_sha256": series_attempt_id,
        "series_identity_sha256": series_identity,
        "series_manifest_sha256": _sha256(manifest_bytes),
        "durable_evidence_available_utc": "2000-01-01T00:00:00.000000Z",
    }
    if (
        page_metadata_bytes + len(manifest_bytes) + len(_canonical_json(durable_placeholder))
        > MAX_OUTCOME_SERIES_METADATA_BYTES
    ):
        raise ProspectiveDeliveryPriceError(
            ProspectiveOutcomeState.OUTCOME_STORAGE_ENVELOPE_REQUIRES_REVIEW,
            "series page receipts and manifest exceed the frozen metadata allocation",
            evidence_identities=tuple(page.attempt_evidence_identity for page in pages),
        )
    if retained_bytes > MAX_OUTCOME_SERIES_RAW_BYTES:
        raise ProspectiveDeliveryPriceError(
            ProspectiveOutcomeState.OUTCOME_STORAGE_ENVELOPE_REQUIRES_REVIEW,
            "retained page responses exceed the frozen series-wide raw allocation",
            evidence_identities=tuple(page.attempt_evidence_identity for page in pages),
        )
    try:
        partial_path.mkdir()
        _atomic_create(partial_path / "series_manifest.json", manifest_bytes)
        _publish_directory(partial_path, series_path)
    except ProspectiveDeliveryPriceError:
        raise
    except (OSError, CaptureIntegrityError) as exc:
        raise ProspectiveDeliveryPriceError(
            ProspectiveOutcomeState.OUTCOME_DURABILITY_FAILURE,
            "atomic create-only series manifest publication failed",
            evidence_identities=tuple(page.attempt_evidence_identity for page in pages),
        ) from exc

    available = _require_utc(durability_clock(), "series_durable_evidence_available_utc")
    required_available = max(
        [page.durable_available_utc for page in pages]
        + [_parse_utc(cast(str, page.receipt["retrieval_completed_utc"])) for page in pages]
    )
    if available < required_available:
        raise ProspectiveDeliveryPriceError(
            ProspectiveOutcomeState.OUTCOME_DURABILITY_FAILURE,
            "series durability timestamp precedes one or more page evidence records",
            evidence_identities=tuple(page.attempt_evidence_identity for page in pages),
        )
    durability_record = {
        "schema_version": PROSPECTIVE_DURABILITY_AUTHORITY_VERSION,
        "series_attempt_identity_sha256": series_attempt_id,
        "series_identity_sha256": series_identity,
        "series_manifest_sha256": _sha256(manifest_bytes),
        "durable_evidence_available_utc": _format_utc(available),
    }
    try:
        _atomic_create(
            durability_root / f"{series_attempt_id}.json",
            _canonical_json(durability_record),
        )
    except (OSError, CaptureIntegrityError) as exc:
        raise ProspectiveDeliveryPriceError(
            ProspectiveOutcomeState.OUTCOME_DURABILITY_FAILURE,
            "cannot persist append-only series durability evidence",
            evidence_identities=tuple(page.attempt_evidence_identity for page in pages),
        ) from exc
    return _verify_series(store_root, series_attempt_id)


def _series_page_entry(attempt: _VerifiedAttempt) -> dict[str, object]:
    parameters = cast(list[list[object]], attempt.request["parameters"])
    response_total: int | None = None
    row_count: int | None = None
    if attempt.response_bytes is not None:
        try:
            response_total, rows = _parse_response_page(attempt.response_bytes)
            row_count = len(rows)
        except ProspectiveDeliveryPriceError:
            pass
    return {
        "offset": parameters[1][1],
        "count": parameters[2][1],
        "request_identity_sha256": attempt.request_sha256,
        "canonical_request_sha256": attempt.canonical_request_sha256,
        "response_sha256": attempt.response_sha256,
        "response_bytes": attempt.response_length,
        "response_retained": attempt.response_bytes is not None,
        "package_manifest_sha256": attempt.package_manifest_sha256,
        "receipt_sha256": attempt.receipt_sha256,
        "durability_receipt_sha256": attempt.durability_receipt_sha256,
        "retrieval_started_utc": attempt.receipt["retrieval_started_utc"],
        "retrieval_completed_utc": attempt.receipt["retrieval_completed_utc"],
        "durable_evidence_identity": attempt.attempt_evidence_identity,
        "durable_evidence_available_utc": _format_utc(attempt.durable_available_utc),
        "records_total_observed": response_total,
        "row_count": row_count,
    }


def _page_set_authority_flags(
    records_total: int | None,
    pages: list[_VerifiedAttempt],
    totals: list[int],
    row_counts: list[int],
    rows: list[tuple[date, Decimal]],
    target_date: date,
) -> tuple[bool, bool, bool, bool]:
    if records_total is None or type(records_total) is not int or records_total < 0:
        return False, False, False, False
    expected_pages = max(
        1,
        (records_total + PUBLIC_DELIVERY_PRICE_PAGE_COUNT - 1) // PUBLIC_DELIVERY_PRICE_PAGE_COUNT,
    )
    pagination_range_complete = (
        len(pages) == expected_pages
        and len(totals) == len(pages)
        and len(row_counts) == len(pages)
        and all(total == records_total for total in totals)
    )
    if pagination_range_complete:
        pagination_range_complete = (
            all(
                row_count
                == min(
                    PUBLIC_DELIVERY_PRICE_PAGE_COUNT,
                    max(records_total - index * PUBLIC_DELIVERY_PRICE_PAGE_COUNT, 0),
                )
                for index, row_count in enumerate(row_counts)
            )
            and sum(row_counts) == records_total
        )
    date_counts: dict[date, int] = {}
    for event_date, _ in rows:
        date_counts[event_date] = date_counts.get(event_date, 0) + 1
    duplicate_target = date_counts.get(target_date, 0) > 1
    duplicate_any = any(count > 1 for count in date_counts.values())
    repeated_response = len({page.response_sha256 for page in pages}) != len(pages)
    pageset_consistency_checked = (
        pagination_range_complete and not duplicate_any and not repeated_response
    )
    source_snapshot_atomicity_established = pagination_range_complete and len(pages) == 1
    return (
        pagination_range_complete,
        pageset_consistency_checked,
        source_snapshot_atomicity_established,
        duplicate_target,
    )


def _complete_pageset_terminal_state(
    first_request: ProspectiveDeliveryPriceRequest,
    pages: list[_VerifiedAttempt],
    parsed_pages: list[tuple[int, tuple[tuple[date, Decimal], ...]]],
    records_total: int,
) -> ProspectiveOutcomeState | None:
    target = cast(dict[str, object], first_request.request_identity["target"])
    target_date = date.fromisoformat(cast(str, target["event_date"]))
    rows = [row for _, page_rows in parsed_pages for row in page_rows]
    target_matches = [row for row in rows if row[0] == target_date]
    if len(target_matches) > 1:
        return ProspectiveOutcomeState.OUTCOME_EVENT_DATE_AMBIGUOUS
    date_counts: dict[date, int] = {}
    for event_date, _ in rows:
        date_counts[event_date] = date_counts.get(event_date, 0) + 1
    if any(count > 1 for count in date_counts.values()):
        return ProspectiveOutcomeState.OUTCOME_PAGESET_INCONSISTENT
    response_hashes = [page.response_sha256 for page in pages]
    if len(set(response_hashes)) != len(response_hashes):
        return ProspectiveOutcomeState.OUTCOME_PAGESET_INCONSISTENT
    if (
        len(rows) != records_total
        or sum(len(page_rows) for _, page_rows in parsed_pages) != records_total
    ):
        return ProspectiveOutcomeState.OUTCOME_PAGESET_INCONSISTENT
    return None


def _page_metadata_bytes(store_root: Path, pages: list[_VerifiedAttempt]) -> int:
    total = 0
    for page in pages:
        page_path = store_root / "attempts" / page.attempt_evidence_identity
        for name in ("request_identity.json", "attempt_receipt.json", "package_manifest.json"):
            total += (page_path / name).stat().st_size
        total += (
            (store_root / "durability" / f"{page.attempt_evidence_identity}.json").stat().st_size
        )
    return total


def _response_byte_counts(pages: list[_VerifiedAttempt]) -> tuple[int, int]:
    retained = 0
    observed = 0
    for page in pages:
        if page.response_length is None:
            continue
        observed += page.response_length
        if page.response_bytes is not None:
            retained += page.response_length
    return retained, observed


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
        or manifest.get("schema_version") != PROSPECTIVE_EVIDENCE_PACKAGE_VERSION
        or manifest.get("series_attempt_identity_sha256")
        != request.get("series_attempt_identity_sha256")
        or receipt.get("schema_version") != PROSPECTIVE_EVIDENCE_PACKAGE_VERSION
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
    _validate_stored_request_identity(request)
    response_sha = receipt.get("response_sha256")
    response_length = receipt.get("response_bytes")
    retained = receipt.get("response_retained")
    request_parameters = cast(list[list[object]], request.get("parameters"))
    if (
        receipt.get("series_attempt_identity_sha256")
        != request.get("series_attempt_identity_sha256")
        or receipt.get("offset") != request_parameters[1][1]
        or receipt.get("count") != request_parameters[2][1]
        or receipt.get("response_cap_bytes") != MAX_PROSPECTIVE_RESPONSE_BYTES
        or receipt.get("series_raw_cap_bytes") != MAX_OUTCOME_SERIES_RAW_BYTES
    ):
        raise ProspectiveDeliveryPriceError(
            ProspectiveOutcomeState.OUTCOME_EVIDENCE_HASH_MISMATCH,
            "page receipt does not bind the frozen offset, count, or storage caps",
        )
    if (
        (response_length is None) != (response_sha is None)
        or (response_length is not None and type(response_length) is not int)
        or (response_sha is not None and type(response_sha) is not str)
        or type(receipt.get("series_raw_bytes_before_page")) is not int
        or cast(int, receipt["series_raw_bytes_before_page"]) < 0
        or cast(int, receipt["series_raw_bytes_before_page"]) > MAX_OUTCOME_SERIES_RAW_BYTES
        or (retained is True and receipt.get("retention_reason") is not None)
        or (
            retained is False
            and receipt.get("retention_reason")
            not in {"NO_RESPONSE_BODY", "PER_PAGE_RESPONSE_CAP", "SERIES_RAW_CAP"}
        )
    ):
        raise ProspectiveDeliveryPriceError(
            ProspectiveOutcomeState.OUTCOME_EVIDENCE_HASH_MISMATCH,
            "page response metadata or retention accounting is invalid",
        )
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
            or cast(int, receipt["series_raw_bytes_before_page"]) + len(response_bytes)
            > MAX_OUTCOME_SERIES_RAW_BYTES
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
    if response_sha is not None and _SHA256_RE.fullmatch(response_sha) is None:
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
        response_sha256=response_sha,
        response_length=response_length,
        receipt=receipt,
        receipt_sha256=_sha256(receipt_bytes),
        package_manifest_sha256=manifest_hash,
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
        "series_attempt_identity_sha256",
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
    parameters = identity.get("parameters")
    if (
        type(parameters) is not list
        or len(parameters) != 3
        or parameters[0] != ["index_name", BTC_USDC_DELIVERY_SERIES]
        or type(parameters[1]) is not list
        or len(parameters[1]) != 2
        or parameters[1][0] != "offset"
        or type(parameters[1][1]) is not int
        or parameters[1][1] < 0
        or parameters[1][1] % PUBLIC_DELIVERY_PRICE_PAGE_COUNT != 0
        or parameters[2] != ["count", PUBLIC_DELIVERY_PRICE_PAGE_COUNT]
    ):
        raise ProspectiveDeliveryPriceError(
            ProspectiveOutcomeState.OUTCOME_INDEX_MISMATCH,
            "stored public request does not use a valid maximum-size btc_usdc page",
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
        or authority_value.get("profile_id")
        not in {S2_CAPTURE_PROFILE_ID, PROSPECTIVE_PAIR_CAPTURE_PROFILE_ID}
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
        created = _parse_utc(cast(str, identity["request_created_utc"]))
    except (TypeError, ValueError) as exc:
        raise ProspectiveDeliveryPriceError(
            ProspectiveOutcomeState.OUTCOME_EVIDENCE_HASH_MISMATCH,
            "stored request-created timestamp is invalid",
        ) from exc
    expected_series_identity = _series_attempt_identity(
        _logical_request_from_identity(identity),
        attempt_id=cast(str, identity["attempt_id"]),
        request_created_utc=created,
    )
    if identity.get("series_attempt_identity_sha256") != expected_series_identity:
        raise ProspectiveDeliveryPriceError(
            ProspectiveOutcomeState.OUTCOME_EVIDENCE_HASH_MISMATCH,
            "page request does not bind its acquisition-series identity",
        )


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
        if (
            retained.request.get("attempt_id") == requested_id
            and retained.request.get("series_attempt_identity_sha256")
            != request.series_attempt_identity_sha256
        ):
            raise ProspectiveDeliveryPriceError(
                ProspectiveOutcomeState.OUTCOME_PROTOCOL_ERROR,
                "attempt_id was already bound to a different immutable acquisition series",
                evidence_identities=(retained.attempt_evidence_identity,),
            )


def _process_verified_series(
    repository_root: Path,
    store_root: Path,
    series: _VerifiedSeries,
) -> OutcomeIngestionResult:
    _raise_if_series_terminal(series)
    target_page = series.pages[0]
    target = cast(dict[str, object], target_page.request["target"])
    expiry_ms = cast(int, target["expiration_timestamp_ms"])
    expiry = btc_usdc_daily_expiry_utc(expiry_ms)
    target_date = expiry.date()
    matches = [(row_date, price) for row_date, price in series.rows if row_date == target_date]
    page_ids = tuple(page.attempt_evidence_identity for page in series.pages)
    source_ids = tuple(sorted({series.series_evidence_identity, *page_ids}))
    if not matches:
        normalized = _normalized_record(
            series,
            state=ProspectiveOutcomeState.OUTCOME_NOT_YET_AVAILABLE,
            event_date=target_date,
            delivery_price=None,
            outcome_identity=None,
        )
        _persist_normalized(store_root, series.series_evidence_identity, normalized)
        prior = _collect_valid_outcomes(repository_root, store_root, target_date, expiry_ms)
        prior = tuple(
            item
            for item in prior
            if item.series.series_evidence_identity != series.series_evidence_identity
        )
        _raise_if_conflicted(target_date, prior)
        if prior:
            representative = min(
                prior,
                key=lambda item: (
                    _series_availability(item.series),
                    item.series.series_evidence_identity,
                ),
            )
            outcome = _mint_prospective_outcome(
                repository_root,
                representative,
                source_evidence_identities=_source_identities(prior),
            )
            return OutcomeIngestionResult(
                state=ProspectiveOutcomeState.OUTCOME_AVAILABLE,
                attempt_evidence_identity=target_page.attempt_evidence_identity,
                outcome=outcome,
                source_evidence_identities=_source_identities(prior),
                series_evidence_identity=series.series_evidence_identity,
                page_evidence_identities=page_ids,
            )
        return OutcomeIngestionResult(
            state=ProspectiveOutcomeState.OUTCOME_NOT_YET_AVAILABLE,
            attempt_evidence_identity=target_page.attempt_evidence_identity,
            outcome=None,
            source_evidence_identities=source_ids,
            series_evidence_identity=series.series_evidence_identity,
            page_evidence_identities=page_ids,
        )
    if len(matches) != 1:
        raise ProspectiveDeliveryPriceError(
            ProspectiveOutcomeState.OUTCOME_EVENT_DATE_AMBIGUOUS,
            "response contains duplicate rows for exact target event date "
            f"{target_date.isoformat()}",
            evidence_identities=source_ids,
        )
    delivery_price = matches[0][1]
    target_page = next(
        page
        for page in series.pages
        if any(
            event_date == target_date
            for event_date, _ in _parse_response_page(cast(bytes, page.response_bytes))[1]
        )
    )
    outcome_identity = _prospective_outcome_identity(
        target_page.request,
        expiry_ms,
        target_date,
        delivery_price,
    )
    normalized = _normalized_record(
        series,
        state=ProspectiveOutcomeState.OUTCOME_AVAILABLE,
        event_date=target_date,
        delivery_price=delivery_price,
        outcome_identity=outcome_identity,
    )
    _persist_normalized(store_root, series.series_evidence_identity, normalized)
    prior = _collect_valid_outcomes(repository_root, store_root, target_date, expiry_ms)
    prior = tuple(
        item
        for item in prior
        if item.series.series_evidence_identity != series.series_evidence_identity
    )
    current = _NormalizedAttempt(
        attempt=target_page,
        series=series,
        event_date=target_date,
        delivery_price=delivery_price,
        state=ProspectiveOutcomeState.OUTCOME_AVAILABLE,
    )
    _raise_if_conflicted(target_date, prior + (current,))
    if any(
        item.attempt.request.get("authority") != target_page.request.get("authority")
        for item in prior
    ):
        raise ProspectiveDeliveryPriceError(
            ProspectiveOutcomeState.OUTCOME_PROTOCOL_ERROR,
            "same expiry evidence uses different source-authority versions",
            evidence_identities=tuple(
                sorted(
                    {item.attempt.attempt_evidence_identity for item in prior}
                    | {
                        target_page.attempt_evidence_identity,
                        series.series_evidence_identity,
                    }
                )
            ),
        )
    same_value = tuple(item for item in prior if item.delivery_price == delivery_price)
    retained = same_value + (current,)
    representative = min(
        retained,
        key=lambda item: (
            _series_availability(item.series),
            item.series.series_evidence_identity,
        ),
    )
    outcome = _mint_prospective_outcome(
        repository_root,
        representative,
        source_evidence_identities=_source_identities(retained),
    )
    require_official_delivery_price_outcome(outcome)
    return OutcomeIngestionResult(
        state=ProspectiveOutcomeState.OUTCOME_AVAILABLE,
        attempt_evidence_identity=target_page.attempt_evidence_identity,
        outcome=outcome,
        source_evidence_identities=_source_identities(retained),
        series_evidence_identity=series.series_evidence_identity,
        page_evidence_identities=page_ids,
    )


def _collect_valid_outcomes(
    repository_root: Path,
    store_root: Path,
    target_date: date,
    expiration_timestamp_ms: int,
) -> tuple[_NormalizedAttempt, ...]:
    series_root = store_root / "series"
    found: list[_NormalizedAttempt] = []
    if not series_root.exists():
        return ()
    for path in sorted(series_root.iterdir()):
        if path.name.startswith("."):
            raise ProspectiveDeliveryPriceError(
                ProspectiveOutcomeState.OUTCOME_DURABILITY_FAILURE,
                "an incomplete acquisition series exists in the evidence store",
            )
        if not path.is_dir() or path.is_symlink():
            continue
        series = _verify_series(store_root, path.name)
        if series.terminal_state is not None or not series.source_snapshot_atomicity_established:
            continue
        if series.series_manifest.get("completion_state") != "COMPLETE":
            raise ProspectiveDeliveryPriceError(
                ProspectiveOutcomeState.OUTCOME_PAGESET_INCONSISTENT,
                "retained series lacks complete source-set authority",
                evidence_identities=(series.series_evidence_identity,),
            )
        target = cast(dict[str, object], series.pages[0].request.get("target"))
        if target.get("expiration_timestamp_ms") != expiration_timestamp_ms:
            continue
        if target.get("index_name") != BTC_USDC_DELIVERY_SERIES:
            raise ProspectiveDeliveryPriceError(
                ProspectiveOutcomeState.OUTCOME_INDEX_MISMATCH,
                "retained series for this expiry does not bind btc_usdc",
                evidence_identities=(series.series_evidence_identity,),
            )
        matching = [(event, price) for event, price in series.rows if event == target_date]
        if len(matching) != 1:
            continue
        attempt = next(
            page
            for page in series.pages
            if any(
                event == target_date
                for event, _ in _parse_response_page(cast(bytes, page.response_bytes))[1]
            )
        )
        found.append(
            _NormalizedAttempt(
                attempt=attempt,
                series=series,
                event_date=target_date,
                delivery_price=matching[0][1],
                state=ProspectiveOutcomeState.OUTCOME_AVAILABLE,
            )
        )
    return tuple(found)


def _series_availability(series: _VerifiedSeries) -> datetime:
    page_evidence_times = [page.durable_available_utc for page in series.pages] + [
        _parse_utc(cast(str, page.receipt["retrieval_completed_utc"])) for page in series.pages
    ]
    return max([series.durable_available_utc, *page_evidence_times])


def _source_identities(attempts: tuple[_NormalizedAttempt, ...]) -> tuple[str, ...]:
    identities: set[str] = set()
    for item in attempts:
        identities.add(item.series.series_evidence_identity)
        identities.update(page.attempt_evidence_identity for page in item.series.pages)
    return tuple(sorted(identities))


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
            tuple(sorted({item.series.series_evidence_identity for item in attempts})),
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
    completed = max(
        _parse_utc(cast(str, page.receipt["retrieval_completed_utc"]))
        for page in normalized.series.pages
    )
    available = _series_availability(normalized.series)
    if available < completed:
        raise ProspectiveDeliveryPriceError(
            ProspectiveOutcomeState.OUTCOME_DURABILITY_FAILURE,
            "outcome availability precedes complete-series retrieval completion",
            evidence_identities=(normalized.series.series_evidence_identity,),
        )
    if available < normalized.series.durable_available_utc:
        raise ProspectiveDeliveryPriceError(
            ProspectiveOutcomeState.OUTCOME_DURABILITY_FAILURE,
            "outcome availability precedes the durable series record",
            evidence_identities=(normalized.series.series_evidence_identity,),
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
        "receipt_sha256": normalized.series.durability_receipt_sha256,
        "authority_decision_sha256": attempt.request["authority_decision_sha256"],
        "retrieval_completed_utc": completed,
        "durable_evidence_commit": None,
        "durable_evidence_identity": normalized.series.series_evidence_identity,
        "durable_evidence_available_utc": normalized.series.durable_available_utc,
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
    series: _VerifiedSeries,
    *,
    state: ProspectiveOutcomeState,
    event_date: date,
    delivery_price: Decimal | None,
    outcome_identity: str | None,
) -> bytes:
    attempt = series.pages[0]
    target = cast(dict[str, object], attempt.request["target"])
    return _canonical_json(
        {
            "schema_version": PROSPECTIVE_DELIVERY_OUTCOME_VERSION,
            "series_evidence_identity": series.series_evidence_identity,
            "series_manifest_sha256": series.series_manifest_sha256,
            "page_evidence_identities": [page.attempt_evidence_identity for page in series.pages],
            "records_total": series.records_total,
            "attempt_evidence_identity": attempt.attempt_evidence_identity,
            "request_identity_sha256": attempt.request_sha256,
            "canonical_request_sha256": attempt.canonical_request_sha256,
            "response_sha256s": [page.response_sha256 for page in series.pages],
            "durability_receipt_sha256s": [page.durability_receipt_sha256 for page in series.pages],
            "state": state.value,
            "complete_observed_api_result_set": True,
            "absence_semantics": (
                "NOT_PRESENT_IN_THIS_COMPLETE_OBSERVED_API_RESULT_SET_AT_ACQUISITION_TIME"
                if state is ProspectiveOutcomeState.OUTCOME_NOT_YET_AVAILABLE
                else None
            ),
            "index_name": BTC_USDC_DELIVERY_SERIES,
            "expiration_timestamp_ms": target["expiration_timestamp_ms"],
            "event_date": event_date.isoformat(),
            "delivery_price": (
                _canonical_decimal(delivery_price) if delivery_price is not None else None
            ),
            "price_unit": "USDC_PER_BTC",
            "outcome_identity": outcome_identity,
            "availability_time_utc": _format_utc(_series_availability(series)),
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


def _parse_response_page(
    response_bytes: bytes,
) -> tuple[int, tuple[tuple[date, Decimal], ...]]:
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
            "public response row count is inconsistent with its total or maximum page size",
        )
    rows: list[tuple[date, Decimal]] = []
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
    return result["records_total"], tuple(rows)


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
    result.pop("series_attempt_identity_sha256", None)
    return result


def _series_attempt_identity(
    logical_request: dict[str, object],
    *,
    attempt_id: str,
    request_created_utc: datetime,
) -> str:
    return _sha256(
        _canonical_json(
            {
                "source": logical_request["source"],
                "index_name": BTC_USDC_DELIVERY_SERIES,
                "page_size": PUBLIC_DELIVERY_PRICE_PAGE_COUNT,
                "target": logical_request["target"],
                "authority": logical_request["authority"],
                "authority_decision_sha256": logical_request["authority_decision_sha256"],
                "attempt_id": attempt_id,
                "request_created_utc": _format_utc(request_created_utc),
            }
        )
    )


def _series_identity(manifest_core: dict[str, object]) -> str:
    return _sha256(_canonical_json(manifest_core))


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
