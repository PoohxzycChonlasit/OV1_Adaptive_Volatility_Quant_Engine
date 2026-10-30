# OV1 Project Status

## G3 Nov 2 entry feasibility preflight — 2026-10-30 14:34 UTC

The fixed `2026-11-02T12:00:00Z` observation remains in the future. Preflight disposition is
`BLOCKED`: Tardis access for Nov 2 is not verified, and the documented raw replay route requires
at least 72 requests to guarantee L2 initialization from 00:00 UTC, above the mission's 60-request
cap. No Tardis API or market-data request was made and no observation was selected. The existing
Tardis written response confirms private local research rights and BTC_USDC-25DEC26 option/future
channel coverage; it does not grant API access. The shared-risk Decimal model was verified with 33
focused tests. This is not an entry-affordability or data-integrity verdict. Receipt:
`evidence/OV1-001/OV1_G3_NOV02_ENTRY_FEASIBILITY_001/PREFLIGHT_DISPOSITION_20261030.md`.
G1/G2 remain CLOSED, G3 DATA_BLOCKED, G4 NOT AUTHORIZED; M04 v1 is unchanged and closed.

## G3 minimum forecast edge hurdle — 2026-10-30 08:01 UTC

An additive Decimal-only derivation maps the accepted 84-point, five-candidate Black-76 cost
matrix to Q expected gross payoff, entry-only break-even P gross payoff, and P-over-Q hurdle.
The base stress remains the existing 12.5% entry-fee cap, one mandatory adverse tick per leg,
zero additional slippage ticks, and one illustrative 0.50 USDC reserve included only in risk
load. Median P-over-Q hurdles range from 0.1125 USDC for either fixed 5%-OTM single to 1.1316
USDC for the ATM straddle; the ATM call/put median is 0.5658 USDC. Across the full base grid the
median relative hurdle is 15.14% for ATM structures, and is much larger for OTM structures when
Q gross payoff approaches zero. Six fee/slippage settings preserve the existing 12.5%-cap and
3 bp forward-proxy cases with 0/1/5 additional ticks per leg.

All modeled Q net P&L rows are negative after entry costs. This is a theoretical cost hurdle, not
a physical P forecast, quote, executable-market result, or Alpha. Affordability counts remain
the accepted prior result; no affordability screen was rerun. Exit and settlement fees and other
unmodeled costs remain omitted, so P hurdles are lower bounds. Receipt, model, and focused tests
are in `evidence/OV1-001/OV1_G3_MINIMUM_FORECAST_EDGE_HURDLE_001/`,
`tools/research/ov1_g3_minimum_forecast_edge_hurdle.py`, and
`tests/test_g3_minimum_forecast_edge_hurdle.py`.
Focused verification: 23 tests passed, including direct lognormal payoff integration and the
existing Black-76 suite. G1/G2 remain CLOSED, G3 DATA_BLOCKED, G4 NOT AUTHORIZED, and M04 v1
remains `CLOSED — ORIGIN_MISSED_DATA_BLOCKED`.

## G3 capital-constrained options research — 2026-10-30 01:17 UTC

An additive theoretical Black-76 affordability screen covers 84 declared forward/IV/expiry
points and the ATM straddle, ATM call/put, and fixed 5%-OTM call/put. It uses a hypothetical
100 USDC NAV, the existing shared 5% / 5 USDC risk cap, 0.01 contract per long leg, one shared
0.50 USDC illustrative reserve, upward tick rounding, one mandatory adverse tick per leg, and
the published 12.5% premium fee cap as the conservative entry-fee bound when index inputs are
absent. At the base cost stress, the straddle fits 25/84 points; each ATM single fits 43/84;
each fixed OTM single fits 84/84. These are theoretical scenarios, not market quotes, observed
feasibility, or expectancy. OTM candidates' lower modeled costs can come with very low Q
probability of clearing entry break-even.

The primary recommendation is `PARK_BOTH_PENDING_MARKET_EVIDENCE`. The $100 hypothetical
USDC scenario can support the minimum ATM straddle only for a subset of the declared price/IV/
expiry grid. Actual USDC NAV, executable quotes, liquidity, execution, and P/Q expectancy remain
unknown. No market data, account/wallet, orders, protected M033/OOS, or trading runtime was
accessed or changed. M04 v1 remains `CLOSED — ORIGIN_MISSED_DATA_BLOCKED`; G1/G2 remain CLOSED,
G3 remains `DATA_BLOCKED`, and G4 remains `NOT AUTHORIZED`.

The full matrix, fee/slippage sensitivity rows, maximum-IV thresholds, focused test output, and
method receipt are in `evidence/OV1-001/OV1_G3_CAPITAL_CONSTRAINED_OPTIONS_RESEARCH_001/`.
Focused verification passed 66 tests across the new Decimal research model, accepted M01/two-leg
regressions, and the existing Black-76 suite. Details are in
`CAPITAL_CONSTRAINED_OPTIONS_RESEARCH_RECEIPT_20261030.md`.

## M04 fixed-origin final disposition — 2026-10-30 00:03:49 UTC

The frozen M04 origin `2026-10-30T00:00:00Z` passed without a valid authorized observation. The scoped G3 evidence contains no M04 observation receipt or admitted dataset; the pre-origin gate receipt records that the separate acquisition grant was absent and M04 had not run. Record `M04_ORIGIN_MISSED_DATA_BLOCKED`. M04 v1 and its timestamp are unchanged; no backfill or v2 was created. The additive receipt is `evidence/OV1-001/OV1_G3_100_ACCOUNT_FEASIBILITY_001/M04_FIXED_ORIGIN_FINAL_DISPOSITION_20261030.md`.

Provider-response status is preserved as `PROVIDER_RESPONSE_PENDING` at its last verified check (`2026-10-29T23:35:14Z`); no inbox poll was performed for this final disposition. Provider responses do not authorize data acquisition. G1/G2 remain CLOSED for controlled fixtures; G3 remains DATA_BLOCKED; G4 remains NOT AUTHORIZED. No code/runtime changed and no tests were run for this documentation-only update.

## G3 provider rights and coverage — 2026-10-29 23:35:14 UTC

Official Tardis and Deribit written-contact routes were verified from provider-controlled public pages. After explicit owner authorization, two non-sensitive written inquiries were sent at 23:34:03Z and 23:34:09Z; Gmail readback confirmed both messages as SENT. One domain-scoped Gmail search at 23:35:14Z returned no provider messages, so `PROVIDER_RESPONSE_PENDING` is recorded. The exact sent bodies and message IDs are in `evidence/OV1-001/OV1_G3_100_ACCOUNT_FEASIBILITY_001/PROVIDER_OUTREACH_SENT_RECEIPT_20261029.md`. This outreach authorization did not authorize acquisition, API/data requests, or account access. No market data, metadata, account/wallet, or protected material was accessed.

At the UTC check `2026-10-29T23:35:14Z`, the unchanged M04 v1 origin `2026-10-30T00:00:00Z` remained 24m46s in the future; the observation had not run. No separate origin-specific acquisition authorization exists. If the origin passes without a valid authorized observation, record `M04_ORIGIN_MISSED_DATA_BLOCKED` without shifting or backfilling. Full disposition and verified provider contact channels are recorded in `evidence/OV1-001/OV1_G3_100_ACCOUNT_FEASIBILITY_001/PROVIDER_RIGHTS_AND_DATA_COVERAGE_STATUS_20261029.md`. G1/G2 remain CLOSED for controlled fixtures; G3 remains DATA_BLOCKED; G4 remains NOT AUTHORIZED.

