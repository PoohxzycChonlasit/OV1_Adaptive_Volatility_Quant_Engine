# ETH_USDC synchronized straddle data admission

**Mission:** `OV1_ETH_USDC_SYNCHRONIZED_STRADDLE_DATA_ADMISSION_001`  
**Evaluated:** 2026-11-09 07:29:34 UTC  
**Result:** **CLOSED / DATA_INSUFFICIENT** for admitting one complete causal observation.  
**Overall paper MVP:** **NOT CLOSED**. **Alpha:** **NOT VALIDATED**.

## Decision

No observation was acquired or admitted. The allowed incident metadata cannot establish a date interval independent of both the quarantined M033/OOS holdout and the Mission013 records, so a candidate date cannot be certified without reopening prohibited data. The local stream adapter also cannot produce all required synchronized inputs or cover the preregistered 60-minute holding horizon. I therefore made zero market-data endpoint requests and opened no WebSocket subscription.

This is a data-admission result only. It is not an estimate of strategy performance, a fill, or a negative-EV finding. S1 remains unchanged: one unhedged same-strike/same-expiry long straddle, fixed 60-minute horizon, and at least 100 outcome windows spanning 30 dates and three months. No one-sample Alpha evaluation was run.

## Source feasibility

Deribit's public REST `get_order_book` returns a current book snapshot. A snapshot's timestamp and `change_id` do not reconstruct earlier L2 or prove a historical sequence. Deribit's public book WebSocket documents an initial snapshot and incremental updates with `change_id`/`prev_change_id`, so a future, bounded stream can support sequence checks from subscription time. The official options guidance documents ticker fields for bid/ask/mark IV, Greeks, underlying price/index, and index price. These are real-time capabilities; the official historical-data list inspected does not document historical L2 backfill.

The inspected local adapter is narrower: one exact option book with optional ETH_USDC index, up to 120 seconds, 500 messages, and 4 MiB. It has no paired call/put plus ticker capture and cannot observe the 60-minute exit. The REST reader is a snapshot path. Thus the existing local implementation cannot create the required one-window record.

Tardis is a plausible licensed historical source: it is listed by Deribit as a data partner and describes historical Deribit market data. Exact ETH_USDC daily-option coverage, synchronized ticker/forward fields, source and local-availability timestamps, sequence semantics, current license terms, price, and rights for this use were not established. No account access or purchase was attempted. A 2022 Deribit/Tardis free-data announcement is historical only and is not treated as current access authorization.

