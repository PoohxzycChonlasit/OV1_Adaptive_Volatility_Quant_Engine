# Deribit BTC Linear USDC Truth Pack

The canonical machine-readable venue facts are in [`deribit_btc_usdc.yaml`](../../../configs/market_truth/deribit_btc_usdc.yaml) (repository path: `configs/market_truth/deribit_btc_usdc.yaml`). The schema is [`deribit_market_truth.schema.json`](../../../schemas/deribit_market_truth.schema.json). The typed loader is `src/ov1/market/deribit/truth.py`.

Truth-pack version `OV1-DERIBIT-2026-10-07.1` preserves the prior source and observation records and adds the latest official fee-page review. It resolves current prospective BTC_USDC daily delivery-fee applicability for ITM option legs while keeping the true exchange fee effective-from date and unsupported earlier history unknown. The daily-fee evidence boundary is the durable commit timestamp in `fee.daily_option_delivery_current`, not an economic effective date. The official historical delivery-price endpoint, BTC-USDC index mapping, causal availability policy, and bounded hash-bound public probe remain preserved. The endpoint value is authoritative for a matching BTC-USDC expiry date; local reconstruction of the 450 observations is not required. The owner-supplied independent audit remains recorded as closed; none of this is an authorization to trade.

## Verified for bounded downstream research

- Public production and test endpoints, JSON-RPC 2.0, heartbeat behavior, rate classes, the public/private authentication boundary, instrument discovery, and API field semantics are documented in [`API_RUNTIME.md`](API_RUNTIME.md).
- BTC linear USDC options are European, quoted/settled in USDC, indexed to `btc_usdc`, trade continuously, and expose quantity, ordinary/block/combo tick, and Standard Margin short-position-limit rules. See [`BTC_USDC_OPTIONS.md`](BTC_USDC_OPTIONS.md).
- The sampled option and matching expiry future share the observed expiry timestamp. Point observations are current only at their capture instant; later values remain available through historical fact lookup and are excluded from `current_facts`.
- Mark, index, delivery, last trade, and executable bid/ask remain separate types of evidence. The sampled book is not a fill record.
- Daily settlement and final expiry delivery are distinct. An in-the-money linear USDC option has a product-specific two-stage mechanism: corresponding expiry future, then USDC cash settlement. The source says “early April 2026”; no exact day is inferred.
- `public/get_delivery_prices` provides the venue-published realized expiry settlement value. Use the exact matching `btc_usdc` event-date row for BTC-USDC options; preserve each response and retrieval-completion time. The separate `btc_usd` series must not be substituted.

## Explicit gates

- Daily linear USDC option delivery-fee applicability is unresolved in the Fees article. Daily expiry cost decisions remain blocked.
- Exact private transaction-log row types, order, and count for the 2026 expiry path remain unresolved. Settlement ledger reconciliation remains blocked.
- The rate-limit page's non-matching-engine default/example numbers do not reconcile. No static numeric rate is a safety guarantee.
- Owner margin mode, effective fee tier, balances/equity, positions, API permissions/limits, and subaccount configuration remain `ACCOUNT_SPECIFIC_UNVERIFIED`.

Known published base fees, the non-daily delivery row, and published tier rules have separate ready coverage rows. The daily USDC fee applicability blocks dependent expiry use; owner-effective fees remain unverified and non-consumer-ready.

Read [`CONTRADICTIONS.md`](CONTRADICTIONS.md) and the machine ledger before consuming blocked facts. Runtime calls were unauthenticated public reads only; no private account endpoint, order, or subscription was used.
