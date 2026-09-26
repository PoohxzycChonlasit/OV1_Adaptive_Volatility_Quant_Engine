from __future__ import annotations

import hashlib
import json
import math
import re
from datetime import datetime
from pathlib import Path, PurePosixPath
from typing import Any, Literal
from urllib.parse import urlparse

import yaml  # type: ignore[import-untyped]
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

VerificationState = Literal[
    "DOCUMENTED_CURRENT",
    "PUBLIC_RUNTIME_OBSERVED",
    "DOCUMENTED_AND_RUNTIME_OBSERVED",
    "ACCOUNT_SPECIFIC_UNVERIFIED",
    "DYNAMIC_RUNTIME_REQUIRED",
    "HISTORICAL_SUPERSEDED",
    "CONFLICT_REQUIRES_REVIEW",
    "UNKNOWN",
]

_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_PUBLIC_METHODS = {
    "public/get_time",
    "public/status",
    "public/get_index_price",
    "public/get_instruments",
    "public/get_instrument",
    "public/get_order_book",
}
_SECRET_KEYS = {
    "access_token",
    "api_key",
    "api_secret",
    "authorization",
    "client_id",
    "client_secret",
    "password",
    "refresh_token",
    "secret",
    "signature",
    "token",
}


def _contains_secret_key(value: Any) -> bool:
    if isinstance(value, dict):
        return any(
            str(key).lower() in _SECRET_KEYS or _contains_secret_key(item)
            for key, item in value.items()
        )
    if isinstance(value, list):
        return any(_contains_secret_key(item) for item in value)
    return False


def _contains_nonfinite_number(value: Any) -> bool:
    if isinstance(value, float):
        return not math.isfinite(value)
    if isinstance(value, dict):
        return any(_contains_nonfinite_number(item) for item in value.values())
    if isinstance(value, list):
        return any(_contains_nonfinite_number(item) for item in value)
    return False


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)


def _require_utc(value: datetime, field_name: str) -> datetime:
    offset = value.utcoffset()
    if value.tzinfo is None or offset is None:
        raise ValueError(f"{field_name} must be timezone-aware")
    if offset.total_seconds() != 0:
        raise ValueError(f"{field_name} must be UTC")
    return value


class Source(StrictModel):
    source_id: str = Field(min_length=1)
    publisher: Literal["Deribit"]
    source_class: Literal[
        "official_api_documentation",
        "official_support_article",
        "official_product_documentation",
        "official_rulebook",
        "official_changelog",
    ]
    title: str = Field(min_length=1)
    canonical_url: str = Field(min_length=1)
    retrieved_at_utc: datetime
    published_at_or_updated_at: str | None
    effective_from_utc: datetime | None
    effective_to_utc: datetime | None
    effective_from_text: str | None
    effective_precision: Literal["exact", "approximate_period", "not_stated"]
    content_sha256: str | None
    hash_scope: str
    environment_scope: Literal["production", "test", "both", "venue", "not_applicable"]
    product_scope: str = Field(min_length=1)
    account_scope: Literal["venue_general", "account_specific", "not_applicable"]
    notes: str

    @field_validator("retrieved_at_utc")
    @classmethod
    def retrieved_time_is_utc(cls, value: datetime) -> datetime:
        return _require_utc(value, "retrieved_at_utc")

    @field_validator("effective_from_utc", "effective_to_utc")
    @classmethod
    def effective_time_is_utc(cls, value: datetime | None) -> datetime | None:
        return None if value is None else _require_utc(value, "effective timestamp")

    @field_validator("canonical_url")
    @classmethod
    def require_official_https_source(cls, value: str) -> str:
        parsed = urlparse(value)
        if parsed.scheme != "https" or parsed.hostname not in {
            "docs.deribit.com",
            "support.deribit.com",
        }:
            raise ValueError("canonical_url must use an official Deribit HTTPS domain")
        return value

    @field_validator("content_sha256")
    @classmethod
    def validate_content_hash(cls, value: str | None) -> str | None:
        if value is not None and _SHA256.fullmatch(value) is None:
            raise ValueError("content_sha256 must be a lowercase SHA-256 digest")
        return value

    @model_validator(mode="after")
    def validate_effective_window(self) -> Source:
        if (
            self.effective_from_utc is not None
            and self.effective_to_utc is not None
            and self.effective_from_utc > self.effective_to_utc
        ):
            raise ValueError("effective_from_utc must not be later than effective_to_utc")
        if self.effective_precision == "approximate_period":
            if self.effective_from_utc is not None or not self.effective_from_text:
                raise ValueError(
                    "approximate dates require text precision and no fabricated exact date"
                )
        elif self.effective_from_text is not None:
            raise ValueError("effective_from_text is reserved for approximate periods")
        if self.effective_precision == "exact" and self.effective_from_utc is None:
            raise ValueError("exact effective precision requires effective_from_utc")
        return self


