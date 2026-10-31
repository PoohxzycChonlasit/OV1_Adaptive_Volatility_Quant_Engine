"""Hash-bound Deribit delivery-price outcomes for BTC linear USDC expiry research."""

from __future__ import annotations

import hashlib
import json
import subprocess
from dataclasses import dataclass, fields
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path, PurePosixPath
from threading import RLock
from typing import Any, cast
from weakref import WeakKeyDictionary

import yaml  # type: ignore[import-untyped]

OFFICIAL_DELIVERY_OUTCOME_VERSION = "ov1.deribit.official_delivery_price_outcome.v1"
BTC_USDC_DAILY_EXPIRY_FAMILY = "BTC_USDC_DAILY_EXPIRY"
BTC_USDC_DELIVERY_SERIES = "btc_usdc"
DELIVERY_PRICE_ENDPOINT = "https://www.deribit.com/api/v2/public/get_delivery_prices"
DELIVERY_EVIDENCE_DIRECTORY = PurePosixPath(
    "evidence/OV1-000B/delivery_price_public_probe/20261006T145351Z"
)


class DeliveryPriceEvidenceError(ValueError):
    """The stored public response cannot support an authoritative outcome."""


class DeliveryPriceEvidenceConflict(DeliveryPriceEvidenceError):
    """Two hash-bound response versions disagree for one index and event date."""


@dataclass(frozen=True, slots=True, init=False, eq=False, weakref_slot=True)
class OfficialDeliveryPriceOutcome:
    """One official venue outcome whose provenance was verified from source evidence."""

    venue: str
    product_family: str
    expiry_family: str
    index_name: str
    expiration_timestamp_ms: int
    expiry_utc: datetime
    event_date: date
    event_date_match_policy: str
    delivery_price: Decimal
    price_unit: str
    payout_currency: str
    endpoint: str
    request_identity: str
    request_identity_sha256: str | None
    canonical_request_sha256: str | None
    response_sha256: str
    receipt_sha256: str
    authority_decision_sha256: str
    retrieval_completed_utc: datetime
    durable_evidence_commit: str | None
    durable_evidence_identity: str
    durable_evidence_available_utc: datetime
    availability_time_utc: datetime
    truth_pack_version: str
    truth_pack_sha256: str
    product_mapping_fact_id: str
    product_mapping_observation_sha256s: tuple[str, ...]
    source_evidence_version: str
    source_evidence_identities: tuple[str, ...]
    scheduled_opportunity_id: str | None
    market_session_identity: str | None
    market_session_manifest_sha256: str | None
    outcome_identity: str

    def __init__(self, *_args: object, **_kwargs: object) -> None:
        raise TypeError("official delivery outcomes are minted from verified source evidence")


_outcome_lock = RLock()
_issued_outcomes: WeakKeyDictionary[OfficialDeliveryPriceOutcome, tuple[object, ...]] = (
    WeakKeyDictionary()
)
_conflicted_outcome_identities: set[str] = set()


def _outcome_snapshot(value: OfficialDeliveryPriceOutcome) -> tuple[object, ...]:
    return tuple(object.__getattribute__(value, item.name) for item in fields(value))


def require_official_delivery_price_outcome(
    value: object,
) -> OfficialDeliveryPriceOutcome:
    if type(value) is not OfficialDeliveryPriceOutcome:
        raise TypeError("consumer requires an exact official delivery-price outcome")
    outcome = value
    with _outcome_lock:
        issued = _issued_outcomes.get(outcome)
    if issued is None or _outcome_snapshot(outcome) != issued:
        raise TypeError("delivery outcome lacks intact source-evidence mint authority")
    _require_outcome_identity_not_conflicted(outcome.outcome_identity)
    return outcome


def _mark_conflicted_official_delivery_outcomes(identities: tuple[str, ...]) -> None:
    """Revoke process-local consumer authority for values in a retained conflict set."""
    with _outcome_lock:
        _conflicted_outcome_identities.update(identities)