## M04 fixed-origin admission gate — 2026-10-29 22:54:28 UTC

The fixed origin `2026-10-30T00:00:00Z` was still 1h 05m 32s ahead at this gate check. The
disposition is `PRE_ORIGIN_ADMISSION_BLOCKED`; this does not say the observation ran or expired.
Written source-rights clearance and a separate origin-specific acquisition grant are missing.
Exact BTC_USDC coverage, product-specific quote/depth fields, matching future/index history,
causal 365-day P coverage, final settlement evidence, fee/rule validity at origin, and actual
USDC NAV are unverified or unknown. No market data or metadata was accessed. M04 v1 and its
origin remain unchanged. If the origin passes without authorization and a recorded observation,
record `M04_ORIGIN_MISSED_DATA_BLOCKED` without moving it.

The previous consolidated Tardis/Deribit clarification draft remains unsent. The exact written
confirmations and required dataset scope are in
`evidence/OV1-001/OV1_G3_100_ACCOUNT_FEASIBILITY_001/M04_FIXED_ORIGIN_ADMISSION_DISPOSITION_20261029.md`.
G1/G2 remain CLOSED for controlled fixtures, G3 remains DATA_BLOCKED, and G4 remains NOT
AUTHORIZED.

## G3 two-leg M01/M04 reconciliation — 2026-10-29

An additive Decimal-only calculation now applies M04's 0.01 long call and 0.01 long put to one
shared 5% / 5 USDC hypothetical risk budget. With M01's 0.50 USDC illustrative reserve, the
cap-only fee bound, and one mandatory adverse tick per leg, the maximum combined hypothetical
asks are 390 USDC/BTC (195 each if balanced); the earlier single-leg 395 USDC/BTC ask cannot be
used independently for both legs. A 395/395 pair has a 9.50 USDC risk load and fails the 5 USDC
cap. These are symbolic thresholds, not quotes or observed market feasibility.

Frozen M04 v1 and its `2026-10-30T00:00:00Z` origin are unchanged. At the time checked for the
additive receipt, that origin was still in the future and the observation had not run. M05 remains
`DATA_BLOCKED` because source-rights questions and the separate origin-specific acquisition grant
are unresolved. The accepted USDT paper runtime is unchanged; no USDC straddle compatibility is
claimed. Details and verification are recorded in
`evidence/OV1-001/OV1_G3_100_ACCOUNT_FEASIBILITY_001/TWO_LEG_RISK_RECONCILIATION_RECEIPT.md`.

## G3 execution-first sprint addendum — 2026-10-29

The owner-authorized `OV1_G3_EXECUTION_FIRST_AUTONOMOUS_PRODUCT_SPRINT_001` is active on isolated branch `task/ov1-g3-execution-first-20261029`, based on verified handoff commit `61461263a560afa0f9607d6dc8005759c41344f8`. The original dirty checkout is preserved.

- **M00:** VERIFIED starting checkpoint and scope; no protected M033/OOS access.
- **M01:** VERIFIED Decimal scenario model for 100 hypothetical USDC NAV; minimum BTC option order is mathematically possible under the stated bounds, but observed market feasibility is UNKNOWN and expectancy is NOT ASSESSED.
- **M02:** VERIFIED current Deribit BTC_USDC Linear contract and fee terms; accepted USDT paper accounting is not applicable and was not changed.
- **M03:** Tardis terms conditionally allow owner-only internal research, subject to Deribit/licensor limits; exact linear-product coverage and final settlement coverage remain unverified. No acquisition occurred. M05 is `DATA_BLOCKED` pending rights confirmation and separate origin-specific authorization.
- **M04:** One fixed P/Q observation contract is frozen at `2026-10-30T00:00:00Z`; design only, no data reviewed.
- **G3:** DATA_BLOCKED / ALPHA NOT ESTABLISHED. **G4:** LIVE TRADING NOT AUTHORIZED.
- Evidence: `evidence/OV1-001/OV1_G3_100_ACCOUNT_FEASIBILITY_001/`. Focused tests: 12 passed; `compileall` passed. Ruff was unavailable in the worktree environment.
- **Git:** Mission source/evidence commit `341a26696db06b1105fbcb4e592ca899758b3293` pushed normally to the dedicated task branch; the handoff branch remained unchanged. Delivery details: `evidence/OV1-001/OV1_G3_100_ACCOUNT_FEASIBILITY_001/GITHUB_DELIVERY_RECEIPT.md`.
- No merge, PR, deployment, order, wallet, purchase, or new market-data acquisition occurred.

## Additive cross-machine Options Paper status — 2026-10-29

The owner-authorized migration is being prepared on `handoff/ov1-cross-machine-20261029`, based on remote task commit `4b8b4b45bd46d8edd333c5f855858355bfc70d47`. The offline USDT Options Paper mechanics/runtime status below is additive and does not replace or rewrite the historical research records in this file. Migration verification and scoped candidate hashes are in `docs/ops/CROSS_MACHINE_HANDOFF.md` and `docs/ops/CROSS_MACHINE_MIGRATION_RECEIPT.json`.

- **G1 — Options mechanics:** CLOSED for controlled offline fixtures.
- **G2 — Autonomous offline paper runtime:** CLOSED for controlled offline fixtures; a fresh Windows sparse clone passed installation, focused tests and CLI replay at portable runtime code commit `e82f21c57ade89774409542ec5a54de53b9f0af6`. GitHub Actions still fails at the repository-wide Ruff step; see the handoff for details.
- **G3 — Executable net EV:** DATA_BLOCKED / NOT ESTABLISHED; no admitted real contract/quote/settlement evidence establishes positive net EV.
- **G4 — Live trading:** NOT AUTHORIZED.
- Synthetic fixtures are engineering evidence only. They do not establish market performance, Alpha, or executable economics.
- The pinned Payoff Accounting v2 source is included byte-for-byte at `src/ov1/settlement/payoff_accounting_v2.py`; runtime loading is repository-relative and still verifies the pinned SHA-256.
- Migration did not add, copy, hash, or modify `data/`, `evidence/`, protected M033/OOS content, raw market datasets, credentials, or local runtime state. The remote source branch has pre-existing evidence in its ancestry; use the sparse-clone procedure in the handoff to avoid materializing inherited research artifacts for this workflow.

