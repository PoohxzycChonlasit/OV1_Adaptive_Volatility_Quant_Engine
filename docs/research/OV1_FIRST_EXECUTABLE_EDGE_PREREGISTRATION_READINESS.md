# OV1 First S2 Executable-Edge Experiment — Preregistration Readiness

**Recorded:** 2026-10-06

**Historical / superseded candidate-semantics note (2026-10-07):** this packet's “Signal” and “Abstention” rows are proposed design intent, not a frozen causal candidate rule. The phrase “conservative P* expected payout exceeds executable costs and the evidence-derived reserve” does not specify the P* adequacy rule, uncertainty calculation, reserve derivation, or an exact trade/abstain procedure. Current authority is `OV1_S2_DEVELOPMENT_NUISANCE_ACCRUAL_V2`: development is structure/P*/cost/data-quality nuisance work only; the final candidate must be frozen after development and before validation. No candidate-vs-always-enter contrast is currently defined or evaluated.

**Starting repository state:** clean branch `task/ov1-001-historical-live-readonly-feasibility`, HEAD `99ddb22956faf0e74745d638f297a6d95b9e044b`
**Disposition:** `INCOMPLETE — NO FORMAL TRIAL REGISTRATION; NO DATA ACCRUAL`

## Decision

The first candidate can be narrowed to one S2 long ATM straddle held to the next daily BTC Linear USDC option expiry, with no hedge. Its shortest scheduled expiry horizon from the proposed 09:00 UTC decision cutoff is 82,800 seconds (23 hours), ending at 08:00 UTC the next day.

The experiment cannot yet be preregistered as a result-bearing trial without unsupported assumptions. The existing P* and payoff path uses a point index price at the forecast horizon, while Deribit settles expiring options from a 07:30–08:00 UTC index TWAP. The current P* pairer requires both endpoints in one capture session, while the current derivatives pilot is limited to 14,400 seconds. The derivatives capture cannot currently be materialized into a research dataset. In addition, no evidence supports a numerical economic hurdle, payoff variance, serial-dependence adjustment, or missing-observation reserve from which an adequate sample and dated split could be frozen.

Accordingly, this document records one candidate design intent and the exact blockers. It is not a `HYPOTHESIS_REGISTERED`, `PLAN_FROZEN`, `SPLIT_PLAN_FROZEN`, or `TRIAL_STARTED` event. The proposed family has one candidate; formal ledger registration and started-trial counts remain zero. No OOS interval is date-locked, and no capture package is ready. The empty ledger must remain empty until its existing governance contracts can represent the final, evidence-supported design.

## Candidate design intent

| Field | Proposed fixed rule |
|---|---|
| Candidate ID | `S2_DAILY_09UTC_MINIMUM_LOT_ATM_LONG_STRADDLE_TO_DELIVERY_NO_HEDGE` |
| Family / count | S2 long straddle; one candidate only; no strangle or strategy tournament |
| Venue / underlying | Deribit BTC Linear USDC options; `btc_usdc` index |
| Expiry | At the 09:00 UTC decision cutoff, dynamically discover the earliest open daily option expiry scheduled for 08:00 UTC the following day. Use runtime instrument metadata, not names. If the exact expiry, both option legs, or matching future are unavailable, abstain. |
| Strike | Of strikes with both call and put open for that expiry, choose the strike minimizing `abs(log(K/F))`, where `F` is the matching-expiry future midpoint available at the cutoff; tie-break to the lower strike. The future midpoint selects the strike; it is not a fill price. |
| Structure / size | Buy one venue minimum accepted quantity of the selected call and the same quantity of the selected put. Read minimum quantity and increment from current instrument metadata; require the same valid quantity for both legs or abstain. No size scaling. |
| Entry | One decision at 09:00:00 UTC each eligible day. Use the latest causal two-sided book available by that cutoff, no older than one 100 ms book interval. No later-in-the-day rescheduling. Require both legs and all preregistered market inputs; otherwise abstain. |
| Exit / horizon | Hold both legs to their scheduled 08:00 UTC expiry the next day. Model settlement using the exact Deribit delivery price, not the point index at 08:00. Horizon endpoint is 82,800 seconds after the decision cutoff. |
| Hedge / rebalance | `NO_HEDGE`; no hedge and no rebalancing. Funding and basis are not applicable by this frozen design. |
| Signal | Use the expanding set of prior valid, non-overlapping 09:00-to-next-day-08:00 delivery outcomes available before the cutoff. Enter only if the conservative P* expected straddle payout exceeds executable acquisition costs and the evidence-derived reserve. No parameter search or alternative signal. |
| Abstention | Abstain on missing/stale quotes, missing strike pair or matching future, invalid local-arbitrage checks, incomplete displayed depth, a missing/invalid delivery window, causal or integrity failure, or any required cost that cannot be bounded. |

