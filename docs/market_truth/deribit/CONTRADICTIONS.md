# Contradiction Ledger

The canonical ledger is `contradictions` in `configs/market_truth/deribit_btc_usdc.yaml`; this file summarizes its decisions.

| ID | Difference | Resolution | Gate |
|---|---|---|---|
| `fee_daily_usdc_option_delivery` | Generic daily-option exemption vs USDC Linear Options 0.015% delivery row and product-specific ITM settlement wording. | Resolved prospectively: read the generic wording with the separate BTC/ETH Daily Options row; apply the USDC Linear Options row to ITM BTC_USDC daily option legs after the durable evidence boundary. The true exchange effective-from date and earlier historical applicability remain unknown. | Historical daily-expiry research before the evidence boundary remains blocked; current prospective public research is supported. |
| `settlement_transaction_log_sequence` | Product page's two-entry expiry description vs generic private transaction-log event schema. | Preserve product mechanics; do not hardcode private record names/order/count. No private request was made. | **P1:** expiry ledger reconciliation blocked. |
| `rate_limit_nonmatching_units` | Rate-limit page's general credits/rate/burst description vs account-summary example numeric fields. | Unresolved units/applicability. Treat as dynamic; do not use a static number as a safety guarantee. | **P2:** static rate budget blocked. |
| `generic_cash_vs_linear_two_stage` | Generic cash settlement vs specific two-stage USDC linear expiry. | Resolved by level: economic cash-equivalent result; ITM mechanics pass through same-expiry future. | Nonblocking for product economics; private ledger row semantics remain separately blocked. |

The daily fee item is `RESOLVED_WITH_REMAINDER`: current prospective application is source-supported, while historical application before the research-evidence boundary is not. The rate-limit and transaction-log items remain unresolved and are omitted from `current_facts`. The fourth is resolved through product-specific detail and does not assert that the intermediate future is absent.

## Scoped fee-rule exception

`fee.discounts` records the page's general volume/equity and affiliate discount scope. The current VIP7 footnote separately publishes a full waiver of all options settlement fees. This is a `SCOPE_EXCEPTION`, not an additional contradiction: `scope_exceptions` in the truth pack links the general rule, `fee.vip7_options_settlement_waiver`, the VIP7 tier, the fee type, product scope, and the rechecked official source. Historical daily USDC delivery-fee effectivity and the owner's effective fee remain independent unknowns. The current prospective applicability decision does not establish the owner's tier or waiver.
