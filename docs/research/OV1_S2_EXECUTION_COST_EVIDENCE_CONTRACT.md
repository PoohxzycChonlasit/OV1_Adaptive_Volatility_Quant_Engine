# S2 Minimum Public Execution-Cost Evidence Contract

**Contract ID:** OV1_S2_PUBLIC_EXECUTION_COST_EVIDENCE_V2
**Decision date:** 2026-10-07
**Candidate:** S2_DAILY_09UTC_MINIMUM_LOT_ATM_LONG_STRADDLE_TO_DELIVERY_NO_HEDGE
**Contract status:** DEFINED / INCOMPLETE_BUT_REPAIRABLE
**Execution mode:** MARKETABLE_VISIBLE_DEPTH, selected for public historical research only
**Capture status:** NOT AUTHORIZED / NOT STARTED

## 1. Purpose and authority

This contract defines the minimum public, versioned evidence that a later S2 development dataset must bind to each scheduled opportunity before it can report a public execution-cost scenario. It does not authorize capture, a strategy trial, orders, paper or shadow execution, or live activity. It does not establish actual fills or owner-account economics.

The cost-evidence tiers below describe the admissible method after its required public inputs and deterministic evaluator exist. They do not claim those inputs have already been collected. The current S2 accrual remains PRE-CAPTURE_BLOCKED. Missing or invalid required evidence remains unknown or invalid; it never becomes a numeric zero.

The lifecycle and adaptive-family boundary are governed by [the V3 S2 development nuisance-accrual contract](OV1_S2_DEVELOPMENT_NUISANCE_ACCRUAL_CONTRACT.md). Before final candidate freeze, cost work may estimate only the source-supported component quantities needed by the later economic rule. Cost-component means enter `K` only when individually frozen as launch-critical scalar assertions. Spread and visible-depth slippage remain embedded diagnostics; public impact, legging, and markout amounts remain finite stress proxies and do not establish actual fills. The model-risk reserve is evidence-derived after development closes and is not a pre-candidate stopping input. The scenario equation below is an accounting definition, not authorization to compute candidate or baseline net value during development.

### Statistical component precision support bound

Under `OV1_S2_PRE_CANDIDATE_PSTAR_POLICY_V1`, a statistical cost component may use precision tolerance `CI_HALF_WIDTH_c <= 0.25 * B_c` only when its bound is finite, positive, component-specific, evidence-backed, expressed in the component's native units, and frozen before accrual. The owner does not choose `B_c`; source and derivation must be supported by this execution-cost evidence/method contract and the exact component evidence tier below. Do not treat a public stress scenario, observed sample maximum, fee fact, or convenience value as `B_c` unless a later version of this contract explicitly supports and freezes that bound for the component. If no qualifying bound exists, record `COST_BOUND_UNAVAILABLE` and return `INSUFFICIENT_EVIDENCE`; do not substitute zero or invent a bound.

No qualifying component-specific finite `B_c` is currently frozen by this contract. Therefore current `K_cost` is unresolved, and no cost component may pass its statistical precision gate on an unsupported bound. A deterministic/source-backed fee rule remains an integrity/economic input and does not enter `K` merely because it is a cost. Spread and visible-depth slippage remain embedded in walked debit; they are not separate statistical cost assertions. Structurally inapplicable no-hedge/funding components remain outside `K`.

## 2. Current implementation and evidence trace

The existing OV1-000F implementation is the accounting reference:

- walk_marketable_order walks displayed asks for buys and bids for sells, returning full, partial, no-fill, or insufficient-depth states.
- spread_cost_component and slippage_cost_component provide decomposition diagnostics tied to the same quote and fill.
- estimate_option_trading_fee computes a public Standard schedule scenario from the underlying index, quantity, execution premium, and option cap. It keeps the owner-effective fee unknown and returns an unknown applied component while exact fee effectivity is unverified.
- estimate_option_delivery_fee selects the published daily BTC-USDC applicability only at or after its separate durable-evidence research boundary; earlier dates remain unresolved. The true exchange effective-from date stays unknown, and owner-effective fees remain unverified.
- marketable_cost_breakdown keeps fees, delivery fee, impact, non-fill, adverse selection, and model-risk reserve as additive requirements; spread and visible-depth slippage are embedded in execution cashflow.
- _entry_cashflow sums the bound per-leg marketable VWAP cashflows and validates each leg against its option metadata and replay identity. Multi-leg aggregation preserves each leg and does not imply atomic execution.
- Maker-fill and post-fill drift helpers do not establish empirical fill probability or real adverse-selection calibration from synthetic fixtures. The preserved 000F pilot had no option trade records and did not close impact, delivery, adverse-selection, or model-risk evidence.

