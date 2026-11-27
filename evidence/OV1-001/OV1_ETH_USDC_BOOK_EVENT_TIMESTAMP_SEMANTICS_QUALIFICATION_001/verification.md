# OV1 ETH_USDC book timestamp semantics qualification

**Mission:** `OV1_ETH_USDC_BOOK_EVENT_TIMESTAMP_SEMANTICS_QUALIFICATION_001`  
**Decision:** `RESEARCH_RECONSTRUCTION_FEASIBLE`  
**Scope:** Offline replay of Pilot003 session `20261110T173851Z-6df64a5bb0`; zero HTTP requests and zero WebSocket sessions.

## Source semantics

The existing official-source review says a book notification timestamp is the last-change time in Unix milliseconds, is not marked required, and is not specified as a publication/receive/availability time. The reviewed notification guidance describes server order within a channel and `prev_change_id == prior change_id` as the continuity check; it does not promise numeric adjacency, timestamp monotonicity, or a terminal delivery watermark. This supports applying an intact per-instrument delta chain in received order as a **research reconstruction**, while keeping regressed timestamps and their descendants temporally unqualified.

Source status is **REPORTED**, not a fresh verification: the local review is dated 2026-10-08 and preserves source URLs/claims, but not source-page bytes or page hashes. No refetch was performed under this mission's zero-network boundary. See `docs/research/OV1_S2_UNGROUPED_BOOK_SOURCE_ADOPTION_FEASIBILITY.md`, lines 28–36 and 91–93.

