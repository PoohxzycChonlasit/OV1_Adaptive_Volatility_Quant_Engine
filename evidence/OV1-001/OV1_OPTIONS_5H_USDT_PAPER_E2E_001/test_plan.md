# M02 Test Plan — USDT Paper Lifecycle

## P0 invariants

- The USDT path has explicit account/NAV, quote, premium, fee, settlement,
  and BTC quantity units. USDC inputs reject; no FX conversion exists.
- Every simulated entry invokes UsdtPaperRiskAuthority. Missing policy,
  unknown NAV, open exposure, bad evidence, or malformed units fail closed.
- The approved risk load is entry debit plus one separate tick reserve,
  bounded by 5% of current known NAV. Reserve is never cash debit or PnL.
- Buy fill is recorded ask plus one adverse tick. Ask already crosses spread;
  no additional spread is charged. Entry fee is charged once.
- Cash debit/credit is exact Decimal; negative unsupported cash rejects.
- Open-position NAV remains unknown without a valid mark.
- Fee class is explicit; daily exemption and conditional non-daily delivery
  fees use Payoff Accounting v2 by exact injected module identity.
- Only controlled offline fixtures are accepted. Empirical observations
  remain blocked by the existing Bybit rights gate.
- Entry cannot receive terminal price/payoff; settlement cannot occur before
  the explicit assumed expiry time.

## P1 lifecycle/recovery invariants

- Durable JSONL journal is append-only, hash-linked, typed, and replayable.
- Legal event order is session -> precheck -> risk decision -> entry ->
  open -> settlement -> close.
- Duplicate event IDs are idempotent only for byte-equivalent event content;
  conflicting duplicates reject. Replay never double-debits or double-credits.
- Recovery from a persisted entry or settlement event completes the next
  state transition without repeating cash movement.
- Five daily and five non-daily settlements reconcile; non-daily fees depend
  on terminal payoff.
- Independent Decimal reference computes premium, fees, reserve, risk,
  settlement credit, PnL and final NAV without calling Payoff v2.
- Current USDC risk/paper regressions run unmodified.
- New modules have no network or order capability.

## Negative cases

USDC/USDT mismatch; wrong premium or quantity units; missing policy;
unknown fee class; quote stale/missing time; invalid expiry/settlement time;
invalid tick/quantity increment; below minimum or insufficient controlled
size; risk above 5% current NAV; insufficient free cash; short/borrow flags;
unadmitted empirical data; duplicate entry/settlement; inconsistent journal;
negative cash; terminal-NAV tampering.

## Commands planned

1. Red-phase collection/run before source implementation.
2. py -3.12 -m pytest -q tests/test_usdt_paper_lifecycle.py
3. Focused unmodified USDC tests:
   tests/test_paper_round_trip.py,
   tests/test_options_paper_adapter.py,
   tests/test_paper_bankroll_projection.py,
   tests/test_linear_usdc_settlement_ledger.py.
4. Scoped Ruff, strict mypy for the three new modules, and compileall.
5. Independent reviewer findings and exact targeted repairs.

No market/account request, order, M033/OOS read, Git mutation, or data
acquisition is part of this plan.
