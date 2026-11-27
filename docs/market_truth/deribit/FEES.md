# Fees

See truth atoms prefixed `fee.`. The amounts below are published schedule semantics, not owner-account effective values.

- Standard option maker and taker fee: 3 basis points on the published underlying-value basis, capped at 12.5% of option premium.
- Option block fee: 0.03% on the published underlying basis.
- USDC Linear Options delivery fee row: 0.015%, capped at 12.5% of option value. Current product-specific documentation says the usual delivery fee applies to an ITM linear USDC option. For BTC_USDC daily expiries, apply this rule to each ITM option leg for research decisions on or after the durable evidence boundary in `fee.daily_option_delivery_current`; OTM options expire worthless. The generic exemption is read with the distinct BTC/ETH Daily Options row and does not override the USDC Linear Options row.
- Expiry amount interpretation: base fee is `0.00015 * delivery_price_usdc_per_btc * quantity_btc` per ITM option leg, capped at `0.125 * intrinsic_usdc_settlement_value` for that leg. The cap's literal basis is “option value”; the expiry intrinsic-value interpretation follows the official product definition that only intrinsic value settles at expiry. BTC_USDC has a multiplier of 1 BTC per contract. This is a public schedule scenario; it does not establish an owner-effective fee or waiver.
- True exchange effective-from for daily BTC_USDC applicability remains unknown. “Early April 2026” dates the two-stage settlement mechanism only. Daily expiries before OV1's durable evidence boundary remain unresolved and must not be backdated from the current rule.
- Options liquidation fees have a 25% value cap. The documented USDC linear formula is `MIN(0.19% * IndexPrice, 0.25 * OptionPrice) * Contracts * ContractSize`.
- General volume/equity and affiliate discounts apply to regular trading fees and do not stack; the current Fees page says these general discounts do not apply to delivery or liquidation fees.
- The same page's VIP7 footnote is a scoped exception: it publishes a full waiver of all options settlement fees for VIP7. This is represented as `fee.vip7_options_settlement_waiver` and a typed `SCOPE_EXCEPTION` relationship to `fee.discounts`. It is not evidence that the owner has VIP7.
- The current product rule establishes public applicability, not the owner's effective delivery-fee amount. The published VIP7 options settlement waiver does not establish the owner's tier; keep `fee.account_effective_delivery` unverified.
- Fee balance covers trading, liquidation, and delivery, but not collateral fees or withdrawals.
- Negative cross-collateral currency equity can incur the documented default collateral charge of 0.05% per day, prorated by seconds.

The owner's effective fee tier, trading fee, delivery/settlement fee, discounts, affiliate/account arrangement, and current fee configuration are `ACCOUNT_SPECIFIC_UNVERIFIED`. Do not substitute Standard, VIP7, zero, 3 bps, or 0.015% as the effective owner cost. Published base and tier facts remain usable only within their recorded scopes.