class ObservationRef(StrictModel):
    observation_id: str = Field(min_length=1)
    file_path: str = Field(min_length=1)
    file_sha256: str
    response_sha256: str
    environment: Literal["production", "test"]
    method: str = Field(min_length=1)
    observed_at_utc: datetime

    @field_validator("file_sha256", "response_sha256")
    @classmethod
    def validate_hash(cls, value: str) -> str:
        if _SHA256.fullmatch(value) is None:
            raise ValueError("hashes must be lowercase SHA-256 digests")
        return value

    @field_validator("observed_at_utc")
    @classmethod
    def observed_time_is_utc(cls, value: datetime) -> datetime:
        return _require_utc(value, "observed_at_utc")

    @field_validator("file_path")
    @classmethod
    def safe_relative_file_path(cls, value: str) -> str:
        path = PurePosixPath(value)
        if path.is_absolute() or ".." in path.parts or not value.startswith("evidence/"):
            raise ValueError(
                "observation file_path must be a safe repository-relative evidence path"
            )
        return value


class ObservationSnapshot(StrictModel):
    observation_id: str
    environment: Literal["production", "test"]
    endpoint: str
    method: str
    request_parameters: dict[str, Any]
    observed_at_utc: datetime
    server_timestamp_ms: int | None
    response_schema_assumption: str
    normalized_fields: dict[str, Any]
    response_sha256: str
    response_hash_scope: str
    request_sequence_in_capture: int = Field(ge=1, le=20)
    request_count_in_capture: int = Field(ge=1, le=20)
    source_ids: list[str] = Field(min_length=1)
    source_relation: str

    @field_validator("observed_at_utc")
    @classmethod
    def snapshot_time_is_utc(cls, value: datetime) -> datetime:
        return _require_utc(value, "observed_at_utc")

    @field_validator("response_sha256")
    @classmethod
    def snapshot_hash_is_valid(cls, value: str) -> str:
        if _SHA256.fullmatch(value) is None:
            raise ValueError("response_sha256 must be a lowercase SHA-256 digest")
        return value

    @field_validator("endpoint")
    @classmethod
    def endpoint_is_https(cls, value: str) -> str:
        if urlparse(value).scheme != "https":
            raise ValueError("HTTP observation endpoint must use HTTPS")
        return value

    @model_validator(mode="after")
    def public_read_only_snapshot(self) -> ObservationSnapshot:
        if self.method not in _PUBLIC_METHODS or not self.method.startswith("public/"):
            raise ValueError("runtime snapshots may contain only allowlisted public read methods")
        if self.request_sequence_in_capture > self.request_count_in_capture:
            raise ValueError("request sequence cannot exceed capture request count")
        if _contains_secret_key(self.request_parameters) or _contains_secret_key(
            self.normalized_fields
        ):
            raise ValueError("public snapshot must not contain credential-like fields")
        return self