The proposed economic hypothesis is:

> For the single fixed S2 candidate above, an expanding-window empirical physical distribution of exact BTC-USDC delivery-TWAP outcomes identifies some 09:00 UTC ATM long-straddle entries whose conservative expected expiry payout exceeds the executable acquisition debit and all applicable costs, and whose locked-OOS net executable edge is robustly positive versus cash/no-trade and an always-enter ATM-straddle reference under identical cost assumptions.

This is falsifiable. It assigns no expected return and grants no alpha or execution claim. The trigger, cost model, confidence method, economic buffer, and exact split must be frozen in the formal plan before accrual.

## Horizon and model compatibility

The local venue truth records daily BTC Linear USDC options introduced at 08:00 UTC and dynamic listing rules. A 09:00 UTC entry to the next day's 08:00 UTC daily expiry is the shortest scheduled expiry path with a one-hour listing margin. Actual instruments must still be discovered and validated at the cutoff. Deribit documents final expiry delivery as the relevant index TWAP from 07:30–08:00 UTC, sampled every four seconds; the matching linear future is the settlement vehicle for linear options. See the official [Settlement](https://support.deribit.com/hc/en-us/articles/29734325712413-Settlement), [Linear USDC Options](https://support.deribit.com/hc/en-us/articles/31424932728093-Linear-USDC-Options), and [Contract Introduction Policy](https://support.deribit.com/hc/en-us/articles/25944688876957-Contract-Introduction-Policy).

The existing `PhysicalDistribution` is built from empirical non-overlapping index-price endpoints within one capture session, continuity, and connection. `summarize_terminal_payoff_under_physical` requires `training_cutoff + horizon_seconds` to match the portfolio expiry and passes each point terminal price into `terminal_payoff`. This can align a point-price horizon to expiry, but it does not turn that point into the 30-minute delivery TWAP. Treating the 08:00 point as the payout input would distort the payoff.

The smallest evaluator change to make the horizon legitimate is a replay-issued, lineage-bound P* outcome whose expiry label is the officially sampled 30-minute delivery TWAP, paired with the 09:00 decision reference price at the exact expiry horizon. It must reject incomplete or misaligned TWAP windows and retain the actual window's source records and hashes. The current code does not provide this route. Do not substitute a one-hour or point-index result.

## Sample-adequacy contract

The quantity of interest is the per-entry net payoff `g_i`: exact straddle delivery payout minus acquisition debit, fees, spread, slippage, impact, non-fill/legging allowance, adverse-selection allowance, and model-risk reserve, with only applicable terms included. Volume II gives payoff standard error `s_g / sqrt(N)` and requires uncertainty-aware economic edge. It also explicitly leaves exact confidence multipliers and the minimum executable-edge buffer unresolved until evidence exists.

For planning, a one-sided mean test with type-I error `alpha`, power `1-beta`, standard deviation `sigma_g`, and minimum detectable net edge above the frozen buffer `delta` has the familiar independent-observation approximation:

```text
N_eff >= ((z_(1-alpha) + z_(1-beta)) * sigma_g / delta)^2
```

This is a formula, not a sample count. A final deterministic calculator must use the preregistered confidence method, a conservative development estimate of `sigma_g`, and an adjustment for serial dependence. Daily non-overlap removes mechanical overlap; it does not prove statistical independence under volatility clustering. `alpha`, `beta`, `delta`, and a dependence method have not been grounded and frozen. The data needed to estimate `sigma_g` for this 23-hour delivery-TWAP payoff does not exist in the current pilot evidence.

| Segment | Minimum defensible count now | Reason |
|---|---:|---|
| Development | `NOT DERIVABLE`; implementation floor is 3 valid pairs | Three is the current P* software floor only. It is not an empirical adequacy claim or a stable variance estimate. No precision target for the development variance/reserve is frozen. |
| Validation | `NOT DERIVABLE`; apply the formula after development inputs are frozen | `sigma_g`, `delta`, confidence/power levels, and effective-sample adjustment are unknown. |
| Locked OOS | `NOT DERIVABLE`; use an independent untouched segment sized by the same frozen method | No numeric OOS target can be supported before the preceding quantities are fixed. |
| Total | `NOT DERIVABLE`; `N_total = N_dev + N_validation + N_locked_oos` | Assigning a convenient N would violate the sample-adequacy requirement. |

