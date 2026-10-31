"""Synthetic-only S2 row lineage proof adapter.

This module exercises source-witnessed row/label lineage with synthetic fixtures.
It is deliberately not connected to ResearchGovernance or TrialLedger and never
returns an admitting verdict. Its dependency catalog is not the missing
production S2 row/label contract.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any, Literal

from ov1.research.models import SplitPlan, content_hash
from ov1.research.s2_quarantine import (
    S2_QUARANTINE_END_UTC,
    S2_QUARANTINE_ID,
    S2_QUARANTINE_RECORD_SHA256,
    S2_QUARANTINE_START_UTC,
    validate_split_dependency_ranges,
)

SYNTHETIC_SOURCE_FORMAT = "ov1.s2.synthetic_source_artifact.v1"
SYNTHETIC_ROW_FORMAT = "ov1.s2.synthetic_row_label.v1"
SYNTHETIC_MANIFEST_FORMAT = "ov1.s2.row_dependency_manifest.synthetic.v1"
SYNTHETIC_PRODUCER_VERSION = "ov1.s2.synthetic_row_label_producer.v1"
SYNTHETIC_DEPENDENCY_CATALOG_VERSION = "ov1.s2.synthetic_dependency_catalog.v1"

# These fixture-only classes prove the adapter mechanics. They are not claimed
# to be a complete or canonical production S2 dependency catalog.
SYNTHETIC_REQUIRED_DEPENDENCY_KINDS = (
    "feature_source_record",
    "feature_event_time",
    "feature_received_time",
    "feature_source_window",
    "feature_lookback_window",
    "feature_availability",
    "synthetic_label_source_record",
    "synthetic_label_event_time",
    "synthetic_label_received_time",
    "synthetic_label_window",
    "synthetic_label_availability",
    "purge_dependency",
    "embargo_dependency",
)


class S2SyntheticLineageError(ValueError):
    """Synthetic source, lineage, binding, or quarantine validation failed."""


@dataclass(frozen=True)
class _Artifact:
    artifact_id: str
    sha256: str
    session_id: str
    dataset_id: str
    records_by_row: dict[str, dict[str, _SourceRecord]]
    record_count: int


@dataclass(frozen=True)
class _SourceRecord:
    record_id: str
    row_key: str
    kind: Literal["synthetic_feature", "synthetic_label"]
    record_sha256: str
    payload: dict[str, Any]
    decision_at: datetime
    event_at: datetime
    received_at: datetime
    available_at: datetime
    value: str


def canonical_json(value: Any) -> str:
    """Return stable JSON for synthetic artifact and manifest identities."""

    try:
        return json.dumps(
            value,
            ensure_ascii=False,
            allow_nan=False,
            sort_keys=True,
            separators=(",", ":"),
        )
    except (TypeError, ValueError) as exc:
        raise S2SyntheticLineageError("value is not canonical JSON") from exc


def _sha256_bytes(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def _timestamp(value: object, label: str) -> datetime:
    if not isinstance(value, str):
        raise S2SyntheticLineageError(f"{label} must be a UTC timestamp string")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise S2SyntheticLineageError(f"{label} is not a valid timestamp") from exc
    if parsed.tzinfo is None or parsed.utcoffset() != timedelta(0):
        raise S2SyntheticLineageError(f"{label} must be timezone-aware UTC")
    return parsed.astimezone(UTC)


def _wire_timestamp(value: datetime) -> str:
    return value.astimezone(UTC).isoformat(timespec="microseconds").replace("+00:00", "Z")


def _interval(value: object, label: str) -> tuple[datetime, datetime, dict[str, str]]:
    if not isinstance(value, dict) or set(value) != {"start_utc", "end_utc"}:
        raise S2SyntheticLineageError(f"{label} must declare exact start and end bounds")
    start = _timestamp(value["start_utc"], f"{label}.start_utc")
    end = _timestamp(value["end_utc"], f"{label}.end_utc")
    if start >= end:
        raise S2SyntheticLineageError(f"{label} must be a positive half-open interval")
    return start, end, {"start_utc": _wire_timestamp(start), "end_utc": _wire_timestamp(end)}


def _check_interval_quarantine(label: str, start: datetime, end: datetime) -> None:
    if start < S2_QUARANTINE_END_UTC and end > S2_QUARANTINE_START_UTC:
        raise S2SyntheticLineageError(
            f"{label} intersects the S2 engineering quarantine {S2_QUARANTINE_ID}"
        )


def _check_instant_quarantine(label: str, value: datetime) -> None:
    if S2_QUARANTINE_START_UTC <= value < S2_QUARANTINE_END_UTC:
        raise S2SyntheticLineageError(
            f"{label} intersects the S2 engineering quarantine {S2_QUARANTINE_ID}"
        )


def _validate_split(split_plan: SplitPlan) -> None:
    if not isinstance(split_plan, SplitPlan):
        raise S2SyntheticLineageError("a validated SplitPlan is required")
    if (
        split_plan.s2_quarantine_id != S2_QUARANTINE_ID
        or split_plan.s2_quarantine_record_sha256 != S2_QUARANTINE_RECORD_SHA256
    ):
        raise S2SyntheticLineageError("split plan does not bind the current quarantine policy")
    if split_plan.split_plan_id != f"sha256:{split_plan.split_hash}":
        raise S2SyntheticLineageError("split plan identity does not match its current contents")
    ranges = (
        (split_plan.development.start_utc, split_plan.development.end_utc),
        (split_plan.validation.start_utc, split_plan.validation.end_utc),
        (split_plan.locked_oos.start_utc, split_plan.locked_oos.end_utc),
        *(
            interval
            for fold in split_plan.walk_forward_folds
            for interval in (
                (fold.development.start_utc, fold.development.end_utc),
                (fold.validation.start_utc, fold.validation.end_utc),
            )
        ),
    )
    try:
        validate_split_dependency_ranges(
            ranges,
            purge_window_seconds=split_plan.purge_window_seconds,
            embargo_window_seconds=split_plan.embargo_window_seconds,
        )
    except (TypeError, ValueError) as exc:
        raise S2SyntheticLineageError("split plan quarantine bounds are invalid") from exc


def _parse_source_artifact(source_bytes: bytes) -> _Artifact:
    if not isinstance(source_bytes, bytes) or not source_bytes.endswith(b"\n"):
        raise S2SyntheticLineageError(
            "synthetic source artifact must be canonical JSON with a newline"
        )
    encoded = source_bytes[:-1]
    try:
        envelope = json.loads(encoded.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise S2SyntheticLineageError("synthetic source artifact is not valid UTF-8 JSON") from exc
    if canonical_json(envelope).encode("utf-8") != encoded:
        raise S2SyntheticLineageError("synthetic source artifact bytes are not canonical")
    if (
        not isinstance(envelope, dict)
        or set(envelope) != {"format", "records"}
        or envelope.get("format") != SYNTHETIC_SOURCE_FORMAT
        or not isinstance(envelope.get("records"), list)
        or not envelope["records"]
    ):
        raise S2SyntheticLineageError("synthetic source artifact format is unsupported")

    records_by_row: dict[str, dict[str, _SourceRecord]] = {}
    seen_record_ids: set[str] = set()
    record_count = 0
    for item in envelope["records"]:
        if not isinstance(item, dict):
            raise S2SyntheticLineageError("source records must be JSON objects")
        kind = item.get("record_kind")
        base = {
            "record_id",
            "row_key",
            "record_kind",
            "decision_time_utc",
            "event_time_utc",
            "received_time_utc",
            "available_time_utc",
            "synthetic_value",
        }
        if kind == "synthetic_feature":
            expected_fields = base | {
                "source_window",
                "lookback_window",
                "purge_dependency",
                "embargo_dependency",
            }
        elif kind == "synthetic_label":
            expected_fields = base | {"label_window"}
        else:
            raise S2SyntheticLineageError("unknown source record kind is not permitted")
        if set(item) != expected_fields:
            raise S2SyntheticLineageError("source record fields are incomplete or undeclared")
        record_id = item["record_id"]
        row_key = item["row_key"]
        if not isinstance(record_id, str) or not record_id.strip():
            raise S2SyntheticLineageError("source record identity is missing")
        if not isinstance(row_key, str) or not row_key.strip():
            raise S2SyntheticLineageError("source row key is missing")
        if record_id in seen_record_ids:
            raise S2SyntheticLineageError("duplicate source record identity")
        seen_record_ids.add(record_id)
        role = str(kind)
        group = records_by_row.setdefault(row_key, {})
        if role in group:
            raise S2SyntheticLineageError("duplicate row identity for a source record kind")

        raw_value = item["synthetic_value"]
        if not isinstance(raw_value, str):
            raise S2SyntheticLineageError("synthetic values must be explicit decimal strings")
        try:
            decimal_value = Decimal(raw_value)
        except InvalidOperation as exc:
            raise S2SyntheticLineageError("synthetic value is not a finite decimal") from exc
        if not decimal_value.is_finite():
            raise S2SyntheticLineageError("synthetic value is not a finite decimal")

        decision_at = _timestamp(item["decision_time_utc"], "decision_time_utc")
        event_at = _timestamp(item["event_time_utc"], "event_time_utc")
        received_at = _timestamp(item["received_time_utc"], "received_time_utc")
        available_at = _timestamp(item["available_time_utc"], "available_time_utc")
        if received_at > available_at or event_at > available_at:
            raise S2SyntheticLineageError(
                "synthetic source event and receipt times cannot follow explicit availability"
            )
        record = _SourceRecord(
            record_id=record_id,
            row_key=row_key,
            kind=kind,
            record_sha256=_sha256_bytes(canonical_json(item).encode("utf-8")),
            payload=item,
            decision_at=decision_at,
            event_at=event_at,
            received_at=received_at,
            available_at=available_at,
            value=raw_value,
        )
        group[role] = record
        record_count += 1

    if any(
        set(group) != {"synthetic_feature", "synthetic_label"} for group in records_by_row.values()
    ):
        raise S2SyntheticLineageError(
            "each source row requires one feature and one synthetic label"
        )

    artifact_sha256 = _sha256_bytes(source_bytes)
    artifact_id = f"sha256:{artifact_sha256}"
    session_id = (
        f"sha256:{content_hash({'artifact_id': artifact_id, 'format': SYNTHETIC_SOURCE_FORMAT})}"
    )
    dataset_identity = {
        "artifact_id": artifact_id,
        "producer": SYNTHETIC_PRODUCER_VERSION,
    }
    dataset_id = f"sha256:{content_hash(dataset_identity)}"
    return _Artifact(
        artifact_id=artifact_id,
        sha256=artifact_sha256,
        session_id=session_id,
        dataset_id=dataset_id,
        records_by_row=records_by_row,
        record_count=record_count,
    )


class _WitnessedReader:
    """Resolve fixture records only from bytes whose artifact hash was recomputed."""

    def __init__(self, artifact: _Artifact) -> None:
        self._artifact = artifact
        self._read_keys: set[tuple[str, str]] = set()
        self.trace: list[dict[str, Any]] = []

    def read(
        self, row_key: str, kind: Literal["synthetic_feature", "synthetic_label"], row_id: str
    ) -> _SourceRecord:
        key = (row_key, kind)
        record = self._artifact.records_by_row.get(row_key, {}).get(kind)
        if record is None:
            raise S2SyntheticLineageError("requested source record is missing")
        if key in self._read_keys:
            raise S2SyntheticLineageError("source record was read more than once")
        self._read_keys.add(key)
        self.trace.append(
            {
                "sequence": len(self.trace) + 1,
                "row_id": row_id,
                "artifact_id": self._artifact.artifact_id,
                "artifact_sha256": self._artifact.sha256,
                "session_id": self._artifact.session_id,
                "record_id": record.record_id,
                "record_sha256": record.record_sha256,
                "record_kind": kind,
            }
        )
        return record


def _split_segment(split_plan: SplitPlan, decision_at: datetime) -> str:
    ranges = {
        "development": split_plan.development,
        "validation": split_plan.validation,
        "locked_oos": split_plan.locked_oos,
    }
    matches = [
        name
        for name, time_range in ranges.items()
        if time_range.start_utc <= decision_at < time_range.end_utc
    ]
    if len(matches) != 1:
        raise S2SyntheticLineageError(
            "row decision time is not contained in exactly one split range"
        )
    return matches[0]


def _record_dependency(
    *,
    kind: str,
    artifact: _Artifact,
    record: _SourceRecord,
    trace_sequence: int,
) -> dict[str, Any]:
    return {
        "kind": kind,
        "artifact_id": artifact.artifact_id,
        "artifact_sha256": artifact.sha256,
        "session_id": artifact.session_id,
        "source_record_id": record.record_id,
        "source_record_sha256": record.record_sha256,
        "trace_sequence": trace_sequence,
    }


def _interval_dependency(
    *, kind: str, artifact: _Artifact, record: _SourceRecord, key: str, trace_sequence: int
) -> dict[str, Any]:
    start, end, normalized = _interval(record.payload.get(key), key)
    _check_interval_quarantine(kind, start, end)
    return {
        **_record_dependency(
            kind=kind,
            artifact=artifact,
            record=record,
            trace_sequence=trace_sequence,
        ),
        "interval": normalized,
    }


def _availability_dependency(
    *, kind: str, artifact: _Artifact, record: _SourceRecord, trace_sequence: int
) -> dict[str, Any]:
    _check_instant_quarantine(kind, record.available_at)
    return {
        **_record_dependency(
            kind=kind,
            artifact=artifact,
            record=record,
            trace_sequence=trace_sequence,
        ),
        "available_time_utc": _wire_timestamp(record.available_at),
    }


def _timestamp_dependency(
    *, kind: str, artifact: _Artifact, record: _SourceRecord, trace_sequence: int, value: datetime
) -> dict[str, Any]:
    _check_instant_quarantine(kind, value)
    return {
        **_record_dependency(
            kind=kind,
            artifact=artifact,
            record=record,
            trace_sequence=trace_sequence,
        ),
        "timestamp_utc": _wire_timestamp(value),
    }


def _assert_complete_read_set(rows: list[dict[str, Any]], trace: list[dict[str, Any]]) -> None:
    row_ids = [row.get("row_id") for row in rows]
    if len(row_ids) != len(set(row_ids)):
        raise S2SyntheticLineageError("materialized row identities are duplicated")
    if not trace or [item.get("sequence") for item in trace] != list(range(1, len(trace) + 1)):
        raise S2SyntheticLineageError("witnessed source read sequence is incomplete or reordered")
    by_sequence = {item["sequence"]: item for item in trace}
    referenced: list[int] = []
    for row in rows:
        dependencies = row.get("dependencies")
        if not isinstance(dependencies, list):
            raise S2SyntheticLineageError("row dependency set is missing")
        kinds = [item.get("kind") for item in dependencies if isinstance(item, dict)]
        if tuple(kinds) != SYNTHETIC_REQUIRED_DEPENDENCY_KINDS:
            raise S2SyntheticLineageError("row dependency classes are missing, extra, or reordered")
        source_dependencies = [
            item
            for item in dependencies
            if item["kind"] in {"feature_source_record", "synthetic_label_source_record"}
        ]
        if len(source_dependencies) != 2:
            raise S2SyntheticLineageError(
                "row must bind exactly its feature and synthetic label reads"
            )
        for dependency in dependencies:
            sequence = dependency.get("trace_sequence")
            if type(sequence) is not int or sequence not in by_sequence:
                raise S2SyntheticLineageError("row dependency has no witnessed source read")
            witness = by_sequence[sequence]
            if (
                witness.get("row_id") != row.get("row_id")
                or witness.get("artifact_id") != dependency.get("artifact_id")
                or witness.get("artifact_sha256") != dependency.get("artifact_sha256")
                or witness.get("session_id") != dependency.get("session_id")
                or witness.get("record_id") != dependency.get("source_record_id")
                or witness.get("record_sha256") != dependency.get("source_record_sha256")
            ):
                raise S2SyntheticLineageError(
                    "row dependency does not match its witnessed source read"
                )
            if (
                dependency["kind"] == "feature_source_record"
                and witness.get("record_kind") != "synthetic_feature"
            ):
                raise S2SyntheticLineageError(
                    "feature source dependency resolves to the wrong record kind"
                )
            if (
                dependency["kind"] == "synthetic_label_source_record"
                and witness.get("record_kind") != "synthetic_label"
            ):
                raise S2SyntheticLineageError(
                    "label source dependency resolves to the wrong record kind"
                )
            if dependency in source_dependencies:
                referenced.append(sequence)
    if sorted(referenced) != list(range(1, len(trace) + 1)):
        raise S2SyntheticLineageError(
            "witnessed read set contains missing, duplicate, or undeclared reads"
        )


def materialize_synthetic_s2_manifest(source_bytes: bytes, split_plan: SplitPlan) -> dict[str, Any]:
    """Produce deterministic synthetic rows and a source-witnessed dependency manifest."""

    _validate_split(split_plan)
    artifact = _parse_source_artifact(source_bytes)
    reader = _WitnessedReader(artifact)
    rows: list[dict[str, Any]] = []
    for row_key in sorted(artifact.records_by_row):
        indexed = artifact.records_by_row[row_key]
        feature = indexed["synthetic_feature"]
        label = indexed["synthetic_label"]
        if feature.decision_at != label.decision_at:
            raise S2SyntheticLineageError("feature and label decision identities differ")
        decision_at = feature.decision_at
        if (
            feature.event_at > decision_at
            or feature.received_at > decision_at
            or feature.available_at > decision_at
        ):
            raise S2SyntheticLineageError(
                "feature source is not causal and available by its decision"
            )
        source_start, source_end, source_window = _interval(
            feature.payload.get("source_window"), "source_window"
        )
        lookback_start, lookback_end, lookback_window = _interval(
            feature.payload.get("lookback_window"), "lookback_window"
        )
        if source_end > decision_at or lookback_end > decision_at:
            raise S2SyntheticLineageError(
                "feature source and lookback windows must end by the decision"
            )
        if label.payload["label_window"] is None:
            raise S2SyntheticLineageError("synthetic label interval is missing")
        label_start, label_end, label_window = _interval(
            label.payload.get("label_window"), "label_window"
        )
        if label_start < decision_at or label.available_at < label_end:
            raise S2SyntheticLineageError(
                "synthetic label timing or explicit availability is invalid"
            )

        _check_interval_quarantine("feature source window", source_start, source_end)
        _check_interval_quarantine("feature lookback window", lookback_start, lookback_end)
        _check_interval_quarantine("synthetic label window", label_start, label_end)
        _check_instant_quarantine("feature availability", feature.available_at)
        _check_instant_quarantine("synthetic label availability", label.available_at)
        segment = _split_segment(split_plan, decision_at)
        row_identity = {
            "dataset_id": artifact.dataset_id,
            "row_key": row_key,
            "decision_time_utc": _wire_timestamp(decision_at),
        }
        row_id = f"sha256:{content_hash(row_identity)}"

        witnessed_feature = reader.read(row_key, "synthetic_feature", row_id)
        witnessed_label = reader.read(row_key, "synthetic_label", row_id)
        feature_sequence = reader.trace[-2]["sequence"]
        label_sequence = reader.trace[-1]["sequence"]
        dependencies = [
            _record_dependency(
                kind="feature_source_record",
                artifact=artifact,
                record=witnessed_feature,
                trace_sequence=feature_sequence,
            ),
            _timestamp_dependency(
                kind="feature_event_time",
                artifact=artifact,
                record=witnessed_feature,
                trace_sequence=feature_sequence,
                value=witnessed_feature.event_at,
            ),
            _timestamp_dependency(
                kind="feature_received_time",
                artifact=artifact,
                record=witnessed_feature,
                trace_sequence=feature_sequence,
                value=witnessed_feature.received_at,
            ),
            _interval_dependency(
                kind="feature_source_window",
                artifact=artifact,
                record=witnessed_feature,
                key="source_window",
                trace_sequence=feature_sequence,
            ),
            _interval_dependency(
                kind="feature_lookback_window",
                artifact=artifact,
                record=witnessed_feature,
                key="lookback_window",
                trace_sequence=feature_sequence,
            ),
            _availability_dependency(
                kind="feature_availability",
                artifact=artifact,
                record=witnessed_feature,
                trace_sequence=feature_sequence,
            ),
            _record_dependency(
                kind="synthetic_label_source_record",
                artifact=artifact,
                record=witnessed_label,
                trace_sequence=label_sequence,
            ),
            _timestamp_dependency(
                kind="synthetic_label_event_time",
                artifact=artifact,
                record=witnessed_label,
                trace_sequence=label_sequence,
                value=witnessed_label.event_at,
            ),
            _timestamp_dependency(
                kind="synthetic_label_received_time",
                artifact=artifact,
                record=witnessed_label,
                trace_sequence=label_sequence,
                value=witnessed_label.received_at,
            ),
            _interval_dependency(
                kind="synthetic_label_window",
                artifact=artifact,
                record=witnessed_label,
                key="label_window",
                trace_sequence=label_sequence,
            ),
            _availability_dependency(
                kind="synthetic_label_availability",
                artifact=artifact,
                record=witnessed_label,
                trace_sequence=label_sequence,
            ),
            _interval_dependency(
                kind="purge_dependency",
                artifact=artifact,
                record=witnessed_feature,
                key="purge_dependency",
                trace_sequence=feature_sequence,
            ),
            _interval_dependency(
                kind="embargo_dependency",
                artifact=artifact,
                record=witnessed_feature,
                key="embargo_dependency",
                trace_sequence=feature_sequence,
            ),
        ]
        rows.append(
            {
                "format": SYNTHETIC_ROW_FORMAT,
                "row_id": row_id,
                "row_key": row_key,
                "dataset_id": artifact.dataset_id,
                "source_session_id": artifact.session_id,
                "decision_time_utc": _wire_timestamp(decision_at),
                "split_segment": segment,
                "synthetic_feature_value": witnessed_feature.value,
                "synthetic_label_value": witnessed_label.value,
                "label_semantics": "SYNTHETIC_FIXTURE_VALUE_NO_ECONOMIC_MEANING",
                "dependencies": dependencies,
            }
        )

    if len(reader.trace) != artifact.record_count:
        raise S2SyntheticLineageError(
            "not every source record was consumed through the witnessed reader"
        )
    _assert_complete_read_set(rows, reader.trace)
    row_ids = [row["row_id"] for row in rows]
    payload: dict[str, Any] = {
        "format": SYNTHETIC_MANIFEST_FORMAT,
        "qualification": "SYNTHETIC_ONLY_NOT_PRODUCTION_EVIDENCE",
        "dataset_id": artifact.dataset_id,
        "source_session_id": artifact.session_id,
        "source_artifact": {
            "artifact_id": artifact.artifact_id,
            "sha256": artifact.sha256,
            "record_count": artifact.record_count,
        },
        "producer_version": SYNTHETIC_PRODUCER_VERSION,
        "dependency_catalog_version": SYNTHETIC_DEPENDENCY_CATALOG_VERSION,
        "required_dependency_kinds": list(SYNTHETIC_REQUIRED_DEPENDENCY_KINDS),
        "split_plan_id": split_plan.split_plan_id,
        "split_plan_sha256": split_plan.split_hash,
        "quarantine_id": split_plan.s2_quarantine_id,
        "quarantine_record_sha256": split_plan.s2_quarantine_record_sha256,
        "rows": rows,
        "row_ids": row_ids,
        "row_ids_sha256": _sha256_bytes(canonical_json(row_ids).encode("utf-8")),
        "source_read_trace": reader.trace,
        "source_read_trace_sha256": _sha256_bytes(canonical_json(reader.trace).encode("utf-8")),
    }
    return {**payload, "manifest_sha256": _sha256_bytes(canonical_json(payload).encode("utf-8"))}


def replay_synthetic_s2_manifest(
    manifest: dict[str, Any], source_bytes: bytes, split_plan: SplitPlan
) -> dict[str, Any]:
    """Re-resolve source bytes and reproduce rows, dependencies, and manifest identity."""

    if not isinstance(manifest, dict) or "manifest_sha256" not in manifest:
        raise S2SyntheticLineageError("source-bound dependency manifest is missing")
    payload = {key: value for key, value in manifest.items() if key != "manifest_sha256"}
    if manifest.get("manifest_sha256") != _sha256_bytes(canonical_json(payload).encode("utf-8")):
        raise S2SyntheticLineageError("manifest content hash is invalid")
    expected = materialize_synthetic_s2_manifest(source_bytes, split_plan)
    if canonical_json(manifest) != canonical_json(expected):
        raise S2SyntheticLineageError(
            "manifest does not match source bytes, witnessed reads, row set, split, and quarantine"
        )
    return expected


@dataclass(frozen=True)
class SyntheticAdmissionVerdict:
    status: str
    admission_allowed: Literal[False]
    reason: str
    manifest_sha256: str | None = None


def synthetic_s2_admission_verdict(
    manifest: dict[str, Any] | None,
    source_bytes: bytes | None,
    split_plan: SplitPlan,
) -> SyntheticAdmissionVerdict:
    """Exercise a fail-closed adapter; this is not connected to trial admission."""

    if manifest is None or source_bytes is None:
        return SyntheticAdmissionVerdict(
            status="BLOCKED_UNSUPPORTED_LEGACY_S2_EVIDENCE",
            admission_allowed=False,
            reason="legacy or absent S2 evidence has no source-witnessed row dependency manifest",
        )
    try:
        verified = replay_synthetic_s2_manifest(manifest, source_bytes, split_plan)
    except (S2SyntheticLineageError, TypeError, ValueError) as exc:
        return SyntheticAdmissionVerdict(
            status="BLOCKED_UNVERIFIED_S2_LINEAGE",
            admission_allowed=False,
            reason=str(exc),
        )
    return SyntheticAdmissionVerdict(
        status="BLOCKED_SYNTHETIC_SOURCE_NOT_ADMISSIBLE",
        admission_allowed=False,
        reason=(
            "lineage replay is valid for synthetic mechanics only; the synthetic fixture cannot "
            "enter scientific trial admission"
        ),
        manifest_sha256=verified["manifest_sha256"],
    )
