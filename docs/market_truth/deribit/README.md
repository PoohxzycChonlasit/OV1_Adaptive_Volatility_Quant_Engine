# Deribit BTC Linear USDC Truth Pack

The canonical machine-readable venue facts are in [`deribit_btc_usdc.yaml`](../../../configs/market_truth/deribit_btc_usdc.yaml) (repository path: `configs/market_truth/deribit_btc_usdc.yaml`). The schema is [`deribit_market_truth.schema.json`](../../../schemas/deribit_market_truth.schema.json). The typed loader is `src/ov1/market/deribit/truth.py`.

Truth-pack version `OV1-DERIBIT-2026-09-26.3` records official Deribit sources, a bounded eight-call production-public capture, typed facts, runtime temporal classes, scoped fee rules, hash provenance, effective-date precision, coverage, and unresolved contradictions. Its owner-supplied independent audit is recorded as closed; it is not an authorization to trade.

## Verified for bounded downstream research

- Public production and test endpoints, JSON-RPC 2.0, heartbeat behavior, rate classes, the public/private authentication boundary, instrument discovery, and API field semantics are documented in [`API_RUNTIME.md`](API_RUNTIME.md).
- BTC linear USDC options are European, quoted/settled in USDC, indexed to `btc_usdc`, trade continuously, and expose quantity, ordinary/block/combo tick, and Standard Margin short-position-limit rules. See [`BTC_USDC_OPTIONS.md`](BTC_USDC_OPTIONS.md).
- The sampled option and matching expiry future share the observed expiry timestamp. Point observations are current only at their capture instant; later values remain available through historical fact lookup and are excluded from `current_facts`.
- Mark, index, delivery, last trade, and executable bid/ask remain separate types of evidence. The sampled book is not a fill record.
- Daily settlement and final expiry delivery are distinct. An in-the-money linear USDC option has a product-specific two-stage mechanism: corresponding expiry future, then USDC cash settlement. The source says “early April 2026”; no exact day is inferred.

## Explicit gates

- Daily linear USDC option delivery-fee applicability is unresolved in the Fees article. Daily expiry cost decisions remain blocked.
- Exact private transaction-log row types, order, and count for the 2026 expiry path remain unresolved. Settlement ledger reconciliation remains blocked.
- The rate-limit page's non-matching-engine default/example numbers do not reconcile. No static numeric rate is a safety guarantee.
- Owner margin mode, effective fee tier, balances/equity, positions, API permissions/limits, and subaccount configuration remain `ACCOUNT_SPECIFIC_UNVERIFIED`.

Known published base fees, the non-daily delivery row, and published tier rules have separate ready coverage rows. The daily USDC fee applicability blocks dependent expiry use; owner-effective fees remain unverified and non-consumer-ready.

Read [`CONTRADICTIONS.md`](CONTRADICTIONS.md) and the machine ledger before consuming blocked facts. Runtime calls were unauthenticated public reads only; no private account endpoint, order, or subscription was used.
