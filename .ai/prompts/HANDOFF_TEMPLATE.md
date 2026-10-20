# Handoff Template

## Task / verdict

## What actually changed

## Evidence / commands run

## Files changed

## Runtime/live state

## Known limitations / blockers

## Next authorized action / successor task

A handoff records a checkpoint. If the mission lists a preauthorized next step and its preconditions pass, continue it without a new approval prompt. Name a separate successor task only when the current package is complete or genuinely blocked and that task is not already covered.

## Clean-tree / commit state

- Branch, HEAD, commit, and clean-tree verification:

## Mission checkpoint (when applicable)

- Mission ID and terminal outcome (`IN_PROGRESS`, `COMPLETED`, `BLOCKED`, `FAILED`, or `CANCELLED`):
- Contract SHA-256 and approval-provenance SHA-256:
- Checkpoint repository root, branch, HEAD, and Git-visible worktree fingerprint:
- Verified step attempts and evidence hashes:
- Reserved/consumed attempts without results (do not replay):
- Next preauthorized step, if any:
- Remaining cumulative wall-clock, internal-step, and repair budgets:
- Active blockers, stop conditions, and owner-only boundaries:
- Metrics: steps started/completed, owner/unexpected handoffs, resumes, repairs, cancellation cleanup attempts, runtime (including resume elapsed), tests passed, token usage, owner attention:

Reference `mission_progress` in the existing evidence receipt. Preserve failed attempts and evidence. A checkpoint is resumable only after repository, branch, HEAD/worktree, contract, approval source, evidence, budgets, and single-writer identity all match. The workflow validator records a hash binding; it does not authenticate an owner or infer missing evidence.
