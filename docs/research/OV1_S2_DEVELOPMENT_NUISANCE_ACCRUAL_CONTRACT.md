# OV1 S2 Development-Only Nuisance-Estimation Accrual Contract

**Contract ID:** `OV1_S2_DEVELOPMENT_NUISANCE_ACCRUAL_V3`
**Supersedes:** `OV1_S2_DEVELOPMENT_NUISANCE_ACCRUAL_V2` at parent HEAD `04e7eff6d7f36b09f5055afe1a61f748339b21dd`
**Parent policy:** `OV1_S2_RESEARCH_POLICY_V1`
**Status:** `OWNER_POLICY_FROZEN / SYMBOLIC_FAMILY_ONLY / PRE-CAPTURE_BLOCKED / NOT STARTED`
**Candidate design intent:** `S2_DAILY_09UTC_MINIMUM_LOT_ATM_LONG_STRADDLE_TO_DELIVERY_NO_HEDGE`
**Candidate policy:** `NOT FROZEN; FINAL FREEZE REQUIRED AFTER DEVELOPMENT`
**Development role:** `STRUCTURE / P* / COST / DATA-QUALITY NUISANCE ONLY`
**Authority boundary:** no strategy trial registration, capture authorization, order authority, or live authority is created by this document.

This is a bounded development-data-accrual contract outside the production strategy trial ledger. Repository governance has a distinct strategy trial ledger but no separate accrual-event registry. This version therefore uses the existing research contract document structure and leaves the production ledger `PASS_EMPTY`; it does not add a parallel event stream.

The contract records only pre-candidate structure, physical-distribution, execution-cost, source-integrity, and data-quality nuisance work. The conditional dependent-data precision method, finite repeated-look family, owner nuisance-coverage policy, and owner P*/data-quality policy are fixed. The policy-defined family formula is symbolic; numeric K remains unresolved until J and K_cost are supported and frozen. Current implementation and lifecycle status are reconciled in the normative 2026-10-08 amendment below. No candidate policy is frozen; no capture is authorized or started here.

## 2026-10-08 current implementation and lifecycle reconciliation

This amendment is normative for current implementation status and diagnostic-versus-formal lifecycle scope. It supersedes older implementation-state wording elsewhere in this contract; historical method and evidence discussions remain intact.

- **Lifecycle A — diagnostic public-data pilot:** a single bounded, public-only, nonstatistical canary to check source semantics/identity, phase transition, cap and volume behavior, termination, and evidence completeness. It is specified separately in OV1_S2_DIAGNOSTIC_PILOT_MINIMUM_PACKAGE_SPEC.md and governed by OV1_S2_PRE_CAPTURE_READINESS_MATRIX.md. It is not a preregistered trial, creates no profitability claim, and is not automatically admitted to formal accrual or paper/shadow/live promotion.
- **Lifecycle B — formal pre-candidate development accrual:** remains subject to this contract, including scientific/statistical gates, source-bound P* pairs, numeric H/K inputs, finite LOOK_VECTOR, supported cost bounds, and a frozen schedule. The contract status PRE-CAPTURE_BLOCKED / NOT STARTED refers to this formal accrual lifecycle.
- **Lifecycle C — paper, shadow, and live:** separate downstream promotion levels; no authority is created here. LIVE=BLOCKED.
- S2_PHASE_CAPTURE_RUNTIME=IMPLEMENTED / DETERMINISTICALLY VERIFIED / NOT VENUE-RUN; PHASE_TRANSITION_MODE=SAME_SESSION_FULL_SUBSCRIPTION_TO_STRESS_END; PROFILE_CAP_ENFORCEMENT=IMPLEMENTED / DETERMINISTICALLY VERIFIED. The runtime receipt records test provenance and structural caps. It does not establish real venue, storage, or resource feasibility.
- PROSPECTIVE_OUTCOME_INGESTION=IMPLEMENTED / DETERMINISTICALLY VERIFIED / NOT VENUE-RUN. Single-response source authority is supported only within the implemented bounded rule. The observed btc_usdc probe reported records_total=1,672, so current multi-page source atomicity remains unproven and fails closed.
- STRESS_TRADE_WINDOW_POLICY=RESOLVED; the fixed trigger interval is [09:00:00, 09:00:30) UTC and the latest required stress book bound is 09:01:00 UTC inclusive. The selected-pair phase transition is implemented; the prior statement that this transition was not implemented is superseded.
- The exact grouped-book channel parser accepts pair-shaped bids/asks, increasing change_id, and an optional prev_change_id link. Reviewed official grouped-channel documentation does not establish initial-state/full-state versus incremental-update semantics or a predecessor-link guarantee. No concrete mismatch is proven; grouped-book feed semantics remain UNKNOWN.
- The profile still has prearm_timeout_seconds=None and capture_launch_authorized=False. No S2 owner-operated CLI, cancellation mapping, selected-volume disk preflight, or real venue run is evidenced. Therefore the diagnostic package is not launchable and LAUNCH_READY=NO.
- PSTAR_BOOTSTRAP_INSUFFICIENT; no eligible S2 decision-reference/official-outcome pairs or distinct expiries are evidenced. PSTAR_ADEQUACY=NOT_ASSESSED. The nominal 23-hour horizon is design arithmetic only; no eligible-pair snapshot or numeric J exists.
- Formal values remain H=UNRESOLVED, H_storage=UNRESOLVED, K=UNRESOLVED, K_cost=UNRESOLVED, J=UNRESOLVED, and LOOK_VECTOR=UNRESOLVED. The 1,136 MiB profile envelope is structural arithmetic, not observed usage, available disk, reserved development storage, or H_storage.
- Any older paragraph in this contract that says prospective outcome ingestion is absent, the stress window is unresolved, or the selected-only transition is not implemented describes its historical review point and is superseded for current implementation status by the S2 phase runtime receipt, prospective delivery outcome ingestion receipt, and readiness matrix.

No data accrual, diagnostic pilot, formal trial, replay, OOS access, private/account access, order, or trade is authorized or started by this amendment.
## Current V3 pre-candidate lifecycle and assertion-family amendment

This section is normative for lifecycle assignment, family membership, precision rules, and readiness. It supersedes the broad nuisance-row grouping and any older wording that included candidate/paired moments in pre-candidate stopping. The remainder of this contract supplies the selected MBB, observation, cost, and cap mechanics subject to this amendment.

### Lifecycle inventory

Each entry below has exactly one lifecycle. Parameterized scalar families expand to stable, individually named scalar IDs before a registry is frozen. This inventory count is not `K`.

