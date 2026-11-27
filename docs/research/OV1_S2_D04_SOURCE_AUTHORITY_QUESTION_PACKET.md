# D04_SOURCE_AUTHORITY_QUESTION_PACKET

- **Status:** PREPARED; `SUPPORT_CONTACT=NOT_SENT`
- **Gate:** `D04_GROUPED_BOOK_SEMANTICS=BLOCKED / AWAITING_VENUE_CLARIFICATION`
- **Target channel:** `book.{instrument_name}.none.10.100ms`
- **Product scope:** BTC linear USDC options and matching BTC USDC expiry futures; request separate answers for each family.
- **Public documentation reread:** 2026-10-08 (UTC). The browser review did not retain source-page response bytes, so no page-body hash is claimed.

## Objective and boundaries

Prepare an exact, support-ready request and predefine how an official written response will be admitted and adjudicated. The current D-04 receipt remains the prior evidence record; this packet supplements it with a current source reread and a response-admission plan.

This task does not submit the request, connect to any Deribit API, capture market data, change a research contract, promote D-04, or authorize any run. It does not reopen the completed grouped action-tuple rejection, `GAP_UNKNOWN` treatment, duplicate-price rejection, immutable cutoff, 100 ms freshness limit, phase-specific capture, profile caps, or raw/session integrity rules.

## Current source-claim matrix

