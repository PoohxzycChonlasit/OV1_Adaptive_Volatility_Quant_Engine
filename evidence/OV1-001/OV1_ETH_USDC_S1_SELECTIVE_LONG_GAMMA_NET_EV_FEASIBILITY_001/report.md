# S1 Selective Long Gamma Net-EV Feasibility

**Mission:** `OV1_ETH_USDC_S1_SELECTIVE_LONG_GAMMA_NET_EV_FEASIBILITY_001`  
**Bounded result:** `DATA_INSUFFICIENT`  
**Mission disposition:** `CLOSED` for the local admissible-data feasibility question only  
**Overall OV1 paper MVP:** `NOT CLOSED`  
**Alpha:** `NOT VALIDATED`

## Decision

The preregistered forecast and options-only economic policy were not evaluated.
The admissible sample contains zero synchronized call/put pairs, zero
forward/IV cutoffs, zero realized-variance outcomes, and zero completed
straddles, against a predeclared feasibility floor of 100 non-overlapping
windows across at least 30 dates and three calendar months. This is a data
availability result, not evidence of negative expected value.

No strategy P&L, forecast-loss comparison, confidence interval, drawdown,
Greek path, fill rate, or tail estimate is reported. No quoted price is treated
as a fill. The cash/no-trade and trailing-RV baselines remain specified but
were not evaluated because there are no admissible outcomes.

## Preregistered experiment

The frozen hypothesis and rules are in `preregistration.md`, created at
`2026-11-09T06:43:56Z` before candidate market-outcome inspection. The trial
count is one: fixed EWMA (`lambda=0.94`) versus fixed trailing-60-minute RV and
cash/no-trade over a 60-minute horizon. The proposed instrument is a minimum
size same-strike/same-expiry ETH_USDC long call plus put, unhedged, with actual
ask-side entry and bid-side exit depth, adverse ticks, conservative taker-fee
scenarios, a 60-minute maximum holding period, and fail-closed non-fill and
censoring rules.

The unhedged straddle can carry directional delta. No delta-neutral gamma
harvesting claim is made. Maker-promotion eligibility is not treated as maker
execution. The full preregistration, including causal time requirements,
eligibility, risk cap, stopping rules, primary metric, and minimum sample
floor, is retained unchanged.

## Admissible evidence and sample counts

| Evidence | Admission | What it establishes | What it does not establish |
|---|---|---|---|
| Exact ETH_USDC instrument response | Admissible contract metadata | Instrument identity, 1 ETH multiplier, 0.1 ETH minimum/increment, USDC quote/settlement, tick schedule and expiry | Historical option/underlying observations or outcomes |
| Local fee truth and published-rule qualification | Fee scenario only; account-effective fees remain unknown | Conservative fee assumptions and reported published rules | Effective account rate, maker execution, or ETH daily delivery applicability |
| Existing synthetic paper reconciliation | Synthetic accounting regression only | Local fee/cash arithmetic behavior | Market observations, executable fills, or independent strategy EV |
| Mission013 engineering records | Quarantined after inspection | Their non-strategy diagnostic classification only | An admissible entry/exit cohort or independent outcome sample |
| M033/OOS holdout | Fully quarantined | Nothing admitted to S1 | Any S1 training, tuning, comparison, or claim |

Observed S1 counts are recorded in `data_inventory.json`:

- Admitted call/put pairs: **0**
- Admitted forward/IV cutoffs: **0**
- Admitted realized-variance outcomes: **0**
- Admitted completed straddles: **0**
- Admitted maker fills: **0**
- Synthetic lifecycle fills admitted as market data: **0**

Exact missing inputs are causal contiguous one-minute index returns and
subsequent outcomes; synchronized same-expiry forward and call/put IV;
size-resolved two-sided books for both legs at entry and exit; an independent
100-window/30-date/three-month cohort; admissible liquidity/non-fill
calibration; a validated Greek path bound to the same forward/IV inputs; and
independence evidence excluding both quarantined sources.

## Scope incidents and disposition

The previous recursive `rg` command traversed the M033/OOS subtree and read
searchable content. Filename visibility and whether M033-specific outcome
values appeared in the truncated tool output are `UNKNOWN`; independence
cannot be established. The entire holdout is quarantined from S1. No specific
M033 result was used, and no protected file was opened in this S1 work.

Separately, after preregistration, the Mission013 prepared report,
`outcome-reconciliation.md`, and `diagnostic-receipt.json` were read. The
diagnostic records contain a delivery-price page; no row values were copied or
used for the hypothesis or calculations. Their protected-date independence is
unknown, so the entire Mission013 diagnostic response, linked call quote, and
date-linked outcomes are quarantined. The raw `delivery-response.bin` was not
opened. `incident_impact.md` records both events. The current `allowlist.json`
removes the Mission013 prepared status summary and output tree from admissible paths.

## Verification

No strategy code or source observations were changed. Focused local accounting
and lifecycle regressions passed:

```text
.venv\Scripts\python.exe -m pytest -v -o addopts= tests/test_eth_usdc_fee_rule_qualification_002.py tests/test_eth_usdc_options_paper_003.py tests/test_linear_usdc_settlement_ledger.py
48 passed in 17.41s
```

These tests cover synthetic fee qualification, paper lifecycle, and settlement
ledger behavior. They do not supply a strategy sample, establish fills, or
validate alpha. JSON artifacts and this evidence package are validated and
hash-bound by `verification.json` and `SHA256SUMS.txt`.

## Status and next experiment

`IMPLEMENTED`: preregistration, explicit allowlist, evidence inventory,
incident disposition, and this data-insufficient report. No strategy
implementation repair was indicated. `TESTED`: the focused regressions above.
`VERIFIED`: the bounded local feasibility question has no admissible cohort
under the explicit inventory. `REPORTED`: upstream local source classifications
and prior test result as cited in the inventory. `UNKNOWN`: whether candidate
outcomes are independent of both quarantines and whether a complete
rights-cleared sample exists elsewhere. This mission is closed at
`DATA_INSUFFICIENT`; the MVP remains not closed and alpha remains not
validated.

**Exactly one next product experiment:**
`OV1_ETH_USDC_SYNCHRONIZED_STRADDLE_DATA_ADMISSION_001` — qualify one
rights-cleared, causal ETH_USDC dataset containing synchronized index returns,
same-expiry forward/IV and paired call/put depth at entry/exit, with explicit
independence from both quarantines. Define source, timestamps, retention, and
minimum sample before any outcome evaluation. No source acquisition is part
of this completed S1 mission.