Three strikes and three P pairs are implementation floors, not economic sample adequacy. Tail/quantile precision is not claimed by this mean-payoff test; if the final hypothesis depends on tail quantiles or expected shortfall, it needs a separate registered target and larger derived sample.

## Chronology and locked OOS

The intended chronology is strictly daily and forward-only:

1. **Development:** first chronological block of valid delivery outcomes; check data/calculation behavior and estimate only the preregistered variance and cost/reserve inputs. The candidate and strike/entry/exit rules do not change.
2. **Validation:** next contiguous block; evaluate the one frozen candidate and identical-cost baselines. A material design change invalidates this candidate plan and requires a new registered plan and a future untouched OOS interval.
3. **Locked OOS:** next contiguous block after the development and validation labels. Freeze model, cost assumptions, code/config, exact UTC range, dataset identity, and split hash before the first OOS outcome. Do not inspect OOS metrics or use OOS outcomes to update the model before the full block is closed. Any reveal that changes a rule contaminates the interval.

The exact UTC split dates cannot be set until the derived sample counts and accrual start are known. The existing research `SplitPlan` requires concrete development, validation, and OOS `TimeRange`s and a content-derived split hash; `ExperimentPlan` requires that hash. The repository ledger has no dynamic observation-count split representation. Therefore `LOCKED_OOS=UNTOUCHED`, but it is not formally date-locked.

## Q, P, and market-data requirements

| Input | Minimum intended public evidence | Status / interpretation |
|---|---|---|
| Option expiry and identity | Public instrument discovery at each cutoff; exact expiry timestamp, strike, side, state, minimum amount/increment, contract size, and price index | Dynamic discovery; never infer from name. Missing or non-open instrument means abstain. |
| Candidate legs | Fresh call and put books at the selected ATM strike; best bid/ask and displayed sizes, plus enough depth to walk the exact minimum quantity | Required for executable entry debit. A visible-book simulation is still not an actual fill. |
| Local Q slice | Same-expiry paired calls and puts at the closest strike below ATM, ATM strike, and closest strike above ATM; same-cutoff two-sided books. Matching-expiry future book supplies the forward input. Discount input/provenance and static-arbitrage result must be explicit. | Three unique call strikes are a software minimum, not an economically adequate full Q distribution. This candidate uses observed executable premium and does not claim a full risk-neutral density. The three-strike slice is a local validity diagnostic only. |
| Freshness and causal time | Each entry book must be available to strategy by 09:00:00 UTC and no older than 100 ms; retain exchange timestamp, local availability timestamp, connection/session identity, and raw sequence | If the existing normalizer cannot prove this threshold, abstain. Never sort or backdate records. |
| P reference | `deribit_price_index.btc_usdc` at the 09:00 cutoff, with its raw sequence, exchange time, available-to-strategy time, and verified public-source lineage | The end label is not a point index value; it is the exact next-day delivery TWAP. |
| P delivery label | All 450 official four-second index snapshots in 07:30–08:00 UTC, each causally captured and timestamped; compute only the documented time-weighted average | Any missing, duplicated, out-of-window, or unverified required sample invalidates that outcome. No interpolation or inferred snapshot. The current WebSocket route has not been shown to provide a complete official sample set. |
| Non-overlap | One decision/outcome per daily expiry; entry cutoffs 24 hours apart; exact endpoint is next-day 08:00 UTC | A failed or missing day is not replaced with a favorable neighboring date; it contributes to the missing-data rate. |
| Continuity | Integrity and sequence continuity within each short capture window; exact UTC/source binding across the entry and expiry windows | Continuous path capture between entry and expiry is unnecessary for this unhedged terminal payoff, but current P* and materialization code cannot pair these separate windows. |

## Execution economics and cost classification

All calculations are per identical minimum-size straddle for the candidate and both baselines. Use the existing replay-bound cost framework. No missing term becomes zero.

