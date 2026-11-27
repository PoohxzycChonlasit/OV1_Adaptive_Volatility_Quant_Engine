# OV1_ETH_USDC_S1_SYNCHRONIZED_PAIR_CAPITAL_RESCREEN_001

**Frozen before this mission's first market request:** 2026-11-10T06:17:59Z  
**Purpose:** one observation-only paired-book capital screen; no strategy or Alpha evaluation.  
**Decision quantity:** zero under every outcome.

## Frozen pair and contract gate

- Call: `ETH_USDC-10NOV26-2120-C`
- Put: `ETH_USDC-10NOV26-2120-P`
- Expiry: `2026-11-10T08:00:00Z`; strike: `2120 USDC/ETH`.
- Do not search the chain or select a replacement. Fetch the two exact public instrument records independently and require both to remain active, open, linear ETH-base/USDC-quote-and-settlement options with matching expiry, strike, units, minimum quantity and increment. Require at least 61 minutes to expiry at preflight request start. If either gate fails, stop `CONTRACT_INELIGIBLE` with no WebSocket.

## Bounded acquisition

- Public Deribit Production read-only only.
- At most eight public REST/JSON-RPC requests total, including metadata and index-price requests; no retries or redirects. At most one WebSocket connection and exactly the two frozen public `book.<instrument>.100ms` subscriptions. The existing collector hard cap is 120 seconds total; no reconnect.
- Use `time.perf_counter_ns()` for local elapsed/receive/processing order (Windows QPC-backed in this runtime). Record UTC wall timestamps separately. QPC precision does not qualify absolute UTC accuracy.
- Preserve each raw WebSocket frame and raw REST body unchanged with SHA-256, plus method/URL, timestamps, status, JSON-RPC identity and instrument/channel provenance.
- Use the existing independent snapshot/delta reducers. Each leg has its own sequence chain; never compare change IDs across instruments.

## Decision rules frozen from the prior capital screen

- Original strict pair gate remains Call/Put venue last-book-change timestamp skew `<=100 ms` and latest local receive-time skew `<=2,000 ms`. Each pair book must be positive, open, uncrossed, two-sided, tick-valid, and show at least 0.1 ETH bid and ask depth per leg.
- Record each event's venue timestamp, local frame receipt UTC and monotonic time, callback/evaluation UTC and monotonic time, sequence IDs, and processing delay. Compute nominal venue-event age at evaluation for diagnosis, but absolute UTC error/drift remain `UNKNOWN`; therefore no market event can be `ACTIONABLE_VERIFIED` and trading freshness is not qualified.
- Primary strict admission requires the unchanged 100 ms venue skew and 2 s local receive skew, valid independent sequence state, full minimum-size two-sided depth, and the existing freshness guard. Unknown absolute clock bound remains a strict actionability blocker; do not relax or retroactively alter this rule.
- Separately, after both initial snapshots, each event callback creates a causal common-local-time as-of state from the latest previously received Call and Put books. Earlier checkpoints are immutable; no later update may revise an earlier checkpoint. Label these `AS_OF_OBSERVATION_ONLY`; they are not atomic quotes or fills.
- The first checkpoint containing both valid initial snapshots is the primary as-of capital diagnostic. Preserve and report every later complete checkpoint in chronology; do not select a cheapest, best-aligned, or lowest-risk checkpoint after observing the sequence.
- Re-screen each complete as-of state only using existing `walk_marketable_depth` and `standard_fee_policy`: 0.1 ETH on each leg, asks walked once, one adverse effective tick per leg, reported 3 bp taker scenario with 12.5% premium cap per leg, plus separate one-tick-per-leg risk reserves. Use one read-only public `eth_usdc` index observation only as the modeled fee input. Do not double-count spread or fees.
- Paper equity is 100 USDC; aggregate risk cap is 5 USDC; include existing commitments as zero only if the isolated paper-account checkpoint verifies that state. No orders, strategy evaluations or paper fills.
- Account-effective fees, settlement/delivery liabilities, exit costs, fill probability and hard-bound UTC freshness remain `UNKNOWN`. A modeled within-cap observation is conditional affordability only.
- If a strict-admissible selected pair exceeds 5 USDC, record `OVER_CAP_AT_OBSERVATION` and stop the session immediately. Do not inspect a replacement pair.

## Stop and integrity conditions

Stop without replacement if the contract is ineligible, source access fails, the subscription is rejected, a sequence gap/invalid frame occurs, or the 120-second limit is reached. Preserve all received raw frames and explicit rejection reasons. Do not use M033/OOS or quarantined Mission013 data. Normal strategy is `NO_TRADE`; hard-bound actionability stays `PARKED`.

No live/paper orders, positions, fills, private API, wallet, capital, Alpha evaluation, new clock qualification, fee audit, parallel collector, or Git delivery.
