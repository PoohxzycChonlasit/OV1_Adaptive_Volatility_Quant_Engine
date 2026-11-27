# OV1 S2 Narrow Development Capture Profile

## Current disposition

`OV1_S2_NARROW_DEVELOPMENT_CAPTURE_V1` is a deterministic, nonlaunching
profile definition. Its builder and fixture validators are implemented, but the
profile is **not launch-ready**. The ATM pre-arm and cutoff-book implementation
is resolved by deterministic synthetic fixtures; this does not establish live
venue readiness or authorize capture. `S2_PHASE_CAPTURE_RUNTIME=IMPLEMENTED /
DETERMINISTICALLY VERIFIED / NOT VENUE-RUN`; the receiver uses one subscription
and one source session through the finite stress end. The runtime is classified
as `SAME_SESSION_FULL_SUBSCRIPTION_TO_STRESS_END`: it keeps every planned
candidate channel subscribed, retains its raw traffic, and marks only selected
call/put trades and books as stress evidence. `PROFILE_CAP_ENFORCEMENT=
IMPLEMENTED / DETERMINISTICALLY VERIFIED` for the S2 writer, normalized output,
metadata, manifests, receipts, and total structural envelope. Existing
prospective-outcome caps remain enforced by that separate path.

A structurally ready profile still sets `capture_launch_authorized=False`.
`REAL_VENUE_READINESS=NOT_VERIFIED` and `LAUNCH_READY=NO`. Remaining pre-capture
inputs and evidence gates include bootstrap/readiness controls, real resource
feasibility, `H_storage`, finite cost-bound support, and hard-cap evidence.

No real network request, venue outcome acquisition, capture, pilot, heavy
replay, strategy trial, OOS access, order, or trading activity occurred.
`PROSPECTIVE_OUTCOME_INGESTION=IMPLEMENTED / DETERMINISTICALLY VERIFIED /
NOT VENUE-RUN`; `DATA_ACCRUAL=NOT STARTED`, `R4B2_READY=NO`, and `LIVE=BLOCKED`.
The profile does not set numeric `H`, `K_cost`, `LOOK_VECTOR`, a candidate rule,
an owner delay, or an opportunity count.

## Frozen opportunity and phases

The opportunity identity is
`S2_DAILY_09UTC_MINIMUM_LOT_ATM_LONG_STRADDLE_TO_DELIVERY_NO_HEDGE`. Its
decision cutoff is exactly 09:00:00 UTC. Select the earliest active BTC linear
USDC option expiry after that cutoff whose authoritative metadata gives an
08:00:00 UTC expiry. Require a unique matching BTC linear USDC future with the
same metadata expiry. Do not parse instrument names to infer expiry, strike,
side, or quantity.

| Phase | Planned data and stop rule | Consumer |
|---|---|---|
| Discovery / pre-arm | Public BTC-USDC option and future metadata; pre-arm books for every same-expiry strike with both sides; the exact matching future book; causal `btc_usdc` index. Subscribe once to the full bounded candidate channel set before cutoff. | Build the full ATM candidate set and retain metadata and source lineage. |
| Entry cutoff | At 09:00 UTC, freeze the matching-expiry future midpoint, selected ATM pair, cutoff books, source/session identity, and decision digest. Require exchange time <= local availability <= cutoff, with the existing 100 ms freshness rule. | Full minimum-quantity ask walks and `btc_usdc` physical-return reference. |
| Short post-entry stress | Keep the same full subscription and connection through the monotonic stress deadline. Retain subscribed raw traffic; only selected call/put books and exact-instrument trades with source time in `[T0, T0 + 30s)` qualify as triggers. Required books may qualify through `T0 + 60s` inclusive. | Public-only legging, market-response, and markout stress. Never an actual-fill or OV1-caused-impact estimate. |
| Quiet wait | No high-rate derivatives stream between the short stress interval and expiry. | No frozen S2 evaluator input requires continuous hedge, rebalance, or exit data for this no-hedge buy-and-hold candidate. |
| Official outcome | A separate, one-shot prospective request for the exact official `btc_usdc` delivery price after expiry, retaining request, raw response, retrieval, durable-availability, mapping, and conflict evidence. | Official terminal payout and prequential P* outcome pairing. |
| Finalize / handoff | After stress completeness checks, seal the same market session and capped-normalize with the derivative v2 schema. Return a detached handoff for the existing outcome path; do not call its HTTP transport or reopen market evidence. | Reproducible raw → normalized → selected decision → later outcome lineage. |

