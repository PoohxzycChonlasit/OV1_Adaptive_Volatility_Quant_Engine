# Provider Outreach Sent Receipt

**Mission:** `OV1_G3_PROVIDER_RIGHTS_AND_DATA_COVERAGE_RESOLUTION_001`
**Explicit owner authorization:** received in chat before sending: “Yes, send both inquiries.”
**Scope:** two non-sensitive clarification inquiries only. This did not authorize data acquisition, market-data/API requests, account or wallet access, or orders.
**Provider response status:** `PROVIDER_RESPONSE_PENDING` as of `2026-10-29T23:35:14Z`.

## Tardis

- **To:** `contact@tardis.dev`
- **Subject:** `Written clarification request: BTC_USDC Linear private research rights and data coverage`
- **Sent:** `2026-10-29T23:34:03Z`
- **Gmail message ID:** `1a18a036e8c86c4d`
- **Verification:** Gmail readback returned the `SENT` label and matching recipient, subject, date, and message body.
- **Attachments:** none.

Exact sent HTML body:

```html
<p>Dear Tardis team,</p>
<p>I am an individual owner of a personal, owner-operated quantitative research project evaluating historical Deribit BTC_USDC Linear options data for private internal research and offline testing. The proposed dataset is limited to one predeclared observation: a same-expiry call/put pair with its matching expiry future, underlying, and index history. The frozen M04 v1 origin is <code>2026-10-30T00:00:00Z</code> and will not be shifted; its P-history requirement is 365 days of causal BTC_USDC index history strictly before that origin.</p>
<p>The proposed workflow uses local retention and my own code plus a hosted AI assistant for task-specific analysis and coding support. Data and event-level derived records would not be shared with others; no general-purpose model would be trained; any publication or sharing of results would wait for written permission. No data has been downloaded and no paid subscription has been purchased. This request seeks written rights and coverage clarification only; it does not request data, a sample, API access, or account access.</p>
<ol>
<li>Does the current Tardis license and applicable Deribit licensor agreement permit this individual private research use, including local retention after subscription and private hosted-AI processing under the described constraints?</li>
<li>For Deribit BTC_USDC Linear options, please identify the exact historical date range, instruments, and available option-chain, quote, and order-book channels. Do records include bid/ask prices, displayed quantities, exchange and local-receipt timestamps, and sufficient L2 snapshots/updates to reconstruct depth? Please describe known gaps, sequence limitations, stale or missing fields, and whether prices and amounts represent exchange-observed executable book state or a derived/aggregated product.</li>
<li>Does the history include the matching BTC_USDC expiry future/forward and BTC_USDC index history for the required 365-day causal window before the fixed origin? Please give product-specific start/end times, timestamp semantics, and known gaps.</li>
<li>Is an official final option delivery/settlement price or transaction outcome available, or does the documented <code>estimated_expiration_price</code> remain an estimate? Please identify the authoritative settlement source and its coverage.</li>
<li>Are historical Deribit instrument-rule and fee-schedule versions available, including the versions effective at the M04 origin? Please identify effective dates, multiplier, minimum size, tick schedule, fee rate/cap, settlement rules, and account-tier dependence. If Tardis does not carry these records, please say so.</li>
<li>Are there Deribit licensor restrictions beyond the published Tardis terms that prohibit or narrow this owner-only use or retention of lawfully acquired data?</li>
</ol>
<p>Please reply in writing, identify the applicable contracting entity and terms versions, and state any retention/deletion conditions. Please distinguish confirmed product/date coverage from general schema documentation.</p>
<p>Regards,<br>OV1 owner</p>
```

## Deribit

- **To:** `info@deribit.com`
- **Subject:** `Written clarification request: private research use of Tardis Deribit BTC_USDC history`
- **Sent:** `2026-10-29T23:34:09Z`
- **Gmail message ID:** `1a18a038484215df`
- **Verification:** Gmail readback returned the `SENT` label and matching recipient, subject, date, and message body.
- **Attachments:** none.

Exact sent HTML body:

```html
<p>Dear Deribit team,</p>
<p>I am an individual member conducting private, owner-operated quantitative research with historical Deribit BTC_USDC Linear options data obtained from Tardis. The intended use is a single predeclared offline observation using a same-expiry long call/long put pair and related BTC_USDC future/index history. The frozen M04 v1 origin is <code>2026-10-30T00:00:00Z</code> and will not be shifted.</p>
<p>The proposed workflow is local retention and offline processing by my own research code and a hosted AI assistant for task-specific analysis and coding support. No market data or event-level derived records would be shared with another person, no general-purpose model would be trained, and publication or sharing of research outputs would wait for written permission. No data has been acquired and no paid subscription has been purchased. This request seeks written clarification only; it does not request market data, a sample, account data, or account access.</p>
<ol>
<li>Under the applicable Deribit member terms, does the personal-use provision permit this strictly private research using historical Deribit market data obtained through Tardis, including local retention and private hosted-AI processing under the described constraints?</li>
<li>Which non-reconstructive aggregate P/Q research outputs are permitted for that personal use, and would any external sharing or publication require prior written approval?</li>
<li>Do current or historical market-data licensing or third-party-vendor terms require additional permission for Tardis historical BTC_USDC Linear options, matching future/index, order-book depth, settlement, or fee/rule data? Please identify the applicable rights holder and terms/version.</li>
<li>Can you identify the authoritative sources and effective dates for historical BTC_USDC Linear instrument rules, fee schedules, and official final option delivery/settlement records relevant to the fixed origin? If Deribit does not provide or retain these historical records, please say so.</li>
</ol>
<p>Please reply in writing, identify the applicable contracting entity and terms version, and state any retention/deletion conditions or additional approval requirements.</p>
<p>Regards,<br>OV1 owner</p>
```

## Boundaries and remaining gates

- One Gmail search scoped to `from:tardis.dev newer_than:1d` and one scoped to `from:deribit.com newer_than:1d` returned no message IDs at `2026-10-29T23:35:14Z`. No provider reply or written rights confirmation is verified. No repeated polling is planned.
- No market data, public API metadata, sample, account/wallet information, protected M033/OOS content, or order path was accessed.
- The messages do not grant acquisition permission. Written provider rights/coverage confirmation, a separate origin-specific acquisition grant, and admitted executable-market evidence remain separate requirements.
