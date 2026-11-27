"""Versioned engineering-only source-date exclusion for future split plans."""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime, timedelta
from typing import Any, cast

S2_QUARANTINE_ID = "ov1-s2-engineering-tardis-deribit-btc-perpetual-2019-07-01-v1"
S2_QUARANTINE_RECORD_PATH = "docs/research/OV1_S2_ENGINEERING_DATA_QUARANTINE_V1.json"

_RECORD_PAYLOAD: dict[str, Any] = {
    "quarantine_id": S2_QUARANTINE_ID,
    "version": 1,
    "record_status": "IMPLEMENTED_LOCAL_NOT_COMMITTED",
    "owner_authorization": {
        "mission_id": "OV1_ENGINEERING_QUARANTINE_DATA_BATCH_010",
        "decision": (
            "Explicit owner approval of Option A: engineering-only historical data "
            "permanently excluded from all future S2 scientific partitions."
        ),
        "provenance_limit": (
            "Authorization is present in the task instruction; this record is not a "
            "signed or cryptographically authenticated owner receipt."
        ),
    },
    "purpose": "Engineering-only parser, order-book reconstruction, and data-quality diagnostics.",
    "no_alpha_use": True,
    "source_candidate": {
        "provider": "Tardis.dev",
        "venue": "Deribit",
        "symbol": "BTC-PERPETUAL",
        "data_types": ["book_snapshot_25", "incremental_book_L2"],
        "utc_date": "2019-07-01",
        "sample_url_templates": [
            "https://datasets.tardis.dev/v1/deribit/book_snapshot_25/2019/07/01/BTC-PERPETUAL.csv.gz",
            "https://datasets.tardis.dev/v1/deribit/incremental_book_L2/2019/07/01/BTC-PERPETUAL.csv.gz",
        ],
        "official_source_documentation": [
            "https://docs.tardis.dev/historical-data-details/deribit",
            "https://docs.tardis.dev/downloadable-csv-files/api",
        ],
        "data_downloaded": False,
        "artifact_hashes": [],
    },
    "selection_rule": (
        "Select the earliest first-of-month date explicitly listed by the official "
        "Deribit historical-data page for the chosen public order-book sample types. "
        "The page lists both book_snapshot_25 and incremental_book_L2 for "
        "BTC-PERPETUAL on 2019-07-01. This is a documented sample date, not a claim "
        "that it is the earliest date in the provider's complete archive."
    ),
    "s2_qualification": (
        "NON_S2_ENGINEERING_SAMPLE; BTC-PERPETUAL is not substituted for BTC_USDC S2 evidence."
    ),
    "source_partition": {
        "boundary_field": "local_timestamp",
        "timezone": "UTC",
        "start_utc": "2019-07-01T00:00:00Z",
        "end_utc_exclusive": "2019-07-02T00:00:00Z",
        "provider_boundary": (
            "Tardis documents daily CSV files partitioned by local_timestamp "
            "(message arrival time); exchange event timestamps may differ and must "
            "remain attached to each row."
        ),
    },
    "s2_excluded_intervals": [
        {
            "start_utc": "2019-06-30T00:00:00Z",
            "end_utc_exclusive": "2019-07-03T00:00:00Z",
            "scope": [
                "development",
                "validation",
                "locked_oos",
                "walk_forward_folds",
                "trial_and_model_selection_inputs",
                "economic_promotion_datasets",
            ],
            "rationale": (
                "Covers the entire provider source day plus the preceding and "
                "following UTC calendar days. It therefore contains the 09:00 UTC "
                "S2 decision day 2019-07-01, the 08:00 UTC D+1 terminal window through "
                "2019-07-02, and the prior decision day whose D+1 terminal window "
                "reaches the source day. The whole adjacent dates conservatively cover "
                "daily-file/event-time boundary ambiguity."
            ),
        }
    ],
    "split_enforcement": {
        "acceptance_paths": [
            "SplitPlan model validation during direct construction and ledger-event parsing/replay",
            "governance.make_split_plan",
            "ResearchGovernance.freeze_split via the validated SplitPlan contract",
        ],
        "plan_binding": (
            "The quarantine ID and payload SHA-256 are required SplitPlan fields and "
            "are included in split_hash."
        ),
        "ranges_checked": [
            "development",
            "validation",
            "locked_oos",
            "each walk-forward development and validation fold",
        ],
        "dependency_expansion": (
            "Expand each split range by its declared purge and embargo bounds on both "
            "sides, and by the fixed 82,800-second S2 decision-to-terminal horizon on "
            "the right. Reject half-open interval intersections with the quarantined "
            "S2 interval."
        ),
        "unknown_or_invalid_bounds": (
            "Missing, negative, invalid, or unrepresentable bounds reject split "
            "construction. Canonical row-level source, label, and availability "
            "dependencies must still be proven before S2 split registration; "
            "unresolved dependencies remain blocked."
        ),
    },
    "data_access_limitations": [
        "No sample file has been requested or inspected.",
        (
            "This record does not verify actual source response size, schema, timestamp "
            "extrema, or gzip integrity."
        ),
        (
            "The documented sample is generic BTC-PERPETUAL engineering data and cannot "
            "qualify BTC_USDC S2 source coverage or outcomes."
        ),
    ],
    "created_at_utc": "2026-10-19T13:05:54Z",
    "verified_at_utc": "2026-10-19T13:12:04Z",
    "verification": {
        "focused_pytest": (
            "PASSED: tests/test_s2_quarantine.py, tests/test_research_governance.py, "
            "tests/test_derivative_multi_session_materialization.py"
        ),
        "ruff_check": "PASSED on all changed Python files",
        "ruff_format_check": "PASSED on all changed Python files",
        "mypy": "PASSED on src/ov1/research/s2_quarantine.py, models.py, governance.py",
        "governance_schema_parity": "PASSED in tests/test_research_governance.py",
        "sample_data_requests": 0,
    },
}


