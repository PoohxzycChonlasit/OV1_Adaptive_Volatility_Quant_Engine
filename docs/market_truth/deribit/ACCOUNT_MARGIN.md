# Account and Margin Truth

See truth atoms prefixed `account.`. No private/authenticated call was made.

Deribit documents four modes: `S:SM`, `X:SM`, `S:PM`, and `X:PM`. `S` segregates assets/portfolios; `X` uses cross collateral according to the mode. Standard Margin is position-oriented; Portfolio Margin assesses portfolio risk. Cross Portfolio Margin converts collateral to USD under haircuts and does not cross-risk-net different assets. The documented default for new accounts is `S:SM`; it does not establish the owner's mode.

Under Standard Margin, a long option's premium is paid in full; bought options are not liquidated in S:SM, and positive PnL cannot support other positions before it is settled. Portfolio Margin can liquidate long-only options when portfolio leverage/risk margin requires it. These mechanics are not interchangeable.

Subaccounts have separate balances, portfolios, API keys, independent limits, and independent margin mode. The product page publishes a 1,000,000 USDC maximum total short option position size for Standard Margin accounts. Venue defaults may be raised following account review. The owner's effective position limit, margin mode, equity, balances, positions, effective fees, API permissions/limits, and subaccount configuration remain `ACCOUNT_SPECIFIC_UNVERIFIED`.

The Deribit FZE rulebook is version 2.0 from 2026-08-13. Its legal scope is explicitly limited to Deribit FZE; verify the contracting entity before applying it.