| # | Quantity | Sole lifecycle | Enters `K`? | Rationale |
|---:|---|---|---|---|
| 1 | `N_Pstar_train` for each issued forecast | `PRE_CANDIDATE_DESCRIPTIVE_ONLY` | No | A history count is not an adequacy result. |
| 2 | P* training-history adequacy decision | `PRE_CANDIDATE_METHOD_APPLICABILITY_GATE` | No | Requires the frozen prequential relative noninferiority rule and its owner-frozen `rho_NI`. |
| 3 | `N_Pstar_eval` unique forecast/outcome pairs | `PRE_CANDIDATE_DESCRIPTIVE_ONLY` | No | Evaluation count is not training count or a precision assertion. |
| 4 | Absolute mean prequential CRPS | `PRE_CANDIDATE_DESCRIPTIVE_ONLY` | No | Descriptive model-risk input only; no pre-candidate absolute quality threshold or precision gate. |
| 5 | CRPS sample dispersion | `PRE_CANDIDATE_DESCRIPTIVE_ONLY` | No | Report as a score-distribution description; do not add variance as a separate claim without a launch-critical purpose. |
| 6 | CRPS finite-moment support | `PRE_CANDIDATE_METHOD_APPLICABILITY_GATE` | No | MBB applicability condition, not a confidence-interval assertion. |
| 7 | Marginal P* interval coverage at each frozen prefix and each policy level | `PRE_CANDIDATE_STATISTICAL_ASSERTION` | Yes, one scalar per `(prefix, level)`; exactly `2J` | Tests the two predeclared central-interval coverage claims for every frozen prefix; no unrequested PIT bins or levels. |
| 8 | Outcome-independent randomized-PIT value/seed/forecast identity | `PRE_CANDIDATE_DETERMINISTIC_INTEGRITY_GATE` | No | Deterministic lineage and issuance-before-outcome check. |
| 9 | P* temporal-stability diagnostics | `PRE_CANDIDATE_METHOD_APPLICABILITY_GATE` | No | Diagnostics can disqualify the method; they do not prove stationarity. |
| 10 | Tail, skew, finite-variance/fourth-moment diagnostics | `PRE_CANDIDATE_METHOD_APPLICABILITY_GATE` | No | Required for class-appropriate MBB validity. |
| 11 | Stationarity and weak-dependence diagnostics | `PRE_CANDIDATE_METHOD_APPLICABILITY_GATE` | No | Applicability only; failure or inconclusive evidence fails closed. |
| 12 | MBB block-length neighbor sensitivity | `PRE_CANDIDATE_METHOD_APPLICABILITY_GATE` | No | A robustness gate, not another statistical assertion. |
| 13 | Overall scheduled-opportunity unavailability rate | `PRE_CANDIDATE_STATISTICAL_ASSERTION` | Yes, one scalar | A single union indicator uses a family-adjusted one-sided MBB upper-bound gate. |
| 14 | Missing/stale-book cause counts | `PRE_CANDIDATE_DESCRIPTIVE_ONLY` | No | Report causes; the overall unavailability assertion carries the acceptance claim. |
| 15 | Missing/duplicate/unavailable-outcome cause counts | `PRE_CANDIDATE_DESCRIPTIVE_ONLY` | No | Report causes and preserve explicit unavailable dispositions. |
| 16 | P* warm-up cause counts | `PRE_CANDIDATE_DESCRIPTIVE_ONLY` | No | Count unavailable opportunities; never turn warm-up into an economic abstention. |
| 17 | Insufficient-visible-depth cause counts | `PRE_CANDIDATE_DESCRIPTIVE_ONLY` | No | Included once in overall unavailability; not actual fill probability. |
| 18 | Incomplete-leg/partial-exposure cause counts | `PRE_CANDIDATE_DESCRIPTIVE_ONLY` | No | Explicitly unavailable until a separately frozen method bounds exposure. |
| 19 | Source hashes, schemas, product mapping, and artifact identity | `PRE_CANDIDATE_DETERMINISTIC_INTEGRITY_GATE` | No | Exact pass/fail checks; no statistical multiplicity. |
| 20 | Causal availability and unique forecast/outcome pairing | `PRE_CANDIDATE_DETERMINISTIC_INTEGRITY_GATE` | No | Source identity, horizon, uniqueness, and strict prior availability are deterministic requirements. |
| 21 | Mean/uncertainty of each required supported public cost component with a frozen finite `B_c` | `PRE_CANDIDATE_STATISTICAL_ASSERTION` | Yes, one scalar per qualifying frozen component ID; counted in `K_cost` | Only launch-critical component estimates with an evidence-backed, component-specific finite bound frozen before accrual are included. Missing bound means insufficient evidence. |
| 22 | Public fee and delivery-fee applicability/source branch | `PRE_CANDIDATE_DETERMINISTIC_INTEGRITY_GATE` | No | Versioned source/effectivity and branch selection are pass/fail evidence. |
| 23 | Entry-debit calculation and per-leg aggregation | `PRE_CANDIDATE_DETERMINISTIC_INTEGRITY_GATE` | No | Deterministic arithmetic on source-bound books; its across-opportunity mean is row 21 if required. |
| 24 | Spread diagnostic | `PRE_CANDIDATE_DESCRIPTIVE_ONLY` | No | Embedded in walked execution cashflow; never added twice. |
| 25 | Visible-depth-slippage diagnostic | `PRE_CANDIDATE_DESCRIPTIVE_ONLY` | No | Embedded in walked execution cashflow; never added twice. |
| 26 | Residual-impact public stress values | `PRE_CANDIDATE_DESCRIPTIVE_ONLY` | No | Public market response is a stress proxy, not OV1-caused impact or fill calibration. |
| 27 | Legging public stress values | `PRE_CANDIDATE_DESCRIPTIVE_ONLY` | No | No latency bound or atomic-fill claim is inferred. |
| 28 | Adverse-selection/markout public stress values | `PRE_CANDIDATE_DESCRIPTIVE_ONLY` | No | Not fill-conditioned; retain only as labeled stress evidence. |
| 29 | Stress-window coverage and envelope stability | `PRE_CANDIDATE_METHOD_APPLICABILITY_GATE` | No | A finite, predeclared public stress envelope can support S2; its profile window remains unresolved. |
| 30 | Actual fill probability | `NOT_REQUIRED_FOR_S2` | No | The current stage is public historical marketable-visible-depth research; fill calibration is deferred. |
| 31 | Actual fill observations/calibration | `NOT_REQUIRED_FOR_S2` | No | No live-fill evidence is required to start this stage; it may be needed for later paper/shadow claims. |
| 32 | Funding costs | `NOT_REQUIRED_FOR_S2` | No | The fixed design has no futures position or funding leg. |
| 33 | Hedge costs | `NOT_REQUIRED_FOR_S2` | No | The fixed design is unhedged; do not introduce hedge quantities. |
| 34 | Derived cost-uncertainty input bundle | `PRE_CANDIDATE_DESCRIPTIVE_ONLY` | No | Derived only after development closes from registered component results; not an adaptive stop input itself. |
| 35 | Numeric model-risk reserve | `PRE_CANDIDATE_DESCRIPTIVE_ONLY` | No | Evidence-derived after development closes; no amount is assigned here and it cannot change an interim stop. |
| 36 | Candidate mean net value | `VALIDATION_ONLY` | No | Candidate does not exist as a frozen rule during development. |
| 37 | Candidate cumulative P&L | `VALIDATION_ONLY` | No | Prohibited from pre-candidate access and selection. |
| 38 | `D_cash` mean | `VALIDATION_ONLY` | No | A candidate contrast exists only after candidate freeze. |
| 39 | `D_always` mean | `VALIDATION_ONLY` | No | A candidate contrast exists only after candidate freeze. |
| 40 | Candidate profitability LCB | `VALIDATION_ONLY` | No | Never a nuisance stopping input. |
| 41 | Candidate Sharpe | `VALIDATION_ONLY` | No | Not an S2 nuisance or stopping criterion. |
| 42 | Candidate hit rate | `VALIDATION_ONLY` | No | Not an S2 nuisance or stopping criterion. |
| 43 | Candidate-versus-baseline performance | `VALIDATION_ONLY` | No | Requires frozen candidate and paired valid observations. |
| 44 | Candidate one-lot net-value variance | `POST_CANDIDATE_FREEZE_PLANNING` | No | One-time planning estimate after the final candidate rule is frozen. |
| 45 | `D_cash` variance | `POST_CANDIDATE_FREEZE_PLANNING` | No | One-time planning estimate after candidate freeze. |
| 46 | `D_always` variance | `POST_CANDIDATE_FREEZE_PLANNING` | No | One-time planning estimate after candidate freeze. |
| 47 | Paired candidate/baseline covariance | `POST_CANDIDATE_FREEZE_PLANNING` | No | Candidate-dependent; development means remain prohibited. |
| 48 | Paired candidate long-run covariance | `POST_CANDIDATE_FREEZE_PLANNING` | No | Candidate-dependent; planning only after final rule freeze. |
| 49 | Locked-OOS candidate and contrast estimands | `LOCKED_OOS_ONLY` | No | Confirmatory results remain inaccessible until the frozen OOS reveal. |
| 50 | Invalid-Q rate | `NOT_REQUIRED_FOR_S2` | No | No Q-based entry condition exists; only add if a later policy freezes one before accrual. |
| 51 | Paired relative noninferiority contrast for each smaller frozen P* prefix versus the fixed largest reference | `PRE_CANDIDATE_STATISTICAL_ASSERTION` | Yes, one scalar for each of the `J-1` smaller prefixes | Uses the owner-frozen `rho_NI=0.10` rule on common evaluation outcomes. |

The inventory contains 51 reviewed quantity entries. Expand calibration into one stable ID for each `(prefix, q)` pair, learning-curve contrasts into one ID for each smaller prefix, and qualifying cost components into one ID per frozen component. The owner policy fixes the symbolic family:

```text
K_prefix_NI = J - 1
K_calibration = 2 * J
K_unavailability = 1
K_cost = count of qualifying cost assertions with frozen finite B_c
K = (J - 1) + 2J + 1 + K_cost = 3J + K_cost
```

`K_cost` is unresolved because no qualifying component-specific finite `B_c` is currently frozen. `J` is unresolved because the source-bound training grid is not materialized. Therefore `K=3J+K_cost` is authoritative, but numeric `K` remains unresolved; 51 is an inventory count, not `K`.

### Exact `K` construction and repeated-look allocation

The registry is an immutable tuple of entries, each having one stable scalar ID and exactly one lifecycle above. A vector statistic is expanded into one ID per scalar coordinate before freeze. Reject duplicate IDs anywhere in the registry, including duplicate IDs assigned different lifecycles. Canonicalize the statistical IDs by lexicographic ID order; then `K` is exactly their count. Method-applicability gates, deterministic-integrity gates, descriptive-only entries, post-candidate planning entries, validation, locked OOS, and not-required entries contribute zero to `K`. The same registry always returns the same sorted ID tuple and `K`.

Freeze the complete registry, ID definitions, estimands, denominators, and lifecycle assignments before accrual, with a content hash in the later profile. Any addition, removal, rename, definition/denominator change, or lifecycle change after accrual begins invalidates the accrual contract; it cannot be repaired by silently changing `K`. The code primitive computes `K` from a supplied immutable registry but does not verify a receipt, freeze an owner registry, or evaluate evidence.

Keep the approved nuisance coverage `C=0.95` and the symbolic allocation:

```text
alpha_nuisance_tail = (1-C)/(2*K*L)
```

`OV1_S2_PRE_CANDIDATE_PSTAR_POLICY_V1` fixes the P*/data-quality assertion semantics and `K=3J+K_cost`; `OV1_S2_NUISANCE_POLICY_V1` fixes `C=0.95`. `PROMOTION_ALPHA=0.025` remains separate and is never reused. Until `J`, `K_cost`, the concrete assertion registry, and finite look vector are frozen, numeric `K`, numeric `L`, and a numeric tail allocation do not exist. Bonferroni/union-bound control covers every frozen scalar assertion at every frozen look; no independence among claims or looks is assumed. MBB validity remains conditional-asymptotic; no exact finite-sample guarantee or IID fallback is claimed.

### Precision rules for the statistical scalar families

| Scalar assertion | Estimand / denominator / estimator / units | MBB interval and precision rule | Acceptance, failure, and unresolved numeric input |
|---|---|---|---|
| Absolute prequential CRPS mean | Equal-weight mean CRPS on physical log returns, one forecast paired to one unique later official outcome; denominator is unique valid forecast/outcome pairs; arithmetic mean; absolute log-return units. | May be retained as descriptive score/model-risk evidence. It is excluded from the launch-critical scalar family. | `ABSOLUTE_CRPS_QUALITY_THRESHOLD=NOT_REQUIRED_PRE_CANDIDATE`; `ABSOLUTE_CRPS_MEAN=DESCRIPTIVE_MODEL_RISK_INPUT`; `ABSOLUTE_CRPS_MEAN_IN_K=NO`. No absolute CRPS precision or acceptance threshold is introduced. |
| P* training-prefix noninferiority | For each frozen `m_j < m_J` and each common-cohort date `i`, `Z_i,j = CRPS_i(m_j) - 1.10 * CRPS_i(m_J)`, with `rho_NI=0.10`; the scalar estimand is the mean of `Z_i,j` over unique common evaluation outcomes. | Keep all prefix scores and their shared outcome in each full-calendar-day row. Use a family-adjusted one-sided MBB upper confidence bound with per-claim failure probability no greater than the frozen nuisance tail allocation. | Pass only if `UCB(E[Z_j]) <= 0`. Do not divide by reference CRPS and do not introduce epsilon. A zero reference permits zero excess; a near-zero reference permits proportionally small excess. `K_prefix_NI=J-1`. |
| Marginal calibration coverage at each prefix and policy level | For every frozen prefix `m_j` and `q in {0.50, 0.80}`, mean of `1{outcome lies in the issued central interval}` on the exact common cohort; units are probability. | Full-calendar-day row MBB; family-adjusted two-sided interval intersected with `[0,1]`. | The full interval must lie inside `[q-0.10,q+0.10]`: `[0.40,0.60]` for `q=0.50`; `[0.70,0.90]` for `q=0.80`. These are `2J` statistical assertions. No separate calibration half-width tolerance is required. |
| Scheduled-opportunity technical-unavailability rate | All-cause union indicator under the frozen reason-code taxonomy, counted once per finalized scheduled opportunity; denominator is all finalized scheduled opportunities; units are proportion. | Full-calendar-day row MBB; family-adjusted one-sided upper confidence bound. | Pass only if `UCB(p_unavailable) <= 0.05`. This replaces a separate precision-width gate: `tau_unavailable=NOT_REQUIRED`; `K_unavailability=1`. Cause counts remain descriptive. |
| Each required statistical public cost-component mean | For each frozen component ID, equal-weight supported component cost per minimum call/put pair; denominator is rows with verified applicable component evidence; units are USDC per minimum pair. | Full-calendar-day row MBB; family-adjusted two-sided interval in the component's native units. | Precision passes only if half-width `<= 0.25 * B_c`, where `B_c` is finite, positive, component-specific, evidence-backed, same-unit, and frozen before accrual. The owner does not choose `B_c`. Missing/unsupported bound yields `COST_BOUND_UNAVAILABLE -> INSUFFICIENT_EVIDENCE`; never substitute zero, an observed maximum, arbitrary stress, or a convenience constant. |