Relevant implementation: src/ov1/execution/economics.py. The preserved cost-model decision and its verification boundary are in docs/engineering/OV1-000F_EXECUTION_ECONOMICS.md. These implementations establish deterministic arithmetic and fail-closed behavior; they do not validate economic realism.

### Cost-stack trace and evidence tiers

These tiers describe the method allowed for a later S2 public development estimate. They are not claims of measurements already obtained.

| Cost component | Current implementation and determinism | Evidence, calibration, and bound | Exactly one evidence tier |
|---|---|---|---|
| Option entry debit | Implemented as per-leg visible-book walks and a bound sum of full-fill VWAP cashflows; deterministic for a verified replay view. | Requires causal public option depth and exact minimum quantity. It estimates displayed prices, not actual fills. | PUBLIC_EMPIRICAL_DEVELOPMENT_ESTIMATE |
| Spread | Implemented as touch-versus-mid diagnostic; deterministic from a valid quote. | Requires a public two-sided book. Embedded in the walked ask debit and never additive. | DETERMINISTIC_VERSIONED |
| Visible-depth slippage | Implemented as VWAP-versus-touch diagnostic; deterministic from walked levels. | Requires enough public displayed depth. Embedded in the walked ask debit and never additive. | DETERMINISTIC_VERSIONED |
| Trading fee | Public Standard fee scenario arithmetic is implemented; applied cost remains unknown until effectivity is verified. | Public schedule, index, quantity, premium, and cap are required. Standard taker is the no-discount public scenario; owner-effective tier is unknown. | PUBLIC_CONSERVATIVE_BOUND |
| Daily delivery fee | The evaluator keeps exemption and row-applies stress scenarios and selects an authoritative, date-bound ITM-applies rule for supported prospective BTC_USDC dates; earlier dates select UNRESOLVED. Fee amounts remain public schedule scenarios. | Current Fees and Linear USDC Options pages establish the ITM applicability, 0.015% rate, 12.5% option-value cap, OTM expiry behavior, and no additional fee on the generated future. The expiry cap uses per-leg intrinsic settlement value as a derivation from the product settlement definition. True exchange effectivity before the evidence boundary and owner-effective fee remain unknown. No pre-existing future position is assumed for the no-hedge S2 baseline. | PUBLIC_STRESS_ONLY |
| Residual market impact | No OV1-caused impact is implemented or calibrated. | Matched public trade/book response may provide a size-matched stress only; it cannot identify OV1-caused impact. | PUBLIC_STRESS_ONLY |
| Non-fill / opportunity loss | The current public book-walk establishes visible-depth feasibility only; maker fill probability is not calibrated. | ACTUAL_FILL_PROBABILITY_VALIDATED is NO. A valid economic abstention requires complete, evaluable inputs and a separately frozen decision rule. Insufficient or unavailable depth is INSUFFICIENT_EXECUTION_EVIDENCE and an unavailable paired observation, never a zero-position outcome. A complete all-leg no-fill can be a zero-position outcome only when a separately frozen simulator establishes it from complete inputs and no residual position. Missed profit is not estimated. | PUBLIC_EMPIRICAL_DEVELOPMENT_ESTIMATE |
| Multi-leg / legging | Per-leg costs aggregate without atomicity; sequential execution and latency are not calibrated. | Public book sequences support both-ordering and fixed-delay stress only. No latency bound or combo fill is established. | PUBLIC_STRESS_ONLY |
| Adverse selection | Existing helper does not establish real fill-conditioned calibration. | Public trade-side markouts at fixed horizons are a proxy/stress only; they are not OV1-fill-conditioned. | PUBLIC_STRESS_ONLY |
| Model-risk reserve | No numeric reserve is supported or frozen. | Later public development evidence may estimate P* calibration uncertainty, cost uncertainty, chronological instability, and stress sensitivity. | PUBLIC_EMPIRICAL_DEVELOPMENT_ESTIMATE |
| Funding, basis, hedge execution | Typed no-hedge context proves these components inapplicable for this candidate. | No hedge or perpetual position is in the candidate; this does not prove zero residual strategy risk. | DETERMINISTIC_VERSIONED |

