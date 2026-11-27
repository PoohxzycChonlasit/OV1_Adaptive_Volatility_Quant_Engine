from __future__ import annotations

import copy
import hashlib
import json
import os
import subprocess
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from typing import Any
from unittest.mock import patch

from tools.ai_harness.mission_workflow import (
    RESUME_PRECONDITIONS,
    Draft202012Validator,
    FormatChecker,
    MissionContractError,
    canonical_sha256,
    evaluate_checkpoint,
    initialize_checkpoint,
    mission_repository_identity,
    repository_identity,
    record_owner_handoff,
    record_step_result,
    request_cancellation,
    reserve_step,
    resume_checkpoint,
    validate_contract,
)

NOW = "2026-10-10T12:00:00Z"
WRITER = "primary-luna"
OWNER_BYTES = b"Synthetic owner approval for deterministic tests.\n"


def _git(root: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True, timeout=10)


def _write(root: Path, relative: str, contents: bytes | str) -> str:
    payload = contents.encode("utf-8") if isinstance(contents, str) else contents
    path = root.joinpath(*relative.split("/"))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(payload)
    return hashlib.sha256(payload).hexdigest()


def basic_steps(*, owner_only_verify: bool = False) -> list[dict[str, Any]]:
    return [
        {
            "step_id": "inspect",
            "order": 1,
            "depends_on": [],
            "operations": ["inspect_source"],
            "owner_approval_required": False,
            "kind": "ACTION",
            "expected_evidence": ["synthetic/inspect.json"],
            "exit_predicates": ["inspect_ok"],
        },
        {
            "step_id": "verify",
            "order": 2,
            "depends_on": ["inspect"],
            "operations": ["run_focused_tests"],
            "owner_approval_required": owner_only_verify,
            "kind": "VERIFICATION",
            "expected_evidence": ["synthetic/verify.json"],
            "exit_predicates": ["verify_ok"],
        },
        {
            "step_id": "cleanup",
            "order": 3,
            "depends_on": ["verify"],
            "operations": ["cleanup_synthetic_state"],
            "owner_approval_required": False,
            "kind": "CLEANUP",
            "expected_evidence": ["synthetic/cleanup.json"],
            "exit_predicates": ["cleanup_ok"],
        },
    ]


def basic_predicates() -> list[dict[str, Any]]:
    return [
        {"predicate_id": "inspect_ok", "kind": "STEP_VERIFIED", "step_id": "inspect"},
        {"predicate_id": "verify_ok", "kind": "STEP_VERIFIED", "step_id": "verify"},
        {"predicate_id": "cleanup_ok", "kind": "CLEANUP_COMPLETE", "step_id": "cleanup"},
        {"predicate_id": "no_blockers", "kind": "NO_OPEN_BLOCKERS"},
        {"predicate_id": "enough_tests", "kind": "MIN_TESTS_PASSED", "minimum": 2},
    ]


class MissionWorkflowTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix="ov1-mission-test-")
        self.root = Path(self.temp.name).resolve()
        subprocess.run(["git", "init", "-q", str(self.root)], check=True, timeout=10)
        _git(self.root, "config", "user.name", "Synthetic Mission Test")
        _git(self.root, "config", "user.email", "mission-test@example.invalid")
        self.approval_sha = _write(self.root, "approvals/mission.txt", OWNER_BYTES)
        _write(self.root, "allowed/tracked.py", "baseline tracked scope\n")
        _git(self.root, "add", "approvals/mission.txt", "allowed/tracked.py")
        _git(self.root, "commit", "-q", "-m", "synthetic mission test baseline")

    def tearDown(self) -> None:
        self.temp.cleanup()

    def make_contract(
        self,
        steps: list[dict[str, Any]] | None = None,
        predicates: list[dict[str, Any]] | None = None,
        acceptance: list[str] | None = None,
        *,
        max_repairs: int = 1,
        max_steps: int = 16,
        max_wall_clock_seconds: int = 600,
    ) -> dict[str, Any]:
        step_items = copy.deepcopy(steps if steps is not None else basic_steps())
        predicate_items = copy.deepcopy(
            predicates if predicates is not None else basic_predicates()
        )
        accepted = acceptance or [
            "inspect_ok",
            "verify_ok",
            "cleanup_ok",
            "no_blockers",
            "enough_tests",
        ]
        operations = sorted({op for step in step_items for op in step["operations"]})
        contract: dict[str, Any] = {
            "task_id": "MISSION_WORKFLOW_TEST",
            "objective": "Exercise bounded mission continuation using synthetic state.",
            "scope": ["mission workflow helper"],
            "out_of_scope": ["external services", "production execution"],
            "risks": ["synthetic test only"],
            "verification": ["focused deterministic tests"],
            "deliverables": ["test evidence"],
            "success_criteria": ["all synthetic assertions pass"],
            "mission": {
                "mission_id": "OV1_MISSION_WORKFLOW_TEST_001",
                "objective": "Verify mission checkpoints and continuation.",
                "baseline": {},
                "fingerprint_paths": [
                    "allowed/tracked.py",
                    "allowed/untracked.py",
                ],
                "authorization": {
                    "status": "AUTHORIZED",
                    "approved_by": "synthetic-test-owner",
                    "approval_id": "SYNTHETIC-APPROVAL-001",
                    "approved_at_utc": NOW,
                    # Synthetic contracts model a new owner-approved bounded mission.
                    "authorization_expires_at_utc": "2099-01-01T00:00:00Z",
                    "provenance_reference": "synthetic fixture only",
                    "provenance_path": "approvals/mission.txt",
                    "provenance_sha256": self.approval_sha,
                    "approved_operations": operations,
                },
                "authorized_operations": operations,
                "cancellation_cleanup_operations": next(
                    step["operations"] for step in step_items if step["step_id"] == "cleanup"
                ),
                "forbidden_actions": ["network_connect", "place_order"],
                "steps": step_items,
                "predicates": predicate_items,
                "acceptance_predicates": accepted,
                "budgets": {
                    "max_wall_clock_seconds": max_wall_clock_seconds,
                    "max_internal_steps": max_steps,
                    "max_repair_attempts": max_repairs,
                    "max_cancellation_cleanup_attempts": 1,
                    "max_heavy_concurrency": 1,
                },
                "resume_preconditions": sorted(RESUME_PRECONDITIONS),
                "checkpoint_artifact": "evidence/synthetic-mission-progress.json",
                "stop_conditions": ["identity drift", "budget exhaustion", "owner-only step"],
                "single_writer_id": WRITER,
                "cancel_cleanup_step_id": "cleanup",
            },
        }
        contract["mission"]["baseline"] = mission_repository_identity(self.root, contract)
        return contract

    def initialized(self, contract: dict[str, Any]) -> dict[str, Any]:
        progress, decision = initialize_checkpoint(
            contract,
            evidence_root=self.root,
            actual_approval_sha256=self.approval_sha,
            writer_id=WRITER,
            updated_at_utc=NOW,
        )
        if decision["outcome"] != "IN_PROGRESS":
            self.fail(f"initial checkpoint did not schedule work: {decision}")
        return progress

    def complete_step(
        self,
        contract: dict[str, Any],
        progress: dict[str, Any],
        step_id: str,
        *,
        status: str = "VERIFIED",
        reason: str | None = None,
        tests_passed: int = 0,
        elapsed_seconds: float = 0,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        planned = evaluate_checkpoint(
            contract,
            progress,
            evidence_root=self.root,
            actual_approval_sha256=self.approval_sha,
            writer_id=WRITER,
        )
        self.assertEqual(planned["outcome"], "IN_PROGRESS", planned)
        self.assertEqual(planned["next_step"]["step_id"], step_id, planned)
        progress, reservation = reserve_step(
            contract,
            progress,
            step_id=step_id,
            evidence_root=self.root,
            actual_approval_sha256=self.approval_sha,
            writer_id=WRITER,
            reserved_at_utc=NOW,
        )
        self.assertEqual(reservation["outcome"], "BLOCKED", reservation)
        attempt_number = sum(item["step_id"] == step_id for item in progress["step_attempts"])
        step = next(item for item in contract["mission"]["steps"] if item["step_id"] == step_id)
        paths = (
            step.get("retry_evidence", [])
            if attempt_number > 1 and step.get("retry_evidence")
            else step["expected_evidence"]
        )
        if status == "FAILED":
            paths = step["expected_evidence"]
        for path in paths:
            _write(self.root, path, f"{step_id} attempt {attempt_number}: {status}\n")
        progress, decision = record_step_result(
            contract,
            progress,
            step_id=step_id,
            attempt_number=attempt_number,
            status=status,
            evidence_paths=list(paths),
            evidence_root=self.root,
            actual_approval_sha256=self.approval_sha,
            writer_id=WRITER,
            updated_at_utc=NOW,
            reason=reason,
            elapsed_seconds=elapsed_seconds,
            tests_passed=tests_passed,
        )
        return progress, decision

    def cancel_approval(self, *, operations: list[str] | None = None) -> tuple[dict[str, Any], str]:
        payload = b"Synthetic explicit cancellation approval.\n"
        digest = _write(self.root, "approvals/cancellation.txt", payload)
        return {
            "approved_by": "synthetic-test-owner",
            "approval_id": "SYNTHETIC-CANCEL-001",
            "provenance_reference": "synthetic cancellation owner message",
            "provenance_path": "approvals/cancellation.txt",
            "provenance_sha256": digest,
            "approved_operations": operations or ["cleanup_synthetic_state"],
        }, digest

    def pilot_contract(
        self,
        *,
        mission_id: str,
        evidence_prefix: str,
        max_repairs: int = 1,
        owner_only_verify: bool = False,
    ) -> dict[str, Any]:
        steps: list[dict[str, Any]] = [
            {
                "step_id": "preflight",
                "order": 1,
                "depends_on": [],
                "operations": ["inspect_source"],
                "owner_approval_required": False,
                "kind": "ACTION",
                "expected_evidence": [f"{evidence_prefix}/preflight.json"],
                "exit_predicates": ["preflight_ok"],
            },
            {
                "step_id": "verify",
                "order": 2,
                "depends_on": ["preflight"],
                "operations": ["run_focused_tests"],
                "owner_approval_required": owner_only_verify,
                "kind": "VERIFICATION",
                "expected_evidence": [f"{evidence_prefix}/verify.json"],
                "retry_evidence": [f"{evidence_prefix}/verify-retry.json"],
                "exit_predicates": ["verify_ok"],
            },
            {
                "step_id": "repair",
                "order": 3,
                "depends_on": ["verify"],
                "operations": ["repair_synthetic_fixture"],
                "owner_approval_required": False,
                "kind": "REPAIR",
                "repair_of": "verify",
                "expected_evidence": [f"{evidence_prefix}/repair.json"],
                "exit_predicates": ["repair_ok"],
            },
            {
                "step_id": "cleanup",
                "order": 4,
                "depends_on": ["verify"],
                "operations": ["cleanup_synthetic_state"],
                "owner_approval_required": False,
                "kind": "CLEANUP",
                "expected_evidence": [f"{evidence_prefix}/cleanup.json"],
                "exit_predicates": ["cleanup_ok"],
            },
        ]
        predicates = [
            {"predicate_id": "preflight_ok", "kind": "STEP_VERIFIED", "step_id": "preflight"},
            {"predicate_id": "verify_ok", "kind": "STEP_VERIFIED", "step_id": "verify"},
            {"predicate_id": "repair_ok", "kind": "STEP_VERIFIED", "step_id": "repair"},
            {"predicate_id": "cleanup_ok", "kind": "CLEANUP_COMPLETE", "step_id": "cleanup"},
            {"predicate_id": "no_blockers", "kind": "NO_OPEN_BLOCKERS"},
            {"predicate_id": "enough_tests", "kind": "MIN_TESTS_PASSED", "minimum": 2},
        ]
        accepted = ["preflight_ok", "verify_ok", "cleanup_ok", "no_blockers", "enough_tests"]
        contract = self.make_contract(
            steps,
            predicates,
            accepted,
            max_repairs=max_repairs,
            max_steps=10,
        )
        mission = contract["mission"]
        mission["mission_id"] = mission_id
        mission["checkpoint_artifact"] = f"evidence/{mission_id}-checkpoint.json"
        mission["baseline"] = mission_repository_identity(self.root, contract)
        self.assertEqual(validate_contract(contract), [])
        return contract

    def persist_and_reload(self, checkpoint: Path, progress: dict[str, Any]) -> dict[str, Any]:
        checkpoint.parent.mkdir(parents=True, exist_ok=True)
        temporary = checkpoint.with_suffix(checkpoint.suffix + ".tmp")
        temporary.write_text(
            json.dumps(progress, ensure_ascii=False, sort_keys=True, allow_nan=False) + "\n",
            encoding="utf-8",
        )
        temporary.replace(checkpoint)
        return json.loads(checkpoint.read_text(encoding="utf-8"))

    def complete_persisted_step(
        self,
        contract: dict[str, Any],
        progress: dict[str, Any],
        checkpoint: Path,
        step_id: str,
        *,
        status: str = "VERIFIED",
        reason: str | None = None,
        tests_passed: int = 0,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        planned = evaluate_checkpoint(
            contract,
            progress,
            evidence_root=self.root,
            actual_approval_sha256=self.approval_sha,
            writer_id=WRITER,
        )
        self.assertEqual(planned["outcome"], "IN_PROGRESS", planned)
        self.assertEqual(planned["next_step"]["step_id"], step_id, planned)
        progress, reservation = reserve_step(
            contract,
            progress,
            step_id=step_id,
            evidence_root=self.root,
            actual_approval_sha256=self.approval_sha,
            writer_id=WRITER,
            reserved_at_utc=NOW,
        )
        self.assertEqual(reservation["outcome"], "BLOCKED", reservation)
        progress = self.persist_and_reload(checkpoint, progress)
        attempt_number = sum(item["step_id"] == step_id for item in progress["step_attempts"])
        step = next(item for item in contract["mission"]["steps"] if item["step_id"] == step_id)
        paths = (
            step.get("retry_evidence", [])
            if attempt_number > 1 and step.get("retry_evidence")
            else step["expected_evidence"]
        )
        self.assertTrue(
            all(not self.root.joinpath(*path.split("/")).exists() for path in paths),
            "the operation must not create output before its reservation is persisted",
        )
        for path in paths:
            _write(self.root, path, f"{step_id} attempt {attempt_number}: {status}\n")
        progress, decision = record_step_result(
            contract,
            progress,
            step_id=step_id,
            attempt_number=attempt_number,
            status=status,
            evidence_paths=list(paths),
            evidence_root=self.root,
            actual_approval_sha256=self.approval_sha,
            writer_id=WRITER,
            updated_at_utc=NOW,
            reason=reason,
            elapsed_seconds=0.25,
            tests_passed=tests_passed,
        )
        progress = self.persist_and_reload(checkpoint, progress)
        return progress, decision

    def test_bounded_end_to_end_synthetic_pilot_is_durable_and_fail_closed(self) -> None:
        main = self.pilot_contract(
            mission_id="OV1_M01_SYNTHETIC_PILOT_001",
            evidence_prefix="synthetic/main",
        )
        checkpoint = self.root / main["mission"]["checkpoint_artifact"]
        progress = self.initialized(main)
        progress = self.persist_and_reload(checkpoint, progress)
        self.assertEqual(progress["step_attempts"], [])
        self.assertEqual(progress["next_step_id"], "preflight")

        progress, decision = self.complete_persisted_step(main, progress, checkpoint, "preflight")
        self.assertEqual(decision["next_step"]["step_id"], "verify")
        progress, decision = resume_checkpoint(
            main,
            self.persist_and_reload(checkpoint, progress),
            evidence_root=self.root,
            actual_approval_sha256=self.approval_sha,
            writer_id=WRITER,
            elapsed_seconds=0.5,
            updated_at_utc=NOW,
        )
        self.assertEqual(decision["next_step"]["step_id"], "verify")
        self.assertEqual(progress["metrics"]["resume_count"], 1)
        progress = self.persist_and_reload(checkpoint, progress)

        progress, decision = self.complete_persisted_step(
            main,
            progress,
            checkpoint,
            "verify",
            status="FAILED",
            reason="synthetic first verification failure",
        )
        self.assertEqual(decision["next_step"]["step_id"], "repair")
        progress, decision = self.complete_persisted_step(main, progress, checkpoint, "repair")
        self.assertEqual(decision["next_step"]["step_id"], "verify")
        self.assertEqual(decision["next_step"]["attempt"], 2)
        progress, decision = self.complete_persisted_step(
            main, progress, checkpoint, "verify", tests_passed=2
        )
        self.assertEqual(decision["next_step"]["step_id"], "cleanup")
        progress, decision = self.complete_persisted_step(main, progress, checkpoint, "cleanup")
        self.assertEqual(decision["outcome"], "COMPLETED")
        self.assertEqual(progress["terminal_outcome"], "COMPLETED")
        self.assertEqual(progress["metrics"]["automatic_repairs"], 1)
        first_replay = evaluate_checkpoint(
            main,
            self.persist_and_reload(checkpoint, progress),
            evidence_root=self.root,
            actual_approval_sha256=self.approval_sha,
            writer_id=WRITER,
        )
        second_replay = evaluate_checkpoint(
            main,
            self.persist_and_reload(checkpoint, progress),
            evidence_root=self.root,
            actual_approval_sha256=self.approval_sha,
            writer_id=WRITER,
        )
        self.assertEqual(first_replay, second_replay)
        self.assertEqual(first_replay["outcome"], "COMPLETED")

        unresolved = self.pilot_contract(
            mission_id="OV1_M01_UNRESOLVED_RESERVATION_001",
            evidence_prefix="synthetic/unresolved",
            max_repairs=0,
        )
        unresolved_checkpoint = self.root / unresolved["mission"]["checkpoint_artifact"]
        unresolved_progress = self.initialized(unresolved)
        unresolved_progress = self.persist_and_reload(unresolved_checkpoint, unresolved_progress)
        unresolved_progress, _ = reserve_step(
            unresolved,
            unresolved_progress,
            step_id="preflight",
            evidence_root=self.root,
            actual_approval_sha256=self.approval_sha,
            writer_id=WRITER,
            reserved_at_utc=NOW,
        )
        unresolved_progress = self.persist_and_reload(unresolved_checkpoint, unresolved_progress)
        attempts_before_replay = copy.deepcopy(unresolved_progress["step_attempts"])
        unresolved_progress, replay_decision = reserve_step(
            unresolved,
            unresolved_progress,
            step_id="preflight",
            evidence_root=self.root,
            actual_approval_sha256=self.approval_sha,
            writer_id=WRITER,
            reserved_at_utc=NOW,
        )
        self.assertEqual(replay_decision["outcome"], "BLOCKED")
        self.assertEqual(unresolved_progress["step_attempts"], attempts_before_replay)

        owner_only = self.pilot_contract(
            mission_id="OV1_M01_OWNER_BOUNDARY_001",
            evidence_prefix="synthetic/owner-only",
            max_repairs=0,
            owner_only_verify=True,
        )
        owner_checkpoint = self.root / owner_only["mission"]["checkpoint_artifact"]
        owner_progress = self.initialized(owner_only)
        owner_progress, owner_decision = self.complete_persisted_step(
            owner_only, owner_progress, owner_checkpoint, "preflight"
        )
        owner_verify = next(
            step for step in owner_only["mission"]["steps"] if step["step_id"] == "verify"
        )
        self.assertTrue(owner_verify["owner_approval_required"])
        self.assertIn(
            "run_focused_tests",
            owner_only["mission"]["authorization"]["approved_operations"],
        )
        self.assertEqual(owner_decision["outcome"], "BLOCKED")
        self.assertIsNone(owner_decision["next_step"])
        self.assertEqual(
            owner_decision["blockers"],
            ["step verify requires owner approval outside this mission"],
        )
        owner_progress, owner_decision = reserve_step(
            owner_only,
            owner_progress,
            step_id="verify",
            evidence_root=self.root,
            actual_approval_sha256=self.approval_sha,
            writer_id=WRITER,
            reserved_at_utc=NOW,
        )
        self.assertEqual(owner_decision["outcome"], "BLOCKED")
        self.assertIsNone(owner_decision["next_step"])
        self.assertEqual(
            owner_decision["blockers"],
            ["step verify requires owner approval outside this mission"],
        )
        self.assertEqual(
            [item["step_id"] for item in owner_progress["step_attempts"]], ["preflight"]
        )

        exhausted = self.pilot_contract(
            mission_id="OV1_M01_REPAIR_EXHAUSTION_001",
            evidence_prefix="synthetic/exhausted",
            max_repairs=1,
        )
        exhausted_checkpoint = self.root / exhausted["mission"]["checkpoint_artifact"]
        exhausted_progress = self.initialized(exhausted)
        exhausted_progress, _ = self.complete_persisted_step(
            exhausted, exhausted_progress, exhausted_checkpoint, "preflight"
        )
        exhausted_progress, decision = self.complete_persisted_step(
            exhausted,
            exhausted_progress,
            exhausted_checkpoint,
            "verify",
            status="FAILED",
            reason="synthetic first failure",
        )
        self.assertEqual(decision["next_step"]["step_id"], "repair")
        exhausted_progress, decision = self.complete_persisted_step(
            exhausted, exhausted_progress, exhausted_checkpoint, "repair"
        )
        self.assertEqual(decision["next_step"]["attempt"], 2)
        exhausted_progress, decision = self.complete_persisted_step(
            exhausted,
            exhausted_progress,
            exhausted_checkpoint,
            "verify",
            status="FAILED",
            reason="synthetic retry failure",
        )
        self.assertEqual(decision["outcome"], "FAILED")
        self.assertEqual(exhausted_progress["terminal_outcome"], "FAILED")
        self.assertTrue(any("repair budget exhausted" in item for item in decision["blockers"]))

        ancestor = self.pilot_contract(
            mission_id="OV1_M01_FAILED_ANCESTOR_001",
            evidence_prefix="synthetic/ancestor",
            max_repairs=0,
        )
        ancestor_checkpoint = self.root / ancestor["mission"]["checkpoint_artifact"]
        ancestor_progress = self.initialized(ancestor)
        ancestor_progress, _ = self.complete_persisted_step(
            ancestor, ancestor_progress, ancestor_checkpoint, "preflight"
        )
        ancestor_progress, ancestor_decision = self.complete_persisted_step(
            ancestor,
            ancestor_progress,
            ancestor_checkpoint,
            "verify",
            status="FAILED",
            reason="synthetic ancestor failure",
        )
        self.assertEqual(ancestor_decision["outcome"], "FAILED")
        ancestor_bytes = ancestor_checkpoint.read_bytes()
        ancestor_sha = hashlib.sha256(ancestor_bytes).hexdigest()

        recovery = self.pilot_contract(
            mission_id="OV1_M01_RECOVERY_001",
            evidence_prefix="synthetic/recovery",
            max_repairs=0,
        )
        recovery_checkpoint = self.root / recovery["mission"]["checkpoint_artifact"]
        self.assertNotEqual(ancestor["mission"]["mission_id"], recovery["mission"]["mission_id"])
        self.assertNotEqual(
            ancestor["mission"]["checkpoint_artifact"],
            recovery["mission"]["checkpoint_artifact"],
        )
        recovery_progress = self.initialized(recovery)
        recovery_progress, _ = self.complete_persisted_step(
            recovery, recovery_progress, recovery_checkpoint, "preflight"
        )
        recovery_progress, _ = self.complete_persisted_step(
            recovery, recovery_progress, recovery_checkpoint, "verify", tests_passed=2
        )
        recovery_progress, recovery_decision = self.complete_persisted_step(
            recovery, recovery_progress, recovery_checkpoint, "cleanup"
        )
        self.assertEqual(recovery_decision["outcome"], "COMPLETED")
        self.assertEqual(hashlib.sha256(ancestor_checkpoint.read_bytes()).hexdigest(), ancestor_sha)
        self.assertEqual(ancestor_checkpoint.read_bytes(), ancestor_bytes)

        cancellation = self.pilot_contract(
            mission_id="OV1_M01_CANCELLATION_001",
            evidence_prefix="synthetic/cancellation",
            max_repairs=0,
        )
        cancellation_checkpoint = self.root / cancellation["mission"]["checkpoint_artifact"]
        cancellation_progress = self.initialized(cancellation)
        cancellation_progress, _ = self.complete_persisted_step(
            cancellation,
            cancellation_progress,
            cancellation_checkpoint,
            "preflight",
        )
        cancellation_approval, cancellation_sha = self.cancel_approval()
        cancellation_progress, cancellation_decision = request_cancellation(
            cancellation,
            cancellation_progress,
            owner_approval=cancellation_approval,
            actual_cancellation_approval_sha256=cancellation_sha,
            evidence_root=self.root,
            actual_approval_sha256=self.approval_sha,
            writer_id=WRITER,
            updated_at_utc=NOW,
        )
        self.assertEqual(cancellation_decision["next_step"]["step_id"], "cleanup")
        cancellation_progress = self.persist_and_reload(
            cancellation_checkpoint, cancellation_progress
        )
        cancellation_progress, cancellation_decision = self.complete_persisted_step(
            cancellation,
            cancellation_progress,
            cancellation_checkpoint,
            "cleanup",
        )
        self.assertEqual(cancellation_decision["outcome"], "CANCELLED")
        self.assertEqual(cancellation_progress["metrics"]["cancellation_cleanup_attempts"], 1)

    def test_authorized_steps_complete_and_terminal_replay_is_deterministic(self) -> None:
        contract = self.make_contract()
        self.assertEqual(validate_contract(contract), [])
        progress = self.initialized(contract)
        progress, decision = self.complete_step(contract, progress, "inspect")
        self.assertEqual(decision["next_step"]["step_id"], "verify")
        progress, decision = resume_checkpoint(
            contract,
            progress,
            evidence_root=self.root,
            actual_approval_sha256=self.approval_sha,
            writer_id=WRITER,
            elapsed_seconds=2.5,
            updated_at_utc=NOW,
        )
        self.assertEqual(decision["next_step"]["step_id"], "verify")
        self.assertEqual(progress["metrics"]["resume_count"], 1)
        progress, _ = self.complete_step(contract, progress, "verify", tests_passed=2)
        progress, decision = self.complete_step(contract, progress, "cleanup")
        self.assertEqual(decision["outcome"], "COMPLETED")
        self.assertEqual(progress["terminal_outcome"], "COMPLETED")
        self.assertEqual(progress["metrics"]["internal_steps_completed"], 3)
        first = evaluate_checkpoint(
            contract,
            progress,
            evidence_root=self.root,
            actual_approval_sha256=self.approval_sha,
            writer_id=WRITER,
        )
        second = evaluate_checkpoint(
            contract,
            progress,
            evidence_root=self.root,
            actual_approval_sha256=self.approval_sha,
            writer_id=WRITER,
        )
        self.assertEqual(first, second)
        self.assertEqual(first["outcome"], "COMPLETED")

    def test_owner_only_step_blocks_before_reservation(self) -> None:
        contract = self.make_contract(basic_steps(owner_only_verify=True))
        progress = self.initialized(contract)
        progress, _ = self.complete_step(contract, progress, "inspect")
        decision = evaluate_checkpoint(
            contract,
            progress,
            evidence_root=self.root,
            actual_approval_sha256=self.approval_sha,
            writer_id=WRITER,
        )
        self.assertEqual(decision["outcome"], "BLOCKED")
        self.assertEqual(
            decision["blockers"], ["step verify requires owner approval outside this mission"]
        )
        self.assertIsNone(decision["next_step"])

    def test_preexisting_declared_output_blocks_mission_initialization(self) -> None:
        contract = self.make_contract()
        _write(self.root, "synthetic/inspect.json", b"stale output from another run\n")
        with self.assertRaisesRegex(MissionContractError, "must be absent at mission start"):
            initialize_checkpoint(
                contract,
                evidence_root=self.root,
                actual_approval_sha256=self.approval_sha,
                writer_id=WRITER,
                updated_at_utc=NOW,
            )

    def test_unresolved_reservation_is_consumed_and_never_repeated(self) -> None:
        contract = self.make_contract()
        progress = self.initialized(contract)
        progress, decision = reserve_step(
            contract,
            progress,
            step_id="inspect",
            evidence_root=self.root,
            actual_approval_sha256=self.approval_sha,
            writer_id=WRITER,
            reserved_at_utc=NOW,
        )
        self.assertEqual(decision["outcome"], "BLOCKED")
        self.assertIn("is consumed", decision["blockers"][0])
        once = copy.deepcopy(progress)
        progress, decision = reserve_step(
            contract,
            progress,
            step_id="inspect",
            evidence_root=self.root,
            actual_approval_sha256=self.approval_sha,
            writer_id=WRITER,
            reserved_at_utc=NOW,
        )
        self.assertEqual(decision["outcome"], "BLOCKED")
        self.assertEqual(progress["step_attempts"], once["step_attempts"])
        self.assertEqual(progress["metrics"]["internal_steps_started"], 1)

    def test_approval_provenance_is_rehashed_from_disk(self) -> None:
        contract = self.make_contract()
        progress = self.initialized(contract)
        _write(self.root, "approvals/mission.txt", b"changed approval source\n")
        decision = evaluate_checkpoint(
            contract,
            progress,
            evidence_root=self.root,
            actual_approval_sha256=self.approval_sha,
            writer_id=WRITER,
        )
        self.assertEqual(decision["outcome"], "BLOCKED")
        self.assertTrue(any("approval provenance" in item for item in decision["blockers"]))

    def test_checkpoint_rejects_fingerprint_scope_drift(self) -> None:
        contract = self.make_contract()
        progress = self.initialized(contract)
        progress["repository_identity"]["fingerprint_paths"] = ["protected/M033/sentinel.bin"]

        decision = evaluate_checkpoint(
            contract,
            progress,
            evidence_root=self.root,
            actual_approval_sha256=self.approval_sha,
            writer_id=WRITER,
        )

        self.assertEqual(decision["outcome"], "BLOCKED")
        self.assertTrue(any("fingerprint scope drift" in item for item in decision["blockers"]))

    def test_scoped_fingerprint_hashes_only_allowlisted_tracked_and_untracked_files(self) -> None:
        protected = self.root / "protected" / "M033" / "sentinel.bin"
        protected.parent.mkdir(parents=True)
        protected.write_bytes(b"protected sentinel payload; never read by fingerprinting")
        _write(self.root, "allowed/untracked.py", "new allowed file\n")

        from tools.ai_harness import mission_workflow

        original_hash = mission_workflow.sha256_file
        original_open = Path.open
        original_git = mission_workflow._git
        hashed: list[str] = []
        status_calls: list[tuple[str, ...]] = []

        def guarded_hash(path: Path, *, max_bytes: int = 1024 * 1024) -> str:
            if path.resolve() == protected.resolve():
                raise AssertionError("protected sentinel reached the content hasher")
            hashed.append(path.relative_to(self.root).as_posix())
            return original_hash(path, max_bytes=max_bytes)

        def guarded_open(path: Path, *args: Any, **kwargs: Any):
            if path.resolve() == protected.resolve():
                raise AssertionError("protected sentinel was opened")
            return original_open(path, *args, **kwargs)

        def scoped_git(root: Path, *args: str) -> bytes:
            if args and args[0] == "status":
                status_calls.append(args)
                self.assertIn("--", args)
                literal_paths = [arg for arg in args if arg.startswith(":(literal)")]
                self.assertEqual(len(literal_paths), 2)
                self.assertEqual(
                    set(literal_paths),
                    {":(literal)allowed/tracked.py", ":(literal)allowed/untracked.py"},
                )
            return original_git(root, *args)

        with patch.object(mission_workflow, "sha256_file", side_effect=guarded_hash):
            with patch.object(Path, "open", guarded_open):
                with patch.object(mission_workflow, "_git", side_effect=scoped_git):
                    identity = repository_identity(
                        self.root,
                        fingerprint_paths=["allowed/untracked.py", "allowed/tracked.py"],
                    )

        self.assertEqual(identity["fingerprint_mode"], "SCOPED_EXPLICIT_FILES")
        self.assertEqual(
            identity["fingerprint_paths"], ["allowed/tracked.py", "allowed/untracked.py"]
        )
        self.assertEqual(set(hashed), set(identity["fingerprint_paths"]))
        self.assertEqual(len(status_calls), 1)
        self.assertTrue(
            all(
                len([arg for arg in call if arg.startswith(":(literal)")]) == 2
                for call in status_calls
            )
        )

    def test_scoped_fingerprint_rejects_traversal_and_symlink_alias_before_reads(self) -> None:
        protected = self.root / "protected" / "Mission013" / "sentinel.bin"
        protected.parent.mkdir(parents=True)
        protected.write_bytes(b"quarantined sentinel payload")
        alias = self.root / "allowed" / "alias.bin"
        alias.parent.mkdir(parents=True, exist_ok=True)
        try:
            alias.symlink_to(protected)
        except (OSError, NotImplementedError) as exc:
            self.skipTest(f"symlink creation is unavailable in this environment: {exc}")

        from tools.ai_harness import mission_workflow

        original_hash = mission_workflow.sha256_file
        original_open = Path.open

        def forbidden_hash(path: Path, *, max_bytes: int = 1024 * 1024) -> str:
            if path.resolve() == protected.resolve():
                raise AssertionError("protected sentinel reached the content hasher")
            return original_hash(path, max_bytes=max_bytes)

        def forbidden_open(path: Path, *args: Any, **kwargs: Any):
            if path.resolve() == protected.resolve():
                raise AssertionError("protected sentinel was opened through an alias")
            return original_open(path, *args, **kwargs)

        with patch.object(mission_workflow, "sha256_file", side_effect=forbidden_hash):
            with patch.object(Path, "open", forbidden_open):
                with self.assertRaisesRegex(ValueError, "unsafe repository-relative path"):
                    repository_identity(
                        self.root,
                        fingerprint_paths=["protected/../Mission013/sentinel.bin"],
                    )
                with self.assertRaisesRegex(ValueError, "symlink or junction"):
                    repository_identity(
                        self.root,
                        fingerprint_paths=["allowed/alias.bin"],
                    )

    def test_scoped_fingerprint_rejects_hardlink_alias_and_broad_evidence_scope(self) -> None:
        protected = self.root / "protected" / "sentinel.bin"
        protected.parent.mkdir(parents=True)
        protected.write_bytes(b"protected hardlink sentinel")
        alias = self.root / "allowed" / "hardlink.bin"
        alias.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.link(protected, alias)
        except (OSError, NotImplementedError) as exc:
            self.skipTest(f"hardlink creation is unavailable in this environment: {exc}")

        from tools.ai_harness import mission_workflow

        original_hash = mission_workflow.sha256_file
        original_open = Path.open
        hashed: list[Path] = []
        opened: list[Path] = []

        def guarded_hash(path: Path, *, max_bytes: int = 1024 * 1024) -> str:
            if path == alias:
                raise AssertionError("protected hard-link content reached the hasher")
            hashed.append(path)
            return original_hash(path, max_bytes=max_bytes)

        def guarded_open(path: Path, *args: Any, **kwargs: Any):
            if path == alias:
                raise AssertionError("protected hard-link content was opened")
            opened.append(path)
            return original_open(path, *args, **kwargs)

        with patch.object(mission_workflow, "sha256_file", side_effect=guarded_hash):
            with patch.object(Path, "open", guarded_open):
                with self.assertRaisesRegex(ValueError, "hard-link alias"):
                    repository_identity(self.root, fingerprint_paths=["allowed/hardlink.bin"])
        self.assertEqual(hashed, [])
        self.assertEqual(opened, [])

        contract = self.make_contract()
        contract["mission"]["fingerprint_paths"] = ["evidence"]
        self.assertTrue(
            any("broad evidence directory" in error for error in validate_contract(contract))
        )

    @unittest.skipUnless(os.name == "nt", "Windows junction semantics are platform-specific")
    def test_scoped_fingerprint_rejects_junction_alias_before_reading_target(self) -> None:
        protected = self.root / "protected" / "M033"
        protected.mkdir(parents=True)
        sentinel = protected / "sentinel.bin"
        sentinel.write_bytes(b"protected junction sentinel")
        alias = self.root / "allowed" / "junction"
        alias.mkdir(parents=True, exist_ok=True)
        (alias / "sentinel.bin").write_bytes(b"junction target must remain unopened")

        from tools.ai_harness import mission_workflow

        original_hash = mission_workflow.sha256_file
        original_open = Path.open
        original_is_junction = getattr(Path, "is_junction", None)

        def simulated_junction(path: Path) -> bool:
            if path == alias:
                return True
            if callable(original_is_junction):
                return bool(original_is_junction(path))
            return False

        def forbidden_hash(path: Path, *, max_bytes: int = 1024 * 1024) -> str:
            if path == sentinel or path == alias / "sentinel.bin":
                raise AssertionError("protected sentinel reached the content hasher")
            return original_hash(path, max_bytes=max_bytes)

        def forbidden_open(path: Path, *args: Any, **kwargs: Any):
            if path == sentinel or path == alias / "sentinel.bin":
                raise AssertionError("protected sentinel was opened through a junction")
            return original_open(path, *args, **kwargs)

        with patch.object(Path, "is_junction", simulated_junction, create=True):
            with patch.object(mission_workflow, "sha256_file", side_effect=forbidden_hash):
                with patch.object(Path, "open", forbidden_open):
                    with self.assertRaisesRegex(ValueError, "symlink or junction"):
                        repository_identity(
                            self.root,
                            fingerprint_paths=["allowed/junction/sentinel.bin"],
                        )
                    with self.assertRaisesRegex(ValueError, "symlink or junction"):
                        mission_workflow._hash_relative_file(
                            self.root,
                            "allowed/junction/sentinel.bin",
                            max_bytes=1024,
                        )
                    with self.assertRaisesRegex(ValueError, "symlink or junction"):
                        mission_workflow._declared_output_exists(
                            self.root, "allowed/junction/new-output.json"
                        )

    def test_malformed_cancellation_checkpoint_blocks_result_without_crashing(self) -> None:
        contract = self.make_contract()
        progress = self.initialized(contract)
        progress["cancellation"] = {}

        updated, decision = record_step_result(
            contract,
            progress,
            step_id="inspect",
            attempt_number=1,
            status="VERIFIED",
            evidence_paths=[],
            evidence_root=self.root,
            actual_approval_sha256=self.approval_sha,
            writer_id=WRITER,
            updated_at_utc=NOW,
        )

        self.assertEqual(decision["outcome"], "BLOCKED")
        self.assertTrue(
            any("invalid mission checkpoint schema" in item for item in decision["blockers"])
        )
        self.assertEqual(updated["cancellation"], {})

    def test_checkpoint_evidence_is_rehashed_and_mutation_fails_closed(self) -> None:
        contract = self.make_contract()
        progress = self.initialized(contract)
        progress, _ = self.complete_step(contract, progress, "inspect")
        _write(self.root, "synthetic/inspect.json", b"mutated after capture\n")
        decision = evaluate_checkpoint(
            contract,
            progress,
            evidence_root=self.root,
            actual_approval_sha256=self.approval_sha,
            writer_id=WRITER,
        )
        self.assertEqual(decision["outcome"], "BLOCKED")
        self.assertTrue(any("evidence hash mismatch" in item for item in decision["blockers"]))

    def test_failed_result_evidence_is_immutable_and_freshly_checked(self) -> None:
        contract = self.make_contract()
        progress = self.initialized(contract)
        progress, _ = self.complete_step(contract, progress, "inspect")
        progress, decision = self.complete_step(
            contract, progress, "verify", status="FAILED", reason="synthetic test failure"
        )
        self.assertEqual(decision["outcome"], "FAILED")
        self.assertIn(
            "synthetic/verify.json", {item["path"] for item in progress["evidence_hashes"]}
        )
        _write(self.root, "synthetic/verify.json", b"rewritten failure evidence\n")
        decision = evaluate_checkpoint(
            contract,
            progress,
            evidence_root=self.root,
            actual_approval_sha256=self.approval_sha,
            writer_id=WRITER,
        )
        self.assertEqual(decision["outcome"], "BLOCKED")
        self.assertTrue(any("evidence hash mismatch" in item for item in decision["blockers"]))

    def test_forged_completed_label_is_recomputed_from_steps_and_predicates(self) -> None:
        contract = self.make_contract()
        progress = self.initialized(contract)
        progress["terminal_outcome"] = "COMPLETED"
        decision = evaluate_checkpoint(
            contract,
            progress,
            evidence_root=self.root,
            actual_approval_sha256=self.approval_sha,
            writer_id=WRITER,
        )
        self.assertEqual(decision["outcome"], "BLOCKED")
        self.assertTrue(
            any("does not match revalidated outcome" in item for item in decision["blockers"])
        )

    def test_forged_cancelled_label_requires_approval_and_verified_cleanup(self) -> None:
        contract = self.make_contract()
        progress = self.initialized(contract)
        progress["terminal_outcome"] = "CANCELLED"
        decision = evaluate_checkpoint(
            contract,
            progress,
            evidence_root=self.root,
            actual_approval_sha256=self.approval_sha,
            writer_id=WRITER,
        )
        self.assertEqual(decision["outcome"], "BLOCKED")
        self.assertTrue(
            any("cancellation approval record" in item for item in decision["blockers"])
        )

    def test_attempt_history_cannot_skip_a_prerequisite(self) -> None:
        steps = basic_steps()
        steps.insert(
            2,
            {
                "step_id": "repair",
                "order": 3,
                "depends_on": ["verify", "gate"],
                "operations": ["repair_synthetic_fixture"],
                "owner_approval_required": False,
                "kind": "REPAIR",
                "repair_of": "verify",
                "expected_evidence": ["synthetic/repair.json"],
                "exit_predicates": ["repair_ok"],
            },
        )
        steps[3]["order"] = 4
        steps[3]["depends_on"] = ["verify"]
        steps.insert(
            1,
            {
                "step_id": "gate",
                "order": 2,
                "depends_on": ["inspect"],
                "operations": ["inspect_gate"],
                "owner_approval_required": False,
                "kind": "ACTION",
                "expected_evidence": ["synthetic/gate.json"],
                "exit_predicates": ["gate_ok"],
            },
        )
        steps[2]["retry_evidence"] = ["synthetic/verify-retry.json"]
        for index, step in enumerate(steps, start=1):
            step["order"] = index
        steps[2]["depends_on"] = ["inspect"]
        predicates = basic_predicates() + [
            {"predicate_id": "gate_ok", "kind": "STEP_VERIFIED", "step_id": "gate"},
            {"predicate_id": "repair_ok", "kind": "STEP_VERIFIED", "step_id": "repair"},
        ]
        contract = self.make_contract(steps, predicates)
        progress = self.initialized(contract)
        fake_sha = _write(self.root, "synthetic/verify.json", b"forged failed result\n")
        progress["step_attempts"] = [
            {
                "step_id": "verify",
                "attempt": 1,
                "status": "FAILED",
                "evidence": [{"path": "synthetic/verify.json", "sha256": fake_sha}],
                "repository_identity": contract["mission"]["baseline"],
                "reason": "synthetic forged failure",
                "tests_passed": 0,
                "elapsed_seconds": 0.0,
            }
        ]
        progress["evidence_hashes"] = [{"path": "synthetic/verify.json", "sha256": fake_sha}]
        progress["metrics"]["internal_steps_started"] = 1
        decision = evaluate_checkpoint(
            contract,
            progress,
            evidence_root=self.root,
            actual_approval_sha256=self.approval_sha,
            writer_id=WRITER,
        )
        self.assertEqual(decision["outcome"], "BLOCKED")
        self.assertTrue(any("bypasses scheduled step" in item for item in decision["blockers"]))

    def test_declared_repair_and_verifier_retry_use_fresh_evidence_paths(self) -> None:
        steps = basic_steps()
        steps[1]["retry_evidence"] = ["synthetic/verify-retry.json"]
        steps.insert(
            2,
            {
                "step_id": "repair",
                "order": 3,
                "depends_on": ["verify"],
                "operations": ["repair_synthetic_fixture"],
                "owner_approval_required": False,
                "kind": "REPAIR",
                "repair_of": "verify",
                "expected_evidence": ["synthetic/repair.json"],
                "exit_predicates": ["repair_ok"],
            },
        )
        steps[3]["order"] = 4
        steps[3]["depends_on"] = ["verify"]
        predicates = basic_predicates() + [
            {"predicate_id": "repair_ok", "kind": "STEP_VERIFIED", "step_id": "repair"}
        ]
        contract = self.make_contract(steps, predicates)
        progress = self.initialized(contract)
        progress, _ = self.complete_step(contract, progress, "inspect")
        progress, decision = self.complete_step(
            contract, progress, "verify", status="FAILED", reason="synthetic first failure"
        )
        self.assertEqual(decision["next_step"]["step_id"], "repair")
        progress, decision = self.complete_step(contract, progress, "repair")
        self.assertEqual(decision["next_step"]["step_id"], "verify")
        self.assertEqual(decision["next_step"]["attempt"], 2)
        progress, decision = self.complete_step(contract, progress, "verify", tests_passed=2)
        self.assertEqual(decision["next_step"]["step_id"], "cleanup")
        progress, decision = self.complete_step(contract, progress, "cleanup")
        self.assertEqual(decision["outcome"], "COMPLETED")
        self.assertEqual(progress["metrics"]["automatic_repairs"], 1)
        self.assertIn(
            "synthetic/verify-retry.json", {item["path"] for item in progress["evidence_hashes"]}
        )

    def test_repair_owner_boundary_is_applied_to_repair_candidate(self) -> None:
        steps = basic_steps()
        steps.insert(
            2,
            {
                "step_id": "repair",
                "order": 3,
                "depends_on": ["verify"],
                "operations": ["repair_synthetic_fixture"],
                "owner_approval_required": True,
                "kind": "REPAIR",
                "repair_of": "verify",
                "expected_evidence": ["synthetic/repair.json"],
                "exit_predicates": ["repair_ok"],
            },
        )
        steps[3]["order"] = 4
        steps[3]["depends_on"] = ["verify"]
        steps[1]["retry_evidence"] = ["synthetic/verify-retry.json"]
        predicates = basic_predicates() + [
            {"predicate_id": "repair_ok", "kind": "STEP_VERIFIED", "step_id": "repair"}
        ]
        contract = self.make_contract(steps, predicates)
        progress = self.initialized(contract)
        progress, _ = self.complete_step(contract, progress, "inspect")
        progress, decision = self.complete_step(
            contract, progress, "verify", status="FAILED", reason="synthetic first failure"
        )
        self.assertEqual(decision["outcome"], "BLOCKED")
        self.assertTrue(
            any(
                "repair step repair requires owner approval" in item
                for item in decision["blockers"]
            )
        )

    def test_cancellation_authorization_overrides_prerequisites_only_for_cleanup(self) -> None:
        contract = self.make_contract()
        progress = self.initialized(contract)
        progress, _ = self.complete_step(contract, progress, "inspect")
        approval, digest = self.cancel_approval()
        progress, decision = request_cancellation(
            contract,
            progress,
            owner_approval=approval,
            actual_cancellation_approval_sha256=digest,
            evidence_root=self.root,
            actual_approval_sha256=self.approval_sha,
            writer_id=WRITER,
            updated_at_utc=NOW,
        )
        self.assertEqual(decision["outcome"], "IN_PROGRESS")
        self.assertEqual(decision["next_step"]["step_id"], "cleanup")
        self.assertEqual(progress["metrics"]["cancellation_cleanup_attempts"], 0)
        progress, decision = self.complete_step(contract, progress, "cleanup")
        self.assertEqual(decision["outcome"], "CANCELLED")
        self.assertEqual(progress["terminal_outcome"], "CANCELLED")
        self.assertEqual(progress["metrics"]["cancellation_cleanup_attempts"], 1)

    def test_cancellation_approval_must_match_cleanup_operations(self) -> None:
        contract = self.make_contract()
        progress = self.initialized(contract)
        approval, digest = self.cancel_approval(operations=["run_focused_tests"])
        unchanged, decision = request_cancellation(
            contract,
            progress,
            owner_approval=approval,
            actual_cancellation_approval_sha256=digest,
            evidence_root=self.root,
            actual_approval_sha256=self.approval_sha,
            writer_id=WRITER,
            updated_at_utc=NOW,
        )
        self.assertEqual(decision["outcome"], "BLOCKED")
        self.assertTrue(
            any(
                "exactly match declared cleanup operations" in item for item in decision["blockers"]
            )
        )
        self.assertIsNone(unchanged["cancellation"])

    def test_fractional_cancellation_attempt_index_fails_closed_without_crashing(self) -> None:
        contract = self.make_contract()
        progress = self.initialized(contract)
        approval, digest = self.cancel_approval()
        progress, decision = request_cancellation(
            contract,
            progress,
            owner_approval=approval,
            actual_cancellation_approval_sha256=digest,
            evidence_root=self.root,
            actual_approval_sha256=self.approval_sha,
            writer_id=WRITER,
            updated_at_utc=NOW,
        )
        self.assertEqual(decision["outcome"], "IN_PROGRESS")
        progress["cancellation"]["requested_after_attempts"] = 0.0
        decision = evaluate_checkpoint(
            contract,
            progress,
            evidence_root=self.root,
            actual_approval_sha256=self.approval_sha,
            writer_id=WRITER,
        )
        self.assertEqual(decision["outcome"], "BLOCKED")
        self.assertTrue(
            any(
                "requested_after_attempts must be a non-negative integer" in item
                for item in decision["blockers"]
            )
        )

    def test_exact_wall_clock_cutoff_blocks_next_step_and_persists_resume_time(self) -> None:
        contract = self.make_contract(max_wall_clock_seconds=10)
        progress = self.initialized(contract)
        progress, decision = self.complete_step(contract, progress, "inspect", elapsed_seconds=9.5)
        self.assertEqual(decision["next_step"]["step_id"], "verify")
        progress, decision = resume_checkpoint(
            contract,
            progress,
            evidence_root=self.root,
            actual_approval_sha256=self.approval_sha,
            writer_id=WRITER,
            elapsed_seconds=0.5,
            updated_at_utc=NOW,
        )
        self.assertEqual(decision["outcome"], "FAILED")
        self.assertIsNone(decision["next_step"])
        self.assertEqual(progress["terminal_outcome"], "FAILED")
        self.assertEqual(progress["metrics"]["runtime_seconds"], 10.0)
        self.assertEqual(progress["metrics"]["resume_elapsed_seconds"], 0.5)
        replay = evaluate_checkpoint(
            contract,
            progress,
            evidence_root=self.root,
            actual_approval_sha256=self.approval_sha,
            writer_id=WRITER,
        )
        self.assertEqual(replay["outcome"], "FAILED")
        self.assertEqual(replay["blockers"], decision["blockers"])

    def test_terminal_completion_at_exact_wall_clock_cutoff_is_allowed(self) -> None:
        contract = self.make_contract(max_wall_clock_seconds=10)
        progress = self.initialized(contract)
        progress, _ = self.complete_step(contract, progress, "inspect", elapsed_seconds=2)
        progress, _ = self.complete_step(
            contract, progress, "verify", tests_passed=2, elapsed_seconds=3
        )
        progress, decision = self.complete_step(contract, progress, "cleanup", elapsed_seconds=5)
        self.assertEqual(decision["outcome"], "COMPLETED")
        self.assertEqual(progress["metrics"]["runtime_seconds"], 10.0)
        replay = evaluate_checkpoint(
            contract,
            progress,
            evidence_root=self.root,
            actual_approval_sha256=self.approval_sha,
            writer_id=WRITER,
        )
        self.assertEqual(replay["outcome"], "COMPLETED")

    def test_terminal_cancellation_at_exact_wall_clock_cutoff_is_allowed(self) -> None:
        contract = self.make_contract(max_wall_clock_seconds=10)
        progress = self.initialized(contract)
        progress, _ = self.complete_step(contract, progress, "inspect", elapsed_seconds=2)
        approval, digest = self.cancel_approval()
        progress, decision = request_cancellation(
            contract,
            progress,
            owner_approval=approval,
            actual_cancellation_approval_sha256=digest,
            evidence_root=self.root,
            actual_approval_sha256=self.approval_sha,
            writer_id=WRITER,
            updated_at_utc=NOW,
        )
        self.assertEqual(decision["next_step"]["step_id"], "cleanup")
        progress, decision = self.complete_step(contract, progress, "cleanup", elapsed_seconds=8)
        self.assertEqual(decision["outcome"], "CANCELLED")
        self.assertEqual(progress["metrics"]["runtime_seconds"], 10.0)
        replay = evaluate_checkpoint(
            contract,
            progress,
            evidence_root=self.root,
            actual_approval_sha256=self.approval_sha,
            writer_id=WRITER,
        )
        self.assertEqual(replay["outcome"], "CANCELLED")

    def test_failed_cancellation_cleanup_never_reports_cancelled(self) -> None:
        contract = self.make_contract()
        progress = self.initialized(contract)
        progress, _ = self.complete_step(contract, progress, "inspect")
        approval, digest = self.cancel_approval()
        progress, decision = request_cancellation(
            contract,
            progress,
            owner_approval=approval,
            actual_cancellation_approval_sha256=digest,
            evidence_root=self.root,
            actual_approval_sha256=self.approval_sha,
            writer_id=WRITER,
            updated_at_utc=NOW,
        )
        self.assertEqual(decision["next_step"]["step_id"], "cleanup")
        progress, decision = self.complete_step(
            contract, progress, "cleanup", status="FAILED", reason="synthetic cleanup failure"
        )
        self.assertEqual(decision["outcome"], "FAILED")
        self.assertEqual(progress["terminal_outcome"], "FAILED")
        self.assertEqual(progress["cancellation"]["cleanup_status"], "FAILED")

    def test_no_change_predicate_completes_without_repository_mutation(self) -> None:
        predicates = basic_predicates() + [{"predicate_id": "no_change", "kind": "NO_CHANGE"}]
        contract = self.make_contract(
            predicates=predicates,
            acceptance=["inspect_ok", "verify_ok", "cleanup_ok", "enough_tests", "no_change"],
        )
        progress = self.initialized(contract)
        progress, _ = self.complete_step(contract, progress, "inspect")
        progress, _ = self.complete_step(contract, progress, "verify", tests_passed=2)
        progress, decision = self.complete_step(contract, progress, "cleanup")
        self.assertEqual(decision["outcome"], "COMPLETED")
        self.assertEqual(progress["repository_identity"], contract["mission"]["baseline"])

    def test_malformed_checkpoint_counters_and_unknown_ids_fail_closed(self) -> None:
        contract = self.make_contract()
        progress = self.initialized(contract)
        bad_counter = copy.deepcopy(progress)
        bad_counter["metrics"]["internal_steps_started"] = 1
        decision = evaluate_checkpoint(
            contract,
            bad_counter,
            evidence_root=self.root,
            actual_approval_sha256=self.approval_sha,
            writer_id=WRITER,
        )
        self.assertEqual(decision["outcome"], "BLOCKED")
        self.assertTrue(any("internal_steps_started" in item for item in decision["blockers"]))

        unknown_id = copy.deepcopy(progress)
        unknown_id["step_attempts"] = [
            {"step_id": "unknown", "attempt": 1, "status": "RESERVED", "evidence": []}
        ]
        unknown_id["metrics"]["internal_steps_started"] = 1
        decision = evaluate_checkpoint(
            contract,
            unknown_id,
            evidence_root=self.root,
            actual_approval_sha256=self.approval_sha,
            writer_id=WRITER,
        )
        self.assertEqual(decision["outcome"], "BLOCKED")
        self.assertTrue(any("unknown step_id" in item for item in decision["blockers"]))

        malformed = copy.deepcopy(progress)
        malformed["metrics"]["tests_passed"] = -1
        decision = evaluate_checkpoint(
            contract,
            malformed,
            evidence_root=self.root,
            actual_approval_sha256=self.approval_sha,
            writer_id=WRITER,
        )
        self.assertEqual(decision["outcome"], "BLOCKED")
        self.assertTrue(any("schema" in item for item in decision["blockers"]))

    def test_contract_and_receipt_schemas_accept_current_checkpoint_and_legacy_receipt(
        self,
    ) -> None:
        contract = self.make_contract()
        progress = self.initialized(contract)
        receipt = {
            "task_id": contract["task_id"],
            "verdict": "PASS",
            "commands": [],
            "artifacts": [],
            "claims": [],
            "mission_progress": progress,
        }
        legacy_receipt = {key: value for key, value in receipt.items() if key != "mission_progress"}
        for path, instance in (
            (Path(".ai/harness/task_contract.schema.json"), contract),
            (Path(".ai/harness/evidence_receipt.schema.json"), receipt),
            (Path(".ai/harness/evidence_receipt.schema.json"), legacy_receipt),
        ):
            with self.subTest(path=path.name, has_mission="mission_progress" in instance):
                schema = json.loads(path.read_text(encoding="utf-8"))
                Draft202012Validator.check_schema(schema)
                Draft202012Validator(schema, format_checker=FormatChecker()).validate(instance)

    def test_expiry_validity_uses_workflow_utc_and_blocks_boundary_reservations(self) -> None:
        contract = self.make_contract()
        expiry = "2026-10-10T12:00:10Z"
        contract["mission"]["authorization"]["authorization_expires_at_utc"] = expiry
        before_expiry = datetime.fromisoformat("2026-10-10T12:00:09+00:00")
        at_expiry = datetime.fromisoformat("2026-10-10T12:00:10+00:00")
        after_expiry = datetime.fromisoformat("2026-10-10T12:00:11+00:00")

        with patch("tools.ai_harness.mission_workflow._utc_now", return_value=before_expiry):
            progress, decision = initialize_checkpoint(
                contract,
                evidence_root=self.root,
                actual_approval_sha256=self.approval_sha,
                writer_id=WRITER,
                updated_at_utc=NOW,
            )
        self.assertEqual(decision["outcome"], "IN_PROGRESS")
        self.assertEqual(progress["contract_sha256"], canonical_sha256(contract))

        with patch("tools.ai_harness.mission_workflow._utc_now", return_value=before_expiry):
            before = evaluate_checkpoint(
                contract,
                progress,
                evidence_root=self.root,
                actual_approval_sha256=self.approval_sha,
                writer_id=WRITER,
            )
        self.assertEqual(before["outcome"], "IN_PROGRESS")

        for instant in (at_expiry, after_expiry):
            with self.subTest(instant=instant.isoformat()):
                with patch("tools.ai_harness.mission_workflow._utc_now", return_value=instant):
                    updated, reservation = reserve_step(
                        contract,
                        progress,
                        step_id="inspect",
                        evidence_root=self.root,
                        actual_approval_sha256=self.approval_sha,
                        writer_id=WRITER,
                        reserved_at_utc=NOW,
                    )
                self.assertEqual(reservation["outcome"], "BLOCKED")
                self.assertTrue(
                    any("authorization expired" in item for item in reservation["blockers"])
                )
                self.assertEqual(updated["step_attempts"], [])
                with (
                    patch("tools.ai_harness.mission_workflow._utc_now", return_value=instant),
                    self.assertRaisesRegex(MissionContractError, "authorization expired"),
                ):
                    initialize_checkpoint(
                        contract,
                        evidence_root=self.root,
                        actual_approval_sha256=self.approval_sha,
                        writer_id=WRITER,
                        updated_at_utc=NOW,
                    )

        with patch("tools.ai_harness.mission_workflow._utc_now", return_value=after_expiry):
            resumed, decision = resume_checkpoint(
                contract,
                progress,
                evidence_root=self.root,
                actual_approval_sha256=self.approval_sha,
                writer_id=WRITER,
                elapsed_seconds=0.5,
                updated_at_utc=NOW,
            )
        self.assertEqual(decision["outcome"], "BLOCKED")
        self.assertEqual(resumed["metrics"]["runtime_seconds"], 0.0)
        self.assertEqual(resumed["metrics"]["resume_count"], 0)

    def test_expiry_is_required_for_new_initialization_and_validated_against_approval(self) -> None:
        missing = self.make_contract()
        missing["mission"]["authorization"].pop("authorization_expires_at_utc")
        self.assertEqual(validate_contract(missing), [])  # Legacy contract shape stays readable.
        with (
            patch(
                "tools.ai_harness.mission_workflow._utc_now",
                return_value=datetime.fromisoformat("2026-10-10T12:00:00+00:00"),
            ),
            self.assertRaisesRegex(MissionContractError, "expiry is missing"),
        ):
            initialize_checkpoint(
                missing,
                evidence_root=self.root,
                actual_approval_sha256=self.approval_sha,
                writer_id=WRITER,
                updated_at_utc=NOW,
            )

        legacy_active = self.make_contract()
        with patch(
            "tools.ai_harness.mission_workflow._utc_now",
            return_value=datetime.fromisoformat("2026-10-10T12:00:00+00:00"),
        ):
            legacy_progress = self.initialized(legacy_active)
        legacy_active["mission"]["authorization"].pop("authorization_expires_at_utc")
        legacy_progress["contract_sha256"] = canonical_sha256(legacy_active)
        with patch(
            "tools.ai_harness.mission_workflow._utc_now",
            return_value=datetime.fromisoformat("2026-10-10T12:00:01+00:00"),
        ):
            legacy_decision = evaluate_checkpoint(
                legacy_active,
                legacy_progress,
                evidence_root=self.root,
                actual_approval_sha256=self.approval_sha,
                writer_id=WRITER,
            )
            unchanged, legacy_reservation = reserve_step(
                legacy_active,
                legacy_progress,
                step_id="inspect",
                evidence_root=self.root,
                actual_approval_sha256=self.approval_sha,
                writer_id=WRITER,
                reserved_at_utc=NOW,
            )
        self.assertEqual(legacy_decision["outcome"], "IN_PROGRESS")
        self.assertEqual(legacy_decision["next_step"]["step_id"], "inspect")
        self.assertEqual(legacy_reservation["outcome"], "BLOCKED")
        self.assertEqual(
            unchanged["step_attempts"][-1]["status"],
            "RESERVED",
            "the existing grant continues; the reservation is waiting for its result",
        )
        self.assertFalse(
            any("reauthorization is required" in item for item in legacy_reservation["blockers"])
        )

        malformed = self.make_contract()
        malformed["mission"]["authorization"]["authorization_expires_at_utc"] = "not-a-timestampZ"
        self.assertTrue(
            any("valid UTC timestamp" in error for error in validate_contract(malformed))
        )

        unordered = self.make_contract()
        unordered["mission"]["authorization"]["authorization_expires_at_utc"] = NOW
        self.assertTrue(
            any("later than approved_at_utc" in error for error in validate_contract(unordered))
        )

        changed = self.make_contract()
        original_digest = canonical_sha256(changed)
        changed["mission"]["authorization"]["authorization_expires_at_utc"] = "2099-01-02T00:00:00Z"
        self.assertNotEqual(canonical_sha256(changed), original_digest)

    def test_reserved_result_is_recorded_after_expiry_without_authorizing_next_step(self) -> None:
        contract = self.make_contract()
        contract["mission"]["authorization"]["authorization_expires_at_utc"] = (
            "2026-10-10T12:00:10Z"
        )
        before_expiry = datetime.fromisoformat("2026-10-10T12:00:09+00:00")
        after_expiry = datetime.fromisoformat("2026-10-10T12:00:11+00:00")
        with patch("tools.ai_harness.mission_workflow._utc_now", return_value=before_expiry):
            progress, decision = initialize_checkpoint(
                contract,
                evidence_root=self.root,
                actual_approval_sha256=self.approval_sha,
                writer_id=WRITER,
                updated_at_utc=NOW,
            )
            progress, reservation = reserve_step(
                contract,
                progress,
                step_id="inspect",
                evidence_root=self.root,
                actual_approval_sha256=self.approval_sha,
                writer_id=WRITER,
                reserved_at_utc=NOW,
            )
        self.assertEqual(decision["outcome"], "IN_PROGRESS")
        self.assertEqual(reservation["outcome"], "BLOCKED")
        self.assertEqual(progress["step_attempts"][-1]["status"], "RESERVED")
        evidence_path = contract["mission"]["steps"][0]["expected_evidence"][0]
        _write(self.root, evidence_path, "synthetic result completed after expiry\n")

        with patch("tools.ai_harness.mission_workflow._utc_now", return_value=after_expiry):
            recorded, decision = record_step_result(
                contract,
                progress,
                step_id="inspect",
                attempt_number=1,
                status="VERIFIED",
                evidence_paths=[evidence_path],
                evidence_root=self.root,
                actual_approval_sha256=self.approval_sha,
                writer_id=WRITER,
                updated_at_utc=NOW,
                elapsed_seconds=0.25,
            )
        self.assertEqual(recorded["step_attempts"][-1]["status"], "VERIFIED")
        self.assertEqual(len(recorded["evidence_hashes"]), 1)
        self.assertEqual(decision["outcome"], "BLOCKED")
        self.assertIsNone(decision["next_step"])
        self.assertTrue(any("authorization expired" in item for item in decision["blockers"]))

    def test_legacy_terminal_replay_and_cumulative_runtime_budget_are_preserved(self) -> None:
        legacy = self.make_contract()
        with patch(
            "tools.ai_harness.mission_workflow._utc_now",
            return_value=datetime.fromisoformat("2026-10-10T12:00:00+00:00"),
        ):
            progress = self.initialized(legacy)
            progress, _ = self.complete_step(legacy, progress, "inspect")
            progress, _ = self.complete_step(legacy, progress, "verify", tests_passed=2)
            progress, decision = self.complete_step(legacy, progress, "cleanup")
        self.assertEqual(decision["outcome"], "COMPLETED")

        legacy["mission"]["authorization"].pop("authorization_expires_at_utc")
        progress["contract_sha256"] = canonical_sha256(legacy)
        self.assertEqual(validate_contract(legacy), [])
        with patch(
            "tools.ai_harness.mission_workflow._utc_now",
            return_value=datetime.fromisoformat("2100-01-01T00:00:00+00:00"),
        ):
            replay = evaluate_checkpoint(
                legacy,
                progress,
                evidence_root=self.root,
                actual_approval_sha256=self.approval_sha,
                writer_id=WRITER,
            )
        self.assertEqual(replay["outcome"], "COMPLETED")

        bounded = self.make_contract(max_wall_clock_seconds=10)
        for step in bounded["mission"]["steps"]:
            step["expected_evidence"] = [f"synthetic/runtime/{step['step_id']}.json"]
        bounded["mission"]["authorization"]["authorization_expires_at_utc"] = "2026-10-10T12:00:05Z"
        bounded["mission"]["baseline"] = mission_repository_identity(self.root, bounded)
        with patch(
            "tools.ai_harness.mission_workflow._utc_now",
            return_value=datetime.fromisoformat("2026-10-10T12:00:00+00:00"),
        ):
            timed_progress = self.initialized(bounded)
        with patch(
            "tools.ai_harness.mission_workflow._utc_now",
            return_value=datetime.fromisoformat("2026-10-10T12:00:01+00:00"),
        ):
            timed_progress, decision = resume_checkpoint(
                bounded,
                timed_progress,
                evidence_root=self.root,
                actual_approval_sha256=self.approval_sha,
                writer_id=WRITER,
                elapsed_seconds=6,
                updated_at_utc=NOW,
            )
        self.assertEqual(decision["outcome"], "IN_PROGRESS")
        self.assertEqual(timed_progress["metrics"]["runtime_seconds"], 6)
        with patch(
            "tools.ai_harness.mission_workflow._utc_now",
            return_value=datetime.fromisoformat("2026-10-10T12:00:02+00:00"),
        ):
            timed_progress, decision = resume_checkpoint(
                bounded,
                timed_progress,
                evidence_root=self.root,
                actual_approval_sha256=self.approval_sha,
                writer_id=WRITER,
                elapsed_seconds=4,
                updated_at_utc=NOW,
            )
        self.assertEqual(decision["outcome"], "FAILED")
        self.assertTrue(
            any("cumulative wall-clock budget" in item for item in decision["blockers"])
        )
        self.assertEqual(timed_progress["metrics"]["runtime_seconds"], 10)

    def test_authorized_package_continues_after_repair_review_and_handoff(self) -> None:
        contract = self.pilot_contract(
            mission_id="OV1_CONTINUOUS_EXECUTION_SYNTHETIC_001",
            evidence_prefix="synthetic/continuous-execution",
        )
        mission = contract["mission"]
        mission["forbidden_actions"].extend(["live_trading", "wallet_access", "signing"])
        mission["steps"].extend(
            [
                {
                    "step_id": "review",
                    "order": 5,
                    "depends_on": ["cleanup"],
                    "operations": ["review_change"],
                    "owner_approval_required": False,
                    "kind": "VERIFICATION",
                    "expected_evidence": ["synthetic/continuous-execution/review.json"],
                    "exit_predicates": ["review_ok"],
                },
                {
                    "step_id": "handoff",
                    "order": 6,
                    "depends_on": ["review"],
                    "operations": ["write_handoff"],
                    "owner_approval_required": False,
                    "kind": "ACTION",
                    "expected_evidence": ["synthetic/continuous-execution/handoff.json"],
                    "exit_predicates": ["handoff_ok"],
                },
                {
                    "step_id": "delivery",
                    "order": 7,
                    "depends_on": ["handoff"],
                    "operations": ["write_delivery_receipt"],
                    "owner_approval_required": False,
                    "kind": "ACTION",
                    "expected_evidence": ["synthetic/continuous-execution/delivery.json"],
                    "exit_predicates": ["delivery_ok"],
                },
            ]
        )
        mission["predicates"].extend(
            [
                {"predicate_id": "review_ok", "kind": "STEP_VERIFIED", "step_id": "review"},
                {"predicate_id": "handoff_ok", "kind": "STEP_VERIFIED", "step_id": "handoff"},
                {"predicate_id": "delivery_ok", "kind": "STEP_VERIFIED", "step_id": "delivery"},
            ]
        )
        mission["acceptance_predicates"].extend(["review_ok", "handoff_ok", "delivery_ok"])
        extra_operations = {"review_change", "write_handoff", "write_delivery_receipt"}
        approved_operations = (
            set(mission["authorization"]["approved_operations"]) | extra_operations
        )
        mission["authorization"]["approved_operations"] = sorted(approved_operations)
        mission["authorized_operations"] = sorted(approved_operations)
        mission["baseline"] = mission_repository_identity(self.root, contract)
        self.assertEqual(validate_contract(contract), [])
        self.assertTrue(
            all(not step["owner_approval_required"] for step in mission["steps"]),
            "all synthetic internal steps are covered by the single package grant",
        )
        self.assertFalse(set(mission["authorized_operations"]) & set(mission["forbidden_actions"]))
        self.assertTrue(
            {"place_order", "live_trading", "wallet_access", "signing"}.issubset(
                set(mission["forbidden_actions"])
            )
        )

        frozen_now = datetime.fromisoformat("2026-10-10T12:00:01+00:00")
        with patch("tools.ai_harness.mission_workflow._utc_now", return_value=frozen_now):
            progress = self.initialized(contract)
            progress, decision = self.complete_step(contract, progress, "preflight")
            self.assertEqual(decision["next_step"]["step_id"], "verify")

            progress, decision = self.complete_step(
                contract,
                progress,
                "verify",
                status="FAILED",
                reason="synthetic focused test failure",
            )
            self.assertEqual(decision["outcome"], "IN_PROGRESS")
            self.assertEqual(decision["next_step"]["step_id"], "repair")

            progress, decision = self.complete_step(contract, progress, "repair")
            self.assertEqual(decision["next_step"]["step_id"], "verify")
            self.assertEqual(decision["next_step"]["attempt"], 2)
            progress, decision = self.complete_step(contract, progress, "verify", tests_passed=2)
            self.assertEqual(decision["next_step"]["step_id"], "cleanup")
            progress, decision = self.complete_step(contract, progress, "cleanup")
            self.assertEqual(decision["next_step"]["step_id"], "review")
            progress, decision = self.complete_step(contract, progress, "review")
            self.assertEqual(decision["outcome"], "IN_PROGRESS")
            self.assertEqual(decision["next_step"]["step_id"], "handoff")
            progress, decision = self.complete_step(contract, progress, "handoff")
            self.assertEqual(decision["outcome"], "IN_PROGRESS")
            self.assertEqual(decision["next_step"]["step_id"], "delivery")

            checkpoint = self.root / mission["checkpoint_artifact"]
            progress = self.persist_and_reload(checkpoint, progress)
            progress = record_owner_handoff(progress)
            progress = self.persist_and_reload(checkpoint, progress)
            progress, decision = resume_checkpoint(
                contract,
                progress,
                evidence_root=self.root,
                actual_approval_sha256=self.approval_sha,
                writer_id=WRITER,
                elapsed_seconds=1.25,
                updated_at_utc=NOW,
            )
            self.assertEqual(decision["outcome"], "IN_PROGRESS")
            self.assertEqual(decision["next_step"]["step_id"], "delivery")
            self.assertEqual(progress["metrics"]["owner_handoffs"], 1)
            self.assertEqual(progress["terminal_outcome"], "IN_PROGRESS")

            progress, decision = self.complete_step(contract, progress, "delivery")
            self.assertEqual(decision["outcome"], "COMPLETED")
            self.assertEqual(progress["terminal_outcome"], "COMPLETED")

        unapproved = copy.deepcopy(contract)
        unapproved["mission"]["steps"].append(
            {
                "step_id": "push",
                "order": 8,
                "depends_on": ["delivery"],
                "operations": ["git_push"],
                "owner_approval_required": True,
                "kind": "ACTION",
                "expected_evidence": ["synthetic/continuous-execution/push.json"],
                "exit_predicates": ["push_ok"],
            }
        )
        unapproved["mission"]["predicates"].append(
            {"predicate_id": "push_ok", "kind": "STEP_VERIFIED", "step_id": "push"}
        )
        unapproved["mission"]["acceptance_predicates"].append("push_ok")
        self.assertIn(
            "step push uses an operation outside mission authorization",
            validate_contract(unapproved),
        )

        live_attempt = copy.deepcopy(contract)
        live_attempt["mission"]["authorized_operations"].append("place_order")
        live_attempt["mission"]["authorization"]["approved_operations"].append("place_order")
        self.assertIn(
            "an operation cannot be both authorized and forbidden",
            validate_contract(live_attempt),
        )


if __name__ == "__main__":
    unittest.main()
