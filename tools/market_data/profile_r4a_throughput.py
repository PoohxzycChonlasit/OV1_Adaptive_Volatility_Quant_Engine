"""Bounded R4A profiling against the already-published OV1-001 R4 spool."""

from __future__ import annotations

import argparse
import cProfile
import hashlib
import json
import os
import pstats
import statistics
import time
from collections.abc import Callable
from contextlib import nullcontext
from pathlib import Path
from typing import Any, cast

from ov1.market import normalize as normalize_module
from ov1.market import replay_spool as spool_module
from ov1.market.data import NormalizedMarketRecord, RawCaptureRecord, canonical_json
from ov1.market.normalize import VerifiedReplaySession
from ov1.market.replay_spool import (
    _BlockRef,
    _IndexPageRef,
    _VerifiedReplaySource,
)
from tools.market_data.r4a_progress import DurableProgressJournal

ROOT = Path(__file__).resolve().parents[2]
SOURCE = ROOT / "evidence/OV1-001/public_four_hour_rerun/20260930T120436Z-adc7adb1b7"
SPOOL = ROOT / (
    "evidence/OV1-001/public_four_hour_rerun/.ov1-replay-spools/"
    "spool-b4fe5c1135284d7d94a708c587c1a044"
)
R4_RECEIPT = ROOT / "evidence/OV1-001/R4_NONPROMOTABLE_DIAGNOSTIC/OV1-001_R4_EVIDENCE_RECEIPT.json"
R4_RECEIPT_SHA256 = "1751677ef50cb42d34878c1e5d1ee71f59733d00fd69ee1d59929569c5b85209"
EXPECTED_SOURCE_IDENTITY = "6ae97bf0d0f9284e545cf6b95f3da055eeafb95388a23ae9509f4dddb598a367"
EXPECTED_SPOOL_MANIFEST_SHA256 = "3a9a6aee9c3b82966d4b42dffeacf4c191e09fd8c1ccb215361d7c99f79524f5"
PREFIXES = (10_000, 25_000, 50_000, 100_000)
SEGMENT_BUDGET_SECONDS = 180.0
PROGRESS_STEP_INTERVAL = 1024
PROGRESS_TIME_INTERVAL = 5.0
PROFILE_WINDOW_STEPS = 2048
OVERHEAD_STEPS = 2048
OVERHEAD_REPETITIONS = 3
PROGRESS_POLL_STEPS = 128
VIEW_DIGEST_PREFIX = 10_000
VIEW_DIGEST_MIN_REMAINING_SECONDS = 450.0
READ_BUDGET_BYTES = 64 * 1024**3
_SHA256_LEN = 64


def _atomic_json(path: Path, payload: dict[str, Any]) -> None:
    temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    encoded = json.dumps(payload, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
    with temporary.open("x", encoding="utf-8", newline="\n") as stream:
        stream.write(encoded)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temporary, path)


def _hash_file(path: Path) -> tuple[str, int]:
    digest = hashlib.sha256()
    size = 0
    with path.open("rb") as stream:
        while block := stream.read(1024 * 1024):
            digest.update(block)
            size += len(block)
    return digest.hexdigest(), size


def _read_receipt() -> dict[str, Any]:
    receipt_bytes = R4_RECEIPT.read_bytes()
    if hashlib.sha256(receipt_bytes).hexdigest() != R4_RECEIPT_SHA256:
        raise RuntimeError("committed R4 receipt identity changed")
    parsed = json.loads(receipt_bytes)
    if not isinstance(parsed, dict):
        raise RuntimeError("R4 evidence receipt must be a JSON object")
    receipt = cast(dict[str, Any], parsed)
    if (
        receipt["status_id"] != "OV1-001_R4_REPLAY_RESOURCE_QUALIFICATION_BLOCKED"
        or receipt["preserved_source"]["disposition"] != "NON_PROMOTABLE_DIAGNOSTIC_ONLY"
        or not receipt["preserved_source"]["hashes_identical_before_after"]
        or receipt["spool"]["manifest_sha256"] != EXPECTED_SPOOL_MANIFEST_SHA256
        or Path(receipt["spool"]["directory"]).resolve() != SPOOL.resolve()
    ):
        raise RuntimeError("R4 receipt does not authorize this exact diagnostic spool")
    return receipt


def _source_hashes(
    receipt: dict[str, Any], journal: DurableProgressJournal, *, label: str
) -> dict[str, str]:
    expected: dict[str, str] = receipt["preserved_source"]["source_hashes_after"]
    actual: dict[str, str] = {}
    journal.append(
        {
            "stage": f"SOURCE_HASHES_{label}",
            "raw_step_count": 0,
            "source_artifacts_verified": 0,
            "source_bytes_verified": 0,
            "process_cpu_seconds": time.process_time(),
        },
        force=True,
    )
    byte_count = 0
    for index, (name, expected_sha) in enumerate(sorted(expected.items()), start=1):
        path = SOURCE / name
        if path.is_symlink() or not path.is_file():
            raise RuntimeError(f"preserved source artifact is absent or linked: {name}")
        digest, size = _hash_file(path)
        if digest != expected_sha:
            raise RuntimeError(f"preserved source artifact hash changed: {name}")
        actual[name] = digest
        byte_count += size
        if index % 8 == 0 or index == len(expected):
            journal.append(
                {
                    "stage": f"SOURCE_HASHES_{label}",
                    "raw_step_count": 0,
                    "source_artifacts_verified": index,
                    "source_bytes_verified": byte_count,
                    "process_cpu_seconds": time.process_time(),
                },
                force=True,
            )
    return actual


