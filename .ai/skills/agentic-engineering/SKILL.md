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

One primary worker per bounded task; avoid conflicting parallel edits. Keep heavy concurrency bounded.

## Required task opening

State objective, why it matters, scope, out-of-scope, risks, verification, deliverables, and success criteria before implementation.

## Evidence requirements

- cite exact code/tests/artifacts or primary-source URL for factual claims;
- record commands actually run;
- distinguish implemented behavior from intended behavior;
- never infer live readiness from unit tests alone.

## Handoff

Use `.ai/prompts/HANDOFF_TEMPLATE.md` and identify remaining blockers explicitly.