The union-bound family covers all registered scalar assertion IDs and all looks. The absolute CRPS mean, 95% tail calibration, deterministic fee/source rules, embedded spread/slippage diagnostics, and structurally inapplicable no-hedge/funding components do not enter `K`. Residual impact, legging, and adverse-selection remain stress-only until finite supported envelope semantics are frozen. Actual-fill calibration remains deferred. A numerical cost bound is not requested from the owner; it must be supported by the execution-cost evidence/method contract.

### P* training, CRPS, and calibration method

Keep `N_Pstar_train` (unique earlier official outcomes strictly available before that forecast) separate from `N_Pstar_eval` (unique prequential forecast/outcome pairs). Distribution construction or a software minimum is not adequacy.

The current official estimator is `ov1.physical.official_delivery_price_log_return.v1`; each training observation is an attested `btc_usdc` decision-reference/official-delivery-price pair carrying its exact physical log return, source identities, horizon, and outcome-availability time. For the supplied history tuple, `estimate_official_delivery_price_pstar` retains matching index/target semantics and exact-horizon pairs only when the outcome availability, decision time, and prior expiry are all strictly before the current decision, and excludes the target expiry. It uses every eligible pair supplied; there is no additional rolling-window or CRPS-based selection, although the estimator cannot prove that its input tuple contains the complete historical universe. Duplicate pair identities and duplicate eligible expiries fail closed. The current estimator preserves the supplied eligible-pair order and assigns equal scenario probability to every included pair (with decimal residual rounding on the final weight). Its exact training sample identity is `included_pair_identities`; `sample_adequacy` remains `NOT_ASSESSED`. This task's prefix materializer canonicalizes that source order oldest-to-newest before selecting a fixed prefix; it does not change the official estimator or treat successful construction as adequacy.

#### Frozen finite training-prefix grid

The grid is materialized once from a complete, immutable **pre-accrual training snapshot**, before any evaluation scores are inspected. Its source consists only of attested official `btc_usdc` delivery-price return pairs with the exact P* target semantics and one exact common horizon. Each training pair must have a unique official expiry, and `outcome_availability_utc` must be strictly earlier than the snapshot freeze time. Sort the snapshot oldest-to-newest by target expiry, then availability time, outcome identity, and pair identity.

Let `M` be the number of unique pairs in that frozen snapshot. Require `M >= 2`. The finite grid is the dyadic sequence from one through the largest power of two not exceeding `M`, with `M` appended when it is not already a power of two:

```text
PREFIX_GRID = (1, 2, 4, ..., 2^floor(log2(M)), M if needed)
J = len(PREFIX_GRID)
m_J = M
```

The grid exists only to assess what causal history depth is sufficient for stable behavior of the fixed empirical P* baseline. It is not strategy-parameter search, model-family selection, candidate profitability optimization, or a way to choose the lowest-CRPS prefix. This fixed scale-doubling rule samples increasing training depths without scanning every integer training size or choosing points from a learning-curve result. The exact ordered pair identities, snapshot hash, freeze time, target horizon, `M`, and resulting grid are pinned before evaluation begins. The evaluation-period outcome stream cannot extend `M` or change `J`; a later grid change requires a new pre-accrual contract. The rule is independent of `H`, `L`, and the nuisance repeated-look vector. It does not select a best prefix or interpolate a threshold between grid points.

For each forecast decision, construct each `m_j` from the first `m_j` rows of that frozen oldest-to-newest snapshot. Recheck that every selected outcome is valid for the exact horizon and satisfies `outcome_availability_utc < decision_time_utc`; do not backdate availability to expiry. If the frozen snapshot cannot be supplied intact or any required prefix is unavailable at a decision, exclude that decision from the common comparison cohort. Before the minimum prefix exists, report `PSTAR_TRAINING_UNAVAILABLE`; it is neither an economic abstention nor a zero-return observation.

The method is frozen, but no numeric grid is materialized in this task. The committed public delivery-price probe has five event-date outcomes, all durably available at `2026-10-06T15:28:03Z`; those outcomes are not paired in the probe with verified causal decision-reference identities for the required training snapshot. The general prospective per-expiry outcome-ingestion path is absent. Therefore the repository has no source-bound pre-accrual pair snapshot from which to establish `M` or `J`; the next materialization requires that path and an intact causal snapshot. The five probe outcomes are not substituted as a numerical grid or as training adequacy evidence.

#### Common evaluation cohort and paired comparisons

Freeze the evaluation schedule and eligibility rules before scores are inspected. `COMMON_PREFIX_EVALUATION_COHORT` contains only forecast decisions for which every grid prefix can be constructed causally, the exact later official outcome is valid and available, the target horizon matches, and source integrity passes. Every prefix cell for a retained decision must carry the same decision identity/time, expiry, horizon, P* model version, official outcome identity, and realized physical log return. A date missing any prefix is excluded for all prefixes, with one or more durable reason codes (`EVALUATION_OUTCOME_UNAVAILABLE`, `EVALUATION_OUTCOME_INVALID`, `EVALUATION_OUTCOME_NOT_LATER_THAN_DECISION`, `EVALUATION_OUTCOME_NOT_LATER_THAN_TARGET`, `HORIZON_MISMATCH`, `SOURCE_INTEGRITY_FAILED`, `PSTAR_PREFIX_UNAVAILABLE`, `PREFIX_EVALUATION_IDENTITY_MISMATCH`, `PSTAR_MODEL_VERSION_MISMATCH`, or `TRAINING_PREFIX_IDENTITY_MISMATCH`). Do not impute forecasts or outcomes. Membership is never selected by CRPS, profitability, regime, or which prefix wins.

The deterministic cohort primitive consumes a separately established source-integrity disposition and stable outcome identities; it does not authenticate raw artifacts or prove that the supplied pre-accrual snapshot is complete. The current method primitives also do not calculate CRPS or MBB intervals. Those source-verification, score-evaluation, and inferential responsibilities remain outside this bounded method freeze.

The sole learning-curve comparison structure is each smaller prefix against the largest prefix fixed by the pre-accrual snapshot:

```text
Z_i,j = CRPS_i(m_j) - 1.10 * CRPS_i(m_J),  j < J
rho_NI = 0.10
```

For every smaller prefix `m_j`, the estimated scalar is the common-cohort mean `E[Z_j]`. Pass only if its family-adjusted one-sided moving-block-bootstrap upper confidence bound satisfies `UCB(E[Z_j]) <= 0`. Do not divide by `CRPS(m_J)` and do not add epsilon. A zero reference CRPS therefore allows zero excess; a near-zero reference allows proportionally small excess. Use the frozen nuisance-family coverage `C=0.95` and per-tail allocation for the one-sided bound; do not reuse promotion `alpha=0.025`. This comparison family contributes exactly `J-1` scalar assertions to `K`, not all pairs. The rule ID is `SMALLER_VERSUS_FIXED_LARGEST_RELATIVE_10_PERCENT_NONINFERIORITY_V2`.

All prefix CRPS values for a decision remain together in one UTC calendar-day MBB row. Resampling keeps the shared outcome and every prefix value paired; gaps stay visible and are not filled. `N_Pstar_train=M` from the frozen training snapshot remains distinct from `N_Pstar_eval`, the number of unique included forecast/outcome dates; prefix count never multiplies evaluation `N`.

Calibration uses the same common evaluation cohort for every prefix. For every `m_j` and each `q in {0.50, 0.80}`, form the family-adjusted two-sided MBB interval for empirical central-interval coverage and require the entire interval to lie within `[q-0.10,q+0.10]`. The resulting bands are `[0.40,0.60]` and `[0.70,0.90]`; this is exactly `2J` scalar assertions. 95% tail calibration remains descriptive only, is not in `K`, and is not an acceptance or readiness criterion. The absolute CRPS mean has no pre-candidate quality threshold, is not in `K`, and is retained only as a descriptive model-risk input. Randomized PIT may remain descriptive; arbitrary PIT bins and unselected quantile families remain prohibited.

The all-cause technical-unavailability rate uses one union indicator under the frozen reason-code taxonomy. Pass only if the family-adjusted one-sided MBB upper bound is at most `0.05`. This gate replaces any separate interval-width requirement: `tau_unavailable=NOT_REQUIRED`; it contributes one scalar to `K`.

For each genuinely launch-critical statistical cost component `c`, require CI half-width `<= 0.25 * B_c` only when `B_c` is finite, positive, component-specific, evidence-backed, in the same native units, and frozen before accrual. The owner does not choose `B_c`; the bound must be supported by the execution-cost evidence/method contract. If no qualifying bound exists, classify `COST_BOUND_UNAVAILABLE` and return `INSUFFICIENT_EVIDENCE`; do not substitute zero, an observed maximum, arbitrary stress amount, or convenience constant. `K_cost` counts only qualifying assertions with a frozen finite `B_c`, and is currently unresolved. Deterministic/source-backed fee rules are integrity/economic inputs, not statistical assertions merely because they are costs. Spread and visible-depth slippage stay embedded in walked debit. Structurally inapplicable no-hedge/funding components remain outside `K`; residual impact, legging, and adverse selection remain stress-only until finite supported envelope semantics are frozen. Actual-fill calibration remains deferred.

