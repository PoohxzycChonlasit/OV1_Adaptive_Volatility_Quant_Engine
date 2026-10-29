# M03 — Tardis Deribit data admission decision

**Status:** `CONDITIONAL_PERSONAL_RESEARCH_TERMS_REVIEWED; M05 DATA_BLOCKED`

Reviewed public documentation and terms only. No raw market data, sample dataset, metadata API, account, or private service was accessed. No purchase or acquisition was made.

## Rights by source

### Tardis contractual rights

The [Tardis Terms of Service](https://docs.tardis.dev/legal/terms-of-service), last modified 2026-10-28, define permitted use to include a customer's internal business, research, educational, or personal purposes. Clause 9.1 allows access, download, viewing, local storage/copying, manipulation, and creation of Derived Data. Clause 9.4 makes the license perpetual for data downloaded in accordance with the agreement during paid, free, sample, or trial access, but remains subject to the terms and licensor restrictions. For an individual customer, the customer is a Customer User. Clauses 9.5 and 9.6 allow AI assistants/agents (including hosted services) and service providers for the permitted use under confidentiality and no-external-training/use limits.

Clause 8 and Schedule 1 also require appropriate data security, restrict access to Customer Users (except as Clause 9 allows), and limit copies to what is reasonably necessary for the permitted use. The actual subscription/customer classification and storage/service-provider setup have not been inspected.

Tardis defines Derived Data narrowly: it must not expose raw/event-level or substantially similar records, be a substitute for the service, or be reasonably reverse-engineered. Clauses 9.2–9.3 restrict external distribution of Data and Manipulated Data; qualifying Derived Data can be published only in the specified research/report/chart forms or with the specified 10-minute minimum aggregation. Clauses 9.4, 9.5, and 10.4 preserve applicable licensor restrictions and can require cessation for affected material.

**Finding:** Tardis's published terms support an individual customer's private internal research, local retention of lawfully obtained data, and use of hosted AI tools for that permitted purpose. They do not themselves resolve Deribit's separate limits. Public release of results is not admitted under this decision because the exchange terms below are narrower/unclear for this intended use.

### Deribit contractual rights

The current public [Deribit FZE Exchange Membership Terms](https://support.deribit.com/hc/en-us/articles/25944532191645-Deribit-Exchange-Membership-Terms-Deribit-FZE), clause 2.10, say market and derived data are for personal use only and prohibit aggregation, resale, publication, forwarding, or other processing except for personal use without prior written approval. Clause 2.15 recognizes third-party data-vendor use but disclaims Deribit's responsibility; it does not grant a data-vendor license.

**Finding:** Owner-only, personal research appears consistent with the plain terms, but this is a conditional reading, not legal advice or a provider confirmation. The exact account contracting entity/accepted terms are unknown; no account was accessed. The treatment of a third-party historical dataset, hosted research agent, derived research output, and any future publication needs confirmation before acquisition or release.

## Documented dataset fields and gaps

| Requirement | Public Tardis documentation | Admission result |
|---|---|---|
| Instrument identity | Deribit options datasets are documented; `symbol` passes through the exchange instrument identifier. Deribit currently documents `BTC_USDC-DDMMMYY-STRIKE-SIDE`. | Schema exists; exact historical BTC_USDC Linear instrument coverage/date is not verified without querying the current metadata endpoint. |
| Exchange and local receipt timestamps | Options chain and quotes schemas include exchange `timestamp` and collector `local_timestamp` in microseconds. | Documented. Use local arrival for causal availability and retain exchange time for event timing/quality checks. |
| Bid/ask and displayed size | Options chain includes bid/ask prices and amounts; `quotes` reconstructs best bid/ask and amounts from L2 changes. | Documented at top of book. Depth replay and data-gap validation still required for any admitted run. |
| Greeks and underlying | Options chain schema includes IV, Greeks, underlying index and underlying price. | Documented at schema level; field validity/product-specific population is untested. |
| Contract specification | Tardis schemas do not replace Deribit's contract rules; multiplier, min quantity, ticks and fee schedule are sourced from Deribit documentation. | Use time-versioned Deribit rules; no current instrument metadata queried. |
| Settlement | Tardis Deribit docs list an `estimated_expiration_price` channel, not a verified final delivery-price/transaction outcome dataset. | Final settlement availability is unverified; no estimated value may be presented as final settlement. |
| Historical fees | No fee-history dataset is documented in the examined Tardis schemas. | Must version fees from Deribit rule pages/change records at each observation time; account discounts remain unknown. |
| Data quality | Tardis documents permanent gaps, no 100% completeness guarantee, independent asynchronous exchange channels, and local-arrival ordering. | Any future observation needs explicit gap, timestamp, sequence, and staleness checks. |

Sources: [Tardis Deribit historical data](https://docs.tardis.dev/historical-data-details/deribit), [CSV data schemas](https://docs.tardis.dev/downloadable-csv-files/data-types), [Tardis data FAQ](https://docs.tardis.dev/faq/data), and the [Deribit Linear USDC contract page](https://support.deribit.com/hc/en-us/articles/31424932728093-Linear-USDC-Options).

## Decision

- **Access/local retention/internal analysis/hosted research tool:** conditionally permitted by Tardis terms for permitted use; Deribit personal-use restriction still applies.
- **Derived outputs:** internal outputs conditionally permitted; external outputs are not admitted because Deribit clause 2.10 and Tardis licensor restrictions are unresolved for the intended data/use chain.
- **Publication/third-party access:** not admitted absent written confirmation from the relevant rights holders.
- **Acquisition:** `BLOCKED`. The mission expressly requires a separate origin-specific acquisition grant. No data download, public API metadata query, or paid access is authorized by the mission grant.
- **M05:** `DATA_BLOCKED` until the exact permitted use and source coverage are confirmed and a separate acquisition authorization covers the exact Tardis Deribit product, time range, channels, and destination.

One consolidated clarification draft is preserved in `M03_CLARIFICATION_REQUEST_DRAFT.md`. It has not been sent.
