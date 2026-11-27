# OV1 Options 5-Hour Autonomous Runtime v2 — final report

Mission: OV1_OPTIONS_5H_AUTONOMOUS_PAPER_RUNTIME_V2_001  
Execution date: 2026-10-29, Asia/Bangkok  
Mode: offline controlled fixtures only  
Product decision: AUTONOMOUS_OFFLINE_RUNTIME_PASS (G2 verified)  
Mission package: CLOSED

## Outcome

A user-runnable Python CLI now drives the real OV1 USDT risk authority, options lifecycle adapter, USDT journal and pinned Payoff Accounting v2. The completed command-line session processed a deterministic 80-hour simulated timeline, performed three approved long-call fixture lifecycles and settlements, rejected three unsafe candidate decisions, recorded two NO_TRADE decisions, and finished with 104.996000 USDT. A separate Decimal-only oracle independently reconstructed the cash balance. Process-level crash/restart, replay, duplicate and stop-race tests passed.

All prices, instrument fields, fee classifications and settlements in this runtime proof are controlled offline fixtures. This proves software behavior, not a current offer, exchange fill, executable strategy, trading Alpha or paper trading with a venue.

## G1–G4 scorecard

| Gate | Status | Closure | Evidence and limit |
|---|---|---|---|
| G1 — options mechanics | VERIFIED for this controlled offline USDT lifecycle | CLOSED | The focused regression suite exercises the actual authority, adapter, journal and pinned payoff v2 for entry, settlement and five daily-fee-exempt settlement scenarios, plus a conditional non-daily fee case. Earlier broader mechanics evidence remains reported from its prior receipt. |
| G2 — autonomous offline runtime | VERIFIED | CLOSED | Fresh CLI process run over 80.0 simulated hours; run, inspect and resume were separate processes; resume processed zero new events and preserved ending cash and event-log identity; crash/restart tests and the independent account oracle passed. |
| G3 — executable net EV | NOT ESTABLISHED | NOT CLOSED | Bybit source admission remains DATA_BLOCKED. The runtime does not acquire or admit market data and no Alpha claim is made. |
| G4 — live readiness | NOT AUTHORIZED | NOT CLOSED | No exchange connection, account access, order path, deployment, or capital operation was attempted. |

## Implemented path

New runtime: src/ov1/runtime/options_paper_offline.py  
New acceptance tests: tests/test_options_paper_offline_runtime.py  
Architecture and operator instructions: architecture_invocation_map.md and operator_quickstart.md

The CLI accepts only a strict JSONL controlled-fixture schema and exposes run, resume, inspect and stop commands. Run, resume, inspect and stop require explicit no-network and no-orders flags. There is no venue SDK or account client in the new entrypoint.

Actual OV1 components exercised:

- UsdtPaperRiskAuthority in src/ov1/risk/usdt_paper_authority.py.
- UsdtPaperLifecycleAdapter in src/ov1/execution/usdt_options_paper_adapter.py.
- UsdtPaperJournal in src/ov1/accounting/usdt_paper_journal.py.
- Payoff Accounting v2 at F:/quant/research/ov1_bybit_1d_call_causal_pq_001/payoff_repair_v2/payoff_accounting_v2.py, whose required SHA-256 is 60e3fa1e9cad8bb242c505bd2399ed34dc6dc601ddd306bad44eb10037f37d4b.

The runtime persists a fixture- and policy-pinned manifest, an append-only hash-chained orchestration event log, and one durable hash-chained journal per lifecycle. It uses a single-writer state-directory lock and a separate admission lock that serializes a stop request against a new risk approval. Resume rejects a changed fixture, policy, payoff dependency or corrupt journal rather than repairing or guessing.

## Account and risk reconciliation

The controlled first-entry fixture uses 100.0000 USDT, quantity 0.01 BTC, a recorded fixture ask of 235 USDT/BTC, a 5 USDT/BTC adverse tick, and the explicit standard option-fee assumption. The modeled execution price is 240; premium is 2.4000 USDT; entry fee is 0.1680; entry debit is 2.5680. A 0.0500 USDT one-tick reserve is included in risk load but never charged as PnL. Total initial risk load is 2.6180 versus the 5.0000 USDT cap.

The independent oracle, which does not import OV1 runtime, authority, adapter, journal or payoff code, parsed the fixture and recomputed the fee, debit, payoff and cash flows using Decimal:

| Cycle | Cash before entry | Entry debit incl. fee | Intrinsic credit | Cash after settlement |
|---|---:|---:|---:|---:|
| cycle-001; terminal 80,000 | 100.000000 | 2.568000 | 0.00 | 97.432000 |
| cycle-002; terminal 84,000 | 97.432000 | 2.568000 | 15.00 | 109.864000 |
| cycle-003; terminal 82,500 | 109.864000 | 4.868000 | 0.00 | 104.996000 |

Total entry debits were 10.004000 USDT, including 0.504000 USDT fees; total settlement intrinsic credits were 15.00 USDT. Risk-only reserves were excluded from cash movements. Reconciliation is 100.000000 - 10.004000 + 15.000000 = 104.996000 USDT.

The dynamic risk checks used 5% of current known NAV: 5.0000 USDT at 100.0000 NAV; after the first loss, 4.871600 at 97.432000 NAV; after the second cycle, 5.493200 at 109.864000 NAV. A 4.918000 risk load was rejected at the 97.432000 NAV because it exceeded the 4.871600 budget, then was permitted at 109.864000 NAV because it was below the 5.493200 budget. An additional decision while an open position had unknown NAV was NO_TRADE. No cash was debited for rejected candidates.

