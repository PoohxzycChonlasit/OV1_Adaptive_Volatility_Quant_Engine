# OV1 Project Status

- **Status ID:** `OV1-000A_R4_REPAIR_COMPLETE_AWAITING_INDEPENDENT_AUDIT_004`
- **Last update:** 2026-09-26
- **R4 implementation and evidence:** `evidence/OV1-000A-R4_EVIDENCE_RECEIPT.json`
- **Live:** BLOCKED
- **Private/order execution:** NOT IMPLEMENTED
- **Validated profitable strategy:** NONE
- **Owner live authorization:** NOT PRESENT

## Gate status

| Gate | Status | Evidence |
|---|---|---|
| Canonical economic thesis | PASS | Volume I |
| Quant/math specification | PASS as design | Volume II |
| Repository/harness and domain contract repair | R4 REPAIR COMPLETE; awaiting independent audit 004 | R1, R2, R3, and R4 evidence receipts |
| Versioned Deribit truth pack | NOT STARTED | — |
| Causal historical data pipeline | NOT STARTED | — |
| Executable surface/Q | NOT IMPLEMENTED | — |
| Physical P forecast | BASELINES ONLY / NOT VALIDATED | EWMA helper only |
| Cost/fill model | NOT IMPLEMENTED | Fill provenance contract only; no simulator |
| Strategy tournament | NOT STARTED | — |
| Bankroll/risk empirical calibration | NOT STARTED | Risk authority contract only; loss inputs uncalibrated |
| Hedge optimizer | NOT IMPLEMENTED | — |
| Settlement/accounting reconciliation | SCAFFOLD ONLY | — |
| Paper runtime | TEMPLATE ONLY | — |
| Shadow validation | NOT STARTED | — |
| Tiny-live eligibility | BLOCKED | — |
| Scaled production | BLOCKED | — |

## Current critical path

1. `OV1-000A-INDEPENDENT-AUDIT-004` — independently verify the exact `Decimal` risk quantity, decimal-string serialization/schema, output-risk invariant, R3 arithmetic regression, evidence, and live-safety boundary. Do not declare OV1-000A closed before that audit.
2. `OV1-000B_VERSIONED_DERIBIT_MARKET_ACCOUNT_FEE_SETTLEMENT_TRUTH_PACK` — freeze Deribit BTC option facts from versioned primary sources after independent closure of OV1-000A.
3. `OV1-000C` research governance + trial ledger implementation.
4. `OV1-000D` causal raw market capture + normalization.
5. `OV1-000E` executable surface/Q + physical P baseline contract.
6. `OV1-000F` cost/fill/hedge simulation.
7. `OV1-000G` bankroll/treasury/risk-of-ruin calibration.

## Repair boundaries

- The manifest covers explicitly scoped Git-index artifacts; local secrets, environments, generated context, build/cache outputs, itself, and evidence receipt JSON are excluded as documented in `AI_HARNESS.md`.
- Risk authorization parses finite `Decimal`, integer, and float inputs into a bounded supported domain and compares exact rational products for `risk_capital × final_fraction` and `quantity × realistic_loss_per_unit`. It does not use ambient Decimal context or float intermediates for authorization.
- A permitted `RiskDecision.quantity` remains the exact authorized `Decimal` and serializes as an exact decimal string. No quantity conversion occurs after authorization. A future venue boundary must ensure `venue_quantized_order_quantity <= risk_authorized_quantity`; minimum-size infeasibility remains zero quantity.
- Unsupported, malformed, nonfinite, or unsafe numeric inputs fail closed with `NO_TRADE` and zero quantity. Computational numeric bounds are not economic calibration.
- Fill records require matched execution provenance with a source timestamp no later than the fill. JSON Schema validates structural shape; Python domain validation enforces cross-field time ordering. No simulator or private execution route was added.
- R1 and R2 remain unchanged. R3 preserves exact risk arithmetic; R4 explicitly supersedes R3's inaccurate claim that the public returned quantity cannot exceed exact authorization.

## What must not happen yet

- no real orders;
- no private execution adapter;
- no risk percentages invented per tier;
- no claim of strategy profitability;
- no expanding to multiple venues before Deribit BTC complete-loop evidence.
