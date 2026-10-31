"""Canonical artifact-path contract for R4B1C2 owner-run packages."""

from __future__ import annotations

import argparse
import json
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

ARTIFACT_PATH_CONTRACT_ID = "ov1.r4b1c2.owner-run-artifact-paths.v1"
PACKAGE_ID_PATTERN = re.compile(r"OV1-001-R4B1C2-INSTRUMENTED-RESOURCE-GAP-(\d{3})\Z")
PROJECT_EVIDENCE_ROOT_RELATIVE = Path("evidence/OV1-001")
OWNER_PILOT_RUNS_RELATIVE = PROJECT_EVIDENCE_ROOT_RELATIVE / "owner_pilot_runs"

# This is the complete package artifact map used by Packages 009+.
ARTIFACT_RELATIVE_PATHS: dict[str, str] = {
    "cancel_marker": "owner-cancel.requested",
    "child_io_ledger": "resource-gap-io-ledger.json",
    "child_report": "resource-gap-measurement-report.json",
    "complete_io_ledger": "resource-gap-wrapper-io-ledger.json",
    "fresh_spool_root": ".ov1-replay-spools",
    "heartbeat": "owner-wrapper-heartbeat.json",
    "heartbeat_history": "owner-wrapper-heartbeat-history.jsonl",
    "one_use_marker": "one-use-consumption.json",
    "os_peak_memory": "resource-gap-os-peak-process-tree.json",
    "output_manifest": "resource-gap-output-manifest.json",
    "phase_timing": "resource-gap-phase-timing.json",
    "progress": "resource-gap-progress.json",
    "resource_samples": "process-tree-resource-samples.jsonl",
    "stderr": "measurement.stderr.log",
    "stdout": "measurement.stdout.log",
    "terminal_receipt": "owner-resource-terminal-receipt.json",
    "wrapper_failure": "resource-gap-wrapper-failure.json",
    "wrapper_phase_timing": "resource-gap-wrapper-phase-timing.json",
}


@dataclass(frozen=True)
class ArtifactPathFailure:
    failure_code: str
    package_id: str
    logical_artifact_name: str
    expected_canonical_path: str
    actual_pinned_path: str | None

    def as_dict(self) -> dict[str, str | None]:
        return {
            "failure_code": self.failure_code,
            "package_id": self.package_id,
            "logical_artifact_name": self.logical_artifact_name,
            "expected_canonical_path": self.expected_canonical_path,
            "actual_pinned_path": self.actual_pinned_path,
        }


class ArtifactPathContractError(ValueError):
    """Typed fail-closed artifact path validation failure."""

    def __init__(self, failure: ArtifactPathFailure) -> None:
        self.failure = failure
        super().__init__(
            f"{failure.failure_code}: package_id={failure.package_id}; "
            f"artifact={failure.logical_artifact_name}; "
            f"expected={failure.expected_canonical_path}; "
            f"actual={failure.actual_pinned_path}"
        )


def package_output_relative(package_id: str) -> Path:
    """Derive a package run directory beneath the single OV1-001 evidence root."""
    match = PACKAGE_ID_PATTERN.fullmatch(package_id)
    if match is None:
        raise ArtifactPathContractError(
            ArtifactPathFailure(
                failure_code="PACKAGE_ARTIFACT_PACKAGE_ID_INVALID",
                package_id=str(package_id),
                logical_artifact_name="package_id",
                expected_canonical_path="OV1-001-R4B1C2-INSTRUMENTED-RESOURCE-GAP-<three-digit-generation>",
                actual_pinned_path=str(package_id),
            )
        )
    generation = match.group(1)
    run_name = f"R4B1C2-INSTRUMENTED-RESOURCE-GAP-{generation}"
    return OWNER_PILOT_RUNS_RELATIVE / run_name


def _canonical_path(value: str | os.PathLike[str]) -> str:
    path = Path(value)
    if not path.is_absolute():
        raise ValueError("path is not absolute")
    return os.path.normcase(os.path.normpath(str(path.resolve(strict=False))))


