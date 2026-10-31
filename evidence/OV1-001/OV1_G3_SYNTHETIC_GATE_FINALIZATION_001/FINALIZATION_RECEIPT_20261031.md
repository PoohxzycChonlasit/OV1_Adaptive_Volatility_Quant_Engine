# OV1 G3 synthetic gate finalization

**Mission:** `OV1_G3_SYNTHETIC_GATE_FINALIZATION_001`
**Checked:** 2026-10-31 04:40:31 UTC
**Disposition:** `SYNTHETIC_GATE_FINALIZED`; incident remains `INCIDENT_SCOPE_UNRESOLVED`

## Checkpoint and authorization

- Branch: `task/ov1-g3-execution-first-20261029`.
- Intake local HEAD, tracking ref, and live remote ref matched at `737253ef6561338d327c4a88b5da7ceb004f2758`.
- Intake diff was limited to the previously reviewed G3 implementation and its focused test file. No competing Git writer was observed; the only Git processes were filesystem-monitor daemons, and only this worktree was attached to the task branch.
- The owner explicitly acknowledged the unresolved incident and authorized exact staging, commit, and a non-force push to the existing task branch.

## Synthetic gate result

- Preserved the reviewed changes in `tools/research/ov1_g3_two_leg_straddle_feasibility.py` and `tests/test_g3_two_leg_straddle_feasibility.py`.
- Reused the existing G3 Decimal fee/risk calculation, causal replay and quote/depth contracts, normalized market-state structures, and provenance/trust-domain types. No real-data admission path or second governance framework was added.
- Synthetic admission fixtures cover causal availability, late or stale observations, missing index/future state, invalid or mismatched instruments, book-sequence gaps, and invalid provenance/source-rights admission. Invalid observations fail closed. A valid synthetic case reaches the existing calculation, while `accepted_economic_evidence` remains false.
- Focused command: `& { $env:PYTHONPATH = 'src;.'; pytest -q -o addopts='' tests/test_g3_two_leg_straddle_feasibility.py }`.
- Result: **34 passed in 1.84 seconds**. No real-capture, replay, execution-economics, broad regression, or protected-data test was run for this finalization.
- This is synthetic contract verification only. It establishes neither observed-market feasibility nor Alpha. G3 remains `DATA_BLOCKED`; M04 remains closed; strategy and shared risk limits are unchanged.

## Incident record

- **VERIFIED from the bounded test-code and prior execution-log review:** `tests/test_execution_economics.py` defines the `public_pilot_r2` path as its default replay input; `_final_replay()` passes it to `VerifiedReplaySession.from_directory`. Prior mission logs record execution of that test module and replay-spool materialization. Those results are excluded from G3 acceptance.
- The previously identified replay-cache destination is `evidence/OV1-000D/public_pilot_r2/.ov1-replay-spools`. It was not opened, modified, or deleted during this finalization. Existing incident/cache evidence is preserved.
- **UNKNOWN:** M033/OOS access cannot be independently ruled out from the bounded logs available; no OS-level file-access audit was available. The incident remains `INCIDENT_SCOPE_UNRESOLVED` and is not declared resolved.
- No new raw historical data was read during this finalization. Only the explicitly authorized synthetic G3 test module was executed.

## Delivery and next experiment

- The only paths authorized for staging are the two reviewed G3 files, this receipt, and `HANDOFF.md`. No status, strategy, risk, M04, raw-data, or cache file is included.
- Delivery is limited to a normal commit and non-force push on the existing task branch. No PR, merge, deployment, market-data request, trading operation, or Alpha claim is authorized or implied.
- One next product experiment: preregister a new short-window BTC_USDC call/put entry observation with written source-rights clearance and a separate observation-specific acquisition grant; require a fresh initial book snapshot and apply the same causal filters and shared 5 USDC Decimal risk check. Do not reopen or backfill M04/Nov 2.