No tier authorizes a paper, shadow, or live claim. If a required public input or stress scenario is absent for an opportunity, that opportunity's affected cost is UNKNOWN_BLOCKING and cannot be silently set to zero.

## 3. Frozen accounting and no-double-counting rule

For an eligible full-depth public book-walk scenario, define:

    entry_debit_0 = q_call * ask_vwap_call(t0) + q_put * ask_vwap_put(t0)
    public_net_value_scenario =
        official_terminal_payout
        - entry_debit_0
        - trading_fees
        - delivery_fee_scenario
        - residual_impact_stress
        - nonfill_cost
        - legging_stress
        - adverse_selection_stress
        - model_risk_reserve

Here t0 is the exact decision cutoff and each q is the common frozen BTC-equivalent minimum quantity. For leg-order scenario w, the second-leg delay increment is added once to entry_debit_0; do not also replace entry_debit_0 with a delayed debit and add the same increment again.

The walked ask VWAP already contains the touch spread and the price change from consuming visible levels. The half-spread diagnostic and visible-depth-walk diagnostic therefore have the accounting role EMBEDDED_IN_EXECUTION_CASHFLOW. They are never subtracted again. The midpoint is a benchmark for diagnostics only and is never an execution price.

Stress values form a scenario vector, not an expected cost or confidence bound. A robustness result may be stated only if the net value remains positive for every preregistered credible stress case and no required component is UNKNOWN_BLOCKING. Such a result is a public historical sensitivity claim, not actual-fill, paper, shadow, or live EV.

Funding, basis, and hedge transaction cost are structurally NOT_APPLICABLE under the typed no-hedge candidate. This does not prove zero residual hedge or strategy risk.

## 4. Entry-debit and book-validity contract

The base scenario is a long call and long put with the same BTC-USDC expiry, strike, and quantity. Derive the common quantity from public instrument metadata:

    q = smallest positive common valid quantity
        >= max(call minimum amount, put minimum amount)
        and aligned to both instruments' amount increments

If the common valid quantity cannot be resolved from metadata, return INSUFFICIENT_EXECUTION_EVIDENCE. The decision cutoff is 09:00:00 UTC. For both option books and the matching-expiry future book, and separately for the BTC-USDC decision index:

1. Use only source events with exchange time and local availability no later than t0.
2. Each reconstructed book state must be no more than 100 ms old at t0, have a continuous causal sequence with no unresolved gap, and pass source-integrity checks. The index observation must also be causal and available by t0.
3. Require each book to be strictly uncrossed: best bid < best ask; prices and displayed sizes must be positive and levels correctly ordered.
4. Capture enough ask levels to cover q for each option leg. There is no fixed depth-10 shortcut. If the available/captured depth cannot cover q, return INSUFFICIENT_EXECUTION_EVIDENCE; do not substitute mark, midpoint, last trade, or a synthetic price.
5. Record the exact decision cutoff, instrument identity, side, requested and filled quantity, exchange and local-availability timestamps, source sequence/session, bid/ask levels and sizes consumed, VWAP, fill state, and gap/integrity state for each leg.

For two full book walks, entry_debit_0 is the sum of each leg's ask VWAP times its BTC-equivalent quantity in USDC. This is a reproducible marketable-price estimate conditional on visible depth. It is not a venue fill or guaranteed execution.

