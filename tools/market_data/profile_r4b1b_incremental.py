"""Profile Traversal A's qualification-only incremental diagnostic observer."""

from __future__ import annotations

import argparse
import hashlib
import json
import time
from pathlib import Path
from typing import Any

from ov1.market import normalize as normalize_module
from ov1.market.normalize import VerifiedReplaySession
from tools.market_data import qualify_r4_replay as qualification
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
from tools.market_data.profile_r4b1a_access import (
    _atomic_json,
    _canonical,
    _install_diagnostic_wrappers,
    _RssSampler,
    _verify_spool_files,
)
from tools.market_data.r4a_progress import DurableProgressJournal

ROOT = Path(__file__).resolve().parents[2]
EVIDENCE = ROOT / "evidence/OV1-001/R4B1B_INCREMENTAL_PREFIX_REUSE"
JOURNAL_PATH = EVIDENCE / "incremental-profile-attempt-4-progress.jsonl"
REPORT_PATH = EVIDENCE / "incremental-profile-attempt-4.json"
PRIOR_REPORT_PATH = REPORT_PATH


def _metric_delta(
    before: dict[str, int | float], after: dict[str, int | float]
) -> dict[str, int | float]:
    return {key: after[key] - before[key] for key in before}


def _add_metrics(target: dict[str, int | float], values: dict[str, int | float]) -> None:
    for key, value in values.items():
        target[key] = target.get(key, 0) + value


def _output_identity(output: dict[str, Any]) -> dict[str, Any]:
    encoded = _canonical(output)
    return {
        "sha256": hashlib.sha256(encoded).hexdigest(),
        "consumer_sha256": {
            key: hashlib.sha256(_canonical(output[key])).hexdigest()
            for key in ("q", "p_star", "execution_000f")
        },
    }


def _state_container_bytes(observer: Any) -> int:
    """Shallow container bytes; retained normalized model graphs are counted via RSS."""
    import sys

    total = 0
    accumulator = observer.accumulator
    containers: list[Any] = [
        accumulator.counts,
        accumulator.instruments,
        accumulator.latest_instrument_ties,
        accumulator.latest_option_metadata,
        accumulator.latest_ticker_ties,
        accumulator.latest_option_quotes,
        accumulator.latest_future_state_ties,
        accumulator.pstar_records,
    ]
    for value in containers:
        total += sys.getsizeof(value)
        if isinstance(value, dict):
            for key, entry in value.items():
                total += sys.getsizeof(key) + sys.getsizeof(entry)
                if isinstance(entry, tuple):
                    total += sum(sys.getsizeof(part) for part in entry)
                    for part in entry:
                        if isinstance(part, list):
                            total += sys.getsizeof(part) + sum(sys.getsizeof(item) for item in part)
    for snapshot in tuple(observer.snapshots.keys()):
        prepared = snapshot.prepared
        total += sys.getsizeof(prepared.counts) + sys.getsizeof(prepared.instruments)
        total += sys.getsizeof(prepared.option_metadata) + sys.getsizeof(prepared.projections)
        for projection in prepared.projections.values():
            total += sys.getsizeof(projection)
            backing = projection._records
            total += sys.getsizeof(backing)
    return total


