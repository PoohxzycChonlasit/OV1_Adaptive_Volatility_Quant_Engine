# OV1 AI Harness

## Fast context in 90 seconds

**System:** personal options-volatility quant engine.  
**Initial market:** BTC linear USDC options on Deribit.  
**Horizon:** intraday → ~7D.  
**Objective:** positive *executable* expected value and sustainable compounding after all real costs/risk.  
**Current authority:** research/template; live trading blocked.  
**Core model:** causal market truth → executable surface/Q → physical P → candidate structures → executable edge → uncertainty → portfolio/bankroll risk → order quantity or abstain.  
**Core safety:** evidence-first, replay-first, fail-closed, no forced trade, no naked short-vol initially, no LLM live override.

## Read map

| Need | Read |
|---|---|
| Why/what are we building? | `docs/canonical/VOLUME_I_CANONICAL_THESIS.md` |
| Math/model details | `docs/canonical/VOLUME_II_QUANTITATIVE_MATHEMATICS.md` |
| Software boundaries | `docs/engineering/VOLUME_III_SOFTWARE_ARCHITECTURE.md` |
| Research/OOS rules | `docs/research/VOLUME_IV_RESEARCH_VALIDATION_PROTOCOL.md` |
| Runtime/live ops | `docs/ops/VOLUME_V_OPERATIONS_RUNBOOK.md` |
| Current blockers | `PROJECT_STATUS.md` |
| Which specialist role? | `SKILLS.md` |
| How to hand off | `.ai/prompts/HANDOFF_TEMPLATE.md` |

## Agentic work loop

1. Run `python tools/ai_harness/preflight.py`.
2. Read the generated `.ai/generated/CONTEXT_PACK.md` or regenerate it.
3. Pick one bounded owner-authorized work package from the critical path. Treat implementation, focused verification, in-scope repairs, review, evidence, and handoff as internal steps when the package covers them.
4. Select a primary skill and optionally one reviewer skill.
5. State objective/scope/risks/verification before code.
6. Make the smallest architecture-safe change.
7. Run focused tests. Repair ordinary in-scope failures within the approved budget, then rerun only affected verification.
8. Write/update evidence receipt.
9. Update status only when evidence changes state.
10. Produce the final handoff after verified completion or a genuine blocker. If an authorized step remains, the handoff is a checkpoint and work continues.

## One-mission continuation and resume

Use one mission contract for one owner-approved work package; do not generate a separate contract for each ordinary internal step. The package must name all authorized operations. Set a step's owner-approval flag to false when that operation is already covered by the package, and true only at a real owner-only boundary. Keep Git stage, commit, push, PR, merge, and deploy as distinct operations that require their own explicit grant.

For a task that has one owner approval and several internal steps, use the optional `mission` object in the existing task contract and record progress in `mission_progress` inside the existing evidence receipt. The mission contract fixes the approval identity and source hash, authorized and forbidden operations, single writer, ordered steps and dependencies, measurable predicates, budgets, checkpoint path, cleanup step, and stop conditions. It does not create another orchestration framework or state store.

Every new mission authorization must include an explicit owner-approved `authorization_expires_at_utc` UTC timestamp ending in `Z` and later than `approved_at_utc`; the workflow invents no default TTL. It checks its own current UTC time, and `now >= expiry` blocks initialization or any further step reservation. A consumed reservation may still record its result after expiry, but that result cannot authorize another step. Cumulative `elapsed_seconds` remains a runtime-budget measure and is not an authorization clock. Historical contracts without expiry remain readable for terminal replay. A previously initialized, authorized legacy mission with no expiry may continue only when its unchanged contract and approval hashes, repository identity, branch, HEAD/worktree fingerprint, evidence, single writer, and remaining budgets all validate; do not require reauthorization solely because that legacy field is absent. New missions still require an explicit expiry. The contract hash binds any expiry field to the checkpoint, while independent human verification of approval provenance remains required.

Use `tools/ai_harness/mission_workflow.py` to validate a contract and evaluate or update a checkpoint. The helper is a deterministic guard, not an executor: it cannot authenticate the owner or run a step. It reads approval and evidence files under the repository root, computes their hashes itself, rechecks them on resume, and replays recorded attempts against the contract before authorizing more work. Approval provenance still requires independent human verification. Declared evidence outputs must be absent when a mission starts; record them only after a reservation. Retryable steps must declare separate `retry_evidence` paths. Git-visible source fingerprints include staged, unstaged, and non-ignored untracked paths and are bounded to 2,048 changed files and 128 MiB; the checkpoint and declared evidence outputs are excluded from that fingerprint because their contents are separately validated. Ignored files are outside the fingerprint.

Before a step starts, save its `RESERVED` attempt in the existing receipt. A temporary `BLOCKED` result while that reservation awaits its operation result is an internal checkpoint, not a request for owner input; record the result and continue in the same package. If a process actually stops after reservation and before a result is recorded, the attempt is consumed; do not rerun it or infer its result. On resume, require matching repository root, branch, checkpoint HEAD and worktree fingerprint, contract hash, approval provenance hash, recorded evidence hashes, cumulative budgets, and single-writer identity. Reuse only hash-matching evidence. Continue without another owner prompt to a predeclared step within scope whose dependencies and exit predicates pass.

