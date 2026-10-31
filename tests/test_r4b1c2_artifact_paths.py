from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from tools.market_data.r4b1c2_artifact_paths import (
    ARTIFACT_PATH_CONTRACT_ID,
    ARTIFACT_RELATIVE_PATHS,
    ArtifactPathContractError,
    build_artifact_paths,
    package_output_relative,
    validate_package_artifact_paths,
)


def _package(
    root: Path, package_id: str = "OV1-001-R4B1C2-INSTRUMENTED-RESOURCE-GAP-013"
) -> dict[str, Any]:
    return {"package_id": package_id, **build_artifact_paths(root, package_id)}


def test_canonical_root_is_shared_and_only_run_directory_uses_generation() -> None:
    paths = [
        package_output_relative(f"OV1-001-R4B1C2-INSTRUMENTED-RESOURCE-GAP-{generation}")
        for generation in ("009", "010", "011", "012", "013")
    ]

    assert {path.parts[:3] for path in paths} == {("evidence", "OV1-001", "owner_pilot_runs")}
    assert [path.name for path in paths] == [
        f"R4B1C2-INSTRUMENTED-RESOURCE-GAP-{generation}"
        for generation in ("009", "010", "011", "012", "013")
    ]


def test_logical_artifacts_are_complete_and_deterministic(tmp_path: Path) -> None:
    package = _package(tmp_path)
    first = build_artifact_paths(tmp_path, package["package_id"])
    second = build_artifact_paths(tmp_path, package["package_id"])

    assert first == second
    assert first["artifact_path_contract_id"] == ARTIFACT_PATH_CONTRACT_ID
    assert set(first["artifact_paths"]) == set(ARTIFACT_RELATIVE_PATHS)
    assert len(first["artifact_paths"]) == 18
    assert all(
        Path(path).parent == Path(first["output_directory"])
        for key, path in first["artifact_paths"].items()
        if key != "fresh_spool_root"
    )
    assert Path(first["artifact_paths"]["fresh_spool_root"]).parent == Path(
        first["output_directory"]
    )
    assert validate_package_artifact_paths(package, tmp_path) == first


@pytest.mark.parametrize("separator", ["/", "\\"])
def test_path_separators_and_equivalent_normalized_paths_compare_equal(
    tmp_path: Path, separator: str
) -> None:
    package = _package(tmp_path)
    package["output_directory"] = (
        str(Path(package["output_directory"]) / "child" / "..")
        .replace("/", separator)
        .replace("\\", separator)
    )
    package["artifact_paths"] = {
        key: str(Path(value).parent / "child" / ".." / Path(value).name)
        .replace("/", separator)
        .replace("\\", separator)
        for key, value in package["artifact_paths"].items()
    }

    assert (
        validate_package_artifact_paths(package, tmp_path)["output_directory"]
        == _package(tmp_path)["output_directory"]
    )


def test_wrong_evidence_root_fails_closed_with_typed_evidence(tmp_path: Path) -> None:
    package = _package(tmp_path)
    package["output_directory"] = str(
        tmp_path / "evidence" / "OV1" / "owner_pilot_runs" / Path(package["output_directory"]).name
    )

    with pytest.raises(ArtifactPathContractError) as caught:
        validate_package_artifact_paths(package, tmp_path)

    assert caught.value.failure.as_dict() == {
        "failure_code": "PACKAGE_ARTIFACT_PATH_MISMATCH",
        "package_id": package["package_id"],
        "logical_artifact_name": "output_directory",
        "expected_canonical_path": _package(tmp_path)["output_directory"],
        "actual_pinned_path": package["output_directory"],
    }


def test_wrong_run_directory_fails_closed(tmp_path: Path) -> None:
    package = _package(tmp_path)
    package["output_directory"] = str(
        tmp_path / "evidence" / "OV1-001" / "owner_pilot_runs" / "wrong-run"
    )

    with pytest.raises(ArtifactPathContractError) as caught:
        validate_package_artifact_paths(package, tmp_path)

    assert caught.value.failure.logical_artifact_name == "output_directory"
    assert caught.value.failure.failure_code == "PACKAGE_ARTIFACT_PATH_MISMATCH"


def test_wrong_artifact_filename_fails_with_package_and_logical_name(tmp_path: Path) -> None:
    package = _package(tmp_path)
    package["artifact_paths"]["heartbeat"] = str(
        Path(package["artifact_paths"]["heartbeat"]).with_name("wrong-heartbeat.json")
    )

    with pytest.raises(ArtifactPathContractError) as caught:
        validate_package_artifact_paths(package, tmp_path)

    failure = caught.value.failure.as_dict()
    assert failure["failure_code"] == "PACKAGE_ARTIFACT_PATH_MISMATCH"
    assert failure["package_id"] == package["package_id"]
    assert failure["logical_artifact_name"] == "heartbeat"
    expected_path = failure["expected_canonical_path"]
    actual_path = failure["actual_pinned_path"]
    assert isinstance(expected_path, str) and expected_path.endswith("owner-wrapper-heartbeat.json")
    assert isinstance(actual_path, str) and actual_path.endswith("wrong-heartbeat.json")
    assert package["package_id"] in str(caught.value)


def test_missing_and_unsupported_logical_names_fail_closed(tmp_path: Path) -> None:
    missing = _package(tmp_path)
    del missing["artifact_paths"]["heartbeat_history"]
    with pytest.raises(ArtifactPathContractError) as missing_error:
        validate_package_artifact_paths(missing, tmp_path)
    assert missing_error.value.failure.logical_artifact_name == "heartbeat_history"
    assert missing_error.value.failure.actual_pinned_path is None

    extra = _package(tmp_path)
    extra["artifact_paths"]["unexpected"] = str(Path(extra["output_directory"]) / "x")
    with pytest.raises(ArtifactPathContractError) as extra_error:
        validate_package_artifact_paths(extra, tmp_path)
    assert extra_error.value.failure.failure_code == "PACKAGE_ARTIFACT_LOGICAL_NAME_UNSUPPORTED"
    assert extra_error.value.failure.package_id == extra["package_id"]


def test_invalid_package_identity_is_not_used_to_derive_a_run_root() -> None:
    with pytest.raises(ArtifactPathContractError) as caught:
        package_output_relative("OV1-001-R4B1C2-INSTRUMENTED-RESOURCE-GAP-014-OTHER")
    assert caught.value.failure.failure_code == "PACKAGE_ARTIFACT_PACKAGE_ID_INVALID"


def test_cli_emits_typed_package_specific_path_failure(tmp_path: Path) -> None:
    package = _package(tmp_path)
    package["artifact_paths"]["heartbeat"] = str(
        Path(package["artifact_paths"]["heartbeat"]).with_name("wrong-heartbeat.json")
    )
    package_path = tmp_path / "package.json"
    package_path.write_text(json.dumps(package), encoding="utf-8")
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "tools.market_data.r4b1c2_artifact_paths",
            "--repository-root",
            str(tmp_path),
            "--package-json",
            str(package_path),
        ],
        cwd=Path(__file__).resolve().parents[1],
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )

    assert result.returncode == 2
    payload = json.loads(result.stdout)
    assert payload["result"] == "FAIL"
    assert payload["failure"] == {
        "failure_code": "PACKAGE_ARTIFACT_PATH_MISMATCH",
        "package_id": package["package_id"],
        "logical_artifact_name": "heartbeat",
        "expected_canonical_path": str(
            Path(package["output_directory"]) / "owner-wrapper-heartbeat.json"
        ),
        "actual_pinned_path": package["artifact_paths"]["heartbeat"],
    }