Official references recorded by that review: [Deribit order-book channel](https://docs.deribit.com/subscriptions/orderbook/bookinstrument_nameinterval), [Deribit notifications guidance](https://docs.deribit.com/articles/notifications), and [Deribit options data collection](https://docs.deribit.com/articles/options-data-collection-best-practices).

## Strict baseline

The original strict reducer was replayed unchanged. It rejects the first regressing Put timestamp in each connection and the three rejection hashes exactly match the original recorder's three invalidation hashes. The original acceptance verdict remains **zero qualified 60-minute windows**.

| Connection / epoch | Strict pair span | Complete strict 60-minute windows |
|---|---:|---:|
| `eth-ws-000` / `continuity-001` | 453.547 s | 0 |
| `eth-ws-001` / `continuity-002` | 925.750 s | 0 |
| `eth-ws-002` / `continuity-003` | 181.281 s | 0 |
| **Total** | **1,560.578 s** | **0** |

Strict replay accepted 19,783 selected book frames and rejected the three original regression frames. Each strict epoch ends at its last accepted event; the rejected event's receive time does not extend valid coverage. After the third invalidation, the original recorder kept 12,360 Put updates raw-only; the strict result is not relabeled.

## Timestamp incidents

All three original incident payload hashes verify against the raw payloads and session manifest. Each current `change_id` is greater than its `prev_change_id`, and each `prev_change_id` equals the preceding accepted change ID for that Put stream. Local receive times increase. The existing reducer accepts every action in the diagnostic reconstruction; it retains the original regressing timestamp and labels the resulting state `TEMPORALLY_UNQUALIFIED`.

| Connection | Prior → current venue timestamp | Regression | Prior → current change ID | Raw payload SHA-256 |
|---|---|---:|---|---|
| `eth-ws-000` | 1794332788639 → 1794332788565 ms | −74 ms | 221300553623 → 221300559529 | `35ff62c9aa79969f5c9a34e57cdd1ce3b65e3246285966a61b3731406789c55b` |
| `eth-ws-001` | 1794333716334 → 1794333716207 ms | −127 ms | 221308125588 → 221308130340 | `f73d9ba05b1ac30b30df88f9bb15c0576c02b68cef9e9060100dc8833cd5c97f` |
| `eth-ws-002` | 1794333900747 → 1794333900717 ms | −30 ms | 221309812319 → 221309816302 | `aa31d2302a6c8845583945b03c1af2e55e5a0a14642ad5147f68f80052428315` |

The original three regressions were not the only decreases in the stored raw Put stream: replay found six later regressions in `continuity-003`, after the recorder had switched that Put leg to raw-only. All nine have increasing change IDs, matching predecessor links, and increasing local receive order. The diagnostic reducer accepted them in raw record order and kept temporal qualification sticky after the first regression.

## Research-only diagnostic coverage

The diagnostic override changes only the timestamp-monotonicity check in an isolated offline subclass of the existing reducer. It does not modify payloads, timestamps, ordering, level actions, the production reducer, or admission policy. All 32,146 selected book frames were accepted; there were zero payload-hash failures, predecessor-link mismatches, nonincreasing IDs, local receive-order regressions, or malformed level actions.

| Connection / epoch | Sequence-reconstructed pair span | Complete local capture-monotonic 60-minute spans |
|---|---:|---:|
| `eth-ws-000` / `continuity-001` | 453.984 s | 0 |
| `eth-ws-001` / `continuity-002` | 926.391 s | 0 |
| `eth-ws-002` / `continuity-003` | 12,976.406 s | 3 |
| **Total, without bridging epochs** | **14,356.781 s** | **3** |

The spans use the archived `market_data_admission_elapsed_seconds` receive-loop clock and are sequence-reconstructed **diagnostics only**. They are not strict admissions, independent S1 outcome windows, causal forecast/outcome pairs, fresh executable quotes, or Alpha evidence. The third epoch remains `TEMPORALLY_UNQUALIFIED` after its first regression; the 2000 ms guard and hard-bound actionability remain unchanged and parked.

Two reconnect lifecycle records are classified `GAP_UNKNOWN`; the diagnostic never bridges them. The observed last-pair-book receive to next-pair-book receive intervals are 1.286562 s (17:46:29.747927Z to 17:46:31.034489Z) and 1.821669 s (18:01:57.471057Z to 18:01:59.292726Z). Those are receive-time separations, **not** measured outage durations; actual outage durations remain unknown. Each next epoch starts from its own fresh Call/Put snapshots.

## Book and feature availability

At every paired state checkpoint counted in the diagnostic, both books were two-sided and displayed aggregate depth on each side was at least the 0.1 ETH minimum. This is book-state evidence only; it does not establish executable fills or simultaneous availability. Strict replay had 5,504 paired checkpoints before strict invalidation; diagnostic replay had 32,141 paired checkpoints.

Quote-only data included 15,576 Call and 10,025 Put ticker updates; each update had non-null best bid and ask, IV fields, and the four checked Greeks (delta, gamma, vega, theta). The capture also contained 13,043 ETH_USDC index observations. These channels were not promoted into a causal, freshness-qualified S1 window.

## Tests, integrity, and safety

- Session SHA-256 manifest: **99/99 entries verified**; manifest file SHA-256 `766ecd6685fc559de1a46e504327caa89ff31d607a18d110e8ceeba68066f77b`.
- Capture manifest SHA-256: `965aa34fc18a14e155c09a9291d859ffab18f46ea3c3f5198c8bfe7970178feb`.
- Raw verifier: PASS; 194,226 records and 97,009 market messages.
- Both archived paper-journal and runtime-safety SQLite snapshots: `PRAGMA integrity_check = ok`. The paper journal contains only one `SESSION_OPENED` event; runtime events are pair-selected, recorder-started, recorder-stopped.
- Synthetic controls: strict regression rejection; diagnostic linked-regression acceptance with original timestamp retained; sticky temporal-unqualified classification; sequence-gap, duplicate change ID, malformed action, and missing-snapshot rejection; rejected controls do not mutate book state.
- Python source compilation via `compile(source, path, 'exec')`: PASS.
- `$env:PYTHONPATH = (Join-Path (Get-Location).Path 'src'); python -m pytest 'tests/test_eth_usdc_options_book_stream_008.py' -q`: **23 passed**.

Archived Pilot003 accounting reports starting/final cash 100 USDC, reserves/position/cost basis/fees/realized P&L/aggregate risk zero, decision quantity zero, zero strategy evaluations, paper orders, exchange orders, and fills. The archived safety state remains `NO_TRADE` / `PARKED`. This mission changed no account state, performed no market acquisition, and admitted no S1/Alpha observations.

## Verdict and limits

**VERIFIED:** archived raw and manifest integrity, exact strict rejection set, sequence continuity, diagnostic reconstruction behavior, focused regression controls, SQLite snapshot integrity, and flat paper-journal evidence.  
**REPORTED:** official timestamp/sequence semantics, based on the existing local review rather than freshly captured page bytes.  
**UNKNOWN:** current official page wording, absolute event age/clock bound, actual reconnect outage durations, and whether any diagnostic span satisfies future S1 admission requirements.

The bounded qualification is **CLOSED / `RESEARCH_RECONSTRUCTION_FEASIBLE`**. Pilot003's strict verdict remains **zero qualified windows**; the overall paper MVP remains **NOT CLOSED**, hard-bound actionability remains **PARKED**, and Alpha remains **NOT VALIDATED**.

**Exactly one next product experiment:** an offline persistence-boundary test for `TEMPORALLY_UNQUALIFIED` book observations, proving their quality labels survive existing storage/replay and cannot enter strategy/order evaluation.
