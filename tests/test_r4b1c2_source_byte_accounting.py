from __future__ import annotations

import hashlib
import json
from collections import Counter
from collections.abc import Callable, Mapping
from pathlib import Path

import pytest

from ov1.market.storage import CaptureIntegrityError
from tools.market_data import prepare_r4b1c2_package009 as preparation
from tools.market_data import profile_r4b1c2_resource_gap as resource_gap
from tools.market_data import qualify_r4_replay as qualification

RAW_BYTES = 1_138_396_986
NORMALIZED_BYTES = 1_349_330_750
CAPTURE_MANIFEST_BYTES = 14_046
SUPPORT_BYTES = 2_178_479
RAW_NAMES = tuple(f"raw-chunk-{index:02}.jsonl" for index in range(46))
FIXED_NAMES = (
    "capture-manifest.json",
    "session-manifest.json",
    "normalized.jsonl",
    "pilot-finalization.json",
    "resource-observation.jsonl",
)


def _metadata_fixture() -> tuple[list[str], dict[str, int]]:
    selected_names = [*RAW_NAMES, *FIXED_NAMES]
    sizes = {name: RAW_BYTES // len(RAW_NAMES) for name in RAW_NAMES}
    for name in RAW_NAMES[: RAW_BYTES % len(RAW_NAMES)]:
        sizes[name] += 1
    sizes.update(
        {
            "capture-manifest.json": CAPTURE_MANIFEST_BYTES,
            "normalized.jsonl": NORMALIZED_BYTES,
        }
    )
    remaining_support_bytes = SUPPORT_BYTES - CAPTURE_MANIFEST_BYTES
    support_names = (
        "session-manifest.json",
        "pilot-finalization.json",
        "resource-observation.jsonl",
    )
    for index, name in enumerate(support_names):
        sizes[name] = remaining_support_bytes // len(support_names) + (
            1 if index < remaining_support_bytes % len(support_names) else 0
        )
    return selected_names, sizes


def test_canonical_51_file_fixture_counts_capture_manifest_once() -> None:
    selected_names, sizes = _metadata_fixture()
    total = qualification._source_tree_total_bytes(selected_names, sizes)
    old_total = sum(sizes.values()) + sizes["capture-manifest.json"]

    assert len(selected_names) == 51
    assert all(count == 1 for count in Counter(selected_names).values())
    assert sizes["capture-manifest.json"] == CAPTURE_MANIFEST_BYTES
    assert sum(sizes[name] for name in RAW_NAMES) == RAW_BYTES
    assert sizes["normalized.jsonl"] == NORMALIZED_BYTES
    assert sum(sizes.values()) == resource_gap.SOURCE_BYTES == 2_489_906_215
    assert total == 2_489_906_215
    assert old_total == 2_489_920_261
    assert old_total - total == CAPTURE_MANIFEST_BYTES == 14_046


def test_source_tree_accounting_rejects_duplicate_missing_and_unexpected_paths() -> None:
    selected_names, sizes = _metadata_fixture()
    incomplete_sizes = {
        name: size for name, size in sizes.items() if name != "capture-manifest.json"
    }

    with pytest.raises(CaptureIntegrityError, match="duplicates"):
        qualification._source_tree_total_bytes([*selected_names, "capture-manifest.json"], sizes)
    with pytest.raises(CaptureIntegrityError, match="missing or unexpected"):
        qualification._source_tree_total_bytes(selected_names, incomplete_sizes)
    with pytest.raises(CaptureIntegrityError, match="missing or unexpected"):
        qualification._source_tree_total_bytes(selected_names, {**sizes, "unselected.json": 1})