def _require_outcome_identity_not_conflicted(identity: str) -> None:
    with _outcome_lock:
        conflicted = identity in _conflicted_outcome_identities
    if conflicted:
        raise DeliveryPriceEvidenceConflict(
            "official delivery outcome identity is blocked by retained conflicting evidence"
        )


def btc_usdc_daily_expiry_utc(expiration_timestamp_ms: int) -> datetime:
    """Validate the repository's BTC-USDC daily expiry family and return exact UTC time."""
    if type(expiration_timestamp_ms) is not int or expiration_timestamp_ms <= 0:
        raise DeliveryPriceEvidenceError("expiry timestamp must be positive integer milliseconds")
    try:
        value = datetime(1970, 1, 1, tzinfo=UTC) + timedelta(milliseconds=expiration_timestamp_ms)
    except OverflowError as exc:
        raise DeliveryPriceEvidenceError("expiry timestamp is outside the supported range") from exc
    if value.timetz() != time(8, 0, tzinfo=UTC):
        raise DeliveryPriceEvidenceError(
            "unsupported BTC-USDC expiry family: daily expiry must be exactly 08:00:00 UTC"
        )
    if value.microsecond != 0:
        raise DeliveryPriceEvidenceError("daily expiry timestamp must have whole-second precision")
    return value


def load_official_delivery_price_outcome(
    repository_root: Path,
    *,
    expiration_timestamp_ms: int,
    index_name: str = BTC_USDC_DELIVERY_SERIES,
) -> OfficialDeliveryPriceOutcome:
    """Load one exact-date outcome from the committed, linked official probe evidence."""
    if index_name != BTC_USDC_DELIVERY_SERIES:
        raise DeliveryPriceEvidenceError(
            "BTC linear USDC outcomes require exact index_name=btc_usdc"
        )
    expiry_utc = btc_usdc_daily_expiry_utc(expiration_timestamp_ms)
    root = repository_root.resolve(strict=True)
    evidence_dir = root.joinpath(*DELIVERY_EVIDENCE_DIRECTORY.parts)
    evidence = _load_and_validate_evidence(root, evidence_dir)
    target_date = expiry_utc.date()
    delivery_price = _match_delivery_event_date(evidence.rows, target_date)
    identity_material = "\n".join(
        (
            OFFICIAL_DELIVERY_OUTCOME_VERSION,
            evidence.response_sha256,
            evidence.receipt_sha256,
            evidence.authority_decision_sha256,
            evidence.durable_commit,
            evidence.truth_pack_sha256,
            BTC_USDC_DELIVERY_SERIES,
            target_date.isoformat(),
            str(expiration_timestamp_ms),
            str(delivery_price),
        )
    ).encode("utf-8")
    outcome_identity = hashlib.sha256(identity_material).hexdigest()
    values: dict[str, object] = {
        "venue": "DERIBIT",
        "product_family": "BTC_LINEAR_USDC_OPTIONS",
        "expiry_family": BTC_USDC_DAILY_EXPIRY_FAMILY,
        "index_name": BTC_USDC_DELIVERY_SERIES,
        "expiration_timestamp_ms": expiration_timestamp_ms,
        "expiry_utc": expiry_utc,
        "event_date": target_date,
        "event_date_match_policy": "PRODUCT_EXPIRY_BOUND_EVENT_DATE_MATCH",
        "delivery_price": delivery_price,
        "price_unit": "USDC_PER_BTC",
        "payout_currency": "USDC",
        "endpoint": DELIVERY_PRICE_ENDPOINT,
        "request_identity": evidence.request_identity,
        "response_sha256": evidence.response_sha256,
        "receipt_sha256": evidence.receipt_sha256,
        "authority_decision_sha256": evidence.authority_decision_sha256,
        "retrieval_completed_utc": evidence.retrieval_completed_utc,
        "durable_evidence_commit": evidence.durable_commit,
        "durable_evidence_available_utc": evidence.durable_commit_utc,
        "availability_time_utc": max(evidence.retrieval_completed_utc, evidence.durable_commit_utc),
        "truth_pack_version": evidence.truth_pack_version,
        "truth_pack_sha256": evidence.truth_pack_sha256,
        "product_mapping_fact_id": "settlement.btc_usdc_delivery_index_mapping",
        "product_mapping_observation_sha256s": evidence.product_mapping_observation_sha256s,
        "source_evidence_version": OFFICIAL_DELIVERY_OUTCOME_VERSION,
        "outcome_identity": outcome_identity,
    }
    values.update(
        {
            "request_identity_sha256": None,
            "canonical_request_sha256": None,
            "durable_evidence_identity": (
                f"git-commit:{evidence.durable_commit}:{evidence.response_sha256}"
            ),
            "source_evidence_identities": (
                hashlib.sha256(
                    "\n".join(
                        (
                            evidence.response_sha256,
                            evidence.receipt_sha256,
                            evidence.authority_decision_sha256,
                        )
                    ).encode("utf-8")
                ).hexdigest(),
            ),
            "scheduled_opportunity_id": None,
            "market_session_identity": None,
            "market_session_manifest_sha256": None,
        }
    )
    return _issue_official_delivery_price_outcome(values)


