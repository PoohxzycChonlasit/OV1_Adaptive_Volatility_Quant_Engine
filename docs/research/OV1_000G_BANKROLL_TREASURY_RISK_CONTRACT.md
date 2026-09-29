# OV1-000G Bankroll, Treasury, and Risk of Ruin Contract

**Status:** Explicit authority-contract plan change implemented; independent Audit 001 pending. No production risk calibration is claimed.

## Implementation objective and boundaries

The objective is to provide typed, reproducible research references for bankroll conservation, risk-capital feasibility, realistic executable loss, sizing mathematics, drawdown, tail loss, and ruin paths. This matters because NAV, venue equity, and executable risk capital describe different constraints; collapsing them or filling unknowns with trading heuristics can create unsupported size.

In scope: explicit-currency accounting and treasury contracts, exact 000F fill/cost binding, quantity flooring, bounded Kelly and uncertainty references, explicit final-fraction inputs, drawdown/CVaR math, and seeded synthetic ruin scenarios. Out of scope: production calibration, portfolio optimization, strategy tournaments, large jobs, account access, transfers, order sending, and any live/paper authority.

Primary failure modes are unknown reserves treated as zero, overlapping deductions, synthetic economics promoted as real, double-charged execution costs, minimum-size quantity rounded upward, capital tier mistaken for authority, uncalibrated policy values used as defaults, and synthetic paths presented as empirical ruin estimates. Contracts fail closed for incomplete inputs and mark every result non-production eligible.

Verification uses the repository `.venv`: focused vectors, full pytest/unittest, Ruff, formatting, mypy, pip dependency checks, all tracked and generated schemas, deterministic YAML loading, both preserved pilot contracts, market-truth and 000F reports, receipt-schema validation, manifest verification, preflight, and runtime safety status. Expected artifacts are this contract, typed Python modules, deterministic tests, a durable evidence receipt and its schema, updated project status/handoff, manifest, and two coherent commits. Success means all checks pass while production parameters remain unset and live/private/order paths remain blocked.

## Scope and current evidence

OV1-000G adds typed accounting snapshots, research sizing math, and a bounded equity-path simulator. It consumes no private account data and sends no orders. The existing Deribit pilots have no strategy trades, 000E P* history is insufficient, and preserved 000F pilot economics remain incomplete. Real return history, Kelly calibration, ruin calibration, production drawdown limits, and production risk fractions are unset.

The implementation uses Python contracts in `src/ov1/risk/`. Persisted JSON or YAML contracts were not added, so no new JSON Schema is claimed. Canonical capital-tier boundaries continue to come from `configs/bankroll_tiers.yaml`; empirical values in `configs/risk_policy.yaml` remain null.

## Plan change: explicit domain authority contracts

### Why the prior R1/R2/R3 method was retired

R1 and R2 repaired the then-known runtime type-registry and decision-binding findings. R3 added a captured exact-type registry and lexical captures for issuer serializers, resolver, and digest helpers. Owner-supplied Independent Audit 004 still reproduced three P1 paths: mutable module symbols and late imports could poison canonical types before the first registry capture; replacing module-global `object` could alter risk-capital revalidation; and replacing module-global digest calls could redirect instrument identity. The R3 receipt is classified by Audit 004 as `MATERIAL_DISCREPANCY`.

The three-strike rule retires that registry/anti-monkeypatch design. It is not extended as R4. This record preserves the failed design history and does not claim that Python module globals or arbitrary code in the trusted process can be made tamper-proof by dataclass or type-token checks.

### Trust model and security boundary

Trusted code is OV1 source from the verified repository/commit, its installed and verified dependencies, and code intentionally loaded into the OV1 runtime. Untrusted inputs include market/exchange, account, configuration, owner-entered, saved/replayed, serialized-evidence, network, and future plugin data.

The data-validation boundary checks exact domain input types, explicit field constraints, deterministic calculations, provenance, cross-identities, and fail-closed unknown/synthetic state. Arbitrary Python code already executing inside the trusted OV1 interpreter is outside that boundary because it can replace functions, classes, module globals, networking behavior, and runtime state. Issuance-content checks are correctness and mutation-detection mechanisms for supported APIs; they are not process-integrity security controls.

