# OV1 Settlement Fee Correctness 011 — Reconciliation

## Evidence scope

This is a public-schedule research scenario, not an owner-effective fee, a realized settlement, or a trading result. M007's source artifacts remain unchanged. No M008 evidence directory or receipt exists in the current checkout; the M008 figures below are the values supplied in the mission prompt and are checked against M007's retained snapshot.

## M007 calculation trace

The retained consumer is `evidence/OV1-001/OV1_DERIBIT_POST_CORRELATION_AND_SNAPSHOT_007/economic-snapshot.json`, repeated in `final-report.json`, section I. M007's `implementation.json` lists only the HTTP capture source and its test as implementation scope. A search of `src/` and `tools/` found no executable report builder or consumer for the M007 economic-snapshot fields. Therefore the stored economic snapshot and final report are the actual report artifacts; the underlying fee equations can be traced to the versioned truth pack and current fee functions, but M007's report assembly is not a reusable code path.

For each long option, M007 used best ask times 0.01 BTC: call 590 × 0.01 = 5.90 USDC and put 575 × 0.01 = 5.75 USDC, total premium 11.65 USDC. Its standard public taker scenario used each option book's captured index: call 0.0003 × 83500.44 × 0.01 = 0.25050132 USDC; put 0.0003 × 83499.65 × 0.01 = 0.25049895 USDC. Total trading-fee scenario is 0.50100027 USDC; pre-delivery cost is 12.15100027 USDC. Both option premium caps are nonbinding. The reported float values round to these exact decimal results.

The 3 bp standard option rate and 12.5% premium cap are in `configs/market_truth/deribit_btc_usdc.yaml` facts `fee.standard_option` and `fee.option_cap`; `src/ov1/execution/economics.py` loads them and `estimate_option_trading_fee` applies `min(index × quantity × rate, premium × cap)`. M007's cost inputs are visible ask/index observations in its stored capture and economic snapshot.

M007 then used 83501.44 USDC/BTC, the captured matching-future book's `index_price`, as a proxy expiry price. That is not the official expiry TWAP or an observed settlement result. With K = 83500 USDC/BTC and q = 0.01 BTC, call intrinsic is (83501.44 − 83500) × 0.01 = 0.0144 USDC; the put is OTM. M007 reported the delivery cap as 12.5% of the call's entry premium (0.7375 USDC) and charged the uncapped base 0.12525216 USDC. The 0.7375 value is an entry-premium cap, not the expiry intrinsic cap needed for this delivery calculation.

## Per-leg delivery formula and units

For an ITM BTC linear USDC option with delivery price S in USDC/BTC, strike K in USDC/BTC, BTC amount q, base rate r = 0.00015, and cap c = 0.125:

```text
call intrinsic (USDC) = q × max(S − K, 0)
put intrinsic (USDC)  = q × max(K − S, 0)
base fee (USDC)       = r × S × q
delivery fee per ITM leg (USDC) = min(base fee, c × that leg's intrinsic USDC)
total option delivery fee (USDC) = sum over ITM option legs
```

BTC_USDC contract multiplier is 1 BTC per contract, so 0.01 BTC is 0.01 contract. Price × BTC quantity yields USDC for both intrinsic and base-fee terms. OTM and ATM legs have zero intrinsic and no fee under this interpretation. Deribit states only intrinsic value settles at expiry; applying the generic “option value” cap to expiry intrinsic is a documented derivation, because the fee page does not print this standalone algebraic formula.

For the mission's proxy case:

```text
base fee = 0.00015 × 83501.44 × 0.01 = 0.125252160 USDC
intrinsic = (83501.44 − 83500) × 0.01 = 0.0144 USDC
12.5% intrinsic cap = 0.125 × 0.0144 = 0.0018000 USDC
illustrative fee = min(0.125252160, 0.0018000) = 0.0018 USDC
corrected known-through-expiry scenario cost = 12.15100027 + 0.0018 = 12.15280027 USDC
M007 reported total = 12.27625243 USDC; overstatement = 0.12345216 USDC
proxy terminal net after entry cost and fee = 0.0144 − 12.15100027 − 0.0018 = −12.13840027 USDC
```