def _issue_official_delivery_price_outcome(
    values: dict[str, object],
) -> OfficialDeliveryPriceOutcome:
    """Mint the protected consumer type after a source-specific validator succeeds."""
    outcome = object.__new__(OfficialDeliveryPriceOutcome)
    for field in fields(OfficialDeliveryPriceOutcome):
        object.__setattr__(outcome, field.name, values[field.name])
    with _outcome_lock:
        _issued_outcomes[outcome] = _outcome_snapshot(outcome)
    return outcome


def ensure_no_official_delivery_price_conflicts(
    outcomes: tuple[OfficialDeliveryPriceOutcome, ...],
) -> None:
    """Reject retained response versions that disagree for one series and event date."""
    seen: dict[tuple[str, date], OfficialDeliveryPriceOutcome] = {}
    for candidate in outcomes:
        outcome = require_official_delivery_price_outcome(candidate)
        key = (outcome.index_name, outcome.event_date)
        prior = seen.get(key)
        if prior is not None and prior.delivery_price != outcome.delivery_price:
            raise_delivery_value_conflict(
                index_name=outcome.index_name,
                event_date=outcome.event_date,
                prior_price=prior.delivery_price,
                later_price=outcome.delivery_price,
                prior_identity=prior.outcome_identity,
                later_identity=outcome.outcome_identity,
            )
        seen[key] = outcome


def raise_delivery_value_conflict(
    *,
    index_name: str,
    event_date: date,
    prior_price: Decimal,
    later_price: Decimal,
    prior_identity: str = "prior-response",
    later_identity: str = "later-response",
) -> None:
    """Shared conflict rule for two retained, hash-bound response versions."""
    if prior_price != later_price:
        raise DeliveryPriceEvidenceConflict(
            "hash-bound official response versions disagree for "
            f"{index_name} {event_date.isoformat()}: {prior_identity} vs {later_identity}"
        )


def _match_delivery_event_date(
    rows: tuple[tuple[date, Decimal], ...], target_date: date
) -> Decimal:
    matching = [row for row in rows if row[0] == target_date]
    if not matching:
        raise DeliveryPriceEvidenceError(
            f"no btc_usdc delivery-price row for exact UTC expiry date {target_date.isoformat()}"
        )
    if len(matching) != 1:
        raise DeliveryPriceEvidenceError(
            f"duplicate btc_usdc delivery-price rows for {target_date.isoformat()}"
        )
    return matching[0][1]


@dataclass(frozen=True, slots=True)
class _ValidatedEvidence:
    rows: tuple[tuple[date, Decimal], ...]
    response_sha256: str
    receipt_sha256: str
    authority_decision_sha256: str
    retrieval_completed_utc: datetime
    durable_commit: str
    durable_commit_utc: datetime
    request_identity: str
    truth_pack_version: str
    truth_pack_sha256: str
    product_mapping_observation_sha256s: tuple[str, ...]


