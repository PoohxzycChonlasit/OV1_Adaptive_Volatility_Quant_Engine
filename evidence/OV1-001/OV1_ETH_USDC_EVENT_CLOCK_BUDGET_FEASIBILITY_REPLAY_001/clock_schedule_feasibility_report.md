# OV1 ETH_USDC Event Clock Budget Feasibility Replay 001

**Decision:** `CLOCK_SCHEDULE_NOT_ESTABLISHED`  
**Classification:** offline deterministic replay; not market evidence  
**Network activity:** zero HTTP requests; zero WebSocket sessions  
**Status:** bounded feasibility experiment closed; public runtime smoke remains not passed

## Inputs and integrity

The replay uses only session `runtime-smoke-0cb5c0e3047a4cffb0bb2f541488073a` from `F:/quant/reports/OV1_ETH_USDC_ACTIVE_CONTRACT_READONLY_PAPER_RUNTIME_SMOKE_001_20261109/run-80c5d9c174/`.

The original 32-entry manifest was rechecked: all entries match, with no missing or unmanifested files. Its SHA-256 remains `6ba467b08d3e1c9cd761466f781c4d4a498db88eb1b793a3a1e1c1fb0b34a82c`. The original request receipts, frame payloads, event timeline, paper journal and safety snapshot were not modified. Both SQLite snapshots pass `PRAGMA integrity_check`.

## Observed request and event timeline

There were eight public RPC calls in the archived run: `get_instruments`, `get_index_price`, selection `get_time`, `get_instrument`, pre-stream `get_time`, then one `get_time` per each of the first three incremental updates. No ninth clock request was sent. The four book updates were sequence-contiguous.

| Change ID | Venue event UTC | Local receive UTC | Callback dispatch UTC | Clock request | Evaluation UTC | Age + uncertainty at evaluation |
|---|---|---|---|---|---|---:|
| 220590513070 | 14:45:31.482 | 14:45:33.517469 | 14:45:33.522127 | #6, 305.453 ms RTT | 14:45:33.832121 | 2,691.2745 ms |
| 220590521430 | 14:45:32.282 | 14:45:34.084604 | 14:45:34.087612 | #7, 304.469 ms RTT | 14:45:34.397613 | 2,448.5505 ms |
| 220590545263 | 14:45:33.672 | 14:45:35.866939 | 14:45:35.871978 | #8, 284.451 ms RTT | 14:45:36.160424 | 2,823.9385 ms |
| 220590565784 | 14:45:34.971 | 14:45:37.113299 | 14:45:37.118304 | None: request cap reached | Not evaluated | Unknown |

Dispatch followed local receive by 3.008–5.039 ms. Evaluation followed receive by 293.485–314.652 ms. That interval comprises the callback dispatch, awaited `get_time` RTT, and 3.995–5.532 ms after the response. `asyncio.to_thread` prevents blocking the asyncio thread, but the collector awaits the callback before its next WebSocket `recv`, so frame consumption is serialized behind each request.

## Clock samples

For each sample, offset is `server_time - midpoint(local request, local response)`. Measurement uncertainty is `RTT / 2 + 1 ms`. The current event-age uncertainty additionally includes observed offset drift, the existing 100 ms allowance, and UTC/monotonic processing discrepancy.

| Request | Use | RTT | Offset | Measurement uncertainty |
|---:|---|---:|---:|---:|
| #3 | Selection cutoff | 284.081 ms | +63.5655 ms | 143.0405 ms |
| #5 | Pre-stream baseline | 304.687 ms | +76.3525 ms | 153.3435 ms |
| #6 | After update 220590513070 | 305.453 ms | +65.1465 ms | 153.7265 ms |
| #7 | After update 220590521430 | 304.469 ms | +50.1535 ms | 153.2345 ms |
| #8 | After update 220590545263 | 284.451 ms | +66.7965 ms | 143.2255 ms |

Observed offset change from baseline was -11.206 ms, -26.199 ms, and -9.556 ms for requests #6–#8. Those are realized changes over a few seconds, not a maximum drift rate or a defensible future cache-expiry bound.