- **Status ID:** `OV1-001_R4_REPLAY_RESOURCE_QUALIFICATION_BLOCKED`
- **Last update:** 2026-10-01
- **Independent Audit 004 closure record:** `evidence/OV1-000A-AUDIT-004_CLOSURE_RECEIPT.json` (owner-supplied audit output; this repository did not generate the independent audit)
- **Current implementation and closure receipts:** OV1-000G is `OV1-000G_VERIFIED_CLOSED` by owner-supplied Independent Audit 001 (PASS, P0/P1 none, receipt `EVIDENCE_MATCH`); see `evidence/OV1-000G/OV1-000G-CLOSURE-RECEIPT.json`. All historical 000G implementation, R1/R2/R3, plan-change, and earlier audit records remain preserved. Decimal textual scale remains an explicit non-blocking P2. OV1-001 feasibility contract: `docs/research/OV1_001_HISTORICAL_LIVE_READONLY_FEASIBILITY.md`.
- **Current runtime evidence:** `evidence/OV1-RUNTIME/OV1-RUNTIME_VERTICAL_SLICE_EVIDENCE_RECEIPT.json` (bounded 90-second no-order smoke passed; the separate owner runtime 4-hour test remains unlaunched)
- **Live:** BLOCKED
- **Private/order execution:** NOT IMPLEMENTED
- **Validated profitable strategy:** NONE
- **Owner live authorization:** NOT PRESENT
- **Historical early-stop evidence:** `evidence/OV1-001/OV1-001_4H_EARLY_STOP_EVIDENCE_RECEIPT.json` and its detailed hash/lifecycle inventory remain unchanged. That earlier run's terminal cause remains UNKNOWN. Raw bytes remain local and are explicitly excluded from Git; hashes and diagnostics are committed.
- **OV1-001 process identity repair:** `evidence/OV1-001/OV1-001_PROCESS_IDENTITY_REPAIR_EVIDENCE_RECEIPT.json`. The venv `python.exe` was proven to hand off from its Popen PID to a second base-interpreter PID. The wrapper and pilot now use the base executable directly, with a durable run-bound startup acknowledgement. The exact production pilot module startup passed its PID/creation, parent, executable, nonce, and receipt checks in a no-authorization synthetic integration; capture did not start.
- **Earlier owner startup attempt:** `evidence/OV1-001/OV1-001_FRESH_OWNER_CAPTURE_ATTEMPT_RECEIPT.json`. Run `20260930T094459Z-bf539b1bf8` exited before collector startup; its authorization remains consumed and was not reused.
- **Latest OV1-001 capture:** `evidence/OV1-001/OV1-001_FOUR_HOUR_CAPTURE_EVIDENCE_RECEIPT.json`. The sole new authorization was consumed by run `20260930T120436Z-8d299d9396`, session `20260930T120436Z-adc7adb1b7`. The run sealed and replay-validated, but exceeded the 14,400-second maximum by 0.219 seconds; the wrapper terminal marked completion unproven because its finalization JSON parser rejected tuple fields. No second capture was started.
- **Latest OV1-001 repair:** `evidence/OV1-001/OV1-001_R1_DURATION_AND_TERMINAL_VALIDATION_REPAIR_EVIDENCE_RECEIPT.json`. Local-only R1 now enforces strict half-open market-data admission against a monotonic deadline, records admission/stop/finalization phases separately, and parses serialized finalization JSON through typed JSON validation. The directly affected suites passed (106 tests in 60.33 seconds); Ruff, strict mypy, schema and repository checks are recorded in the receipt. The original run artifacts remain unchanged.
- **Historical OV1-001 R2 result:** `evidence/OV1-001/OV1-001_R2_EVIDENCE_RECEIPT.json`. R2 repaired backward-compatible hashing for pre-R1 v2 capture manifests (commit `1f9bd07a08fa98cfae7471b4ec424587992191e0`). Its RSS-limit failure led to the locked R4 architecture; original source data remain unchanged.
- **Latest OV1-001 R4 result:** `evidence/OV1-001/R4_NONPROMOTABLE_DIAGNOSTIC/OV1-001_R4_EVIDENCE_RECEIPT.json`. Streaming source verification and authenticated spool publication passed; the 1,800-second watchdog stopped traversal 1 after 1,800.33 seconds before the first frozen cutoff. No authoritative views or downstream Q/P*/000F outputs were produced. The source hashes before and after matched. R4 is blocked on traversal throughput; no architecture change was demonstrated necessary.
- **Current OV1-001 gates:** `FOUR_HOUR_RERUN_READY=NO`, `OWNER_CAPTURE_AUTHORIZATION_PRESENT=NO`, `LAUNCH_PERMITTED=NO`. `SOL_6_1_CHECKPOINT_RECOMMENDED=NO`; the chosen architecture passed its build and fixture checks, while the full-data traversal exceeded its time budget. No capture was launched in R4.

## Gate status

| Gate | Status | Evidence |
|---|---|---|
| Canonical economic thesis | PASS | Volume I |
| Quant/math specification | PASS as design | Volume II |
| Repository/harness and domain contract repair | **OV1-000A_VERIFIED_CLOSED** | R1–R4 receipts and owner-supplied Audit 004 closure receipt |
| Versioned Deribit truth pack | **OV1-000B_VERIFIED_CLOSED** | Owner-supplied Audit 003 result: `evidence/OV1-000B/OV1-000B-AUDIT-003_CLOSURE_RECEIPT.json`; three external unknowns remain explicitly blocked |
| Research governance and trial ledger | **OV1-000C_VERIFIED_CLOSED** | `evidence/OV1-000C/OV1-000C-AUDIT-003-REPEAT_CLOSURE_RECEIPT.json`; owner-supplied independent audit result |
| Causal historical data pipeline | **OV1-000D_VERIFIED_CLOSED** | Owner-supplied independent R6 audit PASS at `2ea81649150fabb284a9744b912ca800caa9ff31`; recorded in `evidence/OV1-000D/OV1-000D-R6_CLOSURE_RECEIPT.json` |
| Minimum surface/Q research stack | **OV1-000E_VERIFIED_CLOSED**; tracked pilots remain insufficient | Owner-supplied Audit 003 PASS, recorded in `evidence/OV1-000E/OV1-000E-AUDIT-003_CLOSURE_RECEIPT.json`; no P0/P1 |
| Physical P* empirical baseline | R1 causal-order/provenance and R2 nested-attestation repairs independently closed; tracked pilots remain insufficient at one hour | Owner-supplied Audit 003 PASS; P* remains research-only |
| Cost/fill/hedge research model | **OV1-000F_VERIFIED_CLOSED**; tracked pilots remain incomplete | Owner-supplied Audit 003 PASS, recorded in `evidence/OV1-000F/OV1-000F-AUDIT-003_CLOSURE_RECEIPT.json`; real pilot economics and executable edge remain incomplete |
| Bankroll/treasury/risk-of-ruin research stack | **OV1-000G_VERIFIED_CLOSED** | Owner-supplied Independent Audit 001 PASS; closure receipt records provenance and P2 carry-forward; outputs remain research-only |
| Minimum data pilot | **OV1-001_R4_REPLAY_RESOURCE_QUALIFICATION_BLOCKED** | The preserved run remains diagnostic-only. R4 source verification and spool publication passed, but traversal hit the 1,800-second watchdog before the first frozen cutoff. No views or Q/P*/000F diagnostics were produced. See the R4 receipt and watchdog samples. |
| Strategy tournament | NOT STARTED | — |
| Bankroll/risk empirical calibration | NOT STARTED | Tracked strategy returns and complete real execution economics remain insufficient; empirical fractions and thresholds stay unset |
| Hedge optimizer | NOT IMPLEMENTED | — |
| Settlement/accounting reconciliation | SCAFFOLD ONLY | — |
| Paper runtime | TEMPLATE ONLY | — |
| Shadow validation | NOT STARTED | — |
| Tiny-live eligibility | BLOCKED | — |
| Scaled production | BLOCKED | — |
| Owner local no-order runtime | `OV1_RUNTIME_VERTICAL_SLICE_READY_FOR_OWNER_4H_TEST` | Runtime smoke receipt and unlaunched owner run contract in `evidence/OV1-RUNTIME/` |