Current owner policy is `OV1_S2_PRE_CANDIDATE_PSTAR_POLICY_V1 / OWNER_APPROVED / PERSISTED`. The rules and policy are frozen, but their empirical application is not: numeric materialization still requires prospective outcome ingestion. `OUTCOME_INGESTION_DEPENDENCY=PREFIX_GRID_MATERIALIZATION_REQUIRES_OUTCOME_INGESTION`. `PSTAR_TRAINING_EQUIVALENCE_CLAIM=ONE_SIDED_RELATIVE_NONINFERIORITY`; `PREFIX_NONINFERIORITY_RHO=0.10`; no separate `delta_NI` is used. `COMMON_EVALUATION_COHORT=FROZEN` describes the rule only, not a populated cohort. `PREFIX_GRID_NUMERIC=UNRESOLVED`; `J=UNRESOLVED`; `K_cost=UNRESOLVED`; `K=3J+K_cost / NUMERICALLY_UNRESOLVED`; `PSTAR_ADEQUACY=NOT_ASSESSED`. The current implementation's `sample_adequacy=NOT_ASSESSED` remains unchanged.

### Data-quality, costs, and model-risk boundary

The single statistical missingness assertion is the total technical-unavailability union rate over all finalized scheduled opportunities. It includes missing/stale books, unavailable or invalid outcomes, P* warm-up, insufficient visible depth, and incomplete execution evidence, each opportunity counted once. Cause-specific counts are descriptive. Hash, schema, product mapping, causal availability, official-outcome identity, and pairing are deterministic pass/fail gates. Do not impute missing observations as zero or treat them as economic abstentions/no-fills.

For cost work, retain only the supported component means and uncertainty needed by the later economic rule. Entry debit is a source-bound public book-walk calculation; fee applicability is a deterministic source/effectivity decision; spread and visible-depth slippage remain diagnostics embedded in the walked cashflow. Residual impact, legging, and markout/adverse-selection evidence may use a finite, frozen public stress envelope. Such values are stress proxies, not actual fills or OV1-caused impact. The envelope's coverage/stability is an applicability gate, not an extra K member. Actual-fill calibration is intentionally deferred. The existing stress-window policy is unresolved and remains a launch blocker; this task does not solve it.

Inputs to the later model-risk derivation are the pre-candidate CRPS and calibration uncertainty, training-curve stability, supported cost-component uncertainty, data-unavailability evidence, and public stress-envelope sensitivity. Derive any numeric reserve from those preserved results only after development closes. No numeric reserve is assigned, and no reserve value enters pre-candidate adaptive stopping.

### Owner-approved P* and data-quality policy; remaining evidence inputs

The owner supplied and approved `OV1_S2_PRE_CANDIDATE_PSTAR_POLICY_V1` on 2026-10-07. Its exact policy fields are:

```text
POLICY_ID=OV1_S2_PRE_CANDIDATE_PSTAR_POLICY_V1
NUISANCE_FAMILY_COVERAGE=0.95
PROMOTION_ALPHA=0.025 / SEPARATE / NEVER_REUSED_FOR_NUISANCE_COVERAGE
PREFIX_NONINFERIORITY_RHO=0.10
CALIBRATION_LEVELS=(0.50,0.80)
MAX_ABSOLUTE_CALIBRATION_ERROR=0.10
TAIL_95_CALIBRATION=DESCRIPTIVE_ONLY_NOT_LAUNCH_CRITICAL
MAX_TECHNICAL_UNAVAILABILITY=0.05
COST_PRECISION_FRACTION=0.25
IID_FALLBACK=FORBIDDEN
```

Its full operational semantics are stated in the lifecycle, family, and precision sections above.

| Input | Current classification |
|---|---|
| P* / data-quality policy | `OV1_S2_PRE_CANDIDATE_PSTAR_POLICY_V1 / OWNER_APPROVED / PERSISTED` |
| Absolute CRPS quality threshold | `NOT_REQUIRED_PRE_CANDIDATE`; absolute mean is descriptive and excluded from `K` |
| Prefix noninferiority | `rho_NI=0.10`; `UCB(E[CRPS_small - 1.10*CRPS_reference]) <= 0`; no ratio, epsilon, or separate `delta_NI` |
| Calibration | Levels `(0.50,0.80)` for every frozen prefix; full family-adjusted interval inside `q +/- 0.10`; `K_calibration=2J`; 95% tail descriptive only |
| Technical unavailability | Family-adjusted one-sided MBB `UCB <= 0.05`; `tau_unavailable=NOT_REQUIRED`; `K_unavailability=1` |
| Statistical cost precision | CI half-width `<=0.25*B_c` only for a finite, positive, component-specific evidence-backed bound frozen before accrual; no such bound is currently frozen; `K_cost=UNRESOLVED` |
| Total scalar family | `K=(J-1)+2J+1+K_cost=3J+K_cost`; numeric `K=UNRESOLVED` until `J` and `K_cost` are materially frozen |
| Nuisance tail allocation | `(1-0.95)/(2*K*L)`; symbolic while `K` or `L` is unresolved |
| Remaining numeric inputs | `J`, `K_cost`, `K`, `L`, `H`, and `LOOK_VECTOR` remain unresolved; no numeric probability is assigned |
| P* adequacy | `NOT_ASSESSED` until eligible source-bound evidence exists |
| Candidate / trial / OOS / authority | Candidate unfrozen; no formal trial; ledger `PASS_EMPTY`; locked OOS untouched; `LIVE=BLOCKED` |

These owner decisions supply no empirical rates, observed CRPS, cost bounds, variance/covariance, dependence, or numeric model-risk reserve. The execution-cost contract currently establishes no qualifying component-specific `B_c`, so any required unsupported component remains insufficient evidence. A separate owner duration/opportunity budget and verified profile/storage/resource bounds remain necessary for later `H` derivation; this policy does not resolve them.

| Input | Classification | Current state |
|---|---|---|
| `C=0.95` nuisance-family coverage | `CANONICAL_FIXED` | Owner-approved. |
| Promotion `alpha=0.025` | `CANONICAL_FIXED` | Separate; never reused for nuisance intervals. |
| Finite-look Bonferroni/union-bound allocation | `CANONICAL_FIXED` | Per-tail remains symbolic until `K` and `L` freeze. |
| Calendar-row non-circular MBB and `ell=floor(n_grid^(1/3))` | `CANONICAL_FIXED` | Conditional-asymptotic; applicability must pass. |
| Numerical MBB replication/seed/quantile-error controls | `METHOD_DERIVED` | Freeze in later profile with deterministic support checks. |
| P* / data-quality owner policy | `CANONICAL_FIXED` | `OV1_S2_PRE_CANDIDATE_PSTAR_POLICY_V1`; rules are persisted in the current V3 amendment. |
| `tau_unavailable` | `NOT_REQUIRED` | Replaced by family-adjusted one-sided MBB `UCB(p_unavailable) <= 0.05`. |
| Cost precision bound `B_c` | `EVIDENCE_CONTRACT_REQUIRED` | Owner does not choose it; no qualifying component-specific bound is currently frozen. |
| Numeric `J`, `K_cost`, `K`, `L`, and per-tail allocation | `UNRESOLVED` | Family formula is fixed as `K=3J+K_cost`; remain symbolic until inputs are materially frozen. |
| Empirical rates, CRPS, cost estimates, temporal behavior, and stress values | `EVIDENCE_DERIVED_AFTER_DEVELOPMENT` | No data accrued. |
| Numeric model-risk reserve | `EVIDENCE_DERIVED_AFTER_DEVELOPMENT` | No amount assigned. |
| Candidate-specific variances/covariances | `NOT_REQUIRED` for pre-candidate stopping | Derive once only in post-freeze planning. |
| Numeric `H` and numeric look vector | `NOT_REQUIRED` in this task | Remain unresolved by design / pending `H`. |

### Hard-cap, look-vector, and terminal semantics

Do not derive `H` from the structural 1,136 MiB/opportunity envelope alone. It is a profile-local upper-bound input, not available storage. Later derivation still requires the owner maximum development duration/opportunity budget, exact narrow-profile evidence bounds, resolved stress window, prospective outcome ingestion, retained-category accounting, verified free storage, and any applicable resource bound. Current `H` is unresolved; this task assigns no number.

Preserve only the look-vector contract: finite, immutable, strictly increasing finalized scheduled-opportunity counts, final look equal to `H`, frozen before accrual, and adequate estimator support at every look. No numeric `L`, vector, or arbitrary spacing `B` is selected. Existing method needs no extra spacing policy beyond strict increase and support checks.

The successful development terminal means only `PRE_CANDIDATE_NUISANCE_EVIDENCE_SUFFICIENT`. It is not candidate validation, profitability, alpha validation, or executable-EV validation. After successful development: derive and freeze evidence-driven uncertainty/cost/model-risk inputs; freeze the final candidate economic rule; compute candidate-specific planning moments once from preserved development history; then freeze the validation/OOS plan and begin chronological validation. Development remains permanently non-OOS. Current state: `DATA_ACCRUAL=NOT STARTED`; `FIRST_FORMAL_S2_TRIAL=NONE`; `LEDGER=PASS_EMPTY`; `LOCKED_OOS=UNTOUCHED`; `VALIDATED_ALPHA=NO`; `VALIDATED_EXECUTABLE_EV=NO`; `R4B2_READY=NO`; `LIVE=BLOCKED`.

## 1. Frozen owner policy and design boundary

The owner-approved fixed policy is recorded in [the S2 sample-adequacy contract](OV1_S2_SAMPLE_ADEQUACY_CHRONOLOGICAL_SPLIT_CONTRACT.md):

| Policy field | Value |
|---|---|
| Policy ID/version | `OV1_S2_RESEARCH_POLICY_V1` |
| Joint false-promotion alpha | `0.025` |
| Joint power target | `0.90` |
| Primary inference | `ONE_SIDED` |
| Joint gate | `INTERSECTION_UNION` |
| Planning-effect structure | `SEPARATE` |
| Development design | `ADAPTIVE_NUISANCE_ESTIMATION_WITH_HARD_CAP` |

The owner separately approved the nuisance-precision policy on 2026-10-07:

| Policy field | Value |
|---|---|
| Policy ID/version | `OV1_S2_NUISANCE_POLICY_V1` |
| `NUISANCE_FAMILY_COVERAGE` | `0.95` |
| `PROMOTION_ALPHA` | `0.025` — separate and not reused |
| `REPEATED_LOOK_METHOD` | `FINITE_PREDECLARED_LOOKS` |
| `DEPENDENCE_METHOD` | `MOVING_BLOCK_BOOTSTRAP` |
| `FAMILY_CONTROL` | `BONFERRONI / UNION-BOUND` across all frozen scalar assertions × all frozen looks |
| `MBB_STATUS` | `CONDITIONAL_ASYMPTOTIC` |
| `ASSUMPTION_FAILURE` | `DEVELOPMENT_INSUFFICIENT_EVIDENCE` |
| `IID_FALLBACK` | `FORBIDDEN` |

