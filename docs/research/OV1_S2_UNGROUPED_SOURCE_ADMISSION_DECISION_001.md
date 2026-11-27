# S2 Ungrouped Source Admission Decision

**Task ID:** `OV1_S2_UNGROUPED_SOURCE_ADMISSION_CONTRACT_001`
**Reviewed:** 2026-10-10
**Baseline:** `task/ov1-001-historical-live-readonly-feasibility` at `8035f9a53b98632bda0a9a1b078605b36e8c5be5`, clean worktree
**Verdict:** `BLOCKED` for complete S2 source admission and the first eligible formal backtest

## Decision

Existing authoritative repository evidence does not establish a source path that satisfies the complete S2 research contract. Do not begin source-admission integration, capture, or a backtest. The offline options reducer is complete as a fixture-only engineering artifact; this audit checked its receipt and implementation hashes without rebuilding it.

No source or research contract was relaxed, no readiness gate changed, and no source was switched. The complete S2 profile still requires an exact metadata-matched BTC_USDC expiry future. Excluding futures is not an established complete-S2 interpretation. The outcome-set atomicity blocker is a separate dependency and remains independently sufficient to block a formal backtest.

## Minimum authority matrix

| Requirement | Classification | Evidence-supported decision |
|---|---|---|
| BTC linear USDC option amount unit | `VERIFIED` in retained official product/options guidance | Option amount is underlying BTC; option product multiplier is not a futures multiplier. |
| Ungrouped option snapshot and action-delta mechanics | `INFERENCE` for the exact BTC linear USDC ungrouped stream | The retained official options guide says the option-book mechanics apply, and the generic ungrouped page describes a full initial snapshot followed by action deltas. The reviewed page bodies were not retained, so the earlier receipt records the review but cannot provide independently re-hashed source bytes. Sufficient for the completed offline prototype; not live-source admission. |
| `prev_change_id` continuity rule | `VERIFIED` as the documented check in the retained source review | Compare each later `prev_change_id` exactly with the preceding accepted `change_id`; do not infer `+1`. A later snapshot starts a new recovery epoch and does not restore missing history. |
| Venue event timestamp versus local availability | `VERIFIED` as documented in the retained source review and local causal-time contract | Venue timestamp is last-change event time and is optional; it does not establish receive, durable-write, or strategy-availability time. Preserve and validate the local causal timestamps separately. |
| Exact metadata-matched expiry future required by current S2 | `VERIFIED` by the current profile and research contract | The exact future’s two-sided cutoff midpoint chooses the ATM-forward strike. Options-only is not established as complete S2. |
| Future amount units on the ungrouped channel | `CONTRADICTED` at the generic-versus-product-document level; instrument/channel-specific result `UNKNOWN` | Generic ungrouped wording says futures amounts are USD; linear-futures product terms and grouped-book guidance describe linear-future amounts in underlying coin. No retained source resolves this conflict for the BTC_USDC expiry future on the ungrouped channel. No conversion is supported. |
| Future amount use by current S2 economics | `VERIFIED` from the current consumer path | The future midpoint is used for strike selection; future displayed amounts do not enter the option-leg book walk or stress economics. Current profile validation and normalization still require BTC-labelled future amounts, so this observation does not make current code compatible with unknown units. |
| Complete state at a finite cutoff | `UNKNOWN` | No retained source specifies a terminal delivery watermark or heartbeat that proves no final change remains undelivered. Local waiting, an empty queue, freshness, or a successful seal cannot establish such a venue guarantee. |
| Maximum full-depth payload and resource feasibility | `UNKNOWN` | No source maximum depth or worst-case message size is retained. Existing caps and the reducer’s smaller local limits are rejection ceilings, not measured full-depth feasibility or benchmarks. |
| Current REST order-book snapshots as an equivalent source | `UNKNOWN` / not admitted | Retained evidence describes `public/get_order_book` as a point snapshot, not a historical order-book archive. The old sample is depth one for one option and misses the S2 instrument, timing, and stress-stream requirements. No equivalent S2 source contract is established. |
| Delivery-price outcome page-set authority | Single response conditionally `VERIFIED`; multi-page atomicity `UNKNOWN` and blocked | The retained authority receipt supports a single response only when `records_total <= 1000` and its exact-total, cardinality, raw-hash, and integrity checks pass. A historically observed series total of 1,672 requires multiple pages; no snapshot token, stable ordering, revision semantics, or cross-request atomicity is documented in the retained review. That historical count was not queried again in this task. |

## Consumer and alternative-path assessment

The current research contract and implementation consume the matched future midpoint to select the strike; they do not consume future size for option execution economics. A **possible, unadopted owner policy** is a versioned future price-only projection that preserves exact raw amount tokens as opaque, makes no BTC/USD unit claim, and uses only bid/ask prices while preserving the exact future identity, predecessor chain, cutoff, and fail-closed rules. This is an inference and would require explicit owner approval plus a separate implementation/change review. It is not current behavior, does not resolve source-level unit authority, and does not solve cutoff completeness, resource feasibility, or the outcome-source blocker.

No currently supported alternative satisfies the actual complete-S2 requirement without a contract change:

- An options-only source omits the required matched future and is not established as complete S2.
- A current REST point snapshot is not established as a causal historical book or as a replacement for the required candidate set and stress observations; polling may skip intermediate states.
- Trades, candles, and mark history do not reconstruct resting full-depth books or original local availability.
- The documented delivery-price endpoint’s page-size ceiling does not establish a stable multi-page outcome set. No retained evidence shows an exact-date filter makes the relevant series an atomic single response.

