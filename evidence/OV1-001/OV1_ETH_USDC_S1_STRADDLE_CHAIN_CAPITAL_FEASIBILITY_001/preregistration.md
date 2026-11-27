# OV1_ETH_USDC_S1_STRADDLE_CHAIN_CAPITAL_FEASIBILITY_001

**Frozen before this mission's market-data requests:** 2026-11-10T05:21:25Z  
**Purpose:** bounded capital-feasibility screen only; not strategy evaluation, trading permission, or Alpha evidence.  
**Decision quantity:** 0 ETH / 0 contracts in every outcome.

## Objective and scope

Test whether the already preregistered minimum-size S1 same-strike, same-expiry
ETH_USDC long straddle can fit the existing 5 USDC modeled-risk ceiling at one
deterministically selected active chain pair. Reuse the frozen S1 contract,
fee and risk rules. Use public read-only observations only. Do not change S1,
its 100-window requirement, normal execution mode (`NO_TRADE`), or product
actionability policy. Exclude M033/OOS and Mission013 completely.

## Selection rules

1. Capture the complete public `USDC` option inventory with `expired=false`.
2. Define the candidate set using only metadata: active, open, linear
   `ETH_USDC` options with ETH base, USDC quote/counter/settlement, daily
   expiry on a non-Friday UTC date, and at least 61 minutes remaining at the
   local UTC inventory-request start. Require a Call and Put at the same exact
   expiry timestamp and strike, both permitting exactly 0.1 ETH / 0.1
   contracts under the verified 1 ETH multiplier.
3. Choose the earliest qualifying expiry with at least one complete Call/Put
   pair. Do not replace it if later quotes are unattractive or incomplete.
4. Use the matching active, open linear ETH_USDC future with the exact same
   expiration timestamp as the forward reference. Require its metadata to
   identify USDC quote/settlement and the same ETH base. Obtain a positive,
   uncrossed two-sided book and set the forward reference to its bid/ask
   midpoint. The future is a read-only price reference only; no future trade
   or hedge is permitted.
5. Choose the Call/Put strike minimizing `abs(ln(strike / forward_mid))`;
   exact ties choose the lower strike. The forward and option observations
   used to select the pair must be observed before any option-book cost is
   calculated. Do not select or substitute a cheaper pair after seeing prices.
6. If no same-expiry future book is supported by the authorized public data
   path, do not substitute ETH index or estimated-delivery price: stop with
   `DATA_INSUFFICIENT`. Missing Call or Put at the selected strike is also
   `DATA_INSUFFICIENT`.

## Book, liquidity, cost and stopping rules

- For the selected pair only, obtain public Call and Put books through the
  existing read-only adapter. A usable pair requires both books to be open,
  uncrossed, positive and two-sided; displayed ask and bid depth must each
  support the full 0.1 ETH minimum on each leg. Require Call/Put venue event
  timestamps within 100 ms and local receive timestamps within 2 seconds.
  The 2,000 ms guard is unchanged; absolute clock confidence remains
  `UNKNOWN`, so these data cannot authorize actionability.
- Walk ask depth for 0.1 ETH per leg. Use the observed asks once; do not add a
  second spread charge. Add one adverse entry tick per leg under the frozen
  S1 cost model. Model the reported standard 3 bps taker fee with its 12.5%
  premium cap per leg. Account-effective fees and venue rounding remain
  `UNKNOWN`.
- Add the existing one-tick-per-leg policy reserve separately from cash
  debit, fees and P&L. Risk load is existing aggregate risk plus premium
  debit, adverse entry ticks, modeled entry fees and the separate reserve.
  Existing paper cash is 100 USDC; aggregate risk ceiling is 5 USDC.
- If the selected pair's observed modeled risk is greater than 5 USDC, record
  `OVER_CAP_AT_OBSERVATION`, return `SELECTED_PAIR_OVER_CAP`, and stop. Do not
  inspect another pair or open a WebSocket.
- If the selected pair is within the modeled cap and the REST observations
  establish a plausible candidate, at most one WebSocket session with exactly
  two book subscriptions (selected Call and Put) may be used, for at most 120
  seconds, to confirm synchronized full-size depth. Total public REST
  requests, including failed attempts, are hard-capped at eight. No retries,
  redirects, other channels, or subscriptions. If existing code cannot meet
  the two-book subscription contract safely, stop rather than creating a
  parallel collector.
- Verdict mapping: `CONDITIONALLY_AFFORDABLE` only if all selected-pair
  metadata/book/depth/cost checks pass and modeled aggregate risk is <=5;
  `SELECTED_PAIR_OVER_CAP` for the stop condition above;
  `LIQUIDITY_INSUFFICIENT` for a valid selected pair whose two-sided full-size
  books/depth/synchronization fail; `DATA_INSUFFICIENT` for missing, invalid,
  unsupported or untraceable required fields.

## Known uncertainties and safety

No entry, paper order, fill, strategy evaluation, Alpha observation, wallet,
private API or capital use is authorized. Unknown account-effective fees,
exit costs, clock confidence, and settlement/delivery liabilities remain
explicitly unknown. Even a `CONDITIONALLY_AFFORDABLE` verdict is conditional
on the stated cost model and is not a product-wide liability bound or trade
approval. Hard-bound actionability stays parked. Existing source evidence,
worktrees and Git state are preserved; no staging, commit, push, merge, PR or
deployment is in scope.

## Verification and deliverables

Preserve exact request/response bytes, instrument metadata, timestamps, quote
books if reached, calculation inputs, decision reason, and a SHA-256 manifest.
Reconcile cash, risk and reserve arithmetic independently. Run only focused
regressions/checks for any narrowly necessary adapter repair. Success is one
auditable verdict from the four preregistered values above; it does not close
the overall paper MVP or validate Alpha.
