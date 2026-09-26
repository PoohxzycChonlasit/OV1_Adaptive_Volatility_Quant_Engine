# OV1 Volume V — Operations, Runtime Safety & Live-Promotion Runbook

## Current state

This starter is research-only. The private/live execution adapter does not exist.

## Startup

1. Load safe environment.
2. Verify live flags false unless an approved live package exists.
3. Validate clock/UTC and configuration.
4. Sync venue/instrument truth.
5. Reconcile account/positions before any risk action.
6. Verify data freshness.
7. Enter `NORMAL` only after all prerequisites pass.

## During operation

- persist durable intent before sending an order;
- never blind-retry an uncertain order response;
- query venue truth and reconcile;
- track open orders/positions/Greeks/executable liquidation value;
- settlement/maintenance/degraded states block new risk;
- owner kill switch supersedes strategy logic.

## Shutdown

- stop producing new intents;
- cancel eligible open orders according to policy;
- persist state/checkpoints;
- reconcile positions/account;
- explicitly report any remaining open risk.

## Incident classes

```text
DATA
VENUE
ORDER_STATE
ACCOUNTING
MODEL
RISK
SECURITY
OPERATOR
```

Unknown order/account state is treated as a runtime incident.

## Live promotion

No strategy becomes live because code exists. Required package includes:

```text
strategy ID + version
validated dataset/OOS evidence
cost/fill evidence
risk/ruin envelope
runtime fault-injection evidence
settlement/accounting evidence
kill-switch evidence
exact config hash
owner authorization
```

Promotion is reversible. Demotion can occur immediately after material drift, incident, or contradiction.
