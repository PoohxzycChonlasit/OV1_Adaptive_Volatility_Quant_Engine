from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest

from tools.market_data import profile_r4b1c2_resource_gap009 as profile
from tools.market_data import qualify_r4b1c2_package014 as qualification


def _cpu_result_with_actual_writer_environment() -> dict[str, Any]:
    return {
        "result": "PASS",
        "attempt_id": "writer-attempt-001",
        "descendant_readiness_state": "DESCENDANT_READY",
        "expected_writer_role": "READINESS_WRITER",
        "writer_pid_source": "PID_FILE",
        "expected_writer_pid": 202,
        "descendant_pid": 202,
        "descendant_environment_pid": 202,
        "configured_thread_policy": dict(profile.LOW_RESOURCE_V1_THREAD_ENVIRONMENT),
        "actual_writer_environment": dict(profile.LOW_RESOURCE_V1_THREAD_ENVIRONMENT),
        "actual_writer_environment_binding": {
            "evidence_source": "IDENTIFIED_READINESS_WRITER_ARTIFACT",
            "attempt_id": "writer-attempt-001",
            "writer_pid": 202,
            "writer_role": "READINESS_WRITER",
            "writer_pid_source": "PID_FILE",
        },
    }


def test_low_resource_v1_derives_a_hard_cap_of_at_most_one_logical_core() -> None:
    twelve_core_host = profile.low_resource_v1_profile(12)
    assert twelve_core_host["cpu_budget_mode"] == "ONE_LOGICAL_CORE_EQUIVALENT"
    assert twelve_core_host["logical_processor_count"] == 12
    assert twelve_core_host["configured_cpu_rate"] == 833
    assert twelve_core_host["configured_cpu_rate_unit"] == "1/10000-of-host-capacity"
    assert twelve_core_host["configured_cpu_rate"] * 12 <= 10000
    assert twelve_core_host["cpu_budget_cores"] == 1.0
    assert twelve_core_host["heavy_concurrency"] == 1
    assert twelve_core_host["worker_concurrency"] == {"processes": 1, "threads": 1}
    assert twelve_core_host["native_thread_limit"] == 1
    assert twelve_core_host["process_priority"] == "BELOW_NORMAL"
    assert twelve_core_host["memory_hard_limit_bytes"] == 603_979_776
    assert twelve_core_host["heartbeat_interval_seconds"] == 5.0
    assert twelve_core_host["watchdog_seconds"] == 3_459
    assert twelve_core_host["native_thread_environment"] == {
        "OMP_NUM_THREADS": "1",
        "OPENBLAS_NUM_THREADS": "1",
        "MKL_NUM_THREADS": "1",
        "NUMEXPR_NUM_THREADS": "1",
        "BLIS_NUM_THREADS": "1",
    }


@pytest.mark.parametrize("processor_count", [1, 2, 8, 64, 10_000])
def test_low_resource_v1_cpu_rate_never_exceeds_one_core(
    processor_count: int,
) -> None:
    resource_profile = profile.low_resource_v1_profile(processor_count)
    assert resource_profile["configured_cpu_rate"] * processor_count <= 10_000


@pytest.mark.parametrize("processor_count", [0, -1, 10_001, True, 1.0])
def test_low_resource_v1_rejects_unrepresentable_or_non_integer_host_counts(
    processor_count: object,
) -> None:
    with pytest.raises(profile.ResourceGapError):
        profile.low_resource_v1_profile(processor_count)  # type: ignore[arg-type]


