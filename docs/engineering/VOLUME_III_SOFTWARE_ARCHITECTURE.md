# OV1 Volume III — Software Architecture & Implementation Contract

## Objective

Translate Volume I/II into clean software boundaries without granting unearned live capability.

## Architecture layers

```text
Domain contracts
  ↑
Market truth / data normalization
  ↑
Quant primitives and forecasts
  ↑
Candidate/strategy evaluation
  ↑
Portfolio + bankroll risk authority
  ↑
Execution intent
  ↑
Venue execution adapter (future/private)
  ↑
Lifecycle / settlement / accounting
  ↑
Evidence / replay / operator state
```

The arrow means higher layers depend on lower contracts. Venue execution must not call strategy internals, and strategy modules must not bypass Risk Authority.

## Package ownership

| Package | Owns | Must not own |
|---|---|---|
| `domain` | enums/types/contracts | exchange I/O |
| `config` | environment/policy parsing | secret persistence |
| `market` | venue truth/adapters | strategy decisions |
| `quant` | deterministic/statistical models | live authorization |
| `strategies` | hypotheses/candidate generation | raw order placement |
| `risk` | final risk permission | alpha fabrication |
| `execution` | order intents/fill simulation | risk override |
| `runtime` | state/restart/health | strategy semantics |
| `accounting` | deterministic ledger | probabilistic guesses |
| `settlement` | expiry/reconciliation | model selection |
| `research` | trials/OOS | editing evidence to improve metrics |
| `evidence` | immutable receipts/replay refs | deleting failed trials |

## Safety architecture

`RiskAuthority` is the single gate between candidate decisions and executable order intents. The starter repository contains no live venue-order implementation.

Required live path when built:

```text
Candidate
→ Evidence permission
→ Capability permission
→ Portfolio/risk permission
→ Runtime NORMAL
→ Owner/live promotion permission
→ durable OrderIntent
→ venue adapter
```

Any missing permission returns a reject reason.

## Domain contracts

All money/risk-critical records should become typed immutable/value objects. Avoid generic dictionaries.

Core records:

- `OptionQuote`
- `SurfaceSnapshot`
- `PhysicalForecast`
- `CandidateStructure`
- `RiskDecision`
- `OrderIntent`
- `Fill`
- `PositionState`
- `LedgerEntry`
- `EvidenceReceipt`

## Configuration hierarchy

```text
hard invariant
> live promotion receipt
> environment-specific config
> research experiment config
> CLI override (non-safety only)
```

CLI must never override a hard live-safety invariant.

## Error philosophy

Critical failures are explicit typed states, not swallowed exceptions.

Examples:

```text
DATA_STALE
SURFACE_INVALID
CAPITAL_INFEASIBLE
RUNTIME_DEGRADED
ACCOUNT_MISMATCH
```

Unknown critical state => no new risk.

## Data architecture

Raw market data is append-only and immutable after capture. Normalized/derived layers point to raw-data identity and transformation version. Research datasets carry hashes/manifests.

## Runtime

Runtime state machine:

```text
STARTING → SYNCING → NORMAL
NORMAL ↔ DEGRADED
NORMAL/DEGRADED → SETTLEMENT | MAINTENANCE | DISCONNECTED
... → RECOVERING → RECONCILING → NORMAL
any unsafe state → HALTED
```

Only `NORMAL` can be eligible for new live exposure.

## Testing levels

1. pure mathematical unit tests;
2. property/invariant tests;
3. contract tests;
4. replay tests;
5. venue read-only integration tests;
6. paper/shadow tests;
7. fault injection;
8. bounded tiny-live canary only after promotion.

## Performance

Correctness first. Heavy research work must be bounded/cancelable. Market/risk safety cannot be blocked by long Monte Carlo or training work.

## Coding conventions

- Python 3.12+
- typed functions/classes;
- explicit units;
- UTC internally;
- no wildcard imports;
- small modules;
- dependency inversion at venue boundaries;
- structured logs;
- no hidden global mutable state;
- no secret values in exception messages.