def _load_and_validate_evidence(repository_root: Path, evidence_dir: Path) -> _ValidatedEvidence:
    authority_path = evidence_dir / "delivery_price_authority_decision.json"
    successful_receipt_path = evidence_dir / "query_parameter_probe_receipt.json"
    prior_receipt_path = evidence_dir / "probe_receipt.json"
    summary_path = evidence_dir / "combined_probe_summary.json"
    response_path = evidence_dir / "btc_usdc.query.offset0.count5.response.bin"
    authority_bytes = _read_bytes(authority_path, repository_root)
    successful_receipt_bytes = _read_bytes(successful_receipt_path, repository_root)
    prior_receipt_bytes = _read_bytes(prior_receipt_path, repository_root)
    summary_bytes = _read_bytes(summary_path, repository_root)
    response_bytes = _read_bytes(response_path, repository_root)
    authority = _read_json(authority_bytes, "authority decision")
    receipt = _read_json(successful_receipt_bytes, "query-parameter receipt")
    _read_json(prior_receipt_bytes, "initial probe receipt")
    summary = _read_json(summary_bytes, "combined probe summary")
    response_hash = _sha256(response_bytes)
    receipt_hash = _sha256(successful_receipt_bytes)
    authority_hash = _sha256(authority_bytes)

    if (
        authority.get("receipt_type") != "official_delivery_price_outcome_authority_decision"
        or authority.get("receipt_version") != 1
        or authority.get("decision") != "OFFICIAL_DELIVERY_PRICE_IS_AUTHORITATIVE_OUTCOME"
    ):
        raise DeliveryPriceEvidenceError("authority decision receipt identity is invalid")
    if (
        authority.get("explicit_nonactions", {}).get("physical_outcome_or_payoff_implementation")
        is not False
    ):
        raise DeliveryPriceEvidenceError(
            "authority receipt scope does not match its captured state"
        )
    if receipt.get("probe_type") != "bounded_public_historical_delivery_price_probe":
        raise DeliveryPriceEvidenceError("successful response is not from the bounded public probe")
    if receipt.get("prior_error_receipt_sha256") != _sha256(prior_receipt_bytes):
        raise DeliveryPriceEvidenceError("query-parameter receipt does not bind its prior receipt")
    if summary.get("attempts", [])[1].get("sha256") != receipt_hash:
        raise DeliveryPriceEvidenceError(
            "combined summary does not bind the query-parameter receipt"
        )
    if summary["attempts"][1].get("receipt") != "query_parameter_probe_receipt.json":
        raise DeliveryPriceEvidenceError("combined summary receipt linkage is invalid")

    success_records = [
        item
        for item in receipt.get("records", [])
        if item.get("request", {}).get("index_name") == BTC_USDC_DELIVERY_SERIES
    ]
    authority_records = [
        item
        for item in authority.get("probe", {}).get("successful_responses", [])
        if item.get("index_name") == BTC_USDC_DELIVERY_SERIES
    ]
    if len(success_records) != 1 or len(authority_records) != 1:
        raise DeliveryPriceEvidenceError("exactly one successful btc_usdc response is required")
    request = success_records[0]
    authority_response = authority_records[0]
    request_meta = request.get("request", {})
    if (
        request.get("http_status") != 200
        or request.get("api_error") is not None
        or request.get("json_parse_error") is not None
        or request_meta.get("authentication") != "none"
        or request_meta.get("http_method") != "GET"
        or request_meta.get("endpoint") != DELIVERY_PRICE_ENDPOINT
        or request_meta.get("index_name") != BTC_USDC_DELIVERY_SERIES
        or request_meta.get("offset") != 0
        or request_meta.get("count") != 5
        or request.get("response_artifact") != response_path.name
        or request.get("response_sha256") != response_hash
        or authority_response.get("response_artifact")
        != str(DELIVERY_EVIDENCE_DIRECTORY / response_path.name)
        or authority_response.get("response_sha256") != response_hash
        or authority_response.get("http_status") != 200
        or authority_response.get("url")
        != f"{DELIVERY_PRICE_ENDPOINT}?index_name=btc_usdc&offset=0&count=5"
    ):
        raise DeliveryPriceEvidenceError("response, request, or authority hash linkage is invalid")
    if request.get("response_bytes") != len(response_bytes):
        raise DeliveryPriceEvidenceError("response byte count does not match the retained body")
    retrieval_completed = _parse_utc(request.get("retrieval_completed_at_utc"))
    if retrieval_completed != _parse_utc(authority_response.get("retrieval_completed_at_utc")):
        raise DeliveryPriceEvidenceError("receipt retrieval times disagree")

    body = _read_json(response_bytes, "delivery-price response body")
    if body.get("testnet") is not False or body.get("jsonrpc") != "2.0":
        raise DeliveryPriceEvidenceError("response is not a production JSON-RPC result")
    result = body.get("result")
    if type(result) is not dict or type(result.get("data")) is not list:
        raise DeliveryPriceEvidenceError("response does not contain result.data rows")
    if result.get("records_total") != request.get("records_total"):
        raise DeliveryPriceEvidenceError("response total record count disagrees with its receipt")
    raw_rows = result["data"]
    receipt_rows = request.get("data")
    authority_rows = authority_response.get("rows")
    if type(receipt_rows) is not list or type(authority_rows) is not list:
        raise DeliveryPriceEvidenceError("linked receipts do not contain response rows")
    rows: list[tuple[date, Decimal]] = []
    for item in raw_rows:
        if type(item) is not dict or set(item) != {"date", "delivery_price"}:
            raise DeliveryPriceEvidenceError("delivery-price row has an unexpected shape")
        row_date = _parse_event_date(item["date"])
        price = item["delivery_price"]
        if type(price) is not Decimal or not price.is_finite() or price <= 0:
            raise DeliveryPriceEvidenceError("delivery_price must be a finite positive decimal")
        rows.append((row_date, price))
    parsed_receipt_rows = tuple(
        (_parse_event_date(item.get("date")), _decimal_value(item.get("delivery_price")))
        for item in receipt_rows
    )
    parsed_authority_rows = tuple(
        (_parse_event_date(item.get("date")), _decimal_value(item.get("delivery_price")))
        for item in authority_rows
    )
    if tuple(rows) != parsed_receipt_rows or tuple(rows) != parsed_authority_rows:
        raise DeliveryPriceEvidenceError("response values disagree with linked receipt values")
    if len({row[0] for row in rows}) != len(rows):
        raise DeliveryPriceEvidenceError("response contains duplicate event dates")

    truth_version, truth_hash = _validate_truth_pack(repository_root)
    product_hashes = _validate_product_mapping(repository_root, authority)
    _validate_official_source_capture(repository_root, authority)
    durable_commit, durable_commit_utc = _first_durable_commit(
        repository_root,
        {
            authority_path: authority_bytes,
            successful_receipt_path: successful_receipt_bytes,
            prior_receipt_path: prior_receipt_bytes,
            summary_path: summary_bytes,
            response_path: response_bytes,
        },
    )
    return _ValidatedEvidence(
        rows=tuple(rows),
        response_sha256=response_hash,
        receipt_sha256=receipt_hash,
        authority_decision_sha256=authority_hash,
        retrieval_completed_utc=retrieval_completed,
        durable_commit=durable_commit,
        durable_commit_utc=durable_commit_utc,
        request_identity=(
            f"{receipt.get('probe_id')}:{request.get('sequence')}:GET:{request_meta.get('url')}"
        ),
        truth_pack_version=truth_version,
        truth_pack_sha256=truth_hash,
        product_mapping_observation_sha256s=product_hashes,
    )


