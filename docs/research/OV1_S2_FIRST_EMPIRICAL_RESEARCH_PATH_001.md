# S2 First Empirical Research Path — Integrated Decision

**Mission:** OV1_S2_FIRST_EMPIRICAL_RESEARCH_PATH_001

**Reviewed:** 2026-10-10

**Starting state:** clean branch task/ov1-001-historical-live-readonly-feasibility at 8e1d6ee321f2e1dbd005cf692da6a3954365812a
**Mission result:** REDIRECT_OR_STOP is recommended for the current complete-source S2 backtest path. No research contract or gate is changed.

## Decision summary

The current evidence does not provide a defensible route to the first eligible complete-S2 strategy backtest. Three independent requirements remain blocking: complete causal market observations at the decision cutoff, an admitted authoritative outcome source, and the separate P*/cost/preregistration prerequisites. Fixing book reconstruction alone cannot close the other two.

An explicitly revised as-observed-by-collector study could support descriptive, collector-conditioned research. It would lose claims about the venue book at cutoff and executable expected value, so it does not meet the stated first-backtest objective. The official instrument-specific settlement endpoint is not an admitted substitute: its event-time index_price is not documented as the official expiry TWAP. A public ticker delivery_price field is another candidate, but expired/archived retrieval and publication semantics are not established.

**Recommended owner decision:** preserve the current S2 scientific contract and stop migration/capture/backtest work under the present sources. Resume only if new authoritative public evidence closes the source requirements, or if the owner explicitly approves a different research target. Do not continue equivalent endpoint substitutions without new source evidence.

## Verified repository state

- Repository: F:/quant/OV1_Adaptive_Volatility_Quant_Engine.
- Starting branch and HEAD matched the reported baseline; the worktree was clean.
- Existing offline options reducer was not rebuilt or retested. Its source and test SHA-256 values match its receipt: source eb44505c4405fea4347746e15e4e00240eb440b428f66d1a67b5ae1c85bc7530; tests 873a4ebebfdeddf49d8f9b2d79a9567e24efd4c33bfbc652726faa6363312e5f. Its prior receipt records 24 focused and 238 combined tests.
- Current research ledger verification is PASS_EMPTY: zero datasets, hypotheses, plans, trials, attempts, and OOS accesses. P* adequacy is NOT_ASSESSED; eligible S2 decision/outcome pairs remain zero.
- No source-admission decision, production code, or readiness gate was changed by this mission. The official pages were read as documentation only; no API method, WebSocket, market capture, or venue-data request was made.

## Dependency chain and minimum cut set

Formal S2 backtest eligibility requires every item below. The source and outcome dependencies are independent; either one alone blocks admission.

