# Consolidated clarification request — Deribit historical BTC_USDC options research

**Status:** Source package preserved; provider-specific inquiries were sent on `2026-10-29T23:34:03Z` and `2026-10-29T23:34:09Z`. Exact sent copies and Gmail verification IDs are in [PROVIDER_OUTREACH_SENT_RECEIPT_20261029.md](PROVIDER_OUTREACH_SENT_RECEIPT_20261029.md). The two providers control different parts of the rights chain, so their confirmations were requested separately.

## Intended use

I am an individual owner of a personal, owner-operated quantitative research project. I am evaluating historical Deribit BTC Linear USDC options data for private internal research and offline testing. The data would be stored locally and processed by my own research code and hosted AI assistant for analysis/code support. No data, derived event-level records, data feed, API, model, or backtesting service would be exposed to another person. I would not train a general-purpose model for external use. Any publication or sharing of research outputs would be held until written permission is clear.

The proposed dataset would be the minimum Deribit BTC_USDC Linear options history needed for one predeclared observation, with a same-expiry call/put pair and corresponding expiry-future, underlying, and index information. The frozen M04 v1 origin is `2026-10-30T00:00:00Z`; it will not be shifted. Its P-history requirement is 365 days of causal BTC_USDC index history strictly before that origin. No data has been downloaded and no paid subscription has been purchased. This inquiry asks only for written rights and coverage clarification; it does not request data, a sample, an API call, or account access.

## Questions for Tardis.dev

1. Does the current Tardis license and applicable Deribit licensor agreement permit the individual, private, owner-operated research use described above for Deribit BTC_USDC Linear options, including local retention and private internal P/Q analysis after the subscription ends?
2. Does Clause 9.5 permit this hosted AI assistant workflow when the assistant processes only task-specific inputs for this private research and does not train a general-purpose model or expose results to other customers?
3. For Deribit BTC_USDC Linear options, please identify the exact historical date range, instruments, and available option-chain, quote, and order-book channels. For executable replay, do records include bid/ask prices, displayed quantities, exchange and local-receipt timestamps, and sufficient L2 snapshots/updates to reconstruct depth? Please identify known gaps, sequence limitations, stale/missing fields, and whether the quoted prices/amounts are exchange-observed executable book state or a derived/aggregated product.
4. Does the history include the matching BTC_USDC expiry future/forward and the corresponding BTC_USDC index history needed for the 365-day causal window before `2026-10-30T00:00:00Z`? Please give product-specific start/end times, timestamp semantics, and known gaps for each feed. Do not treat schema-level documentation as confirmation of actual BTC_USDC date coverage.
5. Is an official final option delivery/settlement price or transaction outcome available for the relevant historical instruments, or does the documented `estimated_expiration_price` channel remain only an estimate? Can you identify the authoritative final-settlement source and its coverage?
6. Are historical Deribit instrument-rule and fee-schedule versions available, including the versions effective at the M04 origin? Please identify effective dates, multiplier, minimum size, tick schedule, fee rate/cap, settlement rules, and any account-tier dependence. If Tardis does not carry these records, please say so.
7. Are there any Deribit licensor restrictions beyond the published Tardis terms that prohibit or narrow this owner-only use or the retention of lawfully acquired data?

## Questions for Deribit

1. Under the current Deribit member terms, does clause 2.10 permit an individual member's strictly personal, private research use of historical Deribit market data obtained from Tardis, including local retention and offline processing by the member's own code and a hosted AI assistant that does not publish the data or train an external general-purpose model?
2. Which uses of derived, non-reconstructive P/Q statistics are permitted for that personal use, and would any sharing of aggregate research results require prior written approval?
3. Do any current or historical market-data licensing or third-party-vendor terms require additional permission for Tardis's historical BTC_USDC Linear options, matching future/index, depth, settlement, or fee/rule data beyond Tardis's own license? Please identify the rights holder and applicable terms/version.
4. Please confirm whether Deribit publishes or can identify authoritative historical BTC_USDC Linear instrument/fee-rule versions and official final delivery/settlement records for the requested period. If so, identify the official sources and effective dates; this request does not ask you to provide account data or market-data samples.

Please identify the applicable contracting entity/terms version, confirm any retention or deletion requirements, and point to any restrictions on the specified instrument class or data channels.