Settlement is fixture-only and daily-fee-exempt in the 80-hour run. Separately, focused tests verify the v2 conditional delivery fee for a non-daily fee classification. Fee classification must be explicit and is not inferred from time-to-expiry.

## Runtime, recovery and safety evidence

- Accelerated session: 80.0 simulated hours, 10 ordered input events.
- CLI run: 3 approved entries, 3 settlements, 3 risk rejections, 2 NO_TRADE decisions, final cash/NAV 104.996000 USDT.
- Resume: zero new events, same ending cash and runtime event-log SHA-256 40e5521bea1c1022e1d5d5e507adfa0c369a098364a679fe35688813b447bbd7.
- Safe-stop CLI demonstration: paused after a NO_TRADE event; durable HALT.requested was written; resumed process exited halted before any new risk approval.
- Crash/restart coverage: before risk, after approval/before entry, after debit, after open/before acknowledgement, before settlement, after settlement credit, after close/before acknowledgement, before shutdown and during replay.
- Integrity coverage: duplicate/conflicting IDs, duplicate settlement, reused cycle, out-of-order/early settlement, changed fixture, truncated journal, missing dependency/policy, wrong currency and competing writer.
- Adversarial repairs: explicit borrowing boolean/schema validation; reparse/hard-link state-path rejection; and interprocess stop-versus-entry serialization. Detailed review findings are in m16_adversarial_review.json.
- Zero-interaction evidence: CLI receipts show network_attempts=0, order_attempts=0 and external_data_accessed=false. A socket-guard regression also observed zero socket attempts. This is application/test instrumentation, not an external network firewall or packet capture.

One direct symbolic-link creation test was skipped because the Windows account lacks symbolic-link privilege (WinError 1314). A hard-link attack test and deterministic reparse-point guard test passed. M13's optional 15–60-minute real wall-clock heartbeat was not run; the 80 simulated hours are not represented as real uptime.

## Final verification

Python compilation exited 0. Final focused command:

    py -3.12 -m pytest -q -o addopts= tests/test_options_paper_offline_runtime.py tests/test_usdt_paper_lifecycle.py tests/test_options_paper_adapter.py tests/test_unified_paper_journal_expiry.py tests/test_risk_numeric_contract.py tests/test_paper_round_trip.py tests/test_paper_journal_api.py tests/test_paper_decision_loop.py tests/test_paper_bankroll_projection.py

Result: 191 passed, 1 skipped, 85 subtests passed in 48.75 seconds. The durable command output is test-results/final-focused-regressions.log. The independent oracle is independent_nav_oracle.py; its output is independent_nav_reconciliation.json.

Exact executable CLI example and operator instructions are in operator_quickstart.md. The recorded run and replay stdout, stderr, process state, runtime event log, and lifecycle journals are under runs/accelerated-soak-80h-v2. Stop evidence is under runs/operator-stop-demo-v2.

## Worktree preservation and change boundary

M00 recorded branch task/ov1-001-historical-live-readonly-feasibility, HEAD 4e83eff006ba53cd236db75bdb5a23eca3696d4d, and 848 pre-existing dirty/untracked entries. The prior mission manifest SHA-256 cd2d185199f14db73169667d6740217c1541cab37afbb06e038ec111d742f124 and fixture receipt SHA-256 1ea498ec3d6041be7f35e614d517066a81e17a742929335754b8da376184bf1a were verified in the preflight. No Git stage, commit, reset, clean, stash, push or other Git mutation was performed. Existing files outside this mission's newly created runtime/test/evidence paths were left in place; test-results/.last-run.json still matches its M00 baseline SHA-256. Protected M033 and sealed OOS contents were not opened.

The final read-only Git status comparison found the same 36 tracked dirty entries as the baseline, with zero tracked-status differences. The initial 848-entry snapshot was retained; its earlier full hash verification is recorded as M00 reported evidence rather than repeated against protected content during finalization.

Mission-owned additions are src/ov1/runtime/options_paper_offline.py, tests/test_options_paper_offline_runtime.py and the additive evidence directory for this mission. The evidence directory contains the test fixture, run and stop state, journals, CLI logs, independent oracle, operator quickstart, mission ledger, report and manifests. changed_paths_vs_baseline.json inventories the exact additions. No existing USDC, canonical, status, handoff, Harness or research implementation file was edited.

## Evidence classifications

- VERIFIED: final test command and results; CLI return codes; 80 simulated hours; durable event/journal hashes; zero runtime counters; dynamic risk outcomes; independent Decimal reconciliation; pinned payoff-v2 identity.
- REPORTED: historical broader G1 acceptance from the prior mission; prior 848-path hash verification captured at the earlier checkpoint.
- ASSUMED: controlled fixture contract, quote, fee class and terminal outcomes; no market observation or venue fill is represented.
- UNKNOWN: real Bybit listing/quote/depth, actual account fees, settlement classification for any contract, executable fill quality, and trading net EV.
- STALE / NOT USED: no May–August OOS or M033 outcome was read or used.

## Next product experiment

One prospective, no-order Bybit BTC-call shadow observation through the existing P/Q and USDT paper-account path, with a frozen ex-ante decision and later settlement comparison. Activate only after applicable Bybit source-use/retention rights are admitted and a fresh bounded owner grant covers the observation and settlement. Until then the empirical gate is DATA_BLOCKED and there is no eligible empirical experiment.