Before private, paper, or live promotion, runtime code integrity must be established by the release and startup process. A later gate may require known Git/release identity, a clean approved build, locked dependencies, restricted plugin loading, startup verification, and least-privilege credentials. This task does not implement those controls.

### Explicit snapshots and primitive identities

Each risk authority domain projects its own fields in source code. Cross-module values are validated by their owning domain and represented by deterministic child identity strings. No caller-supplied type token, runtime type registry, generic enum capture, generic dataclass recursion, attribute reflection, `__dict__`, or `repr` defines authority.

The snapshot inventory is:

- **Bankroll and treasury:** versioned snapshots enumerate each monetary view, currency, open-risk state, uncalibrated state, and fixed production-false state. Risk-capital input binds bankroll and treasury snapshot identities, capital base, every named deduction and evidence ID, open-risk state, result state, and amount. Risk-capital results retain only that explicit input-snapshot identity.
- **Realistic loss:** structure, currency, amount, explicit component/value pairs, missing components, evidence state, instrument ID, and validated 000F fill/cost source identity.
- **Instrument granularity:** instrument ID, BTC unit, step/minimum, synthetic or replay evidence state, scenario or replay identity, record/sequence/time provenance, instrument state, contract size, and versioned market-truth identity.
- **Final fraction:** state, value, missing inputs, scenario/evidence states, and every `FractionInput` field (`name`, `value`, `source`, `evidence_status`, `applicable`, `calibrated`) in the supplied order.
- **Quantity:** state, risk budget, required loss, quantity, step/minimum, currency/unit, evidence/scenario state, and the five child bindings: risk capital, realistic loss, final fraction, instrument pair, and granularity.
- **Ruin:** explicit threshold identity; simulation currency/start, detached scenario-period inputs, threshold basis/value/currency/evidence and resolved value, source, MDD threshold; and explicit result metrics, path outcomes, worst path, withdrawals, and simulation-specification child identity.
- **Research decision:** its state and decision fields, five validated child identities, explicit identities for optional advisory outputs, risk budget/drawdown, statuses/reasons, and a constant false production-eligibility slot. Construction and revalidation preserve exact five-way equality.

Domain code checks exact canonical enum types before converting them to developer-defined stable strings. `canonical_snapshot_digest` accepts only exact primitive values (`str`, `int`, `bool`, finite `float`, finite `Decimal`, UTC-aware `datetime`, `None`, and tuples of those values); custom classes, enums, lists, mappings, and arbitrary objects reject. Factory field lists are explicit per domain. A stored content digest detects changes through supported value use; it does not protect against arbitrary same-process code execution.

### Decision and failure semantics

Quantity validates each child with its owner and stores only child identities. Decision creation and revalidation compare risk capital, realistic loss, final fraction, instrument, and granularity identities exactly. Equal numeric values or budgets never substitute for identity equality. Unknown remains unknown; synthetic remains synthetic; production eligibility remains false; no quantity is rounded up.

The implementation retires registry-only attacks as security claims. Tests for module-global rebinding inside the OV1 interpreter were removed because they exercise code execution outside the documented data-validation boundary. Supported API tests remain for same-name caller types/enums, fake evidence/calibration, wrong currencies, unissued results, changed issued content, cross-bankroll/fraction/loss/instrument/granularity/specification, unknown values, synthetic promotion, and equal-budget identity substitution.

Independent closure remains pending. The next gate is `OV1-000G-PLAN-CHANGE-INDEPENDENT-AUDIT-001`.

## Bankroll and risk capital

`BankrollSnapshot` keeps total strategy NAV, active trading capital, venue equity, free collateral, locked option value and requirements, reserves, withdrawable profit, open risk, realized P&L, executable unrealized P&L, risk-relevant equity, high-water mark, and drawdown as separate optional values in one explicit currency. These views can overlap and are not summed implicitly. Known open risk must agree with its declared `OpenRiskState`.