class Fact(StrictModel):
    fact_id: str = Field(min_length=1)
    category: str = Field(min_length=1)
    venue: Literal["Deribit"]
    product_scope: str = Field(min_length=1)
    environment_scope: Literal["production", "test", "both", "venue", "not_applicable"]
    account_scope: Literal["venue_general", "account_specific", "not_applicable"]
    value: str | int | float | bool | None | dict[str, Any] | list[Any]
    unit: str = Field(min_length=1)
    basis: str = Field(min_length=1)
    effective_from_utc: datetime | None
    effective_to_utc: datetime | None
    effective_from_text: str | None
    effective_precision: Literal[
        "exact", "approximate_period", "not_stated", "rolling_or_dynamic", "not_applicable"
    ]
    retrieved_at_utc: datetime
    verification_state: VerificationState
    source_ids: list[str] = Field(min_length=1)
    runtime_observation_ids: list[str]
    contradiction_ids: list[str]
    supersedes: list[str]
    notes: str

    @field_validator("value")
    @classmethod
    def value_is_finite(cls, value: Any) -> Any:
        if _contains_nonfinite_number(value):
            raise ValueError("fact values must not contain nonfinite numbers")
        return value

    @field_validator("effective_from_utc", "effective_to_utc", "retrieved_at_utc")
    @classmethod
    def fact_times_are_utc(cls, value: datetime | None) -> datetime | None:
        return None if value is None else _require_utc(value, "fact timestamp")

    @model_validator(mode="after")
    def validate_fact_semantics(self) -> Fact:
        if (
            self.effective_from_utc is not None
            and self.effective_to_utc is not None
            and self.effective_from_utc > self.effective_to_utc
        ):
            raise ValueError("effective_from_utc must not be later than effective_to_utc")
        if self.effective_precision == "approximate_period":
            if self.effective_from_utc is not None or not self.effective_from_text:
                raise ValueError(
                    "approximate fact dates require descriptive text, not an exact date"
                )
        elif self.effective_from_text is not None:
            raise ValueError("effective_from_text is reserved for approximate periods")
        if self.effective_precision == "exact" and self.effective_from_utc is None:
            raise ValueError("exact fact precision requires effective_from_utc")
        account_fact_is_verified = (
            self.account_scope == "account_specific"
            and self.verification_state != "ACCOUNT_SPECIFIC_UNVERIFIED"
        )
        if account_fact_is_verified:
            raise ValueError("account-specific facts must remain explicitly unverified")
        if (
            self.verification_state == "ACCOUNT_SPECIFIC_UNVERIFIED"
            and self.account_scope != "account_specific"
        ):
            raise ValueError(
                "ACCOUNT_SPECIFIC_UNVERIFIED facts must identify account-specific scope"
            )
        if (
            self.verification_state
            in {
                "PUBLIC_RUNTIME_OBSERVED",
                "DOCUMENTED_AND_RUNTIME_OBSERVED",
            }
            and not self.runtime_observation_ids
        ):
            raise ValueError("runtime-observed facts require observation IDs")
        if self.verification_state == "CONFLICT_REQUIRES_REVIEW" and not self.contradiction_ids:
            raise ValueError("conflicted facts must reference a contradiction entry")
        return self


class Contradiction(StrictModel):
    contradiction_id: str = Field(min_length=1)
    topic: str = Field(min_length=1)
    source_a_id: str
    source_b_id: str
    observed_difference: str
    scope_difference: str
    recency_difference: str
    product_specificity_difference: str
    resolution_status: Literal["RESOLVED", "RESOLVED_WITH_REMAINDER", "UNRESOLVED"]
    resolution: str
    resolution_basis: str
    remaining_uncertainty: str
    blocking: bool
    blocker_level: Literal["none", "P0", "P1", "P2"]
    blocking_for: list[str]

    @model_validator(mode="after")
    def blocker_matches_status(self) -> Contradiction:
        if self.blocking and self.blocker_level == "none":
            raise ValueError("blocking contradictions require a blocker level")
        if self.blocking and not self.blocking_for:
            raise ValueError("blocking contradictions must name blocked consumers")
        if not self.blocking and self.blocker_level != "none":
            raise ValueError("nonblocking contradictions must use blocker_level none")
        if self.resolution_status == "RESOLVED" and self.blocking:
            raise ValueError("resolved contradictions cannot remain blocking")
        if self.resolution_status == "UNRESOLVED" and not self.remaining_uncertainty:
            raise ValueError("unresolved contradictions must describe remaining uncertainty")
        return self


class Coverage(StrictModel):
    category: str = Field(min_length=1)
    documented: bool
    runtime_observed: bool
    account_specific: bool
    versioned: bool
    source_count: int = Field(ge=0)
    contradiction_ids: list[str]
    current_consumer_ready: bool
    blocker: bool
    blocker_reason: str