| Dependency | Current classification | Evidence and consequence |
|---|---|---|
| BTC linear USDC option product | VERIFIED product fact | Deribit’s product specification says BTC option contracts represent 1 BTC, are priced and settled in USDC, and use the relevant expiry delivery price. This supports the options-only synthetic prototype, not live stream completeness. |
| Ungrouped option stream mechanics | INFERENCE / retained-review limitation | Prior repository review records a full initial snapshot, later action deltas, and the exact predecessor rule. The review receipt has null source-body hashes for the ungrouped and options pages, so those bytes cannot be independently replayed from that receipt. The existing reducer’s behavior is verified engineering; it is not venue-source admission. |
| Exact predecessor and recovery behavior | VERIFIED engineering; source scope limited | The offline reducer checks exact predecessor equality and starts a new recovery epoch after a snapshot. This detects observed interior gaps; it cannot prove delivery of a final message that never arrives. |
| Matched BTC_USDC expiry future | VERIFIED project requirement | The current S2 profile requires the metadata-matched future with exactly the option expiry. Its two-sided midpoint selects the ATM-forward strike. Excluding it is not established as complete S2. |
| Future order amount unit | Product fact VERIFIED; exact ungrouped stream unit UNKNOWN | Current linear-futures product documentation says linear order amounts use the underlying coin; BTC_USDC is BTC-denominated. The retained generic ungrouped review records a conflicting USD statement, but its source body was not retained. Do not convert amounts or treat either source as an exact ungrouped BTC_USDC stream guarantee. |
| Future size consumer | VERIFIED current-code trace; price-only fit is an INFERENCE | S2 uses the future midpoint to choose the strike and does not use future size in the option-leg walk or current stress-book set. However, current profile validation requires positive amounts and the shared normalized level type labels amounts BTC. A price-only opaque-amount interface is not current behavior and needs owner approval and implementation. |
| Finite-cutoff source completeness | UNKNOWN | No official terminal watermark or heartbeat guarantee establishes that the final pre-cutoff delta has arrived. Freshness, empty local queues, elapsed waiting, and local sealing do not prove venue completeness. |
| Full-depth resource feasibility | UNKNOWN | Existing caps are rejection ceilings, not venue maximum-depth or worst-case payload guarantees, throughput measurements, or resource benchmarks. No benchmark is claimed. |
| Outcome source | BLOCKED | The existing single-response rule is conditionally supported, but the retained historical BTC_USDC series has 1,672 rows against the documented 1,000-row response limit. Its multi-page set remains atomicity-unproven. Alternative endpoint candidates are not admitted below. |
| P*, execution cost, and preregistration | BLOCKED / NOT ASSESSED | There are zero eligible S2 pairs; P* adequacy is not assessed; K_cost, numeric H/J/K, and LOOK_VECTOR remain unresolved; candidate policy and formal schedule are not frozen. The cost contract defines deterministic and public-price scenarios but does not validate actual fills or executable EV. |
| Formal research/backtest gate | BLOCKED | The readiness matrix keeps D-04 and the required D-05/D-07/D-09–D-12 gates blocked, and F-01–F-09 blocked. A source or reducer change does not waive these independent gates. |

The minimum cut is therefore: (1) admitted decision-time option and exact-future evidence with a permitted cutoff interpretation and demonstrated bounded resource use; AND (2) an authoritative, causally available expiry outcome; AND (3) sufficient strict-prior P*, supported cost bounds, frozen candidate/schedule, and the required D/F gates. No item can be inferred from deterministic reducer tests.

## Cutoff policy alternative: as observed by the collector

A new versioned collector-conditioned target could be scientifically coherent for descriptive research if the owner deliberately changes the estimand. It must preserve event, receive, ingest, durable-write, and strategy-availability times separately; admit only information durably available by the decision; retain a schedule-level opportunity denominator and every failed attempt; preserve the received predecessor chain; freeze the received view at cutoff; and prohibit later messages from repairing earlier decisions.

This policy cannot establish the venue book at cutoff. For example, a cancellation immediately before cutoff can be delayed until after cutoff, leaving a fresh, uncrossed, predecessor-consistent local view that never existed at the venue cutoff. A final delta can be lost with no later message, so every received predecessor can match while the terminal view is incomplete. A hidden future-price update can change the selected ATM-forward strike. Cap/backlog rejection may be more common in volatile periods, creating informative missingness. Post-cutoff messages may diagnose the uncertainty but must not be used to revise the earlier decision.

Defensible claims under such a separately approved target would be limited to deterministic replay of the retained received chain, decisions based on durable collector information, received-view midpoint/visible-depth calculations, and collector-conditioned descriptive outcome associations after outcome authority and research governance pass. It would not support claims of true venue state, complete source coverage, true ATM at the venue cutoff, guaranteed depth, actual fills, bounded execution error, unconditional opportunity-population performance, or executable expected value. A surcharge does not bound omitted depth or unseen price movement without further assumptions.

This is a proposal only. The existing contract and reducer remain unchanged, and a local cutoff pass remains terminal-completeness UNKNOWN and strategy-ineligible.

## Exact matched-future price-only assessment

Current S2 strike selection consumes the exact future’s bid/ask midpoint. The current S2 cost evidence type carries future prices, identity, expiry, and causal lineage, with no amount/depth fields; future size is not part of the selected option-leg walk or stress set. A versioned interface that keeps amount tokens opaque and exposes only the midpoint could avoid an unsupported amount conversion for that consumer.

