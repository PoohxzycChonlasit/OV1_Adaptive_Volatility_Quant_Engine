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

The raw envelope stores `event_time`, `published_time`, `exchange_time`, `received_time`, `ingested_time`, and `available_to_strategy_time`. Explicit Deribit Unix-millisecond timestamps map to `exchange_time`; `event_time` remains null when feeds do not define a distinct event-time field, and `published_time` remains null when they do not supply a distinct publish timestamp. Local receipt and ingestion timestamps are preserved as observed, including equal or backward values caused by host-clock behavior. `available_to_strategy_time` records the observed local availability timestamp; it does not define causal order.

The causal-order contract is `ov1.raw_record_sequence_causal_position.v1`. The writer assigns one-based `record_sequence` values; a session must contain every sequence exactly once and in that order. `CausalPosition` binds the session, continuity, connection, arrival sequence, and observed availability UTC. UTC is descriptive evidence and may equal or regress without changing causal order. The writer, raw verifier, normalizer, replay, query path, and dataset materializer enforce sequence and continuity lifecycle integrity.

An authoritative causal view can be issued only by `VerifiedReplaySession.from_directory()` after sealed raw verification and deterministic normalization. Replay and view-authority stores are lexical implementation state created with the replay type; they are not exported as module attributes. The replay instance carries no mutable position or record accumulator. Its trusted snapshot contains only the session/source identity strings, verified raw records, normalized records grouped by raw sequence, an issuer capability, and integer sequence bounds/progress; it does not retain a mutable verified-session object or artifact mapping. `step()` is the only progression operation and replaces that frozen snapshot with the next verified raw sequence. `step()` emissions, inspections, and views receive detached record copies, so mutation of returned frozen-model objects cannot modify trusted snapshot data. Their causal position checks bind returned records back to the corresponding verified raw row. `authoritative_view()` takes no sequence or time input and derives its tuple only from immutable normalized records through the trusted consumed position. Before its first step the state reports `NO_MARKET_DATA_YET` and cannot issue a normal view. Each view includes a deterministic SHA-256 over its exact records, session, verified source identity, arrival sequence, and causal contract version. Its lexical mint registration binds the issuer capability and expected metadata, records, observed availability time, and digest; validation recomputes the verified prefix and digest. Existing snapshots remain unchanged as replay advances. Caller-selected sequence/time queries have inspection semantics only. No timestamps are sorted, clamped, or fabricated.

`VerifiedReplaySession` is a runtime-final, non-subclassable authority capability. `from_directory()` rejects any non-exact class before verification or backend registration, and every backend lookup requires `type(replay) is VerifiedReplaySession`. Only exact instances participate in replay authority; the class uses inherited object identity equality and hashing so replay keys retain the weak store's identity semantics. This contract does not claim protection against arbitrary interpreter or process compromise.

This boundary protects against supported and ordinary module/API mutation, including module attribute access, callable helper access, ordinary attribute access, and `object.__setattr__` against objects reachable through those paths. Python closures are not cryptographic secrets. Debugger or process-memory edits, `ctypes`, GC-based arbitrary object hunting, interpreter/runtime mutation, bytecode replacement, and deliberate traversal of function closure cells to extract implementation state are outside this in-process integrity model and constitute arbitrary process compromise. The implementation does not claim to contain hostile arbitrary code running in the same interpreter.

`VerifiedReplaySession.inspect_through(sequence)` is an operator/debug inspection API over the verified session. Its result is explicitly `INSPECTION_ONLY`; it cannot be passed as an authoritative view, establish “known at decision time,” or serve as strategy or promotion evidence. `ov1 data replay` uses this inspection path, reports `authority: INSPECTION_ONLY`, and treats `--decision-time` as descriptive metadata only. Dataset materialization continues to use the full verified session and deterministic normalized replay; inspection cutoffs do not enter dataset identity.

R4/R5 regression coverage includes direct and combined replay-instance mutation attempts, module registry exposure and replacement attempts, state-swap attempts, modified view metadata/content/digests, historical view validation after later steps, and deterministic replay prefixes through sequence 300. These runtime views remain distinct from dataset materialization and do not create strategy or promotion evidence.

Normalized prices and sizes use `Decimal` and explicit units: BTC Linear USDC option prices/strike/index are USDC per BTC, option amounts are BTC, and contract sizes are BTC per contract. IV and funding fields are explicitly labeled venue-reported without rescaling. Option best bid, best ask, mark, last trade, index, and underlying price remain distinct fields. Venue-supplied Greeks and IV values retain their source meaning. A grouped-book payload must explicitly contain both `bids` and `asks` as lists. Venue-supplied empty lists are valid; missing, null, or wrong-type sides reject normalization while preserving the raw payload. Normalized book levels are the levels reported by the depth-limited channel; the normalizer does not infer missing levels or call mark/mid executable.

