# Fees

See truth atoms prefixed `fee.`. The amounts below are published schedule semantics, not owner-account effective values.

- Standard option maker and taker fee: 3 basis points on the published underlying-value basis, capped at 12.5% of option premium.
- Option block fee: 0.03% on the published underlying basis.
- USDC Linear Options delivery fee row: 0.015%, capped at 12.5% of option value. The page's generic “daily options exempt” wording conflicts with applying the row to daily USDC linear options; `fee.daily_option_delivery` is blocked pending clarification.
- Options liquidation fees have a 25% value cap. The documented USDC linear formula is `MIN(0.19% * IndexPrice, 0.25 * OptionPrice) * Contracts * ContractSize`.
- General volume/equity and affiliate discounts apply to regular trading fees and do not stack; the current Fees page says these general discounts do not apply to delivery or liquidation fees.
- The same page's VIP7 footnote is a scoped exception: it publishes a full waiver of all options settlement fees for VIP7. This is represented as `fee.vip7_options_settlement_waiver` and a typed `SCOPE_EXCEPTION` relationship to `fee.discounts`. It is not evidence that the owner has VIP7.
- Daily BTC Linear USDC delivery-fee applicability remains unresolved independently of the VIP7 rule; do not infer a daily fee for an unknown owner tier.
- Fee balance covers trading, liquidation, and delivery, but not collateral fees or withdrawals.
- Negative cross-collateral currency equity can incur the documented default collateral charge of 0.05% per day, prorated by seconds.

The owner's effective fee tier, trading fee, delivery/settlement fee, discounts, affiliate/account arrangement, and current fee configuration are `ACCOUNT_SPECIFIC_UNVERIFIED`. Do not substitute Standard, VIP7, zero, 3 bps, or 0.015% as the effective owner cost. Published base and tier facts remain usable only within their recorded scopes.