class _ExistingSpoolBuilder:
    """R4 builder interface that revalidates and reuses the pinned R4 spool."""

    def __init__(
        self,
        spool_root: Path,
        source_identity: str | None,
        *,
        receipt: dict[str, Any],
        journal: DurableProgressJournal,
        process_started: float,
    ) -> None:
        self._receipt = receipt
        self._journal = journal
        self._process_started = process_started
        self._root = SPOOL.resolve(strict=True)
        if Path(spool_root).resolve() != self._root.parent:
            raise RuntimeError("replay requested a spool root outside the pinned R4 cache")
        if source_identity != EXPECTED_SOURCE_IDENTITY:
            raise RuntimeError("replay source identity differs from the pinned R4 identity")
        self._manifest_path = self._root / "spool-manifest.json"
        if self._manifest_path.is_symlink():
            raise RuntimeError("pinned spool manifest cannot be a symlink")
        self._manifest_bytes = self._manifest_path.read_bytes()
        self.manifest_sha256 = hashlib.sha256(self._manifest_bytes).hexdigest()
        if self.manifest_sha256 != EXPECTED_SPOOL_MANIFEST_SHA256:
            raise RuntimeError("published spool manifest hash differs from the R4 receipt")
        manifest_value = json.loads(self._manifest_bytes)
        if not isinstance(manifest_value, dict):
            raise RuntimeError("published spool manifest must be a JSON object")
        self.manifest = cast(dict[str, Any], manifest_value)
        if (canonical_json(self.manifest) + "\n").encode("utf-8") != self._manifest_bytes:
            raise RuntimeError("published spool manifest is not in canonical form")
        self._check_manifest_identity(source_identity)
        self.raw_count = 0
        self.normalized_count = 0
        self.source: _VerifiedReplaySource | None = None
        self._next_source_progress = 8192
        self._last_source_progress = time.monotonic()
        self._block_refs, self._page_refs, expected_names = self._parse_refs()
        self._verify_all_files(expected_names)

    def _check_manifest_identity(self, source_identity: str | None) -> None:
        manifest = self.manifest
        expected = self._receipt["spool"]
        if (
            manifest.get("format") != "ov1.verified_replay_spool.v1"
            or manifest.get("capture_session_id") != self._receipt["preserved_source"]["session_id"]
            or manifest.get("source_identity") != source_identity
            or manifest.get("raw_record_count")
            != self._receipt["preserved_source"]["raw_record_count"]
            or manifest.get("normalized_record_count")
            != self._receipt["preserved_source"]["normalized_record_count"]
            or manifest.get("block_target_bytes") != expected["block_target_bytes"]
            or manifest.get("index_page_entries") != 4096
            or manifest.get("raw_index_entry_bytes") != spool_module._RAW_INDEX.size
            or manifest.get("normalized_index_entry_bytes") != spool_module._NORMALIZED_INDEX.size
        ):
            raise RuntimeError("published spool manifest metadata differs from pinned R4 evidence")

    def _parse_refs(
        self,
    ) -> tuple[
        dict[str, tuple[_BlockRef, ...]],
        dict[str, tuple[_IndexPageRef, ...]],
        set[str],
    ]:
        manifest = self.manifest
        all_names: set[str] = set()
        block_refs: dict[str, tuple[_BlockRef, ...]] = {}
        page_refs: dict[str, tuple[_IndexPageRef, ...]] = {}
        for key in ("raw_blocks", "normalized_blocks"):
            refs: list[_BlockRef] = []
            for item in manifest[key]:
                name = item.get("name")
                size = item.get("size")
                digest = item.get("sha256")
                if (
                    not isinstance(name, str)
                    or Path(name).name != name
                    or "/" in name
                    or "\\" in name
                    or type(size) is not int
                    or size < 1
                    or size > spool_module._BLOCK_TARGET_BYTES
                    or not isinstance(digest, str)
                    or len(digest) != _SHA256_LEN
                ):
                    raise RuntimeError(f"invalid authenticated spool block reference: {key}")
                if name in all_names:
                    raise RuntimeError("spool manifest repeats an artifact name")
                all_names.add(name)
                refs.append(_BlockRef(name=name, size=size, sha256=digest))
            block_refs[key] = tuple(refs)
        for key in ("raw_index_pages", "normalized_index_pages"):
            refs_page: list[_IndexPageRef] = []
            for item in manifest[key]:
                name = item.get("name")
                count = item.get("count")
                digest = item.get("sha256")
                if (
                    not isinstance(name, str)
                    or Path(name).name != name
                    or "/" in name
                    or "\\" in name
                    or type(count) is not int
                    or not 1 <= count <= 4096
                    or not isinstance(digest, str)
                    or len(digest) != _SHA256_LEN
                ):
                    raise RuntimeError(f"invalid authenticated spool page reference: {key}")
                if name in all_names:
                    raise RuntimeError("spool manifest repeats an artifact name")
                all_names.add(name)
                refs_page.append(_IndexPageRef(name=name, count=count, sha256=digest))
            page_refs[key] = tuple(refs_page)
        return block_refs, page_refs, all_names

    def _verify_all_files(self, artifact_names: set[str]) -> None:
        started = time.perf_counter()
        expected_names = artifact_names | {"spool-manifest.json"}
        actual_names: set[str] = set()
        for path in self._root.iterdir():
            if path.is_symlink() or not path.is_file():
                raise RuntimeError("published spool contains a linked or non-file artifact")
            actual_names.add(path.name)
        if actual_names != expected_names:
            raise RuntimeError("published spool file set differs from its authenticated manifest")
        refs: list[tuple[str, int, str]] = []
        for key in ("raw_blocks", "normalized_blocks"):
            refs.extend((item.name, item.size, item.sha256) for item in self._block_refs[key])
        for key in ("raw_index_pages", "normalized_index_pages"):
            entry = (
                spool_module._RAW_INDEX
                if key == "raw_index_pages"
                else spool_module._NORMALIZED_INDEX
            )
            refs.extend(
                (item.name, item.count * entry.size, item.sha256) for item in self._page_refs[key]
            )
        bytes_verified = len(self._manifest_bytes)
        files_verified = 1
        total_files = len(expected_names)
        self._journal.append(
            {
                "stage": "SPOOL_AUTHENTICATION",
                "raw_step_count": 0,
                "spool_files_verified": files_verified,
                "spool_file_count": total_files,
                "spool_bytes_verified": bytes_verified,
                "process_cpu_seconds": time.process_time(),
            },
            force=True,
        )
        for name, expected_size, expected_sha in refs:
            path = self._root / name
            if path.is_symlink() or not path.is_file() or path.stat().st_size != expected_size:
                raise RuntimeError(f"spool artifact extent changed: {name}")
            digest, size = _hash_file(path)
            if size != expected_size or digest != expected_sha:
                raise RuntimeError(f"spool artifact authentication failed: {name}")
            files_verified += 1
            bytes_verified += size
            if files_verified % 32 == 0 or files_verified == total_files:
                self._journal.append(
                    {
                        "stage": "SPOOL_AUTHENTICATION",
                        "raw_step_count": 0,
                        "spool_files_verified": files_verified,
                        "spool_file_count": total_files,
                        "spool_bytes_verified": bytes_verified,
                        "process_cpu_seconds": time.process_time(),
                    },
                    force=True,
                )
        spool_receipt = self._receipt["spool"]
        if (
            files_verified != spool_receipt["file_count"]
            or bytes_verified != spool_receipt["total_bytes"]
        ):
            raise RuntimeError("spool file count/byte total differs from R4 evidence")
        self.spool_hash_seconds = time.perf_counter() - started

    def add_normalized(self, _line: bytes, _raw_sequence: int, _item_index: int) -> None:
        self.normalized_count += 1

    def add_raw(self, _line: bytes, normalized_start: int, normalized_count: int) -> None:
        if normalized_start + normalized_count != self.normalized_count:
            raise RuntimeError("source normalization extent does not match the reused spool")
        self.raw_count += 1
        now = time.monotonic()
        if self.raw_count >= self._next_source_progress or now - self._last_source_progress >= 5.0:
            self._journal.append(
                {
                    "stage": "SOURCE_DETERMINISTIC_NORMALIZATION",
                    "raw_step_count": 0,
                    "source_raw_records_verified": self.raw_count,
                    "source_normalized_records_verified": self.normalized_count,
                    "process_cpu_seconds": time.process_time(),
                },
                force=True,
            )
            self._next_source_progress = self.raw_count + 8192
            self._last_source_progress = now

    def publish(
        self,
        *,
        capture_session_id: str,
        source_identity: str,
        capture_manifest_sha256: str,
        session_manifest_sha256: str | None,
        normalized_sha256: str,
        raw_artifacts: tuple[tuple[int, int, str, str], ...] | list[tuple[int, int, str, str]],
    ) -> _VerifiedReplaySource:
        manifest = self.manifest
        expected_ranges = tuple(
            (
                row["first_record_sequence"],
                row["last_record_sequence"],
                row["artifact_id"],
                row["sha256"],
            )
            for row in manifest["raw_artifact_ranges"]
        )
        if (
            capture_session_id != manifest["capture_session_id"]
            or source_identity != manifest["source_identity"]
            or capture_manifest_sha256 != manifest["capture_manifest_sha256"]
            or session_manifest_sha256 != manifest["session_manifest_sha256"]
            or normalized_sha256 != manifest["normalized_sha256"]
            or tuple(raw_artifacts) != expected_ranges
            or self.raw_count != manifest["raw_record_count"]
            or self.normalized_count != manifest["normalized_record_count"]
        ):
            raise RuntimeError("verified source does not match the authenticated existing spool")
        self.source = _VerifiedReplaySource(
            root=self._root,
            session_id=capture_session_id,
            source_identity=source_identity,
            capture_manifest_sha256=capture_manifest_sha256,
            session_manifest_sha256=session_manifest_sha256,
            normalized_sha256=normalized_sha256,
            manifest_sha256=self.manifest_sha256,
            raw_count=self.raw_count,
            normalized_count=self.normalized_count,
            raw_artifact_ranges=expected_ranges,
            raw_blocks=self._block_refs["raw_blocks"],
            normalized_blocks=self._block_refs["normalized_blocks"],
            raw_pages=self._page_refs["raw_index_pages"],
            normalized_pages=self._page_refs["normalized_index_pages"],
            raw_entry=spool_module._RAW_INDEX,
            normalized_entry=spool_module._NORMALIZED_INDEX,
        )
        return self.source

    def leave_incomplete(self) -> None:
        return


