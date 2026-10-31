"""Bounded, disk-backed storage used by verified authoritative replay.

This module creates no replay authority.  A source object is trusted only when
the replay implementation creates it after validating the complete capture and
normalization stream, and keeps it in its private authority registry.
"""

from __future__ import annotations

import hashlib
import json
import os
import struct
import tempfile
import uuid
from bisect import bisect_right
from collections import OrderedDict
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from threading import RLock
from typing import Any

from pydantic import ValidationError

from ov1.market.data import (
    CaptureManifest,
    NormalizedMarketRecord,
    RawCaptureRecord,
    canonical_json,
    sha256_text,
)
from ov1.market.storage import CaptureIntegrityError

_BLOCK_TARGET_BYTES = 8 * 1024 * 1024
_INDEX_PAGE_ENTRIES = 4096
_RAW_INDEX = struct.Struct(">QQQQQ")
_NORMALIZED_INDEX = struct.Struct(">QQQQQ")
_MAX_CACHED_BLOCKS = 4
_MAX_CACHED_INDEX_PAGES = 4
_SPOOL_FORMAT = "ov1.verified_replay_spool.v1"


@dataclass(frozen=True, slots=True)
class _BlockRef:
    name: str
    size: int
    sha256: str


@dataclass(frozen=True, slots=True)
class _IndexPageRef:
    name: str
    count: int
    sha256: str


class _BlockWriter:
    def __init__(self, directory: Path, prefix: str) -> None:
        self._directory = directory
        self._prefix = prefix
        self._refs: list[_BlockRef] = []
        self._stream: Any = None
        self._hasher: Any = None
        self._size = 0

    @property
    def refs(self) -> tuple[_BlockRef, ...]:
        return tuple(self._refs)

    def append(self, line: bytes) -> tuple[int, int, int]:
        if not line.endswith(b"\n") or b"\r\n" in line:
            raise CaptureIntegrityError("spool records require canonical LF framing")
        if self._stream is None or (
            self._size > 0 and self._size + len(line) > _BLOCK_TARGET_BYTES
        ):
            self._finish_block()
            block_id = len(self._refs)
            name = f"{self._prefix}-block-{block_id:06d}.bin"
            self._stream = (self._directory / name).open("xb")
            self._hasher = hashlib.sha256()
            self._size = 0
        block_id = len(self._refs)
        offset = self._size
        self._stream.write(line)
        self._hasher.update(line)
        self._size += len(line)
        return block_id, offset, len(line)

    def finish(self) -> tuple[_BlockRef, ...]:
        self._finish_block()
        return self.refs

    def _finish_block(self) -> None:
        if self._stream is None:
            return
        self._stream.flush()
        os.fsync(self._stream.fileno())
        self._stream.close()
        name = f"{self._prefix}-block-{len(self._refs):06d}.bin"
        self._refs.append(_BlockRef(name, self._size, self._hasher.hexdigest()))
        self._stream = None
        self._hasher = None
        self._size = 0


