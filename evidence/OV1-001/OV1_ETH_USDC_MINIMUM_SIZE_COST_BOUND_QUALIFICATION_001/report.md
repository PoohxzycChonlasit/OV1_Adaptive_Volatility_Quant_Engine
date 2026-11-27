# OV1_ETH_USDC_MINIMUM_SIZE_COST_BOUND_QUALIFICATION_001

**Qualification status:** CLOSED as a bounded offline conditional-risk and cost-separation experiment.  
**Primary result:** `CONDITIONAL_LONG_OPTION_LOSS_BOUND_VERIFIED`; `PUBLISHED_ETH_USDC_LONG_LOSS_BOUND_QUALIFIED = NOT_ESTABLISHED`.  
**Decision quantity:** 0 ETH / 0 contracts; prior `COST_BOUND_INSUFFICIENT` screen remains in force.  
**Product state:** overall paper MVP NOT CLOSED; PAPER_ENGINE_READY NOT ESTABLISHED; Alpha NOT VALIDATED; S1 eligible windows 0/100.

## Scope and method

This analysis reused the prior frozen 15-case synthetic grid and its fee/risk calculator without changing the original inputs, source observations, tests, or evidence package. The supplement independently recomputed entry debit, reserve, risk load and cash for all 15 structures, then checked all 45 synthetic exit rows, the 15 no-fill controls, the 15 at-strike worthless-expiry controls, and all positive-intrinsic delivery-fee rows. It made zero HTTP requests and opened zero WebSocket sessions. No protected data or market observations were accessed; no Alpha evaluation was run.

All scenario prices, executions and outcomes are `SYNTHETIC_ESTIMATE`. The hypothetical Put and Straddle use the captured Call's unit assumptions because no matching Put metadata exists in the admitted exact-instrument receipt. They do not represent current quotes, executable orders, fills, or strategy results.

## Contract and fee evidence levels

| Item | Evidence | Qualification |
|---|---|---|
| Exact option | Raw `public/get_instrument` response for `ETH_USDC-11NOV26-2420-C`, HTTP 200, requested 2026-11-09 05:19:55.354723Z, SHA-256 `6d9cefe9099f04a5ce0c52f7fc7350ac144a1e56f4e72818ce3a9b9bdcc16d94` | VERIFIED instrument identity, Call type, linear type, ETH base, USDC quote/settlement, strike, expiry, raw `contract_size=1.0`, `min_trade_amount=0.1`, tick rules, and instrument `taker_commission=0.0003`. Existing parser maps this to 1 ETH/contract and 0.1 ETH minimum/increment; that mapping is existing model behavior, not newly confirmed by the blocked API Guidance page. `lot_size=10` semantics remain UNKNOWN. |
| Premium units | Raw currency fields plus existing parser/model | Existing model interprets option price and tick as USDC per ETH. The modeled minimum is 0.1 ETH = 0.1 contracts under the 1 ETH/contract mapping. |
| Matching Put | No matching Put in the admissible exact-instrument capture | UNKNOWN. Put and Straddle rows are synthetic unit assumptions only. |
| Published standard trading fee | Existing local truth reports 3 bps with a 12.5% option-premium cap; the raw instrument has `taker_commission=0.0003` | REPORTED formula, not recaptured as current official schedule. The earlier Fees page GET returned HTTP 403; its raw challenge body is preserved and was not retried. The formula model is `min(0.0003 × index, 0.125 × option premium) × quantity`. |
| Fee minimum, fee rounding, and lot counting | Not established in the captured material; paper model has no minimum or venue rounding | UNKNOWN. Decimal values in this analysis are exact model outputs, not a claim about venue rounding. |
| Account-effective fees and margin mode | No private account evidence was used | UNKNOWN. Local account documentation reports full premium payment under Standard Margin and allows Portfolio Margin to liquidate long-only positions; this does not establish the owner's mode or effective fees. |
| Expiry settlement and delivery fee | Existing local truth reports linear USDC intrinsic settlement and a 0.015% delivery-fee row capped at 12.5% of option value. Its detailed daily rule is BTC-focused. | REPORTED sensitivity only. ETH daily applicability, exact ETH transaction accounting, and absence of standalone liabilities remain UNKNOWN. The blocked product page returned HTTP 403; no retry was made. The reported no-second-fee treatment for the generated future is not re-established for this exact ETH scope. |
| Liquidation, collateral, or other account charges | Existing local fee/margin summaries describe possible liquidation and cross-collateral charges | Applicability to this owner/account is UNKNOWN. No amount was set to zero in the product-wide qualification. |

