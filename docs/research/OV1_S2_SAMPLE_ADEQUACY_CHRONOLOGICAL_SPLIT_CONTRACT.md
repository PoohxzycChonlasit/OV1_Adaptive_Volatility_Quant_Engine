# First S2 Experiment: Sample Adequacy and Chronological Split Contract

**Disposition (current):** the owner-approved `OV1_S2_PRE_CANDIDATE_PSTAR_POLICY_V1` mapping is persisted; development remains pre-candidate structure/P*/cost/data-quality work only. The companion accrual contract is V3 and classifies candidate-specific planning moments after final rule freeze. The prefix/cohort rules and owner precision/acceptability policy are frozen, while numeric grid materialization depends on the missing prospective outcome-ingestion path. `J`, `K_cost`, `K`, `L`, `H`, look vector, and sample counts remain unresolved. P* adequacy is not assessed. No S2 strategy trial is registered and no data has accrued.

**Design-contract origin:** clean `task/ov1-001-historical-live-readonly-feasibility` at HEAD `2a9283094a97cef430457012b98cefce91978771`.
**Policy-resolution review:** started from clean HEAD `e451f02183d3cd9f0a3447e515503fc6a34f4ded` on the same branch.

**Candidate design intent:** `S2_DAILY_09UTC_MINIMUM_LOT_ATM_LONG_STRADDLE_TO_DELIVERY_NO_HEDGE`.

## Owner-approved S2 research policy (effective 2026-10-07)

The owner explicitly approved policy ID/version `OV1_S2_RESEARCH_POLICY_V1` with the following fixed fields:

| Field | Frozen value |
|---|---|
| Joint false-promotion alpha | `0.025` |
| Joint power target | `0.90` |
| Primary inference | `ONE_SIDED` |
| Joint promotion gate | `INTERSECTION_UNION` |
| Planning-effect structure | `SEPARATE` |
| Development design | `ADAPTIVE_NUISANCE_ESTIMATION_WITH_HARD_CAP` |

After a final candidate policy is frozen, its two mandatory co-primary contrasts are `D_cash = candidate - cash` and `D_always = candidate - same-date, identically-costed always-enter ATM straddle`. Promotion requires both `LCB_cash > B_cash` and `LCB_always > B_always`. The IUT alpha applies to that single candidate's conjunctive gate; it does not control an expanded candidate family. No such candidate or contrast is currently frozen.

`delta_cash` and `delta_always` are separate, positive, evidence-scaled planning effects above their respective `B_j` boundaries, but remain `UNRESOLVED / NOT NUMERIC`. `B_cash`, `B_always`, cost uncertainty, and model-risk reserve also remain evidence-derived and nonnumeric. No nuisance confidence level, precision tolerance, look count, capture duration, or hard-cap number is implied by alpha or joint power. `N_dev`, `N_validation`, and `N_locked_oos` remain unresolved.

The adaptive design is the development stage of the existing two-stage nuisance-estimation-then-freeze-sample-size design. It does not introduce adaptive efficacy testing. The companion [development nuisance-accrual contract](OV1_S2_DEVELOPMENT_NUISANCE_ACCRUAL_CONTRACT.md) defines its permitted estimands, stopping boundary, and unresolved pre-capture fields. This policy decision does not register the S2 strategy trial or authorize capture.

## Decision and current evidence

The overall design is **two-stage nuisance estimation followed by frozen validation and locked-OOS sample counts**. The owner selected adaptive nuisance estimation with a hard cap for the development stage. Development-only data may estimate only the registered nuisance quantities and execution-cost uncertainty; later counts and methods must be frozen before validation and locked OOS begin. No OOS observations will be used to select sample size, variance, dependence, cost, or model parameters.

This selects a design class, not a numerical plan. The counts cannot be set yet:

```text
NUMERIC_SAMPLE_COUNTS_REQUIRE_BOTH
SAMPLE_ADEQUACY_METHOD=TWO_STAGE_NUISANCE_ESTIMATION_THEN_FREEZE_N
N_dev=N_validation=N_locked_oos=N_total=UNRESOLVED
```

The owner choices of alpha, joint power, one-sided IUT, separate planning effects, adaptive nuisance-estimation design, and pre-candidate P*/data-quality precision policy are resolved. Numeric planning effects, the look schedule and hard cap, bootstrap implementation controls, and evidence-dependent cost inputs remain incomplete. The executable-edge buffer and model-risk reserve are evidence-derived, not owner-set numeric amounts. Development may estimate only the frozen pre-candidate nuisance family: P* prefix noninferiority/calibration claims, overall technical unavailability, qualifying public cost-component uncertainty, and method-applicability diagnostics. Candidate means are prohibited; candidate one-lot variance and paired `D_cash`/`D_always` variance/covariance/dependence are post-freeze planning quantities only. Existing synthetic tests are not observations for any of these quantities.

Current repository evidence says official BTC-USDC delivery outcomes and the delivery-price P* payoff path are implemented and deterministically tested; delivery P* is not empirically validated. The current delivery P* type records `sample_adequacy=NOT_ASSESSED`, and a synthetic one-outcome distribution is accepted to test the contract. That is not an adequacy threshold. The generic physical-return tolerance of three observations is a software floor for a different estimator, not a sample-size rule for this candidate. The readiness note recorded against an earlier HEAD is historical where it says delivery P* is absent; its still-relevant economic and capture prerequisites remain independently unresolved until verified for a later task.

The production research ledger was verified `PASS_EMPTY` at the original design review: zero hypotheses, plans, trials, attempts, OOS locks, and OOS accesses. The current policy-resolution review separately verifies the ledger; neither check establishes data adequacy or validates the candidate.

## Three distinct adequacy questions

### P* distribution adequacy

Define two distinct quantities: `N_Pstar_train`, the number of unique official outcomes in the immutable pre-accrual training snapshot and strictly available before each forecast, and `N_Pstar_eval`, the number of unique forecast/outcome dates in the common evaluation cohort. The frozen grid is built from a hash-bound training snapshot of attested, unique, exact-horizon `btc_usdc` official-delivery return pairs. If the snapshot has `M >= 2` pairs, its grid is `1, 2, 4, ...`, with `M` appended if needed; the snapshot identity, freeze time, `M`, and complete finite grid are fixed before evaluation scores are inspected. `M` is not extended from the end of accrual. Each `m` uses the first `m` pairs in the fixed oldest-to-newest expiry order, with strict `outcome_availability_utc < forecast_decision_time_utc` rechecked.

