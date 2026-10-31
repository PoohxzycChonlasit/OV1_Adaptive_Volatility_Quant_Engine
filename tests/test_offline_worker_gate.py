from __future__ import annotations

import hashlib
import json
import os
import subprocess
from pathlib import Path
from typing import Any

import pytest

from tools.ai_harness import offline_worker_gate
from tools.ai_harness.mission_workflow import RESUME_PRECONDITIONS, mission_repository_identity
from tools.ai_harness.offline_worker_gate import evaluate_candidate

REPO_ROOT = Path(__file__).resolve().parents[1]


def _git(root: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", "-C", str(root), *args],
        check=True,
        capture_output=True,
        text=True,
        timeout=10,
    )
    return result.stdout.strip()


def _initialize_repo(root: Path) -> None:
    root.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q", str(root)], check=True, timeout=10)
    _git(root, "config", "user.name", "Offline Gate Fixture")
    _git(root, "config", "user.email", "offline-gate@example.invalid")
    (root / "README.md").write_text("fixture baseline\n", encoding="utf-8")
    _git(root, "add", "README.md")
    _git(root, "commit", "-q", "-m", "fixture baseline")


def _make_contract(
    root: Path,
    *,
    task_id: str = "OV1_OFFLINE_GATE_FIXTURE",
    mission_id: str = "OV1_OFFLINE_GATE_FIXTURE_001",
    status: str = "AUTHORIZED",
    operation: str = "inspect_repository",
    wall_seconds: int = 900,
    repair_attempts: int = 1,
    bad_provenance: bool = False,
) -> Path:
    approval = b"synthetic approval fixture; not a real owner approval\n"
    approval_path = root / "approvals" / "approval.txt"
    approval_path.parent.mkdir(parents=True, exist_ok=True)
    approval_path.write_bytes(approval)
    approval_sha = hashlib.sha256(approval).hexdigest()
    if bad_provenance:
        approval_sha = "0" * 64

    steps: list[dict[str, Any]] = [
        {
            "step_id": "inspect",
            "order": 1,
            "depends_on": [],
            "operations": [operation],
            "owner_approval_required": False,
            "kind": "ACTION",
            "expected_evidence": ["evidence/fixture/inspect.json"],
            "exit_predicates": ["inspect_ok"],
        },
        {
            "step_id": "verify",
            "order": 2,
            "depends_on": ["inspect"],
            "operations": ["run_offline_tests"],
            "owner_approval_required": False,
            "kind": "VERIFICATION",
            "expected_evidence": ["evidence/fixture/verify.json"],
            "exit_predicates": ["verify_ok"],
        },
        {
            "step_id": "cleanup",
            "order": 3,
            "depends_on": ["verify"],
            "operations": ["write_task_evidence"],
            "owner_approval_required": False,
            "kind": "CLEANUP",
            "expected_evidence": ["evidence/fixture/cleanup.json"],
            "exit_predicates": ["cleanup_ok"],
        },
    ]
    operations = sorted({name for step in steps for name in step["operations"]})
    contract: dict[str, Any] = {
        "task_id": task_id,
        "objective": "Synthetic offline gate fixture.",
        "scope": ["temporary fixture repository"],
        "out_of_scope": ["market access", "trading", "locked OOS"],
        "risks": ["fixture only"],
        "verification": ["deterministic unit tests"],
        "deliverables": ["synthetic report"],
        "success_criteria": ["policy guard classifies without execution"],
        "mission": {
            "mission_id": mission_id,
            "objective": "Test selection policy only.",
            "baseline": {},
            "authorization": {
                "status": status,
                "approved_by": "synthetic-fixture-only",
                "approval_id": "SYNTHETIC-001",
                "approved_at_utc": "2026-10-14T00:00:00Z",
                "provenance_reference": "synthetic fixture; not owner-authenticated",
                "provenance_path": "approvals/approval.txt",
                "provenance_sha256": approval_sha,
                "approved_operations": operations,
            },
            "authorized_operations": operations,
            "cancellation_cleanup_operations": ["write_task_evidence"],
            "forbidden_actions": [
                "market connection",
                "private API",
                "orders or trading",
                "locked OOS access",
                "M041 capture",
            ],
            "steps": steps,
            "predicates": [
                {"predicate_id": "inspect_ok", "kind": "STEP_VERIFIED", "step_id": "inspect"},
                {"predicate_id": "verify_ok", "kind": "STEP_VERIFIED", "step_id": "verify"},
                {"predicate_id": "cleanup_ok", "kind": "CLEANUP_COMPLETE", "step_id": "cleanup"},
                {"predicate_id": "no_blockers", "kind": "NO_OPEN_BLOCKERS"},
            ],
            "acceptance_predicates": ["inspect_ok", "verify_ok", "cleanup_ok", "no_blockers"],
            "budgets": {
                "max_wall_clock_seconds": wall_seconds,
                "max_internal_steps": 64,
                "max_repair_attempts": repair_attempts,
                "max_cancellation_cleanup_attempts": 1,
                "max_heavy_concurrency": 1,
            },
            "resume_preconditions": sorted(RESUME_PRECONDITIONS),
            "checkpoint_artifact": "evidence/fixture/checkpoint.json",
            "stop_conditions": ["any failed gate", "budget exhaustion"],
            "single_writer_id": "primary-luna",
            "cancel_cleanup_step_id": "cleanup",
        },
    }
    contract["mission"]["baseline"] = mission_repository_identity(root, contract)
    contract_path = root / "contracts" / "task.json"
    contract_path.parent.mkdir(parents=True, exist_ok=True)
    contract_path.write_text(json.dumps(contract), encoding="utf-8")
    return contract_path


