# Runtime architecture and invocation map

## Offline path

Local JSONL fixture
→ strict schema, source-label, currency, timestamp, expiry and availability validation
→ UTC simulated event order
→ explicit NO_TRADE or a typed BTC long-call candidate
→ existing USDT risk authority
→ existing USDT options lifecycle adapter
→ pinned Payoff Accounting v2
→ existing per-position USDT journal and settlement
→ append-only runtime event log and materialized account checkpoint
→ replay, reconciliation and CLI summary.

The entrypoint is python -m ov1.runtime.options_paper_offline. Its required --no-network and --no-orders flags have no enabling counterpart. It accepts controlled fixture JSONL only. It imports no venue, HTTP, WebSocket, credential, account or order client. It does not use the existing local server runtime entrypoint.

## Existing OV1 components exercised

- src/ov1/risk/usdt_paper_authority.py: typed USDT/BTC option candidate and UsdtPaperRiskAuthority; evaluates every admissible risk-increasing candidate using current known NAV, available cash, minimum lot, tick, fee assumptions, reserve and the 5% policy.
- src/ov1/execution/usdt_options_paper_adapter.py: UsdtPaperLifecycleAdapter; handles fixture-only precheck, simulated entry and settlement through the existing lifecycle contract.
- src/ov1/accounting/usdt_paper_journal.py: UsdtPaperJournal; each position cycle has a durable hash-chained journal, and the runtime binds its sequence and hash in the orchestration log.
- F:/quant/research/ov1_bybit_1d_call_causal_pq_001/payoff_repair_v2/payoff_accounting_v2.py: loaded by exact file identity and pinned SHA-256 60e3fa1e9cad8bb242c505bd2399ed34dc6dc601ddd306bad44eb10037f37d4b.

## Persistence and safety boundaries

The runtime event log is append-only and hash chained. A run manifest pins fixture identity, policy identity, dependency identity, sequence and materialized account state. A process-wide state-directory lock prevents a second writer. A separate risk-admission lock serializes operator stop against a new risk decision and entry. Recovery replays journal/log state and refuses new risk if durable state, current NAV, currency, source label, clock, dependency or checkpoint cannot be reconciled. Risk reserve is not booked as cash or PnL.

Each option is a fully paid long call. The fixture requires explicit USDT quote and settlement currencies, BTC quantity and option-price units, a valid quantity increment and tick, displayed fixture capacity, quote freshness, an explicit non-borrowing boolean, fee classification, event availability and expiry. Unknown open-position NAV blocks an additional entry. The controlled fixture label never admits Bybit source data.

## Run evidence

The owner-visible invocation is in operator_quickstart.md. The final fixture spans 80 simulated hours and is driven by separate Python CLI processes for run, inspect and resume. A separate partial-run/stop/resume demonstration records a halt before new risk. Process crash/restart tests exercise durable entry, settlement and replay boundaries. All outcomes are synthetic engineering evidence, not venue fills or Alpha.
