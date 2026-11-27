# OV1_ETH_USDC_PRECOMMITTED_FORWARD_PAIR_FEASIBILITY_001

## Verdict

**PRECOMMIT_SELECTOR_FEASIBLE_OFFLINE — CLOSED** for the separate synthetic v2 selection protocol. This establishes that deterministic forward-based selection can lock one pair before streaming and that the selected pair plus required references fit the existing six-channel plan. It does **not** establish production capture readiness, source-field semantics, raw-data preservation, strict research admission, trading actionability, S1 admission, or Alpha.

## Frozen inputs and boundaries

- Frozen observation contract v1 remains unchanged: SHA-256 `4dc94bfa61963423cc6c3dc2ba83d82999fa811903d14bfd56c6543e8875e75a`.
- The v2 rule is a separate prospective research-readiness protocol; it does not amend S1 or admit an S1 window.
- This mission made zero HTTP requests and opened zero WebSocket sessions. All values below are deterministic synthetic fixtures.
- No M033/OOS or Mission013 material was accessed.
- No strategy, risk, paper-ledger, order, or fill code was called. Decision quantity remains ZERO; normal strategy mode remains NO_TRADE.

## Proposed v2 selection and timing semantics

1. Fix one UTC whole-hour T0 and bind it to the capture process monotonic schedule. `T_SELECT = T0 - 75 minutes`; the pair cannot be chosen at any later as-of time.
2. Require complete ETH_USDC option and dated-future metadata catalogs, each with a provenance hash and local monotonic availability no later than T_SELECT.
3. Choose the earliest non-Friday expiry with a complete active same-strike Call/Put pair, matching multiplier, quantities, currencies and tick schedule, and expiry at least 61 minutes after T0. Require an exact active dated future with that same expiry. Missing exact future metadata or its T_SELECT observation aborts; there is no later-expiry fallback.
4. Use the exact future ticker BBO midpoint as the predeclared selection reference: `F_ref = (best_bid + best_ask) / 2`. It is a quoted selection reference, not a fill or execution price. Select `K` minimizing `abs(ln(K / F_ref))`; exact ties select the lower strike and then lexical instrument identity.
5. Freeze Call, Put, expiry, strike, future identity, rule version and source hashes at T_SELECT. A future input received after T_SELECT or bearing an event timestamp after T_SELECT is rejected.
6. Subscribe immediately to the frozen pair. Require the subscription, both initial snapshots and start of index pre-roll before T0−61 minutes. That leaves 14 minutes from T_SELECT to the priming deadline. If any deadline or sequence/epoch gate fails, preserve the abstention; do not replace the pair.
7. At T0, use the same pair and same exact-expiry future ticker BBO-midpoint basis to report actual moneyness and drift. No pair reselection or cutoff sliding is permitted.
8. At exactly T0+60 minutes, inspect the latest causal same-pair book state from the same connection epoch. No later quote or horizon extension is accepted.

The local monotonic schedule establishes process-local availability order. It does not qualify absolute UTC error. The existing 100 ms event-skew and 2,000 ms local receive-skew checks remain in the fixture evaluator. The 2,000 ms event-age guard is reported **UNVERIFIED** because the applicable hard clock-error/drift bound remains unknown; it is not relaxed or replaced by a probabilistic estimate.

## Six-channel plan

The existing `build_eth_usdc_recorder_channels` produced exactly six unique channels for the locked pair:

1. `deribit_price_index.eth_usdc`
2. `book.{CALL}.100ms`
3. `book.{PUT}.100ms`
4. `ticker.{CALL}.100ms`
5. `ticker.{PUT}.100ms`
6. `ticker.{EXACT_MATCHING_EXPIRY_FUTURE}.100ms`

No candidate option books are streamed before selection. A single exact-future public ticker read is the proposed T_SELECT reference input, not a WebSocket channel. The existing five recorder setup requests plus that proposed read would total six of the existing eight-request ceiling. This is a design count, not actual network activity.

## Synthetic causal replay

The deterministic fixture used T0 `2026-11-12T12:00:00Z`, T_SELECT `10:45:00Z`, priming deadline `10:59:00Z`, and fixed endpoint `13:00:00Z`.