class _ReplayMetrics:
    def __init__(self) -> None:
        self.source: _VerifiedReplaySource | None = None
        self.reset()

    def reset(self, source: _VerifiedReplaySource | None = None) -> None:
        if source is not None:
            self.source = source
            source.logical_read_bytes = 0
        self.block_requests = 0
        self.block_cache_hits = 0
        self.block_cache_misses = 0
        self.page_requests = 0
        self.page_cache_hits = 0
        self.page_cache_misses = 0
        self.block_authentications = 0
        self.page_authentications = 0
        self.auth_wall_seconds = 0.0
        self.auth_cpu_seconds = 0.0
        self.block_auth_wall_seconds = 0.0
        self.block_auth_cpu_seconds = 0.0
        self.page_auth_wall_seconds = 0.0
        self.page_auth_cpu_seconds = 0.0
        self.file_read_calls = 0
        self.file_read_bytes = 0
        self.file_read_wall_seconds = 0.0
        self.index_lookup_calls = 0
        self.index_lookup_wall_seconds = 0.0
        self.index_lookup_cpu_seconds = 0.0

    def snapshot(self) -> dict[str, int | float]:
        logical_bytes_read = self.source.logical_read_bytes if self.source is not None else 0
        return {
            "logical_bytes_read": logical_bytes_read,
            "block_requests": self.block_requests,
            "block_cache_hits": self.block_cache_hits,
            "block_cache_misses": self.block_cache_misses,
            "page_requests": self.page_requests,
            "page_cache_hits": self.page_cache_hits,
            "page_cache_misses": self.page_cache_misses,
            "authenticated_blocks_opened": self.block_authentications,
            "authenticated_pages_opened": self.page_authentications,
            "authenticated_file_read_calls": self.file_read_calls,
            "authenticated_file_read_bytes": self.file_read_bytes,
            "authentication_wall_seconds": self.auth_wall_seconds,
            "authentication_cpu_seconds": self.auth_cpu_seconds,
            "block_authentication_wall_seconds": self.block_auth_wall_seconds,
            "block_authentication_cpu_seconds": self.block_auth_cpu_seconds,
            "page_authentication_wall_seconds": self.page_auth_wall_seconds,
            "page_authentication_cpu_seconds": self.page_auth_cpu_seconds,
            "file_read_wall_seconds": self.file_read_wall_seconds,
            "index_lookup_calls": self.index_lookup_calls,
            "index_lookup_wall_seconds": self.index_lookup_wall_seconds,
            "index_lookup_cpu_seconds": self.index_lookup_cpu_seconds,
        }


class _ReadProbe:
    """Temporary profiling wrappers; replay authority behavior remains unchanged."""

    def __init__(self, metrics: _ReplayMetrics) -> None:
        self.metrics = metrics
        self._restorers: list[tuple[Any, str, Any]] = []

    def _replace(self, owner: Any, name: str, value: Any) -> None:
        self._restorers.append((owner, name, getattr(owner, name)))
        setattr(owner, name, value)

    def __enter__(self) -> _ReadProbe:
        metrics = self.metrics
        original_page = _VerifiedReplaySource._read_page
        original_block = _VerifiedReplaySource._read_block
        original_auth = _VerifiedReplaySource._read_authenticated
        original_index = _VerifiedReplaySource._index_row
        original_read_bytes = Path.read_bytes

        def measured_page(source: _VerifiedReplaySource, kind: str, page_id: int) -> bytes:
            metrics.page_requests += 1
            if (kind, page_id) in source._page_cache:
                metrics.page_cache_hits += 1
            else:
                metrics.page_cache_misses += 1
            return original_page(source, kind, page_id)

        def measured_block(source: _VerifiedReplaySource, kind: str, block_id: int) -> bytes:
            metrics.block_requests += 1
            if (kind, block_id) in source._block_cache:
                metrics.block_cache_hits += 1
            else:
                metrics.block_cache_misses += 1
            return original_block(source, kind, block_id)

        def measured_auth(
            source: _VerifiedReplaySource, name: str, size: int, expected_sha256: str
        ) -> bytes:
            started_wall = time.perf_counter()
            started_cpu = time.process_time()
            data = original_auth(source, name, size, expected_sha256)
            elapsed_wall = time.perf_counter() - started_wall
            elapsed_cpu = time.process_time() - started_cpu
            metrics.auth_wall_seconds += elapsed_wall
            metrics.auth_cpu_seconds += elapsed_cpu
            if "-index-" in name:
                metrics.page_authentications += 1
                metrics.page_auth_wall_seconds += elapsed_wall
                metrics.page_auth_cpu_seconds += elapsed_cpu
            else:
                metrics.block_authentications += 1
                metrics.block_auth_wall_seconds += elapsed_wall
                metrics.block_auth_cpu_seconds += elapsed_cpu
            return data

        def measured_index(
            source: _VerifiedReplaySource, kind: str, ordinal: int
        ) -> tuple[int, int, int, int, int]:
            started_wall = time.perf_counter()
            started_cpu = time.process_time()
            try:
                return original_index(source, kind, ordinal)
            finally:
                metrics.index_lookup_calls += 1
                metrics.index_lookup_wall_seconds += time.perf_counter() - started_wall
                metrics.index_lookup_cpu_seconds += time.process_time() - started_cpu

        def measured_read_bytes(path: Path) -> bytes:
            started = time.perf_counter()
            data = original_read_bytes(path)
            metrics.file_read_calls += 1
            metrics.file_read_bytes += len(data)
            metrics.file_read_wall_seconds += time.perf_counter() - started
            return data

        self._replace(_VerifiedReplaySource, "_read_page", measured_page)
        self._replace(_VerifiedReplaySource, "_read_block", measured_block)
        self._replace(_VerifiedReplaySource, "_read_authenticated", measured_auth)
        self._replace(_VerifiedReplaySource, "_index_row", measured_index)
        self._replace(Path, "read_bytes", measured_read_bytes)
        return self

    def __exit__(self, *_exc: object) -> None:
        for owner, name, original in reversed(self._restorers):
            setattr(owner, name, original)
        self._restorers.clear()