Every normalized item links to a raw chunk ID and SHA-256, raw record sequence and hash, raw payload hash, normalizer version, and schema version. Replay includes typed capture events for connects, subscriptions, heartbeats, disconnects, reconnects, stops, seals, and gaps. Unknown gaps record detection and, when the feed resumes, a linked `GAP_CLOSED` observation; this bounds the observed interruption without asserting a missing-message count. WebSocket market data must match a unique connection and continuity established by `CONNECTING`/`CONNECTED`; after interruption, a fresh connection must be established and recorded as `RECONNECTED` before more data is accepted. Connection and continuity identifiers cannot be reused within a session. Public HTTPS discovery is bound to the fixed `continuity-000` / `https-public` identity. Capture-event timestamps remain descriptive; their sequence controls causal visibility. Discovery responses are retained exactly; only BTC Linear USDC instrument records are normalized from the broader settlement-currency response.

## Files and sealing

Each session has create-only `chunk-*.jsonl.partial` files while open. Appends are flushed and synced. A completed chunk is atomically renamed to `.jsonl` and hashed. Records are capped at 24 MiB and chunks at 32 MiB. The original options profile defaults to a 512 MiB session cap. The bounded OV1-001 derivative profile uses its explicit 4 GiB session cap, below the writer's absolute 8 GiB ceiling. `capture-manifest.json` seals the raw chunks and records counts, scope, endpoints/channels, time bounds, gaps, disconnects, reconnects, and the manifest hash. Normalization creates `normalized.jsonl` and a separate immutable `session-manifest.json` linked to the raw capture manifest. The finalized manifest carries normalized counts and hash for the OV1-000C dataset identity bridge.

OV1-001 is an additive `BTC_LINEAR_USDC_DERIVATIVES` profile using capture manifest v2 and normalizer v2. The original options-only capture remains manifest v1 / normalizer v1 with the same defaults and bounds. The derivative profile records future books and instrument-state updates alongside options, perpetual, index, funding, and lifecycle data, while reusing the same immutable raw writer, arrival sequence, continuity checks, verified replay, and raw-to-normalized lineage. Its pilot validator is limited to short smoke sessions; this profile does not add dataset materialization or strategy/promotion evidence.

Validation rejects partial or temporary files, a missing/truncated final newline, duplicate, omitted, reordered, or cross-session record sequences, invalid connection lifecycle transitions, unestablished or mismatched continuity references, raw payload hash mismatch, changed raw chunk bytes, changed normalized bytes, and manifest mismatch. Dataset identity binds the causal-order transformation contract and the finalized dataset bridge verifies normalized bytes by deterministic replay before materializing identity. Restart creates a new session directory; it never appends to an old partial session. A disconnect starts a fresh continuity and creates an explicit `GAP_UNKNOWN` event unless reliable venue sequence fields support exact missing bounds.

## Operator commands

Capture always requires an explicit duration and output directory. The hard duration bound is 120 seconds; there is no daemon mode.

```powershell
ov1 data capture --duration-seconds 30 --output-dir evidence/OV1-000D/public_pilot
ov1 data validate <session-directory>
ov1 data normalize <session-directory>
ov1 data replay <session-directory> --decision-time 2026-09-27T12:00:00Z --max-arrival-sequence 120
ov1 data inspect <session-directory>
ov1 data pilot --duration-seconds 14400 --output-dir evidence/OV1-001/public_four_hour --config configs/research/ov1_001_minimum_data_pilot.yaml
ov1 data pilot-config
ov1 data pilot-validate <session-directory> --smoke
ov1 data pilot-validate <session-directory> --full
```

The pilot accepts only the configured public, unauthenticated Deribit scope and a duration no longer than 14,400 seconds. Startup and runtime guards check disk, system-available RAM, and aggregate capture process-tree RSS. WebSocket messages are capped at 4 MiB; the receive high-water mark is 32 frames and pauses transport reads under backpressure. Queue depth is sampled through the installed client's frame queue. Raw records are written and hashed incrementally, and normalization plus deterministic replay stream bounded raw chunks. The pilot writes compact resource observations alongside the sealed session. A selected book or ticker crossing its freshness limit creates a lifecycle staleness event and capture continues, so the final coverage analysis can exclude stale observations without discarding later usable data.

`pilot-validate` requires exactly one of `--smoke` or `--full`. Both modes verify schema, raw integrity, normalized hashes, and two deterministic replays. Full mode streams the session and does not materialize all raw or normalized records in memory. Validation reports provenance and coverage only; it does not claim Q distribution sufficiency or strategy evidence.

The replay command’s arbitrary sequence/time query is always `INSPECTION_ONLY`. Session and materialized dataset identities prove data provenance only; they do not establish strategy evidence, profitability, or promotion eligibility.
