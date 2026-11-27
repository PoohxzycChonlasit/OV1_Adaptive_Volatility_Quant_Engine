# OV1 Options 5H USDT Paper Lifecycle — Final Report

**Mission:** `OV1_OPTIONS_5H_USDT_PAPER_E2E_001`  
**Run date:** 2026-10-28 UTC  
**Implementation verdict:** **CORE E2E PAPER MECHANICS PASS** for controlled offline fixtures.  
**Empirical Bybit P/Q:** **DATA_BLOCKED**.  
**Trading Alpha:** **NOT ESTABLISHED**.

## Decision and boundary

The actual OV1 source path now completes the 100 USDT synthetic BTC long-call lifecycle through a dedicated USDT risk authority, append-only journal, and lifecycle adapter. Five daily-fee-exempt and five non-daily conditional-fee fixture cases completed, replayed, and reconciled to an independent Decimal oracle. Negative and adversarial tests reject invalid inputs before simulated exposure.

The scalar ask and fee index are controlled fixtures derived from the mission contract, not current or admitted market quotes. No venue, account, network, or order operation was used. The result proves paper-account mechanics only; it does not establish listing, executable fills, positive net EV, paper venue acceptance, or Alpha.

## Architecture and actual invocation path

```mermaid
flowchart LR
  T[Lifecycle test / receipt runner] --> A[USDT lifecycle adapter]
  A --> R[USDT risk authority]
  R --> V[Hash-pinned Payoff Accounting v2]
  R --> J[USDT append-only journal]
  A --> J
  J --> P[Replay reducer and final reconciliation]
```

The exercised path is `UsdtPaperLifecycleAdapter.precheck()` → `UsdtPaperRiskAuthority.authorize()` → pinned `candidate_payoff_from_terminal_prices()` → persisted `RISK_APPROVED` → `record_entry_only()` → `POSITION_OPEN` → pinned payoff-v2 settlement → `SIMULATED_SETTLEMENT` → `POSITION_CLOSED`. Reopening the journal replays the same event chain and does not repeat debit or settlement credit.

The USDT path is additive and currency-specific. Existing USDC modules and their interfaces were not edited. Payoff Accounting v2 was imported from its existing isolated location and checked against SHA-256 `60e3fa1e9cad8bb242c505bd2399ed34dc6dc601ddd306bad44eb10037f37d4b`.

## $100 fixture accounting

| Item | Controlled fixture value |
|---|---:|
| Starting NAV / available cash | 100.0000 USDT |
| Recorded ask assumption | 235 USDT/BTC |
| One adverse price tick | 5 USDT/BTC |
| Modeled entry fill | 240 USDT/BTC |
| Quantity | 0.01 BTC |
| Premium | 2.4000 USDT |
| Entry fee assumption | 0.1680 USDT |
| Entry debit | 2.5680 USDT |
| Separate one-tick risk reserve | 0.0500 USDT |
| Total risk load | 2.6180 USDT |
| 5% current-NAV risk limit | 5.0000 USDT |
| Cash after entry | 97.4320 USDT |
| Open-position NAV | Unknown without an admitted mark |

The entry fee and terminal fees are charged once. The risk reserve is a capacity constraint only; it is not deducted from cash or PnL. The minimum fixture position passes the configured 5% current-NAV gate. No currency conversion is allowed.

### Five terminal-price fixtures

Each row starts with an independent 100 USDT account and the same controlled entry fixture. Terminal prices are synthetic settlement assumptions, not observed prices.

| Terminal index assumption (USDT/BTC) | Daily-fee-exempt final NAV | Non-daily conditional delivery fee | Non-daily final NAV |
|---:|---:|---:|---:|
| 80,000 | 97.4320 | 0 | 97.4320 |
| 82,500 | 97.4320 | 0 | 97.4320 |
| 82,751.45 | 99.9465 | 0.124127175 | 99.822372825 |
| 83,000 | 102.4320 | 0.1245000 | 102.3075000 |
| 84,000 | 112.4320 | 0.1260000 | 112.3060000 |

The ten final NAVs and fee amounts match the independent Decimal calculations and the durable journals. Daily versus non-daily treatment is explicit in each fixture; no DTE inference is made.

## Safety, rejection, and recovery evidence

- Currency, premium units, quantity units, contract ticker metadata, explicit fee class, fixture provenance, quote time/freshness, quantity minimum/step, ask tick, displayed size, available cash, expiry, candidate identity, policy identity, and decision timestamp are validated.
- Unknown, malformed, future, stale, unadmitted, or mismatched evidence fails closed. The authority never receives terminal prices during precheck.
- Risk approval binds the full contract/quote candidate, risk-policy fields, Payoff v2 identity, account journal hash, and decision time. Candidate, policy, or clock mutation after approval rejects before entry.
- The journal validates event order, risk/entry arithmetic, settlement fees, final NAV, hash-chain integrity, and replayed cash. Duplicate entries/settlements cannot double debit or credit.
- Reducer and persistence failures roll back in-memory state. An uncertain append or post-write `fsync` failure faults the live journal; reopening replays exactly one durable entry before continuing.
- Network/HTTP and order capability traps passed in the focused tests. Receipt states zero exchange/API attempts. This mission invoked no network or exchange operations.