## Schedule comparison

### A. Per-event calibration

This reproduces the archived behavior. A clock response completed before each event evaluation, so the sample was available at that decision timestamp. All three evaluated events failed the unchanged 2,000 ms age-plus-uncertainty rule. The current eight-call budget allowed three event checks after five pre-stream calls. The fourth event was recorded without evaluation.

### B. Cached calibration with expiry

The offline comparison uses only the latest clock response completed before each event’s callback dispatch: #5 for the first event, #6 for the second, #7 for the third, and #8 for the fourth. No later calibration is used for an earlier decision.

| Change ID | Cached sample | Sample age at dispatch | Point age using cached offset | Sample RTT uncertainty | Optimistic sum before drift |
|---|---:|---:|---:|---:|---:|
| 220590513070 | #5 | 2,315.136 ms | 2,116.4795 ms | 153.3435 ms | 2,269.823 ms |
| 220590521430 | #6 | 260.032 ms | 1,870.7585 ms | 153.7265 ms | 2,024.485 ms |
| 220590545263 | #7 | 1,479.897 ms | 2,250.1315 ms | 153.2345 ms | 2,403.366 ms |
| 220590565784 | #8 | 961.875 ms | 2,214.1005 ms | 143.2255 ms | 2,357.326 ms |

The last column omits calibration-age drift and is therefore only an optimistic screen, not an admissible uncertainty bound. It already exceeds 2,000 ms for every recorded event. The full cached-clock uncertainty is **UNKNOWN** because the archive cannot establish a maximum offset drift over an expiry interval. No cache expiry is justified.

### C. Periodic non-blocking recalibration

Issuing one asynchronous clock request per event could let the receive loop consume frames while requests are in flight. A decision that waits for its own response retains the observed 293–315 ms evaluation delay and the same one-request-per-event budget cost. Reusing a completed sample for multiple events becomes schedule B and still needs a defensible age/drift bound. A queued batch design would also need to preserve event order and reject events whose clock sample is unavailable; no such candidate was implemented or credited as safe.

## Budget exhaustion and safety

The prior early stop was caused by the event callback returning `REST_REQUEST_LIMIT`, which the collector interpreted as a WebSocket stop instruction. That coupling was repaired in the previous diagnostic: budget exhaustion now records an unevaluated event and returns no stop token. The existing REST cap remains eight; the independent session, message, and byte caps still govern shutdown. A frame without clock validation cannot produce a paper decision.

The archived paper account remains 100 USDC with zero reserves, positions, orders, fills, fees, realized P&L, and risk (0 / 5 USDC). The fresh-fixture tests verify durable `NO_TRADE`; existing tests cover stale/uncertain rejection, duplicate idempotency, out-of-order/sequence-gap rejection, and the independent stream cap. These fixture results are not claims of real-market improvement.

## Verification and status

Command:

```text
.\.venv\Scripts\python.exe -m pytest -q tests/test_eth_usdc_options_book_stream_008.py tests/test_eth_usdc_event_driven_paper_gate_009.py tests/test_eth_usdc_event_driven_public_acceptance_010.py -k 'not test_actual_mission_010_entrypoint_completes_offline_event_to_journal_path'
```

Result: **38 passed**. The excluded entrypoint test is outside this zero-network replay. No source change was justified: no lower-frequency schedule can be certified without a defensible calibration-age drift bound. The prior budget-decoupling implementation remains in place.

**VERIFIED:** the archived A schedule, per-event timings, request-budget use, clock arithmetic, fixture regressions, and original evidence integrity.  
**UNKNOWN:** a safe cache expiry; a maximum clock-offset drift rate; whether periodic sampling can meet both freshness and decision-latency requirements; and the upstream source of the observed event age.  
**Overall product state:** MVP not closed, `PAPER_ENGINE_READY` not established, Alpha not validated.

**Exactly one next Options product experiment:** `OV1_ETH_USDC_CLOCK_DRIFT_BOUND_QUALIFICATION_001` — offline qualification of a defensible clock drift bound and calibration expiry using the existing runtime clock source and deterministic perturbations, before considering another public smoke.
