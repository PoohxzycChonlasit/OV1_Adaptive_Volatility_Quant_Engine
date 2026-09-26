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
3. Pick exactly one task from the critical path.
4. Select a primary skill and optionally one reviewer skill.
5. State objective/scope/risks/verification before code.
6. Make the smallest architecture-safe change.
7. Verify with tests + evidence.
8. Write/update evidence receipt.
9. Update status only when evidence changes state.
10. Produce a handoff packet.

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