| Component | Classification | Required treatment |
|---|---|---|
| Option debit | Empirically required | Walk both leg books at the candidate quantity; retain the exact levels, sizes, units, and cutoff. Do not use marks or midpoints as fills. |
| Spread | Empirically required | Bind the executable ask to the same cutoff and account for the difference from the declared reference without double-counting the ask debit. |
| Slippage | Empirically required | Price any depth walk beyond the touch from the displayed book; missing levels mean abstention. |
| Trading fees | Conservative assumption allowed | Use a versioned public schedule with no assumed owner discount. The owner-effective fee is unknown; a later actual-account cost claim would need authorized evidence. |
| Delivery fee | Conservative assumption allowed only as a bound | Daily BTC Linear USDC applicability is unresolved in local truth. For research stress, charge the maximum applicable published amount on any in-the-money settlement scenario; if that bound cannot be implemented, return `INSUFFICIENT_EVIDENCE`. |
| Market impact | Empirically required or conservatively bounded | Exact visible-book sweep covers only displayed levels. Residual impact cannot be set to zero; if no defensible upper bound is fixed, economics are incomplete. |
| Non-fill / legging | Conservative assumption allowed only with a frozen rule | No passive entry. Require complete displayed depth for both legs and include one-leg/legging failure treatment. Public books do not prove a simultaneous two-leg fill; an unresolved exposure is `INSUFFICIENT_EVIDENCE`. |
| Adverse selection | Conservative assumption allowed only with a frozen rule | No maker orders, hedge, or early exit. A separate markout allowance may be omitted only if the registered accounting shows it is already covered by the entry-price/impact treatment; no silent zero. |
| Hedge cost | Not applicable by frozen design | No hedge. |
| Funding and basis | Not applicable by frozen design | No perpetual or futures hedge. The matching future is a Q/strike-selection input only, not a position. |
| Exit spread/fee | Not applicable by frozen design | Held through expiry; no closing order. Settlement/delivery cost remains separately considered. |
| Model-risk reserve | Empirically required | Must cover physical-distribution calibration and delivery/quote/execution-model uncertainty under a frozen rule. Current evidence does not support a numeric reserve. |

The current local fee truth records a published standard options trading fee but keeps owner-effective fees unverified and daily USDC delivery-fee applicability unresolved. Conservative published bounds can support only a clearly labeled research estimate; they do not establish owner-account economics.

## Intended public capture scope

The narrow design needs two windows for each valid daily outcome, not a continuous day of all derivatives:

1. **Entry window:** one minute around 09:00 UTC; dynamic public discovery; six paired-strike option books (three strikes × call/put) at depth 10 / 100 ms; the exact matching-expiry future book; BTC-USDC index; venue/instrument lifecycle state; and option trades for the six selected instruments only within this entry window to support the registered liquidity/impact diagnostic.
2. **Delivery window:** 07:30–08:00 UTC on expiry day; BTC-USDC index only, retaining every source record required to verify the official 450-point delivery TWAP and the capture lifecycle.

Do not capture a perpetual, funding, basis position, unrelated expiries, unrelated strikes, future trades, broad perpetual trades, private endpoints, or account data. No order, paper, shadow, or live activity is part of this experiment. The future book is needed for the fixed forward/strike rule, not a hedge. Option tickers/marks are excluded from fill pricing; books and instrument metadata are authoritative for the model inputs.

This exact two-window scope is **not supported by the current capture profile as configured**. The current pilot fixes a derivative profile with two expiries, three paired strikes per expiry, the perpetual, perpetual/future state, and option/future/perpetual trade channels. It does not expose the proposed separate entry and delivery window/channel sets. Reusing that superset would not be the smallest scope and would still not solve multi-session P* pairing.

## Dataset materialization

`MATERIALIZER_READY=NO`.

The four-hour session `20260930T120436Z-adc7adb1b7` is `BTC_LINEAR_USDC_DERIVATIVES`; its evidence receipt explicitly records `dataset_materialization=NOT_PERFORMED` because `materialize_dataset_identity` admits only `BTC_LINEAR_USDC_OPTIONS`. `DatasetSpec` and canonical research product-family identity are likewise options-only. A formal dataset identity also has to bind more than one sealed capture session while retaining each session's source hashes, time bounds, partition IDs, normalizer, and causal transformation lineage.

The minimum materialization bridge is not one conditional change. It must extend the canonical research dataset scope and schema in `src/ov1/research/models.py`, preserve governance identity/contamination semantics in `src/ov1/research/trial_ledger.py` and `src/ov1/research/governance.py`, and add a multi-session materialization path in `src/ov1/market/normalize.py`, with deterministic contract tests and regenerated research JSON Schema. It must reject mixed venue/product identities, overlapping or duplicate source artifacts, hash mismatches, out-of-order windows, and uncovered intervals that the declared split depends on. This is identified, not implemented.

Even after materialization is fixed, the capture profile and the 23-hour delivery-TWAP P* evaluator need their separately bounded changes. A single-session materialized pilot is not an acceptable substitute.

## Duration and volume estimate

One valid 09:00 decision to next-day 08:00 outcome spans 23 hours. With the proposed 60-second entry window, one observation occupies 31 minutes of active capture (one entry minute plus the 30-minute delivery window), separated by a 23-hour elapsed horizon. For `N_total` valid daily outcomes:

