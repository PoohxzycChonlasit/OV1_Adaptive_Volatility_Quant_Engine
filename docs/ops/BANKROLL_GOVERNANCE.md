# Bankroll Governance

The canonical 18 capital tiers live in `configs/bankroll_tiers.yaml`.

Three independent dimensions govern permission:

1. **Capital Tier** — money available.
2. **Capability Tier** — contract/liquidity/margin/runtime feasibility.
3. **Evidence Tier** — empirical validation maturity.

Risk percentages are intentionally not frozen in this template. Final sizing must be calibrated from return distributions, uncertainty, CVaR, drawdown, risk-of-ruin, liquidity, and execution evidence.

A $20 account is allowed to output `NO_TRADE` indefinitely. Capital scarcity never authorizes larger-than-policy risk.