The M007 delivery-fee and total fields are incorrect as an intrinsic-cap scenario. M007 is preserved; this report is the correction record. The index proxy remains illustrative, so 0.0018 USDC is not an observed realized fee.

## State-dependent terminal breakevens

For the equal-strike long straddle, let C = 12.15100027 USDC be premium plus entry-fee scenario cost and q = 0.01 BTC. The terminal result is `q × abs(S − K) − C − F(S)`, with the delivery fee charged only to the ITM leg. The fee changes with S.

The call cap/base crossover is `cK/(c−r) = 83600.3203844613536243 USDC/BTC`; above it, the base-rate term is smaller. The put crossover is `cK/(c+r) = 83399.9200958849380743 USDC/BTC`; below it, the base-rate term is smaller. Cap-branch candidate breakevens (84888.685745142857 and 82111.314254857143) fall outside the cap regions, so the valid roots are in the base-fee regions:

```text
upper call root = (K + C/q)/(1−r) = 84727.8091983797569635 USDC/BTC
lower put root  = (K − C/q)/(1+r) = 82272.5590891366295056 USDC/BTC
```

At those roots, delivery fees are approximately 0.12709171379757 USDC (call) and 0.12340883863370 USDC (put). For comparison, the no-delivery-fee roots are 84715.100027 and 82284.899973 USDC/BTC. M007's fixed-proxy-fee roots (84727.625243 and 82272.374757) do not solve the state-dependent fee equation. These are terminal-cost roots only; they do not estimate P*, executable EV, or realized account economics.

## Product source and applicability

The public Deribit Fees page lists a BTC/ETH Daily Options 0% row separately from USDC Linear Options at 0.015%, capped at 12.5% of option value. The Linear USDC Options page states the usual fee applies to an ITM option, OTM options expire worthless, the option settles through its same-expiry future, and that generated future has no additional delivery fee. The project truth pack therefore selects the product-specific 0.015% row for prospective public research scenarios after its source-evidence boundary, but this does not prove an owner-effective daily exemption outcome.

The source review records the Fees page as updated 2026-09-25 10:24 UTC, Linear USDC Options as updated 2026-09-15 10:24 UTC, Linear Futures as updated 2026-09-22 13:33 UTC, and Contract Introduction Policy as updated 2026-09-15 10:25 UTC. These are page update times, not fee-effective dates.

The truth-pack research boundary is 2026-10-07T03:13:52Z for decisions and expiries; it is evidence availability, not the exchange fee's effective-from date. “Early April 2026” is only the approximate start of the two-stage settlement mechanism. The true fee effective date and pre-boundary historical applicability remain UNKNOWN. Owner fee tier/waiver, whether an owner-specific daily exemption applies, and the unsettled exact fee effect of existing future positions remain UNKNOWN. A published VIP7 waiver does not identify the owner's tier.

The product material describes existing same-expiry future positions netting with the generated position; this evaluator has no account-position input and cannot determine the resulting account-level fee. Matching-future market quotes do not establish an owned position. The evaluator's explicit no-additional-fee statement concerns only the future generated by option settlement; it must not be generalized into a computed existing-position netting result.

Primary source pages: [Fees](https://support.deribit.com/hc/en-us/articles/25944746248989-Fees), [Linear USDC Options](https://support.deribit.com/hc/en-us/articles/31424932728093-Linear-USDC-Options), [Linear Futures](https://support.deribit.com/hc/en-us/articles/31424954805405-Linear-Futures), and [Contract Introduction Policy](https://support.deribit.com/hc/en-us/articles/25944688876957-Contract-Introduction-Policy). Existing read-only source receipt: `evidence/OV1-000B/fee_applicability_review/20261007T031243Z/official_source_review.json`; raw browser source bytes were not retained and no source-content digest is asserted.
