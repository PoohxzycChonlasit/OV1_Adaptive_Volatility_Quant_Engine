# Engineering Groups / Agent Roles

These are logical review/ownership groups for multi-AI collaboration, not organizational headcount.

| Group | Owns | Must not own alone |
|---|---|---|
| Architecture & Integration | boundaries, contracts, dependency direction | strategy evidence approval |
| Quant Mathematics | pricing, IV, Greeks, surfaces, distributions | live risk override |
| Market Truth & Data | venue specs, capture, causal time, normalization | model promotion |
| Research Science | hypotheses, trials, OOS, benchmarks | changing execution truth to fit results |
| Risk & Bankroll | CVaR, ruin, sizing, treasury | fabricating expected returns |
| Execution & Hedging | fills, slippage, combos, hedge policy | bypassing Risk Authority |
| Runtime & Reliability | state machine, restart, reconciliation, kill switches | changing strategy semantics |
| Settlement & Accounting | ledger, fees, expiry, reconciliation | statistical inference where exact truth exists |
| Verification & Audit | tests, independent evidence review | implementing and self-approving material changes without review |
| Operator Experience | status, incidents, runbooks | hiding risk or uncertainty for prettier UI |

## Suggested review pairing

- Quant change → Quant primary + Verification reviewer.
- Execution change → Execution primary + Runtime/Risk reviewer.
- Bankroll change → Risk primary + Research/Verification reviewer.
- Venue-spec change → Market Truth primary + Settlement/Runtime reviewer.
- Live-promotion change → independent audit + explicit owner authorization.
