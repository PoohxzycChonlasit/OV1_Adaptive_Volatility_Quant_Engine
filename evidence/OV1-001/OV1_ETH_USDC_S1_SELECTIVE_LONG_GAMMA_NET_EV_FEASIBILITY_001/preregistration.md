# Preregistered S1 feasibility hypothesis

**Mission:** `OV1_ETH_USDC_S1_SELECTIVE_LONG_GAMMA_NET_EV_FEASIBILITY_001`  
**Preregistered:** 2026-11-09T06:43:56Z  
**Status:** frozen before inspection of any candidate market-outcome files  
**Data boundary:** `allowlist.json`; M033/OOS holdout is quarantined in `incident_impact.md`.

## One hypothesis and fixed comparisons

**H1:** At eligible ETH_USDC decision cutoffs, a fixed 1-minute EWMA forecast
that predicts next-hour realized variance above same-expiry ATM implied
variance identifies unhedged long-option entries with positive average net
USDC P&L after executable-side depth, adverse ticks, conservative taker fees,
and non-fill handling.

**H0:** The fixed EWMA-triggered options-only policy does not produce positive
mean net USDC P&L per scheduled eligible cutoff after those costs.

There is one hypothesis, one horizon, one contract-selection rule, and one
forecast parameterization. No parameter search, post-hoc threshold choice,
or additional trial is permitted.

### Forecast and reference

- Use contiguous, closed 1-minute ETH_USDC index log returns available before
  the decision cutoff.
- EWMA forecast: squared returns with fixed decay `lambda = 0.94`, initialized
  from the first 60-minute trailing realized-variance window. Forecast the next
  60-minute variance from that minute-variance estimate.
- Predetermined forecast baseline: equal-weight trailing 60-minute realized
  variance, projected over the next 60 minutes using the same return inputs.
- Market reference: same-expiry ATM call/put implied volatility from a
  synchronized, point-in-time forward and option observation. Implied values
  are signal references only; no quote or midpoint is a fill.
- Use 525,600 minutes per 365-day year. Convert annualized call and put IVs to
  one-hour implied total variance as `60 / 525600 × mean(IV_call², IV_put²)`;
  compare both forecasts on the same one-hour total-variance basis.
- Forecast comparison metric: QLIKE loss of each forecast against the
  subsequent, independently observed 60-minute index realized variance. This
  is a forecast diagnostic, not an Alpha claim.

## Position and eligibility

- Options-only structure: buy one same-expiry, same-strike ETH_USDC call and
  put as an unhedged long straddle. Do not use spot, futures, perpetuals, or
  another hedge.
- The straddle may have nonzero delta. Record modeled call, put, and net delta,
  gamma, vega, and theta at entry; do not label it delta-neutral or claim
  delta-neutral gamma harvesting.
- Contract class: active ETH_USDC linear daily options, USDC premium/settlement,
  same expiry, non-Friday expiry, and at least 61 minutes to expiry at entry.
- Select the strike nearest the point-in-time same-expiry forward in absolute
  log-moneyness; ties select the lower strike. No strike or expiry optimization.
- Each leg uses the verified minimum size of 0.1 ETH (0.1 contracts at the
  verified multiplier). If either leg is unavailable or the total stressed
  premium debit plus entry fees exceeds 5 USDC, abstain.
- Only one position may be open. No averaging, resizing, or partial exit.

## Causality, entry, exit, and non-fill rules

- Use fixed UTC hour-mark decision cutoffs. At each non-overlapping cutoff,
  admit only observations whose source
  event times and local receipt times precede the cutoff. Require complete
  1-minute returns, no sequence gap, book age at most 2,000 ms, and maximum
  call/put/index/forward event-time skew at most 100 ms.
- Entry condition: EWMA forecast next-hour total variance is strictly greater
  than synchronized same-expiry ATM implied total variance. Apply the identical
  condition and all other rules to the trailing-RV baseline policy.
- Entry estimate walks the actual ask depth for both legs at full minimum size;
  exit estimate walks the actual bid depth as of the fixed 60-minute exit
  cutoff, accepting only observations no older than the existing 2,000 ms
  freshness limit. Apply one adverse tick per leg on each side. A price touch
  alone never creates an execution estimate.
- Maximum holding period is exactly 60 minutes. If full-size exit depth is
  unsupported at that cutoff, do not invent a partial fill or extend the
  horizon. Mark the episode censored and the economic result insufficient.
  Report full-premium-loss as a separate conservative stress, not an observed
  exit.
- An unsupported or invalid entry is a no-trade with zero P&L and no fee. A
  maker classification is not an execution assumption; all modeled entries
  and exits are taker-side.

## Costs, capital, and stop conditions

- Initial paper cash: 100 USDC. Maximum aggregate open risk: 5 USDC. Maximum
  modeled loss per straddle is its full premium debit plus modeled fees.
- Primary fee case: existing standard 3 bps taker scenario, capped at 12.5%
  of each option premium. Retain 0–4 bps fee sensitivities. Keep
  account-effective fees UNKNOWN. Do not apply the maker promotion without
  independent maker execution evidence.
- ETH daily delivery-fee applicability is UNKNOWN. Require exit before expiry;
  if the data cannot support that, abstain and report the missing delivery
  rule rather than assuming zero delivery cost.
- Stop opening positions once aggregate risk would exceed 5 USDC or cumulative
  realized net loss reaches 5 USDC. Keep at least 95 USDC paper equity after
  that cumulative-loss stop. Report maximum drawdown and worst episode.
- Cash/no-trade baseline holds 100 USDC and has zero modeled return and fees.

## Primary metric, sample floor, and success rule

- Primary economic metric: average net P&L in USDC per scheduled eligible
  hourly cutoff, including zero for abstentions and unsupported entries.
  Separately report mean net P&L per completed position and the censored
  episode count.
- Compare EWMA policy with the fixed trailing-RV policy and the cash baseline.
  Calculate fees on both legs at entry and exit, book-sweep spread/depth cost,
  adverse ticks, and non-fill/abstention rates. Report all sensitivities.
- Minimum feasibility sample: 100 non-overlapping hourly decision windows,
  covering at least 30 distinct dates and at least three calendar months; each
  included outcome needs complete causal inputs and a supported exit. This is
  only a pipeline-feasibility floor, not a statistical power claim.
- Report paired day-block-bootstrap 95% confidence intervals for forecast
  loss differences and net-P&L differences. Economic feasibility passes only
  if the lower 95% bound for mean net P&L per scheduled cutoff is above zero,
  the lower 95% bound for its net-P&L difference is above zero versus each
  fixed baseline, and the sample floor is met. Otherwise report `INCONCLUSIVE`
  or `DATA_INSUFFICIENT`; never label a forecast-accuracy result Alpha.
- Tail output: worst trade, 95% and 99% loss quantiles, maximum drawdown,
  cumulative net P&L, and the full-premium-loss sensitivity for censored exits.
  Do not make inferential tail claims if sample support is inadequate.

## Trial count and exclusions

Trial count is exactly one frozen EWMA policy versus one frozen trailing-RV
policy and cash. The M033/OOS holdout is fully quarantined and excluded.
Every other input must be traceable to an allowlisted source with independent
provenance. If that cannot be shown, exclude it. No new network acquisition,
source admission, model fit, or parameter adjustment is part of this trial.
