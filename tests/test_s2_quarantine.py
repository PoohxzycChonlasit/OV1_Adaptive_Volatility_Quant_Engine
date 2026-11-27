from __future__ import annotations

import hashlib
import json
import unittest
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory

from pydantic import ValidationError

from ov1.research.governance import make_split_plan
from ov1.research.models import SplitFold, SplitPlan, TimeRange
from ov1.research.s2_quarantine import (
    S2_QUARANTINE_ID,
    S2_QUARANTINE_RECORD_PATH,
    S2_QUARANTINE_RECORD_SHA256,
    quarantine_record_payload,
    validate_split_dependency_ranges,
)
from tests.research_fixtures import seed_governance

ROOT = Path(__file__).resolve().parents[1]


def _range(start: str, end: str) -> TimeRange:
    return TimeRange(
        start_utc=datetime.fromisoformat(start.replace("Z", "+00:00")),
        end_utc=datetime.fromisoformat(end.replace("Z", "+00:00")),
    )


def _split(
    development: TimeRange,
    validation: TimeRange,
    locked_oos: TimeRange,
    *,
    purge: int = 0,
    embargo: int = 0,
    folds: tuple[SplitFold, ...] = (),
) -> SplitPlan:
    return make_split_plan(
        development=development,
        validation=validation,
        locked_oos=locked_oos,
        frozen_at_utc=datetime(2026, 9, 3, tzinfo=UTC),
        purge_window_seconds=purge,
        embargo_window_seconds=embargo,
        walk_forward_folds=folds,
    )