- At selection, the exact future BBO was 2799/2801, midpoint 2800. The deliberately disagreeing synthetic index was 2400. The legacy index selector chose 2400; the new precommit selector chose and froze `ETH_USDC-05JAN27-2800-C` / `ETH_USDC-05JAN27-2800-P` using the forward reference.
- Synthetic Call/Put snapshots and the 61-point causal index pre-roll were available by their frozen deadlines. The same connection epoch and contiguous book chains were retained through the T0 diagnostic.
- At T0, the same future BBO was 2999/3001, midpoint 3000. The selected pair stayed unchanged. The component reported log-moneyness moving from `0` to `-0.06899287148695145147341970528`; it did not apply an outcome-driven replacement rule.
- The complete synthetic input set returned `UNQUALIFIED_DIAGNOSTIC_ONLY`, with `CLOCK_DRIFT_BOUND_UNKNOWN` and `EVENT_AGE_UNVERIFIED`. Strict admission, trading actionability, strategy evaluations, orders and fills remained false/zero.
- The fixed T0+60 endpoint validator used the T0-established pair and connection epoch. Late cutoff states, sequence gaps, reconnect gaps, unknown quality, >100 ms event skew, >2,000 ms local receive skew, missing/late snapshots, missing pre-roll, future timestamps and a moved selection cutoff fail closed.

This fixture replay is software evidence only. It does not demonstrate a real quote, API response, four-hour resource profile, executable cost, or strategy outcome.

## Verification

Focused command:

```text
uv run pytest tests/test_eth_usdc_precommitted_forward_pair_feasibility_001.py tests/test_eth_usdc_forward_pair_selection_feasibility_001.py tests/test_eth_usdc_options_book_stream_008.py tests/test_eth_usdc_prospective_recorder_pilot.py -q
```

Result: **91 passed** across the new precommit fixtures and directly related selector, stream-reducer, and recorder regressions.

Additional checks:

- `uv run ruff check src/ov1/market/deribit/eth_usdc_precommit.py tests/test_eth_usdc_precommitted_forward_pair_feasibility_001.py` — passed.
- `uv run mypy src/ov1/market/deribit/eth_usdc_precommit.py` — passed.
- `uv run python -m py_compile src/ov1/market/deribit/eth_usdc_precommit.py tests/test_eth_usdc_precommitted_forward_pair_feasibility_001.py` — passed.
- Network request/session counts: 0 / 0.
- Contract v1 hash: unchanged.

## Implementation and exact limitations

Added `src/ov1/market/deribit/eth_usdc_precommit.py` and its focused tests. The module is a pure, fixture-driven selector/readiness evaluator and reuses the current active-instrument parser, exact-expiry future metadata selector, and six-channel builder. It does not change `public_capture.py` or any live/production capture behavior.

The selection result retains both catalog hashes and their monotonic availability times, plus the future instrument, BBO, event timestamp, receive time, quality and source hash. T0 diagnostics carry the Call/Put, 61 index-point and future source hashes; the fixed endpoint carries its two book hashes. These fields preserve fixture/source identity through the typed result, but this component does not archive raw payloads or independently verify their bytes.

Two production dependencies remain before any capture:

1. The current bounded recorder path is still index-selected and does not include an exact `public/ticker` request in its own bounded request/provenance path. The separate public HTTP allowlist is not by itself a bounded same-session integration. A narrowly scoped adapter integration must preserve the request receipt, raw response hash, availability time, and abort behavior.
2. This offline mission did not verify Deribit future-ticker BBO field semantics, timestamp semantics, or the exact source-to-`FutureTickerEvidence` mapping. The proposed `public/ticker` BBO midpoint mapping is therefore a protocol contract to verify, not an authoritative source claim.

In addition, the already-known hard clock-bound and S1 rights/cohort independence gates remain parked or unproven. This mission neither repeats nor resolves those audits. The four quality levels remain separate: raw preservation A was not proven by this component; B is synthetic diagnostic behavior only; C and D remain false.

## Status

- **IMPLEMENTED:** offline v2 precommit selector and fixed-cutoff validators.
- **TESTED:** 91 focused regressions; Ruff, mypy and compilation passed.
- **VERIFIED:** deterministic fixture selection, six-channel count, causal cutoffs, pair freeze, moneyness drift reporting and fail-closed cases.
- **UNKNOWN:** live `public/ticker` source mapping and recorder integration; actual data acquisition behavior; absolute clock bound; strict admission; future operational resource use.
- **CLOSED:** this bounded offline feasibility experiment.
- **NOT CLOSED:** overall paper MVP, S1, Alpha and PAPER_ENGINE_READY.

**Exactly one next product experiment:** `OV1_ETH_USDC_PRECOMMIT_SELECTOR_BOUNDED_RECORDER_INTEGRATION_001` — offline fake-transport integration of one exact future ticker request, its bounded provenance receipt, T_SELECT freeze, and six-channel subscription plan through the existing recorder boundary. Do not capture market data until that integration and a separate applicable capture authorization are established.
