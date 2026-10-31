from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from tools.market_data import prepare_r4b1c2_package009 as preparation
from tools.market_data import profile_r4b1c2_resource_gap as package008_profile
from tools.market_data import profile_r4b1c2_resource_gap009 as profile


@pytest.fixture(autouse=True)
def use_hash_pinned_source_path(monkeypatch: pytest.MonkeyPatch) -> None:
    package_bytes = preparation.PACKAGE008_PACKAGE.read_bytes()
    assert hashlib.sha256(package_bytes).hexdigest() == preparation.PACKAGE008_SHA256
    package = json.loads(package_bytes)
    assert package["package_id"] == package008_profile.PACKAGE_ID
    source = Path(package["source_path"])
    assert source.is_absolute()
    assert source.resolve(strict=True) == source
    monkeypatch.setattr(profile, "SOURCE", source)


def test_package009_source_metadata_matches_repaired_source_contract() -> None:
    metadata = profile.validate_source_metadata()

    assert metadata == {
        "result": "PASS_METADATA_ONLY",
        "selected_file_count": 51,
        "selected_bytes": 2_489_906_215,
        "duplicate_selected_paths": 0,
        "capture_manifest_occurrences": 1,
        "selected_file_names_sha256": profile.SOURCE_SELECTED_NAMES_SHA256,
        "raw_bytes": 1_138_396_986,
        "normalized_bytes": 1_349_330_750,
        "payload_bytes_read": 0,
    }


def test_package009_metadata_rejects_a_conflicting_package_selection_contract() -> None:
    package = {
        "source_bytes": profile.SOURCE_BYTES,
        "source_selected_file_count": profile.SOURCE_SELECTED_FILE_COUNT,
        "source_selected_file_names_sha256": profile.SOURCE_SELECTED_NAMES_SHA256,
        "source_selected_file_contract": profile.SOURCE_SELECTION_CONTRACT,
        "source_selected_duplicate_path_count": 1,
    }

    with pytest.raises(profile.ResourceGapError, match="source-selection contract"):
        profile.validate_source_metadata(package)
