# Pre-capture execution plan

**Recorded before any market-data API call:** 2026-11-10T05:21:25Z  
**Mission:** `OV1_ETH_USDC_S1_STRADDLE_CHAIN_CAPITAL_FEASIBILITY_001`

## Objective and acceptance

Advance the product gate from a stale fixed-pair affordability attempt to one
active-chain, preregistered minimum-size straddle screen. The falsifiable
invariant is whether the deterministic same-expiry, forward-nearest pair's
modeled debit, taker fees, adverse ticks and separate risk reserve fit the
5 USDC cap. Success is one supported decision from the four mission verdicts;
it does not authorize an order or establish the product-wide liability bound.

## In scope

- Read-only public Deribit JSON-RPC methods for server time, active USDC
  ETH_USDC option/future inventories, and the selected future/option books.
- Strict metadata filtering, deterministic expiry/strike selection and one
  selected-pair cost calculation.
- Raw bytes, request receipts, event/local timestamps, depth, accounting and
  SHA-256 evidence.
- A narrow extension to the existing bounded RPC adapter for filtered USDC
  future inventory, exact dated ETH_USDC future books, and a configurable
  request ceiling. Offline tests and checks for that extension.

## Out of scope and risks

- M033/OOS, Mission013, S1 outcomes, Alpha evaluation or parameter changes.
- Strategy evaluations, paper or exchange orders, simulated fills, private
  APIs, authentication, wallets, capital, Spot/Futures trading, or hedging.
- Any fallback from a missing same-expiry future to index or estimated
  delivery; any alternate pair after price inspection; any second market
  capture.
- Risk: source timestamps/local clock confidence and account-specific fees,
  exit costs and settlement liabilities may remain unknown. Such uncertainty
  cannot promote actionability or turn a modeled result into an all-cost bound.

## Fixed request order and stops

The capture client is hard-capped at eight total public HTTP requests, with
10-second per-call timeouts, no retries, redirects disabled, and an explicit
five-minute local operation deadline:

1. `public/get_time` for a venue-time cutoff.
2. `public/get_instruments` for `USDC`, `option`, `expired=false`.
3. Only if a complete metadata-eligible pair exists, `public/get_instruments`
   for `USDC`, `future`, `expired=false`.
4. Only if exactly one active linear ETH_USDC future has the selected option
   expiry, `public/get_order_book` for that future at depth 5.
5. `public/get_time` to check that future reference's venue-time freshness.
6–7. Freeze the pair from metadata and forward midpoint first, then request
   its Call and Put books once each at depth 5.
8. `public/get_time` to check both option books' venue-time freshness.

At every early stop, no subsequent request is made. The one selected pair's
venue timestamps must be within 100 ms and its local receive timestamps within
2 seconds. Full 0.1 ETH bid and ask depth is required for each option. Because
the existing stream adapter handles one instrument book, this one-off
affordability screen uses only these bounded REST snapshots; it does not open
a WebSocket. If they fail synchronization or depth, report
`LIQUIDITY_INSUFFICIENT`; do not reopen acquisition. The allowed limits remain
one WebSocket, two subscriptions and 120 seconds, but this protocol plans zero
WebSocket sessions and zero subscriptions.

## Verification

- Offline future-inventory/future-book allowlist tests.
- Existing option inventory rejection regression.
- Compilation and focused lint/type checks for the modified adapter.
- Independent recomputation of the selected pair's premium debit, standard
  taker fee scenario, tick costs, separate reserve, cash and aggregate risk.
- Final manifest over the preregistration, source script, raw data, receipts,
  analysis and report; no Git delivery operation.
