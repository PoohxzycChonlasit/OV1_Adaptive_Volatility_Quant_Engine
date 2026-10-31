from __future__ import annotations

import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from ov1.market import normalize as normalize_module
from ov1.market.normalize import ReplaySourceBuildProgress, VerifiedReplaySession
from ov1.market.storage import CaptureIntegrityError, CaptureSessionWriter

_METHODS = ("public/test",)


def _sealed_synthetic_source(root: Path, session_id: str, event_count: int = 4) -> Path:
    writer = CaptureSessionWriter(
        root,
        session_id=session_id,
        capture_config_hash="a" * 64,
        capture_software_commit="synthetic-source-build-test",
        source_methods=_METHODS,
        max_chunk_bytes=64 * 1024,
    )
    for index in range(event_count):
        writer.append_lifecycle(
            "BOUNDED_SOURCE_BUILD_FIXTURE",
            details={"index": index, "fixture": True},
        )
    writer.stop()
    writer.seal()
    return writer.directory


def _assert_monotonic_progress(
    progress: list[ReplaySourceBuildProgress],
) -> None:
    assert progress
    assert [item.checkpoint_sequence for item in progress] == list(
        range(1, len(progress) + 1)
    )
    fields = (
        "source_bytes_read",
        "source_record_visits",
        "normalized_records_emitted",
        "spool_bytes_written",
    )
    for field in fields:
        values = [getattr(item, field) for item in progress]
        assert values == sorted(values), field


def test_fast_synthetic_source_build_publishes_typed_checkpoints(tmp_path: Path) -> None:
    source = _sealed_synthetic_source(tmp_path, "source-build-fast-0001")
    progress: list[ReplaySourceBuildProgress] = []

    replay = VerifiedReplaySession.from_directory_with_progress(source, progress.append)

    assert replay.final_arrival_sequence > 0
    _assert_monotonic_progress(progress)
    assert progress[0].phase == "SOURCE_METADATA"
    assert progress[-1].phase == "SOURCE_BUILD_COMPLETE"
    assert progress[-1].source_record_visits >= replay.final_arrival_sequence * 2
    assert progress[-1].spool_bytes_written > 0


def test_slow_healthy_bounded_source_build_keeps_checkpoints_fresh(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = _sealed_synthetic_source(
        tmp_path,
        "source-build-slow-0001",
        event_count=30,
    )
    original_iter = normalize_module.iter_normalized_records
    per_record_delay_seconds = 0.55

    def slow_but_healthy(
        *args: Any, **kwargs: Any
    ) -> Any:
        time.sleep(per_record_delay_seconds)
        yield from original_iter(*args, **kwargs)

    monkeypatch.setattr(normalize_module, "iter_normalized_records", slow_but_healthy)
    observed_at: list[float] = []
    progress: list[ReplaySourceBuildProgress] = []

    def record_checkpoint(checkpoint: ReplaySourceBuildProgress) -> None:
        observed_at.append(time.monotonic())
        progress.append(checkpoint)

    started = time.monotonic()
    replay = VerifiedReplaySession.from_directory_with_progress(source, record_checkpoint)
    elapsed = time.monotonic() - started

    assert replay.final_arrival_sequence > 30
    assert elapsed > 15.0
    _assert_monotonic_progress(progress)
    assert len(progress) >= 8
    assert max(
        later - earlier
        for earlier, later in zip(observed_at, observed_at[1:], strict=False)
    ) < 15.0
    assert progress[-1].phase == "SOURCE_BUILD_COMPLETE"
    assert progress[-1].normalized_records_emitted > 0


def test_synthetic_source_io_exception_fails_closed_after_progress(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = _sealed_synthetic_source(tmp_path, "source-build-io-error-0001")
    progress: list[ReplaySourceBuildProgress] = []
    original_iter: Callable[..., Any] = normalize_module._iter_verified_raw_records

    def fail_during_spool_source(*args: Any, **kwargs: Any) -> Any:
        callback = kwargs.get("progress_callback")
        if callback is not None:
            callback("synthetic-chunk.jsonl", 128, 1)
        raise OSError("synthetic source-device read failure")
        yield from original_iter(*args, **kwargs)

    monkeypatch.setattr(
        normalize_module,
        "_iter_verified_raw_records",
        fail_during_spool_source,
    )

    with pytest.raises(CaptureIntegrityError, match="cannot stream verified replay source"):
        VerifiedReplaySession.from_directory_with_progress(source, progress.append)

    assert progress
    assert progress[-1].phase == "SOURCE_METADATA" or progress[-1].phase == "SOURCE_VERIFY"