def _clear_source_caches(source: _VerifiedReplaySource) -> None:
    source._block_cache.clear()
    source._page_cache.clear()
    source.logical_read_bytes = 0


def _canonical_record_bytes(record: NormalizedMarketRecord) -> bytes:
    return canonical_json(record.model_dump(mode="json", exclude_none=False)).encode("utf-8")


def _checkpoint(
    journal: DurableProgressJournal,
    *,
    stage: str,
    pass_id: str,
    replay: VerifiedReplaySession | None,
    raw_step_count: int,
    normalized_emitted_count: int,
    metrics: _ReplayMetrics,
    process_started: float,
    force: bool = False,
) -> None:
    stats = metrics.snapshot()
    journal.append(
        {
            "stage": stage,
            "profile_pass": pass_id,
            "monotonic_elapsed_seconds": time.monotonic() - process_started,
            "raw_step_count": raw_step_count,
            "normalized_emitted_count": normalized_emitted_count,
            "current_raw_sequence": replay.current_arrival_sequence if replay else 0,
            "current_normalized_ordinal": normalized_emitted_count - 1,
            "process_cpu_seconds": time.process_time(),
            **stats,
        },
        force=force,
    )


def _run_overhead_arm(
    *,
    arm: str,
    replay: VerifiedReplaySession,
    source: _VerifiedReplaySource,
    journal: DurableProgressJournal,
    metrics: _ReplayMetrics,
    process_started: float,
    progress_pass: str,
) -> dict[str, Any]:
    count = 0
    emitted = 0
    started = time.perf_counter()
    if arm != "plain":
        journal.append(
            {
                "stage": "INSTRUMENTATION_OVERHEAD",
                "profile_pass": progress_pass,
                "monotonic_elapsed_seconds": time.monotonic() - process_started,
                "raw_step_count": 0,
                "normalized_emitted_count": 0,
                "current_raw_sequence": 0,
                "current_normalized_ordinal": -1,
                "process_cpu_seconds": time.process_time(),
            },
            force=True,
        )

    probe = _ReadProbe(metrics) if arm == "profiled" else nullcontext()
    with probe:
        while count < OVERHEAD_STEPS:
            step = replay.step()
            if step is None:
                raise RuntimeError("fixture prefix ended during overhead check")
            count += 1
            emitted += len(step.normalized_records)
            if arm == "profiled" and count % PROGRESS_POLL_STEPS == 0:
                _checkpoint(
                    journal,
                    stage="INSTRUMENTATION_OVERHEAD",
                    pass_id=progress_pass,
                    replay=replay,
                    raw_step_count=count,
                    normalized_emitted_count=emitted,
                    metrics=metrics,
                    process_started=process_started,
                )
            elif arm == "progress_only" and count % PROGRESS_POLL_STEPS == 0:
                journal.append(
                    {
                        "stage": "INSTRUMENTATION_OVERHEAD",
                        "profile_pass": progress_pass,
                        "monotonic_elapsed_seconds": time.monotonic() - process_started,
                        "raw_step_count": count,
                        "normalized_emitted_count": emitted,
                        "current_raw_sequence": replay.current_arrival_sequence,
                        "current_normalized_ordinal": emitted - 1,
                        "process_cpu_seconds": time.process_time(),
                    }
                )

    if arm == "profiled":
        _checkpoint(
            journal,
            stage="INSTRUMENTATION_OVERHEAD",
            pass_id=progress_pass,
            replay=replay,
            raw_step_count=count,
            normalized_emitted_count=emitted,
            metrics=metrics,
            process_started=process_started,
            force=True,
        )
    elif arm == "progress_only":
        journal.append(
            {
                "stage": "INSTRUMENTATION_OVERHEAD",
                "profile_pass": progress_pass,
                "monotonic_elapsed_seconds": time.monotonic() - process_started,
                "raw_step_count": count,
                "normalized_emitted_count": emitted,
                "current_raw_sequence": replay.current_arrival_sequence,
                "current_normalized_ordinal": emitted - 1,
                "process_cpu_seconds": time.process_time(),
            },
            force=True,
        )
    return {
        "wall_seconds": time.perf_counter() - started,
        "steps": count,
        "normalized_emitted": emitted,
        "logical_bytes_read": source.logical_read_bytes,
    }


def _run_overhead_check(
    *,
    source: _VerifiedReplaySource,
    journal: DurableProgressJournal,
    process_started: float,
) -> dict[str, Any]:
    durations: dict[str, list[float]] = {"plain": [], "progress_only": [], "profiled": []}
    details: list[dict[str, Any]] = []
    metrics = _ReplayMetrics()

    for repetition in range(OVERHEAD_REPETITIONS):
        all_arms: tuple[str, ...] = ("plain", "progress_only", "profiled")
        arm_order = all_arms
        arm_order = arm_order[repetition:] + arm_order[:repetition]
        pair: dict[str, Any] = {"repetition": repetition, "execution_order": list(arm_order)}
        for arm in arm_order:
            replay = VerifiedReplaySession.from_directory(SOURCE)
            _clear_source_caches(source)
            metrics.reset(source)
            result = _run_overhead_arm(
                arm=arm,
                replay=replay,
                source=source,
                journal=journal,
                metrics=metrics,
                process_started=process_started,
                progress_pass=f"overhead-{repetition}-{arm}",
            )
            durations[arm].append(result["wall_seconds"])
            pair[f"{arm}_seconds"] = result["wall_seconds"]
            pair[f"{arm}_normalized_emitted"] = result["normalized_emitted"]
            pair[f"{arm}_logical_bytes_read"] = result["logical_bytes_read"]
        if len({pair[f"{arm}_normalized_emitted"] for arm in durations}) != 1:
            raise RuntimeError("overhead arms emitted different normalized record counts")
        if len({pair[f"{arm}_logical_bytes_read"] for arm in durations}) != 1:
            raise RuntimeError("overhead arms read different authenticated spool extents")
        details.append(pair)

    plain_median = statistics.median(durations["plain"])
    progress_median = statistics.median(durations["progress_only"])
    profiled_median = statistics.median(durations["profiled"])
    progress_ratio = progress_median / plain_median - 1.0
    profiled_ratio = profiled_median / plain_median - 1.0
    return {
        "fixture": (
            "same authenticated R4 spool, 2,048-step prefix, caches cleared before each pass"
        ),
        "repetitions": OVERHEAD_REPETITIONS,
        "plain_wall_seconds": durations["plain"],
        "progress_only_wall_seconds": durations["progress_only"],
        "profiled_wall_seconds": durations["profiled"],
        "plain_median_seconds": plain_median,
        "progress_only_median_seconds": progress_median,
        "profiled_median_seconds": profiled_median,
        "progress_overhead_ratio": progress_ratio,
        "profile_probe_and_progress_overhead_ratio": profiled_ratio,
        "overhead_limit_ratio": 0.05,
        "passed": progress_ratio <= 0.05,
        "profile_probe_overhead_reported_separately": True,
        "details": details,
    }


