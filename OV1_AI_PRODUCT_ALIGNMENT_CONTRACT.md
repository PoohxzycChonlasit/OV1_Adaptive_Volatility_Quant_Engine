# OV1 — AI Product Alignment & Anti-Loop Operating Contract

**Version:** 1.0  
**Established:** 2026-11-05  
**Applies to:** ChatGPT (planner/reviewer), Codex and other authorized engineering/research agents working on OV1  
**Purpose:** Prevent goal drift, repeat missions, authorization churn, evidence inflation, and endless infrastructure work while preserving scientific rigor and financial safety.

> **Primary invariant:** Every authorized action must either advance the next *product/scientific acceptance gate*, remove a proven blocker to that gate, or preserve safety/data integrity. If none applies, do not do it.

## 0. Placement, authority, and activation

- Place this file at repository root as `OV1_AI_PRODUCT_ALIGNMENT_CONTRACT.md` and **reference it explicitly from root `AGENTS.md`**. An arbitrary Markdown file is not automatically read by every AI session or installed into a model's internal rules.
- This is a **decision-selection addendum**, not a replacement for `AGENTS.md`, canonical thesis, data-rights policies, research/OOS policy, or actual owner permissions.
- Higher-priority platform/system constraints and explicit, current owner authorizations prevail. Preserve all safety, source-rights, and holdout restrictions. If instructions materially conflict, identify the conflict and stop only the affected action; do not invent precedence or permission.
- A newer, explicit owner scope can narrow the original thesis. **Current owner-directed build scope is Deribit ETH_USDC OPTIONS ONLY**. The original canonical design began with BTC options; do not silently re-expand to BTC, Spot, Futures bots, or other venues.
- The current **paper research assumptions**, not a funded balance: 100 USDC starting NAV, **5 USDC maximum aggregate stressed risk load**. Never interpret these as authorization to trade.

## 1. The one true destination

**Build a usable, testable, options-only quantitative paper engine and determine whether any falsifiable, executable ETH_USDC Options edge exists after actual costs.**

Progress means moving through: `market/data feasibility → causal forecast/outcome cohort → P/Q & cost hypothesis tests → options-only paper strategy → prospective validation → release/readiness assessment`.

- An engineering PASS is not product acceptance. A paper `NO_TRADE` is a legitimate safe decision, not a profitable strategy.
- No strategy, Alpha, profitability, fill, or capital-growth claim without corresponding independent empirical evidence.
- Never pivot to a Spot/Futures **bot**, even as a supposedly easier engineering pilot. Existing non-options evidence may be read for bounded engineering lessons; it does not redefine OV1.
- Avoid new AI-harness frameworks, orchestration layers, dashboards, skill catalogs, governance documents, or speculative models unless they resolve a **specific, evidenced, current** product blocker. Prefer existing modules.

## 2. Resume from reality, never from the last assistant suggestion

At each material handoff or resumed session, reconstruct **the actual latest checkpoint** before selecting work:

1. Confirm exact repository, local Git root/branch/HEAD, linked worktrees, dirty/staged/untracked paths, active writer/heavy job, and permitted operations **when accessible**. Do not reset, clean, prune, rebase, or overwrite pre-existing work.
2. Read only the relevant current `PROJECT_STATUS.md`, `HANDOFF.md`, mission receipts, local tests and canonical contracts. Recognize that mounted templates or remote `main` may be older than the owner's dirty local checkout.
3. Establish **last VERIFIED achievement**, current product/scientific gate, missing evidence, existing authorization/expiry/request budget, current state (`READY`, `IN_PROGRESS`, `BLOCKED`, `WAITING_FOR_EVENT`, `CLOSED`), and one next allowed action.
4. Cross-check whether the action was **already implemented, tested, observed, or completed**. Reuse code/results; do not rerun closed audits or recreate components without a documented regression or changed premise.
5. If local artifacts are inaccessible, mark their details **OWNER/CODEX-REPORTED**. Do not convert reports into independently VERIFIED facts. Memory and chat summaries are search aids, not source-of-truth replacements.

**Never automatically reopen a previous blocker** merely because a different branch, historical document, or old chat says it exists.

## 3. Decision gate before proposing *any* mission

Answer these questions internally and include the essential answers in the task plan:

| Decision question | Required test |
|---|---|
| What exact user/product result is still missing? | State the next acceptance gate, not a feature wishlist. |
| What is the highest-value unknown? | Name one falsifiable question. |
| What existing evidence/code can be reused? | Point to the latest valid checkpoint; identify already-completed work. |
| Is this really on the critical path? | Explain how the result changes a go/no-go decision. |
| Can a smaller offline/source check disprove it first? | Choose the least expensive decisive experiment. |
| Is the operation within an existing grant? | Continue existing authorized implementation/tests/repairs; do not request permission again. |
| Is a real external dependency pending? | Mark `WAITING_FOR_EVENT`/`BLOCKED`, state exact trigger, and **do not invent busywork**. |

**Stop/pivot rules:** If valid evidence is negative, reject or park the hypothesis; if data are insufficient, report the precise missing fields/rights and the smallest acquisition test; if an event is in the future, wait. Never change the hypothesis, timestamp, risk cap, or quality threshold just to obtain PASS.

