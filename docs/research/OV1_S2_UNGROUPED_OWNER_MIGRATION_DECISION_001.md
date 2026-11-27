# OV1 S2 Ungrouped Order-Book Owner Migration Decision Package

**Task ID:** OV1_S2_UNGROUPED_OWNER_MIGRATION_DECISION_001
**Reviewed at:** 2026-10-08 04:16:21 UTC
**Decision state:** OWNER APPROVED FOR OFFLINE-ONLY OPTIONS PROTOTYPE (2026-10-10)
**Recommendation:** APPROVE OFFLINE-ONLY OPTIONS PROTOTYPE

## Objective and scope

Prepare an evidence-based owner decision on a narrowly scoped ungrouped order-book migration, reusing the same-day feasibility review rather than repeating broad feasibility research. The package separates source guarantees from local policy, inference, contradiction, and unknowns; defines a proposed research-only reducer contract; identifies gates before any real capture or strategy test; and gives the exact next implementation prompt.

This package does not implement a reducer, amend a source or research contract, enable a channel, authorize source admission, or change any readiness gate. Live remains blocked. No Deribit Support contact, API call, WebSocket connection, capture, strategy trial, backtest, or locked-OOS access occurred for this task.

### Task contract

- **Why it matters:** the current S2 collector accepts grouped books, while the documented ungrouped channel is a distinct snapshot/delta stream. Reusing it without a reducer would silently misstate book state and execution evidence.
- **In scope:** reconcile existing official-source evidence, assess the future-unit conflict and cutoff uncertainty, propose a fail-closed offline contract, and request one owner choice.
- **Out of scope:** code implementation, source-profile activation, public/private API access, WebSocket/capture, trading, strategy work, Support contact, and any change to source or research admission.
- **Risks:** unbounded full-depth state, atomic delta application, unrecoverable gaps, uncertain terminal completeness at cutoff, conflicting future amount units, and conflating an options-only prototype with full S2.
- **Verification:** confirm repository identity and clean state; review canonical, market-truth, profile, readiness, hard-cap, cost, and feasibility evidence; validate the durable package and receipt; run bounded repository checks only.
- **Success criteria:** all source claims are classified; options and futures authority verdicts are separate; the offline candidate is explicitly incomplete for full S2; existing caps and research gates remain unchanged; the three owner choices and a ready implementation prompt are recorded.

## Decision summary

The same-day feasibility report establishes that Deribit documents enough ungrouped book mechanics to define a deterministic reducer for messages that are actually received: a full initial snapshot, subsequent action deltas, and predecessor equality. It does not establish terminal delivery completeness at a finite cutoff, a maximum full-depth size, or a BTC_USDC linear-future amount unit for the ungrouped channel. The repository has no ungrouped reducer or S2 source profile.

**Recommended owner choice: APPROVE OFFLINE-ONLY OPTIONS PROTOTYPE.** This means a separate, deterministic, synthetic-input reducer prototype for BTC linear USDC option books. It does not include a real source, future book, index, trade stream, S2 entry, eligible observation, capture, or strategy test. It is reducer engineering evidence only.

The complete S2 research contract still requires the exact metadata-matched BTC_USDC expiry future. The existing profile uses that future's two-sided cutoff midpoint to choose the ATM-forward strike via the frozen `abs(log(K/F))` rule. Excluding it is therefore not established as compatible with complete S2. The future amount-unit conflict remains explicit even if a future price-only consumer were later proposed.

Grouped-book D-04 remains BLOCKED. The proposed offline prototype would not pass, waive, or relabel D-04, change the grouped profile, or satisfy any diagnostic or formal research gate.

## Repository baseline and evidence reviewed

- **Starting branch:** `task/ov1-001-historical-live-readonly-feasibility`
- **Starting HEAD:** `4a77d9dc329dc470de135a921304b1e335fabf72`
- **Starting worktree/index:** clean
- **Upstream relation:** 102 local commits ahead, 0 behind the configured origin branch at preflight; no push was attempted.
- `PROJECT_STATUS.md` still carried the prior feasibility review baseline `9a5803eebad12a277683e71e72cb14b20c51e4ac`. That was the parent of the feasibility-report commit at the current starting HEAD, not the starting HEAD of this decision task.