class S2QuarantineTests(unittest.TestCase):
    def _valid_ranges(self) -> tuple[TimeRange, TimeRange, TimeRange]:
        return (
            _range("2019-07-04T00:00:00Z", "2019-07-05T00:00:00Z"),
            _range("2019-07-06T00:00:00Z", "2019-07-07T00:00:00Z"),
            _range("2019-07-08T00:00:00Z", "2019-07-09T00:00:00Z"),
        )

    def test_versioned_record_matches_the_enforced_payload_hash(self) -> None:
        record = json.loads((ROOT / S2_QUARANTINE_RECORD_PATH).read_text(encoding="utf-8"))
        record_hash = record.pop("record_sha256")
        expected = quarantine_record_payload()
        canonical = json.dumps(
            expected,
            ensure_ascii=False,
            allow_nan=False,
            separators=(",", ":"),
            sort_keys=True,
        )
        self.assertEqual(record, expected)
        self.assertEqual(
            record_hash,
            hashlib.sha256(canonical.encode("utf-8")).hexdigest(),
        )
        self.assertEqual(record_hash, S2_QUARANTINE_RECORD_SHA256)
        self.assertEqual(record["quarantine_id"], S2_QUARANTINE_ID)

    def test_nonoverlapping_split_is_accepted_and_binds_policy(self) -> None:
        split = _split(*self._valid_ranges())
        self.assertEqual(split.s2_quarantine_id, S2_QUARANTINE_ID)
        self.assertEqual(split.s2_quarantine_record_sha256, S2_QUARANTINE_RECORD_SHA256)
        self.assertEqual(split.split_plan_id, f"sha256:{split.split_hash}")

    def test_development_validation_and_oos_overlap_are_rejected(self) -> None:
        cases = (
            (
                _range("2019-07-01T00:00:00Z", "2019-07-02T00:00:00Z"),
                _range("2019-07-04T00:00:00Z", "2019-07-05T00:00:00Z"),
                _range("2019-07-06T00:00:00Z", "2019-07-07T00:00:00Z"),
            ),
            (
                _range("2019-06-01T00:00:00Z", "2019-06-02T00:00:00Z"),
                _range("2019-07-01T00:00:00Z", "2019-07-02T00:00:00Z"),
                _range("2019-07-04T00:00:00Z", "2019-07-05T00:00:00Z"),
            ),
            (
                _range("2019-06-01T00:00:00Z", "2019-06-02T00:00:00Z"),
                _range("2019-06-10T00:00:00Z", "2019-06-11T00:00:00Z"),
                _range("2019-07-01T00:00:00Z", "2019-07-02T00:00:00Z"),
            ),
        )
        for ranges in cases:
            with (
                self.subTest(ranges=ranges),
                self.assertRaisesRegex(ValidationError, "quarantined S2 interval"),
            ):
                _split(*ranges)

    def test_walk_forward_fold_overlap_is_rejected(self) -> None:
        valid = self._valid_ranges()
        fold = SplitFold(
            fold_id="quarantined-fold",
            development=_range("2019-07-01T00:00:00Z", "2019-07-01T12:00:00Z"),
            validation=_range("2019-07-01T12:00:00Z", "2019-07-02T00:00:00Z"),
        )
        with self.assertRaisesRegex(ValidationError, "quarantined S2 interval"):
            _split(*valid, folds=(fold,))

    def test_declared_source_lookback_and_embargo_overlaps_are_rejected(self) -> None:
        ranges = (
            _range("2019-07-03T00:00:01Z", "2019-07-03T00:02:00Z"),
            _range("2019-07-03T01:00:00Z", "2019-07-03T02:00:00Z"),
            _range("2019-07-04T00:00:00Z", "2019-07-05T00:00:00Z"),
        )
        with self.assertRaisesRegex(ValidationError, "quarantined S2 interval"):
            _split(*ranges, purge=2)
        with self.assertRaisesRegex(ValidationError, "quarantined S2 interval"):
            _split(*ranges, embargo=2)

    def test_terminal_label_horizon_overlap_is_rejected(self) -> None:
        ranges = (
            _range("2019-06-28T00:00:00Z", "2019-06-29T02:00:00Z"),
            _range("2019-07-04T00:00:00Z", "2019-07-05T00:00:00Z"),
            _range("2019-07-06T00:00:00Z", "2019-07-07T00:00:00Z"),
        )
        with self.assertRaisesRegex(ValidationError, "quarantined S2 interval"):
            _split(*ranges)

    def test_missing_or_invalid_quarantine_binding_is_rejected(self) -> None:
        split = _split(*self._valid_ranges())
        missing = split.model_dump(mode="python")
        missing.pop("s2_quarantine_record_sha256")
        with self.assertRaises(ValidationError):
            SplitPlan.model_validate(missing)

        invalid = split.model_dump(mode="python")
        invalid["s2_quarantine_record_sha256"] = "0" * 64
        with self.assertRaisesRegex(ValidationError, "hash is missing or invalid"):
            SplitPlan.model_validate(invalid)

        wrong_id = split.model_dump(mode="python")
        wrong_id["s2_quarantine_id"] = "other-quarantine"
        with self.assertRaisesRegex(ValidationError, "bind the current S2 engineering quarantine"):
            SplitPlan.model_validate(wrong_id)

    def test_ledger_revalidates_a_split_copy_before_freezing(self) -> None:
        split = _split(*self._valid_ranges())
        with TemporaryDirectory() as directory:
            governance, *_ = seed_governance(Path(directory) / "ledger.jsonl", split=split)
            forged = split.model_copy(
                update={
                    "development": _range("2019-07-01T00:00:00Z", "2019-07-02T00:00:00Z"),
                    "frozen_at_utc": datetime(2026, 9, 20, tzinfo=UTC),
                }
            )
            forged = forged.model_copy(update={"split_plan_id": f"sha256:{forged.split_hash}"})
            with self.assertRaisesRegex(ValidationError, "quarantined S2 interval"):
                governance.freeze_split(forged)

    def test_unknown_or_invalid_dependency_bounds_fail_closed(self) -> None:
        with self.assertRaises(TypeError):
            make_split_plan(
                development=self._valid_ranges()[0],
                validation=self._valid_ranges()[1],
                locked_oos=self._valid_ranges()[2],
                frozen_at_utc=datetime(2026, 9, 3, tzinfo=UTC),
            )

        intervals = ((datetime(2019, 7, 4, tzinfo=UTC), datetime(2019, 7, 5, tzinfo=UTC)),)
        with self.assertRaisesRegex(ValueError, "purge_window_seconds must be a known"):
            validate_split_dependency_ranges(
                intervals,
                purge_window_seconds=-1,
                embargo_window_seconds=0,
            )
        with self.assertRaisesRegex(ValueError, "cannot be determined"):
            validate_split_dependency_ranges(
                ((None, datetime(2019, 7, 5, tzinfo=UTC)),),  # type: ignore[arg-type]
                purge_window_seconds=0,
                embargo_window_seconds=0,
            )


if __name__ == "__main__":
    unittest.main()