The owner also approved `OV1_S2_PRE_CANDIDATE_PSTAR_POLICY_V1` on 2026-10-07. Its exact values and mapping are recorded in the current V3 amendment above.

`delta_cash`, `delta_always`, both buffers, cost uncertainty, and model-risk reserve remain evidence-scaled or evidence-derived and nonnumeric. This contract does not use the approved promotion alpha or power target as a nuisance-interval confidence level. It selects no numeric sample count, capture duration, hard cap, `J`, `K_cost`, `K`, `L`, or per-tail probability.

Numeric edge thresholds remain unfrozen; no numeric edge threshold, confidence multiplier, buffer, or model-risk reserve is selected here.

### Candidate identity and lifecycle

`S2_DAILY_09UTC_MINIMUM_LOT_ATM_LONG_STRADDLE_TO_DELIVERY_NO_HEDGE` currently names only the proposed structure and schedule. There is no authoritative causal rule that decides economic `TRADE` versus economic `ABSTAIN` for a valid, evaluable opportunity. The cost evaluator computes cost evidence; the pre-arm gate selects causal ATM instruments. Neither implements an economic entry decision. The older readiness note's “conservative P* expected payout exceeds cost and reserve” text is proposed design intent only: its P* adequacy, uncertainty calculation, reserve derivation, and decision procedure were not frozen. Operational/data-quality abstentions are not the missing economic rule.

The always-enter reference `A` is fixed as the structural comparator for a future candidate with this same structure:

- same scheduled eligible UTC date and exact 09:00:00 UTC decision cutoff;
- earliest active BTC Linear USDC option expiry after cutoff whose authoritative metadata gives the next scheduled 08:00:00 UTC expiry, with the exact metadata-matched future;
- the selected strike minimizes `abs(log(K/F))` over open paired calls and puts, where `F` is the exact matching-expiry future midpoint at cutoff; exact-distance ties select the lower strike;
- buy one common metadata-derived minimum accepted quantity `q` of the selected call and the same quantity of the same-strike put;
- marketable visible-depth per-leg ask walks, the same public fee and delivery-fee branches, the same cost-component accounting, and the same settlement/payout method as the candidate; no hedge or rebalance; hold to the exact official delivery outcome.

This defines baseline structure and paired cost assumptions, not a measured `A_i` return or an implemented baseline evaluator. Unknown or unbounded applicable costs remain blocking. Candidate and baseline must share the exact date, cutoff, expiry, strike, quantity, legs, books, execution mode, cost-model inputs, fee truth, and settlement. A candidate entry may not receive a more favorable cost assumption.

Only a valid, complete, P*-evaluable scheduled opportunity can enter a future paired economic comparison. Invalid/missing source or market evidence, incomplete execution evidence, unavailable official outcome, or P* warmup/history insufficiency remains an explicit unavailable disposition; it is not converted to candidate value zero and cannot create a candidate-vs-baseline distinction. Preserve it in scheduled availability and missingness accounting, outside the valid paired-return denominator. On a valid opportunity, a final policy's deliberate economic abstention is a zero-position candidate outcome; `A` still enters under the identical execution assumptions. If both enter, their instrument, quantity, costs, and outcome are identical by construction.

The current development stage does not evaluate `C_i`, `A_i`, `D_cash,i`, or `D_always,i` and does not report strategy profitability. It accrues only the predeclared structure/P*/cost/data-quality evidence below. After development closes, a final causal candidate decision rule may be derived and frozen from the permitted nuisance evidence using a separately versioned decision contract. Development profitability, candidate means, favorable subgroups, or comparison results may not select or tune that rule. If the rule cannot be frozen without such selection, the candidate remains blocked.

Candidate-specific net-value variance, paired `D_cash`/`D_always` variance, their covariance, and long-run covariance are deferred until after that final candidate rule is frozen. A subsequent one-time, predeclared planning calculation may derive these quantities from development history for validation/OOS sizing only. It must not report or use development candidate means, LCBs, cumulative P&L, or profitability to select the rule; must carry the uncertainty and selection limitations into the plan; and cannot turn development into validation or OOS. No candidate-specific statistic is in the current adaptive nuisance stop family.

The future contrasts remain `D_cash = C - 0` and `D_always = C - A`. They are meaningful only after `C` is frozen and for valid paired opportunities. Promotion still requires `LCB_cash > B_cash AND LCB_always > B_always` under the owner-approved single-candidate IUT. No such comparison is frozen or evaluated in this contract.

## 2. Permitted nuisance-estimate registry

The authoritative 51-entry lifecycle inventory and the only statistical assertion families are in the V3 amendment above. The broad V2 table is retired; its descriptive groupings must not be treated as scalar claims or used to inflate `K`. `Invalid-Q rate` remains `NOT_REQUIRED_FOR_S2` unless a Q-based validity condition is explicitly frozen before any accrual. Do not add a Q condition or collect a three-strike local-Q slice as a tuning opportunity.

## 3. Prohibited development uses and stopping invariant

Adaptive development stopping may depend only on the preregistered nuisance precision, data-quality, source-integrity, cost-support, and P* adequacy conditions. It must not depend on:

- candidate cumulative P&L or candidate mean edge;
- whether an LCB crosses zero, a buffer, or a profitability threshold;
- hit rate, Sharpe, favorable subgroup, or baseline comparison;
- choosing `delta_cash`, `delta_always`, a buffer, a strike/entry filter, or another candidate after seeing outcomes.

The stop-evaluation interface must not accept candidate mean, cumulative P&L, hit-rate, Sharpe, or baseline-win fields. Centering needed to estimate variance does not make the mean an allowed stopping criterion. The permitted output is the nuisance registry, not an interim profitability report. If any material profitability result is inspected and influences design, stop this accrual workflow and record the resulting research lineage under normal trial-counting governance; it cannot be relabeled as mere nuisance estimation.

**Review disposition (2026-10-07):** a narrow typed evidence model requires an explicit nuisance-coverage value and confirmation flag, excludes profitability inputs, and has an all-required-gates predicate that fails closed when coverage is unconfirmed or any supplied gate is false. Deterministic interface tests cover that boundary. The predicate does not verify an owner receipt, calculate intervals, validate underlying evidence, or implement the development stop evaluator; do not treat it as an operational stop or capture gate.

No model search or ML expansion is permitted. Fit only the existing simplest empirical official-delivery P* baseline using earlier outcomes available before each forecast cutoff. Preserve the original source/session and forecast identities.

## 4. Precision framework and adaptive check schedule

### Method decision

**Current disposition (2026-10-07):** `DEPENDENT_NUISANCE_METHOD_RESOLVED`; `FINITE_REPEATED_LOOK_METHOD_RESOLVED`. The owner-approved `OV1_S2_NUISANCE_POLICY_V1` fixes `C=NUISANCE_FAMILY_COVERAGE=0.95`. The selected method is a non-circular moving-block bootstrap (MBB) for each registered scalar nuisance assertion, with a Bonferroni error allocation across the complete frozen nuisance-by-look family. It is a conditional, asymptotic procedure. It does not provide exact finite-sample coverage, and no claim is made that OV1's future series meet its assumptions. An unpassed or inconclusive applicability gate yields `DEVELOPMENT_INSUFFICIENT_EVIDENCE`.

| Candidate | Assumptions and supported quantities | Repeated-look / finite-sample behavior | Decision |
|---|---|---|---|
| Fixed finite looks with a joint bootstrap maximum statistic | Joint stationarity/weak dependence, moment conditions, consistent studentization, and a common row-level bootstrap for every registered coordinate and prefix. It can exploit cross-quantity and cross-look dependence. | Asymptotic simultaneous coverage only under those conditions; no exact finite-sample guarantee. Heterogeneous denominators and scales make the max statistic and studentization more complex. | Rejected for this minimum method because it adds joint studentization and cross-class implementation without being needed for familywise control. |
| Fixed finite looks with look-wise error allocation | Each scalar assertion has a valid marginal interval at each look; here the marginal intervals use MBB under the assumptions below. | The union bound protects the complete finite family without independence among interval errors. With MBB, protection is conditional and asymptotic, not exact finite-sample coverage. | **Selected.** It is simple, auditable, and works with any future finite frozen look vector. It is conservative. |
| Time-uniform confidence sequence for dependent data | A selected confidence-sequence theorem's conditions, commonly a martingale, bounded/sub-gamma increments, or a strong invariance/mixing condition appropriate to the statistic. | Could cover arbitrary stopping times under its stated theorem, but no one set of such assumptions is established for these dependent, potentially unbounded and heterogeneous series. | Rejected; arbitrary stopping is not required by the finite hard-cap design. |
| Blinded/two-stage nuisance re-estimation | A fixed first-stage count, a frozen second-stage rule, and a valid dependent-data uncertainty method for both stages. | Can avoid repeated checks after the first stage only if the design actually stops and freezes there; it does not inherit validity for free. | Rejected because it changes the approved adaptive-hard-cap design and no first-stage count is selected. |

The finite-look allocation is selected over a joint max bootstrap because Bonferroni controls familywise error from marginal coverage alone; it does not require estimating cross-claim correlation or standardizing unlike quantities. It is deliberately conservative. For `K` frozen scalar nuisance assertions and `L` frozen looks, with owner-selected family coverage `C = NUISANCE_FAMILY_COVERAGE`, allocate each tail:

```text
alpha_nuisance_tail = (1-C)/(2*K*L)
```

At every registered scalar/look cell, let `E_b = T_b* - T_hat` be the centered estimate from MBB replicate `b`. Use the empirical inverse-CDF order statistic `Q_p(E)` and form the two-sided basic interval `[T_hat - Q_(1-alpha_nuisance_tail)(E), T_hat - Q_(alpha_nuisance_tail)(E)]`. The family contains only scalar IDs assigned `PRE_CANDIDATE_STATISTICAL_ASSERTION` in the frozen V3 registry, at every look. Candidate-specific variance/covariance coordinates are excluded. A claim cannot be removed or added after seeing accrual results. No independence across quantities or looks is assumed. The union-bound arithmetic is exact; the marginal coverage approximation from MBB is asymptotic. Overall coverage is therefore only an asymptotic familywise target under all stated conditions, not a finite-sample guarantee.

Intersect interval endpoints with known parameter support only (for example, rates in `[0,1]` and nonnegative variance/CRPS); do not clip covariance. If a statistic or required tail quantile is degenerate or unsupported, fail closed rather than treating a zero-width interval as evidence of adequacy.