## Cutoff, resource, and outcome blockers

The reducer correctly keeps a locally valid cutoff strategy-ineligible while terminal completeness is unknown. Do not convert a timeout or freshness rule into a source guarantee. The existing structural ceilings remain unchanged: 14 option IDs, 15 derivative IDs, 64 channels, 4 MiB WebSocket frame, 24 MiB raw record, 512 MiB raw session and normalized output, 50,000 raw records, 16 MiB metadata, 32 MiB manifests/receipts and fixed overhead, and 1,191,182,336 bytes (1,136 MiB) per-opportunity envelope. These limits do not establish worst-case full-depth usage, available storage, throughput, or runtime feasibility.

The delivery-price page-set issue is independent of book admission. The current historical count of 1,672 exceeds the single-response limit. Local pagination validation cannot prove that multiple responses came from one unchanged official set; no official outcome, return pair, or P* may be minted from that multi-page set under the current authority contract. A supported later single-response source or official cross-request atomicity/revision guarantee is required.

## Blockers by resolution class

| Blocker | What can resolve it | Class |
|---|---|---|
| Missing finite-cutoff terminal completeness guarantee | Applicable published official source guarantee, or a separately owner-approved cutoff interpretation; do not infer one from local waiting | External source evidence or owner policy; unresolved |
| Full-depth size/resource feasibility | Preserve existing caps; establish bounded workload and resource evidence under a separately authorized, gated prospective run before admission | Prospective evidence plus deterministic engineering; no run authorized |
| Future unit contradiction | Applicable official evidence, or explicit owner acceptance of an opaque price-only consumer that never uses amount units | External source evidence or owner policy; no conversion |
| Ungrouped S2 code path | Profile/allowlist/normalizer/reducer integration and deterministic fixture coverage, only after the admission contract is adequate | Deterministic engineering; not a source guarantee |
| Delivery outcome set with 1,672 rows | Official cross-page snapshot/revision/ordering authority or a supported single-response source | External source evidence / alternative source; client-side structural checks are insufficient |
| Remaining capture and research gates | Close applicable D-05/D-07/D-09–D-12 and F-01–F-09 requirements, including source, resource, P*, accrual, and preregistration dependencies | Mixed engineering, owner policy, and prospective evidence; all remain blocked |

Grouped D-04 remains a separate grouped-source gate. This review neither passes nor waives it. A future ungrouped profile would need its own adoption decision and must not be presented as D-04 closure.

## Owner decision and next action

**Recommended owner choice:** keep complete S2 source admission and formal backtest `BLOCKED`. There is no honest implementation-only step that can establish the missing terminal source guarantee or multi-page outcome atomicity.

The owner may separately choose one future-unit policy:

1. **Approve a future price-only/opaque-amount contract in principle.** This authorizes only a later bounded offline design/fixture task after an explicit task request; it does not authorize capture, source admission, or backtesting. Continuity and cutoff rules remain exact and unchanged.
2. **Defer or reject that representation.** Keep the future-unit conflict as an additional blocker pending applicable official evidence.

Neither choice changes the current `BLOCKED` verdict. No first source-admission implementation task is admissible now. If the owner approves choice 1 in a separate instruction, the narrowly scoped task would be: implement and test an offline synthetic adapter for the exact metadata-matched future that emits only the two-sided price projection, preserves raw amount tokens without conversion or economics, binds exact IDs and replay lineage, and fails closed on the same continuity, causal-time, cutoff, and resource rules. That task would not qualify a source or permit capture.

## Reducer and verification boundary

The reducer was not rebuilt or retested. Its current source and test SHA-256 values match the offline reducer receipt: `src/ov1/market/ungrouped_options_book.py` = `eb44505c4405fea4347746e15e4e00240eb440b428f66d1a67b5ae1c85bc7530`; `tests/test_ungrouped_options_book.py` = `873a4ebebfdeddf49d8f9b2d79a9567e24efd4c33bfbc652726faa6363312e5f`. The existing receipt records its focused/regression runs; this audit did not rerun those tests.

This task made no Support contact, network/API/WebSocket call, capture, source switch, strategy trial/backtest, locked-OOS access, or trade. The research ledger remains empty. No readiness status is promoted.

## Retained evidence

- `evidence/OV1-001/OV1_S2_UNGROUPED_BOOK_SOURCE_FEASIBILITY_EVIDENCE_RECEIPT.json` — official-source review record; source page-body hashes are null for the ungrouped, options guidance, notifications, and linear-futures reviews.
- `evidence/OV1-001/OV1_S2_UNGROUPED_OPTIONS_OFFLINE_REDUCER_EVIDENCE_RECEIPT.json` — reducer completion, limits, tests, and unchanged gate state.
- `evidence/OV1-001/OV1-001_DELIVERY_PAGESET_ATOMICITY_AUTHORITY_EVIDENCE_RECEIPT.json` — single-page authority boundary and multi-page counterexample.
- `docs/research/OV1_S2_PRE_CAPTURE_READINESS_MATRIX.md` — current D/F gate dispositions.
- `docs/research/OV1_S2_NARROW_DEVELOPMENT_CAPTURE_PROFILE.md` and `docs/research/OV1_S2_EXECUTION_COST_EVIDENCE_CONTRACT.md` — exact S2 consumer requirements.