## Current critical path after R4

1. R4 implemented verify-then-lazy authoritative replay using a create-only authenticated local spool and streaming prefix rehash at view issuance. The unchanged preserved source verified successfully and the spool published atomically. Small-fixture digest-byte equivalence and the focused compatibility/security suite passed.
2. Full-data traversal was still in traversal 1 when the fixed 1,800-second watchdog stopped the process (elapsed 1,800.33 seconds). Peak process-tree RSS was 113,201,152 bytes against 603,979,776; RAM and disk guards remained within limits. No first cutoff, view, prefix digest, second traversal, determinism result, derivative materialization, Q, P*, or 000F result was produced. Exact total logical I/O is unproven because authenticated traversal rereads were not durably counted.
3. Exactly one next task: `OV1-001-R4A_CPU_BOUND_REPLAY_PROFILING_AND_BOUNDED_THROUGHPUT_REPAIR`. Profile the CPU-bound traversal on bounded fixtures and make a narrowly evidenced throughput repair; do not rerun this long preserved-data qualification or launch a capture in that task. Keep `FOUR_HOUR_RERUN_READY=NO`, `OWNER_CAPTURE_AUTHORIZATION_PRESENT=NO`, and `LAUNCH_PERMITTED=NO`. OV1-000A through OV1-000G remain closed and unchanged.

## Historical critical path at the failed capture
1. The sole newly authorized capture is run `20260930T120436Z-8d299d9396`, session `20260930T120436Z-adc7adb1b7`. It recorded 671,670 raw records (1,138,396,986 bytes), 751,085 normalized records (1,349,330,750 bytes), 46 chunks, and two matching deterministic replay runs.
2. Its measured duration was 14,400.219 seconds, 0.219 seconds above the configured and authorized maximum. Full `pilot-validate --full` returned FAIL at its duration-bound check. The wrapper observed child exit 0 but marked capture completion unproven because `_pilot_finalization` used a dict parser that rejected JSON arrays for tuple fields. Preserve the terminal receipt as written.
3. Recorded extrema stayed within the resource gates: process-tree RSS 292,003,840 / 603,979,776 bytes; minimum available RAM 7,974,834,176 bytes; minimum free disk 323,454,894,080 bytes; queue peak 19 / 32. There were zero disconnects/reconnects and nine `GAP_UNKNOWN` records (sequences 204, 206, 208, 210, 212, 214, 216, 218, 220).
4. Three diagnostic non-overlapping one-hour index pairs meet the current three-pair code floor and avoid the early unknown gaps, but no replay-issued P* distribution was created. The selected Q inputs cover two expiries and three paired strikes per expiry; repeated Q surface diagnostics and 000F per-cutoff cost outputs remain unproduced. Derivatives-scope dataset materialization is not supported by the current options-only materialization helper.
5. `FOUR_HOUR_RERUN_READY=NO`, `OWNER_AUTHORIZATION_PRESENT=NO`, and `LAUNCH_PERMITTED=NO`. The one-use authorization is consumed. Do not launch another long run automatically; fresh explicit owner authorization is required after the bounded duration-stop and terminal-reader repair closes.
6. Preserve earlier session `20260930T004217Z-56cd5b165e` as `STRUCTURALLY_VALID_UNSEALED_FORENSIC_PREFIX`: 348,500 records / 581,999,556 raw bytes, 23 closed chunks and one unchanged `.partial`; its terminal time/cause/code remain UNKNOWN. Do not alter or promote it.
7. The separate no-order owner runtime test remains unlaunched. No account access, paper/shadow/live trading, risk promotion, or strategy promotion occurred. OV1-000A through OV1-000G remain closed and unchanged.

## OV1-001 minimum-data pilot preparation

- The task branch is based on the reconciled 000G closure. Implementation commit `27f7e6639608425cfe9452533edbb494d31652b3` adds a separate manifest-v2 / normalizer-v2 `BTC_LINEAR_USDC_DERIVATIVES` profile and deterministic public-only instrument selection, preserving the original 000D options-only v1 profile.
- The committed-source smoke `20260929T132433Z-fc5744021e` ran for 60.186 seconds: 2,368 raw / 2,513 normalized records, 12 options, two matching expiry futures, perpetual and index, 175 total trades (one option, 174 perpetual), 77 funding observations, and 50 channels. One duplicate/out-of-order book change ID was recorded as `GAP_UNKNOWN`; no disconnect/reconnect occurred. Schemas and two deterministic replay runs passed.
- Q cross-section design meets three paired strikes per expiry. Q distribution tails remain blocked pending the explicit terminal upper-support rule. P* code minimum remains three valid one-hour pairs; empirical sufficiency is unproven. Maker fills, owner fees and complete 000F costs remain unproven.
- The four-hour capture gates and resource profile remain in `evidence/OV1-001/OV1-001_FOUR_HOUR_RERUN_PACKAGE.json`; the owner process commands are in `evidence/OV1-001/OV1-001_PROCESS_LIFETIME_RUNBOOK.md`. The readiness assertion in this historical preparation section is superseded by the latest capture receipt: current rerun readiness is NO pending bounded duration-stop and terminal-reader repairs. The corrected finite raw-record cap is 1,100,000 from the observed 58.513 records/s ten-second peak and 25% headroom. The four-hour average-load projection is 476,386 raw records and 790,872,529 raw bytes with 25% headroom; the measured normalized/raw ratio projects 849,504,172 normalized bytes. Existing raw/normalized hard byte caps and measured memory gates are unchanged. No private API, authentication, orders, paper execution, or live authority is enabled.

## OV1 owner runtime vertical slice

- Exact runtime status: `OV1_RUNTIME_VERTICAL_SLICE_READY_FOR_OWNER_4H_TEST`. The Windows launch command is `.\run.bat`; it starts the no-order supervisor and local control API on `http://127.0.0.1:8765/` by default. The local Web Control Center provides status, start, pause, resume, stop, restart, and latched emergency stop.
- The supervisor accepts only Deribit Test public BTC/USDC index polling, binds the control API to loopback, persists runtime state and event history in SQLite, and starts stopped after process recovery. The no-order settings loader does not open `.env` or read credential variables. No private, order, account, or live path was added.
- The research safety gate reports `NO_TRADE`; it does not run Q/P or a strategy model. Q/P remain research-only, 000E is independently closed, and 000F now supplies a replay-bound research cost/fill/hedge stack. Preserved real pilots still lack complete costs and produce no executable edge.
- Final bounded smoke: 90.016 seconds, 12 public test index samples, two process restarts counted, status/API/UI reachable, controls exercised, state restored, and clean shutdown. Final receipt: `evidence/OV1-RUNTIME/OV1-RUNTIME-SMOKE-20260928T015415Z-fbe197d7.json`. Earlier smoke attempts and their failure receipts are preserved alongside it.
- The owner 4-hour run contract is prepared at `evidence/OV1-RUNTIME/OWNER_4H_RUN_CONTRACT.md`, but no 4-hour run has been launched or validated.

## OV1-000E minimum viable Q/P implementation

