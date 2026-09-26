# OV1 Volume IV — Research & Validation Protocol

## Purpose

Prevent attractive but non-reproducible options backtests from becoming live strategies.

## Hypothesis lifecycle

```text
IDEA
→ PREREGISTERED
→ DEVELOPMENT
→ WALK_FORWARD
→ COST_STRESS
→ PARAMETER_STABILITY
→ LOCKED_OOS
→ PAPER
→ SHADOW
→ TINY_LIVE_ELIGIBLE
```

Each transition requires an evidence receipt.

## Trial ledger

Each trial records:

```text
hypothesis_id
parent_hypothesis
strategy_family
economic rationale
dataset identity
feature/model versions
parameter search space
trial count
cost/fill model
validation windows
metrics
failure modes
result
decision
```

Failed trials remain in history.

## OOS contract

If humans or AIs inspect a locked OOS result and use it to change a rule, that sample is no longer locked. A new untouched period is required.

## Baselines

Every advanced model must compete against no-trade/cash and simple reference models under identical fees/fill assumptions.

## Leakage controls

- purging/embargo for overlapping horizons;
- `available_to_strategy_time` gating;
- versioned historical contract/fee rules;
- no revised future news/event values;
- no survivor-only contract selection.

## Multiple testing

Record total effective trials. Use DSR/PBO/CSCV or other justified controls where appropriate. Parameter plateaus are preferred to sharp optima.

## Strategy tournament

S1–S7 use the same test harness, cost model, and promotion metrics. No family may receive a more favorable execution assumption simply to improve its ranking.

## Promotion metrics

At minimum:

```text
net expectancy
geometric growth
max drawdown
CVaR
ruin probability
cost drag
non-fill rate
parameter sensitivity
regime/event segmentation
capacity
calibration
```

No single Sharpe or win-rate threshold is enough.