def test_package014_provenance_preserves_base_and_binds_launch_commit_and_scripts() -> None:
    launch_head = "a" * 40
    hashes = {path: "b" * 64 for path in profile.PACKAGE014_QUALIFICATION_IMPLEMENTATION_PATHS}
    hashes["tests/test_r4b1c2_low_resource_v1.ps1"] = "c" * 64
    hashes["tools/market_data/qualify_r4b1c2_package014.py"] = "d" * 64
    cpu_marker = {
        "starting_head": profile.PACKAGE014_LEGACY_STARTING_HEAD,
        "launch_head": launch_head,
        "attempt_id": "cpu-attempt-001",
        "qualification_script_sha256": hashes["tests/test_r4b1c2_low_resource_v1.ps1"],
    }
    replay_marker = {
        "starting_head": profile.PACKAGE014_LEGACY_STARTING_HEAD,
        "launch_head": launch_head,
        "attempt_id": "replay-attempt-001",
        "qualification_script_sha256": hashes["tools/market_data/qualify_r4b1c2_package014.py"],
    }
    receipt = {
        "starting_head": profile.PACKAGE014_LEGACY_STARTING_HEAD,
        "launch_head": launch_head,
        "cpu_control_synthetic": {
            "result": {"launch_head": launch_head, "attempt_id": "cpu-attempt-001"}
        },
        "small_replay_smoke": {
            "result": {"launch_head": launch_head, "attempt_id": "replay-attempt-001"}
        },
    }
    assert profile.package014_launch_provenance_valid(
        receipt, cpu_marker, replay_marker, hashes, code_commit=launch_head
    )
    assert not profile.package014_launch_provenance_valid(
        receipt, cpu_marker, replay_marker, hashes, code_commit="e" * 40
    )
    replay_marker["launch_head"] = "e" * 40
    assert not profile.package014_launch_provenance_valid(
        receipt, cpu_marker, replay_marker, hashes, code_commit=launch_head
    )
    replay_marker["launch_head"] = launch_head
    replay_marker["qualification_script_sha256"] = "f" * 64
    assert not profile.package014_launch_provenance_valid(
        receipt, cpu_marker, replay_marker, hashes, code_commit=launch_head
    )
    replay_marker["qualification_script_sha256"] = hashes[
        "tools/market_data/qualify_r4b1c2_package014.py"
    ]
    receipt["small_replay_smoke"]["result"]["attempt_id"] = "different-attempt"
    assert not profile.package014_launch_provenance_valid(
        receipt, cpu_marker, replay_marker, hashes, code_commit=launch_head
    )


def test_package014_accepts_closed_job_accounting_with_additional_members() -> None:
    for total in (2, 3, 12):
        assert qualification._cpu_job_process_accounting_closed(
            {"job_total_processes": total, "retained_process_count": total}
        )


def test_package014_rejects_incomplete_or_unretained_job_accounting() -> None:
    invalid_cpu_results: tuple[dict[str, Any], ...] = (
        {"job_total_processes": 1, "retained_process_count": 1},
        {"job_total_processes": 3, "retained_process_count": 2},
        {"job_total_processes": True, "retained_process_count": 1},
        {"job_total_processes": 2, "retained_process_count": False},
        {"job_total_processes": "3", "retained_process_count": 3},
    )
    for cpu in invalid_cpu_results:
        assert not qualification._cpu_job_process_accounting_closed(cpu)


def test_cpu_pass_requires_actual_writer_environment_separate_from_configured_policy() -> None:
    cpu = _cpu_result_with_actual_writer_environment()

    assert profile.low_resource_v1_actual_writer_environment_valid(cpu)
    assert cpu["configured_thread_policy"] == cpu["actual_writer_environment"]
    assert cpu["configured_thread_policy"] is not cpu["actual_writer_environment"]
    assert set(cpu["actual_writer_environment"]) == set(profile.LOW_RESOURCE_V1_THREAD_ENVIRONMENT)


def test_configured_policy_alone_cannot_substitute_for_actual_writer_readback() -> None:
    cpu = _cpu_result_with_actual_writer_environment()
    del cpu["actual_writer_environment"]
    del cpu["actual_writer_environment_binding"]
    cpu["native_thread_environment"] = dict(profile.LOW_RESOURCE_V1_THREAD_ENVIRONMENT)

    assert not profile.low_resource_v1_actual_writer_environment_valid(cpu)