The nuisance family is one family, not separate opportunistic groups. `K` is computed only by counting the unique scalar IDs returned from the immutable registry construction rule above; `L` is the length of the later frozen look vector. The owner-fixed precision target is `C=0.95`; it is separate from promotion `alpha=0.025`. Ordinary unadjusted pointwise intervals may not be checked repeatedly. A later implementation must freeze the bootstrap replication count, random seed, software versions, and Monte Carlo quantile-error rule in the profile before accrual; it must reject a numerically unsupported tail quantile.

### Nuisance classes and calculations

| Class | Development treatment |
|---|---|
| Mean and paired-mean quantities | Recompute only registered pre-candidate nuisance means, such as CRPS or supported cost components, in each MBB resample. Candidate or paired-contrast means, edge, LCBs, and cumulative P&L do not exist in this accrual and are never stop inputs. Candidate-specific contrasts are deferred to the post-freeze planning step. |
| Variance and covariance | Use nuisance sample variance only as the statistic-specific MBB intermediate required for a registered pre-candidate assertion. Require the relevant finite moments and a nondegenerate estimator. Candidate one-lot variance and paired `D_cash`/`D_always` variance/covariance are excluded here and are post-freeze planning quantities. |
| Long-run variance/covariance | Estimate dependence only for registered pre-candidate nuisance series and their required interval calculations. Candidate/paired-contrast long-run covariance is outside this accrual and may be derived only after final candidate freeze, once, for planning. Effective sample size is diagnostic only. |
| Rates and missingness | The sole missingness acceptance assertion is the all-cause union rate over finalized scheduled opportunities. Cause-specific indicators/counts are descriptive. Use MBB, not IID binomial/Wilson intervals. A constant/degenerate bootstrap distribution, unsupported tail quantile, or undefined denominator is a failure, not zero-width evidence. |
| CRPS score mean and dispersion | Score each causal prequential physical-log-return forecast against its unique later official outcome. Resample the ordered score/outcome row; estimate mean uncertainty by MBB. CRPS dispersion is descriptive, while finite-moment support is an applicability gate; neither creates a separate `K` member absent a registered launch-critical assertion. |
| Calibration and coverage | For every frozen prefix and `q in {0.50,0.80}`, use its bounded central-interval coverage indicator and family-adjusted two-sided MBB interval; the full interval must lie inside `[q-0.10,q+0.10]`. Discrete randomized PIT uses `F(x-) + U * (F(x)-F(x-))`; the randomizer is generated at forecast issuance and bound to forecast identity before its paired outcome. PIT and 95% tail-calibration diagnostics are descriptive only; the latter is not an acceptance or readiness criterion. |
| Dependence/stationarity | Diagnostics are applicability gates, not ordinary nuisance intervals. Examine ordered calendar-grid autocorrelation, rolling location/scale, structural changes, tail/moment support, and stability of dependence estimates. Such diagnostics can reject applicability but cannot prove stationarity or mixing. |

For valid-only quantities, the row retains its eligibility/missingness flags and no missing outcome is filled or interpolated. The estimand is conditional on the contract's valid denominator. A missingness or source-integrity failure, an undefined replicate denominator, or a pattern plausibly related to the unobserved outcome blocks inference; missing outcomes never become zero returns. Rate denominators remain all finalized scheduled opportunities where specified.

### Resampling, gaps, and block rule

The resampling unit is the complete multivariate UTC calendar-day row. Use a full daily grid from the accrual start through each scheduled look: a calendar gap, a day with no scheduled opportunity, and an invalid/missing scheduled opportunity remain explicit row positions and status values. Do not compress gaps, sort away time, or interpolate. Blocks are overlapping, non-circular, and sampled uniformly from all complete in-range starts; concatenate `ceil(n_grid / ell)` blocks and trim to the original grid length. A sampled block carries all same-day pre-candidate nuisance fields and statuses. Candidate/baseline pairs are absent from this accrual and cannot be represented as zero-valued rows.

Freeze the outcome-independent rule `ell = floor(n_grid ** (1/3))` before accrual. It is deterministic from the number of daily grid positions, not from observed width or favorable outcomes. This rate has `ell -> infinity` and `ell / n_grid -> 0` asymptotically; it does not make a short or structurally changing series adequate. Require `ell >= 2` and `2 * ell <= n_grid` as necessary support checks. At each look, recompute the uncertainty/stability gate at every supported length in `{ell-1, ell, ell+1}`; all required precision criteria must pass across this envelope. If the support rule fails, an interval/long-run estimate is nonfinite, or the envelope changes any stop criterion, return `DEVELOPMENT_INSUFFICIENT_EVIDENCE`. Do not switch selectors, bootstrap families, or dependence assumptions after seeing results. The support floor is not a sample-adequacy claim.

HAC is not the primary interval method or an extra stopping cross-check. No kernel/bandwidth or small-sample HAC correction is selected; adding a second estimator would create another sensitivity choice without resolving the finite-sample limitations. The MBB estimate above supplies uncertainty for paired pre-candidate nuisance estimands only; no candidate contrast is present.

### Applicability and failure behavior

The method requires a stationary daily row process with short-range weak dependence sufficient for the relevant MBB limit, and the class-specific finite moments above. Diagnostics must be specified before accrual and can only disqualify the method. If rolling behavior, structural-break checks, tail/moment checks, source status, block sensitivity, or numerical support is failed or inconclusive, stop with `DEVELOPMENT_INSUFFICIENT_EVIDENCE`. Do not switch to IID, winsorize, drop inconvenient regimes, pool a break, or select another block rule after seeing results. MBB theory for stationary observations does not establish that any OV1 series is stationary or weakly dependent. Small samples, heavy tails, long memory, structural breaks, or informative missingness can invalidate nominal coverage.