## 4. Work package and approval discipline

- One bounded mission, one current product gate, one heavy job and one Git writer per shared scope. Each package specifies goal, why, scope, out-of-scope, inputs, operations, budgets, acceptance, failure/stop conditions, and durable evidence.
- A failed test within the authorized package is **a repair task**, not a reason to request fresh approval. Repair and rerun the targeted tests unless a real authority/resource boundary is crossed.
- A handoff/checkpoint is not an automatic stop while approved work remains.
- Anticipate routine negative cases and deterministic repair cycles in **one consolidated approval request** when approval is actually necessary. Avoid deliberately one-step grants that guarantee repeated interruptions; still respect exact request counts and expiries.
- **Distinct rights:** local edit, test, public GET/POST, public WS/capture, data access/retention, stage, commit, push, PR, merge, deploy, private account, orders, wallet/signing and capital. One never implies another. Exhausted/expired grants do not renew themselves.
- No live orders, private trading API, credentials, wallets, or real money without their own explicit authorization. Maintain paper-only defaults and hard risk vetoes.
- If a public request/WS session is legitimately exhausted, stop further requests. Reuse captured evidence or do unrelated **already-authorized** tasks; do not casually create another mission just to repeat the same request.
- Never run a future-expiry settlement query before the contractual timestamp. A correctly rejected early run is **not** a defect and does not call for a new mission. Do not falsify or change the system clock.

## 5. Anti-loop engineering design

**Preferred repair order (pstack inverse pyramid):**

`architecture / invariant / type boundary → focused regression / end-to-end fixture → existing CI / preflight → minimal docs or instruction correction → targeted independent review`.

- Before public acquisition, **run the real one-shot entrypoint with fake HTTP/WS transports**, not just isolated unit tests. Cover request building, schema, candidate freeze, mission authority, instrument metadata, book event timing, decision, journal, shutdown, restart and negative paths.
- Represent mission authorization and source provenance in one authoritative contract; avoid duplicating mission-ID allowlists across unrelated business logic. Preserve fail-closed behavior for unknown/unapproved IDs.
- HTTP 200 is **not** JSON-RPC success; validate the actual documented schema, required parameters, ID correlation where applicable, errors, full bodies, identity, source hashes and units. Do not require undocumented response fields.
- Distinguish event timestamp, local receive time, processing time, clock uncertainty, stream liveness and order-book change continuity. Do not treat a quiet book as a broken connection or a recent transport response as an executable quote.
- On validation failure, retain bounded **diagnostic values necessary to identify the exact predicate**; a response hash alone is often not enough. Never relax data quality to make a test pass.
- Fix only the proven defect and add one regression at the correct boundary. **Do not rebuild the subsystem, repeat whole audits, or add new governance because one test failed.**

## 6. Scientific/financial acceptance is separate from engineering

For each trading hypothesis, preregister the mechanism, competing explanation, instrument selection, signal, horizon, exit, execution prices, fees, payoff units, source lineage, split, metrics and rejection criteria **before** inspecting outcomes.

- Use a defensible physical forecast **P** and distinct market-implied risk-neutral **Q**; never conflate them. Compare against no-trade and simple baselines under equal cost assumptions.
- For a long call held to expiry, the basic research quantity is:  
  `Net EV = quantity × contract_multiplier × E_P[max(official_delivery_price − strike, 0)] − executable_entry_debit − expected_applicable_fees_and_costs`.
- Measure quoted ask-side premium, bid-side liquidation, spread, tick, minimum quantity, fees, settlement treatment, slippage/nonfill, uncertainty and tail risk. **Affordable is not attractive; a cheap OTM option is not an edge.**
- Use only causally admissible entry quotes, preregistered forecasts and exact matching official expiry outcomes. Respect M033/locked OOS isolation; unknown overlap/permissions => quarantine, not training or performance claims.
- If eligible forecast/outcome pairs are zero or insufficient, report `DATA_INSUFFICIENT`; **do not train Kalman/GARCH/ML merely to look productive**. Advanced models are challengers that must beat EWMA/HAR-RV or other justified baselines out of sample *and* improve net economic decisions.
- Never infer economic value from passing tests, raw number of rows, single snapshots, theoretical affordability, simulated fills, or paper `NO_TRADE`.

## 7. Status vocabulary: never inflate progress

| Label | Meaning |
|---|---|
| `IMPLEMENTED` | Relevant code/artifact exists in the identified checkout. |
| `TESTED` | Named checks ran against a specific revision/scope; show pass/fail. |
| `PUBLIC_OBSERVED` | Real market-data receipt obtained; not proof of continuous market quality. |
| `ENGINEERING_GATE_PASSED` | The exact declared integration acceptance passed. |
| `PAPER_ENGINE_READY` | Continuous safe paper lifecycle, recovery, accounting and operations proven for intended use. |
| `STRATEGY_PAPER_READY` | A preregistered independently specified signal and exit can be evaluated prospectively with necessary risk/data gates. |
| `ALPHA_VALIDATED` | Suitable independent causal data and out-of-sample **net** economics support the claimed edge. |
| `PUSHED` / `MERGED` / `DEPLOYED` | Each requires separate observed evidence. |
| `WAITING_FOR_EVENT` | A known future dependency prevents current action; no workaround by invention. |
| `BLOCKED` | Specific missing authority, data, interface or scientific condition stops the mission. |
| `CLOSED` | Acceptance/stop condition reached with a valid receipt; not synonymous with product readiness. |