def _profile_category(filename: str, name: str) -> str:
    value = f"{filename} {name}".lower()
    if "_read_authenticated" in value:
        return "A authentication/hash"
    if "_hashlib" in value or "openssl_sha256" in value:
        return "A authentication/hash calls"
    if "_index_row" in value or "_read_page" in value or "_read_block" in value:
        return "B index lookup/page/block cache"
    if "read_bytes" in value or "_read_frame" in value or "io." in value:
        return "C file seek/read"
    if "json/encoder" in value or ("json" in filename.lower() and name == "dumps"):
        return "K canonical serialization/digest"
    if ("json" in filename.lower() and name in {"load", "loads"}) or "json/decoder" in value:
        return "D JSON decoding"
    if "model_validate" in value or "pydantic" in value:
        return "E Pydantic/model construction"
    if "read_raw_record" in value:
        return "F raw record validation"
    if "read_normalized_record" in value:
        return "G normalized record reconstruction"
    if "model_copy" in value or "sourcebackedrecordsequence" in value:
        return "H source-backed detachment/copy"
    if "trusted_state_for" in value or name == "step":
        return "I replay hidden-state/mint checks"
    if "iter_normalized_records" in value or "lifecycle" in value or "continuity" in value:
        return "J lifecycle/gap/continuity checks"
    if "canonical_json" in value or "sha256_text" in value or "json.dumps" in value:
        return "K canonical serialization/digest"
    return "L other"


def _cpu_profile(
    *,
    source: _VerifiedReplaySource,
    journal: DurableProgressJournal,
    metrics: _ReplayMetrics,
    process_started: float,
    signature: bool,
) -> dict[str, Any]:
    pass_id = "cprofile-signature" if signature else "cprofile-step-only"
    replay = VerifiedReplaySession.from_directory(SOURCE)
    _clear_source_caches(source)
    metrics.reset(source)
    profile = cProfile.Profile(timer=time.process_time)
    normalized_count = 0
    digest = hashlib.sha256() if signature else None
    profiler_started_wall = time.perf_counter()
    profiler_started_cpu = time.process_time()
    with _ReadProbe(metrics):
        profile.enable()
        for count in range(1, PROFILE_WINDOW_STEPS + 1):
            step = replay.step()
            if step is None:
                raise RuntimeError("CPU profile window exceeded the replay source")
            normalized_count += len(step.normalized_records)
            if digest is not None:
                digest.update(canonical_json(step.raw_record).encode("utf-8"))
                digest.update(b"\n")
                for record in step.normalized_records:
                    digest.update(_canonical_record_bytes(record))
                    digest.update(b"\n")
            if count % PROGRESS_POLL_STEPS == 0:
                _checkpoint(
                    journal,
                    stage="CPU_PROFILE",
                    pass_id=pass_id,
                    replay=replay,
                    raw_step_count=count,
                    normalized_emitted_count=normalized_count,
                    metrics=metrics,
                    process_started=process_started,
                )
        profile.disable()
    elapsed_wall = time.perf_counter() - profiler_started_wall
    elapsed_cpu = time.process_time() - profiler_started_cpu
    stats = pstats.Stats(profile)
    function_rows: list[dict[str, Any]] = []
    category_cpu: dict[str, float] = {}
    total_function_cpu = 0.0
    profile_stats = cast(Any, stats).stats
    for (filename, line, name), (
        primitive_calls,
        calls,
        exclusive,
        cumulative,
        _callers,
    ) in profile_stats.items():
        total_function_cpu += exclusive
        category = _profile_category(filename, name)
        category_cpu[category] = category_cpu.get(category, 0.0) + exclusive
        function_rows.append(
            {
                "file": filename,
                "line": line,
                "function": name,
                "calls": calls,
                "primitive_calls": primitive_calls,
                "exclusive_cpu_seconds": exclusive,
                "cumulative_cpu_seconds": cumulative,
                "category": category,
            }
        )
    function_rows.sort(key=lambda row: row["exclusive_cpu_seconds"], reverse=True)
    categories = [
        {
            "category": key,
            "exclusive_cpu_seconds": seconds,
            "exclusive_cpu_percent": 100.0 * seconds / total_function_cpu
            if total_function_cpu
            else 0.0,
        }
        for key, seconds in sorted(category_cpu.items(), key=lambda item: item[1], reverse=True)
    ]
    category_names = {
        "A": "A authentication/hash",
        "A2": "A authentication/hash calls",
        "B": "B index lookup/page/block cache",
        "C": "C file seek/read",
        "D": "D JSON decoding",
        "E": "E Pydantic/model construction",
        "F": "F raw record validation",
        "G": "G normalized record reconstruction",
        "H": "H source-backed detachment/copy",
        "I": "I replay hidden-state/mint checks",
        "J": "J lifecycle/gap/continuity checks",
        "K": "K canonical serialization/digest",
        "L": "L other",
    }
    by_name = {row["category"]: row for row in categories}
    categories = [
        by_name.get(
            category_name,
            {
                "category": category_name,
                "exclusive_cpu_seconds": 0.0,
                "exclusive_cpu_percent": 0.0,
            },
        )
        for category_name in category_names.values()
    ]
    return {
        "profile_pass": pass_id,
        "steps": PROFILE_WINDOW_STEPS,
        "normalized_emitted": normalized_count,
        "signature_included": signature,
        "wall_seconds": elapsed_wall,
        "process_cpu_seconds": elapsed_cpu,
        "raw_steps_per_second": PROFILE_WINDOW_STEPS / elapsed_wall,
        "normalized_per_second": normalized_count / elapsed_wall,
        "signature_sha256": digest.hexdigest() if digest is not None else None,
        "metrics": metrics.snapshot(),
        "category_cpu_exclusive": categories,
        "top_functions": function_rows[:40],
    }


def _measure_decode_components(source: _VerifiedReplaySource) -> dict[str, Any]:
    raw_bytes = source.read_raw_line(1).rstrip(b"\n")
    normalized_bytes = source.read_normalized_line(0, extent=source.normalized_count)[0].rstrip(
        b"\n"
    )
    json.loads(raw_bytes)
    json.loads(normalized_bytes)
    raw_model = RawCaptureRecord.model_validate_json(raw_bytes)
    normalized_model = NormalizedMarketRecord.model_validate_json(normalized_bytes)
    raw_mapping = raw_model.model_dump(mode="python")
    normalized_mapping = normalized_model.model_dump(mode="python")
    loops = 300

    def measure(operation: Callable[[], Any]) -> dict[str, float]:
        cpu_started = time.process_time()
        wall_started = time.perf_counter()
        for _ in range(loops):
            operation()
        wall = time.perf_counter() - wall_started
        cpu = time.process_time() - cpu_started
        return {
            "loops": loops,
            "wall_seconds": wall,
            "cpu_seconds": cpu,
            "cpu_microseconds_per_record": cpu * 1e6 / loops,
        }

    return {
        "raw_json_decode": measure(lambda: json.loads(raw_bytes)),
        "normalized_json_decode": measure(lambda: json.loads(normalized_bytes)),
        "raw_model_construction_from_mapping": measure(
            lambda: RawCaptureRecord.model_validate(raw_mapping)
        ),
        "normalized_model_construction_from_mapping": measure(
            lambda: NormalizedMarketRecord.model_validate(normalized_mapping)
        ),
        "raw_combined_model_validate_json": measure(
            lambda: RawCaptureRecord.model_validate_json(raw_bytes)
        ),
        "normalized_combined_model_validate_json": measure(
            lambda: NormalizedMarketRecord.model_validate_json(normalized_bytes)
        ),
        "raw_canonical_serialization": measure(lambda: canonical_json(raw_model)),
        "normalized_canonical_serialization": measure(lambda: canonical_json(normalized_model)),
    }