## Verification results

Final commands and outcomes:

```text
$env:PYTHONPATH='src'; py -3.12 -m pytest -q -o addopts= tests/test_usdt_paper_lifecycle.py
51 passed in 1.56s

$env:PYTHONPATH='src'; py -3.12 -m pytest -q -o addopts= tests/test_bankroll_risk.py tests/test_paper_round_trip.py tests/test_options_paper_adapter.py tests/test_paper_bankroll_projection.py tests/test_linear_usdc_settlement_ledger.py
128 passed in 38.99s

py -3.12 -m compileall -q src/ov1/risk/usdt_paper_authority.py src/ov1/accounting/usdt_paper_journal.py src/ov1/execution/usdt_options_paper_adapter.py tests/test_usdt_paper_lifecycle.py
exit 0
```

`ruff` and `mypy` were not available in this environment and were not installed. The final 10-case receipt was generated by `py -3.12 evidence/OV1-001/OV1_OPTIONS_5H_USDT_PAPER_E2E_001/run_fixture_receipts.py` at `2026-10-28T14:29:07Z`; receipt SHA-256: `1ea498ec3d6041be7f35e614d517066a81e17a742929335754b8da376184bf1a`.

Three bounded specialist reviews were used. Risk, journal/recovery, and safety findings were repaired and covered by regressions. The final safety review found no remaining issue; the ledger review confirmed the final malformed-cash validation fix. The earlier final risk-review call was unavailable due model capacity; its reported gaps were separately checked by the ledger reviewer and targeted tests.

## Worktree and files

Repository: `F:\quant\OV1_Adaptive_Volatility_Quant_Engine`  
Branch: `task/ov1-001-historical-live-readonly-feasibility`  
HEAD unchanged: `4e83eff006ba53cd236db75bdb5a23eca3696d4d`.

Created implementation and tests:

- `src/ov1/risk/usdt_paper_authority.py`
- `src/ov1/accounting/usdt_paper_journal.py`
- `src/ov1/execution/usdt_options_paper_adapter.py`
- `tests/test_usdt_paper_lifecycle.py`

Additive mission plan, baseline, runner, logs, and journals are under `evidence/OV1-001/OV1_OPTIONS_5H_USDT_PAPER_E2E_001/`. The initial Git status snapshot records 800 pre-existing entries. Final comparison retained all 800 baseline status entries; no baseline entries were missing or changed, and the ten preflight-hashed existing risk/accounting/USDC regression files still match. All additional status entries were mission-scoped implementation or evidence files. Git stage/commit/push/PR/merge operations were not performed.

Per-file SHA-256 values and the final worktree comparison are recorded in `final_manifest.json` and its `.sha256` companion. Earlier fixture run receipts remain preserved as historical checkpoints; the 14:29Z run is the final receipt for the repaired code.

## Mission gates M00–M13

| Gate | Status | Evidence |
|---|---|---|
| M00 Preflight | PASS | Root/branch/HEAD and 800-entry baseline recorded; existing relevant hashes checked. |
| M01 Architecture | PASS | Isolated USDT path preserves USDC denomination and behavior. |
| M02 Test-first contracts | PASS | Negative and lifecycle contracts in the focused suite. |
| M03 USDT account and risk authority | PASS | Explicit USDT units, no leverage, current-NAV 5% gate. |
| M04 Payoff v2 | PASS | Exact external module hash verified and invoked. |
| M05 Entry/open lifecycle | PASS | Actual adapter and journal produce approved debit and position state. |
| M06 Settlement/reconciliation | PASS | Ten daily/non-daily fixtures reconcile to independent Decimal references. |
| M07 Adversarial/negative contracts | PASS | Currency, units, metadata, policy, timing, sizing, provenance, and tamper rejection. |
| M08 Failure/restart | PASS | Duplicate, rollback, post-write uncertainty, replay, and restart cases. |
| M09 Durable evidence | PASS | Hash-linked journals and final receipt retained. |
| M10 Bounded scenario matrix | PASS | Five terminal assumptions × two explicit fee classes. |
| M11 Specialist review | PASS | Bounded risk, ledger, and safety reviews; findings addressed and rechecked. |
| M12 Final verification | PASS | 51 new-path tests, 128 existing USDC regressions, compileall. |
| M13 Decision/handoff | PASS | This report and final manifest preserve product boundaries. |

## Product status

- **Offline USDT paper mechanics:** PASS for controlled fixtures.
- **Existing USDC compatibility:** VERIFIED by 128 unmodified regression tests and unchanged preflight hashes.
- **Bybit demo/market observation:** NOT TESTED; no data-access authority or market request was used.
- **Bybit source rights and empirical P/Q:** DATA_BLOCKED, unchanged.
- **Real-market paper acceptance:** NOT ACCEPTED.
- **Independent net expected value / trading Alpha:** NOT ESTABLISHED.
- **Live trading:** NOT AUTHORIZED.

## One next product experiment

Run the already-defined single-origin Bybit BTC-call P/Q experiment only after applicable source-use rights are admitted and a valid bounded acquisition grant covers the new observation and post-expiry settlement check. Preserve the frozen selection/risk rules and treat one observation as pipeline evidence, not persistent Alpha.
