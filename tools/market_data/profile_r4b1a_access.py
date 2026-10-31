"""Profile R4B1A downstream diagnostics on one set of authenticated views.

This task-local profiler reuses the pinned R4 spool through the R4A verification
adapter.  It never publishes a spool or opens a network connection.  With the
default mode it keeps one verified replay issuer and its views alive while the
qualification harness is repaired, so before/after results use the same exact
authoritative view objects.
"""

from __future__ import annotations

import argparse
import ctypes
import hashlib
import importlib
import json
import os
import threading
import time
from ctypes import wintypes
from pathlib import Path
from typing import Any

from ov1.market import normalize as normalize_module
from ov1.market.normalize import VerifiedReplaySession
from ov1.market.replay_spool import _VerifiedReplaySource
from tools.market_data.profile_r4a_throughput import (
    EXPECTED_SOURCE_IDENTITY,
    EXPECTED_SPOOL_MANIFEST_SHA256,
    PREFIXES,
    SOURCE,
    SPOOL,
    _clear_source_caches,
    _ExistingSpoolBuilder,
    _read_receipt,
    _ReadProbe,
    _ReplayMetrics,
    _source_hashes,
)
from tools.market_data.r4a_progress import DurableProgressJournal

ROOT = Path(__file__).resolve().parents[2]
EVIDENCE = ROOT / "evidence/OV1-001/R4B1A_DOWNSTREAM_DIAGNOSTIC_ACCESS"
JOURNAL_PATH = EVIDENCE / "access-profile-progress.jsonl"
REPORT_PATH = EVIDENCE / "timing-and-output-equivalence.json"
LABELS = (
    "COMMON",
    "Q",
    "P_STAR",
    "EXECUTION_000F",
)


class _ProcessMemoryCounters(ctypes.Structure):
    _fields_ = (
        ("cb", wintypes.DWORD),
        ("PageFaultCount", wintypes.DWORD),
        ("PeakWorkingSetSize", ctypes.c_size_t),
        ("WorkingSetSize", ctypes.c_size_t),
        ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
        ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
        ("PagefileUsage", ctypes.c_size_t),
        ("PeakPagefileUsage", ctypes.c_size_t),
    )


_KERNEL32 = ctypes.WinDLL("Kernel32.dll")
_PSAPI = ctypes.WinDLL("Psapi.dll")
_KERNEL32.GetCurrentProcess.restype = wintypes.HANDLE
_PSAPI.GetProcessMemoryInfo.argtypes = (
    wintypes.HANDLE,
    ctypes.POINTER(_ProcessMemoryCounters),
    wintypes.DWORD,
)
_PSAPI.GetProcessMemoryInfo.restype = wintypes.BOOL


def _current_rss_bytes() -> int:
    counters = _ProcessMemoryCounters()
    counters.cb = ctypes.sizeof(counters)
    if not _PSAPI.GetProcessMemoryInfo(
        _KERNEL32.GetCurrentProcess(), ctypes.byref(counters), counters.cb
    ):
        raise ctypes.WinError()
    return int(counters.WorkingSetSize)


def _atomic_json(path: Path, value: dict[str, Any]) -> None:
    temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    encoded = json.dumps(value, sort_keys=True, indent=2, allow_nan=False) + "\n"
    with temporary.open("x", encoding="utf-8", newline="\n") as stream:
        stream.write(encoded)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temporary, path)


def _canonical(value: Any) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")


class _RssSampler:
    def __init__(self) -> None:
        self.peak = _current_rss_bytes()
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._sample, daemon=True)

    def _sample(self) -> None:
        while not self._stop.wait(0.05):
            self.peak = max(self.peak, _current_rss_bytes())

    def __enter__(self) -> _RssSampler:
        self._thread.start()
        return self

    def __exit__(self, *_exc: object) -> None:
        self._stop.set()
        self._thread.join()
        self.peak = max(self.peak, _current_rss_bytes())


