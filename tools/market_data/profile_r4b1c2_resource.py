"""One-shot full-cutoff R4 resource measurement; never opens a network socket."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import signal
import subprocess
import sys
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any, cast
from unittest.mock import patch

from ov1.market import normalize as normalize_module
from ov1.market.normalize import VerifiedReplaySession
from ov1.market.replay_spool import _VerifiedReplaySource
from tools.market_data import qualify_r4_replay as qualification
from tools.market_data.profile_r4a_throughput import (
    EXPECTED_SOURCE_IDENTITY,
    EXPECTED_SPOOL_MANIFEST_SHA256,
    R4_RECEIPT,
    R4_RECEIPT_SHA256,
    SOURCE,
    SPOOL,
    _ExistingSpoolBuilder,
    _read_receipt,
    _ReadProbe,
    _ReplayMetrics,
    _source_hashes,
)
from tools.market_data.profile_r4b1b_incremental import _state_container_bytes
from tools.market_data.r4_resource_plan import CumulativeIOGuard, load_resource_plan
from tools.market_data.r4a_progress import DurableProgressJournal

ROOT = Path(__file__).resolve().parents[2]
PLAN = ROOT / "evidence/OV1-001/R4B1C_RESOURCE_CONTRACT/r4b2-resource-plan-v1.json"
PACKAGE_ID = "OV1-001-R4B1C2-FULL-CUTOFF-RESOURCE-004"
OUTPUT_RELATIVE = Path("evidence/OV1-001/owner_pilot_runs/R4B1C2-FULL-CUTOFF-RESOURCE-004")
REPORT_NAME = "full-cutoff-resource-measurement.json"
FAILURE_NAME = "full-cutoff-failure-receipt.json"
PROGRESS_NAME = "full-cutoff-progress.json"
JOURNAL_NAME = "full-cutoff-progress.jsonl"
RSS_CAP_BYTES = 603_979_776
IO_CAP_BYTES = 68_719_476_736
HEARTBEAT_SECONDS = 5
_INTERRUPTED = False


def _atomic_json(path: Path, payload: Mapping[str, Any]) -> float:
    started = time.perf_counter()
    temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    encoded = json.dumps(payload, indent=2, sort_keys=True, ensure_ascii=False, allow_nan=False)
    with temporary.open("x", encoding="utf-8", newline="\n") as stream:
        stream.write(encoded)
        stream.write("\n")
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temporary, path)
    return time.perf_counter() - started


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while block := stream.read(1024 * 1024):
            digest.update(block)
    return digest.hexdigest()


def _git(*args: str) -> str:
    result = subprocess.run(
        ["git", "-C", str(ROOT), *args], check=True, capture_output=True, text=True,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    return result.stdout.strip()


def _verify_owner_invocation(expected_head: str, wrapper_pid: int) -> None:
    if _git("rev-parse", "HEAD") != expected_head:
        raise RuntimeError("current HEAD differs from the owner command pin")
    if wrapper_pid <= 0 or os.getppid() != wrapper_pid:
        raise RuntimeError("measurement child was not started by the qualified owner wrapper")


def validate_package(package_path: Path, package_sha256: str) -> dict[str, Any]:
    raw = package_path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != package_sha256:
        raise RuntimeError("owner run package SHA-256 differs from the command pin")
    package = json.loads(raw)
    if not isinstance(package, dict) or package.get("package_id") != PACKAGE_ID:
        raise RuntimeError("unexpected resource measurement package")
    required_invariants = {
        "measurement_mode": "TRAVERSAL_A_FULL_CUTOFF_EOF_WITH_DIAGNOSTICS",
        "target_cutoff": 671_670,
        "expected_normalized_extent": 751_085,
        "measurement_watchdog_seconds": 3459,
        "plan_executable": False,
        "plan_t_limit_seconds": None,
        "rss_cap_bytes": RSS_CAP_BYTES,
        "io_cap_bytes": IO_CAP_BYTES,
        "max_heavy_concurrency": 1,
        "heartbeat_interval_seconds": HEARTBEAT_SECONDS,
        "external_sample_interval_milliseconds": 250,
        "traversal_b_enabled": False,
        "network_enabled": False,
        "private_api_enabled": False,
        "orders_enabled": False,
        "promotion_enabled": False,
        "owner_resource_measurement_authorization_present": True,
        "owner_capture_authorization_present": False,
        "automatic_luna_launch": True,
        "automatic_restart": False,
        "automatic_second_attempt": False,
        "automatic_r4b2_launch": False,
        "credentials_enabled": False,
        "account_access_enabled": False,
        "transfers_enabled": False,
        "paper_shadow_live_enabled": False,
    }
    for key, expected in required_invariants.items():
        if package.get(key) != expected:
            raise RuntimeError(f"owner package violates the pinned measurement invariant: {key}")
    if (
        package.get("upstream_ref") != "origin/task/ov1-001-historical-live-readonly-feasibility"
        or package.get("upstream_relation_policy") != "CACHED_BEHIND_ZERO_AHEAD_INFORMATIONAL"
    ):
        raise RuntimeError("owner package violates the cached-upstream hygiene policy")
    if not isinstance(package.get("code_sha256"), dict) or not package["code_sha256"]:
        raise RuntimeError("owner package must pin measurement code hashes")
    required_code_paths = {
        "tools/market_data/profile_r4b1c2_resource.py",
        "tools/market_data/run_r4b1c2_resource.ps1",
        "tools/market_data/r4b1c2_resource_wrapper_helpers.ps1",
    }
    if not required_code_paths.issubset(package["code_sha256"]):
        raise RuntimeError("owner package must pin the child, wrapper, and wrapper helper")
    code_field_bindings = {
        "wrapper_sha256": "tools/market_data/run_r4b1c2_resource.ps1",
        "helper_sha256": "tools/market_data/r4b1c2_resource_wrapper_helpers.ps1",
        "measurement_script_sha256": "tools/market_data/profile_r4b1c2_resource.py",
    }
    if any(
        package.get(field) != package["code_sha256"].get(path)
        for field, path in code_field_bindings.items()
    ):
        raise RuntimeError("owner package named code identities disagree with its code hash map")
    plan = load_resource_plan(PLAN, expected_sha256=package["plan_sha256"])
    if plan.executable is not False or plan.t_limit_seconds is not None:
        raise RuntimeError("resource measurement package cannot make the R4B2 plan executable")
    guards = plan.document["resource_guards"]
    if (
        package.get("minimum_free_ram_bytes") != guards["minimum_free_ram_bytes"]
        or package.get("minimum_free_disk_during_run_bytes")
        != guards["startup_free_disk_reserve_bytes"]
        or package.get("free_disk_required_bytes")
        != guards["startup_free_disk_reserve_bytes"] + guards["estimated_spool_bytes"]
    ):
        raise RuntimeError("owner package resource preflight differs from plan v1")
    if package["plan_file_sha256"] != _sha256(PLAN):
        raise RuntimeError("resource plan file identity changed")
    if package["repository_root"] != str(ROOT) or package["branch"] != _git(
        "branch", "--show-current"
    ):
        raise RuntimeError("repository identity differs from the package")
    expected_output = ROOT / OUTPUT_RELATIVE
    if package.get("output_directory") != str(expected_output):
        raise RuntimeError(
            "owner package output directory differs from the one-use Package 004 path"
        )
    if (
        package.get("expected_code_head") != package.get("expected_package_parent")
        or not isinstance(package.get("expected_code_head"), str)
        or len(package["expected_code_head"]) != 40
    ):
        raise RuntimeError(
            "owner package does not bind its delivery commit to the pinned code HEAD"
        )
    if package["expected_code_head"] not in _git("rev-list", "--first-parent", "HEAD").splitlines():
        raise RuntimeError("measurement code HEAD is not an ancestor of the current HEAD")
    for relative, expected_hash in package["code_sha256"].items():
        candidate = ROOT / relative
        if candidate.is_symlink() or not candidate.is_file() or _sha256(candidate) != expected_hash:
            raise RuntimeError(f"pinned measurement source changed: {relative}")
    if package["source_identity"] != EXPECTED_SOURCE_IDENTITY:
        raise RuntimeError("source identity differs from the R4 profile contract")
    if package["source_session_id"] != "20260930T120436Z-adc7adb1b7":
        raise RuntimeError("source session differs from the pinned R4 profile contract")
    if package["source_path"] != str(SOURCE) or package["spool_path"] != str(SPOOL):
        raise RuntimeError("source or spool path differs from the pinned R4 profile contract")
    if package["r4_receipt_sha256"] != R4_RECEIPT_SHA256:
        raise RuntimeError("R4 receipt identity differs from the pinned profile contract")
    if package["spool_manifest_sha256"] != EXPECTED_SPOOL_MANIFEST_SHA256:
        raise RuntimeError("spool identity differs from the R4 profile contract")
    source_manifest_hashes = {
        "source_capture_manifest_file_sha256": SOURCE / "capture-manifest.json",
        "source_session_manifest_file_sha256": SOURCE / "session-manifest.json",
    }
    for key, path in source_manifest_hashes.items():
        if path.is_symlink() or not path.is_file() or _sha256(path) != package.get(key):
            raise RuntimeError(f"pinned source manifest identity changed: {key}")
    spool_manifest_path = SPOOL / "spool-manifest.json"
    if spool_manifest_path.is_symlink() or not spool_manifest_path.is_file():
        raise RuntimeError("authenticated spool manifest is missing or is a symlink")
    if _sha256(spool_manifest_path) != package["spool_manifest_sha256"]:
        raise RuntimeError("authenticated spool manifest identity changed")
    spool_manifest = json.loads(spool_manifest_path.read_bytes())
    capture_manifest = json.loads((SOURCE / "capture-manifest.json").read_bytes())
    session_manifest = json.loads((SOURCE / "session-manifest.json").read_bytes())
    if (
        spool_manifest.get("source_identity") != package["source_identity"]
        or spool_manifest.get("capture_manifest_sha256") != capture_manifest.get("manifest_sha256")
        or spool_manifest.get("session_manifest_sha256")
        != package["source_session_manifest_file_sha256"]
        or capture_manifest.get("capture_session_id") != package["source_session_id"]
        or capture_manifest.get("sealed") is not True
        or capture_manifest.get("record_count") != package["target_cutoff"]
        or session_manifest.get("capture_session_id") != package["source_session_id"]
        or session_manifest.get("normalized_record_count") != package["expected_normalized_extent"]
        or session_manifest.get("normalized_artifact_sha256")
        != spool_manifest.get("normalized_sha256")
        or spool_manifest.get("raw_record_count") != package["target_cutoff"]
        or spool_manifest.get("normalized_record_count") != package["expected_normalized_extent"]
    ):
        raise RuntimeError(
            "source/spool manifest identity or cutoff binding differs from the package"
        )
    if plan.plan_sha256 != package["plan_sha256"]:
        raise RuntimeError("resource-plan identity differs from the owner package")
    return cast(dict[str, Any], package)


def _write_failure(output: Path, stage: str, exc: BaseException, progress: dict[str, Any]) -> None:
    receipt = {
        "package_id": PACKAGE_ID,
        "result": "INCOMPLETE" if isinstance(exc, (TimeoutError, KeyboardInterrupt)) else "FAIL",
        "stage": stage,
        "failure": f"{type(exc).__name__}: {exc}",
        "progress": progress,
        "safety": {"network": False, "private_api": False, "orders": False, "promotion": False},
    }
    failure_path = output / FAILURE_NAME
    if failure_path.exists():
        raise FileExistsError("failure receipt already exists; refusing to overwrite evidence")
    _atomic_json(failure_path, receipt)


def run_measurement(output: Path, package_path: Path, package_sha256: str) -> int:
    package = validate_package(package_path, package_sha256)
    expected_output = (ROOT / OUTPUT_RELATIVE).resolve()
    if output.resolve() != expected_output:
        raise RuntimeError("owner-run output differs from the one-use Package 002 directory")
    if output.is_symlink():
        raise RuntimeError("owner-run output cannot be a symlink")
    if output.exists() and any(
        (output / name).exists()
        for name in (REPORT_NAME, FAILURE_NAME, PROGRESS_NAME, JOURNAL_NAME)
    ):
        raise FileExistsError("owner-run output already exists; retry and resume are forbidden")
    output.mkdir(parents=True, exist_ok=True)
    receipt = _read_receipt()
    started_wall = time.perf_counter()
    started_cpu = time.process_time()
    deadline = started_wall + int(package["measurement_watchdog_seconds"])
    state: dict[str, Any] = {
        "package_id": PACKAGE_ID,
        "child_pid": os.getpid(),
        "child_executable": sys.executable,
        "stage": "STARTING",
        "terminal_state": "RUNNING",
        "started_at_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "started_monotonic_ns": time.monotonic_ns(),
        "heartbeat_interval_seconds": HEARTBEAT_SECONDS,
        "raw_cursor": 0,
        "normalized_count": 0,
        "cumulative_logical_io_bytes": 0,
    }
    progress_path = output / PROGRESS_NAME
    journal_path = output / JOURNAL_NAME
    progress_write_wall = 0.0
    last_progress_wall = started_wall

    def persist(*, force: bool = False, phase: str | None = None, **fields: Any) -> None:
        nonlocal progress_write_wall, last_progress_wall
        now = time.perf_counter()
        phase_changed = phase is not None and state.get("stage") != phase
        if not force and not phase_changed and now - last_progress_wall < HEARTBEAT_SECONDS:
            return
        if phase is not None:
            state["stage"] = phase
        state.update(fields)
        state["monotonic_elapsed_seconds"] = now - started_wall
        progress_write_wall += _atomic_json(progress_path, state)
        last_progress_wall = now

    journal = DurableProgressJournal(journal_path, every_steps=1024, every_seconds=5.0)
    stage = "PACKAGE_PREFLIGHT"
    io_guard = CumulativeIOGuard()
    source_hashes_before: dict[str, str] = {}
    metrics = _ReplayMetrics()
    phase_observations: dict[str, list[dict[str, Any]]] = {
        "canonical_digest": [],
        "bounded_probe": [],
        "snapshot_evaluation": [],
    }
    try:
        if R4_RECEIPT.is_symlink() or _sha256(R4_RECEIPT) != R4_RECEIPT_SHA256:
            raise RuntimeError("pinned R4 receipt identity changed")
        stage = "SOURCE_PRE_HASH"
        persist(force=True, phase=stage)
        source_pre_wall = time.perf_counter()
        source_pre_cpu = time.process_time()
        source_hashes_before = _source_hashes(receipt, journal, label="BEFORE")
        source_pre_hash_wall = time.perf_counter() - source_pre_wall
        source_pre_hash_cpu = time.process_time() - source_pre_cpu
        source_hash_bytes = sum(
            (SOURCE / name).stat().st_size
            for name in receipt["preserved_source"]["source_hashes_after"]
        )
        io_guard.record("source_pre_hash", source_hash_bytes)
        persist(force=True, phase="SOURCE_PRE_HASH_COMPLETE", source_bytes_hashed=source_hash_bytes)

        expected_source = receipt["preserved_source"]
        manifest_sizes = {
            name: (SOURCE / name).stat().st_size
            for name in ("capture-manifest.json", "session-manifest.json")
        }
        semantic_bytes = (
            2 * int(expected_source["raw_bytes"])
            + int(expected_source["normalized_bytes"])
            + 5 * manifest_sizes["capture-manifest.json"]
            + 2 * manifest_sizes["session-manifest.json"]
        )
        stage = "SOURCE_SEMANTIC_VERIFICATION_AND_SPOOL_PRE_VERIFICATION"
        persist(force=True, phase=stage)
        reuse_builders: list[_ExistingSpoolBuilder] = []
        spool_timing: dict[str, float] = {}

        class TimedReuseBuilder(_ExistingSpoolBuilder):
            def __init__(self, spool_root: Path, source_identity: str | None) -> None:
                wall = time.perf_counter()
                cpu = time.process_time()
                super().__init__(
                    spool_root,
                    source_identity,
                    receipt=receipt,
                    journal=journal,
                    process_started=started_wall,
                )
                spool_timing["wall_seconds"] = time.perf_counter() - wall
                spool_timing["cpu_seconds"] = time.process_time() - cpu
                reuse_builders.append(self)

        before_wall = time.perf_counter()
        before_cpu = time.process_time()
        builder_attribute = "ReplaySpoolBuilder"
        original_builder = normalize_module.__dict__[builder_attribute]
        normalize_module.__dict__[builder_attribute] = TimedReuseBuilder
        try:
            replay = VerifiedReplaySession.from_directory(SOURCE)
        finally:
            normalize_module.__dict__[builder_attribute] = original_builder
        admission_wall = time.perf_counter() - before_wall
        admission_cpu = time.process_time() - before_cpu
        if len(reuse_builders) != 1 or reuse_builders[0].source is None:
            raise RuntimeError("the pinned spool was not reused exactly once")
        source = reuse_builders[0].source
        if (
            replay.verified_source_identity != EXPECTED_SOURCE_IDENTITY
            or replay.final_arrival_sequence != 671_670
            or source.manifest_sha256 != EXPECTED_SPOOL_MANIFEST_SHA256
        ):
            raise RuntimeError("verified replay differs from the pinned full-cutoff source")
        io_guard.record("semantic_source_verification_and_normalization", semantic_bytes)
        io_guard.record("spool_pre_verification", receipt["spool"]["total_bytes"])
        persist(
            force=True,
            phase="SOURCE_AND_SPOOL_VERIFIED",
            source_identity=replay.verified_source_identity,
            spool_manifest_sha256=source.manifest_sha256,
            spool_rebuilt=False,
            raw_records=source.raw_count,
            normalized_records=source.normalized_count,
            cumulative_logical_io_bytes=io_guard.total_bytes,
        )

        metrics.reset(source)
        observer = qualification._IncrementalDiagnosticObserver(replay)
        original_view = VerifiedReplaySession.authoritative_view

        def timed_view(instance: VerifiedReplaySession) -> Any:
            before = source.logical_read_bytes
            wall = time.perf_counter()
            cpu = time.process_time()
            try:
                return original_view(instance)
            finally:
                phase_observations["canonical_digest"].append(
                    {
                        "wall_seconds": time.perf_counter() - wall,
                        "cpu_seconds": time.process_time() - cpu,
                        "authenticated_bytes": source.logical_read_bytes - before,
                        "raw_cursor": instance.current_arrival_sequence,
                    }
                )

        original_probe = qualification._bounded_view_witnesses

        def timed_probe(instance: Any, view: Any) -> Any:
            before = source.logical_read_bytes
            wall = time.perf_counter()
            cpu = time.process_time()
            try:
                return original_probe(instance, view)
            finally:
                phase_observations["bounded_probe"].append(
                    {
                        "wall_seconds": time.perf_counter() - wall,
                        "cpu_seconds": time.process_time() - cpu,
                        "authenticated_bytes": source.logical_read_bytes - before,
                        "raw_cutoff": qualification._view_metadata(view)["raw_cutoff"],
                    }
                )

        diagnostic_phase_rows: list[dict[str, Any]] = []

        def timed_diagnostics(instance: Any, view: Any, snapshot: Any) -> dict[str, Any]:
            before = source.logical_read_bytes
            wall = time.perf_counter()
            cpu = time.process_time()
            try:
                return qualification._diagnostics(instance, view, snapshot)
            finally:
                row = {
                    "raw_cutoff": qualification._view_metadata(view)["raw_cutoff"],
                    "wall_seconds": time.perf_counter() - wall,
                    "cpu_seconds": time.process_time() - cpu,
                    "authenticated_bytes": source.logical_read_bytes - before,
                }
                diagnostic_phase_rows.append(row)
                phase_observations["snapshot_evaluation"].append(row)

        def save_checkpoint(key: str, checkpoint: Any) -> None:
            persist(
                force=True,
                phase="TRAVERSAL_A_EOF" if key == "EOF" else f"SNAPSHOT_READY_{key}",
                raw_cursor=checkpoint.raw_cursor,
                normalized_count=checkpoint.normalized_count,
            )

        def resource_progress(phase: str, raw: int, normalized: int, cursor: int) -> None:
            nonlocal last_progress_wall
            if time.perf_counter() >= deadline:
                raise TimeoutError("finite administrative measurement watchdog reached")
            if _INTERRUPTED:
                raise KeyboardInterrupt("owner cancellation requested")
            persist(
                phase=phase,
                raw_cursor=cursor,
                normalized_count=normalized,
                cumulative_logical_io_bytes=io_guard.total_bytes + source.logical_read_bytes,
                observer_pstar_records=len(observer.accumulator.pstar_records),
                observer_update_wall_seconds=observer.update_wall_seconds,
                observer_update_cpu_seconds=observer.update_cpu_seconds,
            )

        traversal_wall = time.perf_counter()
        traversal_cpu = time.process_time()
        stage = "TRAVERSAL_A_FULL_CUTOFF"
        persist(force=True, phase=stage)
        with (
            patch.object(VerifiedReplaySession, "authoritative_view", timed_view),
            patch.object(qualification, "_bounded_view_witnesses", timed_probe),
            _ReadProbe(metrics),
        ):
            measured_auth = _VerifiedReplaySource._read_authenticated

            def guarded_auth(
                verified_source: _VerifiedReplaySource,
                name: str,
                size: int,
                expected_sha256: str,
            ) -> bytes:
                if io_guard.total_bytes + verified_source.logical_read_bytes + size > IO_CAP_BYTES:
                    raise RuntimeError("next authenticated read would exceed the 64-GiB I/O cap")
                data = measured_auth(verified_source, name, size, expected_sha256)
                if io_guard.total_bytes + verified_source.logical_read_bytes > IO_CAP_BYTES:
                    raise RuntimeError("cumulative logical-I/O guard exceeded 64 GiB")
                return data

            with patch.object(_VerifiedReplaySource, "_read_authenticated", guarded_auth):
                proof = qualification._traverse(
                    replay,
                    traversal=1,
                    diagnostics=timed_diagnostics,
                    diagnostic_observer=observer,
                    deadline=deadline,
                    cancellation_requested=lambda: _INTERRUPTED,
                    progress_callback=save_checkpoint,
                    resource_progress_callback=resource_progress,
                )
        traversal_wall_seconds = time.perf_counter() - traversal_wall
        traversal_cpu_seconds = time.process_time() - traversal_cpu
        if (
            not proof.eof_observed
            or proof.raw_steps != 671_670
            or proof.normalized_emissions != 751_085
            or set(proof.diagnostics) != {str(item) for item in qualification.FROZEN_CUTOFFS}
        ):
            raise RuntimeError("Traversal A did not reach the exact frozen full cutoff")
        io_guard.record("traversal_a_observer_digest_probe_diagnostics", source.logical_read_bytes)
        stage = "SOURCE_POST_HASH"
        persist(
            force=True,
            phase=stage,
            raw_cursor=proof.raw_steps,
            normalized_count=proof.normalized_emissions,
            cumulative_logical_io_bytes=io_guard.total_bytes,
        )
        source_post_wall = time.perf_counter()
        source_post_cpu = time.process_time()
        source_hashes_after = _source_hashes(receipt, journal, label="AFTER")
        source_post_hash_wall = time.perf_counter() - source_post_wall
        source_post_hash_cpu = time.process_time() - source_post_cpu
        if source_hashes_before != source_hashes_after:
            raise RuntimeError("preserved source hashes changed during measurement")
        io_guard.record("source_post_hash", source_hash_bytes)

        stage = "SPOOL_POST_VERIFICATION"
        persist(force=True, phase=stage)
        post_spool = _ExistingSpoolBuilder(
            SPOOL.parent,
            EXPECTED_SOURCE_IDENTITY,
            receipt=receipt,
            journal=journal,
            process_started=started_wall,
        )
        if post_spool.manifest_sha256 != EXPECTED_SPOOL_MANIFEST_SHA256:
            raise RuntimeError("post-measurement spool authentication identity changed")
        io_guard.record("spool_post_verification", receipt["spool"]["total_bytes"])
        io_snapshot = io_guard.snapshot()
        if io_snapshot["cumulative_bytes"] > IO_CAP_BYTES:
            raise RuntimeError("cumulative I/O guard exceeded 64 GiB")

        report: dict[str, Any] = {
            "package_id": PACKAGE_ID,
            "result": "MEASUREMENT_COMPLETE",
            "repository": {
                "head": _git("rev-parse", "HEAD"),
                "branch": _git("branch", "--show-current"),
            },
            "child_process": {"pid": os.getpid(), "executable": sys.executable},
            "resource_plan_sha256": package["plan_sha256"],
            "source_identity": replay.verified_source_identity,
            "source_hashes_before": source_hashes_before,
            "source_hashes_after": source_hashes_after,
            "spool_manifest_sha256_before_and_after": EXPECTED_SPOOL_MANIFEST_SHA256,
            "spool_rebuilt": False,
            "measurement_mode": package["measurement_mode"],
            "cutoffs": list(qualification.FROZEN_CUTOFFS),
            "target_cutoff": 671_670,
            "normalized_extent": 751_085,
            "pstar_history_records": len(observer.accumulator.pstar_records),
            "observer_retained_container_bytes_shallow": _state_container_bytes(observer),
            "observer_update_wall_seconds": observer.update_wall_seconds,
            "observer_update_cpu_seconds": observer.update_cpu_seconds,
            "snapshot_freeze": observer._snapshot_metrics,
            "diagnostic_evaluation": diagnostic_phase_rows,
            "canonical_digest": phase_observations["canonical_digest"],
            "bounded_probe": phase_observations["bounded_probe"],
            "timing": {
                "source_pre_hash_wall_seconds": source_pre_hash_wall,
                "source_pre_hash_cpu_seconds": source_pre_hash_cpu,
                "source_admission_wall_seconds_including_spool_auth": admission_wall,
                "source_admission_cpu_seconds_including_spool_auth": admission_cpu,
                "spool_pre_verification_wall_seconds": spool_timing.get("wall_seconds"),
                "spool_pre_verification_cpu_seconds": spool_timing.get("cpu_seconds"),
                "source_post_hash_wall_seconds": source_post_hash_wall,
                "source_post_hash_cpu_seconds": source_post_hash_cpu,
                "spool_post_verification_wall_seconds": post_spool.spool_hash_seconds,
                "semantic_source_wall_seconds_residual": max(
                    0.0, admission_wall - spool_timing.get("wall_seconds", 0.0)
                ),
                "traversal_a_wall_seconds_including_diagnostics": traversal_wall_seconds,
                "traversal_a_cpu_seconds_including_diagnostics": traversal_cpu_seconds,
                "traversal_rate_raw_records_per_second": proof.raw_steps / traversal_wall_seconds,
                "progress_atomic_write_wall_seconds": progress_write_wall,
                "reporting_and_finalization_measured_by_parent_terminal": True,
            },
            "authenticated_io": {
                "io_ledger": io_snapshot,
                "traversal_a_metrics": metrics.snapshot(),
                "semantic_source_verification_basis": (
                    "2x raw source bytes + normalized source bytes + 5 capture-manifest reads "
                    "+ 2 session-manifest reads, matching the pinned R4B2 ledger"
                ),
                "traversal_b_projected": False,
                "complete_future_r4b2_io": (
                    "UNRESOLVED; this one-traversal measurement does not execute B"
                ),
            },
            "traversal_a_proof": qualification._proof_dict(proof),
            "resource_caps": {
                "process_tree_rss_bytes": RSS_CAP_BYTES,
                "cumulative_io_bytes": IO_CAP_BYTES,
            },
            "safety": {
                "network": False,
                "private_api_or_credentials": False,
                "account_or_order_activity": False,
                "promotion": False,
                "automatic_restart": False,
            },
        }
        stage = "REPORT_SERIALIZE"
        persist(force=True, phase=stage, cumulative_logical_io_bytes=io_guard.total_bytes)
        reporting_wall = time.perf_counter()
        json.dumps(report, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        report["timing"]["child_report_build_and_serialize_wall_seconds"] = (
            time.perf_counter() - reporting_wall
        )
        report["timing"]["total_child_wall_seconds"] = time.perf_counter() - started_wall
        report["timing"]["total_child_cpu_seconds"] = time.process_time() - started_cpu
        report_write_wall = time.perf_counter()
        _atomic_json(output / REPORT_NAME, report)
        state["child_report_write_wall_seconds"] = time.perf_counter() - report_write_wall
        state["child_report_write_completed_elapsed_seconds"] = time.perf_counter() - started_wall
        state.update(
            {
                "stage": "CHILD_COMPLETE",
                "terminal_state": "COMPLETE",
                "cumulative_logical_io_bytes": io_guard.total_bytes,
                "measurement_report_sha256": _sha256(output / REPORT_NAME),
            }
        )
        persist(force=True)
        journal.close()
        return 0
    except BaseException as exc:
        state["terminal_state"] = (
            "INTERRUPTED" if isinstance(exc, (TimeoutError, KeyboardInterrupt)) else "FAILED"
        )
        state["cumulative_logical_io_bytes"] = io_guard.total_bytes + (
            metrics.source.logical_read_bytes if metrics.source is not None else 0
        )
        try:
            persist(force=True, phase=stage, failure=f"{type(exc).__name__}: {exc}")
            _write_failure(output, stage, exc, state)
        finally:
            journal.close()
        return 130 if isinstance(exc, KeyboardInterrupt) else 2


def _on_signal(_signum: int, _frame: Any) -> None:
    global _INTERRUPTED
    _INTERRUPTED = True


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--package", type=Path, required=True)
    parser.add_argument("--package-sha256", required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--expected-head", required=True)
    parser.add_argument("--wrapper-pid", type=int, required=True)
    args = parser.parse_args()
    signal.signal(signal.SIGINT, _on_signal)
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, _on_signal)
    try:
        _verify_owner_invocation(args.expected_head, args.wrapper_pid)
        return run_measurement(args.output.resolve(), args.package.resolve(), args.package_sha256)
    except BaseException as exc:
        try:
            if args.output.resolve() == (ROOT / OUTPUT_RELATIVE).resolve():
                args.output.mkdir(parents=True, exist_ok=True)
                _write_failure(args.output, "CHILD_PREFLIGHT", exc, {"terminal_state": "FAILED"})
        except OSError:
            pass
        print(f"RESOURCE_MEASUREMENT_REJECTED: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
