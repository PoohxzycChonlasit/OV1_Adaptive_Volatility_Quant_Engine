# OV1_ETH_USDC_S1_SYNCHRONIZED_PAIR_CAPITAL_RESCREEN_001

## Verdict

Bounded observation attempt: **CLOSED / OBSERVABILITY_INSUFFICIENT**.

Synchronized pair admission and the conditional capital screen: **NOT CLOSED**. No Call/Put books were received, so no quote, liquidity, or risk conclusion is available. Decision quantity remains **zero**. Overall MVP remains **NOT CLOSED**; S1 remains 0/100; hard-bound actionability remains parked; Alpha remains not validated.

This was one public, read-only operational observation of the already frozen pair. It was not an Alpha test. No protected observations were opened.

## Frozen pair and metadata

The preregistered pair was retained without chain search or replacement:

| Leg | Instrument | ID | Expiry UTC | Strike | Active/state | Contract / minimum | Tick rule |
|---|---|---:|---|---:|---|---|---|
| Call | ETH_USDC-10NOV26-2120-C | 728681 | 2026-11-10 08:00:00Z | 2120 | true / open | 1 ETH per contract / 0.1 ETH | 0.2 below 50; 1.0 above 50 |
| Put | ETH_USDC-10NOV26-2120-P | 728682 | 2026-11-10 08:00:00Z | 2120 | true / open | 1 ETH per contract / 0.1 ETH | 0.2 below 50; 1.0 above 50 |

Both public instrument records identified linear ETH options with ETH base and USDC quote, counter, and settlement currencies. At subscription, the recorded time to expiry was 5,347.518 seconds (about 89 minutes). The separate ETH_USDC index snapshot was 2,115.1 USDC/ETH and contained no venue timestamp; it is not a matching-expiry forward.

Instrument metadata included maker commission 0 and taker commission 0.0003. These instrument fields do not establish account-effective fees.

## Public request and stream receipts

Three of at most eight public JSON-RPC requests were made. Each used the Deribit production public endpoint, returned HTTP 200, had no retry or redirect, and is preserved as raw response bytes.

| # | RPC method / requested data | Request UTC | Receive UTC | Raw response SHA-256 |
|---:|---|---|---|---|
| 1 | public/get_instrument — Call | 2026-11-10 06:30:51.777657Z | 2026-11-10 06:30:52.189831Z | 5be3757e43b6fcb0d82f2acd09eda9bf3aca64321a0935970df14855de228c32 |
| 2 | public/get_instrument — Put | 2026-11-10 06:30:52.199743Z | 2026-11-10 06:30:52.478868Z | 8b0e614bf0d172bac486e57d2ec6f2006d8433bbbed0c3b8e2f30bb0677bcca1 |
| 3 | public/get_index_price — eth_usdc | 2026-11-10 06:30:52.481878Z | 2026-11-10 06:30:52.751716Z | 13d1a4a466c3b4ef4feb3862bdcd1f673f1b05f52720300d99ec2102523e972f |

One WebSocket session opened at 2026-11-10 06:30:53.191734Z. It sent one public/subscribe RPC for exactly these two channels:

- book.ETH_USDC-10NOV26-2120-C.100ms
- book.ETH_USDC-10NOV26-2120-P.100ms

The only received frame was the correlated subscription acknowledgment at 06:30:53.384015Z. Its exact channel set matched the request but arrived in reverse order (Put, then Call). The frame SHA-256 is 7bdc9fb301bcce0eff9527c6c23f641d3769b0a60acef2a1e1f50e254032c704; the subscription request hash is 35ae5c68ca3af444b7cc9341ea2b2e3ea14ca9b3886bf4ceef19440f19851d34.

The pre-repair collector rejected the reordered acknowledgment as SUBSCRIPTION_CHANNEL_MISMATCH and stopped safely at 06:30:55.382573Z after 2.618414 seconds. The 120-second limit and REST budget were not exhausted. No retry, reconnect, second session, or additional acquisition occurred. This was an adapter validation defect, not source-access denial.

## Observation and admission result

- Raw book frames: 0; the one raw WebSocket frame was an acknowledgment.
- Initial book snapshots: 0.
- Incremental Call/Put updates: 0 / 0.
- Accepted book events: 0.
- Change IDs, per-leg sequence continuity, event timestamps, depth, and two-sided prices: unavailable.
- Strict preregistered admission (venue event-time skew <= 100 ms and local receive skew <= 2,000 ms): failed to obtain any book events; neither synchronization nor freshness can be evaluated.
- As-of paired-book diagnostic: 0 checkpoints; unavailable. No atomic or simultaneous pair quote is inferred.
- Absolute UTC clock confidence: unknown; the local QPC timer only provides elapsed-time measurement.

The strict thresholds were not relaxed. No event was retroactively called fresh. The existing stale sensitivity figure of 1.4072276 USDC is excluded historical arithmetic, not a quote from this capture.

## Conditional capital screen

No paired ask debit, displayed depth, fee amount, adverse-tick amount, or combined modeled risk load was calculated because there were no option books. Therefore the pair is neither established affordable nor established over the 5 USDC modeled-risk cap. Account-effective fees, exit execution and impact, settlement liabilities, and absolute clock confidence remain unknown. Paper equity is 100 USDC and decision quantity remains zero.

The retained preflight paper-account snapshot is a prior flat-account checkpoint, not a same-session trading journal: its SQLite integrity check was ok, it contained one SESSION_OPENED event and initial cash of 100 USDC, and its database SHA-256 matched the archived checkpoint manifest. The observation session itself recorded zero strategy evaluations, paper orders, fills, or exchange orders.

## Narrow repair and verification

After preserving the capture, the existing stream adapter was corrected to accept a subscription acknowledgment when the returned channels are an exact, unique set match regardless of list order. Duplicate channels remain rejected. The Call and Put reducers remain independent, and the existing 100 ms event-skew and 2,000 ms local-receive-skew gates remain unchanged. Offline tests cover reordered and duplicate acknowledgment cases. This post-capture change has not been validated against another live session in this mission.

The primary result remains OBSERVABILITY_INSUFFICIENT. A successful offline regression does not establish synchronized live books, affordability, actionability, paper readiness, or Alpha.

