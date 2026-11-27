# Forward-based pair-selection feasibility

**Mission:** `OV1_ETH_USDC_FORWARD_BASED_PAIR_SELECTION_FEASIBILITY_001`  
**Decision:** `CAUSAL_SELECTION_NOT_FEASIBLE`  
**Mission status:** `CLOSED` for the bounded offline feasibility determination  
**Network:** 0 HTTP requests; 0 WebSocket sessions  
**Frozen contract:** v1 SHA-256 `4dc94bfa61963423cc6c3dc2ba83d82999fa811903d14bfd56c6543e8875e75a`

## Conclusion

The existing recorder cannot guarantee the selected Call/Put pair is the forward-nearest eligible strike at frozen `T0` while also guaranteeing its entry books and IV/Greeks were already available at `T0`. The current selector is invoked before the WebSocket opens, uses an index-price snapshot, has no `T0` forward-event or candidate-book-state input, and subscribes only the selected pair. The full eligible strike set is not bounded to one strike.

The decisive existing limit is the ETH book reducer's subscription tuple maximum of **8 channels**. One fully observed candidate strike needs 6 channels: two option books, two option tickers, the direct ETH_USDC index, and the exact-expiry future ticker. Two candidate strikes need **10** channels. The reducer rejects that set. Therefore the current architecture can prime at most one fully observed strike; pre-fixing that one strike would no longer implement nearest-forward selection over the eligible chain. No forward selector was implemented and no production files were changed.

## Source trace and exact gaps

The frozen input at `evidence/OV1-001/OV1_ETH_USDC_PROSPECTIVE_RESEARCH_OBSERVATION_CONTRACT_001/observation-contract.json` is unchanged and hash-verified.

Relevant existing code:

- `src/ov1/market/deribit/public_capture.py:591` — `select_eth_usdc_recorder_pair` accepts option rows, an index result, local `now_utc`, and capture duration. It chooses earliest eligible expiry, then minimizes **absolute strike minus index price**, with a lower-strike/name ordering. It does not accept matching-future price, future event time, local availability, fixed `T0`, or primed candidate books. Its expiry floor is relative to selection time plus recorder duration and 65 minutes, not the contract's time-to-expiry check at fixed `T0`; the selector also does not encode the contract's non-Friday condition.
- `public_capture.py:675` — `select_eth_usdc_matching_expiry_future` selects matching-expiry **metadata only**. It does not establish a forward observation or its event/availability time.
- `public_capture.py:705` — `build_eth_usdc_recorder_channels` builds a six-channel set for one selected pair plus its future. If no exact future metadata is found, it omits the future ticker and still returns the index-selected pair channels; the contract's missing-forward gate is not enforced here.
- `public_capture.py:1571-1603` — the recorder captures `selection_time`, calls the index-based selector, confirms the two chosen instruments, looks up matching-future metadata, and only then builds and opens the stream. There is no frozen `T0` parameter or wait-to-cutoff selection.
- `public_capture.py:1750-1770` and `:2060-2070` — reconnect creates fresh reducers and requires snapshots for the two selected instruments. It does not maintain a candidate-chain book/sequence set.
- `src/ov1/market/deribit/eth_usdc_options_stream.py:983-995` — each reducer rejects subscription tuples longer than eight. Its acknowledgment path validates the exact full channel set, so the current reducer cannot be reused with only a per-instrument subset while accepting a larger shared candidate subscription.

## Causal coverage and resource calculation

The frozen contract's earliest eligible expiry can be resolved from active instrument metadata before `T0`, but the nearest-forward strike cannot be known until a matching-expiry forward observation is available at `T0`. To guarantee the selected pair has already-primed books and point-in-time IV/Greeks at `T0`, all eligible Call/Put strikes for that expiry must be subscribed before `T0`.

For `N` candidate strikes, required channels are `4N + 2`: two book and two ticker channels per strike, plus the shared direct index and matching-expiry future ticker. `N=1` uses 6 and fits. `N=2` uses 10 and fails the existing 8-channel reducer limit. Because the frozen contract does not cap eligible strikes to one, complete candidate coverage is not guaranteed. No candidate-chain market metadata was acquired, so the actual number of currently active strikes and projected multi-candidate message rate remain **UNKNOWN**; neither is needed to establish the existing structural limit.

The existing recorder has an eight-public-request budget, 4-hour duration ceiling, two reconnects, 256 MiB archive cap, and 512 MiB process RSS cap. The selection code uses five REST calls in its current path (index, option catalog, future catalog, exact Call, exact Put). That budget does not solve missing pre-T0 candidate books. Full-chain archive/RSS sizing is **UNKNOWN**, because the current recorder evidence covers only the already selected pair and has no per-candidate stream workload bound.

## Synthetic verification and limits

The new test-only cases demonstrate the index/forward disagreement, earliest-expiry and lower-strike tie ordering in the current selector, the 10-channel requirement for two candidate strikes, rejection of that set by the existing reducer, and the absence of a forward-event/T0/book-state input in the existing selection interfaces. Existing exact-expiry future metadata, one-pair channel construction, snapshot/update continuity, and pair acknowledgment tests were also run.

Final focused run: **10 passed**. Targeted Ruff and `py_compile` passed. Tests used local synthetic metadata and no network client.

Forward missing/late at `T0`, candidate strikes not subscribed, and unprimed candidate books are not testable as admission outcomes in the current selector because there is no forward-event/cutoff/candidate-book interface. They remain **unsupported**, not passing cases. The production selector's current input contract also provides no event-time or local-availability check. The current code selects from metadata/index before streaming and contains no outcome values in the selector path; that avoids outcome selection but does not establish the required `T0` causality.

The capture runtime remains observation-only and writes zero strategy evaluations, orders, and fills. This offline review made no capture call, strategy call, or account mutation. The frozen 2000 ms quality/actionability policy was not changed.

The existing `src/ov1/market/deribit/public_capture.py` was already dirty at mission intake and was left untouched. The existing untracked `tests/test_eth_usdc_prospective_recorder_pilot.py` was also left untouched. The scoped receipt, synthetic test, checkpoint, and directly relevant current source/test inputs are bound in `SHA256SUMS.txt`; all listed hashes were verified after writing the receipt.

## Status and remaining boundary

- Existing index selector and metadata helper behavior: **VERIFIED** from scoped code and synthetic tests.
- Multi-strike T0 coverage within the existing 8-channel limit: **NOT FEASIBLE**.
- Actual full-chain strike count and resource rate: **UNKNOWN** (no acquisition performed).
- Clock and source-rights gates: not re-audited; their prior blockers remain unchanged.
- Implementation: **no production selector change**.
- S1: **PARKED / 0 of 100**; Alpha **NOT VALIDATED**; hard-bound actionability **PARKED**; quantity **ZERO**; overall MVP **NOT CLOSED**.

**Exactly one next product experiment:** `OV1_ETH_USDC_MULTI_CANDIDATE_STREAM_CAPACITY_001` — offline synthetic capacity evaluation of a separately scoped multi-candidate channel design against the existing queue, RSS, and archive limits; no selector or capture until that separate design gate is approved and passes.
