# M01 / M04 Two-Leg Risk Reconciliation

**Mission:** `OV1_G3_TWO_LEG_RISK_FEASIBILITY_RECONCILIATION_001`
**Prepared:** `2026-10-29T15:07:36Z`
**Branch:** `task/ov1-g3-execution-first-20261029`
**Starting local and verified remote head:** `756c8401ccb4e90bcd233078292d13f8345f041d`
**Status:** Symbolic two-leg arithmetic verified; M04 observation not run; G3 remains `DATA_BLOCKED`.

The existing bounded G3 authorization remains valid through `2026-11-01T00:00:00Z` and covers
minimal in-scope research/offline edits, bounded tests, explicitly reviewed mission-owned staging,
commits, and normal pushes to this dedicated task branch. It does not authorize acquisition,
merge, pull request, or deployment; those actions are not part of this delivery.

## Objective and scope

Resolve the difference between M01's one-long-option affordability calculation and M04's
same-strike long call plus long put under one shared 5% risk cap. This receipt is additive. The
frozen [M04 v1 specification](M04_FROZEN_SINGLE_OBSERVATION_SPEC.md) was not edited, and no v2
strategy specification was needed.

The new independent Decimal model and tests do not call the accepted paper runtime, an exchange,
an account, a wallet, or an order API. No market data or protected M033/OOS material was accessed.
No leverage, borrowing, short legs, or currency conversion is modeled.

## Verified assumptions

| Input | Verified assumption | Basis |
|---|---|---|
| Scenario NAV and risk | 100 hypothetical USDC; 5% = 5 USDC total risk budget | M01 model/result and frozen M04 v1; scenario assumption, not an account balance or newly calibrated owner policy |
| Structure | One call and one put, same strike, equal quantity, 0.01 contract minimum per leg | Frozen M04 v1; BTC contract multiplier is 1 BTC/contract |
| Quote currency | USDC premium and USDC settlement | Deribit BTC Linear USDC contract documentation |
| Tick and stress | 5 USDC/BTC in the tested premium band; one mandatory adverse tick on each leg, plus 0/1/5 extra ticks per leg | M04 v1 and Deribit BTC Linear USDC tick schedule |
| Entry fee | Standard taker 3 bps, capped at 12.5% of each leg's premium; where index input is absent, use the full 12.5% cap as a conservative upper bound | Current published fee schedule reviewed 2026-10-29; formula derived from published rate and cap |
| Combo discount | None applied | Deribit states same-direction option combinations such as straddles do not receive the buy/sell combo fee discount |
| Reserve | 0.50 USDC once across the pair; zero-reserve sensitivity also reported | M01/M04 illustrative stress, not policy or calibrated cost |
| Actual account state | Actual USDC NAV, account fee tier, live quotes, depth, and execution evidence are unknown | No account or market data was accessed |

The fee equation applied independently to each long leg is
`quantity_BTC * min(0.0003 * index_USDC_per_BTC, 0.125 * execution_premium_USDC_per_BTC)`.
Without an index input, the model uses `quantity_BTC * 0.125 * execution_premium` as an upper
bound. The equation is derived from the published rate and cap; it is not represented as an
observed fee. Delivery fees do not increase the OTM worst-case paid-loss path; M04's P-value
calculation still requires its specified P-weighted ITM delivery fee.

## Reconciliation result

M01 spends the full 5 USDC scenario budget on one leg. With a 395 USDC/BTC hypothetical ask,
one adverse 5-USDC tick produces a 400 USDC/BTC stressed execution price, 4.00 USDC premium,
0.50 USDC fee-cap upper bound, and 4.50 USDC paid loss. Adding the 0.50 reserve reaches the
5.00 risk cap.

For M04, applying that same one-leg amount independently to both legs would double-allocate the
budget. At hypothetical asks of 395/395, both legs stress to 400 USDC/BTC:

- Combined premium debit: 8.00 USDC.
- Combined entry-fee upper bound: 1.00 USDC.
- Combined worst-case paid loss: 9.00 USDC.
- Shared reserve: 0.50 USDC, added once.
- Combined risk load: 9.50 USDC against a 5.00 USDC cap; **reject**.
- Each leg alone fits exactly at 5.00 USDC risk load, which does not make the pair fit.

Under the conservative cap-only fee bound, equal 0.01 quantities, and one mandatory adverse tick
per leg, the pair's price ceiling is on the **sum** of hypothetical asks:

```text
max(call ask + put ask)
  = floor_to_5( (risk budget - shared reserve)
                / (quantity per leg * (1 + fee cap))
                - 2 * adverse ticks per leg * tick size )
```

| Shared reserve | Extra ticks per leg | Total adverse ticks per leg | Maximum combined hypothetical asks | Equal ask example |
|---:|---:|---:|---:|---:|
| 0.50 USDC | 0 | 1 | 390 USDC/BTC | 195 + 195 |
| 0.50 USDC | 1 | 2 | 380 USDC/BTC | 190 + 190 |
| 0.50 USDC | 5 | 6 | 340 USDC/BTC | 170 + 170 |
| 0 USDC | 0 | 1 | 430 USDC/BTC | 215 + 215 |
| 0 USDC | 1 | 2 | 420 USDC/BTC | 210 + 210 |
| 0 USDC | 5 | 6 | 380 USDC/BTC | 190 + 190 |