def quarantine_record_payload() -> dict[str, Any]:
    """Return a fresh copy of the canonical payload hashed by every split plan."""

    return cast(dict[str, Any], json.loads(json.dumps(_RECORD_PAYLOAD)))


def _canonical_json(value: Any) -> str:
    return json.dumps(
        value,
        ensure_ascii=False,
        allow_nan=False,
        separators=(",", ":"),
        sort_keys=True,
    )


S2_QUARANTINE_RECORD_SHA256 = hashlib.sha256(
    _canonical_json(_RECORD_PAYLOAD).encode("utf-8")
).hexdigest()
S2_QUARANTINE_START_UTC = datetime(2019, 6, 30, tzinfo=UTC)
S2_QUARANTINE_END_UTC = datetime(2019, 7, 3, tzinfo=UTC)
S2_TERMINAL_HORIZON_SECONDS = 82_800


def validate_split_dependency_ranges(
    ranges: tuple[tuple[datetime, datetime], ...],
    *,
    purge_window_seconds: int,
    embargo_window_seconds: int,
) -> None:
    """Reject split or declared dependency windows touching the S2 quarantine."""

    for name, value in (
        ("purge_window_seconds", purge_window_seconds),
        ("embargo_window_seconds", embargo_window_seconds),
    ):
        if type(value) is not int or value < 0:
            raise ValueError(f"{name} must be a known non-negative integer")

    dependency_margin = timedelta(seconds=purge_window_seconds + embargo_window_seconds)
    terminal_horizon = timedelta(seconds=S2_TERMINAL_HORIZON_SECONDS, microseconds=1)
    for start_utc, end_utc in ranges:
        if (
            not isinstance(start_utc, datetime)
            or not isinstance(end_utc, datetime)
            or start_utc.tzinfo is None
            or end_utc.tzinfo is None
            or start_utc.utcoffset() != timedelta(0)
            or end_utc.utcoffset() != timedelta(0)
            or start_utc >= end_utc
        ):
            raise ValueError("split dependency interval is missing or cannot be determined")

        expanded_start = start_utc - dependency_margin
        expanded_end = end_utc + dependency_margin + terminal_horizon
        if expanded_start < S2_QUARANTINE_END_UTC and expanded_end > S2_QUARANTINE_START_UTC:
            raise ValueError(
                f"split dependency interval intersects quarantined S2 interval: {S2_QUARANTINE_ID}"
            )
