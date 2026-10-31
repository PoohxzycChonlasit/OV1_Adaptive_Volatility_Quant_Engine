from __future__ import annotations

import copy
import hashlib
from datetime import UTC, datetime
from typing import Any

import pytest

from ov1.research.governance import make_split_plan
from ov1.research.models import TimeRange
from ov1.research.s2_quarantine import S2_QUARANTINE_END_UTC, S2_QUARANTINE_START_UTC
from ov1.research.s2_row_lineage import (
    SYNTHETIC_SOURCE_FORMAT,
    S2SyntheticLineageError,
    canonical_json,
    materialize_synthetic_s2_manifest,
    replay_synthetic_s2_manifest,
    synthetic_s2_admission_verdict,
)


def _time(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def _range(start: str, end: str) -> TimeRange:
    return TimeRange(start_utc=_time(start), end_utc=_time(end))


def _split_for_decision() -> Any:
    return make_split_plan(
        development=_range("2020-01-01T00:00:00Z", "2020-02-01T00:00:00Z"),
        validation=_range("2020-02-02T00:00:00Z", "2020-03-01T00:00:00Z"),
        locked_oos=_range("2020-03-02T00:00:00Z", "2020-04-01T00:00:00Z"),
        frozen_at_utc=datetime(2026, 10, 19, tzinfo=UTC),
        purge_window_seconds=0,
        embargo_window_seconds=0,
    )


def _split_before_quarantine() -> Any:
    return make_split_plan(
        development=_range("2019-06-01T00:00:00Z", "2019-06-02T00:00:00Z"),
        validation=_range("2019-06-03T00:00:00Z", "2019-06-04T00:00:00Z"),
        locked_oos=_range("2019-06-05T00:00:00Z", "2019-06-06T00:00:00Z"),
        frozen_at_utc=datetime(2026, 10, 19, tzinfo=UTC),
        purge_window_seconds=0,
        embargo_window_seconds=0,
    )


def _feature(**updates: Any) -> dict[str, Any]:
    value: dict[str, Any] = {
        "record_id": "fixture-feature-1",
        "row_key": "fixture-row-1",
        "record_kind": "synthetic_feature",
        "decision_time_utc": "2020-01-15T12:01:00Z",
        "event_time_utc": "2020-01-15T12:00:00Z",
        "received_time_utc": "2020-01-15T12:00:05Z",
        "available_time_utc": "2020-01-15T12:00:10Z",
        "synthetic_value": "1.25",
        "source_window": {
            "start_utc": "2020-01-15T11:59:00Z",
            "end_utc": "2020-01-15T12:00:00Z",
        },
        "lookback_window": {
            "start_utc": "2020-01-15T11:58:00Z",
            "end_utc": "2020-01-15T11:59:59Z",
        },
        "purge_dependency": {
            "start_utc": "2020-01-15T11:57:00Z",
            "end_utc": "2020-01-15T11:58:00Z",
        },
        "embargo_dependency": {
            "start_utc": "2020-01-15T12:01:00Z",
            "end_utc": "2020-01-15T12:02:00Z",
        },
    }
    value.update(updates)
    return value


def _label(**updates: Any) -> dict[str, Any]:
    value: dict[str, Any] = {
        "record_id": "fixture-label-1",
        "row_key": "fixture-row-1",
        "record_kind": "synthetic_label",
        "decision_time_utc": "2020-01-15T12:01:00Z",
        "event_time_utc": "2020-01-15T13:00:00Z",
        "received_time_utc": "2020-01-15T13:02:00Z",
        "available_time_utc": "2020-01-15T13:05:00Z",
        "synthetic_value": "-0.5",
        "label_window": {
            "start_utc": "2020-01-15T12:01:00Z",
            "end_utc": "2020-01-15T13:00:00Z",
        },
    }
    value.update(updates)
    return value


def _source_bytes(
    feature: dict[str, Any] | None = None,
    label: dict[str, Any] | None = None,
    extra_records: tuple[dict[str, Any], ...] = (),
) -> bytes:
    records = [feature or _feature(), label or _label(), *extra_records]
    envelope = {"format": SYNTHETIC_SOURCE_FORMAT, "records": records}
    return (canonical_json(envelope) + "\n").encode("utf-8")


def _resign(manifest: dict[str, Any]) -> dict[str, Any]:
    payload = {key: value for key, value in manifest.items() if key != "manifest_sha256"}
    manifest["manifest_sha256"] = hashlib.sha256(
        canonical_json(payload).encode("utf-8")
    ).hexdigest()
    return manifest


def test_source_witnessed_rows_manifest_and_replay_are_deterministic() -> None:
    source = _source_bytes()
    split = _split_for_decision()
    first = materialize_synthetic_s2_manifest(source, split)
    second = materialize_synthetic_s2_manifest(source, split)

    assert first == second
    assert canonical_json(first) == canonical_json(second)
    assert len(first["rows"]) == 1
    assert first["row_ids"] == [row["row_id"] for row in first["rows"]]
    assert [entry["record_kind"] for entry in first["source_read_trace"]] == [
        "synthetic_feature",
        "synthetic_label",
    ]
    assert first["rows"][0]["synthetic_feature_value"] == "1.25"
    assert first["rows"][0]["synthetic_label_value"] == "-0.5"
    assert first["rows"][0]["label_semantics"] == "SYNTHETIC_FIXTURE_VALUE_NO_ECONOMIC_MEANING"
    assert replay_synthetic_s2_manifest(first, source, split) == first


def test_every_required_row_dependency_binds_to_the_witnessed_source_reads() -> None:
    manifest = materialize_synthetic_s2_manifest(_source_bytes(), _split_for_decision())
    row = manifest["rows"][0]
    trace_by_sequence = {item["sequence"]: item for item in manifest["source_read_trace"]}

    assert len(row["dependencies"]) == len(manifest["required_dependency_kinds"])
    assert [item["kind"] for item in row["dependencies"]] == manifest["required_dependency_kinds"]
    for dependency in row["dependencies"]:
        assert dependency["artifact_id"] == manifest["source_artifact"]["artifact_id"]
        assert dependency["artifact_sha256"] == manifest["source_artifact"]["sha256"]
        assert (
            dependency["source_record_id"]
            == trace_by_sequence[dependency["trace_sequence"]]["record_id"]
        )
        assert (
            dependency["source_record_sha256"]
            == trace_by_sequence[dependency["trace_sequence"]]["record_sha256"]
        )
    assert (
        manifest["source_read_trace_sha256"]
        == hashlib.sha256(canonical_json(manifest["source_read_trace"]).encode("utf-8")).hexdigest()
    )
    assert (
        manifest["row_ids_sha256"]
        == hashlib.sha256(canonical_json(manifest["row_ids"]).encode("utf-8")).hexdigest()
    )


@pytest.mark.parametrize(
    ("field", "value", "split_factory"),
    [
        (
            "source_window",
            {"start_utc": "2019-07-01T00:00:00Z", "end_utc": "2019-07-02T00:00:00Z"},
            _split_for_decision,
        ),
        (
            "lookback_window",
            {"start_utc": "2019-07-01T00:00:00Z", "end_utc": "2019-07-02T00:00:00Z"},
            _split_for_decision,
        ),
        (
            "feature_event_time",
            "2019-07-01T00:00:00Z",
            _split_for_decision,
        ),
        (
            "feature_received_time",
            "2019-07-01T00:00:00Z",
            _split_for_decision,
        ),
        (
            "feature_availability",
            "2019-07-01T00:00:00Z",
            _split_for_decision,
        ),
        (
            "purge_dependency",
            {"start_utc": "2019-07-01T00:00:00Z", "end_utc": "2019-07-02T00:00:00Z"},
            _split_for_decision,
        ),
        (
            "embargo_dependency",
            {"start_utc": "2019-07-01T00:00:00Z", "end_utc": "2019-07-02T00:00:00Z"},
            _split_for_decision,
        ),
        (
            "label_window",
            {"start_utc": "2019-06-01T00:00:00Z", "end_utc": "2019-07-01T00:00:00Z"},
            _split_before_quarantine,
        ),
        (
            "label_event_time",
            "2019-07-01T00:00:00Z",
            _split_before_quarantine,
        ),
        (
            "label_received_time",
            "2019-07-01T00:00:00Z",
            _split_before_quarantine,
        ),
        (
            "label_availability",
            "2019-07-01T00:00:00Z",
            _split_before_quarantine,
        ),
    ],
)
def test_each_dependency_class_rejects_quarantine_overlap(
    field: str, value: Any, split_factory: Any
) -> None:
    feature = _feature()
    label = _label()
    if field == "feature_event_time":
        feature["event_time_utc"] = value
    elif field == "feature_received_time":
        feature["received_time_utc"] = value
    elif field == "feature_availability":
        feature["event_time_utc"] = "2019-06-29T00:00:00Z"
        feature["received_time_utc"] = "2019-06-29T00:00:00Z"
        feature["available_time_utc"] = value
    elif field in {"source_window", "lookback_window", "purge_dependency", "embargo_dependency"}:
        feature[field] = value
    elif field in {
        "label_window",
        "label_event_time",
        "label_received_time",
        "label_availability",
    }:
        feature = _feature(
            decision_time_utc="2019-06-01T00:00:00Z",
            event_time_utc="2019-06-01T00:00:00Z",
            received_time_utc="2019-06-01T00:00:00Z",
            available_time_utc="2019-06-01T00:00:00Z",
            source_window={
                "start_utc": "2019-05-31T23:00:00Z",
                "end_utc": "2019-06-01T00:00:00Z",
            },
            lookback_window={
                "start_utc": "2019-05-31T22:00:00Z",
                "end_utc": "2019-05-31T23:00:00Z",
            },
        )
        label = _label(
            decision_time_utc="2019-06-01T00:00:00Z",
            event_time_utc=(value if field == "label_event_time" else "2019-06-01T00:00:00Z"),
            received_time_utc="2019-06-02T00:00:00Z",
            available_time_utc=(value if field == "label_availability" else "2019-07-03T00:00:00Z"),
            label_window=(
                value
                if field == "label_window"
                else {"start_utc": "2019-06-01T00:00:00Z", "end_utc": "2019-06-02T00:00:00Z"}
            ),
        )
        if field == "label_received_time":
            label["received_time_utc"] = value
        elif field == "label_availability":
            label["available_time_utc"] = value
    else:
        label["available_time_utc"] = value

    with pytest.raises(S2SyntheticLineageError, match="quarantine"):
        materialize_synthetic_s2_manifest(_source_bytes(feature, label), split_factory())


def test_half_open_quarantine_boundaries_accept_end_equality() -> None:
    feature = _feature(
        event_time_utc="2019-07-03T00:00:00Z",
        received_time_utc="2019-07-03T00:00:00Z",
        available_time_utc="2019-07-03T00:00:00Z",
        source_window={
            "start_utc": "2019-06-29T23:00:00Z",
            "end_utc": "2019-06-30T00:00:00Z",
        },
    )
    label = _label()
    manifest = materialize_synthetic_s2_manifest(
        _source_bytes(feature, label), _split_for_decision()
    )
    dependencies = {item["kind"]: item for item in manifest["rows"][0]["dependencies"]}
    assert dependencies["feature_source_window"]["interval"]["end_utc"].startswith(
        S2_QUARANTINE_START_UTC.strftime("%Y-%m-%dT%H:%M:%S")
    )
    assert dependencies["feature_availability"]["available_time_utc"].startswith(
        S2_QUARANTINE_END_UTC.strftime("%Y-%m-%dT%H:%M:%S")
    )


def test_missing_source_record_and_duplicate_row_role_fail_closed() -> None:
    envelope = {"format": SYNTHETIC_SOURCE_FORMAT, "records": [_feature()]}
    missing_label = (canonical_json(envelope) + "\n").encode("utf-8")
    with pytest.raises(S2SyntheticLineageError, match="one feature and one synthetic label"):
        materialize_synthetic_s2_manifest(missing_label, _split_for_decision())

    duplicate_feature = _feature(record_id="fixture-feature-2")
    with pytest.raises(S2SyntheticLineageError, match="duplicate row identity"):
        materialize_synthetic_s2_manifest(
            _source_bytes(extra_records=(duplicate_feature,)), _split_for_decision()
        )


def test_malformed_bounds_unknown_fields_and_noncausal_inputs_fail_closed() -> None:
    with pytest.raises(S2SyntheticLineageError, match="positive half-open interval"):
        materialize_synthetic_s2_manifest(
            _source_bytes(
                _feature(
                    source_window={
                        "start_utc": "2020-01-15T12:00:00Z",
                        "end_utc": "2020-01-15T12:00:00Z",
                    }
                )
            ),
            _split_for_decision(),
        )

    with pytest.raises(S2SyntheticLineageError, match="incomplete or undeclared"):
        materialize_synthetic_s2_manifest(
            _source_bytes(_feature(unexpected_claim=True)), _split_for_decision()
        )

    with pytest.raises(S2SyntheticLineageError, match="not causal"):
        materialize_synthetic_s2_manifest(
            _source_bytes(_feature(available_time_utc="2020-01-15T12:02:00Z")),
            _split_for_decision(),
        )

    with pytest.raises(S2SyntheticLineageError, match="not causal"):
        materialize_synthetic_s2_manifest(
            _source_bytes(
                _feature(
                    received_time_utc="2020-01-15T12:01:01Z",
                    available_time_utc="2020-01-15T12:01:02Z",
                )
            ),
            _split_for_decision(),
        )

    with pytest.raises(S2SyntheticLineageError, match="cannot follow explicit availability"):
        materialize_synthetic_s2_manifest(
            _source_bytes(_feature(received_time_utc="2020-01-15T12:00:11Z")),
            _split_for_decision(),
        )

    with pytest.raises(S2SyntheticLineageError, match="cannot follow explicit availability"):
        materialize_synthetic_s2_manifest(
            _source_bytes(_feature(), _label(received_time_utc="2020-01-15T13:06:00Z")),
            _split_for_decision(),
        )


@pytest.mark.parametrize(
    "tamper",
    [
        "extra_read",
        "forged_source",
        "wrong_artifact_hash",
        "missing_dependency",
        "unknown_dependency",
        "duplicate_row_id",
        "missing_quarantine",
        "tampered_quarantine",
        "wrong_dataset_id",
        "wrong_split_id",
    ],
)
def test_manifest_tampering_or_binding_mismatch_is_rejected(tamper: str) -> None:
    split = _split_for_decision()
    source = _source_bytes()
    manifest = copy.deepcopy(materialize_synthetic_s2_manifest(source, split))
    if tamper == "extra_read":
        manifest["source_read_trace"].append(copy.deepcopy(manifest["source_read_trace"][0]))
        manifest["source_read_trace_sha256"] = hashlib.sha256(
            canonical_json(manifest["source_read_trace"]).encode("utf-8")
        ).hexdigest()
    elif tamper == "forged_source":
        manifest["rows"][0]["dependencies"][0]["artifact_id"] = "sha256:" + "f" * 64
    elif tamper == "wrong_artifact_hash":
        manifest["source_artifact"]["sha256"] = "0" * 64
    elif tamper == "missing_dependency":
        manifest["rows"][0]["dependencies"].pop(5)
    elif tamper == "unknown_dependency":
        manifest["rows"][0]["dependencies"][0]["kind"] = "unknown_required_class"
    elif tamper == "duplicate_row_id":
        manifest["row_ids"].append(manifest["row_ids"][0])
    elif tamper == "missing_quarantine":
        del manifest["quarantine_id"]
    elif tamper == "tampered_quarantine":
        manifest["quarantine_record_sha256"] = "0" * 64
    elif tamper == "wrong_dataset_id":
        manifest["dataset_id"] = "sha256:" + "f" * 64
    else:
        manifest["split_plan_id"] = "sha256:" + "f" * 64
    _resign(manifest)

    with pytest.raises(S2SyntheticLineageError):
        replay_synthetic_s2_manifest(manifest, source, split)


def test_tampered_source_bytes_and_different_split_cannot_replay() -> None:
    split = _split_for_decision()
    source = _source_bytes()
    manifest = materialize_synthetic_s2_manifest(source, split)
    changed_source = _source_bytes(_feature(synthetic_value="1.26"), _label())
    with pytest.raises(S2SyntheticLineageError, match="does not match source bytes"):
        replay_synthetic_s2_manifest(manifest, changed_source, split)

    other_split = make_split_plan(
        development=_range("2020-01-01T00:00:00Z", "2020-02-02T00:00:00Z"),
        validation=_range("2020-02-03T00:00:00Z", "2020-03-02T00:00:00Z"),
        locked_oos=_range("2020-03-03T00:00:00Z", "2020-04-02T00:00:00Z"),
        frozen_at_utc=datetime(2026, 10, 19, tzinfo=UTC),
        purge_window_seconds=0,
        embargo_window_seconds=0,
    )
    with pytest.raises(S2SyntheticLineageError, match="does not match source bytes"):
        replay_synthetic_s2_manifest(manifest, source, other_split)


def test_synthetic_and_legacy_evidence_never_receive_admission() -> None:
    split = _split_for_decision()
    source = _source_bytes()
    manifest = materialize_synthetic_s2_manifest(source, split)
    valid_synthetic = synthetic_s2_admission_verdict(manifest, source, split)
    unsupported_legacy = synthetic_s2_admission_verdict(None, None, split)

    assert valid_synthetic.admission_allowed is False
    assert valid_synthetic.status == "BLOCKED_SYNTHETIC_SOURCE_NOT_ADMISSIBLE"
    assert unsupported_legacy.admission_allowed is False
    assert unsupported_legacy.status == "BLOCKED_UNSUPPORTED_LEGACY_S2_EVIDENCE"


def test_modified_artifact_bytes_are_rejected_when_manifest_hash_is_not_rebound() -> None:
    split = _split_for_decision()
    source = _source_bytes()
    manifest = materialize_synthetic_s2_manifest(source, split)
    with pytest.raises(S2SyntheticLineageError, match="canonical JSON"):
        replay_synthetic_s2_manifest(manifest, source + b" ", split)