- Exact status: `OV1-000E_VERIFIED_CLOSED`. The owner supplied final independent read-only audit `OV1-000E-INDEPENDENT-AUDIT-003-CLOSURE`, PASS with no P0/P1 and no required repairs at `fbb5741d2de7137bda62812c30a38b9b90fbf336`. Its source provenance and bounded P2 list are recorded in `evidence/OV1-000E/OV1-000E-AUDIT-003_CLOSURE_RECEIPT.json`; this repository records the supplied result and does not claim to have generated the independent audit. R2 implementation commit `df8e677` repairs the nested-type and validate-then-reread P1 from independent audit 002. Initial implementation commit `33a4342abb549d3c81742764f4345e4ed86845b6`, causal bridge hardening commit `301afaee7f32f82dc259855208e79c81f6e1bf54`, and R1 repair commit `7b7eeb2` remain preserved.
- The implementation adds typed Black-76 inputs/results, bounded bisection IV, explicit forward/discount provenance, replay-gated quote cleaning, a minimum call-price slice with static arbitrage checks, a bounded discrete Q projection, causal empirical P*, and theoretical terminal payoff summaries. Q remains labeled `RISK_NEUTRAL_MARKET_PRICING_DISTRIBUTION`; P* remains a separate empirical physical forecast. Outputs do not validate execution.
- Synthetic vectors cover pricing/parity/IV including low-vega failure, clean and rejected quote classes, convex and arbitrage-invalid call slices, dimensionless slope tolerance, Q normalization/forward mean, empirical P* identity/cutoff, and call/put/multi-leg terminal payoffs. An adversarial replay-shaped shim that previously bypassed issuer checking is now rejected centrally before Q/P processing. Other replay attacks reject wrong issuers, inspection data, cross-session forward state, and inputs outside the issued prefix.
- The tracked 000D pilots each expose one expiry and one strike (84,500), with one accepted call and one accepted put quote. Both therefore return `INSUFFICIENT_Q_CROSS_SECTION`. Their 26 and 19 index observations span 26.961 and 17.011 seconds; the configured one-hour P* horizon has no aligned return, so both return `INSUFFICIENT_P_HISTORY`.
- R1 preserves raw replay order for P* pairing and records raw sequence, session, continuity, connection, timestamps, and prices for each return. R2 adds the start/end source record IDs to the pair contract. Pairing requires increasing sequence and positive elapsed time, remains within one verified continuity/connection, and skips pairs spanning `GAP_DETECTED/GAP_UNKNOWN`. Synthetic return calculations yield statistics without causal authority; only the exact replay-gated estimator can mint a production P* distribution.
- R2 replaces qualname-based nested dataclass freezing with exact `CausalDataIdentity` and `PhysicalReturnPair` runtime type checks and an explicit 40-field distribution snapshot schema. Every top-level slot and each nested authority field is captured once into tuples and immutable primitives; record IDs are included. The validator compares captured content to a separate issuance attestation and returns the detached captured snapshot. The payoff consumer uses that snapshot for scenarios, probabilities, identity, cutoff, and horizon. Pair ordering, elapsed time, finite prices/returns, causal identity, sample alignment, and probability normalization are checked at validation.
- R2 implementation verification passed: 254 pytest tests, 181 unittest tests, Ruff check/format (169 files), mypy (85 source/test files), pip check, preflight, all 9 tracked Draft 2020-12 schemas, 3 generated market schemas, 13 deterministic YAML files loaded twice, both preserved pilot validations, and live/private-state checks. The final independent closure audit reported PASS, no P0/P1, and non-blocking P2 only. Both pilots still return `INSUFFICIENT_P_HISTORY` at one hour and `INSUFFICIENT_Q_CROSS_SECTION`; no real P*/Q or profitability claim is made. The audit receipt records a minor `final_head` placeholder in the R2 implementation receipt; Git independently confirmed the audited HEAD. See `evidence/OV1-000E/OV1-000E-AUDIT-003_CLOSURE_RECEIPT.json` and the unchanged R2 implementation receipt.
- No costs, fills, slippage, hedging, execution, bankroll sizing, strategy tournament, paper, shadow, or live authority were added in the 000E implementation or closure record. Live remains blocked; private execution remains unimplemented; validated profitable strategy remains none. The next bounded task is 000F research simulation.

## OV1-000F minimum execution cost, fill, and hedge stack

- Exact status: `OV1-000F_VERIFIED_CLOSED`. The owner supplied final independent read-only audit `OV1-000F-INDEPENDENT-AUDIT-003-CLOSURE`: PASS, zero P0/P1, and no required repairs against audited HEAD `411291171f70501594135722918db556ba045156`. Its provenance and non-blocking P2 list are recorded in `evidence/OV1-000F/OV1-000F-AUDIT-003_CLOSURE_RECEIPT.json`; this repository records the supplied result and does not claim to have generated the independent audit. R2 verification remains in `evidence/OV1-000F/OV1-000F-R2_EVIDENCE_RECEIPT.json`. The original implementation, R1, and R2 receipts remain unchanged; Audit 002's R1 receipt discrepancy remains preserved in R2 evidence.
- R1 recursively detaches replay quote levels and causal identity, makes fill identity bind exact quote content, binds fee assessments to fills and canonical fee truth, blocks fee applicability when effectivity is unknown, and prevents hash-shaped metadata from creating maker/adverse-selection calibration. Probability inputs are finite and bounded to `[0, 1]`.
- Executable edge uses actual visible-depth VWAP cashflow. Spread and slippage remain explicit embedded diagnostics and are not deducted a second time. `OV1_EXECUTION_COST_POLICY_V1` derives closed component kinds, accounting roles, and applicability from the actual-cashflow basis, marketable mode, typed hedge-action/instrument context, and exact fill states. Perpetual funding is required only for a perpetual hedge; future-only funding is proven inapplicable. Policy-bound costs are revalidated at aggregation and edge estimation; incomplete evidence cannot produce a real executable-edge result, and complete synthetic vectors are labeled scenario-only. Multi-leg aggregate applicability cannot weaken any bound leg.
- The preserved pilots remain historical displayed-book simulations, not actual fills. Both one-hour P* outputs are insufficient; maker calibration, impact, adverse selection, daily delivery fees, model-risk reserve, projected funding/basis, owner-effective fees, native combo, and matching-expiry future remain unresolved or unavailable. Pilot costs and executable edge remain `EXECUTION_ECONOMICS_INCOMPLETE`.
- The R1 receipt documents all nine pre-change reproductions, repairs, regression attacks, full verification, unchanged historical implementation receipt, and an independent-audit-reported material discrepancy in that original receipt. R1 implementation verification does not claim independent closure. Live remains blocked, private execution is unimplemented, and no paper or real orders were sent.
- Next bounded task: `OV1-000G_BANKROLL_TREASURY_RISK_OF_RUIN_CALIBRATION`. OV1-000F remains a research/simulation stack; both preserved real pilots have incomplete economics. Live remains blocked, private execution is unimplemented, and the owner-operated four-hour no-order run remains a separate unlaunched action.

## OV1-000G bankroll, treasury, and risk-of-ruin research stack

