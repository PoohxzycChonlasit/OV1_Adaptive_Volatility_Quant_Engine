# Empirical Physical-versus-Implied Evidence Path Decision

- **Mission:** `OV1_S2_FIRST_EMPIRICAL_RESEARCH_PATH_001`
- **Decision context:** The owner redirected the current complete-source S2 backtest path on 2026-10-10.
- **Repository observed:** branch `task/ov1-001-historical-live-readonly-feasibility`, HEAD `5e980f26c62b221faa6d1f6a037206623039c1e1`. The mission reported `8e1d6ee321f2e1dbd005cf692da6a3954365812a`; the repository HEAD does not match that report.
- **Verdict:** `S2_BACKTEST_PATH_FROZEN`; `OV1_ACTIVE`; no alternate source is admitted. The narrowest candidate among the official Deribit source methods reviewed is a 30-day implied-volatility-proxy versus subsequent realized-index-volatility diagnostic. It remains a qualification candidate, not an authorized study, strategy, or executable-EV estimate.

## Owner decision and scope

The owner approved freezing the current complete-source S2 backtest path under its existing source limitations, while keeping the OV1 project active. Preserve existing code, tests, contracts, failed attempts, and negative evidence. Do not promote the collector-observed descriptive target to executable expected value. This decision does not authorize market capture, source migration, contract relaxation, strategy trials, locked-OOS access, or live trading.

This package identifies a narrower possible empirical line of inquiry for the core physical-versus-implied volatility hypothesis. It does not change the S2 contract or any readiness gate. The current mission also prohibited public/private API connections and data acquisition, so no endpoint was called and no market data was fetched. Published documentation was reviewed only.

## Verified repository and research state

- Actual checkout is branch `task/ov1-001-historical-live-readonly-feasibility` at `5e980f26c62b221faa6d1f6a037206623039c1e1`, 106 commits ahead of its configured upstream and zero behind at inspection. This differs from the mission's reported HEAD. The worktree already contained in-progress edits to `HANDOFF.md`, `PROJECT_STATUS.md`, and the evidence receipt; those edits were retained and integrated.
- Repository preflight passed. The research ledger returned `PASS_EMPTY`: zero datasets, events, hypotheses, plans, statistical trials, attempts, OOS locks, and OOS accesses. Ledger rollback protection is unavailable because there is no external anchor; this is preserved as a trust limitation.
- The offline ungrouped options reducer was previously implemented and tested under synthetic fixtures. This mission checked the existing decision and receipt; it did not rebuild the reducer or rerun its test suite.
- No DVOL/index dataset, DVOL adapter, registered hypothesis, or research trial was found in the reviewed repository paths. No formal backtest, strategy trial, capture, endpoint call, source switch, or gate promotion occurred in this mission.
- The complete-source S2 path remains blocked by independent market-source, finite-cutoff, resource, outcome, and research-governance dependencies. The owner has frozen that path for now; this is not a project termination.

## S2 dependency map and minimum blocking set

The complete S2 causal chain remains:

`market source → full-depth book reconstruction → decision-time availability → matched-future ATM-forward selection → executable option pricing and costs → official expiry outcome → physical P* → preregistered candidate → eligible validation backtest`.

The present blockers are independent. A first eligible S2 strategy backtest would require all of the following to be resolved; none is resolved by the options reducer alone:

1. **Admitted source and cutoff:** exact metadata-matched BTC_USDC expiry-future semantics, validated finite-cutoff completeness, and source identity/continuity for the options and future books.
2. **Resource feasibility:** credible worst-case full-depth payload and processing/storage feasibility within existing hard caps. The caps are rejection ceilings, not measured feasibility.
3. **Admitted outcome:** an authoritative, replayable official delivery-price series or an authoritative alternative. Multi-page atomicity for the existing 1,672-row series is still unproven against the documented 1,000-record single-response ceiling.
4. **Physical forecast and study governance:** adequate causal P* evidence, candidate/estimand freeze, preregistration, and authorized split/validation controls.