def _validate_truth_pack(repository_root: Path) -> tuple[str, str]:
    path = repository_root / "configs/market_truth/deribit_btc_usdc.yaml"
    raw = _read_bytes(path, repository_root)
    try:
        pack = yaml.safe_load(raw)
    except yaml.YAMLError as exc:
        raise DeliveryPriceEvidenceError("Deribit truth pack is not valid YAML") from exc
    if type(pack) is not dict or not isinstance(pack.get("truth_pack_version"), str):
        raise DeliveryPriceEvidenceError("Deribit truth pack identity is missing")
    facts = pack.get("facts")
    if type(facts) is not list:
        raise DeliveryPriceEvidenceError("Deribit truth pack facts are missing")
    indexed = {item.get("fact_id"): item for item in facts if type(item) is dict}
    mapping = indexed.get("settlement.btc_usdc_delivery_index_mapping")
    availability = indexed.get("settlement.delivery_price_availability_policy")
    authority = indexed.get("settlement.delivery_price_outcome_authority")
    api = indexed.get("settlement.public_delivery_price_api")
    if not all(type(item) is dict for item in (mapping, availability, authority, api)):
        raise DeliveryPriceEvidenceError("truth pack lacks the delivery-price authority facts")
    mapping = cast(dict[str, Any], mapping)
    availability = cast(dict[str, Any], availability)
    authority = cast(dict[str, Any], authority)
    api = cast(dict[str, Any], api)
    mapping_value = mapping["value"]
    api_value = api["value"]
    availability_value = availability["value"]
    authority_value = authority["value"]
    if (
        mapping_value.get("option_price_index") != BTC_USDC_DELIVERY_SERIES
        or mapping_value.get("matching_future_price_index") != BTC_USDC_DELIVERY_SERIES
        or mapping_value.get("public_delivery_series") != BTC_USDC_DELIVERY_SERIES
        or api_value.get("method") != "public/get_delivery_prices"
        or api_value.get("event_date_timezone") != "UNKNOWN"
        or api_value.get("historical_revision_policy") != "UNKNOWN"
        or availability_value.get("missing_durable_timestamp") != "NOT_AVAILABLE_TO_RESEARCH"
        or availability_value.get("same_expiry_decision_use") != "PROHIBITED"
        or authority_value.get("decision") != "OFFICIAL_DELIVERY_PRICE_IS_AUTHORITATIVE_OUTCOME"
    ):
        raise DeliveryPriceEvidenceError("truth-pack delivery-price authority changed")
    return cast(str, pack["truth_pack_version"]), _sha256(raw)