For any verification that may expose an in-scope defect, predeclare a repair step under the same grant and within the repair budget, with fresh evidence paths for retries. A failed verification with an eligible repair step schedules that repair and the affected verification again; it is not terminal. Without an authorized repair path or after budget exhaustion, `FAILED` is terminal. Treat review as a verification step: remediate covered findings, rerun affected checks, and continue. Treat a handoff as a checkpoint; it does not end the package while an authorized step remains.

Use `COMPLETED` only after every required step and acceptance predicate is revalidated from the checkpoint and current files. `TEST_PASSED` and `FIX_VERIFIED` remain step evidence, not mission completion. Use `BLOCKED` for a genuine owner-only boundary, missing dependency, or invariant mismatch; use `FAILED` for an unrepairable required verification or exhausted budgets; use `CANCELLED` only after a separate cancellation approval whose retained provenance exactly authorizes the declared cleanup operations, evidence preservation, and verified cleanup. That cleanup approval may bypass ordinary prerequisites only for the declared cleanup step; it does not override the mission's cumulative step, time, or single-attempt cleanup budgets. A `NO_CHANGE` predicate supports a verified no-op without a commit. Record handoffs, resumes, repairs, cleanup attempts, elapsed time, tests, and unknown token/owner-attention metrics in the receipt; never infer a productivity gain from these counts alone.

## Agent routing

```text
architecture / boundaries         → system-architecture
pricing / IV / Greeks             → quant-pricing
surface / risk-neutral Q          → volatility-surface
physical forecast P               → physical-distribution
bankroll / CVaR / ruin            → bankroll-risk
Deribit data/API truth            → deribit-market-truth
fills / slippage / execution      → execution-simulation
hedging                           → hedge-optimization
research trials/OOS               → research-governance
runtime/orders/restart            → runtime-safety
settlement/ledger                 → settlement-accounting
replay/evidence                   → evidence-replay
security/secrets                  → security-secrets
CI/tests                          → testing-verification
multi-agent workflow              → agentic-engineering
incidents                         → incident-response
handoff/docs                      → docs-handoff
```

## Safety routing

Any task involving real-money order placement, live authorization, kill-switch changes, margin-mode changes, or secret permissions must stop at a promotion/owner-authorization boundary unless the exact approved package is present.

## Context pack

Generate:

```bash
python tools/ai_harness/build_context_pack.py
```

The pack intentionally summarizes references; canonical source files remain authoritative.

## Integrity manifest

`MANIFEST_SHA256.json` covers files in the Git index, hashing their current worktree bytes. Stage new repository files before generating or verifying it; the verifier reports non-ignored untracked files so they cannot be omitted silently. It reports expected files, missing manifest entries, unexpected entries, missing worktree files, and SHA-256 mismatches.

The scope excludes the manifest itself, local `.env` files except `.env.example`, `.ai/generated/` context, virtual environments, caches, build outputs, and `evidence/*_EVIDENCE_RECEIPT.json`. Receipts report the manifest result, so excluding all receipt JSON avoids a circular hash dependency. Other tracked docs and evidence artifacts, including the canonical owner documents and parent status snapshot, are included.

```powershell
python tools/ai_harness/manifest.py generate
python tools/ai_harness/manifest.py verify
```

## Domain validation boundary

Identifier strings must contain at least one character outside the project whitespace set: U+0009–U+000D, U+001C–U+0020, U+0085, U+00A0, U+1680, U+2000–U+200A, U+2028–U+2029, U+202F, U+205F, or U+3000. The Python domain models and Draft 2020-12 schemas encode this same fixed set.

JSON Schema provides structural validation. Cross-field semantic checks remain in the Python domain model; in particular, `FillPriceSource.observed_at` must be no later than `Fill.timestamp`. A schema-valid document must pass the domain model before it is treated as a valid Fill.

Risk Authority accepts finite `int`, `float`, and `Decimal` inputs, interpreting input floats through their shortest decimal string. It compares exact rational products and does not use the ambient Decimal context or float arithmetic for authorization. A permitted `RiskDecision.quantity` remains an exact `Decimal`; `RiskDecision.to_dict()` serializes it as an exact decimal string because JSON numbers cannot preserve every decimal quantity through binary-float consumers. To bound representation and conversion costs, a nonzero input may contain at most 256 significant decimal digits, have a base-10 exponent with absolute value at most 1,000, and have an adjusted exponent from -307 through 307; integer inputs are limited to the same coefficient bound. Values outside that computational domain return `NUMERIC_RANGE_EXCEEDED` and zero quantity. These limits are not bankroll or strategy calibration. Any future execution boundary must quantize an order downward and prove `venue_quantized_order_quantity <= risk_authorized_quantity`; minimum-size infeasibility remains zero quantity. No venue lot-size rule is defined here.
