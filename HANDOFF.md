# Current Handoff

## Task / verdict

`OV1-000A-R4_EXACT_QUANTITY_OUTPUT_AND_NUMERIC_BOUNDARY_CLOSURE` — bounded repair and requested verification passed. Status is `OV1-000A_R4_REPAIR_COMPLETE_AWAITING_INDEPENDENT_AUDIT_004`; the independent reviewer owns gate closure.

## What actually changed

- `RiskDecision.quantity` is now an exact `Decimal` passed directly from Risk Authority. The post-authorization float conversion and its `Decimal(str(float))` guard have been removed.
- `RiskDecision.to_dict()` emits quantity as exact decimal text. The Draft 2020-12 schema validates nonnegative decimal strings and requires positive quantity for permitted decisions and canonical `"0"` for rejected decisions.
- Added exact regressions for the Audit-003 `0.1` reproducer, required decimal and numeric-boundary values, float-adjacent inputs, exact returned risk, monotonicity, 512 generated quantities, and JSON round-trips.
- Documented the future execution invariant `venue_quantized_order_quantity <= risk_authorized_quantity`. No venue conversion or lot-size policy exists in this task.
- R1, R2, and R3 receipts remain unchanged. R4 explicitly supersedes R3's inaccurate claim that the returned float quantity could never exceed exact authorization.

## Evidence / commands run

See `evidence/OV1-000A-R4_EVIDENCE_RECEIPT.json` for starting and commit semantics, call-site and conversion audit, exact boundary results, generated matrix, R3 regression, schema and serialization results, full tool runs, manifest, security/live checks, and parent-repository isolation.

The independent direct matrix passed 524 permitted quantities (six required decimals, numeric and float-adjacent boundaries, and 512 deterministic generated supported decimals), plus one over-budget rejection. Exact quantity and returned-risk violation count was zero; maximum conservative downward difference was zero because no conversion occurs.

## Files changed

- `AI_HARNESS.md`
- `HANDOFF.md`
- `MANIFEST_SHA256.json`
- `PROJECT_STATUS.md`
- `schemas/domain_contracts.schema.json`
- `src/ov1/domain/models.py`
- `src/ov1/risk/authority.py`
- `tests/test_domain_contracts.py`
- `tests/test_json_schema_validation.py`
- `tests/test_risk_numeric_contract.py`
- `evidence/OV1-000A-R4_EVIDENCE_RECEIPT.json`

## Runtime/live state

Live trading remains OFF, owner live authorization is absent, Deribit environment is `test`, and no promotion receipt or credentials are present. The live gate remains blocked, the private execution adapter remains unimplemented, and the public Deribit client rejected a private method without network access. No live test or order was run.

## Known limitations / blockers

- OV1-000A is not independently closed. Audit 004 must verify this repair before any move to OV1-000B.
- Exact Decimal authorization still depends on realistic loss-per-unit input; that input is not empirically calibrated.
- Market/account truth collection, executable fill simulation, validated strategy evidence, and live execution remain out of scope and unimplemented.

## Exact next bounded task

`OV1-000A-INDEPENDENT-AUDIT-004` — independently verify exact quantity output, decimal-string schema/serialization, returned-risk bound, R3 arithmetic, foundation regressions, evidence, live-safety boundary, manifest, and unchanged parent repository.

## Clean-tree / commit state

The implementation, documentation, status/handoff, and regenerated manifest are in the implementation commit. The R4 evidence receipt is in a separate evidence-only follow-up commit. The receipt records its parent and implementation HEAD but omits its own ending hash to avoid self-reference. The final worktree was verified clean after the receipt commit; the final HEAD hash is reported in the completion summary. No push was performed.