class TruthPack(StrictModel):
    schema_version: Literal["1.0.0"]
    truth_pack_version: str = Field(min_length=1)
    created_at_utc: datetime
    venue: Literal["Deribit"]
    primary_market: str = Field(min_length=1)
    source_precedence_policy: list[str] = Field(min_length=1)
    sources: list[Source] = Field(min_length=1)
    observation_files: list[ObservationRef]
    facts: list[Fact] = Field(min_length=1)
    contradictions: list[Contradiction]
    coverage_matrix: list[Coverage] = Field(min_length=1)

    @field_validator("created_at_utc")
    @classmethod
    def creation_time_is_utc(cls, value: datetime) -> datetime:
        return _require_utc(value, "created_at_utc")

    @model_validator(mode="after")
    def validate_references_and_gate_state(self) -> TruthPack:
        source_ids = [source.source_id for source in self.sources]
        observation_ids = [observation.observation_id for observation in self.observation_files]
        fact_ids = [fact.fact_id for fact in self.facts]
        contradiction_ids = [item.contradiction_id for item in self.contradictions]
        coverage_categories = [item.category for item in self.coverage_matrix]
        for values, name in (
            (source_ids, "source IDs"),
            (observation_ids, "observation IDs"),
            (fact_ids, "fact IDs"),
            (contradiction_ids, "contradiction IDs"),
            (coverage_categories, "coverage categories"),
        ):
            if len(values) != len(set(values)):
                raise ValueError(f"{name} must be unique")
        sources = set(source_ids)
        observations = set(observation_ids)
        contradictions = {item.contradiction_id: item for item in self.contradictions}
        for source in self.sources:
            if source.retrieved_at_utc > self.created_at_utc:
                raise ValueError(f"source {source.source_id} was retrieved after pack creation")
        for item in self.observation_files:
            if item.observed_at_utc > self.created_at_utc:
                raise ValueError(
                    f"observation {item.observation_id} was captured after pack creation"
                )
        for fact in self.facts:
            missing_sources = set(fact.source_ids) - sources
            if missing_sources:
                raise ValueError(
                    f"fact {fact.fact_id} references missing sources: {sorted(missing_sources)}"
                )
            missing_observations = set(fact.runtime_observation_ids) - observations
            if missing_observations:
                raise ValueError(
                    f"fact {fact.fact_id} references missing observations: "
                    f"{sorted(missing_observations)}"
                )
            missing_conflicts = set(fact.contradiction_ids) - set(contradictions)
            if missing_conflicts:
                raise ValueError(
                    f"fact {fact.fact_id} references missing contradictions: "
                    f"{sorted(missing_conflicts)}"
                )
            missing_superseded = set(fact.supersedes) - set(fact_ids)
            if missing_superseded:
                raise ValueError(
                    f"fact {fact.fact_id} supersedes missing facts: {sorted(missing_superseded)}"
                )
            unresolved = [
                contradictions[conflict_id]
                for conflict_id in fact.contradiction_ids
                if contradictions[conflict_id].resolution_status == "UNRESOLVED"
            ]
            if unresolved and fact.verification_state != "CONFLICT_REQUIRES_REVIEW":
                raise ValueError(
                    f"fact {fact.fact_id} cannot be current verified "
                    "while a referenced contradiction is unresolved"
                )
        for conflict in self.contradictions:
            if conflict.source_a_id not in sources or conflict.source_b_id not in sources:
                raise ValueError(
                    f"contradiction {conflict.contradiction_id} references a missing source"
                )
        for coverage in self.coverage_matrix:
            if coverage.source_count == 0 and coverage.documented:
                raise ValueError(
                    f"documented coverage {coverage.category} must have at least one source"
                )
            if coverage.current_consumer_ready and coverage.blocker:
                raise ValueError(
                    f"blocked coverage {coverage.category} cannot be marked consumer-ready"
                )
            missing = set(coverage.contradiction_ids) - set(contradictions)
            if missing:
                raise ValueError(
                    f"coverage {coverage.category} references missing contradictions: "
                    f"{sorted(missing)}"
                )
        return self


def _find_repository_root(pack_path: Path) -> Path:
    for parent in pack_path.resolve().parents:
        if (parent / "src" / "ov1").is_dir() and (parent / "evidence").is_dir():
            return parent
    raise ValueError("could not locate repository root for observation evidence")