Adopt 100 ms as this contract's freshness limit. This is a research data-quality rule; it is not an assertion about Deribit's execution latency. Quantity-dependent depth is required through the level that completes q; no fixed level count is assumed.

## 5. Public trading-fee scenario

The versioned Deribit truth pack OV1-DERIBIT-2026-10-07.1 records the public Standard options fee as 3 bps for maker and taker, with an options cap of 12.5% of premium. The official Fees page is marked updated 2026-09-25; the truth-pack source record has no exact effective-from or effective-to interval. The current public tier table lists lower option rates for discounted tiers, so Standard is the highest published automatic-tier rate. For this marketable-taker research baseline, use the Standard taker rate without discounts as the PUBLIC_CONSERVATIVE_FEE scenario within that published schedule.

Per leg, with BTC-equivalent q, BTC-USDC index I at the causal cutoff, and walked option premium P = ask_vwap * q:

    fee_trade = min(0.0003 * I * q, 0.125 * P)

This is a public scenario, not the owner's realized fee. Record truth-pack version, source ID, page update/retrieval time, product scope, maker/taker role, rate, cap, index record, quantity, premium, and effectivity state. Revalidate and bind the public schedule before any later accrual; if its source/version changes, do not apply the old scenario to a new decision.

OWNER_EFFECTIVE_FEE_UNKNOWN remains true. No owner tier, discount, affiliate arrangement, broker fee, or fee balance is inferred; no private/account API or credentials may be used. The current 000F calculator correctly keeps the applied fee component unknown while exact schedule effectivity is unavailable. A later evaluator may report the separate public conservative scenario, but must preserve that unknown status and must not label the scenario the owner's fee.

## 6. Daily delivery-fee truth and sensitivity

Current status: `DELIVERY_FEE_CURRENT_TRUTH_RESOLVED_HISTORICAL_EFFECTIVITY_PARTIAL` for BTC_USDC daily options.

The Fees page (updated 2026-09-25 10:24 UTC) separately lists BTC/ETH Daily Options at 0% and USDC Linear Options at 0.015%, capped at 12.5% of option value. The more specific Linear USDC Options page (updated 2026-09-15 10:24 UTC) says the usual delivery fee applies to an ITM option when it physically settles. The current product-specific wording resolves the generic exemption for prospective BTC_USDC research: use the USDC Linear Options row for each ITM option leg. OTM options expire worthless and have no option delivery fee. The matching future generated by ITM settlement adds no delivery fee.

For each ITM leg, the public amount scenario is `min(0.00015 * delivery_price_usdc_per_btc * quantity_btc, 0.125 * intrinsic_usdc_settlement_value_per_leg)`. BTC_USDC has a one-BTC contract multiplier, so quantity in BTC is contract quantity times one BTC/contract. The published cap is a fraction of option value; using the per-leg intrinsic settlement value follows the official product definition that only intrinsic value settles at expiry. This is a source-grounded derivation, not a standalone equation printed by Deribit. At exact strike, the option is not ITM and has zero intrinsic value; the product page does not specify an ATM transaction-log label.

The OV1 research boundary is the durable source-review evidence commit timestamp in `fee.daily_option_delivery_current`: decisions at or after that timestamp may select the current rule, and the option expiry must be strictly later. That timestamp is evidence availability, not the true exchange effective date. The product pages say the two-stage settlement mechanism went live from “early April 2026”; this does not date the fee rule. Earlier historical daily-expiry applicability remains unknown. Owner-specific tier/waiver and realized delivery fee remain unverified.

The evaluator retains `DAILY_EXEMPT` and `ROW_APPLIES` as sensitivity branches. It adds `AUTHORITATIVE_APPLIES` as the selected public applicability rule only for supported prospective dates; earlier dates select `UNRESOLVED`. The amount remains a public schedule scenario, never an owner-effective realized cost.

For the row-applies sensitivity, its candidate per-leg arithmetic is:

    fee_delivery_row_scenario =
        sum over scenario fee-bearing legs l of
        min(0.00015 * expiry_index * q_l,
            0.125 * option_value_l_at_delivery * q_l)

