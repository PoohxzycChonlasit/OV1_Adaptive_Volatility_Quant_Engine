# OV1-000G Bankroll, Treasury, and Risk of Ruin Contract

**Status:** research implementation; independent audit pending. No production risk calibration is claimed.

## Implementation objective and boundaries

The objective is to provide typed, reproducible research references for bankroll conservation, risk-capital feasibility, realistic executable loss, sizing mathematics, drawdown, tail loss, and ruin paths. This matters because NAV, venue equity, and executable risk capital describe different constraints; collapsing them or filling unknowns with trading heuristics can create unsupported size.

In scope: explicit-currency accounting and treasury contracts, exact 000F fill/cost binding, quantity flooring, bounded Kelly and uncertainty references, explicit final-fraction inputs, drawdown/CVaR math, and seeded synthetic ruin scenarios. Out of scope: production calibration, portfolio optimization, strategy tournaments, large jobs, account access, transfers, order sending, and any live/paper authority.

Primary failure modes are unknown reserves treated as zero, overlapping deductions, synthetic economics promoted as real, double-charged execution costs, minimum-size quantity rounded upward, capital tier mistaken for authority, uncalibrated policy values used as defaults, and synthetic paths presented as empirical ruin estimates. Contracts fail closed for incomplete inputs and mark every result non-production eligible.

Verification uses the repository `.venv`: focused vectors, full pytest/unittest, Ruff, formatting, mypy, pip dependency checks, all tracked and generated schemas, deterministic YAML loading, both preserved pilot contracts, market-truth and 000F reports, manifest verification, preflight, and runtime safety status. Expected artifacts are this contract, typed Python modules, deterministic tests, a durable evidence receipt, updated project status/handoff, manifest, and two coherent commits. Success means all checks pass while production parameters remain unset and live/private/order paths remain blocked.

## Scope and current evidence

OV1-000G adds typed accounting snapshots, research sizing math, and a bounded equity-path simulator. It consumes no private account data and sends no orders. The existing Deribit pilots have no strategy trades, 000E P* history is insufficient, and preserved 000F pilot economics remain incomplete. Real return history, Kelly calibration, ruin calibration, production drawdown limits, and production risk fractions are unset.

The implementation uses Python contracts in `src/ov1/risk/`. Persisted JSON or YAML contracts were not added, so no new JSON Schema is claimed. Canonical capital-tier boundaries continue to come from `configs/bankroll_tiers.yaml`; empirical values in `configs/risk_policy.yaml` remain null.

## Bankroll and risk capital

`BankrollSnapshot` keeps total strategy NAV, active trading capital, venue equity, free collateral, locked option value and requirements, reserves, withdrawable profit, open risk, realized P&L, executable unrealized P&L, risk-relevant equity, high-water mark, and drawdown as separate optional values in one explicit currency. These views can overlap and are not summed implicitly. Known open risk must agree with its declared `OpenRiskState`.

`RiskCapitalInputs` requires explicit provenance IDs for the venue working-capital amount and each of five deductions. IDs must be unique ledger-line identities, so a reserve line cannot be counted twice. Open risk must agree with `VERIFIED_ZERO`, `EXPOSURE_PRESENT`, or `UNKNOWN`. Any unknown amount returns `RISK_CAPITAL_INCOMPLETE`; an explicitly evidenced zero is allowed. The calculation is:

```text
venue working capital
- hedge reserve
- fee reserve
- settlement / operational reserve
- open risk
- locked requirements
```

Total NAV, owner net worth, and venue equity alone are never substitutes. Numeric representation bounds match the repository's risk authority limits and are computational safeguards, not financial calibration.

## Treasury buckets

Top-level off-venue reserve, venue working capital, and withdrawable cash are disjoint cash buckets and may not exceed NAV in total. Strategy allocation, hedge reserve, and fee/settlement buffer are suballocations of venue working capital and may not exceed it in total. `profit_lock` is an earmark within the NAV and is not added as a separate cash balance. The contract is always `UNCALIBRATED`; it sets no allocation or payout percentages and performs no transfer.

## Tiers and evidence

