# Task Template

**Task ID:**

## Objective

## Why it matters

## In scope

## Out of scope

## Risks / failure modes

## Read first

## Deliverables

## Verification

## Success criteria

## Safety invariants

Live remains disabled unless this task is an explicitly owner-authorized promotion task.

## Continuous execution

Treat one bounded owner-approved package as the unit of work. Put its foreseeable implementation, focused verification, in-scope repair budget, review, evidence, handoff, and any separately authorized Git operations under one task/mission contract. Do not create approval contracts for individual internal steps.

An initial failed local test is repair work when the failure is within the approved scope and repair budget. Predeclare a REPAIR step for each relevant verification, mark it non-owner-only when the same owner grant covers it, use fresh retry evidence, and rerun only affected checks. Treat review the same way: remediate covered findings and continue. A handoff records a checkpoint; continue while the contract has a preauthorized next step.

Stage, commit, push, PR creation, merge, and deploy are distinct operations. List and execute only the operations explicitly granted. For new missions, include the owner-approved expiry in the same grant; do not request a separate confirmation for each step. Honor an explicit expiry and stop at it.

## Optional one-mission execution contract

Use this section when one owner approval is intended to authorize several bounded internal steps. Keep one mission contract inside this task; do not create a separate orchestration state store or a new contract for each step.

- Mission ID and objective:
- Baseline repository root, branch, HEAD, and Git-visible worktree fingerprint:
- Approval identity, approval ID/time/expiry, source reference/path, source SHA-256, and approved operations:
- Authorized operations (must be a subset of approved operations):
- Forbidden actions:
- Single writer:
- Ordered steps (ID, kind, dependencies, operations, owner-only flag, expected evidence, retry evidence for repeated attempts, exit-predicate IDs). Mark covered internal steps non-owner-only and include in-scope repair steps:
- Acceptance-predicate IDs:
- Budgets (wall-clock seconds, internal steps, automatic repairs, cancellation cleanup attempts = 1, heavy concurrency = 1):
- Checkpoint artifact in the existing evidence receipt:
- Resume preconditions: same repository, branch, checkpoint HEAD/worktree fingerprint, contract hash, approval-source hash, evidence hashes, remaining cumulative budgets, and single writer:
- Stop conditions and owner-only escalation points:
- Declared cleanup step and exact cleanup operations for a separately approved cancellation:

Before launching a step, validate the contract and persist its reservation in the evidence receipt. A reserved attempt without a recorded result is consumed and must never be replayed. A scheduler BLOCKED result while a reservation awaits its result is an internal checkpoint, not an owner approval request. After a result, continue to the next predeclared step whose dependencies and operations are valid. Do not ask the owner for routine progression or expand scope to use remaining time.

The mission helper reads and hashes approval/evidence files under the repository root, validates checkpoint structure and derived counters, replays attempt history against the scheduler, and checks identity, dependencies, budgets, and predicates. Declared evidence outputs must be absent at mission start; retries use separate predeclared evidence paths. The helper does not authenticate the human approval source or execute work. Verify approval provenance independently. A cancellation requires separate retained owner approval with exactly the cleanup step's operations; only that cleanup step may bypass its prerequisites, within the step/time budgets and one-attempt cleanup cap. `COMPLETED` requires all required steps and acceptance predicates to pass current revalidation; a passing test or verified fix alone is not a terminal mission result. Use `BLOCKED`, `FAILED`, or `CANCELLED` with preserved evidence and cleanup status when applicable.