The existing source capture made four public GET attempts total: three approved support pages returned 403 challenge responses; the exact instrument request returned 200. No retry, redirect, fallback, or other endpoint was used in this mission. The remaining fifth attempt was not used. See `liability_matrix.json` for source URLs, response hashes, claim scope and each liability classification.

## Conditional loss proof and what remains unbounded

For one or more fully paid long-option legs, let `D` be the actual entry cash debit including the premium paid and entry fees; let `X ≥ 0` be nonnegative exit or settlement proceeds, and let `F` be fees deducted from those proceeds. If `0 ≤ F ≤ X` and there is no other external liability:

```text
cash_T = cash_0 - D + X - F
loss   = D - (X - F) ≤ D
```

If an early exit does not fill, the option remains open, proceeds and exit fees for that unfilled close are zero, and the risk reserve remains allocated. The non-fill itself adds no loss. If the option later expires worthless, loss equals `D`; an ITM proceeds-deducted fee can reduce but not increase the remaining proceeds under the stated cap scenario. This is a mathematical result under its explicit assumptions, not proof that Deribit's current ETH daily product/account rules satisfy every assumption.

The uncertainties have different effects:

- **Maximum loss:** exit depth and price impact do not by themselves make a fully paid long option's loss exceed the paid debit; a non-fill can leave the position open until the worthless-expiry case. However, no admissible ETH-specific official product/fee evidence here excludes every standalone settlement, minimum-fee, liquidation, or account liability. The actual fee debit also lacks a product-wide current ceiling in the admitted evidence. Therefore the product-wide maximum-loss bound is **NOT ESTABLISHED** and cannot support decision-grade sizing.
- **Early-exit value and net EV:** actual bid depth, impact, fill probability, timing, owner-effective fees, and fee minima/rounding remain unbounded. Those gaps prevent reliable early-exit proceeds and net-EV estimates. They are not an independent proof of loss beyond entry debit under the conditional assumptions above.
- **Risk reserve:** the adapter's one-tick reserve is added once to aggregate risk load; it is not an additional cash debit, fee, or P&L loss. No risk-accounting defect was found.

## Recalculation of the frozen synthetic grid

For each leg the existing model uses `ask debit + one adverse entry tick + published-standard fee scenario` as cash debit and conditional worthless-expiry loss. It adds a separate one-tick-per-leg policy reserve to risk load. The spread is already represented by the ask/bid prices in the prior exit screen and was not charged twice.

| Synthetic structure / premiums | Entry debit and conditional worthless loss | Separate reserve | Aggregate risk load | Cash after entry | 5 USDC scenario screen |
|---|---:|---:|---:|---:|---|
| Call / Put, ask 5 | 0.5850 | 0.0200 | 0.6050 | 99.4150 | Within |
| Call / Put, ask 20 | 2.0926 | 0.0200 | 2.1126 | 97.9074 | Within |
| Call / Put, ask 40 | 4.0926 | 0.0200 | 4.1126 | 95.9074 | Within |
| Straddle, 20 + 20 | 4.1852 | 0.0400 | 4.2252 | 95.8148 | Within |
| Straddle, 20 + 40 or 40 + 20 | 6.1852 | 0.0400 | 6.2252 | 93.8148 | Over cap |
| Straddle, 40 + 40 | 8.1852 | 0.0400 | 8.2252 | 91.8148 | Over cap |

Across all 15 cases, 12 pass and 3 exceed the modeled 5 USDC risk ceiling. This is conditional on the frozen modeled costs; the global decision remains quantity zero because the product/account cost bound is incomplete. The prior algebraic thresholds remain unchanged: a single leg at 48.8 ask has 4.9926 USDC modeled risk and the next 49.0 tick has 5.0126; an equal-premium Straddle at 23.8 per leg has 4.9852 and the next 24.0 tick has 5.0252. These are not observed prices or current affordability evidence.