def _view_digest_profile(
    *,
    source: _VerifiedReplaySource,
    journal: DurableProgressJournal,
    metrics: _ReplayMetrics,
    process_started: float,
) -> dict[str, Any]:
    replay = VerifiedReplaySession.from_directory(SOURCE)
    _clear_source_caches(source)
    metrics.reset(source)
    normalized_count = 0
    for count in range(1, VIEW_DIGEST_PREFIX + 1):
        step = replay.step()
        if step is None:
            raise RuntimeError("view digest profiling prefix exceeded replay source")
        normalized_count += len(step.normalized_records)
        if count % PROGRESS_POLL_STEPS == 0:
            _checkpoint(
                journal,
                stage="VIEW_DIGEST_PREFIX_BUILD",
                pass_id=f"view-prefix-{VIEW_DIGEST_PREFIX}",
                replay=replay,
                raw_step_count=count,
                normalized_emitted_count=normalized_count,
                metrics=metrics,
                process_started=process_started,
            )
    if replay.current_arrival_sequence != VIEW_DIGEST_PREFIX:
        raise RuntimeError("view digest profile did not reach its declared raw prefix")
    _checkpoint(
        journal,
        stage="VIEW_DIGEST_PREFIX_BUILD",
        pass_id=f"view-prefix-{VIEW_DIGEST_PREFIX}",
        replay=replay,
        raw_step_count=VIEW_DIGEST_PREFIX,
        normalized_emitted_count=normalized_count,
        metrics=metrics,
        process_started=process_started,
        force=True,
    )

    _clear_source_caches(source)
    metrics.reset(source)
    digest_started_wall = time.perf_counter()
    digest_started_cpu = time.process_time()
    with _ReadProbe(metrics):
        view = replay.authoritative_view()
    digest_wall = time.perf_counter() - digest_started_wall
    digest_cpu = time.process_time() - digest_started_cpu
    digest_metrics = metrics.snapshot()
    digest_logical_bytes = source.logical_read_bytes
    if view.arrival_sequence != VIEW_DIGEST_PREFIX or len(view.records) != normalized_count:
        raise RuntimeError("view digest profile minted an inconsistent bounded prefix")

    _clear_source_caches(source)
    metrics.reset(source)
    content_hash = hashlib.sha256()
    content_started_wall = time.perf_counter()
    content_started_cpu = time.process_time()
    content_count = 0
    _checkpoint(
        journal,
        stage="VIEW_CONTENT_IDENTITY",
        pass_id=f"view-content-{VIEW_DIGEST_PREFIX}",
        replay=replay,
        raw_step_count=0,
        normalized_emitted_count=0,
        metrics=metrics,
        process_started=process_started,
        force=True,
    )
    with _ReadProbe(metrics):
        for record in view.records:
            content_hash.update(_canonical_record_bytes(record))
            content_hash.update(b"\n")
            content_count += 1
            if content_count % 1024 == 0:
                _checkpoint(
                    journal,
                    stage="VIEW_CONTENT_IDENTITY",
                    pass_id=f"view-content-{VIEW_DIGEST_PREFIX}",
                    replay=replay,
                    raw_step_count=VIEW_DIGEST_PREFIX,
                    normalized_emitted_count=content_count,
                    metrics=metrics,
                    process_started=process_started,
                )
    content_wall = time.perf_counter() - content_started_wall
    content_cpu = time.process_time() - content_started_cpu
    if content_count != normalized_count:
        raise RuntimeError("view content identity did not consume its declared prefix")
    _checkpoint(
        journal,
        stage="VIEW_CONTENT_IDENTITY",
        pass_id=f"view-content-{VIEW_DIGEST_PREFIX}",
        replay=replay,
        raw_step_count=VIEW_DIGEST_PREFIX,
        normalized_emitted_count=content_count,
        metrics=metrics,
        process_started=process_started,
        force=True,
    )
    diagnostic_metrics = _ReplayMetrics()
    diagnostic_metrics.reset(source)
    diagnostic_started_wall = time.perf_counter()
    diagnostic_started_cpu = time.process_time()
    journal.append(
        {
            "stage": "BOUNDED_VIEW_DIAGNOSTICS",
            "profile_pass": f"diagnostics-through-{VIEW_DIGEST_PREFIX}",
            "monotonic_elapsed_seconds": time.monotonic() - process_started,
            "raw_step_count": VIEW_DIGEST_PREFIX,
            "normalized_emitted_count": normalized_count,
            "current_raw_sequence": replay.current_arrival_sequence,
            "current_normalized_ordinal": normalized_count - 1,
            "process_cpu_seconds": time.process_time(),
        },
        force=True,
    )
    from tools.market_data.qualify_r4_replay import _diagnostics

    with _ReadProbe(diagnostic_metrics):
        diagnostic_result = _diagnostics(replay, view)
    diagnostic_wall = time.perf_counter() - diagnostic_started_wall
    diagnostic_cpu = time.process_time() - diagnostic_started_cpu
    diagnostics = {
        "result": "PASS",
        "bounded_prefix_raw_sequence": VIEW_DIGEST_PREFIX,
        "wall_seconds": diagnostic_wall,
        "process_cpu_seconds": diagnostic_cpu,
        "q_expiry_slices": len(diagnostic_result["q"]["slices"]),
        "p_star_validity": diagnostic_result["p_star"]["validity"],
        "p_star_pair_count": len(diagnostic_result["p_star"]["pairs"]),
        "execution_option_rows": len(diagnostic_result["execution_000f"]["options"]),
        "orders_sent": diagnostic_result["execution_000f"]["orders_sent"],
        "metrics": diagnostic_metrics.snapshot(),
        "methodology_changed": False,
    }
    return {
        "result": "PASS",
        "prefix_raw_sequence": VIEW_DIGEST_PREFIX,
        "prefix_normalized_extent": normalized_count,
        "view_records_materialized": False,
        "prefix_sha256": view.prefix_sha256,
        "digest_wall_seconds": digest_wall,
        "digest_process_cpu_seconds": digest_cpu,
        "view_content_identity_sha256": content_hash.hexdigest(),
        "view_content_identity_wall_seconds": content_wall,
        "view_content_identity_process_cpu_seconds": content_cpu,
        "view_content_identity_records": content_count,
        "prefix_digest_logical_bytes_read": digest_logical_bytes,
        "prefix_digest_metrics": digest_metrics,
        "view_content_identity_logical_bytes_read": source.logical_read_bytes,
        "view_content_identity_metrics": metrics.snapshot(),
        "bounded_view_diagnostics": diagnostics,
        "digest_formula_changed": False,
    }


