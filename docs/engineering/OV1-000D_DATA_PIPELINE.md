# OV1-000D Causal Public Market Data

## Scope and source boundary

The initial collector is limited to public Deribit production market data for BTC Linear USDC options. Deribit's `public/get_instruments` filter is by settlement currency, so the USDC options discovery response can contain other USDC-settled underlyings. That exact catalog response is retained as selection provenance; only BTC Linear USDC instruments are normalized and only up to two selected BTC options and the BTC USDC perpetual are subscribed. The collector selects at most one near-ATM call and one near-ATM put from the nearest expiry within seven days. It also reads the BTC USDC index and, when available, the `BTC_USDC-PERPETUAL` instrument. The runtime subscription set is bounded to the selected instruments, depth 10, and `100ms` aggregation.

Only `public/get_index_price`, `public/get_instruments`, `public/get_instrument`, `public/subscribe`, and heartbeat `public/test` are allowed at the capture boundary. Channels are built internally and checked against the selected universe. Private/user channels and `raw` intervals are rejected before a socket send. Production public endpoints are explicit constants and do not change `DERIBIT_ENV`, which remains the trading/test environment setting.

Current protocol references, checked 2026-09-27:

- [Deribit `public/get_instruments`](https://docs.deribit.com/api-reference/market-data/public-get_instruments)
- [Deribit `public/get_index_price`](https://docs.deribit.com/api-reference/market-data/public-get_index_price)
- [Deribit `public/get_instrument`](https://docs.deribit.com/api-reference/market-data/public-get_instrument)
- [Deribit `public/subscribe`](https://docs.deribit.com/api-reference/subscription-management/public-subscribe)
- [Deribit notification channels and unauthenticated intervals](https://docs.deribit.com/articles/notifications)
- [Grouped, depth-limited order book channel](https://docs.deribit.com/subscriptions/orderbook/bookinstrument_namegroupdepthinterval)
- [Deribit ticker channel](https://docs.deribit.com/subscriptions/market-data/tickerinstrument_nameinterval)
- [Deribit public trades channel](https://docs.deribit.com/subscriptions/trades/tradesinstrument_nameinterval)
- [Deribit perpetual funding/interest channel](https://docs.deribit.com/subscriptions/market-data/perpetualinstrument_nameinterval)

Deribit documents that `public/get_instruments` filters derivatives by settlement currency; this is why the broad catalog response is used only for selection provenance and BTC is the only normalized/subscribed underlying. The unauthenticated collector uses `100ms`/aggregated channels; Deribit documents `raw` as requiring an authenticated connection. The collector never authenticates.

## Time and normalization

The raw envelope stores `event_time`, `published_time`, `exchange_time`, `received_time`, `ingested_time`, and `available_to_strategy_time`. Explicit Deribit Unix-millisecond timestamps map to `exchange_time`; `event_time` remains null because these feeds do not define a distinct event-time field, and `published_time` remains null because they do not supply a distinct publish timestamp. Local receipt and ingestion timestamps are separate. `available_to_strategy_time` is the local ingestion time, the earliest point this persisted-data path permits OV1 to use the observation; it cannot precede receipt or ingestion.

Clock order is checked over market-data records in raw `record_sequence` order, grouped by `(capture_session_id, continuity_id)`. Within each group, `received_time` and `ingested_time` cannot regress and `available_to_strategy_time` must strictly increase. Lifecycle events do not participate in market clock ordering. A new continuity starts a new comparison stream; separate sessions are never compared. Any backward receipt/ingestion time or duplicate/backward availability raises `CAUSAL_ORDER_VIOLATION`; timestamps remain exactly as observed, and the writer refuses to continue or seal the invalid stream. Raw validation, normalization/replay, decision-view creation, and dataset materialization recheck the invariant.

`records_available_at` validates the complete verified raw context before applying its inclusive `available_to_strategy_time <= decision_time` filter, then preserves arrival order. Its normalized records must come from a verified replay; a standalone deserialized row lacks the raw continuity context and cannot produce an authoritative decision view. No timestamp sorting is used to hide an arrival-order violation. A large forward clock jump remains valid and delays the affected records.

Normalized prices and sizes use `Decimal` and explicit units: BTC Linear USDC option prices/strike/index are USDC per BTC, option amounts are BTC, and contract sizes are BTC per contract. IV and funding fields are explicitly labeled venue-reported without rescaling. Option best bid, best ask, mark, last trade, index, and underlying price remain distinct fields. Venue-supplied Greeks and IV values retain their source meaning. A grouped-book payload must explicitly contain both `bids` and `asks` as lists. Venue-supplied empty lists are valid; missing, null, or wrong-type sides reject normalization while preserving the raw payload. Normalized book levels are the levels reported by the depth-limited channel; the normalizer does not infer missing levels or call mark/mid executable.

Every normalized item links to a raw chunk ID and SHA-256, raw record sequence and hash, raw payload hash, normalizer version, and schema version. Replay includes typed capture events for connects, subscriptions, heartbeats, disconnects, reconnects, stops, seals, and gaps. Unknown gaps record detection and, when the feed resumes, a linked `GAP_CLOSED` observation; this bounds the observed interruption without asserting a missing-message count. Capture events preserve continuity boundaries and use their local observation time; the availability filter includes them only at or after that time. Discovery responses are retained exactly; only BTC Linear USDC instrument records are normalized from the broader settlement-currency response.

## Files and sealing

Each session has create-only `chunk-*.jsonl.partial` files while open. Appends are flushed and synced. A completed chunk is atomically renamed to `.jsonl` and hashed. Records are capped at 24 MiB, chunks at 32 MiB, and a session at 512 MiB. `capture-manifest.json` seals the raw chunks and records counts, scope, endpoints/channels, time bounds, gaps, disconnects, reconnects, and the manifest hash. Normalization creates `normalized.jsonl` and a separate immutable `session-manifest.json` linked to the raw capture manifest. The finalized manifest carries normalized counts and hash for the OV1-000C dataset identity bridge.

Validation rejects partial or temporary files, a missing/truncated final newline, duplicate/out-of-order local record sequences, cross-record causal clock violations, raw payload hash mismatch, changed raw chunk bytes, changed normalized bytes, and manifest mismatch. A finalized dataset bridge also verifies normalized bytes by deterministic replay before materializing identity. Restart creates a new session directory; it never appends to an old partial session. A disconnect starts a new continuity ID and creates an explicit `GAP_UNKNOWN` event unless reliable venue sequence fields support exact missing bounds.

## Operator commands

Capture always requires an explicit duration and output directory. The hard duration bound is 120 seconds; there is no daemon mode.

```powershell
ov1 data capture --duration-seconds 30 --output-dir evidence/OV1-000D/public_pilot
ov1 data validate <session-directory>
ov1 data normalize <session-directory>
ov1 data replay <session-directory> --decision-time 2026-09-27T12:00:00Z
ov1 data inspect <session-directory>
```

The session and materialized dataset identities prove data provenance only. They do not establish strategy evidence, profitability, or promotion eligibility.
