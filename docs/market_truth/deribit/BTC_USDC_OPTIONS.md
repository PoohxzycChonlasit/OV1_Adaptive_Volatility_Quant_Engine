# BTC Linear USDC Options

The canonical atom IDs are prefixed `option.` in `configs/market_truth/deribit_btc_usdc.yaml`.

## Discovery and identity

Discover with `public/get_instruments` for `currency=USDC`, `kind=option`, and `expired=false`, then use returned metadata to select BTC linear options. Relevant fields include `instrument_name`, `kind`, base/quote/counter/settlement currency, `price_index`, `option_type`, `strike`, `expiration_timestamp`, `contract_size`, `min_trade_amount`, `tick_size`, `tick_size_steps`, `state`, and `is_active`. Do not parse the name as the authoritative expiry or strike when API fields exist.

Product documentation gives names of the form `BTC_USDC-DDMMMYY-STRIKE-SIDE`, with `C`/`P` for call/put. The family is European, underlying BTC, quoted and settled in USDC, linked to `btc_usdc`, and trades 24/7. Expiration timestamps are epoch milliseconds UTC.

## Quantity and price increments

Representative current option metadata reports `contract_size=1 BTC` and `min_trade_amount=0.01 BTC`; the minimum amount is also the quantity increment. This differs from `lot_size`. The documented block minimum is 25 contracts (25 BTC notional), with a 5 USDC minimum block tick. The minimum combo tick is also 5 USDC. These are separate block/combo price rules. Instrument fields, rather than a hard-coded adapter constant, should drive venue quantity validation.

The documented option price tick is 5 USDC up to and including 1,000 and 20 USDC above 1,000, represented by `tick_size` plus `tick_size_steps`. The sampled metadata returned base tick 5 and a step above 1,000 to tick 20. Current product documentation lists limit and volatility orders; it does not list market orders as accepted. Trading price bandwidths are risk-matrix driven and can change.

For Standard Margin, current product documentation publishes a 1,000,000 USDC maximum total short option position size. The venue's order-limit article says defaults can be increased by approval, so the owner's effective limit remains unknown without authorized account settings. Do not treat the published default as the owner's live limit.

## Lifecycle and listing

Only `state=open` accepts new orders; locked is cancel-only; settlement/halted reject new orders. `is_active` describes the visible lifecycle set and must not independently authorize new risk. Product exercise is European at expiry only. Out-of-the-money options expire worthless; in-the-money options use the matching expiry future and then settle in USDC.

Daily options are introduced each day at 08:00 UTC; weekly Friday, monthly last Friday, quarterly last Friday of the quarter. The policy describes variable counts/listing timing and can add instruments. This schedule is policy, not a promise of a specific future listing. Discover current instruments at runtime.

## Price semantics

Keep these separate:

- **Mark:** risk-management reference, generally based on top bid/ask with bandwidth checks; not a fill.
- **Index:** current `btc_usdc` reference; not a fill or final delivery price.
- **Delivery:** relevant index TWAP from 07:30 to 08:00 UTC, sampled every four seconds.
- **Last trade:** historical transaction price; not necessarily executable now.
- **Bid/ask:** displayed executable side at the observed time/size; not proof of a completed fill.

The 2026-09-26 depth-one snapshot had bid 170, ask 250, mark 192.89, and last 320 USDC while the underlying index field was 84,065.58. This single book does not establish execution economics, persistent liquidity, or strategy evidence.
