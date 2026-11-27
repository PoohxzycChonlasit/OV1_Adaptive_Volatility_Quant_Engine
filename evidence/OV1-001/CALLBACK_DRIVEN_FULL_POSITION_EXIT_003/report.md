# CALLBACK_DRIVEN_FULL_POSITION_EXIT_003

**Bounded experiment:** `VERIFIED / CLOSED` for the controlled local fixture replay.  
**Overall product:** `OV1_REAL_MARKET_PAPER_TRADING_MVP` remains `NOT CLOSED`.  
**Classification:** synthetic fixture estimates / `NON_ALPHA_ENGINEERING_PROBE`.

## Objective and result

The experiment started from one fully filled 0.1 ETH synthetic ETH_USDC long-call position and opened a persistent full-position SELL intent through `PersistentPendingOrderBookCallback`, the existing ETH_USDC paper adapter, and the hash-chained `PaperJournal`. The exit intent stayed pending when the next contiguous book update showed only 0.05 ETH bid depth. After a process restart, the next fresh, linked update showed 0.1 ETH bid depth, enough for the whole position. The evaluator walked the actual displayed bid depth, then subtracted one 0.20 USDC/ETH effective tick from its 2.40 weighted bid average. It emitted one `ESTIMATED_FULL_FILL` at 2.20 USDC/ETH. No price-touch-only fill or partial exit was recorded.

All fills are synthetic estimates from the authorized local fixture. The experiment did not access public or private APIs, submit exchange orders, deploy real capital, read M033/OOS, or change strategy behavior. Normal strategy mode remains `NO_TRADE`; this result establishes no real-market execution, executable edge, Alpha, or trading readiness.

## Controlled callback chronology

1. The stale-clock callback was rejected before changing the journal.
2. The existing 0.1 ETH position and 0.47 USDC position-risk reservation remained open; a full-size SELL intent was durably opened with zero cash and order-risk reserves.
3. A fresh contiguous update with 0.05 ETH bid depth (`change_id=103`) was recorded as `NO_MARKETABLE_DEPTH`. The exit stayed pending and the position, cash, cost basis, fees, realized P&L, and position risk did not change.
4. An exact duplicate of that no-fill event replayed as a no-op.
5. The adapter and callback restarted from SQLite. Out-of-order, mismatched-instrument, and unverified-continuity events were rejected without journal mutation.
6. The valid linked update (`change_id=104`) had 0.1 ETH bid depth, prior index evidence, and passed the event-bound clock/freshness checks. The full exit estimate closed the position.
7. After a second restart, the duplicate close callback was a terminal no-op. A second close intent was rejected because there was no longer an open filled position.
8. Partial SELL status, fee mismatch, and command cash-accounting mismatch were rejected. The full journal projection reconciled through the terminal FILLED state.

The durable event sequence and after-state for every journal record are in [`timeline.json`](timeline.json); the callback-level and adapter-level receipts are in [`receipts/`](receipts/). [`paper-journal.sqlite3`](paper-journal.sqlite3) is the isolated fixture journal used for restart and read-only replay verification.

## Ledger reconciliation

The starting capital was 100.00 USDC and the aggregate paper risk cap was 5.00 USDC. The fully filled entry used 0.1 ETH, 1 ETH per contract, 4.00 USDC/ETH synthetic premium, 0.05000 USDC modeled entry fee, and 0.47 USDC reserved position risk. Before the exit, cash was 99.55000 USDC and cost basis was 0.45000 USDC.