def _run_ladder(
    *,
    source: _VerifiedReplaySource,
    journal: DurableProgressJournal,
    metrics: _ReplayMetrics,
    process_started: float,
    prefixes: tuple[int, ...],
    segment_budget_seconds: float,
    signature: bool,
) -> dict[str, Any]:
    replay = VerifiedReplaySession.from_directory(SOURCE)
    _clear_source_caches(source)
    metrics.reset(source)
    results: list[dict[str, Any]] = []
    normalized_total = 0
    start_sequence = 0
    digest = hashlib.sha256() if signature else None
    with _ReadProbe(metrics):
        for target in prefixes:
            if target <= start_sequence or target > replay.final_arrival_sequence:
                raise ValueError("profiling prefixes must be increasing and within the source")
            pass_id = f"{'signature' if signature else 'step-only'}-through-{target}"
            _checkpoint(
                journal,
                stage="SIGNATURE_LADDER" if signature else "STEP_LADDER",
                pass_id=pass_id,
                replay=replay,
                raw_step_count=0,
                normalized_emitted_count=normalized_total,
                metrics=metrics,
                process_started=process_started,
                force=True,
            )
            before_metrics = metrics.snapshot()
            before_norm = normalized_total
            segment_started = time.perf_counter()
            segment_cpu_started = time.process_time()
            current = start_sequence
            next_checkpoint = PROGRESS_STEP_INTERVAL
            completed = True
            while current < target:
                step = replay.step()
                if step is None:
                    raise RuntimeError("step ladder reached EOF before its requested prefix")
                current += 1
                normalized_total += len(step.normalized_records)
                if digest is not None:
                    digest.update(canonical_json(step.raw_record).encode("utf-8"))
                    digest.update(b"\n")
                    for record in step.normalized_records:
                        digest.update(_canonical_record_bytes(record))
                        digest.update(b"\n")
                if current % PROGRESS_POLL_STEPS == 0:
                    _checkpoint(
                        journal,
                        stage="SIGNATURE_LADDER" if signature else "STEP_LADDER",
                        pass_id=pass_id,
                        replay=replay,
                        raw_step_count=current - start_sequence,
                        normalized_emitted_count=normalized_total,
                        metrics=metrics,
                        process_started=process_started,
                    )
                if current >= next_checkpoint:
                    elapsed = time.perf_counter() - segment_started
                    next_checkpoint += PROGRESS_STEP_INTERVAL
                    if elapsed >= segment_budget_seconds:
                        completed = False
                        break
            wall = time.perf_counter() - segment_started
            cpu = time.process_time() - segment_cpu_started
            after_metrics = metrics.snapshot()
            delta = {
                key: after_metrics[key] - before_metrics[key]
                for key in before_metrics
                if isinstance(after_metrics[key], (int, float))
                and isinstance(before_metrics[key], (int, float))
            }
            actual_steps = current - start_sequence
            actual_norm = normalized_total - before_norm
            results.append(
                {
                    "target_raw_sequence": target,
                    "start_raw_sequence_exclusive": start_sequence,
                    "end_raw_sequence_inclusive": current,
                    "completed": completed and current == target,
                    "signature_included": signature,
                    "signature_sha256": digest.copy().hexdigest() if digest else None,
                    "wall_seconds": wall,
                    "process_cpu_seconds": cpu,
                    "cpu_utilization_percent": 100.0 * cpu / wall if wall else 0.0,
                    "raw_steps": actual_steps,
                    "normalized_emitted": actual_norm,
                    "raw_steps_per_second": actual_steps / wall if wall else 0.0,
                    "normalized_per_second": actual_norm / wall if wall else 0.0,
                    "metrics_delta": delta,
                }
            )
            _checkpoint(
                journal,
                stage="SIGNATURE_LADDER" if signature else "STEP_LADDER",
                pass_id=pass_id,
                replay=replay,
                raw_step_count=actual_steps,
                normalized_emitted_count=normalized_total,
                metrics=metrics,
                process_started=process_started,
                force=True,
            )
            start_sequence = current
            if not completed or current != target:
                return {
                    "signature_included": signature,
                    "signature_sha256": digest.hexdigest() if digest else None,
                    "results": results,
                    "completed_prefixes": [
                        row["target_raw_sequence"] for row in results if row["completed"]
                    ],
                    "stopped_at_raw_sequence": current,
                    "stop_reason": "SEGMENT_TIME_BUDGET",
                }
    return {
        "signature_included": signature,
        "signature_sha256": digest.hexdigest() if digest else None,
        "results": results,
        "completed_prefixes": [row["target_raw_sequence"] for row in results if row["completed"]],
        "stopped_at_raw_sequence": start_sequence,
        "stop_reason": None,
    }