- Exact status: `OV1-000G_PLAN_CHANGE_AUTHORITY_CONTRACT_IMPLEMENTED_AWAITING_INDEPENDENT_AUDIT_001`. The plan-change implementation receipt is `evidence/OV1-000G/OV1-000G-PLAN-CHANGE-001_EVIDENCE_RECEIPT.json`; historical implementation, R1, R2, and R3 receipts remain preserved unchanged. Audit 004 classified the R3 receipt as `MATERIAL_DISCREPANCY`.
- Audit 004 reproduced three P1 paths: pre-first-capture type poisoning through mutable symbols/late imports; risk-capital revalidation redirected through module-global `object`; and quantity/decision instrument identity redirected through module-global digest lookup. The three-strike rule retired the generic runtime authority registry and anti-monkeypatch method.
- The replacement uses explicit, versioned field snapshots for bankroll/treasury/risk capital, realistic loss, instrument granularity, final fraction, quantity, ruin threshold/specification/results, and research decisions. Canonicalization accepts bounded primitives only. Cross-module children are validated by their owner and recorded by child identity; decisions preserve five-way identity equality and `production_eligible=false`.
- Trusted OV1 code and dependencies process untrusted market/account/configuration/saved/network inputs through exact domain validation and deterministic fail-closed contracts. Arbitrary Python already executing in-process is outside the data-validation boundary. Future private/paper/live promotion needs release/runtime code-integrity controls; none are added here.
- Bankroll arithmetic, risk-capital constraints, loss economics, fraction behavior, exact quantity flooring, drawdown/CVaR, ruin outputs, and strategy-availability semantics remain unchanged. Unknown stays unknown, synthetic stays synthetic, minimum-size infeasibility remains zero, and empirical policy values remain unset.
- Independent closure is pending. Exact next task: `OV1-000G-PLAN-CHANGE-INDEPENDENT-AUDIT-001`. Live remains blocked, private execution is unimplemented, validated profitable strategy is none, and the owner four-hour runtime run remains separate and unlaunched.

## OV1-000D verified closure (historical)

- Exact status: `OV1-000D_VERIFIED_CLOSED`. The owner supplied final read-only audit `OV1-000D-INDEPENDENT-AUDIT-R6-CLOSURE`, PASS with no P0, no P1, and no required repairs, against HEAD `2ea81649150fabb284a9744b912ca800caa9ff31`. Its provenance and result are recorded in `evidence/OV1-000D/OV1-000D-R6_CLOSURE_RECEIPT.json`; this repository did not perform or generate the independent audit.
- At 000D closure, the next critical-path task was `OV1-000E_MINIMUM_VIABLE_EXECUTABLE_QP_STACK`. The checked-in R6 implementation receipt remains preserved at `evidence/OV1-000D/OV1-000D-R6_EVIDENCE_RECEIPT.json`.
- The R5 final audit reproduced a subclass equality/hash collision that transferred sequence-300 authority to replay A at sequence 100. R6 makes `VerifiedReplaySession` runtime non-subclassable, checks the exact class before verification/registration, and checks exact replay type before every backend state lookup.
- Base replay instances retain `object` identity equality/hash behavior. Regressions reject a custom equality/hash subclass, `types.new_class`, non-exact construction, and non-exact receivers; two legitimate base instances over the tracked R2 pilot remain isolated at 100 and 300 and reject one another’s views.
- R5 backend encapsulation, detached outputs, copy/deepcopy/deserialization isolation, sequential progression, exact views, inspection separation, future-cutoff closure, causal clock, continuity/book, and dataset authority remain covered. Both preserved pilots replay identically at sequences 1, 2, 100, 300, and final; no new public pilot ran.
- Verification: 201 pytest, 143 unittest, Ruff check/format, mypy (72 source files), pip check, preflight, 11 Draft 2020-12 schemas, 13 deterministic YAML files, both tracked pilot validations/replays, manifest, config safety, and runtime safety. Exact commands and outputs are in `evidence/OV1-000D/OV1-000D-R6_EVIDENCE_RECEIPT.json`.
- R6 implementation commit: `56276ca6419b4d9aec87e7074b8882dec10f3957`; audited head and closure result are separately identified above. Live remains blocked and private execution is unimplemented.

## OV1-000D R5 repair handoff (historical)

- Exact status: `OV1-000D_R5_REPAIR_COMPLETE_AWAITING_FINAL_CLOSURE_VERIFICATION`. R5 implementation verification passed; this is not independent gate closure. The next bounded task is `OV1-000D-INDEPENDENT-AUDIT-CLOSURE-FINAL`. OV1-000E has not started.
- The final R4 closure audit’s P1 was reproduced against the R2 pilot: after sequence 100, ordinary access to `_trusted_replay_states` allowed registry replacement, delete/reinsert, state swap, and `object.__setattr__` to set consumed sequence 300; the forged replay minted an accepted view with 200 later rows.
- R5 creates replay and view-mint weak registries inside a lexical factory and deletes the factory after constructing the typed replay API. The stores, state types, lock, and getters are absent from normal module attributes. Trusted state contains session/source strings, verified frozen raw and normalized records, capability, and integer progress/bounds; it no longer retains `VerifiedSession` or its artifact mapping. Returned step, inspection, and view records are detached copies, and view validation checks their causal position against the hidden verified raw record.
- Only verified `from_directory()` creation attaches initial state. `step()` advances one verified sequence per call. Scalar position/source properties, no-argument view minting, view validation, and `INSPECTION_ONLY` prefix inspection are the other replay operations. Prefix SHA-256 and issuer/view binding semantics remain intact.
- Ordinary module enumeration found no weak registry instances, legacy trusted-state names, getter, setter, replacement, arbitrary cursor, or caller-record view-mint operation. The trust boundary excludes debugger/process-memory changes, `ctypes`, GC object hunting, interpreter/runtime mutation, bytecode replacement, and deliberate closure-cell extraction; a Python closure is not described as a cryptographic secret.
- Full verification passed: 198 pytest tests, 143 unittest tests, Ruff check/format, mypy (72 source files), pip check, preflight, 11 Draft 2020-12 schemas, 13 deterministic YAML files, both tracked pilot validations/replays, replay mutation/view regressions, dataset materialization, and runtime safety. R2 and historical R1 pilots were not modified; no new public pilot was run.
- Exact attack details, checkpoint hashes, callable inventory, commands, security results, changed files, and commits are in `evidence/OV1-000D/OV1-000D-R5_EVIDENCE_RECEIPT.json`. Live remains blocked, private execution remains unimplemented, and no independent closure is claimed.

## OV1-000D R4 repair handoff (historical)

- R4 removed the replay instance cursor and visible-record accumulator and bound immutable prefix views to the consumed raw sequence. Its module-level weak registries were later identified as the R5 closure-audit P1; the reproduction and repair are recorded in the R5 receipt.
- R4 verification and evidence remain preserved in `evidence/OV1-000D/OV1-000D-R4_EVIDENCE_RECEIPT.json`.

## OV1-000D R3 repair handoff (historical)

