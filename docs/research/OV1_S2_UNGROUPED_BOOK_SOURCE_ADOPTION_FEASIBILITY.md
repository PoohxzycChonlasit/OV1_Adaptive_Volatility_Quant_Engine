# S2 Ungrouped Order-Book Source Adoption Feasibility

Task ID: OV1_S2_D04_UNGROUPED_SOURCE_FEASIBILITY_001
Review date: 2026-10-08
Repository: F:/quant/OV1_Adaptive_Volatility_Quant_Engine

## Decision

**Source mechanics: CONDITIONALLY_FEASIBLE. Current OV1 adoption: BLOCKED / NOT ADOPTED.**

Deribit documents enough of the ungrouped channel to define a deterministic state reducer over notifications that are received: an initial full-depth snapshot, incremental price-level actions, and a per-message predecessor check. That makes it a technically plausible alternative source. It is not a drop-in replacement in this repository. The current allowlist, S2 profile, normalizer, and pre-arm/stress parsers accept the grouped channel and do not reconstruct full-depth deltas.

The evidence does not authorize a source switch. The existing D-04 gate is specifically about grouped-book semantics and remains BLOCKED. No research contract, channel profile, or admission gate was changed. The official ungrouped-channel documentation also conflicts with current product-specific documentation about BTC_USDC linear-future amount units, and it does not describe a periodic heartbeat or terminal delivery watermark. These conditions require owner-reviewed treatment before an ungrouped source could be admitted.

The owner instruction is **DO NOT CONTACT DERIBIT SUPPORT**. No support contact was made. This supersedes older handoff suggestions to send the grouped-channel question packet.

## Verified repository state

- Starting HEAD: 9a5803eebad12a277683e71e72cb14b20c51e4ac
- Branch: task/ov1-001-historical-live-readonly-feasibility
- Worktree/index: clean at preflight
- Repository root: F:/quant/OV1_Adaptive_Volatility_Quant_Engine
- Repository preflight: PASS
- No production code or tests were changed for this feasibility review.

Current research state remains unchanged: grouped D-04 BLOCKED; LAUNCH_READY=NO; DATA_ACCRUAL=NOT STARTED; zero eligible S2 pairs; zero registered formal trials; LOCKED_OOS=UNTOUCHED; PSTAR_ADEQUACY=NOT_ASSESSED; VALIDATED_ALPHA=NO; VALIDATED_EXECUTABLE_EV=NO; LIVE=BLOCKED.

## Official source-claim matrix

| Source class | Verified claim | Scope and limit |
|---|---|---|
| Official ungrouped channel page | The first notification is a full snapshot of all price levels. Later notifications contain incremental [action, price, amount] rows using new, change, and delete. Each notification has integer change_id; every message after the first has prev_change_id. Equality with the preceding message's change_id means no messages were missed. | This is the ungrouped channel contract. It does not state that numeric IDs increment by one. Use predecessor equality; never infer missing ranges from arithmetic. The page's timestamp is the time of last change in epoch milliseconds and is not marked required in its field schema. |
| Official notifications guidance | Explains snapshot then incremental updates, predecessor mismatch as possible missed updates, and re-subscription to obtain a full snapshot. It says notifications on a channel are sent in server order; different channels may interleave. | The concrete order-book examples use BTC-PERPETUAL. Re-subscription restores a current snapshot but does not recover the interrupted history. The page states no heartbeat cadence or final delivery watermark. |
| Official options-data guidance | Lists both full-depth and grouped option channels, says the same snapshot/update/change-ID mechanics apply to option books, says option amounts use the underlying coin, and recommends 100ms or agg2 for public connections. Examples use BTC options. | Supports applying the documented book mechanics to option books, including BTC examples. It does not resolve linear-future amount units. It describes full depth as all levels and identifies higher bandwidth/message volume than grouped depth. |
| Official general market-data guidance | Describes order within an instrument stream, aggregation intervals, per-channel subscription behavior, and limited historical backfill types. | General guidance is not an exact channel-specific promise that every internal market event is published separately at 100ms. A 100ms notification aggregates events. |
| Official ungrouped-channel units | The ungrouped channel page says futures amounts are in USD. | The wording is generic and does not distinguish inverse from linear futures. |
| Official product/grouped-channel units | The Linear Futures product page says linear-future order amounts use the underlying coin; the grouped-book page also says linear-future amounts use the underlying coin. | This conflicts with the ungrouped channel page for BTC_USDC linear futures. Do not select one interpretation silently. |
| Third-party implementation corroboration | The earlier grouped-book receipt records a third-party adapter claim about grouped replacement snapshots. | It is not Deribit authority and does not establish ungrouped channel behavior or resolve the units conflict. No third-party claim was promoted to official evidence. |

