# Daily Settlement and Final Delivery

See truth atoms prefixed `settlement.`.

## Daily settlement

At 08:00 UTC, futures/perpetual session settlement marks open positions to market, realizes the session PnL, and transfers it to balance without an external payment/settlement fee. Session profit cannot be withdrawn or transferred before settlement. A short trading pause rejects new, cancel, edit, and mass-quote operations; API responses can include `settlement_in_progress`. This is separate from an expiring option's final delivery.

## Final expiry delivery

The settlement article describes final delivery using a relevant index TWAP from 07:30–08:00 UTC, sampled every four seconds. Linear USDC options have a more specific current product mechanism: an in-the-money option settles into its matching expiry future at strike, and the future immediately cash settles in USDC. The net economic result is cash-equivalent intrinsic value. An out-of-the-money option expires worthless.

### Venue-published delivery price as the research outcome

Deribit’s public `public/get_delivery_prices` endpoint returns historical delivery prices and defines them as the settlement prices used when futures or options expire and settle. For BTC linear USDC options, versioned product truth maps the option to `btc_usdc`; the sampled matching-expiry future has the same exact expiry timestamp and also reports `price_index=btc_usdc`. Use the `btc_usdc` response series for this product. The `btc_usd` series is not a substitute: the bounded public probe returned different values on several shared dates.

For each instrument, derive the UTC calendar date from its exact runtime `expiration_timestamp_ms`, request the corresponding `btc_usdc` history, and require exactly one row whose event date matches. The API exposes a calendar date rather than an expiry timestamp and does not state the date timezone. A missing, duplicate, or mismatched row remains unresolved and must fail closed. The API does not guarantee ordering or document a historical revision policy; the probe observed descending dates only. Raw response bytes, request identity, retrieval time, and SHA-256 are retained in `evidence/OV1-000B/delivery_price_public_probe/20261006T145351Z/`.

This venue-published result is the authoritative realized expiry outcome for a matched historical BTC-USDC expiry. Local reconstruction of the 450 observations is not required to establish that outcome. The 450-price statement, 4-second cadence, and 07:30–08:00 UTC window are documented; exact snapshot phase/anchor, endpoint inclusion, missing-snapshot handling, and rounding remain **UNKNOWN** for any independent reconstruction. Local TWAP reproduction is not claimed as passed.

### Causal availability

The endpoint response has no exact publication timestamp. For research, set availability to the later of (1) the UTC completion time of the first successful response containing the exact `btc_usdc` event date and value and (2) the Git committer time of the first commit containing the raw response and its hash-linked receipt. Require a decision timestamp strictly later than that bound; if the durable timestamp is absent, the value is unavailable to research. The result is post-decision outcome data for its own expiry; never backdate availability to the scheduled 08:00 UTC expiry.

The source pages, bounded probe, positive authority decision, index mapping, peg scope, and explicit unknowns are recorded in truth-pack version `OV1-DERIBIT-2026-10-07.1`; the original delivery-price probe artifacts remain under `evidence/OV1-000B/delivery_price_public_probe/20261006T145351Z/`.

## Daily BTC_USDC delivery-fee rule

The current Fees page separates the BTC/ETH Daily Options 0% row from the USDC Linear Options 0.015% row and its 12.5%-of-option-value cap. The more specific Linear USDC Options page says the usual delivery fee applies to an ITM option at physical settlement and that the generated matching future has no additional delivery fee. Accordingly, prospective BTC_USDC daily-option research uses the USDC Linear Options row for each ITM option leg; OTM options expire worthless and incur no option delivery fee. At-the-money equality is not ITM and has zero intrinsic settlement value, so the modeled fee is zero under the per-leg cap interpretation; the page does not specify a separate ATM transaction-log label.

For BTC_USDC, the official product page states one BTC per contract and fractional contracts. With quantity expressed in BTC, the public fee scenario is `min(0.00015 * delivery_price_usdc_per_btc * quantity_btc, 0.125 * intrinsic_usdc_settlement_value_per_leg)`, summed over ITM option legs. The base rate and cap are published facts; the intrinsic cap denominator is derived from the product definition that only intrinsic value settles at expiry. This is not an owner-effective fee claim. The candidate has no pre-existing expiry-future position; portfolio netting effects are outside that S2 baseline.

The exchange's true effective-from date for daily BTC_USDC fee applicability is unknown. The page's “early April 2026” wording applies only to the two-stage settlement mechanism. OV1 may use the current rule only for research decisions at or after the durable source-evidence commit timestamp and option expiries strictly after it, recorded in the versioned truth fact. That boundary is evidence availability, not economic effectivity; earlier historical applicability stays unresolved.

The product page says this mechanism began “early April 2026.” That approximate wording is preserved in the truth pack; no exact effective day is asserted. A future position already held can net with the generated expiry-future position before delivery. The future generated by option settlement is documented as not incurring a second delivery fee.

## Accounting blocker

The product article describes two transaction-log entries, while the private transaction-log method reference describes general expiry/assignment/exercise and future creation record types without guaranteeing those exact entries/count for this product path. No private endpoint was called. Keep actual transaction row types, ordering, and count unresolved until a documented API contract or authorized fixture settles them.