Method references: [Künsch (1989), “The Jackknife and the Bootstrap for General Stationary Observations”](https://doi.org/10.1214/aos/1176347265) gives stationary-sequence conditions including block lengths that grow while their ratio to sample size shrinks; it does not establish those conditions for OV1. [Politis and Romano (1994), “The Stationary Bootstrap”](https://doi.org/10.1080/01621459.1994.10476870) is a reviewed but unselected alternative. The corrected automatic selector of [Politis and White (2004)](https://doi.org/10.1081/ETC-120028836) and [Patton, Politis, and White (2009)](https://doi.org/10.1080/07474930802459016) is not used; the fixed calendar-length rule avoids data-adaptive block choices across heterogeneous claims. HAC's automatic lag selector is also not used; [Newey and West (1994)](https://doi.org/10.2307/2297912) discuss its asymptotic MSE basis and simulated size distortion. Dependent time-uniform alternatives reviewed include [Howard et al. (2021)](https://arxiv.org/abs/1810.08240) and [Waudby-Smith et al. (2021)](https://arxiv.org/abs/2103.06476); their theorem-specific assumptions are not established for this nuisance family.

### Frozen look-vector contract

The statistical method accepts any finite fixed vector of cumulative **finalized scheduled-opportunity counts** that also satisfies the per-look estimator-support checks. It requires no minimum spacing beyond those support checks. The authoritative schedule is:

```text
LOOK_VECTOR = (n_1, n_2, ..., H)
H = frozen numeric hard cap in finalized scheduled opportunities
1 <= n_1 < n_2 < ... < H
```

The vector is immutable and frozen before accrual; the final element equals `H`, with no duplicates. Do not use a derived `B` or a valid-only count as the authoritative look schedule. A scheduled opportunity is finalized only after its pre-candidate structure/data disposition and required source/outcome integrity have been adjudicated. Valid economic rule abstention is not a current-stage disposition because no candidate rule exists. Invalid/missing rows, P* warmup, and insufficient cost/execution evidence remain explicit statuses and count toward the schedule/cap; they are never zero economic returns. No discretionary look-when-interesting is permitted.

`C=0.95` is fixed by `OV1_S2_NUISANCE_POLICY_V1`; P*/data-quality assertions are fixed by `OV1_S2_PRE_CANDIDATE_PSTAR_POLICY_V1`. Bootstrap implementation controls, numeric `J`, qualifying `B_c` bounds, `K_cost`, total `K`, `LOOK_VECTOR`, and numeric `H` must be frozen in the later bounded accrual profile before capture. Current state: `NUISANCE_COVERAGE_POLICY=OV1_S2_NUISANCE_POLICY_V1 / OWNER_APPROVED / 0.95`; `PSTAR_POLICY=OV1_S2_PRE_CANDIDATE_PSTAR_POLICY_V1 / OWNER_APPROVED`; `K=3J+K_cost / NUMERICALLY_UNRESOLVED`; `LOOK_VECTOR=UNRESOLVED / FUTURE FROZEN INPUT`; `NUMERIC_HARD_CAP=UNRESOLVED`. At a scheduled look, all registered nuisance acceptance/precision criteria, source/outcome identity, supported cost evidence, P* criteria, dependence applicability, and block sensitivity must pass. At cap without all criteria met, record `DEVELOPMENT_INSUFFICIENT_EVIDENCE`. Do not compute or disclose profitability summaries as stopping inputs.

## 5. Hard-cap derivation contract

The final numeric cap must be frozen before capture and supported by an auditable derivation. It is not a guessed observation count. Derive the maximum scheduled-opportunity cap as the minimum of applicable independent bounds:

```text
N_calendar = maximum acceptable owner-approved research duration
             converted to the maximum scheduled daily opportunities,
             including outcome-availability delay in the elapsed-time budget

N_storage = floor(reserved development storage / conservative bytes per
                  finalized opportunity for the exact frozen channels,
                  raw data, normalized data, manifests, and receipts)

N_resource = any stricter approved acquisition/resource ceiling, if applicable
N_owner = any separately approved maximum scheduled-opportunity count, if supplied

H = min(N_calendar, N_storage, N_resource, N_owner)
```

**Review disposition (2026-10-07):** `H_owner_delay=OWNER_POLICY_REQUIRED / OWNER_MAX_DEVELOPMENT_DELAY_UNSET`; no explicit owner-approved maximum research duration or scheduled-opportunity budget was found. `H_storage=REQUIRES_NARROW_CAPTURE_PROFILE`. `H_resource=REQUIRES_NARROW_CAPTURE_PROFILE` for any profile-dependent acquisition/resource bound; `OV1_MAX_HEAVY_CONCURRENCY=1` limits concurrent heavy jobs and does not bound scheduled opportunities. `H_opportunity_or_other=OWNER_POLICY_REQUIRED`: no separately approved `N_owner` is recorded; it cannot be treated as infinity or omitted without a signed applicability decision. Thus `NUMERIC_HARD_CAP_BLOCKED_BY_BOTH`, and `H_final` remains unresolved.

Omit a term only when the signed derivation shows it is not applicable; do not treat an unknown bound as infinity. The bytes-per-opportunity estimate must come from evidence relevant to the exact frozen stream profile or a conservative structural bound. The earlier broad four-hour pilot scaling estimate is not a cap for this narrower, unsupported two-window profile. If conservative nuisance-precision feasibility is used to justify the cap, it must use independent prior evidence and the frozen precision method, not candidate profitability from this accrual.

Before launch, record the exact duration cap, opportunity-count cap, storage/resource inputs, per-opportunity bound, arithmetic, source evidence, and selected `H`. If these do not yield a finite supported `H`, launch is blocked. At `H`, if any required precision, quality, cost, or P* condition remains unmet, terminate as `DEVELOPMENT_INSUFFICIENT_EVIDENCE`. Do not extend automatically, loosen tolerances, change the look schedule, or start a successor accrual without a new explicit owner decision.

## 6. Observation and denominator semantics

| Unit / disposition | Definition | Denominator use |
|---|---|---|
| `CALENDAR_DAY` | UTC calendar date. Dates with no finalized opportunity remain visible as gaps. | Duration and missingness accounting only; never an inferential sample by itself. |
| `SCHEDULED_OPPORTUNITY` | One intended daily 09:00 UTC decision cutoff for the eligible next-day daily expiry. It is finalized only when its data/outcome disposition is fixed. | Adaptive look schedule, hard cap, and availability/missingness rates. |
| `VALID_PRE_CANDIDATE_OPPORTUNITY` | Causal structural/reference inputs and source integrity are valid; this status does not imply a frozen economic decision rule. | Structure, data-quality, P*, and component-wise cost nuisance evidence only. No strategy value or `D_cash` / `D_always` denominator. |
| `COMPLETE_NO_FILL` | A separately frozen simulator evaluates complete valid inputs and establishes no fill for the complete structure, with no residual position. The current cost contract does not define this status; insufficient or unavailable depth is `INSUFFICIENT_EXECUTION_EVIDENCE`, not a no-fill. | Could be a zero-position policy outcome only under a future frozen candidate/simulator contract. It does not identify actual fill probability or erase non-fill/opportunity cost uncertainty. |
| `EXECUTED/FILLED_OUTCOME` | Complete simulated marketable visible-depth fills for all required legs, followed by the valid terminal outcome. This is not an actual venue fill. | Cost-component, per-leg execution, and filled-outcome diagnostics only; not the sole strategy denominator. |
| `VALID_OFFICIAL_OUTCOME` | Exact official delivery outcome paired to the scheduled P* forecast and decision reference with intact source identity. | P* score/calibration only in this stage; candidate/baseline terminal-value contrasts are deferred. |
| `PSTAR_FORECAST_OUTCOME_PAIR` | One prequential forecast and one unique, later official outcome at the same horizon, with outcome availability strictly before the forecast cutoff for historical inputs. | P* score, dispersion, calibration, temporal stability, and P* evaluation count. Training history has a separate count. |
| `INVALID_OR_INCOMPLETE` | Missing/stale causal inputs, invalid source, absent outcome, P* warmup/history insufficiency, incomplete execution evidence, or unresolved partial call/put exposure. | Counts in scheduled availability/cap reporting; excluded from valid nuisance denominators as applicable; never replaced with zero or treated as an economic abstention. |

If one leg is simulated filled while the other is partial/no-fill, the record is `INVALID_OR_INCOMPLETE` until a frozen conservative legging-risk method bounds the net exposure. It is not a zero-return observation. Calendar gaps remain gaps in serial-dependence analysis; do not close them by sorting or interpolation.

## 7. Minimum prospective data scope

Use public read-only market and outcome evidence only. The minimum cost accounting and evidence tiers are defined by docs/research/OV1_S2_EXECUTION_COST_EVIDENCE_CONTRACT.md. The deterministic public cost-evidence evaluator and the causal ATM pre-arm/cutoff path are implemented with fixtures. The profile is not launch-ready because `PROSPECTIVE_OUTCOME_INGESTION_GAP`, MBB/profile implementation controls, and numeric hard-cap inputs remain unresolved; the frozen stress policy does not implement a capture transition. No profile or scope expansion is authorized here.

| Data | Required fields and purpose | Boundary / status |
|---|---|---|
| Option instrument discovery and metadata | BTC linear USDC option identity, expiry timestamp, strike, call/put side, open state, minimum accepted amount/increment, contract/price units, and source/truth version. Required to select the fixed daily expiry, ATM pair, and minimum quantity from venue metadata. | Public discovery only. Do not infer from instrument-name text. The exact selector must be re-frozen in any formal trial plan. |
| Selected ATM call and put books | Causal snapshots/deltas sufficient to reconstruct both books at the exact 09:00 UTC cutoff; bids/asks and displayed sizes through the common metadata-derived minimum quantity; exchange and local-availability timestamps; source sequences/session IDs; book hashes; and integrity/gap state. | Require strictly uncrossed books, no more than 100 ms old at cutoff, available by cutoff, and enough visible ask depth for a full quantity-q walk. There is no fixed depth-10 shortcut. Otherwise return INSUFFICIENT_EXECUTION_EVIDENCE; never substitute mark/mid. |
| Matching-expiry future book | Matching exact-expiry future two-sided book available at the decision cutoff, with timestamps and sequence identity. | Used only for the proposed ATM-forward strike selector. No futures trade, hedge, or futures position is part of this design. |
| `btc_usdc` decision reference | Latest causal BTC-USDC index record available by the 09:00 UTC decision cutoff, with exchange/local availability time and raw/session identity. | Used for the official-delivery log-return target. A point index at 08:00 UTC is not substituted for the official delivery outcome. |
| Option trade events and post-trade books | Public trades for the exact selected ATM call/put with trade ID, aggressor side, price, amount, exchange time, source sequence/session, and source hash; complete book states before and after each matched event at the frozen stress horizons. | Supports only same-size public market-response and signed markout stress. It does not reveal OV1's hypothetical fill, queue position, or own market impact. Omit future/perpetual trades and unrelated options. The exact cost roles, overlap rule, and stress horizons are in the S2 cost-evidence contract. |
| Official delivery-price evidence | Exact public response/request identity for `btc_usdc` and expiry event date; raw response hash; retrieval completion; durable evidence commit/availability; official outcome authority and truth-pack versions; product mapping; normalized outcome identity. | Reuse the implemented official outcome authority and strict causal availability rule. Current loader is bound to the committed probe evidence path; a general prospective outcome-ingestion path is not established by this contract. No TWAP reconstruction or synthetic outcome is substituted. |
| Static execution-economics evidence | Truth-pack version and fee fact IDs; official URL and page update/retrieval time; product/account scope; maker/taker rate and cap; true effective interval/precision; separate durable-evidence boundary for daily BTC_USDC applicability; explicit per-leg ITM rule and selected branch; no-discount public scenario flag. | Not a streaming channel. Owner-effective fees remain unknown. No private/account API, credentials, or account access. Current prospective decisions at/after the evidence boundary may use the authoritative ITM-applies public rule; earlier historical daily expiries remain unresolved and must not be backdated. |

The prior candidate-readiness note also proposed a three-strike local-Q diagnostic. It is not needed by the minimum ATM-straddle/empirical-P* nuisance scope unless a Q condition is frozen into the candidate. Do not collect extra strikes, broad history, perpetuals, funding, unrelated expiries, future trades, or a continuous day of derivatives solely because an existing pilot can emit them.

The current `OV1-001-PUBLIC-READONLY-FOUR-HOUR` pilot profile is a fixed broad profile (including two expiries, three paired strikes per expiry, a perpetual, and broad channels) and does not expose the narrow separate entry/outcome windows above. Reusing that superset would violate the minimum-scope contract. A dedicated configuration/channel contract must be implemented and deterministically verified before any capture package is prepared.

## 8. Execution-economics evidence boundary

docs/research/OV1_S2_EXECUTION_COST_EVIDENCE_CONTRACT.md defines the per-leg debit, exact additive/embedded accounting roles, public fee scenario, date-selected delivery-fee branch, non-fill rule, two leg-order stress cases, impact and markout stress methods, model-risk inputs, and exact per-opportunity evidence fields.

The current disposition is `S2_DEVELOPMENT_EXECUTION_MODE_SELECTED=MARKETABLE_VISIBLE_DEPTH` and `PUBLIC_DEVELOPMENT_COST_EVIDENCE_INCOMPLETE_BUT_REPAIRABLE`. The selected mode is a public historical book-walk assumption, not an actual fill or atomic two-leg execution. The public cost evaluator is implemented and deterministically verified. Current BTC-USDC daily delivery-fee applicability is resolved prospectively at the durable source-evidence boundary; earlier historical effectivity and owner-effective fees remain unknown. Residual impact, legging, and adverse-selection remain public stress-only methods. The deterministic trade-trigger window is resolved and evaluator-tested, but the narrow profile's capture transition and prospective outcome ingestion remain blocked; no positive executable-edge claim or development capture is permitted. Missing evidence remains unknown, never zero.

## 9. Dataset identity, causality, and P* development

Use the existing derivative multi-session materializer for sealed derivative source sessions. It binds each member's raw and normalized hashes, local sequence bounds, source/session identity, schemas, causal transformation, time bounds, and explicit inter-session gaps; it does not invent a global causal sequence. Materializer implementation is present, but no eligible capture sessions exist for this accrual.

Use the existing official delivery-price outcome authority and physical-return pairing contracts. For each forecast, use only prior unique official outcomes with `outcome_availability_utc < decision_time_utc`. Preserve request/response hashes, the durable evidence commit, truth-pack/mapping versions, decision reference identity, and exact source-session identity. The current loader verifies the committed public `btc_usdc` evidence and exact expiry-date association. The event-date timezone, ordering/revision guarantees, and publication time remain unknown; availability continues to use the conservative retrieval-completion/durable-commit rule already implemented.

The implemented official outcome path is therefore **available for the committed evidence it currently supports**, but future per-expiry acquisition/ingestion is only **partially ready**. The derivative materializer and deterministic narrow profile definition are implemented; causal capture integration and a general future-outcome ingestion path are not established. Do not claim the full capture pipeline ready.

Development forecasts and outcomes are prequential. The existing simplest empirical official-delivery log-return P* is the only permitted baseline. Use the forecast cutoff, matching horizon, prior-outcome set, and unique expiry identity for each pair. **Selected proper score:** CRPS of the prequential forecast CDF for physical log return, evaluated at the paired official outcome. For forecast scenarios `r_ik` with probabilities `p_ik`, use

```text
CRPS_i = sum_k p_ik * abs(r_ik - x_i)
         - 0.5 * sum_k sum_l p_ik * p_il * abs(r_ik - r_il)
```

where `x_i` is the observed physical log return. The score is in dimensionless log-return units; lower is better. CRPS is strictly proper for distributions with finite first moment and is defined for discrete empirical scenario distributions; the issued finite empirical forecast has finite support. The target law's finite-first-moment condition is not empirically established. Do not use a raw log score for this unsmoothed finite-support forecast, where a continuous realized return outside the forecast atoms has zero forecast density. This score selection does not establish calibration, tail adequacy, or forecast usefulness. See Gneiting and Raftery, [Strictly Proper Scoring Rules, Prediction, and Estimation](https://doi.org/10.1198/016214506000001437).

Keep calibration diagnostics distinct from CRPS: use randomized PIT/rank behavior for the discrete forecast, marginal quantile/interval coverage, and temporal dependence/stability of the score and calibration sequence. The randomizer rule is specified in section 4: a seed independently drawn and committed before accrual, domain-separated with the forecast identity by SHA-256, then passed through NumPy `SeedSequence`/`PCG64DXSM` before the paired outcome is available. Its seed remains an implementation input for reproducible descriptive randomized-PIT diagnostics. Launch-critical central-interval calibration is fixed at levels `0.50` and `0.80` on every prefix, with each full family-adjusted interval inside `[q-0.10,q+0.10]`; 95% tail calibration is descriptive only and is not an acceptance or readiness criterion. Calibration indicator uncertainty uses the selected finite-family MBB method. See Gneiting, Balabdaoui, and Raftery, [Probabilistic Forecasts, Calibration and Sharpness](https://doi.org/10.1111/j.1467-9868.2007.00587.x), and Brockwell, [Universal Residuals: A Multivariate Transformation](https://doi.org/10.1016/j.spl.2007.02.008), for calibration diagnostics and randomized probability transforms.

Report separately:

- forecast/outcome pair count and distinct outcome-expiry count;
- proper distributional score and score dispersion;
- calibration diagnostics and their uncertainty;
- temporal-block stability and relevant dependence;
- training-history size and its own adequacy rule.

The current P* implementation reports `sample_adequacy=NOT_ASSESSED`; its existence or ability to construct a distribution is not empirical adequacy. No ML model family search or use of an outcome before its availability is permitted.

## 10. Development / validation / locked-OOS boundary

Development data is open only for the nuisance registry above. Once accepted, freeze the nuisance estimates, precision procedure, cost method and component bounds, buffer derivation method, evidence-scaled planning-effect source, candidate definition, validation/OOS count derivation, inference method, and exact code/config/dataset identity before validation starts.

Validation follows development chronologically and evaluates the frozen candidate/stability criteria. Locked OOS follows validation chronologically, with concrete UTC `TimeRange`s and content-derived split identity locked before any OOS access. Development cannot migrate into validation or locked OOS. No OOS period is date-locked now; no OOS observation may be inspected as part of this contract.

`N_dev` is the number of finalized scheduled opportunities at the first successful frozen nuisance-adequacy look, if one occurs before `H`. `N_validation` and `N_locked_oos` are not calculated here. No count, date, or duration may be inferred from an implementation minimum or a synthetic fixture.

## 11. Pre-capture launch gate

Every item below must be evidenced and frozen in a later capture-package review. A failed or unknown item means **do not capture**.

1. The owner-approved policy ID/version and all fixed values are persisted without conflict; nonnumeric effects/buffers remain evidence-derived.
2. The exact development candidate/data scope, denominators, invalid/missing reason codes, and every permitted nuisance output are frozen. Any Q gate or local-Q collection is explicitly included or excluded.
3. The owner-fixed score, prefix noninferiority, central-interval calibration, and unavailability rules are implemented; the statistical estimator details, MBB controls, complete assertion registry, repeated-look allocation, and deterministic look vector are frozen and verified.
4. A finite numeric hard cap is derived from an owner-approved elapsed-time/opportunity budget, exact-profile conservative storage evidence, and any stricter resource bound; derivation and source artifacts are hash-bound.
5. The narrow entry capture configuration, channel list, instrument-selection rule, snapshot/depth/freshness criteria, source availability timestamps, missing-stream treatment, and session-window boundaries are supported and deterministically verified. The current broad four-hour profile is not an acceptable substitute.
6. The derivative multi-session materialization path is bound to the exact scope and every required session. Each session's source hashes, sequence, schema/normalizer versions, time bounds, gaps, and instrument identity verify.
7. The public official-outcome acquisition and ingestion path supports each required expiry with exact `btc_usdc` mapping, retained raw response/request identity, retrieval completion, durable availability, conflict/revision handling, and causal pairing. Existing committed-evidence support alone does not prove a future capture path.
8. Every required cost is either supported by source-backed data/method and a finite conservative bound, or is explicitly separated as a blocker. Delivery fees, owner-effective fees, residual impact, partial-leg/non-fill, adverse selection, and model-risk reserve cannot be silently set to zero.
9. Capture inputs remain public and unauthenticated; no private/account API, credential, order, paper/shadow trade, or live action is involved. This is not trading authorization.
10. Repository/index are clean; config and manifest are verified; `OV1_MAX_HEAVY_CONCURRENCY=1` is honored for any later heavy local work; the bounded owner-operated package and its stop/integrity handling are reviewed.
11. A later owner-operated capture is explicitly initiated under the then-current package-specific authority. This document itself does not initiate capture.

## 12. Terminal states and prohibited transitions

| Terminal state | Rule |
|---|---|
| `PRE_CANDIDATE_NUISANCE_EVIDENCE_SUFFICIENT` | Every frozen pre-candidate assertion precision/acceptance criterion, method-applicability gate, deterministic-integrity gate, and cost-support condition passes at a scheduled look before the cap. Freeze the development outputs and stop accrual. This is not candidate validation, profitability, alpha validation, or executable-EV validation. |
| `DEVELOPMENT_INSUFFICIENT_EVIDENCE` | The hard cap is reached before all required criteria pass, required data/cost evidence is absent, inference assumptions fail, or integrity/outcome lineage cannot be established. Preserve all records and blockers. |
| `DEVELOPMENT_CAPTURE_ABORTED_INTEGRITY` | A preregistered technical/source-integrity stop condition occurs. Preserve partial artifacts and classify affected opportunities; do not repair data by reconstruction or relabel invalid rows as zero. |

No terminal state automatically extends the cap, changes a threshold, creates a trial, reveals locked OOS, qualifies runtime, authorizes orders, or changes `LIVE=BLOCKED`. A new accrual or material policy change requires a new explicit owner decision and versioned contract before its data are acquired or inspected.

## 13. Current launch blockers and disposition

| Gate | Current status |
|---|---|
| Owner S2 policy | Approved and persisted; numeric effects/buffers remain evidence-scaled. |
| Adaptive design | Approved; conditional MBB/finite-family method selected and owner coverage fixed at `0.95`; the registry-to-`K` algorithm and owner P*/data-quality tolerances/claims are defined. Bootstrap implementation controls, look vector, and cap remain incomplete. |
| Pre-candidate assertion family | `OWNER_POLICY_FROZEN / SYMBOLIC_FAMILY_ONLY`; inventory has 51 lifecycle entries. `K=3J+K_cost`; numeric `K` is unresolved until `J` and qualifying cost-bound evidence are frozen. Numeric prefix-grid materialization requires prospective outcome ingestion. |
| P* proper-score and readiness policy | CRPS on prequential physical log returns is selected; relative prefix rule, every-prefix calibration policy, unavailability gate, and descriptive-only absolute CRPS role are frozen. Numeric grid materialization and empirical adequacy remain unresolved. |
| Cost precision support | `COST_PRECISION_FRACTION=0.25`; no qualifying component-specific finite `B_c` is frozen, so `K_cost=UNRESOLVED` and any required unsupported component is insufficient evidence. |
| Numeric hard cap | Unresolved; no owner time/opportunity budget or exact-profile storage bound is recorded. |
| Narrow public capture profile | `OV1_S2_NARROW_DEVELOPMENT_CAPTURE_V1` is defined and fixture-tested; causal ATM pre-arm/cutoff semantics are resolved. It is not launch-ready because the stress trade-trigger policy and prospective outcome ingestion remain blocked. The broad pilot is not an acceptable substitute. |
| Derivative multi-session materializer | Implemented for verified derivative sessions; no accrual sessions exist. |
| Official outcome authority | Implemented for committed public evidence; future response ingestion is not established. |
| Required execution economics | Contract defined but incomplete/repairable. Marketable visible-depth is the public research baseline; the cost evaluator is implemented; current daily delivery-fee applicability is resolved prospectively while historical effectivity remains partial; impact/legging/markout are stress-only, actual fill probability is unvalidated, and the profile's capture path remains blocked. |
| Strategy trial / production ledger | No S2 strategy trial; ledger remains `PASS_EMPTY`. |
| Accrual / OOS / LIVE | Accrual `NOT STARTED`; locked OOS `UNTOUCHED`; validated alpha `NO`; validated executable EV `NO`; `LIVE=BLOCKED`. |

**Disposition:** this is a development-only, nonlaunch contract, not a launch-ready capture authorization. `OWNER_POLICY_FROZEN / SYMBOLIC_FAMILY_ONLY`; `DEPENDENT_NUISANCE_METHOD_RESOLVED`; `FINITE_REPEATED_LOOK_METHOD_RESOLVED`; `NUISANCE_COVERAGE_POLICY=OV1_S2_NUISANCE_POLICY_V1 / OWNER_APPROVED / 0.95`; `PSTAR_POLICY=OV1_S2_PRE_CANDIDATE_PSTAR_POLICY_V1 / OWNER_APPROVED`. The prefix/cohort method and policy are frozen, but numeric grid materialization requires prospective outcome ingestion. Bootstrap implementation controls, `B_c` evidence, and the numeric cap remain unresolved; the stress trade-trigger sampling window is separately frozen, though no capture transition is implemented. The production strategy trial ledger remains `PASS_EMPTY`; no capture, accrual, or trial is authorized or started here. `PSTAR_ADEQUACY=NOT_ASSESSED`; candidate remains unfrozen; `LIVE=BLOCKED`. **Exactly one next method action:** IMPLEMENT ONLY THE GENERAL PROSPECTIVE BTC_USDC DELIVERY-OUTCOME INGESTION PATH WITH DETERMINISTIC FIXTURES. DO NOT CAPTURE.
