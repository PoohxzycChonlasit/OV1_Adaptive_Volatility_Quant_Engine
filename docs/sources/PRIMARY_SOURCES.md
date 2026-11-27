# Primary Source Registry

Before changing venue-dependent behavior, update the source registry with retrieval date/effective date.

## Deribit

- API guidance: https://support.deribit.com/hc/en-us/articles/38507223482781-API-guidance
- API docs: https://docs.deribit.com/
- Public delivery-price pagination: https://docs.deribit.com/api-reference/market-data/public-get_delivery_prices
  - Reviewed 2026-10-07; the page specifies `offset` as the pagination offset, `count` as the requested item count with range 1–1000, `result.records_total` as available delivery prices, and `result.data` rows with `date` and `delivery_price`. The reviewed page does not specify ordering, snapshot, revision, or publication-time guarantees; none are assumed.
- Testnet: https://support.deribit.com/hc/en-us/articles/28685393662365-Deribit-Testnet
- Linear USDC Options: https://support.deribit.com/hc/en-us/articles/31424932728093-Linear-USDC-Options
- Fees: https://support.deribit.com/hc/en-us/articles/25944746248989-Fees
- Combo Books: https://support.deribit.com/hc/en-us/articles/31424954956061-Combo-Books
- Settlement: https://support.deribit.com/hc/en-us/articles/29734325712413-Settlement
- Portfolio Margin: https://support.deribit.com/hc/en-us/articles/25944756247837-Portfolio-Margin
- Liquidations: https://support.deribit.com/hc/en-us/articles/25944769313309-Liquidations

## Quant foundations

See Volume II section 158 for mathematical reference families. Exact paper/version metadata should be added when each model is implemented.