At the strike (`S_T=2420`), every leg has zero intrinsic value. The 15 worthless-expiry controls reconcile final cash to `100 - D`, net P&L to `-D`, and post-close open risk to zero. While the position is open after a no-fill, its modeled risk load remains `D + reserve`; the policy reserve releases only on close/expiry in the sensitivity accounting. Actual additional liabilities remain UNKNOWN in each scenario.

The existing expiry grid contains 24 positive-intrinsic rows. All 24 reconcile as `initial cash - entry debit + gross intrinsic proceeds - delivery-fee sensitivity`; the sensitivity fee is no greater than gross proceeds under the reported cap formula. Zero-intrinsic rows carry zero delivery-fee sensitivity. No delivery fee is double-counted as a separate debit. This tests the arithmetic of a reported scenario and does not establish ETH daily fee eligibility.

An illustrative early-exit row shows why this must stay separate from the maximum-loss proof: synthetic `CALL_5` entry debit is 0.5850 USDC; the assumed 4.8 bid yields 0.48 gross proceeds, 0.06 modeled exit fee and 0.42 net proceeds, for -0.1650 round-trip P&L. Two added impact ticks yield -0.2000. Neither impact scenario bounds actual depth or fill. A non-fill instead leaves the option open and does not book these proceeds or fees.

## Verification, integrity and disposition

- **Focused regressions:** 15 passed: the unchanged previous grid suite plus the new qualification tests. Coverage includes all 15 entry reconciliations, all 45 synthetic exit rows, 15 early-exit non-fills, 15 worthless-expiry cases, 24 positive-intrinsic fee sensitivities, source-body hashes, zero-quantity status, and reserve/cash separation.
- **Targeted checks:** Ruff lint PASS; Ruff format check PASS; mypy PASS for the two new files with imported legacy modules followed silently; compilation PASS.
- **Independent evidence integrity:** the previous fee/risk mission manifest verified 9/9 against its pre-mission state. That exact `PROJECT_STATUS.md` is preserved as `project_status_before.md` (SHA-256 `e2e60021c027c8da7352266bf7d7243e48ada6dc81c645110aaadc4c454955fb`). The older primary-source-capture manifest verified 30/34 current worktree entries; four working copies differ (`HANDOFF.md`, `PROJECT_STATUS.md`, `src/ov1/execution/eth_usdc_options_paper.py`, `src/ov1/market/deribit/eth_usdc_options.py`). The historical manifest was not edited. The four raw source-response digests match the existing capture receipts and are rechecked in this bundle.
- **Safety:** 0 new HTTP requests, 0 WebSocket sessions, no private API, wallet, orders or capital; no M033/OOS or quarantined Mission013 access; no strategy evaluation or Alpha claim. Normal mode remains NO_TRADE.
- **Changes:** one offline supplement tool, one focused test module, and this mission's evidence bundle. No production fee/risk code changed because no implementation defect was demonstrated. Original grid inputs, fixture observations and prior mission artifacts remain unchanged.

**VERIFIED:** conditional loss algebra, the frozen synthetic arithmetic, cash/reserve separation, proceeds-fee reconciliation, raw response hashes, and focused tests.  
**REPORTED:** current local truth summaries for the published standard fee and linear-USDC settlement mechanics.  
**UNKNOWN:** current authoritative fee/product text for ETH daily options, account-effective fees and mode, minimum/rounding/lot fee semantics, exact Put metadata, ETH delivery-fee applicability, standalone liabilities, actual exit impact/depth/fill, and current market affordability.

**This bounded qualification is CLOSED.** The product-wide cost bound and decision quantity are not qualified; the overall paper MVP remains NOT CLOSED, PAPER_ENGINE_READY remains NOT ESTABLISHED, and Alpha remains NOT VALIDATED.

**Exactly one next product experiment:** `OV1_ETH_USDC_ETH_DAILY_LONG_OPTION_LIABILITY_CONFIRMATION_001` — a single narrow qualification of whether ETH daily linear-USDC option expiration and any generated matching future can create standalone charges beyond fully paid premium and fees deducted from proceeds. Keep it WAITING_FOR_EVENT until an admissible official source body is available through an already authorized path or supplied as rights-cleared evidence; do not repeat the blocked 403 requests or start a generic fee audit.
