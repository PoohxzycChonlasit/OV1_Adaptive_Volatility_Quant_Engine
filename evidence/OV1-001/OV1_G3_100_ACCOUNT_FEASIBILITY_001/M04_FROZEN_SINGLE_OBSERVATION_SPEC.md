# M04 — Frozen single-observation P/Q experiment

**Specification version:** 1, preregistered before any observation is acquired or reviewed.
**Decision timestamp:** `2026-10-30T00:00:00Z` (fixed; do not roll forward if data or quotes are missing).
**Execution status:** Design only. M05 acquisition is separately blocked pending rights confirmation and a valid origin-specific grant.

## Hypothesis and falsifiable question

For one fixed Deribit BTC_USDC Linear Options snapshot, does the nearest-forward long straddle show positive expected terminal value under the existing causal physical forecast after ask-side costs, standard fees, settlement fees, and the current-NAV risk gate, with no-trade cash as the baseline?

The null remains: reliable positive executable net expectancy has not been demonstrated. A positive result for one snapshot is a preliminary forecast comparison only; it cannot establish stable Alpha, strategy performance, or paper/live eligibility.

## Frozen instrument and selection rules

1. **Venue/product:** Deribit BTC_USDC Linear Options and its matching BTC_USDC expiry future. Inverse BTC options, USDT products, and other venues are excluded.
2. **Cutoff:** Use only messages whose collector `local_timestamp` is at or before the exact cutoff. Preserve exchange timestamps separately. For cross-channel joins, require each selected record to be no older than 60 seconds at the cutoff, the current repository quote-freshness limit. Missing, stale, crossed, invalid, or gap-affected inputs fail closed.
3. **Expiry:** Select the first listed daily BTC_USDC expiry whose remaining life at the cutoff is at least 24 hours and no more than 48 hours. Under Deribit's documented daily 08:00 UTC schedule, the expected target is `2026-10-31T08:00:00Z` (32 hours after cutoff). If the instrument is absent, do not substitute another expiry or timestamp.
4. **Forward:** Use the matching expiry future's contemporaneous valid mark/forward input. Do not invent a forward or silently substitute an index. If unavailable, the experiment is `INSUFFICIENT_INPUTS` and no trade.
5. **Strike and structure:** Among same-expiry strikes with valid, fresh paired calls and puts, select the strike minimizing absolute distance from the matching forward; ties choose the lower strike, then lexical instrument symbol. Candidate is one long call plus one long put at that strike, equal minimum quantity 0.01 contract per leg. No short legs, hedge, or re-optimization.
6. **Displayed size:** Each selected ask must show at least 0.01 contract available. Otherwise mark non-fill/no-trade. Do not assume a fill from the mark or mid.

## Frozen execution and risk model

- Entry is valued from each executable ask plus the mandatory one-tick adverse penalty; run fixed extra-slippage sensitivities of 0, 1, and 5 additional ticks per leg. For BTC premiums under 1,000 USDC/BTC, each tick is 5 USDC/BTC.
- Treat the stressed purchase as taker at the Standard options rate (3 bps) with the 12.5% premium fee cap, absent authenticated owner tier evidence. Use the current fee schedule only if effective at the fixed observation timestamp; otherwise stop for a versioned schedule.
- Use the published 0.015% USDC Linear delivery rate and 12.5% cap for ITM settlement. The symbolic fee formula is derived from the published rate/cap and remains explicitly labeled as derived. OTM legs expire worthless and incur no delivery fee. Model the post-April-2026 two-entry ITM process as one option delivery fee; the generated future is not charged twice.
- Hold to expiry with no early exit or delta hedge. This avoids unobserved exit fills but does not claim a full round-trip execution study.
- Use the hypothetical 100 USDC NAV and 5% current-NAV cap from M01. Use 0.50 USDC illustrative reserve as the primary stress; also report zero-reserve sensitivity. The reserve is a disclosed assumption, not a policy or empirically calibrated cost. Require premium + fees + reserve to fit both the 5 USDC risk budget and available USDC cash. If minimum-size exposure fails any gate, return `NO_TRADE`.
- USDT is not converted to USDC. If actual current NAV is not known in USDC, no position is eligible.

## Frozen P and Q provenance

- **P:** Use the existing replay-gated `estimate_physical_distribution` implementation on Deribit `btc_usdc` index prices from the trailing 365 days ending strictly before the cutoff. Forecast horizon is the exact selected expiry-minus-cutoff duration; use its non-overlapping horizon-aligned returns and existing causal cutoff/gap controls. Three aligned returns is only the implementation floor, not statistical sufficiency or evidence of forecast calibration. Report sample count, uncertainty, and insufficient-data results without tuning.
- **Q:** Use the existing replay-gated `estimate_q_distribution` from the same cutoff's valid option surface and matching expiry forward. Use explicit discount factor 1.0 as a zero-rate short-horizon assumption. The existing projector needs an explicit terminal upper support not fixed by canonical policy; predeclare a base support of `2 * max(forward, highest valid strike)` and report fixed support sensitivities at 1.5× and 3× the same maximum. Do not select the most favorable support. If feasibility or sign changes across these supports, classify the result as support-sensitive and `NO_TRADE`.
- If the linear USDC symbols/channels are absent from the provider's current documented coverage, the observation is invalid and no fallback to inverse options is allowed.

## Evaluation and attribution

- Under P, value the long straddle's terminal intrinsic payoff at the expiry distribution; subtract actual ask-side premium, entry fee, P-weighted ITM delivery fee, and the fixed risk reserve for the risk gate. Report the paid loss path separately from the reserve. Reserve is not booked as P&L.
- Under Q, report the risk-neutral distribution and the same gross payoff diagnostic. Do not call a Q value an expected realized return or an executable fill.
- Report approximate directional BTC beta as entry net delta times the P expected index move. Report the remaining P expected option payoff after that linear component as a model-implied nonlinear residual. Neither quantity is empirical Alpha; compare the candidate's net P estimate to zero-return USDC cash and label uncertainty.
- Require net P expected value to remain positive after all fixed execution/fee stresses and Q support sensitivities before classifying the snapshot as `PRELIMINARY_POSITIVE_FORECAST`. Otherwise classify `NO_TRADE` or `SNAPSHOT_ECONOMICS_REJECTED`. Even a preliminary positive forecast does not pass strategy acceptance, paper eligibility, or live gates from one observation.

## Stop/failure criteria

Any missing rights confirmation, acquisition grant, eligible BTC_USDC instrument, quote/depth, valid forward, causal P history, arbitrage-valid Q surface, current fee version, or current-USDC risk state results in `DATA_BLOCKED`, `INSUFFICIENT_INPUTS`, or `NO_TRADE` as applicable. No timestamp shifting, instrument substitution, market order, demo order, or live order is allowed. Preserve all missing-input and failed results; no parameter tuning follows a single observation.

## Required evidence if M05 is later authorized

Record exact instrument identifiers, data/source terms version, raw and normalized provenance hashes, exchange/local timestamps, quote age, depth, sequence/gap status, rule versions, selected P/Q identity/cutoff, every fixed support/slippage result, fee and settlement components, no-trade comparison, and a durable failure receipt. M05 remains blocked now; this contract does not authorize acquisition.
