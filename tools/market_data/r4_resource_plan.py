"""Pinned resource-plan validation and run-budget primitives for OV1-001 R4B2.

This module is qualification-only. A blocked plan is reviewable evidence but
cannot be used to start a preserved-data qualification.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

PLAN_SCHEMA = "ov1.r4b2-resource-plan"
PLAN_VERSION = 1
RSS_HARD_CAP_BYTES = 603_979_776
IO_HARD_CAP_BYTES = 64 * 1024**3
MIN_FREE_RAM_BYTES = 1088 * 1024**2
STARTUP_DISK_RESERVE_BYTES = 5632 * 1024**2
EXPECTED_CONCURRENCY = 1
HEARTBEAT_INTERVAL_SECONDS = 5
EXTERNAL_SAMPLE_INTERVAL_MILLISECONDS = 250
REQUIRED_PHASE_IDS = tuple(f"{number:02d}" for number in range(1, 17))

# Updated only alongside an intentional, reviewed resource-plan version.
PINNED_PLAN_SHA256 = "4b5e239c0d3d489ee548403fe9d06101010e025bb0858a337707a4a617868616"


class ResourcePlanError(ValueError):
    """The resource plan is missing, changed, or invalid."""


class ResourcePlanNotReady(ResourcePlanError):
    """The plan does not support an executable R4B2 run."""


def canonical_plan_bytes(document: dict[str, Any]) -> bytes:
    payload = {key: value for key, value in document.items() if key != "plan_sha256"}
    try:
        encoded = json.dumps(
            payload,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
            allow_nan=False,
        ).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise ResourcePlanError(f"resource plan is not canonical JSON: {exc}") from exc
    return encoded


def calculate_plan_sha256(document: dict[str, Any]) -> str:
    return hashlib.sha256(canonical_plan_bytes(document)).hexdigest()


def _finite_nonnegative(value: Any, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ResourcePlanError(f"{label} must be a finite nonnegative number")
    number = float(value)
    if not math.isfinite(number) or number < 0:
        raise ResourcePlanError(f"{label} must be a finite nonnegative number")
    return number


@dataclass(frozen=True, slots=True)
class QualificationResourcePlan:
    document: dict[str, Any]
    plan_sha256: str
    t_limit_seconds: int | None
    executable: bool


def validate_resource_plan(
    document: dict[str, Any],
    *,
    expected_sha256: str,
    require_executable: bool = False,
) -> QualificationResourcePlan:
    if not isinstance(document, dict):
        raise ResourcePlanError("resource plan root must be an object")
    if document.get("schema") != PLAN_SCHEMA or document.get("version") != PLAN_VERSION:
        raise ResourcePlanError("unsupported resource-plan schema or version")
    observed_sha256 = calculate_plan_sha256(document)
    if document.get("plan_sha256") != observed_sha256:
        raise ResourcePlanError("resource plan content does not match its embedded hash")
    if expected_sha256 != observed_sha256:
        raise ResourcePlanError("resource plan does not match the pinned plan identity")

    guards = document.get("resource_guards")
    if not isinstance(guards, dict):
        raise ResourcePlanError("resource_guards is required")
    fixed_guards = {
        "process_tree_rss_cap_bytes": RSS_HARD_CAP_BYTES,
        "cumulative_logical_io_cap_bytes": IO_HARD_CAP_BYTES,
        "minimum_free_ram_bytes": MIN_FREE_RAM_BYTES,
        "startup_free_disk_reserve_bytes": STARTUP_DISK_RESERVE_BYTES,
        "max_heavy_concurrency": EXPECTED_CONCURRENCY,
    }
    for key, expected in fixed_guards.items():
        if guards.get(key) != expected:
            raise ResourcePlanError(f"resource guard {key} changed from its established value")
    if (
        not isinstance(guards.get("estimated_spool_bytes"), int)
        or guards["estimated_spool_bytes"] <= 0
    ):
        raise ResourcePlanError("estimated spool bytes must be a positive integer")
    if guards.get("raw_artifact_hard_limit_bytes") != 2_560 * 1024**2:
        raise ResourcePlanError("raw artifact hard limit changed from 2.5 GiB")
    if guards.get("normalized_artifact_hard_limit_bytes") != 1536 * 1024**2:
        raise ResourcePlanError("normalized artifact hard limit changed from 1.5 GiB")

    phases = document.get("phase_ledger")
    if not isinstance(phases, list):
        raise ResourcePlanError("phase_ledger must be a list")
    phase_ids: list[str] = []
    for row in phases:
        if not isinstance(row, dict):
            raise ResourcePlanError("each phase ledger entry must be an object")
        phase_id = row.get("phase_id")
        if not isinstance(phase_id, str) or phase_id in phase_ids:
            raise ResourcePlanError("phase IDs must be unique strings")
        phase_ids.append(phase_id)
        for required in (
            "required_operation",
            "timing_classification",
            "evidence_source",
            "uncertainty_derivation",
            "inclusion_relationship",
        ):
            if required not in row:
                raise ResourcePlanError(f"phase {phase_id} is missing {required}")
        if row.get("upper_seconds") is not None:
            _finite_nonnegative(row["upper_seconds"], f"phase {phase_id} upper_seconds")
        if row.get("uncertainty_seconds") is not None:
            _finite_nonnegative(row["uncertainty_seconds"], f"phase {phase_id} uncertainty_seconds")
    if tuple(phase_ids) != REQUIRED_PHASE_IDS:
        raise ResourcePlanError("phase ledger must contain required phases 01 through 16 once")

    timing = document.get("timing_contract")
    if not isinstance(timing, dict):
        raise ResourcePlanError("timing_contract is required")
    probes = timing.get("probes_seconds")
    reporting = timing.get("reporting_seconds")
    t_limit_value = timing.get("t_limit_seconds")
    for field_name, value in (("probes_seconds", probes), ("reporting_seconds", reporting)):
        if value is not None:
            _finite_nonnegative(value, field_name)
    executable = document.get("technical_readiness") is True
    if executable:
        if probes is None or reporting is None:
            raise ResourcePlanError("executable plan needs finite probes and reporting budgets")
        probes_value = _finite_nonnegative(probes, "probes_seconds")
        reporting_value = _finite_nonnegative(reporting, "reporting_seconds")
        upper_values: list[float] = []
        for row in phases:
            if row["upper_seconds"] is None or row["uncertainty_seconds"] is None:
                raise ResourcePlanError("executable plan has a phase without a finite bound")
            upper_values.append(
                _finite_nonnegative(row["upper_seconds"], "phase upper_seconds")
                + _finite_nonnegative(row["uncertainty_seconds"], "phase uncertainty_seconds")
            )
        expected_limit = math.ceil(sum(upper_values) + probes_value + reporting_value)
        if isinstance(t_limit_value, bool) or t_limit_value != expected_limit:
            raise ResourcePlanError("T_limit does not equal the evidence-ledger derivation")
        io_contract = document.get("io_contract")
        rss_contract = document.get("rss_contract")
        repository = document.get("repository")
        package = document.get("owner_run_package")
        if not isinstance(io_contract, dict) or not isinstance(rss_contract, dict):
            raise ResourcePlanError("executable plan requires I/O and RSS contracts")
        io_bound = io_contract.get("projected_total_bytes")
        rss_bound = rss_contract.get("full_cutoff_bound_bytes")
        if (
            isinstance(io_bound, bool)
            or not isinstance(io_bound, int)
            or not 0 <= io_bound < IO_HARD_CAP_BYTES
        ):
            raise ResourcePlanError("executable plan needs a complete I/O bound below 64 GiB")
        if (
            isinstance(rss_bound, bool)
            or not isinstance(rss_bound, int)
            or not 0 <= rss_bound < RSS_HARD_CAP_BYTES
        ):
            raise ResourcePlanError("executable plan needs a full-cutoff RSS bound below 576 MiB")
        if (
            not isinstance(repository, dict)
            or not isinstance(repository.get("expected_executable_head"), str)
            or len(repository["expected_executable_head"]) != 40
        ):
            raise ResourcePlanError("executable plan must pin an exact repository HEAD")
        if not isinstance(package, dict) or not package:
            raise ResourcePlanError("executable plan requires a complete owner run package")
        blockers = document.get("readiness_blockers")
        if blockers:
            raise ResourcePlanError("executable plan cannot retain readiness blockers")
        owner_policy = document.get("owner_policy")
        if (
            not isinstance(owner_policy, dict)
            or owner_policy.get("launch_permitted") is not False
            or owner_policy.get("owner_capture_authorization_present") is not False
            or owner_policy.get("automatic_luna_launch") is not False
        ):
            raise ResourcePlanError("technical readiness cannot imply launch authorization")
    elif t_limit_value is not None:
        raise ResourcePlanError("non-ready plan cannot declare an executable T_limit")
    restart = document.get("restart_contract")
    forbidden_restore = {
        "replay cursor",
        "issuer",
        "authoritative view",
        "verified capability",
        "diagnostic observer authority",
    }
    if (
        not isinstance(restart, dict)
        or restart.get("durable_progress_is_authority") is not False
        or not forbidden_restore.issubset(set(restart.get("forbidden_restore", [])))
    ):
        raise ResourcePlanError("restart policy must refuse private-authority restoration")
    proof = document.get("proof_requirements")
    if (
        not isinstance(proof, dict)
        or proof.get("eight_existing_canonical_prefix_digests_retained") is not True
        or proof.get("formulas_changed") is not False
    ):
        raise ResourcePlanError("existing canonical proof and digest requirements changed")

    if require_executable and not executable:
        blockers = document.get("readiness_blockers", [])
        raise ResourcePlanNotReady(
            "resource plan is non-executable: " + "; ".join(str(item) for item in blockers)
        )
    return QualificationResourcePlan(
        document=document,
        plan_sha256=observed_sha256,
        t_limit_seconds=t_limit_value,
        executable=executable,
    )


def load_resource_plan(
    path: Path,
    *,
    expected_sha256: str = PINNED_PLAN_SHA256,
    require_executable: bool = False,
) -> QualificationResourcePlan:
    if expected_sha256 == "TO_BE_GENERATED" or len(expected_sha256) != 64:
        raise ResourcePlanError("no valid plan identity is pinned in the runner")
    if path.is_symlink() or not path.is_file():
        raise ResourcePlanError("resource plan is missing or linked")
    try:
        raw = path.read_bytes()
        document = json.loads(raw)
    except (OSError, json.JSONDecodeError) as exc:
        raise ResourcePlanError(f"resource plan cannot be read: {exc}") from exc
    return validate_resource_plan(
        document,
        expected_sha256=expected_sha256,
        require_executable=require_executable,
    )


def derive_deadline_ns(plan: QualificationResourcePlan, start_monotonic_ns: int) -> int:
    if not plan.executable or plan.t_limit_seconds is None:
        raise ResourcePlanNotReady("a non-executable resource plan has no run deadline")
    if isinstance(start_monotonic_ns, bool) or not isinstance(start_monotonic_ns, int):
        raise ResourcePlanError("monotonic start must be an integer nanosecond value")
    if start_monotonic_ns < 0:
        raise ResourcePlanError("monotonic start must be nonnegative")
    return start_monotonic_ns + plan.t_limit_seconds * 1_000_000_000


def validate_monotonic_origin(start_monotonic_ns: int, now_monotonic_ns: int) -> None:
    if (
        isinstance(start_monotonic_ns, bool)
        or isinstance(now_monotonic_ns, bool)
        or not isinstance(start_monotonic_ns, int)
        or not isinstance(now_monotonic_ns, int)
        or start_monotonic_ns < 0
        or now_monotonic_ns < start_monotonic_ns
    ):
        raise ResourcePlanError("external and internal monotonic clocks do not share an origin")


def assert_deadline_agreement(
    *,
    plan_sha256: str,
    internal_plan_sha256: str,
    external_plan_sha256: str,
    internal_deadline_ns: int,
    external_deadline_ns: int,
) -> None:
    if (
        not plan_sha256
        or plan_sha256 != internal_plan_sha256
        or plan_sha256 != external_plan_sha256
    ):
        raise ResourcePlanError("internal and external watchdog plan identities differ")
    if internal_deadline_ns != external_deadline_ns:
        raise ResourcePlanError("internal and external watchdog deadlines differ")


class CumulativeIOGuard:
    """One monotonic logical-read counter for the entire qualification attempt."""

    __slots__ = ("limit_bytes", "_total_bytes", "_by_operation")

    def __init__(self, limit_bytes: int = IO_HARD_CAP_BYTES) -> None:
        if isinstance(limit_bytes, bool) or not isinstance(limit_bytes, int) or limit_bytes < 1:
            raise ResourcePlanError("logical-I/O cap must be a positive integer")
        if limit_bytes != IO_HARD_CAP_BYTES:
            raise ResourcePlanError("logical-I/O cap must remain the established 64-GiB value")
        self.limit_bytes = limit_bytes
        self._total_bytes = 0
        self._by_operation: dict[str, int] = {}

    @property
    def total_bytes(self) -> int:
        return self._total_bytes

    def record(self, operation: str, byte_count: int) -> int:
        if not operation:
            raise ResourcePlanError("logical-I/O operation name is required")
        if isinstance(byte_count, bool) or not isinstance(byte_count, int) or byte_count < 0:
            raise ResourcePlanError("logical-I/O contribution must be a nonnegative integer")
        new_total = self._total_bytes + byte_count
        if new_total > self.limit_bytes:
            raise ResourcePlanError("cumulative logical-I/O guard exceeded")
        self._total_bytes = new_total
        self._by_operation[operation] = self._by_operation.get(operation, 0) + byte_count
        return new_total

    def snapshot(self) -> dict[str, Any]:
        return {
            "limit_bytes": self.limit_bytes,
            "cumulative_bytes": self._total_bytes,
            "by_operation_bytes": dict(sorted(self._by_operation.items())),
        }


@dataclass(frozen=True, slots=True)
class Heartbeat:
    started_monotonic_ns: int
    last_written_monotonic_ns: int
    interval_seconds: int = HEARTBEAT_INTERVAL_SECONDS

    def due(self, now_monotonic_ns: int) -> bool:
        if now_monotonic_ns < self.started_monotonic_ns:
            raise ResourcePlanError("heartbeat clock moved before the run start")
        return now_monotonic_ns - self.last_written_monotonic_ns >= (
            self.interval_seconds * 1_000_000_000
        )


def _cli() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--validate", type=Path, required=True)
    parser.add_argument("--require-executable", action="store_true")
    args = parser.parse_args()
    try:
        plan = load_resource_plan(
            args.validate, expected_sha256=PINNED_PLAN_SHA256, require_executable=False
        )
        if args.require_executable and not plan.executable:
            raise ResourcePlanNotReady(
                "resource plan is non-executable: "
                + "; ".join(str(item) for item in plan.document.get("readiness_blockers", []))
            )
        print(
            json.dumps(
                {
                    "plan_sha256": plan.plan_sha256,
                    "t_limit_seconds": plan.t_limit_seconds,
                    "executable": plan.executable,
                },
                sort_keys=True,
                separators=(",", ":"),
            )
        )
        return 0
    except ResourcePlanError as exc:
        print(f"RESOURCE_PLAN_REJECTED: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(_cli())