def _empty_pass_stats() -> dict[str, int]:
    return {
        "forward_passes": 0,
        "reverse_passes": 0,
        "complete_forward_passes": 0,
        "partial_forward_passes": 0,
        "record_visits": 0,
        "indexed_reads": 0,
        "slice_reads": 0,
    }


class _DiagnosticInstrumentation:
    def __init__(self, metrics: _ReplayMetrics, sequence_type: type[Any]) -> None:
        self.metrics = metrics
        self.sequence_type = sequence_type
        self.active = "COMMON"
        self.phase: dict[str, dict[str, Any]] = {}
        self.passes: dict[str, dict[str, int]] = {}
        self._restorers: list[tuple[Any, str, Any]] = []

    def reset(self) -> None:
        self.phase = {label: {"wall_seconds": 0.0, "process_cpu_seconds": 0.0} for label in LABELS}
        self.passes = {label: _empty_pass_stats() for label in LABELS}

    def _replace(self, owner: Any, name: str, value: Any) -> None:
        self._restorers.append((owner, name, getattr(owner, name)))
        setattr(owner, name, value)

    def install_sequence_counters(self) -> None:
        original_iter = self.sequence_type.__iter__
        original_reversed = self.sequence_type.__reversed__
        original_getitem = self.sequence_type.__getitem__

        def measured_iter(sequence: Any) -> Any:
            label = self.active
            stats = self.passes[label]
            stats["forward_passes"] += 1
            seen = 0
            expected = len(sequence)
            try:
                for record in original_iter(sequence):
                    seen += 1
                    stats["record_visits"] += 1
                    yield record
            finally:
                key = "complete_forward_passes" if seen == expected else "partial_forward_passes"
                stats[key] += 1

        def measured_reversed(sequence: Any) -> Any:
            label = self.active
            stats = self.passes[label]
            stats["reverse_passes"] += 1
            for record in original_reversed(sequence):
                stats["record_visits"] += 1
                yield record

        def measured_getitem(sequence: Any, key: Any) -> Any:
            stats = self.passes[self.active]
            if isinstance(key, slice):
                stats["slice_reads"] += 1
            else:
                stats["indexed_reads"] += 1
            return original_getitem(sequence, key)

        self._replace(self.sequence_type, "__iter__", measured_iter)
        self._replace(self.sequence_type, "__reversed__", measured_reversed)
        self._replace(self.sequence_type, "__getitem__", measured_getitem)

    def wrap(self, owner: Any, name: str, label: str) -> None:
        original = getattr(owner, name)

        def measured(*args: Any, **kwargs: Any) -> Any:
            previous = self.active
            self.active = label
            started_wall = time.perf_counter()
            started_cpu = time.process_time()
            before = self.metrics.snapshot()
            try:
                return original(*args, **kwargs)
            finally:
                after = self.metrics.snapshot()
                row = self.phase[label]
                row["wall_seconds"] += time.perf_counter() - started_wall
                row["process_cpu_seconds"] += time.process_time() - started_cpu
                self.active = previous
                row.setdefault("wrapped_calls", 0)
                row["wrapped_calls"] += 1
                for key, value in after.items():
                    if isinstance(value, (int, float)) and key in before:
                        delta = value - before[key]
                        if delta:
                            row.setdefault("replay_metrics", {}).setdefault(key, 0)
                            row["replay_metrics"][key] += delta

        self._replace(owner, name, measured)

    def restore(self) -> None:
        for owner, name, original in reversed(self._restorers):
            setattr(owner, name, original)
        self._restorers.clear()


def _install_diagnostic_wrappers(
    qualification: Any, metrics: _ReplayMetrics, sequence_type: type[Any]
) -> _DiagnosticInstrumentation:
    instrument = _DiagnosticInstrumentation(metrics, sequence_type)
    instrument.install_sequence_counters()
    for name in ("make_forward_discount_state", "build_minimum_surface_slice"):
        instrument.wrap(qualification, name, "Q")
    instrument.wrap(qualification, "estimate_physical_distribution", "P_STAR")
    for name in (
        "resolve_option_quotes",
        "resolve_hedge_market",
        "walk_marketable_order",
        "estimate_option_trading_fee",
        "marketable_cost_breakdown",
        "load_public_standard_option_fee_schedule",
    ):
        if hasattr(qualification, name):
            instrument.wrap(qualification, name, "EXECUTION_000F")
    return instrument