def _validate_product_mapping(repository_root: Path, authority: dict[str, Any]) -> tuple[str, ...]:
    mapping = authority.get("product_to_series", {})
    if type(mapping) is not dict:
        raise DeliveryPriceEvidenceError("authority receipt product mapping is malformed")
    if mapping.get("series") != BTC_USDC_DELIVERY_SERIES:
        raise DeliveryPriceEvidenceError("authority receipt product series is not btc_usdc")
    sample = mapping.get("sample_option", {})
    future = mapping.get("matching_future", {})
    if type(sample) is not dict or type(future) is not dict:
        raise DeliveryPriceEvidenceError("sample option/future mapping is malformed")
    sample_expiry = sample.get("expiration_timestamp_ms")
    future_expiry = future.get("expiration_timestamp_ms")
    if (
        sample.get("price_index") != BTC_USDC_DELIVERY_SERIES
        or future.get("price_index") != BTC_USDC_DELIVERY_SERIES
        or type(sample_expiry) is not int
        or type(future_expiry) is not int
        or sample_expiry <= 0
        or sample_expiry != future_expiry
        or type(sample.get("instrument_name")) is not str
        or type(future.get("instrument_name")) is not str
    ):
        raise DeliveryPriceEvidenceError("sample option/future mapping is inconsistent")
    expected_metadata = {
        "option": (sample.get("instrument_name"), sample_expiry),
        "future": (future.get("instrument_name"), future_expiry),
    }
    refs = mapping.get("observation_files")
    if type(refs) is not list or len(refs) != 2:
        raise DeliveryPriceEvidenceError("product mapping must bind option and future observations")
    digests: list[str] = []
    expected_kinds = {"option", "future"}
    found_kinds: set[str] = set()
    for ref in refs:
        if type(ref) is not dict or type(ref.get("path")) is not str:
            raise DeliveryPriceEvidenceError("product observation reference is malformed")
        path = _safe_repository_path(repository_root, ref["path"])
        body = _read_bytes(path, repository_root)
        digest = _sha256(body)
        if digest != ref.get("sha256"):
            raise DeliveryPriceEvidenceError("product mapping observation hash mismatch")
        item = _read_json(body, "product mapping observation")
        fields_value = item.get("normalized_fields", {})
        if type(fields_value) is not dict:
            raise DeliveryPriceEvidenceError("product observation normalized fields are malformed")
        kind = fields_value.get("kind")
        if (
            item.get("environment") != "production"
            or item.get("method") != "public/get_instrument"
            or fields_value.get("base_currency") != "BTC"
            or fields_value.get("counter_currency") != "USDC"
            or fields_value.get("price_index") != BTC_USDC_DELIVERY_SERIES
            or type(fields_value.get("expiration_timestamp")) is not int
            or kind not in expected_metadata
            or (
                fields_value.get("instrument_name"),
                fields_value.get("expiration_timestamp"),
            )
            != expected_metadata.get(kind)
        ):
            raise DeliveryPriceEvidenceError(
                "product observation does not match the authority receipt's BTC-USDC mapping"
            )
        if kind not in expected_kinds or kind in found_kinds:
            raise DeliveryPriceEvidenceError(
                "option/future product mapping observations are invalid"
            )
        found_kinds.add(kind)
        digests.append(digest)
    if found_kinds != expected_kinds:
        raise DeliveryPriceEvidenceError("product mapping is missing option or future evidence")
    return tuple(digests)