Pre-arm readiness is event-based: exact subscription confirmation; a grouped
book accepted for every candidate option and the matching future;
source/session/connection identity; local availability strictly before cutoff;
and an increasing native change ID on one connection. If `prev_change_id` is
present, it must match the previously observed ID after the first accepted
record; the grouped documentation does not require that field. The receiver
currently replaces its in-memory book with each accepted pair-shaped grouped
message and does not reconstruct a delta chain. This is an implementation
assumption, not a source-verified initial or subsequent snapshot contract.
The grouped page documents a depth-limited, price-grouped book and an integer
notification ID, but it does not say whether every notification independently
contains the complete state within the configured depth or how missed source
notifications can be detected. The Notifications article describes initial
full-book and subsequent incremental behavior with ungrouped channel examples;
the options best-practices page says the same state-management mechanics apply
to option books without clarifying whether grouped channels are included.
Those general statements do not resolve the exact grouped channel's format.
Increasing IDs and the absence of a locally observed predecessor mismatch do
not prove lossless source continuity. The ungrouped channel separately
documents a full initial snapshot followed by action-tuple updates and
`prev_change_id`; those mechanics are not transferred to the grouped channel.
See Deribit's [grouped order book channel](https://docs.deribit.com/subscriptions/orderbook/bookinstrument_namegroupdepthinterval),
[notifications](https://docs.deribit.com/articles/notifications),
[options data best practices](https://docs.deribit.com/articles/options-data-collection-best-practices),
and distinct [ungrouped snapshot/change channel](https://docs.deribit.com/subscriptions/orderbook/bookinstrument_nameinterval). D-04 remains BLOCKED, so this profile is not launch-ready.

No fixed pre-arm duration is selected. A caller must supply a finite positive
`prearm_timeout_seconds`; the gate fails when that timeout or the cutoff arrives
before readiness. Once ready, the exact candidate set remains subscribed until
the cutoff and through the stress end. The gate retains one latest complete
book per instrument, each instrument's initial-ready timestamp, and only the
latest index observation; raw messages remain in the existing 512 MiB /
50,000-record bounded writer. Parsed in-memory state therefore does not grow
with pre-arm duration. The collector does not support a safe dynamic
unsubscribe/resubscribe phase, so the runtime preserves the full subscription
and separates `RAW_RETAINED` from `ELIGIBLE_FOR_S2_STRESS`.

## Evaluator input and stream consumers

| Evaluator input / field family | Required classification | Profile source or treatment |
|---|---|---|
| Option ID, expiry, strike, call/put, open state, minimum amount, contract size, metadata source identity/hash | `REQUIRED_FOR_ENTRY` | Public instrument metadata; exact metadata record is retained. The existing replay granularity path binds `min_trade_amount` as the quantity step and minimum under the versioned product contract. |
| Call/put bid and ask levels, displayed sizes, exchange and local-availability times, source session/sequence/hash, integrity and gap state | `REQUIRED_FOR_ENTRY` | Candidate option books are pre-armed; only the selected pair is used after cutoff. Walk up to the common minimum; if the ten-level book cannot fill it, return `INSUFFICIENT_EXECUTION_EVIDENCE`. |
| Matching future ID/expiry and two-sided cutoff book | `REQUIRED_FOR_ENTRY` | One exact matching-expiry future only; midpoint selects the strike. No future trades or hedge. |
| `btc_usdc` index price, event/availability time and source lineage | `REQUIRED_FOR_ENTRY`, `REQUIRED_FOR_PSTAR` | Exact index channel only. Never substitute `btc_usd`, a future midpoint, an 08:00 index, or a delivery price. |
| Selected-option public trades, trade ID/side/size/time/sequence/hash, and pre/post quantity-q books | `REQUIRED_FOR_STRESS` | Raw subscription includes every candidate option; only selected call/put records qualify economically. Trigger on source time in `[cutoff, cutoff + 30s)`, retaining all eligible items. Impact uses either aggressor side with amount `>=q`; buyer markout uses buyer-initiated trades and preserves the evaluator's no-minimum-size rule. |
| Fixed 100 ms, 1 s, 5 s, 30 s second-leg books for both leg orders | `REQUIRED_FOR_STRESS` | Exact horizons from `OV1_S2_PUBLIC_EXECUTION_COST_EVIDENCE_V2`; no interpolation, latency claim, or extra horizon. |
| Unique official delivery outcome, exact event date, request/response identity, raw hash, retrieval completion, durable evidence availability, mapping/truth version | `REQUIRED_FOR_OUTCOME`, `REQUIRED_FOR_PSTAR` | Separate prospective outcome phase. The general path uses an injected transport, retains exact bytes within the frozen cap, and binds the scheduled opportunity, exact expiry, truth pack, and sealed market-session identity. It is not venue-run. |
| Fee schedule, product terms, truth-pack versions and fee fact IDs | `STATIC_TRUTH_ONLY` | Existing committed truth pack and fee contracts; no streaming ticker or account feed. Owner-effective fees remain unknown. |
| Simulated entry walks, fee scenarios, stress amounts, payout, source quality rates and materialized identities | Derived outputs | Compute from source-bound inputs and the existing evaluator/materializer. Do not capture a claimed fill or an actual account result. |
| Perpetual/funding, unrelated future or expiry, noncandidate strikes after selection, broad tickers, future trades, account/private feeds, orders, positions, paper/shadow/live observations | `NOT_REQUIRED` / prohibited | Excluded from the profile. |

## ATM causality and phase runtime

The strike rule is the frozen minimum of `abs(log(K/F))` among strikes with an
open call and put, with lower strike as the exact-distance tie break. `F` is
the midpoint of the matching-expiry future book at the cutoff. The profile
pre-arms **all** paired strikes for the one target expiry; it never chooses a
neighbor if the final ATM pair is absent. A selected pair outside the persisted
pre-arm set, a post-cutoff book, stale book, crossed/locked book, sequence gap,
or incomplete ask walk fails closed. Entry books must have exchange time no
later than local availability, and both timestamps must be causal and within
100 ms of the cutoff, matching the S2 evaluator's freshness contract.

The full pre-arm set is limited to 14 option instruments (at most seven paired
strikes), one exact matching future, and the `btc_usdc` index. The bound is
derived from the existing 15-total-derivative-instrument manifest limit minus
that one future. The same-session subscription uses 30 channels at the maximum
candidate count (14 option books, the future book, the index, and 14 candidate
trade feeds), below the existing 64-channel cap. History traces the prior
12-option validation bound to
the broad pilot: the initial derivative v1 manifest in `d4037c39` capped two
options, then commit `27f7e663` introduced derivative manifest v2 with a
12-option cap and a pilot selector that takes three paired strikes for each of
two expiries (12 options), alongside two futures and a perpetual. It is an
inherited pilot-scope bound;
the code does not establish that 12 is a transport ceiling or a measured
resource limit. The 15-instrument and 64-channel values remain existing
manifest/pilot bounds, with no measurement claim. If
discovery returns more than 14 candidate option instruments, retain the full
set in the plan, report `CAPTURE_PROFILE_CAP_EXCEEDED` and
`ATM_CAPTURE_CAUSALITY_BLOCKED`, and do not truncate it. No current venue
instrument count was queried.

The existing generic capture path remains capped at two options, and the
existing derivative pilot path remains bound to its own 12-option broad
channel set. `receive_public_s2_market_phase_stream` reuses the existing writer
and WebSocket receiver with the exact S2 channel set, sends one subscription,
requires an exact acknowledgment, and keeps the same connection through the
stress end. It freezes a durable decision record referencing the selected
call, put, future, index, source/session identity, and every candidate's fresh
cutoff book lineage. No dynamic unsubscribe, second socket, reconnect, or
sequence renumbering is used. Raw subscribed traffic remains distinguishable
from selected-pair stress evidence. The detached outcome handoff is returned
only after the same market session is sealed and normalized. This is
deterministic implementation evidence only; it does not prove a future
production connection will be available or timely.

## Existing collector and integrity path

`receive_public_s2_market_phase_stream` uses the existing
`CaptureSessionWriter` and `_receive_public_stream`; it does not create a
second recorder. It sends one `public/subscribe` request with the exact sorted
`profile.subscription_channels`. The venue response is durably recorded and
accepted as acknowledgment only when its `result` is a list whose channel set
exactly matches the request. The stream does not send an unsubscribe, change
the channel set, open a second socket, retry, or reconnect for this S2 runtime.

For a text frame, the receiver checks the 4 MiB message cap before JSON parsing,
requires a subscribed allowlisted channel, and appends valid subscribed market
messages to the raw writer before semantic instrument/channel mismatch checks
and before phase-specific stress classification. Unrequested channels,
oversized frames, malformed JSON, and protocol failures terminate the attempt
explicitly; they do not produce a complete-valid market session. After raw
admission, every source record keeps its capture-session, connection,
continuity, local record-sequence, payload hash, venue exchange/event time,
receive time, ingest time, and strategy-availability time where the source
provides them. Source event time controls the frozen trade/book windows;
injected UTC and monotonic clocks make local arrival and finite runtime
deadlines deterministic in fixtures.

The writer assigns the next local sequence before constructing the record but
advances its durable sequence and byte/count usage only after the serialized
record is written and fsynced. It enforces the 24 MiB serialized-record cap,
512 MiB session-byte cap, 50,000-record cap, and S2 ledger before durable
admission. Book native change IDs must increase; a supplied `prev_change_id`
must link to the prior observed value. Trade source sequences are checked per
source. Pre-arm and phase runtime also bind the exact session, connection, and
continuity identity; any source gap or identity change fails the S2 attempt.

At the finite endpoint, the receiver checks its WebSocket frame queue. Any
pending frame or an unavailable queue count produces a failure rather than an
unbounded drain or a completeness claim. Finalization closes admission, records
the bounded terminal status, stops and seals the existing raw writer after
read-back validation, then streams normalization under its independent byte
cap. The normalized session manifest publishes only after cap checks; failed
publication removes temporary/partial normalized output. A sealed success
returns the immutable outcome handoff, while terminal failures preserve raw
evidence, a terminal status, and a bounded sidecar receipt; when raw sealing
cannot complete, the sidecar is kept outside the unsealed session directory.

## Literal channel plan

The profile's public request/control method set is:

| Method | Phase | Request / bound | Consumer |
|---|---|---|---|
| `public/get_instruments` | Discovery / pre-arm | Two allowlisted USDC catalog requests: active options and active futures. Each response is bounded by the existing 16 MiB public HTTP limit and counted inside the 512 MiB raw session cap. The API has no expiry filter in the current request contract, so metadata is filtered by its authoritative timestamp after receipt. | Identify the next eligible option expiry, paired strikes, matching future, and source metadata. No history is downloaded. |
| `public/subscribe` | Pre-arm through stress end | Exact sorted S2 channel set; up to 30 channels and 15 total manifest instruments at the maximum candidate count. One request carries all candidate books and trades, the matching future book, and the index. | Establish cutoff-ready candidate states and preserve the subscribed source stream through stress finalization. |
| `public/test` | Transport control only | Used only if the WebSocket server issues a heartbeat test request; bounded by the raw 50,000-record and 512 MiB session limits. | Preserve transport continuity / source-quality evidence. It is not a market-data stream or an economic input. |

The profile uses only these public channel forms:

| Channel | Phase | Instrument scope | Start / stop | Consumer |
|---|---|---|---|---|
| `deribit_price_index.btc_usdc` | Pre-arm through stress end | Exact BTC-USDC index | Starts with pre-arm; same subscription remains through the finite session end. Post-cutoff rows are raw-retained but not stress evidence. | Causal cutoff reference and source-quality lineage. |
| `book.{candidate_option_id}.none.10.100ms` | Pre-arm through stress end | Every paired strike for the single target expiry; maximum 14 option IDs | Starts after discovery, before cutoff; all channels remain subscribed through `cutoff + 60s` inclusive. Selected call/put books may qualify as stress evidence; other subscribed books are raw-retained only. | Causal ATM pair book and selected-pair legging/markout states. |
| `book.{matching_future_id}.none.10.100ms` | Pre-arm through stress end | One exact matching-expiry BTC-USDC future | Starts after discovery, before cutoff; the channel remains subscribed through session finalization. Post-cutoff rows are raw-retained only. | Future-midpoint ATM strike selection only. |
| `trades.{candidate_option_id}.100ms` | Pre-arm through stress end | All candidate option IDs, maximum 14 | Subscribed before cutoff and retained on the same stream. Only selected call/put trade items with source time in `[cutoff, cutoff + 30s)` qualify as triggers. | Preserve source continuity while exposing only selected-pair trades to stress evaluators. |

The receiver does not switch channel scope after selection. It keeps the one
full pre-arm subscription through stress finalization and explicitly separates
`RAW_RETAINED` traffic from `ELIGIBLE_FOR_S2_STRESS` records. The following are
excluded from the subscription: `perpetual.*`, funding, unrelated futures, a
second option expiry, `ticker.*`, broad trade history, ETH/SOL, private/account
channels, orders, positions, and any paper, shadow, or live feed. Unselected
candidate option traffic may remain in raw evidence but is not stress input.

## Frozen stress window and prospective outcome ingestion

The profile records:

```text
stress_trigger_start = decision_cutoff_utc = 09:00:00 UTC
stress_trigger_end = decision_cutoff_utc + 30 seconds = 09:00:30 UTC
latest_required_stress_book_time = decision_cutoff_utc + 30 seconds + 30 seconds
                                  = 09:01:00 UTC (inclusive structural cap)
```

The trigger interval is half-open: cutoff is included; a trade exactly at
`09:00:30 UTC` or later is excluded. This uses the maximum already-frozen
legging sensitivity horizon to bound the public-event sampling interval. It is
a protocol boundary for stress evidence, not an execution deadline, measured
latency, or claim that later market activity is irrelevant. The trigger
decision uses only the exact selected instrument and source-bound trade
identity/time/side/amount, before any future markout is examined. All qualifying
events are retained in canonical source order; no best/worst-event or
book-coverage selection is permitted.

Legging remains an independent cutoff-relative sensitivity path for both leg
orders at 100 ms, 1 s, 5 s, and 30 s. Impact accepts either aggressor side only
when displayed trade amount is at least `q`; buyer markout accepts
buyer-initiated trades under the current contract's no-minimum-size rule.
Neither path is an actual fill, OV1-caused impact, or fill-conditioned
adverse-selection estimate.

The evaluator preserves its existing first-valid-book-at-or-after-target
convention and records the actual source timestamps. A book must pass the
existing exact-instrument/source-session, causal availability, 100 ms
source-to-availability freshness, uncrossed, integrity, and sequence-gap
checks. No interpolation or indefinite carry is allowed. No event becomes
eligible after `09:00:30`; books may continue only to complete already-eligible
stress targets, with no exchange timestamp or local availability later than
`09:01:00`. If the required book is not present by that inclusive terminal
bound, that observation is unavailable. Partial horizons remain typed as
unavailable and cannot establish complete stress coverage. An empty eligible
trade set is missing stress evidence, never zero impact or zero markout.

Source/exchange timestamps decide trigger and book-window membership; local
monotonic time only closes the finite receiver at `T0 + 60s`. The receiver
does not drain frames after that deadline: an uninspectable queue or any
pending subscribed frame fails the attempt with terminal evidence. Disconnect,
source gap, malformed subscribed data, missing required stress books, and cap
overflow also fail closed. The runtime preserves already durable raw records,
does not reconnect or retry, and never marks a failed session complete-valid.
After a successful market-session seal, it returns a detached outcome handoff;
it opens no socket during quiet wait or expiry wait and makes no outcome HTTP
request.

The structural high-rate interval is now finitely bounded: trades stop at
`09:00:30`, and selected books stop no later than `09:01:00` (with the actual
post-trigger book tail limited to already-eligible targets). The evaluator's
existing overlap rule remains unchanged: same-instrument connected intervals
contribute only their largest stress; disjoint intervals add; call and put
remain separate. This policy does not create a finite cost bound `B_c` and
`K_cost` remains unresolved.

`delivery_prices.load_official_delivery_price_outcome` continues to validate
the historical committed count=5 probe and retains its exact outcome identity
and Git committer-time availability rule. The prospective
`prospective_delivery_prices.ingest_prospective_official_delivery_price` path
uses the unauthenticated public `GET public/get_delivery_prices` endpoint with
`index_name=btc_usdc` and the documented maximum `count=1000`. A lookup walks
offsets `0, 1000, 2000, ...` until the first page's `records_total` range is
covered; one empty page is still retained when `records_total=0`. The request
identity binds the scheduled opportunity, exact expiry/event date, profile,
source authority, request-created time, page offset/count, and series attempt
identity. The canonical page-request hash excludes per-attempt metadata.

The transport is injected; this module contains no HTTP client. Each page is
stored separately with exact raw bytes, SHA-256, byte length, HTTP/transport
status, retrieval start/completion, request identity, and local durability
record. The per-page response cap is 16 MiB and the sum of retained raw
responses across one series is also capped at 16 MiB. Series metadata has a
16 MiB cap within the existing 32 MiB manifest/receipt allocation, leaving the
other half for session metadata; the page count is bounded at 1,000. A
hash-bound immutable series manifest records the target,
`records_total`, ordered page offsets and identities, response hashes, retrieval
and durability times, completion state, and three separate dimensions:
`pagination_range_complete`, `pageset_consistency_checked`, and
`source_snapshot_atomicity_established`. Pages and series are atomically
published and re-read before authority is considered. The historical
Git-commit rule is unchanged.

The path reuses the existing protected `OfficialDeliveryPriceOutcome` type and
truth-pack mapping `BTC linear USDC options -> btc_usdc`. It converts the exact
08:00 UTC expiry timestamp to its UTC date and searches every retained page for
that exact date, without relying on row order. Range completeness means the
observed offsets and row counts cover the reported `records_total` exactly.
Page-set consistency means the observed total, cardinality, parsed protocol,
duplicate-date, response-hash, and integrity checks pass. Neither status proves
that separate requests observed one atomic source snapshot. The atomicity flag
is true only when a single response covers the exact range; here it means no
cross-request stitching is involved, not that Deribit documents an internal
snapshot token.

When `0 <= records_total <= 1000`, one response contains the entire currently
returned result set if its reported total, exact row cardinality, protocol,
raw-byte hash, and integrity checks pass. That single-response path supports
source-set authority: zero target rows yield `OUTCOME_NOT_YET_AVAILABLE`, one
target row uses the existing authoritative outcome path, and multiple target
rows fail as `OUTCOME_EVENT_DATE_AMBIGUOUS`. This bounded rule makes no claim
that Deribit documents an internal snapshot token or publication-time
guarantee.

When `records_total > 1000`, at least two requests are required. Even when
totals, cardinalities, unique dates, and response hashes all pass, those
structural checks cannot rule out a row moving across an offset boundary while
requests are in flight. Such a page set is retained as diagnostic evidence and
terminates as `OUTCOME_PAGESET_ATOMICITY_UNPROVEN`. It cannot mint an
`OfficialDeliveryPriceOutcome` or `OUTCOME_NOT_YET_AVAILABLE`, form a physical
return pair, or enter P*. Existing drift, malformed-page, repeated-page,
duplicate-date, offset-coverage, hash, and storage-cap checks remain fail-closed
failure detectors; they are necessary checks, not proof of multi-request
atomicity. No retries, repeated fetches, local sorting, or undocumented
ordering/revision assumptions create authority.

The deterministic boundary-shift fixture preserves `records_total`, expected
row counts, unique observed dates, and distinct response bytes while replacing
the target row at the page boundary. It passes the former structural checks but
now ends `OUTCOME_PAGESET_ATOMICITY_UNPROVEN`, demonstrating why the two
completeness dimensions cannot authorize a multi-page lookup.

Different authoritative retained prices for one expiry return
`DELIVERY_OUTCOME_CONFLICT`, preserve both series and page evidence, and revoke
process-local outcome, return-pair, and P* authority for both conflicting
identities. Same-price acquisitions remain separately retained while sharing a
deterministic logical outcome identity. No source revision or publication-time
guarantee is inferred.

Availability is no earlier than the latest page retrieval completion, all page
durability records, and the verified series-manifest durability time. Existing
physical-return and P* consumers continue to require
`outcome_availability_utc < forecast_decision_time_utc`; equality is
ineligible. Reusing an identical completed series verifies its existing hashes
and performs no transport call; an incomplete series is not resumed. The
outcome phase remains separate from the market-data session, uses the scheduled
opportunity and sealed-manifest hash only as source linkage, and creates no
global sequence. No market session is reopened or changed. Production
prefix-grid materialization and P* adequacy remain unassessed.

## Retention and resource envelope

The profile uses finite, structural caps rather than average throughput:

| Retained category | Maximum |
|---|---:|
| Instruments / channels | 14 option IDs, 15 derivative IDs total, 64 channels |
| WebSocket frame / public HTTP response | 4 MiB / 16 MiB |
| Market raw session | 512 MiB, 50,000 records; 24 MiB maximum serialized record |
| Market normalized session | 512 MiB through `normalize_session_streaming(max_output_bytes=...)` |
| Detached metadata copy | 16 MiB; original metadata response is already included in raw session bytes |
| Official outcome raw / normalized | 16 MiB aggregate across each page set / 16 MiB per opportunity; each page response is also limited to 16 MiB |
| Manifests and receipts | 32 MiB total; market-session manifests and receipts also have a 16 MiB suballocation |
| Fixed session and finalization overhead | 32 MiB |
| Terminal reserve | 3 raw records and 64 KiB; ordinary capture cannot consume this capacity |

The deterministic per-opportunity envelope is:

```text
S_max = 512 + 512 + 16 + 16 + 16 + 32 + 32 MiB
      = 1,136 MiB
```

The finite stress interval does not change this envelope: it is the sum of
existing per-category raw, normalized, metadata, outcome, receipt, and fixed
overhead caps. The 512 MiB raw and 512 MiB normalized limits already bound
retained bytes independently of observed throughput. No byte rate is measured
and `H_storage` is not derived.

`S2ProfileCapLedger` exposes category usage, cap, proposed increment, decision,
and failure reason. Pre-write checks reject overflow as
`CAPTURE_PROFILE_CAP_EXCEEDED`; exact-cap admission is allowed and no category
truncates, drops oldest data, or silently rolls over. The raw writer checks
frame, serialized-record, raw-byte, and record-count limits before durable
admission. The streaming normalizer independently checks normalized bytes and
manifest allocations before publication, then removes temporary output on
failure. Decision and detached handoff metadata, manifests, receipts, channel
and instrument counts, and the aggregate 1,136 MiB byte envelope are also
bounded. Ordinary raw and metadata/receipt admissions preserve the 3-record /
64 KiB terminal reserve. Existing prospective delivery ingestion retains its
own frozen page, series-raw, normalized-outcome, and outcome-metadata checks;
those limits were not duplicated or raised here. This envelope is a storage
input, not `H_storage`, a sample count, or the nuisance hard cap.

The planned acquisition has one market-data session and one separate outcome
session, run sequentially, one WebSocket subscription at a time, no more than
64 channels and 15 total manifest instruments. It is classified as a bounded
heavy public-data job and must honor `OV1_MAX_HEAVY_CONCURRENCY=1`. No CPU, RSS,
network-rate, or pilot measurements were made. `H_resource` remains unresolved
until the applicable owner-machine resource limits are independently known.

## Verification and current blockers

The deterministic profile, phase-runtime, writer, normalizer, cost-evaluator,
prospective-outcome, atomicity, and materializer fixtures pass. They verify the
full paired set without truncation, exact one-subscription acknowledgment,
cutoff immutability, source-time trigger/book boundaries, same-session raw
retention, explicit stress eligibility, finite terminalization, cap rejection
before publication, and terminal receipt preservation. The selected tests use
temporary local files and injected clocks/transports only. No network socket,
Deribit request, or capture was started. `REAL_VENUE_READINESS=NOT_VERIFIED`;
resource feasibility, `H_storage`, `K_cost`, numeric `H`, `LOOK_VECTOR`,
candidate freeze, accrual, and P* adequacy remain unresolved. `LAUNCH_READY=NO`;
do not capture while any pre-capture gate remains unresolved.