def build_artifact_paths(
    repository_root: str | os.PathLike[str], package_id: str
) -> dict[str, Any]:
    """Build the canonical run root and every logical artifact path."""
    root = Path(repository_root).resolve(strict=True)
    output_directory = (root / package_output_relative(package_id)).resolve(strict=False)
    artifact_paths = {
        logical_name: str((output_directory / relative_path).resolve(strict=False))
        for logical_name, relative_path in ARTIFACT_RELATIVE_PATHS.items()
    }
    return {
        "artifact_path_contract_id": ARTIFACT_PATH_CONTRACT_ID,
        "output_directory": str(output_directory),
        "artifact_paths": artifact_paths,
    }


def validate_package_artifact_paths(
    package: Mapping[str, Any], repository_root: str | os.PathLike[str]
) -> dict[str, Any]:
    """Validate package paths against the canonical root and full logical map."""
    package_id_value = package.get("package_id")
    package_id = package_id_value if isinstance(package_id_value, str) else "<missing>"
    expected = build_artifact_paths(repository_root, package_id)

    actual_output = package.get("output_directory")
    try:
        output_matches = isinstance(actual_output, str) and (
            _canonical_path(actual_output) == _canonical_path(expected["output_directory"])
        )
    except (OSError, RuntimeError, ValueError):
        output_matches = False
    if not output_matches:
        raise ArtifactPathContractError(
            ArtifactPathFailure(
                failure_code="PACKAGE_ARTIFACT_PATH_MISMATCH",
                package_id=package_id,
                logical_artifact_name="output_directory",
                expected_canonical_path=expected["output_directory"],
                actual_pinned_path=actual_output if isinstance(actual_output, str) else None,
            )
        )

    actual_paths = package.get("artifact_paths")
    if not isinstance(actual_paths, Mapping):
        raise ArtifactPathContractError(
            ArtifactPathFailure(
                failure_code="PACKAGE_ARTIFACT_PATH_MAP_INVALID",
                package_id=package_id,
                logical_artifact_name="artifact_paths",
                expected_canonical_path="object containing all canonical logical artifact names",
                actual_pinned_path=None,
            )
        )

    expected_paths = expected["artifact_paths"]
    extra_names = sorted(str(name) for name in actual_paths if name not in expected_paths)
    if extra_names:
        logical_name = extra_names[0]
        value = actual_paths.get(logical_name)
        raise ArtifactPathContractError(
            ArtifactPathFailure(
                failure_code="PACKAGE_ARTIFACT_LOGICAL_NAME_UNSUPPORTED",
                package_id=package_id,
                logical_artifact_name=logical_name,
                expected_canonical_path="<no canonical path for this logical artifact name>",
                actual_pinned_path=value if isinstance(value, str) else None,
            )
        )

    for logical_name, expected_path in expected_paths.items():
        actual_path = actual_paths.get(logical_name)
        try:
            matches = isinstance(actual_path, str) and (
                _canonical_path(actual_path) == _canonical_path(expected_path)
            )
        except (OSError, RuntimeError, ValueError):
            matches = False
        if not matches:
            raise ArtifactPathContractError(
                ArtifactPathFailure(
                    failure_code="PACKAGE_ARTIFACT_PATH_MISMATCH",
                    package_id=package_id,
                    logical_artifact_name=logical_name,
                    expected_canonical_path=expected_path,
                    actual_pinned_path=actual_path if isinstance(actual_path, str) else None,
                )
            )
    return expected


def _main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repository-root", type=Path, required=True)
    parser.add_argument("--package-json", type=Path, required=True)
    args = parser.parse_args()
    try:
        package = json.loads(args.package_json.read_text(encoding="utf-8"))
        if not isinstance(package, dict):
            raise TypeError("package JSON must be an object")
        result = validate_package_artifact_paths(package, args.repository_root)
    except ArtifactPathContractError as exc:
        print(json.dumps({"result": "FAIL", "failure": exc.failure.as_dict()}, sort_keys=True))
        return 2
    except (OSError, TypeError, ValueError, json.JSONDecodeError) as exc:
        failure = ArtifactPathFailure(
            failure_code="PACKAGE_ARTIFACT_PACKAGE_INVALID",
            package_id="<unavailable>",
            logical_artifact_name="package_json",
            expected_canonical_path="readable package JSON object with canonical paths",
            actual_pinned_path=str(args.package_json),
        )
        print(
            json.dumps(
                {"result": "FAIL", "failure": failure.as_dict(), "detail": str(exc)},
                sort_keys=True,
            )
        )
        return 2
    print(json.dumps({"result": "PASS", **result}, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(_main())