`DAILY_EXEMPT` and `ROW_APPLIES` remain sensitivity-only alternatives. For the row-applies sensitivity, bind its fee-bearing legs and option-value-at-delivery cap input explicitly; do not present that branch as the selected rule for supported prospective dates. If its arithmetic cannot bind quantity, index, option value, and per-leg assumptions, mark it `UNKNOWN_BLOCKING` rather than guessing.

For decisions at or after the durable research-evidence boundary, with option expiry strictly after that boundary, `AUTHORITATIVE_APPLIES` selects the source-supported public rule: the USDC Linear Options row applies to each ITM BTC_USDC option leg; OTM legs incur no option delivery fee, and the option-generated matching future incurs no additional delivery fee. The amount is a public schedule scenario, not a realized venue charge or owner-effective fee. The published rate and cap are source facts; applying the cap to each leg's intrinsic USDC settlement value is a documented derivation, not a standalone equation printed by Deribit. Missing or invalid delivery-price evidence or payoff terms leaves the amount unavailable, not zero. A decision before the boundary or expiry at or before it remains `UNRESOLVED`; the evidence boundary is not the true exchange effective-from date.

The exact private transaction-log row labels, ordering, and count remain a separate settlement-reconciliation unknown. No private transaction-log evidence is needed or permitted for this public cost contract. Owner-specific tier or waiver and the owner's realized delivery fee remain unverified.

## 7. Residual impact, legging, non-fill, and adverse-selection treatment

### Residual impact — CONSERVATIVE_STRESS_ONLY

Visible-depth book walking measures the price of consuming captured displayed levels; it is not a causal estimate of the residual market impact of an OV1 order. No OV1 order exists in this research. Do not set residual impact to zero or call a public proxy an OV1-caused impact bound.

Use only a public stress proxy in a later development evaluation. Match public option trades to the exact selected instrument and use trades whose displayed size is at least q; do not linearly extrapolate from smaller prints. Reconstruct the quantity-q ask VWAP immediately before the trade and at the first valid book state at or after 100 ms. The buy-side immediate response stress is max(0, (VWAP_after - VWAP_before) * q), in USDC. Retain event identity, aggressor side, trade size, pre/post book hashes, timestamps, and depth. This is a public market-response stress, not an estimate of impact caused by OV1. If matched events or complete books are absent, the opportunity's impact term is UNKNOWN_BLOCKING, never zero.

### Two-leg execution / legging — PUBLIC_STRESS_ONLY

The research mode is two separate marketable visible-depth legs. It is not ATOMIC_COMBO. Evaluate CALL_THEN_PUT and PUT_THEN_CALL for each eligible opportunity. For each order, walk the first leg at t0 and the second leg at the first valid causal book state at or after each fixed delay in H = {100 ms, 1 s, 5 s, 30 s}; the state must be no more than 100 ms old at that horizon. Compute the second-leg USDC debit increment relative to its t0 walk. Retain every ordering and horizon; use the worst full two-leg scenario for robustness, never the cheaper ordering. These delays are fixed sensitivity points, not measured venue latency or a conservative latency guarantee.

The two books at t0 define a reproducible base debit only; their shared observation time does not imply simultaneous fills. If either leg lacks sufficient depth at the second-leg horizon, the sequence is partial/unresolved and the strategy outcome is INVALID_OR_INCOMPLETE. Do not relabel it as a full straddle, zero return, or zero cost.

The repository has no native combo-book execution evidence or actual public combo fills for this S2 candidate. Both legs are buys, and the current Fees page says same-direction option combinations such as a straddle do not receive the buy/sell combo fee discount. Combo execution is not selected.

### Non-fill — public depth-feasibility estimate only

Classify the t0 book state as VISIBLE_BOOK_EXECUTION_FEASIBLE only when both complete ask walks cover q. If captured or available depth cannot establish a complete quantity-q walk for either leg, return INSUFFICIENT_EXECUTION_EVIDENCE; the opportunity is unavailable for paired economic comparison and is not a candidate abstention, no-fill, or zero-position outcome. A source gap, stale/crossed book, missing metadata, or unknown sequence is INVALID_OR_MISSING, not a no-fill. This cost contract does not currently define a complete marketable-book no-fill outcome. A future zero-position no-fill classification would require a separately frozen simulator rule, complete inputs, and proof of no residual position.