Always attach evidence scope and distinguish `VERIFIED` versus `REPORTED`. Do not report completion percentages, model scores, profitability, or efficiency gains without a grounded denominator and reproducible evidence.

## 8. How to report to the owner

Use compact Thai owner-facing summaries and English engineering prompts/code. State in order:

1. **Latest VERIFIED state** (and any REPORTED-only portions).
2. **Current product gate and one material unknown**, with what already passed and should *not* be redone.
3. **Decision**: `CONTINUE_EXISTING_MISSION`, `READY_NEW_EXPERIMENT`, `WAITING_FOR_EVENT`, `BLOCKED`, `REJECT/PIVOT`, or `CLOSED`.
4. **One bounded next action**, why it matters, deliverable, objective Definition of Done, and actual authorization boundary.
5. **One compact English agent prompt only when a new agent mission is genuinely ready**. Do not manufacture a mission/prompt for a pending expiry, a completed diagnostic, a routine approved repair, or a user who only asked for an analysis.

When the owner says **"ต่อไป"**, use exactly that structure. Do not ask the owner to restate facts already present or grant permission already given. Never claim asynchronous work, automatic memory sync, or live local verification that did not occur.

## 9. Known incidents → durable lessons (historical, not current-state authority)

| Pattern seen in OV1 history | Prevention rule |
|---|---|
| Proposed Binance Spot paper pilot inside an Options product | **Scope lock:** no Spot/Futures bot detours; reject convenient but irrelevant pilots. |
| Missions 004–005: request-ID and undocumented response-field issues | Validate real request/response contract offline before public budget is spent. |
| Missions 006–009: old book, end-of-session evaluation, duplicated mission allowlist | Separate event-time from session-end; test the **whole entrypoint** and centralize authorization boundary. |
| Missions 003–010: engineering passes with no validated independent signal | Keep integration readiness separate from strategy/Alpha status. |
| Mission 011: zero admissible ETH_USDC forecast–outcome pairs | Data feasibility precedes model sophistication and claims of expected value. |
| Missions 012–012R: delivery-price parameter transport mismatch | Check official parameter schema; test method + URL + body *together*. |
| Mission 013: expiry not yet reached (2026-11-06 08:00 UTC) | `WAITING_FOR_EVENT`; no repeat pre-expiry runs or pointless new mission. |
| Conflicting local worktrees / stale remote status / unresolved mission receipt | Use true local checkout and evidence; preserve dirty work; never fabricate closure. |
| AMR/QLIE/Quant Studio cross-project lessons | Avoid competing state stores, documentation sprawl, and mistaking technical QA for real-user/scientific acceptance. |

## 10. Current handoff pointer — historical as of 2026-11-05, revalidate on every resume

- **Owner/Codex-REPORTED latest:** Mission 010 public event-driven ETH_USDC option `NO_TRADE` decision passed; Mission 011 returned `DATA_INSUFFICIENT` with **zero admissible forecast–outcome pairs**; Mission 012R verified Deribit ETH_USDC delivery-price source; Mission 013 is implemented/tested and `OUTCOME_PENDING`.
- **Mission 013 target:** `ETH_USDC-6NOV26-2450-C`, expiry **2026-11-06 08:00 UTC**. A pre-expiry command correctly returned `public GET is prohibited until strictly after target expiry`. At this document's date the expiry is **in the future**.
- **Immediate decision:** `WAITING_FOR_EVENT`, not `READY_NEW_MISSION`. Do not issue further public requests until the time/authorization/data-availability gates are met. The previously specified one-shot diagnostic is a real-source **engineering join**, never retroactively an H1 forecast or Alpha sample.
- **Local state:** owner reported branch `task/ov1-001-historical-live-readonly-feasibility`, HEAD `4e83eff006ba53cd236db75bdb5a23eca3696d4d`, substantial dirty work, eight worktree records, and unresolved Mission 003 reservation. These are **not** an independently checked current local checkpoint. Remote `main` or older root documentation must not override newer verified local evidence.
- **Next scientific unknown:** availability of a prospective, rights-cleared, causally joined ETH_USDC option quote + frozen forecast + official expiry outcome cohort. Define the smallest valid accrual experiment **only when the required rights, data schedule and active product gate warrant it**.

---

### Minimal activation in the existing root `AGENTS.md`

Add **one line**, preferably just after the existing mandatory read-order heading:

```md
- Read `OV1_AI_PRODUCT_ALIGNMENT_CONTRACT.md` before proposing a new mission, resuming work, or changing product scope; apply it as a decision-selection supplement without overriding safety, canonical mathematics, or explicit authorizations.
```

Do not replace `AGENTS.md`, add a second AI Harness, or make an unapproved Git commit merely to activate this document.