def _run() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--clean-observer-measurement",
        action="store_true",
        help="repeat baseline and observer traversal without equivalence scans",
    )
    args = parser.parse_args()
    journal_path = EVIDENCE / (
        "incremental-profile-attempt-5-progress.jsonl"
        if args.clean_observer_measurement
        else JOURNAL_PATH.name
    )
    report_path = EVIDENCE / (
        "incremental-profile-attempt-5.json"
        if args.clean_observer_measurement
        else REPORT_PATH.name
    )
    EVIDENCE.mkdir(parents=True, exist_ok=True)
    if journal_path.exists() or report_path.exists():
        raise RuntimeError("R4B1B profile outputs already exist; refusing overwrite")
    prior_report: dict[str, Any] | None = None
    prior_report_sha256: str | None = None
    if args.clean_observer_measurement:
        prior_report_bytes = PRIOR_REPORT_PATH.read_bytes()
        prior_report_sha256 = hashlib.sha256(prior_report_bytes).hexdigest()
        prior_report = json.loads(prior_report_bytes)
        if (
            prior_report.get("result") != "PASS"
            or prior_report.get("source_identity") != EXPECTED_SOURCE_IDENTITY
            or prior_report.get("spool_manifest_sha256") != EXPECTED_SPOOL_MANIFEST_SHA256
        ):
            raise RuntimeError("prior exact-equivalence evidence does not match the pinned source")
    process_started = time.monotonic()
    receipt = _read_receipt()
    journal = DurableProgressJournal(journal_path, every_steps=1024, every_seconds=5.0)
    journal.append(
        {
            "stage": "R4B1B_INCREMENTAL_PROFILE_START",
            "raw_step_count": 0,
            "source_identity": EXPECTED_SOURCE_IDENTITY,
            "spool_manifest_sha256": EXPECTED_SPOOL_MANIFEST_SHA256,
            "prefixes": list(PREFIXES),
        },
        force=True,
    )
    hashes_before = _source_hashes(receipt, journal, label="R4B1B_BEFORE")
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

    builder_attribute = "ReplaySpoolBuilder"
    original_builder = normalize_module.__dict__[builder_attribute]
    normalize_module.__dict__[builder_attribute] = ReuseBuilder
    try:
        baseline_replay = VerifiedReplaySession.from_directory(SOURCE)
        observer_replay = VerifiedReplaySession.from_directory(SOURCE)
        observer_only_replay = VerifiedReplaySession.from_directory(SOURCE)
    finally:
        normalize_module.__dict__[builder_attribute] = original_builder
    if not builders or builders[0].source is None:
        raise RuntimeError("pinned source verification did not reuse the existing spool")
    builder = builders[0]
    source = builder.source
    if source is None:
        raise RuntimeError("existing spool adapter did not retain its verified source")
    if (
        baseline_replay.verified_source_identity != EXPECTED_SOURCE_IDENTITY
        or observer_replay.verified_source_identity != EXPECTED_SOURCE_IDENTITY
        or observer_only_replay.verified_source_identity != EXPECTED_SOURCE_IDENTITY
        or baseline_replay.final_arrival_sequence != receipt["preserved_source"]["raw_record_count"]
        or observer_replay.final_arrival_sequence != baseline_replay.final_arrival_sequence
        or observer_only_replay.final_arrival_sequence != baseline_replay.final_arrival_sequence
        or builder.manifest_sha256 != EXPECTED_SPOOL_MANIFEST_SHA256
        or Path(builder._root).resolve() != SPOOL.resolve()
    ):
        raise RuntimeError("verified replay does not match the pinned source/spool identities")

    metrics = _ReplayMetrics()
    _clear_source_caches(source)
    metrics.reset(source)
    baseline_progress: dict[str, dict[str, float | int]] = {}
    baseline_started_wall = time.perf_counter()
    baseline_started_cpu = time.process_time()
    with _ReadProbe(metrics), _RssSampler() as baseline_rss:
        baseline = qualification._traverse(
            baseline_replay,
            traversal=1,
            cutoffs=PREFIXES,
            bounded_prefix_only=True,
            progress_callback=lambda cutoff, checkpoint: baseline_progress.__setitem__(
                cutoff,
                {
                    "wall_seconds": time.perf_counter() - baseline_started_wall,
                    "process_cpu_seconds": time.process_time() - baseline_started_cpu,
                    "normalized_extent": checkpoint.normalized_extent,
                },
            ),
        )
        baseline_wall = time.perf_counter() - baseline_started_wall
        baseline_cpu = time.process_time() - baseline_started_cpu
    baseline_metrics = metrics.snapshot()
    if baseline.eof_observed or baseline.raw_steps != PREFIXES[-1]:
        raise RuntimeError("baseline profile did not stop exactly at the bounded final prefix")
    journal.append(
        {
            "stage": "R4B1B_BASELINE_TRAVERSAL_COMPLETE",
            "raw_step_count": baseline.raw_steps,
            "normalized_emitted_count": baseline.normalized_emissions,
            "wall_seconds": baseline_wall,
            "process_cpu_seconds": baseline_cpu,
            "peak_rss_bytes": baseline_rss.peak,
            "replay_metrics": baseline_metrics,
        },
        force=True,
    )

    sequence_type = type(next(iter(baseline.views.values())).records)
    instrument = _install_diagnostic_wrappers(qualification, metrics, sequence_type)
    instrument.reset()
    equivalence_observer: Any = qualification._IncrementalDiagnosticObserver(observer_replay)
    equivalence_rows: list[dict[str, Any]] = []
    observer_progress: dict[str, dict[str, float | int]] = {}
    diagnostic_totals = {"shared_scan": 0.0, "snapshot": 0.0}
    diagnostic_cpu_totals = {"shared_scan": 0.0, "snapshot": 0.0}
    diagnostic_metric_totals: dict[str, dict[str, int | float]] = {
        "shared_scan": {},
        "snapshot": {},
    }
    diagnostic_visits: dict[str, Any] = {}

    def diagnose(replay: Any, view: Any, snapshot: Any) -> dict[str, Any]:
        key = str(view.arrival_sequence)
        baseline_binding = baseline.view_bindings[key]
        view_binding = qualification._view_metadata(view)
        binding_fields = (
            "raw_cutoff",
            "normalized_extent",
            "prefix_sha256",
            "source_identity",
            "capture_session_id",
            "causal_contract",
            "observed_available_utc",
            "effective_cutoff_utc",
            "causal_prefix_valid",
        )
        if any(view_binding[field] != baseline_binding[field] for field in binding_fields):
            raise RuntimeError(f"baseline and observer view binding differs at raw cutoff {key}")

        instrument.reset()
        before_metrics = metrics.snapshot()
        wall_started = time.perf_counter()
        cpu_started = time.process_time()
        shared_scan = qualification._diagnostics(replay, view)
        shared_scan_wall = time.perf_counter() - wall_started
        shared_scan_cpu = time.process_time() - cpu_started
        shared_scan_metrics = _metric_delta(before_metrics, metrics.snapshot())
        shared_scan_passes = instrument.passes

        instrument.reset()
        before_metrics = metrics.snapshot()
        wall_started = time.perf_counter()
        cpu_started = time.process_time()
        incremental = qualification._diagnostics(replay, view, snapshot)
        snapshot_wall = time.perf_counter() - wall_started
        snapshot_cpu = time.process_time() - cpu_started
        snapshot_metrics = _metric_delta(before_metrics, metrics.snapshot())
        snapshot_passes = instrument.passes
        exact = _canonical(shared_scan) == _canonical(incremental)
        shared_identity = _output_identity(shared_scan)
        incremental_identity = _output_identity(incremental)
        diagnostic_totals["shared_scan"] += shared_scan_wall
        diagnostic_totals["snapshot"] += snapshot_wall
        diagnostic_cpu_totals["shared_scan"] += shared_scan_cpu
        diagnostic_cpu_totals["snapshot"] += snapshot_cpu
        _add_metrics(diagnostic_metric_totals["shared_scan"], shared_scan_metrics)
        _add_metrics(diagnostic_metric_totals["snapshot"], snapshot_metrics)
        row = {
            "raw_cutoff": view_binding["raw_cutoff"],
            "normalized_extent": view_binding["normalized_extent"],
            "same_exact_authoritative_view_object": True,
            "same_canonical_view_binding_as_baseline_traversal": True,
            "exact_output_equal": exact,
            "shared_scan": {
                **shared_identity,
                "wall_seconds": shared_scan_wall,
                "process_cpu_seconds": shared_scan_cpu,
                "replay_metrics": shared_scan_metrics,
                "view_sequence_access": shared_scan_passes,
            },
            "incremental_snapshot": {
                **incremental_identity,
                "wall_seconds": snapshot_wall,
                "process_cpu_seconds": snapshot_cpu,
                "replay_metrics": snapshot_metrics,
                "view_sequence_access": snapshot_passes,
                "snapshot_binding": equivalence_observer.binding_proof(snapshot),
            },
        }
        equivalence_rows.append(row)
        diagnostic_visits[key] = {
            "shared_scan": shared_scan_passes,
            "incremental_snapshot": snapshot_passes,
        }
        journal.append(
            {
                "stage": "R4B1B_PREFIX_DIAGNOSTICS_COMPLETE",
                "raw_step_count": int(key),
                "normalized_emitted_count": view_binding["normalized_extent"],
                "exact_output_equal": exact,
                "shared_scan_wall_seconds": shared_scan_wall,
                "snapshot_wall_seconds": snapshot_wall,
                "snapshot_binding_sha256": hashlib.sha256(
                    _canonical(equivalence_observer.binding_proof(snapshot))
                ).hexdigest(),
            },
            force=True,
        )
        return incremental

    if args.clean_observer_measurement:
        if prior_report is None:
            raise RuntimeError("clean measurement requires the prior exact-equivalence report")
        equivalence_rows = prior_report["prefix_ladder"]
        prior_comparison = prior_report["traversal_comparison"]
        observer_progress = prior_comparison["observer_with_equivalence_scans"]["progress"]
        diagnostic_visits = prior_report["nested_state"]["view_sequence_visits_by_consumer"]
        equivalence_report = prior_comparison["observer_with_equivalence_scans"]
    else:
        equivalence_started_wall = time.perf_counter()
        equivalence_started_cpu = time.process_time()
        _clear_source_caches(source)
        metrics.reset(source)
        with _ReadProbe(metrics), _RssSampler() as equivalence_rss:
            equivalence_proof = qualification._traverse(
                observer_replay,
                traversal=1,
                cutoffs=PREFIXES,
                diagnostics=diagnose,
                diagnostic_observer=equivalence_observer,
                bounded_prefix_only=True,
                progress_callback=lambda cutoff, checkpoint: observer_progress.__setitem__(
                    cutoff,
                    {
                        "wall_seconds": time.perf_counter() - equivalence_started_wall,
                        "process_cpu_seconds": time.process_time() - equivalence_started_cpu,
                        "normalized_extent": checkpoint.normalized_extent,
                        "observer_update_wall_seconds": equivalence_observer.update_wall_seconds,
                        "observer_update_cpu_seconds": equivalence_observer.update_cpu_seconds,
                        "snapshot_freeze_wall_seconds": equivalence_observer.snapshot_wall_seconds,
                    },
                ),
            )
            equivalence_wall = time.perf_counter() - equivalence_started_wall
            equivalence_cpu = time.process_time() - equivalence_started_cpu
        equivalence_metrics = metrics.snapshot()
        if equivalence_proof.eof_observed or equivalence_proof.raw_steps != PREFIXES[-1]:
            raise RuntimeError(
                "equivalence profile did not stop exactly at the bounded final prefix"
            )
        if len(equivalence_rows) != len(PREFIXES) or not all(
            row["exact_output_equal"] for row in equivalence_rows
        ):
            raise RuntimeError(
                "incremental diagnostic output differs from the shared-scan baseline"
            )
        equivalence_report = {
            "wall_seconds": equivalence_wall,
            "process_cpu_seconds": equivalence_cpu,
            "peak_rss_bytes": equivalence_rss.peak,
            "progress": observer_progress,
            "observer_update_wall_seconds": equivalence_observer.update_wall_seconds,
            "observer_update_cpu_seconds": equivalence_observer.update_cpu_seconds,
            "snapshot_freeze_wall_seconds": equivalence_observer.snapshot_wall_seconds,
            "diagnostic_shared_scan_wall_seconds": diagnostic_totals["shared_scan"],
            "diagnostic_snapshot_wall_seconds": diagnostic_totals["snapshot"],
            "diagnostic_shared_scan_metrics": diagnostic_metric_totals["shared_scan"],
            "diagnostic_snapshot_metrics": diagnostic_metric_totals["snapshot"],
            "replay_metrics_including_equivalence_scans": equivalence_metrics,
        }
    equivalence_incremental_hashes = {
        str(row["raw_cutoff"]): row["incremental_snapshot"]["sha256"] for row in equivalence_rows
    }

    # Measure Traversal A's observer without the shared-scan equivalence work.
    observer: Any = qualification._IncrementalDiagnosticObserver(observer_only_replay)
    observer_only_progress: dict[str, dict[str, float | int]] = {}
    observer_only_rows: list[dict[str, Any]] = []
    observer_only_diagnostic_wall = 0.0
    observer_only_diagnostic_cpu = 0.0
    observer_only_diagnostic_metrics: dict[str, int | float] = {}

    def observe_only_diagnostics(replay: Any, view: Any, snapshot: Any) -> dict[str, Any]:
        nonlocal observer_only_diagnostic_wall, observer_only_diagnostic_cpu
        key = str(view.arrival_sequence)
        instrument.reset()
        before_metrics = metrics.snapshot()
        wall_started = time.perf_counter()
        cpu_started = time.process_time()
        output = qualification._diagnostics(replay, view, snapshot)
        diagnostic_wall = time.perf_counter() - wall_started
        diagnostic_cpu = time.process_time() - cpu_started
        diagnostic_metrics = _metric_delta(before_metrics, metrics.snapshot())
        observer_only_diagnostic_wall += diagnostic_wall
        observer_only_diagnostic_cpu += diagnostic_cpu
        _add_metrics(observer_only_diagnostic_metrics, diagnostic_metrics)
        identity = _output_identity(output)
        exact = identity["sha256"] == equivalence_incremental_hashes[key]
        observer_only_rows.append(
            {
                "raw_cutoff": int(key),
                "normalized_extent": qualification._view_metadata(view)["normalized_extent"],
                "incremental_output_sha256": identity["sha256"],
                "exact_output_equal_to_same_view_equivalence_result": exact,
                "wall_seconds": diagnostic_wall,
                "process_cpu_seconds": diagnostic_cpu,
                "replay_metrics": diagnostic_metrics,
                "view_sequence_access": instrument.passes,
                "snapshot_binding": observer.binding_proof(snapshot),
            }
        )
        if not exact:
            raise RuntimeError(f"observer-only diagnostics differ at raw cutoff {key}")
        return output

    observer_started_wall = time.perf_counter()
    observer_started_cpu = time.process_time()
    _clear_source_caches(source)
    metrics.reset(source)
    instrument.reset()
    with _ReadProbe(metrics), _RssSampler() as observer_rss:
        observer_proof = qualification._traverse(
            observer_only_replay,
            traversal=1,
            cutoffs=PREFIXES,
            diagnostics=observe_only_diagnostics,
            diagnostic_observer=observer,
            bounded_prefix_only=True,
            progress_callback=lambda cutoff, checkpoint: observer_only_progress.__setitem__(
                cutoff,
                {
                    "wall_seconds": time.perf_counter() - observer_started_wall,
                    "process_cpu_seconds": time.process_time() - observer_started_cpu,
                    "normalized_extent": checkpoint.normalized_extent,
                    "observer_update_wall_seconds": observer.update_wall_seconds,
                    "observer_update_cpu_seconds": observer.update_cpu_seconds,
                    "snapshot_freeze_wall_seconds": observer.snapshot_wall_seconds,
                },
            ),
        )
        observer_wall = time.perf_counter() - observer_started_wall
        observer_cpu = time.process_time() - observer_started_cpu
    observer_metrics = metrics.snapshot()
    instrument.restore()
    if observer_proof.eof_observed or observer_proof.raw_steps != PREFIXES[-1]:
        raise RuntimeError("observer-only profile did not stop at the bounded final prefix")
    if len(observer_only_rows) != len(PREFIXES):
        raise RuntimeError("observer-only profile missed a diagnostic cutoff")
    observer_replay_metrics = {
        key: observer_metrics[key] - observer_only_diagnostic_metrics.get(key, 0)
        for key in baseline_metrics
    }
    replay_metric_delta = _metric_delta(baseline_metrics, observer_replay_metrics)
    adjusted_observer_wall = observer_wall - observer_only_diagnostic_wall
    adjusted_observer_cpu = observer_cpu - observer_only_diagnostic_cpu
    paired_wall_delta = adjusted_observer_wall - baseline_wall
    paired_cpu_delta = adjusted_observer_cpu - baseline_cpu
    slope_rows: list[dict[str, Any]] = []
    prior_raw = prior_normalized = 0
    prior_update_wall = 0.0
    update_points = observer_only_progress
    for raw_cutoff in PREFIXES:
        key = str(raw_cutoff)
        point = update_points[key]
        normalized = int(point["normalized_extent"])
        update_wall = float(point["observer_update_wall_seconds"])
        delta_normalized = normalized - prior_normalized
        delta_wall = update_wall - prior_update_wall
        slope_rows.append(
            {
                "raw_cutoff": raw_cutoff,
                "delta_raw_records": raw_cutoff - prior_raw,
                "delta_normalized_records": delta_normalized,
                "observer_update_wall_seconds": delta_wall,
                "seconds_per_normalized_record": (
                    delta_wall / delta_normalized if delta_normalized else None
                ),
            }
        )
        prior_raw = raw_cutoff
        prior_normalized = normalized
        prior_update_wall = update_wall
    slopes = [
        float(row["seconds_per_normalized_record"])
        for row in slope_rows
        if row["seconds_per_normalized_record"] is not None
    ]
    final_extent = 751_085
    conservative_update_projection = max(slopes, default=0.0) * final_extent
    projected_memory_delta = max(0, observer_rss.peak - baseline_rss.peak)
    full_cutoff_rss_estimate: float = observer_rss.peak + projected_memory_delta * (
        final_extent / max(1, observer_proof.normalized_emissions) - 1
    )

    source_hashes_after = _source_hashes(receipt, journal, label="R4B1B_AFTER")
    if hashes_before != source_hashes_after:
        raise RuntimeError("preserved source hashes changed during the incremental profile")
    spool_postverify = _verify_spool_files(builder)
    report = {
        "task_id": "OV1-001-R4B1B_INCREMENTAL_NESTED_PREFIX_OBSERVATION_REUSE",
        "result": "PASS"
        if all(row["exact_output_equal"] for row in equivalence_rows)
        and all(
            row["exact_output_equal_to_same_view_equivalence_result"] for row in observer_only_rows
        )
        else "FAIL",
        "source_identity": EXPECTED_SOURCE_IDENTITY,
        "spool_manifest_sha256": EXPECTED_SPOOL_MANIFEST_SHA256,
        "spool_rebuilt": False,
        "source_hashes_before": hashes_before,
        "source_hashes_after": source_hashes_after,
        "spool_preverification_seconds": builder.spool_hash_seconds,
        "spool_postverification_seconds": spool_postverify,
        "bounded_prefix_profile_only": True,
        "no_full_r4b2": True,
        "measurement_mode": (
            "CLEAN_BASELINE_PLUS_OBSERVER_NO_EQUIVALENCE_SCANS"
            if args.clean_observer_measurement
            else "BASELINE_EQUIVALENCE_AND_OBSERVER_ONLY"
        ),
        "equivalence_reference": (
            {
                "report": str(PRIOR_REPORT_PATH.relative_to(ROOT)),
                "report_sha256": prior_report_sha256,
            }
            if args.clean_observer_measurement
            else None
        ),
        "prefix_ladder": equivalence_rows,
        "traversal_comparison": {
            "baseline_without_observer": {
                "wall_seconds": baseline_wall,
                "process_cpu_seconds": baseline_cpu,
                "peak_rss_bytes": baseline_rss.peak,
                "progress": baseline_progress,
                "replay_metrics": baseline_metrics,
            },
            "observer_with_equivalence_scans": equivalence_report,
            "observer_only_path_with_one_incremental_evaluation_per_cutoff": {
                "wall_seconds": observer_wall,
                "process_cpu_seconds": observer_cpu,
                "peak_rss_bytes": observer_rss.peak,
                "progress": observer_only_progress,
                "cutoff_diagnostics": observer_only_rows,
                "diagnostic_total_wall_seconds": observer_only_diagnostic_wall,
                "diagnostic_total_cpu_seconds": observer_only_diagnostic_cpu,
                "diagnostic_total_replay_metrics": observer_only_diagnostic_metrics,
                "observer_replay_metrics_excluding_diagnostics": observer_replay_metrics,
                "paired_replay_metric_delta": replay_metric_delta,
            },
            "observer_path_adjusted_for_one_incremental_evaluation_per_cutoff": {
                "wall_seconds": adjusted_observer_wall,
                "process_cpu_seconds": adjusted_observer_cpu,
            },
            "paired_incremental_overhead": {
                "wall_seconds": paired_wall_delta,
                "percent_of_baseline": (
                    paired_wall_delta / baseline_wall * 100 if baseline_wall else None
                ),
                "process_cpu_seconds": paired_cpu_delta,
                "direct_observer_update_wall_seconds": observer.update_wall_seconds,
                "direct_observer_update_cpu_seconds": observer.update_cpu_seconds,
                "snapshot_freeze_wall_seconds": observer.snapshot_wall_seconds,
                "replay_metrics_delta_from_observer_traversal": replay_metric_delta,
                "baseline_replay_metrics": baseline_metrics,
                "observer_replay_metrics_excluding_diagnostic_evaluations": observer_replay_metrics,
            },
        },
        "nested_state": {
            "incremental_records_consumed_once": observer.accumulator.ordinal,
            "raw_steps_consumed_once": observer.raw_cursor,
            "per_cutoff_projection_counts": observer._snapshot_metrics,
            "retained_state_shallow_container_bytes": _state_container_bytes(observer),
            "state_size_note": (
                "Excludes immutable normalized model object graphs; absolute peak RSS "
                "includes them."
            ),
            "pstar_history_is_append_only_with_frozen_extent": True,
            "view_sequence_visits_by_consumer": diagnostic_visits,
        },
        "high_cutoff_extrapolation": {
            "raw_cutoff": 671670,
            "normalized_extent": final_extent,
            "update_slopes": slope_rows,
            "method": (
                "Maximum measured per-normalized-record observer-update slope across the four "
                "bounded segments, multiplied by the frozen final normalized extent."
            ),
            "projected_observer_update_seconds": conservative_update_projection,
            "projected_peak_rss_bytes": int(full_cutoff_rss_estimate),
            "rss_projection_method": (
                "Linear projection of measured observer-minus-baseline peak RSS delta; "
                "coarse engineering screen only."
            ),
            "upper_bound_claimed": False,
        },
        "elapsed_seconds": time.monotonic() - process_started,
    }
    _atomic_json(report_path, report)
    journal.append(
        {
            "stage": "R4B1B_INCREMENTAL_PROFILE_COMPLETE",
            "raw_step_count": observer_proof.raw_steps,
            "normalized_emitted_count": observer_proof.normalized_emissions,
            "result": report["result"],
            "report_sha256": hashlib.sha256(_canonical(report)).hexdigest(),
        },
        force=True,
    )
    journal.close()
    return 0 if report["result"] == "PASS" else 2


if __name__ == "__main__":
    raise SystemExit(_run())
