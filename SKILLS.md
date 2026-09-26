# OV1 Skill Registry

AI agents should select the narrowest skill matching the task and read its `SKILL.md` before work.

| Skill | Path | Use for |
|---|---|---|
| System Architecture | `.ai/skills/system-architecture/SKILL.md` | module boundaries, ADRs, phased refactors |
| Quant Pricing | `.ai/skills/quant-pricing/SKILL.md` | Black-76, IV, Greeks, numerical correctness |
| Volatility Surface | `.ai/skills/volatility-surface/SKILL.md` | quote cleaning, SVI, arbitrage, Q density |
| Physical Distribution | `.ai/skills/physical-distribution/SKILL.md` | RV forecasts, tails, P distribution |
| Bankroll & Risk | `.ai/skills/bankroll-risk/SKILL.md` | sizing, Kelly, CVaR, drawdown, ruin, tiers |
| Deribit Market Truth | `.ai/skills/deribit-market-truth/SKILL.md` | API/spec/fee/margin/settlement verification |
| Execution Simulation | `.ai/skills/execution-simulation/SKILL.md` | bid/ask, fill, slippage, combo economics |
| Hedge Optimization | `.ai/skills/hedge-optimization/SKILL.md` | delta bands, funding, basis, hedge cost |
| Research Governance | `.ai/skills/research-governance/SKILL.md` | hypotheses, trials, OOS, DSR/PBO |
| Runtime Safety | `.ai/skills/runtime-safety/SKILL.md` | state machine, idempotency, disconnect/restart |
| Settlement & Accounting | `.ai/skills/settlement-accounting/SKILL.md` | expiry, fees, ledger, reconciliation |
| Evidence & Replay | `.ai/skills/evidence-replay/SKILL.md` | receipts, hashes, deterministic replay |
| Testing & Verification | `.ai/skills/testing-verification/SKILL.md` | property tests, invariants, CI, audits |
| Agentic Engineering | `.ai/skills/agentic-engineering/SKILL.md` | multi-agent routing, bounded autonomous loops |
| Security & Secrets | `.ai/skills/security-secrets/SKILL.md` | credentials, least privilege, redaction |
| Incident Response | `.ai/skills/incident-response/SKILL.md` | halt/reconcile/recover/postmortem |
| Docs & Handoff | `.ai/skills/docs-handoff/SKILL.md` | status, decisions, handoff packets |

## Selection rule

One primary skill per task. Add a reviewer skill only when the risk/complexity justifies it. Avoid parallel agents editing the same critical files.