def _evaluate(path: Path | None, root: Path, **kwargs: Any) -> dict[str, Any]:
    return evaluate_candidate(path, repo_root=root, **kwargs)


def _report_path(root: Path, name: str) -> Path:
    return root / "data" / "evidence" / "runtime" / "offline_worker_gate" / "reports" / name


def _run_in_fixture(
    contract_path: Path | None,
    root: Path,
    report_path: Path | None = None,
    **kwargs: Any,
) -> dict[str, Any]:
    return offline_worker_gate._run_once(contract_path, report_path, repo_root=root, **kwargs)


def test_empty_task_set_is_idle_and_does_not_invoke_llm(tmp_path: Path) -> None:
    _initialize_repo(tmp_path)
    report = _evaluate(None, tmp_path)
    assert report["status"] == "IDLE"
    assert report["execution_started"] is False
    assert report["llm_invoked"] is False


def test_cli_empty_task_set_writes_idle_report_without_starting_agent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _initialize_repo(tmp_path)
    monkeypatch.setattr(offline_worker_gate, "ROOT", tmp_path)
    assert offline_worker_gate.main([]) == 0
    report = json.loads(capsys.readouterr().out)
    report_path = Path(report["report_path"])
    assert report["status"] == "IDLE"
    assert report["llm_invoked"] is False
    assert json.loads(report_path.read_text(encoding="utf-8"))["status"] == "IDLE"


def test_approved_offline_contract_is_only_preflight_eligible(tmp_path: Path) -> None:
    _initialize_repo(tmp_path)
    contract_path = _make_contract(tmp_path)
    report = _evaluate(contract_path, tmp_path)
    assert report["status"] == "PREFLIGHT_ELIGIBLE"
    assert report["contract_sha256"] == hashlib.sha256(contract_path.read_bytes()).hexdigest()
    assert report["approval_provenance_hash_matches"] is True
    assert report["owner_approval_authenticated"] is False
    assert report["execution_started"] is False
    assert report["llm_invoked"] is False


def test_unapproved_contract_is_rejected(tmp_path: Path) -> None:
    _initialize_repo(tmp_path)
    contract_path = _make_contract(tmp_path, status="NOT_AUTHORIZED")
    report = _evaluate(contract_path, tmp_path)
    assert report["status"] == "BLOCKED"
    assert "not AUTHORIZED" in report["blockers"][0]


def test_m041_contract_is_rejected_even_with_offline_declared_operations(tmp_path: Path) -> None:
    _initialize_repo(tmp_path)
    contract_path = _make_contract(tmp_path, task_id="OV1_M041_CAPTURE")
    report = _evaluate(contract_path, tmp_path)
    assert report["status"] == "BLOCKED"
    assert "M041" in report["blockers"][0]