Capital tier lookup uses the canonical USD table and requires an explicit `USD` currency. There is no implicit USDC/USD conversion. Tier membership only identifies an organizational capital state. `BankrollResearchDecision` carries `CapitalTier`, `CapabilityState`, and `EvidenceTier` independently. Its output has `production_eligible=false` fixed outside the constructor; a research quantity cannot grant live or paper authority.

## Realistic loss and 000F binding

Loss inputs are denominated in USDC or USD and per BTC. Long-premium loss adds premium debit, additive entry execution cost, modeled exit cost, hedge reserve, and stress reserve. Defined-risk spread loss adds maximum structure loss, expected execution costs, and stress reserve. Delta-hedged gamma loss adds option debit at risk, hedge reserve, hedge fees/slippage, funding/basis reserve, and stress reserve. Direct hand-entered loss vectors are labeled synthetic.

The 000F adapter accepts exact minted `MarketableFill` and `CostBreakdown` types and calls `aggregate_multi_leg_economics`, which checks the causal identity, exact fill digest binding, full-fill state, and versioned component policy. Missing or incomplete applicable costs return an incomplete loss. Actual VWAP is the premium debit and already includes spread/slippage embedded in the fill; the policy's additive cost total is used separately, avoiding a second spread/slippage charge. Synthetic quote or cost evidence remains `SYNTHETIC_SCENARIO`. Even replay-bound output is a reference only and cannot be promoted by this module.

## Quantity and fraction contracts

`floor_quantity` uses exact rational comparisons over Decimal inputs and floors to the supplied BTC quantity step. It checks the minimum after flooring and returns zero when the exchange minimum exceeds budget. It never rounds quantity upward. Missing risk capital, final fraction, or loss returns zero quantity; zero post-deduction risk capital returns `NO_TRADE_CAPITAL_INFEASIBLE`.

Kelly maximizes sample mean `log(1 + fR)` over the caller's explicit nonnegative candidate grid, retains zero as the safe candidate, and rejects candidates with any nonpositive wealth factor. The grid can produce values above one for research analysis; Kelly results are advisory and do not set a final fraction. Fractional Kelly requires caller-supplied `c` in `[0, 1]` and remains `NOT_YET_CALIBRATED`. Robust Kelly is a small explicit stress-set calculation and always reports `ROBUST_SIZING_UNCALIBRATED`.

Every final-fraction ceiling and multiplier is a `FractionInput` with value, source, evidence status, applicability, and calibration state. Missing or uncalibrated production inputs return `FINAL_RISK_FRACTION_INCOMPLETE`. Complete synthetic inputs produce a reference value only. No tier fraction, strategy fraction, multiplier, or production threshold is defaulted.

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

Each bounded `EquityPathScenario` supplies every period's return per risk unit, requested fraction, withdrawal, strategy availability, health states, capital tier, and tail, execution-cost, and liquidity shocks. A scenario may supply all 18 explicit tier fraction caps. Withdrawals reduce equity after trading growth and never trigger a trade. The simulator reports ruin probability, interpolated ending-wealth percentiles, the maximum-drawdown sample, probability of exceeding an explicitly supplied drawdown threshold, recovery time, worst path, median geometric growth, lower-tail growth, and withdrawals that cross the viable-capital floor.

Seeded resampling is labeled `SYNTHETIC_IID_REFERENCE`; hand-authored paths are `SYNTHETIC_SCENARIO_REFERENCE`. Block bootstrap and real empirical simulation are not implemented. The result separately reports `REAL_EMPIRICAL_NOT_AVAILABLE` and `REAL_RUIN_CALIBRATION_INSUFFICIENT`. IID resampling does not model clustering or path dependence and cannot establish a production ruin probability.

## Boundaries

- Live trading remains off; owner live authorization is absent; private execution is unimplemented.
- No account calls, transfers, orders, paper sends, owner runtime run, strategy tournament, or large simulation were performed.
- No profitable strategy, locked-OOS winner, or paper/shadow validation exists.
- The required next gate is `OV1-000G-INDEPENDENT-AUDIT-001`; production calibration requires later executable OOS and paper evidence.
