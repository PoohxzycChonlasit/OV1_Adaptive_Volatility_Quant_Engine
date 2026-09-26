# Fees

See truth atoms prefixed `fee.`. The amounts below are published schedule semantics, not owner-account effective values.

- Standard option maker and taker fee: 3 basis points on the published underlying-value basis, capped at 12.5% of option premium.
- Option block fee: 0.03% on the published underlying basis.
- USDC Linear Options delivery fee row: 0.015%, capped at 12.5% of option value. The page's generic “daily options exempt” wording conflicts with applying the row to daily USDC linear options; `fee.daily_option_delivery` is blocked pending clarification.
- Options liquidation fees have a 25% value cap. The documented USDC linear formula is `MIN(0.19% * IndexPrice, 0.25 * OptionPrice) * Contracts * ContractSize`.
- Volume/equity tiers can alter trading fees; discount rules do not stack, and delivery/liquidation fees do not receive those discounts.
- Fee balance covers trading, liquidation, and delivery, but not collateral fees or withdrawals.
- Negative cross-collateral currency equity can incur the documented default collateral charge of 0.05% per day, prorated by seconds.

The owner's effective fee tier, discounts, affiliate/account arrangement, and current fee configuration are `ACCOUNT_SPECIFIC_UNVERIFIED`. Do not substitute the Standard schedule as the effective owner cost.