def _validate_official_source_capture(repository_root: Path, authority: dict[str, Any]) -> None:
    source_dir = repository_root.joinpath(*DELIVERY_EVIDENCE_DIRECTORY.parts, "official_sources")
    receipt_path = source_dir / "official_source_capture_receipt.json"
    receipt_bytes = _read_bytes(receipt_path, repository_root)
    receipt = _read_json(receipt_bytes, "official documentation source receipt")
    refs = authority.get("official_sources", {})
    captures = receipt.get("records", [])
    if type(refs) is not dict or type(captures) is not list:
        raise DeliveryPriceEvidenceError("official documentation evidence linkage is malformed")
    required = {
        "public_get_delivery_prices": "public_get_delivery_prices.http-200.bin",
        "linear_usdc_options": "linear_usdc_options.http-200.bin",
    }
    for source_id, filename in required.items():
        reference = refs.get(source_id)
        records = [record for record in captures if record.get("source_id") == source_id]
        if type(reference) is not dict or len(records) != 1:
            raise DeliveryPriceEvidenceError("official source capture is missing or duplicated")
        record = records[0]
        path = source_dir / filename
        body = _read_bytes(path, repository_root)
        digest = _sha256(body)
        if (
            reference.get("artifact")
            != str(DELIVERY_EVIDENCE_DIRECTORY / "official_sources" / filename)
            or reference.get("sha256") != digest
            or record.get("response_artifact") != filename
            or record.get("response_sha256") != digest
            or record.get("http_status") != 200
            or record.get("authentication") != "none"
        ):
            raise DeliveryPriceEvidenceError("official documentation body hash linkage is invalid")