def validate_snapshot_endpoint(snapshot: ObservationSnapshot, pack: TruthPack) -> None:
    """Compare a snapshot endpoint with the corresponding source-backed fact."""
    expected_fact_id = {
        "production": "api.production_http",
        "test": "api.test_http",
    }[snapshot.environment]
    expected = fact_by_id(pack, expected_fact_id).value
    if not isinstance(expected, str) or snapshot.endpoint != expected:
        raise ValueError(f"observation endpoint does not match truth fact {expected_fact_id}")


def validate_observation_capture(snapshots: list[ObservationSnapshot]) -> None:
    """Require a complete, contiguous, consistently bounded capture sequence."""
    if not snapshots:
        raise ValueError("runtime observation capture must not be empty")
    request_counts = {snapshot.request_count_in_capture for snapshot in snapshots}
    if len(request_counts) != 1:
        raise ValueError("runtime observations disagree on total request count")
    request_count = next(iter(request_counts))
    sequences = [snapshot.request_sequence_in_capture for snapshot in snapshots]
    if len(snapshots) != request_count or sorted(sequences) != list(range(1, request_count + 1)):
        raise ValueError("runtime observation capture sequence is incomplete or duplicated")


def load_truth_pack(path: Path, *, verify_observation_files: bool = True) -> TruthPack:
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    pack = TruthPack.model_validate(raw)
    if not verify_observation_files:
        return pack
    root = _find_repository_root(path)
    snapshots: list[ObservationSnapshot] = []
    for ref in pack.observation_files:
        snapshot_path = (root / Path(*PurePosixPath(ref.file_path).parts)).resolve()
        if not snapshot_path.is_relative_to(root.resolve()):
            raise ValueError(f"observation path escapes the repository: {ref.file_path}")
        body = snapshot_path.read_bytes()
        if hashlib.sha256(body).hexdigest() != ref.file_sha256:
            raise ValueError(f"observation file hash mismatch: {ref.observation_id}")
        snapshot_data = json.loads(body)
        if isinstance(snapshot_data.get("observed_at_utc"), str):
            snapshot_data["observed_at_utc"] = datetime.fromisoformat(
                snapshot_data["observed_at_utc"].replace("Z", "+00:00")
            )
        snapshot = ObservationSnapshot.model_validate(snapshot_data)
        validate_snapshot_endpoint(snapshot, pack)
        snapshots.append(snapshot)
        if snapshot.observation_id != ref.observation_id:
            raise ValueError(f"observation ID mismatch: {ref.observation_id}")
        if snapshot.response_sha256 != ref.response_sha256:
            raise ValueError(f"response hash mismatch: {ref.observation_id}")
        if snapshot.environment != ref.environment or snapshot.method != ref.method:
            raise ValueError(f"observation scope mismatch: {ref.observation_id}")
        if snapshot.observed_at_utc != ref.observed_at_utc:
            raise ValueError(f"observation timestamp mismatch: {ref.observation_id}")
        missing_sources = set(snapshot.source_ids) - {source.source_id for source in pack.sources}
        if missing_sources:
            raise ValueError(
                f"observation {ref.observation_id} references missing sources: "
                f"{sorted(missing_sources)}"
            )
    if snapshots:
        validate_observation_capture(snapshots)
    return pack


def fact_is_current_verified(fact: Fact, *, as_of_utc: datetime | None = None) -> bool:
    if fact.verification_state not in {
        "DOCUMENTED_CURRENT",
        "PUBLIC_RUNTIME_OBSERVED",
        "DOCUMENTED_AND_RUNTIME_OBSERVED",
    }:
        return False
    if as_of_utc is None:
        return True
    as_of_utc = _require_utc(as_of_utc, "as_of_utc")
    if fact.effective_precision == "approximate_period":
        return False
    if fact.effective_from_utc is not None and as_of_utc < fact.effective_from_utc:
        return False
    return fact.effective_to_utc is None or as_of_utc <= fact.effective_to_utc


def current_facts(pack: TruthPack, *, as_of_utc: datetime | None = None) -> tuple[Fact, ...]:
    return tuple(fact for fact in pack.facts if fact_is_current_verified(fact, as_of_utc=as_of_utc))


def fact_by_id(pack: TruthPack, fact_id: str) -> Fact:
    for fact in pack.facts:
        if fact.fact_id == fact_id:
            return fact
    raise KeyError(f"unknown Deribit truth fact: {fact_id}")