class _IndexPageWriter:
    def __init__(self, directory: Path, prefix: str, entry: struct.Struct) -> None:
        self._directory = directory
        self._prefix = prefix
        self._entry = entry
        self._field_count = len(entry.unpack(b"\0" * entry.size))
        self._buffer = bytearray()
        self._count = 0
        self._refs: list[_IndexPageRef] = []

    @property
    def refs(self) -> tuple[_IndexPageRef, ...]:
        return tuple(self._refs)

    @property
    def entry_count(self) -> int:
        return self._count

    def append(self, *values: int) -> None:
        if len(values) != self._field_count:
            raise ValueError("index entry field count mismatch")
        try:
            self._buffer.extend(self._entry.pack(*values))
        except struct.error as exc:
            raise CaptureIntegrityError("index entry is outside its fixed-width range") from exc
        self._count += 1
        if len(self._buffer) == self._entry.size * _INDEX_PAGE_ENTRIES:
            self._flush_page()

    def finish(self) -> tuple[_IndexPageRef, ...]:
        self._flush_page()
        return self.refs

    def _flush_page(self) -> None:
        if not self._buffer:
            return
        page_id = len(self._refs)
        name = f"{self._prefix}-index-{page_id:06d}.bin"
        path = self._directory / name
        data = bytes(self._buffer)
        with path.open("xb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        count = len(data) // self._entry.size
        self._refs.append(_IndexPageRef(name, count, hashlib.sha256(data).hexdigest()))
        self._buffer.clear()


class ReplaySpoolBuilder:
    """Create an untrusted spool tree, then atomically publish its directory."""

    def __init__(self, spool_root: Path, source_identity: str | None) -> None:
        self.spool_root = spool_root.absolute()
        self.spool_root.mkdir(parents=True, exist_ok=True)
        if self.spool_root.is_symlink():
            raise CaptureIntegrityError("replay spool root cannot be a symlink")
        self.staging = Path(tempfile.mkdtemp(prefix=".building-", dir=self.spool_root))
        self._source_identity = source_identity
        self.raw_blocks = _BlockWriter(self.staging, "raw")
        self.normalized_blocks = _BlockWriter(self.staging, "normalized")
        self.raw_index = _IndexPageWriter(self.staging, "raw", _RAW_INDEX)
        self.normalized_index = _IndexPageWriter(self.staging, "normalized", _NORMALIZED_INDEX)

    @property
    def raw_count(self) -> int:
        return self.raw_index.entry_count

    @property
    def normalized_count(self) -> int:
        return self.normalized_index.entry_count

    def add_raw(self, line: bytes, normalized_start: int, normalized_count: int) -> None:
        block, offset, length = self.raw_blocks.append(line)
        self.raw_index.append(block, offset, length, normalized_start, normalized_count)

    def add_normalized(self, line: bytes, raw_sequence: int, item_index: int) -> None:
        block, offset, length = self.normalized_blocks.append(line)
        self.normalized_index.append(block, offset, length, raw_sequence, item_index)

    def publish(
        self,
        *,
        capture_session_id: str,
        source_identity: str,
        capture_manifest: CaptureManifest | None = None,
        capture_manifest_sha256: str,
        session_manifest_sha256: str | None,
        normalized_sha256: str,
        raw_artifacts: Sequence[tuple[int, int, str, str]],
    ) -> _VerifiedReplaySource:
        if self._source_identity is not None and self._source_identity != source_identity:
            raise CaptureIntegrityError("spool source identity changed before publication")
        raw_blocks = self.raw_blocks.finish()
        normalized_blocks = self.normalized_blocks.finish()
        raw_pages = self.raw_index.finish()
        normalized_pages = self.normalized_index.finish()
        manifest: dict[str, Any] = {
            "format": _SPOOL_FORMAT,
            "capture_session_id": capture_session_id,
            "source_identity": source_identity,
            "capture_config_hash": (
                capture_manifest.capture_config_hash if capture_manifest is not None else None
            ),
            "product_scope": capture_manifest.product_scope
            if capture_manifest is not None
            else None,
            "manifest_schema_version": (
                capture_manifest.manifest_schema_version if capture_manifest is not None else None
            ),
            "normalizer_version": (
                capture_manifest.normalizer_version if capture_manifest is not None else None
            ),
            "instrument_ids": capture_manifest.instrument_ids
            if capture_manifest is not None
            else None,
            "source_methods": capture_manifest.source_methods
            if capture_manifest is not None
            else None,
            "source_channels": capture_manifest.source_channels
            if capture_manifest is not None
            else None,
            "capture_manifest_sha256": capture_manifest_sha256,
            "session_manifest_sha256": session_manifest_sha256,
            "normalized_sha256": normalized_sha256,
            "raw_record_count": self.raw_count,
            "normalized_record_count": self.normalized_count,
            "block_target_bytes": _BLOCK_TARGET_BYTES,
            "index_page_entries": _INDEX_PAGE_ENTRIES,
            "raw_artifact_ranges": [
                {
                    "first_record_sequence": first,
                    "last_record_sequence": last,
                    "artifact_id": artifact_id,
                    "sha256": artifact_sha256,
                }
                for first, last, artifact_id, artifact_sha256 in raw_artifacts
            ],
            "raw_index_entry_bytes": _RAW_INDEX.size,
            "normalized_index_entry_bytes": _NORMALIZED_INDEX.size,
            "raw_blocks": [
                {"name": ref.name, "size": ref.size, "sha256": ref.sha256} for ref in raw_blocks
            ],
            "normalized_blocks": [
                {"name": ref.name, "size": ref.size, "sha256": ref.sha256}
                for ref in normalized_blocks
            ],
            "raw_index_pages": [
                {"name": ref.name, "count": ref.count, "sha256": ref.sha256} for ref in raw_pages
            ],
            "normalized_index_pages": [
                {"name": ref.name, "count": ref.count, "sha256": ref.sha256}
                for ref in normalized_pages
            ],
        }
        manifest_bytes = (canonical_json(manifest) + "\n").encode("utf-8")
        manifest_path = self.staging / "spool-manifest.json"
        with manifest_path.open("xb") as stream:
            stream.write(manifest_bytes)
            stream.flush()
            os.fsync(stream.fileno())
        # The full source identity remains bound by the authenticated manifest.
        # Keep the local cache name short enough for Windows MAX_PATH callers.
        published = self.spool_root / f"spool-{uuid.uuid4().hex}"
        os.replace(self.staging, published)
        try:
            published_manifest = (published / "spool-manifest.json").read_bytes()
        except OSError as exc:
            raise CaptureIntegrityError(f"published spool manifest cannot be read: {exc}") from exc
        if published_manifest != manifest_bytes:
            raise CaptureIntegrityError("published spool manifest changed during publication")
        return _VerifiedReplaySource(
            root=published,
            session_id=capture_session_id,
            source_identity=source_identity,
            capture_manifest=capture_manifest,
            capture_manifest_sha256=capture_manifest_sha256,
            session_manifest_sha256=session_manifest_sha256,
            normalized_sha256=normalized_sha256,
            manifest_sha256=hashlib.sha256(manifest_bytes).hexdigest(),
            raw_count=self.raw_count,
            normalized_count=self.normalized_count,
            raw_artifact_ranges=tuple(raw_artifacts),
            raw_blocks=raw_blocks,
            normalized_blocks=normalized_blocks,
            raw_pages=raw_pages,
            normalized_pages=normalized_pages,
            raw_entry=_RAW_INDEX,
            normalized_entry=_NORMALIZED_INDEX,
        )

    def leave_incomplete(self) -> None:
        """Keep failed construction visibly untrusted for forensic inspection."""
        # The builder never registers a staging directory as a trusted source.


@dataclass(slots=True, eq=False, weakref_slot=True)
class _VerifiedReplaySource:
    root: Path
    session_id: str
    source_identity: str
    capture_manifest: CaptureManifest | None
    capture_manifest_sha256: str
    session_manifest_sha256: str | None
    normalized_sha256: str
    manifest_sha256: str
    raw_count: int
    normalized_count: int
    raw_artifact_ranges: tuple[tuple[int, int, str, str], ...]
    raw_blocks: tuple[_BlockRef, ...]
    normalized_blocks: tuple[_BlockRef, ...]
    raw_pages: tuple[_IndexPageRef, ...]
    normalized_pages: tuple[_IndexPageRef, ...]
    raw_entry: struct.Struct
    normalized_entry: struct.Struct
    capability: object = field(default_factory=object)
    raw_artifact_firsts: tuple[int, ...] = field(init=False)
    logical_read_bytes: int = 0
    _block_cache: OrderedDict[tuple[str, int], bytes] = field(default_factory=OrderedDict)
    _page_cache: OrderedDict[tuple[str, int], bytes] = field(default_factory=OrderedDict)
    _lock: RLock = field(default_factory=RLock)
    root_identity: Path = field(init=False)

    def __post_init__(self) -> None:
        self.root_identity = self.root.resolve(strict=True)
        self.raw_artifact_firsts = tuple(item[0] for item in self.raw_artifact_ranges)

    def raw_location(self, sequence: int) -> tuple[int, int, int, int, int]:
        if type(sequence) is not int or sequence < 1 or sequence > self.raw_count:
            raise CaptureIntegrityError("raw spool sequence is outside the verified source")
        row = self._index_row("raw", sequence - 1)
        if row[3] + row[4] > self.normalized_count:
            raise CaptureIntegrityError("raw spool index exceeds normalized source extent")
        return row

    def normalized_location(self, ordinal: int) -> tuple[int, int, int, int, int]:
        if type(ordinal) is not int or ordinal < 0 or ordinal >= self.normalized_count:
            raise CaptureIntegrityError("normalized spool ordinal is outside the verified source")
        return self._index_row("normalized", ordinal)

    def read_raw_line(self, sequence: int) -> bytes:
        block, offset, length, _start, _count = self.raw_location(sequence)
        line = self._read_frame("raw", block, offset, length)
        if not line.endswith(b"\n") or b"\r\n" in line:
            raise CaptureIntegrityError("raw spool frame has invalid canonical framing")
        return line

    def read_raw_record(self, sequence: int) -> RawCaptureRecord:
        line = self.read_raw_line(sequence)
        try:
            record = RawCaptureRecord.model_validate_json(line[:-1])
        except ValidationError as exc:
            raise CaptureIntegrityError(
                f"authenticated raw spool record is invalid: {exc}"
            ) from exc
        if (
            record.record_sequence != sequence
            or record.capture_session_id != self.session_id
            or canonical_json(record).encode("utf-8") + b"\n" != line
        ):
            raise CaptureIntegrityError("authenticated raw spool record identity is inconsistent")
        return record

    def read_normalized_line(self, ordinal: int, *, extent: int) -> tuple[bytes, int, int]:
        if type(extent) is not int or extent < 0 or ordinal < 0 or ordinal >= extent:
            raise CaptureIntegrityError("normalized access exceeds its trusted prefix extent")
        block, offset, length, raw_sequence, item_index = self.normalized_location(ordinal)
        if raw_sequence < 1 or raw_sequence > self.raw_count:
            raise CaptureIntegrityError("normalized index references an invalid raw sequence")
        raw_row = self.raw_location(raw_sequence)
        if not raw_row[3] <= ordinal < raw_row[3] + raw_row[4]:
            raise CaptureIntegrityError("normalized index is outside its raw sequence range")
        line = self._read_frame("normalized", block, offset, length)
        if not line.endswith(b"\n") or b"\r\n" in line:
            raise CaptureIntegrityError("normalized spool frame has invalid canonical framing")
        return line, raw_sequence, item_index

    def read_normalized_record(
        self,
        ordinal: int,
        *,
        extent: int,
        raw_cutoff: int,
    ) -> NormalizedMarketRecord:
        line, raw_sequence, item_index = self.read_normalized_line(ordinal, extent=extent)
        if raw_sequence > raw_cutoff:
            raise CaptureIntegrityError("normalized access exceeds its trusted raw cutoff")
        raw_line = self.read_raw_line(raw_sequence)
        try:
            raw = RawCaptureRecord.model_validate_json(raw_line[:-1])
            record = NormalizedMarketRecord.model_validate_json(line[:-1])
        except ValidationError as exc:
            raise CaptureIntegrityError(f"authenticated spool record is invalid: {exc}") from exc
        if (
            raw.record_sequence != raw_sequence
            or raw.capture_session_id != self.session_id
            or canonical_json(raw).encode("utf-8") + b"\n" != raw_line
            or record.raw_record_sequence != raw_sequence
            or record.item_index != item_index
            or record.capture_session_id != self.session_id
            or canonical_json(record).encode("utf-8") + b"\n" != line
            or record.raw_record_sha256 != sha256_text(canonical_json(raw))
        ):
            raise CaptureIntegrityError("authenticated normalized spool lineage is inconsistent")
        artifact_position = bisect_right(self.raw_artifact_firsts, raw_sequence) - 1
        if artifact_position < 0:
            raise CaptureIntegrityError("normalized spool record has no raw artifact authority")
        first, last, artifact_id, artifact_sha256 = self.raw_artifact_ranges[artifact_position]
        if (
            not first <= raw_sequence <= last
            or record.raw_artifact_id != artifact_id
            or record.raw_artifact_sha256 != artifact_sha256
        ):
            raise CaptureIntegrityError("normalized spool record references the wrong raw artifact")
        object.__setattr__(record, "_causal_raw_record", raw)
        return record

    def _read_normalized_step(
        self,
        raw: RawCaptureRecord,
        *,
        raw_sequence: int,
        normalized_start: int,
        normalized_count: int,
    ) -> tuple[tuple[NormalizedMarketRecord, bytes], ...]:
        """Validate the normalized emissions for one already-validated raw record."""
        location = self.raw_location(raw_sequence)
        if (
            type(raw) is not RawCaptureRecord
            or raw.record_sequence != raw_sequence
            or raw.capture_session_id != self.session_id
            or location[3] != normalized_start
            or location[4] != normalized_count
        ):
            raise CaptureIntegrityError("trusted raw step does not match its normalized range")

        raw_sha256 = sha256_text(canonical_json(raw))
        artifact_position = bisect_right(self.raw_artifact_firsts, raw_sequence) - 1
        if artifact_position < 0:
            raise CaptureIntegrityError("normalized spool record has no raw artifact authority")
        first, last, artifact_id, artifact_sha256 = self.raw_artifact_ranges[artifact_position]
        if not first <= raw_sequence <= last:
            raise CaptureIntegrityError("normalized spool record references an invalid artifact")

        rows: list[tuple[NormalizedMarketRecord, bytes]] = []
        for ordinal in range(normalized_start, normalized_start + normalized_count):
            line, indexed_raw_sequence, item_index = self.read_normalized_line(
                ordinal, extent=self.normalized_count
            )
            if indexed_raw_sequence != raw_sequence:
                raise CaptureIntegrityError("normalized range crossed its trusted raw step")
            try:
                record = NormalizedMarketRecord.model_validate_json(line[:-1])
            except ValidationError as exc:
                raise CaptureIntegrityError(
                    f"authenticated normalized spool record is invalid: {exc}"
                ) from exc
            if (
                record.raw_record_sequence != raw_sequence
                or record.item_index != item_index
                or record.capture_session_id != self.session_id
                or canonical_json(record).encode("utf-8") + b"\n" != line
                or record.raw_record_sha256 != raw_sha256
                or record.raw_artifact_id != artifact_id
                or record.raw_artifact_sha256 != artifact_sha256
            ):
                raise CaptureIntegrityError(
                    "authenticated normalized spool lineage is inconsistent"
                )
            object.__setattr__(record, "_causal_raw_record", raw)
            rows.append((record, line))
        if len(rows) != normalized_count:
            raise CaptureIntegrityError("normalized step emission count is inconsistent")
        return tuple(rows)

    def _index_row(self, kind: str, ordinal: int) -> tuple[int, int, int, int, int]:
        pages = self.raw_pages if kind == "raw" else self.normalized_pages
        entry = self.raw_entry if kind == "raw" else self.normalized_entry
        page_id, within = divmod(ordinal, _INDEX_PAGE_ENTRIES)
        if page_id >= len(pages) or within >= pages[page_id].count:
            raise CaptureIntegrityError("replay spool index page is missing or truncated")
        data = self._read_page(kind, page_id)
        start = within * entry.size
        end = start + entry.size
        if end > len(data):
            raise CaptureIntegrityError("replay spool index entry is truncated")
        return entry.unpack(data[start:end])

    def _read_page(self, kind: str, page_id: int) -> bytes:
        key = (kind, page_id)
        with self._lock:
            cached = self._page_cache.get(key)
            if cached is not None:
                self._page_cache.move_to_end(key)
                return cached
            refs = self.raw_pages if kind == "raw" else self.normalized_pages
            entry = self.raw_entry if kind == "raw" else self.normalized_entry
            if page_id < 0 or page_id >= len(refs):
                raise CaptureIntegrityError("replay spool page is outside its verified manifest")
            data = self._read_authenticated(
                refs[page_id].name,
                refs[page_id].count * entry.size,
                refs[page_id].sha256,
            )
            self._page_cache[key] = data
            self._page_cache.move_to_end(key)
            while len(self._page_cache) > _MAX_CACHED_INDEX_PAGES:
                self._page_cache.popitem(last=False)
            return data

    def _read_frame(self, kind: str, block_id: int, offset: int, length: int) -> bytes:
        refs = self.raw_blocks if kind == "raw" else self.normalized_blocks
        if block_id < 0 or block_id >= len(refs) or offset < 0 or length < 1:
            raise CaptureIntegrityError("replay spool frame location is invalid")
        ref = refs[block_id]
        if offset + length > ref.size:
            raise CaptureIntegrityError("replay spool frame extends beyond its block")
        data = self._read_block(kind, block_id)
        return data[offset : offset + length]

    def _read_block(self, kind: str, block_id: int) -> bytes:
        key = (kind, block_id)
        with self._lock:
            cached = self._block_cache.get(key)
            if cached is not None:
                self._block_cache.move_to_end(key)
                return cached
            refs = self.raw_blocks if kind == "raw" else self.normalized_blocks
            if block_id < 0 or block_id >= len(refs):
                raise CaptureIntegrityError("replay spool block is outside its verified manifest")
            ref = refs[block_id]
            data = self._read_authenticated(ref.name, ref.size, ref.sha256)
            self._block_cache[key] = data
            self._block_cache.move_to_end(key)
            while len(self._block_cache) > _MAX_CACHED_BLOCKS:
                self._block_cache.popitem(last=False)
            return data

    def _read_authenticated(self, name: str, size: int, expected_sha256: str) -> bytes:
        if Path(name).name != name or name in {".", ".."}:
            raise CaptureIntegrityError("spool manifest contains an unsafe artifact name")
        if self.root.is_symlink() or self.root.resolve(strict=True) != self.root_identity:
            raise CaptureIntegrityError("verified spool root changed after publication")
        path = self.root / name
        if path.is_symlink():
            raise CaptureIntegrityError("verified spool artifact cannot be a symlink")
        try:
            data = path.read_bytes()
        except OSError as exc:
            raise CaptureIntegrityError(
                f"cannot read verified spool artifact {name}: {exc}"
            ) from exc
        if (
            path.is_symlink()
            or len(data) != size
            or hashlib.sha256(data).hexdigest() != expected_sha256
        ):
            raise CaptureIntegrityError(f"verified spool artifact failed authentication: {name}")
        if self.logical_read_bytes + len(data) > 64 * 1024**3:
            raise CaptureIntegrityError("replay spool reads exceeded the 64 GiB guard")
        self.logical_read_bytes += len(data)
        return data

    def manifest_sizes(self) -> tuple[int, int, int]:
        block_bytes = sum(ref.size for ref in self.raw_blocks + self.normalized_blocks)
        index_bytes = sum(
            refs_page.count * entry.size
            for refs, entry in (
                (self.raw_pages, self.raw_entry),
                (self.normalized_pages, self.normalized_entry),
            )
            for refs_page in refs
        )
        manifest_bytes = (self.root / "spool-manifest.json").stat().st_size
        return block_bytes, index_bytes, manifest_bytes


def spool_manifest_digest(root: Path) -> str:
    """Read-only helper for evidence checks; it grants no replay authority."""
    path = root / "spool-manifest.json"
    try:
        data = path.read_bytes()
        loaded = json.loads(data)
    except (OSError, json.JSONDecodeError) as exc:
        raise CaptureIntegrityError(f"derived spool manifest is invalid: {exc}") from exc
    if not isinstance(loaded, dict) or loaded.get("format") != _SPOOL_FORMAT:
        raise CaptureIntegrityError("derived spool manifest has an unsupported format")
    return hashlib.sha256(data).hexdigest()