def _first_durable_commit(
    repository_root: Path,
    expected_blobs: dict[Path, bytes],
) -> tuple[str, datetime]:
    relative_paths = tuple(
        str(path.resolve().relative_to(repository_root).as_posix()) for path in expected_blobs
    )
    try:
        commits = subprocess.run(
            ["git", "log", "--reverse", "--format=%H", "HEAD", "--", *relative_paths],
            cwd=repository_root,
            check=True,
            capture_output=True,
            text=True,
            encoding="utf-8",
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        ).stdout.splitlines()
    except (OSError, subprocess.CalledProcessError) as exc:
        raise DeliveryPriceEvidenceError("could not resolve durable evidence commit") from exc
    expected_hashes = {path: _sha256(body) for path, body in expected_blobs.items()}
    for commit in commits:
        if not commit:
            continue
        if not all(
            _git_blob_sha256(repository_root, commit, path) == digest
            for path, digest in expected_hashes.items()
        ):
            continue
        try:
            stamp = subprocess.run(
                ["git", "show", "-s", "--format=%cI", commit],
                cwd=repository_root,
                check=True,
                capture_output=True,
                text=True,
                encoding="utf-8",
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            ).stdout.strip()
        except (OSError, subprocess.CalledProcessError) as exc:
            raise DeliveryPriceEvidenceError("could not read durable evidence commit time") from exc
        return commit, _parse_utc(stamp)
    raise DeliveryPriceEvidenceError(
        "raw response and linked receipts have no common durable commit in current HEAD history"
    )


def _git_blob_sha256(repository_root: Path, commit: str, path: Path) -> str | None:
    relative_path = path.resolve().relative_to(repository_root).as_posix()
    try:
        result = subprocess.run(
            ["git", "show", f"{commit}:{relative_path}"],
            cwd=repository_root,
            check=True,
            capture_output=True,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.CalledProcessError):
        return None
    return _sha256(result.stdout)


def _safe_repository_path(repository_root: Path, relative_path: str) -> Path:
    candidate = (repository_root / Path(*PurePosixPath(relative_path).parts)).resolve(strict=True)
    if not candidate.is_relative_to(repository_root):
        raise DeliveryPriceEvidenceError("evidence path escapes the repository")
    return candidate


def _read_bytes(path: Path, repository_root: Path) -> bytes:
    if not path.resolve(strict=True).is_relative_to(repository_root):
        raise DeliveryPriceEvidenceError("evidence path escapes the repository")
    try:
        return path.read_bytes()
    except OSError as exc:
        raise DeliveryPriceEvidenceError(f"required evidence is unavailable: {path.name}") from exc


def _read_json(body: bytes, label: str) -> dict[str, Any]:
    def unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in pairs:
            if key in result:
                raise DeliveryPriceEvidenceError(f"{label} contains duplicate JSON keys")
            result[key] = value
        return result

    try:
        value = json.loads(
            body.decode("utf-8"),
            parse_float=Decimal,
            parse_int=int,
            object_pairs_hook=unique_object,
        )
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise DeliveryPriceEvidenceError(f"{label} is not valid UTF-8 JSON") from exc
    if type(value) is not dict:
        raise DeliveryPriceEvidenceError(f"{label} must be a JSON object")
    return value


def _parse_utc(value: object) -> datetime:
    if type(value) is not str:
        raise DeliveryPriceEvidenceError("evidence UTC timestamp is missing or malformed")
    try:
        result = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise DeliveryPriceEvidenceError("evidence UTC timestamp is malformed") from exc
    if result.tzinfo is None or result.utcoffset() is None:
        raise DeliveryPriceEvidenceError("evidence timestamp must include an explicit UTC offset")
    return result.astimezone(UTC)


def _parse_event_date(value: object) -> date:
    if type(value) is not str:
        raise DeliveryPriceEvidenceError("delivery event date must be YYYY-MM-DD")
    try:
        parsed = date.fromisoformat(value)
    except ValueError as exc:
        raise DeliveryPriceEvidenceError("delivery event date is malformed") from exc
    if parsed.isoformat() != value:
        raise DeliveryPriceEvidenceError("delivery event date must use canonical YYYY-MM-DD")
    return parsed


def _decimal_value(value: object) -> Decimal:
    if type(value) is Decimal:
        result = value
    elif type(value) is int:
        result = Decimal(value)
    else:
        raise DeliveryPriceEvidenceError("linked delivery price must be an exact JSON decimal")
    if not result.is_finite() or result <= 0:
        raise DeliveryPriceEvidenceError("linked delivery price must be finite and positive")
    return result


def _sha256(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()