- Exact status: `OV1-000D_R3_REPAIR_COMPLETE_AWAITING_FINAL_REPEAT_AUDIT`. R3 implementation verification passed; this is not independent closure. The next bounded task is `OV1-000D-INDEPENDENT-AUDIT-FINAL-REPEAT`; OV1-000E has not started.
- The old caller-constructible `DecisionCausalCutoff` and free-standing `records_available_at` authority path are removed. `VerifiedReplaySession.from_directory()` verifies sealed raw evidence, performs deterministic normalization, checks stored normalized bytes when present, and derives a stable source identity from session/artifact/normalization hashes and the causal contract.
- `step()` consumes one verified raw record in order. No normal view exists at position zero (`NO_MARKET_DATA_YET`). No-argument `authoritative_view()` returns an immutable snapshot of exactly the consumed prefix and is bound at runtime to the exact issuer replay instance. It accepts no caller sequence or decision time. Equal or backward observed UTC remains descriptive and unchanged.
- Caller-selected sequence/time queries are inspection only. `inspect_through()` returns `INSPECTION_ONLY`; `ov1 data replay` labels its result likewise, reports decision time as metadata, and sets `decision_time_used_as_filter=false`. Inspection values cannot pass authoritative view validation or create strategy/promotion evidence.
- The exact R2 attack was reproduced against pilot `20260927T183157Z-17c143071b`: the old API returned 298 normalized rows through sequence 300, all observed after the asserted 2000-01-01 UTC time. Under R3, a replay at sequence 100 can issue only sequence 100; the same CLI request returns 298 rows explicitly as `INSPECTION_ONLY`.
- WebSocket continuity and connection IDs are authorized through one-use lifecycle transitions. Market data must match the active pair; reconnect creates a fresh pair and must record `RECONNECTED` before data resumes. HTTPS discovery is fixed to `continuity-000` / `https-public`. Rehashed sequence and continuity mutations are rejected.
- R1 grouped-book semantics remain unchanged: explicit list-valued `bids` and `asks` are required, and explicit empty lists are valid. Dataset materialization binds `ov1.raw_record_sequence_causal_position.v1`; serialized raw/normalized schema versions are unchanged.
- Both preserved pilots passed raw, normalized, generated market schema, and deterministic replay validation without modification: R2 pilot 314 raw / 303 market / 11 lifecycle / 312 normalized; R1 pilot 386 raw / 373 market / 13 lifecycle / 384 normalized. No new public pilot was run.
- Full verification passed: 181 pytest tests, 143 unittest tests, Ruff check/format, mypy (72 source files), pip check, preflight, 11 tracked Draft 2020-12 schemas, 3 generated market schemas, and 13 deterministic YAML loads. Continuity, equal/backward UTC, book, dataset materialization, and offline determinism regressions pass.
- Implementation commit: `e25a018` (`fix(data): require replay-minted authoritative causal cursor`). Evidence/status commit and final HEAD are recorded in the R3 receipt.
- Live stays off, owner live authorization remains absent, `DERIBIT_ENV=test`, private execution remains unimplemented, and no credentials, private calls, account mutations, orders, or paper/shadow/live authority were used or added.

## OV1-000D R2 implementation handoff (historical)

## OV1-000D R1 repair handoff (historical)

- Exact status: `OV1-000D_R1_REPAIR_COMPLETE_AWAITING_REPEAT_INDEPENDENT_AUDIT_001`. OV1-000C remains closed; its closure-only commit `40f29724d19d6ef9f0d23123ba547a20f5039073` was fast-forwarded into `main`, and `task/ov1-000d-causal-data` was based on that commit.
- Original 000D implementation commits remain `d4037c39c95f916b036c53723735c3a1cf931ab3` and `522a00d8af9bcd31f8800ef58736c72adf269831`. R1 code, tests, and pipeline contract are in commit `0234d87`; the separate evidence/status commit is the final task HEAD.
- R1 enforces non-regressing `received_time` and `ingested_time`, plus strictly increasing `available_to_strategy_time`, for market records ordered by sequence within one `(capture_session_id, continuity_id)`. Clock comparisons reset at a new continuity and never cross sessions. Duplicate/backward availability fails closed without timestamp rewriting. Writer append/seal, raw verification, normalization/replay, decision views, and dataset materialization recheck the rule.
- `records_available_at` validates the complete verified raw session context before filtering and preserves arrival order. Grouped books require explicit `bids` and `asks` lists; explicit empty lists remain valid, while missing/null/wrong-type sides stop normalization and leave raw payloads intact.
- The earlier public pilot remains preserved under `evidence/OV1-000D/public_pilot/`. R1 revalidation found 39 adjacent duplicate availability timestamps among its 373 market records (zero receive/ingestion regressions and zero backward availability timestamps). Its historical capture, normalized bytes, manifests, and dataset identity are unchanged, but the pilot no longer qualifies as an R1 causal replay/dataset. No new public pilot was run.
- R1 full verification passed: 175 pytest tests, 143 unittest tests, Ruff check and format (153 files), mypy (72 source files), pip check, preflight, 9 tracked Draft 2020-12 schemas, 3 generated market schemas, 13 YAML files loaded deterministically twice, synthetic raw/causal/book/replay/reconnect/dataset-bridge checks, and live-safety checks. The strict clock regression matrix and preserved raw-pilot limitation are detailed in `evidence/OV1-000D/OV1-000D-R1_EVIDENCE_RECEIPT.json`.
- Deferred P2s: host UTC synchronization was not independently measured; public channels remain 100 ms aggregated; the old pilot has two `GAP_UNKNOWN` book change-ID regressions and no option trades; independent `trade_id` duplicate tracking, malformed-frame exact-payload retention, and `max_chunk_bytes` configurability remain out of scope. Live stays blocked and private execution stays unimplemented.
- Required next task: `OV1-000D-INDEPENDENT-AUDIT-001-REPEAT`. Do not claim `OV1-000D_VERIFIED_CLOSED` or start OV1-000E before that audit passes.

## OV1-000A closure

Audit 004 concluded PASS with zero P0, zero P1, no required repairs, and status `OV1-000A_VERIFIED_CLOSED`. Its result was supplied by the owner in task context and is preserved in the closure receipt; this status update does not represent an audit produced by the repository.

## OV1-000C verified closure

- The owner supplied repeat Independent Audit 003 with verdict PASS, zero P0, zero P1, and no required repairs. Its result is recorded at `evidence/OV1-000C/OV1-000C-AUDIT-003-REPEAT_CLOSURE_RECEIPT.json`; the repository did not perform or generate the independent audit.
- The audit reviewed `task/ov1-000c-research-governance` at `615cddbbd0ef52941e5101338fe57ac97d8d6a44`. The audit summary did not specify nonblocking P2 findings.
- Exact status: `OV1-000C_VERIFIED_CLOSED`. At that closure, the next task was `OV1-000D_CAUSAL_RAW_CAPTURE_AND_NORMALIZATION`; the subsequent 000D audit task is now `OV1-000D-INDEPENDENT-AUDIT-001-REPEAT`.

## Repair boundaries

- The manifest covers explicitly scoped Git-index artifacts; local secrets, environments, generated context, build/cache outputs, itself, and evidence receipt JSON are excluded as documented in `AI_HARNESS.md`.
- Risk authorization parses finite `Decimal`, integer, and float inputs into a bounded supported domain and compares exact rational products for `risk_capital × final_fraction` and `quantity × realistic_loss_per_unit`. It does not use ambient Decimal context or float intermediates for authorization.
- A permitted `RiskDecision.quantity` remains the exact authorized `Decimal` and serializes as an exact decimal string. No quantity conversion occurs after authorization. A future venue boundary must ensure `venue_quantized_order_quantity <= risk_authorized_quantity`; minimum-size infeasibility remains zero quantity.
- Unsupported, malformed, nonfinite, or unsafe numeric inputs fail closed with `NO_TRADE` and zero quantity. Computational numeric bounds are not economic calibration.
- Fill records require matched execution provenance with a source timestamp no later than the fill. JSON Schema validates structural shape; Python domain validation enforces cross-field time ordering. No simulator or private execution route was added.
- R1 and R2 remain unchanged. R3 preserves exact risk arithmetic; R4 explicitly supersedes R3's inaccurate claim that the public returned quantity cannot exceed exact authorization. Audit 004 closure is recorded separately with explicit owner-supplied provenance.