Documentation sources: [Deribit market-data collection guidance](https://docs.deribit.com/articles/market-data-collection-best-practices), [options data collection guidance](https://docs.deribit.com/articles/options-data-collection-best-practices), [public order-book API](https://docs.deribit.com/api-reference/market-data/public-get_order_book), [order-book subscription](https://docs.deribit.com/subscriptions/orderbook/bookinstrument_nameinterval), [ticker subscription](https://docs.deribit.com/subscriptions/market-data/tickerinstrument_nameinterval), [Deribit partner listing](https://insights.deribit.com/partners/), and [Tardis Deribit data description](https://docs.tardis.dev/historical-data-details/deribit). These pages were consulted for capability assessment; their raw response bytes were not saved, so no raw-page hash is claimed.

## Independence and quarantine

Contamination was assessed only from the existing S1 incident metadata. That metadata records that a prior recursive search traversed M033/OOS content, with filename and outcome visibility unresolved; the affected holdout remains quarantined. It also records prior access to Mission013 summary/reconciliation/diagnostic material and quarantines the linked records, while the date relation needed to prove a new observation independent is unknown.

This mission did not open or search M033/OOS material or Mission013 quarantined records. Since the allowed metadata has no usable date exclusion, independence of a new observation is **UNKNOWN**. No market data was acquired, so there are no event/availability timestamps on which to run causal, freshness, sequence, or cross-leg skew checks.

## Observation completeness

| Admission field | Result |
| --- | --- |
| Same expiry and strike for call and put | Missing: existing admitted contract evidence is one call instrument only |
| Call and put bid/ask plus size-resolved depth | Missing; no paired books captured |
| Venue event and local availability timestamps | Missing; no candidate data |
| Sequence continuity and freshness | Missing; no candidate data |
| Cross-leg/index/forward skew at the preregistered 100 ms limit | Missing; no candidate data |
| Causal 1-minute returns and 60-minute outcome | Missing; no historical or forward observation acquired |
| Same-expiry forward | Missing; the index is not silently substituted |
| Option IV and validated Greeks | Missing; local collector does not subscribe to ticker fields |
| Full-size exit bids at the fixed 60-minute horizon | Missing |
| Independent date separation | **UNKNOWN** from allowed incident metadata |

Entry observability and later outcome completeness are both `NOT_OBSERVED`; neither is represented as a failed market event. The machine-readable field inventory is in `admission_result.json`.

## Contract, liquidity, and cost screen

The existing exact raw contract record for `ETH_USDC-11NOV26-2420-C` reports `contract_size=1 ETH`, `min_trade_amount=0.1`, USDC quote/settlement, and a 0.2 tick with a 1.0 tick step above price 50. Official options guidance says option amounts are denominated in the underlying, so the minimum is 0.1 ETH, or 0.1 contracts at this 1 ETH multiplier. No same-expiry/strike put metadata or book is in the admitted evidence. Contract traceability for one call does not qualify a pair.

At minimum size, the two-leg premium debit would be `0.1 × (call ask + put ask)` USDC when asks are quoted in USDC per ETH. The frozen risk-cap check is that debit plus modeled lifetime entry/exit fees and adverse entry/exit cost assumptions is no greater than 5 USDC. The S1 primary paper fee scenario remains standard 3 bps taker, capped at 12.5% of each option premium, with 0–4 bps sensitivity; account-effective fees remain UNKNOWN. ETH daily delivery-fee applicability remains UNKNOWN, and S1 requires an exit before expiry or abstention.

There are no paired asks, bids, or depth quantities, so full-size liquidity is unsupported, numeric fees cannot be calculated, and fit within the 5 USDC aggregate-risk cap is **UNKNOWN**. No quote touch is treated as an execution. Cash remains the 100 USDC baseline; no simulated position, reserve, fee, fill, or P&L was created.

## Verification and disposition

- **VERIFIED:** the exact call-contract fields above are present in the existing captured raw instrument record; the preregistration still requires 100 windows, 30 dates, three months, and a 60-minute supported exit; the inspected local stream bounds do not meet that capture requirement.
- **UNKNOWN:** independent dates; put metadata; current historical L2 rights/coverage; synchronized pair liquidity; forward, IV/Greeks, timestamps, sequence, exit, modeled fee amounts, and risk fit.
- **IMPLEMENTED:** this mission's allowlist, source feasibility record, admission disposition, report, verification record, and hash manifest. No product code or S1 parameter changed.
- **TESTED:** local evidence/JSON and SHA-256 integrity checks only. No strategy regression suite was run because no code changed and no candidate observation was acquired.
- **CLOSED:** this bounded admission attempt is **CLOSED / DATA_INSUFFICIENT**. The overall MVP is **NOT CLOSED**; Alpha is **NOT VALIDATED**; strategy mode remains **NO_TRADE**.

## Exact remaining blockers

1. A non-sensitive date exclusion from existing incident metadata that establishes candidate-date separation from both quarantines, without opening either dataset.
2. A rights-cleared source and bounded collector that jointly provide same-expiry/same-strike call and put books, ticker IV/Greeks, underlying/index and a validated same-expiry forward, event and availability timestamps, sequence continuity, and the full 60-minute exit.
3. Paired executable depth and fee inputs sufficient to test both minimum legs against the 5 USDC risk cap.
4. If historical acquisition is proposed, source-specific ETH_USDC coverage, license rights, and price; no paid access is authorized by this result.

## Exactly one next product experiment

`OV1_ETH_USDC_INDEPENDENT_STRADDLE_OBSERVATION_CAPTURE_001` — first qualify a non-sensitive date exclusion from the existing incident metadata; only if it establishes independence, use one rights-cleared public or already-licensed capture path for a single complete 60-minute call/put/ticker/index/validated-forward window, then apply the frozen pair, causality, liquidity, fee, and 5 USDC risk admission checks. Do not access quarantined data or purchase a license without explicit budget authority.