This estimates whether the public displayed book can support a hypothetical marketable walk. ACTUAL_FILL_PROBABILITY_VALIDATED remains NO. No passive queue-fill probability or missed-profit amount is inferred. A later partial second leg remains INVALID_OR_INCOMPLETE unless a separately verified one-leg policy and outcome method are approved and implemented.

### Adverse selection — PUBLIC_STRESS_ONLY

Public option trades can support a signed markout proxy, not actual fill-conditioned adverse selection. For buyer-initiated trades in the exact selected option, record the mid immediately after the first valid post-trade book state at or after 100 ms, then at 1 s, 5 s, and 30 s. For a hypothetical long quantity q, each adverse continuation stress is max(0, (mid_100ms - mid_horizon) * q). Mid is only a markout benchmark; it is not a fill price. Bind trade side, trade size, instrument, book states, horizon, and source sequence. Require complete horizons and do not use the same quote-change interval again as an impact or legging charge; if intervals overlap, combine them once in a joint stress scenario. Never label these observations ACTUAL_FILL_ADVERSE_SELECTION.

### Public trade trigger window and deterministic eligibility

For an opportunity with cutoff `t0`, a public option trade can trigger stress only when its source exchange timestamp is in the half-open interval `[t0, t0 + 30 seconds)`. A trade exactly at cutoff is included. A trade exactly at or after the end is excluded. This 30-second interval is the predeclared admission window for the public stress sample: it matches the already-frozen maximum legging sensitivity and the profile's legging-coverage end. It does not assert that an OV1 order would finish within 30 seconds, establish venue latency, or make later market events economically irrelevant.

Retain **all** in-window trades that qualify for their respective stress role. Determine eligibility from the opportunity cutoff, exchange timestamp, exact selected instrument, trade-side field, and amount before looking at any later book or markout. Do not select by markout, observed price move, book coverage, or convenience. Use canonical event order `(exchange_time_utc, source_sequence, trade_id, source_record_id)`; the last field is a deterministic tie-break. The selected call and put are evaluated as separate streams. Opportunity validation rejects any trade not bound to the exact selected call/put, source session and verified source identity, or with invalid source order, availability, integrity, or gap state.

The role-specific filters remain distinct. Residual market-response stress accepts either recorded aggressor side when the public trade amount is at least the common hypothetical quantity `q`; smaller trades do not qualify, and larger trades are not scaled into a different trade size. The evaluator reconstructs a `q`-sized ask walk before and after the event. Buyer markout stress accepts buyer-initiated trades only and retains the evaluator's existing no-minimum-trade-amount rule; it does not infer an OV1 fill. Unknown aggressor side cannot be represented by the typed evidence model and must fail validation rather than be treated as a buyer.

Preserve the evaluator's current book convention: use the latest valid pre-trade book for impact and the first valid book at or after each impact/markout target. The actual selected book timestamps remain attached to each stress window; do not interpolate or label a later book as an exact-time snapshot. A usable book must be for the same selected instrument and source session, causally available, within the existing 100 ms source-to-availability freshness limit, uncrossed, and free of integrity or sequence-gap failures. The finite terminal bound is `t0 + 30 seconds + 30 seconds = t0 + 60 seconds`, inclusive. No book with exchange time or local availability after that bound may satisfy a stress target. If a required first-valid book is absent by the bound, that observation is `UNAVAILABLE`, with no amount; do not carry a state forward beyond the bound.

The trade stream closes at `t0 + 30 seconds` and admits no later trigger. Selected books may continue after that point only to finish the frozen targets for already-eligible trades, and never beyond `t0 + 60 seconds`; the structural worst-case high-rate phase is therefore finite. The 100 ms, 1 s, 5 s, and 30 s legging scenarios remain cutoff-relative and independent of public trades, ending no later than `t0 + 30 seconds`.