That compatibility is only a design inference. Current validation and normalization still require an amount and hard-code BTC as its unit. A future reducer must still process snapshot/delta level presence and exact identity/expiry, preserve the raw amount tokens, check exact predecessors, causal availability, cutoff, replay lineage, and existing resource caps, and fail closed on malformed or ambiguous state. It may not assume USD-to-BTC conversion. Even after owner approval and offline implementation, it would not prove source cutoff completeness or full-depth feasibility and would not admit S2 capture.

## Outcome-source alternatives

| Source | Officially documented | Unknown or blocking | Verdict |
|---|---|---|---|
| public/get_delivery_prices | Historical delivery prices; btc_usdc is a supported index; rows expose event date and delivery_price; pagination uses offset/count with count at most 1,000. | No exact-date filter, stable cross-page snapshot, revision policy, or publication-time guarantee. The prior retained total is 1,672; it was not queried again. | Single response remains conditionally supported under the existing exact-count/hash/integrity rule. Multi-page outcome, return-pair, and P* admission remain BLOCKED. |
| public/get_last_settlements_by_instrument | Accepts an exact instrument name and delivery event type; delivery is described as a one-time expiry event that closes the remaining position at the delivery price. The schema defines index_price as the underlying index price at event time. | No field is explicitly defined as the official 07:30–08:00 BTC_USDC delivery TWAP. The endpoint exposes pagination and does not document revision, cross-page atomicity, publication time, or historical availability. Event time is not availability time. | Event diagnostics only. Equivalence to the required TWAP is UNKNOWN and the current outcome contract does not accept this type. |
| public/ticker delivery_price | A response field called delivery_price is documented as the instrument’s settlement price when state=closed; the endpoint is described as current ticker data. | The method does not promise retrieval for delivered/archived instruments or historical retention. The same docs use delivered/archivized lifecycle states, while the delivery_price field condition refers to closed. Causal publication, revisions, and eligible archived retrieval are not established. | Candidate only; not an admitted outcome source. |
| public/get_instrument | Supports lookup of expired or archivized instrument metadata. | It returns instrument metadata, not the official outcome price; its documentation does not guarantee ticker or settlement-record availability for that instrument. | Not an outcome source. |

The current repository outcome type and physical return-pair builder require the existing hash-bound OfficialDeliveryPriceOutcome issued through the btc_usdc delivery-price authority. The settlement endpoint and ticker have no corresponding admitted outcome adapter or minting authority. Do not silently substitute event-time index_price or estimate delivery_price from another field.