The authoritative research derivation accepts one exact `BankrollSnapshot` and one exact `TreasurySnapshot`. They must use the same currency and matching NAV. Treasury venue working capital cannot exceed known NAV, venue equity, or active trading capital. Known hedge-reserve views must agree, and known fee plus settlement reserves must equal the treasury combined buffer. Venue equity is a subset of strategy NAV and cannot exceed it. Other snapshot fields remain separate views unless the contract explicitly establishes a subset relationship.

Risk capital is derived as:

```text
venue working capital
- hedge reserve
- fee reserve
- settlement / operational reserve
- open risk
- locked requirements
```

Total NAV, owner net worth, and venue equity alone are never substitutes for the treasury venue working-capital amount. Any missing required reserve, open-risk amount/state, locked requirement, NAV, or venue equity returns `RISK_CAPITAL_INCOMPLETE`. Open risk must agree with `VERIFIED_ZERO`, `EXPOSURE_PRESENT`, or `UNKNOWN`; caller-supplied zero values are synthetic references and do not establish real account truth. The result binds detached content identities for both input snapshots, every deduction and provenance slot, derived amount, and status. Since no authenticated account-state issuer exists, even a consistent pair is labeled `SYNTHETIC_REFERENCE`. `RiskCapitalInputs` and `derive_synthetic_risk_capital` remain a visibly separate caller-supplied math-fixture path. Numeric representation bounds match the repository's risk authority limits and are computational safeguards, not financial calibration.

## Treasury buckets

Top-level off-venue reserve, venue working capital, and withdrawable cash are disjoint cash buckets and may not exceed NAV in total. Strategy allocation, hedge reserve, and fee/settlement buffer are suballocations of venue working capital and may not exceed it in total. `profit_lock` is an earmark within the NAV and is not added as a separate cash balance. The contract is always `UNCALIBRATED`; it sets no allocation or payout percentages and performs no transfer.

## Tiers and evidence

Capital tier lookup uses the canonical USD table and requires an explicit `USD` currency. There is no implicit USDC/USD conversion. Tier membership only identifies an organizational capital state. `BankrollResearchDecision` carries `CapitalTier`, `CapabilityState`, and `EvidenceTier` independently. Its output has `production_eligible=false` fixed outside the constructor; a research quantity cannot grant live or paper authority.

## Realistic loss and 000F binding

Loss inputs are denominated in USDC or USD and per BTC. Long-premium loss adds premium debit, additive entry execution cost, modeled exit cost, hedge reserve, and stress reserve. Defined-risk spread loss adds maximum structure loss, expected execution costs, and stress reserve. Delta-hedged gamma loss adds option debit at risk, hedge reserve, hedge fees/slippage, funding/basis reserve, and stress reserve. Direct hand-entered loss vectors are labeled synthetic.

The 000F adapter accepts exact minted `MarketableFill` and `CostBreakdown` types and calls `aggregate_multi_leg_economics`, which checks the causal identity, exact fill digest binding, full-fill state, and versioned component policy. Missing or incomplete applicable costs return an incomplete loss. Actual VWAP is the premium debit and already includes spread/slippage embedded in the fill; the policy's additive cost total is used separately, avoiding a second spread/slippage charge. Synthetic quote or cost evidence remains `SYNTHETIC_SCENARIO`. Even replay-bound output is a reference only and cannot be promoted by this module.

## Quantity and fraction contracts

`floor_quantity` uses exact rational comparisons over Decimal inputs and floors to an issued `InstrumentQuantityGranularity` in BTC. Replay-bound granularity is minted only from a verified 000F quote and a causally prior normalized open BTC/USDC option record, with the applicable versioned market-truth facts checked. It binds instrument, quantity unit, amount, sequence, time, replay identity, and truth identity. Synthetic granularity is available only through an explicit scenario factory, and its quantity is always labeled `SYNTHETIC_SCENARIO_QUANTITY`. The result binds the issued risk-capital, loss, final-fraction, and granularity identities together with step, minimum, budget, and quantity. It checks the minimum after flooring and returns zero when the exchange minimum exceeds budget. It never rounds quantity upward. Missing risk capital, final fraction, or loss returns zero quantity; zero post-deduction risk capital returns `NO_TRADE_CAPITAL_INFEASIBLE`.