def _diagnostic_run(
    qualification: Any,
    replay: VerifiedReplaySession,
    view: Any,
    source: _VerifiedReplaySource,
    metrics: _ReplayMetrics,
    instrument: _DiagnosticInstrumentation,
    *,
    phase: str,
    raw_cutoff: int,
    normalized_extent: int,
) -> tuple[dict[str, Any], dict[str, Any]]:
    _clear_source_caches(source)
    metrics.reset(source)
    instrument.reset()
    with _RssSampler() as rss, _ReadProbe(metrics):
        started_wall = time.perf_counter()
        started_cpu = time.process_time()
        output = qualification._diagnostics(replay, view)
        wall = time.perf_counter() - started_wall
        cpu = time.process_time() - started_cpu
    metric_snapshot = metrics.snapshot()
    hashed_output = hashlib.sha256(_canonical(output)).hexdigest()
    row = {
        "phase": phase,
        "raw_cutoff": raw_cutoff,
        "normalized_extent": normalized_extent,
        "authoritative_view_prefix_sha256": view.prefix_sha256,
        "wall_seconds": wall,
        "process_cpu_seconds": cpu,
        "peak_rss_bytes": rss.peak,
        "output_sha256": hashed_output,
        "consumer_output_sha256": {
            key: hashlib.sha256(_canonical(output[key])).hexdigest()
            for key in ("q", "p_star", "execution_000f")
        },
        "consumer_wrapped_time_and_io": instrument.phase,
        "record_access": instrument.passes,
        "replay_metrics": metric_snapshot,
        "outputs": output,
    }
    return output, row


def _verify_spool_files(builder: _ExistingSpoolBuilder) -> float:
    started = time.perf_counter()
    expected_names = set(builder._parse_refs()[2]) | {"spool-manifest.json"}
    builder._verify_all_files(expected_names)
    return time.perf_counter() - started


