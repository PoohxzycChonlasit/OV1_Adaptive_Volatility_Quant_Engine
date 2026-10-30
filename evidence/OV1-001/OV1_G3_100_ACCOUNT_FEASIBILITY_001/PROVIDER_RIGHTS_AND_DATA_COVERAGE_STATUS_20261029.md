# Provider Rights and Data Coverage Status

**Mission:** `OV1_G3_PROVIDER_RIGHTS_AND_DATA_COVERAGE_RESOLUTION_001`
**Updated:** `2026-10-30T00:05:07Z`
**Branch / starting head:** `task/ov1-g3-execution-first-20261029` / `966eb3be4a0e30ccabb6a97823c1a5d79b483487`
**Disposition:** `M04_ORIGIN_MISSED_DATA_BLOCKED`; provider response last verified pending at `2026-10-29T23:35:14Z`

## Provider outreach

Official contact routes were checked on provider-controlled public pages only:

- **Tardis:** the [official Tardis site](https://tardis.dev/) has a Contact Us form and lists `contact@tardis.dev` and `help@tardis.dev` in its footer. Use the form or `contact@tardis.dev` for the written rights and coverage questions.
- **Deribit:** the [Deribit FZE membership terms](https://support.deribit.com/hc/en-us/articles/25944532191645-Deribit-Exchange-Membership-Terms-Deribit-FZE) identify `info@deribit.com` in clause 38.4 for questions about the agreement. The [official support Contact Us page](https://support.deribit.com/hc/en-us/articles/27729880883357-Contact-Us) links to its Zendesk request form for written support tickets. Use `info@deribit.com` for the contractual-rights clarification; a support ticket is the documented alternative route.

After the owner explicitly authorized both non-sensitive inquiries, the messages were sent through the verified official channels: Tardis at `2026-10-29T23:34:03Z` and Deribit at `2026-10-29T23:34:09Z`. Gmail readback confirmed each message carries the `SENT` label. A single Gmail search scoped to messages from `tardis.dev` and `deribit.com` in the last day returned no messages at `2026-10-29T23:35:14Z`; no provider response or written rights confirmation is verified. Exact recipients, subjects, message IDs, and sent bodies are preserved in [PROVIDER_OUTREACH_SENT_RECEIPT_20261029.md](PROVIDER_OUTREACH_SENT_RECEIPT_20261029.md). The send authorization covers these inquiries only; it does not authorize data acquisition, account access, or market-data requests. Provider response status is `PROVIDER_RESPONSE_PENDING`; separate acquisition authorization and actual dataset coverage remain unresolved. No repeated polling is planned.

The existing consolidated [M03 clarification package](M03_CLARIFICATION_REQUEST_DRAFT.md) was reused and tightened to ask about private research use, local retention, hosted-AI processing, upstream Deribit licensing, exact BTC_USDC Linear coverage, executable quote/depth evidence, matching future/index history, final settlement records, and historical instrument/fee-rule versions. The two tailored messages contain no credentials, account identifiers, or market data.

## Rights and coverage determination

No new rights evidence was received. The prior M03 public-terms review remains a conditional interpretation, not provider confirmation. Written confirmation is still missing for:

- the exact individual/private-research use, local retention after subscription, and hosted-AI workflow;
- Deribit’s upstream/licensor treatment of Tardis historical BTC_USDC Linear data and any additional approval requirement;
- exact BTC_USDC Linear instrument IDs, date range, options-chain and quote coverage, executable bid/ask and displayed sizes, reconstructible depth, timestamps, sequence/gap limitations, and product-specific data gaps;
- matching expiry future/forward and 365-day causal BTC_USDC index-history coverage, including exact start/end times and gaps;
- official final settlement/delivery evidence, distinguished from an estimated expiration value; and
- historical instrument and fee-rule versions effective at the frozen observation time.

Schema descriptions and contact-page content do not establish dataset availability. No market-data request, public API metadata query, sample inspection, purchase, account/wallet access, or protected M033/OOS access occurred. Dataset coverage therefore remains **UNKNOWN / NOT ADMITTED**.

## Frozen M04 time disposition

At the `2026-10-29T23:35:14Z` check, the fixed M04 v1 origin `2026-10-30T00:00:00Z` was still 24 minutes, 46 seconds in the future. No valid origin-specific acquisition authorization or admitted observation exists, and M04 did not run. Keep the origin and M04 v1 unchanged. If the origin passes without a valid authorized observation, record `M04_ORIGIN_MISSED_DATA_BLOCKED`; do not backfill or describe a retrospective sample as prospective.

## Final post-origin disposition — 2026-10-30

At `2026-10-30T00:03:49Z`, the fixed origin had passed. The scoped G3 evidence inventory contains no authorized M04 observation receipt or admitted dataset, and the pre-origin admission receipt records that no separate acquisition grant existed and no observation had run. Final status is `M04_ORIGIN_MISSED_DATA_BLOCKED`. M04 v1 and its timestamp remain unchanged; no retrospective backfill or v2 was created. See [M04_FIXED_ORIGIN_FINAL_DISPOSITION_20261030.md](M04_FIXED_ORIGIN_FINAL_DISPOSITION_20261030.md).

Provider response status remains recorded as `PROVIDER_RESPONSE_PENDING` at the last verified check, `2026-10-29T23:35:14Z`. The inbox was not checked again for the final-disposition mission, so later response state is unknown. This dependency remains separate from acquisition authority.

## Product and verification status

- G1 and G2 remain CLOSED for controlled fixtures; G3 remains `DATA_BLOCKED`; G4 remains `NOT AUTHORIZED`.
- Observed market feasibility and executable net EV remain unassessed; Alpha is not established.
- This was a documentation/evidence update. No tests were run. `git diff --check` passed after the draft change.
- The existing accepted USDT runtime and frozen M04 specification were not changed.

## Official channel references

- [Tardis.dev official site](https://tardis.dev/) — Contact Us form and footer contact addresses.
- [Deribit FZE Exchange Membership Terms](https://support.deribit.com/hc/en-us/articles/25944532191645-Deribit-Exchange-Membership-Terms-Deribit-FZE) — clause 38.4 contact route.
- [Deribit Support Contact Us](https://support.deribit.com/hc/en-us/articles/27729880883357-Contact-Us) — official support ticket channel.