@pytest.mark.parametrize(
    "operation",
    ["connect_deribit", "private_api_call", "place_live_order", "read_locked_oos"],
)
def test_market_private_live_and_locked_oos_operations_are_rejected(
    tmp_path: Path, operation: str
) -> None:
    _initialize_repo(tmp_path)
    contract_path = _make_contract(tmp_path, operation=operation)
    report = _evaluate(contract_path, tmp_path)
    assert report["status"] == "BLOCKED"
    assert "not allowlisted" in report["blockers"][0]


def test_missing_contract_input_is_blocked(tmp_path: Path) -> None:
    _initialize_repo(tmp_path)
    report = _evaluate(tmp_path / "contracts" / "missing.json", tmp_path)
    assert report["status"] == "BLOCKED"
    assert report["blockers"] == ["task contract input is missing"]


@pytest.mark.parametrize(
    ("wall_seconds", "repair_attempts", "expected"),
    [(901, 1, "wall-clock"), (900, 2, "repair budget")],
)
def test_budget_exceedance_is_rejected(
    tmp_path: Path, wall_seconds: int, repair_attempts: int, expected: str
) -> None:
    _initialize_repo(tmp_path)
    contract_path = _make_contract(
        tmp_path, wall_seconds=wall_seconds, repair_attempts=repair_attempts
    )
    report = _evaluate(contract_path, tmp_path)
    assert report["status"] == "BLOCKED"
    assert expected in report["blockers"][0]


def test_duplicate_gate_process_is_skipped(tmp_path: Path) -> None:
    report_path = _report_path(tmp_path, "duplicate.json")
    script = (
        "import json, sys; from pathlib import Path; "
        "from tools.ai_harness.offline_worker_gate import _run_once; "
        "result=_run_once(None, Path(sys.argv[1]), repo_root=Path(sys.argv[2]), "
        "); print(json.dumps(result))"
    )
    with offline_worker_gate._gate_lock(tmp_path) as acquired:
        assert acquired is True
        child = subprocess.run(
            [offline_worker_gate.sys.executable, "-c", script, str(report_path), str(tmp_path)],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            timeout=10,
        )
    assert child.returncode == 0, child.stderr
    report = json.loads(child.stdout)
    assert report["status"] == "DUPLICATE_GATE_SKIPPED"
    assert json.loads(report_path.read_text(encoding="utf-8"))["status"] == "DUPLICATE_GATE_SKIPPED"


def test_interrupt_writes_atomic_gate_report_not_execution_checkpoint(tmp_path: Path) -> None:
    _initialize_repo(tmp_path)
    report_path = _report_path(tmp_path, "interrupt.json")

    def interrupt(*_args: Any, **_kwargs: Any) -> dict[str, Any]:
        raise KeyboardInterrupt

    report = _run_in_fixture(
        None,
        tmp_path,
        report_path,
        evaluator=interrupt,
    )
    persisted = json.loads(report_path.read_text(encoding="utf-8"))
    assert report["status"] == "INTERRUPTED"
    assert persisted == report
    assert persisted["report_kind"] == "GATE_REPORT_NOT_EXECUTION_CHECKPOINT"
    assert persisted["execution_started"] is False


def test_unrelated_dirty_file_is_preserved(tmp_path: Path) -> None:
    _initialize_repo(tmp_path)
    unrelated = tmp_path / "owner-notes.bin"
    original = b"unrelated user file\x00\xff"
    unrelated.write_bytes(original)
    contract_path = _make_contract(tmp_path)
    report_path = _report_path(tmp_path, "gate.json")
    _run_in_fixture(contract_path, tmp_path, report_path)
    assert unrelated.read_bytes() == original
    assert report_path.is_file()


def test_report_is_traceable_and_never_starts_execution(tmp_path: Path) -> None:
    _initialize_repo(tmp_path)
    contract_path = _make_contract(tmp_path)
    report_path = _report_path(tmp_path, "gate.json")
    report = _run_in_fixture(contract_path, tmp_path, report_path)
    persisted = json.loads(report_path.read_text(encoding="utf-8"))
    assert persisted["contract_path"] == str(contract_path)
    assert persisted["contract_sha256"] == hashlib.sha256(contract_path.read_bytes()).hexdigest()
    assert persisted["run_id"] == report["run_id"]
    assert persisted["execution_started"] is False
    assert persisted["llm_invoked"] is False