Kelly maximizes sample mean `log(1 + fR)` over the caller's explicit nonnegative candidate grid, retains zero as the safe candidate, and rejects candidates with any nonpositive wealth factor. The grid can produce values above one for research analysis; Kelly results are advisory and do not set a final fraction. Fractional Kelly requires caller-supplied `c` in `[0, 1]` and remains `NOT_YET_CALIBRATED`. Robust Kelly is a small explicit stress-set calculation and always reports `ROBUST_SIZING_UNCALIBRATED`.

Every final-fraction ceiling and multiplier is a `FractionInput` with value, source, evidence status, applicability, and calibration state. Caller strings, hashes, labels, and `calibrated=True` do not create calibration authority. There is no verified calibration issuer in the current repository, so any non-synthetic assembly returns `FINAL_RISK_FRACTION_INCOMPLETE`; explicit synthetic inputs produce a reference value only. No tier fraction, strategy fraction, multiplier, or production threshold is defaulted. Issued fraction results bind their exact input content and reject copy, replacement, serialization, or mutation as trusted output.

## Drawdown and tail risk

Drawdown is measured against the explicitly supplied risk-relevant equity series:

```text
high_water[t] = max(previous high water, current risk-relevant equity)
drawdown[t] = 1 - current risk-relevant equity / high_water[t]
```

The typed governor takes an explicit synthetic schedule and explicit strategy, model, and execution health. Its multiplier stays in `[0, 1]`, is non-increasing as drawdown thresholds worsen, and becomes zero on any health failure. Every result is marked `UNCALIBRATED_DRAWDOWN_POLICY` and is not production eligible.

VaR uses the inverse empirical CDF at explicit alpha. Expected shortfall is the fractional-weight average of the upper loss tail with mass `(1-alpha) * sample_count`; loss is positive by convention and currency is explicit. This is the same discrete estimator at ties and partial tail boundaries, with a scale-normalized sum to avoid overflow.

## Ruin simulation

Every `RuinThreshold` names its currency, basis, value, and scenario evidence ID. Supported bases are absolute minimum viable capital, strategy capability floor, and an explicit fraction of starting risk capital. No production threshold exists.

Each bounded `EquityPathScenario` supplies every period's return per risk unit, requested fraction, withdrawal, strategy availability, health states, capital tier, and tail, execution-cost, and liquidity shocks. A scenario may supply all 18 explicit tier fraction caps. Withdrawals reduce equity after trading growth and never trigger a trade. Each issued simulation result binds a detached specification containing currency, starting wealth, complete path inputs, source, exact ruin-threshold basis/value/currency/evidence identity and resolved value, and any MDD threshold. The reported result is attested to that specification; changing the threshold or simulation requires a fresh computation. The simulator reports ruin probability, interpolated ending-wealth percentiles, the maximum-drawdown sample, probability of exceeding an explicitly supplied drawdown threshold, recovery time, worst path, median geometric growth, lower-tail growth, and withdrawals that cross the viable-capital floor.

Seeded resampling is labeled `SYNTHETIC_IID_REFERENCE`; hand-authored paths are `SYNTHETIC_SCENARIO_REFERENCE`. Block bootstrap and real empirical simulation are not implemented. The result separately reports `REAL_EMPIRICAL_NOT_AVAILABLE` and `REAL_RUIN_CALIBRATION_INSUFFICIENT`. IID resampling does not model clustering or path dependence and cannot establish a production ruin probability.

## Boundaries

- Live trading remains off; owner live authorization is absent; private execution is unimplemented.
- No account calls, transfers, orders, paper sends, owner runtime run, strategy tournament, or large simulation were performed.
- No profitable strategy, locked-OOS winner, or paper/shadow validation exists.
- Current 000G research decisions expose `production_eligible` as a read-only constant false and use explicit domain snapshots for supported-API content validation. No live or production sizing authority exists. This plan change awaits independent Audit 001; empirical calibration requires later executable OOS and paper evidence.