def test_qualification_total_and_package008_pre_hash_share_one_fixture(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    selected_names, sizes = _metadata_fixture()
    source = (tmp_path / "source").resolve()
    source.mkdir()
    capture_manifest = {
        "raw_artifacts": [
            {"file_name": name, "sha256": hashlib.sha256(name.encode()).hexdigest()}
            for name in RAW_NAMES
        ]
    }
    (source / "capture-manifest.json").write_text(json.dumps(capture_manifest), encoding="utf-8")

    repository = tmp_path / "repository"
    capture_receipt_path = repository / (
        "evidence/OV1-001/OV1-001_FOUR_HOUR_CAPTURE_EVIDENCE_RECEIPT.json"
    )
    r2_receipt_path = repository / "evidence/OV1-001/OV1-001_R2_EVIDENCE_RECEIPT.json"
    capture_receipt_path.parent.mkdir(parents=True)
    capture_receipt_path.write_text(
        json.dumps(
            {
                "artifact_hashes": {
                    "capture_manifest_file": "c" * 64,
                    "session_manifest_file": "s" * 64,
                    "normalized_artifact": "n" * 64,
                    "pilot_finalization_file": "p" * 64,
                    "resource_observation_file": "o" * 64,
                }
            }
        ),
        encoding="utf-8",
    )
    r2_receipt_path.write_text(
        json.dumps(
            {
                "preserved_source": {
                    "raw_chunk_count": len(RAW_NAMES),
                    "raw_bytes": RAW_BYTES,
                    "normalized_bytes": NORMALIZED_BYTES,
                }
            }
        ),
        encoding="utf-8",
    )

    def metadata_only_tree(
        root: Path,
        expected_hashes: Mapping[str, str],
        progress_callback: Callable[[str, int], None] | None = None,
    ) -> tuple[dict[str, str], dict[str, int]]:
        assert root == source
        assert set(expected_hashes) == set(selected_names)
        return dict(expected_hashes), sizes.copy()

    monkeypatch.setattr(qualification, "ROOT", repository)
    monkeypatch.setattr(qualification, "_verify_file_tree", metadata_only_tree)
    hashes, returned_sizes, source_hash_read_bytes, raw_bytes, normalized_bytes = (
        qualification._source_hashes(source)
    )

    assert set(hashes) == set(returned_sizes) == set(selected_names)
    assert source_hash_read_bytes == qualification._source_tree_total_bytes(selected_names, sizes)
    assert (source_hash_read_bytes, raw_bytes, normalized_bytes) == (
        resource_gap.SOURCE_BYTES,
        RAW_BYTES,
        NORMALIZED_BYTES,
    )
    resource_gap._validate_source_pre_hash_byte_totals(
        source_hash_read_bytes, raw_bytes, normalized_bytes
    )
    with pytest.raises(resource_gap.ResourceGapError, match="source size differs"):
        resource_gap._validate_source_pre_hash_byte_totals(
            source_hash_read_bytes + CAPTURE_MANIFEST_BYTES, raw_bytes, normalized_bytes
        )


def test_file_tree_still_fails_closed_on_missing_or_corrupt_source_files(
    tmp_path: Path,
) -> None:
    root = (tmp_path / "source-integrity-fixture").resolve()
    root.mkdir()
    capture_bytes = b"capture manifest fixture\n"
    normalized_bytes = b"normalized fixture\n"
    (root / "capture-manifest.json").write_bytes(capture_bytes)
    expected = {
        "capture-manifest.json": hashlib.sha256(capture_bytes).hexdigest(),
        "normalized.jsonl": hashlib.sha256(normalized_bytes).hexdigest(),
    }

    with pytest.raises(CaptureIntegrityError, match="unsafe or unexpected"):
        qualification._verify_file_tree(root, expected)

    (root / "normalized.jsonl").write_bytes(b"corrupt fixture\n")
    with pytest.raises(CaptureIntegrityError, match="hash mismatch"):
        qualification._verify_file_tree(root, expected)


def test_package008_terminal_evidence_remains_consumed_and_nonreusable() -> None:
    repository = Path(__file__).resolve().parents[1]
    terminal_path = repository / (
        "evidence/OV1-001/OV1-001_R4B1C2_PACKAGE008_TERMINAL_ADJUDICATION_RECEIPT.json"
    )
    terminal = json.loads(terminal_path.read_text(encoding="utf-8"))
    package_path = repository / (
        "evidence/OV1-001/R4B1C2_INSTRUMENTED_RESOURCE_GAP_008_PREP/owner-run-package.json"
    )
    package = json.loads(package_path.read_text(encoding="utf-8"))
    package_root = Path(package["repository_root"])
    assert package_root.is_absolute()
    assert package_root.resolve(strict=True) == package_root
    assert hashlib.sha256(package_path.read_bytes()).hexdigest() == preparation.PACKAGE008_SHA256
    assert package["package_path"] == str(
        package_root
        / "evidence/OV1-001/R4B1C2_INSTRUMENTED_RESOURCE_GAP_008_PREP/owner-run-package.json"
    )
    assert (
        hashlib.sha256(terminal_path.read_bytes()).hexdigest()
        == preparation.PACKAGE008_ADJUDICATION_RECEIPT_SHA256
    )

    assert terminal["package_id"] == resource_gap.PACKAGE_ID
    assert terminal["package_sha256"] == hashlib.sha256(package_path.read_bytes()).hexdigest()
    assert terminal["authorization_consumed"] is True
    assert terminal["retry_permitted"] is False
    assert terminal["measurement_complete"] is False
    assert terminal["r4b2_ready"] is False
    assert package["automatic_retry"] is False
    assert package["automatic_second_attempt"] is False
    assert package["automatic_r4b2_launch"] is False

    local_artifacts = [
        item for item in terminal["material_artifacts"] if item["path"].startswith("evidence/")
    ]
    assert local_artifacts
    for artifact in local_artifacts:
        path = package_root / artifact["path"]
        assert path.stat().st_size == artifact["bytes"]
        assert hashlib.sha256(path.read_bytes()).hexdigest() == artifact["sha256"]