| Source class | Source and supported claim | Limit for the exact grouped channel |
|---|---|---|
| Official — grouped channel | [Grouped order-book channel](https://docs.deribit.com/subscriptions/orderbook/bookinstrument_namegroupdepthinterval): notifications are sent at the selected interval; the book is truncated to the selected price-level depth; `group=none` means no price grouping; `depth=10` is supported; both sides are `[price, amount]` pairs. For options and linear futures, amount is in the underlying base coin. The schema requires `instrument_name`, integer `change_id` (“id of the notification”), `bids`, and `asks`. It documents `timestamp` as an integer “timestamp of last change” in Unix-epoch milliseconds, but does not mark it required. | It does not state whether the initial or any later notification is a complete depth-limited replacement, what omission means, or how `change_id` establishes continuity. The sample/schema does not list `type` or `prev_change_id`; that does not prove either field can never be emitted. |
| Official — ungrouped channel | [Ungrouped order-book channel](https://docs.deribit.com/subscriptions/orderbook/bookinstrument_nameinterval): the first ungrouped notification is a full, unrestricted snapshot; later notifications are action-tuple increments; later messages carry `prev_change_id`, and a match to the preceding `change_id` indicates no messages were missed. It points to the grouped channel for a depth-limited, price-grouped snapshot. | These detailed mechanics are expressly described for the ungrouped channel. The cross-reference does not specify whether every grouped notification replaces state or how grouped sequence gaps work. |
| Official — general notifications | [Notifications guidance](https://docs.deribit.com/articles/notifications): lists both grouped and ungrouped book channels; describes initial full-book notifications, subsequent incremental updates, `prev_change_id` gap checks, and a fresh snapshot after re-subscription. Its examples and action tuples use `book.BTC-PERPETUAL.100ms`; the generic text does not reconcile those rules with the grouped channel’s pair-shaped, depth-limited payload. | Broad order-book wording may be intended generally, but it does not identify the exact grouped 100 ms semantics or explain how pair rows represent deltas. Do not treat the generic example as a grouped-channel guarantee. |
| Official — options guidance | [Options data collection guidance](https://docs.deribit.com/articles/options-data-collection-best-practices): explicitly lists both full-depth and grouped/capped-depth option book channels, then says the same snapshot, incremental-update, and `change_id`/`prev_change_id` mechanics apply to option order books. | It does not say whether “same mechanics” applies to both listed channels. It therefore leaves an important scope ambiguity—and possible tension with the grouped page’s pair-shaped schema—rather than resolving grouped replacement or continuity semantics. |
| Official — general market-data guidance | [Market-data collection guidance](https://docs.deribit.com/articles/market-data-collection-best-practices): describes per-instrument event ordering and says sequence identifiers such as `change_id` can support continuity checks; it also discusses aggregated feeds and the tradeoff between raw and aggregated subscriptions. | It does not define a predecessor rule, continuity token, or missed-notification detector for `book.{instrument_name}.none.10.100ms`. General per-instrument ordering is not by itself proof that a client received every grouped notification. |
| Third-party implementation corroboration | [NautilusTrader Deribit adapter documentation](https://nautilustrader.io/docs/nightly/integrations/deribit/): states that each grouped message is a complete depth-limited snapshot that replaces the book, and that aggregated messages do not use `prev_change_id` for sequence checking. | Useful corroboration only. It is not Deribit’s authoritative contract; the URL is a nightly documentation path. |
| Existing OV1 evidence | [Latest D-04 evidence receipt](../../evidence/OV1-001/OV1-001_S2_GROUPED_BOOK_SEMANTICS_EVIDENCE_RECEIPT.json), retrieved `2026-10-08T01:52:22Z`, records D-04 as blocked, replacement claims as corroborated but not source-verified, and grouped continuity/gap semantics as unknown. | The receipt is preserved as historical evidence. The current options guide’s broad “same mechanics” statement is recorded above; it still does not specify grouped-channel applicability. |

The available official material establishes channel shape, configured depth, interval aggregation, and some general order-book guidance. It does not settle the exact state or continuity contract for the target grouped channel.

## Exact unresolved guarantees

1. **Initial state:** Is the first notification after subscription a complete current state for both sides through the requested depth? Does the same rule apply after re-subscription? For depth 10, does “complete” mean every current level up to the best ten on each side, with all levels included when fewer than ten exist?
2. **Subsequent state:** Is every later notification an independent current depth-10 state that replaces both prior sides, or does it contain only changes? If it is a replacement, what does an omitted price level mean? How are empty sides represented?
3. **`prev_change_id`:** Is it emitted on this grouped channel? Is it required on every message after the first? What does presence, absence, equality, or mismatch mean for this channel?
4. **`change_id`:** What is its scope (instrument, channel, connection, or another unit)? Is it ordered, strictly increasing, or consecutive for grouped notifications? Can it jump because underlying events were aggregated? How does it behave across re-subscription or reset? Does a numeric jump alone indicate any loss?
5. **Missed-notification detection:** What venue-defined field or mechanism detects that a published grouped notification was not received? Can matching identifiers establish continuity, or is no such guarantee/detector provided? Distinguish intentional 100 ms batching of book events from loss of an already-published grouped notification.
6. **Recovery/current-book authority:** After suspected loss or a connection break, what supported recovery sequence restores an authoritative current grouped book? Is the first grouped message after re-subscription an independent current snapshot? Does recovery establish current state only, or also prove continuity across the interruption? If another snapshot method is recommended, identify it and explain its relation to the grouped feed.
7. **Timestamp:** Is `timestamp` always present on this channel or optional? The grouped schema describes it as the timestamp of the last change in epoch milliseconds. For a 100 ms aggregate, what event does that mean: the latest constituent book change, an interval boundary, publication time, or another time? Does it time the state represented by the complete payload?

For every answer, please confirm whether it applies separately and identically to BTC linear USDC option instruments and their matching BTC USDC expiry futures. Do not substitute BTC inverse futures, perpetuals, raw books, or the ungrouped channel.

## Copy-ready technical clarification request

**Submission status: NOT SENT.** The following is a draft only.

> **Subject:** Public grouped order-book semantics for BTC linear USDC options and futures — 100 ms
>
> Hello Deribit Technical Support,
>
> We are documenting the public classic JSON-RPC/WebSocket grouped order-book contract for research data validation. Please answer separately for:
>
> - BTC linear USDC option instruments; and
> - BTC USDC expiry futures matched to those options.
>
> The exact channel under review is `book.{instrument_name}.none.10.100ms` (`group=none`, `depth=10`, `interval=100ms`). Please identify any difference between the two product families. We are asking about the public grouped channel, not the raw or ungrouped book. No credentials or account-specific details are needed.
>
> 1. After a new subscription, is the first grouped notification a complete current-book snapshot for both bids and asks through the requested depth? Does this also apply to the first message after re-subscription? Please define “complete” for depth 10, including the case where one side has fewer than ten price levels.
> 2. Does every subsequent grouped notification contain the complete current state through depth 10 and replace the prior grouped state, or does it contain only changes? If it is a replacement, what do omitted price levels and empty side arrays mean?
> 3. Is `prev_change_id` included on this grouped channel? If so, when is it present, and what does a match or mismatch with the prior grouped message’s `change_id` guarantee? If it is absent, is that expected for every grouped notification?
> 4. What ordering and continuity guarantees apply to `change_id` on this exact channel? Please specify its scope, whether it is monotonic or consecutive per grouped notification, whether aggregation can produce numeric jumps, and how it behaves across resubscription or reset.
> 5. What venue-defined mechanism detects a missed published grouped notification? Can the client determine that all grouped notifications in a live sequence were received? Please distinguish the intended 100 ms aggregation of underlying book events from a notification that was published but not received.
> 6. After a suspected gap or connection interruption, what supported procedure restores a current authoritative grouped book? Does the first post-resubscription grouped notification restore current state only, or does it also establish message continuity? Please identify any recommended snapshot method and its consistency relationship to this channel.
> 7. Is `timestamp` guaranteed to be present on every grouped notification? The grouped-channel schema describes it as the timestamp of the last change in milliseconds since the Unix epoch. For an aggregated notification, what event does it timestamp, and does it correspond to the full state in that payload?
>
> Please identify any API/documentation version, effective-date, or known exception that limits these answers. A written response suitable for retaining as technical source evidence is sufficient.
>
> Thank you.

## Admission requirements for a future support response

Do not label support `SENT` unless there is evidence of actual submission through an official Deribit support channel. A prepared draft, internal note, or unsent email is not submission evidence.

Before using a response as authoritative source evidence, retain:

- **Verified official origin:** official Deribit support portal or an independently verifiable Deribit correspondence origin. Preserve enough portal/sender metadata to establish origin; a display name alone is insufficient.
- **Ticket/correspondence identity:** official ticket ID or other stable thread/reference identifier, plus the official portal/thread reference where available.
- **UTC response time:** the venue’s response timestamp with timezone/UTC conversion method recorded if the displayed time is local.
- **Complete relevant writing:** the exact submitted question and the complete relevant written answer, including follow-up messages, cited documentation, and relevant attachments. Do not extract only favorable sentences.
- **Exact scope:** public classic WebSocket grouped channel `book.{instrument_name}.none.10.100ms`; `group=none`, depth 10, interval 100 ms; BTC linear USDC options and matching BTC USDC expiry futures answered separately or explicitly confirmed to share semantics.
- **Version/effectivity:** API or documentation version, response date, effective date if different, and any product, connection, interval, or known-exception limits.
- **Provenance and integrity:** retain the original export or source artifact unchanged; record its exact-byte SHA-256 where the platform permits an export. Record the export/retrieval method and any limitation if exact source bytes cannot be exported. Keep any redacted working copy separate from the preserved original.

Suggested future evidence fields:

| Field | Required value |
|---|---|
| `support_contact_status` | `SENT` only with submission evidence; otherwise `NOT_SENT` |
| `official_origin` | Verifiable official portal/domain and sender or case metadata |
| `ticket_or_thread_id` | Venue-issued stable identifier |
| `submitted_at_utc` / `response_at_utc` | Actual UTC timestamps with conversion provenance if needed |
| `submitted_question_artifact` | Exact question and channel/product scope sent |
| `complete_response_artifact` | Full relevant response and attachments, not a paraphrase |
| `scope_and_limitations` | Instrument families, channel, version, date/effectivity, exceptions |
| `artifact_sha256` | SHA-256 of preserved original export bytes when available |
| `unresolved_items` | Any numbered question not answered explicitly |

No ticket ID, response timestamp, answer, or response hash exists yet.

## Predefined response adjudication

Keep these authorities separate:

| Authority | What must be established by official, scoped evidence | What it does not establish by itself |
|---|---|---|
| `BOOK_SNAPSHOT_REPLACEMENT_AUTHORITY` | First notification after subscribe/resubscribe and every subsequent notification are independent complete current states for both sides through the requested depth; replacing the stored grouped state is correct; omitted levels and empty sides have defined state meaning. | Receipt of every earlier grouped notification, uninterrupted observation, or a full-depth book. |
| `LOSSLESS_MESSAGE_CONTINUITY_AUTHORITY` | A channel-specific venue guarantee or sequence mechanism establishes whether every published grouped notification was received in order, including the meaning/scope of identifiers and reset/re-subscription behavior. | Current state merely because an observed ID increased, a socket stayed open, or local raw records are consecutive. |

For current-book use, also adjudicate the timestamp answer against the existing source-time and freshness rules. A missing timestamp remains missing; local receive time must not be substituted for exchange time. An observation without the required causal source time or within-limit age remains ineligible.

**D-04 may be marked PASS only when both authorities above are source-verified for the exact channel and product scope, and their documented behavior is compatible with the existing causal/freshness contract.** Ambiguous, partial, non-channel-specific, or third-party-only answers leave the corresponding authority UNKNOWN and D-04 blocked. A direct contradiction with the implementation or current contract is not a PASS; it requires a separately bounded repair or owner decision.

### If snapshots are confirmed but continuity is not

An authoritative confirmation of independent complete snapshots can support the narrow factual claim that a particular *received* notification is a current depth-limited book state at its source timestamp. It does not establish that earlier published grouped notifications were received, that gaps were detectable, or that a sequence is gap-free.

The current [execution-cost evidence contract, section 4](OV1_S2_EXECUTION_COST_EVIDENCE_CONTRACT.md) requires a continuous causal sequence with no unresolved gap; section 7 classifies a source gap or unknown sequence as `INVALID_OR_MISSING`. The [readiness matrix D-04 row](OV1_S2_PRE_CAPTURE_READINESS_MATRIX.md) and [diagnostic package specification](OV1_S2_DIAGNOSTIC_PILOT_MINIMUM_PACKAGE_SPEC.md) also require authoritative replacement and source-gap semantics and prohibit silently switching channels.

Therefore a snapshot-only response does **not** support research-eligible book evidence under the current contract. Any proposed “received-snapshot current-state only” research claim would materially change the source-integrity contract and requires explicit owner review, followed by deterministic contract/implementation verification. Until then, retain D-04 as `BLOCKED / AWAITING_VENUE_CLARIFICATION`; do not silently waive the gate. Even after any future owner-approved change, raw/session integrity, causal availability, timestamp interpretation, 100 ms freshness, immutable cutoff, phase boundaries, and profile caps remain mandatory.

## Smallest fallback if Deribit cannot provide the requested guarantees

Keep D-04 blocked, preserve the existing fail-closed research disposition, and do not use this grouped channel for a capture or research observation. Record the venue’s inability to confirm a guarantee only if an admitted official written response actually says so; silence or an unanswered ticket remains UNKNOWN. Do not infer continuity from increasing IDs, and do not switch to the ungrouped channel within this task. Evaluating another source/channel would require a separate bounded contract and implementation review.

`LAUNCH_READY=NO`; `LIVE=BLOCKED`; `PSTAR_ADEQUACY=NOT_ASSESSED`; `VALIDATED_ALPHA=NO`; `VALIDATED_EXECUTABLE_EV=NO`.

**Exactly one next action:** `OBTAIN AND ADJUDICATE THE OFFICIAL DERIBIT TECHNICAL RESPONSE.`
