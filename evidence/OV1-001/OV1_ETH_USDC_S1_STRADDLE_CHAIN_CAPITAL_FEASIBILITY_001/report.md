# OV1_ETH_USDC_S1_STRADDLE_CHAIN_CAPITAL_FEASIBILITY_001

## Decision

**Primary verdict: `DATA_INSUFFICIENT` — CLOSED for this bounded screen.**  
The chain rule selected `ETH_USDC-10NOV26-2120-C` / `ETH_USDC-10NOV26-2120-P`
from the active chain before either option book was requested. The retained
Call/Put observations are not an admissible synchronized quote: the Call's
venue event age was 2,209 ms against the unchanged 2,000 ms guard, and the
Call/Put/forward event-time spread was 1,903 ms against the preregistered
100 ms synchronization limit. The screen therefore cannot claim current
conditional affordability or classify the selected pair as over cap.

The stale quote values, shown below only as a sensitivity reconstruction,
would have modeled below the cap. They are excluded from the verdict and do
not establish that an executable pair was affordable. Quantity remains zero.

## Scope and result

- Product: Deribit ETH_USDC Options. No option strategy or Alpha evaluation.
- Selected expiry: `2026-11-10T08:00:00Z`, the earliest metadata-eligible,
  non-Friday expiry with a complete active Call/Put pair and at least 61
  minutes remaining at the venue-time cutoff.
- Forward reference: active same-expiry linear USDC future
  `ETH_USDC-10NOV26`, used only as a price reference. Its observed bid/ask was
  `2119.75 / 2120.00 USDC per ETH`; frozen midpoint was `2119.875`.
- Selected strike: `2120.0 USDC per ETH`, nearest by absolute log-moneyness;
  the pair was frozen before option books were acquired.
- Option books: Call `4.6 / 6.2`, Put `4.2 / 5.8` (bid/ask USDC per ETH).
  Each raw book showed more than 0.1 ETH on both sides under the existing
  1 ETH multiplier parser. Depth alone cannot overcome failed time admission.
- Chain inventory: 3,526 USDC-settled option rows, 180 qualifying active ETH
  option rows and three eligible expiries with complete same-strike pairs;
  194 USDC future rows, exactly one active linear ETH_USDC future matched the
  earliest expiry.
- Market-data API requests: 8 HTTP JSON-RPC requests, all HTTP 200; zero
  retries, redirects, credentials or private methods. Sequence:
  `get_time`, option inventory, future inventory, future book, `get_time`,
  Call book, Put book, `get_time`. One bounded session ran from local request
  start `2026-11-10T05:34:47.304605Z` to final response
  `2026-11-10T05:34:50.088640Z`.
- WebSockets/subscriptions: `0 / 0`. No WebSocket was needed for this
  snapshot-only affordability attempt; the selected books failed the
  preregistered synchronization checks. No orders, paper orders, fills or
  strategy evaluations occurred.