These form a conjunctive blocker set: closing only the book-reducer engineering item cannot make a backtest eligible. The outcome atomicity issue is a separate dependency; it is not repaired by changing order-book handling and does not automatically block a separate index-return volatility diagnostic.

## Evidence classifications

`VERIFIED` means supported directly by the reviewed official documentation, current repository code/contracts, or retained evidence. `INFERENCE` means a bounded conclusion derived from those facts. `CONTRADICTED` means the claim conflicts with current evidence. `UNKNOWN` means the evidence does not establish the claim. Owner decisions are identified separately from source facts.

| Claim | Classification | Evidence and limit |
|---|---|---|
| Deribit publishes a DVOL methodology for a smoothed, approximately 30-day implied-volatility index. The method uses options around that horizon, with depth/trade/mark fallbacks, variance interpolation, and smoothing; methodology parameters may change. | `VERIFIED` | [DVOL methodology](https://insights.deribit.com/exchange-updates/dvol-deribit-implied-volatility-index/). This is a published implied-volatility proxy, not a direct observation of the risk-neutral expected realized variance or a complete Q distribution. |
| A documented historical volatility-index method accepts currency and time bounds and returns timestamped OHLC candles with a continuation field and listed resolutions. | `VERIFIED` | [public/get_volatility_index_data](https://docs.deribit.com/api-reference/market-data/public-get_volatility-index-data). The page does not establish retention, point-in-time publication, historical vintage, revision policy, gap behavior, or complete archive coverage. Its prose and request schema use inconsistent parameter names (`vix_resolution` versus `resolution`). |
| The historical DVOL series maps exactly to BTC linear USDC options and the BTC_USDC index for every candidate date. | `UNKNOWN` | Linear USDC options documentation identifies BTC_USDC as their index, but the reviewed DVOL method does not bind each historical DVOL point to that precise product/index universe across time. See [Linear USDC Options](https://support.deribit.com/hc/en-us/articles/31424932728093-Linear-USDC-Options). |
| A documented BTC_USDC index chart history method exists and returns timestamped average index prices. | `VERIFIED` | [public/get_index_chart_data](https://docs.deribit.com/api-reference/market-data/public-get-index-chart-data) lists `btc_usdc` and finite ranges including one year. It does not establish arbitrary range pagination, cadence, completeness, revisions, publication time, or full usable coverage. The `all` range is not a bounded qualification request. |
| DVOL history and BTC_USDC index history are a plausible basis for a narrower variance-calibration diagnostic. | `INFERENCE` | Together the documented methods expose an implied-volatility proxy and an index series. Exact source identity, causal availability, historical vintage, complete usable overlap, estimator choice, and sample adequacy remain unknown. This is not an admitted research dataset. |
| This diagnostic would test the full OV1 physical-versus-risk-neutral distribution hypothesis, current short horizon, or executable expected value. | `CONTRADICTED` | DVOL is one smoothed 30-day volatility proxy. It does not give the full Q distribution or establish executable option entry/exit economics. The canonical initial strategy horizon is intraday to approximately seven days. Canonical Volume II §16 lists a DVOL-only baseline “where available”; that is not source admission or horizon approval. |
| The official historical-volatility method supplies a defined, comparable physical-volatility estimator. | `UNKNOWN` | [public/get_historical_volatility](https://docs.deribit.com/api-reference/market-data/public-get-historical-volatility) returns historical timestamp/value observations but the reviewed documentation does not specify the lookback, horizon, estimator, or exact source mapping needed here. It cannot be assumed to be the physical baseline. |
| Mark-price history can replace executable quotes or cover all required option instruments. | `CONTRADICTED` | [public/get_mark_price_history](https://docs.deribit.com/api-reference/market-data/public-get-mark-price-history) covers only a subset participating in volatility-index calculations and can return empty results for other instruments. Marks are not executable quotes. |
| The generic ungrouped book documentation describes a full-depth initial snapshot, action-based amount updates, change IDs, and exact `prev_change_id` predecessor checking. | `VERIFIED` as generic documented mechanics; `UNKNOWN` as complete S2 source admission | [Ungrouped order-book channel](https://docs.deribit.com/subscriptions/orderbook/bookinstrument_nameinterval) and [notifications](https://docs.deribit.com/articles/notifications). The rule is equality with the previously accepted `change_id`, not an assumed consecutive integer. A fresh recovery snapshot creates a new local epoch; it cannot restore missing prior history. |
| The venue provides a terminal watermark or heartbeat proving that no final book update is still in flight at a finite cutoff. | `UNKNOWN` | Reviewed notification/book documentation describes snapshots, ordered changes, and reconnect recovery, but no finite-cutoff terminal-delivery guarantee. Local queue emptiness, freshness, waiting, or successful replay is not such a guarantee. |
| Full-depth resource use fits the existing caps. | `UNKNOWN` | Documentation says full depth and no depth limit, without a retained maximum payload/depth bound. Repository caps reject over-budget inputs; no worst-case benchmark or capacity proof was produced. No benchmark measurement is invented here. |
| Linear BTC_USDC expiry-future product amount units are BTC, while the generic ungrouped-book page says futures amounts are USD. | `CONTRADICTED` at the document level; instrument/channel-specific unit `UNKNOWN` | [Linear Futures](https://support.deribit.com/hc/en-us/articles/31424954805405-Linear-Futures) states BTC_USDC future amount is underlying BTC and documents a 0.0001 BTC contract size; the generic ungrouped channel's unit text conflicts. No conversion or channel-specific resolution is supported. |
| The current S2 consumer uses future midpoint for strike selection but does not use future depth for option-leg execution economics. | `VERIFIED` from code trace | `src/ov1/execution/s2_capture_profile.py` selects the exact expiry future and midpoint for ATM-forward selection; `src/ov1/execution/s2_cost_evaluator.py` computes option-leg book walks and stress. The current profile/normalizer nevertheless requires positive future size with a BTC label. Therefore price-only consumption is a possible future policy, not current contract compatibility. |
| A future price-only projection would by itself admit the S2 source. | `CONTRADICTED` | It would still require a separate owner-approved contract/code change and would not solve predecessor continuity, terminal cutoff completeness, full-depth resource feasibility, or the independent outcome blocker. The current owner decision does not authorize source migration or contract relaxation. |
| Settlement-record `index_price` is the exact BTC_USDC delivery TWAP outcome. | `CONTRADICTED` as an equivalence claim | [Settlement records](https://docs.deribit.com/api-reference/market-data/public-get-last-settlements-by-instrument) describe `index_price` as an underlying index price at event time. [Settlement documentation](https://support.deribit.com/hc/en-us/articles/29734325712413-Settlement) describes BTC/USDC delivery as a 30-minute TWAP. No reviewed source equates that event-time index field to the expiry delivery TWAP. |
| The delivery-price endpoint supports pagination and the present 1,672-row page set is atomic across requests. | Pagination `VERIFIED`; multi-page atomicity `UNKNOWN` | [public/get_delivery_prices](https://docs.deribit.com/api-reference/market-data/public-get-delivery-prices) documents a maximum count of 1,000 and no reviewed snapshot token or cross-request revision/atomicity guarantee. The existing receipt preserves the historical 1,672 count; it was not re-queried in this mission. |
| A ticker's delivery-price field is an already-admitted historical outcome alternative. | `UNKNOWN` | The reviewed public ticker schema has a `delivery_price` field for closed-state instruments, but archived-instrument availability, retention, revisions, and exact outcome-source contract have not been established. It is not an admitted substitute. |

## Collector-observed target: policy critique only, not adopted

The collector-observed proposal is not a substitute for source-complete cutoff truth or executable expected value. The following counterexamples are logical failure cases, not claims that these events were observed on Deribit:

1. The local book is valid and fresh at cutoff minus 60 ms; a cancellation occurs at cutoff minus 20 ms but is delivered after cutoff. The received chain has no gap, yet the local state is not the venue state at cutoff.
2. A final notification is permanently lost and no later notification arrives. Every observed predecessor link can still be valid, so a local replay cannot detect the missing terminal change.
3. A future midpoint of 100 selects one ATM-forward strike; an unseen change to 106 could select another. A post-cutoff snapshot cannot make the earlier decision causal.
4. High message load can create more delay, missingness, and cap failures. Excluding those periods can select quiet market conditions and bias the observed opportunity population.
5. Received option trades/books cannot prove they include the worst stress period or all displayed liquidity; fixed surcharges cannot bound unknown missing cancellations, fills, or impact.

If a separately approved collector-conditioned descriptive study were ever considered, it could support only conditional claims such as exact replay of records actually received, observed predecessor continuity, local durable-availability ordering, and received-view midpoint/quantity-walk statistics under the named collector protocol. It could not support claims of complete venue state at cutoff, true venue ATM selection, guaranteed displayed depth/executability, complete stress coverage, fill probability, executable EV, an unconditional opportunity population, or ignorable/bounded missingness. The owner's current decision explicitly rejects using this target as validated executable EV. No such contract was adopted or implemented.

## Future price-only assessment

The exact metadata-matched BTC_USDC expiry future is part of the current S2 profile. The code trace verifies that the midpoint drives ATM-forward strike selection and that current option economics consume option books. Future displayed amounts do not enter the current option-leg cost walk. However, current profile validation and normalization require positive future amounts labelled in BTC, while official generic channel and product-level amount descriptions conflict. Treating the amount as opaque would require a versioned representation and source-contract change. It remains unavailable under the present owner decision.

Even after a future price-only policy were separately approved, it would not establish source admission: exact identity and predecessor checks, causal availability, terminal cutoff completeness, and bounded full-depth resources still apply. No future adapter was implemented or activated.

## Outcome-source alternatives

- **`public/get_delivery_prices`:** remains the repository's supported exact outcome source for a single response only when the exact total is no more than 1,000 and all existing raw/cardinality/integrity checks pass. The retained 1,672-row history needs multiple requests, whose atomicity is undocumented. Keep it blocked.
- **Settlement records:** the event's `index_price` is not documented as the 30-minute expiry delivery TWAP. Do not substitute it.
- **Closed-instrument ticker:** `delivery_price` looks semantically closer, but historical instrument availability, retention, revision behavior, and replay provenance are unknown. Do not substitute it.
- **Current order-book snapshots, candles, and marks:** they do not reconstruct a causal historical full-depth decision book or the separate official delivery outcome.

No reviewed outcome alternative removes the multi-page atomicity blocker. This blocker remains independent of any separate index-return volatility diagnostic.

## Path comparison

| Path | Scientific scope and relevance | Exact blockers and owner decisions | Effort, data, risk, and reversibility | Result |
|---|---|---|---|---|
| **A. Preserve complete-source S2** | Closest to the original short-horizon P/Q and executable-economics strategy question. | Future amount-channel semantics or a separate approved price-only contract; finite-cutoff terminal completeness; full-depth resource feasibility; outcome page-set authority; adequate P*, frozen candidate, and preregistered validation. Owner has frozen this path. | Requires source guarantees/evidence plus outcome and research work. Existing code/contracts/evidence remain intact and the freeze is reversible on new independent evidence and owner direction. | `FROZEN / NOT BACKTEST-ELIGIBLE`. Do not reopen without genuinely new source or outcome evidence. |
| **B. Adopt collector-observed descriptive target** | Can answer conditional questions about the collector's received view, not complete venue state or executable EV. | Would require a contract/policy revision, explicit assumptions about missingness/latency, and compensating controls. It still cannot identify terminal hidden changes from local observations. The owner explicitly said not to substitute it for executable EV. | Could appear engineering-light, but loses venue-cutoff, execution, and population claims; selection bias is not bounded by local freshness/queue checks. Reversible as policy, but the lost scientific claims cannot be recovered from the same partial observations. | `NOT ADOPTED`; not a backtest path. |
| **C. Narrow 30-day DVOL versus BTC_USDC realized-volatility diagnostic** | Could examine calibration of a published implied-volatility proxy against subsequent realized index volatility. It is a variance-level diagnostic only, not a full P/Q distribution comparison, the initial ~7-day strategy horizon, or executable EV. | Exact historical DVOL/product/index mapping, point-in-time availability/vintage, revision/methodology history, index-series cadence/completeness, data-use terms, sample adequacy, and a separate owner-approved estimand/horizon/preregistration. Current mission did not authorize data queries. | This is the narrowest source-qualified candidate among the official Deribit methods reviewed, not a claim about all vendors. The documented endpoints make it plausibly accessible, but their published presence does not prove useful archive coverage or causal history. A finite non-statistical qualification is reversible and should stop if identity/vintage fails. | `CANDIDATE ONLY / NOT ADMITTED`. Best next qualification route if the owner authorizes it or supplies a qualified archive. |

Other reviewed candidates do not currently improve this decision: Deribit's generic historical-volatility endpoint lacks the estimator detail needed to identify P; mark history is sparse/subset and non-executable; a vendor archive may exist but no candidate or provenance is present in this repository and none was qualified. These findings do not prove that no alternative provider exists.

## Recommended owner action and exact next milestone

**Recommendation:** keep Path A frozen, keep Path B rejected, and authorize only one bounded source-qualification task for Path C if a separate 30-day variance-calibration diagnostic is acceptable as a distinct research target. Do not call it the S2 strategy, a full P/Q test, or executable-EV evidence.

The next task should be `OV1_PQ_HISTORICAL_SOURCE_QUALIFICATION_001`, and may begin only after separate owner authorization. Its scope should be:

1. Qualify the named official historical methods for DVOL history and `btc_usdc` index history, or assess an owner-provided immutable archive with equivalent provenance.
2. If endpoint access is explicitly authorized, use a finite owner-selected date range and existing hard byte/record caps; retain raw responses and hashes. Report only identity, documented semantics, returned coverage/cadence/gaps, and reproducibility. Do not calculate or score forecast performance.
3. Stop if source identity/index mapping, point-in-time availability/vintage, or permissible use cannot be established to the standard selected for the estimand. A sample query can show observed response coverage; it cannot prove source-wide revision or publication guarantees.
4. Do not access locked OOS, register/run a trial, tune a model, test a strategy, change S2 contracts, capture market data, or promote a gate.

**Smallest later implementation milestone, only if qualification passes and the owner separately approves the research contract:** build a deterministic offline transform that aligns admitted DVOL issue-time observations with a frozen, explicitly defined next-30-day BTC_USDC realized-variance target, with synthetic fixtures for timestamp/gap/vintage failure cases. Freeze the estimand, sampling, annualization, overlap treatment, simple physical baseline, and validation split before any performance calculation. This milestone is not authorized now and is not a strategy backtest.

### Explicit decision choices

1. **Approve Path C source qualification** with the bounds and stop conditions above. This authorizes no strategy trial or S2 source change; any endpoint query still requires explicit permission in that task.
2. **Provide/select a point-in-time, immutable, licensed historical source** with product/index identity, availability/vintage, revision lineage, and methodology versioning, then authorize offline qualification.
3. **Decline Path C for now.** Keep OV1 active and S2 frozen; do not start another generic source review or claim empirical validation.

The recommended choice is **Option 1**, conditional on treating it as source qualification only. If the necessary publication/vintage properties are unavailable, stop and use Option 2 or 3 rather than weakening the claim.

## Evidence and limitations

The machine-readable receipt is `evidence/OV1-001/OV1_PQ_EMPIRICAL_PATH_REDIRECT_001_EVIDENCE_RECEIPT.json`. The decision also relies on current canonical thesis/mathematics, current S2 contracts and source-admission decision, the offline reducer receipt, and the retained delivery-page-set atomicity receipt. Repository checks for this mission were bounded to preflight and an empty research-ledger verification; no code changed, so no tests were rerun. The prior synthetic reducer verification was not rebuilt or upgraded here.

No live source behavior, market-data coverage, endpoint availability, historical vintage, sample size, resource capacity, strategy performance, alpha, or executable expected value was measured. No probability of success, expected return, calendar timeline, or resource benchmark is asserted. A first eligible empirical strategy backtest remains out of reach until independent source/outcome evidence and formal research gates are resolved.