No eligible event is missing evidence, not zero stress. The evaluator returns unavailable impact/markout observations without numeric amounts; if no stress window is available, the joint result is `NO_STRESS_EVIDENCE` with no amount. Partial per-trade horizon rows remain descriptive and unavailable where incomplete; a joint result that aggregates available windows alone does not establish complete stress coverage. Missing required stress coverage makes the opportunity `UNKNOWN_BLOCKING` for that term. Do not infer a finite cost bound `B_c` from this sampling window.

## 8. Model-risk reserve

Keep the numeric MODEL_RISK_RESERVE unfrozen. A later development method may derive it from:

- prequential P* calibration error and score uncertainty;
- uncertainty in the public fee, book-walk, non-fill, legging, impact, and markout stress estimates;
- chronological instability and dependence across development opportunities; and
- sensitivity across the complete preregistered stress set.

Freeze the estimator and its uncertainty coverage before evaluating the relevant development block. Preserve the evidence lineage for every input. Allocate overlapping uncertainty once across the reserve, cost uncertainty, and economic buffer; do not add the same uncertainty a second time. The reserve is not an owner preference or a hand-set bps amount.

## 9. Minimum fields per scheduled opportunity

The public data and outcome rows in the S2 accrual contract must bind these fields:

| Record | Required fields | Economic purpose |
|---|---|---|
| Opportunity identity | Scheduled UTC date, t0, opportunity ID, candidate/version, policy disposition, source-session IDs, raw/normalized hashes, causal sequence bounds, gaps and integrity state | Preserve chronology, scheduled denominator, and reproducible evidence identity |
| Option metadata | Instrument ID/name, product, expiry timestamp, strike, call/put, state, min amount, amount increment, contract size, price/quote units, tick, metadata source/version/hash | Select the same-expiry/same-strike pair and common minimum q without parsing names or guessing units |
| Per-leg books | Full reconstructed bids/asks and displayed sizes through q, extra captured depth limit, book-state hash, sequence, exchange time, local availability time, cutoff age, crossed/stale/gap flags, instrument ID | Entry VWAP, spread and visible-depth diagnostics, depth-feasibility and stress walks |
| Matching-expiry future book | Exact future ID/expiry, two-sided levels needed for strike selection, timestamps, sequence, state hash, integrity/freshness | ATM-forward strike selector only; no future trade, hedge, funding, or basis stream |
| Decision index | BTC-USDC index, instrument/source record, price, exchange time, local availability, sequence, hash | Causal strike selection and fee basis; not an expiry outcome |
| Simulated entry | Per-leg side, requested q, fill state, VWAP, touched/walked levels and quantities, USDC debit, cutoff, fee binding, source identity; explicit hypothetical/public-simulation label | Reconstruct debit and prevent simulated fills being represented as actual fills |
| Public option trades | Trade ID, exact instrument, aggressor side, price, amount, exchange time, source sequence/session, source hash | Match public same-size trade-response stress and signed public markout events |
| Stress observations | Stress episode ID, component role, order permutation, delay/horizon, pre/post book hashes and timestamps, quantity-q VWAP or mid, computed USDC scenario amount, coverage/missingness reason, overlap allocation | Evaluate both leg orders, immediate public response, and later public markout without double counting |
| Fee truth | Truth-pack version, fee fact IDs, official URL, page update/retrieval times, product/account scope, maker/taker rate, cap, effective interval and precision, effectivity state, no-discount scenario flag | Bind public conservative trading-fee scenario and owner-tier unknown |
| Delivery-fee truth | Official source/truth version, daily scope status, fee-rate/cap fields, applicable-leg and value-basis states, selected stress branch ID or UNKNOWN_BLOCKING | Preserve the unresolved daily fee truth without inventing applicability or amount |
| Official outcome | Exact BTC-USDC delivery response/request identity, event date, raw response hash, retrieval completion, first durable evidence commit/availability, mapping/truth versions, normalized outcome identity | Official terminal payout and causal availability |
| P* pairing | Decision reference and time, prior-outcome set/hash, exact matching horizon, P* method/version, score and adequacy state | Tie model uncertainty to strictly prior, eligible outcomes |