## What must not happen yet

- no real orders;
- no private execution adapter;
- no risk percentages invented per tier;
- no claim of strategy profitability;
- no expanding to multiple venues before Deribit BTC complete-loop evidence.

## OV1-000B verified closure

- The owner supplied the final independent Audit 003 result: PASS, zero P0, zero P1, and no required repairs. The repository records that result and does not claim to have generated the independent audit.
- R1 runtime-backed facts retain explicit temporal classes and freshness-aware current resolution. Point observations cease to resolve as current after their exact capture instant; documented structural facts can use old runtime evidence only as corroboration. No implicit TTL is assigned.
- R2 separates the current documented BTC Linear USDC option minimum order size (`option.minimum_order_size`: 0.01 contract, `STATIC_VERSIONED`) from the sampled API field (`option.minimum_trade_amount_observation`: 0.01 BTC, `POINT_IN_TIME`). Contract size remains a separate 1 BTC per contract fact.
- Current Deribit product documentation states the minimum order size and contract multiplier. The public `get_instrument` reference defines `min_trade_amount` as the minimum amount and quantity increment in the underlying coin for options. That field semantics is attached to the runtime sample only; the product minimum fact does not infer a step value.
- R2 re-opened the official product specification, API guidance, and public method reference at 2026-09-26 20:04 UTC. The web page bodies were not retained and no new content hashes are asserted. No public production API calls or new runtime observations were made.
- The generated report and current resolver both derive 55 current verified facts at R2 verification time. The count is not hard-coded; the minimum fact remains current after the runtime sample expires.
- The bounded same-class check found the expiration timestamp, second-strike listing, other-expiry listing, and matching-expiry-future facts remain instrument-specific point samples. Their general product mechanics are represented separately; their classes were not changed.
- The official Fees page was re-opened for R1. VIP7's published full options settlement-fee waiver is represented as a scoped tier rule linked to the general discount rule; this does not establish the owner's tier.
- Daily BTC Linear USDC delivery-fee applicability remains unresolved; daily expiry cost decisions remain blocked.
- Exact transaction-log event labels and ordering for linear USDC expiry remain unresolved; ledger reconciliation remains blocked.
- Current rate-limit documentation still contains difficult-to-reconcile non-matching-engine numeric presentations; no static rate is a safety guarantee.
- Snapshot-file and normalized-payload hashes are independently verified. Existing response digests are explicitly capture-recorded and not independently recomputable because raw response data was not retained.
- Owner-effective fees, margin mode, limits, balances, positions, API permissions and subaccount configuration remain unverified because no authenticated/private access was used.
- Production observations remain the original eight point-in-time unauthenticated public calls; no fresh market observations or Testnet observations were added during R1.
- Daily USDC fee scope, exact private transaction-log event labels/order, and rate-limit field ambiguity remain blocked external unknowns. No private access or trading authority was added.
- The audited OV1-000B head was `dae552fdf38b6babbbfb6d0ed26e1ec9d26e2260`. The harmless truth-pack README version reference was synchronized from `.2` to `.3` in the closure-only follow-up.
- R2 implementation verification and owner-supplied Audit 003 evidence are preserved separately; no independent closure was generated by this repository.

## OV1-000C R3 implementation handoff (historical)

- R3 removes the caller-controlled `TrialLedger._initialize` trust path. Production construction derives the canonical OV1 repository identity and configured trusted provider internally; the current provider policy is `NONE`, so production has no external anchor. The constructor accepts no repository identity, execution trust domain, or provider argument.
- The explicit `TrialLedger.for_synthetic_test` path derives a synthetic repository identity and hard-binds execution trust to `SYNTHETIC_TEST_ONLY`. Temporary test repositories and witness fixtures remain confined to that path; reinitializing an existing ledger is rejected.
- Audit 003's exact initializer attack now fails because the generic trust initializer is absent. The outer `F:\quant` commit fails production OV1 lineage checks. A temporary repository commit can verify only in synthetic context, and changing a synthetic witness display ID to `PRODUCTION_TRUSTED` leaves its anchor trust synthetic.
- R3 regression coverage confirms production has no provider or issued anchor, normal/service/CLI bootstrap cannot inject one, synthetic witness demonstrations remain synthetic, and synthetic repositories cannot satisfy production lineage. The direct R2 checker reported zero bypasses, all 15 preserved R1 checks remained blocked, and the R1, prior R2, and final R2 ledgers each replayed 37 events with four synthetic anchored decisions.
- Full verification passed: 143 pytest tests, 143 unittest tests, Ruff check/format, mypy across 66 source files, pip check, six Draft 2020-12 schemas, 13 deterministic YAML loads, production research-config validation, repository identity checks, preflight, synthetic replay, adversarial checks, and manifest verification. Focused repository identity validation passed three consecutive runs.
- Known P2 history remains: config hashes intentionally depend on exact YAML bytes; an earlier transient fail-closed repository-discovery error was not reproduced in the three R3 repetitions. No production anchor, private API, account mutation, order, real research result, or live/paper/shadow authority was added. Live remains blocked.
- At implementation close, the status was `OV1-000C_R3_REPAIR_COMPLETE_AWAITING_REPEAT_INDEPENDENT_AUDIT_003`. The owner-supplied repeat audit and closure are recorded above; this historical implementation receipt remains unchanged.

## OV1-000C R1 historical implementation handoff

- Typed governance contracts and the append-only JSONL hash-chain ledger retain preregistration, frozen search spaces and budgets, dataset/split identity, locked-OOS lifecycle, baseline/cost requirements, trial multiplicity, replay, and fail-closed promotion decisions.
- R1 closes the ten Audit-001 P1 findings with canonical contamination scope, split containment, global policy precedence, registered baseline/evidence lineage, verified Git/config lineage, stable multiplicity roots, a canonical stage graph, derived promotion events, semantic replay, and external-anchor-gated promotion. Production external anchoring remains unconfigured, so production promotion remains blocked.
- Synthetic-only R1 lifecycle and direct adversarial receipts are under `evidence/OV1-000C/R1_SYNTHETIC_ARTIFACTS/` and `evidence/OV1-000C/OV1-000C-R1_DIRECT_ADVERSARIAL_RESULTS.json`. No market data, real research result, trading alpha, or independent OV1-000C closure is claimed.
- R1 verification: 135 pytest tests and 135 unittest tests passed; Ruff check/format, mypy (65 source files), pip check, all 6 Draft 2020-12 schemas, all 13 YAML documents loaded twice, governance config validation, direct adversarial checks, synthetic ledger replay, and manifest validation passed. The R1 receipt contains the commands and results.
- The operational default ledger remains absent; no runtime trial history was fabricated. Live trading remains blocked.
- Exact status: `OV1-000C_R1_REPAIR_COMPLETE_AWAITING_INDEPENDENT_AUDIT_002`.
- Next critical-path task: `OV1-000C-INDEPENDENT-AUDIT-002`.
