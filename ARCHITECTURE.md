# Architecture Summary

```text
Market/Venue Truth
  → Causal Data
  → Executable Quote Set
  → Surface / Q
  → Physical P
  → Candidate Structures
  → Cost / Fill / Hedge Model
  → Executable Edge
  → Uncertainty
  → Portfolio / Bankroll Risk
  → Risk Authority
  → Execution Intent
  → Lifecycle / Hedge
  → Settlement / Accounting
  → Evidence / Replay
```

Dependency direction: deterministic truth and domain contracts sit below strategy logic. Strategy code cannot reach around Risk Authority to call a venue order API.

See Volume III for the complete implementation contract.