The public Deribit API documents `public/get_instruments` with `kind=future`
and `public/get_order_book` as the book/market-values read method. These
references support the bounded read-only source path; they do not qualify the
clock or turn the snapshots into actionable quotes. [Deribit
`public/get_instruments`](https://docs.deribit.com/api-reference/market-data/public-get_instruments),
[Deribit `public/get_order_book`](https://docs.deribit.com/api-reference/market-data/public-get_order_book).

## Timestamp admission

| Observation | Venue event time (UTC) | Local receive time (UTC) | Venue-time age used | Result |
|---|---:|---:|---:|---|
| Same-expiry future book | 05:34:47.922 | 05:34:48.696790 | 1,250 ms at following `get_time` | Within 2,000 ms |
| Selected Call book | 05:34:47.819 | 05:34:49.548844 | 2,209 ms at final `get_time` | Rejected, 209 ms over guard |
| Selected Put book | 05:34:49.722 | 05:34:49.822074 | 306 ms at final `get_time` | Within 2,000 ms |

Call/Put venue event-time skew was 1,903 ms; future/Call/Put maximum skew
was also 1,903 ms. Local receive-time skew was 1,126 ms. The latter passes its
2-second bound, but does not repair the event-time failure. Absolute UTC
error and calibration-age drift remain `UNKNOWN`; the venue-time checks are
used only as a conservative same-source freshness screen, not to authorize
trading actionability.

## Stale-quote arithmetic (not admitted)

This exact arithmetic is preserved to show why the decision is about data
quality rather than post-hoc strike selection. It is **not** a current quote
screen because the Call fails freshness and the pair fails synchronization.

| Leg | Ask premium at 0.1 ETH | One adverse tick | Standard 3 bp fee scenario | Separate one-tick reserve |
|---|---:|---:|---:|---:|
| Call | 0.62 | 0.02 | 0.0636138 | 0.02 |
| Put | 0.58 | 0.02 | 0.0636138 | 0.02 |
| **Total** | **1.20** | **0.04** | **0.1272276** | **0.04** |

Modeled cash debit would be `1.20 + 0.04 + 0.1272276 = 1.3672276 USDC`;
the separate policy reserve is not a cash debit. Stale modeled risk load would
be `1.3672276 + 0.04 = 1.4072276 USDC`, leaving `3.5927724 USDC` to the cap;
hypothetical cash after entry would be `98.6327724 USDC`. No debit occurred:
actual paper cash stayed `100 USDC`, existing risk/reserves stayed `0`, and
aggregate risk stayed `0 / 5 USDC`.

The modeled fee is the retained standard taker scenario, applied per leg as
`min(max(3 bp, instrument taker commission) × index, 12.5% × average ask) ×
0.1 ETH`. No spread was added twice; the ask is the entry side and the adverse
tick and risk reserve are separate frozen model terms. Account-effective
fees, fee minima/rounding, exit fees/impact, absolute clock confidence, and
ETH daily delivery or other settlement liabilities remain `UNKNOWN`. The
existing published-fee assumption is not proof of the account's effective
fee schedule.

## Evidence and verification

- Session: `s1-chain-screen-bd397f31689c4430a0c40c04945dc599`.
- Eight raw response bodies and request receipts are preserved under `raw/`
  and `request_receipts/`. The independent verifier matched all eight
  response hashes, HTTP statuses, JSON-RPC IDs and method order, then
  independently reconstructed the earliest expiry, same-expiry forward,
  nearest strike, book ages/skew, depth and stale-only accounting.
- The selected pair receipt was persisted before option-book requests and
  records that no option costs were inspected before selection.
- Focused tests: 3 passed (USDC option inventory rejection, exact future
  inventory/future book acceptance and request cap, strict rejection of
  unapproved inventory/future IDs). Compilation passed. Targeted Ruff
  correctness selection passed; the two new evidence scripts pass format
  checks. The full Ruff check reports four findings outside this change's
  request/filter logic (two existing adapter style findings and two existing
  test import findings). Targeted mypy reports 26 findings in the pre-existing
  untracked adapter's other validation/parser sections; none are in the
  request-cap or future-filter edits. They were not broadened into this task.
- No M033/OOS or Mission013 observations were read. This market-data bundle
  is `REAL_PUBLIC_MARKET_OBSERVATION` for capital-feasibility engineering
  only; it is not an S1 independent outcome window.
- Adapter change: filtered USDC future inventory, exact dated ETH_USDC future
  book support and a per-client request-count ceiling. No trading endpoint or
  alternative execution path was added.
- Preservation note: Ruff formatting was applied to the existing untracked
  adapter and RPC test module while checking the touched files. It reflowed
  formatting outside the narrow logic/test additions; this was non-semantic,
  but their exact pre-mission bytes were not separately snapshotted. No files
  were staged or committed. The status document was snapshotted before this
  mission.
- Final offline verification reran `verify_capture.py` successfully,
  rechecked the focused three-test selection, passed targeted Ruff, checked
  formatting for both evidence scripts, and passed `compileall`. The captured
  HTTP request count remained eight; verification made no network calls.
- `SHA256SUMS.txt` covers the complete mission evidence tree other than itself
  to avoid a circular digest. Its digest is recorded in the canonical project
  status outside this evidence tree.

## State

- **VERIFIED:** predeclared chain selection, selected contract identity from
  raw inventories, all eight body hashes, quote identities, event-time
  reconstruction, depth observations, stale-only arithmetic, and unchanged
  paper-account/zero-risk invariants.
- **REPORTED:** public endpoint responses and the existing published
  standard-fee scenario.
- **UNKNOWN:** synchronized fresh pair economics, current affordability,
  account-effective fees, exit costs, absolute clock confidence, and product-
  wide settlement liabilities.
- **Mission:** CLOSED as `DATA_INSUFFICIENT` after one bounded capture.
- **S1:** remains 0/100; no Alpha evaluation or preregistration changes.
- **Overall MVP:** NOT CLOSED. `PAPER_ENGINE_READY`: NOT ESTABLISHED.
  Alpha: NOT VALIDATED. Normal execution remains `NO_TRADE`.

**Exactly one next product experiment:**
`OV1_ETH_USDC_S1_SYNCHRONIZED_PAIR_CAPITAL_RESCREEN_001` — use the same
frozen earliest-expiry/nearest-same-expiry-forward selection rule, then one
bounded public session that observes both selected option books together;
screen the first synchronized snapshot against the same 5 USDC assumptions,
with no alternate pair search, no orders, and quantity zero. This would
address the current timestamp-skew blocker; it would not qualify hard-bound
actionability or Alpha.
