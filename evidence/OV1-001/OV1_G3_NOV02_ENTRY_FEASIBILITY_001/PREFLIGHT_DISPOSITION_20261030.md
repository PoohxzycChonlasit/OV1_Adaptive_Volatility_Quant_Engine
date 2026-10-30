# OV1 G3 Nov 2 entry feasibility preflight

**Mission:** `OV1_G3_NOV02_ENTRY_FEASIBILITY_001`
**Checked:** 2026-10-30 14:34:54 UTC
**Disposition:** `BLOCKED` — no origin observation or entry-cost verdict

## Checkpoint and scope

- Branch: `task/ov1-g3-execution-first-20261029`
- Intake local and remote HEAD: `9660627b8b92f73560ef24cfc8ccc4331ca8057b`; worktree clean.
- Owner authorization for this bounded mission is explicit and runs through 2026-11-04 23:59 Asia/Bangkok or mission completion.
- Frozen origin `2026-11-02T12:00:00Z` and window `11:55:00Z–12:00:00Z` are still in the future. No observation was run, shifted, or backfilled.

## Accepted cost contract reused

- Hypothetical NAV: 100 USDC; one shared 5 USDC (5%) maximum full-loss budget.
- One 0.01-contract long call and one 0.01-contract long put; both premiums in USDC; no leverage, borrowing, or short positions.
- Per leg, stress the ask by one valid adverse tick. The accepted standard entry-fee model is `q × multiplier × min(0.0003 × index, 0.125 × stressed premium)`, with no long-call/put combo discount.
- Add the 0.50 USDC policy reserve once to the combined loss load. Affordability requires call debit + put debit + both entry fees + reserve `<= 5 USDC`.
- Current published BTC linear-option rules show a 0.01 contract minimum and a 5 USDC tick through 1,000 USDC premium, then a 20 USDC tick. Recheck the applicable rule version and tick band at the origin. No quote, index, future mark, selected strike, or actual cost is available here.

## Blocking evidence

1. **Rights and coverage are verified; access is not:** Tardis's written response received at `2026-10-30T11:42:39Z` confirmed private local research under its current terms and confirmed `BTC_USDC-25DEC26` option/future coverage, including book snapshots/increments, quotes/ticker, index and instrument-state data. This does not issue or activate a Data API key. No Tardis Data API credential was configured in the approved local environment paths. No key-info or data endpoint was called. Tardis documents keyless raw replay only for the first UTC day of each month; November 2 is not eligible. Its free trial covers days 1–10 of the previous UTC month, so it does not supply this November 2 observation. Paid access is prohibited. Free-access eligibility remains `UNKNOWN`.
2. **L2 replay exceeds the hard request cap:** Tardis documents that order-book snapshots are available at 00:00 UTC and after reconnects, and that replay from 00:00 is needed to ensure an initial snapshot. The fixed decision time is 12:00 UTC: 720 minutes. The raw HTTP API accepts at most 10 filtered minutes per request, requiring at least `ceil(720/10) = 72` requests to reach the observation, before any access metadata request. The mission cap is 60 total. A five-minute-only replay cannot guarantee the required starting book snapshot and sequence state.
3. **No compliant alternative verified:** daily CSV datasets exist, but no authorized-access evidence, exact file-size evidence under the 100 MB compressed limit, or documented path proving the required timestamped L2 sequence plus origin-time metadata universe within all limits was available. They were not requested or downloaded.
4. The Deribit fee page currently lists standard options at 3 bps with a 12.5% premium cap, and the linear-options page lists the BTC minimum/tick schedule. These current publications support the accepted model as of their displayed update dates; the effective fee/rule state on the future Nov 2 origin must still be checked before any experiment.

## Resource and integrity record

- Tardis metadata/data API requests: 0; market-data records acquired: 0.
- Compressed transfer: 0 bytes; decompressed storage: 0 bytes; spend: 0 USD; orders: 0.
- Existing unadmitted raw data, accounts, wallets, M033/OOS, and trading runtime were not accessed.
- Focused offline verification: `python -m pytest tests/test_g3_two_leg_straddle_feasibility.py tests/test_g3_100_account_feasibility.py -q` — **33 passed**.
- No source code, runtime, strategy, risk limit, M04 record, or market-data artifact was changed.

## Outcome

`BLOCKED` is the only supported mission outcome. This is not `ENTRY_AFFORDABLE`, `ENTRY_NOT_AFFORDABLE`, or a data-integrity failure: no market observation was obtained, and no pair was selected. There is no compliant one-shot Tardis run command under the verified access state and the 60-request cap, so this checkpoint is **not** `READY_FOR_ORIGIN`.

G1/G2 remain `CLOSED`, G3 remains `DATA_BLOCKED`, G4 remains `NOT AUTHORIZED`, and M04 v1 remains closed. One possible next product experiment is a separately preregistered five-minute public Deribit WebSocket observation with an initial book snapshot, the same causal pair rule, and the same Decimal risk check; it would need its own source-rights review and acquisition authorization and would not backfill this fixed origin.

## Public documentation reviewed

- Tardis [HTTP API reference](https://docs.tardis.dev/api/http-api-reference) and [historical order-book details](https://docs.tardis.dev/historical-data-details).
- Tardis [billing and free-access terms](https://docs.tardis.dev/faq/billing-and-subscriptions).
- Deribit [fees](https://support.deribit.com/hc/en-us/articles/25944746248989-Fees) and [Linear USDC Options](https://support.deribit.com/hc/en-us/articles/31424932728093-Linear-USDC-Options).