The primary 390 combined-ask ceiling produces 200 USDC/BTC stressed execution on each leg,
4.00 USDC combined premium, 0.50 USDC total fee upper bound, 4.50 USDC paid worst-case loss,
and 5.00 USDC total risk load including the shared reserve. These are algebraic scenario limits,
not market quotes. The 395/395 example fails; the $100 hypothetical account can support the
defined minimum straddle only conditionally, when both legs' combined ask, slippage, and fees fit
the shared cap and available cash.

## Negative regressions and admission boundary

The focused tests reject a combined risk load above 5 USDC, a pair where only one leg is
individually affordable, a leg below 0.01 contract or above M04's fixed minimum, a zero or
off-tick ask, a USDT account, an unknown actual USDC NAV, and absent observed quote, liquidity, or
execution inputs. The model's
limited market-input gate is not a rights check, M05 authorization, full strategy admission, or
runtime integration. Symbolic budget feasibility does not imply observed market feasibility.

The accepted G2 paper path is explicitly USDT-only (`UsdtPaperJournal` rejects other currencies;
the risk authority enforces a maximum 5% current-NAV policy for that paper path). The inspected
interfaces and evidence do not establish a Deribit USDC two-leg straddle implementation.
Accordingly, this calculation makes no G2 runtime compatibility claim and changes no accepted
USDT runtime code. Canonical bankroll guidance continues to size from risk capital, not total
wealth, and minimum-size infeasibility must remain no-trade rather than a risk override.

## M04 design and time/rights status

M04 v1 remains a valid fixed research design: its call and put are jointly evaluated against one
5 USDC budget, and a failed size or cost gate returns no-trade. This reconciliation changes no
strategy, selection rule, expiry, cutoff, or P/Q method. No new specification version is needed.

The frozen origin remains `2026-10-30T00:00:00Z`. At the time checked for this receipt
(`2026-10-29T15:07:36Z`), the origin was still in the future. The observation **has not run**.
The existing M03 decision records source-rights questions unresolved and the separate
origin-specific acquisition grant absent; M05 is `DATA_BLOCKED`. If those gates remain unresolved
at the fixed origin, retain `DATA_BLOCKED`; do not move the timestamp or claim an observation.
No market data, public API metadata, or protected holdout material was accessed in this mission.

## Sources

- Deribit, [Linear USDC Options](https://support.deribit.com/hc/en-us/articles/31424932728093-Linear-USDC-Options): BTC multiplier, minimum size, premium currency, and tick schedule.
- Deribit, [Fees](https://support.deribit.com/hc/en-us/articles/25944746248989-Fees): Standard options rate, premium cap, USDC Linear delivery rate/cap, and same-direction straddle combo-fee treatment.
- Deribit, [13 January 2026 fee update](https://support.deribit.com/hc/en-us/articles/32893516929437-13-January-2026): order of application for discounts on linear options; no account-specific discount is assumed.
- Repository evidence: `100_ACCOUNT_FEASIBILITY_RECEIPT.md`, `M03_DATA_ADMISSION_DECISION.md`, and `M04_FROZEN_SINGLE_OBSERVATION_SPEC.md`.
- Risk boundary: `docs/canonical/VOLUME_I_CANONICAL_THESIS.md` §§8.1, 9.1, 9.2; `src/ov1/risk/usdt_paper_authority.py`; `src/ov1/accounting/usdt_paper_journal.py`.

## Verification

- `python -m pytest -o "addopts=" -q tests/test_g3_two_leg_straddle_feasibility.py tests/test_g3_100_account_feasibility.py` — **33 passed**. The initial bad fee expectation was corrected; both the standard-rate and premium-cap branches now have regression coverage. The initial JSON serialization failure was repaired and covered by a test.
- `python -m compileall -q tools/research/ov1_g3_two_leg_straddle_feasibility.py tests/test_g3_two_leg_straddle_feasibility.py` — **passed**.
- `python tools/research/ov1_g3_two_leg_straddle_feasibility.py --output evidence/OV1-001/OV1_G3_100_ACCOUNT_FEASIBILITY_001/TWO_LEG_RISK_FEASIBILITY_RESULT.json` — passed after JSON serialization repair.
- `python -m json.tool evidence/OV1-001/OV1_G3_100_ACCOUNT_FEASIBILITY_001/TWO_LEG_RISK_FEASIBILITY_RESULT.json` — passed.
- Ruff is not installed in this worktree environment; no Ruff result is claimed.

## Product gate

- **G1:** CLOSED for controlled offline fixtures.
- **G2:** CLOSED for controlled offline fixtures; remains the accepted USDT paper path only.
- **G3:** DATA_BLOCKED; executable net EV and Alpha remain unestablished.
- **G4:** NOT AUTHORIZED.

## Git delivery

- The explicitly reviewed six-file package was committed as
  `5de1230f6e2c1dca818a0b5262670c6e125c99eb` (`research(g3): reconcile shared straddle risk budget`).
- It was pushed normally to `task/ov1-g3-execution-first-20261029`; the first post-push
  `git ls-remote` check confirmed that branch at the commit above and left
  `handoff/ov1-cross-machine-20261029` at `61461263a560afa0f9607d6dc8005759c41344f8`.
- No force push, merge, pull request, deployment, order, wallet action, or data acquisition
  occurred. The repository handoff records this commit; the final remote tip is verified at
  task closeout.

The durable machine-readable scenario output is
[`TWO_LEG_RISK_FEASIBILITY_RESULT.json`](TWO_LEG_RISK_FEASIBILITY_RESULT.json). The independent
research model is `tools/research/ov1_g3_two_leg_straddle_feasibility.py`; focused regressions are
`tests/test_g3_two_leg_straddle_feasibility.py`.