Official references reviewed on 2026-10-10: [Linear USDC Options](https://support.deribit.com/hc/en-us/articles/31424932728093-Linear-USDC-Options), [Linear Futures](https://support.deribit.com/hc/en-us/articles/31424954805405-Linear-Futures), [Settlement](https://support.deribit.com/hc/en-us/articles/29734325712413-Settlement), [public/get_delivery_prices](https://docs.deribit.com/api-reference/market-data/public-get_delivery_prices), [public/get_last_settlements_by_instrument](https://docs.deribit.com/api-reference/market-data/public-get_last_settlements_by_instrument), [public/ticker](https://docs.deribit.com/api-reference/market-data/public-ticker), and [public/get_instrument](https://docs.deribit.com/api-reference/market-data/public-get_instrument). These were documentation reads only.

## Path comparison

| Path | Scientific validity and economic relevance | Exact blockers and owner decision | Effort, risks, reversibility, progress |
|---|---|---|---|
| A — preserve original S2 contract | Best fit for the intended complete-source, executable-economics question if all evidence gates eventually pass. It is not eligible today. | Needs admissible option/future stream semantics, finite-cutoff completeness or a permitted interpretation, bounded full-depth evidence, future consumer/unit policy, an admitted outcome source, cost/P*/preregistration inputs, and D/F gates. No contract relaxation. | Requires source evidence, later engineering and separately authorized prospective evidence. The contract is reversible by owner decision; progress is blocked until source facts change. This is the recommended scientific posture, paired with stopping the current migration attempt. |
| B — revised as-observed target | Can support a collector-conditioned descriptive study under a frozen schedule, availability, exclusion, and missingness policy. It cannot support true venue-cutoff or executable-EV claims. | Requires explicit owner approval of a new estimand and, separately, future price-only opaque-amount policy if the exact future is used. Outcome authority, P*, cost, preregistration, capture gates, and separate capture authorization remain. | Requires a new versioned contract and offline synthetic proof, then prospective observations only after gates and owner authorization. Selection bias and undetectable terminal omissions remain. Keeping it as a separate version is reversible. It does not produce the requested executable-economics backtest. |
| C — alternative source/narrower target | Could be comparable only if official evidence proves exact outcome identity and causal availability. No reviewed alternative currently meets that test. REST order-book point reads do not supply historical full-depth states or the required stream/stress observations. | Instrument-specific index_price/TWAP equivalence and archived ticker delivery_price access are unproven; the market cutoff/resource blockers remain regardless. Do not adopt or implement a source adapter. | A source adapter would be small only after authority exists; implementing now would encode an unproven interpretation. No reliable progress toward eligibility today. |

## Owner decision request

Choose one:

1. **Approve REDIRECT/STOP for the current complete-source S2 backtest path (recommended).** Keep the original research contract and every blocked gate unchanged. Do not pursue equivalent endpoint substitutions or source integration until new official evidence establishes the needed facts.
2. **Approve a different, collector-conditioned descriptive research target.** This changes the estimand and explicitly gives up venue-complete cutoff and executable-EV claims. It still does not authorize capture or a strategy trial. A new versioned contract and a separate capture authorization would be required.
3. **Request another specific path.** State the exact research claim and source evidence that should support it. The current instrument-specific settlement and ticker candidates are not admitted.

## Smallest implementation milestone after approval

If and only if the owner explicitly selects Path B and separately authorizes the opaque-amount future representation, the next code task should be one offline synthetic-only implementation of a new versioned collector-observed S2 contract. It should record scheduled opportunities and every exclusion; bind immutable raw hashes and the separate causal clocks; enforce exact received-chain predecessor checks and existing caps; freeze the collector view at cutoff while retaining terminal completeness as UNKNOWN; reject retrospective repair from later messages; and report only collector-conditioned outputs. Add deterministic tests for a delayed terminal cancellation, a lost final delta, a future-price/strike change, cap/backlog rejection, and late-message non-repair.

That task must not add capture/network entrypoints, mint official outcomes or P*, register a trial, access locked OOS, change the current S2 contract, or promote any gate. After the offline milestone, source/outcome authority, resource evidence, D/F gates, and a separate owner capture authorization would still be required before prospective data. The first eligible strategy backtest would still require its own frozen preregistration and non-locked validation authorization.

For Path A, no source-admission code task is currently justified: the external finite-cutoff guarantee and admitted outcome source cannot be created by local deterministic engineering. Wait for new authoritative evidence or redirect the data program.

## Verification and limits

- Repository preflight: PASS. Research ledger: PASS_EMPTY.
- Reducer completion: verified by matching existing receipt hashes only. No reducer tests were rerun; no code changed.
- No new tests were needed to decide source equivalence. The delayed/lost-message counterexamples were independently challenged by a read-only critic; the downstream future consumer was independently traced; outcome-source authority was independently audited.
- Independent reviews were read-only: causal/cutoff challenge, exact-future downstream-consumer trace, and official outcome-source authority audit. Their findings are integrated above; no reviewer changed files or gates.
- No Support contact, API/data endpoint request, WebSocket, capture, source switch, strategy trial/backtest, locked-OOS access, order, or trading occurred. No resource benchmark was run or invented. Existing hard caps and all gate states remain unchanged.
- The 1,672-record total is retained historical repository evidence, not a fresh query in this mission. Prior generic ungrouped source-page bodies were not retained with hashes; this limitation is preserved.