```text
minimum wall span = 23 hours 1 minute + (N_total - 1) * 24 hours
active stream time = N_total * 31 minutes
```

These expressions exclude missed-window reserve. The missing/outcome-invalid rate is unknown, so no numerical recommended duration or finite maximum can be derived without inventing a reserve. `N_total` is also not derivable above. The existing pilot hard limit remains 14,400 seconds per session; it does not authorize or support a multi-day aggregate capture. In this task, capture duration launched is zero.

Historical capacity basis is the four-hour evidence receipt: 671,670 raw records / 1,138,396,986 raw bytes and 751,085 normalized records / 1,349,330,750 normalized bytes. The session had 12 option instruments across two expiries, two matching futures, a perpetual, and broad trade/funding/state channels. It averaged 46.64 raw records/s and 52.16 normalized records/s.

Scaling only the required narrow streams from those observed rates gives an approximate per-outcome planning estimate:

- At entry for 60 seconds: half of the recorded option book/ticker volume (six rather than twelve options), half of matching-future book volume (one rather than two futures), plus index: about 1,130 normalized records.
- At settlement for 30 minutes: index stream at the recorded rate: about 1,770 normalized records.
- Total: about 2,900 normalized records per valid daily outcome, roughly 0.4% of the broad four-hour session's normalized count. Applying the receipt's mean serialized bytes per record gives approximately 4.9 MB raw plus 5.2 MB normalized per outcome, about 10.1 MB combined, before per-window discovery/lifecycle overhead.
- Deterministic processing is on the order of a few thousand normalized rows per daily outcome, far below the prior 751,085-row replay input. No benchmark or resource qualification is claimed.

This is a channel-rate extrapolation, not a forecast or a capture result. The total data volume is approximately `10 MB * N_total` plus manifests and integrity metadata; because `N_total` is unknown, the total footprint and a bounded accrual package cannot be set. The small estimate depends on the proposed two-window collector, which the current profile does not support.

## Decision criteria and stop rules

The formal plan must register exactly these three mutually exclusive terminal states:

- **`PROMISING_POSITIVE_EDGE`** — valid causal/materialized data; exact TWAP P* valid; Q entry slice valid; every applicable cost complete or conservatively bounded; locked OOS remained untouched through its full frozen interval; candidate robust OOS net edge exceeds the evidence-derived buffer; and candidate comparison against both cash/no-trade and always-enter straddle passes under identical costs. No critical validity defect remains. This status is research evidence only, not validated alpha, promotion, or trading authority.
- **`NO_EDGE`** — sample and data are adequate, all applicable economics are complete, and robust OOS net edge is at or below the frozen threshold, or the candidate fails its registered baseline comparison.
- **`INSUFFICIENT_EVIDENCE`** — inadequate observations; incomplete TWAP; invalid Q/P; missing costs; invalid or revealed/contaminated OOS; failed source integrity; unbounded impact/legging; or any required input remains unknown. Do not relabel this as `NO_EDGE`.

No profitability-based early stop is permitted. Stop an accrual window only for a registered technical/data-integrity failure, required stream unavailability, invalid or incomplete TWAP window, or a previously frozen maximum-duration/sample rule proving completion impossible. No such numeric maximum can be frozen today.

Required baselines are `cash_no_trade` and an always-enter version of the same one-lot ATM straddle, with identical timing, price, fee, and execution assumptions. The statistical trial family contains one candidate and one plan budget. No other S2 structure or threshold is tested.

## Required gates before formal registration or accrual

1. Implement and deterministically verify the derivative multi-session materialization bridge; preserve raw-session identities and source hashes.
2. Implement the exact 09:00-to-delivery-TWAP P* outcome and its payoff binding; tests must cover 450-point success and missing, duplicate, late, wrong-session, and tampered inputs.
3. Add only the narrow public two-window capture profile and demonstrate its config/channel contract deterministically; no capture is part of that work.
4. Freeze an evidence-based economic buffer, confidence/power/dependence method, and development precision target without looking at locked OOS.
5. Calculate numeric `N_dev`, `N_validation`, and `N_locked_oos`; derive a finite maximum accrual duration using observed invalid-window rate and the current per-session limits.
6. Freeze concrete UTC ranges and their exact `SplitPlan` hash, then append exactly one hypothesis and one plan through the existing append-only research ledger. Validate the ledger and all schema/config and sample calculations before any separately owner-authorized capture.

Until these gates close, `DATA_ACCRUAL=NOT STARTED`, the formal trial ledger remains empty, OOS remains untouched but not date-locked, validated alpha and executable EV remain `NO`, runtime/resource hardening remains deferred, and `LIVE=BLOCKED`.
