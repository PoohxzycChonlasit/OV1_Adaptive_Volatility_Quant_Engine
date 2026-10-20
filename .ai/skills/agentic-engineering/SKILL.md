# Skill — Agentic Engineering

## Use this skill for

multi-AI work routing, bounded autonomous loops, clean handoffs.

## Read first

1. `AGENTS.md`
2. `AI_HARNESS.md`
3. `PROJECT_STATUS.md`
4. relevant sections of Volume I/II
5. task-specific code/evidence

## Operating rule

One primary worker per bounded owner-authorized work package; avoid conflicting parallel edits. Keep heavy concurrency bounded. Continue its authorized implementation, tests, ordinary in-scope repairs, review, evidence, and explicitly granted delivery steps through verified completion. Do not request approval again for a step already covered by the package.

## Required task opening

State objective, why it matters, scope, out-of-scope, risks, verification, deliverables, and success criteria before implementation.

## Evidence requirements

- cite exact code/tests/artifacts or primary-source URL for factual claims;
- record commands actually run;
- distinguish implemented behavior from intended behavior;
- never infer live readiness from unit tests alone.

## Handoff

Treat the handoff as a checkpoint, not a stop while a preauthorized next step remains.

Use `.ai/prompts/HANDOFF_TEMPLATE.md` and identify remaining blockers explicitly.

## One-mission continuation

Use one contract for one owner-approved work package. Do not create separate contracts for ordinary internal steps. Include an in-scope repair step after each verification that may expose a repairable defect, and continue through review and handoff when the owner grant covers those steps.

When one owner authorization covers multiple internal steps, extend the existing task contract with its optional `mission` object and checkpoint through `mission_progress` in the existing receipt. Keep one writer and use predeclared ordered steps, dependencies, operations, acceptance predicates, and cumulative time/step/repair budgets. Do not prompt the owner for routine progression or expand scope to consume unused budget.

Use `tools/ai_harness/mission_workflow.py` for deterministic contract and checkpoint checks. It hashes approval and evidence files from the repository itself, rechecks them on every checkpoint, and replays attempt history against the same scheduler; it does not authenticate the owner or execute an operation. Independently verify approval provenance. Declared evidence outputs must be absent at mission start, and repeated verifier/repair attempts need separate declared `retry_evidence` paths. Persist each step reservation before launch. A reservation without a recorded result is consumed and cannot be replayed. On resume, fail closed on repository, branch, HEAD/worktree, contract, approval, evidence, budget, or writer mismatch. Continue only to an already authorized step.

Whole-mission completion requires all required step and acceptance predicates to pass again against current evidence. A test result or verified fix is not itself completion. Record `BLOCKED`, `FAILED`, and `CANCELLED` distinctly; cancellation requires a separately retained owner approval that exactly names the declared cleanup operations, preserved evidence, and verified declared cleanup. Only that cleanup step may bypass its ordinary prerequisites, and it remains inside the mission's step/time limits and one-attempt cleanup cap. A valid no-change outcome may complete without a commit.