def test_disable_marker_blocks_selection(tmp_path: Path) -> None:
    _initialize_repo(tmp_path)
    contract_path = _make_contract(tmp_path)
    marker = tmp_path / "data" / "evidence" / "runtime" / "offline-worker.disabled"
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_text("disabled\n", encoding="utf-8")
    report = _run_in_fixture(contract_path, tmp_path)
    assert report["status"] == "DISABLED"
    assert report["execution_started"] is False


def test_provenance_hash_mismatch_is_blocked(tmp_path: Path) -> None:
    _initialize_repo(tmp_path)
    contract_path = _make_contract(tmp_path, bad_provenance=True)
    report = _evaluate(contract_path, tmp_path)
    assert report["status"] == "BLOCKED"
    assert report["approval_provenance_hash_matches"] is False
    assert "hash does not match" in report["blockers"][0]


def test_contract_outside_repository_is_blocked(tmp_path: Path) -> None:
    _initialize_repo(tmp_path)
    external = tmp_path.parent / f"{tmp_path.name}-outside.json"
    external.write_text("{}", encoding="utf-8")
    try:
        report = _evaluate(external, tmp_path)
    finally:
        external.unlink(missing_ok=True)
    assert report["status"] == "BLOCKED"
    assert "inside this repository" in report["blockers"][0]


def test_report_outside_task_runtime_is_rejected_without_writing(tmp_path: Path) -> None:
    _initialize_repo(tmp_path)
    outside = tmp_path / "unrelated-report.json"
    with pytest.raises(ValueError, match="directly inside"):
        _run_in_fixture(None, tmp_path, outside)
    assert not outside.exists()


def test_existing_report_is_never_replaced(tmp_path: Path) -> None:
    _initialize_repo(tmp_path)
    report_path = _report_path(tmp_path, "existing.json")
    report_path.parent.mkdir(parents=True)
    original = b"owner evidence must remain byte-for-byte unchanged\n"
    report_path.write_bytes(original)
    with pytest.raises(FileExistsError, match="refusing to replace"):
        _run_in_fixture(None, tmp_path, report_path)
    assert report_path.read_bytes() == original


def test_report_symlink_destination_is_rejected(tmp_path: Path) -> None:
    _initialize_repo(tmp_path)
    report_path = _report_path(tmp_path, "linked.json")
    report_path.parent.mkdir(parents=True)
    external = tmp_path / "unrelated.bin"
    original = b"do not alter external target"
    external.write_bytes(original)
    try:
        os.symlink(external, report_path)
    except (OSError, NotImplementedError) as exc:
        pytest.skip(f"symlink creation unavailable on this host: {exc}")
    with pytest.raises(ValueError, match="symlink or junction"):
        _run_in_fixture(None, tmp_path, report_path)
    assert external.read_bytes() == original


def test_report_reparse_destination_is_rejected_deterministically(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _initialize_repo(tmp_path)
    report_path = _report_path(tmp_path, "reparse.json")
    report_path.parent.mkdir(parents=True)
    monkeypatch.setattr(
        offline_worker_gate,
        "_is_reparse_point",
        lambda path: path == report_path,
    )
    with pytest.raises(ValueError, match="symlink or junction"):
        _run_in_fixture(None, tmp_path, report_path)
    assert not report_path.exists()


def test_runtime_directory_symlink_escape_is_rejected(tmp_path: Path) -> None:
    _initialize_repo(tmp_path)
    runtime_parent = tmp_path / "data" / "evidence" / "runtime"
    runtime_parent.mkdir(parents=True)
    external = tmp_path / "external-runtime"
    external.mkdir()
    runtime_link = runtime_parent / "offline_worker_gate"
    try:
        os.symlink(external, runtime_link, target_is_directory=True)
    except (OSError, NotImplementedError) as exc:
        pytest.skip(f"directory symlink creation unavailable on this host: {exc}")
    with pytest.raises(OSError, match="symlink or junction"):
        _run_in_fixture(None, tmp_path)
    assert list(external.iterdir()) == []


def test_runtime_reparse_escape_is_rejected_deterministically(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _initialize_repo(tmp_path)
    runtime_directory = tmp_path / "data" / "evidence" / "runtime" / "offline_worker_gate"
    monkeypatch.setattr(
        offline_worker_gate,
        "_is_reparse_point",
        lambda path: path == runtime_directory,
    )
    with pytest.raises(OSError, match="symlink or junction"):
        _run_in_fixture(None, tmp_path)
    assert not runtime_directory.exists()
