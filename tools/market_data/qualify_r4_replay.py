"""One-shot preserved-source qualification for OV1-001 R4.

Run only under the external RSS/time/disk watchdog in
run_r4_qualification.ps1. This tool never opens a network connection.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
import time
from collections import Counter
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import ExitStack, contextmanager
from dataclasses import asdict, dataclass, field
from datetime import datetime
from decimal import Decimal
from itertools import islice
from pathlib import Path
from types import MappingProxyType
from typing import Any, cast, overload
from unittest.mock import patch
from weakref import ReferenceType, WeakKeyDictionary
from weakref import ref as weakref_ref

if str(Path(__file__).resolve().parents[2]) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from ov1.execution import economics as economics_module
from ov1.execution.economics import (
    ExecutionEconomicsError,
    ExecutionFailureCode,
    LiquidityRole,
    OrderSide,
    estimate_option_trading_fee,
    load_public_standard_option_fee_schedule,
    marketable_cost_breakdown,
    resolve_option_quotes,
    unknown_cost,
    walk_marketable_order,
)
from ov1.hedge import baseline as hedge_module
from ov1.hedge.baseline import HedgeInstrumentKind, resolve_hedge_market
from ov1.market import normalize as normalize_module
from ov1.market.data import (
    CAUSAL_ORDERING_CONTRACT_VERSION,
    NormalizedCaptureEvent,
    NormalizedFuturePerpState,
    NormalizedIndexPrice,
    NormalizedInstrument,
    NormalizedMarketRecord,
    NormalizedOptionBook,
    NormalizedOptionTicker,
    canonical_json,
)
from ov1.market.normalize import ReplayCursorValidationError, VerifiedReplaySession
from ov1.market.replay_spool import ReplaySpoolBuilder, _VerifiedReplaySource
from ov1.market.storage import CaptureIntegrityError
from ov1.quant import surface as surface_module
from ov1.quant.contracts import require_causal_view
from ov1.quant.forecasting import physical as physical_module
from ov1.quant.forecasting.physical import estimate_physical_distribution
from ov1.quant.surface import (
    DiscountSource,
    ForwardSource,
    build_minimum_surface_slice,
    make_forward_discount_state,
)
from tools.market_data.r4_resource_plan import (
    PINNED_PLAN_SHA256,
    CumulativeIOGuard,
    ResourcePlanError,
    assert_deadline_agreement,
    derive_deadline_ns,
    load_resource_plan,
    validate_monotonic_origin,
)

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_SOURCE = ROOT / "evidence/OV1-001/public_four_hour_rerun/" / "20260930T120436Z-adc7adb1b7"
DEFAULT_OUTPUT = ROOT / "evidence/OV1-001/R4B2_PRESERVED_DATA_QUALIFICATION"
DEFAULT_RESOURCE_PLAN = ROOT / "evidence/OV1-001/R4B1C_RESOURCE_CONTRACT/r4b2-resource-plan-v1.json"
TASK_ID = "OV1-001-R4B2_PRESERVED_DATA_QUALIFICATION"
NEXT_TASK = "OV1-001-R4B2_PRESERVED_DATA_QUALIFICATION"
FROZEN_CUTOFFS = (167918, 335835, 503753, 671670)
FROZEN_NORMALIZED_EXTENTS = (191944, 385159, 569252, 751085)
RSS_HARD_CAP_BYTES = 603_979_776
IO_BUDGET_BYTES = 64 * 1024**3


@dataclass(frozen=True, slots=True)
class QualificationCheckpoint:
    raw_count: int
    normalized_count: int
    raw_cursor: int
    normalized_extent: int
    source_identity: str
    session_id: str
    causal_contract: str
    transcript_sha256: str
    canonical_prefix_sha256: str | None


@dataclass(frozen=True, slots=True)
class TraversalProof:
    traversal: int
    issuer_identity: int
    source_identity: str
    session_id: str
    eof_observed: bool
    raw_steps: int
    normalized_emissions: int
    checkpoints: Mapping[str, QualificationCheckpoint]
    views: Mapping[str, Any]
    view_bindings: Mapping[str, dict[str, Any]]
    access_witnesses: Mapping[str, dict[str, Any]]
    diagnostics: Mapping[str, Any]
    diagnostic_snapshot_bindings: Mapping[str, dict[str, Any]]


def _hash_file(
    path: Path, progress_callback: Callable[[int], None] | None = None
) -> tuple[str, int]:
    digest = hashlib.sha256()
    count = 0
    with path.open("rb") as stream:
        while block := stream.read(1024 * 1024):
            digest.update(block)
            count += len(block)
            if progress_callback is not None:
                progress_callback(count)
    return digest.hexdigest(), count


def _verify_file_tree(
    root: Path,
    expected_hashes: Mapping[str, str],
    progress_callback: Callable[[str, int], None] | None = None,
) -> tuple[dict[str, str], dict[str, int]]:
    if root.is_symlink() or not root.is_dir() or root.resolve(strict=True) != root:
        raise CaptureIntegrityError("artifact root is unsafe or changed")
    entries = list(root.iterdir())
    if {item.name for item in entries} != set(expected_hashes) or any(
        item.is_symlink() or not item.is_file() for item in entries
    ):
        raise CaptureIntegrityError("artifact file set is unsafe or unexpected")
    hashes: dict[str, str] = {}
    sizes: dict[str, int] = {}
    for name, expected in expected_hashes.items():
        if Path(name).name != name or name in {".", ".."}:
            raise CaptureIntegrityError("artifact set contains an unsafe name")
        file_progress: Callable[[int], None] | None = None
        if progress_callback is not None:

            def report_file_progress(bytes_hashed: int, filename: str = name) -> None:
                assert progress_callback is not None
                progress_callback(filename, bytes_hashed)

            file_progress = report_file_progress
        digest, size = _hash_file(root / name, file_progress)
        if digest != expected:
            raise CaptureIntegrityError(f"artifact hash mismatch: {name}")
        hashes[name] = digest
        sizes[name] = size
    return hashes, sizes


def _source_tree_total_bytes(selected_names: Sequence[str], sizes: Mapping[str, int]) -> int:
    if len(selected_names) != len(set(selected_names)):
        raise CaptureIntegrityError("selected source artifact paths contain duplicates")
    if any(Path(name).name != name or name in {".", ".."} for name in selected_names):
        raise CaptureIntegrityError("selected source artifact path is unsafe")
    if set(sizes) != set(selected_names):
        raise CaptureIntegrityError("selected source artifact sizes are missing or unexpected")
    if any(type(size) is not int or size < 0 for size in sizes.values()):
        raise CaptureIntegrityError("selected source artifact size is invalid")
    return sum(sizes[name] for name in selected_names)


def _source_artifact_selection(
    source: Path,
) -> tuple[list[str], list[str], dict[str, str], dict[str, Any]]:
    if source.is_symlink() or not source.is_dir() or source.resolve(strict=True) != source:
        raise CaptureIntegrityError("preserved source root is unsafe or changed")
    capture_path = source / "capture-manifest.json"
    if capture_path.is_symlink() or not capture_path.is_file():
        raise CaptureIntegrityError("capture manifest is missing or linked")
    capture = json.loads(capture_path.read_text(encoding="utf-8"))
    capture_receipt = json.loads(
        (ROOT / "evidence/OV1-001/OV1-001_FOUR_HOUR_CAPTURE_EVIDENCE_RECEIPT.json").read_text(
            encoding="utf-8"
        )
    )
    r2_receipt = json.loads(
        (ROOT / "evidence/OV1-001/OV1-001_R2_EVIDENCE_RECEIPT.json").read_text(encoding="utf-8")
    )
    expected_artifacts = capture_receipt["artifact_hashes"]
    expected_source = r2_receipt["preserved_source"]
    fixed_names = {
        "capture-manifest.json",
        "session-manifest.json",
        "normalized.jsonl",
        "pilot-finalization.json",
        "resource-observation.jsonl",
    }
    raw_names = [item["file_name"] for item in capture["raw_artifacts"]]
    if (
        len(raw_names) != len(set(raw_names))
        or set(raw_names) & fixed_names
        or any(Path(name).name != name or name in {".", ".."} for name in raw_names)
    ):
        raise CaptureIntegrityError("capture manifest contains an unsafe raw artifact name")
    selected_names = [*raw_names, *sorted(fixed_names)]
    expected_hashes = {item["file_name"]: item["sha256"] for item in capture["raw_artifacts"]}
    expected_hashes.update(
        {
            "capture-manifest.json": expected_artifacts["capture_manifest_file"],
            "session-manifest.json": expected_artifacts["session_manifest_file"],
            "normalized.jsonl": expected_artifacts["normalized_artifact"],
            "pilot-finalization.json": expected_artifacts["pilot_finalization_file"],
            "resource-observation.jsonl": expected_artifacts["resource_observation_file"],
        }
    )
    if len(expected_hashes) != len(selected_names) or set(expected_hashes) != set(selected_names):
        raise CaptureIntegrityError("pinned source artifact names are ambiguous")
    return selected_names, raw_names, expected_hashes, expected_source


def _source_hashes(
    source: Path,
    progress_callback: Callable[[str, int], None] | None = None,
) -> tuple[dict[str, str], dict[str, int], int, int, int]:
    selected_names, raw_names, expected_hashes, expected_source = _source_artifact_selection(source)
    hashes, sizes = _verify_file_tree(source, expected_hashes, progress_callback)
    raw_bytes = sum(sizes[name] for name in raw_names)
    total = _source_tree_total_bytes(selected_names, sizes)
    if len(raw_names) != expected_source["raw_chunk_count"]:
        raise ValueError("raw artifact count differs from the committed R2 receipt")
    if raw_bytes != expected_source["raw_bytes"]:
        raise ValueError("raw byte count differs from the committed R2 receipt")
    normalized_bytes = sizes["normalized.jsonl"]
    if normalized_bytes != expected_source["normalized_bytes"]:
        raise ValueError("normalized byte count differs from the committed R2 receipt")
    return hashes, sizes, total, raw_bytes, normalized_bytes


def _pinned_receipt_identities() -> dict[str, dict[str, Any]]:
    paths = (
        "evidence/OV1-001/OV1-001_FOUR_HOUR_CAPTURE_EVIDENCE_RECEIPT.json",
        "evidence/OV1-001/OV1-001_R2_EVIDENCE_RECEIPT.json",
    )
    identities: dict[str, dict[str, Any]] = {}
    for relative in paths:
        receipt_path = ROOT / relative
        if (
            receipt_path.is_symlink()
            or not receipt_path.is_file()
            or receipt_path.resolve(strict=True) != receipt_path
        ):
            raise CaptureIntegrityError(f"pinned source receipt is missing or linked: {relative}")
        worktree_bytes = receipt_path.read_bytes()
        committed_bytes = subprocess.run(
            ["git", "-C", str(ROOT), "show", f"HEAD:{relative}"],
            check=True,
            capture_output=True,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        ).stdout
        if worktree_bytes != committed_bytes:
            raise CaptureIntegrityError(f"pinned source receipt differs from HEAD: {relative}")
        receipt = json.loads(worktree_bytes)
        run = receipt.get("run") or receipt.get("preserved_source") or {}
        identities[relative] = {
            "sha256": hashlib.sha256(committed_bytes).hexdigest(),
            "task_id": receipt.get("task_id"),
            "status_id": receipt.get("status_id"),
            "run_id": run.get("run_id"),
            "session_id": run.get("session_id"),
        }
    return identities


def _canonical_record_bytes(record: Any) -> bytes:
    return canonical_json(record.model_dump(mode="json", exclude_none=False)).encode("utf-8")


def _update_qualification_transcript(digest: Any, step: Any) -> None:
    digest.update(canonical_json(step.raw_record).encode("utf-8"))
    digest.update(b"\n")
    for record in step.normalized_records:
        digest.update(_canonical_record_bytes(record))
        digest.update(b"\n")


def _view_content_identity(view: Any) -> tuple[str, int]:
    """Exhaustive content oracle for short fixtures only; never used by run()."""
    digest = hashlib.sha256()
    count = 0
    for record in view.records:
        digest.update(_canonical_record_bytes(record))
        digest.update(b"\n")
        count += 1
    return digest.hexdigest(), count


def _spool_snapshot(
    source: Path,
    verified: _VerifiedReplaySource,
    progress_callback: Callable[[str, int], None] | None = None,
) -> dict[str, Any]:
    root = verified.root
    spool_root = source.parent / ".ov1-replay-spools"
    if (
        spool_root.is_symlink()
        or spool_root.resolve(strict=True) != spool_root
        or root.is_symlink()
        or root.resolve(strict=True) != verified.root_identity
        or root.parent.resolve(strict=True) != spool_root.resolve(strict=True)
        or not root.name.startswith("spool-")
    ):
        raise CaptureIntegrityError("verified spool root or path identity changed")

    manifest_path = root / "spool-manifest.json"
    if manifest_path.is_symlink() or not manifest_path.is_file():
        raise CaptureIntegrityError("verified spool manifest is missing or linked")
    manifest_bytes = manifest_path.read_bytes()
    manifest = json.loads(manifest_bytes)
    if not isinstance(manifest, dict) or manifest_bytes != (canonical_json(manifest) + "\n").encode(
        "utf-8"
    ):
        raise CaptureIntegrityError("verified spool manifest is not canonical JSON")

    expected_ranges = [
        {
            "first_record_sequence": first,
            "last_record_sequence": last,
            "artifact_id": artifact_id,
            "sha256": artifact_sha256,
        }
        for first, last, artifact_id, artifact_sha256 in verified.raw_artifact_ranges
    ]
    expected_scalars = {
        "format": "ov1.verified_replay_spool.v1",
        "capture_session_id": verified.session_id,
        "source_identity": verified.source_identity,
        "capture_config_hash": (
            verified.capture_manifest.capture_config_hash
            if verified.capture_manifest is not None
            else None
        ),
        "product_scope": (
            verified.capture_manifest.product_scope
            if verified.capture_manifest is not None
            else None
        ),
        "manifest_schema_version": (
            verified.capture_manifest.manifest_schema_version
            if verified.capture_manifest is not None
            else None
        ),
        "normalizer_version": (
            verified.capture_manifest.normalizer_version
            if verified.capture_manifest is not None
            else None
        ),
        "instrument_ids": (
            list(verified.capture_manifest.instrument_ids)
            if verified.capture_manifest is not None
            else None
        ),
        "source_methods": (
            list(verified.capture_manifest.source_methods)
            if verified.capture_manifest is not None
            else None
        ),
        "source_channels": (
            list(verified.capture_manifest.source_channels)
            if verified.capture_manifest is not None
            else None
        ),
        "capture_manifest_sha256": verified.capture_manifest_sha256,
        "session_manifest_sha256": verified.session_manifest_sha256,
        "normalized_sha256": verified.normalized_sha256,
        "raw_record_count": verified.raw_count,
        "normalized_record_count": verified.normalized_count,
        "raw_artifact_ranges": expected_ranges,
        "block_target_bytes": 8 * 1024 * 1024,
        "index_page_entries": 4096,
        "raw_index_entry_bytes": verified.raw_entry.size,
        "normalized_index_entry_bytes": verified.normalized_entry.size,
    }
    expected_manifest_keys = set(expected_scalars) | {
        "raw_blocks",
        "normalized_blocks",
        "raw_index_pages",
        "normalized_index_pages",
    }
    if set(manifest) != expected_manifest_keys:
        raise CaptureIntegrityError("spool manifest fields differ from the supported format")
    if any(manifest.get(key) != value for key, value in expected_scalars.items()):
        raise CaptureIntegrityError("spool manifest identity, count, or layout mismatch")

    groups: tuple[tuple[str, Sequence[Any], str, int | None, int], ...] = (
        ("raw_blocks", verified.raw_blocks, "size", None, verified.raw_count),
        ("normalized_blocks", verified.normalized_blocks, "size", None, verified.normalized_count),
        (
            "raw_index_pages",
            verified.raw_pages,
            "count",
            verified.raw_entry.size,
            verified.raw_count,
        ),
        (
            "normalized_index_pages",
            verified.normalized_pages,
            "count",
            verified.normalized_entry.size,
            verified.normalized_count,
        ),
    )
    expected_entries: dict[str, tuple[int, str]] = {}
    for key, refs, extent_key, entry_size, total_extent in groups:
        items = manifest.get(key)
        if not isinstance(items, list) or len(items) != len(refs):
            raise CaptureIntegrityError(f"spool manifest {key} extent mismatch")
        accumulated_extent = 0
        for item, ref in zip(items, refs, strict=True):
            if not isinstance(item, dict):
                raise CaptureIntegrityError(f"spool manifest {key} entry is invalid")
            name = item.get("name")
            if (
                not isinstance(name, str)
                or Path(name).name != name
                or name in {".", ".."}
                or name in expected_entries
            ):
                raise CaptureIntegrityError("spool manifest has an unsafe or duplicate reference")
            extent = item.get(extent_key)
            expected_extent = ref.size if extent_key == "size" else ref.count
            if (
                name != ref.name
                or extent != expected_extent
                or item.get("sha256") != ref.sha256
                or not isinstance(expected_extent, int)
                or expected_extent <= 0
            ):
                raise CaptureIntegrityError(f"spool manifest {key} reference mismatch")
            if entry_size is not None:
                if expected_extent > 4096:
                    raise CaptureIntegrityError(f"spool manifest {key} page exceeds layout")
                accumulated_extent += expected_extent
                expected_entries[name] = (expected_extent * entry_size, ref.sha256)
            else:
                expected_entries[name] = (expected_extent, ref.sha256)
        if extent_key == "count" and accumulated_extent != total_extent:
            raise CaptureIntegrityError(f"spool manifest {key} does not cover its full extent")

    expected_names = set(expected_entries) | {"spool-manifest.json"}
    entries = list(root.iterdir())
    if {item.name for item in entries} != expected_names or any(
        item.is_symlink() or not item.is_file() for item in entries
    ):
        raise CaptureIntegrityError("spool contains missing, linked, or unexpected artifacts")

    files: dict[str, dict[str, Any]] = {}
    total_bytes = 0
    for name in sorted(expected_names):
        path = root / name
        if name == "spool-manifest.json":
            digest = hashlib.sha256(manifest_bytes).hexdigest()
            size = len(manifest_bytes)
            if digest != verified.manifest_sha256:
                raise CaptureIntegrityError("spool manifest differs from trusted capability")
        else:
            file_progress: Callable[[int], None] | None = None
            if progress_callback is not None:
                filename = str(name)

                def report_file_progress(bytes_hashed: int, filename: str = filename) -> None:
                    assert progress_callback is not None
                    progress_callback(filename, bytes_hashed)

                file_progress = report_file_progress
            digest, size = _hash_file(path, file_progress)
            expected_size, expected_digest = expected_entries[name]
            if size != expected_size or digest != expected_digest:
                raise CaptureIntegrityError(f"spool artifact authentication failed: {name}")
        files[name] = {"sha256": digest, "bytes": size}
        total_bytes += size
    return {
        "format": manifest["format"],
        "manifest_sha256": verified.manifest_sha256,
        "capture_session_id": verified.session_id,
        "source_identity": verified.source_identity,
        "capture_manifest_sha256": verified.capture_manifest_sha256,
        "session_manifest_sha256": verified.session_manifest_sha256,
        "normalized_sha256": verified.normalized_sha256,
        "raw_artifact_ranges": expected_ranges,
        "raw_index_page_entry_counts": [ref.count for ref in verified.raw_pages],
        "normalized_index_page_entry_counts": [ref.count for ref in verified.normalized_pages],
        "raw_index_entry_bytes": verified.raw_entry.size,
        "normalized_index_entry_bytes": verified.normalized_entry.size,
        "files": files,
        "total_bytes": total_bytes,
        "raw_record_count": verified.raw_count,
        "normalized_record_count": verified.normalized_count,
        "block_target_bytes": manifest["block_target_bytes"],
        "index_page_entries": manifest["index_page_entries"],
        "directory": str(root),
    }


def _view_metadata(view: Any) -> dict[str, Any]:
    return {
        "capture_session_id": view.capture_session_id,
        "source_identity": view.verified_source_identity,
        "raw_cutoff": view.arrival_sequence,
        "normalized_extent": len(view.records),
        "prefix_sha256": view.prefix_sha256,
        "causal_contract": view.causal_contract_version,
        "observed_available_utc": (
            view.observed_available_utc.isoformat()
            if view.observed_available_utc is not None
            else None
        ),
        "effective_cutoff_utc": (
            view.effective_cutoff_utc.isoformat() if view.effective_cutoff_utc is not None else None
        ),
        "causal_prefix_valid": view.causal_prefix_valid,
    }


def _record_fingerprint(record: Any) -> str:
    return hashlib.sha256(_canonical_record_bytes(record)).hexdigest()


def _bounded_view_witnesses(replay: Any, view: Any) -> dict[str, Any]:
    replay.require_authoritative_view(view)
    metadata = _view_metadata(view)
    records = view.records
    extent = len(records)
    if extent == 0:
        try:
            records[0]
        except IndexError:
            pass
        else:
            raise RuntimeError("empty view accepted first-record access")
        try:
            records[-1]
        except IndexError:
            pass
        else:
            raise RuntimeError("empty view accepted negative access")
        bounded_slice = tuple(records[:0])
        bounded_reverse = tuple(records[:0][::-1])
        witnesses: dict[str, Any] = {"empty_extent": True}
    else:
        middle = extent // 2
        bounded_slice = tuple(records[: min(3, extent)])
        bounded_reverse = tuple(records[max(0, extent - 3) : extent][::-1])
        witnesses = {
            "empty_extent": False,
            "first": _record_fingerprint(records[0]),
            "last": _record_fingerprint(records[-1]),
            "interior_index": middle,
            "interior": _record_fingerprint(records[middle]),
            "negative_last": _record_fingerprint(records[-1]),
            "bounded_slice": [_record_fingerprint(item) for item in bounded_slice],
            "bounded_reverse": [_record_fingerprint(item) for item in bounded_reverse],
        }
    rejected_indices: list[int] = []
    for invalid_index in (extent, -extent - 1):
        try:
            records[invalid_index]
        except IndexError:
            rejected_indices.append(invalid_index)
            continue
        raise RuntimeError(f"view accepted out-of-range index {invalid_index}")
    if len(bounded_slice) > 3 or len(bounded_reverse) > 3:
        raise RuntimeError("view witness exceeded the bounded access limit")
    replay.require_authoritative_view(view)
    if _view_metadata(view) != metadata:
        raise RuntimeError("view authority metadata changed during bounded access")
    witnesses["metadata"] = metadata
    witnesses["out_of_range_indices_rejected"] = rejected_indices
    witnesses["bounded_slice_max_items"] = 3
    witnesses["bounded_reverse_max_items"] = 3
    return witnesses


def _assert_rejects_foreign_view(replay: Any, view: Any) -> None:
    try:
        replay.require_authoritative_view(view)
    except ReplayCursorValidationError as exc:
        if "another replay state" not in str(exc):
            raise
        return
    raise RuntimeError("replay accepted a view minted by another issuer")


def _assert_nonpromotional_diagnostics(value: Any, path: str = "diagnostics") -> None:
    if isinstance(value, Mapping):
        for key, nested in value.items():
            field = str(key).lower()
            location = f"{path}.{key}"
            if field in {
                "promotion",
                "promotion_authority",
                "risk_promotion",
                "strategy_promotion",
                "production_eligible",
                "live_authority",
            } and nested not in (False, None, "NONE", "NOT_GRANTED"):
                raise RuntimeError(f"diagnostic output leaked promotion authority at {location}")
            if field == "orders_sent" and nested is not False:
                raise RuntimeError(f"diagnostic output reports order activity at {location}")
            _assert_nonpromotional_diagnostics(nested, location)
    elif isinstance(value, (list, tuple)):
        for index, nested in enumerate(value):
            _assert_nonpromotional_diagnostics(nested, f"{path}[{index}]")


def _deadline_clock_ns() -> int:
    """Return the high-resolution monotonic clock shared with external Stopwatch."""
    return time.perf_counter_ns()


def _deadline_clock_seconds() -> float:
    return _deadline_clock_ns() / 1_000_000_000


def _elapsed_ns_since(started_ns: int) -> int:
    return max(0, _deadline_clock_ns() - started_ns)


def _check_interruption(
    *, deadline: float | None = None, cancellation_requested: Callable[[], bool] | None = None
) -> None:
    if cancellation_requested is not None and cancellation_requested():
        raise InterruptedError("qualification cancelled")
    if deadline is not None and _deadline_clock_seconds() >= deadline:
        raise TimeoutError("qualification time budget exceeded")


def _checkpoint(
    digest: Any,
    *,
    raw_count: int,
    normalized_count: int,
    raw_cursor: int,
    source_identity: str,
    session_id: str,
    causal_contract: str,
    canonical_prefix_sha256: str | None = None,
) -> QualificationCheckpoint:
    return QualificationCheckpoint(
        raw_count=raw_count,
        normalized_count=normalized_count,
        raw_cursor=raw_cursor,
        normalized_extent=normalized_count,
        source_identity=source_identity,
        session_id=session_id,
        causal_contract=causal_contract,
        transcript_sha256=digest.hexdigest(),
        canonical_prefix_sha256=canonical_prefix_sha256,
    )


def _traverse(
    replay: Any,
    *,
    traversal: int,
    cutoffs: tuple[int, ...] = FROZEN_CUTOFFS,
    diagnostics: Callable[..., dict[str, Any]] | None = None,
    diagnostic_observer: Any | None = None,
    foreign_views: Mapping[str, Any] | None = None,
    bounded_prefix_only: bool = False,
    deadline: float | None = None,
    cancellation_requested: Callable[[], bool] | None = None,
    progress_callback: Callable[[str, QualificationCheckpoint], None] | None = None,
    resource_progress_callback: Callable[[str, int, int, int], None] | None = None,
    incremental_prefix_digests: bool = True,
) -> TraversalProof:
    if any(type(cutoff) is not int or cutoff <= 0 for cutoff in cutoffs):
        raise ValueError("qualification cutoffs must be positive exact integers")
    if tuple(sorted(set(cutoffs))) != cutoffs:
        raise ValueError("qualification cutoffs must be strictly increasing")

    prepare_prefix_digests = getattr(replay, "prepare_authoritative_prefix_digests", None)
    if incremental_prefix_digests and callable(prepare_prefix_digests):
        prepare_prefix_digests(cutoffs)

    source_identity = replay.verified_source_identity
    session_id = replay.capture_session_id
    digest = hashlib.sha256()
    raw_count = 0
    normalized_count = 0
    cutoff_index = 0
    views: dict[str, Any] = {}
    view_bindings: dict[str, dict[str, Any]] = {}
    witness_proofs: dict[str, dict[str, Any]] = {}
    checkpoint_proofs: dict[str, QualificationCheckpoint] = {}
    diagnostic_results: dict[str, Any] = {}
    diagnostic_snapshot_bindings: dict[str, dict[str, Any]] = {}
    causal_contract = CAUSAL_ORDERING_CONTRACT_VERSION
    eof_observed = False

    if diagnostic_observer is not None and traversal != 1:
        raise ValueError("incremental diagnostic observations are restricted to traversal A")
    if bounded_prefix_only and (traversal != 1 or foreign_views is not None):
        raise ValueError("bounded prefix profiling cannot be used as a replay proof")
    if diagnostic_observer is not None and diagnostics is None:
        raise ValueError("incremental diagnostic observation requires a consumer callback")

    while True:
        _check_interruption(deadline=deadline, cancellation_requested=cancellation_requested)
        step = replay.step()
        if step is None:
            eof_observed = True
            break
        raw_count += 1
        expected_sequence = raw_count
        raw = step.raw_record
        if raw.record_sequence != expected_sequence or raw.capture_session_id != session_id:
            raise RuntimeError("replay step violated sequential raw identity")
        if replay.current_arrival_sequence != expected_sequence:
            raise RuntimeError("replay cursor differs from sequential raw count")
        _update_qualification_transcript(digest, step)
        previous_item_index = -1
        for item_index, record in enumerate(step.normalized_records):
            if record.capture_session_id != session_id:
                raise RuntimeError(
                    f"normalized emission session mismatch at raw sequence {expected_sequence}"
                )
            if record.raw_record_sequence != expected_sequence:
                raise RuntimeError(
                    "normalized emission raw sequence mismatch: step "
                    f"{expected_sequence}, emission {record.raw_record_sequence}"
                )
            if record.item_index <= previous_item_index:
                raise RuntimeError(
                    "normalized emission item-index order mismatch: raw sequence "
                    f"{expected_sequence}, emission ordinal {item_index}, item index "
                    f"{record.item_index}, previous item index {previous_item_index}"
                )
            previous_item_index = record.item_index
            normalized_count += 1

        if diagnostic_observer is not None:
            diagnostic_observer.observe_step(
                replay,
                step,
                expected_raw_sequence=expected_sequence,
            )
        if resource_progress_callback is not None and raw_count % 1024 == 0:
            resource_progress_callback(
                f"TRAVERSAL_{traversal}",
                raw_count,
                normalized_count,
                replay.current_arrival_sequence,
            )

        if cutoff_index < len(cutoffs) and expected_sequence == cutoffs[cutoff_index]:
            cutoff = cutoffs[cutoff_index]
            if resource_progress_callback is not None:
                resource_progress_callback(
                    f"TRAVERSAL_{traversal}_CANONICAL_DIGEST",
                    raw_count,
                    normalized_count,
                    replay.current_arrival_sequence,
                )
            phase_started = time.monotonic()
            view = replay.authoritative_view()
            digest_seconds = time.monotonic() - phase_started
            if digest_seconds > 300:
                raise TimeoutError(f"cutoff {cutoff} canonical prefix digest exceeded 300 seconds")
            binding = _view_metadata(view)
            if (
                binding["raw_cutoff"] != cutoff
                or binding["normalized_extent"] != normalized_count
                or binding["source_identity"] != source_identity
                or binding["capture_session_id"] != session_id
                or binding["causal_contract"] != CAUSAL_ORDERING_CONTRACT_VERSION
            ):
                raise RuntimeError(f"cutoff {cutoff} authoritative view binding/count mismatch")
            key = str(cutoff)
            replay.require_authoritative_view(view)
            witnesses_before = _bounded_view_witnesses(replay, view)
            views[key] = view
            view_bindings[key] = binding | {"digest_seconds": round(digest_seconds, 3)}
            witness_proofs[key] = {"at_mint": witnesses_before}
            checkpoint_proofs[key] = _checkpoint(
                digest,
                raw_count=raw_count,
                normalized_count=normalized_count,
                raw_cursor=replay.current_arrival_sequence,
                source_identity=source_identity,
                session_id=session_id,
                causal_contract=binding["causal_contract"],
                canonical_prefix_sha256=binding["prefix_sha256"],
            )
            diagnostic_snapshot = None
            if diagnostic_observer is not None:
                diagnostic_snapshot = diagnostic_observer.freeze(
                    replay=replay,
                    view=view,
                    view_binding=binding,
                    checkpoint=checkpoint_proofs[key],
                )
                diagnostic_snapshot_bindings[key] = diagnostic_observer.binding_proof(
                    diagnostic_snapshot
                )
            if progress_callback is not None:
                progress_callback(key, checkpoint_proofs[key])
            causal_contract = binding["causal_contract"]
            if foreign_views is not None:
                if key not in foreign_views:
                    raise RuntimeError(f"traversal {traversal} is missing foreign view {key}")
                _assert_rejects_foreign_view(replay, foreign_views[key])
            if diagnostics is not None:
                _check_interruption(
                    deadline=deadline, cancellation_requested=cancellation_requested
                )
                if resource_progress_callback is not None:
                    resource_progress_callback(
                        f"TRAVERSAL_{traversal}_DIAGNOSTICS",
                        raw_count,
                        normalized_count,
                        replay.current_arrival_sequence,
                    )
                if key in diagnostic_results:
                    raise RuntimeError(
                        f"diagnostics were invoked more than once at cutoff {cutoff}"
                    )
                if diagnostic_observer is None:
                    diagnostic_result = diagnostics(replay, view)
                else:
                    diagnostic_result = diagnostics(replay, view, diagnostic_snapshot)
                _assert_nonpromotional_diagnostics(diagnostic_result)
                diagnostic_results[key] = diagnostic_result
                _check_interruption(
                    deadline=deadline, cancellation_requested=cancellation_requested
                )
                if resource_progress_callback is not None:
                    resource_progress_callback(
                        f"TRAVERSAL_{traversal}",
                        raw_count,
                        normalized_count,
                        replay.current_arrival_sequence,
                    )
            cutoff_index += 1
            if bounded_prefix_only and cutoff_index == len(cutoffs):
                break

    _check_interruption(deadline=deadline, cancellation_requested=cancellation_requested)
    if cutoff_index != len(cutoffs):
        raise RuntimeError("traversal ended before every required cutoff witness")
    if not eof_observed and not bounded_prefix_only:
        raise RuntimeError("traversal did not observe EOF")
    if not bounded_prefix_only and replay.current_arrival_sequence != replay.final_arrival_sequence:
        raise RuntimeError("EOF witness cursor differs from verified final sequence")
    if diagnostic_observer is not None:
        diagnostic_observer.assert_complete(
            replay,
            raw_count=raw_count,
            normalized_count=normalized_count,
        )
    if eof_observed:
        eof_key = "EOF"
        checkpoint_proofs[eof_key] = _checkpoint(
            digest,
            raw_count=raw_count,
            normalized_count=normalized_count,
            raw_cursor=replay.current_arrival_sequence,
            source_identity=source_identity,
            session_id=session_id,
            causal_contract=causal_contract,
        )
        if progress_callback is not None:
            progress_callback(eof_key, checkpoint_proofs[eof_key])

    for key, view in views.items():
        replay.require_authoritative_view(view)
        if _view_metadata(view) != witness_proofs[key]["at_mint"]["metadata"]:
            raise RuntimeError(f"old view authority metadata changed after advancement: {key}")
        after = _bounded_view_witnesses(replay, view)
        if after != witness_proofs[key]["at_mint"]:
            raise RuntimeError(
                f"old view bounded access witnesses changed after advancement: {key}"
            )
        witness_proofs[key]["after_advancement"] = after

    return TraversalProof(
        traversal=traversal,
        issuer_identity=id(replay),
        source_identity=source_identity,
        session_id=session_id,
        eof_observed=eof_observed,
        raw_steps=raw_count,
        normalized_emissions=normalized_count,
        checkpoints=checkpoint_proofs,
        views=views,
        view_bindings=view_bindings,
        access_witnesses=witness_proofs,
        diagnostics=diagnostic_results,
        diagnostic_snapshot_bindings=diagnostic_snapshot_bindings,
    )


def _compare_traversals(first: TraversalProof, second: TraversalProof) -> None:
    if first.traversal == second.traversal or first.issuer_identity == second.issuer_identity:
        raise RuntimeError("replay traversals do not have distinct issuers")
    if first.source_identity != second.source_identity or first.session_id != second.session_id:
        raise RuntimeError("replay traversals differ in source/session identity")
    if first.eof_observed is not True or second.eof_observed is not True:
        raise RuntimeError("replay traversal is missing its EOF witness")
    if (
        first.raw_steps != second.raw_steps
        or first.normalized_emissions != second.normalized_emissions
    ):
        raise RuntimeError("replay traversal counts differ")
    if first.checkpoints != second.checkpoints:
        raise RuntimeError("qualification transcript checkpoints differ")
    if first.view_bindings.keys() != second.view_bindings.keys():
        raise RuntimeError("replay traversals have different frozen cutoff witnesses")
    if first.diagnostics and set(first.diagnostics) != set(first.view_bindings):
        raise RuntimeError("traversal A is missing one or more required diagnostics")
    if second.diagnostics:
        raise RuntimeError("traversal B unexpectedly ran downstream diagnostics")
    if first.diagnostic_snapshot_bindings and set(first.diagnostic_snapshot_bindings) != set(
        first.diagnostics
    ):
        raise RuntimeError("traversal A diagnostic snapshot bindings are incomplete")
    if second.diagnostic_snapshot_bindings:
        raise RuntimeError("traversal B unexpectedly minted diagnostic snapshots")
    fields = (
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
    for cutoff in first.view_bindings:
        if any(
            first.view_bindings[cutoff][field] != second.view_bindings[cutoff][field]
            for field in fields
        ):
            raise RuntimeError(f"canonical frozen-view binding differs at cutoff {cutoff}")
    if first.access_witnesses != second.access_witnesses:
        raise RuntimeError("bounded access witnesses differ between replay issuers")


def _canonical_view_bindings(proof: TraversalProof) -> dict[str, dict[str, Any]]:
    fields = (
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
    return {
        cutoff: {field: binding[field] for field in fields}
        for cutoff, binding in proof.view_bindings.items()
    }


def _proof_dict(proof: TraversalProof) -> dict[str, Any]:
    return {
        "traversal": proof.traversal,
        "issuer_identity": proof.issuer_identity,
        "source_identity": proof.source_identity,
        "session_id": proof.session_id,
        "eof_observed": proof.eof_observed,
        "raw_steps": proof.raw_steps,
        "normalized_emissions": proof.normalized_emissions,
        "qualification_transcript_only": True,
        "checkpoints": {key: asdict(value) for key, value in proof.checkpoints.items()},
        "views": proof.view_bindings,
        "bounded_access_witnesses": proof.access_witnesses,
        "diagnostics": proof.diagnostics,
        "diagnostic_snapshot_bindings": proof.diagnostic_snapshot_bindings,
    }


class _DiagnosticRecordProjection(Sequence[NormalizedMarketRecord]):
    """Ordered typed observations, optionally bounded over append-only history."""

    __slots__ = ("_records", "_extent")
    _records: Sequence[NormalizedMarketRecord]
    _extent: int

    def __init__(
        self,
        records: Sequence[NormalizedMarketRecord],
        extent: int | None = None,
    ) -> None:
        object.__setattr__(self, "_records", records)
        object.__setattr__(self, "_extent", len(records) if extent is None else extent)
        if self._extent < 0 or self._extent > len(records):
            raise ValueError("diagnostic projection extent is outside its backing observations")

    def __setattr__(self, _name: str, _value: Any) -> None:
        raise AttributeError("diagnostic observation projections are immutable")

    def __len__(self) -> int:
        return self._extent

    def __iter__(self) -> Iterator[NormalizedMarketRecord]:
        return islice(iter(self._records), self._extent)

    @overload
    def __getitem__(self, index: int) -> NormalizedMarketRecord: ...

    @overload
    def __getitem__(self, index: slice) -> Sequence[NormalizedMarketRecord]: ...

    def __getitem__(
        self, index: int | slice
    ) -> NormalizedMarketRecord | Sequence[NormalizedMarketRecord]:
        if isinstance(index, slice):
            start, stop, stride = index.indices(self._extent)
            return tuple(self._records[position] for position in range(start, stop, stride))
        actual = index + self._extent if index < 0 else index
        if actual < 0 or actual >= self._extent:
            raise IndexError("diagnostic projection index outside frozen extent")
        return self._records[actual]


@dataclass(frozen=True, slots=True)
class _DiagnosticPreparedState:
    counts: Mapping[str, int]
    instruments: Mapping[str, NormalizedInstrument]
    latest_index: NormalizedMarketRecord | None
    option_metadata: Mapping[str, NormalizedInstrument]
    projections: Mapping[str, _DiagnosticRecordProjection]


class _DiagnosticObservationAccumulator:
    """R4B1A shared-scan reduction, fed only ordered replay emissions."""

    def __init__(self) -> None:
        self.counts: Counter[str] = Counter()
        self.instruments: dict[str, NormalizedInstrument] = {}
        self.latest_instrument_ties: dict[
            str, tuple[int, list[tuple[int, NormalizedMarketRecord]]]
        ] = {}
        self.latest_option_metadata: dict[str, tuple[int, NormalizedMarketRecord]] = {}
        self.latest_ticker_ties: dict[
            str, tuple[int, list[tuple[int, NormalizedMarketRecord]]]
        ] = {}
        self.latest_option_quotes: dict[
            str, tuple[tuple[int, int], int, NormalizedMarketRecord]
        ] = {}
        self.latest_future_state_ties: dict[
            str, tuple[int, list[tuple[int, NormalizedMarketRecord]]]
        ] = {}
        self.pstar_records: list[NormalizedMarketRecord] = []
        self.latest_index: NormalizedMarketRecord | None = None
        self.latest_index_entry: tuple[int, NormalizedMarketRecord] | None = None
        self.latest_btc_index_entry: tuple[int, NormalizedMarketRecord] | None = None
        self.ordinal = 0

    def add(self, record: NormalizedMarketRecord) -> None:
        ordinal = self.ordinal
        self.ordinal += 1
        payload = record.payload
        self.counts[payload.record_type] += 1
        if isinstance(payload, NormalizedInstrument):
            self.instruments[payload.instrument_id] = payload
            self._retain_sequence_ties(
                self.latest_instrument_ties,
                payload.instrument_id,
                record.raw_record_sequence,
                ordinal,
                record,
            )
            if payload.product_kind == "option":
                self.latest_option_metadata[payload.instrument_id] = (ordinal, record)
        elif isinstance(payload, NormalizedOptionTicker):
            self._retain_sequence_ties(
                self.latest_ticker_ties,
                payload.instrument_id,
                record.raw_record_sequence,
                ordinal,
                record,
            )

        if isinstance(payload, (NormalizedOptionBook, NormalizedOptionTicker)):
            quote_key = (record.raw_record_sequence, record.item_index)
            current_quote = self.latest_option_quotes.get(payload.instrument_id)
            if current_quote is None or quote_key > current_quote[0]:
                self.latest_option_quotes[payload.instrument_id] = (quote_key, ordinal, record)

        if isinstance(payload, NormalizedIndexPrice):
            self.latest_index = record
            self.latest_index_entry = (ordinal, record)
            if payload.index_name == "btc_usdc":
                if (
                    self.latest_btc_index_entry is None
                    or record.raw_record_sequence
                    > self.latest_btc_index_entry[1].raw_record_sequence
                ):
                    self.latest_btc_index_entry = (ordinal, record)
                self.pstar_records.append(record)
        elif (
            isinstance(payload, NormalizedCaptureEvent)
            and payload.lifecycle_kind == "GAP_DETECTED"
            and payload.gap_class == "GAP_UNKNOWN"
        ):
            self.pstar_records.append(record)

        if isinstance(payload, NormalizedFuturePerpState):
            self._retain_sequence_ties(
                self.latest_future_state_ties,
                payload.instrument_id,
                record.raw_record_sequence,
                ordinal,
                record,
            )

    @staticmethod
    def _retain_sequence_ties(
        values: dict[str, tuple[int, list[tuple[int, NormalizedMarketRecord]]]],
        key: str,
        sequence: int,
        ordinal: int,
        record: NormalizedMarketRecord,
    ) -> None:
        current = values.get(key)
        if current is None or sequence > current[0]:
            values[key] = (sequence, [(ordinal, record)])
        elif sequence == current[0]:
            current[1].append((ordinal, record))

    @staticmethod
    def _tie_values(
        values: dict[str, tuple[int, list[tuple[int, NormalizedMarketRecord]]]],
    ) -> list[tuple[int, NormalizedMarketRecord]]:
        return [item for _sequence, ties in values.values() for item in ties]

    @staticmethod
    def _projection(
        entries: list[tuple[int, NormalizedMarketRecord]],
    ) -> _DiagnosticRecordProjection:
        selected: dict[int, NormalizedMarketRecord] = {}
        for ordinal, record in entries:
            selected[ordinal] = record
        return _DiagnosticRecordProjection(tuple(selected[index] for index in sorted(selected)))

    def freeze(self) -> _DiagnosticPreparedState:
        q_entries = [
            *self.latest_option_metadata.values(),
            *self._tie_values(self.latest_ticker_ties),
        ]
        if self.latest_index_entry is not None:
            q_entries.append(self.latest_index_entry)
        execution_entries = [
            *self._tie_values(self.latest_instrument_ties),
            *self._tie_values(self.latest_future_state_ties),
            *(
                (ordinal, record)
                for _quote_key, ordinal, record in self.latest_option_quotes.values()
            ),
        ]
        if self.latest_btc_index_entry is not None:
            execution_entries.append(self.latest_btc_index_entry)
        option_metadata = {
            instrument_id: metadata
            for instrument_id, metadata in sorted(self.instruments.items())
            if metadata.product_kind == "option"
        }
        return _DiagnosticPreparedState(
            counts=MappingProxyType(dict(self.counts)),
            instruments=MappingProxyType(dict(self.instruments)),
            latest_index=self.latest_index,
            option_metadata=MappingProxyType(option_metadata),
            projections=MappingProxyType(
                {
                    "q": self._projection(q_entries),
                    "p_star": _DiagnosticRecordProjection(
                        self.pstar_records, len(self.pstar_records)
                    ),
                    "execution_000f": self._projection(execution_entries),
                }
            ),
        )


def _prepared_state_shallow_bytes(prepared: _DiagnosticPreparedState) -> int:
    """Measure per-snapshot containers, excluding shared P* history and records."""
    total = (
        sys.getsizeof(prepared.counts)
        + sys.getsizeof(dict(prepared.counts))
        + sys.getsizeof(prepared.instruments)
        + sys.getsizeof(dict(prepared.instruments))
        + sys.getsizeof(prepared.option_metadata)
        + sys.getsizeof(dict(prepared.option_metadata))
        + sys.getsizeof(prepared.projections)
        + sys.getsizeof(dict(prepared.projections))
    )
    for name, projection in prepared.projections.items():
        total += sys.getsizeof(name) + sys.getsizeof(projection)
        if name != "p_star":
            total += sys.getsizeof(projection._records)
    return total


_SNAPSHOT_MINT_SEAL = object()


@dataclass(frozen=True, slots=True, eq=False, weakref_slot=True)
class _DiagnosticObservationSnapshot:
    owner: ReferenceType[_IncrementalDiagnosticObserver] = field(repr=False)
    replay: Any = field(repr=False)
    view: Any = field(repr=False)
    binding: Mapping[str, Any]
    checkpoint: QualificationCheckpoint
    prepared: _DiagnosticPreparedState = field(repr=False)
    disposition: str
    _seal: object = field(repr=False)

    def __post_init__(self) -> None:
        if self._seal is not _SNAPSHOT_MINT_SEAL:
            raise TypeError("diagnostic snapshots can only be minted by the replay observer")
        if self.disposition != "QUALIFICATION_ONLY":
            raise ValueError("diagnostic snapshot disposition must remain qualification-only")

    def __copy__(self) -> _DiagnosticObservationSnapshot:
        raise TypeError("diagnostic snapshots cannot be copied")

    def __deepcopy__(self, _memo: dict[int, Any]) -> _DiagnosticObservationSnapshot:
        raise TypeError("diagnostic snapshots cannot be copied")

    def __reduce__(self) -> Any:
        raise TypeError("diagnostic snapshots cannot be serialized")


class _IncrementalDiagnosticObserver:
    """Task-local observer for records already emitted by Traversal A."""

    def __init__(self, replay: Any) -> None:
        self.replay = replay
        self.issuer_identity = id(replay)
        self.source_identity = replay.verified_source_identity
        self.session_id = replay.capture_session_id
        self.raw_cursor = 0
        self.normalized_count = 0
        self.accumulator = _DiagnosticObservationAccumulator()
        self.update_wall_seconds = 0.0
        self.update_cpu_seconds = 0.0
        self.snapshot_wall_seconds = 0.0
        self.snapshots: WeakKeyDictionary[
            _DiagnosticObservationSnapshot, tuple[Any, Any, dict[str, Any], QualificationCheckpoint]
        ] = WeakKeyDictionary()
        self._snapshot_metrics: list[dict[str, Any]] = []

    def observe_step(
        self,
        replay: Any,
        step: Any,
        *,
        expected_raw_sequence: int,
    ) -> None:
        if replay is not self.replay:
            raise ReplayCursorValidationError(
                "diagnostic observer received a foreign replay issuer"
            )
        raw = step.raw_record
        if (
            expected_raw_sequence != self.raw_cursor + 1
            or raw.record_sequence != expected_raw_sequence
            or raw.capture_session_id != self.session_id
            or replay.current_arrival_sequence != expected_raw_sequence
        ):
            raise ReplayCursorValidationError("diagnostic observer received a reordered raw step")
        wall_started = time.perf_counter()
        cpu_started = time.process_time()
        previous_item_index = -1
        for record in step.normalized_records:
            if (
                not isinstance(record, NormalizedMarketRecord)
                or record.capture_session_id != self.session_id
                or record.raw_record_sequence != expected_raw_sequence
                or record.item_index <= previous_item_index
            ):
                raise ReplayCursorValidationError(
                    "diagnostic observer received a future, foreign, or reordered emission"
                )
            previous_item_index = record.item_index
            self.accumulator.add(record)
            self.normalized_count += 1
        self.raw_cursor = expected_raw_sequence
        self.update_wall_seconds += time.perf_counter() - wall_started
        self.update_cpu_seconds += time.process_time() - cpu_started

    def freeze(
        self,
        *,
        replay: Any,
        view: Any,
        view_binding: Mapping[str, Any],
        checkpoint: QualificationCheckpoint,
    ) -> _DiagnosticObservationSnapshot:
        if replay is not self.replay or id(replay) != self.issuer_identity:
            raise ReplayCursorValidationError(
                "diagnostic snapshot issuer does not match Traversal A"
            )
        if (
            self.raw_cursor != replay.current_arrival_sequence
            or self.raw_cursor != checkpoint.raw_count
            or self.normalized_count != checkpoint.normalized_count
            or checkpoint.raw_cursor != self.raw_cursor
            or checkpoint.normalized_extent != self.normalized_count
            or checkpoint.source_identity != self.source_identity
            or checkpoint.session_id != self.session_id
        ):
            raise ReplayCursorValidationError(
                "diagnostic snapshot checkpoint differs from emissions"
            )
        metadata = _view_metadata(view)
        if (
            dict(metadata) != dict(view_binding)
            or metadata["raw_cutoff"] != self.raw_cursor
            or metadata["normalized_extent"] != self.normalized_count
            or metadata["source_identity"] != self.source_identity
            or metadata["capture_session_id"] != self.session_id
            or metadata["causal_contract"] != checkpoint.causal_contract
            or metadata["prefix_sha256"] != checkpoint.canonical_prefix_sha256
        ):
            raise ReplayCursorValidationError("diagnostic snapshot does not bind to the exact view")
        started = time.perf_counter()
        prepared = self.accumulator.freeze()
        binding = dict(metadata)
        binding.update(
            {
                "replay_issuer_identity": self.issuer_identity,
                "transcript_raw_count": checkpoint.raw_count,
                "transcript_normalized_count": checkpoint.normalized_count,
                "transcript_sha256": checkpoint.transcript_sha256,
                "diagnostic_disposition": "QUALIFICATION_ONLY",
            }
        )
        snapshot = _DiagnosticObservationSnapshot(
            owner=weakref_ref(self),
            replay=replay,
            view=view,
            binding=MappingProxyType(binding),
            checkpoint=checkpoint,
            prepared=prepared,
            disposition="QUALIFICATION_ONLY",
            _seal=_SNAPSHOT_MINT_SEAL,
        )
        self.snapshots[snapshot] = (replay, view, dict(metadata), checkpoint)
        freeze_seconds = time.perf_counter() - started
        self.snapshot_wall_seconds += freeze_seconds
        self._snapshot_metrics.append(
            {
                "raw_cutoff": self.raw_cursor,
                "normalized_extent": self.normalized_count,
                "freeze_wall_seconds": freeze_seconds,
                "retained_projection_records": {
                    key: len(value) for key, value in prepared.projections.items()
                },
                "retained_pstar_records": len(prepared.projections["p_star"]),
                "retained_instrument_count": len(prepared.instruments),
                "snapshot_shallow_container_bytes_excluding_shared_history": (
                    _prepared_state_shallow_bytes(prepared)
                ),
            }
        )
        return snapshot

    def validate_snapshot(
        self, snapshot: _DiagnosticObservationSnapshot, replay: Any, view: Any
    ) -> None:
        registered = self.snapshots.get(snapshot)
        owner = snapshot.owner()
        if owner is not self or registered is None:
            raise ReplayCursorValidationError("diagnostic snapshot has no observer mint binding")
        bound_replay, bound_view, bound_metadata, checkpoint = registered
        if bound_replay is not replay or bound_view is not view:
            raise ReplayCursorValidationError(
                "diagnostic snapshot belongs to another issuer or view"
            )
        if snapshot.replay is not replay or snapshot.view is not view:
            raise ReplayCursorValidationError("diagnostic snapshot identity binding was altered")
        if dict(_view_metadata(view)) != bound_metadata:
            raise ReplayCursorValidationError("diagnostic snapshot view metadata changed")
        if snapshot.checkpoint != checkpoint or snapshot.disposition != "QUALIFICATION_ONLY":
            raise ReplayCursorValidationError(
                "diagnostic snapshot checkpoint or disposition changed"
            )
        if dict(snapshot.binding) != {
            **bound_metadata,
            "replay_issuer_identity": id(replay),
            "transcript_raw_count": checkpoint.raw_count,
            "transcript_normalized_count": checkpoint.normalized_count,
            "transcript_sha256": checkpoint.transcript_sha256,
            "diagnostic_disposition": "QUALIFICATION_ONLY",
        }:
            raise ReplayCursorValidationError("diagnostic snapshot binding differs from its mint")

    def binding_proof(self, snapshot: _DiagnosticObservationSnapshot) -> dict[str, Any]:
        self.validate_snapshot(snapshot, snapshot.replay, snapshot.view)
        return dict(snapshot.binding) | {
            "transcript_checkpoint": asdict(snapshot.checkpoint),
        }

    def assert_complete(self, replay: Any, *, raw_count: int, normalized_count: int) -> None:
        if (
            replay is not self.replay
            or self.raw_cursor != raw_count
            or self.normalized_count != normalized_count
            or self.accumulator.ordinal != normalized_count
        ):
            raise RuntimeError(
                "diagnostic observer did not consume the complete Traversal A prefix"
            )


class _DiagnosticAccessCoordinator:
    """Share one authorized source scan among qualification-only diagnostics."""

    _CONSUMER_MODULES = {
        "q": (surface_module,),
        "p_star": (physical_module,),
        "execution_000f": (economics_module, hedge_module),
    }

    def __init__(
        self,
        replay: VerifiedReplaySession,
        view: Any,
        snapshot: _DiagnosticObservationSnapshot | None = None,
    ) -> None:
        self.replay = replay
        self.view = view
        self.validated, records = require_causal_view(replay, view)
        if snapshot is None:
            accumulator = _DiagnosticObservationAccumulator()
            for record in records:
                accumulator.add(record)
            prepared = accumulator.freeze()
        else:
            owner = snapshot.owner()
            if owner is None:
                raise ReplayCursorValidationError("diagnostic snapshot observer no longer exists")
            owner.validate_snapshot(snapshot, replay, view)
            prepared = snapshot.prepared
        self.counts = prepared.counts
        self.instruments = prepared.instruments
        self.latest_index = prepared.latest_index
        self.option_metadata = prepared.option_metadata
        self._projections = prepared.projections

    def _validated_projection(
        self, consumer: str, replay: VerifiedReplaySession, view: Any
    ) -> tuple[Any, Sequence[NormalizedMarketRecord]]:
        validated, _authorized_records = require_causal_view(replay, view)
        if replay is not self.replay or view is not self.view or validated is not self.validated:
            raise ReplayCursorValidationError(
                "diagnostic projection cannot replace its authorized replay issuer or view"
            )
        return validated, self._projections[consumer]

    @contextmanager
    def consumer_access(self, consumer: str) -> Iterator[None]:
        modules = self._CONSUMER_MODULES[consumer]

        def validate(
            replay: VerifiedReplaySession, view: Any
        ) -> tuple[Any, Sequence[NormalizedMarketRecord]]:
            return self._validated_projection(consumer, replay, view)

        with ExitStack() as stack:
            for module in modules:
                stack.enter_context(patch.object(module, "require_causal_view", validate))
            yield


def _diagnostics(
    replay: VerifiedReplaySession,
    view: Any,
    snapshot: _DiagnosticObservationSnapshot | None = None,
) -> dict[str, Any]:
    observations = _DiagnosticAccessCoordinator(replay, view, snapshot)
    counts = observations.counts
    instruments = observations.instruments
    latest_index = observations.latest_index

    expiries = sorted(
        {
            item.expiration_time_utc
            for item in instruments.values()
            if item.product_kind == "option" and item.expiration_time_utc is not None
        }
    )
    q_slices: list[dict[str, Any]] = []
    with observations.consumer_access("q"):
        for expiry in expiries:
            try:
                if latest_index is None or not isinstance(
                    latest_index.payload, NormalizedIndexPrice
                ):
                    raise ValueError("NO_CAUSAL_INDEX_PRICE")
                state = make_forward_discount_state(
                    replay,
                    view,
                    forward=float(latest_index.payload.price),
                    discount_factor=1.0,
                    expiry_utc=expiry,
                    forward_source=ForwardSource.INDEX_SPOT_PROXY_ASSUMPTION,
                    forward_evidence=(latest_index.record_id,),
                    discount_source=DiscountSource.FLAT_DISCOUNT_ASSUMPTION,
                    discount_evidence=("assumption:flat D=1",),
                )
                surface = build_minimum_surface_slice(replay, view, forward_discount=state)
                q_slices.append(
                    {
                        "expiry_utc": expiry.isoformat(),
                        "result_type": type(surface).__name__,
                        "validity": surface.validity,
                        "usable_paired_strikes": len(surface.call_nodes),
                        "input_quotes": surface.input_quote_count,
                        "invalid_quotes": surface.invalid_quote_count,
                        "static_arbitrage": surface.static_arbitrage_status,
                        "support": surface.support_status,
                        "failure_codes": [item.value for item in surface.failure_codes],
                        "forward_source": state.forward_source.value,
                        "discount_source": state.discount_source.value,
                        "upper_support": "NOT_INVENTED; Q DISTRIBUTION NOT PROJECTED",
                    }
                )
            except Exception as exc:
                q_slices.append(
                    {
                        "expiry_utc": expiry.isoformat(),
                        "result_type": type(exc).__name__,
                        "failure": str(exc),
                    }
                )

    with observations.consumer_access("p_star"):
        pstar = estimate_physical_distribution(replay, view, horizon_seconds=3600)
    pstar_pairs = [
        {
            "start_sequence": pair.start_raw_record_sequence,
            "end_sequence": pair.end_raw_record_sequence,
            "start_record_id": pair.start_record_id,
            "end_record_id": pair.end_record_id,
            "continuity_id": pair.continuity_id,
            "connection_id": pair.connection_id,
            "elapsed_seconds": (pair.end_available_utc - pair.start_available_utc).total_seconds(),
        }
        for pair in pstar.return_pairs
    ]

    fee_schedule = load_public_standard_option_fee_schedule(
        ROOT / "configs/market_truth/deribit_btc_usdc.yaml"
    )
    option_results: list[dict[str, Any]] = []
    option_metadata = observations.option_metadata
    with observations.consumer_access("execution_000f"):
        quote_resolutions = resolve_option_quotes(replay, view, tuple(option_metadata))
    for instrument_id, metadata in option_metadata.items():
        row: dict[str, Any] = {"instrument_id": instrument_id}
        try:
            resolution = quote_resolutions[instrument_id]
            if resolution.error is not None:
                raise resolution.error
            quote = resolution.quote
            if quote is None:
                raise RuntimeError("batch quote resolution returned no quote or failure")
            quantity = (
                metadata.min_trade_amount
                if metadata.min_trade_amount is not None
                else Decimal("0.01")
            )
            buy = walk_marketable_order(quote, OrderSide.BUY, quantity)
            fee = estimate_option_trading_fee(
                fee_schedule,
                as_of_utc=quote.cutoff_utc,
                side=OrderSide.BUY,
                role=LiquidityRole.TAKER,
                quantity_btc=buy.filled_quantity_btc,
                execution_price=buy.vwap_usdc_per_btc or buy.touch_price_usdc_per_btc,
                underlying_index_price=quote.index_price,
                index_record_id=quote.index_record_id,
                fill=buy,
            )
            costs = marketable_cost_breakdown(
                quote,
                buy,
                fee,
                delivery_fee=unknown_cost(
                    "OWNER_DELIVERY_FEE_AND_DAILY_SCOPE_UNRESOLVED",
                    ExecutionFailureCode.ACCOUNT_FEE_TIER_UNVERIFIED,
                    provenance=fee_schedule.schedule_id,
                ),
                hedge_selected=False,
            )
            row.update(
                {
                    "result_type": type(quote).__name__,
                    "quote_record_id": quote.source_record_id,
                    "quote_sequence": quote.source_sequence,
                    "quantity_btc": str(quantity),
                    "minimum_btc": str(metadata.min_trade_amount),
                    "book_walk_state": buy.state.value,
                    "book_walk_classification": "DISPLAYED_BOOK_SIMULATION",
                    "public_fee_scenario_usdc": (
                        str(fee.scenario_component.amount_usdc)
                        if fee.scenario_component.amount_usdc is not None
                        else None
                    ),
                    "cost_state": "EXECUTION_ECONOMICS_INCOMPLETE",
                    "missing_components": list(costs.missing_components),
                    "owner_fee_tier": "UNKNOWN",
                }
            )
        except ExecutionEconomicsError as exc:
            row.update({"result_type": type(exc).__name__, "failure_code": exc.code.value})
        except Exception as exc:
            row.update({"result_type": type(exc).__name__, "failure": str(exc)})
        option_results.append(row)

    with observations.consumer_access("execution_000f"):
        hedge = resolve_hedge_market(replay, view, instrument_kind=HedgeInstrumentKind.PERPETUAL)
    return {
        "q": {
            "result_type": "MINIMUM_SURFACE_SLICE_PER_EXPIRY",
            "slices": q_slices,
            "counts_by_type": dict(sorted(counts.items())),
        },
        "p_star": {
            "result_type": type(pstar).__name__,
            "validity": pstar.validity,
            "failure_codes": [item.value for item in pstar.failure_codes],
            "aligned_return_count": pstar.aligned_return_count,
            "pairs": pstar_pairs,
            "minimum_claim": (
                "P_STAR_CODE_MINIMUM_DEMONSTRATED_DIAGNOSTICALLY"
                if len(pstar_pairs) >= 3
                else "BELOW_CODE_MINIMUM"
            ),
        },
        "execution_000f": {
            "result_type": "REPLAY_BOUND_PUBLIC_EXECUTION_DIAGNOSTIC",
            "perpetual": {
                "availability": hedge.availability.value,
                "instrument_id": hedge.instrument_id,
                "source_record_id": hedge.source_record_id,
                "source_sequence": hedge.source_sequence,
                "funding": str(hedge.current_funding_8h)
                if hedge.current_funding_8h is not None
                else None,
                "basis_usdc_per_btc": str(hedge.observed_basis_usdc_per_btc)
                if hedge.observed_basis_usdc_per_btc is not None
                else None,
            },
            "options": option_results,
            "fee_scope": "PUBLIC_STANDARD_SCENARIO_ONLY; OWNER_ACCOUNT_TIER_UNKNOWN",
            "orders_sent": False,
        },
    }


def _atomic_json(path: Path, value: dict[str, Any]) -> None:
    temporary = path.with_suffix(path.suffix + ".tmp")
    payload = (json.dumps(value, indent=2, sort_keys=True, default=str) + "\n").encode("utf-8")
    with temporary.open("wb") as stream:
        stream.write(payload)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temporary, path)


def _git_identity() -> dict[str, str]:
    return {
        "head": subprocess.run(
            ["git", "-C", str(ROOT), "rev-parse", "HEAD"],
            check=True,
            capture_output=True,
            text=True,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        ).stdout.strip(),
        "branch": subprocess.run(
            ["git", "-C", str(ROOT), "branch", "--show-current"],
            check=True,
            capture_output=True,
            text=True,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        ).stdout.strip(),
        "main": subprocess.run(
            ["git", "-C", str(ROOT), "rev-parse", "main"],
            check=True,
            capture_output=True,
            text=True,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        ).stdout.strip(),
    }


def _failure_receipt(
    *,
    task_id: str,
    stage: str,
    exc: BaseException,
    elapsed_seconds: float,
    progress: Mapping[str, Any] | None = None,
    plan_sha256: str | None = None,
) -> dict[str, Any]:
    incomplete = isinstance(exc, (TimeoutError, InterruptedError, KeyboardInterrupt)) or (
        type(exc).__name__ == "CancelledError"
    )
    return {
        "task_id": task_id,
        "result": "INCOMPLETE" if incomplete else "FAIL",
        "stage": stage,
        "failure": f"{type(exc).__name__}: {exc}",
        "elapsed_seconds": round(elapsed_seconds, 3),
        "resource_plan_sha256": plan_sha256,
        "partial_progress": dict(progress or {}),
        "safety": {
            "network": False,
            "public_capture": False,
            "credentials_or_private_api": False,
            "account_or_order_activity": False,
            "promotion": False,
            "four_hour_rerun_ready": False,
            "owner_capture_authorization_present": False,
            "launch_permitted": False,
        },
    }


def _ensure_fresh_attempt(output: Path) -> None:
    if (output / "OV1-001_R4B2_EVIDENCE_RECEIPT.json").exists() or (
        output / "r4b2-progress.json"
    ).exists():
        raise FileExistsError(
            "R4B2 output already contains a receipt/progress record; refusing resume or composition"
        )


def run(
    source: Path,
    output: Path,
    *,
    resource_plan_path: Path = DEFAULT_RESOURCE_PLAN,
    deadline_start_monotonic_ns: int,
    external_deadline_monotonic_ns: int,
    external_plan_sha256: str,
) -> dict[str, Any]:
    resource_plan = load_resource_plan(
        resource_plan_path,
        expected_sha256=PINNED_PLAN_SHA256,
        require_executable=True,
    )
    expected_deadline_ns = derive_deadline_ns(resource_plan, deadline_start_monotonic_ns)
    assert_deadline_agreement(
        plan_sha256=resource_plan.plan_sha256,
        internal_plan_sha256=resource_plan.plan_sha256,
        external_plan_sha256=external_plan_sha256,
        internal_deadline_ns=expected_deadline_ns,
        external_deadline_ns=external_deadline_monotonic_ns,
    )
    started_ns = deadline_start_monotonic_ns
    deadline_ns = expected_deadline_ns
    deadline = deadline_ns / 1_000_000_000
    now_monotonic_ns = _deadline_clock_ns()
    validate_monotonic_origin(started_ns, now_monotonic_ns)
    if now_monotonic_ns >= deadline_ns:
        raise TimeoutError("qualification deadline elapsed before child startup")
    cpu_started = time.process_time()
    if source.is_symlink():
        raise CaptureIntegrityError("preserved source path cannot be a symlink")
    source = source.resolve(strict=True)
    output.mkdir(parents=True, exist_ok=True)
    final_path = output / "OV1-001_R4B2_EVIDENCE_RECEIPT.json"
    progress_path = output / "r4b2-progress.json"
    _ensure_fresh_attempt(output)
    progress: dict[str, Any] = {
        "task_id": TASK_ID,
        "stage": "SOURCE_HASHES_BEFORE",
        "started_at_utc": datetime.now().astimezone().isoformat(),
        "source": str(source),
        "frozen_cutoffs": list(FROZEN_CUTOFFS),
        "expected_normalized_extents": list(FROZEN_NORMALIZED_EXTENTS),
        "resource_plan_sha256": resource_plan.plan_sha256,
        "deadline_start_monotonic_ns": started_ns,
        "deadline_monotonic_ns": deadline_ns,
        "deadline_limit_seconds": resource_plan.t_limit_seconds,
        "monotonic_elapsed_ns": _elapsed_ns_since(started_ns),
        "cumulative_logical_io_bytes": 0,
        "process_tree_rss_bytes": None,
        "terminal_state": "RUNNING",
    }
    _atomic_json(progress_path, progress)
    spool_sources: list[_VerifiedReplaySource] = []
    authenticated_read_bytes = 0
    io_guard = CumulativeIOGuard()
    io_post_verification_reserve = 0
    last_heartbeat_ns = _deadline_clock_ns()

    def persist_progress(
        *,
        force: bool = False,
        phase: str | None = None,
        raw_cursor: int | None = None,
        normalized_count: int | None = None,
        source_records_verified: int | None = None,
        source_records_normalized: int | None = None,
        artifact_name: str | None = None,
        artifact_bytes_hashed: int | None = None,
    ) -> None:
        nonlocal last_heartbeat_ns
        now_ns = _deadline_clock_ns()
        if not force and now_ns - last_heartbeat_ns < 5_000_000_000:
            return
        if phase is not None:
            progress["stage"] = phase
        if raw_cursor is not None:
            progress["raw_cursor"] = raw_cursor
        if normalized_count is not None:
            progress["normalized_count"] = normalized_count
        if source_records_verified is not None:
            progress["source_records_verified"] = source_records_verified
        if source_records_normalized is not None:
            progress["source_records_normalized"] = source_records_normalized
        if artifact_name is not None:
            progress["current_artifact"] = artifact_name
            progress["artifact_bytes_hashed"] = artifact_bytes_hashed
        progress["monotonic_elapsed_ns"] = max(0, now_ns - started_ns)
        progress["cumulative_logical_io_bytes"] = io_guard.total_bytes
        progress["logical_io_by_operation_bytes"] = io_guard.snapshot()["by_operation_bytes"]
        _atomic_json(progress_path, progress)
        last_heartbeat_ns = now_ns

    try:
        repository_start = _git_identity()
        progress["repository_start"] = repository_start
        persist_progress(force=True, phase="RUN_PACKAGE_PREFLIGHT")
        pinned_receipts_before = _pinned_receipt_identities()
        persist_progress(force=True, phase="SOURCE_PRE_HASH")
        (
            before_hashes,
            before_sizes,
            before_read_bytes,
            raw_bytes,
            normalized_bytes,
        ) = _source_hashes(
            source,
            lambda name, size: persist_progress(
                phase="SOURCE_PRE_HASH", artifact_name=name, artifact_bytes_hashed=size
            ),
        )
        io_guard.record("source_pre_hash", before_read_bytes)
        if repository_start["head"] != resource_plan.document["repository"].get(
            "expected_executable_head"
        ):
            raise ResourcePlanError("repository HEAD does not match the pinned resource plan")
        planned_source = resource_plan.document["source_identity"]
        if raw_bytes != planned_source.get("raw_bytes") or normalized_bytes != planned_source.get(
            "normalized_bytes"
        ):
            raise CaptureIntegrityError(
                "source byte identity differs from the pinned resource plan"
            )
        progress.update(
            {
                "stage": "SOURCE_HASHES_VERIFIED",
                "source_hashes_before": before_hashes,
                "source_hash_read_bytes": before_read_bytes,
                "raw_source_bytes": raw_bytes,
                "normalized_source_bytes": normalized_bytes,
            }
        )
        persist_progress(force=True, phase="SOURCE_PRE_HASH_COMPLETE")

        input_build_reads = (
            2 * raw_bytes
            + normalized_bytes
            + 5 * (source / "capture-manifest.json").stat().st_size
            + 2 * (source / "session-manifest.json").stat().st_size
        )
        io_guard.record("semantic_source_verification_and_normalization", input_build_reads)
        expected_spool_bytes = raw_bytes + normalized_bytes + 128 * 1024**2

        original_publish = ReplaySpoolBuilder.publish
        original_read = _VerifiedReplaySource._read_authenticated
        original_verify = cast(Any, normalize_module).verify_raw_session_stream
        original_iter = cast(Any, normalize_module)._iter_verified_raw_records
        source_verified_count = 0
        source_normalized_count = 0

        def source_resource_callback() -> str | None:
            nonlocal source_verified_count
            source_verified_count += 1024
            _check_interruption(deadline=deadline)
            persist_progress(
                phase="SOURCE_SEMANTIC_VERIFICATION",
                source_records_verified=source_verified_count,
            )
            return None

        def monitored_verify_raw(directory: Path, **kwargs: Any) -> Any:
            kwargs["resource_callback"] = source_resource_callback
            return original_verify(directory, **kwargs)

        def monitored_normalization(*args: Any, **kwargs: Any) -> Iterator[Any]:
            nonlocal source_normalized_count
            for entry in original_iter(*args, **kwargs):
                source_normalized_count += 1
                if source_normalized_count % 1024 == 0:
                    _check_interruption(deadline=deadline)
                    persist_progress(
                        phase="SOURCE_DETERMINISTIC_NORMALIZATION",
                        source_records_normalized=source_normalized_count,
                    )
                yield entry

        def capture_publish(builder: ReplaySpoolBuilder, **kwargs: Any) -> _VerifiedReplaySource:
            source_object = original_publish(builder, **kwargs)
            spool_sources.append(source_object)
            return source_object

        def count_authenticated_read(
            verified_source: _VerifiedReplaySource,
            name: str,
            size: int,
            expected_sha256: str,
        ) -> bytes:
            nonlocal authenticated_read_bytes
            data = original_read(verified_source, name, size, expected_sha256)
            authenticated_read_bytes += len(data)
            io_guard.record("authenticated_replay_digests_probes_diagnostics", len(data))
            if (
                authenticated_read_bytes > authenticated_read_budget
                or io_guard.total_bytes + io_post_verification_reserve > IO_BUDGET_BYTES
            ):
                raise RuntimeError("R4B2 cumulative logical read guard exceeded 64 GiB")
            persist_progress()
            return data

        publish_patch = patch.object(ReplaySpoolBuilder, "publish", capture_publish)
        read_patch = patch.object(
            _VerifiedReplaySource, "_read_authenticated", count_authenticated_read
        )
        verify_patch = patch.object(
            normalize_module, "verify_raw_session_stream", monitored_verify_raw
        )
        normalization_patch = patch.object(
            normalize_module, "_iter_verified_raw_records", monitored_normalization
        )
        publish_patch.start()
        read_patch.start()
        verify_patch.start()
        normalization_patch.start()

        persist_progress(force=True, phase="SOURCE_SEMANTIC_VERIFY_AND_SPOOL_BUILD")
        spool_build_started = time.monotonic()
        replay_one = VerifiedReplaySession.from_directory(source)
        normalization_patch.stop()
        verify_patch.stop()
        if len(spool_sources) != 1:
            raise RuntimeError("verified source capability was not created exactly once")
        source_object = spool_sources[0]
        if replay_one.verified_source_identity != planned_source.get(
            "verified_source_identity"
        ) or replay_one.capture_session_id != planned_source.get("capture_session_id"):
            raise CaptureIntegrityError("verified source identity differs from the resource plan")
        progress.update(
            {
                "source_identity": replay_one.verified_source_identity,
                "capture_session_id": replay_one.capture_session_id,
                "spool_build_seconds": round(time.monotonic() - spool_build_started, 3),
                "stage": "SPOOL_VERIFICATION_BEFORE",
            }
        )
        persist_progress(force=True, phase="SPOOL_PRE_VERIFICATION")

        spool_before = _spool_snapshot(
            source,
            source_object,
            lambda name, size: persist_progress(
                phase="SPOOL_PRE_VERIFICATION", artifact_name=name, artifact_bytes_hashed=size
            ),
        )
        if spool_before["total_bytes"] > expected_spool_bytes:
            raise RuntimeError("verified spool exceeded its established size projection")
        if spool_before["manifest_sha256"] != planned_source.get(
            "spool_manifest_sha256"
        ) or spool_before["total_bytes"] != planned_source.get("spool_bytes"):
            raise CaptureIntegrityError("spool identity differs from the pinned resource plan")
        io_guard.record("spool_pre_verification", spool_before["total_bytes"])
        io_post_verification_reserve = spool_before["total_bytes"] + before_read_bytes
        authenticated_read_budget = (
            IO_BUDGET_BYTES - io_guard.total_bytes - io_post_verification_reserve
        )
        if authenticated_read_budget <= 0:
            raise RuntimeError("R4B2 projected source/spool reads exceed the 64-GiB guard")
        progress.update(
            {
                "spool_manifest_sha256_before": spool_before["manifest_sha256"],
                "spool_file_count_before": len(spool_before["files"]),
                "spool_bytes_before": spool_before["total_bytes"],
                "stage": "TRAVERSAL_A",
            }
        )
        persist_progress(force=True, phase="TRAVERSAL_A")

        def save_checkpoint(
            traversal_number: int,
        ) -> Callable[[str, QualificationCheckpoint], None]:
            def save(key: str, checkpoint: QualificationCheckpoint) -> None:
                checkpoints = progress.setdefault("transcript_checkpoints", {})
                checkpoints[f"{traversal_number}:{key}"] = asdict(checkpoint)
                progress["stage"] = f"TRAVERSAL_{traversal_number}_{key}"
                persist_progress(
                    force=True,
                    raw_cursor=checkpoint.raw_cursor,
                    normalized_count=checkpoint.normalized_count,
                )

            return save

        diagnostic_observer = _IncrementalDiagnosticObserver(replay_one)
        proof_a = _traverse(
            replay_one,
            traversal=1,
            diagnostics=_diagnostics,
            diagnostic_observer=diagnostic_observer,
            deadline=deadline,
            progress_callback=save_checkpoint(1),
            resource_progress_callback=lambda phase, _raw, normalized, cursor: persist_progress(
                phase=phase, raw_cursor=cursor, normalized_count=normalized
            ),
        )
        if set(proof_a.diagnostics) != {str(cutoff) for cutoff in FROZEN_CUTOFFS}:
            raise RuntimeError("traversal A is missing diagnostics for a frozen view")
        actual_extents = tuple(
            proof_a.view_bindings[str(cutoff)]["normalized_extent"] for cutoff in FROZEN_CUTOFFS
        )
        if actual_extents != FROZEN_NORMALIZED_EXTENTS:
            raise RuntimeError("frozen cutoff normalized extents differ from the approved contract")
        progress["stage"] = "TRAVERSAL_A_PROOF_COMPLETE"
        persist_progress(force=True)

        progress["stage"] = "TRAVERSAL_B"
        persist_progress(force=True)
        replay_two = VerifiedReplaySession.from_directory(source)
        if id(replay_two) == id(replay_one):
            raise RuntimeError("traversal B reused traversal A replay issuer")
        proof_b = _traverse(
            replay_two,
            traversal=2,
            foreign_views=proof_a.views,
            deadline=deadline,
            progress_callback=save_checkpoint(2),
            resource_progress_callback=lambda phase, _raw, normalized, cursor: persist_progress(
                phase=phase, raw_cursor=cursor, normalized_count=normalized
            ),
        )
        for view in proof_b.views.values():
            _assert_rejects_foreign_view(replay_one, view)
        _compare_traversals(proof_a, proof_b)
        progress["stage"] = "TRAVERSAL_B_PROOF_COMPLETE"
        persist_progress(force=True)

        progress["stage"] = "SPOOL_VERIFICATION_AFTER"
        persist_progress(force=True)
        spool_after = _spool_snapshot(
            source,
            source_object,
            lambda name, size: persist_progress(
                phase="SPOOL_POST_VERIFICATION", artifact_name=name, artifact_bytes_hashed=size
            ),
        )
        io_guard.record("spool_post_verification", spool_after["total_bytes"])
        if spool_before != spool_after:
            raise RuntimeError("spool endpoint file identities differ")

        progress["stage"] = "SOURCE_HASHES_AFTER"
        persist_progress(force=True)
        (
            after_hashes,
            after_sizes,
            after_read_bytes,
            raw_bytes_after,
            normalized_bytes_after,
        ) = _source_hashes(
            source,
            lambda name, size: persist_progress(
                phase="SOURCE_POST_HASH", artifact_name=name, artifact_bytes_hashed=size
            ),
        )
        io_guard.record("source_post_hash", after_read_bytes)
        pinned_receipts_after = _pinned_receipt_identities()
        if before_hashes != after_hashes or raw_bytes != raw_bytes_after:
            raise RuntimeError("preserved raw or authority source changed during qualification")
        if normalized_bytes != normalized_bytes_after:
            raise RuntimeError("preserved normalized source changed during qualification")
        if pinned_receipts_before != pinned_receipts_after:
            raise RuntimeError("pinned source receipt identities changed during qualification")

        logical_read_bytes = io_guard.total_bytes
        expected_logical_read_bytes = (
            before_read_bytes
            + input_build_reads
            + authenticated_read_bytes
            + spool_before["total_bytes"]
            + spool_after["total_bytes"]
            + after_read_bytes
        )
        if logical_read_bytes != expected_logical_read_bytes:
            raise RuntimeError("cumulative logical-I/O ledger does not reconcile to harness totals")
        if logical_read_bytes > IO_BUDGET_BYTES:
            raise RuntimeError("R4B2 cumulative logical read guard exceeded 64 GiB")
        if len(spool_sources) != 1 or spool_sources[0] is not source_object:
            raise RuntimeError("replay traversals did not share one verified source capability")
        _check_interruption(deadline=deadline)

        repository_end = _git_identity()
        if repository_end != repository_start:
            raise RuntimeError("repository branch or HEAD changed during qualification")

        result = {
            "task_id": TASK_ID,
            "result": "PASS",
            "resource_plan": {
                "sha256": resource_plan.plan_sha256,
                "t_limit_seconds": resource_plan.t_limit_seconds,
                "deadline_start_monotonic_ns": started_ns,
                "deadline_monotonic_ns": deadline_ns,
            },
            "repository": {
                "starting_head": repository_start["head"],
                "branch": repository_start["branch"],
                "main": repository_start["main"],
                "source_directory": str(source),
            },
            "preserved_source": {
                "source_hashes_before": before_hashes,
                "source_hashes_after": after_hashes,
                "source_sizes_before": before_sizes,
                "source_sizes_after": after_sizes,
                "pinned_receipt_identities": pinned_receipts_before,
                "raw_bytes": raw_bytes,
                "normalized_bytes": normalized_bytes,
                "raw_chunk_count": len(spool_sources[0].raw_artifact_ranges),
            },
            "spool": {
                "before": spool_before,
                "after": spool_after,
                "authenticated_read_bytes": authenticated_read_bytes,
                "source_build_seconds": progress["spool_build_seconds"],
                "staging_state": "PUBLISHED_AFTER_COMPLETE_SOURCE_VERIFICATION",
                "root": str(source.parent / ".ov1-replay-spools"),
                "endpoint_equality_claim": "PRESERVED; NOT CONTINUOUS_IMMUTABILITY",
            },
            "qualification": {
                "cutoffs": list(FROZEN_CUTOFFS),
                "expected_normalized_extents": list(FROZEN_NORMALIZED_EXTENTS),
                "qualification_transcript": {
                    "formula": (
                        "canonical_json(raw_record) UTF-8 LF, then each normalized "
                        "model_dump(mode=json, exclude_none=False) canonical_json UTF-8 LF"
                    ),
                    "hash": "incremental SHA-256; checkpoints at four cutoffs and EOF",
                    "authority": "EVIDENCE_ONLY; NO REPLAY OR PROMOTION AUTHORITY",
                },
                "canonical_prefix_digest": (
                    "existing VerifiedReplaySession.authoritative_view implementation; unchanged"
                ),
                "traversal_a": _proof_dict(proof_a),
                "traversal_b": _proof_dict(proof_b),
                "distinct_replay_issuers": proof_a.issuer_identity != proof_b.issuer_identity,
                "same_verified_source_capability": True,
                "independent_source_normalizations_claimed": False,
                "source_identity_equal": proof_a.source_identity == proof_b.source_identity,
                "transcript_and_checkpoints_deterministic": proof_a.checkpoints
                == proof_b.checkpoints,
                "canonical_views_deterministic": _canonical_view_bindings(proof_a)
                == _canonical_view_bindings(proof_b),
                "canonical_view_bindings": _canonical_view_bindings(proof_a),
                "old_views_stable_after_advance": True,
                "cross_issuer_rejection_both_directions": True,
                "diagnostics_run_once_on_traversal_a": {key: 1 for key in proof_a.diagnostics},
                "diagnostic_observation_strategy": (
                    "TRAVERSAL_A_EMISSION_FED_QUALIFICATION_ONLY_SNAPSHOTS"
                ),
                "diagnostic_snapshot_bindings": proof_a.diagnostic_snapshot_bindings,
                "complete_view_content_identity_scans": 0,
                "full_old_view_rereads": 0,
                "traversal_b_diagnostics": 0,
                "logical_read_bytes": logical_read_bytes,
                "logical_read_budget_bytes": IO_BUDGET_BYTES,
                "logical_read_budget_pass": logical_read_bytes <= IO_BUDGET_BYTES,
                "logical_io_ledger": io_guard.snapshot(),
                "estimated_spool_bytes": expected_spool_bytes,
                "elapsed_seconds": round(_elapsed_ns_since(started_ns) / 1_000_000_000, 3),
                "cpu_seconds": round(time.process_time() - cpu_started, 3),
                "rss_hard_cap_bytes": RSS_HARD_CAP_BYTES,
                "process_tree_rss_measured_externally": True,
            },
            "safety": {
                "network": False,
                "public_capture": False,
                "credentials_or_private_api": False,
                "account_or_order_activity": False,
                "promotion": False,
                "source_disposition": "NON_PROMOTABLE_DIAGNOSTIC_ONLY",
                "four_hour_rerun_ready": False,
                "owner_capture_authorization_present": False,
                "launch_permitted": False,
            },
            "next_critical_path_task": NEXT_TASK,
        }
        _check_interruption(deadline=deadline)
        progress["stage"] = "FINALIZATION"
        persist_progress(force=True)
        _atomic_json(final_path, result)
        _check_interruption(deadline=deadline)
        progress["stage"] = "COMPLETE"
        progress["result"] = "PASS"
        progress["terminal_state"] = "PASS"
        persist_progress(force=True)
        _check_interruption(deadline=deadline)
        return result
    except BaseException as exc:
        failure = _failure_receipt(
            task_id=TASK_ID,
            stage=str(progress.get("stage", "UNKNOWN")),
            exc=exc,
            elapsed_seconds=_elapsed_ns_since(started_ns) / 1_000_000_000,
            progress=progress,
            plan_sha256=resource_plan.plan_sha256,
        )
        failure.update(
            {
                "authenticated_read_bytes": authenticated_read_bytes,
                "source_hashes_before": progress.get("source_hashes_before"),
                "spool_directory": str(spool_sources[0].root) if spool_sources else None,
            }
        )
        try:
            _atomic_json(final_path, failure)
            progress.update(
                {
                    "stage": "INTERRUPTED" if failure["result"] == "INCOMPLETE" else "FAILED",
                    "result": failure["result"],
                    "failure": failure["failure"],
                    "terminal_state": (
                        "TIMEOUT_INCOMPLETE"
                        if isinstance(exc, TimeoutError)
                        else "CANCELLED_INCOMPLETE"
                        if failure["result"] == "INCOMPLETE"
                        else "FAIL"
                    ),
                }
            )
            persist_progress(force=True)
        except BaseException as persist_exc:
            exc.add_note(f"failure evidence persistence also failed: {type(persist_exc).__name__}")
        raise
    finally:
        if "publish_patch" in locals():
            publish_patch.stop()
        if "read_patch" in locals():
            read_patch.stop()
        if "verify_patch" in locals():
            verify_patch.stop()
        if "normalization_patch" in locals():
            normalization_patch.stop()


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--source", type=Path, default=DEFAULT_SOURCE)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--resource-plan", type=Path, default=DEFAULT_RESOURCE_PLAN)
    parser.add_argument("--deadline-start-monotonic-ns", type=int, required=True)
    parser.add_argument("--external-deadline-monotonic-ns", type=int, required=True)
    parser.add_argument("--external-plan-sha256", required=True)
    args = parser.parse_args()
    result = run(
        args.source,
        args.output,
        resource_plan_path=args.resource_plan,
        deadline_start_monotonic_ns=args.deadline_start_monotonic_ns,
        external_deadline_monotonic_ns=args.external_deadline_monotonic_ns,
        external_plan_sha256=args.external_plan_sha256,
    )
    print(json.dumps(result, sort_keys=True, default=str), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