No futures/perpetual trades, perpetual stream, funding, basis, unrelated options/expiries, three-strike Q surface, continuous-day feed, or account/private endpoint is required by this minimum S2 cost contract. The exact selected ATM-forward strike still requires the matching-expiry future book. Do not reuse the current broad four-hour pilot as a substitute.

Evidence outside streaming market data consists of the versioned official public fee/product pages and their retrieval/version metadata. Owner-effective fees would require separately authorized non-private owner-supplied evidence only if a later claim explicitly requires owner-account economics; they are not required or inferred here.

## 10. Execution-mode and sufficiency decision

S2_DEVELOPMENT_EXECUTION_MODE_SELECTED is MARKETABLE_VISIBLE_DEPTH, as a public historical research assumption. It makes the entry price observable from causal displayed asks and avoids inventing passive queue fills. It does not claim actual fill probability, simultaneous execution, or atomicity. Passive maker is not selected because queue/fill probability and maker adverse-selection calibration are absent. Combo is not selected because no matching public combo-book execution evidence exists and this same-direction long straddle receives no published combo fee discount.

PUBLIC_DEVELOPMENT_COST_EVIDENCE_INCOMPLETE_BUT_REPAIRABLE is the current sufficiency classification. A public-only historical cost sensitivity is technically possible without paper/shadow fills. The versioned public cost evaluator enforces the finite trigger window and terminal book bound with deterministic fixtures. The 000F applied fee path remains unknown for unsupported effectivity and owner-specific scope. The narrow profile's causal pre-arm/readiness and selected-only stress capture transition are implemented and fixture-verified, but have not been venue-run, are not capture-authorized, and do not establish scientific admission. General prospective outcome ingestion remains unresolved. The first public data experiment is not blocked until paper/shadow solely to estimate its historical research scenario; paper/shadow would be required for claims about real fill probability or owner execution.

Although the narrow profile/phase implementation is deterministic and fixture-verified, positive executable-edge claims are not supported and development capture must not start while pre-capture/source-admission gates and prospective official-outcome ingestion remain unresolved. If a later opportunity lacks coverage for a stress-only term, that term becomes UNKNOWN_BLOCKING for that opportunity. Require the minimum net value to remain positive across both daily delivery-fee branches, both leg orders, all fixed delay points, and the complete eligible impact/markout stress set before making a public robustness statement.

This contract does not freeze numeric delta_cash, delta_always, B_cash, B_always, any cost-uncertainty amount, the model-risk reserve, sample counts, the accrual hard cap, or a strategy result. It does not register a trial or alter locked OOS, runtime-hardening, R4B2, or LIVE authority.

## 11. Primary evidence references

- Deribit truth pack: OV1-DERIBIT-2026-10-07.1; fee facts `fee.standard_option`, `fee.option_cap`, `fee.usdc_linear_delivery`, `fee.daily_option_delivery_current`, `fee.account_effective_trading`, and `fee.account_effective_delivery` in `configs/market_truth/deribit_btc_usdc.yaml`.
- Official Fees page: https://support.deribit.com/hc/en-us/articles/25944746248989-Fees (updated 2026-09-25 10:24 UTC; raw response bytes were not retained for the 2026-10-07 browser recheck, so no new source-body digest is asserted).
- Official Linear USDC Options page: https://support.deribit.com/hc/en-us/articles/31424932728093-Linear-USDC-Options (updated 2026-09-15 10:24 UTC; product settlement and OTM/ITM behavior).
- Official Linear Futures page: https://support.deribit.com/hc/en-us/articles/31424954805405-Linear-Futures (updated 2026-09-22 13:33 UTC; generated-future no-double-fee confirmation).
- Current contradiction record: docs/market_truth/deribit/CONTRADICTIONS.md, fee_daily_usdc_option_delivery.
- Cost arithmetic and failure behavior: src/ov1/execution/economics.py, with existing deterministic coverage in tests/test_execution_economics.py.