@pytest.mark.parametrize(
    "mutation",
    [
        lambda cpu: cpu["actual_writer_environment"].pop("BLIS_NUM_THREADS"),
        lambda cpu: cpu["actual_writer_environment"].__setitem__("MKL_NUM_THREADS", "2"),
        lambda cpu: cpu["actual_writer_environment"].__setitem__("OMP_NUM_THREADS", 1),
        lambda cpu: cpu["actual_writer_environment"].__setitem__("PATH", "unrelated-value"),
    ],
    ids=("missing-variable", "wrong-value", "non-string-value", "unexpected-variable"),
)
def test_cpu_actual_writer_environment_rejects_incomplete_or_unbounded_values(
    mutation: Any,
) -> None:
    cpu = _cpu_result_with_actual_writer_environment()
    mutation(cpu)

    assert not profile.low_resource_v1_actual_writer_environment_valid(cpu)


@pytest.mark.parametrize(
    ("binding_field", "replacement"),
    [
        ("evidence_source", "CONFIGURED_POLICY"),
        ("attempt_id", "different-attempt"),
        ("writer_pid", 203),
        ("writer_role", "SUPERVISOR_ROOT"),
        ("writer_pid_source", "UNKNOWN"),
    ],
)
def test_cpu_actual_writer_environment_rejects_untrusted_writer_binding(
    binding_field: str, replacement: Any
) -> None:
    cpu = _cpu_result_with_actual_writer_environment()
    cpu["actual_writer_environment_binding"][binding_field] = replacement

    assert not profile.low_resource_v1_actual_writer_environment_valid(cpu)


def test_cpu_actual_writer_environment_rejects_result_identity_mismatch() -> None:
    cpu = _cpu_result_with_actual_writer_environment()
    cpu["descendant_environment_pid"] = 203

    assert not profile.low_resource_v1_actual_writer_environment_valid(cpu)


def test_historical_failure_without_actual_environment_remains_a_failure() -> None:
    historical = {
        "result": "FAIL",
        "check": "CPU_CONTROL_SYNTHETIC",
        "failure_code": "READINESS_TIMEOUT",
        "native_thread_environment": dict(profile.LOW_RESOURCE_V1_THREAD_ENVIRONMENT),
    }
    decoded = json.loads(json.dumps(historical))

    assert decoded["result"] == "FAIL"
    assert not profile.low_resource_v1_actual_writer_environment_valid(decoded)


def test_package014_qualification_hash_paths_match_the_powershell_harness() -> None:
    harness = (
        Path(__file__).with_name("test_r4b1c2_low_resource_v1.ps1").read_text(encoding="utf-8-sig")
    )
    block = re.search(r"(?ms)^\$implementationPaths = @\(\s*(.*?)^\)", harness)
    assert block is not None
    harness_paths = set(re.findall(r"^\s*'([^']+)'[,]?\s*$", block.group(1), re.MULTILINE))
    assert harness_paths == profile.PACKAGE014_QUALIFICATION_IMPLEMENTATION_PATHS


def test_package014_launch_head_mismatch_fails_before_marker_creation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    prelaunch_head = "a" * 40
    changed_head = "b" * 40
    marker = tmp_path / "must-not-be-created.json"
    monkeypatch.setattr(qualification, "_external_qualification_path", lambda path: path)
    monkeypatch.setattr(qualification, "_current_git_head", lambda: changed_head)

    assert qualification._confirm_launch_head(prelaunch_head, prelaunch_head) == prelaunch_head
    with pytest.raises(qualification.QualificationError, match="HEAD changed"):
        qualification._write_consumption_marker(
            marker,
            check_id="SMALL_REPLAY_FUNCTIONAL_SMOKE",
            prelaunch_head=prelaunch_head,
        )
    assert not marker.exists()