Primary repository evidence:

- `docs/research/OV1_S2_UNGROUPED_BOOK_SOURCE_ADOPTION_FEASIBILITY.md` — same-day source matrix, repository gap, resource risks, proposed migration, gate impacts, and limitations. SHA-256: `2d42fbe0d2e548036df67f5b2ca06e4677db623ad4e169f764c78367001d9403`.
- `evidence/OV1-001/OV1_S2_UNGROUPED_BOOK_SOURCE_FEASIBILITY_EVIDENCE_RECEIPT.json` — machine receipt for that review. SHA-256: `12d7a4e33338bacd23290ba6db5b9a927cd449cf1a97a28cbb4bb95e76ceb8dc`.
- `docs/research/OV1_S2_NARROW_DEVELOPMENT_CAPTURE_PROFILE.md`, `OV1_S2_PRE_CAPTURE_READINESS_MATRIX.md`, `OV1_S2_HARD_CAP_DERIVATION_REPORT.md`, `OV1_S2_EXECUTION_COST_EVIDENCE_CONTRACT.md`, the development nuisance-accrual contract, and chronological-split contract.
- Canonical Volumes I and II, `PROJECT_STATUS.md`, `HANDOFF.md`, `AI_HARNESS.md`, `SKILLS.md`, and the relevant Deribit market-truth documents.

The feasibility receipt records a read-only rendered review of the official pages on 2026-10-08. Its `page_body_sha256` is null: response bytes were not retained for the ungrouped channel, notifications/options guidance, or Linear Futures page. Do not describe those page-body hashes as independently verified. A separate official Linear USDC Options product page response is retained at `evidence/OV1-000B/delivery_price_public_probe/20261006T145351Z/official_sources/linear_usdc_options.http-200.bin`; its hash is `47cac3f4a19e068c994897d14a387f793437c2f1cf25598162eca11dfbbd0197`, recorded in the adjacent official-source capture receipt.

## Official source evidence and authority verdicts

### BTC linear USDC options

**Officially established within the cited scope**

- The product is BTC-underlying, USDC-quoted and settled, and linked to `btc_usdc`.
- The product page publishes a multiplier of 1 BTC per option contract. Product minimum size and API amount fields are distinct: a 0.01-contract product minimum does not by itself define an API quantity increment.
- The official options-data guidance reviewed on 2026-10-08 lists full-depth and grouped option books, says option book amounts are denominated in the underlying coin, and says the same snapshot/update/change-ID mechanics apply to option books.
- The official ungrouped channel reference reviewed the same day describes the first notification as a full snapshot and later notifications as incremental `[action, price, amount]` rows with `new`, `change`, and `delete`.

**Evidence-supported inference**

Reading the options guidance together with the ungrouped-channel reference supports applying the documented snapshot/delta mechanics and underlying-coin amount unit to BTC linear USDC option books. It is enough authority to scope a synthetic offline options reducer. It does not prove live delivery, every-event publication, complete state at a finite cutoff, or resource feasibility.

**Verdict**

`OPTIONS_BOOK_MECHANICS = DOCUMENTED FOR OFFLINE REDUCER DESIGN; LIVE/CUTOFF COMPLETENESS UNPROVEN.` Option sizes may be represented in BTC in an options-specific prototype. The 1 BTC-per-contract multiplier is an option product fact and must not be reused for futures.

Official references:

- [Ungrouped order-book channel](https://docs.deribit.com/subscriptions/orderbook/bookinstrument_nameinterval)
- [Options data collection guidance](https://docs.deribit.com/articles/options-data-collection-best-practices)
- [Linear USDC Options product terms](https://support.deribit.com/hc/en-us/articles/31424932728093-Linear-USDC-Options)
- [Notifications and subscriptions](https://docs.deribit.com/articles/notifications)

### Metadata-matched BTC_USDC expiry future

**Officially established within the cited scope**

- Product terms describe an in-the-money BTC linear USDC option settling into its matching expiry future at strike, with that future then cash-settling in USDC.
- The retained point-in-time truth-pack sample binds `BTC_USDC-27SEP26-84000-C` to `BTC_USDC-27SEP26` with the same exact expiry timestamp and `btc_usdc` price index. The current S2 profile requires selecting the exact matching future by authoritative metadata; it does not infer expiry from the instrument name.
- The sampled future metadata reports `contract_size=0.0001 BTC` and `min_trade_amount=0.0001 BTC`. Those are point-in-time instrument metadata values, not a universal multiplier for every future.

**Contradiction**

- The generic ungrouped order-book page says futures amounts are in USD without distinguishing inverse from linear futures.
- The Linear Futures product page and grouped-book page say linear-future order amounts use the underlying coin.
- The reviewed sources do not adjudicate the amount unit for a BTC_USDC linear expiry future on the distinct ungrouped channel.

**Verdict**

`MATCHED_FUTURE = REQUIRED BY THE COMPLETE S2 PROFILE; UNGROUPED AMOUNT UNIT UNRESOLVED.` Do not convert future amounts or label them BTC or USD for this source. Preserve raw values and an unresolved unit state unless applicable official evidence or an explicit owner-reviewed representation resolves the conflict. If a future consumer needs normalized amounts, depth economics, or quantity-based validity, fail closed. The options-only prototype omits the future solely to stay narrow; that omission does not satisfy full S2.

Official references:

- [Linear USDC Options product terms](https://support.deribit.com/hc/en-us/articles/31424932728093-Linear-USDC-Options)
- [Linear Futures product terms](https://support.deribit.com/hc/en-us/articles/31424954805405-Linear-Futures)
- [Ungrouped order-book channel](https://docs.deribit.com/subscriptions/orderbook/bookinstrument_nameinterval)
- [Grouped order-book channel](https://docs.deribit.com/subscriptions/orderbook/bookinstrument_namegroupdepthinterval)

### Snapshot, delta, predecessor, timestamp, and terminal boundary

| Claim | Classification | Consequence |
|---|---|---|
| First ungrouped notification is a full, unrestricted snapshot. Later notifications carry action/price/amount rows for new, change, or delete. | Official channel claim; options applicability is supported by the official options guidance. | A reducer must seed full state once, then apply all later actions. The current generic normalizer drops the action token and is not a reducer. |
| Later updates carry `prev_change_id`; equality with the preceding received `change_id` is the documented continuity check. General notification guidance recommends resubscription after a suspected gap. | Official channel claim. | Require exact predecessor equality. Do not infer missing ranges or require numeric `+1` adjacency. |
| Notification timestamps represent last-change time in epoch milliseconds; the timestamp field is not marked required. | Official channel claim. | Preserve the venue time as event time only. It is not publication, receipt, durable-write, or strategy-availability time. Missing or noncausal time is ineligible under the proposed local S2 policy. |
| A later subscription starts with a full snapshot and restores a current state. | Official general notification guidance. | It begins a new local epoch. It cannot bridge or repair the prior epoch's missing history. |
| A 100 ms channel aggregates events; the reviewed source does not promise one published message per internal event or per interval. | Official aggregation description; stronger delivery-frequency claim unknown. | Do not equate no received notification with no market change. |
| A later predecessor mismatch detects a break only when a later message arrives. No reviewed page defines a heartbeat cadence or final delivery watermark. | Official-source review limit / unknown. | At a finite cutoff, absence of another received delta cannot prove that no final notification is still undelivered. Queue emptiness, elapsed time, or successful sealing is not a venue watermark. |
| No maximum full-depth level count or worst-case message size is documented in the reviewed source set. | Unknown. | Existing caps must stop and preserve the failure; do not truncate and call the result full-depth. |

Local reducer rules for malformed rows, duplicate levels, action preconditions, numeric bounds, atomic application, timestamp eligibility, and local caps are OV1 policy. They must be labelled as local acceptance rules, not added to Deribit's published guarantee.

## Proposed research-only source and reducer contract

This is a proposal for owner approval, not an adopted source contract.

1. **Isolated profiles.** Define a new versioned ungrouped profile; never relabel or mutate the grouped profile. The eventual full S2 profile must include the ungrouped book for every candidate option and the exact metadata-matched expiry future, while retaining the existing `btc_usdc` index and selected-option trade scope. The offline prototype profile is a separate, nonlaunchable, options-only fixture profile.
2. **Exact channel identity.** The ungrouped book form is `book.{instrument_id}.100ms`; it is distinct from the existing `book.{instrument_id}.none.10.100ms`. Do not add it to the public allowlist or a launch path as part of the offline prototype.
3. **Snapshot admission.** Only a complete initial snapshot in a new epoch can seed state. Require both side fields to be arrays; validate finite positive prices and amounts, unique price levels, bids ordered high-to-low, and asks low-to-high; preserve all available levels; and reject incomplete or over-cap state. If the source message has a type field, the first accepted message must be `snapshot`; subsequent messages in that epoch must be `change`. Never truncate to ten levels.
4. **Delta and continuity.** Require integer `change_id`; on every later message require `prev_change_id` to equal the prior accepted `change_id` exactly. Do not infer arithmetic adjacency. Parse every action row in message order and validate finite positive prices and valid amount values. Local preconditions: `new` requires an absent price, `change` requires a present price, and `delete` requires a present price. Apply rows in payload order against staged state; repeated price targets are valid only when every staged precondition remains satisfied. Reject unknown actions, malformed values, invalid preconditions, and invalid resulting book order. Stage and validate the entire update before commit; any failure leaves the accepted state unchanged and invalidates the epoch.
5. **Numeric and state bounds.** Use explicit finite bounds for input bytes, action rows, price levels per side/instrument, aggregate live state, numeric token length/exponent, and replay work. Check limits before allocation and include the temporary atomic-application state in the bound. Preserve the existing frame, record, session, record-count, normalized-output, metadata, receipt, and aggregate caps. Any excess fails closed with evidence; no truncation, oldest-level deletion, rollover, or partial-state admission. These bounds are engineering limits, not venue depth guarantees or benchmark results.
6. **Epoch and recovery.** A disconnect, gap, malformed message, timestamp failure, or cap breach terminally fails the epoch/opportunity. A later snapshot starts a distinct epoch and cannot clear or repair the failure. The offline prototype tests epoch identity only; it implements no reconnect, retry, or capture.
7. **Raw evidence and deterministic replay.** For future authorized capture, retain exact raw payload bytes before normalization, payload hashes, instrument/channel identity, session/connection/epoch, local sequence, timestamps, reducer version, cap configuration, initial snapshot hash, ordered delta hashes, and final accepted native IDs. Replay must rebuild the same state and hash from the immutable chain. Synthetic fixture bytes are not venue evidence.
8. **Causal time and cutoff.** Keep source event time, receive, ingest, durable-write, and strategy-availability timestamps distinct. Enforce the existing causal order; source event time must not exceed strategy availability. At immutable `t0`, use only messages whose event time and strategy availability are no later than `t0`; do not repair the cutoff with a later-arriving message, even when its event time predates `t0`. Require the existing maximum 100 ms age at `t0`, no unresolved predecessor gap, and all existing integrity checks. Missing source time is unavailable, never filled or relabelled.
9. **Terminal completeness.** Record `TERMINAL_COMPLETENESS=UNKNOWN` at a finite cutoff unless an admitted source guarantee or separately owner-approved rule establishes a valid interpretation. Under this proposal, an unknown terminal boundary is not an eligible complete S2 book and cannot support a strategy result. A local waiting period cannot be promoted into a venue delivery guarantee.
10. **Future-unit treatment.** The complete profile still binds the exact matching future by metadata. Preserve its ungrouped amount as raw/unknown; never convert or use it for amount-dependent economics until the source conflict is resolved or the owner explicitly accepts a representation that makes no unsupported unit claim. Options remain BTC-denominated as documented.
11. **Fail-closed conditions.** Reject missing initial snapshot, invalid or mismatched predecessor, duplicate/regressed IDs under the local conservative guard, malformed/unknown actions, invalid levels, incomplete state, unsupported units where needed by a consumer, missing/noncausal timestamps, stale/crossed S2 books, post-cutoff repair, epoch transition, replay mismatch, or any cap/deadline/backlog breach. Preserve the raw inputs and a terminal reason where available.

### Narrowest implementation candidate

The first code task should be an **offline-only options reducer prototype** under a new isolated profile. It may use synthetic, hash-bound option snapshot/delta fixtures only. It should prove deterministic local reconstruction and failure behavior for the documented options mechanics.

This prototype excludes the matched expiry future, index, option trades, real transport, production allowlist, current S2 pre-arm/stress integration, and outcome ingestion. It cannot select an S2 ATM strike, establish a complete S2 opportunity, mint a P* pair, create a research observation, or demonstrate source delivery or resource feasibility. Full S2 remains blocked until the future requirement and all source/cutoff/resource gates are handled.

## Resource and cutoff risk assessment

The existing S2 structural ceilings must remain unchanged:

| Cap | Existing ceiling |
|---|---:|
| Candidate instruments / channels | 14 option IDs, 15 derivative IDs total, 64 channels; 30 channels at maximum current S2 profile |
| WebSocket frame / serialized raw record | 4 MiB / 24 MiB |
| Raw session | 512 MiB and 50,000 records |
| Normalized output | 512 MiB |
| Metadata / manifests and receipts / fixed overhead | 16 MiB / 32 MiB / 32 MiB |
| Structural per-opportunity envelope | 1,191,182,336 bytes / 1,136 MiB |

These are enforced storage/protocol ceilings, not a measured full-depth workload, memory estimate, CPU limit, available disk measurement, throughput result, or `H_storage`. The ungrouped source has no documented finite depth bound. Full-depth state and transaction staging can require much more memory than raw bytes alone; per-book and aggregate state/action/replay limits must therefore be explicit and checked before allocation. The implementation must fail and preserve evidence at a limit, never silently cap the book. No benchmark measurement is available or invented here. Heavy concurrency remains at most one.

Cutoff risk is independent of freshness: a received state can be locally fresh and causal while final source delivery completeness remains unknown. The local 100 ms freshness check cannot establish a server watermark. Strategy-eligible data must fail closed while this boundary remains unresolved under the proposed contract.

## Mandatory gates before real capture or strategy testing

### Before any real capture

The offline prototype approval would not authorize capture. Preserve all existing D gates and require a separate explicit capture authorization after a reviewable launch package exists.

- **D-01:** Reverify the one-session phase/cutoff behavior against the new profile. Existing pass is only to deterministic grouped fixtures.
- **D-02:** Version and verify the exact ungrouped option and matched-future channel plan. Existing pass covers grouped channel strings only.
- **D-03:** Preserve index/trade compatibility and source identity binding.
- **D-04:** Keep grouped semantics BLOCKED. Separately approve an ungrouped source-admission contract. Resolve options/future scopes, predecessor, timestamp, recovery, and cutoff completeness without contacting Support.
- **D-05:** Freeze finite pre-arm and whole-attempt deadlines.
- **D-06:** Keep all existing caps; prove cap enforcement for ungrouped raw-to-state paths. Full-depth resource feasibility remains unproven.
- **D-07:** Select the output volume and pass the required 1,191,182,336-byte free-space preflight immediately before a future one-opportunity run. This does not establish `H_storage`.
- **D-08:** Verify immutable raw sealing, full-depth replay, terminal status, and evidence completeness for the new reducer.
- **D-09:** Wire cancellation to fail and terminalize the attempt.
- **D-10:** Provide a bounded owner-operated entrypoint only after the other capture controls are reviewable.
- **D-11:** Bind diagnostic disposition and scheduled-attempt denominator; a diagnostic is nonstatistical.
- **D-12:** Obtain separate explicit owner authorization for the specific future run.

Current matrix disposition remains D-01/02/03/06/08 PASS only to the documented fixture boundary; D-04/05/07/09/10/11/12 BLOCKED. D-02 must be revisited for ungrouped strings. The package is not launch-ready.

### Before any formal strategy test or backtest

Formal gates F-01 through F-09 remain BLOCKED and are independent of reducer approval:

- **F-01–F-03:** establish strictly prior source-bound P* decision/outcome pairs; freeze a complete hash-bound training snapshot; derive the numeric prefix grid and `J`.
- **F-04–F-05:** support finite, positive, component-specific cost bounds `B_c`; derive `K_cost` and `K = 3J + K_cost` under the frozen method.
- **F-06–F-07:** establish numeric `H` and `H_storage` from supported storage/resource/calendar/owner inputs; freeze a finite `LOOK_VECTOR` and `L`.
- **F-08:** establish official authority for the observed multi-page `btc_usdc` delivery series. Existing evidence has 1,672 records versus a 1,000-row per-response limit; cross-page atomicity remains unproven and fails closed.
- **F-09:** preregister a fixed prospective opportunity schedule, stop, trial, and chronological split after its required inputs are frozen.

Also required: eligible S2 book and outcome observations; resolve the candidate rule after pre-candidate nuisance development; preregister the candidate and cost model before validation. Development may estimate only the frozen nuisance family, not select a profitable candidate. Synthetic reducer tests are not strategy trials or statistical observations. The trial ledger remains empty, locked OOS remains untouched, P* adequacy is not assessed, and validated alpha/executable EV remain NO.

## Blockers when the package was prepared (2026-10-08)

1. The owner had not yet selected a decision option.
2. No ungrouped reducer, isolated profile, full-depth replay, or recovery epoch existed in the repository.
3. Grouped D-04 remains blocked and cannot be passed by substitution.
4. Ungrouped BTC_USDC linear-future amount units conflict across official pages; no conversion is authorized.
5. No finite terminal delivery watermark is documented; final cutoff completeness remains unknown.
6. No venue full-depth maximum, local state/replay memory bound, or full-depth resource feasibility evidence exists.
7. Capture gates D-05, D-07, D-09, D-10, D-11, and D-12 remain blocked in addition to new ungrouped-source admission.
8. Formal research gates F-01 through F-09, candidate freeze, and trial preregistration remain incomplete.
9. `PROJECT_STATUS.md` and the feasibility handoff baseline were last set before the feasibility-report commit; this package updates the task handoff while preserving the actual baseline and unchanged gate state.

## Owner decision

The owner selected the first option on 2026-10-10:

- [x] **APPROVE OFFLINE-ONLY OPTIONS PROTOTYPE** — authorize the bounded synthetic-input reducer implementation described above only.
- [ ] **REQUEST CONTRACT CHANGES** — provide the changes to the proposed reducer/source contract before implementation.
- [ ] **REJECT MIGRATION** — do not implement the ungrouped prototype or migrate the S2 source.

This approval authorizes only the offline options prototype. It does not authorize source adoption, real data, capture, strategy research, or live use.

## Authorized implementation prompt (executed under the 2026-10-10 approval)

> **Task:** OV1_S2_UNGROUPED_OPTIONS_OFFLINE_REDUCER_001
> **Authorization prerequisite:** begin only after the owner explicitly selects “APPROVE OFFLINE-ONLY OPTIONS PROTOTYPE” in the decision request for OV1_S2_UNGROUPED_OWNER_MIGRATION_DECISION_001.
> **Objective:** implement an isolated, versioned, offline-only BTC linear USDC options profile and deterministic full-depth snapshot/delta reducer for synthetic fixtures.
> **Scope:** new isolated module(s) and synthetic tests only. Parse exact fixture bytes; seed from one full snapshot per epoch; apply ordered action tuples atomically; require exact `prev_change_id` equality; preserve all levels up to an explicit finite fail-closed cap; validate causal timestamp fields and immutable cutoff eligibility; make replay deterministic; preserve reset/failure epochs and raw fixture hashes. Exercise malformed snapshots, malformed actions, duplicate/absent levels, predecessor mismatch, duplicate/regressed IDs under the local guard, cap overflow, missing/noncausal timestamps, cutoff/freshness failures, reset, and replay identity.
> **Out of scope:** matched futures or unit conversion, index/trades, network/API/WebSocket, capture, production allowlist, current grouped path, S2 pre-arm/stress integration, outcome ingestion, actual S2 observations, strategy trials/backtests, OOS access, Support contact, orders, or any authority change.
> **Resource rules:** heavy concurrency at most one; finite byte, row, level, numeric-token, aggregate-state, and work caps before allocation; preserve all existing hard caps; fail on overflow without truncation; no long jobs and no benchmark claims.
> **Required artifacts:** isolated reducer/profile, bounded synthetic tests, evidence receipt, and a handoff that keeps full S2 source adoption blocked.
> **Verification:** run only the new focused deterministic test suite plus applicable bounded schema/preflight/manifest checks. Confirm the existing production allowlist, grouped profile, readiness gates, trial ledger, and live authority are unchanged.
> **Success:** reproducible option-book reconstruction from the same fixture chain; atomic failure behavior; no unbounded allocation or silent truncation; exact hashes/IDs/epoch/timestamps in replay identity; no network or research authority; future and finite-cutoff unknowns remain explicit. Stop before any capture or source-admission change.

## Historical status when package was prepared (2026-10-08)

This is a decision package, not implementation or source adoption. Owner decision is pending. No code, channel allowlist, profile, research contract, readiness gate, trial, OOS state, or live authority changed. The recommended next action is for the owner to select one of the three choices above.

## Owner approval and offline prototype outcome (2026-10-10)

The owner explicitly selected **APPROVE OFFLINE-ONLY OPTIONS PROTOTYPE**. This authorization covers the synthetic-fixture prototype described in `OV1_S2_UNGROUPED_OPTIONS_OFFLINE_REDUCER_001` only. It does not authorize market-data capture, formal research admission, paper trading, strategy trials/backtests, locked-OOS access, source switching, or live trading.

The isolated implementation is `src/ov1/market/ungrouped_options_book.py`; its focused synthetic contract tests are `tests/test_ungrouped_options_book.py`. It handles one configured BTC linear USDC option instrument per epoch. It does not include the matching future, index, trades, transport, capture, production allowlist, current S2 pre-arm/stress integration, or outcome ingestion. Options amount values are retained as exact decimal values under the options-specific underlying-coin documentation inference. No future-unit conversion is implemented.

The reducer enforces the exact `prev_change_id` predecessor, a local duplicate/regressed-ID guard, atomic ordered actions, explicit reset/failure epochs, deterministic replay identity, retained raw fixture bytes and hashes within configured caps, distinct source/receive/ingest/durable-write/availability times, and a one-time cutoff assessment with 100 ms local freshness. A successful local cutoff check still returns `TERMINAL_COMPLETENESS=UNKNOWN` and `strategy_eligible=false`. Missing source timestamps fail closed even though the official field is optional; this is a local acceptance rule, not a venue guarantee.

Local prototype ceilings are 4 MiB per message, 64 MiB retained raw bytes, 10,000 replay messages, 128 epochs, 10,000 actions/message, 4,096 levels/side, 8,192 aggregate live levels, 16,384 staged levels, 128 numeric-token characters, 64 numeric digits, and absolute decimal exponent 100. Existing frame/session/record caps are not increased. These ceilings are not venue depth guarantees, memory measurements, or performance results. An over-cap raw fixture is rejected; the reducer records the applicable rejection metadata and does not retain bytes beyond its configured limits.

All 24 focused reducer tests and 238 tests across the focused reducer plus existing market-data/S2 regression suites passed. Strict mypy, Ruff, repository preflight, receipt-schema validation, manifest verification, and the empty-ledger check are recorded in `evidence/OV1-001/OV1_S2_UNGROUPED_OPTIONS_OFFLINE_REDUCER_EVIDENCE_RECEIPT.json`. These checks establish local reducer behavior only. They do not establish venue delivery, full-depth resource feasibility, a finite-cutoff watermark, or complete S2 readiness.

The separate authority verdicts remain: **options** are sufficiently documented to scope this offline reducer, with live delivery and cutoff completeness unproven; **matched BTC_USDC expiry futures** remain required by complete S2 and their ungrouped amount units remain contradictory/unresolved. Excluding futures is not established as compatible with the complete S2 research contract.

Grouped D-04 remains BLOCKED. The ungrouped source-admission contract has not been adopted. Finite-cutoff terminal completeness and full-depth resource feasibility remain unknown. D-05/D-07/D-09–D-12 and formal F-01–F-09 remain BLOCKED; data accrual has not started; the trial ledger remains empty; locked OOS remains untouched; all validation, launch, and live gates remain unchanged.

**Exact next bounded task:** `OV1_S2_UNGROUPED_SOURCE_ADMISSION_CONTRACT_001` — prepare an offline-only source-admission/cutoff/resource contract review that separately adjudicates the options and matched-future scopes, retains the futures unit conflict unless primary evidence resolves it, and defines what evidence would be required before a separately authorized real capture. Do not contact Support, connect, capture, access locked OOS, run strategy trials, or switch the source.