def _run(args: argparse.Namespace) -> int:
    EVIDENCE.mkdir(parents=True, exist_ok=True)
    if JOURNAL_PATH.exists() or REPORT_PATH.exists():
        raise RuntimeError("R4B1A access profiler output already exists; refusing overwrite")
    process_started = time.monotonic()
    receipt = _read_receipt()
    journal = DurableProgressJournal(JOURNAL_PATH, every_steps=1024, every_seconds=5.0)
    journal.append(
        {
            "stage": "R4B1A_ACCESS_PROFILE_START",
            "raw_step_count": 0,
            "verified_source_identity": EXPECTED_SOURCE_IDENTITY,
            "spool_manifest_sha256": EXPECTED_SPOOL_MANIFEST_SHA256,
        },
        force=True,
    )
    source_hashes_before = _source_hashes(receipt, journal, label="R4B1A_ACCESS_BEFORE")
    builders: list[_ExistingSpoolBuilder] = []

    class ReuseBuilder(_ExistingSpoolBuilder):
        def __init__(self, spool_root: Path, source_identity: str | None) -> None:
            super().__init__(
                spool_root,
                source_identity,
                receipt=receipt,
                journal=journal,
                process_started=process_started,
            )
            builders.append(self)

    original_builder = normalize_module.__dict__["ReplaySpoolBuilder"]
    verify_started = time.perf_counter()
    verify_cpu_started = time.process_time()
    normalize_module.__dict__["ReplaySpoolBuilder"] = ReuseBuilder
    try:
        replay = VerifiedReplaySession.from_directory(SOURCE)
    finally:
        normalize_module.__dict__["ReplaySpoolBuilder"] = original_builder
    source_verify_wall = time.perf_counter() - verify_started
    source_verify_cpu = time.process_time() - verify_cpu_started
    if not builders or builders[-1].source is None:
        raise RuntimeError("pinned source verification failed to reuse the existing spool")
    builder = builders[-1]
    source = builder.source
    if source is None:
        raise RuntimeError("pinned spool builder did not retain its verified source")
    if (
        replay.verified_source_identity != EXPECTED_SOURCE_IDENTITY
        or replay.final_arrival_sequence != receipt["preserved_source"]["raw_record_count"]
        or builder.manifest_sha256 != EXPECTED_SPOOL_MANIFEST_SHA256
        or Path(builder._root).resolve() != SPOOL.resolve()
    ):
        raise RuntimeError("verified source or spool identity differs from the pinned receipt")
    source_verify_spool_seconds = builder.spool_hash_seconds

    views: list[tuple[int, int, Any]] = []
    normalized_extent = 0
    step_started = time.perf_counter()
    for raw_cutoff in PREFIXES:
        while replay.current_arrival_sequence < raw_cutoff:
            step = replay.step()
            if step is None:
                raise RuntimeError("replay ended before a frozen diagnostic prefix")
            normalized_extent += len(step.normalized_records)
        if replay.current_arrival_sequence != raw_cutoff:
            raise RuntimeError("replay did not stop on the exact frozen raw cutoff")
        view_started = time.perf_counter()
        view = replay.authoritative_view()
        views.append((raw_cutoff, len(view.records), view))
        journal.append(
            {
                "stage": "R4B1A_VIEW_MINTED",
                "raw_step_count": raw_cutoff,
                "normalized_emitted_count": len(view.records),
                "view_mint_wall_seconds": time.perf_counter() - view_started,
                "replay_prefix_build_elapsed_seconds": time.perf_counter() - step_started,
                "view_prefix_sha256": view.prefix_sha256,
            },
            force=True,
        )
    if (
        replay.current_arrival_sequence != PREFIXES[-1]
        or replay.final_arrival_sequence != receipt["preserved_source"]["raw_record_count"]
    ):
        raise RuntimeError("frozen diagnostic ladder or pinned replay extent is inconsistent")

    from tools.market_data import qualify_r4_replay

    metrics = _ReplayMetrics()
    instrument = _install_diagnostic_wrappers(qualify_r4_replay, metrics, type(views[0][2].records))
    before_rows: list[dict[str, Any]] = []
    before_outputs: list[dict[str, Any]] = []
    try:
        for raw_cutoff, extent, view in views:
            output, row = _diagnostic_run(
                qualify_r4_replay,
                replay,
                view,
                source,
                metrics,
                instrument,
                phase="CURRENT",
                raw_cutoff=raw_cutoff,
                normalized_extent=extent,
            )
            before_outputs.append(output)
            before_rows.append(row)
            journal.append(
                {
                    "stage": "R4B1A_CURRENT_DIAGNOSTIC_COMPLETE",
                    "raw_step_count": raw_cutoff,
                    "normalized_emitted_count": extent,
                    "wall_seconds": row["wall_seconds"],
                    "process_cpu_seconds": row["process_cpu_seconds"],
                    "peak_rss_bytes": row["peak_rss_bytes"],
                    "output_sha256": row["output_sha256"],
                },
                force=True,
            )

        if args.baseline_only:
            report = {
                "result": "CURRENT_BASELINE_COMPLETE",
                "source_identity": EXPECTED_SOURCE_IDENTITY,
                "spool_manifest_sha256": EXPECTED_SPOOL_MANIFEST_SHA256,
                "source_verify_wall_seconds": source_verify_wall,
                "source_verify_cpu_seconds": source_verify_cpu,
                "spool_preverify_wall_seconds": source_verify_spool_seconds,
                "prefixes": before_rows,
                "source_hashes_before": source_hashes_before,
            }
            _atomic_json(REPORT_PATH, report)
            return 0

        pause_started = time.monotonic()
        print(
            "BASELINE_COMPLETE: verified views are retained. Repair the harness, then enter AFTER.",
            flush=True,
        )
        confirmation = input().strip()
        interactive_pause_seconds = time.monotonic() - pause_started
        if confirmation != "AFTER":
            raise RuntimeError("expected the explicit AFTER continuation token")
        qualify_after = importlib.reload(qualify_r4_replay)
        instrument.restore()
        instrument = _install_diagnostic_wrappers(qualify_after, metrics, type(views[0][2].records))
        after_rows: list[dict[str, Any]] = []
        after_outputs: list[dict[str, Any]] = []
        for raw_cutoff, extent, view in views:
            output, row = _diagnostic_run(
                qualify_after,
                replay,
                view,
                source,
                metrics,
                instrument,
                phase="BATCHED",
                raw_cutoff=raw_cutoff,
                normalized_extent=extent,
            )
            after_outputs.append(output)
            after_rows.append(row)
            journal.append(
                {
                    "stage": "R4B1A_BATCHED_DIAGNOSTIC_COMPLETE",
                    "raw_step_count": raw_cutoff,
                    "normalized_emitted_count": extent,
                    "wall_seconds": row["wall_seconds"],
                    "process_cpu_seconds": row["process_cpu_seconds"],
                    "peak_rss_bytes": row["peak_rss_bytes"],
                    "output_sha256": row["output_sha256"],
                },
                force=True,
            )
        equivalence = [
            {
                "raw_cutoff": before["raw_cutoff"],
                "same_authoritative_view": before["authoritative_view_prefix_sha256"]
                == after["authoritative_view_prefix_sha256"],
                "exact_output_equal": _canonical(before_output) == _canonical(after_output),
                "before_sha256": before["output_sha256"],
                "after_sha256": after["output_sha256"],
            }
            for before, after, before_output, after_output in zip(
                before_rows, after_rows, before_outputs, after_outputs, strict=True
            )
        ]
        source_hashes_after = _source_hashes(receipt, journal, label="R4B1A_ACCESS_AFTER")
        if source_hashes_after != source_hashes_before:
            raise RuntimeError("source hashes changed during the diagnostic profiling task")
        spool_postverify_seconds = _verify_spool_files(builder)
        report = {
            "result": "PASS"
            if all(item["exact_output_equal"] for item in equivalence)
            else "OUTPUT_MISMATCH",
            "source_identity": EXPECTED_SOURCE_IDENTITY,
            "source_hashes_before": source_hashes_before,
            "source_hashes_after": source_hashes_after,
            "spool_manifest_sha256": EXPECTED_SPOOL_MANIFEST_SHA256,
            "spool_rebuilt": False,
            "spool_preverify_wall_seconds": source_verify_spool_seconds,
            "spool_postverify_wall_seconds": spool_postverify_seconds,
            "source_stream_verify_and_normalize_wall_seconds": source_verify_wall,
            "source_stream_verify_and_normalize_cpu_seconds": source_verify_cpu,
            "exact_same_view_output_equivalence": equivalence,
            "current": before_rows,
            "batched": after_rows,
            "elapsed_seconds_including_interactive_pause": time.monotonic() - process_started,
            "interactive_pause_seconds": interactive_pause_seconds,
            "elapsed_seconds_excluding_interactive_pause": (
                time.monotonic() - process_started - interactive_pause_seconds
            ),
        }
        _atomic_json(REPORT_PATH, report)
        journal.append(
            {
                "stage": "R4B1A_ACCESS_PROFILE_COMPLETE",
                "raw_step_count": PREFIXES[-1],
                "normalized_emitted_count": views[-1][1],
                "output_sha256": hashlib.sha256(_canonical(equivalence)).hexdigest(),
            },
            force=True,
        )
        return 0 if report["result"] == "PASS" else 2
    finally:
        instrument.restore()
        journal.close()


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--baseline-only",
        action="store_true",
        help="write the current scan profile and exit without waiting for a repair",
    )
    return _run(parser.parse_args())


if __name__ == "__main__":
    raise SystemExit(main())
