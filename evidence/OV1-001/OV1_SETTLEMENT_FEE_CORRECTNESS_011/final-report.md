# OV1 Settlement Fee Correctness 011 — Final Report

## A. Actual repository state

HEAD remains `3afe4bc6bbcf227800cb0a6db17d496ec7eb8552` on `task/ov1-001-historical-live-readonly-feasibility`. The mission-011 evidence directory and M007 directory exist now; there was no M008 or `OV1_PSTAR_OUTCOME_AUTHORITY_DECISION_008` evidence directory in the starting checkout. The worktree already contained unrelated market-capture/Tardis edits and evidence. This mission changed only `tests/test_s2_cost_evaluator.py` and added this mission's evidence. Production fee logic and M007 files were not changed.

## B. Root cause and applicable source truth

M007's snapshot and final report used a matching-future `index_price` as a proxy expiry price, then charged the uncapped base delivery fee and applied 12.5% to entry premium. Its actual expiry fee and cost reporting therefore used the wrong cap basis and treated an illustrative proxy fee as fixed. There is no executable M007 report builder in `src/` or `tools/`; `economic-snapshot.json` and `final-report.json` section I are the report consumers. The current S2 evaluator derives each ITM leg and settlement-price-dependent fee from the public scenario terms correctly, so no production-code edit is justified.

The current Fees page separates BTC/ETH Daily Options at 0% from USDC Linear Options at 0.015% with a 12.5% cap. It was updated 2026-09-25 10:24 UTC; Linear USDC Options was updated 2026-09-15 10:24 UTC. Product-specific wording says the usual fee applies to an ITM option, OTM options expire worthless, and the generated matching future incurs no additional delivery fee. The existing truth pack applies this public scenario prospectively after 2026-10-07T03:13:52Z for research decisions and expiries; that boundary is source-evidence availability, not an exchange effective date. The actual fee effective-from date and pre-boundary historical applicability remain UNKNOWN. Owner-effective tier/waiver and the owner's daily-option exemption status remain UNKNOWN. See the [Fees page](https://support.deribit.com/hc/en-us/articles/25944746248989-Fees), [Linear USDC Options](https://support.deribit.com/hc/en-us/articles/31424932728093-Linear-USDC-Options), and local source review in the evidence bundle.

## C. Exact fee formula and units

For quantity q BTC and settlement price S USDC/BTC, call intrinsic is `q × max(S−K, 0)` USDC and put intrinsic is `q × max(K−S, 0)` USDC. Each ITM leg's fee is `min(0.00015 × S × q, 0.125 × that leg's intrinsic USDC)`, summed per ITM option leg. BTC_USDC multiplier is 1 BTC per contract, so 0.01 BTC = 0.01 contract. Price × BTC yields USDC. The expiry-intrinsic cap is a labeled derivation from the product page's statement that only intrinsic value settles; the fee page does not print this equation verbatim.

## D. M007/M008 reconciliation

The M008 values supplied in this mission prompt match M007's retained inputs: premium 11.65 USDC, public entry-fee scenario 0.50100027 USDC, and pre-delivery cost 12.15100027 USDC. No M008 receipt was present in the checkout. At proxy S = 83501.44 USDC/BTC and K = 83500, q = 0.01 BTC, call intrinsic is 0.0144 USDC and the put is OTM. The base fee is 0.125252160 USDC; 12.5% of intrinsic is 0.0018000 USDC; the illustrative fee is therefore 0.0018 USDC. Corrected known-through-expiry scenario cost is 12.15280027 USDC. M007's 12.27625243 total overstates it by 0.12345216 USDC. The proxy is not the expiry TWAP and this is not a realized fee.

For C = 12.15100027 USDC, K = 83500 and q = 0.01 BTC, the call base/cap crossover is 83600.3203844613536 and the put crossover is 83399.9200958849381 USDC/BTC. Cap-branch candidate roots lie outside their cap regions. The valid state-dependent terminal breakevens are 84727.80919837975696 (upper/call) and 82272.55908913662951 (lower/put) USDC/BTC. No-delivery-fee roots are 84715.100027 and 82284.899973. Full calculations are in `fee-reconciliation.md`.

## E. Regression tests and calculations

Added focused deterministic cases cover the exact near-strike call and put caps, opposite-leg OTM exclusion, ATM zero fee, base-region and deep-ITM fees at changing settlement prices, BTC quantity scaling, BTC/contract/USDC units, exact matched expiry, public future marks not serving as account positions, no second fee on the generated future, invalid/non-finite delivery prices, and duplicate fee-leg rejection. Existing tests already cover missing payoff terms as unavailable and mismatched expiry rejection. Focused pytest passed: 65 tests.

## F. Future-netting limitations

The product documentation says an existing same-expiry future can net against an option-generated position, and the generated future itself has no second delivery fee. The evaluator has no account-position input. Public matching-future market data is not an owned position, so existing-position netting and its exact unsettled fee effect remain UNKNOWN. No fee amount was invented for that case.

## G. Independent critique

The independent read-only mathematical review agreed with the per-leg formula, the 0.0018 USDC proxy-case fee, and the corrected breakeven roots; it found no demonstrated production fee-logic defect. It also confirmed that generated-future no-double-fee is supported while owner fee tier, historical applicability, and account-position netting remain unresolved. The review receipt is `independent-review.json`.

## H. Verification and evidence hashes

Focused pytest: 65 passed; focused Ruff, formatting, settlement-source strict mypy, compile, schema validation (6 passed), project preflight, and task diff check passed. Repository-wide Ruff remains failed with 75 findings, all in inherited Tardis streaming source/test files and none in the changed test. Repository-wide strict mypy remains failed with 472 errors across 22 files; none are in the added regression block. The detailed command record is `verification.json`; hashes are frozen in `frozen-hashes.json`.

## I. Git / manifest closure

No paths were staged and no commit was created. The global integrity manifest already failed before this mission because inherited manifest entries, inherited hash mismatches, and unrelated untracked evidence require broader reconciliation. The task's test edit adds another current hash mismatch until global manifest ownership is resolved. Staging or rewriting unrelated paths would violate the scope and preserve-state constraints.

## J. Completion verdict

**PARTIAL.** Mathematical reconciliation, the requested deterministic regressions, and task evidence are complete. The production fee implementation is correct under the documented public-scenario interpretation, so it was left unchanged. Closure is not fully commit-ready because required repository-wide Ruff/mypy and the global manifest fail on unrelated inherited work; no unrelated repair or staging was authorized.

Preserved gates: S2 = FROZEN; SOURCE_ADMISSION = NOT_ADMITTED; PSTAR_ADEQUACY = NOT_ASSESSED; VALIDATED_ALPHA = NO; VALIDATED_EXECUTABLE_EV = NO; LOCKED_OOS = PROTECTED; LIVE = BLOCKED.

## K. One next critical-path mission

Run a bounded causal physical-outcome authority and adequacy decision for BTC_USDC P*, using only evidence whose point-in-time provenance and expiry semantics can be established. Keep source admission and OOS protection unchanged until that evidence passes its gates.