def run_profile(output: Path, *, mode: str, segment_budget_seconds: float) -> dict[str, Any]:
    if mode not in {"baseline", "after"}:
        raise ValueError("mode must be baseline or after")
    if output.exists() and any(output.iterdir()):
        raise FileExistsError(f"refusing to overwrite nonempty profiling output: {output}")
    output.mkdir(parents=True, exist_ok=True)
    process_started = time.monotonic()
    process_cpu_started = time.process_time()
    progress_path = output / "progress.jsonl"
    report_path = output / "profile-report.json"
    journal = DurableProgressJournal(
        progress_path,
        every_steps=PROGRESS_STEP_INTERVAL,
        every_seconds=PROGRESS_TIME_INTERVAL,
    )
    report: dict[str, Any] = {
        "task_id": "OV1-001-R4A_CPU_BOUND_REPLAY_PROFILING_AND_BOUNDED_THROUGHPUT_REPAIR",
        "mode": mode,
        "result": "RUNNING",
        "source_session_id": "20260930T120436Z-adc7adb1b7",
        "source_run_id": "20260930T120436Z-8d299d9396",
        "source_identity": EXPECTED_SOURCE_IDENTITY,
        "spool_manifest_sha256": EXPECTED_SPOOL_MANIFEST_SHA256,
        "profiler": {
            "tool": "cProfile",
            "timer": "time.process_time",
            "profile_window_steps": PROFILE_WINDOW_STEPS,
            "progress_every_steps": PROGRESS_STEP_INTERVAL,
            "progress_every_seconds": PROGRESS_TIME_INTERVAL,
            "progress_fsync_per_checkpoint": True,
            "prefixes": list(PREFIXES),
            "segment_budget_seconds": segment_budget_seconds,
            "watchdog_seconds": 1500,
            "views_during_step_ladder": False,
            "signature_ladder": True,
        },
    }
    journal.append(
        {
            "stage": "STARTING",
            "profile_pass": mode,
            "monotonic_elapsed_seconds": 0.0,
            "raw_step_count": 0,
            "normalized_emitted_count": 0,
            "current_raw_sequence": 0,
            "current_normalized_ordinal": -1,
            "process_cpu_seconds": time.process_time(),
            "authenticated_blocks_opened": 0,
            "authenticated_pages_opened": 0,
            "logical_bytes_read": 0,
            "block_cache_hits": 0,
            "block_cache_misses": 0,
            "index_cache_hits": 0,
            "index_cache_misses": 0,
        },
        force=True,
    )
    try:
        receipt = _read_receipt()
        source_hashes_before = _source_hashes(receipt, journal, label="BEFORE")
        reuse_builders: list[_ExistingSpoolBuilder] = []

        class ReuseBuilder(_ExistingSpoolBuilder):
            def __init__(self, spool_root: Path, source_identity: str | None) -> None:
                super().__init__(
                    spool_root,
                    source_identity,
                    receipt=receipt,
                    journal=journal,
                    process_started=process_started,
                )
                reuse_builders.append(self)

        _checkpoint(
            journal,
            stage="SOURCE_VERIFY_AND_REUSE_SPOOL",
            pass_id=mode,
            replay=None,
            raw_step_count=0,
            normalized_emitted_count=0,
            metrics=_ReplayMetrics(),
            process_started=process_started,
            force=True,
        )
        builder_attribute = "ReplaySpoolBuilder"
        original_builder = normalize_module.__dict__[builder_attribute]
        normalize_module.__dict__[builder_attribute] = ReuseBuilder
        source_verify_started_wall = time.perf_counter()
        source_verify_started_cpu = time.process_time()
        try:
            replay = VerifiedReplaySession.from_directory(SOURCE)
        finally:
            normalize_module.__dict__[builder_attribute] = original_builder
        source_verify_wall = time.perf_counter() - source_verify_started_wall
        source_verify_cpu = time.process_time() - source_verify_started_cpu
        if not reuse_builders or reuse_builders[-1].source is None:
            raise RuntimeError("existing spool reuse did not mint a verified source")
        source = reuse_builders[-1].source
        if (
            replay.verified_source_identity != EXPECTED_SOURCE_IDENTITY
            or replay.final_arrival_sequence != source.raw_count
            or source.manifest_sha256 != EXPECTED_SPOOL_MANIFEST_SHA256
        ):
            raise RuntimeError("verified replay does not match the pinned source/spool")
        report["source_verification"] = {
            "result": "PASS",
            "source_stream_verify_and_deterministic_normalization_wall_seconds": source_verify_wall,
            "source_stream_verify_and_deterministic_normalization_cpu_seconds": source_verify_cpu,
            "spool_integrity_validation_wall_seconds": reuse_builders[-1].spool_hash_seconds,
            "verified_source_identity": replay.verified_source_identity,
            "spool_rebuilt": False,
            "spool_file_count": receipt["spool"]["file_count"],
            "spool_total_bytes": receipt["spool"]["total_bytes"],
        }
        metrics = _ReplayMetrics()
        overhead = _run_overhead_check(
            source=source,
            journal=journal,
            process_started=process_started,
        )
        report["instrumentation_overhead"] = overhead
        if not overhead["passed"]:
            report["result"] = "STOPPED_INSTRUMENTATION_OVERHEAD_TOO_HIGH"
            report["reason"] = (
                "durable progress/metric instrumentation exceeded the 5% fixture limit"
            )
            report["source_hashes_before"] = source_hashes_before
            report["source_hashes_after"] = _source_hashes(receipt, journal, label="AFTER")
            journal.close()
            report["elapsed_seconds"] = time.monotonic() - process_started
            _atomic_json(report_path, report)
            return report

        decode_started_wall = time.perf_counter()
        decode_started_cpu = time.process_time()
        decode_components = _measure_decode_components(source)
        report["decode_serialization_microbench"] = {
            "elapsed_wall_seconds": time.perf_counter() - decode_started_wall,
            "elapsed_cpu_seconds": time.process_time() - decode_started_cpu,
            "components": decode_components,
        }

        metrics.reset(source)
        report["cpu_profiles"] = [
            _cpu_profile(
                source=source,
                journal=journal,
                metrics=metrics,
                process_started=process_started,
                signature=False,
            ),
            _cpu_profile(
                source=source,
                journal=journal,
                metrics=metrics,
                process_started=process_started,
                signature=True,
            ),
        ]
        report["step_ladder"] = _run_ladder(
            source=source,
            journal=journal,
            metrics=metrics,
            process_started=process_started,
            prefixes=PREFIXES,
            segment_budget_seconds=segment_budget_seconds,
            signature=False,
        )
        report["signature_ladder"] = _run_ladder(
            source=source,
            journal=journal,
            metrics=metrics,
            process_started=process_started,
            prefixes=PREFIXES,
            segment_budget_seconds=segment_budget_seconds,
            signature=True,
        )

        remaining_budget = 1500.0 - (time.monotonic() - process_started)
        if (
            report["step_ladder"]["stop_reason"] is not None
            or report["signature_ladder"]["stop_reason"] is not None
        ):
            report["view_digest_profile"] = {
                "result": "SKIPPED_LADDER_INCOMPLETE",
                "remaining_wall_budget_seconds": remaining_budget,
            }
        elif remaining_budget < VIEW_DIGEST_MIN_REMAINING_SECONDS:
            report["view_digest_profile"] = {
                "result": "SKIPPED_OVERALL_RUNTIME_GUARD",
                "remaining_wall_budget_seconds": remaining_budget,
                "required_minimum_remaining_seconds": VIEW_DIGEST_MIN_REMAINING_SECONDS,
            }
        else:
            report["view_digest_profile"] = _view_digest_profile(
                source=source,
                journal=journal,
                metrics=metrics,
                process_started=process_started,
            )

        source_hashes_after = _source_hashes(receipt, journal, label="AFTER")
        if source_hashes_before != source_hashes_after:
            raise RuntimeError("preserved source hashes changed during profiling")
        # Reauthenticate all spool artifacts after the profile without rebuilding them.
        post_spool = _ExistingSpoolBuilder(
            SPOOL.parent,
            EXPECTED_SOURCE_IDENTITY,
            receipt=receipt,
            journal=journal,
            process_started=process_started,
        )
        report["source_hashes_before"] = source_hashes_before
        report["source_hashes_after"] = source_hashes_after
        report["spool_preservation"] = {
            "result": "PASS",
            "manifest_sha256_after": post_spool.manifest_sha256,
            "all_manifest_files_rehashed_after_profile": True,
        }
        report["result"] = (
            "PROFILE_COMPLETE"
            if report["step_ladder"]["stop_reason"] is None
            and report["signature_ladder"]["stop_reason"] is None
            else "PROFILE_LADDER_TIME_BUDGET_REACHED"
        )
        report["elapsed_seconds"] = time.monotonic() - process_started
        report["process_cpu_seconds"] = time.process_time() - process_cpu_started
        report["full_run_retry_decision"] = "NOT_AUTHORIZED_IN_R4A; bounded profiling only"
        journal.close()
        _atomic_json(report_path, report)
        return report
    except Exception as exc:
        report["result"] = "FAIL"
        report["failure"] = f"{type(exc).__name__}: {exc}"
        report["elapsed_seconds"] = time.monotonic() - process_started
        report["process_cpu_seconds"] = time.process_time() - process_cpu_started
        try:
            journal.close()
        finally:
            _atomic_json(report_path, report)
        raise


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=("baseline", "after"), required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--segment-budget-seconds", type=float, default=SEGMENT_BUDGET_SECONDS)
    args = parser.parse_args()
    result = run_profile(
        args.output,
        mode=args.mode,
        segment_budget_seconds=args.segment_budget_seconds,
    )
    print(
        json.dumps(
            {
                key: result[key]
                for key in ("mode", "result", "elapsed_seconds", "source_identity")
                if key in result
            },
            sort_keys=True,
        ),
        flush=True,
    )
    return (
        0 if result["result"] in {"PROFILE_COMPLETE", "PROFILE_LADDER_TIME_BUDGET_REACHED"} else 2
    )


if __name__ == "__main__":
    raise SystemExit(main())