| Durable journal event | Cash (USDC) | Reserved cash | Position (ETH) | Cost basis (USDC) | Fees paid (USDC) | Realized net P&L (USDC) | Position risk | Open-order risk | Aggregate risk |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 1 `SESSION_OPENED` | 100.00000 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| 2 `PAPER_ORDER_OPENED` (entry) | 100.00000 | 0.45000 | 0 | 0 | 0 | 0 | 0 | 0.47000 | 0.47000 |
| 3 `PAPER_ORDER_EVALUATION` (entry) | 100.00000 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| 4 `PAPER_DECISION` (entry) | 100.00000 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| 5 `PAPER_BUY_OPEN` | 99.55000 | 0 | 0.10000 | 0.45000 | 0.05000 | 0 | 0.47000 | 0 | 0.47000 |
| 6 `PAPER_ORDER_STATUS` (entry FILLED) | 99.55000 | 0 | 0.10000 | 0.45000 | 0.05000 | 0 | 0.47000 | 0 | 0.47000 |
| 7 `PAPER_ORDER_OPENED` (exit PENDING) | 99.55000 | 0 | 0.10000 | 0.45000 | 0.05000 | 0 | 0.47000 | 0 | 0.47000 |
| 8 `PAPER_ORDER_EVALUATION` (0.05 ETH depth) | 99.55000 | 0 | 0.10000 | 0.45000 | 0.05000 | 0 | 0.47000 | 0 | 0.47000 |
| 9 `PAPER_ORDER_EVALUATION` (full estimate) | 99.55000 | 0 | 0.10000 | 0.45000 | 0.05000 | 0 | 0.47000 | 0 | 0.47000 |
| 10 `PAPER_DECISION` (close) | 99.55000 | 0 | 0.10000 | 0.45000 | 0.05000 | 0 | 0.47000 | 0 | 0.47000 |
| 11 `PAPER_SELL_CLOSE` | 99.74250 | 0 | 0 | 0 | 0.07750 | -0.25750 | 0 | 0 | 0 |
| 12 `PAPER_ORDER_STATUS` (exit FILLED) | 99.74250 | 0 | 0 | 0 | 0.07750 | -0.25750 | 0 | 0 | 0 |

The close estimate received 0.22000 USDC gross for 0.1 ETH at 2.20 USDC/ETH and paid 0.02750 USDC modeled exit fees, for 0.19250 USDC net proceeds. Against the 0.45000 USDC entry cost basis, realized net P&L was −0.25750 USDC. Entry plus exit fees were 0.07750 USDC. Final cash was 99.74250 USDC; position, cost basis, reserved cash, outstanding order risk, position-risk reservation, and aggregate risk were all zero. The exact configured fee policy was used; its match to an account-effective live fee tier is not established.

The entry evaluation/decision projections (rows 3–4) are intermediate records in the same atomic fill transaction. The final post-commit entry state is the filled position in row 6. The exit evaluation/close decision/sell fill/FILLED status (rows 9–12) are also committed together in one SQLite transaction; the intermediate projections do not become independent committed ledger states.

## Verification

- Focused scoped regression: **52 passed, 5 deselected** across the ETH_USDC paper, book-stream, event-driven paper-gate, and public-acceptance suites. The selected set includes the full-position restart/idempotency/accounting replay, fee/cash discrepancy guards, the parser-backed callback restart regression, and the book-stream sequence-gap regression.
- The five deselected legacy tests require fixed authorization dates that expired on 2026-11-06. An unfiltered run showed the four Mission009 stream tests failing with `AUTHORIZATION_EXPIRED` and the Mission010 entrypoint fixture failing its expired authorization guard. The expiry was not extended and those tests were not rewritten.
- Targeted mypy passed for the paper ledger, ETH_USDC paper adapter, and callback runtime bridge. Python compilation passed for those modules and the new regression module. Targeted Ruff checks (`F,I,B,UP,SIM`) passed for the changed source and regression files.
- An additional whole-file `ruff format --check` did not pass because it proposed broad reformatting across the already-dirty source/test files, including unrelated regions. No bulk formatting was applied.
- The separate 30 pre-existing Mission008 CLI typing errors were not included or modified.

## Delivery and limits

Implementation and tests are local and uncommitted. No Git paths were staged; no commit, push, PR, merge, or deployment was performed. Pre-existing dirty paths and worktrees were preserved. See [`verification.json`](verification.json) and [`SHA256SUMS.txt`](SHA256SUMS.txt) for commands, outcomes, and file hashes.

**One next product experiment:** `OV1_ETH_USDC_CONTRACT_AND_EFFECTIVE_FEE_QUALIFICATION_001` — qualify the ETH_USDC contract multiplier and account-effective exit-fee schedule from currently authorized primary evidence before comparing any paper exit economics to real-market costs. Any new public lookup requires a distinct owner grant.