Official pages reviewed read-only on 2026-10-08:

- [Ungrouped order-book channel](https://docs.deribit.com/subscriptions/orderbook/bookinstrument_nameinterval)
- [Notifications and subscriptions](https://docs.deribit.com/articles/notifications)
- [Options data collection](https://docs.deribit.com/articles/options-data-collection-best-practices)
- [Market-data collection](https://docs.deribit.com/articles/market-data-collection-best-practices)
- [Grouped order-book channel](https://docs.deribit.com/subscriptions/orderbook/bookinstrument_namegroupdepthinterval)
- [Linear Futures product terms](https://support.deribit.com/hc/en-us/articles/31424954805405-Linear-Futures)
- [Linear USDC Options product terms](https://support.deribit.com/hc/en-us/articles/31424932728093-Linear-USDC-Options)

Rendered documentation was reviewed through official pages, but source response bytes were not retained. No page-body hash is asserted.

## Exact unresolved source guarantees

1. **BTC_USDC future amount unit on the ungrouped channel:** channel documentation says USD for futures; product terms and grouped-channel documentation say underlying coin for linear futures. This must be explicitly adjudicated for the exact BTC linear USDC expiry future before normalized amount values are represented as BTC or used in an economic walk.
2. **Numeric change-ID ordering:** change_id is an integer identifier; the docs do not guarantee strict numeric monotonicity or +1 adjacency. The documented continuity test is prev_change_id equality, so no numeric missing-range inference is supported.
3. **Continuity at a terminal boundary:** equality on each later received message detects a discontinuity when a subsequent message arrives. The reviewed pages state no heartbeat cadence, server watermark, or guarantee that the client can prove there was no unreceived final notification at a finite cutoff. Do not overstate the predecessor rule as a delivery-latency or terminal-watermark guarantee.
4. **Timestamp scope:** timestamp means last change in Unix milliseconds and is not marked required. It is not documented as publication time, local receipt time, durable availability, or a bound on message delay.
5. **100ms coverage:** events are aggregated over 100ms; no statement guarantees one message per interval or a separate notification for every underlying event.
6. **Action validity and atomic application:** the docs name new/change/delete and describe their meaning. The local reducer must define strict preconditions and atomic failure behavior for malformed, repeated, absent, or contradictory price-level actions; those local acceptance rules must not be misrepresented as additional venue guarantees.
7. **Bounded full-depth size:** the channel is unrestricted by depth, but the docs provide no maximum levels or worst-case message size relevant to OV1's local caps.

## Repository reuse and implementation gap

| Component | Reusable behavior | Gap before adoption |
|---|---|---|
| Raw capture model and allowlist | Raw payload bytes/text, payload SHA-256, source/session/connection identity, local sequence, venue timestamp, receive/ingest/availability times, and native IDs are already retained. | The public allowlist in src/ov1/market/data.py accepts only book.{id}.none.10.100ms, not book.{id}.100ms. |
| Capture writer and replay integrity | Existing writer checks local sequence and connection/continuity identity; native predecessor mismatches and non-increasing IDs fail closed as GAP_UNKNOWN without inventing a numeric range. The non-increasing-ID rule is a local guard, not a documented venue guarantee. | Existing end-to-end tests exercise current accepted channel forms, not an ungrouped snapshot/delta stream. A source profile must preserve raw/session integrity and prove the same gap classification in replay. |
| S2 channel builder | The profile bounds the maximum set at 14 option instruments plus one matching future, 30 channels for the maximum set, and 64 channels as the profile ceiling. | src/ov1/execution/s2_capture_profile.py emits grouped none.10.100ms book channels only. Exact channel identity and profile version require owner review. |
| Generic normalizer | It recognizes three-item action rows on non-grouped book channel shapes. | The helper drops the action token and converts rows to ordinary BookLevel values (a delete row therefore remains a zero-amount level rather than removing its price); it does not apply updates. The public allowlist blocks the ungrouped channel upstream. Normalized book models cap each side at 10 levels and label amount_unit as BTC. |
| S2 pre-arm and stress path | Existing code binds instrument, source time, availability, cutoff, native IDs, session identity, and per-instrument book state. The cost evaluator can consume a reconstructed two-sided ProfileBook and perform visible-depth walks. | S2PrearmGate parses only grouped pair-shaped full states and replaces its stored book with each accepted state. S2 phase capture calls that grouped parser for later books. There is no full-depth snapshot seed, delta reducer, ungrouped replay reconstruction, or ungrouped recovery epoch. |

Key implementation locations: src/ov1/market/data.py; src/ov1/market/storage.py; src/ov1/market/normalize.py; src/ov1/execution/s2_capture_profile.py; src/ov1/execution/s2_prearm.py; src/ov1/execution/s2_phase_capture.py; docs/research/OV1_S2_EXECUTION_COST_EVIDENCE_CONTRACT.md.

## Bounded offline verification

Preflight command: .venv\Scripts\python.exe tools\ai_harness\preflight.py
Result: PASS; no live or venue activity.

Focused offline command:

    .venv\Scripts\python.exe -m pytest tests\test_market_data_capture.py tests\test_s2_prearm.py tests\test_s2_capture_profile.py -q

Result: exit code 0; all 214 collected tests completed successfully (96 + 40 + 78). These fixtures verify current capture/storage/pre-arm/profile behavior. They do not test an ungrouped reducer.

| Required case | What current evidence establishes | Ungrouped adoption status |
|---|---|---|
| Initial full snapshot | Official channel documentation specifies it. | Not implemented or tested in the S2 path. |
| Incremental delta application | Official docs specify action rows. Generic normalization discards the action token. | Not implemented; cannot claim state correctness. |
| Sequence mismatch / missed notification | Official docs define exact predecessor equality. Existing storage records unresolved mismatches as GAP_UNKNOWN; grouped-path regressions pass. | Reusable control exists, but ungrouped channel is not admitted or tested. |
| Duplicate or out-of-order update | Existing grouped pre-arm rejects non-increasing IDs; raw writer preserves local order. | No ungrouped-specific reducer test. Do not infer a +1 sequence. |
| Resubscription / recovery | Official guidance says the first re-subscribed book message is a full snapshot. Current S2 runtime fails closed on disconnect and does not reconnect. | No recovery implementation. A new snapshot must start a new epoch and cannot bridge the failed interval. |
| Invalid/missing timestamp | Official timestamp is last-change time and schema does not mark it required. Existing S2 cutoff checks fail closed on missing/noncausal source time. | No ungrouped-specific test; retain separate source, receive, ingest, and availability times. |
| Unsupported amount units | Official source pages conflict for the linear future. Current BookLevel assumes BTC. | Unresolved; no unit coercion permitted. |
| Incomplete reconstruction / depth | Official ungrouped feed is unrestricted full depth. Current normalized schema and S2 state model are depth-10/grouped oriented. | Not implemented or tested; never accept a truncated or partially reconstructed state as complete. |
| Truncation, cap, or partial failure | Existing writer and profile have finite fail-closed caps. | No ungrouped size/backlog/resource test; cap enforcement alone does not establish full-depth feasibility. |

No new test code or production code was added. Synthetic tests establish local behavior only; they do not prove venue delivery or source completeness.

## Resource and data-quality risks

- The channel count would remain at most 30 for the existing S2 candidate set, but each book channel changes from grouped depth 10 to unrestricted full depth.
- Existing limits are 4 MiB per WebSocket frame, 24 MiB per serialized raw record, 512 MiB / 50,000 records per raw session, 512 MiB normalized output, 14 option IDs plus one future, and a 1,191,182,336-byte / 1,136 MiB structural per-opportunity envelope.
- These are enforced ceilings, not an estimate of full-depth feed size or resource feasibility. The source docs provide no finite depth cap. A single initial snapshot, burst of changes, or retained full state can exceed the frame, record, session, normalized-output, or processing budget. Existing caps must continue to stop and preserve failure evidence without silent truncation.
- Full-state memory and per-update CPU scale with all retained price levels across as many as 15 derivative instruments; no bounded full-depth state estimate, replay throughput, queue/backlog test, or owner-machine measurement exists.
- The current structural envelope can be reused only as a fail-closed ceiling if the future profile retains the existing byte/count caps. It cannot be called measured usage, reserved storage, or H_storage. D-07 output-volume preflight remains blocked.
- No market data, capture, resource-heavy benchmark, or venue connection was used to estimate these values.

## Minimal migration contract for owner review

If the owner wishes to pursue this alternative, define a separate versioned ungrouped S2 source contract. Do not mutate or relabel the grouped profile.

1. Pin exact channels as book.{instrument_id}.100ms and exact product scope: BTC linear USDC options plus the metadata-matched BTC_USDC expiry future. Preserve the existing index/trade scope and 30-channel maximum.
2. On the first notification of a verified new subscription epoch, admit only the documented full snapshot; if the optional type field is present, require snapshot on this first message and change on later messages. Retain the full snapshot; validate instrument identity, both sides, level uniqueness, ordering, finite positive price/size, message caps, and source lineage.
3. For each later type=change, validate integer change_id and require prev_change_id to equal the prior accepted ID. Do not require arithmetic adjacency. Parse all action tuples in order and apply the entire notification atomically; reject invalid action preconditions and never partially mutate state.
4. On missing/invalid predecessor, duplicate/regressed ID, malformed action, disconnect, incomplete snapshot, timestamp failure, unsupported amount unit, or any cap/backlog breach: close admission, preserve raw and terminal failure evidence, and fail the opportunity. No automatic reconnect or retry inside the S2 attempt.
5. A re-subscription's full snapshot begins a new source epoch. It may establish current state for a later separately authorized attempt only; it cannot erase or repair the failed attempt's gap.
6. Keep venue timestamp as last-change event time; preserve local receive, ingest, durable-write, and strategy-availability timestamps independently. Require the existing causal ordering and 100ms freshness rule at the immutable cutoff and stress horizons. A missing source timestamp remains ineligible; no timestamp may be relabeled as publication time.
7. Reconstruct full state from raw messages on replay, bind snapshot plus delta-chain hashes and final native IDs, then derive the book view needed for the existing quantity-q walk. Do not silently truncate to 10 levels before replay/reconstruction.
8. Resolve the BTC_USDC future size-unit conflict from applicable official source evidence or an owner-reviewed explicit representation that does not claim an unsupported unit. Options continue to use BTC size units as documented.
9. Recheck existing frame/record/session/normalized caps against synthetic worst-case fixtures and bounded local resource probes. Preserve failure evidence and the 1,136 MiB cap-based envelope; keep D-07 and any measured-resource claims blocked until independently satisfied.

This is a proposal for owner review, not an authorized implementation or research-admission change.

## Gate impact and remaining blockers

No readiness gate changes status in this review.

| Gate | Current status | Potential effect of an approved migration |
|---|---|---|
| D-01 phase runtime/cutoff | PASS to deterministic grouped implementation boundary | Reuse the single-session runtime, then reverify the ungrouped reducer and immutable cutoff path. |
| D-02 exact public subscription plan | PASS for the current grouped strings | Must be revised and reverified for exact ungrouped strings before an alternative profile can pass. |
| D-03 index/trade compatibility | PASS to documented/parser fixtures | Unchanged by the book-source choice. |
| D-04 grouped-book semantics | BLOCKED | Remains BLOCKED for the grouped channel. An alternative requires an explicitly owner-reviewed separate source-admission contract; do not mark this row PASS by substitution. |
| D-05 finite deadlines | BLOCKED | Still requires finite pre-arm and whole-attempt deadlines. |
| D-06 structural caps | PASS as enforced controls | Keep existing hard stops; full-depth throughput/resource suitability remains unproven. |
| D-07 output-volume preflight | BLOCKED | Still requires selected-volume free-space evidence and a check. |
| D-08 sealing and evidence completeness | PASS to current fixtures | Reuse writer/terminalizer only after ungrouped raw-to-state replay coverage passes. |
| D-09 cancellation mapping | BLOCKED | Still requires owner cancellation to reach fail-and-terminalize. |
| D-10 owner-operated entrypoint | BLOCKED | Still absent; no entrypoint is added here. |
| D-11 diagnostic disposition/denominator | BLOCKED | Still requires per-attempt diagnostic disposition and scheduled denominator. |
| D-12 separate owner authorization | BLOCKED | Still required for any future diagnostic/accrual run. |

Formal gates F-01 through F-09 remain BLOCKED. P* source pairs, a frozen P* training snapshot and numeric prefix grid, finite component cost bounds, numeric K/H and look schedule, official multi-page outcome authority, and a fixed prospective accrual/trial schedule remain outstanding. Source adoption would not itself create eligible observations or authorize a backtest. LOCKED_OOS remains untouched; no strategy trial or backtest was run.

## Fastest safe next action

**Owner-review a separate ungrouped-source migration contract and adjudicate the BTC_USDC linear-future amount-unit conflict from official documentation.** Only after that review should a later bounded task implement and test an offline reducer. Do not contact Deribit Support, switch the source, launch capture, or change research admission based on this feasibility result.
