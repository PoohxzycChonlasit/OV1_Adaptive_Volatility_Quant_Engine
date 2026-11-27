# OV1 ETH_USDC temporal-quality persistence boundary — 2026-11-11

## Verdict

**QUALITY_BOUNDARY_VERIFIED — CLOSED** for the bounded offline persistence, restart, replay, and strategy/order isolation contract. This does not close the overall paper MVP or establish strict research admission.

## Finding

The prior data path kept timestamp-regression quality in the stream reducer, but did not carry it consistently through the stream book model, normalization, runtime snapshot, and replay. A missing label could therefore be defaulted away at a boundary. Strategy and pending-order entry paths also needed a common fail-closed check. The new boundary persists quality and source identity with each accepted observation and rejects absent, unknown, inconsistent, or unqualified status before strategy/order evaluation.

## Changes

- Stream book serialization now preserves temporal quality, reason, source payload hash, and original regression trigger; legacy state without quality restores as `UNKNOWN`. Unknown quality enums and inconsistent hash/reason metadata fail closed.
- The round-trippable `BookTemporalQualityReceipt` sidecar helper binds session, connection, epoch, instrument, record sequence/change IDs, source payload/record/manifest hashes, and canonical book-state hash. Runtime persistence uses the same quality and source identity inline in the hash-chained event and snapshot records.
- Timestamp regression remains sticky within an observation epoch. Reconnect recovery requires a new connection, new epoch, explicit `GAP_UNKNOWN`, and a fresh priming snapshot. A snapshot cannot claim event ordering; a new epoch does not itself restore actionability.
- The runtime snapshot and journal event persist session, instrument, connection, epoch, record sequence, change IDs, raw-frame hash, quality, reason, and trigger hash. Research observation records remain `OBSERVED_UNQUALIFIED` / `ACTIONABILITY_BLOCKED`; they create no strategy decision or order. Duplicate replay is a no-op.
- Normalization, snapshot evaluation, direct callback evaluation, and pending paper-order evaluation reject missing, unknown, or temporally unqualified quality before evaluation. The strict reducer and 2000 ms freshness guard are unchanged.

A focused review found and repaired one edge case: a first snapshot could claim `EVENT_ORDERED` despite having no preceding event in its epoch. It now accepts only `SINGLE_POINT_OBSERVATION` or explicit `UNKNOWN` at that boundary.

## Archived Pilot003 check

The Pilot003 manifest verifies **99/99 entries** and the capture archive is unchanged. Three sequence-linked Put timestamp regressions were independently rechecked from the named archived records. Their venue timestamp deltas are −74 ms, −127 ms, and −30 ms while local receive order increases by 435.479 ms, 665.391 ms, and 695.754 ms. All source payload hashes match their stored values, predecessor IDs match, and the relevant raw-record line hashes are recorded in `incident-verification.json`. Book-action validity remains **REPORTED** from the prior timestamp-semantics qualification. The archived observations were not imported into the paper ledger; persistence and crash/replay behavior were exercised with isolated local fixtures.

The prior strict result remains **zero strict-valid 60-minute windows**. Its three research diagnostic spans remain diagnostic only. No Pilot003 artifact was rewritten or reclassified.

## Verification

- Focused suite: **88 passed, 1 skipped** of 89 collected. The skip is the historical Mission 010 entrypoint fixture; its authorization is expired and was not renewed.
- `py_compile`: pass across 10 scoped source/tool/test files.
- Focused Ruff correctness checks (`E4,E7,E9,F`, with the tool's bootstrap `E402` ignored): pass; no `E501` diagnostics remain in the inspected temporal-quality code ranges. Full Ruff over the selected dirty modules is not clean (437 diagnostics), so no blanket lint cleanup was attempted.
- Runtime/execution/supervisor mypy with imported modules silenced: pass (3 files). The five-file scoped mypy run reports 28 diagnostics in market parsing/diagnostic helper sections outside the new temporal-quality boundary; those remain unresolved.
- Accounting assertions: cash 100 USDC, no positions/orders/fills/fees/reserves, realized P&L 0, aggregate risk 0/5 USDC. No strategy evaluations were performed for unqualified observations.
- Network: 0 HTTP requests and 0 WebSocket sessions. No protected cohort data was accessed.

## Status

`VERIFIED` for the temporal-quality persistence and isolation invariants; `TESTED` by the focused offline suite; `UNKNOWN` for absolute clock qualification, strict Pilot003 admission, and S1 outcomes. Hard-bound actionability remains **PARKED**, S1 remains **0/100**, decision quantity remains **ZERO**, `PAPER_ENGINE_READY` is **NOT ESTABLISHED**, Alpha is **NOT VALIDATED**, and the overall MVP remains **NOT CLOSED**.

Evidence hashes are listed in `sha256-manifest.json`; that manifest excludes itself to avoid a circular hash.

**Exactly one next product experiment:** `OV1_ETH_USDC_OFFLINE_RESEARCH_WINDOW_ADMISSION_FROM_PILOT003_001` — test one existing Pilot003 temporal-diagnostic span through the persisted quality-aware research consumer, preserving its unqualified label and excluding it from S1 counts.