All prefixes share one frozen evaluation-date cohort: every grid prefix must be causally constructible; the same later official outcome must be valid, available, and source-integrity verified; and decision, expiry, exact horizon, model version, outcome identity, and realized return must match across prefix scores. Missing any prefix excludes the entire date with a preserved reason code; do not impute. Membership cannot depend on CRPS, which prefix wins, market regime, or candidate economics. The cohort rule is frozen, but the numeric grid and actual cohort are not materialized because the repository lacks a complete hash-bound pre-accrual pair snapshot; the general prospective official-outcome-ingestion path is still absent.

For each smaller prefix and common-cohort date, define `Z_i,j=CRPS_i(m_j)-1.10*CRPS_i(m_J)` with `rho_NI=0.10`. Pass only when the family-adjusted one-sided MBB upper confidence bound for `E[Z_j]` is `<=0`. Do not divide by reference CRPS or add epsilon: a zero reference allows zero excess, and a near-zero reference allows proportionally small excess. The comparison subfamily contributes `J-1` scalar assertions, not all pairs. Full-calendar-day MBB resamples all prefix scores and their shared outcome together; calendar gaps remain visible. See the normative [V3 prefix and cohort implementation contract](OV1_S2_DEVELOPMENT_NUISANCE_ACCRUAL_CONTRACT.md#frozen-finite-training-prefix-grid) and deterministic fixtures in `tests/test_s2_pstar_prefix_method.py`.

For each eligible 09:00 UTC forecast, the physical target is the official next-expiry delivery-price log return

```text
X_i = ln(delivery_price_i / decision_reference_index_price_i)
```

The forecast distribution must use only earlier outcomes whose `outcome_availability_utc` is strictly before that forecast's decision cutoff. **CRPS on physical log returns is the selected proper distributional score.** For empirical forecast scenarios `r_k` with probabilities `p_k` and realized return `x`, compute `sum_k p_k*abs(r_k-x) - 0.5*sum_k sum_l p_k*p_l*abs(r_k-r_l)`. CRPS is strictly proper for distributions with finite first moment; the target law's finite-first-moment condition has not been established. The absolute pre-candidate CRPS mean is a descriptive model-risk input, excluded from `K`; `ABSOLUTE_CRPS_QUALITY_THRESHOLD=NOT_REQUIRED_PRE_CANDIDATE`. Calibration is launch-critical at every frozen prefix for central-interval levels `q in {0.50,0.80}`. The full family-adjusted two-sided MBB coverage interval must lie inside `[q-0.10,q+0.10]`. 95% tail calibration is descriptive only and is not an acceptance/readiness criterion. Do not create arbitrary PIT bins. Randomized PIT remains descriptive and outcome-independent. A P* sample count or successful construction is not adequacy. The CRPS selection follows Gneiting and Raftery, [Strictly Proper Scoring Rules, Prediction, and Estimation](https://doi.org/10.1198/016214506000001437); calibration diagnostics follow Gneiting, Balabdaoui, and Raftery, [Probabilistic Forecasts, Calibration and Sharpness](https://doi.org/10.1111/j.1467-9868.2007.00587.x), and Brockwell, [Universal Residuals: A Multivariate Transformation](https://doi.org/10.1016/j.spl.2007.02.008).

### Development and model-selection adequacy

The current development stage may examine only predeclared structure, source/data-quality, P* training/score/calibration, and component-wise cost evidence. It may estimate nuisance quantities in that pre-candidate registry, but it has no frozen candidate rule and does not evaluate candidate or baseline net values, paired strategy means, or profitability. Development is not OOS and can never be relabeled as OOS. Any material strategy or candidate result that is later inspected and influences a design must enter normal research-governance lineage; it cannot be relabeled as nuisance-only work.

The pre-candidate development count must support the frozen precision requirements for P*, the all-cause technical-unavailability rate, and only those component-wise cost quantities required by the later economic rule. Candidate-specific one-lot variance, `D_cash`/`D_always` variance, paired covariance, and long-run covariance are not in the adaptive stop family. Only after the final candidate is frozen may a separate, one-time planning calculation derive those quantities from development history for validation/OOS sizing. That calculation must not inspect or report development candidate means, LCBs, cumulative P&L, or profitability, and it must carry candidate-selection and nuisance-estimation uncertainty into the planning record. A three-observation implementation floor is not an adequacy requirement.

### Locked-OOS strategy adequacy

The future strategy object is the final frozen candidate policy's net value per valid scheduled daily opportunity, including valid economic no-entry outcomes, after the frozen executable-price, fee, settlement, impact, non-fill/legging, and uncertainty treatment. The current design intent has not yet specified that candidate policy, so this object is not evaluated during current development. It is not win rate, Sharpe alone, or forecast RMSE.

For opportunity date `i`, define candidate net value `C_i` under the frozen one-lot policy, cash value `K_i=0`, and same-date always-enter-straddle net value `A_i`. The co-primary contrasts are:

```text
D_cash,i   = C_i - K_i
D_always,i = C_i - A_i
```

`C_i` and `A_i` use the same scheduled date, instrument rule, and frozen cost methodology. They are net of applicable costs and penalties, with every model-risk reserve charged exactly once. The structural definition of `A` is fixed in `OV1_S2_DEVELOPMENT_NUISANCE_ACCRUAL_V3`: same eligible date/cutoff, metadata-selected expiry and ATM strike, minimum common call/put quantity, same books and marketable visible-depth execution, fee/cost treatment, settlement, and official outcome. Its return is not measured. Valid economic abstentions and complete all-leg no-fills can be zero-position policy outcomes only after the final candidate is frozen. Invalid/missing inputs, P* warmup/history insufficiency, incomplete execution evidence, or unavailable outcomes are unavailable paired observations, not zero returns and not economic abstentions.

The current candidate lacks a frozen TRADE-versus-ABSTAIN rule. The older “conservative P* expected payout exceeds executable costs and reserve” wording is a proposal, not a complete rule: P* adequacy, uncertainty adjustment, and reserve derivation remain unresolved. Future candidate identity must be proven with identical valid evidence where the frozen candidate economically abstains and `A` enters. A fixture where both always enter must classify as a baseline collision; technical invalidity or P* warmup must not create a difference. Whenever both `C` and `A` enter, their date, cutoff, expiry, strike, quantity, call/put legs, books, execution mode, cost model, fee truth, and settlement must be identical. The final rule must be frozen after nuisance development and before validation. No numeric edge threshold is selected here.

### Joint hypotheses and exact promotion logic

For `j in {cash, always}`, let `mu_j=E[D_j]` and let `B_j` be that contrast's evidence-derived required buffer under the frozen cost and uncertainty methodology. The co-primary hypotheses are:

```
H_0 = (mu_cash <= B_cash) OR (mu_always <= B_always)
H_1 = (mu_cash > B_cash) AND (mu_always > B_always)
```

The primary claim is one-sided: form a dependence-aware one-sided lower confidence bound `LCB_j` for each paired mean contrast and promote only if both `LCB_cash > B_cash` and `LCB_always > B_always`. The false-promotion event is a promotion when either required economic condition is false, i.e. when `mu_cash <= B_cash` or `mu_always <= B_always`.

This is an intersection-union test (IUT). Test each co-primary component at the owner-selected level `alpha` and require both to reject. Under the union null, at least one component null is true, and the probability of rejecting both is no greater than the type-I error of that true component; therefore the joint false-promotion probability is bounded by `alpha` without a Bonferroni split between these two mandatory gates. This argument does not require independence between the contrasts. It does require valid component tests under the frozen dependence method.

The IUT only handles the single candidate's two conjunctive gates. It does not control false promotion across searched candidate variants, hypotheses, or additional primary claims. Any expanded search family requires a separately frozen multiplicity procedure consistent with the production ledger before its results are inspected. The current design intent remains one candidate and the ledger remains empty.

`B_j` is not a number the owner may choose here. The cost model and model-risk reserve must be represented once in the net-value/cost accounting; the lower bound handles sampling uncertainty; and `B_j` is the residual, evidence-derived safety buffer required by Volume II. Unknown applicable costs remain unknown and block an economic PASS.

The owner-set minimum useful planning effect `delta_j > 0` is the mean excess over the test boundary at which the design must attain its joint power target: `mu_plan,j = B_j + delta_j`. Thus the total planning mean relative to zero is `B_j + delta_j`, while the effect separation in the one-contrast sample-size formula is `delta_j`. It is not an extra hurdle silently added to the pass rule. If the owner instead wants an additional materiality margin in the promotion hurdle, that boundary and a distinct planning alternative above it must both be stated before sample sizing; power at the boundary itself is not a meaningful target.

## Sample-size inputs

| Input | Current classification | Evidence / consequence |
|---|---|---|
| Outcome horizon and always-enter structural baseline | `CANONICAL_FIXED / CANDIDATE POLICY DEFERRED` | The design is the scheduled 09:00 UTC decision to official next-expiry delivery outcome; the always-enter ATM minimum-lot structure and paired cost assumptions are defined in accrual contract V3. Exact timestamps govern; delivery, not the 08:00 point index, is the payoff target. No candidate one-lot policy or paired candidate estimand exists until its post-development freeze. |
| Joint false-promotion tolerance `alpha` | `OWNER_APPROVED` | `0.025` for this single-candidate IUT claim. |
| Desired power for the joint event `1-beta` | `OWNER_APPROVED` | `0.90` for both gates passing at the separate frozen planning-effect vector. |
| Primary direction | `OWNER_APPROVED` | `ONE_SIDED`; use one-sided lower bounds and preserve the full signed outcome distribution. Descriptive two-sided summaries do not replace the promotion gate. |
| Error control for the two co-primary gates | `OWNER_APPROVED` | `INTERSECTION_UNION` at the selected alpha; no Bonferroni adjustment between these two mandatory conjunctive requirements. |
| Multiplicity across candidates/variants | `OWNER_RESEARCH_POLICY` | One structural design intent is recorded, but no candidate policy or formal trial is frozen. Before validation, freeze the exact candidate family and multiplicity adjustment; ledger lineage never resets. |
| Minimum useful planning effects `delta_cash` and `delta_always` | `OWNER_APPROVED_STRUCTURE / NUMERICALLY_UNRESOLVED` | `SEPARATE`, positive USDC-per-scheduled-opportunity planning effects above `B_j`, evidence-scaled and not numeric. They cannot be chosen from the observed development or OOS mean. |
| Development nuisance precision/stopping policy | `OWNER_APPROVED_DESIGN / POLICY_FROZEN` | `ADAPTIVE_NUISANCE_ESTIMATION_WITH_HARD_CAP`; the P* policy and symbolic `K=3J+K_cost` are frozen. Numeric `J`, `K_cost`, look vector, and cap remain unresolved; only pre-candidate nuisance evidence is permitted. |
| Validation stability tolerance | `OWNER_RESEARCH_POLICY` | Freeze before validation begins. Actual stability and calibration results are measured in their declared chronological validation data; do not choose tolerance after inspecting validation outcomes. |
| P* proper-score identity | `METHOD_SELECTED` | CRPS on prequential physical log returns; this selects a score only. The P* object's `sample_count` is descriptive only and cannot set adequacy. |
| P* training-prefix and calibration policy | `OWNER_APPROVED / OV1_S2_PRE_CANDIDATE_PSTAR_POLICY_V1` | Relative noninferiority uses `Z=CRPS_small-1.10*CRPS_reference`; calibration levels `(0.50,0.80)` apply to every prefix with full adjusted intervals inside `q +/- 0.10`. Absolute CRPS quality threshold is not required pre-candidate; no empirical adequacy follows from policy alone. |
| Maximum technical-unavailability rate | `OWNER_APPROVED / OV1_S2_PRE_CANDIDATE_PSTAR_POLICY_V1` | One all-cause union-rate assertion; pass only when the family-adjusted one-sided MBB upper bound is `<=0.05`; `tau_unavailable=NOT_REQUIRED`. |
| Evidence-derived executable-edge buffer `B_j` | `EVIDENCE_DERIVED_DEVELOPMENT` | Derive under the frozen canonical cost/uncertainty method. Volume II prohibits an arbitrary numeric buffer. Do not subtract any cost or reserve twice. |
| Model-risk reserve | `MODEL_RISK_DERIVED` | Derive from model/evidence uncertainty under a frozen role and accounting rule. Its current numeric value is not established. |
| Execution-cost uncertainty | `COST_MODEL_DERIVED` | Derive under a frozen execution-cost model. Fee applicability, residual impact, multi-leg/legging treatment, and adverse-selection calibration remain incomplete; missing costs are not zero. |
| Candidate net-value variance | `POST_DEVELOPMENT_CANDIDATE_FREEZE / PLANNING ONLY` | Derive once from development history only after the final rule is frozen. It is not in the current development stop family and is not candidate-performance evidence. |
| Paired contrast variances and baseline covariance | `POST_DEVELOPMENT_CANDIDATE_FREEZE / PLANNING ONLY` | Derive paired `(D_cash,D_always)` quantities only after final candidate freeze, retaining identical dates and paired statuses; never substitute unpaired marginal variances. |
| Candidate/paired serial dependence and long-run covariance | `POST_DEVELOPMENT_CANDIDATE_FREEZE / PLANNING ONLY` | Derive only after final candidate freeze under a separately predeclared one-time planning method. Preserve calendar gaps; IID behavior is not assumed. |
| Valid-opportunity, missing-outcome, and no-fill rates | `EVIDENCE_DERIVED_DEVELOPMENT` | Preserve every scheduled disposition. Only after final policy freeze can valid rule-based abstentions and complete simulator-established no-fills be policy outcomes. P* warmup and insufficient execution evidence, including insufficient depth, are unavailable and not imputed as zero. No-fill cost impact also belongs to the cost model. |
| P* score dispersion/calibration stability | `EVIDENCE_DERIVED_DEVELOPMENT` | Estimate prequentially from development forecast/outcome pairs only, against criteria frozen before evaluation. |
| Tail, weak-dependence, stationarity, and finite-variance adequacy | `UNKNOWN` | Assess only from eligible development evidence. If the chosen method's assumptions cannot be defended, return `INSUFFICIENT_EVIDENCE`; do not switch to IID, winsorize, pool unmodeled regimes, or select an arbitrary N. |
| Exact confidence multiplier and numeric sample counts | `UNKNOWN` | The multiplier depends on the frozen inference method and valid evidence. `N_dev`, `N_validation`, and `N_locked_oos` remain unresolved; the approved alpha/power/effect structure alone does not produce counts. |

## Formula review and selected estimation procedure

For one paired contrast `D_i`, the familiar approximation

```text
N_eff >= ((z_(1-alpha) + z_(1-beta)) * sigma_D / delta)^2
```

is valid only as an approximation for one one-sided mean contrast with a finite, stable variance and an approximately normal sampling distribution. Here the null boundary is `B_j` and the planning alternative is `B_j+delta_j`, so the formula's effect separation is `delta_j`. `sigma_D` must be the standard deviation of the **paired difference** for the selected baseline. It is not the candidate's marginal payoff standard deviation when the candidate is compared with always-enter. The formula also assumes independent observations unless `N_eff` is explicitly adjusted. It does not by itself size the development or P* calibration samples, and it does not establish joint power across both mandatory baseline gates.

For an ordered daily contrast series, let `gamma_k` be its lag-`k` covariance and `Omega = gamma_0 + 2 * sum(gamma_k)` its long-run variance under the declared dependence model. The variance of the sample mean is approximately `Omega/N`; the information-equivalent count is `N_eff = N * gamma_0 / Omega` when both terms are positive. Positive serial dependence reduces effective information. This is a variance-equivalent diagnostic, not a new integer observation count. With paired contrasts, estimate `Omega` for each paired difference. Preserve actual calendar gaps rather than treating missing dates as adjacent observations.

For the always-enter comparison, the paired variance is `Var(C-A)=Var(C)+Var(A)-2*Cov(C,A)`. This is why the same dates are required and why `sigma_D` cannot be replaced with either marginal standard deviation.

The operating design is:

1. Before data accrual, freeze the owner-selected `alpha`, joint power, positive planning effects, cost accounting, MBB implementation controls, finite look schedule, hard cap, and evidence-supported cost bounds. The owner-approved P*/data-quality estimands and acceptance rules are fixed by `OV1_S2_PRE_CANDIDATE_PSTAR_POLICY_V1`; materialize their source-bound grid and concrete assertion registry only when the required evidence is available. Freeze the method for deriving `B_j`; derive numeric values only from appropriate evidence. Numeric edge thresholds remain unfrozen.
2. Use development only for the pre-candidate structure/P*/cost/data-quality nuisance registry. Estimate no candidate net value, paired strategy mean, edge, LCB, or profitability. Keep development permanently out of validation and locked-OOS access controls.
3. After nuisance development closes, freeze the final causal candidate decision rule without development profitability selection. Then derive candidate-specific variance/covariance/dependence once from development history for planning only, under the separately predeclared method and with its uncertainty/selection limitations explicit. Freeze validation/OOS counts, ranges, estimands, and inference before validation begins. Use date-paired dependence-aware inference on `(D_cash,D_always)` only in validation and locked OOS; it remains conditional on the dependence assumptions, and a failed diagnostic means no numeric plan, not an IID fallback.
4. Freeze `N_validation` and `N_locked_oos` from development-only nuisance estimates and policy inputs before either block is inspected. Freeze the exact split/hash and the final code/config/model/cost identities before OOS is opened. No variance, block-length, cost, or effect re-estimation may use locked-OOS outcomes.
5. Treat development/validation redesign as development history. Preserve every material result and increment trial lineage as required. Once the OOS result is revealed, any design change retires that interval for that hypothesis; a later OOS claim needs a new untouched future interval.

This remains **two-stage nuisance estimation then freeze N**. The owner has selected an adaptive, hard-capped development stage rather than fixed development N. Validation and locked-OOS counts remain fixed after the nuisance estimates and all policy/method inputs are frozen. This is not sequential efficacy testing. Any repeated-look uncertainty procedure must be valid over the complete preregistered look schedule; ordinary pointwise intervals cannot be repeatedly checked and treated as if only one look occurred. The one-sided IID formula is an arithmetic cross-check only, not the final count calculation. The future dependence-aware planning procedure must be implemented and deterministically verified before it is treated as executable.

The dependence-aware choice is grounded in block-bootstrap methods for stationary/weakly dependent time series, not a claim that this candidate's series meets those assumptions. See Künsch's original treatment of bootstrap inference for general stationary observations and Politis–Romano's stationary bootstrap. The development diagnostics and a frozen failure rule must establish whether this method applies to the observed sequence; otherwise no pooled N is justified.

The owner selected adaptive nuisance stopping with a hard cap. At prescheduled looks, evaluate only the registered nuisance precision, data-quality, cost-support, and P* adequacy criteria using an uncertainty procedure valid over that complete look schedule. The companion accrual contract records the conditional MBB procedure, finite-look Bonferroni control, owner nuisance-family coverage `0.95`, and the fixed P*/data-quality tolerances. The numeric look schedule and cap, MBB implementation controls, and qualifying cost bounds remain unresolved and block capture. Do not use candidate profitability. At cap without all criteria met, record `DEVELOPMENT_INSUFFICIENT_EVIDENCE`; do not extend automatically or relax thresholds.

### Illustrative policy sensitivity — not an OV1 sample count

`ILLUSTRATIVE / NON-EMPIRICAL` only. For a transparent sensitivity calculation, assume two independent, equally precise one-sided normal gate statistics; each has planning effect-to-standard-deviation ratio `delta/sigma=1`; and the desired joint power is the product of the two equal marginal powers. Then each marginal target is `sqrt(joint_power)` and the one-contrast effective-count approximation is `ceil((z_(1-alpha)+z_(sqrt(joint_power)))^2)`. This simplifying independence assumption is not evidence about OV1 and is not the selected final power method.

| Per-gate `alpha` | Joint power 0.80 | Joint power 0.90 | Joint power 0.95 |
|---:|---:|---:|---:|
| 0.050 | 9 | 11 | 13 |
| 0.025 | 11 | 13 | 16 |
| 0.010 | 13 | 16 | 19 |

These are synthetic effective counts under the stated standardized assumptions only. Serial dependence, actual paired covariance, unequal effects, cost uncertainty, missingness, P* adequacy, and finite-sample behavior can change the resulting raw count materially. The actual plan must use development evidence and the frozen joint procedure. No cell is an OV1 numeric N or an implicit policy selection.

### Deterministic synthetic arithmetic checks

These values are hand-check fixtures only; they are not OV1 policy choices or sample counts.

| Check | Synthetic inputs | Expected result |
|---|---|---|
| IID planning formula | `zsum=2.5`, `sigma_D=4`, `delta=2` | `ceil((2.5*4/2)^2)=25` effective observations. |
| Dependence adjustment | Same fixture, design effect `Omega/gamma_0=2` | `N_eff=N_raw/2`; 25 effective observations require 50 raw observations in this illustrative case. |
| Paired baseline arithmetic | `C=[5,4,8]`, `A=[3,6,7]` | `D=[2,-2,1]`, mean paired difference `1/3`, sample variance `13/3`, paired SE `sqrt(13/9) ~= 1.2028`. Unpaired SE is `sqrt(26/9) ~= 1.6997`; the paired date covariance is material. |
| Invalid/missing counting | 8 scheduled dates: 2 filled, 1 valid economic rule abstention, 1 complete all-leg no-fill established by a separately frozen simulator using complete inputs, 1 P* warmup/history unavailable, 1 invalid Q, 1 missing/insufficient-depth book, 1 incomplete delivery | `N_strategy=4` valid completed opportunity outcomes; scheduled denominator 8; unavailable/invalid 4. Do not add the 4 to inferential N or impute an outcome. A valid economic abstention or complete simulated no-fill is zero position value only under the frozen policy and remains in its strategy denominator. P* warmup/history insufficiency and missing/insufficient depth are unavailable, never economic abstentions or no-fills. Partial-leg exposure requires a bounded legging outcome; otherwise the observation is incomplete. |

The first two fixtures are deliberately expressed without assigning `zsum` to an alpha/power convention. The actual formulas are not run with these illustrative inputs as an OV1 sample plan. The added alpha/power table is a separate synthetic sensitivity and likewise is not an OV1 sample plan.

## Owner research policy decision packet

`RESEARCH_POLICY_READY_FOR_OWNER_DECISION` was the historical disposition before the owner's 2026-10-07 response. The option menu below is retained as history only; its alternatives and “no default” statements are superseded by the owner-approved policy at the start of this document. The owner did not set a numeric executable-edge buffer, cost uncertainty, model-risk reserve, variance, covariance, dependence, or validity/missingness estimate.

### 1. Joint false-promotion tolerance

**Question:** What maximum false-promotion probability is acceptable for this one frozen candidate's joint two-baseline claim?

| Choice | Interpretation | Consequence |
|---|---|---|
| `alpha=0.01` | At most 1% component test size under the IUT assumptions | Strictest of these choices; typically requires the largest sample. |
| `alpha=0.025` | At most 2.5% component test size under the IUT assumptions | Intermediate strictness and sample burden. |
| `alpha=0.05` | At most 5% component test size under the IUT assumptions | Least strict of these choices; typically requires the smallest sample. |

These are conventional illustrative policy values, not OV1 canonical facts. They apply to the single-candidate IUT false-promotion event; they are not the probability the strategy is false and do not address an expanded candidate family. **Recommendation:** none; repository evidence does not encode the owner's false-promotion loss tolerance. **Default:** NONE.

### 2. Desired power for the joint promotion event

**Question:** At the owner-declared planning effects for both contrasts, what probability must the design have of passing both gates?

| Choice | False-negative interpretation at that planning vector | Consequence |
|---|---|---|
| Joint power 0.80 | Up to 20% chance of failing to pass both when both planning effects hold | Lowest sample burden among these choices; highest miss risk. |
| Joint power 0.90 | Up to 10% chance of failing to pass both when both planning effects hold | Intermediate sample burden and miss risk. |
| Joint power 0.95 | Up to 5% chance of failing to pass both when both planning effects hold | Highest sample burden; lowest miss risk among these choices. |

Power must apply to the **joint** event. Separate marginal targets do not imply the same joint power; do not infer joint power by multiplying marginal values except in an explicitly labeled sensitivity model. These values are conventions for discussion, not canonical OV1 requirements. **Recommendation:** none; false-negative cost and research-delay tolerance are not quantified. **Default:** NONE.

### 3. Minimum useful planning effects and hurdle semantics

**Question:** What positive minimum useful excess over each evidence-derived buffer should the design be powered to detect?

| Choice | Input format | Consequence |
|---|---|---|
| Shared effect | One positive `delta` used for both contrasts | Simpler policy; assumes the useful increment is the same for absolute value over cash and incremental value over always-enter. |
| Contrast-specific effects | Positive `delta_cash` and `delta_always` | Allows different economic importance for absolute and incremental performance; both must be frozen before development. |
| Defer / keep blocked | Supply neither yet | No sample-size plan or development accrual can start. |

Use **USDC per scheduled opportunity under the frozen minimum-lot policy**, after the same-date execution-cost treatment. Only after final policy freeze, valid rule-based no-entry and complete simulator-established no-fill outcomes with complete inputs remain in its denominator; P* warmup and insufficient execution evidence are unavailable, not zero returns. The planning means are `B_j+delta_j`. Do not use the observed development strategy mean to choose these values.

The recommended interpretation is that `B_j` remains the evidence-derived promotion boundary and `delta_j` defines the planning alternative, avoiding double-counting the buffer or asking the owner to invent it. If the owner intends an extra materiality amount to be part of the actual promotion boundary, record that as a separate threshold and also supply a distinct planning alternative above that boundary. **Recommendation:** adopt the planning-alternative interpretation; this follows the IUT's need for an alternative separated from its null boundary and preserves Volume II's evidence-derived buffer. **Default:** NONE; no numeric effect is selected.

### 4. Development precision, data-quality, and P* adequacy rule

**Question:** Which predeclared rule should end development-only nuisance estimation?

| Choice | Rule | Consequence |
|---|---|---|
| Explicit precision targets | Owner/methods plan sets precision, missingness, cost, and P* score/calibration tolerances plus a look schedule before accrual | Directly interpretable, but many tolerances must be justified and repeated looks need valid intervals. |
| Adaptive conservative rule | Use preregistered time-uniform/simultaneous nuisance confidence sets; at each look compute a conservative joint-power plan over the full set; stop only when frozen P* and data-quality criteria pass and the plan is finite within an approved accrual cap | Avoids arbitrary interval-width numbers, but requires a valid dependence-aware confidence method and a separately bounded accrual cap. |
| Keep blocked | Do not start accrual until an appropriate score, missingness, and precision method is specified | Safest if the adaptive method or its assumptions cannot be defended; delays empirical work. |

**Recommendation:** the adaptive conservative rule, conditional on deterministic method review and a separately approved bounded accrual contract; otherwise keep blocked. It must never stop based on candidate mean, observed profitability, or a favorable interim test. Validation-stability tolerances are a separate `OWNER_RESEARCH_POLICY` item and must be frozen before validation begins; they are not estimated by looking at validation outcomes. **Default:** NONE.

The owner has supplied the policy choices. The companion development-only accrual contract defines the bounded data scope, allowed nuisance estimates, policy-fixed precision rules, unresolved evidence-dependent family/look/cap inputs, and stop conditions. Neither document registers a strategy trial or authorizes data acquisition.

## Chronological development, validation, and locked OOS

### Development

Use the first predeclared chronological block only for the V3 structure/P*/cost/data-quality nuisance registry. Keep the existing empirical official-delivery P* identity fixed; score forecasts prequentially, estimate only its frozen score/learning-curve/calibration claims, record structure/source availability and required component-wise public cost evidence, and preserve failures. Do not compute candidate or always-enter net values, compare means, inspect profitability, or choose an economic entry rule from outcomes. Every forecast must be prequential: inputs satisfy `available_to_strategy_time <= decision_time`; official delivery outcomes included in a P* fit must satisfy the current strict `outcome_availability_utc < decision_time` rule and must not reuse an expiry. Development data is permanently non-OOS. After this nuisance stage closes, the final candidate rule must be frozen without profitability-driven selection before validation.

### Walk-forward validation

Use expanding training histories and later validation blocks in UTC order. At each validation decision, the forecast/model may use only earlier outcomes already available by its issue time. Freeze each fold's code/config, candidate rule, cost-model version, and refit/update cadence before that fold begins. No random shuffling. A predeclared automatic P* refresh using earlier available outcomes is permitted; discretionary threshold/parameter/cost changes are not. Validation may reject or prompt a redesign. If it does, keep those dates as development/model-selection history, register the new plan/version and trial lineage, and reserve a later untouched OOS interval.

### Locked OOS

Before the first locked-OOS input is exposed, bind the exact hypothesis and plan hash, materialized dataset identity, UTC split and OOS range/hash, delivery-P* and strategy code commit, config hash, model and cost versions, candidate/search space, paired baselines, estimands, sample counts, error/power/economic criteria, missing-data rules, and update/refit schedule. The current ledger's `SplitPlan` requires concrete chronological UTC `TimeRange`s and derives `oos_segment_id` from the exact OOS range; no count-only split or date lock exists yet.

The frozen strategy may mechanically update its empirical P* with only earlier locked-period outcomes that have become available before a later locked-period decision, but only if this prequential update rule is fixed in the plan. This is a causal input to the frozen online algorithm, not permission to inspect aggregate OOS performance or retune. Keep OOS artifacts and interim metrics inaccessible to the design team; only the frozen prediction/evaluation pipeline receives the inputs required by the declared rule. After the full block closes, a designated evaluator may reveal the preregistered outputs to authorized reviewers, recording actor, purpose, lineage, and evidence reference through the ledger. No person or model may use interim OOS strategy metrics to alter thresholds, costs, features, search space, or sample size. A reveal followed by any design change contaminates and retires that interval. Never rename or reclassify it as OOS; use a new untouched future interval.

## Purging, embargo, and observations

Represent each row with its issue time, feature source/availability bounds, target interval, official outcome availability, and dataset/session identity. Preserve actual event and availability timestamps.

* At a fold or segment boundary `T`, purge a would-be training row if its target/outcome interval intersects the next evaluation interval, if its outcome is not causally available by the fit/forecast cutoff, or if any required feature/source crosses that cutoff. For official delivery P*, `outcome_availability_utc` must be **strictly earlier** than the forecast decision cutoff, as the current implementation requires.
* Embargo only until all overlapping target/source information is complete and available. Compute the interval from the recorded horizon and actual availability/dependency bounds. Do not impose a generic percentage or a whole-day purge. The 09:00-to-08:00 scheduled target is 23 hours within a 24-hour daily cadence; its nominal gap does not prove the next decision can use the prior outcome, because actual availability may be later.
* A boundary fixture: prior outcome available at next day's 08:59:59 UTC is eligible for the 09:00 P* cutoff; availability at 09:00:00 or later is not. If rows have additional overlapping source/label windows, apply the same interval-intersection rule to those exact windows. Shared expanding history without future information is dependence, not by itself leakage; it affects effective sample size.
* Freeze `purge_window_seconds` and `embargo_window_seconds` to the maximum interval actually required by the registered feature/target/availability windows. If the current row-level dependencies cannot be represented and verified by the split, stop before registration; do not substitute a guessed duration.

Count separately: calendar/scheduled opportunity; causally eligible decision inputs; valid P*/Q calculation; policy signal; modeled order attempt; modeled all-leg fill or simulator-established no-fill; and integrity-valid official delivery outcome. The strategy inferential count is valid, completed scheduled opportunities, not calendar dates, option legs, book records, or only filled trades. The P* forecast-calibration count is valid forecast/outcome pairs under its separately frozen score. Invalid Q, missing/stale books, unbounded or insufficient depth, missing/tampered delivery outcome, causal failure, or source-integrity failure are marked invalid/missing, excluded from inferential N, and included in the scheduled-opportunity availability report. Do not interpolate, replace, or call them zero outcomes. Freeze a maximum missing/invalid rate and a sensitivity or conservative-bound treatment; if the observed pattern exceeds that rule or is plausibly outcome-dependent, return `INSUFFICIENT_EVIDENCE` rather than claiming a complete-case PASS. Only after final policy freeze may a valid rule-based abstention or complete no-fill established from complete inputs be a zero-position outcome in the policy-level denominator; model unresolved partial legging conservatively or mark insufficient evidence.

## Counts, dates, and duration

The required counts are not numerical today:

```text
N_dev = first n satisfying the owner-selected frozen nuisance-precision/stopping rule
N_validation = min n such that every frozen walk-forward stability/calibration precision target is met
N_locked_oos = min n such that development-only power to pass both co-primary gates >= 1-beta at the frozen planning-effect vector
N_total = N_dev + N_validation + N_locked_oos
N_Pstar_train = min prior-history m satisfying the frozen P* learning-curve/calibration criteria
N_Pstar_eval = min m such that the frozen prefix noninferiority and central-interval calibration criteria are met, subject to method-applicability gates
```

Each count means valid observations remaining after the frozen eligibility and purge rules. `N_Pstar_eval` is not substituted for `N_dev` or `N_locked_oos`; the P* forecast score and strategy contrasts are distinct estimands. The `min` conditions are operational only after their tolerances, confidence/error rules, and the development stopping method are frozen. Any scheduled opportunities consumed by boundary purging or invalid/missing data add calendar time but do not increase a segment's inferential count. No numerical fallback or reuse of a software floor is allowed.

Once inputs and counts are resolved, choose a prospective UTC accrual start `T0`, preassign fixed chronological opportunity ranges and a fixed stop date for development, validation, and OOS, compute the exact row-dependency purge/embargo windows, and freeze the `SplitPlan` hash before the relevant evaluation data is inspected. Preserve invalid opportunities; do not extend a block after seeing favorable outcomes. If a fixed block ends short of its required valid count, record `INSUFFICIENT_EVIDENCE`. Because the current ledger requires concrete ranges, the dates and hashes cannot be created until counts and the prospective start are known.

Let `N=N_total`, `P` be scheduled expiry opportunities reserved for required boundary purge/embargo, and `q` be the probability that a non-purge scheduled daily opportunity yields a complete, valid inferential record, estimated only in development. The idealized minimum wall span from the first 09:00 decision to the last 08:00 delivery is:

```text
THEORETICAL_MINIMUM_DURATION = 23 hours + 24 hours * (N + P - 1)
```

This assumes every daily opportunity is usable, no holiday/venue interruption, and no post-delivery availability delay. Under a stationary independent validity approximation only, the expected duration is:

```text
EXPECTED_DURATION ~= 23 hours + 24 hours * (N/q + P - 1) + expected outcome-availability delay
```

`q`, dependence in missingness, holidays, and final availability delay are not measured. No bounded maximum duration is supported. The formula is a planning translation, not an accrual authorization.

## Multiple testing and ledger policy

The design intent currently contains one candidate and the production ledger is empty. The two required baseline contrasts are co-primary gates, not two candidate variants; both must pass under the IUT. The plan must state the owner-selected joint false-promotion tolerance and joint power before registration. Do not select whichever baseline, score, subgroup, or window looks best after inspection. Any additional strategy/threshold/model variant, result-driven search, or material inspected result increments the relevant trial/multiple-testing lineage and requires its own frozen family error-control method. Human and AI results count identically. Preserve failed and rejected attempts. DSR/PBO are not mechanically claimed for one untouched candidate; if the family expands, retain the complete ledger lineage and use a registered overfit-control method appropriate to that expanded search.

Do not create a ledger event in this task. The formal-preregistration disposition is `PREREGISTRATION_BLOCKED_BY_SAMPLE_ADEQUACY_INPUTS`. Candidate execution-economics and capture/materialization prerequisites are additional independent blockers. Current project state remains:

```text
FIRST_PREREGISTERED_CANDIDATE=NONE
DATA_ACCRUAL=NOT STARTED
LOCKED_OOS=UNTOUCHED / NOT DATE-LOCKED
VALIDATED_ALPHA=NO
VALIDATED_EXECUTABLE_EV=NO
RUNTIME_HARDENING=DEFERRED
R4B2_READY=NO
LIVE=BLOCKED
```

## Verification and scope

Method references: [Künsch, “The Jackknife and the Bootstrap for General Stationary Observations”](https://doi.org/10.1214/aos/1176347265); [Politis and Romano, “The Stationary Bootstrap”](https://doi.org/10.1080/01621459.1994.10476870).

At the original design review, starting Git state was clean at HEAD `2a9283094a97cef430457012b98cefce91978771`. The then-recorded preflight, configuration, ledger, scoped-test, and synthetic chronology/pairing checks are historical results for that review.

The original review made no code changes and did not register a trial, acquire/capture data, run replay, inspect locked OOS, evaluate profitability, qualify runtime/resources, access private/account APIs, trade, or alter LIVE authority. The readiness note's older implementation statements are superseded by the current delivery P* implementation; this contract does not claim the still-open capture, cost, or empirical-calibration prerequisites are solved.

### Previous policy and accrual-contract update (historical)

That earlier review started from clean HEAD `e451f02183d3cd9f0a3447e515503fc6a34f4ded` and prepared the now-superseded owner decision packet. The owner supplied the fixed policy values on 2026-10-07. Its documentation-only update recorded those values and linked the separate development nuisance-accrual contract. The final continuity record for that prior task contains its start/final Git state and verification evidence.

No S2 strategy trial or plan was registered, and no data was acquired, captured, replayed, or evaluated. Locked OOS was not inspected. `DATA_ACCRUAL=NOT STARTED`, `LOCKED_OOS=UNTOUCHED`, `VALIDATED_ALPHA=NO`, `VALIDATED_EXECUTABLE_EV=NO`, `R4B2_READY=NO`, and `LIVE=BLOCKED` remain in force.

**Exactly one next action:** follow the next-action decision recorded in `PROJECT_STATUS.md`; do not capture data in this task.

### Current dependent nuisance-method resolution (2026-10-07)

The owner approved `OV1_S2_NUISANCE_POLICY_V1` on 2026-10-07 with `NUISANCE_FAMILY_COVERAGE=0.95`, separate from promotion `alpha=0.025`. The V2 method record selected conditional non-circular moving-block bootstrap and Bonferroni allocation over every frozen assertion and finite look. V3 now defines the exact lifecycle filter for `K`: `alpha_nuisance_tail=(1-C)/(2*K*L)` remains symbolic until the scalar registry and look vector are frozen. The full calendar-day row vector retains explicit calendar/status gaps. Candidate/paired `D_cash`/`D_always` values are excluded from pre-candidate accrual and deferred to a post-freeze, one-time planning calculation. The block length is fixed as `floor(n_grid^(1/3))`, with a supported immediate-neighbor sensitivity check. This is an asymptotic familywise target conditional on stationarity, short-range weak dependence, class-appropriate moments, and adequate diagnostics; it has no exact finite-sample guarantee. Failure or inconclusive applicability means `DEVELOPMENT_INSUFFICIENT_EVIDENCE`; IID fallback is forbidden.

`FINITE_REPEATED_LOOK_METHOD=FINITE_PREDECLARED_LOOKS`; `DEPENDENT_NUISANCE_METHOD=RESOLVED`; `NUISANCE_COVERAGE_POLICY=OV1_S2_NUISANCE_POLICY_V1 / OWNER_APPROVED / 0.95`; `PSTAR_POLICY=OV1_S2_PRE_CANDIDATE_PSTAR_POLICY_V1 / OWNER_APPROVED`. The P*/data-quality acceptance tolerances are frozen; MBB implementation controls, `LOOK_VECTOR`, and `H` remain unresolved. Promotion `alpha=0.025` is separate and not reused. These method choices do not establish P* adequacy, sample counts, a capture profile, or capture authority. Earlier formula-review paragraphs above describe their historical review state and are superseded by this current method resolution.

### Current owner P* / data-quality policy clarification (2026-10-07)

The owner approved `OV1_S2_PRE_CANDIDATE_PSTAR_POLICY_V1`. It fixes `rho_NI=0.10` and the paired per-date noninferiority statistic `Z_i,j=CRPS_i(m_j)-1.10*CRPS_i(m_J)`; each smaller prefix passes only if the family-adjusted one-sided MBB `UCB(E[Z_j]) <= 0`. This does not divide by reference CRPS and uses no epsilon. Absolute CRPS has no pre-candidate quality threshold; its mean is descriptive model-risk input and excluded from `K`.

Calibration uses central-interval levels `(0.50,0.80)` on every frozen prefix and the exact common evaluation cohort. Each full family-adjusted two-sided MBB coverage interval must lie inside `[q-0.10,q+0.10]`, yielding `K_calibration=2J`. The 95% tail calibration is descriptive only and excluded from `K`. One all-cause technical-unavailability assertion passes only when its family-adjusted one-sided MBB upper bound is `<=0.05`; `tau_unavailable=NOT_REQUIRED` and `K_unavailability=1`.

For statistical cost components, CI half-width may be at most `0.25*B_c` only if `B_c` is finite, positive, component-specific, evidence-backed, same-unit, and frozen before accrual. The owner does not choose `B_c`; a missing qualifying bound means `COST_BOUND_UNAVAILABLE -> INSUFFICIENT_EVIDENCE`. No qualifying component-specific bound is currently frozen, so `K_cost=UNRESOLVED`. Deterministic fee/source rules, embedded spread/slippage, no-hedge/funding components, and stress-only residual impact/legging/adverse-selection do not inflate `K` as statistical cost assertions.

The authoritative family is `K=(J-1)+2J+1+K_cost=3J+K_cost`. Numeric `K` remains unresolved until `J` and `K_cost` are materially frozen; `L` and the nuisance allocation `(1-0.95)/(2*K*L)` remain symbolic. `C=0.95`; promotion `alpha=0.025` remains separate; IID fallback is forbidden. No numeric prefix grid, `H`, or `LOOK_VECTOR` is established. `PSTAR_ADEQUACY=NOT_ASSESSED`; the candidate remains unfrozen; no trial or accrual exists; locked OOS remains untouched; `LIVE=BLOCKED`. This clarification grants no capture, trial, promotion, or live authority.
