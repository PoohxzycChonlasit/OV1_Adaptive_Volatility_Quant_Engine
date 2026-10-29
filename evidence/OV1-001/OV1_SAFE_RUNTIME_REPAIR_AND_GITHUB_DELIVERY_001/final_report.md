# OV1 Safe Runtime Repair and GitHub Delivery

- Mission: `OV1_SAFE_RUNTIME_REPAIR_AND_GITHUB_DELIVERY_001`
- Authorization expiry: `2026-10-29T09:00:00Z`
- Classification: offline synthetic paper-runtime engineering; no trading evidence
- Isolated checkout: `F:\quant\ov1-safe-runtime-repair-delivery-001`
- Base commit: `1388ffa98f69403d79c34a862f8cf89e5fd0344e`
- Target branch: `task/ov1-001-historical-live-readonly-feasibility`

## Repairs

- Risk authority now rejects absent, falsey-nonboolean, and otherwise invalid exposure flags; only exact policy booleans and `uses_borrowing=False` can pass the paper risk gate.
- Runtime recovery reconciles durable entry journals before halting, serializes recovered precheck/risk approval through the risk-admission lock, observes halt requests, and preserves the risk decision identity/status through replay.
- The offline runtime uses the public risk package lazily while preserving the package exports; this prevents the bounded USDT path from importing unrelated market/research engines at module import time.
- The adapter restores the persisted approval or rejection decision from the journal when recovering lifecycle state.
- Independent fee-oracle evidence was corrected additively: entry trading fee cap is 7% of option trade price; the 12.5% cap applies to delivery fee. The original oracle evidence remains retained. The controlled soak fills are index-fee-bound, so the aggregate result is unchanged; a low-premium fixture exposes a 0.055 USDT overcharge in the old oracle.

## Verification

- Focused tests: `PYTHONPATH=src py -3.12 -m pytest -q -o addopts= tests/test_usdt_paper_lifecycle.py tests/test_options_paper_offline_runtime.py tests/test_risk_numeric_contract.py`
- Result: **140 passed, 1 skipped, 85 subtests passed**.
- Compilation: eight scoped Python source/test files compiled successfully.
- Offline CLI soak: `COMPLETED`, 80 simulated hours, initial NAV 100.0000 USDT, final NAV 104.996000 USDT; 3 approved entries, 3 risk rejections, 2 no-trade decisions, 3 settlements.
- Independent Decimal reconciliation: `100 - (2.568 + 2.568 + 4.868) + 15.000 = 104.996 USDT`; final journal and run-event hashes are recorded in the CLI receipt.
- Safety counters: 0 network attempts, 0 order attempts, `external_data_accessed=false`.
- The low-NAV case rejects risk load 4.918000 USDT against the current 5% budget 4.87160000 USDT.

These are synthetic engineering fixtures. They do not establish option-market feasibility, positive expected value, or trading Alpha.

## Isolation and delivery scope

Work was performed in a detached sparse worktree rooted at the authorized target-branch base. Only the allowlisted G1/G2 modules, focused tests, their public API dependency, and this mission's evidence are materialized for delivery. The original checkout was not modified by this mission. Protected outcome data was not materialized into this isolated worktree; no market-data request, exchange order, or account operation was made.

The task branch was fetched and checked before staging; local base, fetched target and current remote target all matched `1388ffa98f69403d79c34a862f8cf89e5fd0344e`. Commit and push are reported by the final delivery message; this pre-commit evidence does not predict or embed a self-referential commit hash.
