# OV1 USDT Offline Options Paper Runtime v2 — Pre-implementation Contract

Mission: `OV1_OPTIONS_5H_AUTONOMOUS_PAPER_RUNTIME_V2_001`  
Boundary: offline controlled fixtures only; no APIs, network, venue orders, account access, protected OOS/M033, or Git delivery.

## Objective and why

Connect the existing USDT paper risk authority, payoff-v2, lifecycle adapter, and journal to a bounded process-level CLI. The current accepted components prove one isolated lifecycle; this mission must prove unattended event processing, multiple serial lifecycle cycles, recoverable process restart, exact-once cash effects, and repeatable final NAV.

## Minimal architecture

```text
local JSONL fixture stream
  -> strict event/provenance/UTC/availability validator
  -> deterministic simulated clock and causal event dispatcher
  -> candidate intent OR explicit NO_TRADE
  -> existing UsdtPaperRiskAuthority
  -> existing UsdtPaperLifecycleAdapter
  -> pinned Payoff Accounting v2
  -> existing per-lifecycle UsdtPaperJournal
  -> append-only hash-chained runtime orchestration log
  -> replay/reconciliation and offline CLI
```

Each position lifecycle remains in the existing journal. Multiple cycles use separate journals; the next cycle's start cash is derived only from a prior closed/reconciled journal. The runtime event log binds input events to lifecycle journal sequence/hash checkpoints and carries no independent money arithmetic. An OS process lock guards the entire state directory. Any corrupt/truncated log, conflicting replay, unknown NAV, source mismatch, or unsupported adapter state halts before new risk.

## Invariants

- Initial account is exactly 100.0000 USDT, policy is at most 5% of current known NAV, and all prices/fees/settlement use explicit USDT/BTC units.
- No leverage, borrowing, shorts, network clients, credentials, venue integrations, or order capability in the new entrypoint.
- Only `CONTROLLED_OFFLINE_FIXTURE` evidence is eligible for this simulator. It never changes Bybit source admission.
- Decision/quote times must be UTC and available at decision. Settlement data is an event delivered only at/after exact expiry.
- An open option has unknown NAV without a mark. It blocks another candidate even when available cash is known.
- Existing risk authority decides every candidate that could add exposure. No-trade is a valid outcome.
- Existing journal and adapter own premium, entry fees, conditional settlement fees, and final cash. Risk reserve is not booked as PnL.
- Journal/evidence replay cannot duplicate entry debit, fees, settlement credit, or reservations. Unknown outcome -> halt, never retry blindly.
- Accelerated simulated time is reported separately from wall-clock time.

## Scope / risks / verification / artifacts

In scope: a separate `python -m ov1.runtime.options_paper_offline` CLI module, one narrowly scoped runtime-to-existing-module adapter, focused tests and controlled fixtures, one-page operator instructions, and additive evidence under this mission directory. Only a directly required USDT seam may be edited; old closed-mission receipts and their hash-bound inputs stay byte-identical. No `cli.py`, canonical, status, Harness, or research/OOS edits are planned.

Primary risks: duplicate state writers, event-time leakage, incorrect current-NAV base, currency relabeling, entry/settlement double application, corrupt journal append, and invoking an existing network-capable runtime. Tests will cover each risk, include process restart, socket traps, crash points, old USDC regressions, pinned-v2 identity, and an independent Decimal NAV oracle.

Success requires the real OV1 USDT components invoked by a user-runnable CLI, a complete fixture session spanning at least 24 simulated hours, risk/NO_TRADE/rejection/settlement behavior, at least two sequential account cycles with current-NAV recalculation, crash/restart idempotency, durable receipts, exact reconciliation, and zero network/order attempts. G3 Alpha and G4 live readiness remain out of scope.
